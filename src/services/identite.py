"""Étape « Identité » : relier chaque fiche aux enregistrements des plateformes.

WIP § Étape Identité (2026-09-27) — l'ID Spotify d'une fiche était posé par
sept chemins répartis dans trois runs, chacun avec ce qu'il savait au moment où
il tournait : le résultat dépendait de l'ORDRE des runs. Cette étape appelle
les fonctions EXISTANTES dans l'ordre de la force de la preuve, et rien d'autre
— aucun gate, oracle ni seuil n'est neuf ici (plan `plan_etape_identite.md`).

    1a artiste Deezer      (oracle `deezer_identite`)
    1b MusicBrainz+Discogs (formations et alias PROPOSÉS, identité Discogs)
    2a catalogue Deezer    (écarts : liens prouvés écrits, le reste « à trancher »)
    2e hors plateformes    (parutions MusicBrainz et Discogs des profils de
       l'artiste : ses disques absents de Genius et de Deezer ; après 1b, avant
       3a, qui cherche les ID des fiches créées) — 2026-12-19
    3a Deezer par morceau  (provider ; B0 : la piste liée se lit par son id)
    1c artiste Spotify     (vote sur les IDs des non-feats — Kworb en a besoin)
    2c catalogue Kworb     (le vrai catalogue Spotify de l'artiste, ID compris ;
       déménagé du run Streams le 2026-09-28, qui ne fait plus que compter)
    2d Spotify par la parution (album par MusicBrainz, garde Deezer ; ID par la
       PLACE sur l'album, gate `valider_identite`) — 2026-10-15
    3b Spotify par morceau (scraper, gate `valider_identite`, pour ce que
       Kworb n'a pas relié) — APRÈS 3a, pour qu'une durée INDÉPENDANTE existe au
       moment du jugement (73 variantes avaient hérité de l'ID de l'original
       quand la durée « suivait » l'ID)
    2b nature des disques  (catalogue > hits de 3a > recherche d'album)

Une panne d'une couche rend le run INCOMPLET mais n'empêche pas les suivantes ;
une ambiguïté (homonyme Deezer) est un résultat complet, « à trancher ».
`force` élargit la SÉLECTION (redemander), jamais ne passe `force_update` aux
providers : chez eux il court-circuite les contrôles de cohérence, et une MàJ
forcée redemande, elle ne vide pas (décision 2026-09-27).

Sans GUI ni tkinter (test structurel) ; `__init__` du package reste vide.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from src.models import Artist, Track
from src.observability import source_usage
from src.observability.registry import Flow
from src.services.runtime import (
    Bilan,
    Hooks,
    Manque,
    Runtime,
    selection_morceaux,
)
from src.utils.logger import etape_de_flux, get_logger
from src.utils.peremption import constat_perime
from src.utils.spotify_identity import DUREES_INDEPENDANTES

logger = get_logger(__name__)


@dataclass(frozen=True)
class OptionsIdentite:
    """Une case par couche (CLI : `--no-x`). `force` : redemander aussi ce qui
    est déjà relié ou daté. Forçages d'artiste : homonyme tranché à la main."""

    deezer: bool = True  # 1a + 2a
    musicbrainz: bool = True  # 1b
    par_morceau: bool = True  # 3a + 3b
    spotify_artiste: bool = True  # 1c
    kworb: bool = True  # 2c
    apple: bool = True  # 3c
    parutions_spotify: bool = True  # 2d
    isrc: bool = True  # 3d
    nature_disques: bool = True  # 2b
    hors_plateformes: bool = True  # 2e
    force: bool = False
    deezer_id: int | None = None
    spotify_id: str | None = None
    #: Passes PAR MORCEAU (3a, 3b) restreintes à ces fiches (`identite --fiches`) ;
    #: les couches d'artiste tournent quand même.
    track_ids: frozenset[int] | None = None
    #: Passes par morceau ouvertes aussi aux fiches désactivées (option de run
    #: « Titres désactivés », `--inclure-desactives`, 2026-11-22).
    inclure_desactives: bool = False
    #: Les « pas sur Deezer / Spotify / Apple » datés sont redemandés quel que
    #: soit leur âge, sans relire ce qui est relié (option de run « ignorer les
    #: délais », `--sans-delais`, 2026-11-22 ; ce n'est pas `force`).
    sans_delais: bool = False


@dataclass
class PropositionsIdentite:
    """Ce que MusicBrainz + Discogs proposent (rien n'est confirmé ici)."""

    formations: int = 0
    alias: int = 0
    infos: int = 0
    identite_mb: str = ""
    identite_discogs: str = ""
    #: Identité Discogs NON vérifiée (provisoire, ambiguë, inconnue) : le
    #: rattrapage de fin de cycle la retente quand des disques ont été lus.
    discogs_a_revoir: bool = True


@dataclass
class CatalogueDeezer:
    deezer_id: int | None = None
    ecarts: object = None  # BilanEcarts
    motif: str = ""
    #: Panne (Deezer injoignable, détection interrompue) — pas une ambiguïté.
    panne: bool = False
    #: Constat « pas sur Deezer » : tous les profils au nom exact refusés.
    absent: bool = False


