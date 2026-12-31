"""Bootstrap Alembic pour bases pré-Alembic (phase E1d).

Rôle : rendre une base créée par l'ancien mécanisme (`db.py` : CREATE TABLE +
migrations `user_version`, SANS table `alembic_version`) reconnaissable par
Alembic, en la **stampant** à la révision de base — sans rejouer d'`upgrade`
(le schéma est déjà là).

Mapping legacy → Alembic :
    PRAGMA user_version = 46  ≡  révision « e1_initial_schema » (head actuel)

**Permanent, pas one-shot** : `ensure_stamped()` est appelé à CHAQUE init de la
base. Tant que `alembic_version` est absente (ex. un backup pré-Alembic restauré
via `database_backup.py`), la base est re-stampée ; une fois stampée, c'est un
simple test de présence de table (aucun import Alembic). C'est ce qui garantit
qu'après E3 (`alembic upgrade head` au démarrage), une base restaurée garde un
chemin de migration cohérent.

E3a : `ensure_stamped` amène désormais une base pré-Alembic AVEC schéma à
user_version 46 (copie gelée `legacy_migrations.run_migrations`) AVANT de la
stamper — indispensable pour un backup restauré à un `user_version < 46` une
fois que `run_migrations` aura quitté le chemin normal de `db.py` (E3b). Une
base VIERGE n'est PAS stampée : `alembic upgrade head` la créera de zéro (E3b).

Imports Alembic/SQLAlchemy **paresseux** (dans `_stamp_legacy`) : le démarrage
normal (base déjà stampée) ne paie jamais le coût d'import.
"""

import functools
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

from src.persistence.moteur import creer_moteur
from src.utils.logger import get_logger

logger = get_logger(__name__)

# Racine du projet (src/persistence/bootstrap.py → parent×3) : y trouver alembic/.
_ALEMBIC_DIR = Path(__file__).resolve().parent.parent.parent / "alembic"

# user_version 46 (dernière entrée de _MIGRATIONS dans db.py) ≡ cette révision.
LEGACY_HEAD_REVISION = "e1_initial_schema"


def make_alembic_config(connection=None):
    """Construit une Config Alembic SANS fichier .ini (donc sans reconfigurer le
    logging global de l'app via fileConfig) : seul `script_location` est requis,
    la connexion déjà ouverte est passée par `attributes` (cf. alembic/env.py).
    """
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(_ALEMBIC_DIR))
    if connection is not None:
        cfg.attributes["connection"] = connection
    return cfg


def _has_alembic_version(db_path: str) -> bool:
    # `closing` : le gestionnaire de contexte d'une connexion sqlite3 ne fait que
    # commit/rollback, il ne FERME pas — d'où les `ResourceWarning: unclosed
    # database` semés dans la suite de tests (Python 3.13 les signale au GC).
    with closing(sqlite3.connect(db_path)) as conn:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='alembic_version'"
        ).fetchone()
    return row is not None


def _has_schema(db_path: str) -> bool:
    """La base a-t-elle déjà le schéma métier (table `artists`) ? Sert à
    distinguer une base VIERGE (à créer par `alembic upgrade head`) d'une base
    pré-Alembic AVEC schéma (à stamper)."""
    with closing(sqlite3.connect(db_path)) as conn:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='artists'"
        ).fetchone()
    return row is not None


def _catch_up_legacy(db_path: str) -> None:
    """Amène une base pré-Alembic à `user_version = 46` (schéma complet) via la
    copie GELÉE des migrations legacy, AVANT de la stamper à `e1_initial_schema`.

    Indispensable pour un vieux backup restauré (`user_version < 46`, colonnes
    manquantes) : le stamper sans rattraper mentirait sur son schéma. Sur une
    base déjà à 46, `run_migrations` sort immédiatement (no-op).
    """
    from src.persistence.legacy_migrations import run_migrations

    with closing(sqlite3.connect(db_path)) as conn:
        run_migrations(conn.cursor())
        conn.commit()


def _stamp_legacy(db_path: str) -> None:
    """Stampe la base à `LEGACY_HEAD_REVISION` (= e1_initial_schema), PAS au head.

    Une base legacy (user_version 46) est au schéma e1 ; la stamper à e1 laisse
    `upgrade_to_head` appliquer les révisions suivantes (e4 observations…). La
    stamper au head sauterait ces révisions (tables jamais créées).
    """
    from alembic import command

    engine = creer_moteur(db_path)
    try:
        with engine.connect() as connection:
            command.stamp(make_alembic_config(connection), LEGACY_HEAD_REVISION)
            connection.commit()
    finally:
        engine.dispose()


