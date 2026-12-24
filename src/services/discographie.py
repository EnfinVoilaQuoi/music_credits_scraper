"""Récupération de la discographie d'un artiste (API Genius) — sans widget.

Extrait du worker `src/gui/workers/retrieval.py` (2026-09-14) : la dédup à trois
niveaux, la préservation des données enrichies à la fusion, l'historique des
suppressions, le rematch des certifs, les images et la boucle de sauvegarde
vivaient dans une closure GUI. Ici, `fusionner()` est PURE (testable sans base)
et `run()` orchestre ; la GUI et la CLI l'appellent toutes deux.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from src.api.genius_api import MorceauxListes
from src.models import Artist, Track
from src.services.runtime import Bilan, Hooks, Runtime
from src.utils.credits_genius_api import SOURCE_API
from src.utils.credits_genius_api import unir as unir_credits
from src.utils.logger import etape_de_flux, get_logger
from src.utils.pages_genius import page_non_morceau, pistes_du_catalogue
from src.utils.title_matching import cle_album
from src.utils.version_descriptors import (
    titre_generique,
    titre_sans_son_disque,
    titres_confondus,
)

logger = get_logger(__name__)


@dataclass(frozen=True)
class OptionsDisco:
    """Les cases du dialogue « Discographie ». `max_songs=None` = illimité :
    un plafond ampute la discographie, il ne sert qu'au debug."""

    max_songs: int | None = None
    include_features: bool = True
    prefill: bool = True
    update_only: bool = False
    #: Les autres rôles secondaires (écriture, composition, chœurs…) : par
    #: défaut aussi (décision utilisateur 2026-11-22 — sans eux, un rôle
    #: d'auteur ne crée pas la fiche : Shurik'n, « Revoir un printemps »).
    include_secondary: bool = True
    #: Les PRODS de l'artiste pour d'autres : un statut à part entière
    #: (`participation.PROD`), donc gardées par défaut (décision 2026-09-26).
    include_prods: bool = True
    respect_deleted: bool = True
    download_images: bool = True
    # Deezer (artiste, catalogue, écarts) n'est plus une fin de run de la
    # discographie : c'est l'étape Identité (2026-09-28). Disco = Genius seul.
    #: Compléter les albums de l'artiste par leur tracklist Genius : les titres
    #: signés par un autre (intro d'un DJ, interlude d'un beatmaker) et ceux que
    #: la liste des morceaux omet (décision utilisateur 2026-09-24).
    tracklists: bool = True


@dataclass
class BilanDisco(Bilan):
    recuperes: int = 0
    nouveaux: int = 0
    mis_a_jour: int = 0
    doublons_evites: int = 0
    sauves: int = 0
    supprimes_ignores: int = 0
    #: Fiches de version qui ont hérité de leur original (`services.versions`).
    heritages: int = 0
    #: Pages NON MUSICALES écartées (interviews, discours… — par le titre dès la
    #: liste, par le nom d'« album » Genius une fois la fiche détail lue).
    non_musique: list = field(default_factory=list)
    #: Pages d'édition de diffusion notées sur leur original au lieu d'une fiche.
    editions: int = 0
    #: Titres ajoutés par la tracklist d'un album de l'artiste.
    titres_album: int = 0
    #: Doublons « X (Unreleased) » / « X » fusionnés (même morceau inédit).
    fusions_inedits: list = field(default_factory=list)
    #: Pages d'édition de diffusion absorbées par leur original (`editions`).
    fusions_editions: list = field(default_factory=list)
    #: Medleys liés à leurs fiches par la règle des titres joints.
    medleys: list = field(default_factory=list)
    #: ID Genius de formations posés, et formations signalées sans ID.
    formations_ids: list = field(default_factory=list)
    formations_signalees: list = field(default_factory=list)
    albums_api: int = 0
    dates_api: int = 0
    images: int = 0
    featurings_total: int = 0
    total_en_base: int = 0
    #: Pages désactivées (vides : remplies ou constat expiré ; supprimées : la page répond).
    pages_reactivees: int = 0
    #: Pages Genius recréées sous un autre ID, rattachées à la fiche dont la page
    #: est supprimée (« page → fiche », `pages_supprimees`).
    pages_recreees: list[str] = field(default_factory=list)
    #: Certifs/relations recalculées mais NON enregistrées (contrôle de fin de flux).
    oublies: list[str] = field(default_factory=list)
    #: Lots écrits au fil de l'eau, et les fiches qu'ils ont traitées.
    lots: int = 0
    traitees: list = field(default_factory=list, repr=False)
    #: Fiches de l'artiste AVANT l'étape (les autres sont nées d'elle, `sorties`).
    ids_avant: frozenset = field(default_factory=frozenset, repr=False)


@dataclass
class Fusion:
    nouveaux: int = 0
    mis_a_jour: int = 0
    doublons_evites: int = 0


def _gid_int(t: Track) -> int | None:
    try:
        return int(t.genius_id) if t.genius_id else None
    except (TypeError, ValueError):
        return None


def roles_connus_pour_maj(tracks: list[Track]) -> dict:
    """Mode MàJ : relation de l'artiste déjà constatée par morceau, au format du
    verdict de `GeniusAPI._verify_artist_credit` — la vérification au détail
    n'est alors payée que pour les morceaux nouveaux."""
    roles = {}
    for t in tracks:
        if not t.genius_id:
            continue
        if t.secondary_role:
            roles[t.genius_id] = ("secondary", t.secondary_role)
        else:
            roles[t.genius_id] = ("feat" if t.is_featuring else "primary", None)
    return roles


def known_genius_ids_pour_maj(tracks: list[Track]) -> set:
    """Mode MàJ : titres dont les données media sont DÉJÀ complètes, exclus du
    prefill API. Un lien YouTube 'search_auto' (recherche persistée) ne compte
    PAS comme complet : l'appel Genius doit pouvoir le remplacer par le lien
    officiel (genius_media). Cf. JOURNAL 2026-07-02."""
    return {
        t.genius_id
        for t in tracks
        if t.genius_id
        and (t.album or t.album_override)
        and t.spotify_id
        and t.youtube_url
        and t.youtube_url_source != "search_auto"
    }


def details_lus_recemment(tracks: list[Track], a_relire=()) -> set:
    """Mode MàJ : pages dont le détail Genius a été lu dans le délai des constats
    (`peremption.constat_perime` : 30 j si la sortie a moins d'un an, 180 j sinon —
    décision utilisateur 2026-12-22). Le constat vit en base : jugé sur les fiches
    NEUVES de la liste, qui ne le portent pas, `Track.detail_genius_a_lire` faisait
    relire toutes les pages incomplètes à chaque MàJ (Kanye West : 2 824 pages,
    98 min, 7 % de changées). `a_relire` : les fiches (id) lues quand même. Le mode
    complet, lui, relit tout."""
    from src.utils.peremption import constat_perime

    return {
        t.genius_id
        for t in tracks
        if t.genius_id
        and t.id not in a_relire
        and not constat_perime(t.genius_detail_checked_at, t.release_date)
    }


def _pages_vides_desactivees(runtime: Runtime, artist: Artist) -> set[int]:
    """Les fiches désactivées parce que leur page était vide : leur détail se relit
    à chaque run, c'est lui qui les fait revenir (`pages_vides`)."""
    from src.services.pages_vides import MOTIF_PAGE_VIDE

    if runtime.disabled is None:
        return set()
    motifs = runtime.disabled.load_motifs(artist.name)
    return {tid for tid, m in motifs.items() if m.get("motif") == MOTIF_PAGE_VIDE}


