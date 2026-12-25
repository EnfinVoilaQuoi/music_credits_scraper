"""
Scraper Genius — VERSION 3 (patchright pour le rendu, BeautifulSoup pour l'extraction)
"""

import re
import time
from datetime import datetime
from typing import Any

from bs4 import BeautifulSoup

from src.config import DELAY_BETWEEN_REQUESTS
from src.models import Credit, CreditRole, ReleaseObservation, Track
from src.models.track import SOURCE_NON_TRANSCRITES
from src.observability import source_usage
from src.scrapers.crawl4ai_scraper_base import CrawlAIScraperBase
from src.utils import credits_genius_api
from src.utils.corrections_fiches import constat_instrumental_refuse
from src.utils.credit_normalize import role_et_libelle
from src.utils.credit_roles import LIBELLES_HORS_CREDITS, map_role, valeur_vide
from src.utils.credit_sources import retirer_source
from src.utils.encodage import reparer_c1
from src.utils.genius_page_etat import cle_adresse, ids_par_adresse
from src.utils.inedits import titre_sans_marqueur
from src.utils.logger import get_logger
from src.utils.paroles_genius import (
    INSTRUMENTAL,
    NON_TRANSCRITES,
    a_des_paroles,
    attribuer_sections,
    inedit_par_le_texte,
    interprete_des_sections,
    paroles_factices,
)
from src.utils.version_heritage import est_herite, est_instrumental

logger = get_logger(__name__)

# Instrumental : Genius remplace les conteneurs de paroles par un placeholder
# `LyricsPlaceholder__Container` / `__Message` (« This song is an instrumental »)
# et pose `"instrumental":true` dans `__PRELOADED_STATE__` (JSON ÉCHAPPÉ dans
# une chaîne JS, d'où la barre oblique optionnelle avant le guillemet).
_LYRICS_PLACEHOLDER_SEL = "[class*='LyricsPlaceholder']"
_INSTRUMENTAL_TEXT = "this song is an instrumental"
_INSTRUMENTAL_STATE = re.compile(r'instrumental\\?":\s*true')
# Paroles pas encore transcrites (2026-09-29) : même placeholder, autre message
# (« Lyrics for this song have yet to be transcribed. Please check back once the
# song has been released. ») et `lyricsPlaceholderReason` dans l'état de la page
# (« unreleased » mesuré sur 30 pages — ce qui n'en fait PAS un inédit : 6 pages
# B.B. Jacques le portent pour des morceaux sortis).
_NON_TRANSCRITES_TEXT = "yet to be transcribed"
_PLACEHOLDER_REASON_STATE = re.compile(r'lyricsPlaceholderReason\\?":\s*\\?"(\w+)')

# ---------------------------------------------------------------------------
# JS injecté dans la page Genius pour révéler la section crédits complète
# ---------------------------------------------------------------------------

_JS_EXPAND_CREDITS = """
(function() {
    // Stratégie 1 : heading "Credits" → chercher un bouton Expand dans les siblings
    const allElements = Array.from(document.querySelectorAll('div, h2, h3, h4, span'));
    for (const el of allElements) {
        if (el.textContent.trim() === 'Credits' && el.children.length === 0) {
            let node = el.parentElement;
            for (let i = 0; i < 8; i++) {
                if (!node) break;
                const btn = node.querySelector('button');
                if (btn && btn.textContent.includes('Expand')) {
                    btn.click();
                    return 'clicked_via_heading';
                }
                node = node.nextElementSibling;
            }
        }
    }
    // Stratégie 2 : tout bouton visible contenant "Expand"
    const buttons = Array.from(document.querySelectorAll('button'));
    for (const btn of buttons) {
        if (btn.textContent.includes('Expand') && btn.offsetParent !== null) {
            btn.click();
            return 'clicked_via_text';
        }
    }
    // Stratégie 3 : heuristique par classe
    const expandBtn = document.querySelector(
        '[class*="ExpandableContent"] button, button[class*="ExpandableContent"]'
    );
    if (expandBtn) { expandBtn.click(); return 'clicked_via_class'; }
    return 'not_found';
})();
"""

#: « La vraie page est là » : des paroles, l'encart qui les remplace
#: (instrumental, pas encore transcrites), ou la page supprimée. Attendre les
#: seules paroles coûtait 15 s par page qui n'en a pas (2026-12-06 : 575 pages,
#: 113 min).
_PAGE_CHARGEE = f"css:[data-lyrics-container='true'], {_LYRICS_PLACEHOLDER_SEL}, .render_404"

