"""Service streams — ce que le worker ne faisait pas : filtrer les désactivés
(seule fenêtre à les ignorer avant 2026-09-14) et refuser de choisir pour
l'utilisateur sur les rapprochements Kworb incertains (hook headless)."""

from types import SimpleNamespace

from src.models import Artist, Track
from src.services import streams
from src.services.runtime import Hooks, Runtime


def _rt(desactives):
    return Runtime(
        data_manager=None,
        genius_api=None,
        data_enricher=None,
        deleted=None,
        disabled=SimpleNamespace(load_disabled_tracks=lambda nom: set(desactives)),
    )


def _artist():
    a = Artist(name="A")
    a.tracks = []
    for i in (1, 2, 3):
        t = Track(title=f"T{i}", artist=a)
        t.id = i
        a.tracks.append(t)
    return a


class TestTrackIdsActifs:
    def test_sans_desactive_ni_restriction_reste_none(self):
        assert streams.track_ids_actifs(_rt(set()), _artist(), None) is None

    def test_restriction_expurgee_des_desactives(self):
        assert streams.track_ids_actifs(_rt({2}), _artist(), [1, 2, 3]) == frozenset({1, 3})

    def test_desactives_sans_restriction_donne_les_actifs(self):
        assert streams.track_ids_actifs(_rt({3}), _artist(), None) == frozenset({1, 2})

    def test_inclure_les_desactives_ne_filtre_rien(self):
        """Option de run « Titres désactivés » (2026-11-22)."""
        rt = _rt({2, 3})
        assert streams.track_ids_actifs(rt, _artist(), None, inclure_desactives=True) is None
        assert streams.track_ids_actifs(
            rt, _artist(), [1, 2], inclure_desactives=True
        ) == frozenset({1, 2})


class _Provider:
    def __init__(self, spotify):
        self.spotify = spotify
        self.ferme = False

    def fetch_spotify(self, artist, dm):
        return self.spotify

    def fetch_spotify_web(self, *a, **k):
        return {"pages": 1}

    def fetch_ytm(self, *a, **k):
        return {"matched": 0}

    def fetch_video_views(self, *a, **k):
        return {"updated": 0}

    def close(self):
        self.ferme = True


class TestHookKworb:
    def test_headless_liste_sans_appliquer(self, caplog):
        p = _Provider({"matched": 1, "suggestions": [{"kworb_title": "Matrix"}]})
        dm = SimpleNamespace(get_artist_tracks=lambda aid: [])
        rt = Runtime(
            data_manager=dm, genius_api=None, data_enricher=None, deleted=None, disabled=None
        )
        a = _artist()
        a.id = 1
        bilan = streams.run(rt, a, streams.OptionsStreams(spotify_web=False), Hooks(), provider=p)
        assert bilan.complete and p.ferme
        assert "NON appliqué" in caplog.text

    def test_hook_gui_recoit_suggestions_et_date(self):
        vus = []
        p = _Provider({"matched": 1, "suggestions": ["s"], "kworb_updated": "2026-09-14"})
        dm = SimpleNamespace(get_artist_tracks=lambda aid: [])
        rt = Runtime(
            data_manager=dm, genius_api=None, data_enricher=None, deleted=None, disabled=None
        )
        a = _artist()
        a.id = 1
        streams.run(
            rt,
            a,
            streams.OptionsStreams(spotify_web=False, ytm=False),
            Hooks(confirmer_kworb=lambda s, d: vus.append((s, d))),
            provider=p,
        )
        assert vus == [(["s"], "2026-09-14")]


class TestFichesNommees:
    """`--fiches` descend jusqu'au crawl Spotify ; `track_ids` (aussi l'ensemble
    des actifs d'un artiste à pages désactivées) n'y descend jamais."""

    def _lancer(self, options):
        recu = {}
        p = _Provider({"matched": 0})
        p.fetch_spotify_web = lambda artist, dm, **kw: recu.update(kw) or {"pages": 1}
        rt = Runtime(
            data_manager=None, genius_api=None, data_enricher=None, deleted=None, disabled=None
        )
        streams.run(rt, _artist(), options, Hooks(), provider=p)
        return recu

    def test_les_fiches_nommees_arrivent_au_crawl(self):
        recu = self._lancer(streams.OptionsStreams(kworb=False, ytm=False, fiches=frozenset({2})))
        assert recu["fiches"] == frozenset({2})

    def test_track_ids_seul_ne_restreint_pas_le_crawl(self):
        recu = self._lancer(
            streams.OptionsStreams(kworb=False, ytm=False, track_ids=frozenset({1, 2}))
        )
        assert "fiches" not in recu

    def test_le_cli_nomme_les_fiches(self):
        from src import cli

        a = SimpleNamespace(
            kworb=True,
            spotify_web=True,
            spotify_full=True,
            ytm_streams=True,
            ytm_channel="",
            fiches="20658",
        )
        assert cli.options_streams(a).fiches == frozenset({20658})
        a.fiches = None
        assert cli.options_streams(a).fiches is None


class TestCanalYtmIntrouvable:
    def test_signale_au_bilan(self):
        """« Aucun canal lisible » n'est pas « zéro stream » : un bilan propre
        cachait Lucio Bukowski et Népal, restés à 0 run après run."""
        p = _Provider({"matched": 0})
        p.fetch_ytm = lambda *a, **k: {"canal_introuvable": {"channel_id": "UCx"}}
        dm = SimpleNamespace(get_artist_tracks=lambda aid: [])
        rt = Runtime(
            data_manager=dm, genius_api=None, data_enricher=None, deleted=None, disabled=None
        )
        a = _artist()
        a.id = 1
        bilan = streams.run(
            rt, a, streams.OptionsStreams(kworb=False, spotify_web=False), Hooks(), provider=p
        )
        assert bilan.erreurs == ["YouTube Music : aucun canal lisible"]


