"""Ce qu'aucun test ne voyait dans la fusion (mutants survivants du 2026-12-25)."""

from sqlalchemy import text

from src.models import Artist
from src.utils import corrections_fiches as cf
from tests.aide_fiches import fiche_en_base as _fiche
from tests.test_fusion_ne_perd_rien import _colonnes, _poser


def _artiste(dm):
    a = Artist(name="Aketo")
    a.id = dm.save_artist(a)
    return a


def _editions(dm, tid):
    with dm.engine.connect() as conn:
        return conn.execute(
            text("SELECT deezer_id, spotify_id, isrc FROM track_editions WHERE track_id = :t"),
            {"t": tid},
        ).all()


def test_une_page_deezer_refusee_ne_revient_pas_en_edition(data_manager):
    dm = data_manager
    a = _artiste(dm)
    gardee = _fiche(dm, a, "Venin", genius_id=1, deezer_id=10)
    absorbee = _fiche(dm, a, "Venins", deezer_id=20)
    cf.memoriser_deezer_refuse(gardee, 20)
    assert dm.merge_tracks(gardee.id, absorbee.id)
    assert _editions(dm, gardee.id) == []


def test_l_edition_deezer_ne_porte_pas_un_id_ou_un_isrc_refuse(data_manager):
    dm = data_manager
    a = _artiste(dm)
    gardee = _fiche(dm, a, "Venin", genius_id=1, deezer_id=10)
    absorbee = _fiche(dm, a, "Venins", deezer_id=20)
    _poser(dm, absorbee.id, spotify_id="A" * 22, isrc="FRX990000001")
    cf.memoriser_id_refuse(gardee, "A" * 22)
    cf.memoriser_isrc_refuse(gardee, "FRX990000001")
    assert dm.merge_tracks(gardee.id, absorbee.id)
    assert [tuple(map(str, e)) for e in _editions(dm, gardee.id)] == [("20", "None", "None")]


def test_les_colonnes_d_un_id_refuse_ne_passent_pas_sans_lui(data_manager):
    dm = data_manager
    a = _artiste(dm)
    gardee = _fiche(dm, a, "Venin", genius_id=1)
    absorbee = _fiche(dm, a, "Venins", deezer_id=20)
    _poser(dm, absorbee.id, deezer_url="https://www.deezer.com/track/20")
    cf.memoriser_deezer_refuse(gardee, 20)
    assert dm.merge_tracks(gardee.id, absorbee.id)
    ligne = _colonnes(dm, gardee.id, "deezer_id", "deezer_url")
    assert (ligne["deezer_id"], ligne["deezer_url"]) == (None, None)


def test_une_fiche_parue_n_est_pas_inedite_apres_fusion(data_manager):
    dm = data_manager
    a = _artiste(dm)
    gardee = _fiche(dm, a, "Venin", genius_id=1)
    absorbee = _fiche(dm, a, "Venins", deezer_id=20)
    _poser(dm, gardee.id, unreleased=0)
    _poser(dm, absorbee.id, unreleased=1)
    assert dm.merge_tracks(gardee.id, absorbee.id)
    assert _colonnes(dm, gardee.id, "unreleased")["unreleased"] == 0


def test_la_place_de_la_gardee_sur_le_disque_reste(data_manager):
    dm = data_manager
    a = _artiste(dm)
    gardee = _fiche(dm, a, "Venin", genius_id=1)
    absorbee = _fiche(dm, a, "Venins", deezer_id=20)
    with dm.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO releases (id, artist_id, title, identity_key) "
                "VALUES (1, :a, 'D', 'k1')"
            ),
            {"a": a.id},
        )
        for tid, n, s in ((gardee.id, 3, "manual"), (absorbee.id, 9, "deezer")):
            conn.execute(
                text(
                    "INSERT INTO release_tracks (release_id, track_id, source, matched_by, disc_number, track_number, "
                    "position_source) VALUES (1, :t, :s, 'deezer_id', 1, :n, :s)"
                ),
                {"t": tid, "n": n, "s": s},
            )
    assert dm.merge_tracks(gardee.id, absorbee.id)
    with dm.engine.connect() as conn:
        lien = conn.execute(text("SELECT track_number, position_source FROM release_tracks")).all()
    assert [tuple(x) for x in lien] == [(3, "manual")]