def fusionner(
    nouveaux: list[Track], existants: list[Track], *, should_stop=lambda: False
) -> Fusion:
    """Rapproche chaque morceau fraîchement récupéré d'un morceau en base et
    lui transfère ce que l'API Genius ne fournit pas.

    Quatre niveaux, du plus sûr au plus lâche : `genius_id` → (titre, album) →
    titre seul (doublons de casse : on prend le candidat le plus COMPLET) →
    titre ÉQUIVALENT d'une autre graphie (`_fiche_sans_page_equivalente`).
    Les trois derniers ne rattachent un morceau Genius qu'à une fiche SANS
    genius_id (même règle que `save_track`, e36).
    Quand un existant est trouvé : bpm / tonalité / paroles / crédits / certifs
    sont PRÉSERVÉS si le nouveau ne les porte pas, et `track.id` est repris —
    c'est lui qui fait de `save_track` un UPDATE. Mute `nouveaux`, pure sinon.
    """
    par_gid: dict = {}
    par_titre_album: dict = {}
    par_titre: dict[str, list[Track]] = {}
    for t in existants:
        if t.genius_id:
            par_gid[t.genius_id] = t
        par_titre_album[(t.title.lower().strip(), cle_album(t.album or ""))] = t
        par_titre.setdefault(t.title.lower().strip(), []).append(t)

    fusion = Fusion()
    adoptees: set = set()
    for track in nouveaux:
        if should_stop():
            logger.info("⏹️ Arrêt demandé — dédup interrompue")
            break
        existant = None
        # e36 : un morceau qui a un genius_id ne se rattache PAR TITRE qu'à une
        # fiche SANS genius_id (adoption d'une fiche Deezer / Kworb). Une fiche
        # au même titre qui porte un AUTRE genius_id est un AUTRE morceau (la
        # cover d'un tiers, un homonyme) : reprendre son `track.id` faisait de
        # `save_track` un UPDATE qui réécrivait sa fiche avec l'autre morceau.
        # Une fiche sans genius_id ne s'adopte qu'UNE fois par run : `existants`
        # est l'instantané du début, où elle reste « sans genius_id » après sa
        # première adoption — Kanye « Reborn » (KIDS SEE GHOSTS) puis la cover de
        # Dirty Nice s'étaient rattachés à la même fiche (2026-09-24).
        adoptable = (
            (lambda t: not t.genius_id and t.id not in adoptees)
            if track.genius_id
            else (lambda t: True)
        )
        if track.genius_id and track.genius_id in par_gid:
            existant = par_gid[track.genius_id]
        else:
            key = (track.title.lower().strip(), cle_album(track.album or ""))
            existant = par_titre_album.get(key)
            if existant is not None and not adoptable(existant):
                existant = None
        if existant is None and not titre_generique(track.title):
            # Un titre générique (« Intro », « Interlude ») n'est rapproché que
            # par (titre, album) ci-dessus : un par projet, jamais par titre seul.
            candidats = [t for t in par_titre.get(track.title.lower().strip(), []) if adoptable(t)]
            if candidats:
                if len(candidats) > 1:
                    logger.warning(
                        f"⚠️ Doublon de casse détecté pour '{track.title}': "
                        f"{len(candidats)} versions"
                    )
                    fusion.doublons_evites += 1
                existant = max(
                    candidats,
                    key=lambda t: (
                        bool(t.album),
                        bool(t.audio.bpm),
                        bool(t.lyrics.text),
                        len(t.credits),
                    ),
                )
        if existant is None and track.genius_id:
            existant = _fiche_sans_page_equivalente(track, existants, adoptable)
        if existant is None:
            fusion.nouveaux += 1
            continue
        fusion.mis_a_jour += 1
        # L'API Genius ne fournit ni BPM, ni tonalité, ni paroles, ni certifs.
        if not track.audio.bpm and existant.audio.bpm:
            track.audio.bpm = existant.audio.bpm
        if not track.audio.musical_key and existant.audio.musical_key:
            track.audio.musical_key = existant.audio.musical_key
        if not track.lyrics.text and existant.lyrics.text:
            track.lyrics.text = existant.lyrics.text
            track.lyrics.present = existant.lyrics.present
        if track.lyrics.instrumental is None:
            track.lyrics.instrumental = existant.lyrics.instrumental
        # Des crédits DÉFINITIFS portés par la fiche neuve l'emportent, comme
        # le reste ; des crédits PROVISOIRES de l'API (vérification d'un rôle
        # secondaire, prefill) ne remplacent rien — ils s'UNISSENT à la base,
        # car `save_track` réécrit la table depuis l'objet : les préférer
        # effacerait les crédits scrapés.
        if existant.credits and all(c.source == SOURCE_API for c in track.credits):
            track.credits = unir_credits(existant.credits, track.credits)
        if not track.certs.entries and existant.certs.entries:
            track.certs.entries = existant.certs.entries
        # Celles d'ALBUM viennent des projets, reposées une fois en fin d'étape
        # (`regrouper_projets`) : d'ici là, la fiche garde celles de la base.
        if not track.certs.album_entries and existant.certs.album_entries:
            track.certs.album_entries = existant.certs.album_entries
        # L'album de la base, quand la page n'a pas été relue (MàJ : pas de
        # prefill des fiches connues). `save_track` le garde déjà (COALESCE),
        # mais la pose des certifs, AVANT le save, lit l'objet : sans album,
        # elle vidait les certifs d'album (2026-11-22, lot `disco --maj` :
        # Dosseh 68 fiches → 0, OrelSan 108 → 0, Travis Scott 170 → 2).
        if not track.album and existant.album:
            track.album = existant.album
        if track.genius_id and not existant.genius_id:
            adoptees.add(existant.id)
        track.id = existant.id
    return fusion


def _fiche_sans_page_equivalente(track: Track, existants: list[Track], adoptable) -> Track | None:
    """4ᵉ niveau : une fiche SANS page Genius (créée par les écarts Deezer, une
    décision Kworb) au titre ÉQUIVALENT mais d'une autre graphie — apostrophe
    ’/', « œ », « (feat. X) », « (Live 2006) » / « - Live 2006 », « 3 G » /
    « 3G ». Les niveaux 2 et 3 comparent `title.lower()` : la complétion des
    tracklists a ainsi DOUBLÉ 22 fiches (CORRECTIFS 1.1, 2026-10-09 — Diam's
    ×11 *Au tour de ma bulle*, A2H « J'observe et je retiens »).

    Un titre générique ne s'adopte que dans son album (un par projet), et se
    compare SANS le nom de son disque que Genius lui ajoute (« Intro
    (Adamant-ium) » = « Intro » sur *Adamant-ium* : Shurik'n, 2026-10-22, un
    doublon aux mêmes ISRC et ID). Plusieurs candidats : celui du même album,
    sinon RIEN — on ne choisit pas au hasard.
    """
    titre = titre_sans_son_disque(track.title, track.album)
    candidats = [
        t
        for t in existants
        if adoptable(t)
        and not t.genius_id
        and titres_confondus(titre_sans_son_disque(t.title, t.album), titre)
    ]
    meme_album = [
        t for t in candidats if track.album and cle_album(t.album or "") == cle_album(track.album)
    ]
    if titre_generique(titre):
        candidats = meme_album
    if len(candidats) == 1:
        return candidats[0]
    if len(meme_album) == 1:
        return meme_album[0]
    if candidats:
        logger.warning(
            f"⚠️ « {track.title} » : {len(candidats)} fiches sans page Genius au titre "
            f"équivalent ({', '.join(t.title for t in candidats)}) — aucune adoptée"
        )
    return None


