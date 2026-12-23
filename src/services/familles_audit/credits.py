"""Crédits : graphies, doublons, homonymes, fiches sans participation."""

from __future__ import annotations

import collections
from dataclasses import dataclass

from src.services.familles_audit.modele import ERREUR, Cas, _credits_par_fiche, _lib
from src.services.panneau.modele import INFORMATION
from src.utils.artist_repository import ALIAS_LETTRES_MIN
from src.utils.credit_roles import SOURCES_DE_TEXTE
from src.utils.participation import (
    SQL_SIGNATURES_DE_DISQUES,
    est_un_homonyme,
    sans_participation,
    signe_son_disque,
)


def credit_graphie(c, pistes) -> list[Cas]:
    """Le même crédit sous deux graphies sur une fiche, toutes sources hors
    YouTube (`credit_normalize.credits_sous_deux_graphies`), que l'écrivain ne
    fond pas (`graphies_a_fondre` : une source y donne deux noms, ou tout est
    hérité) ; le reste est à l'invariant `credit_doublon`. Pour INFORMATION :
    le studio en fond déjà les trois quarts par `identity_key` (2026-11-10 : 735 fiches, 10 exemples justes sur 10,
    « M.A.T (FRA) » / « M.A.T. (USA) » écartés)."""
    from src.utils.credit_normalize import (
        SOURCES_YOUTUBE,
        credits_sous_deux_graphies,
        graphies_a_fondre,
    )
    from src.utils.credit_sources import lignes_de_credit

    ids = {t["id"]: t for t in pistes}
    cas = []
    for tid, credits in _credits_par_fiche(c, ids).items():
        lus = [x for _i, x in lignes_de_credit(credits)]
        fondus = {
            id(g)
            for g, perdants in graphies_a_fondre(lus, ids[tid]["artiste"])
            if any(p.source not in SOURCES_YOUTUBE for p in perdants)
        }
        groupes = [
            g
            for g in credits_sous_deux_graphies(lus, ids[tid]["artiste"])
            if not any(id(x) in fondus for x in g)
        ]
        if groupes:
            detail = " ; ".join(
                " = ".join(f"{x.name} ({x.source})" for x in g) + f" [{g[0].role}]"
                for g in groupes[:3]
            )
            cas.append(
                Cas(
                    "credit_graphie",
                    ids[tid]["artiste"],
                    [tid],
                    f"{_lib(ids[tid])} {detail}",
                    INFORMATION,
                )
            )
    return cas


def credits_en_double(c, pistes) -> list[Cas]:
    """Un crédit YouTube qui redit, sous une autre graphie, un crédit que la
    fiche porte déjà au même rôle (« Lucci » à côté de « Lucci’ (FRA) »), ou un
    crédit de clip qui colle plusieurs personnes (« Chilea's / Lucci »).
    L'écrivain (`services.credits._phase_youtube`) et le lecteur de description
    les refusent depuis le 2026-11-03 (55 doublons, 3 noms composés) ;
    rattrapage : `scripts/retirer_credits_youtube_doublons.py`. Depuis le
    2026-11-25, toutes les sources : ce que l'écrivain fond en une ligne
    (`graphies_a_fondre`) ; rattrapage : `scripts/fondre_graphies_credits.py`."""
    from src.utils.credit_normalize import (
        SOURCES_YOUTUBE,
        credits_youtube_en_double,
        graphies_a_fondre,
    )
    from src.utils.credit_sources import lignes_de_credit
    from src.utils.credits_description import noms_d_un_credit_de_clip

    fiches = {t["id"]: t for t in pistes}
    par_fiche = collections.defaultdict(list)
    for r in c.execute("SELECT * FROM credits ORDER BY id"):
        if r["track_id"] in fiches:
            par_fiche[r["track_id"]].append(lignes_de_credit([r])[0][1])
    cas = []
    for tid, credits in par_fiche.items():
        f = fiches[tid]
        for x in credits_youtube_en_double(credits, f["artiste"]):
            cas.append(
                Cas(
                    "credit_doublon",
                    f["artiste"],
                    [tid],
                    f"{_lib(f)} {x.role} « {x.name} » en double",
                )
            )
        for gagnant, perdants in graphies_a_fondre(credits, f["artiste"]):
            # Les lignes YouTube en double sont déjà comptées ci-dessus.
            perdants = [x for x in perdants if x.source not in SOURCES_YOUTUBE]
            if not perdants:
                continue
            autres = " / ".join(f"{x.name} ({x.source})" for x in perdants)
            cas.append(
                Cas(
                    "credit_doublon",
                    f["artiste"],
                    [tid],
                    f"{_lib(f)} {gagnant.role} « {gagnant.name} » ({gagnant.source}) = {autres}",
                )
            )
        for x in credits:
            if x.source in SOURCES_YOUTUBE and noms_d_un_credit_de_clip(
                x.name, x.source, x.role
            ) != [x.name]:
                cas.append(
                    Cas(
                        "credit_doublon",
                        f["artiste"],
                        [tid],
                        f"{_lib(f)} {x.role} « {x.name} » composé",
                    )
                )
    return cas


