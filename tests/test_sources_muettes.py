"""Une source appelée N fois sans une seule réponse rend l'étape incomplète
(2026-12-15 : la recherche d'ID Spotify muette une semaine, runs « ok »)."""

from collections import Counter
from types import SimpleNamespace

import pytest

from src.models import Artist
from src.observability import source_usage as su
from src.observability.issues import IssueKind
from src.observability.muettes import APPELS_MIN, sources_muettes
from src.services import cycle, identite
from src.services.runtime import Bilan, Hooks, Runtime

RECHERCHE = "recherche d'ID"


@pytest.fixture(autouse=True)
def _propre():
    su.reset()
    su.set_sink(None)
    yield
    su.reset()


def _comptes(**issues):
    return {("songbpm", ""): Counter({IssueKind[k.upper()]: n for k, n in issues.items()})}


class TestJuge:
    def test_que_des_echecs(self):
        (m,) = sources_muettes(_comptes(parse=8, timeout=2, skipped=40))
        assert (m.source_key, m.n) == ("songbpm", 10)
        assert m.libelle("SongBPM") == "SongBPM — 10 appels, aucune réponse (parse ×8, timeout ×2)"

    @pytest.mark.parametrize("reponse", ["ok", "absent"])
    def test_une_seule_reponse_suffit(self, reponse):
        """« Pas trouvé » est une réponse."""
        assert sources_muettes(_comptes(parse=200, **{reponse: 1})) == []

    def test_trop_peu_d_appels_ne_prouve_rien(self):
        assert sources_muettes(_comptes(parse=APPELS_MIN - 1)) == []

    def test_sans_signal_ni_appel_evite_ne_sont_des_echecs(self):
        """The Graduates, 2026-12-15 : 18 sans signal et un 404 chez Discogs."""
        assert sources_muettes(_comptes(indeterminate=18, skipped=50, crash=1)) == []


class TestDeuxNiveaux:
    def test_une_panne_eparpillee_se_voit_au_total_de_la_source(self):
        comptes = {
            ("deezer", "album"): Counter({IssueKind.TIMEOUT: 6}),
            ("deezer", "piste"): Counter({IssueKind.TIMEOUT: 6}),
        }
        (m,) = sources_muettes(comptes)
        assert (m.voie, m.n, m.a_l_essai) == ("", 12, False)

    def test_une_source_muette_par_une_seule_voie_la_nomme_une_fois(self):
        comptes = {
            ("deezer", "album"): Counter({IssueKind.TIMEOUT: 12}),
            ("deezer", "piste"): Counter({IssueKind.SKIPPED: 3}),
        }
        (m,) = sources_muettes(comptes)
        assert (m.voie, m.a_l_essai) == ("album", False)

    @pytest.mark.parametrize(
        ("source", "voie", "essai"),
        [
            ("deezer", "artiste", True),
            ("deezer", "album", False),
            ("spotify_embed", RECHERCHE, False),
        ],
    )
    def test_une_voie_neuve_est_a_l_essai(self, source, voie, essai):
        comptes = {
            (source, voie): Counter({IssueKind.PARSE: 12}),
            (source, "autre"): Counter({IssueKind.OK: 5}),
        }
        (m,) = sources_muettes(comptes)
        assert (m.voie, m.a_l_essai) == (voie, essai)

    def test_des_appels_hors_observation_n_accusent_aucun_usage(self):
        comptes = {
            ("genius_api", ""): Counter({IssueKind.TIMEOUT: 12}),
            ("genius_api", "album"): Counter({IssueKind.OK: 1}),
        }
        assert sources_muettes(comptes) == []


def _etape(monkeypatch, appels, bilan=None):
    def service(*a, **k):
        appels()
        return bilan or identite.BilanIdentite()

    monkeypatch.setattr(identite, "run", service)
    art = Artist(name="Pop Smoke", genius_id=1)
    art.id = 7
    rt = Runtime(
        data_manager=SimpleNamespace(),
        genius_api=None,
        data_enricher=None,
        deleted=None,
        disabled=None,
    )
    return cycle.executer_etape(rt, art, "identite", cycle.OptionsCycle(), Hooks())


def _recherche_muette():
    for _ in range(APPELS_MIN):
        with su.observe("spotify_embed", voie=RECHERCHE) as obs:
            obs.parse_error("pages rendues sans lien de piste lisible")


class TestEtape:
    def test_la_recherche_muette_se_voit_malgre_les_pages_qui_repondent(self, monkeypatch):
        """Le cas réel : `/embed/` répondait sous la même clé de source."""

        def appels():
            for _ in range(5):
                with su.observe("spotify_embed") as obs:
                    obs.ok()
            _recherche_muette()

        b = _etape(monkeypatch, appels)
        assert not b.complete
        assert RECHERCHE in b.motif and f"{APPELS_MIN} appels" in b.motif

    def test_une_voie_a_l_essai_se_dit_sans_rendre_l_etape_incomplete(self, monkeypatch, caplog):
        def appels():
            with su.observe("deezer", voie="album") as obs:
                obs.ok()
            for _ in range(APPELS_MIN):
                with su.observe("deezer", voie="artiste") as obs:
                    obs.parse_error("x")

        assert _etape(monkeypatch, appels).complete
        assert "🔇 Source muette (à l'essai" in caplog.text

    def test_le_motif_deja_pose_reste(self, monkeypatch):
        bilan = identite.BilanIdentite()
        bilan.interrompu("MusicBrainz en panne")
        b = _etape(monkeypatch, _recherche_muette, bilan)
        assert b.motif.startswith("MusicBrainz en panne ; source muette : ")

    def test_une_etape_saine_reste_complete(self, monkeypatch):
        def appels():
            _recherche_muette()
            with su.observe("spotify_embed", voie=RECHERCHE) as obs:
                obs.absent("aucun candidat")

        assert _etape(monkeypatch, appels).complete

    def test_le_compte_survit_au_vidage_du_tampon_et_repart_a_chaque_etape(self, monkeypatch):
        def appels():
            for _ in range(2):
                with su.observe("spotify_embed", voie=RECHERCHE) as obs:
                    obs.parse_error("x")
                su.flush()

        for _ in range(APPELS_MIN):
            assert _etape(monkeypatch, appels).complete

    def test_la_recherche_d_id_declare_sa_voie(self, tmp_path, monkeypatch):
        """Sans elle, les pages `/embed/` cacheraient de nouveau la panne."""
        import asyncio

        from src.observability.issues import SansReponse
        from src.scrapers.spotify_id_scraper_async import SpotifyIDScraperAsync

        scraper = SpotifyIDScraperAsync(cache_file=str(tmp_path / "c.json"))

        async def rien(obs, *a):
            obs.parse_error("pages rendues sans lien de piste lisible")

        monkeypatch.setattr(scraper, "_get_spotify_id_async_body", rien)
        with su.run_scope("identite") as scope, pytest.raises(SansReponse):
            asyncio.run(scraper.get_spotify_id_async("Pop Smoke", "Dior"))
        assert list(scope.comptes) == [("spotify_embed", RECHERCHE)]


def test_signaler_garde_ou_pose_le_motif():
    b = Bilan(motif="rien à traiter")
    b.signaler("x")
    assert (b.complete, b.motif) == (False, "x")
