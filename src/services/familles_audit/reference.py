"""La référence d'un artiste, relevée et comparée en fin de run."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from src.services.familles_audit.assemblage import auditer, cas_nouveaux, en_hausse
from src.services.familles_audit.modele import INDECIDABLE, Audit
from src.services.familles_audit.table import INVARIANTS

# ── Référence par artiste (fin de run CLI) ────────────────────────────────────


def _dossier_references() -> Path:
    from src.config import DATA_PATH

    return Path(DATA_PATH) / "diagnostics" / "audit_par_artiste"


def chemin_reference(artist_id: int, dossier: Path | None = None) -> Path:
    return (dossier or _dossier_references()) / f"artiste_{artist_id}.json"


def lire_reference(artist_id: int, dossier: Path | None = None) -> dict | None:
    chemin = chemin_reference(artist_id, dossier)
    try:
        return json.loads(chemin.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def ecrire_reference(audit: Audit, artist_id: int, dossier: Path | None = None) -> Path:
    from src.utils.fichiers_json import ecrire_atomique

    chemin = chemin_reference(artist_id, dossier)
    chemin.parent.mkdir(parents=True, exist_ok=True)
    ecrire_atomique(chemin, audit.vers_dict(), indent=1)
    return chemin


def apres_run(dm, artiste, dossier: Path | None = None) -> tuple[Audit, dict, bool]:
    """L'audit de fin de run d'un artiste : comparé au précédent du même
    artiste, puis il le REMPLACE (la référence suit la base, un même défaut ne
    crie qu'une fois). Rend (audit, familles en hausse, une référence
    existait) — sans référence, la « hausse » n'est que la liste des
    invariants non nuls, pas la preuve que CE run a dégradé la base."""
    reference = lire_reference(artiste.id, dossier)
    audit = auditer(dm, [artiste.name])
    hausse = en_hausse(audit, reference)
    audit.nouveaux = cas_nouveaux(audit, reference)
    audit.indecidables_avant = indecidables_de(reference)
    if hausse and reference is not None:
        _noter_hausse(audit, hausse, dossier)
    ecrire_reference(audit, artiste.id, dossier)
    return audit, hausse, reference is not None


def _noter_hausse(audit: Audit, hausse: dict, dossier: Path | None = None) -> None:
    """Une ligne par hausse dans `hausses.jsonl`, à côté des références : la
    référence est remplacée à chaque run et un lot ne garde qu'un « code 4 » —
    sans cette trace, une dégradation de nuit ne se lisait qu'une fois."""
    chemin = (dossier or _dossier_references()) / "hausses.jsonl"
    chemin.parent.mkdir(parents=True, exist_ok=True)
    ligne = {
        "date": audit.date,
        "artiste": audit.perimetre,
        "hausse": {f: list(v) for f, v in hausse.items()},
        "nouveaux": [asdict(c) for c in audit.nouveaux],
    }
    with chemin.open("a", encoding="utf-8") as f:
        f.write(json.dumps(ligne, ensure_ascii=False) + "\n")


def resume_fin_de_run(audit: Audit, hausse: dict, avait_reference: bool) -> str:
    """Le texte unique du bilan d'audit (CLI ; la GUI pourra le reprendre)."""
    compte = audit.compte()
    lignes = [
        f"{len(audit.cas)} cas ({audit.perimetre}), dont {audit.critere()} au critère "
        "(erreurs + décisions)"
    ]
    invariants = {f: compte[f] for f in INVARIANTS if compte.get(f)}
    if invariants:
        lignes.append(
            "Invariants non nuls (cible 0) : "
            + ", ".join(f"{f} {n}" for f, n in invariants.items())
        )
    if not avait_reference:
        lignes.append("Premier audit de cet artiste : il sert de référence au prochain run.")
    elif not hausse:
        lignes.append("✔ Aucune famille en hausse depuis le run précédent.")
    else:
        lignes.append("⚠ EN HAUSSE depuis le run précédent :")
        for famille, (avant, apres) in hausse.items():
            nouveaux = [c for c in audit.nouveaux if c.famille == famille]
            suffixe = f" ({len(nouveaux)} nouveau(x))" if nouveaux and apres <= avant else ""
            lignes.append(f"   {famille} : {avant} → {apres}{suffixe}")
            for cas in (nouveaux or [c for c in audit.cas if c.famille == famille])[:5]:
                lignes.append(f"      • {cas.libelle}")
    indecidables = audit.par_nature()[INDECIDABLE]
    avant = audit.indecidables_avant
    if avait_reference and avant is not None and indecidables > avant:
        # Hors critère : ni `en_hausse`, ni le code de sortie — mais rien ne
        # les plafonnait (31 le 2026-10-31, 55 le 2026-11-09).
        lignes.append(
            f"⚠ Indécidables en hausse : {avant} → {indecidables} (hors critère, à regarder)"
        )
    return "\n".join(lignes)


def indecidables_de(reference: dict | None) -> int | None:
    """Le nombre d'indécidables d'un audit enregistré (`vers_dict`), None sans
    référence ; une référence d'avant les natures n'en a aucun."""
    if reference is None:
        return None
    par_nature = reference.get("par_nature")
    if par_nature is not None:
        return par_nature.get(INDECIDABLE, 0)
    return sum(1 for c in reference.get("cas", []) if c.get("nature") == INDECIDABLE)
