"""Le client CLI du gestionnaire de tâches : `python -m src.cli taches …`.

Il ne parle qu'à `taches.db` (jamais à `music_credits.db`, jamais au Runtime) :

    taches ajouter [--priorite N] [--a HH:MM] [--apres ID] -- credits X --fiches 1,2
    taches importer lot.txt            # un fichier de lot de `lot_runs`, en file
    taches liste [--toutes]
    taches deplacer ID (--avant ID | --tete | --fin)
    taches annuler ID…                 # en attente seulement
    taches arreter ID…                 # en cours : arrêt propre entre deux morceaux
    taches servir [--jusqu-a-vide] [--code-vivant] [--sans-verdicts]
    taches planifier --tous J [--fenetre 23:00-07:00] [--auto] -- veille audit
    taches planifications [--recettes] # celles en place (et celles proposées)
    taches deplanifier ID…
    taches historique --importer-lots  # les lot.log passés, pour les estimations

Mise en file : une étape ciblable sur l'artiste entier sans `--fiches` est
REFUSÉE (code 5, règle « un run de rattrapage est CIBLÉ ») sauf marque
`--artiste-entier` ; une demande déjà en attente n'est pas ajoutée deux fois.
"""

from __future__ import annotations

import argparse
import signal
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from pathlib import Path

from src.taches import gardes
from src.taches.historique_lots import importer_lots
from src.taches.modele import ACTIFS, Etat, Origine, Tache
from src.taches.ordonnanceur import ordre_de_file
from src.taches.planification import RECETTES, Planification, echue, normaliser_fenetre
from src.taches.ressources import ressources_de
from src.taches.stockage import Stockage, TacheInconnue, chemin_par_defaut, etat_superviseur
from src.taches.superviseur import (
    SAUVEGARDE_RECENTE_S,
    Fermeture,
    Reglages,
    Superviseur,
    SuperviseurDejaLance,
    Verrou,
)

COMPLET, ERREUR, REFUS_VERDICTS, NON_CIBLE = 0, 1, 4, 5


def ajouter_parser(sub) -> None:
    t = sub.add_parser("taches", help="gestionnaire de tâches : file, superviseur, historique")
    t_sub = t.add_subparsers(dest="action", required=True)

    aj = t_sub.add_parser("ajouter", help="met une commande src.cli en file")
    aj.add_argument("--priorite", type=int, default=0, help="plus haut = plus tôt")
    aj.add_argument("--a", dest="quand", help="pas avant : « HH:MM » ou « AAAA-MM-JJ HH:MM »")
    aj.add_argument("--apres", type=int, action="append", default=[], help="attend cette tâche")
    aj.add_argument("--titre")
    aj.add_argument("--groupe")
    aj.add_argument(
        "run", nargs=argparse.REMAINDER, help="-- <arguments de src.cli>"
    )  # pas « commande » : le dest du parseur principal

    im = t_sub.add_parser("importer", help="met en file les lignes d'un fichier de lot")
    im.add_argument("lot", type=Path)

    li = t_sub.add_parser("liste", help="la file, les runs en cours (et les finies : --toutes)")
    li.add_argument("--toutes", action="store_true")

    de = t_sub.add_parser("deplacer", help="déplace une tâche dans la file")
    de.add_argument("id", type=int)
    g = de.add_mutually_exclusive_group(required=True)
    g.add_argument("--avant", type=int)
    g.add_argument("--tete", action="store_true")
    g.add_argument("--fin", action="store_true")

    an = t_sub.add_parser("annuler", help="retire des tâches en attente")
    an.add_argument("ids", type=int, nargs="+")

    ar = t_sub.add_parser("arreter", help="arrêt propre de runs en cours (entre deux morceaux)")
    ar.add_argument("ids", type=int, nargs="+")

    se = t_sub.add_parser("servir", help="le superviseur : lance la file (Ctrl-C : voir l'aide)")
    se.add_argument("--jusqu-a-vide", action="store_true", help="s'arrête quand la file est vide")
    se.add_argument("--code-vivant", action="store_true", help="sans figer le code (= --code .)")
    se.add_argument("--sans-verdicts", action="store_true")
    se.add_argument("--delai", type=float, default=120, help="minutes max par run")
    se.add_argument("--gel", type=float, default=20, help="minutes sans activité = figé")

    pl = t_sub.add_parser("planifier", help="une commande qui revient tous les J jours")
    pl.add_argument("--tous", type=int, required=True, metavar="J", help="cadence en jours")
    pl.add_argument("--fenetre", help="heures de départ permises : « 23:00-07:00 »")
    pl.add_argument(
        "--auto", action="store_true", help="échue app fermée : part sans attendre « Lancer »"
    )
    pl.add_argument("--titre")
    pl.add_argument("run", nargs=argparse.REMAINDER, help="-- <arguments de src.cli>")

    ps = t_sub.add_parser("planifications", help="les planifications en place")
    ps.add_argument("--recettes", action="store_true", help="montre aussi celles proposées")

    dp = t_sub.add_parser("deplanifier", help="retire des planifications")
    dp.add_argument("ids", type=int, nargs="+")

    hi = t_sub.add_parser("historique", help="historique des exécutions")
    hi.add_argument("--importer-lots", action="store_true", help="relit data/logs/lots/*/lot.log")


