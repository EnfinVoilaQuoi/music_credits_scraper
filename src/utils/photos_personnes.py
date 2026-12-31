"""La photo d'une PERSONNE créditée : où elle est, d'où elle vient, à qui elle est.

Une photo se cherche par le nom affiché, que deux homonymes partagent (« Proof (FRA) » /
« Proof ») : un seul fichier servait aux deux. Et rien ne disait d'où venait un fichier :
5 700 dataient de la recherche Deezer par nom, dont la plupart fausses ou sans preuve le
2026-12-31. Le registre `images/photos_personnes.json` garde donc, par fichier, la
source et l'ID Genius de la personne montrée ; un homonyme a son fichier, `<nom>~<ID>`.
Absent du registre, un fichier est une photo déposée à la main : elle sert telle quelle.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from src.config import IMAGES_DIR
from src.utils.fichiers_json import ecrire_atomique, lire_cache
from src.utils.image_downloader import artist_image_path, existing_image, slugify_filename

GENIUS, DEEZER, HUMAIN = "genius", "deezer", "humain"
NOM_DU_REGISTRE = "photos_personnes.json"


class Registre:
    """`{nom de fichier sans extension, plié: {source, genius_id, url, le}}`."""

    def __init__(self, chemin: Path | None = None):
        self._chemin = Path(chemin or IMAGES_DIR / NOM_DU_REGISTRE)
        self._entrees: dict[str, dict] = lire_cache(self._chemin)
        self._notees: dict[str, dict] = {}

    def de(self, fichier: Path) -> dict:
        return self._entrees.get(fichier.stem.casefold(), {})

    def noter(self, fichier: Path, source: str, genius_id: int | None, url: str | None) -> None:
        entree = {"source": source, "genius_id": genius_id, "url": url}
        entree = {c: v for c, v in entree.items() if v}
        entree["le"] = date.today().isoformat()
        cle = fichier.stem.casefold()
        self._entrees[cle] = self._notees[cle] = entree

    def ecrire(self) -> None:
        """Ajoute ce qui a été noté au registre RELU : un autre processus a pu l'écrire."""
        if not self._notees:
            return
        entrees = {**lire_cache(self._chemin), **self._notees}
        ecrire_atomique(self._chemin, dict(sorted(entrees.items())), indent=0)
        self._notees = {}


def _nom_d_homonyme(nom: str, genius_id: int) -> Path:
    base = artist_image_path(nom)
    return base.with_name(f"{slugify_filename(nom)}~{int(genius_id)}{base.suffix}")


def _est_d_un_autre(entree: dict, genius_id: int | None) -> bool:
    from src.utils.profils_genius import canonique

    montre = entree.get("genius_id")
    return bool(genius_id and montre) and canonique(montre) != canonique(genius_id)


def photo_de(
    nom: str,
    genius_id: int | None = None,
    registre: Registre | None = None,
    *,
    sure: bool = False,
) -> Path | None:
    """La photo de cette personne, None si le seul fichier à son nom montre un homonyme.
    `sure` : une photo sans ID connu ne sert pas non plus (deux homonymes sur un visuel)."""
    if genius_id and (sienne := existing_image(_nom_d_homonyme(nom, genius_id))):
        return sienne
    fichier = existing_image(artist_image_path(nom))
    if fichier is None:
        return None
    entree = (registre or Registre()).de(fichier)
    if _est_d_un_autre(entree, genius_id) or (sure and not entree.get("genius_id")):
        return None
    return fichier


def ou_ecrire(nom: str, genius_id: int | None, registre: Registre) -> Path:
    """Le chemin de la photo à poser : celui du nom, sauf s'il montre déjà un homonyme."""
    base = artist_image_path(nom)
    fichier = existing_image(base)
    if genius_id and fichier and _est_d_un_autre(registre.de(fichier), genius_id):
        return _nom_d_homonyme(nom, genius_id)
    return base
