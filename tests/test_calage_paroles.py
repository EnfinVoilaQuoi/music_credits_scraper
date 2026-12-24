"""Calage des paroles sur l'audio : la partie pure (`src/audio/calage.py`, 2026-12-24)."""

import importlib.util
from pathlib import Path

from src.audio.calage import (
    SCORE_MIN,
    lignes_chantees,
    lrc_du_calage,
    motif_de_refus,
    mots_a_caler,
)

_CHEMIN = Path(__file__).resolve().parent.parent / "scripts" / "caler_paroles.py"
_spec = importlib.util.spec_from_file_location("caler_paroles", _CHEMIN)
caler_paroles = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(caler_paroles)


def test_les_entetes_ne_se_chantent_pas():
    assert lignes_chantees("[Couplet 1 : X]\nUn vers\n\n  [Refrain]\nDeux [x2]\n") == [
        "Un vers",
        "Deux [x2]",
    ]
    assert lignes_chantees(None) == []


def test_mots_dans_l_alphabet_du_modele():
    assert mots_a_caler("J’suis l’cœur, à 16 ans !", {16: "seize"}.get) == [
        "j'suis",
        "l'coeur",
        "a",
        "seize",
        "ans",
    ]
    assert mots_a_caler("... !?") == []


def test_lrc_sans_les_lignes_non_calees():
    lignes = [
        {"debut": 59.999, "texte": "alpha"},
        {"debut": None, "texte": "…"},
        {"debut": 61.234, "texte": "beta"},
    ]
    assert lrc_du_calage(lignes) == "[01:00.00]alpha\n[01:01.23]beta"
    assert lrc_du_calage([]) is None


def test_un_audio_d_une_autre_duree_est_refuse():
    """Bukowski « Écriture automatique » : bon score, vidéo de 270 s pour un disque de 255."""
    assert "autre version" in motif_de_refus(0.73, 270, 255)
    assert motif_de_refus(0.72, 212, 211) is None
    assert "score" in motif_de_refus(SCORE_MIN - 0.01, 211, 211)
    assert "pas de durée" in motif_de_refus(0.9, 211, None)


def test_fichiers_nommes_par_l_id_de_la_fiche():
    noms = ["1234.flac", "1239 - Chanson pour ton fils.mp3", "1240.txt", "x.mp3"]
    trouves = caler_paroles.fichiers_par_fiche(noms)
    assert trouves == {
        1234: "1234.flac",
        1239: "1239 - Chanson pour ton fils.mp3",
    }
