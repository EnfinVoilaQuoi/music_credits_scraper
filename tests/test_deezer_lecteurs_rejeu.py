"""Les lecteurs Deezer nus (`lire_piste_http`, `lire_pistes_album_http`,
`lire_piste_isrc_http`) servent le BRUT pendant un rejeu, jamais le réseau
(2026-12-08 : l'audit appelait l'API pour de bon, 75 s du panneau de 20Syl sur 90).

Les vraies fonctions sont prises à l'import : le conftest les remplace ensuite."""

import json

import pytest

from src.persistence import brut
from src.utils.deezer_identity import lire_piste_http as _piste
from src.utils.deezer_identity import lire_piste_isrc_http as _isrc
from src.utils.deezer_identity import lire_pistes_album_http as _album

ALBUM = "https://api.deezer.com/album/7/tracks"
PAGE_2 = "https://api.deezer.com/album/7/tracks?index=100&limit=100"


@pytest.fixture
def rejeu(monkeypatch):
    """Un brut en mémoire, le rejeu actif et le réseau interdit."""
    gardees = {}

    def servir(source, url, params=None):
        assert source == "deezer"
        cle = (url, tuple(sorted((params or {}).items())))
        return gardees.get(cle)

    def reseau(*_a, **_k):
        raise AssertionError("le rejeu a appelé le réseau")

    monkeypatch.setattr(brut, "rejeu_actif", lambda: True)
    monkeypatch.setattr(brut, "servir", servir)
    monkeypatch.setattr("requests.get", reseau)

    def garder(url, corps, params=None, statut=200):
        gardees[(url, tuple(sorted((params or {}).items())))] = (
            statut,
            json.dumps(corps).encode(),
        )

    return garder


def test_les_pistes_d_un_disque_suivent_les_pages_gardees(rejeu):
    rejeu(ALBUM, {"data": [{"id": 1}, {"id": 2}], "next": PAGE_2}, {"limit": 100})
    rejeu(PAGE_2, {"data": [{"id": 3}]})
    assert [p["id"] for p in _album(7)] == [1, 2, 3]


def test_un_disque_absent_du_brut_est_illisible(rejeu):
    assert _album(8) is None


def test_la_piste_et_l_isrc_servis_par_le_brut(rejeu):
    rejeu("https://api.deezer.com/track/5", {"id": 5, "title": "X"})
    assert _piste(5)["title"] == "X"
    assert _piste(6) is None
    assert _isrc("FR1234567890") is None


def test_une_erreur_gardee_reste_une_erreur(rejeu):
    rejeu("https://api.deezer.com/track/9", {"error": {"code": 800}})
    rejeu("https://api.deezer.com/track/10", {"id": 10}, statut=404)
    assert _piste(9) is None
    assert _piste(10) is None