def ensure_stamped(db_path: str) -> None:
    """Rend une base pré-Alembic reconnaissable par Alembic.

    - base déjà stampée (`alembic_version` présente) → rien ;
    - base VIERGE (pas de schéma) → rien : c'est `alembic upgrade head` (E3) qui
      crée tout depuis la révision de base — surtout NE PAS stamper une base
      vide (elle serait déclarée « à jour » sans aucune table) ;
    - base pré-Alembic AVEC schéma → rattrapage legacy jusqu'à 46 puis stamp à
      `e1_initial_schema` (le schéma est déjà là, on ne rejoue pas l'upgrade).

    Idempotent et permanent (voir docstring module). Non fatal : en cas d'échec,
    on log un warning et on continue.
    """
    if _has_alembic_version(db_path):
        return
    if not _has_schema(db_path):
        return
    try:
        _catch_up_legacy(db_path)
        _stamp_legacy(db_path)
        logger.info(f"Base stampée Alembic à '{LEGACY_HEAD_REVISION}' : {db_path}")
    except Exception as e:  # noqa: BLE001 — bootstrap best-effort (surface Alembic large)
        logger.warning(f"Stamp Alembic impossible ({db_path}) : {e}")


def _current_revision(db_path: str) -> str | None:
    """Révision Alembic courante de la base (None si pas d'`alembic_version`)."""
    from alembic.runtime.migration import MigrationContext

    engine = creer_moteur(db_path)
    try:
        with engine.connect() as conn:
            return MigrationContext.configure(conn).get_current_revision()
    finally:
        engine.dispose()


@functools.cache
def _head_revision() -> str:
    """Révision head du dossier `alembic/versions` (sans toucher la base).

    Lue UNE fois par processus : Alembic recharge chaque fichier de révision
    pour la trouver — 126 des 150 ms d'un `DataManager()` sur une base déjà à
    jour (56 révisions, mesuré 2026-10-26), un coût qui grandit avec chaque
    migration. Les révisions ne changent pas pendant que l'app tourne."""
    from alembic.script import ScriptDirectory

    return ScriptDirectory.from_config(make_alembic_config()).get_current_head()


class MigrationHorsDeMain(RuntimeError):
    """Une migration que `main` n'a pas allait s'appliquer à la vraie base."""


def _revisions_en_attente(db_path: str) -> list[Path]:
    """Les fichiers des révisions qu'un upgrade appliquerait à cette base."""
    from alembic.script import ScriptDirectory

    script = ScriptDirectory.from_config(make_alembic_config())
    revisions = script.iterate_revisions(_head_revision(), _current_revision(db_path))
    return [Path(r.path) for r in revisions]


def absentes_de_main(fichiers: list[Path], depot: Path) -> list[str]:
    """Ceux de ces fichiers du dépôt que la branche `main` n'a pas (commités). Sans git ni
    branche `main` (archive téléchargée), rien ne se vérifie : aucun."""

    def git(*args: str) -> bool:
        commande = ["git", "-C", str(depot), *args]
        return subprocess.run(commande, capture_output=True, check=False).returncode == 0

    try:
        main = next(
            (r for r in ("main", "origin/main") if git("rev-parse", "--verify", "-q", r)), None
        )
        if main is None:
            return []
        racine = depot.resolve()
        chemins = {f.name: f.resolve().relative_to(racine).as_posix() for f in fichiers}
        return sorted(n for n, c in chemins.items() if not git("cat-file", "-e", f"{main}:{c}"))
    except FileNotFoundError:  # git n'est pas installé
        return []


def refuser_migration_hors_de_main(db_path: str) -> None:
    """La vraie base ne reçoit que les migrations de `main` : l'ouvrir suffit à la migrer,
    et une branche ouverte dans le dossier principal l'a passée en e79, que `main` ne
    savait plus ouvrir (2026-12-31). Une copie n'est pas visée."""
    from src.utils.donnees_lues import est_la_base_du_depot

    if not est_la_base_du_depot(db_path):
        return
    absentes = absentes_de_main(_revisions_en_attente(db_path), _ALEMBIC_DIR.parent)
    if absentes:
        raise MigrationHorsDeMain(
            f"Migration absente de `main` ({', '.join(absentes)}) : la vraie base n'est pas "
            "migrée, sinon `main` ne l'ouvrirait plus. Fusionner la branche dans `main` "
            "d'abord, ou travailler sur une copie (scripts/copie_base.py)."
        )


