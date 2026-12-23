"""Une règle changée se REJOUE seule (chantier D, 2026-10-12).

Le recalcul du chantier A part d'une ÉCRITURE de faits. Une règle changée dans
le code n'écrit rien : la garde des parties du portier des certifs n'aurait
pris effet qu'au prochain « Appliquer les certifs » de chaque artiste, lancé à
la main (question utilisateur du 2026-10-12 : « ça devrait pas se déclencher
auto, comme pour les lignes sœurs ? »).

Chaque PORTIER (la question « cette donnée va-t-elle sur cette fiche ? ») a une
EMPREINTE : la structure du code de ses modules (arbre syntaxique, sans
docstrings — un commentaire, un reformatage ou une doc ne comptent pas). Quand
un portier a calculé les verdicts d'un artiste, l'empreinte est notée en base
(`regles_appliquees`) ; un run qui en trouve une autre rejoue le portier, en fin
de run (`revue_auto.corriger_apres_run`, le point d'accroche commun).
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
from collections.abc import Callable
from datetime import datetime
from functools import cache

from src.utils.logger import get_logger

logger = get_logger(__name__)

#: Les modules dont le CODE décide de chaque portier. « module:f, g » : seulement
#: ces fonctions et ce qu'elles appellent DANS le module (`code_atteint`).
PORTIERS: dict[str, tuple[str, ...]] = {
    "certifs": (
        "src.utils.cert_titres",
        "src.utils.cert_matcher",
        "src.utils.cert_normalize",
        "src.utils.certification_enricher",
        # (e72) Les certifs d'album portées par le projet.
        "src.utils.certifs_projets",
        "src.utils.version_descriptors",
        "src.utils.title_matching",
    ),
    # Le regroupement des éditions en projets (e67) : une règle changée refait
    # les projets de l'artiste, puis ses certifs d'album (2026-12-08).
    "projets": (
        "src.utils.projets_disques",
        "src.utils.projets_en_base",
    ),
    # Les vidéos posées par la recherche ne comptent leurs vues que si ce que
    # la recherche a vu passe le score COURANT (`vues_comptees`, 2026-10-20) :
    # le score change, les totaux YTM de l'artiste se recalculent. Le juge
    # `revue.video_nomme` décide de même pour les vidéos Genius : changé le
    # 2026-11-06, il laissait 4 totaux décrochés (`colonne_verdict`).
    "recherche_youtube": (
        "src.youtube.youtube_searcher",
        "src.services.vues_comptees",
        # Les titres des fiches absorbées par une fusion (règle A, 2026-11-19).
        "src.utils.corrections_fiches:titres_absorbes",
        # `revue.py` entier refaisait tous les totaux à chaque détecteur modifié :
        # 292 rejeux, 66 min en décembre 2026, pour ces deux fonctions (B8).
        "src.services.revue:video_nomme, cle_du_cas",
        # La vidéo d'un disque entier ne compte pas : même portier.
        "src.utils.contenants:video_de_disque",
        "src.utils.version_descriptors",
        "src.utils.version_heritage",
        "src.utils.title_matching",
    ),
}


def _sans_docstrings(arbre: ast.AST) -> ast.AST:
    for noeud in ast.walk(arbre):
        corps = getattr(noeud, "body", None)
        if (
            isinstance(noeud, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
            and corps
            and isinstance(corps[0], ast.Expr)
            and isinstance(corps[0].value, ast.Constant)
            and isinstance(corps[0].value.value, str)
        ):
            noeud.body = corps[1:] or [ast.Pass()]
    return arbre


def empreinte_du_code(source: str) -> str:
    """PUR. L'empreinte d'un code source : son arbre syntaxique sans docstrings
    (les commentaires et la mise en forme n'y sont pas)."""
    arbre = _sans_docstrings(ast.parse(source))
    return hashlib.sha1(ast.dump(arbre, annotate_fields=False).encode("utf-8")).hexdigest()


def _noms_definis(noeud: ast.stmt) -> list[str]:
    if isinstance(noeud, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return [noeud.name]
    if isinstance(noeud, ast.Import | ast.ImportFrom):
        return [a.asname or a.name.split(".")[0] for a in noeud.names]
    cibles = noeud.targets if isinstance(noeud, ast.Assign) else [getattr(noeud, "target", None)]
    return [n.id for c in cibles if c is not None for n in ast.walk(c) if isinstance(n, ast.Name)]


def code_atteint(source: str, noms: list[str]) -> str:
    """PUR. Le code du module que `noms` atteignent : leurs définitions et, de
    proche en proche, celles des noms du module qu'elles utilisent. Lève si un
    nom n'y est plus (renommé, déplacé) : l'empreinte ne le suivrait plus."""
    arbre = ast.parse(source)
    definitions: dict[str, list[ast.stmt]] = {}
    for noeud in arbre.body:
        for nom in _noms_definis(noeud):
            definitions.setdefault(nom, []).append(noeud)
    if perdus := [n for n in noms if n not in definitions]:
        raise LookupError(f"absents du module : {', '.join(perdus)}")
    atteints, a_voir = set(), list(noms)
    while a_voir:
        nom = a_voir.pop()
        if nom in atteints:
            continue
        atteints.add(nom)
        for noeud in definitions[nom]:
            a_voir += [
                n.id for n in ast.walk(noeud) if isinstance(n, ast.Name) and n.id in definitions
            ]
    gardes = [n for n in arbre.body if atteints & set(_noms_definis(n))]
    return "\n".join(ast.unparse(n) for n in gardes)


@cache
def empreinte(portier: str) -> str:
    """L'empreinte d'un portier : celle de ses modules, dans l'ordre."""
    h = hashlib.sha1()
    for entree in PORTIERS[portier]:
        module, _, noms = entree.partition(":")
        spec = importlib.util.find_spec(module)
        with open(spec.origin, encoding="utf-8") as f:
            source = f.read()
        if noms:
            source = code_atteint(source, [n.strip() for n in noms.split(",")])
        h.update(empreinte_du_code(source).encode("ascii"))
    return h.hexdigest()[:16]


def empreinte_appliquee(dm, artiste: str, portier: str) -> str | None:
    from sqlalchemy import text

    with dm.engine.connect() as conn:
        return conn.execute(
            text("SELECT empreinte FROM regles_appliquees WHERE artiste = :a AND portier = :p"),
            {"a": artiste, "p": portier},
        ).scalar()


def marquer(dm, artiste: str, portier: str) -> None:
    """Les verdicts de `portier` pour `artiste` viennent de la règle ACTUELLE."""
    from sqlalchemy import text

    with dm.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO regles_appliquees (artiste, portier, empreinte, applique_le) "
                "VALUES (:a, :p, :e, :le) ON CONFLICT (artiste, portier) DO UPDATE SET "
                "empreinte = excluded.empreinte, applique_le = excluded.applique_le"
            ),
            {"a": artiste, "p": portier, "e": empreinte(portier), "le": datetime.now()},
        )


