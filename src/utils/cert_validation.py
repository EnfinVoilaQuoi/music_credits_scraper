"""Ce que les quatre validateurs de certifs ont en commun (§6 de la revue du 2026-12-22).

BPI, BRMA et RIAA recopiaient 170 à 210 lignes sur 300, SNEP la couverture et
l'affichage : une règle corrigée dans une copie ne l'était pas dans les autres.
Restent dans chaque validateur ses colonnes, sa clé de doublon et ses
référentiels. Le verdict (`report["ok"]`) reste le sien.
"""

from __future__ import annotations

import sys
from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import datetime
from pathlib import Path

import pandas as pd

from src.utils.cert_coverage import annee_assez_dense, annees_effondrees

#: Au-dessous, un mois récent est jugé « suspect » (possiblement incomplet).
LOW_MONTH_THRESHOLD = 3

_TRAIT = "=" * 52


def charger_csv(chemin: Path, *, vides_en_texte: bool = True) -> pd.DataFrame:
    """Le CSV en texte, quel que soit son encodage. `vides_en_texte` : une case
    vide est "" (sinon NA)."""
    for enc in ("utf-8-sig", "utf-8", "latin-1", "cp1252"):
        try:
            df = pd.read_csv(chemin, encoding=enc, dtype=str)
        except UnicodeDecodeError:
            continue
        if vides_en_texte:
            df = df.fillna("")
        df.columns = [c.strip().lstrip("\ufeff") for c in df.columns]
        return df
    raise ValueError("Encodage illisible")


def annees_recentes(n: int) -> tuple[int, ...]:
    """Les `n` dernières années, celle en cours comprise. Elles étaient écrites en
    dur dans chaque validateur (2025, 2026) : fausses dès janvier 2027."""
    courante = datetime.now().year
    return tuple(range(courante - n + 1, courante + 1))


def rapport_vierge(chemin: Path, recent_years: Iterable[int], **propres) -> dict:
    """Le rapport avant lecture ; `propres` : les clés de l'organisme."""
    return {
        "path": str(chemin),
        "ok": False,
        "errors": [],
        "warnings": [],
        "stats": {},
        "recent_years": list(recent_years),
        "per_year": {},
        "missing_years": [],
        "annees_effondrees": [],
        "month_gaps": [],
        "low_months": [],
        "duplicates": [],
        "empty_critical": 0,
        "date_parse_failures": 0,
        "invalid_levels": [],
        "date_range": None,
        **propres,
    }


def lire(report: dict, chemin: Path, charger: Callable):
    """Ce que rend `charger(chemin)`, ou None, l'erreur notée au rapport."""
    if not chemin.exists():
        report["errors"].append(f"Fichier introuvable : {chemin}")
        return None
    try:
        return charger(chemin)
    except (OSError, ValueError) as e:  # pandas : ParserError/EmptyDataError heritent de ValueError
        report["errors"].append(f"Chargement impossible : {e}")
        return None


def compter_vides(report: dict, **colonnes: pd.Series) -> None:
    """`report[clé]` = lignes où la colonne est vide."""
    for cle, serie in colonnes.items():
        report[cle] = int((serie.isna() | (serie == "")).sum())


def fraicheur(report: dict, dates: pd.Series, *, alerte_jours: int, constat: str) -> None:
    """Période couverte et âge de la plus récente ; au-delà de `alerte_jours`, un
    avertissement qui finit par `constat`. `dates` : sans vide."""
    if dates.empty:
        return
    report["date_range"] = f"{dates.min():%d/%m/%Y} → {dates.max():%d/%m/%Y}"
    report["latest_date"] = f"{dates.max():%d/%m/%Y}"
    jours = (datetime.now() - dates.max().to_pydatetime()).days
    report["stats"]["days_since_latest"] = jours
    if jours > alerte_jours:
        report["warnings"].append(
            f"Certif. la plus récente il y a {jours} j ({report['latest_date']}) — {constat}"
        )


def couverture(
    report: dict,
    dates: pd.Series,
    recent_years: Iterable[int],
    annees_a_scanner: Iterable[int] | None = None,
) -> None:
    """Comptes par année, années absentes ou effondrées, mois sans certification
    et mois récents trop maigres. `annees_a_scanner` : None = toutes les années
    assez fournies pour qu'un mois vide surprenne (`annee_assez_dense`)."""
    if dates.empty:
        return
    par_mois = dates.dt.to_period("M").value_counts()
    mois_courant = pd.Period(datetime.now(), freq="M")
    annees = dates.dt.year
    per_year = {
        y: int((annees == y).sum()) for y in range(int(annees.min()), int(annees.max()) + 1)
    }
    report["per_year"] = per_year
    # Année à 0 dont un voisin immédiat est actif = trou notable (bord de lacune
    # ou année isolée manquante). En données continues : liste vide.
    report["missing_years"] = [
        y
        for y, c in per_year.items()
        if c == 0 and (per_year.get(y - 1, 0) > 0 or per_year.get(y + 1, 0) > 0)
    ]
    report["annees_effondrees"] = [c.decrire() for c in annees_effondrees(per_year)]

    def mois(annees_vues):
        for y in annees_vues:
            for m in range(1, 13):
                periode = pd.Period(f"{y}-{m:02d}", freq="M")
                if periode <= mois_courant:
                    yield f"{y}-{m:02d}", int(par_mois.get(periode, 0))

    if annees_a_scanner is None:
        annees_a_scanner = [y for y, c in per_year.items() if annee_assez_dense(c)]
    report["month_gaps"] += [cle for cle, n in mois(annees_a_scanner) if n == 0]
    report["low_months"] += [
        f"{cle} ({n})" for cle, n in mois(recent_years) if 0 < n < LOW_MONTH_THRESHOLD
    ]
    for y in recent_years:
        report["stats"][f"count_{y}"] = int((annees == y).sum())


