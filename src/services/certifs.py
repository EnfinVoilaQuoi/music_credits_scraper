"""Certifications — mise à jour des magasins, recherche par artiste, application.

Extrait de `src/gui/certification_update_gui.py` (2026-09-14). Les scripts
`src/utils/update_<source>.py` tournent en SOUS-PROCESSUS (ils ont leur propre
`script_scope(Flow.CERTS)`) ; `MISES_A_JOUR` déclare UNE fois ce qu'il faut
lancer par source. La GUI n'affiche plus que ce qui sort d'ici.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import NamedTuple

from src.models import Artist
from src.services.runtime import Bilan, Runtime
from src.utils.cert_normalize import drapeau
from src.utils.logger import etape_de_flux, get_logger

logger = get_logger(__name__)

RACINE = Path(__file__).resolve().parents[2]
SCRIPTS = RACINE / "src" / "utils"

#: Sources qui s'interrogent PAR ARTISTE. BRMA n'en fait pas partie : tout
#: Ultratop est derrière Cloudflare sauf les pages par année — il contribue par
#: LECTURE du corpus, et on le DIT plutôt que de laisser croire à une requête.
SOURCES_PAR_ARTISTE: tuple[str, ...] = ("SNEP", "RIAA", "BPI")


class MiseAJour(NamedTuple):
    """Ce qu'il faut lancer pour mettre à jour une source.

    UNE déclaration, consommée par le bouton individuel, par « 🔄 Tout mettre à
    jour » et par la CLI. Avant elle, le global lançait les scripts SANS
    argument : BRMA et RIAA partaient en mode interactif, BPI affichait son aide
    en sortant en 0 (lot 6, 2026-09-10).
    """

    script: str
    args: tuple[str, ...] = ()
    #: Chrome de debug en REPLI d'un échec (RIAA : le headless passe, et un
    #: repli qui réussit dit que c'était un problème d'accès, pas un parseur).
    #: BRMA n'a PAS de drapeau : le Cloudflare d'ultratop fait boucler tout
    #: navigateur d'automation, le CDP y est la SEULE route — et c'est le script
    #: qui la pose (`ultratop_fetch.preparer_route_cdp`, 2026-09-17), plus la
    #: fenêtre. Un `cdp_amont` ici disait la même chose à un second endroit.
    repli_cdp: bool = False


MISES_A_JOUR: dict[str, MiseAJour] = {
    "SNEP": MiseAJour("update_snep.py"),
    "BRMA": MiseAJour("update_brma.py", ("--mode", "once", "--years-back", "2")),
    "RIAA": MiseAJour("update_riaa.py", ("--auto",), repli_cdp=True),
    "BPI": MiseAJour("update_bpi.py", ("--auto",)),
}


def ligne_bilan(source: str, code: int, sortie: str) -> str:
    """Une ligne de bilan par source, qui DIT si le script a échoué.

    La dernière ligne de sortie était reprise telle quelle, code de retour
    ignoré : un script planté produisait « SNEP : <dernière ligne quelconque> »,
    indiscernable d'un succès.
    """
    derniere = (sortie.strip().splitlines()[-1:] or ["ok"])[0]
    return (
        f"{source} : {derniere}" if code == 0 else f"{source} : ❌ ÉCHEC (code {code}) — {derniere}"
    )


def ligne_brma(certs: Iterable[dict], fraicheur: dict | None = None) -> str:
    """BRMA dans le bilan d'une recherche par artiste : ce que DIT le corpus local.

    Ultratop n'a pas de recherche par artiste ; on lit le corpus balayé année par
    année. Une absence y vaut donc ce que vaut le corpus — d'où sa date — et un
    corpus ABSENT n'est pas une absence de certification mais un échec : il n'y a
    rien eu à lire. Avant le 2026-10-01 la ligne disait « corpus local » sans
    dire ce qu'on y avait trouvé, ni même s'il existait.
    """
    if fraicheur is None:
        from src.enrichment.cert_source import BrmaCertificationSource

        fraicheur = BrmaCertificationSource().freshness()
    if not fraicheur["available"]:
        return "BRMA : ❌ corpus local absent (certif_brma.csv) — rien à lire"
    n = sum(1 for c in certs if c["body"] == "BRMA")
    date = str(fraicheur["last_global"] or "")[:10] or "date inconnue"
    if n:
        return f"BRMA : ✅ {n} certification(s) dans le corpus local (balayé le {date})"
    return (
        f"BRMA : ∅ aucune certification dans le corpus local (balayé le {date} ; "
        "Ultratop n'a pas de recherche par artiste)"
    )


def _rien(_: str) -> None:
    return None


class MajArretee(Exception):
    """Arrêt demandé pendant le script d'une source : il est tué, le reste ne part pas."""


