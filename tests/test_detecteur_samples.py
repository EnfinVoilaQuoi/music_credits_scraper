"""Détecteur de panneau 🎼 : conflit de type de sample entre Genius et WhoSampled."""

from types import SimpleNamespace

from src.services.panneau.detecteurs.samples import type_de_sample_divergent
from src.services.panneau.detecteurs.table import DETECTEURS


def _track(tid=1):
    return SimpleNamespace(id=tid, title="Morceau")


def _ctx(lignes):
    return SimpleNamespace(samples={1: lignes})


def test_conflit_de_type_sur_le_meme_original():
    lignes = [
        {"source": "genius", "type": "interpolates", "sampled_track_id": 42, "sampled_title": "O"},
        {"source": "whosampled", "type": "samples", "sampled_track_id": 42, "sampled_title": "O"},
    ]
    verdict = type_de_sample_divergent(_track(), _ctx(lignes))
    assert verdict is not None
    motif, preuves = verdict
    assert "désaccord" in motif and "O" in motif
    assert preuves["conflits"] == [("O", "interpolates", "samples")]


def test_accord_de_type_ne_donne_rien():
    lignes = [
        {"source": "genius", "type": "samples", "sampled_track_id": 42, "sampled_title": "O"},
        {"source": "whosampled", "type": "samples", "sampled_track_id": 42, "sampled_title": "O"},
    ]
    assert type_de_sample_divergent(_track(), _ctx(lignes)) is None


def test_une_seule_source_ne_donne_rien():
    lignes = [{"source": "whosampled", "type": "interpolates", "sampled_title": "O"}]
    assert type_de_sample_divergent(_track(), _ctx(lignes)) is None


def test_originaux_differents_ne_se_confondent_pas():
    lignes = [
        {"source": "genius", "type": "samples", "sampled_title": "A", "sampled_artist": "X"},
        {
            "source": "whosampled",
            "type": "interpolates",
            "sampled_title": "B",
            "sampled_artist": "Y",
        },
    ]
    assert type_de_sample_divergent(_track(), _ctx(lignes)) is None


def test_conflit_regroupe_par_titre_sans_track_id():
    lignes = [
        {
            "source": "genius",
            "type": "samples",
            "sampled_title": "Solaire",
            "sampled_artist": "Yaron",
        },
        {
            "source": "whosampled",
            "type": "interpolates",
            "sampled_title": "Solaire",
            "sampled_artist": "Yaron",
        },
    ]
    verdict = type_de_sample_divergent(_track(), _ctx(lignes))
    assert verdict is not None and verdict[1]["conflits"] == [
        ("Solaire", "samples", "interpolates")
    ]


def test_detecteur_enregistre_dans_la_table():
    assert any(d.code == "sample_type" for d in DETECTEURS)
