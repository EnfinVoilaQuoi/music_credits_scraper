"""Pilotage de l'application SANS GUI — `python -m src.cli <commande> …`.

Chaque sous-commande expose en drapeaux les cases du dialogue GUI correspondant
et appelle le MÊME service (`src/services/*`) que la fenêtre : un comportement
n'existe qu'une fois. `python src/main.py` reste la GUI.

Codes de sortie : 0 complet · 1 erreur · 2 partiel (arrêt demandé, étape en
échec) · 3 artiste ambigu (candidats listés, trancher avec --genius-id).

Ctrl-C lève le drapeau d'arrêt partagé (`lifecycle.request_stop`) : les boucles
s'arrêtent ENTRE deux morceaux, jamais au milieu d'une écriture ; un second
Ctrl-C sort brutalement.
"""

from __future__ import annotations

import argparse
import contextlib
import signal
import sqlite3
import sys
from datetime import datetime

from sqlalchemy.exc import SQLAlchemyError

# JAMAIS en re-wrappant (un second wrapper ferme le buffer partagé au GC) ;
# garde pytest : le stdout de capture ne se reconfigure pas.
if hasattr(sys.stdout, "reconfigure") and "pytest" not in sys.modules:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from src.concurrency import lifecycle  # noqa: E402
from src.observability import repository as usage_repository  # noqa: E402
from src.persistence import ecrivain  # noqa: E402
from src.services import (  # noqa: E402
    artiste,
    certifs,
    credits,
    cycle,
    discographie,
    enrichissement,
    identite,
    streams,
)
from src.services.runtime import Hooks, Runtime, fermer  # noqa: E402
from src.taches import client as taches_client  # noqa: E402
from src.taches import lien_run  # noqa: E402
from src.utils.archives_journaux import archiver_au_demarrage  # noqa: E402
from src.utils.logger import configurer_journaux, get_logger  # noqa: E402

logger = get_logger(__name__)

COMPLET, ERREUR, PARTIEL, AMBIGU = 0, 1, 2, 3
#: Run complet, mais l'audit de fin de run a une famille EN HAUSSE depuis le
#: précédent du même artiste (chantier B : le run a dégradé la base).
EN_HAUSSE = 4


# ── Construction du parseur ──────────────────────────────────────────────────
def _bool_flags(p: argparse.ArgumentParser, nom: str, defaut: bool | None, aide: str) -> None:
    """`--x` / `--no-x` pour une case à cocher, défaut = celui de la GUI."""
    g = p.add_mutually_exclusive_group()
    g.add_argument(f"--{nom}", dest=nom.replace("-", "_"), action="store_true", help=aide)
    g.add_argument(f"--no-{nom}", dest=nom.replace("-", "_"), action="store_false")
    p.set_defaults(**{nom.replace("-", "_"): defaut})


def _artiste_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("nom", help="nom de l'artiste (tel qu'en base ou sur Genius)")
    p.add_argument(
        "--genius-id",
        type=int,
        help="ID Genius quand le slug ne suffit pas (la CLI ne choisit jamais un candidat)",
    )
    p.add_argument(
        "--sans-audit",
        action="store_true",
        help="pas d'audit des données en fin de run (comparé au run précédent de l'artiste)",
    )


def _manquants_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--manquants",
        action="store_true",
        help=(
            "seulement les morceaux dont la donnée de CE flux est absente (par défaut, "
            "sans forcer : les manquants ET les échecs)"
        ),
    )


def _tout_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--tout",
        action="store_true",
        help="tous les morceaux, même complets (sans forcer le remplacement des valeurs)",
    )


def _echecs_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--echecs",
        action="store_true",
        help=(
            "ne traiter que les morceaux qu'une source de CE flux n'a pas servis "
            "(échec resté sans réponse ; avec --manquants : l'union des deux)"
        ),
    )


def _desactives_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--inclure-desactives",
        action="store_true",
        help="traiter aussi les morceaux désactivés (par défaut : écartés)",
    )


def _delais_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--sans-delais",
        action="store_true",
        help=(
            "ignorer les délais : une absence constatée récemment et un « pas sur "
            "Spotify / Deezer / Apple » daté redeviennent à traiter (sans forcer)"
        ),
    )


def _disco_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--max-songs", type=int, help="plafond DUR (debug) ; défaut = illimité")
    _bool_flags(p, "features", True, "inclure les featurings")
    _bool_flags(p, "prefill", True, "appel API détail (album, Spotify ID, YouTube)")
    _bool_flags(p, "prods", True, "morceaux produits pour d'autres (vérif détail)")
    _bool_flags(p, "secondaires", True, "autres rôles secondaires (vérif détail)")
    _bool_flags(p, "respecter-supprimes", True, "ne pas réajouter les morceaux supprimés")
    _bool_flags(p, "images", True, "télécharger photos, pochettes, vignettes")
    p.add_argument("--maj", action="store_true", help="mode MàJ : prefill des seuls nouveaux")
    _bool_flags(
        p, "tracklists", True, "compléter les albums de l'artiste par leur tracklist Genius"
    )


#: Drapeaux DÉPLACÉS vers `identite` le 2026-09-28 : encore reconnus par la
#: sous-commande d'origine, pour DIRE où ils sont passés plutôt qu'échouer en
#: « unrecognized arguments ».
_DEPLACES = {"disco": ("--deezer-id", "--no-deezer"), "enrich": ("--no-musicbrainz",)}


def _anciens_drapeaux(p: argparse.ArgumentParser, commande: str) -> None:
    for drapeau in _DEPLACES[commande]:
        dest = "ancien_" + drapeau.strip("-").replace("-", "_")
        if drapeau == "--deezer-id":
            p.add_argument(drapeau, dest=dest, default=None, help=argparse.SUPPRESS)
        else:
            p.add_argument(drapeau, dest=dest, action="store_true", help=argparse.SUPPRESS)


def _drapeaux_deplaces(a: argparse.Namespace) -> list[str]:
    """Les drapeaux déplacés présents, tels qu'à retaper (valeur comprise)."""
    vus = []
    for d in _DEPLACES.get(a.commande, ()):
        valeur = getattr(a, "ancien_" + d.strip("-").replace("-", "_"), None)
        if valeur:
            vus.append(d if valeur is True else f"{d} {valeur}")
    return vus


def _identite_args(p: argparse.ArgumentParser, *, etape_seule: bool) -> None:
    """Étape Identité. Dans le cycle, son forçage se dit `--force-identite`
    (`--force` y est déjà le `force_update` d'enrich)."""
    _bool_flags(p, "deezer", True, "artiste et catalogue Deezer, Deezer par morceau")
    p.add_argument("--deezer-id", type=int, help="ID Deezer de l'artiste quand l'oracle est ambigu")
    _bool_flags(p, "musicbrainz", True, "formations et alias PROPOSÉS (MusicBrainz + Discogs)")
    _bool_flags(p, "par-morceau", True, "IDs Deezer puis Spotify des morceaux non reliés")
    _bool_flags(p, "spotify-artiste", True, "ID Spotify de l'artiste (vote)")
    _bool_flags(p, "kworb-ids", True, "ID Spotify lus sur le catalogue Kworb de l'artiste")
    _bool_flags(p, "apple", True, "ID Apple Music proposés par Genius, vérifiés par iTunes")
    _bool_flags(p, "isrc", True, "ID Spotify tirés de l'ISRC (ReccoBeats), gate d'identité")
    _bool_flags(p, "nature-disques", True, "EP / album / single (catalogue Deezer)")
    _bool_flags(
        p, "hors-plateformes", True, "disques absents de Genius et Deezer (MusicBrainz, Discogs)"
    )
    p.add_argument(
        "--force" if etape_seule else "--force-identite",
        dest="force_identite",
        action="store_true",
        help="redemander aussi ce qui est déjà relié ou daté (sans jamais remplacer)",
    )
    p.add_argument("--spotify-artist-id", help="ID Spotify de l'artiste, forcé")


