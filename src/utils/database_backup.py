"""
Module de backup automatique de la base de données
Crée des backups avant les opérations critiques

Chaque sauvegarde est une base COMPLÈTE compressée (`backup_<opération>_<date>.db.zst`,
2026-12-22 : 800 → 223 Mo en ~2 s), indépendante des autres. Les anciennes `.db`
restent lues partout. Pour en ouvrir une : `scripts/restore_from_backup.py --extraire`.
"""

import hashlib
import re
import shutil
import sqlite3
from collections.abc import Collection, Iterator
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from pathlib import Path

import zstandard

from src.config import DATA_DIR, DATABASE_URL
from src.utils.logger import get_logger

logger = get_logger(__name__)

# Chemins par défaut alignés sur config.py — l'ancien défaut relatif
# ("music_credits.db" depuis le cwd) ne pointait sur rien : le backup
# pré-fetch de retrieval.py retournait None en silence (AUDIT.md §4).
_DEFAULT_DB_PATH = DATABASE_URL.replace("sqlite:///", "")
_DEFAULT_BACKUP_DIR = DATA_DIR / "backups"

#: Rétention PAR ÂGE (décisions utilisateur 2026-10-10 et 2026-12-22). Une rotation à 10 avait
#: chassé en quelques heures la sauvegarde d'avant 23 fusions : un NOMBRE fixe,
#: quel qu'il soit, est vidé par une journée chargée — précisément celle où l'on
#: en a besoin. Ce qui précède une fusion, une réparation, une migration ou un lot
#: est TOUT gardé pendant `TOUT_GARDER` ; les copies d'étape (`ETAPES`, jusqu'à 25
#: par jour, presque identiques) pendant `ETAPES_GARDEES` seulement. Puis la
#: dernière de chaque jour jusqu'à `PAR_JOUR`, puis la dernière de chaque semaine ;
#: jamais moins de `PLANCHER` sauvegardes, quel que soit leur âge.
TOUT_GARDER = timedelta(days=30)
ETAPES_GARDEES = timedelta(hours=48)
PAR_JOUR = timedelta(days=60)
PLANCHER = 10
ETAPES = frozenset({"before_fetch_tracks"})

COMPRESSE = ".zst"
_TRANCHE = 1024 * 1024

#: Place qui doit RESTER libre une fois la sauvegarde écrite : la base, son
#: `-wal` et le brut continuent de grossir pendant le run.
RESERVE_LIBRE = 2 * 1024**3


def fichiers_de_sauvegarde(dossier: Path) -> list[Path]:
    """Les sauvegardes d'un dossier, compressées ou non (jamais un `.part`)."""
    return [*dossier.glob("backup_*.db"), *dossier.glob(f"backup_*.db{COMPRESSE}")]


def operation_de(nom: str) -> str:
    """PUR. `backup_before_x_20261222_203431.db.zst` → `before_x`."""
    base = nom.removesuffix(COMPRESSE).removesuffix(".db")
    return base.removeprefix("backup_").rsplit("_", 2)[0]


def compresser(source: Path, cible: Path) -> None:
    """Compresse `source` dans `cible`, puis RELIT `cible` et compare : lève
    `OSError` si les octets relus ne sont pas ceux de la source."""
    lu, relu = hashlib.blake2b(), hashlib.blake2b()
    taille = source.stat().st_size
    with open(source, "rb") as entree, open(cible, "wb") as sortie:
        compresseur = zstandard.ZstdCompressor(level=3, threads=4, write_checksum=True)
        with compresseur.stream_writer(sortie, size=taille, closefd=False) as flux:
            while tranche := entree.read(_TRANCHE):
                lu.update(tranche)
                flux.write(tranche)
    with open(cible, "rb") as entree, zstandard.ZstdDecompressor().stream_reader(entree) as flux:
        while tranche := flux.read(_TRANCHE):
            relu.update(tranche)
    if lu.digest() != relu.digest():
        raise OSError(f"{cible.name} ne se relit pas à l'identique")


def decompresser(source: Path, cible: Path) -> None:
    """Lève `OSError` si la sauvegarde est abîmée ou tronquée."""
    try:
        with open(source, "rb") as entree, open(cible, "wb") as sortie:
            attendu = zstandard.frame_content_size(entree.read(64))
            entree.seek(0)
            zstandard.ZstdDecompressor().copy_stream(entree, sortie, write_size=_TRANCHE)
            if sortie.tell() != attendu:
                raise OSError(f"{source.name} est tronquée")
    except zstandard.ZstdError as e:
        raise OSError(f"{source.name} illisible : {e}") from e


