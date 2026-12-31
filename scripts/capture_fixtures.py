"""
Capture des fixtures HTML/JSON pour les tests de parsers (tests/fixtures/).

Chaque entrée de CAPTURES enregistre une page réelle + un sidecar `.meta.json`
(url, date, méthode). Les tests `tests/test_*_fixtures.py` rejouent ensuite les
parsers sur ces fichiers, hors ligne. C'est la brique centrale de la procédure
en cas de casse d'une source (docs/maintenance-sources.md) : re-capturer ici,
puis `python -m pytest tests/test_<source>_fixtures.py -v` — le test rouge
localise le parseur cassé.

Usage :
    python scripts/capture_fixtures.py --list
    python scripts/capture_fixtures.py --all
    python scripts/capture_fixtures.py --only kworb,genius_song_page
"""

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

import requests

if "pytest" not in sys.modules:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from src.config import DELAY_BETWEEN_REQUESTS
from src.scrapers.empreinte_navigateur import options_de_lancement, ua_pour_requetes

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "tests" / "fixtures"

_UA = ua_pour_requetes()

# ── Sentinelles : pages stables, artistes du corpus quand c'est possible ───────
_KWORB_ARTIST_ID = "6dbdXbyAWk2qx8Qttw0knR"  # Josman
_SPOTIFY_TRACK_ID = "4WYhQviUDsXVzLp6oncwJS"  # Josman — Dans le vide
_GENIUS_SONG_URL = "https://genius.com/Josman-dans-le-vide-lyrics"
# Page SANS paroles par nature (« This song is an instrumental ») : le parseur
# doit la distinguer d'un scrape raté (2026-09-20).
_GENIUS_INSTRUMENTAL_URL = "https://genius.com/Lucio-bukowski-nuage-doort-interlude-lyrics"
# Page SANS paroles POUR L'INSTANT (« Lyrics for this song have yet to be
# transcribed ») : un constat daté, relu au bout de 30 j (2026-09-29).
_GENIUS_NON_TRANSCRITES_URL = "https://genius.com/Bb-jacques-thankful-lyrics"
# Spotify web : sentinelle ISHA, choisie EXPRÈS. C'est l'artiste sur lequel le
# projet s'est déjà trompé d'identité (streams de Limsa d'Aulnay écrits sur Isha,
# JOURNAL 2026-07-02), et ses « Recommandés » sont truffés de Limsa d'Aulnay :
# la fixture éprouve donc le parsing ET le garde-fou d'attribution par ID sur le
# cas qui a réellement cassé.
_SPOTIFY_WEB_TRACK_ID = "3EDDunSmj8RbiVGU0Qr0M8"  # ISHA — CR600 (Bonus Track)
_SPOTIFY_WEB_ARTIST_ID = "0dSh0CIa0HPd9kJmJSmGQo"  # ISHA
# Code-barres (2026-10-14) : OrelSan *Civilisation Édition Ultime*, 25 pistes,
# deux disques chez Discogs (« 1-1 »… « 2-10 », intertitres) ; chez iTunes
# son UPC rend AUSSI *Civilisation* de 2021 — le piège que la fixture fige.
_UPC_CIVILISATION = "3596974281424"
_DEEZER_ALBUM_CIVILISATION = 366967207
_DISCOGS_RELEASE_CIVILISATION = 24973729
# Un vinyle à faces (« A1 », « B2 ») pour la numérotation par ordre de liste.
_DISCOGS_RELEASE_VINYLE = 939133  # Booba — Temps mort (2×LP)
# Vinyle ET CD dans une même tracklist (« A1…D3 » puis « 1…12 ») : chaque titre
# y est deux fois — le cas réel de *808s & Heartbreak* (crédits « tracks: C2 »).
_DISCOGS_RELEASE_VINYLE_CD = 1608688  # Kanye West — 808s & Heartbreak (2×LP + CD)
# Freeze Corleone *ADC* : parution MusicBrainz liant Spotify, Deezer et Apple.
_UPC_ADC = "3701421546227"
_RIAA_ARTIST = "Daft Punk"  # catalogue RIAA stable et court (pas de rap FR chez RIAA)


