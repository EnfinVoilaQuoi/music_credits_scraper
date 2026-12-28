"""Panneau « À trancher », étape 2 : les ACTIONS par type de cas (2026-09-27).

Décision utilisateur : « À trancher » est la porte d'entrée UNIQUE, verdicts ET
solutions. Une action n'écrit AUCUNE règle nouvelle : elle appelle l'écrivain
qui existe déjà pour ce geste (rejet d'une vidéo, retrait d'un ID Spotify,
retrait des mesures d'une source, statut d'un alias…). Ce qui demande une
fenêtre (la fusion et ses conflits, le choix groupe/collectif, la création
d'une piste Deezer) passe par un RENVOI que l'appelant fournit — ce module
reste sans GUI.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from src.services.revue import Cas
from src.utils.logger import get_logger
from src.utils.profils_genius import DEUX, MEME

logger = get_logger(__name__)

#: Détecteurs dont les preuves portent l'ID Spotify à retirer.
_CODES_ID_SPOTIFY = (
    "kworb_variante",
    "spotify_audit",
    "duree_spotify",
    "kworb_id_partage",
    "id_spotify_version",
    "id_catalogue_partage",
)
_CODES_SONGBPM = ("songbpm_copie", "duree_songbpm", "songbpm_original")
_CODES_DOUBLON = (
    "doublon",
    "doublon_inedit",
    "doublon_lrc",
    "id_spotify_partage",
    "meme_place",
    "page_et_plateforme",
    "meme_enregistrement",
)


@dataclass
class ContexteAction:
    data_manager: object
    artiste: object
    #: `{track_id: Track}` de la discographie chargée.
    tracks: dict
    #: Renvois vers une fenêtre : `fusion(t1, t2)`, `groupes()`, `ecarts_deezer()`.
    renvois: dict[str, Callable] = field(default_factory=dict)


@dataclass(frozen=True)
class Action:
    code: str
    libelle: str
    executer: Callable  # (ContexteAction, Cas) -> str (compte rendu)
    #: Question posée avant d'agir (None : geste sans perte).
    confirmation: str | None = None
    #: Le cas est-il RÉSOLU une fois l'action faite ? (un renvoi ne l'est pas :
    #: la décision se prend dans la fenêtre ouverte).
    resout: bool = True
    #: L'action touche le RÉSEAU (page Spotify d'une ligne créée) : l'appelant
    #: l'exécute hors du fil de l'interface.
    reseau: bool = False


def _fiche(ctx: ContexteAction, cas: Cas):
    track = ctx.tracks.get(cas.track_id)
    if track is None:
        raise LookupError(f"fiche #{cas.track_id} introuvable dans la discographie chargée")
    return track


# ── Les gestes ──────────────────────────────────────────────────────────────


def _rejeter_video(ctx: ContexteAction, cas: Cas) -> str:
    from src.utils.youtube_integration import reject_youtube_link

    track = _fiche(ctx, cas)
    vid = cas.preuves["video_id"]
    reject_youtube_link(
        ctx.data_manager, track, f"https://www.youtube.com/watch?v={vid}", ctx.artiste.name
    )
    return f"vidéo {vid} retirée de « {track.title} »"


def _rejeter_video_partagee(ctx: ContexteAction, cas: Cas) -> str:
    """La vidéo quitte TOUTES les fiches qu'elle ne nomme pas (un geste pour
    un « album entier » rattaché à dix titres)."""
    from src.utils.youtube_integration import reject_youtube_link

    vid = cas.preuves["video_id"]
    url = f"https://www.youtube.com/watch?v={vid}"
    faites = []
    for tid in cas.preuves.get("track_ids") or []:
        track = ctx.tracks.get(tid)
        if track is not None:
            reject_youtube_link(ctx.data_manager, track, url, ctx.artiste.name)
            faites.append(track.title)
    return f"vidéo {vid} retirée de {len(faites)} fiche(s)"


def _partager_compteur(ctx: ContexteAction, cas: Cas) -> str:
    """Règle 2a à la main : le compteur de la fiche compte sur l'autre."""
    from src.utils.corrections_fiches import memoriser_compteur_refuse

    track = _fiche(ctx, cas)
    memoriser_compteur_refuse(
        track, cas.preuves["spotify_id"], porteuse=cas.preuves.get("autre_titre")
    )
    ctx.data_manager.recalculer_streams(track.id)
    return f"compteur Spotify de « {track.title} » compté sur l'autre fiche"


def _recompter(ctx: ContexteAction, cas: Cas) -> str:
    """🧮 `compteur_separe` : la fiche compte de nouveau son propre compteur."""
    from src.utils.corrections_fiches import oublier_compteur_refuse

    track = _fiche(ctx, cas)
    if not oublier_compteur_refuse(track, cas.preuves["spotify_id"]):
        raise LookupError("le compteur n'est plus compté ailleurs")
    ctx.data_manager.recalculer_streams(track.id)
    return f"« {track.title} » compte de nouveau son compteur Spotify"


def _retirer_spotify(ctx: ContexteAction, cas: Cas) -> str:
    from src.utils.corrections_fiches import memoriser_id_refuse
    from src.utils.spotify_audit import rejeter_spotify_id

    track = _fiche(ctx, cas)
    sid = cas.preuves["spotify_id"]
    rapport = rejeter_spotify_id(ctx.data_manager, track, sid)
    # Mémorisé : le gate d'identité le refusera au prochain run (Kworb, scraper).
    memoriser_id_refuse(track, sid)
    return (
        f"ID {sid} retiré de « {track.title} », avec "
        f"{len(rapport.get('observations_retirees', []))} observation(s) qui en découlaient"
    )


