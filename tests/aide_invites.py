"""Aide des tests : les invités d'une fiche sont des crédits, pas un champ."""

from src.models.track import Credit, CreditRole


def feats(noms: str | None) -> list[Credit]:
    """« Alpha, Beta » → leurs crédits « Featured Artist »."""
    return [
        Credit(nom.strip(), CreditRole.FEATURED, source="genius")
        for nom in (noms or "").split(",")
        if nom.strip()
    ]
