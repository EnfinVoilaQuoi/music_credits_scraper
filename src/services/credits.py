"""Crédits (Genius v3 / Discogs / YouTube Topic+clip), paroles (texte) et
timestamps (LRCLIB / YTM / Musixmatch) — sans widget.

Extrait du worker `src/gui/workers/scraping.py` (2026-09-14). Quatre phases dans
l'ordre historique, `should_stop` testé ENTRE deux morceaux, save en fin de run.
Les fabriques de clients sont injectables (`Clients`) pour tester sans réseau.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from src.models import Artist, Track
from src.models.track import _PRODUCER_ROLES, _WRITER_ROLES
from src.observability import source_usage
from src.services.detail_genius_garde import rafraichir
from src.services.runtime import (
    ABSENCE_CREDITS_DISCOGS,
    ABSENCE_CREDITS_GENIUS,
    ABSENCE_SAMPLES_WHOSAMPLED,
    Bilan,
    Hooks,
    Manque,
    Runtime,
    conclure_sans_morceau,
    est_manquant,
    morceaux_a_traiter,
)
from src.utils.credits_genius_api import SOURCE_API
from src.utils.logger import etape_de_flux, get_logger
from src.utils.lrc_garde import (
    CHAMP_DUREE_AUDIO,
    CHAMPS_DU_LRC,
    GardeLrc,
    sans_lrc,
    sans_timestamps,
)

logger = get_logger(__name__)


@dataclass(frozen=True)
class OptionsCredits:
    """Les cases du menu « Crédits & Paroles » (`scraping_menu.py`)."""

    genius: bool = True
    discogs: bool = True
    youtube: bool = True
    force_credits: bool = False
    paroles_genius: bool = True
    paroles_ytm: bool = True
    force_paroles: bool = False
    sync_lrclib: bool = True
    sync_ytm: bool = True
    #: Paroles synchronisées de Deezer, par l'ID de la fiche (2026-12-24) :
    #: demandées seulement quand LRCLIB et YTM n'ont rien. `None` : suit ces deux
    #: sources, si bien que les couper toutes deux coupe encore la synchro.
    sync_deezer: bool | None = None
    sync_musixmatch: bool = False
    force_sync: bool = False
    tout_youtube: bool = False
    #: Ne traiter que les fiches dont le LRC LRCLIB n'a pas la durée de SON audio
    #: (lus avant le 2026-10-27) : avec `force_sync`, la relecture qui la pose
    #: sans refaire toute la discographie (Kanye : 2 h ne suffisaient pas).
    lrc_sans_duree_audio: bool = False
    #: Seulement les crédits d'ALBUM Genius, aucune fiche relue (`credits
    #: --albums-seuls`) : le rattrapage des albums jamais lus, une requête chacun
    #: (2026-11-20 : 1 720 albums, 105 artistes).
    albums_seuls: bool = False
    #: Ne traiter que ces fiches (ID de base, `credits --fiches`) : relire trois
    #: pages sans relancer toute la discographie (2026-10-31, crédits Genius de
    #: versions lues avant le correctif de l'héritage).
    track_ids: frozenset[int] | None = None
    #: Une absence constatée récemment (page lue sans crédit, Discogs « rien »)
    #: ne fait plus taire la donnée (option de run « ignorer les délais »,
    #: `--sans-delais`, 2026-11-22) ; ce qui est là n'est pas relu.
    sans_delais: bool = False
    #: Rejeu HORS LIGNE des pages Genius : seules les pages gardées dans le brut
    #: depuis cette date (hors page de défi) sont relues, sans navigateur ; les
    #: autres attendent le prochain passage (`--rejeu-genius`, 2026-12-06 : 6 h
    #: de lectures de Future perdues par un délai, les pages restées au brut).
    rejeu_genius_depuis: datetime | None = None
    #: Samples/interpolations depuis WhoSampled (PAIR de Genius, e79), après la
    #: phase Genius. OPT-IN : la route CDP (Turnstile interactif) est obligatoire,
    #: donc coupée par défaut — jamais dans un lot ordinaire (`--whosampled`).
    whosampled: bool = False

    @property
    def paroles(self) -> bool:
        return self.paroles_genius or self.paroles_ytm

    @property
    def deezer_demande(self) -> bool:
        if self.sync_deezer is None:
            return self.sync_lrclib or self.sync_ytm
        return self.sync_deezer

    @property
    def sync(self) -> bool:
        return self.sync_lrclib or self.sync_ytm or self.deezer_demande or self.sync_musixmatch

    def taches(self) -> list[str]:
        """Libellés des phases actives (confirmation GUI, en-tête CLI)."""
        if self.albums_seuls:
            return ["Crédits d'album Genius"]
        out = []
        if self.genius or self.discogs:
            srcs = [n for n, on in (("Genius", self.genius), ("Discogs", self.discogs)) if on]
            out.append(f"Crédits {'/'.join(srcs)}{'(forcé)' if self.force_credits else ''}")
        if self.youtube:
            out.append(f"Crédits YouTube (Topic/clip){'(tout)' if self.tout_youtube else ''}")
        if self.paroles:
            out.append(f"Paroles{'(forcé)' if self.force_paroles else ''}")
        if self.sync:
            srcs = [
                n
                for n, on in (
                    ("LRCLIB", self.sync_lrclib),
                    ("YTM", self.sync_ytm),
                    ("Deezer", self.deezer_demande),
                    ("Musixmatch", self.sync_musixmatch),
                )
                if on
            ]
            out.append(f"Timestamps {'/'.join(srcs)}{'(forcé)' if self.force_sync else ''}")
        if self.whosampled:
            out.append("Samples WhoSampled")
        return out

    def force(self) -> bool:
        """Une des phases est forcée : le run traite alors TOUS les morceaux."""
        return self.force_credits or self.force_paroles or self.force_sync

    def sources_suivies(self) -> tuple[str, ...]:
        """Les clés de source (observabilité) interrogées MORCEAU PAR MORCEAU
        par ce run — celles dont les échecs en attente sélectionnent les
        morceaux de `--echecs`. La phase YouTube lit les descriptions par LOT :
        elle n'a pas d'échec par morceau."""
        cles = []
        if self.genius or self.paroles_genius:
            cles += ["genius_scrape", "genius_api"]
        if self.discogs:
            cles.append("discogs")
        if self.sync_lrclib:
            cles.append("lrclib")
        if self.sync_ytm or self.paroles_ytm:
            cles.append("ytmusic")
        if self.deezer_demande:
            cles.append("deezer_paroles")
        if self.sync_musixmatch:
            cles.append("musixmatch")
        if self.whosampled:
            cles.append("whosampled")
        return tuple(cles)

    def secondes_par_morceau(self) -> int:
        return (
            (3 if self.genius else 0)
            + (2 if self.discogs else 0)
            + (1 if self.youtube else 0)
            + (2 if self.paroles else 0)
            + (2 if self.sync else 0)
            + (3 if self.whosampled else 0)
        )


@dataclass
class BilanCredits(Bilan):
    morceaux: int = 0
    genius: dict | None = None
    discogs: dict | None = None
    youtube: dict | None = None
    paroles: dict | None = None
    sync: dict | None = None
    sauves: int = 0
    #: Pages Genius lues il y a moins de `RELECTURE_GENIUS`, non relues.
    genius_recents: int = 0
    #: Pages Genius non relues : la fiche a ses crédits Genius (hors forcé).
    genius_complets: int = 0
    #: Pages Genius lues (ce run ou récemment) sans aucun crédit : constat posé.
    genius_sans_credit: int = 0
    #: Pages Genius servies « Page not found » par ce run : constat posé.
    genius_introuvables: int = 0
    #: Morceaux non redemandés à Discogs : crédits déjà là, ou « rien » récent.
    discogs_ignores: int = 0
    #: Phase des crédits d'ALBUM Genius (`credits_album.BilanAlbums`).
    albums: object | None = None
    #: Phase WhoSampled (samples) : {pages, confirmes_youtube, confirmes_titre,
    #: samples_poses, sans_page, non_confirmes, echecs}.
    whosampled: dict | None = None


#: Une page Genius lue depuis moins longtemps n'est pas relue, sauf crédits
#: forcés (décision utilisateur 2026-10-10 : « je pensais même que c'était déjà
#: le cas ») — un run sans `--manquants` relisait TOUTES les pages, plusieurs
#: heures de navigateur chez Kanye (~3 700 fiches) pour des pages vues la veille.
RELECTURE_GENIUS = timedelta(days=30)


def avec_page_genius(tracks, phase: str) -> list:
    """Les morceaux qui ont une page Genius à lire. Sans adresse Genius (fiche
    venue de Deezer, medley), le crawl ne lirait rien et compterait un échec à
    chaque run (2026-10-29 : 5 fiches Deezer et 8 medleys de *Rétrographie*) ;
    une fiche qui gagne plus tard sa page y revient d'elle-même."""
    avec = [t for t in tracks if t.genius_url]
    if len(avec) < len(tracks):
        logger.info(f"{phase} : {len(tracks) - len(avec)} morceau(x) sans page Genius, non lu(s)")
    return avec


