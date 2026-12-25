"""
ReccoBeats API Client - Version modulaire propre
Responsabilité UNIQUE : Récupérer les données musicales (BPM, Key, Mode) depuis ReccoBeats
Le scraping Spotify ID est géré par SpotifyIDScraper (module séparé)
"""

import time
from typing import TYPE_CHECKING

import httpx
import requests

from src.config import CACHES_DIR, RECCOBEATS_NOT_FOUND_TTL_DAYS
from src.observability import source_usage
from src.observability.issues import IssueKind
from src.persistence import brut
from src.utils.fichiers_json import CacheEspace, lire_cache
from src.utils.logger import get_logger

if TYPE_CHECKING:
    from src.api.async_http import AsyncHttpSession

logger = get_logger(__name__)

#: Clé de `source_health.SOURCES` sous laquelle cet usage est compté.
_SOURCE = "reccobeats"

# En-têtes par requête pour la voie async : l'AsyncHttpSession est PARTAGÉE
# (UA httpx par défaut) → on repasse l'UA/Accept du client sync par requête
# (cf. self.recco_session.headers). Sans effet observé, alignement préventif.
_ASYNC_HEADERS = {"Accept": "application/json", "User-Agent": "ReccoBeats-Python-Client/3.0"}


class ReccoBeatsIntegratedClient:
    """Client ReccoBeats pour récupération BPM/Key/Mode/Audio Features"""

    def __init__(self, cache_file: str | None = None, headless: bool = False):
        """
        Initialise le client ReccoBeats

        Args:
            cache_file: Fichier de cache JSON
            headless: Paramètre conservé pour compatibilité (non utilisé)
        """
        # Ancré sur la racine du projet, pas sur le dossier courant.
        self.cache_file = cache_file or str(CACHES_DIR / "reccobeats_cache.json")
        self.cache = self._load_cache()
        self._ecriture = CacheEspace(self.cache_file)

        # Configuration ReccoBeats API
        self.recco_base_url = "https://api.reccobeats.com/v1"
        self.recco_session = requests.Session()
        # Le brut (chantier E) : gardé, rejouable hors ligne.
        brut.garder_session(self.recco_session, _SOURCE)
        self.recco_session.headers.update(
            {"Accept": "application/json", "User-Agent": "ReccoBeats-Python-Client/3.0"}
        )

        logger.info("ReccoBeats client initialisé")

    def _load_cache(self) -> dict:
        """Charge le cache depuis le fichier"""
        return lire_cache(self.cache_file)

    def _save_cache(self, *, fin: bool = False):
        """Sauvegarde le cache, au plus toutes les 30 s (`CacheEspace`) ; `fin` :
        ce qui attendait."""
        try:
            (self._ecriture.terminer if fin else self._ecriture.ecrire)(self.cache)
        except (OSError, TypeError) as e:
            logger.error(f"Erreur sauvegarde cache: {e}")

    def _get_cache_key(self, spotify_id: str) -> str:
        """Génère une clé de cache basée sur l'ID Spotify"""
        return f"spotify_id::{spotify_id}"

    @staticmethod
    def _pick_track_from_response(data) -> dict | None:
        """Extrait le track d'une réponse 200 aux formats variables (commun sync/async)."""
        track = None

        if isinstance(data, list) and len(data) > 0:
            track = data[0]
            logger.info(f"✅ Track trouvé (liste): {track.get('trackTitle', 'N/A')}")
        elif isinstance(data, dict):
            if "content" in data:
                content = data["content"]
                if isinstance(content, list) and len(content) > 0:
                    track = content[0]
                    logger.info(
                        f"✅ Track trouvé (dict.content[0]): {track.get('trackTitle', 'N/A')}"
                    )
                elif isinstance(content, dict):
                    if "id" in content or "trackTitle" in content:
                        track = content
                        logger.info(
                            f"✅ Track trouvé (dict.content dict): {track.get('trackTitle', 'N/A')}"
                        )
            elif "id" in data or "trackTitle" in data:
                track = data
                logger.info(f"✅ Track trouvé (dict direct): {track.get('trackTitle', 'N/A')}")

        return track

    async def get_track_from_reccobeats_async(
        self, http: "AsyncHttpSession", spotify_id: str
    ) -> dict | None:
        """Voie async (seule voie depuis le 2026-10-13, la sync `get_track_from_reccobeats` est retirée)."""
        try:
            url = f"{self.recco_base_url}/track"
            logger.info(f"🎵 ReccoBeats: Requête pour ID {spotify_id}")
            response = await http.get(
                url, params={"ids": spotify_id}, headers=_ASYNC_HEADERS, timeout=15
            )
            logger.debug(f"📡 Response: Status {response.status_code}")

            if response.status_code == 200:
                return self._pick_track_from_response(response.json())
            elif response.status_code == 404:
                logger.warning(f"❌ Track {spotify_id} non trouvé (404)")
            elif response.status_code == 429:
                logger.warning("⏰ Rate limit atteint")
            else:
                logger.error(f"❌ Erreur {response.status_code}: {response.text[:200]}")
        except (httpx.HTTPError, ValueError) as e:
            logger.error(f"❌ Exception ReccoBeats: {e}")
            source_usage.note_failure(_SOURCE, e)  # illisible n'est pas « inconnu » (N3)

        return None

    async def get_track_audio_features_async(
        self, http: "AsyncHttpSession", reccobeats_id: str
    ) -> dict | None:
        """Voie async (seule voie depuis le 2026-10-13, la sync `get_track_audio_features` est retirée)."""
        try:
            url = f"{self.recco_base_url}/track/{reccobeats_id}/audio-features"
            logger.debug(f"🎼 Audio features: {url}")
            response = await http.get(url, headers=_ASYNC_HEADERS, timeout=15)

            if response.status_code == 200:
                features = response.json()
                logger.info(f"✅ BPM récupéré: {features.get('tempo', 'N/A')}")
                return features
            else:
                logger.warning(f"❌ Audio features erreur {response.status_code}")
        except (httpx.HTTPError, ValueError) as e:
            logger.error(f"❌ Exception audio features: {e}")

        return None

    async def get_track_info_async(
        self,
        http: "AsyncHttpSession",
        spotify_id: str,
        use_cache: bool = True,
        force_refresh: bool = False,
    ) -> dict | None:
        """Voie async (seule voie depuis le 2026-10-13, la sync `get_track_info` est retirée) (même cache, même forme de retour)."""
        logger.info(f"🎵 get_track_info pour Spotify ID: {spotify_id}")

        cache_key = self._get_cache_key(spotify_id)
        cached = self._cached_spotify_info(cache_key, spotify_id, use_cache, force_refresh)
        if cached is not None:
            return cached  # servi par le cache : aucune sollicitation de la source

        if not force_refresh and self._not_found_is_fresh(cache_key):
            # Absence deja constatee et non perimee : on ne resollicite pas la source.
            logger.debug(f"Absence ReccoBeats memorisee, non perimee : {cache_key}")
            return None

        with source_usage.observe(
            _SOURCE, label=f"spotify:{spotify_id}", voie="par ID Spotify"
        ) as obs:
            try:
                track_data = await self.get_track_from_reccobeats_async(http, spotify_id)

                if not track_data:
                    obs.absent(f"Spotify ID {spotify_id} inconnu de ReccoBeats")
                    self._cache_not_found(cache_key, f"Spotify ID {spotify_id}", obs)
                    # Redemandée sans réponse, la lecture gardée vaut toujours.
                    return self._cached_spotify_info(cache_key, spotify_id, use_cache, False)

                result = await self._enrich_result_with_features_async(
                    http, self._base_spotify_result(spotify_id, track_data), track_data
                )
                result = self._garder(cache_key, result)

                logger.info(f"✅ Succès complet pour Spotify ID: {spotify_id}")
                return result

            except Exception as e:
                obs.fail(IssueKind.CRASH, f"{type(e).__name__}: {e}")
                logger.exception("❌ Erreur générale get_track_info")
                return None

    def _cached_spotify_info(
        self, cache_key: str, spotify_id: str, use_cache: bool, force_refresh: bool
    ) -> dict | None:
        """Gestion du cache de `get_track_info`. Forcer ne lit pas l'entrée, et ne
        l'efface pas : seule une réponse la remplace (`_garder`)."""
        if force_refresh and cache_key in self.cache:
            logger.info(f"Force refresh pour: {spotify_id}")

        # Vérifier le cache
        if use_cache and not force_refresh and cache_key in self.cache:
            cached = self.cache[cache_key]
            if isinstance(cached, dict):
                has_bpm = cached.get("bpm") is not None or cached.get("tempo") is not None
                has_audio_features = cached.get("audio_features") is not None

                if has_bpm or has_audio_features:
                    logger.info("✅ Données complètes trouvées dans le cache")
                    return cached
        return None

    def _garder(self, cache_key: str, result: dict) -> dict:
        """Met `result` en cache et le rend — sauf s'il n'a pas les audio-features
        (requête en échec) qu'une lecture gardée porte : c'est elle qui reste."""
        gardee = self.cache.get(cache_key)
        if (
            not result.get("audio_features")
            and isinstance(gardee, dict)
            and gardee.get("audio_features")
        ):
            logger.warning(f"ReccoBeats : {cache_key} relu sans audio-features, lecture gardée")
            return gardee
        self.cache[cache_key] = result
        self._save_cache()
        return result

    def _cache_not_found(self, cache_key: str, label: str, obs) -> None:
        """Mémorise une ABSENCE « not_found » (commun sync/async) — seulement si
        ReccoBeats a répondu : les clients rendent `None` sur une panne aussi,
        qui était ainsi figée en absence pour tout le TTL (2026-09-28)."""
        if not source_usage.a_repondu(obs):
            logger.warning(f"ReccoBeats sans réponse pour {label} : absence NON mémorisée")
            return
        logger.info(f"∅ Aucune donnée ReccoBeats pour {label}")
        self.cache[cache_key] = {"error": "not_found", "timestamp": time.time()}
        self._save_cache()

    def _not_found_is_fresh(self, cache_key: str) -> bool:
        """Une absence déjà constatée, et pas encore périmée ?

        Ces entrées étaient ÉCRITES mais jamais relues (les deux lecteurs de
        cache n'acceptent qu'une entrée porteuse de `bpm`/`audio_features`) :
        164 identifiants sur 930 étaient donc re-demandés à ReccoBeats à chaque
        passage complet, sur une API à débit limité. L'horodatage stocké depuis
        le début montre qu'une péremption était prévue — la voici, branchée.

        Un `timestamp` absent ou illisible compte comme PÉRIMÉ : on préfère
        redemander plutôt que de figer une absence sur une donnée douteuse.
        """
        entry = self.cache.get(cache_key)
        if not isinstance(entry, dict) or entry.get("error") != "not_found":
            return False
        try:
            age = time.time() - float(entry["timestamp"])
        except (KeyError, TypeError, ValueError):
            return False
        return 0 <= age < RECCOBEATS_NOT_FOUND_TTL_DAYS * 86_400

    @staticmethod
    def _base_spotify_result(spotify_id: str, track_data: dict) -> dict:
        """Réponse de base de la voie Spotify ID (commun sync/async)."""
        return {
            "spotify_id": spotify_id,
            "source": "reccobeats",
            "success": True,
            "timestamp": time.time(),
            **track_data,
        }

    @staticmethod
    def _apply_duration(result: dict, track_data: dict) -> None:
        """Durée depuis `durationMs` (commun sync/async)."""
        if "durationMs" in track_data:
            duration_ms = track_data["durationMs"]
            result["duration"] = int(duration_ms / 1000) if duration_ms else None
            logger.info(f"⏱️ Duration: {result['duration']}s ({duration_ms}ms)")

    @staticmethod
    def _apply_audio_features(result: dict, audio_features: dict | None) -> None:
        """Applique les audio features + musical_key (commun sync/async)."""
        if not audio_features:
            return
        result["audio_features"] = audio_features
        result["bpm"] = audio_features.get("tempo")
        result["key"] = audio_features.get("key")
        result["mode"] = audio_features.get("mode")
        result["energy"] = audio_features.get("energy")
        result["danceability"] = audio_features.get("danceability")
        result["valence"] = audio_features.get("valence")
        if result.get("key") is not None and result.get("mode") is not None:
            try:
                from src.utils.music_theory import key_mode_to_french

                result["musical_key"] = key_mode_to_french(result["key"], result["mode"])
                logger.info(f"✅ Musical key: {result['musical_key']}")
            except (ValueError, TypeError, KeyError, IndexError) as e:
                logger.warning(f"⚠️ Erreur conversion musical_key: {e}")

    async def _enrich_result_with_features_async(
        self, http: "AsyncHttpSession", result: dict, track_data: dict
    ) -> dict:
        """Voie async (seule voie depuis le 2026-10-13, la sync `_enrich_result_with_features` est retirée)."""
        self._apply_duration(result, track_data)

        reccobeats_id = track_data.get("id")
        if reccobeats_id:
            logger.debug(f"🎼 Récupération audio features pour ID: {reccobeats_id}")
            self._apply_audio_features(
                result, await self.get_track_audio_features_async(http, reccobeats_id)
            )
        return result

    @staticmethod
    def spotify_id_du_href(href: str | None) -> str | None:
        """`https://open.spotify.com/track/<id>` → `<id>`."""
        if not href or "/track/" not in href:
            return None
        return href.rsplit("/track/", 1)[1].split("?")[0].strip() or None

    def spotify_ids_par_isrc(self, isrcs, *, relire: bool = False) -> dict[str, list[str]]:
        """`{isrc: [ID Spotify, le plus populaire d'abord]}` (lot B2, 2026-09-29).

        La voie ISRC de l'enrichissement lisait le `href` Spotify de chaque
        pressing et le JETAIT : mesuré, sur 294 fiches à ISRC sans ID Spotify,
        94 en avaient un dans le CACHE (93 passent le gate d'identité). Le cache
        répond d'abord, sans réseau ; le reste part par lots de 40 ISRC
        (`/track?ids=`). Un lot sans réponse est COMPTÉ (`self.lots_en_panne`)
        et n'emporte pas les autres — ce que le cache sait reste utilisable ;
        un ISRC absent d'un lot qui a répondu est une vraie absence. N'écrit
        rien : l'appelant passe chaque ID par le gate d'identité. `relire` : sans le
        cache, qui n'a qu'UN pressing par ISRC."""
        from src.observability.issues import SansReponse

        voulus = list(dict.fromkeys(i.upper() for i in isrcs if i))
        out: dict[str, list[str]] = {}
        restants = []
        self.lots_en_panne = 0
        for isrc in voulus:
            e = None if relire else self.cache.get(f"isrc::{isrc}")
            sid = self.spotify_id_du_href((e or {}).get("href"))
            if sid:
                out[isrc] = [sid]
            else:
                restants.append(isrc)
        for i in range(0, len(restants), 40):
            lot = restants[i : i + 40]
            try:
                contenu = self._lot_isrc(lot, attendre=bool(i))
            except (requests.RequestException, ValueError, SansReponse) as e:
                self.lots_en_panne += 1
                logger.warning(f"ReccoBeats : lot de {len(lot)} ISRC sans réponse ({e})")
                continue
            for e in sorted(contenu, key=lambda t: t.get("popularity", 0), reverse=True):
                sid = self.spotify_id_du_href(e.get("href"))
                cle = (e.get("isrc") or "").upper()
                if sid and cle in lot and sid not in out.setdefault(cle, []):
                    out[cle].append(sid)
        return out

    def _lot_isrc(self, lot: list[str], *, attendre: bool) -> list[dict]:
        """UN lot `/track?ids=` sous son observation ; lève sur panne."""
        with source_usage.observe(
            _SOURCE, label=f"isrc ×{len(lot)}", voie="ISRC par lot", hors_morceau=True
        ) as obs:
            time.sleep(1.0 if attendre else 0)  # cadence prudente entre deux lots
            url = f"{self.recco_base_url}/track"
            response = self.recco_session.get(url, params={"ids": ",".join(lot)}, timeout=30)
            source_usage.record_response(url, response.status_code, headers=response.headers)
            response.raise_for_status()
            contenu = response.json().get("content", [])
            if not contenu:
                obs.absent(f"aucun des {len(lot)} ISRC connu de ReccoBeats")
        source_usage.exiger_reponse(obs)
        return contenu

    @staticmethod
    def _best_isrc_hit(content: list) -> dict | None:
        """Entrée la plus populaire parmi les pressings d'un ISRC (commun sync/async)."""
        if not content:
            return None
        best = sorted(content, key=lambda t: t.get("popularity", 0), reverse=True)[0]
        logger.info(
            f"✅ Track ISRC trouvé: {best.get('trackTitle', 'N/A')} (pop={best.get('popularity')})"
        )
        return best

    async def get_track_by_isrc_async(self, http: "AsyncHttpSession", isrc: str) -> dict | None:
        """Voie async (seule voie depuis le 2026-10-13, la sync `get_track_by_isrc` est retirée)."""
        try:
            url = f"{self.recco_base_url}/track"
            response = await http.get(url, params={"ids": isrc}, headers=_ASYNC_HEADERS, timeout=15)
            logger.info(f"🎵 ReccoBeats: requête ISRC {isrc} (status {response.status_code})")

            if response.status_code != 200:
                if response.status_code == 429:
                    logger.warning("⏰ Rate limit ReccoBeats")
                return None

            return self._best_isrc_hit(response.json().get("content", []))
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
            logger.error(f"❌ Exception ReccoBeats ISRC: {e}")
            source_usage.note_failure(_SOURCE, e)  # illisible n'est pas « inconnu » (N3)
            return None

    async def get_track_info_by_isrc_async(
        self,
        http: "AsyncHttpSession",
        isrc: str,
        use_cache: bool = True,
        force_refresh: bool = False,
    ) -> dict | None:
        """Voie async (seule voie depuis le 2026-10-13, la sync `get_track_info_by_isrc` est retirée) (même cache, même retour)."""
        if not isrc:
            return None

        logger.info(f"🎵 get_track_info_by_isrc pour ISRC: {isrc}")
        cache_key = f"isrc::{isrc}"
        cached = self._cached_isrc_info(cache_key, use_cache, force_refresh)
        if cached is not None:
            return cached  # servi par le cache : aucune sollicitation de la source

        if not force_refresh and self._not_found_is_fresh(cache_key):
            # Absence deja constatee et non perimee : on ne resollicite pas la source.
            logger.debug(f"Absence ReccoBeats memorisee, non perimee : {cache_key}")
            return None

        # Même observation que le jumeau sync (voir son commentaire).
        with source_usage.observe(_SOURCE, label=f"isrc:{isrc}", voie="ISRC") as obs:
            try:
                track_data = await self.get_track_by_isrc_async(http, isrc)
                if not track_data:
                    obs.absent(f"ISRC {isrc} inconnu de ReccoBeats")
                    self._cache_not_found(cache_key, f"ISRC {isrc}", obs)
                    return self._cached_isrc_info(cache_key, use_cache, False)

                result = await self._enrich_result_with_features_async(
                    http, self._base_isrc_result(isrc, track_data), track_data
                )
                result = self._garder(cache_key, result)
                logger.info(f"✅ Succès complet pour ISRC: {isrc}")
                return result
            except Exception as e:
                obs.fail(IssueKind.CRASH, f"{type(e).__name__}: {e}")
                logger.exception("❌ Erreur get_track_info_by_isrc")
                return None

    def _cached_isrc_info(
        self, cache_key: str, use_cache: bool, force_refresh: bool
    ) -> dict | None:
        """Pendant de `_cached_spotify_info` pour la voie ISRC."""
        if use_cache and not force_refresh and cache_key in self.cache:
            cached = self.cache[cache_key]
            if isinstance(cached, dict) and (
                cached.get("bpm") is not None or cached.get("audio_features") is not None
            ):
                logger.info("✅ Données ISRC trouvées dans le cache")
                return cached
        return None

    @staticmethod
    def _base_isrc_result(isrc: str, track_data: dict) -> dict:
        """Réponse de base de la voie ISRC (commun sync/async)."""
        return {
            "isrc": isrc,
            "spotify_id": None,
            "source": "reccobeats_isrc",
            "success": True,
            "timestamp": time.time(),
            **track_data,
        }

    def close(self):
        """Écrit le cache en attente et ferme les connexions"""
        self._save_cache(fin=True)
        try:
            if hasattr(self, "recco_session"):
                self.recco_session.close()

            logger.info("✅ ReccoBeats client fermé")

        except Exception as e:  # noqa: BLE001 — fermeture best-effort (close ne doit jamais lever)
            logger.error(f"Erreur fermeture ReccoBeats client: {e}")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()


# Test simple
