"""« ↩ Rétablir » : défaire une correction du journal, ou rouvrir un « ✓ Normal ».

Chaque geste à l'envers vit à côté du correcteur qui l'a fait, dans le fichier de
sa famille ; `ANNULATIONS` les range par `type` d'annulation."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from src.services.panneau.correcteurs.certifs import _retablir_certif
from src.services.panneau.correcteurs.commun import PREFIXE_REGLE, Retablissement
from src.services.panneau.correcteurs.deezer import (
    _defaire_edition_deezer,
    _defaire_fiche_deezer,
    _defaire_lien_deezer,
    _retablir_lien_deezer,
)
from src.services.panneau.correcteurs.kworb import _defaire_fiche_kworb, _defaire_somme_kworb
from src.services.panneau.correcteurs.liens import _rendre_lien_propose
from src.services.panneau.correcteurs.lrc import _retablir_lrc
from src.services.panneau.correcteurs.mesures import _retablir_observations
from src.services.panneau.correcteurs.moteur import logger
from src.services.panneau.correcteurs.pages import _oublier_suppression, _reactiver_page
from src.services.panneau.correcteurs.spotify import (
    _compter_de_nouveau,
    _lever_refus_spotify,
    _partager_de_nouveau,
    _retablir_identite_derivee,
    _retablir_spotify,
    _retirer_id_pose,
)
from src.services.panneau.correcteurs.videos import _retablir_coupe, _retablir_video

# ── Rétablir ────────────────────────────────────────────────────────────────


def preuves_de_la_correction(correction: dict) -> dict:
    """Les preuves d'un cas SANS fiche, rangées au journal (`{}` sans elles)."""
    return (correction.get("annulation") or {}).get("preuves") or {}


def rouvrir_normal_de_regle(dm, correction: dict) -> str:
    """Rouvre un « ✓ Normal » posé par une RÈGLE qui ne vaut plus (DV1 levée
    par la règle C, 2026-11-19) : le verdict part, la correction est marquée
    défaite, le signalement revient (ses preuves sont au journal) — le cas
    retourne au correcteur, qui l'arbitre selon les règles d'aujourd'hui.
    Contrairement à `retablir`, il n'est PAS rendu à l'humain."""
    if correction["action"] != f"{PREFIXE_REGLE}normal":
        raise ValueError(f"pas un « ✓ Normal » de règle : {correction['action']}")
    cle = correction["cle"]
    preuves = preuves_de_la_correction(correction)
    if not preuves:
        raise ValueError(f"preuves absentes du journal : {cle[:80]}")
    dm.annuler_verdict(correction["artist_id"], correction["detecteur"], cle)
    dm.ajouter_signalement(
        correction["artist_id"],
        correction["detecteur"],
        cle,
        track_id=correction["track_id"],
        morceau=correction["morceau"],
        motif=correction["motif"],
        preuves=preuves,
    )
    dm.marquer_correction_rouverte(correction["id"])
    return f"« {correction['morceau']} » rouvert"


def _rendre_a_l_humain(r: Retablissement) -> str:
    """Défaire le « ✓ Normal » d'une règle, c'est RENDRE le cas à l'humain : le
    verdict part, rien ne le remplace, et la règle ne le reprend plus
    (`_rendus_a_l_humain` lit le journal des corrections rétablies)."""
    r.dm.annuler_verdict(r.artiste.id, r.correction["detecteur"], r.correction["cle"])
    return f"« {r.correction['morceau']} » rendu à l'humain (règle défaite)"


@dataclass(frozen=True)
class Annulation:
    """`sans_fiche` : le geste retrouve lui-même ce qu'il défait, la fiche de la
    correction peut manquer à la discographie chargée. `clot` : le cas est
    ensuite marqué « normal », sinon la passe suivante referait la correction."""

    defaire: Callable[[Retablissement], str]
    sans_fiche: bool = False
    clot: bool = True


#: `type` d'une annulation du journal → comment la défaire. → garde :
#: `tests/test_annulations.py` (chaque type qu'un correcteur écrit y est).
ANNULATIONS: dict[str, Annulation] = {
    "certif": Annulation(_retablir_certif),
    "compteur_separe": Annulation(_partager_de_nouveau),
    "compteur_spotify": Annulation(_compter_de_nouveau),
    "coupe": Annulation(_retablir_coupe),
    "delie_deezer": Annulation(_retablir_lien_deezer),
    "identite_derivee": Annulation(_retablir_identite_derivee),
    "lrc": Annulation(_retablir_lrc),
    "observations": Annulation(_retablir_observations),
    "pose_spotify": Annulation(_retirer_id_pose),
    "refus_spotify": Annulation(_lever_refus_spotify),
    "spotify": Annulation(_retablir_spotify),
    # Une piste Deezer « absente » n'avait pas de fiche : l'annulation la retrouve.
    "fiche_deezer": Annulation(_defaire_fiche_deezer, sans_fiche=True),
    "lien_deezer": Annulation(_defaire_lien_deezer, sans_fiche=True),
    "edition_deezer": Annulation(_defaire_edition_deezer, sans_fiche=True),
    "fiche_kworb": Annulation(_defaire_fiche_kworb, sans_fiche=True),
    "somme_kworb": Annulation(_defaire_somme_kworb, sans_fiche=True),
    "lien": Annulation(_rendre_lien_propose, sans_fiche=True),
    "videos": Annulation(_retablir_video, sans_fiche=True),
    # Désactivée, la page n'est plus chargée ; supprimée, elle n'est plus là.
    "page_desactivee": Annulation(_reactiver_page, sans_fiche=True),
    "page_supprimee": Annulation(_oublier_suppression, sans_fiche=True),
    # Un « ✓ Normal » ne touche aucune fiche (DV1 : version Deezer sans page).
    "verdict": Annulation(_rendre_a_l_humain, sans_fiche=True, clot=False),
}


def retablir(dm, artiste, correction: dict) -> str:
    """Défait une correction du journal et marque son cas « normal » (sinon la
    passe suivante la referait). Lève si la fiche n'est plus là."""
    nature = correction["annulation"].get("type")
    geste = ANNULATIONS.get(nature)
    track = next((t for t in artiste.tracks or [] if t.id == correction["track_id"]), None)
    if track is None and not (geste and geste.sans_fiche):
        raise LookupError("la fiche n'est plus dans la discographie chargée")
    if geste is None:
        raise ValueError(f"correction de type inconnu : {nature!r}")
    compte_rendu = geste.defaire(Retablissement(dm, artiste, correction, track))
    dm.marquer_correction_retablie(correction["id"])
    if geste.clot:
        dm.trancher_cas(
            artiste.id,
            correction["detecteur"],
            correction["cle"],
            morceau=correction["morceau"],
            motif=correction["motif"],
            note="correction automatique rétablie",
        )
    logger.info(f"À trancher — {compte_rendu}")
    return compte_rendu