def _delier_deezer(ctx: ContexteAction, cas: Cas) -> str:
    from src.utils.corrections_fiches import memoriser_deezer_refuse

    track = _fiche(ctx, cas)
    did = cas.preuves["deezer_id"]
    rapport = ctx.data_manager.clear_track_deezer_id(track.id, int(did))
    # L'objet en mémoire suit : sauvé avant son rechargement, il reposait l'ID et
    # l'ISRC qu'on vient de retirer (J7, 2026-12-25).
    if track.deezer_id is not None and int(track.deezer_id) == int(did):
        track.deezer_id = track.deezer_url = None
    if rapport["isrc_efface"]:
        track.isrc = None
    # Mémorisé : ni les écarts Deezer ni le provider ne la reposent.
    memoriser_deezer_refuse(track, int(did))
    return (
        f"ID Deezer {did} retiré de « {track.title} », avec "
        f"{len(rapport.get('observations_retirees', []))} observation(s) qui en découlaient"
    )


def _reunir_le_projet(ctx: ContexteAction, cas: Cas) -> str:
    """💽 `meme_projet` : les éditions sont du même projet — la décision est
    gardée (`acceptations`, nature `projet`) et les projets se refont."""
    ids = cas.preuves["release_ids"]
    ctx.data_manager.memoriser_meme_projet(ctx.artiste.id, ids)
    return "réunies en un projet : " + " / ".join(f"« {t} »" for t in cas.preuves["titres"])


def _rattacher_page(genius_id: int) -> Callable:
    """📄 `page_remplacante` : la page choisie remplace la page supprimée."""

    def executer(ctx: ContexteAction, cas: Cas) -> str:
        from src.api.genius_api import GeniusAPI
        from src.services.pages_supprimees import rattacher_remplacante
        from src.utils.disabled_tracks_manager import DisabledTracksManager

        track = _fiche(ctx, cas)
        if not rattacher_remplacante(
            ctx.data_manager, GeniusAPI(), DisabledTracksManager(), ctx.artiste, track, genius_id
        ):
            raise LookupError(
                f"page #{genius_id} non rattachée : {ctx.artiste.name} n'y est pas crédité, "
                "ou Genius n'a pas répondu"
            )
        return f"page #{genius_id} rattachée à « {track.title} » (crédits et paroles à relire)"

    return executer


def _sortir_du_disque(ctx: ContexteAction, cas: Cas) -> str:
    """La fiche quitte le disque où sa page Genius la range (💿
    `hors_du_disque`) : l'écrivain du geste de la vue Albums
    (`unlink_track_from_release`, celui de « Tulum, México » le 2026-11-03).
    Si ce disque était son album repère, le repère passe à la parution de sa
    piste Deezer quand la fiche y est liée, sinon il se vide (`album_override`).
    Le retrait se REFUSE (nature `parution`) : sans lui, la discographie
    suivante reposerait le lien."""
    from src.utils.corrections_fiches import memoriser_parution_refusee

    track = _fiche(ctx, cas)
    p = cas.preuves
    statut = ctx.data_manager.unlink_track_from_release(
        p["release_id"],
        track.id,
        replacement_release_id=p.get("remplacement"),
        clear_reference=True,
    )
    if statut != "removed":
        raise LookupError(f"« {track.title} » n'est plus liée à « {p['parution']} »")
    # Le refus désigne le disque par son TITRE (`cle_parution`) : une autre
    # parution du même titre où la fiche reste liée le contredirait
    # (`refus_vivant`). Sadek « All Access » (2026-11-26) : sortie d'« Evolution »
    # (son album de 2014), elle restait sur l'« Evolution » de Genius (2011).
    from src.utils.corrections_fiches import cle_parution

    cle = cle_parution(p["parution"])
    for r in ctx.data_manager.get_track_releases(track.id):
        if r["id"] != p["release_id"] and cle_parution(r["title"]) == cle:
            ctx.data_manager.unlink_track_from_release(
                r["id"],
                track.id,
                replacement_release_id=p.get("remplacement"),
                clear_reference=True,
            )
    # Le refus vaut pour l'ENREGISTREMENT : les lignes sœurs (même page Genius,
    # autres artistes) quittent aussi les disques de ce titre, sinon elles le
    # portent encore (`refus_vivant`). Lesram « #Boosté » et Népal « Benji »
    # (2026-11-26) : sorties de « G-31 » / « Adios Bahamas », leur ligne chez
    # Sheldon y restait.
    from src.utils.track_soeurs import ids_soeurs

    with ctx.data_manager.engine.connect() as conn:
        jumelles, _ = ids_soeurs(conn, track.id, track.genius_id)
    for soeur in jumelles:
        for r in ctx.data_manager.get_track_releases(soeur):
            if cle_parution(r["title"]) == cle:
                ctx.data_manager.unlink_track_from_release(r["id"], soeur, clear_reference=True)
    # L'album de la fiche en mémoire suit la base : une fiche sans page se
    # désigne par son album, le refus doit la désigner telle qu'elle est écrite.
    etat = ctx.data_manager.album_de_la_fiche(track.id)
    if etat is not None:
        track.album, track.album_override = etat
    memoriser_parution_refusee(track, p["parution"])
    return f"« {track.title} » sortie de « {p['parution']} »" + (
        f" (album : « {track.album} »)" if track.album else ""
    )


