"""Disques et parutions : homonymes, crédités en bloc, live, singles fondus, projets, dates."""

from __future__ import annotations

import collections
import json
import re
from pathlib import Path
from types import SimpleNamespace

from src.services.familles_audit.modele import ERREUR, Cas, _lib
from src.services.panneau.modele import DECISION, INFORMATION, RUN
from src.utils.forme_parution import single_fondu
from src.utils.title_matching import contains_as_words, normalize_name, normalize_title
from src.utils.version_descriptors import meme_socle, porte_une_version, studio_sur_disque_live
from src.utils.video_nommee import session_live

#: Nombre de fiches à partir duquel un disque sans aucun lien fait soupçonner
#: un homonyme (2026-11-04 : 2 disques sur toute la base, ceux du flûtiste Anton
#: Serra ; à 2 fiches, un single de Kid Cudi).
FICHES_MIN_DISQUE_HOMONYME = 3


def _disque_de_sessions(album: str, fiches) -> bool:
    """Chaque fiche se dit session du disque (« Racailles (Deezer Session) » sur
    *Deezer Session*) : une exclusivité d'une plateforme n'a par nature pas d'ID
    sur une autre (Kery James, 2026-11-06). Le juge est `video_nommee.session_live` ; le
    nom du disque DANS le titre écarte un disque d'homonyme qui ne serait que live."""
    nom = normalize_title(album)
    return all(
        session_live(SimpleNamespace(title=f["title"]))
        and contains_as_words(nom, normalize_title(f["title"]))
        for f in fiches
    )


def parutions_deezer_des_fiches(c) -> dict[int, list[tuple[str | None, int]]]:
    """`{fiche: [(artiste crédité de la parution, album Deezer)]}` (lecture seule)."""
    sortie: dict[int, list[tuple[str | None, int]]] = collections.defaultdict(list)
    for tid, credite, did in c.execute(
        "SELECT rt.track_id, r.credited_artist_name, r.deezer_album_id FROM release_tracks rt "
        "JOIN releases r ON r.id = rt.release_id WHERE r.deezer_album_id IS NOT NULL"
    ):
        sortie[tid].append((credite, int(did)))
    return sortie


def disques_acceptes_de(c) -> set[tuple[str, int]]:
    """`{(artiste, album Deezer)}` acceptés à la main (`memoriser_disque_accepte`)."""
    return {
        (a, int(v))
        for a, v in c.execute(
            "SELECT artiste, valeur FROM acceptations WHERE nature = 'disque_deezer'"
        )
    }


def _disque_de_versions(fiches, titres_des_pages) -> bool:
    """Au moins la moitié des fiches du disque sont des VERSIONS (instrumental,
    live, « Street Version ») de morceaux dont l'artiste a la page Genius : son
    disque, pas celui d'un homonyme (Kool Shen *L'avenir est à nous*, le maxi
    single de Bad Meets Evil — constat utilisateur 2026-11-24)."""

    versions = sum(
        1
        for f in fiches
        if porte_une_version(f["title"])
        and any(meme_socle(f["title"], p) for p in titres_des_pages)
    )
    return versions * 2 >= len(fiches)


def _lire_deezer_au_brut(chemin: str, brut_lu: Path | None = None) -> dict:
    """La dernière fiche Deezer gardée au brut (`album/<id>`, `track/<id>`), sinon {}."""
    from src.persistence import brut

    lues = brut.corps_gardes("deezer", f"https://api.deezer.com/{chemin}", brut_lu)
    try:
        lu = json.loads(lues[-1]) if lues else {}
    except ValueError:
        return {}
    return lu if isinstance(lu, dict) else {}


