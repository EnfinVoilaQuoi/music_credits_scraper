"""Fusionner deux fiches, et défaire une fusion."""

import json
import sqlite3
from datetime import datetime

from sqlalchemy import bindparam, text
from sqlalchemy.exc import SQLAlchemyError

from src.utils.corrections_fiches import (
    consigner_fusion,
    leguer_refus,
    refus_videos_a_la_fusion,
)
from src.utils.credit_sources import fondre_graphies_en_base, unir_confirmations_en_base
from src.utils.credits_genius_api import purger_provisoires_couverts
from src.utils.dates import SOURCES_DATEES_PAR_EDITION, la_plus_ancienne
from src.utils.depot.commun import _YT_SOURCES_PROTEGEES
from src.utils.journal_fusions import JournalDeFusion, PlanDeRetour
from src.utils.journal_fusions import appliquer as appliquer_retour
from src.utils.logger import get_logger
from src.utils.observation import Observation
from src.utils.projets_en_base import regrouper_en_base
from src.utils.track_soeurs import (
    SQL_RELATIONS_PENDANTES,
    avec_relations_manuelles,
    fusionner_constat_instrumental,
    relations_repointees,
    serialiser_relations,
    synchroniser_soeurs,
)

logger = get_logger(__name__)


class FusionRefusee(Exception):
    """La fusion perdrait une donnée ou n'a pas ses deux fiches : tout est annulé."""


