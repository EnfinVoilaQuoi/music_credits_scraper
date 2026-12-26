"""Les VIDÉOS d'un enregistrement valent pour toutes ses lignes sœurs.

`track_videos` n'était unie que par `save_track`, sans le relevé ni les refus :
45 familles à jeux différents (« Mr No » chez Caballero, pas chez JeanJass), une
même vidéo à des vues différentes selon la ligne (2026-11-06). Le jugement des
vues reste par ligne ; le partage se juge chez les artistes de toutes les sœurs.
"""

import pytest
from sqlalchemy import text

from src.models import Artist, Track, TrackVideo
from src.utils import corrections_fiches as cf
from src.utils.observation import Observation

_GENIUS = 4242


def _ligne(dm, nom, titre="160 Rimes", genius_id=_GENIUS):
    artiste = dm.get_artist_by_name(nom)
    if artiste is None:
        artiste = Artist(name=nom)
        artiste.id = dm.save_artist(artiste)
    track = Track(title=titre, artist=artiste)
    track.genius_id = genius_id
    dm.save_track(track)
    return track


@pytest.fixture
def soeurs(data_manager):
    return _ligne(data_manager, "Caballero"), _ligne(data_manager, "JeanJass")


def _videos(dm, track_id):
    with dm.engine.connect() as conn:
        return {
            r["video_id"]: r
            for r in conn.execute(
                text(
                    "SELECT video_id, views, views_updated, source, title, duration, channel, "
                    "recherche FROM track_videos WHERE track_id = :t"
                ),
                {"t": track_id},
            )
            .mappings()
            .all()
        }


def _ytm(dm, track_id):
    with dm.engine.connect() as conn:
        return conn.execute(
            text("SELECT ytm_streams FROM tracks WHERE id = :t"), {"t": track_id}
        ).scalar()


def _dater(dm, track_id, video_id, quand, vues):
    with dm.engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE track_videos SET views = :v, views_updated = :q "
                "WHERE track_id = :t AND video_id = :i"
            ),
            {"v": vues, "q": quand, "t": track_id, "i": video_id},
        )


