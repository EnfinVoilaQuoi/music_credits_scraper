"""La date d'une PARUTION que deux témoins démentent.

Une parution garde la plus ancienne date vue ; avant le 2026-11-26, celle d'un
MORCEAU la vieillissait (Flynt *J'éclaire ma ville* : 2005 au lieu de 2007).
Aucun écrivain ne remplaçait cette date. Module PUR."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection
from datetime import date

from src.utils.dates import completer, la_plus_ancienne

#: Au-delà, deux dates de la même année ne disent pas la même sortie (*Idlewild* :
#: avril chez Genius, août chez Deezer).
ECART_DES_TEMOINS_JOURS = 45

#: Une date d'album à moins de ça du témoin est la même sortie (fuseau, vendredi).
MEME_SORTIE_JOURS = 7

#: Fiches qu'il faut au disque pour que leur date commune appuie Deezer seul.
FICHES_MIN_APPUI = 4


#: Deezer date une piste du jour où le label l'a REMISE en ligne ; l'album garde sa date.
#: Au-delà d'un an, la piste d'un disque ne lui est pas postérieure.
REMISE_EN_LIGNE_JOURS = 365
#: … sauf sur une réédition, qui ajoute des pistes neuves à la date du disque d'origine
#: (« The Marshall Mathers LP (25th Anniversary) », 2000, et ses lives de 2025).
_REEDITION = re.compile(
    r"\b(anniversar\w*|anniversaire|expanded|deluxe|reissue|remaster\w*|r[ée]{1,2}dition|bonus)\b",
    re.I,
)


def _jours(a: str, b: str) -> int:
    """`a` - `b`, en jours."""
    return (date.fromisoformat(completer(a) or a) - date.fromisoformat(completer(b) or b)).days


def memes_jours(a: str, b: str) -> bool:
    """Deux dates d'une même sortie, à `ECART_DES_TEMOINS_JOURS` près."""
    return abs(_jours(a, b)) <= ECART_DES_TEMOINS_JOURS


def _date_commune(fiches: Collection[str]) -> str | None:
    """La date qu'au moins la moitié des fiches du disque portent."""
    if len(fiches) < FICHES_MIN_APPUI:
        return None
    jour, n = Counter(fiches).most_common(1)[0]
    return jour if n * 2 >= len(fiches) else None


def date_d_album(
    parution: str | None, genius: str | None, deezer: str | None, fiches: Collection[str]
) -> str | None:
    """La date d'album à poser quand la parution porte celle d'une de ses
    PISTES (un single paru avant le disque), ou None (décision utilisateur
    2026-12-22). `fiches` : la date de chaque fiche du disque.

    Genius date l'album plus tard : il fait foi, ou Deezer s'il est plus tôt que
    lui (sauf un 1er janvier de la même année : une année seule). Deezer seul
    peut dater une arrivée tardive : il lui faut la date d'au moins la moitié
    des fiches. Quand cette moitié porte la date de la parution, c'est le
    témoin qui date une réédition : rien. Un témoin imprécis (année seule, ou
    1er janvier chez Genius) ne dit rien."""
    fiches = [f[:10] for f in fiches if f]
    genius, deezer = (d if d and len(d) == 10 else None for d in (genius, deezer))
    if genius and genius.endswith("-01-01"):
        genius = None
    if not parution or parution[:10] not in fiches or not (genius or deezer):
        return None
    parution, commune = parution[:10], _date_commune(fiches)
    if commune == parution:
        return None
    if genius:
        annee_seule = deezer and deezer[:4] == genius[:4] and deezer.endswith("-01-01")
        juste = genius if not deezer or annee_seule else min(genius, deezer)
    elif (
        commune
        and abs(_jours(commune, deezer)) <= MEME_SORTIE_JOURS
        # Plus d'un an après : une mise en ligne, et la date des pistes en vient aussi
        # (NTM *Come Again 2 - Le Retour*, 1996, sur Deezer en 2008).
        and _jours(deezer, parution) <= REMISE_EN_LIGNE_JOURS
    ):
        juste = deezer
    else:
        return None
    return juste if _jours(juste, parution) > MEME_SORTIE_JOURS else None


#: Une réédition sort au moins six mois après le disque (`REEDITION_MIN_DAYS` du studio).
REEDITION_JOURS = 180
#: Un fuseau ou une veille de vendredi : la même date.
MEME_JOUR_JOURS = 2
#: Titres ajoutés qu'il faut à une réédition pour que leur date la dise.
AJOUTS_MIN = 2


def _commune_precise(fiches: Collection[str], minimum: int) -> str | None:
    """La date qu'au moins la moitié de `fiches` (`minimum` au moins) portent, au jour."""
    if len(fiches) < minimum:
        return None
    jour, n = Counter(fiches).most_common(1)[0]
    return jour if n * 2 >= len(fiches) and not jour.endswith("-01-01") else None


