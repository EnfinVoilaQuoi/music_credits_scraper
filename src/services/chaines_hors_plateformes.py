"""Morceaux d'un artiste SANS page Genius que seule une chaîne YouTube DÉCLARÉE porte.

Décision utilisateur 2026-12-19. La chaîne du label YES HIGH TECH a onze lives
de Redbong filmés en 2010 ; six de ces morceaux n'existent nulle part ailleurs
(« Keskiiiaa » avec Karlit & Kabok, « Roadtrip », un « Freestyle »…). Une
chaîne se DÉCLARE à la main (`chaines_youtube` : `CHAINES` pour celle de
l'artiste, `CATALOGUES` pour celle d'un label) ; la recherche par nom n'est
jamais une source (mesuré le jour même : les deux chaînes « redbong » qu'elle
trouvait étaient des homonymes).

Une chaîne de label publie d'autres artistes : seule une vidéo dont le titre
met l'artiste EN TÊTE crée une fiche. Une vidéo de concert crée « X (Live) »,
version de « X » quand la base l'a. Ni bande-annonce, ni entretien, ni Short,
ni vidéo de plus de 15 min ; rien de ce que la base a déjà (même vidéo, même
titre) ; rien de ce qui a été supprimé à la main. La durée suit le juge commun
des vidéos (`duree_youtube.duree_a_declarer`).

Les invités : nommés seuls (« feat. Requiem »), ils sont crédités ; un « A & B »
reste dans le compte rendu — un duo (« Karlit & Kabok ») ne se distingue pas de
deux personnes (« Warwick & Piloophaz »).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from src.enrichment.observation import Observation
from src.models.track import Credit, CreditRole, Track, TrackVideo
from src.utils.logger import get_logger
from src.utils.title_matching import (
    clean_stored_title,
    names_match_as_words,
    normalize_name,
    normalize_title,
)
from src.utils.version_descriptors import meme_titre_a_la_graphie_pres, meme_titre_normalise

logger = get_logger(__name__)

#: Provenance du lien d'une fiche née d'une chaîne déclarée.
SOURCE_LIEN = "chaine_declaree"

_GUILLEMETS = re.compile(r"[\"“”«»]\s*(.+?)\s*[\"“”«»]")
_FEAT = re.compile(r"\b(?:feat\.?|ft\.?|featuring)\s+", re.IGNORECASE)
_LIVE = re.compile(r"\blive\b", re.IGNORECASE)
_PARENTHESES = re.compile(r"\s*[\(\[][^\)\]]*[\)\]]")
#: Ce qui n'est pas un morceau (Shorts et vidéos de plus de 15 min : par la durée).
NON_MORCEAU = re.compile(
    r"teaser|trailer|bande[- ]annonce|interview|making[- ]of|reportage|documentaire|"
    r"#shorts?\b|unboxing|\bvlog\b",
    re.IGNORECASE,
)
DUREE_MIN_S = 60
DUREE_MAX_S = 15 * 60


@dataclass(frozen=True)
class TitreVideo:
    """Ce qu'un titre de vidéo dit : l'artiste en tête, le morceau, les invités
    (chaînes brutes), si c'est un live."""

    tete: str
    titre: str
    invites: tuple[str, ...] = ()
    live: bool = False


def _invites(texte: str) -> tuple[str, ...]:
    """« Romstick, PITR, Mejah, Fisto... » → 4 noms ; parenthèses retirées
    (« Requiem (Skyzominus Crew) » → « Requiem »)."""
    texte = _PARENTHESES.sub("", texte).replace("...", "").replace("…", "")
    texte = _LIVE.sub("", texte)
    return tuple(n.strip(" -:") for n in texte.split(",") if n.strip(" -:"))


