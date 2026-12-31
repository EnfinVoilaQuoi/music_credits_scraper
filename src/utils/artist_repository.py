"""Repository des artistes.

Persistance liée aux `artists` : save/get/delete, détails, canal YTM, totaux
Kworb, auditeurs mensuels + historique. Utilisé comme base de `DataManager`,
qui fournit `self.engine` (moteur SQLAlchemy Core, délégué à `Database`) et, via
`TrackRepository`, `self.get_artist_tracks` (utilisé par get_artist_by_name).
Comportement constant vs l'ancien `data_manager.py` (refonte 1.5 puis bascule
Core phase E2).
"""

from contextlib import contextmanager
from datetime import datetime
from typing import Any

from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.exc import SQLAlchemyError

from src.models import Artist, ArtistRelation, Track
from src.persistence.binding import date_bind
from src.persistence.schema import artist_spotify_ids, artists, monthly_listeners_history
from src.utils.logger import get_logger
from src.utils.observation import Observation
from src.utils.reconcile import resoudre_date_de_sortie
from src.utils.seuils_durees import MEME_FICHIER_S
from src.utils.title_matching import names_match_as_words, normalize_name

logger = get_logger(__name__)

#: Lettres ou chiffres en deçà desquels un alias n'est pas un nom de recherche
#: (`noms_de_lartiste`) : « Em », « M&M ».
ALIAS_LETTRES_MIN = 3

#: Preuve de présence par le DISQUE, sur une année charnière d'appartenance à
#: un groupe (2026-09-24). 50 % plutôt que 70 % : le défaut visé, ce sont des
#: crédits incomplets (le groupe crédité à la place de ses membres). À MESURER
#: sur un vrai groupe daté (Lunatic chez Booba) avant de figer.
SEUIL_PRESENCE_ALBUM = 0.5
#: En dessous, un seul crédit ferait basculer le disque (un single 2 titres).
MIN_TITRES_ALBUM = 3


def _sans_la_copie_d_une_formation(morceaux: list[Track]) -> list[Track]:
    """PUR. La même piste chez l'artiste et chez sa formation (même ISRC, durée
    à ± 2 s) ne reste qu'une fois : « Mes soleils et mes lunes » d'Akhenaton est
    aussi sur *Galaxie* d'IAM, ses streams comptaient double (2026-12-24, 6
    paires). La fiche à page Genius l'emporte, sinon la première, celle de
    l'artiste. Deux PAGES restent : deux enregistrements selon Genius, ou un
    doublon que le panneau juge."""
    gardees: dict[str, list[int]] = {}
    resultat: list[Track] = []
    for track in morceaux:
        rangs = gardees.setdefault((track.isrc or "").upper(), []) if track.isrc else []
        copie = next((i for i in rangs if _meme_piste_ailleurs(resultat[i], track)), None)
        if copie is None:
            rangs.append(len(resultat))
            resultat.append(track)
        elif track.genius_id and not resultat[copie].genius_id:
            resultat[copie] = track
    return resultat


def _meme_piste_ailleurs(a: Track, b: Track) -> bool:
    if a.genius_id and b.genius_id:
        return False
    chez = [t.artist.name if t.artist else None for t in (a, b)]
    if None in chez or chez[0] == chez[1]:
        return False
    return bool(a.duration and b.duration and abs(a.duration - b.duration) <= MEME_FICHIER_S)


def _signe_par_une_formation(track, formations: set[str]) -> bool:
    """Ce morceau est-il signé par une formation dont l'artiste est membre ?

    On regarde l'artiste PRINCIPAL du morceau — celui qui le signe — et non
    l'artiste de la ligne : c'est justement le cas où les deux diffèrent
    (Shurik'n crédité « Additional Voices » sur un morceau d'IAM).

    Comparaison par MOTS ENTIERS, jamais par sous-chaîne : « IAM » ⊂ « Williams »
    (JOURNAL 2026-09-04).
    """
    signataire = track.primary_artist_name or (track.artist.name if track.artist else None)
    if not signataire or not formations:
        return False
    return any(names_match_as_words(signataire, nom) for nom in formations)


#: Les PORTIERS qu'une décision sur l'artiste peut invalider — la façon dont ses
#: MORCEAUX sont jugés change sans qu'aucun fait de fiche ne bouge :
#: - `certifs` : noms recherchés (alias), tête du crédit (formations) ;
#: - `identite_spotify` : profils attendus par le gate (`ids_spotify_connus` :
#:   `artists.spotify_id`, `artist_spotify_ids`, ID des alias confirmés) ;
#: - `identite_deezer` : `artists.deezer_id`, noms acceptés (alias, formations) ;
#: - `identite_discogs` : `artists.discogs_id` (oracle `discogs_identity`) ;
#: - `recherche_youtube` : la vidéo d'un GROUPE confirmé compte chez son membre
#:   (`vues_comptees.recherche_valide`, 2026-12-22).
PORTIERS_DE_L_ARTISTE = (
    "certifs",
    "identite_spotify",
    "identite_deezer",
    "identite_discogs",
    "recherche_youtube",
)
#: Une relation confirmée change les noms et les profils sous lesquels on le juge.
_PAR_LES_RELATIONS = ("certifs", "identite_spotify", "identite_deezer")
#: Un RETRAIT (lien décoché, profil ou ID effacé) n'invalide que les certifs :
#: rejouées hors ligne, elles détachent ce que le nom retiré rattachait. Il ne
#: rend aucune fiche trouvable sur Spotify / Deezer — expirer les constats
#: d'identité coûterait des recherches réseau pour rien (décision 2026-10-20).
_PAR_UN_RETRAIT = ("certifs",)


def _vues_du_groupe(kind: str) -> tuple[str, ...]:
    """Le portier des vidéos, pour un lien d'APPARTENANCE seulement (posé, retiré
    ou de nature changée) : un alias ne fait compter aucune vidéo de plus."""
    return ("recherche_youtube",) if kind == "member_of" else ()