#: Clé d'observabilité des lectures de page Genius (`GeniusScraper.HEALTH_KEY`).
LECTURE_GENIUS = "genius_scrape"


def pages_genius_utiles(
    runtime: Runtime, tracks, *, force: bool, sans_delais: bool = False
) -> list:
    """Les morceaux dont la page Genius a quelque chose à apporter à la phase
    crédits : crédits Genius manquants (constat d'absence récent compris, comme
    partout), ou dernière lecture en échec. Forcé : tous.

    2026-11-14 : la phase relisait TOUTE page de plus de `RELECTURE_GENIUS`,
    même complète, dès que la fiche était là pour une autre donnée (LRC,
    Discogs) — `credits "Kanye West"` ouvrait 3 170 pages pour 57 cas, coupé
    à 27 % après 2 h. Les paroles ont leur propre phase
    (`page_genius_a_relire`) ; ce que la page a déjà donné est dans la base et
    son HTML dans le brut. Comme la phase Discogs : seulement ce qui manque."""
    if force:
        return list(tracks)
    return morceaux_a_traiter(
        runtime,
        tracks,
        manquants=(Manque.CREDITS_GENIUS,),
        echecs=(LECTURE_GENIUS,),
        sans_delais=sans_delais,
    )


def pages_a_relire(tracks, *, force: bool, maintenant: datetime | None = None) -> list:
    """PUR. Les morceaux dont la page Genius est à (re)lire."""
    if force:
        return list(tracks)
    seuil = (maintenant or datetime.now()) - RELECTURE_GENIUS
    return [t for t in tracks if t.last_scraped is None or t.last_scraped < seuil]


def pages_lues_sans_credits(
    tracks, maintenant: datetime | None = None
) -> tuple[list[tuple[int, datetime]], list[int]]:
    """PUR. Les constats `ABSENCE_CREDITS_GENIUS` à poser — (morceau, date de la
    lecture) : page lue depuis moins de `RELECTURE_GENIUS` (ce run, ou un run
    récent dont la page n'est pas relue) et toujours sans crédit Genius — et
    les morceaux dont le constat tombe (ils ont leurs crédits Genius).

    `last_scraped` date la lecture de la section crédits (posée seulement quand
    le HTML est venu) : un échec de page ne pose rien. Daté de la LECTURE, le
    constat expire avec elle — la page redevient « manquante » le jour où le
    run la relit."""
    seuil = (maintenant or datetime.now()) - RELECTURE_GENIUS
    poser: list[tuple[int, datetime]] = []
    retirer: list[int] = []
    for t in tracks:
        if not t.id or not t.genius_url:
            continue
        if not est_manquant(t, Manque.CREDITS_GENIUS):
            retirer.append(t.id)
            continue
        lu = t.last_scraped
        if isinstance(lu, datetime):
            lu = lu.replace(tzinfo=None)
            if lu >= seuil:
                poser.append((t.id, lu))
    return poser, retirer


def constater_pages_sans_credits(runtime: Runtime, tracks) -> int:
    """Pose (ou lève) les constats « page Genius lue sans crédit » des morceaux
    qui ont une page ; rend le nombre de constats posés."""
    # Lu sur le module au moment de l'appel : les tests le remplacent, comme
    # `absences_recentes`.
    from src.services import runtime as module_runtime

    poser, retirer = pages_lues_sans_credits(tracks)
    module_runtime.constater_absences(runtime, ABSENCE_CREDITS_GENIUS, poser, retirer)
    if poser:
        logger.info(f"Genius : {len(poser)} page(s) lue(s) sans aucun crédit (constat daté)")
    return len(poser)


def constater_disques_sans_credits(runtime: Runtime, trouves) -> int:
    """Pose le constat « disque Discogs lu, aucun crédit pour cette piste » des
    morceaux `trouves` (leur disque vient d'être lu), ou le lève s'ils en ont ;
    rend le nombre de constats posés. Un disque introuvable a déjà le sien,
    sous la clé `discogs`."""
    from src.services import runtime as module_runtime

    lus = [t for t in trouves if t.id]
    sans = [t.id for t in lus if est_manquant(t, Manque.CREDITS_DISCOGS)]
    avec = [t.id for t in lus if t.id not in sans]
    maintenant = datetime.now()
    module_runtime.constater_absences(
        runtime, ABSENCE_CREDITS_DISCOGS, [(tid, maintenant) for tid in sans], avec
    )
    if sans:
        logger.info(f"Discogs : {len(sans)} disque(s) lu(s) sans crédit pour la piste")
    return len(sans)


def constater_pages_supprimees(runtime: Runtime, introuvables, lues) -> int:
    """Le constat des pages servies « Page not found » (`pages_supprimees`) ;
    celui d'une page constatée supprimée et LUE (relecture forcée, page
    revenue) est levé."""
    from src.services.pages_supprimees import constater, pages_constatees

    lues = [tid for tid in lues if tid in pages_constatees(runtime)] if lues else []
    if not (introuvables or lues):
        return 0
    return constater(runtime, introuvables, lues)


def sans_page_supprimee(runtime: Runtime, tracks, *, force: bool) -> list:
    """Les morceaux dont la page Genius n'est pas constatée supprimée : la phase
    des paroles ne rouvre pas une page « Page not found » avant l'expiration du
    constat (la phase des crédits l'écarte par `SOURCES_DU_MANQUE`). Forcé, ou
    sans délais : tous — une MàJ forcée redemande."""
    if force or not tracks:
        return list(tracks)
    from src.services.pages_supprimees import pages_constatees

    supprimees = pages_constatees(runtime)
    gardes = [t for t in tracks if t.id not in supprimees]
    if len(gardes) < len(tracks):
        logger.info(
            f"Paroles (Genius) : {len(tracks) - len(gardes)} page(s) supprimée(s) de Genius "
            "(constat récent), non relue(s)"
        )
    return gardes


def _genius_scraper():
    from src.config import settings
    from src.persistence import brut
    from src.scrapers.genius_scraper_v3 import GeniusScraperV3

    # Sans fenêtre, le cookie Cloudflare ne tient pas d'une page à l'autre
    # (`settings.genius_crawl_headless`, mesuré le 2026-11-30) ; le vrai Chrome de
    # debug le renouvelle seul (`settings.genius_crawl_cdp`, mesuré le 2026-12-05).
    cdp_url = None
    # En rejeu, les pages viennent du brut : aucun Chrome à lancer.
    if settings.genius_crawl_cdp and not brut.rejeu_actif():
        from src.scrapers.cdp_chrome import ensure_cdp_chrome

        cdp_url = ensure_cdp_chrome()
        if cdp_url is None:
            logger.warning("Genius : Chrome de debug introuvable, pages par la fenêtre patchright")
    return GeniusScraperV3(headless=settings.genius_crawl_headless, cdp_url=cdp_url)


def _discogs_client():
    from src.api.discogs_api import DiscogsClient, token_discogs

    return DiscogsClient(user_token=token_discogs())


def _lyrics_provider(options: OptionsCredits):
    from src.enrichment.providers.lyrics import LyricsProvider

    return LyricsProvider(
        sync_lrclib=options.sync_lrclib,
        sync_ytm=options.sync_ytm,
        sync_deezer=options.deezer_demande,
        sync_musixmatch=options.sync_musixmatch,
        lyrics_ytm=options.paroles_ytm,
    )


def _ytmusic_api():
    from src.api.ytmusic_api import YTMusicAPI

    return YTMusicAPI()


def _whosampled_fetch(url: str):
    """Récupère une page WhoSampled (soup) via la route CDP. Fabrique paresseuse,
    remplacée par un faux dans les tests ; None rendu par le fetch = pas de route
    ou défi non résolu (la phase le compte en échec, sans contourner)."""
    from src.scrapers.whosampled_fetch import fetch_whosampled_soup

    return fetch_whosampled_soup(url)


