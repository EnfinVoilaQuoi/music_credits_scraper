"""Alias, formations et profils Genius proposés, et les témoins qui les jugent."""

from __future__ import annotations

import json
import re

from src.services.panneau.modele import DECISION, INFORMATION, RUN
from src.utils.title_matching import normalize_name


def _profils_a_trancher(data_manager, artiste) -> list:
    """`profils_genius.paires_a_trancher` sur la base du `DataManager` ; rien
    sans brut lisible (un worktree sans données, une base de test)."""
    from src.utils.donnees_lues import DonneesAbsentes
    from src.utils.profils_genius import paires_a_trancher

    # Une fenêtre de test passe un faux gestionnaire, sans base sur disque.
    db_path = getattr(data_manager, "db_path", None)
    if artiste.id is None or db_path is None:
        return []
    try:
        return paires_a_trancher(db_path, artiste.id)
    except DonneesAbsentes:
        return []


def profils_genius(ctx):
    """Deux profils Genius sous le même nom affiché (« Leoh » / « Leoh (FRA) »)
    que le juge (`profils_genius.juger_paire`) ne tranche pas : une personne ou
    deux ? Décision utilisateur 2026-12-18 : au panneau, avec le contexte (rôles
    et artistes principaux communs, formation, profils vides). « 👤 Même
    personne » les réunit (décision humaine dans `data/corrections/profils_genius.json`),
    « ≠ Deux personnes » les garde à part. Un profil que le brut n'a pas encore
    lu fait un cas « à faire par un run » (`scripts/reunir_profils_genius.py
    --relire`)."""
    cas = []
    for p in ctx.profils_a_trancher:
        (a, b), (na, nb) = p["ids"], p["noms"]
        cas.append(
            (
                f"{na} ({a}) / {nb} ({b})",
                p["motif"],
                {
                    "ids": [a, b],
                    "noms": [na, nb],
                    "kind": f"{a}|{b}",
                    "profil_non_lu": p["profil_non_lu"],
                },
            )
        )
    return cas


def nature_profils_genius(preuves, ctx) -> str:
    return RUN if preuves.get("profil_non_lu") else DECISION


# ── Détecteurs d'ARTISTE ────────────────────────────────────────────────────


def interpretes(track) -> set[str]:
    """Noms normalisés des interprètes de la fiche : principal et invités."""
    noms = ",".join([track.primary_artist_name or "", *track.featured_artists_list])
    return {
        normalize_name(n)
        for n in re.split(r",|&|\band\b|\bx\b|\bfeat\.?", noms, flags=re.IGNORECASE)
        if n.strip()
    }


def _noms_de_la_disco(ctx) -> frozenset[str]:
    """Tous les noms normalisés que la discographie porte : interprètes,
    invités et personnes créditées, quel que soit le rôle."""

    def fabriquer():
        noms = set()
        for t in ctx.disco:
            noms |= interpretes(t)
            noms.update(normalize_name(c.name) for c in t.credits or [] if c.name)
        return frozenset(noms)

    return ctx.memo("noms_de_la_disco", fabriquer)


def nature_lien_propose(preuves, ctx) -> str:
    """Q1 (décision utilisateur 2026-10-31) : un alias ou une formation proposé
    dont le nom n'apparaît sur AUCUNE fiche de l'artiste (ni crédit, ni
    interprète, ni invité ; nom normalisé égal) ne change aucune donnée tant
    qu'il n'est pas confirmé : pour information. Recalculé à chaque analyse —
    le nom apparu, le lien redevient une décision."""
    nom = normalize_name(preuves.get("nom") or "")
    return DECISION if nom and nom in _noms_de_la_disco(ctx) else INFORMATION


def liens_proposes(ctx):
    """Alias et formations PROPOSÉS par MusicBrainz / Discogs, pas encore
    arbitrés dans la fenêtre « Groupes »."""
    return [
        (
            r.related_name,
            f"{'formation' if r.kind != 'alias' else 'alias'} proposé"
            + (f" ({r.detail})" if r.detail else "")
            + " — à arbitrer dans « Groupes »",
            {"nom": r.related_name, "kind": r.kind},
        )
        for r in ctx.relations_proposees
    ]