def disques_en_bloc(c, pistes, lire=_lire_deezer_au_brut) -> list[Cas]:
    """Le disque SOLO d'un membre du groupe, que Deezer crédite en bloc au groupe
    (`politiques_revue.credit_en_bloc`), où au moins `FICHES_MIN_DISQUE_HOMONYME`
    fiches sans page Genius sont nées de ce seul crédit : UN cas par disque.
    *BILLY* d'Ill Bill avait donné 19 fiches à La Coka Nostra sans que rien ne le
    montre (2026-12-22). Sans le lien de membre, la même forme est celle d'un
    vrai disque commun (*Balafrés*) : rien. Lecture du brut seulement ; un disque
    reconnu à la main (`memoriser_disque_accepte`) n'est pas montré."""
    from src.services.panneau.regles.deezer_credits import credit_en_bloc

    membres = {
        (aid, normalize_name(nom))
        for aid, nom in c.execute(
            "SELECT artist_id, related_name FROM artist_relations "
            "WHERE kind = 'has_member' AND status = 'confirmed'"
        )
    }
    groupes = {aid for aid, _ in membres}
    ids = {
        aid: {int(did)}
        for aid, did in c.execute("SELECT id, deezer_id FROM artists WHERE deezer_id IS NOT NULL")
    }
    par_id = {t["id"]: t for t in pistes if t["artist_id"] in groupes and not t["genius_id"]}
    disques: dict = collections.defaultdict(dict)
    for tid, liens in parutions_deezer_des_fiches(c).items():
        if t := par_id.get(tid):
            for credite, did in liens:
                if (t["artist_id"], normalize_name(credite or "")) in membres:
                    disques[t["artist_id"], did][tid] = t
    acceptes, cas = disques_acceptes_de(c), []
    for (aid, did), fiches in sorted(disques.items()):
        artiste = next(iter(fiches.values()))["artiste"]
        if len(fiches) < FICHES_MIN_DISQUE_HOMONYME or (artiste, did) in acceptes:
            continue
        lu = lire(f"album/{did}")
        solo = lu.get("artist") or {}
        album = {**lu, "artist_id": solo.get("id")}
        en_bloc = [
            tid
            for tid, t in fiches.items()
            if credit_en_bloc(
                album,
                {x.get("id") for x in lire(f"track/{t['deezer_id']}").get("contributors") or ()},
                ids.get(aid, set()),
            )
        ]
        if len(en_bloc) >= FICHES_MIN_DISQUE_HOMONYME:
            cas.append(
                Cas(
                    "disque_en_bloc",
                    artiste,
                    en_bloc,
                    f"« {lu.get('title')} », disque solo de {solo.get('name')} (album Deezer "
                    f"{did}) : {len(en_bloc)} fiches, chaque piste créditée au groupe",
                    DECISION,
                )
            )
    return cas


def dates_d_album(c, pistes, brut_lu: Path | None = None) -> list[Cas]:
    """Une parution datée d'une de ses PISTES (décision utilisateur 2026-12-22) :
    1 197 le jour où la règle est née, *INSANO (NITRO MEGA)* de Kid Cudi en 2012
    pour un disque de 2024. Lecture du brut seulement. Se répare par
    `scripts/corriger_dates_parutions.py`."""
    from src.services.dates_d_album import dates_dementies

    noms = {t["artist_id"]: t["artiste"] for t in pistes}
    return [
        Cas(
            "date_d_album",
            noms[d.artist_id],
            [],
            f"« {d.titre} » (parution {d.release_id}) : {d.date}, plus ancienne que le disque ; "
            f"album du {d.juste} (Genius {d.genius or '—'}, Deezer {d.deezer or '—'})",
        )
        for d in dates_dementies(c, brut_lu, set(noms))
    ]


def projets_divergents(c, pistes) -> list[Cas]:
    """Le `soeurs_divergentes` des disques (décision utilisateur 2026-12-22) :
    les éditions d'un même disque réunies chez l'artiste dont c'est le disque,
    séparées chez un autre. La règle (`projets_en_base.reunies_par_identifiant`)
    les réunit au regroupement suivant : un cas qui reste dit un regroupement
    en retard, ou un hôte aux projets faux — signalé, jamais recopié d'ici.
    *FUTURE* 2013 / 2017 : l'album Apple de l'un rangé sur l'autre."""
    from src.utils.projets_en_base import SQL_DISQUES_PARTAGES, disques_divergents

    vus = {t["artist_id"] for t in pistes}
    noms = dict(c.execute("SELECT id, name FROM artists").fetchall())
    return [
        Cas(
            "projets_divergents",
            noms.get(artiste),
            [],
            " / ".join(f"« {titre} » (parution {e})" for e, titre in editions.items())
            + f" — un seul projet chez {noms.get(hote)}",
            DECISION,
        )
        for artiste, hote, editions in disques_divergents(
            tuple(r) for r in c.execute(SQL_DISQUES_PARTAGES.format(filtre="1 = 1"))
        )
        if artiste in vus
    ]


