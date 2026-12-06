"""Ce que nos navigateurs annoncent : un User-Agent à la version RÉELLE du moteur.

Seul endroit du code qui écrit un User-Agent de navigateur (crible
`tests/test_empreinte_navigateur.py`). Mesuré le 2026-12-05 sur un serveur local
qui renvoie les en-têtes (`scripts/verifier_empreinte_navigateur.py`) :

- EN FENÊTRE, le Chromium de patchright (156) annonce un UA, des marques
  `sec-ch-ua` et des valeurs détaillées (`fullVersionList`, `platformVersion`
  19.0.0…) cohérents entre eux : on n'impose RIEN. Un UA figé (Chrome 120,
  2026-12) y contredisait les marques 156 — et Playwright, dès qu'on impose un
  UA, déclare en plus la version de Windows lue dans la chaîne (« 10.0 »).
- SANS FENÊTRE, la coquille « headless shell » que Playwright prend par défaut
  annonce `HeadlessChrome` dans l'UA ET dans les marques ; un UA imposé ne
  corrige que l'UA, les marques gardent `HeadlessChrome`. Le Chromium COMPLET
  (`channel="chromium"`, mode headless « new ») a les marques de la fenêtre :
  seule la chaîne dit `HeadlessChrome`. D'où, sans fenêtre : `channel="chromium"`
  + l'UA de la fenêtre au même numéro de version. Écart restant :
  `platformVersion` « 10.0 » (Playwright) au lieu de « 19.0.0 », identique dans
  la page et ses iframes d'un autre site.
- Le drapeau `--user-agent` vide toutes les valeurs détaillées : jamais.

La version vient du binaire que la bibliothèque lance (`browsers.json` de
patchright ou de Playwright, chacune a le sien), ou du Chrome installé pour le
canal « chrome » ; les requêtes HTTP sans navigateur imitent le Chrome installé,
la version que les sites voient le plus.
"""

from __future__ import annotations

from functools import cache, lru_cache

from src.utils.logger import get_logger
from src.utils.versions_navigateur import chromium_de, version_majeure_de_chrome

logger = get_logger(__name__)

#: Gabarit du Chrome de bureau Windows : depuis la réduction de l'UA (Chrome 110),
#: la plateforme est figée (« Windows NT 10.0 » même sous Windows 11) et seule la
#: version majeure figure, suivie de « .0.0.0 ».
GABARIT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/{majeure}.0.0.0 Safari/537.36"
)

#: Dernier repli des requêtes HTTP, sans Chrome ni Chromium lisible (CI) : la
#: version du Chromium de patchright au 2026-12-05. Jamais utilisé quand une
#: version réelle est lisible.
MAJEURE_DE_REPLI = 156

#: Canaux dont on sait écrire l'UA (moteur Chrome). « msedge », « brave »… : rien
#: d'imposé, leur UA est le leur.
_CANAUX_CHROME = (None, "chromium", "chrome")


def ua_de_chrome(majeure: int) -> str:
    """PUR. L'UA qu'annonce un Chrome de bureau Windows de cette version."""
    return GABARIT_UA.format(majeure=int(majeure))


@cache
def majeure_du_navigateur(bibliotheque: str, canal: str | None = None) -> int | None:
    """Version majeure du navigateur que `bibliotheque` lance sur `canal` ; None
    si elle n'est pas lisible (l'UA n'est alors pas imposé)."""
    if canal == "chrome":
        from src.scrapers.cdp_chrome import find_chrome

        return version_majeure_de_chrome(find_chrome())
    if canal not in (None, "chromium"):
        return None
    chromium = chromium_de(bibliotheque)
    if chromium is None or not chromium.installe:
        return None
    return chromium.majeure


def options_de_lancement(
    headless: bool, *, bibliotheque: str = "patchright", canal: str | None = None
) -> dict:
    """Les arguments de `launch` / `launch_persistent_context` qui fixent ce que le
    navigateur annonce : `channel` et, sans fenêtre seulement, `user_agent`."""
    options: dict = {}
    if canal:
        options["channel"] = canal
    if not headless or canal not in _CANAUX_CHROME:
        return options
    majeure = majeure_du_navigateur(bibliotheque, canal or "chromium")
    if majeure is None:
        # Chromium complet absent (`install --only-shell`) ou version illisible : le
        # lancement d'avant (coquille headless), plutôt qu'un `channel` qui échouerait.
        logger.warning(
            "Version du navigateur illisible (%s, %s) : il annoncera HeadlessChrome",
            bibliotheque,
            canal or "chromium",
        )
        return options
    if canal is None:
        # Le Chromium complet, pas la coquille « headless shell » (marque HeadlessChrome).
        options["channel"] = "chromium"
    options["user_agent"] = ua_de_chrome(majeure)
    return options


@lru_cache(maxsize=1)
def ua_pour_requetes() -> str:
    """L'UA des requêtes HTTP qui se présentent en navigateur : celui du Chrome
    installé, sinon du Chromium de patchright, sinon `MAJEURE_DE_REPLI`."""
    majeure = majeure_du_navigateur("patchright", "chrome") or majeure_du_navigateur("patchright")
    return ua_de_chrome(majeure or MAJEURE_DE_REPLI)
