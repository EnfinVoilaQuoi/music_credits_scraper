"""Pistes Deezer : créer, rattacher, noter l'édition, délier."""

from __future__ import annotations

from src.services.panneau.correcteurs.commun import (
    PREFIXE_REGLE,
    Retablissement,
    _contexte_action,
    _fiche_a_supprimer,
    _marquer_normal,
)
from src.services.panneau.detecteurs.analyse import charger_contexte, cibles_des_rattachements
from src.services.panneau.modele import Cas
from src.services.panneau.regles.deezer_fiches import (
    edition_du_meme_disque,
    fiche_de_l_edition_de_support,
    fiche_de_la_place_restante,
    fiche_de_la_prise,
    fiche_de_la_version,
    fiche_du_disque_aux_mots_pres,
    fiche_du_disque_d_un_autre_principal,
    fiche_du_meme_disque,
    fiche_generique_du_disque,
    fiche_sans_duree_du_disque,
    fiches_de_l_isrc,
    generique_du_disque_le_plus_ancien,
)
from src.utils import photo_fiches


def _deezer_appliquer(dm, _track, cas: Cas, *, artiste) -> tuple[str, dict]:
    """Crée la fiche d'une piste « absente », ou rattache une parution à
    confirmer — l'action du panneau, telle quelle (`creer_lignes`)."""
    from src.services import ecarts_deezer, revue_actions

    ctx = _contexte_action(dm, artiste)
    piste = cas.preuves["ecart"]["piste"]
    avant = dm.dernier_id_de_fiche()
    compte_rendu, photo = _photographie(
        dm, [cas.track_id], lambda: revue_actions._deezer_appliquer(ctx, cas)
    )
    if ecarts_deezer.a_verifier(compte_rendu):
        # Rien n'est écrit et personne n'a tranché : le cas reste ouvert (L6).
        raise LookupError(compte_rendu)
    if ecarts_deezer.sans_effet(compte_rendu):
        # Rien n'a changé : journalisé comme une correction, le cas revenait à
        # chaque run (« Bad Boys de Marseille, Pt. 2 », 8 fois, 2026-12-22).
        _marquer_normal(dm, artiste.id, cas)
        return compte_rendu, {"type": "verdict"}
    if cas.detecteur == "deezer_link_candidate":
        return compte_rendu, {
            "type": "lien_deezer",
            "track_id": cas.track_id,
            "ecart": cas.preuves["ecart"],
            "photo": photo,
        }
    # La fiche CRÉÉE, ou None : la piste pouvait être déjà en base. « Rétablir »
    # ne supprime que celle-là (`_fiche_a_supprimer`).
    creee = next(
        (
            f
            for f in dm.fiches_nees_apres(artiste.id, avant)
            if str(f["deezer_id"] or "") == str(piste.get("id"))
        ),
        None,
    )
    return compte_rendu, {
        "type": "fiche_deezer",
        "deezer_id": piste.get("id"),
        "creee": creee["id"] if creee else None,
        "genius_id": creee["genius_id"] if creee else None,
    }


def _deezer_rattacher_isrc(dm, _track, cas: Cas, *, artiste) -> tuple[str, dict]:
    from src.services import revue_actions

    ctx = _contexte_action(dm, artiste)
    isrc = str(cas.preuves["ecart"]["piste"].get("isrc") or "").upper()
    fiche = next((t for t in ctx.tracks.values() if t.isrc and str(t.isrc).upper() == isrc), None)
    annulation = {
        "type": "lien_deezer",
        "track_id": fiche.id if fiche else None,
        "ecart": cas.preuves["ecart"],
    }
    vises = [annulation["track_id"]]
    if fiche is None:
        # Rattachée aux fiches des MEMBRES (réédition de leurs albums solo
        # créditée à la formation) : chaque lien se défait chez son membre.
        annulation["membres"] = [
            {"artist_id": membre.id, "track_id": t.id}
            for membre, t in revue_actions.fiches_des_membres_a_l_isrc(dm, artiste, isrc)
        ]
        vises = [m["track_id"] for m in annulation["membres"]]
    compte_rendu, annulation["photo"] = _photographie(
        dm, vises, lambda: revue_actions._deezer_rattacher_isrc(ctx, cas)
    )
    return _lie(compte_rendu), annulation


