"""Retirer une certification d'un autre titre, et la refuser."""

from __future__ import annotations

from src.services.panneau.correcteurs.commun import Retablissement
from src.services.panneau.modele import Cas


def _corriger_certif(dm, track, cas: Cas) -> tuple[str, dict]:
    from src.utils.corrections_fiches import cle_certif, memoriser_certif_refusee

    entree = cas.preuves["certification"]
    # Mémorisée d'abord : `apply_certifications` ne la rattachera plus.
    memoriser_certif_refusee(track, entree, origine=f"regle:{cas.detecteur}")
    cle = cle_certif(entree)
    track.certs.entries = [e for e in track.certs.entries if cle_certif(e) != cle]
    dm.record_certifications(track.id, track.certs.entries, track.certs.album_entries)
    return (
        f"{entree.get('body')} {entree.get('certification')} de « {entree.get('title')} » "
        f"retirée de « {track.title} »",
        {"type": "certif", "entree": entree},
    )


def _retablir_certif(r: Retablissement) -> str:
    from src.utils.corrections_fiches import oublier_certif_refusee

    track, entree = r.track, r.annulation["entree"]
    oublier_certif_refusee(track, entree)
    track.certs.entries = [*track.certs.entries, entree]
    r.dm.record_certifications(track.id, track.certs.entries, track.certs.album_entries)
    return f"{entree.get('body')} {entree.get('certification')} rétablie sur « {track.title} »"