#: Empreinte posée par une DÉCISION (alias, formation… — `ArtistRepository.
#: _ecrire_artiste`) : différente de toute empreinte de code, elle rend le
#: portier périmé, donc rejoué en fin du prochain run (2026-10-20).
A_REJOUER = "decision"


def marquer_a_rejouer(conn, artiste: str, portier: str) -> None:
    """Dans la transaction de l'appelant : les verdicts de `portier` pour
    `artiste` ne valent plus (une décision a changé ce qu'il juge)."""
    from sqlalchemy import text

    conn.execute(
        text(
            "INSERT INTO regles_appliquees (artiste, portier, empreinte, applique_le) "
            "VALUES (:a, :p, :e, :le) ON CONFLICT (artiste, portier) DO UPDATE SET "
            "empreinte = excluded.empreinte, applique_le = excluded.applique_le"
        ),
        {"a": artiste, "p": portier, "e": A_REJOUER, "le": datetime.now()},
    )


def perimes(dm, artiste: str) -> list[str]:
    """Les portiers dont la règle a changé depuis leur dernier passage sur
    `artiste`. Un portier jamais passé N'EST PAS périmé : rien n'a été
    calculé par une ancienne règle (son premier run le fera)."""
    sortie = []
    for portier in PORTIERS:
        appliquee = empreinte_appliquee(dm, artiste, portier)
        if appliquee is not None and appliquee != empreinte(portier):
            sortie.append(portier)
    return sortie


def _rejouer_certifs(dm, artiste) -> str:
    from src.services import certifs

    return certifs.recalculer(dm, artiste)


def rejouer_recherche_youtube(dm, artiste) -> str:
    """Le REJEU du portier « recherche_youtube » : le total YTM de chaque fiche
    qui porte une vidéo de la recherche ou de la page Genius est recalculé (le
    verdict des vues comptées juge l'une au score courant, l'autre par
    `revue.video_nomme`). Hors ligne ; marque la règle."""
    fiches = [
        t.id
        for t in artiste.tracks
        if t.id and any(v.source in ("search_auto", "genius_media") for v in t.videos or [])
    ]
    for track_id in fiches:
        dm.recalculer_vues_ytm(track_id)
    marquer(dm, artiste.name, "recherche_youtube")
    return f"{len(fiches)} total(aux) YouTube Music recalculé(s)"


def rejouer_projets(dm, artiste) -> str:
    """Le REJEU du portier « projets » : les éditions de l'artiste se regroupent
    à la règle courante, puis ses certifs d'album (portées par les projets) se
    recalculent. Hors ligne ; marque les deux règles."""
    from src.services import certifs

    bilan = dm.regrouper_projets(artiste.id)
    marquer(dm, artiste.name, "projets")
    return (
        f"{bilan.projets} projet(s), {bilan.deplacees} édition(s) déplacée(s) ; "
        + certifs.recalculer(dm, artiste)
    )


#: Comment REJOUER chaque portier, hors ligne, sur un artiste chargé.
REJOUEURS: dict[str, Callable] = {
    "certifs": _rejouer_certifs,
    "projets": rejouer_projets,
    "recherche_youtube": rejouer_recherche_youtube,
}


def rejouer_perimes(dm, artiste) -> list[str]:
    """Rejoue les portiers périmés de l'artiste (discographie chargée) ; rend
    un compte rendu par portier rejoué."""
    comptes = []
    for portier in perimes(dm, artiste.name):
        logger.info(f"🔁 Règle « {portier} » changée depuis son passage sur {artiste.name} : rejeu")
        comptes.append(f"règle « {portier} » rejouée : {REJOUEURS[portier](dm, artiste)}")
    return comptes
