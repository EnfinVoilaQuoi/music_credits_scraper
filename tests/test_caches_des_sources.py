"""Les caches des sources vivent sous `data/`, que les lots partagent (2026-12-23).

À la racine du code, chaque worktree figé d'un lot repartait de caches vides, et
les perdait à son retrait ; la version async du scraper Spotify écrivait, elle,
dans le dossier COURANT.
"""

import re
from pathlib import Path

import pytest

from src import config
from src.api import getsongbpm_api, reccobeats_api
from src.scrapers import spotify_id_scraper_v2
from src.scrapers.spotify_id_scraper_async import SpotifyIDScraperAsync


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