def projets_sans_lien(engine, c, pistes) -> list[Cas]:
    """Un projet réunit deux éditions sans AUCUN morceau commun, ni code-barres, que rien
    ne rapproche : ni leur titre, ni (sur le disque d'un autre) leurs interprètes. Une paire
    réunie à la main n'est pas jugée (décision utilisateur 2026-12-26)."""
    from src.utils.codes_barres import cle_upc
    from src.utils.projets_disques import Edition, interpretes_etrangers
    from src.utils.projets_en_base import reunies_a_la_main
    from src.utils.version_descriptors import meme_disque, meme_disque_a_la_graphie_pres

    noms = {t["artist_id"]: t["artiste"] for t in pistes}
    fiches, interpretes = collections.defaultdict(set), collections.defaultdict(set)
    for r in c.execute(
        "SELECT x.release_id, x.track_id, t.primary_artist_name FROM release_tracks x "
        "JOIN tracks t ON t.id = x.track_id"
    ):
        fiches[r[0]].add(r[1])
        if r[2]:
            interpretes[r[0]].add(r[2])
    projets = collections.defaultdict(list)
    for r in c.execute(
        "SELECT id, artist_id, projet_id, title, scope, upc FROM releases "
        "WHERE status = 'confirmed' AND projet_id IS NOT NULL ORDER BY id"
    ):
        if r["artist_id"] in noms and fiches[r["id"]]:
            projets[r["projet_id"]].append(r)
    cas = []
    for editions in projets.values():
        reference = max(editions, key=lambda r: len(fiches[r["id"]]))
        for r in editions:
            if fiches[r["id"]] & fiches[reference["id"]]:
                continue
            if r["upc"] and reference["upc"] and cle_upc(r["upc"]) == cle_upc(reference["upc"]):
                continue
            a, b = (
                Edition(x["id"], x["title"] or "", interpretes=frozenset(interpretes[x["id"]]))
                for x in (reference, r)
            )
            titre = meme_disque(a.titre, b.titre) or meme_disque_a_la_graphie_pres(a.titre, b.titre)
            if titre and (r["scope"] == "own" or not interpretes_etrangers(a, b)):
                continue
            with engine.connect() as conn:
                if frozenset((a.id, b.id)) in reunies_a_la_main(conn, r["artist_id"]):
                    continue
            texte = f"« {a.titre} » (r{a.id}) et « {b.titre} » (r{b.id}) réunis sans morceau commun"
            cas.append(Cas("projet_sans_lien", noms[r["artist_id"]], [], texte))
    return cas


