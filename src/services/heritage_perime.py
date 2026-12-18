"""Crédits HÉRITÉS que l'héritage d'aujourd'hui ne poserait plus (2026-12-18).

Le juge est celui de l'audit (`audit.heritages_perimes`, invariant
`heritage_sans_source`) ; l'écriture passe par `retirer_credits_herites` (sœurs
comprises). Une version dont l'original n'est plus unique ou plus retrouvé n'est
pas touchée : rien ne dit d'où viennent ses crédits.

Partagé par `scripts/recalculer_heritage.py` et par les scripts qui fondent ou
renomment des crédits : une fusion de graphies faite sur l'ORIGINAL laissait la
copie héritée sous l'ancienne graphie, sans source (« Marlex (2) » : 14 fiches,
2026-12-18). Ces scripts recalculent donc l'héritage après avoir écrit → garde :
`tests/test_heritage_apres_graphies.py`.
"""

from contextlib import closing


def a_retirer(db_path) -> list[tuple]:
    """`(fiche, socle, périmés)` des fiches à crédits hérités sans source."""
    from src.services import audit

    with closing(audit._connexion(db_path)) as c:
        return [
            (t, socle, perimes)
            for t, socle, _, perimes in audit.heritages_perimes(c, audit._pistes(c, None))
            if socle is not None and perimes
        ]


def retirer(data_manager, fiches) -> int:
    """Retire les crédits périmés de `fiches` (sortie de `a_retirer`). L'appelant
    a fait la sauvegarde."""
    return sum(
        data_manager.retirer_credits_herites(t["id"], [(nom, role) for nom, role, _ in perimes])
        for t, _, perimes in fiches
    )


def retirer_heritages_perimes(data_manager) -> int:
    """Recalcule l'héritage de toute la base APRÈS une écriture de crédits (fusion
    ou renommage de graphies) ; rend le nombre de lignes retirées."""
    return retirer(data_manager, a_retirer(data_manager.db_path))
