"""Tests du resolver synchro/paroles (src/utils/synced_lyrics_resolver) — sans réseau.

Verrouille le comportement extrait VERBATIM du worker GUI (scraping.py, F5-step1) :
sources LRCLIB/YTM/Musixmatch, cross-check/départage via compare_synced, émission
des observations PAR SOURCE, fallback texte YTM.
"""

from src.models.artist import Artist
from src.models.track import Track
from src.utils.synced_lyrics_resolver import resolve_track_synced_lyrics

# LRC valides (format [mm:ss.cc]) — ≥3 lignes pour le cross-check à conf 2.
_LRC = "[00:10.00] alpha\n[00:20.00] beta\n[00:30.00] gamma\n[00:40.00] delta"
_LRC_OTHER = "[00:11.00] one\n[00:22.00] two\n[00:33.00] three\n[00:44.00] four"


class _FakeLRCLIB:
    def __init__(self, lrc=None):
        self._lrc = lrc
        self.last_duration = "unset"

    def get_synced(self, title, artist, album_name=None, duration=None):
        self.last_duration = duration
        return {"lyrics_synced": self._lrc} if self._lrc else None


class _FakeYTM:
    def __init__(self, lrc=None, text=None, duration=None, source=None):
        self._res = {
            "lyrics_synced": lrc,
            "lyrics": text,
            "duration": duration,
            "source": source,
        }

    def get_lyrics(self, artist, title, exiger_titre=False, video_ids=(), album=None):
        return dict(self._res)


class _FakeMxm:
    def __init__(self, lrc=None, note="mxm"):
        self._lrc = lrc
        self._note = note

    def get_synced_as_source3(self, title, artist, duration=None):
        if not self._lrc:
            return None
        return {"lrc": self._lrc, "source": "Musixmatch", "confidence": 1, "note": self._note}


def _track(title="Solo", duration=None, has_lyrics=False, lyrics=None, album="Album"):
    t = Track(title=title, artist=Artist(name="X"))
    t.duration = duration
    t.lyrics.present = has_lyrics
    t.lyrics.text = lyrics
    t.album = album
    return t


def test_lrclib_seul_source_unique():
    out = resolve_track_synced_lyrics(
        _track(),
        "X",
        lrclib=_FakeLRCLIB(_LRC),
        ytm=None,
        mxm=None,
        need_sync=True,
        need_text=False,
        sync_ytm=True,
    )
    assert out.lyrics_synced == _LRC
    assert out.lyrics_synced_source == "LRCLIB"
    assert out.lyrics_synced_confidence == 1
    assert out.synced_kind == "lrclib"
    assert out.synced_is_cross is False
    sources = [o.source for o in out.observations]
    assert sources == ["lrclib"]


def test_cross_check_concordant_conf2():
    out = resolve_track_synced_lyrics(
        _track(),
        "X",
        lrclib=_FakeLRCLIB(_LRC),
        ytm=_FakeYTM(lrc=_LRC.replace(".00]", ".40]"), source="Source: LyricFind"),
        mxm=None,
        need_sync=True,
        need_text=False,
        sync_ytm=True,
    )
    assert out.lyrics_synced == _LRC
    assert out.lyrics_synced_source == "LRCLIB"
    assert out.lyrics_synced_confidence == 2
    assert out.synced_kind == "lrclib"
    assert out.synced_is_cross is True
    assert sorted((o.field, o.source, o.value) for o in out.observations if o.value != _LRC) == [
        ("lrc_fournisseur", "ytmusic", "lyricfind"),
        ("lyrics_synced", "ytmusic", _LRC.replace(".00]", ".40]")),
    ]


def test_chaque_lrc_porte_la_duree_de_son_audio():
    """2026-10-27 : la durée de l'audio d'un LRC (LRCLIB `duration`, piste YTM)
    est gardée avec lui, à la même lecture — le témoin d'un LRC qui court
    au-delà de la durée de la fiche."""
    from src.utils.lrc_garde import CHAMP_DUREE_AUDIO

    lrclib = _FakeLRCLIB(_LRC)
    lrclib.get_synced = lambda *a, **k: {"lyrics_synced": _LRC, "duration": 361.152}
    ytm = _FakeYTM(lrc=_LRC)
    ytm._res["duree_audio"] = 359
    out = resolve_track_synced_lyrics(
        _track(),
        "X",
        lrclib=lrclib,
        ytm=ytm,
        mxm=None,
        need_sync=True,
        need_text=False,
        sync_ytm=True,
    )
    durees = {o.source: o.value for o in out.observations if o.field == CHAMP_DUREE_AUDIO}
    assert durees == {"lrclib": 361, "ytmusic": 359}
    lrc = {o.source: o.seen_at for o in out.observations if o.field == "lyrics_synced"}
    assert all(o.seen_at == lrc[o.source] for o in out.observations if o.field == CHAMP_DUREE_AUDIO)