def natures_des_formations(data_manager, relations) -> dict:
    """La nature de chaque formation proposée sans nature : celle déjà choisie
    chez un autre membre, sinon la règle mesurée hors ligne
    (`formations_genius.mesurer_nature`) ; absente si rien à mesurer."""
    from src.services.formations_genius import mesurer_nature
    from src.utils.formations_genius import Nature

    natures, index = {}, None
    for rel in relations:
        if rel.kind != "member_of" or rel.formation:
            continue
        connue = data_manager.nature_connue_pour(rel.related_name, humaine=True)
        if connue:
            verdict = Nature(connue, "nature déjà choisie chez un autre membre")
        else:
            if index is None:
                from src.utils.formations_membres import index_du_brut

                index = index_du_brut()
            verdict = mesurer_nature(data_manager, rel.related_name, index_membres=index)
        if verdict is not None:
            natures[rel.related_name] = verdict
    return natures


def _page_discogs(discogs_id) -> dict | None:
    """La page d'artiste Discogs `discogs_id` lue dans le brut (lecture seule)."""
    from src.persistence import brut

    if not discogs_id:
        return None
    adresse = f"https://api.discogs.com/artists/{int(discogs_id)}"
    for requete, corps in brut.dernieres_lectures("discogs", adresse).items():
        if requete.split("?")[0] != adresse:
            continue
        try:
            page = json.loads(corps)
        except ValueError:
            return None
        return page if isinstance(page, dict) else None
    return None


def temoins_des_liens(data_manager, artiste):
    """Les noms sûrs de l'artiste et de ses membres CONFIRMÉS (alias confirmés
    ou gardés pour info, page Discogs du brut) — les témoins des règles des
    liens proposés (`utils.liens_proposes`). Lectures seules."""
    from src.utils.liens_proposes import TemoinsLiens, cle, personne

    def de_la_base(nom: str):
        membre = data_manager.get_artist_by_name(nom)
        if membre is None or not membre.id:
            return personne(nom)
        return personne(
            membre.name,
            data_manager.get_artist_relations(membre.id, status=None),
            _page_discogs(membre.discogs_id),
        )

    relations = data_manager.get_artist_relations(artiste.id, status=None)
    t = TemoinsLiens(personne(artiste.name, relations, _page_discogs(artiste.discogs_id)))
    vus = set()
    for r in relations:
        if r.kind == "has_member" and r.status == "confirmed" and cle(r.related_name) not in vus:
            vus.add(cle(r.related_name))
            t.a_des_membres = True
            t.membres.append(de_la_base(r.related_name))
    noms_par_id = {a.id: a.name for a in data_manager.artistes_de_la_base()}
    for lien in data_manager.liens_de_formation(artiste.name):
        nom = noms_par_id.get(lien["artist_id"])
        if not nom:
            continue
        t.membres_par_leur_lien.add(cle(nom))
        if cle(nom) not in vus:
            vus.add(cle(nom))
            t.membres.append(de_la_base(nom))
    t.membres_proposes = [
        r.related_name for r in relations if r.kind == "has_member" and r.status == "proposed"
    ]
    if len(t.membres_proposes) >= 2:
        t.personnes_de_la_base = [
            personne(a.name, data_manager.get_artist_relations(a.id, status=None))
            for a in data_manager.artistes_de_la_base()
            if a.id != artiste.id
        ]
        # Le plus riche en noms d'abord : Mac Miller plutôt que son alias
        # Delusional Thomas, qui porte les mêmes noms.
        t.personnes_de_la_base.sort(key=lambda p: (-len(p.forts), p.nom))
    return t


def formations_prouvees_par_genius(data_manager, artiste, relations) -> dict:
    """R4 (décision utilisateur 2026-11-13) : pour chaque formation PROPOSÉE
    sans nature, l'ID que la liste Genius du membre (brut) donne en artiste
    principal — le même que celui déjà posé sur le lien, s'il en a un (sinon
    rien : deux ID, l'humain) —, et la nature que la règle mesure avec lui
    (nature déjà choisie chez un autre membre d'abord). Lectures seules."""
    from src.services.formations_genius import id_prouve_par_le_membre, mesurer_nature
    from src.utils.formations_genius import Nature

    prouvees, index = {}, None
    for rel in relations:
        if rel.kind != "member_of" or rel.formation:
            continue
        trouve = id_prouve_par_le_membre(artiste.genius_id, rel.related_name)
        if trouve is None or (rel.genius_id and int(rel.genius_id) != trouve.genius_id):
            continue
        connue = data_manager.nature_connue_pour(rel.related_name, humaine=True)
        if connue:
            verdict = Nature(connue, "nature déjà choisie chez un autre membre")
        else:
            if index is None:
                from src.utils.formations_membres import index_du_brut

                index = index_du_brut()
            verdict = mesurer_nature(
                data_manager, rel.related_name, index_membres=index, formation_id=trouve.genius_id
            )
        prouvees[rel.related_name] = (trouve.genius_id, trouve.pages, verdict)
    return prouvees