@dataclass
class BilanIdentite(Bilan):
    #: Une ligne par source d'artiste : forcée · mémorisée · votée · provisoire ·
    #: ambiguë · panne · non lancée (+ détail).
    artistes: dict[str, str] = field(default_factory=dict)
    propositions: PropositionsIdentite | None = None
    catalogue: CatalogueDeezer | None = None
    deezer_morceaux: int = 0
    spotify_morceaux: int = 0
    #: IDs Spotify posés au passage 3b sans AUCUNE durée indépendante sur la
    #: fiche — la contre-vérification (③) les rejugera quand une arrivera.
    spotify_sans_duree: int = 0
    kworb_ids: int = 0
    kworb_editions: int = 0
    #: 3c : ID Apple Music proposés par Genius, vérifiés / démentis par iTunes.
    apple_ids: int = 0
    apple_dementis: int = 0
    #: 3c code-barres : albums Apple rattachés aux parutions, ID proposés.
    apple_parutions: object = None  # apple_parutions.BilanApple
    #: 2d : album Spotify par MusicBrainz, ID des pistes par la place.
    spotify_parutions: object = None  # spotify_parutions.BilanSpotifyParutions
    #: 3d : ID Spotify tirés de l'ISRC (ReccoBeats), gate d'identité passé.
    isrc_spotify: int = 0
    #: 2e : fiches créées depuis MusicBrainz et Discogs.
    hors_plateformes: object = None  # parutions_hors_plateformes.BilanHorsPlateformes
    types_albums: int = 0
    albums_ignores: list[str] = field(default_factory=list)
    avant: dict[str, int] = field(default_factory=dict)
    apres: dict[str, int] = field(default_factory=dict)


def compter_ids(tracks: Iterable[Track], albums: Iterable[dict] = ()) -> dict[str, int]:
    """La mesure avant/après d'un run — ce qu'exige la suite (②)."""
    tracks = list(tracks)
    return {
        "fiches": len(tracks),
        "deezer_id": sum(1 for t in tracks if t.deezer_id),
        "isrc": sum(1 for t in tracks if t.isrc),
        "spotify_id": sum(1 for t in tracks if t.spotify_id),
        "duration": sum(1 for t in tracks if t.duration),
        # Un disque par PROJET : `get_albums_for_artist` le rend sous chacun
        # de ses titres d'édition (e68).
        "record_type": len(
            {a.get("projet_id") or a.get("title") for a in albums if a.get("record_type")}
        ),
    }


# ── 1a + 2a : Deezer (artiste puis catalogue) ─────────────────────────────────


def catalogue_deezer(
    runtime: Runtime, artist: Artist, hooks: Hooks, *, force_id: int | None = None
) -> CatalogueDeezer:
    """Artiste Deezer (oracle) puis lecture du catalogue : les liens PROUVÉS
    sont écrits, le reste devient signalement « À trancher ». Une ambiguïté
    d'homonyme passe par `hooks.confirmer_ecarts` (GUI : la fenêtre des écarts,
    seule à savoir choisir l'artiste). Ne lève pas : une panne est DITE."""
    from src.concurrency import async_loop
    from src.services import deezer_identite, ecarts_deezer

    res = CatalogueDeezer()
    enricher = runtime.data_enricher
    if enricher is None or getattr(enricher, "deezer_client", None) is None:
        res.motif, res.panne = "client Deezer indisponible", True
        return res
    try:
        res.deezer_id = async_loop.run_sync(
            deezer_identite.resoudre_async(
                enricher.deezer_client,
                enricher.http,
                runtime.data_manager,
                artist,
                force_id=force_id,
            )
        )
    except deezer_identite.ArtistePasSurDeezer as e:
        # Tous les profils au nom exact refusés à la main : un CONSTAT, ni
        # ambiguïté ni panne — l'étape continue sans Deezer (2026-11-14).
        res.absent = True
        res.motif = (
            "pas sur Deezer (profils refusés : "
            + ", ".join(str(i) for i in sorted(e.refuses))
            + ")"
        )
        # Les écarts lus sur le profil refusé partent avec lui : une détection
        # VIDE et complète remplace les signalements Deezer (La Confrérie,
        # 2026-11-18 : 15 « disques absents » restés au panneau après le refus).
        ecarts_deezer.enregistrer_signalements(
            runtime.data_manager, artist, ecarts_deezer.BilanEcarts(complete=True)
        )
        return res
    except deezer_identite.ArtisteDeezerAmbigu as e:
        res.motif = "artiste Deezer ambigu — à choisir dans la fenêtre « Écarts Deezer »"
        res.ecarts = ecarts_deezer.BilanEcarts(complete=False, motif=res.motif)
        res.ecarts.ambigu = e.candidats
        hooks.confirmer_ecarts(res.ecarts)
        return res
    except Exception as e:  # noqa: BLE001 — source dite, jamais bloquante
        logger.exception("Identité Deezer impossible")
        res.motif, res.panne = f"Deezer injoignable ({e})", True
        return res
    try:
        res.ecarts = ecarts_deezer.detecter(
            runtime,
            artist,
            deezer_id=res.deezer_id,
            should_stop=hooks.should_stop,
            genius_api=runtime.genius_api,
        )
    except Exception as e:  # noqa: BLE001 — idem
        logger.exception("Détection des écarts Deezer échouée")
        res.motif, res.panne = f"Deezer : {e}", True
        return res
    if not res.ecarts.complete:
        res.panne = True
    # Les liens PROUVÉS s'écrivent sans confirmation (décision 2026-09-22) —
    # AVANT les signalements : un lien écrit n'est pas un cas à trancher.
    ecarts_deezer.rattacher_liens_confirmes(
        runtime.data_manager, artist, res.ecarts, should_stop=hooks.should_stop
    )
    ecarts_deezer.enregistrer_signalements(runtime.data_manager, artist, res.ecarts)
    ecarts_deezer.relire_contributeurs(runtime.data_manager, artist)
    if res.ecarts.ecarts:
        hooks.confirmer_ecarts(res.ecarts)
    return res


