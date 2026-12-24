"""ID Spotify : retirer, poser, refuser ; compteurs partagés ; identité dérivée."""

from __future__ import annotations

from src.services.panneau.correcteurs.commun import PREFIXE_REGLE, Retablissement
from src.services.panneau.modele import Cas


def _corriger_spotify(dm, track, cas: Cas) -> tuple[str, dict]:
    from src.utils.corrections_fiches import memoriser_id_refuse
    from src.utils.spotify_audit import rejeter_spotify_id

    sid = cas.preuves.get("spotify_id")
    if not sid or sid not in {track.spotify_id, *(track.spotify_ids or [])}:
        raise LookupError("la fiche ne porte plus cet ID Spotify")
    from src.utils.spotify_identity import est_accepte

    if est_accepte(track, sid):
        # Une règle ne défait pas un geste humain : Kery James « Le Ghetto
        # Français (version acoustique) », ID accepté à la main, retiré par
        # `compteur_partage` à cause d'une observation Kworb périmée sur la page
        # d'Ideal J (2026-11-14).
        raise LookupError("ID accepté à la main : pas de retrait par une règle")
    from src.utils.track_repository import TrackRepository

    # Le rapport du retrait ne garde que (champ, source) : les VALEURS, de quoi
    # rétablir, se lisent avant.
    liees = TrackRepository.SOURCES_LIEES_A_L_ID_SPOTIFY
    retirees = [
        {
            "track_id": track.id,
            "field": o.field,
            "source": o.source,
            "value": o.value,
            "confidence": o.confidence,
            "seen_at": str(o.seen_at) if o.seen_at else None,
        }
        for o in dm.get_artist_observations(track.artist.id).get(track.id, [])
        if o.source in liees
    ]
    # Mémorisé d'abord, avec son origine : le gate ne le reposera plus.
    memoriser_id_refuse(track, sid, origine=f"{PREFIXE_REGLE}{cas.detecteur}")
    rejeter_spotify_id(dm, track, sid)
    return (
        f"ID Spotify {sid} retiré de « {track.title} » — {cas.motif}",
        {"type": "spotify", "spotify_id": sid, "observations": retirees},
    )


def _poser_id(dm, track, cas: Cas) -> tuple[str, dict]:
    from src.utils.spotify_identity import valider_identite

    sid = cas.preuves["spotify_id_propose"]
    if track.spotify_id:
        raise LookupError("la fiche porte déjà un ID Spotify")
    # Revalidé AU MOMENT D'ÉCRIRE (gate strict) : tout site qui pose un ID passe
    # par le gate (`TestToutProducteurPasseParLeGate`), la politique n'en tient pas lieu.
    if not valider_identite(track, sid, lire_album=lambda _sid: None):
        raise LookupError(f"l'ID {sid} ne passe plus le contrôle d'identité")
    if not dm.update_track_spotify_id(track.id, sid, source=cas.preuves.get("source") or "regle"):
        raise LookupError(f"l'ID {sid} n'a pas pu être posé")
    track.spotify_id = sid
    return (
        f"ID Spotify {sid} posé sur « {track.title} »",
        {"type": "pose_spotify", "spotify_id": sid},
    )


def _refuser_id(dm, track, cas: Cas) -> tuple[str, dict]:
    from src.utils.corrections_fiches import memoriser_id_refuse

    sid = cas.preuves["spotify_id_propose"]
    memoriser_id_refuse(track, sid, origine=f"{PREFIXE_REGLE}{cas.detecteur}")
    return (
        f"ID Spotify {sid} refusé pour « {track.title} »",
        {"type": "refus_spotify", "spotify_id": sid},
    )


