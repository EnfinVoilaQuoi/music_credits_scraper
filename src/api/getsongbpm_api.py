"""
GetSongBPM API - Corrigé selon documentation officielle
API Documentation: https://getsongbpm.com/api
Récupère: BPM, Key, Mode, Time Signature, Danceability, Acousticness
IMPORTANT: Backlink obligatoire vers getsongbpm.com pour usage gratuit
"""

import asyncio
import os
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

import httpx
import requests

if TYPE_CHECKING:
    from src.api.async_http import AsyncHttpSession

# Fix encodage Windows pour les emojis
if sys.platform == "win32" and "pytest" not in sys.modules:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from src.config import CACHES_DIR
from src.observability import source_usage
from src.persistence import brut
from src.utils.fichiers_json import CacheEspace, lire_cache

# Import logger
from src.utils.logger import get_logger
from src.utils.title_matching import either_contains_as_words, normalize_name
from src.utils.version_descriptors import meme_disque, meme_version_mesuree, titre_generique

logger = get_logger(__name__)

#: Clé de `source_health.SOURCES` sous laquelle cet usage est compté.
_SOURCE = "getsongbpm"

# En-têtes par requête pour la voie async : l'AsyncHttpSession est PARTAGÉE
# (UA httpx par défaut) → on repasse l'UA/Accept du client sync par requête
# (cf. self.session.headers de la voie sync). Sans effet observé, alignement
# préventif si l'API se met à filtrer par User-Agent.
_ASYNC_HEADERS = {"Accept": "application/json", "User-Agent": "GetSongBPM-Python-Client/2.0"}


@dataclass
class SongData:
    """Structure de données pour les métadonnées musicales"""

    artist: str
    title: str
    song_id: str | None = None
    bpm: int | None = None
    key: str | None = None
    mode: str | None = None  # "major" ou "minor"
    time_signature: str | None = None
    open_key: str | None = None  # Notation Traktor
    danceability: int | None = None
    acousticness: int | None = None
    genres: list[str] | None = None
    error: str | None = None