@dataclass
class Clients:
    """Fabriques paresseuses — remplacées par des factices dans les tests."""

    genius: Callable[[], object] = _genius_scraper
    discogs: Callable[[], object] = _discogs_client
    lyrics: Callable[[OptionsCredits], object] = _lyrics_provider
    ytmusic_meta: Callable[[], object] = _ytmusic_api
    #: Client de l'API Genius (`fiche_album`) : phase des crédits d'album.
    #: None = celui du runtime, sinon un neuf.
    genius_api: Callable[[], object] | None = None
    #: Fetch d'une page WhoSampled (url -> soup | None) : phase des samples.
    whosampled_fetch: Callable[[str], object] = _whosampled_fetch


def _manque_production(track: Track) -> bool:
    """True si le morceau n'a aucun crédit de PRODUCTION direct.

    Des auteurs seuls ne dispensent plus de la description YouTube (décision
    utilisateur 2026-10-10) : « DCR (Dolce Camara Remix) » avait ses auteurs
    Genius et aucun producteur, la phase le sautait alors que seule la
    description nomme le beatmaker.

    Un crédit PROVISOIRE de l'API Genius (`genius_api`) ne compte pas non
    plus : il ne dispense de rien, le scrape le remplacera.

    Un crédit HÉRITÉ de l'original (`source="heritage"`) ne compte pas : une
    version live ou acoustique hérite ses auteurs, et sans cette règle sa
    description YouTube Topic — seule source de SA production — n'était jamais
    lue (2026-09-24). L'héritage s'efface ensuite devant la source directe
    (`version_heritage.sans_heritage_couvert`)."""
    return not (_roles_directs(track) & _PRODUCER_ROLES)


def _roles_directs(track: Track) -> set:
    return {c.role for c in track.credits if c.source not in ("heritage", SOURCE_API)}


def _clip_lisible(track: Track, options: OptionsCredits) -> bool:
    """La description LIBRE d'un clip ne se lit que pour un morceau sans aucun
    auteur direct (ou en mode « tout »). Mesuré le 2026-10-10 contre Genius,
    Discogs et les Topic : 32 producteurs de clip justes pour 34 faux — la
    production du CLIP (« Palace Prod », « Producteur délégué »), une tracklist
    entière, de la prose. Un morceau qui a déjà ses auteurs ne lit donc que
    sa Topic, structurée par le distributeur."""
    return options.tout_youtube or not (_roles_directs(track) & _WRITER_ROLES)


def _cle_youtube(credit, artiste: str | None = None) -> tuple[str, str]:
    """Clé « même personne, même rôle » : un crédit YouTube n'est ajouté que si
    la fiche ne l'a pas déjà SOUS UNE AUTRE GRAPHIE (« Lucci » contre
    « Lucci’ (FRA) » : 55 doublons mesurés le 2026-11-03). Même clé que l'audit
    `credit_doublon` (`credit_normalize.cle_de_doublon`)."""
    from src.utils.credit_normalize import cle_de_doublon, role_et_libelle

    cle = cle_de_doublon(credit.name, credit.role.value, credit.source, artiste)
    return (cle or credit.name.lower().strip(), role_et_libelle(credit))


def _phase_youtube(
    tracks: list[Track],
    options: OptionsCredits,
    hooks: Hooks,
    clients: Clients,
    bilan: BilanCredits,
) -> None:
    """Phase 4 : crédits depuis les descriptions YouTube (Topic puis clip)."""
    from src.utils.credits_description import (
        est_description_topic,
        parse_description_clip,
        parse_description_topic,
    )
    from src.utils.youtube_utils import video_pour_credits

    selection = tracks if options.tout_youtube else [t for t in tracks if _manque_production(t)]
    if not selection:
        bilan.youtube = {"topic": 0, "clip": 0, "skipped": len(tracks)}
        return

    video_ids = []
    track_by_vid: dict[str, tuple[Track, str]] = {}
    for t in selection:
        vid, kind = video_pour_credits(t)
        if vid:
            video_ids.append(vid)
            track_by_vid[vid] = (t, kind)

    descriptions: dict[str, str | None] = {}
    canaux: dict[str, str | None] = {}
    if video_ids:
        api = clients.ytmusic_meta()
        meta = api.fetch_video_meta_batch(video_ids)
        for vid in video_ids:
            info = meta.get(vid, {})
            descriptions[vid] = info.get("description")
            canaux[vid] = info.get("channel")

    topic_count = clip_count = 0
    # Clé « même personne, même rôle » → le crédit qui la porte : une
    # description qui redonne un crédit connu le CONFIRME (`credit_sources`).
    existing_credits: dict[int, dict[tuple[str, str], object]] = {}

    for vid, (track, kind) in track_by_vid.items():
        if hooks.should_stop():
            bilan.interrompu("arrêt demandé pendant YouTube")
            break

        desc = descriptions.get(vid)
        if not desc:
            continue

        tid = track.id or id(track)
        if tid not in existing_credits:
            artiste = track.artist.name if track.artist else None
            existing_credits[tid] = {_cle_youtube(c, artiste): c for c in track.credits}
        seen = existing_credits[tid]

        new_credits = []
        # Une Topic se reconnaît à son canal ou à « Provided to YouTube », pas
        # au genre « audio » : un audio posté par le label (Waxx) porte une
        # description libre, et le parseur Topic y écrivait des URL en crédits.
        est_topic = est_description_topic(desc, canaux.get(vid))
        if est_topic:
            parsed = parse_description_topic(desc)
            if parsed:
                for c in parsed:
                    key = _cle_youtube(c, track.artist.name if track.artist else None)
                    if key not in seen:
                        seen[key] = c
                        new_credits.append(c)
                    else:
                        seen[key].confirmer_par(c)
                if new_credits:
                    topic_count += 1

        if (
            not new_credits
            and kind in ("clip", "unknown", "audio")
            and _clip_lisible(track, options)
        ):
            parsed_clip = parse_description_clip(desc) if not est_topic else []

            if parsed_clip:
                for c in parsed_clip:
                    key = _cle_youtube(c, track.artist.name if track.artist else None)
                    if key not in seen:
                        seen[key] = c
                        new_credits.append(c)
                    else:
                        seen[key].confirmer_par(c)
                if new_credits and not any(nc.source == "youtube_topic" for nc in new_credits):
                    clip_count += 1

        if new_credits:
            track.credits.extend(new_credits)

    bilan.youtube = {
        "topic": topic_count,
        "clip": clip_count,
        "avec_video": len(track_by_vid),
        "descriptions": sum(1 for d in descriptions.values() if d),
        "selection": len(selection),
    }


def nom_artiste_pour(track: Track, artist: Artist) -> str:
    """Nom cherché chez LRCLIB/YTM : l'artiste PRINCIPAL pour un featuring."""
    if track.is_featuring and track.primary_artist_name:
        return track.primary_artist_name
    if track.artist:
        return track.artist.name
    return artist.name


_CHAMPS_PAROLES = ("text", "present", "scraped_at", "source", "instrumental")
_CHAMPS_SYNC = ("synced", "synced_source", "synced_confidence")


def _reset_forces(tracks: list[Track], options: OptionsCredits) -> dict[int, dict]:
    """« Forcer » = REDEMANDER aux sources même quand la donnée existe, PAR
    famille et indépendamment. Rend l'état d'avant, que `_retablir_sans_reponse`
    remet en place là où aucune source n'a répondu.

    Décision utilisateur (2026-09-27) : une MàJ forcée purge des ERREURS, elle
    n'enlève pas des données légitimes. Vider d'avance faisait perdre ce qu'un
    échec, un délai dépassé ou une absence ne remplaçait pas.
    """
    avant: dict[int, dict] = {}
    for t in tracks:
        if not (options.force_paroles or options.force_sync):
            break
        etat = {"anecdotes": t.anecdotes}
        etat.update({f"lyrics.{c}": getattr(t.lyrics, c) for c in _CHAMPS_PAROLES + _CHAMPS_SYNC})
        avant[id(t)] = etat
        if options.force_paroles:
            t.lyrics.text = None
            t.anecdotes = None
            t.lyrics.present = False
            t.lyrics.scraped_at = None
            t.lyrics.source = None
            t.lyrics.instrumental = None  # repartir de zéro = re-constater
        if options.force_sync:
            t.lyrics.synced = None
            t.lyrics.synced_source = None
            t.lyrics.synced_confidence = None
    return avant


