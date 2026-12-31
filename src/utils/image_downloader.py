"""Téléchargement d'images (photos d'artistes, covers, vignettes YouTube).

Brique bas-niveau du chantier « Media » : slugification de noms de fichiers
Windows-safe, download atomique, et conventions de nommage déterministes. Aucune
logique métier ici (quelle image pour quel morceau) — c'est le rôle de
``media_enricher``.

Règle couche ③ (frontière réseau) : ``download_image`` intercepte
``requests.RequestException`` de façon ciblée, log un ``warning`` et renvoie
``None`` — il NE LÈVE JAMAIS (un CDN qui tombe ne doit pas casser un batch).
"""

import hashlib
import os
import re
from pathlib import Path

import requests
from PIL import Image

from src.config import ARTIST_IMAGES_DIR, COVER_IMAGES_DIR, VIGNETTE_IMAGES_DIR
from src.utils.logger import get_logger

logger = get_logger(__name__)

# Caractères interdits dans un nom de fichier Windows + caractères de contrôle.
_FORBIDDEN_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_MULTISPACE = re.compile(r"\s+")

# Content-Type → extension. Défaut ``.jpg`` (cas ultra-majoritaire :
# Deezer/ytimg servent du JPEG ; Genius parfois du PNG).
_CONTENT_TYPE_EXT = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}

_DEFAULT_SLUG_LEN = 120

# Silhouette grise que Deezer sert pour un artiste SANS photo (deux encodages
# du même dessin). Ce n'est pas une photo : la garder ferait d'un cercle vide un
# cercle « avec photo » (545 des 6 228 photos d'artistes le 2026-11-03).
IMAGES_PAR_DEFAUT_SHA256 = frozenset(
    {
        "0d659e802c2d9c13e8cf4e0fab3f85b176173a649b60d9ddc03af2397fb43275",
        "bd8dae144dc585a7eb090e2071fe386bbe0df6ebcc47ee0d96d5ec5c23274530",
    }
)

# La silhouette sort aussi sous d'autres encodages, chacun avec son empreinte (6 de plus sur
# 20 fichiers, 2026-11-04) : elle se reconnaît alors à l'œil, en niveaux de gris sur 8 × 8. Sur
# les 5 684 photos, les silhouettes s'en écartent de 1 au plus, la photo la plus proche de 13.
_SILHOUETTE_8X8 = (
    (223, 223, 223, 223, 223, 223, 223, 223),
    (223, 223, 223, 223, 223, 223, 223, 223),
    (223, 223, 223, 216, 216, 223, 223, 223),
    (223, 223, 223, 207, 207, 223, 223, 223),
    (223, 223, 220, 205, 205, 220, 223, 223),
    (223, 223, 219, 209, 209, 219, 223, 223),
    (223, 223, 223, 223, 223, 223, 223, 223),
    (223, 223, 223, 223, 223, 223, 223, 223),
)
_ECART_MAX_SILHOUETTE = 5


# Ce que Genius sert à un artiste SANS photo (la seconde depuis fin 2026 : 988 personnes le
# 2026-12-31), puis des bouche-trous que des contributeurs y ont mis (un bébé, une silhouette).
_URLS_PAR_DEFAUT = (
    "default_avatar",
    "default_cover_image",
    "/e2f7b67415e62ce7333931e31620ef64.",
    "/bcc57c2c692fc14727e14b53cf0225bb.",
    "/acec9bec945291fe55fb4a386469f1a9.",
    "/c37e9fdfdbfc6ad94df030e51f445c76.",
    "/93b274280698075333c30a074a1cd2b9.",
)


def est_url_par_defaut(url: str | None) -> bool:
    """Vrai si l'adresse est celle d'une image par défaut de Genius, ou s'il n'y en a pas."""
    return not url or any(morceau in url for morceau in _URLS_PAR_DEFAUT)


def est_image_par_defaut(path: Path) -> bool:
    """Vrai si le fichier est l'image par défaut d'une source (silhouette Deezer)."""
    try:
        empreinte = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return False
    return empreinte in IMAGES_PAR_DEFAUT_SHA256 or _ressemble_a_la_silhouette(path)


def images_par_defaut(dossier: Path) -> list[Path]:
    """Les fichiers du dossier qui sont l'image par défaut d'une source, triés
    (`scripts/retirer_photos_par_defaut.py`, famille d'audit `photo_par_defaut`)."""
    return sorted(
        p
        for p in Path(dossier).iterdir()
        if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS and est_image_par_defaut(p)
    )


def _ressemble_a_la_silhouette(path: Path) -> bool:
    """Le fichier est-il la silhouette Deezer, quel que soit son encodage ?"""
    try:
        with Image.open(path) as image:
            vignette = image.convert("L").resize((8, 8), Image.Resampling.BILINEAR)
            gris = vignette.tobytes()
    except (OSError, ValueError):
        return False
    attendu = [valeur for ligne in _SILHOUETTE_8X8 for valeur in ligne]
    return all(abs(g - a) <= _ECART_MAX_SILHOUETTE for g, a in zip(gris, attendu, strict=True))


