"""Ce que rend une règle du panneau (`Arbitrage`), et les seuils communs aux familles."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

#: Écart au-delà duquel deux durées ne sont plus celles du même FICHIER. Plus
#: serré que le vote, où deux catalogues s'accordent à `vote_durees.TOLERANCE_S`.
ECART_FICHIER_S = 2


#: Écart minimal pour une action DESTRUCTIVE (retirer un ID, délier, retirer
#: SongBPM) : au-dessous, deux éditions du même enregistrement diffèrent encore
#: (6 s mesurés le 2026-09-29) — le vote dit « autre fichier », pas « autre
#: enregistrement ».
ECART_VERSION_S = 10


@dataclass(frozen=True)
class Arbitrage:
    #: Ce qui est tranché, en clair (« la durée Deezer est fausse : délier »).
    sens: str
    #: Le code d'action qui l'appliquerait (`revue_actions`), « normal » pour
    #: un « ✓ Normal » (aucune donnée ne change), "" si aucune n'existe encore.
    action: str
    raison: str
    #: La fiche que la règle DÉSIGNE, pour un rattachement : le correcteur la
    #: prend telle quelle au lieu de la rechercher dans un autre ordre
    #: (« Interlude 2 » rattachée à « Interlude », 2026-12-22).
    cible_id: int | None = None


#: Une règle a jugé que le cas reste à l'HUMAIN, et arrête la chaîne. None veut
#: dire « pas ma règle » : la suivante juge alors sans la garde (2026-12-22).
A_L_HUMAIN = Arbitrage("laissé à l'humain", "", "")


@dataclass(frozen=True)
class Politique:
    code: str
    detecteurs: tuple[str, ...]
    libelle: str
    juger: Callable


#: Familles de version dont le libellé n'est jamais une mention de support :
#: à la durée du socle, c'est quand même une autre prise (règle C, décision
#: utilisateur 2026-11-19 — un live, une session « A COLORS SHOW » ou
#: « Deezer Sessions », un acoustique, un instrumental, un a cappella). Un
#: « (Remix) », un « (Edit Version) », une « Version Longue » à la durée du
#: socle restent à l'humain : souvent l'original mal étiqueté.
FAMILLES_JAMAIS_MENTION_DE_SUPPORT = frozenset({"instrumental", "a_cappella", "performance"})