def _quand(texte: str | None, maintenant: datetime) -> datetime | None:
    if not texte:
        return None
    if len(texte) <= 5:  # HH:MM : la prochaine occurrence
        h, m = (int(x) for x in texte.split(":"))
        moment = maintenant.replace(hour=h, minute=m, second=0, microsecond=0)
        return moment if moment > maintenant else moment + timedelta(days=1)
    return datetime.fromisoformat(texte)


def _commande(brute: list[str]) -> list[str]:
    return brute[1:] if brute[:1] == ["--"] else brute


def reunir_les_fiches(a: Sequence[str], b: Sequence[str]) -> tuple[str, ...] | None:
    """PUR. Deux runs ciblés qui ne diffèrent que par leurs fiches (même étape, même
    artiste, mêmes options) → un seul, sur les deux listes ; None sinon."""
    if not a or a[0] not in gardes.ETAPES_CIBLABLES or "--fiches" not in a or "--fiches" not in b:
        return None
    i, j = a.index("--fiches"), b.index("--fiches")
    reste_a, reste_b = [*a[:i], *a[i + 2 :]], [*b[:j], *b[j + 2 :]]
    if reste_a[:2] != reste_b[:2] or sorted(reste_a[2:]) != sorted(reste_b[2:]):
        return None
    ids = sorted({int(x) for x in f"{a[i + 1]},{b[j + 1]}".split(",") if x.strip()})
    return (*a[: i + 1], ",".join(map(str, ids)), *a[i + 2 :])


def _titre_reuni(args: Sequence[str]) -> str:
    n = len(args[args.index("--fiches") + 1].split(","))
    return f"{args[0]} — {args[1]} ({n} fiches)"


