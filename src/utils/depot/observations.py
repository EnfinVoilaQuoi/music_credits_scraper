"""Les faits : lire, poser, retirer, photographier les observations d'une fiche."""

from datetime import datetime

from sqlalchemy import text, update
from sqlalchemy.exc import SQLAlchemyError

from src.enrichment.observation import Observation
from src.persistence.schema import tracks
from src.utils import photo_fiches
from src.utils.dates import SOURCES_DATEES_PAR_EDITION
from src.utils.logger import get_logger
from src.utils.track_mapper import _clean_duration
from src.utils.track_soeurs import effacer_chez_les_soeurs

logger = get_logger(__name__)


class DepotObservations:
    """Classe mixte de `TrackRepository`. Requiert `self.engine`."""

    # ──────────────────────────────────────────────────────────────────────
    # Observations (phase E5) — provenance scalaire par (track, field, source).
    # Modèle UPSERT (clé unique (track_id, field, source)) : dernière valeur par
    # source, `seen_at` = dernière vue. Écriture/lecture en `text()` brut : la
    # colonne `seen_at` (TIMESTAMP) est stockée/relue VERBATIM comme partout dans
    # le legacy (piège TIMESTAMP double-face, cf. E2) ; `value` stocké TEXT
    # (coercition au retour = mapper, E6). Les deux méthodes acceptent une
    # connexion existante (`conn=`) pour composer la triple écriture E5c dans UNE
    # seule transaction `engine.begin()` (l'invariant du contrôle E4 doit
    # survivre à un crash : observations + colonnes legacy tombent ensemble).
    # ──────────────────────────────────────────────────────────────────────

    def _observations_by_artist(self, conn, artist_id: int) -> dict[int, list[Observation]]:
        """Observations de tous les morceaux d'un artiste, groupées par track_id
        (1 requête, pour la bascule lecture E6). `value`/`seen_at` en brut.

        SANS les LRC bruts (`lyrics_synced`, chantier A lot 4, 2026-10-12) :
        leur verdict est calculé à l'ÉCRITURE (`_rearbitrer_lrc`) et lu en
        colonne — la lecture le recalculait à chaque chargement (3,2 s sur 6,4
        chez Kanye) et montrait un verdict que la colonne, lue par SQL, l'audit
        et le studio, n'avait pas (34 fiches)."""
        rows = (
            conn.execute(
                text(
                    "SELECT o.track_id, o.field, o.value, o.source, o.confidence, o.seen_at "
                    "FROM observations o JOIN tracks t ON t.id = o.track_id "
                    "WHERE t.artist_id = :aid AND o.field != 'lyrics_synced'"
                ),
                {"aid": artist_id},
            )
            .mappings()
            .all()
        )
        by_track: dict[int, list[Observation]] = {}
        for r in rows:
            by_track.setdefault(r["track_id"], []).append(
                Observation(
                    field=r["field"],
                    value=r["value"],
                    source=r["source"],
                    confidence=r["confidence"],
                    seen_at=r["seen_at"],
                )
            )
        return by_track

    def get_observations(self, track_id: int, *, conn=None) -> list[Observation]:
        """Observations persistées d'un morceau (`value`/`seen_at` en brut, non coercés)."""
        if conn is not None:
            return self._get_observations(conn, track_id)
        with self.engine.connect() as conn:
            return self._get_observations(conn, track_id)

    def _get_observations(self, conn, track_id: int) -> list[Observation]:
        rows = (
            conn.execute(
                text(
                    "SELECT field, value, source, confidence, seen_at "
                    "FROM observations WHERE track_id = :tid"
                ),
                {"tid": track_id},
            )
            .mappings()
            .all()
        )
        return [
            Observation(
                field=r["field"],
                value=r["value"],
                source=r["source"],
                confidence=r["confidence"],
                seen_at=r["seen_at"],
            )
            for r in rows
        ]

    def get_artist_observations(self, artist_id: int) -> dict[int, list[Observation]]:
        """Observations brutes de TOUTES les fiches d'un artiste, en une requête —
        `{track_id: [Observation]}`. Sert les détecteurs du panneau « À
        trancher », qui jugent ce que chaque source a dit, pas seulement le
        verdict arbitré."""
        with self.engine.connect() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT o.track_id, o.field, o.value, o.source, o.confidence, o.seen_at "
                        "FROM observations o JOIN tracks t ON t.id = o.track_id "
                        "WHERE t.artist_id = :aid"
                    ),
                    {"aid": artist_id},
                )
                .mappings()
                .all()
            )
        par_fiche: dict[int, list[Observation]] = {}
        for r in rows:
            par_fiche.setdefault(r["track_id"], []).append(
                Observation(
                    field=r["field"],
                    value=r["value"],
                    source=r["source"],
                    confidence=r["confidence"],
                    seen_at=r["seen_at"],
                )
            )
        return par_fiche

    def upsert_observations(self, track_id: int, observations, *, conn=None) -> None:
        """Upsert les observations d'un morceau (clé (field, source)) PUIS
        ré-arbitre les colonnes des champs touchés. No-op si vide.

        Le ré-arbitrage est dans la même transaction (2026-10-11) : les lignes
        créées par `lignes_tiers` et `kworb_decisions` recevaient leurs
        observations sans que leurs colonnes suivent — les deux lignes SDM de
        « Dolce Camara » restaient sans streams malgré 25,9 M d'observation Kworb.
        """
        if not observations:
            return
        if conn is not None:
            self._upsert_et_arbitrer(conn, track_id, observations)
        else:
            # Chantier A : la fiche et ses sœurs recalculées avant le commit.
            with self._ecrire() as conn:
                self._upsert_et_arbitrer(conn, track_id, observations)

    def _upsert_et_arbitrer(self, conn, track_id: int, observations) -> None:
        self._upsert_observations(conn, track_id, observations)
        champs = {o.field for o in observations}
        discographie = champs & set(self.COLONNES_DISCOGRAPHIE)
        if discographie:
            self._ecrire_colonnes_discographie(
                conn,
                track_id,
                self._isrc_sans_remplacer(
                    conn, track_id, self._arbitrer_discographie(conn, track_id, discographie)
                ),
            )
        if "spotify_streams" in champs:
            valeurs = self._arbitrer_streams(conn, track_id)
            if valeurs:
                conn.execute(update(tracks).where(tracks.c.id == track_id).values(**valeurs))

    def delete_observations(self, track_id: int, field: str, *, conn=None, sources=None) -> None:
        """Supprime les observations d'un champ pour un morceau (composable) —
        toutes, ou celles des seules `sources`.

        Sert au « force » d'un scrape (E7d, `force_sync`) : repartir de zéro sur
        `lyrics_synced` — sinon une source disparue laisserait une observation
        stale qui ressusciterait le verdict à la lecture (le mapper réconcilie
        l'union persistée). Symétrique de `upsert_observations`."""
        if conn is not None:
            self._delete_observations(conn, track_id, field, sources)
        else:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
                self._delete_observations(conn, track_id, field, sources)

    def _delete_observations(self, conn, track_id: int, field: str, sources=None) -> None:
        """Le retrait vaut pour TOUTES les lignes de l'enregistrement : laissée
        chez une sœur, l'observation reviendrait par l'union de fin de
        transaction (`_recalculer_touchees`)."""
        self._toucher(conn, track_id)

        def effacer(tid: int) -> None:
            if sources is not None:
                for source in sources:
                    conn.execute(
                        text(
                            "DELETE FROM observations WHERE track_id = :tid AND field = :field "
                            "AND source = :source"
                        ),
                        {"tid": tid, "field": field, "source": source},
                    )
                return
            conn.execute(
                text("DELETE FROM observations WHERE track_id = :tid AND field = :field"),
                {"tid": tid, "field": field},
            )

        effacer(track_id)
        effacer_chez_les_soeurs(conn, track_id, effacer)

    def colonnes_sans_provenance(self, field: str) -> list[tuple[int, str]]:
        """`(track_id, valeur)` des colonnes renseignées qu'AUCUNE observation
        n'explique — le champ doit être arbitrable (`COLONNES_DISCOGRAPHIE`).

        Ces colonnes sont une bombe à retardement depuis que les champs de
        discographie sont arbitrés À L'ÉCRITURE : une source déclare, la colonne
        prend son verdict, puis un retrait (`clear_track_deezer_id`) ré-arbitre
        sur ce qui reste — et s'il ne reste RIEN, la colonne se vide. La valeur
        d'origine, qui n'avait jamais été déclarée, disparaît sans que personne
        l'ait décidé.
        """
        colonne = self.COLONNES_DISCOGRAPHIE.get(field)
        if colonne is None:
            raise ValueError(f"champ non arbitrable : {field!r}")
        try:
            with self.engine.connect() as conn:
                return [
                    (int(r[0]), r[1])
                    for r in conn.execute(
                        text(
                            f"SELECT t.id, t.{colonne} FROM tracks t "  # noqa: S608 - colonne interne
                            f"WHERE t.{colonne} IS NOT NULL AND t.{colonne} != '' "
                            "AND NOT EXISTS (SELECT 1 FROM observations o "
                            "WHERE o.track_id = t.id AND o.field = :field)"
                        ),
                        {"field": field},
                    )
                ]
        except SQLAlchemyError as e:
            logger.error(f"Erreur colonnes_sans_provenance({field}): {e}")
            return []

    def declarer_provenance_legacy(self, field: str, lignes) -> int:
        """Pose une observation `legacy` sur ces colonnes — MÊME règle que le
        backfill de la migration e24, rejouable parce que la base grossit après
        une migration (6 201 morceaux datés créés après e24).

        `legacy` et non la source réelle : on ne SAIT pas qui a écrit la
        colonne, et inventer une source serait pire que d'avouer qu'on l'ignore.
        Le moteur l'écarte dès qu'une source réelle existe, exactement comme il
        faut. N'écrase jamais une observation existante.

        UNE transaction par fiche, par `_ecrire` (2026-11-22, chantier A) : la
        fiche qui reçoit son observation est recalculée avec ses sœurs avant le
        commit, et le verrou d'écriture ne dure que le temps d'une fiche (une
        seule transaction pour tout le lot — 6 201 fiches datées après e24 — le
        tenait d'autant, sans aucun recalcul). Une fiche en erreur n'arrête pas
        les suivantes.
        """
        if field not in self.COLONNES_DISCOGRAPHIE:
            raise ValueError(f"champ non arbitrable : {field!r}")
        lignes = [(tid, v) for tid, v in lignes if v is not None and str(v) != ""]
        if not lignes:
            return 0
        maintenant = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        posees = 0
        for track_id, valeur in lignes:
            try:
                with self._ecrire() as conn:
                    res = conn.execute(
                        text(
                            "INSERT OR IGNORE INTO observations "
                            "(track_id, field, value, source, confidence, seen_at) "
                            "VALUES (:tid, :field, :value, 'legacy', NULL, :now)"
                        ),
                        {
                            "tid": int(track_id),
                            "field": field,
                            "value": str(valeur),
                            "now": maintenant,
                        },
                    )
                    # Compter ce qui est POSÉ, pas ce qui est demandé : rejoué,
                    # le script annonçait N déclarations sans rien écrire.
                    if res.rowcount:
                        self._toucher(conn, int(track_id))
                        posees += int(res.rowcount)
            except SQLAlchemyError as e:
                logger.error(f"Erreur declarer_provenance_legacy({field}, #{track_id}): {e}")
        logger.info(f"🧾 {posees} colonne(s) {field} déclarée(s) `legacy`")
        return posees

    def _upsert_observations(self, conn, track_id: int, observations) -> None:
        if observations:
            self._toucher(conn, track_id)
            self._oublier_audio_d_un_autre_lrc(conn, track_id, observations)
        for obs in observations:
            # `seen_at` verbatim (string) comme le backfill E4 et le stockage
            # legacy ; datetime → format legacy, absent → maintenant.
            seen_at = obs.seen_at or datetime.now()
            if isinstance(seen_at, datetime):
                seen_at = seen_at.strftime("%Y-%m-%d %H:%M:%S")
            valeur = obs.value
            if (
                obs.field == "release_date"
                and obs.source in SOURCES_DATEES_PAR_EDITION
                and valeur is not None
            ):
                valeur = self._valeur_de_date_fusionnee(conn, track_id, obs)
            conn.execute(
                text(
                    "INSERT INTO observations "
                    "(track_id, field, value, source, confidence, seen_at) "
                    "VALUES (:tid, :field, :value, :source, :confidence, :seen_at) "
                    "ON CONFLICT(track_id, field, source) DO UPDATE SET "
                    "value = excluded.value, confidence = excluded.confidence, "
                    "seen_at = excluded.seen_at"
                ),
                {
                    "tid": track_id,
                    "field": obs.field,
                    "value": None if valeur is None else str(valeur),
                    "source": obs.source,
                    "confidence": None if obs.confidence is None else float(obs.confidence),
                    "seen_at": seen_at,
                },
            )

    @staticmethod
    def _oublier_audio_d_un_autre_lrc(conn, track_id: int, observations) -> None:
        """Une source relit un AUTRE LRC sans donner la durée de son audio (ou son
        fournisseur) : ce qu'on gardait décrit l'ancien LRC, et part (la ligne et ses sœurs, sinon
        l'union la rendrait). C'est ce qui rend `lrc_garde.audios_des_lrc`
        indépendant des horloges (2026-11-06). Un LRC relu à l'identique garde
        son audio : même texte, même minutage."""
        from src.utils.lrc_garde import CHAMPS_DU_LRC

        redits = {(o.source, o.field) for o in observations if o.field in CHAMPS_DU_LRC}
        for obs in observations:
            tus = [f for f in CHAMPS_DU_LRC if (obs.source, f) not in redits]
            if obs.field != "lyrics_synced" or not tus:
                continue
            actuel = conn.execute(
                text(
                    "SELECT value FROM observations WHERE track_id = :t "
                    "AND field = 'lyrics_synced' AND source = :s"
                ),
                {"t": track_id, "s": obs.source},
            ).scalar()
            if actuel is None or actuel == obs.value:
                continue

            def oublier(tid: int, source: str = obs.source, champs=tuple(tus)) -> None:
                for champ in champs:
                    conn.execute(
                        text(
                            "DELETE FROM observations WHERE track_id = :t "
                            "AND field = :f AND source = :s"
                        ),
                        {"t": tid, "f": champ, "s": source},
                    )

            oublier(track_id)
            effacer_chez_les_soeurs(conn, track_id, oublier)

    def record_discography_observations(self, track_id: int, observations) -> dict:
        """Verse ce qu'UNE source a vu (duration / release_date / isrc) PUIS
        arbitre les colonnes touchées — une seule transaction, même contrat que
        `record_spotify_streams`. Rend les colonnes écrites. Pour une fiche que
        l'appelant ne veut PAS resauver (un `save_track` referait `DELETE FROM
        credits`)."""
        observations = [o for o in observations if o.field in self.COLONNES_DISCOGRAPHIE]
        if not observations:
            return {}
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._upsert_observations(conn, track_id, observations)
                valeurs = self._isrc_sans_remplacer(
                    conn,
                    track_id,
                    self._arbitrer_discographie(conn, track_id, {o.field for o in observations}),
                )
                self._ecrire_colonnes_discographie(conn, track_id, valeurs)
            return valeurs
        except SQLAlchemyError as e:
            logger.error(f"Erreur record_discography_observations (track_id={track_id}): {e}")
            return {}

    def forget_discography_observation(self, track_id: int, field: str, source: str, value) -> bool:
        """Retire l'observation `(field, source)` SI elle porte cette valeur, puis
        ré-arbitre la colonne (rien ne reste ⇒ NULL, comme `clear_track_deezer_id`).

        Pendant de `record_discography_observations` pour une valeur dont on peut
        MONTRER l'origine : `ecarts_deezer.delier` défait le lien d'une piste
        Deezer qui n'est pas l'id de la fiche, et sa durée — écrite au lien, et
        gagnante de l'arbitrage — restait en colonne après le délien (2026-09-24).
        Une valeur différente vient d'une autre écriture de la même source : on
        n'y touche pas.
        """
        colonne = self.COLONNES_DISCOGRAPHIE.get(field)
        if colonne is None:
            raise ValueError(f"champ non arbitrable : {field!r}")
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
                actuelle = conn.execute(
                    text(
                        "SELECT value FROM observations "
                        "WHERE track_id = :tid AND field = :field AND source = :src"
                    ),
                    {"tid": track_id, "field": field, "src": source},
                ).scalar()
                if actuelle is None or str(actuelle) != str(value):
                    return False

                # Chez les sœurs aussi, et seulement si elles portent la MÊME
                # valeur : sinon l'union de fin de transaction la rendrait.
                def oublier(tid: int) -> None:
                    if not conn.execute(
                        text(
                            "DELETE FROM observations WHERE track_id = :tid AND field = :field "
                            "AND source = :src AND CAST(value AS TEXT) = :val"
                        ),
                        {"tid": tid, "field": field, "src": source, "val": str(value)},
                    ).rowcount:
                        return
                    self._ecrire_colonnes_discographie(
                        conn, tid, self._arbitrer_discographie(conn, tid, {field})
                    )

                oublier(track_id)
                effacer_chez_les_soeurs(conn, track_id, oublier)
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur forget_discography_observation({track_id}, {field}): {e}")
            return False

    def record_duration_observation(
        self, track_id: int, seconds: int, source: str, seen_at=None
    ) -> bool:
        """Sucre mono-champ pour les producteurs qui ne tiennent pas l'objet
        (YTM depuis les paroles, spotify_web depuis le run streams)."""
        secondes = _clean_duration(seconds)
        if secondes is None:
            return False
        valeurs = self.record_discography_observations(
            track_id, [Observation("duration", secondes, source, seen_at=seen_at)]
        )
        return "duration" in valeurs

    def photographier_fiches(self, track_ids, ids: list[int] | None = None) -> tuple[list, dict]:
        """`(fiches vues, photo)` de ces fiches et de leurs sœurs
        (`photo_fiches`). `ids` : reprendre exactement les mêmes. Lecture."""
        with self.engine.connect() as conn:
            ids = photo_fiches.avec_les_soeurs(conn, track_ids) if ids is None else ids
            return ids, photo_fiches.photographier(conn, ids)

    def reposer_photo(self, diff: dict) -> bool:
        """Remet à l'envers la différence d'un geste qu'on RÉTABLIT, puis
        recalcule ses fiches (`_ecrire`). Ce qui a bougé depuis reste."""
        with self._ecrire() as conn:
            photo_fiches.reposer(conn, diff)
            self._toucher(conn, *photo_fiches.fiches_de(diff))
        return True

    def restaurer_observations(self, lignes: list[dict]) -> int:
        """Réinsère des observations retirées par une correction qu'on RÉTABLIT.
        Une observation plus récente de la même (fiche, champ, source) l'emporte :
        la source a reparlé depuis, on ne la contredit pas. Rend le nombre
        réinséré. Chantier A : chaque fiche concernée (et ses sœurs) est
        recalculée en fin de transaction — durée, streams, LRC… — au lieu des
        seuls champs de discographie (une mesure de streams rétablie laissait la
        colonne sur le verdict d'avant)."""
        from src.enrichment.reconcile import DISCOGRAPHY_PRIORITIES

        n = 0
        try:
            with self._ecrire() as conn:
                a_arbitrer: dict[int, set] = {}
                for o in lignes:
                    self._toucher(conn, o["track_id"])
                    if o.get("field") in DISCOGRAPHY_PRIORITIES:
                        a_arbitrer.setdefault(o["track_id"], set()).add(o["field"])
                    n += conn.execute(
                        text(
                            "INSERT OR IGNORE INTO observations "
                            "(track_id, field, value, source, confidence, seen_at) "
                            "VALUES (:track_id, :field, :value, :source, :confidence, :seen_at)"
                        ),
                        {
                            k: o.get(k)
                            for k in (
                                "track_id",
                                "field",
                                "value",
                                "source",
                                "confidence",
                                "seen_at",
                            )
                        },
                    ).rowcount
                for tid, champs in a_arbitrer.items():
                    self._ecrire_colonnes_discographie(
                        conn, tid, self._arbitrer_discographie(conn, tid, sorted(champs))
                    )
            return n
        except SQLAlchemyError as e:
            logger.error(f"Erreur restaurer_observations: {e}")
            return 0
