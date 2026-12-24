"""Maintenance des magasins de certifications : valider, nettoyer, combler, corriger, auditer.

Sorti de la fenêtre CustomTkinter (F15 de la revue du 2026-12-22), où Qt ne
pouvait rien en reprendre. Rien ici n'affiche ni ne demande : chaque geste rend
un texte et un verdict, l'appelant confirme et montre. Tout est SYNCHRONE, à
lancer dans un fil. → garde : `tests/test_certifs_maintenance.py`
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from src.config import DATA_PATH
from src.services import certifs
from src.utils.cert_normalize import libelle_tronque
from src.utils.cert_trous import BRUTS_PAR_SOURCE, periodes_manquantes
from src.utils.logger import get_logger

logger = get_logger(__name__)

#: En dessous, le morceau le plus proche ne ressemble pas : absent plutôt que coupé.
_RATIO_TRONQUEE = 0.6


def _rien(_: str) -> None:
    return None


@dataclass(frozen=True)
class Constat:
    """Le résultat d'un geste : le rapport complet et sa ligne de bilan."""

    texte: str
    resume: str
    ok: bool = True
    #: Validation : les mois vides « AAAA-MM », à combler par `plan_de_rattrapage`.
    trous: list[str] = field(default_factory=list)
    #: Nettoyage : le fichier en place est-il déjà ce que donnerait le geste ?
    deja_propre: bool = False


def chemin_du_brut(source: str) -> Path:
    """Le brut d'une source. C'est lui qu'on valide, qu'on nettoie et dont on
    cherche les trous : l'accumulation complète, avant dérivation."""
    dossier, fichier = BRUTS_PAR_SOURCE[source]
    return Path(DATA_PATH) / "certifications" / dossier / fichier


def _brut_present(source: str) -> Path:
    chemin = chemin_du_brut(source)
    if not chemin.exists():
        raise FileNotFoundError(f"{source} : fichier brut introuvable ({chemin.name})")
    return chemin


# ── Valider ───────────────────────────────────────────────────────────────────
def valider(source: str) -> Constat:
    """Le rapport de validation du brut d'une source, et ses mois vides."""
    chemin = _brut_present(source)
    dossier = BRUTS_PAR_SOURCE[source][0]
    module = importlib.import_module(f"src.utils.{dossier}_validator")
    options = {}
    if source == "SNEP":
        # Le brut porte encore les libellés fautifs tant que le nettoyage n'a pas
        # tourné : les décisions déjà prises ne se redemandent pas.
        from src.utils.cert_fixes_io import charger_acceptes, charger_fixes

        options = {"fixes": charger_fixes("snep"), "acceptes": charger_acceptes("snep")}
    rapport = getattr(module, f"validate_{dossier}_csv")(chemin, **options)
    ok = bool(rapport.get("ok"))
    trous = list(rapport.get("month_gaps") or [])
    return Constat(
        texte=module.format_report(rapport),
        resume=(
            f"{'✅' if ok else '⚠️'} {source} : {'RAS' if ok else 'anomalies'} — "
            f"{len(trous)} mois sans certif (années actives)"
        ),
        ok=ok,
        trous=trous,
    )


# ── Nettoyer ──────────────────────────────────────────────────────────────────
def _nettoyeur(source: str) -> tuple[Callable[..., dict], Callable[[dict], str]]:
    """(nettoyer(apply=…) → rapport, formater) de la source."""
    if source == "SNEP":
        from src.utils.snep_cleaner import clean_snep_csv, format_report

        chemin = _brut_present("SNEP")
        return (lambda apply: clean_snep_csv(chemin, apply=apply)), format_report
    if source == "BRMA":
        from src.utils.update_brma import UltratopUpdater

        return UltratopUpdater().dedup_database, UltratopUpdater.format_clean_report
    module = importlib.import_module(f"src.utils.update_{source.lower()}")
    return module.clean_certif_csv, module.format_clean_report


def nettoyer(source: str, *, appliquer: bool = False) -> Constat:
    """Régénère le clean d'une source depuis son brut ; à blanc par défaut.

    `deja_propre` vient du RAPPORT et de lui seul : la fenêtre le recalculait en
    oubliant les corrections manuelles, et n'offrait jamais d'appliquer.
    """
    geste, formater = _nettoyeur(source)
    rapport = geste(apply=appliquer)
    if erreur := rapport.get("error"):
        return Constat(formater(rapport), f"❌ {source} : {erreur}", ok=False)
    propre = bool(rapport.get("deja_propre"))
    if appliquer:
        resume = f"✅ {source} nettoyé : {rapport['rows_in']} → {rapport['rows_out']} lignes"
    elif propre:
        resume = f"✅ {source} : déjà propre"
    else:
        resume = f"🧹 {source} : {rapport.get('lignes_modifiees', 0)} ligne(s) à modifier"
    return Constat(formater(rapport), resume, deja_propre=propre)