def _deezer_args(p: argparse.ArgumentParser) -> None:
    _artiste_args(p)
    p.add_argument("--deezer-id", type=int, help="ID Deezer de l'artiste quand l'oracle est ambigu")
    p.add_argument("--creer", action="store_true", help="créer les écarts cochés d'office")
    p.add_argument("--versions", action="store_true", help="avec --creer : toutes les versions")
    p.add_argument("--apparitions", action="store_true", help="avec --creer : les apparitions")
    p.add_argument(
        "--rejeu",
        action="store_true",
        help="rejouer HORS LIGNE depuis le brut gardé (aucun réseau, aucune écriture)",
    )
    p.add_argument("--sortie", help="avec --rejeu : écrire les écarts en JSON (pour comparer)")


def _credits_args(p: argparse.ArgumentParser) -> None:
    _bool_flags(p, "genius", True, "crédits Genius")
    _bool_flags(p, "discogs", True, "crédits Discogs")
    _bool_flags(p, "youtube", True, "crédits YouTube (Topic/clip)")
    p.add_argument("--force-credits", action="store_true")
    p.add_argument("--tout-youtube", action="store_true", help="YouTube sur TOUS les morceaux")
    _bool_flags(p, "paroles-genius", True, "paroles structurées Genius")
    _bool_flags(p, "paroles-ytm", True, "paroles YTM (repli texte)")
    p.add_argument("--force-paroles", action="store_true")
    _bool_flags(p, "lrclib", True, "timestamps LRCLIB (source 1)")
    _bool_flags(p, "ytm", True, "timestamps YTM (source 2)")
    _bool_flags(
        p, "deezer-lrc", None, "timestamps Deezer par l'ID (source 3 ; défaut : suit LRCLIB et YTM)"
    )
    _bool_flags(p, "musixmatch", False, "timestamps Musixmatch (dernier recours)")
    p.add_argument("--force-sync", action="store_true")
    p.add_argument(
        "--lrc-sans-duree-audio",
        action="store_true",
        help="seulement les fiches dont le LRC LRCLIB n'a pas la durée de son audio",
    )
    p.add_argument(
        "--albums-seuls",
        action="store_true",
        help="seulement les crédits d'ALBUM Genius (une requête par album jamais lu ou en "
        "échec), aucune fiche relue",
    )
    p.add_argument(
        "--rejeu-genius",
        metavar="DEPUIS",
        type=_date_de_rejeu,
        help="pages Genius HORS LIGNE : relit les seules pages gardées au brut depuis cette "
        "date (AAAA-MM-JJ ou AAAA-MM-JJTHH:MM), sans navigateur ; les autres attendent le "
        "prochain passage. Les autres phases tournent normalement (couper par --no-…)",
    )


def _date_de_rejeu(v: str) -> datetime:
    try:
        return datetime.fromisoformat(v)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"date attendue (AAAA-MM-JJ ou AAAA-MM-JJTHH:MM) : {v!r}"
        ) from None


def _fiches_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--fiches",
        help="seulement ces fiches (ID de base séparés par des virgules) ; avec le "
        "--force… de l'étape pour les relire même complètes. Les passes d'ARTISTE "
        "(page Kworb, page artiste Spotify, catalogue Deezer, MusicBrainz) tournent "
        "quand même ; en streams, Spotify n'ouvre que la page titre de ces fiches "
        "(ni file par péremption, ni passe des albums)",
    )


def _enrich_args(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--sources",
        help="liste séparée par des virgules (reccobeats,getsongbpm,songbpm,deezer,discogs) ; "
        "défaut = toutes les sources disponibles sauf discogs (déjà lu par l'étape crédits)",
    )
    p.add_argument("--force", action="store_true", help="force_update")


def _streams_args(p: argparse.ArgumentParser) -> None:
    _bool_flags(p, "kworb", True, "Spotify via Kworb (rapide)")
    _bool_flags(p, "spotify-web", True, "page artiste Spotify (auditeurs mensuels + top 10)")
    # Actif par défaut (décision utilisateur 2026-10-10 : « je l'active à chaque
    # fois ») — Kworb ne liste rien sous ~100 000 streams.
    # Non dit, il suit `--spotify-web` (`options_streams`).
    _bool_flags(
        p,
        "spotify-full",
        None,
        "tous les morceaux et albums (par défaut ; coupé aussi par --no-spotify-web)",
    )
    _bool_flags(p, "ytm-streams", True, "YouTube Music")
    p.add_argument("--ytm-channel", default="", help="@handle, lien ou UC… à épingler")


