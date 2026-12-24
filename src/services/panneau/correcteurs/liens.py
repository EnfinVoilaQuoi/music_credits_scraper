"""Confirmer, taire ou refuser un alias ou une formation."""

from __future__ import annotations

from src.services.panneau.correcteurs.commun import PREFIXE_REGLE, Retablissement, _contexte_action
from src.services.panneau.modele import Cas


def _confirmer_lien(_dm, _track, cas: Cas, *, artiste) -> tuple[str, dict]:
    """Confirme un alias proposé — l'action du panneau ; rétablir le remet
    « proposé »."""
    from src.services import revue_actions

    ctx = _contexte_action(_dm, artiste)
    compte_rendu = revue_actions._statut_lien("confirmed")(ctx, cas)
    return compte_rendu, {
        "type": "lien",
        "nom": cas.preuves["nom"],
        "kind": cas.preuves["kind"],
    }


def _statut_de_regle(statut: str):
    """Tait (`info`, le statut des états civils) ou refuse un lien proposé
    (`utils.liens_proposes.juger`, 2026-11-22) ; rétablir le remet « proposé »."""

    def corriger_lien(dm, _track, cas: Cas, *, artiste) -> tuple[str, dict]:
        nom, kind = cas.preuves["nom"], cas.preuves["kind"]
        if not dm.set_relation_status(artiste.id, nom, kind, statut):
            raise LookupError(f"lien « {nom} » introuvable")
        geste = "gardé pour info" if statut == "info" else "refusé"
        return f"« {nom} » {geste}", {"type": "lien", "nom": nom, "kind": kind}

    return corriger_lien


def _confirmer_formation_genius(dm, track, cas: Cas, *, artiste) -> tuple[str, dict]:
    """R4 : pose l'ID Genius de la formation que les morceaux du membre
    prouvent (`id_prouve_par_le_membre`, relu au moment d'écrire), puis la
    confirme comme `_confirmer_formation` — sa nature mesurée avec cet ID."""
    from src.services.formations_genius import id_prouve_par_le_membre

    nom = cas.preuves["nom"]
    trouve = id_prouve_par_le_membre(artiste.genius_id, nom)
    if trouve is None:
        raise LookupError(f"« {nom} » : plus aucun morceau du membre ne la prouve")
    avant = next(
        (
            r.genius_id
            for r in dm.get_artist_relations(artiste.id, status="proposed")
            if r.kind == "member_of" and r.related_name == nom
        ),
        None,
    )
    if not dm.poser_genius_id_formation(artiste.id, nom, "member_of", trouve.genius_id):
        raise LookupError(f"lien « {nom} » introuvable")
    compte_rendu, annulation = _confirmer_formation(dm, track, cas, artiste=artiste)
    annulation = {**annulation, "genius_id_avant": avant}
    return f"{compte_rendu} — ID Genius {trouve.genius_id}", annulation


def _confirmer_formation(dm, _track, cas: Cas, *, artiste) -> tuple[str, dict]:
    """Confirme une formation que MusicBrainz et Discogs donnent : la nature déjà
    choisie pour elle chez un autre membre, sinon celle que mesure la règle
    (`formations_genius.mesurer_nature`, 2026-11-12), sinon « collectif ». La
    nature est notée posée par règle (`formation_origine`). Un lien
    `has_member` n'a pas de nature (il ne réunit rien). Rétablir rend le lien
    « proposé », sans la nature posée ici."""
    from src.services.formations_genius import mesurer_nature

    nom, kind = cas.preuves["nom"], cas.preuves["kind"]
    nature, origine = None, None
    if kind == "member_of":
        mesure = mesurer_nature(dm, nom)
        nature, origine = dm.nature_connue_pour(nom, humaine=True), f"{PREFIXE_REGLE}nature_connue"
        if nature is None and mesure is not None:
            if mesure.nature is None:
                raise LookupError(f"nature de « {nom} » indécise : {mesure.motif}")
            nature, origine = mesure.nature, f"{PREFIXE_REGLE}nature_genius"
        if nature is None:
            nature, origine = "collectif", f"{PREFIXE_REGLE}formation_mb_et_discogs"
    relation = next(
        (
            r
            for r in dm.get_artist_relations(artiste.id, status="proposed")
            if r.kind == kind and r.related_name == nom
        ),
        None,
    )
    if relation is None:
        raise LookupError(f"lien « {nom} » introuvable")
    if relation.formation:  # nature déjà choisie sur le lien : elle reste
        nature = origine = None
    posee = bool(nature)
    if not dm.set_relation_status(
        artiste.id, nom, kind, "confirmed", formation=nature, origine=origine
    ):
        raise LookupError(f"lien « {nom} » introuvable")
    return (
        f"« {nom} » confirmé" + (f" ({nature})" if nature else ""),
        {"type": "lien", "nom": nom, "kind": kind, "nature_posee": posee},
    )


def _rendre_lien_propose(r: Retablissement) -> str:
    dm, artiste, annulation = r.dm, r.artiste, r.annulation
    if not dm.set_relation_status(
        artiste.id,
        annulation["nom"],
        annulation["kind"],
        "proposed",
        effacer_nature=bool(annulation.get("nature_posee")),
        # Écriture de règle : une nature choisie à la main entre-temps reste.
        origine=f"{PREFIXE_REGLE}retablir",
    ):
        raise LookupError(f"lien « {annulation['nom']} » introuvable")
    if "genius_id_avant" in annulation:
        dm.poser_genius_id_formation(
            artiste.id, annulation["nom"], annulation["kind"], annulation["genius_id_avant"]
        )
    return f"« {annulation['nom']} » rendu « proposé »"
