"""La relecture d'une page Genius reprend aussi ce que seule l'API dit (2026-12-29)."""

import json

import pytest

from src.models import Credit, Track
from src.models.track import CreditRole
from src.persistence import brut
from src.services.detail_genius_garde import rafraichir
from src.utils.pages_gardees import URL_GENIUS
from src.utils.track_soeurs import relations_de_la_page


def _r(titre, type_="samples", **plus):
    return {"type": type_, "title": titre, "url": f"https://genius.com/{titre}", **plus}


class TestRelationsDeLaPage:
    def test_la_derniere_lecture_fait_foi(self):
        # cover_of : un type encore géré dans la colonne (les samples sont partis
        # dans track_samples au flip 2b).
        gardee = _r("Garde", "cover_of", year=1999)
        assert relations_de_la_page(
            [_r("Parti", "cover_of"), gardee], [_r("Neuf", "cover_of"), _r("Garde", "cover_of")]
        ) == [_r("Neuf", "cover_of"), gardee]

    def test_rien_ne_change(self):
        a, b = _r("A"), _r("B")
        assert relations_de_la_page([a, b], [b, a]) is None
        assert relations_de_la_page(None, []) is None

    def test_une_reponse_muette_ne_retire_rien_une_liste_vide_si(self):
        assert relations_de_la_page([_r("Parti", "cover_of")], None) is None
        assert relations_de_la_page([_r("Parti", "cover_of")], []) == []

    @pytest.mark.parametrize(
        "posee",
        [
            _r("Studio", "version_of"),
            _r("Original", "remix_of"),
            _r("Medley", "contient", origine="regle:titres"),
            _r("Main", "samples", origine="manuel"),
            _r("Socle", "remix_of", track_id=4),
        ],
    )
    def test_ce_que_la_page_ne_pose_pas_reste(self, posee):
        """14 « version_of » de nos règles n'ont aucune marque d'origine."""
        assert relations_de_la_page([posee], []) is None
        assert relations_de_la_page([posee], [_r("Neuf")]) == [_r("Neuf"), posee]

    def test_un_remix_ne_cede_qu_a_celui_de_la_page(self):
        neuf = _r("Vrai original", "remix_of")
        assert relations_de_la_page([_r("Original", "remix_of")], [neuf]) == [neuf]


@pytest.fixture
def garder(tmp_path, monkeypatch):
    brut.fermer()
    monkeypatch.setattr(brut, "CHEMIN", tmp_path / "pages" / "brut.db")

    def poser(**song):
        corps = json.dumps({"response": {"song": {"title": "Un", **song}}}).encode()
        brut.consigner("genius_api", URL_GENIUS.format(id=5), 200, corps)

    yield poser
    brut.fermer()


def _producteur(nom, gid, source="genius", autres=()):
    return Credit(
        name=nom,
        role=CreditRole.PRODUCER,
        source=source,
        confirmations=frozenset(autres),
        genius_artist_id=gid,
    )


def _fiche(*credits):
    t = Track(title="Un", genius_id=5)
    t.credits = list(credits)
    return t


def test_la_voix_perimee_de_l_api_part(garder):
    """« FRIED » : la page relue n'a plus Ty Dolla $ign, l'ancienne réponse le portait."""
    garder(producer_artists=[{"id": 1, "name": "Stan"}], song_relationships=[])
    t = _fiche(
        _producteur("Stan", 1, autres={"genius_api"}),
        _producteur("Ty Dolla $ign", 2, "genius_api"),
        _producteur("Confirmé ailleurs", 3, "genius_api", {"discogs"}),
        _producteur("Encore sur la page web", 4, "genius", {"genius_api"}),
    )
    assert rafraichir([t]) == 1
    assert [(c.name, c.source, set(c.confirmations)) for c in t.credits] == [
        ("Stan", "genius", {"genius_api"}),
        ("Confirmé ailleurs", "discogs", set()),
        ("Encore sur la page web", "genius", set()),
    ]
    assert rafraichir([t]) == 0


def test_les_samples_se_reprennent(garder):
    lien = {"relationship_type": "samples", "songs": [{"title": "Neuf", "url": "u"}]}
    garder(song_relationships=[lien])
    t = _fiche(_producteur("Stan", 1))
    assert rafraichir([t]) == 1
    # Flip 2b : le sample part dans track_samples (via _samples_pending), pas dans
    # la colonne relationships ; `record_pending` le versera sous la source genius.
    assert [s["sampled_title"] for s in t._samples_pending] == ["Neuf"]
    # La réponse ne crédite personne : elle ne retire personne.
    assert [c.name for c in t.credits] == ["Stan"]


def test_sans_brut_rien_ne_bouge(tmp_path, monkeypatch):
    brut.fermer()
    monkeypatch.setattr(brut, "CHEMIN", tmp_path / "absent" / "brut.db")
    assert rafraichir([_fiche(_producteur("Stan", 1))]) == 0