def _jamais() -> bool:
    return False


def run_streaming(
    cmd: list[str],
    tag: str,
    env: dict | None = None,
    progres: Callable[[str], None] = _rien,
    should_stop: Callable[[], bool] = _jamais,
) -> tuple[int, str]:
    """Lance un script de certifs en RELAYANT sa sortie ligne à ligne.

    `subprocess.run(capture_output=True)` avalait tout jusqu'à la fin : pendant
    une MàJ RIAA de plusieurs minutes, rien ne s'affichait. Chaque ligne passe
    par le logger (console + fichier du jour) et, au plus toutes les 0,3 s, par
    `progres` (le bandeau GUI ne suit pas chaque ligne).

    `-u` est INDISPENSABLE : la sortie d'un Python dont stdout est un tuyau est
    bufferisée par blocs, et « relayer » l'aurait livrée d'un coup à la fin.

    `should_stop` est lu à chaque ligne : vrai, le script et ses navigateurs sont
    tués (`MajArretee`). Les corpus s'écrivent d'un bloc (`cert_store.ecrire_csv`),
    rien n'est coupé en deux.
    """
    proc = subprocess.Popen(
        [cmd[0], "-u", *cmd[1:]],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        cwd=RACINE,
        env=env,
    )
    lignes: list[str] = []
    dernier = 0.0
    with proc.stdout:
        for ligne in proc.stdout:
            ligne = ligne.rstrip()
            if not ligne:
                continue
            lignes.append(ligne)
            logger.info(f"[{tag}] {ligne}")
            if should_stop():
                from src.taches.gardes import tuer_arbre

                tuer_arbre(proc.pid)
                proc.wait()
                raise MajArretee(tag)
            maintenant = time.monotonic()
            if maintenant - dernier > 0.3:
                dernier = maintenant
                progres(f"{tag} : {ligne[:70]}")
    return proc.wait(), "\n".join(lignes)


def preparer_cdp() -> str | None:
    """Lance (ou retrouve) un Chrome de debug et rend son URL CDP."""
    try:
        from src.scrapers.cdp_chrome import ensure_cdp_chrome

        return ensure_cdp_chrome()
    except Exception:
        logger.exception("Préparation du Chrome de debug (CDP)")
        return None


def _env_cdp(url: str) -> dict:
    return {**os.environ, "GENIUS_CDP_URL": url}


def _relancer_via_cdp(
    nom: str,
    commande: list[str],
    tag: str,
    code: int,
    sortie: str,
    *,
    progres: Callable[[str], None],
    lancer: Callable[..., tuple[int, str]],
) -> tuple[int, str]:
    """Seconde tentative via Chrome après un échec headless (RIAA).

    UN seul chemin pour la MàJ globale et la recherche par artiste : la copie
    de la recherche ne loggait RIEN quand Chrome était introuvable et
    remplaçait la sortie headless par une sortie CDP même vide. Si le repli
    réussit, c'était un problème d'accès et non un parseur cassé.
    """
    progres(f"{nom} : échec en headless — seconde tentative via Chrome…")
    logger.warning(
        f"[{nom}] échec en headless, repli sur la route CDP "
        "(si elle réussit, c'était un problème d'accès et non un parseur cassé)"
    )
    url = preparer_cdp()
    if not url:
        logger.error(
            f"[{nom}] repli CDP impossible : Chrome introuvable "
            "(installe Google Chrome ou définis CHROME_PATH)"
        )
        return code, sortie
    code, sortie_cdp = lancer(commande, f"{tag} (CDP)", env=_env_cdp(url), progres=progres)
    return code, sortie_cdp or sortie