def _partager_compteur(dm, track, cas: Cas) -> tuple[str, dict]:
    """Le compteur Spotify de la fiche compte sur une autre (règle 2a) : son
    refus, lu par le verdict des streams ; l'ID et les observations restent."""
    from src.utils.corrections_fiches import memoriser_compteur_refuse

    sid = cas.preuves.get("spotify_id")
    if not sid or track.spotify_id != sid:
        raise LookupError("la fiche ne porte plus cet ID Spotify")
    avant = track.streams.spotify_streams
    memoriser_compteur_refuse(
        track,
        sid,
        origine=f"{PREFIXE_REGLE}{cas.detecteur}",
        porteuse=cas.preuves.get("autre_titre"),
    )
    if not dm.recalculer_streams(track.id):
        raise LookupError("recalcul des streams impossible")
    track.streams.spotify_streams = None
    return (
        f"compteur Spotify de « {track.title} » ({avant or 0:,}) compté sur l'autre fiche",
        {"type": "compteur_spotify", "spotify_id": sid},
    )


def _recompter(dm, track, cas: Cas) -> tuple[str, dict]:
    """Spotify a séparé deux compteurs (`compteur_separe`) : le refus de la règle
    2a tombe ; rétablir le repose."""
    from src.utils.corrections_fiches import oublier_compteur_refuse

    sid = cas.preuves.get("spotify_id")
    if not sid or track.spotify_id != sid:
        raise LookupError("la fiche ne porte plus cet ID Spotify")
    if not oublier_compteur_refuse(track, sid):
        raise LookupError("le compteur n'est plus compté ailleurs")
    if not dm.recalculer_streams(track.id):
        raise LookupError("recalcul des streams impossible")
    return (
        f"« {track.title} » compte de nouveau son compteur Spotify (séparé de l'autre fiche)",
        {
            "type": "compteur_separe",
            "spotify_id": sid,
            "porteuse": cas.preuves.get("autre_titre"),
        },
    )


def _retirer_identite_derivee(dm, track, cas: Cas) -> tuple[str, dict]:
    """L'ISRC et / ou l'ID Apple de l'autre page partent (`identite_derivee`),
    avec ce qui a été lu par eux (mesures ReccoBeats par l'ISRC, durée Apple) ;
    les observations sont lues AVANT, de quoi rétablir. Les deux se REFUSENT :
    l'ISRC seulement retiré revenait au run suivant (« Same Damn Time (Jeezy
    Remix) », 6 fois en décembre)."""
    from src.utils.corrections_fiches import memoriser_apple_refuse, memoriser_isrc_refuse

    isrc, apple = cas.preuves.get("isrc"), cas.preuves.get("apple_music_id")
    if isrc and (track.isrc or "").upper() != isrc:
        isrc = None
    if apple and str(track.apple_music_id or "") != apple:
        apple = None
    # Les éditions à l'ISRC de l'autre page lui sont RENDUES (`deplacer_edition`).
    autre = cas.preuves.get("autre")
    labels = {e["label"] for e in dm.get_track_editions(track.id)}
    editions = [lab for lab in cas.preuves.get("editions") or () if lab in labels]
    if not isrc and not apple and not editions:
        raise LookupError("la fiche ne porte plus cet ISRC, cet ID Apple ni ces éditions")
    # `clear_track_isrc` emporte les observations `isrc` et les mesures
    # ReccoBeats lues par l'ISRC ; `clear_track_apple_music_id` la durée Apple.
    sources = ({"apple_music"} if apple else set()) | ({"reccobeats"} if isrc else set())
    retirees = [
        {
            "track_id": track.id,
            "field": o.field,
            "source": o.source,
            "value": o.value,
            "confidence": o.confidence,
            "seen_at": str(o.seen_at) if o.seen_at else None,
        }
        for o in dm.get_artist_observations(track.artist.id).get(track.id, [])
        if o.source in sources or (isrc and o.field == "isrc")
    ]
    retraits = []
    if isrc:
        dm.clear_track_isrc(track.id)
        memoriser_isrc_refuse(track, isrc, origine=f"{PREFIXE_REGLE}{cas.detecteur}")
        retraits.append(f"ISRC {isrc}")
    if apple:
        dm.clear_track_apple_music_id(track.id)
        memoriser_apple_refuse(track, apple, origine=f"{PREFIXE_REGLE}{cas.detecteur}")
        retraits.append(f"ID Apple {apple}")
    deplacees = [lab for lab in editions if dm.deplacer_edition(track.id, lab, autre)]
    retraits += [f"édition « {lab} »" for lab in deplacees]
    if not retraits:
        raise LookupError("édition déjà notée sur l'autre fiche : rien ne bouge")
    return (
        f"{' et '.join(retraits)} retiré(s) de « {track.title} » — {cas.motif}",
        {
            "type": "identite_derivee",
            "isrc": isrc,
            "apple_music_id": apple,
            "observations": retirees,
            "editions": deplacees,
            "autre": autre,
        },
    )