def disques_homonymes(
    pistes, credite_un_profil_connu=None, parutions=None, acceptes=frozenset(), embed_lu=None
) -> list[Cas]:
    """Un disque dont aucune fiche n'a de page Genius ni d'ID Spotify qui prouve
    l'artiste : posé par le seul Deezer, dont un profil peut mêler deux
    homonymes. Les données d'un autre artiste, que rien d'autre ne signalait (le
    flûtiste Anton Serra n'est apparu que par des désaccords de BPM, 22 fiches).

    Un ID Spotify ne prouve l'artiste que si son embed crédite un profil connu
    de l'artiste (`credite_un_profil_connu`, `juge_des_ids_spotify` ; règle du
    2026-11-09 : un profil Spotify mêle aussi des homonymes). Sans ce juge
    (appel pur), un ID suffit, comme avant.

    `parutions` (`parutions_deezer_des_fiches`) : un disque dont la parution
    Deezer est créditée à un AUTRE artiste est le disque de cet autre, où
    l'artiste n'est qu'invité (Aketo chez L'Homme de L'Ombre, Furax chez Reda La
    pire des races, 2026-11-14 : la règle R1 ne les crée que si Deezer crédite
    l'artiste par SON identifiant) : ce n'est pas un homonyme sur son profil,
    il n'est pas montré, même pour information (décision utilisateur
    2026-11-14 : pas de fourre-tout de cas justes). `acceptes` : les disques
    reconnus à la main (`memoriser_disque_accepte`, Médine *Enfants du Destin
    (Acoustic)*) ne sont plus montrés.

    Règles du 2026-12-07 (simulées sur les 11 cas de l'audit du 2026-12-06) :
    un disque dont TOUTES les fiches ont pour principal un AUTRE artiste nommé
    est une compilation de l'artiste (*Echelon* de Vald, *Got Purp? Vol. 2* de
    Big Boi, BO d'Akhenaton : 5 cas) — un homonyme se confond par le NOM, il ne
    signe pas les pistes d'autres artistes ; il n'est pas montré. Un disque dont
    les ID Spotify n'ont aucun embed lu (`embed_lu`, `juge_des_ids_spotify`) n'est
    pas jugé : la lecture des embeds le dira, cas « à faire par un run »
    (Nessbeal, La Smala, Senamo : 3 cas)."""
    from src.utils.title_matching import contains_as_words, names_match_as_words

    parutions = parutions or {}
    disques = collections.defaultdict(list)
    pages_par_artiste = collections.defaultdict(list)
    for t in pistes:
        if t["album"]:
            disques[t["artist_id"], t["album"]].append(t)
        if t["genius_id"]:
            pages_par_artiste[t["artist_id"]].append(t["title"])
    cas = []
    for (_, album), fiches in sorted(disques.items(), key=lambda x: str(x[0])):
        if len(fiches) < FICHES_MIN_DISQUE_HOMONYME:
            continue
        if any(f["genius_id"] for f in fiches):
            continue
        if any(
            f["spotify_id"]
            and (
                credite_un_profil_connu is None
                or credite_un_profil_connu(f["artist_id"], f["spotify_id"])
            )
            for f in fiches
        ):
            continue
        artiste = fiches[0]["artiste"]
        if all(
            f["primary_artist_name"] and not names_match_as_words(artiste, f["primary_artist_name"])
            for f in fiches
        ):
            continue  # compilation de l'artiste : les pistes d'autres artistes
        sans_embed = (
            embed_lu is not None
            and any(f["spotify_id"] for f in fiches)
            and not any(embed_lu(f["spotify_id"]) for f in fiches if f["spotify_id"])
        )
        if _disque_de_sessions(album, fiches):
            continue
        if _disque_de_versions(fiches, pages_par_artiste.get(fiches[0]["artist_id"], ())):
            continue
        lues = [p for f in fiches for p in parutions.get(f["id"], ())]
        if lues and all((artiste, did) in acceptes for _, did in lues):
            continue
        libelle = (
            f"« {album} » : {len(fiches)} fiches, aucune avec page Genius ni ID Spotify "
            "d'un profil connu"
        )
        autres = {
            credite for credite, _ in lues if credite and not contains_as_words(artiste, credite)
        }
        if lues and len(autres) == len({c for c, _ in lues}):
            continue  # le disque d'un autre : une participation, rien à montrer
        if sans_embed:
            libelle += " — embeds Spotify jamais lus"
        cas.append(
            Cas(
                "disque_homonyme",
                artiste,
                [f["id"] for f in fiches],
                libelle,
                RUN if sans_embed else ERREUR,
            )
        )
    return cas