def _rattacher_editions(dm, nouveaux: list[Track], existants: list[Track]) -> tuple[list, int]:
    """Une page Genius d'ÉDITION de diffusion (« Impossible (Radio Edit) ») dont
    l'original a sa fiche n'en crée pas une seconde : elle est notée sur
    l'original (`track_editions`), sa page Genius comprise — le run suivant
    la reconnaît et ne la recrée pas (décision utilisateur 2026-09-24)."""
    from src.utils import editions

    gardes, rattachees = [], 0
    connus = {t.genius_id for t in existants if t.genius_id}
    for t in nouveaux:
        socle = (
            None
            if t.genius_id in connus
            else editions.socle_de(t.title, existants, principal=t.primary_artist_name)
        )
        if socle is None or not socle.id:
            gardes.append(t)
            continue
        editions.rattacher(dm, socle, t.title, "genius", genius_id=t.genius_id)
        rattachees += 1
    if rattachees:
        logger.info(f"🎚️ {rattachees} édition(s) de diffusion notée(s) sur leur original")
    return gardes, rattachees


def _filtrer_supprimes(
    runtime: Runtime, artist: Artist, nouveaux: list[Track], respect_deleted: bool
) -> tuple[list[Track], int]:
    """Historique des suppressions : ne pas réajouter ce que l'utilisateur a
    retiré — ou, s'il l'a explicitement réautorisé, purger l'historique."""
    deleted_ids = runtime.deleted.load_deleted_ids(artist.name)
    if not deleted_ids:
        return nouveaux, 0
    if respect_deleted:
        gardes = [t for t in nouveaux if _gid_int(t) not in deleted_ids]
        return gardes, len(nouveaux) - len(gardes)
    for t in nouveaux:
        gid = _gid_int(t)
        if gid in deleted_ids:
            runtime.deleted.remove_deleted(artist.name, gid)
    return nouveaux, 0


def genius_ids_ecartes(runtime: Runtime, artist: Artist) -> set[int]:
    """Pages Genius que l'import ÉCARTE VOLONTAIREMENT pour cet artiste : les
    morceaux supprimés par l'utilisateur, les pages fusionnées à la main dans une
    autre fiche, les éditions rattachées à leur fiche — les ensembles que `run`
    filtre (lui y ajoute l'option `respect_deleted`). Lu par la vérification des
    nouveautés, qui sans lui reproposait à chaque fois ce que l'import refuse
    (Django : 4 morceaux brésiliens et indiens d'un homonyme, supprimés en
    juillet, toujours en 🆕)."""
    from src.utils.corrections_fiches import genius_ids_absorbes

    return (
        runtime.deleted.load_deleted_ids(artist.name)
        | genius_ids_absorbes(artist.name)
        | editions_absorbees(runtime.data_manager, artist)
    )


def editions_absorbees(dm, artist: Artist) -> set[int]:
    """Pages Genius notées en ÉDITION d'une fiche de l'artiste ou d'un de ses
    GROUPES. Un groupe apporte tous ses morceaux au membre (sa discographie
    réunie) : la page qu'il a absorbée ne fait pas une fiche à part chez le
    membre — Big Boi « Sole Sunday (Dirty Mix) », édition de « Sole Sunday »
    chez OutKast, recréée chez lui et dont l'ISRC était celui d'une autre fiche
    (invariant `isrc_edition_autre_fiche`, 2026-12-02)."""
    pages = dm.get_artist_edition_genius_ids(artist.id)
    for rel in dm.get_artist_relations(artist.id):
        if rel.kind != "member_of" or rel.formation != "groupe" or not rel.related_name:
            continue
        groupe_id = rel.related_artist_id
        if groupe_id is None and (groupe := dm.get_artist_by_name(rel.related_name)) is not None:
            groupe_id = groupe.id
        if groupe_id:
            pages |= dm.get_artist_edition_genius_ids(groupe_id)
    return pages


def _filtrer_non_musique(
    nouveaux: list[Track], catalogue: frozenset[str] = frozenset()
) -> tuple[list[Track], list[str]]:
    """Pages non musicales que seul le NOM D'ALBUM trahit (« On Politics »
    rangé dans *Visionary Streams of Consciousness*) : le titre est déjà filtré
    à la liste, l'album n'est connu qu'après la fiche détail (prefill)."""
    gardes, ecartes = [], []
    for t in nouveaux:
        if page_non_morceau(t.title, t.album, catalogue) == "non-musique":
            ecartes.append(f"{t.title} ({t.album})" if t.album else t.title)
        else:
            gardes.append(t)
    return gardes, ecartes


#: Un lot de fiches est traité et écrit dès que dix minutes de lecture se sont
#: écoulées ou qu'il compte autant de fiches (2026-12-06 : la discographie
#: n'écrivait qu'à la fin, comme l'étape crédits qui a perdu 6 h de Future).
INTERVALLE_LOT = timedelta(minutes=10)
TAILLE_LOT_MAX = 200


class LotsAuFil:
    """Fiches prêtes, confiées à `traiter` par lots : toutes les
    `INTERVALLE_LOT`, ou dès `TAILLE_LOT_MAX` fiches. `vider` passe le reste."""

    def __init__(self, traiter, intervalle=None, taille_max=None, horloge=datetime.now):
        self._traiter = traiter
        self._intervalle = intervalle
        self._taille_max = taille_max
        self._horloge = horloge
        self._lot: list[Track] = []
        self._depuis = horloge()

    def ajouter(self, track: Track) -> None:
        self._lot.append(track)
        intervalle = INTERVALLE_LOT if self._intervalle is None else self._intervalle
        taille_max = TAILLE_LOT_MAX if self._taille_max is None else self._taille_max
        if len(self._lot) >= taille_max or self._horloge() - self._depuis >= intervalle:
            self.vider()

    def vider(self) -> None:
        lot, self._lot = self._lot, []
        self._depuis = self._horloge()
        if lot:
            self._traiter(lot)


def _lire_les_details(runtime: Runtime, a_lire: list[Track], au_fil: LotsAuFil, hooks) -> None:
    """Le détail `GET /songs/{id}` de chaque page (album, Spotify, YouTube,
    relations), chaque fiche lue confiée aux lots. Un arrêt laisse les pages non
    lues au run suivant ; les lues sont écrites."""
    import time

    from src.config import DELAY_BETWEEN_REQUESTS

    if not a_lire:
        return
    n_feats = sum(1 for t in a_lire if t.is_featuring)
    logger.info(
        f"🎫 Genius API (album/Spotify/YouTube/relations) : "
        f"{len(a_lire)} morceau(x) dont {n_feats} feat(s)…"
    )
    n = 0
    for i, t in enumerate(a_lire, 1):
        if hooks.should_stop():
            logger.info(
                f"⏹️ Arrêt demandé — {len(a_lire) - i + 1} détail(s) non lu(s), "
                "les fiches lues sont écrites"
            )
            break
        if runtime.genius_api.apply_song_metadata(t):
            n += 1
        au_fil.ajouter(t)
        hooks.progress(i, len(a_lire), t.title, "Détail Genius")
        time.sleep(DELAY_BETWEEN_REQUESTS)
    logger.info(f"🎫 Genius API : {n}/{len(a_lire)} morceau(x) enrichi(s)")