def _riaa_artist_url() -> str:
    """URL de recherche RIAA par artiste, demandée AU SCRAPER.

    Le formulaire du site a été refait le 2026-09-06 (paramètres renommés) : une
    URL recopiée dans ce script se serait périmée sans bruit, et la capture
    aurait enregistré une page vide qu'on aurait prise pour la vérité.
    """
    from src.scrapers.riaa_scraper_v2 import RIAAScraperV2

    return RIAAScraperV2._search_url(artist=_RIAA_ARTIST)


def _riaa_date_url(debut: str, fin: str) -> str:
    """URL de recherche RIAA par dates de certification (cf. `_riaa_artist_url`)."""
    from src.scrapers.riaa_scraper_v2 import RIAAScraperV2

    return RIAAScraperV2._search_url(start=debut, end=fin)


_LRCLIB_PARAMS = {  # /get exact : Josman — Dans le vide (album Matrix, 243 s en base)
    "track_name": "Dans le vide",
    "artist_name": "Josman",
    "album_name": "Matrix",
    "duration": 243,
}
_BPZ_BASE = "https://www.thebackpackerz.com/wp-json/wp/v2"
_GETSONGBPM_LOOKUP = "song:Harder, Better, Faster, Stronger artist:Daft Punk"

# BPI : fenêtre d'UN MOIS figée dans le passé. Le mois (et non le jour) parce
# qu'il faut une page PLEINE — 24 lignes — pour que la fixture éprouve aussi la
# pagination ; et le passé parce que la page d'accueil changerait toutes les
# semaines et périmerait la fixture sans que rien n'ait cassé.
_BPI_DEBUT, _BPI_FIN = "2020-01-01", "2020-01-31"
# SIGALA — EASY LOVE : trois paliers datés dont UN replié derrière « Show 1 more »
# (`div.hidden`). C'est précisément la page qui prouve qu'il ne faut pas se fier
# au texte visible.
_BPI_DETAIL = "/format/2/artist/3345/title/16392"
_BPI_ARTISTE = "sigala"  # 18 entités : l'artiste dont le nom EST une famille d'ids


def _bpi_liste_url(page: int = 1) -> str:
    """URL de recherche BPI, demandée AU SCRAPER (cf. `_riaa_artist_url`)."""
    from src.scrapers.bpi_scraper import BpiScraper

    return BpiScraper().url_liste(debut=_BPI_DEBUT, fin=_BPI_FIN, page=page)


# WhoSampled : Cloudflare Turnstile → route CDP obligatoire (cf. whosampled_fetch).
# Jungle Jack « Dragons Aquatiques » : 3 samples, « Multiple Elements » (DOM relevé
# le 2026-12-31) ; la page sample porte le type fin et les deux ID YouTube.
_WS_ARTISTE = "https://www.whosampled.com/Jungle-Jack/"
_WS_MORCEAU = "https://www.whosampled.com/Jungle-Jack/Dragons-Aquatiques/"
_WS_SAMPLE = (
    "https://www.whosampled.com/sample/1214587/"
    "Jungle-Jack-Dragons-Aquatiques-Patrice-Gelsi-"
    "Les-Fleurs-Enchant%C3%A9es-Du-Jardin-De-Zabriska/"
)