def studio_sur_live(c, pistes) -> list[Cas]:
    """Une fiche STUDIO rattachée à une parution d'album LIVE — type « Live »
    du release-group MusicBrainz (`releases.mb_live`, e64) ou titre de la
    parution (« Le tour de la question (live) » chez iTunes) : ses ID de
    plateforme sont ceux du live (MC Solaar « Les temps changent », réparé à
    la main le 2026-10-31). Le juge est celui de la pose
    (`studio_sur_disque_live`) ; les liens `legacy` et Genius n'en sont pas
    (Genius range la page sur SON disque). Montré, jamais réparé seul."""
    fiches = {t["id"]: t for t in pistes}
    if not fiches:
        return []
    cas = []
    for r in c.execute(
        "SELECT rt.track_id, rt.source, rt.external_track_id, r.title, r.mb_live "
        "FROM release_tracks rt "
        "JOIN releases r ON r.id = rt.release_id "
        "WHERE rt.source NOT IN ('legacy', 'genius', 'genius_scrape') "
        "ORDER BY rt.track_id, r.title"
    ):
        f = fiches.get(r["track_id"])
        if f is None or not studio_sur_disque_live(
            f["title"], f["album"], r["title"], live=bool(r["mb_live"])
        ):
            continue
        preuve = "MusicBrainz : live" if r["mb_live"] else "titre de la parution"
        porte = r["external_track_id"] and str(r["external_track_id"]) == str(f["deezer_id"])
        cas.append(
            Cas(
                "studio_sur_live",
                f["artiste"],
                [f["id"]],
                f"{_lib(f)} (disque « {f['album'] or '—'} ») sur la parution {r['source']} "
                f"« {r['title']} » ({preuve})"
                + (" ; son ID Deezer principal est la piste du live" if porte else "")
                + f" — Deezer {f['deezer_id'] or '—'}, "
                f"Apple {f['apple_music_id'] or '—'}, Spotify {f['spotify_id'] or '—'}",
            )
        )
    return cas


def singles_fondus(c, pistes) -> list[Cas]:
    """Une parution déclarée SINGLE qui porte plus de `PISTES_SINGLE_MAX`
    pistes : le single Deezer a adopté, au seul titre, la parution de l'album
    du même nom (Logic *Vinyl Days* : 28 pistes, type, ID Deezer et
    code-barres du single ; 9 parutions le 2026-11-13). Juge partagé avec la
    pose (`forme_parution`) ; réparation `scripts/separer_singles_fondus.py`."""
    fiches = {t["id"]: t for t in pistes}
    if not fiches:
        return []
    liens: dict[int, list] = {}
    for r in c.execute(
        "SELECT r.id, r.title, r.record_type, r.deezer_album_id, rt.track_id, "
        "rt.position_source, rt.source, EXISTS (SELECT 1 FROM release_track_sources rts "
        "WHERE rts.release_track_id = rt.id AND rts.source = 'deezer') AS listee_deezer "
        "FROM releases r JOIN release_tracks rt ON rt.release_id = r.id "
        "WHERE r.record_type = 'single' ORDER BY r.id, rt.track_id"
    ):
        liens.setdefault(int(r["id"]), []).append(r)
    cas = []
    for release_id, lignes in liens.items():
        # Une ligne que la liste Deezer du single donne, quelle que soit la source
        # qui l'a créée (Gorillaz « Song Machine Episode 6 », 4 pistes posées par
        # Genius puis placées par Deezer : faux fondu le 2026-11-30).
        par_deezer = sum(1 for x in lignes if x["source"] == "deezer" or x["listee_deezer"])
        if not single_fondu(lignes[0]["record_type"], len(lignes), par_deezer):
            continue
        a_nous = [int(x["track_id"]) for x in lignes if int(x["track_id"]) in fiches]
        if not a_nous:
            continue
        tete = [int(x["track_id"]) for x in lignes if x["position_source"] == "deezer"]
        ordre = sorted(a_nous, key=lambda t: (t not in tete, t))
        cas.append(
            Cas(
                "single_fondu",
                fiches[ordre[0]]["artiste"],
                ordre,
                f"parution #{release_id} « {lignes[0]['title']} » : type single, "
                f"Deezer {lignes[0]['deezer_album_id'] or '—'}, {len(lignes)} pistes liées",
            )
        )
    return cas


#: Une date de sortie avant cette année se montre (`dates_anciennes`).
ANNEE_ANCIENNE = 1950


_ANNEE = re.compile(r"^(\d{4})")


