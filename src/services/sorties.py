"""Les nouveaux morceaux et leur date de sortie, côté base (LECTURE seule).

La règle et la file sont dans `taches.sorties`. Ici : quelles fiches une
discographie vient de créer, et quelle date elles ont AUJOURD'HUI — la page
Genius est relue au moment de partir, une sortie se repousse."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import datetime
from types import SimpleNamespace

import requests

from src.enrichment.observation import Observation
from src.enrichment.reconcile import resoudre_date_de_sortie
from src.observability import source_usage
from src.utils.dates import completer
from src.utils.logger import get_logger

logger = get_logger(__name__)


def fiches_creees(artist, ids_avant: Iterable[int], desactives: Iterable[int] = ()) -> list:
    """Les fiches DE L'ARTISTE nées depuis `ids_avant` (`artist.tracks` peut
    réunir celles de ses groupes), hors désactivées et inédits sans date. Aucune
    pour un artiste tout juste ajouté (plus de fiches neuves que de connues) :
    son cycle s'en charge (décision utilisateur 2026-12-20)."""
    avant, ecartees = set(ids_avant), set(desactives)
    siennes = [t for t in artist.tracks if t.artist is None or t.artist.id == artist.id]
    neuves = [t for t in siennes if t.id not in avant]
    if len(neuves) > len(avant):
        return []
    return [t for t in neuves if t.id not in ecartees and (t.release_date or not t.unreleased)]


def fiches_a_paraitre(runtime, quand: datetime) -> dict[str, list]:
    """{artiste: fiches} de toute la base dont la sortie est à venir, hors
    désactivées — celles nées AVANT la règle n'ont aucun run planifié."""
    par_artiste: dict[str, list] = defaultdict(list)
    for ligne in runtime.data_manager.fiches_a_paraitre(quand):
        par_artiste[ligne["artiste"]].append(SimpleNamespace(**ligne))
    for nom, fiches in list(par_artiste.items()):
        ecartees = runtime.disabled.load_disabled_tracks(nom)
        par_artiste[nom] = [f for f in fiches if f.id not in ecartees]
    return {nom: fiches for nom, fiches in par_artiste.items() if fiches}


def _date_genius(runtime, genius_id: int) -> str | None:
    """La date que la page Genius donne maintenant ; None = pas de réponse."""
    api = runtime.genius_api
    try:
        with source_usage.attempt("genius_api"):
            data = api.genius.song(genius_id)
    except (requests.RequestException, AssertionError) as e:
        logger.info(f"Date non relue sur Genius ({genius_id}) : {e}")
        return None
    return api.precision_de_la_date((data or {}).get("song") or {})


def dates_de_sortie(
    runtime,
    tracks,
    *,
    relire: bool = False,
    should_stop: Callable[[], bool] = lambda: False,
) -> dict[int, str | None]:
    """{fiche: date, à SA précision}. `relire` : la page Genius d'abord, dont la
    réponse remplace l'observation Genius de la base (rien n'est écrit)."""
    dates: dict[int, str | None] = {}
    for t in tracks:
        observations = [
            o for o in runtime.data_manager.get_observations(t.id) if o.field == "release_date"
        ]
        if relire and t.genius_id and not should_stop():
            fraiche = _date_genius(runtime, t.genius_id)
            if fraiche:
                observations = [o for o in observations if o.source != "genius"]
                observations.append(Observation("release_date", fraiche, "genius"))
        verdict = resoudre_date_de_sortie(observations)
        dates[t.id] = verdict.value if verdict is not None else completer(t.release_date)
    return dates
