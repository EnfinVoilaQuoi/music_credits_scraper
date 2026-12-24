"""Le cycle complet d'un artiste, étape par étape — sans widget.

add/load → disco (illimitée) → identite (relier les fiches aux plateformes) →
credits (crédits + paroles + timestamps) → enrich → streams → certifs
(recherche par artiste puis application). Chaque
étape tourne sous SON `run_scope` (l'usage des sources est compté POUR cet
artiste), continue sur l'échec d'une étape (consigné) et s'arrête sur
`should_stop`. `complete` ne vaut que si TOUTES les étapes le sont.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace

from src.models import Artist
from src.observability import source_usage
from src.observability.muettes import sources_muettes
from src.observability.registry import Flow
from src.services import (
    artiste,
    certifs,
    credits,
    discographie,
    enrichissement,
    identite,
    streams,
)
from src.services.runtime import Bilan, Hooks, Manque, Runtime, restriction, selection_morceaux
from src.utils import logger as journal
from src.utils.logger import get_logger
from src.utils.source_health import SOURCES_BY_KEY

logger = get_logger(__name__)

ETAPES: tuple[str, ...] = ("disco", "identite", "credits", "enrich", "streams", "certifs")
_FLOWS = {
    "disco": Flow.DISCO,
    "identite": Flow.IDENTITY,
    "credits": Flow.ENRICHMENT,
    "enrich": Flow.ENRICHMENT,
    "streams": Flow.STREAMS,
    "certifs": Flow.CERTS,
}


@dataclass(frozen=True)
class OptionsCycle:
    genius_id: int | None = None
    only: tuple[str, ...] = ()
    skip: tuple[str, ...] = ()
    #: Sans rien demander, une étape NON forcée ne traite que les morceaux à
    #: donnée ABSENTE (définition PAR flux) et ceux qu'une source du flux n'a pas
    #: servis (`source_track_failures`, e44) — décision utilisateur 2026-10-11
    #: (`runtime.restriction`). `manquants` / `echecs` seuls restreignent au seul
    #: critère demandé ; `tout` traite tous les morceaux sans forcer les valeurs.
    manquants: bool = False
    echecs: bool = False
    tout: bool = False
    #: Les fiches désactivées entrent aussi dans la sélection des étapes
    #: identité, crédits, enrich et streams (`--inclure-desactives`, menu
    #: « Titres désactivés » de la GUI Qt, 2026-11-22). Sans elle, rien ne change.
    inclure_desactives: bool = False
    #: Lève les délais pour ce run (`--sans-delais`, menu « Ignorer les délais »
    #: de Run Complet, 2026-11-22) : une absence constatée depuis moins de
    #: `delai_absence_jours` et un « pas sur Spotify / Deezer / Apple » daté
    #: redeviennent à traiter. Ce n'est pas forcer : ce qui est là reste là.
    sans_delais: bool = False
    disco: discographie.OptionsDisco = discographie.OptionsDisco()
    identite: identite.OptionsIdentite = identite.OptionsIdentite()
    credits: credits.OptionsCredits = credits.OptionsCredits()
    enrich: enrichissement.OptionsEnrich = enrichissement.OptionsEnrich()
    streams: streams.OptionsStreams = streams.OptionsStreams()
    certifs_sources: tuple[str, ...] = certifs.SOURCES_PAR_ARTISTE

    def etapes(self) -> list[str]:
        inconnues = (set(self.only) | set(self.skip)) - set(ETAPES)
        if inconnues:
            raise ValueError(f"étape(s) inconnue(s) : {sorted(inconnues)}")
        retenues = [e for e in ETAPES if not self.only or e in self.only]
        return [e for e in retenues if e not in self.skip]


@dataclass
class BilanCycle(Bilan):
    artist_name: str = ""
    etapes: dict[str, Bilan] = field(default_factory=dict)
    #: Étapes non lancées (arrêt demandé avant elles).
    non_lancees: list[str] = field(default_factory=list)
    #: Pages vides sans aucune trace désactivées en fin de cycle (`pages_vides`).
    pages_desactivees: int = 0
    #: Pages supprimées de Genius, sans identifiant de plateforme, désactivées
    #: en fin de cycle (`pages_supprimees`).
    pages_supprimees_desactivees: int = 0


def manques_credits(o: credits.OptionsCredits) -> list[Manque]:
    kinds = []
    if o.genius:
        kinds.append(Manque.CREDITS_GENIUS)
    if o.discogs:
        kinds.append(Manque.CREDITS_DISCOGS)
    if o.paroles:
        kinds.append(Manque.PAROLES)
    if o.sync:
        kinds.append(Manque.TIMESTAMPS)
    return kinds


def _recharger(runtime: Runtime, artist: Artist) -> None:
    """Après une étape qui écrit, relire la discographie RÉUNIE : les services
    travaillent sur des `Track` chargés, jamais reconstruits."""
    artist.tracks = runtime.data_manager.discographie_reunie(artist)


#: Étapes dont le service ne passe pas lui-même le correcteur du panneau
#: (`credits` et `certifs` le font) et qui posent des ID : seules, elles le
#: passent en fin d'étape. Le 2026-10-28, l'identité de Kanye avait posé deux ID
#: que la règle « le catalogue désigne la page » aurait retirés — elle n'a
#: jamais tourné.
CORRIGER_APRES_ETAPE_SEULE = ("identite", "streams")


def executer_etape_seule(
    runtime: Runtime, artist: Artist, etape: str, options: OptionsCycle, hooks: Hooks
) -> Bilan:
    """Une étape lancée SEULE (sous-commande de la CLI) : l'étape, puis, pour
    `CORRIGER_APRES_ETAPE_SEULE`, la passe du panneau sur la discographie
    rechargée — ce que le cycle complet fait une fois, à la fin."""
    b = executer_etape(runtime, artist, etape, options, hooks)
    corriger_apres_etape_seule(runtime, artist, etape, b, hooks)
    return b


def corriger_apres_etape_seule(
    runtime: Runtime, artist: Artist, etape: str, b: Bilan, hooks: Hooks
) -> None:
    """La passe du panneau après une étape lancée seule, pour
    `CORRIGER_APRES_ETAPE_SEULE` — appelée aussi par les workers de la GUI CTk,
    qui lancent le service de l'étape eux-mêmes (sans elle, rien ne la passait
    après une Identité ou des Streams lancés depuis l'IHM)."""
    if etape in CORRIGER_APRES_ETAPE_SEULE and not hooks.should_stop():
        from src.services import revue_auto

        _recharger(runtime, artist)
        b.corrections = revue_auto.corriger_apres_run(runtime.data_manager, artist).appliquees