class Rendu:
    """Le rapport en texte, ligne à ligne (console et fenêtre)."""

    def __init__(self, report: dict, titre: str):
        self.report = report
        self.lignes = [_TRAIT, f"🔎 {titre}", _TRAIT, f"Fichier : {report['path']}"]

    def ajouter(self, *lignes: str) -> None:
        self.lignes += lignes

    def erreurs(self) -> str:
        return "\n".join(self.lignes + [f"❌ {e}" for e in self.report["errors"]])

    def periode(self, cle_derniere: str = "latest_date") -> None:
        """Période couverte, âge de la dernière, comptes des années récentes."""
        r, s = self.report, self.report["stats"]
        if r.get("date_range"):
            self.ajouter(f"Période couverte : {r['date_range']}")
        if s.get("days_since_latest") is not None:
            self.ajouter(
                f"Certif. la plus récente : {r[cle_derniere]} (il y a {s['days_since_latest']} j)"
            )
        for y in r.get("recent_years", []):
            if f"count_{y}" in s:
                self.ajouter(f"  • {y} : {s[f'count_{y}']} certifications")

    def verdict(self, suite: str = "") -> None:
        ok = self.report["ok"]
        self.ajouter(
            "",
            f"{'✅' if ok else '⚠️'} Verdict global : "
            f"{'RAS' if ok else 'anomalies détectées'}{suite}",
        )

    def compte(self, cle: str, libelle: str, suite: str = "") -> None:
        """« libellé : N ligne(s) » quand il y en a."""
        if self.report.get(cle):
            self.ajouter(f"{libelle} : {self.report[cle]} ligne(s){suite}")

    def section(self, titre: str, elements: list, limite: int = 15) -> None:
        if not elements:
            return
        self.ajouter("", f"── {titre} ({len(elements)}) ──")
        self.ajouter(*(f"  • {e}" for e in elements[:limite]))
        if len(elements) > limite:
            self.ajouter(f"  … et {len(elements) - limite} autre(s)")

    def couverture(self, *, mois: str = "mois", remarque: Iterable[str] = ()) -> None:
        """Années absentes et effondrées, mois vides par année (`remarque` sous
        eux), mois récents trop maigres."""
        r = self.report
        self.section(
            "Années ENTIÈREMENT absentes (trou)",
            [str(y) for y in r.get("missing_years", [])],
            limite=40,
        )
        self.section(
            "Années EFFONDRÉES (volume < ¼ des années qui les bornent — à vérifier sur le site)",
            r.get("annees_effondrees", []),
        )
        trous = r.get("month_gaps", [])
        if trous:
            par_annee = defaultdict(list)
            for t in trous:
                y, m = t.split("-")
                par_annee[y].append(m)
            self.ajouter("", f"── Mois SANS certification ({len(trous)} sur années actives) ──")
            volumes = r.get("per_year", {})
            for y in sorted(par_annee):
                volume = volumes.get(int(y))
                contexte = f"  (sur {volume} certifications cette année-là)" if volume else ""
                self.ajouter(
                    f"  • {y} : {len(par_annee[y])} {mois} — {', '.join(par_annee[y])}{contexte}"
                )
            self.ajouter(*remarque)
        self.section("Mois à faible couverture (années récentes)", r["low_months"], limite=24)

    def repartition(self, titre: str, comptes: dict[str, int]) -> None:
        if comptes:
            self.ajouter("", f"── {titre} (info) ──")
            self.ajouter("  " + ", ".join(f"{k}:{v}" for k, v in comptes.items()))

    def fin(self) -> str:
        """Le tableau des comptes par année, puis le texte entier."""
        per_year = self.report.get("per_year", {})
        if per_year:
            self.ajouter("", f"── Comptes par année ({min(per_year)}–{max(per_year)}) ──")
            ligne = "  "
            for y in sorted(per_year):
                case = f"{y}:{per_year[y]}"
                if len(ligne) + len(case) + 1 > 50:
                    self.ajouter(ligne)
                    ligne = "  "
                ligne += case + "  "
            if ligne.strip():
                self.ajouter(ligne)
        self.ajouter("", _TRAIT)
        return "\n".join(self.lignes)


def csv_par_defaut(organisme: str, fichier: str) -> Path:
    from src.config import DATA_PATH

    return Path(DATA_PATH) / "certifications" / organisme / fichier


def rapport_du_cli(valider: Callable, formater: Callable, chemin_par_defaut: Callable) -> str:
    """Le texte que le `main` d'un validateur affiche : celui du chemin en argument,
    sinon du CSV du projet."""
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    chemin = Path(sys.argv[1]) if len(sys.argv) > 1 else chemin_par_defaut()
    return formater(valider(chemin))
