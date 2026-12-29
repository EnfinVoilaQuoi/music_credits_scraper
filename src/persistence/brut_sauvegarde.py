"""Copies du BRUT (`data/brut/brut.db`, chantier E) — 2026-10-20.

Le brut n'était dans AUCUNE sauvegarde : `DatabaseBackupManager` ne copie que
`music_credits.db`. Le reconstruire coûterait 1,5 à 2 jours de runs, et la
lecture PRÉCÉDENTE de chaque page (le brut en garde deux) ne se reconstruit
pas du tout.

Une copie par l'API backup de SQLite (cohérente pendant que le brut s'écrit,
en WAL), au plus une par `brut_backup_jours` (1), les `GARDEES` (2) dernières
gardées plus UNE plus ancienne, d'environ une semaine (`a_garder`), vers `config.BRUT_BACKUP_DIR` — idéalement un AUTRE disque que
`data/`. Les corps sont déjà compressés (zlib) : pas de recompression. Sans
dossier réglé, rien n'est écrit.
"""

from __future__ import annotations

import shutil
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from src.utils.logger import get_logger

logger = get_logger(__name__)

#: Les dernières copies, toujours gardées (décision utilisateur 2026-10-20).
GARDEES = 2
#: Âge à partir duquel la copie ancienne cède la place (décision 2026-12-22 : une
#: copie par jour ; deux copies de la veille ne couvrent pas une erreur vue tard).
ANCIENNE = timedelta(days=7)
_PREFIXE, _SUFFIXE = "brut_", ".db"
_FORMAT = "%Y%m%d_%H%M%S"
#: Marge d'espace libre exigée en plus de la taille du brut.
_MARGE = 1.1


def copies(dossier: Path) -> list[tuple[datetime, Path]]:
    """Les copies présentes dans `dossier`, de la plus récente à la plus
    ancienne. Un fichier au nom illisible n'en est pas une (jamais supprimé)."""
    trouvees = []
    for chemin in Path(dossier).glob(f"{_PREFIXE}*{_SUFFIXE}"):
        try:
            quand = datetime.strptime(chemin.name[len(_PREFIXE) : -len(_SUFFIXE)], _FORMAT)
        except ValueError:
            continue
        trouvees.append((quand, chemin))
    return sorted(trouvees, reverse=True)


def a_garder(dates: list[datetime]) -> set[datetime]:
    """PUR. Les `GARDEES` dernières, plus UNE ancienne : la plus vieille reste
    jusqu'à ce qu'une copie sortante ait `ANCIENNE` de moins qu'elle, puis lui
    cède la place (elle a donc de 2 à 8 jours au rythme d'une copie par jour)."""
    ordre = sorted(dates, reverse=True)
    gardees, reste = ordre[:GARDEES], ordre[GARDEES:]
    if reste:
        relais = [d for d in reste if d - reste[-1] >= ANCIENNE]
        gardees.append(relais[-1] if relais else reste[-1])
    return set(gardees)


def a_faire(dossier: Path, maintenant: datetime, jours: int) -> bool:
    """La dernière copie a-t-elle au moins `jours` jours (ou n'y en a-t-il aucune) ?"""
    presentes = copies(dossier)
    return not presentes or maintenant - presentes[0][0] >= timedelta(days=jours)