def options_identite(options: OptionsCycle) -> identite.OptionsIdentite:
    """Les options de l'étape identité, qui sélectionne elle-même ses fiches :
    les options de run du cycle s'y ajoutent (elles ne retirent rien)."""
    o = options.identite
    if options.inclure_desactives and not o.inclure_desactives:
        o = replace(o, inclure_desactives=True)
    if options.sans_delais and not o.sans_delais:
        o = replace(o, sans_delais=True)
    return o


def options_credits(options: OptionsCycle) -> credits.OptionsCredits:
    """Les options de l'étape crédits, dont les phases Genius et Discogs
    re-sélectionnent : `sans_delais` du cycle s'y ajoute."""
    o = options.credits
    if options.sans_delais and not o.sans_delais:
        o = replace(o, sans_delais=True)
    return o


def signaler_sources_muettes(b: Bilan, scope: source_usage.RunScope) -> None:
    """Une source qui n'a répondu à AUCUN de ses appels de l'étape la rend
    incomplète et se nomme (2026-12-15 : la recherche Spotify muette une semaine,
    runs « ok »). `scripts/lot_runs.py` recopie la ligne « 🔇 » au journal du lot."""
    for muette in sources_muettes(scope.comptes):
        spec = SOURCES_BY_KEY.get(muette.source_key)
        texte = muette.libelle(spec.label if spec else muette.source_key)
        if muette.a_l_essai:
            logger.warning(f"🔇 Source muette (à l'essai, étape non touchée) : {texte}")
            continue
        logger.warning(f"🔇 Source muette : {texte}")
        b.signaler(f"source muette : {texte}")