def _fiche_designee(dm, artiste, cible_id: int | None):
    """La fiche que la règle a désignée (`Arbitrage.cible_id`), ou None sans
    désignation. Absente : `LookupError` — jamais une autre à sa place."""
    if cible_id is None:
        return None
    for t in artiste.tracks or []:
        if t.id == cible_id:
            return t
    for t in cibles_des_rattachements(charger_contexte(dm, artiste)):
        if t.id == cible_id:
            return t
    raise LookupError(f"la fiche #{cible_id} n'est plus dans la discographie")


def _deezer_rattacher_fiche(
    dm, _track, cas: Cas, *, artiste, cible_id: int | None = None
) -> tuple[str, dict]:
    """Rattache la piste « absente » à la fiche de son disque
    (`politiques_revue.fiche_du_meme_disque`) — le geste de
    `_deezer_rattacher_isrc`, la fiche désignée par le disque."""
    preuve = cas.preuves["ecart"]
    if (designee := _fiche_designee(dm, artiste, cible_id)) is not None:
        return _rattacher_a(dm, artiste, preuve, designee, "meme_disque")
    piste, album = preuve.get("piste") or {}, preuve.get("album") or {}
    disque = album.get("title")
    ctx = charger_contexte(dm, artiste)
    disco = ctx.disco
    fiche = (
        fiche_du_disque_d_un_autre_principal(piste, disque, disco)
        if preuve.get("matched_by") == "title_autre_principal"
        else None
    ) or (
        fiche_du_meme_disque(piste, disque, disco)
        or fiche_sans_duree_du_disque(piste, disque, cibles_des_rattachements(ctx))
        or fiche_de_la_place_restante(piste, album, ctx)
        or fiche_du_disque_aux_mots_pres(piste, disque, disco)
        or fiche_generique_du_disque(piste, disque, disco)
    )
    if fiche is None:
        # L'autre édition du disque vient de donner sa page à la fiche, dans la
        # même passe (La Fouine, *Aller Retour* et sa Digital Deluxe) : l'ISRC
        # qu'elle lui a apporté la désigne.
        memes = fiches_de_l_isrc(str(piste.get("isrc") or "").upper(), disco)
        fiche = memes[0] if len(memes) == 1 else None
    if fiche is None:
        raise LookupError("la fiche du disque n'est plus identifiable")
    return _rattacher_a(dm, artiste, preuve, fiche, "meme_disque")


def _deezer_rattacher_edition(
    dm, _track, cas: Cas, *, artiste, cible_id: int | None = None
) -> tuple[str, dict]:
    """A1 : rattache l'édition de support à sa fiche
    (`politiques_revue.fiche_de_l_edition_de_support`) — seconde page ou
    édition de diffusion notées en ÉDITION par `_renseigner_fiche`."""
    preuve = cas.preuves["ecart"]
    if (designee := _fiche_designee(dm, artiste, cible_id)) is not None:
        return _rattacher_a(dm, artiste, preuve, designee, "edition_de_support")
    disco = charger_contexte(dm, artiste).disco
    if cas.track_id is not None:
        # Parution à confirmer : le cas désigne sa fiche
        # (`_edition_a_la_duree_de_l_id_spotify`).
        fiche = next((t for t in disco if t.id == cas.track_id), None)
    else:
        trouvee = fiche_de_l_edition_de_support(preuve.get("piste") or {}, disco)
        fiche = trouvee[0] if trouvee else None
    if fiche is None:
        raise LookupError("la fiche de l'édition n'est plus identifiable")
    return _rattacher_a(dm, artiste, preuve, fiche, "edition_de_support")


def _deezer_rattacher_generique(
    dm, _track, cas: Cas, *, artiste, cible_id: int | None = None
) -> tuple[str, dict]:
    """Règle C (2) : rattache le générique d'une compilation (ou d'une
    réédition) à la fiche du disque le plus ancien
    (`politiques_revue.generique_du_disque_le_plus_ancien`)."""
    preuve = cas.preuves["ecart"]
    if (designee := _fiche_designee(dm, artiste, cible_id)) is not None:
        return _rattacher_a(dm, artiste, preuve, designee, "generique_plus_ancien")
    ctx = charger_contexte(dm, artiste)
    geste, fiche = generique_du_disque_le_plus_ancien(
        preuve.get("piste") or {},
        preuve.get("album") or {},
        ctx.disco,
        ctx.pistes_deezer_absentes,
    )
    if geste != "rattacher":
        raise LookupError("la fiche du générique n'est plus identifiable")
    return _rattacher_a(dm, artiste, preuve, fiche, "generique_plus_ancien")


