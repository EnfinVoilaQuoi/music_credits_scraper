"""Certifications, relations, rôle de l'artiste sur la fiche."""

import json
from datetime import datetime

from sqlalchemy import bindparam, text, update
from sqlalchemy.exc import SQLAlchemyError

from src.persistence.schema import tracks
from src.utils.logger import get_logger
from src.utils.track_soeurs import (
    avec_relations_manuelles,
    hors_page,
    ids_soeurs,
    relations_a_stocker,
    serialiser_relations,
)

logger = get_logger(__name__)


class DepotRelations:
    """Classe mixte de `TrackRepository`. Requiert `self.engine`."""

    def record_certifications(self, track_id: int, entries: list, album_entries: list) -> bool:
        """Écrit les deux colonnes de certifications VERBATIM, `[]` compris.

        Seul écrivain de `certifications` / `album_certifications` — `save_track`
        n'y touche plus. La raison tient au fait que `[]` disait deux choses
        opposées : « cet objet ne porte pas l'information » (import Genius, saisie
        manuelle, merge…) et « recalculé, il n'y en a aucune ». `save_track` étant
        appelé par treize flux dont dix ignorent les certifs, il se protégeait par
        `CASE WHEN … = '[]'` — et rendait donc tout RETRAIT impossible. Mesuré le
        2026-09-06 : 21 rattachements fautifs qu'aucun ré-enrichissement ne pouvait
        défaire (SCH « R.A.C. » portait le RIAA Gold de Marvin Hamli**sch**).

        Ici, l'appelant est autoritatif par construction : il sort de
        `certification_enricher.apply_certifications`, seul producteur de la donnée.
        """
        try:
            with self.engine.begin() as conn:
                conn.execute(
                    text(
                        "UPDATE tracks SET certifications = :certifs, "
                        "album_certifications = :album_certifs WHERE id = :id"
                    ),
                    {
                        "certifs": json.dumps(entries or []),
                        "album_certifs": json.dumps(album_entries or []),
                        "id": track_id,
                    },
                )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur record_certifications({track_id}): {e}")
            return False

    def record_relation_artiste(
        self,
        track_id: int,
        *,
        is_featuring: bool,
        primary_artist_name: str | None,
        secondary_role: str | None,
    ) -> bool:
        """Réécrit VERBATIM la relation de la fiche à son artiste (principal / feat
        / rôle secondaire), `None` compris — `save_track` passe ces champs en
        COALESCE et ne sait pas les remplacer (corrections à la main, étape 3).

        Par `_ecrire` (2026-10-29) : l'interprète principal entre dans le score
        de la recherche YouTube, donc dans le total YTM (`_videos_exclues`)."""
        try:
            with self._ecrire() as conn:
                self._toucher(conn, track_id)
                conn.execute(
                    update(tracks)
                    .where(tracks.c.id == track_id)
                    .values(
                        is_featuring=bool(is_featuring),
                        primary_artist_name=primary_artist_name,
                        secondary_role=secondary_role,
                        updated_at=datetime.now(),
                    )
                )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur record_relation_artiste({track_id}): {e}")
            return False

    def record_relationships(self, track_id: int, relationships: list) -> bool:
        """Écrit la colonne `relationships` VERBATIM, `[]` compris.

        Pendant de `record_certifications` : un retrait doit pouvoir s'écrire (un sample
        que Genius a ôté, `relations_de_la_page`).

        Écrit sur UNE ligne, donc deux règles des sœurs s'appliquent ici
        (2026-10-19, `soeurs_divergentes` 10 → 48) : jamais de clé locale à la
        machine (`relations_a_stocker` : le `cover_path` d'un sample) ; les
        relations posées À LA MAIN chez une sœur sont gardées
        (`avec_relations_manuelles`, comme l'alignement des sœurs).
        """
        from src.utils.samples_materialisation import TYPES_SAMPLE, rels_en_samples

        # Flip 2b : les samples/interpolations ne vivent plus dans la colonne
        # `relationships` (matérialisés depuis `track_samples`). On les en retire ;
        # un sample MANUEL (correction) est routé vers track_samples(manual), en
        # AJOUT seulement — un retrait de manuel passe par son propre geste.
        rels = relationships or []
        autres = [r for r in rels if not (isinstance(r, dict) and r.get("type") in TYPES_SAMPLE)]
        manuels = rels_en_samples(
            [
                r
                for r in rels
                if isinstance(r, dict) and hors_page(r) and r.get("type") in TYPES_SAMPLE
            ]
        )
        brut = serialiser_relations(relations_a_stocker(autres))
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
                gid = conn.execute(
                    text("SELECT genius_id FROM tracks WHERE id = :id"), {"id": track_id}
                ).scalar()
                # Sans page Genius, les relations sont propres à la ligne.
                jumelles = ids_soeurs(conn, track_id, gid)[0] if gid else []
                if manuels:
                    self._ecrire_samples_source(
                        conn, [track_id, *jumelles], "manual", manuels, remplacer=False
                    )
                if jumelles:
                    # Re-sérialisé sous LA forme stockée : deux sœurs se
                    # comparent comme des chaînes.
                    brut = serialiser_relations(
                        json.loads(
                            avec_relations_manuelles(
                                brut,
                                [
                                    conn.execute(
                                        text("SELECT relationships FROM tracks WHERE id = :id"),
                                        {"id": tid},
                                    ).scalar()
                                    for tid in jumelles
                                ],
                            )
                        )
                    )
                # La lecture qu'on écrit est la plus récente de la famille : elle
                # vaut chez TOUTES les sœurs. Écrite sur une seule ligne APRÈS
                # l'alignement de `save_track`, elle divergeait (« Cudi Montage »,
                # 2026-11-13 : l'adresse renommée de « SKELETONS (Demo) » chez
                # KIDS SEE GHOSTS seulement ; à horloges égales, l'alignement
                # suivant aurait rendu l'ancienne, celle du plus petit id).
                for tid in [track_id, *jumelles]:
                    if tid != track_id:
                        self._toucher(conn, tid)
                    conn.execute(
                        text("UPDATE tracks SET relationships = :rels WHERE id = :id"),
                        {"rels": brut, "id": tid},
                    )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur record_relationships({track_id}): {e}")
            return False

    def retirer_contenus(self, track_id: int, contenu_ids) -> int:
        """Retire la relation `contient` du medley vers `contenu_ids`, sur la
        ligne ET ses jumelles d'une même transaction : `record_relationships`
        rendrait une relation hors page gardée chez une sœur. Le refus qui
        l'empêche de revenir est consigné par l'appelant
        (`liens_contenus.delier`). Rend le nombre de lignes modifiées."""
        from src.utils.contenants import TYPE

        cibles = {int(i) for i in contenu_ids}
        faites = 0
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                gid = conn.execute(
                    text("SELECT genius_id FROM tracks WHERE id = :id"), {"id": track_id}
                ).scalar()
                # Sans page Genius, les relations sont propres à la ligne.
                jumelles = ids_soeurs(conn, track_id, gid)[0] if gid else []
                # Chez une jumelle, la relation vise la ligne contenue de SON
                # artiste : on la reconnaît à la page Genius du contenu.
                urls = {
                    u
                    for (u,) in conn.execute(
                        text("SELECT genius_url FROM tracks WHERE id IN :ids").bindparams(
                            bindparam("ids", expanding=True)
                        ),
                        {"ids": sorted(cibles)},
                    )
                    if u
                }

                def visee(r) -> bool:
                    return r.get("type") == TYPE and (
                        r.get("track_id") in cibles or (r.get("url") or None) in urls
                    )

                for tid in [track_id, *jumelles]:
                    brut = conn.execute(
                        text("SELECT relationships FROM tracks WHERE id = :id"), {"id": tid}
                    ).scalar()
                    relations = json.loads(brut) if brut else []
                    gardees = [r for r in relations if not visee(r)]
                    if len(gardees) == len(relations):
                        continue
                    self._toucher(conn, tid)
                    conn.execute(
                        text("UPDATE tracks SET relationships = :rels WHERE id = :id"),
                        {"rels": serialiser_relations(gardees), "id": tid},
                    )
                    faites += 1
            return faites
        except SQLAlchemyError as e:
            logger.error(f"Erreur retirer_contenus({track_id}): {e}")
            return 0
