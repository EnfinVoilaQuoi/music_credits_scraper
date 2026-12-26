"""Écriture des projets (e67) : le regroupement de `projets_disques` posé en base.

Un seul écrivain, partagé par la migration e67 (premier remplissage) et
`TrackRepository.regrouper_projets` (fin des étapes qui écrivent des
parutions, gestes qui en suppriment ou en fusionnent). Idempotent : rejoué,
il ne change rien ; un projet garde son ID tant qu'il garde une de ses
éditions (les données qu'on y rattachera ne bougent pas à chaque passage).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache

from sqlalchemy import bindparam, text

from src.utils.projets_disques import (
    Edition,
    cas_a_trancher,
    edition_de_reference,
    regrouper,
)
from src.utils.title_matching import cle_album as _cle_album

#: `cle_album` relu pour chaque titre d'édition à chaque recherche par titre :
#: mis en cache (le report e68 passait 5 000 lignes sur des centaines de titres).
cle_album = lru_cache(maxsize=65536)(_cle_album)


@dataclass
class BilanProjets:
    projets: int = 0
    #: Projets à plusieurs éditions.
    reunis: int = 0
    crees: int = 0
    retires: int = 0
    #: Éditions dont le projet a changé.
    deplacees: int = 0
    #: Groupes non formés (édition cumulée), chacun ses ID d'éditions.
    a_trancher: list[list[int]] = field(default_factory=list)
    #: Parutions sans piste retirées avant le regroupement.
    vides_purgees: int = 0


def _editions(conn, artist_id: int) -> list[Edition]:
    rows = conn.execute(
        text(
            "SELECT id, title, record_type, upc, mb_live, release_date, scope FROM releases "
            "WHERE artist_id = :a AND status = 'confirmed'"
        ),
        {"a": artist_id},
    ).all()
    pistes: dict[int, set[int]] = {r[0]: set() for r in rows}
    titres: dict[int, set[str]] = {r[0]: set() for r in rows}
    interpretes: dict[int, set[str]] = {r[0]: set() for r in rows}
    for rid, tid, nom, interprete in conn.execute(
        text(
            "SELECT rt.release_id, rt.track_id, t.title, t.primary_artist_name "
            "FROM release_tracks rt "
            "JOIN releases r ON r.id = rt.release_id "
            "LEFT JOIN tracks t ON t.id = rt.track_id WHERE r.artist_id = :a"
        ),
        {"a": artist_id},
    ):
        if rid in pistes:
            pistes[rid].add(tid)
            titres[rid].add(nom or "")
            if interprete:
                interpretes[rid].add(interprete)
    return [
        Edition(
            id=rid,
            titre=titre or "",
            record_type=rt,
            upc=upc,
            live=None if live is None else bool(live),
            date=str(date)[:10] if date else None,
            pistes=frozenset(pistes[rid]),
            titres_des_pistes=frozenset(titres[rid]),
            scope=scope or "own",
            interpretes=frozenset(interpretes[rid]),
        )
        for rid, titre, rt, upc, live, date, scope in rows
    ]


#: Un titre de single (« - Single », « (feat. … ») n'est jamais l'édition du disque.
_TITRE_DE_SINGLE = re.compile(r"(- Single\s*$|\(feat\.|\[feat\.)", re.IGNORECASE)


def _apparitions(editions: list[Edition]) -> dict[int, Edition]:
    return {
        e.id: e
        for e in editions
        if e.scope == "appearance" and not _TITRE_DE_SINGLE.search(e.titre)
    }


def _hotes_des_apparitions(
    conn, artist_id: int, apparitions: dict[int, Edition]
) -> tuple[dict[int, int | None], dict[int, str | None]]:
    """L'hôte EN BASE de chaque édition d'apparition (ou None) et son crédit.
    L'hôte : le crédit de l'édition, à défaut l'artiste de l'album Genius de ses
    fiches (le plus fréquent)."""
    from collections import Counter, defaultdict

    from src.utils.cert_normalize import normalize_text

    artistes = {
        normalize_text(nom): aid
        for aid, nom in conn.execute(text("SELECT id, name FROM artists"))
        if nom and aid != artist_id
    }
    credits = dict(
        conn.execute(
            text(
                "SELECT id, credited_artist_name FROM releases "
                "WHERE artist_id = :a AND scope = 'appearance'"
            ),
            {"a": artist_id},
        ).all()
    )
    album_artist: dict[int, Counter] = defaultdict(Counter)
    for rid, valeur in conn.execute(
        text(
            "SELECT rt.release_id, o.value FROM release_tracks rt "
            "JOIN releases r ON r.id = rt.release_id "
            "JOIN observations o ON o.track_id = rt.track_id AND o.field = 'album_artist' "
            "WHERE r.artist_id = :a AND r.scope = 'appearance'"
        ),
        {"a": artist_id},
    ):
        if valeur:
            album_artist[rid][valeur] += 1

    def hote(rid: int) -> int | None:
        for nom in (credits.get(rid), *(n for n, _ in album_artist[rid].most_common(1))):
            if nom and (h := artistes.get(normalize_text(nom))):
                return h
        return None

    return {rid: hote(rid) for rid in apparitions}, {rid: credits.get(rid) for rid in apparitions}


def reunies_par_regle(conn, artist_id: int, editions: list[Edition]) -> frozenset:
    """Les éditions d'APPARITION au même nom que la règle réunit sans l'hôte
    (`projets_disques.verdict_d_apparitions`, décision utilisateur 2026-12-08) :
    hôte absent de la base, crédits compatibles, même année, mêmes nombres au
    nom. Les refus de la règle n'ont rien à écrire (les éditions restent
    séparées) ; seuls les indécidables restent à l'audit."""
    from src.utils.projets_disques import _titre_nu, verdict_d_apparitions

    apparitions = _apparitions(editions)
    if len(apparitions) < 2:
        return frozenset()
    paquets: dict[str, list[int]] = {}
    for rid, e in apparitions.items():
        mots = _titre_nu(e.titre).split()
        if mots:
            paquets.setdefault(mots[0], []).append(rid)
    if all(len(r) < 2 for r in paquets.values()):
        return frozenset()
    hotes, credits = _hotes_des_apparitions(conn, artist_id, apparitions)
    paires = set()
    for rids in paquets.values():
        rids = sorted(rids)
        for i, a in enumerate(rids):
            for b in rids[i + 1 :]:
                if verdict_d_apparitions(
                    apparitions[a],
                    apparitions[b],
                    credits[a],
                    credits[b],
                    hote_en_base=bool(hotes[a] or hotes[b]),
                ):
                    paires.add(frozenset((a, b)))
    return frozenset(paires)