def _certifs_sources_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--sources",
        default=",".join(certifs.SOURCES_PAR_ARTISTE),
        help="SNEP,RIAA,BPI (BRMA n'a pas de recherche par artiste)",
    )


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m src.cli", description=__doc__.split("\n\n")[0])
    p.add_argument(
        "-v",
        "--verbeux",
        action="store_true",
        help="console : tout le journal INFO, pas seulement le récit des étapes",
    )
    sub = p.add_subparsers(dest="commande", required=True)

    a = sub.add_parser("artiste", help="charger ou ajouter un artiste")
    a_sub = a.add_subparsers(dest="action", required=True)
    a_add = a_sub.add_parser("add", help="ajoute (ou charge) l'artiste")
    _artiste_args(a_add)
    a_add.add_argument(
        "--sans-genius",
        action="store_true",
        help="artiste qu'aucune page Genius ne connaît : discographie par Deezer (--deezer-id)",
    )
    a_add.add_argument("--deezer-id", type=int, help="avec --sans-genius : ID Deezer de l'artiste")
    a_add.add_argument(
        "--spotify-artist-id", help="avec --sans-genius : ID Spotify de l'artiste (facultatif)"
    )
    a_add.add_argument(
        "--discogs-artist-id",
        type=int,
        help="avec --sans-genius : ID Discogs de l'artiste (facultatif, preuve du premier passage)",
    )

    d = sub.add_parser("disco", help="discographie Genius (illimitée par défaut)")
    _artiste_args(d)
    _disco_args(d)
    _anciens_drapeaux(d, "disco")

    i = sub.add_parser(
        "identite", help="relier les fiches aux plateformes (Deezer, Spotify, MusicBrainz)"
    )
    _artiste_args(i)
    _identite_args(i, etape_seule=True)
    _fiches_arg(i)
    _desactives_arg(i)
    _delais_arg(i)

    _deezer_args(
        sub.add_parser(
            "deezer", help="écarts de discographie Deezer (rapport ; --creer pour écrire)"
        )
    )

    k = sub.add_parser(
        "kworb", help="rapprochements Kworb REJOUÉS hors ligne depuis le brut (aucune écriture)"
    )
    _artiste_args(k)
    k.add_argument("--sortie", help="écrire les rapprochements en JSON (pour comparer)")

    c = sub.add_parser(
        "credits", help="crédits, paroles, timestamps (sans forcer : manquants et échecs)"
    )
    _artiste_args(c)
    _manquants_arg(c)
    _echecs_arg(c)
    _tout_arg(c)
    _credits_args(c)
    _fiches_arg(c)
    _desactives_arg(c)
    _delais_arg(c)

    e = sub.add_parser("enrich", help="BPM/key/durée (sans forcer : manquants et échecs)")
    _artiste_args(e)
    _manquants_arg(e)
    _echecs_arg(e)
    _tout_arg(e)
    _enrich_args(e)
    _fiches_arg(e)
    _desactives_arg(e)
    _delais_arg(e)
    _anciens_drapeaux(e, "enrich")

    s = sub.add_parser("streams", help="streams Spotify / YouTube Music")
    _artiste_args(s)
    _manquants_arg(s)
    _streams_args(s)
    _fiches_arg(s)
    _desactives_arg(s)

    ce = sub.add_parser("certifs", help="certifications")
    ce_sub = ce.add_subparsers(dest="action", required=True)
    rech = ce_sub.add_parser("search", help="recherche par artiste puis application")
    _artiste_args(rech)
    _certifs_sources_arg(rech)
    _artiste_args(ce_sub.add_parser("apply", help="rematch offline depuis les CSV clean"))
    noms = ce_sub.add_parser(
        "noms", help="recherche sous des noms LIBRES (corpus seulement, rien n'est écrit en base)"
    )
    noms.add_argument("noms", nargs="+", help="« membre » « groupe »…")
    noms.add_argument(
        "--artiste", help="nom en base dont ce sont TOUS les noms : noté au registre des runs"
    )
    _certifs_sources_arg(noms)
    upd = ce_sub.add_parser("update", help="MàJ GLOBALE des magasins (longue)")
    upd.add_argument("sources", nargs="*", help="parmi SNEP BRMA RIAA BPI (défaut : les 4)")
    for action, aide in (
        ("nettoyer", "régénère le corpus d'une base depuis son brut (sauvegarde avant)"),
        ("combler", "relit les mois vides d'une base, à la maille que son site permet"),
    ):
        ma = ce_sub.add_parser(action, help=aide)
        ma.add_argument("source", type=str.upper, choices=tuple(certifs.MISES_A_JOUR))
        ma.add_argument(
            "--a-blanc", action="store_true", help="dit ce qui serait fait, sans écrire"
        )

    ec = sub.add_parser(
        "echecs", help="morceaux gardés de côté : échecs de source restés sans réponse"
    )
    _artiste_args(ec)

    rv = sub.add_parser("revue", help="panneau « À trancher » : compte des cas par détecteur")
    _artiste_args(rv)
    rv.add_argument(
        "--corriger",
        action="store_true",
        help="applique les corrections à preuve FORMELLE (journalisées, rétablissables)",
    )

    au = sub.add_parser(
        "audit", help="audit des données (lecture seule) : familles d'erreurs et invariants"
    )
    au.add_argument("noms", nargs="*", help="artistes (tels qu'en base) ; aucun = toute la base")
    au.add_argument("--detail", action="append", help="lister une famille (« all » = toutes)")
    au.add_argument("--comparer", help="JSON d'un audit précédent (code 4 si une famille monte)")
    au.add_argument(
        "--json",
        help="écrire l'audit complet en JSON (base entière : par défaut "
        "data/diagnostics/audit_<date>.json)",
    )
    au.add_argument(
        "--sans-persistance", action="store_true", help="sans les invariants (plus rapide)"
    )
    au.add_argument(
        "--sans-revue", action="store_true", help="sans les cas du panneau « À trancher »"
    )

    taches_client.ajouter_parser(sub)

    so = sub.add_parser(
        "sorties",
        help="nouveaux morceaux : relit leur date, met en file leurs runs ciblés (tâche planifiée)",
    )
    so.add_argument("nom", nargs="?")
    so.add_argument("--fiches", help="ID de base séparés par des virgules")
    so.add_argument("--passage", type=int, choices=(1, 2), default=1)
    so.add_argument(
        "--rattraper",
        action="store_true",
        help="toute la base : planifie les fiches à paraître qui ne le sont pas (à blanc)",
    )
    so.add_argument("--apply", action="store_true", help="avec --rattraper : met en file")

    ve = sub.add_parser(
        "veille",
        help="regarde ce qui manque et le met en file (tâche planifiée) : rien n'est lancé ici",
    )
    ve.add_argument("quoi", choices=("certifs", "nouveautes", "audit"))
    ve.add_argument("--a-blanc", action="store_true", help="dit ce qui irait en file")

    sub.add_parser(
        "fin-de-run",
        help="export des décisions, sauvegarde du brut, copie hors disque (une fois par lot)",
    )

    cy = sub.add_parser("cycle", help="l'enchaînement complet")
    _artiste_args(cy)
    _manquants_arg(cy)
    _echecs_arg(cy)
    _tout_arg(cy)
    _desactives_arg(cy)
    _delais_arg(cy)
    g = cy.add_mutually_exclusive_group()
    g.add_argument("--only", help=f"étapes à lancer, parmi {','.join(cycle.ETAPES)}")
    g.add_argument("--skip", help="étapes à sauter")
    _disco_args(cy)
    _identite_args(cy, etape_seule=False)
    _credits_args(cy)
    _enrich_args(cy)
    _streams_args(cy)
    cy.add_argument(
        "--certifs-sources",
        default=",".join(certifs.SOURCES_PAR_ARTISTE),
        help="SNEP,RIAA,BPI",
    )
    return p


# ── args → options (fonctions PURES, testées) ───────────────────────────────
def _liste(v: str | None) -> tuple[str, ...]:
    return tuple(x.strip() for x in v.split(",") if x.strip()) if v else ()


def options_disco(a: argparse.Namespace) -> discographie.OptionsDisco:
    return discographie.OptionsDisco(
        max_songs=a.max_songs,
        include_features=a.features,
        prefill=a.prefill,
        update_only=a.maj,
        include_secondary=a.secondaires,
        include_prods=a.prods,
        respect_deleted=a.respecter_supprimes,
        download_images=a.images,
        tracklists=a.tracklists,
    )


def options_identite(a: argparse.Namespace) -> identite.OptionsIdentite:
    return identite.OptionsIdentite(
        deezer=a.deezer,
        musicbrainz=a.musicbrainz,
        par_morceau=a.par_morceau,
        spotify_artiste=a.spotify_artiste,
        kworb=a.kworb_ids,
        apple=a.apple,
        isrc=a.isrc,
        nature_disques=a.nature_disques,
        hors_plateformes=a.hors_plateformes,
        force=a.force_identite,
        deezer_id=a.deezer_id,
        spotify_id=a.spotify_artist_id or None,
        track_ids=_ids_de_fiches(getattr(a, "fiches", None)),
    )


def options_credits(a: argparse.Namespace) -> credits.OptionsCredits:
    return credits.OptionsCredits(
        genius=a.genius,
        discogs=a.discogs,
        youtube=a.youtube,
        force_credits=a.force_credits,
        tout_youtube=getattr(a, "tout_youtube", False),
        paroles_genius=a.paroles_genius,
        paroles_ytm=a.paroles_ytm,
        force_paroles=a.force_paroles,
        sync_lrclib=a.lrclib,
        sync_ytm=a.ytm,
        sync_deezer=getattr(a, "deezer_lrc", None),
        sync_musixmatch=a.musixmatch,
        force_sync=a.force_sync,
        lrc_sans_duree_audio=getattr(a, "lrc_sans_duree_audio", False),
        albums_seuls=getattr(a, "albums_seuls", False),
        track_ids=_ids_de_fiches(getattr(a, "fiches", None)),
        rejeu_genius_depuis=getattr(a, "rejeu_genius", None),
    )


