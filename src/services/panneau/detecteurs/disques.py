"""💿 Hors du disque, et éditions que les règles des projets ne réunissent pas."""

from __future__ import annotations


def hors_du_disque(track, ctx):
    """Une fiche rangée sur un disque dont la liste Deezer ne la contient ni
    par identifiant, ni par ISRC, ni par titre, et dont la piste Deezer, lue par
    son ID, est sur un AUTRE disque (`utils.appartenance_disque`,
    `ctx.hors_disque`) : « Tulum, México » rangé par sa page Genius dans M.A.N
    (2026-11-03). Versé de l'audit le 2026-11-11 : la suspicion n'avait ni
    action ni mémoire. À l'humain — une édition physique peut la contenir, ce
    que dit souvent la page Genius : « 💿 Sortir du disque » délie et retient le
    retrait (refus `parution`), « ✓ Normal » retient qu'elle y est. Le témoin
    Apple (liste iTunes du code-barres) est indépendant de Deezer."""
    x = ctx.hors_disque.get(track.id)
    if x is None:
        return None
    from src.utils.corrections_fiches import cle_parution

    return (
        f"rangée sur « {x['parution']} », absente de sa liste Deezer "
        f"({x['pistes_deezer']} pistes) ; sa piste Deezer est sur « {x['album_deezer']} » "
        f"— {x['apple']} : la sortir du disque ?",
        {
            "release_id": x["release_id"],
            "parution": x["parution"],
            "album_deezer": x["album_deezer"],
            "remplacement": x["remplacement"],
            "apple": x["apple"],
            "empreinte": f"r{cle_parution(x['parution'])}",
        },
    )


def meme_projet(ctx):
    """Deux éditions (ou plus) que les règles des projets (`utils/projets_disques`,
    e67) ne réunissent ni ne séparent avec assurance : une édition qui en
    cumule d'autres (« Abysses & Ivresse des profondeurs »), un même nom de
    disque à moins de 80 % de fiches communes, deux noms différents à 80 % et
    plus (doublons d'édition, « HHHH » / « HHHH² »). Décision utilisateur
    2026-11-20 : au panneau. « 💽 Même projet » réunit et retient la décision
    (`acceptations`, nature `projet`) ; « ✓ Normal » les laisse séparées. Une
    SUITE qui reprend les précédentes est un autre projet et n'arrive pas ici."""
    cas = []
    for c in ctx.projets_a_trancher:
        eds = c["editions"]
        noms = " / ".join(
            f"« {e['titre']} » ({e['fiches']} fiches, {e['date'] or '?'})" for e in eds
        )
        cas.append(
            (
                " / ".join(e["titre"] for e in eds),
                f"{noms} — {c['motif']}",
                {
                    "release_ids": [e["release_id"] for e in eds],
                    "titres": [e["titre"] for e in eds],
                    "empreinte": "p" + "|".join(sorted(e["cle"] for e in eds)),
                },
            )
        )
    return cas
