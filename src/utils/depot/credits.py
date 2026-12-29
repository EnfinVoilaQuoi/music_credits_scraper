"""Crédits d'une fiche (`credits`)."""

from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from src.models import Credit
from src.models.track import CreditRole
from src.persistence.schema import credits
from src.utils.credit_normalize import cle_de_doublon
from src.utils.credit_sources import ecrire as ecrire_confirmations
from src.utils.credit_sources import ecrire_graphies, lire_graphies
from src.utils.credit_sources import lire as lire_confirmations
from src.utils.graphies_personnes import cle_de_refus
from src.utils.logger import get_logger
from src.utils.track_soeurs import effacer_chez_les_soeurs, ids_soeurs

logger = get_logger(__name__)


_COLONNES_D_UN_CREDIT = (
    "name",
    "role",
    "role_detail",
    "tracks",
    "source",
    "confirme_par",
    "graphies",
    "genius_artist_id",
)


class DepotCredits:
    """Classe mixte de `TrackRepository`. Requiert `self.engine`."""

    def _save_credit(self, conn, track_id: int, credit: Credit):
        """Sauvegarde un crédit (connexion Core fournie par l'appelant)."""
        try:
            self._inserer_credit(conn, track_id, credit)
        except SQLAlchemyError as e:
            # Un crédit perdu ne doit pas arrêter la sauvegarde du morceau, mais il
            # doit se VOIR : `logger.debug` n'atteint aucun fichier de log (handler
            # à INFO), la perte était donc silencieuse.
            logger.warning(f"Crédit non sauvegardé ({credit.name}): {e}")

    @staticmethod
    def _inserer_credit(conn, track_id: int, credit: Credit) -> None:
        """Écrit la ligne d'un crédit ; lève si elle ne passe pas."""
        conn.execute(
            text(
                "INSERT INTO credits "
                "(track_id, name, role, role_detail, tracks, source, confirme_par, graphies, "
                "genius_artist_id) "
                "VALUES (:track_id, :name, :role, :role_detail, :tracks, :source, "
                ":confirme_par, :graphies, :genius_artist_id)"
            ),
            {"track_id": track_id, **DepotCredits._ligne_de_credit(credit)},
        )

    @staticmethod
    def _ligne_de_credit(credit: Credit) -> dict:
        """Les colonnes d'un crédit, telles qu'elles s'écrivent."""
        role = credit.role
        return {
            "name": credit.name,
            "role": role if isinstance(role, str) else role.value,
            "role_detail": credit.role_detail,
            "tracks": credit.tracks,
            "source": credit.source,
            "confirme_par": ecrire_confirmations(credit.confirmations, credit.source),
            "graphies": ecrire_graphies(credit.graphies, credit.sources, credit.name),
            "genius_artist_id": credit.genius_artist_id,
        }

    def _remplacer_credits_de_la_fiche(self, conn, track_id: int, voulus: list[Credit]) -> bool:
        """Les crédits de la fiche deviennent `voulus`, en n'écrivant que la
        DIFFÉRENCE. Rend `True` si une ligne a bougé.

        Tout était effacé puis réinséré à chaque sauvegarde : 469 lignes pour 40
        fiches inchangées (A12 de la revue du 2026-12-22)."""
        en_base: dict[tuple, list[int]] = {}
        for r in conn.execute(select(credits).where(credits.c.track_id == track_id)).mappings():
            en_base.setdefault(tuple(r[c] for c in _COLONNES_D_UN_CREDIT), []).append(r["id"])
        a_ecrire = []
        for credit in voulus:
            ligne = self._ligne_de_credit(credit)
            deja = en_base.get(tuple(ligne[c] for c in _COLONNES_D_UN_CREDIT))
            if deja:
                deja.pop()
            else:
                a_ecrire.append(credit)
        # Les retraits d'abord : un crédit dont seule la source change garde sa clé.
        perimes = [i for ids in en_base.values() for i in ids]
        if perimes:
            conn.execute(credits.delete().where(credits.c.id.in_(perimes)))
        for credit in a_ecrire:
            self._save_credit(conn, track_id, credit)
        return bool(perimes or a_ecrire)

    def _get_track_credits(self, conn, track_id: int) -> list[Credit]:
        """Récupère les crédits d'un morceau (connexion Core fournie par l'appelant)."""
        try:
            rows = conn.execute(select(credits).where(credits.c.track_id == track_id)).mappings()
            return [c for r in rows if (c := self._credit_depuis_ligne(r)) is not None]
        except (SQLAlchemyError, KeyError, ValueError, TypeError) as e:
            # `warning`, pas `debug` : une lecture qui casse rendrait des
            # morceaux SANS crédit sans aucune trace dans les fichiers de log.
            logger.warning(f"Erreur _get_track_credits (track_id={track_id}): {e}")
            return []

    def _credits_by_artist(self, conn, artist_id: int) -> dict[int, list[Credit]]:
        """Crédits de tous les morceaux d'un artiste, en UNE requête (pas de N+1),
        dans l'ordre que rendait la lecture par morceau (celui de l'index unique
        `(track_id, name, role, role_detail)`, que SQLite y parcourait)."""
        par_track: dict[int, list[Credit]] = {}
        try:
            rows = conn.execute(
                text(
                    "SELECT c.* FROM credits c JOIN tracks t ON t.id = c.track_id "
                    "WHERE t.artist_id = :aid "
                    "ORDER BY c.track_id, c.name, c.role, c.role_detail, c.id"
                ),
                {"aid": artist_id},
            ).mappings()
            for r in rows:
                credit = self._credit_depuis_ligne(r)
                if credit is not None:
                    par_track.setdefault(r["track_id"], []).append(credit)
        except (SQLAlchemyError, KeyError, ValueError, TypeError) as e:
            logger.warning(f"Erreur _credits_by_artist (artist_id={artist_id}): {e}")
        return par_track

    @staticmethod
    def _credit_depuis_ligne(row) -> Credit | None:
        """Une ligne `credits` → `Credit` (None si nom ou rôle manquant)."""
        name = row["name"]
        role_str = row["role"]
        if not (name and role_str):
            return None
        # Conversion du rôle string vers enum
        try:
            role = CreditRole(role_str)
        except ValueError:
            # Une valeur d'enum inconnue en base est le symptôme
            # « clé masquée » (2026-09-03) : elle doit se voir.
            logger.warning(
                f"Rôle de crédit inconnu en base : {role_str!r} "
                f"(track_id={row['track_id']}) — classé OTHER"
            )
            role = CreditRole.OTHER
        return Credit(
            name=str(name),
            role=role,
            role_detail=row["role_detail"],
            tracks=row["tracks"],
            # `legacy` et non « genius » : une source absente ne
            # s'invente pas (un rescrape Genius purgerait la ligne
            # comme la sienne). 0 ligne concernée au 2026-09-24.
            source=str(row["source"] or "legacy"),
            confirmations=lire_confirmations(row.get("confirme_par")),
            graphies=lire_graphies(row.get("graphies")),
            genius_artist_id=row.get("genius_artist_id"),
        )

    def remplacer_credits(self, changements: dict[int, tuple[list, list]]) -> tuple[int, int]:
        """`{track_id: (retirer, ajouter)}` (des `Credit`), en UNE transaction :
        un reclassement à demi appliqué ne se décrirait pas. Une ligne à retirer
        se désigne par sa clé de table (nom, rôle, détail).

        Écrivain de `scripts/reclass_credit_roles.py`, qui décide pour CHAQUE
        ligne d'une famille : rien n'est propagé aux sœurs ici. Une erreur lève
        et annule tout. Rend (lignes retirées, lignes ajoutées)."""
        retires = ajoutes = 0
        with self.engine.begin() as conn:
            for track_id, (retirer, ajouter) in changements.items():
                for c in retirer:
                    role = c.role if isinstance(c.role, str) else c.role.value
                    retires += conn.execute(
                        text(
                            "DELETE FROM credits WHERE track_id = :t AND name = :n AND role = :r "
                            "AND IFNULL(role_detail, '') = :d"
                        ),
                        {"t": track_id, "n": c.name, "r": role, "d": c.role_detail or ""},
                    ).rowcount
                for c in ajouter:
                    self._inserer_credit(conn, track_id, c)
                    ajoutes += 1
        logger.info(f"🔁 Crédits remplacés : {retires} ligne(s) retirée(s), {ajoutes} ajoutée(s)")
        return retires, ajoutes

    def reclasser_credits_d_album(self) -> int:
        """Rejoue `map_role` sur le libellé gardé des crédits d'ALBUM Genius
        (`genius_album_credits.libelle`). Rend le nombre de lignes changées."""
        from src.utils.credit_roles import map_role

        n = 0
        with self.engine.begin() as conn:
            for cid, role, detail, libelle in conn.execute(
                text("SELECT id, role, role_detail, libelle FROM genius_album_credits")
            ).fetchall():
                neuf = map_role(libelle).value
                neuf_detail = libelle if neuf == "Other" else None
                if (neuf, neuf_detail) == (role, detail):
                    continue
                n += conn.execute(
                    text(
                        "UPDATE OR IGNORE genius_album_credits SET role = :r, role_detail = :d "
                        "WHERE id = :i"
                    ),
                    {"r": neuf, "d": neuf_detail, "i": cid},
                ).rowcount
        return n

    def retirer_credits_herites(self, track_id: int, cles) -> int:
        """Retire des crédits HÉRITÉS précis `(nom, rôle)` (`source='heritage'`)
        d'une fiche de version, sœurs comprises — l'héritage d'aujourd'hui ne
        les poserait plus (`version_heritage.credits_herites_perimes`). Le même
        crédit venu d'une autre source reste (une ligne par source). Sans le
        retrait chez les sœurs, l'union de `synchroniser_soeurs` le rendrait.
        Rend le nombre de lignes retirées."""
        cles = [(nom, role) for nom, role in cles]
        total = [0]
        if not cles:
            return 0
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)

                def retirer(tid: int) -> None:
                    for nom, role in cles:
                        total[0] += conn.execute(
                            text(
                                "DELETE FROM credits WHERE track_id = :t AND source = 'heritage' "
                                "AND name = :n AND role = :r"
                            ),
                            {"t": tid, "n": nom, "r": role},
                        ).rowcount

                retirer(track_id)
                effacer_chez_les_soeurs(conn, track_id, retirer)
            return total[0]
        except SQLAlchemyError as e:
            logger.error(f"Erreur retirer_credits_herites({track_id}): {e}")
            return 0

    def forget_credit(self, track_id: int, name: str, role: str) -> int:
        """Retire un crédit (nom normalisé + rôle), toutes sources, sur la fiche ET
        ses lignes sœurs (l'union le rendrait). Rend le nombre de lignes retirées
        sur la fiche. Sa MÉMOIRE est `corrections_fiches.credits_refuses` :
        sans elle, la source le reposerait au prochain run."""
        try:
            with self.engine.begin() as conn:
                # Toutes les graphies de la personne (« Lucci » = « Lucci’ (FRA) ») :
                # le juge du refus qui suit (`credits_refuses_des_lignes`).
                # Une graphie fondue dans une autre ne retire que ses propres lignes.
                cle = cle_de_refus(name, role)

                def retirer(tid: int) -> int:
                    lignes = conn.execute(
                        text("SELECT id, name FROM credits WHERE track_id = :t AND role = :r"),
                        {"t": tid, "r": role},
                    ).fetchall()
                    ids = [
                        i
                        for i, n in lignes
                        if cle and cle in (cle_de_doublon(n, role), cle_de_refus(n, role))
                    ]
                    for i in ids:
                        conn.execute(text("DELETE FROM credits WHERE id = :i"), {"i": i})
                    return len(ids)

                retires = retirer(track_id)
                effacer_chez_les_soeurs(conn, track_id, retirer)
            return retires
        except SQLAlchemyError as e:
            logger.error(f"Erreur forget_credit({track_id}, {name}, {role}): {e}")
            return 0

    def ajouter_confirmations_credits(self, confirmations: dict[int, set[str]]) -> int:
        """Ajoute des sources en CONFIRMATION de crédits existants
        (`{credit_id: sources}`, `credits.confirme_par`, e70) — union, jamais
        retrait ; la source de la ligne et un héritage n'y entrent pas. Écrivain
        du rattrapage `scripts/rattraper_confirmations_credits.py`. Rend le
        nombre de lignes changées."""
        from src.utils.credit_sources import ecrire, lire
        from src.utils.version_heritage import est_herite

        changees = 0
        try:
            with self.engine.begin() as conn:
                for credit_id, sources in confirmations.items():
                    ligne = conn.execute(
                        text("SELECT source, confirme_par FROM credits WHERE id = :i"),
                        {"i": int(credit_id)},
                    ).first()
                    if ligne is None:
                        continue
                    avant = lire(ligne[1])
                    apres = avant | {s for s in sources if s and not est_herite(s)}
                    apres -= {ligne[0]}
                    if apres == avant:
                        continue
                    conn.execute(
                        text("UPDATE credits SET confirme_par = :c WHERE id = :i"),
                        {"c": ecrire(apres, ligne[0]), "i": int(credit_id)},
                    )
                    changees += 1
            return changees
        except SQLAlchemyError as e:
            logger.error(f"Erreur ajouter_confirmations_credits: {e}")
            return 0

    def ids_de_credit(self, track_id: int, name: str, role: str, detail: str | None) -> list[int]:
        """Les lignes de la fiche à ce nom, ce rôle et ce libellé. Lecture."""
        with self.engine.connect() as conn:
            return list(
                conn.execute(
                    text(
                        "SELECT id FROM credits WHERE track_id = :t AND name = :n AND role = :r "
                        "AND COALESCE(role_detail, '') = COALESCE(:d, '')"
                    ),
                    {"t": track_id, "n": name, "r": role, "d": detail},
                ).scalars()
            )

    def forget_discogs_credits(self, track_id: int, cles) -> int:
        """Retire des crédits DISCOGS précis `(nom, rôle, pistes)` du morceau ET
        de ses lignes jumelles — `synchroniser_soeurs` fait une UNION, un crédit
        laissé chez une sœur reviendrait au prochain `save_track`. Rend le
        nombre de lignes retirées. Réparation des crédits de disque écrits avant
        le filtre par position (`scripts/repair_discogs_pistes.py`)."""

        try:
            with self.engine.begin() as conn:
                gid = conn.execute(
                    text("SELECT genius_id FROM tracks WHERE id = :t"), {"t": track_id}
                ).scalar()
                jumelles, _ = ids_soeurs(conn, track_id, gid)
                n = 0
                for tid in [track_id, *jumelles]:
                    for nom, role, pistes in cles:
                        n += conn.execute(
                            text(
                                "DELETE FROM credits WHERE track_id = :t AND source = 'discogs' "
                                "AND name = :n AND role = :r AND COALESCE(tracks, '') = :p"
                            ),
                            {"t": tid, "n": nom, "r": role, "p": pistes or ""},
                        ).rowcount
            return n
        except SQLAlchemyError as e:
            logger.error(f"Erreur forget_discogs_credits({track_id}): {e}")
            return 0

    def remplacer_credits_youtube(self, track_id: int, retirer, ajouter=()) -> tuple[int, int]:
        """Retire des crédits YOUTUBE précis `(nom, rôle, source[, libellé])` et
        ajoute `ajouter` (même forme) — sur la fiche ET ses lignes sœurs, que
        `synchroniser_soeurs` unit (un crédit laissé chez une sœur reviendrait).
        Un « Other » se désigne avec son libellé : sans, c'est celui qui n'en a
        pas (`scripts/reprendre_credits_topic.py`).
        Réparation des doublons et des noms composés (audit `credit_doublon`,
        `scripts/retirer_credits_youtube_doublons.py`). Rend `(retirés, ajoutés)`."""
        from src.utils.credit_normalize import SOURCES_YOUTUBE

        retires = ajoutes = 0
        try:
            with self.engine.begin() as conn:
                gid = conn.execute(
                    text("SELECT genius_id FROM tracks WHERE id = :t"), {"t": track_id}
                ).scalar()
                jumelles, _ = ids_soeurs(conn, track_id, gid)
                for tid in [track_id, *jumelles]:
                    for nom, role, source, *libelle in retirer:
                        if source not in SOURCES_YOUTUBE:
                            continue
                        retires += conn.execute(
                            text(
                                "DELETE FROM credits WHERE track_id = :t AND name = :n "
                                "AND role = :r AND source = :s "
                                "AND (role != 'Other' OR "
                                "COALESCE(role_detail, '') = COALESCE(:d, ''))"
                            ),
                            {
                                "t": tid,
                                "n": nom,
                                "r": role,
                                "s": source,
                                "d": libelle[0] if libelle else None,
                            },
                        ).rowcount
                    for nom, role, source, *libelle in ajouter:
                        detail = libelle[0] if libelle else None
                        deja = conn.execute(
                            text(
                                "SELECT 1 FROM credits WHERE track_id = :t AND name = :n "
                                "AND role = :r AND (role != 'Other' OR "
                                "COALESCE(role_detail, '') = COALESCE(:d, ''))"
                            ),
                            {"t": tid, "n": nom, "r": role, "d": detail},
                        ).first()
                        if deja:
                            continue
                        conn.execute(
                            text(
                                "INSERT INTO credits (track_id, name, role, role_detail, source) "
                                "VALUES (:t, :n, :r, :d, :s)"
                            ),
                            {"t": tid, "n": nom, "r": role, "d": detail, "s": source},
                        )
                        ajoutes += 1
            return retires, ajoutes
        except SQLAlchemyError as e:
            logger.error(f"Erreur remplacer_credits_youtube({track_id}): {e}")
            return 0, 0