def _retablir_sans_reponse(
    runtime: Runtime,
    tracks: list[Track],
    options: OptionsCredits,
    avant: dict[int, dict],
    synchro_obtenue: dict[int, set],
) -> None:
    """Remet l'état d'avant là où la passe forcée n'a RIEN obtenu, et ne purge les
    anciennes observations `lyrics_synced` que là où une nouvelle synchro les
    remplace (E7d : sans cette purge une source disparue ressusciterait son
    verdict à la lecture — mais la faire d'avance effaçait tout LRC que plus
    aucune source ne rendait).

    `synchro_obtenue` : `{id(fiche): sources qui ont rendu un LRC}`. Seules ces
    sources perdent leur ancienne observation (2026-10-27) : une source qui n'a
    pas répondu à cette lecture ne prouve pas qu'elle n'a plus son LRC.
    « Écorchée Vive » perdait ainsi son LRC LRCLIB (LRCLIB muet ce jour-là), et
    la colonne basculait sur le LRC YTM du live."""
    for t in tracks:
        etat = avant.get(id(t))
        if etat is None:
            continue
        # « Pas encore transcrites » est une RÉPONSE de la page (constat daté) :
        # la rétablir par l'état d'avant la ferait relire au run suivant.
        if (
            options.force_paroles
            and not t.lyrics.text
            and t.lyrics.instrumental is None
            and not t.lyrics.non_transcrites()
        ):
            t.anecdotes = t.anecdotes or etat["anecdotes"]
            for c in _CHAMPS_PAROLES:
                setattr(t.lyrics, c, etat[f"lyrics.{c}"])
        if options.force_sync:
            if id(t) in synchro_obtenue:
                repondues = sorted(synchro_obtenue[id(t)])
                if t.id and repondues:
                    runtime.data_manager.delete_observations(
                        t.id, "lyrics_synced", sources=repondues
                    )
                    # La durée de l'audio d'un LRC et son fournisseur partent avec lui.
                    for champ in CHAMPS_DU_LRC:
                        runtime.data_manager.delete_observations(t.id, champ, sources=repondues)
            elif not t.lyrics.instrumental:
                for c in _CHAMPS_SYNC:
                    setattr(t.lyrics, c, etat[f"lyrics.{c}"])


def echecs_par_source(runtime: Runtime, cles) -> dict[str, set[int]]:
    """Les morceaux en échec suivi, source par source (`morceaux_en_echec`)."""
    from src.services import runtime as _runtime  # lu par le module : neutralisable

    return {cle: _runtime.morceaux_en_echec(runtime, (cle,)) for cle in cles}


def solder_sans_besoin(echecs: dict[str, set[int]], track_id) -> None:
    """Solde « sans besoin » les échecs suivis du morceau, pour les seules
    sources où il en a un : une phase qui le SAUTE (rien à lui apporter) ne
    doit pas le laisser en échec à vie — ni compter un saut pour chaque fiche
    qui n'en avait pas."""
    for cle, ids in echecs.items():
        if track_id in ids:
            source_usage.sans_besoin(cle, track_id)


def sources_de_la_synchro(options) -> tuple[str, ...]:
    """PUR. Les clés suivies (observabilité) que la phase synchro interroge
    morceau par morceau : celles qu'un morceau SAUTÉ par elle (LRC déjà là,
    instrumental) solde « sans besoin ». YouTube Music y est dès que la
    synchro ou les paroles YTM sont demandées : sauté, le morceau n'a besoin
    ni de l'une ni des autres."""
    cles = []
    if options.sync_lrclib:
        cles.append("lrclib")
    if options.sync_ytm or options.paroles_ytm:
        cles.append("ytmusic")
    if options.deezer_demande:
        cles.append("deezer_paroles")
    if options.sync_musixmatch:
        cles.append("musixmatch")
    return tuple(cles)


def lrc_sans_duree_audio(observations) -> bool:
    """PUR. La fiche porte un LRC LRCLIB sans la durée de l'audio de cette lecture
    (`CHAMP_DUREE_AUDIO`, posée à la lecture depuis le 2026-10-27) : la règle « un
    LRC ne court pas au-delà de SON audio » ne peut pas le juger."""
    lrc = {o.source for o in observations if o.field == "lyrics_synced"}
    avec_duree = {o.source for o in observations if o.field == CHAMP_DUREE_AUDIO}
    return "lrclib" in lrc - avec_duree


def _recalculer_heritage(runtime: Runtime, artist: Artist) -> None:
    """L'héritage des versions se recalcule (ce qui n'a plus de source part,
    2026-11-10), sur TOUTE la discographie — l'original d'une version n'est
    pas forcément parmi les fiches de ce passage."""
    if not artist.id:
        return
    from src.services.versions import heriter_versions

    heriter_versions(runtime.data_manager, runtime.data_manager.get_artist_tracks(artist.id))


@dataclass
class _Passage:
    """Ce que les phases d'un run se partagent."""

    runtime: Runtime
    artist: Artist
    tracks: list[Track]
    options: OptionsCredits
    hooks: Hooks
    clients: Clients
    bilan: BilanCredits
    au_fil: SauvegardeAuFil
    #: Scraper Genius ouvert, des crédits aux paroles ; `run` le ferme toujours.
    scraper: object | None = None
    #: Fiches dont la page Genius est « Page not found » dans ce run.
    pages_mortes: set[int] = field(default_factory=set)

    def sauver(self) -> BilanCredits:
        return _sauver(self.runtime, self.artist, self.tracks, self.bilan)


def _phase_genius(p: _Passage) -> None:
    """Phase 1 : crédits des pages Genius, puis les constats qu'elles donnent."""
    options, bilan = p.options, p.bilan
    with _rejeu_si(options.rejeu_genius_depuis):
        p.scraper = p.clients.genius()
    # Pas de purge anticipée en mode forcé (2026-09-27) : le scraper
    # remplace les crédits `genius` d'un morceau quand SA page est lue,
    # et seulement alors — un échec de page n'efface rien.
    avec_page = avec_page_genius(p.tracks, "Genius")
    a_lire = _pages_genius_a_lire(p, avec_page)
    debut_lecture = datetime.now()
    if options.rejeu_genius_depuis:
        gardees = pages_du_brut(a_lire, options.rejeu_genius_depuis, p.scraper.health_key)
        logger.info(
            f"Genius en rejeu hors ligne : {len(gardees)} page(s) gardée(s) au brut "
            f"depuis le {options.rejeu_genius_depuis:%d/%m %H:%M}, "
            f"{len(a_lire) - len(gardees)} laissée(s) au prochain passage"
        )
        a_lire = gardees
    with _rejeu_si(options.rejeu_genius_depuis):
        bilan.genius = p.scraper.scrape_multiple_tracks(
            a_lire,
            progress_callback=p.au_fil.rappel(a_lire, p.hooks, "Genius"),
            should_stop=p.hooks.should_stop,
        )
    p.au_fil.sauver()
    # Les pages LUES dans ce passage, pas celles qui ont échoué.
    rafraichir(
        [
            t
            for t in a_lire
            if isinstance(t.last_scraped, datetime)
            and t.last_scraped.replace(tzinfo=None) >= debut_lecture
        ]
    )
    # « Page not found » : une RÉPONSE, constat daté ; une page LUE lève
    # le constat d'une page revenue (`pages_supprimees`).
    introuvables = set(bilan.genius.get("introuvables") or ())
    p.pages_mortes |= introuvables
    bilan.genius_introuvables = constater_pages_supprimees(
        p.runtime,
        introuvables,
        [
            t.id
            for t in a_lire
            if t.id not in introuvables
            and isinstance(t.last_scraped, datetime)
            and t.last_scraped.replace(tzinfo=None) >= debut_lecture
        ],
    )
    # Les pages lues (ce run, ou récemment et non relues) sans aucun
    # crédit : une RÉPONSE de Genius, datée — sans ce constat, la
    # sélection les comptait « manquantes » pour toujours (2026-10-29).
    bilan.genius_sans_credit = constater_pages_sans_credits(p.runtime, avec_page)
    if options.rejeu_genius_depuis:
        # Le scraper du rejeu n'a pas de route vers Chrome : les paroles,
        # s'il en reste à lire, en prendront un neuf.
        p.scraper.close()
        p.scraper = None