def _traiter_lot(runtime: Runtime, artist: Artist, lot: list[Track], options, hooks, bilan) -> None:
    """Un lot de fiches lues : filtres, éditions, fusion avec la base, certifs,
    images, puis écriture. La base relue à chaque lot sert de référence : un lot
    se fusionne aussi avec les fiches que les précédents viennent d'écrire."""
    if not lot:
        return
    bilan.lots += 1
    dm = runtime.data_manager
    existants = dm.get_artist_tracks(artist.id) if bilan.traitees else list(artist.tracks or [])
    lot, non_musique = _filtrer_non_musique(lot, pistes_du_catalogue(existants))
    bilan.non_musique += non_musique
    for titre in non_musique:
        logger.info(f"⏭️ Page non musicale écartée (album) : {titre}")
    lot, editions = _rattacher_editions(dm, lot, existants)
    bilan.editions += editions
    # Une page RECRÉÉE par Genius (nouvel ID, même morceau) reprend la fiche
    # dont la page est supprimée, au lieu d'en créer une seconde
    # (`pages_supprimees`) ; la fiche porte alors le nouvel ID.
    from src.services.pages_supprimees import rattacher_pages_recreees

    recreees = rattacher_pages_recreees(runtime, artist, lot, existants)
    if recreees:
        bilan.pages_recreees += recreees
        existants = dm.get_artist_tracks(artist.id)
    bilan.recuperes += len(lot)
    # En mémoire et SANS arrêt : une fusion coupée laissait des fiches sans
    # leur `id`, que l'écriture aurait créées en double.
    fusion = fusionner(lot, existants)
    bilan.nouveaux += fusion.nouveaux
    bilan.mis_a_jour += fusion.mis_a_jour
    bilan.doublons_evites += fusion.doublons_evites
    _poser_les_certifs(runtime, artist, lot, bilan)
    # Media 6 : images AVANT l'écriture (apply_images MUTE les tracks et
    # l'artiste, que l'écriture persiste ensuite). Idempotent, should_stop respecté.
    if options.download_images:
        try:
            from src.api.deezer_api import DeezerAPI
            from src.utils.media_enricher import apply_images

            rapport = apply_images(
                artist,
                lot,
                deezer=DeezerAPI(),
                genius=runtime.genius_api,
                should_stop=hooks.should_stop,
                deezer_ids_connus=dm.deezer_ids_des_artistes(),
                # Une fiche refaite par Genius n'a pas d'ID Deezer : `fusionner`
                # lui a repris son `id`, qui désigne sa piste en base.
                pistes_des_fiches={t.id: t.deezer_id for t in existants if t.deezer_id},
            )
            if artist.image_path:
                dm.set_artist_image_path(artist.id, artist.image_path)
            bilan.images += rapport.total_downloaded()
            logger.info(f"🖼️ Images: {rapport.total_downloaded()} téléchargée(s)")
        except Exception:
            logger.exception("Téléchargement des images échoué")
            bilan.erreurs.append("images")
    # Le lot entier, arrêt demandé ou non : ses fiches sont lues, les jeter
    # perdrait le travail réseau (le lot est borné, l'arrêt attend peu).
    ecrites = 0
    for i, track in enumerate(lot, 1):
        try:
            dm.save_track(track)
            # APRÈS le save : c'est lui qui attribue l'id d'un morceau neuf.
            # Écrit les certifs/relations, que save_track ne touche plus.
            dm.record_pending(track)
            ecrites += 1
        except Exception:
            logger.exception(f"Erreur sauvegarde {track.title}")
            bilan.erreurs.append(f"save {track.title}")
        hooks.progress(i, len(lot), track.title, "Sauvegarde")
    bilan.sauves += ecrites
    bilan.traitees.extend(lot)
    logger.info(f"💾 Discographie au fil de l'eau : {ecrites}/{len(lot)} fiche(s) écrite(s)")


def _poser_les_certifs(runtime: Runtime, artist: Artist, tracks: list[Track], bilan) -> None:
    """E7h : rematch des certifications depuis les CSV clean AVANT l'écriture.
    Autorité = les CSV clean ; écrase la préservation de la fusion (certifs =
    données dérivées, pas saisies). Défensif : n'interrompt pas la récupération.

    Les certifs d'ALBUM ne se posent pas ici : elles vivent sur les projets, que
    `regrouper_projets` refait puis recertifie en fin d'étape. Les recalculer pour
    tout l'artiste à chaque lot coûtait ~45 s × 21 lots à Kanye West (2026-12-22)."""
    try:
        from src.utils.cert_matcher import get_cert_matcher
        from src.utils.certification_enricher import apply_certifications

        dm = runtime.data_manager
        # Les GROUPES aussi, comme l'étape certifs : sans eux, la discographie
        # retirait les certifs d'album d'un groupe que l'étape certifs venait de
        # poser (Casseurs Flowters chez OrelSan, 2026-11-22).
        from src.services.certifs import options_de_pose

        options = options_de_pose(dm, artist.id, artist.name)
        apply_certifications(artist, tracks, get_cert_matcher(), **options)
    except Exception:
        logger.exception("Rematch certifications échoué")
        bilan.erreurs.append("rematch certifications")


def _reposer_les_certifs(runtime: Runtime, artist: Artist, bilan) -> None:
    """La pose des certifs compare les fiches entre elles (exclusivité d'un
    titre, homonymes) : chaque lot ne voyait que les siennes. Revue sur toutes
    les fiches du run, comme avant les lots ; seules celles qui changent sont
    réécrites. Inutile pour un run d'un seul lot."""
    if bilan.lots <= 1:
        return
    tous = [t for t in bilan.traitees if t.id is not None]

    def empreinte(t):
        return json.dumps([t.certs.entries, t.certs.album_entries], sort_keys=True, default=str)

    avant = {id(t): (empreinte(t), t.certs.needs_write) for t in tous}
    _poser_les_certifs(runtime, artist, tous, bilan)
    reecrites = 0
    for t in tous:
        valeur, a_ecrire = avant[id(t)]
        if empreinte(t) != valeur or a_ecrire:
            try:
                runtime.data_manager.record_pending(t)
                reecrites += 1
            except Exception:
                logger.exception(f"Erreur écriture des certifs {t.title}")
                bilan.erreurs.append(f"certifs {t.title}")
        else:
            t.certs.needs_write = False  # déjà en base telles quelles
    if reecrites:
        logger.info(f"🏆 Certifs revues sur tout le run : {reecrites} fiche(s) réécrite(s)")