#: Les éditions qui portent le MÊME identifiant de disque (Genius, Deezer,
#: Apple, Spotify) qu'un disque PROPRE d'un autre artiste. Bornée par `{filtre}`.
SQL_DISQUES_PARTAGES = """
SELECT DISTINCT m.artist_id AS artiste, m.id AS edition, m.title AS titre, m.projet_id AS projet,
       h.artist_id AS hote, h.id AS edition_hote, h.projet_id AS projet_hote
FROM release_identifiers mi
JOIN releases m ON m.id = mi.release_id AND m.status = 'confirmed'
JOIN release_identifiers hi ON hi.source = mi.source AND hi.external_id = mi.external_id
     AND hi.artist_id != mi.artist_id
JOIN releases h ON h.id = hi.release_id AND h.status = 'confirmed' AND h.scope = 'own'
WHERE {filtre}
"""


def disques_divergents(lignes) -> list[tuple[int, int, dict[int, str]]]:
    """PUR. `[(artiste, hôte, {édition: titre})]` : les éditions que l'hôte a dans
    UN projet et l'artiste dans plusieurs (`lignes` : `SQL_DISQUES_PARTAGES`)."""
    groupes: dict[tuple, dict[int, tuple]] = {}
    for artiste, edition, titre, projet, hote, _, projet_hote in lignes:
        if projet is not None and projet_hote is not None:
            groupes.setdefault((artiste, hote, projet_hote), {})[edition] = (titre, projet)
    return [
        (artiste, hote, {e: titre for e, (titre, _) in sorted(eds.items())})
        for (artiste, hote, _), eds in sorted(groupes.items())
        if len({projet for _, projet in eds.values()}) > 1
    ]


def _reunies_sans_partage(conn, artist_id: int, editions: list[Edition]) -> frozenset:
    """Les paires forcées hors identifiant : par l'hôte, puis par la règle."""
    return reunies_par_l_hote(conn, artist_id, editions) | reunies_par_regle(
        conn, artist_id, editions
    )


def reunies_par_identifiant(
    conn, artist_id: int, editions: list[Edition], deja: frozenset = frozenset()
) -> frozenset:
    """Les éditions que l'artiste dont c'est le disque réunit, reconnues par leur
    IDENTIFIANT (décision utilisateur 2026-12-22).

    `reunies_par_l_hote` cherche l'hôte par le nom du crédit et du disque : un
    crédit à deux noms lui échappe (« ISHA & Limsa D'aulnay », *Bitume Caviar*
    chez JeanJass), comme un titre écrit autrement (*ZushiBoyz* / *Zushiboyz,
    volume 1*) ou une édition `own` chez les deux. Le même identifiant est le
    même disque : les interdits de nom (`_jamais_ensemble`), déjà jugés chez
    l'hôte, n'ont plus d'objet. Mesuré le jour même : 96 réunions, relues une à
    une. L'hôte n'est cru que sur un disque à lui (`own`).

    Ses projets sont RECALCULÉS sans cette règle : deux artistes qui se copient
    garderaient sinon une réunion que plus rien ne justifie. Seulement pour les
    disques qu'il réunit en base et que `deja` laisse séparés ici (0,2 s par
    hôte, et le regroupement se rejoue à chaque parution neuve)."""
    lignes = conn.execute(
        text(SQL_DISQUES_PARTAGES.format(filtre="mi.artist_id = :a")), {"a": artist_id}
    ).all()
    if not lignes:
        return frozenset()
    groupe = {i: n for n, ids in enumerate(regrouper(editions, deja).projets) for i in ids}
    hotes = {
        hote
        for _, hote, eds in disques_divergents(
            (a, e, t, groupe.get(e), h, eh, ph) for a, e, t, _, h, eh, ph in lignes
        )
    }
    paires = set()
    for hote in sorted(hotes):
        liens: dict[int, set[int]] = {}
        for _, edition, _, _, h, edition_hote, _ in lignes:
            if h == hote:
                liens.setdefault(edition_hote, set()).add(edition)
        siennes = _editions(conn, hote)
        forcees = reunies_a_la_main(conn, hote) | _reunies_sans_partage(conn, hote, siennes)
        for ids in regrouper(siennes, forcees).projets:
            miennes = sorted(set().union(*(liens.get(i, set()) for i in ids)))
            paires |= {frozenset(p) for p in zip(miennes, miennes[1:], strict=False)}
    return frozenset(paires)


def reunies_des_apparitions(conn, artist_id: int, editions: list[Edition]) -> frozenset:
    """Les paires forcées des disques partagés : par l'hôte, par la règle, puis par
    l'identifiant du disque."""
    paires = _reunies_sans_partage(conn, artist_id, editions)
    deja = paires | reunies_a_la_main(conn, artist_id)
    return paires | reunies_par_identifiant(conn, artist_id, editions, deja)