class TestUnion:
    def test_une_video_posee_sur_une_ligne_arrive_chez_la_soeur(self, data_manager, soeurs):
        caballero, jeanjass = soeurs
        data_manager.record_track_videos(
            caballero.id,
            [
                TrackVideo(
                    video_id="AAAAAAAAAAA",
                    source="search_auto",
                    views=500,
                    title="Mr No",
                    duration=180,
                    channel="Caballero",
                )
            ],
        )
        recue = _videos(data_manager, jeanjass.id)["AAAAAAAAAAA"]
        assert (recue["views"], recue["source"], recue["title"]) == (500, "search_auto", "Mr No")
        assert (recue["duration"], recue["channel"]) == (180, "Caballero")
        assert _ytm(data_manager, jeanjass.id) == 500

    def test_le_releve_le_plus_frais_vaut_pour_toutes(self, data_manager, soeurs):
        caballero, jeanjass = soeurs
        video = TrackVideo(video_id="AAAAAAAAAAA", source="ytm_album", views=100, title="x")
        data_manager.record_track_videos(caballero.id, [video])
        _dater(data_manager, caballero.id, "AAAAAAAAAAA", "2026-01-01 00:00:00", 100)
        _dater(data_manager, jeanjass.id, "AAAAAAAAAAA", "2026-06-01 00:00:00", 900)
        data_manager.save_track(caballero)
        for t in soeurs:
            assert _videos(data_manager, t.id)["AAAAAAAAAAA"]["views"] == 900
            assert _ytm(data_manager, t.id) == 900

    def test_une_ligne_a_vues_vides_ne_vide_pas_la_soeur(self, data_manager, soeurs):
        caballero, jeanjass = soeurs
        data_manager.record_track_videos(
            caballero.id, [TrackVideo(video_id="AAAAAAAAAAA", source="ytm_album", views=100)]
        )
        data_manager.record_track_videos(
            jeanjass.id, [TrackVideo(video_id="AAAAAAAAAAA", source="ytm_album", title="relu")]
        )
        for t in soeurs:
            ligne = _videos(data_manager, t.id)["AAAAAAAAAAA"]
            assert (ligne["views"], ligne["title"]) == (100, "relu")

    def test_la_provenance_la_plus_forte_gagne(self, data_manager, soeurs):
        caballero, jeanjass = soeurs
        data_manager.record_track_videos(
            caballero.id, [TrackVideo(video_id="AAAAAAAAAAA", source="genius_media")]
        )
        data_manager.record_track_videos(
            jeanjass.id,
            [
                TrackVideo(
                    video_id="AAAAAAAAAAA",
                    source="search_auto",
                    recherche={"titre": "160 Rimes", "artistes": ["Caballero"]},
                )
            ],
        )
        for t in soeurs:
            ligne = _videos(data_manager, t.id)["AAAAAAAAAAA"]
            assert ligne["source"] == "genius_media"
            assert ligne["recherche"]

    def test_le_lien_prend_les_vues_du_releve_le_plus_frais(self, data_manager, soeurs):
        caballero, jeanjass = soeurs
        url = "https://www.youtube.com/watch?v=AAAAAAAAAAA"
        with data_manager.engine.begin() as conn:
            for track_id, vues, quand in (
                (caballero.id, 100, "2026-01-01 00:00:00"),
                (jeanjass.id, 900, "2026-06-01 00:00:00"),
            ):
                conn.execute(
                    text(
                        "UPDATE tracks SET youtube_url = :u, youtube_url_source = 'genius_media', "
                        "youtube_video_views = :v, youtube_video_views_updated = :q WHERE id = :t"
                    ),
                    {"u": url, "v": vues, "q": quand, "t": track_id},
                )
        data_manager.save_track(caballero)
        for t in soeurs:
            with data_manager.engine.connect() as conn:
                assert (
                    conn.execute(
                        text("SELECT youtube_video_views FROM tracks WHERE id = :t"), {"t": t.id}
                    ).scalar()
                    == 900
                )


class TestRefusEtRetrait:
    def test_un_refus_de_page_bloque_l_union(self, data_manager, soeurs):
        """Une vidéo restée chez une sœur malgré le refus ne se recopie pas."""
        caballero, jeanjass = soeurs
        data_manager.record_track_videos(
            caballero.id, [TrackVideo(video_id="AAAAAAAAAAA", source="ytm_album", views=100)]
        )
        with data_manager.engine.begin() as conn:
            conn.execute(text("DELETE FROM track_videos WHERE track_id = :t"), {"t": jeanjass.id})
        cf.memoriser_video_refusee(jeanjass, "AAAAAAAAAAA")
        data_manager.save_track(caballero)
        assert "AAAAAAAAAAA" not in _videos(data_manager, jeanjass.id)

    def test_un_retrait_tient_apres_une_ecriture_de_la_soeur(self, data_manager, soeurs):
        caballero, jeanjass = soeurs
        data_manager.record_track_videos(
            caballero.id, [TrackVideo(video_id="AAAAAAAAAAA", source="ytm_album", views=100)]
        )
        assert data_manager.forget_track_video(jeanjass.id, "AAAAAAAAAAA")
        data_manager.record_track_videos(
            jeanjass.id, [TrackVideo(video_id="BBBBBBBBBBB", source="ytm_album", views=7)]
        )
        for t in soeurs:
            assert set(_videos(data_manager, t.id)) == {"BBBBBBBBBBB"}


