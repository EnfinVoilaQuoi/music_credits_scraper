"""Une panne n'est pas une réponse, et la file fait ce qu'elle a en base : revue du
2026-12-25 (N1, N2, N3, N5, N8, R2, R3)."""

import asyncio
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
import requests
from discogs_client.exceptions import HTTPError

from src.api.genius_api import GeniusAPI
from src.observability import source_usage
from src.observability.issues import IssueKind, SansReponse
from src.persistence import brut_sauvegarde
from src.taches import client as client_file
from src.taches.modele import Etat
from tests import test_discogs_api as _discogs
from tests.test_taches_superviseur import ajouter, monde, stockage, sup  # noqa: F401

client = _discogs.client  # fixture du module voisin


@pytest.fixture(autouse=True)
def _capteur():
    source_usage.reset()
    yield
    source_usage.reset()


def _verdicts():
    return [v.issue for v in source_usage.flush()]


# ── N1 : Discogs ─────────────────────────────────────────────────────────────


class _DisqueEnPanne:
    """Un disque dont l'ouverture (chargement paresseux) rend `code`."""

    def __init__(self, code):
        self._code = code

    title = "Disque"

    @property
    def tracklist(self):
        raise HTTPError("You are making requests too quickly", self._code)


class TestDiscogsEnPanne:
    def _chercher(self, client, monkeypatch, *disques):  # noqa: F811
        monkeypatch.setattr("src.api.discogs_api.time.sleep", lambda _s: None)
        client.client = SimpleNamespace(search=lambda *_a, **_k: list(disques))
        return client.search_track("Earth", "Isha")

    @pytest.mark.parametrize("code", [429, 500])
    def test_un_disque_illisible_n_est_pas_une_absence(
        self, client, monkeypatch, code
    ):  # noqa: F811
        assert self._chercher(client, monkeypatch, _DisqueEnPanne(code)) is None
        assert IssueKind.ABSENT not in _verdicts()

    def test_un_404_reste_une_reponse(self, client, monkeypatch):  # noqa: F811
        self._chercher(client, monkeypatch, _DisqueEnPanne(404))
        assert _verdicts() == [IssueKind.ABSENT]

    def test_un_disque_en_panne_laisse_sa_chance_au_suivant(
        self, client, monkeypatch
    ):  # noqa: F811
        bon = _discogs._Release(
            tracklist=[_discogs._Piste("Earth")], artists=[SimpleNamespace(id=1, name="Isha")]
        )
        assert self._chercher(client, monkeypatch, _DisqueEnPanne(500), bon)
        assert _verdicts() == [IssueKind.OK]


# ── N2 : SongBPM ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("cartes", "issue"), [(None, "TIMEOUT"), ([], "PARSE")])
def test_songbpm_sans_carte_lisible_n_est_pas_une_absence(monkeypatch, cartes, issue):
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError

    from src.scrapers.songbpm_scraper_async import SongBPMScraperAsync

    class _Page:
        url = "https://songbpm.com/@x"

        async def wait_for_selector(self, selecteur, **_):
            if selecteur == "div.bg-card" and cartes is None:
                raise PlaywrightTimeoutError("10 s")

        async def fill(self, *_):
            pass

        press = fill

        async def content(self):
            return "<html></html>"

    scraper = SongBPMScraperAsync.__new__(SongBPMScraperAsync)
    scraper.page = _Page()
    monkeypatch.setattr(scraper, "_garder", lambda *_a: None, raising=False)

    async def resultats():
        return cartes

    monkeypatch.setattr(scraper, "_get_search_results_async", resultats)
    notees = []
    monkeypatch.setattr(source_usage, "record_attempt", lambda _s, i, **_k: notees.append(i))
    rendu = asyncio.run(
        scraper._perform_search_async("Real Love", "Future", None, reload_homepage=False)
    )
    assert rendu is None and notees == [IssueKind[issue]]


# ── N3, N5 : ReccoBeats et Genius ────────────────────────────────────────────


@pytest.mark.parametrize("methode", ["get_track_from_reccobeats_async", "get_track_by_isrc_async"])
def test_une_reponse_illisible_de_reccobeats_se_note(monkeypatch, methode):
    from src.api.reccobeats_api import ReccoBeatsIntegratedClient

    class _Http:
        async def get(self, *_a, **_k):
            return SimpleNamespace(status_code=200, json=lambda: (_ for _ in ()).throw(ValueError))

    api = ReccoBeatsIntegratedClient.__new__(ReccoBeatsIntegratedClient)
    api.recco_base_url = "https://api.reccobeats.com/v1"
    notees = []
    monkeypatch.setattr(source_usage, "note_failure", lambda s, _e, **_k: notees.append(s))
    assert asyncio.run(getattr(api, methode)(_Http(), "X")) is None
    assert notees == ["reccobeats"]


