"""Gestionnaire de mémoire pour les morceaux désactivés"""

import json
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from src.config import DATA_DIR
from src.utils import donnees_lues
from src.utils.donnees_lues import DonneesAbsentes
from src.utils.fichiers_json import MemoireIllisible, ecrire_atomique, lire_memoire
from src.utils.logger import get_logger

logger = get_logger(__name__)

#: Le `data/` de la configuration : seul celui-là passe par la garde du
#: worktree sans données (`donnees_lues`) ; un `DATA_DIR` redirigé (tests,
#: `--donnees`) non.
_DATA_DIR_CONFIG = DATA_DIR


class DisabledTracksManager:
    """Gère la persistance des morceaux désactivés pour chaque artiste"""

    def __init__(self):
        self._dossier: Path | None = None
        self._lecture_seule = False
        try:
            self.disabled_tracks_dir  # noqa: B018 — résolu (et créé) d'emblée
        except DonneesAbsentes:
            # Levée à la première LECTURE, pas ici : la fabrique des
            # dépendances (`runtime`) crée le gestionnaire même pour une
            # étape qui ne le lit pas.
            pass

    @property
    def disabled_tracks_dir(self) -> Path:
        """Le dossier des désactivations. Depuis un worktree dont `data/` n'a
        pas le brut, LÈVE `DonneesAbsentes` (une mesure n'y verrait aucune page
        désactivée) ; `DONNEES_LUES_DIR` le fait lire, sans écriture."""
        if self._dossier is None:
            if Path(DATA_DIR) == Path(_DATA_DIR_CONFIG):
                racine, self._lecture_seule = donnees_lues.dossier_des_donnees()
            else:
                racine = Path(DATA_DIR)
            self._dossier = racine / "disabled_tracks"
            if not self._lecture_seule:
                self._dossier.mkdir(exist_ok=True)
            logger.info(f"Manager des morceaux désactivés initialisé: {self._dossier}")
        return self._dossier

    @disabled_tracks_dir.setter
    def disabled_tracks_dir(self, dossier: Path) -> None:
        self._dossier, self._lecture_seule = Path(dossier), False

    def _exiger_ecriture(self) -> None:
        if self.disabled_tracks_dir and self._lecture_seule:
            raise DonneesAbsentes(
                f"{self._dossier} lu par DONNEES_LUES_DIR : lecture seule, pas d'écriture"
            )

    def _get_artist_file(self, artist_name: str) -> Path:
        """Retourne le chemin du fichier pour un artiste donné"""
        # Nettoyer le nom de l'artiste pour le nom de fichier
        safe_name = "".join(c for c in artist_name if c.isalnum() or c in (" ", "-", "_")).rstrip()
        safe_name = safe_name.replace(" ", "_").lower()
        return self.disabled_tracks_dir / f"{safe_name}_disabled.json"

    def save_disabled_tracks(
        self,
        artist_name: str,
        disabled_track_ids: set[int],
        motifs: dict[int, dict] | None = None,
    ) -> bool:
        """
        Sauvegarde la liste COMPLÈTE des morceaux désactivés d'un artiste.

        Jamais depuis une IHM (revue du 2026-12-22, G2) : sa liste date de
        l'ouverture de l'artiste, et la réécrire réactivait — en les notant
        « à la main », donc à vie — les pages qu'une règle avait désactivées
        entre-temps. Elle passe par `desactiver_a_la_main` et
        `reactiver_a_la_main`, qui repartent du fichier.

        Un fichier illisible n'est JAMAIS réécrit (`lire_memoire`) : rend False.

        Args:
            artist_name: Nom de l'artiste
            disabled_track_ids: Set des IDs des morceaux désactivés (track.id)

        Returns:
            bool: True si la sauvegarde a réussi
        """
        self._exiger_ecriture()
        try:
            file_path = self._get_artist_file(artist_name)
            lire_memoire(file_path)  # lève si le fichier existe sans se relire

            # Le motif d'une page qui reste désactivée la suit ; celui d'une
            # page réactivée part avec elle (l'IHM ne connaît que les IDs).
            # Sans `motifs` donnés, c'est l'IHM qui sauve : une page qu'une
            # RÈGLE avait désactivée et qui sort de la liste est réactivée À
            # LA MAIN — notée, pour que la règle ne la désactive plus.
            a_la_main = self.load_reactivees_a_la_main(artist_name)
            if motifs is None:
                motifs = self.load_motifs(artist_name)
                le = datetime.now().isoformat(timespec="seconds")
                for tid, m in motifs.items():
                    regle = str(m.get("origine") or "").startswith("regle:")
                    if regle and tid not in disabled_track_ids:
                        a_la_main[tid] = {"motif": m.get("motif"), "le": le}
            gardes = {str(tid): motifs[tid] for tid in disabled_track_ids if tid in motifs}
            reactivees = {
                str(tid): m for tid, m in a_la_main.items() if tid not in disabled_track_ids
            }
            # Convertir le set en liste pour la sérialisation JSON
            data = {
                "artist_name": artist_name,
                "disabled_track_ids": list(disabled_track_ids),
                "last_updated": str(datetime.now()),
                "version": "2.0",  # Version 2.0 utilise des IDs au lieu d'indices
            }
            if gardes:
                data["motifs"] = gardes
            if reactivees:
                data["reactivees_a_la_main"] = reactivees

            ecrire_atomique(file_path, data)

            logger.info(
                f"Morceaux désactivés sauvegardés pour {artist_name}: {len(disabled_track_ids)} morceaux"
            )
            return True

        except (OSError, MemoireIllisible, TypeError) as e:
            logger.error(
                f"Erreur lors de la sauvegarde des morceaux désactivés pour {artist_name}: {e}"
            )
            return False

    def load_disabled_tracks(self, artist_name: str) -> set[int]:
        """
        Charge les morceaux désactivés pour un artiste

        Args:
            artist_name: Nom de l'artiste

        Returns:
            Set[int]: Set des IDs des morceaux désactivés (track.id)
        """
        try:
            file_path = self._get_artist_file(artist_name)

            if not file_path.exists():
                logger.debug(f"Aucun fichier de morceaux désactivés trouvé pour {artist_name}")
                return set()

            with open(file_path, encoding="utf-8") as f:
                data = json.load(f)

            # Vérifier la version et migrer si nécessaire
            version = data.get("version", "1.0")

            if version == "2.0":
                # Version 2.0 utilise des IDs
                if "disabled_track_ids" not in data:
                    logger.warning(f"Structure invalide dans le fichier v2.0 pour {artist_name}")
                    return set()
                disabled_track_ids = set(data["disabled_track_ids"])
                logger.info(
                    f"Morceaux désactivés chargés pour {artist_name}: {len(disabled_track_ids)} morceaux"
                )
                return disabled_track_ids
            else:
                # Version 1.0 utilisait des indices - ne peut pas être converti automatiquement
                # car on ne connaît pas l'ordre des tracks au moment du chargement
                logger.warning(
                    f"Fichier v1.0 détecté pour {artist_name} - migration nécessaire (impossible automatiquement)"
                )
                return set()

        except (OSError, ValueError, TypeError) as e:
            logger.error(
                f"Erreur lors du chargement des morceaux désactivés pour {artist_name}: {e}"
            )
            return set()

    def load_motifs(self, artist_name: str) -> dict[int, dict]:
        """Pourquoi chaque page a été désactivée, quand on le sait (2026-10-29) :
        `{track_id: {"motif", "origine", "le"}}`. Une désactivation faite dans
        l'IHM n'a pas de motif : rien ne la réactive d'office."""
        return self._lire_par_fiche(artist_name, "motifs")

    def load_reactivees_a_la_main(self, artist_name: str) -> dict[int, dict]:
        """Pages qu'une règle avait désactivées et que l'utilisateur a
        RÉACTIVÉES dans l'IHM (2026-10-30) : `{track_id: {"motif", "le"}}`.
        Une règle ne les désactive plus (`services.pages_vides`)."""
        return self._lire_par_fiche(artist_name, "reactivees_a_la_main")

    def _lire_par_fiche(self, artist_name: str, cle: str) -> dict[int, dict]:
        try:
            file_path = self._get_artist_file(artist_name)
            if not file_path.exists():
                return {}
            with open(file_path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            logger.error(f"Désactivations illisibles pour {artist_name} ({cle}): {e}")
            return {}
        valeurs = data.get(cle) if isinstance(data, dict) else None
        if not isinstance(valeurs, dict):
            return {}
        return {
            int(tid): m for tid, m in valeurs.items() if str(tid).isdigit() and isinstance(m, dict)
        }

    def desactiver_a_la_main(self, artist_name: str, track_ids: Iterable[int]) -> set[int]:
        """Le geste d'une IHM : désactive CES pages, sans toucher aux autres.
        Rend la liste telle qu'elle est maintenant au fichier (un run a pu la
        changer depuis l'ouverture de l'artiste) : c'est elle qu'on affiche."""
        self.save_disabled_tracks(
            artist_name, self.load_disabled_tracks(artist_name) | set(track_ids)
        )
        return self.load_disabled_tracks(artist_name)

    def reactiver_a_la_main(self, artist_name: str, track_ids: Iterable[int]) -> set[int]:
        """Le geste inverse. Une page qu'une RÈGLE avait désactivée est notée
        réactivée à la main : la règle ne la désactivera plus."""
        self.save_disabled_tracks(
            artist_name, self.load_disabled_tracks(artist_name) - set(track_ids)
        )
        return self.load_disabled_tracks(artist_name)

    def desactiver(
        self, artist_name: str, track_ids: Iterable[int], motif: str, origine: str
    ) -> bool:
        """Désactive `track_ids` en notant le motif (« page_vide »…) et qui l'a
        décidé (« regle:page_vide », « manuel ») : c'est ce qui permet de les
        réactiver quand le motif tombe (`services.pages_vides`)."""
        ids = set(self.load_disabled_tracks(artist_name))
        motifs = self.load_motifs(artist_name)
        le = datetime.now().isoformat(timespec="seconds")
        for tid in track_ids:
            ids.add(tid)
            motifs[tid] = {"motif": motif, "origine": origine, "le": le}
        return self.save_disabled_tracks(artist_name, ids, motifs)

    def reactiver(self, artist_name: str, track_ids: Iterable[int]) -> bool:
        """Réactivation par une RÈGLE (`services.pages_vides`) : les motifs
        sont passés, la page n'est donc pas notée réactivée à la main."""
        retirer = set(track_ids)
        ids = self.load_disabled_tracks(artist_name) - retirer
        return self.save_disabled_tracks(artist_name, ids, self.load_motifs(artist_name))

    def cleanup_orphans(self, artist_names: Iterable[str]) -> int:
        """Supprime les fichiers dont AUCUN artiste de la base ne porte le nom.

        Remplace `cleanup_old_files(days_old=30)` (2026-09-14) : la date de
        modification n'a aucun rapport avec la validité — un artiste qu'on
        n'ouvre pas pendant un mois voyait ses morceaux désactivés REVENIR en
        silence, et « tous les morceaux » (GUI comme CLI) les retraitait. Une
        désactivation est une saisie, elle ne périme pas ; seul le fichier d'un
        artiste disparu (supprimé, renommé, fusionné) est un déchet.

        Returns:
            int: Nombre de fichiers supprimés
        """
        self._exiger_ecriture()
        attendus = {self._get_artist_file(nom).name for nom in artist_names}
        cleaned_count = 0

        try:
            for file_path in self.disabled_tracks_dir.glob("*_disabled.json"):
                if file_path.name in attendus:
                    continue
                try:
                    file_path.unlink()
                    cleaned_count += 1
                    logger.info(f"Fichier de désactivation orphelin supprimé: {file_path.name}")
                except OSError as e:
                    logger.warning(f"Erreur lors de la suppression de {file_path}: {e}")
                    continue

            if cleaned_count > 0:
                logger.info(f"Nettoyage terminé: {cleaned_count} fichiers supprimés")

            return cleaned_count

        except (OSError, json.JSONDecodeError, TypeError) as e:
            logger.error(f"Erreur lors du nettoyage: {e}")
            return 0
