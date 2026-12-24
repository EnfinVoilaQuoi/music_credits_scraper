"""Validateur du CSV maître SNEP — détection de trous et anomalies.

100 % pandas, déterministe, sans LLM (cf. décision projet : repérer des trous
dans un CSV est du travail déterministe ; un modèle local serait plus lent,
non-déterministe et pourrait halluciner des trous inexistants).

Vérifications effectuées :
  - Intégrité structurelle : nb de colonnes, lignes malformées, artefacts tab,
    champs critiques vides (Interprète / Titre / Certification).
  - Doublons, sur DEUX mesures : « exacts » (valeurs brutes) et « après
    normalisation » — ce que `snep_cleaner` retirera réellement. Les deux
    sont rapportés car l'écart est important (151 vs 722 sur le CSV réel au
    2026-09-03) : n'en montrer qu'un induisait en erreur.
  - Dates : échecs de parsing, plage couverte, fraîcheur (date la plus récente).
  - Couverture mensuelle des années cibles (2025/2026 par défaut) : mois à 0
    certification, mois suspects (couverture faible).
  - Valeurs hors-référentiel pour Catégorie et Certification.

Utilisable en CLI (`python -m src.utils.snep_validator [chemin.csv]`) ou depuis
la GUI via `validate_snep_csv(path)` puis `format_report(report)`.
"""

from __future__ import annotations

import io
from datetime import datetime
from pathlib import Path

import pandas as pd

# Fonctions pures partagées avec le nettoyeur (mêmes règles des deux côtés :
# sans ça les deux outils annonçaient des comptes de doublons incomparables).
from src.utils.cert_normalize import (
    LEVEL_CANON,
    apply_manual_fixes,
    canon_category,
    canon_level,
    cle_correction,
    clean_field,
    libelle_tronque,
    repair_extra_separators,
    restore_apostrophes,
)
from src.utils.cert_validation import (
    Rendu,
    annees_recentes,
    couverture,
    csv_par_defaut,
    rapport_du_cli,
)

EXPECTED_NCOLS = 7

VALID_CATEGORIES = {"Singles", "Albums", "Vidéos", "Single", "Album", "Vidéo"}
#: DÉRIVÉ de `cert_normalize`, pas recopié. Les deux listes étaient identiques
#: le 2026-09-09 — donc aucune dérive à réparer, seulement une à empêcher : un
#: palier ajouté d'un seul côté rendrait soit le validateur muet, soit son
#: verdict « anomalies » permanent, ce qui revient au même (un signal qui crie
#: toujours ne signale plus rien). `bpi_validator` faisait déjà ainsi.
VALID_LEVELS = set(LEVEL_CANON.values())

# En vérification COMPLÈTE, on ne signale les trous mensuels que pour les
# années « actives » (≥ ce nombre de certifs/an). Sous ce seuil, une année est
# naturellement clairsemée (décennies anciennes) et ses mois vides ne sont pas
# des anomalies — elle reste visible dans le tableau par année.


def _load_raw_df(csv_path: Path) -> tuple[pd.DataFrame, list[str], int]:
    """Charge le CSV de façon robuste. Retourne (df, lignes_malformées, nb_réparées)."""
    raw_text = None
    for enc in ("utf-8-sig", "utf-8", "latin-1", "cp1252"):
        try:
            raw_text = csv_path.read_text(encoding=enc)
            break
        except UnicodeDecodeError:
            continue
    if raw_text is None:
        raise ValueError("Encodage illisible")

    raw_text = raw_text.replace("\x00", "")
    raw_text, repaired = repair_extra_separators(raw_text)

    # Repérer les lignes encore malformées (mauvais nombre de colonnes) AVANT le parse
    malformed = []
    lines = raw_text.splitlines()
    if lines:
        for i, line in enumerate(lines[1:], start=2):  # ligne 1 = header
            if not line.strip():
                continue
            # On compte les ';' hors champs quotés de façon simple
            ncols = len(next(csv_split(line)))
            if ncols != EXPECTED_NCOLS:
                malformed.append(f"L{i}: {ncols} colonnes — {line[:80]}")

    df = pd.read_csv(
        io.StringIO(raw_text),
        sep=";",
        dtype=str,
        na_values=["", "N/A", "null", "None"],
        on_bad_lines="skip",
    )
    df.columns = [c.strip().replace("﻿", "") for c in df.columns]
    return df, malformed, repaired


