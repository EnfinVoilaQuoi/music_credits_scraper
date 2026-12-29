"""La base contre la dernière page GARDÉE de chaque source (`utils/pages_gardees`)."""

from __future__ import annotations

import collections
import functools
import json
import sqlite3
from contextlib import closing
from datetime import datetime

from src.persistence.brut import DonneesAbsentes
from src.services.familles_audit.modele import ERREUR, Cas, _lib
from src.services.panneau.modele import DECISION, RUN
from src.utils.credit_sources import lire as lire_confirmations
from src.utils.credits_genius_api import est_credite
from src.utils.dates_parutions import date_de_piste_deezer, memes_jours
from src.utils.pages_gardees import (
    Page,
    PagesGardees,
    artiste_inconnu,
    credits_absents,
    credits_en_trop,
    page_d_un_autre,
)
from src.utils.title_matching import normalize_name
from src.utils.track_soeurs import relations_de_la_page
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
#: Un tempo s'arrondit à la pose.
ECART_BPM = 1.5
#: Une page web lue tant de jours après la réponse de l'API dit mieux qu'elle.
MARGE_PAGE_WEB_J = 7
#: La page web et l'API : un crédit qu'une autre source confirme ne dépend plus d'elles.
SOURCES_GENIUS = frozenset({"genius", "genius_api"})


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


def ecarts_avec_les_pages(c, pistes, desactivees: set[int] = frozenset()) -> list[Cas]:
    """Sept familles, une seule lecture du brut par fiche. Sans brut lisible (un
    worktree, une base de test) : rien."""
    try:
        pages = PagesGardees()
    except DonneesAbsentes:
        return []
    with closing(pages):
        return _ecarts(c, pistes, pages, desactivees)


def _ecarts(c, pistes, pages: PagesGardees, desactivees: set[int] = frozenset()) -> list[Cas]:
    voulues = {t["id"] for t in pistes}
    credits = collections.defaultdict(lambda: collections.defaultdict(set))
    de_genius = collections.defaultdict(list)
    for tid, nom, role, gid, source, autres in c.execute(
        "SELECT track_id, name, role, genius_artist_id, source, confirme_par FROM credits"
    ):
        if tid in voulues:
            credits[tid][role].add((gid, nom))
            if {source, *lire_confirmations(autres)} <= SOURCES_GENIUS:
                de_genius[tid].append((nom, role, gid))
    mesures = {
        (r["track_id"], r["source"], r["field"]): float(r["value"])
        for r in c.execute(
            "SELECT track_id, source, field, value FROM observations WHERE value > 0 AND "
            "field IN ('duration', 'spotify_streams') AND source IN ('deezer', 'spotify_web')"
        )
        if r["track_id"] in voulues
    }
    dates = _dates_observees(c, voulues)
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
                if source == "deezer":
                    cas += _date_deezer(t, page, dates)
        genius = t["genius_id"] and pages.genius(t["genius_id"])
        if genius:
            cas += _date_genius(t, genius, dates.get((t["id"], "genius")))
            # Aucun run ne relit une fiche désactivée : ses écarts resteraient pour toujours.
            affiches = functools.partial(pages.credits_affiches, t["genius_url"], genius.lu_le)
            relisible = t["id"] not in desactivees
            cas += _de_genius(
                t, genius, siens, refuses[int(t["genius_id"])], artistes, affiches, relisible
            )
            if relisible:
                cas += _retires_par_genius(t, genius, de_genius[t["id"]], affiches)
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


def _dates_observees(c, voulues: set[int]) -> dict[tuple[int, str], tuple[str, str]]:
    """{(fiche, source) : (date, vue le)}."""
    return {
        (r["track_id"], r["source"]): (str(r["value"]), _instant(r["seen_at"]))
        for r in c.execute(
            "SELECT track_id, source, value, seen_at FROM observations "
            "WHERE field = 'release_date' AND value IS NOT NULL"
        )
        if r["track_id"] in voulues
    }


def dates_a_corriger(c, pistes) -> list[tuple[sqlite3.Row, str, str, str]]:
    """`[(fiche, source, date en base, date juste)]` : les remises en ligne, et les dates
    Genius que la page dément (`scripts/corriger_dates_remise_en_ligne.py`)."""
    dates = _dates_observees(c, {t["id"] for t in pistes})
    trouvees = []
    with closing(PagesGardees()) as pages:
        for t in pistes:
            if (t["id"], "deezer") in dates and t["deezer_id"]:
                page = pages.deezer(t["deezer_id"])
                if page and any(
                    x.famille == "date_de_remise_en_ligne" for x in _date_deezer(t, page, dates)
                ):
                    date = dates[(t["id"], "deezer")][0][:10]
                    trouvees.append((t, "deezer", date, page.date_album))
            if (t["id"], "genius") in dates and t["genius_id"]:
                observee = dates[(t["id"], "genius")]
                page = pages.genius(t["genius_id"])
                ecarts = _date_genius(t, page, observee) if page else []
                if any(x.nature == ERREUR for x in ecarts):
                    trouvees.append((t, "genius", observee[0][:10], page.date))
    return trouvees