def mettre_en_file(
    stockage: Stockage,
    args: list[str],
    *,
    titre: str | None = None,
    priorite: int = 0,
    pas_avant: datetime | None = None,
    depend_de: tuple[int, ...] = (),
    groupe: str | None = None,
    fenetre: str | None = None,
    origine: Origine = Origine.MANUELLE,
    ecrire: Callable[[str], None] = print,
) -> Tache | None:
    """Ajoute une tâche ; None si elle est refusée ou déjà en attente."""
    if gardes.run_non_cible(args):
        ecrire(
            f"❌ Refusé : « {' '.join(args)} » sur l'artiste entier, sans --fiches "
            f"(ajouter {gardes.MARQUE_ARTISTE_ENTIER} si c'est voulu)"
        )
        return None
    fenetre = fenetre or stockage.fenetre_heritee
    for t in stockage.lister([Etat.EN_ATTENTE]):
        if list(t.args) == list(args):
            ecrire(f"= Déjà en file : #{t.id} {' '.join(args)}")
            return None
        # Un lot garde ses lignes (son fichier ARRET les nomme) ; une demande liée à
        # d'autres tâches ou à une heure garde la sienne.
        libre = origine is not Origine.LOT and t.origine is not Origine.LOT
        libre = libre and not (depend_de or t.depend_de or pas_avant or t.pas_avant)
        reunis = reunir_les_fiches(t.args, args) if libre and t.fenetre == fenetre else None
        if reunis is not None:
            t = stockage.redefinir(t.id, reunis, _titre_reuni(reunis))
            ecrire(f"= #{t.id} complétée : {t.titre}")
            return t
    tache = stockage.ajouter(
        Tache(
            args=tuple(args),
            titre=titre or " ".join(args),
            priorite=priorite,
            pas_avant=pas_avant,
            depend_de=depend_de,
            groupe=groupe,
            fenetre=fenetre,
            origine=origine,
            ressources=ressources_de(args),
        )
    )
    ecrire(f"+ #{tache.id} {tache.titre}")
    return tache


def echoir(
    stockage: Stockage, maintenant: datetime, ecrire: Callable[[str], None] = print
) -> list[Tache]:
    """Met en file les planifications échues, UNE occurrence chacune. Celle dont la
    commande attend ou tourne déjà n'en ajoute pas."""
    ajoutees = []
    for p in stockage.planifications():
        if not echue(p, maintenant):
            continue
        en_cours = any(t.args == p.args for t in stockage.lister(ACTIFS))
        if not en_cours:
            tache = mettre_en_file(
                stockage,
                list(p.args),
                titre=p.titre,
                fenetre=p.fenetre,
                origine=Origine.PLANIFICATION,
                ecrire=ecrire,
            )
            if tache is not None:
                ajoutees.append(tache)
        stockage.noter_occurrence(p.id)
    return ajoutees


def _planifier(stockage: Stockage, a: argparse.Namespace) -> int:
    args = _commande(a.run)
    if not args or a.tous < 1:
        print("❌ taches planifier --tous J -- <arguments de src.cli> (J ≥ 1)")
        return ERREUR
    if gardes.run_non_cible(args):
        print(f"❌ Refusé : artiste entier sans {gardes.MARQUE_ARTISTE_ENTIER}")
        return NON_CIBLE
    try:
        fenetre = normaliser_fenetre(a.fenetre)
    except ValueError as e:
        print(f"❌ {e}")
        return ERREUR
    recette = next((r for r in RECETTES if r.args == tuple(args)), None)
    titre = a.titre or (recette.titre if recette else " ".join(args))
    p = stockage.planifier(Planification(tuple(args), titre, a.tous, fenetre, a.auto))
    print(f"⏰ {_ligne_de_planification(p)}")
    return COMPLET


def _ligne_de_planification(p: Planification) -> str:
    morceaux = [f"#{p.id}" if p.id else "—", p.titre, f"tous les {p.cadence_j} j"]
    if p.fenetre:
        morceaux.append(p.fenetre)
    if p.auto:
        morceaux.append("automatique")
    if not p.active:
        morceaux.append("inactive")
    if p.derniere:
        morceaux.append(f"dernière le {p.derniere:%d/%m %H:%M}")
    return " · ".join(morceaux) + f"  [{' '.join(p.args)}]"


def _progression(t: Tache) -> str:
    if not t.active:
        return ""
    pct = f"{100 * t.courant // t.total}% " if t.total else ""
    return f"  [{pct}{t.etape}{' · ' + t.libelle if t.libelle else ''}]"


