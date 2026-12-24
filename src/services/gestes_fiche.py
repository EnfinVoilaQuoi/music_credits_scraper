"""Les gestes de la fiche d'un morceau, sans fenêtre : saisir, renommer, lien
YouTube, ✓ / ✖ sur une donnée, parutions, supprimer.

Chaque geste appelle l'écrivain qui existe déjà pour lui (`revue_actions` pour les
refus) : aucune règle ne vit ici. Une saisie est lue EN ENTIER avant la première
écriture. L'appelant confirme, prend le verrou d'écrivain, puis relit l'artiste.
→ garde : `tests/test_gestes_fiche.py`
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from src.enrichment.observation import Observation
from src.utils import corrections_fiches
from src.utils.logger import get_logger

logger = get_logger(__name__)


class SaisieInvalide(ValueError):
    """Une valeur saisie que l'app ne comprend pas ; le message va à l'utilisateur."""


# ── Saisie manuelle ───────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Mesures:
    """Une saisie lue ; `None` = champ laissé vide, la donnée reste."""

    bpm: int | None = None
    #: (note, mode, écriture canonique)
    tonalite: tuple[int | None, int | None, str] | None = None
    duree: int | None = None

    def __bool__(self) -> bool:
        return any(v is not None for v in (self.bpm, self.tonalite, self.duree))


def _lire_bpm(texte: str) -> int:
    try:
        bpm = int(round(float(texte.replace(",", "."))))
    except (ValueError, OverflowError):
        bpm = 0
    if bpm <= 0:
        raise SaisieInvalide(f"BPM invalide : {texte!r}")
    return bpm


def _lire_tonalite(texte: str) -> tuple[int | None, int | None, str]:
    from src.utils.music_theory import normalize_musical_key, note_to_pitch_class, parse_mode

    canonique = normalize_musical_key(texte)
    if not canonique:
        raise SaisieInvalide(
            f"Tonalité non comprise : {texte!r}. "
            "Format attendu : note + mode (« G# minor », « Sol# mineur »)."
        )
    mots = texte.split()
    return note_to_pitch_class(" ".join(mots[:-1])), parse_mode(mots[-1]), canonique


def _lire_duree(texte: str) -> int:
    try:
        parts = [int(p) for p in texte.split(":")] if ":" in texte else None
        if parts is None:
            secondes = int(round(float(texte.replace(",", "."))))
        elif len(parts) == 2:
            secondes = parts[0] * 60 + parts[1]
        elif len(parts) == 3:
            secondes = parts[0] * 3600 + parts[1] * 60 + parts[2]
        else:
            secondes = 0
    except (ValueError, OverflowError):
        secondes = 0
    if secondes <= 0:
        raise SaisieInvalide(
            f"Durée invalide : {texte!r}. Format attendu : « 3:24 », ou des secondes (« 204 »)."
        )
    return secondes


def lire_mesures(bpm: str = "", tonalite: str = "", duree: str = "") -> Mesures:
    """PUR. Les champs d'une saisie ; lève `SaisieInvalide` au premier incompris."""
    bpm, tonalite, duree = ((t or "").strip() for t in (bpm, tonalite, duree))
    return Mesures(
        _lire_bpm(bpm) if bpm else None,
        _lire_tonalite(tonalite) if tonalite else None,
        _lire_duree(duree) if duree else None,
    )


def saisir_mesures(dm, track, mesures: Mesures) -> list[str]:
    """Écrit la saisie en observations `manual`, qui court-circuitent l'arbitrage :
    sans elles, la relecture de l'artiste rendrait l'ancienne valeur. Rend ce qui a
    changé, en clair."""
    maintenant = datetime.now()
    changements = []

    def noter(champ: str, valeur) -> None:
        track.observations.append(
            Observation(field=champ, value=valeur, source="manual", seen_at=maintenant)
        )

    if mesures.bpm is not None:
        track.audio.bpm, track.audio.bpm_source = mesures.bpm, "manual"
        noter("bpm", mesures.bpm)
        changements.append(f"BPM = {mesures.bpm}")
    if mesures.tonalite is not None:
        note, mode, canonique = mesures.tonalite
        track.audio.key, track.audio.mode = note, mode
        track.audio.musical_key, track.audio.key_mode_source = canonique, "manual"
        if note is not None:
            noter("key", note)
        if mode is not None:
            noter("mode", mode)
        changements.append(f"Tonalité = {canonique}")
    if mesures.duree is not None:
        track.duration = mesures.duree
        noter("duration", mesures.duree)
        changements.append(f"Durée = {mesures.duree // 60}:{mesures.duree % 60:02d}")
    if changements:
        dm.save_track(track)
        logger.info(f"✏️ Saisie manuelle « {track.title} » : {', '.join(changements)}")
    return changements