def _choisir_discogs(cle: str):
    """Tranche l'identité Discogs contredite : la page choisie devient
    `manuelle` (plus jamais révisée par le vote)."""

    def executer(ctx: ContexteAction, cas: Cas) -> str:
        choix = int(cas.preuves[cle])
        ctx.data_manager.update_artist_discogs_id(ctx.artiste.id, choix, "manuelle")
        ctx.artiste.discogs_id, ctx.artiste.discogs_id_source = choix, "manuelle"
        return f"identité Discogs de {ctx.artiste.name} : page {choix}"

    return executer


def _poser_id_propose(ctx: ContexteAction, cas: Cas) -> str:
    """L'utilisateur a tranché : l'ID passe quand même le gate d'identité
    (artiste, durée), le titre étant tranché par lui — même règle que les
    décisions Kworb (`titres_tranches`). Écrivain : celui du backfill."""
    from src.utils.spotify_identity import valider_identite

    track = _fiche(ctx, cas)
    sid = cas.preuves["spotify_id_propose"]
    if not valider_identite(track, sid, titres_tranches=True):
        raise ValueError(f"l'ID {sid} ne passe pas le contrôle d'identité (artiste ou durée)")
    ctx.data_manager.update_track_spotify_id(track.id, sid, source=cas.preuves["source"])
    return f"ID Spotify {sid} posé sur « {track.title} »"


def _refuser_id_propose(ctx: ContexteAction, cas: Cas) -> str:
    from src.utils.corrections_fiches import memoriser_id_refuse

    track = _fiche(ctx, cas)
    sid = cas.preuves["spotify_id_propose"]
    # Mémorisé : ni reproposé ici, ni posé par un run (gate d'identité).
    memoriser_id_refuse(track, sid)
    return f"ID {sid} refusé pour « {track.title} »"


def _retirer_songbpm(ctx: ContexteAction, cas: Cas) -> str:
    from src.utils.corrections_fiches import refuser_pages_retirees

    track = _fiche(ctx, cas)
    retirees: list[dict] = []
    n = ctx.data_manager.retirer_mesures_songbpm(track.id, retirees=retirees)
    # À la main : refus sans origine (jamais défait par une règle).
    refuser_pages_retirees(track, retirees)
    return f"{n} mesure(s) SongBPM retirée(s) de « {track.title} »"


def _ecarter_source(source: str):
    def executer(ctx: ContexteAction, cas: Cas) -> str:
        track = _fiche(ctx, cas)
        n = ctx.data_manager.retirer_mesures_source(track.id, source)
        return f"{n} mesure(s) {source} retirée(s) de « {track.title} »"

    return executer


def _retirer_certif(ctx: ContexteAction, cas: Cas) -> str:
    from src.utils.corrections_fiches import cle_certif, memoriser_certif_refusee

    track = _fiche(ctx, cas)
    entree = cas.preuves["certification"]
    # Mémorisée d'abord : `apply_certifications` ne la rattachera plus.
    memoriser_certif_refusee(track, entree)
    cle = cle_certif(entree)
    track.certs.entries = [e for e in track.certs.entries if cle_certif(e) != cle]
    ctx.data_manager.record_certifications(track.id, track.certs.entries, track.certs.album_entries)
    return f"{entree.get('body')} {entree.get('certification')} retirée de « {track.title} »"


def _retirer_lrc(ctx: ContexteAction, cas: Cas) -> str:
    from src.utils.corrections_fiches import memoriser_lrc_refuse

    track = _fiche(ctx, cas)
    lrc = track.lyrics.synced
    if not lrc:
        raise LookupError("la fiche n'a plus de LRC")
    # Mémorisé : le résolveur ne le retiendra plus (même texte, quelle que soit
    # la source qui le resservirait).
    memoriser_lrc_refuse(track, lrc)
    n = ctx.data_manager.retirer_lrc(track.id, lrc)
    track.lyrics.synced = None
    return f"LRC retiré de « {track.title} » ({n} observation(s))"


def refuser_paroles_ytm(dm, track) -> str:
    """Les paroles de SECOURS (texte YouTube Music / LyricFind / Musixmatch) et
    le LRC YTM qui les accompagne sont ceux d'un AUTRE morceau : refusés (le
    résolveur ne les reprend plus, quelle que soit la source qui les
    resservirait) puis oubliés — sœurs comprises (`oublier_paroles_ytm`). Ne
    touche jamais des paroles Genius. Cas type : A2H « Pardonne moi » portait
    celles de « Pardonnez-moi » (2026-10-12)."""
    from src.utils.corrections_fiches import memoriser_lrc_refuse, memoriser_paroles_refusees

    source = (track.lyrics.source or "").lower()
    if not track.lyrics.text or not (source.startswith("source:") or source == "youtube music"):
        raise LookupError("la fiche n'a pas de paroles de secours YouTube Music")
    memoriser_paroles_refusees(track, track.lyrics.text)
    lrc_ytm = (track.lyrics.synced_source or "").lower().startswith("youtube")
    if track.lyrics.synced and lrc_ytm:
        memoriser_lrc_refuse(track, track.lyrics.synced)
    if not dm.oublier_paroles_ytm(track.id):
        raise RuntimeError("paroles non oubliées (voir le log)")
    track.lyrics.text = None
    if lrc_ytm:
        track.lyrics.synced = None
    return f"paroles de secours retirées de « {track.title} »" + (
        " (et leur LRC)" if lrc_ytm else ""
    )