def test_ytm_seul_source_unique():
    out = resolve_track_synced_lyrics(
        _track(),
        "X",
        lrclib=None,
        ytm=_FakeYTM(lrc=_LRC),
        mxm=None,
        need_sync=True,
        need_text=False,
        sync_ytm=True,
    )
    assert out.lyrics_synced == _LRC
    assert out.lyrics_synced_source == "YouTube Music"
    assert out.synced_kind == "ytm"
    assert [o.source for o in out.observations] == ["ytmusic"]


def test_sync_ytm_false_ignore_le_lrc_ytm():
    # Le client YTM peut exister pour le seul fallback texte : sync_ytm=False
    # → son LRC N'EST PAS une source (aucune observation ytmusic).
    out = resolve_track_synced_lyrics(
        _track(),
        "X",
        lrclib=None,
        ytm=_FakeYTM(lrc=_LRC),
        mxm=None,
        need_sync=True,
        need_text=False,
        sync_ytm=False,
    )
    assert out.lyrics_synced is None
    assert out.observations == []


def test_musixmatch_dernier_recours():
    out = resolve_track_synced_lyrics(
        _track(),
        "X",
        lrclib=_FakeLRCLIB(None),
        ytm=None,
        mxm=_FakeMxm(_LRC),
        need_sync=True,
        need_text=False,
        sync_ytm=True,
    )
    assert out.lyrics_synced == _LRC
    assert out.lyrics_synced_source == "Musixmatch"
    assert out.lyrics_synced_confidence == 1
    assert out.synced_kind == "musixmatch"
    assert out.synced_is_cross is False
    assert [o.source for o in out.observations] == ["musixmatch"]


def test_musixmatch_pas_appele_si_verdict_lrclib():
    # LRCLIB a donné un verdict → Musixmatch (source 3) n'est PAS sollicité.
    mxm = _FakeMxm(_LRC_OTHER)
    out = resolve_track_synced_lyrics(
        _track(),
        "X",
        lrclib=_FakeLRCLIB(_LRC),
        ytm=None,
        mxm=mxm,
        need_sync=True,
        need_text=False,
        sync_ytm=True,
    )
    assert out.synced_kind == "lrclib"
    assert [o.source for o in out.observations] == ["lrclib"]


def test_fallback_texte_ytm():
    out = resolve_track_synced_lyrics(
        _track(has_lyrics=False, lyrics=None),
        "X",
        lrclib=None,
        ytm=_FakeYTM(text="des paroles", source="YouTube Music"),
        mxm=None,
        need_sync=False,
        need_text=True,
        sync_ytm=True,
    )
    assert out.text == "des paroles"
    assert out.text_source == "YouTube Music"
    # need_sync=False → aucune résolution synchro
    assert out.lyrics_synced is None
    assert out.observations == []


def test_texte_non_ecrase_si_deja_present():
    out = resolve_track_synced_lyrics(
        _track(has_lyrics=True, lyrics="déjà là"),
        "X",
        lrclib=None,
        ytm=_FakeYTM(text="autre"),
        mxm=None,
        need_sync=False,
        need_text=True,
        sync_ytm=True,
    )
    assert out.text is None  # Genius/existant a priorité


def test_duration_de_secours_ytm_transmise_a_lrclib():
    # track.duration absent → la durée YTM sert de secours au match LRCLIB.
    lrclib = _FakeLRCLIB(_LRC)
    resolve_track_synced_lyrics(
        _track(duration=None),
        "X",
        lrclib=lrclib,
        ytm=_FakeYTM(lrc=None, duration=183),
        mxm=None,
        need_sync=True,
        need_text=False,
        sync_ytm=True,
    )
    assert lrclib.last_duration == 183


def test_ytm_declare_sa_duree_meme_si_la_fiche_en_a_une():
    """Lot 3 : l'observation `(duration, ytmusic)` est émise — `deezer` reste
    au-dessus dans l'ordre, déclarer ne déplace pas une meilleure source."""
    out = resolve_track_synced_lyrics(
        _track(duration=200),
        "X",
        lrclib=_FakeLRCLIB(None),
        ytm=_FakeYTM(lrc=None, duration=203),
        mxm=None,
        need_sync=True,
        need_text=False,
        sync_ytm=True,
    )
    assert [(o.field, o.value, o.source) for o in out.observations] == [
        ("duration", 203, "ytmusic")
    ]


def test_sans_duree_ytm_aucune_observation_de_duree():
    out = resolve_track_synced_lyrics(
        _track(duration=200),
        "X",
        lrclib=_FakeLRCLIB(None),
        ytm=_FakeYTM(lrc=None, duration=None),
        mxm=None,
        need_sync=True,
        need_text=False,
        sync_ytm=True,
    )
    assert not [o for o in out.observations if o.field == "duration"]


def test_need_sync_false_pas_de_synchro():
    out = resolve_track_synced_lyrics(
        _track(),
        "X",
        lrclib=_FakeLRCLIB(_LRC),
        ytm=_FakeYTM(lrc=_LRC),
        mxm=_FakeMxm(_LRC),
        need_sync=False,
        need_text=False,
        sync_ytm=True,
    )
    assert out.lyrics_synced is None
    assert out.observations == []