def _pages_genius_a_lire(p: _Passage, avec_page: list[Track]) -> list[Track]:
    """Les pages qui ont quelque chose à apporter et ne viennent pas d'être lues ;
    les autres sont comptées au bilan."""
    options, bilan = p.options, p.bilan
    besoin = pages_genius_utiles(
        p.runtime, avec_page, force=options.force_credits, sans_delais=options.sans_delais
    )
    bilan.genius_complets = len(avec_page) - len(besoin)
    if bilan.genius_complets:
        logger.info(
            f"Genius : {bilan.genius_complets} page(s) déjà lue(s), crédits Genius "
            "en base, non relue(s) (forcer pour tout relire)"
        )
    a_lire = pages_a_relire(besoin, force=options.force_credits or options.sans_delais)
    bilan.genius_recents = len(besoin) - len(a_lire)
    if bilan.genius_recents:
        logger.info(
            f"Genius : {bilan.genius_recents} page(s) lue(s) depuis moins de "
            f"{RELECTURE_GENIUS.days} j, non relue(s) (forcer pour tout relire)"
        )
    return a_lire


def _phase_discogs(p: _Passage) -> None:
    """Phase 2 : crédits Discogs, un disque par morceau."""
    options, bilan, tracks = p.options, p.bilan, p.tracks
    client = p.clients.discogs()
    # Pas de purge anticipée en mode forcé (2026-09-27) : elle vidait les
    # crédits Discogs AVANT l'appel, si bien qu'un disque introuvable, un
    # délai dépassé ou une réponse vide les effaçait (16 crédits justes
    # perdus sur un run A2H). `enrich_track_data` purge les siens quand
    # un disque est TROUVÉ, et seulement alors.
    # Sans forcer, seulement ce qui manque (2026-10-11) : un morceau qui a
    # ses crédits Discogs, ou dont Discogs a récemment répondu « rien »,
    # n'est pas redemandé (le morceau peut être là pour une autre phase).
    a_lire = (
        tracks
        if options.force_credits
        else morceaux_a_traiter(
            p.runtime,
            tracks,
            manquants=(Manque.CREDITS_DISCOGS,),
            sans_delais=options.sans_delais,
        )
    )
    bilan.discogs_ignores = len(tracks) - len(a_lire)
    # Une fiche là pour son échec Discogs mais qui n'a plus rien à en
    # attendre (crédits Discogs posés, absence récente) : l'échec se
    # solde, sinon il la resélectionnait à chaque run sans être retenté
    # (2026-11-26, même défaut que la synchro).
    lus = {t.id for t in a_lire}
    echecs_discogs = echecs_par_source(p.runtime, ("discogs",))
    for t in tracks:
        if t.id not in lus:
            solder_sans_besoin(echecs_discogs, t.id)
    ok = ko = 0
    trouves = []
    n_discogs = len(a_lire)
    for i, t in enumerate(a_lire, 1):
        if p.hooks.should_stop():
            bilan.interrompu("arrêt demandé pendant Discogs")
            break
        p.hooks.progress(i, n_discogs, t.title, "Discogs")
        try:
            with source_usage.track_scope(t.id):
                trouve = client.enrich_track_data(
                    t, force_update=options.force_credits, fiches=tracks
                )
            if trouve:
                ok += 1
                trouves.append(t)
            else:
                ko += 1
        except Exception:
            logger.exception(f"Erreur Discogs pour {t.title}")
            ko += 1
        p.au_fil.fiche_finie(t)
    # Même arrêté : à la fermeture de l'app le temps est compté, ce qui
    # vient d'être lu passe avant `_sauver`, qui réécrit tout.
    p.au_fil.sauver()
    constater_disques_sans_credits(p.runtime, trouves)
    bilan.discogs = {"success": ok, "failed": ko}


def _phase_paroles(p: _Passage) -> None:
    """Phase 4 : paroles (texte) et/ou timestamps. Un arrêt n'y coupe pas la suite :
    ce qu'un forçage a vidé se rétablit d'abord."""
    options, bilan, tracks = p.options, p.bilan, p.tracks
    avant = _reset_forces(tracks, options)
    synchro_obtenue: dict[int, set] = {}
    if options.paroles_genius:
        _paroles_genius(p, avant)
    if options.sync or options.paroles_ytm:
        _passe_synchro(p, avant, synchro_obtenue)
    _retablir_sans_reponse(p.runtime, tracks, options, avant, synchro_obtenue)
    if not bilan.complete:
        p.au_fil.sauver()  # les fiches finies d'abord (voir Discogs)
    if bilan.paroles is None:
        bilan.paroles = _decompte_paroles(tracks)


def _paroles_genius(p: _Passage, avant: dict[int, dict]) -> None:
    """Le texte des pages Genius. `avant` : l'état d'avant un forçage, vide sinon."""
    options, bilan = p.options, p.bilan
    avec_page = avec_page_genius(p.tracks, "Paroles (Genius)")
    if any(t.lyrics.page_genius_a_relire() for t in avec_page):
        avec_page = sans_page_supprimee(
            p.runtime, avec_page, force=options.force_paroles or options.sans_delais
        )
        p.scraper = p.scraper or p.clients.genius()

        def progres(c, tot, nom):
            p.hooks.progress(c, tot, nom, "Paroles (Genius)")
            t = avec_page[c - 1]
            _signer_paroles(t)
            if not avant:
                # Rien de vidé par un forçage (cf. la synchro) : la
                # fiche s'écrit au fil de l'eau (D18, 2026-12-22).
                p.au_fil.fiche_finie(t)

        bilan.paroles = p.scraper.scrape_lyrics_batch(
            avec_page, progress_callback=progres, should_stop=p.hooks.should_stop
        )
        if p.hooks.should_stop():
            bilan.interrompu("arrêt demandé pendant les paroles Genius")
        introuvables = bilan.paroles.get("introuvables") or ()
        p.pages_mortes |= set(introuvables)
        bilan.genius_introuvables += constater_pages_supprimees(p.runtime, introuvables, ())
    for t in p.tracks:
        _signer_paroles(t)


def _signer_paroles(t: Track) -> None:
    """Un texte sans source, à ce point du run, vient de la page Genius."""
    if t.lyrics.present and t.lyrics.text and not t.lyrics.source:
        t.lyrics.source = "genius"


def _passe_synchro(p: _Passage, avant: dict[int, dict], synchro_obtenue: dict[int, set]) -> None:
    """Les timestamps, et le texte de YouTube Music à défaut. Une panne ne coûte
    pas l'étape ; `synchro_obtenue` garde ce qui a répondu avant elle."""
    provider = None
    try:
        provider = p.clients.lyrics(p.options)
        cpt = _synchroniser(p, provider, avant, synchro_obtenue)
        logger.info(
            f"⏱ Synchro : {cpt['lrclib']} LRCLIB, {cpt['ytm']} YTM, "
            f"{cpt['deezer']} Deezer, {cpt['musixmatch']} Musixmatch ; {cpt['cross']} croisé(s), "
            f"{cpt['review']} à vérifier ; {cpt['text']} texte(s) fallback"
        )
        p.bilan.sync = cpt
    except Exception:
        logger.exception("Passe synchro (timestamps) échouée")
        p.bilan.manque("synchro")
    finally:
        if provider is not None:
            try:
                provider.close()
            except Exception:  # noqa: BLE001 — fermeture best-effort
                logger.warning("Fermeture provider paroles échouée", exc_info=True)