def _deezer_appliquer(ctx: ContexteAction, cas: Cas) -> str:
    """Crée la fiche, rattache ou délie — exactement ce que fait la fenêtre des
    écarts, via `creer_lignes`, sur l'écart reconstruit depuis le signalement."""
    from src.services import ecarts_deezer

    ecart = ecarts_deezer.ecart_depuis(cas.preuves["ecart"], ctx.tracks)
    if ecart.nature in ("link_candidate", "link_review") and ecart.existing_track is None:
        raise LookupError("la fiche concernée n'est plus dans la discographie")
    return ecarts_deezer.creer_une_ligne(
        ctx.data_manager,
        ctx.artiste,
        ecart,
        lire_piste=ctx.renvois.get("lire_piste_deezer"),
    )


def _deezer_rattacher_isrc(ctx: ContexteAction, cas: Cas) -> str:
    """La piste Deezer « absente » dont l'ISRC est DÉJÀ celui d'une fiche, sous
    un autre titre (« Strass & paillettes » / « Strass et paillettes ») : la
    création s'y refuse sans conclure ; l'humain dit que c'est elle."""
    from src.services import ecarts_deezer

    ecart = ecarts_deezer.ecart_depuis(cas.preuves["ecart"], ctx.tracks)
    isrc = (ecart.piste.isrc or "").upper()
    fiches = [t for t in ctx.tracks.values() if t.isrc and str(t.isrc).upper() == isrc]
    if not fiches:
        return _rattacher_aux_fiches_des_membres(ctx, cas, isrc)
    if len(fiches) != 1:
        raise LookupError(
            f"{len(fiches)} fiche(s) portent l'ISRC {isrc or '—'} — rattachement à faire à la main"
        )
    ecart.nature, ecart.existing_track, ecart.matched_by = "link", fiches[0], "isrc_autre_titre"
    return ecarts_deezer.creer_une_ligne(ctx.data_manager, ctx.artiste, ecart)


def _rattacher_aux_fiches_des_membres(ctx: ContexteAction, cas: Cas, isrc: str) -> str:
    """L'ISRC n'est sur aucune fiche de la formation mais sur celle d'un de ses
    MEMBRES : la réédition créditée à la formation réunit leurs albums solo
    (*OSO / Hat Trick*, 33 pistes de Caballero & JeanJass, 2026-11-20). Le même
    enregistrement — une page Genius, lignes sœurs comprises — reçoit la
    parution chez chaque membre qui le porte ; aucune fiche n'est créée chez la
    formation. Deux enregistrements à cet ISRC : l'humain."""
    from src.services import ecarts_deezer

    dm = ctx.data_manager
    comptes = []
    for membre, fiche in fiches_des_membres_a_l_isrc(dm, ctx.artiste, isrc):
        ecart = ecarts_deezer.ecart_depuis(cas.preuves["ecart"], ctx.tracks)
        ecart.nature, ecart.existing_track, ecart.matched_by = "link", fiche, "isrc"
        # Au nom du MEMBRE : la parution se range chez l'artiste de la fiche
        # (`record_release_observations`), et c'est là que `delier` la cherche.
        comptes.append(f"{membre.name} : " + ecarts_deezer.creer_une_ligne(dm, membre, ecart))
    return " ; ".join(comptes)


def fiches_des_membres_a_l_isrc(dm, artiste, isrc: str) -> list[tuple[object, object]]:
    """`[(membre, fiche)]` : les fiches des membres de la formation à cet ISRC,
    d'UN seul enregistrement (une page Genius, lignes sœurs comprises) ; sinon
    `LookupError` (rien, ou deux enregistrements : l'humain)."""
    ids = dm.membres_portant_isrc(artiste.id, isrc)
    membres = {a.id: a for a in dm.artistes_de_la_base() if a.id in ids}
    paires = [
        (membres[m], t)
        for m in ids
        if m in membres
        for t in dm.get_artist_tracks(m)
        if t.isrc and str(t.isrc).upper() == isrc
    ]
    if len({t.genius_id or f"#{t.id}" for _, t in paires}) != 1:
        raise LookupError(
            f"{len(paires)} fiche(s) portent l'ISRC {isrc or '—'} — rattachement à faire à la main"
        )
    return paires


def _deezer_edition(ctx: ContexteAction, cas: Cas) -> str:
    """Une version Deezer qui est une ÉDITION de son morceau d'origine (radio
    edit, bonus, « Main Version » — décision utilisateur 2026-10-19 : une
    fiche, l'édition avec SA durée) : notée sur la fiche d'origine."""
    from src.utils import editions

    ecart = cas.preuves["ecart"]
    socle = ctx.tracks.get(ecart.get("socle_id"))
    if socle is None:
        raise LookupError("le morceau d'origine n'est plus dans la discographie")
    piste = ecart.get("piste") or {}
    editions.rattacher(
        ctx.data_manager,
        socle,
        piste.get("title") or cas.morceau,
        "deezer",
        duration=piste.get("duration"),
        deezer_id=piste.get("id"),
        isrc=piste.get("isrc"),
    )
    return f"« {piste.get('title') or cas.morceau} » noté en édition de « {socle.title} »"


def _kworb_links():
    from src.utils.kworb_links_manager import KworbLinksManager

    return KworbLinksManager()


def _date_kworb(cas: Cas):
    from datetime import datetime

    brute = cas.preuves.get("kworb_date")
    try:
        return datetime.fromisoformat(brute) if brute else None
    except ValueError:
        return None


def _kworb_meme_morceau(ctx: ContexteAction, cas: Cas) -> str:
    s = cas.preuves
    if not ctx.data_manager.record_spotify_streams(
        s["track_id"],
        s["streams"],
        "kworb",
        updated_at=_date_kworb(cas),
        daily_streams=s.get("daily"),
    ):
        raise RuntimeError("streams non écrits")
    _kworb_links().confirm(ctx.artiste.name, s["kworb_title"], s["track_id"])
    return f"« {s['kworb_title']} » lié à « {s.get('db_title')} »"


