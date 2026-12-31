"""L'ouverture du panneau : lire le contexte UNE fois, détecter, écarter les verdicts."""

from __future__ import annotations

from dataclasses import dataclass

from src.services.panneau.detecteurs.liens import (
    _profils_a_trancher,
    formations_prouvees_par_genius,
    natures_des_formations,
    temoins_des_liens,
)
from src.services.panneau.detecteurs.lrc import _references_bigrammes
from src.services.panneau.detecteurs.pages import fiches_creees_par_regle
from src.services.panneau.detecteurs.paroles import _textes_de_repli
from src.services.panneau.detecteurs.signalements import _cas_des_signalements
from src.services.panneau.detecteurs.table import detecter
from src.services.panneau.detecteurs.videos import VIDEOS_MORTES_BRANCHEES
from src.services.panneau.modele import Cas, Contexte, contexte
from src.utils.cles_revue import cle_du_cas
from src.utils.vote_durees import editions_distinctes


@dataclass
class Revue:
    #: Cas à trancher, triés par impact.
    actifs: list[Cas]
    #: Cas que l'utilisateur a marqués normaux (consultables, rétablissables).
    masques: list[Cas]


def fiches_actives(artiste) -> list:
    """Les fiches que le panneau juge : la discographie MOINS les pages
    désactivées (`DisabledTracksManager`), comme les runs
    (`runtime.restriction`). Une page désactivée à la main ne produit plus
    de cas — six pages de Kanye et Travis, désactivées, soumises encore à
    `annotee` le 2026-10-31."""
    from src.utils.disabled_tracks_manager import DisabledTracksManager

    tracks = artiste.tracks or []
    desactives = DisabledTracksManager().load_disabled_tracks(artiste.name)
    return [t for t in tracks if t.id not in desactives] if desactives else list(tracks)


def _paires_pages_recreees(ctx: Contexte, data_manager, artiste) -> None:
    """Verse dans `ctx.fusions` les paires « page recréée ? »
    (`pages_supprimees.paires_au_panneau`), sans remplacer une paire déjà
    trouvée. `ctx.pages_supprimees` reçoit TOUTES les fiches désactivées parce
    que leur page Genius est supprimée : elles ne produisent aucun cas, mais
    restent des enregistrements que les règles de rattachement visent (règle C,
    variantes Kworb) au lieu d'en créer un doublon (NTM, remixes du *Clash*,
    2026-11-24)."""
    from src.services import pages_supprimees

    tracks = artiste.tracks or []
    supprimees, desactives = pages_supprimees.supprimees_de(data_manager, artiste.name)
    if not supprimees:
        return
    ctx.pages_supprimees = {t.id: t for t in tracks if t.id in supprimees and t.id in desactives}
    for fiche, paire in pages_supprimees.paires_au_panneau(tracks, supprimees, desactives).items():
        ctx.fusions.setdefault(fiche, paire)


def cibles_des_rattachements(ctx: Contexte) -> list:
    """Les fiches qu'un rattachement peut viser : celles du panneau, plus les
    fiches désactivées à page Genius supprimée (`ctx.pages_supprimees`)."""
    return [*ctx.disco, *ctx.pages_supprimees.values()]


def caches_de_discogs(tracks) -> dict[int, str | None]:
    """`{fiche: titre du morceau caché, ou None}` : ce que la page Discogs GARDÉE du
    disque de chaque fiche annonce (`morceaux_caches.annonces_discogs`), sans réseau."""
    import json

    from src.persistence import brut
    from src.utils.morceaux_caches import annonces_discogs
    from src.utils.version_descriptors import titres_confondus

    par_disque: dict[int, list] = {}
    for t in tracks:
        if t.id and t.discogs_id:
            par_disque.setdefault(int(t.discogs_id), []).append(t)
    trouves: dict[int, str | None] = {}
    for disque, fiches in par_disque.items():
        lues = brut.corps_gardes("discogs", f"https://api.discogs.com/releases/{disque}")
        if not lues or not (b"idden" in lues[-1] or b"host" in lues[-1] or b"cach" in lues[-1]):
            continue
        try:
            annonces = annonces_discogs(json.loads(lues[-1]))
        except ValueError:
            continue
        for principal, cache in annonces:
            memes = [t for t in fiches if titres_confondus(principal, t.title)]
            if len(memes) == 1:
                trouves.setdefault(memes[0].id, cache)
    return trouves