CAPTURES: list[dict] = [
    {
        "name": "deezer_album_upc",
        "path": "deezer/album_civilisation.json",
        "url": f"https://api.deezer.com/album/{_DEEZER_ALBUM_CIVILISATION}",
        "method": "requests",
    },
    {
        "name": "itunes_lookup_upc",
        "path": "itunes/lookup_upc_civilisation.json",
        "url": "https://itunes.apple.com/lookup?"
        + urlencode({"upc": _UPC_CIVILISATION, "country": "fr", "entity": "song"}),
        "method": "requests",
    },
    {
        "name": "discogs_release_cd",
        "path": "discogs/release_civilisation.json",
        "url": f"https://api.discogs.com/releases/{_DISCOGS_RELEASE_CIVILISATION}",
        "method": "discogs",
    },
    {
        "name": "discogs_release_vinyle",
        "path": "discogs/release_vinyle.json",
        "url": f"https://api.discogs.com/releases/{_DISCOGS_RELEASE_VINYLE}",
        "method": "discogs",
    },
    {
        "name": "discogs_release_vinyle_cd",
        "path": "discogs/release_vinyle_cd.json",
        "url": f"https://api.discogs.com/releases/{_DISCOGS_RELEASE_VINYLE_CD}",
        "method": "discogs",
    },
    {
        "name": "musicbrainz_barcode",
        "path": "musicbrainz/release_barcode_adc.json",
        "url": "https://musicbrainz.org/ws/2/release/?"
        + urlencode({"query": f"barcode:{_UPC_ADC}", "fmt": "json"}),
        "method": "musicbrainz",
    },
    {
        "name": "musicbrainz_release_rels",
        "path": "musicbrainz/release_rels_adc.json",
        "url": "https://musicbrainz.org/ws/2/release/42ad49f8-c5eb-4785-befd-22f94860b383?"
        + urlencode({"inc": "url-rels", "fmt": "json"}),
        "method": "musicbrainz",
    },
    {
        "name": "kworb_artist_songs",
        "path": "kworb/artist_songs.html",
        "url": f"https://kworb.net/spotify/artist/{_KWORB_ARTIST_ID}_songs.html",
        "method": "requests",
    },
    {
        "name": "spotify_embed_track",
        "path": "spotify_embed/track.html",
        "url": f"https://open.spotify.com/embed/track/{_SPOTIFY_TRACK_ID}",
        "method": "requests",
        "fallback": "playwright",
    },
    {
        "name": "spotify_web_track",
        "path": "spotify_web/track.html",
        "url": f"https://open.spotify.com/intl-fr/track/{_SPOTIFY_WEB_TRACK_ID}",
        "method": "spotify_web",
    },
    {
        # Un REMIX à trois artistes crédités (Booba, Snight B, SDM) et un single
        # comme disque : la fixture de `parse_track_identity` (2026-09-21).
        "name": "spotify_web_track_remix",
        "path": "spotify_web/track_remix.html",
        "url": "https://open.spotify.com/intl-fr/track/1W4mPC2NDpoKeolyEckBnm",
        "method": "spotify_web",
    },
    {
        # Page ALBUM virtualisée (2026-10-14) : OrelSan *Civilisation Édition
        # Ultime*, 25 pistes annoncées, 23 rendues après déroulement, aucun
        # numéro de disque — d'où `spotify_web` hors des places comparables.
        "name": "spotify_web_album",
        "path": "spotify_web/album_incomplet.html",
        "url": "https://open.spotify.com/intl-fr/album/41zFwISc8IsYEATo4qi1mU",
        "method": "spotify_web",
    },
    {
        "name": "spotify_web_artist",
        "path": "spotify_web/artist.html",
        "url": f"https://open.spotify.com/intl-fr/artist/{_SPOTIFY_WEB_ARTIST_ID}",
        "method": "spotify_web",
    },
    {
        "name": "genius_song_page",
        "path": "genius/song_page.html",
        "url": _GENIUS_SONG_URL,
        "method": "requests",
        "fallback": "playwright",
        # Dépôt public : les paroles sont retirées de la fixture (structure
        # conservée, texte remplacé) — voir `expurger_paroles`.
        "expurger": "paroles",
    },
    {
        "name": "genius_instrumental_page",
        "path": "genius/instrumental_page.html",
        "url": _GENIUS_INSTRUMENTAL_URL,
        "method": "requests",
        "fallback": "playwright",
        # Aucune parole sur la page : rien à expurger.
    },
    {
        "name": "genius_non_transcrites_page",
        "path": "genius/non_transcrites_page.html",
        "url": _GENIUS_NON_TRANSCRITES_URL,
        "method": "requests",
        "fallback": "playwright",
        # Aucune parole sur la page : rien à expurger.
    },
    {
        "name": "riaa_search",
        "path": "riaa/search_results.html",
        # URL construite par le scraper lui-même : le formulaire du site a changé
        # (2026-09-06) et une URL recopiée ici se serait périmée en silence.
        "url": _riaa_artist_url(),
        "method": "riaa",
    },
    {
        # Recherche par DATES (une journée, timelines comprises) : elle rend le
        # badge COURANT de l'award à la date de la certification qui a matché —
        # Kanye « ALL MINE » 3x Platinum au 2018-09-21, jour de son Platinum.
        # Le palier de la date se lit sur le bouton de partage ; la timeline
        # sert d'oracle dans `test_riaa_recherche_par_dates.py`.
        "name": "riaa_search_by_date",
        "path": "riaa/search_by_date.html",
        "url": _riaa_date_url("2018-09-21", "2018-09-21"),
        "method": "riaa",
    },
    {
        "name": "bpi_list",
        "path": "bpi/bpi_list.html",
        "url": _bpi_liste_url(),
        "method": "bpi",
    },
    {
        # Page de CONTINUATION : le site rend un `<table>` complet à la page 1
        # puis des `<tr>` NUS ensuite (htmx les ajoute au tableau affiché). Cette
        # fixture existe parce que la première version du scraper cherchait un
        # `<tbody>` ancêtre et s'arrêtait donc à la page 1, soit 24 titres sur
        # ~26 500 — un test bâti sur la seule page 1 ne l'aurait jamais montré.
        "name": "bpi_list_page2",
        "path": "bpi/bpi_list_page2.html",
        "url": _bpi_liste_url(page=2),
        "method": "bpi",
    },
    {
        # DERNIÈRE page d'une liste : elle porte encore des lignes ET la
        # sentinelle « No more certified awards found ». Un motif trop tolérant
        # y voyait une recherche vide et jetait la page — 22 titres perdus au
        # balayage complet. Cette fixture existe pour que ça ne repasse pas.
        "name": "bpi_list_derniere",
        "path": "bpi/bpi_list_derniere.html",
        "url": _bpi_liste_url(page=3),
        "method": "bpi",
    },
    {
        "name": "bpi_detail",
        "path": "bpi/bpi_detail.html",
        "url": f"https://certified-awards.bpi.co.uk{_BPI_DETAIL}",
        "method": "bpi_nu",
    },
    {
        "name": "bpi_artists",
        "path": "bpi/bpi_artists.html",
        "url": f"https://certified-awards.bpi.co.uk/artists?q={_BPI_ARTISTE}",
        "method": "bpi_nu",
    },
    {
        "name": "brma_year",
        "path": "brma/ultratop_2021_singles.html",
        "url": "https://www.ultratop.be/fr/or-platine/2021/singles",
        "method": "ultratop",
        "params": {"year": 2021, "category": "singles"},
    },
    {
        "name": "lrclib_get",
        "path": "lrclib/get_exact.json",
        "url": f"https://lrclib.net/api/get?{urlencode(_LRCLIB_PARAMS)}",
        "method": "requests",
    },
    {
        "name": "getsongbpm_search",
        "path": "getsongbpm/search.json",
        "url": None,  # construite à la volée avec GETSONGBPM_API_KEY (jamais stockée)
        "method": "getsongbpm",
    },
    # The BACKPACKERZ : API REST WordPress ouverte, sentinelle Isha (tag 350,
    # article 65350 = interview de 2020 aux quatre photos © JuPi).
    {
        "name": "backpackerz_tags",
        "path": "backpackerz/tags_isha.json",
        "url": f"{_BPZ_BASE}/tags?search=isha&per_page=20",
        "method": "requests",
    },
    {
        "name": "backpackerz_posts",
        "path": "backpackerz/posts_tag350.json",
        "url": f"{_BPZ_BASE}/posts?tags=350&per_page=100&_fields=id,title,link,date,featured_media",
        "method": "requests",
    },
    {
        "name": "backpackerz_media_parent",
        "path": "backpackerz/media_parent65350.json",
        "url": f"{_BPZ_BASE}/media?parent=65350&per_page=100&media_type=image",
        "method": "requests",
    },
    {
        "name": "backpackerz_media_search",
        "path": "backpackerz/media_search_isha.json",
        "url": f"{_BPZ_BASE}/media?search=isha&per_page=20&media_type=image",
        "method": "requests",
    },
    {
        "name": "whosampled_artist",
        "path": "whosampled/artist.html",
        "url": _WS_ARTISTE,
        "method": "whosampled",
    },
    {
        "name": "whosampled_track",
        "path": "whosampled/track.html",
        "url": _WS_MORCEAU,
        "method": "whosampled",
    },
    {
        "name": "whosampled_sample",
        "path": "whosampled/sample.html",
        "url": _WS_SAMPLE,
        "method": "whosampled",
    },
]