def parutions_a_corriger(c, artistes) -> list[tuple[int, int, str, str, str]]:
    """`[(parution, artiste, titre, date en base, date de son album Deezer)]` : la parution
    née de la date d'une piste remise en ligne. Une date Genius, ou celle que ses fiches
    portent le plus (*Eat At Whitey's*, 2000, que Deezer dit de 1998), fait foi. Un 1er
    janvier de Deezer antérieur à tous ses morceaux aussi se trompe : « Prototype / Ghetto
    Musick » au 2001-01-01, deux titres de 2003."""
    portees = collections.defaultdict(collections.Counter)
    for rid, jour in c.execute(
        "SELECT x.release_id, substr(t.release_date, 1, 10) FROM release_tracks x "
        "JOIN tracks t ON t.id = x.track_id WHERE t.release_date IS NOT NULL"
    ):
        portees[rid][jour] += 1
    trouvees = []
    with closing(PagesGardees()) as pages:
        for rid, aid, titre, date, album in c.execute(
            "SELECT id, artist_id, title, substr(release_date, 1, 10), deezer_album_id "
            "FROM releases r WHERE status = 'confirmed' AND deezer_album_id IS NOT NULL "
            "AND length(release_date) >= 10 AND NOT EXISTS (SELECT 1 FROM release_identifiers i "
            "WHERE i.release_id = r.id AND i.source = 'genius') ORDER BY id"
        ).fetchall():
            if aid not in artistes or portees[rid][date] * 2 > sum(portees[rid].values()):
                continue
            juste = date_de_piste_deezer(date, pages.date_album_deezer(album), titre)
            avant_ses_morceaux = juste.endswith("-01-01") and juste < min(portees[rid], default="")
            if juste != date and not avant_ses_morceaux:
                trouvees.append((rid, aid, titre, date, juste))
    return trouvees


def parutions_remises_en_ligne(c, pistes) -> list[Cas]:
    noms = {t["artist_id"]: t["artiste"] for t in pistes}
    try:
        trouvees = parutions_a_corriger(c, noms)
    except DonneesAbsentes:
        return []
    return [
        Cas(
            "date_de_remise_en_ligne",
            noms[aid],
            [],
            f"r{rid} « {titre} » : parution {date}, mais l'album Deezer est du {juste}",
        )
        for rid, aid, titre, date, juste in trouvees
    ]


def _jours_apres(lecture, page_lue_le: str) -> float:
    try:
        a, b = (datetime.fromisoformat(_instant(x)) for x in (lecture, page_lue_le))
    except ValueError:
        return 0.0
    return (a.replace(tzinfo=None) - b.replace(tzinfo=None)).total_seconds() / 86_400


def _instant(quand) -> str:
    return str(quand or "").replace(" ", "T")


def _date_genius(t, page, observee: tuple[str, str] | None) -> list[Cas]:
    """La date Genius de la base, à la précision des deux. Écrite APRÈS la page gardée,
    elle vient peut-être d'une lecture plus fraîche : à relire, pas une erreur."""
    if not observee or not page.date:
        return []
    date = observee[0][:10]
    if date.startswith(page.date) or page.date.startswith(date):
        return []
    texte = f"{_lib(t)} : Genius, sortie {date}, {page.date} sur la page"
    nature = RUN if observee[1] > page.lu_le else ERREUR
    return [Cas("mesure_dementie", t["artiste"], [t["id"]], texte, nature)]


def _date_deezer(t, page, dates: dict) -> list[Cas]:
    """La date Deezer que la FICHE porte. Une autre source fait foi avant elle : son
    écart ne se verrait nulle part."""
    observee = dates.get((t["id"], "deezer"))
    autres = {(t["id"], "genius"), (t["id"], "manual")} & dates.keys()
    if not observee or autres or observee[0][:10] != str(t["release_date"])[:10]:
        return []
    date = observee[0][:10]
    juste = date_de_piste_deezer(date, page.date_album, page.album)
    if juste != date:
        texte = f"{_lib(t)} : sortie {date}, mais « {page.album} » est du {juste}"
        return [Cas("date_de_remise_en_ligne", t["artiste"], [t["id"]], texte)]
    lues = [d for d in (page.date, page.date_album) if d]
    # Deezer déplace une date de quelques jours sans que ce soit une autre sortie.
    if observee[1] > page.lu_le or not lues or any(memes_jours(date, d) for d in lues):
        return []
    texte = f"{_lib(t)} : Deezer, sortie {date}, {page.date} sur la page"
    return [Cas("mesure_dementie", t["artiste"], [t["id"]], texte, RUN)]


