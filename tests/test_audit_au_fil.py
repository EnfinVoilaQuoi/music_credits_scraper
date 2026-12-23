"""Un audit long se garde au fil et se reprend (`audit_au_fil`, 2026-12-08 :
l'audit de la base entière, coupé par son délai après 90 min, n'avait rien laissé)."""

import json

import pytest

from src.models import Artist, Track
from src.services import audit as au
from src.services.audit_au_fil import FilDAudit, chemin_partiel
from src.services.familles_audit import assemblage


class Coupure(Exception):
    pass


@pytest.fixture
def base(data_manager):
    for nom in ("Booba", "Kaaris"):
        artiste = Artist(name=nom)
        artiste.id = data_manager.save_artist(artiste)
        for i in range(2):
            t = Track(title=f"Titre {nom} {i}", artist=artiste)
            t.genius_id = 1000 + i + (10 if nom == "Kaaris" else 0)
            data_manager.save_track(t)
    return data_manager


def _couper_a(monkeypatch, nom_fonction):
    def coupe(*_a, **_k):
        raise Coupure

    monkeypatch.setattr(assemblage, nom_fonction, coupe)


def _compter(monkeypatch, nom_fonction) -> list:
    appels = []
    vraie = getattr(assemblage, nom_fonction)

    def comptee(*a, **k):
        appels.append(1)
        return vraie(*a, **k)

    monkeypatch.setattr(assemblage, nom_fonction, comptee)
    return appels


def _identique(a, b):
    assert [vars(c) for c in a.cas] == [vars(c) for c in b.cas]
    assert a.couverture_durees == b.couverture_durees


def test_un_audit_fini_retire_son_partiel_et_rend_le_meme_resultat(base, tmp_path):
    partiel = chemin_partiel(tmp_path / "audit.json")
    sans = au.auditer(base)
    avec = au.auditer(base, partiel=partiel)
    _identique(sans, avec)
    assert not partiel.exists()


def test_une_coupure_garde_les_etapes_faites_et_la_relance_les_reprend(base, tmp_path, monkeypatch):
    partiel = chemin_partiel(tmp_path / "audit.json")
    reference = au.auditer(base)
    with monkeypatch.context() as m:
        _couper_a(m, "colonnes_verdict")
        with pytest.raises(Coupure):
            au.auditer(base, partiel=partiel)
    gardees = json.loads(partiel.read_text(encoding="utf-8"))["etapes"]
    assert "doublon_equivalent" in gardees and "colonne_verdict" not in gardees

    appels = _compter(monkeypatch, "doublons_equivalents")
    _identique(reference, au.auditer(base, partiel=partiel))
    assert appels == []  # repris du partiel, pas recalculé
    assert not partiel.exists()


def test_le_panneau_se_garde_artiste_par_artiste(base, tmp_path, monkeypatch):
    partiel = chemin_partiel(tmp_path / "audit.json")
    reference = au.auditer(base)
    with monkeypatch.context() as m:
        _couper_a(m, "ids_partages_entre_artistes")
        with pytest.raises(Coupure):
            au.auditer(base, partiel=partiel)
    gardees = json.loads(partiel.read_text(encoding="utf-8"))["etapes"]
    assert [e for e in gardees if e.startswith("panneau ")] == [
        "panneau 1/2 : Booba",
        "panneau 2/2 : Kaaris",
    ]
    _identique(reference, au.auditer(base, partiel=partiel))


def test_une_base_ecrite_entre_deux_essais_fait_repartir_de_zero(base, tmp_path, monkeypatch):
    partiel = chemin_partiel(tmp_path / "audit.json")
    with monkeypatch.context() as m:
        _couper_a(m, "colonnes_verdict")
        with pytest.raises(Coupure):
            au.auditer(base, partiel=partiel)
    artiste = base.get_artist_by_name("Booba")
    base.save_track(Track(title="Nouveau", artist=artiste))

    appels = _compter(monkeypatch, "doublons_equivalents")
    au.auditer(base, partiel=partiel)
    assert appels == [1]


def test_un_autre_perimetre_ne_reprend_pas(base, tmp_path, monkeypatch):
    partiel = chemin_partiel(tmp_path / "audit.json")
    with monkeypatch.context() as m:
        _couper_a(m, "colonnes_verdict")
        with pytest.raises(Coupure):
            au.auditer(base, partiel=partiel)
    appels = _compter(monkeypatch, "doublons_equivalents")
    au.auditer(base, ["Booba"], partiel=partiel)
    assert appels == [1]


def test_une_ecriture_pendant_l_audit_retire_le_partiel(base, tmp_path):
    partiel = chemin_partiel(tmp_path / "audit.json")
    fil = FilDAudit(partiel, base.db_path, {"noms": None})
    fil.etape("a", lambda: [])
    assert partiel.exists()
    artiste = base.get_artist_by_name("Booba")
    base.save_track(Track(title="Écrite pendant", artist=artiste))
    fil.etape("b", lambda: [])
    assert not partiel.exists()
    fil.terminer()


def test_sans_partiel_rien_n_est_ecrit(base, tmp_path):
    fil = FilDAudit(None, base.db_path, {})
    assert fil.etape("a", lambda: [1, 2]) == [1, 2]
    fil.terminer()
    assert list(tmp_path.glob("*.partiel.json")) == []