# ── Méthodes de fetch ──────────────────────────────────────────────────────────
def _fetch_requests(url: str) -> str | None:
    try:
        resp = requests.get(url, headers={"User-Agent": _UA}, timeout=30)
        if resp.status_code != 200:
            print(f"   HTTP {resp.status_code}")
            return None
        # Tous les sites capturés servent de l'UTF-8 (piège kworb : pas de
        # charset dans le header → requests retombe en latin-1 et mojibake).
        resp.encoding = "utf-8"
        return resp.text
    except requests.RequestException as e:
        print(f"   erreur réseau : {e}")
        return None


def _fetch_playwright(url: str) -> str | None:
    from src.scrapers.playwright_manager import get_playwright

    pw = get_playwright()
    empreinte = options_de_lancement(True, bibliotheque="playwright")
    browser = pw.chromium.launch(headless=True, channel=empreinte.get("channel"))
    try:
        page = browser.new_page(user_agent=empreinte.get("user_agent"))
        page.goto(url, wait_until="domcontentloaded", timeout=45_000)
        page.wait_for_timeout(2_000)
        return page.content()
    except Exception as e:
        print(f"   erreur Playwright : {e}")
        return None
    finally:
        browser.close()


def _fetch_spotify_web(url: str) -> str | None:
    """Spotify web = SPA : `requests` rend 200 sur un HTML VIDE de tout compteur
    (157 Ko sans un seul `playcount`, mesuré le 2026-09-04). On capture donc la
    page RENDUE, via la session patchright du scraper — profil dédié et locale
    épinglée, sinon le libellé des auditeurs mensuels change avec la machine.
    Le JS déplie les titres populaires (5 → 10) avant la capture."""
    from src.concurrency import async_loop
    from src.scrapers.spotify_web_scraper import _EXPAND_JS, SpotifyWebScraper

    async def _run() -> str | None:
        scraper = SpotifyWebScraper(headless=True)
        async with scraper.session() as sess:
            return await sess.fetch(
                url,
                wait_for='css:[data-testid="tracklist-row"]',
                js_before_wait=_EXPAND_JS,
                delay_before_return=1.0,
            )

    try:
        return async_loop.run_sync(_run())
    except Exception as e:
        print(f"   erreur Spotify web : {e}")
        return None


