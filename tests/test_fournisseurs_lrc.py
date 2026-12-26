"""Qui a fait le LRC que YouTube Music sert (LyricFind, Musixmatch), 2026-12-26."""

from __future__ import annotations

import json

import pytest

from scripts.poser_fournisseurs_lrc import fournisseurs_du_brut
from src.enrichment.observation import Observation
from src.utils.lrc_garde import CHAMP_FOURNISSEUR, fournisseur_du_lrc
from tests.aide_fiches import artiste_en_base, fiche_en_base

LRC = "[00:01.00]un\n[00:05.50]deux"


@pytest.mark.parametrize(
    ("libelle", "attendu"),
    [("Source: LyricFind", "lyricfind"), ("YouTube Music", None), (None, None), ("Source: ", None)],
)
def test_le_libelle_de_youtube_music(libelle, attendu):
    assert fournisseur_du_lrc(libelle) == attendu


def _reponse(source):
    lignes = [
        {"lyricLine": x, "cueRange": {"startTimeMilliseconds": str(ms)}}
        for x, ms in (("un", 1000), ("deux", 5500))
    ]
    return json.dumps({"a": [{"timedLyricsData": lignes, "sourceMessage": source}]}).encode()


def test_le_brut_nomme_le_fournisseur():
    lu = fournisseurs_du_brut([("r", _reponse("Source: Musixmatch"), None, None)])
    assert lu == {LRC: "musixmatch"}
    deux = [("r", _reponse(f"Source: {s}"), None, None) for s in ("Musixmatch", "LyricFind")]
    assert fournisseurs_du_brut(deux) == {}


def _fournisseurs(dm, fiche):
    return [o.value for o in dm.get_observations(fiche) if o.field == CHAMP_FOURNISSEUR]


def test_pose_puis_oublie_avec_son_lrc(data_manager):
    fiche = fiche_en_base(data_manager, artiste_en_base(data_manager, "Isha"), "Un").id
    data_manager.upsert_observations(fiche, [Observation("lyrics_synced", LRC, "ytmusic")])
    assert data_manager.poser_fournisseurs_lrc([(fiche, "un autre LRC", "lyricfind")]) == 0
    assert data_manager.poser_fournisseurs_lrc([(fiche, LRC, "lyricfind")]) == 1
    assert _fournisseurs(data_manager, fiche) == ["lyricfind"]
    # Un LRC relu, différent, sans fournisseur : l'ancien ne le décrit plus.
    autre = LRC.replace("05.50", "09.00")
    data_manager.upsert_observations(fiche, [Observation("lyrics_synced", autre, "ytmusic")])
    assert _fournisseurs(data_manager, fiche) == []
