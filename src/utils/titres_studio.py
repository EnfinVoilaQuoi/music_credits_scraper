"""Les « titres studio » d'un artiste (décision utilisateur 2026-12-19).

Un titre studio est un enregistrement qui a sa propre mesure (BPM, tonalité) :

- un LIVE n'en est pas un (`prise_de_concert`, ou « X LIVE » quand « X » est une
  fiche de l'artiste) ; un remix ou une acoustique de studio en est un ;
- une VERSION instrumentale n'en est pas un quand son morceau est en base — même
  mesure, il compterait deux fois. Un morceau instrumental en est un, comme
  l'instrumentale d'un morceau absent : c'est la seule mesure qu'on en a ;
- le SEGMENT d'un DJ mix n'en est jamais un, même sans son morceau en base (décision
  utilisateur 2026-12-25) : un passage au tempo du DJ, pas un enregistrement.

Juge unique du filtre « Titres studio » (GUI Qt) et de la heatmap du studio. Les
featurings et les inédits ne sont pas jugés ici : l'appelant les filtre. Un
disque live dont le morceau ne dit rien n'est pas exclu (il peut porter des
pistes de studio).
"""

from __future__ import annotations

from collections.abc import Iterable

from src.utils.duree_youtube import segment_de_dj_mix
from src.utils.seuils_durees import MEME_FICHIER_S
from src.utils.version_descriptors import (
    cle_de_socle,
    est_un_remix,
    meme_disque,
    meme_titre_a_la_graphie_pres,
    meme_titre_normalise,
    prise_de_concert,
    remixeur_du_titre,
    socle_du_titre,
    titre_generique,
    titre_sans_live_final,
    titre_sans_sous_titre,
    titres_equivalents,
    version_instrumentale,
)

#: Relations qui nomment l'original d'une version.
_VERS_L_ORIGINAL = ("version_of", "remix_of")


def _cle(titre: str | None) -> tuple[str, bool] | None:
    """Le morceau souche, remix à part : « X (Remix) » n'est pas l'original de
    « X (Instrumental) »."""
    socle = cle_de_socle(titre)
    return (socle, est_un_remix(titre)) if socle else None


def _live_final_d_un_morceau(titre: str | None, cles: set) -> bool:
    reste = titre_sans_live_final(titre)
    return bool(reste) and _cle(reste) in cles


def _meme_contexte(a, b) -> bool:
    """Même disque, ou durées à ± 2 s."""
    if a.album and b.album and meme_disque(a.album, b.album):
        return True
    return bool(a.duration and b.duration) and abs(a.duration - b.duration) <= MEME_FICHIER_S


def _titre_de_l_original(version, original) -> bool:
    """« BBL Love (Instrumental) » / « BBL Love (Interlude) » : le titre de
    l'original au sous-titre près (jamais un générique). « SP 98 » / « SP98 »,
    « Bitch Please II » / « Bitch Please 2 », « 64 Bullets » / « 64 Bullet » : à la
    graphie près, sur le même disque ou à la même durée."""
    socle = socle_du_titre(version.title)
    nu = titre_sans_sous_titre(original.title)
    if nu and not titre_generique(socle) and meme_titre_normalise(socle, nu):
        return True
    return (
        titres_equivalents(socle, original.title)
        or meme_titre_a_la_graphie_pres(socle, original.title)
    ) and _meme_contexte(version, original)


def _original_en_base(track, originaux: list, cles: set) -> bool:
    """Le morceau de cette version instrumentale est-il parmi `originaux` ? Par
    le titre, par l'original que nomme une relation, ou au sous-titre ou à la
    graphie près (`_titre_de_l_original`)."""
    if _cle(track.title) in cles:
        return True
    for r in track.relationships or []:
        titre = r.get("title")
        if (
            r.get("type") in _VERS_L_ORIGINAL
            and not version_instrumentale(titre)
            and _cle(titre) in cles
        ):
            return True
    if est_un_remix(track.title):
        # « X (B.O.S.S. Remix Instrumental) » / « X (Remix de B.O.S.S) ».
        nom = remixeur_du_titre(track.title)
        return bool(nom) and any(
            meme_titre_normalise(nom, remixeur_du_titre(o.title))
            and titres_equivalents(socle_du_titre(track.title), socle_du_titre(o.title))
            for o in originaux
        )
    return any(_titre_de_l_original(track, o) for o in originaux)


def titres_hors_studio(tracks: Iterable) -> set[int]:
    """PUR. `id(objet)` des fiches qui ne sont PAS des titres studio. `tracks` :
    TOUTES les fiches de l'artiste, featurings compris — l'original d'une
    version peut en être un. Par objet : une fiche neuve n'a pas d'identifiant."""
    tracks = list(tracks)
    candidats = [
        t
        for t in tracks
        if not prise_de_concert(t.title) and not segment_de_dj_mix(t.title, t.album)
    ]
    cles = {c for t in candidats if not version_instrumentale(t.title) and (c := _cle(t.title))}
    studio = [t for t in candidats if not _live_final_d_un_morceau(t.title, cles)]
    originaux = [t for t in studio if not version_instrumentale(t.title)]
    cles = {c for t in originaux if (c := _cle(t.title))}
    gardes = {
        id(t)
        for t in studio
        if not (version_instrumentale(t.title) and _original_en_base(t, originaux, cles))
    }
    return {id(t) for t in tracks} - gardes