# ── 1b : MusicBrainz + Discogs ───────────────────────────────────────────────

_LIBELLES_DISCOGS = {
    "forcee": "forcée",
    "memorisee": "mémorisée",
    "disques": "par les disques",
    "musicbrainz": "lien MusicBrainz, à confirmer par les disques",
    "contredite": "CONTREDITE — MusicBrainz et les disques divergent (à trancher)",
    "annuaire": "provisoire, annuaire",
    "ambigu": "ambiguë",
}


def proposer_formations(runtime: Runtime, artist: Artist) -> PropositionsIdentite:
    """Formations ET alias PROPOSÉS (jamais confirmés) par MusicBrainz + Discogs
    — sync, bloquant (appeler hors de la boucle). Une saturation MusicBrainz
    est une PANNE (lève RuntimeError), pas « aucun alias »."""
    from src.utils.formations import chercher_formations, liens_a_proposer

    dm = runtime.data_manager
    rapport = chercher_formations(artist, dm)
    if rapport.panne_mb:
        raise RuntimeError(rapport.panne_mb)
    proposes, infos = liens_a_proposer(rapport, artist.name)
    res = PropositionsIdentite(
        formations=dm.propose_artist_relations(
            artist.id, [r for r in proposes if r.kind != "alias"]
        ),
        alias=dm.propose_artist_relations(artist.id, [r for r in proposes if r.kind == "alias"]),
        infos=dm.propose_artist_relations(artist.id, infos, "info"),
    )
    res.identite_mb = (
        f"MusicBrainz : {rapport.identite_mb or rapport.mbid}"
        if rapport.mbid
        else "MusicBrainz : artiste non résolu (rien proposé)"
    )
    idd = rapport.identite_discogs
    if idd is not None and idd.origine != "inconnu":
        libelle = _LIBELLES_DISCOGS.get(idd.origine, idd.origine)
        if idd.origine in ("disques", "musicbrainz", "annuaire", "ambigu") and idd.detail:
            libelle += f" ({idd.detail})"
        res.identite_discogs = f"Discogs : {libelle}"
    res.discogs_a_revoir = idd is None or idd.origine not in ("forcee", "memorisee", "disques")
    if idd is not None and idd.origine != "inconnu":
        _signaler_contradiction(dm, artist, idd)
    lire_les_membres_des_formations(dm, artist)
    return res


def lire_les_membres_des_formations(dm, artist: Artist, mb=None, discogs=None) -> list[str]:
    """Lit (réseau) la fiche MusicBrainz et la page Discogs des formations de
    l'artiste qui ne sont pas encore dans le brut : leur nombre de membres
    sert la règle « 2 membres ⇒ groupe » (`formations_membres`, 2026-11-13).
    Les sources se trouvent par la fiche du membre, que `chercher_formations`
    vient de lire. Rien n'est écrit en base."""
    from src.utils import formations_membres as fm

    noms = [
        r.related_name
        for r in dm.get_artist_relations(artist.id, status=None)
        if r.kind == "member_of" and r.status in ("confirmed", "proposed")
    ]
    if not noms:
        return []
    if mb is None:
        from src.api.musicbrainz_api import MusicBrainzAPI

        mb = MusicBrainzAPI()
    if discogs is None:
        from src.api.discogs_api import DiscogsClient, token_discogs

        discogs = DiscogsClient(token_discogs())
    lues = fm.lire_les_fiches(noms, fm.index_du_brut(), mb, discogs)
    if lues:
        logger.info(f"👥 Membres lus pour {len(lues)} formation(s) : {', '.join(lues)}")
    return lues


def _signaler_contradiction(dm, artist: Artist, idd) -> None:
    """Garde-fou de l'identité MusicBrainz : une contradiction des disques est
    un cas « À trancher » (remplacé à chaque résolution, donc effacé dès que
    l'identité est tranchée ou confirmée)."""
    from src.services import revue

    cas = []
    if idd.origine == "contredite":
        cas.append(
            revue.cas_de_run(
                "discogs_contredit",
                None,
                f"Identité Discogs de {artist.name}",
                f"MusicBrainz lie la page Discogs {idd.selon_musicbrainz}, les disques "
                f"élisent {idd.selon_disques} — laquelle est « {artist.name} » ?",
                {"musicbrainz": idd.selon_musicbrainz, "disques": idd.selon_disques},
            )
        )
    dm.remplacer_signalements(artist.id, "discogs_contredit", cas)


def rattraper_discogs(runtime: Runtime, artist: Artist) -> PropositionsIdentite | None:
    """Fin de cycle : l'identité Discogs vote sur les `tracks.discogs_id`, posés
    par C&P et Enrich — APRÈS Identité. Sur un artiste neuf elle n'avait donc
    rien ; on la retente UNE fois, seulement si elle n'est pas mémorisée ET que
    des disques non-feat existent désormais (sinon rien de neuf à voter).
    Même fonction que la couche 1b, aucune copie."""
    if artist.discogs_id:
        return None
    tracks = runtime.data_manager.get_artist_tracks(artist.id)
    if not any(t.discogs_id and not t.is_featuring for t in tracks):
        return None
    logger.info(f"🔁 Identité Discogs retentée en fin de cycle pour {artist.name}")
    return proposer_formations(runtime, artist)


