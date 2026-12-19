"""
Module YouTube Music — récupération des streams via ytmusicapi + YouTube Data API v3.

Stratégie quota-optimisée :
  1. ytmusicapi récupère tous les videoId de tous les albums (gratuit, pas de quota)
  2. Un seul passage en batch sur YouTube Data API v3 (50 IDs/requête, 1 unité/requête)
     → ex. 150 tracks = 3 requêtes = 3 unités (quota daily : 10 000)
  3. Fallback sur le champ `views` formaté de ytmusicapi si pas de clé ou erreur API
"""

import json
import re
import unicodedata
from urllib.parse import quote, unquote

import requests
from ytmusicapi.exceptions import YTMusicError

# googleapiclient est une dépendance OPTIONNELLE (YouTube Data API v3, importée en
# lazy dans les méthodes qui l'utilisent). On expose sa classe d'erreur de base
# pour cibler les `except` ; si la lib est absente, une sentinelle jamais levée
# prend sa place afin que les clauses `except (...)` restent valides.
try:
    from googleapiclient.errors import Error as GoogleApiError
except ImportError:  # pragma: no cover

    class GoogleApiError(Exception):
        """Sentinelle quand googleapiclient est absent (jamais levée)."""


from src.api import ytmusic_brut
from src.observability import source_usage
from src.observability.issues import IssueKind
from src.utils.duree_youtube import iso8601_secondes
from src.utils.logger import get_logger
from src.utils.title_matching import names_match_as_words
from src.utils.version_descriptors import (
    meme_disque,
    meme_socle,
    titre_generique,
    titres_equivalents,
)

logger = get_logger(__name__)

#: Clé de `source_health.SOURCES` sous laquelle cet usage est compté.
_SOURCE = "ytmusic"

try:
    from src.config import YOUTUBE_API_KEY
except ImportError:
    import os

    YOUTUBE_API_KEY = os.getenv("YOUTUBE_API_KEY")

_YT_BATCH_SIZE = 50  # limite YouTube Data API v3

#: En-tête d'une page artiste YTM : `ytmusicapi.get_artist` lève `KeyError` à
#: son nom quand la chaîne n'en est pas une (chaîne YouTube ordinaire).
EN_TETE_PAGE_ARTISTE = "musicImmersiveHeaderRenderer"


# ── Utilitaires ───────────────────────────────────────────────────────────────


def _normalize(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"\s+", " ", s).strip().lower()


#: Un compteur YTM en tête de texte : le nombre, puis son unité s'il est arrondi.
_COMPTEUR = re.compile(r"(\d[\d.,\s]*)(?:(mds?|b|m|k)\b)?", re.IGNORECASE)
_UNITES = {"md": 1_000_000_000, "mds": 1_000_000_000, "b": 1_000_000_000}
_UNITES |= {"m": 1_000_000, "k": 1_000}


def _parse_views(text: str) -> int | None:
    """Convertit une chaîne YTMusic formatée en entier (fallback sans API key).

    Exemples : "1,2 M" → 1200000 | "763K plays" → 763000 | "1 234 567" → 1234567
    L'unité suit le nombre, elle ne finit pas forcément le texte : « 3.2M plays »
    était lu 32 (E8 de la revue du 2026-12-22). `\\s` couvre l'espace insécable
    que YTMusic met comme séparateur.
    """
    m = _COMPTEUR.match(text.strip())
    if not m:
        return None
    nombre, unite = re.sub(r"\s", "", m[1]), m[2]
    if not unite:
        return int(re.sub(r"\D", "", nombre))
    try:
        return round(float(nombre.replace(",", ".")) * _UNITES[unite.lower()])
    except ValueError:
        return None


def _channel_from_votes(votes, names: dict | None = None) -> str | None:
    """Élit le canal artiste par PLURALITÉ NETTE du vote sur les vidéos.

    `votes` = mapping {channelId: nb_voix} (typiquement un `Counter`).
    Retourne le canal gagnant, ou `None` si le vote n'est pas concluant.

    Règle : ≥ 2 voix ET strictement devant le second (pluralité nette).
    Auparavant on exigeait la majorité absolue (count > total/2) ; sur un
    artiste niche+homonyme dont les morceaux comptent beaucoup de featurings,
    les voix se dispersent → le bon canal (ex. 3/8) était jeté puis le
    fallback-par-nom prenait le mauvais canal. Les videoIds votants sont déjà
    filtrés à confiance ≥ 0.8, donc un leader qui devance strictement le second
    est plus fiable que la recherche par nom. L'égalité en tête
    (count == runner_up) reste rejetée : l'ordre y est arbitraire.
    """
    names = names or {}
    ranked = sorted(votes.items(), key=lambda kv: kv[1], reverse=True)
    if not ranked:
        return None
    best, count = ranked[0]
    runner_up = ranked[1][1] if len(ranked) > 1 else 0
    total = sum(votes.values())
    if count >= 2 and count > runner_up:
        lead = "majorité" if count > total / 2 else "pluralité"
        logger.info(
            f"🗳️ Canal déduit des vidéos YT: '{names.get(best, '')}' ({best}) "
            f"— {count}/{total} voix ({lead})"
        )
        return best
    logger.info(f"🗳️ Vote canal non concluant (égalité en tête): {dict(votes)}")
    return None