# ── Trous ─────────────────────────────────────────────────────────────────────
def trous(source: str) -> dict:
    """`periodes_manquantes` du brut ; un brut absent est une erreur, pas zéro trou."""
    chemin = chemin_du_brut(source)
    if not chemin.exists():
        return {"erreur": "fichier brut introuvable"}
    return periodes_manquantes(chemin, source)


class Plan(NamedTuple):
    """Ce qu'un rattrapage lancerait (`commandes` vide : rien de ciblable)."""

    commandes: list[list[str]]
    apercu: str


def plan_de_rattrapage(source: str, mois: list[str]) -> Plan:
    """Les mois vides traduits en commandes, à la maille que chaque site impose
    (`cert_rescrape`), et leur aperçu à montrer AVANT de lancer."""
    from src.utils.cert_rescrape import commandes, resume

    script = certifs.SCRIPTS / certifs.MISES_A_JOUR[source].script
    a_lancer = commandes(source, mois, str(script))
    lignes = [" ".join(["$", *cmd[:1], script.name, *cmd[2:]]) for cmd in a_lancer[:8]]
    if len(a_lancer) > 8:
        lignes.append(f"… et {len(a_lancer) - 8} autre(s)")
    return Plan(a_lancer, "\n".join([resume(source, mois), "", *lignes]))


def rattraper(
    source: str,
    commandes: Sequence[list[str]],
    *,
    progres: Callable[[str], None] = _rien,
    should_stop: Callable[[], bool] = lambda: False,
    lancer: Callable[..., tuple[int, str]] = certifs.run_streaming,
) -> certifs.BilanCertifs:
    """Lance les commandes d'un `Plan`, en série : le seul chemin qui comble des
    trous. Les codes de retour étaient jetés, et douze échecs s'affichaient
    « ✅ 12 période(s) relancée(s) »."""
    bilan = certifs.BilanCertifs()
    total = len(commandes)
    for i, commande in enumerate(commandes, 1):
        if should_stop():
            bilan.interrompu(f"arrêt demandé avant la période {i}/{total}")
            break
        progres(f"🕳️ {source} : période {i}/{total}…")
        try:
            code, sortie = lancer(
                commande,
                f"{source} rattrapage {i}/{total}",
                progres=progres,
                should_stop=should_stop,
            )
        except certifs.MajArretee:
            bilan.interrompu(f"arrêt demandé pendant la période {i}/{total}")
            break
        bilan.lignes.append(certifs.ligne_bilan(f"{source} {i}/{total}", code, sortie))
    if bilan.echecs and bilan.complete:
        bilan.interrompu(f"{len(bilan.echecs)} période(s) sur {total} en échec : trous non comblés")
    return bilan


# ── Libellés SNEP cassés ou coupés ────────────────────────────────────────────
class Libelle(NamedTuple):
    """Un libellé à arbitrer (`cert_fixes_io.candidats_a_corriger`)."""

    suspect: bool
    artiste: str
    titre: str
    #: Correction déjà enregistrée ({"artist", "title"}), ou `None`.
    correction: dict | None
    #: (titre reconstruit, lien) d'après le slug du site, pour un titre coupé.
    suggestion: tuple[str, str] | None


class Decision(NamedTuple):
    artiste: str
    titre: str
    artiste_fixe: str
    titre_fixe: str
    #: Le libellé est BON tel quel : il ne reviendra plus.
    correct: bool = False


def libelles_a_corriger(progres: Callable[[str], None] = _rien) -> list[Libelle]:
    """Les libellés SNEP qu'aucune réparation automatique ne sait remettre d'aplomb.

    L'oracle des slugs (2026-09-17) est l'index REST du site, rafraîchi ici (une
    requête ; ~120 la première fois). Sans réseau, celui du disque ; sans lui,
    les libellés restent à arbitrer, simplement sans suggestion.
    """
    import requests

    from src.utils import snep_slugs
    from src.utils.cert_fixes_io import candidats_a_corriger, charger_acceptes, charger_fixes
    from src.utils.snep_cleaner import _read_rows

    _entete, lignes = _read_rows(_brut_present("SNEP"))
    try:
        index = snep_slugs.rafraichir(progres=progres)
    except (requests.RequestException, OSError, ValueError) as e:
        logger.warning(f"[SNEP] index des slugs indisponible : {e}")
        index = snep_slugs.charger()
        progres("⚠️ slugs SNEP indisponibles — index du disque, ou sans suggestion")
    oracle = (lambda a, t: snep_slugs.verdict_troncature(a, t, index)) if index else None
    candidats = candidats_a_corriger(
        lignes, charger_fixes("snep"), charger_acceptes("snep"), oracle=oracle
    )
    return [
        Libelle(
            suspect,
            artiste,
            titre,
            correction,
            (
                snep_slugs.suggestion(artiste, titre, index)
                if index is not None and libelle_tronque(titre)
                else None
            ),
        )
        for suspect, artiste, titre, correction in candidats
    ]