# ── 3a / 3b : par morceau ────────────────────────────────────────────────────


def _passage(runtime, artist, tracks, source: str, hooks: Hooks, tache: str):
    """UN provider sur une sélection, par le pipeline d'enrichissement (teardown
    et gardes réutilisés tels quels) — sources EXPLICITES, donc le passage
    Deezer n'embarque pas le scrape Spotify, qu'il précède exprès."""
    from src.services import enrichissement

    options = enrichissement.OptionsEnrich(sources=(source,))
    return enrichissement.run(runtime, artist, tracks, options, hooks, tache=tache)


def completer_hors_plateformes(
    runtime: Runtime, artist: Artist, options: OptionsIdentite, hooks: Hooks, ecarts=None
):
    """2e — les disques que ni Genius ni Deezer n'ont. None si rien n'est à lire :
    artiste sans page Genius (sa discographie le fait), run ciblé sur des
    fiches, profils inconnus, lecture encore fraîche."""
    from src.services import parutions_hors_plateformes
    from src.services.discographie import clients_hors_plateformes
    from src.utils import lectures_hors_plateformes as lectures

    if not artist.genius_id or options.track_ids is not None:
        return None
    if not (artist.discogs_id or artist.spotify_id):
        return None
    if not (options.force or options.sans_delais or lectures.a_relire(artist.name)):
        return None
    hooks.progress(0, 1, "Disques absents des plateformes", "MusicBrainz et Discogs")
    musicbrainz, discogs = clients_hors_plateformes(artist)
    res = parutions_hors_plateformes.completer(
        runtime.data_manager,
        artist,
        musicbrainz=musicbrainz,
        discogs=discogs,
        titres_supprimes=runtime.deleted.load_tous_les_titres(artist.name),
        ecarts_deezer=ecarts,
        should_stop=hooks.should_stop,
    )
    if not res.erreurs and not hooks.should_stop():
        lectures.noter(artist.name)
    return res


def _recharger(runtime: Runtime, artist: Artist) -> None:
    artist.tracks = runtime.data_manager.discographie_reunie(artist)


# ── Orchestration ────────────────────────────────────────────────────────────


def _selection(
    runtime: Runtime, artist: Artist, options: OptionsIdentite, kinds: tuple[Manque, ...] = ()
) -> list:
    """La sélection d'une passe par morceau, aux options de run de l'étape."""
    return selection_morceaux(
        runtime,
        artist,
        manquants=kinds,
        track_ids=options.track_ids,
        inclure_desactives=options.inclure_desactives,
        sans_delais=options.sans_delais,
    )