def _ids_de_fiches(v: str | None) -> frozenset[int] | None:
    """`--fiches 10126,10152` → leurs ID de base (None sans l'option)."""
    if v is None:
        return None
    try:
        ids = frozenset(int(x) for x in _liste(v))
    except ValueError:
        ids = frozenset()
    if not ids:
        # Une liste vide (variable non remplie, lot mal généré) visait l'artiste ENTIER.
        raise SystemExit(f"--fiches attend des ID de fiche séparés par des virgules : {v!r}")
    return ids


def options_enrich(a: argparse.Namespace) -> enrichissement.OptionsEnrich:
    return enrichissement.OptionsEnrich(
        sources=_liste(a.sources) or None,
        force_update=a.force,
        track_ids=_ids_de_fiches(getattr(a, "fiches", None)),
    )


def options_streams(a: argparse.Namespace) -> streams.OptionsStreams:
    # `--no-spotify-web` seul coupe TOUT Spotify : le crawl complet restait vrai
    # par défaut et rouvrait les pages (lot E4 du 2026-12-23, 1 303 fiches).
    spotify_full = a.spotify_web if a.spotify_full is None else a.spotify_full
    return streams.OptionsStreams(
        kworb=a.kworb,
        spotify_web=a.spotify_web,
        spotify_full=spotify_full,
        ytm=a.ytm_streams,
        ytm_channel=a.ytm_channel,
        track_ids=_ids_de_fiches(getattr(a, "fiches", None)),
        fiches=_ids_de_fiches(getattr(a, "fiches", None)),
    )


def options_cycle(a: argparse.Namespace) -> cycle.OptionsCycle:
    return cycle.OptionsCycle(
        genius_id=a.genius_id,
        only=_liste(a.only),
        skip=_liste(a.skip),
        manquants=a.manquants,
        echecs=a.echecs,
        tout=a.tout,
        inclure_desactives=a.inclure_desactives,
        sans_delais=a.sans_delais,
        disco=options_disco(a),
        identite=options_identite(a),
        credits=options_credits(a),
        enrich=options_enrich(a),
        streams=options_streams(a),
        certifs_sources=_liste(a.certifs_sources),
    )


def options_etape_seule(a: argparse.Namespace, etape: str) -> cycle.OptionsCycle:
    """Une sous-commande = le cycle restreint à UNE étape, mêmes règles."""
    return cycle.OptionsCycle(
        genius_id=a.genius_id,
        manquants=getattr(a, "manquants", False),
        echecs=getattr(a, "echecs", False),
        tout=getattr(a, "tout", False),
        inclure_desactives=getattr(a, "inclure_desactives", False),
        sans_delais=getattr(a, "sans_delais", False),
        disco=options_disco(a) if etape == "disco" else discographie.OptionsDisco(),
        identite=options_identite(a) if etape == "identite" else identite.OptionsIdentite(),
        credits=options_credits(a) if etape == "credits" else credits.OptionsCredits(),
        enrich=options_enrich(a) if etape == "enrich" else enrichissement.OptionsEnrich(),
        streams=options_streams(a) if etape == "streams" else streams.OptionsStreams(),
        certifs_sources=(
            _liste(a.sources) or certifs.SOURCES_PAR_ARTISTE
            if etape == "certifs"
            else certifs.SOURCES_PAR_ARTISTE
        ),
    )


def code_de(bilan) -> int:
    return COMPLET if bilan.complete else PARTIEL


# ── Exécution ────────────────────────────────────────────────────────────────
def _hooks() -> Hooks:
    # Progression par défaut (muette) : `Hooks` la raconte déjà en console,
    # espacée — imprimer chaque morceau ici la doublait (cf. `utils/logger`).
    lien = lien_run.depuis_l_environnement()
    if lien is None:
        return Hooks(should_stop=lifecycle.stop_requested)
    # Lancé par le superviseur du gestionnaire de tâches : progression publiée
    # dans `taches.db`, arrêt demandé lu au même endroit (en plus du Ctrl-C).
    return Hooks(
        progress=lien.progress,
        should_stop=lambda: lifecycle.stop_requested() or lien.arret_demande(),
    )


def _configurer_console(a: argparse.Namespace) -> None:
    """Récit seul par défaut ; `-v` = tout l'INFO de tous les modules."""
    configurer_journaux(console="tout" if a.verbeux else "recit")
    archiver_au_demarrage()


def _installer_ctrl_c() -> None:
    etat = {"n": 0}

    def handler(signum, frame):
        etat["n"] += 1
        if etat["n"] == 1:
            print("\n⏹️ Arrêt demandé — fin du morceau en cours, puis bilan…", flush=True)
            lifecycle.request_stop()
        else:
            print("\n⛔ Second Ctrl-C : sortie immédiate.", flush=True)
            raise KeyboardInterrupt

    signal.signal(signal.SIGINT, handler)


def _fermer(runtime: Runtime) -> None:
    """Le même ordre que `MainWindow._on_closing` — `services.runtime.fermer`,
    partagé avec la GUI PyQt6."""
    fermer(runtime)


def deezer_ambigu():
    from src.services.deezer_identite import ArtisteDeezerAmbigu

    return ArtisteDeezerAmbigu


def _charger(runtime: Runtime, a: argparse.Namespace, *, creer: bool):
    if creer:
        return artiste.charger_ou_ajouter(runtime, a.nom, genius_id=a.genius_id)
    art = artiste.charger(runtime, a.nom)
    if art is None:
        raise SystemExit(f"Artiste {a.nom!r} absent de la base — `artiste add` d'abord.")
    return art


def _imprimer_bilan(titre: str, texte: str) -> None:
    print(f"\n──── {titre} ────\n{texte}\n", flush=True)


def _json_de_l_audit(a: argparse.Namespace) -> str | None:
    """Où garder l'audit : `--json`, sinon un fichier daté pour la base entière
    (~30 min de calcul, perdues sans lui) ; rien pour un audit d'artistes nommés."""
    if a.json or a.noms:
        return a.json
    from pathlib import Path

    from src.config import DATA_PATH

    return str(Path(DATA_PATH) / "diagnostics" / f"audit_{datetime.now():%Y-%m-%d_%H%M%S}.json")


def _executer_audit(a: argparse.Namespace, runtime: Runtime) -> int:
    """Audit à la demande ; `--comparer` rend 4 si une famille a monté."""
    import json
    from pathlib import Path

    from src.services import audit
    from src.services.audit_au_fil import chemin_partiel

    sortie = _json_de_l_audit(a)
    try:
        resultat = audit.auditer(
            runtime.data_manager,
            a.noms or None,
            persistance=not a.sans_persistance,
            revue=not a.sans_revue,
            partiel=chemin_partiel(Path(sortie)) if sortie else None,
        )
    except ValueError as e:
        print(f"❌ {e}")
        return ERREUR
    reference = json.loads(Path(a.comparer).read_text(encoding="utf-8")) if a.comparer else None
    print(audit.tableau(resultat, reference))
    if a.detail:
        print(audit.detail(resultat, a.detail))
    if sortie:
        Path(sortie).parent.mkdir(parents=True, exist_ok=True)
        Path(sortie).write_text(
            json.dumps(resultat.vers_dict(), ensure_ascii=False, indent=1), encoding="utf-8"
        )
        if not a.json:
            print(f"Audit gardé : {sortie}")
    return EN_HAUSSE if reference and audit.en_hausse(resultat, reference) else COMPLET


