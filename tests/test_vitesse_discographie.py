"""Discographie : ce qui ne se refait plus pour rien (revue du 2026-12-22, D1 à D4).

`disco "Kanye West" --maj` a duré 4 h 23 : 65 min de pauses sans requête, 98 min de
pages Genius déjà lues, 55 min d'images introuvables recherchées à nouveau, 16 min
de certifs d'album recalculées à chaque lot.
"""

import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from src.services import discographie as disco
from src.services.runtime import Hooks
from tests import test_genius_feats as _feats
from tests import test_media_enricher as _tme
from tests.aide_invites import feats
from tests.test_disco_au_fil import _artiste, _sans_effets  # noqa: F401  (fixture autouse)
from tests.test_services_discographie import _DM, _runtime, _t

media_env = _tme.media_env
api = _feats.api


def _il_y_a(jours):
    return (datetime.now() - timedelta(days=jours)).isoformat(timespec="seconds")


class TestPausesDeLaListe:
    def test_aucune_pause_pour_un_morceau_de_la_page_deja_lue(self, api, monkeypatch):
        pauses = []
        monkeypatch.setattr("src.api.genius_api.time.sleep", pauses.append)
        api.genius = _feats._Client(
            [_feats._song(i, _feats.MOI, "Isha") for i in range(1, 9)]
            + [_feats._song(9, _feats.AUTRE, writer_artists=[])],
            details={9: {"writer_artists": [{"id": _feats.MOI}]}},
        )
        assert len(_feats._run(api, None)) == 8
        assert pauses == []
        assert len(_feats._run(api, None, include_secondary=True)) == 9
        assert len(pauses) == 1  # la seule requête de plus : le détail vérifié


class TestDetailDejaLu:
    @staticmethod
    def _fiche(gid, lu, sortie="2010-01-01"):
        t = _t(f"t{gid}", gid=gid, tid=gid)
        t.genius_detail_checked_at, t.release_date = lu, sortie
        return t

    def test_30_jours_pour_une_sortie_recente_180_sinon(self):
        fiches = [
            self._fiche(1, _il_y_a(100)),
            self._fiche(2, _il_y_a(200)),
            self._fiche(3, _il_y_a(20), _il_y_a(60)),
            self._fiche(4, _il_y_a(40), _il_y_a(60)),
            self._fiche(5, None),
        ]
        assert disco.details_lus_recemment(fiches) == {1, 3}
        assert disco.details_lus_recemment(fiches, a_relire={1}) == {3}

    @pytest.mark.parametrize(("maj", "lues"), [(True, ["t2", "t3"]), (False, ["t1", "t2", "t3"])])
    def test_la_maj_ne_relit_que_le_perime_le_mode_complet_relit_tout(self, maj, lues):
        """t1 lue récemment ; t2 périmée ; t3 lue récemment mais page VIDE désactivée :
        c'est sa relecture qui la ferait revenir."""
        base = [
            self._fiche(1, _il_y_a(5)),
            self._fiche(2, _il_y_a(200)),
            self._fiche(3, _il_y_a(5)),
        ]
        artiste = _artiste()
        artiste.tracks = base
        runtime = _runtime(_DM(base), [_t(f"t{i}", gid=i) for i in (1, 2, 3)])
        runtime.disabled = SimpleNamespace(
            load_motifs=lambda nom: {3: {"motif": "page_vide", "le": _il_y_a(5)}},
            reactiver=lambda *a: None,
            load_disabled_tracks=lambda nom: {3},
        )
        vues = []
        runtime.genius_api.apply_song_metadata = lambda t: vues.append(t.title) or True
        options = disco.OptionsDisco(download_images=False, update_only=maj, tracklists=False)
        disco.run(runtime, artiste, options, Hooks())
        assert vues == lues