def hors_du_disque(
    c, pistes, desactivees: set[int] = frozenset(), chemin_brut: Path | None = None
) -> list[Cas]:
    """Une fiche liée à une parution dont la liste Deezer (brut) ne la contient
    ni par ID, ni par ISRC, ni par titre, et dont la piste Deezer, lue par son
    ID, est sur une autre ÉDITION du disque : INFORMATION. Sur un AUTRE disque,
    c'est une DÉCISION (la sortir du disque ? une édition physique peut la
    contenir) : elle est au panneau « À trancher » (`revue:hors_du_disque`,
    2026-11-11), qui a l'action et retient le « non » — l'audit la compte par
    là, plus ici. Une fiche sans piste Deezer lue, ou une liste plus courte que
    la parution : indécidable, pas de cas.

    Juge : `utils.appartenance_disque` (simulé le 2026-11-09 : 29 décisions,
    19 / 19 confirmées par la liste iTunes de la parution ; cas d'origine
    « Tulum, México » sur M.A.N, 2026-11-03). Lit le brut Deezer et iTunes
    (~2 s) : base entière seulement."""
    from src.persistence import brut
    from src.utils import appartenance_disque as ad

    cat = ad.CatalogueDuBrut(brut.chemin_lu(chemin_brut))
    jugees = [t for t in pistes if t["id"] not in desactivees]
    cas = []
    for x in ad.liens_hors_liste(c, cat, jugees):
        if x["verdict"] != ad.AUTRE_EDITION:
            continue  # `ad.HORS_DU_DISQUE` : la décision est au panneau
        nature, quoi = INFORMATION, "elle est sur une autre édition du disque"
        f = x["fiche"]
        cas.append(
            Cas(
                "hors_du_disque",
                f["artiste"],
                [f["id"]],
                f"{_lib(f)} sur r{x['release_id']} « {x['parution']} » : absente de sa liste "
                f"Deezer ({x['pistes_deezer']} pistes), {quoi}",
                nature,
            )
        )
    return cas


def dates_anciennes(c, pistes) -> list[Cas]:
    """Une date de sortie avant 1950 (2026-11-09) : juste pour une œuvre
    ancienne reprise (« Lacrimosa », 1792), douteuse ailleurs (« Suicide (dont
    wanna die anymore) », 1861, chez Kanye West). Le verdict rend irrecevable
    une année < 1000 (`reconcile`) ; cette famille montre ce qui reste, avec les
    sources qui la donnent. Rien à trancher par l'audit : `INFORMATION`."""
    anciennes = {}
    for t in pistes:
        m = _ANNEE.match(str(t["release_date"] or ""))
        if m and int(m.group(1)) < ANNEE_ANCIENNE:
            anciennes[t["id"]] = t
    if not anciennes:
        return []
    sources = collections.defaultdict(list)
    for r in c.execute(
        "SELECT track_id, source, value FROM observations WHERE field = 'release_date' "
        "ORDER BY track_id, source"
    ):
        if r["track_id"] in anciennes:
            sources[r["track_id"]].append(f"{r['source']} {r['value']}")
    return [
        Cas(
            "date_ancienne",
            t["artiste"],
            [tid],
            f"{_lib(t)} {t['release_date']} ({', '.join(sources[tid]) or 'sans observation'})",
            INFORMATION,
        )
        for tid, t in sorted(anciennes.items())
    ]


