"""Une source MUETTE : appelée bien des fois dans une étape, jamais une réponse.

Du 2026-12-08 au 2026-12-15, la recherche d'ID Spotify a échoué sur tous les
morceaux (liens à locale refusés par notre lecteur) et les runs sont restés
« ok » : chaque morceau était bien noté en échec, personne ne regardait le total.

Le compte se fait par VOIE (`observe(..., voie=…)`), pas seulement par source : la
recherche d'ID et les pages `/embed/` partagent la clé `spotify_embed`, et les
pages, qui répondaient, auraient caché la recherche. Module PUR.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass

from src.observability.issues import BENIGN, FAILURES, IssueKind

#: Échecs, sans une seule réponse, à partir desquels une source est dite muette.
#: Simulé le 2026-12-15 sur 2 820 étapes du suivi quotidien : 18 cas au seuil 10,
#: de vraies pannes ; 41 au seuil 5, où quelques pages lentes suffisent.
APPELS_MIN = 10


@dataclass(frozen=True)
class SourceMuette:
    source_key: str
    voie: str
    #: Nature des échecs → nombre, du plus fréquent au plus rare.
    echecs: tuple[tuple[IssueKind, int], ...]

    @property
    def n(self) -> int:
        return sum(n for _, n in self.echecs)

    def libelle(self, nom_source: str) -> str:
        nom = f"{nom_source}, {self.voie}" if self.voie else nom_source
        natures = ", ".join(f"{issue} ×{n}" for issue, n in self.echecs)
        return f"{nom} — {self.n} appels, aucune réponse ({natures})"


def sources_muettes(
    comptes: Mapping[tuple[str, str], Counter[IssueKind]], minimum: int = APPELS_MIN
) -> list[SourceMuette]:
    """Les (source, voie) sans AUCUNE réponse (donnée ou absence) et à `minimum`
    échecs au moins. Un appel évité (`skipped`) ou sans signal
    (`indeterminate`) n'est ni une réponse ni un échec."""
    muettes = []
    for (source, voie), compte in sorted(comptes.items()):
        if any(compte[k] for k in BENIGN):
            continue
        echecs = tuple((k, n) for k, n in compte.most_common() if k in FAILURES and n)
        muette = SourceMuette(source, voie, echecs)
        if muette.n >= minimum:
            muettes.append(muette)
    return muettes