def backup_before_upgrade(db_path: str) -> "Path | None":
    """Sauvegarde la base SI un upgrade va réellement s'appliquer.

    Refuse d'abord la vraie base à une migration que `main` n'a pas
    (`refuser_migration_hors_de_main`) : l'exception arrête l'upgrade.

    No-op dans les deux cas où il n'y a rien à protéger : base déjà à head
    (démarrage normal, aucun coût) ou base VIERGE (rien dedans).

    **Point unique de décision**, appelé par les DEUX chemins qui migrent :
    `upgrade_to_head` (l'app) et `alembic/env.py` (la ligne de commande). Le
    backup ne vivait que dans le premier — un `alembic upgrade head` lancé au
    terminal migrait donc sans filet, ce qui s'est vu le 2026-09-05.

    N'est PAS appelé depuis la branche « connexion injectée » d'`env.py` : les
    tests passent par là, et ils n'ont pas à semer des fichiers de backup.

    None = rien à protéger (déjà à head, ou base vierge). Une sauvegarde RATÉE
    lève `SauvegardeImpossible`, qui arrête la migration : ne pas l'attraper.
    """
    if _current_revision(db_path) == _head_revision():
        return None
    if not _has_schema(db_path):
        return None
    refuser_migration_hors_de_main(db_path)

    from src.utils.database_backup import DatabaseBackupManager

    return DatabaseBackupManager(db_path=db_path).create_backup("before_alembic_upgrade")


def upgrade_to_head(db_path: str) -> None:
    """Applique les révisions Alembic en attente (`alembic upgrade head`).

    - base déjà à head → no-op (démarrage normal : aucun coût de migration) ;
    - base VIERGE (révision courante None) → crée tout le schéma depuis la
      révision de base ;
    - base en retard (révision < head) → applique les révisions manquantes.

    Backup automatique AVANT tout upgrade qui modifie réellement la base (et
    seulement si elle a déjà un schéma à protéger — une base vierge n'a rien à
    sauvegarder). FATAL : sans schéma applicable, l'app ne peut pas tourner.
    """
    from alembic import command

    current = _current_revision(db_path)
    head = _head_revision()
    if current == head:
        return

    # Un upgrade va s'appliquer : sauvegarder d'abord si la base a des données.
    # Décision factorisée (partagée avec `alembic/env.py`, cf. son docstring).
    backup_before_upgrade(db_path)

    engine = creer_moteur(db_path)
    try:
        with engine.connect() as connection:
            command.upgrade(make_alembic_config(connection), "head")
            connection.commit()
        logger.info(f"Alembic upgrade head appliqué ({current} → {head}) : {db_path}")
    finally:
        engine.dispose()


def ecarts_au_schema(db_path: str) -> list[str]:
    """Colonnes de la base PHYSIQUE qui divergent de `schema.py`.

    Les tests comparent des bases NEUVES (`test_alembic_baseline`) : ils ne
    voient pas une colonne restée sur une vraie base parce qu'une migration
    l'a oubliée — `tracks.musical_key`, laissée par e12 et retirée par e47.
    Rend une ligne lisible par écart (colonne en trop ou manquante), vide si
    la base est conforme. Lecture seule, sans effet.
    """
    from src.persistence.schema import metadata

    ecarts: list[str] = []
    with closing(sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)) as conn:
        for table in metadata.sorted_tables:
            physiques = {r[1] for r in conn.execute(f"PRAGMA table_info({table.name})")}
            if not physiques:
                ecarts.append(f"{table.name} : table absente")
                continue
            declarees = {c.name for c in table.columns}
            ecarts += [
                f"{table.name}.{c} : en base, absente de schema.py"
                for c in sorted(physiques - declarees)
            ]
            ecarts += [
                f"{table.name}.{c} : déclarée, absente de la base"
                for c in sorted(declarees - physiques)
            ]
    return ecarts
