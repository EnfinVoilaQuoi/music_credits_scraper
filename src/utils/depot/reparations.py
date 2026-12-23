"""Réparations par lots : crédits mal rangés, graphies, vues et textes à reprendre."""

from collections.abc import Iterable
from datetime import datetime
from typing import Any

from sqlalchemy import or_, select, text, update
from sqlalchemy.exc import SQLAlchemyError

from src.persistence.binding import date_bind
from src.persistence.schema import tracks
from src.utils.credit_sources import fondre_graphies, fondre_graphies_en_base
from src.utils.depot.commun import _CHAMPS_C1
from src.utils.encodage import reparer_c1
from src.utils.logger import get_logger
from src.utils.youtube_utils import extract_video_id

logger = get_logger(__name__)


class DepotReparations:
    """Classe mixte de `TrackRepository`. Requiert `self.engine`."""

    def echecs_d_usage_orphelins(self) -> list[int]:
        """Lignes `source_usage_failures` qui désignent une fiche disparue."""
        with self.engine.connect() as conn:
            return [
                r[0]
                for r in conn.execute(
                    text(
                        "SELECT id FROM source_usage_failures WHERE track_id IS NOT NULL "
                        "AND track_id NOT IN (SELECT id FROM tracks)"
                    )
                )
            ]

    def dissocier_echecs_d_usage_orphelins(self) -> int:
        """Rattrapage de ce que `delete_track` laissait avant le 2026-11-06 :
        l'historique reste, il ne désigne plus la fiche. Rend le nombre de lignes."""
        try:
            with self._ecrire() as conn:
                return conn.execute(
                    text(
                        "UPDATE source_usage_failures SET track_id = NULL "
                        "WHERE track_id IS NOT NULL AND track_id NOT IN (SELECT id FROM tracks)"
                    )
                ).rowcount
        except SQLAlchemyError as e:
            logger.error(f"Erreur dissocier_echecs_d_usage_orphelins : {e}")
            return 0

    def compter_credits_relations_deguisees(self) -> tuple[int, int]:
        """(lignes, morceaux) des « crédits » qui sont des références à un autre
        morceau — `genius_scraper_v3.est_relation_deguisee` (2026-09-21)."""
        from src.scrapers.genius_scraper_v3 import _RELATION_BY

        try:
            with self.engine.connect() as conn:
                row = conn.execute(
                    text(
                        "SELECT COUNT(*), COUNT(DISTINCT track_id) FROM credits "
                        "WHERE instr(name, :motif) > 0"
                    ),
                    {"motif": _RELATION_BY},
                ).one()
            return int(row[0]), int(row[1])
        except SQLAlchemyError as e:
            logger.error(f"Erreur compter_credits_relations_deguisees: {e}")
            return 0, 0

    def purger_credits_relations_deguisees(self) -> int:
        """Retire ces lignes (écrivain dédié — les scripts n'écrivent pas en
        direct dans `credits`). Le scraper ne les produit plus ; ce qui reste en
        base vient des scrapes antérieurs. Rend le nombre de lignes retirées."""
        from src.scrapers.genius_scraper_v3 import _RELATION_BY

        try:
            with self.engine.begin() as conn:
                res = conn.execute(
                    text("DELETE FROM credits WHERE instr(name, :motif) > 0"),
                    {"motif": _RELATION_BY},
                )
            logger.info(f"🧹 {res.rowcount} « crédits » relationnels retirés")
            return int(res.rowcount)
        except SQLAlchemyError as e:
            logger.error(f"Erreur purger_credits_relations_deguisees: {e}")
            return 0

    def credits_hors_credits(self) -> list[dict[str, Any]]:
        """Les lignes de rôle `Other` dont le libellé Genius est une métadonnée de
        la page (`credit_roles.LIBELLES_HORS_CREDITS`), pour `reclasser_credits`."""
        from src.utils.credit_roles import LIBELLES_HORS_CREDITS

        marques = ", ".join(f"'{libelle}'" for libelle in LIBELLES_HORS_CREDITS)
        with self.engine.connect() as conn:
            lignes = conn.execute(
                text(
                    "SELECT id, track_id, name, role_detail FROM credits "
                    f"WHERE role = 'Other' AND lower(role_detail) IN ({marques}) "  # noqa: S608
                    "ORDER BY id"
                )
            ).mappings()
            return [dict(ligne) for ligne in lignes]

    def credits_sans_personne(self) -> list[dict[str, Any]]:
        """Les crédits dont le nom ne désigne personne (`credit_roles.valeur_vide` :
        « Deleted Artist », « Unknown »…), avec le titre de leur fiche, pour
        `reclasser_credits`."""
        from src.utils.credit_roles import ne_designe_personne

        with self.engine.connect() as conn:
            lignes = conn.execute(
                text(
                    "SELECT c.id, c.track_id, c.name, c.role, c.source, t.title "
                    "FROM credits c JOIN tracks t ON t.id = c.track_id ORDER BY c.id"
                )
            ).mappings()
            return [
                dict(ligne)
                for ligne in lignes
                if ne_designe_personne(ligne["name"], ligne["source"])
            ]

    def credits_au_nom_d_annee(self) -> list[dict[str, Any]]:
        """Les crédits dont le nom est une année, avec le titre de leur fiche."""
        with self.engine.connect() as conn:
            lignes = conn.execute(
                text(
                    "SELECT c.id, c.track_id, c.name, c.role, c.role_detail, t.title "
                    "FROM credits c JOIN tracks t ON t.id = c.track_id "
                    "WHERE c.name GLOB '19[0-9][0-9]' OR c.name GLOB '20[0-9][0-9]' "
                    "ORDER BY c.id"
                )
            ).mappings()
            return [dict(ligne) for ligne in lignes]

    def reclasser_credits(
        self, roles: dict, suppressions=(), details: dict | None = None
    ) -> tuple[int, int]:
        """Change le rôle de crédits existants et en retire d'autres.

        Écrivain dédié, comme `purger_credits_relations_deguisees` : un script
        n'écrit pas en direct dans `credits` (`tests/test_scripts_deleguent`).
        L'appelant DÉCIDE ; ici on ne fait qu'écrire, en UNE transaction : un
        reclassement à demi appliqué laisserait la base dans un état que
        personne ne sait décrire.

        `suppressions` sert les doublons intra-source (Genius nomme la même
        personne sous « Writer » ET sous « Writers » resté en `Other`).

        `details` ({id: libellé}) pose AUSSI le `role_detail` des crédits qui y
        figurent : un crédit qui DEVIENT `Other` doit porter son libellé, sans
        quoi rien ne dirait plus ce qu'il est (« Sample Clearance », 2026-11-20).

        Rend (rôles changés, lignes retirées).
        """
        if not roles and not suppressions:
            return 0, 0
        try:
            with self.engine.begin() as conn:
                # Les doublons partent AVANT les reclassements : sinon un crédit
                # reclassé vers le rôle d'un doublon encore présent heurterait
                # la clé unique (e47) et ferait échouer toute la transaction.
                retires = 0
                for credit_id in suppressions:
                    res = conn.execute(
                        text("DELETE FROM credits WHERE id = :id"), {"id": int(credit_id)}
                    )
                    retires += int(res.rowcount or 0)
                changes = 0
                details = details or {}
                for credit_id, role in roles.items():
                    if credit_id in details:
                        res = conn.execute(
                            text(
                                "UPDATE credits SET role = :role, role_detail = :detail "
                                "WHERE id = :id"
                            ),
                            {"role": role, "detail": details[credit_id], "id": int(credit_id)},
                        )
                    else:
                        res = conn.execute(
                            text("UPDATE credits SET role = :role WHERE id = :id"),
                            {"role": role, "id": int(credit_id)},
                        )
                    changes += int(res.rowcount or 0)
            logger.info(f"🔁 {changes} crédit(s) reclassé(s), {retires} doublon(s) retiré(s)")
            return changes, retires
        except SQLAlchemyError as e:
            logger.error(f"Erreur reclasser_credits: {e}")
            return 0, 0

    def fiches_a_graphies_a_fondre(self) -> dict[int, list[tuple]]:
        """`{track_id: [(gagnant, perdants)]}` : les crédits sous deux graphies
        que l'écrivain fondrait (`credit_normalize.graphies_a_fondre`). Lecture."""
        from src.utils.credit_normalize import graphies_a_fondre

        par_fiche, artistes = self._credits_par_fiche()
        a_fondre = {
            tid: graphies_a_fondre(credits, artistes.get(tid)) for tid, credits in par_fiche.items()
        }
        return {tid: groupes for tid, groupes in a_fondre.items() if groupes}

    def fiches_aux_graphies_decidees(self) -> dict[int, list[tuple]]:
        """`{track_id: [(avant, après)]}` : ce que l'écrivain ferait des crédits
        écrits sous une graphie décidée à la main (`data/corrections/graphies.json`,
        `graphies_personnes`) — `avant` = `(nom, rôle, détail, source)` de la
        ligne, `après` = le nom qu'elle prend, ou None si elle se fond dans une
        autre. Lecture ; rattrapage : `scripts/appliquer_graphies_personnes.py`."""
        from src.utils.graphies_personnes import personne_de

        par_fiche, artistes = self._credits_par_fiche()
        rendus: dict[int, list[tuple]] = {}
        for tid, lus in par_fiche.items():
            artiste = artistes.get(tid)
            if not any(
                personne_de(c.nom_selon(s), c.role, s, artiste) for c in lus for s in c.sources
            ):
                continue
            avant = [(c, (c.name, c.role, c.role_detail, c.source)) for c in lus]
            gardes = {id(c) for c in fondre_graphies(lus, artiste)}
            changes = [
                (cle, c.name if id(c) in gardes else None)
                for c, cle in avant
                if id(c) not in gardes or c.name != cle[0]
            ]
            if changes:
                rendus[tid] = changes
        return rendus

    def _credits_par_fiche(self) -> tuple[dict[int, list], dict[int, str]]:
        """`({track_id: [Credit]}, {track_id: nom de l'artiste})` de toute la base."""
        from src.utils.credit_sources import lignes_de_credit

        with self.engine.connect() as conn:
            rows = (
                conn.execute(text("SELECT * FROM credits WHERE name IS NOT NULL ORDER BY id"))
                .mappings()
                .all()
            )
            artistes = dict(
                conn.execute(
                    text("SELECT t.id, a.name FROM tracks t JOIN artists a ON a.id = t.artist_id")
                ).fetchall()
            )
        par_fiche: dict[int, list] = {}
        for r, (_i, c) in zip(rows, lignes_de_credit(rows), strict=True):
            par_fiche.setdefault(r["track_id"], []).append(c)
        return par_fiche, artistes

    def poser_ids_genius_credits(self, ids: dict[int, int]) -> int:
        """Pose l'ID Genius de la personne (`credits.genius_artist_id`, e74) sur
        ces lignes `{credit_id: ID}`, en une transaction — jamais sur une ligne
        qui en a déjà un (un ID ne se remplace pas). Rend le nombre de lignes
        écrites. Rattrapage : `scripts/poser_ids_genius_credits.py`."""
        n = 0
        with self.engine.begin() as conn:
            for credit_id, gid in ids.items():
                n += conn.execute(
                    text(
                        "UPDATE credits SET genius_artist_id = :g "
                        "WHERE id = :i AND genius_artist_id IS NULL"
                    ),
                    {"g": int(gid), "i": int(credit_id)},
                ).rowcount
        return n

    def fondre_graphies_credits(self, track_ids: Iterable[int]) -> int:
        """Fond les crédits sous deux graphies de ces fiches, en une transaction
        (`credit_sources.fondre_graphies_en_base`). Rend le nombre de lignes
        fondues. Rattrapage : `scripts/fondre_graphies_credits.py`."""
        with self.engine.begin() as conn:
            return sum(fondre_graphies_en_base(conn, int(t)) for t in track_ids)

    def vues_d_une_autre_video(self) -> list[dict[str, Any]]:
        """Fiches à lien YouTube dont `youtube_video_views` est le compteur
        d'une AUTRE vidéo de la fiche (`track_videos`), pas celui de la vidéo du
        lien. Défaut d'`update_video_views` corrigé par e5266ec : sans méta pour
        la vidéo du lien, la première autre vidéo mesurée prenait sa place
        (vues ET nature). Lecture seule.

        Chaque cas porte sa correction : `juste` = (vues, relevé, nature) de la
        vidéo du lien quand une ligne de `track_videos` (de n'importe quelle
        fiche : le compteur est celui de la vidéo) l'a mesurée — la plus
        récente —, sinon None (la colonne se VIDE : une valeur montrée fausse
        part, aucune n'est inventée). Sans mesure, la nature part aussi quand
        c'est celle de l'autre vidéo (même relevé)."""
        with self.engine.connect() as conn:
            fiches = (
                conn.execute(
                    text(
                        "SELECT t.id, t.title, a.name AS artiste, t.youtube_url, "
                        "t.youtube_video_views, t.youtube_video_kind, "
                        "t.youtube_video_views_updated FROM tracks t "
                        "JOIN artists a ON a.id = t.artist_id "
                        "WHERE t.youtube_video_views IS NOT NULL "
                        "AND t.youtube_url IS NOT NULL AND t.youtube_url <> '' "
                        "ORDER BY a.name, t.id"
                    )
                )
                .mappings()
                .all()
            )
            videos: dict[int, dict[str, Any]] = {}
            mesures: dict[str, Any] = {}
            for v in (
                conn.execute(
                    text(
                        "SELECT track_id, video_id, views, kind, views_updated FROM track_videos "
                        "ORDER BY views_updated"
                    )
                )
                .mappings()
                .all()
            ):
                videos.setdefault(v["track_id"], {})[v["video_id"]] = v
                if v["views"] is not None:
                    mesures[v["video_id"]] = v  # la plus récente l'emporte (ORDER BY)
        cas = []
        for f in fiches:
            lien = extract_video_id(f["youtube_url"])
            if not lien:
                continue
            mesure = mesures.get(lien)
            if mesure is not None and mesure["views"] == f["youtube_video_views"]:
                continue
            autres = [
                v
                for vid, v in videos.get(f["id"], {}).items()
                if vid != lien and v["views"] is not None and v["views"] == f["youtube_video_views"]
            ]
            if not autres:
                continue
            autre = autres[0]
            nature = f["youtube_video_kind"]
            if mesure is not None:
                juste = (mesure["views"], mesure["views_updated"], mesure["kind"])
                nature_apres = mesure["kind"] or nature
            else:
                juste = None
                nature_apres = nature if nature != autre["kind"] else None
            cas.append(
                {
                    "track_id": f["id"],
                    "artiste": f["artiste"],
                    "titre": f["title"],
                    "video_lien": lien,
                    "vues": f["youtube_video_views"],
                    "nature": f["youtube_video_kind"],
                    "autre_video": autre["video_id"],
                    "juste": juste,
                    "nature_apres": nature_apres,
                }
            )
        return cas

    def rattraper_vues_du_lien(self, cas: list[dict[str, Any]]) -> int:
        """Applique `vues_d_une_autre_video` : vues, relevé et nature de la vidéo
        du lien, ou vidage (vues et relevé ; la nature selon `nature_apres`).
        Passe par `_ecrire` : sœurs et totaux recalculés en fin de transaction.
        Rend le nombre de fiches écrites."""
        ecrites = 0
        with self._ecrire() as conn:
            for c in cas:
                vues, releve = (c["juste"][0], c["juste"][1]) if c["juste"] else (None, None)
                ecrites += conn.execute(
                    update(tracks)
                    .where(tracks.c.id == c["track_id"])
                    .values(
                        youtube_video_views=vues,
                        youtube_video_views_updated=date_bind(releve) if releve else None,
                        youtube_video_kind=c["nature_apres"],
                        updated_at=datetime.now(),
                    )
                ).rowcount
                self._toucher(conn, c["track_id"])
        return ecrites

    def vues_sans_lien(self) -> list[dict[str, Any]]:
        """Fiches SANS lien YouTube qui gardent les vues ou la nature d'une
        vidéo (`youtube_video_*`) : posées avant `444a8a8`, qui ne les écrit
        plus sans lien (407 fiches mesurées le 2026-10-30). Lecture seule."""
        with self.engine.connect() as conn:
            return [
                dict(r)
                for r in conn.execute(
                    text(
                        "SELECT t.id AS track_id, t.title AS titre, a.name AS artiste, "
                        "t.youtube_video_views AS vues, t.youtube_video_kind AS nature "
                        "FROM tracks t JOIN artists a ON a.id = t.artist_id "
                        "WHERE (t.youtube_url IS NULL OR t.youtube_url = '') "
                        "AND (t.youtube_video_views IS NOT NULL "
                        "OR t.youtube_video_kind IS NOT NULL) ORDER BY a.name, t.id"
                    )
                ).mappings()
            ]

    def vider_vues_sans_lien(self, track_ids: list[int]) -> int:
        """Vide vues, relevé et nature des fiches données, si elles n'ont
        toujours pas de lien (décision utilisateur 2026-10-30). Passe par
        `_ecrire`. Rend le nombre de fiches écrites."""
        ecrites = 0
        with self._ecrire() as conn:
            for tid in track_ids:
                ecrites += conn.execute(
                    update(tracks)
                    .where(tracks.c.id == tid)
                    .where(or_(tracks.c.youtube_url.is_(None), tracks.c.youtube_url == ""))
                    .values(
                        youtube_video_views=None,
                        youtube_video_views_updated=None,
                        youtube_video_kind=None,
                        updated_at=datetime.now(),
                    )
                ).rowcount
                self._toucher(conn, tid)
        return ecrites

    def titres_pages_spotify(self) -> list[dict[str, Any]]:
        """`[{track_id, titre, artiste, spotify_id, page}]` des fiches à ID
        Spotify principal — ce que `scripts/rafraichir_titres_spotify.py`
        compare à la dernière lecture de la page de l'ID. Lecture seule."""
        with self.engine.connect() as conn:
            return [
                dict(r)
                for r in conn.execute(
                    text(
                        "SELECT t.id AS track_id, t.title AS titre, a.name AS artiste, "
                        "t.spotify_id, t.spotify_page_title AS page "
                        "FROM tracks t JOIN artists a ON a.id = t.artist_id "
                        "WHERE t.spotify_id IS NOT NULL AND t.spotify_id != '' "
                        "ORDER BY a.name, t.id"
                    )
                ).mappings()
            ]

    def poser_titres_pages_spotify(self, ecarts: list[dict[str, Any]]) -> int:
        """Pose `spotify_page_title` = `neuf` sur chaque fiche de `ecarts`, si
        son ID principal est toujours `spotify_id` (le titre décrit la page de
        CET ID). Aucune colonne dérivée n'en dépend : pas de `_toucher`. Rend
        le nombre de fiches écrites."""
        ecrites = 0
        with self._ecrire() as conn:
            for e in ecarts:
                ecrites += conn.execute(
                    update(tracks)
                    .where(tracks.c.id == e["track_id"], tracks.c.spotify_id == e["spotify_id"])
                    .values(spotify_page_title=e["neuf"], updated_at=datetime.now())
                ).rowcount
        return ecrites

    def textes_a_caracteres_c1(self) -> list[dict[str, Any]]:
        """Les titres, paroles et anecdotes qui portent un caractère de contrôle
        C1 (`encodage.reparer_c1`) : `[{id, champ, valeur}]`."""
        with self.engine.connect() as conn:
            lignes = conn.execute(select(tracks.c.id, *[tracks.c[c] for c in _CHAMPS_C1])).all()
        return [
            {"id": ligne.id, "champ": champ, "valeur": getattr(ligne, champ)}
            for ligne in lignes
            for champ in _CHAMPS_C1
            if (getattr(ligne, champ) or "") != reparer_c1(getattr(ligne, champ) or "")
        ]

    def textes_c1_hors_genius(self) -> list[str]:
        """Le même défaut là où il ne vient pas de Genius (LRC, titres de vidéo) :
        pour le dire, rien de ce qui suit ne les répare."""
        with self.engine.connect() as conn:
            lrc = conn.execute(
                text(
                    "SELECT track_id, source, value FROM observations WHERE field = 'lyrics_synced'"
                )
            ).all()
            videos = conn.execute(
                text("SELECT track_id, video_id, title FROM track_videos WHERE title IS NOT NULL")
            ).all()
        return [f"#{t} LRC {s}" for t, s, v in lrc if isinstance(v, str) and v != reparer_c1(v)] + [
            f"#{t} vidéo {v}" for t, v, x in videos if x != reparer_c1(x)
        ]

    def corriger_texte_de_page(
        self, track_id: int, *, lyrics: str | None = None, anecdotes: str | None = None
    ) -> bool:
        """Réécrit le texte des paroles ou de l'anecdote, sans toucher ni à sa
        provenance ni à sa date de lecture : le même texte, corrigé. Chaque ligne
        sœur porte le même défaut et passe de même : l'horloge de lecture qui
        départage les sœurs ne bouge pas."""
        valeurs = {c: v for c, v in (("lyrics", lyrics), ("anecdotes", anecdotes)) if v is not None}
        if not valeurs:
            return False
        try:
            with self._ecrire() as conn:
                self._toucher(conn, track_id)
                conn.execute(
                    update(tracks)
                    .where(tracks.c.id == track_id)
                    .values(**valeurs, updated_at=datetime.now())
                )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur corriger_texte_de_page (track_id={track_id}): {e}")
            return False