def _kworb_autre_morceau(ctx: ContexteAction, cas: Cas) -> str:
    _kworb_links().reject(ctx.artiste.name, cas.preuves["kworb_title"])
    return f"« {cas.preuves['kworb_title']} » : pas ce morceau (mémorisé)"


def _kworb_decision(voie: str):
    def executer(ctx: ContexteAction, cas: Cas) -> str:
        from src.scrapers.spotify_web_scraper import lire_identite_page
        from src.services import kworb_decisions

        proposition = {k: v for k, v in cas.preuves.items() if k not in ("kworb_date", "empreinte")}
        return kworb_decisions.appliquer(
            ctx.data_manager,
            ctx.artiste,
            proposition,
            voie,
            _date_kworb(cas),
            lire_page=lire_identite_page,
            links=_kworb_links(),
        )

    return executer


def _statut_lien(statut: str):
    def executer(ctx: ContexteAction, cas: Cas) -> str:
        nom, kind = cas.preuves["nom"], cas.preuves["kind"]
        if not ctx.data_manager.set_relation_status(ctx.artiste.id, nom, kind, statut):
            raise LookupError(f"lien « {nom} » introuvable")
        return f"« {nom} » {'confirmé' if statut == 'confirmed' else 'refusé'}"

    return executer


def _profils_genius(verdict: str):
    """👤 `profils_genius` : la décision humaine sur la paire, écrite dans
    `data/corrections/profils_genius.json` (réversible : `profils_genius.oublier`)."""

    def executer(ctx: ContexteAction, cas: Cas) -> str:
        from src.utils.profils_genius import decider

        (a, b), noms = cas.preuves["ids"], cas.preuves["noms"]
        decider(a, b, verdict, noms=noms, motif="décision au panneau")
        dit = "une même personne" if verdict == MEME else "deux personnes"
        return f"« {noms[0]} » et « {noms[1]} » : {dit}"

    return executer


def _renvoi(nom: str, *args_de_cas: Callable):
    def executer(ctx: ContexteAction, cas: Cas) -> str:
        ouvrir = ctx.renvois.get(nom)
        if ouvrir is None:
            raise LookupError(f"aucune fenêtre « {nom} » disponible ici")
        ouvrir(*(f(ctx, cas) for f in args_de_cas))
        return ""

    return executer


def _autre_fiche(ctx: ContexteAction, cas: Cas):
    autre = cas.preuves.get("garde") or (cas.preuves.get("autres") or [None])[0]
    if autre not in ctx.tracks:
        raise LookupError("l'autre fiche du doublon n'est plus dans la discographie")
    return ctx.tracks[autre]


# ── Le catalogue ────────────────────────────────────────────────────────────


def _action_retirer_lrc() -> Action:
    return Action(
        "retirer_lrc",
        "✖️ Retirer ce LRC",
        _retirer_lrc,
        "Retirer ce LRC ? Il ne sera plus retenu, même si une source le ressert.",
    )


def _noter_en_edition(garder_l_autre: bool):
    """♊ Même enregistrement, deux sorties : l'une des fiches devient une
    ÉDITION de l'autre (décision utilisateur) — sa ligne d'édition garde ses
    identifiants et sa durée, puis elle est fusionnée ET consignée
    (`editions.absorber` : jamais `merge_tracks` seul)."""

    def executer(ctx: ContexteAction, cas: Cas) -> str:
        from src.utils import editions

        fiche, autre = _fiche(ctx, cas), _autre_fiche(ctx, cas)
        socle, edition = (autre, fiche) if garder_l_autre else (fiche, autre)
        if not editions.absorber(ctx.data_manager, socle, edition):
            raise LookupError(f"« {edition.title} » n'a pas pu rejoindre « {socle.title} »")
        ctx.tracks.pop(edition.id, None)
        return f"« {edition.title} » notée en édition de « {socle.title} »"

    return executer


def _actions_noter_en_edition(cas: Cas) -> list[Action]:
    """Le sens que les titres désignent (`editions.gardee_par_le_titre` : la
    fiche au titre qui distingue est gardée), sinon les deux sens, au choix."""
    from src.utils.editions import gardee_par_le_titre

    titre, titre_autre = cas.morceau, cas.preuves.get("titre_autre")
    if not titre_autre:
        return []
    gardee = gardee_par_le_titre(titre, titre_autre)
    sens = [False, True] if gardee is None else [gardee == 1]
    actions = []
    for garder_l_autre in sens:
        socle, edition = (titre_autre, titre) if garder_l_autre else (titre, titre_autre)
        actions.append(
            Action(
                "noter_en_edition_autre" if garder_l_autre else "noter_en_edition",
                f"📎 « {edition} » en édition de « {socle} »",
                _noter_en_edition(garder_l_autre),
                f"Noter « {edition} » comme ÉDITION de « {socle} » ? Sa fiche est fusionnée "
                "dans l'autre (ses identifiants et sa durée gardés dans la ligne d'édition) ; "
                "une fusion ne se défait pas.",
            )
        )
    return actions


def _pour_video_partagee(cas: Cas) -> list[Action]:
    # Entre pages homonymes, la vidéo est à l'UNE d'elles : la retirer de
    # toutes serait faux.
    if cas.preuves.get("homonymes"):
        return []
    return [
        Action(
            "rejeter_video_partagee",
            "✖️ Retirer de ces fiches",
            _rejeter_video_partagee,
            f"Retirer cette vidéo de {len(cas.preuves.get('track_ids') or [])} fiche(s) ? "
            "Ses vues ne seront plus comptées pour elles.",
        )
    ]