def charger_contexte(data_manager, artiste) -> Contexte:
    """Le contexte des détecteurs, lu UNE fois (lectures seules) — celui
    qu'`analyser` juge, et que les politiques d'arbitrage relisent. Sans les
    pages désactivées (`fiches_actives`)."""
    tracks = fiches_actives(artiste)
    durees_editions = data_manager.get_artist_edition_durations(artiste.id)
    for t in tracks:
        t.durees_editions = editions_distinctes(
            durees_editions.get(t.id, ()), (t.durations_observees or {}).get("deezer")
        )
    ctx = contexte(
        tracks,
        data_manager.get_artist_observations(artiste.id),
        data_manager.get_artist_relations(artiste.id, status="proposed"),
    )
    actives = {t.id for t in tracks}
    ctx.desactivees = [t for t in artiste.tracks or [] if t.id not in actives]
    ctx.soeurs = data_manager.divergences_identite_soeurs(artiste.id)
    ctx.positions = data_manager.get_artist_positions(artiste.id)
    ctx.lectures_web = data_manager.lectures_web_par_id(t.spotify_id for t in tracks)
    ctx.samples = data_manager.get_artist_samples(artiste.id)
    ctx.isrc_editions = data_manager.get_artist_edition_isrcs(artiste.id)
    ctx.fusions = data_manager.fusions_a_decider([t.id for t in tracks if t.id])
    _paires_pages_recreees(ctx, data_manager, artiste)
    ctx.pages_candidates = data_manager.pages_candidates()
    ctx.caches_discogs = caches_de_discogs(tracks)
    ctx.hors_disque = data_manager.hors_du_disque_a_decider([t.id for t in tracks if t.id])
    refs = _references_bigrammes(ctx)
    textes = {
        t.id: [(lib, texte, t.genius_id) for lib, texte in liste]
        for t in tracks
        if t.id and (liste := _textes_de_repli(t, refs))
    }
    ctx.paroles_autres_artistes = data_manager.paroles_d_autres_artistes(artiste.id, textes)
    ctx.projets_a_trancher = data_manager.cas_de_projets(artiste.id)
    ctx.profils_a_trancher = _profils_a_trancher(data_manager, artiste)
    ctx.non_music_sortis = data_manager.non_music_sortis(tracks)
    ctx.natures_formations = natures_des_formations(data_manager, ctx.relations_proposees)
    ctx.formations_prouvees = formations_prouvees_par_genius(
        data_manager, artiste, ctx.relations_proposees
    )
    if ctx.relations_proposees:
        ctx.temoins_liens = temoins_des_liens(data_manager, artiste)
    ctx.pistes_deezer_absentes = [
        (s["preuves"] or {}).get("ecart") or {}
        for s in data_manager.signalements_revue(artiste.id)
        if s["detecteur"] in ("deezer_absent", "deezer_album_absent")
    ]
    ctx.creees_par_regle = fiches_creees_par_regle(
        data_manager.corrections_revue(artiste.id), tracks
    )
    if VIDEOS_MORTES_BRANCHEES:
        ctx.videos_mortes = data_manager.videos_mortes_constatees()
    return ctx


