"""Défauts J, L, P et S de la revue du 2026-12-25, un test par correction."""

from types import SimpleNamespace

import pytest
from sqlalchemy import text

from scripts import defaire_fusion
from src.enrichment.observation import Observation
from src.models import Artist, ArtistRelation, Track
from src.models.track import TrackVideo
from src.services import ecarts_deezer as ed
from src.services import politiques_revue as pol
from src.services.panneau.detecteurs import videos, videos_partagees
from src.utils import corrections_fiches as cf
from src.utils import journal_fusions as jf
from src.utils import update_ytmusic
from tests.aide_fiches import artiste_en_base


def _fiche(dm, artiste, titre, **kw):
    t = Track(title=titre, artist=artiste, **kw)
    t.id = dm.save_track(t)
    return t


def _relue(dm, t):
    return next(x for x in dm.get_artist_tracks(t.artist.id) if x.id == t.id)


def _sql(dm, sql, **params):
    with dm.engine.begin() as conn:
        return conn.execute(text(sql), params)


# ── J : écrire, fusionner, supprimer ─────────────────────────────────────────


def test_un_id_refuse_n_est_pas_repose_par_un_objet_perime(data_manager):
    """J7 : ✖ sur l'ID Deezer, puis saisie d'un BPM avant le rechargement."""
    a = artiste_en_base(data_manager, "Rihanna")
    ids = {"deezer_id": 42, "isrc": "USUM70900001", "spotify_id": "SID", "discogs_id": 7}
    perime = _fiche(data_manager, a, "Run This Town", genius_id=1, **ids)
    cf.memoriser_deezer_refuse(perime, 42)
    cf.memoriser_id_refuse(perime, "SID")
    _sql(data_manager, "UPDATE tracks SET deezer_id = NULL, spotify_id = NULL, discogs_id = NULL")
    data_manager.save_track(perime)
    fiche = _relue(data_manager, perime)
    assert fiche.deezer_id is None and fiche.spotify_id is None
    assert perime.deezer_id is None and fiche.isrc == "USUM70900001"
    assert fiche.discogs_id == 7  # rien ne le refuse : la colonne vide se remplit


class TestRefusDeLAbsorbee:
    """J2 : Everlast « Put Your Lights On », trois ID refusés perdus à la fusion."""

    def _deux(self, dm):
        a = artiste_en_base(dm, "Everlast")
        gardee = _fiche(dm, a, "Put Your Lights On", genius_id=1, deezer_id=5)
        absorbee = _fiche(dm, a, "Put Your Lights On (Live)", genius_id=2)
        for did in (102873122, 5):  # 5 : « cet ID est à l'autre fiche »
            cf.memoriser_deezer_refuse(absorbee, did)
        cf.memoriser_id_refuse(absorbee, "REGLE", origine="regle:essai")
        return gardee, absorbee

    def test_passe_a_la_gardee(self, data_manager):
        gardee, absorbee = self._deux(data_manager)
        assert data_manager.merge_tracks(gardee.id, absorbee.id)
        assert cf.deezer_refuses(gardee) == {102873122}
        assert not cf.ids_refuses(gardee)

    def test_une_edition_garde_les_siens(self, data_manager):
        gardee, absorbee = self._deux(data_manager)
        assert data_manager.merge_tracks(gardee.id, absorbee.id, edition={"label": "Live"})
        assert not cf.deezer_refuses(gardee)


def test_la_duree_d_audio_reste_a_l_edition(data_manager):
    """J3 : « Purple Coming In », l'audio de 262 s collé au LRC de l'original."""
    a = artiste_en_base(data_manager, "Future")
    gardee = _fiche(data_manager, a, "Purple Coming In", genius_id=1)
    absorbee = _fiche(data_manager, a, "Purple Coming In (Extended)", genius_id=2)
    data_manager.upsert_observations(absorbee.id, [Observation("lrc_duree_audio", 262, "lrclib")])
    assert data_manager.merge_tracks(gardee.id, absorbee.id, edition={"label": "Extended"})
    vues = data_manager.get_artist_observations(a.id).get(gardee.id, [])
    assert not [o for o in vues if o.field == "lrc_duree_audio"]


def test_une_page_recreee_bloque_le_retour(data_manager, capsys):
    """J4 : le passage à blanc disait « 0 bloquant », l'écriture levait."""
    a = artiste_en_base(data_manager, "Eminem")
    gardee = _fiche(data_manager, a, "Solo", genius_id=1)
    absorbee = _fiche(data_manager, a, "Solo (Audio)", genius_id=2)
    _fiche(data_manager, a, "Autre", genius_id=3)  # l'ID de l'absorbée ne se reprend pas
    assert data_manager.merge_tracks(gardee.id, absorbee.id)
    recreee = _fiche(data_manager, a, "Solo (Audio)", genius_id=2)
    (journal,) = jf.dossier_du_journal(data_manager.db_path).iterdir()
    assert defaire_fusion.defaire(data_manager, journal, apply=False, malgre_ecarts=False) == 1
    assert f"recréée depuis (fiche #{recreee.id})" in capsys.readouterr().out
    assert defaire_fusion.defaire(data_manager, journal, apply=True, malgre_ecarts=True) == 1