def reunies_par_l_hote(conn, artist_id: int, editions: list[Edition]) -> frozenset:
    """Les éditions d'APPARITION que le regroupement de l'HÔTE réunit (décision
    utilisateur 2026-12-08).

    La page d'un membre ne voit que SES fiches de chaque édition du disque du
    groupe : André 3000 a 23 fiches sur *Stankonia*, 2 sur la *25th Anniversary*,
    7 sur la *Deluxe Version*, sans morceau commun. Faute de preuve, les règles
    les laissaient en trois projets, alors qu'Outkast les a dans UN seul. Quand
    l'hôte est en base, ses projets font foi : deux éditions d'apparition qui
    portent le nom (`meme_disque_edition`) d'éditions d'un même projet de l'hôte,
    et d'aucun autre, sont réunies. Les interdits restent (`_jamais_ensemble` :
    single, live contre studio, compilation). L'hôte : le crédit de l'édition,
    à défaut l'artiste de l'album Genius de ses fiches. Sans hôte en base, rien
    ne change."""
    from collections import defaultdict

    from src.utils.projets_disques import _jamais_ensemble
    from src.utils.version_descriptors import meme_disque_edition

    apparitions = _apparitions(editions)
    if len(apparitions) < 2:
        return frozenset()
    hotes, _ = _hotes_des_apparitions(conn, artist_id, apparitions)
    single = _TITRE_DE_SINGLE
    projets_des_hotes: dict[int, list[tuple[str, int]]] = {}
    for h in {h for h in hotes.values() if h}:
        projets_des_hotes[h] = [
            (titre or "", pid)
            for titre, pid, rtype in conn.execute(
                text(
                    "SELECT title, projet_id, record_type FROM releases WHERE artist_id = :h "
                    "AND scope = 'own' AND status = 'confirmed' AND projet_id IS NOT NULL"
                ),
                {"h": h},
            )
            # Le single de l'hôte au nom de l'album n'est pas une cible : il rendait
            # ambigu *L'École du micro d'argent* d'IAM chez Shurik'n (2026-12-08).
            if rtype != "single" and not single.search(titre or "")
        ]
    groupes: dict[tuple[int, int], list[int]] = defaultdict(list)
    for rid, e in apparitions.items():
        h = hotes[rid]
        if not h:
            continue
        pids = {pid for titre, pid in projets_des_hotes[h] if meme_disque_edition(e.titre, titre)}
        if len(pids) == 1:
            groupes[(h, pids.pop())].append(rid)
    paires = set()
    for rids in groupes.values():
        rids = sorted(rids)
        for a in rids:
            for b in rids:
                if a < b and not _jamais_ensemble(apparitions[a], apparitions[b]):
                    paires.add(frozenset((a, b)))
    return frozenset(paires)


def _table_existe(conn, nom: str) -> bool:
    """La table existe-t-elle ? (les migrations e67/e68 regroupent avant e72)"""
    return bool(
        conn.execute(
            text("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = :n"), {"n": nom}
        ).first()
    )


def purger_parutions_vides(conn, artist_id: int) -> int:
    """Retire les parutions de l'artiste qui n'ont plus aucune piste, avec
    leurs identifiants ; rend leur nombre. Leur projet se défait au
    regroupement qui suit. Sauf si leur projet garde une édition AVEC pistes :
    la parution vide peut seule porter la nature du disque (Drake, *Dark Sky
    Paradise (Deluxe)*, seule au type « album » : simulé le 2026-12-09)."""
    vides = [
        rid
        for (rid,) in conn.execute(
            text(
                "SELECT r.id FROM releases r WHERE r.artist_id = :a AND NOT EXISTS "
                "(SELECT 1 FROM release_tracks rt WHERE rt.release_id = r.id) "
                "AND (r.projet_id IS NULL OR NOT EXISTS (SELECT 1 FROM releases r2 "
                "JOIN release_tracks rt2 ON rt2.release_id = r2.id "
                "WHERE r2.projet_id = r.projet_id))"
            ),
            {"a": artist_id},
        )
    ]
    for rid in vides:
        conn.execute(text("DELETE FROM release_identifiers WHERE release_id = :r"), {"r": rid})
        conn.execute(text("DELETE FROM releases WHERE id = :r"), {"r": rid})
    if vides:
        # Les crédits d'album Genius dont la parution vient de partir ne sont
        # plus portés par personne (Frank Ocean, *Boys Don't Cry (Magazine)*,
        # 16 crédits orphelins après la purge du 2026-12-09).
        from src.utils.track_repository import TrackRepository

        TrackRepository._purger_credits_album_sans_parution(conn)
    return len(vides)


