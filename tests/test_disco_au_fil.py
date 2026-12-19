"""Discographie : les fiches s'écrivent par lots, au fil de la lecture.

2026-12-06 : comme l'étape crédits (6 h de Future perdues au délai du lot), la
discographie lisait la liste ET le détail Genius de chaque page avant la
première écriture — un run tué ne laissait rien.
"""

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from src.models import Artist
from src.services import discographie as disco
from src.services.runtime import Hooks
from tests.test_services_discographie import _DM, _runtime, _t


class _Tue(BaseException):
    """Le processus tué par le délai du lot : rien ne le rattrape."""


@pytest.fixture(autouse=True)
def _sans_effets(monkeypatch):
    monkeypatch.setattr(
        "src.utils.database_backup.get_backup_manager",
        lambda: SimpleNamespace(create_backup=lambda tag: None),
    )
    monkeypatch.setattr("src.utils.certification_enricher.apply_certifications", lambda *a, **k: 0)
    monkeypatch.setattr("src.utils.cert_matcher.get_cert_matcher", lambda: None)
    monkeypatch.setattr("src.config.DELAY_BETWEEN_REQUESTS", 0)


def _artiste():
    a = Artist(name="A", genius_id=1)
    a.id = 1
    a.tracks = []
    return a


def _sauves(dm):
    return [titre for geste, titre in dm.journal if geste == "save"]


class TestLotsAuFil:
    def test_un_lot_part_a_l_intervalle_ou_a_la_taille(self):
        lots = []
        maintenant = [datetime(2026, 12, 6, 9, 0)]
        au_fil = disco.LotsAuFil(
            lambda lot: lots.append([t.title for t in lot]),
            timedelta(minutes=10),
            3,
            lambda: maintenant[0],
        )
        au_fil.ajouter(_t("a"))
        assert lots == []
        maintenant[0] += timedelta(minutes=10)
        au_fil.ajouter(_t("b"))
        assert lots == [["a", "b"]]
        for x in "cde":
            au_fil.ajouter(_t(x))
        assert lots == [["a", "b"], ["c", "d", "e"]]
        au_fil.ajouter(_t("f"))
        au_fil.vider()
        au_fil.vider()  # rien en attente, rien de traité deux fois
        assert lots == [["a", "b"], ["c", "d", "e"], ["f"]]


class TestRunTue:
    def test_un_run_tue_pendant_les_details_garde_les_lots_ecrits(self, monkeypatch):
        monkeypatch.setattr(disco, "TAILLE_LOT_MAX", 1)
        dm = _DM([])
        runtime = _runtime(dm, [_t("a", gid=1), _t("b", gid=2), _t("c", gid=3)])

        def detail(t):
            if t.title == "c":
                raise _Tue()
            return True

        runtime.genius_api.apply_song_metadata = detail
        with pytest.raises(_Tue):
            disco.run(runtime, _artiste(), disco.OptionsDisco(download_images=False), Hooks())
        assert _sauves(dm) == ["a", "b"]

    def test_les_fiches_sans_detail_a_lire_sont_ecrites_d_abord(self, monkeypatch):
        """MàJ : les fiches complètes n'attendent pas la lecture des autres."""
        complete = _t("complete", gid=1, album="Al", tid=7)
        complete.spotify_id, complete.youtube_url, complete.youtube_url_source = (
            "sp",
            "yt",
            "genius_media",
        )
        artiste = _artiste()
        artiste.tracks = [complete]  # en base et complète : rien à relire
        dm = _DM([complete])
        runtime = _runtime(dm, [_t("neuve", gid=2), _t("complete", gid=1)])
        vus = []

        def detail(t):
            vus.append(list(_sauves(dm)))
            raise _Tue()

        runtime.genius_api.apply_song_metadata = detail
        with pytest.raises(_Tue):
            disco.run(
                runtime,
                artiste,
                disco.OptionsDisco(download_images=False, update_only=True),
                Hooks(),
            )
        assert vus == [["complete"]]


class TestCertifsRevuesEnFin:
    def test_la_pose_finale_reecrit_seulement_ce_qui_change(self, monkeypatch):
        """L'exclusivité d'un titre se juge sur toutes les fiches : la pose d'un
        lot ne voit pas celles des autres. La pose finale les revoit toutes."""
        monkeypatch.setattr(disco, "TAILLE_LOT_MAX", 1)
        poses = []

        def poser(artist, tracks, matcher, **kw):
            poses.append([t.title for t in tracks])
            for t in tracks:
                # Vue d'ensemble : « b » perd sa certif quand « a » est là.
                vue = {x.title for x in tracks}
                t.certs.entries = [] if t.title == "b" and "a" in vue else [{"t": t.title}]
                t.certs.needs_write = True
            return 0

        monkeypatch.setattr("src.utils.certification_enricher.apply_certifications", poser)

        class _DMEcrit(_DM):
            def record_pending(self, t):
                t.certs.needs_write = False  # comme le vrai : écrit, plus à écrire
                super().record_pending(t)

        dm = _DMEcrit([])
        bilan = disco.run(
            _runtime(dm, [_t("a", gid=1), _t("b", gid=2)]),
            _artiste(),
            disco.OptionsDisco(download_images=False, tracklists=False),
            Hooks(),
        )
        assert poses == [["a"], ["b"], ["a", "b"]]
        # Seule « b » change à la pose finale : elle seule est réécrite.
        pendants = [titre for geste, titre in dm.journal if geste == "pending"]
        assert pendants == ["a", "b", "b"]
        assert bilan.complete and bilan.lots == 2


class TestArretPendantLaListe:
    def test_rien_n_est_ecrit_et_l_etape_est_incomplete(self):
        from src.api.genius_api import ListeInterrompue

        dm = _DM([])
        runtime = _runtime(dm, [])

        def liste(*a, should_stop, **k):
            assert should_stop()
            raise ListeInterrompue("60 morceau(x) listé(s)")

        runtime.genius_api.get_artist_songs = liste
        bilan = disco.run(
            runtime,
            _artiste(),
            disco.OptionsDisco(download_images=False),
            Hooks(should_stop=lambda: True),
        )
        assert not bilan.complete and "arrêt demandé" in bilan.motif
        assert _sauves(dm) == []