class TestPartage:
    """Le partage d'une vidéo se juge chez les artistes de TOUTES les lignes sœurs
    (P6, décision utilisateur 2026-12-25) : 20 pages valaient un total différent
    selon la ligne, aux mêmes vidéos."""

    VIDEO = TrackVideo(video_id="AAAAAAAAAAA", source="ytm_album", views=500)

    def _partager(self, dm, soeurs, titre):
        caballero, jeanjass = soeurs
        autre = _ligne(dm, "Caballero", titre=titre, genius_id=9999)
        dm.record_track_videos(autre.id, [self.VIDEO])
        dm.record_track_videos(jeanjass.id, [self.VIDEO])
        for t in (caballero, jeanjass, autre):
            dm.recalculer_vues_ytm(t.id)
        return [_ytm(dm, t.id) for t in (caballero, jeanjass, autre)]

    def test_un_clip_double_ne_compte_chez_aucune_soeur(self, data_manager, soeurs):
        """« Taga » : 9 423 vues chez Vald, 4 435 294 chez Tunisiano, à qui manque
        « Poisson », l'autre morceau du clip."""
        assert self._partager(data_manager, soeurs, "Bethléem") == [None, None, None]

    def test_une_seconde_page_de_la_chanson_garde_les_vues_de_la_soeur(self, data_manager, soeurs):
        """« De larmes et de sang » / « … de sangs » : pas un clip double, mais une page
        à fusionner. Les vues ne comptent pas deux fois chez l'artiste qui a les deux."""
        assert self._partager(data_manager, soeurs, "160 Rime") == [None, 500, None]

    def test_l_audit_a_le_meme_juge(self, data_manager, soeurs):
        import sqlite3
        from contextlib import closing

        from src.services.familles_audit.streams import streams

        self._partager(data_manager, soeurs, "Bethléem")
        propre = TrackVideo(video_id="BBBBBBBBBBB", source="ytm_album", views=100)
        data_manager.record_track_videos(soeurs[1].id, [propre])

        def incoherentes():
            with closing(sqlite3.connect(data_manager.db_path)) as c:
                c.row_factory = sqlite3.Row
                par = {}
                for t in c.execute(
                    "SELECT t.*, a.name AS artiste FROM tracks t JOIN artists a "
                    "ON a.id = t.artist_id"
                ):
                    par.setdefault(t["artist_id"], []).append(dict(t))
                return {k.pistes[0] for k in streams(c, par) if k.famille == "ytm_incoherent"}

        assert [_ytm(data_manager, t.id) for t in soeurs] == [100, 100]
        assert incoherentes() == set()
        with data_manager.engine.begin() as conn:
            conn.execute(
                text("UPDATE tracks SET ytm_streams = 600 WHERE genius_id = :g"), {"g": _GENIUS}
            )
        assert incoherentes() == {t.id for t in soeurs}


class TestParLigne:
    def test_idempotent(self, data_manager, soeurs):
        from src.utils.track_soeurs import unir_videos

        caballero, jeanjass = soeurs
        data_manager.record_track_videos(
            caballero.id, [TrackVideo(video_id="AAAAAAAAAAA", source="ytm_album", views=100)]
        )
        with data_manager.engine.begin() as conn:
            assert unir_videos(conn, [caballero.id, jeanjass.id]) == 0


def test_le_rattrapage_a_blanc_n_ecrit_rien_et_apply_aligne(data_manager, soeurs):
    caballero, jeanjass = soeurs
    with data_manager.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO track_videos (track_id, video_id, source, views) "
                "VALUES (:t, 'AAAAAAAAAAA', 'search_auto', 500)"
            ),
            {"t": caballero.id},
        )
    assert data_manager.realigner_soeurs() == {_GENIUS: 1}
    assert not _videos(data_manager, jeanjass.id)

    data_manager.realigner_soeurs(appliquer=True)
    assert set(_videos(data_manager, jeanjass.id)) == {"AAAAAAAAAAA"}
    assert data_manager.realigner_soeurs() == {}