def sauvegarder(
    source: Path,
    dossier: Path,
    *,
    maintenant: datetime | None = None,
    jours: int = 1,
    forcer: bool = False,
    progres: Callable[[str], None] | None = None,
) -> Path | None:
    """Copie `source` dans `dossier` si la dernière copie a `jours` jours (ou
    `forcer`), puis ne garde que celles d'`a_garder`. Rend le chemin
    écrit, ou None (rien à faire). Lève `OSError` / `sqlite3.Error` : c'est
    l'appelant qui décide (le run le DIT et continue). `progres` reçoit une
    ligne par tranche de pages copiée : la copie dure ~18 min sur le disque
    externe, plus que le gel de `scripts/lot_runs.py` si le journal du run ne
    bouge pas (2026-10-30)."""
    maintenant = maintenant or datetime.now()
    source, dossier = Path(source), Path(dossier)
    if not source.exists():
        return None
    dossier.mkdir(parents=True, exist_ok=True)
    if not forcer and not a_faire(dossier, maintenant, jours):
        return None
    if _copie_en_cours(dossier, maintenant):
        logger.info("Copie du brut déjà en cours dans un autre programme : rien à faire")
        return None
    besoin = source.stat().st_size * _MARGE
    libre = shutil.disk_usage(dossier).free
    if libre < besoin:
        raise OSError(
            f"espace insuffisant dans {dossier} : {libre / 1e9:.1f} Go libres, "
            f"{besoin / 1e9:.1f} Go nécessaires"
        )
    cible = dossier / f"{_PREFIXE}{maintenant.strftime(_FORMAT)}{_SUFFIXE}"
    partielle = cible.with_name(cible.name + ".part")
    # Écrite sous un autre nom, renommée une fois COMPLÈTE : une copie
    # interrompue n'est jamais prise pour une copie (ni ne chasse la bonne).
    # L'API backup n'écrit pas la source.
    _oter_les_copies_interrompues(dossier, maintenant)
    with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(partielle)) as dest:
        # La copie par tranches repart de ZÉRO quand un autre programme écrit la
        # source : un run lancé pendant la fin de run la faisait tourner sans fin.
        # Une lecture ouverte tient la même version du début à la fin (R3, 2026-12-25).
        src.execute("BEGIN")
        src.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
        src.backup(dest, pages=_PAGES_PAR_TRANCHE, progress=_rapporteur(progres))
    partielle.replace(cible)
    presentes = copies(dossier)
    gardees = a_garder([quand for quand, _ in presentes])
    for quand, ancienne in presentes:
        if quand not in gardees:
            ancienne.unlink()
    logger.info(f"💾 Brut copié : {cible} ({cible.stat().st_size / 1e6:.0f} Mo)")
    return cible


def _copie_en_cours(dossier: Path, maintenant: datetime) -> bool:
    """Un autre programme copie-t-il déjà ? Quatre audits finis ensemble en lançaient
    quatre, 45 Go et le disque saturé (2026-12-29)."""
    return any(
        maintenant - datetime.fromtimestamp(p.stat().st_mtime) < _COPIE_VIVANTE
        for p in dossier.glob(f"{_PREFIXE}*{_SUFFIXE}.part")
    )


def _oter_les_copies_interrompues(dossier: Path, maintenant: datetime) -> None:
    """Les `.part` d'une copie tuée, jusqu'à 21 Go que rien ne retirait. Celle de
    moins d'un jour peut être en cours."""
    for partielle in dossier.glob(f"{_PREFIXE}*{_SUFFIXE}.part"):
        age = maintenant - datetime.fromtimestamp(partielle.stat().st_mtime)
        if age > timedelta(days=1):
            partielle.unlink()
            logger.info(f"🧹 Copie du brut interrompue, retirée : {partielle.name}")


#: Un `.part` écrit depuis moins longtemps que ça : la copie tourne encore.
_COPIE_VIVANTE = timedelta(minutes=10)

#: Pages copiées par tranche (4 Kio la page : 32 Mio par tranche).
_PAGES_PAR_TRANCHE = 8192


def _rapporteur(progres: Callable[[str], None] | None):
    """Le rappel de `sqlite3.Connection.backup` : une ligne par tranche."""
    if progres is None:
        return None

    def rapporter(_statut, restantes, total) -> None:
        progres(f"   … brut : {total - restantes} / {total} pages")

    return rapporter


def meme_disque(a: Path, b: Path) -> bool:
    """Deux chemins sur le même volume (Windows : même lettre de lecteur)."""
    return Path(a).resolve().anchor.lower() == Path(b).resolve().anchor.lower()


def sauvegarder_en_fin_de_run(progres: Callable[[str], None] | None = None) -> str | None:
    """Le geste de fin de run CLI. Rend une ligne de bilan, ou None (rien à
    dire). Ne lève pas : une copie manquée ne fait pas échouer le run."""
    from src import config
    from src.persistence import brut

    if not brut.CHEMIN.exists():
        return None
    dossier = config.BRUT_BACKUP_DIR
    if dossier is None:
        return "⚠️ brut non sauvegardé : régler BRUT_BACKUP_DIR (.env), idéalement un autre disque"
    try:
        brut.fermer()  # la connexion du run : la copie lit un état commité
        cible = sauvegarder(
            brut.CHEMIN, dossier, jours=config.settings.brut_backup_jours, progres=progres
        )
    except (OSError, sqlite3.Error) as e:
        logger.warning(f"Copie du brut vers {dossier} impossible : {e}")
        return f"⚠️ copie du brut impossible : {e}"
    if cible is None:
        return None
    avertissement = " — ⚠️ même disque que data/" if meme_disque(cible, brut.CHEMIN) else ""
    return f"💾 brut copié : {cible}{avertissement}"
