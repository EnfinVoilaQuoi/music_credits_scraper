"""Rapprochement des données WhoSampled aux fiches en base — PUR, aucune I/O.

Deux rapprochements, dans cet ordre de PREUVE (décision utilisateur 2026-12-31) :

1. La PAGE morceau WhoSampled ↔ NOTRE fiche, par l'**ID YouTube** du morceau
   (`PageMorceau.youtube_id`) présent dans nos `track_videos` : preuve par
   identifiant, sans juge de titres. À défaut (pas d'ID, ou ID que nous n'avons
   pas), repli sur le juge de titres UNIQUE (`version_descriptors`, par
   `titres_equivalents`) PLUS l'artiste. Un ID porté par PLUSIEURS de nos fiches,
   ou un titre qui en désigne plusieurs (ou aucune), est AMBIGU : on ne rattache
   pas, le panneau tranche.

2. Un sample WhoSampled ↔ le MÊME original déjà posé par Genius sur la fiche :
   par `sampled_track_id` commun quand l'original est en base, sinon par titre
   équivalent ET artiste. Apparier les deux sources leur fait porter le même
   original : la matérialisation (`samples_materialisation`) les UNIT (deux
   sources qui se confirment) ou révèle un CONFLIT de type que le panneau voit.

Ce module ne connaît ni la base ni le réseau : il reçoit des fiches déjà
chargées (avec leurs `.videos`) et des lignes `track_samples` déjà lues.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from src.scrapers.whosampled_parse import ConnexionSample, PageMorceau
from src.utils.title_matching import normalize_name
from src.utils.version_descriptors import au_titre_equivalent, titres_equivalents


@dataclass(frozen=True)
class Rapprochement:
    """Le résultat d'un rapprochement page morceau ↔ fiche."""

    #: La fiche rattachée, ou None si rien de sûr.
    track: object | None
    #: Comment : « youtube » (preuve par ID), « titre » (juge + artiste), ou un
    #: motif d'échec : « youtube_partage » (ID sur plusieurs fiches),
    #: « titre_ambigu » (plusieurs titres équivalents), « absent » (aucune).
    preuve: str

    @property
    def sur(self) -> bool:
        """Un rattachement établi (par ID ou par titre)."""
        return self.track is not None


def index_videos(tracks: Iterable) -> dict[str, list]:
    """`{video_id: [fiches qui la portent]}` depuis les `.videos` des fiches.

    Une vidéo portée par plusieurs fiches reste AMBIGUË (c'est déjà un cas du
    panneau, `video_partagee`) : on garde la liste, l'appelant exige l'unicité."""
    par_id: dict[str, list] = {}
    for t in tracks:
        for v in getattr(t, "videos", None) or []:
            vid = getattr(v, "video_id", None)
            if vid:
                par_id.setdefault(vid, []).append(t)
    return par_id


def meme_artiste(nom: str | None, track) -> bool:
    """Le nom WhoSampled et l'artiste de la fiche se valent-ils (graphie
    normalisée) ? Sans nom côté WhoSampled, on ne tranche pas sur l'artiste
    (True) — le juge de titres portera seul. Jamais de sous-chaîne nue."""
    if not nom:
        return True
    artiste = getattr(track, "artist", None)
    cible = normalize_name(getattr(artiste, "name", "") or "")
    return bool(cible) and normalize_name(nom) == cible


def fiche_du_morceau(
    page: PageMorceau, tracks: Sequence, *, index: dict[str, list] | None = None
) -> Rapprochement:
    """La fiche que désigne une page morceau WhoSampled. ID YouTube d'abord
    (preuve), puis titre équivalent + artiste ; l'ambiguïté ne rattache rien."""
    index = index if index is not None else index_videos(tracks)
    if page.youtube_id:
        porteuses = index.get(page.youtube_id) or []
        if len(porteuses) == 1:
            return Rapprochement(porteuses[0], "youtube")
        if len(porteuses) > 1:
            return Rapprochement(None, "youtube_partage")
        # ID inconnu de nous : on tente quand même le titre, sans preuve d'ID.
    candidates = [
        t for t in au_titre_equivalent(page.titre, tracks) if meme_artiste(page.artiste, t)
    ]
    if len(candidates) == 1:
        return Rapprochement(candidates[0], "titre")
    return Rapprochement(None, "titre_ambigu" if candidates else "absent")


