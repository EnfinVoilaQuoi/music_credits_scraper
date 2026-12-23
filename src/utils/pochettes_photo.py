"""Le juge des photos d'artiste gardées comme pochettes de morceaux isolés.

Sans pochette, Genius sert la photo d'un artiste crédité comme
`song_art_image_url` (2 827 morceaux sur 10 730 du brut, 2026-11-03) ;
`media_enricher` la gardait comme pochette des morceaux sans album.
`GeniusAPI._extract_song_art` l'écarte désormais. Deux lecteurs :

- `scripts/retirer_pochettes_photo_artiste.py` (rattrapage) ;
- l'audit des données (`services.audit.pochettes_photo`, pour information).

Le juge : un morceau sans album dont la page Genius (lue dans le brut) sert la
photo d'un artiste crédité, ET dont le fichier est un PNG / WebP (Deezer ne
sert que du JPEG) ou identique à celui d'un AUTRE morceau, et ÉCRIT AVANT le
correctif de l'extracteur. Sans cette date il n'était pas sûr : l'URL vient du
brut (ce que Genius servait à la lecture), pas du fichier, réécrit depuis par
une autre source ; une vraie pochette peut être un PNG (« Drunk » de
Thundercat) ou partagée par deux morceaux d'un disque (*Artefact* de Swift
Guad) — 2026-11-10. L'égalité d'image avec la photo enregistrée de l'artiste
n'est pas praticable : nos photos d'artistes viennent de Deezer, la photo
Genius n'est jamais gardée.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import zlib
from collections import defaultdict
from contextlib import closing
from datetime import datetime
from pathlib import Path

#: Le correctif de `GeniusAPI._extract_song_art` (`a169745`, 2026-11-03 20:22) :
#: depuis, la photo d'un artiste crédité n'est plus téléchargée comme pochette.
#: Un fichier écrit APRÈS ne vient pas d'elle (les 5 cas de l'audit du
#: 2026-11-10, Mac Miller et Swift Guad, écrits les 6 et 8/11 : de vraies
#: pochettes, aucune égale à une photo d'artiste enregistrée).
CORRECTIF_EXTRACTEUR = datetime.fromisoformat("2026-11-03T20:22:43+01:00").timestamp()


def pages_a_photo(chemin_brut: Path) -> set[int]:
    """Les pages Genius dont la « pochette » est la photo d'un artiste crédité."""
    from src.api.genius_api import GeniusAPI

    pages: set[int] = set()
    vues: set[str] = set()
    if not Path(chemin_brut).exists():
        return pages
    with closing(sqlite3.connect(f"file:{Path(chemin_brut).as_posix()}?mode=ro", uri=True)) as conn:
        lignes = conn.execute(
            "SELECT requete, corps FROM brut WHERE source = 'genius_api' "
            "AND requete LIKE 'https://api.genius.com/songs/%'"
        )
        for requete, corps in lignes:
            page = requete.split("/songs/", 1)[1].split("?", 1)[0]
            if page in vues or not page.isdigit():
                continue
            try:
                song = json.loads(zlib.decompress(corps))["response"]["song"]
            except (zlib.error, ValueError, KeyError, TypeError):
                continue
            vues.add(page)
            art = song.get("song_art_image_url")
            if art and art in GeniusAPI._photos_des_artistes(song):
                pages.add(int(page))
    return pages


#: Écart (sur 256 bits) sous lequel deux images sont la même, à l'encodage et à
#: la couleur près : les six couples sous ce seuil, vérifiés à l'œil le
#: 2026-12-22, sont justes ; la pochette suivante est à 24, et n'en est pas une.
ECART_MEME_IMAGE = 18
#: Une image presque unie n'a pas d'empreinte (la pochette noire de *Donda*).
RELIEF_MIN = 24


def empreinte_visuelle(fichier: Path) -> int | None:
    """256 bits : chaque pixel d'une réduction 17 x 16 est-il plus clair que son
    voisin ? None si l'image est illisible ou presque unie."""
    from PIL import Image

    try:
        with Image.open(fichier) as image:
            pixels = image.convert("RGBA").convert("L").resize((17, 16)).tobytes()
    except (OSError, ValueError):
        return None
    bits = 0
    for y in range(16):
        for x in range(16):
            bits = bits << 1 | (pixels[y * 17 + x] > pixels[y * 17 + x + 1])
    return bits if bits.bit_count() >= RELIEF_MIN else None


def photos_reconnues(fichiers, photos) -> dict[Path, Path]:
    """`{pochette: photo d'artiste}` : les fichiers qui SONT une de nos photos
    d'artiste. À n'appeler que sur des pages dont Genius sert la photo d'un
    artiste (`pages_a_photo`) : ailleurs, une photo de profil peut être la
    pochette d'un single."""
    connues = [(p, e) for p in photos if (e := empreinte_visuelle(p)) is not None]
    trouvees = {}
    for fichier in fichiers:
        empreinte = empreinte_visuelle(fichier)
        if empreinte is None or not connues:
            continue
        photo, e = min(connues, key=lambda c: (c[1] ^ empreinte).bit_count())
        if (e ^ empreinte).bit_count() <= ECART_MEME_IMAGE:
            trouvees[fichier] = photo
    return trouvees


def pochettes_a_photo(lignes, dossier: Path | None = None) -> tuple[dict, dict]:
    """`(prouvés, laissés)` : `{fichier: [ligne…]}` des morceaux isolés `lignes`
    (`(artiste, titre, page, …)`, pages déjà jugées par `pages_a_photo`).
    Prouvé : PNG / WebP, ou contenu identique au fichier d'une autre page ;
    laissé : un JPEG unique, qui peut être la pochette Deezer (repli quand
    l'artwork Genius manquait), ou un fichier écrit après
    `CORRECTIF_EXTRACTEUR`. `dossier` : celui des pochettes, à la place de
    `config.COVER_IMAGES_DIR`."""
    from src.utils.image_downloader import cover_image_path, existing_image

    par_fichier: dict[Path, list] = defaultdict(list)
    for ligne in lignes:
        base = cover_image_path(ligne[0], ligne[1])
        if dossier is not None:
            base = Path(dossier) / base.name
        fichier = existing_image(base)
        if fichier:
            par_fichier[fichier].append(ligne)
    # Partagé : par un AUTRE fichier, d'une AUTRE page. Deux pages au même titre
    # n'ont qu'un fichier (Drake « Best I Ever Had », vraie pochette accusée) ; une
    # page chez deux artistes en a deux, identiques sans être une photo.
    pages = {f: {ligne[2] for ligne in lignes_du} for f, lignes_du in par_fichier.items()}
    par_contenu: dict[str, list[Path]] = defaultdict(list)
    for fichier in par_fichier:
        par_contenu[hashlib.sha256(fichier.read_bytes()).hexdigest()].append(fichier)
    partages = {
        f
        for groupe in par_contenu.values()
        for f in groupe
        if any(pages[f].isdisjoint(pages[g]) for g in groupe if g != f)
    }
    prouves, laisses = {}, {}
    for fichier in sorted(par_fichier):
        avant = fichier.stat().st_mtime < CORRECTIF_EXTRACTEUR
        prouve = avant and (fichier in partages or fichier.suffix.lower() != ".jpg")
        cible = prouves if prouve else laisses
        cible[fichier] = par_fichier[fichier]
    return prouves, laisses
