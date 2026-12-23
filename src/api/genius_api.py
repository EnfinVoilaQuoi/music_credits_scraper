"""Interface avec l'API Genius - Version corrigée pour les erreurs de clés"""

import re
import time
from datetime import datetime
from typing import Any

import requests
from lyricsgenius import Genius

from src.config import (
    DELAY_BETWEEN_REQUESTS,
    GENIUS_API_KEY,
    GENIUS_RETRIES,
    GENIUS_SLEEP_TIME,
    GENIUS_TIMEOUT,
)
from src.enrichment.observation import Observation
from src.models import Artist, ReleaseObservation, Track
from src.models.track import _PRODUCER_ROLES
from src.observability import source_usage
from src.utils import credits_genius_api
from src.utils.annees_relations import annee_de, dater_relations
from src.utils.apple_identity import CHAMP_APPLE_PROPOSE
from src.utils.credit_roles import map_role
from src.utils.encodage import reparer_c1
from src.utils.inedits import porte_le_marqueur, titre_sans_marqueur
from src.utils.logger import get_logger, log_api
from src.utils.pages_genius import page_non_morceau, role_de_version
from src.utils.spotify_identity import valider_identite

logger = get_logger(__name__)

# DEUX sources distinctes derrière le même nom de domaine : `api.genius.com`
# (API JSON, Bearer) et `genius.com/api/*` (route web derrière Cloudflare).
# Elles cassent pour des raisons sans rapport — ne pas les confondre.
_SOURCE = "genius_api"
#: L'API Genius n'a pas de « pas au catalogue » : un 404 y serait une rupture.
_ABSENT: tuple[int, ...] = ()

#: Les statuts par lesquels Genius RÉPOND qu'il n'a pas de détail pour ce
#: morceau : ni panne ni délai, une absence (`obs.absent(..., repondu=True)`).
_REPONSES_SANS_DETAIL: dict[int, str] = {
    403: "détail refusé par l'API (403)",
    404: "page supprimée (404)",
}


def _statut_http(erreur: Exception) -> int | None:
    """Le code HTTP d'une erreur : `requests` le porte dans `response`,
    `lyricsgenius` dans `errno` (`HTTPError(status_code, message)`)."""
    reponse = getattr(erreur, "response", None)
    if reponse is not None and getattr(reponse, "status_code", None):
        return int(reponse.status_code)
    return erreur.errno if isinstance(getattr(erreur, "errno", None), int) else None


_DATE_ISO = re.compile(r"\d{4}-\d{2}-\d{2}")
#: `release_date_for_display` du détail est toujours en anglais.
_MOIS_ANGLAIS = (
    "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
)  # fmt: skip


class QuotaGeniusAtteint(Exception):
    """HTTP 429 : le quota JOURNALIER de l'API (10 000 requêtes / 24 h, mesuré
    le 2026-09-24) est épuisé. Continuer ne ferait qu'empiler des échecs :
    l'appelant s'arrête et le DIT."""


def _video_refusee(track, url: str) -> bool:
    from src.utils.corrections_fiches import videos_refusees
    from src.utils.youtube_utils import extract_video_id

    return extract_video_id(url) in videos_refusees(track)


class MorceauxListes(list):
    """Les morceaux listés par Genius, et ce que la lecture a laissé de côté :
    `coupee` (motif, vide si la liste est entière) et `non_verifies`, les ID des
    pages dont le détail n'a pas répondu (rôle de l'artiste inconnu)."""

    def __init__(self, *args) -> None:
        super().__init__(*args)
        self.coupee: str = ""
        self.non_verifies: set[int] = set()


