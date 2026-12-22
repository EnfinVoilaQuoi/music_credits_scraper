"""Arrêt propre des threads workers (AUDIT §4 « threads démons sans arrêt propre »).

Module PUR (aucun widget) : il vivait sous `src/gui/workers/` et a rejoint
`src/concurrency` le 2026-09-14 pour que les services hors GUI (`src/services`,
`src/cli.py`) partagent le MÊME drapeau d'arrêt que la fenêtre principale —
`src/gui/workers/lifecycle.py` n'est plus qu'un ré-export.

Problème d'origine : les workers étaient des threads daemon lancés à la volée ;
à la fermeture de l'app ils étaient tués net, potentiellement au milieu d'un
`save_track` (le commit SQLite reste atomique, mais le morceau en cours était
perdu et un lot s'arrêtait sans trace).

Le contrat, en trois pièces :
  · les workers démarrent via `run_worker()` (Phase F5 : corps sync sur un
    thread daemon ENREGISTRÉ, représenté par une coroutine de la boucle unique)
    ou via `start_worker()` (primitive daemon nue, pour le travail de fond
    purement sync sans lien avec la boucle : export SVG, santé des sources…) ;
  · les boucles par-morceau testent `stop_requested()` ENTRE deux unités de
    travail — jamais au milieu d'une écriture ;
  · `_on_closing` appelle `shutdown_workers()` : drapeau levé, join des threads
    (le morceau en cours finit et l'étape sauve), PUIS annulation des tasks de
    la boucle pour ceux qui attendent encore une page, et un second join qui
    leur laisse le temps de sauver — le tout dans un budget global ; les threads
    réellement bloqués sont abandonnés au processus.
"""

import asyncio
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future

from src.concurrency import async_loop
from src.utils.logger import get_logger

logger = get_logger(__name__)

_stop_event = threading.Event()
_workers: list[threading.Thread] = []
_lock = threading.Lock()

#: Part du budget de fermeture gardée pour l'annulation et la sauvegarde qui suit.
_RESERVE_ANNULATION = 3.0


def _register_daemon(target, name: str) -> threading.Thread:
    """Démarre `target` dans un thread daemon ENREGISTRÉ (joint à la fermeture)."""
    thread = threading.Thread(target=target, name=name, daemon=True)
    with _lock:
        _workers[:] = [w for w in _workers if w.is_alive()]  # purge des terminés
        _workers.append(thread)
    thread.start()
    return thread


def _worker_label(target, name: str | None) -> str:
    return name or f"worker:{getattr(target, '__name__', 'anonyme')}"


def start_worker(target, name: str | None = None) -> threading.Thread:
    """Lance `target` dans un thread daemon ENREGISTRÉ (joint à la fermeture).

    Primitive de bas niveau, réservée au travail de fond purement sync qui ne
    touche PAS la boucle asyncio (génération SVG, fenêtres d'état…). Les flux
    qui pilotent scrapers/API/DB passent par `run_worker` (Phase F5).
    """
    return _register_daemon(target, _worker_label(target, name))


def run_worker(target, name: str | None = None) -> Future:
    """Phase F5 — entrée unifiée des flux de fond sous la boucle unique.

    `target` (sync) s'exécute sur un thread daemon ENREGISTRÉ (joint à la
    fermeture avec le budget de `shutdown_workers`, comme `start_worker`) ;
    une coroutine soumise à LA boucle applicative le représente (coordination
    d'arrêt : `async_loop.shutdown` annule la coroutine, le corps s'arrête au
    prochain `stop_requested()`). Le corps tourne HORS boucle → il peut appeler
    `async_loop.run_sync` (crawls F4) et les ponts sync sans deadlock.

    Renvoie le `concurrent.futures.Future` de la coroutine (fire-and-forget :
    le corps gère ses propres erreurs et restaure l'UI via `root.after`).
    """
    async_loop.start()
    label = _worker_label(target, name)

    def _runner(fut: Future) -> None:
        if not fut.set_running_or_notify_cancel():
            return  # annulé avant démarrage
        try:
            fut.set_result(target())
        except BaseException as exc:  # noqa: BLE001 — remonté via wrap_future
            fut.set_exception(exc)

    async def _coro():
        fut: Future = Future()
        _register_daemon(lambda: _runner(fut), label)
        return await asyncio.wrap_future(fut)

    return async_loop.submit(_coro())


def stop_requested() -> bool:
    """À tester entre deux unités de travail (jamais au milieu d'un save)."""
    return _stop_event.is_set()


def request_stop() -> None:
    """Lève le drapeau SANS joindre : les boucles s'arrêtent au prochain
    `stop_requested()`. C'est le geste d'un Ctrl-C en CLI — le join et
    l'annulation de la boucle viennent ensuite, par `shutdown_workers`."""
    _stop_event.set()


def _joindre(
    workers: list[threading.Thread], fin: float, entre_temps: Callable[[], None] | None
) -> list[threading.Thread]:
    """Attend `workers` jusqu'à l'instant `fin` ; rend ceux qui vivent encore."""
    vivants = [w for w in workers if w.is_alive()]
    while vivants and (reste := fin - time.monotonic()) > 0:
        if entre_temps is not None:
            entre_temps()
            reste = min(reste, 0.02)
        vivants[0].join(timeout=reste)
        vivants = [w for w in vivants if w.is_alive()]
    return vivants


def shutdown_workers(
    total_timeout: float = 8.0, entre_temps: Callable[[], None] | None = None
) -> list[str]:
    """Lève le drapeau d'arrêt puis attend la fin des workers enregistrés.

    Les workers D'ABORD, la boucle ensuite (revue du 2026-12-22, G5) : l'inverse
    annulait la page en vol, l'exception remontait sans passer par la sauvegarde
    finale et jusqu'à dix minutes de crédits lus étaient perdues.

    Args:
        entre_temps: appelé souvent pendant l'attente, sur le fil appelant (la
            fenêtre Tk y sert les `root.after` des workers, qui bloqueraient).

    Returns:
        Noms des threads encore vivants après épuisement du budget (ils seront
        tués par la fin du processus, comme l'ancien comportement daemon).
    """
    _stop_event.set()
    deadline = time.monotonic() + total_timeout
    with _lock:
        workers = [w for w in _workers if w.is_alive()]
    if workers:
        logger.info(f"⏳ Fermeture : attente de {len(workers)} worker(s) en cours…")
    reserve = min(_RESERVE_ANNULATION, total_timeout / 3)
    vivants = _joindre(workers, deadline - reserve, entre_temps)
    # Qui reste attend une page : l'annulation le rend à sa boucle, qui voit le
    # drapeau et sauve. Avant de fermer les ressources que les tasks utilisent
    # (garde-fou Phase F) ; no-op immédiat si la boucle n'a jamais démarré.
    async_loop.shutdown(timeout=max(0.1, deadline - time.monotonic() - reserve / 2))
    survivors = [w.name for w in _joindre(vivants, deadline, entre_temps)]
    if survivors:
        logger.warning(
            f"⚠️ Workers toujours actifs après {total_timeout}s : {survivors} — abandonnés"
        )
    elif workers:
        logger.info("✅ Tous les workers se sont arrêtés proprement")
    return survivors


def reset() -> None:
    """Ré-arme le drapeau d'arrêt et vide le registre (utilisé par les tests)."""
    _stop_event.clear()
    with _lock:
        _workers.clear()
