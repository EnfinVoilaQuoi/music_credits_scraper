"""Le noyau : `_ecrire` recalcule, avant le commit, les colonnes DÉRIVÉES de chaque
fiche touchée, de ses sœurs et des porteurs de ses vidéos.
"""

import json
from contextlib import contextmanager
from datetime import datetime

from sqlalchemy import bindparam, select, text, update
from sqlalchemy.exc import SQLAlchemyError

from src.models import Track
from src.persistence.schema import tracks
from src.utils import morceaux_caches
from src.utils.journal_fusions import JournalDeFusion
from src.utils.logger import get_logger
from src.utils.lyrics_sync import en_ordre
from src.utils.observation import Observation
from src.utils.paroles_genius import a_des_paroles
from src.utils.reconcile import (
    DISCOGRAPHY_PRIORITIES,
    _reconcile_lyrics_synced,
    resolve_by_priority,
    resoudre_date_de_sortie,
    resoudre_duree,
)
from src.utils.track_mapper import _clean_duration
from src.utils.track_soeurs import (
    SQL_MEME_ENREGISTREMENT_SANS_PAGE,
    aligner_dates_des_streams,
    aligner_lien_youtube_des_soeurs,
    ids_soeurs,
    synchroniser_soeurs,
    unir_editions,
    unir_observations,
    unir_videos,
)

logger = get_logger(__name__)

#: La source dont un morceau caché prend sa part, dans l'ordre du verdict.
_SOURCES_DE_LA_PART = ("lrclib", "ytmusic", "deezer_paroles", "musixmatch")


