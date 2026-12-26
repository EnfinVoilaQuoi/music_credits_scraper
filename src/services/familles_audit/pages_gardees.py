"""La base contre la dernière page GARDÉE de chaque source (`utils/pages_gardees`)."""

from __future__ import annotations

import collections
import json
from contextlib import closing

from src.persistence.brut import DonneesAbsentes
from src.services.familles_audit.modele import Cas, _lib
from src.services.panneau.modele import DECISION, RUN
from src.utils.pages_gardees import (
    Page,
    PagesGardees,
    artiste_inconnu,
    credits_absents,
    page_d_un_autre,
)
from src.utils.title_matching import normalize_name
from src.utils.version_descriptors import meme_disque

#: Une source arrondit sa durée d'une lecture à l'autre ; Deezer en a corrigé cinq de 2
#: à 3 s sans que la base suive (2026-12-26).
ECART_DUREE_PAGE_S = 3
#: La page « embed » n'est lue qu'une fois : Spotify a pu changer de fichier depuis.
ECART_DUREE_EMBED_S = 10
#: Un compteur ne baisse pas : celui de la base, lu en même temps que la page ou après
#: elle, ne peut pas être loin DESSOUS. Dessus, le morceau a grandi (« Bébé Lion » de
#: Kaaris, 2 684 le jour de sa sortie).
TOLERANCE_COMPTEUR = 0.8


def _noms_de_l_artiste(c) -> dict[str, set[str]]:
    """{artiste : ses formations et leurs membres} : le disque du groupe est le sien."""
    noms = collections.defaultdict(set)
    for a, b in c.execute(
        "SELECT a.name, r.related_name FROM artist_relations r JOIN artists a "
        "ON a.id = r.artist_id WHERE r.related_name IS NOT NULL"
    ):
        noms[a].add(b)
        noms[b].add(a)
    return noms


def ecarts_avec_les_pages(c, pistes) -> list[Cas]:
    """Cinq familles, une seule lecture du brut par fiche. Sans brut lisible (un
    worktree, une base de test) : rien."""
    try:
        pages = PagesGardees()
    except DonneesAbsentes:
        return []
    with closing(pages):
        return _ecarts(c, pistes, pages)


def _ecarts(c, pistes, pages: PagesGardees) -> list[Cas]:
    voulues = {t["id"] for t in pistes}
    credits = collections.defaultdict(lambda: collections.defaultdict(set))
    for tid, nom, role, gid in c.execute(
        "SELECT track_id, name, role, genius_artist_id FROM credits"
    ):
        if tid in voulues:
            credits[tid][role].add((gid, nom))
    mesures = {
        (r["track_id"], r["source"], r["field"]): float(r["value"])
        for r in c.execute(
            "SELECT track_id, source, field, value FROM observations WHERE value > 0 AND "
            "field IN ('duration', 'spotify_streams') AND source IN ('deezer', 'spotify_web')"
        )
        if r["track_id"] in voulues
    }
    refuses = collections.defaultdict(set)
    for gid, valeur in c.execute(
        "SELECT genius_id, valeur FROM refus WHERE nature = 'credit' AND genius_id IS NOT NULL"
    ):
        refuses[int(gid)].add(normalize_name(json.loads(valeur)[0]))
    artistes = {r["name"]: r["genius_id"] for r in c.execute("SELECT name, genius_id FROM artists")}
    formations = _noms_de_l_artiste(c)
    cas = []
    for t in pistes:
        siens = credits[t["id"]]
        principal = t["primary_artist_name"] or ""
        noms = {t["artiste"], principal, *formations[t["artiste"]], *formations.get(principal, ())}
        noms |= {nom for personnes in siens.values() for _, nom in personnes}
        for nom_source, source, page in (
            ("Deezer", "deezer", t["deezer_id"] and pages.deezer(t["deezer_id"])),
            ("Spotify", "spotify_web", t["spotify_id"] and pages.spotify(t["spotify_id"])),
        ):
            if page:
                cas += _de_la_plateforme(t, nom_source, source, page, noms, mesures)
        genius = t["genius_id"] and pages.genius(t["genius_id"])
        if genius:
            cas += _de_genius(t, genius, siens, refuses[int(t["genius_id"])], artistes)
    return cas