@etape_de_flux("Identité")
def run(runtime: Runtime, artist: Artist, options: OptionsIdentite, hooks: Hooks) -> BilanIdentite:
    """Les couches dans l'ordre de la preuve. Sync : appelée depuis le fil du
    worker ou de la CLI, jamais depuis la boucle asyncio."""
    dm = runtime.data_manager
    bilan = BilanIdentite()
    bilan.avant = compter_ids(artist.tracks, dm.get_albums_for_artist(artist.id))

    def panne(couche: str, motif: str) -> None:
        bilan.erreurs.append(f"{couche} : {motif}")
        bilan.complete = False
        if not bilan.motif:
            bilan.motif = f"{couche} en panne"

    arrete: list[str] = []

    def arret(avant: str) -> bool:
        # Le PREMIER arrêt fait foi : le motif nomme la couche non lancée.
        if not arrete and hooks.should_stop():
            arrete.append(avant)
            bilan.interrompu(f"arrêt demandé avant {avant}")
        return bool(arrete)

    # 1a + 2a — Deezer
    if options.deezer and not arret("Deezer"):
        hooks.progress(0, 1, "Artiste et catalogue", "Deezer")
        bilan.catalogue = catalogue_deezer(runtime, artist, hooks, force_id=options.deezer_id)
        c = bilan.catalogue
        if c.panne:
            bilan.artistes["deezer"] = f"panne — {c.motif}"
            panne("Deezer", c.motif)
        elif c.absent:
            bilan.artistes["deezer"] = c.motif
        elif c.deezer_id is None:
            bilan.artistes["deezer"] = f"ambiguë — {c.motif}"
        else:
            bilan.artistes["deezer"] = (
                f"{'forcée' if options.deezer_id else 'résolue'} ({c.deezer_id})"
            )
        _recharger(runtime, artist)

    # 1b — MusicBrainz + Discogs
    if options.musicbrainz and not arret("MusicBrainz"):
        hooks.progress(0, 1, "Formations et alias", "MusicBrainz")
        try:
            bilan.propositions = proposer_formations(runtime, artist)
            bilan.artistes["musicbrainz"] = bilan.propositions.identite_mb
            if bilan.propositions.identite_discogs:
                bilan.artistes["discogs"] = bilan.propositions.identite_discogs
        except Exception as e:  # noqa: BLE001 — une couche en panne n'arrête pas les suivantes
            logger.exception("Identité (MusicBrainz) : échec")
            bilan.artistes["musicbrainz"] = f"panne — {e}"
            panne("MusicBrainz", str(e))

    # 2e — parutions hors plateformes (après 1b, qui pose l'identité Discogs)
    if options.hors_plateformes and not arret("parutions hors plateformes"):
        try:
            hors = completer_hors_plateformes(
                runtime, artist, options, hooks, getattr(bilan.catalogue, "ecarts", None)
            )
            bilan.hors_plateformes = hors
            if hors is not None and hors.erreurs:
                panne("parutions hors plateformes", " ; ".join(hors.erreurs))
            if hors is not None:
                _recharger(runtime, artist)
        except Exception as e:  # noqa: BLE001 — une couche en panne n'arrête pas les suivantes
            logger.exception("Identité (hors plateformes) : échec")
            panne("parutions hors plateformes", str(e))

    # 3a — Deezer par morceau (APRÈS le catalogue : ce qu'il a relié sort de la sélection)
    hits_albums: dict[int, int] = {}
    if options.par_morceau and options.deezer and not arret("Deezer par morceau"):
        kinds = () if options.force else (Manque.IDENTITE_DEEZER,)
        tracks = _selection(runtime, artist, options, kinds)
        if tracks:
            b = _passage(runtime, artist, tracks, "deezer", hooks, "Deezer par morceau")
            bilan.deezer_morceaux = b.traites
            if not b.complete:
                panne("Deezer par morceau", b.motif)
            # Les hits d'album du provider sont TRANSITOIRES : gardés pour 2b.
            hits_albums = {t.id: t._deezer_album_id for t in tracks if t._deezer_album_id}
        _recharger(runtime, artist)

    # 3c (code-barres, 2026-10-15) — l'album Apple de chaque parution Deezer
    # lue au 2a, par son UPC ; la piste à la même place PROPOSE son ID, que la
    # vérification 3c ci-dessous juge dans le même run.
    albums_deezer = getattr(getattr(bilan.catalogue, "ecarts", None), "albums", None) or []
    if options.apple and albums_deezer and not arret("Apple Music (code-barres)"):
        from src.services.apple_parutions import rattacher_parutions_apple

        hooks.progress(0, 1, "Albums par code-barres", "Apple Music")
        try:
            bilan.apple_parutions = rattacher_parutions_apple(
                dm,
                artist,
                albums_deezer,
                force=options.force,
                sans_delais=options.sans_delais,
                should_stop=hooks.should_stop,
            )
        except Exception as e:  # noqa: BLE001 — une couche en panne n'arrête pas les suivantes
            logger.exception("Identité (Apple par code-barres) : échec")
            panne("Apple Music (code-barres)", str(e))
        _recharger(runtime, artist)

    # 3c — Apple Music (lot B6) : les ID que Genius PROPOSE, vérifiés par
    # iTunes ; AVANT 3b, leur durée est indépendante de l'ID Spotify.
    if options.apple and not arret("Apple Music"):
        hooks.progress(0, 1, "ID proposés par Genius", "Apple Music")
        try:
            bilan.apple_ids, bilan.apple_dementis = verifier_apple_music(
                runtime, artist, force=options.force, sans_delais=options.sans_delais
            )
        except Exception as e:  # noqa: BLE001 — une couche en panne n'arrête pas les suivantes
            logger.exception("Identité (Apple Music) : échec")
            bilan.artistes["apple_music"] = f"panne — {e}"
            panne("Apple Music", str(e))
        _recharger(runtime, artist)

    # 3d — ISRC → Spotify (lot B2) : l'ISRC (Deezer, vérifié) désigne
    # l'ENREGISTREMENT ; ReccoBeats en connaît les pressings Spotify. Avant le
    # scraper, qui ne cherchera plus que le reste.
    if options.isrc and not arret("ISRC → Spotify"):
        hooks.progress(0, 1, "ID Spotify par l'ISRC", "ReccoBeats")
        try:
            bilan.isrc_spotify = relier_par_isrc(runtime, artist)
        except Exception as e:  # noqa: BLE001 — une couche en panne n'arrête pas les suivantes
            logger.exception("Identité (ISRC → Spotify) : échec")
            bilan.artistes["isrc"] = f"panne — {e}"
            panne("ISRC → Spotify", str(e))
        _recharger(runtime, artist)

    # 1c — artiste Spotify (avant Kworb, qui en a besoin pour trouver la page)
    if options.spotify_artiste and not arret("artiste Spotify"):
        bilan.artistes["spotify"] = _artiste_spotify(runtime, artist, options, hooks)
        if bilan.artistes["spotify"].startswith("panne"):
            panne("artiste Spotify", bilan.artistes["spotify"])

    # 2c — catalogue Spotify via Kworb (② 2026-09-28) : la page Kworb est le
    # vrai catalogue de l'artiste, ID compris ; APRÈS 3a (durée Deezer connue
    # au jugement) et AVANT le scraper, qui ne cherche plus que le reste.
    if options.kworb and not arret("Kworb"):
        hooks.progress(0, 1, "Catalogue Spotify", "Kworb")
        try:
            from src.utils.update_kworb import relier_ids_kworb

            k = relier_ids_kworb(artist, runtime.data_manager)
            bilan.kworb_ids, bilan.kworb_editions = k["ids_poses"], k["editions"]
            if not k["page"]:
                bilan.artistes["kworb"] = (
                    "aucune page validée — artiste absent de Kworb (sous son seuil), "
                    "page d'un homonyme, ou ID Spotify d'artiste inconnu"
                )
        except Exception as e:  # noqa: BLE001 — une couche en panne n'arrête pas les suivantes
            logger.exception("Identité (Kworb) : échec")
            bilan.artistes["kworb"] = f"panne — {e}"
            panne("Kworb", str(e))
        _recharger(runtime, artist)

    # 2d — Spotify par la PARUTION (2026-10-15) : l'album Spotify de l'édition
    # par MusicBrainz (garde : lien Deezer = notre album), puis l'ID de chaque
    # piste par sa PLACE, jugé par le gate — AVANT le scraper par titre, qui ne
    # cherche plus que le reste.
    if options.parutions_spotify and albums_deezer and not arret("Spotify par la parution"):
        from src.services.spotify_parutions import relier_par_parution

        hooks.progress(0, 1, "Albums par code-barres", "Spotify (MusicBrainz)")
        try:
            bilan.spotify_parutions = relier_par_parution(
                dm,
                artist,
                albums_deezer,
                force=options.force,
                sans_delais=options.sans_delais,
                should_stop=hooks.should_stop,
            )
        except Exception as e:  # noqa: BLE001 — une couche en panne n'arrête pas les suivantes
            logger.exception("Identité (Spotify par la parution) : échec")
            panne("Spotify par la parution", str(e))
        _recharger(runtime, artist)

    # 3b — Spotify par morceau (APRÈS 3a : une durée indépendante existe)
    if options.par_morceau and not arret("Spotify par morceau"):
        kinds = (Manque.IDENTITE_SPOTIFY_FORCE,) if options.force else (Manque.IDENTITE_SPOTIFY,)
        tracks = _selection(runtime, artist, options, kinds)
        sans_duree = {
            t.id for t in tracks if not (set(t.durations_observees) & set(DUREES_INDEPENDANTES))
        }
        if tracks:
            b = _passage(runtime, artist, tracks, "spotify_id", hooks, "Spotify par morceau")
            bilan.spotify_morceaux = b.traites
            if not b.complete:
                panne("Spotify par morceau", b.motif)
        # Une fiche qui a son ID (ou un « pas sur Spotify » récent) ne cherche
        # plus : l'échec d'une recherche d'avant n'a plus d'objet (6 fiches de
        # Kaaris, coupure du 2026-11-07, restées « en échec » à vie).
        choisies = {t.id for t in tracks}
        for t in _selection(runtime, artist, options):
            if t.id not in choisies:
                source_usage.sans_besoin("spotify_embed", t.id, flux=(Flow.IDENTITY,))
        _recharger(runtime, artist)
        bilan.spotify_sans_duree = sum(
            1 for t in artist.tracks if t.id in sans_duree and t.spotify_id
        )

    # 2b — nature des disques
    if options.nature_disques and options.deezer and not arret("nature des disques"):
        _nature_des_disques(runtime, artist, options, bilan, hits_albums)

    # Les parutions posées par l'identité (Apple, Spotify, codes-barres)
    # rejoignent leur projet (e67).
    from src.services.discographie import regrouper_projets

    regrouper_projets(dm, artist)
    _recharger(runtime, artist)
    bilan.apres = compter_ids(artist.tracks, dm.get_albums_for_artist(artist.id))
    return bilan


