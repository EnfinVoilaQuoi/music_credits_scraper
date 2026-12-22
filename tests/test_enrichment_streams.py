"""Tests du StreamsProvider (src/enrichment/providers/streams) — sans réseau.

Vérifie la délégation aux updaters, le PARTAGE du client YTM entre streams et
vues vidéo (créé lazy une seule fois), et le close() défensif.
"""

import src.api.ytmusic_api as ytmapi_mod
import src.utils.update_kworb as kworb_mod
import src.utils.update_video_views as vv_mod
import src.utils.update_ytmusic as ytm_mod
from src.enrichment.providers.streams import StreamsProvider
from src.utils import relecture_compteurs


def test_fetch_spotify_delegue_avec_le_client_kworb(monkeypatch):
    seen = {}

    def fake(artist, dm, scraper=None, relire_compteur=None):
        seen.update(scraper=scraper, relire=relire_compteur)
        return {"matched": 1}

    monkeypatch.setattr(kworb_mod, "update_kworb_streams", fake)
    kworb = object()
    provider = StreamsProvider(kworb=kworb)
    assert provider.fetch_spotify("A", "DM") == {"matched": 1}
    assert seen["scraper"] is kworb  # client injecté transmis, pas de création
    # Un vrai run relit un compteur périmé avant d'écarter une ligne Kworb.
    assert seen["relire"] is relecture_compteurs.relire_compteur


def test_fetch_ytm_delegue_avec_le_client_ytm(monkeypatch):
    seen = {}
    monkeypatch.setattr(
        ytm_mod,
        "update_ytmusic_streams",
        lambda a, d, api=None, track_ids=None, should_stop=None: seen.update(api=api, ids=track_ids)
        or {"matched": 2},
    )
    ytm = object()
    provider = StreamsProvider(ytm=ytm)
    assert provider.fetch_ytm("A", "DM") == {"matched": 2}
    assert seen["api"] is ytm
    assert seen["ids"] is None  # aucune sélection = toute la discographie


def test_client_ytm_cree_lazy_une_seule_fois_et_partage(monkeypatch):
    """Streams YTM et vues vidéo partagent LE MÊME YTMusicAPI (créé une fois)."""
    count = {"n": 0}

    class FakeYTM:
        def __init__(self):
            count["n"] += 1

    monkeypatch.setattr(ytmapi_mod, "YTMusicAPI", FakeYTM)
    captured = []
    monkeypatch.setattr(
        ytm_mod,
        "update_ytmusic_streams",
        lambda a, d, api=None, track_ids=None, should_stop=None: captured.append(api) or {},
    )
    monkeypatch.setattr(
        vv_mod,
        "update_video_views",
        lambda a, t, d, api=None, track_ids=None: captured.append(api) or {},
    )

    provider = StreamsProvider()  # ytm non injecté → lazy
    provider.fetch_ytm("A", "DM")
    provider.fetch_video_views("A", [], "DM")

    assert count["n"] == 1  # une seule instanciation YTMusicAPI
    assert captured[0] is captured[1]  # même instance partagée
    assert isinstance(captured[0], FakeYTM)


def test_close_ferme_les_clients_qui_l_exposent():
    closed = {"k": False}

    class _Closable:
        def close(self):
            closed["k"] = True

    provider = StreamsProvider(kworb=_Closable(), ytm=object())  # ytm sans close()
    provider.close()  # ne lève pas malgré le client sans close()
    assert closed["k"] is True


class _ClientFermable:
    def __init__(self, casse=False):
        self.ferme = False
        self._casse = casse

    def close(self):
        if self._casse:
            raise RuntimeError("fermeture impossible")
        self.ferme = True


def test_close_ferme_aussi_le_scraper_spotify_web():
    """Le 3ᵉ client (pages Spotify) est arrivé après le test ci-dessus : lui
    aussi doit être fermé — c'est un navigateur, pas une session HTTP."""
    kworb, ytm, spotify = _ClientFermable(), _ClientFermable(), _ClientFermable()
    StreamsProvider(kworb=kworb, ytm=ytm, spotify_web=spotify).close()
    assert (kworb.ferme, ytm.ferme, spotify.ferme) == (True, True, True)


def test_close_tolere_un_client_sans_close_ou_qui_leve():
    """Fermeture best-effort : les clients sont arbitraires (scraper, API, stub
    de test). Une fermeture qui lève ne doit pas empêcher les suivantes."""
    sain = _ClientFermable()
    provider = StreamsProvider(kworb=_ClientFermable(casse=True), ytm=object(), spotify_web=sain)
    provider.close()
    assert sain.ferme is True
