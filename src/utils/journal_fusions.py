"""Journal des fusions de fiches : de quoi en défaire UNE (2026-12-22).

Une fusion ne se défaisait qu'en restaurant toute la base, donc en perdant ce
qui avait suivi. Chaque `merge_tracks` écrit désormais, à côté de la base, un
fichier `fusions/<date>_<absorbée>_dans_<gardée>.json.gz` (~100 à 250 Ko avant
compression) : l'état AVANT et APRÈS de chaque ligne que la transaction a
touchée, toutes tables confondues. Gardé sans limite.

Les lignes touchées sont relevées par des déclencheurs TEMPORAIRES (ils meurent
avec la connexion : `NullPool`) — une table ou une règle nouvelle y entre sans
qu'on y pense. L'état d'avant est lu par une seconde connexion, qui ne voit pas
encore la transaction (WAL).

Défaire : `scripts/defaire_fusion.py` (à blanc par défaut).
"""

from __future__ import annotations

import base64
import gzip
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from src.utils.logger import get_logger

logger = get_logger(__name__)

DOSSIER = "fusions"
VERSION = 1


def dossier_du_journal(db_path) -> Path:
    return Path(db_path).parent / DOSSIER


def _tables(conn: sqlite3.Connection) -> list[str]:
    return [
        r[0]
        for r in conn.execute(
            "SELECT name FROM main.sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' ORDER BY name"
        )
    ]


def _ligne(conn: sqlite3.Connection, table: str, rowid: int) -> dict | None:
    curseur = conn.execute(f'SELECT * FROM main."{table}" WHERE rowid = ?', (rowid,))
    ligne = curseur.fetchone()
    return (
        None
        if ligne is None
        else dict(zip([c[0] for c in curseur.description], ligne, strict=True))
    )


def _coder(v):
    return {"b64": base64.b64encode(v).decode("ascii")} if isinstance(v, bytes) else v


def _decoder(v):
    return base64.b64decode(v["b64"]) if isinstance(v, dict) else v


def _convertir(ligne: dict | None, f) -> dict | None:
    return None if ligne is None else {k: f(v) for k, v in ligne.items()}


class JournalDeFusion:
    """Une fusion : `ouvrir` avant la première écriture, `clore` juste avant le
    commit, `annuler` si la transaction n'a pas abouti."""

    def __init__(self, db_path, gardee: int, absorbee: int):
        self.db_path = Path(db_path)
        self.gardee, self.absorbee = gardee, absorbee
        self.chemin: Path | None = None
        self._ouvert = False

    def ouvrir(self, conn: sqlite3.Connection) -> None:
        # Sans lui, un `INSERT OR REPLACE` supprime sans déclencheur.
        conn.execute("PRAGMA recursive_triggers = ON")
        # Sans clé unique : un UPSERT impose SA règle de conflit aux déclencheurs
        # (`OR IGNORE` y est ignoré) et la fusion tombait. Dédoublonné à la lecture.
        conn.execute("CREATE TEMP TABLE journal_fusion (t TEXT, r INTEGER)")
        for table in _tables(conn):
            for geste, cotes in (("INSERT", "new"), ("DELETE", "old"), ("UPDATE", "old new")):
                corps = " ".join(
                    f"INSERT INTO journal_fusion VALUES ('{table}', {c}.rowid);"
                    for c in cotes.split()
                )
                conn.execute(
                    f'CREATE TEMP TRIGGER "jf_{geste}_{table}" AFTER {geste} ON main."{table}" '
                    f"BEGIN {corps} END"
                )
        self._ouvert = True

    def clore(self, conn: sqlite3.Connection) -> None:
        """Écrit le fichier. Lève (`OSError`, `sqlite3.Error`) : l'appelant annule
        la fusion, qui ne se fait pas sans son journal."""
        if not self._ouvert:
            return
        lignes = []
        uri = f"file:{self.db_path.resolve().as_posix()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as avant:
            for table, rowid in conn.execute(
                "SELECT DISTINCT t, r FROM journal_fusion ORDER BY t, r"
            ).fetchall():
                a, b = _ligne(avant, table, rowid), _ligne(conn, table, rowid)
                if a != b:
                    lignes.append(
                        {
                            "table": table,
                            "rowid": rowid,
                            "avant": _convertir(a, _coder),
                            "apres": _convertir(b, _coder),
                        }
                    )
        quand = datetime.now()
        contenu = {
            "version": VERSION,
            "le": quand.isoformat(timespec="seconds"),
            "gardee": self.gardee,
            "absorbee": self.absorbee,
            "lignes": lignes,
        }
        dossier = dossier_du_journal(self.db_path)
        dossier.mkdir(parents=True, exist_ok=True)
        chemin = dossier / f"{quand:%Y%m%d_%H%M%S}_{self.absorbee}_dans_{self.gardee}.json.gz"
        partielle = chemin.with_name(chemin.name + ".part")
        with gzip.open(partielle, "wt", encoding="utf-8") as f:
            json.dump(contenu, f, ensure_ascii=False)
        partielle.replace(chemin)
        self.chemin = chemin

    def annuler(self) -> None:
        if self.chemin is not None:
            self.chemin.unlink(missing_ok=True)
            self.chemin = None