#: Page Genius SUPPRIMÉE (2026-11-23) : Genius sert « Oops! Page not found »
#: (titre « Burrr! | Genius », bloc `render_404`), un HTML de ~350 Ko sans
#: conteneur de paroles. Mesuré dans le brut : 1 734 lectures (873 adresses) sur
#: 30 240 portent le bloc, jamais avec des paroles. C'est une RÉPONSE, pas une
#: page lue : rien n'en est tiré, rien n'est effacé (`page_introuvable`).
_MARQUEUR_PAGE_INTROUVABLE = re.compile(r"""class=["']render_404["']""")


def page_introuvable(html: str | None) -> bool:
    """La page servie est le « Oops! Page not found » de Genius (page
    supprimée, ou adresse périmée) : son bloc `render_404`, sans paroles."""
    return bool(
        html and _MARQUEUR_PAGE_INTROUVABLE.search(html) and "data-lyrics-container" not in html
    )


#: Genius écrit une RELATION entre morceaux comme « Titre by Artiste (Ft. X) »,
#: avec une espace INSÉCABLE avant l'artiste — les sections « Remixes »,
#: « Samples », « Songs That Interpolate », « Translations », « Is A Remix Of »…
#: voisines des crédits, que le LLM avalait comme des personnes. Mesuré le
#: 2026-09-21 : 7 867 « crédits » sur 3 763 morceaux (Kanye 3 251). Une vraie
#: personne ne s'appelle pas « X by Y » ; un éditeur « Built by Music »
#: porte une espace ordinaire et reste.
_RELATION_BY = " by\u00a0"


def est_relation_deguisee(nom: str | None) -> bool:
    """Ce « crédit » est en fait une référence à un autre morceau (cf. `_RELATION_BY`)."""
    return bool(nom) and _RELATION_BY in nom