def test_supprimer_le_groupe_garde_le_lien_de_ses_membres(data_manager):
    """J5 : reprendre IAM à neuf effaçait « Akhenaton membre d'IAM, groupe »."""
    iam = artiste_en_base(data_manager, "IAM")
    akh = artiste_en_base(data_manager, "Akhenaton")
    lien = ArtistRelation(related_name="IAM", kind="member_of", formation="groupe")
    data_manager.record_artist_relations(akh.id, [lien])
    data_manager.record_artist_relations(iam.id, [ArtistRelation("Imhotep", "has_member")])
    assert data_manager.delete_artist("IAM")
    (garde,) = data_manager.get_artist_relations(akh.id)
    assert (garde.related_name, garde.formation) == ("IAM", "groupe")
    assert garde.related_artist_id is None
    assert not data_manager.get_artist_relations(iam.id)


def test_une_video_indecidable_ne_compte_pas(data_manager):
    """J1 : seul « normal » dit que la vidéo est la sienne."""
    from src.utils.depot.videos import DepotVideos
    from src.utils.vues_comptees import DETECTEUR, cle_du_cas

    a = artiste_en_base(data_manager, "Isha")
    t = _fiche(data_manager, a, "Magot", genius_id=11, duration=200)
    data_manager.upsert_observations(
        t.id, [Observation("duration", 200, s) for s in ("deezer", "spotify_web", "apple_music")]
    )
    etrangere = TrackVideo(
        video_id="ETRANGERE01", title="Interview complète", source="genius_media", views=900
    )
    data_manager.record_track_videos(t.id, [etrangere])

    def exclues(verdict):
        _sql(data_manager, "DELETE FROM revue_verdicts")
        if verdict:
            _sql(
                data_manager,
                "INSERT INTO revue_verdicts (artist_id, detecteur, cle, verdict, decided_at) "
                "VALUES (:a, :d, :c, :v, '2026-12-25')",
                a=a.id,
                d=DETECTEUR,
                c=cle_du_cas(t, {"video_id": "ETRANGERE01", "titre": etrangere.title}),
                v=verdict,
            )
        with data_manager.engine.connect() as conn:
            return DepotVideos._videos_exclues(conn, t.id, a.id)

    assert exclues(None) == exclues("indecidable") == {"ETRANGERE01"}
    assert exclues("normal") == set()


# ── S : rapprochements ───────────────────────────────────────────────────────


@pytest.mark.parametrize("titre", ["Interlude", "Interlude 2", "Skit #3"])
def test_un_generique_numerote_ne_se_relie_pas_seul(titre):
    """S2 : « Interlude 2 » d'un autre disque se reliait, cochée."""
    fiche = Track(title=titre, artist=Artist(name="Isha"), album="Disque A")
    piste = ed.PisteDeezer(id=9, title=titre)
    cle = ed.normalize_title(titre)
    trouvee, preuve = ed._match_existing(
        piste, by_deezer_id={}, by_isrc={}, by_title={cle: [fiche]}, album="Disque B"
    )
    assert (trouvee, preuve) in ((fiche, "title_generique"), (None, None))


def test_une_piste_refusee_ne_revient_pas_par_l_isrc(monkeypatch):
    """S3."""
    fiche = Track(title="Magot", artist=Artist(name="Isha"), isrc="FR1")
    piste = ed.PisteDeezer(id=99, title="Magot", isrc="FR1")
    index = {"by_deezer_id": {}, "by_isrc": {"FR1": [fiche]}, "by_title": {"magot": [fiche]}}
    monkeypatch.setattr(ed, "deezer_refuses", lambda _t: set())
    assert ed._match_existing(piste, **index) == (fiche, "isrc")
    monkeypatch.setattr(ed, "deezer_refuses", lambda _t: {99})
    assert ed._match_existing(piste, **index) == (None, None)


def test_reccobeats_et_spotify_sont_une_seule_voix():
    """S5 : deux familles, pas deux sources."""
    video = SimpleNamespace(
        video_id="V", source="search_auto", duration=400, views=1, recherche={"titre": "Magot Live"}
    )

    def juger(**durees):
        return videos.recherche_dementie(
            SimpleNamespace(
                id=1, genius_id=1, title="Magot", videos=[video], durations_observees=durees
            )
        )

    assert juger(spotify_web=200, reccobeats=200) is None
    assert juger(spotify_web=200, deezer=200) is not None


# ── L : panneau ──────────────────────────────────────────────────────────────