def _synchroniser(
    p: _Passage, provider, avant: dict[int, dict], synchro_obtenue: dict[int, set]
) -> dict[str, int]:
    """Demande au `provider` ce qui manque à chaque morceau ; rend les comptes."""
    options, artist, tracks = p.options, p.artist, p.tracks
    cpt = dict.fromkeys(("lrclib", "ytm", "deezer", "musixmatch", "cross", "review", "text"), 0)
    # Les LRC des AUTRES fiches de l'artiste (discographie réunie,
    # pas la seule sélection) : un LRC qui appartient à l'une d'elles
    # n'est pas celui de la fiche visée (CORRECTIFS 1.5 / 1.7).
    # Sans discographie chargée (lanceur qui ne passe que
    # l'artiste), la lire en base : la seule SÉLECTION ne
    # contient pas l'original et la garde ne voit rien
    # (2026-10-10, « Kids See Ghosts (Orchestral) »).
    garde = GardeLrc(
        artist.tracks
        or (artist.id and p.runtime.data_manager.get_artist_tracks(artist.id))
        or tracks
    )
    echecs_synchro = echecs_par_source(p.runtime, sources_de_la_synchro(options))
    for i, t in enumerate(tracks, 1):
        if p.hooks.should_stop():
            p.bilan.interrompu("arrêt demandé pendant la synchro")
            break
        has_sync = bool(t.lyrics.synced)
        # Un instrumental constaté n'a ni texte ni timestamps à
        # chercher — le retenter à chaque run serait l'échec
        # perpétuel que le constat sert à éviter.
        instrumental = sans_lrc(t)
        need_sync = (
            options.sync and not sans_timestamps(t) and not (has_sync and not options.force_sync)
        )
        need_text = options.paroles_ytm and not instrumental and t.lyrics.a_chercher()
        if not need_sync and not need_text:
            # La synchro n'a rien à chercher (LRC déjà là,
            # instrumental) : l'échec suivi de ses sources n'a
            # plus d'objet. Sans ce solde, il restait à vie et
            # resélectionnait la fiche à chaque run (2026-11-26 :
            # 458 des 611 échecs LRCLIB, fiches à LRC YTM ou
            # LRCLIB, sautées ici sans rien dire).
            solder_sans_besoin(echecs_synchro, t.id)
            continue
        with source_usage.track_scope(t.id):
            outcome = provider.enrich(
                t,
                nom_artiste_pour(t, artist),
                need_sync=need_sync,
                need_text=need_text,
                garde=garde,
            )
        if outcome.lyrics_synced is not None:
            garde.noter(t)
            synchro_obtenue[id(t)] = set(outcome.sources_repondues)
            if outcome.synced_kind in cpt:
                cpt[outcome.synced_kind] += 1
            cpt["cross" if outcome.synced_is_cross else "review"] += 1
        if outcome.text is not None:
            cpt["text"] += 1
        p.hooks.progress(i, len(tracks), t.title, "Timestamps")
        if not avant:
            # Rien de vidé par un forçage : la fiche est sûre à
            # écrire. Sinon `_retablir_sans_reponse` doit passer
            # avant (il rend ce qu'une source muette a vidé).
            p.au_fil.fiche_finie(t)
    return cpt


def _decompte_paroles(tracks: list[Track]) -> dict:
    """Le bilan des paroles quand aucune page Genius n'a été lue pour elles."""
    n_ok = sum(1 for t in tracks if t.lyrics.present and t.lyrics.text)
    n_instru = sum(1 for t in tracks if t.lyrics.instrumental)
    n_attente = sum(1 for t in tracks if t.lyrics.non_transcrites())
    return {
        "success": n_ok + n_instru + n_attente,
        "failed": len(tracks) - n_ok - n_instru - n_attente,
        "errors": [],
        "lyrics_scraped": n_ok,
        "instrumental": n_instru,
        "non_transcrites": n_attente,
    }


def _conclure(p: _Passage) -> BilanCredits:
    """La fin d'un run qui a passé toutes ses phases : tout sauver, puis ce qui se
    déduit des fiches relues."""
    options, artist, dm = p.options, p.artist, p.runtime.data_manager
    bilan = p.sauver()
    if options.paroles or options.sync:
        from src.services.versions import constater_instrumentaux

        constater_instrumentaux(dm, p.tracks)
    # Les crédits des originaux viennent d'être relus : l'héritage de
    # leurs versions se recalcule.
    _recalculer_heritage(p.runtime, artist)
    if options.sync or options.paroles:
        # Un LRC fraîchement posé peut être celui d'une autre fiche.
        from src.services import revue_auto

        bilan.corrections = revue_auto.corriger_apres_run(dm, artist).appliquees
    # APRÈS toutes les sauvegardes : une fiche réécrite avec son ancienne page
    # déferait le rattachement.
    if p.pages_mortes and not options.rejeu_genius_depuis:
        _remplacer_les_pages_mortes(p.runtime, artist, p.tracks, p.pages_mortes, p.hooks, bilan)
    return bilan


def _morceaux_whosampled_a_lire(p: _Passage, tracks: list[Track], ont_ws: set[int]) -> list[Track]:
    """Sélection de la phase WhoSampled. Forcé (`force_credits`) : toutes les
    fiches. Sinon : celles qu'un échec WhoSampled a laissées, plus celles sans
    sample WhoSampled et sans constat d'absence récent (page lue sans sample, ou
    sans page trouvée) — ni l'une ni l'autre n'est redemandée à chaque run."""
    from src.services import runtime as module_runtime

    avec_id = [t for t in tracks if t.id]
    if p.options.force_credits:
        return avec_id
    absents = module_runtime.absences_recentes(p.runtime, (ABSENCE_SAMPLES_WHOSAMPLED,))
    en_echec = module_runtime.morceaux_en_echec(p.runtime, ("whosampled",))
    return [t for t in avec_id if t.id in en_echec or (t.id not in ont_ws and t.id not in absents)]


def _phase_whosampled(p: _Passage) -> None:
    """Phase WhoSampled (après Genius) : samples/interpolations depuis WhoSampled,
    PAIR de Genius (e79). Opt-in : la route CDP (Turnstile interactif) est
    obligatoire, jamais contournée. La page artiste donne la liste EXACTE des
    morceaux et l'identité (ID Discogs, contre les homonymes) ; chaque page
    morceau est RECONFIRMÉE par l'ID YouTube (sinon titre) — on n'écrit rien
    d'incertain, un conflit de type part au panneau (`sample_type`)."""
    from src.scrapers.whosampled_parse import parser_page_artiste, parser_page_morceau
    from src.services import runtime as module_runtime
    from src.services import whosampled_samples as ws

    bilan, tracks, dm = p.bilan, p.tracks, p.runtime.data_manager
    deja = dm.get_artist_samples(p.artist.id)
    ont_ws = {
        tid for tid, rows in deja.items() if any(r.get("source") == "whosampled" for r in rows)
    }
    stats = {
        "pages": 0,
        "confirmes_youtube": 0,
        "confirmes_titre": 0,
        "samples_poses": 0,
        "sans_page": 0,
        "non_confirmes": 0,
        "echecs": 0,
    }
    bilan.whosampled = stats
    a_traiter = _morceaux_whosampled_a_lire(p, tracks, ont_ws)
    fetch = p.clients.whosampled_fetch
    if not a_traiter or fetch is None:
        return
    soup = _fetch_whosampled(fetch, ws.url_artiste(p.artist.name))
    page_artiste = parser_page_artiste(soup, slug=ws.slug_artiste(p.artist.name)) if soup else None
    if page_artiste is None:
        logger.warning(f"WhoSampled : page artiste introuvable pour {p.artist.name}")
        bilan.manque("WhoSampled (artiste)")
        return
    if not ws.identite_concorde(page_artiste, p.artist):
        logger.warning(
            f"WhoSampled : identité non concordante pour {p.artist.name} "
            f"(Discogs {page_artiste.discogs_id} vs {getattr(p.artist, 'discogs_id', None)}) "
            "— phase écartée"
        )
        bilan.manque("WhoSampled (identité)")
        return
    morceaux = page_artiste.morceaux
    echecs_ws = echecs_par_source(p.runtime, ("whosampled",))
    poser_abs: list[tuple[int, datetime]] = []
    retirer_abs: list[int] = []
    n = len(a_traiter)
    for i, t in enumerate(a_traiter, 1):
        if p.hooks.should_stop():
            bilan.interrompu("arrêt demandé pendant WhoSampled")
            break
        p.hooks.progress(i, n, t.title, "WhoSampled")
        url = ws.url_du_morceau(t.title, morceaux)
        if not url:
            stats["sans_page"] += 1
            poser_abs.append((t.id, datetime.now()))
            solder_sans_besoin(echecs_ws, t.id)
            continue
        with source_usage.track_scope(t.id):
            soup = _fetch_whosampled(fetch, url)
        page = parser_page_morceau(soup) if soup else None
        if page is None:
            stats["echecs"] += 1  # pas de réponse : échec suivi, repris au prochain run
            continue
        stats["pages"] += 1
        genius_rows = [r for r in deja.get(t.id, []) if r.get("source") == "genius"]
        a_poser = ws.samples_a_poser(page, t, genius_rows)
        if a_poser is None:
            stats["non_confirmes"] += 1  # ID étranger / titre ambigu : rien d'incertain
            continue
        lignes, preuve = a_poser
        stats["confirmes_youtube" if preuve == "youtube" else "confirmes_titre"] += 1
        dm.record_samples(t.id, "whosampled", lignes)
        if lignes:
            stats["samples_poses"] += len(lignes)
            retirer_abs.append(t.id)
        else:
            poser_abs.append((t.id, datetime.now()))  # page lue, zéro sample : constat daté
        solder_sans_besoin(echecs_ws, t.id)
    module_runtime.constater_absences(p.runtime, ABSENCE_SAMPLES_WHOSAMPLED, poser_abs, retirer_abs)


