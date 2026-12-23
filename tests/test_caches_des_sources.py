"""Les caches des sources vivent sous `data/`, que les lots partagent (2026-12-23).

À la racine du code, chaque worktree figé d'un lot repartait de caches vides, et
les perdait à son retrait ; la version async du scraper Spotify écrivait, elle,
dans le dossier COURANT.
"""

import json
import re
from pathlib import Path

import pytest

from src import config
from src.api import getsongbpm_api, reccobeats_api
from src.scrapers import spotify_id_scraper_v2
from src.scrapers.spotify_id_scraper_async import SpotifyIDScraperAsync
from src.utils import fichiers_json


def test_les_caches_sont_sous_data():
    assert config.CACHES_DIR.parent == config.DATA_DIR


@pytest.mark.parametrize(
    ("module", "fabrique", "nom"),
    [
        (reccobeats_api, reccobeats_api.ReccoBeatsIntegratedClient, "reccobeats_cache.json"),
        (
            getsongbpm_api,
            lambda: getsongbpm_api.GetSongBPMFetcher(api_key="k"),
            "getsongbpm_cache.json",
        ),
        (
            spotify_id_scraper_v2,
            spotify_id_scraper_v2.SpotifyIDScraper,
            "spotify_ids_cache.json",
        ),
        (spotify_id_scraper_v2, SpotifyIDScraperAsync, "spotify_ids_cache.json"),
    ],
)
def test_chaque_client_prend_le_dossier_commun(module, fabrique, nom, tmp_path, monkeypatch):
    monkeypatch.setattr(module, "CACHES_DIR", tmp_path)
    assert Path(fabrique().cache_file) == tmp_path / nom


def test_aucun_cache_a_la_racine_du_code():
    src = Path(__file__).parents[1] / "src"
    fautifs = [
        str(f.relative_to(src))
        for f in src.rglob("*.py")
        if re.search(r"BASE_DIR\s*/\s*[\"'][^\"']*cache", f.read_text(encoding="utf-8"))
    ]
    assert not fautifs, f"Cache à la racine du code (config.CACHES_DIR) : {fautifs}"


@pytest.mark.parametrize(
    "fabrique",
    [
        lambda f: reccobeats_api.ReccoBeatsIntegratedClient(cache_file=f),
        lambda f: getsongbpm_api.GetSongBPMFetcher(api_key="k", cache_file=f),
    ],
    ids=["reccobeats", "getsongbpm"],
)
class TestEcritureEspacee:
    """Le fichier entier se réécrivait à chaque morceau (E11, revue du 2026-12-22)."""

    @pytest.fixture
    def horloge(self, monkeypatch):
        temps = [1000.0]
        monkeypatch.setattr(fichiers_json.time, "monotonic", lambda: temps[0])
        return temps

    def _garder(self, client, cle):
        client.cache[cle] = {"bpm": 90}
        client._save_cache()

    def test_au_plus_une_ecriture_par_delai(self, fabrique, tmp_path, horloge):
        fichier = tmp_path / "c.json"
        client = fabrique(str(fichier))
        for cle in ("a", "b", "c"):
            self._garder(client, cle)
        assert set(json.loads(fichier.read_text(encoding="utf-8"))) == {"a"}
        horloge[0] += fichiers_json.DELAI_ECRITURE_CACHE_S
        self._garder(client, "d")
        assert set(json.loads(fichier.read_text(encoding="utf-8"))) == {"a", "b", "c", "d"}

    def test_la_fermeture_ecrit_le_reste(self, fabrique, tmp_path, horloge):
        fichier = tmp_path / "c.json"
        client = fabrique(str(fichier))
        self._garder(client, "a")
        self._garder(client, "b")
        client.close()
        assert set(fabrique(str(fichier)).cache) == {"a", "b"}

    def test_un_client_qui_n_a_rien_appris_n_ecrit_pas(self, fabrique, tmp_path):
        fichier = tmp_path / "c.json"
        fabrique(str(fichier)).close()
        assert not fichier.exists()
