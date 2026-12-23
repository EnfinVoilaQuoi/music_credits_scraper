"""Repository des morceaux, albums et crédits.

Toute la persistance liée aux `tracks` (save/get/delete/merge), aux crédits et
aux albums (streams Kworb/YTM). Utilisé comme base de `DataManager`, qui fournit
`self.engine` (moteur SQLAlchemy Core, délégué à `Database`). Comportement
constant vs l'ancien `data_manager.py` (refonte 1.5 puis bascule Core phase E2).

Les méthodes sont réparties par sujet dans `src/utils/depot/` (§6 de la revue du
2026-12-22) ; restent ici la fiche elle-même : la créer, la lire, la supprimer.
"""

import time
from datetime import datetime

from sqlalchemy import func, select, text, update
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import SQLAlchemyError

from src.models import Track
from src.persistence.schema import artists, tracks
from src.utils.corrections_fiches import comptes_ailleurs, credits_refuses_par_personne
from src.utils.credit_normalize import cle_de_doublon
from src.utils.credit_sources import fondre_graphies, retirer_source, retirer_source_en_base
from src.utils.credits_genius_api import sans_provisoires_couverts
from src.utils.credits_genius_api import unir as unir_credits
from src.utils.depot.albums import DepotAlbums
from src.utils.depot.commun import (
    _AUDIO_OBS_FIELDS,
    _HOMONYME_INTERDIT,
    CHAMP_COMPTEURS_YTM,
    COMPTEUR_SANS_VIDEO,
    FicheAmbigue,
    ecart_spotify_principal,
    lire_compteurs_ytm,
    source_lien_retenue,
    total_ytm,
)
from src.utils.depot.credits import DepotCredits
from src.utils.depot.credits_album import DepotCreditsAlbum
from src.utils.depot.editions import DepotEditions
from src.utils.depot.fusion import DepotFusion
from src.utils.depot.identifiants import DepotIdentifiants
from src.utils.depot.mesures import DepotMesures
from src.utils.depot.observations import DepotObservations
from src.utils.depot.paroles import DepotParoles
from src.utils.depot.parutions import DepotParutions
from src.utils.depot.parutions_sources import DepotParutionsSources
from src.utils.depot.relations import DepotRelations
from src.utils.depot.reparations import DepotReparations
from src.utils.depot.singles_fondus import DepotSinglesFondus
from src.utils.depot.spotify_ids import DepotSpotifyIds
from src.utils.depot.streams import DepotStreams
from src.utils.depot.verdicts import DepotVerdicts
from src.utils.depot.videos import DepotVideos
from src.utils.inedits import constat_a_ecrire
from src.utils.logger import get_logger
from src.utils.participation import SQL_SIGNATURES_DE_DISQUES
from src.utils.projets_en_base import regrouper_en_base
from src.utils.title_matching import cle_album, clean_stored_title
from src.utils.track_mapper import _clean_duration, track_from_row
from src.utils.track_soeurs import effacer_chez_les_soeurs, synchroniser_soeurs
from src.utils.version_descriptors import titre_generique
from src.utils.version_heritage import sans_heritage_couvert

__all__ = [
    "CHAMP_COMPTEURS_YTM",
    "COMPTEUR_SANS_VIDEO",
    "FicheAmbigue",
    "TrackRepository",
    "ecart_spotify_principal",
    "lire_compteurs_ytm",
    "source_lien_retenue",
    "total_ytm",
]

logger = get_logger(__name__)