class TestCertifsDAlbumEnFinDEtape:
    def test_un_lot_garde_celles_de_la_base_sans_recalculer_les_projets(self, monkeypatch):
        monkeypatch.setattr(disco, "TAILLE_LOT_MAX", 1)

        def interdit(*a, **k):
            raise AssertionError("projets recertifiés pendant un lot")

        monkeypatch.setattr("src.utils.certifs_projets.poser", interdit)
        monkeypatch.setattr(disco, "regrouper_projets", lambda dm, artist: None)
        or_album = [{"certification": "Or", "title": "ALBUM"}]
        base = [_t(x, gid=i, tid=i) for i, x in enumerate("abc", 1)]
        for t in base:
            t.certs.album_entries = list(or_album)
        ecrites = {}

        class _DMEcrit(_DM):
            def record_pending(self, t):
                ecrites[t.title] = t.certs.album_entries
                super().record_pending(t)

        artiste = _artiste()
        artiste.tracks = base
        runtime = _runtime(_DMEcrit(base), [_t(x, gid=i) for i, x in enumerate("abc", 1)])
        bilan = disco.run(runtime, artiste, disco.OptionsDisco(download_images=False), Hooks())
        assert bilan.lots == 3 and bilan.erreurs == []
        assert ecrites == dict.fromkeys("abc", or_album)


class TestImagesIntrouvables:
    def _run(self, deezer, **kw):
        artiste = _tme._artist()
        t = _tme._track("Solo", artiste, **kw.pop("fiche", {}))
        return _tme._apply(artiste, [t], deezer=deezer, **kw)

    def test_une_recherche_vaine_ne_se_refait_pas(self, media_env):
        deezer = _tme.FakeDeezer(track_cover=None)
        self._run(deezer)
        self._run(deezer)
        assert deezer.search_track_calls == [("Jul", "Solo")]
        self._run(deezer, force=True)
        assert len(deezer.search_track_calls) == 2

    def test_un_echec_n_est_pas_une_absence(self, media_env):
        class EnPanne(_tme.FakeDeezer):
            def search_track(self, artist, title, strict=False):
                self.echecs += 1
                return super().search_track(artist, title)

        deezer = EnPanne(track_cover=None)
        self._run(deezer)
        self._run(deezer)
        assert len(deezer.search_track_calls) == 2
        assert not (media_env / "introuvables.json").exists()

    @pytest.mark.parametrize(
        ("age", "sortie", "refaite"),
        [(100, 5000, False), (200, 5000, True), (40, 60, True)],
    )
    def test_le_constat_expire(self, media_env, age, sortie, refaite):
        media_env.mkdir(parents=True, exist_ok=True)
        (media_env / "introuvables.json").write_text(
            json.dumps({"pochette:Jul|Solo": _il_y_a(age)}), encoding="utf-8"
        )
        deezer = _tme.FakeDeezer(track_cover=None)
        self._run(deezer, fiche={"release_date": _il_y_a(sortie)})
        assert bool(deezer.search_track_calls) is refaite

    def test_un_featuring_se_cherche_chez_son_interprete(self, media_env):
        deezer = _tme.FakeDeezer()
        self._run(deezer, fiche={"is_featuring": True, "primary_artist_name": "SCH"})
        assert deezer.search_track_calls == [("SCH", "Solo")]
        assert (media_env / "covers" / "Jul - Solo.jpg").exists()

    def test_une_piste_qui_ne_credite_pas_l_invite_ne_se_relit_pas(self, media_env):
        """Le plafond de lectures passe alors aux pistes suivantes."""
        contributeurs = {i: [_tme._contributeur(5, "Autre")] for i in range(1, 5)}
        contributeurs[5] = [_tme._contributeur(6, "Laylow")]
        deezer = _tme.FakeDeezer(contributeurs=contributeurs)
        artiste = _tme._artist()
        fiches = [
            _tme._track(f"T{i}", artiste, credits=feats("Laylow"), deezer_id=i) for i in range(1, 6)
        ]
        assert _tme._apply(artiste, fiches, deezer=deezer).downloaded["feat"] == 0
        assert _tme._apply(artiste, fiches, deezer=deezer).downloaded["feat"] == 1
        assert deezer.track_calls == [1, 2, 3, 4, 5]