def regrouper_projets(dm, artist: Artist) -> None:
    """Réunit les éditions de l'artiste en projets (e67) en fin d'étape. Un
    échec ne coûte pas l'étape : les projets seront refaits à la suivante.

    D'abord, deux parutions au même code-barres n'en font qu'une
    (`fusionner_parutions_meme_upc`) : un doublon né d'un run (Sadek « Nique le
    Casino 2 », 2026-10-22) attendait sinon le script de réparation."""
    try:
        for fusion in dm.fusionner_parutions_meme_upc(appliquer=True, artist_id=artist.id):
            logger.info(
                f"💿 Parutions au même code-barres réunies dans « {fusion['titre']} » "
                f"(#{fusion['garde']}) : "
                + ", ".join(f"« {t} » (#{i})" for i, t in fusion["absorbees"])
            )
        b = dm.regrouper_projets(artist.id)
        logger.info(
            f"💿 Projets : {b.projets} ({b.reunis} à plusieurs éditions, {b.crees} créé(s), "
            f"{b.retires} retiré(s), {b.deplacees} édition(s) déplacée(s), "
            f"{len(b.a_trancher)} à trancher)"
        )
    except Exception:
        logger.exception(f"Regroupement des projets de {artist.name} échoué")
        return
    # Les certifs d'album vivent sur les projets (e72) : refaits, ils se
    # recertifient, et les fiches dont l'héritage change sont réécrites.
    try:
        from src.services.certifs import options_de_pose
        from src.utils import certifs_projets
        from src.utils.cert_matcher import get_cert_matcher

        reecrites = certifs_projets.reposer_les_fiches(
            dm,
            artist,
            artist.tracks,
            get_cert_matcher(),
            **options_de_pose(dm, artist.id, artist.name),
        )
        if reecrites:
            logger.info(f"💿 Certifs d'album reprises des projets : {reecrites} fiche(s)")
    except Exception:
        logger.exception(f"Certifs des projets de {artist.name} échouées")
    from src.services import regles
    from src.utils.regles_a_rejouer import marquer_a_rejouer

    regles.marquer(dm, artist.name, "projets")
    # Les MEMBRES reprennent le regroupement de l'artiste (`reunies_par_l_hote`) :
    # refaits tout de suite, hors ligne, sans attendre leur prochain run ; leurs
    # certifs d'album suivront en fin de leur prochain run (règle périmée).
    try:
        for membre_id, membre in dm.artistes_qui_apparaissent_chez(artist.id):
            b = dm.regrouper_projets(membre_id)
            if b.deplacees or b.retires or b.crees:
                logger.info(
                    f"💿 {membre} reprend le regroupement de {artist.name} : "
                    f"{b.deplacees} édition(s) déplacée(s)"
                )
                with dm.engine.begin() as conn:
                    marquer_a_rejouer(conn, membre, "certifs")
    except Exception:
        logger.exception(f"Regroupement des membres de {artist.name} échoué")


@etape_de_flux("Discographie")
def run(runtime: Runtime, artist: Artist, options: OptionsDisco, hooks: Hooks) -> BilanDisco:
    """Récupère, fusionne, rematch les certifs, télécharge les images, sauve —
    par lots écrits au fil de l'eau (`LotsAuFil`).

    À appeler sous `run_scope(Flow.DISCO, …)` et HORS de la boucle asyncio
    (`get_artist_songs` est sync, `apply_images` aussi). `artist.tracks` est
    RECHARGÉ en fin de run (morceaux propres, `get_artist_tracks`)."""
    from src.utils.database_backup import get_backup_manager

    bilan = BilanDisco()
    dm = runtime.data_manager

    # Lève `SauvegardeImpossible` : l'étape s'arrête avant d'avoir rien écrit.
    backup_path = get_backup_manager().create_backup("before_fetch_tracks")
    if backup_path:
        logger.info(f"💾 Backup créé: {backup_path.name}")
    logger.info(
        f"Début récupération: max_songs={options.max_songs}, "
        f"include_features={options.include_features}"
    )
    existants = list(artist.tracks or [])
    logger.info(f"📦 {len(existants)} morceaux déjà en base avant récupération")
    bilan.ids_avant = frozenset(t.id for t in existants if t.id is not None)

    if not artist.genius_id:
        # Aucune page Genius d'artiste (Redbong, 2026-11-08) : le catalogue
        # Deezer, tranché à l'ajout (`artiste.ajouter_sans_genius`), est la source.
        return _run_par_deezer(runtime, artist, options, hooks, bilan)

    known_genius_ids = None
    roles_connus = None
    if options.update_only and existants:
        roles_connus = roles_connus_pour_maj(existants)
        known_genius_ids = known_genius_ids_pour_maj(existants)
        n_retry = sum(1 for t in existants if t.genius_id) - len(known_genius_ids)
        logger.info(
            f"🔄 MàJ : {len(known_genius_ids)} titres complets exclus du prefill API, "
            f"{n_retry} connus mais incomplets (album/Spotify/YouTube)"
        )
        recents = details_lus_recemment(existants, _pages_vides_desactivees(runtime, artist))
        recents -= known_genius_ids
        logger.info(f"🔄 MàJ : {len(recents)} incomplets au détail Genius déjà lu dans le délai")
        known_genius_ids |= recents

    # La LISTE seule : le détail de chaque page (prefill) se lit ci-dessous, par
    # lots écrits au fil de l'eau — sinon tout le travail réseau précédait la
    # première écriture, et un run tué ne laissait rien (2026-12-06).
    from src.api.genius_api import ListeInterrompue

    try:
        liste = runtime.genius_api.get_artist_songs(
            artist,
            max_songs=options.max_songs,
            include_features=options.include_features,
            prefill=False,
            known_genius_ids=known_genius_ids,
            include_secondary=options.include_secondary,
            roles_connus=roles_connus,
            include_prods=options.include_prods,
            should_stop=hooks.should_stop,
            catalogue=pistes_du_catalogue(existants),
        )
    except ListeInterrompue as arret:
        bilan.interrompu("arrêt demandé pendant la liste Genius : rien d'écrit")
        logger.info(f"⏹️ Arrêt demandé pendant la liste Genius — {arret}, rien d'écrit")
        return bilan
    listees = {int(t.genius_id) for t in liste or () if t.genius_id}
    coupee = ""
    if isinstance(liste, MorceauxListes):
        coupee = liste.coupee
        listees |= {int(i) for i in liste.non_verifies if i}
        if coupee:
            bilan.signaler(f"liste Genius coupée ({coupee}, {len(liste)} morceau(x) lus)")
        if liste.non_verifies:
            bilan.signaler(
                f"{len(liste.non_verifies)} page(s) Genius au rôle non vérifié (sans réponse)"
            )
    if not liste:
        bilan.signaler("aucun morceau trouvé")
        logger.warning("Aucun morceau trouvé")
        return bilan

    liste, bilan.supprimes_ignores = _filtrer_supprimes(
        runtime, artist, liste, options.respect_deleted
    )
    if bilan.supprimes_ignores:
        logger.info(f"🗂️ {bilan.supprimes_ignores} morceau(x) supprimé(s) ignoré(s) (historique)")
    # Pages Genius FUSIONNÉES à la main dans une autre fiche : ne pas les recréer.
    from src.utils.corrections_fiches import genius_ids_absorbes

    absorbes = genius_ids_absorbes(artist.name) | editions_absorbees(dm, artist)
    if absorbes:
        liste = [t for t in liste if t.genius_id not in absorbes]

    # AVANT les lots : une page neuve reprend la fiche dont la page vient d'être
    # constatée morte (`rattacher_pages_recreees`) au lieu d'en créer une seconde.
    # Une liste partielle (plafond, sans featurings, coupée) ne prouve aucune absence.
    pages_mortes = []
    if options.max_songs is None and options.include_features and not coupee:
        pages_mortes = _constater_les_pages_mortes(runtime, artist, existants, listees, hooks)

    au_fil = LotsAuFil(lambda lot: _traiter_lot(runtime, artist, lot, options, hooks, bilan))
    connus = known_genius_ids or set()
    a_lire = [
        t
        for t in liste
        if options.prefill and t.detail_genius_a_lire() and t.genius_id not in connus
    ]
    if options.prefill and not a_lire and connus:
        logger.info("🎫 Genius API : aucun nouveau morceau à enrichir (MàJ)")
    # Les fiches sans détail à lire sont prêtes : écrites d'abord, par paquets.
    lues = {id(t) for t in a_lire}
    for t in liste:
        if id(t) not in lues:
            au_fil.ajouter(t)
    au_fil.vider()
    _lire_les_details(runtime, a_lire, au_fil, hooks)
    au_fil.vider()

    if options.tracklists and not hooks.should_stop():
        exclus = (
            genius_ids_absorbes(artist.name)
            | editions_absorbees(dm, artist)
            | (runtime.deleted.load_deleted_ids(artist.name) if options.respect_deleted else set())
        )
        connues = list(artist.tracks or []) + bilan.traitees  # comme avant les lots
        _traiter_lot(
            runtime,
            artist,
            _completer_par_tracklists(runtime, artist, connues, exclus, options, hooks, bilan),
            options,
            hooks,
            bilan,
        )
    if hooks.should_stop():
        bilan.interrompu(f"arrêt demandé : {bilan.sauves} sauvé(s)")

    # Les certifs se posent en comparant les fiches ENTRE ELLES (exclusivité d'un
    # titre, homonymes) : chaque lot les a posées sur les siennes, la pose finale
    # les revoit toutes, comme avant les lots, et n'écrit que ce qui change.
    _reposer_les_certifs(runtime, artist, bilan)

    bilan.oublies = dm.certifications_non_enregistrees(bilan.traitees)
    if bilan.oublies:
        logger.error(
            f"Certifs/relations recalculées mais NON enregistrées "
            f"({len(bilan.oublies)}): {', '.join(bilan.oublies[:8])}"
        )

    _apres_les_ecritures(runtime, artist, hooks, bilan, pages_mortes)
    bilan.albums_api = sum(1 for t in bilan.traitees if t.album)
    bilan.dates_api = sum(1 for t in bilan.traitees if t.release_date)
    logger.info(
        f"✅ Merge terminé : {bilan.nouveaux} nouveaux, {bilan.mis_a_jour} mis à jour, "
        f"{bilan.sauves} sauvegardés, {bilan.doublons_evites} doublons évités"
    )
    return bilan