def slugify_filename(name: str, *, max_len: int = _DEFAULT_SLUG_LEN) -> str:
    """Nom de fichier Windows-safe et déterministe à partir d'un nom libre.

    Retire les caractères interdits (``<>:"/\\|?*`` + contrôle), écrase les
    espaces multiples, supprime points/espaces terminaux (interdits sous
    Windows) et tronque à ``max_len`` caractères. Deux entrées identiques
    produisent le MÊME nom (idempotence des chemins).
    """
    if not name:
        return "_"
    cleaned = _FORBIDDEN_CHARS.sub("", str(name))
    cleaned = _MULTISPACE.sub(" ", cleaned).strip()
    cleaned = cleaned.rstrip(". ")  # Windows : pas de point/espace en fin de nom
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(". ")
    return cleaned or "_"


def _ext_from_content_type(content_type: str | None) -> str:
    """Extension (``.jpg``/``.png``/``.webp``) déduite du Content-Type HTTP."""
    ct = (content_type or "").split(";")[0].strip().lower()
    return _CONTENT_TYPE_EXT.get(ct, ".jpg")


def download_image(url: str | None, dest: Path, *, timeout: int = 15) -> Path | None:
    """Télécharge ``url`` vers ``dest`` (extension corrigée selon le Content-Type).

    Écriture ATOMIQUE : le flux est écrit dans un fichier ``.part`` voisin puis
    ``os.replace`` (atomique, même sous Windows si même dossier) — jamais de
    fichier à moitié écrit visible sous le nom final. L'extension finale suit le
    Content-Type (``dest`` fournit le *stem* ; ``photo.jpg`` peut devenir
    ``photo.png``).

    Renvoie le ``Path`` réellement écrit (truthy → ``if download_image(...)``
    reste valide) ou ``None`` en cas d'échec (URL vide, réponse non-image, image
    par défaut d'une source, erreur réseau). Ne lève jamais.
    """
    if est_url_par_defaut(url):
        return None

    dest = Path(dest)
    try:
        with requests.get(url, stream=True, timeout=timeout) as resp:
            resp.raise_for_status()
            content_type = resp.headers.get("Content-Type", "")
            if "image" not in content_type.lower():
                logger.warning(f"Réponse non-image ({content_type!r}) pour {url}")
                return None

            final = dest.with_suffix(_ext_from_content_type(content_type))
            final.parent.mkdir(parents=True, exist_ok=True)
            tmp = final.with_name(final.name + ".part")
            try:
                with open(tmp, "wb") as fh:
                    for chunk in resp.iter_content(chunk_size=8192):
                        if chunk:
                            fh.write(chunk)
                if est_image_par_defaut(tmp):
                    logger.info(f"Image par défaut de la source, pas de photo : {url}")
                    tmp.unlink(missing_ok=True)
                    return None
                os.replace(tmp, final)
            except OSError as exc:
                logger.warning(f"Écriture image échouée ({final}): {exc}")
                tmp.unlink(missing_ok=True)
                return None
            return final
    except requests.RequestException as exc:
        logger.warning(f"Téléchargement image échoué ({url}): {exc}")
        return None


# ── Conventions de nommage (déterministes) ──────────────────────────────────
# Homonymes = même fichier (deux artistes « Kery James » différents se
# partageraient un fichier). Limitation acceptée : le scraper ne dédoublonne pas
# les artistes par autre chose que le nom.


# Extensions produites par `download_image` (cf. `_CONTENT_TYPE_EXT`) : un même
# artiste peut avoir été téléchargé en .jpg comme en .png selon la source.
IMAGE_EXTENSIONS = (".jpg", ".png", ".webp")


def artist_image_path(name: str) -> Path:
    """`artistes/<slug-nom>.jpg` (extension par défaut, ajustée au download)."""
    return ARTIST_IMAGES_DIR / f"{slugify_filename(name)}.jpg"


def existing_image(base: Path) -> Path | None:
    """Fichier existant pour ce stem, toutes extensions connues, ou `None`.

    Le FICHIER fait office d'état : c'est ainsi qu'on sait qu'une photo a déjà
    été récupérée (les featurings et producteurs n'ont pas de ligne en base), et
    qu'une photo déposée à la main est reprise telle quelle.
    """
    for ext in IMAGE_EXTENSIONS:
        candidate = base.with_suffix(ext)
        if candidate.exists():
            return candidate
    return None


def find_artist_image(name: str, genius_id: int | None = None, sure: bool = False) -> Path | None:
    """Photo déjà présente pour cet artiste (quelle que soit son extension) ; avec son
    ID Genius, jamais celle d'un homonyme (`photos_personnes.photo_de`)."""
    from src.utils.photos_personnes import photo_de

    return photo_de(name, genius_id, sure=sure)


def cover_image_path(artist_name: str, album_or_title: str) -> Path:
    """`covers/<slug-artiste> - <slug-album-ou-titre>.jpg`.

    Chaque partie est tronquée plus court (80) pour rester sous la limite de
    longueur de nom de fichier Windows une fois concaténée.
    """
    part_artist = slugify_filename(artist_name, max_len=80)
    part_work = slugify_filename(album_or_title, max_len=80)
    return COVER_IMAGES_DIR / f"{part_artist} - {part_work}.jpg"


def vignette_image_path(video_id: str) -> Path:
    """`vignettes/<video_id>.jpg` (le video id est déjà safe : `[A-Za-z0-9_-]`)."""
    return VIGNETTE_IMAGES_DIR / f"{video_id}.jpg"
