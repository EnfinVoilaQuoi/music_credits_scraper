"""Retirer un LRC, et refuser son texte."""

from __future__ import annotations

from src.services.panneau.modele import Cas

# ── Les corrections ─────────────────────────────────────────────────────────


def _corriger_lrc(dm, track, cas: Cas) -> tuple[str, dict]:
    from src.utils.corrections_fiches import memoriser_lrc_refuse

    lrc = track.lyrics.synced
    if not lrc:
        raise LookupError("la fiche n'a plus de LRC")
    # Mémorisé d'abord : le résolveur ne le retiendra plus, quelle que soit la
    # source qui le resservirait.
    memoriser_lrc_refuse(track, lrc, origine=f"regle:{cas.detecteur}")
    retirees: list[dict] = []
    dm.retirer_lrc(track.id, lrc, retirees=retirees)
    track.lyrics.synced = None
    track.lyrics.synced_source = None
    return (
        f"LRC retiré de « {track.title} » — {cas.motif}",
        {"type": "lrc", "lrc": lrc, "observations": retirees},
    )