def _apres_les_ecritures(
    runtime: Runtime, artist: Artist, hooks: Hooks, bilan: BilanDisco, pages_mortes=()
) -> None:
    """L'aval commun aux deux sources de la discographie (Genius, Deezer) :
    doublons inédits, éditions, versions, medleys, lignes des tiers, pages
    vides remplies, remplaçantes des `pages_mortes`. `artist.tracks` en sort rechargé."""
    dm = runtime.data_manager
    # Le badge « nouveautés » listait des titres que ce run vient peut-être de
    # récupérer : son cache du jour ne vaut plus rien.
    from src.utils import nouveautes_cache

    nouveautes_cache.oublier(artist.id)
    artist.tracks = dm.get_artist_tracks(artist.id)
    bilan.fusions_inedits = fusionner_doublons_inedits(dm, artist, artist.tracks)
    if bilan.fusions_inedits:
        artist.tracks = dm.get_artist_tracks(artist.id)
    # Les pages d'ÉDITION de diffusion (radio edit, clean, single version)
    # rejoignent leur original AVANT l'identité, qui leur poserait les ID de
    # l'original (Eminem, 2026-11-02).
    from src.utils.editions import absorber_les_editions

    absorbees, _ = absorber_les_editions(dm, artist.tracks)
    bilan.fusions_editions = [f"{f.title} → {s.title}" for f, s in absorbees]
    if absorbees:
        artist.tracks = dm.get_artist_tracks(artist.id)
    from src.services.versions import (
        constater_instrumentaux,
        crediter_remixeurs,
        heriter_versions,
    )

    bilan.heritages = heriter_versions(dm, artist.tracks)
    if bilan.heritages:
        artist.tracks = dm.get_artist_tracks(artist.id)
    constater_instrumentaux(dm, artist.tracks)
    crediter_remixeurs(dm, artist.tracks)
    # Medleys « A + B » / « A/B » : la relation `contient` vers chaque fiche
    # jointe (`liens_contenus`, règle des titres joints).
    from src.services.liens_contenus import lier_par_la_regle

    bilan.medleys = lier_par_la_regle(dm, artist.name, artist.tracks)
    # Fiches sans page Genius où chante un autre artiste de la base : sa ligne
    # (CORRECTIFS 1.17) — rattrape aussi celles créées avant la règle.
    from src.services.lignes_tiers import rattraper

    rattraper(dm, artist, artist.tracks)
    # L'ID Genius des formations de l'artiste, prouvé par ses morceaux, et la
    # liste de celles dont la nature reste à décider (`formations_genius`).
    from src.services.formations_genius import poser_ids_genius

    formations = poser_ids_genius(dm, artist, runtime.genius_api)
    bilan.formations_ids = formations.poses
    bilan.formations_signalees = formations.signales
    # Une page désactivée car VIDE que Genius a remplie revient (`pages_vides`).
    from src.services.pages_vides import reactiver_pages_remplies

    if runtime.disabled is not None:
        bilan.pages_reactivees = reactiver_pages_remplies(runtime.disabled, artist, artist.tracks)
        # Une page SUPPRIMÉE dont le détail Genius répond de nouveau revient.
        from src.services.pages_supprimees import reactiver_pages_revenues

        bilan.pages_reactivees += reactiver_pages_revenues(runtime, artist, artist.tracks)
    if pages_mortes:
        _remplacer_les_pages_mortes(runtime, artist, pages_mortes, hooks, bilan)
    # Les éditions vues par ce run rejoignent leur projet (e67).
    regrouper_projets(dm, artist)
    bilan.total_en_base = len(artist.tracks)
    bilan.featurings_total = sum(1 for t in artist.tracks if t.is_featuring)


#: Ordre de création des écarts Deezer : une piste parue en single PUIS sur
#: l'album devient la fiche de l'ALBUM (le single la rejoint par son ISRC).
_RANG_DU_DISQUE = {"album": 0, "ep": 1, "compile": 2, "single": 3}


def ordre_de_creation(ecarts: list) -> list:
    """PUR. Les écarts triés album → EP → compilation → single, puis par date de
    sortie ; l'ordre de Deezer (le plus récent d'abord) donnait sinon à une
    fiche le titre du single sorti avant l'album."""
    return sorted(
        ecarts,
        key=lambda e: (
            _RANG_DU_DISQUE.get((e.album.record_type or "").lower(), 4),
            e.album.release_date or "9999",
        ),
    )


def a_creer_d_office(ecarts: list) -> list:
    """PUR. Ce que l'artiste sans page Genius reçoit sans regard humain : les
    écarts COCHÉS d'office (ce qu'un `deezer --creer` créerait), jamais un
    disque étranger ; le reste (versions, candidats, apparitions) passe au
    panneau par l'étape identité."""
    return ordre_de_creation([e for e in ecarts if e.coche and not e.disque_etranger])