def a_garder(
    dates: list[datetime],
    maintenant: datetime,
    plancher: int = PLANCHER,
    etapes: Collection[int] = (),
) -> set[int]:
    """PUR. Indices des sauvegardes à garder, d'après leurs dates ; `etapes` :
    indices des copies d'étape, gardées toutes moins longtemps."""
    ordre = sorted(range(len(dates)), key=lambda i: dates[i], reverse=True)
    gardes = set(ordre[:plancher])
    vus: set[tuple] = set()
    for i in ordre:  # du plus récent au plus ancien : le premier vu d'un panier gagne
        age = maintenant - dates[i]
        if age < (ETAPES_GARDEES if i in etapes else TOUT_GARDER):
            gardes.add(i)
            continue
        if age < PAR_JOUR:
            panier = ("jour", dates[i].date())
        else:
            annee, semaine, _ = dates[i].isocalendar()
            panier = ("semaine", annee, semaine)
        if panier not in vus:
            vus.add(panier)
            gardes.add(i)
    return gardes


def dossier_des_sauvegardes(db_path: str | Path) -> Path:
    """PUR. Où vont les sauvegardes de CETTE base : à côté d'elle, `backups/`.

    Le dossier valait `data/backups` pour toute base : la copie d'une base de
    test y est entrée le 2026-12-22 et sa purge a retiré 7 vraies sauvegardes
    (A5). Une autre base posée dans `data/` a son dossier à elle."""
    base = Path(db_path)
    reelle = Path(_DEFAULT_DB_PATH)
    if base.resolve() == reelle.resolve():
        return Path(_DEFAULT_BACKUP_DIR)
    if base.resolve().parent == reelle.resolve().parent:
        return base.parent / f"backups_{base.stem}"
    return base.parent / "backups"


class SauvegardeImpossible(RuntimeError):
    """La base existe et n'a pas pu être sauvegardée : l'appelant n'écrit PAS.

    Levée, jamais rendue : un `None` se perdait chez 21 scripts, la migration et
    la discographie, qui continuaient sans filet (revue du 2026-12-22, A3).
    """


