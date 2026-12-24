"""La fenêtre Certifications (icône 🏅 de la barre du haut), sans widget.

Décision utilisateur 2026-11-22 : la fenêtre des certifs (MàJ des bases SNEP,
BRMA, RIAA, BPI ; recherche par artiste) migre dans ce bouton, avec une
pastille quand une base a besoin d'une MàJ ; le run certifs d'UN artiste reste
dans Run Complet. Le panneau sera retravaillé par l'utilisateur : ici l'état
de chaque base et ce qui manque, rien de plus.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from src.utils.cert_normalize import contient_caractere_corrompu, drapeau, libelle_tronque

PAYS = {"SNEP": "France", "BRMA": "Belgique", "RIAA": "USA", "BPI": "UK"}

#: Au-delà, une base est « à mettre à jour » (pastille) — le même seuil que la
#: liste de publications du studio pour un run de certifs (< 30 j).
DELAI_MAJ_JOURS = 30


def _date(iso: str | None) -> datetime | None:
    if not iso:
        return None
    try:
        return datetime.fromisoformat(str(iso)).replace(tzinfo=None)
    except (TypeError, ValueError):
        return None


def _jour(iso: str | None) -> str:
    d = _date(iso)
    return d.strftime("%d/%m/%Y %H:%M") if d else ""


def a_mettre_a_jour(frais: Mapping, maintenant: datetime | None = None) -> bool:
    """Pas de données, une MàJ partielle, jamais de MàJ globale, ou la
    dernière il y a plus de `DELAI_MAJ_JOURS`."""
    if not frais.get("available"):
        return True
    if frais.get("partial"):
        return True
    derniere = _date(frais.get("last_global"))
    if derniere is None:
        return True
    return (maintenant or datetime.now()) - derniere > timedelta(days=DELAI_MAJ_JOURS)


@dataclass(frozen=True)
class LigneBase:
    source: str
    libelle: str
    etat: str
    derniere_maj: str
    recup_artiste: str
    certifications: str
    trous: str
    a_mettre_a_jour: bool
    detail: str = ""


def ligne(
    source: str,
    frais: Mapping,
    trous: Mapping | None = None,
    maintenant: datetime | None = None,
) -> LigneBase:
    libelle = f"{drapeau(source)} {source} ({PAYS.get(source, '')})".strip()
    besoin = a_mettre_a_jour(frais, maintenant)
    if not frais.get("available"):
        etat, detail = "Pas de données", ""
    elif frais.get("partial"):
        etat, detail = "Partielle", str(frais["partial"])
    elif not frais.get("last_global"):
        etat, detail = "MàJ globale jamais tracée", ""
    else:
        etat, detail = ("À mettre à jour" if besoin else "À jour"), ""
    if trous is None:
        texte_trous = ""
    elif trous.get("erreur"):
        texte_trous = f"non calculés : {trous['erreur']}"
    else:
        n = len(trous.get("gaps") or [])
        texte_trous = f"{n} période(s) manquante(s)" if n else "aucun"
    compte = frais.get("count")
    return LigneBase(
        source,
        libelle,
        etat,
        _jour(frais.get("last_global")),
        _jour(frais.get("last_artist")),
        "" if compte is None else f"{compte:,}".replace(",", " "),
        texte_trous,
        besoin,
        detail,
    )


def couleur_du_libelle(libelle: str) -> str | None:
    """La couleur (`theme.TOKENS`) d'un libellé SNEP fautif : un « ? » se remplace,
    un libellé COUPÉ demande de retrouver le texte manquant. `None` = sain."""
    if contient_caractere_corrompu(libelle):
        return "alerte"
    return "accent" if libelle_tronque(libelle) else None


def detail_trous(source: str, trous: Mapping) -> str:
    """Le détail des périodes manquantes d'une base (infobulle)."""
    if trous.get("erreur"):
        return f"{source} : {trous['erreur']}"
    gaps = trous.get("gaps") or []
    lignes = [f"{source} : {trous.get('total', 0)} certifications"]
    if trous.get("date_range"):
        lignes.append(f"Période : {trous['date_range']}")
    lignes += [f"• {g}" for g in gaps[:10]]
    if len(gaps) > 10:
        lignes.append(f"… et {len(gaps) - 10} autre(s)")
    return "\n".join(lignes)


def texte_etat(
    etats: list[tuple[str, Mapping, Path]],
    trous: Mapping[str, Mapping],
    dossier: Path,
    maintenant: datetime | None = None,
) -> str:
    """L'état des bases en texte (fenêtre CustomTkinter) : `etats` = (source,
    fraîcheur, chemin du clean), `trous` = ceux déjà cherchés."""
    lignes = ["📊 ÉTAT DES CERTIFICATIONS", "=" * 40, ""]
    for source, frais, clean in etats:
        tete = f"{drapeau(source)} {source}:"
        if not frais["available"]:
            lignes.append(f"{tete} ❌ Pas de données")
            continue
        if frais["last_global"]:
            # La date reste VRAIE ; sans le motif à côté, un run partiel affiche
            # la même coche verte qu'un run complet.
            marque = "⚠️" if frais["partial"] else "✅"
            lignes.append(f"{tete} {marque} Dernière MàJ globale: {_jour(frais['last_global'])}")
            if frais["partial"]:
                lignes.append(f"   ⚠️ PARTIELLE — {frais['partial']}")
        else:
            modifie = datetime.fromtimestamp(clean.stat().st_mtime)
            lignes.append(
                f"{tete} ⚠️ MàJ globale jamais tracée (fichier modifié {modifie:%d/%m/%Y %H:%M})"
            )
        if frais["last_artist"]:
            lignes.append(f"   ↳ Dernière récup. artiste: {_jour(frais['last_artist'])}")
        if frais.get("count") is not None:
            lignes.append(f"   ↳ {frais['count']} certification(s) au total")
        infos = trous.get(source) or {}
        if infos.get("erreur"):
            lignes.append(f"   ⚠️ trous non calculés : {infos['erreur']}")
        elif infos.get("gaps"):
            lignes.append(f"   ⚠️ {len(infos['gaps'])} période(s) manquante(s)")
    lignes += [
        "",
        f"📅 Vérification: {maintenant or datetime.now():%d/%m/%Y %H:%M:%S}",
        f"💾 Dossier données: {dossier}",
    ]
    a_detailler = {s: t for s, t in trous.items() if t.get("erreur") or t.get("gaps")}
    if a_detailler:
        lignes += ["", "=" * 40, "📋 DÉTAILS DES PÉRIODES MANQUANTES", "=" * 40]
        for source, infos in a_detailler.items():
            lignes += ["", detail_trous(source, infos)]
    return "\n".join(lignes) + "\n"


#: Amorçage des sous-processus : de quoi noyer les deux lignes qui comptent.
_BRUIT = (
    "alembic.",
    "Base de données initialisée",
    "setup plugin",
    "Context impl",
    "non-transactional DDL",
)
_PREFIXE_JOURNAL = re.compile(r"^(?:\w+:[\w.]+:|[\d-]{10} [\d:,]+ - \w+ - )+")


def resume_humain(sortie: str, lignes_max: int = 8) -> str:
    """Ce qu'un humain veut lire à la fin d'une MàJ : les dernières lignes, sans
    préfixe de journal, sans amorçage ni doublon. Le détail reste dans le journal."""
    propres: dict[str, None] = {}
    for ligne in sortie.splitlines():
        texte = _PREFIXE_JOURNAL.sub("", ligne).strip()
        if texte and not any(motif in texte for motif in _BRUIT):
            propres.setdefault(texte)
    return "\n".join(list(propres)[-lignes_max:])
