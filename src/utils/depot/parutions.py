"""Catalogue des parutions (`releases*`, e31) : reconnaître, réunir, relier."""

from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from src.models import ReleaseObservation
from src.utils.certifs_projets import retirer_celles_du_disque_quitte
from src.utils.codes_barres import cle_upc
from src.utils.corrections_fiches import cle_album_apple, parutions_refusees_de
from src.utils.dates import completer, meme_jour
from src.utils.dates_parutions import date_de_parution_retenue
from src.utils.depot.commun import _est_album_repere
from src.utils.forme_parution import parution_compatible
from src.utils.logger import get_logger
from src.utils.positions_disque import position_retenue
from src.utils.projets_en_base import regrouper_en_base
from src.utils.title_matching import cle_album, clean_stored_title, normalize_title
from src.utils.version_descriptors import meme_titre_normalise

logger = get_logger(__name__)


class DepotParutions:
    """Classe mixte de `TrackRepository`. Requiert `self.engine`."""

    # ── Catalogue des parutions (e31) ───────────────────────────────────────

    @staticmethod
    def _release_dates_match(left, right) -> bool:
        """Date stricte sans imposer un type datetime aux données historiques.

        Tolérante aux PRÉCISIONS depuis le 2026-09-22 (« 2018 » désigne le même
        jour que « 2018-01-01 ») : une troncature à 10 caractères ne les
        rapprochait pas.
        """
        if left is None or right is None:
            return False
        return meme_jour(left, right)

    @staticmethod
    def _parutions_refusees(conn, track_id: int) -> set[str]:
        """Les disques dont la fiche a été sortie à la main (refus `parution`,
        `corrections_fiches.cle_parution`)."""
        fiche = conn.execute(
            text(
                "SELECT t.genius_id, t.title, t.album, a.name FROM tracks t "
                "JOIN artists a ON a.id = t.artist_id WHERE t.id = :track_id"
            ),
            {"track_id": track_id},
        ).first()
        if fiche is None:
            return set()
        return parutions_refusees_de(fiche[3], fiche[0], fiche[1], fiche[2])

    def _persist_release_observations(
        self, conn, track_id: int, artist_id: int, observations: list[ReleaseObservation]
    ) -> None:
        refusees = self._parutions_refusees(conn, track_id) if observations else set()
        for observation in observations:
            if observation.scope not in ("own", "appearance"):
                raise ValueError(f"scope de parution inconnu: {observation.scope!r}")
            title = clean_stored_title(observation.title)
            if not title:
                continue
            if normalize_title(title) in refusees:
                # Sortie de ce disque à la main (💿 du panneau) : la page
                # Genius l'y range toujours, le lien ne se repose pas.
                continue
            if observation.rattacher_seulement:
                release_id = self._release_designee(conn, artist_id, title, observation)
                if release_id is None:
                    continue
            else:
                release_id = self._resolve_release_observation(conn, artist_id, title, observation)
            if refusees and self._titre_de_parution(conn, release_id) in refusees:
                # Le disque où l'observation ATTERRIT, par son identifiant, sous
                # un autre titre (SCH « Loup noir (A COLORS SHOW) », 2026-11-14).
                continue
            self._link_track_to_release_conn(conn, release_id, track_id, observation)
        # Une parution confirmée encore sans projet (née à l'instant) : les
        # projets se refont tout de suite, sinon sa nature et ses streams,
        # écrits plus loin dans l'étape, n'auraient où aller (e68).
        if (
            observations
            and conn.execute(
                text(
                    "SELECT 1 FROM releases r JOIN release_tracks rt ON rt.release_id = r.id "
                    "WHERE rt.track_id = :t AND r.status = 'confirmed' AND r.projet_id IS NULL "
                    "LIMIT 1"
                ),
                {"t": track_id},
            ).first()
        ):
            for artiste in self._artistes_des_parutions(conn, track_id):
                regrouper_en_base(conn, artiste)

    @staticmethod
    def _titre_de_parution(conn, release_id: int) -> str:
        titre = conn.execute(
            text("SELECT title FROM releases WHERE id = :r"), {"r": release_id}
        ).scalar()
        return normalize_title(titre or "")

    def _release_par_identifiant(
        self, conn, artist_id: int, observation: ReleaseObservation
    ) -> int | None:
        """La parution que cette source identifie déjà sous cet ID, ou None."""
        if observation.external_release_id is None:
            return None
        row = conn.execute(
            text(
                "SELECT release_id FROM release_identifiers WHERE artist_id = :artist_id "
                "AND source = :source AND external_id = :external_id"
            ),
            {
                "artist_id": artist_id,
                "source": observation.source,
                "external_id": str(observation.external_release_id),
            },
        ).first()
        return int(row[0]) if row else None

    @staticmethod
    def _album_apple_refuse(conn, release_id: int, observation: ReleaseObservation) -> bool:
        """L'album Apple de l'observation a été retiré à la main de cette
        parution (refus `album_apple`, `oublier_parution_apple`).

        Lu dans la transaction : le refus n'était connu que de la recherche par
        code-barres, et les fiches iTunes des pistes reposaient l'album par la
        clé d'identité de la parution (Future : *FUTURE* 2017 revenu sur la
        compilation de 2013 avec dix pistes, 2026-12-22)."""
        if observation.source != "apple_music" or observation.external_release_id is None:
            return False
        parution = conn.execute(
            text(
                "SELECT a.name, r.deezer_album_id FROM releases r "
                "JOIN artists a ON a.id = r.artist_id WHERE r.id = :r"
            ),
            {"r": release_id},
        ).first()
        if parution is None or parution[1] is None:
            return False
        return (
            conn.execute(
                text(
                    "SELECT 1 FROM refus WHERE nature = 'album_apple' AND artiste = :a "
                    "AND valeur = :v"
                ),
                {
                    "a": parution[0],
                    "v": cle_album_apple(parution[1], observation.external_release_id),
                },
            ).first()
            is not None
        )

    def _release_designee(
        self, conn, artist_id: int, title: str, observation: ReleaseObservation
    ) -> int | None:
        """`rattacher_seulement` : la parution que l'ID de la source ou le
        code-barres désigne DÉJÀ, sinon None — jamais une création, jamais un
        rapprochement par le titre (un pressage Discogs sans code-barres commun
        n'est pas une de nos parutions)."""
        release_id = self._release_par_identifiant(conn, artist_id, observation)
        if release_id is not None:
            self._complete_release(conn, release_id, title, observation)
            return release_id
        return self._adopter_par_upc(conn, artist_id, title, observation)

    def _resolve_release_observation(
        self, conn, artist_id: int, title: str, observation: ReleaseObservation
    ) -> int:
        """Résolveur unique : ID fort, métadonnées strictes, sinon suggestion.

        Il ne fait jamais d'équivalence à partir du seul titre. Une observation
        incomplète est conservée comme suggestion distincte afin de rester
        visible et confirmable, pas absorbée silencieusement par un homonyme.
        """
        external_id = (
            str(observation.external_release_id)
            if observation.external_release_id is not None
            else None
        )
        if external_id:
            release_id = self._release_par_identifiant(conn, artist_id, observation)
            if release_id is not None:
                self._complete_release(conn, release_id, title, observation)
                return release_id
            adoptee = self._adopter_par_upc(conn, artist_id, title, observation)
            if adoptee is None:
                adoptee = self._adopter_parution_heritee(conn, artist_id, title, observation)
            if adoptee is not None:
                return adoptee

        # Une date publiée et le même artiste crédité rendent le rapprochement
        # contrôlable. Sans les deux, on ne choisit jamais une parution existante.
        candidate = None
        if observation.confidence == "confirmed" and observation.release_date is not None:
            candidates = (
                conn.execute(
                    text(
                        "SELECT id, title, credited_artist_name, release_date FROM releases "
                        "WHERE artist_id = :artist_id AND scope = :scope AND status = 'confirmed'"
                    ),
                    {"artist_id": artist_id, "scope": observation.scope},
                )
                .mappings()
                .all()
            )
            for row in candidates:
                same_artist = meme_titre_normalise(
                    row["credited_artist_name"], observation.credited_artist_name
                )
                if (
                    meme_titre_normalise(row["title"], title)
                    and same_artist
                    and self._release_dates_match(row["release_date"], observation.release_date)
                    and self._parution_compatible(conn, int(row["id"]), observation)
                    and not self._album_apple_refuse(conn, int(row["id"]), observation)
                ):
                    candidate = row
                    break
        if candidate:
            release_id = int(candidate["id"])
            self._complete_release(conn, release_id, title, observation)
        else:
            status = (
                "confirmed" if external_id or observation.confidence == "confirmed" else "suggested"
            )
            identity = (
                f"{observation.source}:{external_id}"
                if external_id
                else ":".join(
                    (
                        "suggestion",
                        observation.source,
                        observation.scope,
                        normalize_title(title),
                        normalize_title(observation.credited_artist_name or ""),
                        str(observation.release_date or ""),
                    )
                )
            )
            existing = self._parution_de_cle(conn, artist_id, identity)
            if existing and self._album_apple_refuse(conn, int(existing["id"]), observation):
                # Née de cet album Apple, la parution en garde la clé après son
                # retrait : l'album refusé ouvre la sienne, sous une clé à lui.
                identity = f"{identity}:detache"
                existing = self._parution_de_cle(conn, artist_id, identity)
            if existing:
                release_id = int(existing["id"])
                self._complete_release(conn, release_id, title, observation)
            else:
                result = conn.execute(
                    text(
                        "INSERT INTO releases (artist_id, title, credited_artist_name, release_date, record_type, "
                        "deezer_album_id, scope, status, identity_key, upc, created_at, updated_at) "
                        "VALUES (:artist_id, :title, :credited_artist_name, :release_date, :record_type, "
                        ":deezer_album_id, :scope, :status, :identity_key, :upc, :now, :now)"
                    ),
                    {
                        "artist_id": artist_id,
                        "upc": observation.upc,
                        "title": title,
                        "credited_artist_name": observation.credited_artist_name,
                        "release_date": observation.release_date,
                        "record_type": observation.record_type,
                        "deezer_album_id": (
                            int(external_id)
                            if observation.source == "deezer" and external_id
                            else None
                        ),
                        "scope": observation.scope,
                        "status": status,
                        "identity_key": identity,
                        "now": datetime.now(),
                    },
                )
                release_id = int(result.lastrowid)
        if external_id:
            conn.execute(
                text(
                    "INSERT OR IGNORE INTO release_identifiers "
                    "(release_id, artist_id, source, external_id, created_at) "
                    "VALUES (:release_id, :artist_id, :source, :external_id, :now)"
                ),
                {
                    "release_id": release_id,
                    "artist_id": artist_id,
                    "source": observation.source,
                    "external_id": external_id,
                    "now": datetime.now(),
                },
            )
        return release_id

    @staticmethod
    def _parution_de_cle(conn, artist_id: int, identity: str):
        return (
            conn.execute(
                text(
                    "SELECT id FROM releases WHERE artist_id = :artist_id "
                    "AND identity_key = :identity_key"
                ),
                {"artist_id": artist_id, "identity_key": identity},
            )
            .mappings()
            .one_or_none()
        )

    def _adopter_par_upc(
        self, conn, artist_id: int, title: str, observation: ReleaseObservation
    ) -> int | None:
        """La parution qui porte DÉJÀ ce code-barres (e54) : même édition, quel
        que soit l'ID que lui donne cette source — « A V L D » / « AVLD », deux
        ID Deezer pour un UPC (2026-10-14), ou une édition Discogs/MusicBrainz
        face à sa parution Deezer. La source y ajoute son identifiant.

        Comparé par CLÉ (`codes_barres.cle_upc`) : Deezer écrit l'UPC-A à 12
        chiffres (« 859733291991 »), Discogs et MusicBrainz l'EAN-13 avec le 0
        de tête — le même code."""
        cle = cle_upc(observation.upc)
        if not cle:
            return None
        row = conn.execute(
            text(
                "SELECT id FROM releases WHERE artist_id = :a AND LTRIM(upc, '0') = :cle "
                "AND status = 'confirmed' ORDER BY id LIMIT 1"
            ),
            {"a": artist_id, "cle": cle},
        ).first()
        if row is None:
            return None
        release_id = int(row[0])
        self._complete_release(conn, release_id, title, observation)
        if observation.external_release_id is None:
            return release_id
        conn.execute(
            text(
                "INSERT OR IGNORE INTO release_identifiers "
                "(release_id, artist_id, source, external_id, created_at) "
                "VALUES (:release_id, :artist_id, :source, :external_id, :now)"
            ),
            {
                "release_id": release_id,
                "artist_id": artist_id,
                "source": observation.source,
                "external_id": str(observation.external_release_id),
                "now": datetime.now(),
            },
        )
        return release_id

    def fusionner_parutions_meme_upc(
        self, *, appliquer: bool = False, artist_id: int | None = None
    ) -> list[dict[str, Any]]:
        """Réunit les parutions d'un artiste qui portent le MÊME code-barres.

        e54 empêche les nouveaux doublons ; ceux d'avant restent deux parutions
        (« A V L D » / « AVLD » de SDM : UPC 859733291991 sous deux ID Deezer,
        une seconde livraison du même distributeur — Apple fait pareil, le
        second album « distribution exclusive ADA France »). Ce n'est pas une
        autre édition : la plus ancienne parution garde tout — identifiants,
        liens (place la plus sûre, `positions_disque`), preuves — et la date la
        plus ancienne ; l'autre disparaît. Comparé par clé (`cle_upc`).

        Rend `[{artist_id, garde, absorbees: [(id, titre)], titre}]` ; n'écrit
        qu'avec `appliquer`, en une transaction. `artist_id` : ce seul artiste
        (fin d'étape discographie, `discographie.regrouper_projets`)."""
        with self.engine.begin() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT id, artist_id, title, upc FROM releases "
                        "WHERE upc IS NOT NULL AND status = 'confirmed' "
                        "AND (:artiste IS NULL OR artist_id = :artiste) ORDER BY artist_id, id"
                    ),
                    {"artiste": artist_id},
                )
                .mappings()
                .all()
            )
            groupes: dict[tuple[int, str], list] = {}
            for r in rows:
                cle = cle_upc(r["upc"])
                if cle:
                    groupes.setdefault((int(r["artist_id"]), cle), []).append(r)
            plan = [
                {
                    "artist_id": artist_id,
                    "garde": int(g[0]["id"]),
                    "titre": g[0]["title"],
                    "absorbees": [(int(r["id"]), r["title"]) for r in g[1:]],
                }
                for (artist_id, _cle), g in groupes.items()
                if len(g) > 1
            ]
            if appliquer:
                for fusion in plan:
                    for absorbee, _titre in fusion["absorbees"]:
                        self._absorber_parution(conn, fusion["garde"], absorbee)
        return plan

    def _absorber_parution(self, conn, garde: int, absorbee: int) -> None:
        now = datetime.now()
        conn.execute(
            text("UPDATE OR IGNORE release_identifiers SET release_id = :g WHERE release_id = :a"),
            {"g": garde, "a": absorbee},
        )
        conn.execute(text("DELETE FROM release_identifiers WHERE release_id = :a"), {"a": absorbee})
        liens = (
            conn.execute(
                text(
                    "SELECT id, track_id, disc_number, track_number, position_source, "
                    "position_brute FROM release_tracks WHERE release_id = :a"
                ),
                {"a": absorbee},
            )
            .mappings()
            .all()
        )
        for lien in liens:
            garde_lien = (
                conn.execute(
                    text(
                        "SELECT id, disc_number, track_number, position_source, position_brute "
                        "FROM release_tracks WHERE release_id = :g AND track_id = :t"
                    ),
                    {"g": garde, "t": lien["track_id"]},
                )
                .mappings()
                .first()
            )
            if garde_lien is None:
                conn.execute(
                    text("UPDATE release_tracks SET release_id = :g WHERE id = :id"),
                    {"g": garde, "id": lien["id"]},
                )
                continue
            connue = (
                garde_lien["disc_number"],
                garde_lien["track_number"],
                garde_lien["position_source"],
            )
            observee = (lien["disc_number"], lien["track_number"], lien["position_source"])
            retenue = position_retenue(connue if connue[1] is not None else None, observee)
            brute = (
                lien["position_brute"]
                if retenue == observee and observee[1] is not None
                else garde_lien["position_brute"]
            )
            conn.execute(
                text(
                    "UPDATE release_tracks SET disc_number = :d, track_number = :n, "
                    "position_source = :s, position_brute = :b, updated_at = :now WHERE id = :id"
                ),
                {
                    "d": retenue[0],
                    "n": retenue[1],
                    "s": retenue[2],
                    "b": brute,
                    "now": now,
                    "id": garde_lien["id"],
                },
            )
            conn.execute(
                text(
                    "UPDATE OR IGNORE release_track_sources SET release_track_id = :g "
                    "WHERE release_track_id = :a"
                ),
                {"g": garde_lien["id"], "a": lien["id"]},
            )
            conn.execute(
                text("DELETE FROM release_track_sources WHERE release_track_id = :a"),
                {"a": lien["id"]},
            )
            conn.execute(text("DELETE FROM release_tracks WHERE id = :a"), {"a": lien["id"]})
        a = (
            conn.execute(
                text(
                    "SELECT title, credited_artist_name, release_date, record_type, "
                    "deezer_album_id, upc FROM releases WHERE id = :a"
                ),
                {"a": absorbee},
            )
            .mappings()
            .one()
        )
        conn.execute(
            text(
                "UPDATE releases SET deezer_album_id = COALESCE(deezer_album_id, :dz) "
                "WHERE id = :g"
            ),
            {"dz": a["deezer_album_id"], "g": garde},
        )
        self._complete_release(
            conn,
            garde,
            a["title"],
            ReleaseObservation(
                title=a["title"],
                source="fusion",
                credited_artist_name=a["credited_artist_name"],
                release_date=a["release_date"],
                record_type=a["record_type"],
                upc=a["upc"],
            ),
        )
        artiste = conn.execute(
            text("SELECT artist_id FROM releases WHERE id = :a"), {"a": absorbee}
        ).scalar()
        conn.execute(text("DELETE FROM releases WHERE id = :a"), {"a": absorbee})
        # L'édition absorbée pouvait être la référence d'un projet (e67).
        if artiste is not None:
            regrouper_en_base(conn, artiste)

    def _adopter_parution_heritee(
        self, conn, artist_id: int, title: str, observation: ReleaseObservation
    ) -> int | None:
        """La parution que `tracks.album` connaissait déjà, sous son titre.

        e31 a créé une parution `legacy:` par album de la base ; sans cette
        adoption, la première observation Deezer d'un album CONNU en ouvrait une
        seconde (mesuré le 2026-09-22 : 53 titres en double, « Matrix » de
        Josman sous `legacy:` ET `deezer:`). N'adopte qu'une parution que cette
        source n'identifie pas encore : deux éditions Deezer d'un même titre
        restent deux parutions. Le `scope` hérité (toujours `own`, le backfill
        ne pouvait pas savoir) prend celui de l'observation.
        """
        rows = (
            conn.execute(
                text(
                    "SELECT r.id, r.title FROM releases r WHERE r.artist_id = :artist_id "
                    "AND r.status = 'confirmed' AND NOT EXISTS (SELECT 1 FROM release_identifiers ri "
                    "WHERE ri.release_id = r.id AND ri.source = :source) ORDER BY r.id"
                ),
                {"artist_id": artist_id, "source": observation.source},
            )
            .mappings()
            .all()
        )
        cle = cle_album(title)
        for row in rows:
            if cle_album(row["title"]) != cle:
                continue
            if not self._parution_compatible(conn, int(row["id"]), observation):
                continue
            if self._album_apple_refuse(conn, int(row["id"]), observation):
                continue
            release_id = int(row["id"])
            params = {"id": release_id, "scope": observation.scope, "now": datetime.now()}
            if observation.source == "deezer" and observation.external_release_id is not None:
                params["deezer_album_id"] = int(observation.external_release_id)
                conn.execute(
                    text(
                        "UPDATE releases SET scope = :scope, deezer_album_id = "
                        "COALESCE(deezer_album_id, :deezer_album_id), updated_at = :now WHERE id = :id"
                    ),
                    params,
                )
            else:
                conn.execute(
                    text("UPDATE releases SET scope = :scope, updated_at = :now WHERE id = :id"),
                    params,
                )
            self._complete_release(conn, release_id, title, observation)
            conn.execute(
                text(
                    "INSERT OR IGNORE INTO release_identifiers "
                    "(release_id, artist_id, source, external_id, created_at) "
                    "VALUES (:release_id, :artist_id, :source, :external_id, :now)"
                ),
                {
                    "release_id": release_id,
                    "artist_id": artist_id,
                    "source": observation.source,
                    "external_id": str(observation.external_release_id),
                    "now": datetime.now(),
                },
            )
            return release_id
        return None

    @staticmethod
    def _parution_compatible(conn, release_id: int, observation: ReleaseObservation) -> bool:
        """Une parution rapprochée par le TITRE peut-elle être cette édition ?

        Le titre seul ne fait pas l'édition : le single « Vinyl Days » de Logic
        (Deezer, 1 piste) avait adopté la parution de l'album Genius du même
        nom (28 pistes), puis lui avait donné son code-barres et son type
        (9 parutions le 2026-11-13, 📀 `meme_place`). Refusée : une parution
        qui a déjà plus de pistes que l'édition observée n'en compte, un
        single face à un album / EP déclaré, et l'inverse."""
        return parution_compatible(
            *DepotParutions._forme_de_parution(conn, release_id),
            observation.record_type,
            observation.nb_pistes,
        )

    @staticmethod
    def _forme_de_parution(conn, release_id: int) -> tuple[str | None, int]:
        row = conn.execute(
            text(
                "SELECT r.record_type, (SELECT COUNT(*) FROM release_tracks rt "
                "WHERE rt.release_id = r.id) FROM releases r WHERE r.id = :id"
            ),
            {"id": release_id},
        ).first()
        return (row[0], int(row[1] or 0)) if row else (None, 0)

    def _complete_release(
        self, conn, release_id: int, title: str, observation: ReleaseObservation
    ) -> None:
        # Une PARUTION a une date, et c'est la plus ancienne vue qui fait foi.
        # Le `COALESCE` gardait la PREMIÈRE arrivée, ce qui dépendait de l'ordre
        # des observations : un repressage rencontré avant l'édition d'origine
        # figeait sa date. (Ne pas confondre avec la date du MORCEAU : celle-ci
        # décrit l'édition, celle-là l'enregistrement.)
        date = observation.release_date
        if date is not None:
            connue = conn.execute(
                text("SELECT release_date FROM releases WHERE id = :id"), {"id": release_id}
            ).scalar()
            if connue is not None:
                date = completer(date_de_parution_retenue(date, connue)) or date
        conn.execute(
            text(
                "UPDATE releases SET credited_artist_name = COALESCE(:credited_artist_name, credited_artist_name), "
                "release_date = COALESCE(:release_date, release_date), "
                "record_type = COALESCE(:record_type, record_type), "
                "upc = COALESCE(upc, :upc), updated_at = :now WHERE id = :id"
            ),
            {
                "id": release_id,
                "upc": observation.upc,
                "credited_artist_name": observation.credited_artist_name,
                "release_date": date,
                "record_type": observation.record_type,
                "now": datetime.now(),
            },
        )

    @staticmethod
    def _position_du_lien(conn, release_id: int, track_id: int, observee) -> tuple:
        """`(disque, numéro, source)` à écrire sur le lien : une position n'est
        remplacée que par une source au moins aussi sûre (e52) — le `COALESCE`
        laissait la dernière écriture l'emporter, un numéro Genius pouvait
        écraser celui de Deezer."""
        connue = conn.execute(
            text(
                "SELECT disc_number, track_number, position_source FROM release_tracks "
                "WHERE release_id = :r AND track_id = :t"
            ),
            {"r": release_id, "t": track_id},
        ).first()
        return position_retenue(tuple(connue) if connue else None, observee)

    def _link_track_to_release_conn(
        self, conn, release_id: int, track_id: int, observation: ReleaseObservation
    ) -> None:
        now = datetime.now()
        observee = (observation.disc_number, observation.track_number, observation.source)
        disc, numero, source_position = self._position_du_lien(conn, release_id, track_id, observee)
        # Le libellé brut SUIT la place retenue, comme le disque suit le numéro.
        remplace = (
            observation.track_number is not None and (disc, numero, source_position) == observee
        )
        conn.execute(
            text(
                "INSERT INTO release_tracks (release_id, track_id, disc_number, track_number, source, matched_by, "
                "external_track_id, position_source, position_brute, created_at, updated_at) VALUES "
                "(:release_id, :track_id, :disc_number, :track_number, :source, :matched_by, "
                ":external_track_id, :position_source, :position_brute, :now, :now) "
                "ON CONFLICT(release_id, track_id) DO UPDATE SET "
                "disc_number = excluded.disc_number, track_number = excluded.track_number, "
                "position_source = excluded.position_source, "
                "position_brute = CASE WHEN :remplace THEN excluded.position_brute "
                "ELSE release_tracks.position_brute END, "
                "updated_at = excluded.updated_at"
            ),
            {
                "release_id": release_id,
                "track_id": track_id,
                "disc_number": disc,
                "track_number": numero,
                "position_source": source_position,
                "position_brute": observation.position_brute if remplace else None,
                "remplace": int(remplace),
                "source": observation.source,
                "matched_by": observation.confidence,
                "external_track_id": (
                    str(observation.external_track_id)
                    if observation.external_track_id is not None
                    else None
                ),
                "now": now,
            },
        )
        link = (
            conn.execute(
                text(
                    "SELECT id FROM release_tracks WHERE release_id = :release_id AND track_id = :track_id"
                ),
                {"release_id": release_id, "track_id": track_id},
            )
            .mappings()
            .one()
        )
        conn.execute(
            text(
                "INSERT OR IGNORE INTO release_track_sources "
                "(release_track_id, source, external_track_id, matched_by, created_at) "
                "VALUES (:release_track_id, :source, :external_track_id, :matched_by, :now)"
            ),
            {
                "release_track_id": link["id"],
                "source": observation.source,
                "external_track_id": (
                    str(observation.external_track_id)
                    if observation.external_track_id is not None
                    else None
                ),
                "matched_by": observation.confidence,
                "now": now,
            },
        )

    def record_release_observations(
        self, track_id: int, observations: list[ReleaseObservation]
    ) -> None:
        """Verse des observations sur une fiche existante sans la resauvegarder.

        Utile quand un détecteur reconnaît une fiche déjà enrichie : il ne doit
        pas effacer/réécrire ses crédits pour ajouter une seule appartenance.
        """
        if not observations:
            return
        with self.engine.begin() as conn:
            row = (
                conn.execute(
                    text("SELECT artist_id FROM tracks WHERE id = :track_id"),
                    {"track_id": track_id},
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                raise ValueError(f"Morceau introuvable: {track_id}")
            self._persist_release_observations(conn, track_id, int(row["artist_id"]), observations)

    def set_track_reference_release(self, track_id: int, release_id: int) -> bool:
        """Choisit explicitement l'album repère, sans toucher aux autres liens.
        Par `_ecrire` : l'album entre dans le total YTM (`_videos_exclues`)."""
        try:
            with self._ecrire() as conn:
                self._toucher(conn, track_id)
                row = (
                    conn.execute(
                        text(
                            "SELECT r.title FROM releases r JOIN release_tracks rt ON rt.release_id = r.id "
                            "WHERE r.id = :release_id AND rt.track_id = :track_id"
                        ),
                        {"release_id": release_id, "track_id": track_id},
                    )
                    .mappings()
                    .one_or_none()
                )
                if row is None:
                    raise ValueError("Cette parution ne contient pas ce morceau")
                conn.execute(
                    text(
                        "UPDATE tracks SET album = :album, album_override = 1 WHERE id = :track_id"
                    ),
                    {"album": row["title"], "track_id": track_id},
                )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur set_track_reference_release({track_id}, {release_id}): {e}")
            return False

    def confirm_release_suggestion(self, track_id: int, release_id: int) -> bool:
        """Rend une proposition visible dans le catalogue, après geste humain."""
        try:
            with self.engine.begin() as conn:
                result = conn.execute(
                    text(
                        "UPDATE releases SET status = 'confirmed', updated_at = :now "
                        "WHERE id = :release_id AND status = 'suggested' AND EXISTS ("
                        "SELECT 1 FROM release_tracks WHERE release_id = releases.id "
                        "AND track_id = :track_id)"
                    ),
                    {"release_id": release_id, "track_id": track_id, "now": datetime.now()},
                )
                return result.rowcount == 1
        except SQLAlchemyError as e:
            logger.error(f"Erreur confirm_release_suggestion({release_id}): {e}")
            return False

    def get_track_releases(self, track_id: int) -> list[dict[str, Any]]:
        """Parutions d'une fiche, `own` puis apparitions externes."""
        try:
            with self.engine.connect() as conn:
                rows = (
                    conn.execute(
                        text(
                            "SELECT r.id, r.title, r.credited_artist_name, r.release_date, r.record_type, "
                            "r.deezer_album_id, r.scope, r.status, rt.disc_number, rt.track_number, rt.source, rt.matched_by "
                            "FROM release_tracks rt JOIN releases r ON r.id = rt.release_id "
                            "WHERE rt.track_id = :track_id "
                            "ORDER BY CASE r.scope WHEN 'own' THEN 0 ELSE 1 END, r.release_date, r.title"
                        ),
                        {"track_id": track_id},
                    )
                    .mappings()
                    .all()
                )
            return [dict(row) for row in rows]
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_track_releases({track_id}): {e}")
            return []

    def get_deezer_release_links(self, artist_id: int) -> set[tuple[int, int]]:
        """`(id d'album Deezer, track_id)` déjà rattachés — ce que `classer`
        n'a pas à reproposer (un candidat confirmé revenait à chaque run)."""
        try:
            with self.engine.connect() as conn:
                rows = conn.execute(
                    text(
                        "SELECT ri.external_id, rt.track_id FROM release_identifiers ri "
                        "JOIN release_tracks rt ON rt.release_id = ri.release_id "
                        "WHERE ri.artist_id = :artist_id AND ri.source = 'deezer'"
                    ),
                    {"artist_id": artist_id},
                ).all()
            return {(int(ext), int(tid)) for ext, tid in rows}
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_deezer_release_links({artist_id}): {e}")
            return set()

    def track_ids_avec_parution(self, artist_id: int, source: str) -> set[int]:
        """Fiches de l'artiste qu'une SOURCE a déjà rattachées à une parution
        (`release_track_sources`) — ce qu'une relecture n'a pas à refaire."""
        with self.engine.connect() as conn:
            return set(
                conn.execute(
                    text(
                        "SELECT DISTINCT rt.track_id FROM release_track_sources s "
                        "JOIN release_tracks rt ON rt.id = s.release_track_id "
                        "JOIN tracks t ON t.id = rt.track_id "
                        "WHERE t.artist_id = :a AND s.source = :s"
                    ),
                    {"a": artist_id, "s": source},
                ).scalars()
            )

    def get_artist_positions(self, artist_id: int) -> dict[int, list[dict[str, Any]]]:
        """`{track_id: [{release_id, title, disc_number, track_number,
        position_source}]}` des fiches de l'artiste, liens NUMÉROTÉS seuls —
        le panneau « À trancher » en tire la preuve d'appoint d'un 👯
        (`positions_disque.appoint_emplacement`)."""
        try:
            with self.engine.connect() as conn:
                rows = (
                    conn.execute(
                        text(
                            "SELECT rt.track_id, rt.release_id, r.title, rt.disc_number, "
                            "rt.track_number, rt.position_source "
                            "FROM release_tracks rt JOIN releases r ON r.id = rt.release_id "
                            "JOIN tracks t ON t.id = rt.track_id "
                            "WHERE t.artist_id = :a AND rt.track_number IS NOT NULL"
                        ),
                        {"a": artist_id},
                    )
                    .mappings()
                    .all()
                )
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_artist_positions({artist_id}): {e}")
            return {}
        positions: dict[int, list[dict[str, Any]]] = {}
        for row in rows:
            ligne = dict(row)
            positions.setdefault(ligne.pop("track_id"), []).append(ligne)
        return positions

    def get_release_tracks_for_artist(
        self, artist_id: int, *, scope: str = "own"
    ) -> list[dict[str, Any]]:
        """Matrice parution → fiche pour la vue Albums, sans dupliquer les fiches."""
        try:
            with self.engine.connect() as conn:
                rows = (
                    conn.execute(
                        text(
                            "SELECT r.id AS release_id, r.title, r.credited_artist_name, r.release_date, "
                            "r.record_type, r.deezer_album_id, r.scope, r.status, rt.track_id, rt.disc_number, rt.track_number, "
                            # (e67) Le projet de l'édition : la vue Albums montre
                            # un disque, pas chacune de ses éditions.
                            "r.projet_id, p.titre AS projet_titre "
                            "FROM releases r JOIN release_tracks rt ON rt.release_id = r.id "
                            "LEFT JOIN projets p ON p.id = r.projet_id "
                            "WHERE r.artist_id = :artist_id AND r.scope = :scope AND r.status = 'confirmed' "
                            "ORDER BY r.release_date, r.title, rt.disc_number, rt.track_number"
                        ),
                        {"artist_id": artist_id, "scope": scope},
                    )
                    .mappings()
                    .all()
                )
            return [dict(row) for row in rows]
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_release_tracks_for_artist({artist_id}): {e}")
            return []

    def unlink_track_from_release(
        self,
        release_id: int,
        track_id: int,
        *,
        replacement_release_id: int | None = None,
        clear_reference: bool = False,
    ) -> str:
        """Retire un lien en protégeant l'album de référence historique.

        Retourne `removed`, `needs_replacement` ou `missing`. L'appelant doit
        confirmer explicitement un remplacement : ne jamais laisser une simple
        suppression de compilation réécrire silencieusement `tracks.album`.
        Par `_ecrire` : l'album repère entre dans le total YTM (`_videos_exclues`).
        Les certifs d'album du disque quitté partent avec le lien.
        """
        try:
            with self._ecrire() as conn:
                self._toucher(conn, track_id)
                current = (
                    conn.execute(
                        text(
                            "SELECT t.album, r.title FROM tracks t JOIN release_tracks rt "
                            "ON rt.track_id = t.id JOIN releases r ON r.id = rt.release_id "
                            "WHERE t.id = :track_id AND r.id = :release_id"
                        ),
                        {"track_id": track_id, "release_id": release_id},
                    )
                    .mappings()
                    .first()
                )
                if current is None:
                    return "missing"
                is_reference = _est_album_repere(current["album"], current["title"])
                if is_reference and replacement_release_id is None and not clear_reference:
                    return "needs_replacement"
                if replacement_release_id is not None:
                    replacement = (
                        conn.execute(
                            text(
                                "SELECT r.title FROM releases r JOIN release_tracks rt ON rt.release_id = r.id "
                                "WHERE r.id = :release_id AND rt.track_id = :track_id"
                            ),
                            {"release_id": replacement_release_id, "track_id": track_id},
                        )
                        .mappings()
                        .first()
                    )
                    if replacement is None:
                        raise ValueError("La parution de remplacement ne contient pas ce morceau")
                    # Quitter un autre disque que le repère ne le déplace pas :
                    # 8 fiches de *Héra* sorties de « XX5 » passaient à sa
                    # réédition (Georgio, 2026-11-25).
                    if is_reference:
                        conn.execute(
                            text(
                                "UPDATE tracks SET album = :album, album_override = 1 "
                                "WHERE id = :track_id"
                            ),
                            {"album": replacement["title"], "track_id": track_id},
                        )
                elif is_reference and clear_reference:
                    conn.execute(
                        text(
                            "UPDATE tracks SET album = NULL, album_override = 1 WHERE id = :track_id"
                        ),
                        {"track_id": track_id},
                    )
                conn.execute(
                    text(
                        "DELETE FROM release_track_sources WHERE release_track_id IN (SELECT id "
                        "FROM release_tracks WHERE release_id = :release_id AND track_id = :track_id)"
                    ),
                    {"release_id": release_id, "track_id": track_id},
                )
                conn.execute(
                    text(
                        "DELETE FROM release_tracks WHERE release_id = :release_id AND track_id = :track_id"
                    ),
                    {"release_id": release_id, "track_id": track_id},
                )
                retirer_celles_du_disque_quitte(conn, track_id, release_id)
            return "removed"
        except SQLAlchemyError as e:
            logger.error(f"Erreur unlink_track_from_release({release_id}, {track_id}): {e}")
            return "missing"
