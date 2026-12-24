"""Validateur du CSV BPI (certif_bpi.csv). pandas pur, sans LLM.

Même famille que les validateurs SNEP/BRMA/RIAA, adapté au format BPI :
  - séparateur VIRGULE, colonnes minuscules (artist, title, certification_level,
    certification_date, category, units, format_id/artist_id/title_id…) ;
  - dates déjà ISO (le scraper les normalise) ;
  - niveaux anglais : Silver, Gold, Platinum, Nx Platinum.

**Le référentiel de niveaux n'est pas redéfini ici** : il est demandé à
`cert_normalize.bpi_level_connu`. C'est la leçon du 2026-09-06, où le validateur
RIAA avait sa propre liste, restée au vocabulaire américain — d'où un verdict
« anomalies » sur 61 niveaux latins parfaitement valides pendant que le nettoyeur
déclarait le fichier propre. Deux outils qui parlent du même fichier ne peuvent
pas avoir chacun leur référentiel.

⚠️ **Un « mois sans certification » ne se lit pas comme chez les autres.** La
fenêtre de dates du site ne rend que la DERNIÈRE certification d'un titre : les
titres certifiés en 2015 puis réhaussés depuis portent aujourd'hui leur date
récente. Un trou ancien peut donc être un artefact de collecte (corpus constitué
sans les pages de détail) et non une lacune de la source. Le rapport le dit.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from src.utils.cert_normalize import bpi_level, bpi_level_connu, bpi_units
from src.utils.cert_validation import (
    Rendu,
    annees_recentes,
    charger_csv,
    compter_vides,
    couverture,
    csv_par_defaut,
    fraicheur,
    lire,
    rapport_du_cli,
    rapport_vierge,
)

REQUIRED_COLS = ["artist", "title", "certification_level", "certification_date"]

#: Catégories servies par le site. « Music DVDs » au pluriel : c'est le libellé
#: verbatim, et `cert_matcher._CAT_MAP` le rabat sur « video ».
VALID_CATEGORIES = {"Album", "Single", "Music DVDs"}


def validate_bpi_csv(csv_path: str | Path, recent_years: tuple[int, ...] | None = None) -> dict:
    if recent_years is None:
        recent_years = annees_recentes(3)
    csv_path = Path(csv_path)
    report = rapport_vierge(
        csv_path,
        recent_years,
        empty_titles=0,
        empty_levels=0,
        latest_date=None,
        invalid_categories=[],
        units_mismatch=[],
        sans_identite=0,
        categories={},
    )
    df = lire(report, csv_path, charger_csv)
    if df is None:
        return report

    cmap = {c.lower(): c for c in df.columns}

    def col(name: str) -> pd.Series:
        real = cmap.get(name.lower())
        return (
            df[real].astype("string").str.strip()
            if real
            else pd.Series([""] * len(df), dtype="string")
        )

    missing = [c for c in REQUIRED_COLS if c.lower() not in cmap]
    if missing:
        report["errors"].append(f"Colonnes manquantes : {missing}")
        return report

    report["stats"]["n_rows"] = int(len(df))
    artist = col("artist")
    title = col("title")
    level = col("certification_level")
    categorie = col("category")
    date_raw = col("certification_date")
    units = col("units")

    compter_vides(report, empty_critical=artist, empty_titles=title, empty_levels=level)

    iso = date_raw.where(date_raw.str.fullmatch(r"\d{4}-\d{2}-\d{2}", na=False), "")
    date = pd.to_datetime(iso.where(iso != ""), format="%Y-%m-%d", errors="coerce")
    report["date_parse_failures"] = int(((date_raw != "") & (iso == "")).sum())
    valid = date.dropna()
    fraicheur(report, valid, alerte_jours=60, constat="base à backfiller")

    # Doublons — même clé que l'updater : identité stable + palier + date.
    ids = col("format_id") + "|" + col("artist_id") + "|" + col("title_id")
    sans_identite = ids.isin(["||", "0|0|0"])
    report["sans_identite"] = int(sans_identite.sum())
    identite = ids.where(
        ~sans_identite, artist.fillna("").str.upper() + "|" + title.fillna("").str.upper()
    )
    key = identite + " | " + level.fillna("").map(bpi_level).str.upper() + " | " + iso
    dup = key.duplicated(keep="first") & (artist.fillna("") != "")
    report["stats"]["duplicates"] = int(dup.sum())
    if dup.any():
        report["duplicates"] = list(key[dup].head(12))

    # Référentiels
    report["invalid_levels"] = sorted(
        {lvl for lvl in level.dropna() if lvl and not bpi_level_connu(lvl)}
    )
    report["invalid_categories"] = sorted(
        {c for c in categorie.dropna() if c and c not in VALID_CATEGORIES}
    )
    report["categories"] = {
        k: int(v) for k, v in categorie[categorie != ""].value_counts().head(12).items()
    }

    # Cohérence des unités : elles DÉRIVENT du couple (niveau, format). Un écart
    # signale une ligne écrite avec un barème périmé, pas une saisie douteuse —
    # et c'est justement le genre d'incohérence qu'un CSV traîne en silence.
    ecarts: dict[str, int] = {}
    for lvl, cat, u in zip(level, categorie, units, strict=False):
        if not lvl or not u:
            continue
        attendu = bpi_units(lvl, format_type=cat)
        try:
            lu = float(str(u).strip())
        except ValueError:
            lu = None
        if attendu is not None and lu != attendu:
            ecarts[f"{lvl} / {cat} : {u} au lieu de {attendu}"] = (
                ecarts.get(f"{lvl} / {cat} : {u} au lieu de {attendu}", 0) + 1
            )
    report["units_mismatch"] = [f"{k} ({n}×)" for k, n in sorted(ecarts.items())]

    couverture(report, valid, recent_years)

    report["ok"] = (
        not report["errors"]
        and report["empty_critical"] == 0
        and report["stats"].get("duplicates", 0) == 0
        and not report["invalid_levels"]
        and not report["invalid_categories"]
        and not report["units_mismatch"]
    )
    return report


def format_report(report: dict) -> str:
    r = Rendu(report, "VALIDATION DU CSV BPI (Royaume-Uni)")
    if report["errors"]:
        return r.erreurs()
    r.ajouter(f"Lignes : {report['stats'].get('n_rows', 0)}")
    r.periode()
    r.verdict()
    r.compte("empty_critical", "❌ Artiste vide")
    r.compte("empty_titles", "ℹ️ Titre vide")
    r.compte("empty_levels", "⚠️ Niveau vide")
    if report["date_parse_failures"]:
        r.ajouter(f"⚠️ Dates illisibles : {report['date_parse_failures']}")
    if report["sans_identite"]:
        r.ajouter(
            f"⚠️ Lignes sans identité de source : {report['sans_identite']} "
            "(dédup rabattue sur artiste+titre)"
        )
    r.section("Doublons exacts", report["duplicates"])
    r.section("Niveaux hors référentiel", report["invalid_levels"])
    r.section("Catégories inconnues", report["invalid_categories"])
    r.section("Unités incohérentes avec le barème", report["units_mismatch"])
    r.couverture(
        remarque=(
            "  ⚠️ Chez la BPI, un mois ancien peut être vide SANS lacune de la source :",
            "     sa fenêtre de dates ne rend que la DERNIÈRE certification, donc un",
            "     titre réhaussé depuis a migré vers sa date récente. Le remède est un",
            "     balayage complet AVEC les paliers (--full), pas un rescrape mensuel.",
        )
    )
    r.repartition("Catégories", report.get("categories", {}))
    return r.fin()


def _default_csv_path() -> Path:
    return csv_par_defaut("bpi", "certif_bpi.csv")


def main():
    print(rapport_du_cli(validate_bpi_csv, format_report, _default_csv_path))


if __name__ == "__main__":
    main()