def regrouper_en_base(
    conn, artist_id: int, *, maintenant: datetime | None = None, donnees: bool = True
) -> BilanProjets:
    """Regroupe les éditions confirmées de l'artiste en projets et l'écrit
    dans la transaction de `conn`. Les autres parutions perdent leur projet.

    `donnees` (e68) : un projet qui disparaît lègue sa nature et ses streams à
    celui qui reprend ses éditions, puis la nature de chaque projet se recalcule.
    Faux pour la migration e67, où ces colonnes n'existent pas encore.

    Une parution SANS PISTE n'est qu'un reste de retrait (une parution naît
    toujours avec sa piste) : elle part d'abord (`purger_parutions_vides`),
    sinon son projet fantôme restait lu par la Timeline (2026-12-09 : 121
    parutions vides, 114 projets qui n'avaient qu'elles)."""
    maintenant = maintenant or datetime.now()
    bilan_vides = purger_parutions_vides(conn, artist_id) if donnees else 0
    editions = _editions(conn, artist_id)
    par_id = {e.id: e for e in editions}
    regroupement = regrouper(
        editions,
        reunies_a_la_main(conn, artist_id) | reunies_des_apparitions(conn, artist_id, editions),
    )
    seconds = seconds_disques(conn, artist_id) if donnees else set()
    actuel = dict(
        conn.execute(
            text(
                "SELECT id, projet_id FROM releases WHERE artist_id = :a AND projet_id IS NOT NULL"
            ),
            {"a": artist_id},
        ).all()
    )
    existants = {
        pid: (titre, ref)
        for pid, titre, ref in conn.execute(
            text("SELECT id, titre, edition_reference_id FROM projets WHERE artist_id = :a"),
            {"a": artist_id},
        )
    }
    bilan = BilanProjets(a_trancher=regroupement.a_trancher, vides_purgees=bilan_vides)
    pris: set[int] = set()
    nouveau: dict[int, int] = {}
    ytm_a_refaire: set[int] = set()
    # Les plus gros groupes choisissent leur ID d'abord : un projet qui se
    # scinde garde son ID pour la part la plus grande.
    for ids in sorted(regroupement.projets, key=lambda g: (-len(g), g)):
        candidats = sorted(
            {actuel[i] for i in ids if actuel.get(i) in existants} - pris,
            key=lambda p: (-sum(1 for i in ids if actuel.get(i) == p), p),
        )
        # Un second disque n'est jamais la base de son projet.
        ref = edition_de_reference(
            [par_id[i] for i in ids if i not in seconds] or [par_id[i] for i in ids]
        )
        titre = par_id[ref].titre
        if candidats:
            pid = candidats[0]
            if existants[pid] != (titre, ref):
                conn.execute(
                    text(
                        "UPDATE projets SET titre = :t, edition_reference_id = :r, "
                        "updated_at = :n WHERE id = :p"
                    ),
                    {"t": titre, "r": ref, "n": maintenant, "p": pid},
                )
        else:
            pid = conn.execute(
                text(
                    "INSERT INTO projets (artist_id, titre, edition_reference_id, created_at, "
                    "updated_at) VALUES (:a, :t, :r, :n, :n)"
                ),
                {"a": artist_id, "t": titre, "r": ref, "n": maintenant},
            ).lastrowid
            bilan.crees += 1
        pris.add(pid)
        nouveau.update(dict.fromkeys(ids, pid))
        bilan.projets += 1
        bilan.reunis += len(ids) > 1
        for i in ids:
            if actuel.get(i) != pid:
                conn.execute(
                    text("UPDATE releases SET projet_id = :p WHERE id = :r"), {"p": pid, "r": i}
                )
                bilan.deplacees += 1
                if actuel.get(i) in existants:
                    ytm_a_refaire |= {pid, actuel[i]}
    # Parutions qui ne sont plus confirmées : sans projet.
    for rid in actuel:
        if rid not in par_id:
            conn.execute(text("UPDATE releases SET projet_id = NULL WHERE id = :r"), {"r": rid})
            bilan.deplacees += 1
    certifs_en_base = _table_existe(conn, "projet_certifications")
    legataires: set[int] = set()
    for pid in sorted(existants.keys() - pris):
        heritier = None
        if donnees:
            heritiers = [nouveau[i] for i, p in actuel.items() if p == pid and i in nouveau]
            if heritiers:
                heritier = max(set(heritiers), key=heritiers.count)
                _leguer(conn, pid, heritier)
                legataires.add(heritier)
                # Une édition dont le total n'était que sur son projet ne compte
                # pas dans la somme : jamais moins que ce qui a été légué.
                sommer_ytm(conn, heritier, au_moins=True)
        if certifs_en_base:
            # (e72) Ses certifs d'album passent au projet qui reprend ses
            # éditions, comme ses streams : sans ce legs, une fusion ou une
            # suppression de fiche les faisait disparaître du disque (Timeline
            # du studio) jusqu'à la prochaine étape certifs (2026-12-08).
            if heritier is not None:
                _leguer_certifs(conn, pid, heritier)
            conn.execute(text("DELETE FROM projet_certifications WHERE projet_id = :p"), {"p": pid})
        conn.execute(text("DELETE FROM projets WHERE id = :p"), {"p": pid})
        bilan.retires += 1
    if donnees:
        # Un projet scindé laissait la somme de TOUTES les éditions à l'ancien, et
        # rien au nouveau (Josman *HHHH²*, 37,9 M pour 1,5 ; J6, 2026-12-25). Les
        # deux projets restent : celui qui disparaît a légué le sien.
        for pid in sorted(p for p in ytm_a_refaire if p in pris):
            sommer_ytm(conn, pid, au_moins=pid in legataires)
        recalculer_natures(conn, pris, maintenant=maintenant)
    if certifs_en_base and (bilan.deplacees or bilan.retires or bilan.crees):
        # Le legs garde les certifs ; leur juste répartition (G1, G3, projet
        # scindé) se refait à l'étape certifs : la règle est marquée à rejouer.
        _certifs_a_rejouer(conn, artist_id)
    return bilan


def _leguer_certifs(conn, de: int, a: int) -> None:
    """Les certifs d'album d'un projet disparu passent à son héritier (doublons
    écartés par l'unicité de la table)."""
    conn.execute(
        text(
            "INSERT OR IGNORE INTO projet_certifications (projet_id, artist_id, body, title, "
            "artist_name, certification, certification_date, country, hote, preuve, entree, "
            "created_at) SELECT :a, artist_id, body, title, artist_name, certification, "
            "certification_date, country, hote, preuve, entree, created_at "
            "FROM projet_certifications WHERE projet_id = :de"
        ),
        {"a": a, "de": de},
    )