def date_confirmee(
    parution: str | None,
    genius: str | None,
    deezer: str | None,
    fiches: Collection[str],
    ajouts: Collection[str] = (),
    hors_deezer: Collection[str] = (),
) -> str | None:
    """La date d'album que Genius ou Deezer donne ET que les pistes confirment, quand la
    parution porte une date plus ancienne ; None sinon (décision utilisateur 2026-12-27).

    Une parution garde la plus ancienne date vue : un single, un 1er janvier par défaut,
    ou l'original quand c'est une réédition l'ont vieillie. Aucun des deux témoins ne
    suffit seul (Deezer date une arrivée tardive, une piste a la date de son single) ;
    à `MEME_SORTIE_JOURS` près l'un de l'autre, ils se prouvent. Sauf quand la date des
    pistes vient ELLE AUSSI de Deezer : au-delà d'un an, il faut qu'une autre source la
    dise (`hors_deezer` : NTM *Live*, 1995, mis en ligne en 2009). `ajouts` : les dates des
    titres que cette édition ajoute à l'original (*Bitume Caviar (vol.1)*, 2023 pour sa
    réédition de décembre 2024) ; l'original garde la sienne, Deezer y suffit. On ne
    vieillit jamais une parution."""
    if not parution:
        return None
    parution = parution[:10]
    genius, deezer = (
        d if d and len(d) == 10 and not d.endswith("-01-01") else None for d in (genius, deezer)
    )
    commune = _commune_precise([f[:10] for f in fiches if f], FICHES_MIN_APPUI)
    neuve = _commune_precise([f[:10] for f in ajouts if f], AJOUTS_MIN)
    autre_source = _commune_precise([f[:10] for f in hors_deezer if f], FICHES_MIN_APPUI)
    for pistes, ecart in ((neuve, REEDITION_JOURS), (commune, MEME_JOUR_JOURS)):
        if pistes is None or _jours(pistes, parution) <= ecart:
            continue
        tardive = pistes is commune and _jours(pistes, parution) > REMISE_EN_LIGNE_JOURS
        temoins = (genius, None if tardive and autre_source != pistes else deezer)
        proches = [d for d in temoins if d and abs(_jours(d, pistes)) <= MEME_SORTIE_JOURS]
        juste = pistes if pistes in proches else min(proches, default=parution)
        if _jours(juste, parution) > MEME_JOUR_JOURS:
            return juste
    return None


def date_portee_par_genius(
    parution: str | None,
    genius: str | None,
    deezer: str | None,
    fiches: Collection[str],
    hors_deezer: Collection[str],
    titre: str = "",
) -> str | None:
    """La date qu'au moins la moitié des pages Genius des pistes portent au jour, quand la
    parution en porte une plus ancienne ; None sinon (décision utilisateur 2026-12-29).

    Vérifiée contre Wikipedia et MusicBrainz sur les 88 disques que les catalogues ne
    départageaient pas : les dates de pistes venues de Genius sont celles du disque, celles
    que Deezer est seul à donner une mise en ligne (NTM *Live*, 1995 / 2009). Au doute,
    rien : l'album Genius d'une autre année (Demi Portion *8 titres et demi*, 2007, pistes
    de 2009), ou une réédition que Deezer date plus tard que ses pistes."""
    dates = [f[:10] for f in hors_deezer if f]
    commune = _commune_precise(dates, FICHES_MIN_APPUI)
    if not parution or commune is None or len(commune) != 10:
        return None
    if dates.count(commune) * 2 < len(fiches) or _jours(commune, parution) <= MEME_SORTIE_JOURS:
        return None
    if genius and len(genius) < 10 or (genius or "").endswith("-01-01"):
        # Un album daté à l'année ou au mois : d'accord avec les pistes, ou rien ; et une
        # année seule ne départage pas deux années.
        mois = "" if genius.endswith("-01-01") else genius
        if not commune.startswith(mois or genius[:4]):
            return None
        if len(mois) <= 4 and parution[:4] != commune[:4]:
            return None
    elif genius and abs(_jours(genius, commune)) > MEME_SORTIE_JOURS:
        return None
    if deezer and not deezer.endswith("-01-01"):
        if _REEDITION.search(titre) and _jours(deezer, commune) > ECART_DES_TEMOINS_JOURS:
            return None
        if deezer[:4] == commune[:4] and _jours(commune, deezer) > MEME_SORTIE_JOURS:
            return None
    return commune


def date_de_parution_retenue(nouvelle, connue) -> str | None:
    """La plus ancienne des deux (`la_plus_ancienne`), sauf un 1er janvier face à un jour de
    la même année : c'est une année seule, que Deezer reposait à chaque passage (*Thank Me
    Later*, 2010-01-01 pour 2010-06-15)."""
    dates = [completer(d) for d in (nouvelle, connue)]
    if all(dates) and dates[0][:4] == dates[1][:4]:
        precises = [d for d in dates if not d.endswith("-01-01")]
        if len(precises) == 1:
            return precises[0]
    return la_plus_ancienne(nouvelle, connue)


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


def date_de_piste_deezer(piste: str | None, album: str | None, titre_album: str) -> str | None:
    """La date de sortie que la page Deezer d'une piste prouve. *Sales Gones* d'Anton Serra
    est de 2012 : dix de ses pistes disaient 2022, jour de leur remise en ligne
    (134 fiches sans date Genius, 2026-12-26)."""
    if not piste or not album or _REEDITION.search(titre_album or ""):
        return piste
    return album if _jours(piste, album) > REMISE_EN_LIGNE_JOURS else piste
