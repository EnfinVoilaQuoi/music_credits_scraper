"""Validateur du CSV RIAA (certif_riaa.csv). pandas pur, sans LLM.

Pendant SNEP/BRMA ; ici adapté au format RIAA (Ultratop US) :
  - séparateur VIRGULE, colonnes capitalisées (Artist, Title, Certification_Date,
    Format_Type, Certification_Type, …) ;
  - dates US « October 17, 2017 » (ou ISO pour les lignes scrapées récemment) ;
  - niveaux anglais : Gold, Platinum, Nx Platinum, Diamond, Nx Multi-Platinum.

Vérifie : champs vides (artiste/titre/niveau), doublons (niveau normalisé),
dates illisibles, fraîcheur, comptes par année, trous mensuels (années actives),
niveaux hors référentiel.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from src.utils.cert_normalize import date_riaa, normalize_text, riaa_level, riaa_units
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

REQUIRED_COLS = ["Artist", "Title", "Certification_Date", "Certification_Type"]


def _to_iso(s: str) -> str:
    """Date RIAA → ISO, "" si ILLISIBLE.

    Le "" est ce qui permet de compter les dates illisibles : ce validateur est
    le seul des trois appelants à en avoir besoin, d'où le défaut par défaut de
    `date_riaa`. Les deux autres passent `verbatim=True`.
    """
    return date_riaa(s)


def _level_norm(lvl: str) -> str:
    """Niveau canonique en MAJUSCULES (clé de dédup du validateur).

    **Délègue à `cert_normalize`**, comme `_level_known` le fait déjà pour le
    référentiel. Cette fonction en gardait une copie privée, restée au seul
    vocabulaire américain : elle ne connaissait que « platinum », pas
    « platino ». Le nettoyeur et le validateur portaient donc deux jugements
    différents sur le même fichier — et ils avaient DÉJÀ divergé, mesuré sur le
    brut réel du 2026-09-09 : « 1x Multi-Platinum » (38 lignes) que le nettoyeur
    ramène à « Platinum » et que cette copie gardait distinct sous « 1X
    PLATINUM ».

    Le verdict n'était pas encore faux, parce que ce validateur lit le CLEAN,
    déjà canonisé. Il l'aurait été le jour où on l'aurait pointé sur le brut —
    ce que la fenêtre GUI fait déjà pour SNEP.
    """
    return riaa_level(lvl).upper()


def _level_known(lvl: str) -> bool:
    """Le niveau appartient-il à un référentiel RIAA connu ?

    Délègue à `cert_normalize`, qui porte les DEUX programmes : le classique
    (Gold/Platinum/Diamond) et le latin (Oro/Platino/Diamante). Ce validateur
    avait sa propre liste, restée au seul vocabulaire américain — d'où un
    verdict « anomalies détectées » portant sur 61 niveaux latins parfaitement
    valides, pendant que le nettoyeur, lui, déclarait le fichier à jour. Deux
    outils qui parlent du même fichier ne peuvent pas avoir chacun leur
    référentiel.
    """
    return riaa_units(lvl) is not None


def validate_riaa_csv(csv_path: str | Path, recent_years: tuple[int, ...] | None = None) -> dict:
    if recent_years is None:
        recent_years = annees_recentes(3)
    csv_path = Path(csv_path)
    report = rapport_vierge(
        csv_path,
        recent_years,
        empty_titles=0,
        empty_levels=0,
        latest_date=None,
        formats={},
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
    artist = col("Artist")
    title = col("Title")
    level = col("Certification_Type")
    fmt = col("Format_Type")
    date_raw = col("Certification_Date")

    compter_vides(report, empty_critical=artist, empty_titles=title, empty_levels=level)

    # Dates (US ou ISO) → ISO
    iso = date_raw.map(_to_iso)
    date = pd.to_datetime(iso.where(iso != ""), format="%Y-%m-%d", errors="coerce")
    report["date_parse_failures"] = int((iso == "").sum())
    valid = date.dropna()
    fraicheur(report, valid, alerte_jours=60, constat="base à backfiller")

    # Doublons (artiste+titre+format+niveau normalisé+date). Artiste et titre
    # par `normalize_text`, LA clé du nettoyeur (`update_riaa._clean_from_raw`) :
    # deux outils sur le même fichier partagent leur référentiel.
    key = (
        artist.fillna("").map(normalize_text)
        + " | "
        + title.fillna("").map(normalize_text)
        + " | "
        + fmt.fillna("").str.upper()
        + " | "
        + level.fillna("").map(_level_norm)
        + " | "
        + iso
    )
    dup = key.duplicated(keep="first") & (artist.fillna("") != "")
    report["stats"]["duplicates"] = int(dup.sum())
    if dup.any():
        report["duplicates"] = [k.replace("  ", " ") for k in key[dup].head(12)]

    # Niveaux hors référentiel
    report["invalid_levels"] = sorted(
        set(lvl for lvl in level.dropna() if lvl and not _level_known(lvl))
    )
    # Formats (info)
    report["formats"] = {k: int(v) for k, v in fmt[fmt != ""].value_counts().head(12).items()}

    couverture(report, valid, recent_years)

    report["ok"] = (
        not report["errors"]
        and report["empty_critical"] == 0
        and report["stats"].get("duplicates", 0) == 0
        and not report["invalid_levels"]
    )
    return report


def format_report(report: dict) -> str:
    r = Rendu(report, "VALIDATION DU CSV RIAA (USA)")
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
    r.section("Doublons exacts", report["duplicates"])
    r.section("Niveaux hors référentiel", report["invalid_levels"])
    r.couverture()
    r.repartition("Formats", report.get("formats", {}))
    return r.fin()


def _default_csv_path() -> Path:
    return csv_par_defaut("riaa", "certif_riaa.csv")


def main():
    print(rapport_du_cli(validate_riaa_csv, format_report, _default_csv_path))


if __name__ == "__main__":
    main()