def executer_etape(
    runtime: Runtime, artist: Artist, etape: str, options: OptionsCycle, hooks: Hooks
) -> Bilan:
    """UNE étape, sous son scope d'observabilité, puis le compte de ses sources
    muettes. C'est aussi ce qu'appelle chaque sous-commande de la CLI."""
    if etape not in _FLOWS:
        # Même exception qu'`OptionsCycle.etapes()` — le `raise` en fin de
        # fonction était mort, `_FLOWS[etape]` levait KeyError avant lui.
        raise ValueError(f"étape inconnue : {etape!r}")
    flux = _FLOWS[etape]
    with source_usage.run_scope(flux, artist_id=artist.id, artist_name=artist.name) as scope:
        b = _lancer_etape(runtime, artist, etape, options, hooks)
    signaler_sources_muettes(b, scope)
    return b


def _lancer_etape(
    runtime: Runtime, artist: Artist, etape: str, options: OptionsCycle, hooks: Hooks
) -> Bilan:
    """L'aiguillage vers le service de l'étape (sous le scope d'`executer_etape`)."""
    if etape == "disco":
        return discographie.run(runtime, artist, options.disco, hooks)
    if etape == "identite":
        # Toujours « manquants » par construction (ce qui n'est pas relié) ;
        # `--force` élargit, `--manquants` n'y change rien.
        return identite.run(runtime, artist, options_identite(options), hooks)
    if etape == "credits":
        par_manque, par_echec = restriction(
            options.credits.force(), options.tout, options.manquants, options.echecs
        )
        kinds = manques_credits(options.credits) if par_manque else ()
        sources = options.credits.sources_suivies() if par_echec else ()
        tracks = selection_morceaux(
            runtime,
            artist,
            manquants=kinds,
            echecs=sources,
            track_ids=options.credits.track_ids,
            inclure_desactives=options.inclure_desactives,
            sans_delais=options.sans_delais,
        )
        return credits.run(runtime, artist, tracks, options_credits(options), hooks)
    if etape == "enrich":
        par_manque, par_echec = restriction(
            options.enrich.force_update, options.tout, options.manquants, options.echecs
        )
        kinds = (Manque.AUDIO,) if par_manque else ()
        sources = enrichissement.sources_suivies(runtime, options.enrich) if par_echec else ()
        tracks = selection_morceaux(
            runtime,
            artist,
            manquants=kinds,
            echecs=sources,
            track_ids=options.enrich.track_ids,
            inclure_desactives=options.inclure_desactives,
            sans_delais=options.sans_delais,
        )
        return enrichissement.run(runtime, artist, tracks, options.enrich, hooks)
    if etape == "streams":
        ids = options.streams.track_ids
        avec = options.inclure_desactives
        if options.manquants:
            voulus = {
                t.id
                for t in selection_morceaux(
                    runtime, artist, manquants=(Manque.STREAMS,), inclure_desactives=avec
                )
                if t.id is not None
            }
            ids = frozenset(voulus if ids is None else voulus & set(ids))
        opts = streams.OptionsStreams(
            kworb=options.streams.kworb,
            spotify_web=options.streams.spotify_web,
            spotify_full=options.streams.spotify_full,
            ytm=options.streams.ytm,
            ytm_channel=options.streams.ytm_channel,
            track_ids=streams.track_ids_actifs(runtime, artist, ids, inclure_desactives=avec),
            tous_les_actifs=ids is None and options.streams.fiches is None,
            fiches=(
                None
                if options.streams.fiches is None
                else streams.track_ids_actifs(
                    runtime, artist, options.streams.fiches, inclure_desactives=avec
                )
            ),
        )
        return streams.run(runtime, artist, opts, hooks)
    if etape == "certifs":
        with journal.etape("Certifications", artist.name) as e:
            noms = certifs.noms_de_recherche_pour(runtime, artist)
            bilan = certifs.rechercher_artiste(
                noms,
                sources=options.certifs_sources,
                progres=lambda msg: hooks.progress(0, 0, msg, "Certifs"),
                artiste=artist.name,
                should_stop=hooks.should_stop,
            )
            _recharger(runtime, artist)
            appli = certifs.appliquer(runtime, artist)
            bilan.certifies = appli.certifies
            bilan.erreurs.extend(appli.erreurs)
            bilan.rapport += f"\n\n{appli.rapport}"
            return e.conclure(bilan)
    raise AssertionError(etape)  # toutes les clés de _FLOWS sont traitées ci-dessus