def test_paroles_de_secours_refusees_ne_reviennent_pas(data_manager):
    """2026-10-12 : A2H « Pardonne moi » portait les paroles de « Pardonnez-moi »
    servies par YTM. Refusées à la main, le résolveur ne les reprend plus — un
    AUTRE texte, lui, passe."""
    from src.utils.corrections_fiches import memoriser_paroles_refusees

    fiche = _track(has_lyrics=False, lyrics=None)
    fiche.artist = Artist(name="A2H")
    memoriser_paroles_refusees(fiche, "les paroles  d'un autre\nmorceau")

    def resoudre(texte):
        return resolve_track_synced_lyrics(
            fiche,
            "A2H",
            lrclib=None,
            ytm=_FakeYTM(text=texte, source="Source: Musixmatch"),
            mxm=None,
            need_sync=False,
            need_text=True,
            sync_ytm=True,
        )

    assert resoudre("les paroles d'un autre morceau").text is None  # espaces normalisés
    assert resoudre("les vraies paroles").text == "les vraies paroles"


def test_sources_repondues_retenues_ou_ecartees():
    """Une source qui a RENDU un LRC, même écarté (titre d'un autre morceau),
    a répondu : son ancien LRC peut partir. Une source muette, non."""
    lrclib = _FakeLRCLIB()
    lrclib.get_synced = lambda *a, **k: {"lyrics_synced": _LRC, "title": "No Time"}
    out = resolve_track_synced_lyrics(
        _track(title="Time"),
        "X",
        lrclib=lrclib,
        ytm=_FakeYTM(lrc=_LRC_OTHER),
        mxm=None,
        need_sync=True,
        need_text=False,
        sync_ytm=True,
    )
    assert out.lyrics_synced == _LRC_OTHER
    assert out.sources_repondues == {"lrclib", "ytmusic"}
    muet = resolve_track_synced_lyrics(
        _track(),
        "X",
        lrclib=_FakeLRCLIB(),
        ytm=_FakeYTM(lrc=_LRC),
        mxm=None,
        need_sync=True,
        need_text=False,
        sync_ytm=True,
    )
    assert muet.sources_repondues == {"ytmusic"}


def test_une_piste_ytm_refusee_ne_donne_rien(monkeypatch):
    """« Enfants terribles » (2026-11-24) : la piste YTM trouvée par le titre,
    refusée, ne donne ni durée, ni LRC, ni texte."""
    from src.utils import synced_lyrics_resolver

    monkeypatch.setattr(synced_lyrics_resolver, "pistes_ytm_refusees", lambda _t: {"BUxLXviXuLA"})
    ytm = _FakeYTM(lrc=_LRC, text="paroles", duration=248)
    ytm._res["video_id"] = "BUxLXviXuLA"
    out = resolve_track_synced_lyrics(
        _track(duration=232),
        "X",
        lrclib=_FakeLRCLIB(None),
        ytm=ytm,
        mxm=None,
        need_sync=True,
        need_text=True,
        sync_ytm=True,
    )
    assert not [o for o in out.observations if o.source == "ytmusic"]


def test_refus_de_piste_ytm_en_base(data_manager):
    from src.utils import corrections_fiches as cf

    a = Artist(name="Sinik")
    a.id = data_manager.save_artist(a)
    t = Track(title="Enfants terribles", artist=a)
    t.id = data_manager.save_track(t)
    cf.memoriser_piste_ytm_refusee(t, "BUxLXviXuLA")
    assert cf.pistes_ytm_refusees(t) == {"BUxLXviXuLA"}
    assert cf.oublier_piste_ytm_refusee(t, "BUxLXviXuLA")
    assert cf.pistes_ytm_refusees(t) == set()


def test_deezer_n_est_lu_que_si_les_deux_se_contredisent():
    """Deux minutages contredits (2026-12-26) : Deezer, par l'ID, départage. D'accord, il
    n'est pas demandé."""

    class Deezer:
        lus = 0

        def get_synced_par_id(self, deezer_id, libelle):
            self.lus += 1
            return {"lyrics_synced": _decale(9.3), "duration": 60}

    def _decale(s):
        mots = ("alpha", "beta", "gamma", "delta")
        return "\n".join(f"[00:{10 * n + s:05.2f}] {m}" for n, m in enumerate(mots, 1))

    def resoudre(ytm, deezer):
        track = _track(duration=60)
        track.deezer_id = 1
        return resolve_track_synced_lyrics(
            track,
            "X",
            lrclib=_FakeLRCLIB(_LRC),
            ytm=_FakeYTM(ytm),
            deezer=deezer,
            need_sync=True,
            need_text=False,
            sync_ytm=True,
        )

    deezer = Deezer()
    assert resoudre(_decale(0.4), deezer).lyrics_synced_source == "LRCLIB"
    assert deezer.lus == 0
    out = resoudre(_decale(9), deezer)
    assert (out.lyrics_synced_source, out.lyrics_synced_confidence, deezer.lus) == (
        "YouTube Music",
        2,
        1,
    )
    assert {o.source for o in out.observations if o.field == "lyrics_synced"} == {
        "lrclib",
        "ytmusic",
        "deezer_paroles",
    }
