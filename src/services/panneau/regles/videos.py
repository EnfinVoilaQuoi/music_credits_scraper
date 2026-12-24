"""Vidéos YouTube : partagée, d'une autre chaîne, étrangère, trop longue, morte,
trouvée par une recherche périmée ou démentie.
"""

from __future__ import annotations

import re

from src.services.panneau.detecteurs.videos import RAISONS_MONTREES
from src.services.panneau.modele import ECART_FICHIER_S, Arbitrage
from src.services.panneau.regles.durees import _durees
from src.utils.seuils_durees import MEME_ENREGISTREMENT_S
from src.utils.sources_par_id import CATALOGUES
from src.utils.vote_durees import famille


def politique_recherche_perimee(cas, track, _ctx):
    """Une vidéo de la recherche que le score refuse, pour une raison que les
    données MONTRENT (`revue.RAISONS_MONTREES` : artiste étranger, autre
    remix) : le lien part, par un refus de règle. Une ressemblance de titre
    trop faible reste à l'humain (« Home Sweet Home (Episode 2) » d'A2H, la
    bonne vidéo sous une page Genius au titre générique)."""
    preuves = cas.preuves or {}
    if cas.detecteur != "recherche_perimee" or track is None:
        return None
    if preuves.get("raison") not in RAISONS_MONTREES:
        return None
    return Arbitrage(
        "vidéo d'un autre morceau : retirer le lien",
        "retirer_video_recherche",
        cas.motif,
        regle="video.recherche_perimee",
    )


def politique_video_partagee(cas, _track, _ctx):
    """Une vidéo que plusieurs pages portent revient à la fiche que ses
    témoins désignent (`revue.proprietaire_et_temoin`, qui a posé `garder`) :
    elle quitte les autres, par un refus de règle."""
    preuves = cas.preuves or {}
    if cas.detecteur != "video_partagee" or not preuves.get("garder"):
        return None
    return Arbitrage(
        "vidéo d'une autre page : la retirer des autres fiches",
        "retirer_video_partagee",
        preuves.get("temoin") or f"interprète principal de la vidéo : {preuves.get('principal')}",
        regle="video.partagee",
    )


def politique_video_autre_chaine(cas, track, _ctx):
    """Le détecteur exige déjà les deux témoins (chaîne d'un artiste étranger,
    durée contredite par toutes celles de la fiche) : le lien part, par un
    refus de règle (« ↩ Rétablir » le rend)."""
    if cas.detecteur != "video_autre_chaine" or track is None:
        return None
    return Arbitrage(
        "vidéo d'un autre artiste : retirer le lien",
        "retirer_video_recherche",
        cas.motif,
        regle="video.autre_chaine",
    )


#: Une vidéo qui ne nomme pas le morceau ET dure autrement que TOUTES ses durées
#: lues par identifiant de plus de tant de secondes n'est pas la sienne.
ECART_VIDEO_ETRANGERE_S = MEME_ENREGISTREMENT_S