@etape_de_flux(
    "Mise à jour des certifs",
    sujet=lambda a, k: a[0] if a else k.get("nom", ""),
    verdict=lambda r: (r[0] == 0, f"code de sortie {r[0]}"),
)
def executer_maj(
    nom: str,
    *,
    progres: Callable[[str], None] = _rien,
    lancer: Callable[..., tuple[int, str]] | None = None,
    should_stop: Callable[[], bool] = _jamais,
) -> tuple[int, str]:
    """Met à jour UNE source, de façon SYNCHRONE. Rend (code, sortie).

    Séparé du worker pour que « Tout mettre à jour » et la CLI enchaînent les
    sources DANS UN SEUL fil (quatre sous-processus écrivant leurs CSV en même
    temps ne se surveillent pas l'un l'autre). Chaque script prépare sa propre
    route (BRMA lance son Chrome de debug et refuse de partir sans lui, code 1
    et motif en sortie) ; ici on ne fait que lancer et relayer.
    """
    lancer = lancer or partial(run_streaming, should_stop=should_stop)
    maj = MISES_A_JOUR[nom]
    script = SCRIPTS / maj.script
    if not script.exists():
        raise FileNotFoundError(f"Script non trouvé: {script}")
    commande = [sys.executable, str(script), *maj.args]

    progres(f"Mise à jour {nom} en cours...")
    code, sortie = lancer(commande, nom, env=None, progres=progres)

    if code != 0 and maj.repli_cdp:
        code, sortie = _relancer_via_cdp(
            nom, commande, nom, code, sortie, progres=progres, lancer=lancer
        )
    return code, sortie


@dataclass
class BilanCertifs(Bilan):
    #: Une ligne par source (`ligne_bilan`), dans l'ordre d'exécution.
    lignes: list[str] = field(default_factory=list)
    #: Recherche par artiste : le rapport complet (apport du run, répartition, récap).
    rapport: str = ""
    #: Application : morceaux certifiés.
    certifies: int = 0

    @property
    def echecs(self) -> list[str]:
        return [ligne for ligne in self.lignes if "❌" in ligne or "interrompu" in ligne]


@etape_de_flux("Mise à jour globale des certifs", sujet=lambda a, k: "")
def mettre_a_jour(
    noms: Iterable[str] | None = None,
    *,
    should_stop: Callable[[], bool] = lambda: False,
    progres: Callable[[str], None] = _rien,
) -> BilanCertifs:
    """MàJ GLOBALE des magasins, EN SÉRIE. Un run coupé ou une source en échec
    rendent `complete=False`."""
    bilan = BilanCertifs()
    for nom in list(noms) if noms else list(MISES_A_JOUR):
        if should_stop():
            bilan.lignes.append(f"{nom} : interrompu")
            bilan.interrompu(f"arrêt demandé avant {nom}")
            break
        try:
            code, sortie = executer_maj(nom, progres=progres, should_stop=should_stop)
            bilan.lignes.append(ligne_bilan(nom, code, sortie))
        except MajArretee:
            bilan.lignes.append(f"{nom} : interrompu")
            bilan.interrompu(f"arrêt demandé pendant {nom}")
            break
        except Exception as e:
            logger.exception(f"Mise à jour globale — {nom}")
            bilan.lignes.append(f"{nom} : ❌ {e}")
    if bilan.echecs and bilan.complete:
        bilan.interrompu(f"{len(bilan.echecs)}/{len(bilan.lignes)} source(s) en échec")
    return bilan


def cles_du_corpus() -> set[tuple]:
    """Les clés (`cle_certification`) de tout le corpus, relu des CSV clean."""
    from src.utils.cert_artist import cle_certification
    from src.utils.cert_matcher import get_cert_matcher, reset_cert_matcher

    reset_cert_matcher()
    return {cle_certification(e) for e in get_cert_matcher().toutes()}


def artistes_credites(
    nouvelles: Iterable[dict], noms_par_artiste: dict[str, list[str]]
) -> list[str]:
    """PUR. Les artistes qu'une certif `nouvelles` crédite EN TÊTE sous un de
    leurs noms d'audit — égalité exacte, comme l'audit `certif_non_reliee`
    (par mots contenus, « Swift » répondait à TAYLOR SWIFT)."""
    from src.utils.cert_normalize import normalize_text
    from src.utils.certification_enricher import interpretes_en_tete

    tetes: set[str] = set()
    for e in nouvelles:
        tetes |= {normalize_text(x) for x in interpretes_en_tete(e["artist_name"])}
    return [
        nom for nom, noms in noms_par_artiste.items() if tetes & {normalize_text(n) for n in noms}
    ]