def _pour_video(cas: Cas) -> list[Action]:
    return [
        Action(
            "rejeter_video",
            "✖️ Rejeter la vidéo",
            _rejeter_video,
            "Rejeter cette vidéo ? Ses vues ne seront plus comptées pour ce morceau.",
        )
    ]


def _pour_id_spotify_propose(cas: Cas) -> list[Action]:
    refuser = Action("refuser_id", "✖️ Refuser", _refuser_id_propose)
    if cas.preuves.get("spotify_id_fiche"):
        return [refuser]
    return [
        Action(
            "poser_id",
            "✔️ Poser l'ID",
            _poser_id_propose,
            f"Poser l'ID {cas.preuves['spotify_id_propose']} sur cette fiche ?",
            reseau=True,
        ),
        refuser,
    ]


def _pour_compteur_partage(cas: Cas) -> list[Action]:
    return [
        Action(
            "partager_compteur",
            "🧮 Compter sur l'autre fiche",
            _partager_compteur,
            "Ne plus compter ce compteur Spotify sur cette fiche ? L'ID reste ; le "
            "compteur ne compte que sur l'autre.",
        ),
        Action(
            "retirer_spotify",
            "✖️ Retirer l'ID Spotify",
            _retirer_spotify,
            f"Retirer l'ID {cas.preuves['spotify_id']} ? Les streams et mesures qui en "
            "découlent partent avec lui, et il ne sera plus reposé.",
        ),
    ]


def _pour_compteur_separe(cas: Cas) -> list[Action]:
    return [Action("recompter", "🧮 Compter ici", _recompter)]


def _pour_id_spotify(cas: Cas) -> list[Action] | None:
    if not cas.preuves.get("spotify_id"):
        return None
    return [
        Action(
            "retirer_spotify",
            "✖️ Retirer l'ID Spotify",
            _retirer_spotify,
            f"Retirer l'ID {cas.preuves['spotify_id']} ? Les streams et mesures qui en "
            "découlent partent avec lui, et il ne sera plus reposé.",
        )
    ]


def _pour_discogs_contredit(cas: Cas) -> list[Action]:
    return [
        Action(
            "discogs_musicbrainz",
            f"Page {cas.preuves['musicbrainz']} (MusicBrainz)",
            _choisir_discogs("musicbrainz"),
        ),
        Action(
            "discogs_disques",
            f"Page {cas.preuves['disques']} (disques)",
            _choisir_discogs("disques"),
        ),
    ]


def _pour_id_deezer(cas: Cas) -> list[Action] | None:
    if not cas.preuves.get("deezer_id"):
        return None
    return [
        Action(
            "delier_deezer",
            "✂️ Délier Deezer",
            _delier_deezer,
            f"Retirer l'ID Deezer {cas.preuves['deezer_id']} ? L'ISRC, la durée et les "
            "mesures qui en découlent partent avec lui.",
        )
    ]


def _pour_songbpm(cas: Cas) -> list[Action]:
    return [
        Action(
            "retirer_songbpm",
            "✖️ Retirer SongBPM",
            _retirer_songbpm,
            "Retirer BPM, tonalité et durée donnés par SongBPM pour ce morceau ?",
        )
    ]


def _pour_mesures(cas: Cas) -> list[Action]:
    sources = sorted((cas.preuves.get("bpm") or cas.preuves.get("tonalites") or {}).keys())
    return [
        Action(
            f"ecarter_{s}",
            f"✖️ Écarter {s}",
            _ecarter_source(s),
            f"Retirer BPM et tonalité mesurés par {s} pour ce morceau ?",
        )
        for s in sources
    ]


def _pour_meme_enregistrement(cas: Cas) -> list[Action]:
    fusion = Action(
        "fusionner",
        "🔀 Fusionner…",
        _renvoi("fusion", _fiche, _autre_fiche),
        resout=False,
    )
    return [fusion, *_actions_noter_en_edition(cas)]


def _pour_doublon(cas: Cas) -> list[Action]:
    d = cas.detecteur
    fusion = Action(
        "fusionner",
        "🔀 Fusionner…",
        _renvoi("fusion", _fiche, _autre_fiche),
        resout=False,
    )
    if d == "doublon_lrc":
        # Pas le même morceau après examen : c'est alors le LRC qui est faux.
        return [fusion, _action_retirer_lrc()]
    return [fusion]


def _pour_meme_projet(cas: Cas) -> list[Action]:
    return [
        Action(
            "meme_projet",
            "💽 Même projet",
            _reunir_le_projet,
            "Réunir ces éditions en un seul projet ? Leurs streams d'album et leur "
            "nature seront ceux d'un même disque.",
        )
    ]


def _pour_profils_genius(cas: Cas) -> list[Action] | None:
    if cas.preuves.get("profil_non_lu"):
        return None
    return [
        Action(
            "meme_personne",
            "👤 Même personne",
            _profils_genius(MEME),
            "Ces deux profils Genius sont-ils une même personne ? Ses crédits se "
            "réuniront (graphe du studio, graphies, participation).",
        ),
        Action("deux_personnes", "≠ Deux personnes", _profils_genius(DEUX)),
    ]


def _pour_page_remplacante(cas: Cas) -> list[Action]:
    return [
        Action(
            f"rattacher_page_{gid}",
            f"🔗 Page de {artiste} (#{gid})",
            _rattacher_page(gid),
            "Rattacher cette page à la fiche ? Les crédits et paroles lus sur "
            "l'ancienne page seront effacés, puis relus.",
            reseau=True,
        )
        for gid, artiste in cas.preuves["pages"]
    ]


