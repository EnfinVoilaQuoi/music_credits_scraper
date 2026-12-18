"""L'historique des runs tiré des `lot.log` de `scripts/lot_runs.py`.

Chaque lot écrit `data/logs/lots/<AAAAMMJJ_HHMMSS>/lot.log` :

    === 2026-12-18 04:41:47 CODE : figé au commit 1ee0e7393e (…)
    === 2026-12-18 04:41:47 DÉBUT : streams Future --spotify-full --fiches 48269,…
    === 2026-12-18 04:48:45 FIN (code 4, 7 min) : streams Future --spotify-full …
    === 2026-12-18 06:28:44 LOT TERMINÉ (code 1)

Une paire DÉBUT / FIN fait une exécution, sa durée prise sur les horodatages
(la FIN arrondit à la minute). Un DÉBUT sans FIN (lot tué, machine éteinte) est
une exécution INTERROMPUE, sans fin. Les arguments se relisent comme `lot_runs`
les a écrits (`" ".join`) : un nom d'artiste à espaces y est découpé en mots, ce
qui ne gêne ni la clé des estimations (la sous-commande) ni l'idempotence (même
texte à chaque relecture).
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from src.taches.modele import Etat, Execution, issue_du_code
from src.taches.stockage import Stockage

_LIGNE = re.compile(r"^=== (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (.*)$")
_DEBUT = re.compile(r"^DÉBUT : (.*)$")
_FIN = re.compile(r"^FIN \(([^,]+), \d+ min\) : (.*)$")
_CODE = re.compile(r"^CODE : figé au commit ([0-9a-f]+)")

SOURCE = "lot_log"


def issue_du_statut(statut: str) -> tuple[Etat, int | None]:
    """« ok », « code N », « figé », « délai » (`lot_runs.Resultat.statut`)."""
    statut = statut.strip()
    if statut == "ok":
        return Etat.OK, 0
    if statut == "figé":
        return Etat.FIGEE, None
    if statut == "délai":
        return Etat.DELAI, None
    m = re.fullmatch(r"code (-?\d+)", statut)
    if m:
        code = int(m.group(1))
        return issue_du_code(code), code
    return Etat.ERREUR, None


def lire_lot_log(texte: str, groupe: str | None = None) -> list[Execution]:
    """Les exécutions d'un `lot.log` (PUR)."""
    resultats: list[Execution] = []
    commit: str | None = None
    en_cours: tuple[datetime, str] | None = None

    def interrompre() -> None:
        if en_cours is not None:
            debut, libelle = en_cours
            resultats.append(
                Execution(
                    args=tuple(libelle.split()),
                    debut=debut,
                    issue=Etat.INTERROMPUE,
                    commit=commit,
                    source=SOURCE,
                    groupe=groupe,
                )
            )

    for ligne in texte.splitlines():
        # BOM : en t\u00eate du journal, et dans les arguments des lots d'avant le
        # retrait du BOM \u00e0 la lecture du fichier de lot (`lot_runs.lire_lot`).
        m = _LIGNE.match(ligne.replace("\ufeff", ""))
        if not m:
            continue  # lignes « 🔇 Source muette » sous une FIN, texte libre
        quand = datetime.fromisoformat(m.group(1))
        reste = m.group(2)
        if mc := _CODE.match(reste):
            commit = mc.group(1)
        elif reste.startswith("LOT TERMINÉ"):
            interrompre()
            en_cours = None
        elif md := _DEBUT.match(reste):
            interrompre()
            en_cours = (quand, md.group(1))
        elif mf := _FIN.match(reste):
            libelle = mf.group(2)
            debut = en_cours[0] if en_cours and en_cours[1] == libelle else None
            en_cours = None
            if debut is None:
                continue  # FIN orpheline (journal coupé) : rien de sûr à noter
            issue, code = issue_du_statut(mf.group(1))
            resultats.append(
                Execution(
                    args=tuple(libelle.split()),
                    debut=debut,
                    fin=quand,
                    issue=issue,
                    code=code,
                    commit=commit,
                    source=SOURCE,
                    groupe=groupe,
                )
            )
    interrompre()
    return resultats


def importer_lots(dossier_des_lots: Path, stockage: Stockage) -> tuple[int, int]:
    """Verse dans `stockage` les exécutions de chaque `<lot>/lot.log`.
    Rend (exécutions lues, exécutions nouvelles) ; relancé, n'ajoute rien."""
    lues = nouvelles = 0
    for journal in sorted(Path(dossier_des_lots).glob("*/lot.log")):
        texte = journal.read_text(encoding="utf-8", errors="replace")
        for ex in lire_lot_log(texte, groupe=journal.parent.name):
            lues += 1
            nouvelles += stockage.noter_execution(ex)
    return lues, nouvelles