def _deezer_rattacher_version(
    dm, _track, cas: Cas, *, artiste, cible_id: int | None = None
) -> tuple[str, dict]:
    """Règle C : rattache la version Deezer à la fiche qui la porte sous un
    autre libellé (`politiques_revue.fiche_de_la_version`)."""
    preuve = cas.preuves["ecart"]
    if (designee := _fiche_designee(dm, artiste, cible_id)) is not None:
        return _rattacher_a(dm, artiste, preuve, designee, "version_portee")
    fiche = fiche_de_la_version(preuve.get("piste") or {}, charger_contexte(dm, artiste).disco)
    if fiche is None:
        raise LookupError("la fiche de la version n'est plus identifiable")
    return _rattacher_a(dm, artiste, preuve, fiche, "version_portee")


def _deezer_rattacher_prise(
    dm, _track, cas: Cas, *, artiste, cible_id: int | None = None
) -> tuple[str, dict]:
    """Rattache une seconde page Deezer à la fiche que son disque porte déjà
    (`politiques_revue.fiche_de_la_prise`)."""
    preuve = cas.preuves["ecart"]
    if (designee := _fiche_designee(dm, artiste, cible_id)) is not None:
        return _rattacher_a(dm, artiste, preuve, designee, "prise_portee")
    fiche = fiche_de_la_prise(
        preuve.get("piste") or {},
        (preuve.get("album") or {}).get("title"),
        charger_contexte(dm, artiste).disco,
    )
    if fiche is None:
        raise LookupError("la fiche de la prise n'est plus identifiable")
    return _rattacher_a(dm, artiste, preuve, fiche, "prise_portee")


def _lever_si_refusee(fiche, piste_id) -> None:
    """Un correcteur AUTOMATIQUE ne repose jamais un ID refusé, quelle que soit la
    règle qui a désigné la fiche. L'humain le peut (`revue_actions`) : le single de
    « Gangsta Shit », refusé en principal, est noté en édition par sa décision."""
    from src.utils.corrections_fiches import fiches_refusant_deezer

    if fiches_refusant_deezer(piste_id, [fiche]):
        raise LookupError(f"« {fiche.title} » refuse la piste Deezer {piste_id}")


def _rattacher_a(dm, artiste, preuve: dict, fiche, matched_by: str) -> tuple[str, dict]:
    """Le lien de la piste Deezer à `fiche` (`creer_lignes`), défait par
    `retablir` (type `lien_deezer`)."""
    from src.services import ecarts_deezer

    _lever_si_refusee(fiche, (preuve.get("piste") or {}).get("id"))
    ctx = _contexte_action(dm, artiste)
    ecart = ecarts_deezer.ecart_depuis(preuve, ctx.tracks)
    ecart.nature, ecart.existing_track, ecart.matched_by = "link", fiche, matched_by
    compte_rendu, photo = _photographie(
        dm, [fiche.id], lambda: ecarts_deezer.creer_une_ligne(dm, artiste, ecart)
    )
    return _lie(compte_rendu), {
        "type": "lien_deezer",
        "track_id": fiche.id,
        "ecart": preuve,
        "photo": photo,
    }


def _photographie(dm, vises, geste) -> tuple[str, dict]:
    """Le compte rendu de `geste` et ce qu'il a changé aux fiches `vises` et à leurs
    sœurs. Un lien ne se défait que par là : `delier` retirait aussi l'ID, l'ISRC et
    les mesures d'AVANT le geste (Damso « INTRO », L2 de la revue du 2026-12-25)."""
    vises = {t for t in vises if t is not None}
    if not vises:
        return geste(), {}
    ids, avant = dm.photographier_fiches(vises)
    compte_rendu = geste()
    _, apres = dm.photographier_fiches(vises, ids)
    return compte_rendu, photo_fiches.difference(avant, apres)


