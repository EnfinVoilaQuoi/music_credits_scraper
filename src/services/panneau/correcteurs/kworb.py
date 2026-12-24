"""Lignes Kworb : créditer un tiers, créer la version, sommer la variante."""

from __future__ import annotations

from src.services.panneau.correcteurs.commun import (
    Retablissement,
    _contexte_action,
    _fiche_a_supprimer,
)
from src.services.panneau.modele import Cas


def _annulation_kworb(dm, artiste, titre: str, track_id, avant: int) -> dict:
    """L'annulation d'une fiche venue de Kworb. `creee` est None quand la décision
    a retrouvé une fiche déjà en base (`kworb_decisions._morceau_existant`) :
    « Rétablir » n'a alors rien à supprimer."""
    nees = {f["id"]: f for f in dm.fiches_nees_apres(artiste.id, avant)}
    creee = nees.get(track_id)
    return {
        "type": "fiche_kworb",
        "kworb_title": titre,
        "creee": track_id if creee else None,
        "genius_id": creee["genius_id"] if creee else None,
    }


def _kworb_tiers(dm, _track, cas: Cas, *, artiste) -> tuple[str, dict]:
    """Crée la fiche d'un remix par un tiers — la décision du panneau, telle
    quelle (`kworb_decisions.appliquer`, page Spotify lue). Rétablir supprime
    la fiche créée et rend la ligne à la proposition."""
    from src.services import revue_actions
    from src.utils.title_matching import normalize_title

    ctx = _contexte_action(dm, artiste)
    avant = dm.dernier_id_de_fiche()
    compte_rendu = revue_actions._kworb_decision("tiers")(ctx, cas)
    titre = cas.preuves["kworb_title"]
    decision = (
        revue_actions._kworb_links().load(artiste.name)["decisions"].get(normalize_title(titre), {})
    )
    return compte_rendu, _annulation_kworb(dm, artiste, titre, decision.get("track_id"), avant)


def _kworb_version(dm, _track, cas: Cas, *, artiste) -> tuple[str, dict]:
    """Crée la fiche à part d'une VERSION Kworb (`kworb_decisions`, voie
    « version », page Spotify lue). Rétablir la supprime, comme `_kworb_tiers`."""
    from src.services import revue_actions
    from src.utils.title_matching import normalize_title

    ctx = _contexte_action(dm, artiste)
    avant = dm.dernier_id_de_fiche()
    compte_rendu = revue_actions._kworb_decision("version")(ctx, cas)
    titre = cas.preuves["kworb_title"]
    decision = (
        revue_actions._kworb_links().load(artiste.name)["decisions"].get(normalize_title(titre), {})
    )
    return compte_rendu, _annulation_kworb(dm, artiste, titre, decision.get("track_id"), avant)


def _kworb_sommer(dm, _track, cas: Cas, *, artiste) -> tuple[str, dict]:
    """Somme la ligne Kworb à la fiche dont l'ID a la durée (`kworb_decisions`,
    voie « existant » vers le morceau existant, « edition » vers le socle).
    Avant, ce que l'écriture remplace est lu — le compteur Kworb de la fiche,
    l'ID qu'elle reçoit si elle n'en avait pas — de quoi rétablir."""
    from src.services import revue_actions

    preuves = cas.preuves
    existants = preuves.get("existants") or []
    if preuves.get("proposition") == "existant" and len(existants) == 1:
        voie, cible_id = "existant", existants[0][0]
    else:
        voie, cible_id = "edition", preuves.get("parent_track_id")
    fiche = next((t for t in artiste.tracks or [] if t.id == cible_id), None)
    if fiche is None:
        raise LookupError("la fiche visée n'est plus dans la discographie")
    avant = {fiche.spotify_id, *(fiche.spotify_ids or ())}
    compteurs = [
        {
            "track_id": fiche.id,
            "field": o.field,
            "source": o.source,
            "value": o.value,
            "confidence": o.confidence,
            "seen_at": str(o.seen_at) if o.seen_at else None,
        }
        for o in dm.get_artist_observations(fiche.artist.id).get(fiche.id, [])
        if o.field == "spotify_streams" and o.source == "kworb"
    ]
    compte_rendu = revue_actions._kworb_decision(voie)(_contexte_action(dm, artiste), cas)
    sid = preuves.get("spotify_id")
    apres = next((t for t in dm.get_artist_tracks(fiche.artist.id) if t.id == fiche.id), None)
    pose = (
        sid
        if apres is not None and sid not in avant and sid in {apres.spotify_id, *apres.spotify_ids}
        else None
    )
    return compte_rendu, {
        "type": "somme_kworb",
        "kworb_title": preuves["kworb_title"],
        "track_id": fiche.id,
        "spotify_id": pose,
        "observations": compteurs,
    }


def _defaire_fiche_kworb(r: Retablissement) -> str:
    from src.services import revue_actions

    dm, titre = r.dm, r.annulation["kworb_title"]
    creee = _fiche_a_supprimer(r.correction, dm.get_artist_tracks(r.artiste.id))
    if creee is not None:
        dm.delete_track(creee.id)
    revue_actions._kworb_links().oublier_decision(r.artiste.name, titre)
    return (
        f"« {titre} » : "
        + ("fiche retirée" if creee is not None else "aucune fiche n'avait été créée")
        + ", proposition rendue"
    )


def _defaire_somme_kworb(r: Retablissement) -> str:
    from src.services import revue_actions
    from src.utils.spotify_audit import rejeter_spotify_id

    dm, annulation, titre = r.dm, r.annulation, r.annulation["kworb_title"]
    fiche = next(
        (t for t in dm.discographie_reunie(r.artiste) if t.id == annulation["track_id"]),
        None,
    )
    if fiche is None:
        raise LookupError("la fiche sommée n'est plus là")
    if annulation.get("spotify_id"):
        rejeter_spotify_id(dm, fiche, annulation["spotify_id"])
    dm.forget_spotify_streams_observation(fiche.id, "kworb")
    dm.restaurer_observations(annulation.get("observations") or [])
    revue_actions._kworb_links().oublier_decision(r.artiste.name, titre)
    return f"« {titre} » : ligne retirée de « {fiche.title} »"
