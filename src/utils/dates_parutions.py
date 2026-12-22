"""La date d'une PARUTION que deux témoins démentent.

Une parution garde la plus ancienne date vue ; avant le 2026-11-26, celle d'un
MORCEAU la vieillissait (Flynt *J'éclaire ma ville* : 2005 au lieu de 2007).
Aucun écrivain ne remplaçait cette date. Module PUR."""

from __future__ import annotations

from datetime import date

from src.utils.dates import completer

#: Au-delà, deux dates de la même année ne disent pas la même sortie (*Idlewild* :
#: avril chez Genius, août chez Deezer).
ECART_DES_TEMOINS_JOURS = 45


def date_juste(parution: str, genius: str | None, deezer: str | None, fiches: str) -> str | None:
    """La date à poser, ou None si rien ne prouve que `parution` est fausse.

    Il faut que l'album Genius ET l'album Deezer soient datés d'une année
    postérieure, et qu'aucune fiche du disque (`fiches`, la plus ancienne) ne soit
    de l'année de la parution ou d'avant. La plus ancienne des deux dates gagne :
    Deezer sert souvent celle d'une réédition. Un seul témoin ne suffit pas (un
    vieux disque arrivé tard sur Deezer : NTM *Live*, 1995 / 2009). À l'humain
    aussi : une fiche de plus d'un an avant la date trouvée (*Galaxie*, 1994 /
    2009)."""
    if not (parution and genius and deezer and fiches):
        return None
    annee = parution[:4]
    if min(genius[:4], deezer[:4], fiches[:4]) <= annee:
        return None
    g, d = completer(genius) or genius, completer(deezer) or deezer
    juste = min(g, d)
    if g[:4] == d[:4]:
        # Un 1er janvier veut dire « année seule » : l'autre date est plus précise.
        precises = [x for x in (g, d) if not x.endswith("-01-01")]
        if len(precises) == 1:
            juste = precises[0]
        elif abs((date.fromisoformat(g) - date.fromisoformat(d)).days) > ECART_DES_TEMOINS_JOURS:
            return None
    return juste if int(juste[:4]) - int(fiches[:4]) <= 1 else None