def artistes_a_reposer(
    runtime: Runtime, avant: set[tuple], sources: Iterable[str] | None = None
) -> list[str]:
    """Les artistes de la base qu'une certif NOUVELLE du corpus (absente
    d'`avant`) crédite en tête. LECTURE seule. `sources` : ne compter que ces
    organismes — deux mises à jour peuvent tourner ensemble, chacune ne répond que
    de la sienne."""
    from src.utils.cert_artist import cle_certification
    from src.utils.cert_matcher import get_cert_matcher, reset_cert_matcher

    reset_cert_matcher()
    voulues = {s.upper() for s in sources} if sources else None
    nouvelles = [
        e
        for e in get_cert_matcher().toutes()
        if cle_certification(e) not in avant and (voulues is None or e["body"] in voulues)
    ]
    if not nouvelles:
        return []
    dm = runtime.data_manager
    noms_par_artiste = {}
    for nom in dm.get_artist_names():
        art = dm.get_artist_by_name(nom)
        if art is not None:
            noms_par_artiste[nom] = noms_d_audit_pour(runtime, art)[0]
    return artistes_credites(nouvelles, noms_par_artiste)


def reposer_apres_maj(
    runtime: Runtime, avant: set[tuple], progres: Callable[[str], None] = _rien
) -> list[str]:
    """Pose les certifs NOUVELLES du corpus chez les artistes qu'elles créditent.

    La mise à jour globale remplit le corpus pour tous, mais seule l'étape
    `certifs <nom>` d'un artiste pose ses certifs : une certif arrivée pendant
    le passage d'un autre attendait le prochain passage du sien (audit du
    2026-11-18 : 12 `certif_non_reliee` en erreur). La pose est hors ligne.
    Rend une ligne par artiste reposé. Sous le gestionnaire de tâches, la pose
    part en tâches `certifs apply <nom>` (`cli._poser_en_file`)."""
    from src.services import artiste

    lignes = []
    for nom in artistes_a_reposer(runtime, avant):
        art = artiste.charger(runtime, nom)
        if art is None:
            continue
        progres(f"Pose des certifs nouvelles : {nom}")
        b = appliquer(runtime, art)
        lignes.append(f"{nom} : {b.rapport or 'rien à poser'}")
    return lignes


def noms_de_recherche_pour(runtime: Runtime, artist: Artist) -> list[str]:
    """L'artiste, puis les formations sous lesquelles il est crédité.

    Seuls les liens `member_of` et `alias` CONFIRMÉS comptent : on cherche les
    certifications de l'artiste sous le nom de SES groupes, pas sous celui de
    ses membres. Une formation devinée par un rapprochement de noms n'a rien à
    faire dans une URL de recherche.

    Parmi les alias, seuls les noms de scène et les GRAPHIES servent
    (`formations.NATURES_DE_RECHERCHE`, 2026-09-23) : un état civil confirmé
    (« Malcolm McCormick ») n'est pas un nom de crédit discographique, et un
    indice de recherche est une faute de frappe — les deux fabriquent des faux
    positifs. Ils restent lus ailleurs (présence dans un collectif : les
    crédits d'écriture portent l'état civil).

    Un alias de moins de `ALIAS_LETTRES_MIN` lettres ou chiffres (« Em »,
    « M&M ») non plus : la RIAA balayait « Em » sans fin (2026-11-02). Une
    FORMATION au nom court (« MZ ») reste interrogée.
    """
    from src.utils.cert_artist import noms_de_recherche_de

    relations = []
    if artist.id:
        try:
            relations = runtime.data_manager.get_artist_relations(artist.id)
        except Exception:
            logger.exception("Formations indisponibles pour la recherche de certifs")
    return noms_de_recherche_de(artist.name, relations)


def artiste_interroge(runtime: Runtime, artist: Artist | None, noms: Iterable[str]) -> str | None:
    """Le nom en base à noter au registre des runs, si `noms` (saisis dans une
    fenêtre) couvrent TOUS les noms de recherche de l'artiste chargé ; None sinon :
    une recherche partielle, ou sur quelqu'un d'autre, n'est pas son run."""
    if artist is None:
        return None
    saisis = {n.casefold() for n in noms}
    attendus = {n.casefold() for n in noms_de_recherche_pour(runtime, artist)}
    return artist.name if attendus and attendus <= saisis else None


def noms_d_audit_pour(runtime: Runtime, artist: Artist) -> tuple[list[str], list[str]]:
    """Les noms sous lesquels auditer la discographie CHARGÉE de l'artiste, et
    les formations écartées de l'audit.

    Mêmes noms que la recherche (`noms_de_recherche_pour`), moins les
    COLLECTIFS — et les formations sans nature, qui n'élargissent rien : la
    discographie réunie n'en contient que les morceaux où l'artiste est
    présent, si bien que leurs autres certifs passeraient pour orphelines. Un
    GROUPE apporte tous ses morceaux, son nom s'audite donc contre la même
    discographie.
    """
    from src.utils.cert_artist import noms_d_audit_de

    relations = []
    if artist.id:
        try:
            relations = runtime.data_manager.get_artist_relations(artist.id)
        except Exception:
            logger.exception("Formations indisponibles pour l'audit des certifs")
    return noms_d_audit_de(artist.name, relations)


