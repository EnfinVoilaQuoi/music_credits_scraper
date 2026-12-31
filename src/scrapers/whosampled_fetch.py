"""Fetch des pages WhoSampled à travers l'infra anti-Cloudflare du projet.

WhoSampled sert un défi Cloudflare Turnstile INTERACTIF (« Vérifiez que vous
êtes humain ») à tout client HTTP nu comme à un Chromium d'automation : même cas
qu'Ultratop. La seule voie fiable est la **route CDP** — un Chrome (ou Brave)
démarré NORMALEMENT avec son port de debug, dont le profil a résolu le défi une
fois (le cookie cf_clearance persiste) — auquel patchright s'ATTACHE
(`connect_over_cdp`). `preparer_route_cdp` est le point UNIQUE qui pose cette
route ; sans elle on REFUSE de partir, l'échelle headless → fenêtre bouclant sur
le défi (comme Ultratop, JOURNAL 2026-06-29).

On réutilise `CrawlAIScraperBase` (profil anti-CF partagé avec Genius/Ultratop,
pages gardées au brut, rejeu hors ligne) sous la clé de santé `whosampled`.

Types de pages (DOM relevé le 2026-12-31 dans le Brave de l'utilisateur) :

- ARTISTE `/<Artiste>/` : `a[href*="discogs.com/artist/"]` (ID d'identité contre
  les homonymes), h1 = nom, aliases / groupes, liste des morceaux
  `/<Artiste>/<Titre>/`, listes `/<Artiste>/samples/?sp=N` (tronquées par morceau).
- MORCEAU `/<Artiste>/<Titre>/` : `div.youtube-placeholder[data-id]` = ID YouTube
  du morceau (preuve de correspondance avec notre fiche) ; sections `h3`
  « Contains samples of N songs » (AMONT ; jamais « Was sampled in », AVAL) ;
  lignes `tr` : `td.tdata__td2 a.trackName[href^="/sample/"]` (titre d'origine +
  lien sample) puis trois `td.tdata__td3` = artiste / année / ÉLÉMENT.
- SAMPLE `/sample/<id>/…` : type+élément (« Direct Sample of Multiple Elements »,
  « Interpolation of … », « Cover of … »), les DEUX
  `div.youtube-placeholder[data-id]` (morceau puis original), minutages.

⚠️ Page inconnue = REDIRECTION 200 vers la page artiste (pas de 404) : l'appelant
qui vise un morceau précis vérifie que la page EST bien celle du morceau
(`whosampled_parse`), sinon il parserait la page artiste.
"""

import os

from bs4 import BeautifulSoup

from src.scrapers.crawl4ai_scraper_base import CrawlAIScraperBase
from src.utils.logger import get_logger

logger = get_logger(__name__)

WHOSAMPLED_BASE = "https://www.whosampled.com"

#: Marqueur « vraie page chargée » présent sur TOUS les types de page (artiste,
#: morceau, sample) et ABSENT de la page de défi Cloudflare — relevé le
#: 2026-12-31. On l'attend au lieu du conteneur de paroles Genius par défaut.
SELECTEUR_PAGE = "css:#content"

# Singleton : le profil patchright est partagé (cookie CF réutilisé), comme Ultratop.
_scraper: CrawlAIScraperBase | None = None


def _get_scraper() -> CrawlAIScraperBase:
    global _scraper
    if _scraper is None:
        # `health_key` : ces pages comptent pour WhoSampled, pas pour le scrape Genius.
        _scraper = CrawlAIScraperBase(headless=True, health_key="whosampled")
    return _scraper


def preparer_route_cdp() -> str | None:
    """Garantit la route CDP et rend son URL ; None si Chrome est introuvable.

    `GENIUS_CDP_URL` déjà posée (GUI, `.env`, Brave lancé à la main sur IP
    résidentielle) → respectée telle quelle. Sinon on lance — ou on retrouve — le
    Chrome de debug et on POSE la variable, que la base lit à l'appel
    (`crawl4ai_scraper_base._cdp_url`).

    Sans route, l'appelant doit REFUSER de partir : l'échelle headless → fenêtre
    ne rend jamais une page WhoSampled, elle boucle sur le Turnstile.
    """
    url = os.getenv("GENIUS_CDP_URL")
    if url:
        return url
    from src.scrapers.cdp_chrome import ensure_cdp_chrome

    url = ensure_cdp_chrome()
    if url:
        os.environ["GENIUS_CDP_URL"] = url
        logger.info(f"WhoSampled : route CDP posée ({url})")
    else:
        logger.error(
            "WhoSampled : Chrome de debug introuvable — route CDP obligatoire "
            "(installe Google Chrome / lance ton Brave en --remote-debugging-port, "
            "ou définis CHROME_PATH)"
        )
    return url


def fetch_whosampled_html(url: str, *, wait_timeout: int = 30_000) -> str | None:
    """Récupère le HTML d'une page WhoSampled via le navigateur anti-CF (route CDP).

    `url` : absolue, ou chemin relatif (`/Jungle-Jack/`) préfixé par la base.
    Retourne le HTML rendu, ou None si aucune route CDP n'a pu être posée (on ne
    tente PAS le headless, il boucle) ou si la page n'est pas venue / reste
    bloquée par le défi. Le HTML est gardé au brut par la base (témoin, rejeu).

    En mode CDP, la base attend `#content` jusqu'à `wait_timeout` puis rend ce
    qu'elle a : une page lourde (profil artiste) dont le Turnstile se lève
    lentement a besoin d'une attente LONGUE, sinon on récupère le HTML du défi
    (2026-12-31 : page morceau/sample OK en < 15 s, page artiste non). Un défi
    INTERACTIF, lui, ne se lève pas tout seul : il faut l'ouvrir une fois dans le
    Chrome de debug pour le résoudre (le cookie persiste ensuite).
    """
    if not url.startswith("http"):
        url = f"{WHOSAMPLED_BASE}{url if url.startswith('/') else '/' + url}"
    if not preparer_route_cdp():
        return None
    scraper = _get_scraper()
    try:
        html = scraper._crawl_page(
            url,
            wait_for=SELECTEUR_PAGE,
            wait_timeout=wait_timeout,
            page_timeout=60_000,
            delay_before_return=2.0,
        )
    except Exception:
        # Frontière crawl (patchright + boucle) : surface large → trace complète.
        logger.exception(f"WhoSampled {url} : échec fetch CF")
        return None

    if not html or 'id="content"' not in html:
        logger.warning(
            f"WhoSampled {url} : HTML vide ou sans #content "
            "(Cloudflare non résolu ? page inconnue ?)"
        )
        return None
    return html


def fetch_whosampled_soup(url: str, *, wait_timeout: int = 15_000) -> BeautifulSoup | None:
    """Idem `fetch_whosampled_html` mais retourne un BeautifulSoup prêt à parser."""
    html = fetch_whosampled_html(url, wait_timeout=wait_timeout)
    return BeautifulSoup(html, "html.parser") if html else None