def _fetch_whosampled(fetch, url: str):
    """Appelle le fetcher injecté, en avalant une panne du navigateur (frontière
    CDP) : la phase compte un échec, elle ne crashe pas le run."""
    try:
        return fetch(url)
    except Exception:
        logger.exception(f"WhoSampled : échec fetch {url}")
        return None


def _sans_fiche_a_lire(
    runtime: Runtime,
    artist: Artist,
    options: OptionsCredits,
    hooks: Hooks,
    bilan: BilanCredits,
    clients: Clients,
) -> BilanCredits:
    conclure_sans_morceau(bilan, artist, options.track_ids)
    # Les crédits d'ALBUM ne dépendent pas des fiches à relire : un album
    # aux fiches complètes peut n'avoir jamais été lu (*M.A.N*, 2026-11-20).
    _phase_albums(runtime, artist, options, hooks, bilan, clients)
    # Rien à lire, mais l'héritage se recalcule quand même : un original
    # désigné à la main (`version_de`) change sans qu'aucune page ne soit
    # relue (live « Come Again (feat. Big Red) », fiche sans page, 2026-11-19).
    _recalculer_heritage(runtime, artist)
    return bilan


@etape_de_flux("Crédits & paroles")
def run(
    runtime: Runtime,
    artist: Artist,
    tracks: list[Track],
    options: OptionsCredits,
    hooks: Hooks,
    clients: Clients | None = None,
) -> BilanCredits:
    """Les quatre phases (Genius, Discogs, YouTube, paroles et synchro), puis la
    fin. Un arrêt entre deux phases sauve et rend la main. À appeler HORS de la
    boucle asyncio (les crawls Genius passent par `run_sync`), sous
    `run_scope(Flow.ENRICHMENT)`."""
    clients = clients or Clients()
    if options.albums_seuls:
        bilan = BilanCredits(morceaux=0)
        _phase_albums(runtime, artist, options, hooks, bilan, clients)
        return bilan
    if options.lrc_sans_duree_audio:
        tracks = [
            t
            for t in tracks
            if t.id and lrc_sans_duree_audio(runtime.data_manager.get_observations(t.id))
        ]
    bilan = BilanCredits(morceaux=len(tracks))
    if not tracks:
        return _sans_fiche_a_lire(runtime, artist, options, hooks, bilan, clients)
    au_fil = SauvegardeAuFil(runtime, artist)
    p = _Passage(runtime, artist, tracks, options, hooks, clients, bilan, au_fil)
    try:
        logger.info(f"Début du scraping combiné de {len(tracks)} morceaux")
        if options.genius:
            _phase_genius(p)
            _phase_albums(runtime, artist, options, hooks, bilan, clients)
        if hooks.should_stop():
            bilan.interrompu("arrêt demandé après les crédits Genius")
            return p.sauver()

        if options.whosampled:
            _phase_whosampled(p)
            if not bilan.complete:
                return p.sauver()

        if options.discogs:
            _phase_discogs(p)
            if not bilan.complete:
                return p.sauver()

        if options.youtube:
            if hooks.should_stop():
                bilan.interrompu("arrêt demandé avant la phase YouTube")
                return p.sauver()
            _phase_youtube(tracks, options, hooks, clients, bilan)
            if not bilan.complete:
                return p.sauver()

        if options.paroles or options.sync:
            if hooks.should_stop():
                bilan.interrompu("arrêt demandé avant la phase paroles/synchro")
                return p.sauver()
            _phase_paroles(p)

        return _conclure(p)
    finally:
        if p.scraper is not None:
            try:
                p.scraper.close()
            except Exception:  # noqa: BLE001 — fermeture best-effort
                logger.warning("Fermeture scraper Genius échouée", exc_info=True)


def _remplacer_les_pages_mortes(runtime, artist, tracks, mortes, hooks, bilan) -> None:
    """La page remplaçante des pages « Page not found » de ce run
    (`pages_supprimees.chercher_remplacantes`) ; ses crédits et paroles se lisent
    au prochain passage. Une panne ne coûte pas l'étape."""
    from src.services.pages_supprimees import chercher_remplacantes

    try:
        faits = chercher_remplacantes(runtime, artist, mortes, hooks.should_stop).rattachees
    except Exception:
        logger.exception("Recherche des pages Genius remplaçantes échouée")
        bilan.manque("pages remplaçantes")
        return
    if faits:
        artist.tracks = runtime.data_manager.get_artist_tracks(artist.id)
        a_jour = {t.id: t for t in artist.tracks}
        for t in tracks:  # les objets du run suivent : sauvés, ils recréeraient l'ancienne
            if t.id in mortes and t.id in a_jour:
                t.genius_id, t.genius_url = a_jour[t.id].genius_id, a_jour[t.id].genius_url


def _phase_albums(
    runtime: Runtime,
    artist: Artist,
    options: OptionsCredits,
    hooks: Hooks,
    bilan: BilanCredits,
    clients: Clients,
) -> None:
    """Crédits d'ALBUM Genius (`services.credits_album`) : une lecture par
    album de l'artiste, pas par morceau ; avec `--fiches`, les albums de ces
    seules fiches. Une panne ici n'arrête pas l'étape."""
    if not options.genius or not artist.id or hooks.should_stop():
        return
    from src.services import credits_album

    try:
        bilan.albums = credits_album.lire_credits_albums(
            runtime.data_manager,
            artist.id,
            force=options.force_credits,
            track_ids=options.track_ids,
            should_stop=hooks.should_stop,
            progress=lambda c, tot, nom: hooks.progress(c, tot, nom, "Crédits d'album"),
            client_factory=clients.genius_api or (lambda: _client_genius_api(runtime)),
        )
    except Exception:
        logger.exception("Phase des crédits d'album Genius échouée")
        bilan.manque("crédits d'album")


def _client_genius_api(runtime: Runtime):
    if getattr(runtime, "genius_api", None) is not None:
        return runtime.genius_api
    from src.api.genius_api import GeniusAPI

    return GeniusAPI()


def _sauver(
    runtime: Runtime, artist: Artist, tracks: list[Track], bilan: BilanCredits
) -> BilanCredits:
    """Sauve TOUT ce qui a été touché, même sur arrêt : le travail fait reste fait.

    Une fiche apportée par une FORMATION (`discographie_reunie` : tout le
    groupe, la part du membre dans un collectif) se sauve chez SON artiste.
    Réécrite au nom du membre, `save_track` ne la trouvait pas chez lui et en
    créait une copie (2026-11-17 : 54 fiches sans page et 18 lignes de pages
    d'IAM recopiées chez Akhenaton, 9 de 113 chez Rim’K ; les données lues ne
    rejoignaient que la copie)."""
    for t in tracks:
        if _enregistrer(runtime, artist, t):
            bilan.sauves += 1
        else:
            bilan.manque(f"save {t.title}")
    return bilan


def _enregistrer(runtime: Runtime, artist: Artist, t: Track) -> bool:
    """Une fiche en base (voir `_sauver`) ; False si l'écriture a levé."""
    if not (t.artist and t.artist.id and artist.id and t.artist.id != artist.id):
        t.artist = artist
    try:
        runtime.data_manager.save_track(t)
        # Les relations Genius ne passent plus par save_track (écrivain
        # dédié) : `record_pending` les enregistre, no-op sinon.
        runtime.data_manager.record_pending(t)
        return True
    except Exception:
        logger.exception(f"Erreur sauvegarde {t.title}")
        return False


#: Pendant une phase longue, une sauvegarde au plus toutes les 10 minutes.
INTERVALLE_SAUVEGARDE = timedelta(minutes=10)


