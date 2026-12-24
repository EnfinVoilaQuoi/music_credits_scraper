"""Le magasin d'une source de certifications : un brut qui accumule, un clean qui en dérive.

BPI, RIAA et BRMA portaient chacun leur copie de cette chaîne (lire le brut,
fusionner, dériver, sauvegarder, écrire, horodater, prévenir le matcher), et
cinq défauts de la revue du 2026-12-22 (F1, F2, F3, F7, F12) étaient des
divergences entre ces copies. Une source ne déclare plus que ce qui lui est
propre : ses colonnes (`aligner`), ce qui fait l'identité d'une ligne du brut
(`identite`) et comment le clean se dérive (`deriver`).

SNEP n'a pas de `Depot` : son brut est l'export du site, en texte, et son clean
ACCUMULE au lieu de dériver du seul brut (`snep_build.rebuild`). Il partage
l'écriture du clean, `poser_clean`.

Les fichiers eux-mêmes (sauvegardes, écriture atomique, sidecar, repère de
couverture) sont dans `cert_store`. → garde : `tests/test_cert_depot.py`
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pandas as pd

from src.utils import cert_clean_report, cert_store
from src.utils.logger import get_logger

logger = get_logger(__name__)

_ENTIER_FLOTTE = re.compile(r"-?\d+\.0")


def texte(valeur) -> str:
    """Valeur → texte, l'absence donnant «  » et jamais « None » ni « nan ».

    Un entier passé par une colonne pandas à trous ressort en float
    (`400000.0`) et ne reconnaît plus « 400000 » dans la dédup exacte du brut
    (mesuré le 2026-09-17 : 12 doublons, 62 « unités incohérentes »). Les
    chaînes déjà écrites ainsi sont ramenées aussi, pour que le brut se répare.
    """
    if valeur is None or (isinstance(valeur, float) and pd.isna(valeur)):
        return ""
    if isinstance(valeur, float) and valeur.is_integer():
        return str(int(valeur))
    lu = str(valeur).strip()
    return lu[:-2] if _ENTIER_FLOTTE.fullmatch(lu) else lu


def aligner_colonnes(df: pd.DataFrame, colonnes: list[str]) -> pd.DataFrame:
    """`df` restreint et complété aux `colonnes`, dans leur ordre (manquante → «  »)."""
    df = df[[c for c in df.columns if c in colonnes]].copy()
    for colonne in colonnes:
        if colonne not in df.columns:
            df[colonne] = ""
    return df[colonnes]


def aligner_en_texte(df: pd.DataFrame, colonnes: list[str]) -> pd.DataFrame:
    """Les `colonnes`, tout en TEXTE : ce qui rend l'accumulation idempotente.

    Le brut est relu d'un CSV, donc en `str`, alors que les lignes fraîches
    portent de vrais entiers. Sans forme commune, la dédup exacte ne reconnaît
    pas ses propres lignes et le brut double à chaque ré-import, en silence :
    le clean, lui, dédoublonne sur sa clé métier et reste juste.
    """
    return aligner_colonnes(df, colonnes).apply(lambda colonne: colonne.map(texte))


def lire_csv(chemin: Path) -> pd.DataFrame:
    """Un CSV de certifs, tout en texte. `keep_default_na=False` : un titre
    « NULL » ou « NA » n'est pas un vide."""
    return pd.read_csv(chemin, encoding="utf-8-sig", dtype=str, keep_default_na=False).fillna("")


def poser_clean(df: pd.DataFrame, chemin: Path, *, backup: bool = True) -> Path | None:
    """Écrit un clean, sauvegarde avant, matcher prévenu après. Rend la sauvegarde.

    C'est l'ÉCRIVAIN qui sait que le fichier a changé : un matcher vivant dans
    ce processus servirait encore l'état d'avant (en sous-processus, le cas de
    la GUI, il n'a jamais été instancié et l'appel ne fait rien).
    """
    from src.utils.cert_matcher import reset_cert_matcher

    copie = cert_store.sauvegarder(chemin) if backup else None
    cert_store.ecrire_csv(df, chemin)
    reset_cert_matcher()
    return copie


