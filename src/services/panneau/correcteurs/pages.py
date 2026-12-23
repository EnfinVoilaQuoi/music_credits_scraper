"""Pages « Non-Music » : désactiver ou supprimer."""

from __future__ import annotations

from src.services.panneau.correcteurs.commun import PREFIXE_REGLE
from src.services.panneau.modele import Cas

#: Motif d'une page « Non-Music » désactivée (celui des désactivations à la main).
MOTIF_NON_MUSIQUE = "non_musique"


def _desactiver_non_musique(dm, track, cas: Cas, *, artiste) -> tuple[str, dict]:
    """Page « Non-Music » jamais sortie (sketch, page sans texte) : désactivée,
    motif `non_musique`, origine de règle — réversible."""
    from src.utils.disabled_tracks_manager import DisabledTracksManager

    DisabledTracksManager().desactiver(
        artiste.name, [track.id], MOTIF_NON_MUSIQUE, f"{PREFIXE_REGLE}{cas.detecteur}"
    )
    return f"« {track.title} » désactivée", {"type": "page_desactivee", "track_id": track.id}


def _supprimer_non_musique(dm, track, cas: Cas, *, artiste) -> tuple[str, dict]:
    """Page « Non-Music » qui est un TEXTE (entretien, article, liste, sample) :
    supprimée et notée supprimée, comme dans l'IHM — la discographie ne la
    recrée pas. Rétablir l'ôte de la liste : la discographie suivante la
    recrée depuis Genius."""
    from src.utils.deleted_tracks_manager import DeletedTracksManager

    if not track.genius_id:
        raise LookupError("page sans ID Genius : rien ne la ferait revenir")
    DeletedTracksManager().add_deleted(artiste.name, track.genius_id, track.title)
    dm.delete_track(track.id)
    return f"« {track.title} » supprimée (texte, pas un morceau)", {
        "type": "page_supprimee",
        "genius_id": track.genius_id,
        "titre": track.title,
    }