def mesures_reccobeats(c, pistes) -> list[Cas]:
    """BPM et tonalité de ReccoBeats contre sa page gardée, par l'ID Spotify ou l'ISRC."""
    try:
        pages = PagesGardees()
    except DonneesAbsentes:
        return []
    with closing(pages):
        par_id, par_isrc = pages.reccobeats()
    en_base = collections.defaultdict(dict)
    for tid, champ, valeur in c.execute(
        "SELECT track_id, field, value FROM observations WHERE source = 'reccobeats' "
        "AND field IN ('bpm', 'key') AND value IS NOT NULL"
    ):
        en_base[tid][champ] = float(valeur)
    cas = []
    for t in pistes:
        siennes = en_base.get(t["id"])
        lues = [x for x in (par_id.get(t["spotify_id"]), par_isrc.get(t["isrc"])) if x]
        if not siennes or not lues:
            continue
        bpm, ton = siennes.get("bpm"), siennes.get("key")
        if bpm is not None and all(abs(bpm - x[0]) > ECART_BPM for x in lues):
            dit = f"BPM {bpm:.0f}, {lues[0][0]:.0f} sur la page"
        elif ton is not None and all(x[1] is not None and x[1] != ton for x in lues):
            dit = f"tonalité {ton:.0f}, {lues[0][1]} sur la page"
        else:
            continue
        texte = f"{_lib(t)} : ReccoBeats, {dit}"
        cas.append(Cas("mesure_dementie", t["artiste"], [t["id"]], texte))
    return cas


def _de_genius(
    t, page, siens, refuses: set[str], artistes: dict, affiches, relisible: bool
) -> list[Cas]:
    cas = []
    # La page web, lue BIEN après la réponse de l'API, fait foi : Genius a retiré un crédit
    # depuis (« SLIDE », Wheezy). Un même run lit l'API puis la page web, à quelques heures.
    depassee = _jours_apres(t["last_scraped"], page.lu_le) > MARGE_PAGE_WEB_J
    absents = credits_absents(page, siens, refuses) if relisible and not depassee else []
    # L'artiste de la fiche n'est pas son propre invité.
    absents = [(r, n) for r, n in absents if normalize_name(n) != normalize_name(t["artiste"])]
    # Relue depuis la réponse de l'API, la page web tranche (88-Keys, « BEAUTY AND THE BEAST »).
    web = affiches() if absents else None
    if web:
        absents = [(r, n) for r, n in absents if est_credite(web, n, r, None)]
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


def _retires_par_genius(t, page, de_genius, affiches) -> list[Cas]:
    """Ce que la fiche garde d'une page que Genius a changée depuis sa lecture : la page
    web relue tranche (`credits --force-credits --fiches`). Les liens entre morceaux ne
    viennent que de l'API, la même relecture les reprend."""
    cas = []
    # Sans date, la page web fut lue avant qu'on la note, ou jamais (l'API seule).
    changee = (
        not t["last_scraped"] or _jours_apres(page.lu_le, t["last_scraped"]) > MARGE_PAGE_WEB_J
    )
    partis = credits_en_trop(page, de_genius) if changee else []
    # La page a pu être relue par une ligne sœur (« Fugitif », Shurik'n et IAM).
    web = affiches() if partis else None
    if web:
        partis = [(r, n) for r, n in partis if not est_credite(web, n, r, None)]
    if partis:
        dits = ", ".join(f"{nom} ({role})" for role, nom in partis[:5])
        texte = f"{_lib(t)} : que Genius ne crédite plus, {dits}"
        cas.append(Cas("credit_retire_de_la_page", t["artiste"], [t["id"]], texte, RUN))
    actuelles = json.loads(t["relationships"] or "[]")
    lues = None if page.relations is None else list(page.relations)
    neuves = relations_de_la_page(actuelles, lues)
    if neuves is not None:
        dits = [f"+ {r['title']} ({r['type']})" for r in neuves if r not in actuelles]
        dits += [f"- {r['title']} ({r['type']})" for r in actuelles if r not in neuves]
        texte = f"{_lib(t)} : liens changés sur Genius, {', '.join(dits[:5])}"
        cas.append(Cas("lien_de_la_page", t["artiste"], [t["id"]], texte, RUN))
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
