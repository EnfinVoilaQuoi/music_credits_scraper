"""Charger ou ajouter un artiste — sans widget.

Extrait de `MainWindow._search_artist` (2026-09-14). Le cas AMBIGU (slug Genius
introuvable) n'est PAS tranché ici : `ArtisteAmbigu` remonte les candidats, la
GUI ouvre son dialog, la CLI les liste et attend `--genius-id`.
"""

from __future__ import annotations

import re
import unicodedata

from src.api.genius_api import QuotaGeniusAtteint
from src.models import Artist
from src.services.runtime import Runtime
from src.utils.logger import get_logger

logger = get_logger(__name__)


class ArtisteAmbigu(Exception):
    """Aucun artiste sûr pour ce nom ; `candidats` = ce que Genius propose."""

    def __init__(self, nom: str, candidats: list[Artist]):
        super().__init__(f"Artiste introuvable par slug : {nom!r}")
        self.nom = nom
        self.candidats = candidats


def build_genius_slug(name: str) -> str:
    """Construit le slug Genius depuis un nom d'artiste.

    Règles (celles de Genius) :
    - Accents retirés, tout en minuscules, « & » → « and »
    - Supprime '.' et "'"
    - Toute autre suite de caractères hors lettres et chiffres → '-'
    - Première lettre en majuscule

    Ex: 'Sofiane Pamart' → 'Sofiane-pamart'
        "L'Or du Commun" → 'Lor-du-commun'
        'NWA'            → 'Nwa'
        'Ärsenik (FRA)'  → 'Arsenik-fra'

    Mesuré le 2026-12-05 contre l'adresse que l'API donne aux 159 artistes de
    la base : 156 justes (140 sans accents ni ponctuation retirés) ; les 3 autres
    portent un suffixe d'homonyme (« Soleil-noir-fra ») qu'aucun nom ne donne.
    """
    slug = unicodedata.normalize("NFKD", name)
    slug = "".join(c for c in slug if not unicodedata.combining(c)).lower()
    slug = slug.replace("&", " and ")
    for ch in (".", "'", "’"):  # point, apostrophe droite, apostrophe typographique
        slug = slug.replace(ch, "")
    slug = re.sub(r"[^a-z0-9]+", "-", slug).strip("-")
    return slug[:1].upper() + slug[1:]


def fetch_artist_from_genius_url(url: str, fallback_name: str, genius_api=None) -> Artist | None:
    """L'artiste de la page Genius `url` (« https://genius.com/artists/Medine »),
    par l'API (`GeniusAPI.artiste_par_adresse`) ; None s'il n'est pas trouvé.

    Lisait la PAGE avec Playwright sans fenêtre jusqu'au 2026-12-05 : Cloudflare
    y répond 403 (ancien et nouveau navigateur, mesuré), et tout artiste neuf
    finissait au dialogue des candidats. L'API passe, et l'adresse égale désigne
    la même page.
    """
    if genius_api is None:
        from src.api.genius_api import GeniusAPI

        genius_api = GeniusAPI()
    slug = url.strip().rstrip("/").rsplit("/", 1)[-1]
    requete = fallback_name or slug.replace("-", " ")
    try:
        return genius_api.artiste_par_adresse(url, requete)
    except QuotaGeniusAtteint as e:
        logger.warning(f"Artiste depuis {url} : quota Genius atteint ({e})")
        return None


def charger(runtime: Runtime, nom: str) -> Artist | None:
    """L'artiste en base, avec sa discographie RÉUNIE (la sienne + celle de ses
    groupes + sa part dans ses collectifs). Câblé ici et non dans
    `get_artist_by_name` : le reset de données et les CLI de streams passent
    par la façade et ne doivent PAS voir les morceaux d'autrui."""
    artist = runtime.data_manager.get_artist_by_name(nom)
    if artist is None:
        return None
    artist.tracks = runtime.data_manager.discographie_reunie(artist)
    logger.info(f"✅ Artiste trouvé en base: {artist.name} avec {len(artist.tracks)} morceaux")
    for groupe, exclus in artist.hors_periode.items():
        logger.info(f"   {groupe} : {exclus} morceau(x) hors période d'appartenance, écartés")
    return artist


def resoudre(runtime: Runtime, nom: str, *, genius_id: int | None = None) -> Artist:
    """Trouve l'identité Genius d'un artiste ABSENT de la base, sans le sauver.

    `genius_id` donné → on le croit. Sinon slug → page Genius. Sinon
    `ArtisteAmbigu` avec les candidats de l'API : on ne choisit jamais pour
    l'utilisateur (un homonyme rend une discographie parfaitement formée…
    de quelqu'un d'autre)."""
    if genius_id is not None:
        return Artist(name=nom, genius_id=genius_id)
    slug = build_genius_slug(nom)
    url = f"https://genius.com/artists/{slug}"
    logger.info(f"🌐 Artiste non trouvé en base, tentative : {url}")
    artist = fetch_artist_from_genius_url(url, nom, runtime.genius_api)
    if artist and artist.genius_id:
        return artist
    try:
        candidats = runtime.genius_api.search_artist_candidates(nom)
    except Exception:  # dernier ressort : frontière réseau déjà gardée en amont
        logger.exception("Recherche de candidats Genius échouée")
        candidats = []
    raise ArtisteAmbigu(nom, candidats)


def charger_ou_ajouter(runtime: Runtime, nom: str, *, genius_id: int | None = None) -> Artist:
    """L'artiste chargé s'il existe, sinon résolu puis sauvé (discographie vide)."""
    artist = charger(runtime, nom)
    if artist is not None:
        return artist
    artist = resoudre(runtime, nom, genius_id=genius_id)
    # Le nom tapé rate parfois l'artiste que Genius NOMME autrement (« Nepal »,
    # « Diams », « Orelsan ») : sous son nom Genius, il est déjà en base. Le
    # « rajouter » le rendait avec une discographie VIDE — sa ligne était la
    # même (nom unique), mais la Discographie voyait « 0 morceau en base » et
    # réécrivait ses fiches depuis l'API (2026-10-15/16, crédits scrapés perdus).
    deja = charger(runtime, artist.name) if artist.name and artist.name != nom else None
    if deja is not None:
        logger.info(f"✅ « {nom} » = « {deja.name} » (nom Genius), déjà en base")
        return deja
    runtime.data_manager.save_artist(artist)
    artist.tracks = []
    logger.info(f"✅ Artiste ajouté : {artist.name} (ID Genius {artist.genius_id})")
    return artist
