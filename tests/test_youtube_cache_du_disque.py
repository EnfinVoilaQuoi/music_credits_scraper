"""Le cache de recherche YouTube ne mêle pas les « Intro » de deux disques (E12)."""

import pytest

from src.youtube import youtube_searcher as ys


@pytest.fixture
def chercheur(tmp_path, monkeypatch):
    monkeypatch.setattr(ys, "DATA_DIR", tmp_path)
    c = ys.YouTubeSearcher.__new__(ys.YouTubeSearcher)
    c.cache_db = tmp_path / "youtube_cache.db"
    c._init_cache()
    c.ytmusic_available = True
    c.appels = []

    def chercher(artist, title, max_results, album=None, artistes_connus=()):
        c.appels.append(album)
        return [{"video_id": f"v{len(c.appels)}", "relevance_score": 1.0, "url": "u"}]

    c._search_with_ytmusic = chercher
    return c


def test_deux_disques_deux_intros(chercheur):
    a = chercheur.search_track("Ana", "Intro", album="Jour")
    b = chercheur.search_track("Ana", "Intro", album="Nuit")
    assert a[0]["video_id"] != b[0]["video_id"]
    assert chercheur.search_track("Ana", "Intro", album="Jour") == a
    assert chercheur.appels == ["Jour", "Nuit"]


def test_un_titre_propre_garde_sa_cle():
    """Les recherches déjà en cache restent valables."""
    assert ys.cache_key("Ana", "Aube", "Jour") == ys.cache_key("Ana", "Aube")
    assert ys.cache_key("Ana", "Intro (0.9)", "0.9") != ys.cache_key("Ana", "Intro (0.9)")


def test_rejeter_oublie_l_entree_du_disque(chercheur):
    chercheur.search_track("Ana", "Intro", album="Jour")
    assert chercheur.forget("Ana", "Intro", "Jour")
    chercheur.search_track("Ana", "Intro", album="Jour")
    assert len(chercheur.appels) == 2


def test_des_liens_de_repli_ne_se_gardent_pas(chercheur):
    chercheur.ytmusic_available = False
    assert chercheur.search_track("Ana", "Aube")[0]["is_search_url"]
    chercheur.ytmusic_available = True
    assert chercheur.search_track("Ana", "Aube")[0]["video_id"] == "v1"