def lister(stockage: Stockage, toutes: bool, ecrire: Callable[[str], None] = print) -> None:
    sup = etat_superviseur(stockage)
    if sup is not None:
        dit = f" — {sup.message}" if sup.message else ""
        ecrire(f"Superviseur : PID {sup.pid}, battement {sup.battement:%d/%m %H:%M:%S}{dit}")
    taches = stockage.lister()
    actives = sorted((t for t in taches if t.etat in ACTIFS), key=ordre_de_file)
    file = sorted((t for t in taches if t.etat is Etat.EN_ATTENTE), key=ordre_de_file)
    for t in actives:
        ecrire(f"▶ #{t.id} {t.etat.value:13} {t.titre}{_progression(t)}")
    for t in file:
        quand = f" (pas avant {t.pas_avant:%d/%m %H:%M})" if t.pas_avant else ""
        quand += f" (entre {t.fenetre})" if t.fenetre else ""
        apres = f" (après #{', #'.join(map(str, t.depend_de))})" if t.depend_de else ""
        ecrire(f"· #{t.id} {'en attente':13} {t.titre}{quand}{apres}")
    if toutes:
        finies = [t for t in taches if t.finie]
        for t in sorted(finies, key=lambda t: t.fin or t.cree_le or datetime.min)[-30:]:
            ecrire(f"  #{t.id} {t.etat.value:13} {t.titre}")
    if not (actives or file):
        ecrire("File vide.")


def servir(stockage: Stockage, a: argparse.Namespace, racine: Path) -> int:
    reglages = Reglages(
        racine=racine,
        delai_s=a.delai * 60,
        gel_s=a.gel * 60,
        figer=not a.code_vivant,
        controler_verdicts=not a.sans_verdicts,
        planifier=not a.jusqu_a_vide,
        budget_genius=not a.jusqu_a_vide,
        sauvegarde_recente_s=0.0 if a.jusqu_a_vide else SAUVEGARDE_RECENTE_S,
    )
    try:
        verrou = Verrou(stockage.chemin)
        verrou.prendre()
    except SuperviseurDejaLance as e:
        print(f"❌ {e}")
        return ERREUR
    sup = Superviseur(stockage, reglages)
    code = servir_au_premier_plan(sup, verrou, jusqu_a_vide=a.jusqu_a_vide)
    return code or COMPLET


def servir_au_premier_plan(sup: Superviseur, verrou: Verrou, *, jusqu_a_vide: bool) -> int:
    """La boucle du superviseur dans ce terminal, verrou déjà pris (rendu à la
    fin). Ctrl-C : fermer après la tâche en cours, puis arrêt propre, puis sortie
    brute. Rend le code du refus (2 code, 4 verdicts), sinon 0."""
    appuis = {"n": 0}

    def ctrl_c(_signum, _frame) -> None:
        appuis["n"] += 1
        if appuis["n"] == 1:
            print(
                "⏸ Plus rien de nouveau : fermeture après la tâche en cours (Ctrl-C : maintenant)"
            )
            sup.fermer(Fermeture.APRES_COURANTE)
        elif appuis["n"] == 2:
            print("⏹ Arrêt propre demandé aux runs (entre deux morceaux) ; Ctrl-C : sortie brute")
            sup.fermer(Fermeture.MAINTENANT)
        else:
            raise KeyboardInterrupt

    ancien = signal.signal(signal.SIGINT, ctrl_c)
    try:
        print(f"Superviseur : {sup.stockage.chemin} (Ctrl-C : fermer après la tâche en cours)")
        sup.servir(jusqu_a_vide=jusqu_a_vide)
    finally:
        signal.signal(signal.SIGINT, ancien)
        verrou.rendre()
    if sup.refus:
        print(f"❌ {sup.refus}")
        return sup.code_refus
    return COMPLET


