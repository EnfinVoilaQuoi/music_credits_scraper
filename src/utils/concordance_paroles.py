"""Un texte synchronisé (LRC) est-il bien celui du morceau ? — module PUR.

Mesuré le 2026-09-26 : la recherche YTM retenait le 1ᵉʳ résultat du bon ARTISTE
sans regarder le titre, et le départage par la durée ne voyait rien (la durée
de la fiche venait souvent d'une source trompée de la même façon). Résultat :
**1 146 LRC YTM faux sur 2 279 rejoués (50 %)** — *Intro (A2)* de Booba avec
le LRC de *G5 (Intro)*, *J'me retourne pas* d'A2H avec « Où est le paradis ? ».
LRCLIB aussi, beaucoup moins (66 sur 3 723 : titres courts et banals — *Sky*,
*Up*, *OK*, *Home*) ; 9 anciens LRC sans source chez Isha et PLK (*Mon dernier
mot* portait *Fin de ce monde*, 98 % de mots communs).

L'oracle : le recouvrement de MOTS avec les paroles Genius du morceau. Mots de
plus de 2 lettres, accents retirés, en-têtes « [...] » ignorés ; MAXIMUM des deux
sens, sans quoi des paroles Genius partielles (un extrait) face à un LRC complet
paraîtraient étrangères (*Wolves (BOOTS Reference)*). Seuils calibrés sur la
base : témoin LRCLIB à 95 % ≥ 0,8 ; sous 0,4 tous les exemples lus sont faux.
Le script de mesure est `scripts/oracle_lrc.py`.

**BIGRAMMES (2026-09-27)** : les mots isolés confondent deux morceaux d'un même
artiste dès que la langue est riche en mots-outils — en anglais, « you », « the »,
« know », « don't » font à eux seuls 40 à 60 % de recouvrement. D'où la tranche
0,4-0,6, où vivaient 230 cas « à trancher » (142 chez Kanye West). Les paires de
mots CONSÉCUTIFS ne se partagent pas par hasard : mesuré sur 25 artistes, LRC
justes (mots ≥ 0,8) à 98 % ≥ 0,6 en bigrammes, LRC faux (paroles d'un autre
morceau du même artiste) à 99 % < 0,1. Un LRC est donc démenti sous 0,4 de mots
OU sous 0,1 de bigrammes (sur la base : 109 LRC de la tranche grise et 3 LRC
« justes » — *Sell Your Soul* portait *Can't Tell Me Nothing* — tombent ainsi).

Jugeable seulement si chaque texte a au moins `MOTS_MIN` mots distincts : en
dessous (instrumental, snippet, paroles absentes), on ne conclut RIEN — un LRC
non jugeable n'est pas un LRC faux.
"""

from __future__ import annotations

import re
import unicodedata

#: Sous ce recouvrement, le LRC est celui d'un autre morceau.
SEUIL_FAUX = 0.4
#: À partir de ce recouvrement, il est juste ; entre les deux, à trancher.
SEUIL_JUSTE = 0.6
#: Sous ce recouvrement de BIGRAMMES, le LRC est celui d'un autre morceau.
SEUIL_FAUX_BIGRAMMES = 0.1
#: Recouvrement de bigrammes à partir duquel un LRC colle aux paroles d'une
#: fiche (témoins justes : 98 % au-dessus).
SEUIL_JUSTE_BIGRAMMES = 0.6
#: Mots distincts exigés de CHAQUE côté pour conclure.
MOTS_MIN = 8
#: Un LRC aux mots surtout étrangers aux paroles qui court au-delà de ce
#: multiple de la durée de la fiche est celui d'un autre enregistrement
#: (2026-11-22). Simulé : à 1,5, aucun LRC dont la durée vient d'une seule
#: vidéo plus courte que le morceau (« Ennemi d'État » de Kaaris : 145 s de
#: clip, LRC juste de 3 min 02) ; au-delà de la durée + 5 s seulement, ces
#: deux-là tombaient à tort.
RAPPORT_DEBORDEMENT = 1.5
#: … ou dont moins de cette part des PAIRES de mots sont dans les paroles. Les mots
#: isolés sont communs à tout un genre : « Charizard (1/4) », 38 s, gardait le LRC de
#: « Charizard » entier (150 s, 0,43 à 0,63 des mots). Simulé sur la base le
#: 2026-12-25 : 22 fiches au-delà de 1,5 fois leur durée, 18 LRC retirés, tous faux.
SEUIL_PAIRES_DEBORDEMENT = 0.45
#: Un LRC trop PAUVRE pour `MOTS_MIN` (un refrain, une ligne) se juge quand même quand
#: les paroles sont longues : au moins tant de paires, aucune dans les paroles.
PAIRES_MIN_PAUVRE = 3
#: Mots distincts des paroles à partir desquels zéro paire commune est une preuve.
MOTS_MIN_FACE_AU_PAUVRE = 30

_ENTETE = re.compile(r"\[[^\]]*\]")
_MOT = re.compile(r"[a-z0-9']+")


def mots(texte: str | None) -> set[str]:
    """Les mots distincts d'un texte (LRC ou paroles), comparables entre eux."""
    t = unicodedata.normalize("NFKD", texte or "").encode("ascii", "ignore").decode().lower()
    return {w for w in _MOT.findall(_ENTETE.sub(" ", t)) if len(w) > 2}


def jugeable(paroles: str | None) -> bool:
    """Ces paroles suffisent-elles à juger un LRC ?"""
    return len(mots(paroles)) >= MOTS_MIN