def _retablir_spotify(r: Retablissement) -> str:
    from src.utils.corrections_fiches import oublier_id_refuse

    dm, track, sid = r.dm, r.track, r.annulation["spotify_id"]
    oublier_id_refuse(track, sid)
    if r.photo is not None:
        dm.reposer_photo(r.photo)
    else:
        dm.update_track_spotify_id(track.id, sid, source="retabli")
        dm.restaurer_observations(r.annulation.get("observations") or [])
    return f"ID Spotify {sid} rétabli sur « {track.title} »"


def _retirer_id_pose(r: Retablissement) -> str:
    from src.utils.spotify_audit import rejeter_spotify_id

    rejeter_spotify_id(r.dm, r.track, r.annulation["spotify_id"])
    return f"ID Spotify {r.annulation['spotify_id']} retiré de « {r.track.title} »"


def _lever_refus_spotify(r: Retablissement) -> str:
    from src.utils.corrections_fiches import oublier_id_refuse

    oublier_id_refuse(r.track, r.annulation["spotify_id"])
    return f"refus de l'ID {r.annulation['spotify_id']} levé pour « {r.track.title} »"


def _compter_de_nouveau(r: Retablissement) -> str:
    from src.utils.corrections_fiches import oublier_compteur_refuse

    dm, track = r.dm, r.track
    oublier_compteur_refuse(track, r.annulation["spotify_id"])
    if r.photo is not None:
        dm.reposer_photo(r.photo)
    dm.recalculer_streams(track.id)
    return f"compteur Spotify de nouveau compté sur « {track.title} »"


def _partager_de_nouveau(r: Retablissement) -> str:
    from src.utils.corrections_fiches import memoriser_compteur_refuse

    dm, track = r.dm, r.track
    memoriser_compteur_refuse(
        track,
        r.annulation["spotify_id"],
        origine=f"{PREFIXE_REGLE}compteur_partage",
        porteuse=r.annulation.get("porteuse"),
    )
    if r.photo is not None:
        dm.reposer_photo(r.photo)
    dm.recalculer_streams(track.id)
    return f"compteur Spotify de « {track.title} » compté de nouveau sur l'autre fiche"


def _retablir_identite_derivee(r: Retablissement) -> str:
    from src.utils.corrections_fiches import oublier_apple_refuse, oublier_isrc_refuse

    dm, track, annulation = r.dm, r.track, r.annulation
    isrc, apple = annulation.get("isrc"), annulation.get("apple_music_id")
    if isrc:
        oublier_isrc_refuse(track, isrc)
    if apple:
        oublier_apple_refuse(track, apple)
    if r.photo is not None:
        dm.reposer_photo(r.photo)
    else:
        if isrc:
            dm.fill_track_identities(track.id, isrc=isrc)
        if apple:
            dm.record_apple_music(track.id, apple)
        dm.restaurer_observations(annulation.get("observations") or [])
        for label in annulation.get("editions") or ():
            dm.deplacer_edition(annulation["autre"], label, track.id)
    return f"ISRC / ID Apple / éditions rétablis sur « {track.title} »"