def _audit_de_fin(a: argparse.Namespace, runtime: Runtime, art, code: int) -> int:
    """L'audit de l'artiste après un run, comparé à son audit précédent
    (chantier B). Un run COMPLET qui fait monter une famille rend 4."""
    if getattr(a, "sans_audit", False) or art is None or getattr(art, "id", None) is None:
        return code
    from src.services import audit

    try:
        resultat, hausse, avait_ref = audit.apres_run(runtime.data_manager, art)
    except (ValueError, OSError, sqlite3.Error, SQLAlchemyError) as e:
        logger.warning(f"Audit de fin de run impossible : {e}")
        return code
    _imprimer_bilan("Audit des données", audit.resume_fin_de_run(resultat, hausse, avait_ref))
    return EN_HAUSSE if (hausse and avait_ref and code == COMPLET) else code


def executer(a: argparse.Namespace, runtime: Runtime) -> int:
    """La commande, puis — pour une étape sur un artiste — l'audit de fin."""
    if a.commande == "audit":
        return _executer_audit(a, runtime)
    code, art = _executer_commande(a, runtime)
    if art is not None:
        code = _audit_de_fin(a, runtime, art, code)
    return code


def _executer_sorties(a: argparse.Namespace, runtime: Runtime, hooks: Hooks) -> int:
    """La tâche planifiée d'une sortie : dates RELUES, puis la file."""
    from src.services import sorties as service
    from src.taches import sorties
    from src.taches.stockage import Stockage, chemin_par_defaut

    lien = lien_run.depuis_l_environnement()
    stockage = lien.stockage if lien else Stockage(chemin_par_defaut())
    if a.rattraper:
        return _rattraper_les_sorties(runtime, stockage, appliquer=a.apply)
    if not a.nom or not a.fiches:
        print("❌ sorties : donner un artiste et --fiches, ou --rattraper")
        return ERREUR
    art = _charger(runtime, a, creer=False)
    voulues = {int(i) for i in _liste(a.fiches)}
    ecartees = runtime.disabled.load_disabled_tracks(art.name)
    # Fusionnée, supprimée ou désactivée depuis : elle n'attend plus rien.
    tracks = [t for t in art.tracks if t.id in voulues and t.id not in ecartees]
    dates = service.dates_de_sortie(runtime, tracks, relire=True, should_stop=hooks.should_stop)
    if hooks.should_stop():
        print("⏹️ Arrêt demandé : rien n'est mis en file")
        return PARTIEL
    plan = sorties.planifier(dates, datetime.now(), passage=a.passage)
    _dire_les_sorties(art, tracks, plan)
    sorties.mettre_en_file(stockage, art.name, plan)
    return COMPLET


def _rattraper_les_sorties(runtime: Runtime, stockage, *, appliquer: bool) -> int:
    """Les fiches à paraître nées avant la règle : une tâche planifiée chacune (par
    artiste et par jour). À blanc sans `--apply` ; une fiche déjà planifiée est sautée."""
    from src.services import sorties as service
    from src.taches import sorties

    maintenant = datetime.now()
    n = 0
    for nom, fiches in service.fiches_a_paraitre(runtime, maintenant).items():
        deja = sorties.deja_planifiees(stockage, nom)
        fiches = [f for f in fiches if f.id not in deja]
        if not fiches:
            continue
        titres = {f.id: f.title for f in fiches}
        plan = sorties.planifier(service.dates_de_sortie(runtime, fiches), maintenant)
        n += len(fiches)
        for (jour, _), ids in sorted(plan.plus_tard.items()):
            print(f"{jour:%d/%m/%Y}  {nom} — {', '.join(titres[i] for i in ids)}")
        if plan.maintenant:
            print(f"maintenant  {nom} — {', '.join(titres[i] for i in plan.maintenant)}")
        if appliquer:
            sorties.mettre_en_file(stockage, nom, plan)
    fait = (
        "planifiée(s)" if appliquer else "à planifier (à blanc : --apply pour les mettre en file)"
    )
    print(f"{n} fiche(s) {fait}")
    return COMPLET


def _planifier_les_sorties(runtime: Runtime, art, etapes: dict, hooks: Hooks) -> None:
    """Après une discographie lancée par le gestionnaire de tâches : les morceaux
    qu'elle a créés reçoivent leur run ciblé, tout de suite ou à leur sortie."""
    from src.services import sorties as service
    from src.taches import sorties

    lien = lien_run.depuis_l_environnement()
    disco = etapes.get("disco")
    if lien is None or disco is None or art is None:
        return
    tracks = service.fiches_creees(
        art, disco.ids_avant, runtime.disabled.load_disabled_tracks(art.name)
    )
    if not tracks:
        return
    if hooks.should_stop():
        print(f"⏹️ Arrêt demandé : {len(tracks)} nouveau(x) morceau(x) sans run planifié")
        return
    plan = sorties.planifier(
        service.dates_de_sortie(runtime, tracks),
        datetime.now(),
        deja_traites=all(e in etapes for e in sorties.ETAPES),
    )
    _dire_les_sorties(art, tracks, plan)
    sorties.mettre_en_file(lien.stockage, art.name, plan)


def _executer_veille(a: argparse.Namespace, runtime: Runtime, hooks: Hooks) -> int:
    """`veille certifs|nouveautes|audit` : lit, puis met en file (`taches.veille`)."""
    from src.services import veille as service
    from src.taches import veille
    from src.taches.stockage import Stockage, chemin_par_defaut

    lien = lien_run.depuis_l_environnement()
    maintenant = datetime.now()
    code = COMPLET
    if a.quoi == "certifs":
        trouve = service.certifs_perimees()
        lignes = [f"Base à mettre à jour : {s}" for s in trouve]
    elif a.quoi == "nouveautes":
        trouve, muets = service.titres_absents(
            runtime, should_stop=hooks.should_stop, progress=hooks.progress
        )
        lignes = [f"{nom} : {len(pages)} titre(s) absent(s)" for nom, pages in trouve.items()]
        if muets:
            lignes.append(f"⚠ {muets} artiste(s) sans réponse de Genius")
            code = PARTIEL
    else:
        trouve = service.fiches_a_rattraper(runtime.data_manager.db_path)
        lignes = [f"{etape} {nom} : {len(ids)} fiche(s)" for (etape, nom), ids in trouve.items()]
    _imprimer_bilan(f"Veille — {a.quoi}", "\n".join(lignes) or "rien à faire")
    if a.a_blanc:
        return code
    if hooks.should_stop():
        print("⏹️ Arrêt demandé : rien n'est mis en file")
        return PARTIEL
    stockage = lien.stockage if lien else Stockage(chemin_par_defaut())
    if a.quoi == "certifs":
        veille.certifs(stockage, trouve)
    elif a.quoi == "nouveautes":
        veille.nouveautes(stockage, trouve, maintenant)
    else:
        noms = runtime.data_manager.get_artist_names()
        veille.rattrapages(stockage, trouve, maintenant, noms)
    return code


def _dire_les_certifs(hooks: Hooks):
    """La progression d'un script de certifs : au journal du run et à la file."""

    def dire(ligne: str) -> None:
        _progres(ligne)
        hooks.progress(0, 0, ligne, "Certifications")

    return dire


def _poser_en_file(runtime: Runtime, stockage, avant: set, sources: list[str]) -> None:
    """La pose d'une MàJ lancée par le gestionnaire : une tâche par artiste crédité.
    La MàJ ne fait que télécharger, elle n'écrit pas la base et peut donc tourner
    pendant un run ; la pose attend son tour d'écrivain, contrôlée et auditée."""
    from src.taches.client import mettre_en_file
    from src.taches.modele import Origine

    noms = certifs.artistes_a_reposer(runtime, avant, sources or None)
    for nom in noms:
        mettre_en_file(stockage, ["certifs", "apply", nom], origine=Origine.REGLE)
    if noms:
        _imprimer_bilan("Certifs — pose des nouvelles, en file", ", ".join(noms))