def analyser(data_manager, artiste, ctx: Contexte | None = None) -> Revue:
    """Détecteurs hors ligne + signalements des runs, moins ce que
    l'utilisateur a déjà tranché, et sans les pages désactivées. Lectures
    seules, aucune écriture."""
    from src.utils.corrections_fiches import disques_refuses

    tracks = fiches_actives(artiste)
    ctx = ctx or charger_contexte(data_manager, artiste)
    cas = detecter(ctx)
    cas += _cas_des_signalements(
        data_manager.signalements_revue(artiste.id),
        {t.id for t in tracks},
        tracks,
        data_manager.get_artist_edition_deezer_ids(artiste.id)
        | data_manager.pages_deezer_rattachees(artiste.id),
        _decisions_kworb(artiste),
        frozenset(disques_refuses(artiste.name)),
    )
    cas = _marquer_les_fiches_decidees(data_manager, artiste, cas)
    cas.sort(key=lambda c: (-c.impact, c.detecteur, c.morceau))
    tranches = data_manager.verdicts_revue(artiste.id)
    lrc_juges = _lrc_rendus_normaux(tranches)
    par_id = {t.id: t for t in tracks}

    def tranche(c: Cas) -> bool:
        return (c.detecteur, c.cle) in tranches or _lrc_deja_juge(c, par_id, lrc_juges)

    return Revue(
        actifs=[c for c in cas if not tranche(c)],
        masques=[c for c in cas if tranche(c)],
    )


#: Détecteurs qui mettent en doute le LRC LUI-MÊME (pas une fusion de fiches).
_DETECTEURS_DU_LRC = frozenset({"lrc_autre_fiche", "lrc_original", "lrc_douteux", "lrc_live"})


def _lrc_rendus_normaux(tranches: dict) -> set[str]:
    """Les clés « fiche|empreinte du LRC » qu'un humain a dites normales : un
    LRC rétabli après sa correction automatique, ou marqué ✓ Normal, par un
    détecteur qui le désigne par son empreinte (`lrc_autre_fiche`,
    `lrc_original`). Les verdicts posés par une règle n'en sont pas."""
    return {
        cle
        for (detecteur, cle), v in tranches.items()
        if detecteur in _DETECTEURS_DU_LRC
        and v.get("verdict") == "normal"
        and not str(v.get("note") or "").startswith("regle:")
    }


def _lrc_deja_juge(c: Cas, par_id: dict, lrc_juges: set[str]) -> bool:
    """Un LRC qu'un humain a rétabli ne se re-soumet pas sous un AUTRE
    détecteur (Travis « Love Galore (Version 1) » et « (Version 2) » : LRC
    rétabli le 2026-09-29 contre `lrc_autre_fiche`, revenu au panneau en
    `lrc_douteux` ; 2026-10-31). Le même LRC seulement : un autre texte
    (autre empreinte) se juge à nouveau."""
    if c.detecteur not in _DETECTEURS_DU_LRC or not lrc_juges:
        return False
    track = par_id.get(c.track_id)
    if track is None or not track.lyrics.synced:
        return False
    from src.utils.corrections_fiches import empreinte_lrc

    return cle_du_cas(track, {"empreinte": empreinte_lrc(track.lyrics.synced)}) in lrc_juges


def _decisions_kworb(artiste) -> dict | None:
    """Les décisions Kworb de l'artiste, en base ; None si illisibles."""
    from src.utils.kworb_links_manager import KworbLinksManager

    try:
        return KworbLinksManager().load(artiste.name)
    except (OSError, ValueError):
        return None


def _marquer_les_fiches_decidees(data_manager, artiste, cas: list[Cas]) -> list[Cas]:
    """Le motif d'un cas dont la fiche (ou une ligne sœur) a une décision
    HUMAINE porte « ⚖️ décidé le … » : on ne retraite pas ce qui a été tranché
    (« Écorchée Vive », 2026-10-31). Le motif seulement — la clé du cas, qui
    porte les verdicts, n'en dépend pas."""
    from dataclasses import replace

    from src.services.historique import marque

    if not cas or artiste.id is None:
        return cas
    decidees = data_manager.decisions_humaines_par_fiche(artiste.id)
    return [
        replace(c, motif=c.motif + marque(decidees[c.track_id])) if c.track_id in decidees else c
        for c in cas
    ]
