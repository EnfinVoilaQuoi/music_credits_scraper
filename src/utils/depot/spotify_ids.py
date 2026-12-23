"""ID Spotify d'une fiche (`track_spotify_ids`) : poser, retirer, changer le principal."""

from datetime import datetime
from typing import Any

from sqlalchemy import bindparam, select, text, update
from sqlalchemy.exc import SQLAlchemyError

from src.models import TrackSpotifyId
from src.persistence.schema import tracks
from src.utils.depot.commun import ecart_spotify_principal
from src.utils.logger import get_logger
from src.utils.track_soeurs import effacer_chez_les_soeurs, synchroniser_soeurs

logger = get_logger(__name__)


class DepotSpotifyIds:
    """Classe mixte de `TrackRepository`. Requiert `self.engine`."""

    # ──────────────────────────────────────────────────────────────────────────
    # Streams Spotify (Kworb · Spotify web)
    # ──────────────────────────────────────────────────────────────────────────

    @staticmethod
    def _as_int_or_none(value) -> int | None:
        """Entier d'une valeur d'observation, rendue BRUTE (souvent en TEXT)."""
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    def get_principal_spotify_ids(self, track_ids) -> dict[int, str]:
        """`{track_id: spotify_id PRINCIPAL}` des fiches demandées (sans ID : absentes)."""
        ids = sorted({int(t) for t in track_ids or ()})
        if not ids:
            return {}
        with self.engine.connect() as conn:
            rows = conn.execute(
                select(tracks.c.id, tracks.c.spotify_id).where(
                    tracks.c.id.in_(ids), tracks.c.spotify_id.is_not(None)
                )
            ).fetchall()
        return {r.id: r.spotify_id for r in rows if r.spotify_id}

    def get_track_ids_by_spotify_id(self) -> dict[str, list[tuple[int, int]]]:
        """Carte `spotify_id → [(track_id, artist_id), …]` sur TOUTE la base.

        C'est elle qui rend possible la RÉCOLTE CROISÉE du scrape Spotify : une
        page titre expose les compteurs de quinze autres morceaux, souvent ceux de
        collaborateurs — sur une base de rap français, les featurings sont la
        norme. Reconnaître ces morceaux suppose de s'appuyer sur un ID et jamais
        sur un nom : l'attribution par nom est précisément ce qui a fait écrire le
        catalogue de Limsa d'Aulnay sur Isha (JOURNAL 2026-07-02).

        Le périmètre est volontairement GLOBAL, pas limité à l'artiste du run :
        c'est tout l'intérêt de la récolte.

        **Une LISTE, pas une paire** (2026-09-08). Un même `spotify_id` porte
        plusieurs lignes — l'enregistrement chez son auteur, la ligne « feat »
        chez l'invité — et l'ancienne compréhension de dict, sur un SELECT sans
        `ORDER BY`, n'en gardait qu'une (en pratique le plus haut `rowid`). Ce
        n'était pas une perte ponctuelle mais une BOUCLE : la ligne perdante
        n'avait jamais d'observation, restait donc éternellement « périmée » pour
        `_build_queue`, et consommait une page du plafond à chaque run pour un
        résultat qui ne l'atteindrait jamais. Mesuré : 6 IDs partagés, 12 lignes,
        6 invisibles.

        Deux magasins alimentent la carte, et il en faut deux : `tracks.spotify_id`
        (l'ID PRINCIPAL, seul écrit par `save_track`) et `track_spotify_ids`
        (e23, les éditions alternatives, qui ne passent que par l'écrivain dédié).
        Ignorer le premier rendrait la carte aveugle à tout ID posé par un
        enrichissement ; ignorer le second ferait retomber le pluriel d'éditions.

        Les RENDITIONS (e28) n'y sont PAS : leur compteur est le leur, pas celui
        du morceau — mappées ici, elles feraient écrire sur le parent le compteur
        de la variante, et « revendiqueraient » l'ID contre une vraie ligne remix.
        """
        try:
            with self.engine.connect() as conn:
                rows = (
                    conn.execute(
                        text(
                            "SELECT id, artist_id, spotify_id FROM tracks "
                            "WHERE spotify_id IS NOT NULL AND spotify_id != '' "
                            "UNION "
                            "SELECT t.id, t.artist_id, s.spotify_id "
                            "FROM track_spotify_ids s JOIN tracks t ON t.id = s.track_id "
                            "WHERE s.spotify_id IS NOT NULL AND s.spotify_id != '' "
                            "AND s.kind = 'edition'"
                        )
                    )
                    .mappings()
                    .all()
                )
            carte: dict[str, list[tuple[int, int]]] = {}
            for r in rows:
                carte.setdefault(r["spotify_id"], []).append((r["id"], r["artist_id"]))
            # Ordre STABLE : deux runs successifs doivent rapporter la même
            # chose, et `harvested_foreign` compter la même ligne.
            for lignes in carte.values():
                lignes.sort()
            return carte
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_track_ids_by_spotify_id: {e}")
            return {}

    def lignes_du_spotify_id(self, spotify_id: str) -> list[dict[str, Any]]:
        """Les lignes qui revendiquent un `spotify_id`, sur TOUTE la base.

        Portée GLOBALE, et c'est le point : un `spotify_id` est un identifiant
        mondial, alors que le garde-fou d'unicité ne regardait que les morceaux
        de l'artiste courant. Il était donc aveugle au cas mesuré le 2026-09-08 —
        « Rentre dans le Cercle - Belgique #1 » (Swing) et « 13 Organisé » (SCH)
        portaient le MÊME ID, et la durée avait suivi.

        Les deux magasins sont interrogés pour la même raison que
        `get_track_ids_by_spotify_id` : la colonne porte l'ID principal, la table
        les éditions alternatives.
        """
        if not spotify_id:
            return []
        try:
            with self.engine.connect() as conn:
                return [
                    dict(r)
                    for r in conn.execute(
                        text(
                            "SELECT id, artist_id, title FROM tracks "
                            "WHERE spotify_id = :sid "
                            "UNION "
                            "SELECT t.id, t.artist_id, t.title "
                            "FROM track_spotify_ids s JOIN tracks t ON t.id = s.track_id "
                            "WHERE s.spotify_id = :sid AND s.kind = 'edition'"
                        ),
                        {"sid": spotify_id},
                    )
                    .mappings()
                    .all()
                ]
        except SQLAlchemyError as e:
            logger.error(f"Erreur lignes_du_spotify_id({spotify_id!r}): {e}")
            return []

    def oublier_constat_spotify(self, track_id: int) -> bool:
        """Remet à « jamais cherché » un « pas sur Spotify » daté sur une PANNE
        (2026-09-28 : le provider datait `spotify_id_checked_at` même quand la
        recherche n'avait rien pu lire). Seulement sans ID — un ID en place est
        un constat, pas un manque ; sœurs comprises, la colonne étant partagée
        (sinon la synchronisation la recopierait au prochain enregistrement)."""
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)

                def oublier(tid: int) -> None:
                    conn.execute(
                        text(
                            "UPDATE tracks SET spotify_id_checked_at = NULL, updated_at = :now "
                            "WHERE id = :id AND (spotify_id IS NULL OR spotify_id = '')"
                        ),
                        {"id": tid, "now": datetime.now()},
                    )

                oublier(track_id)
                effacer_chez_les_soeurs(conn, track_id, oublier)
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur oublier_constat_spotify({track_id}): {e}")
            return False

    def update_track_spotify_id(
        self, track_id: int, spotify_id: str, source: str = "kworb"
    ) -> bool:
        """Backfill du Spotify Track ID (ex: depuis les liens des pages Kworb).
        Ne remplace jamais un ID PRINCIPAL existant.

        L'ID est en revanche TOUJOURS indexé dans `track_spotify_ids` (e23) : un
        morceau a couramment plusieurs éditions, et « il en existe déjà un » ne
        veut pas dire « celui-ci est faux ». C'est précisément ce que l'ancienne
        version perdait — un second ID découvert par Kworb n'allait nulle part.
        """
        try:
            stmt = (
                update(tracks)
                .where(
                    tracks.c.id == track_id,
                    (tracks.c.spotify_id.is_(None)) | (tracks.c.spotify_id == ""),
                )
                .values(spotify_id=spotify_id)
            )
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
                conn.execute(stmt)
            self.record_track_spotify_ids(
                track_id, [TrackSpotifyId(spotify_id=spotify_id, source=source)]
            )
            # L'ID vaut pour l'ENREGISTREMENT : les lignes sœurs vides le
            # reçoivent, comme par `save_track` (2026-12-08 : 9 familles avec
            # l'ID d'un côté seulement, Senamo / La Smala, Exodarap / JeanJass).
            with self._ecrire() as conn:
                rapport = synchroniser_soeurs(conn, track_id)
                self._toucher(conn, track_id, *rapport["jumelles"])
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur update_track_spotify_id (track_id={track_id}): {e}")
            return False

    # ──────────────────────────────────────────────────────────────────────────
    # Identifiants Spotify d'un morceau (table `track_spotify_ids`, e23)
    # ──────────────────────────────────────────────────────────────────────────

    def record_track_spotify_ids(self, track_id: int, entries) -> int:
        """Enregistre ce qu'UNE passe a vu des IDs Spotify d'un morceau. Écrivain DÉDIÉ.

        `save_track` n'écrit JAMAIS cette table — même règle que `track_videos`
        (e20), `certifications` et `relationships` (2026-09-06).

        **Additif par construction** : aucun producteur ne connaît la liste
        complète — Genius en donne un, Kworb un autre, le scraper un troisième,
        et un même morceau existe en single ET sur l'album. Une écriture
        « autoritative » ferait perdre à chaque passe ce que les autres ont
        trouvé ; le retrait est donc un geste EXPLICITE
        (`forget_track_spotify_id`).

        `is_primary` n'est pas décidé ici : il RECOPIE `tracks.spotify_id`, seul
        verdict de « l'ID qu'on ouvre ». Un drapeau qui trancherait de son côté
        serait un second endroit où se calcule le même jugement.

        Returns:
            Nombre d'IDs écrits (insérés ou mis à jour).
        """
        entries = [e for e in (entries or []) if e and e.spotify_id]
        if not entries:
            return 0
        now = datetime.now()
        ecrites = 0
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
                principal = conn.execute(
                    text("SELECT spotify_id FROM tracks WHERE id = :tid"), {"tid": track_id}
                ).scalar()
                connus = {
                    r["spotify_id"]: r
                    for r in conn.execute(
                        text(
                            "SELECT spotify_id, source, label FROM track_spotify_ids "
                            "WHERE track_id = :tid"
                        ),
                        {"tid": track_id},
                    )
                    .mappings()
                    .all()
                }
                for entry in entries:
                    ancienne = connus.get(entry.spotify_id)
                    est_principal = bool(principal) and entry.spotify_id == principal
                    if ancienne is None:
                        conn.execute(
                            text(
                                "INSERT INTO track_spotify_ids "
                                "(track_id, spotify_id, source, is_primary, seen_at, kind, label) "
                                "VALUES (:tid, :sid, :source, :prim, :now, :kind, :label)"
                            ),
                            {
                                "tid": track_id,
                                "sid": entry.spotify_id,
                                "source": entry.source,
                                "prim": est_principal,
                                "now": now,
                                "kind": entry.kind or "edition",
                                "label": entry.label,
                            },
                        )
                    else:
                        # Une provenance connue ne se laisse pas écraser par un
                        # None : la passe qui redécouvre un ID ne sait pas
                        # toujours d'où il venait. Même règle pour `label`, et
                        # `kind` n'est JAMAIS touché ici : une passe qui revoit
                        # un ID ne sait pas sa nature (e28).
                        conn.execute(
                            text(
                                "UPDATE track_spotify_ids SET source = :source, "
                                "is_primary = :prim, seen_at = :now, label = :label "
                                "WHERE track_id = :tid AND spotify_id = :sid"
                            ),
                            {
                                "tid": track_id,
                                "sid": entry.spotify_id,
                                "source": entry.source or ancienne["source"],
                                "prim": est_principal,
                                "now": now,
                                "label": entry.label or ancienne["label"],
                            },
                        )
                    ecrites += 1
                # Re-synchronisation COMPLÈTE du drapeau : il RECOPIE la colonne,
                # donc il doit la suivre sur TOUTES les lignes du morceau, pas
                # seulement sur celles que cette passe écrit. Sans ça, une ligne
                # marquée principale peut survivre à un changement de colonne et
                # devenir un second verdict qui contredit le premier — 19 cas
                # constatés en base le 2026-09-08.
                conn.execute(
                    text(
                        "UPDATE track_spotify_ids SET is_primary = "
                        "(:principal IS NOT NULL AND spotify_id = :principal) "
                        "WHERE track_id = :tid"
                    ),
                    {"tid": track_id, "principal": principal},
                )
            return ecrites
        except SQLAlchemyError as e:
            logger.error(f"Erreur record_track_spotify_ids (track_id={track_id}): {e}")
            return 0

    def ids_spotify_principaux_desalignes(self) -> list[dict[str, Any]]:
        """Fiches dont `tracks.spotify_id` n'a pas sa ligne PRINCIPALE dans
        `track_spotify_ids` : la colonne sans ligne, sa ligne non principale,
        ou une autre ligne marquée principale. Lecture seule ; rend
        `[{"track_id", "artiste", "titre", "spotify_id", "ligne", "autres_principales"}]`
        (`ligne` : None sans ligne, sinon son `is_primary`). Même définition que
        l'invariant d'audit `spotify_principal`."""
        with self.engine.connect() as conn:
            fiches = (
                conn.execute(
                    text(
                        "SELECT t.id, t.title, t.spotify_id, a.name AS artiste FROM tracks t "
                        "JOIN artists a ON a.id = t.artist_id "
                        "WHERE (t.spotify_id IS NOT NULL AND t.spotify_id <> '') "
                        "OR t.id IN (SELECT track_id FROM track_spotify_ids WHERE is_primary = 1) "
                        "ORDER BY a.name, t.id"
                    )
                )
                .mappings()
                .all()
            )
            lignes: dict[int, dict[str, bool]] = {}
            for r in conn.execute(
                text("SELECT track_id, spotify_id, is_primary FROM track_spotify_ids")
            ):
                lignes.setdefault(r[0], {})[r[1]] = bool(r[2])
        ecarts = []
        for f in fiches:
            colonne = f["spotify_id"] or None
            siennes = lignes.get(f["id"], {})
            if ecart_spotify_principal(colonne, siennes) is None:
                continue
            ecarts.append(
                {
                    "track_id": f["id"],
                    "artiste": f["artiste"],
                    "titre": f["title"],
                    "spotify_id": colonne,
                    "ligne": siennes.get(colonne) if colonne else None,
                    "autres_principales": sorted(
                        s for s, prim in siennes.items() if prim and s != colonne
                    ),
                }
            )
        return ecarts

    def aligner_ids_spotify_principaux(self, provenances: dict[str, str] | None = None) -> int:
        """Rattrapage de `ids_spotify_principaux_desalignes` : la ligne
        manquante de l'ID principal est posée (provenance tirée de
        `provenances` {spotify_id: source}, sinon NULL — « non tracée »), et
        `is_primary` recopie la colonne. ADDITIF : aucune ligne ni colonne
        n'est retirée. Passe par `_ecrire` (recalcul de chaque fiche, sœurs
        comprises). Rend le nombre de fiches traitées."""
        ecarts = self.ids_spotify_principaux_desalignes()
        if not ecarts:
            return 0
        provenances = provenances or {}
        now = datetime.now()
        with self._ecrire() as conn:
            for e in ecarts:
                if e["spotify_id"] and e["ligne"] is None:
                    conn.execute(
                        text(
                            "INSERT INTO track_spotify_ids "
                            "(track_id, spotify_id, source, is_primary, seen_at, kind) "
                            "VALUES (:tid, :sid, :source, 1, :now, 'edition')"
                        ),
                        {
                            "tid": e["track_id"],
                            "sid": e["spotify_id"],
                            "source": provenances.get(e["spotify_id"]),
                            "now": now,
                        },
                    )
                # `_rematerialiser_fiche` (fin de `_ecrire`) recopie la colonne
                # dans `is_primary` sur toutes les lignes de la fiche.
                self._toucher(conn, e["track_id"])
        return len(ecarts)

    def forget_track_spotify_id(self, track_id: int, spotify_id: str) -> bool:
        """Retire UN identifiant Spotify d'un morceau (rejet d'un ID erroné).

        Pendant explicite de l'additivité de `record_track_spotify_ids` : le seul
        chemin par lequel un ID quitte la table.
        """
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
                supprimes = conn.execute(
                    text(
                        "DELETE FROM track_spotify_ids WHERE track_id = :tid AND spotify_id = :sid"
                    ),
                    {"tid": track_id, "sid": spotify_id},
                ).rowcount
            return supprimes > 0
        except SQLAlchemyError as e:
            logger.error(f"Erreur forget_track_spotify_id({track_id}, {spotify_id!r}): {e}")
            return False

    #: Sources qui n'existent QUE parce qu'un `spotify_id` était posé : elles
    #: sont interrogées AVEC lui, donc tout ce qu'elles ont dit décrit le morceau
    #: que cet ID désigne — un autre morceau, quand l'ID est faux. ReccoBeats
    #: prend le Track ID en entrée (et rend `durationMs`, d'où des durées qui
    #: « suivent » l'ID) ; Kworb et le scrape des pages Spotify attribuent leurs
    #: compteurs PAR ID. SongBPM n'y est PAS : il cherche par artiste et titre,
    #: ses mesures survivent au rejet de l'ID.
    SOURCES_LIEES_A_L_ID_SPOTIFY = ("reccobeats", "spotify_web", "kworb")

    def _retirer_id_spotify(self, conn, track_id: int, spotify_id, rapport: dict) -> dict:
        """Les trois gestes de `clear_track_spotify_id` sur UNE ligne, dans la
        transaction de l'appelant (la ligne visée, puis chacune de ses sœurs)."""
        ligne = (
            conn.execute(
                text("SELECT spotify_id, duration FROM tracks WHERE id = :tid"),
                {"tid": track_id},
            )
            .mappings()
            .first()
        )
        if ligne is None:
            logger.warning(f"clear_track_spotify_id : morceau {track_id} introuvable")
            return rapport
        vise = spotify_id or ligne["spotify_id"]
        if not vise:
            return rapport
        rapport["id_retire"] = vise

        conn.execute(
            text("DELETE FROM track_spotify_ids WHERE track_id = :tid AND spotify_id = :sid"),
            {"tid": track_id, "sid": vise},
        )
        if ligne["spotify_id"] and ligne["spotify_id"] != vise:
            # Un ID SECONDAIRE : les sources à valeur unique (spotify_web,
            # Kworb, ReccoBeats…) ne s'alimentent que depuis l'ID PRINCIPAL,
            # resté en place — leurs mesures ne sont pas celles de l'ID retiré.
            # Les effacer perdait les streams et la durée justes de la fiche
            # (« New God Flow.1 », 25 M de streams, 2026-11-19).
            return rapport

        if ligne["spotify_id"] == vise:
            conn.execute(
                text(
                    "UPDATE tracks SET spotify_id = NULL, spotify_page_title = NULL, "
                    "spotify_id_checked_at = NULL, updated_at = :now WHERE id = :tid"
                ),
                {"tid": track_id, "now": datetime.now()},
            )
            rapport["colonne_effacee"] = True
            # `is_primary` RECOPIE la colonne : celle-ci étant vide,
            # plus aucune édition n'est principale. Laisser le drapeau
            # levé sur une édition survivante en ferait un second
            # verdict, qui contredirait le premier. On ne PROMEUT pas
            # non plus l'édition restante : elle n'a pas été jugée digne
            # d'être celle qu'on ouvre, et la promouvoir d'office
            # ressusciterait peut-être un autre ID fautif.
            conn.execute(
                text("UPDATE track_spotify_ids SET is_primary = 0 WHERE track_id = :tid"),
                {"tid": track_id},
            )

        # `expanding=True` : sans lui, SQLAlchemy passe le tuple comme
        # UN paramètre et SQLite refuse « IN ? ».
        sources = bindparam("sources", expanding=True)
        params = {"tid": track_id, "sources": list(self.SOURCES_LIEES_A_L_ID_SPOTIFY)}
        retirees = (
            conn.execute(
                text(
                    "SELECT field, source FROM observations WHERE track_id = :tid "
                    "AND source IN :sources"
                ).bindparams(sources),
                params,
            )
            .mappings()
            .all()
        )
        if retirees:
            conn.execute(
                text(
                    "DELETE FROM observations WHERE track_id = :tid AND source IN :sources"
                ).bindparams(sources),
                params,
            )
        rapport["observations_retirees"] = [(r["field"], r["source"]) for r in retirees]

        # Les colonnes de streams suivent les observations qui restent.
        # `_arbitrer_streams` rend {} quand il n'en reste AUCUNE : c'est
        # justement le cas où la colonne doit être vidée, pas laissée
        # telle quelle avec le chiffre d'un autre morceau.
        # NB : itérer les `RowMapping` de `retirees` donnerait leurs CLÉS
        # (« field », « source »), pas leurs valeurs — d'où la liste de
        # tuples ci-dessus, qui est la forme du rapport.
        liees = rapport["observations_retirees"]
        valeurs = self._arbitrer_streams(conn, track_id)
        if not valeurs and any(f == "spotify_streams" for f, _ in liees):
            valeurs = {"spotify_streams": None, "spotify_streams_updated": None}
        # Le QUOTIDIEN ne vient que de Kworb, qui attribue PAR ID Spotify
        # et n'est pas arbitré (aucune autre source ne le publie) : il
        # n'a donc pas de verdict qui le remette d'aplomb, et rester en
        # place ferait de lui le seul reliquat visible du morceau de
        # quelqu'un d'autre. Oublié au premier jet — 3 lignes le
        # portaient encore après le nettoyage du 2026-09-08.
        if any(src == "kworb" for _, src in liees):
            valeurs["spotify_daily_streams"] = None
        if valeurs:
            conn.execute(update(tracks).where(tracks.c.id == track_id).values(**valeurs))

        # Les champs de DISCOGRAPHIE retirés (la durée ReccoBeats ou
        # spotify_web) se ré-arbitrent comme les streams : depuis le lot
        # B la colonne n'est que le verdict des observations. Sans ce
        # geste, la durée de l'AUTRE morceau restait en colonne sans plus
        # aucune preuve (2026-09-29 : « WHERE I'M FROM » gardait les
        # 190 s de BUTTERFLY EFFECT, 55 colonnes sans observation).
        champs = {f for f, _ in liees if f in self.COLONNES_DISCOGRAPHIE}
        if champs:
            self._ecrire_colonnes_discographie(
                conn, track_id, self._arbitrer_discographie(conn, track_id, champs)
            )
        reste = conn.execute(
            text("SELECT duration FROM tracks WHERE id = :tid"), {"tid": track_id}
        ).scalar()
        if reste and any(src == "reccobeats" for _, src in liees):
            rapport["duree_suspecte"] = reste
        return rapport

    def clear_track_spotify_id(self, track_id: int, spotify_id: str | None = None) -> dict:
        """Rejette l'ID Spotify d'un morceau — les trois gestes indissociables.

        Même forme que le rejet d'une vidéo YouTube (2026-09-07), et pour la même
        raison : un identifiant faux ne se retire pas d'un seul endroit.

        1. **oublier** la ligne de `track_spotify_ids` (e23) ;
        2. **effacer** `tracks.spotify_id` si c'est bien cet ID — et avec lui
           `spotify_page_title` (qui décrit la page de l'autre morceau) et
           `spotify_id_checked_at` (le morceau redevient « jamais cherché », donc
           le prochain run le résout au lieu de le croire absent de Spotify) ;
        3. **retirer ce qui en découlait** : les observations des sources
           interrogées PAR l'ID, puis ré-arbitrer les colonnes de streams.

        Le troisième geste est le seul qui ne va pas de soi, et c'est le plus
        important : sans lui la ligne garde le BPM, la tonalité et les streams
        d'un autre morceau, sans que rien ne le signale plus — l'ID fautif, lui,
        aurait disparu.

        La durée suit ses OBSERVATIONS (lot B) : celles des sources interrogées
        par l'ID partent, la colonne est ré-arbitrée sur ce qui reste (vide s'il
        ne reste rien). Une durée `legacy` restante n'a pas de provenance : le
        rapport la SIGNALE (`duree_suspecte`) et l'appelant tranche.

        Returns:
            Un rapport de ce qui a été retiré (et de ce qui reste à trancher).
        """
        rapport = {
            "id_retire": None,
            "colonne_effacee": False,
            "observations_retirees": [],
            "duree_suspecte": None,
        }
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
                self._retirer_id_spotify(conn, track_id, spotify_id, rapport)
                vise = rapport["id_retire"]
                if not vise:
                    return rapport

                # Même enregistrement chez un autre artiste (ligne SŒUR) : l'ID y
                # est tout aussi faux. Laissé là, l'union des sœurs le rendait à
                # la ligne d'où on venait de le retirer (2026-10-11 : Kid Cudi
                # « Sky City » portait un ID refusé chez Kanye West).
                # Une sœur dont la colonne porte un AUTRE ID (non remplaçable) ne
                # perd que la ligne de table (`_retirer_id_spotify`) : ses
                # mesures peuvent venir du sien.
                def chez_la_soeur(jumelle):
                    self._retirer_id_spotify(
                        conn,
                        jumelle,
                        vise,
                        {
                            "id_retire": None,
                            "colonne_effacee": False,
                            "observations_retirees": [],
                            "duree_suspecte": None,
                        },
                    )

                effacer_chez_les_soeurs(conn, track_id, chez_la_soeur)

            logger.info(
                f"🧹 ID Spotify {vise} retiré du morceau {track_id} "
                f"({len(rapport['observations_retirees'])} observation(s) liée(s))"
            )
            return rapport
        except SQLAlchemyError as e:
            logger.error(f"Erreur clear_track_spotify_id (track_id={track_id}): {e}")
            return rapport

    def changer_id_spotify_principal(self, track_id: int, spotify_id: str) -> bool:
        """Change l'ID principal pour un autre ID DÉJÀ connu de la fiche, sœurs
        comprises : deux parutions Spotify du même enregistrement (Anton Serra
        seul, ou Lucio Bukowski, Oster Lapwass, Anton Serra, 2026-11-04). Aucun ID
        ne part de `track_spotify_ids`, rien n'est refusé : c'est un choix entre
        deux ID justes, pas le retrait d'un faux. Rend False si l'ID est inconnu."""
        try:
            with self._ecrire() as conn:
                connu = conn.execute(
                    text("SELECT 1 FROM track_spotify_ids WHERE track_id = :t AND spotify_id = :s"),
                    {"t": track_id, "s": spotify_id},
                ).first()
                if connu is None:
                    return False
                self._toucher(conn, track_id)

                def poser(tid: int) -> None:
                    conn.execute(
                        text(
                            "UPDATE tracks SET spotify_id = :s, spotify_page_title = NULL, "
                            "updated_at = :now WHERE id = :tid"
                        ),
                        {"s": spotify_id, "tid": tid, "now": datetime.now()},
                    )

                poser(track_id)
                effacer_chez_les_soeurs(conn, track_id, poser)
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur changer_id_spotify_principal (track_id={track_id}): {e}")
            return False

    def get_track_spotify_ids(self, track_id: int) -> list[TrackSpotifyId]:
        """IDs Spotify connus d'un morceau, le principal d'abord."""
        try:
            with self.engine.connect() as conn:
                rows = (
                    conn.execute(
                        text(
                            "SELECT track_id, spotify_id, source, is_primary, seen_at, "
                            "kind, label, streams, daily_streams, streams_at, variant_track_id "
                            "FROM track_spotify_ids WHERE track_id = :tid"
                        ),
                        {"tid": track_id},
                    )
                    .mappings()
                    .all()
                )
            return self._grouper_spotify_ids(rows).get(track_id, [])
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_track_spotify_ids({track_id}): {e}")
            return []

    def _spotify_ids_by_artist(self, conn, artist_id: int) -> dict[int, list[TrackSpotifyId]]:
        """IDs Spotify de tous les morceaux d'un artiste, en UNE requête (pas de N+1)."""
        rows = (
            conn.execute(
                text(
                    "SELECT s.track_id, s.spotify_id, s.source, s.is_primary, s.seen_at, "
                    "s.kind, s.label, s.streams, s.daily_streams, s.streams_at, "
                    "s.variant_track_id "
                    "FROM track_spotify_ids s JOIN tracks t ON t.id = s.track_id "
                    "WHERE t.artist_id = :aid"
                ),
                {"aid": artist_id},
            )
            .mappings()
            .all()
        )
        return self._grouper_spotify_ids(rows)

    @staticmethod
    def _grouper_spotify_ids(rows) -> dict[int, list[TrackSpotifyId]]:
        """Lignes `track_spotify_ids` → `TrackSpotifyId` groupés par morceau.

        Tri : le principal d'abord (c'est lui que la GUI ouvre par défaut), puis
        par identifiant — un ordre STABLE, pour que le sélecteur de version ne
        danse pas d'une lecture à l'autre.
        """
        par_track: dict[int, list[TrackSpotifyId]] = {}
        for r in rows:
            par_track.setdefault(r["track_id"], []).append(
                TrackSpotifyId(
                    spotify_id=r["spotify_id"],
                    source=r["source"],
                    is_primary=bool(r["is_primary"]),
                    seen_at=r["seen_at"],
                    kind=r["kind"] or "edition",
                    label=r["label"],
                    streams=r["streams"],
                    daily_streams=r["daily_streams"],
                    streams_at=r["streams_at"],
                    variant_track_id=r["variant_track_id"],
                )
            )
        for ids in par_track.values():
            # Le principal, puis les autres éditions, puis les renditions (e28).
            ids.sort(key=lambda s: (not s.is_primary, s.est_rendition, s.spotify_id))
        return par_track