class SauvegardeAuFil:
    """Sauve, pendant une phase longue, les fiches que la phase a FINIES : un run
    tué (délai du lot, panne, fenêtre fermée) ne perd plus que les dernières
    minutes. Avant, l'étape n'écrivait qu'à la fin (2026-12-06 : Future, 2 112
    pages Genius lues en 4 h 40 puis Discogs à 71 %, coupé par le délai de
    6 h du lot — rien en base). La sauvegarde de fin d'étape repasse sur tout :
    celle-ci ne fait qu'avancer l'écriture."""

    def __init__(
        self,
        runtime: Runtime,
        artist: Artist,
        intervalle: timedelta | None = None,
        horloge: Callable[[], datetime] = datetime.now,
    ):
        self._runtime = runtime
        self._artist = artist
        self._intervalle = INTERVALLE_SAUVEGARDE if intervalle is None else intervalle
        self._horloge = horloge
        self._derniere = horloge()
        self._en_attente: dict[int, Track] = {}
        self.sauvees = 0

    def fiche_finie(self, t: Track) -> None:
        self._en_attente[id(t)] = t
        if self._horloge() - self._derniere >= self._intervalle:
            self.sauver()

    def rappel(
        self, fiches: list[Track], hooks: Hooks, phase: str
    ) -> Callable[[int, int, str], None]:
        """Le rappel de progression d'un lot qui traite `fiches` dans l'ordre et
        ne l'appelle qu'une fois la c-ième FINIE (`scrape_multiple_tracks`)."""

        def _rappel(c: int, tot: int, nom: str) -> None:
            hooks.progress(c, tot, nom, phase)
            if 0 < c <= len(fiches):
                self.fiche_finie(fiches[c - 1])

        return _rappel

    def sauver(self) -> None:
        fiches = list(self._en_attente.values())
        self._en_attente.clear()
        self._derniere = self._horloge()
        if not fiches:
            return
        ok = sum(_enregistrer(self._runtime, self._artist, t) for t in fiches)
        self.sauvees += ok
        logger.info(f"Sauvegarde au fil de l'eau : {ok} fiche(s) en base")


def _rejeu_si(depuis: datetime | None):
    """Le rejeu hors ligne du brut si `depuis` est donné, sinon rien."""
    if depuis is None:
        return nullcontext()
    from src.persistence import brut

    return brut.rejeu()


def pages_du_brut(tracks: list[Track], depuis: datetime, source: str) -> list[Track]:
    """Les fiches dont la page Genius est gardée dans le brut depuis `depuis`, et
    n'est pas une page de défi Cloudflare : le rejeu hors ligne ne relit qu'elles
    (une lecture plus ancienne serait datée d'aujourd'hui sans l'être)."""
    from src.persistence import brut
    from src.scrapers.crawl4ai_scraper_base import _marqueur_de_defi

    seuil = depuis.isoformat(timespec="seconds")
    gardees = []
    for t in tracks:
        if not t.genius_url:
            continue
        lus = brut.lectures(source, t.genius_url)
        lu = next((x for x in lus if not brut.bridee(x["statut"], x["corps"])), None)
        if not lu or str(lu["derniere_lecture"]) < seuil:
            continue
        html = lu["corps"].decode("utf-8", "replace")
        # Même juge que le crawl : un défi n'a pas le contenu attendu (« just a
        # moment » peut être dans des paroles).
        if "data-lyrics-container" not in html and _marqueur_de_defi(html):
            continue
        gardees.append(t)
    return gardees


def resume(bilan: BilanCredits, options: OptionsCredits, desactives: int = 0) -> str:
    msg = "Scraping terminé !\n\n"
    if bilan.genius:
        msg += "🎵 Crédits Genius:\n"
        msg += f"  - Réussis: {bilan.genius['success']}\n  - Échoués: {bilan.genius['failed']}\n"
        if bilan.genius_recents:
            msg += (
                f"  - Pages lues depuis moins de {RELECTURE_GENIUS.days} j, non relues: "
                f"{bilan.genius_recents}\n"
            )
        if bilan.genius_complets:
            msg += f"  - Pages aux crédits déjà en base, non relues: {bilan.genius_complets}\n"
        if bilan.genius.get("errors"):
            msg += f"  - Erreurs: {len(bilan.genius['errors'])}\n"
        if bilan.genius.get("api_remplaces"):
            msg += f"  - Crédits provisoires (API) remplacés: {bilan.genius['api_remplaces']}\n"
        if bilan.genius.get("api_ecarts"):
            titres = ", ".join(sorted(bilan.genius["api_ecarts"]))
            msg += (
                f"  - 🎫 Crédits que seule l'API donne, gardés, sur "
                f"{len(bilan.genius['api_ecarts'])} morceau(x) (détail au log) : {titres}\n"
            )
        msg += "\n"
    if bilan.albums is not None and bilan.albums.albums:
        a = bilan.albums
        msg += "🖼️ Crédits d'album Genius:\n"
        msg += (
            f"  - Albums lus : {a.lus} ({a.credits} crédit(s)) • sans crédit d'album : "
            f"{a.absents} • échecs : {a.echecs}\n"
            f"  - Déjà lus, non relus : {a.albums - a.a_lire}\n"
        )
        if a.quota:
            msg += "  - ⚠️ Quota de l'API Genius épuisé : le reste au prochain run\n"
        msg += "\n"
    if bilan.discogs:
        msg += "💿 Crédits Discogs:\n"
        msg += f"  - Réussis: {bilan.discogs['success']}\n  - Échoués: {bilan.discogs['failed']}\n"
        if bilan.discogs_ignores:
            msg += (
                f"  - Non redemandés : {bilan.discogs_ignores} (crédits déjà là, ou Discogs a "
                "répondu « rien » récemment — forcer pour tout relire)\n"
            )
        msg += "\n"
    if bilan.youtube:
        yt = bilan.youtube
        msg += "▶️ Crédits YouTube:\n"
        msg += f"  - Topic: {yt['topic']} • Clip: {yt['clip']}"
        msg += (
            f"\n  - Sélection: {yt.get('selection', '?')} morceaux, "
            f"{yt.get('avec_video', 0)} avec une vidéo, "
            f"{yt.get('descriptions', 0)} description(s) lue(s)\n\n"
        )
    if bilan.paroles:
        msg += "📝 Paroles:\n"
        msg += f"  - Réussis: {bilan.paroles['success']}\n  - Échoués: {bilan.paroles['failed']}\n"
        if bilan.paroles.get("instrumental"):
            msg += f"  - dont instrumentaux 🎹 : {bilan.paroles['instrumental']}\n"
        if bilan.paroles.get("non_transcrites"):
            msg += (
                f"  - dont pas encore transcrites 📭 : {bilan.paroles['non_transcrites']} "
                "(relues dans 30 j)\n"
            )
        if bilan.paroles.get("errors"):
            msg += f"  - Erreurs: {len(bilan.paroles['errors'])}\n"
    if bilan.sync and options.sync:
        s = bilan.sync
        msg += "\n⏱ Timestamps (synchro):\n"
        msg += (
            f"  - LRCLIB: {s['lrclib']} • YTM: {s['ytm']} • Deezer: {s['deezer']} "
            f"• Musixmatch: {s['musixmatch']}\n"
        )
        msg += f"  - Croisés (conf. 2): {s['cross']}\n"
        if s["review"]:
            msg += f"  - À vérifier (conf. 1): {s['review']}\n"
    if bilan.whosampled:
        w = bilan.whosampled
        msg += "\n🎼 Samples WhoSampled:\n"
        msg += (
            f"  - Pages lues: {w['pages']} (ID YouTube: {w['confirmes_youtube']} • "
            f"titre: {w['confirmes_titre']}) • samples posés: {w['samples_poses']}\n"
            f"  - Sans page: {w['sans_page']} • non confirmés: {w['non_confirmes']} • "
            f"échecs: {w['echecs']}\n"
        )
    if bilan.corrections:
        msg += (
            f"\n⚡ {len(bilan.corrections)} correction(s) automatique(s) (LRC d'une autre fiche) "
            "— détail et « ↩ Rétablir » dans « À trancher »"
        )
    if desactives:
        msg += f"\n⚠️ {desactives} morceaux désactivés ignorés"
    if not bilan.complete:
        msg += f"\n\n⚠️ Run INCOMPLET : {bilan.motif}"
    if bilan.erreurs:
        msg += f"\n⚠️ Erreurs : {', '.join(bilan.erreurs[:8])}"
    return msg