def _certifs_a_rejouer(conn, artist_id: int) -> None:
    """L'étape certifs de l'artiste est à refaire, s'il a des certifs de projet."""
    if not conn.execute(
        text("SELECT 1 FROM projet_certifications WHERE artist_id = :a LIMIT 1"),
        {"a": artist_id},
    ).first():
        return
    nom = conn.execute(text("SELECT name FROM artists WHERE id = :a"), {"a": artist_id}).scalar()
    if nom:
        from src.utils.regles_a_rejouer import marquer_a_rejouer

        marquer_a_rejouer(conn, nom, "certifs")


def artistes_a_parutions(conn) -> list[int]:
    return [a for (a,) in conn.execute(text("SELECT DISTINCT artist_id FROM releases ORDER BY 1"))]


_DONNEES_DU_PROJET = (
    "spotify_streams",
    "spotify_daily_streams",
    "spotify_streams_updated",
    "spotify_streams_source",
    "spotify_album_ids",
    "ytm_streams",
    "ytm_streams_updated",
)


def _leguer(conn, de: int, a: int) -> None:
    """Ce que portait un projet disparu passe à celui qui reprend ses éditions :
    le total le plus COMPLET reste (`spotify_web` avant Kworb, puis le plus grand
    — deux totaux `spotify_web` se recouvrent : *Watching Movies* y perdait 774 M
    pour 23 M, 2026-11-25) ; deux totaux KWORB se somment (chacun ne compte que
    les fiches dont l'album porte son titre, ensembles disjoints) ; les ID d'album
    s'unissent ; une nature MANUELLE passe avant une nature déduite."""
    lire = text(
        "SELECT spotify_streams, spotify_daily_streams, spotify_streams_updated, "
        "spotify_streams_source, spotify_album_ids, ytm_streams, ytm_streams_updated "
        "FROM projets WHERE id = :p"
    )
    vient, garde = (conn.execute(lire, {"p": p}).mappings().one() for p in (de, a))

    def rang(x):
        return (x["spotify_streams_source"] == "spotify_web", x["spotify_streams"] or 0)

    valeurs = {
        "spotify_album_ids": _fusion_ids(garde["spotify_album_ids"], vient["spotify_album_ids"])
    }
    if vient["spotify_streams_source"] == garde["spotify_streams_source"] == "kworb":
        valeurs["spotify_streams"] = (vient["spotify_streams"] or 0) + (
            garde["spotify_streams"] or 0
        )
        quotidiens = [
            x["spotify_daily_streams"]
            for x in (vient, garde)
            if x["spotify_daily_streams"] is not None
        ]
        valeurs["spotify_daily_streams"] = sum(quotidiens) if quotidiens else None
    elif vient["spotify_streams"] is not None and (
        garde["spotify_streams"] is None or rang(vient) > rang(garde)
    ):
        valeurs.update(
            spotify_streams=vient["spotify_streams"],
            spotify_streams_updated=vient["spotify_streams_updated"],
            spotify_streams_source=vient["spotify_streams_source"],
        )
    if (vient["ytm_streams"] or 0) > (garde["ytm_streams"] or 0):
        valeurs.update(
            ytm_streams=vient["ytm_streams"], ytm_streams_updated=vient["ytm_streams_updated"]
        )
    conn.execute(
        text("UPDATE projets SET " + ", ".join(f"{c} = :{c}" for c in valeurs) + " WHERE id = :a"),
        {**valeurs, "a": a},
    )
    conn.execute(
        text(
            "UPDATE projets SET "
            + ", ".join(
                f"{c} = COALESCE({c}, (SELECT {c} FROM projets WHERE id = :de))"
                for c in _DONNEES_DU_PROJET
            )
            + " WHERE id = :a"
        ),
        {"de": de, "a": a},
    )
    conn.execute(
        text(
            "UPDATE projets SET "
            "nature = (SELECT nature FROM projets WHERE id = :de), "
            "nature_source = 'manual', "
            "nature_maj = (SELECT nature_maj FROM projets WHERE id = :de) "
            "WHERE id = :a AND nature_source IS NOT 'manual' "
            "AND (SELECT nature_source FROM projets WHERE id = :de) = 'manual'"
        ),
        {"de": de, "a": a},
    )


# ── Nature (e68) ──────────────────────────────────────────────────────────────


#: Projets lus par requête (SQLite borne le nombre de paramètres).
_PAQUET = 500


def recalculer_nature(conn, projet_id: int, *, maintenant: datetime | None = None) -> None:
    """La nature d'UN projet (`recalculer_natures`)."""
    recalculer_natures(conn, [projet_id], maintenant=maintenant)


def recalculer_natures(conn, projet_ids, *, maintenant: datetime | None = None) -> None:
    """La nature de chaque projet : une saisie MANUELLE ne bouge pas ; sinon celle
    que Deezer déclare pour l'édition de référence, puis pour les autres
    éditions à ID Deezer (plus anciennes d'abord), puis toute nature connue.

    Lue par paquets : deux requêtes par projet en faisaient 2 400 pour Kanye, à
    chaque suppression ou fusion de fiche (A10 de la revue du 2026-12-22)."""
    ids = sorted(set(projet_ids))
    for debut in range(0, len(ids), _PAQUET):
        _recalculer_paquet(conn, ids[debut : debut + _PAQUET], maintenant or datetime.now())