def renommer(dm, track, titre: str) -> str:
    """Le nouveau titre, tel qu'en base ; lève si une autre fiche le porte."""
    titre = titre.strip()
    if not titre or titre == track.title:
        return track.title
    if not dm.rename_track(track.id, titre):
        raise SaisieInvalide(f"« {titre} » : une autre fiche de l'artiste porte déjà ce titre.")
    logger.info(f"🏷️ Renommé : #{track.id} « {track.title} » → « {titre} »")
    track.title = titre
    return titre


def saisir(dm, track, titre: str, mesures: Mesures) -> str:
    """Toute la saisie du crayon ; le titre d'abord, seul à pouvoir se refuser."""
    faits = [f"Titre = {renommer(dm, track, titre)}"] if titre.strip() else []
    return ", ".join([*faits, *saisir_mesures(dm, track, mesures)])


# ── Lien YouTube ──────────────────────────────────────────────────────────────
def lien_propose(track, artiste_courant: str) -> str:
    """Le lien de la fiche, sinon le meilleur de la recherche (RÉSEAU), même sous le
    seuil : c'est une proposition, l'utilisateur la valide. « » sans rien."""
    from src.utils.youtube_integration import youtube_integration
    from src.utils.youtube_utils import artiste_de_recherche

    if track.youtube_url:
        return track.youtube_url
    annee = str(track.release_date)[:4] if track.release_date else ""
    trouve = youtube_integration.get_youtube_link_for_track(
        artiste_de_recherche(track, track.artist.name if track.artist else artiste_courant),
        track.title,
        track.album,
        int(annee) if annee.isdigit() else None,
    )
    return trouve.get("url") or "" if trouve.get("type") == "direct" else ""


def poser_lien_youtube(dm, track, url: str) -> None:
    """Le lien choisi à la main : ni la recherche ni Genius ne l'écrasent. Vide :
    retour à la recherche. Choisir une vidéo refusée lève son refus."""
    from src.utils.youtube_integration import (
        clear_youtube_link,
        lien_youtube_valide,
        set_youtube_link,
    )

    url = url.strip()
    if not url:
        clear_youtube_link(dm, track)
        return
    video = lien_youtube_valide(url)
    if not video:
        raise SaisieInvalide(f"Lien YouTube invalide : {url!r}")
    corrections_fiches.oublier_video_refusee(track, video)
    set_youtube_link(dm, track, url)


# ── ✓ / ✖ sur une donnée de la fiche ──────────────────────────────────────────
SPOTIFY, DEEZER, VIDEO, LRC, CERTIF = "spotify", "deezer", "video", "lrc", "certif"

#: La nature d'un geste → celle de son refus en base.
_NATURE_DU_REFUS = {
    SPOTIFY: "id_spotify",
    DEEZER: "id_deezer",
    VIDEO: "video",
    LRC: "lrc",
    CERTIF: "certif",
}


@dataclass(frozen=True)
class RefusVu:
    """Un refus enregistré sur la fiche, tel qu'on le montre et qu'on le lève."""

    nature: str
    valeur: str  # la clé en base
    libelle: str
    a_la_main: bool


@dataclass(frozen=True)
class Decisions:
    """Ce qui est déjà tranché sur une fiche (lu en base, montré par la fiche)."""

    ids_acceptes: frozenset[str] = frozenset()
    refus: tuple[RefusVu, ...] = ()


RIEN_DE_TRANCHE = Decisions()


def _libelle_du_refus(nature: str, valeur: str) -> str:
    if nature == LRC:
        return "Paroles synchronisées refusées"
    if nature == CERTIF:
        try:
            corps, titre, palier, jour = json.loads(valeur)
        except ValueError:
            return valeur
        return " • ".join(x for x in (corps, palier.capitalize(), titre, jour) if x)
    return valeur


def decisions_de(track) -> Decisions:
    """Lecture seule."""
    vus: dict[tuple[str, str], RefusVu] = {}
    for nature, en_base in _NATURE_DU_REFUS.items():
        for r in corrections_fiches.refus_de(track, en_base):
            # Posé depuis deux lignes sœurs, un refus reste UN refus.
            cle = (nature, r["valeur"])
            a_la_main = r.get("origine") is None or (cle in vus and vus[cle].a_la_main)
            vus[cle] = RefusVu(nature, cle[1], _libelle_du_refus(*cle), a_la_main)
    return Decisions(frozenset(corrections_fiches.ids_acceptes(track)), tuple(vus.values()))