class TestSansPageGenius:
    """Une piste Deezer posée chez chaque artiste crédité, sans page Genius : même ISRC et
    même ID Deezer font la famille (validé par l'utilisateur le 2026-12-26)."""

    def _paire(self, dm, spotify=("SID1", None), deezer=(77, 77)):
        lignes = [_ligne(dm, nom, "Funa", genius_id=None) for nom in ("Akhenaton", "Shurik'n")]
        with dm.engine.begin() as conn:
            for ligne, sid, did in zip(lignes, spotify, deezer, strict=True):
                conn.execute(
                    text(
                        "UPDATE tracks SET isrc = 'FR78R2300040', deezer_id = :d, spotify_id = :s "
                        "WHERE id = :t"
                    ),
                    {"d": did, "s": sid, "t": ligne.id},
                )
        return lignes

    def _vue(self, dm, ligne, video, vues):
        dm.record_track_videos(
            ligne.id, [TrackVideo(video_id=video, kind="audio", source="search_auto", views=vues)]
        )

    def test_les_vues_s_alignent_et_un_retrait_ne_revient_pas(self, data_manager):
        a, b = self._paire(data_manager)
        self._vue(data_manager, a, "AAAAAAAAAAA", 6286)
        self._vue(data_manager, b, "BBBBBBBBBBB", 847)
        assert _ytm(data_manager, a.id) == _ytm(data_manager, b.id) == 6286 + 847
        data_manager.forget_track_video(a.id, "AAAAAAAAAAA")
        self._vue(data_manager, b, "BBBBBBBBBBB", 850)
        assert set(_videos(data_manager, a.id)) == set(_videos(data_manager, b.id))
        assert _ytm(data_manager, a.id) == _ytm(data_manager, b.id) == 850

    def test_relations_paroles_et_credits_restent_a_chacun(self, data_manager):
        """« Je suis... (Instrumentale) » : l'original de Swift Guad n'est pas celui de Paco."""
        a, b = self._paire(data_manager)
        with data_manager.engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE tracks SET relationships = '[1]', lyrics = 'la', has_lyrics = 1, "
                    "lyrics_source = 'heritage:1', lyrics_scraped_at = '2026-12-01' WHERE id = :t"
                ),
                {"t": a.id},
            )
            conn.execute(
                text(
                    "INSERT INTO credits (track_id, name, role, source) "
                    "VALUES (:t, 'Itam', 'Producer', 'heritage')"
                ),
                {"t": a.id},
            )
        data_manager.upsert_observations(a.id, [Observation("spotify_id_propose", "X", "songbpm")])
        data_manager.realigner_soeurs(appliquer=True, sans_page=True)
        data_manager.record_relationships(b.id, [{"type": "version_of", "title": "Le sien"}])
        with data_manager.engine.connect() as conn:
            lues = dict(conn.execute(text("SELECT id, relationships FROM tracks")).all())
            paroles = dict(conn.execute(text("SELECT id, lyrics FROM tracks")).all())
            credits = conn.execute(text("SELECT track_id FROM credits")).scalars().all()
            proposees = conn.execute(
                text("SELECT track_id FROM observations WHERE field = 'spotify_id_propose'")
            ).scalars()
            assert list(proposees) == [a.id]
        assert lues[a.id] == "[1]" and "Le sien" in lues[b.id]
        assert paroles == {a.id: "la", b.id: None} and credits == [a.id]

    @pytest.mark.parametrize(
        ("spotify", "deezer"), [(("SID1", "SID2"), (77, 77)), ((None, None), (77, 78))]
    )
    def test_deux_id_ne_s_unissent_pas(self, data_manager, spotify, deezer):
        """Deux ID Spotify : l'union en choisirait un, c'est à l'humain."""
        a, b = self._paire(data_manager, spotify, deezer)
        self._vue(data_manager, a, "AAAAAAAAAAA", 6286)
        assert _videos(data_manager, b.id) == {}

    def test_le_rattrapage_et_l_audit_les_voient(self, data_manager):
        from contextlib import closing

        from src.services import audit as au

        def cas():
            with closing(au._connexion(data_manager.db_path)) as c:
                return au.soeurs_divergentes(c, au._pistes(c, None))

        self._paire(data_manager)
        assert [k.libelle for k in cas() if "spotify_id" in k.libelle]
        assert len(data_manager.realigner_soeurs(appliquer=True, sans_page=True)) == 1
        assert not cas()