def analyser_titre(titre_video: str | None) -> TitreVideo | None:
    """PUR. « RedBong feat Karlik & Kabok "Keskiiiaa" Live » → tête « RedBong »,
    titre « Keskiiiaa », invités (« Karlik & Kabok »,), live. Deux formes : le
    titre entre guillemets, ou « Artiste - Titre ». None si le titre ne nomme
    pas de morceau (« Redbong feat. Mans & Romstick Live »)."""
    brut = " ".join((titre_video or "").split())
    if not brut:
        return None
    m = _GUILLEMETS.search(brut)
    if m:
        avant, titre, apres = brut[: m.start()], m.group(1), brut[m.end() :]
    elif " - " in brut:
        avant, reste = brut.split(" - ", 1)
        titre = _PARENTHESES.sub("", reste).strip()
        apres = reste[len(titre) :]
    else:
        return None
    avant = avant.strip(" :-")
    morceaux = _FEAT.split(avant, maxsplit=1)
    tete = _PARENTHESES.sub("", morceaux[0]).strip(" :-")
    invites = _invites(morceaux[1]) if len(morceaux) > 1 else ()
    queue = _FEAT.split(apres, maxsplit=1)
    if len(queue) > 1:
        invites += _invites(queue[1])
    live = bool(_LIVE.search(apres) or _LIVE.search(avant))
    if not tete or not normalize_title(titre):
        return None
    return TitreVideo(tete=tete, titre=titre.strip(), invites=invites, live=live)


def titre_de_la_fiche(tv: TitreVideo) -> str:
    """« Contre » filmé en concert → « Contre (Live) »."""
    if tv.live and not _LIVE.search(tv.titre):
        return f"{tv.titre} (Live)"
    return tv.titre


@dataclass
class PlanChaine:
    a_creer: list[tuple[dict, TitreVideo]] = field(default_factory=list)
    autres_artistes: int = 0
    sans_morceau: list[str] = field(default_factory=list)
    hors_format: list[str] = field(default_factory=list)
    deja_en_base: int = 0
    supprimees: int = 0


def planifier(
    videos: list[dict],
    nom_artiste: str,
    base: list,
    *,
    videos_connues: set[str] = frozenset(),
    titres_supprimes: set[str] = frozenset(),
) -> PlanChaine:
    """PUR. Les vidéos d'une chaîne déclarée qui créent une fiche, des plus
    anciennes aux plus récentes. `base` : les fiches de l'artiste (`title`) ;
    `videos_connues` : les vidéos déjà attachées à l'une d'elles."""
    plan = PlanChaine()
    titres = [t.title or "" for t in base]
    cle_artiste = normalize_name(nom_artiste)
    for v in sorted(videos, key=lambda v: v.get("published") or ""):
        tv = analyser_titre(v.get("title"))
        if tv is None or normalize_name(tv.tete) != cle_artiste:
            if tv is None and names_match_as_words(nom_artiste, v.get("title") or ""):
                plan.sans_morceau.append(v.get("title") or "")
            else:
                plan.autres_artistes += 1
            continue
        duree = v.get("duration") or 0
        if NON_MORCEAU.search(v.get("title") or "") or not DUREE_MIN_S <= duree <= DUREE_MAX_S:
            plan.hors_format.append(v.get("title") or "")
            continue
        if v.get("video_id") in videos_connues:
            plan.deja_en_base += 1
            continue
        titre = titre_de_la_fiche(tv)
        if normalize_title(titre) in titres_supprimes:
            plan.supprimees += 1
            continue
        if any(
            meme_titre_normalise(t, titre) or meme_titre_a_la_graphie_pres(t, titre) for t in titres
        ):
            plan.deja_en_base += 1
            continue
        plan.a_creer.append((v, tv))
        titres.append(titre)
    return plan


