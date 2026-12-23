"""Échecs mal classés, et valeurs héritées qui n'ont plus de source."""

from __future__ import annotations

import collections
from types import SimpleNamespace

from src.observability.issues import requalification_du_message
from src.services.familles_audit.modele import Cas, _champ, _credits_par_fiche, _lib
from src.services.panneau.modele import INFORMATION


def echecs(c, pistes, desactivees: set[int] = frozenset()) -> list[Cas]:
    # Une page désactivée n'est relue par aucun run : son échec suivi ne se
    # solderait jamais, et `echec_perpetuel` la montrerait à vie (2026-11-26 : 22
    # échecs LRCLIB de pages désactivées d'Eminem, restés après leur run ciblé).
    ids = {t["id"]: t for t in pistes if t["id"] not in desactivees}
    cas, vus = [], set()
    for r in c.execute(
        "SELECT DISTINCT track_id, source_key, issue, status_code, message "
        "FROM source_track_failures WHERE issue = 'crash'"
    ):
        t = ids.get(r["track_id"])
        msg = r["message"] or ""
        if (r["track_id"], r["source_key"]) in vus:
            continue
        # Le référentiel de la requalification (`requalifier_anciens_echecs`) :
        # est mal classé ce qu'elle requalifierait, rien d'autre.
        if t is not None and requalification_du_message(
            msg, source=r["source_key"], statut=r["status_code"], issue=r["issue"]
        ):
            vus.add((r["track_id"], r["source_key"]))
            cas.append(
                Cas(
                    "echec_mal_classe",
                    t["artiste"],
                    [t["id"]],
                    f"{_lib(t)} {r['source_key']} crash : {msg[:60] or '(vide)'}",
                )
            )
    # Un échec suivi qui revient à CHAQUE run n'est plus une panne : c'est le
    # client qui ne sait pas lire la réponse. Un cas par (source, nature) —
    # 2026-11-26 : 270 recherches Spotify en « timeout » depuis le 15/10 (le
    # « / » des titres coupait l'adresse) et 8 détails Genius refusés comptés
    # « injoignables », que rien ne montrait.
    par: dict[tuple, list] = collections.defaultdict(list)
    for r in c.execute(
        "SELECT track_id, source_key, flow, issue, n_echecs, message "
        "FROM source_track_failures WHERE n_echecs >= :n ORDER BY track_id",
        {"n": ECHECS_PERPETUELS},
    ):
        if r["track_id"] in ids:
            par[(r["source_key"], r["flow"], r["issue"])].append(r)
    for (source, flux, issue), lignes in sorted(par.items()):
        pire = max(lignes, key=lambda r: r["n_echecs"])
        t = ids[pire["track_id"]]
        cas.append(
            Cas(
                "echec_perpetuel",
                t["artiste"],
                sorted(r["track_id"] for r in lignes),
                f"{source} ({flux}) {issue} : {len(lignes)} fiche(s) à ≥ {ECHECS_PERPETUELS} "
                f"échecs, jusqu'à {pire['n_echecs']} ({_lib(t)} "
                f"{(pire['message'] or '(vide)')[:50]})",
            )
        )
    return cas


#: Nombre d'échecs suivis sans réponse à partir duquel une source est tenue
#: pour défaillante sur la fiche (`echec_perpetuel`).
ECHECS_PERPETUELS = 3