def _poser_les_nouvelles(runtime: Runtime, avant: set, sources: list[str]) -> None:
    """Après une MàJ : en file si le gestionnaire l'a lancée, sinon tout de suite (une
    source aboutie suffit)."""
    lien = lien_run.depuis_l_environnement()
    if lien is not None:
        _poser_en_file(runtime, lien.stockage, avant, sources)
        return
    poses = certifs.reposer_apres_maj(runtime, avant, progres=print)
    if poses:
        _imprimer_bilan("Certifs — pose des nouvelles", "\n".join(poses))


def _executer_maintenance(a: argparse.Namespace, runtime: Runtime, hooks: Hooks) -> int:
    """`certifs nettoyer|combler <source>` (`services.certifs_maintenance`)."""
    from src.services import certifs_maintenance as maintenance

    if a.action == "nettoyer":
        constat = maintenance.nettoyer(a.source, appliquer=not a.a_blanc)
        _imprimer_bilan(constat.resume, constat.texte)
        return COMPLET if constat.ok else ERREUR
    plan = maintenance.plan_de_rattrapage(a.source, maintenance.valider(a.source).trous)
    if a.a_blanc or not plan.commandes:
        _imprimer_bilan(f"Certifs — trous de {a.source}", plan.apercu)
        return COMPLET
    avant = certifs.cles_du_corpus()
    bilan = maintenance.rattraper(
        a.source,
        plan.commandes,
        progres=_dire_les_certifs(hooks),
        should_stop=hooks.should_stop,
    )
    _imprimer_bilan(f"Certifs — trous de {a.source}", "\n".join(bilan.lignes))
    _poser_les_nouvelles(runtime, avant, [a.source])
    return code_de(bilan)


def _dire_les_sorties(art, tracks, plan) -> None:
    titres = {t.id: t.title for t in tracks}
    lignes = [f"{len(tracks)} morceau(x), {len(plan.maintenant)} à traiter maintenant"]
    if plan.a_dater:
        lignes.append(
            "À dater (aucun run planifié) : " + ", ".join(titres[i] for i in plan.a_dater)
        )
    _imprimer_bilan(f"Nouveaux morceaux — {art.name}", "\n".join(lignes))


def _executer_commande(a: argparse.Namespace, runtime: Runtime) -> tuple[int, object]:
    """Rend (code, artiste à auditer ou None)."""
    hooks = _hooks()
    deplaces = _drapeaux_deplaces(a)
    if deplaces:
        print(
            f"❌ {', '.join(deplaces)} : déplacé vers l'étape Identité (2026-09-28) — "
            f"python -m src.cli identite {a.nom} {' '.join(deplaces)}"
        )
        return ERREUR, None
    if a.commande == "fin-de-run":
        return COMPLET, None  # tout est dans le `finally` de `main`

    if a.commande == "sorties":
        return _executer_sorties(a, runtime, hooks), None

    if a.commande == "veille":
        return _executer_veille(a, runtime, hooks), None

    if a.commande == "artiste":
        if a.sans_genius:
            if not a.deezer_id or a.genius_id:
                print("❌ --sans-genius exige --deezer-id, et exclut --genius-id")
                return ERREUR, None
            try:
                art = artiste.ajouter_sans_genius(
                    runtime,
                    a.nom,
                    deezer_id=a.deezer_id,
                    spotify_id=a.spotify_artist_id,
                    discogs_id=a.discogs_artist_id,
                )
            except artiste.AjoutRefuse as e:
                print(f"❌ {e}")
                return ERREUR, None
        else:
            art = _charger(runtime, a, creer=True)
        identite_ = (
            f"ID Genius {art.genius_id}"
            if art.genius_id
            else f"sans page Genius (Deezer {art.deezer_id})"
        )
        print(f"✅ {art.name} — {identite_} — {len(art.tracks)} morceau(x) en base")
        return COMPLET, None

    if a.commande == "certifs" and a.action == "update":
        avant = certifs.cles_du_corpus()
        dire = _dire_les_certifs(hooks)
        bilan = certifs.mettre_a_jour(
            [s.upper() for s in a.sources] or None, should_stop=hooks.should_stop, progres=dire
        )
        _imprimer_bilan("Certifs — mise à jour globale", "\n".join(bilan.lignes))
        _poser_les_nouvelles(runtime, avant, a.sources)
        return code_de(bilan), None

    if a.commande == "certifs" and a.action in ("nettoyer", "combler"):
        return _executer_maintenance(a, runtime, hooks), None

    if a.commande == "certifs" and a.action == "noms":
        bilan = certifs.rechercher_artiste(
            a.noms,
            sources=_liste(a.sources),
            progres=_dire_les_certifs(hooks),
            should_stop=hooks.should_stop,
            artiste=a.artiste,
        )
        _imprimer_bilan("Certifs — recherche par noms", bilan.rapport)
        return code_de(bilan), None

    if a.commande == "certifs" and a.action == "apply":
        art = _charger(runtime, a, creer=False)
        bilan = certifs.appliquer(runtime, art)
        _imprimer_bilan("Certifs — application", bilan.rapport)
        return code_de(bilan), art

    if a.commande == "deezer":
        return _executer_deezer(a, runtime, hooks), None

    if a.commande == "kworb":
        return _rejouer_kworb(a, runtime), None

    if a.commande == "revue":
        # `--corriger` ÉCRIT : il se termine par l'audit de l'artiste, comme une
        # étape (2026-11-20 : la règle C appliquée par `revue` ne l'avait pas) ;
        # le simple compte du panneau ne s'audite pas.
        code, art = _executer_revue(a, runtime)
        return code, (art if a.corriger else None)

    if a.commande == "echecs":
        return _executer_echecs(a, runtime), None

    if a.commande == "cycle":
        options = options_cycle(a)
        bilan = cycle.run(runtime, a.nom, options, hooks)
        art = artiste.charger(runtime, a.nom)
        for etape, b in bilan.etapes.items():
            _imprimer_bilan(etape, cycle.resume_etape(etape, b, options, art))
        _imprimer_bilan("Cycle", cycle.resume(bilan, options))
        _planifier_les_sorties(runtime, art, bilan.etapes, hooks)
        ambigu = _deezer_ambigu(bilan.etapes.get("identite"))
        return (AMBIGU if ambigu else code_de(bilan)), art

    # Une étape seule : le cycle restreint à elle, avec les MÊMES règles.
    etape = "certifs" if a.commande == "certifs" else a.commande  # certifs → action "search"
    options = options_etape_seule(a, etape)
    art = _charger(runtime, a, creer=(etape == "disco"))
    b = cycle.executer_etape_seule(runtime, art, etape, options, hooks)
    _imprimer_bilan(etape, cycle.resume_etape(etape, b, options, art))
    _planifier_les_sorties(runtime, art, {etape: b}, hooks)
    if etape == "identite" and _deezer_ambigu(b):
        return AMBIGU, art
    return code_de(b), art


