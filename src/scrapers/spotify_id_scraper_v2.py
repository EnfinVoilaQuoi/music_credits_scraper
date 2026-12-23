"""
Scraper Spotify ID — version Playwright
Recherche directe sur open.spotify.com/search
"""

import json
import re
import threading
import urllib.parse

import requests
from playwright.sync_api import (
    Browser,
    BrowserContext,
    Page,
)
from playwright.sync_api import (
    Error as PlaywrightError,
)
from playwright.sync_api import (
    Playwright as PlaywrightInstance,
)
from playwright.sync_api import (
    TimeoutError as PlaywrightTimeoutError,
)

from src.config import CACHES_DIR, settings
from src.observability import source_usage
from src.observability.issues import IssueKind
from src.scrapers.empreinte_navigateur import options_de_lancement, ua_pour_requetes
from src.scrapers.playwright_manager import get_playwright, rendre_playwright
from src.utils.fichiers_json import ecrire_atomique, lire_cache
from src.utils.logger import get_logger
from src.utils.title_matching import contains_as_words, names_match_as_words, normalize_name

logger = get_logger(__name__)

#: Clé de `source_health.SOURCES` sous laquelle cet usage est compté.
_SOURCE = "spotify_embed"

#: Plancher de pertinence sous lequel AUCUN identifiant n'est retenu
#: (`Settings.spotify_id_min_relevance`, calibré sur données — cf. config.py).
_MIN_RELEVANCE = settings.spotify_id_min_relevance


def url_de_recherche(requete: str, onglet: str | None = None) -> str:
    """L'adresse de la recherche Spotify pour `requete`, onglet éventuel en plus
    (`artists`). La requête est un SEGMENT de chemin : son « / » s'encode
    (`safe=""`). Laissé tel quel, « Testify / The Next One » coupait l'adresse,
    la page ne rendait aucune piste et chaque fiche au titre à « / » (medleys,
    dates de freestyle, « 68 3/4 ») finissait en timeout — les 270 échecs suivis
    `spotify_embed` du 2026-11-26, sans exception. Seul constructeur des deux
    voies (jumeaux sync / async).

    Un « % » devient une espace : même encodé (`%25`), le lecteur web le décode deux
    fois et affiche « Une erreur s'est produite » (« 18% » de Ninho, 2026-12-17)."""
    sans_pourcent = " ".join(requete.replace("%", " ").split())
    url = f"https://open.spotify.com/search/{urllib.parse.quote(sans_pourcent, safe='')}"
    return f"{url}/{onglet}" if onglet else url


#: User-Agent des lectures d'embed en `requests` NU (artistes, identité). Une
#: seule définition : deux copies divergent, et celle qu'on ne regarde pas est
#: toujours la mauvaise. À la version du Chrome installé (`empreinte_navigateur`).
_UA = ua_pour_requetes()

#: Un lien relatif du lecteur web, locale comprise : `/track/<id>` (2026-07-18), puis
#: `/intl-fr/track/<id>` depuis décembre 2026 — refusé, il rendait TOUTE recherche muette
#: (parse, du 2026-12-08 au 2026-12-15).
_HREF_RELATIF = re.compile(r"/(?:intl-[a-z]+/)?(?:track|artist)/")