class DatabaseBackupManager:
    """Gestionnaire de backups de la base de données"""

    def __init__(self, db_path: str = _DEFAULT_DB_PATH, backup_dir: str | None = None):
        self.db_path = Path(db_path)
        self.backup_dir = Path(backup_dir or dossier_des_sauvegardes(db_path))
        self.backup_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _sqlite_copy(src: Path, dest: Path) -> None:
        """
        Copie une base SQLite via l'API de backup native (sqlite3.Connection.backup) :
        cohérente même si la base source est en cours d'écriture, contrairement
        à une copie de fichier (shutil) qui peut capturer un état intermédiaire.
        """
        src_conn = sqlite3.connect(src)
        dest_conn = sqlite3.connect(dest)
        try:
            with dest_conn:
                src_conn.backup(dest_conn)
        finally:
            dest_conn.close()
            src_conn.close()

    def create_backup(self, operation_name: str = "manual") -> Path | None:
        """
        Crée un backup de la base de données

        Args:
            operation_name: Nom de l'opération (ex: "before_fetch_tracks")

        Returns:
            Path du fichier de backup créé, ou None s'il n'y a RIEN à protéger
            (base absente, ou sans aucune table)

        Raises:
            SauvegardeImpossible: la base a un contenu et sa copie a échoué
        """
        partielle: Path | None = None
        compressee: Path | None = None
        try:
            if not self.db_path.exists():
                logger.warning(f"Base de données {self.db_path} n'existe pas encore")
                return None
            if not self._a_des_tables(self.db_path):
                logger.warning(f"Base de données {self.db_path} sans table : rien à sauvegarder")
                return None

            self._exiger_la_place()

            # Nom du backup avec timestamp
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            # Un nom d'artiste y entre (« AC/DC ») : pas de caractère interdit.
            operation = re.sub(r'[<>:"/\\|?*]+', "_", operation_name)
            backup_name = f"backup_{operation}_{timestamp}.db"
            backup_path = self.backup_dir / (backup_name + COMPRESSE)

            # Copier la base de données (API backup SQLite — safe à chaud), sous un
            # autre nom tant qu'elle n'est pas complète et vérifiée : une copie
            # interrompue n'est jamais prise pour une sauvegarde.
            partielle = self.backup_dir / (backup_name + ".part")
            compressee = backup_path.with_name(backup_path.name + ".part")
            self._sqlite_copy(self.db_path, partielle)
            if not self._verify_backup(partielle):
                raise SauvegardeImpossible(f"copie illisible ou corrompue : {backup_path.name}")
            compresser(partielle, compressee)
            compressee.replace(backup_path)
            self._retirer(partielle)

        except (OSError, sqlite3.Error, zstandard.ZstdError, SauvegardeImpossible) as e:
            for reste in (partielle, compressee):
                if reste is not None:
                    self._retirer(reste)
            message = f"Sauvegarde de {self.db_path} impossible, rien n'est écrit : {e}"
            logger.error(f"❌ {message}")
            raise SauvegardeImpossible(message) from e

        logger.info(f"✅ Backup créé avec succès: {backup_path}")
        # Nettoyer les anciens backups (rétention par âge)
        self._cleanup_old_backups()
        return backup_path

    @staticmethod
    def _retirer(chemin: Path) -> None:
        """Retire une copie ratée, sans masquer l'erreur qui l'a fait rater."""
        try:
            chemin.unlink(missing_ok=True)
        except OSError as e:
            logger.warning(f"Copie ratée laissée sur le disque : {chemin} ({e})")

    def _exiger_la_place(self) -> None:
        """Refuse AVANT d'écrire si le disque ne peut pas porter la copie."""
        wal = self.db_path.with_name(self.db_path.name + "-wal")
        base = self.db_path.stat().st_size + (wal.stat().st_size if wal.exists() else 0)
        attendu = 2 * base  # la copie vérifiée et sa compression, un instant ensemble
        libre = shutil.disk_usage(self.backup_dir).free
        if libre < attendu + RESERVE_LIBRE:
            raise SauvegardeImpossible(
                f"disque trop plein pour {self.backup_dir} : {libre / 1e9:.1f} Go libres, "
                f"{(attendu + RESERVE_LIBRE) / 1e9:.1f} Go nécessaires "
                f"(copie {attendu / 1e9:.1f} Go + réserve {RESERVE_LIBRE / 1e9:.1f} Go)"
            )

    @staticmethod
    def _a_des_tables(chemin: Path) -> bool:
        with closing(sqlite3.connect(chemin)) as conn:
            return conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0] > 0

    def _verify_backup(self, backup_path: Path) -> bool:
        """Vérifie l'intégrité d'un backup"""
        conn = None
        try:
            conn = sqlite3.connect(backup_path)
            cursor = conn.cursor()

            # Vérifier l'intégrité globale de la base
            cursor.execute("PRAGMA integrity_check")
            integrity = cursor.fetchone()[0]

            if integrity != "ok":
                logger.warning(f"Intégrité compromise: {integrity}")
                return False

            # Vérifier que les tables principales existent
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
            tables = [row[0] for row in cursor.fetchall()]

            # Au minimum, on doit avoir la table artists
            # (tracks et credits peuvent être vides au début)
            if "artists" not in tables:
                logger.debug("Table 'artists' manquante dans le backup")

            # Accepter le backup même s'il est vide (nouvelle installation)
            return len(tables) > 0

        except (OSError, sqlite3.Error) as e:
            logger.error(f"Erreur vérification backup: {e}")
            return False
        finally:
            # Fermeture INCONDITIONNELLE : sur le chemin d'erreur la connexion
            # restait ouverte, et sous Windows un fichier ouvert ne peut pas être
            # supprimé (WinError 32). Le `unlink()` du backup corrompu échouait
            # donc en silence : le fichier illisible restait sur le disque, passait
            # pour un backup valide dans `list_backups()` et occupait un slot de la
            # rotation à 10 — chassant un backup sain. Vérifié par
            # tests/test_database_backup.py::test_backup_corrompu_est_supprime.
            if conn is not None:
                conn.close()

    def _cleanup_old_backups(self, plancher: int = PLANCHER, maintenant: datetime | None = None):
        """Retire les sauvegardes que la rétention par âge ne garde pas (`a_garder`)."""
        try:
            backups = fichiers_de_sauvegarde(self.backup_dir)
            dates = [datetime.fromtimestamp(p.stat().st_mtime) for p in backups]
            etapes = {i for i, p in enumerate(backups) if operation_de(p.name) in ETAPES}
            gardes = a_garder(dates, maintenant or datetime.now(), plancher, etapes)
            for i, backup in enumerate(backups):
                if i not in gardes:
                    backup.unlink()
                    logger.info(f"Ancienne sauvegarde retirée : {backup.name}")
            # Reste d'une copie tuée en route (~0,8 Go), jamais une sauvegarde.
            hier = (maintenant or datetime.now()) - timedelta(days=1)
            for reste in self.backup_dir.glob("backup_*.part"):
                if datetime.fromtimestamp(reste.stat().st_mtime) < hier:
                    self._retirer(reste)

        except (OSError, sqlite3.Error) as e:
            logger.error(f"Erreur nettoyage backups: {e}")

    def restore_backup(self, backup_path: Path) -> bool:
        """
        Restaure un backup

        Args:
            backup_path: Chemin du backup à restaurer

        Returns:
            True si la restauration a réussi
        """
        try:
            if not backup_path.exists():
                logger.error(f"Backup introuvable: {backup_path}")
                return False

            with self.lisible(backup_path) as source:
                return self._restaurer_depuis(source, backup_path)

        except (OSError, sqlite3.Error) as e:
            logger.error(f"❌ Erreur lors de la restauration: {e}")
            return False

    @contextmanager
    def lisible(self, backup_path: Path) -> Iterator[Path]:
        """La sauvegarde sous forme de base ouvrable, le temps du bloc."""
        if backup_path.suffix != COMPRESSE:
            yield backup_path
            return
        temporaire = self.backup_dir / (backup_path.name + ".lue.part")
        try:
            decompresser(backup_path, temporaire)
            yield temporaire
        finally:
            self._retirer(temporaire)

    def _restaurer_depuis(self, source: Path, backup_path: Path) -> bool:
        # La sauvegarde est contrôlée AVANT de toucher à la base actuelle.
        if not self._verify_backup(source):
            logger.error(f"❌ Sauvegarde corrompue, base inchangée : {backup_path}")
            return False
        try:
            # Créer un backup de sécurité de la base actuelle
            if self.db_path.exists():
                safety_backup = self.db_path.with_suffix(".db.before_restore")
                self._sqlite_copy(self.db_path, safety_backup)
                logger.info(f"Backup de sécurité créé: {safety_backup}")

            # Restaurer le backup (API backup SQLite, y compris si la base cible est ouverte)
            self._sqlite_copy(source, self.db_path)

            # Vérifier l'intégrité
            if self._verify_backup(self.db_path):
                logger.info(f"✅ Backup restauré avec succès depuis: {backup_path}")
                return True
            else:
                logger.error("❌ Base restaurée corrompue")
                return False

        except (OSError, sqlite3.Error) as e:
            logger.error(f"❌ Erreur lors de la restauration: {e}")
            return False

    def list_backups(self) -> list:
        """Liste tous les backups disponibles"""
        try:
            backups = sorted(
                fichiers_de_sauvegarde(self.backup_dir),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )

            backup_info = []
            for backup in backups:
                stat = backup.stat()
                backup_info.append(
                    {
                        "path": backup,
                        "name": backup.name,
                        "size_mb": stat.st_size / (1024 * 1024),
                        "created": datetime.fromtimestamp(stat.st_mtime),
                        "operation": operation_de(backup.name),
                    }
                )

            return backup_info

        except (OSError, sqlite3.Error) as e:
            logger.error(f"Erreur listage backups: {e}")
            return []

    def get_backup_stats(self) -> dict:
        """Statistiques sur les backups"""
        try:
            backups = fichiers_de_sauvegarde(self.backup_dir)
            total_size = sum(b.stat().st_size for b in backups)

            return {
                "count": len(backups),
                "total_size_mb": total_size / (1024 * 1024),
                "backup_dir": str(self.backup_dir),
                "latest": max(backups, key=lambda p: p.stat().st_mtime).name if backups else None,
            }

        except (OSError, sqlite3.Error) as e:
            logger.error(f"Erreur stats backups: {e}")
            return {}


# Instance globale
_backup_manager = None


def get_backup_manager() -> DatabaseBackupManager:
    """Retourne l'instance globale du backup manager"""
    global _backup_manager
    if _backup_manager is None:
        _backup_manager = DatabaseBackupManager()
    return _backup_manager


if __name__ == "__main__":
    # Test du système de backup
    from src.utils.logger import configurer_journaux

    configurer_journaux(console="tout")

    manager = DatabaseBackupManager()

    print("\n=== Test du système de backup ===\n")

    # Créer un backup de test
    backup_path = manager.create_backup("test")
    if backup_path:
        print(f"✅ Backup créé: {backup_path}")

    # Lister les backups
    print("\n📋 Backups disponibles:")
    for backup in manager.list_backups():
        print(f"  - {backup['name']}")
        print(f"    Taille: {backup['size_mb']:.2f} MB")
        print(f"    Créé: {backup['created']}")
        print(f"    Opération: {backup['operation']}")
        print()

    # Stats
    stats = manager.get_backup_stats()
    print("\n📊 Statistiques:")
    print(f"  Nombre de backups: {stats['count']}")
    print(f"  Taille totale: {stats['total_size_mb']:.2f} MB")
    print(f"  Dernier backup: {stats['latest']}")