def politique_video_etrangere(cas, track, _ctx):
    """Une vidéo posée par la page d'album YTM ou notre recherche, au titre qui
    ne nomme pas le morceau, jugée sur sa DURÉE et sa CHAÎNE (2026-12-22,
    17 cas) :
      · la durée de deux catalogues lus par ID (± `ECART_FICHIER_S`), sur la
        chaîne de l'interprète principal ou de l'artiste : le morceau sous un
        autre titre (« Down To Fuck » / « DTF », « Suprême NTM - Freestyle
        (Audio) » / « Hardcore sur le beat ») ;
      · à plus de `ECART_VIDEO_ETRANGERE_S` de chacune : un autre morceau ou une
        annonce (« Dunk Contest » sur « Grippy », « Balloonerism … 1.17.25 »).
    Une bande-annonce peut durer autant que la piste (« Plus fort que l'orage
    (premier album le 31 mars) », 135 s pour 133 s) : un titre qui nomme le
    disque reste à l'humain, comme l'entre-deux."""
    from src.utils.title_matching import contains_as_words, names_match_as_words, normalize_title
    from src.utils.version_descriptors import titre_de_base

    if cas.detecteur != "video_etrangere" or track is None:
        return None
    vid = (cas.preuves or {}).get("video_id")
    v = next((x for x in track.videos or [] if x.video_id == vid), None)
    if v is None or not v.duration or v.source == "manual":
        return None
    # Sans `youtube` : cette durée peut être celle de la vidéo JUGÉE, qui se
    # confirmait alors elle-même (« DCR (Dolce Camara Remix) », B10, 2026-12-22).
    lues = {s: int(d) for s, d in _durees(track).items() if s in CATALOGUES and d}
    if len({famille(s) for s in lues}) < 2:
        return None
    detail = f"vidéo {v.duration} s ; " + ", ".join(f"{s} {d} s" for s, d in sorted(lues.items()))
    if all(abs(d - int(v.duration)) > ECART_VIDEO_ETRANGERE_S for d in lues.values()):
        return Arbitrage(
            "ni le titre ni la durée du morceau : retirer le lien",
            "retirer_video_recherche",
            f"« {v.title} » ; {detail}",
            regle="video.etrangere",
        )
    accord = {famille(s) for s, d in lues.items() if abs(d - int(v.duration)) <= ECART_FICHIER_S}
    disque = normalize_title(titre_de_base(track.album) or track.album or "")
    if len(accord) < 2 or (
        (disque and contains_as_words(disque, normalize_title(v.title)))
        or re.search(r"\balbum\b", v.title or "", re.IGNORECASE)
    ):
        return None
    noms = [n for n in (track.primary_artist_name, track.artist and track.artist.name) if n]
    chaine = re.sub(r"\s+-\s+Topic$|VEVO$", "", v.channel or "", flags=re.IGNORECASE)
    if not chaine or not any(
        names_match_as_words(n, chaine) or names_match_as_words(chaine, n) for n in noms
    ):
        return None
    return Arbitrage(
        "le morceau sous un autre titre, à sa durée : ✓ Normal",
        "normal",
        f"« {v.title} » ({v.channel}) ; {detail}",
        regle="video.autre_titre_meme_duree",
    )


def politique_video_trop_longue(cas, track, _ctx):
    """Une vidéo Genius qui ne nomme pas le morceau et dure plus de
    `revue.RATIO_VIDEO_MUETTE` fois sa durée (`retirer` posé par le
    détecteur) : concert, émission, compilation — le lien part, par un refus
    de règle. Celle qui le nomme reste à l'humain."""
    if cas.detecteur != "video_trop_longue" or track is None:
        return None
    if not (cas.preuves or {}).get("retirer"):
        return None
    return Arbitrage(
        "vidéo bien plus longue que le morceau, qui ne le nomme pas : retirer le lien",
        "retirer_video_recherche",
        cas.motif,
        regle="video.trop_longue",
    )


def politique_video_morte(cas, track, _ctx):
    """Le détecteur exige la RÉPONSE de YouTube : le lien part, par un refus de
    règle, pour que la discographie ne le repose pas (« ↩ Rétablir » le rend).
    Un choix `manual` reste à l'humain."""
    if cas.detecteur != "video_morte" or track is None:
        return None
    if track.youtube_url_source == "manual":
        return None
    return Arbitrage(
        "YouTube n'a plus cette vidéo : retirer le lien",
        "retirer_video_recherche",
        cas.motif,
        regle="video.morte",
    )


def politique_recherche_dementie(cas, track, _ctx):
    """Le détecteur exige déjà les deux témoins (titre vu non équivalent, durée
    démentie par deux catalogues d'accord) : le lien part, par un refus de
    règle (« ↩ Rétablir » le rend)."""
    if cas.detecteur != "recherche_dementie" or track is None:
        return None
    return Arbitrage(
        "vidéo d'un autre morceau (titre et durée) : retirer le lien",
        "retirer_video_recherche",
        cas.motif,
        regle="video.recherche_dementie",
    )
