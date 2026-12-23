"""Constats de gravité basse de la revue du 2026-12-22 (codes B9 à F13)."""

import itertools
import logging
from types import SimpleNamespace

import pytest

from src.models import Artist
from src.utils.bpm_vote import reconcile_bpm
from src.utils.title_matching import normalize_title, strip_featuring


def test_b11_indecidable_ne_fait_pas_compter_les_vues():
    from src.utils.vues_comptees import DETECTEUR, cles_validees

    verdicts = {
        (DETECTEUR, "a"): {"verdict": "normal"},
        (DETECTEUR, "b"): {"verdict": "indecidable"},
        ("autre", "c"): {"verdict": "normal"},
    }
    dm = SimpleNamespace(verdicts_revue=lambda _i: verdicts)
    assert cles_validees(dm, 1) == {"a"}


@pytest.mark.parametrize(
    "titre, attendu",
    [
        ("YO feat. Headie One (Remix)", "YO (Remix)"),
        ("American Boy ft. Kanye West (Lost Frequencies Remix)", None),
        ("Les vrais savent feat. X [Live]", "Les vrais savent [Live]"),
        # Rien ne change : pas une version, ou un titre de vidéo.
        ("Titre feat. X (Clip officiel)", "Titre"),
        ("Artiste feat. X - Titre (Remix)", "Artiste"),
        ("Titre feat. X", "Titre"),
        ("Titre (feat. X) (Remix)", "Titre (Remix)"),
    ],
)
def test_c12_le_groupe_de_version_reste(titre, attendu):
    if attendu is None:
        attendu = "American Boy (Lost Frequencies Remix)"
    assert strip_featuring(titre) == attendu


def test_c12_un_remix_n_est_plus_l_original():
    assert normalize_title("YO feat. Headie One (Remix)") != normalize_title("YO")


def test_c14_le_bpm_ne_depend_pas_de_l_ordre_des_observations():
    cas = [("reccobeats", 82), ("getsongbpm", 170), ("deezer", 85)]
    assert len({reconcile_bpm(list(p))[:2] for p in itertools.permutations(cas)}) == 1


def test_d19_un_cache_illisible_laisse_une_copie(tmp_path, monkeypatch):
    from src.services import tracklists_genius

    fichier = tmp_path / "tracklists_genius.json"
    fichier.write_text("{coupé", encoding="utf-8")
    monkeypatch.setattr(tracklists_genius, "FICHIER", fichier)
    assert tracklists_genius._charger() == {}
    tracklists_genius._sauver({"1": {}})
    assert tracklists_genius._charger() == {"1": {}}
    assert len(list(tmp_path.glob("*.illisible-*"))) == 1


def test_c11_un_code_barres_a_zero_de_tete_se_trouve(tmp_path):
    import sqlite3
    from contextlib import closing

    from src.utils.appartenance_disque import CatalogueDuBrut

    with closing(sqlite3.connect(tmp_path / "b.db")) as brut:
        brut.execute(
            "CREATE TABLE brut (source TEXT, requete TEXT, corps BLOB, derniere_lecture TEXT)"
        )
        brut.executemany(
            "INSERT INTO brut VALUES ('itunes', ?, '{}', '2026-12-01')",
            [
                ("https://itunes.apple.com/lookup?upc=0602435&entity=song",),
                ("https://itunes.apple.com/lookup?upc=9602435&entity=song",),
            ],
        )
        lues = [r for r, _ in CatalogueDuBrut._lignes_itunes(brut, ((), (), {"602435"}))]
    assert lues == ["https://itunes.apple.com/lookup?upc=0602435&entity=song"]


def test_d14_une_pochette_illisible_cede_a_deezer(monkeypatch, tmp_path):
    from src.utils import media_enricher as me

    essais = []

    def telecharger(url, base):
        essais.append(url)
        return tmp_path / "ok.jpg" if url == "deezer" else None

    monkeypatch.setattr(me, "download_image", telecharger)
    monkeypatch.setattr(me, "existing_image", lambda _b: None)
    track = SimpleNamespace(
        title="2025",
        album=None,
        release_date=None,
        media=SimpleNamespace(artwork_url="https://youtu.be/x", cover_path=None),
    )
    soi = SimpleNamespace(
        tracks=[track],
        artist=SimpleNamespace(name="A"),
        force=False,
        should_stop=lambda: False,
        progress=lambda _t: None,
        report=me.MediaReport(),
        _interprete=lambda _t: "A",
        _deezer_track_cover=lambda *_a: "deezer",
        _rel=str,
    )
    me._MediaRun._album_and_single_covers(soi)
    assert essais == ["https://youtu.be/x", "deezer"]
    assert track.media.cover_path


def test_b9_un_cas_en_echec_se_lit_et_n_arrete_pas_les_suivants(monkeypatch, data_manager, caplog):
    from src.services import revue_auto
    from src.services.panneau.correcteurs import moteur

    artiste = Artist(name="Paco")
    artiste.id = data_manager.save_artist(artiste)
    artiste.tracks = [SimpleNamespace(id=n) for n in (1, 2)]
    cas = [
        SimpleNamespace(detecteur="d", cle=str(n), track_id=n, morceau=f"M{n}", preuves={})
        for n in (1, 2)
    ]

    def geste(_dm, _track, c):
        if c.track_id == 1:
            raise ValueError("sans morceau")
        return "fait", {}

    monkeypatch.setattr(moteur, "charger_contexte", lambda *_a: None)
    monkeypatch.setattr(moteur, "analyser", lambda *_a: None)
    monkeypatch.setattr(moteur, "a_corriger", lambda *_a: [(c, None) for c in cas])
    monkeypatch.setitem(revue_auto._CORRECTEURS, "d", ("agir", geste))
    monkeypatch.setattr(moteur, "_avec_photo", lambda dm, t, c, g: g(dm, t, c))
    monkeypatch.setattr(data_manager, "journaliser_correction", lambda *_a: None)
    monkeypatch.setattr(data_manager, "retirer_signalement", lambda *_a: None)
    with caplog.at_level(logging.WARNING):
        bilan = revue_auto.corriger(data_manager, artiste)
    assert bilan.appliquees == ["fait"] and bilan.echecs == ["M1 : sans morceau"]
    assert "sans morceau" in caplog.text and "fiche 1" in caplog.text


def test_f13_les_certifs_ajoutees_se_rangent():
    from src.utils.cert_matcher import trier_certs

    certs = [
        {"country": p, "body": b, "certification": c, "certification_date": "2020-01-01"}
        for p, b, c in (("US", "RIAA", "Gold"), ("FR", "SNEP", "Or"))
    ]
    assert [c["body"] for c in trier_certs(certs)] == ["SNEP", "RIAA"]