def recouvrement(paroles: str | None, lrc: str | None) -> float | None:
    """Part de mots communs (max des deux sens) ; None si non jugeable."""
    mg, ml = mots(paroles), mots(lrc)
    if len(mg) < MOTS_MIN or len(ml) < MOTS_MIN:
        return None
    commun = len(mg & ml)
    return round(max(commun / len(mg), commun / len(ml)), 2)


def bigrammes(texte: str | None) -> set[tuple[str, str]]:
    """Les paires de mots CONSÉCUTIFS d'un texte (en-têtes et horodatages retirés,
    tous les mots gardés : « I'm on » est une paire qui compte)."""
    t = unicodedata.normalize("NFKD", texte or "").encode("ascii", "ignore").decode().lower()
    suite = _MOT.findall(_ENTETE.sub(" ", t))
    return set(zip(suite, suite[1:], strict=False))


def recouvrement_bigrammes(paroles: str | None, lrc: str | None) -> float | None:
    """Part de bigrammes communs (max des deux sens) ; None si non jugeable."""
    if len(mots(paroles)) < MOTS_MIN or len(mots(lrc)) < MOTS_MIN:
        return None
    bg, bl = bigrammes(paroles), bigrammes(lrc)
    if not bg or not bl:
        return None
    commun = len(bg & bl)
    return round(max(commun / len(bg), commun / len(bl)), 2)


def paroles_de_reference(texte: str | None, source: str | None) -> str | None:
    """Les paroles qui peuvent servir d'oracle : GENIUS seulement (ou héritées
    d'une fiche Genius, `heritage:<id>`). Un texte venu de YTM (« Source:
    LyricFind ») sort de la même recherche que le LRC qu'on juge — il serait
    aussi faux que lui, et démentirait un bon LRC LRCLIB."""
    s = (source or "").lower()
    return texte if s.startswith("genius") or s.startswith("heritage") else None


def part_du_lrc_dans_les_paroles(paroles: str | None, lrc: str | None) -> float | None:
    """Part des mots du LRC que portent les paroles (un seul sens) ; None si
    non jugeable."""
    mg, ml = mots(paroles), mots(lrc)
    if len(mg) < MOTS_MIN or len(ml) < MOTS_MIN:
        return None
    return round(len(mg & ml) / len(ml), 2)


def lrc_dementi(paroles: str | None, lrc: str | None, duree=None) -> bool:
    """Les paroles Genius DÉMENTENT ce LRC : c'est celui d'un autre morceau.

    Sous 0,4 de mots communs OU sous 0,1 de bigrammes communs. False quand on ne
    peut pas juger — seul un démenti écarte une source.

    Le recouvrement prend le MAXIMUM des deux sens, pour des paroles Genius
    partielles. Mais des paroles CONTENUES dans le LRC d'un enregistrement plus
    long passent ainsi à 1,0 : Kanye « Intro (Graduation Day) », le couplet
    de John Legend (19 s), portait le LRC de « Graduation Day » (le sketch
    puis le couplet, 70 s). Avec la `duree` de la fiche (2026-11-22) : un LRC
    dont les mots sont surtout étrangers aux paroles (moins de 0,4 des mots
    du LRC dans les paroles) ET qui court au-delà de `RAPPORT_DEBORDEMENT` fois
    la durée de la fiche est démenti (ou moins de 0,45 de ses paires) — deux indices faibles d'accord, quand
    une durée isolée ne tranche pas seule (`lrc_garde.limite_du_lrc`)."""
    score = recouvrement(paroles, lrc)
    if score is None:
        return _pauvre_et_etranger(paroles, lrc)
    if score < SEUIL_FAUX:
        return True
    paires = recouvrement_bigrammes(paroles, lrc)
    if paires is not None and paires < SEUIL_FAUX_BIGRAMMES:
        return True
    return _deborde_en_etranger(paroles, lrc, duree)


def _pauvre_et_etranger(paroles: str | None, lrc: str | None) -> bool:
    """PUR. Un LRC de quelques mots dont AUCUNE paire n'est dans des paroles longues :
    Lucio Bukowski « Je voyage » et « Mon Ultime Rempart » portaient la même phrase
    anglaise, Vald ×4 une ligne d'un autre morceau (16 pages, 2026-12-25). Un LRC en
    écriture non latine n'a pas de paire : rien ne se conclut."""
    if len(mots(paroles)) < MOTS_MIN_FACE_AU_PAUVRE:
        return False
    paires = bigrammes(lrc)
    return len(paires) >= PAIRES_MIN_PAUVRE and not paires & bigrammes(paroles)


def _part_des_paires(paroles: str | None, lrc: str | None) -> float:
    """Part des paires de mots du LRC que portent les paroles."""
    siennes = bigrammes(lrc)
    return len(siennes & bigrammes(paroles)) / len(siennes) if siennes else 1.0


def _deborde_en_etranger(paroles: str | None, lrc: str | None, duree) -> bool:
    try:
        limite = int(duree) if duree else None
    except (TypeError, ValueError):
        return False
    if not limite or limite <= 0:
        return False
    part = part_du_lrc_dans_les_paroles(paroles, lrc)
    if part is None:
        return False
    if part >= SEUIL_FAUX and (
        # Des paroles Genius PARTIELLES n'ont pas les paires du LRC complet.
        len(mots(paroles)) < MOTS_MIN_FACE_AU_PAUVRE
        or _part_des_paires(paroles, lrc) >= SEUIL_PAIRES_DEBORDEMENT
    ):
        return False
    from src.utils.lrc_garde import fin_du_lrc

    fin = fin_du_lrc(lrc)
    return bool(fin) and fin > limite * RAPPORT_DEBORDEMENT