def confirmer(dm, track, nature: str, valeur: str) -> str:
    """✓ : l'ID Spotify est accepté, ou la vidéo devient le choix de l'utilisateur."""
    if nature == SPOTIFY:
        corrections_fiches.memoriser_id_accepte(track, valeur)
        return f"ID {valeur} accepté pour « {track.title} »"
    if nature == VIDEO:
        poser_lien_youtube(dm, track, f"https://www.youtube.com/watch?v={valeur}")
        return f"vidéo {valeur} confirmée pour « {track.title} »"
    raise ValueError(f"rien à confirmer pour {nature!r}")


def refuser(dm, artiste, track, nature: str, valeur=None) -> str:
    """✖ : la donnée part, avec ce qui en découlait, et ne revient pas."""
    from src.services.revue_actions import refuser_sur_la_fiche

    if nature == SPOTIFY:
        corrections_fiches.oublier_id_accepte(track, valeur)
    return refuser_sur_la_fiche(dm, artiste, track, nature, valeur)


def retablir(dm, track, nature: str, valeur: str, *, etait_refuse: bool) -> str:
    """Un clic sur une décision prise la défait. Un refus levé ne repose rien : la
    donnée revient au prochain run qui la trouve."""
    if etait_refuse:
        if not corrections_fiches.lever_refus(track, _NATURE_DU_REFUS[nature], valeur):
            raise LookupError("ce refus n'est plus enregistré")
        return f"refus levé sur « {track.title} » : la donnée revient si un run la retrouve"
    if nature == SPOTIFY:
        corrections_fiches.oublier_id_accepte(track, valeur)
        return f"ID {valeur} de nouveau à décider"
    if nature == VIDEO:
        from src.utils.youtube_integration import oublier_video

        oublier_video(dm, track, valeur)
        return f"vidéo {valeur} oubliée : retour à la recherche"
    raise ValueError(f"rien à rétablir pour {nature!r}")


# ── Parutions ─────────────────────────────────────────────────────────────────
def rattacher_parution(dm, track, titre: str, *, tiers: bool = False, credite: str = "") -> None:
    """Rattache la fiche à une parution, sans toucher son album repère. Un refus de
    ce disque, posé plus tôt, est levé."""
    from src.models import ReleaseObservation

    titre = titre.strip()
    if not titre:
        raise SaisieInvalide("Titre de la parution manquant.")
    corrections_fiches.oublier_parution_refusee(track, titre)
    dm.record_release_observations(
        track.id,
        [
            ReleaseObservation(
                title=titre,
                source="manual",
                credited_artist_name=credite.strip() or None,
                scope="appearance" if tiers else "own",
                confidence="confirmed",
            )
        ],
    )


def remplacantes(parutions: list[dict], release_id: int, album: str | None) -> list[dict]:
    """PUR. Les parutions qui peuvent devenir l'album repère quand `release_id`, qui
    l'est, est retirée. Vide si elle ne l'est pas."""
    from src.utils.title_matching import cle_album

    retiree = next((p for p in parutions if p["id"] == release_id), None)
    if retiree is None or not album or cle_album(retiree["title"]) != cle_album(album):
        return []
    return [p for p in parutions if p["id"] != release_id and p["scope"] == "own"]


def retirer_parution(dm, artiste, track, parution: dict, remplacement: int | None = None) -> str:
    """La fiche quitte le disque, qui se refuse : la discographie suivante ne la
    range plus là (geste du panneau, sœurs comprises)."""
    from src.services.revue_actions import sortir_du_disque

    return sortir_du_disque(dm, artiste, track, parution["id"], parution["title"], remplacement)


# ── Suppression ───────────────────────────────────────────────────────────────
def supprimer(
    dm, supprimes, artiste, track, sauvegarder: Callable[[], object] | None = None
) -> None:
    """Efface la fiche et ce qu'elle porte, et retient sa page Genius (sinon sa
    piste Deezer, sinon son titre) pour que la discographie ne la recrée pas. `sauvegarder` lève si la base n'a pu être copiée.
    """
    if sauvegarder is not None:
        sauvegarder()
    if not dm.delete_track(track.id):
        raise LookupError(f"« {track.title} » n'est plus en base")
    if not supprimes.add_deleted(
        artiste.name, track.genius_id, track.title, deezer_id=track.deezer_id
    ):
        logger.warning(f"Suppression de « {track.title} » non mémorisée : elle peut revenir")
    logger.info(f"🗑️ Morceau supprimé : {track.title}")