class TrackRepository(
    DepotVerdicts,
    DepotObservations,
    DepotMesures,
    DepotParoles,
    DepotStreams,
    DepotVideos,
    DepotEditions,
    DepotSpotifyIds,
    DepotIdentifiants,
    DepotCredits,
    DepotCreditsAlbum,
    DepotRelations,
    DepotFusion,
    DepotParutions,
    DepotParutionsSources,
    DepotSinglesFondus,
    DepotAlbums,
    DepotReparations,
):
    """Persistance des morceaux, crédits et albums. Requiert `self.engine`."""

    _COLONNES_FICHE_EXISTANTE = (
        "SELECT id, is_featuring, primary_artist_name, "
        "lyrics, has_lyrics, lyrics_scraped_at, "
        # Les colonnes d'IDENTITÉ, pour comparer avant d'écrire.
        "genius_id, spotify_id, isrc, discogs_id, deezer_id, album FROM tracks "
    )

    def _fiche_existante(self, conn, track: Track):
        """La fiche que `track` met à jour, ou `None` pour une création (e36).

        Le titre ne suffit plus : deux morceaux Genius DIFFÉRENTS peuvent porter
        le même titre chez un artiste (sa version et la cover d'un tiers dont il
        est l'auteur), et les retrouver par titre les fusionnait.

          1. `track.id` connu ⇒ cette fiche (l'objet vient de la base) ;
          2. `genius_id` connu ⇒ la fiche de même genius_id ; sinon une fiche
             SANS genius_id au même titre, ADOPTÉE (créée par Deezer / Kworb,
             Genius la publie ensuite) ; sinon création — même si une fiche au
             même titre porte un AUTRE genius_id ;
          3. sans genius_id (Deezer, remix Kworb) ⇒ par titre : une fiche la
             complète ; plusieurs (homonymes) ⇒ refus, jamais de choix au hasard.
        """
        artiste = track.artist.id

        def _une(where: str, params: dict):
            return (
                conn.execute(text(self._COLONNES_FICHE_EXISTANTE + where), params).mappings().all()
            )

        if track.id:
            lignes = _une("WHERE id = :id AND artist_id = :a", {"id": track.id, "a": artiste})
            if lignes:
                return lignes[0]
        if track.genius_id:
            lignes = _une(
                "WHERE artist_id = :a AND genius_id = :g", {"a": artiste, "g": track.genius_id}
            )
            if lignes:
                return lignes[0]
            lignes = _une(
                "WHERE artist_id = :a AND title = :t AND genius_id IS NULL",
                {"a": artiste, "t": track.title},
            )
            if lignes and titre_generique(track.title):
                # « Interlude », « Intro » : un par projet, parfois plusieurs.
                # Le titre seul ne désigne pas la fiche — l'ALBUM doit concorder,
                # sinon l'interlude d'un disque adopterait celui d'un autre.
                cle = cle_album(track.album) if track.album else None
                lignes = [r for r in lignes if cle and cle_album(r["album"]) == cle]
            return lignes[0] if lignes else None
        lignes = _une("WHERE artist_id = :a AND title = :t", {"a": artiste, "t": track.title})
        if len(lignes) > 1:
            raise FicheAmbigue(
                f"« {track.title} » désigne {len(lignes)} fiches de l'artiste {artiste} "
                f"(ids {[r['id'] for r in lignes]}) et le morceau n'a pas de genius_id : "
                "rattachement refusé plutôt que deviné"
            )
        return lignes[0] if lignes else None

    def save_track(self, track: Track) -> int:
        """Sauvegarde ou met à jour un morceau.

        E7-D1 : les colonnes AUDIO (bpm, bpm_alt, bpm_source, bpm_confidence, key,
        mode, key_mode_source, musical_key, time_signature, reccobeats_resolution)
        ne sont PLUS écrites — la vérité vit dans `observations` (upsert ci-dessous),
        relue par la réconciliation du mapper (E6). Les colonnes restent (gelées)
        jusqu'au drop E7-D2 et servent de fallback pour un morceau sans observation.
        """
        # Écriture en `text()` via `engine.begin()` (transaction Core, commit/
        # rollback auto). Le gros UPDATE COALESCE/CASE et l'INSERT gardent leur SQL
        # verbatim (déjà en paramètres nommés depuis A3) : les binds `text()` ne
        # sont PAS typés → les strings de date (release_date, last_scraped…)
        # passent verbatim au driver, ce qui CONTOURNE le piège d'écriture
        # TIMESTAMP (qui refuse les strings sur un bind typé, cf. date_bind).
        # `_ecrire` (chantier A) : recalcul de la fiche et de ses sœurs au commit.
        with self._ecrire() as conn:
            if not track.artist or not track.artist.id:
                raise ValueError("Le morceau doit avoir un artiste avec un ID")

            # Point de passage UNIQUE de tout titre vers la base : c'est ici que
            # les caractères invisibles sont retirés. Le SELECT ci-dessous
            # cherche donc la fiche par son titre PROPRE — un titre pollué
            # retombe sur l'existante au lieu d'en créer une seconde, et le
            # doublon devient impossible plutôt que réparable. L'objet en
            # mémoire est corrigé lui aussi, sans quoi il divergerait de la base
            # jusqu'au prochain rechargement.
            track.title = clean_stored_title(track.title)
            # Même passage pour le nom de disque (2026-09-24) : Genius sert
            # « J.O.$ » avec un espace final, `releases` et `albums` le stockent
            # nettoyé — 130 fiches ne rejoignaient plus leur ligne `albums`
            # (streams d'album, nature EP/Album) par l'égalité de titre.
            if track.album is not None:
                track.album = clean_stored_title(track.album) or None

            # Second point de passage unique, même principe (lot B-bis) : toute
            # durée entrant en base est ramenée en SECONDES ici. SQLite accepte
            # n'importe quel type dans une colonne INTEGER, et 19 valeurs y
            # étaient écrites « 2:30 » — e24 les a normalisées, mais normaliser
            # n'est pas réparer : sans garde à l'entrée, la passe suivante en
            # réintroduit, et tout lecteur en `text()` brut s'y casse (l'audit
            # Spotify l'a fait). La coercition est celle du mapper, PARTAGÉE.
            #
            # Le log SIGNALE l'écrivain fautif, qu'aucun grep n'avait su
            # nommer : la valeur est corrigée, mais on veut savoir d'où elle
            # vient — c'est le diagnostic ET le correctif au même endroit.
            if track.duration is not None and not isinstance(track.duration, int):
                brute = track.duration
                track.duration = _clean_duration(brute)
                logger.warning(
                    f"⏱️ Durée non entière reçue pour « {track.title} » : "
                    f"{brute!r} → {track.duration!r} (normalisée à l'entrée)"
                )

            # Un objet NEUF (sans id) n'a jamais lu les crédits de la fiche sur
            # laquelle il retombe : réécrire la table depuis lui les effacerait
            # (2026-10-15/16 : Diam's, Népal, OrelSan relancés sous un nom
            # mal accentué, discographie vue VIDE — 528 fiches ont perdu leurs
            # crédits scrapés au profit des seuls 🎫 de l'API).
            objet_neuf = track.id is None
            existing_track = self._fiche_existante(conn, track)

            if existing_track:
                track.id = existing_track["id"]
                if objet_neuf:
                    # Une source RELUE par cet objet (page Genius, disque
                    # Discogs) remplace la sienne : seules les autres s'unissent.
                    relues = {
                        source
                        for frais, source in (
                            (track._credits_genius_frais, "genius"),
                            (track._credits_discogs_frais, "discogs"),
                        )
                        if frais
                    }
                    en_base = self._get_track_credits(conn, track.id)
                    for source in relues:
                        en_base = retirer_source(en_base, source)
                    track.credits = unir_credits(en_base, track.credits)
                self._signaler_identites_concurrentes(track, existing_track)
                if track.is_featuring is None:
                    # L'objet reflète ce que la base garde (COALESCE ci-dessous).
                    track.is_featuring = bool(existing_track["is_featuring"])
                # NB : plus de « préservation » ici. Les anciens blocs gardés par
                # `not hasattr(track, "is_featuring"/"lyrics")` étaient morts (champs
                # de la dataclass → hasattr toujours vrai) et, de toute façon,
                # redondants : les paroles sont préservées par le COALESCE de
                # l'UPDATE ci-dessous, is_featuring aussi quand l'objet ne le
                # renseigne pas (tri-état, 2026-09-25). La fusion
                # en mémoire des données enrichies se fait en amont côté worker
                # (gui/workers/retrieval.py).

            # `certifications`, `album_certifications` et `relationships` ne sont
            # PLUS écrites ici : elles ont leurs écrivains dédiés
            # (`record_certifications` / `record_relationships`). `save_track` les
            # protégeait par `CASE WHEN … = '[]'`, ce qui rendait tout RETRAIT
            # impossible — cf. les 21 certifications fautives du 2026-09-06.

            # Paramètres NOMMÉS : un seul dict {colonne: valeur}, lié par nom
            # (:col). L'ordre des ~44 valeurs ne peut plus se désynchroniser du
            # SQL (cause de bugs positionnels). Le même dict sert à l'UPDATE et
            # à l'INSERT ; sqlite3 ignore les clés non référencées.
            # NB : SEULS key/mode/spotify_page_title ne sont pas des champs de la
            # dataclass Track (posés dynamiquement par le mapper) → getattr requis.
            # Les autres colonnes sont des champs garantis → accès direct.
            params = {
                "title": track.title,
                "artist_id": track.artist.id,
                "album": track.album,
                "track_number": track.track_number,
                "release_date": track.release_date,
                "genius_id": track.genius_id,
                "spotify_id": track.spotify_id,
                "discogs_id": track.discogs_id,
                "isrc": track.isrc,
                # e17 : date de la dernière résolution d'ID Spotify menée à
                # terme. COALESCE à l'UPDATE — un run qui ne cherche pas l'ID
                # ne doit pas effacer le constat d'un run précédent.
                "spotify_id_checked_at": track.spotify_id_checked_at,
                # e19 : identifiants Deezer + drapeau « paroles explicites ».
                "deezer_id": track.deezer_id,
                # e41 : COALESCE à l'UPDATE, comme e17.
                "deezer_checked_at": track.deezer_checked_at,
                "deezer_url": track.deezer_url,
                # e43 : identité (le premier renseigne) + constat en COALESCE.
                "apple_music_id": track.apple_music_id,
                "apple_music_checked_at": track.apple_music_checked_at,
                # e45 : constat en COALESCE (un run sans prefill ne l'efface pas).
                "genius_detail_checked_at": track.genius_detail_checked_at,
                "explicit_lyrics": track.lyrics.explicit,
                # E7-D1 : les colonnes audio ne sont plus écrites (pilotées par les
                # observations, reconcile au mapper) → clés retirées de params.
                "duration": track.duration,
                "genre": track.genre,
                "genius_url": track.genius_url,
                "spotify_url": track.spotify_url,
                "youtube_url": track.youtube_url,
                "youtube_url_source": track.youtube_url_source,
                "is_featuring": track.is_featuring,
                "primary_artist_name": track.primary_artist_name,
                "secondary_role": track.secondary_role,
                "lyrics": track.lyrics.text,
                "lyrics_scraped_at": track.lyrics.scraped_at,
                "lyrics_source": track.lyrics.source,
                "lyrics_synced": track.lyrics.synced,
                "lyrics_synced_source": track.lyrics.synced_source,
                "lyrics_synced_confidence": track.lyrics.synced_confidence,
                "has_lyrics": bool(track.lyrics.text),  # INSERT uniquement
                # e27 : tri-état, COALESCE — un flux qui ne scrape pas les
                # paroles envoie None et ne doit pas effacer le constat.
                "instrumental": track.lyrics.instrumental,
                # e34 : même tri-état, même COALESCE — un flux qui ignore la
                # question envoie None et n'efface pas le constat. `0` n'est
                # écrit que pour LEVER un inédit dont une trace de plateforme
                # prouve la sortie (`constat_a_ecrire`) : Genius retire son
                # astérisque sans nous prévenir.
                "unreleased": constat_a_ecrire(track),
                "anecdotes": track.anecdotes,
                "spotify_page_title": track.spotify_page_title,
                # Chantier « Media » : chemins d'images (kind/vues vidéo passent par
                # update_track_video_views, jamais ici).
                "cover_path": track.media.cover_path,
                "yt_thumbnail_path": track.media.yt_thumbnail_path,
                "now": datetime.now(),
                "last_scraped": track.last_scraped,
            }

            if existing_track:
                params["id"] = track.id
                # UPDATE NON-DESTRUCTIF : COALESCE préserve la valeur existante
                # quand le track entrant n'a pas la donnée (None). Évite qu'un
                # re-fetch de discographie (API Genius, champs vides) écrase
                # les données enrichies (lyrics, BPM, key, spotify_id...).
                #
                # is_featuring : COALESCE depuis le 2026-09-25 (tri-état). Un
                # True/False EXPLICITE écrase toujours ; seul « non renseigné »
                # (None, un `Track` neuf) préserve la base. Une transition
                # voulue sans reconstruire l'objet : `record_relation_artiste`.
                conn.execute(
                    text("""
                    UPDATE tracks
                    SET album = COALESCE(:album, album),
                        track_number = COALESCE(:track_number, track_number),
                        release_date = COALESCE(:release_date, release_date),
                        -- IDENTITÉ : « le premier renseigne, personne ne
                        -- remplace » (2026-09-08). Le COALESCE d'avant rendait
                        -- la valeur ENTRANTE dès qu'elle était non nulle — et
                        -- ATTENTION, pas de « deux-points » dans un commentaire
                        -- de `text()` : SQLAlchemy y verrait un paramètre lié.
                        -- Le commentaire d'origine disait
                        -- « non destructif », ce qui n'est vrai que face à un
                        -- NULL : un identifiant entrant écrasait en silence celui
                        -- qui était en base, et « la dernière écriture gagne »
                        -- n'est pas une règle, c'est un effet de bord de l'ordre
                        -- d'exécution. Rien n'est perdu pour autant : un second
                        -- ID Spotify est presque toujours une autre ÉDITION du
                        -- même enregistrement, et `track_spotify_ids` (e23) la
                        -- garde. Changer le principal redevient un geste
                        -- EXPLICITE (`clear_track_spotify_id` puis réécriture).
                        genius_id = CASE WHEN genius_id IS NULL
                                         THEN :genius_id ELSE genius_id END,
                        spotify_id = CASE WHEN spotify_id IS NULL OR spotify_id = ''
                                          THEN :spotify_id ELSE spotify_id END,
                        discogs_id = CASE WHEN discogs_id IS NULL
                                          THEN :discogs_id ELSE discogs_id END,
                        isrc = CASE WHEN isrc IS NULL OR isrc = ''
                                    THEN :isrc ELSE isrc END,
                        spotify_id_checked_at = COALESCE(
                            :spotify_id_checked_at, spotify_id_checked_at),
                        deezer_id = CASE WHEN deezer_id IS NULL
                                         THEN :deezer_id ELSE deezer_id END,
                        deezer_checked_at = COALESCE(:deezer_checked_at, deezer_checked_at),
                        deezer_url = COALESCE(:deezer_url, deezer_url),
                        apple_music_id = CASE WHEN apple_music_id IS NULL
                                              THEN :apple_music_id ELSE apple_music_id END,
                        apple_music_checked_at = COALESCE(
                            :apple_music_checked_at, apple_music_checked_at),
                        genius_detail_checked_at = COALESCE(
                            :genius_detail_checked_at, genius_detail_checked_at),
                        -- COALESCE aussi : un run sans passage Deezer laisse
                        -- NULL, et NULL veut dire « jamais mesuré » — il ne
                        -- doit pas effacer un constat précédent.
                        explicit_lyrics = COALESCE(:explicit_lyrics, explicit_lyrics),
                        -- E7-D1 : colonnes audio (bpm, bpm_alt, bpm_source,
                        -- bpm_confidence, key, mode, key_mode_source, musical_key,
                        -- time_signature, reccobeats_resolution) NON écrites — la
                        -- réconciliation des observations les pilote (mapper E6).
                        -- Gelées jusqu'au drop E7-D2 ; lues en fallback si aucune obs.
                        duration = COALESCE(:duration, duration),
                        genre = COALESCE(:genre, genre),
                        genius_url = COALESCE(:genius_url, genius_url),
                        spotify_url = COALESCE(:spotify_url, spotify_url),
                        youtube_url = COALESCE(:youtube_url, youtube_url),
                        youtube_url_source = COALESCE(:youtube_url_source, youtube_url_source),
                        is_featuring = COALESCE(:is_featuring, is_featuring),
                        primary_artist_name = COALESCE(:primary_artist_name, primary_artist_name),
                        secondary_role = COALESCE(:secondary_role, secondary_role),
                        lyrics = COALESCE(:lyrics, lyrics),
                        lyrics_scraped_at = COALESCE(:lyrics_scraped_at, lyrics_scraped_at),
                        lyrics_source = COALESCE(:lyrics_source, lyrics_source),
                        lyrics_synced = COALESCE(:lyrics_synced, lyrics_synced),
                        lyrics_synced_source = COALESCE(:lyrics_synced_source, lyrics_synced_source),
                        lyrics_synced_confidence = COALESCE(:lyrics_synced_confidence, lyrics_synced_confidence),
                        has_lyrics = CASE WHEN :lyrics IS NOT NULL THEN 1 ELSE has_lyrics END,
                        instrumental = COALESCE(:instrumental, instrumental),
                        unreleased = COALESCE(:unreleased, unreleased),
                        anecdotes = COALESCE(:anecdotes, anecdotes),
                        -- Absente de cet UPDATE jusqu'au 2026-09-08, alors
                        -- qu'à l'enrichissement la ligne existe DÉJÀ : le
                        -- scraper la récupérait, les providers la posaient, la
                        -- GUI l'affichait en infobulle « pour vérification »…
                        -- et elle valait NULL sur 2 116 morceaux sur 2 116.
                        spotify_page_title = COALESCE(:spotify_page_title, spotify_page_title),
                        cover_path = COALESCE(:cover_path, cover_path),
                        yt_thumbnail_path = COALESCE(:yt_thumbnail_path, yt_thumbnail_path),
                        updated_at = :now,
                        last_scraped = COALESCE(:last_scraped, last_scraped)
                    WHERE id = :id
                """),
                    params,
                )
            else:
                if track.is_featuring is None:
                    track.is_featuring = False  # une création sans affirmation : principal
                result = conn.execute(
                    text("""
                    -- E7-D1 : colonnes audio (bpm, bpm_alt, bpm_source, bpm_confidence,
                    -- key, mode, key_mode_source, musical_key, time_signature,
                    -- reccobeats_resolution) NON insérées — pilotées par les
                    -- observations (mapper E6). NULL à l'INSERT, gelées jusqu'au drop D2.
                    INSERT INTO tracks (
                        title, artist_id, album, track_number, release_date,
                        genius_id, spotify_id, discogs_id, isrc, spotify_id_checked_at,
                        deezer_id, deezer_checked_at, deezer_url, explicit_lyrics,
                        apple_music_id, apple_music_checked_at, genius_detail_checked_at,
                        duration, genre,
                        genius_url, spotify_url, youtube_url, youtube_url_source,
                        is_featuring, primary_artist_name, secondary_role,
                        lyrics, lyrics_scraped_at, lyrics_source, lyrics_synced, lyrics_synced_source, lyrics_synced_confidence, has_lyrics, anecdotes,
                        instrumental, unreleased,
                        spotify_page_title,
                        cover_path, yt_thumbnail_path,
                        created_at, updated_at, last_scraped
                    ) VALUES (
                        :title, :artist_id, :album, :track_number, :release_date,
                        :genius_id, :spotify_id, :discogs_id, :isrc, :spotify_id_checked_at,
                        :deezer_id, :deezer_checked_at, :deezer_url, :explicit_lyrics,
                        :apple_music_id, :apple_music_checked_at, :genius_detail_checked_at,
                        :duration, :genre,
                        :genius_url, :spotify_url, :youtube_url, :youtube_url_source,
                        COALESCE(:is_featuring, 0), :primary_artist_name, :secondary_role,
                        :lyrics, :lyrics_scraped_at, :lyrics_source, :lyrics_synced, :lyrics_synced_source, :lyrics_synced_confidence, :has_lyrics, :anecdotes,
                        :instrumental, :unreleased,
                        :spotify_page_title,
                        :cover_path, :yt_thumbnail_path,
                        :now, :now, :last_scraped
                    )
                """),
                    params,
                )
                track.id = result.lastrowid

            # Supprimer les anciens crédits avant d'ajouter les nouveaux
            if track.id:
                conn.execute(
                    text("DELETE FROM credits WHERE track_id = :track_id"),
                    {"track_id": track.id},
                )

                # Sauvegarder les nouveaux crédits — sauf ceux retirés À LA MAIN
                # (data/corrections/fiches.json) : la source les ressert à chaque
                # run (« Matthieu Cabaret — Composer », compositing du clip).
                refuses = credits_refuses_par_personne(track)
                # Héritage couvert par une source directe : effacé (famille par
                # famille, cf. `version_heritage.sans_heritage_couvert`).
                track.credits = sans_heritage_couvert(track.credits)
                # Crédits PROVISOIRES de l'API Genius remplacés par un scrape.
                track.credits = sans_provisoires_couverts(track.credits)
                # Une personne à un rôle sous deux graphies : une seule ligne
                # (e71).
                artiste = track.artist.name if track.artist else None
                track.credits = fondre_graphies(track.credits, artiste)
                for credit in track.credits:
                    role = credit.role.value
                    cles = {
                        cle_de_doublon(credit.name, role),
                        cle_de_doublon(credit.name, role, credit.source, artiste),
                    }
                    if any((cle, role) in refuses for cle in cles):
                        continue
                    self._save_credit(conn, track.id, credit)

            # Sauvegarder les erreurs
            for error in track.scraping_errors:
                conn.execute(
                    text(
                        "INSERT INTO scraping_errors (track_id, error_message, error_time) "
                        "VALUES (:track_id, :error_message, :error_time)"
                    ),
                    {"track_id": track.id, "error_message": error, "error_time": datetime.now()},
                )

            # Observations fraîches du run (phase E5) : upsert DANS la même
            # transaction que les colonnes legacy — la moitié « persistance » de
            # la triple écriture (E5c-1). Write-through pur : ne pilote PAS encore
            # les colonnes legacy (bascule reconcile → E5c-2, vote audio). No-op
            # tant qu'aucun provider `fetch()` ne peuple `track.observations`.
            if track.id and track.observations:
                self._upsert_observations(conn, track.id, track.observations)
                # Lot 0 durée (2026-09-22) : les champs de DISCOGRAPHIE sont
                # arbitrés À L'ÉCRITURE, comme les streams — sur l'UNION des
                # observations persistées, pas sur les seules fraîches du run.
                # Sans quoi une voie qui ne passe pas par `_finalize_run`
                # (YTM déclare sa durée par le flux paroles) laisserait la
                # colonne au `COALESCE(:duration, duration)` ci-dessus, et le
                # prochain `save_track` d'un flux tenant l'objet défaisait le
                # verdict. Le verdict est REFLÉTÉ sur l'objet pour la même
                # raison : l'appelant garde une fiche en phase avec la base.
                self._rearbitrer_discographie_apres_ecriture(conn, track)

            # Les parutions sont une observation indépendante de l'album de
            # compatibilité. On les verse après l'ID du morceau, dans cette même
            # transaction : une écriture annulée ne laisse jamais un lien orphelin.
            if track.id and track.release_observations:
                self._persist_release_observations(
                    conn, track.id, track.artist.id, track.release_observations
                )
                track.release_observations.clear()

            # E7-D1 : nettoyage audio demandé → supprimer les observations audio
            # persistées DANS la même transaction. Sans ça, la réconciliation du
            # mapper les ressusciterait à la lecture (l'attribut mis à None ne
            # suffit plus : la vérité vit dans `observations`, pas dans la colonne).
            if track.id and track.clear_audio_observations:
                for obs_field in _AUDIO_OBS_FIELDS:
                    self._delete_observations(conn, track.id, obs_field)
                # E7-D2 : plus de colonnes audio à vider (droppées) — la suppression
                # des observations suffit (le mapper n'a plus de fallback colonne).

            # Lignes SŒURS (lot C) : un même enregistrement existe une fois par
            # artiste crédité, et ces lignes étaient enrichies indépendamment —
            # « Grünt #33 » portait 36 crédits chez Swing et 0 chez Isha. La
            # synchronisation vit DANS cette transaction : une ligne neuve hérite
            # donc de ses sœurs au moment même où elle naît, ce qui rend l'ajout
            # d'un artiste déjà couvert par un autre presque gratuit.
            if track.id:
                # Constat d'instrumental NEUF (la page Genius affiche « This song
                # is an instrumental ») : ni paroles ni LRC (décision 2026-10-09),
                # sœurs comprises — AVANT l'union, qui regarnirait le texte. Le
                # COALESCE ci-dessus ne sait pas vider : les runs crédits des
                # 13-14/10 ont laissé 11 fiches constatées avec leurs anciennes
                # paroles (Kanye « Every Hour (Piano Solo) », MC Solaar « Outro »…).
                if (
                    track.lyrics.instrumental is True
                    and not track.lyrics.text
                    and self._paroles_a_retirer(conn, track.id, track.genius_id)
                ):
                    self._poser_constat_instrumental(conn, track.id)
                    track.lyrics.present = False
                    track.lyrics.synced = None
                    track.lyrics.synced_source = None
                    track.lyrics.synced_confidence = None
                # Crédits relus (page Genius, disque Discogs) : la source est
                # celle de TOUTES les sœurs. Leurs crédits de cette source
                # partent AVANT l'union, qui ne sait qu'ajouter et réinjecterait
                # les anciens (mesuré 2026-09-26 : « The Morning », trois lignes
                # chez Kanye, Cudi et Travis, gardait les « Recorded At »
                # découpés ; 2026-10-10 : *808s & Heartbreak* gardait ses
                # crédits Discogs hors piste chez Kanye et Kid Cudi).
                for frais, source in (
                    ("_credits_genius_frais", "genius"),
                    ("_credits_discogs_frais", "discogs"),
                ):
                    if not getattr(track, frais):
                        continue
                    # La source relue se RETIRE (`credit_sources`) : un crédit
                    # qu'une autre source confirme reste, porté par elle.
                    effacer_chez_les_soeurs(
                        conn,
                        track.id,
                        lambda jumelle, source=source: retirer_source_en_base(
                            conn, jumelle, source
                        ),
                    )
                    setattr(track, frais, False)
                synchroniser_soeurs(conn, track.id, track.genius_id)
                # Chantier A : la ligne enregistrée ET ses sœurs (qui viennent de
                # recevoir des observations et des vidéos par l'union) sont
                # rematérialisées en fin de transaction — durée, date, ISRC,
                # streams, total YTM, has_lyrics, is_primary. Le recalcul à la
                # main qu'il y avait ici n'en faisait qu'une partie, et seulement
                # quand la fiche avait des sœurs (2026-10-10 « Heartless » :
                # durée VIDE malgré ses observations, 258 M en colonne pour
                # 466 M de vidéos ; 2026-10-11 « Kimono » : streams reçus d'une
                # sœur jamais arbitrés).
                self._toucher(conn, track.id)

            # commit auto à la sortie du bloc `engine.begin()`
            logger.info(
                f"Morceau sauvegardé: {track.title} (ID: {track.id}, "
                f"Featuring: {track.is_featuring}, Paroles: {bool(track.lyrics.text)})"
            )
            return track.id

    #: Colonnes d'identité qui se REMPLISSENT sans jamais se REMPLACER, et ce
    #: qu'un changement veut dire. `genius_id` est la seule SIGNALÉE : c'est la
    #: clé de l'ENREGISTREMENT, celle par laquelle les lignes sœurs se
    #: retrouvent, donc la réécrire en silence ferait fusionner les données de
    #: deux enregistrements différents. Les autres sont des identifiants externes
    #: mono-source dont une seconde valeur n'a pas de sens légitime — sauf
    #: `spotify_id`, dont les éditions multiples vivent dans `track_spotify_ids`.
    IDENTITES_NON_REMPLACABLES = ("genius_id", "spotify_id", "isrc", "discogs_id", "deezer_id")

    IDENTITES_SIGNALEES = ("genius_id",)

    def _signaler_identites_concurrentes(self, track: Track, existante) -> None:
        """Journalise les identités que l'UPDATE va REFUSER de remplacer.

        Un refus silencieux serait aussi opaque que l'écrasement qu'il remplace.
        `genius_id` monte en ERROR : un changement y veut dire soit une erreur,
        soit une ré-identification volontaire, et les deux méritent un humain.
        """
        entrantes = {
            "genius_id": track.genius_id,
            "spotify_id": track.spotify_id,
            "isrc": track.isrc,
            "discogs_id": track.discogs_id,
            "deezer_id": track.deezer_id,
        }
        for colonne in self.IDENTITES_NON_REMPLACABLES:
            ancienne, nouvelle = existante[colonne], entrantes[colonne]
            if not ancienne or not nouvelle or str(ancienne) == str(nouvelle):
                continue
            message = (
                f"{colonne} concurrent sur « {track.title} » (id={track.id}) : "
                f"{ancienne} conservé, {nouvelle} REFUSÉ"
            )
            if colonne in self.IDENTITES_SIGNALEES:
                logger.error(f"🚨 {message} — clé d'enregistrement, à vérifier")
            else:
                logger.info(f"↩️ {message}")

    def get_artist_tracks(self, artist_id: int) -> list[Track]:
        """Récupère tous les morceaux d'un artiste (via le moteur Core)."""
        result: list[Track] = []

        try:
            logger.debug(f"🔍 Chargement des tracks pour artist_id: {artist_id}")

            with self.engine.connect() as conn:
                # ✅ ÉTAPE 1: Récupérer d'abord les infos de l'artiste
                artist_row = (
                    conn.execute(
                        select(
                            artists.c.id,
                            artists.c.name,
                            artists.c.genius_id,
                            artists.c.spotify_id,
                            artists.c.discogs_id,
                            artists.c.deezer_id,
                        ).where(artists.c.id == artist_id)
                    )
                    .mappings()
                    .first()
                )

                if not artist_row:
                    logger.error(f"❌ Artiste avec ID {artist_id} non trouvé")
                    return result

                # ✅ ÉTAPE 2: Créer l'objet Artist
                from src.models import Artist

                artist = Artist(
                    id=artist_row["id"],
                    name=artist_row["name"],
                    genius_id=artist_row["genius_id"],
                    spotify_id=artist_row["spotify_id"],
                    discogs_id=artist_row["discogs_id"],
                    deezer_id=artist_row["deezer_id"],
                )

                # Vérifier le nombre total
                total_count = conn.execute(
                    select(func.count()).select_from(tracks).where(tracks.c.artist_id == artist_id)
                ).scalar()
                logger.debug(f"📊 {total_count} tracks trouvés en base")

                if total_count == 0:
                    return result

                # Lecture en `text()` brut (et NON `select(tracks)`) : le type
                # TIMESTAMP de schema.py applique un result-processor qui PARSE
                # les colonnes date (release_date, *_updated, created_at…) en
                # datetime, alors que le legacy sqlite3 — et le mapper, qui fait
                # ses propres coercitions depuis des strings — les veulent
                # VERBATIM. `text()` ne type pas ses colonnes → valeurs brutes,
                # comportement identique. Symétrique du piège d'écriture
                # `date_bind` (cf. REFONTE.md, piège TIMESTAMP E2). `.mappings()`
                # donne un accès par nom, indexable comme sqlite3.Row.
                # Témoin de perf (E7d) : chrono par sous-phase pour localiser le
                # coût du chargement d'un gros artiste (SELECT tracks / observations
                # / boucle mapper+crédits). La boucle mapper porte à la fois la
                # réconciliation par morceau ET un N+1 sur les crédits.
                _t0 = time.monotonic()
                rows = (
                    conn.execute(
                        text("SELECT * FROM tracks WHERE artist_id = :aid ORDER BY title"),
                        {"aid": artist_id},
                    )
                    .mappings()
                    .all()
                )
                logger.debug(f"📦 {len(rows)} lignes récupérées")
                _t_rows = time.monotonic()

                # E6 : observations de TOUT l'artiste en 1 requête (pas par track),
                # groupées par track_id → passées au mapper qui les réconcilie.
                observations_by_track = self._observations_by_artist(conn, artist_id)
                _t_obs = time.monotonic()

                # e20 : vidéos YouTube de tout l'artiste en 1 requête, même
                # motif que les observations (surtout pas un N+1 par morceau).
                videos_by_track = self._videos_by_artist(conn, artist_id)
                credits_by_track = self._credits_by_artist(conn, artist_id)
                signatures_by_track: dict[int, list] = {}
                for ligne in conn.execute(text(SQL_SIGNATURES_DE_DISQUES), {"artiste": artist_id}):
                    signatures_by_track.setdefault(ligne.track_id, []).append(
                        (ligne.titre, ligne.credit)
                    )
                # Toute formation connue, confirmée ou non : elle ne sert qu'à
                # ÉCARTER le disque d'un collectif (`participation.signe_son_disque`).
                formations_artiste = tuple(
                    sorted(
                        ligne.related_name
                        for ligne in conn.execute(
                            text(
                                "SELECT DISTINCT related_name FROM artist_relations "
                                "WHERE artist_id = :artiste AND kind = 'member_of' "
                                "AND related_name IS NOT NULL"
                            ),
                            {"artiste": artist_id},
                        )
                    )
                )

                from src.utils.artist_repository import ALIAS_LETTRES_MIN
                from src.utils.vues_comptees import SQL_GROUPES

                groupes_artiste = tuple(
                    sorted(
                        ligne.related_name
                        for ligne in conn.execute(
                            text(f"{SQL_GROUPES} AND artist_id = :artiste"), {"artiste": artist_id}
                        )
                    )
                )

                alias_courts = tuple(
                    sorted(
                        ligne.related_name
                        for ligne in conn.execute(
                            text(
                                "SELECT DISTINCT related_name FROM artist_relations "
                                "WHERE artist_id = :artiste AND kind = 'alias' "
                                "AND status = 'confirmed' AND related_name IS NOT NULL"
                            ),
                            {"artiste": artist_id},
                        )
                        if sum(c.isalnum() for c in ligne.related_name) < ALIAS_LETTRES_MIN
                    )
                )

                # e23 : IDs Spotify de tout l'artiste, même motif. C'est ce qui
                # RANIME `Track.spotify_ids` — écrit et testé de longue date,
                # mais jamais peuplé faute de table (le sélecteur « (N versions) »
                # de la fiche morceau n'avait donc jamais pu s'afficher).
                spotify_ids_by_track = self._spotify_ids_by_artist(conn, artist_id)

                # (Les LRC bruts ne sont plus chargés : verdict lu en colonne.)
                _n_obs = sum(len(v) for v in observations_by_track.values())

                # Création des objets Track via le mapper (coercitions centralisées ;
                # `row` est une RowMapping, indexable par nom comme sqlite3.Row).
                for i, row in enumerate(rows):
                    try:
                        track = track_from_row(
                            row, artist, observations_by_track.get(row["id"], [])
                        )
                        if track is None:
                            continue

                        track.videos = videos_by_track.get(row["id"], [])
                        # Peuplée à la lecture, donc RIEN n'est en attente
                        # d'écriture : on pose la liste directement au lieu de
                        # passer par `add_spotify_id`, qui marquerait à tort ces
                        # IDs comme « vus ce run ».
                        track.spotify_id_entries = spotify_ids_by_track.get(row["id"], [])
                        # Les éditions seules : une rendition (e28) n'est pas une
                        # « Version N » du morceau, ni un ID que l'unicité doit compter.
                        track.spotify_ids = [
                            e.spotify_id for e in track.spotify_id_entries if not e.est_rendition
                        ]

                        # Crédits de tout l'artiste lus en UNE requête (2026-10-11 :
                        # le N+1 coûtait 1,9 s par chargement chez Kanye West, et
                        # un cycle recharge la discographie une vingtaine de fois).
                        track.credits = credits_by_track.get(row["id"], [])
                        track.signatures_disque = signatures_by_track.get(row["id"], [])
                        track.formations_artiste = formations_artiste
                        track.groupes_artiste = groupes_artiste
                        track.alias_courts = alias_courts

                        result.append(track)

                        if i < 5:
                            logger.info(f"✅ Track {i+1}: {track.title}")

                    except Exception:
                        # Dernier ressort : un morceau illisible ne doit pas faire
                        # perdre la discographie entière. `logger.exception` pour
                        # garder la trace (et rester exempt de BLE001).
                        logger.exception("❌ Erreur track %d — ignoré, on continue", i)
                        continue

                # Règle 2a : les compteurs comptés sur une autre fiche (une requête).
                for tid, porteuse in comptes_ailleurs(result).items():
                    next(t for t in result if t.id == tid).streams.compte_sur = porteuse

                # Compter les tracks avec musical_key
                tracks_with_key = sum(1 for t in result if t.audio.musical_key)
                logger.debug(
                    f"✅ {len(result)} tracks chargés avec succès ({tracks_with_key} avec musical_key)"
                )

                _t_end = time.monotonic()
                logger.info(
                    "⏱ get_artist_tracks: %d tracks, %d obs "
                    "en %.2fs (rows %.2fs, obs %.2fs, map+crédits %.2fs)",
                    len(result),
                    _n_obs,
                    _t_end - _t0,
                    _t_rows - _t0,
                    _t_obs - _t_rows,
                    _t_end - _t_obs,
                )

        except SQLAlchemyError as e:
            logger.error(f"❌ Erreur dans get_artist_tracks: {e}")

        return result

    def fiches_a_paraitre(self, apres: datetime) -> list[RowMapping]:
        """Les fiches dont la date de sortie est postérieure à `apres`, tous artistes :
        `id`, `genius_id`, `title`, `release_date`, `artiste` (lecture seule)."""
        requete = (
            select(
                tracks.c.id,
                tracks.c.genius_id,
                tracks.c.title,
                tracks.c.release_date,
                artists.c.name.label("artiste"),
            )
            .join(artists, artists.c.id == tracks.c.artist_id)
            .where(tracks.c.release_date > apres)
            .order_by(tracks.c.release_date, tracks.c.id)
        )
        with self.engine.connect() as conn:
            return list(conn.execute(requete).mappings())

    def delete_track(self, track_id: int) -> bool:
        """Supprime définitivement un morceau et ses données associées"""
        try:
            # Chantier A : les AUTRES fiches de l'artiste qui portaient ses
            # vidéos les voient cesser d'être partagées — leur total suit au
            # commit (trouvé par le test property-based, 2026-10-12).
            with self._ecrire() as conn:
                videos = [
                    r[0]
                    for r in conn.execute(
                        text("SELECT video_id FROM track_videos WHERE track_id = :tid"),
                        {"tid": track_id},
                    )
                ]
                self._toucher(conn, *self._porteurs_des_videos(conn, track_id, videos))
                self._repointer_relations(conn, track_id, None)
                conn.execute(text("DELETE FROM credits WHERE track_id = :tid"), {"tid": track_id})
                conn.execute(
                    text("DELETE FROM scraping_errors WHERE track_id = :tid"), {"tid": track_id}
                )
                # Observations : pas de cascade FK (PRAGMA foreign_keys jamais
                # activé) → suppression explicite (E4).
                conn.execute(
                    text("DELETE FROM observations WHERE track_id = :tid"), {"tid": track_id}
                )
                # Vidéos (e20) : même absence de cascade FK.
                conn.execute(
                    text("DELETE FROM track_videos WHERE track_id = :tid"), {"tid": track_id}
                )
                conn.execute(
                    text("DELETE FROM track_editions WHERE track_id = :tid"), {"tid": track_id}
                )
                # IDs Spotify (e23) : idem.
                conn.execute(
                    text("DELETE FROM track_spotify_ids WHERE track_id = :tid"), {"tid": track_id}
                )
                # Suivi des échecs par morceau (e44) : idem.
                conn.execute(
                    text("DELETE FROM source_track_failures WHERE track_id = :tid"),
                    {"tid": track_id},
                )
                conn.execute(
                    text("DELETE FROM source_track_absences WHERE track_id = :tid"),
                    {"tid": track_id},
                )
                # Santé des sources : un HISTORIQUE d'usage, qui survit à la fiche
                # sans plus la désigner (invariant `orphelin`, 2026-11-06).
                conn.execute(
                    text("UPDATE source_usage_failures SET track_id = NULL WHERE track_id = :tid"),
                    {"tid": track_id},
                )
                # Parutions (e31/e32) : pas de cascade SQLite, les preuves
                # (`release_track_sources`) partent AVANT le lien qu'elles portent.
                artistes_des_parutions = self._artistes_des_parutions(conn, track_id)
                conn.execute(
                    text(
                        "DELETE FROM release_track_sources WHERE release_track_id IN "
                        "(SELECT id FROM release_tracks WHERE track_id = :tid)"
                    ),
                    {"tid": track_id},
                )
                conn.execute(
                    text("DELETE FROM release_tracks WHERE track_id = :tid"), {"tid": track_id}
                )
                # Les éditions ont perdu une fiche : leurs projets se refont (e67).
                for artiste in artistes_des_parutions:
                    regrouper_en_base(conn, artiste)
                # Une variante pointée vers ce morceau (e29) n'a plus de fiche ;
                # les cas et le journal de la revue ne désignent plus rien
                # (2026-10-11 : 16 signalements pointaient des fiches supprimées).
                conn.execute(
                    text(
                        "UPDATE track_spotify_ids SET variant_track_id = NULL "
                        "WHERE variant_track_id = :tid"
                    ),
                    {"tid": track_id},
                )
                # Une ligne Kworb confirmée vers une fiche supprimée n'a plus de
                # cible : la décision part, la question sera reposée.
                for table in ("revue_signalements", "revue_corrections", "kworb_decisions"):
                    conn.execute(
                        text(f"DELETE FROM {table} WHERE track_id = :tid"),  # noqa: S608
                        {"tid": track_id},
                    )
                deleted = conn.execute(
                    text("DELETE FROM tracks WHERE id = :tid"), {"tid": track_id}
                ).rowcount
                logger.info(f"🗑️ Track {track_id} supprimé ({deleted} ligne(s))")
                return deleted > 0
        except SQLAlchemyError as e:
            logger.error(f"Erreur suppression track {track_id}: {e}")
            return False

    def record_unreleased(self, track_id: int, valeur: bool | None) -> bool:
        """Écrivain DÉDIÉ du constat d'inédit (e34).

        `save_track` l'écrit aussi, mais en `COALESCE` : il ne peut donc ni
        poser `0` sur une ligne à `1`, ni revenir à « jamais constaté ». Ce
        writer-là écrit VERBATIM, `None` compris — c'est ce qui rend le constat
        rétractable (`force_paroles` a le même besoin pour `instrumental`).
        """
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
                conn.execute(
                    text("UPDATE tracks SET unreleased = :v, updated_at = :now WHERE id = :id"),
                    {"v": valeur, "now": datetime.now(), "id": track_id},
                )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur record_unreleased (track_id={track_id}): {e}")
            return False

    def titre_deja_pris(
        self,
        artist_id: int,
        titre: str,
        sauf_id: int | None = None,
        *,
        homonyme_genius: bool = False,
    ) -> int | None:
        """L'id du morceau de CET artiste qui porte déjà ce titre, ou None.

        `UNIQUE(title, artist_id)` le refuserait de toute façon — mais un
        renommage qui échoue en silence laisse un marqueur dans le titre ET un
        constat posé, c'est-à-dire un état que personne n'a voulu. On regarde
        AVANT, et on le DIT.
        """
        try:
            with self.engine.connect() as conn:
                ligne = conn.execute(
                    text(
                        "SELECT id FROM tracks WHERE artist_id = :aid AND title = :t "
                        "AND (:sauf IS NULL OR id != :sauf)"
                        + (" AND " + _HOMONYME_INTERDIT if homonyme_genius else "")
                        + " LIMIT 1"
                    ),
                    {"aid": artist_id, "t": clean_stored_title(titre), "sauf": sauf_id},
                ).scalar()
            return int(ligne) if ligne is not None else None
        except SQLAlchemyError as e:
            logger.error(f"Erreur titre_deja_pris({titre!r}): {e}")
            return None

    def rename_track(self, track_id: int, new_title: str, *, homonyme_genius: bool = False) -> bool:
        """Renomme un morceau en base (ex. « Matrix (Intro) » → « Matrix » pour
        aligner sur Kworb). Échoue si le titre existe déjà pour l'artiste
        (contrainte UNIQUE(title, artist_id)).

        Même nettoyage qu'à l'enregistrement : un titre collé depuis Genius
        emporte volontiers un caractère invisible avec lui.

        Par `_ecrire` (2026-10-29) : le titre entre dans deux verdicts — la
        durée (`resoudre_duree` : titre court, intro, skit) et le total YTM
        (score de la recherche, `_videos_exclues`).
        """
        titre = clean_stored_title(new_title)
        try:
            with self._ecrire() as conn:
                self._toucher(conn, track_id)
                # Depuis e36 le titre n'est plus UNIQUE en base (homonymes de
                # genius_id différents) : le refus qu'assurait la contrainte est
                # explicite ici. Seul le retrait du marqueur d'inédit
                # (`homonyme_genius`) admet un homonyme Genius distinct
                # (`_HOMONYME_INTERDIT`).
                deja = conn.execute(
                    text(
                        "SELECT 1 FROM tracks WHERE title = :t AND id != :id AND artist_id = "
                        "(SELECT artist_id FROM tracks WHERE id = :id)"
                        + (
                            " AND " + _HOMONYME_INTERDIT.replace(":sauf", ":id")
                            if homonyme_genius
                            else ""
                        )
                    ),
                    {"t": titre, "id": track_id},
                ).first()
                if deja:
                    logger.error(f"rename_track({track_id}) : « {titre} » est déjà pris")
                    return False
                conn.execute(
                    update(tracks)
                    .where(tracks.c.id == track_id)
                    .values(title=titre, updated_at=datetime.now())
                )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur rename_track (track_id={track_id}): {e}")
            return False