def test_un_catalogue_suffit_quand_deezer_dement_l_id():
    """L3 : Logic « In Retrospect », Spotify 288 s, YTM 289, Deezer 301."""
    t = Track(title="In Retrospect", artist=Artist(name="Logic"))
    cas = SimpleNamespace(preuves={"spotify_id_propose": "SID"}, detecteur="id_spotify_propose")
    juger = pol.politique_id_propose(
        lambda _sid: {"name": "In Retrospect", "duration": 288}, lambda *_: False
    )
    t.durations_observees = {"deezer": 301, "ytmusic": 289}
    assert juger(cas, t, None) is None
    t.durations_observees = {"deezer": 301}
    assert juger(cas, t, None).action == "refuser_id"
    t.durations_observees = {"deezer": 288, "ytmusic": 289}  # refusé pour autre chose
    assert juger(cas, t, None).action == "refuser_id"


def test_l_audio_dementi_ne_va_pas_a_la_page_principale():
    """L5 : 237 s sur « All The Time », que Deezer et Discogs donnent à 153 s."""
    page = SimpleNamespace(durations_observees={"deezer": 153, "discogs": 154})
    audio = SimpleNamespace(kind="audio", duration=237)
    assert videos_partagees._audio_dementi(page, audio)
    assert not videos_partagees._audio_dementi(page, SimpleNamespace(kind="clip", duration=237))
    assert not videos_partagees._audio_dementi(page, SimpleNamespace(kind="audio", duration=155))
    une_voix = SimpleNamespace(durations_observees={"spotify_web": 153, "reccobeats": 153})
    assert not videos_partagees._audio_dementi(une_voix, audio)


def test_un_geste_deezer_sans_effet_se_dit():
    """L6 : « rien créé, à vérifier » était compté comme une correction."""
    assert ed.sans_effet("« X » existe déjà (« X ») — rien")
    assert ed.sans_effet("« X » : une autre fiche du disque a ce titre — rien créé")
    assert not ed.sans_effet("« X » déjà en base (« X », isrc) — rattaché à « A », rien créé")
    assert ed.a_verifier("« X » : son ISRC est déjà porté par « Y » — rien créé, à vérifier")
    assert ed.a_verifier("« X » : rattachement impossible")
    assert not ed.a_verifier("« X » rattaché à « A » (isrc)")


class TestDefaireUnLienDeezer:
    """L2 : « Rétablir » retirait aussi l'ID, l'ISRC et la durée d'AVANT le geste."""

    ECART = {
        "nature": "link_candidate",
        "album": {"id": 86, "title": "QALF", "artist_id": 230, "artist_name": "Damso"},
        "piste": {"id": 4242, "title": "INTRO", "duration": 317, "isrc": "BE1"},
    }

    def _aller_retour(self, dm, **kw):
        from src.services import revue_auto
        from src.services.panneau.correcteurs import deezer
        from src.services.revue import Cas

        a = artiste_en_base(dm, "Damso")
        t = _fiche(dm, a, "INTRO", genius_id=11, album="QALF", **kw)
        if kw:
            dm.upsert_observations(t.id, [Observation("duration", 313, "deezer")])
        a.tracks = dm.get_artist_tracks(a.id)
        _, avant = dm.photographier_fiches([t.id])
        ecart = {**self.ECART, "existing_track_id": t.id}
        cas = Cas(
            "deezer_link_candidate", t.id, t.title, "", 0, {"ecart": ecart}, "g11", "decision"
        )
        texte, annulation = deezer._deezer_appliquer(dm, None, cas, artiste=a)
        assert annulation["type"] == "lien_deezer"
        assert dm.photographier_fiches([t.id])[1] != avant
        dm.journaliser_correction(a.id, cas, "regle:test", texte, annulation)
        (correction,) = dm.corrections_revue(a.id)
        a.tracks = dm.get_artist_tracks(a.id)
        revue_auto.retablir(dm, a, correction)
        assert dm.photographier_fiches([t.id])[1] == avant
        return _relue(dm, t)

    def test_rend_ce_que_la_fiche_avait(self, data_manager):
        fiche = self._aller_retour(data_manager, deezer_id=4242, isrc="BE1")
        assert (fiche.deezer_id, fiche.isrc) == (4242, "BE1")
        assert not cf.deezer_refuses(fiche)

    def test_refuse_la_page_que_le_geste_avait_posee(self, data_manager):
        fiche = self._aller_retour(data_manager)
        assert fiche.deezer_id is None and cf.deezer_refuses(fiche) == {4242}


# ── P : mesures ──────────────────────────────────────────────────────────────


def test_un_run_cible_voit_les_autres_porteuses():
    """P8 : la vidéo portée par une page hors du run y paraissait propre."""

    def fiche(tid, page, *ids):
        return SimpleNamespace(
            id=tid, genius_id=page, videos=[SimpleNamespace(video_id=v) for v in ids]
        )

    fiches = [fiche(1, 10, "A", "B"), fiche(2, 20, "A"), fiche(3, 10, "B")]
    run = SimpleNamespace(fiches=fiches, vues={1: {"A": 5, "B": 6}})
    assert update_ytmusic._portees_ailleurs(run) == {"A"}  # B : la même page
    run.vues = {1: {"A": 5}, 2: {"A": 5}}
    assert update_ytmusic._portees_ailleurs(run) == set()  # déjà vue par `videos_partagees`
