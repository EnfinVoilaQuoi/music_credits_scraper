"""`scripts/refuser_piste_ytm.py` retire TOUT ce que la piste refusée a donné.

Médine, « Enfant du destin - Jihad - Acoustic » portait la durée, les paroles et
le LRC de « David » (2026-12-22) ; le script ne retirait que l'observation de durée.
"""

import importlib.util
from pathlib import Path

import pytest

from src.enrichment.observation import Observation
from src.models import Artist, Track
from src.utils.corrections_fiches import pistes_ytm_refusees

_CHEMIN = Path(__file__).resolve().parent.parent / "scripts" / "refuser_piste_ytm.py"
_spec = importlib.util.spec_from_file_location("refuser_piste_ytm", _CHEMIN)
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)

LRC = "\n".join(f"[00:{i:02d}.00]ligne{i} mot{i}" for i in range(30))


@pytest.fixture
def refuser(data_manager, monkeypatch):
    monkeypatch.setattr("src.utils.data_manager.DataManager", lambda: data_manager)
    monkeypatch.setattr("src.utils.logger.configurer_journaux", lambda *a, **k: None)
    monkeypatch.setattr(
        "src.utils.database_backup.get_backup_manager",
        lambda: type("B", (), {"create_backup": staticmethod(lambda nom: "copie")})(),
    )

    def _fiche(source_paroles, *durees):
        a = Artist(name="Médine")
        a.id = data_manager.save_artist(a)
        t = Track(title="Jihad - Acoustic", artist=a, genius_id=1, duration=145)
        t.lyrics.text, t.lyrics.source, t.lyrics.present = "ligne1 mot1", source_paroles, True
        t.observations = [Observation("duration", v, s) for s, v in durees]
        t.observations.append(Observation("lyrics_synced", LRC, "ytmusic"))
        t.lyrics.synced, t.lyrics.synced_source = LRC, "YouTube Music"
        data_manager.save_track(t)
        assert script.main([str(t.id), "--video", "KbbkNWLnXos", "--apply"]) == 0
        (relue,) = data_manager.get_artist_tracks(a.id)
        assert pistes_ytm_refusees(relue) == {"KbbkNWLnXos"}
        return relue

    return _fiche


def test_paroles_lrc_et_duree_partent(refuser):
    t = refuser("Source: LyricFind", ("ytmusic", 145))
    assert (t.lyrics.text, t.lyrics.synced, t.duration) == (None, None, None)


def test_la_duree_d_un_catalogue_et_les_paroles_genius_restent(refuser):
    t = refuser("genius", ("ytmusic", 145), ("deezer", 287))
    assert t.duration == 287 and t.lyrics.text == "ligne1 mot1"
