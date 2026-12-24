"""Paroles synchronisées de Deezer, lues par l'ID de la fiche (2026-12-24) — sans réseau."""

import pytest
import requests

from src.api.deezer_paroles_api import URL_JETON, DeezerParolesAPI, lrc_des_lignes
from src.enrichment.observation import Observation
from src.models.artist import Artist
from src.models.track import Track
from src.services.credits import OptionsCredits, sources_de_la_synchro
from src.utils.synced_lyrics_resolver import resolve_track_synced_lyrics
from tests.lrc_verdict import verdict_lrc

_LRC = "[00:10.00]alpha\n[00:20.00]beta\n[00:30.00]gamma"
_AUTRE = "[00:11.00]un\n[00:21.00]deux\n[00:31.00]trois"


class _Reponse:
    headers: dict = {}

    def __init__(self, corps, status=200):
        self._corps, self.status_code = corps, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return self._corps


class _Session:
    def __init__(self, corps, status=200):
        self.corps, self.status, self.jetons, self.lectures = corps, status, 0, 0

    def get(self, url, **_):
        assert url == URL_JETON
        self.jetons += 1
        return _Reponse({"jwt": "x"})

    def post(self, url, **_):
        self.lectures += 1
        return _Reponse(self.corps, self.status)


def _client(corps, status=200):
    api = DeezerParolesAPI(pause_s=0)
    api.session = _Session(corps, status)
    return api


def _corps(lignes):
    return {
        "data": {
            "track": {
                "id": "1",
                "title": "Solo",
                "duration": 200,
                "lyrics": {"id": "9", "synchronizedLines": lignes},
            }
        }
    }


def test_lignes_deezer_en_lrc():
    lignes = [
        {"milliseconds": 61_234, "line": " alpha "},
        {"milliseconds": 62_000, "line": ""},
        {"milliseconds": None, "line": "sans temps"},
        {"milliseconds": 59_999, "line": "arrondi"},
    ]
    assert lrc_des_lignes(lignes) == "[01:01.23]alpha\n[01:00.00]arrondi"
    assert lrc_des_lignes([]) is None
    assert lrc_des_lignes(None) is None


def test_lecture_par_id_et_jeton_reutilise():
    api = _client(_corps([{"milliseconds": 10_000, "line": "alpha"}]))
    assert api.get_synced_par_id(1) == {
        "lyrics_synced": "[00:10.00]alpha",
        "title": "Solo",
        "duration": 200,
    }
    api.get_synced_par_id(2)
    assert (api.session.jetons, api.session.lectures) == (1, 2)


@pytest.mark.parametrize(
    "corps",
    [
        _corps([]),
        {
            "data": {"track": {"id": "1", "title": "Solo", "duration": 200, "lyrics": None}},
            "errors": [{"type": "LyricsNotFoundError"}],
        },
    ],
)
def test_sans_paroles_est_une_absence(corps, monkeypatch):
    verdicts = _ecouter(monkeypatch)
    assert _client(corps).get_synced_par_id(1) is None
    assert verdicts == ["absent"]


def test_une_reponse_en_erreur_n_est_pas_une_absence(monkeypatch):
    verdicts = _ecouter(monkeypatch)
    corps = {"data": None, "errors": [{"type": "JwtTokenExpiredError"}]}
    assert _client(corps).get_synced_par_id(1) is None
    assert verdicts == ["parse_error"]


def test_un_refus_n_est_pas_reessaye():
    api = _client({}, status=403)
    assert api.get_synced_par_id(1) is None
    assert api.session.lectures == 1


def _ecouter(monkeypatch):
    """Les verdicts déclarés par le client, dans l'ordre."""
    from src.observability.source_usage import Observation as Appel

    verdicts = []
    for nom in ("absent", "parse_error"):
        monkeypatch.setattr(Appel, nom, lambda self, *a, _n=nom, **k: verdicts.append(_n))
    return verdicts


