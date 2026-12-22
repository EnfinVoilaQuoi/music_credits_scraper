"""Fermer l'app pendant un run ne perd pas le travail lu (revue 2026-12-22, G5).

La boucle asyncio était annulée AVANT d'attendre les workers : la page en vol
levait, l'exception sautait la sauvegarde finale. Et la lecture des pages Genius
ne testait jamais l'arrêt : elle continuait sur les pages suivantes.
"""

import asyncio
import contextlib
import threading
import time
from types import SimpleNamespace

import pytest

from src.concurrency import async_loop, lifecycle
from src.models import Artist, Track
from src.scrapers.genius_scraper_v3 import GeniusScraperV3


@pytest.fixture(autouse=True)
def _cycle_neuf():
    lifecycle.reset()
    yield
    async_loop.shutdown(timeout=2.0)
    lifecycle.reset()


def _worker(duree_page: float, journal: list, parti: threading.Event):
    async def page():
        parti.set()
        await asyncio.sleep(duree_page)
        journal.append("page lue")

    def corps():
        for _ in range(50):
            if lifecycle.stop_requested():
                break
            try:
                async_loop.run_sync(page())
            except Exception:  # noqa: BLE001 — la boucle de lot résiliente
                journal.append("page annulée")
        journal.append("sauvé")

    return corps


class TestOrdreDeFermeture:
    def test_la_page_en_vol_finit_puis_le_run_sauve(self):
        journal, parti = [], threading.Event()
        lifecycle.run_worker(_worker(0.3, journal, parti), name="credits")
        assert parti.wait(2)

        assert lifecycle.shutdown_workers(total_timeout=4.0) == []
        assert journal == ["page lue", "sauvé"]

    def test_une_page_trop_longue_est_annulee_et_le_run_sauve_quand_meme(self):
        journal, parti = [], threading.Event()
        lifecycle.run_worker(_worker(60, journal, parti), name="credits")
        assert parti.wait(2)

        debut = time.monotonic()
        assert lifecycle.shutdown_workers(total_timeout=1.5) == []
        assert time.monotonic() - debut < 3
        assert journal == ["page annulée", "sauvé"]

    def test_l_attente_sert_les_appels_des_workers(self):
        """Un worker Tk attend que le fil principal serve son `root.after`."""
        servi, fini = threading.Event(), []
        lifecycle.start_worker(lambda: (servi.wait(5), fini.append(1)), name="tk")

        assert lifecycle.shutdown_workers(total_timeout=3.0, entre_temps=servi.set) == []
        assert fini == [1]


def test_la_fenetre_tk_sert_un_after_venu_d_un_worker():
    tk = pytest.importorskip("tkinter")
    from src.gui.main_window import MainWindow

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("pas d'affichage")
    root.withdraw()
    fini, minuteries, survivants = [], [], []

    def worker():
        root.after(0, lambda: minuteries.append(1))
        fini.append(1)

    def fermer():
        lifecycle.start_worker(worker, name="tk")
        fenetre = SimpleNamespace(root=root)
        survivants.extend(
            lifecycle.shutdown_workers(
                total_timeout=3.0, entre_temps=lambda: MainWindow._servir_les_workers(fenetre)
            )
        )
        # L'appel est servi, la minuterie n'est pas déroulée : aucune fenêtre
        # de bilan ne s'ouvre pendant la fermeture.
        survivants.extend(minuteries)
        root.quit()

    root.after(10, fermer)
    try:
        root.mainloop()
    finally:
        with contextlib.suppress(tk.TclError):
            root.destroy()
    assert fini == [1] and survivants == []


class TestArretEntreDeuxPages:
    @pytest.fixture
    def scraper(self):
        s = GeniusScraperV3.__new__(GeniusScraperV3)
        s.derniers_ecarts_api, s.derniere_page_introuvable = None, False
        return s

    def _fiches(self):
        a = Artist(name="Isha")
        return [Track(id=i, title=f"T{i}", artist=a, genius_url="u") for i in (1, 2, 3)]

    def test_credits(self, scraper, monkeypatch):
        lues = []
        monkeypatch.setattr(scraper, "scrape_track_credits", lambda t: lues.append(t.id))
        res = scraper.scrape_multiple_tracks(self._fiches(), should_stop=lambda: len(lues) >= 1)
        assert lues == [1]
        assert res["success"] + res["failed"] == 1  # les autres : ni échec ni constat

    def test_paroles(self, scraper, monkeypatch):
        lues = []
        monkeypatch.setattr(scraper, "scrape_track_lyrics", lambda t: lues.append(t.id) or "la la")
        res = scraper.scrape_lyrics_batch(self._fiches(), should_stop=lambda: len(lues) >= 1)
        assert lues == [1] and res["failed"] == 0