def _fetch_riaa(url: str) -> str | None:
    """RIAA est derrière Cloudflare : on réutilise le rendu patchright du scraper
    (get_details=True pour capturer aussi l'historique MORE DETAILS)."""
    from src.scrapers.riaa_scraper_v2 import RIAAScraperV2

    return RIAAScraperV2(headless=True)._render(url, load_all=True, get_details=True)


def _fetch_ultratop(params: dict) -> str | None:
    """Ultratop = Cloudflare strict : tout navigateur d'automation BOUCLE sur le
    challenge, même en fenêtre visible (piège documenté, JOURNAL 2026-06-29).
    Seule la route CDP passe, et c'est `ultratop_fetch` qui la pose — le script
    la préparait lui-même, en bricolant la constante de la base par-dessus."""
    from src.scrapers.ultratop_fetch import fetch_ultratop_html, preparer_route_cdp

    if not preparer_route_cdp():
        print("   Chrome introuvable — route CDP obligatoire pour Ultratop (cf. JOURNAL)")
        return None
    return fetch_ultratop_html(params["year"], params["category"])


def _fetch_whosampled(url: str) -> str | None:
    """WhoSampled = Cloudflare Turnstile interactif : seule la route CDP passe
    (comme Ultratop). La PREMIÈRE capture peut demander de résoudre le défi UNE
    fois dans le profil du Chrome de debug (ensuite le cookie cf_clearance
    persiste), WhoSampled n'étant pas encore vu par ce profil."""
    from src.scrapers.whosampled_fetch import fetch_whosampled_html, preparer_route_cdp

    if not preparer_route_cdp():
        print("   Chrome introuvable — route CDP obligatoire pour WhoSampled")
        return None
    return fetch_whosampled_html(url)