class DepotVerdicts:
    """Classe mixte de `TrackRepository`. Requiert `self.engine`."""

    # ── Champs de discographie : « déclarer + arbitrer » (lot 0, 2026-09-22) ──

    #: Colonne `tracks` de chaque champ arbitré par `DISCOGRAPHY_PRIORITIES`.
    COLONNES_DISCOGRAPHIE = {"duration": "duration", "release_date": "release_date", "isrc": "isrc"}

    @staticmethod
    def _dates_refusees(conn, track_id: int) -> set[str]:
        """Les dates de sortie refusées à la main pour l'enregistrement (refus
        `date`, `corrections_fiches.memoriser_date_refusee`) : une saisie
        fausse de Genius (« Suicide (dont wanna die anymore) » daté de 1861,
        2026-11-14) que chaque relecture de la page reposerait. Une règle de
        VERDICT : la date reste observée, la colonne ne la retient pas."""
        from src.utils.corrections_fiches import designe

        fiche = conn.execute(
            text(
                "SELECT t.genius_id, t.title, t.album, a.name FROM tracks t "
                "JOIN artists a ON a.id = t.artist_id WHERE t.id = :id"
            ),
            {"id": track_id},
        ).first()
        if fiche is None:
            return set()
        lignes = conn.execute(
            text(
                "SELECT genius_id, artiste, titre, album, valeur FROM refus "
                "WHERE nature = 'date' AND (genius_id = :g OR artiste = :a)"
            ),
            {"g": fiche.genius_id, "a": fiche.name},
        ).all()
        refusees = set()
        for r in lignes:
            if r.genius_id is not None:
                if fiche.genius_id is not None and int(r.genius_id) == int(fiche.genius_id):
                    refusees.add(r.valeur)
            elif r.artiste == fiche.name and designe(
                {"titre": r.titre, "album": r.album},
                genius_id=fiche.genius_id,
                titre=fiche.title,
                album=fiche.album,
            ):
                refusees.add(r.valeur)
        return refusees

    def _arbitrer_discographie(self, conn, track_id: int, fields) -> dict:
        """`{colonne: valeur}` d'après TOUTES les observations du morceau, pour
        les champs demandés (⊂ `DISCOGRAPHY_PRIORITIES`).

        Calque de `_arbitrer_streams` : la colonne n'est jamais écrite par une
        source, elle est le VERDICT de `resolve_by_priority` sur l'union. Un
        champ sans plus aucune observation rend `None` — la colonne se vide, ce
        qui est le cas voulu après une purge (un ID retiré emporte ses
        conséquences, il ne les laisse pas en place sans preuve).
        """
        from src.utils.dates import completer as _completer

        observations = self._get_observations(conn, track_id)
        from src.utils.concordance_paroles import paroles_de_reference

        fiche = conn.execute(
            text(
                "SELECT title, lyrics, lyrics_source, artist_id, relationships "
                "FROM tracks WHERE id = :id"
            ),
            {"id": track_id},
        ).first()
        titre = fiche.title if fiche is not None else None
        paroles = paroles_de_reference(fiche.lyrics, fiche.lyrics_source) if fiche else None
        valeurs: dict = {}
        for field in fields:
            colonne = self.COLONNES_DISCOGRAPHIE.get(field)
            ordre = DISCOGRAPHY_PRIORITIES.get(field)
            if colonne is None or ordre is None:
                continue
            obs_du_champ = [o for o in observations if o.field == field]
            # `release_date` a sa propre stratégie (la précision avant l'ordre),
            # et c'est la MÊME fonction que celle de `reconcile()` : en brancher
            # une seule des deux ferait dépendre le verdict du flux qui écrit.
            if field == "release_date":
                refusees = self._dates_refusees(conn, track_id)
                if refusees:
                    obs_du_champ = [o for o in obs_du_champ if str(o.value) not in refusees]
                verdict = resoudre_date_de_sortie(obs_du_champ, ordre)
            elif field == "duration":
                verdict = resoudre_duree(
                    obs_du_champ,
                    ordre,
                    titre,
                    paroles,
                    editions=self._durees_editions(conn, track_id),
                    lrc_obs=[
                        o for o in observations if o.field in ("lyrics_synced", "lrc_duree_audio")
                    ],
                    voisines=lambda: self._durees_des_titres_parents(
                        conn, track_id, fiche.artist_id, titre
                    ),
                    fichier_commun=fiche is not None
                    and f'"{morceaux_caches.TYPE}"' in (fiche.relationships or ""),
                )
            else:
                verdict = resolve_by_priority(obs_du_champ, field, ordre)
            if verdict is None:
                valeurs[colonne] = None
            elif field == "duration":
                valeurs[colonne] = _clean_duration(verdict.value)
            elif field == "release_date":
                # La COLONNE reste une date COMPLÈTE : la GUI, le tri,
                # `albums_grouping`, `artist_loader` (`[:4]`) et la Timeline du
                # dépôt privé la lisent ainsi. La précision ne vit que dans
                # l'observation.
                valeurs[colonne] = _completer(verdict.value) or (
                    str(verdict.value) if verdict.value is not None else None
                )
            else:
                valeurs[colonne] = str(verdict.value) if verdict.value is not None else None
        return valeurs

    @staticmethod
    def _durees_editions(conn, track_id: int) -> tuple[int, ...]:
        """Durées des éditions connues de la fiche (`track_editions`) : elles expliquent
        un témoin au lieu d'accuser Deezer (`reconcile._sans_deezer_seul`)."""
        return tuple(
            int(d)
            for (d,) in conn.execute(
                text(
                    "SELECT duration FROM track_editions WHERE track_id = :t "
                    "AND duration IS NOT NULL"
                ),
                {"t": track_id},
            )
        )

    @staticmethod
    def _durees_des_titres_parents(conn, track_id: int, artist_id, titre) -> list[int]:
        """Durées des AUTRES fiches dont le titre contient tous les mots de
        celui-ci (« out for the night, pt. 2 » pour « out for the night »),
        lignes sœurs exclues : la garde de DT1 (`reconcile.
        _video_dementie_par_le_lrc`). Lu seulement quand la règle allait jouer.
        Chez TOUS les artistes de l'enregistrement (2026-11-06) : le verdict d'une
        durée ne dépend pas de l'artiste sous lequel on regarde la ligne."""
        import re
        import unicodedata

        def mots(t):
            t = unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode()
            return set(re.findall(r"[a-z0-9]+", t.casefold()))

        les_miens = mots(titre)
        if not les_miens or artist_id is None:
            return []
        lignes = conn.execute(
            text(
                "SELECT t.title, t.duration FROM tracks t WHERE (t.artist_id = :a OR t.artist_id "
                "IN (SELECT artist_id FROM tracks WHERE genius_id = "
                "(SELECT genius_id FROM tracks WHERE id = :id))) "
                "AND t.id != :id AND t.duration IS NOT NULL AND (t.genius_id IS NULL "
                "OR t.genius_id IS NOT (SELECT genius_id FROM tracks WHERE id = :id))"
            ),
            {"a": artist_id, "id": track_id},
        )
        return [int(d) for t, d in lignes if les_miens <= mots(t)]

    def rearbitrer_duree_et_date(self, track_id: int) -> bool:
        """Écrivain PUBLIC de `_rearbitrer_duree_et_date` — réparation des
        colonnes restées en retard sur leurs observations (CORRECTIFS 2.2).
        Par `_ecrire` (2026-10-29) : la fiche ET ses sœurs sont recalculées en
        entier (observations unies d'abord), plus seulement la durée et la date
        de la seule ligne — une réparation qui laissait la sœur en retard."""
        try:
            with self._ecrire() as conn:
                self._toucher(conn, track_id)
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur rearbitrer_duree_et_date({track_id}): {e}")
            return False

    def _rearbitrer_duree_et_date(self, conn, track_id: int) -> None:
        """Ré-arbitre `duration` et `release_date` d'une ligne dont les
        observations ont bougé (fusion, propagation aux sœurs). Seulement les
        champs qui ONT une observation : sans elle, l'arbitrage viderait une
        colonne qu'aucune provenance n'explique. L'ISRC, colonne d'identité,
        se REMPLIT seulement (`_isrc_sans_remplacer`) : sans lui, un ISRC reçu
        d'une sœur restait en observation sans jamais atteindre la colonne."""
        champs = [
            f
            for f in ("duration", "release_date", "isrc")
            if conn.execute(
                text("SELECT 1 FROM observations WHERE track_id = :t AND field = :f"),
                {"t": track_id, "f": f},
            ).first()
        ]
        if champs:
            self._ecrire_colonnes_discographie(
                conn,
                track_id,
                self._isrc_sans_remplacer(
                    conn, track_id, self._arbitrer_discographie(conn, track_id, champs)
                ),
            )

    def _ecrire_colonnes_discographie(self, conn, track_id: int, valeurs: dict) -> None:
        """UPDATE en `text()` NON typé : `release_date` est un TIMESTAMP qui
        refuse une chaîne en écriture typée (piège double-face, CLAUDE.md)."""
        if not valeurs:
            return
        sets = ", ".join(f"{col} = :{col}" for col in valeurs)
        # Un recalcul au même verdict n'est pas une mise à jour de la fiche.
        differe = " OR ".join(f"{col} IS NOT :{col}" for col in valeurs)
        conn.execute(
            text(f"UPDATE tracks SET {sets}, updated_at = :now WHERE id = :tid AND ({differe})"),
            {**valeurs, "now": datetime.now(), "tid": track_id},
        )

    @staticmethod
    def _isrc_sans_remplacer(conn, track_id: int, valeurs: dict) -> dict:
        """L'ISRC est une colonne d'IDENTITÉ : un verdict la REMPLIT, ne la
        remplace ni ne la vide jamais (décision utilisateur 2026-10-11). Deux
        règles cohabitaient — remplissage seul dans `save_track` et
        `fill_track_identities`, remplacement ici — et 80 colonnes restaient
        vides malgré une observation. Les retraits explicites
        (`clear_track_isrc`, `clear_track_deezer_id`) gardent leur geste."""
        if "isrc" not in valeurs:
            return valeurs
        actuel = conn.execute(
            text("SELECT isrc FROM tracks WHERE id = :t"), {"t": track_id}
        ).scalar()
        if actuel in (None, "") and valeurs["isrc"]:
            return valeurs
        return {k: v for k, v in valeurs.items() if k != "isrc"}

    #: Colonnes qu'un recalcul peut changer — celles qu'il compare avant/après.
    COLONNES_REMATERIALISEES = (
        "duration",
        "release_date",
        "isrc",
        "spotify_streams",
        "ytm_streams",
        "ytm_streams_updated",
        "has_lyrics",
        "lyrics_synced",
        "lyrics_synced_source",
    )

    def _duree_confirmee(self, conn, track_id: int, duree) -> int | None:
        """La durée de la fiche si deux catalogues indépendants la donnent
        (`lrc_garde.duree_confirmee`, la règle de la garde du résolveur)."""
        from types import SimpleNamespace

        from src.utils.lrc_garde import duree_confirmee

        observees = {
            r[0]: _clean_duration(r[1])
            for r in conn.execute(
                text(
                    "SELECT source, value FROM observations "
                    "WHERE track_id = :t AND field = 'duration'"
                ),
                {"t": track_id},
            )
        }
        return duree_confirmee(
            SimpleNamespace(duration=_clean_duration(duree), durations_observees=observees)
        )

    @staticmethod
    def _separer_paroles_cachees(conn, track_id: int) -> None:
        """Retire des paroles d'un principal le texte de son morceau caché
        (`morceaux_caches`, décision utilisateur 2026-12-28). Au recalcul et non à la
        pose : la page Genius porte les deux textes, chaque relecture les rendrait."""
        ligne = conn.execute(
            text(
                "SELECT lyrics, relationships FROM tracks WHERE id = :t AND lyrics IS NOT NULL "
                "AND relationships LIKE :motif"
            ),
            {"t": track_id, "motif": f'%"{morceaux_caches.TYPE}"%'},
        ).first()
        if ligne is None:
            return
        principal, cache = morceaux_caches.separer_paroles(
            ligne.lyrics, morceaux_caches.coupures(json.loads(ligne.relationships))
        )
        if cache is not None:
            conn.execute(
                text("UPDATE tracks SET lyrics = :p WHERE id = :t"),
                {"p": principal, "t": track_id},
            )

    def _rearbitrer_lrc(self, conn, track_id: int) -> None:
        """Le verdict LRC (`reconcile._reconcile_lyrics_synced` — la MÊME
        fonction que la lecture appliquait : départage par la durée, démenti
        par les paroles Genius, rien pour un instrumental constaté) écrit en
        colonne (chantier A, lot 4). Sans observation, ou si le moteur ne
        conclut pas, la colonne reste."""
        from src.utils.concordance_paroles import paroles_de_reference
        from src.utils.lrc_garde import (
            CHAMP_DUREE_AUDIO,
            CHAMP_FOURNISSEUR,
            audios_des_lrc,
            fournisseurs_des_lrc,
        )

        lues = [
            Observation(r[0], r[2], r[1], seen_at=r[3])
            for r in conn.execute(
                text(
                    "SELECT field, source, value, seen_at FROM observations "
                    "WHERE track_id = :t AND field IN ('lyrics_synced', 'duration', :audio, :f)"
                ),
                {"t": track_id, "audio": CHAMP_DUREE_AUDIO, "f": CHAMP_FOURNISSEUR},
            )
        ]
        obs = [o for o in lues if o.field == "lyrics_synced"]
        if not obs:
            return
        ligne = (
            conn.execute(
                text(
                    "SELECT title, lyrics, lyrics_source, duration, instrumental, lyrics_synced, "
                    "lyrics_synced_source, lyrics_synced_confidence FROM tracks WHERE id = :t"
                ),
                {"t": track_id},
            )
            .mappings()
            .first()
        )
        if ligne is None:
            return
        audios = audios_des_lrc(lues)
        obs = self._separer_lrc_caches(conn, track_id, obs, audios, lues)
        res = _reconcile_lyrics_synced(
            obs,
            _clean_duration(ligne["duration"]),
            paroles_de_reference(ligne["lyrics"], ligne["lyrics_source"]),
            bool(ligne["instrumental"]),
            duree_confirmee=self._duree_confirmee(conn, track_id, ligne["duration"]),
            titre=ligne["title"],
            audios=audios,
            fournisseurs=fournisseurs_des_lrc(lues),
            catalogues={o.source: o.value for o in lues if o.field == "duration"},
        )
        if res is None:
            return
        conf = int(res.confidence) if res.confidence is not None else None
        actuel = (
            ligne["lyrics_synced"],
            ligne["lyrics_synced_source"],
            ligne["lyrics_synced_confidence"],
        )
        if (res.value, res.source, conf) == actuel:
            return
        conn.execute(
            text(
                "UPDATE tracks SET lyrics_synced = :v, lyrics_synced_source = :s, "
                "lyrics_synced_confidence = :c WHERE id = :t"
            ),
            {"v": res.value, "s": res.source, "c": conf, "t": track_id},
        )

    def _separer_lrc_caches(self, conn, track_id: int, obs: list, audios: dict, lues: list):
        """Les LRC d'un principal, sans la part de ses morceaux cachés ; chaque caché
        reçoit la sienne (`morceaux_caches.decouper_lrc`, 2026-12-29 : « Taga », 190 s,
        gardait un LRC de 304 s ; « Quidam » n'en avait plus aucun). Les observations
        restent entières, seul le verdict lit la coupe. `audios` perd ceux des LRC
        coupés : ils décrivent le fichier commun."""
        brutes = conn.execute(
            text("SELECT relationships FROM tracks WHERE id = :t AND relationships LIKE :motif"),
            {"t": track_id, "motif": f'%"{morceaux_caches.TYPE}"%'},
        ).scalar()
        if not brutes:
            return obs
        durees = [_clean_duration(o.value) for o in lues if o.field == "duration"]
        durees += audios.values()
        # Le dernier du fichier d'abord : le précédent se cherche dans ce qui reste.
        for relation in reversed(json.loads(brutes)):
            if not isinstance(relation, dict) or relation.get("type") != morceaux_caches.TYPE:
                continue
            caches = self._fiches_du_cache(conn, track_id, relation)
            paroles = next((c.lyrics for c in caches if c.lyrics), None)
            duree = next((d for c in caches if (d := _clean_duration(c.duration))), None)
            parts = {}
            for i, o in enumerate(obs):
                coupe = morceaux_caches.decouper_lrc(en_ordre(o.value), paroles, durees, duree)
                if coupe is not None:
                    obs[i] = Observation(o.field, coupe[0], o.source, o.confidence, o.seen_at)
                    parts[o.source] = coupe[1]
                    audios.pop(o.source, None)
            if parts:
                source = next((s for s in _SOURCES_DE_LA_PART if s in parts), min(parts))
                for c in caches:
                    self._donner_sa_part(conn, c.id, parts[source])
        return obs

    @staticmethod
    def _fiches_du_cache(conn, track_id: int, relation: dict) -> list:
        """Les fiches (sœurs comprises) du morceau caché d'une relation : par sa page,
        sinon par son titre chez l'artiste du principal ou de ses lignes sœurs."""
        colonnes = "SELECT id, lyrics, duration FROM tracks"
        if relation.get("url"):
            return conn.execute(
                text(f"{colonnes} WHERE genius_url = :u ORDER BY id"), {"u": relation["url"]}
            ).all()
        gid = conn.execute(
            text("SELECT genius_id FROM tracks WHERE id = :t"), {"t": track_id}
        ).scalar()
        lignes = [track_id, *ids_soeurs(conn, track_id, gid)[0]]
        return conn.execute(
            text(
                f"{colonnes} WHERE title = :titre AND id NOT IN :ids AND artist_id IN "
                "(SELECT artist_id FROM tracks WHERE id IN :ids) ORDER BY id"
            ).bindparams(bindparam("ids", expanding=True)),
            {"titre": relation.get("title"), "ids": lignes},
        ).all()

    def _donner_sa_part(self, conn, cache_id: int, lrc: str) -> None:
        """Pose la part du morceau caché en observation, et recalcule son LRC."""
        cle = {"t": cache_id, "s": morceaux_caches.SOURCE_LRC}
        en_base = conn.execute(
            text(
                "SELECT value FROM observations "
                "WHERE track_id = :t AND field = 'lyrics_synced' AND source = :s"
            ),
            cle,
        ).scalar()
        if en_base != lrc:
            conn.execute(
                text(
                    "INSERT INTO observations (track_id, field, value, source, seen_at) "
                    "VALUES (:t, 'lyrics_synced', :v, :s, :now) "
                    "ON CONFLICT(track_id, field, source) "
                    "DO UPDATE SET value = excluded.value, seen_at = excluded.seen_at"
                ),
                {**cle, "v": lrc, "now": datetime.now()},
            )
        self._rearbitrer_lrc(conn, cache_id)

    # ── Chantier A : recalcul en fin de transaction ─────────────────────────────
    #: Clé de `Connection.info` : les fiches dont un FAIT a bougé dans la
    #: transaction en cours (observations, vidéos…). ⚠️ `info` vit sur la
    #: connexion PHYSIQUE, que le pool réutilise : `_ecrire` la vide toujours.
    _A_RECALCULER = "fiches_a_recalculer"

    @contextmanager
    def _ecrire(self, journal: JournalDeFusion | None = None):
        """La transaction d'un écrivain converti au chantier A. Les primitives
        qui déplacent des faits notent la fiche (`_toucher`) ; avant le commit,
        chaque fiche notée ET ses sœurs passent par `_rematerialiser_fiche` —
        l'écrivain n'a plus à se souvenir de recalculer (la famille de bugs n°1
        de l'audit du 2026-10-11). Sans `_ecrire`, `_toucher` ne fait rien : la
        bascule se fait un écrivain à la fois."""
        with self.engine.begin() as conn:
            conn.info[self._A_RECALCULER] = set()
            try:
                yield conn
                self._recalculer_touchees(conn)
                if journal is not None:
                    journal.clore(conn.connection.driver_connection)
            finally:
                conn.info.pop(self._A_RECALCULER, None)

    @staticmethod
    def _porteurs_des_videos(conn, track_id: int, video_ids) -> list[int]:
        """Les AUTRES fiches du même artiste qui portent l'une de ces vidéos."""
        video_ids = [v for v in video_ids if v]
        if not video_ids:
            return []
        vids = bindparam("vids", expanding=True)
        return [
            r[0]
            for r in conn.execute(
                text(
                    "SELECT DISTINCT v.track_id FROM track_videos v "
                    "JOIN tracks t ON t.id = v.track_id "
                    "WHERE v.video_id IN :vids AND v.track_id != :tid "
                    "AND t.artist_id = (SELECT artist_id FROM tracks WHERE id = :tid)"
                ).bindparams(vids),
                {"vids": video_ids, "tid": track_id},
            )
        ]

    @classmethod
    def _toucher(cls, conn, *track_ids) -> None:
        touchees = conn.info.get(cls._A_RECALCULER)
        if touchees is not None:
            touchees.update(t for t in track_ids if t is not None)

    def _recalculer_touchees(self, conn) -> None:
        touchees = conn.info.get(self._A_RECALCULER) or set()
        a_faire = set(touchees)
        for tid in touchees:
            gid = conn.execute(
                text("SELECT genius_id FROM tracks WHERE id = :t"), {"t": tid}
            ).scalar()
            jumelles = ids_soeurs(conn, tid, gid)[0]
            # Les observations de l'ENREGISTREMENT d'abord : un écrivain
            # qui n'en pose que sur SA ligne laissait la sœur recalculer
            # sans elles (« Outro » : 167 s chez Josman, 421 s chez Népal,
            # 2026-10-29). Les retraits, eux, passent par
            # `effacer_chez_les_soeurs` — garde : `test_retraits_d_observations`.
            if jumelles:
                unir_observations(conn, [tid, *jumelles], sans_page=not gid)
                # Les ÉDITIONS aussi : leur durée entre dans le verdict de
                # la durée (« Make Her Say » notée chez Kid Cudi, pas chez
                # Kanye, 2026-10-29).
                if gid:
                    unir_editions(conn, [tid, *jumelles])
                # Les VIDÉOS et leur relevé : elles décrivent l'enregistrement
                # (« Mr No » chez Caballero, pas chez JeanJass, 2026-11-06).
                # Le partage et le jugement des vues restent par ligne.
                unir_videos(conn, [tid, *jumelles])
                # Le lien YouTube principal et sa NATURE : un relevé des
                # vues ne la posait que sur SA ligne (« In Common (Remix) »,
                # « audio » chez Kanye, « unknown » chez Travis, 2026-10-30).
                aligner_lien_youtube_des_soeurs(conn, tid)
            a_faire.update(jumelles)
        # Les AUTRES porteurs de leurs vidéos (même artiste) : une vidéo reçue
        # par l'union des sœurs peut devenir partagée avec une fiche hors de la
        # famille, dont le total change sans qu'elle ait été touchée
        # (2026-10-12 : « Father Stretch My Hands, Pt. 1 », « Moon »).
        for tid in list(a_faire):
            videos = [
                r[0]
                for r in conn.execute(
                    text("SELECT video_id FROM track_videos WHERE track_id = :t"), {"t": tid}
                )
            ]
            a_faire.update(self._porteurs_des_videos(conn, tid, videos))
        touchees.clear()
        for tid in sorted(a_faire):
            self._rematerialiser_fiche(conn, tid)

    def _rematerialiser_fiche(self, conn, track_id: int) -> None:
        """Recalcule les colonnes DÉRIVÉES d'une fiche depuis ce qui les fonde :
        durée et date depuis leurs observations, ISRC (remplir seulement),
        streams Spotify (verdict), total YouTube Music (vidéos propres
        mesurées), `has_lyrics` (paroles), `is_primary` (colonne Spotify).
        Amorce du chantier A de l'audit du 2026-10-11 : UN point de calcul,
        que les écrivains pourront appeler au lieu de chacun son recalcul."""
        self._separer_paroles_cachees(conn, track_id)
        self._rearbitrer_duree_et_date(conn, track_id)
        self._ecrire_colonnes_discographie(
            conn,
            track_id,
            self._isrc_sans_remplacer(
                conn, track_id, self._arbitrer_discographie(conn, track_id, {"isrc"})
            ),
        )
        valeurs = self._arbitrer_streams(conn, track_id)
        if valeurs:
            conn.execute(update(tracks).where(tracks.c.id == track_id).values(**valeurs))
        # Toujours : les compteurs du run sont des faits (`record_ytm_compteurs`),
        # un total qu'aucun fait n'explique n'a plus à être épargné (2026-10-20 :
        # Diam's « A quand mon heure ? » gardait les vues d'une vidéo refusée).
        self._recalculer_vues_ytm(conn, track_id)
        # Un texte, et un vrai : « TBD » ou « . » ne font pas des paroles (2026-11-06).
        paroles = conn.execute(
            select(tracks.c.lyrics, tracks.c.title).where(tracks.c.id == track_id)
        ).first()
        if paroles is not None:
            conn.execute(
                update(tracks)
                .where(tracks.c.id == track_id)
                .values(has_lyrics=a_des_paroles(paroles.lyrics, paroles.title))
            )
        # Après la durée et les paroles : le verdict LRC en dépend.
        self._rearbitrer_lrc(conn, track_id)
        # L'ID PRINCIPAL a toujours sa ligne : `is_primary` matérialise la
        # colonne, il ne peut pas la matérialiser sans ligne. Un producteur qui
        # pose la colonne sans `record_pending` la laissait seule (2026-10-30 :
        # 88 fiches d'A2H, ID posés par SongBPM le 2026-09-08 avant
        # `_spotify_ids_pending`). Provenance inconnue ici : NULL (« non
        # tracée ») ; `record_track_spotify_ids`, appelé ensuite, la complète.
        conn.execute(
            text(
                "INSERT INTO track_spotify_ids "
                "(track_id, spotify_id, source, is_primary, seen_at, kind) "
                "SELECT t.id, t.spotify_id, NULL, 1, :now, 'edition' FROM tracks t "
                "WHERE t.id = :t AND t.spotify_id IS NOT NULL AND t.spotify_id <> '' "
                "AND NOT EXISTS (SELECT 1 FROM track_spotify_ids s "
                "WHERE s.track_id = t.id AND s.spotify_id = t.spotify_id)"
            ),
            {"t": track_id, "now": datetime.now()},
        )
        conn.execute(
            text(
                "UPDATE track_spotify_ids SET is_primary = "
                "(spotify_id = (SELECT t.spotify_id FROM tracks t WHERE t.id = track_id)) "
                "WHERE track_id = :t"
            ),
            {"t": track_id},
        )
        # La part samples/interpolations de `relationships` suit `track_samples`
        # (flip 2b) ; le reste de `relationships` (reprise, remix…) est laissé tel quel.
        self._materialiser_samples_en_base(conn, track_id)

    #: Colonnes d'IDENTITÉ d'un enregistrement partagées par les sœurs : leur
    #: divergence ne se corrige jamais seule (aucune n'est « la plus récente »),
    #: elle se SIGNALE au panneau « À trancher » (décision 2026-10-12).
    IDENTITES_DES_SOEURS = (
        "spotify_id",
        "deezer_id",
        "apple_music_id",
        "discogs_id",
        "youtube_url",
        "unreleased",
    )

    def divergences_identite_soeurs(self, artist_id: int) -> list[dict]:
        """Pour les fiches de l'artiste qui ont des lignes sœurs, les colonnes
        d'identité où la famille porte PLUSIEURS valeurs renseignées. Rend
        `[{"track_id", "titre", "colonne", "valeurs": {artiste: valeur}}]`.
        Lecture seule."""
        colonnes = ", ".join(f"t.{c}" for c in self.IDENTITES_DES_SOEURS)
        with self.engine.connect() as conn:
            lignes = (
                conn.execute(
                    text(
                        f"SELECT t.id, t.title, t.genius_id, t.artist_id, a.name AS artiste, "
                        f"{colonnes} FROM tracks t JOIN artists a ON a.id = t.artist_id "
                        "WHERE t.genius_id IN (SELECT genius_id FROM tracks WHERE artist_id = :aid "
                        "AND genius_id IS NOT NULL) AND t.genius_id IN (SELECT genius_id FROM "
                        "tracks WHERE genius_id IS NOT NULL GROUP BY genius_id "
                        "HAVING COUNT(DISTINCT artist_id) > 1)"
                    ),
                    {"aid": artist_id},
                )
                .mappings()
                .all()
            )
        familles: dict[int, list] = {}
        for r in lignes:
            familles.setdefault(r["genius_id"], []).append(r)
        divergences = []
        for membres in familles.values():
            sienne = next((r for r in membres if r["artist_id"] == artist_id), None)
            if sienne is None:
                continue
            for col in self.IDENTITES_DES_SOEURS:
                valeurs = {r["artiste"]: r[col] for r in membres if r[col] not in (None, "")}
                if len({str(v) for v in valeurs.values()}) > 1:
                    divergences.append(
                        {
                            "track_id": sienne["id"],
                            "titre": sienne["title"],
                            "colonne": col,
                            "valeurs": valeurs,
                        }
                    )
        return divergences

    def realigner_soeurs(
        self, *, appliquer: bool = False, sans_page: bool = False
    ) -> dict[int, int]:
        """Rejoue `synchroniser_soeurs` sur chaque famille de lignes sœurs (même
        `genius_id` chez plusieurs artistes, ou sans page, même ISRC et même ID
        Deezer), puis rematérialise ses membres —
        rattrapage des familles divergées avant la règle « la lecture la plus
        récente de la page l'emporte » (2026-10-12), du lien YouTube arbitré
        (2026-10-26), de l'union des éditions (2026-10-29) et de celle des vidéos
        (2026-11-06), puis du principal Spotify (2026-11-19). Rend `{genius_id:
        lignes réécrites (données de page, lien YouTube, éditions, vidéos,
        principal Spotify)}` pour les familles qui changent ; sans `appliquer`, rien
        n'est gardé (passage à blanc). Aucune règle n'est réimplémentée ici :
        c'est la synchronisation de `save_track`.

        UNE transaction par famille, à blanc comme pour de vrai : le verrou
        d'écriture ne dure que le temps d'une famille (un run peut tourner à
        côté, cf. `rematerialiser`). Le recalcul de fin de transaction suit
        aussi les AUTRES porteurs des vidéos de la famille : une union qui
        change le total d'une fiche hors famille est recalculée avec elle.

        `sans_page` : seulement les familles sans page Genius (quelques secondes, contre
        plus de 6 min pour la base)."""
        changes: dict[int, int] = {}
        with self.engine.connect() as conn:
            try:
                familles = (
                    []
                    if sans_page
                    else conn.execute(
                        text(
                            "SELECT genius_id, MIN(id) FROM tracks WHERE genius_id IS NOT NULL "
                            "GROUP BY genius_id HAVING COUNT(DISTINCT artist_id) > 1"
                        )
                    ).all()
                )
                familles += [
                    (None, tid)
                    for (tid,) in conn.execute(
                        text(
                            "SELECT DISTINCT a.id FROM tracks a JOIN tracks b "  # noqa: S608
                            f"ON b.isrc = a.isrc AND b.id > a.id "
                            f"WHERE {SQL_MEME_ENREGISTREMENT_SANS_PAGE}"
                        )
                    )
                ]
                conn.rollback()
                for gid, tid in familles:
                    transaction = conn.begin()
                    conn.info[self._A_RECALCULER] = set()
                    try:
                        rapport = synchroniser_soeurs(conn, tid, gid)
                        self._toucher(conn, tid, *rapport["jumelles"])
                        self._recalculer_touchees(conn)
                        if appliquer:
                            transaction.commit()
                    finally:
                        conn.info.pop(self._A_RECALCULER, None)
                        if transaction.is_active:
                            transaction.rollback()
                    reecrites = sum(
                        rapport.get(cle, 0)
                        for cle in (
                            "donnees_de_page",
                            "lien_youtube",
                            "editions",
                            "videos",
                            "principal_spotify",
                            # Comblements : colonnes d'identité (ID Spotify,
                            # Deezer...), ID et crédits d'une sœur. Non comptés,
                            # le passage à blanc annonçait 0 famille à tort
                            # (2026-12-08).
                            "colonnes",
                            "spotify_ids",
                            "credits",
                        )
                    )
                    if reecrites:
                        changes[gid or f"#{tid}"] = reecrites
            except SQLAlchemyError as e:
                # Les familles déjà COMMITÉES (avec `appliquer`) le restent :
                # chacune est cohérente seule. Le compte rendu s'arrête là.
                logger.error(
                    f"Erreur realigner_soeurs (arrêt après {len(changes)} famille(s)): {e}"
                )
        return changes

    def rematerialiser(
        self, track_ids=None, *, appliquer: bool = False
    ) -> dict[int, dict[str, tuple]]:
        """Recalcule les colonnes dérivées (`_rematerialiser_fiche`) de
        `track_ids` (toutes les fiches si None). Rend `{track_id: {colonne:
        (avant, après)}}` pour ce qui CHANGE ; sans `appliquer`, rien n'est écrit
        (passage à blanc).

        À blanc, UNE transaction par fiche, annulée aussitôt : le verrou
        d'écriture ne dure que le temps d'une fiche. En une seule transaction,
        l'audit (`colonne_verdict`) tenait la base plus de 30 s et faisait
        échouer l'écrivain d'un run lancé à côté (2026-10-26, streams de Kanye)."""
        changements: dict[int, dict[str, tuple]] = {}
        with self.engine.connect() as conn:
            try:
                if track_ids is not None:
                    ids = list(track_ids)
                else:
                    ids = [r[0] for r in conn.execute(text("SELECT id FROM tracks"))]
                    conn.rollback()
                if appliquer:
                    with conn.begin():
                        for tid in ids:
                            self._comparer_rematerialisation(conn, tid, changements)
                else:
                    for tid in ids:
                        conn.begin()
                        try:
                            self._comparer_rematerialisation(conn, tid, changements)
                        finally:
                            conn.rollback()
            except SQLAlchemyError as e:
                conn.rollback()
                logger.error(f"Erreur rematerialiser : {e}")
                return {}
        return changements

    def _comparer_rematerialisation(
        self, conn, tid: int, changements: dict[int, dict[str, tuple]]
    ) -> None:
        """Rematérialise la fiche `tid` dans la transaction de l'appelant et
        consigne dans `changements` les colonnes qui changent."""
        colonnes = ", ".join(self.COLONNES_REMATERIALISEES)
        avant = conn.execute(
            text(f"SELECT {colonnes} FROM tracks WHERE id = :t"), {"t": tid}
        ).first()
        if avant is None:
            return
        gid = conn.execute(select(tracks.c.genius_id).where(tracks.c.id == tid)).scalar()
        jumelles, _ = ids_soeurs(conn, tid, gid)
        if jumelles:
            aligner_dates_des_streams(conn, [tid, *jumelles])
        self._rematerialiser_fiche(conn, tid)
        apres = conn.execute(
            text(f"SELECT {colonnes} FROM tracks WHERE id = :t"), {"t": tid}
        ).first()
        diff = {
            col: (a, b)
            for col, a, b in zip(self.COLONNES_REMATERIALISEES, avant, apres, strict=True)
            # Une date de relevé se compare à la seconde, quelle que soit son écriture.
            if (str(a)[:19] != str(b)[:19] if col == "ytm_streams_updated" else str(a) != str(b))
        }
        if diff:
            changements[tid] = diff

    def combler_isrc_vides(self, *, appliquer: bool = False) -> list[tuple[int, str, str]]:
        """Fiches à ISRC VIDE alors qu'une observation en donne un : rend
        `[(track_id, titre, isrc_du_verdict)]`, et l'écrit si `appliquer`.
        Rattrapage des colonnes laissées vides avant la règle « remplir sans
        remplacer » (2026-10-11).

        Le passage à blanc ne fait que LIRE. L'application passe par `_ecrire` :
        les fiches trouvées (et leurs sœurs) sont recalculées en entier —
        `_rematerialiser_fiche` remplit l'ISRC vide par le même verdict
        (`_isrc_sans_remplacer`), et rien n'est laissé en retard à côté."""
        trouvees = []
        try:
            with self.engine.connect() as conn:
                lignes = conn.execute(
                    text(
                        "SELECT DISTINCT t.id, t.title FROM tracks t JOIN observations o "
                        "ON o.track_id = t.id AND o.field = 'isrc' "
                        "WHERE t.isrc IS NULL OR t.isrc = ''"
                    )
                ).all()
                for tid, titre in lignes:
                    valeurs = self._arbitrer_discographie(conn, tid, {"isrc"})
                    if valeurs.get("isrc"):
                        trouvees.append((tid, titre, valeurs["isrc"]))
            if appliquer and trouvees:
                with self._ecrire() as conn:
                    self._toucher(conn, *(tid for tid, _, _ in trouvees))
        except SQLAlchemyError as e:
            logger.error(f"Erreur combler_isrc_vides : {e}")
            return []
        return trouvees

    def _rearbitrer_discographie_apres_ecriture(self, conn, track: Track) -> None:
        champs = {o.field for o in track.observations} & set(self.COLONNES_DISCOGRAPHIE)
        if not champs:
            return
        valeurs = self._isrc_sans_remplacer(
            conn, track.id, self._arbitrer_discographie(conn, track.id, champs)
        )
        self._ecrire_colonnes_discographie(conn, track.id, valeurs)
        for col, val in valeurs.items():
            setattr(track, col, val)