def credits_sans_personne(c, pistes) -> list[Cas]:
    """Un crédit dont le « nom » ne désigne personne (`credit_roles.valeur_vide` :
    « Deleted Artist », « Unknown », « N/A »…). Les lecteurs le refusent à
    l'entrée depuis le 2026-11-15 (4 « Deleted Artist » Genius, 1 « Unknown »
    d'une description Topic) ; rattrapage : `scripts/retirer_credits_sans_personne.py`.
    Depuis le 2026-12-18, aussi un nom de source de texte aux parenthèses
    mal formées (`credit_roles.nom_tronque` : débris de titres Deezer)."""
    from src.utils.credit_roles import ne_designe_personne

    fiches = {t["id"]: t for t in pistes}
    cas = []
    for r in c.execute("SELECT track_id, name, role, source FROM credits ORDER BY id"):
        f = fiches.get(r["track_id"])
        if f and ne_designe_personne(r["name"], r["source"]):
            cas.append(
                Cas(
                    "credit_sans_personne",
                    f["artiste"],
                    [r["track_id"]],
                    f"{_lib(f)} {r['role']} « {r['name']} » ne désigne personne",
                )
            )
    return cas


def credits_libelle_dans_le_nom(c, pistes) -> list[Cas]:
    """Un crédit dont le nom garde un libellé de rôle (`credits_description.
    libelle_dans_le_nom`) : « coordinator: Lucas Courtin » en producteur de
    « Panorama » (2026-12-14), « Lindis. Make up: Emy Lee », « Recorded by
    JA7 » (2026-12-15). Un poste ou un introducteur → erreur (les lecteurs le
    refusent désormais) ; un autre « X : Y » → information (« MENTALITY :
    A.a », le titre puis le producteur). Rattrapage :
    `scripts/retirer_credits_libelle_dans_le_nom.py`."""
    from src.utils.credits_description import POSTE_DANS_LE_NOM, libelle_dans_le_nom

    fiches = {t["id"]: t for t in pistes}
    cas = []
    sources = ",".join("?" * len(SOURCES_DE_TEXTE))
    for r in c.execute(
        f"SELECT track_id, name, role, source FROM credits WHERE source IN ({sources}) "
        "ORDER BY id",
        SOURCES_DE_TEXTE,
    ):
        f = fiches.get(r["track_id"])
        verdict = libelle_dans_le_nom(r["name"]) if f else None
        if not verdict:
            continue
        erreur = verdict == POSTE_DANS_LE_NOM
        cas.append(
            Cas(
                "credit_libelle_dans_le_nom",
                f["artiste"],
                [r["track_id"]],
                f"{_lib(f)} {r['role']} « {r['name']} » ({r['source']}) : "
                + ("libellé de poste dans le nom" if erreur else "« X : Y », nom à vérifier"),
                ERREUR if erreur else INFORMATION,
            )
        )
    return cas


@dataclass(frozen=True)
class _CreditLu:
    """Le nom et l'ID Genius de personne d'une ligne `credits` (juge
    `participation.est_un_homonyme`)."""

    name: str
    genius_artist_id: int | None


def _ids_genius_des_artistes(c) -> dict[int, int]:
    """`{artist_id: ID Genius}` des artistes de la base qui en ont un."""
    return {
        r["id"]: int(r["genius_id"])
        for r in c.execute("SELECT id, genius_id FROM artists WHERE genius_id IS NOT NULL")
    }


def _alias_confirmes(c) -> dict[int, set[str]]:
    alias = collections.defaultdict(set)
    for r in c.execute(
        "SELECT artist_id, related_name FROM artist_relations "
        "WHERE kind = 'alias' AND status = 'confirmed' AND related_name IS NOT NULL"
    ):
        if sum(x.isalnum() for x in r["related_name"]) >= ALIAS_LETTRES_MIN:
            alias[r["artist_id"]].add(r["related_name"])
    return alias