def heritages_perimes(c, pistes) -> list[tuple]:
    """Les fiches de `pistes` à crédits HÉRITÉS (`source = 'heritage'`), avec
    l'original que l'héritage d'aujourd'hui leur trouve et ce qu'il ne
    poserait plus : `(fiche, socle | None, crédits hérités, périmés)`, où
    `périmés` = `(nom, rôle, motif)` (`version_heritage.heritage_sans_source`).
    `socle` None (original absent ou ambigu) : seul un rôle que la famille de
    la fiche ne transmet pas est jugé — la production héritée d'une REPRISE
    (Kid Cudi, huit « Heartless », 2026-11-10) ; le reste, rien ne dit d'où il
    vient. Partagé par l'audit et le rattrapage (`scripts/recalculer_heritage.py`)."""
    from src.utils.version_heritage import ROLE_NON_TRANSMIS, IndexSocles, socle_de_version
    from src.utils.version_heritage import heritage_sans_source as juger

    ids = {t["id"]: t for t in pistes}
    herites = _credits_par_fiche(c, ids, "WHERE source = 'heritage'")
    if not herites:
        return []
    fiches = collections.defaultdict(list)
    for t in pistes:
        fiches[t["artist_id"]].append(
            SimpleNamespace(
                id=t["id"],
                title=t["title"],
                secondary_role=t["secondary_role"],
                genius_url=t["genius_url"],
                relationships=t["relationships"],
            )
        )
    index = {a: IndexSocles(f) for a, f in fiches.items()}
    par_id = {f.id: f for liste in fiches.values() for f in liste}
    socles = {}
    for tid in herites:
        t = ids[tid]
        version = par_id[tid]
        socles[tid] = socle_de_version(version, fiches[t["artist_id"]], index[t["artist_id"]])
    du_socle = _credits_par_fiche(c, {s.id for s in socles.values() if s is not None})
    rendus = []
    for tid, credits in herites.items():
        t, socle = ids[tid], socles[tid]
        relations = _champ(t, "relationships")
        herites_de = [(x["name"], x["role"]) for x in credits]
        if socle is None:
            perimes = [
                p
                for p in juger(t["title"], herites_de, [], relations=relations)
                if p[2] == ROLE_NON_TRANSMIS
            ]
        else:
            perimes = juger(
                t["title"],
                herites_de,
                [(x["name"], x["role"], x["source"]) for x in du_socle.get(socle.id, [])],
                relations=relations,
            )
        rendus.append((t, socle, credits, perimes))
    return rendus


def heritage_sans_source(c, pistes) -> list[Cas]:
    """Des crédits HÉRITÉS (`source = 'heritage'`) que l'héritage d'aujourd'hui
    ne poserait plus (`version_heritage.heritage_sans_source`) : INVARIANT
    depuis le 2026-11-10 — l'héritage se recalcule à chaque passage
    (`versions.heriter_versions`), ce qui reste est un défaut d'écriture
    (« Stand United (Acapella) » et sa production, « Fugitif (Instrumental) »
    et le « IAM » producteur que l'original ne porte plus ; 37 crédits avant
    le recalcul). Une REPRISE (relation `cover_of`) n'hérite jamais de la
    production : jugée même sans original unique. Le reste d'une version dont
    l'original n'est plus UNIQUE (huit « Heartless » chez Kid Cudi) ou plus
    retrouvé : rien ne dit d'où viennent ses crédits, rien ne part — famille
    `heritage_sans_original`, pour information (35 crédits le 2026-11-10)."""
    cas = []
    for t, socle, credits, perimes in heritages_perimes(c, pistes):
        tid = t["id"]
        if socle is None:
            if perimes:
                detail = ", ".join(f"{n} {r}" for n, r, _m in perimes[:4])
                cas.append(
                    Cas(
                        "heritage_sans_source",
                        t["artiste"],
                        [tid],
                        f"{_lib(t)} : {len(perimes)} crédit(s) hérité(s) que sa "
                        f"famille ne transmet pas — {detail}",
                    )
                )
            else:
                cas.append(
                    Cas(
                        "heritage_sans_original",
                        t["artiste"],
                        [tid],
                        f"{_lib(t)} : {len(credits)} crédit(s) hérité(s), original "
                        "introuvable ou ambigu",
                        INFORMATION,
                    )
                )
            continue
        if perimes:
            detail = ", ".join(f"{n} {r} ({m})" for n, r, m in perimes[:4])
            cas.append(
                Cas(
                    "heritage_sans_source",
                    t["artiste"],
                    [tid, socle.id],
                    f"{_lib(t)} hérité de #{socle.id} : {len(perimes)} crédit(s) sans "
                    f"source — {detail}",
                )
            )
    return cas