class SpotifyIDScraper:
    """Scraper pour récupérer les IDs Spotify via recherche directe (Playwright)"""

    def __init__(self, cache_file: str | None = None, headless: bool = True):
        # Ancré sur la racine du projet, pas sur le dossier courant.
        self.cache_file = cache_file or str(CACHES_DIR / "spotify_ids_cache.json")
        self.cache = self._load_cache()
        self.headless = headless
        self._playwright: PlaywrightInstance | None = None
        self.browser: Browser | None = None
        self.context: BrowserContext | None = None
        self.page: Page | None = None
        self._timeout = 20_000  # ms

        self.spotify_id_patterns = [
            r"open\.spotify\.com/(?:intl-[a-z]{2}/)?track/([a-zA-Z0-9]{22})",
            r"spotify\.com/track/([a-zA-Z0-9]{22})",
            r"spotify:track:([a-zA-Z0-9]{22})",
            r"/track/([a-zA-Z0-9]{22})(?:\?|$|/)",
        ]

        self.spotify_artist_id_patterns = [
            r"open\.spotify\.com/(?:intl-[a-z]{2}/)?artist/([a-zA-Z0-9]{22})",
            r"spotify\.com/artist/([a-zA-Z0-9]{22})",
            r"spotify:artist:([a-zA-Z0-9]{22})",
            r"/artist/([a-zA-Z0-9]{22})(?:\?|$|/)",
        ]

        self._owner_thread: int | None = None
        # Init PARESSEUSE : le driver est créé au premier usage, dans le thread
        # qui l'utilise (Playwright Sync est lié au thread de création)
        logger.info(f"SpotifyIDScraper initialisé (headless={headless}, driver lazy)")

    # ──────────────────────────────────────────────────────────────────────────
    # Init / cleanup
    # ──────────────────────────────────────────────────────────────────────────

    def _ensure_driver(self):
        """Crée (ou re-crée) le driver si absent ou créé dans un autre thread."""
        if self.page is not None and self._owner_thread == threading.get_ident():
            return
        if self.page is not None:
            logger.info("♻️ SpotifyID: changement de thread détecté — réinitialisation du driver")
        self._cleanup_resources()
        self._init_driver()

    def _init_driver(self):
        try:
            logger.info(f"🌐 Initialisation Playwright SpotifyID (headless={self.headless})...")
            self._playwright = get_playwright()
            self._owner_thread = threading.get_ident()
            empreinte = options_de_lancement(self.headless, bibliotheque="playwright")
            self.browser = self._playwright.chromium.launch(
                headless=self.headless,
                channel=empreinte.get("channel"),
                args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"],
            )
            self.context = self.browser.new_context(
                viewport={"width": 1920, "height": 1080},
                user_agent=empreinte.get("user_agent"),
            )
            self.context.route("**/*.{png,jpg,jpeg,gif,webp,svg,ico}", lambda route: route.abort())
            self.page = self.context.new_page()
            self.page.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
            )
            logger.info("✅ SpotifyIDScraper: Playwright initialisé")
        except Exception as e:
            logger.error(f"❌ Erreur initialisation Playwright SpotifyID: {e}")
            self._cleanup_resources()
            raise

    def _cleanup_resources(self):
        for attr in ("page", "context", "browser"):
            obj = getattr(self, attr, None)
            if obj:
                try:
                    obj.close()
                except PlaywrightError:
                    pass
                setattr(self, attr, None)
        # Un autre fil ne peut pas la rendre : l'instance est liée au fil qui l'a empruntée.
        if self._playwright is not None and self._owner_thread == threading.get_ident():
            rendre_playwright()
        self._playwright = None

    # ──────────────────────────────────────────────────────────────────────────
    # Cache
    # ──────────────────────────────────────────────────────────────────────────

    def _load_cache(self):
        return lire_cache(self.cache_file)

    def _save_cache(self):
        try:
            ecrire_atomique(self.cache_file, self.cache)
        except (OSError, TypeError) as e:
            logger.error(f"Erreur sauvegarde cache: {e}")

    def _get_cache_key(self, artist: str, title: str) -> str:
        return f"{artist.lower().strip()}::{title.lower().strip()}"

    def oublier_identifiant(self, spotify_id: str) -> int:
        """Retire un identifiant du cache, sous TOUTES les requêtes qui le servent.

        Pendant du rejet d'un identifiant en base. Sans lui, le cache le
        resservait sans toucher au réseau — d'où les mêmes refus run après run :
        mesuré le 2026-09-09, 29 identifiants du cache répondaient à plusieurs
        requêtes, dont un à **onze** titres différents, et
        `3VXzVGAWFSrH47dBtTOPws` répondait encore à six requêtes après avoir été
        retiré de la base la veille.

        C'est le troisième des gestes indissociables du rejet YouTube — oublier
        la vidéo, effacer la colonne, PURGER LE CACHE DE RECHERCHE — dont il
        manquait ici l'équivalent. La clé étant `artiste::titre` et non l'ID, il
        faut balayer les valeurs : un même identifiant fautif peut répondre à
        des dizaines de requêtes sans rapport.

        Returns:
            Nombre d'entrées de cache retirées.
        """
        cles = [k for k, v in self.cache.items() if v == spotify_id]
        for cle in cles:
            del self.cache[cle]
        if cles:
            self._save_cache()
            logger.info(
                f"🧹 Cache Spotify ID : {len(cles)} requête(s) oubliée(s) pour {spotify_id}"
            )
        return len(cles)

    # ──────────────────────────────────────────────────────────────────────────
    # Logique pure (inchangée)
    # ──────────────────────────────────────────────────────────────────────────

    def extract_artist_id_from_url(self, url: str) -> str | None:
        # Drift site 2026-07-18 : la recherche Spotify sert des hrefs RELATIFS
        # (`/artist/<id>`) — l'ancien garde « 'spotify' dans l'URL » les rejetait
        # tous (source muette). Les chemins relatifs /artist/ sont donc admis.
        if not url or ("spotify" not in url.lower() and not _HREF_RELATIF.match(url)):
            return None
        for pattern in self.spotify_artist_id_patterns:
            match = re.search(pattern, url)
            if match:
                aid = match.group(1)
                if len(aid) == 22 and re.match(r"^[a-zA-Z0-9_-]+$", aid):
                    return aid
        return None

    def extract_spotify_id_from_url(self, url: str) -> str | None:
        # Drift site 2026-07-18 : hrefs RELATIFS `/track/<id>` (cf. artist ci-dessus).
        if not url or ("spotify" not in url.lower() and not _HREF_RELATIF.match(url)):
            return None
        for pattern in self.spotify_id_patterns:
            match = re.search(pattern, url)
            if match:
                sid = match.group(1)
                if len(sid) == 22 and re.match(r"^[a-zA-Z0-9_-]+$", sid):
                    return sid
        return None

    @staticmethod
    def _normalize_apostrophes(s: str) -> str:
        """Unifie les apostrophes typographiques (' ' ` ´) → apostrophe droite."""
        for apo in ("’", "‘", "`", "´"):
            s = s.replace(apo, "'")
        return s

    def _calculate_relevance(self, artist: str, title: str, text: str) -> float:
        if not text:
            return 0.5
        score = 0.0
        # Par MOTS ENTIERS, jamais par sous-chaîne (2026-10-11) : « SCH » était
        # « contenu » dans « ScHoolboy Q », « fin » dans « infinity » — la règle
        # des noms du 2026-09-04 n'avait pas atteint ce score.
        artiste = normalize_name(self._normalize_apostrophes(artist))
        titre = normalize_name(self._normalize_apostrophes(title))
        texte = normalize_name(self._normalize_apostrophes(text))
        mots_du_texte = set(texte.split())
        if artiste and contains_as_words(artiste, texte):
            score += 0.4
        titre_present = bool(titre) and contains_as_words(titre, texte)
        if titre_present:
            score += 0.4
        for word in artiste.split():
            if len(word) > 2 and word in mots_du_texte:
                score += 0.1
        for word in titre.split():
            if len(word) > 2 and word in mots_du_texte:
                score += 0.1
                titre_present = True
        # Sans un mot du TITRE, le candidat n'est qu'« un morceau de l'artiste » :
        # il ne doit pas atteindre le plancher (0,60). Un nom en deux mots
        # (« Kid Cudi », « BEN plg ») y arrivait seul (0,4 + 0,1 + 0,1) — 387
        # sélections à 0,60 sur la série du 2026-10-01/04 (CORRECTIFS 1.12).
        if not titre_present:
            score = min(score, 0.5)
        return min(score, 1.0)

    # ──────────────────────────────────────────────────────────────────────────
    # Cookies
    # ──────────────────────────────────────────────────────────────────────────

    def _handle_cookies(self):
        cookie_selectors = [
            "button[id='onetrust-accept-btn-handler']",
            "button[data-testid='accept-all-cookies']",
            "button[class*='accept-all']",
            "#onetrust-accept-btn-handler",
        ]
        for selector in cookie_selectors:
            try:
                btn = self.page.query_selector(selector)
                if btn and btn.is_visible():
                    btn.click()
                    logger.info(f"✅ Cookies acceptés via: {selector}")
                    return
            except PlaywrightError:
                continue

    # ──────────────────────────────────────────────────────────────────────────
    # Recherche d'un ID : voir `SpotifyIDScraperAsync.get_spotify_id_async`
    # ──────────────────────────────────────────────────────────────────────────

    # ── Fin de la recherche d'ID : utilisée par `SpotifyIDScraperAsync` ───────
    # (la recherche elle-même, avec son navigateur, vit dans la sous-classe ;
    # le plancher de pertinence et le constat d'absence sont ici.)

    def _retenir(self, obs, title: str, cache_key: str, best: dict) -> str | None:
        """Le candidat retenu, ou un refus MOTIVÉ (absence constatée).

        L'arbitrage LLM des candidats ambigus est RETIRÉ (décision utilisateur
        2026-10-12) : mesuré sur 300 fiches, il se déclenchait 13 fois, en
        corrigeait 1 et en cassait 2 — et son verdict dépendait de ce
        qu'Ollama tourne ou non."""
        # PLANCHER de pertinence. La recherche Spotify rend TOUJOURS quelque
        # chose — titres voisins, recommandations — donc `found_tracks` n'est
        # jamais vide et, sans plancher, un identifiant était toujours produit :
        # littéralement `found_tracks[0]`, même à 0,0. Mesuré le 2026-09-09 sur
        # 36 requêtes réelles : **36 identifiants rendus, 19 faux** (53 %), et 16
        # des 17 sous 0,60 étaient tous faux.
        #
        # Refuser est un BON résultat : « pas sur Spotify » est un verdict
        # légitime (freestyles, Booska, lives, inédits), et
        # `spotify_id_checked_at` (e17) le date pour qu'on ne cherche pas en
        # boucle. Le garde-fou de justesse (`spotify_identity`) reste la dernière
        # ligne ; ce plancher lui épargne le travail et surtout empêche le cache
        # de se remplir de faux.
        if best["relevance"] < _MIN_RELEVANCE:
            logger.info(
                f"∅ Meilleur candidat trop peu pertinent pour '{title}' : "
                f"{best['id']} à {best['relevance']:.2f} < {_MIN_RELEVANCE:.2f} — "
                f"aucun identifiant retenu"
            )
            obs.absent(f"aucun candidat pertinent pour '{title}'")
            self.cache[cache_key] = "not_found"
            self._save_cache()
            return None

        sid = best["id"]
        logger.info(f"✅ SÉLECTIONNÉ: {sid} (relevance: {best['relevance']:.2f})")
        self.cache[cache_key] = sid
        self._save_cache()
        obs.ok()
        return sid

    @staticmethod
    def _rien_trouve(obs, title: str, had_errors: bool, timeouts: int) -> None:
        """Aucun candidat lu : ce n'est JAMAIS une absence constatée.

        La recherche Spotify rend toujours des titres voisins (cf. plancher) :
        une page SANS aucun lien de piste n'a pas été rendue — erreurs, délai
        dépassé, ou sélecteurs cassés. Le dire en « absent » faisait dater un
        faux « pas sur Spotify » (`spotify_id_checked_at`) sur une panne ; rien
        n'est mis en cache non plus (2026-09-28).
        """
        logger.warning(f"❌ Aucun candidat Spotify lu pour '{title}'")
        if had_errors:
            obs.fail(IssueKind.UNREACHABLE, "recherche interrompue par des erreurs techniques")
        elif timeouts:
            obs.fail(IssueKind.TIMEOUT, f"aucune page de résultats rendue ({timeouts} délai(s))")
        else:
            obs.fail(IssueKind.PARSE, "pages rendues sans lien de piste lisible")
        return None

    # ── Artistes d'un track via la page EMBED (server-rendered, fiable) ───────
    #
    # La page track normale est une app JS : son HTML brut est une coquille dont
    # le premier `spotify:artist:` venu appartient souvent aux recommandations
    # (bug historique : le vote d'ID artiste élisait Limsa d'Aulnay pour des
    # morceaux crédités ISHA seul). La page /embed/track/{id} contient un JSON
    # __NEXT_DATA__ avec les crédits EXACTS du morceau : [{name, uri}].

    @staticmethod
    def _parse_embed_entity(html: str) -> dict | None:
        """L'entité du `__NEXT_DATA__` d'une page embed, ou None.

        Point de lecture UNIQUE de ce JSON : le titre, les artistes et la durée
        y vivent ensemble, et les extraire à deux endroits ferait deux fois le
        même travail avec deux fois l'occasion de diverger.
        """
        m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html or "", re.S)
        if not m:
            return None
        try:
            data = json.loads(m.group(1))
            return (
                (((data.get("props") or {}).get("pageProps") or {}).get("state") or {}).get("data")
                or {}
            ).get("entity") or None
        except (ValueError, AttributeError, TypeError) as e:
            logger.debug(f"Parse __NEXT_DATA__ embed échoué: {e}")
            return None

    @classmethod
    def _parse_embed_artists(cls, html: str) -> list[dict[str, str]]:
        """Extrait [{'name', 'id'}] du __NEXT_DATA__ d'une page embed."""
        entity = cls._parse_embed_entity(html) or {}
        out = []
        for a in entity.get("artists") or []:
            sid = cls._id_artiste(a.get("uri"))
            if sid:
                out.append({"name": (a.get("name") or "").strip(), "id": sid})
        return out

    @classmethod
    def _identite_depuis_embed(cls, html: str) -> dict | None:
        """Ce que Spotify dit d'un morceau : titre, artistes, durée en secondes.

        C'est l'ORACLE d'identité d'un `spotify_id` — le seul moyen de savoir
        qu'un ID écrit en base désigne bien le morceau qui le porte. La durée
        compte autant que le titre : elle est objective là où un titre peut
        s'écrire de dix façons.
        """
        entity = cls._parse_embed_entity(html)
        if not entity or not entity.get("name"):
            return None
        ms = entity.get("duration")
        credites = [a for a in entity.get("artists") or [] if isinstance(a, dict)]
        return {
            "name": (entity.get("name") or "").strip(),
            "artists": [(a.get("name") or "").strip() for a in credites],
            # ALIGNÉ sur `artists` (None quand l'URI manque) : le NOM ne
            # distingue pas deux homonymes, l'URI si (2026-10-14, Lunatic).
            "artist_ids": [cls._id_artiste(a.get("uri")) for a in credites],
            "duration": round(ms / 1000) if isinstance(ms, (int, float)) and ms > 0 else None,
            # 2026-10-14 : ce que l'embed portait déjà sans être lu. La POCHETTE
            # (empreinte de l'image, toutes tailles confondues) désigne le disque :
            # deux pistes qui la partagent sont sur la même parution.
            "pochette": cls._pochette(entity),
            "release_date": cls._date_de_sortie(entity),
            "explicit": (
                entity.get("isExplicit") if isinstance(entity.get("isExplicit"), bool) else None
            ),
        }

    _POCHETTE_RE = re.compile(r"/image/ab67616d[0-9a-f]{8}([0-9a-f]{16,})")

    @classmethod
    def _pochette(cls, entity: dict) -> str | None:
        """L'empreinte de la pochette : l'URL change avec la TAILLE (préfixe
        `ab67616d` + 8 caractères de format : 00001e02, 00004851, 0000b273),
        pas la suite, qui désigne l'image."""
        images = ((entity.get("visualIdentity") or {}).get("image")) or []
        for image in images:
            m = cls._POCHETTE_RE.search(str((image or {}).get("url") or ""))
            if m:
                return m.group(1)
        return None

    @staticmethod
    def _date_de_sortie(entity: dict) -> str | None:
        """`releaseDate.isoString` → `AAAA-MM-JJ` (date de la PARUTION servie)."""
        iso = str(((entity.get("releaseDate") or {}).get("isoString")) or "")
        return iso[:10] if re.fullmatch(r"\d{4}-\d{2}-\d{2}.*", iso) else None

    @staticmethod
    def _id_artiste(uri) -> str | None:
        """`spotify:artist:XYZ` → `XYZ` ; toute autre forme → None."""
        uri = str(uri or "")
        if not uri.startswith("spotify:artist:"):
            return None
        return uri.rsplit(":", 1)[-1] or None

    @staticmethod
    def _titre_de_page(identite: dict | None) -> str | None:
        """« Titre • Artiste, Artiste » — la forme stockée en `spotify_page_title`."""
        if not identite:
            return None
        artistes = ", ".join(a for a in identite["artists"] if a)
        return f"{identite['name']} • {artistes}" if artistes else identite["name"]

    @staticmethod
    def _url_embed(track_spotify_id: str) -> str:
        return f"https://open.spotify.com/embed/track/{track_spotify_id}"

    def get_track_artists(self, track_spotify_id: str) -> list[dict[str, str]]:
        """Artistes crédités sur un track : [{'name', 'id'}], ordre Spotify.

        Voie 1 : requests sur la page embed (léger, server-rendered).
        Voie 2 : Playwright sur la même page si requests échoue.
        """
        url = self._url_embed(track_spotify_id)

        try:
            # Par le point de passage : gardé brut, rejouable (chantier E).
            resp = source_usage.requests_get(
                "spotify_embed", url, timeout=15, headers={"User-Agent": _UA}
            )
            if resp.ok:
                resp.encoding = "utf-8"  # noms d'artistes accentués (anti-mojibake)
                artists = self._parse_embed_artists(resp.text)
                if artists:
                    return artists
        except requests.RequestException as e:
            logger.debug(f"Embed via requests échoué ({track_spotify_id}): {e}")

        try:
            self._ensure_driver()
            self.page.goto(url, wait_until="domcontentloaded", timeout=30_000)
            return self._parse_embed_artists(self.page.content())
        except (PlaywrightError, AttributeError, TypeError, ValueError) as e:
            logger.error(f"❌ Embed via Playwright échoué ({track_spotify_id}): {e}")
            return []

    def get_artist_id_from_track(
        self, track_spotify_id: str, expected_name: str = None
    ) -> str | None:
        """
        Déduit l'ID Spotify de l'ARTISTE depuis un de ses morceaux (page embed).

        expected_name : si fourni, retourne l'ID de l'artiste crédité portant CE
        nom — et None si aucun crédité ne matche (le morceau ne vote pas).
        Indispensable pour les projets communs : sans ça, le premier artiste
        crédité (ex. Limsa d'Aulnay sur les albums Isha × Limsa) rafle le vote.
        """
        artists = self.get_track_artists(track_spotify_id)
        if not artists:
            logger.warning(f"❌ Aucun artiste crédité lisible pour le track {track_spotify_id}")
            return None

        if expected_name:
            for a in artists:
                # Inclusion en MOTS ENTIERS. La comparaison par sous-chaîne nue
                # retenait un homonyme (« Isha » ⊂ « Misha Van Der Werf ») — et
                # cet ID artiste irrigue ensuite ReccoBeats, Kworb et les streams,
                # donc le faux positif ne se voyait qu'en bout de chaîne.
                # `normalize_name` unifie déjà les apostrophes typographiques.
                if names_match_as_words(a["name"], expected_name):
                    logger.info(f"✅ ID artiste (crédité '{a['name']}'): {a['id']}")
                    return a["id"]
            logger.info(
                f"⏭️ '{expected_name}' absent des crédités du track "
                f"{track_spotify_id} ({[a['name'] for a in artists]}) — pas de vote"
            )
            return None

        logger.info(f"✅ ID artiste (1er crédité '{artists[0]['name']}'): {artists[0]['id']}")
        return artists[0]["id"]

    def get_artist_spotify_id(self, artist_name: str) -> str | None:
        """Récupère l'ID Spotify (22 chars) d'un artiste depuis la page de recherche Spotify."""
        logger.info(f"🔍 Recherche ID Spotify artiste pour: '{artist_name}'")

        cache_key = f"artist::{artist_name.lower().strip()}"
        if cache_key in self.cache:
            cached = self.cache[cache_key]
            if cached and cached != "not_found":
                logger.info(f"✅ ID artiste trouvé en cache: {cached}")
                return cached
            # 'not_found' non définitif → on retente

        try:
            self._ensure_driver()
        except PlaywrightError:
            logger.error("❌ Browser non disponible")
            return None

        try:
            search_url = url_de_recherche(artist_name, "artists")
            self.page.goto(search_url, wait_until="domcontentloaded", timeout=30_000)
            self._handle_cookies()

            try:
                self.page.wait_for_selector("a[href*='/artist/']", timeout=self._timeout)
            except PlaywrightTimeoutError:
                logger.warning(f"⏰ Timeout recherche artiste: {artist_name}")
                self.cache[cache_key] = "not_found"
                self._save_cache()
                return None

            links = self.page.query_selector_all("a[href*='/artist/']")
            artist_lower = artist_name.lower()

            for link in links[:20]:
                try:
                    href = link.get_attribute("href") or ""
                    aid = self.extract_artist_id_from_url(href)
                    if not aid:
                        continue
                    link_text = (link.inner_text() or "").lower()
                    parent = link.query_selector("..")
                    parent_text = (parent.inner_text() if parent else "").lower()
                    combined = f"{link_text} {parent_text}"
                    if artist_lower in combined:
                        logger.info(f"✅ ID artiste Spotify trouvé: {aid}")
                        self.cache[cache_key] = aid
                        self._save_cache()
                        return aid
                except (PlaywrightError, AttributeError, TypeError, ValueError):
                    continue

            # Fallback : premier lien artiste sans vérification de nom
            for link in links[:5]:
                try:
                    href = link.get_attribute("href") or ""
                    aid = self.extract_artist_id_from_url(href)
                    if aid:
                        logger.warning(f"⚠️ ID artiste Spotify (fallback, sans vérif nom): {aid}")
                        self.cache[cache_key] = aid
                        self._save_cache()
                        return aid
                except (PlaywrightError, AttributeError, TypeError, ValueError):
                    continue

        except (PlaywrightError, AttributeError, KeyError, TypeError, ValueError) as e:
            logger.error(f"❌ Erreur recherche ID artiste '{artist_name}': {e}")

        self.cache[cache_key] = "not_found"
        self._save_cache()
        return None

    def close(self):
        self._cleanup_resources()
        logger.info("✅ SpotifyIDScraper fermé")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