def run(runtime: Runtime, nom: str, options: OptionsCycle, hooks: Hooks) -> BilanCycle:
    artist = artiste.charger_ou_ajouter(runtime, nom, genius_id=options.genius_id)
    etapes = options.etapes()
    with journal.etape("Cycle", f"{artist.name} ({len(etapes)} étapes)") as e:
        return e.conclure(_run(runtime, artist, etapes, options, hooks))


def _run(
    runtime: Runtime, artist: Artist, etapes: list[str], options: OptionsCycle, hooks: Hooks
) -> BilanCycle:
    bilan = BilanCycle(artist_name=artist.name)
    for i, etape in enumerate(etapes):
        if hooks.should_stop():
            bilan.non_lancees = etapes[i:]
            bilan.interrompu(f"arrêt demandé avant {etape}")
            break
        try:
            b = executer_etape(runtime, artist, etape, options, hooks)
        except Exception as e:
            # Boucle résiliente : une étape qui plante ne prive pas des suivantes,
            # mais le cycle n'est PAS complet. Trace complète.
            logger.exception(f"Cycle — étape {etape} en échec")
            b = Bilan(complete=False, motif=f"exception : {e}")
        bilan.etapes[etape] = b
        if etape != "certifs":
            _recharger(runtime, artist)
    if bilan.etapes and not hooks.should_stop():
        # Dernière passe, sur la discographie rechargée : les corrections à
        # preuve formelle que les étapes ont rendues visibles.
        from src.services import revue_auto

        if "identite" in bilan.etapes and options.identite.musicbrainz:
            _rattraper_discogs(runtime, artist, bilan)
        _recharger(runtime, artist)
        bilan.corrections = revue_auto.corriger_apres_run(runtime.data_manager, artist).appliquees
        _desactiver_pages_vides(runtime, artist, bilan)
        _desactiver_pages_supprimees(runtime, artist, bilan)
    if any(not b.complete for b in bilan.etapes.values()) and bilan.complete:
        rates = [e for e, b in bilan.etapes.items() if not b.complete]
        bilan.interrompu(f"étape(s) incomplète(s) : {', '.join(rates)}")
    return bilan


#: Étapes qui peuvent donner signe de vie à une page vide : la désactiver
#: n'a de sens qu'après elles, toutes complètes (`pages_vides`).
ETAPES_AVANT_PAGES_VIDES = ("identite", "credits", "streams")


def _desactiver_pages_vides(runtime: Runtime, artist: Artist, bilan: BilanCycle) -> None:
    """Pages vides sans aucune trace désactivées en fin de cycle (décision
    utilisateur 2026-10-30) — seulement si identité, crédits et streams ont
    tourné jusqu'au bout."""
    etapes = bilan.etapes
    if runtime.disabled is None or not all(
        e in etapes and etapes[e].complete for e in ETAPES_AVANT_PAGES_VIDES
    ):
        return
    from sqlalchemy.exc import SQLAlchemyError

    from src.services.pages_vides import desactiver_pages_vides

    try:
        bilan.pages_desactivees = desactiver_pages_vides(
            runtime.disabled, runtime.data_manager, artist, artist.tracks
        )
    except (OSError, ValueError, SQLAlchemyError) as e:
        logger.exception("Désactivation des pages vides en échec")
        bilan.erreurs.append(f"pages vides (fin de cycle) : {e}")


def _desactiver_pages_supprimees(runtime: Runtime, artist: Artist, bilan: BilanCycle) -> None:
    """Pages supprimées de Genius sans identifiant de plateforme désactivées en
    fin de cycle (2026-11-23) : mêmes conditions que les pages vides —
    identité et streams ont pu leur en donner un."""
    etapes = bilan.etapes
    if runtime.disabled is None or not all(
        e in etapes and etapes[e].complete for e in ETAPES_AVANT_PAGES_VIDES
    ):
        return
    from sqlalchemy.exc import SQLAlchemyError

    from src.services.pages_supprimees import desactiver_pages_supprimees

    try:
        bilan.pages_supprimees_desactivees = desactiver_pages_supprimees(
            runtime, artist, artist.tracks
        )
    except (OSError, ValueError, SQLAlchemyError) as e:
        logger.exception("Désactivation des pages supprimées en échec")
        bilan.erreurs.append(f"pages supprimées (fin de cycle) : {e}")


