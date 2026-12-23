"""« ↩ Rétablir » : défaire une correction du journal, ou rouvrir un « ✓ Normal »."""

from __future__ import annotations

from datetime import datetime, timedelta

from src.services.panneau.correcteurs.commun import PREFIXE_REGLE
from src.services.panneau.correcteurs.moteur import logger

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


#: Entre la naissance d'une fiche et la ligne de journal de la règle qui la crée
#: (page Spotify lue, lignes des invités écrites). Plus tôt, elle existait déjà.
_DELAI_DE_CREATION = timedelta(minutes=5)


def _fiche_a_supprimer(correction: dict, tracks):
    """La fiche que CETTE correction a créée, ou None si elle n'en a créé aucune.

    Lève quand la fiche retrouvée n'est plus, ou n'a jamais été, la sienne : avant
    le 2026-12-22, l'annulation Deezer ne gardait que l'ID Deezer, et une fiche
    créée puis FUSIONNÉE dans la page Genius lui avait donné cet ID — « Rétablir »
    supprimait la page Genius (126 corrections exposées ; Kid Cudi « Make Her
    Say », 73 crédits). Dans le doute, rien n'est supprimé."""
    from src.utils.corrections_fiches import est_cible_de_fusion

    annulation = correction["annulation"]
    # Les annulations d'avant ne disent ni la page Genius de la fiche créée, ni —
    # pour Deezer — si une fiche a été créée.
    ancienne = "genius_id" not in annulation
    if "creee" in annulation:
        if not annulation["creee"]:
            return None
        fiche = next((t for t in tracks if t.id == annulation["creee"]), None)
    else:
        did = str(annulation.get("deezer_id") or "")
        fiche = next((t for t in tracks if did and str(t.deezer_id or "") == did), None)
    if fiche is None:
        raise LookupError("la fiche créée n'est plus là")
    refus = None
    if ancienne:
        ne_avec_sa_page = "page Genius accrochée" in (correction.get("compte_rendu") or "")
        page_gagnee = bool(fiche.genius_id) and not ne_avec_sa_page
        applique = correction.get("applied_at")
        if not isinstance(applique, datetime):
            applique = datetime.fromisoformat(str(applique)) if applique else None
        if (
            fiche.created_at is None
            or applique is None
            or fiche.created_at < applique - _DELAI_DE_CREATION
        ):
            refus = "elle existait avant la correction"
    else:
        page_gagnee = bool(fiche.genius_id) and fiche.genius_id != annulation["genius_id"]
    if page_gagnee:
        refus = "elle porte une page Genius que la création n'avait pas"
    elif refus is None and est_cible_de_fusion(fiche):
        refus = "une autre fiche y a été fusionnée depuis"
    if refus:
        raise LookupError(f"« {fiche.title} » (#{fiche.id}) n'est pas supprimée : {refus}")
    return fiche


