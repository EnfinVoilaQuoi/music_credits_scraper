"""Images : photos par défaut, pochettes qui sont une photo."""

from __future__ import annotations

from pathlib import Path

from src.config import IMAGES_DIR
from src.services.familles_audit.modele import Cas, _lib
from src.services.panneau.modele import INFORMATION

#: Le dossier des images (`config.IMAGES_DIR`) ; les tests l'isolent.
DOSSIER_IMAGES = IMAGES_DIR


def photos_par_defaut(
    c, artistes: list[int] | None, *, images: Path | None = None, dossier_entier: bool = False
) -> list[Cas]:
    """Une silhouette grise de Deezer gardée comme photo (545 fichiers sur
    6 228 le 2026-11-03). Le juge est celui du téléchargement, qui la refuse
    depuis (`image_downloader.est_image_par_defaut` : empreinte, sinon l'image
    en 8 × 8 — silhouettes à 1 au plus, la photo la plus proche à 13).

    Toujours : la photo de profil des `artistes` (`artists.image_path`, None =
    tous), une fraction de seconde. `dossier_entier` : aussi les photos des
    invités et producteurs, qui n'ont pas de ligne (le FICHIER fait l'état) —
    ~1 min pour ~5 700 fichiers, donc sur la base entière seulement."""
    from src.utils.image_downloader import est_image_par_defaut, images_par_defaut

    images = Path(images or DOSSIER_IMAGES)
    sql = "SELECT id, name, image_path FROM artists WHERE image_path IS NOT NULL"
    if artistes is not None:
        sql += f" AND id IN ({','.join('?' * len(artistes))})"
    cas, vus = [], set()
    for r in c.execute(sql, artistes or []):
        fichier = images / r["image_path"]
        vus.add(fichier.resolve())
        if est_image_par_defaut(fichier):
            cas.append(Cas("photo_par_defaut", r["name"], [], f"photo de profil {r['image_path']}"))
    if dossier_entier and (images / "artistes").is_dir():
        cas += [
            Cas("photo_par_defaut", "—", [], f"photo de personne {f.name}")
            for f in images_par_defaut(images / "artistes")
            if f.resolve() not in vus
        ]
    return cas


def pochettes_photo(c, pistes, chemin_brut: Path | None = None) -> list[Cas]:
    """La pochette d'un morceau isolé que Genius servait comme photo d'un
    artiste crédité (`media_enricher` la gardait jusqu'au 2026-11-03 ;
    `_extract_song_art` l'écarte depuis). Le juge est celui du rattrapage
    (`utils.pochettes_photo`, `scripts/retirer_pochettes_photo_artiste.py`).

    `INFORMATION`, pas un invariant : le juge n'est pas sûr. Ses 5 cas du
    2026-11-10 (Mac Miller, Swift Guad) sont des fichiers téléchargés APRÈS le
    correctif, où la photo de l'artiste est la pochette d'un de ses disques ;
    les 3 PNG de Mac Miller ont trois tailles pour UNE adresse de photo.
    Lit tout le brut Genius (~6 s) : base entière seulement."""
    from src.persistence import brut
    from src.utils.pochettes_photo import pages_a_photo, pochettes_a_photo

    pages = pages_a_photo(brut.chemin_lu(chemin_brut))
    isoles = [
        (t["artiste"], t["title"], t["genius_id"], t)
        for t in pistes
        if t["genius_id"] in pages and t["album"] is None
    ]
    prouves, _ = pochettes_a_photo(isoles, DOSSIER_IMAGES / "covers")
    return [
        Cas(
            "pochette_photo",
            ligne[0],
            [ligne[3]["id"]],
            f"{_lib(ligne[3])} {fichier.name}",
            INFORMATION,
        )
        for fichier, lignes in prouves.items()
        for ligne in lignes
    ]