def _lie(compte_rendu: str) -> str:
    """Le compte rendu d'un rattachement ; lève s'il n'a rien rattaché (L6)."""
    from src.services import ecarts_deezer

    if ecarts_deezer.a_verifier(compte_rendu):
        raise LookupError(compte_rendu)
    return compte_rendu


def _deezer_edition(
    dm, _track, cas: Cas, *, artiste, cible_id: int | None = None
) -> tuple[str, dict]:
    """Note la piste « absente » en ÉDITION de sa fiche (`_edition_d_une_fiche`)."""
    from src.utils import editions

    piste = cas.preuves["ecart"]["piste"]
    titre = piste.get("title") or cas.morceau
    socle = _fiche_designee(dm, artiste, cible_id)
    if socle is None:
        disco = charger_contexte(dm, artiste).disco
        socle = editions.socle_au_sous_titre_pres(
            titre, piste.get("duration"), disco
        ) or edition_du_meme_disque(
            piste, (cas.preuves["ecart"].get("album") or {}).get("title"), disco
        )
    if socle is None:
        raise LookupError("le morceau d'origine n'est plus identifiable")
    _lever_si_refusee(socle, piste.get("id"))
    editions.rattacher(
        dm,
        socle,
        titre,
        "deezer",
        duration=piste.get("duration"),
        deezer_id=piste.get("id"),
        isrc=piste.get("isrc"),
    )
    return f"« {titre} » noté en édition de « {socle.title} »", {
        "type": "edition_deezer",
        "track_id": socle.id,
        "label": editions.libelle(titre),
    }


def _delier_deezer(dm, track, cas: Cas, *, artiste) -> tuple[str, dict]:
    """Délie l'ID Deezer (`duree_deezer`) ou la parution à revoir
    (`deezer_link_review`) — l'action du panneau ; les observations Deezer de
    la fiche sont lues AVANT, de quoi rétablir."""
    from src.services import revue_actions

    did = cas.preuves.get("deezer_id") or cas.preuves.get("piste_deezer")
    if not did:
        raise LookupError("aucun ID Deezer à délier")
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
        if o.source == "deezer"
    ]
    ctx = _contexte_action(dm, artiste)
    if cas.detecteur in ("duree_deezer", "id_catalogue_partage"):
        compte_rendu = revue_actions._delier_deezer(ctx, cas)
    else:
        compte_rendu = revue_actions._deezer_appliquer(ctx, cas)
    # Le geste du panneau mémorise le refus sans origine : on le réinscrit
    # comme refus d'une RÈGLE, distinct d'un refus humain.
    from src.utils.corrections_fiches import memoriser_deezer_refuse, oublier_deezer_refuse

    oublier_deezer_refuse(track, int(did))
    memoriser_deezer_refuse(track, int(did), origine=f"{PREFIXE_REGLE}{cas.detecteur}")
    return compte_rendu, {
        "type": "delie_deezer",
        "deezer_id": int(did),
        "avait_l_id": track.deezer_id is not None and int(track.deezer_id) == int(did),
        "observations": retirees,
        "ecart": cas.preuves.get("ecart"),
    }


def _delier_lien_deezer(dm, artiste, fiche, preuve: dict) -> str:
    """Défait le lien de la piste Deezer à `fiche` (`delier`), chez `artiste`,
    l'artiste de la fiche."""
    from src.services import ecarts_deezer

    e = ecarts_deezer.ecart_depuis(preuve, {fiche.id: fiche})
    e.nature, e.existing_track = "link_review", fiche
    notee = any(
        ed.get("deezer_id") is not None and int(ed["deezer_id"]) == int(e.piste.id)
        for ed in dm.get_track_editions(fiche.id)
    )
    compte_rendu = ecarts_deezer.delier(dm, artiste, e, oublier_la_duree=not notee)
    # Le rattachement a pu noter la page en « autre édition Deezer »
    # (`_renseigner_fiche`) : elle n'est pas plus une édition de la fiche
    # que sa parution — #8199, 2026-10-27, l'édition restait.
    retirees = ecarts_deezer.retirer_editions_de_la_page(dm, fiche.id, e.piste.id)
    if retirees:
        compte_rendu += f" — édition(s) retirée(s) : {', '.join(retirees)}"
    return compte_rendu