def test_un_album_genius_illisible_n_est_pas_introuvable(monkeypatch):
    """Le JSON illisible de `requests` hérite de `RequestException` : la fiche
    d'album rendait None, « 404 », écrit et jamais relu."""

    def illisible():
        raise requests.exceptions.JSONDecodeError("vide", "", 0)

    reponse = SimpleNamespace(
        status_code=200, text="", raise_for_status=lambda: None, json=illisible
    )
    api = GeniusAPI.__new__(GeniusAPI)
    monkeypatch.setattr("src.api.genius_api.requests.get", lambda *_a, **_k: reponse)
    session = SimpleNamespace(get=lambda *_a, **_k: reponse)
    api.session = api._session = session
    api.genius = SimpleNamespace(_session=session)
    with pytest.raises(SansReponse):
        api.fiche_album(12)


def test_un_5xx_genius_ne_fait_pas_tomber_la_liste():
    def en_panne(*_a, **_k):
        raise AssertionError("503")

    api = GeniusAPI.__new__(GeniusAPI)
    api.genius = SimpleNamespace(artist_songs=en_panne)
    assert api.chansons_brutes(5) is None


# ── N8 : profil Spotify d'un artiste ─────────────────────────────────────────


@pytest.mark.parametrize(
    ("noms", "attendu"),
    [
        (["Isha Koppikar", "Isha\nArtiste"], "B" * 22),
        (["Isha Koppikar", "Un Autre"], None),  # le premier lien venu était pris
    ],
)
def test_le_profil_d_un_inconnu_n_est_jamais_pris(tmp_path, monkeypatch, noms, attendu):
    from src.scrapers.spotify_id_scraper_v2 import SpotifyIDScraper

    def lien(i, nom):
        return SimpleNamespace(
            get_attribute=lambda _n: f"/artist/{'AB'[i] * 22}",
            inner_text=lambda: nom,
            query_selector=lambda _s: None,
        )

    s = SpotifyIDScraper(cache_file=str(tmp_path / "cache.json"), headless=True)
    s.page = SimpleNamespace(
        goto=lambda *_a, **_k: None,
        wait_for_selector=lambda *_a, **_k: None,
        query_selector_all=lambda _s: [lien(i, n) for i, n in enumerate(noms)],
    )
    monkeypatch.setattr(s, "_ensure_driver", lambda: None)
    monkeypatch.setattr(s, "_handle_cookies", lambda: None)
    assert s.get_artist_spotify_id("Isha") == attendu


# ── R2 : la file ─────────────────────────────────────────────────────────────


class TestPendantLeControleDesVerdicts:
    def test_une_tache_annulee_ne_part_pas(self, monde, stockage, sup):  # noqa: F811
        t = ajouter(stockage, "credits", "X", "--fiches", "1")
        sup.dep.controler = lambda *_: stockage.changer_etat(t.id, Etat.ANNULEE) and None
        sup.tour()
        assert not monde.procs and stockage.tache(t.id).etat is Etat.ANNULEE

    def test_les_fiches_ajoutees_sont_faites(self, monde, stockage, sup):  # noqa: F811
        ajouter(stockage, "credits", "X", "--fiches", "1,2")

        def completer(*_):
            args = ["credits", "X", "--fiches", "3"]
            client_file.mettre_en_file(stockage, args, ecrire=lambda _t: None)

        sup.dep.controler = completer
        sup.tour()
        (proc,) = monde.procs
        assert proc.cmd[-1] == "1,2,3"


# ── R3 : la copie du brut ────────────────────────────────────────────────────

T0 = datetime(2026, 12, 25, 5, 0, 0)


def test_un_run_qui_ecrit_ne_relance_pas_la_copie(tmp_path, monkeypatch):
    source = tmp_path / "brut.db"
    with closing(sqlite3.connect(source)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE brut (id INTEGER PRIMARY KEY, corps BLOB)")
        conn.executemany("INSERT INTO brut (corps) VALUES (?)", [(b"x" * 3000,)] * 200)
        conn.commit()
    monkeypatch.setattr(brut_sauvegarde, "_PAGES_PAR_TRANCHE", 10)
    tranches = []

    def ecrire_a_cote(ligne):
        tranches.append(ligne)
        assert len(tranches) < 100, "la copie recommence"
        with closing(sqlite3.connect(source)) as autre:
            autre.execute("INSERT INTO brut (corps) VALUES (x'00')")
            autre.commit()

    cible = brut_sauvegarde.sauvegarder(
        source, tmp_path / "copies", maintenant=T0, progres=ecrire_a_cote
    )
    with closing(sqlite3.connect(cible)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM brut").fetchone() == (200,)


def test_les_copies_interrompues_s_en_vont(tmp_path):
    source = tmp_path / "brut.db"
    with closing(sqlite3.connect(source)) as conn:
        conn.execute("CREATE TABLE brut (id INTEGER)")
    dossier = tmp_path / "copies"
    dossier.mkdir()
    vieille, neuve = (dossier / f"brut_{n}.db.part" for n in ("20261220_050000", "20261225_045900"))
    for chemin, age in ((vieille, timedelta(days=5)), (neuve, timedelta(minutes=1))):
        chemin.write_bytes(b"x")
        quand = (T0 - age).timestamp()
        os.utime(chemin, (quand, quand))
    brut_sauvegarde.sauvegarder(source, dossier, maintenant=T0)
    assert not vieille.exists() and neuve.exists()