def enregistrer_libelles(decisions: Iterable[Decision]) -> tuple[int, int]:
    """(corrections, libellés validés tels quels). Rien ne va dans le CSV : les
    corrections sont dans `manual_fixes.json`, réappliquées à chaque nettoyage —
    une ré-importation SNEP ressert sinon le libellé fautif."""
    from src.utils.cert_fixes_io import accepter, enregistrer_fix

    corrigees = acceptees = 0
    for d in decisions:
        if d.correct:
            accepter("snep", d.artiste, d.titre)
            acceptees += 1
            continue
        artiste = d.artiste_fixe.strip() or d.artiste
        titre = d.titre_fixe.strip() or d.titre
        if (artiste, titre) == (d.artiste, d.titre):
            continue
        enregistrer_fix("snep", d.artiste, d.titre, artiste, titre)
        logger.info(
            f"[SNEP] correction manuelle : {d.artiste!r} — {d.titre!r} → {artiste!r} — {titre!r}"
        )
        corrigees += 1
    return corrigees, acceptees


# ── Audit des certifs SNEP d'un artiste ───────────────────────────────────────
def auditer_artiste(
    nom: str,
    morceaux: list,
    albums: list,
    *,
    autres_noms: Sequence[str] = (),
    ecartes: Sequence[str] = (),
) -> Constat:
    """Les certifs SNEP d'un artiste qui ne se rattachent à aucun morceau.

    `morceaux` est la discographie CHARGÉE, réunie avec ses groupes : on audite
    donc ses alias et ses groupes avec lui (`certifs.noms_d_audit_pour`), jamais
    ses collectifs (`ecartes`), qui n'apportent que les morceaux où il est présent.
    """
    from src.utils.cert_matcher import get_cert_matcher

    res = get_cert_matcher().audit_artist_certifications(
        nom, morceaux, albums, autres_noms=list(autres_noms)
    )
    orphelines = res["orphans"]

    def decrire(o: dict) -> str:
        jour = (o["certification_date"] or "")[:10]
        sous = f" — sous « {o['nom']} »" if o.get("nom") not in (None, nom) else ""
        return (
            f"  • {o['title']!r} ({o['certification']}, {o['category']}, {jour}){sous}\n"
            f"      ≈ {o.get('kind', 'morceau')} proche : {o['closest']!r}  (sim. {o['ratio']})"
        )

    barre = "=" * 50
    lignes = [barre, f"🔎 AUDIT CERTIFS — {res['artist']}", barre]
    if autres_noms:
        lignes.append(f"Noms audités : {' ; '.join([nom, *autres_noms])}")
    if ecartes:
        lignes.append(f"Collectifs non audités    : {' ; '.join(ecartes)}")
    lignes += [
        f"Certifs SNEP de l'artiste : {res['total']}",
        f"Rattachées à un morceau   : {res.get('matched_tracks', 0)}",
        f"Rattachées à un album     : {res.get('matched_albums', 0)}",
        f"Orphelines                : {len(orphelines)}",
    ]
    for titre, groupe in (
        (
            "Probablement tronquées/corrompues ({}) — récupérables",
            [o for o in orphelines if o["ratio"] >= _RATIO_TRONQUEE],
        ),
        (
            "Absentes de la discographie ({}) — morceau non scrapé ?",
            [o for o in orphelines if o["ratio"] < _RATIO_TRONQUEE],
        ),
    ):
        if groupe:
            lignes += ["", f"── {titre.format(len(groupe))} ──", *map(decrire, groupe)]
    if not orphelines:
        lignes += ["", "✅ Toutes les certifs de l'artiste sont rattachées à un morceau."]
    return Constat(
        "\n".join([*lignes, "", barre]),
        f"🔎 {nom} : {len(orphelines)} certif(s) orpheline(s) sur {res['total']}",
        ok=not orphelines,
    )
