"""L'ID Genius de la personne d'un crédit, lu sur la page de SA fiche (e74).

Juge du rattrapage hors ligne `scripts/poser_ids_genius_credits.py` : les
crédits écrits avant e74 n'ont que leur nom. Le détail `GET /songs/{id}` de la
page de la fiche (gardé au brut) crédite chaque personne avec son ID ; un crédit
le reçoit si la page nomme, AU MÊME RÔLE, une seule personne sous ce nom :

1. le nom exact (le nom de la ligne ou la graphie d'une de ses sources) ;
2. sinon la même clé de lettres (`credit_normalize.cle_de_doublon` sans
   décision humaine : « Lucci » d'une chaîne Topic = « Lucci’ (FRA) » de la
   page), le juge qui fond déjà les graphies d'un même morceau.

Deux ID au même nom et au même rôle : AMBIGU, rien n'est posé. Aucun : rien
(une personne sans page Genius n'a pas d'ID). PUR.
"""

from __future__ import annotations

from src.models.track import CreditRole
from src.utils.credit_normalize import cle_de_lettres
from src.utils.credit_roles import map_role

#: Verdict d'un crédit que la page nomme sous plusieurs ID au même rôle.
AMBIGU = "ambigu"


def _role(credit) -> str:
    role = credit.role
    return role if isinstance(role, str) else role.value


def _meme_role(credit, libelle: str) -> bool:
    role = map_role(libelle)
    if role.value != _role(credit):
        return False
    # Un `Other` garde son libellé dans `role_detail` (même convention que le
    # scrape et l'API) : c'est lui qui dit le rôle.
    return role != CreditRole.OTHER or (credit.role_detail or "") == libelle


def id_du_credit(credit, personnes) -> int | str | None:
    """L'ID Genius de la personne de `credit` selon la page, `AMBIGU`, ou None.

    `personnes` : `[(nom, libellé, ID)]` de la page
    (`credits_genius_api.personnes_du_detail`)."""
    candidats = [(n.strip(), g) for n, lib, g in personnes if g and _meme_role(credit, lib)]
    if not candidats:
        return None
    noms = {credit.name, *(credit.nom_selon(s) for s in credit.sources)}
    ids = {g for n, g in candidats if n in noms}
    if not ids:
        cles = {cle_de_lettres(n) for n in noms} - {""}
        ids = {g for n, g in candidats if cle_de_lettres(n) in cles}
    if len(ids) > 1:
        return AMBIGU
    return next(iter(ids), None)