def verifier_apple_music(
    runtime, artist: Artist, *, force: bool = False, sans_delais: bool = False, client=None
):
    """3c — `(retenus, démentis)`. Les `apple_music_id` que Genius a DÉCLARÉS
    passent le contrôle d'identité (`apple_identity.fiche_concorde`) sur la
    fiche iTunes, lue par lots de 150 ; seul un ID qui concorde est écrit, avec
    sa durée (`apple_music`). Chaque RÉPONSE date la vérification — un ID absent
    de toutes les boutiques ou démenti n'est plus redemandé (sauf `force`) ; une
    panne du lookup lève et ne date rien."""
    from src.api.itunes_api import ITunesAPI
    from src.utils.apple_identity import (
        CHAMP_APPLE_PROPOSE,
        SOURCE_APPLE,
        duree_de,
        fiche_concorde,
        parution_de,
    )
    from src.utils.corrections_fiches import apple_refuses

    dm = runtime.data_manager
    obs = dm.get_artist_observations(artist.id)
    proposes: dict[int, str] = {}
    for t in artist.tracks:
        # Un « pas sur Apple » daté EXPIRE (30 j sortie récente, 180 j sinon).
        if t.apple_music_id or (
            not force
            and not constat_perime(t.apple_music_checked_at, t.release_date, sans_delai=sans_delais)
        ):
            continue
        for o in obs.get(t.id, []):
            if o.field == CHAMP_APPLE_PROPOSE and o.value:
                proposes[t.id] = str(o.value)
    # Les ID DÉJÀ vérifiés sans parution iTunes (posés avant 2026-10-14) : leur
    # fiche porte la place de la piste. Relus dans le même lot, l'ID n'est pas
    # rejugé — seule la parution est versée.
    avec_parution = dm.track_ids_avec_parution(artist.id, SOURCE_APPLE)
    a_completer = {
        t.id: t.apple_music_id
        for t in artist.tracks
        if t.apple_music_id and t.id not in avec_parution
    }
    if not proposes and not a_completer:
        return 0, 0
    fiches = (client or ITunesAPI()).lookup(set(proposes.values()) | set(a_completer.values()))
    par_id = {t.id: t for t in artist.tracks}
    for tid, am in a_completer.items():
        parution = parution_de(par_id[tid], fiches.get(am))
        if parution is not None:
            dm.record_release_observations(tid, [parution])
    if not proposes:
        return 0, 0
    # Un identifiant de boutique désigne UN enregistrement publié (2026-10-10,
    # Booba : la page de « Cavaliero (Feat. Koba LaD) », première version
    # jamais sortie, déclarait l'ID du « CAVALIERO » sorti — et la fiche iTunes
    # concorde, le « feat. » retiré). Jamais à une fiche INÉDITE ; jamais s'il
    # est déjà porté par une autre fiche de l'artiste ; proposé par plusieurs
    # fiches publiées, à aucune (rien ne départage, rien n'est daté).
    portes = {t.apple_music_id: t.id for t in artist.tracks if t.apple_music_id}
    publies = [tid for tid in proposes if par_id[tid].unreleased != 1]
    demandes: dict[str, int] = {}
    for tid in publies:
        demandes[proposes[tid]] = demandes.get(proposes[tid], 0) + 1
    retenus = dementis = 0
    for tid, am in proposes.items():
        track = par_id[tid]
        if track.unreleased == 1:
            dementis += 1
            dm.record_apple_music(tid, None)
            logger.info(f"Apple Music {am} refusé pour « {track.title} » : fiche inédite")
            continue
        if am in portes and portes[am] != tid:
            dementis += 1
            dm.record_apple_music(tid, None)
            logger.info(f"Apple Music {am} refusé pour « {track.title} » : déjà porté")
            continue
        if demandes.get(am, 0) > 1:
            logger.info(
                f"Apple Music {am} proposé par plusieurs fiches : « {track.title} » laissée"
            )
            continue
        # Un ID retiré à la main ou par une règle se REFUSE (nature `id_apple`) :
        # la fiche iTunes concorderait encore, la date de vérification expire.
        if am in apple_refuses(track):
            dementis += 1
            dm.record_apple_music(tid, None)
            logger.info(f"Apple Music {am} refusé pour « {track.title} » : refus mémorisé")
            continue
        ok, motif = fiche_concorde(track, fiches.get(am))
        if ok:
            retenus += 1
            dm.record_apple_music(tid, am)
            duree = duree_de(fiches[am])
            if duree:
                dm.record_duration_observation(tid, duree, SOURCE_APPLE)
            # La parution et la PLACE de la piste (2026-10-14) : seconde source
            # de numéros fiable, après Deezer.
            parution = parution_de(track, fiches[am])
            if parution is not None:
                dm.record_release_observations(tid, [parution])
            if fiches[am].get("trackExplicitness") == "cleaned":
                logger.info(f"Apple Music {am} : édition CLEAN de « {track.title} »")
        else:
            dementis += 1
            dm.record_apple_music(tid, None)
            logger.info(f"Apple Music {am} refusé pour « {track.title} » : {motif}")
    return retenus, dementis