def lire(chemin: Path) -> dict:
    with gzip.open(chemin, "rt", encoding="utf-8") as f:
        contenu = json.load(f)
    if contenu.get("version") != VERSION:
        raise ValueError(f"{chemin.name} : version de journal inconnue")
    for ligne in contenu["lignes"]:
        for cote in ("avant", "apres"):
            ligne[cote] = _convertir(ligne[cote], _decoder)
    return contenu


@dataclass
class PlanDeRetour:
    """Ce que défaire écrirait. `ecarts` : lignes changées DEPUIS la fusion ;
    `bloquants` : leur place est prise, ou le schéma a changé."""

    gardee: int
    absorbee: int
    a_ecrire: list[dict] = field(default_factory=list)
    ecarts: list[dict] = field(default_factory=list)
    bloquants: list[str] = field(default_factory=list)

    def a_appliquer(self) -> list[dict]:
        """Avec les écarts : les lignes de l'ABSORBÉE reviennent à leur état
        d'avant ; celles de la gardée gardent ce qu'elles ont reçu depuis."""
        return self.a_ecrire + [e for e in self.ecarts if self._de_l_absorbee(e)]

    def _de_l_absorbee(self, ligne: dict) -> bool:
        avant = ligne["avant"] or {}
        cle = "id" if ligne["table"] == "tracks" else "track_id"
        return avant.get(cle) == self.absorbee


def planifier(conn: sqlite3.Connection, contenu: dict) -> PlanDeRetour:
    """Lecture seule. Compare l'état actuel à celui que la fusion avait laissé."""
    plan = PlanDeRetour(contenu["gardee"], contenu["absorbee"])
    colonnes = {t: {r[1] for r in conn.execute(f'PRAGMA table_info("{t}")')} for t in _tables(conn)}
    for ligne in contenu["lignes"]:
        table, avant, apres = ligne["table"], ligne["avant"], ligne["apres"]
        connues = colonnes.get(table, set())
        perdues = set(avant or {}) - connues
        if perdues or not connues:
            plan.bloquants.append(
                f"{table} : schéma changé ({', '.join(sorted(perdues)) or 'table'})"
            )
            continue
        actuel = _ligne(conn, table, ligne["rowid"])
        # Une colonne ajoutée depuis n'est pas un écart.
        vu = None if actuel is None else {k: v for k, v in actuel.items() if k in (apres or actuel)}
        if vu == apres:
            plan.a_ecrire.append(ligne)
        elif apres is None:
            plan.bloquants.append(f"{table} #{ligne['rowid']} : place reprise depuis la fusion")
        else:
            plan.ecarts.append(ligne)
        if table == "tracks" and apres is None and avant.get("genius_id"):
            # La page a été recréée depuis : la rendre en ferait deux fiches (J4).
            recreee = conn.execute(
                "SELECT id FROM tracks WHERE artist_id = ? AND genius_id = ? AND id != ?",
                (avant.get("artist_id"), avant["genius_id"], ligne["rowid"]),
            ).fetchone()
            if recreee and recreee[0] != contenu["gardee"]:
                plan.bloquants.append(
                    f"page Genius {avant['genius_id']} : recréée depuis (fiche #{recreee[0]})"
                )
    return plan


def appliquer(conn: sqlite3.Connection, lignes: list[dict]) -> None:
    """Remet chaque ligne à son état d'avant, dans la transaction de l'appelant."""
    for ligne in lignes:  # tout ôter d'abord : aucune contrainte d'unicité en chemin
        conn.execute(f'DELETE FROM main."{ligne["table"]}" WHERE rowid = ?', (ligne["rowid"],))
    for ligne in lignes:
        avant = ligne["avant"]
        if avant is None:
            continue
        noms = ", ".join(f'"{c}"' for c in avant)
        places = ", ".join("?" * (len(avant) + 1))
        conn.execute(
            f'INSERT INTO main."{ligne["table"]}" (rowid, {noms}) VALUES ({places})',
            (ligne["rowid"], *avant.values()),
        )