def _pour_hors_du_disque(cas: Cas) -> list[Action]:
    return [
        Action(
            "sortir_du_disque",
            "💿 Sortir du disque",
            _sortir_du_disque,
            f"Sortir cette fiche de « {cas.preuves['parution']} » ? Elle n'y sera plus "
            "rangée, même si sa page Genius l'y range encore.",
        )
    ]


def _pour_liens_proposes(cas: Cas) -> list[Action]:
    refuser = Action("refuser_lien", "✖️ Refuser", _statut_lien("refused"))
    if cas.preuves.get("kind") == "alias":
        return [Action("confirmer_lien", "✔️ Confirmer", _statut_lien("confirmed")), refuser]
    # Une formation demande sa nature (groupe / collectif) : la fenêtre Groupes.
    return [Action("groupes", "👥 Arbitrer…", _renvoi("groupes"), resout=False), refuser]


def _pour_lrc(cas: Cas) -> list[Action]:
    return [_action_retirer_lrc()]


def _pour_paroles_autre_fiche(cas: Cas) -> list[Action]:
    # Les paroles de secours (et le LRC YTM qui les accompagne), ou le LRC
    # seul : les deux gestes existants (2026-10-30).
    textes = cas.preuves.get("textes") or []
    actions = []
    if any(t.startswith("paroles") for t in textes):
        actions.append(
            Action(
                "refuser_paroles",
                "✖️ Retirer ces paroles",
                lambda c, k: refuser_paroles_ytm(c.data_manager, _fiche(c, k)),
                "Retirer ces paroles de secours ? Elles ne seront plus reprises.",
            )
        )
    if any(t.startswith("LRC") for t in textes):
        actions.append(_action_retirer_lrc())
    return actions


def _pour_certif(cas: Cas) -> list[Action] | None:
    if not cas.preuves.get("certification"):
        return None
    return [
        Action(
            "retirer_certif",
            "✖️ Retirer la certification",
            _retirer_certif,
            "Retirer cette certification de ce morceau ? Elle ne lui sera plus rattachée.",
        )
    ]


def _pour_kworb_a_confirmer(cas: Cas) -> list[Action]:
    return [
        Action("kworb_meme", "✔️ Même morceau", _kworb_meme_morceau),
        Action("kworb_autre", "✖️ Autre morceau", _kworb_autre_morceau),
    ]


def _pour_kworb_proposition(cas: Cas) -> list[Action]:
    from src.services import kworb_decisions

    propose = cas.preuves.get("proposition")
    return [
        Action(
            f"kworb_{v}",
            ("★ " if v == propose else "") + kworb_decisions.LIBELLES[v],
            _kworb_decision(v),
            reseau=v in ("collab", "tiers"),
        )
        for v in kworb_decisions.voies_possibles(cas.preuves)
    ]


def _separer_morceau_cache(ctx: ContexteAction, cas: Cas) -> str:
    """La fiche du morceau caché : celle qui porte déjà son titre, sinon une neuve."""
    from src.services import morceaux_caches
    from src.utils.version_descriptors import meme_titre_normalise

    principal, titre = ctx.tracks[cas.track_id], cas.preuves.get("titre")
    memes = [
        t
        for t in ctx.tracks.values()
        if titre and t is not principal and meme_titre_normalise(t.title, titre)
    ]
    if len(memes) > 1:
        raise ValueError(f"plusieurs fiches s'appellent « {titre} »")
    coupure = cas.preuves["annonce"]
    if memes:
        morceaux_caches.relier(
            ctx.data_manager, principal, memes[0], ctx.artiste.name, coupure=coupure
        )
        return f"« {memes[0].title} » relié à « {principal.title} »"
    cree = morceaux_caches.creer(ctx.data_manager, ctx.artiste, principal, titre, coupure=coupure)
    return f"« {cree.title} » créé, morceau caché de « {principal.title} »"


def _pour_morceau_cache(cas: Cas) -> list[Action]:
    nom = cas.preuves.get("titre") or "sans titre connu"
    return [
        Action(
            "separer_morceau_cache",
            "🤫 Lui donner sa fiche",
            _separer_morceau_cache,
            f"Donner sa fiche au morceau caché ({nom}) ? Une fiche déjà à ce titre est "
            "reliée au lieu d'être recréée, et son texte quitte ces paroles.",
        )
    ]


def _pour_ecart_deezer(cas: Cas) -> list[Action] | None:
    d = cas.detecteur
    if not cas.preuves.get("ecart"):
        return None
    libelles = {
        "deezer_link_candidate": "🔗 Rattacher",
        "deezer_link_review": "✂️ Délier",
    }
    libelle = libelles.get(d, "✚ Créer la fiche")
    ecart = cas.preuves["ecart"]
    en_plus = []
    if d not in libelles and (ecart.get("piste") or {}).get("isrc"):
        # La création s'y refuse (« l'ISRC d'une fiche peut être faux ») :
        # c'est à l'humain de dire que c'est bien le même enregistrement.
        en_plus.append(
            Action(
                "deezer_rattacher_isrc",
                "🔗 Rattacher à la fiche du même ISRC",
                _deezer_rattacher_isrc,
                f"Rattacher « {cas.morceau} » à la fiche qui porte déjà son ISRC ?",
            )
        )
    if d == "deezer_version" and ecart.get("socle_id"):
        en_plus.append(
            Action(
                "deezer_edition",
                "📎 Édition du morceau d'origine",
                _deezer_edition,
                f"Noter « {cas.morceau} » comme ÉDITION de son morceau d'origine (sa "
                "durée gardée à part), sans créer de fiche ?",
            )
        )
    return en_plus + [
        Action(
            "deezer_appliquer",
            libelle,
            _deezer_appliquer,
            f"{libelle.split(' ', 1)[1]} « {cas.morceau} » ?",
            reseau=d not in libelles,  # une fiche créée relit la piste chez Deezer
        ),
        Action("ecarts_deezer", "💿 Écarts Deezer…", _renvoi("ecarts_deezer"), resout=False),
    ]