class GetSongBPMFetcher:
    """Client API GetSongBPM - Version conforme à la documentation officielle"""

    # URLs correctes selon la documentation (MAJ 2024)
    BASE_URL = "https://api.getsong.co"

    # Rate limiting (3000 requêtes/heure max)
    RATE_LIMIT_DELAY = 1.2  # ~1.2s entre requêtes = ~3000/heure max
    MAX_RETRIES = 3

    def __init__(self, api_key: str | None = None, cache_file: str | None = None):
        """
        Initialise le client GetSongBPM

        Args:
            api_key: Clé API (optionnel si GETSONGBPM_API_KEY définie en variable d'environnement)
            cache_file: Fichier de cache JSON
        """
        # Charger la clé API depuis l'environnement si non fournie
        self.api_key = api_key or os.getenv("GETSONGBPM_API_KEY")

        if not self.api_key:
            raise ValueError(
                "API Key obligatoire! Définissez GETSONGBPM_API_KEY en variable "
                "d'environnement ou passez api_key au constructeur. "
                "Obtenez votre clé sur: https://getsongbpm.com/api"
            )
        # Ancré sur la racine du projet, pas sur le dossier courant.
        self.cache_file = cache_file or str(CACHES_DIR / "getsongbpm_cache.json")
        self.cache = self._load_cache()
        self._ecriture = CacheEspace(self.cache_file)
        self.session = requests.Session()
        # Le brut (chantier E) : gardé, rejouable hors ligne.
        brut.garder_session(self.session, _SOURCE)

        # NB : l'auth passe UNIQUEMENT par le paramètre d'URL `api_key` (vérifié).
        # Le header `X-API-KEY` seul renvoie 401 → inutile, retiré pour éviter la confusion.
        self.session.headers.update(
            {"Accept": "application/json", "User-Agent": "GetSongBPM-Python-Client/2.0"}
        )

    @staticmethod
    def _parse_tempo(value) -> int | None:
        """
        L'API renvoie parfois `tempo` en string (ex. "220") malgré la doc qui
        l'annonce en int → cast robuste. Retourne None si non numérique/absent.
        """
        if value is None:
            return None
        try:
            return int(round(float(value)))
        except (ValueError, TypeError):
            return None

    def _load_cache(self) -> dict:
        """Charge le cache depuis le fichier"""
        return lire_cache(self.cache_file)

    def _save_cache(self, *, fin: bool = False):
        """Sauvegarde le cache, au plus toutes les 30 s (`CacheEspace`) ; `fin` :
        ce qui attendait."""
        try:
            (self._ecriture.terminer if fin else self._ecriture.ecrire)(self.cache)
        except (OSError, TypeError) as e:
            logger.warning(f"GetSongBPM : échec de sauvegarde du cache : {e}")

    def _get_cache_key(self, artist: str, title: str, album: str | None = None) -> str:
        """Génère une clé de cache unique.

        Un titre GÉNÉRIQUE y ajoute son disque : « josman::intro » servait la
        même entrée — celle de « Doigt d'honneur (Intro) » — à toutes les Intro
        de Josman (2026-10-13)."""
        cle = f"{artist.lower().strip()}::{title.lower().strip()}"
        if titre_generique(title):
            cle += f"::{(album or '').lower().strip()}"
        return cle

    def _extract_mode_from_key(self, key_of: str) -> str:
        """
        Extrait le mode (major/minor) depuis la notation de clé

        Args:
            key_of: Clé en notation anglaise (ex: "Em", "C", "F#")

        Returns:
            "major" ou "minor"
        """
        if not key_of:
            return None

        # Minuscule à la fin = mineur (ex: "Em", "Dm", "F#m")
        if key_of.endswith("m"):
            return "minor"
        else:
            return "major"

    @staticmethod
    def _norm(s: str) -> str:
        """Normalise pour comparaison : apostrophes, accents, casse, espaces."""
        import unicodedata

        s = s or ""
        for apo in ("’", "‘", "`", "´"):
            s = s.replace(apo, "'")
        s = unicodedata.normalize("NFKD", s)
        s = "".join(c for c in s if not unicodedata.combining(c))
        return " ".join(s.lower().strip().split())

    def _select_hit(
        self,
        hits: list,
        artist: str,
        title: str,
        album: str | None = None,
        garde=None,
        refusees: frozenset[str] | set[str] = frozenset(),
    ) -> dict | None:
        """
        Choisit le meilleur hit 'song' dont l'ARTISTE correspond (ancre stricte).
        Évite le `search[0]` aveugle : avec type='both', le 1er résultat peut être
        un objet artiste (sans tempo) → BPM None / mauvais morceau.

        Un titre GÉNÉRIQUE (« Intro », « Skit #1 ») ne désigne une piste que dans
        SON disque : le hit doit porter l'album de la fiche. Mesuré le
        2026-10-13 : 5 des 13 titres génériques vérifiables avaient le BPM d'un
        homonyme (les Skit de Kanye, l'Intro de Josman).

        Un hit à l'année de la JUMELLE de la fiche (`garde`,
        `titre_annee.GardeAnnee`) n'est pas candidat : « Suzy » de Diam's
        portait les mesures de « Suzy 2003 » (2026-10-27). L'API ne donne pas de
        durée : seule la durée indépendante de la jumelle peut le sauver. Une
        chanson REFUSÉE pour la fiche (`refusees`, ID GetSongBPM retirés) non
        plus : la suivante la remplace.
        """
        generique = titre_generique(title)
        na, nt = self._norm(artist), self._norm(title)
        best = None
        for h in hits:
            if not isinstance(h, dict):
                continue
            # Doit être un objet 'song' : titre + (tempo ou key_of)
            if "title" not in h or not ("tempo" in h or "key_of" in h):
                continue
            # Nom d'artiste du hit (objet, liste ou string)
            ha = h.get("artist")
            if isinstance(ha, dict):
                ha_name = ha.get("name", "")
            elif isinstance(ha, list) and ha:
                ha_name = ha[0].get("name", "") if isinstance(ha[0], dict) else str(ha[0])
            else:
                ha_name = str(ha or "")
            if self._norm(ha_name) != na:
                continue  # artiste = ancre stricte
            # Même VERSION (règle partagée avec SongBPM) : sans elle, le repli
            # par inclusion ci-dessous donnait à « Intro » de Josman le BPM de
            # « Doigt D'Honneur (Intro) », et à « Blues » celui de son live.
            if not meme_version_mesuree(title, h.get("title", "")):
                continue
            if garde is not None and garde.refuse(h.get("title")):
                continue
            if refusees and str(h.get("id") or "") in refusees:
                continue
            if generique:
                disque = h.get("album")
                disque = disque.get("title") if isinstance(disque, dict) else None
                if not meme_disque(disque, album):
                    continue
            ht = self._norm(h.get("title", ""))
            if ht == nt:
                return h  # match parfait titre + artiste
            # Inclusion en MOTS ENTIERS : nue, elle retenait « yoga » pour « OG »
            # ou « pourquoi » pour « Quoi » — et ce repli fixe le BPM du morceau.
            # `normalize_name` ramène à [a-z0-9 ] : `_norm` local garde la
            # ponctuation, sur laquelle l'ancrage `\b` serait imprévisible.
            if best is None and either_contains_as_words(normalize_name(nt), normalize_name(ht)):
                best = h  # titre contenu → candidat de repli
        return best

    def _lookup_params(self, artist: str, title: str) -> tuple[str, str, dict]:
        """Prépare la requête /search/ selon la documentation (commun sync/async).

        Pour type="both", format: lookup=song:TITRE artist:ARTISTE — ne PAS
        quoter les deux-points ni l'espace entre song: et artist:. Apostrophes
        droites : l'API ne matche pas l'apostrophe typographique '.
        Renvoie aussi artist/title normalisés (utilisés par `_select_hit`).
        """
        for apo in ("’", "‘", "`", "´"):
            title = title.replace(apo, "'")
            artist = artist.replace(apo, "'")
        params = {
            "api_key": self.api_key,
            "type": "both",
            "lookup": f"song:{title} artist:{artist}",
            "limit": 5,  # Récupérer top 5 résultats
        }
        return artist, title, params

    def _selected_from_response(
        self,
        data: dict,
        artist: str,
        title: str,
        album: str | None = None,
        garde=None,
        refusees: frozenset[str] | set[str] = frozenset(),
    ) -> dict | None:
        """Sélection du hit validé dans une réponse 200 (commun sync/async).

        Structure de réponse: {"search": [...]}.
        """
        hits = data.get("search")
        if isinstance(hits, list) and hits:
            selected = self._select_hit(hits, artist, title, album, garde, refusees)
            if selected is None:
                logger.debug(
                    f"GetSongBPM: {len(hits)} hit(s) mais aucun match artiste+titre pour {artist} - {title}"
                )
            return selected
        # Pas de résultats ou structure inattendue
        return None

    async def _search_track_async(
        self,
        http: "AsyncHttpSession",
        artist: str,
        title: str,
        album: str | None = None,
        garde=None,
        refusees: frozenset[str] | set[str] = frozenset(),
    ) -> dict | None:
        """Voie async (seule voie depuis le 2026-10-13, la sync `_search_track` est retirée) (mêmes retries/backoffs, sleep non bloquant)."""
        artist, title, params = self._lookup_params(artist, title)
        url = f"{self.BASE_URL}/search/"

        for attempt in range(self.MAX_RETRIES):
            try:
                response = await http.get(url, params=params, headers=_ASYNC_HEADERS, timeout=15)

                if response.status_code == 200:
                    return self._selected_from_response(
                        response.json(), artist, title, album, garde, refusees
                    )

                elif response.status_code == 429:
                    wait_time = 10 * (attempt + 1)
                    logger.warning(f"⏰ GetSongBPM : rate limit (429), attente {wait_time} s")
                    await asyncio.sleep(wait_time)
                    continue

                elif response.status_code == 401:
                    logger.error("❌ GetSongBPM : clé API invalide ou expirée (401)")
                    return None

                elif response.status_code == 404:
                    return None

                else:
                    logger.warning(f"GetSongBPM : erreur API (HTTP {response.status_code})")
                    return None

            except httpx.HTTPError as e:
                logger.warning(
                    f"GetSongBPM : erreur réseau (tentative {attempt + 1}/{self.MAX_RETRIES}) : {e}"
                )
                if attempt < self.MAX_RETRIES - 1:
                    await asyncio.sleep(2**attempt)
                continue

        return None

    def _cached_song(self, artist: str, title: str, album: str | None = None) -> SongData | None:
        """Hit de cache exploitable, ou None (les échecs cachés ne sont PAS
        définitifs → on retente). Commun sync/async."""
        cache_key = self._get_cache_key(artist, title, album)
        if cache_key in self.cache:
            cached = self.cache[cache_key]
            if not cached.get("error"):
                logger.debug(f"Cache: {artist} - {title}")
                return SongData(**cached)
            logger.debug(f"Cache (échec précédent, on retente): {artist} - {title}")
        return None

    def _song_from_track_data(
        self, artist: str, title: str, track_data: dict | None, album: str | None = None
    ) -> SongData:
        """SongData depuis un hit validé (ou l'échec « introuvable ») + mise en
        cache. Commun sync/async."""
        if track_data:
            # Extraire les données selon structure documentée
            key_of = track_data.get("key_of")
            mode = self._extract_mode_from_key(key_of)

            # Extraire les infos artiste si disponibles
            artist_data = track_data.get("artist", {})
            genres = artist_data.get("genres", []) if isinstance(artist_data, dict) else None

            song = SongData(
                artist=artist,
                title=title,
                song_id=track_data.get("id"),
                bpm=self._parse_tempo(track_data.get("tempo")),
                key=key_of,
                mode=mode,
                time_signature=track_data.get("time_sig"),
                open_key=track_data.get("open_key"),
                danceability=track_data.get("danceability"),
                acousticness=track_data.get("acousticness"),
                genres=genres,
            )

            logger.info(f"Trouvé: {artist} - {title}")
            logger.debug(
                f"BPM: {song.bpm} | Key: {song.key} ({song.mode}) | Time: {song.time_signature}"
            )

        else:
            song = SongData(artist=artist, title=title, error="Morceau introuvable dans GetSongBPM")
            logger.debug(f"Non trouvé: {artist} - {title}")

        # Mettre en cache
        self.cache[self._get_cache_key(artist, title, album)] = song.__dict__
        self._save_cache()

        return song

    async def fetch_track_bpm_async(
        self,
        http: "AsyncHttpSession",
        artist: str,
        title: str,
        album: str | None = None,
        garde=None,
        refusees: frozenset[str] | set[str] = frozenset(),
        force_refresh: bool = False,
    ) -> SongData:
        """Voie async (seule voie depuis le 2026-10-13, la sync `fetch_track_bpm` est retirée) (même cache, même sélection).

        Avec une `garde` (fiche à JUMELLE, `titre_annee`), le cache n'est pas
        lu : il ne garde pas le titre du hit choisi, choisi sans la garde. Ni
        avec des chansons `refusees` (IDs retirés de la fiche). `force_refresh`
        redemande ; sans réponse de la source, le hit gardé vaut toujours."""
        cached = self._cached_song(artist, title, album) if garde is None and not refusees else None
        if cached is not None and not force_refresh:
            return cached  # servi par le cache : aucune sollicitation de la source

        with source_usage.observe(_SOURCE, label=f"{artist} — {title}") as obs:
            track_data = await self._search_track_async(http, artist, title, album, garde, refusees)
            if track_data is None:
                obs.absent("aucun hit validé")
                if not source_usage.a_repondu(obs):
                    # Une panne n'écrase pas le hit gardé, et ne se mémorise pas.
                    return cached or SongData(
                        artist=artist, title=title, error="GetSongBPM sans réponse"
                    )
            return self._song_from_track_data(artist, title, track_data, album)

    def close(self) -> None:
        """Écrit le cache en attente et ferme la session (fin de run)."""
        self._save_cache(fin=True)
        self.session.close()

    def get_attribution_html(self) -> str:
        """
        Retourne le HTML d'attribution OBLIGATOIRE

        Returns:
            Code HTML pour attribution
        """
        return """
<!-- Attribution GetSongBPM (OBLIGATOIRE pour usage gratuit) -->
<a href="https://getsongbpm.com" target="_blank" rel="nofollow">
    Données musicales fournies par GetSongBPM.com
</a>
"""