class ArtistRepository:
    """Persistance des artistes. Requiert `self.engine` et
    `self.get_artist_tracks` (fournis par DataManager/TrackRepository)."""

    #: Clé de `conn.info` : {artist_id: portiers invalidés} de la transaction.
    _A_REJUGER = "artistes_a_rejuger"

    @contextmanager
    def _ecrire_artiste(self):
        """La transaction d'un écrivain d'artiste. Une écriture qui change la
        façon dont ses morceaux sont jugés le DÉCLARE (`_invalider`) ; au
        commit, les artistes notés sont signalés à rejuger (`_noter_a_rejuger`).
        Pendant de `TrackRepository._ecrire` : un écrivain n'a pas à se souvenir
        de ce qu'il faut relancer. → garde : `tests/test_ecrivains_d_artiste.py`."""
        with self.engine.begin() as conn:
            conn.info[self._A_REJUGER] = {}
            try:
                yield conn
                self._noter_a_rejuger(conn)
            finally:
                conn.info.pop(self._A_REJUGER, None)

    @classmethod
    def _invalider(cls, conn, artist_id, *portiers: str) -> None:
        inconnus = set(portiers) - set(PORTIERS_DE_L_ARTISTE)
        if inconnus:
            raise ValueError(f"Portier(s) inconnu(s) : {sorted(inconnus)}")
        notes = conn.info.get(cls._A_REJUGER)
        if notes is not None and artist_id is not None:
            notes.setdefault(artist_id, set()).update(portiers)

    #: Constat « pas sur la plateforme » qu'une décision rend caduc : le
    #: prochain run `identite` redemande ces fiches (`runtime.manquant`).
    _CONSTATS_D_IDENTITE = {
        "identite_spotify": ("spotify_id", "spotify_id_checked_at"),
        "identite_deezer": ("deezer_id", "deezer_checked_at"),
    }

    #: Une recherche Spotify qui n'a RIEN rendu, après le constat ou à dix minutes près
    #: (le registre et la fiche ne s'écrivent pas dans le même geste).
    _SPOTIFY_N_A_RIEN_RENDU = (
        " AND NOT EXISTS (SELECT 1 FROM source_track_absences s WHERE s.track_id = tracks.id "
        "AND s.source_key = 'spotify_embed' "
        "AND datetime(s.derniere_absence) >= datetime(spotify_id_checked_at, '-10 minutes'))"
    )

    def _noter_a_rejuger(self, conn) -> None:
        """Le REJUGEMENT, dans la transaction de la décision (validé par
        l'utilisateur le 2026-10-20, coûts mesurés) :
        - `certifs` : le portier est marqué périmé (`regles_a_rejouer`),
          rejoué hors ligne en fin du prochain run (10 à 40 s par artiste) ;
        - `identite_spotify` / `identite_deezer` : les constats « pas sur
          Spotify / Deezer » de ses fiches sans ID expirent — le prochain run
          `identite` les redemande (réseau ; jusqu'à ~2 700 fiches pour Kanye).
          Pour Spotify, seulement celles dont un ID trouvé avait été REFUSÉ (décision
          utilisateur 2026-12-27) : la recherche part du nom de l'artiste, un alias ou
          une formation n'y change rien, mais le gate peut accepter ce qu'il refusait.
          Sauf si le NOM change (tous les portiers) : là, tout se recherche ;
        - `identite_discogs` : aucun constat stocké, le run suivant relit.
        Un artiste pas encore en base (insertion) n'a rien à rejuger."""
        from src.utils.regles_a_rejouer import marquer_a_rejouer

        for artist_id, portiers in sorted((conn.info.get(self._A_REJUGER) or {}).items()):
            nom = conn.execute(
                text("SELECT name FROM artists WHERE id = :a"), {"a": artist_id}
            ).scalar()
            if nom is None:
                continue
            faits = []
            if "certifs" in portiers:
                marquer_a_rejouer(conn, nom, "certifs")
                faits.append("certifs rejouées au prochain run")
            if "recherche_youtube" in portiers:
                marquer_a_rejouer(conn, nom, "recherche_youtube")
                faits.append("vues des vidéos recomptées au prochain run")
            for portier, (id_col, constat) in self._CONSTATS_D_IDENTITE.items():
                if portier in portiers:
                    renomme = portiers >= set(PORTIERS_DE_L_ARTISTE)
                    vaines = (
                        self._SPOTIFY_N_A_RIEN_RENDU
                        if portier == "identite_spotify" and not renomme
                        else ""
                    )
                    n = conn.execute(
                        text(
                            f"UPDATE tracks SET {constat} = NULL "  # noqa: S608 - colonnes fixes
                            f"WHERE artist_id = :a AND {constat} IS NOT NULL "
                            f"AND ({id_col} IS NULL OR {id_col} = ''){vaines}"
                        ),
                        {"a": artist_id},
                    ).rowcount
                    faits.append(f"{n} constat(s) « {portier} » expiré(s)")
            logger.info(
                f"🔁 Décision sur {nom} ({', '.join(sorted(portiers))}) : {', '.join(faits) or '—'}"
            )

    def save_artist(self, artist: Artist) -> int:
        """Sauvegarde ou met à jour un artiste"""
        with self._ecrire_artiste() as conn:
            if artist.id:
                avant = (
                    conn.execute(
                        text(
                            "SELECT name, genius_id, spotify_id, discogs_id FROM artists "
                            "WHERE id = :id"
                        ),
                        {"id": artist.id},
                    )
                    .mappings()
                    .first()
                )
                if avant is not None:
                    if avant["name"] != artist.name:
                        # Le nom est celui sous lequel on le cherche partout.
                        self._invalider(conn, artist.id, *PORTIERS_DE_L_ARTISTE)
                    if artist.spotify_id and not avant["spotify_id"]:
                        self._invalider(conn, artist.id, "identite_spotify")
                    for col, neuf in (
                        ("genius_id", artist.genius_id),
                        ("spotify_id", artist.spotify_id),
                    ):
                        if avant[col] and neuf and str(neuf) != str(avant[col]):
                            logger.warning(
                                f"⚠️ {artist.name} : {col} {avant[col]} gardé, {neuf} ignoré "
                                "(identité : se remplit, ne se remplace pas — "
                                "`update_artist_spotify_id` pour un changement voulu)"
                            )
                    if artist.discogs_id is not None and avant["discogs_id"] != artist.discogs_id:
                        self._invalider(conn, artist.id, "identite_discogs")
                # Mise à jour. `discogs_id` en COALESCE (2026-09-23) : il est
                # désormais posé par l'oracle `utils/discogs_identite` via
                # son écrivain dédié, et un `Artist` construit sans lui (la
                # plupart des appelants) l'EFFACERAIT sinon. `genius_id` et
                # `spotify_id` (2026-10-20) : colonnes d'IDENTITÉ, elles se
                # REMPLISSENT et ne se remplacent jamais ici — un `Artist(id,
                # name)` les effaçait toutes deux.
                conn.execute(
                    text(
                        "UPDATE artists SET name = :name, "
                        "genius_id = COALESCE(genius_id, :genius_id), "
                        "spotify_id = COALESCE(spotify_id, :spotify_id), "
                        "discogs_id = COALESCE(:discogs_id, discogs_id), updated_at = :now "
                        "WHERE id = :id"
                    ),
                    {
                        "name": artist.name,
                        "genius_id": artist.genius_id,
                        "spotify_id": artist.spotify_id,
                        "discogs_id": artist.discogs_id,
                        "now": datetime.now(),
                        "id": artist.id,
                    },
                )
            else:
                # Insertion (OR IGNORE si l'artiste existe déjà par contrainte UNIQUE)
                result = conn.execute(
                    text(
                        "INSERT OR IGNORE INTO artists (name, genius_id, spotify_id, "
                        "discogs_id, created_at, updated_at) "
                        "VALUES (:name, :genius_id, :spotify_id, :discogs_id, :now, :now)"
                    ),
                    {
                        "name": artist.name,
                        "genius_id": artist.genius_id,
                        "spotify_id": artist.spotify_id,
                        "discogs_id": artist.discogs_id,
                        "now": datetime.now(),
                    },
                )
                # rowcount == 1 → ligne insérée (nouvel id) ; 0 → déjà présente
                # (IGNORE) : on relit l'id par nom. Signal plus fiable que
                # lastrowid après un INSERT OR IGNORE ignoré.
                if result.rowcount:
                    artist.id = result.lastrowid
                else:
                    row = (
                        conn.execute(
                            text("SELECT id FROM artists WHERE name = :name"),
                            {"name": artist.name},
                        )
                        .mappings()
                        .first()
                    )
                    if row:
                        artist.id = row["id"]

            logger.info(f"Artiste sauvegardé: {artist.name} (ID: {artist.id})")
            return artist.id

    def get_artist_names(self) -> list[str]:
        """Tous les noms d'artistes en base (référence pour repérer les fichiers
        annexes orphelins : désactivations, suppressions…)."""
        with self.engine.connect() as conn:
            return [r[0] for r in conn.execute(select(artists.c.name)).fetchall()]

    def deezer_ids_des_artistes(self) -> dict[str, int]:
        """Nom → ID Deezer tranché (`artists.deezer_id`), pour les artistes qui en
        ont un : la preuve d'identité d'un invité qu'on suit aussi."""
        with self.engine.connect() as conn:
            lignes = conn.execute(
                select(artists.c.name, artists.c.deezer_id).where(artists.c.deezer_id.is_not(None))
            ).fetchall()
        return {nom: deezer_id for nom, deezer_id in lignes}

    def resume_des_artistes(self) -> list[dict[str, Any]]:
        """Chaque artiste en base avec son nombre de titres, de crédits, et la
        date de son dernier CHANGEMENT (`MAX(tracks.updated_at)` : un run qui
        ne change rien ne la bouge pas). Une ligne par artiste, triée par nom.

        Requête UNIQUE pour les deux interfaces : la fenêtre « Charger » de
        CustomTkinter et l'auto-complétion PyQt6. Dates en TEXTE (`text()` non
        typé) tranchées à « AAAA-MM-JJ »."""
        query = text("""
            SELECT
                a.name,
                COUNT(DISTINCT t.id) AS tracks_count,
                COUNT(DISTINCT c.id) AS credits_count,
                MAX(t.updated_at) AS last_update,
                a.created_at,
                a.image_path
            FROM artists a
            LEFT JOIN tracks t ON a.id = t.artist_id
            LEFT JOIN credits c ON t.id = c.track_id
            GROUP BY a.id, a.name, a.created_at, a.image_path
            ORDER BY a.name
        """)
        with self.engine.connect() as conn:
            rows = conn.execute(query).fetchall()
        return [
            {
                "name": row[0],
                "tracks_count": row[1] or 0,
                "credits_count": row[2] or 0,
                "last_update": str(row[3])[:10] if row[3] else None,
                "created_at": str(row[4])[:10] if row[4] else None,
                "image_path": row[5],
            }
            for row in rows
        ]

    def artistes_de_la_base(self) -> list[Artist]:
        """Tous les artistes en base, LÉGERS (id, nom et profil Deezer, sans morceaux) — pour
        repérer qu'une fiche en concerne un autre (`services.lignes_tiers`)."""
        with self.engine.connect() as conn:
            lignes = conn.execute(
                select(artists.c.id, artists.c.name, artists.c.deezer_id)
            ).fetchall()
        faits = []
        for aid, nom, profil in lignes:
            a = Artist(name=nom, deezer_id=profil)
            a.id = aid
            faits.append(a)
        return faits

    def get_artist_by_name(self, name: str) -> Artist | None:
        """Récupère un artiste par son nom - VERSION CORRIGÉE"""
        try:
            logger.debug(f"🔍 Recherche de l'artiste: '{name}'")

            with self.engine.connect() as conn:
                row = (
                    conn.execute(
                        select(
                            artists.c.id,
                            artists.c.name,
                            artists.c.genius_id,
                            artists.c.spotify_id,
                            artists.c.discogs_id,
                            artists.c.discogs_id_source,
                            artists.c.image_path,
                            artists.c.deezer_id,
                            # Lus pour le bandeau : jusqu'au 2026-10-11 ils ne
                            # l'étaient pas, si bien qu'aucune GUI n'affichait
                            # les auditeurs mensuels pourtant relevés en base.
                            artists.c.spotify_monthly_listeners,
                            artists.c.ytm_monthly_listeners,
                        ).where(artists.c.name == name)
                    )
                    .mappings()
                    .first()
                )

            if not row:
                logger.debug(f"❌ Aucun artiste trouvé pour: '{name}'")
                return None

            artist = Artist(
                id=row["id"],
                name=row["name"],
                genius_id=row["genius_id"],
                spotify_id=row["spotify_id"],
                discogs_id=row["discogs_id"],
                discogs_id_source=row["discogs_id_source"],
                image_path=row["image_path"],
                spotify_monthly_listeners=row["spotify_monthly_listeners"],
                ytm_monthly_listeners=row["ytm_monthly_listeners"],
                deezer_id=row["deezer_id"],
            )

            logger.debug(f"🎤 Objet Artist créé: {artist.name} (ID: {artist.id})")

            # Charger les tracks (ouvre sa propre connexion moteur)
            try:
                artist.tracks = self.get_artist_tracks(artist.id)
                logger.info(f"🎵 {len(artist.tracks)} morceaux chargés pour {artist.name}")
            except SQLAlchemyError as tracks_error:
                logger.error(f"⚠️ Erreur chargement tracks: {tracks_error}")
                artist.tracks = []

            return artist

        except SQLAlchemyError as e:
            logger.error(f"❌ Erreur dans get_artist_by_name: {e}")
            return None

    def delete_artist(self, artist_name: str) -> bool:
        """Supprime un artiste et toutes ses données associées"""
        try:
            with self.engine.begin() as conn:
                # Récupérer l'ID de l'artiste
                artist_row = (
                    conn.execute(
                        text("SELECT id FROM artists WHERE name = :name"), {"name": artist_name}
                    )
                    .mappings()
                    .first()
                )

                if not artist_row:
                    logger.warning(f"Artiste non trouvé: {artist_name}")
                    return False

                artist_id = artist_row["id"]

                # Supprimer dans l'ordre (contraintes de clés étrangères)

                # 2. Supprimer les crédits
                deleted_credits = conn.execute(
                    text(
                        "DELETE FROM credits WHERE track_id IN "
                        "(SELECT id FROM tracks WHERE artist_id = :aid)"
                    ),
                    {"aid": artist_id},
                ).rowcount

                # 2b. Supprimer les observations (pas de cascade FK, E4)
                conn.execute(
                    text(
                        "DELETE FROM observations WHERE track_id IN "
                        "(SELECT id FROM tracks WHERE artist_id = :aid)"
                    ),
                    {"aid": artist_id},
                )

                # 2c. Supprimer les vidéos des morceaux (e20) — même absence de
                # cascade FK : sans ça, des lignes pointeraient sur des morceaux
                # supprimés et resteraient invisibles autant qu'indélébiles.
                conn.execute(
                    text(
                        "DELETE FROM track_videos WHERE track_id IN "
                        "(SELECT id FROM tracks WHERE artist_id = :aid)"
                    ),
                    {"aid": artist_id},
                )

                # 2d. Le reste des tables liées (2026-10-11 : la liste s'était
                # arrêtée en e20, `delete_track` avait suivi — IDs Spotify,
                # éditions, parutions, échecs suivis, revue, albums, auditeurs
                # restaient orphelins, sans cascade pour les rattraper).
                for sql in (
                    "DELETE FROM track_spotify_ids WHERE track_id IN {morceaux}",
                    "UPDATE track_spotify_ids SET variant_track_id = NULL "
                    "WHERE variant_track_id IN {morceaux}",
                    "DELETE FROM track_editions WHERE track_id IN {morceaux}",
                    "DELETE FROM track_samples WHERE track_id IN {morceaux}",
                    "UPDATE track_samples SET sampled_track_id = NULL "
                    "WHERE sampled_track_id IN {morceaux}",
                    "DELETE FROM source_track_failures WHERE track_id IN {morceaux} "
                    "OR artist_id = :aid",
                    "DELETE FROM source_track_absences WHERE track_id IN {morceaux}",
                    # Historique d'usage : survit, sans plus désigner la fiche.
                    "UPDATE source_usage_failures SET track_id = NULL "
                    "WHERE track_id IN {morceaux}",
                    "DELETE FROM release_track_sources WHERE release_track_id IN "
                    "(SELECT id FROM release_tracks WHERE track_id IN {morceaux} "
                    "OR release_id IN (SELECT id FROM releases WHERE artist_id = :aid))",
                    "DELETE FROM release_tracks WHERE track_id IN {morceaux} "
                    "OR release_id IN (SELECT id FROM releases WHERE artist_id = :aid)",
                    "DELETE FROM release_identifiers WHERE artist_id = :aid "
                    "OR release_id IN (SELECT id FROM releases WHERE artist_id = :aid)",
                    "DELETE FROM releases WHERE artist_id = :aid",
                    "DELETE FROM projet_certifications WHERE artist_id = :aid "
                    "OR projet_id IN (SELECT id FROM projets WHERE artist_id = :aid)",
                    "DELETE FROM projets WHERE artist_id = :aid",
                    "DELETE FROM monthly_listeners_history WHERE artist_id = :aid",
                    "DELETE FROM artist_spotify_ids WHERE artist_id = :aid",
                    "DELETE FROM revue_verdicts WHERE artist_id = :aid",
                    "DELETE FROM revue_signalements WHERE artist_id = :aid "
                    "OR track_id IN {morceaux}",
                    "DELETE FROM revue_corrections WHERE artist_id = :aid "
                    "OR track_id IN {morceaux}",
                    # Décisions Kworb (e50) : rangées par NOM d'artiste.
                    "DELETE FROM kworb_decisions WHERE track_id IN {morceaux} "
                    "OR artiste = (SELECT name FROM artists WHERE id = :aid)",
                ):
                    conn.execute(
                        text(sql.format(morceaux="(SELECT id FROM tracks WHERE artist_id = :aid)")),
                        {"aid": artist_id},
                    )
                # Crédits d'album Genius (e66), clé = ID d'album : partent ceux
                # dont plus aucune parution (d'aucun artiste) ne porte l'ID.
                from src.utils.track_repository import TrackRepository

                TrackRepository._purger_credits_album_sans_parution(conn)

                # 3. Supprimer les morceaux
                deleted_tracks = conn.execute(
                    text("DELETE FROM tracks WHERE artist_id = :aid"), {"aid": artist_id}
                ).rowcount

                # 3b. SES liens de formation (e22) partent. Chez ses coéquipiers,
                # `related_artist_id` n'est qu'un cache du NOM : il se vide, et le
                # lien reste avec la nature choisie à la main (J5, 2026-12-25 :
                # reprendre IAM à neuf effaçait « Akhenaton membre d'IAM »).
                conn.execute(
                    text("DELETE FROM artist_relations WHERE artist_id = :aid"),
                    {"aid": artist_id},
                )
                conn.execute(
                    text(
                        "UPDATE artist_relations SET related_artist_id = NULL "
                        "WHERE related_artist_id = :aid"
                    ),
                    {"aid": artist_id},
                )

                # 4. Supprimer l'artiste
                deleted_artist = conn.execute(
                    text("DELETE FROM artists WHERE id = :aid"), {"aid": artist_id}
                ).rowcount

                logger.info(f"Artiste '{artist_name}' supprimé avec succès:")
                logger.info(f"  - {deleted_tracks} morceaux")
                logger.info(f"  - {deleted_credits} crédits")

                return deleted_artist > 0

        except SQLAlchemyError as e:
            logger.error(f"Erreur lors de la suppression de l'artiste: {e}")
            return False

    def get_artist_details(self, artist_name: str) -> dict[str, Any]:
        """Récupère les détails complets d'un artiste"""
        # Agrégats multi-tables (LEFT JOIN, GROUP BY, HAVING) exécutés en `text()`
        # verbatim via le moteur Core : fidélité comportementale maximale (une
        # traduction en `select()` n'apporterait rien ici et risquerait un écart
        # de tri/regroupement). Paramètres nommés (`:name`/`:aid`).
        try:
            with self.engine.connect() as conn:
                # Informations de base de l'artiste
                artist_row = (
                    conn.execute(
                        text(
                            "SELECT id, name, genius_id, spotify_id, discogs_id, deezer_id, "
                            "created_at, updated_at FROM artists WHERE name = :name"
                        ),
                        {"name": artist_name},
                    )
                    .mappings()
                    .first()
                )
                if not artist_row:
                    return {}

                artist_id = artist_row["id"]

                # Compter les morceaux et crédits
                counts = (
                    conn.execute(
                        text(
                            "SELECT COUNT(DISTINCT t.id) as tracks_count, "
                            "COUNT(DISTINCT c.id) as credits_count "
                            "FROM tracks t LEFT JOIN credits c ON t.id = c.track_id "
                            "WHERE t.artist_id = :aid"
                        ),
                        {"aid": artist_id},
                    )
                    .mappings()
                    .first()
                )

                # Morceaux récents
                recent_tracks = [
                    {
                        "title": row["title"],
                        "album": row["album"],
                        "release_date": row["release_date"],
                        "credits_count": row["credits_count"],
                    }
                    for row in conn.execute(
                        text(
                            "SELECT t.title, t.album, t.release_date, "
                            "COUNT(c.id) as credits_count "
                            "FROM tracks t LEFT JOIN credits c ON t.id = c.track_id "
                            "WHERE t.artist_id = :aid "
                            "GROUP BY t.id, t.title, t.album, t.release_date "
                            "ORDER BY t.updated_at DESC LIMIT 20"
                        ),
                        {"aid": artist_id},
                    ).mappings()
                ]

                # Crédits par rôle
                credits_by_role = {
                    row["role"]: row["count"]
                    for row in conn.execute(
                        text(
                            "SELECT role, COUNT(*) as count "
                            "FROM credits c JOIN tracks t ON c.track_id = t.id "
                            "WHERE t.artist_id = :aid GROUP BY role ORDER BY count DESC"
                        ),
                        {"aid": artist_id},
                    ).mappings()
                }

                return {
                    "name": artist_row["name"],
                    "genius_id": artist_row["genius_id"],
                    "spotify_id": artist_row["spotify_id"],
                    "discogs_id": artist_row["discogs_id"],
                    "deezer_id": artist_row["deezer_id"],
                    "created_at": artist_row["created_at"],
                    "updated_at": artist_row["updated_at"],
                    "tracks_count": counts["tracks_count"] if counts else 0,
                    "credits_count": counts["credits_count"] if counts else 0,
                    "recent_tracks": recent_tracks,
                    "credits_by_role": credits_by_role,
                }

        except SQLAlchemyError as e:
            logger.error(f"Erreur lors de la récupération des détails: {e}")
            return {}

    def get_artist_ytm_channel(self, artist_id: int):
        """Canal YTMusic épinglé pour cet artiste (UC...), ou None."""
        try:
            with self.engine.connect() as conn:
                row = (
                    conn.execute(select(artists.c.ytm_channel_id).where(artists.c.id == artist_id))
                    .mappings()
                    .first()
                )
                return row["ytm_channel_id"] if row and row["ytm_channel_id"] else None
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_artist_ytm_channel: {e}")
            return None

    def get_artist_ytm_channel_info(self, artist_id: int) -> tuple:
        """Canal YTM épinglé + son origine : `(channel_id|None, source|None)`.

        `source ∈ {'manual', 'inferred'}` distingue une saisie GUI (jamais
        écrasée/bloquée) d'un vote (ré-effaçable si le gate le juge suspect).
        Artiste sans canal → `(None, None)`.
        """
        try:
            with self.engine.connect() as conn:
                row = (
                    conn.execute(
                        select(artists.c.ytm_channel_id, artists.c.ytm_channel_source).where(
                            artists.c.id == artist_id
                        )
                    )
                    .mappings()
                    .first()
                )
                if not row or not row["ytm_channel_id"]:
                    return (None, None)
                return (row["ytm_channel_id"], row["ytm_channel_source"])
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_artist_ytm_channel_info: {e}")
            return (None, None)

    def set_artist_ytm_channel(
        self, artist_id: int, channel_id: str, source: str = "manual"
    ) -> bool:
        """Épingle le canal YTMusic d'un artiste (résout les homonymes).

        `source` par défaut = 'manual' (compat ascendante : la GUI épingle
        toujours du manuel). Le flux d'inférence passe `source='inferred'`.
        """
        try:
            stmt = (
                update(artists)
                .where(artists.c.id == artist_id)
                .values(ytm_channel_id=channel_id, ytm_channel_source=source)
            )
            with self.engine.begin() as conn:
                conn.execute(stmt)
            logger.info(f"📌 Canal YTM épinglé pour artist_id={artist_id}: {channel_id} ({source})")
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur set_artist_ytm_channel: {e}")
            return False

    def clear_artist_ytm_channel(self, artist_id: int) -> bool:
        """Dé-épingle le canal YTM (les deux colonnes à NULL).

        Utilisé quand le gate d'identité juge suspect un canal INFÉRÉ : on
        efface pour ne pas figer l'erreur (au prochain run, ré-inférence)."""
        try:
            stmt = (
                update(artists)
                .where(artists.c.id == artist_id)
                .values(ytm_channel_id=None, ytm_channel_source=None)
            )
            with self.engine.begin() as conn:
                conn.execute(stmt)
            logger.info(f"📌 Canal YTM dé-épinglé pour artist_id={artist_id}")
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur clear_artist_ytm_channel: {e}")
            return False

    # ──────────────────────────────────────────────────────────────────────────
    # Appartenance à une formation (table `artist_relations`, e22)
    # ──────────────────────────────────────────────────────────────────────────

    STATUTS_RELATION = ("proposed", "confirmed", "refused", "info")

    def record_artist_relations(self, artist_id: int, relations) -> int:
        """Enregistre des liens CONFIRMÉS (= les confirme). Écrivain dédié, jamais `save_artist`.

        Une ligne déjà là en `proposed` ou `refused` PASSE en `confirmed` : c'est
        le geste d'arbitrage de la fenêtre « Groupes ».

        La règle du 2026-09-06 s'applique telle quelle : une façade générique ne
        peut pas écrire une donnée que la plupart de ses appelants ignorent, sous
        peine de rendre tout retrait impossible.

        **Additif**, comme les vidéos : MusicBrainz et Discogs ne voient pas les
        mêmes formations, et une passe qui remplacerait tout ferait perdre ce que
        l'autre a trouvé. Le retrait est explicite (`forget_artist_relation`) —
        c'est le geste que fait l'utilisateur quand il décoche un lien.

        `related_artist_id` est résolu ICI par le NOM, en base : le groupe entre
        souvent dans la discothèque APRÈS le lien qui le mentionne, et on veut
        que la jointure se fasse alors sans avoir à re-confirmer quoi que ce soit.

        Returns:
            Nombre de liens écrits (insérés ou mis à jour).
        """
        relations = [r for r in (relations or []) if r and r.related_name and r.kind]
        if not relations:
            return 0
        maintenant = datetime.now()
        ecrits = 0
        try:
            with self._ecrire_artiste() as conn:
                self._invalider(conn, artist_id, *_PAR_LES_RELATIONS)
                for rel in relations:
                    self._invalider(conn, artist_id, *_vues_du_groupe(rel.kind))
                    lie = rel.related_artist_id or self._id_par_nom(conn, rel.related_name)
                    deja = self._id_relation(conn, artist_id, rel.related_name, rel.kind)
                    params = {
                        "aid": artist_id,
                        "rid": deja,
                        "lie": lie,
                        "nom": rel.related_name,
                        "kind": rel.kind,
                        "source": rel.source,
                        "formation": rel.formation,
                        "debut": rel.begin_date,
                        "fin": rel.end_date,
                        "detail": rel.detail,
                        "origine": rel.formation_origine,
                        "quand": maintenant,
                    }
                    if deja:
                        # La ligne GARDE sa graphie (celle que la base connaît) :
                        # c'est l'id qui la désigne, trouvé par nom normalisé.
                        conn.execute(
                            text(
                                "UPDATE artist_relations SET related_artist_id = :lie, "
                                "source = :source, formation = :formation, "
                                "begin_date = :debut, end_date = :fin, detail = :detail, "
                                "formation_origine = :origine, "
                                "status = 'confirmed', confirmed_at = :quand "
                                "WHERE id = :rid"
                            ),
                            params,
                        )
                    else:
                        conn.execute(
                            text(
                                "INSERT INTO artist_relations (artist_id, related_artist_id, "
                                "related_name, kind, source, formation, begin_date, "
                                "end_date, detail, formation_origine, status, confirmed_at, "
                                "created_at) "
                                "VALUES (:aid, :lie, :nom, :kind, :source, :formation, :debut, "
                                ":fin, :detail, :origine, 'confirmed', :quand, :quand)"
                            ),
                            params,
                        )
                    ecrits += 1
            return ecrits
        except SQLAlchemyError as e:
            logger.error(f"Erreur record_artist_relations({artist_id}): {e}")
            return 0

    def propose_artist_relations(self, artist_id: int, relations, status: str = "proposed") -> int:
        """Dépose des liens PROPOSÉS (ou `info`) par l'enrichissement, sans jamais
        toucher une ligne existante — quel que soit son statut.

        C'est ce qui rend un refus DURABLE : un run qui repasse retrouve la ligne
        `refused` et n'insère rien. L'absence se juge par nom NORMALISÉ et kind
        (« L'Or du Commun » / « L'Or Du Commun » sont une seule ligne), pas par
        la clé d'unicité brute.

        Returns:
            Nombre de liens insérés.
        """
        if status not in ("proposed", "info"):
            raise ValueError(f"Statut de proposition inconnu : {status!r}")
        relations = [r for r in (relations or []) if r and r.related_name and r.kind]
        if not relations:
            return 0
        maintenant = datetime.now()
        inseres = 0
        try:
            with self.engine.begin() as conn:
                existants = {
                    (normalize_name(r["related_name"]), r["kind"])
                    for r in conn.execute(
                        text(
                            "SELECT related_name, kind FROM artist_relations WHERE artist_id = :aid"
                        ),
                        {"aid": artist_id},
                    ).mappings()
                }
                for rel in relations:
                    cle = (normalize_name(rel.related_name), rel.kind)
                    if cle in existants:
                        continue
                    existants.add(cle)
                    conn.execute(
                        text(
                            "INSERT INTO artist_relations (artist_id, related_artist_id, "
                            "related_name, kind, source, formation, begin_date, end_date, "
                            "detail, status, confirmed_at, created_at) VALUES (:aid, :lie, "
                            ":nom, :kind, :source, :formation, :debut, :fin, :detail, "
                            ":status, NULL, :quand)"
                        ),
                        {
                            "aid": artist_id,
                            "lie": rel.related_artist_id
                            or self._id_par_nom(conn, rel.related_name),
                            "nom": rel.related_name,
                            "kind": rel.kind,
                            "source": rel.source,
                            "formation": rel.formation,
                            "debut": rel.begin_date,
                            "fin": rel.end_date,
                            "detail": rel.detail,
                            "status": status,
                            "quand": maintenant,
                        },
                    )
                    inseres += 1
            return inseres
        except SQLAlchemyError as e:
            logger.error(f"Erreur propose_artist_relations({artist_id}): {e}")
            return 0

    def set_relation_status(
        self,
        artist_id: int,
        related_name: str,
        kind: str,
        status: str,
        formation: str | None = None,
        *,
        effacer_nature: bool = False,
        origine: str | None = None,
    ) -> bool:
        """Arbitre UN lien existant : `proposed` → `confirmed` / `refused`, ou l'inverse.

        `confirmed_at` est posé quand on confirme, effacé sinon. `formation` n'est
        écrite que si fournie (la nature d'un alias reste NULL). `effacer_nature` la
        retire : rétablir une confirmation par règle défait aussi sa nature.
        `origine` (e65) : qui choisit la nature écrite — None = à la main,
        « regle:<code> » = une règle ; inchangée quand aucune nature n'est écrite.
        Une écriture de règle ne change ni n'efface une nature choisie à la main
        (verrou, 2026-11-13) : seule la main défait la main.
        """
        if status not in self.STATUTS_RELATION:
            raise ValueError(f"Statut de lien inconnu : {status!r}")
        try:
            with self._ecrire_artiste() as conn:
                rid = self._id_relation(conn, artist_id, related_name, kind)
                if rid is None:
                    return False
                # Seul un lien CONFIRMÉ juge (`get_artist_relations`) : passer
                # de proposé à refusé ne change rien aux morceaux.
                avant = conn.execute(
                    text("SELECT status FROM artist_relations WHERE id = :rid"), {"rid": rid}
                ).scalar()
                if "confirmed" in (status, avant):
                    self._invalider(conn, artist_id, *_vues_du_groupe(kind))
                if status == "confirmed" and avant != "confirmed":
                    self._invalider(conn, artist_id, *_PAR_LES_RELATIONS)
                elif avant == "confirmed" and status != "confirmed":
                    self._invalider(conn, artist_id, *_PAR_UN_RETRAIT)
                conn.execute(
                    text(
                        "UPDATE artist_relations SET status = :status, "
                        "confirmed_at = :quand, "
                        # Verrou (décision utilisateur 2026-11-13) : une
                        # règle (`origine` posée) ne touche JAMAIS une nature
                        # choisie à la main (posée, sans origine), ni pour la
                        # changer, ni pour l'effacer.
                        "formation = CASE WHEN :regle AND formation IS NOT NULL "
                        "AND formation_origine IS NULL THEN formation "
                        "WHEN :effacer THEN NULL "
                        "ELSE COALESCE(:formation, formation) END, "
                        "formation_origine = CASE WHEN :regle AND formation IS NOT NULL "
                        "AND formation_origine IS NULL THEN NULL "
                        "WHEN :effacer THEN NULL "
                        "WHEN :formation IS NOT NULL THEN :origine "
                        "ELSE formation_origine END "
                        "WHERE id = :rid"
                    ),
                    {
                        "status": status,
                        "quand": datetime.now() if status == "confirmed" else None,
                        "formation": formation,
                        "effacer": effacer_nature,
                        "origine": origine,
                        "regle": origine is not None,
                        "rid": rid,
                    },
                )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur set_relation_status({artist_id}, {related_name!r}): {e}")
            return False

    @staticmethod
    def _id_relation(conn, artist_id: int, nom: str, kind: str) -> int | None:
        """id de la ligne (artiste, kind) dont le nom NORMALISÉ est `nom`.

        Même règle que `propose_artist_relations` (2026-09-23) : les trois
        autres écrivains comparaient le nom BRUT, si bien qu'arbitrer « L'Or Du
        Commun » (graphie Discogs) ne trouvait pas « L'Or du Commun » en base —
        la confirmation insérait un DOUBLON, le refus ne touchait rien.
        """
        # Un nom fait de symboles (« ¥$ ») n'a pas de forme normalisée : il se
        # compare alors tel quel, aux espaces et à la casse près (2026-11-23 :
        # la formation de Kanye ne pouvait être ni confirmée ni refusée).
        cible = normalize_name(nom) or (nom or "").strip().casefold()
        if not cible:
            return None
        lignes = conn.execute(
            text(
                "SELECT id, related_name FROM artist_relations "
                "WHERE artist_id = :aid AND kind = :kind ORDER BY id"
            ),
            {"aid": artist_id, "kind": kind},
        ).mappings()
        for ligne in lignes:
            brut = ligne["related_name"] or ""
            if (normalize_name(brut) or brut.strip().casefold()) == cible:
                return ligne["id"]
        return None

    @staticmethod
    def _id_par_nom(conn, nom: str) -> int | None:
        """id de l'artiste portant CE nom, ou None s'il n'est pas en base.

        Comparaison par nom NORMALISÉ : MusicBrainz écrit « Shurik’n » là où
        notre base écrit « Shurik'N ». Une égalité brute raterait la jointure et
        laisserait le lien orphelin alors que l'artiste est là.
        """
        cible = normalize_name(nom)
        if not cible:
            return None
        for ligne in conn.execute(text("SELECT id, name FROM artists")).mappings():
            if normalize_name(ligne["name"]) == cible:
                return ligne["id"]
        return None

    def poser_genius_id_formation(
        self, artist_id: int, related_name: str, kind: str, genius_id: int | None
    ) -> bool:
        """Pose (ou retire, `None`) l'ID Genius de l'autre bout d'UN lien — une
        formation, prouvée par les morceaux du membre (`formations_genius`).
        Aucun portier n'en dépend : l'ID sert à lancer la discographie de la
        formation et à mesurer sa nature, il ne juge aucun morceau."""
        try:
            with self.engine.begin() as conn:
                rid = self._id_relation(conn, artist_id, related_name, kind)
                if rid is None:
                    return False
                conn.execute(
                    text("UPDATE artist_relations SET genius_id = :gid WHERE id = :rid"),
                    {"gid": genius_id, "rid": rid},
                )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur poser_genius_id_formation({artist_id}, {related_name!r}): {e}")
            return False

    def forget_artist_relation(self, artist_id: int, related_name: str, kind: str) -> bool:
        """Retire UN lien (l'utilisateur le décoche). Pendant de l'additivité."""
        try:
            with self._ecrire_artiste() as conn:
                rid = self._id_relation(conn, artist_id, related_name, kind)
                if rid is None:
                    return False
                avant = conn.execute(
                    text("SELECT status FROM artist_relations WHERE id = :rid"), {"rid": rid}
                ).scalar()
                if avant == "confirmed":
                    self._invalider(conn, artist_id, *_PAR_UN_RETRAIT, *_vues_du_groupe(kind))
                conn.execute(text("DELETE FROM artist_relations WHERE id = :rid"), {"rid": rid})
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur forget_artist_relation({artist_id}, {related_name!r}): {e}")
            return False

    def get_artist_relations(
        self, artist_id: int, status: str | None = "confirmed"
    ) -> list[ArtistRelation]:
        """Liens d'un artiste, ordre stable (nature puis nom).

        **Par défaut, les CONFIRMÉS seuls** : tous les lecteurs métier (noms de
        recherche des certifs, discographie réunie, panneau Formations) passent
        par ici, et un alias seulement proposé ne doit pas faire rattacher une
        certification. `status=None` rend tout (fenêtre d'arbitrage).

        **L'identifiant de l'autre bout est résolu À LA LECTURE** quand il
        manque. C'est le cas NORMAL, et pas un accident : on confirme presque
        toujours « Swing est membre de L'Or du Commun » avant d'avoir ajouté le
        groupe à la discothèque. Sans cette résolution, le lien resterait mort
        jusqu'à ce que quelqu'un pense à rouvrir la fenêtre pour re-confirmer —
        un no-op silencieux, et l'utilisateur conclurait à juste titre que la
        fonctionnalité ne marche pas (constaté le 2026-09-08).

        La clé est donc le NOM ; l'identifiant n'est qu'un cache. Le résoudre
        ici le fait apparaître dès que l'artiste entre en base, sans geste.
        """
        try:
            with self.engine.connect() as conn:
                filtre = "" if status is None else " AND status = :status"
                lignes = conn.execute(
                    text(
                        "SELECT related_artist_id, related_name, kind, source, "
                        "formation, begin_date, end_date, status, detail, "
                        "genius_id, formation_origine "
                        f"FROM artist_relations WHERE artist_id = :aid{filtre} "
                        "ORDER BY kind, related_name"
                    ),
                    {"aid": artist_id, "status": status},
                ).mappings()
                relations = [
                    ArtistRelation(
                        related_name=r["related_name"],
                        kind=r["kind"],
                        related_artist_id=r["related_artist_id"],
                        source=r["source"],
                        formation=r["formation"],
                        begin_date=r["begin_date"],
                        end_date=r["end_date"],
                        status=r["status"],
                        detail=r["detail"],
                        genius_id=r["genius_id"],
                        formation_origine=r["formation_origine"],
                    )
                    for r in lignes
                ]
                for relation in relations:
                    if relation.related_artist_id is None:
                        relation.related_artist_id = self._id_par_nom(conn, relation.related_name)
                return relations
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_artist_relations({artist_id}): {e}")
            return []

    def ids_spotify_connus(self, artist_id: int) -> set[str]:
        """Profils Spotify CONNUS de l'artiste, hors `artists.spotify_id` (porté
        par la fiche) : ceux que lie sa fiche MusicBrainz (e53), et l'ID des
        ALIAS confirmés qui sont en base. Gate d'identité Spotify
        (`ids_artiste_attendus`). Les formations n'en sont pas : leur URI ne
        prouve pas qu'un morceau est à l'artiste."""
        ids_alias = [
            r.related_artist_id
            for r in self.get_artist_relations(artist_id)
            if r.kind == "alias" and r.related_artist_id
        ]
        try:
            with self.engine.connect() as conn:
                connus = set(
                    conn.execute(
                        select(artist_spotify_ids.c.spotify_id).where(
                            artist_spotify_ids.c.artist_id == artist_id
                        )
                    ).scalars()
                )
                if ids_alias:
                    connus |= set(
                        conn.execute(
                            select(artists.c.spotify_id).where(artists.c.id.in_(ids_alias))
                        ).scalars()
                    )
                return {s for s in connus if s}
        except SQLAlchemyError as e:
            logger.error(f"Erreur ids_spotify_connus({artist_id}): {e}")
            return set()

    def record_artist_spotify_ids(self, artist_id: int, ids, source: str) -> int:
        """REMPLACE les profils Spotify qu'une source lie à l'artiste (elle vient
        de tout relire) ; les autres sources restent. Rend le nombre écrit."""
        maintenant = datetime.now()
        uniques = sorted({i for i in ids or () if i})
        with self._ecrire_artiste() as conn:
            avant = set(
                conn.execute(
                    select(artist_spotify_ids.c.spotify_id).where(
                        (artist_spotify_ids.c.artist_id == artist_id)
                        & (artist_spotify_ids.c.source == source)
                    )
                ).scalars()
            )
            if set(uniques) - avant:  # un profil AJOUTÉ (un retrait ne rend rien trouvable)
                self._invalider(conn, artist_id, "identite_spotify")
            conn.execute(
                delete(artist_spotify_ids).where(
                    (artist_spotify_ids.c.artist_id == artist_id)
                    & (artist_spotify_ids.c.source == source)
                )
            )
            if uniques:
                conn.execute(
                    insert(artist_spotify_ids),
                    [
                        {
                            "artist_id": artist_id,
                            "spotify_id": i,
                            "source": source,
                            "seen_at": maintenant,
                        }
                        for i in uniques
                    ],
                )
        return len(uniques)

    def confirmer_profil_spotify(self, artist_id: int, spotify_id: str) -> bool:
        """AJOUTE un profil Spotify confirmé à la main (source `manual`), sans
        toucher aux autres : le gate des homonymes l'accepte désormais. Rend
        False s'il était déjà confirmé."""
        if spotify_id in self._profils_manuels(artist_id):
            return False
        with self._ecrire_artiste() as conn:
            self._invalider(conn, artist_id, "identite_spotify")
            conn.execute(
                insert(artist_spotify_ids).values(
                    artist_id=artist_id,
                    spotify_id=spotify_id,
                    source="manual",
                    seen_at=datetime.now(),
                )
            )
        return True

    def retirer_profil_spotify(self, artist_id: int, spotify_id: str) -> bool:
        """RETIRE un profil Spotify refusé (homonyme) : l'ID de l'artiste s'il
        est celui-là, avec les auditeurs mensuels lus sur ce profil (Go Getters,
        28 206 d'un groupe de rockabilly, 2026-11-25), et ses lignes
        `artist_spotify_ids`. À appeler avec
        `corrections_fiches.memoriser_profil_spotify_refuse`, sinon le vote
        suivant le reposerait. Rend True si quelque chose a été retiré."""
        with self._ecrire_artiste() as conn:
            efface = conn.execute(
                update(artists)
                .where((artists.c.id == artist_id) & (artists.c.spotify_id == spotify_id))
                .values(spotify_id=None, spotify_monthly_listeners=None, updated_at=datetime.now())
            ).rowcount
            lignes = conn.execute(
                delete(artist_spotify_ids).where(
                    (artist_spotify_ids.c.artist_id == artist_id)
                    & (artist_spotify_ids.c.spotify_id == spotify_id)
                )
            ).rowcount
            if efface or lignes:
                self._invalider(conn, artist_id, "identite_spotify")
        return bool(efface or lignes)

    def _profils_manuels(self, artist_id: int) -> set[str]:
        with self.engine.connect() as conn:
            return set(
                conn.execute(
                    select(artist_spotify_ids.c.spotify_id).where(
                        (artist_spotify_ids.c.artist_id == artist_id)
                        & (artist_spotify_ids.c.source == "manual")
                    )
                ).scalars()
            )

    def membres_de_formation(self, related_name: str) -> tuple[int | None, list[tuple[str, int]]]:
        """`(ID Genius de la formation, [(nom, ID Genius) de nos membres])` :
        les artistes de la base liés à CETTE formation (nom normalisé égal ;
        lien confirmé ou proposé), avec leur ID Genius. La règle de nature
        mesure leur part dans les morceaux de la formation (`formations_genius`)."""
        cible = normalize_name(related_name)
        formation_id, membres = None, {}
        if not cible:
            return None, []
        with self.engine.connect() as conn:
            lignes = conn.execute(
                text(
                    "SELECT r.related_name, r.genius_id, a.name, a.genius_id AS membre_id "
                    "FROM artist_relations r JOIN artists a ON a.id = r.artist_id "
                    "WHERE r.kind = 'member_of' AND r.status IN ('confirmed', 'proposed')"
                )
            ).mappings()
            for ligne in lignes:
                if normalize_name(ligne["related_name"]) != cible:
                    continue
                formation_id = formation_id or ligne["genius_id"]
                if ligne["membre_id"]:
                    membres[ligne["name"]] = int(ligne["membre_id"])
        return formation_id, sorted(membres.items())

    def membres_portant_isrc(self, artist_id: int, isrc: str) -> list[int]:
        """Les membres de la formation `artist_id` (liens `has_member`
        confirmés, membre en base) qui ont une fiche à cet ISRC. Une réédition
        créditée à la formation réunit parfois les albums SOLO de ses membres
        (*OSO / Hat Trick* de Caballero & JeanJass, 2026-11-20)."""
        membres = [
            r.related_artist_id
            for r in self.get_artist_relations(artist_id)
            if r.kind == "has_member" and r.related_artist_id is not None
        ]
        if not membres or not isrc:
            return []
        with self.engine.connect() as conn:
            lignes = conn.execute(
                text(
                    "SELECT DISTINCT artist_id FROM tracks WHERE artist_id IN "
                    f"({', '.join(str(int(m)) for m in membres)}) "
                    "AND isrc IS NOT NULL AND UPPER(isrc) = :isrc"
                ),
                {"isrc": isrc.upper()},
            ).scalars()
            return sorted(int(x) for x in lignes)

    def liens_de_formation(self, related_name: str) -> list[dict]:
        """Les liens `member_of` confirmés de TOUS nos membres vers cette
        formation (nom normalisé égal) : `{artist_id, related_name, formation,
        formation_origine}`. Une nature est une propriété de la formation."""
        cible = normalize_name(related_name)
        if not cible:
            return []
        with self.engine.connect() as conn:
            lignes = conn.execute(
                text(
                    "SELECT artist_id, related_name, formation, formation_origine "
                    "FROM artist_relations WHERE kind = 'member_of' AND status = 'confirmed'"
                )
            ).mappings()
            return [dict(x) for x in lignes if normalize_name(x["related_name"]) == cible]

    def nature_connue_pour(self, related_name: str, *, humaine: bool = False) -> str | None:
        """Nature déjà choisie pour CETTE formation, quel qu'en soit le membre.

        La nature est une propriété de la FORMATION : L'Animalerie est un
        collectif pour tout le monde. Elle est pourtant stockée sur le lien —
        parce que la formation n'est pas toujours en base — donc rien
        n'empêcherait structurellement qu'un membre la déclare « groupe » et un
        autre « collectif ». La fenêtre pré-remplit avec ce que renvoie cette
        méthode : la divergence devient un geste délibéré au lieu d'un oubli.

        Comparaison par nom NORMALISÉ, comme le rattachement. `humaine` : les
        seules natures choisies à la main (e65) — une nature posée par règle se
        recalcule, elle ne fait pas foi pour un nouveau membre.
        """
        cible = normalize_name(related_name)
        if not cible:
            return None
        try:
            with self.engine.connect() as conn:
                lignes = conn.execute(
                    text(
                        "SELECT related_name, formation FROM artist_relations "
                        "WHERE formation IS NOT NULL AND status = 'confirmed'"
                        + (" AND formation_origine IS NULL" if humaine else "")
                    )
                ).mappings()
                for ligne in lignes:
                    if normalize_name(ligne["related_name"]) == cible:
                        return ligne["formation"]
        except SQLAlchemyError as e:
            logger.error(f"Erreur nature_connue_pour({related_name!r}): {e}")
        return None

    def ids_discographie_reunie(self, artist_id: int) -> list[int]:
        """`artist_id` + ceux de ses GROUPES, pour une lecture par UNION.

        La discographie d'un membre inclut ce qu'il a sorti avec ses groupes ; on
        l'obtient en élargissant la LECTURE, jamais en recopiant des morceaux —
        `UNIQUE(title, artist_id)` l'interdirait, et cela doublerait streams et
        certifications.

        **Ne concerne que les `groupe`.** Un COLLECTIF n'apporte pas tous ses
        morceaux : seulement ceux où le membre est présent, ce qui n'est pas une
        union d'identifiants mais un filtrage morceau par morceau — voir
        `discographie_reunie`.

        Seuls les liens `member_of` élargissent : un groupe ne récupère pas les
        albums solo de ses membres. IAM n'est pas l'auteur de « Où je vis ».

        Et seulement ceux qualifiés `groupe` (2026-09-23) : une formation
        confirmée SANS nature n'absorbe plus rien — `NULL != 'collectif'` la
        faisait lire comme un groupe, soit toute sa discographie apportée au
        membre sur la foi d'un choix que personne n'avait fait.

        Un seul niveau, volontairement : pas de transitivité. Un membre d'un
        groupe dont un membre est dans un autre groupe n'hérite pas du troisième.
        L'ordre est stable, l'artiste lui-même toujours en tête.
        """
        ids = [artist_id]
        for rel in self.get_artist_relations(artist_id):
            if (
                rel.kind == "member_of"
                and rel.formation == "groupe"
                and rel.related_artist_id not in (None, *ids)
            ):
                ids.append(rel.related_artist_id)
        return ids

    def ids_collectifs(self, artist_id: int) -> list[int]:
        """Identifiants des COLLECTIFS dont l'artiste est membre (et qui sont en base)."""
        return [
            rel.related_artist_id
            for rel in self.get_artist_relations(artist_id)
            if rel.kind == "member_of"
            and rel.formation == "collectif"
            and rel.related_artist_id is not None
        ]

    def noms_des_formations(self, artist_id: int) -> set[str]:
        """Les noms des GROUPES et COLLECTIFS dont l'artiste est membre.

        Sert à savoir si un morceau est signé par une de ses formations — ce qui
        change le SENS d'un rôle secondaire, sans rien changer à la donnée.
        """
        return {
            rel.related_name
            for rel in self.get_artist_relations(artist_id)
            if rel.kind == "member_of" and rel.related_name
        }

    def noms_de_lartiste(self, artist_id: int, nom: str) -> set[str]:
        """Le nom de l'artiste et ses alias confirmés — sous lesquels le chercher.

        Un membre est crédité tantôt sous son nom, tantôt sous un alias : ne
        chercher que le premier raterait les morceaux du collectif signés de
        l'autre.

        Un alias de moins de `ALIAS_LETTRES_MIN` lettres ou chiffres (« Em »,
        « M&M » d'Eminem, confirmés par MusicBrainz ET Discogs) n'est pas un nom
        sous lequel chercher : la RIAA balayait « Em » sans fin (2026-11-02, run
        figé), et tout crédit « Em … » le rapprocherait par mots entiers.
        """
        noms = {nom} if nom else set()
        noms |= {
            rel.related_name
            for rel in self.get_artist_relations(artist_id)
            if rel.kind == "alias"
            and rel.related_name
            and sum(c.isalnum() for c in rel.related_name) >= ALIAS_LETTRES_MIN
        }
        return noms

    def discographie_reunie(
        self, artist: "Artist", *, une_par_enregistrement: bool = True
    ) -> list["Track"]:
        """Morceaux de l'artiste, de ses GROUPES, et sa part dans ses COLLECTIFS.

        **Le cœur du lot 3.** Les deux natures de formation ne se lisent pas de
        la même façon, et c'est la seule chose qui les distingue vraiment :

          · un **groupe** (IAM, L'Or du Commun) apporte TOUS ses morceaux — ses
            membres font la formation, ce qu'elle sort est à eux ;
          · un **collectif** (L'Animalerie) n'apporte que les morceaux où le
            membre est PRÉSENT (écriture, production, performance). Un collectif
            est une maison : tout le monde n'y travaille pas toujours ensemble.

        Aucune ligne n'est dupliquée : on lit plus large, on n'écrit rien. Les
        doublons de morceaux (un même titre lu deux fois par deux chemins) sont
        écartés sur l'identité métier de `Track`.

        Un groupe DATÉ (`begin_date`/`end_date`) n'apporte que ce qui est sorti
        pendant l'appartenance (2026-09-24) — voir `_filtrer_par_periode`. Ce
        qui est écarté est compté dans `artist.hors_periode`, pour que la GUI le
        dise : un morceau qui disparaît sans un mot ressemble à une perte.
        Un collectif n'est jamais filtré par date : le crédit prouve déjà la
        présence, mieux qu'une date.

        `une_par_enregistrement` (2026-12-24) : la même piste chez l'artiste et
        chez sa formation, sans page Genius pour les relier, n'entre qu'une fois
        (`_sans_la_copie_d_une_formation`). Le comparateur Deezer la demande
        entière : chaque ligne y répond d'une piste du catalogue.
        """
        vus, resultat = set(), []
        formations = self.noms_des_formations(artist.id)
        noms = self.noms_de_lartiste(artist.id, artist.name)
        periodes = self._periodes_des_groupes(artist.id)
        artist.hors_periode = {}
        for aid in self.ids_discographie_reunie(artist.id):
            morceaux = self.get_artist_tracks(aid)
            if aid in periodes:
                nom_groupe, debut, fin = periodes[aid]
                morceaux, exclus = self._filtrer_par_periode(aid, morceaux, debut, fin, noms)
                if exclus:
                    artist.hors_periode[nom_groupe] = exclus
            for track in morceaux:
                if track not in vus:
                    track.membre_de_la_formation = _signe_par_une_formation(track, formations)
                    # Marqué dès qu'il vient d'ailleurs : sans ça, on ne
                    # distinguerait plus ce que l'artiste a sorti de ce que sa
                    # formation a sorti, et le tableau mentirait par omission.
                    track.via_group = None if aid == artist.id else track.artist.name
                    vus.add(track)
                    resultat.append(track)

        for collectif_id in self.ids_collectifs(artist.id):
            for track in self.get_artist_tracks(collectif_id):
                if track not in vus and track.personne_presente(noms):
                    track.via_group = track.artist.name
                    vus.add(track)
                    resultat.append(track)
        return _sans_la_copie_d_une_formation(resultat) if une_par_enregistrement else resultat

    def _periodes_des_groupes(
        self, artist_id: int
    ) -> dict[int, tuple[str, str | None, str | None]]:
        """{id du groupe: (nom, début, fin)} pour les GROUPES en base qui portent
        au moins une borne. Un groupe sans date n'y figure pas : rien à filtrer."""
        return {
            rel.related_artist_id: (rel.related_name, rel.begin_date, rel.end_date)
            for rel in self.get_artist_relations(artist_id)
            if rel.kind == "member_of"
            and rel.formation == "groupe"
            and rel.related_artist_id is not None
            and (rel.begin_date or rel.end_date)
        }

    def _dates_de_sortie(self, groupe_id: int) -> dict[int, str]:
        """{track_id: date AVEC SA PRÉCISION} des morceaux d'un artiste, en UNE
        requête. La colonne `release_date` est toujours complète — un « 2003 »
        de Genius y vaut `2003-01-01` et passerait pour un jour précis ; seule
        l'observation porte la précision. Même verdict que la colonne
        (`resoudre_date_de_sortie`), sans son `completer`."""
        par_morceau: dict[int, list[Observation]] = {}
        try:
            with self.engine.connect() as conn:
                lignes = conn.execute(
                    text(
                        "SELECT o.track_id, o.value, o.source, o.confidence "
                        "FROM observations o JOIN tracks t ON t.id = o.track_id "
                        "WHERE o.field = 'release_date' AND t.artist_id = :aid"
                    ),
                    {"aid": groupe_id},
                ).mappings()
                for r in lignes:
                    par_morceau.setdefault(r["track_id"], []).append(
                        Observation(
                            field="release_date",
                            value=r["value"],
                            source=r["source"],
                            confidence=r["confidence"],
                        )
                    )
        except SQLAlchemyError as e:
            # Repli : la colonne (précision au jour). Filtrer sur une date un
            # peu trop précise vaut mieux que ne rien réunir.
            logger.warning(f"Précision des dates du groupe #{groupe_id} illisible : {e}")
            return {}
        dates = {}
        for track_id, observations in par_morceau.items():
            verdict = resoudre_date_de_sortie(observations)
            if verdict is not None and verdict.value:
                dates[track_id] = verdict.value
        return dates

    def _filtrer_par_periode(self, groupe_id, morceaux, debut, fin, noms) -> tuple[list, int]:
        """(morceaux gardés, nombre écarté) d'un groupe daté.

        Trois verdicts (`dates.position_dans_la_periode`) :
          · DEDANS — gardé (sans date de sortie aussi : rien ne prouve le contraire) ;
          · DEHORS — écarté ;
          · CHARNIÈRE — l'année de début ou de fin, que la précision ne tranche
            pas : gardé seulement s'il y a une PREUVE de présence. Un crédit
            nominatif (`personne_presente`, la règle des collectifs), ou le
            DISQUE : un membre crédité sur au moins `SEUIL_PRESENCE_ALBUM` d'un
            disque d'au moins `MIN_TITRES_ALBUM` titres faisait partie du groupe
            quand il est sorti — ses titres charnière sont gardés même sans
            crédit (le groupe est souvent crédité à la place de ses membres).
            Le ratio porte sur TOUT le disque : un album s'étale sur plusieurs
            dates (singles extraits avant).
        """
        from src.utils import dates as _dates
        from src.utils.title_matching import cle_album

        precises = self._dates_de_sortie(groupe_id)
        positions = {}
        for t in morceaux:
            sortie = precises.get(t.id) or t.release_date
            positions[id(t)] = _dates.position_dans_la_periode(sortie, debut, fin)

        par_disque: dict[str, list] = {}
        for t in morceaux:
            if t.album:
                par_disque.setdefault(cle_album(t.album), []).append(t)
        disques_prouves = {
            cle
            for cle, titres in par_disque.items()
            if len(titres) >= MIN_TITRES_ALBUM
            and sum(t.personne_presente(noms) for t in titres) / len(titres) >= SEUIL_PRESENCE_ALBUM
        }

        def prouve(t) -> bool:
            return t.personne_presente(noms) or bool(
                t.album and cle_album(t.album) in disques_prouves
            )

        gardes, exclus = [], 0
        for t in morceaux:
            position = positions[id(t)]
            if position == _dates.DEDANS or (position == _dates.CHARNIERE and prouve(t)):
                gardes.append(t)
            else:
                exclus += 1
        return gardes, exclus

    def update_artist_kworb_totals(
        self,
        artist_id: int,
        total: int = None,
        daily: int = None,
        lead: int = None,
        feat: int = None,
        kworb_date=None,
    ) -> bool:
        """Stocke les totaux du tableau récap Kworb (page songs de l'artiste)."""
        try:
            c = artists.c
            stmt = (
                update(artists)
                .where(c.id == artist_id)
                .values(
                    kworb_total_streams=func.coalesce(total, c.kworb_total_streams),
                    kworb_daily_streams=func.coalesce(daily, c.kworb_daily_streams),
                    kworb_lead_streams=func.coalesce(lead, c.kworb_lead_streams),
                    kworb_feat_streams=func.coalesce(feat, c.kworb_feat_streams),
                    kworb_updated=func.coalesce(date_bind(kworb_date), c.kworb_updated),
                    updated_at=datetime.now(),
                )
            )
            with self.engine.begin() as conn:
                conn.execute(stmt)
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur update_artist_kworb_totals (artist_id={artist_id}): {e}")
            return False

    def update_artist_monthly_listeners(
        self,
        artist_id: int,
        spotify_listeners: int | None = None,
        ytm_listeners: int | None = None,
    ) -> bool:
        """Met à jour les auditeurs mensuels d'un artiste et enregistre l'historique."""
        try:
            from src.utils.streams_calculator import calculate_total_monthly_listeners

            total = calculate_total_monthly_listeners(spotify_listeners, ytm_listeners)
            c = artists.c
            upd = (
                update(artists)
                .where(c.id == artist_id)
                .values(
                    spotify_monthly_listeners=func.coalesce(
                        spotify_listeners, c.spotify_monthly_listeners
                    ),
                    ytm_monthly_listeners=func.coalesce(ytm_listeners, c.ytm_monthly_listeners),
                    updated_at=datetime.now(),
                )
            )
            ins = monthly_listeners_history.insert().values(
                artist_id=artist_id,
                spotify_listeners=spotify_listeners,
                ytm_listeners=ytm_listeners,
                total_estimated=total,
                recorded_at=datetime.now(),
            )
            with self.engine.begin() as conn:
                conn.execute(upd)
                conn.execute(ins)
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur update_artist_monthly_listeners (id={artist_id}): {e}")
            return False

    def oublier_auditeurs_ytm(self, artist_id: int) -> bool:
        """Retire les auditeurs YouTube Music de l'artiste, historique compris : ils
        venaient de la chaîne d'un AUTRE (André 3000 affichait ceux d'OutKast,
        2026-12-22). Ceux de Spotify restent."""
        from src.utils.streams_calculator import calculate_total_monthly_listeners

        h = monthly_listeners_history.c
        try:
            with self.engine.begin() as conn:
                conn.execute(
                    update(artists)
                    .where(artists.c.id == artist_id)
                    .values(ytm_monthly_listeners=None)
                )
                conn.execute(
                    monthly_listeners_history.delete().where(
                        h.artist_id == artist_id, h.spotify_listeners.is_(None)
                    )
                )
                for ligne in conn.execute(
                    select(h.id, h.spotify_listeners).where(
                        h.artist_id == artist_id, h.ytm_listeners.is_not(None)
                    )
                ).all():
                    conn.execute(
                        update(monthly_listeners_history)
                        .where(h.id == ligne.id)
                        .values(
                            ytm_listeners=None,
                            total_estimated=calculate_total_monthly_listeners(
                                ligne.spotify_listeners, None
                            ),
                        )
                    )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur oublier_auditeurs_ytm (id={artist_id}): {e}")
            return False

    def get_monthly_listeners_history(self, artist_id: int) -> list[dict[str, Any]]:
        """Retourne l'historique des auditeurs mensuels d'un artiste."""
        try:
            # `text()` brut : `recorded_at` (TIMESTAMP) doit revenir en STRING
            # verbatim comme au temps du legacy sqlite3 — un `select()` typé la
            # parserait en datetime (cf. get_artist_tracks / piège E2).
            with self.engine.connect() as conn:
                rows = (
                    conn.execute(
                        text(
                            "SELECT spotify_listeners, ytm_listeners, total_estimated, "
                            "recorded_at FROM monthly_listeners_history "
                            "WHERE artist_id = :aid ORDER BY recorded_at DESC"
                        ),
                        {"aid": artist_id},
                    )
                    .mappings()
                    .all()
                )
                return [
                    {
                        "spotify_listeners": r["spotify_listeners"],
                        "ytm_listeners": r["ytm_listeners"],
                        "total_estimated": r["total_estimated"],
                        "recorded_at": r["recorded_at"],
                    }
                    for r in rows
                ]
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_monthly_listeners_history (id={artist_id}): {e}")
            return []

    def update_artist_deezer_id(self, artist_id: int, deezer_id: int | None) -> bool:
        """Identifiant Deezer de l'artiste (e30) — écrivain dédié, tranché par
        l'oracle `services/deezer_identite` ou choisi à la main ; `None` efface."""
        try:
            stmt = (
                update(artists)
                .where(artists.c.id == artist_id)
                .values(deezer_id=deezer_id, updated_at=datetime.now())
            )
            with self._ecrire_artiste() as conn:
                avant = conn.execute(
                    text("SELECT deezer_id FROM artists WHERE id = :a"), {"a": artist_id}
                ).scalar()
                if deezer_id is not None and str(avant) != str(deezer_id):
                    self._invalider(conn, artist_id, "identite_deezer")
                conn.execute(stmt)
            logger.info(f"deezer_id artiste #{artist_id} mis à jour: {deezer_id}")
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur update_artist_deezer_id (artist_id={artist_id}): {e}")
            return False

    def update_artist_discogs_id(
        self, artist_id: int, discogs_id: int | None, source: str | None = None
    ) -> bool:
        """Identifiant Discogs de l'artiste — écrivain dédié, tranché par
        l'oracle `utils/discogs_identite` (vote par disques, lien
        MusicBrainz) ou choisi à la main ; `None` efface. `source` (e42) dit
        d'où il vient. Pendant de `update_artist_deezer_id`."""
        try:
            stmt = (
                update(artists)
                .where(artists.c.id == artist_id)
                .values(
                    discogs_id=discogs_id,
                    discogs_id_source=source if discogs_id is not None else None,
                    updated_at=datetime.now(),
                )
            )
            with self._ecrire_artiste() as conn:
                avant = conn.execute(
                    text("SELECT discogs_id FROM artists WHERE id = :a"), {"a": artist_id}
                ).scalar()
                if discogs_id is not None and str(avant) != str(discogs_id):
                    self._invalider(conn, artist_id, "identite_discogs")
                conn.execute(stmt)
            logger.info(f"discogs_id artiste #{artist_id} mis à jour: {discogs_id}")
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur update_artist_discogs_id (artist_id={artist_id}): {e}")
            return False

    def update_artist_spotify_id(self, artist_id: int, spotify_id: str) -> bool:
        """Met à jour le spotify_id d'un artiste."""
        try:
            stmt = (
                update(artists)
                .where(artists.c.id == artist_id)
                .values(spotify_id=spotify_id, updated_at=datetime.now())
            )
            with self._ecrire_artiste() as conn:
                avant = conn.execute(
                    text("SELECT spotify_id FROM artists WHERE id = :a"), {"a": artist_id}
                ).scalar()
                if spotify_id is not None and str(avant) != str(spotify_id):
                    self._invalider(conn, artist_id, "identite_spotify")
                conn.execute(stmt)
            logger.info(f"spotify_id artiste #{artist_id} mis à jour: {spotify_id}")
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur update_artist_spotify_id (artist_id={artist_id}): {e}")
            return False

    def set_artist_image_path(self, artist_id: int, path: str) -> bool:
        """Persiste le chemin (relatif à IMAGES_DIR) de la photo de profil.

        Chantier « Media » : posé par `media_enricher.apply_images` puis sauvé
        (l'enricher mute l'objet, l'appelant sauve — pattern `apply_certifications`)."""
        try:
            stmt = (
                update(artists)
                .where(artists.c.id == artist_id)
                .values(image_path=path, updated_at=datetime.now())
            )
            with self.engine.begin() as conn:
                conn.execute(stmt)
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur set_artist_image_path (artist_id={artist_id}): {e}")
            return False
