"""Le disque solo d'un membre, que Deezer crédite en bloc à son groupe : trois
disques d'Ill Bill avaient fait 36 fiches chez La Coka Nostra (2026-12-22)."""

from __future__ import annotations

import sqlite3

import pytest

from src.services import audit, revue
from src.services import politiques_revue as pol

BILL, LCN, NP, SLAINE = 6490, 427572, 6489, 77
_EN_BLOC = [(BILL, "Ill Bill"), (LCN, "La Coka Nostra"), (NP, "Non Phixion")]
_DISQUE = {
    "id": 957406021,
    "title": "BILLY",
    "artist_id": BILL,
    "artist_name": "Ill Bill",
    "contributors": _EN_BLOC,
    "nb_tracks": 23,
}
_MEMBRES = frozenset({"ill bill", "slaine", "everlast"})


def _juger(credits=_EN_BLOC, album=_DISQUE, membres=_MEMBRES, detecteur="deezer_apparition", **e):
    piste = {
        "id": 7,
        "title": "Hell Awaits",
        "duration": 200,
        "artist_name": "Ill Bill",
        "contributors": [list(c) for c in credits],
    }
    cas = revue.Cas(
        detecteur, None, "Hell Awaits", "", 0, {"ecart": {"piste": piste, "album": album, **e}}, "k"
    )
    return pol.arbitrage_deezer(
        cas,
        None,
        revue.contexte([]),
        {},
        {LCN},
        lire_deezer=lambda _i: {"contributors": [{"id": i, "name": n} for i, n in credits]},
        membres=membres,
    )


class TestCreation:
    def test_pas_de_fiche(self):
        for d in ("deezer_apparition", "deezer_album_absent"):
            assert _juger(detecteur=d).action == "normal"

    def test_un_autre_membre_credite_va_a_l_humain(self):
        """« Scars » : Slaine et Everlast, peut-être un vrai morceau du groupe."""
        assert _juger([*_EN_BLOC, (SLAINE, "Slaine")]) is None

    def test_un_vrai_disque_commun_se_cree(self):
        """*Balafrés* de Swift Guad, Paco et Itam : aucun lien de membre."""
        assert _juger(membres=frozenset()).action == "deezer_appliquer"

    def test_le_groupe_invite_sur_une_seule_piste_se_cree(self):
        album = {**_DISQUE, "contributors": [(BILL, "Ill Bill")]}
        assert _juger(album=album).action == "deezer_appliquer"

    def test_un_disque_a_deux_n_est_pas_un_credit_en_bloc(self):
        duo = _EN_BLOC[:2]
        assert _juger(duo, {**_DISQUE, "contributors": duo}).action == "deezer_appliquer"


@pytest.fixture
def base():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript(f"""
        CREATE TABLE artists (id, name, deezer_id);
        CREATE TABLE artist_relations (artist_id, related_name, kind, status);
        CREATE TABLE releases (id, credited_artist_name, deezer_album_id);
        CREATE TABLE release_tracks (track_id, release_id);
        CREATE TABLE acceptations (artiste, nature, valeur);
        INSERT INTO artists VALUES (1, 'La Coka Nostra', {LCN});
        INSERT INTO artist_relations VALUES (1, 'Ill Bill', 'has_member', 'confirmed');
        INSERT INTO releases VALUES (5, 'Ill Bill', 957406021);
        INSERT INTO release_tracks VALUES (11, 5), (12, 5), (13, 5), (14, 5);
        """)
    yield c
    c.close()


def _pistes():
    return [
        {
            "id": i,
            "artist_id": 1,
            "artiste": "La Coka Nostra",
            "genius_id": 9064562 if i == 14 else None,
            "deezer_id": i,
            "title": f"T{i}",
        }
        for i in (11, 12, 13, 14)
    ]


def _lire(chemin):
    credits = [{"id": i, "name": n} for i, n in _EN_BLOC]
    if chemin.startswith("album/"):
        return {
            "title": "BILLY",
            "artist": {"id": BILL, "name": "Ill Bill"},
            "contributors": credits,
            "nb_tracks": 23,
        }
    return {"contributors": credits}


class TestFamille:
    def test_un_cas_par_disque_sans_la_fiche_a_page_genius(self, base):
        """La seule page Genius du disque (« Jordan 3's ») ne le cache pas."""
        (cas,) = audit.disques_en_bloc(base, _pistes(), _lire)
        assert cas.pistes == [11, 12, 13] and cas.nature == audit.DECISION
        assert "BILLY" in cas.libelle

    def test_disque_reconnu_a_la_main(self, base):
        base.execute(
            "INSERT INTO acceptations VALUES ('La Coka Nostra', 'disque_deezer', 957406021)"
        )
        assert audit.disques_en_bloc(base, _pistes(), _lire) == []

    def test_sans_lien_de_membre_confirme(self, base):
        base.execute("UPDATE artist_relations SET status = 'proposed'")
        assert audit.disques_en_bloc(base, _pistes(), _lire) == []
