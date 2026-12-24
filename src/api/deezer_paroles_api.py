"""Paroles synchronisées de Deezer, lues par l'ID du morceau (source 3 des timestamps).

Le lecteur web de Deezer lit ses paroles (LyricFind) sur `pipe.deezer.com`, en
GraphQL, avec le jeton ANONYME que `auth.deezer.com` donne à tout visiteur : ni
compte, ni clé. L'API publique (`api.deezer.com`, `deezer_api.py`) ne les donne pas.

Pourquoi : aucune recherche par titre. L'ID de la fiche désigne l'enregistrement,
donc ni homonyme ni autre version. Mesuré le 2026-12-24 : 160 fiches au LRC croisé
par LRCLIB et YTM → 140 LRC Deezer, tous du bon morceau (paires de mots ≥ 0,6),
133 / 139 à moins d'une seconde ; 160 fiches SANS LRC → 9 LRC.

Doc : ../therapie_studio/notes/scraper/api/deezer-api.md (partie paroles).
"""

import time

import requests

from src.observability import source_usage
from src.utils.logger import get_logger

logger = get_logger(__name__)

#: Clé de `source_health.SOURCES` : hôte et pannes distincts de l'API publique.
SOURCE = "deezer_paroles"

URL_JETON = "https://auth.deezer.com/login/anonymous"
URL_API = "https://pipe.deezer.com/api"
#: Le jeton anonyme vit quelques minutes ; relu avant.
VIE_DU_JETON_S = 240
#: Repos entre deux lectures (usage courtois d'une route sans quota publié).
PAUSE_S = 0.5

_REQUETE = (
    "query Paroles($id: String!) { track(trackId: $id) { id title duration "
    "lyrics { id synchronizedLines { milliseconds line } } } }"
)
#: Erreur GraphQL qui est une RÉPONSE : ce morceau n'a pas de paroles.
_SANS_PAROLES = "LyricsNotFoundError"


def lrc_des_lignes(lignes: list[dict] | None) -> str | None:
    """PUR. Les lignes minutées de Deezer au format LRC, ou None sans ligne chantée."""
    sorties = []
    for ligne in lignes or []:
        texte, ms = (ligne.get("line") or "").strip(), ligne.get("milliseconds")
        if not texte or ms is None:
            continue
        centiemes = round(int(ms) / 10)
        sorties.append(
            f"[{centiemes // 6000:02d}:{centiemes // 100 % 60:02d}.{centiemes % 100:02d}]{texte}"
        )
    return "\n".join(sorties) or None


class DeezerParolesAPI:
    """Client lecture seule des paroles synchronisées de Deezer."""

    def __init__(self, timeout: int = 15, pause_s: float = PAUSE_S):
        self.session = requests.Session()
        self.timeout = timeout
        self._pause_s = pause_s
        self._jeton: str | None = None
        self._jeton_lu = 0.0

    def _jeton_valide(self) -> str:
        if self._jeton is None or time.monotonic() - self._jeton_lu > VIE_DU_JETON_S:
            r = self.session.get(
                URL_JETON, params={"jo": "p", "rto": "c", "i": "c"}, timeout=self.timeout
            )
            source_usage.record_response(URL_JETON, r.status_code, headers=r.headers)
            r.raise_for_status()
            self._jeton = r.json()["jwt"]
            self._jeton_lu = time.monotonic()
        return self._jeton

    def get_synced_par_id(self, deezer_id: int | str | None, libelle: str = "") -> dict | None:
        """`{lyrics_synced, title, duration}` du morceau `deezer_id`, ou None.

        Un seul essai : un refus (401, 403, 429) se respecte, la fiche sera
        reprise à un prochain run."""
        if not deezer_id:
            return None
        with source_usage.observe(SOURCE, label=libelle or str(deezer_id)) as obs:
            try:
                jeton = self._jeton_valide()
                r = self.session.post(
                    URL_API,
                    json={
                        "operationName": "Paroles",
                        "variables": {"id": str(deezer_id)},
                        "query": _REQUETE,
                    },
                    headers={"Authorization": f"Bearer {jeton}"},
                    timeout=self.timeout,
                )
                source_usage.record_response(URL_API, r.status_code, headers=r.headers)
                r.raise_for_status()
                corps = r.json()
                piste = (corps.get("data") or {}).get("track")
                erreurs = corps.get("errors") or []
            except (requests.RequestException, ValueError, KeyError, AttributeError) as e:
                source_usage.note_failure(SOURCE, e)
                logger.debug(f"Paroles Deezer {deezer_id} : échec ({e})")
                return None
            finally:
                time.sleep(self._pause_s)
            if any(e.get("type") != _SANS_PAROLES for e in erreurs) or not piste:
                obs.parse_error("réponse sans morceau ou en erreur")
                logger.debug(f"Paroles Deezer {deezer_id} : réponse illisible ({erreurs[:1]})")
                return None
            lrc = lrc_des_lignes((piste.get("lyrics") or {}).get("synchronizedLines"))
            if not lrc:
                obs.absent("aucune parole synchronisée")
                return None
            obs.ok()
            return {
                "lyrics_synced": lrc,
                "title": piste.get("title"),
                "duration": piste.get("duration"),
            }

    def close(self) -> None:
        self.session.close()
