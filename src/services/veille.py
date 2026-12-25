"""Ce qui est à faire, côté données (LECTURE seule) : bases de certifs périmées,
titres Genius absents, fiches qu'un run ciblé complète. La file est dans
`taches.veille`."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from src.utils.logger import get_logger

logger = get_logger(__name__)

#: Familles « à faire par un run » → l'étape qui les règle, sans la forcer. Les
#: autres (`colonne_sans_provenance`, `disque_homonyme`) demandent une relecture
#: forcée ou un script : pas d'office.
ETAPE_DE_LA_FAMILLE = {
    "id_spotify_sans_compteur": "streams",
    "revue:credits_api": "credits",
    "page_jamais_lue": "credits",
}


def certifs_perimees() -> list[str]:
    from src.enrichment.cert_source import all_certification_sources
    from src.presentation.certifs import a_mettre_a_jour

    return [s.name for s in all_certification_sources() if a_mettre_a_jour(s.freshness())]


def titres_absents(
    runtime,
    *,
    should_stop: Callable[[], bool] = lambda: False,
    progress: Callable[[int, int, str, str], None] = lambda *_: None,
) -> tuple[dict[str, list[int]], int]:
    """({artiste: pages Genius absentes de la base}, artistes sans réponse) ; un
    appel Genius par artiste, au plus un par jour (cache des nouveautés)."""
    from src.services import nouveautes

    dm = runtime.data_manager
    noms = sorted(dm.get_artist_names())
    absents: dict[str, list[int]] = {}
    muets = 0
    for i, nom in enumerate(noms, start=1):
        if should_stop():
            break
        progress(i, len(noms), nom, "Nouveaux titres")
        art = dm.get_artist_by_name(nom)
        if art is None or not art.genius_id:
            continue
        v = nouveautes.verifier(runtime, art)
        if not v.concluante:
            muets += 1
        elif v.nouveautes:
            absents[nom] = [n.genius_id for n in v.nouveautes]
    return absents, muets


def fiches_a_rattraper(
    db_path, desactivees: set[int] | None = None, dossier: Path | None = None
) -> dict[tuple[str, str], list[int]]:
    """{(étape, artiste): fiches} : l'audit d'aujourd'hui pour les compteurs Spotify,
    le dernier audit de chaque artiste pour les crédits (le panneau, long à refaire)."""
    from src.services import audit
    from src.services.familles_audit import reference

    with closing(audit._connexion(db_path)) as c:
        pistes = audit._pistes(c, None)
        cas = [
            (x.famille, x.artiste, x.pistes, x.nature)
            for x in audit.ids_spotify_sans_compteur(c, pistes)
        ]
    for chemin in sorted((dossier or reference._dossier_references()).glob("artiste_*.json")):
        try:
            lus = json.loads(chemin.read_text(encoding="utf-8")).get("cas") or []
        except (OSError, ValueError) as e:
            logger.warning(f"Audit illisible, sauté : {chemin.name} ({e})")
            continue
        cas += [
            (x["famille"], x["artiste"], x["pistes"], x.get("nature"))
            for x in lus
            if x["famille"] == "revue:credits_api"
        ]
    vivantes = {t["id"]: t["artiste"] for t in pistes}
    if desactivees is None:
        desactivees = audit.pages_desactivees(pistes)
    par: dict[tuple[str, str], set[int]] = defaultdict(set)
    for famille, _, ids, nature in cas:
        if nature != audit.RUN:
            continue
        for i in ids:
            # Le run se lance chez l'artiste de la FICHE : l'audit d'un membre montre
            # aussi celles de son groupe.
            if i in vivantes and i not in desactivees:
                par[ETAPE_DE_LA_FAMILLE[famille], vivantes[i]].add(i)
    return {cle: sorted(ids) for cle, ids in par.items()}