def _fiche_du_membre(dm, lien: dict) -> tuple[object, object]:
    """`(membre, fiche)` d'un lien posé chez un membre de la formation."""
    membre = next((a for a in dm.artistes_de_la_base() if a.id == lien["artist_id"]), None)
    fiche = next(
        (t for t in dm.get_artist_tracks(lien["artist_id"]) if t.id == lien["track_id"]), None
    )
    if membre is None or fiche is None:
        raise LookupError(f"la fiche #{lien['track_id']} du membre n'est plus en base")
    return membre, fiche


def _defaire_fiche_deezer(r: Retablissement) -> str:
    from src.services.lignes_tiers import retirer_lignes_donnees

    dm, artiste = r.dm, r.artiste
    creee = _fiche_a_supprimer(r.correction, dm.get_artist_tracks(artiste.id))
    if creee is None:
        return (
            f"« {r.correction['morceau']} » : la règle n'avait créé aucune fiche, "
            "rien n'est supprimé"
        )
    retirer_lignes_donnees(dm, creee, artiste)
    dm.delete_track(creee.id)
    return f"fiche « {creee.title} » (créée par règle) supprimée"


def _defaire_lien_deezer(r: Retablissement) -> str:
    dm, artiste, annulation = r.dm, r.artiste, r.annulation
    if r.photo is not None:
        return _defaire_lien_par_la_photo(r)
    if annulation.get("membres"):
        return " ; ".join(
            _delier_lien_deezer(dm, *_fiche_du_membre(dm, m), annulation["ecart"])
            for m in annulation["membres"]
        )
    fiche = next((t for t in artiste.tracks or [] if t.id == annulation.get("track_id")), None)
    if fiche is None:
        raise LookupError("la fiche rattachée n'est plus dans la discographie")
    return _delier_lien_deezer(dm, artiste, fiche, annulation["ecart"])


def _defaire_lien_par_la_photo(r: Retablissement) -> str:
    """La fiche telle qu'avant le lien. La page est refusée, sauf si la fiche la
    portait déjà avant : c'est l'ID d'avant qui revient, pas une erreur."""
    from src.utils.corrections_fiches import memoriser_deezer_refuse

    dm, annulation = r.dm, r.annulation
    dm.reposer_photo(r.photo)
    did = int(annulation["ecart"]["piste"]["id"])
    liens = annulation.get("membres") or [
        {"artist_id": r.artiste.id, "track_id": annulation["track_id"]}
    ]
    refusees = 0
    for lien in liens:
        _artiste, fiche = _fiche_du_membre(dm, lien)
        connues = {fiche.deezer_id, *(e.get("deezer_id") for e in dm.get_track_editions(fiche.id))}
        if did not in {int(c) for c in connues if c is not None}:
            refusees += bool(memoriser_deezer_refuse(fiche, did))
    return f"lien Deezer {did} défait" + (", page refusée" if refusees else "")


def _defaire_edition_deezer(r: Retablissement) -> str:
    label = r.annulation["label"]
    if not r.dm.retirer_edition(r.annulation["track_id"], label):
        raise LookupError(f"édition « {label} » introuvable")
    return f"édition « {label} » retirée"


def _retablir_lien_deezer(r: Retablissement) -> str:
    from src.utils.corrections_fiches import oublier_deezer_refuse

    dm, track, annulation = r.dm, r.track, r.annulation
    did = annulation["deezer_id"]
    oublier_deezer_refuse(track, did)
    if r.photo is not None:
        dm.reposer_photo(r.photo)
    else:
        if annulation.get("ecart"):
            # La parution revient (`creer_lignes`, nature « link ») : elle
            # renseigne aussi la fiche (ID, ISRC, durée) comme au premier lien.
            from src.services import ecarts_deezer

            e = ecarts_deezer.ecart_depuis(annulation["ecart"], {track.id: track})
            e.nature, e.existing_track, e.matched_by = "link", track, "retabli"
            ecarts_deezer.creer_lignes(dm, r.artiste, [e])
        elif annulation.get("avait_l_id"):
            dm.fill_track_identities(track.id, deezer_id=did)
        dm.restaurer_observations(annulation.get("observations") or [])
    return f"lien Deezer {did} rétabli sur « {track.title} »"