def _pour_deezer(cas: Cas) -> list[Action]:
    return [Action("ecarts_deezer", "💿 Écarts Deezer…", _renvoi("ecarts_deezer"), resout=False)]


#: Par détecteur, ce qui propose ses actions : le PREMIER qui en rend. `None` veut dire
#: « ces preuves ne sont pas les miennes » (un ID de catalogue partagé est de Spotify ou
#: de Deezer), et passe la main.
_PROPOSITIONS: dict[str, tuple[Callable[[Cas], list[Action] | None], ...]] = {
    "video_partagee": (_pour_video_partagee,),
    **dict.fromkeys(
        ("video_etrangere", "recherche_perimee", "video_trop_longue", "video_morte"),
        (_pour_video,),
    ),
    "id_spotify_propose": (_pour_id_spotify_propose,),
    "compteur_partage": (_pour_compteur_partage,),
    "compteur_separe": (_pour_compteur_separe,),
    **dict.fromkeys(_CODES_ID_SPOTIFY, (_pour_id_spotify,)),
    "discogs_contredit": (_pour_discogs_contredit,),
    "duree_deezer": (_pour_id_deezer,),
    "id_catalogue_partage": (_pour_id_spotify, _pour_id_deezer),
    **dict.fromkeys(_CODES_SONGBPM, (_pour_songbpm,)),
    **dict.fromkeys(("bpm", "tonalite"), (_pour_mesures,)),
    **dict.fromkeys(_CODES_DOUBLON, (_pour_doublon,)),
    "meme_enregistrement": (_pour_meme_enregistrement,),
    "meme_projet": (_pour_meme_projet,),
    "profils_genius": (_pour_profils_genius,),
    "page_remplacante": (_pour_page_remplacante,),
    "hors_du_disque": (_pour_hors_du_disque,),
    "morceau_cache": (_pour_morceau_cache,),
    "liens_proposes": (_pour_liens_proposes,),
    **dict.fromkeys(("lrc_douteux", "lrc_autre_fiche", "lrc_original", "lrc_live"), (_pour_lrc,)),
    "paroles_autre_fiche": (_pour_paroles_autre_fiche,),
    **dict.fromkeys(("certif_date", "certif_autre_titre"), (_pour_certif,)),
    "kworb_a_confirmer": (_pour_kworb_a_confirmer,),
    "kworb_proposition": (_pour_kworb_proposition,),
}
#: Les détecteurs `deezer_*`, un par nature d'écart (`services/ecarts_deezer`).
_PROPOSITIONS_DEEZER = (_pour_ecart_deezer, _pour_deezer)


def actions_pour(cas: Cas) -> list[Action]:
    """Les actions proposées pour un cas (hors « ✓ Normal », toujours là)."""
    propositions = _PROPOSITIONS.get(cas.detecteur, ())
    if cas.detecteur.startswith("deezer_"):
        propositions += _PROPOSITIONS_DEEZER
    return next((a for f in propositions if (a := f(cas)) is not None), [])


#: Le ✖ de la fiche : (geste du panneau, preuve qui porte la donnée visée).
_REFUS_DE_LA_FICHE: dict[str, tuple[Callable, str | None]] = {
    "spotify": (_retirer_spotify, "spotify_id"),
    "deezer": (_delier_deezer, "deezer_id"),
    "video": (_rejeter_video, "video_id"),
    "certif": (_retirer_certif, "certification"),
    "lrc": (_retirer_lrc, None),
}


def _geste_de_fiche(executer_: Callable, dm, artiste, track, preuves: dict) -> str:
    """Le geste du panneau, demandé depuis la fiche au lieu d'un cas."""
    cas = Cas("fiche", track.id, track.title, "", preuves=preuves)
    return executer_(ContexteAction(dm, artiste, {track.id: track}), cas)


def refuser_sur_la_fiche(dm, artiste, track, nature: str, valeur=None) -> str:
    """Un ✖ de la fiche fait exactement ce que fait celui du panneau."""
    executer_, preuve = _REFUS_DE_LA_FICHE[nature]
    return _geste_de_fiche(executer_, dm, artiste, track, {preuve: valeur} if preuve else {})


def sortir_du_disque(
    dm, artiste, track, release_id: int, titre: str, remplacement: int | None = None
) -> str:
    """« Retirer d'une parution » : le geste 💿 `hors_du_disque` du panneau."""
    preuves = {"release_id": release_id, "parution": titre, "remplacement": remplacement}
    return _geste_de_fiche(_sortir_du_disque, dm, artiste, track, preuves)


def executer(action: Action, ctx: ContexteAction, cas: Cas) -> str:
    """Exécute l'action ; si elle RÉSOUT le cas, le signalement éventuel quitte la
    liste sans attendre le prochain run. Lève en cas d'échec (l'appelant l'affiche)."""
    compte_rendu = action.executer(ctx, cas)
    if action.resout:
        ctx.data_manager.retirer_signalement(ctx.artiste.id, cas.detecteur, cas.cle)
        logger.info(f"À trancher — {action.code} : {compte_rendu}")
    return compte_rendu
