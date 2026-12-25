"""Ce qui, dans une piste servie par une plateforme, dément la fiche — UNE réponse
pour tous les gates (C8 de la revue du 2026-12-22).

Chaque plateforme a son gate (`spotify_identity.identite_concorde`,
`deezer_identity.hit_concorde`, `apple_identity.fiche_concorde`,
`discogs_identity.piste_concorde`), et les mêmes questions y recevaient des
réponses différentes : « X (Remix) [Mixed] » passait chez Deezer et Spotify, le
disque « … (DJ Mix) » partout sauf chez Apple, la piste d'un album live partout
sauf chez Deezer. Un gate ne garde que ce qui lui est propre : l'artiste (ID,
URI, homonymes), sa tolérance de durée, ce qu'il accepte comme preuve d'un titre
générique. Le reste est ici.

PUR : aucun réseau, aucune base.
"""

from __future__ import annotations

from collections.abc import Iterable

from src.utils.duree_youtube import segment_de_dj_mix
from src.utils.version_descriptors import (
    meme_disque,
    meme_disque_a_la_graphie_pres,
    studio_sur_disque_live,
    titre_generique,
    titre_sans_son_disque,
    titres_equivalents,
)
from src.utils.version_heritage import remixeur_etranger


def titre_attendu(titre: str | None, album: str | None) -> str:
    """Le titre qu'une plateforme écrirait : « Intro (0.9) » sur *0.9* y est
    « Intro ». Il redevient GÉNÉRIQUE : son disque reste à prouver
    (`generique_d_un_autre_disque`)."""
    return titre_sans_son_disque(titre, album)


def titre_servi_pour(
    titre: str | None, album: str | None, titre_servi: str | None, disque_servi: str | None
) -> bool:
    """Le titre servi est-il celui de la fiche, tel quel ou sans le nom de son
    disque ? Sans le disque de la piste, « Intro » ne vaut pas « Intro (0.9) »."""
    if titres_equivalents(titre, titre_servi):
        return True
    attendu = titre_attendu(titre, album)
    return bool(disque_servi) and attendu != titre and titres_equivalents(attendu, titre_servi)


def generique_d_un_autre_disque(titre: str | None, album: str | None, disque: str | None) -> bool:
    """« Intro » ne désigne une piste que dans SON disque. Un disque inconnu d'un
    côté ne se compare pas : au gate de dire ce qu'il en fait."""
    if not titre_generique(titre_attendu(titre, album)) or not album or not disque:
        return False
    return not (meme_disque(disque, album) or meme_disque_a_la_graphie_pres(disque, album))


def objection(
    titre: str | None,
    album: str | None,
    titre_servi: str | None,
    disque_servi: str | None = None,
    *,
    artistes: Iterable[str] = (),
    live: bool = False,
) -> str | None:
    """Le motif qui dément la fiche (`titre`, `album`), ou None.

    - **DJ mix** : le segment (« … [Mixed] », disque « … (DJ Mix) ») d'une fiche
      qui n'en est pas un — sa durée est celle du passage retenu — et l'inverse :
      « HUMBLE. (Mixed) [Trap Invasion 3] » prenait l'ID et les 3 milliards
      d'écoutes de « HUMBLE. » (K2, 2026-12-25). Le disque de la fiche servi tel
      quel reste le sien, même sans la mention ;
    - **remixeur** : la fiche est un remix nu, la plateforme nomme un remixeur qui
      n'est aucun des `artistes` de la fiche (sans eux, pas jugé) ;
    - **live** : la piste d'un album live (`live` : MusicBrainz le dit) face à une
      fiche studio.
    """
    if segment_de_dj_mix(titre_servi, disque_servi) and not segment_de_dj_mix(titre, album):
        return f"DJ mix : « {titre_servi} » du disque « {disque_servi or '?'} »"
    if (
        titre_servi
        and segment_de_dj_mix(titre, album)
        and not segment_de_dj_mix(titre_servi, disque_servi)
        and not (album and disque_servi and meme_disque(disque_servi, album))
    ):
        return f"« {titre_servi} » est le morceau entier, la fiche un segment de DJ mix"
    artistes = tuple(a for a in artistes if a)
    remixeur = remixeur_etranger(titre, titre_servi, artistes) if artistes else None
    if remixeur:
        return (
            f"remix : « {titre_servi} », remixé par {remixeur}, qui n'est aucun des "
            "artistes de la fiche"
        )
    if disque_servi and studio_sur_disque_live(titre, album, disque_servi, live=live):
        return f"piste de l'album live « {disque_servi} », la fiche est studio"
    return None