def editions_separees(c, pistes) -> list[Cas]:
    """Deux éditions d'APPARITION d'un artiste au même nom de disque
    (`meme_disque_edition`), restées en deux projets (décision utilisateur
    2026-12-08). La page d'un membre ne voit que ses fiches de chaque édition :
    sans morceau commun, rien ne prouve le même disque, et quand le groupe est en
    base son regroupement fait foi (`projets_en_base.reunies_par_l_hote`). Sans
    hôte, la règle tranche autant en acceptation qu'en refus
    (`projets_disques.verdict_d_apparitions`, décision utilisateur 2026-12-08) :
    ne restent ici que les INDÉCIDABLES (année inconnue, ou années différentes
    avec un marqueur d'édition), chacun compté pour deux (certif d'album,
    Timeline). Ni single (titre « - Single », « (feat. »). Pour information :
    la réunion est au panneau « même projet ? »."""
    import re

    from src.utils.cert_normalize import normalize_text
    from src.utils.projets_disques import Edition, _titre_nu, verdict_d_apparitions

    artistes = {t["artist_id"]: t["artiste"] for t in pistes}
    if not artistes:
        return []
    single = re.compile(r"(- Single\s*$|\(feat\.|\[feat\.)", re.IGNORECASE)
    editions: dict[int, dict] = {}
    for r in c.execute(
        "SELECT r.id, r.artist_id, r.title, r.record_type, r.mb_live, r.projet_id, "
        "r.credited_artist_name, r.release_date, rt.track_id, t.primary_artist_name "
        "FROM releases r JOIN release_tracks rt ON rt.release_id = r.id "
        "JOIN tracks t ON t.id = rt.track_id "
        "WHERE r.scope = 'appearance' AND r.status = 'confirmed' AND r.projet_id IS NOT NULL"
    ):
        if r["artist_id"] not in artistes or single.search(r["title"] or ""):
            continue
        e = editions.setdefault(
            r["id"],
            {
                "aid": r["artist_id"],
                "titre": r["title"] or "",
                "rt": r["record_type"],
                "live": None if r["mb_live"] is None else bool(r["mb_live"]),
                "projet": r["projet_id"],
                "credit": r["credited_artist_name"],
                "date": str(r["release_date"])[:10] if r["release_date"] else None,
                "pistes": set(),
                "interpretes": set(),
            },
        )
        e["pistes"].add(r["track_id"])
        if r["primary_artist_name"]:
            e["interpretes"].add(r["primary_artist_name"])
    # Par artiste et par premier mot du nom sans parenthèse (« Stankonia (25th
    # Anniversary) » se normalise en « stankonia25th … ») : on ne compare que des voisins.
    paquets: dict[tuple, list[int]] = collections.defaultdict(list)
    for rid, e in editions.items():
        mots = _titre_nu(e["titre"]).split()
        if mots:
            paquets[(e["aid"], mots[0])].append(rid)

    def edition(rid):
        e = editions[rid]
        return Edition(
            rid,
            e["titre"],
            e["rt"],
            None,
            e["live"],
            e["date"],
            frozenset(e["pistes"]),
            interpretes=frozenset(e["interpretes"]),
        )

    # L'hôte en base : le crédit de l'édition, à défaut l'artiste de l'album
    # Genius le plus fréquent de ses fiches (`projets_en_base._hotes_des_apparitions`).
    noms = {normalize_text(n): aid for aid, n in c.execute("SELECT id, name FROM artists") if n}
    album_artist: dict[int, collections.Counter] = collections.defaultdict(collections.Counter)
    for r in c.execute(
        "SELECT rt.release_id, o.value FROM release_tracks rt "
        "JOIN releases r ON r.id = rt.release_id "
        "JOIN observations o ON o.track_id = rt.track_id AND o.field = 'album_artist' "
        "WHERE r.scope = 'appearance' AND r.projet_id IS NOT NULL"
    ):
        if r[0] in editions and r[1]:
            album_artist[r[0]][r[1]] += 1

    def hote_en_base(rid) -> bool:
        e = editions[rid]
        for nom in (e["credit"], *(n for n, _ in album_artist[rid].most_common(1))):
            if nom and noms.get(normalize_text(nom)) not in (None, e["aid"]):
                return True
        return False

    cas = []
    for (aid, _), rids in sorted(paquets.items()):
        vus = set()
        for i, a in enumerate(sorted(rids)):
            for b in sorted(rids)[i + 1 :]:
                ea, eb = editions[a], editions[b]
                cle = frozenset((ea["projet"], eb["projet"]))
                if ea["projet"] == eb["projet"] or cle in vus:
                    continue
                verdict = verdict_d_apparitions(
                    edition(a),
                    edition(b),
                    ea["credit"],
                    eb["credit"],
                    hote_en_base=hote_en_base(a) or hote_en_base(b),
                )
                if verdict is not None:
                    continue
                vus.add(cle)
                credit = ea["credit"] or eb["credit"] or "crédit inconnu"
                cas.append(
                    Cas(
                        "editions_separees",
                        artistes[aid],
                        sorted(ea["pistes"] | eb["pistes"])[:10],
                        f"« {ea['titre']} » (#{a}) et « {eb['titre']} » (#{b}), disque de "
                        f"{credit} : deux projets",
                        INFORMATION,
                    )
                )
    return cas