class TestTotauxDAlbumYtm:
    """Les actifs d'un artiste à page désactivée ne sont pas une sélection (E2)."""

    def _lancer(self, monkeypatch, options):
        recu, marques = {}, []
        p = _Provider({"matched": 0})
        p.fetch_ytm = lambda *a, **k: recu.update(k) or {"identity": {"status": "ok"}}
        monkeypatch.setattr("src.services.regles.marquer", lambda dm, nom, cle: marques.append(cle))
        dm = SimpleNamespace(get_artist_tracks=lambda aid: [])
        rt = Runtime(
            data_manager=dm, genius_api=None, data_enricher=None, deleted=None, disabled=None
        )
        a = _artist()
        a.id = 1
        streams.run(rt, a, options, Hooks(), provider=p)
        return recu["totaux_d_album"], marques

    def test_artiste_entier_actifs_et_selection(self, monkeypatch):
        o = {"kworb": False, "spotify_web": False, "spotify_full": False}
        actifs = frozenset({1, 2})
        entier = (True, ["recherche_youtube"])
        assert self._lancer(monkeypatch, streams.OptionsStreams(**o)) == entier
        assert (
            self._lancer(
                monkeypatch, streams.OptionsStreams(**o, track_ids=actifs, tous_les_actifs=True)
            )
            == entier
        )
        assert self._lancer(monkeypatch, streams.OptionsStreams(**o, track_ids=actifs)) == (
            False,
            [],
        )


class TestPlafondSpotify:
    def _bilan(self, resultat):
        p = _Provider({"matched": 0})
        p.fetch_spotify_web = lambda *a, **k: resultat
        ytm = []
        p.fetch_ytm = lambda *a, **k: ytm.append(1) or {"matched": 0}
        dm = SimpleNamespace(get_artist_tracks=lambda aid: [])
        rt = Runtime(
            data_manager=dm, genius_api=None, data_enricher=None, deleted=None, disabled=None
        )
        a = _artist()
        a.id = 1
        options = streams.OptionsStreams(kworb=False)
        return streams.run(rt, a, options, Hooks(), provider=p), ytm, options

    def test_le_reste_rend_l_etape_incomplete_sans_sauter_ytm(self):
        bilan, ytm, options = self._bilan({"non_lus": 676, "albums_reportes": 3})
        assert not bilan.complete and "676 morceau(x) non lu(s)" in bilan.motif
        assert ytm == [1]
        assert "676" in streams.resume(bilan, options)

    def test_tout_lu_l_etape_est_complete(self):
        assert self._bilan({"non_lus": 0, "albums_reportes": 0})[0].complete


class TestArretPendantYtm:
    def test_l_arret_en_route_rend_le_bilan_incomplet(self):
        """2026-12-06 : YouTube Music s'arrête en route ; le run ne se dit pas complet."""
        vu = {}
        p = _Provider({"matched": 0})

        def fetch_ytm(*a, stop_requested=None, **k):
            vu["stop"] = stop_requested
            return {"interrompu": True}

        p.fetch_ytm = fetch_ytm
        dm = SimpleNamespace(get_artist_tracks=lambda aid: [])
        rt = Runtime(
            data_manager=dm, genius_api=None, data_enricher=None, deleted=None, disabled=None
        )
        a = _artist()
        a.id = 1
        hooks = Hooks()
        bilan = streams.run(
            rt, a, streams.OptionsStreams(kworb=False, spotify_web=False), hooks, provider=p
        )
        assert vu["stop"] == hooks.should_stop
        assert not bilan.complete and "YouTube Music" in bilan.motif


class TestSourcesEnEchec:
    """Trois sources en échec se disaient « complet » (E9, 2026-12-22)."""

    def _lancer(self, provider, hooks=None, **options):
        rt = Runtime(
            data_manager=SimpleNamespace(get_artist_tracks=lambda aid: []),
            genius_api=None,
            data_enricher=None,
            deleted=None,
            disabled=None,
        )
        a = _artist()
        a.id = 1
        return streams.run(
            rt, a, streams.OptionsStreams(**options), hooks or Hooks(), provider=provider
        )

    def test_chaque_echec_est_dit_et_les_autres_sources_tournent(self):
        def casse(*a, **k):
            raise OSError("réseau")

        p = _Provider(None)
        p.fetch_spotify = casse
        p.fetch_spotify_web = lambda *a, **k: {"aborted": "page artiste illisible"}
        p.fetch_ytm = casse
        bilan = self._lancer(p)
        assert not bilan.complete
        assert bilan.motif.count("réseau") == 2 and "page artiste illisible" in bilan.motif
        assert set(bilan.results) == {"spotify", "spotify_web", "ytm"}

    def test_sans_id_spotify_ce_n_est_pas_une_panne(self):
        p = _Provider({"error": "ID Spotify d'artiste manquant", "sans_identite": True})
        bilan = self._lancer(p)
        assert bilan.complete and "manquant" in bilan.erreurs[0]

    def test_un_arret_pendant_spotify_se_dit_sans_ytm(self):
        demande = []
        p = _Provider({"matched": 1})
        p.fetch_spotify_web = lambda *a, **k: demande.append(1) or {"pages": 1}
        hooks = Hooks(should_stop=lambda: bool(demande))
        assert "arrêt demandé" in self._lancer(p, hooks, ytm=False).motif