def confirme_le_morceau(page: PageMorceau, track) -> str | None:
    """La page morceau EST-elle celle de `track` ? « youtube » si l'ID YouTube de
    la page est l'un des nôtres (preuve). Un ID PRÉSENT mais étranger à nos
    vidéos REFUSE (autre enregistrement), même à titre égal. Sans ID sur la page,
    repli « titre » si titre équivalent ET artiste. None = non confirmé."""
    nos_videos = {getattr(v, "video_id", None) for v in getattr(track, "videos", None) or []}
    if page.youtube_id:
        return "youtube" if page.youtube_id in nos_videos else None
    if titres_equivalents(page.titre, getattr(track, "title", None)) and meme_artiste(
        page.artiste, track
    ):
        return "titre"
    return None


def connexion_en_ligne(connexion: ConnexionSample) -> dict:
    """PUR. Une connexion « Contains samples of » en ligne `track_samples`
    (source posée par l'appelant). Le type reste PROVISOIRE (« samples » amont ;
    le type fin — interpolation, etc. — vient de la page /sample/)."""
    return {
        "type": connexion.type,
        "element": connexion.element,
        "sampled_title": connexion.titre,
        "sampled_artist": connexion.artiste,
        "sampled_year": connexion.annee,
        "sampled_url": connexion.sample_url,
    }


def lignes_du_morceau(page: PageMorceau) -> list[dict]:
    """Les lignes `track_samples` (hors source) d'une page morceau, dans l'ordre
    de la page. Une connexion sans adresse `/sample/` est ignorée (rien à poser)."""
    return [connexion_en_ligne(c) for c in page.connexions if c.sample_url]


def _original_concorde(ligne_ws: dict, ligne_genius: dict) -> bool:
    """Les deux lignes désignent-elles le MÊME original ? `sampled_track_id`
    commun (original en base), sinon titre équivalent ET artiste (normalisé)."""
    tid_ws, tid_g = ligne_ws.get("sampled_track_id"), ligne_genius.get("sampled_track_id")
    if tid_ws and tid_g:
        return int(tid_ws) == int(tid_g)
    if not titres_equivalents(ligne_ws.get("sampled_title"), ligne_genius.get("sampled_title")):
        return False
    a_ws = normalize_name(ligne_ws.get("sampled_artist") or "")
    a_g = normalize_name(ligne_genius.get("sampled_artist") or "")
    # Sans artiste d'un côté, le titre équivalent suffit (Genius n'en donne pas
    # toujours) ; deux artistes renseignés doivent concorder.
    return not (a_ws and a_g) or a_ws == a_g


def apparier_aux_genius(lignes_ws: list[dict], lignes_genius: list[dict]) -> list[dict]:
    """PUR. Aligne chaque ligne WhoSampled sur l'original Genius qu'elle désigne,
    quand il est en base : elle REÇOIT le `sampled_track_id` de Genius (même
    original → union dans `relationships`, ou conflit de type rendu visible).
    Les lignes rendues sont des COPIES ; une ligne sans original Genius commun
    est laissée telle quelle (sample que Genius n'a pas)."""
    sorties = []
    for ws in lignes_ws:
        ws = dict(ws)
        if not ws.get("sampled_track_id"):
            for g in lignes_genius:
                if g.get("sampled_track_id") and _original_concorde(ws, g):
                    ws["sampled_track_id"] = g["sampled_track_id"]
                    break
        sorties.append(ws)
    return sorties