def relier_par_isrc(runtime, artist: Artist, *, client=None, lire_identite=None) -> int:
    """3d — les fiches à ISRC sans ID Spotify reçoivent l'ID que ReccoBeats
    associe à cet ISRC, s'il passe le gate d'identité (artiste, durée, titre).
    Mesuré le 2026-09-29 : 294 fiches concernées, 94 résolues par le seul cache
    ReccoBeats, 93 validées. Rend le nombre d'ID posés."""
    from src.utils.spotify_identity import SOURCE_ISRC, valider_par_isrc

    fiches = [t for t in artist.tracks if t.isrc and not t.spotify_id]
    if not fiches:
        return 0
    if client is None:
        from src.api.reccobeats_api import ReccoBeatsIntegratedClient

        client = ReccoBeatsIntegratedClient()
    par_isrc = client.spotify_ids_par_isrc({t.isrc for t in fiches})
    poses = 0
    for t in fiches:
        for sid in par_isrc.get(t.isrc.upper(), []):
            with source_usage.track_scope(t.id):
                concorde = valider_par_isrc(t, sid, lire_identite=lire_identite)
            if concorde:
                if runtime.data_manager.update_track_spotify_id(t.id, sid, source=SOURCE_ISRC):
                    t.spotify_id = sid
                    poses += 1
                break
    logger.info(f"🔑 ISRC → Spotify : {poses} ID posé(s) sur {len(fiches)} fiche(s) à ISRC")
    if getattr(client, "lots_en_panne", 0):
        # Ce que le cache savait est posé ; le reste attend une réponse.
        raise RuntimeError(
            f"ReccoBeats : {client.lots_en_panne} lot(s) d'ISRC sans réponse "
            f"({poses} ID posé(s) depuis le cache)"
        )
    return poses


def _artiste_spotify(runtime, artist, options: OptionsIdentite, hooks: Hooks) -> str:
    """Forcé > mémorisé > vote (`update_kworb._vote_artist_spotify_id`, Playwright
    SYNC : sur le fil appelant, jamais dans la boucle)."""
    dm = runtime.data_manager
    if options.spotify_id:
        dm.update_artist_spotify_id(artist.id, options.spotify_id)
        artist.spotify_id = options.spotify_id
        return f"forcée ({options.spotify_id})"
    from src.utils.corrections_fiches import profils_spotify_refuses

    if artist.spotify_id and artist.spotify_id in profils_spotify_refuses(artist.name):
        # Refus importé d'une autre base, ou posé sans le script : le profil
        # mémorisé est un homonyme, il part avant le vote (2026-11-16).
        dm.retirer_profil_spotify(artist.id, artist.spotify_id)
        artist.spotify_id = None
    if artist.spotify_id and not options.force:
        return f"mémorisée ({artist.spotify_id})"
    hooks.progress(0, 1, "Artiste", "Spotify")
    from src.utils.update_kworb import _vote_artist_spotify_id

    comment: dict = {}
    try:
        vote = _vote_artist_spotify_id(artist, dm, detail=comment)
    except Exception as e:  # noqa: BLE001 — une couche en panne n'arrête pas les suivantes
        logger.exception("Identité (artiste Spotify) : échec")
        return f"panne — {e}"
    if not vote:
        return "non résolue (vote infructueux)"
    if artist.spotify_id and artist.spotify_id != vote:
        # Forcer REDEMANDE, ne remplace pas : un désaccord se dit.
        return f"mémorisée ({artist.spotify_id}) — le vote rend {vote}, non appliqué"
    dm.update_artist_spotify_id(artist.id, vote)
    artist.spotify_id = vote
    if comment.get("methode") == "vote":
        return f"votée ({vote}, {comment['voix']}/{comment['total']} voix)"
    # Repli sur une recherche par NOM (voix insuffisantes) : homonymes possibles.
    return f"cherchée par NOM, faute de voix ({vote}) — à vérifier"