# ── Classe principale ─────────────────────────────────────────────────────────


class MetaVideos(dict):
    """`{videoId: méta}` d'un relevé, plus `absentes` : les vidéos d'un lot auquel
    l'API a répondu SANS elles (supprimée, privée). Une vidéo d'un lot tombé
    n'est ni dans l'un ni dans l'autre : absent ≠ échec (2026-11-06)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.absentes: set[str] = set()


def _meta_de(item: dict) -> dict:
    """Vues, titre, chaîne et description d'une vidéo rendue par `videos().list`."""
    snippet = item.get("snippet", {})
    vues = item.get("statistics", {}).get("viewCount")
    return {
        "views": int(vues) if vues is not None else None,
        "title": snippet.get("title"),
        "channel": snippet.get("channelTitle"),
        "description": snippet.get("description"),
    }


class YTMusicAPI:
    """Wrapper ytmusicapi + YouTube Data API v3 pour les streams d'un artiste.

    Usage recommandé (quota-optimal) :
        api = YTMusicAPI()
        channel_id, _nom = api.get_artist_channel_candidates(artist_name)[0]
        albums = api.get_artist_info(channel_id)["albums"]

        # Étape 1 : collecter tous les tracks via ytmusicapi (pas de quota)
        all_tracks = {}
        all_video_ids = []
        for album in albums:
            tracks = api.get_album_tracks_raw(album['browseId'])
            all_tracks[album['title']] = tracks
            all_video_ids += [t['video_id'] for t in tracks if t['video_id']]

        # Étape 2 : UNE seule passe YouTube API pour tous les IDs
        view_counts = api.fetch_view_counts_batch(all_video_ids)

        # Étape 3 : résoudre les streams par track
        for album_title, tracks in all_tracks.items():
            for t in tracks:
                streams = api.resolve_streams(t, view_counts)
    """

    def __init__(self):
        # Le brut de chaque réponse est gardé (chantier E, `ytmusic_brut`).
        self.yt = ytmusic_brut.client()
        self._use_yt_api = bool(YOUTUBE_API_KEY)
        #: Les vidéos déjà lues par ce client, donc pendant ce run (`_meta_de`).
        self._metas_lues: dict[str, dict] = {}
        if self._use_yt_api:
            logger.info("YTMusicAPI : YouTube Data API v3 disponible (viewCount exact)")
        else:
            logger.warning(
                "YTMusicAPI : YOUTUBE_API_KEY absent — "
                "fallback sur ytmusicapi views (valeur arrondie)"
            )

    # ── Recherche artiste / albums ─────────────────────────────────────────────

    def resolve_channel(self, value: str) -> str | None:
        """
        Résout un canal YTMusic depuis : un ID 'UC...', un handle '@ISHAOfficiel',
        ou une URL music.youtube.com/@handle ou /channel/UC...
        """
        value = (value or "").strip()
        if not value:
            return None

        # Déjà un channel ID
        m = re.search(r"(UC[A-Za-z0-9_-]{22})", value)
        if m:
            return m.group(1)

        # Extraire le handle (@xxx). YouTube accepte les lettres NON-ASCII
        # (« @Népal75e ») : un motif [A-Za-z0-9] coupait au « é » et cherchait
        # « @N ». Une URL copiée depuis le navigateur arrive souvent encodée
        # (« @N%C3%A9pal75e ») — décodée d'abord.
        h = re.search(r"@([^\s/?#&@]+)", unquote(value))
        if not h:
            logger.warning(f"resolve_channel: format non reconnu: {value!r}")
            return None
        handle = h.group(1)

        # 1. YouTube Data API v3 (forHandle) — fiable
        if self._use_yt_api:
            try:
                from googleapiclient.discovery import build

                yt = build("youtube", "v3", developerKey=YOUTUBE_API_KEY)
                resp = ytmusic_brut.executer_youtube_data(
                    yt.channels().list(part="id", forHandle="@" + handle)
                )
                items = resp.get("items") or []
                if items:
                    cid = items[0]["id"]
                    logger.info(f"✅ Handle @{handle} résolu via API: {cid}")
                    return cid
            # ImportError inclus : googleapiclient optionnel → on retombe sur la page.
            except (GoogleApiError, OSError, ImportError, KeyError, IndexError, TypeError) as e:
                logger.warning(f"resolve_channel API échec pour @{handle}: {e}")

        # 2. Fallback : page music.youtube.com/@handle
        try:
            r = requests.get(
                f"https://music.youtube.com/@{quote(handle)}",
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
                timeout=15,
            )
            m = re.search(r'"(?:channelId|browseId)"\s*:\s*"(UC[A-Za-z0-9_-]{22})"', r.text)
            if m:
                logger.info(f"✅ Handle @{handle} résolu via page: {m.group(1)}")
                return m.group(1)
        except requests.RequestException as e:
            logger.warning(f"resolve_channel page échec pour @{handle}: {e}")

        return None

    def infer_channel_from_videos(self, video_ids: list[str]) -> str | None:
        """
        Déduit le canal artiste par VOTE MAJORITAIRE sur les chaînes des vidéos
        (les liens YT auto-sélectionnés à confiance ≥ 0.8 pointent presque
        toujours vers le canal officiel). 1 unité de quota par lot de 50.
        """
        if not video_ids or not self._use_yt_api:
            return None
        try:
            from collections import Counter

            from googleapiclient.discovery import build

            yt = build("youtube", "v3", developerKey=YOUTUBE_API_KEY)
            resp = ytmusic_brut.executer_youtube_data(
                yt.videos().list(part="snippet", id=",".join(video_ids[:50]))
            )

            votes = Counter()
            names = {}
            for item in resp.get("items", []):
                snip = item.get("snippet", {})
                cid = snip.get("channelId")
                if cid:
                    votes[cid] += 1
                    names[cid] = snip.get("channelTitle", "")

            return _channel_from_votes(votes, names)
        except (GoogleApiError, OSError, ImportError, KeyError, IndexError, TypeError) as e:
            logger.warning(f"infer_channel_from_videos échec: {e}")
            return None

    def get_artist_channel_candidates(self, artist_name: str, limit: int = 5) -> list:
        """
        Retourne les canaux candidats [(browseId, nom), ...], matchs exacts
        d'abord. Gère les homonymes (plusieurs artistes 'Isha') : l'appelant
        essaie les candidats jusqu'à en trouver un avec des albums.
        """
        try:
            results = self.yt.search(artist_name, filter="artists", limit=limit)
            if not results:
                logger.warning(f"Aucun résultat artiste YTMusic pour '{artist_name}'")
                return []
            norm_target = _normalize(artist_name)
            exact = [
                r
                for r in results
                if r.get("browseId") and _normalize(r.get("artist", "")) == norm_target
            ]
            others = [r for r in results if r.get("browseId") and r not in exact]
            candidates = [(r["browseId"], r.get("artist", "")) for r in exact + others]
            logger.info(
                f"YTMusic candidats pour '{artist_name}': "
                + ", ".join(f"{n} ({b})" for b, n in candidates[:3])
            )
            return candidates
        except json.JSONDecodeError as e:
            # Réponse VIDE : le bridage de YTM (cf. `get_album_tracks_raw`).
            logger.warning(
                f"YTM bridé : réponse vide (recherche de l'artiste '{artist_name}') ({e})"
            )
            return []
        except (YTMusicError, requests.RequestException, KeyError, TypeError) as e:
            logger.error(f"Erreur get_artist_channel_candidates pour '{artist_name}': {e}")
            return []

    def get_artist_info(self, channel_id: str) -> dict:
        """Retourne les infos artiste : albums, singles et auditeurs mensuels.

        Un seul appel API ytmusicapi — évite de doubler les requêtes.

        Returns:
            {
              'albums': [{'title': str, 'browseId': str}],  # 10 par rayon AU PLUS
              'suites': [(browseId, params)],  # les rayons qui continuent
              'monthly_listeners': int|None,
              'nom': str|None,  # l'artiste que la page ANNONCE
            }
        """
        try:
            artist = self.yt.get_artist(channel_id)
            items = artist.get("albums", {}).get("results", []) + artist.get("singles", {}).get(
                "results", []
            )
            albums = [
                {"title": a["title"], "browseId": a["browseId"]} for a in items if "browseId" in a
            ]
            # monthlyListeners : int, None, OU chaîne formatée ("146K", "1.2M")
            # selon les versions de ytmusicapi — parser de façon robuste, et
            # surtout ne jamais faire échouer la récup des albums pour ça.
            raw_ml = artist.get("monthlyListeners")
            monthly_listeners = None
            if raw_ml is not None:
                try:
                    monthly_listeners = (
                        int(raw_ml) if not isinstance(raw_ml, str) else _parse_views(raw_ml)
                    )
                except (ValueError, TypeError):
                    logger.debug(f"monthlyListeners non parseable: {raw_ml!r}")
            logger.info(
                f"YTMusic get_artist_info: {len(albums)} albums, "
                f"auditeurs/mois={monthly_listeners}"
            )
            return {
                "albums": albums,
                "suites": [
                    (rayon["browseId"], rayon["params"])
                    for rayon in (artist.get("albums") or {}, artist.get("singles") or {})
                    if rayon.get("browseId") and rayon.get("params")
                ],
                "monthly_listeners": monthly_listeners,
                "nom": artist.get("name"),
            }
        except json.JSONDecodeError as e:
            # Réponse VIDE : le bridage de YTM (cf. `get_album_tracks_raw`).
            logger.warning(f"YTM bridé : réponse vide (get_artist_info {channel_id}) ({e})")
            return {"albums": [], "monthly_listeners": None}
        except KeyError as e:
            if e.args == (EN_TETE_PAGE_ARTISTE,):
                # Une chaîne YouTube ordinaire (en-tête `musicVisualHeaderRenderer`),
                # pas une page artiste YTM : un constat, pas une panne.
                logger.info(f"YTMusic : {channel_id} est une chaîne sans page artiste")
                return {"albums": [], "monthly_listeners": None, "sans_page_artiste": True}
            logger.error(f"Erreur get_artist_info ({channel_id}): {e!r}")
            return {"albums": [], "monthly_listeners": None}
        except (YTMusicError, requests.RequestException, TypeError) as e:
            logger.error(f"Erreur get_artist_info ({channel_id}): {e}")
            return {"albums": [], "monthly_listeners": None}

    def suite_des_disques(self, info: dict) -> tuple[list[dict], bool]:
        """`(disques absents de la page artiste, tout a été lu)`.

        La page artiste ne montre que dix albums et dix singles : 108 canaux sur 149
        en ont d'autres (5 140 disques contre 2 256, 2026-12-23). Un rayon qui ne
        répond pas laisse la tête de liste, et le dit."""
        connus = {a["browseId"] for a in info.get("albums") or []}
        suite: list[dict] = []
        complet = True
        for browse_id, params in info.get("suites") or []:
            try:
                rayon = self.yt.get_artist_albums(browse_id, params, limit=None)
            except json.JSONDecodeError as e:
                logger.warning(f"YTM bridé : réponse vide (suite des disques {browse_id}) ({e})")
                complet = False
                continue
            except (YTMusicError, requests.RequestException, KeyError, TypeError) as e:
                logger.error(f"Erreur suite_des_disques ({browse_id}): {e!r}")
                complet = False
                continue
            for disque in rayon:
                if disque.get("browseId") and disque["browseId"] not in connus:
                    connus.add(disque["browseId"])
                    suite.append(
                        {"title": disque.get("title") or "", "browseId": disque["browseId"]}
                    )
        return suite, complet

    # ── Étape 1 : tracks raw (ytmusicapi, zéro quota YT) ──────────────────────

    def get_album_tracks_raw(self, browse_id: str) -> list[dict] | None:
        """Retourne les tracks d'un album avec leur videoId et views_str.

        N'appelle PAS YouTube Data API — zéro consommation de quota.

        Returns:
            [{'title': str, 'video_id': str|None, 'views_str': str|None,
              'duree': int|None}], ou
            None quand l'album n'a pas été LU (réponse vide du bridage, erreur
            réseau, page illisible) : ce n'est pas un album sans pistes.
        """
        try:
            album = self.yt.get_album(browse_id)
            return [
                {
                    "title": t.get("title", ""),
                    "video_id": t.get("videoId"),
                    "views_str": t.get("views"),
                    "duree": t.get("duration_seconds"),
                }
                for t in album.get("tracks", [])
            ]
        except json.JSONDecodeError as e:
            # Réponse VIDE : le bridage de YTM (comme `get_lyrics`). Elle
            # remontait jusqu'au flux et emportait tout le run YTM de l'artiste
            # (2026-10-18, traceback « YouTube Music en échec »).
            logger.warning(f"YTM bridé : réponse vide pour l'album {browse_id} ({e})")
            return None
        except (YTMusicError, requests.RequestException, KeyError, TypeError) as e:
            logger.error(f"Erreur get_album_tracks_raw ({browse_id}): {e}")
            return None

    # ── Paroles (YTMusic, sans quota, source primaire) ───────────────────────

    @staticmethod
    def _format_lrc(lines: list) -> str | None:
        """Convertit des lignes synchronisées (LyricLine) en texte LRC [mm:ss.cc]."""
        out = []
        any_ts = False
        for line in lines:
            if isinstance(line, dict):
                text, start = line.get("text", ""), line.get("start_time")
            else:
                text, start = getattr(line, "text", ""), getattr(line, "start_time", None)
            if start is None:
                out.append(text)
                continue
            any_ts = True
            ms = int(start)
            m, s, cs = ms // 60000, (ms % 60000) // 1000, (ms % 1000) // 10
            out.append(f"[{m:02d}:{s:02d}.{cs:02d}]{text}")
        return "\n".join(out) if any_ts else None

    def get_lyrics(
        self,
        artist: str,
        title: str,
        exiger_titre: bool = False,
        video_ids=(),
        album: str | None = None,
    ) -> dict | None:
        """
        Récupère les paroles via YTMusic : search(songs) → videoId →
        get_watch_playlist → browseId paroles → get_lyrics.
        Vérifie que l'artiste correspond (évite des paroles erronées).
        Récupère aussi la version SYNCHRONISÉE (LRC) quand la source la fournit.

        Returns:
            {'lyrics': str, 'lyrics_synced': str|None, 'source': str,
             'duration': int|None, 'title': str|None} ou None.
            `duration` (lot 3, 2026-09-22) = `duration_seconds` du hit retenu,
            SEULEMENT si son titre concorde (`titres_equivalents`) — l'artiste
            seul ne prouve pas que c'est ce morceau. Un morceau SANS paroles
            rend un dict à `lyrics=None` quand il a une durée à déclarer.

        `exiger_titre` : le résultat doit AUSSI porter le même socle de titre
        (`version_descriptors.meme_socle`). L'artiste seul faisait prendre le
        1ᵉʳ morceau venu du bon artiste — 50 % de LRC faux (2026-09-26). Le
        résolveur le demande quand il n'a pas de paroles Genius pour démentir.

        `video_ids` : vidéos DÉJÀ rattachées au morceau, essayées AVANT toute
        recherche (`track_videos`, par ordre de confiance) — l'identité est
        acquise, la recherche n'est plus qu'un repli.

        `album` : le disque de la fiche — un titre générique (« Intro ») ne
        déclare la durée du hit que si le hit est sur ce disque (`_duree_du_hit`).
        """
        # `attempt` autour de chaque appel à ytmusicapi : la lib fait ses
        # requêtes elle-même, ni le shim `requests_get` ni l'AsyncHttpSession ne
        # les voient. Sans ça, l'observation conclurait `indeterminate`.
        with source_usage.observe(_SOURCE, label=f"{artist} — {title}") as obs:
            return self._get_lyrics_body(obs, artist, title, exiger_titre, video_ids, album)

    @staticmethod
    def _duree_du_hit(hit: dict, title: str, album: str | None = None) -> int | None:
        """`duration_seconds` du hit, si son TITRE est bien celui cherché.

        Le hit n'est confirmé que par l'artiste (mots entiers) — assez pour
        des paroles qu'on relit, pas pour une durée qui entre en arbitrage
        (`ytmusic` est 2ᵉ de l'ordre, devant SongBPM et ReccoBeats). Un titre
        générique exige en plus le même disque (2026-11-01 : les deux « Intro »
        de JeanJass, 44 s chez Deezer, Spotify et Apple, recevaient les 184 s
        d'un troisième « Intro »).
        """
        secondes = hit.get("duration_seconds")
        if not isinstance(secondes, int) or secondes <= 0:
            return None
        if not titres_equivalents(title, hit.get("title")):
            return None
        if titre_generique(title) and not meme_disque(album, (hit.get("album") or {}).get("name")):
            return None
        return secondes

    @staticmethod
    def _duree_dans_la_playlist(watch, video_id: str) -> int | None:
        """La durée (s) de la piste `video_id` dans la file de lecture, dont
        YTM tire les paroles : l'audio sur lequel un LRC est calé (« 3:45 »,
        « 1:02:03 »). None si la file ne la donne pas."""
        pistes = watch.get("tracks") if isinstance(watch, dict) else None
        for piste in pistes or []:
            if not isinstance(piste, dict) or piste.get("videoId") != video_id:
                continue
            morceaux = str(piste.get("length") or "").split(":")
            if not all(m.isdigit() for m in morceaux) or not 2 <= len(morceaux) <= 3:
                return None
            secondes = 0
            for m in morceaux:
                secondes = secondes * 60 + int(m)
            return secondes or None
        return None

    def _lire_paroles(self, video_id: str) -> tuple[str | None, str | None, str | None, int | None]:
        """(texte, LRC, source, durée de l'audio) des paroles qu'YTM rattache à
        CETTE vidéo ; (None, None, None, None) si elle n'en a pas. Aucune
        recherche : l'identité est celle de la vidéo. La durée est celle de la
        piste dont viennent les paroles (2026-10-27) : un LRC qui court au-delà
        de la durée d'une fiche se juge contre l'audio sur lequel il est calé."""
        with source_usage.attempt(_SOURCE, detail="watch_playlist"):
            watch = self.yt.get_watch_playlist(videoId=video_id)
        lyrics_id = watch.get("lyrics") if isinstance(watch, dict) else None
        if not lyrics_id:
            return None, None, None, None
        duree_audio = self._duree_dans_la_playlist(watch, video_id)
        # Demander la version synchronisée ; fallback texte brut si indispo
        try:
            data = self.yt.get_lyrics(lyrics_id, timestamps=True)
        except (YTMusicError, requests.RequestException, KeyError):
            # Certaines pistes n'ont pas de version synchronisée → texte brut.
            # `KeyError` : YTM sert parfois le conteneur « synchronisé » SANS
            # aucun horodatage (lignes sans `cueRange`, mesuré 50/50 sur Django
            # « Anthracite ») et ytmusicapi plante en le lisant ; il n'y a alors
            # pas de LRC à sauver, mais le texte brut existe. Sans ce repli, le
            # morceau perdait aussi ses paroles et comptait en `parse` (177 cas
            # du 22 au 29/09).
            data = self.yt.get_lyrics(lyrics_id)
        raw = data.get("lyrics") if isinstance(data, dict) else None
        synced = None
        if isinstance(raw, list):
            synced = self._format_lrc(raw)
            text = "\n".join(
                (line.get("text", "") if isinstance(line, dict) else getattr(line, "text", ""))
                for line in raw
            )
        else:
            text = raw
        if not text or not str(text).strip():
            return None, None, None, None
        source = (data.get("source") if isinstance(data, dict) else None) or "YouTube Music"
        return str(text).strip(), synced, source, duree_audio

    def _get_lyrics_body(
        self,
        obs,
        artist: str,
        title: str,
        exiger_titre: bool = False,
        video_ids=(),
        album: str | None = None,
    ) -> dict | None:
        """Corps de `get_lyrics`, sous l'observation ouverte par elle."""
        try:
            # 1) Les vidéos DÉJÀ rattachées au morceau : aucune recherche, donc
            #    aucune erreur d'identité. Mesuré 2026-09-26 : 70 paroles lues
            #    ainsi, 70 justes — la recherche texte en donnait 50 % de fausses.
            for video_id in video_ids:
                try:
                    text, synced, source, duree_audio = self._lire_paroles(video_id)
                except YTMusicError as e:
                    # Vidéo inconnue d'YTM (clip supprimé, privé, hors catalogue :
                    # « No content returned », mesuré 30 fois sur A2H le
                    # 2026-09-27). Elle ne dit rien du morceau : on passe à la
                    # suivante, puis à la recherche — l'abandon du morceau entier
                    # privait de tout repli.
                    logger.info(f"YTM vidéo {video_id} illisible pour '{artist} - {title}' : {e}")
                    continue
                if text:
                    logger.info(
                        f"📝 YTM paroles (vidéo connue {video_id}) : '{artist} - {title}'"
                        f"{' — synchro' if synced else ''}"
                    )
                    return {
                        "lyrics": text,
                        "lyrics_synced": synced,
                        "source": source,
                        "duration": None,
                        "duree_audio": duree_audio,
                        "title": None,
                        "video_id": video_id,
                    }

            # 2) Repli : recherche texte, sous les gardes (artiste, titre).
            with source_usage.attempt(_SOURCE, detail="search"):
                results = self.yt.search(f"{artist} {title}", filter="songs", limit=3)
            if not results:
                obs.absent("aucun résultat de recherche")
                return None

            chosen = None
            for r in results:
                if not r.get("videoId"):
                    continue
                arts = " ".join(a.get("name", "") for a in (r.get("artists") or []))
                # Inclusion en MOTS ENTIERS : la comparaison par sous-chaîne nue
                # acceptait « Williams » pour « IAM » et « Misha Van Der Werf »
                # pour « Isha » — soit les paroles ET les timestamps d'un autre
                # morceau écrits sur le nôtre. 5ᵉ site du même piège (2026-09-05).
                if not names_match_as_words(artist, arts):
                    continue
                if exiger_titre and not meme_socle(title, r.get("title")):
                    continue
                chosen = r
                break
            if not chosen:
                motif = "titre" if exiger_titre else "artiste"
                logger.debug(f"YTM lyrics: {motif} non confirmé pour '{artist} - {title}'")
                obs.absent(f"{motif} non confirmé sur les résultats")
                return None
            duree = self._duree_du_hit(chosen, title, album)
            sans_paroles = (
                {
                    "lyrics": None,
                    "lyrics_synced": None,
                    "source": None,
                    "duration": duree,
                    "title": chosen.get("title"),
                    "video_id": chosen["videoId"],
                }
                if duree
                else None
            )

            text, synced, source, duree_audio = self._lire_paroles(chosen["videoId"])
            if not text:
                obs.absent("pas de paroles pour cette vidéo")
                return sans_paroles
            if not duree_audio and isinstance(chosen.get("duration_seconds"), int):
                # Le hit retenu EST la piste dont viennent les paroles.
                duree_audio = chosen["duration_seconds"] or None
            logger.info(
                f"📝 YTM paroles: '{artist} - {title}' (source: {source}"
                f"{', synchro' if synced else ''})"
            )
            return {
                "lyrics": text,
                "lyrics_synced": synced,
                "source": source,
                "duration": duree,
                "duree_audio": duree_audio,
                "title": chosen.get("title"),
                "video_id": chosen["videoId"],
            }
        except json.JSONDecodeError as e:
            # Réponse VIDE : c'est le bridage de YTM (mesuré 2026-09-26 après
            # ~1 800 appels), pas une structure changée — sans ce cas l'erreur
            # sortait en « parse » ou remontait jusqu'au flux.
            obs.fail(IssueKind.THROTTLED, f"réponse vide (bridage YTM) : {e}")
            logger.warning(f"YTM bridé pour '{artist} - {title}' : réponse vide")
            return None
        except (YTMusicError, requests.RequestException, KeyError, TypeError, IndexError) as e:
            # Le transport a déjà été qualifié par `attempt` ; ici on ne nomme que
            # les ruptures de FORME de la réponse.
            if isinstance(e, (KeyError, TypeError, IndexError)):
                obs.parse_error(f"réponse inexploitable : {e}")
            logger.warning(f"YTM get_lyrics échec '{artist} - {title}': {e}")
            return None

    # ── Étape 2 : batch YouTube Data API v3 (quota-optimal) ───────────────────

    def fetch_view_counts_batch(
        self, video_ids: list[str], details: dict | None = None
    ) -> dict[str, int]:
        """Récupère les viewCounts exacts pour une liste de videoId.

        `details`, s'il est fourni, est REMPLI par le même appel —
        `{videoId: {"duration": s, "channel": nom}}` (parties `contentDetails`
        et `snippet` : même coût quota, 1 unité par lot de 50). Sert la durée
        des vidéos (`duree_youtube`, 2026-09-27).

        Regroupe automatiquement en batches de 50 pour minimiser les requêtes API.
        Retourne {} si YOUTUBE_API_KEY absent ou erreur.

        Returns:
            {videoId: viewCount}
        """
        if not video_ids:
            return {}

        if not self._use_yt_api:
            logger.debug("fetch_view_counts_batch ignoré : pas de YOUTUBE_API_KEY")
            return {}

        try:
            from googleapiclient.discovery import build
        except ImportError:
            logger.warning(
                "google-api-python-client non installé — pip install google-api-python-client"
            )
            return {}

        counts: dict[str, int] = {}
        unique_ids = list(dict.fromkeys(video_ids))  # déduplique en préservant l'ordre
        n_batches = (len(unique_ids) + _YT_BATCH_SIZE - 1) // _YT_BATCH_SIZE

        logger.info(
            f"YouTube Data API v3 : {len(unique_ids)} videoId → "
            f"{n_batches} requête(s) (~{n_batches} unité(s) de quota)"
        )

        youtube = build("youtube", "v3", developerKey=YOUTUBE_API_KEY)

        for i in range(0, len(unique_ids), _YT_BATCH_SIZE):
            batch = unique_ids[i : i + _YT_BATCH_SIZE]
            try:
                part = "statistics" if details is None else "statistics,contentDetails,snippet"
                response = ytmusic_brut.executer_youtube_data(
                    youtube.videos().list(part=part, id=",".join(batch))
                )
                for item in response.get("items", []):
                    view_str = item.get("statistics", {}).get("viewCount")
                    if view_str is not None:
                        counts[item["id"]] = int(view_str)
                    if details is not None:
                        self._metas_lues[item["id"]] = _meta_de(item)
                        details[item["id"]] = {
                            "duration": iso8601_secondes(
                                item.get("contentDetails", {}).get("duration")
                            ),
                            "channel": item.get("snippet", {}).get("channelTitle"),
                            # Identifiant stable : reconnaît une chaîne
                            # officielle déclarée (`chaines_youtube`).
                            "channel_id": item.get("snippet", {}).get("channelId"),
                            # Le titre dit ce que la vidéo COUVRE : une durée ne
                            # se prend qu'à une vidéo qui nomme le morceau.
                            "title": item.get("snippet", {}).get("title"),
                        }
            except (GoogleApiError, OSError, KeyError, ValueError) as e:
                logger.error(f"Erreur YouTube Data API v3 (batch {i // _YT_BATCH_SIZE + 1}): {e}")

        logger.info(f"YouTube Data API v3 : {len(counts)}/{len(unique_ids)} viewCounts récupérés")
        return counts

    def videos_de_la_chaine(self, channel_id: str, *, pages_max: int = 40) -> list[dict] | None:
        """TOUTES les vidéos d'une chaîne déclarée (`chaines_youtube`), par sa
        liste « uploads » : `[{video_id, title, duration, channel, channel_id,
        views, published}]`, les plus récentes d'abord. None sans clé d'API ou si
        la chaîne est illisible (on ne conclut pas). Coût : 1 unité de quota
        par page de 50, plus 1 par lot de 50 vidéos (durées, vues)."""
        if not self._use_yt_api:
            logger.info("videos_de_la_chaine ignoré : pas de YOUTUBE_API_KEY")
            return None
        try:
            from googleapiclient.discovery import build
        except ImportError:
            logger.warning("google-api-python-client non installé")
            return None
        youtube = build("youtube", "v3", developerKey=YOUTUBE_API_KEY)
        try:
            chaine = ytmusic_brut.executer_youtube_data(
                youtube.channels().list(part="contentDetails", id=channel_id)
            )
            items = chaine.get("items") or []
            if not items:
                logger.warning(f"Chaîne YouTube {channel_id} introuvable")
                return None
            uploads = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]
            videos: list[dict] = []
            jeton = None
            for _ in range(pages_max):
                page = ytmusic_brut.executer_youtube_data(
                    youtube.playlistItems().list(
                        part="snippet", playlistId=uploads, maxResults=50, pageToken=jeton
                    )
                )
                for item in page.get("items") or []:
                    extrait = item.get("snippet") or {}
                    vid = (extrait.get("resourceId") or {}).get("videoId")
                    if vid:
                        videos.append(
                            {
                                "video_id": vid,
                                "title": extrait.get("title"),
                                "published": (extrait.get("publishedAt") or "")[:10] or None,
                            }
                        )
                jeton = page.get("nextPageToken")
                if not jeton:
                    break
        except (GoogleApiError, OSError, KeyError, ValueError) as e:
            logger.error(f"Chaîne YouTube {channel_id} illisible : {e}")
            return None
        details: dict[str, dict] = {}
        vues = self.fetch_view_counts_batch([v["video_id"] for v in videos], details)
        for v in videos:
            d = details.get(v["video_id"]) or {}
            v.update(
                duration=d.get("duration"),
                channel=d.get("channel"),
                channel_id=d.get("channel_id") or channel_id,
                views=vues.get(v["video_id"]),
            )
        return videos

    def fetch_video_meta_batch(self, video_ids: list[str]) -> dict[str, dict]:
        """Vues + titre + chaîne pour une liste de videoId (chantier « Media »).

        Même batch que `fetch_view_counts_batch` mais ``part="statistics,snippet"``
        → **coût quota identique** (1 unité par requête de 50). Le snippet (titre
        + chaîne) est la base de la différenciation clip/show/audio.

        Returns:
            ``{videoId: {"views": int|None, "title": str|None, "channel": str|None, "description": str|None}}``,
            un `MetaVideos` : `absentes` y dit ce que l'API a RÉPONDU ne pas avoir.
            Un lot tombé n'y met rien (absent ≠ échec).
        """
        if not video_ids:
            return MetaVideos()

        if not self._use_yt_api:
            logger.debug("fetch_video_meta_batch ignoré : pas de YOUTUBE_API_KEY")
            return MetaVideos()

        try:
            from googleapiclient.discovery import build
        except ImportError:
            logger.warning(
                "google-api-python-client non installé — pip install google-api-python-client"
            )
            return MetaVideos()

        meta = MetaVideos()
        # Le relevé du canal vient de lire les mêmes vidéos par le même client :
        # les redemander doublait le quota du run (E17, revue du 2026-12-22).
        meta.update({v: self._metas_lues[v] for v in video_ids if v in self._metas_lues})
        unique_ids = [v for v in dict.fromkeys(video_ids) if v not in meta]
        if not unique_ids:
            logger.info(f"YouTube Data API v3 (meta) : {len(meta)} vidéo(s) déjà lue(s) ce run")
            return meta
        n_batches = (len(unique_ids) + _YT_BATCH_SIZE - 1) // _YT_BATCH_SIZE
        logger.info(
            f"YouTube Data API v3 (meta) : {len(unique_ids)} videoId → "
            f"{n_batches} requête(s) (~{n_batches} unité(s) de quota)"
        )

        youtube = build("youtube", "v3", developerKey=YOUTUBE_API_KEY)

        for i in range(0, len(unique_ids), _YT_BATCH_SIZE):
            batch = unique_ids[i : i + _YT_BATCH_SIZE]
            try:
                response = ytmusic_brut.executer_youtube_data(
                    youtube.videos().list(part="statistics,snippet", id=",".join(batch))
                )
                for item in response.get("items", []):
                    meta[item["id"]] = _meta_de(item)
                # Une réponse sans `items` n'en est pas une : rien n'est constaté.
                if "items" in response:
                    meta.absentes.update(v for v in batch if v not in meta)
            except (GoogleApiError, OSError, KeyError, ValueError) as e:
                logger.error(
                    f"Erreur YouTube Data API v3 meta (batch {i // _YT_BATCH_SIZE + 1}): {e}"
                )

        logger.info(f"YouTube Data API v3 (meta) : {len(meta)}/{len(set(video_ids))} vidéos")
        return meta

    # ── Étape 3 : résolution streams par track ─────────────────────────────────

    @staticmethod
    def resolve_streams(track_raw: dict, view_counts: dict[str, int]) -> int | None:
        """Résout le nombre de streams pour un track raw.

        Priorité :
          1. viewCount exact (YouTube Data API v3)
          2. views_str formaté (ytmusicapi, fallback arrondi)
        """
        vid = track_raw.get("video_id")
        if vid and vid in view_counts:
            return view_counts[vid]
        views_str = track_raw.get("views_str")
        if views_str:
            return _parse_views(views_str)
        return None
