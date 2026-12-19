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
        if _slug_confirme(runtime, artist, nom):
            return artist
        logger.warning(
            f"⚠️ {url} désigne {artist.name} (ID Genius {artist.genius_id}), qui n'a "
            f"aucun morceau en commun avec la base : homonyme de « {nom} » ?"
        )
    try:
        candidats = runtime.genius_api.search_artist_candidates(nom)
    except Exception:  # dernier ressort : frontière réseau déjà gardée en amont
        logger.exception("Recherche de candidats Genius échouée")
        candidats = []
    raise ArtisteAmbigu(nom, candidats)


def pages_qui_le_creditent(dm, nom: str) -> set[int]:
    """Les pages Genius de la base qui créditent `nom` (un crédit à ce nom, ou
    l'interprète principal), au nom normalisé près."""
    from sqlalchemy import text

    from src.utils.title_matching import normalize_name

    cle = normalize_name(nom)
    with dm.engine.connect() as conn:
        lignes = conn.execute(
            text(
                "SELECT t.genius_id, c.name FROM credits c JOIN tracks t ON t.id = c.track_id "
                "WHERE t.genius_id IS NOT NULL "
                "UNION SELECT genius_id, primary_artist_name FROM tracks "
                "WHERE genius_id IS NOT NULL AND primary_artist_name IS NOT NULL"
            )
        ).all()
    return {int(gid) for gid, nom_lu in lignes if nom_lu and normalize_name(nom_lu) == cle}


def _slug_confirme(runtime: Runtime, artist: Artist, nom: str) -> bool:
    """L'artiste du slug est-il celui que la base connaît sous `nom` ?

    Le slug peut désigner un homonyme : « halfBREED » menait à l'ID 6503, un
    autre artiste ; « Soleil Noir » aussi (2026-12-18, 2 slugs faux sur les 161
    artistes de la base ; la recherche Genius ne montrait aucun des deux
    homonymes). Quand la base crédite `nom` sur des pages, l'artiste doit en
    porter au moins une dans sa liste Genius. Sans page connue, l'artiste doit
    partager un morceau avec un artiste de la base (`_partage_un_morceau`), sinon
    l'humain choisit parmi les candidats."""
    connues = pages_qui_le_creditent(runtime.data_manager, nom)
    chansons = runtime.genius_api.chansons_brutes(artist.genius_id)
    if chansons is None:
        # Sans réponse, rien n'est prouvé dans un sens ni dans l'autre : le slug
        # garde le crédit qu'il avait avant la vérification.
        logger.warning(f"Liste Genius de l'artiste {artist.genius_id} illisible : slug non vérifié")
        return True
    if connues:
        return any(s.get("id") in connues for s in chansons)
    return _partage_un_morceau(chansons, ids_genius_des_artistes(runtime.data_manager))


def ids_genius_des_artistes(dm) -> set[int]:
    from sqlalchemy import text

    with dm.engine.connect() as conn:
        lignes = conn.execute(text("SELECT genius_id FROM artists WHERE genius_id IS NOT NULL"))
        return {int(gid) for (gid,) in lignes}


def _partage_un_morceau(chansons: list[dict], de_la_base: set[int]) -> bool:
    """PUR. Un de ces morceaux Genius crédite-t-il (principal ou invité) un
    artiste de la base ? Simulé le 2026-12-18 sur les 165 ID justes : 164
    confirmés, le faux halfBREED écarté ; deux homonymes tous deux liés à la base
    (« Soleil Noir ») ne se départagent pas ainsi."""
    return any(
        a.get("id") in de_la_base
        for s in chansons
        for a in (
            *(s.get("primary_artists") or [s.get("primary_artist") or {}]),
            *(s.get("featured_artists") or []),
        )
    )


class AjoutRefuse(Exception):
    """Un artiste sans page Genius qu'on ne peut pas ajouter tel que demandé."""


def ajouter_sans_genius(
    runtime: Runtime,
    nom: str,
    *,
    deezer_id: int,
    spotify_id: str | None = None,
    discogs_id: int | None = None,
    lire_artiste_deezer=None,
) -> Artist:
    """Ajoute un artiste qu'AUCUNE page Genius ne connaît (Redbong, 2026-11-08) :
    sa discographie viendra de Deezer (`discographie.run`).

    Comme `resoudre`, rien ne se choisit par une recherche : l'ID Deezer est
    DONNÉ (un profil Deezer peut mêler deux homonymes, Anton Serra), et son nom
    doit être exactement le nôtre. Refusé si Genius connaît un artiste de ce nom
    exact (il faut alors `--genius-id`), ou si l'artiste est déjà en base sous
    une autre identité Deezer. `lire_artiste_deezer(id) -> dict | None` est
    injectable (défaut : `DeezerAPI().get_artist`). L'ID Spotify n'est pas
    vérifié ici : le gate d'identité le prend pour l'URI de l'artiste."""
    from src.utils.title_matching import normalize_name

    deja = charger(runtime, nom)
    if deja is not None:
        if deja.deezer_id and int(deja.deezer_id) != int(deezer_id):
            raise AjoutRefuse(
                f"« {deja.name} » est déjà en base avec l'ID Deezer {deja.deezer_id}, "
                f"pas {deezer_id}"
            )
        logger.info(f"✅ « {deja.name} » déjà en base")
        return deja
    if lire_artiste_deezer is None:
        from src.api.deezer_api import DeezerAPI

        lire_artiste_deezer = DeezerAPI().get_artist
    fiche = lire_artiste_deezer(int(deezer_id))
    if not fiche or not fiche.get("name"):
        raise AjoutRefuse(f"ID Deezer {deezer_id} : aucun artiste (ou Deezer injoignable)")
    if normalize_name(fiche["name"]) != normalize_name(nom):
        raise AjoutRefuse(
            f"ID Deezer {deezer_id} = « {fiche['name']} », pas « {nom} » (nom exact exigé)"
        )
    try:
        candidats = runtime.genius_api.search_artist_candidates(nom)
    except Exception as e:  # dernier ressort : sans réponse de Genius, on ne conclut pas
        logger.exception("Recherche de candidats Genius échouée")
        raise AjoutRefuse(f"Genius injoignable, absence de page non prouvée : {e}") from e
    homonymes = [c for c in candidats if normalize_name(c.name) == normalize_name(nom)]
    if homonymes:
        raise AjoutRefuse(
            f"Genius connaît « {homonymes[0].name} » (--genius-id {homonymes[0].genius_id}) : "
            "ajouter l'artiste par sa page Genius"
        )
    artist = Artist(name=nom, genius_id=None)
    runtime.data_manager.save_artist(artist)
    runtime.data_manager.update_artist_deezer_id(artist.id, int(deezer_id))
    artist.deezer_id = int(deezer_id)
    if spotify_id:
        runtime.data_manager.update_artist_spotify_id(artist.id, spotify_id)
        artist.spotify_id = spotify_id
    if discogs_id:
        # Choisi à la main : l'oracle `discogs_identite` ne le remet pas en cause.
        runtime.data_manager.update_artist_discogs_id(artist.id, int(discogs_id), "manuelle")
        artist.discogs_id, artist.discogs_id_source = int(discogs_id), "manuelle"
    artist.tracks = []
    logger.info(
        f"✅ Artiste ajouté SANS page Genius : {artist.name} (Deezer {deezer_id}"
        + (f", Spotify {spotify_id}" if spotify_id else "")
        + (f", Discogs {discogs_id}" if discogs_id else "")
        + ")"
    )
    return artist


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