def _deezer_ambigu(b) -> bool:
    """L'étape Identité ne LÈVE pas sur un homonyme Deezer (les couches
    suivantes tournent quand même) : la CLI liste les candidats et rend 3."""
    catalogue = getattr(b, "catalogue", None)
    candidats = getattr(getattr(catalogue, "ecarts", None), "ambigu", None)
    if not candidats:
        return False
    print("❓ Artiste Deezer ambigu. Candidats (trancher avec --deezer-id) :")
    for c in candidats:
        print(f"   • {c.id}  {c.name}  ({c.nb_album} disques, {c.nb_fan} fans, {c.detail})")
    return True


def _executer_revue(a: argparse.Namespace, runtime: Runtime) -> tuple[int, object]:
    """Le compte du panneau « À trancher » (zéro réseau) ; `--corriger` applique
    les corrections à preuve formelle, comme en fin de run. Rend (code, artiste)."""
    from src.services import revue, revue_auto

    art = _charger(runtime, a, creer=False)
    if a.corriger:
        bilan = revue_auto.corriger(runtime.data_manager, art)
        texte = "\n".join(bilan.appliquees + [f"❌ {e}" for e in bilan.echecs])
        _imprimer_bilan("À trancher — corrections automatiques", texte or "rien à corriger")
    r = revue.analyser(runtime.data_manager, art)
    libelles = {d.code: f"{d.icone} {d.libelle}" for d in revue.tous_les_detecteurs()}
    lignes = []
    for nature, titre in revue.NATURES.items():
        cas = [c for c in r.actifs if c.nature == nature]
        lignes.append(f"── {titre} ({len(cas)}) ──")
        lignes += [
            f"{n:5}  {libelles.get(code, code)}"
            + ("  (formel : corrigé en fin de run)" if code in revue.CODES_FORMELS else "")
            for code, n in sorted(revue.par_detecteur(cas).items(), key=lambda x: -x[1])
        ]
    compte = revue.par_nature(r.actifs)
    lignes.append(
        f"\n{compte[revue.DECISION]} cas à trancher ({compte[revue.RUN]} à faire par un run, "
        f"{compte[revue.INFORMATION]} pour information), {len(r.masques)} marqué(s) normal(aux)"
    )
    _imprimer_bilan(f"À trancher — {art.name}", "\n".join(lignes))
    return COMPLET, art


def _commandes_de_reprise(nom: str, lignes: list[dict]) -> list[str]:
    """PUR. Les commandes qui retentent ces échecs, selon le flux où ils sont nés.
    `identite` et `streams` n'ont pas `--echecs` : ils visent leurs fiches."""
    from src.observability.registry import Flow

    fiches: dict[str, set[int]] = {}
    for r in lignes:
        fiches.setdefault(str(r["flow"]), set()).add(r["track_id"])
    commandes = []
    if set(fiches) - {Flow.IDENTITY.value, Flow.STREAMS.value}:
        commandes += [f'credits "{nom}" --echecs', f'enrich "{nom}" --echecs']
    for flux, etape in ((Flow.IDENTITY.value, "identite"), (Flow.STREAMS.value, "streams")):
        if flux in fiches:
            ids = ",".join(str(i) for i in sorted(fiches[flux]))
            commandes.append(f'{etape} "{nom}" --fiches {ids}')
    return commandes


def _executer_echecs(a: argparse.Namespace, runtime: Runtime) -> int:
    """Ce qui attend d'être retenté (zéro réseau) : par source, les morceaux
    dont le dernier appel a échoué sans qu'aucune réponse soit venue depuis."""
    from src.observability.repository import SourceUsageRepository

    art = _charger(runtime, a, creer=False)
    titres = {t.id: t.title for t in art.tracks if t.id is not None}
    lignes = SourceUsageRepository(runtime.data_manager.engine).echecs_suivis(track_ids=titres)
    par_source: dict[str, list[dict]] = {}
    for r in lignes:
        par_source.setdefault(r["source_key"], []).append(r)
    sortie = []
    for source, rs in sorted(par_source.items(), key=lambda x: -len(x[1])):
        sortie.append(f"{source} — {len(rs)} morceau(x)")
        for r in rs[:15]:
            sortie.append(
                f"   • {titres[r['track_id']]}  [{r['issue']}"
                + (f" ×{r['n_echecs']}" if r["n_echecs"] > 1 else "")
                + f", {str(r['dernier_echec'])[:16]}]  {r['message'] or ''}".rstrip()
            )
        if len(rs) > 15:
            sortie.append(f"   … et {len(rs) - 15} autre(s)")
    if lignes:
        sortie.append("\nRetenter :")
        sortie.extend(f"   {c}" for c in _commandes_de_reprise(art.name, lignes))
    _imprimer_bilan(f"Échecs en attente — {art.name}", "\n".join(sortie) or "aucun")
    return COMPLET


def _executer_deezer(a: argparse.Namespace, runtime: Runtime, hooks) -> int:
    """Rapport des écarts Deezer ; `--creer` écrit ce qui est coché d'office
    (élargi par `--versions` / `--apparitions`). L'artiste doit être en base."""
    from src.concurrency import async_loop
    from src.observability import source_usage
    from src.observability.registry import Flow
    from src.services import deezer_identite, ecarts_deezer

    art = _charger(runtime, a, creer=False)
    if a.rejeu:
        return _rejouer_deezer(a, runtime, art)
    enricher = runtime.data_enricher
    with source_usage.run_scope(Flow.DISCO, artist_id=art.id):
        deezer_id = async_loop.run_sync(
            deezer_identite.resoudre_async(
                enricher.deezer_client,
                enricher.http,
                runtime.data_manager,
                art,
                force_id=a.deezer_id,
            )
        )
        bilan = ecarts_deezer.detecter(
            runtime,
            art,
            deezer_id=deezer_id,
            should_stop=hooks.should_stop,
            genius_api=runtime.genius_api,
        )
        ecarts_deezer.rattacher_liens_confirmes(
            runtime.data_manager, art, bilan, should_stop=hooks.should_stop
        )
        _imprimer_bilan("Deezer — écarts de discographie", ecarts_deezer.resume(bilan, art.name))
        if a.creer:
            choisis = [
                e
                for e in bilan.ecarts
                if e.coche
                or (a.versions and e.nature == "version")
                or (a.apparitions and e.nature == "apparition")
            ]
            client, http = enricher.deezer_client, enricher.http
            comptes = ecarts_deezer.creer_lignes(
                runtime.data_manager,
                art,
                choisis,
                lire_piste=lambda tid: async_loop.run_sync(client.get_track_async(http, tid)),
            )
            _imprimer_bilan("Deezer — création", "\n".join(comptes) or "rien à créer")
    return code_de(bilan)


def _rejouer_deezer(a: argparse.Namespace, runtime: Runtime, art) -> int:
    """Les écarts Deezer de l'artiste rejoués HORS LIGNE depuis le brut gardé
    (chantier E) : aucun appel réseau, aucune écriture — l'ID Deezer de
    l'artiste doit déjà être en base. Sert à juger une règle changée."""
    import json

    from src.concurrency import async_loop
    from src.persistence import brut
    from src.services import ecarts_deezer

    deezer_id = a.deezer_id or art.deezer_id
    if not deezer_id:
        print(f"❌ {art.name} : aucun ID Deezer en base — un run Deezer d'abord")
        return ERREUR
    enricher = runtime.data_enricher
    with brut.rejeu() as compte:
        bilan = async_loop.run_sync(
            ecarts_deezer.detecter_async(
                enricher.deezer_client,
                enricher.http,
                runtime.data_manager,
                art,
                deezer_id=int(deezer_id),
            )
        )
    _imprimer_bilan("Deezer — écarts REJOUÉS hors ligne", ecarts_deezer.resume(bilan, art.name))
    lignes = [f"{compte['servies']} réponse(s) servie(s) depuis le brut"]
    if compte["absentes"]:
        lignes.append(
            f"{len(compte['absentes'])} absente(s) — jamais lues depuis que le brut est gardé :"
        )
        lignes += [f"   {x}" for x in compte["absentes"][:10]]
    _imprimer_bilan("Brut", "\n".join(lignes))
    if a.sortie:
        ecarts = sorted(
            (ecarts_deezer.ecart_vers_dict(e) for e in bilan.ecarts),
            key=lambda d: json.dumps(d, sort_keys=True, default=str),
        )
        with open(a.sortie, "w", encoding="utf-8") as f:
            json.dump(ecarts, f, ensure_ascii=False, indent=1, sort_keys=True, default=str)
        print(f"→ {a.sortie}")
    return COMPLET if not compte["absentes"] else PARTIEL