def retablir(dm, artiste, correction: dict) -> str:
    """Défait une correction du journal et marque son cas « normal » (sinon la
    passe suivante la referait). Lève si la fiche n'est plus là."""
    from src.utils.corrections_fiches import (
        oublier_certif_refusee,
        oublier_id_refuse,
        oublier_lrc_refuse,
    )

    annulation = correction["annulation"]
    photo = annulation.get("photo")  # absente des corrections d'avant le 2026-12-23
    track = next((t for t in artiste.tracks or [] if t.id == correction["track_id"]), None)
    # Une piste Deezer « absente » n'avait pas de fiche : l'annulation la retrouve.
    if track is None and annulation.get("type") not in (
        "fiche_deezer",
        "lien_deezer",
        "edition_deezer",
        "lien",
        "fiche_kworb",
        "somme_kworb",
        "videos",
        # Un « ✓ Normal » ne touche aucune fiche (DV1 : version Deezer sans page).
        "verdict",
        # Désactivée, la page n'est plus chargée ; supprimée, elle n'est plus là.
        "page_desactivee",
        "page_supprimee",
    ):
        raise LookupError("la fiche n'est plus dans la discographie chargée")
    if annulation.get("type") == "lrc":
        lrc = annulation["lrc"]
        oublier_lrc_refuse(track, lrc)
        dm.restaurer_observations(annulation.get("observations") or [])
        # Même arbitrage que partout : la colonne suit les observations.
        for tid in {o["track_id"] for o in annulation.get("observations") or []} | {track.id}:
            dm.reverifier_lrc(tid)
        track.lyrics.synced = lrc
        compte_rendu = f"LRC rétabli sur « {track.title} »"
    elif annulation.get("type") == "coupe":
        dm.retirer_duree_manuelle(track.id)
        dm.retirer_edition(track.id, annulation["label"])
        compte_rendu = f"Coupe de catalogue rétablie sur « {track.title} »"
    elif annulation.get("type") == "certif":
        entree = annulation["entree"]
        oublier_certif_refusee(track, entree)
        track.certs.entries = [*track.certs.entries, entree]
        dm.record_certifications(track.id, track.certs.entries, track.certs.album_entries)
        compte_rendu = (
            f"{entree.get('body')} {entree.get('certification')} rétablie sur « {track.title} »"
        )
    elif annulation.get("type") == "observations":
        from src.utils.corrections_fiches import (
            oublier_page_getsongbpm_refusee,
            oublier_page_songbpm_refusee,
            pages_des_observations,
            pages_getsongbpm_des_observations,
        )

        # Mesures SongBPM rétablies : leur page n'est plus refusée.
        for page in pages_des_observations(annulation.get("observations")):
            oublier_page_songbpm_refusee(track, page)
        for page in pages_getsongbpm_des_observations(annulation.get("observations")):
            oublier_page_getsongbpm_refusee(track, page)
        if annulation.get("mesure_songbpm"):
            from src.utils.corrections_fiches import oublier_mesure_songbpm_refusee

            oublier_mesure_songbpm_refusee(track, annulation["mesure_songbpm"])
        n = dm.restaurer_observations(annulation.get("observations") or [])
        compte_rendu = f"{n} mesure(s) rétablie(s) sur « {track.title} »"
    elif annulation.get("type") == "spotify":
        sid = annulation["spotify_id"]
        oublier_id_refuse(track, sid)
        if photo is not None:
            dm.reposer_photo(photo)
        else:
            dm.update_track_spotify_id(track.id, sid, source="retabli")
            dm.restaurer_observations(annulation.get("observations") or [])
        compte_rendu = f"ID Spotify {sid} rétabli sur « {track.title} »"
    elif annulation.get("type") == "identite_derivee":
        if annulation.get("isrc"):
            from src.utils.corrections_fiches import oublier_isrc_refuse

            oublier_isrc_refuse(track, annulation["isrc"])
            if photo is None:
                dm.fill_track_identities(track.id, isrc=annulation["isrc"])
        if annulation.get("apple_music_id"):
            from src.utils.corrections_fiches import oublier_apple_refuse

            oublier_apple_refuse(track, annulation["apple_music_id"])
            if photo is None:
                dm.record_apple_music(track.id, annulation["apple_music_id"])
        if photo is not None:
            dm.reposer_photo(photo)
        else:
            dm.restaurer_observations(annulation.get("observations") or [])
            for label in annulation.get("editions") or ():
                dm.deplacer_edition(annulation["autre"], label, track.id)
        compte_rendu = f"ISRC / ID Apple / éditions rétablis sur « {track.title} »"
    elif annulation.get("type") == "pose_spotify":
        from src.utils.spotify_audit import rejeter_spotify_id

        rejeter_spotify_id(dm, track, annulation["spotify_id"])
        compte_rendu = f"ID Spotify {annulation['spotify_id']} retiré de « {track.title} »"
    elif annulation.get("type") == "compteur_spotify":
        from src.utils.corrections_fiches import oublier_compteur_refuse

        oublier_compteur_refuse(track, annulation["spotify_id"])
        if photo is not None:
            dm.reposer_photo(photo)
        dm.recalculer_streams(track.id)
        compte_rendu = f"compteur Spotify de nouveau compté sur « {track.title} »"
    elif annulation.get("type") == "compteur_separe":
        from src.utils.corrections_fiches import memoriser_compteur_refuse

        memoriser_compteur_refuse(
            track,
            annulation["spotify_id"],
            origine=f"{PREFIXE_REGLE}compteur_partage",
            porteuse=annulation.get("porteuse"),
        )
        if photo is not None:
            dm.reposer_photo(photo)
        dm.recalculer_streams(track.id)
        compte_rendu = f"compteur Spotify de « {track.title} » compté de nouveau sur l'autre fiche"
    elif annulation.get("type") == "refus_spotify":
        oublier_id_refuse(track, annulation["spotify_id"])
        compte_rendu = f"refus de l'ID {annulation['spotify_id']} levé pour « {track.title} »"
    elif annulation.get("type") == "fiche_deezer":
        creee = _fiche_a_supprimer(correction, dm.get_artist_tracks(artiste.id))
        if creee is None:
            compte_rendu = (
                f"« {correction['morceau']} » : la règle n'avait créé aucune fiche, "
                "rien n'est supprimé"
            )
        else:
            from src.services.lignes_tiers import retirer_lignes_donnees

            retirer_lignes_donnees(dm, creee, artiste)
            dm.delete_track(creee.id)
            compte_rendu = f"fiche « {creee.title} » (créée par règle) supprimée"
    elif annulation.get("type") == "lien_deezer" and annulation.get("membres"):
        compte_rendu = " ; ".join(
            _delier_lien_deezer(dm, *_fiche_du_membre(dm, m), annulation["ecart"])
            for m in annulation["membres"]
        )
    elif annulation.get("type") == "lien_deezer":
        fiche = next((t for t in artiste.tracks or [] if t.id == annulation.get("track_id")), None)
        if fiche is None:
            raise LookupError("la fiche rattachée n'est plus dans la discographie")
        compte_rendu = _delier_lien_deezer(dm, artiste, fiche, annulation["ecart"])
    elif annulation.get("type") == "edition_deezer":
        if not dm.retirer_edition(annulation["track_id"], annulation["label"]):
            raise LookupError(f"édition « {annulation['label']} » introuvable")
        compte_rendu = f"édition « {annulation['label']} » retirée"
    elif annulation.get("type") == "delie_deezer":
        from src.utils.corrections_fiches import oublier_deezer_refuse

        did = annulation["deezer_id"]
        oublier_deezer_refuse(track, did)
        if photo is not None:
            dm.reposer_photo(photo)
        elif annulation.get("ecart"):
            # La parution revient (`creer_lignes`, nature « link ») : elle
            # renseigne aussi la fiche (ID, ISRC, durée) comme au premier lien.
            from src.services import ecarts_deezer

            e = ecarts_deezer.ecart_depuis(annulation["ecart"], {track.id: track})
            e.nature, e.existing_track, e.matched_by = "link", track, "retabli"
            ecarts_deezer.creer_lignes(dm, artiste, [e])
        elif annulation.get("avait_l_id"):
            dm.fill_track_identities(track.id, deezer_id=did)
        if photo is None:
            dm.restaurer_observations(annulation.get("observations") or [])
        compte_rendu = f"lien Deezer {did} rétabli sur « {track.title} »"
    elif annulation.get("type") == "fiche_kworb":
        from src.services import revue_actions

        creee = _fiche_a_supprimer(correction, dm.get_artist_tracks(artiste.id))
        if creee is not None:
            dm.delete_track(creee.id)
        revue_actions._kworb_links().oublier_decision(artiste.name, annulation["kworb_title"])
        compte_rendu = (
            f"« {annulation['kworb_title']} » : "
            + ("fiche retirée" if creee is not None else "aucune fiche n'avait été créée")
            + ", proposition rendue"
        )
    elif annulation.get("type") == "somme_kworb":
        from src.services import revue_actions
        from src.utils.spotify_audit import rejeter_spotify_id

        fiche = next(
            (t for t in dm.discographie_reunie(artiste) if t.id == annulation["track_id"]),
            None,
        )
        if fiche is None:
            raise LookupError("la fiche sommée n'est plus là")
        if annulation.get("spotify_id"):
            rejeter_spotify_id(dm, fiche, annulation["spotify_id"])
        dm.forget_spotify_streams_observation(fiche.id, "kworb")
        dm.restaurer_observations(annulation.get("observations") or [])
        revue_actions._kworb_links().oublier_decision(artiste.name, annulation["kworb_title"])
        compte_rendu = f"« {annulation['kworb_title']} » : ligne retirée de « {fiche.title} »"
    elif annulation.get("type") == "lien":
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
        compte_rendu = f"« {annulation['nom']} » rendu « proposé »"
    elif annulation.get("type") == "videos":
        from src.models.track import TrackVideo
        from src.utils.corrections_fiches import oublier_video_refusee
        from src.utils.track_mapper import recherche_de_ligne

        vid = annulation["video_id"]
        fiches = {t.id: t for t in artiste.tracks or []}
        for tid in annulation["track_ids"]:
            if tid in fiches:
                oublier_video_refusee(fiches[tid], vid)
        if photo is not None:
            dm.reposer_photo(photo)
            # Le reste rejoue les annulations d'avant la photo (2026-12-23).
            annulation = {**annulation, "liens": [], "observations": [], "principaux": []}
        for lien in annulation.get("liens") or []:
            dm.record_track_videos(
                lien["track_id"],
                [
                    TrackVideo(
                        video_id=lien["video_id"],
                        url=lien["url"],
                        kind=lien["kind"],
                        source=lien["source"],
                        views=lien["views"],
                        title=lien["title"],
                        recherche=recherche_de_ligne(lien["recherche"]),
                        # Absente des annulations d'avant e62.
                        duration=lien.get("duration"),
                        # Absentes des annulations d'avant e63.
                        channel=lien.get("channel"),
                        channel_id=lien.get("channel_id"),
                    )
                ],
            )
        dm.restaurer_observations(annulation.get("observations") or [])
        for p in annulation.get("principaux") or []:
            dm.update_track_youtube_url(p["track_id"], p["url"], p["source"])
        compte_rendu = f"vidéo {vid} rétablie sur {len(annulation['track_ids'])} fiche(s)"
    elif annulation.get("type") == "verdict":
        # Défaire le « ✓ Normal » d'une règle, c'est RENDRE le cas à l'humain :
        # le verdict part, rien ne le remplace, et la règle ne le reprend plus
        # (`_rendus_a_l_humain` lit le journal des corrections rétablies).
        dm.annuler_verdict(artiste.id, correction["detecteur"], correction["cle"])
        dm.marquer_correction_retablie(correction["id"])
        compte_rendu = f"« {correction['morceau']} » rendu à l'humain (règle défaite)"
        logger.info(f"À trancher — {compte_rendu}")
        return compte_rendu
    elif annulation.get("type") == "page_desactivee":
        from src.utils.disabled_tracks_manager import DisabledTracksManager

        DisabledTracksManager().reactiver(artiste.name, [annulation["track_id"]])
        compte_rendu = f"« {correction['morceau']} » réactivée"
    elif annulation.get("type") == "page_supprimee":
        from src.utils.deleted_tracks_manager import DeletedTracksManager

        DeletedTracksManager().remove_deleted(artiste.name, annulation["genius_id"])
        compte_rendu = (
            f"« {annulation['titre']} » n'est plus notée supprimée : "
            "la prochaine discographie la recrée"
        )
    else:
        raise ValueError(f"correction de type inconnu : {annulation.get('type')!r}")
    dm.marquer_correction_retablie(correction["id"])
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