def _de_la_plateforme(t, nom_source: str, source: str, page, noms, mesures) -> list[Cas]:
    if page_d_un_autre(t["title"], noms, page):
        qui = ", ".join(page.artistes[:3])
        texte = f"{_lib(t)} : sa page {nom_source} est « {page.titre} » ({qui})"
        return [Cas("page_d_un_autre", t["artiste"], [t["id"]], texte)]
    if artiste_inconnu(noms, page):
        qui = ", ".join(page.artistes[:3])
        texte = f"{_lib(t)} : sa page {nom_source} est de {qui}, que la fiche ne nomme pas"
        return [Cas("artiste_de_la_page", t["artiste"], [t["id"]], texte, DECISION)]
    ecarts = []
    duree = mesures.get((t["id"], source, "duration"))
    ecart_admis = ECART_DUREE_EMBED_S if page.embed else ECART_DUREE_PAGE_S
    if duree and page.duree_s and abs(duree - page.duree_s) > ecart_admis:
        ecarts.append(f"durée {duree:.0f} s, {page.duree_s:.0f} s sur la page")
    lu = mesures.get((t["id"], source, "spotify_streams"))
    if lu and page.compteur and lu < TOLERANCE_COMPTEUR * page.compteur:
        ecarts.append(f"{lu:,.0f} streams, {page.compteur:,} sur la page")
    if page.isrc and t["isrc"] and page.isrc.upper() != t["isrc"].upper():
        ecarts.append(f"ISRC {t['isrc']}, {page.isrc} sur la page")
    return [
        Cas("mesure_dementie", t["artiste"], [t["id"]], f"{_lib(t)} : {nom_source}, {e}")
        for e in ecarts
    ]


def _de_genius(t, page, siens, refuses: set[str], artistes: dict) -> list[Cas]:
    cas = []
    # La page web, lue APRÈS la réponse de l'API, fait foi : Genius a retiré un crédit
    # depuis (« SLIDE », Wheezy). Un témoin plus vieux que la fiche ne prouve rien.
    depassee = str(t["last_scraped"] or "").replace(" ", "T") > page.lu_le.replace(" ", "T")
    absents = [] if depassee else credits_absents(page, siens, refuses)
    # L'artiste de la fiche n'est pas son propre invité.
    absents = [(r, n) for r, n in absents if normalize_name(n) != normalize_name(t["artiste"])]
    if absents:
        dits = ", ".join(f"{nom} ({role})" for role, nom in absents[:5])
        texte = f"{_lib(t)} : absents de la base, {dits}"
        cas.append(Cas("credit_de_la_page", t["artiste"], [t["id"]], texte, RUN))
    a_lui = artistes.get(t["artiste"]) and page.principal_id == int(artistes[t["artiste"]])
    base = t["primary_artist_name"]
    if a_lui and base and normalize_name(base) != normalize_name(page.principal):
        texte = f"{_lib(t)} : principal « {base} », « {page.principal} » sur Genius"
        cas.append(Cas("principal_de_la_page", t["artiste"], [t["id"]], texte))
    return cas


def profils_d_un_autre(c, pistes) -> list[Cas]:
    """Le profil Spotify de l'artiste porte un autre nom : ni le sien, ni un alias, ni une
    formation. « Jean XVI » menait à Jean-Michel Jarre : la recherche par nom rend le plus
    connu quand l'artiste n'a pas de profil. Une seule lecture par artiste."""
    voulus = {t["artist_id"]: t["artiste"] for t in pistes}
    try:
        pages = PagesGardees()
    except DonneesAbsentes:
        return []
    formations = _noms_de_l_artiste(c)
    cas = []
    with closing(pages):
        for aid, profil in c.execute(
            "SELECT id, spotify_id FROM artists WHERE spotify_id IS NOT NULL "
            "UNION SELECT artist_id, spotify_id FROM artist_spotify_ids ORDER BY 1, 2"
        ):
            nom = pages.profil_spotify(profil) if aid in voulus else None
            page = nom and Page(titre="", artistes=(nom,))
            if page and artiste_inconnu({voulus[aid], *formations[voulus[aid]]}, page):
                texte = f"profil Spotify {profil} : « {nom} »"
                cas.append(Cas("profil_d_un_autre", voulus[aid], [], texte))
    return cas


def albums_d_un_autre(c, pistes) -> list[Cas]:
    """La parution dont l'album Deezer est devenu un autre disque. Deezer réattribue ses
    numéros : « Perfectionist » de Natalia Kills menait le 2026-12-24 à « Shopping Music
    2027 », et sa prochaine lecture y aurait rangé 80 pistes. Un autre titre ne suffit
    pas : le single « Pourquoi 26 » d'A2H est devenu son album, la fiche y est."""
    noms = {t["artist_id"]: t["artiste"] for t in pistes}
    deezer = {t["id"]: str(t["deezer_id"]) for t in pistes if t["deezer_id"]}
    rangees = collections.defaultdict(set)
    for r in c.execute("SELECT release_id, track_id FROM release_tracks"):
        rangees[r["release_id"]].add(deezer.get(r["track_id"]))
    try:
        pages = PagesGardees()
    except DonneesAbsentes:
        return []
    cas = []
    with closing(pages):
        for r in c.execute(
            "SELECT id, artist_id, title, deezer_album_id FROM releases "
            "WHERE deezer_album_id IS NOT NULL AND status = 'confirmed'"
        ):
            if r["artist_id"] not in noms:
                continue
            titre, ids = pages.album_deezer(r["deezer_album_id"]) or (None, frozenset())
            if titre and not meme_disque(r["title"], titre) and not ids & rangees[r["id"]]:
                texte = f"r{r['id']} « {r['title']} » : son album Deezer est « {titre} »"
                cas.append(Cas("page_d_un_autre", noms[r["artist_id"]], [], texte))
    return cas
