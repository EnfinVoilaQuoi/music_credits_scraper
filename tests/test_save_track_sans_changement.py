"""`save_track` n'écrit que ce qui change (A12 de la revue du 2026-12-22).

Crédits effacés et réinsérés, deux requêtes par observation et par sœur,
`updated_at` posé à chaque passage : 100 % des fiches avaient moins de 16 jours.
"""

import re

import pytest
from sqlalchemy import event, text

from src.models import Artist, Credit, Track
from src.models.track import CreditRole
from src.utils.depot.credits import _COLONNES_D_UN_CREDIT
from src.utils.track_repository import _VALEURS_DE_LA_FICHE

VIEUX = "2020-01-01 00:00:00"


def _credit(nom, source="genius", role=CreditRole.PRODUCER, detail=None):
    return Credit(name=nom, role=role, role_detail=detail, source=source)


@pytest.fixture
def fiche(data_manager):
    dm = data_manager
    artiste = Artist(name="Témoin")
    artiste.id = dm.save_artist(artiste)
    track = Track(title="Morceau", artist=artiste, album="Disque", genius_id=1)
    track.credits = [_credit("A"), _credit("B"), _credit("C", detail="x")]
    dm.save_track(track)
    _vieillir(dm)
    return track


def _vieillir(dm):
    with dm.engine.begin() as conn:
        conn.execute(text("UPDATE tracks SET updated_at = :v"), {"v": VIEUX})


def _maj(dm, track_id):
    with dm.engine.connect() as conn:
        return str(
            conn.execute(
                text("SELECT updated_at FROM tracks WHERE id = :i"), {"i": track_id}
            ).scalar()
        )


def _credits(dm, track_id):
    with dm.engine.connect() as conn:
        return {
            r[1]: (r[0], r[2])
            for r in conn.execute(
                text("SELECT id, name, source FROM credits WHERE track_id = :i"), {"i": track_id}
            )
        }


def _ecritures(dm, geste):
    vues = []

    def noter(_c, _cur, sql, *_a):
        if m := re.match(r"\s*(INSERT|DELETE|UPDATE)[\w ]* (?:INTO |FROM )?(\w+)", sql):
            vues.append((m[1], m[2]))

    event.listen(dm.engine, "before_cursor_execute", noter)
    try:
        geste()
    finally:
        event.remove(dm.engine, "before_cursor_execute", noter)
    return vues


def test_rien_ne_change_rien_ne_s_ecrit(data_manager, fiche):
    avant = _credits(data_manager, fiche.id)
    ecritures = _ecritures(data_manager, lambda: data_manager.save_track(fiche))
    assert _credits(data_manager, fiche.id) == avant, "les lignes gardent leur ID"
    assert not [e for e in ecritures if e[1] == "credits"]
    assert _maj(data_manager, fiche.id).startswith("2020")


def test_seule_la_difference_des_credits_s_ecrit(data_manager, fiche):
    avant = _credits(data_manager, fiche.id)
    fiche.credits = [_credit("A"), _credit("B", source="discogs"), _credit("D")]
    data_manager.save_track(fiche)
    apres = _credits(data_manager, fiche.id)
    assert set(apres) == {"A", "B", "D"}
    assert apres["A"] == avant["A"] and apres["B"][1] == "discogs"
    assert not _maj(data_manager, fiche.id).startswith("2020"), "un crédit changé date la fiche"


@pytest.mark.parametrize(("champ", "valeur"), [("album", "Autre"), ("genre", "rap")])
def test_une_valeur_changee_date_la_fiche(data_manager, fiche, champ, valeur):
    setattr(fiche, champ, valeur)
    data_manager.save_track(fiche)
    assert not _maj(data_manager, fiche.id).startswith("2020")


def test_un_objet_pauvre_n_efface_ni_ne_date(data_manager, fiche):
    """Le COALESCE d'avant : un champ absent n'est pas une valeur."""
    fiche.album = None
    data_manager.save_track(fiche)
    with data_manager.engine.connect() as conn:
        assert conn.execute(text("SELECT album FROM tracks")).scalar() == "Disque"
    assert _maj(data_manager, fiche.id).startswith("2020")


def test_une_identite_ne_se_remplace_pas(data_manager, fiche):
    fiche.spotify_id = "a" * 22
    data_manager.save_track(fiche)
    _vieillir(data_manager)
    fiche.spotify_id = "b" * 22
    data_manager.save_track(fiche)
    with data_manager.engine.connect() as conn:
        assert conn.execute(text("SELECT spotify_id FROM tracks")).scalar() == "a" * 22
    assert _maj(data_manager, fiche.id).startswith("2020")


def test_la_comparaison_couvre_toutes_les_colonnes(data_manager):
    """Une colonne de `credits` oubliée ici ne se réécrirait jamais."""
    with data_manager.engine.connect() as conn:
        credits = {r[1] for r in conn.execute(text("PRAGMA table_info(credits)"))}
        tracks = {r[1] for r in conn.execute(text("PRAGMA table_info(tracks)"))}
    assert credits == {"id", "track_id", *_COLONNES_D_UN_CREDIT}
    assert set(_VALEURS_DE_LA_FICHE) <= tracks
