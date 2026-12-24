"""Les fichiers d'une source de certification : sauvegardes et sidecar de fraîcheur.

Chaque organisme avait inventé sa propre sauvegarde, et le relevé du 2026-09-09
montre qu'aucune convention n'était partagée — quatre sources, quatre façons :

    RIAA  backups/certif_riaa_backup_<ts>.csv   copie   par RUN
    BPI   backups/certif_bpi_backup_<ts>.csv    copie   à chaque écriture
    BRMA  backups/backup_<ts>.csv               PAS une copie
    SNEP  à côté du fichier, -backup-<ts>.csv   copie   seulement en cas de purge

Deux de ces quatre étaient des défauts de sûreté. BRMA ne copiait pas le fichier :
il re-sérialisait `self.existing_db`, l'état chargé au démarrage — ce qui était
sauvegardé n'était donc pas ce qui était écrasé, et deux enregistrements
successifs dans la même session sauvegardaient deux fois le même état initial.
SNEP, lui, ne sauvegardait que lorsque `purger_fantomes` retirait quelque chose,
alors que `rebuild` réécrit le clean à chaque appel.

Comme `cert_clean_report`, ce module ne connaît AUCUN chemin : l'appelant passe
le sien. C'est ce qui permet aux tests de le faire travailler dans un `tmp_path`
sans monkeypatcher quoi que ce soit.

**Quand sauvegarder** : par RUN, pas par écriture. La règle a été tranchée sur
RIAA — un balayage qui fusionne trente fois ne doit pas laisser trente copies de
5 Mo, sans quoi le bruit finit par cacher la sauvegarde qui compte. Les appelants
qui écrivent en boucle passent donc `backup=False` après la première fois.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from datetime import date, datetime, timedelta
from pathlib import Path

from src.utils.fichiers_json import ecrire_atomique, lire_cache, remplacer
from src.utils.logger import get_logger

logger = get_logger(__name__)

#: Nom d'une sauvegarde : `<nom du fichier>_backup_<AAAAMMJJ_HHMMSS>.csv`.
#: L'horodatage est en tête-bêche lexicographique/chronologique, ce dont la purge
#: se sert pour trier SANS toucher au `mtime` (qu'une copie ou une restauration
#: réécrit, et qui mentirait donc sur l'ancienneté réelle).
_HORODATAGE = "%Y%m%d_%H%M%S"
_MOTIF = re.compile(r"^(?P<base>.+)_backup_\d{8}_\d{6}$")

#: Sauvegardes conservées par fichier logique : les `_DERNIERES` plus récentes,
#: puis la PREMIÈRE de chaque jour (l'état d'avant le travail du jour), en
#: remontant. `garder=0` désactive la purge.
_GARDER_PAR_DEFAUT = 10

#: Les dix plus récentes tenaient toutes dans un seul lot de recherches par
#: artiste (7 copies de `certif_snep` en 9 minutes le 2026-12-21) : l'état
#: d'avant le lot n'existait plus nulle part (F6 de la revue du 2026-12-22).
_DERNIERES = 3


def dossier_backups(chemin: Path) -> Path:
    """Le dossier `backups/` voisin du fichier."""
    return Path(chemin).parent / "backups"


def sauvegarder(chemin: Path, *, garder: int = _GARDER_PAR_DEFAUT) -> Path | None:
    """Copie horodatée de `chemin` dans son dossier `backups/`.

    Rend le chemin de la copie, ou `None` si le fichier n'existe pas — c'est le
    cas du tout premier run, et ce n'est pas une erreur : les nettoyeurs posent
    déjà le résultat dans `report["backup"]`, qui vaut alors simplement rien.

    La copie est un `shutil.copy2`, donc conforme à l'octet près : c'est la seule
    forme qui permette une restauration fidèle, et c'est précisément ce qui
    manquait à BRMA.
    """
    chemin = Path(chemin)
    if not chemin.exists():
        return None

    bdir = dossier_backups(chemin)
    bdir.mkdir(parents=True, exist_ok=True)
    copie = bdir / f"{chemin.stem}_backup_{datetime.now():{_HORODATAGE}}{chemin.suffix}"
    shutil.copy2(chemin, copie)

    if garder:
        _purger(bdir, chemin.stem, chemin.suffix, garder)
    return copie


def _purger(bdir: Path, base: str, suffixe: str, garder: int) -> None:
    """Ne conserve que `garder` sauvegardes de `base` au plus : les `_DERNIERES`
    plus récentes et la première de chacun des derniers jours.

    C'est le seul endroit du module qui SUPPRIME, d'où trois restrictions
    délibérées : on ne regarde que le dossier `backups/`, on n'accepte que les
    noms qui correspondent EXACTEMENT au motif écrit par `sauvegarder` (un
    fichier déposé là à la main est donc intouchable), et le tri se fait sur le
    nom — l'horodatage y est ordonné, alors que le `mtime` ne l'est plus dès
    qu'on a copié ou restauré le fichier.
    """
    connues = sorted(
        f
        for f in bdir.glob(f"*{suffixe}")
        if (m := _MOTIF.match(f.stem)) is not None and m.group("base") == base
    )
    if not garder:
        return
    premieres: dict[str, Path] = {}
    for f in connues:
        premieres.setdefault(f.stem.rsplit("_", 2)[1], f)
    gardees = set(connues[-min(_DERNIERES, garder) :])
    for f in sorted(premieres.values(), reverse=True):
        if len(gardees) >= garder:
            break
        gardees.add(f)
    for vieille in (f for f in connues if f not in gardees):
        try:
            vieille.unlink()
        except OSError as e:  # un fichier verrouillé ne doit pas casser le run
            logger.warning(f"Sauvegarde {vieille.name} non retirée : {e}")


def a_jour(derive: Path, *sources: Path) -> bool:
    """Le fichier dérivé existe-t-il, écrit APRÈS chacune de ses `sources` ?

    Une recherche par artiste sans ligne nouvelle n'a alors rien à réécrire :
    dériver le clean RIAA prend 17 s, rejouées à chaque nom, et chaque passage
    laissait deux sauvegardes identiques (F6 de la revue du 2026-12-22). Un
    processus tué entre le brut et le clean laisse le clean plus ancien : le
    passage suivant le refait. Une RÈGLE de dérivation qui change ne se voit pas
    ici : c'est « Nettoyer » ou la mise à jour globale, qui dérivent toujours.
    """
    derive = Path(derive)
    if not derive.exists():
        return False
    ecrit = derive.stat().st_mtime_ns
    return all(s.stat().st_mtime_ns <= ecrit for s in map(Path, sources) if s.exists())


def ecrire_csv(df, chemin: Path) -> None:
    """Écrit un CSV de certifs (brut ou clean) sans jamais le laisser à moitié
    écrit : à côté, puis mis en place, en attendant un lecteur (`fichiers_json.
    remplacer` : une mise à jour tourne pendant un run qui lit ce corpus). Un processus tué par le délai d'un lot
    pendant `to_csv` tronquait le corpus (F7 de la revue du 2026-12-22) ; seul
    BRMA le faisait. → garde : `tests/test_cert_store.py` (crible)."""
    _poser(chemin, lambda tmp: df.to_csv(tmp, index=False, encoding="utf-8-sig"))


def poser_fichier(source: Path, chemin: Path) -> None:
    """Met une copie de `source` à la place de `chemin`, sans état intermédiaire
    (`source` peut être sur un autre volume : le dossier temporaire)."""
    _poser(chemin, lambda tmp: shutil.copy2(source, tmp))


def _poser(chemin: Path, ecrire) -> None:
    chemin = Path(chemin)
    chemin.parent.mkdir(parents=True, exist_ok=True)
    tmp = chemin.with_name(f"{chemin.name}.{os.getpid()}.tmp")
    try:
        ecrire(tmp)
        remplacer(tmp, chemin)
    finally:
        tmp.unlink(missing_ok=True)


# ── Sidecar de fraîcheur ──────────────────────────────────────────────────────
#
# Les quatre sources écrivaient le leur : trois copies quasi littérales du même
# corps, plus une réimplémentation divergente chez BRMA. Le format est pourtant
# commun, et il est LU par un seul endroit — `cert_source.read_freshness`, qui
# alimente le panneau « État des certifications ». Une seule décision de scrape
# en dépend, `couvert_jusqu_au` (plus bas) : le départ de `--auto` chez RIAA et
# BPI. SNEP et BRMA relisent l'année courante, et la détection de trous lit les
# dates dans les CSV bruts.
#
# Pour le reste, l'enjeu est un AFFICHAGE, mais un affichage qui dure : un run partiel
# horodatait comme un run complet, et la coche verte survivait à la boîte
# d'erreur qui la contredisait. D'où `partial`.


def ecrire_fraicheur(
    meta_path: Path,
    source: str,
    *,
    count: int | None = None,
    partial: str = "",
    extra: dict | None = None,
) -> None:
    """Écrit le sidecar : `updates[source]`, `count`, et l'état d'incomplétude.

    `partial` est POSÉ ou EFFACÉ à chaque écriture, **par clé de source**. C'est
    la moitié qui compte : sans l'effacement, l'avertissement d'un run raté
    collerait au suivant qui a réussi, et un panneau qui crie toujours ne
    signale plus rien. Par clé, parce qu'une récupération par ARTISTE ne doit ni
    lever ni poser le drapeau d'un balayage GLOBAL.

    `count=None` conserve le compte déjà écrit — c'est à l'appelant, qui connaît
    son CSV, de le recalculer s'il veut le rafraîchir.

    `extra` absorbe les champs propres à une source (BRMA écrit `total_records`,
    `new_records_added`, `unique_artists`). Ils n'ont pas à remonter ici : ce
    module connaît la FORME commune, pas les particularités.
    """
    # Illisible : réécrit, une copie `.illisible-<date>` restant à côté.
    meta = lire_cache(meta_path)

    now = datetime.now().isoformat()
    updates = meta.get("updates") or {}
    updates[source] = now

    partiels = meta.get("partial") or {}
    if partial:
        partiels[source] = partial
    else:
        partiels.pop(source, None)

    meta.update(
        {
            "last_update": now,
            "last_source": source,
            "count": count if count is not None else meta.get("count"),
            "updates": updates,
        }
    )
    # Absente quand tout va bien : un sidecar sain n'a pas à porter une clé vide.
    if partiels:
        meta["partial"] = partiels
    else:
        meta.pop("partial", None)
    if extra:
        meta.update(extra)

    ecrire_atomique(meta_path, meta)


# ── Jusqu'où la source a été LUE ──────────────────────────────────────────────
#
# `--auto` partait de la dernière certification du clean (RIAA) ou d'une fenêtre
# fixe de 31 jours (BPI). Or les recherches par ARTISTE ajoutent des dates
# récentes au clean : la RIAA croyait avoir lu tout ce qui précède. Relevé du
# 2026-12-22 : RIAA presque vide du 01/10 au 11/11 et du 16 au 26/11, BPI du
# 31/08 au 11/10. Le repère ne bouge que sur une période globale lue en entier.

_COUVERTURE = "couvert_jusqu_au"

#: Jours relus AVANT le repère : une source publie des certifications datées de
#: quelques jours ou semaines plus tôt.
RECOUVREMENT_JOURS = 30

#: Sans repère (sidecar d'avant le 2026-12-22, ou perdu), recul depuis la
#: dernière date connue. Couvre les trous relevés ce jour-là.
RECUL_SANS_REPERE_JOURS = 120


def lire_couverture(meta_path: Path) -> date | None:
    """Le jour jusqu'où la source a été lue SANS TROU, ou `None` sans repère."""
    try:
        brut = json.loads(Path(meta_path).read_text(encoding="utf-8")).get(_COUVERTURE)
        return date.fromisoformat(brut) if brut else None
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError) as e:
        logger.warning(f"Repère de couverture illisible ({Path(meta_path).name}) : {e}")
        return None


def depart_auto(meta_path: Path, derniere_connue: date) -> date:
    """D'où repart une mise à jour automatique."""
    repere = lire_couverture(meta_path)
    if repere is None:
        return derniere_connue - timedelta(days=RECUL_SANS_REPERE_JOURS)
    return repere - timedelta(days=RECOUVREMENT_JOURS)


def avancer_couverture(meta_path: Path, debut: date, fin: date, *, amorce: bool = False) -> None:
    """Note que [`debut`, `fin`] a été lu EN ENTIER.

    Le repère n'avance que si la période le touche : relire 2006, ou un mois
    récent isolé, ne dit rien de ce qui sépare le repère de ce mois. Il ne
    recule jamais. `amorce` pose le premier repère, réservé à `--auto`.
    """
    repere = lire_couverture(meta_path)
    if repere is None:
        if not amorce:
            return
    elif debut > repere or fin <= repere:
        return
    meta = {}
    if Path(meta_path).exists():
        try:
            meta = json.loads(Path(meta_path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            logger.warning(f"Repère de couverture non écrit ({Path(meta_path).name}) : {e}")
            return
    meta[_COUVERTURE] = fin.isoformat()
    ecrire_atomique(meta_path, meta)