class GeniusAPI:
    """Gère les interactions avec l'API Genius"""

    def __init__(self):
        if not GENIUS_API_KEY:
            raise ValueError("GENIUS_API_KEY non configurée")

        # Configuration avec timeout augmenté pour les requêtes lourdes
        self.genius = Genius(
            GENIUS_API_KEY,
            timeout=GENIUS_TIMEOUT,  # ✅ Configurable via .env ou config.py (défaut: 30s)
            sleep_time=GENIUS_SLEEP_TIME,  # Délai entre requêtes (rate limiting)
            retries=GENIUS_RETRIES,  # ✅ Nombre de tentatives en cas d'échec
        )
        self.genius.verbose = False  # Désactiver les prints de lyricsgenius
        # Le brut (chantier E) : lyricsgenius a sa propre session, hors de nos
        # points de passage — branchée ici pour être gardée et rejouable.
        from src.persistence import brut

        session = getattr(self.genius, "_session", None)
        if session is not None:
            brut.garder_session(session, _SOURCE)
        self.genius.remove_section_headers = True
        self.genius.skip_non_songs = True
        self.genius.excluded_terms = ["(Remix)", "(Live)"]  # Optionnel

        logger.info(
            f"API Genius initialisée (timeout: {GENIUS_TIMEOUT}s, retries: {GENIUS_RETRIES}, sleep: {GENIUS_SLEEP_TIME}s)"
        )

    def search_artist(self, artist_name: str) -> Artist | None:
        """Wrapper simple : retourne le premier candidat exact, ou le premier candidat disponible."""
        candidates = self.search_artist_candidates(artist_name, max_candidates=1)
        if not candidates:
            return None
        return candidates[0]

    def search_songs(self, query: str, limit: int = 10) -> list[dict]:
        """`GET /search` (Bearer) — les MORCEAUX trouvés, bruts : `{id, title, url,
        primary_artist: {id, name}}`. Sert à accrocher une page Genius à une ligne
        créée depuis Deezer (2026-09-21) : c'est l'appelant qui juge (artiste
        principal + titre normalisé identiques, hit unique), jamais le rang."""
        hits: list[dict] = []
        with source_usage.observe(
            _SOURCE, label=f"search {query}", voie="recherche de titre", absent_statuses=_ABSENT
        ) as obs:
            try:
                resp = source_usage.requests_get(
                    _SOURCE,
                    "https://api.genius.com/search",
                    params={"q": query},
                    headers={"Authorization": f"Bearer {GENIUS_API_KEY}"},
                    timeout=10,
                )
                if resp.status_code == 429:
                    # Comme `album_du_morceau` : rendre [] ferait lire « aucune
                    # page Genius » à l'appelant, écart après écart (2026-09-24).
                    raise QuotaGeniusAtteint(resp.text[:200])
                resp.raise_for_status()
                for hit in (resp.json().get("response") or {}).get("hits") or []:
                    r = hit.get("result") or {}
                    if r.get("id") and r.get("title"):
                        hits.append(
                            {
                                "id": r["id"],
                                "title": r["title"],
                                "url": r.get("url"),
                                "primary_artist": r.get("primary_artist") or {},
                            }
                        )
                if not hits:
                    obs.absent(f"aucun hit pour {query!r}")
            except (requests.RequestException, ValueError, KeyError, TypeError) as e:
                if not isinstance(e, requests.RequestException):
                    obs.parse_error(f"réponse inexploitable : {e}")
                logger.warning(f"Recherche Genius échouée: {e}")
        return hits[:limit]

    def artiste_par_adresse(self, url: str, requete: str) -> Artist | None:
        """L'artiste dont la page Genius est EXACTEMENT `url`
        (« https://genius.com/artists/Medine »), lu dans les artistes des morceaux
        que `GET /search?q=requete` rend ; None s'il n'y figure pas.

        Remplace la lecture de la page artiste (2026-12-05) : sans fenêtre, sa
        page répond 403 (Cloudflare) quel que soit le navigateur, et l'API passe.
        L'adresse égale désigne la même page que la page lue — on ne devine rien
        par le nom (mesuré sur 60 artistes de la base : 50 rendus à leur ID,
        9 absents des résultats, qui vont aux candidats, 1 slug qui est la page
        d'un autre — comme la page l'aurait rendu)."""
        cible = url.strip().rstrip("/")
        with source_usage.observe(
            _SOURCE,
            label=f"artiste {cible}",
            voie="artiste par adresse",
            absent_statuses=_ABSENT,
            hors_morceau=True,
        ) as obs:
            try:
                resp = source_usage.requests_get(
                    _SOURCE,
                    "https://api.genius.com/search",
                    params={"q": requete, "per_page": 20},
                    headers={"Authorization": f"Bearer {GENIUS_API_KEY}"},
                    timeout=10,
                )
                if resp.status_code == 429:
                    raise QuotaGeniusAtteint(resp.text[:200])
                resp.raise_for_status()
                for hit in (resp.json().get("response") or {}).get("hits") or []:
                    r = hit.get("result") or {}
                    artistes = [r.get("primary_artist") or {}]
                    artistes += (r.get("primary_artists") or []) + (r.get("featured_artists") or [])
                    for a in artistes:
                        if a.get("id") and (a.get("url") or "").strip().rstrip("/") == cible:
                            return Artist(name=a.get("name") or requete, genius_id=a["id"])
                obs.absent(f"{cible} absente des résultats de {requete!r}")
            except (requests.RequestException, ValueError, KeyError, TypeError) as e:
                if not isinstance(e, requests.RequestException):
                    obs.parse_error(f"réponse inexploitable : {e}")
                logger.warning(f"Recherche Genius échouée: {e}")
        return None

    def search_artist_candidates(self, artist_name: str, max_candidates: int = 6) -> list[Artist]:
        """
        Retourne les artistes candidats pour une recherche par nom.

        L'API Genius ne dispose pas d'endpoint de recherche d'artistes par nom.
        GET /search retourne uniquement des chansons (hits de type "song").
        On en extrait les primary_artist pour construire la liste de candidats.
        """
        candidates: list[Artist] = []
        seen_ids: set = set()
        artist_name_lower = artist_name.lower()

        with source_usage.observe(
            _SOURCE,
            label=f"recherche {artist_name}",
            voie="recherche d'artiste",
            absent_statuses=_ABSENT,
            hors_morceau=True,
        ) as obs:
            try:
                resp = source_usage.requests_get(
                    _SOURCE,
                    "https://api.genius.com/search",
                    params={"q": artist_name},
                    headers={"Authorization": f"Bearer {GENIUS_API_KEY}"},
                    timeout=10,
                )
                resp.raise_for_status()
                data = resp.json().get("response", {})
                hits = data.get("hits", [])
                logger.debug(f"Réponse API: {len(hits)} hits, clés response: {list(data.keys())}")
                if not hits:
                    obs.absent(f"aucun hit pour {artist_name!r}")

                for hit in hits:
                    result = hit.get("result", {})
                    primary = result.get("primary_artist", {})
                    artist_id = primary.get("id")
                    found_name = primary.get("name", "")
                    if artist_id and found_name and artist_id not in seen_ids:
                        seen_ids.add(artist_id)
                        candidates.append(Artist(name=found_name, genius_id=artist_id))
            except (requests.RequestException, ValueError, KeyError, TypeError) as e:
                # requests_get a déjà qualifié le transport ; ici on ne nomme que
                # les ruptures de FORME de la réponse.
                if not isinstance(e, requests.RequestException):
                    obs.parse_error(f"réponse inexploitable : {e}")
                logger.warning(f"Recherche Genius échouée: {e}")

        # Trier : correspondances exactes en premier, puis par proximité
        def _sort_key(a: Artist) -> int:
            n = a.name.lower()
            if n == artist_name_lower:
                return 0
            if n.startswith(artist_name_lower):
                return 1
            if artist_name_lower in n:
                return 2
            return 3

        candidates.sort(key=_sort_key)
        logger.info(f"🔍 {len(candidates)} candidats trouvés pour '{artist_name}'")
        return candidates[:max_candidates]

    def get_artist_songs(
        self,
        artist: Artist,
        max_songs: int | None = None,
        include_features: bool = False,
        prefill: bool = True,
        known_genius_ids: set | None = None,
        include_secondary: bool = False,
        roles_connus: dict | None = None,
        include_prods: bool = False,
        catalogue: frozenset[str] = frozenset(),
    ) -> list[Track]:
        """
        Récupère la liste des morceaux d'un artiste

        Args:
            artist: L'artiste dont récupérer les morceaux
            max_songs: Plafond DUR sur le nombre de morceaux. `None` (défaut) =
                ILLIMITÉ : un plafond ampute la discographie et des morceaux
                manquants sont des données manquantes. N'utiliser une valeur
                qu'en DEBUG (Kanye West déborde 2000).
            include_features: Si True, inclut les morceaux où l'artiste est en featuring
            prefill: Si True, appelle l'API détail (album + Spotify/YouTube media + relations).
            known_genius_ids: genius_id à exclure du prefill (mode MàJ). L'appelant
                y met les titres dont les données media (album/Spotify/YouTube) sont
                déjà complètes en base — les connus mais incomplets sont re-tentés.
            roles_connus: {genius_id: (kind, rôle)} déjà constatés en base (mode
                MàJ) : la vérification au détail des rôles secondaires n'est
                payée que pour les morceaux NOUVEAUX.
            include_prods: garder les morceaux où l'artiste est PRODUCTEUR — un
                statut à part (`participation.PROD`), séparé des autres rôles
                secondaires (`include_secondary`) depuis le 2026-09-25. La même
                lecture au détail décide des deux : l'option ne change que ce
                qu'on garde, pas ce que ça coûte.
            catalogue: titres de l'artiste qu'une plateforme distribue
                (`pages_genius.pistes_du_catalogue`), jamais « non-musique ».
        """
        tracks = MorceauxListes()

        try:
            logger.info(
                f"Récupération des morceaux de {artist.name} (include_features={include_features})"
            )

            if not artist.genius_id:
                logger.error(f"Pas d'ID Genius pour {artist.name}")
                return tracks

            # API officielle /artists/{id}/songs (l'ancien search_artist de
            # lyricsgenius passait par genius.com/api, bloqué en 403 depuis 2025)
            tracks = self._get_artist_songs_manual(
                artist,
                max_songs,
                include_features=include_features,
                include_secondary=include_secondary,
                roles_connus=roles_connus,
                include_prods=include_prods,
                catalogue=catalogue,
            )
            log_api("Genius", f"artist/{artist.genius_id}/songs", not tracks.coupee)

            # Pré-remplissage via l'endpoint détail : album + Spotify ID + YouTube
            if prefill:
                self._prefill_via_song_api(tracks, known_genius_ids=known_genius_ids)
            else:
                logger.info("⏭️ Détail des pages (album/media) non lu ici : laissé à l'appelant")

            logger.info(f"{len(tracks)} morceaux récupérés pour {artist.name}")
            return tracks

        except Exception:
            # Dernier ressort : les méthodes internes gèrent déjà leurs frontières
            # réseau/parse ; ce qui remonte ici est un bug d'orchestration → trace
            # complète dans errors.log, on rend les morceaux déjà collectés.
            logger.exception("Erreur lors de la récupération des morceaux")
            log_api("Genius", "artist/songs", False)
            return tracks

    def chansons_brutes(self, genius_id: int) -> list[dict] | None:
        """La liste `/artists/{id}/songs` COMPLÈTE d'un artiste, telle que Genius
        la sert (dicts de l'API, gardés dans le brut par la session) ; None si
        une page n'a pas répondu. Sert aux formations (`formations_genius`) :
        prouver leur ID et mesurer la part de chaque membre. Mêmes paramètres
        que la discographie, pour que le brut ne garde qu'une forme de requête.
        Seul `next_page` fait foi pour la pagination."""
        chansons: list[dict] = []
        page = 1
        while page:
            try:
                with source_usage.attempt(_SOURCE):
                    reponse = self.genius.artist_songs(
                        genius_id, sort="release_date", per_page=50, page=page
                    )
            except (requests.RequestException, ValueError, KeyError, TypeError) as e:
                logger.warning(
                    f"Liste Genius de l'artiste {genius_id} illisible (page {page}): {e}"
                )
                return None
            if not reponse or "songs" not in reponse:
                return None
            chansons.extend(s for s in reponse["songs"] or [] if isinstance(s, dict))
            page = reponse.get("next_page")
        return chansons

    def _extract_additional_metadata_from_raw(self, raw_data: dict) -> dict:
        """Extrait des métadonnées supplémentaires depuis les données brutes - VERSION CORRIGÉE"""
        metadata = {}

        try:
            # Album depuis les données brutes si pas déjà présent
            if raw_data.get("album"):
                album_data = raw_data["album"]
                if isinstance(album_data, dict) and album_data.get("name"):
                    metadata["album"] = album_data["name"]
                    metadata["_album_from_api"] = True

            # Date de sortie plus précise
            release_components = raw_data.get("release_date_components")
            if release_components:
                year = release_components.get("year")
                month = release_components.get("month", 1)
                day = release_components.get("day", 1)

                if year:
                    try:
                        metadata["release_date"] = datetime(year, month, day)
                        metadata["_release_date_from_api"] = True
                        logger.debug(f"Date complète depuis API: {year}-{month:02d}-{day:02d}")
                    except (ValueError, TypeError):
                        try:
                            metadata["release_date"] = datetime(year, 1, 1)
                            metadata["_release_date_from_api"] = True
                        except (ValueError, TypeError):
                            pass

            # Artiste principal pour les features
            primary_artist = raw_data.get("primary_artist")
            if primary_artist and isinstance(primary_artist, dict):
                metadata["primary_artist_name"] = primary_artist.get("name")

            # Artistes en featuring
            featured_artists = raw_data.get("featured_artists", [])
            if featured_artists:
                features = [artist.get("name") for artist in featured_artists if artist.get("name")]
                if features:
                    metadata["featured_artists"] = ", ".join(features)

            # Popularité
            stats = raw_data.get("stats", {})
            if "pageviews" in stats:
                metadata["popularity"] = stats["pageviews"]

            # URL de l'artwork
            art, _ = self._extract_song_art(raw_data)
            if art:
                metadata["artwork_url"] = art

        except (KeyError, IndexError, TypeError, ValueError, AttributeError) as e:
            logger.warning(f"Erreur lors de l'extraction des métadonnées: {e}")

        return metadata

    @staticmethod
    def _collect_artist_ids(lst) -> set:
        """Set des ids (int) d'une liste d'artistes Genius, robuste aux types."""
        out = set()
        for a in lst or []:
            if isinstance(a, dict) and a.get("id") is not None:
                try:
                    out.add(int(a["id"]))
                except (TypeError, ValueError):
                    pass
        return out

    @staticmethod
    def _primary_is_collab_with(primary_name: str, artist_name: str) -> bool:
        """
        True si la page artiste principale est une collaboration incluant
        l'artiste avec son nom EXACT (ex: "Limsa d'Aulnay & Isha" → True pour
        Isha, mais "Vasjan & ISHA!" → False car "ISHA!" ≠ "Isha").
        """
        if not primary_name or not artist_name:
            return False
        # Découper sur les séparateurs de collaboration
        parts = re.split(
            r"\s*(?:&|,|\+|\bet\b|\bx\b|\bfeat\.?\b|\bft\.?\b)\s*",
            primary_name,
            flags=re.IGNORECASE,
        )
        if len(parts) < 2:
            return False
        target = artist_name.strip().lower()
        return any(p.strip().lower() == target for p in parts)

    def _verify_artist_credit(self, song_id, artist_id, detail_out: dict | None = None):
        """
        Vérifie au détail (`genius.song`) si `artist_id` (id EXACT) est crédité
        sur le morceau, et renvoie la nature du crédit :
            ('primary', None) | ('feat', None) | ('secondary', '<rôle>') | None
        None = id absent des crédits (ex: 'ISHA!' ≠ notre Isha → à jeter).
        Le détail est autoritaire : il rattrape les feats sous-déclarés par la liste,
        et expose les rôles fins via `custom_performances` (Additional Vocals…).
        `detail_out` reçoit la fiche lue (clé `song`) : ses crédits sont posés
        sur le morceau sans second appel (`credits_genius_api`) ; ou
        `non_verifiee` quand la page n'a pas répondu — ce n'est pas « non crédité ».
        """
        if not song_id:
            return None
        try:
            with source_usage.attempt(_SOURCE):
                data = self.genius.song(song_id)
        # lyricsgenius lève un AssertionError quand le statut HTTP n'est ni 200 ni 204.
        except (requests.RequestException, AssertionError) as e:
            logger.warning(f"verify credit échec song {song_id}: {e}")
            if detail_out is not None:
                detail_out["non_verifiee"] = True
            return None
        song = (data or {}).get("song") or {}
        if detail_out is not None:
            detail_out["song"] = song
        try:
            aid = int(artist_id)
        except (TypeError, ValueError):
            aid = artist_id
        if aid in self._collect_artist_ids(song.get("primary_artists")):
            return ("primary", None)
        if aid in self._collect_artist_ids(song.get("featured_artists")):
            return ("feat", None)
        # La PRODUCTION d'abord (2026-09-25) : c'est un statut à part entière
        # (`participation.PROD`), et un seul rôle est retenu. Rangée après les
        # performances, elle se perdait dès que l'artiste avait AUSSI fait des
        # chœurs (67 fiches « Additional Vocals » dont les crédits disent
        # producteur, mesuré). Les autres rôles restent dans les crédits.
        if aid in self._collect_artist_ids(song.get("producer_artists")):
            return ("secondary", "Producer")
        perfs = [
            p
            for p in song.get("custom_performances") or []
            if isinstance(p, dict) and aid in self._collect_artist_ids(p.get("artists"))
        ]
        for perf in perfs:
            if map_role(perf.get("label") or "") in _PRODUCER_ROLES:
                return ("secondary", perf.get("label"))
        # Rôles fins (chant additionnel, chœurs, etc.)
        if perfs:
            return ("secondary", perfs[0].get("label") or "Contribution")
        if aid in self._collect_artist_ids(song.get("writer_artists")):
            return ("secondary", "Writer")
        return None

    def _get_artist_songs_manual(
        self,
        artist: Artist,
        max_songs: int | None,
        include_features: bool = False,
        include_secondary: bool = False,
        roles_connus: dict | None = None,
        include_prods: bool = False,
        catalogue: frozenset[str] = frozenset(),
    ) -> list[Track]:
        """Méthode manuelle de récupération (fallback) — gère aussi les featurings.

        include_secondary: si True, les morceaux où l'artiste n'est ni primary ni
        feat sont VÉRIFIÉS au détail (`genius.song`) ; gardés seulement si son id
        exact y est crédité, avec son rôle (`secondary_role`). Sinon ils sont jetés.
        """
        tracks = MorceauxListes()
        page = 1

        try:
            per_page = 50

            while max_songs is None or len(tracks) < max_songs:
                with source_usage.attempt(_SOURCE):
                    response = self.genius.artist_songs(
                        artist.genius_id, sort="release_date", per_page=per_page, page=page
                    )

                if not response or "songs" not in response:
                    tracks.coupee = f"page {page} sans liste"
                    break

                songs = response["songs"]
                if not songs:
                    break

                for song in songs:
                    # Traductions et livrets ne sont pas des morceaux (« A7
                    # [Livret] » portait l'ID Spotify et les streams d'« A7 »).
                    nature = page_non_morceau(song.get("title"), catalogue=catalogue)
                    if nature:
                        logger.info(f"⏭️ Page Genius écartée ({nature}) : {song.get('title')}")
                        continue
                    primary = song.get("primary_artist") or {}
                    is_feat = primary.get("id") != artist.genius_id
                    if is_feat and not include_features:
                        continue

                    secondary_role = None  # rempli si contribution secondaire (Additional Voices…)
                    detail: dict = {}  # fiche lue par la vérification, le cas échéant

                    if is_feat:
                        # L'API renvoie aussi les morceaux où l'artiste a un rôle
                        # secondaire (writer, producer...) ou est mal tagué.
                        # Garder : 1) VRAIS feats (id dans featured_artists),
                        # 2) co-primaires (id dans primary_artists), 3) collab par nom
                        # ("Limsa d'Aulnay & Isha" — mais PAS "Vasjan & ISHA!").
                        featured_ids = self._collect_artist_ids(song.get("featured_artists"))
                        # primary_artists (pluriel) = co-artistes principaux (collab) ;
                        # un co-primaire n'est PAS dans featured_artists → test par ID indispensable.
                        primary_ids = self._collect_artist_ids(song.get("primary_artists"))
                        try:
                            aid = int(artist.genius_id)
                        except (TypeError, ValueError):
                            aid = artist.genius_id
                        is_collab_page = self._primary_is_collab_with(
                            primary.get("name", ""), artist.name
                        )
                        if (
                            aid not in featured_ids
                            and aid not in primary_ids
                            and not is_collab_page
                        ):
                            if not (include_secondary or include_prods):
                                logger.debug(
                                    f"Ignoré (rôle secondaire/tag douteux): "
                                    f"{song.get('title')} — primary='{primary.get('name')}' "
                                    f"feat_ids={featured_ids} prim_ids={primary_ids} aid={aid}"
                                )
                                continue
                            # Mode rôles secondaires : on VÉRIFIE au détail que c'est
                            # bien NOTRE artiste (id exact) et on récupère son rôle.
                            # Rôle déjà constaté en base (MàJ) : un appel détail
                            # par morceau connu, à chaque run, faisait durer une
                            # MàJ de Travis Scott 20 à 40 min (2026-09-24).
                            verdict = (roles_connus or {}).get(song.get("id"))
                            if verdict is None:
                                verdict = self._verify_artist_credit(
                                    song.get("id"), artist.genius_id, detail_out=detail
                                )
                                time.sleep(DELAY_BETWEEN_REQUESTS)
                            if verdict is None and detail.get("non_verifiee"):
                                tracks.non_verifies.add(song.get("id"))
                                continue
                            if verdict is None:
                                logger.debug(
                                    f"Ignoré (non crédité au détail / id ≠): {song.get('title')} "
                                    f"— primary='{primary.get('name')}'"
                                )
                                continue
                            kind, role = verdict
                            if kind == "primary":
                                is_feat = False  # liste sous-déclarée → vrai primaire
                            elif kind == "feat":
                                is_feat = True  # vrai feat sous-déclaré par la liste
                            else:  # 'secondary'
                                est_prod = map_role(role or "") in _PRODUCER_ROLES
                                if not (include_prods if est_prod else include_secondary):
                                    logger.debug(
                                        f"Ignoré (rôle {role} non demandé): {song.get('title')}"
                                    )
                                    continue
                                is_feat = True
                                secondary_role = role
                                logger.info(
                                    f"🎙️ Rôle secondaire gardé: {song.get('title')} "
                                    f"— {artist.name} = {role}"
                                )

                    # e34 : l'astérisque finale du titre Genius marque un
                    # INÉDIT. Le constat est posé ICI, et le titre stocké en est
                    # débarrassé — au POINT D'ENTRÉE, donc les runs suivants
                    # rapprochent « Voldemort* » de notre « Voldemort » au lieu
                    # d'en créer un doublon (`save_track` apparie par
                    # (titre, artiste)). Un marqueur qu'on retire sans rien
                    # constater serait une information perdue ; un marqueur
                    # qu'on garde dans le titre en fabrique un doublon à chaque
                    # run. Il faut les deux gestes, au même endroit.
                    titre_brut = song.get("title") or ""
                    if not titre_sans_marqueur(titre_brut).strip():
                        # Page sans titre (Drake, `genius.com/Drake--lyrics`) :
                        # aucune fiche à en faire (2026-12-22).
                        logger.warning(f"Page Genius sans titre, ignorée : {song.get('url')}")
                        continue
                    track = Track(
                        title=titre_sans_marqueur(titre_brut),
                        artist=artist,
                        genius_id=song.get("id"),
                        genius_url=song.get("url"),
                        album=self._extract_album_from_song(song),
                        release_date=self._extract_release_date_from_song(song),
                        is_featuring=is_feat,
                    )
                    track.secondary_role = secondary_role
                    if detail.get("song"):
                        # Crédits PROVISOIRES de la fiche déjà lue (aucun appel de
                        # plus) : le scrape les remplacera.
                        credits_genius_api.poser(track, detail["song"])
                        self.declarer_apple_music(track, detail["song"])
                    if porte_le_marqueur(titre_brut):
                        track.unreleased = True
                    if track.release_date is not None:
                        # Genius est EN TÊTE de l'ordre `release_date`, et
                        # n'avait jamais écrit une observation : 2 016 `legacy`
                        # et 342 `deezer` en base, zéro `genius` (mesuré
                        # 2026-09-22). Il POSAIT la colonne sans se déclarer —
                        # troisième occurrence du corollaire du lot B : rendre
                        # un champ arbitrable oblige à reprendre CHACUNE de ses
                        # voies d'écriture.
                        track.observations.append(
                            Observation(
                                "release_date",
                                # À SA précision : « 2018 » quand Genius n'a que
                                # l'année, sans quoi son 1ᵉʳ janvier fabriqué
                                # battrait la vraie date de Deezer (il est en
                                # tête de l'ordre des sources).
                                self.precision_de_la_date(song)
                                or track.release_date.strftime("%Y-%m-%d"),
                                "genius",
                            )
                        )
                    album_data = song.get("album")
                    self.noter_signature_album(track, album_data)
                    if isinstance(album_data, dict) and album_data.get("name"):
                        track.release_observations.append(
                            ReleaseObservation(
                                title=titre_sans_marqueur(str(album_data["name"])),
                                source="genius",
                                external_release_id=album_data.get("id"),
                                external_track_id=track.genius_id,
                                release_date=self.date_de_l_album(album_data),
                                scope="appearance" if is_feat else "own",
                                confidence="identified" if album_data.get("id") else "suggested",
                            )
                        )
                    # Chantier « Media » : pochettes (morceau + album) sur le
                    # chemin réel. `album_cover_url` = transitoire (non persisté),
                    # consommé par media_enricher en fallback de Deezer.
                    art, album_cover = self._extract_song_art(song)
                    if art:
                        track.media.artwork_url = art
                    if album_cover:
                        track.album_cover_url = album_cover
                    if is_feat and primary.get("name"):
                        track.primary_artist_name = primary["name"]
                        logger.debug(
                            f"Featuring (fallback): {track.title} "
                            f"(artiste principal: {primary['name']})"
                        )

                    tracks.append(track)

                    # Aucune pause ici : le morceau vient de la page déjà lue, et
                    # `lyricsgenius` attend entre deux requêtes (`GENIUS_SLEEP_TIME`).
                    # Une seconde par morceau coûtait 65 min à Kanye West (2026-12-22).
                    if max_songs is not None and len(tracks) >= max_songs:
                        break

                # Pagination : SEUL `next_page` fait foi. Genius sert des pages
                # COURTES EN PLEIN MILIEU de la liste (SCH : 50, 50, 49, 49, 48,
                # 50, 33) ; s'arrêter sur `len(songs) < per_page` amputait la
                # discographie à la 1ʳᵉ page courte — SCH 149 morceaux sur 329,
                # Jazzy Bazz 148 sur 177. Cf. JOURNAL 2026-09-03.
                next_page = response.get("next_page")
                if not next_page:
                    break
                page = next_page

        except Exception as e:
            # Dernier ressort : boucle mêlant réseau lyricsgenius, parse du payload
            # et construction de Track → trace complète, on rend le partiel accumulé
            # ET on le dit : 50 fiches sur 400 passaient pour la liste entière.
            logger.exception("Erreur dans la méthode manuelle")
            tracks.coupee = f"page {page} : {type(e).__name__}"

        return tracks

    def _prefill_via_song_api(
        self, tracks: list[Track], known_genius_ids: set | None = None
    ) -> None:
        """
        Pré-remplit via l'endpoint détail `GET /songs/{id}` (la liste ne fournit
        ni album ni media) : album + **Spotify ID + URL YouTube** (depuis `media`).
        PRIMAIRES seulement, et seulement si une de ces données manque (peu
        d'appels en ré-import). Le scrape rattrape le reste.
        Le Spotify ID Genius fiabilise la chaîne audio (le scraper Google devient
        un vrai fallback).

        known_genius_ids : si fourni (mode MàJ), ces titres (déjà complets en base)
        sont exclus → l'API media/album n'est appelée que pour les nouveaux titres
        et les connus incomplets.
        """
        known = known_genius_ids or set()
        # Feats INCLUS depuis 2026-07-02 : leur media (Spotify ID / lien YouTube)
        # est nécessaire aux streams (étape feats YTM) et à l'affichage — les
        # attendre jusqu'à l'enrichissement laissait p.ex. Bitume Caviar 2 sans
        # lien YouTube. L'exclusion des "déjà complets" (mode MàJ) limite le coût.
        targets = [t for t in tracks if self._needs_song_api(t) and t.genius_id not in known]
        if not targets:
            if known:
                logger.info("🎫 Genius API : aucun nouveau morceau à enrichir (MàJ)")
            return
        n_feats = sum(1 for t in targets if t.is_featuring)
        logger.info(
            f"🎫 Genius API (album/Spotify/YouTube/relations) : "
            f"{len(targets)} morceau(x) dont {n_feats} feat(s)…"
        )
        n = 0
        for t in targets:
            if self.apply_song_metadata(t):
                n += 1
            time.sleep(DELAY_BETWEEN_REQUESTS)
        logger.info(f"🎫 Genius API : {n}/{len(targets)} morceau(x) enrichi(s)")

    @staticmethod
    def _needs_song_api(track: "Track") -> bool:
        """True si un appel détail est utile — `Track.detail_genius_a_lire`
        (album/Spotify/YouTube/relations manquants, détail non lu récemment).

        Un lien YouTube 'search_auto' (recherche persistée) compte comme manquant :
        Genius est prioritaire et doit pouvoir le remplacer par le lien officiel.
        """
        return track.detail_genius_a_lire()

    # Types de relation AMONT à conserver (ce qui a inspiré le morceau)
    _REL_UPSTREAM = {"samples", "interpolates", "cover_of", "remix_of"}

    @staticmethod
    def _extract_relationships(song: dict) -> list[dict[str, Any]]:
        """
        Relations « inspiré de » depuis `song_relationships` : on garde l'AMONT
        (samples/interpolates/cover_of/remix_of) + les traductions FR. On jette
        l'aval (sampled_in, *_by : ce que le morceau a engendré).
        """
        out = []
        for rel in song.get("song_relationships") or []:
            rtype = rel.get("relationship_type") or rel.get("type")
            songs = rel.get("songs") or []
            keep_fr = rtype == "translations"
            if rtype not in GeniusAPI._REL_UPSTREAM and not keep_fr:
                continue
            for s in songs:
                if not isinstance(s, dict):
                    continue
                if keep_fr and (s.get("language") or "").lower() != "fr":
                    continue
                relation = {
                    "type": "translation_fr" if keep_fr else rtype,
                    "title": s.get("title") or s.get("full_title"),
                    "artist": (s.get("primary_artist") or {}).get("name"),
                    "url": s.get("url"),
                }
                annee = annee_de(s)
                if annee:  # absente : la clé n'est pas posée (forme stockée inchangée)
                    relation["year"] = annee
                out.append(relation)
        return out

    def get_album_track_numbers(self, song_id: int) -> dict[int, int] | None:
        """Numéros de piste de l'album auquel appartient `song_id` : {song_id: n°}.

        Passe par l'**API authentifiée** (`api.genius.com`), pas par les endpoints
        web `genius.com/api/…` : ceux-là sont derrière Cloudflare et répondent 403
        depuis 2026-08 (cf. `get_album_tracks_from_url`). Deux appels :
        `GET /songs/{id}` pour l'album, puis `GET /albums/{id}/tracks`.

        Aucune URL à fournir : l'album se déduit de n'importe quel morceau déjà
        en base. Renvoie None si l'album est introuvable ou l'API en échec.
        """
        headers = {"Authorization": f"Bearer {GENIUS_API_KEY}"}
        try:
            resp = source_usage.requests_get(
                _SOURCE, f"https://api.genius.com/songs/{song_id}", headers=headers, timeout=20
            )
            resp.raise_for_status()
            album = ((resp.json().get("response") or {}).get("song") or {}).get("album") or {}
            album_id = album.get("id")
            if not album_id:
                logger.warning(f"Aucun album Genius pour le morceau #{song_id}")
                return None

            tr_resp = source_usage.requests_get(
                _SOURCE,
                f"https://api.genius.com/albums/{album_id}/tracks",
                headers=headers,
                params={"per_page": 50},
                timeout=20,
            )
            tr_resp.raise_for_status()
            raw = (tr_resp.json().get("response") or {}).get("tracks") or []
        except (requests.RequestException, ValueError, TypeError) as e:
            logger.error(f"Numéros de piste Genius (morceau #{song_id}) échoués: {e}")
            return None

        numbers = {}
        for entry in raw:
            sid = (entry.get("song") or {}).get("id")
            number = entry.get("number")
            if sid and number:
                numbers[int(sid)] = int(number)
        logger.info(
            f"🔢 Album Genius #{album_id} « {album.get('name')} » : "
            f"{len(numbers)} numéro(s) de piste"
        )
        return numbers

    @staticmethod
    def noter_signature_album(track: Track, album) -> None:
        """Qui signe l'album de la page : le morceau d'un autre sur un disque de
        l'artiste compte, sur le disque d'un autre non (`participation`, 2026-11-07)."""
        artiste = album.get("artist") if isinstance(album, dict) else None
        nom = artiste.get("name") if isinstance(artiste, dict) else None
        if nom:
            track.observations.append(Observation("album_artist", str(nom), "genius"))

    def album_du_morceau(self, song_id: int) -> dict | None:
        """L'album Genius d'un morceau : `{id, name, primary_artist_ids,
        release_date_for_display}` ; `{}` si Genius ne le range dans aucun
        album (cas normal : un single) ; None si la réponse est illisible.

        `primary_artist_ids` décide à QUI est l'album : une tracklist ne se
        complète que pour les projets de l'artiste, jamais pour la compilation
        ou l'album d'un autre où il n'est qu'invité."""
        headers = {"Authorization": f"Bearer {GENIUS_API_KEY}"}
        try:
            resp = source_usage.requests_get(
                _SOURCE, f"https://api.genius.com/songs/{song_id}", headers=headers, timeout=20
            )
            if resp.status_code == 429:
                raise QuotaGeniusAtteint(resp.text[:200])
            resp.raise_for_status()
            song = (resp.json().get("response") or {}).get("song") or {}
        except (requests.RequestException, ValueError) as e:
            logger.warning(f"Album du morceau Genius #{song_id} illisible : {e}")
            return None
        if not song:
            # 200 sans fiche : réponse illisible, pas « morceau sans album » — `{}`
            # serait mémorisé 180 jours par `tracklists_genius` (2026-09-28).
            logger.warning(f"Album du morceau Genius #{song_id} : réponse sans fiche")
            return None
        album = song.get("album")
        if not isinstance(album, dict) or not album.get("id"):
            return {}
        ids = self._collect_artist_ids(album.get("primary_artists"))
        artiste = album.get("artist") or {}
        if artiste.get("id"):
            ids.add(artiste["id"])
        return {
            "artist_name": artiste.get("name"),
            "id": album["id"],
            "name": album.get("name"),
            "primary_artist_ids": ids,
            "release_date_for_display": album.get("release_date_for_display"),
        }

    def fiche_album(self, album_id: int) -> dict | None:
        """La fiche `GET /albums/{id}` (clé `album`), qui porte les crédits
        d'ALBUM (`performance_groups` : Artwork, Photography…) — une lecture par
        album, jamais par morceau. Mesuré le 2026-11-20 sur 9 albums : l'API les
        rend tous, la page album n'est pas nécessaire (crawl évité).

        None = Genius a RÉPONDU que l'album n'existe pas (404). Sans réponse
        (réseau, 5xx, réponse illisible) : `SansReponse` — un échec n'est jamais
        un album sans crédits (`exiger_reponse`). 429 : `QuotaGeniusAtteint`."""
        album = None
        with source_usage.observe(
            _SOURCE,
            label=f"album {album_id}",
            voie="album",
            absent_statuses=(404,),
            hors_morceau=True,
        ) as obs:
            try:
                resp = source_usage.requests_get(
                    _SOURCE,
                    f"https://api.genius.com/albums/{int(album_id)}",
                    headers={"Authorization": f"Bearer {GENIUS_API_KEY}"},
                    timeout=20,
                )
                if resp.status_code == 429:
                    raise QuotaGeniusAtteint(resp.text[:200])
                if resp.status_code == 404:
                    obs.absent(f"album Genius {album_id} introuvable")
                else:
                    resp.raise_for_status()
                    lu = (resp.json().get("response") or {}).get("album")
                    if isinstance(lu, dict) and lu.get("id"):
                        album = lu
                    else:
                        obs.parse_error("réponse sans fiche d'album")
            except requests.RequestException as e:
                logger.warning(f"Fiche d'album Genius {album_id} : {e}")
            except (ValueError, AttributeError) as e:
                obs.parse_error(f"réponse inexploitable : {e}")
        if album is None:
            source_usage.exiger_reponse(obs)
        return album

    def tracklist_album(self, album_id: int) -> list[dict] | None:
        """Tracklist COMPLÈTE d'un album Genius : `[{number, disc_number, song}]`
        (song = payload morceau abrégé, crédités compris). Paginée par
        `next_page` (jamais par la taille d'une page — cf. `/artists/songs`).
        None si l'API échoue : une tracklist partielle passerait pour complète."""
        headers = {"Authorization": f"Bearer {GENIUS_API_KEY}"}
        pistes, page = [], 1
        try:
            while page:
                resp = source_usage.requests_get(
                    _SOURCE,
                    f"https://api.genius.com/albums/{album_id}/tracks",
                    headers=headers,
                    params={"per_page": 50, "page": page},
                    timeout=20,
                )
                if resp.status_code == 429:
                    raise QuotaGeniusAtteint(resp.text[:200])
                resp.raise_for_status()
                corps = resp.json().get("response") or {}
                lot = corps.get("tracks") or []
                if not lot:
                    break
                pistes += lot
                page = corps.get("next_page")
        except (requests.RequestException, ValueError) as e:
            logger.warning(f"Tracklist de l'album Genius #{album_id} illisible : {e}")
            return None
        return pistes

    def page_repond(self, genius_id, track_id: int | None = None) -> bool | None:
        """La page Genius existe-t-elle encore ? `GET /songs/{id}` : True s'il
        rend un morceau (200), False si Genius refuse (403, la page supprimée)
        ou ne rend rien, None sans réponse (réseau, autre erreur). Lu par la
        réactivation des pages supprimées (`services.pages_supprimees`)."""
        with source_usage.observe(
            _SOURCE,
            label=f"#{genius_id}",
            voie="détail d'une page",
            track_id=track_id,
            absent_statuses=_ABSENT,
        ) as obs:
            try:
                with source_usage.attempt(_SOURCE):
                    data = self.genius.song(genius_id)
            except requests.HTTPError as e:
                if (statut := _statut_http(e)) in _REPONSES_SANS_DETAIL:
                    obs.absent(
                        f"morceau #{genius_id} : {_REPONSES_SANS_DETAIL[statut]}", repondu=True
                    )
                    return False
                logger.warning(f"genius.song échec #{genius_id}: {e}")
                return None
            except (requests.RequestException, AssertionError) as e:
                logger.warning(f"genius.song échec #{genius_id}: {e}")
                return None
            if not (data or {}).get("song"):
                obs.absent(f"morceau #{genius_id} sans détail")
                return False
            return not self.page_doublon(data["song"])

    @staticmethod
    def page_doublon(song: dict) -> bool:
        """PUR. Une page que Genius a retirée comme DOUBLON sans la supprimer :
        rendue à un « Deleted Artist », « dup » ajouté au titre (Kanye West
        « UNCLE [V11] dup », 2026-12-19). Les deux signes : le compte d'un
        interprète peut être supprimé sans que son morceau le soit."""
        interprete = (song.get("primary_artist") or {}).get("name") or ""
        titre = song.get("title") or ""
        return bool(
            re.match(r"deleted artist\b", interprete, re.IGNORECASE)
            and re.search(r"\bdup$", titre.strip(), re.IGNORECASE)
        )

    def apply_song_metadata(self, track: "Track") -> bool:
        """
        UN appel `GET /songs/{id}` → pose album + Spotify ID + YouTube (depuis
        `media`) + relations amont (si manquants). Réutilisé pour les primaires
        (import) ET les feats (avant ReccoBeats, à l'enrichissement).
        Returns True si quelque chose a été posé.
        """
        if not track.genius_id:
            return False
        with source_usage.observe(
            _SOURCE,
            label=track.title,
            voie="détail d'une page",
            track_id=track.id,
            absent_statuses=_ABSENT,
        ) as obs:
            try:
                with source_usage.attempt(_SOURCE):
                    data = self.genius.song(track.genius_id)
            except requests.HTTPError as e:
                if (statut := _statut_http(e)) in _REPONSES_SANS_DETAIL:
                    # Refus DÉFINITIF de Genius (403, « Sorry, you're not allowed
                    # to do that ») ou page supprimée (404) : une RÉPONSE, donc
                    # un constat daté. Re-testé le 2026-11-23 : 290 / 290 pages
                    # toujours en 403. `repondu=True` : la tentative, elle, est
                    # notée en échec, et sans lui l'échec l'emportait — le
                    # suivi gardait la fiche « injoignable » et chaque run la
                    # redemandait (2026-11-26 : 8 fiches à 3 à 8 échecs).
                    logger.info(f"genius.song : pas de détail ({statut}) pour '{track.title}'")
                    obs.absent(
                        f"morceau #{track.genius_id} : {_REPONSES_SANS_DETAIL[statut]}",
                        repondu=True,
                    )
                    track.genius_detail_checked_at = datetime.now().isoformat(timespec="seconds")
                    return False
                logger.warning(f"genius.song échec '{track.title}': {e}")
                return False
            except (requests.RequestException, AssertionError) as e:
                logger.warning(f"genius.song échec '{track.title}': {e}")
                return False
            if not data:
                obs.absent(f"morceau #{track.genius_id} sans détail")
            if source_usage.a_repondu(obs):
                # Constat daté (e45) : Genius a RÉPONDU, même pour ne rien dire.
                track.genius_detail_checked_at = datetime.now().isoformat(timespec="seconds")
        song = (data or {}).get("song") or {}
        changed = False

        album = song.get("album")
        name = album.get("name") if isinstance(album, dict) else None
        album_id = album.get("id") if isinstance(album, dict) else None
        self.noter_signature_album(track, album)
        if name and not track.album and not track.album_override:  # édition manuelle respectée
            # Le marqueur d'inédit se retire de la FICHE comme de l'observation :
            # seule l'observation l'était, et « 13* » vivait dans `tracks.album`
            # face à « 13 » dans `releases` (2026-09-24).
            track.album = titre_sans_marqueur(str(name))
            track._album_from_api = True
            track.release_observations.append(
                ReleaseObservation(
                    title=track.album,
                    source="genius",
                    external_release_id=album_id,
                    external_track_id=track.genius_id,
                    release_date=self.date_de_l_album(album),
                    scope="appearance" if track.is_featuring else "own",
                    confidence="identified" if album_id else "suggested",
                )
            )
            changed = True

        if self.declarer_apple_music(track, song):
            changed = True
        sid, yt = self._extract_media(song)
        # Le lien media de Genius n'est pas plus sûr qu'un autre : 3,1 % du stock
        # historique — largement du `genius_media` — désigne un artiste étranger
        # (mesuré 2026-09-08). Le contrôle coûte UNE requête légère sur l'embed,
        # sans navigateur, et seulement quand un ID est proposé.
        # Règle 2 (2026-11-22) : l'ID d'une parution postérieure (réédition,
        # réenregistrement — *92.2012* de Kery James) exige une durée
        # indépendante à ± 2 s.
        if (
            sid
            and not track.spotify_id
            and valider_identite(track, sid, exiger_preuve_si_posterieur=True)
        ):
            track.spotify_id = sid
            track.add_spotify_id(sid, source="genius_media")
            track._spotify_from_api = True
            changed = True
        # Genius pose le lien si absent, et remplace un 'search_auto'. MAIS
        # respecte un lien 'manual' (choix explicite de l'utilisateur, priorité max).
        _yt_src = track.youtube_url_source
        if yt and _video_refusee(track, yt):
            yt = None  # rejetée à la main (✖️) : Genius ne la repose pas
        if yt and _yt_src != "manual" and (not track.youtube_url or _yt_src != "genius_media"):
            track.youtube_url = yt
            track.youtube_url_source = "genius_media"
            track._youtube_from_api = True
            changed = True

        rels = self._extract_relationships(song)
        if rels and not track.relationships:
            track.relationships = rels
            # `save_track` n'écrit plus la colonne : c'est
            # `DataManager.record_pending` qui l'enregistre après le save.
            track._relationships_pending = True
            changed = True
        elif rels:
            # Relations déjà posées : seule l'année manquante s'ajoute (2026-11-20).
            datees = dater_relations(track.relationships, rels)
            if datees is not None:
                track.relationships = datees
                track._relationships_pending = True
                changed = True

        # Version d'un TIERS d'un morceau de l'artiste (cover / remix) : Genius
        # le dit par la relation, la fiche restait en « Writer ».
        role = role_de_version(
            track.relationships, track.artist.name if track.artist else "", track.secondary_role
        )
        if role and role != track.secondary_role:
            track.secondary_role = role
            changed = True

        # Anecdote : la description de l'API garde ses PARAGRAPHES, la page les
        # aplatissait (`_extract_anecdotes_bs4`). Posée quand la fiche n'en a
        # pas, ou quand elle est plus complète.
        bio = reparer_c1((song.get("description") or {}).get("plain") or "").strip()
        if bio and bio != "?" and bio != track.anecdotes and len(bio) >= len(track.anecdotes or ""):
            track.anecdotes = bio
            changed = True

        # Chantier « Media » : pochettes (morceau + album). Transitoires, non
        # persistées (aucune colonne) → ne comptent PAS dans `changed` (pas de
        # save déclenché pour elles), simplement disponibles pour media_enricher.
        # Crédits PROVISOIRES (source `genius_api`) : gratuits, la fiche est
        # déjà lue ; jamais sur un morceau scrapé, que le scrape remplacera.
        if credits_genius_api.poser(track, song):
            changed = True

        art, album_cover = self._extract_song_art(song)
        if art and not track.media.artwork_url:
            track.media.artwork_url = art
        if album_cover:
            track.album_cover_url = album_cover

        return changed

    # ── Import d'un album par URL (vue Albums) ────────────────────────────────
    # Sert à AJOUTER les morceaux absents de la base (ceux aux paroles
    # incomplètes, que `/artists/{id}/songs` omet — « Vas-y chante » : 2/14).
    #
    # CASSÉ du 2026-08-24 au 2026-09-15 : la résolution URL → id passait par
    # `genius.com/api/search/album`, derrière Cloudflare (403). L'API
    # AUTHENTIFIÉE n'a pas de recherche d'album (`/search/album`, `/search/multi`
    # et `/artists/{id}/albums` rendent 403 « forbidden for current scope »,
    # mesuré), mais une route INDIRECTE existe : `/search` rend des MORCEAUX,
    # `/songs/{id}` porte `song.album.url`, et `/albums/{id}` + `/albums/{id}/
    # tracks` passent. Mesuré sur Josman « M.A.N » : trouvé au 2ᵉ détail avec
    # la requête « Josman M.A.N » ; le slug entier (7 mots) ne rendait aucun hit
    # du bon artiste — d'où des requêtes de plus en plus COURTES, et le filtre
    # GRATUIT sur `primary_artist` du hit avant tout appel détail.
    # (Ne PAS regexer `albums/\d+` dans le HTML d'une page : le premier id venu
    # appartient aux albums recommandés.)

    #: Détails `/songs/{id}` au plus par requête de recherche (~1 s chacun).
    _ALBUM_MAX_DETAILS = 10

    @staticmethod
    def _album_url_parts(album_url: str) -> tuple[str, str, str] | None:
        """(url normalisée, slug artiste, slug album) ou None si ce n'est pas
        une URL d'album Genius."""
        url = (album_url or "").split("?")[0].strip().rstrip("/")
        marqueur = "/albums/"
        if marqueur not in url:
            return None
        reste = url.split(marqueur, 1)[1]
        if "/" not in reste:
            return None
        artiste, album = reste.split("/", 1)
        if not artiste or not album or "/" in album:
            return None
        return url, artiste, album

    @staticmethod
    def _album_queries(artiste_slug: str, album_slug: str) -> list[str]:
        """Requêtes `/search` candidates, de la plus précise à la plus courte.

        Les slugs perdent la ponctuation (« M.A.N » → « M-a-n ») : on cherche
        par MOTS. Le slug entier noie souvent la recherche ; on retente avec
        les 3 puis les 2 premiers mots de l'album, puis l'artiste seul."""
        artiste = artiste_slug.replace("-", " ")
        mots = [m for m in album_slug.split("-") if m]
        requetes = []
        for n in (len(mots), 3, 2, 0):
            q = " ".join([artiste, *mots[:n]]).strip()
            if q and q not in requetes:
                requetes.append(q)
        return requetes

    @staticmethod
    def _meme_artiste(hit: dict, artiste_slug: str) -> bool:
        """`primary_artist` du hit ≈ slug d'artiste de l'URL (par mots entiers,
        insensible à la casse et aux tirets)."""
        from src.utils.title_matching import names_match_as_words

        nom = ((hit.get("result") or {}).get("primary_artist") or {}).get("name") or ""
        return names_match_as_words(nom, artiste_slug.replace("-", " "))

    def _resolve_album_id(self, url: str, artiste_slug: str, album_slug: str) -> int | None:
        """URL d'album → id, via les morceaux : `/search` puis `/songs/{id}`
        jusqu'à ce que `song.album.url` soit l'URL demandée."""
        headers = {"Authorization": f"Bearer {GENIUS_API_KEY}"}
        wanted = url.lower()
        vus: set[int] = set()
        for q in self._album_queries(artiste_slug, album_slug):
            try:
                resp = source_usage.requests_get(
                    _SOURCE,
                    "https://api.genius.com/search",
                    params={"q": q},
                    headers=headers,
                    timeout=20,
                )
                resp.raise_for_status()
                hits = (resp.json().get("response") or {}).get("hits") or []
            except (requests.RequestException, ValueError, TypeError) as e:
                logger.error(f"Recherche Genius « {q} » échouée: {e}")
                return None
            details = 0
            for hit in hits:
                if details >= self._ALBUM_MAX_DETAILS:
                    break
                sid = (hit.get("result") or {}).get("id")
                if not sid or sid in vus or not self._meme_artiste(hit, artiste_slug):
                    continue
                vus.add(sid)
                details += 1
                try:
                    s_resp = source_usage.requests_get(
                        _SOURCE, f"https://api.genius.com/songs/{sid}", headers=headers, timeout=20
                    )
                    s_resp.raise_for_status()
                    album = ((s_resp.json().get("response") or {}).get("song") or {}).get(
                        "album"
                    ) or {}
                except (requests.RequestException, ValueError, TypeError) as e:
                    logger.warning(f"Détail Genius #{sid} échoué: {e}")
                    continue
                if (album.get("url") or "").split("?")[0].rstrip("/").lower() == wanted:
                    logger.info(
                        f"🎼 Album Genius résolu : {url} → #{album.get('id')} "
                        f"(requête « {q} », {details} détail(s))"
                    )
                    return album.get("id")
        logger.error(f"Album introuvable via /search : {url} ({len(vus)} morceau(x) examinés)")
        return None

    def get_album_tracks_from_url(self, album_url: str) -> dict[str, Any] | None:
        """Tracklist COMPLÈTE d'un album Genius depuis son URL publique.

        Returns:
            {'album': {id, name, artist, release_date, url, cover_art_url},
             'tracks': [{genius_id, title, track_number, primary_artist, url,
                         lyrics_state, song_art_image_url}],
             'fiche': l'album à la forme d'`album_du_morceau`,
             'pistes': la tracklist brute (`tracklist_album`)}
            ou None si introuvable.
        """
        parts = self._album_url_parts(album_url)
        if parts is None:
            logger.error(f"URL d'album Genius invalide: {album_url!r}")
            return None
        url, artiste_slug, album_slug = parts

        with source_usage.observe(
            _SOURCE,
            label=f"album:{artiste_slug}/{album_slug}",
            voie="album par adresse",
            hors_morceau=True,
        ) as obs:
            album_id = self._resolve_album_id(url, artiste_slug, album_slug)
            if not album_id:
                obs.absent("aucun morceau de la recherche ne mène à cet album")
                return None

            headers = {"Authorization": f"Bearer {GENIUS_API_KEY}"}
            try:
                alb_resp = source_usage.requests_get(
                    _SOURCE,
                    f"https://api.genius.com/albums/{album_id}",
                    headers=headers,
                    timeout=20,
                )
                alb_resp.raise_for_status()
                album = (alb_resp.json().get("response") or {}).get("album") or {}
                # Paginée par `next_page` : 50 pistes au plus étaient lues.
                raw_tracks = self.tracklist_album(album_id)
            except (
                requests.RequestException,
                QuotaGeniusAtteint,
                ValueError,
                KeyError,
                TypeError,
            ) as e:
                logger.error(f"Tracklist album Genius {album_id} échouée: {e}")
                return None
            if raw_tracks is None:
                return None  # `tracklist_album` l'a dit

        tracks = []
        for t in raw_tracks:
            song = t.get("song") or {}
            if not song.get("id"):
                continue
            tracks.append(
                {
                    "genius_id": song["id"],
                    "title": song.get("title"),
                    "track_number": t.get("number"),
                    "primary_artist": (song.get("primary_artist") or {}).get("name"),
                    "url": song.get("url"),
                    "lyrics_state": song.get("lyrics_state"),
                    # Chantier « Media » : pochette du morceau (transitoire).
                    "song_art_image_url": song.get("song_art_image_url"),
                }
            )

        logger.info(
            f"🎼 Album Genius '{album.get('name')}' (#{album_id}) : "
            f"{len(tracks)} morceau(x), dont "
            f"{sum(1 for t in tracks if t['lyrics_state'] != 'complete')} sans paroles complètes"
        )
        return {
            "album": {
                "id": album_id,
                "name": album.get("name"),
                "artist": (album.get("artist") or {}).get("name"),
                "release_date": album.get("release_date"),
                "url": url,
                # Chantier « Media » : pochette de l'album (transitoire).
                "cover_art_url": album.get("cover_art_url"),
            },
            "tracks": tracks,
            "fiche": {
                "artist_name": (album.get("artist") or {}).get("name"),
                "id": album_id,
                "name": album.get("name"),
                "primary_artist_ids": self._collect_artist_ids(album.get("primary_artists"))
                | self._collect_artist_ids([album.get("artist")]),
                "release_date": album.get("release_date"),
                "release_date_for_display": album.get("release_date_for_display"),
            },
            "pistes": raw_tracks,
        }

    @staticmethod
    def _extract_song_art(song: dict) -> tuple[str | None, str | None]:
        """(song_art_image_url, album_cover_art_url) depuis un song Genius.

        Chantier « Media » : la pochette du morceau (``song_art_image_url``) et,
        à défaut, celle de son album (``album.cover_art_url``). Consommé par
        `media_enricher` — jamais persisté en base.
        """
        if not isinstance(song, dict):
            return None, None
        art = song.get("song_art_image_url") or song.get("song_art_image_thumbnail_url")
        album = song.get("album")
        cover = album.get("cover_art_url") if isinstance(album, dict) else None
        # Sans pochette, Genius sert la PHOTO de l'artiste à sa place : ce n'est
        # pas une pochette (2 827 morceaux sur 10 730 du brut, 2026-11-03).
        photos = GeniusAPI._photos_des_artistes(song)
        return (None if art in photos else art), (None if cover in photos else cover)

    @staticmethod
    def _photos_des_artistes(song: dict) -> set[str]:
        """Les photos (profil et bandeau) des artistes crédités d'un song Genius."""
        artistes = [song.get("primary_artist")]
        for cle in ("primary_artists", "featured_artists"):
            artistes += song.get(cle) or []
        return {
            url
            for artiste in artistes
            if isinstance(artiste, dict)
            for url in (artiste.get("image_url"), artiste.get("header_image_url"))
            if url
        }

    def profil_artiste(self, genius_id) -> dict | None:
        """La clé `artist` de `GET /artists/{id}` (comptes de réseaux, autres
        noms, photo, description), None sur erreur. La session garde la
        réponse au brut (`profils_genius.profil_au_brut`)."""
        if not genius_id:
            return None
        try:
            with source_usage.attempt(_SOURCE):
                data = self.genius.artist(genius_id)
        except (requests.RequestException, AssertionError) as e:
            logger.warning(f"genius.artist({genius_id}) échec: {e}")
            return None
        artiste = (data or {}).get("artist")
        return artiste if isinstance(artiste, dict) else None

    def get_artist_image(self, genius_id) -> str | None:
        """URL de la photo de profil d'un artiste (`GET /artists/{id}` → image_url).

        Ignore les avatars par défaut de Genius (URL contenant ``default_avatar``,
        générique et sans intérêt). Renvoie None sur erreur ou avatar par défaut.
        """
        if not genius_id:
            return None
        try:
            with source_usage.attempt(_SOURCE):
                data = self.genius.artist(genius_id)
        except (requests.RequestException, AssertionError) as e:
            logger.warning(f"genius.artist({genius_id}) échec: {e}")
            return None
        image_url = ((data or {}).get("artist") or {}).get("image_url")
        if not image_url or "default_avatar" in image_url:
            return None
        return image_url

    @staticmethod
    def declarer_apple_music(track: "Track", song: dict) -> bool:
        """L'`apple_music_id` de la fiche est DÉCLARÉ, jamais posé : Genius en
        porte des faux (« Gold Digger » de Kanye → Beau Monga) ; l'étape
        Identité le vérifie par iTunes (lot B6, 2026-09-29)."""
        am = song.get("apple_music_id") if isinstance(song, dict) else None
        if not am or track.apple_music_id:
            return False
        track.observations.append(Observation(CHAMP_APPLE_PROPOSE, str(am), "genius"))
        return True

    @staticmethod
    def _extract_media(song: dict):
        """(spotify_id, youtube_url) depuis le tableau `media` d'un song Genius."""
        sid = yt = None
        for m in song.get("media") or []:
            if not isinstance(m, dict):
                continue
            prov = (m.get("provider") or "").lower()
            url = m.get("url") or ""
            if prov == "spotify" and not sid:
                uri = m.get("native_uri") or ""
                if "spotify:track:" in uri:
                    sid = uri.split("spotify:track:")[1].split("?")[0].strip()
                elif "open.spotify.com/track/" in url:
                    sid = url.split("/track/")[1].split("?")[0].split("/")[0].strip()
            elif prov == "youtube" and not yt:
                yt = url or None
        return sid, yt

    def _extract_album_from_song(self, song: dict) -> str | None:
        """Extrait l'album depuis les données de l'API.

        L'astérisque d'inédit marque aussi des DISQUES (« D9* », « ESCAPISM* »)
        et elle est retirée ici, au même point d'entrée que pour les titres de
        morceaux. Elle ne fabrique PAS de doublon — `cle_album` la normalise
        déjà — mais un titre qui la garde empêche toute recherche de disque
        chez un distributeur le jour où le projet sort, et laisse une
        convention étrangère non traitée dans nos données.

        ⚠️ Le constat d'inédit ne se propage PAS aux morceaux de ce disque :
        mesuré, 6 des 14 sont déjà sortis (cf. `inedits`).
        """
        try:
            album_data = song.get("album")
            if album_data and isinstance(album_data, dict):
                album_name = album_data.get("name")
                if album_name:
                    return titre_sans_marqueur(album_name)
        except (KeyError, TypeError, AttributeError) as e:
            logger.warning(f"Erreur lors de l'extraction de l'album: {e}")
        return None

    @staticmethod
    def precision_de_la_date(song: dict) -> str | None:
        """La date de sortie Genius À SA PRÉCISION : « 2018 », « 2018-05 » ou
        « 2018-05-14 ».

        `release_date_components` peut n'avoir que l'année, et
        `_extract_release_date_from_song` rend alors `datetime(année, 1, 1)` —
        un 1ᵉʳ janvier fabriqué que rien ne distingue d'un vrai (719 dates en
        base sont dans ce cas). Comme Genius est EN TÊTE de l'ordre des
        sources, déclarer ce faux jour ferait perdre le « 2018-05-02 » que
        Deezer connaît.

        **Un `datetime` ne porte pas sa précision** : seule la SOURCE sait ce
        qu'elle a vu, et c'est ici qu'elle le dit. La colonne, elle, reste une
        date complète — c'est `dates.completer` qui la fabrique à l'arbitrage.
        """
        composants = song.get("release_date_components")
        if not isinstance(composants, dict):
            return GeniusAPI._precision_du_detail(song)
        annee = composants.get("year")
        if not annee:
            return None
        mois, jour = composants.get("month"), composants.get("day")
        try:
            if mois and jour:
                return f"{int(annee):04d}-{int(mois):02d}-{int(jour):02d}"
            if mois:
                return f"{int(annee):04d}-{int(mois):02d}"
            return f"{int(annee):04d}"
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _precision_du_detail(song: dict) -> str | None:
        """La même date, lue sur une réponse de DÉTAIL `/songs/{id}`.

        Le détail n'a PAS `release_date_components` (mesuré 2026-10-10) :
        `release_date` n'y est renseigné que pour une date COMPLÈTE, une date
        partielle ne vit que dans `release_date_for_display` (« 2011 »,
        « February 2006 », toujours en anglais).
        """
        complete = song.get("release_date")
        if isinstance(complete, str) and _DATE_ISO.fullmatch(complete):
            return complete
        affichee = song.get("release_date_for_display")
        if not isinstance(affichee, str):
            return None
        affichee = affichee.strip()
        if re.fullmatch(r"\d{4}", affichee):
            return affichee
        mois_annee = re.fullmatch(r"([A-Za-z]+) (\d{4})", affichee)
        if mois_annee and mois_annee.group(1).lower() in _MOIS_ANGLAIS:
            mois = _MOIS_ANGLAIS.index(mois_annee.group(1).lower()) + 1
            return f"{mois_annee.group(2)}-{mois:02d}"
        complete = re.fullmatch(r"([A-Za-z]+) (\d{1,2}), (\d{4})", affichee)
        if complete and complete.group(1).lower() in _MOIS_ANGLAIS:
            mois = _MOIS_ANGLAIS.index(complete.group(1).lower()) + 1
            return f"{complete.group(3)}-{mois:02d}-{int(complete.group(2)):02d}"
        return None

    @staticmethod
    def date_de_l_album(album) -> str | None:
        """La date de sortie de l'ALBUM que Genius range sous un morceau, à sa
        précision (« December 24, 2021 », « 2011 »). L'observation de parution
        portait la date du MORCEAU, et la parution garde la plus ancienne vue :
        *C.P.C.D.M.C, Vol. 2* de Swift Guad (2021) restait datée du 23/09/2012,
        date de distributeur d'un de ses morceaux (2026-11-26). Sans date
        d'album, la parution reste sans date : celle du morceau ne la remplace
        jamais (décision utilisateur 2026-12-22)."""
        if not isinstance(album, dict):
            return None
        return GeniusAPI._precision_du_detail(
            {
                "release_date": album.get("release_date"),
                "release_date_for_display": album.get("release_date_for_display"),
            }
        )

    def _extract_release_date_from_song(self, song: dict) -> datetime | None:
        """Extrait la date de sortie depuis les données de l'API.

        Rend TOUJOURS un `datetime` (les appelants posent la colonne, qui est
        une date complète) ; la précision réellement connue vit dans
        `precision_de_la_date`, et c'est elle qu'on déclare en observation.
        """
        try:
            release_components = song.get("release_date_components")
            if release_components:
                year = release_components.get("year")
                month = release_components.get("month")
                day = release_components.get("day")

                if year:
                    if month and day:
                        return datetime(year, month, day)
                    else:
                        return datetime(year, 1, 1)

        except (KeyError, TypeError, ValueError, AttributeError) as e:
            logger.warning(f"Erreur lors de l'extraction de la date: {e}")

        return None