@etape_de_flux(
    "Recherche de certifs", sujet=lambda a, k: " ; ".join(a[0] if a else k.get("noms", []))
)
def rechercher_artiste(
    noms: list[str],
    *,
    sources: Iterable[str] = SOURCES_PAR_ARTISTE,
    progres: Callable[[str], None] = _rien,
    lancer: Callable[..., tuple[int, str]] | None = None,
    artiste: str | None = None,
    should_stop: Callable[[], bool] = _jamais,
) -> BilanCertifs:
    """Certifs d'un artiste sur les sources qui s'interrogent par artiste.

    `--artist` est RÉPÉTABLE sur les scripts : un seul sous-processus par
    source, quel que soit le nombre de noms. RIAA : headless d'abord, CDP en
    repli. Le magasin ayant changé sur disque, le matcher est reconstruit AVANT
    le bilan d'après (sinon il relirait l'état d'avant le run).

    `artiste` (nom en base) : chaque source qui ABOUTIT est notée dans le registre
    des runs par artiste (`cert_runs`) ; une source en échec ne l'est pas.

    `should_stop` est lu entre deux sources, comme dans `mettre_a_jour`.
    """
    from src.utils.cert_artist import (
        bilan_de,
        certifications,
        evolution,
        nouveautes,
        recap,
        repartition,
    )

    bilan = BilanCertifs()
    lancer = lancer or partial(run_streaming, should_stop=should_stop)
    if not noms:
        bilan.interrompu("aucun nom d'artiste")
        return bilan
    py = sys.executable
    etiquette = " + ".join(noms)
    args_noms = [a for nom in noms for a in ("--artist", nom)]
    certs_avant = certifications(noms)

    for source in sources:
        if should_stop():
            bilan.lignes.append(f"{source} : interrompu")
            break
        if source not in SOURCES_PAR_ARTISTE:
            bilan.lignes.append(f"{source} : pas de recherche par artiste (corpus local)")
            continue
        progres(f"{drapeau(source)} {source} : {etiquette}…")
        commande = [py, str(SCRIPTS / MISES_A_JOUR[source].script), *args_noms]
        tag = f"{source} {etiquette}"
        try:
            code, sortie = lancer(commande, tag, progres=progres)
            if code != 0 and MISES_A_JOUR[source].repli_cdp:
                code, sortie = _relancer_via_cdp(
                    source, commande, tag, code, sortie, progres=progres, lancer=lancer
                )
            ligne = ligne_bilan(source, code, sortie)
            bilan.lignes.append(ligne)
            if artiste and code == 0 and "❌" not in ligne:
                from src.utils.cert_runs import noter_run

                noter_run(artiste, source)
        except MajArretee:
            bilan.lignes.append(f"{source} : interrompu")
            break
        except Exception as e:
            # Boucle résiliente : une source qui tombe ne doit pas priver des
            # autres. Trace complète en dernier ressort.
            logger.exception(f"Récupération {source} par artiste")
            bilan.lignes.append(f"{source} : ❌ erreur ({e})")

    try:
        from src.utils.cert_matcher import reset_cert_matcher

        reset_cert_matcher()
    except Exception:
        logger.exception("Rafraîchissement du matcher")

    certs_apres = certifications(noms)
    bilan.lignes.append(ligne_brma(certs_apres))
    # Le rapport dit CE QU'ON A, pas seulement combien — et l'ÉCART d'abord :
    # « 12 certifications » se lit pareil qu'on en ait rapporté douze ou zéro.
    neuves = nouveautes(certs_avant, certs_apres)
    parts = [
        "\n".join(bilan.lignes),
        f"Apport de ce run : {evolution(bilan_de(certs_avant), bilan_de(certs_apres))}",
    ]
    if ligne := repartition(certs_apres, noms):
        parts.append(ligne)
    parts.append(recap(certs_apres, neuves))
    bilan.rapport = "\n\n".join(parts)
    if bilan.echecs:
        bilan.interrompu(f"{len(bilan.echecs)} source(s) en échec ou interrompue(s)")
    return bilan


