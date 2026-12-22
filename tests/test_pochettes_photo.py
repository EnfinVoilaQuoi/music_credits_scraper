"""Une pochette qui EST une photo d'artiste, à l'encodage près (2026-12-22)."""

from PIL import Image, ImageEnhance

from src.utils.pochettes_photo import empreinte_visuelle, photos_reconnues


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