def _nature_des_disques(runtime, artist, options, bilan: BilanIdentite, hits_albums) -> None:
    from src.concurrency import async_loop
    from src.enrichment.album_types import fiches_du_catalogue, types_albums_deezer

    enricher, dm = runtime.data_enricher, runtime.data_manager
    ecarts = bilan.catalogue.ecarts if bilan.catalogue else None
    fiches, motifs = fiches_du_catalogue(
        getattr(ecarts, "albums", ()) or (),
        bilan.catalogue.deezer_id if bilan.catalogue else None,
        artist.tracks,
    )
    for t in artist.tracks:
        if t.id in hits_albums:
            t._deezer_album_id = hits_albums[t.id]
    try:
        deja = {a["title"]: a for a in dm.get_albums_for_artist(artist.id)}
        resultat = async_loop.run_sync(
            types_albums_deezer(
                enricher.deezer_client,
                enricher.http,
                artist.tracks,
                deja,
                lambda title, rt, did: dm.set_album_record_type(
                    artist.id, title, rt, deezer_album_id=did
                ),
                force=options.force,
                artist_name=artist.name,
                catalogue=fiches,
            )
        )
    except Exception as e:  # noqa: BLE001 — une couche en panne n'arrête pas les suivantes
        logger.exception("Nature des disques (Deezer) : échec")
        bilan.erreurs.append(f"Deezer (nature des disques) : {e}")
        bilan.complete = False
        return
    bilan.types_albums = resultat.renseignes
    bilan.albums_ignores = motifs + list(resultat.motifs)


def resume(bilan: BilanIdentite, artist: Artist) -> str:
    """Le compte rendu de fin — texte unique GUI/CLI."""
    lignes = [f"🪪 Identité — {artist.name}"]
    for source, etat in bilan.artistes.items():
        lignes.append(f"   {source} : {etat}")
    p = bilan.propositions
    if p is not None and (p.formations or p.alias or p.infos):
        lignes.append(
            f"👥 Proposés : {p.formations} formation(s), {p.alias} alias "
            f"({p.infos} pour info) — à arbitrer dans « Groupes »"
        )
    c = bilan.catalogue
    if c is not None and c.ecarts is not None and not c.ecarts.ambigu:
        e = c.ecarts
        if e.rattachements_auto:
            lignes.append(
                f"🔗 Deezer : {e.rattachements_auto} morceau(x) rattaché(s) à une parution"
            )
        if e.ecarts:
            lignes.append(f"🎧 Deezer : {len(e.ecarts)} écart(s) → bouton « À trancher »")
    if bilan.apple_ids or bilan.apple_dementis:
        lignes.append(
            f"🍎 Apple Music : {bilan.apple_ids} ID vérifié(s), "
            f"{bilan.apple_dementis} refusé(s) ou absent(s) de la boutique"
        )
    if bilan.isrc_spotify:
        lignes.append(f"🔑 ISRC → Spotify : {bilan.isrc_spotify} ID posé(s) (ReccoBeats)")
    if bilan.kworb_ids or bilan.kworb_editions:
        lignes.append(
            f"🔗 Kworb : {bilan.kworb_ids} ID Spotify posé(s), "
            f"{bilan.kworb_editions} édition(s) rattachée(s)"
        )
    if bilan.deezer_morceaux or bilan.spotify_morceaux:
        lignes.append(
            f"🔎 Par morceau : {bilan.deezer_morceaux} via Deezer, "
            f"{bilan.spotify_morceaux} via Spotify"
        )
    if bilan.spotify_sans_duree:
        lignes.append(
            f"⚠️ {bilan.spotify_sans_duree} ID Spotify jugé(s) sans durée indépendante "
            "(à revoir quand une durée arrivera)"
        )
    if bilan.types_albums:
        lignes.append(f"💿 Nature des disques : {bilan.types_albums} album(s) qualifié(s)")
    if bilan.avant and bilan.apres:
        diffs = [
            f"{k} {bilan.avant[k]} → {bilan.apres[k]}"
            for k in ("deezer_id", "isrc", "spotify_id", "duration", "record_type")
            if bilan.apres.get(k) != bilan.avant.get(k)
        ]
        lignes.append("📊 " + (" · ".join(diffs) if diffs else "aucune colonne d'identité changée"))
    if not bilan.complete:
        lignes.append(f"\n⚠️ Run INCOMPLET : {bilan.motif}")
    if bilan.erreurs:
        lignes.append(f"⚠️ Erreurs : {', '.join(bilan.erreurs[:8])}")
    return "\n".join(lignes)
