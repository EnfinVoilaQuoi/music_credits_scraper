"""La photo d'une personne vient d'abord de sa page Genius, prise par son ID.

Revue du 2026-12-31 : sur 6 755 photos, 4 726 étaient à changer (homonymes, pochettes, ancienne
recherche Deezer par nom), et un même fichier servait à deux homonymes.
"""

import json
import sqlite3
import zlib
from contextlib import closing

import pytest
from PIL import Image

from src.models.track import Credit, CreditRole
from src.utils.image_downloader import download_image, est_url_par_defaut, find_artist_image
from src.utils.pages_gardees import URL_GENIUS, PagesGardees
from src.utils.photos_personnes import GENIUS, Registre, ou_ecrire, photo_de, photo_utilisable
from tests import test_media_enricher as _tme

media_env = _tme.media_env
PAR_DEFAUT = "https://assets.genius.com/images/default_cover_image.png"


@pytest.fixture
def images(media_env, monkeypatch):
    import src.utils.photos_personnes as pp

    monkeypatch.setattr(pp, "IMAGES_DIR", media_env)
    return media_env


def _pages(monkeypatch, photos: dict[int, dict[int, str]]):
    """Des pages gardées factices : `{page: {ID de personne: adresse}}`."""
    import src.utils.media_enricher as me

    class Pages:
        def photos_genius(self, page):
            return photos.get(page, {})

        def close(self):
            pass

    monkeypatch.setattr(me, "PagesGardees", Pages)


def _fiche(titre, page, *credits, **kw):
    t = _tme._track(titre, _tme._artist(), **kw)
    t.genius_id = page
    t.credits = list(credits)
    return t


def _prod(nom, gid=None):
    return Credit(name=nom, role=CreditRole.PRODUCER, genius_artist_id=gid)


def _apply(fiches, **kw):
    return _tme._apply(_tme._artist(), fiches, **kw)


def test_la_photo_genius_passe_avant_le_profil_deezer(images, monkeypatch):
    _pages(monkeypatch, {10: {5: "http://genius/kore.jpg"}})
    deezer = _tme.FakeDeezer(contributeurs={1: [_tme._contributeur(9, "Kore")]})
    _apply([_fiche("T", 10, _prod("Kore", 5), deezer_id=1)], deezer=deezer)
    registre = json.loads((images / "photos_personnes.json").read_text(encoding="utf-8"))
    assert registre["kore"]["source"] == GENIUS
    assert registre["kore"]["url"] == "http://genius/kore.jpg" and not deezer.track_calls


def test_sans_photo_genius_le_profil_deezer_prouve_sert(images, monkeypatch):
    _pages(monkeypatch, {})
    deezer = _tme.FakeDeezer(contributeurs={1: [_tme._contributeur(9, "Kore")]})
    rapport = _apply([_fiche("T", 10, _prod("Kore", 5), deezer_id=1)], deezer=deezer)
    assert rapport.downloaded["producteur"] == 1


def test_deux_homonymes_ont_chacun_leur_photo(images, monkeypatch):
    _pages(monkeypatch, {10: {181338: "http://g/fra.jpg", 1333: "http://g/d12.jpg"}})
    _apply([_fiche("T", 10, _prod("Proof (FRA)", 181338), _prod("Proof", 1333))])
    d12, fra = find_artist_image("Proof", 1333), find_artist_image("Proof", 181338)
    assert d12.name == "Proof.jpg" and fra.name == "Proof~181338.jpg"
    assert {p.name for p in (images / "artistes").iterdir()} == {"Proof.jpg", "Proof~181338.jpg"}


def test_la_photo_d_un_homonyme_ne_sert_pas(images):
    fichier = images / "artistes" / "Proof.jpg"
    fichier.parent.mkdir(parents=True)
    fichier.write_bytes(b"x")
    registre = Registre()
    assert photo_de("Proof", 1333, registre) == fichier  # déposée à la main : elle sert
    assert photo_de("Proof", 1333, registre, sure=True) is None
    registre.noter(fichier, GENIUS, 181338, None)
    assert photo_de("Proof", 181338, registre) == fichier
    assert photo_de("Proof", 1333, registre) is None
    assert ou_ecrire("Proof", 1333, registre).name == "Proof~1333.jpg"