class _Deezer:
    def __init__(self, lrc=_LRC):
        self.lrc, self.lus = lrc, []

    def get_synced_par_id(self, deezer_id, libelle=""):
        self.lus.append(deezer_id)
        return {"lyrics_synced": self.lrc, "title": "x", "duration": 200} if self.lrc else None


class _Lrclib:
    def get_synced(self, *a, **k):
        return {"lyrics_synced": _AUTRE, "duration": 200}


class _Mxm:
    appele = False

    def get_synced_as_source3(self, *a, **k):
        self.appele = True
        return {"lrc": _AUTRE, "source": "Musixmatch", "confidence": 1, "note": ""}


def _track(deezer_id=42, paroles=None):
    t = Track(title="Solo", artist=Artist(name="X"))
    t.duration, t.album, t.deezer_id = 200, "Album", deezer_id
    if paroles:
        t.lyrics.text, t.lyrics.source, t.lyrics.present = paroles, "genius", True
    return t


def _resoudre(track, **clients):
    return resolve_track_synced_lyrics(
        track, "X", need_sync=True, need_text=False, sync_ytm=False, **clients
    )


def test_deezer_sert_quand_lrclib_n_a_rien_et_avant_musixmatch():
    deezer, mxm = _Deezer(), _Mxm()
    out = _resoudre(_track(), deezer=deezer, mxm=mxm)
    assert (out.lyrics_synced, out.lyrics_synced_source, out.synced_kind) == (
        _LRC,
        "Deezer",
        "deezer",
    )
    assert deezer.lus == [42] and not mxm.appele
    assert {(o.field, o.source) for o in out.observations} == {
        ("lyrics_synced", "deezer_paroles"),
        ("lrc_duree_audio", "deezer_paroles"),
    }


def test_deezer_n_est_pas_lu_quand_lrclib_a_repondu():
    deezer = _Deezer()
    out = _resoudre(_track(), lrclib=_Lrclib(), deezer=deezer)
    assert out.synced_kind == "lrclib" and deezer.lus == []


def test_deezer_vide_laisse_la_main_a_musixmatch():
    out = _resoudre(_track(), deezer=_Deezer(lrc=None), mxm=_Mxm())
    assert out.synced_kind == "musixmatch"


def test_sans_id_deezer_aucune_lecture():
    deezer = _Deezer()
    assert _resoudre(_track(deezer_id=None), deezer=deezer).lyrics_synced is None
    assert deezer.lus == []


def test_un_lrc_dementi_par_genius_est_ecarte():
    paroles = "Le vent souffle fort sur la plaine ce soir\nLes chevaux courent vers la rivière"
    etranger = "\n".join(
        f"[00:{10 + i}.00]{mot} toujours"
        for i, mot in enumerate(
            ["argent", "boulot", "quartier", "rime", "studio", "micro", "béton", "galère"]
        )
    )
    out = _resoudre(_track(paroles=paroles), deezer=_Deezer(etranger))
    assert out.lyrics_synced is None and out.observations == []
    assert out.sources_repondues == {"deezer_paroles"}


def _obs(source, lrc):
    return Observation("lyrics_synced", lrc, source)


def test_verdict_deezer_cede_a_lrclib_et_precede_le_calage():
    deezer, calage = _obs("deezer_paroles", _LRC), _obs("calage", _AUTRE)
    assert verdict_lrc([deezer, _obs("lrclib", _AUTRE)], 200).source == "LRCLIB"
    assert verdict_lrc([calage, deezer], 200).source == "Deezer"
    assert verdict_lrc([calage], 200).source == "Calage audio"


def test_options_deezer_active_par_defaut():
    assert "deezer_paroles" in sources_de_la_synchro(OptionsCredits())
    assert "deezer_paroles" not in sources_de_la_synchro(OptionsCredits(sync_deezer=False))


def test_couper_lrclib_et_ytm_coupe_encore_la_synchro():
    """Les commandes écrites avant Deezer (`--no-lrclib --no-ytm`) gardent leur sens."""
    coupees = {"sync_lrclib": False, "sync_ytm": False}
    assert not OptionsCredits(**coupees).sync
    assert OptionsCredits(**coupees, sync_deezer=True).sync