@dataclass(frozen=True)
class Depot:
    """Les trois fichiers d'une source, et les règles qui lui sont propres."""

    nom: str
    brut: Path  # union permanente des lectures : rien ne s'y retire
    clean: Path  # dérivé, le seul que lit le matcher
    meta: Path  # sidecar de fraîcheur
    #: Colonnes de la source, dans l'ordre : lignes fraîches ET brut relu.
    aligner: Callable[[pd.DataFrame], pd.DataFrame]
    #: (brut, rapport ou None) → clean.
    deriver: Callable[[pd.DataFrame, dict | None], pd.DataFrame]
    #: Colonnes d'identité d'une ligne du brut ; `None` = toutes. La date de
    #: collecte n'en est jamais : c'est de la provenance, et la compter ferait
    #: doubler le brut à chaque ré-import (mesuré : 18 lignes devenues 36).
    identite: list[str] | None = None

    # ── Lecture ───────────────────────────────────────────────────────────────
    def lire_brut(self) -> pd.DataFrame:
        """Le brut, amorcé depuis le clean au premier appel (meilleur historique)."""
        for chemin in (self.brut, self.clean):
            if chemin.exists():
                return self.aligner(lire_csv(chemin))
        return self.aligner(pd.DataFrame())

    def compter(self) -> int | None:
        """Lignes du clean sur disque, `None` s'il est absent ou illisible."""
        if not self.clean.exists():
            return None
        try:
            return len(lire_csv(self.clean))
        except (OSError, ValueError):
            return None

    def sans_doublon(self, df: pd.DataFrame) -> pd.DataFrame:
        return df.drop_duplicates(subset=self.identite, keep="first", ignore_index=True)

    # ── Écriture ──────────────────────────────────────────────────────────────
    def ecrire_brut(self, df: pd.DataFrame, *, backup: bool = True) -> None:
        if backup:
            cert_store.sauvegarder(self.brut)
        cert_store.ecrire_csv(df, self.brut)

    def horodater(
        self,
        source: str = "GLOBAL",
        *,
        count: int | None = None,
        partial: str = "",
        extra: dict | None = None,
    ) -> None:
        """Sidecar de fraîcheur ; le compte est relu du clean s'il n'est pas donné."""
        if count is None:
            count = self.compter()
        cert_store.ecrire_fraicheur(self.meta, source, count=count, partial=partial, extra=extra)

    def clore_lecture(
        self,
        source: str,
        motif: str = "",
        *,
        periode: tuple[date, date] | None = None,
        amorce: bool = False,
    ) -> bool:
        """Fin d'une lecture par dates ou d'un balayage. Rend `True` si elle est complète.

        `motif` dit ce qui manque : il remplace le « en cours », et la fraîcheur
        ne se lit plus comme un succès. Le repère de couverture n'avance que sur
        une `periode` lue EN ENTIER ; sinon la prochaine mise à jour automatique
        la relit (`amorce` : voir `cert_store.avancer_couverture`).
        """
        self.horodater(source, partial=motif)
        if not motif and periode is not None:
            cert_store.avancer_couverture(self.meta, *periode, amorce=amorce)
        return not motif

    def fusionner(
        self,
        lignes: list[dict],
        *,
        source: str = "GLOBAL",
        backup: bool = True,
        partial: str = "",
        extra: Callable[[pd.DataFrame], dict] | None = None,
    ) -> tuple[int, int]:
        """Accumule dans le BRUT puis dérive le CLEAN : (total du clean, ajoutées au brut).

        **Aucune ligne = aucune écriture, et surtout aucun horodatage** : la RIAA
        horodatait un run vide, et deux mois de panne se sont lus comme deux mois
        de succès.

        `source` est la clé de fraîcheur : une recherche par artiste passe
        « ARTIST », sinon elle rajeunit la mise à jour globale et efface son motif
        d'incomplétude ; sans rien de neuf, elle n'écrit que la fraîcheur.
        `backup=False` : l'unité qu'on protège est le RUN ; un balayage qui
        fusionne trente fois ne sauvegarde qu'à la première. `extra` : les champs
        du sidecar propres à la source, calculés sur le clean.
        """
        if not lignes:
            return (0, 0)
        neuves = self.aligner(pd.DataFrame(lignes))
        lu = self.lire_brut()
        # Dédoublonné SUR LUI-MÊME d'abord : « ajoutées » mêlait sinon un ajout
        # et une purge, et sortait négatif (« -18 ajoutée(s) »).
        brut = self.sans_doublon(lu)
        purgees = len(lu) - len(brut)
        if purgees:
            logger.warning(f"{self.nom} : {purgees} doublon(s) purgé(s) du brut au passage")
        combine = self.sans_doublon(
            pd.concat([brut, neuves], ignore_index=True) if not brut.empty else neuves
        )
        ajoutees = len(combine) - len(brut)

        rien_de_neuf = source == "ARTIST" and not ajoutees and not purgees
        if rien_de_neuf and cert_store.a_jour(self.clean, self.brut):
            total = self.compter() or 0
            self.horodater(source, count=total, partial=partial)
            return (total, 0)

        self.ecrire_brut(combine, backup=backup)
        clean = self.deriver(combine, None)
        poser_clean(clean, self.clean, backup=backup)
        self.horodater(
            source,
            count=len(clean),
            partial=partial,
            extra=extra(clean) if extra is not None else None,
        )
        return (len(clean), ajoutees)

    def nettoyer(self, *, apply: bool = True, compteurs: dict | None = None) -> dict:
        """« Nettoyer » : régénère le clean depuis le brut, et purge le brut de
        ses doublons d'identité (comme à chaque fusion). `apply=False` = à blanc.

        `compteurs` : les clés du rapport que `deriver` remplit, à leur valeur de
        départ (`cert_clean_report` pour le rendu).
        """
        report = cert_clean_report.rapport_vierge(self.clean) | (compteurs or {})
        brut = self.lire_brut()
        if brut.empty:
            report["error"] = f"Brut {self.nom} vide, rien à nettoyer"
            return report

        report["rows_in"] = len(brut)
        purge = self.sans_doublon(brut)
        report["brut_purge"] = len(brut) - len(purge)
        clean = self.deriver(brut, report)
        report["rows_out"] = len(clean)
        propre, report["lignes_modifiees"] = cert_clean_report.comparer_au_fichier(
            clean, self.clean
        )
        # Un brut gonflé est une raison d'appliquer, même si le clean ne bouge pas.
        report["deja_propre"] = propre and not report["brut_purge"]

        if apply and not clean.empty:
            if report["brut_purge"]:
                self.ecrire_brut(purge)
            if (copie := poser_clean(clean, self.clean)) is not None:
                report["backup"] = str(copie)
            self.horodater("CLEAN", count=len(clean))
            report["applied"] = True
        return report


# ── Ligne de commande : les gestes que les scripts de source partagent ─────────
# `dire` vient du script : lui seul a le droit d'imprimer.
def code_nettoyage(
    nettoyer: Callable, formater: Callable, *, a_blanc: bool, dire: Callable[[str], None]
) -> int:
    """`--clean` : un rapport porteur d'`error` (« brut vide ») sort en 1. En 0, la
    fenêtre concluait au succès et proposait d'appliquer ce qui ne pouvait rien faire."""
    rapport = nettoyer(apply=not a_blanc)
    dire(formater(rapport))
    return 1 if rapport.get("error") else 0


def code_periode(
    lire: Callable[[str, str], bool],
    debut: str | None,
    fin: str | None,
    *,
    dire: Callable[[str], None],
) -> int:
    """`--from/--to` : l'un sans l'autre est une commande mal formée (2), pas une
    aide affichée en code 0."""
    if not (debut and fin):
        dire("❌ --from et --to vont ensemble")
        return 2
    return 0 if lire(debut, fin) else 1