def test_le_registre_garde_ce_qu_un_autre_a_ecrit(images):
    a, b = Registre(), Registre()
    a.noter(images / "artistes" / "A.jpg", GENIUS, 1, None)
    a.ecrire()
    b.noter(images / "artistes" / "B.jpg", GENIUS, 2, None)
    b.ecrire()
    assert set(json.loads((images / "photos_personnes.json").read_text("utf-8"))) == {"a", "b"}


def test_l_invite_se_range_a_son_nom_affiche(images, monkeypatch):
    """« Ali (FRA).jpg » n'était lu par aucun visuel : ils cherchent « Ali »."""
    _pages(monkeypatch, {10: {1806: "http://g/ali.jpg"}})
    invite = Credit(name="Ali (FRA)", role=CreditRole.FEATURED, genius_artist_id=1806)
    _apply([_fiche("T", 10, invite)])
    assert find_artist_image("Ali", 1806).name == "Ali.jpg"


def test_une_photo_refusee_a_la_main_ne_revient_pas(images, monkeypatch):
    """« Koto » chez Médine n'est pas le groupe italo-disco, crédité au même nom."""
    import src.utils.photos_personnes as pp

    refus = {"kore": {"deezer": [9], "images": ["http://genius/flou.jpg"]}}
    pp.REFUS.write_text(json.dumps(refus), encoding="utf-8")
    _pages(monkeypatch, {10: {5: "http://genius/flou.jpg"}})
    deezer = _tme.FakeDeezer(
        contributeurs={1: [_tme._contributeur(9, "Kore"), _tme._contributeur(9, "Autre")]}
    )
    fiche = _fiche("T", 10, _prod("Kore", 5), _prod("Autre"), deezer_id=1)
    _apply([fiche], deezer=deezer)
    # Le même profil reste bon pour un autre nom.
    assert find_artist_image("Kore", 5) is None and find_artist_image("Autre")


def test_un_aplat_n_est_pas_une_photo_et_un_webp_devient_un_jpeg(tmp_path):
    aplat, photo = tmp_path / "aplat.webp", tmp_path / "M.A.N.webp"
    Image.new("RGB", (40, 40), "red").save(aplat)
    Image.linear_gradient("L").convert("RGB").save(photo)
    assert photo_utilisable(aplat) is None and not aplat.exists()
    assert photo_utilisable(photo) == tmp_path / "M.A.N.jpg" and not photo.exists()


def test_l_image_par_defaut_de_genius_n_est_pas_une_photo(tmp_path):
    assert est_url_par_defaut(PAR_DEFAUT) and est_url_par_defaut(None)
    assert not est_url_par_defaut("https://images.genius.com/abc.300x300x1.jpg")
    assert download_image(PAR_DEFAUT, tmp_path / "x.jpg") is None


def test_les_photos_de_la_page_gardee(tmp_path):
    def artiste(i, url):
        return {"id": i, "name": "N", "api_path": f"/artists/{i}", "image_url": url}

    chanson = {
        "title": "T",
        "primary_artist": artiste(1, "http://g/1.jpg"),
        "producer_artists": [artiste(2, "http://g/2.jpg"), artiste(3, PAR_DEFAUT)],
        "album": {"id": 9, "api_path": "/albums/9", "image_url": "http://g/album.jpg"},
    }
    chemin = tmp_path / "brut.db"
    with closing(sqlite3.connect(chemin)) as c:
        c.execute("CREATE TABLE brut (source, requete, corps, derniere_lecture)")
        corps = zlib.compress(json.dumps({"response": {"song": chanson}}).encode())
        c.execute(
            "INSERT INTO brut VALUES ('genius_api', ?, ?, '2026')", (URL_GENIUS.format(id=7), corps)
        )
        c.commit()
    with closing(PagesGardees(chemin)) as pages:
        assert pages.photos_genius(7) == {1: "http://g/1.jpg", 2: "http://g/2.jpg"}
        assert pages.photos_genius(8) == {}


def test_l_artiste_sans_id_deezer_prend_sa_photo_genius(images):
    """« Lucci’ (FRA) » montrait Fran Lucci, premier résultat de la recherche par nom."""
    artiste = _tme._artist(name="Lucci’ (FRA)", genius_id=1839505)
    deezer, genius = _tme.FakeDeezer(), _tme.FakeGenius()
    _tme._apply(artiste, [], deezer=deezer, genius=genius)
    assert not deezer.search_artist_calls and genius.calls == [1839505]