def _recalculer_paquet(conn, ids: list[int], maintenant: datetime) -> None:
    dans = bindparam("ids", expanding=True)
    projets = conn.execute(
        text(
            "SELECT id, nature, nature_source, edition_reference_id FROM projets "
            "WHERE id IN :ids AND nature_source IS NOT 'manual' ORDER BY id"
        ).bindparams(dans),
        {"ids": ids},
    ).all()
    reference = {pid: ref for pid, _, _, ref in projets}
    trouvees: dict[int, tuple] = {}
    for pid, rid, rtype, deezer, jour in conn.execute(
        text(
            "SELECT projet_id, id, record_type, deezer_album_id, release_date FROM releases "
            "WHERE projet_id IN :ids AND record_type IS NOT NULL"
        ).bindparams(dans),
        {"ids": ids},
    ):
        if pid not in reference:
            continue
        rang = (deezer is None, rid != reference[pid], jour is None, str(jour or ""), rid)
        if pid not in trouvees or rang < trouvees[pid][0]:
            # `deezer` : déclarée par Deezer pour une édition ; `parution` : lue
            # ailleurs (Genius, Apple…) sur une édition sans ID Deezer.
            trouvees[pid] = (rang, rtype, "parution" if deezer is None else "deezer")
    for pid, nature, source, _ in projets:
        _, voulue, sa_source = trouvees.get(pid, (None, None, None))
        if (voulue, sa_source) != (nature, source):
            conn.execute(
                text(
                    "UPDATE projets SET nature = :n, nature_source = :s, nature_maj = :q "
                    "WHERE id = :p"
                ),
                {"n": voulue, "s": sa_source, "q": maintenant, "p": pid},
            )


def poser_nature_edition(conn, artist_id: int, deezer_album_id: int, nature: str | None) -> int:
    """La nature que Deezer déclare pour un de ses albums : posée sur les
    éditions de l'artiste qui portent cet ID, puis leur projet se recalcule.
    Rend le nombre d'éditions touchées."""
    projets = {
        p
        for (p,) in conn.execute(
            text(
                "SELECT projet_id FROM releases WHERE artist_id = :a AND deezer_album_id = :d "
                "AND projet_id IS NOT NULL"
            ),
            {"a": artist_id, "d": deezer_album_id},
        )
    }
    n = conn.execute(
        text(
            "UPDATE releases SET record_type = :n WHERE artist_id = :a AND deezer_album_id = :d "
            "AND record_type IS NOT :n"
        ),
        {"a": artist_id, "d": deezer_album_id, "n": nature},
    ).rowcount
    for p in projets:
        recalculer_nature(conn, p)
    return n


def poser_nature_manuelle(conn, projet_id: int, nature: str | None) -> None:
    """Saisie humaine : elle fait foi ; `None` l'efface et rend la main à Deezer."""
    conn.execute(
        text("UPDATE projets SET nature = :n, nature_source = :s, nature_maj = :q WHERE id = :p"),
        {"n": nature, "s": "manual" if nature else None, "q": datetime.now(), "p": projet_id},
    )
    if nature is None:
        recalculer_nature(conn, projet_id)


# ── Le projet d'un disque nommé par une source (e68) ─────────────────────────


def projet_de(
    conn,
    artist_id: int,
    *,
    deezer_album_id: int | None = None,
    spotify_album_ids: str | None = None,
    titre: str | None = None,
) -> int | None:
    """Le projet que désigne une source : par l'ID Deezer, puis par un ID
    d'album Spotify (`release_identifiers`), puis par le TITRE d'une de ses
    éditions (`cle_album`) quand il ne désigne qu'UN projet. Sinon None :
    jamais un projet au hasard."""
    if deezer_album_id is not None:
        p = {
            r
            for (r,) in conn.execute(
                text(
                    "SELECT projet_id FROM releases WHERE artist_id = :a "
                    "AND deezer_album_id = :d AND projet_id IS NOT NULL"
                ),
                {"a": artist_id, "d": deezer_album_id},
            )
        }
        if len(p) == 1:
            return p.pop()
    ids = [i.strip() for i in (spotify_album_ids or "").split(",") if i.strip()]
    if ids:
        p = set()
        for i in ids:
            p |= {
                r
                for (r,) in conn.execute(
                    text(
                        "SELECT r.projet_id FROM release_identifiers ri "
                        "JOIN releases r ON r.id = ri.release_id "
                        "WHERE ri.artist_id = :a AND ri.source = 'spotify_web' "
                        "AND ri.external_id = :i AND r.projet_id IS NOT NULL"
                    ),
                    {"a": artist_id, "i": i},
                )
            }
        if len(p) == 1:
            return p.pop()
    if titre:
        cle = cle_album(titre)
        p = {
            pid
            for pid, t in conn.execute(
                text(
                    "SELECT projet_id, title FROM releases WHERE artist_id = :a "
                    "AND projet_id IS NOT NULL"
                ),
                {"a": artist_id},
            )
            if cle_album(t) == cle
        }
        if len(p) > 1:
            # Un disque face à une parution d'UNE piste au même titre : le
            # single éponyme (*Drôle d'oiseau* d'Isha) ou une page parasite
            # (« “Watch The Throne.” » chez Kanye) — un total d'album est celui
            # du disque (2026-11-20 : 13 lignes `albums` ambiguës sinon).
            disques = {pid for pid in p if _fiches_du_projet(conn, pid) > 1}
            if len(disques) == 1:
                return disques.pop()
        if len(p) == 1:
            return p.pop()
    return None


def _fiches_du_projet(conn, projet_id: int) -> int:
    return conn.execute(
        text(
            "SELECT COUNT(DISTINCT rt.track_id) FROM release_tracks rt "
            "JOIN releases r ON r.id = rt.release_id WHERE r.projet_id = :p"
        ),
        {"p": projet_id},
    ).scalar()


# ── Streams (e68) ─────────────────────────────────────────────────────────────


def _fusion_ids(ancien: str | None, nouveau: str | None) -> str | None:
    vus: dict[str, None] = {}
    for ids in (ancien, nouveau):
        for i in (ids or "").split(","):
            if i.strip():
                vus.setdefault(i.strip(), None)
    return ",".join(vus) or None