def _run_par_deezer(
    runtime: Runtime, artist: Artist, options: OptionsDisco, hooks: Hooks, bilan: BilanDisco
) -> BilanDisco:
    """La discographie d'un artiste SANS page Genius : son catalogue Deezer
    (`ecarts_deezer`), l'ID Deezer DONNÉ à l'ajout — jamais une recherche par
    nom. Idempotent : une piste déjà en base (ID Deezer, ISRC) n'est que liée."""
    from src.concurrency import async_loop
    from src.services import ecarts_deezer

    dm = runtime.data_manager
    if not artist.deezer_id:
        bilan.interrompu(
            "ni page Genius ni ID Deezer : `artiste add <nom> --sans-genius --deezer-id <ID>`"
        )
        logger.warning(f"{artist.name} : {bilan.motif}")
        return bilan
    logger.info(f"🎧 {artist.name} sans page Genius : discographie Deezer ({artist.deezer_id})")
    lecture = ecarts_deezer.detecter(
        runtime,
        artist,
        deezer_id=int(artist.deezer_id),
        should_stop=hooks.should_stop,
        genius_api=runtime.genius_api,
        preuves=preuves_du_premier_passage(runtime, artist),
    )
    if not lecture.complete:
        bilan.interrompu(f"catalogue Deezer : {lecture.motif}")
    choisis = a_creer_d_office(lecture.ecarts)
    if options.respect_deleted:
        # Une fiche supprimée à la main ne revient pas (sa piste Deezer est notée).
        supprimes = runtime.deleted.load_deleted_deezer_ids(artist.name)
        gardes = [e for e in choisis if e.piste.id not in supprimes]
        bilan.supprimes_ignores = len(choisis) - len(gardes)
        choisis = gardes
    bilan.recuperes = len(choisis)
    avant = {t.id for t in dm.get_artist_tracks(artist.id)}
    client, http = runtime.data_enricher.deezer_client, runtime.data_enricher.http
    comptes = ecarts_deezer.creer_lignes(
        dm,
        artist,
        choisis,
        lire_piste=lambda tid: async_loop.run_sync(client.get_track_async(http, tid)),
        should_stop=hooks.should_stop,
    )
    for ligne in comptes:
        logger.info(f"   {ligne}")
    if not hooks.should_stop():
        _hors_plateformes(runtime, artist, options, hooks, bilan)
    if hooks.should_stop() and bilan.complete:
        bilan.interrompu("arrêt demandé pendant la création")
    crees = [t for t in dm.get_artist_tracks(artist.id) if t.id not in avant]
    bilan.nouveaux = bilan.sauves = len(crees)
    bilan.mis_a_jour = sum(1 for e in choisis if e.existing_track is not None)
    bilan.albums_api = sum(1 for t in crees if t.album)
    bilan.dates_api = sum(1 for t in crees if t.release_date)
    if options.download_images and crees and not hooks.should_stop():
        _images_des_fiches_creees(runtime, artist, crees, hooks, bilan)
    _apres_les_ecritures(runtime, artist, hooks, bilan)
    logger.info(
        f"✅ Discographie Deezer : {bilan.nouveaux} fiche(s) créée(s), "
        f"{bilan.mis_a_jour} liée(s), {len(lecture.ecarts) - len(choisis)} écart(s) laissé(s) "
        "au panneau"
    )
    return bilan


def _constater_les_pages_mortes(runtime, artist, tracks, listees, hooks) -> list[int]:
    """Les fiches dont la page a disparu de Genius. Une panne ne coûte pas l'étape."""
    from src.services.pages_supprimees import constater_les_absentes

    try:
        return constater_les_absentes(runtime, artist, tracks, listees, hooks.should_stop)
    except Exception:
        logger.exception("Constat des pages Genius disparues échoué")
        return []


def _remplacer_les_pages_mortes(runtime, artist, mortes, hooks, bilan) -> None:
    """La remplaçante des pages mortes que la liste de l'artiste n'a pas rendue
    (`pages_supprimees.chercher_remplacantes`). Une panne ne coûte pas l'étape."""
    from src.services.pages_supprimees import chercher_remplacantes, pages_constatees

    try:
        restantes = pages_constatees(runtime) & set(mortes)  # rattachée : constat levé
        faits = chercher_remplacantes(runtime, artist, restantes, hooks.should_stop).rattachees
    except Exception:
        logger.exception("Recherche des pages Genius remplaçantes échouée")
        bilan.erreurs.append("pages remplaçantes")
        return
    if faits:
        bilan.pages_recreees += faits
        artist.tracks = runtime.data_manager.get_artist_tracks(artist.id)


def clients_hors_plateformes(artist: Artist) -> tuple:
    """(MusicBrainz, Discogs) pour les parutions hors plateformes : MusicBrainz
    s'il y a un profil Discogs ou Spotify à lui faire relier, Discogs s'il y a
    son ID. Remplaçable dans les tests (aucun réseau)."""
    musicbrainz = discogs = None
    if artist.discogs_id or artist.spotify_id:
        from src.api.musicbrainz_api import MusicBrainzAPI

        musicbrainz = MusicBrainzAPI()
    if artist.discogs_id:
        from src.api.discogs_api import DiscogsClient, token_discogs

        discogs = DiscogsClient(token_discogs())
    return musicbrainz, discogs


def lecteur_de_chaines():
    """`channel_id -> vidéos | None` des chaînes déclarées (YouTube Data API).
    Remplaçable dans les tests (aucun réseau)."""
    from src.api.ytmusic_api import YTMusicAPI

    return YTMusicAPI().videos_de_la_chaine


def _hors_plateformes(
    runtime: Runtime, artist: Artist, options: OptionsDisco, hooks: Hooks, bilan: BilanDisco
) -> None:
    """Ce que les plateformes n'ont pas, après la voie Deezer : les parutions
    MusicBrainz et Discogs (`parutions_hors_plateformes`), puis les morceaux
    que seule une chaîne YouTube déclarée porte (`chaines_hors_plateformes`)."""
    from src.services import chaines_hors_plateformes

    supprimes = (
        runtime.deleted.load_deleted_titres(artist.name) if options.respect_deleted else set()
    )
    musicbrainz, discogs = clients_hors_plateformes(artist)
    if musicbrainz is not None or discogs is not None:
        _parutions_hors_plateformes(runtime, artist, musicbrainz, discogs, supprimes, hooks, bilan)
    if hooks.should_stop() or not chaines_hors_plateformes.chaines_de(artist.name):
        return
    chaines = chaines_hors_plateformes.completer(
        runtime.data_manager,
        artist,
        lire_videos=lecteur_de_chaines(),
        titres_supprimes=supprimes,
        should_stop=hooks.should_stop,
    )
    bilan.recuperes += len(chaines.crees)
    bilan.erreurs.extend(chaines.erreurs)


def _parutions_hors_plateformes(
    runtime, artist, musicbrainz, discogs, supprimes, hooks, bilan
) -> None:
    from src.services import parutions_hors_plateformes

    hors = parutions_hors_plateformes.completer(
        runtime.data_manager,
        artist,
        musicbrainz=musicbrainz,
        discogs=discogs,
        titres_supprimes=supprimes,
        should_stop=hooks.should_stop,
    )
    bilan.recuperes += len(hors.crees)
    bilan.supprimes_ignores += hors.supprimees
    bilan.erreurs.extend(hors.erreurs)


def preuves_du_premier_passage(runtime: Runtime, artist: Artist):
    """Au PREMIER passage (aucune fiche en base), les preuves qui jugent les
    disques du profil Deezer donné (`ecarts_deezer.PreuvesProfil`) : titres des
    disques du profil Spotify et des parutions Discogs donnés à l'ajout. Ensuite
    None : la règle des genres connus reprend. Une source muette donne None,
    jamais une liste vide (qui voudrait dire « aucun disque »)."""
    from src.services.ecarts_deezer import PreuvesProfil

    if runtime.data_manager.get_artist_tracks(artist.id):
        return None
    spotify = discogs = None
    if artist.spotify_id:
        from src.api.spotify_pathfinder import SpotifyPathfinder
        from src.concurrency import async_loop
        from src.observability.issues import SansReponse

        async def _lire():
            async with SpotifyPathfinder() as sp:
                return await sp.disques_de_l_artiste(artist.spotify_id)

        try:
            lus = async_loop.run_sync(_lire())
            spotify = tuple(t for _, t in lus) if lus is not None else None
        except SansReponse as e:
            logger.warning(f"Discographie Spotify de {artist.name} illisible : {e}")
    if artist.discogs_id:
        from src.api.discogs_api import DiscogsClient, token_discogs

        lus = DiscogsClient(token_discogs()).titres_des_parutions(int(artist.discogs_id))
        discogs = tuple(lus) if lus is not None else None
    logger.info(
        f"🔎 Premier passage de {artist.name} : "
        f"{'—' if spotify is None else len(spotify)} disque(s) Spotify, "
        f"{'—' if discogs is None else len(discogs)} parution(s) Discogs"
    )
    return PreuvesProfil(int(artist.deezer_id), spotify, discogs)