def csv_split(line: str):
    """Génère les champs d'une ligne CSV ';' en respectant les guillemets."""
    import csv as _csv

    yield from _csv.reader([line], delimiter=";", quotechar='"')


def _col(df: pd.DataFrame, idx: int) -> pd.Series:
    """Accès colonne par index (robuste aux soucis d'encodage du header)."""
    if idx < len(df.columns):
        return df.iloc[:, idx].astype("string")
    return pd.Series([pd.NA] * len(df), dtype="string")


def validate_snep_csv(
    csv_path: str | Path,
    target_years: tuple[int, ...] | None = None,
    recent_years: tuple[int, ...] | None = None,
    fixes: dict | None = None,
    acceptes: set[str] | None = None,
) -> dict:
    """Analyse le CSV maître SNEP et retourne un rapport structuré.

    target_years=None  → vérification COMPLÈTE : trous mensuels scannés sur
                         toutes les années actives + tableau de comptes par année.
    target_years=(...) → scan limité à ces années (mode ciblé/rapide).
    recent_years        → années pour lesquelles on signale aussi les mois à
                         faible couverture (signal de scrape récent incomplet).
    fixes / acceptes    → décisions manuelles DÉJÀ prises sur les libellés à
                         « ? » (cf. `cert_fixes_io`). Le validateur lit le CSV,
                         qui porte encore le libellé fautif tant que le
                         nettoyage n'a pas tourné : sans elles, il redemande
                         d'arbitrer ce qui l'a déjà été. Elles ne changent pas
                         le verdict, seulement ce qu'il RESTE à faire.
    """
    if recent_years is None:
        recent_years = annees_recentes(2)
    csv_path = Path(csv_path)
    full_mode = target_years is None
    report: dict = {
        "path": str(csv_path),
        "ok": False,
        "errors": [],
        "warnings": [],
        "stats": {},
        "mode": "complète" if full_mode else "ciblée",
        "target_years": list(target_years) if target_years else [],
        "recent_years": list(recent_years),
        "per_year": {},
        "missing_years": [],
        "annees_effondrees": [],
        "month_gaps": [],
        "low_months": [],
        "duplicates": [],
        "duplicates_normalized": [],
        "malformed": [],
        "tab_artifacts": 0,
        "empty_critical": 0,
        "corrupted_apostrophes": [],
        "corrupted_apostrophes_count": 0,
        "corrupted_decided": [],
        "corrupted_decided_count": 0,
        "truncated_labels": [],
        "truncated_labels_count": 0,
        "date_parse_failures": 0,
        "invalid_categories": [],
        "invalid_levels": [],
        "casing_categories": [],
        "casing_levels": [],
        "date_range": None,
        "latest_constat": None,
    }

    if not csv_path.exists():
        report["errors"].append(f"Fichier introuvable : {csv_path}")
        return report

    try:
        df, malformed, repaired = _load_raw_df(csv_path)
    except (OSError, ValueError) as e:  # pandas : ParserError/EmptyDataError heritent de ValueError
        report["errors"].append(f"Chargement impossible : {e}")
        return report

    report["malformed"] = malformed
    report["stats"]["repaired_lines"] = repaired
    report["stats"]["n_rows"] = int(len(df))
    report["stats"]["n_cols"] = int(len(df.columns))

    if len(df.columns) != EXPECTED_NCOLS:
        report["warnings"].append(
            f"{len(df.columns)} colonnes au lieu de {EXPECTED_NCOLS} attendues"
        )

    artist = _col(df, 0).str.strip()
    title = _col(df, 1).str.strip()
    category = _col(df, 3).str.strip()
    level = _col(df, 4).str.strip()
    constat_raw = _col(df, 6).str.strip()

    # Artefacts tabulation (ex: "THE WEEKND\t")
    tab_mask = pd.Series(False, index=df.index)
    for s in (_col(df, i) for i in range(min(len(df.columns), EXPECTED_NCOLS))):
        tab_mask |= s.fillna("").str.contains("\t", regex=False)
    report["tab_artifacts"] = int(tab_mask.sum())

    # Champs critiques vides
    empty_mask = artist.isna() | (artist == "") | title.isna() | (title == "")
    report["empty_critical"] = int(empty_mask.sum())

    # Apostrophes corrompues : '?' collé entre deux lettres (corruption SNEP
    # des vieilles entrées, ex: L?empire, QU?IL). Les vrais '?' (après espace
    # ou en fin) ne matchent pas. Le nettoyeur les restaure (?→').
    apo_pat = r"[^\W\d_]\?[^\W\d_]"
    apo_mask = artist.fillna("").str.contains(apo_pat, regex=True, na=False) | title.fillna(
        ""
    ).str.contains(apo_pat, regex=True, na=False)
    if apo_mask.any():
        decidees, a_revoir = [], []
        vus = set()
        for a, t in zip(artist.fillna("")[apo_mask], title.fillna("")[apo_mask], strict=True):
            cle = cle_correction(a, t)
            if cle in vus:
                continue
            vus.add(cle)
            correction = (fixes or {}).get(cle)
            if correction:
                apres = f"{correction.get('artist') or a} — {correction.get('title') or t}"
                decidees.append(f"{a} — {t}  →  {apres}")
            elif cle in (acceptes or set()):
                decidees.append(f"{a} — {t}  →  validé tel quel")
            else:
                a_revoir.append(f"{a} — {t}")

        report["corrupted_apostrophes"] = a_revoir[:15]
        report["corrupted_apostrophes_count"] = len(a_revoir)
        report["corrupted_decided"] = decidees[:15]
        report["corrupted_decided_count"] = len(decidees)
        if a_revoir:
            report["warnings"].append(
                f"{len(a_revoir)} entrée(s) avec caractère corrompu (?) — "
                "nettoyeur (élision/œ auto) puis revue manuelle du reste"
            )

    # Libellés TRONQUÉS par la source à l'endroit d'un caractère accentué
    # (« L'empire du c »). Rien ne les répare : il manque du TEXTE, et le corpus
    # n'en porte la version complète nulle part (cherché le 2026-09-06). On les
    # SIGNALE donc, et on n'en devine jamais le contenu — la même règle sert au
    # tri de la fenêtre de correction, pour que les deux ne divergent pas.
    coupes, vus_coupes = [], set()
    for a, t in zip(artist.fillna(""), title.fillna(""), strict=True):
        if not (libelle_tronque(a) or libelle_tronque(t)):
            continue
        cle = cle_correction(a, t)
        if cle in vus_coupes or cle in (acceptes or set()) or (fixes or {}).get(cle):
            continue
        vus_coupes.add(cle)
        coupes.append(f"{a} — {t}")
    report["truncated_labels"] = coupes[:15]
    report["truncated_labels_count"] = len(coupes)
    if coupes:
        report["warnings"].append(
            f"{len(coupes)} libellé(s) COUPÉ(S) par la source — il manque du texte, "
            "rien ne peut le deviner : revue manuelle"
        )

    # Dates de constat
    constat = pd.to_datetime(constat_raw, format="%d/%m/%Y", errors="coerce")
    report["date_parse_failures"] = int(constat.isna().sum() - constat_raw.isna().sum())
    valid_dates = constat.dropna()
    if not valid_dates.empty:
        report["date_range"] = f"{valid_dates.min():%d/%m/%Y} → {valid_dates.max():%d/%m/%Y}"
        report["latest_constat"] = f"{valid_dates.max():%d/%m/%Y}"
        days_stale = (datetime.now() - valid_dates.max().to_pydatetime()).days
        report["stats"]["days_since_latest"] = days_stale
        if days_stale > 21:
            report["warnings"].append(
                f"Certif. la plus récente date d'il y a {days_stale} jours "
                f"({report['latest_constat']}) — base possiblement en retard"
            )

    # Doublons exacts (clé métier)
    key = (
        artist.fillna("").str.upper().str.strip()
        + " | "
        + title.fillna("").str.upper().str.strip()
        + " | "
        + level.fillna("")
        + " | "
        + constat_raw.fillna("")
    )
    dup_mask = key.duplicated(keep="first") & (artist.fillna("") != "")
    dup_count = int(dup_mask.sum())
    report["stats"]["duplicates"] = dup_count
    if dup_count:
        ex = []
        for k in key[dup_mask].head(10):
            ex.append(k.replace(" |  | ", " | "))
        report["duplicates"] = ex

    # Doublons APRÈS NORMALISATION — c'est ce que « Nettoyer » retirera vraiment.
    #
    # La clé ci-dessus compare les valeurs BRUTES : « L?EMPIRE » et « L'EMPIRE »,
    # « Double or » et « Double Or », « JUL\t » et « JUL » y restent distincts.
    # Le nettoyeur, lui, normalise avant de dédoublonner. Mesuré le 2026-09-03 sur
    # le CSV réel : 151 doublons exacts contre 722 retirés par le nettoyeur —
    # n'annoncer que le premier chiffre laissait croire que le nettoyage n'avait
    # presque rien à faire. On reproduit donc SA clé, à l'identique (mêmes
    # fonctions, désormais dans cert_normalize), catégorie comprise.
    def _norm_texte(s: str) -> str:
        return restore_apostrophes(clean_field(s))[0]

    # `apply_manual_fixes` MANQUAIT, alors que le commentaire ci-dessus annonce
    # « SA clé, à l'identique » et que `fixes` est déjà reçu en paramètre. Le
    # nettoyeur les applique AVANT de construire sa clé : deux libellés qu'une
    # correction manuelle rend identiques y fusionnent, et le validateur ne les
    # voyait pas. Il sous-estimait donc ce que « Nettoyer » allait retirer —
    # exactement le reproche qui avait motivé l'ajout de ce compteur.
    #
    # Mesuré sur le corpus réel du 2026-09-09 : 13 corrections, et l'écart est
    # de ZÉRO doublon. La correction ne répare rien aujourd'hui ; elle rend
    # vraie une promesse que le code faisait déjà par écrit.
    def _norm_paire(a: str, t: str) -> tuple[str, str]:
        return apply_manual_fixes(_norm_texte(a), _norm_texte(t), fixes)

    paires = [_norm_paire(a, t) for a, t in zip(artist.fillna(""), title.fillna(""), strict=True)]
    n_artist = pd.Series([p[0] for p in paires], index=artist.index)
    n_title = pd.Series([p[1] for p in paires], index=title.index)
    norm_key = (
        n_artist.str.lower()
        + " | "
        + n_title.str.lower()
        + " | "
        + category.fillna("").map(lambda s: canon_category(clean_field(s)))
        + " | "
        + level.fillna("").map(lambda s: canon_level(clean_field(s)))
        + " | "
        + constat_raw.fillna("").map(clean_field)
    )
    # Le nettoyeur écarte les lignes à artiste OU titre vide avant de dédoublonner
    # (elles sont supprimées, pas dédoublonnées) : même exclusion ici, sinon les
    # deux comptes ne seraient pas comparables.
    exploitable = (n_artist != "") & (n_title != "")
    norm_dup_mask = norm_key.duplicated(keep="first") & exploitable
    report["stats"]["duplicates_normalized"] = int(norm_dup_mask.sum())
    # Exemples du DELTA : les redondances qu'une comparaison brute ne voit pas.
    caches = norm_dup_mask & ~dup_mask
    if caches.any():
        report["duplicates_normalized"] = [
            k.replace(" |  | ", " | ") for k in norm_key[caches].head(10)
        ]

    # Valeurs hors référentiel — comparaison insensible à la casse pour ne pas
    # confondre un niveau réellement inconnu et une simple variante de casse
    # (ex: "Double diamant" vs "Double Diamant", fréquent dans les vieilles
    # lignes SNEP). Les variantes de casse sont signalées à part (info).
    cat_known = {c.lower() for c in VALID_CATEGORIES}
    lvl_known = {lvl.lower() for lvl in VALID_LEVELS}
    cats = set(category.dropna())
    lvls = set(level.dropna())
    bad_cat = sorted(c for c in cats if c.lower() not in cat_known)
    bad_lvl = sorted(lvl for lvl in lvls if lvl.lower() not in lvl_known)
    case_cat = sorted(c for c in cats if c not in VALID_CATEGORIES and c.lower() in cat_known)
    case_lvl = sorted(lvl for lvl in lvls if lvl not in VALID_LEVELS and lvl.lower() in lvl_known)
    report["invalid_categories"] = bad_cat
    report["invalid_levels"] = bad_lvl
    report["casing_categories"] = case_cat
    report["casing_levels"] = case_lvl

    couverture(report, valid_dates, recent_years, None if full_mode else target_years)

    # Verdict
    # Les doublons NORMALISÉS entrent dans le verdict : sinon un CSV dont toutes
    # les redondances portent une casse ou une apostrophe divergente serait déclaré
    # « RAS » alors que le nettoyeur s'apprête à en retirer des centaines.
    report["ok"] = (
        not report["errors"]
        and not malformed
        and report["empty_critical"] == 0
        and dup_count == 0
        and report["stats"]["duplicates_normalized"] == 0
        and not bad_cat
        and not bad_lvl
    )
    return report