def poser_streams_spotify(
    conn,
    projet_id: int,
    *,
    streams: int | None,
    daily_streams: int | None,
    spotify_album_ids: str | None,
    updated_at,
    source: str,
    editions_json: str | None = None,
) -> None:
    """Le total Spotify du disque, aux arbitrages d'`upsert_album` : un total
    Kworb n'écrase jamais un total `spotify_web` (Kworb ne somme que les
    morceaux de l'artiste), un total déduit des `fiches` si (il n'est calculé que
    quand l'autre est impossible, `totaux_spotify_deduits`) ; les ID d'édition fusionnent toujours ; un
    quotidien absent n'efface pas celui de Kworb. Le total de CHAQUE édition
    (`editions_json`, {ID d'album Spotify: total}) va sur l'édition."""
    ex = conn.execute(
        text("SELECT spotify_streams_source, spotify_album_ids FROM projets WHERE id = :p"),
        {"p": projet_id},
    ).first()
    if ex is None:
        return
    quand = updated_at or datetime.now()
    valeurs = {"spotify_album_ids": _fusion_ids(ex[1], spotify_album_ids)}
    if not (ex[0] == "spotify_web" and source not in ("spotify_web", "fiches")):
        valeurs.update(
            spotify_streams=streams, spotify_streams_updated=quand, spotify_streams_source=source
        )
        if daily_streams is not None:
            valeurs["spotify_daily_streams"] = daily_streams
    conn.execute(
        text("UPDATE projets SET " + ", ".join(f"{c} = :{c}" for c in valeurs) + " WHERE id = :p"),
        {**valeurs, "p": projet_id},
    )
    if not editions_json or source != "spotify_web":
        return
    try:
        par_edition = json.loads(editions_json)
    except ValueError:
        return
    for album_id, total in (par_edition or {}).items():
        conn.execute(
            text(
                "UPDATE releases SET spotify_streams = :s, spotify_streams_updated = :q "
                "WHERE projet_id = :p AND id IN (SELECT release_id FROM release_identifiers "
                "WHERE source = 'spotify_web' AND external_id = :i)"
            ),
            {"s": total, "q": quand, "p": projet_id, "i": str(album_id)},
        )


def poser_streams_ytm(
    conn, projet_id: int, streams: int | None, updated_at=None, *, titre: str | None = None
) -> None:
    """Le total YouTube Music d'un album, rangé sur l'ÉDITION que nomme le titre
    (`cle_album`) ; le projet SOMME ses éditions, une fois par titre. Ce total
    est celui des FICHES dont l'album Genius porte ce titre
    (`streams_calculator.totaux_albums_ytm` : chaque fiche, ses vidéos
    dédoublonnées, n'a qu'un album) : deux titres d'un même projet sont deux
    ensembles de fiches disjoints, leur somme ne compte rien deux fois — et
    garder le dernier écrit faisait osciller le total (163 projets à plusieurs
    totaux, mesuré le 2026-11-20)."""
    quand = updated_at or datetime.now()
    if titre:
        cle = cle_album(titre)
        for rid, t in conn.execute(
            text("SELECT id, title FROM releases WHERE projet_id = :p"), {"p": projet_id}
        ).all():
            if cle_album(t) == cle:
                conn.execute(
                    text(
                        "UPDATE releases SET ytm_streams = :s, ytm_streams_updated = :q "
                        "WHERE id = :r"
                    ),
                    {"s": streams, "q": quand, "r": rid},
                )
    if not sommer_ytm(conn, projet_id):
        conn.execute(
            text("UPDATE projets SET ytm_streams = :s, ytm_streams_updated = :q WHERE id = :p"),
            {"s": streams, "q": quand, "p": projet_id},
        )


def sommer_ytm(conn, projet_id: int, *, au_moins: bool = False) -> bool:
    """Le total YTM du projet : la somme de ses éditions, une fois par titre. Faux
    si aucune édition n'a le sien (le total en place reste). `au_moins` : une
    somme plus petite que le total en place ne l'écrase pas."""
    par_titre: dict[str, tuple[int, object]] = {}
    for t, n, q in conn.execute(
        text(
            "SELECT title, ytm_streams, ytm_streams_updated FROM releases WHERE projet_id = :p "
            "AND ytm_streams IS NOT NULL ORDER BY ytm_streams_updated, id"
        ),
        {"p": projet_id},
    ).all():
        par_titre[cle_album(t)] = (n, q)  # le plus récent par titre
    if not par_titre:
        return False
    conn.execute(
        text(
            "UPDATE projets SET ytm_streams = :s, ytm_streams_updated = :q WHERE id = :p"
            + (" AND COALESCE(ytm_streams, 0) < :s" if au_moins else "")
        ),
        {
            "s": sum(n for n, _ in par_titre.values()),
            "q": max((q for _, q in par_titre.values() if q), default=datetime.now()),
            "p": projet_id,
        },
    )
    return True


# ── Décisions humaines : « même projet ? » (panneau, 2026-11-20) ─────────────

#: Nature de la décision dans `acceptations` : deux éditions dites du même
#: projet par l'humain. Valeur : les `identity_key` des deux éditions, triées et
#: jointes par « | » (stables d'une base à l'autre, contrairement aux ID).
NATURE_MEME_PROJET = "projet"


#: Type d'une édition du projet, décidé par l'humain (`acceptations`, valeur :
#: l'`identity_key` de l'édition) : un second disque est un point à lui dans la
#: Timeline du studio ; toute autre édition ajoutée est un « bonus »
#: (décision utilisateur 2026-11-25).
NATURE_SECOND_DISQUE = "second_disque"


def seconds_disques(conn, artist_id: int) -> set[int]:
    """Les éditions (`releases.id`) que l'humain dit être un second disque."""
    cles = _cles_editions(conn, artist_id)
    return {
        cles[v]
        for (v,) in conn.execute(
            text("SELECT valeur FROM acceptations WHERE nature = :n AND artiste = :a"),
            {"n": NATURE_SECOND_DISQUE, "a": _nom_artiste(conn, artist_id)},
        )
        if v in cles
    }