def main(a: argparse.Namespace, *, stockage: Stockage | None = None) -> int:
    """`python -m src.cli taches <action>` ; rend le code de sortie. Point d'entrée
    CLI : sa sortie est faite pour être lue (d'où `print`, et le nom `main`)."""
    from src.config import BASE_DIR

    stockage = stockage or Stockage(chemin_par_defaut())
    if a.action == "ajouter":
        args = _commande(a.run)
        if not args:
            print("❌ Rien à mettre en file : taches ajouter -- <arguments de src.cli>")
            return ERREUR
        if gardes.run_non_cible(args):
            mettre_en_file(stockage, args)
            return NON_CIBLE
        mettre_en_file(
            stockage,
            args,
            titre=a.titre,
            priorite=a.priorite,
            pas_avant=_quand(a.quand, datetime.now()),
            depend_de=tuple(a.apres),
            groupe=a.groupe,
        )
        return COMPLET
    if a.action == "importer":
        runs = gardes.lire_lot(a.lot.read_text(encoding="utf-8"))
        non_cibles = [r for r in runs if gardes.run_non_cible(r)]
        if non_cibles:
            for r in non_cibles:
                mettre_en_file(stockage, r)  # dit le refus
            print("❌ Lot refusé en entier : rien n'a été mis en file")
            return NON_CIBLE
        journaux = Path(BASE_DIR) / "data" / "logs" / "lots"
        for ligne in gardes.avis_deja_passes(runs, journaux):
            print(ligne)
        groupe = a.lot.stem
        for r in runs:
            mettre_en_file(stockage, r, groupe=groupe, origine=Origine.LOT)
        return COMPLET
    if a.action == "planifier":
        return _planifier(stockage, a)
    if a.action == "planifications":
        en_place = stockage.planifications()
        for p in en_place:
            print(_ligne_de_planification(p))
        if not en_place:
            print("Aucune planification.")
        if a.recettes:
            for r in RECETTES:
                if r.args not in {p.args for p in en_place}:
                    print(f"proposée : {_ligne_de_planification(r)}")
        return COMPLET
    if a.action == "deplanifier":
        for i in a.ids:
            print(f"✖ #{i} retirée" if stockage.deplanifier(i) else f"❌ #{i} inconnue")
        return COMPLET
    if a.action == "liste":
        lister(stockage, a.toutes)
        return COMPLET
    try:
        if a.action == "deplacer":
            file = sorted(stockage.lister([Etat.EN_ATTENTE]), key=ordre_de_file)
            avant = a.avant
            if a.tete:
                avant = next((t.id for t in file if t.id != a.id), None)
            t = stockage.deplacer(a.id, None if a.fin else avant)
            print(f"↕ #{t.id} déplacée")
            return COMPLET
        if a.action == "annuler":
            for i in a.ids:
                t = stockage.tache(i)
                if t.etat is not Etat.EN_ATTENTE:
                    print(f"✖ #{i} n'est pas en attente ({t.etat.value}) : arreter pour un run")
                    continue
                stockage.changer_etat(i, Etat.ANNULEE)
                print(f"✖ #{i} annulée")
            return COMPLET
        if a.action == "arreter":
            for i in a.ids:
                t = stockage.tache(i)
                if t.etat is not Etat.EN_COURS:
                    print(f"⏹ #{i} n'est pas en cours ({t.etat.value})")
                    continue
                stockage.changer_etat(i, Etat.ARRET_DEMANDE)
                print(f"⏹ #{i} : arrêt demandé (fin du morceau en cours)")
            return COMPLET
    except TacheInconnue as e:
        print(f"❌ Tâche inconnue : {e}")
        return ERREUR
    if a.action == "servir":
        return servir(stockage, a, Path(BASE_DIR))
    if a.action == "historique":
        if a.importer_lots:
            lues, nouvelles = importer_lots(Path(BASE_DIR) / "data" / "logs" / "lots", stockage)
            print(f"{lues} exécution(s) lue(s), {nouvelles} nouvelle(s)")
        for ex in stockage.executions()[-20:]:
            duree = f"{ex.duree_s / 60:.0f} min" if ex.duree_s is not None else "—"
            print(
                f"{ex.debut:%d/%m %H:%M} {ex.issue.value:11} {duree:>8}  {' '.join(ex.args)[:80]}"
            )
        return COMPLET
    print(f"❌ Action inconnue : {a.action}")
    return ERREUR
