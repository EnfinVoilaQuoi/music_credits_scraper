"""Gestionnaire d'historique des morceaux supprimés (par genius_id).

But : quand un morceau est supprimé définitivement, on mémorise son `genius_id`
(clé STABLE entre les ré-imports, contrairement à `track.id` qui disparaît) pour
pouvoir, à la prochaine récupération de discographie, NE PAS le réajouter.
"""

import json
from datetime import datetime
from pathlib import Path

from src.config import DATA_DIR
from src.utils.fichiers_json import ecrire_atomique
from src.utils.logger import get_logger

logger = get_logger(__name__)


def _cle_titre(titre: str) -> str:
    """Clé d'une fiche sans aucun ID (parution hors plateformes, 2026-12-19)."""
    from src.utils.title_matching import normalize_title

    return f"titre:{normalize_title(titre)}"


def _cle_deezer(deezer_id) -> str:
    """Clé d'une entrée sans `genius_id` : jamais lue comme un `genius_id` (non entière)."""
    return f"deezer:{int(deezer_id)}"


class DeletedTracksManager:
    """Persiste l'historique des morceaux supprimés pour chaque artiste."""

    def __init__(self):
        self.deleted_tracks_dir = DATA_DIR / "deleted_tracks"
        self.deleted_tracks_dir.mkdir(exist_ok=True)
        logger.info(f"Manager des morceaux supprimés initialisé: {self.deleted_tracks_dir}")

    def _get_artist_file(self, artist_name: str) -> Path:
        safe_name = "".join(c for c in artist_name if c.isalnum() or c in (" ", "-", "_")).rstrip()
        safe_name = safe_name.replace(" ", "_").lower()
        return self.deleted_tracks_dir / f"{safe_name}_deleted.json"

    def _read(self, artist_name: str, *, pour_ecrire: bool = False) -> dict[str, dict] | None:
        """Retourne un dict {genius_id(str): {genius_id, title, deleted_at}}.

        Fichier illisible : `{}` pour une simple lecture, `None` pour un écrivain
        — qui refuse alors d'écrire au lieu d'effacer l'historique (2026-10-11).
        """
        file_path = self._get_artist_file(artist_name)
        if not file_path.exists():
            return {}
        try:
            with open(file_path, encoding="utf-8") as f:
                data = json.load(f)
            entries = data.get("deleted_tracks", [])
            out = {}
            for e in entries:
                gid = e.get("genius_id")
                if gid is not None:
                    out[str(gid)] = e
                elif e.get("deezer_id") is not None:
                    out[_cle_deezer(e["deezer_id"])] = e
                elif e.get("title"):
                    out[_cle_titre(e["title"])] = e
            return out
        except (OSError, json.JSONDecodeError, TypeError) as e:
            logger.error(f"Erreur lecture morceaux supprimés pour {artist_name}: {e}")
            return None if pour_ecrire else {}

    def _write(self, artist_name: str, entries: dict[str, dict]) -> bool:
        try:
            file_path = self._get_artist_file(artist_name)
            data = {
                "artist_name": artist_name,
                "deleted_tracks": list(entries.values()),
                "last_updated": str(datetime.now()),
                "version": "1.0",
            }
            ecrire_atomique(file_path, data)
            return True
        except (OSError, json.JSONDecodeError, TypeError) as e:
            logger.error(f"Erreur écriture morceaux supprimés pour {artist_name}: {e}")
            return False

    def add_deleted(
        self,
        artist_name: str,
        genius_id: int | None,
        title: str = "",
        *,
        deezer_id: int | None = None,
    ) -> bool:
        """Ajoute un morceau à l'historique des supprimés. Clé : son `genius_id`,
        sinon sa piste Deezer — la discographie d'un artiste sans page Genius
        vient de Deezer et recréerait sinon la fiche supprimée (2026-11-08).
        Sans l'un ni l'autre, son TITRE : une fiche hors plateformes (MusicBrainz,
        Discogs, 2026-12-19) n'a pas d'ID. No-op sans titre non plus."""
        if not genius_id and not deezer_id and not (title or "").strip():
            logger.debug("Suppression non mémorisée (ni ID ni titre)")
            return False
        entries = self._read(artist_name, pour_ecrire=True)
        if entries is None:
            return False
        entree = {"genius_id": genius_id or None, "title": title, "deleted_at": str(datetime.now())}
        if deezer_id:
            entree["deezer_id"] = int(deezer_id)
        if genius_id:
            cle_entree = str(genius_id)
        elif deezer_id:
            cle_entree = _cle_deezer(deezer_id)
        else:
            cle_entree = _cle_titre(title)
        entries[cle_entree] = entree
        ok = self._write(artist_name, entries)
        if ok:
            cle = (
                f"genius_id={genius_id}"
                if genius_id
                else f"deezer_id={deezer_id}" if deezer_id else "par son titre"
            )
            logger.info(f"🗂️ Mémorisé comme supprimé pour {artist_name}: {title} ({cle})")
        return ok

    def load_deleted_deezer_ids(self, artist_name: str) -> set[int]:
        """Set des pistes Deezer supprimées (int), quelle que soit la clé de l'entrée."""
        out = set()
        for e in self._read(artist_name).values():
            try:
                if e.get("deezer_id") is not None:
                    out.add(int(e["deezer_id"]))
            except (TypeError, ValueError):
                pass
        return out

    def load_deleted_titres(self, artist_name: str) -> set[str]:
        """Titres normalisés des fiches supprimées SANS aucun ID (parutions hors
        plateformes) : `parutions_hors_plateformes` ne les recrée pas."""
        from src.utils.title_matching import normalize_title

        return {
            normalize_title(e["title"])
            for e in self._read(artist_name).values()
            if not e.get("genius_id") and e.get("deezer_id") is None and e.get("title")
        }

    def load_tous_les_titres(self, artist_name: str) -> set[str]:
        """Titres normalisés de TOUTES les fiches supprimées, pages Genius
        comprises : une source sans ID Genius (MusicBrainz, Discogs) ne les
        recrée pas. Sans les titres génériques : « Intro » supprimée sur un
        disque ne dit rien de celle d'un autre."""
        from src.utils.title_matching import normalize_title
        from src.utils.version_descriptors import titre_generique

        return {
            normalize_title(e["title"])
            for e in self._read(artist_name).values()
            if e.get("title") and not titre_generique(e["title"])
        }

    def load_deleted_ids(self, artist_name: str) -> set[int]:
        """Set des genius_id supprimés (int)."""
        out = set()
        for gid in self._read(artist_name):
            try:
                out.add(int(gid))
            except (TypeError, ValueError):
                pass
        return out

    def remove_deleted(self, artist_name: str, genius_id: int) -> bool:
        """Retire un morceau de l'historique (pour autoriser son réajout)."""
        entries = self._read(artist_name, pour_ecrire=True)
        if entries is None:
            return False
        if str(genius_id) in entries:
            del entries[str(genius_id)]
            return self._write(artist_name, entries)
        return True

    def clear(self, artist_name: str) -> bool:
        file_path = self._get_artist_file(artist_name)
        try:
            if file_path.exists():
                file_path.unlink()
            return True
        except (OSError, json.JSONDecodeError, TypeError) as e:
            logger.error(f"Erreur suppression historique pour {artist_name}: {e}")
            return False