def credits_d_un_homonyme(c, pistes) -> list[Cas]:
    """INVARIANT (e74, 2026-12-18) : une fiche de l'artiste que seul le crédit
    d'un HOMONYME lui rattache. Le crédit porte le nom de l'artiste, aux lettres
    près (pas un alias : il a souvent sa propre page Genius), mais un AUTRE ID
    Genius de personne que le sien (`participation.est_un_homonyme`), et rien
    d'autre ne le met sur la fiche : ni interprète principal, ni invité, ni
    crédit à son ID ou sans ID. Cas
    d'origine : « Lucci’ (FRA) » (producteur 1839505) et « Lucci (LTF) »
    (rappeur 316221), un seul « Lucci » pour `display_name`. Cible zéro : le
    juge de participation (`credits_de_la_fiche`) n'en tient pas compte, une
    fiche ainsi rattachée n'est pas la sienne."""
    from src.utils.credit_normalize import cle_de_lettres
    from src.utils.participation import _est_l_artiste
    from src.utils.profils_genius import canonique

    gid_de = _ids_genius_des_artistes(c)
    alias = _alias_confirmes(c)
    fiches = {
        t["id"]: t
        for t in pistes
        if gid_de.get(t["artist_id"])
        and not t["is_featuring"]
        and not _est_l_artiste(t["primary_artist_name"], (t["artiste"], *alias[t["artist_id"]]))
    }
    if not fiches:
        return []
    nommants: dict[int, list] = collections.defaultdict(list)
    for r in c.execute(
        "SELECT track_id, name, role, genius_artist_id FROM credits WHERE name IS NOT NULL"
    ):
        t = fiches.get(r["track_id"])
        cle = cle_de_lettres(r["name"])
        if t and cle and cle == cle_de_lettres(t["artiste"]):
            nommants[r["track_id"]].append(r)
    cas = []
    for tid, lignes in nommants.items():
        t, gid = fiches[tid], gid_de[fiches[tid]["artist_id"]]
        if any(
            not r["genius_artist_id"] or canonique(r["genius_artist_id"]) == canonique(gid)
            for r in lignes
        ):
            continue
        autres = sorted({f"{r['name']} [{r['role']}] = {r['genius_artist_id']}" for r in lignes})
        cas.append(
            Cas(
                "credit_d_un_homonyme",
                t["artiste"],
                [tid],
                f"{_lib(t)} : crédité seulement sous un autre ID Genius que {gid} "
                f"({' ; '.join(autres)})",
            )
        )
    return cas


def fiches_sans_participation(c, pistes) -> list[Cas]:
    """Le morceau d'un autre sur le disque de l'artiste (« Still D.R.E. » chez
    Eminem, *JACKBOYS 2* chez Travis Scott) : gardé, hors de ses totaux (décision
    utilisateur 2026-11-06). Le juge est celui des totaux,
    `participation.sans_participation` ; rien à faire (`INFORMATION`), la famille
    montre ce qu'il écarte : pas un disque que l'artiste signe, qui compte
    (`signe_son_disque`, 2026-11-07). Mêmes alias que `noms_de_lartiste`."""
    alias, formations = collections.defaultdict(set), collections.defaultdict(set)
    for r in c.execute(
        "SELECT artist_id, related_name, kind FROM artist_relations "
        "WHERE kind IN ('alias', 'member_of') AND status = 'confirmed' "
        "AND related_name IS NOT NULL"
    ):
        if r["kind"] == "member_of":
            formations[r["artist_id"]].add(r["related_name"])
        elif sum(x.isalnum() for x in r["related_name"]) >= ALIAS_LETTRES_MIN:
            alias[r["artist_id"]].add(r["related_name"])
    candidates = [
        t
        for t in pistes
        if not t["is_featuring"] and not t["secondary_role"] and t["primary_artist_name"]
    ]
    if not candidates:
        return []
    voulues = {t["id"] for t in candidates}
    # Le crédit d'un HOMONYME (autre ID Genius que l'artiste de la fiche, e74)
    # ne compte pas : même juge que `participation.credits_de_la_fiche`.
    gid_de = _ids_genius_des_artistes(c)
    gid_fiche = {t["id"]: gid_de.get(t["artist_id"]) for t in candidates}
    par_id = {t["id"]: t for t in candidates}
    credites = collections.defaultdict(set)
    for r in c.execute(
        "SELECT track_id, name, genius_artist_id FROM credits WHERE name IS NOT NULL"
    ):
        if r["track_id"] in voulues:
            g = gid_fiche[r["track_id"]]
            t = par_id[r["track_id"]]
            if est_un_homonyme(_CreditLu(r["name"], r["genius_artist_id"]), t["artiste"], g):
                continue
            credites[r["track_id"]].add(r["name"])
    signatures = collections.defaultdict(list)
    for r in c.execute(SQL_SIGNATURES_DE_DISQUES, {"artiste": None}):
        if r["track_id"] in voulues:
            signatures[r["track_id"]].append((r["titre"], r["credit"]))
    cas = []
    for t in candidates:
        noms = (t["artiste"], *alias[t["artist_id"]])
        if not sans_participation(
            t["primary_artist_name"], credites[t["id"]], noms, formations[t["artist_id"]]
        ) or signe_son_disque(signatures[t["id"]], noms, formations[t["artist_id"]]):
            continue
        cas.append(
            Cas(
                "fiche_sans_participation",
                t["artiste"],
                [t["id"]],
                f"{_lib(t)} de {t['primary_artist_name']} (disque « {t['album'] or '—'} », "
                f"{t['spotify_streams'] or 0} streams)",
                INFORMATION,
            )
        )
    return cas
