"""Un seul ÉCRIVAIN de la base, d'un processus à l'autre : un verrou d'OS sur
`data/ecrivain.lock` (rendu par l'OS si le processus meurt).

SQLite met déjà les transactions à la suite. Ce qu'il ne voit pas : un run charge
les fiches d'un artiste, les garde des minutes en mémoire et les réécrit — une
fusion, un refus ou une désactivation faits entre-temps dans l'app seraient
écrasés, ou porteraient sur une ligne que le run ressuscite.

- Un RUN (`src.cli`, commande qui écrit) tient le verrou de bout en bout.
- Un GESTE de l'app (`geste`) le tient le temps d'écrire. Pendant un run, il n'est
  refusé que s'il touche le MÊME artiste, une de ses formations, ou un artiste qui
  partage une page avec lui (lignes sœurs) ; ailleurs, l'attente de SQLite suffit.
  Refuser tout geste pendant un run de nuit rendrait le panneau inutilisable.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import IO

#: Un run qui démarre pendant un geste de l'app l'attend.
ATTENTE_D_UN_GESTE_S = 120.0


class BaseOccupee(RuntimeError):
    """Un autre processus écrit ; le message est pour l'humain."""


@dataclass(frozen=True)
class Porteur:
    pid: int
    quoi: str
    artiste: str | None = None

    def __str__(self) -> str:
        return f"{self.quoi} (PID {self.pid})"


class VerrouFichier:
    """Verrou d'OS exclusif sur un fichier. `prendre` rend False s'il est tenu."""

    def __init__(self, chemin: Path) -> None:
        self.chemin = Path(chemin)
        self._f: IO | None = None

    def prendre(self) -> bool:
        f = self.chemin.open("a+")
        try:
            if sys.platform == "win32":
                import msvcrt

                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return False
        self._f = f
        return True

    def rendre(self) -> None:
        if self._f is None:
            return
        try:
            if sys.platform == "win32":
                import msvcrt

                self._f.seek(0)
                msvcrt.locking(self._f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._f.fileno(), fcntl.LOCK_UN)
        finally:
            self._f.close()
            self._f = None


#: Ce que CE processus tient déjà : un geste dans un geste ne s'attend pas.
_tenus: dict[Path, int] = {}
_garde = threading.RLock()


def _porteur(db_path: Path) -> Porteur | None:
    try:
        return Porteur(**json.loads(_fiche(db_path).read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return None


def _fiche(db_path: Path) -> Path:
    return db_path.parent / "ecrivain.json"  # à part : Windows interdit de lire un octet verrouillé


@contextmanager
def tenir(
    db_path,
    quoi: str,
    artiste: str | None = None,
    *,
    attente_s: float = 0.0,
    dormir: Callable[[float], None] = time.sleep,
) -> Iterator[None]:
    """Tient la base, ou lève `BaseOccupee` après `attente_s`."""
    from src.utils.fichiers_json import ecrire_atomique

    db_path = Path(db_path).resolve()
    verrou = None
    with _garde:
        if not _tenus.get(db_path):
            verrou = VerrouFichier(db_path.parent / "ecrivain.lock")
            limite = time.monotonic() + attente_s
            while not verrou.prendre():
                if time.monotonic() >= limite:
                    raise BaseOccupee(f"La base est occupée par {_porteur(db_path) or 'un run'}.")
                dormir(0.5)
            ecrire_atomique(_fiche(db_path), asdict(Porteur(os.getpid(), quoi, artiste)))
        _tenus[db_path] = _tenus.get(db_path, 0) + 1
    try:
        yield
    finally:
        with _garde:
            _tenus[db_path] -= 1
            # Le DERNIER à sortir rend le verrou, quel que soit celui qui l'a pris.
            if verrou is not None:
                _verrous[db_path] = verrou
            if not _tenus[db_path] and (v := _verrous.pop(db_path, None)) is not None:
                _fiche(db_path).unlink(missing_ok=True)
                v.rendre()


_verrous: dict[Path, VerrouFichier] = {}


def parents(db_path, a: str, b: str) -> bool:
    """Un run sur `a` peut-il réécrire une fiche de `b` ? Même artiste, formation
    commune confirmée, ou page Genius partagée."""
    if a.casefold() == b.casefold():
        return True
    uri = f"file:{Path(db_path).resolve().as_posix()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as c:

        def reunis(nom: str) -> set[str]:
            lignes = c.execute(
                "SELECT r.related_name FROM artist_relations r JOIN artists x "
                "ON x.id = r.artist_id WHERE x.name = ? COLLATE NOCASE "
                "AND r.kind = 'member_of' AND r.status = 'confirmed'",
                (nom,),
            )
            return {nom.casefold(), *(ligne[0].casefold() for ligne in lignes)}

        if reunis(a) & reunis(b):
            return True
        return bool(
            c.execute(
                "SELECT EXISTS (SELECT 1 FROM tracks x JOIN tracks y ON y.genius_id = x.genius_id "
                "WHERE x.genius_id IS NOT NULL "
                "AND x.artist_id = (SELECT id FROM artists WHERE name = ? COLLATE NOCASE) "
                "AND y.artist_id = (SELECT id FROM artists WHERE name = ? COLLATE NOCASE))",
                (a, b),
            ).fetchone()[0]
        )


@contextmanager
def geste(db_path, artiste: str, quoi: str = "l'application") -> Iterator[None]:
    """Une écriture de l'app sur `artiste`. Lève `BaseOccupee` si un run en cours
    peut réécrire ses fiches."""
    db_path = Path(db_path).resolve()
    tenue = tenir(db_path, quoi, artiste)
    try:
        tenue.__enter__()
    except BaseOccupee:
        porteur = _porteur(db_path)
        if porteur is None or porteur.artiste is None or parents(db_path, porteur.artiste, artiste):
            raise BaseOccupee(
                f"{porteur or 'Un run'} est en cours et peut réécrire les fiches de {artiste}. "
                "Attendez sa fin, ou mettez-le en pause dans la liste de tâches."
            ) from None
        yield  # un run sans rapport : SQLite met les deux écritures à la suite
        return
    try:
        yield
    finally:
        tenue.__exit__(None, None, None)