def fiche(artist, video: dict, tv: TitreVideo) -> Track:
    """PUR. La fiche d'un morceau qu'une chaîne déclarée est seule à porter :
    son lien, sa vidéo, la durée que le juge des vidéos en tire."""
    from src.utils.chaines_youtube import nature_de
    from src.utils.duree_youtube import duree_a_declarer
    from src.utils.youtube_utils import classify_video_kind

    titre = titre_de_la_fiche(tv)
    track = Track(title=clean_stored_title(titre), artist=artist)
    url = f"https://www.youtube.com/watch?v={video['video_id']}"
    track.youtube_url, track.youtube_url_source = url, SOURCE_LIEN
    track.videos = [
        TrackVideo(
            video_id=video["video_id"],
            url=url,
            kind=classify_video_kind(video.get("title"), video.get("channel")),
            source=SOURCE_LIEN,
            views=video.get("views"),
            title=video.get("title"),
            duration=video.get("duration"),
            channel=video.get("channel"),
            channel_id=video.get("channel_id"),
        )
    ]
    verdict = duree_a_declarer(
        [video],
        hors_plateformes=True,
        titre_fiche=titre,
        nature=lambda v: nature_de(artist.name, v),
    )
    if verdict:
        track.duration = verdict[0]
        track.observations = [Observation("duration", verdict[0], verdict[1])]
    # Un nom seul est une personne ; « A & B » peut être un duo ou deux
    # personnes : il reste au compte rendu.
    track.credits = [
        Credit(name=n, role=CreditRole.FEATURED, source="youtube")
        for n in tv.invites
        if not re.search(r"&|\bet\b|\band\b", n, re.IGNORECASE)
    ]
    return track


@dataclass
class BilanChaines:
    crees: list[str] = field(default_factory=list)
    invites_non_credites: list[str] = field(default_factory=list)
    sans_morceau: list[str] = field(default_factory=list)
    erreurs: list[str] = field(default_factory=list)


def chaines_de(nom_artiste: str) -> list[str]:
    """Les identifiants des chaînes déclarées où l'artiste peut avoir des
    morceaux : les siennes (officielles) et les catalogues de label."""
    from src.utils.chaines_youtube import CATALOGUES, CHAINES, OFFICIELLE

    siennes = [i for i, _, nature in CHAINES.get(nom_artiste, ()) if nature == OFFICIELLE]
    return siennes + [i for i, _ in CATALOGUES]


def completer(
    dm,
    artist,
    *,
    lire_videos,
    chaines: list[str] | None = None,
    titres_supprimes: set[str] = frozenset(),
    should_stop=lambda: False,
) -> BilanChaines:
    """Crée les fiches que les chaînes déclarées sont seules à porter.
    `lire_videos(channel_id) -> list[dict] | None` (`YTMusicAPI.videos_de_la_chaine`)."""
    from src.services.parutions_hors_plateformes import relier_a_son_original

    bilan = BilanChaines()
    base = dm.get_artist_tracks(artist.id)
    connues = {v.video_id for t in base for v in t.videos or []}
    for chaine in chaines if chaines is not None else chaines_de(artist.name):
        if should_stop():
            break
        videos = lire_videos(chaine)
        if videos is None:
            bilan.erreurs.append(f"chaîne {chaine} illisible")
            continue
        plan = planifier(
            videos, artist.name, base, videos_connues=connues, titres_supprimes=titres_supprimes
        )
        bilan.sans_morceau += plan.sans_morceau
        for video, tv in plan.a_creer:
            if should_stop():
                break
            track = fiche(artist, video, tv)
            if tv.live:
                relier_a_son_original(track, base, artist)
            dm.save_track(track)
            dm.record_pending(track)
            dm.record_track_videos(track.id, track.videos)
            if track.observations:
                dm.upsert_observations(track.id, track.observations)
            base.append(track)
            connues.add(video["video_id"])
            bilan.crees.append(f"{track.title} [{video.get('channel') or chaine}]")
            credites = {c.name for c in track.credits}
            bilan.invites_non_credites += [
                f"{track.title} : {n}" for n in tv.invites if n not in credites
            ]
    logger.info(
        f"📺 Chaînes déclarées : {len(bilan.crees)} fiche(s) créée(s)"
        + (
            f", {len(bilan.sans_morceau)} vidéo(s) sans titre de morceau"
            if bilan.sans_morceau
            else ""
        )
    )
    for ligne in bilan.invites_non_credites:
        logger.info(f"   invité non crédité (duo ou deux personnes ?) : {ligne}")
    return bilan