class DepotFusion:
    """Classe mixte de `TrackRepository`. Requiert `self.engine`."""

    def _date_d_edition_a_la_fusion(self, conn, keep_id: int, delete_id: int) -> None:
        """Avant la dédup de la fusion (la gardée gagne) : la gardée prend la date
        d'édition la plus ANCIENNE des deux (`dates.SOURCES_DATEES_PAR_EDITION`)."""
        for source in sorted(SOURCES_DATEES_PAR_EDITION):
            gardee, absorbee = (
                conn.execute(
                    text(
                        "SELECT value FROM observations WHERE track_id = :t "
                        "AND field = 'release_date' AND source = :s"
                    ),
                    {"t": tid, "s": source},
                ).scalar()
                for tid in (keep_id, delete_id)
            )
            if not gardee or not absorbee:
                continue
            valeur = la_plus_ancienne(gardee, absorbee)
            if valeur != gardee:
                conn.execute(
                    text(
                        "UPDATE observations SET value = :v WHERE track_id = :t "
                        "AND field = 'release_date' AND source = :s"
                    ),
                    {"v": valeur, "t": keep_id, "s": source},
                )

    def _valeur_de_date_fusionnee(self, conn, track_id: int, obs):
        """La valeur à écrire pour une observation de date d'ÉDITION
        (`dates.SOURCES_DATEES_PAR_EDITION`). Une seule observation par (morceau,
        champ, source) : sans fusion, la dernière édition rencontrée écraserait
        la première.

        Rien n'est perdu de l'autre côté : `releases.release_date` garde la date
        de CHAQUE parution (e31), et la fiche morceau les affiche toutes. Ici on
        ne décide que de la date de l'ENREGISTREMENT, celle de la colonne.
        """
        ancienne = conn.execute(
            text(
                "SELECT value FROM observations "
                "WHERE track_id = :tid AND field = 'release_date' AND source = :source"
            ),
            {"tid": track_id, "source": obs.source},
        ).scalar()
        return la_plus_ancienne(obs.value, ancienne) if ancienne else obs.value

    #: Colonnes d'identité qu'une fusion recopie si la fiche gardée ne les a
    #: pas. `genius_id`/`genius_url` n'y sont pas : la page de la fiche gardée
    #: est son identité, celle de l'absorbée est mémorisée à part.
    _COLONNES_IDENTITE_FUSION = (
        "spotify_id",
        "spotify_page_title",
        "spotify_id_checked_at",
        "isrc",
        "discogs_id",
        "deezer_id",
        "deezer_url",
        "deezer_checked_at",
        "apple_music_id",
        "apple_music_checked_at",
    )

    #: Colonne dépendante → l'identifiant qu'elle décrit : refusé, il ne passe
    #: pas non plus.
    _COLONNE_DE_L_ID = {
        "spotify_page_title": "spotify_id",
        "spotify_id_checked_at": "spotify_id",
        "deezer_url": "deezer_id",
        "deezer_checked_at": "deezer_id",
        "apple_music_checked_at": "apple_music_id",
    }

    @staticmethod
    def _identites_refusees_a_la_fusion(conn, keep_id: int, delete_id: int) -> set[str]:
        """Les colonnes d'identité de `delete_id` dont la valeur est refusée pour
        `keep_id` (refus à la main ou d'une règle : l'identifiant a été jugé
        faux pour cet enregistrement, la fusion n'y change rien)."""
        from src.utils.corrections_fiches import (
            NATURE_DU_REFUS_D_IDENTITE,
            cle_de_refus,
            refus_de_la_fiche,
        )

        colonnes = list(NATURE_DU_REFUS_D_IDENTITE)
        ligne = (
            conn.execute(
                text(f"SELECT {', '.join(colonnes)} FROM tracks WHERE id = :d"),  # noqa: S608
                {"d": delete_id},
            )
            .mappings()
            .first()
        )
        if ligne is None:
            return set()
        refusees = set()
        for col, nature in NATURE_DU_REFUS_D_IDENTITE.items():
            valeur = ligne[col]
            if valeur in (None, ""):
                continue
            if cle_de_refus(nature, valeur) in refus_de_la_fiche(conn, keep_id, nature):
                refusees.add(col)
        return refusees

    @staticmethod
    def _spotify_refuses_de(conn, keep_id: int, delete_id: int) -> list[str]:
        """Les ID de `track_spotify_ids` de `delete_id` que `keep_id` refuse."""
        from src.utils.corrections_fiches import refus_de_la_fiche

        refuses = refus_de_la_fiche(conn, keep_id, "id_spotify")
        if not refuses:
            return []
        return [
            r[0]
            for r in conn.execute(
                text("SELECT spotify_id FROM track_spotify_ids WHERE track_id = :d"),
                {"d": delete_id},
            )
            if r[0] in refuses
        ]

    @staticmethod
    def _page_deezer_absorbee_en_edition(
        conn, keep_id: int, delete_id: int, refuses: set[str]
    ) -> None:
        """Une AUTRE page Deezer du même enregistrement est une édition, avec
        sa durée (règle des éditions) : la fusion la garde, sinon la fiche
        gardée, qui a déjà son ID Deezer, la perdait (« Espoirs et peines » de
        Swift Guad, 2026-11-26 : le disque ne contenait plus la fiche). Un ID
        que la fiche gardée refuse ne passe pas."""
        if "deezer_id" in refuses:
            return
        lignes = {
            r["id"]: r
            for r in conn.execute(
                text(
                    "SELECT id, title, deezer_id, isrc, spotify_id FROM tracks "
                    "WHERE id IN (:k, :d)"
                ),
                {"k": keep_id, "d": delete_id},
            ).mappings()
        }
        garde, absorbee = lignes.get(keep_id), lignes.get(delete_id)
        if not garde or not absorbee or not garde["deezer_id"] or not absorbee["deezer_id"]:
            return
        if str(garde["deezer_id"]) == str(absorbee["deezer_id"]):
            return
        duree = conn.execute(
            text(
                "SELECT value FROM observations WHERE track_id = :d "
                "AND field = 'duration' AND source = 'deezer'"
            ),
            {"d": delete_id},
        ).scalar()
        conn.execute(
            text(
                "INSERT OR IGNORE INTO track_editions (track_id, label, title, source, "
                "duration, spotify_id, deezer_id, isrc, created_at) "
                "VALUES (:k, :t, :t, 'deezer', :du, :sp, :dz, :isrc, :now)"
            ),
            {
                "k": keep_id,
                "t": absorbee["title"],
                "du": int(float(duree)) if duree not in (None, "") else None,
                "sp": None if "spotify_id" in refuses else absorbee["spotify_id"],
                "dz": absorbee["deezer_id"],
                "isrc": None if "isrc" in refuses else absorbee["isrc"],
                "now": datetime.now(),
            },
        )

    @staticmethod
    def _page_genius_perdue(conn, keep_id: int, delete_id: int) -> bool:
        """La fiche absorbée a une page Genius que la gardée n'a pas, et
        qu'aucune édition de la gardée ne note : la fusion perdrait la page
        (ID, adresse, paroles, relations, anecdotes ne sont pas recopiés).
        Une fusion avec `edition` note la page juste avant ce contrôle."""
        pages = dict(
            conn.execute(
                text("SELECT id, genius_id FROM tracks WHERE id IN (:k, :d)"),
                {"k": keep_id, "d": delete_id},
            ).fetchall()
        )
        page = pages.get(delete_id)
        if not page or pages.get(keep_id):
            return False
        return not conn.execute(
            text("SELECT 1 FROM track_editions WHERE track_id = :k AND genius_id = :g"),
            {"k": keep_id, "g": page},
        ).first()

    #: Données de la fiche, hors identité, qui remplissent la gardée quand elle
    #: ne les a pas (2026-11-26 : 19 contenus explicites et 5 genres de fiches
    #: Deezer sur les 44 ressorties à fusionner).
    _COLONNES_COMBLEES_A_LA_FUSION = (
        "explicit_lyrics",
        "genre",
        # Contenu d'une seconde page Genius (A7 de la revue du 2026-12-22) :
        # `_page_genius_perdue` ne protège que si la gardée n'a PAS de page.
        "anecdotes",
        "cover_path",
        "yt_thumbnail_path",
        "album_override",
    )

    #: Colonnes qui ne se comblent qu'ENSEMBLE, quand la gardée n'a pas la
    #: première : un texte sans sa source, une place sur le disque d'un autre
    #: ne veulent rien dire.
    _GROUPES_COMBLES_A_LA_FUSION = (
        ("lyrics", "lyrics_source", "lyrics_scraped_at", "has_lyrics"),
        ("album", "track_number"),
    )

    @classmethod
    def _completer_a_la_fusion(cls, conn, keep_id: int, delete_id: int) -> None:
        """Comble les colonnes vides de la gardée et réunit les certifications
        (par ligne : les deux fiches sont du même enregistrement chez le même
        artiste), sans doublon. « Bitch Please II » d'Eminem perdait son or
        RIAA, absorbé par la page « Bitch Please 2 » qui n'en avait pas."""
        for col in cls._COLONNES_COMBLEES_A_LA_FUSION:
            conn.execute(
                text(
                    f"UPDATE tracks SET {col} = (SELECT {col} FROM tracks WHERE id = :d) "  # noqa: S608
                    f"WHERE id = :k AND ({col} IS NULL OR {col} = '')"
                ),
                {"k": keep_id, "d": delete_id},
            )
        for groupe in cls._GROUPES_COMBLES_A_LA_FUSION:
            tete, colonnes = groupe[0], ", ".join(groupe)
            conn.execute(
                text(
                    f"UPDATE tracks SET ({colonnes}) = "  # noqa: S608
                    f"(SELECT {colonnes} FROM tracks WHERE id = :d) "
                    f"WHERE id = :k AND ({tete} IS NULL OR {tete} = '') AND EXISTS ("
                    f"SELECT 1 FROM tracks WHERE id = :d AND {tete} IS NOT NULL AND {tete} != '')"
                ),
                {"k": keep_id, "d": delete_id},
            )
        # L'ID Genius de la personne passe sur le crédit identique que la dédup garde.
        conn.execute(
            text(
                "UPDATE credits SET genius_artist_id = (SELECT d.genius_artist_id FROM credits d "
                "WHERE d.track_id = :d AND d.name = credits.name AND d.role = credits.role "
                "AND d.genius_artist_id IS NOT NULL LIMIT 1) "
                "WHERE track_id = :k AND genius_artist_id IS NULL AND EXISTS ("
                "SELECT 1 FROM credits d WHERE d.track_id = :d AND d.name = credits.name "
                "AND d.role = credits.role AND d.genius_artist_id IS NOT NULL)"
            ),
            {"k": keep_id, "d": delete_id},
        )
        lignes = {
            r["id"]: r
            for r in conn.execute(
                text(
                    "SELECT id, certifications, album_certifications FROM tracks "
                    "WHERE id IN (:k, :d)"
                ),
                {"k": keep_id, "d": delete_id},
            ).mappings()
        }
        if keep_id not in lignes or delete_id not in lignes:
            return
        for col in ("certifications", "album_certifications"):
            reunies, vues = [], set()
            for tid in (keep_id, delete_id):
                try:
                    entrees = json.loads(lignes[tid][col] or "[]")
                except (TypeError, ValueError):
                    entrees = []
                for e in entrees if isinstance(entrees, list) else []:
                    cle = json.dumps(e, sort_keys=True, ensure_ascii=False)
                    if cle not in vues:
                        vues.add(cle)
                        reunies.append(e)
            avant = lignes[keep_id][col]
            apres = json.dumps(reunies, ensure_ascii=False) if reunies else avant
            if apres != avant:
                conn.execute(
                    text(f"UPDATE tracks SET {col} = :v WHERE id = :k"),  # noqa: S608
                    {"v": apres, "k": keep_id},
                )

    def _relations_apres_fusion(self, conn, keep_id: int, delete_id: int) -> None:
        """Les relations de l'absorbée que la gardée n'a pas (toutes si elle n'en a
        aucune, sinon celles posées hors de la page), puis les relations des
        AUTRES fiches vers l'absorbée, repointées vers la gardée."""
        brut = dict(
            conn.execute(
                text("SELECT id, relationships FROM tracks WHERE id IN (:k, :d)"),
                {"k": keep_id, "d": delete_id},
            ).fetchall()
        )
        siennes, siennes_d = brut.get(keep_id), brut.get(delete_id)
        reunies = (
            siennes_d
            if siennes in (None, "", "[]") and siennes_d not in (None, "", "[]")
            else avec_relations_manuelles(siennes, [siennes_d])
        )
        if reunies != siennes:
            conn.execute(
                text("UPDATE tracks SET relationships = :r WHERE id = :k"),
                {"r": reunies, "k": keep_id},
            )
        self._repointer_relations(conn, delete_id, keep_id)

    def _repointer_relations(self, conn, de: int, vers: int | None) -> None:
        """Les relations qui visent la fiche `de` (elle disparaît) visent `vers`,
        ou perdent leur `track_id` si `vers` est None (titre et adresse restent :
        c'est le repli de `version_heritage`). Sans quoi elles restaient
        pendantes : 13 le 2026-12-22."""
        for tid, brut in conn.execute(
            text("SELECT id, relationships FROM tracks WHERE relationships LIKE :m AND id != :de"),
            {"m": f'%"track_id": {int(de)}%', "de": de},
        ).fetchall():
            avant = json.loads(brut)
            apres = relations_repointees(avant, de, vers, tid)
            if apres != avant:
                conn.execute(
                    text("UPDATE tracks SET relationships = :r WHERE id = :t"),
                    {"r": serialiser_relations(apres), "t": tid},
                )
                self._toucher(conn, tid)

    def relations_pendantes(self) -> list[dict]:
        """Les relations qui visent une fiche disparue (`SQL_RELATIONS_PENDANTES`) :
        `[{track_id, titre, type, vise}]`."""
        with self.engine.connect() as conn:
            return [
                {"track_id": tid, "titre": titre, "type": nature, "vise": vise}
                for tid, titre, nature, vise in conn.execute(text(SQL_RELATIONS_PENDANTES))
            ]

    def repointer_relations(self, fusions: dict[int, int]) -> None:
        """Rattrapage : les relations vers une fiche fusionnée AVANT que la fusion
        ne les repointe. `fusions` : fiche disparue → fiche gardée ; une cible
        absente, ou une fiche « disparue » qui existe encore, lève."""
        with self._ecrire() as conn:
            for de, vers in sorted(fusions.items()):
                presentes = {
                    i
                    for (i,) in conn.execute(
                        text("SELECT id FROM tracks WHERE id IN (:d, :v)"), {"d": de, "v": vers}
                    )
                }
                if presentes != {vers}:
                    raise ValueError(f"#{de} → #{vers} : fiches présentes {sorted(presentes)}")
                self._repointer_relations(conn, de, vers)

    @staticmethod
    def _reunir_liens_de_parution(conn, keep_id: int, delete_id: int) -> None:
        """Sur un disque que les deux fiches portent, le lien de la fiche
        gardée reçoit les sources (`release_track_sources`) et, s'il n'en a
        pas, la place du lien de l'absorbée, qui est ensuite effacé."""
        paires = conn.execute(
            text(
                "SELECT d.id AS d, k.id AS k, k.position_source AS kps FROM release_tracks d "
                "JOIN release_tracks k ON k.release_id = d.release_id "
                "AND k.track_id = :keep_id WHERE d.track_id = :delete_id"
            ),
            {"keep_id": keep_id, "delete_id": delete_id},
        ).fetchall()
        for d, k, kps in paires:
            conn.execute(
                text(
                    "INSERT OR IGNORE INTO release_track_sources "
                    "(release_track_id, source, external_track_id, matched_by, created_at) "
                    "SELECT :k, source, external_track_id, matched_by, created_at "
                    "FROM release_track_sources WHERE release_track_id = :d"
                ),
                {"k": k, "d": d},
            )
            if kps is None:
                conn.execute(
                    text(
                        "UPDATE release_tracks SET (disc_number, track_number, "
                        "position_source, position_brute) = (SELECT disc_number, "
                        "track_number, position_source, position_brute FROM release_tracks "
                        "WHERE id = :d) WHERE id = :k"
                    ),
                    {"k": k, "d": d},
                )

    @staticmethod
    def _exiger_les_deux_fiches(conn, keep_id: int, delete_id: int) -> None:
        presentes = {
            r[0]
            for r in conn.execute(
                text("SELECT id FROM tracks WHERE id IN (:garde, :absorbee)"),
                {"garde": keep_id, "absorbee": delete_id},
            )
        }
        if absentes := {keep_id, delete_id} - presentes:
            raise FusionRefusee(f"fiche(s) absente(s) de la base {sorted(absentes)}")

    #: Observations qui décrivent l'ÉDITION et non l'enregistrement : la durée
    #: d'un radio edit, son ISRC, sa date, le minutage de ses paroles. Gardées
    #: dans la ligne d'édition, JAMAIS versées sur l'original (elles y
    #: gagneraient l'arbitrage quand l'original n'a pas la même source).
    #: `lrc_duree_audio` accompagne le LRC : laissée, elle se collait au LRC de
    #: l'original (« Purple Coming In », 262 s pour 195 ; J3, 2026-12-25).
    _CHAMPS_D_EDITION = (
        "duration",
        "isrc",
        "release_date",
        "lyrics_synced",
        "lrc_duree_audio",
        "lrc_fournisseur",
    )

    def _absorber_en_edition(self, conn, keep_id: int, delete_id: int, edition: dict) -> None:
        """L'absorbée devient l'édition `edition` (libellé et colonnes de
        `track_editions`) de la gardée ; ses observations d'édition s'en vont
        avec sa ligne. Ses sœurs, qui restent des fiches, gardent les leurs."""
        champs = dict(edition)
        self._noter_edition(conn, keep_id, champs.pop("label"), champs)
        conn.execute(
            text("DELETE FROM observations WHERE track_id = :d AND field IN :champs").bindparams(
                bindparam("champs", expanding=True)
            ),
            {"d": delete_id, "champs": list(self._CHAMPS_D_EDITION)},
        )

    def _toucher_les_porteurs(self, conn, delete_id: int) -> None:
        """Les fiches dont un total change parce que l'absorbée disparaît."""
        # Les AUTRES fiches de l'artiste de la fiche absorbée qui
        # portaient ses vidéos les voient cesser d'être partagées, comme
        # à `delete_track` — la fiche gardée peut être d'un autre artiste
        # (copie d'un groupe chez un membre, 2026-11-18 : 5 totaux YTM
        # restés sur l'ancien partage chez Akhenaton et Rim’K).
        videos_absorbees = [
            r[0]
            for r in conn.execute(
                text("SELECT video_id FROM track_videos WHERE track_id = :tid"),
                {"tid": delete_id},
            )
        ]
        self._toucher(conn, *self._porteurs_des_videos(conn, delete_id, videos_absorbees))

    def _fusionner_identite(self, conn, keep_id: int, delete_id: int, refuses: set[str]) -> None:
        """Les colonnes de l'absorbée que la gardée n'a pas : page Deezer en
        édition, contenu, certifications, relations, identifiants."""
        self._page_deezer_absorbee_en_edition(conn, keep_id, delete_id, refuses)
        self._completer_a_la_fusion(conn, keep_id, delete_id)
        self._relations_apres_fusion(conn, keep_id, delete_id)
        # Identité : la fiche gardée COMBLE ses colonnes vides depuis
        # l'autre, sans jamais en remplacer une (« le premier renseigne,
        # personne ne remplace »). Sans ça, une fiche Deezer absorbée par
        # sa page Genius emportait son `deezer_id` (2026-10-10 : les 23
        # fusions du lot 1.1 l'avaient perdu ; le dialogue de l'app ne le
        # recopiait pas non plus). Avant `track_spotify_ids` : `is_primary`
        # se recale sur la colonne.
        # Un identifiant que la fiche GARDÉE refuse ne passe pas, ni sa
        # ligne `track_spotify_ids` : « New God Flow » (fiche Deezer,
        # ID posé par `relier_par_isrc` le 2026-11-11) fusionnée dans
        # « New God Flow.1 » y remettait l'ID refusé à la main le 31/10.
        for col in self._COLONNES_IDENTITE_FUSION:
            if self._COLONNE_DE_L_ID.get(col, col) in refuses:
                continue
            conn.execute(
                text(
                    f"UPDATE tracks SET {col} = "
                    f"(SELECT {col} FROM tracks WHERE id = :delete_id) "
                    f"WHERE id = :keep_id AND ({col} IS NULL OR {col} = '')"
                ),
                {"keep_id": keep_id, "delete_id": delete_id},
            )

    def _fusionner_credits(self, conn, keep_id: int, delete_id: int) -> int:
        """Rend le nombre de crédits transférés."""
        # Un scrape de l'une des deux fiches vaut pour la fusion : les
        # provisoires de l'API partent AVANT la dédup, sinon l'un d'eux
        # écarterait le crédit scrapé identique de l'autre fiche.
        purger_provisoires_couverts(conn, (keep_id, delete_id))
        # Les sources d'un crédit que les deux fiches portent restent
        # sur la ligne conservée (`credit_sources`), avant la dédup.
        unir_confirmations_en_base(conn, delete_id, keep_id)
        # Crédits : ne transférer que ceux absents du morceau conservé
        conn.execute(
            text("""
            DELETE FROM credits WHERE track_id = :delete_id AND EXISTS (
                SELECT 1 FROM credits k WHERE k.track_id = :keep_id
                  AND k.name = credits.name AND k.role = credits.role
                  AND IFNULL(k.role_detail, '') = IFNULL(credits.role_detail, '')
            )"""),
            {"delete_id": delete_id, "keep_id": keep_id},
        )
        transferred = conn.execute(
            text("UPDATE credits SET track_id = :keep_id WHERE track_id = :delete_id"),
            {"keep_id": keep_id, "delete_id": delete_id},
        ).rowcount
        fondre_graphies_en_base(conn, keep_id)
        return transferred

    def _oublier_les_recherches(self, conn, delete_id: int) -> None:
        """Échecs et absences des sources sur l'absorbée."""
        # Suivi des échecs (e44) : ceux du doublon portaient sur SA fiche
        # (son titre, ses identifiants) ; la fiche conservée garde les
        # siens, et un run retentera ce qui manque encore.
        conn.execute(
            text("DELETE FROM source_track_failures WHERE track_id = :delete_id"),
            {"delete_id": delete_id},
        )
        # Constats d'absence (e46) : même raison — ils décrivaient les
        # recherches faites avec la fiche absorbée.
        conn.execute(
            text("DELETE FROM source_track_absences WHERE track_id = :delete_id"),
            {"delete_id": delete_id},
        )
        conn.execute(
            text("UPDATE source_usage_failures SET track_id = NULL WHERE track_id = :delete_id"),
            {"delete_id": delete_id},
        )

    def _fusionner_observations(
        self, conn, keep_id: int, delete_id: int, refuses: set[str]
    ) -> None:
        """Les observations de l'absorbée, compteurs YouTube Music réunis d'abord."""
        self._unir_compteurs_ytm(conn, keep_id, delete_id)
        if "spotify_id" in refuses:
            # Ce que les sources liées à l'ID ont dit de la fiche absorbée
            # décrit l'ID refusé : il ne passe pas non plus.
            sources = bindparam("sources", expanding=True)
            conn.execute(
                text(
                    "DELETE FROM observations WHERE track_id = :d AND source IN :sources"
                ).bindparams(sources),
                {"d": delete_id, "sources": list(self.SOURCES_LIEES_A_L_ID_SPOTIFY)},
            )
        # Observations : dédup par la clé unique (field, source) — le keep
        # gagne (on écarte celles du doublon déjà couvertes) — puis
        # réaffectation du reste. Pas de cascade FK (E4).
        self._date_d_edition_a_la_fusion(conn, keep_id, delete_id)
        conn.execute(
            text("""
            DELETE FROM observations WHERE track_id = :delete_id AND EXISTS (
                SELECT 1 FROM observations k WHERE k.track_id = :keep_id
                  AND k.field = observations.field AND k.source = observations.source
            )"""),
            {"delete_id": delete_id, "keep_id": keep_id},
        )
        conn.execute(
            text("UPDATE observations SET track_id = :keep_id WHERE track_id = :delete_id"),
            {"keep_id": keep_id, "delete_id": delete_id},
        )

    def _fusionner_videos(self, conn, keep_id: int, delete_id: int) -> None:
        """Les vidéos des deux fiches, le relevé le plus récent gardé."""
        # Vidéos (e20) : la fusion les RÉUNIT. Deux doublons portent
        # souvent chacun un lien différent — le clip d'un côté, l'audio
        # du canal Topic de l'autre — et faire CHOISIR, comme le dialog
        # de fusion le fait pour les colonnes, jetait des vues qui
        # comptent. Seule une vidéo déjà présente sur le morceau conservé
        # est écartée (clé `video_id`, pas l'URL : `youtu.be/X` et
        # `watch?v=X` sont la même vidéo). Avant de l'écarter, son relevé
        # de vues le plus RÉCENT passe sur la copie gardée (CORRECTIFS
        # 1.4) : les deux fiches ont pu relever la même vidéo à des dates
        # différentes.
        # Refus de vidéo du morceau conservé (2026-10-19) : celui d'une
        # RÈGLE tombe avec la fusion, celui fait À LA MAIN tient — la
        # vidéo du doublon ne passe alors pas.
        refusees = refus_videos_a_la_fusion(conn, keep_id, delete_id)
        for video_id in refusees:
            conn.execute(
                text("DELETE FROM track_videos WHERE track_id = :d AND video_id = :v"),
                {"d": delete_id, "v": video_id},
            )
        conn.execute(
            text("""
            UPDATE track_videos SET
              views = (SELECT d.views FROM track_videos d
                       WHERE d.track_id = :delete_id AND d.video_id = track_videos.video_id),
              views_updated = (SELECT d.views_updated FROM track_videos d
                       WHERE d.track_id = :delete_id AND d.video_id = track_videos.video_id)
            WHERE track_id = :keep_id AND EXISTS (
                SELECT 1 FROM track_videos d
                WHERE d.track_id = :delete_id AND d.video_id = track_videos.video_id
                  AND d.views IS NOT NULL
                  AND (track_videos.views IS NULL OR track_videos.views_updated IS NULL
                       OR d.views_updated > track_videos.views_updated)
            )"""),
            {"delete_id": delete_id, "keep_id": keep_id},
        )
        # Durée (e62) et chaîne (e63) de la vidéo : la copie gardée qui
        # n'en a pas prend celles du doublon — c'est la même vidéo.
        for colonne in ("duration", "channel", "channel_id"):
            conn.execute(
                text(f"""
                UPDATE track_videos SET
                  {colonne} = (SELECT d.{colonne} FROM track_videos d
                              WHERE d.track_id = :delete_id
                                AND d.video_id = track_videos.video_id)
                WHERE track_id = :keep_id AND {colonne} IS NULL AND EXISTS (
                    SELECT 1 FROM track_videos d
                    WHERE d.track_id = :delete_id AND d.video_id = track_videos.video_id
                      AND d.{colonne} IS NOT NULL
                )"""),
                {"delete_id": delete_id, "keep_id": keep_id},
            )
        conn.execute(
            text("""
            DELETE FROM track_videos WHERE track_id = :delete_id AND EXISTS (
                SELECT 1 FROM track_videos k WHERE k.track_id = :keep_id
                  AND k.video_id = track_videos.video_id
            )"""),
            {"delete_id": delete_id, "keep_id": keep_id},
        )
        conn.execute(
            text("UPDATE track_videos SET track_id = :keep_id WHERE track_id = :delete_id"),
            {"keep_id": keep_id, "delete_id": delete_id},
        )

    def _fusionner_editions(self, conn, keep_id: int, delete_id: int) -> None:
        """Les éditions des deux fiches."""
        # Éditions (e37) : même libellé des deux côtés = même édition.
        conn.execute(
            text("""
            DELETE FROM track_editions WHERE track_id = :delete_id AND EXISTS (
                SELECT 1 FROM track_editions k WHERE k.track_id = :keep_id
                  AND k.label = track_editions.label
            )"""),
            {"keep_id": keep_id, "delete_id": delete_id},
        )
        conn.execute(
            text("UPDATE track_editions SET track_id = :keep_id WHERE track_id = :delete_id"),
            {"keep_id": keep_id, "delete_id": delete_id},
        )

    def _fusionner_ids_spotify(self, conn, keep_id: int, delete_id: int) -> None:
        """Les ID Spotify des deux fiches."""
        # IDs Spotify (e23) : la fusion les RÉUNIT elle aussi. Deux
        # doublons portent souvent chacun une édition différente (le
        # single d'un côté, l'album de l'autre) : en faire choisir une
        # perdrait la reconnaissance de l'autre à la récolte croisée.
        # Sauf les ID que la fiche gardée refuse.
        for sid in self._spotify_refuses_de(conn, keep_id, delete_id):
            conn.execute(
                text("DELETE FROM track_spotify_ids WHERE track_id = :d AND spotify_id = :s"),
                {"d": delete_id, "s": sid},
            )
        conn.execute(
            text("""
            DELETE FROM track_spotify_ids WHERE track_id = :delete_id AND EXISTS (
                SELECT 1 FROM track_spotify_ids k WHERE k.track_id = :keep_id
                  AND k.spotify_id = track_spotify_ids.spotify_id
            )"""),
            {"delete_id": delete_id, "keep_id": keep_id},
        )
        conn.execute(
            text("UPDATE track_spotify_ids SET track_id = :keep_id WHERE track_id = :delete_id"),
            {"keep_id": keep_id, "delete_id": delete_id},
        )
        # `is_primary` recopie `tracks.spotify_id` : après réunion, les
        # IDs venus du doublon ne sont plus principaux (leur ligne n'existe
        # plus), seul celui du morceau conservé l'est.
        conn.execute(
            text(
                "UPDATE track_spotify_ids SET is_primary = "
                "(spotify_id = (SELECT spotify_id FROM tracks WHERE id = :keep_id)) "
                "WHERE track_id = :keep_id"
            ),
            {"keep_id": keep_id},
        )

    def _fusionner_parutions(self, conn, keep_id: int, delete_id: int) -> None:
        """Les disques des deux fiches, puis leurs projets."""
        # Parutions (e31) : une fusion de doublons réunit les
        # apparitions aussi. La contrainte `(release_id, track_id)`
        # impose d'écarter d'abord le lien déjà porté par le keep —
        # après lui avoir passé ses sources et sa place (2026-11-26).
        self._reunir_liens_de_parution(conn, keep_id, delete_id)
        conn.execute(
            text(
                "DELETE FROM release_track_sources WHERE release_track_id IN ("
                "SELECT d.id FROM release_tracks d WHERE d.track_id = :delete_id AND EXISTS ("
                "SELECT 1 FROM release_tracks k WHERE k.track_id = :keep_id "
                "AND k.release_id = d.release_id))"
            ),
            {"keep_id": keep_id, "delete_id": delete_id},
        )
        conn.execute(
            text(
                "DELETE FROM release_tracks WHERE track_id = :delete_id AND EXISTS ("
                "SELECT 1 FROM release_tracks k WHERE k.track_id = :keep_id "
                "AND k.release_id = release_tracks.release_id)"
            ),
            {"keep_id": keep_id, "delete_id": delete_id},
        )
        conn.execute(
            text("UPDATE release_tracks SET track_id = :keep_id WHERE track_id = :delete_id"),
            {"keep_id": keep_id, "delete_id": delete_id},
        )
        # Deux éditions peuvent désormais partager la fiche gardée :
        # leurs projets se refont (e67).
        for artiste in self._artistes_des_parutions(conn, keep_id):
            regrouper_en_base(conn, artiste)

    def _fusionner_constats(self, conn, keep_id: int, delete_id: int) -> None:
        """Les constats `instrumental` et `unreleased`."""
        # `instrumental` (e27) n'est PAS symétrique comme `unreleased` :
        # il doit rester cohérent avec les paroles que la ligne
        # conserve. La règle vit dans `track_soeurs`, avec sa mesure.
        lignes = (
            conn.execute(
                text(
                    "SELECT id, instrumental, lyrics FROM tracks "
                    "WHERE id IN (:keep_id, :delete_id)"
                ),
                {"keep_id": keep_id, "delete_id": delete_id},
            )
            .mappings()
            .all()
        )
        par_id = {int(ligne["id"]): ligne for ligne in lignes}
        garde, supprime = par_id.get(keep_id), par_id.get(delete_id)
        if garde is not None:
            conn.execute(
                text("UPDATE tracks SET instrumental = :v WHERE id = :id"),
                {
                    "v": fusionner_constat_instrumental(
                        garde["instrumental"],
                        supprime["instrumental"] if supprime else None,
                        bool((garde["lyrics"] or "").strip()),
                    ),
                    "id": keep_id,
                },
            )
        # e34 : le constat d'inédit se fusionne par le PLUS INFORMÉ.
        # `MIN` ignore les NULL, donc 0 (sorti, prouvé par une trace de
        # plateforme) l'emporte sur 1, qui l'emporte sur « jamais
        # constaté ». Une sortie constatée d'un côté vaut pour les deux
        # lignes : c'est le même enregistrement.
        conn.execute(
            text(
                "UPDATE tracks SET unreleased = (SELECT MIN(unreleased) FROM tracks "
                "WHERE id IN (:keep_id, :delete_id)) WHERE id = :keep_id"
            ),
            {"keep_id": keep_id, "delete_id": delete_id},
        )

    def _repointer_les_decisions(self, conn, keep_id: int, delete_id: int) -> None:
        """Panneau, décisions Kworb et variantes."""
        # Revue et variantes (2026-10-11 : 16 signalements pointaient des
        # fiches fusionnées) — le journal des corrections suit la fiche
        # gardée, un signalement de l'absorbée sera recalculé sur elle.
        for sql in (
            "UPDATE revue_corrections SET track_id = :keep_id WHERE track_id = :delete_id",
            # Une ligne Kworb confirmée vers l'absorbée vaut pour la gardée.
            "UPDATE kworb_decisions SET track_id = :keep_id WHERE track_id = :delete_id",
            "DELETE FROM revue_signalements WHERE track_id = :delete_id",
            "UPDATE track_spotify_ids SET variant_track_id = :keep_id "
            "WHERE variant_track_id = :delete_id",
        ):
            conn.execute(text(sql), {"keep_id": keep_id, "delete_id": delete_id})

    def merge_tracks(
        self,
        keep_id: int,
        delete_id: int,
        *,
        edition: dict | None = None,
        consigne: tuple[str, dict, dict] | None = None,
    ) -> bool:
        """Fusionne delete_id dans keep_id : transfère les crédits (en écartant
        ceux déjà présents à l'identique sur le morceau conservé) et les erreurs
        de scraping, puis supprime la ligne en doublon. Même mécanique que
        scripts/merge_duplicates.py + dédup. Le BACKUP est à faire par l'appelant
        AVANT (règle projet : backup avant toute opération destructive).

        Refusée (False, rien d'écrit) si les deux identifiants sont le même ou
        si l'une des fiches n'existe pas : la première forme effaçait la fiche
        avec ses crédits, la seconde supprimait l'absorbée en laissant ses
        lignes orphelines (revue du 2026-12-22, A6 — des fusions en chaîne,
        A→B puis B→C, y mènent), ou si une page Genius se perdrait.

        `edition` : l'absorbée est une édition de la gardée
        (`_absorber_en_edition`). `consigne` : `(artiste, désignation de
        l'absorbée, désignation de la gardée)`, la décision à consigner. Les deux
        s'écrivent dans la transaction de la fusion, donc dans son journal :
        elles s'annulent et se défont avec elle (2026-12-24 : l'édition et les
        retraits, écrits avant, survivaient à une fusion en échec ou défaite).

        L'ORDRE des étapes compte : `refuses` se lit avant toute copie ; les
        identifiants se comblent avant les ID Spotify (`is_primary` recopie la
        colonne) et le contenu avant les constats (`instrumental` dépend des
        paroles) ; l'édition Deezer se note avant la réunion des éditions ; les
        sœurs se synchronisent en dernier. Les colonnes dérivées (streams, durée,
        date) suivent au commit (`_rematerialiser_fiche`)."""
        if keep_id == delete_id:
            logger.warning(f"Fusion refusée : {keep_id} ne se fusionne pas avec elle-même")
            return False
        # Ce qu'elle touche est noté pour pouvoir la défaire seule (2026-12-22,
        # `scripts/defaire_fusion.py`) ; sans journal écrit, pas de fusion.
        journal = JournalDeFusion(self.engine.url.database, keep_id, delete_id)
        try:
            # Chantier A (décision utilisateur 2026-10-12 : un total YTM vaut
            # TOUJOURS la somme des vidéos mesurées) : la fiche gardée et ses
            # sœurs sont rematérialisées au commit. `_ytm_apres_fusion` ne
            # décide plus que pour une fiche sans aucune vidéo mesurée.
            with self._ecrire(journal) as conn:
                self._exiger_les_deux_fiches(conn, keep_id, delete_id)
                self._toucher(conn, keep_id)
                self._toucher_les_porteurs(conn, delete_id)
                journal.ouvrir(conn.connection.driver_connection)
                if edition is not None:
                    self._absorber_en_edition(conn, keep_id, delete_id, edition)
                if self._page_genius_perdue(conn, keep_id, delete_id):
                    raise FusionRefusee(
                        "l'absorbée a une page Genius que la gardée n'a pas "
                        "(garder la page, ou la noter en édition)"
                    )
                refuses = self._identites_refusees_a_la_fusion(conn, keep_id, delete_id)
                if edition is None:
                    # Même enregistrement : ce qui a été refusé à la main à l'une
                    # l'est à l'autre (J2). Une édition garde ses refus pour elle.
                    leguer_refus(conn, keep_id, delete_id)
                self._fusionner_identite(conn, keep_id, delete_id, refuses)
                transferred = self._fusionner_credits(conn, keep_id, delete_id)
                self._oublier_les_recherches(conn, delete_id)
                self._fusionner_observations(conn, keep_id, delete_id, refuses)
                self._fusionner_videos(conn, keep_id, delete_id)
                self._fusionner_editions(conn, keep_id, delete_id)
                self._fusionner_ids_spotify(conn, keep_id, delete_id)
                self._fusionner_parutions(conn, keep_id, delete_id)
                self._ytm_apres_fusion(conn, keep_id, delete_id)
                self._fusionner_constats(conn, keep_id, delete_id)
                self._repointer_les_decisions(conn, keep_id, delete_id)
                # Samples/interpolations (e79) : union chez la gardée (la clé
                # unique dédoublonne par source), le reste part ; le lien souple
                # vers l'absorbée en tant qu'ORIGINAL suit la gardée.
                conn.execute(
                    text("UPDATE OR IGNORE track_samples SET track_id = :k WHERE track_id = :d"),
                    {"k": keep_id, "d": delete_id},
                )
                conn.execute(
                    text("DELETE FROM track_samples WHERE track_id = :d"), {"d": delete_id}
                )
                conn.execute(
                    text(
                        "UPDATE track_samples SET sampled_track_id = :k "
                        "WHERE sampled_track_id = :d"
                    ),
                    {"k": keep_id, "d": delete_id},
                )
                conn.execute(
                    text("DELETE FROM tracks WHERE id = :delete_id"), {"delete_id": delete_id}
                )
                # Ce que la gardée reçoit de l'absorbée (ID Spotify secondaire,
                # édition Deezer…) vaut pour l'ENREGISTREMENT : ses lignes
                # sœurs le reçoivent aussi (2026-12-09 : « HLM Rezidants » de
                # Dicidens, la sœur chez Nessbeal sans l'ID de l'absorbée).
                rapport = synchroniser_soeurs(conn, keep_id)
                self._toucher(conn, *rapport["jumelles"])
                if consigne is not None:
                    consigner_fusion(conn, *consigne)
                logger.info(
                    f"🔀 Track {delete_id} fusionné dans {keep_id} "
                    f"({transferred} crédit(s) transféré(s))"
                )
                return True
        except FusionRefusee as e:
            logger.warning(f"Fusion refusée ({delete_id} dans {keep_id}) : {e}")
            return False
        except (SQLAlchemyError, sqlite3.Error, OSError) as e:
            journal.annuler()
            logger.error(f"Erreur fusion track {delete_id} → {keep_id}: {e}")
            return False

    def defaire_fusion(self, plan: PlanDeRetour) -> int:
        """Rend les lignes d'une fusion à leur état d'avant (journal des fusions).
        Sans écart, c'est l'état exact : rien à recalculer. Avec, les deux fiches
        repassent par leurs verdicts. Le BACKUP est à l'appelant."""
        lignes = plan.a_appliquer()
        with self._ecrire() as conn:
            appliquer_retour(conn.connection.driver_connection, lignes)
            if plan.ecarts:
                self._toucher(conn, plan.gardee, plan.absorbee)
        return len(lignes)

    def _unir_compteurs_ytm(self, conn, keep_id: int, delete_id: int) -> None:
        """Fusion : les compteurs YTM sans mesure exacte des deux fiches sont
        RÉUNIS, chacun une fois (même clé = même piste d'album ou même vidéo ;
        celui de la fiche gardée l'emporte). Avant la dédup des observations,
        qui n'en garderait qu'un."""
        compteurs = {
            **self._compteurs_ytm(conn, delete_id),
            **self._compteurs_ytm(conn, keep_id),
        }
        if compteurs:
            self._upsert_observations(
                conn,
                keep_id,
                [
                    Observation(
                        self.CHAMP_COMPTEURS_YTM,
                        json.dumps(dict(sorted(compteurs.items()))),
                        "ytmusic",
                        seen_at=datetime.now(),
                    )
                ],
            )

    def _ytm_apres_fusion(self, conn, keep_id: int, delete_id: int) -> None:
        """Vidéo principale de la fiche gardée, APRÈS la réunion des vidéos
        (CORRECTIFS 1.4, 2026-10-09). Le total `ytm_streams` n'est plus calculé
        ici (2026-10-20) : `_ecrire` le recalcule au commit depuis les vidéos
        réunies et les compteurs réunis (`_unir_compteurs_ytm`) — une vidéo que
        les deux doublons partageaient redevient attribuable. Un total d'avant
        e20 sans aucun fait derrière ne l'emporte plus (décision 2026-10-12,
        Josman « Boss »)."""
        lignes = {
            int(r["id"]): r
            for r in conn.execute(
                text(
                    "SELECT id, youtube_url, youtube_url_source, youtube_video_kind, "
                    "youtube_video_views, youtube_video_views_updated FROM tracks "
                    "WHERE id IN (:k, :d)"
                ),
                {"k": keep_id, "d": delete_id},
            ).mappings()
        }
        garde, autre = lignes.get(keep_id), lignes.get(delete_id)
        if garde is None:
            return
        # Vidéo principale : la gardée sans lien reprend celui de l'autre ; deux
        # liens différents, le PROTÉGÉ (manuel, Genius) l'emporte sur la recherche.
        if (
            autre is not None
            and autre["youtube_url"]
            and (
                not garde["youtube_url"]
                or (
                    autre["youtube_url_source"] in _YT_SOURCES_PROTEGEES
                    and garde["youtube_url_source"] not in _YT_SOURCES_PROTEGEES
                )
            )
        ):
            conn.execute(
                text(
                    "UPDATE tracks SET youtube_url = :u, youtube_url_source = :s, "
                    "youtube_video_kind = :k, youtube_video_views = :v, "
                    "youtube_video_views_updated = :vu WHERE id = :id"
                ),
                {
                    "u": autre["youtube_url"],
                    "s": autre["youtube_url_source"],
                    "k": autre["youtube_video_kind"],
                    "v": autre["youtube_video_views"],
                    "vu": autre["youtube_video_views_updated"],
                    "id": keep_id,
                },
            )