def _fetch_bpi(url: str, *, hx: bool = True) -> str | None:
    """GET nu + en-tête htmx. Aucun navigateur : le site est rendu côté serveur.

    `hx=False` pour les pages complètes (détail, annuaire), qui n'attendent pas
    l'en-tête — seul l'endpoint de résultats en dépend, et sans lui il rend une
    coquille vide qu'on prendrait pour une page valide.
    """
    import httpx

    from src.scrapers.bpi_scraper import _HX, _UA

    try:
        reponse = httpx.get(
            url, headers={**_UA, **(_HX if hx else {})}, timeout=30, follow_redirects=True
        )
        reponse.raise_for_status()
        return reponse.text
    except httpx.HTTPError as e:
        print(f"  ✗ BPI : {type(e).__name__}: {e}")
        return None


def _fetch_json(url: str, headers: dict) -> str | None:
    """JSON d'une API, ré-indenté ; l'en-tête (token) n'est jamais écrit."""
    try:
        resp = requests.get(url, headers={"User-Agent": _UA, **headers}, timeout=30)
        if resp.status_code != 200:
            print(f"   HTTP {resp.status_code}")
            return None
        return json.dumps(resp.json(), indent=1, ensure_ascii=False)
    except (requests.RequestException, ValueError) as e:
        print(f"   erreur : {e}")
        return None


def _fetch_discogs(url: str) -> str | None:
    token = os.getenv("DISCOGS_TOKEN") or os.getenv("DISCOGS_USER_TOKEN")
    return _fetch_json(url, {"Authorization": f"Discogs token={token}"} if token else {})


def _fetch_musicbrainz(url: str) -> str | None:
    from src.api.musicbrainz_api import _USER_AGENT

    return _fetch_json(url, {"User-Agent": _USER_AGENT})


def _fetch_getsongbpm() -> str | None:
    api_key = os.getenv("GETSONGBPM_API_KEY")
    if not api_key:
        print("   GETSONGBPM_API_KEY absente → capture sautée")
        return None
    params = {"api_key": api_key, "type": "both", "lookup": _GETSONGBPM_LOOKUP, "limit": 5}
    try:
        resp = requests.get(
            "https://api.getsong.co/search/",
            params=params,
            timeout=15,
            headers={"Accept": "application/json", "User-Agent": _UA},
        )
        if resp.status_code != 200:
            print(f"   HTTP {resp.status_code}")
            return None
        data = resp.json()
        if not isinstance(data.get("search"), list) or not data["search"]:
            print(f"   réponse sans résultats : {str(data)[:200]}")
            return None
        return json.dumps(data, indent=2, ensure_ascii=False)
    except (requests.RequestException, ValueError) as e:
        print(f"   erreur : {e}")
        return None