def _rejouer_kworb(a: argparse.Namespace, runtime: Runtime) -> int:
    """Le rapprochement ligne Kworb → fiche rejoué HORS LIGNE (chantier E) :
    la page et les lectures d'identité Spotify viennent du brut, rien n'est
    écrit. Sert à juger une règle changée (`--sortie` avant / après)."""
    import json
    from collections import Counter

    from src.persistence import brut
    from src.utils import update_kworb

    art = _charger(runtime, a, creer=False)
    with brut.rejeu() as compte:
        lignes = update_kworb.rapprochements(art, runtime.data_manager)
    if lignes is None:
        print(f"❌ {art.name} : aucune page Kworb dans le brut (ou pas d'ID Spotify d'artiste)")
        return ERREUR
    vias = Counter(
        x["via"] or ("rendition" if x["rendition_de"] else x["motif"] or "aucun") for x in lignes
    )
    resume = [f"{len(lignes)} ligne(s) : " + ", ".join(f"{k} {n}" for k, n in vias.most_common())]
    resume.append(f"{compte['servies']} réponse(s) servie(s) depuis le brut")
    if compte["absentes"]:
        resume.append(
            f"{len(compte['absentes'])} lecture(s) d'identité absente(s) du brut — "
            "leurs lignes sont jugées sans elles"
        )
    _imprimer_bilan("Kworb — rapprochements REJOUÉS hors ligne", "\n".join(resume))
    if a.sortie:
        with open(a.sortie, "w", encoding="utf-8") as f:
            json.dump(lignes, f, ensure_ascii=False, indent=1, sort_keys=True)
        print(f"→ {a.sortie}")
    return COMPLET if not compte["absentes"] else PARTIEL


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    _configurer_console(a)
    if a.commande == "taches":
        # Le gestionnaire de tâches ne parle qu'à `taches.db` : ni Runtime, ni
        # base musicale (le superviseur lance les runs en sous-processus).
        return taches_client.main(a)
    _installer_ctrl_c()
    runtime = Runtime.build()
    # Persistance de l'usage des sources (sans elle, les verdicts sont jetés).
    usage_repository.attach(runtime.data_manager.engine)
    try:
        with _tenir_la_base(a, runtime, argv if argv is not None else sys.argv[1:]):
            return executer(a, runtime)
    except ecrivain.BaseOccupee as e:
        print(f"❌ {e} Rien n'est lancé.")
        return ERREUR
    except deezer_ambigu() as amb:
        print(f"❓ Artiste Deezer {amb.nom!r} ambigu. Candidats :")
        for c in amb.candidats:
            print(f"   • {c.id}  {c.name}  ({c.nb_album} disques, {c.nb_fan} fans, {c.detail})")
        if not amb.candidats:
            print("   (aucun homonyme exact) — donne --deezer-id")
        return AMBIGU
    except artiste.ArtisteAmbigu as amb:
        print(f"❓ Artiste {amb.nom!r} introuvable par slug Genius. Candidats :")
        for c in amb.candidats:
            print(f"   • {c.name}  (--genius-id {c.genius_id})")
        if not amb.candidats:
            print(
                "   (aucun) — vérifie l'orthographe ou donne --genius-id ; sans page Genius : "
                f"artiste add {amb.nom!r} --sans-genius --deezer-id <ID>"
            )
        return AMBIGU
    except SystemExit as e:
        if isinstance(e.code, str):
            print(f"❌ {e.code}")
            return ERREUR
        raise
    except KeyboardInterrupt:
        print("⛔ Interrompu.")
        return PARTIEL
    except Exception:
        logger.exception("Échec de la commande")
        return ERREUR
    finally:
        # Sous le superviseur, la fin de run est DIFFÉRÉE : faite une fois par
        # lot par la commande `fin-de-run` (plan du gestionnaire de tâches, P1).
        complete = a.commande == "fin-de-run" or not lien_run.fin_de_run_differee()
        if complete:
            _exporter_decisions(runtime)
        _fermer(runtime)
        if complete:
            _sauvegarder_brut()
            _copier_sauvegardes_hors_disque()


def _tenir_la_base(a: argparse.Namespace, runtime: Runtime, argv: list[str]):
    """Le verrou d'écrivain, pour une commande qui écrit (`persistence.ecrivain`).
    L'audit n'en prend pas : il écrit puis annule, et ne garde rien en mémoire."""
    from src.taches.modele import Tache, artiste_de
    from src.taches.ressources import ECRITURE, ressources_de

    args = tuple(x for x in argv if x not in ("-v", "--verbeux"))
    ecrit = ECRITURE in ressources_de(args) and a.commande != "audit"
    if (
        args[:2] in (("certifs", "update"), ("certifs", "combler"))
        and lien_run.depuis_l_environnement() is None
    ):
        ecrit = True  # hors du gestionnaire, elle pose elle-même
    if not ecrit:
        return contextlib.nullcontext()
    return ecrivain.tenir(
        runtime.data_manager.db_path,
        " ".join(args[:3]),
        artiste_de(Tache(args, "")),
        attente_s=ecrivain.ATTENTE_D_UN_GESTE_S,
    )


def _exporter_decisions(runtime: Runtime) -> None:
    """La sauvegarde versionnée des décisions humaines (`DECISIONS_DIR`), après
    TOUT run — un run interrompu a pu en écrire aussi. Ne lève pas."""
    from src.services import decisions

    ligne = decisions.exporter_en_fin_de_run(runtime.data_manager.engine)
    if ligne:
        print(ligne)


def _progres(ligne: str) -> None:
    """Progression des copies de fin de run, vidée tout de suite : le journal
    du run doit bouger pendant une copie longue vers le disque externe, sinon
    `scripts/lot_runs.py` déclare le run figé (« streams Django », 2026-10-30)."""
    print(ligne, flush=True)


def _sauvegarder_brut() -> None:
    """La copie hebdomadaire du brut (`BRUT_BACKUP_DIR`), après TOUT run et
    après la fermeture (le brut n'est plus écrit). Ne lève pas."""
    from src.persistence import brut_sauvegarde

    ligne = brut_sauvegarde.sauvegarder_en_fin_de_run(progres=_progres)
    if ligne:
        print(ligne)


def _copier_sauvegardes_hors_disque() -> None:
    """Le miroir hors disque des sauvegardes de la base
    (`BASE_BACKUP_EXTERNE_DIR`), après tout run. Ne lève pas."""
    from src.utils import sauvegardes_hors_disque

    ligne = sauvegardes_hors_disque.synchroniser_en_fin_de_run(progres=_progres)
    if ligne:
        print(ligne)


if __name__ == "__main__":
    sys.exit(main())
