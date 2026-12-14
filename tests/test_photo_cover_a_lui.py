"""Photo d'une personne = pochette d'une COLLABORATION : celle d'un projet à lui.

Bawbaw 31 n'a pas de photo Deezer : son profil montre la pochette du single
« Irmão », sorti avec Django, et c'est le visage de Django (2026-12-14). Une
pochette reste acceptable, mais celle d'un projet à lui seul ; sinon aucune
photo, le visuel garde son cercle plein (décision utilisateur).
"""

from src.utils.media_enricher import empreinte_de_l_image, photo_d_un_projet_a_lui

BAWBAW, DJANGO = 112227822, 63881152
COLLAB = "a" * 32
SOLO = "b" * 32
PHOTO = f"https://cdn-images.dzcdn.net/images/artist/{COLLAB}/1000x1000-000000-80-0-0.jpg"


def _fiche(*ids, cover=None):
    return {"contributors": [{"id": i} for i in ids], "cover_xl": cover}


DISQUES = [
    {"id": 1, "md5_image": COLLAB, "release_date": "2023-03-16"},
    {"id": 2, "md5_image": SOLO, "release_date": "2025-10-21"},
    {"id": 3, "md5_image": "c" * 32, "release_date": "2022-09-12"},
]


def test_l_empreinte_se_lit_dans_l_adresse():
    assert empreinte_de_l_image(PHOTO) == COLLAB
    assert empreinte_de_l_image("http://cdn/photo.jpg") is None


def test_la_pochette_d_une_collaboration_cede_a_son_projet_le_plus_recent():
    fiches = {1: _fiche(BAWBAW, DJANGO), 2: _fiche(BAWBAW, cover="solo.jpg"), 3: _fiche(BAWBAW)}
    assert photo_d_un_projet_a_lui(BAWBAW, PHOTO, DISQUES, fiches.get) == "solo.jpg"


def test_sans_projet_a_lui_aucune_photo():
    fiches = {1: _fiche(BAWBAW, DJANGO), 2: _fiche(BAWBAW, DJANGO), 3: _fiche(BAWBAW, 5)}
    assert photo_d_un_projet_a_lui(BAWBAW, PHOTO, DISQUES, fiches.get) is None


def test_la_pochette_d_un_projet_a_lui_est_gardee():
    fiches = {1: _fiche(BAWBAW)}
    assert photo_d_un_projet_a_lui(BAWBAW, PHOTO, DISQUES, fiches.get) == PHOTO


def test_une_vraie_photo_est_gardee_sans_lire_de_disque():
    lus = []
    photo = f"https://cdn-images.dzcdn.net/images/artist/{'d' * 32}/1000x1000.jpg"
    assert photo_d_un_projet_a_lui(BAWBAW, photo, DISQUES, lus.append) == photo
    assert lus == []


def test_sans_reponse_sur_le_disque_rien_ne_se_prouve():
    assert photo_d_un_projet_a_lui(BAWBAW, PHOTO, DISQUES, lambda _i: None) == PHOTO