# ── Capture ────────────────────────────────────────────────────────────────────
def expurger_paroles(html: str) -> str:
    """Remplace le TEXTE des conteneurs de paroles Genius par un placeholder.

    La structure reste intacte (conteneurs, <br>, entêtes de section « [Couplet 1] »)
    pour que le parseur soit testé sur la vraie page ; seul le contenu protégé
    part. Les tests vérifient la forme (sections, sauts de ligne), pas les mots.
    """
    from bs4 import BeautifulSoup, NavigableString

    soup = BeautifulSoup(html, "html.parser")
    n = 0
    for conteneur in soup.select('[data-lyrics-container="true"]'):
        for chaine in list(conteneur.find_all(string=True)):
            texte = chaine.strip()
            if not texte or texte.startswith("["):
                continue
            n += 1
            chaine.replace_with(NavigableString(f"Paroles retirées de la fixture, ligne {n}"))
    print(f"   paroles expurgées : {n} lignes")
    return str(soup)


def capture_one(entry: dict) -> bool:
    print(f"→ {entry['name']} ({entry['path']})")
    method = entry["method"]
    if method == "requests":
        content = _fetch_requests(entry["url"])
        if content is None and entry.get("fallback") == "playwright":
            print("   requests KO → tentative Playwright")
            content = _fetch_playwright(entry["url"])
    elif method == "playwright":
        content = _fetch_playwright(entry["url"])
    elif method == "spotify_web":
        content = _fetch_spotify_web(entry["url"])
    elif method == "riaa":
        content = _fetch_riaa(entry["url"])
    elif method == "ultratop":
        content = _fetch_ultratop(entry["params"])
    elif method == "whosampled":
        content = _fetch_whosampled(entry["url"])
    elif method == "bpi":
        content = _fetch_bpi(entry["url"])
    elif method == "bpi_nu":
        content = _fetch_bpi(entry["url"], hx=False)
    elif method == "getsongbpm":
        content = _fetch_getsongbpm()
    elif method == "discogs":
        content = _fetch_discogs(entry["url"])
    elif method == "musicbrainz":
        content = _fetch_musicbrainz(entry["url"])
    else:
        print(f"   méthode inconnue : {method}")
        return False

    if not content:
        print("   ❌ capture échouée")
        return False

    if entry.get("expurger") == "paroles":
        content = expurger_paroles(content)

    target = FIXTURES_DIR / entry["path"]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    meta = {
        "name": entry["name"],
        "url": entry["url"],
        "method": method,
        "captured_at": datetime.now().isoformat(timespec="seconds"),
        "size_bytes": len(content.encode("utf-8")),
    }
    target.with_suffix(target.suffix + ".meta.json").write_text(
        json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"   ✅ {meta['size_bytes']:,} octets → {target.relative_to(FIXTURES_DIR.parent.parent)}")
    return True


def _matches(entry: dict, tokens: list[str]) -> bool:
    source_dir = entry["path"].split("/", 1)[0]
    return any(t == entry["name"] or t == source_dir or entry["name"].startswith(t) for t in tokens)


def main() -> int:
    parser = argparse.ArgumentParser(description="Capture les fixtures des tests de parsers")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--list", action="store_true", help="liste les captures disponibles")
    group.add_argument("--all", action="store_true", help="capture tout")
    group.add_argument(
        "--only",
        metavar="NOMS",
        help="captures ciblées, séparées par des virgules (nom ou source, ex. kworb,riaa)",
    )
    args = parser.parse_args()

    if args.list:
        for entry in CAPTURES:
            print(f"  {entry['name']:<22} {entry['method']:<11} → tests/fixtures/{entry['path']}")
        return 0

    if args.only:
        tokens = [t.strip() for t in args.only.split(",") if t.strip()]
        selected = [e for e in CAPTURES if _matches(e, tokens)]
        if not selected:
            print(f"Aucune capture ne correspond à : {args.only} (voir --list)")
            return 1
    else:
        selected = CAPTURES

    failures = 0
    for i, entry in enumerate(selected):
        if i:
            time.sleep(DELAY_BETWEEN_REQUESTS)
        if not capture_one(entry):
            failures += 1

    print(f"\n{len(selected) - failures}/{len(selected)} capture(s) réussie(s)")
    if failures:
        print("Relancer les captures en échec avec --only, ou voir docs/maintenance-sources.md")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