def _rattraper_discogs(runtime: Runtime, artist: Artist, bilan: BilanCycle) -> None:
    """L'identité Discogs vote sur les disques lus par C&P et Enrich, APRÈS
    l'étape Identité : retentée ici, sous le flux Identité (plan ①)."""
    with source_usage.run_scope(Flow.IDENTITY, artist_id=artist.id, artist_name=artist.name):
        try:
            res = identite.rattraper_discogs(runtime, artist)
        except Exception as e:  # noqa: BLE001 — une passe de fin ne fait pas échouer le cycle
            logger.exception("Rattrapage de l'identité Discogs en échec")
            bilan.erreurs.append(f"identité Discogs (fin de cycle) : {e}")
            return
    if res is not None and res.identite_discogs:
        b = bilan.etapes.get("identite")
        if isinstance(b, identite.BilanIdentite):
            b.artistes["discogs"] = f"{res.identite_discogs} (fin de cycle)"


def resume(bilan: BilanCycle, options: OptionsCycle) -> str:
    lignes = [f"Cycle — {bilan.artist_name}", ""]
    for etape, b in bilan.etapes.items():
        etat = f"✅ {b.motif}".rstrip() if b.complete else f"⚠️ {b.motif}"
        lignes.append(f"{etape:<8} {etat}")
    for etape in bilan.non_lancees:
        lignes.append(f"{etape:<8} ⏹️ non lancée")
    if bilan.corrections:
        lignes.append(
            f"⚡ {len(bilan.corrections)} correction(s) automatique(s) — voir « À trancher »"
        )
    if bilan.pages_desactivees:
        lignes.append(f"🕳️ {bilan.pages_desactivees} page(s) vide(s) sans trace désactivée(s)")
    if bilan.pages_supprimees_desactivees:
        lignes.append(
            f"🗑️ {bilan.pages_supprimees_desactivees} page(s) supprimée(s) de Genius désactivée(s)"
        )
    lignes.append("")
    lignes.append("COMPLET" if bilan.complete else f"INCOMPLET — {bilan.motif}")
    return "\n".join(lignes)


def resume_etape(etape: str, b: Bilan, options: OptionsCycle, artist: Artist) -> str:
    """Le compte rendu détaillé d'UNE étape, celui de son service."""
    if type(b) is Bilan and etape in ETAPES:
        # Étape qui a levé : `_run` lui a donné un `Bilan` nu, sans les champs
        # du service ; le résumé du service planterait et priverait le run de
        # son audit (Alpha Wann, coupure réseau du 2026-11-08).
        return f"⚠️ étape en échec — {b.motif}"
    if etape == "disco":
        return discographie.resume(b, artist)
    if etape == "identite":
        return identite.resume(b, artist)
    if etape == "credits":
        return credits.resume(b, options.credits)
    if etape == "enrich":
        return enrichissement.resume(b, options.enrich)
    if etape == "streams":
        return streams.resume(b, options.streams)
    if etape == "certifs":
        return b.rapport or "\n".join(b.lignes)
    return str(b)


@dataclass(frozen=True)
class CompteRendu:
    """Le bilan d'un cycle et son texte, pour une interface qui n'a que l'objet
    rendu par le run : l'interface Qt attendait un `resume()` qu'aucun bilan n'a,
    et n'affichait jamais rien (2026-12-22)."""

    bilan: BilanCycle
    texte: str
    #: Le compte rendu de chaque étape, quand il y en a plusieurs (sinon dans `texte`).
    details: str = ""

    @property
    def complete(self) -> bool:
        return self.bilan.complete

    @property
    def motif(self) -> str:
        return self.bilan.motif

    def resume(self) -> str:
        return self.texte


def compte_rendu(bilan: BilanCycle, options: OptionsCycle, artist: Artist) -> CompteRendu:
    """Le compte rendu de chaque étape puis celui du cycle, comme la ligne de
    commande."""
    parties = [
        f"── {etape} ──\n{resume_etape(etape, b, options, artist)}"
        for etape, b in bilan.etapes.items()
    ]
    final = resume(bilan, options)
    if len(parties) > 1:
        return CompteRendu(bilan, final, "\n\n".join(parties))
    return CompteRendu(bilan, "\n\n".join([*parties, final]))


def etapes_disponibles() -> Iterable[str]:
    return ETAPES