def options_de_pose(dm, artist_id: int, nom: str) -> dict:
    """Les noms que la pose des certifs (`apply_certifications`) lit pour un
    artiste : alias, formations, et GROUPES (pas les collectifs), dont les
    certifs d'album sont aussi les siennes. Un seul calcul pour l'étape
    certifs, la discographie et `scripts/repair_certifications.py` : le script,
    sans les groupes, aurait retiré 2 512 certifs d'album (Outkast chez André
    3000, IAM chez Akhenaton ; 2026-12-07).

    Chaque nom s'y lit aussi SANS le suffixe de Genius : « DA Uzi (FRA) » est
    crédité « DA UZI » (2026-12-22 : 3 fiches certifiées sur 303)."""
    from src.utils.credit_normalize import display_name

    def avec_nom_de_credit(noms: set[str]) -> set[str]:
        return noms | {display_name(n) for n in noms} - {""}

    alias = avec_nom_de_credit(dm.noms_de_lartiste(artist_id, nom) | {nom}) - {nom}
    formations = avec_nom_de_credit(dm.noms_des_formations(artist_id))
    groupes = {
        rel.related_name
        for rel in dm.get_artist_relations(artist_id)
        if rel.kind == "member_of" and rel.formation == "groupe" and rel.related_name
    }
    return {
        "alias": tuple(sorted(alias)),
        "formations": tuple(sorted(formations)),
        "groupes": tuple(sorted(avec_nom_de_credit(groupes) & formations)),
    }


def _rematcher(dm, artist: Artist, bilan: BilanCertifs) -> None:
    """Rematche les certifs de l'artiste depuis les CSV clean, persiste, et
    note l'EMPREINTE de la règle (`regles`) : un changement de portier se
    rejouera seul au run suivant."""
    from src.services import regles
    from src.utils import certifs_projets
    from src.utils.cert_matcher import get_cert_matcher, reset_cert_matcher
    from src.utils.certification_enricher import apply_certifications

    reset_cert_matcher()
    options = options_de_pose(dm, artist.id, artist.name)
    bilan.certifies = apply_certifications(artist, artist.tracks, get_cert_matcher(), **options)
    # Les certifs d'ALBUM viennent des projets (e72) : la fiche hérite.
    certifs_projets.poser(dm, artist, artist.tracks, get_cert_matcher(), **options)
    for track in artist.tracks:
        dm.record_pending(track)
    oublies = dm.certifications_non_enregistrees(artist.tracks)
    if oublies:
        logger.error(
            f"Certifs recalculées mais NON enregistrées ({len(oublies)}): {', '.join(oublies[:8])}"
        )
        bilan.erreurs.extend(oublies)
    else:
        regles.marquer(dm, artist.name, "certifs")


def recalculer(dm, artist: Artist) -> str:
    """Le REJEU du portier des certifs (`regles.rejouer_perimes`) : le rematch
    seul, hors ligne, sans les corrections de fin de run (c'est elles qui
    l'appellent). Rend le compte rendu."""
    bilan = BilanCertifs()
    if not artist.tracks:
        return "aucun morceau chargé"
    _rematcher(dm, artist, bilan)
    return f"{bilan.certifies} morceau(x) certifié(s)"


@etape_de_flux("Application des certifs")
def appliquer(runtime: Runtime, artist: Artist) -> BilanCertifs:
    """Rematche les certifs de l'artiste depuis les CSV clean puis persiste (E7h).

    Offline (matcher en mémoire) ; `reset_cert_matcher` pour repartir des CSV
    fraîchement mis à jour. `record_pending` et non `save_track` : seules les
    colonnes de certifs sont concernées, et le save complet ne savait pas
    RETIRER une certification devenue caduque.
    """
    bilan = BilanCertifs()
    if not artist.tracks:
        bilan.interrompu("aucun morceau chargé")
        return bilan
    _rematcher(runtime.data_manager, artist, bilan)
    # Une certification d'un autre titre, datée avant la sortie, est retirée
    # seule (preuve formelle, journalisée) ; la mémoire empêche le prochain
    # rematch de la reposer.
    from src.services import revue_auto

    bilan.corrections = revue_auto.corriger_apres_run(runtime.data_manager, artist).appliquees
    bilan.rapport = f"{bilan.certifies} morceau(x) certifié(s) pour {artist.name}."
    if bilan.corrections:
        bilan.rapport += (
            f"\n⚡ {len(bilan.corrections)} rattachement(s) d'un autre titre retiré(s) "
            "— détail et « ↩ Rétablir » dans « À trancher »."
        )
    return bilan
