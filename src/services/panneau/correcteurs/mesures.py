"""Retirer les mesures SongBPM et GetSongBPM d'un autre enregistrement."""

from __future__ import annotations

from src.services.panneau.correcteurs.commun import PREFIXE_REGLE, Retablissement
from src.services.panneau.modele import Cas


def _corriger_songbpm(dm, track, cas: Cas) -> tuple[str, dict]:
    from src.utils.corrections_fiches import refuser_pages_retirees

    retirees: list[dict] = []
    n = dm.retirer_mesures_songbpm(track.id, retirees=retirees)
    if not n:
        raise LookupError("plus aucune mesure SongBPM sur la fiche")
    # La page d'où venaient les mesures n'est plus reposée au run suivant.
    refuser_pages_retirees(track, retirees, origine=f"regle:{cas.detecteur}")
    return (
        f"{n} mesure(s) SongBPM retirée(s) de « {track.title} » — {cas.motif}",
        {"type": "observations", "observations": retirees},
    )


def _corriger_champs_songbpm(dm, track, cas: Cas) -> tuple[str, dict]:
    """Les champs SongBPM que désigne le cas (`preuves["champs"]` : toute la
    mesure, ou la DURÉE seule d'une coupe du même morceau — décision
    utilisateur 2026-10-30) partent de la fiche (lignes sœurs comprises), et
    leurs VALEURS sont refusées (`mesure_songbpm`) : aucune page n'était gardée
    avant le 2026-10-27, refuser la page ne tenait pas. Toute la mesure
    emporte aussi le refus de sa page, quand elle est connue."""
    from src.utils.corrections_fiches import (
        CHAMPS_MESURE_SONGBPM,
        memoriser_mesure_songbpm_refusee,
        pages_des_observations,
        refuser_pages_retirees,
    )

    champs = tuple(c for c in cas.preuves.get("champs") or () if c in CHAMPS_MESURE_SONGBPM)
    if not champs:
        raise LookupError("aucun champ SongBPM désigné")
    origine = f"{PREFIXE_REGLE}{cas.detecteur}"
    retirees: list[dict] = []
    tout = set(champs) == set(CHAMPS_MESURE_SONGBPM)
    n = dm.retirer_mesures_songbpm(track.id, retirees=retirees, champs=None if tout else champs)
    if not n:
        raise LookupError("plus aucune mesure SongBPM à retirer sur la fiche")
    propres = [o for o in retirees if o["track_id"] == track.id]
    mesure = {o["field"]: o["value"] for o in propres if o["field"] in champs}
    pages = pages_des_observations(propres)
    memoriser_mesure_songbpm_refusee(
        track, mesure, origine=origine, page=pages[0] if pages else None
    )
    if tout:
        refuser_pages_retirees(track, retirees, origine=origine)
    quoi = "mesure(s) SongBPM" if tout else f"{', '.join(champs)} SongBPM"
    return (
        f"{n} {quoi} retirée(s) de « {track.title} » — {cas.motif}",
        {"type": "observations", "observations": retirees, "mesure_songbpm": mesure},
    )


def _corriger_getsongbpm(dm, track, cas: Cas) -> tuple[str, dict]:
    """Les mesures GetSongBPM de la fiche partent (lignes sœurs comprises), et
    la chanson GetSongBPM d'où elles venaient est refusée — quand elle est
    connue (`getsongbpm_page`, observée depuis le 2026-10-29)."""
    from src.utils.corrections_fiches import refuser_pages_retirees

    retirees: list[dict] = []
    n = dm.retirer_mesures_songbpm(track.id, retirees=retirees, source="getsongbpm")
    if not n:
        raise LookupError("plus aucune mesure GetSongBPM sur la fiche")
    refuser_pages_retirees(track, retirees, origine=f"regle:{cas.detecteur}")
    return (
        f"{n} mesure(s) GetSongBPM retirée(s) de « {track.title} » — {cas.motif}",
        {"type": "observations", "observations": retirees},
    )


def _retablir_observations(r: Retablissement) -> str:
    from src.utils.corrections_fiches import (
        oublier_mesure_songbpm_refusee,
        oublier_page_getsongbpm_refusee,
        oublier_page_songbpm_refusee,
        pages_des_observations,
        pages_getsongbpm_des_observations,
    )

    track, observations = r.track, r.annulation.get("observations")
    # Mesures SongBPM rétablies : leur page n'est plus refusée.
    for page in pages_des_observations(observations):
        oublier_page_songbpm_refusee(track, page)
    for page in pages_getsongbpm_des_observations(observations):
        oublier_page_getsongbpm_refusee(track, page)
    if r.annulation.get("mesure_songbpm"):
        oublier_mesure_songbpm_refusee(track, r.annulation["mesure_songbpm"])
    n = r.dm.restaurer_observations(observations or [])
    return f"{n} mesure(s) rétablie(s) sur « {track.title} »"
