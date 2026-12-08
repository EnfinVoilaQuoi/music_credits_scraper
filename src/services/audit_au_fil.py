"""Un audit long se garde AU FIL et se reprend (2026-12-08).

L'audit de la base entière (30 à 90 min et plus) ne gardait rien avant la fin :
coupé par son délai le 2026-12-08 après 90 min, il n'a rien laissé, et aucune
étape ne disait sa durée. Désormais :

· chaque étape (une famille, ou le panneau d'UN artiste) dit sa durée au
  journal — le chien de garde d'un lot voit l'audit avancer — et, si l'audit a
  un fichier partiel, y écrit son résultat (écriture atomique) ;
· une relance sur le même périmètre reprend les étapes déjà faites, à trois
  conditions : même code (taille et date des modules de `src/`), mêmes options,
  et une base que personne n'a écrite depuis la dernière étape gardée (taille et
  date de la base et de son `-wal`). Sinon elle repart de zéro ;
· une écriture dans la base PENDANT l'audit (un autre processus valide une
  transaction : `PRAGMA data_version` d'une connexion témoin) retire le partiel :
  ses étapes ne décrivent plus la même base. L'audit, lui, continue ;
· l'audit fini retire le partiel.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import sqlite3
import time
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from src.utils.fichiers_json import ecrire_atomique

logger = logging.getLogger(__name__)

#: Change quand la forme du fichier partiel change : un ancien partiel est ignoré.
VERSION = 1


def chemin_partiel(json_final: Path) -> Path:
    """Le partiel d'un audit qui sera écrit dans `json_final`."""
    return json_final.with_name(json_final.stem + ".partiel.json")


def empreinte_de_la_base(db_path) -> list:
    """Taille et date de la base, et taille de son journal WAL (0 s'il manque).

    Prise après un point de contrôle complet (`_garder`) : le WAL est alors
    vide. Une écriture validée ensuite le remplit, ou, reportée dans la base,
    change la date de la base. La fermeture de la dernière connexion, qui
    reporte un WAL non vide dans la base, n'a alors rien à reporter : la base
    reste à sa date (sans ce point de contrôle, une simple fermeture empêchait
    toute reprise)."""
    base = Path(db_path).stat()
    wal = Path(f"{db_path}-wal")
    return [base.st_size, base.st_mtime_ns, wal.stat().st_size if wal.exists() else 0]


def empreinte_du_code() -> str:
    """Taille et date de chaque module de `src/` : un code changé entre deux
    essais ne mêle pas ses résultats à ceux de l'ancien."""
    racine = Path(__file__).resolve().parents[1]
    h = hashlib.sha256()
    for f in sorted(racine.rglob("*.py")):
        s = f.stat()
        h.update(f"{f.relative_to(racine).as_posix()}:{s.st_size}:{s.st_mtime_ns}\n".encode())
    return h.hexdigest()[:16]


def _cas_vers(cas) -> list[dict]:
    return [asdict(c) for c in cas]


def _cas_depuis(donnees) -> list:
    from src.services.audit import Cas

    return [Cas(**d) for d in donnees]


class FilDAudit:
    """Les étapes d'un audit : durée au journal, résultat gardé dans `chemin`
    (None : durées seulement, rien n'est gardé ni repris)."""

    def __init__(self, chemin: Path | None, db_path, options: dict[str, Any]):
        self.chemin = Path(chemin) if chemin else None
        self.db_path = db_path
        self.cle = {**options, "code": empreinte_du_code(), "version": VERSION}
        self.etapes: dict[str, Any] = {}
        self.reprises = 0
        self._temoin: sqlite3.Connection | None = None
        self._version_donnees: int | None = None
        self._niveau = logging.INFO if self.chemin else logging.DEBUG
        if self.chemin:
            self._reprendre()
            self._temoin = sqlite3.connect(str(db_path))
            self._version_donnees = self._data_version()

    # ── reprise ──
    def _reprendre(self) -> None:
        if not self.chemin.exists():
            return
        try:
            contenu = json.loads(self.chemin.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            logger.warning(f"Audit : partiel illisible, ignoré ({e})")
            return
        if contenu.get("cle") != self.cle:
            logger.info("Audit : partiel d'un autre code ou d'autres options, on repart de zéro")
        elif contenu.get("base") != empreinte_de_la_base(self.db_path):
            logger.info("Audit : la base a été écrite depuis le partiel, on repart de zéro")
        else:
            self.etapes = contenu.get("etapes", {})
            logger.info(f"Audit : reprise du partiel, {len(self.etapes)} étape(s) déjà faite(s)")

    def _data_version(self) -> int:
        return self._temoin.execute("PRAGMA data_version").fetchone()[0]

    # ── étapes ──
    def etape(
        self,
        nom: str,
        calcul: Callable[[], Any],
        *,
        vers: Callable[[Any], Any] = _cas_vers,
        depuis: Callable[[Any], Any] = _cas_depuis,
    ):
        """Le résultat de l'étape `nom` : repris du partiel, sinon calculé,
        chronométré et gardé."""
        if nom in self.etapes:
            self.reprises += 1
            return depuis(self.etapes[nom])
        debut = time.monotonic()
        resultat = calcul()
        duree = time.monotonic() - debut
        compte = f", {len(resultat)} cas" if isinstance(resultat, list) else ""
        logger.log(self._niveau, f"Audit — {nom} : {duree:.1f} s{compte}")
        if self.chemin is not None:
            self._garder(nom, vers(resultat))
        return resultat

    def _garder(self, nom: str, valeur) -> None:
        if self._data_version() != self._version_donnees:
            logger.warning(
                "Audit : la base a été écrite pendant l'audit — partiel retiré, pas de reprise"
            )
            self._retirer()
            return
        self.etapes[nom] = valeur
        self.chemin.parent.mkdir(parents=True, exist_ok=True)
        # Le WAL reporté dans la base et vidé : l'empreinte ne bouge plus à la
        # fermeture (`empreinte_de_la_base`). Un lecteur ou un écrivain en cours
        # peut l'empêcher : une reprise de moins, jamais une reprise à tort.
        self._temoin.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        ecrire_atomique(
            self.chemin,
            {"cle": self.cle, "base": empreinte_de_la_base(self.db_path), "etapes": self.etapes},
            indent=None,
        )

    def _retirer(self) -> None:
        if self.chemin is not None:
            with contextlib.suppress(FileNotFoundError):
                self.chemin.unlink()
        self.chemin = None

    def terminer(self) -> None:
        """L'audit est allé au bout : le partiel n'a plus lieu d'être."""
        self._retirer()
        self.fermer()

    def fermer(self) -> None:
        """Ferme la connexion témoin ; le partiel reste (audit interrompu)."""
        if self._temoin is not None:
            self._temoin.close()
            self._temoin = None