def format_report(report: dict) -> str:
    """Met en forme le rapport pour affichage console / GUI."""
    r = Rendu(report, f"VALIDATION DU CSV MAÎTRE SNEP — vérif {report.get('mode', 'ciblée')}")
    s = report["stats"]
    if report["errors"]:
        return r.erreurs()
    r.ajouter(f"Lignes : {s.get('n_rows', 0)}   Colonnes : {s.get('n_cols', 0)}")
    r.periode("latest_constat")
    # Le verdict porte sur ce que le NETTOYAGE règle. Les libellés cassés ou
    # coupés n'en sont pas : ils attendent un arbitrage humain. Les taire
    # derrière un « RAS » ferait dire au rapport le contraire de ce qu'il liste
    # trois lignes plus bas — le défaut exact relevé le 2026-09-06, où un
    # validateur et un nettoyeur se contredisaient sur le même fichier.
    en_attente = report.get("corrupted_apostrophes_count", 0) + report.get(
        "truncated_labels_count", 0
    )
    r.verdict(f" — {en_attente} libellé(s) en attente d'un arbitrage manuel" if en_attente else "")

    if report["tab_artifacts"]:
        r.ajouter("")
        r.ajouter(
            f"🩹 Artefacts tabulation : {report['tab_artifacts']} ligne(s) "
            f"(nettoyés à l'import, mais présents dans le CSV)"
        )
    if report["empty_critical"]:
        r.ajouter(f"❌ Champs critiques vides (artiste/titre) : {report['empty_critical']}")
    if report.get("corrupted_decided_count"):
        r.ajouter(
            f"✏️ Décisions en attente : {report['corrupted_decided_count']} libellé(s) "
            "corrigé(s) ou validé(s) — lance « 🧹 Nettoyer » pour les appliquer au CSV"
        )
    if report.get("corrupted_apostrophes_count"):
        r.ajouter(
            f"🩹 Caractères corrompus (?) : {report['corrupted_apostrophes_count']} "
            f"entrée(s) — « Nettoyer » restaure élisions/œ, le reste à vérifier"
        )
    if report.get("truncated_labels_count"):
        r.ajouter(
            f"✂️ Libellés COUPÉS par la source : {report['truncated_labels_count']} "
            "— il manque du TEXTE, aucun nettoyage ne peut le deviner "
            "(« ✏️ Corriger les libellés »)"
        )
    if report["date_parse_failures"]:
        r.ajouter(f"⚠️ Dates de constat illisibles : {report['date_parse_failures']}")
    n_norm = s.get("duplicates_normalized", 0)
    if n_norm > s.get("duplicates", 0):
        r.ajouter(
            f"🩹 Doublons après normalisation : {n_norm} "
            f"(dont {n_norm - s['duplicates']} masqués par une casse, une apostrophe "
            f"corrompue ou un espace parasite) — c'est ce que « Nettoyer » retirera"
        )
    if s.get("repaired_lines"):
        r.ajouter(f"🩹 Lignes réparées (séparateur en trop) : {s['repaired_lines']}")

    r.section("Lignes malformées", report["malformed"])
    r.section("Caractères corrompus (?) — à vérifier", report.get("corrupted_apostrophes", []))
    r.section("Libellés COUPÉS par la source — saisie manuelle", report.get("truncated_labels", []))
    r.section(
        "Déjà décidés — en attente d'un « 🧹 Nettoyer »",
        report.get("corrupted_decided", []),
    )
    r.section("Doublons exacts", report["duplicates"])
    r.section(
        "Doublons visibles seulement après normalisation",
        report.get("duplicates_normalized", []),
    )
    r.section("Catégories hors référentiel", report["invalid_categories"])
    r.section("Niveaux hors référentiel", report["invalid_levels"])
    r.section("Catégories — variantes de casse (à normaliser)", report.get("casing_categories", []))
    r.section("Niveaux — variantes de casse (à normaliser)", report.get("casing_levels", []))

    r.couverture(mois="mois manquant(s)")
    return r.fin()


def _default_csv_path() -> Path:
    return csv_par_defaut("snep", "certif-.csv")


def main():
    print(rapport_du_cli(validate_snep_csv, format_report, _default_csv_path))


if __name__ == "__main__":
    main()
