"""Une pochette qui EST une photo d'artiste, à l'encodage près (2026-12-22)."""

import os

from PIL import Image, ImageEnhance

from src.utils.pochettes_photo import (
    CORRECTIF_EXTRACTEUR,
    empreinte_visuelle,
    photos_reconnues,
    pochettes_a_photo,
)


def _motif(graine: int) -> Image.Image:
    image = Image.new("RGB", (160, 160))
    image.putdata(
        [
            ((x // 20 * 37 + y // 20 * 91 + graine * (x // 20) * (y // 20)) % 256,) * 3
            for y in range(160)
            for x in range(160)
        ]
    )
    return image


def test_la_meme_photo_sous_un_autre_encodage(tmp_path):
    photo, pochette, autre = (tmp_path / n for n in ("Lomepal.png", "Freestyle.jpg", "Autre.jpg"))
    _motif(3).save(photo)
    ImageEnhance.Brightness(_motif(3)).enhance(0.8).resize((90, 90)).save(pochette, quality=80)
    _motif(58).save(autre)
    assert photos_reconnues([pochette, autre], [photo]) == {pochette: photo}


def test_une_image_unie_n_est_reconnue_nulle_part(tmp_path):
    noire, donda = tmp_path / "ATR Beats.png", tmp_path / "Hurricane.png"
    for fichier in (noire, donda):
        Image.new("RGB", (100, 100)).save(fichier)
    assert empreinte_visuelle(noire) is None
    assert photos_reconnues([donda], [noire]) == {}


def test_un_fichier_illisible_est_ignore(tmp_path):
    casse = tmp_path / "x.jpg"
    casse.write_bytes(b"pas une image")
    assert empreinte_visuelle(casse) is None


def test_deux_pages_au_meme_titre_ne_font_pas_une_photo_partagee(tmp_path):
    """Drake « Best I Ever Had » a deux pages Genius et UN fichier : la vraie
    pochette de *So Far Gone* passait pour une photo partagée (2026-12-22)."""
    avant = CORRECTIF_EXTRACTEUR - 10

    def fichier(nom, contenu):
        (tmp_path / nom).write_bytes(contenu)
        os.utime(tmp_path / nom, (avant, avant))

    fichier("Drake - Best I Ever Had.jpg", b"so far gone")
    fichier("Kanye West - A.jpg", b"photo")
    fichier("Kanye West - B.jpg", b"photo")
    lignes = [
        ("Drake", "Best I Ever Had", 1),
        ("Drake", "Best I Ever Had", 2),
        ("Kanye West", "A", 3),
        ("Kanye West", "B", 4),
    ]
    prouves, laisses = pochettes_a_photo(lignes, tmp_path)
    assert {f.name for f in laisses} == {"Drake - Best I Ever Had.jpg"}
    assert {f.name for f in prouves} == {"Kanye West - A.jpg", "Kanye West - B.jpg"}


def test_une_page_chez_deux_artistes_n_est_pas_une_photo_partagee(tmp_path):
    for nom in ("Kanye West - Moon.jpg", "Kid Cudi - Moon.jpg"):
        (tmp_path / nom).write_bytes(b"donda")
        os.utime(tmp_path / nom, (CORRECTIF_EXTRACTEUR - 10,) * 2)
    lignes = [("Kanye West", "Moon", 1), ("Kid Cudi", "Moon", 1)]
    prouves, laisses = pochettes_a_photo(lignes, tmp_path)
    assert not prouves and len(laisses) == 2