def poser_second_disque(conn, artist_id: int, release_id: int, oui: bool = True) -> bool:
    """Type une édition « second disque » (ou l'oublie). Rend True si ça change."""
    ligne = conn.execute(
        text("SELECT identity_key FROM releases WHERE id = :r AND artist_id = :a"),
        {"r": release_id, "a": artist_id},
    ).first()
    if ligne is None:
        raise LookupError(f"édition {release_id} introuvable chez l'artiste {artist_id}")
    nom, valeur = _nom_artiste(conn, artist_id), ligne[0]
    if not oui:
        return bool(
            conn.execute(
                text("DELETE FROM acceptations WHERE nature = :n AND artiste = :a AND valeur = :v"),
                {"n": NATURE_SECOND_DISQUE, "a": nom, "v": valeur},
            ).rowcount
        )
    return bool(
        conn.execute(
            text(
                "INSERT OR IGNORE INTO acceptations (cle_fiche, artiste, titre, nature, valeur, "
                "decide_le) VALUES (:cf, :a, :t, :n, :v, :q)"
            ),
            {
                "cf": f"second_disque:{valeur}",
                "a": nom,
                "t": valeur,
                "n": NATURE_SECOND_DISQUE,
                "v": valeur,
                "q": datetime.now().isoformat(timespec="seconds"),
            },
        ).rowcount
    )


def _nom_artiste(conn, artist_id: int) -> str | None:
    return conn.execute(text("SELECT name FROM artists WHERE id = :a"), {"a": artist_id}).scalar()


def _cles_editions(conn, artist_id: int) -> dict[str, int]:
    return {
        k: rid
        for rid, k in conn.execute(
            text("SELECT id, identity_key FROM releases WHERE artist_id = :a"), {"a": artist_id}
        )
    }


def reunies_a_la_main(conn, artist_id: int) -> frozenset[frozenset[int]]:
    """Les paires d'éditions que l'humain a dites du même projet."""
    nom = _nom_artiste(conn, artist_id)
    if not nom:
        return frozenset()
    cles = _cles_editions(conn, artist_id)
    paires = set()
    for (valeur,) in conn.execute(
        text("SELECT valeur FROM acceptations WHERE nature = :n AND artiste = :a"),
        {"n": NATURE_MEME_PROJET, "a": nom},
    ):
        a, _, b = (valeur or "").partition("|")
        if a in cles and b in cles:
            paires.add(frozenset((cles[a], cles[b])))
    return frozenset(paires)


def _valeurs_de_paires(conn, release_ids) -> list[tuple[str, str]]:
    ids = sorted(set(release_ids))
    cles = dict(
        conn.execute(
            text(
                "SELECT id, identity_key FROM releases WHERE id IN ("
                + ",".join(str(int(i)) for i in ids)
                + ")"
            )
        ).all()
    )
    # Une chaîne suffit à tout réunir : la première édition avec chacune des autres.
    return [
        (f"{min(cles[ids[0]], cles[i])}|{max(cles[ids[0]], cles[i])}", cles[i]) for i in ids[1:]
    ]


def memoriser_meme_projet(conn, artist_id: int, release_ids) -> BilanProjets:
    """L'humain dit ces éditions du même projet : la décision est gardée
    (`acceptations`, nature `projet`) puis les projets se refont."""
    nom = _nom_artiste(conn, artist_id)
    for valeur, cle in _valeurs_de_paires(conn, release_ids):
        conn.execute(
            text(
                "INSERT OR IGNORE INTO acceptations (cle_fiche, artiste, titre, nature, valeur, "
                "decide_le) VALUES (:cf, :a, :t, :n, :v, :q)"
            ),
            {
                "cf": f"projet:{valeur}",
                "a": nom,
                "t": cle,
                "n": NATURE_MEME_PROJET,
                "v": valeur,
                "q": datetime.now().isoformat(timespec="seconds"),
            },
        )
    return regrouper_en_base(conn, artist_id)


def oublier_meme_projet(conn, artist_id: int, release_ids) -> BilanProjets:
    """Rétablit : la décision « même projet » est retirée, les règles reprennent."""
    nom = _nom_artiste(conn, artist_id)
    for valeur, _ in _valeurs_de_paires(conn, release_ids):
        conn.execute(
            text("DELETE FROM acceptations WHERE nature = :n AND artiste = :a AND valeur = :v"),
            {"n": NATURE_MEME_PROJET, "a": nom, "v": valeur},
        )
    return regrouper_en_base(conn, artist_id)


def cas_de_projets(conn, artist_id: int) -> list[dict]:
    """Les cas « même projet ? » de l'artiste, lisibles par le panneau :
    `[{editions: [{release_id, titre, cle, fiches, date}], motif}]`."""
    editions = _editions(conn, artist_id)
    regroupement = regrouper(
        editions,
        reunies_a_la_main(conn, artist_id) | reunies_des_apparitions(conn, artist_id, editions),
    )
    infos = {
        rid: (titre, cle, str(date)[:10] if date else None)
        for rid, titre, cle, date in conn.execute(
            text("SELECT id, title, identity_key, release_date FROM releases WHERE artist_id = :a"),
            {"a": artist_id},
        )
    }
    par_id = {e.id: e for e in editions}
    return [
        {
            "editions": [
                {
                    "release_id": i,
                    "titre": infos[i][0],
                    "cle": infos[i][1],
                    "date": infos[i][2],
                    "fiches": len(par_id[i].pistes),
                }
                for i in c.editions
            ],
            "motif": c.motif,
        }
        for c in cas_a_trancher(editions, regroupement)
    ]
