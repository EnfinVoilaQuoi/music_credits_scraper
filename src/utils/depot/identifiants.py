"""Page Genius, Deezer, Discogs, ISRC et Apple Music d'une fiche : remplir, retirer."""

from datetime import datetime

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from src.enrichment.observation import Observation
from src.utils.certifs_projets import retirer_celles_du_disque_quitte
from src.utils.credit_sources import retirer_source_en_base
from src.utils.dates import meme_jour
from src.utils.depot.commun import _est_album_repere
from src.utils.logger import get_logger
from src.utils.track_soeurs import effacer_chez_les_soeurs, ids_soeurs

logger = get_logger(__name__)


class DepotIdentifiants:
    """Classe mixte de `TrackRepository`. Requiert `self.engine`."""

    def rattacher_page_genius(
        self,
        track_id: int,
        *,
        genius_id: int,
        genius_url: str | None,
        album: str | None,
        date_observee: str | None,
        is_featuring: bool,
        primary_artist_name: str | None,
        secondary_role: str | None,
    ) -> bool:
        """Rend à une fiche CHIMÈRE la page Genius qu'elle décrit vraiment (e36).

        Avant e36, des morceaux Genius différents au même titre fusionnaient :
        la fiche a gardé le genius_id d'un morceau, les champs d'un autre. Ce
        geste pose la bonne page ET retire ce qui venait des pages Genius
        mélangées — rien ne dit de laquelle elles ont été lues :

          · identité (genius_id, URL), relation à l'artiste (feat, principal,
            rôle secondaire) et album : repris de la bonne page ;
          · date : observation `genius` remplacée, colonne ré-arbitrée ;
          · crédits `genius`, paroles venues de Genius, anecdote et relations :
            EFFACÉS, à re-scraper (`credits --manquants`).

        Refuse si une autre fiche de l'artiste porte déjà ce genius_id.
        """
        try:
            # Chantier A : paroles et observations bougent (verdicts LRC, date),
            # et la fiche change de FAMILLE — recalculée avec ses nouvelles sœurs.
            with self._ecrire() as conn:
                self._toucher(conn, track_id)
                deja = conn.execute(
                    text(
                        "SELECT id FROM tracks WHERE genius_id = :g AND id != :id AND artist_id = "
                        "(SELECT artist_id FROM tracks WHERE id = :id)"
                    ),
                    {"g": genius_id, "id": track_id},
                ).first()
                if deja:
                    logger.error(
                        f"rattacher_page_genius({track_id}) : genius_id {genius_id} déjà porté "
                        f"par la fiche {deja[0]}"
                    )
                    return False
                conn.execute(
                    text(
                        "UPDATE tracks SET genius_id = :g, genius_url = :u, album = :album, "
                        "is_featuring = :feat, primary_artist_name = :pan, "
                        "secondary_role = :role, anecdotes = NULL, relationships = NULL, "
                        "updated_at = :now WHERE id = :id"
                    ),
                    {
                        "g": genius_id,
                        "u": genius_url,
                        "album": album,
                        "feat": bool(is_featuring),
                        "pan": primary_artist_name,
                        "role": secondary_role,
                        "now": datetime.now(),
                        "id": track_id,
                    },
                )
                conn.execute(
                    text(
                        "UPDATE tracks SET lyrics = NULL, has_lyrics = 0, lyrics_scraped_at = NULL, "
                        "lyrics_source = NULL, instrumental = NULL "
                        "WHERE id = :id AND lyrics_source LIKE 'genius%'"
                    ),
                    {"id": track_id},
                )
                # Provisoires de l'API compris : ils viennent de la même page
                # mélangée. La page se RETIRE (`credit_sources`) : un crédit
                # qu'une autre source donne aussi garde sa ligne.
                for source in ("genius", "genius_api"):
                    retirer_source_en_base(conn, track_id, source)
                conn.execute(
                    text("DELETE FROM observations WHERE track_id = :id AND source = 'genius'"),
                    {"id": track_id},
                )
                if date_observee:
                    self._upsert_observations(
                        conn, track_id, [Observation("release_date", date_observee, "genius")]
                    )
                self._ecrire_colonnes_discographie(
                    conn, track_id, self._arbitrer_discographie(conn, track_id, ["release_date"])
                )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur rattacher_page_genius({track_id}): {e}")
            return False

    def fill_track_identities(
        self,
        track_id: int,
        *,
        deezer_id: int | None = None,
        deezer_url: str | None = None,
        isrc: str | None = None,
        explicit_lyrics: bool | None = None,
    ) -> dict:
        """Remplit les colonnes d'identité SANS jamais remplacer (« le premier
        renseigne, personne ne remplace »). Rend `{colonne: True}` pour ce qui a
        été écrit — l'appelant sait ainsi si SA valeur est celle de la base.
        `explicit_lyrics` suit la même règle que le provider Deezer (posé s'il
        est NULL) : c'est un attribut de la piste liée, pas un vote."""
        candidats = {
            "deezer_id": int(deezer_id) if deezer_id is not None else None,
            "deezer_url": deezer_url or None,
            "isrc": (isrc or "").strip().upper() or None,
            "explicit_lyrics": bool(explicit_lyrics) if explicit_lyrics is not None else None,
        }
        candidats = {k: v for k, v in candidats.items() if v is not None}
        if not candidats:
            return {}
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
                avant = (
                    conn.execute(
                        text(
                            "SELECT deezer_id, deezer_url, isrc, explicit_lyrics "
                            "FROM tracks WHERE id = :tid"
                        ),
                        {"tid": track_id},
                    )
                    .mappings()
                    .first()
                )
                if avant is None:
                    return {}
                ecrites = {k: v for k, v in candidats.items() if avant[k] in (None, "")}
                if ecrites:
                    self._ecrire_colonnes_discographie(conn, track_id, ecrites)

                    # Les lignes sœurs VIDES se remplissent aussi (jamais de
                    # remplacement) : l'ISRC n'a pas d'observation qui le
                    # porterait jusqu'à elles (« Outro », chez Josman et non
                    # chez Népal, 2026-10-29).
                    gid = conn.execute(
                        text("SELECT genius_id FROM tracks WHERE id = :tid"), {"tid": track_id}
                    ).scalar()
                    for tid in ids_soeurs(conn, track_id, gid)[0]:
                        actuelles = (
                            conn.execute(
                                text(
                                    "SELECT deezer_id, deezer_url, isrc, explicit_lyrics "
                                    "FROM tracks WHERE id = :tid"
                                ),
                                {"tid": tid},
                            )
                            .mappings()
                            .first()
                        )
                        vides = {k: v for k, v in ecrites.items() if actuelles[k] in (None, "")}
                        if vides:
                            self._ecrire_colonnes_discographie(conn, tid, vides)
            return {k: True for k in ecrites}
        except SQLAlchemyError as e:
            logger.error(f"Erreur fill_track_identities (track_id={track_id}): {e}")
            return {}

    def _retirer_mesures_par_isrc(self, conn, track_id: int) -> list[tuple[str, str]]:
        """Troisième geste, une fois l'ISRC retiré : ce que ReccoBeats en a
        tiré part avec lui.

        ReccoBeats s'interroge PAR ISRC ou par Spotify Track ID
        (`reccobeats_resolution`). Seule la voie ISRC dépend de la colonne
        qu'on vient d'effacer — par `spotify_id`, les mesures sont
        INDÉPENDANTES et restent en place. Sans ce geste, un ISRC fautif
        laisse derrière lui un BPM, une tonalité et une durée mesurés sur le
        morceau que cet ISRC désignait (mesuré 2026-09-22 : 27 lignes à
        `reccobeats_resolution='isrc'` sans plus aucun ISRC en base).
        """
        resolution = conn.execute(
            text(
                "SELECT value FROM observations WHERE track_id = :tid "
                "AND source = 'reccobeats' AND field = 'reccobeats_resolution'"
            ),
            {"tid": track_id},
        ).scalar()
        if resolution != "isrc":
            return []
        retirees = (
            conn.execute(
                text(
                    "SELECT field, source FROM observations WHERE track_id = :tid "
                    "AND source = 'reccobeats'"
                ),
                {"tid": track_id},
            )
            .mappings()
            .all()
        )
        if retirees:
            conn.execute(
                text("DELETE FROM observations WHERE track_id = :tid AND source = 'reccobeats'"),
                {"tid": track_id},
            )
        return [(r["field"], r["source"]) for r in retirees]

    @staticmethod
    def _rapport_deezer() -> dict:
        return {
            "id_retire": None,
            "colonne_effacee": False,
            "observations_retirees": [],
            "isrc_efface": False,
            "release_date_effacee": False,
            "liens_parution_retires": 0,
            "parution_reperee": None,
            "reccobeats_retirees": [],
        }

    def _retirer_id_deezer(self, conn, track_id: int, deezer_id, rapport: dict) -> dict:
        """Les gestes de `clear_track_deezer_id` sur UNE ligne, dans la
        transaction de l'appelant (la ligne visée, puis chacune de ses sœurs)."""
        ligne = (
            conn.execute(
                text("SELECT deezer_id, isrc, release_date, album FROM tracks WHERE id = :tid"),
                {"tid": track_id},
            )
            .mappings()
            .first()
        )
        if ligne is None:
            logger.warning(f"clear_track_deezer_id : morceau {track_id} introuvable")
            return rapport
        vise = deezer_id if deezer_id is not None else ligne["deezer_id"]
        if vise is None:
            return rapport
        vise = int(vise)
        rapport["id_retire"] = vise

        if ligne["deezer_id"] is not None and int(ligne["deezer_id"]) == vise:
            conn.execute(
                text(
                    "UPDATE tracks SET deezer_id = NULL, deezer_url = NULL, "
                    "deezer_checked_at = NULL, updated_at = :now "
                    "WHERE id = :tid"
                ),
                {"tid": track_id, "now": datetime.now()},
            )
            rapport["colonne_effacee"] = True

        retirees = (
            conn.execute(
                text(
                    "SELECT field, value FROM observations WHERE track_id = :tid "
                    "AND source = 'deezer'"
                ),
                {"tid": track_id},
            )
            .mappings()
            .all()
        )
        valeurs_deezer = {r["field"]: r["value"] for r in retirees}
        if retirees:
            conn.execute(
                text("DELETE FROM observations WHERE track_id = :tid AND source = 'deezer'"),
                {"tid": track_id},
            )
        rapport["observations_retirees"] = [(r["field"], "deezer") for r in retirees]

        # Colonnes d'identité : effacées seulement si elles PORTENT la
        # valeur deezer (sinon elles viennent d'une autre source).
        effacements = {}
        if (
            ligne["isrc"]
            and valeurs_deezer.get("isrc")
            and (str(ligne["isrc"]).upper() == str(valeurs_deezer["isrc"]).upper())
        ):
            effacements["isrc"] = None
            rapport["isrc_efface"] = True
        # `meme_jour` et non `str(...)[:10]` : depuis que la PRÉCISION
        # est portée par la forme de l'observation (« 2018 »,
        # « 2018-05 »), une troncature à 10 caractères ne reconnaît plus
        # la colonne complétée « 2018-01-01 » — et la colonne ne se
        # viderait plus JAMAIS, en silence.
        if (
            ligne["release_date"]
            and valeurs_deezer.get("release_date")
            and meme_jour(ligne["release_date"], valeurs_deezer["release_date"])
        ):
            effacements["release_date"] = None
            rapport["release_date_effacee"] = True
        self._ecrire_colonnes_discographie(conn, track_id, effacements)

        # Troisième geste : ce que ReccoBeats a tiré de l'ISRC part
        # avec lui — seulement si l'ISRC EFFACÉ est celui qui l'a
        # résolu (par `spotify_id`, les mesures sont indépendantes).
        if rapport["isrc_efface"]:
            rapport["reccobeats_retirees"] = self._retirer_mesures_par_isrc(conn, track_id)

        # Puis ré-arbitrage sur ce qui reste (une durée legacy ou
        # songbpm reprend la colonne ; rien ⇒ NULL).
        touches = {f for f in valeurs_deezer if f in self.COLONNES_DISCOGRAPHIE}
        touches |= set(effacements)
        touches |= {f for f, _ in rapport["reccobeats_retirees"]}
        touches &= set(self.COLONNES_DISCOGRAPHIE)
        if touches:
            self._ecrire_colonnes_discographie(
                conn, track_id, self._arbitrer_discographie(conn, track_id, touches)
            )

        # Parutions prouvées par CETTE piste.
        liens = (
            conn.execute(
                text(
                    "SELECT rt.id AS rt_id, rt.release_id, r.title FROM release_tracks rt "
                    "JOIN releases r ON r.id = rt.release_id "
                    "WHERE rt.track_id = :tid AND EXISTS (SELECT 1 FROM release_track_sources s "
                    "WHERE s.release_track_id = rt.id AND s.source = 'deezer' "
                    "AND s.external_track_id = :ext)"
                ),
                {"tid": track_id, "ext": str(vise)},
            )
            .mappings()
            .all()
        )
        for lien in liens:
            conn.execute(
                text(
                    "DELETE FROM release_track_sources WHERE release_track_id = :rt "
                    "AND source = 'deezer' AND external_track_id = :ext"
                ),
                {"rt": lien["rt_id"], "ext": str(vise)},
            )
            reste = conn.execute(
                text("SELECT COUNT(*) FROM release_track_sources WHERE release_track_id = :rt"),
                {"rt": lien["rt_id"]},
            ).scalar()
            if reste:
                continue
            if _est_album_repere(ligne["album"], lien["title"]):
                rapport["parution_reperee"] = lien["title"]
                continue
            conn.execute(text("DELETE FROM release_tracks WHERE id = :rt"), {"rt": lien["rt_id"]})
            retirer_celles_du_disque_quitte(conn, track_id, lien["release_id"])
            rapport["liens_parution_retires"] += 1
        return rapport

    def clear_track_deezer_id(self, track_id: int, deezer_id: int | None = None) -> dict:
        """Rejette l'ID Deezer d'un morceau — les trois gestes, pendant de
        `clear_track_spotify_id` (un hit Deezer faux écrit `deezer_id`, l'ISRC,
        la durée, une date, un BPM et une parution : mesuré 2026-09-22, 5 % des
        ids désignaient « Rolling 200 Deep » de DJ Kay Slay).

        1. **effacer** `deezer_id` / `deezer_url` si c'est bien cet ID ;
        2. **retirer ce qui en découlait** : TOUTES les observations
           `source='deezer'` ; les colonnes `isrc` et `release_date` ne sont
           vidées que si elles portent la valeur deezer retirée (sinon elles
           viennent d'ailleurs — on n'efface que ce qu'on peut MONTRER) ; les
           colonnes de discographie sont ré-arbitrées sur ce qui reste ;
        3. **délier la parution** que cette piste prouvait : la preuve
           `release_track_sources` part, et le lien avec elle s'il n'a plus
           aucune preuve — SAUF s'il porte l'album repère (`needs_replacement`,
           laissé et SIGNALÉ : réécrire `tracks.album` est un geste humain) ;
        4. **troisième geste** : si l'ISRC effacé avait résolu ReccoBeats
           (`reccobeats_resolution='isrc'`), retirer ses observations aussi —
           sans quoi le BPM et la tonalité d'un autre morceau restent en place
           sans que rien ne les rattache plus à une preuve.
        """
        rapport = self._rapport_deezer()
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
                self._retirer_id_deezer(conn, track_id, deezer_id, rapport)
                vise = rapport["id_retire"]
                if vise is None:
                    return rapport

                # Même enregistrement chez un autre artiste (ligne SŒUR) : l'ID et
                # ce qui en découlait (observations `deezer` reçues par l'union,
                # preuve de parution) y sont tout aussi faux — laissés là, l'union
                # les rendait à la ligne d'où on venait de les retirer. Une sœur
                # dont la colonne porte un AUTRE ID garde tout : ses observations
                # `deezer` peuvent venir du sien.
                def chez_la_soeur(jumelle):
                    propre = conn.execute(
                        text("SELECT deezer_id FROM tracks WHERE id = :tid"), {"tid": jumelle}
                    ).scalar()
                    if propre is not None and int(propre) != vise:
                        return
                    self._retirer_id_deezer(conn, jumelle, vise, self._rapport_deezer())

                effacer_chez_les_soeurs(conn, track_id, chez_la_soeur)

            logger.info(
                f"🧹 ID Deezer {vise} retiré du morceau {track_id} "
                f"({len(rapport['observations_retirees'])} observation(s) liée(s), "
                f"{len(rapport['reccobeats_retirees'])} mesure(s) ReccoBeats)"
            )
            return rapport
        except SQLAlchemyError as e:
            logger.error(f"Erreur clear_track_deezer_id (track_id={track_id}): {e}")
            return rapport

    @staticmethod
    def _rapport_discogs() -> dict:
        return {
            "id_retire": None,
            "lignes": [],
            "observations_retirees": [],
            "credits_retires": 0,
            "places_retirees": 0,
            "liens_parution_retires": 0,
            "parution_reperee": None,
        }

    def _retirer_disque_discogs(
        self, conn, track_id: int, discogs_id, rapport: dict, *, soeur: bool = False
    ) -> dict:
        """Les gestes de `clear_track_discogs_release` sur UNE ligne, dans la
        transaction de l'appelant (la ligne visée, puis chacune de ses sœurs,
        le même `rapport` cumulant). Une `soeur` sans disque en colonne perd
        quand même ce que l'union lui a donné du disque (genre, observations,
        crédits, place)."""
        ligne = (
            conn.execute(
                text("SELECT discogs_id, album FROM tracks WHERE id = :tid"), {"tid": track_id}
            )
            .mappings()
            .first()
        )
        if ligne is None or (ligne["discogs_id"] is None and not soeur):
            return rapport
        if ligne["discogs_id"] is not None:
            if discogs_id is not None and int(ligne["discogs_id"]) != int(discogs_id):
                return rapport
            rapport["id_retire"] = int(ligne["discogs_id"])
        # `genre` : Discogs en est le SEUL écrivain, depuis le même disque.
        conn.execute(
            text(
                "UPDATE tracks SET discogs_id = NULL, genre = NULL, updated_at = :now "
                "WHERE id = :tid"
            ),
            {"tid": track_id, "now": datetime.now()},
        )
        rapport["lignes"].append(track_id)

        # Tout ce que Discogs a observé vient de CETTE piste (durée, place) :
        # une seule lecture par fiche.
        champs = [
            r[0]
            for r in conn.execute(
                text("SELECT field FROM observations WHERE track_id = :tid AND source = 'discogs'"),
                {"tid": track_id},
            )
        ]
        if champs:
            conn.execute(
                text("DELETE FROM observations WHERE track_id = :tid AND source = 'discogs'"),
                {"tid": track_id},
            )
        rapport["observations_retirees"].extend((f, "discogs") for f in champs)
        # Ré-arbitrage sur ce qui reste ; rien ⇒ NULL (une colonne ne garde pas
        # une valeur sans provenance).
        touches = set(champs) & set(self.COLONNES_DISCOGRAPHIE)
        if touches:
            self._ecrire_colonnes_discographie(
                conn, track_id, self._arbitrer_discographie(conn, track_id, touches)
            )

        # Discogs se RETIRE (`credit_sources`) : un crédit qu'une autre source
        # donne aussi garde sa ligne, Discogs quitte ses confirmations.
        rapport["credits_retires"] += retirer_source_en_base(conn, track_id, "discogs")

        # La place Discogs sur une parution de la base (même code-barres) : la
        # preuve part ; le lien aussi s'il n'en a plus d'autre (sauf l'album
        # repère, signalé), sinon la place qu'il tenait de Discogs se vide.
        liens = (
            conn.execute(
                text(
                    "SELECT rt.id AS rt_id, rt.release_id, rt.position_source, r.title "
                    "FROM release_tracks rt "
                    "JOIN releases r ON r.id = rt.release_id WHERE rt.track_id = :tid AND ("
                    "rt.position_source = 'discogs' OR EXISTS (SELECT 1 FROM "
                    "release_track_sources s WHERE s.release_track_id = rt.id "
                    "AND s.source = 'discogs'))"
                ),
                {"tid": track_id},
            )
            .mappings()
            .all()
        )
        for lien in liens:
            conn.execute(
                text(
                    "DELETE FROM release_track_sources WHERE release_track_id = :rt "
                    "AND source = 'discogs'"
                ),
                {"rt": lien["rt_id"]},
            )
            reste = conn.execute(
                text("SELECT COUNT(*) FROM release_track_sources WHERE release_track_id = :rt"),
                {"rt": lien["rt_id"]},
            ).scalar()
            if not reste and not _est_album_repere(ligne["album"], lien["title"]):
                conn.execute(
                    text("DELETE FROM release_tracks WHERE id = :rt"), {"rt": lien["rt_id"]}
                )
                retirer_celles_du_disque_quitte(conn, track_id, lien["release_id"])
                rapport["liens_parution_retires"] += 1
                continue
            if not reste:
                rapport["parution_reperee"] = lien["title"]
            if lien["position_source"] == "discogs":
                conn.execute(
                    text(
                        "UPDATE release_tracks SET disc_number = NULL, track_number = NULL, "
                        "position_source = NULL, position_brute = NULL, updated_at = :now "
                        "WHERE id = :rt"
                    ),
                    {"rt": lien["rt_id"], "now": datetime.now()},
                )
                rapport["places_retirees"] += 1
        return rapport

    def clear_track_discogs_release(self, track_id: int, discogs_id: int | None = None) -> dict:
        """Rejette le DISQUE Discogs d'un morceau — pendant de
        `clear_track_deezer_id` pour ce que `DiscogsClient.enrich_track_data`
        écrit à partir d'un disque. Un disque d'un autre artiste (Django
        « Nuages » : celui de Django Reinhardt, 2026-09-23), ou la piste d'une
        autre version ou d'un homonyme (avant le juge de la piste,
        `discogs_identity.piste_concorde`, 2026-10-30 : un remix recevait le
        disque, la place et les crédits de l'original — 2026-11-02) :

        1. **effacer** `tracks.discogs_id` s'il vaut `discogs_id` (ou quel qu'il
           soit, sans `discogs_id`), et `genre` — Discogs en est le SEUL
           écrivain, depuis le même disque ;
        2. **retirer** toutes les observations `source='discogs'` (durée,
           `discogs_position`), colonnes ré-arbitrées sur ce qui reste (rien ⇒
           NULL) ;
        3. **retirer** les crédits `source='discogs'` ;
        4. **délier la place** : la preuve `release_track_sources` Discogs part,
           le lien avec elle s'il n'en a plus d'autre (sauf l'album repère),
           sinon la place que le lien tenait de Discogs se vide.

        Chez les lignes SŒURS aussi (même `genius_id`) qui portent ce disque ou
        aucun — l'union de fin de transaction les rendrait. Une sœur qui porte
        un AUTRE disque garde le sien. Le REFUS (`memoriser_discogs_refuse`)
        est à la charge de l'appelant, comme pour les ID Spotify et Deezer
        (crible `tests/test_retrait_d_id_refuse.py`).
        """
        rapport = self._rapport_discogs()
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
                self._retirer_disque_discogs(conn, track_id, discogs_id, rapport)
                vise = rapport["id_retire"]
                if vise is None:
                    return rapport

                def chez_la_soeur(jumelle):
                    propre = conn.execute(
                        text("SELECT discogs_id FROM tracks WHERE id = :tid"), {"tid": jumelle}
                    ).scalar()
                    if propre is not None and int(propre) != vise:
                        return
                    self._toucher(conn, jumelle)
                    self._retirer_disque_discogs(conn, jumelle, vise, rapport, soeur=True)

                effacer_chez_les_soeurs(conn, track_id, chez_la_soeur)

            logger.info(
                f"🧹 Disque Discogs {vise} retiré de {len(rapport['lignes'])} ligne(s) "
                f"({len(rapport['observations_retirees'])} observation(s), "
                f"{rapport['credits_retires']} crédit(s), "
                f"{rapport['liens_parution_retires'] + rapport['places_retirees']} place(s))"
            )
            return rapport
        except SQLAlchemyError as e:
            logger.error(f"Erreur clear_track_discogs_release (track_id={track_id}): {e}")
            return rapport

    def clear_orphan_reccobeats_measures(self, track_id: int) -> dict:
        """Rattrapage du troisième geste pour un morceau réparé AVANT qu'il
        n'existe (2026-09-22 → 2026-09-23) : `deezer_id`/`isrc` ont déjà été
        effacés par `clear_track_deezer_id`, mais les observations
        `reccobeats` résolues par cet ISRC sont restées. Même geste que
        `_retirer_mesures_par_isrc`, hors du contexte d'un retrait d'ID —
        garde-fou : n'agit que si `isrc` est bien VIDE en base (sinon la
        résolution ISRC est peut-être encore valide, ce n'est pas un orphelin).

        Le retrait vaut pour toute la famille de lignes SŒURS (2026-10-29) :
        laissée chez une sœur, la mesure revenait par l'union de fin de
        transaction. Une sœur qui porte un ISRC rend la mesure non orpheline
        pour toute la famille : on ne touche alors à rien."""
        rapport = {"reccobeats_retirees": []}
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)

                def orpheline(tid: int) -> bool:
                    ligne = (
                        conn.execute(text("SELECT isrc FROM tracks WHERE id = :tid"), {"tid": tid})
                        .mappings()
                        .first()
                    )
                    return ligne is not None and not ligne["isrc"]

                if not orpheline(track_id):
                    return rapport
                jumelles: list[int] = []
                effacer_chez_les_soeurs(conn, track_id, jumelles.append)
                if not all(orpheline(j) for j in jumelles):
                    return rapport

                def retirer(tid: int) -> list[tuple[str, str]]:
                    retirees = self._retirer_mesures_par_isrc(conn, tid)
                    if "duration" in {f for f, _ in retirees}:
                        self._ecrire_colonnes_discographie(
                            conn, tid, self._arbitrer_discographie(conn, tid, {"duration"})
                        )
                    return retirees

                rapport["reccobeats_retirees"] = retirer(track_id)
                for jumelle in jumelles:
                    retirer(jumelle)
            return rapport
        except SQLAlchemyError as e:
            logger.error(f"Erreur clear_orphan_reccobeats_measures (track_id={track_id}): {e}")
            return rapport

    @staticmethod
    def _rapport_isrc() -> dict:
        return {
            "isrc_efface": False,
            "observations_retirees": [],
            "reccobeats_retirees": [],
        }

    def _retirer_isrc(self, conn, track_id: int, rapport: dict, *, soeur: bool = False) -> dict:
        """Les gestes de `clear_track_isrc` sur UNE ligne, dans la transaction
        de l'appelant (la ligne visée, puis chacune de ses sœurs). Une `soeur`
        sans ISRC en colonne passe aussi : les mesures lues par cet ISRC lui sont
        venues par l'union, qui les rendrait à la ligne visée (« Intro » de Hash
        24 gardait les 140 s d'un autre disque, 2026-11-06)."""
        ligne = (
            conn.execute(text("SELECT isrc FROM tracks WHERE id = :tid"), {"tid": track_id})
            .mappings()
            .first()
        )
        if ligne is None or (not ligne["isrc"] and not soeur):
            return rapport

        conn.execute(
            text("UPDATE tracks SET isrc = NULL, updated_at = :now WHERE id = :tid"),
            {"tid": track_id, "now": datetime.now()},
        )
        rapport["isrc_efface"] = True

        retirees = (
            conn.execute(
                text(
                    "SELECT field, source FROM observations WHERE track_id = :tid "
                    "AND field = 'isrc'"
                ),
                {"tid": track_id},
            )
            .mappings()
            .all()
        )
        if retirees:
            conn.execute(
                text("DELETE FROM observations WHERE track_id = :tid AND field = 'isrc'"),
                {"tid": track_id},
            )
        rapport["observations_retirees"] = [(r["field"], r["source"]) for r in retirees]

        rapport["reccobeats_retirees"] = self._retirer_mesures_par_isrc(conn, track_id)

        touches = {"isrc"} | {f for f, _ in rapport["reccobeats_retirees"]}
        touches &= set(self.COLONNES_DISCOGRAPHIE)
        if touches:
            self._ecrire_colonnes_discographie(
                conn, track_id, self._arbitrer_discographie(conn, track_id, touches)
            )
        return rapport

    def clear_track_isrc(self, track_id: int) -> dict:
        """Retire un ISRC HÉRITÉ de l'ancien `get_isrc` (avant le gate du
        2026-09-08) : 719 fiches mesurées le 2026-09-22, jamais passées par
        aucune observation. Même forme que `clear_track_deezer_id` — colonne,
        observations, troisième geste — mais sans parution ni `deezer_id` à
        toucher (ce n'est pas de là que vient cet ISRC)."""
        rapport = self._rapport_isrc()
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
                ancien = conn.execute(
                    text("SELECT isrc FROM tracks WHERE id = :tid"), {"tid": track_id}
                ).scalar()
                self._retirer_isrc(conn, track_id, rapport)
                if not rapport["isrc_efface"]:
                    return rapport

                # Le même ISRC chez une ligne SŒUR (même enregistrement, autre
                # artiste) est tout aussi faux : laissé là, l'union le rendait.
                # Une sœur qui porte un AUTRE ISRC garde le sien.
                def chez_la_soeur(jumelle):
                    propre = conn.execute(
                        text("SELECT isrc FROM tracks WHERE id = :tid"), {"tid": jumelle}
                    ).scalar()
                    if propre and str(propre).upper() != str(ancien).upper():
                        return
                    self._retirer_isrc(conn, jumelle, self._rapport_isrc(), soeur=True)

                effacer_chez_les_soeurs(conn, track_id, chez_la_soeur)

            logger.info(
                f"🧹 ISRC retiré du morceau {track_id} "
                f"({len(rapport['reccobeats_retirees'])} mesure(s) ReccoBeats)"
            )
            return rapport
        except SQLAlchemyError as e:
            logger.error(f"Erreur clear_track_isrc (track_id={track_id}): {e}")
            return rapport

    def remplacer_isrc(self, track_id: int, isrc: str) -> list[int]:
        """REMPLACE l'ISRC d'un enregistrement par un ISRC choisi (2026-10-29).

        L'ISRC est une colonne d'identité : un verdict la remplit, ne la
        remplace jamais (`_isrc_sans_remplacer`), et `clear_track_isrc` emporte
        ses observations. Quand deux ISRC sont observés pour le même
        enregistrement (« Tradition » d'Isha et PLK : Deezer l'a publié deux
        fois), le bon se choisit à la main et se pose ICI, sur la ligne et ses
        sœurs, sans retirer aucune observation. Seul un ISRC déjà OBSERVÉ dans
        la famille est accepté : on ne pose que ce qu'une source a montré.
        Rend les lignes changées ([] si refusé ou rien à faire)."""
        cible = (isrc or "").strip().upper()
        if not cible:
            return []
        changees: list[int] = []
        try:
            with self._ecrire() as conn:
                genius_id = conn.execute(
                    text("SELECT genius_id FROM tracks WHERE id = :tid"), {"tid": track_id}
                ).scalar()
                jumelles, _ = ids_soeurs(conn, track_id, genius_id)
                famille = [track_id, *jumelles]
                observes = set()
                for tid in famille:
                    observes |= {
                        str(v).strip().upper()
                        for v in conn.execute(
                            text(
                                "SELECT value FROM observations "
                                "WHERE track_id = :tid AND field = 'isrc'"
                            ),
                            {"tid": tid},
                        ).scalars()
                        if v
                    }
                if cible not in observes:
                    logger.warning(
                        f"ISRC {cible} jamais observé pour le morceau {track_id} "
                        f"(observés : {sorted(observes)}) : non posé"
                    )
                    return []
                for tid in famille:
                    actuel = conn.execute(
                        text("SELECT isrc FROM tracks WHERE id = :tid"), {"tid": tid}
                    ).scalar()
                    if str(actuel or "").strip().upper() == cible:
                        continue
                    conn.execute(
                        text("UPDATE tracks SET isrc = :isrc, updated_at = :now WHERE id = :tid"),
                        {"isrc": cible, "now": datetime.now(), "tid": tid},
                    )
                    self._toucher(conn, tid)
                    changees.append(tid)
            if changees:
                logger.info(f"🔁 ISRC {cible} posé sur {len(changees)} ligne(s) : {changees}")
            return changees
        except SQLAlchemyError as e:
            logger.error(f"Erreur remplacer_isrc (track_id={track_id}): {e}")
            return []

    def record_apple_music(self, track_id: int, apple_music_id: str | None) -> bool:
        """Écrivain DÉDIÉ de la vérification Apple Music (e43, lot B6) : date la
        vérification (iTunes a RÉPONDU) et pose l'ID s'il a concordé — jamais
        ne le remplace. Vaut pour les lignes SŒURS (même `genius_id`) : c'est
        le même enregistrement, comme ses autres identifiants."""
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
                gid = conn.execute(
                    text("SELECT genius_id FROM tracks WHERE id = :id"), {"id": track_id}
                ).scalar()
                cible = "genius_id = :gid" if gid is not None else "id = :id"
                conn.execute(
                    text(
                        "UPDATE tracks SET apple_music_id = COALESCE(apple_music_id, :am), "
                        f"apple_music_checked_at = :now, updated_at = :now WHERE {cible}"
                    ),
                    {"am": apple_music_id, "now": datetime.now(), "id": track_id, "gid": gid},
                )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur record_apple_music (track_id={track_id}): {e}")
            return False

    def clear_track_apple_music_id(self, track_id: int) -> bool:
        """Retire un ID Apple Music posé à tort — pendant de `record_apple_music`
        (lignes SŒURS comprises) : l'ID et la durée `apple_music` qu'il a
        apportée partent, la durée est ré-arbitrée ; la date de vérification
        RESTE (l'ID n'est pas reproposé). Cas d'origine, 2026-10-10 : Booba
        « Cavaliero (Feat. Koba LaD) », version inédite, portait l'ID du titre
        sorti."""
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
                ligne = conn.execute(
                    text("SELECT genius_id, apple_music_id FROM tracks WHERE id = :id"),
                    {"id": track_id},
                ).first()
                gid, vise = (ligne[0], ligne[1]) if ligne is not None else (None, None)
                lignes = [track_id]
                if gid is not None:
                    # Une sœur dont la colonne porte un AUTRE ID garde tout (comme
                    # `clear_track_deezer_id`) : ses observations `apple_music`
                    # viennent du sien (« Gangsta Shit », 2026-11-23 : single chez
                    # Isha, album chez Aketo — le retrait effaçait l'album).
                    lignes = [
                        r[0]
                        for r in conn.execute(
                            text("SELECT id, apple_music_id FROM tracks WHERE genius_id = :g"),
                            {"g": gid},
                        )
                        if r[0] == track_id
                        or r[1] is None
                        or vise is None
                        or str(r[1]) == str(vise)
                    ]
                for tid in lignes:
                    conn.execute(
                        text(
                            "UPDATE tracks SET apple_music_id = NULL, updated_at = :now WHERE id = :t"
                        ),
                        {"t": tid, "now": datetime.now()},
                    )
                    conn.execute(
                        text(
                            "DELETE FROM observations WHERE track_id = :t AND source = 'apple_music'"
                        ),
                        {"t": tid},
                    )
                    self._ecrire_colonnes_discographie(
                        conn, tid, self._arbitrer_discographie(conn, tid, ["duration"])
                    )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur clear_track_apple_music_id (track_id={track_id}): {e}")
            return False