class GeniusScraperV3(CrawlAIScraperBase):
    """
    Scraper Genius v3 — patchright pour le rendu, extraction déterministe du HTML.
    API publique identique à GeniusScraper (v2).
    """

    #: La dernière page lue était le « Page not found » de Genius
    #: (`page_introuvable`) ; posé par chaque lecture.
    derniere_page_introuvable: bool = False

    def __init__(self, headless: bool = True, cdp_url: str | None = None):
        super().__init__(headless, cdp_url=cdp_url)
        #: Écarts API/page du dernier morceau scrapé (None : rien à comparer).
        self.derniers_ecarts_api = None
        logger.info("GeniusScraperV3 initialisé")

    # -------------------------------------------------------------------------
    # API publique
    # -------------------------------------------------------------------------

    def scrape_track_credits(self, track: Track, include_lyrics: bool = True) -> list[Credit]:
        """
        Point d'entrée principal — identique à GeniusScraper.scrape_track_credits().
        Bonus v3 : les paroles structurées sont extraites du MÊME crawl
        (aucune requête supplémentaire) si include_lyrics=True.
        """
        if not track.genius_url:
            logger.warning(f"GeniusScraperV3: pas d'URL Genius pour '{track.title}'")
            return []

        html = self._crawl_page(
            url=track.genius_url,
            js_before_wait=_JS_EXPAND_CREDITS,
            wait_for=_PAGE_CHARGEE,
            wait_timeout=15_000,
            page_timeout=30_000,
            delay_before_return=1.5,
        )
        self.derniere_page_introuvable = page_introuvable(html)
        if self.derniere_page_introuvable:
            # Une RÉPONSE de Genius : la page n'existe plus. Ni lue (pas de
            # `last_scraped`), ni vidée — un échec ou une réponse vide ne
            # remplace rien ; l'appelant en fait un constat daté.
            logger.info(
                f"🚫 Page Genius introuvable (« Page not found ») pour '{track.title}' : "
                "rien n'est effacé"
            )
            self.derniers_ecarts_api = None
            time.sleep(DELAY_BETWEEN_REQUESTS)
            return []
        # « La section crédits de la page a été LUE » : sans cette date, une
        # fiche sans crédit ne dit pas si la page n'en a pas ou si personne ne
        # l'a regardée (*Tu voulais du rap* : paroles lues, crédits jamais —
        # « 🕳️ sans info » la prenait pour vide, 2026-09-26).
        if html:
            track.last_scraped = datetime.now()

        # Paroles + anecdotes depuis le même HTML (gratuit)
        if include_lyrics and html:
            try:
                self._apply_lyrics_from_html(html, track)
            except (AttributeError, KeyError, IndexError, TypeError, ValueError) as e:
                logger.warning(f"GeniusScraperV3: erreur extraction paroles '{track.title}': {e}")

        # Nom d'album depuis la page (l'API /artists/songs ne le fournit pas)
        if html and not getattr(track, "album", None):
            try:
                album = self._extract_album_bs4(html)
                if album:
                    track.album = album
                    # Une page Genius ne donne ici ni ID d'album ni date fiable :
                    # elle devient une proposition, jamais un rapprochement par
                    # titre seul avec une édition/compilation existante.
                    track.release_observations.append(
                        ReleaseObservation(
                            title=album, source="genius_scrape", confidence="suggested"
                        )
                    )
                    logger.info(f"💿 Album détecté pour '{track.title}': {album}")
            except (AttributeError, KeyError, IndexError, TypeError, ValueError) as e:
                logger.debug(f"GeniusScraperV3: album introuvable pour '{track.title}': {e}")

        credits: list[Credit] = []

        # 1. Extraction structurée du HTML (déterministe et complète)
        if html:
            credits = self._extract_fallback_bs4(html)

        if not credits:
            logger.info(f"∅ GeniusScraperV3: aucun crédit trouvé pour '{track.title}'")

        self.derniers_ecarts_api = None
        if credits:
            # Les crédits PROVISOIRES de l'API sont comparés à la page : ce
            # qu'elle confirme (même personne, même rôle) est remplacé par le
            # crédit scrapé, le reste est GARDÉ en 🎫 et signalé — en nombre, il
            # trahirait un parseur qui perd des lignes.
            api = [c for c in track.credits if c.source == credits_genius_api.SOURCE_API]
            if api:
                ecarts = credits_genius_api.comparer(api, credits)
                self.derniers_ecarts_api = ecarts
                if ecarts.signale:
                    logger.warning(
                        f"GeniusScraperV3: '{track.title}' — crédits que seule l'API "
                        f"donne, gardés : absents de la page {ecarts.api_seuls}, "
                        f"rôles en plus {ecarts.roles_divergents}"
                    )
            # Purger les anciens crédits Genius (évite que des erreurs d'anciens
            # runs — ex: titres de tracklist en Writer — persistent en base).
            # La page se RETIRE (`credit_sources`) : un crédit qu'une autre
            # source confirme reste, porté par elle.
            before = len(track.credits)
            track.credits = retirer_source(track.credits, credits_genius_api.SOURCE_SCRAPE)
            purged = before - len(track.credits)
            if purged:
                logger.info(f"GeniusScraperV3: {purged} ancien(s) crédit(s) Genius purgé(s)")
            # La même page vaut pour les lignes sœurs : `save_track` y
            # remplacera les anciens crédits `genius` (sinon l'union les
            # réinjecte — fragments « Recorded At » revenus le 2026-09-26).
            track._credits_genius_frais = True

        # Les `genius_api` que la page confirme partent AVANT l'ajout :
        # `add_credit` dédoublonne sans regarder la source, un provisoire resté
        # en place écarterait le crédit scrapé identique.
        # Même chose pour un crédit HÉRITÉ d'une autre fiche (2026-10-20, Kanye
        # « They Say (Instrumental) ») : à la même clé, il bloquait le crédit
        # de la page, qui disparaissait — la fiche restait « jamais scrapée ».
        # Le crédit scrapé garde les sources tierces qui confirmaient celui
        # qu'il remplace (`transmettre_confirmations`).
        confirmes = {credits_genius_api.cle_credit(c): c for c in credits}
        gardes = []
        for c in track.credits:
            cle = credits_genius_api.cle_credit(c)
            if (
                c.source == credits_genius_api.SOURCE_API or est_herite(c.source)
            ) and cle in confirmes:
                credits_genius_api.transmettre_confirmations(c, confirmes[cle])
                continue
            gardes.append(c)
        track.credits = gardes
        for credit in credits:
            track.add_credit(credit)

        logger.info(f"GeniusScraperV3: {len(credits)} crédit(s) pour '{track.title}'")
        time.sleep(DELAY_BETWEEN_REQUESTS)
        return credits

    def scrape_multiple_tracks(self, tracks, progress_callback=None, should_stop=None) -> dict:
        """Scrape plusieurs morceaux — même interface que GeniusScraper.scrape_multiple_tracks().

        `should_stop` est testé ENTRE deux pages : les suivantes restent non lues,
        ni échec ni constat."""
        results = {
            "success": 0,
            "failed": 0,
            "errors": [],
            "albums_scraped": set(),
            # Crédits API comparés puis remplacés, et morceaux où ils
            # contredisaient la page (titre → écarts).
            "api_remplaces": 0,
            "api_ecarts": {},
            # Morceaux dont la page est le « Page not found » de Genius.
            "introuvables": [],
        }
        total = len(tracks)
        for i, track in enumerate(tracks):
            if should_stop is not None and should_stop():
                logger.info(f"⏹️ V3: arrêt demandé, {total - i} page(s) non lue(s)")
                break
            try:
                logger.info(f"V3: scraping {i+1}/{total}: {track.title}")
                self.derniers_ecarts_api = None
                with source_usage.track_scope(track.id):
                    self.scrape_track_credits(track)
                if self.derniere_page_introuvable:
                    # Un constat, ni un succès ni un échec.
                    results["introuvables"].append(track.id)
                    if progress_callback:
                        progress_callback(i + 1, total, track.title)
                    continue
                ecarts = self.derniers_ecarts_api
                if ecarts is not None:
                    results["api_remplaces"] += 1
                    if ecarts.signale:
                        results["api_ecarts"][track.title] = ecarts
                # Des crédits API seuls ne font pas un scrape réussi.
                if credits_genius_api.a_des_credits_scrapes(track.credits):
                    results["success"] += 1
                else:
                    results["failed"] += 1
                    logger.info(f"∅ V3: aucun crédit pour '{track.title}'")
            except Exception as e:
                # Boucle batch résiliente : l'échec d'un morceau est consigné et
                # n'arrête pas les suivants. logger.exception = trace complète.
                results["failed"] += 1
                results["errors"].append({"track": track.title, "error": str(e)})
                logger.exception(f"V3: erreur sur '{track.title}'")
            if progress_callback:
                progress_callback(i + 1, total, track.title)
        return results

    def scrape_track_lyrics(self, track: Track) -> str:
        """Scrape uniquement les paroles d'un morceau — même API que GeniusScraper (v2)."""
        if not track.genius_url:
            logger.warning(f"GeniusScraperV3: pas d'URL Genius pour '{track.title}'")
            return ""

        # Attend le conteneur de paroles OU le placeholder d'un instrumental :
        # sans le second, chaque interlude payait les 12 s de timeout à
        # chaque run (« This song is an instrumental » n'a pas de conteneur).
        html = self._crawl_page(
            url=track.genius_url,
            wait_for=_PAGE_CHARGEE,
            wait_timeout=12_000,
            page_timeout=30_000,
            delay_before_return=1.0,
        )
        self.derniere_page_introuvable = page_introuvable(html)
        if not html:
            return ""
        if self.derniere_page_introuvable:
            logger.info(
                f"🚫 Page Genius introuvable (« Page not found ») pour '{track.title}' : "
                "paroles en base gardées"
            )
            time.sleep(DELAY_BETWEEN_REQUESTS)
            return ""

        lyrics = self._apply_lyrics_from_html(html, track)
        time.sleep(DELAY_BETWEEN_REQUESTS)
        return lyrics

    def scrape_lyrics_batch(
        self, tracks: list[Track], progress_callback=None, should_stop=None
    ) -> dict[str, Any]:
        """
        Scrape uniquement les paroles — même interface que GeniusScraper (v2).
        Optimisation v3 : les morceaux dont les paroles ont déjà été récupérées
        lors du scrape crédits (même crawl) ne sont pas re-crawlés.
        `should_stop` est testé ENTRE deux pages.
        """
        results = {
            "success": 0,
            "failed": 0,
            "errors": [],
            "lyrics_scraped": 0,
            "instrumental": 0,
            "non_transcrites": 0,
            # Morceaux dont la page est le « Page not found » de Genius.
            "introuvables": [],
        }
        total = len(tracks)
        for i, track in enumerate(tracks):
            if should_stop is not None and should_stop():
                logger.info(f"⏹️ V3: arrêt demandé, paroles de {total - i} morceau(x) non lues")
                break
            try:
                if not track.lyrics.page_genius_a_relire():
                    # Déjà récupérées pendant le scrape crédits, instrumental
                    # constaté, ou page lue récemment sans paroles — pas de re-crawl
                    results["success"] += 1
                    if track.lyrics.instrumental:
                        results["instrumental"] += 1
                    elif track.lyrics.non_transcrites():
                        results["non_transcrites"] += 1
                    else:
                        results["lyrics_scraped"] += 1
                    logger.debug(f"V3: paroles déjà traitées pour '{track.title}' — skip")
                else:
                    with source_usage.track_scope(track.id):
                        lyrics = self.scrape_track_lyrics(track)
                    if self.derniere_page_introuvable:
                        # Une réponse, pas un échec : rien n'est vidé.
                        results["introuvables"].append(track.id)
                    elif lyrics:
                        results["success"] += 1
                        results["lyrics_scraped"] += 1
                    elif track.lyrics.instrumental:
                        # Pas de paroles PAR NATURE : un constat, pas un échec.
                        results["success"] += 1
                        results["instrumental"] += 1
                    elif track.lyrics.non_transcrites():
                        # Pas de paroles POUR L'INSTANT : un constat daté.
                        results["success"] += 1
                        results["non_transcrites"] += 1
                    else:
                        track.lyrics.present = False
                        results["failed"] += 1
                        logger.warning(f"V3: aucune parole trouvée pour '{track.title}'")
            except Exception as e:
                # Boucle batch résiliente (cf. scrape_multiple_tracks).
                results["failed"] += 1
                results["errors"].append({"track": track.title, "error": str(e)})
                logger.exception(f"V3: erreur paroles sur '{track.title}'")
            if progress_callback:
                progress_callback(i + 1, total, track.title)
        logger.info(
            f"V3: paroles terminées — {results['lyrics_scraped']} récupérées, "
            f"{results['instrumental']} instrumentaux, "
            f"{results['non_transcrites']} pas encore transcrites, {results['failed']} échecs"
        )
        return results

    # -------------------------------------------------------------------------
    # Extraction des paroles (structurée, depuis le HTML du crawl crédits)
    # -------------------------------------------------------------------------

    def _apply_lyrics_from_html(self, html: str, track: Track) -> str:
        """Extrait paroles + anecdotes du HTML et les applique au track."""
        soup = BeautifulSoup(html, "html.parser")

        anecdotes = self._extract_anecdotes_bs4(soup)
        # Repli seulement : l'API (`apply_song_metadata`) donne la même bio AVEC
        # ses paragraphes ; la page les aplatit et n'écrase donc pas.
        if anecdotes and not track.anecdotes:
            track.anecdotes = anecdotes
            logger.info(f"📝 Anecdote extraite ({len(anecdotes)} caractères)")

        lyrics = self._extract_lyrics_bs4(soup)
        # « [Morceau instrumental : Lucio Bukowski] » : un en-tête n'est pas des
        # paroles, c'est le constat d'un instrumental (11 fiches le portaient
        # comme texte, 2026-09-26).
        factice = paroles_factices(lyrics, track.title)
        instrumental_ecrit = factice == INSTRUMENTAL
        # « Unreleased » / « Please check back once the song has been released » :
        # le placeholder d'un inédit est un CONSTAT (e34), qu'il ne reste pas comme
        # paroles. Tout autre placeholder (« TBD », « [? : Kanye West] », le seul
        # titre) tient la place de paroles que la page n'a pas (2026-11-06).
        if inedit_par_le_texte(lyrics):
            track.unreleased = True
            logger.info(f"🔒 Inédit constaté sur Genius pour '{track.title}'")
        non_transcrites = factice == NON_TRANSCRITES or self._non_transcrites_bs4(soup)
        titre_instrumental = bool(lyrics) and est_instrumental(track.title)
        if factice == NON_TRANSCRITES:
            lyrics = ""
        # Un TITRE instrumental l'est quoi que la page affiche : Genius y
        # recopie souvent les paroles de l'original (Booba « Boulbi
        # (Instrumental) », 3 320 caractères) — décision utilisateur 2026-10-09.
        if titre_instrumental:
            instrumental_ecrit = True
        # La PAGE se dit instrumentale (« This song is an instrumental »), un
        # humain l'a démentie : le constat ne se pose pas, les paroles d'ailleurs
        # (héritage) restent (Diam's « Confessions nocturnes - Live 2006 »,
        # 2026-11-12). Un TITRE instrumental ne se dément pas ainsi.
        page_dementie = not est_instrumental(track.title) and constat_instrumental_refuse(track)
        if instrumental_ecrit:
            lyrics = ""
        if lyrics:
            # Le nom de l'interprète sur les têtes de section sans attribution
            # (Genius ne le met qu'en cas de feat) : [Couplet 1] → [Couplet 1 : Isha].
            lyrics = attribuer_sections(
                lyrics,
                interprete_des_sections(
                    track.artist.name if track.artist else None,
                    track.primary_artist_name,
                    track.is_featuring,
                    track.secondary_role,
                ),
                track.featured_artists_list,
            )

            track.lyrics.text = lyrics
            track.lyrics.present = True
            track.lyrics.instrumental = False
            track.lyrics.scraped_at = datetime.now()
            # Le texte vient de CETTE page, quoi que disait la source d'avant : une
            # version née avec les paroles de l'original gardait « heritage:… » sur
            # son propre texte, que retirer l'héritage aurait effacé (66 fiches), et
            # « LyricFind » faisait taire le juge de son LRC (K4, 2026-12-25).
            track.lyrics.source = "genius"
            logger.info(f"✅ Paroles récupérées pour '{track.title}' ({len(lyrics.split())} mots)")
        elif page_dementie and (instrumental_ecrit or self._is_instrumental_bs4(soup)):
            track.lyrics.instrumental = False
            track.lyrics.scraped_at = datetime.now()
            logger.info(
                f"🎙️ Page Genius instrumentale démentie à la main, pas de constat : '{track.title}'"
            )
        elif instrumental_ecrit or self._is_instrumental_bs4(soup):
            # Pas de paroles PAR NATURE : le scrape a ABOUTI, il se date et se
            # source comme un succès — c'est ce constat qui évite de re-crawler
            # le morceau à chaque run et de le compter en échec.
            track.lyrics.text = None
            track.lyrics.present = False
            track.lyrics.instrumental = True
            track.lyrics.scraped_at = datetime.now()
            track.lyrics.source = "genius"
            logger.info(f"🎹 Instrumental constaté sur Genius pour '{track.title}'")
        elif non_transcrites and a_des_paroles(track.lyrics.text, track.title):
            # Des paroles d'une AUTRE source (YTM, Musixmatch, héritage) : la page
            # ne dit rien d'elles. Le constat, qui ne vidait pas le texte (le
            # save ne vide jamais), lui volait sa provenance — 11 fiches
            # « non transcrites » à paroles, dont une sœur divergente (2026-10-26).
            logger.info(
                f"📭 Page Genius non transcrite, paroles d'ailleurs gardées : '{track.title}'"
            )
        elif non_transcrites:
            # La page a répondu, sans paroles POUR L'INSTANT : un constat daté,
            # relu après `RELIRE_NON_TRANSCRITES` (Lyrics.page_genius_a_relire).
            # `instrumental` n'est pas touché : rien n'a été constaté à ce sujet.
            track.lyrics.text = None
            track.lyrics.present = False
            track.lyrics.scraped_at = datetime.now()
            track.lyrics.source = SOURCE_NON_TRANSCRITES
            logger.info(f"📭 Paroles pas encore transcrites sur Genius pour '{track.title}'")
        return lyrics

    @staticmethod
    def _extract_lyrics_bs4(soup) -> str:
        """
        Extraction structurée des paroles :
          - conteneurs div[data-lyrics-container="true"] uniquement
            (les blocs "You might also like" sont HORS conteneurs → ignorés)
          - header contributeurs retiré via data-exclude-from-selection
          - <br> convertis en sauts de ligne, liens Referent aplatis en texte
        """
        containers = soup.find_all("div", {"data-lyrics-container": "true"})
        if not containers:
            # Fallback si les attributs data-* ont été retirés (HTML nettoyé).
            # Sur un instrumental, le wrapper `Lyrics__Container` existe mais
            # n'abrite que le placeholder : on l'écarte, sinon « This song is
            # an instrumental » serait enregistré comme paroles.
            containers = [
                c
                for c in soup.select("div[class*='Lyrics__Container']")
                if not c.select_one(_LYRICS_PLACEHOLDER_SEL)
            ]
        if not containers:
            return ""

        parts = []
        for container in containers:
            # Retirer header contributeurs et blocs marqués hors-sélection
            for excluded in container.select("[data-exclude-from-selection='true']"):
                excluded.decompose()
            # Retirer toute pub injectée dans le conteneur
            for ad in container.find_all(
                "div",
                class_=re.compile(r"(InreadAd|SidebarAd|RightSidebar|LyricsHeader|Ad__Container)"),
            ):
                ad.decompose()
            # <br> → sauts de ligne (les liens/annotations restent du texte inline)
            for br in container.find_all("br"):
                br.replace_with("\n")
            text = container.get_text()
            if text.strip():
                parts.append(text.strip("\n"))

        lyrics = "\n\n".join(parts)

        # Nettoyage final
        lyrics = re.sub(r"^You might also like.*$", "", lyrics, flags=re.MULTILINE)
        lyrics = re.sub(r"\n?\d*Embed\s*$", "", lyrics)
        lyrics = re.sub(r"\n{3,}", "\n\n", lyrics)
        return reparer_c1(lyrics).strip()

    @staticmethod
    def _is_instrumental_bs4(soup) -> bool:
        """« This song is an instrumental » : Genius le dit DEUX fois sur la page
        (fixture `tests/fixtures/genius/instrumental_page.html`, 2026-09-20) —
        le placeholder affiché à la place des paroles, et `"instrumental":true`
        dans `window.__PRELOADED_STATE__`. L'un OU l'autre suffit : les classes
        hachées du placeholder changent, le JSON d'état est plus stable, et le
        texte est ce que l'utilisateur voit. Jamais vrai si un conteneur de
        paroles existe. L'API publique n'expose PAS ce champ.
        """
        if soup.find("div", {"data-lyrics-container": "true"}):
            return False
        for el in soup.select(_LYRICS_PLACEHOLDER_SEL):
            if _INSTRUMENTAL_TEXT in el.get_text(" ", strip=True).lower():
                return True
        for script in soup.find_all("script"):
            if "__PRELOADED_STATE__" in (script.string or "") and _INSTRUMENTAL_STATE.search(
                script.string
            ):
                return True
        return False

    @staticmethod
    def _non_transcrites_bs4(soup) -> bool:
        """« Lyrics for this song have yet to be transcribed » : le placeholder
        affiché (texte), ou une `lyricsPlaceholderReason` autre qu'instrumental
        dans `__PRELOADED_STATE__`. Jamais vrai si un conteneur de paroles
        existe (même règle que `_is_instrumental_bs4`)."""
        if soup.find("div", {"data-lyrics-container": "true"}):
            return False
        for el in soup.select(_LYRICS_PLACEHOLDER_SEL):
            if _NON_TRANSCRITES_TEXT in el.get_text(" ", strip=True).lower():
                return True
        for script in soup.find_all("script"):
            etat = script.string or ""
            if "__PRELOADED_STATE__" in etat:
                m = _PLACEHOLDER_REASON_STATE.search(etat)
                if m and m.group(1) != "instrumental":
                    return True
        return False

    def _extract_album_bs4(self, html: str) -> str | None:
        """
        Extrait le nom de l'album depuis la page Genius (lien /albums/).
        L'API /artists/{id}/songs ne fournit pas l'album — la page, si.
        """
        soup = BeautifulSoup(html, "html.parser")
        # 1. Zone header/tracklist (la plus fiable)
        for selector in (
            "div[class*='HeaderArtistAndTracklist'] a[href*='/albums/']",
            "div[class*='AlbumTracklist'] a[href*='/albums/']",
            "a[href*='/albums/']",
        ):
            link = soup.select_one(selector)
            if link:
                text = link.get_text(separator=" ", strip=True)
                # Nettoyer les suffixes type "Drôle d'oiseau (2025)"
                text = re.sub(r"\s*\(\d{4}\)\s*$", "", text).strip()
                # Même point d'entrée que l'API : le marqueur d'inédit d'un
                # DISQUE (« H1* ») ne va jamais en base (`inedits`, 2026-09-24).
                text = titre_sans_marqueur(text)
                if text and len(text) < 150:
                    return text
        return None

    def _extract_anecdotes_bs4(self, soup) -> str | None:
        """Extrait la section About/description (mêmes sélecteurs que v2)."""
        bio_selectors = [
            "div[class*='SongDescription__Content']",
            "div[class*='RichText__Container']",
        ]
        for selector in bio_selectors:
            bio = soup.select_one(selector)
            if not bio:
                continue
            for embed in bio.find_all("div", class_=lambda x: x and "embedly" in x):
                embed.decompose()
            text = bio.get_text(separator=" ", strip=True)
            if text and len(text) > 50:
                return reparer_c1(re.sub(r"\s+", " ", text)).strip()
        return None

    # -------------------------------------------------------------------------
    # Fallback BeautifulSoup (logique v2)
    # -------------------------------------------------------------------------

    # Labels Genius qui ne sont pas des crédits de personnes
    def _extract_fallback_bs4(self, html: str) -> list[Credit]:
        """
        Extraction BeautifulSoup sur le HTML brut.
        Supporte les deux générations du DOM Genius :
          - nouveau : div.Credit__Container > div.Credit__Label + div.Credit__Contributor
          - ancien  : div.SongInfo__Credit > div.SongInfo__Label + sibling
        """
        credits: list[Credit] = []
        # L'ID Genius de chaque artiste lié, par son adresse (e74) : deux
        # homonymes au même nom ne se confondent plus.
        ids = ids_par_adresse(html)
        try:
            soup = BeautifulSoup(html, "html.parser")

            # ── Nouveau DOM Genius (Credit__Container) ────────────────────────
            for container in soup.select("div[class*='Credit__Container']"):
                label_div = container.find("div", class_=re.compile(r"Credit__Label"))
                contributor_div = container.find("div", class_=re.compile(r"Credit__Contributor"))
                if not label_div or not contributor_div:
                    continue
                role_text = label_div.get_text(strip=True)
                if role_text.lower() in LIBELLES_HORS_CREDITS:
                    continue
                names = self._extract_names_intelligently(contributor_div)
                self._append_credits(
                    credits, role_text, names, self._ids_des_liens(contributor_div, ids)
                )

            # ── Ancien DOM Genius (SongInfo__Credit) ──────────────────────────
            if not credits:
                for credit_element in soup.select("div[class*='SongInfo__Credit']"):
                    label_div = credit_element.find("div", class_=re.compile(r"SongInfo__Label"))
                    if not label_div:
                        continue
                    role_text = label_div.get_text(strip=True)
                    if role_text.lower() in LIBELLES_HORS_CREDITS:
                        continue
                    container_div = label_div.find_next_sibling("div")
                    if not container_div:
                        continue
                    names = self._extract_names_intelligently(container_div)
                    self._append_credits(
                        credits, role_text, names, self._ids_des_liens(container_div, ids)
                    )
        except (AttributeError, KeyError, IndexError, TypeError, ValueError) as e:
            logger.error(f"GeniusScraperV3: erreur extraction BeautifulSoup: {e}")

        return self._deduplicate_credits(credits)

    @staticmethod
    def _ids_des_liens(container_div, ids: dict[str, int]) -> dict[str, int]:
        """`{nom affiché: ID Genius}` des liens d'un contributeur, par l'adresse
        du lien dans l'état préchargé de la page (`genius_page_etat`). Un nom
        lié à deux ID différents dans le même conteneur n'en reçoit aucun."""
        rendus: dict[str, int] = {}
        doubles: set[str] = set()
        for link in container_div.select("a"):
            nom = link.get_text(strip=True)
            gid = ids.get(cle_adresse(link.get("href")))
            if not nom or gid is None:
                continue
            if rendus.get(nom, gid) != gid:
                doubles.add(nom)
            rendus[nom] = gid
        return {n: g for n, g in rendus.items() if n not in doubles}

    def _append_credits(
        self,
        credits: list[Credit],
        role_text: str,
        names: list[str],
        ids: dict[str, int] | None = None,
    ) -> None:
        """Ajoute un Credit par nom pour un rôle donné.

        Les RELATIONS (« Come as You Are by Nirvana » sous « Is A Cover Of »,
        les traductions « … by Genius Traducciones al Español ») vivent dans les
        mêmes conteneurs que les crédits : filtrées ICI aussi. Le filtre ne
        vivait que dans la voie LLM — le re-scrape du 2026-09-26 en a
        réintroduit 1 575 (66 → 1 641 lignes)."""
        role_enum = self._map_genius_role_to_enum(role_text)
        for name in names:
            name = name.strip()
            if name and not valeur_vide(name) and not est_relation_deguisee(name):
                credits.append(
                    Credit(
                        name=name,
                        role=role_enum,
                        role_detail=role_text if role_enum == CreditRole.OTHER else None,
                        source="genius",
                        genius_artist_id=(ids or {}).get(name),
                    )
                )

    # -------------------------------------------------------------------------
    # Utilitaires (copiés depuis genius_scraper_v2.py — découplage volontaire)
    # -------------------------------------------------------------------------

    def _extract_names_intelligently(self, container_div) -> list[str]:
        names = []
        try:
            links = container_div.select("a")
            if not links:
                # Contributeur SANS lien = champ en TEXTE LIBRE (« Recorded At »),
                # pas une liste d'artistes : Genius y sépare les valeurs par
                # « ; » (« Cabo, Mexico; Pio Pico, Los Angeles, CA »), et la
                # virgule appartient au lieu. Découpé à la virgule, il donnait
                # « Burbank » et « CA. » en crédits (mesuré 2026-09-26 sur trois
                # pages réelles : seuls ces champs et la date sont sans lien).
                texte = container_div.get_text(" ", strip=True)
                return [
                    p.replace("&amp;", "&").strip() for p in texte.split(";") if len(p.strip()) > 1
                ]
            for link in links:
                name = link.get_text(strip=True)
                if name and name not in names:
                    names.append(name)

            for text_node in container_div.find_all(string=True, recursive=False):
                text = text_node.strip()
                if text and text not in names:
                    for separator in [" & ", ", ", " and ", " + ", " / "]:
                        if separator in text:
                            parts = text.split(separator)
                            for part in parts:
                                clean_part = part.strip()
                                if clean_part and clean_part not in names:
                                    names.append(clean_part)
                            break
                    else:
                        if text not in names:
                            names.append(text)

            return [n.replace("&amp;", "&").strip() for n in names if n and len(n) > 1]
        except (AttributeError, KeyError, IndexError, TypeError, ValueError) as e:
            logger.debug(f"Erreur extraction noms: {e}")
            return []

    def _map_genius_role_to_enum(self, genius_role: str) -> CreditRole:
        return map_role(genius_role)

    def _deduplicate_credits(self, credits: list[Credit]) -> list[Credit]:
        """Supprime les doublons de crédits. Deux métiers sans rôle à eux (« Video
        Gaffer », « Video Grip ») sont deux crédits « Other » : la clé porte leur
        libellé, comme celle de la table (N6, 2026-12-25 : ~11 250 crédits perdus,
        dont les ℗ et © d'un même label tant qu'ils étaient des « Other »)."""
        seen = set()
        unique_credits = []
        for credit in credits:
            key = (credit.name.lower().strip(), role_et_libelle(credit))
            if key not in seen:
                seen.add(key)
                unique_credits.append(credit)
            else:
                logger.debug(f"Doublon ignoré: {credit.name} - {credit.role.value}")
        return unique_credits
