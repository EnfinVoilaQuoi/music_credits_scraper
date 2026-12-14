"""Photos d'invités et de producteurs qui sont la pochette d'une COLLABORATION.

Sans photo Deezer, un profil montre la pochette d'un de ses disques ; quand ce
disque est une collaboration, c'est souvent le visage de l'autre (Bawbaw 31 :
« Irmão », la pochette de Django, 2026-12-14). La règle de
`media_enricher.photo_d_un_projet_a_lui` vaut pour les photos à venir ; ce
script rattrape celles déjà posées, artiste par artiste :

    python scripts/photos_covers_partagees.py "Django" ["Josman" …] [--apply]

À blanc par défaut : liste chaque photo dont le FICHIER est l'image du profil
prouvé (à l'octet) et que la règle remplacerait — par la pochette d'un projet à
lui, ou par rien (cercle plein). Une photo déposée à la main n'est jamais
touchée. `--apply` archive l'ancienne sous `data/images/artistes_remplacees/<date>/`
puis pose la nouvelle. N'écrit pas la base.
"""

import argparse
import hashlib
import shutil
import sys
import tempfile
from datetime import date
from pathlib import Path

from src.api.deezer_api import DeezerAPI
from src.config import IMAGES_DIR
from src.utils.credit_normalize import display_name, identity_key
from src.utils.data_manager import DataManager
from src.utils.image_downloader import artist_image_path, download_image, existing_image
from src.utils.media_enricher import _PRODUCER_ROLE_VALUES, _MediaRun


def _empreinte(chemin: Path) -> str:
    return hashlib.sha256(chemin.read_bytes()).hexdigest()


def personnes_de(tracks) -> dict[str, list]:
    """Invités et producteurs (graphie d'affichage) → les fiches qui les créditent."""
    par_cle: dict[str, tuple[str, list]] = {}
    for track in tracks:
        for nom in track.featured_artists_list:
            if identity_key(nom):
                par_cle.setdefault(identity_key(nom), (nom.strip(), []))[1].append(track)
        for credit in track.credits:
            if credit.role.value in _PRODUCER_ROLE_VALUES and identity_key(credit.name):
                cle = identity_key(credit.name)
                par_cle.setdefault(cle, (display_name(credit.name), []))[1].append(track)
    return dict(sorted(par_cle.values()))


def a_remplacer(run: _MediaRun, nom: str, tracks, dossier: Path):
    """(fichier, photo du profil, photo retenue) si le fichier EST la photo du
    profil prouvé et que la règle en retient une autre ; sinon None."""
    fichier = existing_image(artist_image_path(nom))
    if fichier is None:
        return None
    for profil in run._profils_prouves(nom, tracks, "rattrapage"):
        photo = profil.get("picture_xl")
        retenue = run.photo_du_profil(profil, "rattrapage")
        if not photo or retenue == photo:
            return None
        lue = download_image(photo, dossier / f"profil-{profil.get('id')}.jpg")
        if lue is None or _empreinte(lue) != _empreinte(fichier):
            return None  # le fichier n'est pas cette image (déposé à la main…)
        return fichier, photo, retenue
    return None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("artistes", nargs="+", help="artistes dont relire les invités")
    parser.add_argument("--apply", action="store_true", help="archive et remplace")
    args = parser.parse_args(argv)

    dm = DataManager()
    deezer = DeezerAPI()
    ids_connus = dm.deezer_ids_des_artistes()
    archive = IMAGES_DIR / "artistes_remplacees" / date.today().isoformat()
    trouves = 0
    with tempfile.TemporaryDirectory() as tmp:
        for nom_artiste in args.artistes:
            artist = dm.get_artist_by_name(nom_artiste)
            if artist is None:
                print(f"❌ Artiste introuvable : {nom_artiste!r}")
                return 1
            tracks = artist.tracks or []
            run = _MediaRun(
                artist,
                tracks,
                deezer=deezer,
                genius=None,
                force=False,
                should_stop=None,
                progress=None,
                deezer_ids_connus=ids_connus,
                pistes_des_fiches={},
            )
            personnes = personnes_de(tracks)
            print(f"🎤 {artist.name} : {len(personnes)} invité(s) et producteur(s)")
            for nom, fiches in personnes.items():
                cas = a_remplacer(run, nom, fiches, Path(tmp))
                if cas is None:
                    continue
                trouves += 1
                fichier, photo, retenue = cas
                print(f"  • {nom} : {fichier.name} → {retenue or 'aucune photo (cercle plein)'}")
                if args.apply:
                    archive.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(fichier), str(archive / fichier.name))
                    if retenue and download_image(retenue, artist_image_path(nom)) is None:
                        print(f"    ⚠ pochette non téléchargée : {nom} reste sans photo")
    verbe = "remplacée(s)" if args.apply else "à remplacer (à blanc, --apply pour écrire)"
    print(f"\n{trouves} photo(s) {verbe}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