def _images_des_fiches_creees(runtime, artist, crees, hooks, bilan) -> None:
    """Photo de l'artiste et pochettes des fiches créées par Deezer : `apply_images`
    MUTE les objets, on sauve ensuite ceux dont une image a changé."""
    from src.api.deezer_api import DeezerAPI
    from src.utils.media_enricher import apply_images

    dm = runtime.data_manager
    avant = {t.id: (t.media.cover_path, t.media.yt_thumbnail_path) for t in crees}
    try:
        rapport = apply_images(
            artist,
            crees,
            deezer=DeezerAPI(),
            genius=runtime.genius_api,
            should_stop=hooks.should_stop,
            deezer_ids_connus=dm.deezer_ids_des_artistes(),
            pistes_des_fiches={t.id: t.deezer_id for t in crees if t.deezer_id},
        )
    except Exception:  # dernier ressort, comme la voie Genius : une image ne fait pas tomber
        logger.exception("Téléchargement des images échoué")
        bilan.erreurs.append("images")
        return
    if artist.image_path:
        dm.set_artist_image_path(artist.id, artist.image_path)
    for t in crees:
        if (t.media.cover_path, t.media.yt_thumbnail_path) != avant[t.id]:
            dm.save_track(t)
    bilan.images = rapport.total_downloaded()
    logger.info(f"🖼️ Images: {bilan.images} téléchargée(s)")


def fusionner_doublons_inedits(dm, artist, tracks) -> list[str]:
    """Fusionne les doublons « X (Unreleased) » / « X » (`inedits.doublons_inedits`)
    et consigne chaque fusion dans `data/corrections/fiches.json` — sans quoi
    l'import suivant recréerait la page absorbée. La fiche SANS mention est gardée
    (le titre Genius canonique). Le backup est celui du run.
    """
    from src.utils.corrections_fiches import designation_de, memoriser_fusion
    from src.utils.inedits import doublons_inedits

    faites = []
    for absorbee, gardee in doublons_inedits(tracks):
        if not dm.merge_tracks(gardee.id, absorbee.id):
            continue
        memoriser_fusion(artist.name, designation_de(absorbee), designation_de(gardee))
        if gardee.unreleased is None and "unreleased" in absorbee.title.lower():
            dm.record_unreleased(gardee.id, True)
        faites.append(f"{absorbee.title} → {gardee.title}")
        logger.info(f"🔁 Doublon inédit fusionné : « {absorbee.title} » → « {gardee.title} »")
    return faites


def _completer_par_tracklists(runtime, artist, tracks, exclus, options, hooks, bilan) -> list:
    """Les titres des albums de l'artiste absents de la liste Genius. Source
    secondaire du run : une panne est DITE (bilan.erreurs), jamais bloquante.
    """
    import time

    from src.config import DELAY_BETWEEN_REQUESTS
    from src.services import tracklists_genius

    try:
        completion = tracklists_genius.completer(
            runtime.genius_api, artist, tracks, exclus=exclus, should_stop=hooks.should_stop
        )
    except Exception:
        logger.exception("Complétion par les tracklists Genius échouée")
        bilan.erreurs.append("tracklists Genius")
        return []
    if completion.quota:
        bilan.erreurs.append(
            "tracklists Genius : quota journalier atteint, reprise au prochain run"
        )
    if completion.echecs:
        bilan.erreurs.append(f"tracklists Genius : {completion.echecs} album(s) illisible(s)")
    logger.info(
        f"🎼 Tracklists Genius : {completion.albums_lus} album(s) lu(s), "
        f"{completion.albums_etrangers} d'un autre artiste écarté(s), "
        f"{len(completion.pistes)} titre(s) ajouté(s)"
    )
    # Leur album, leur media (Spotify, YouTube) et leurs relations : le même
    # appel détail que le prefill des morceaux de la liste.
    if options.prefill:
        for t in completion.pistes:
            runtime.genius_api.apply_song_metadata(t)
            time.sleep(DELAY_BETWEEN_REQUESTS)
    bilan.titres_album = len(completion.pistes)
    return completion.pistes


def resume(bilan: BilanDisco, artist: Artist) -> str:
    """Le compte rendu de fin — texte unique pour la fenêtre GUI et la CLI."""
    if bilan.recuperes == 0 and bilan.motif:
        return (
            "Aucun morceau trouvé.\n\n"
            "Vérifiez le nom de l'artiste ou essayez avec les features activées."
        )
    msg = f"✅ {bilan.recuperes} morceaux récupérés pour {artist.name}"
    msg += f"\n🆕 {bilan.nouveaux} nouveaux morceaux"
    msg += f"\n🔄 {bilan.mis_a_jour} morceaux mis à jour"
    if bilan.fusions_inedits:
        msg += f"\n🔁 {len(bilan.fusions_inedits)} doublon(s) inédit(s) fusionné(s) : "
        msg += ", ".join(bilan.fusions_inedits[:5])
    if bilan.fusions_editions:
        msg += f"\n🎚️ {len(bilan.fusions_editions)} page(s) d'édition absorbée(s) : "
        msg += ", ".join(bilan.fusions_editions[:5])
    if bilan.medleys:
        msg += f"\n🧩 {len(bilan.medleys)} medley(s) lié(s) à leurs fiches : "
        msg += ", ".join(bilan.medleys[:5])
    if bilan.formations_ids:
        msg += f"\n🎤 ID Genius de formation(s) : {', '.join(bilan.formations_ids[:5])}"
    if bilan.formations_signalees:
        msg += f"\n⚠️ Formation(s) sans ID Genius : {', '.join(bilan.formations_signalees[:5])}"
    if bilan.titres_album:
        msg += f"\n🎼 {bilan.titres_album} titre(s) d'album ajouté(s) par la tracklist Genius"
    if bilan.doublons_evites:
        msg += f"\n🚫 {bilan.doublons_evites} doublons évités"
    if bilan.supprimes_ignores:
        msg += f"\n🗂️ {bilan.supprimes_ignores} morceaux supprimés ignorés (historique)"
    if bilan.non_musique:
        msg += f"\n⏭️ {len(bilan.non_musique)} page(s) non musicale(s) écartée(s)"
    if bilan.heritages:
        msg += f"\n↩ {bilan.heritages} version(s) ont hérité de leur original"
    if bilan.featurings_total:
        msg += f"\n🎤 {bilan.featurings_total} morceaux en featuring (total)"
    msg += f"\n💿 {bilan.albums_api} albums récupérés via l'API"
    msg += f"\n📅 {bilan.dates_api} dates de sortie récupérées via l'API"
    msg += f"\n💾 {bilan.sauves} morceaux sauvegardés en base"
    msg += f"\n📊 Total en base : {bilan.total_en_base} morceaux"
    if not bilan.complete:
        msg += f"\n\n⚠️ Run INCOMPLET : {bilan.motif}"
    if bilan.erreurs:
        msg += f"\n⚠️ Erreurs : {', '.join(bilan.erreurs[:8])}"
    return msg
