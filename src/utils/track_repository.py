"""Repository des morceaux, albums et crédits.

Toute la persistance liée aux `tracks` (save/get/delete/merge), aux crédits et
aux albums (streams Kworb/YTM). Utilisé comme base de `DataManager`, qui fournit
`self.engine` (moteur SQLAlchemy Core, délégué à `Database`). Comportement
constant vs l'ancien `data_manager.py` (refonte 1.5 puis bascule Core phase E2).
"""

import json
import sqlite3
import time
from collections.abc import Iterable
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import bindparam, func, literal, or_, select, text, update
from sqlalchemy.exc import SQLAlchemyError

from src.config import settings
from src.enrichment.observation import Observation
from src.models import Credit, ReleaseObservation, Track, TrackSpotifyId, TrackVideo
from src.models.track import SOURCE_NON_TRANSCRITES, CreditRole
from src.persistence.binding import date_bind
from src.persistence.schema import artists, credits, tracks
from src.utils import photo_fiches
from src.utils.codes_barres import cle_upc
from src.utils.corrections_fiches import (
    cle_album_apple,
    comptes_ailleurs,
    compteurs_refuses,
    credits_refuses_par_personne,
    parutions_refusees_de,
    refus_videos_a_la_fusion,
    videos_refusees,
)
from src.utils.credit_normalize import cle_de_doublon
from src.utils.credit_sources import ecrire as ecrire_confirmations
from src.utils.credit_sources import (
    ecrire_graphies,
    fondre_graphies,
    fondre_graphies_en_base,
    lire_graphies,
    retirer_source,
    retirer_source_en_base,
    unir_confirmations_en_base,
)
from src.utils.credit_sources import lire as lire_confirmations
from src.utils.credits_genius_api import (
    purger_provisoires_couverts,
    sans_provisoires_couverts,
)
from src.utils.credits_genius_api import unir as unir_credits
from src.utils.dates import (
    SOURCES_DATEES_PAR_EDITION,
    completer,
    la_plus_ancienne,
    meme_jour,
)
from src.utils.encodage import reparer_c1
from src.utils.forme_parution import TYPES_LONGS, parution_compatible, single_fondu
from src.utils.inedits import constat_a_ecrire
from src.utils.journal_fusions import JournalDeFusion, PlanDeRetour
from src.utils.journal_fusions import appliquer as appliquer_retour
from src.utils.logger import get_logger
from src.utils.paroles_genius import a_des_paroles, paroles_factices
from src.utils.participation import SQL_SIGNATURES_DE_DISQUES
from src.utils.positions_disque import position_retenue
from src.utils.projets_en_base import (
    SQL_DISQUES_PARTAGES,
    BilanProjets,
    cas_de_projets,
    disques_divergents,
    memoriser_meme_projet,
    oublier_meme_projet,
    poser_nature_edition,
    poser_nature_manuelle,
    poser_second_disque,
    poser_streams_spotify,
    poser_streams_ytm,
    projet_de,
    regrouper_en_base,
    seconds_disques,
)
from src.utils.title_matching import cle_album, clean_stored_title, normalize_title
from src.utils.track_mapper import (
    _clean_duration,
    chaine_de_ligne,
    duree_video_de_ligne,
    recherche_de_ligne,
    track_from_row,
)
from src.utils.track_soeurs import (
    CLES_LOCALES_DES_RELATIONS,
    SQL_RELATIONS_PENDANTES,
    aligner_dates_des_streams,
    aligner_lien_youtube_des_soeurs,
    avec_relations_manuelles,
    effacer_chez_les_soeurs,
    fusionner_constat_instrumental,
    ids_soeurs,
    relations_a_stocker,
    relations_repointees,
    serialiser_relations,
    synchroniser_soeurs,
    unir_editions,
    unir_observations,
    unir_videos,
)
from src.utils.version_descriptors import meme_titre_normalise, titre_generique
from src.utils.version_heritage import sans_heritage_couvert
from src.utils.youtube_utils import extract_video_id

logger = get_logger(__name__)


class FicheAmbigue(ValueError):
    """Un morceau SANS genius_id désigne plusieurs fiches homonymes (e36)."""


# Champs d'observation AUDIO pilotant les colonnes réconciliées (E6). Supprimés
# ensemble quand un morceau est « nettoyé » (E7-D1) : sinon la réconciliation les
# ressusciterait à la lecture. bpm_alt suit bpm (octave dérivée).
_AUDIO_OBS_FIELDS = ("bpm", "bpm_alt", "key", "mode", "time_signature")

#: Provenances de lien YouTube qu'un choix AUTOMATIQUE ne peut pas supplanter :
#: `manual` est un choix explicite de l'utilisateur, `genius_media` vient du
#: catalogue Genius. Règle UNIQUE, partagée par la colonne `tracks.youtube_url`
#: (`update_track_youtube_url`) et par la table `track_videos`
#: (`record_track_videos`) — deux magasins qui portent la même notion ne peuvent
#: pas avoir chacun leur ordre de priorité (leçon du 2026-09-06).
_YT_SOURCES_PROTEGEES = ("manual", "genius_media")

#: Observation des compteurs YTM sans mesure exacte (`record_ytm_compteurs`).
CHAMP_COMPTEURS_YTM = "ytm_compteurs"
#: Préfixe de la clé d'un compteur de piste d'album SANS videoId.
COMPTEUR_SANS_VIDEO = "_novid_"


def lire_compteurs_ytm(valeur, track_id=None) -> dict[str, int]:
    """PUR. La valeur (JSON) de l'observation `ytm_compteurs` ; illisible → {}."""
    try:
        return {str(k): int(n) for k, n in json.loads(valeur).items()} if valeur else {}
    except (ValueError, TypeError, AttributeError):
        logger.warning(f"⚠️ Compteurs YTM illisibles (track_id={track_id}) : {valeur!r}")
        return {}


def total_ytm(propres: dict, compteurs: dict[str, int], exclues=frozenset()) -> int | None:
    """PUR. LE calcul de `ytm_streams` (2026-10-20), partagé par
    `_rematerialiser_fiche` et l'audit (`ytm_incoherent`) : les vues des
    vidéos PROPRES à la fiche (`propres` : {videoId: vues ou None}, celles
    qu'aucune autre fiche de l'artiste ne porte) hors `exclues`, plus les
    compteurs sans mesure exacte — sans videoId, ou dont la vidéo est toujours
    propre, NON mesurée (la mesure exacte l'emporte) et recevable : oubliée,
    refusée ou partagée, elle tombe. Rien de comptable → None (jamais 0)."""
    comptees = [int(n) for vid, n in propres.items() if n is not None and vid not in exclues]
    comptees += [
        n
        for cle, n in compteurs.items()
        if cle.startswith(COMPTEUR_SANS_VIDEO)
        or (cle in propres and propres[cle] is None and cle not in exclues)
    ]
    return sum(comptees) if comptees else None


def ecart_spotify_principal(colonne: str | None, lignes: dict[str, bool]) -> str | None:
    """PUR. Le désaccord entre `tracks.spotify_id` (`colonne`) et les lignes
    `track_spotify_ids` de la fiche (`lignes` : {spotify_id: is_primary}),
    ou None. `is_primary` MATÉRIALISE la colonne : l'ID principal a sa ligne,
    principale, et elle seule. Partagé par l'invariant d'audit
    `spotify_principal` et son rattrapage (`aligner_ids_spotify_principaux`)."""
    autres = sorted(s for s, prim in lignes.items() if prim and s != colonne)
    if colonne and colonne not in lignes:
        motif = f"ID {colonne} sans sa ligne"
    elif colonne and not lignes[colonne]:
        motif = f"ID {colonne} : ligne non principale"
    elif autres:
        motif = "ligne principale ≠ colonne"
    else:
        return None
    return motif + (f" (principale : {', '.join(autres)})" if autres else "")


def source_lien_retenue(ancienne: str | None, nouvelle: str | None) -> str | None:
    """Provenance à conserver quand deux passes désignent la MÊME vidéo.

    Fonction pure. Une provenance protégée n'est délogée que par une autre
    provenance protégée (un `manual` postérieur corrige un `genius_media`) ;
    entre deux provenances ordinaires, la plus récente gagne — elle vient de la
    passe qui vient de voir la vidéo.
    """
    if not ancienne:
        return nouvelle
    if not nouvelle:
        return ancienne
    if nouvelle in _YT_SOURCES_PROTEGEES:
        return nouvelle
    if ancienne in _YT_SOURCES_PROTEGEES:
        return ancienne
    return nouvelle


def _recherche_en_json(recherche: dict | None) -> str | None:
    """`TrackVideo.recherche` → colonne `track_videos.recherche` (e60). None
    laisse la valeur en place (COALESCE de l'écrivain)."""
    if not recherche or not recherche.get("titre"):
        return None
    return json.dumps(
        {
            "titre": recherche["titre"],
            "artistes": list(recherche.get("artistes") or []),
            "album": recherche.get("album"),
        },
        ensure_ascii=False,
    )


def _duree_video(duree: int | None) -> int | None:
    """`TrackVideo.duration` → colonne `track_videos.duration` (e62). None (ou
    une durée nulle, qu'aucune vidéo n'a) laisse la valeur en place."""
    return duree if duree and duree > 0 else None


#: Condition SQL « cet homonyme est interdit » pour le RETRAIT DU MARQUEUR
#: D'INÉDIT (`homonyme_genius=True`), la fiche renommée étant `:sauf`. Depuis
#: e36 deux fiches Genius DIFFÉRENTES peuvent porter le même titre (« Candy* »
#: inédit de Travis Scott, « Candy » de Don Toliver ft. Travis) — l'import le
#: fait déjà, le marqueur étant retiré au point d'entrée. Le retrait suit donc la
#: règle de l'index : refusé seulement si l'une des deux fiches n'a pas de
#: `genius_id` (vraisemblablement le même morceau, à fusionner) ou s'ils sont
#: égaux. Validé le 2026-09-25 sur les 9 collisions de `backfill_inedits`,
#: toutes des homonymes. Un renommage MANUEL, lui, ne fabrique jamais
#: d'homonyme (e36, « Matrix (Intro) » → « Matrix »).
_HOMONYME_INTERDIT = (
    "(genius_id IS NULL OR genius_id = (SELECT genius_id FROM tracks WHERE id = :sauf) "
    "OR (SELECT genius_id FROM tracks WHERE id = :sauf) IS NULL)"
)


def _est_album_repere(album: str | None, titre_parution: str | None) -> bool:
    """La parution porte-t-elle l'album REPÈRE de la fiche ? Par `cle_album`,
    comme le rapprochement des parutions : la parution adoptée garde souvent la
    graphie du distributeur (« DONDA », « Don't ») face à celle de Genius
    (« Donda », « Don’t »), voire un espace final. Mesuré le 2026-09-24 : 509
    liens sur 8 807 où l'égalité exacte ne reconnaissait pas le repère — et le
    délien le retirait alors sans exiger de remplaçant."""
    return bool(album and titre_parution and cle_album(album) == cle_album(titre_parution))


#: Les colonnes de texte venues de Genius que `reparer_c1` surveille.
_CHAMPS_C1 = ("title", "lyrics", "anecdotes")


class TrackRepository:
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
        role = credit.role
        conn.execute(
            text(
                "INSERT INTO credits "
                "(track_id, name, role, role_detail, tracks, source, confirme_par, graphies, "
                "genius_artist_id) "
                "VALUES (:track_id, :name, :role, :role_detail, :tracks, :source, "
                ":confirme_par, :graphies, :genius_artist_id)"
            ),
            {
                "track_id": track_id,
                "name": credit.name,
                "role": role if isinstance(role, str) else role.value,
                "role_detail": credit.role_detail,
                "tracks": credit.tracks,
                "source": credit.source,
                "confirme_par": ecrire_confirmations(credit.confirmations, credit.source),
                "graphies": ecrire_graphies(credit.graphies, credit.sources, credit.name),
                "genius_artist_id": credit.genius_artist_id,
            },
        )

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
        """Une source relit un AUTRE LRC sans donner la durée de son audio : celle
        qu'on gardait décrit l'ancien LRC, et part (la ligne et ses sœurs, sinon
        l'union la rendrait). C'est ce qui rend `lrc_garde.audios_des_lrc`
        indépendant des horloges (2026-11-06). Un LRC relu à l'identique garde
        son audio : même texte, même minutage."""
        from src.utils.lrc_garde import CHAMP_DUREE_AUDIO

        avec_audio = {o.source for o in observations if o.field == CHAMP_DUREE_AUDIO}
        for obs in observations:
            if obs.field != "lyrics_synced" or obs.source in avec_audio:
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

            def oublier(tid: int, source: str = obs.source) -> None:
                conn.execute(
                    text(
                        "DELETE FROM observations WHERE track_id = :t "
                        "AND field = :f AND source = :s"
                    ),
                    {"t": tid, "f": CHAMP_DUREE_AUDIO, "s": source},
                )

            oublier(track_id)
            effacer_chez_les_soeurs(conn, track_id, oublier)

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

    #: Colonnes d'identité qu'une fusion recopie si la fiche gardée ne les a
    #: pas. `genius_id`/`genius_url` n'y sont pas : la page de la fiche gardée
    #: est son identité, celle de l'absorbée est mémorisée à part.
    _COLONNES_IDENTITE_FUSION = (
        "spotify_id",
        "spotify_url",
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
        "spotify_url": "spotify_id",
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
        `editions.absorber` note la page de l'édition AVANT de fusionner."""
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

    def merge_tracks(self, keep_id: int, delete_id: int) -> bool:
        """Fusionne delete_id dans keep_id : transfère les crédits (en écartant
        ceux déjà présents à l'identique sur le morceau conservé) et les erreurs
        de scraping, puis supprime la ligne en doublon. Même mécanique que
        scripts/merge_duplicates.py + dédup. Le BACKUP est à faire par l'appelant
        AVANT (règle projet : backup avant toute opération destructive).

        Refusée (False, rien d'écrit) si les deux identifiants sont le même ou
        si l'une des fiches n'existe pas : la première forme effaçait la fiche
        avec ses crédits, la seconde supprimait l'absorbée en laissant ses
        lignes orphelines (revue du 2026-12-22, A6 — des fusions en chaîne,
        A→B puis B→C, y mènent)."""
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
                presentes = {
                    r[0]
                    for r in conn.execute(
                        text("SELECT id FROM tracks WHERE id IN (:garde, :absorbee)"),
                        {"garde": keep_id, "absorbee": delete_id},
                    )
                }
                absentes = {keep_id, delete_id} - presentes
                if absentes:
                    logger.warning(
                        f"Fusion refusée ({delete_id} dans {keep_id}) : "
                        f"fiche(s) absente(s) de la base {sorted(absentes)}"
                    )
                    return False
                self._toucher(conn, keep_id)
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
                if self._page_genius_perdue(conn, keep_id, delete_id):
                    logger.warning(
                        f"Fusion refusée : {delete_id} a une page Genius que {keep_id} "
                        "n'a pas (garder la page, ou la noter en édition d'abord)"
                    )
                    return False
                journal.ouvrir(conn.connection.driver_connection)
                refuses = self._identites_refusees_a_la_fusion(conn, keep_id, delete_id)
                self._page_deezer_absorbee_en_edition(conn, keep_id, delete_id, refuses)
                self._completer_a_la_fusion(conn, keep_id, delete_id)
                self._relations_apres_fusion(conn, keep_id, delete_id)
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
                conn.execute(
                    text(
                        "UPDATE scraping_errors SET track_id = :keep_id WHERE track_id = :delete_id"
                    ),
                    {"keep_id": keep_id, "delete_id": delete_id},
                )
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
                    text(
                        "UPDATE source_usage_failures SET track_id = NULL "
                        "WHERE track_id = :delete_id"
                    ),
                    {"delete_id": delete_id},
                )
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
                    text(
                        "UPDATE track_editions SET track_id = :keep_id WHERE track_id = :delete_id"
                    ),
                    {"keep_id": keep_id, "delete_id": delete_id},
                )
                # IDs Spotify (e23) : la fusion les RÉUNIT elle aussi. Deux
                # doublons portent souvent chacun une édition différente (le
                # single d'un côté, l'album de l'autre) : en faire choisir une
                # perdrait la reconnaissance de l'autre à la récolte croisée.
                # Sauf les ID que la fiche gardée refuse.
                for sid in self._spotify_refuses_de(conn, keep_id, delete_id):
                    conn.execute(
                        text(
                            "DELETE FROM track_spotify_ids "
                            "WHERE track_id = :d AND spotify_id = :s"
                        ),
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
                    text(
                        "UPDATE track_spotify_ids SET track_id = :keep_id "
                        "WHERE track_id = :delete_id"
                    ),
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
                    text(
                        "UPDATE release_tracks SET track_id = :keep_id WHERE track_id = :delete_id"
                    ),
                    {"keep_id": keep_id, "delete_id": delete_id},
                )
                # Deux éditions peuvent désormais partager la fiche gardée :
                # leurs projets se refont (e67).
                for artiste in self._artistes_des_parutions(conn, keep_id):
                    regrouper_en_base(conn, artiste)
                # Les colonnes ARBITRÉES doivent suivre les observations qu'on
                # vient de déplacer. Sans ça, le morceau conservé porte les
                # observations du doublon et une colonne restée VIDE — constaté
                # le 2026-09-05 sur « My Love (Acoustic) », qui avait ses deux
                # observations (Kworb et Spotify) et aucun stream affiché.
                valeurs = self._arbitrer_streams(conn, keep_id)
                if valeurs:
                    conn.execute(update(tracks).where(tracks.c.id == keep_id).values(**valeurs))
                # Même chose pour la durée et la date (2026-10-10 : Flynt « Un
                # pour la plume (Version équipe) » gardait une durée VIDE avec
                # cinq observations à 256-257 s).
                self._rearbitrer_duree_et_date(conn, keep_id)
                self._ytm_apres_fusion(conn, keep_id, delete_id)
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
                conn.execute(
                    text("DELETE FROM tracks WHERE id = :delete_id"), {"delete_id": delete_id}
                )
                # Ce que la gardée reçoit de l'absorbée (ID Spotify secondaire,
                # édition Deezer…) vaut pour l'ENREGISTREMENT : ses lignes
                # sœurs le reçoivent aussi (2026-12-09 : « HLM Rezidants » de
                # Dicidens, la sœur chez Nessbeal sans l'ID de l'absorbée).
                rapport = synchroniser_soeurs(conn, keep_id)
                self._toucher(conn, *rapport["jumelles"])
                logger.info(
                    f"🔀 Track {delete_id} fusionné dans {keep_id} "
                    f"({transferred} crédit(s) transféré(s))"
                )
                return True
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

    @staticmethod
    def _videos_exclues(conn, track_id: int, artist_id) -> set[str]:
        """Les vidéos de la fiche dont les vues ne comptent pas
        (`utils.vues_comptees`, décision utilisateur 2026-10-10), lues dans la
        transaction en cours — verdicts « ✓ Normal » compris."""
        from types import SimpleNamespace

        from src.persistence.schema import revue_verdicts
        from src.utils.vues_comptees import DETECTEUR, SQL_GROUPES, videos_exclues

        ligne = (
            conn.execute(
                text(
                    "SELECT t.id, t.title, t.genius_id, t.album, t.primary_artist_name, "
                    "a.name AS artiste FROM tracks t "
                    "LEFT JOIN artists a ON a.id = t.artist_id WHERE t.id = :t"
                ),
                {"t": track_id},
            )
            .mappings()
            .first()
        )
        if ligne is None:
            return set()
        fiche = SimpleNamespace(
            id=ligne["id"],
            title=ligne["title"],
            genius_id=ligne["genius_id"],
            album=ligne["album"],
            primary_artist_name=ligne["primary_artist_name"],
            featured_artists_list=[
                r[0]
                for r in conn.execute(
                    text(
                        "SELECT name FROM credits "
                        "WHERE track_id = :t AND role = 'Featured Artist'"
                    ),
                    {"t": track_id},
                )
            ],
            artist=SimpleNamespace(name=ligne["artiste"]),
            groupes_artiste=tuple(
                r.related_name
                for r in conn.execute(text(f"{SQL_GROUPES} AND artist_id = :a"), {"a": artist_id})
            ),
            # Règle A (2026-11-19) : la durée d'une vidéo contre les catalogues.
            durations_observees={
                r[0]: int(float(r[1]))
                for r in conn.execute(
                    text(
                        "SELECT source, value FROM observations "
                        "WHERE track_id = :t AND field = 'duration'"
                    ),
                    {"t": track_id},
                )
                if r[1]
            },
        )
        videos = [
            SimpleNamespace(
                video_id=r["video_id"],
                title=r["title"],
                source=r["source"],
                recherche=recherche_de_ligne(r["recherche"]),
                duration=r["duration"],
            )
            for r in conn.execute(
                text(
                    "SELECT video_id, title, source, recherche, duration FROM track_videos "
                    "WHERE track_id = :t"
                ),
                {"t": track_id},
            ).mappings()
        ]
        # Même portée que `verdicts_revue` : sur une page Genius, le verdict posé
        # chez une ligne SŒUR vaut pour l'enregistrement (5 totaux YTM faux,
        # 2026-12-22).
        portee = revue_verdicts.c.artist_id == artist_id
        if ligne["genius_id"]:
            portee |= revue_verdicts.c.cle.startswith(f"g{ligne['genius_id']}|", autoescape=True)
        valides = {
            r[0]
            for r in conn.execute(
                select(revue_verdicts.c.cle).where(portee, revue_verdicts.c.detecteur == DETECTEUR)
            )
        }
        return videos_exclues(fiche, videos, valides)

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

    def get_stream_observation_dates(self, source: str) -> dict[int, str | None]:
        """`{track_id: seen_at brut}` des observations de streams d'une source.

        Sert la FRAÎCHEUR du crawl : on ne redépense pas une page pour un morceau
        vu récemment, **peu importe quel run l'a vu** — une valeur récoltée
        pendant le run d'un autre artiste compte comme fraîche. D'où, là encore,
        un périmètre global.

        `seen_at` est rendu BRUT (string) comme partout sur ce chemin `text()` :
        le type TIMESTAMP le parserait en datetime et divergerait du legacy
        (piège E2).
        """
        try:
            with self.engine.connect() as conn:
                rows = (
                    conn.execute(
                        text(
                            "SELECT track_id, seen_at FROM observations "
                            "WHERE field = 'spotify_streams' AND source = :src"
                        ),
                        {"src": source},
                    )
                    .mappings()
                    .all()
                )
            return {r["track_id"]: r["seen_at"] for r in rows}
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_stream_observation_dates({source}): {e}")
            return {}

    def get_stream_observation_values(self, source: str) -> dict[int, int]:
        """`{track_id: streams}` observés par une source (valeur de l'observation,
        pas de la colonne arbitrée). `spotify_web` n'attribue que PAR ID : sa
        valeur est donc celle de l'ID propre de la fiche."""
        try:
            with self.engine.connect() as conn:
                rows = conn.execute(
                    text(
                        "SELECT track_id, value FROM observations "
                        "WHERE field = 'spotify_streams' AND source = :src"
                    ),
                    {"src": source},
                ).all()
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_stream_observation_values({source}): {e}")
            return {}
        valeurs = {}
        for track_id, value in rows:
            try:
                valeurs[track_id] = int(float(value))
            except (TypeError, ValueError):
                continue
        return valeurs

    def record_certifications(self, track_id: int, entries: list, album_entries: list) -> bool:
        """Écrit les deux colonnes de certifications VERBATIM, `[]` compris.

        Seul écrivain de `certifications` / `album_certifications` — `save_track`
        n'y touche plus. La raison tient au fait que `[]` disait deux choses
        opposées : « cet objet ne porte pas l'information » (import Genius, saisie
        manuelle, merge…) et « recalculé, il n'y en a aucune ». `save_track` étant
        appelé par treize flux dont dix ignorent les certifs, il se protégeait par
        `CASE WHEN … = '[]'` — et rendait donc tout RETRAIT impossible. Mesuré le
        2026-09-06 : 21 rattachements fautifs qu'aucun ré-enrichissement ne pouvait
        défaire (SCH « R.A.C. » portait le RIAA Gold de Marvin Hamli**sch**).

        Ici, l'appelant est autoritatif par construction : il sort de
        `certification_enricher.apply_certifications`, seul producteur de la donnée.
        """
        try:
            with self.engine.begin() as conn:
                conn.execute(
                    text(
                        "UPDATE tracks SET certifications = :certifs, "
                        "album_certifications = :album_certifs WHERE id = :id"
                    ),
                    {
                        "certifs": json.dumps(entries or []),
                        "album_certifs": json.dumps(album_entries or []),
                        "id": track_id,
                    },
                )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur record_certifications({track_id}): {e}")
            return False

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

    def record_relation_artiste(
        self,
        track_id: int,
        *,
        is_featuring: bool,
        primary_artist_name: str | None,
        secondary_role: str | None,
    ) -> bool:
        """Réécrit VERBATIM la relation de la fiche à son artiste (principal / feat
        / rôle secondaire), `None` compris — `save_track` passe ces champs en
        COALESCE et ne sait pas les remplacer (corrections à la main, étape 3).

        Par `_ecrire` (2026-10-29) : l'interprète principal entre dans le score
        de la recherche YouTube, donc dans le total YTM (`_videos_exclues`)."""
        try:
            with self._ecrire() as conn:
                self._toucher(conn, track_id)
                conn.execute(
                    update(tracks)
                    .where(tracks.c.id == track_id)
                    .values(
                        is_featuring=bool(is_featuring),
                        primary_artist_name=primary_artist_name,
                        secondary_role=secondary_role,
                        updated_at=datetime.now(),
                    )
                )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur record_relation_artiste({track_id}): {e}")
            return False

    def oublier_paroles_ytm(self, track_id: int) -> bool:
        """Oublie des paroles TEXTE venues de YouTube Music et le LRC YTM qui
        les accompagne — ils sortent du même résultat de recherche (2026-09-26 :
        199 textes YTM sur 284 étaient ceux d'un autre morceau, la recherche ne
        regardant que l'artiste). La fiche redevient « à chercher » : le
        prochain run passe par `get_lyrics(exiger_titre=True)`. Ne touche PAS à
        des paroles d'une autre provenance (Genius, héritage). Sœurs comprises.
        """
        from src.enrichment.reconcile import _reconcile_lyrics_synced

        fait = [False]
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)

                def oublier(tid: int) -> None:
                    ligne = conn.execute(
                        text("SELECT lyrics_source, duration FROM tracks WHERE id = :id"),
                        {"id": tid},
                    ).first()
                    if ligne is None:
                        return
                    source, duree = ligne
                    s = (source or "").lower()
                    if not (s.startswith("source:") or s == "youtube music"):
                        return
                    conn.execute(
                        text(
                            "DELETE FROM observations WHERE track_id = :id "
                            "AND field = 'lyrics_synced' AND source = 'ytmusic'"
                        ),
                        {"id": tid},
                    )
                    restantes = [
                        Observation("lyrics_synced", v, src)
                        for src, v in conn.execute(
                            text(
                                "SELECT source, value FROM observations "
                                "WHERE track_id = :id AND field = 'lyrics_synced'"
                            ),
                            {"id": tid},
                        ).all()
                    ]
                    res = _reconcile_lyrics_synced(restantes, _clean_duration(duree))
                    conn.execute(
                        text(
                            "UPDATE tracks SET lyrics = NULL, has_lyrics = 0, lyrics_source = NULL, "
                            "lyrics_scraped_at = NULL, lyrics_synced = :v, "
                            "lyrics_synced_source = :s, lyrics_synced_confidence = :c, "
                            "updated_at = :now WHERE id = :id"
                        ),
                        {
                            "v": res.value if res else None,
                            "s": res.source if res else None,
                            "c": int(res.confidence) if res and res.confidence else None,
                            "now": datetime.now(),
                            "id": tid,
                        },
                    )
                    fait[0] = True

                oublier(track_id)
                effacer_chez_les_soeurs(conn, track_id, oublier)
            return fait[0]
        except SQLAlchemyError as e:
            logger.error(f"Erreur oublier_paroles_ytm({track_id}): {e}")
            return False

    def corriger_tetes_de_paroles(self, track_id: int, ancien: str, nouveau: str) -> int:
        """Remplace le texte des paroles, chez la fiche et ses sœurs qui portent
        encore `ancien` : seules les têtes de section changent, c'est donc la même
        lecture de la page, qui garde sa date. Rend le nombre de lignes changées."""
        changees = [0]
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)

                def remplacer(tid: int) -> None:
                    changees[0] += conn.execute(
                        text(
                            "UPDATE tracks SET lyrics = :nouveau, updated_at = :now "
                            "WHERE id = :id AND lyrics = :ancien"
                        ),
                        {"nouveau": nouveau, "now": datetime.now(), "id": tid, "ancien": ancien},
                    ).rowcount

                remplacer(track_id)
                effacer_chez_les_soeurs(conn, track_id, remplacer)
            return changees[0]
        except SQLAlchemyError as e:
            logger.error(f"Erreur corriger_tetes_de_paroles({track_id}): {e}")
            return 0

    def retirer_mesures_songbpm(
        self,
        track_id: int,
        retirees: list | None = None,
        source: str = "songbpm",
        champs: tuple[str, ...] | None = None,
    ) -> int:
        """Retire tout ce que SongBPM a dit d'une fiche (BPM, tonalité, durée…)
        et ré-arbitre la durée — quand la page SongBPM était celle d'une AUTRE
        version (2026-09-26 : « Intro (A2) » prenait le « Intro » de Booba venu,
        « Blues (Live at AK Studios) » les valeurs de « Blues »). Les colonnes
        audio se lisent des observations : les retirer suffit. Appliqué aux
        lignes SŒURS (observations partagées). Rend le nombre retiré ;
        `retirees` reçoit les lignes (correction rétablissable, comme
        `retirer_lrc`). `source` : `getsongbpm` pour les mesures GetSongBPM
        (2026-10-29 : mêmes lignes sœurs, même ré-arbitrage). `champs` : ces
        seuls champs (la DURÉE d'une coupe du morceau — « Extrait ULTRA » a le
        tempo de la page, pas sa durée, décision utilisateur 2026-10-30)."""
        if source not in ("songbpm", "getsongbpm"):
            raise ValueError(f"source de mesures inconnue : {source!r}")
        if champs is not None and (not champs or not all(c.isidentifier() for c in champs)):
            raise ValueError(f"champs de mesures invalides : {champs!r}")
        # Liste FERMÉE de champs (identifiants vérifiés) : liés un par un.
        filtre = ""
        params_champs: dict = {}
        if champs is not None:
            params_champs = {f"c{i}": c for i, c in enumerate(champs)}
            filtre = f" AND field IN ({', '.join(':' + k for k in params_champs)})"
        total = [0]
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)

                def retirer(tid: int) -> None:
                    if retirees is not None:
                        retirees.extend(
                            {
                                "track_id": tid,
                                "field": o.field,
                                "source": source,
                                "value": o.value,
                                "confidence": o.confidence,
                                "seen_at": str(o.seen_at) if o.seen_at else None,
                            }
                            for o in conn.execute(
                                text(
                                    "SELECT field, value, confidence, seen_at FROM observations "
                                    "WHERE track_id = :id AND source = :s" + filtre
                                ),
                                {"id": tid, "s": source, **params_champs},
                            ).all()
                        )
                    total[0] += conn.execute(
                        text(
                            "DELETE FROM observations WHERE track_id = :id AND source = :s" + filtre
                        ),
                        {"id": tid, "s": source, **params_champs},
                    ).rowcount
                    self._ecrire_colonnes_discographie(
                        conn, tid, self._arbitrer_discographie(conn, tid, ["duration"])
                    )

                retirer(track_id)
                effacer_chez_les_soeurs(conn, track_id, retirer)
            return total[0]
        except SQLAlchemyError as e:
            logger.error(f"Erreur retirer_mesures_songbpm({track_id}): {e}")
            return 0

    def reverifier_lrc(self, track_id: int) -> tuple[int, bool]:
        """Retire les LRC que les paroles Genius DÉMENTENT et ré-arbitre (2026-09-26).

        Observations `lyrics_synced` démenties supprimées (toute source), puis
        colonnes `lyrics_synced*` réécrites depuis ce qui reste — ou vidées. Un
        LRC présent en COLONNE seule (ancien, sans observation) est jugé aussi.
        Même oracle et même arbitrage que la lecture (`reconcile`), appliqués
        aux lignes SŒURS : les observations y sont partagées, les laisser chez
        une sœur les ferait revenir à la première synchronisation.

        Rend (observations retirées, colonnes modifiées) cumulés sur la famille."""
        from src.enrichment.reconcile import _reconcile_lyrics_synced
        from src.utils.concordance_paroles import lrc_dementi, paroles_de_reference

        bilan = [0, False]
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)

                def reverifier(tid: int) -> None:
                    ligne = conn.execute(
                        text(
                            "SELECT lyrics, lyrics_source, duration, lyrics_synced FROM tracks WHERE id = :id"
                        ),
                        {"id": tid},
                    ).first()
                    if ligne is None:
                        return
                    texte, source_texte, duree, colonne = ligne
                    paroles = paroles_de_reference(texte, source_texte)
                    obs = conn.execute(
                        text(
                            "SELECT id, source, value FROM observations "
                            "WHERE track_id = :id AND field = 'lyrics_synced'"
                        ),
                        {"id": tid},
                    ).all()
                    dementies = [i for i, _s, v in obs if lrc_dementi(paroles, v)]
                    for i in dementies:
                        conn.execute(text("DELETE FROM observations WHERE id = :i"), {"i": i})
                    bilan[0] += len(dementies)
                    restantes = [
                        Observation("lyrics_synced", v, s) for i, s, v in obs if i not in dementies
                    ]
                    res = _reconcile_lyrics_synced(restantes, _clean_duration(duree), paroles)
                    if res is not None:
                        valeur, source, conf = res.value, res.source, res.confidence
                    elif colonne and (dementies or lrc_dementi(paroles, colonne)):
                        valeur = source = conf = None
                    else:
                        return
                    if valeur == colonne and not dementies:
                        return
                    conn.execute(
                        text(
                            "UPDATE tracks SET lyrics_synced = :v, lyrics_synced_source = :s, "
                            "lyrics_synced_confidence = :c, updated_at = :now WHERE id = :id"
                        ),
                        {
                            "v": valeur,
                            "s": source,
                            "c": int(conf) if conf is not None else None,
                            "now": datetime.now(),
                            "id": tid,
                        },
                    )
                    bilan[1] = bilan[1] or valeur != colonne

                reverifier(track_id)
                effacer_chez_les_soeurs(conn, track_id, reverifier)
            return bilan[0], bilan[1]
        except SQLAlchemyError as e:
            logger.error(f"Erreur reverifier_lrc({track_id}): {e}")
            return 0, False

    def constater_instrumental(self, track_id: int) -> bool:
        """Pose le constat « instrumental » et retire le faux texte — un en-tête
        « [Morceau instrumental : X] » enregistré comme paroles (2026-09-26).

        Écrivain dédié : `save_track` écrit les paroles en COALESCE et ne sait
        pas les vider. Appliqué aux lignes SŒURS aussi (paroles et constat sont
        partagés) : sinon la synchronisation regarnirait le texte. Le LRC part
        aussi, observations comprises : sans paroles, aucun LRC n'est celui du
        morceau (*Intro (A2)* portait celui de *G5 (Intro)*, la reprise
        instrumentale de *Ghost Town* par Justice Der celui du titre chanté)."""
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
                self._poser_constat_instrumental(conn, track_id)
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur constater_instrumental({track_id}): {e}")
            return False

    @staticmethod
    def _poser_constat_instrumental(conn, track_id: int) -> None:
        """Corps de `constater_instrumental`, dans la transaction de l'appelant
        (aussi `save_track`, quand l'objet porte un constat neuf)."""

        def poser(tid: int) -> None:
            conn.execute(
                text(
                    "UPDATE tracks SET instrumental = 1, lyrics = NULL, has_lyrics = 0, "
                    "lyrics_synced = NULL, lyrics_synced_source = NULL, "
                    "lyrics_synced_confidence = NULL, updated_at = :now WHERE id = :id"
                ),
                {"id": tid, "now": datetime.now()},
            )
            conn.execute(
                text("DELETE FROM observations WHERE track_id = :id AND field = 'lyrics_synced'"),
                {"id": tid},
            )

        poser(track_id)
        effacer_chez_les_soeurs(conn, track_id, poser)

    def paroles_factices_de_la_base(self) -> list[dict[str, Any]]:
        """Les fiches dont le texte n'est pas des paroles (`paroles_factices`) :
        `[{id, title, lyrics, nature, lyrics_synced, unreleased}]`. Lecture seule."""
        with self.engine.connect() as conn:
            lignes = conn.execute(
                select(
                    tracks.c.id,
                    tracks.c.title,
                    tracks.c.lyrics,
                    tracks.c.lyrics_synced,
                    tracks.c.unreleased,
                ).where(tracks.c.lyrics.is_not(None))
            ).mappings()
            return [
                {**ligne, "nature": nature}
                for ligne in lignes
                if (nature := paroles_factices(ligne["lyrics"], ligne["title"]))
            ]

    def constater_paroles_factices(self, track_id: int) -> bool:
        """Retire un texte qui n'est pas des paroles (`paroles_factices`), au
        constat que la page n'en a pas : `SOURCE_NON_TRANSCRITES`, daté par sa
        lecture, comme le placeholder officiel de Genius ; le LRC garde ses juges.
        Chez les sœurs aussi, sauf une sœur à vrai texte : sa lecture décide."""
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)

                def poser(tid: int) -> None:
                    ligne = conn.execute(
                        select(tracks.c.lyrics, tracks.c.title).where(tracks.c.id == tid)
                    ).first()
                    if ligne is None or not paroles_factices(ligne.lyrics, ligne.title):
                        return
                    conn.execute(
                        update(tracks)
                        .where(tracks.c.id == tid)
                        .values(
                            lyrics=None,
                            has_lyrics=False,
                            lyrics_source=SOURCE_NON_TRANSCRITES,
                            updated_at=datetime.now(),
                        )
                    )

                poser(track_id)
                effacer_chez_les_soeurs(conn, track_id, poser)
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur constater_paroles_factices({track_id}): {e}")
            return False

    @staticmethod
    def _paroles_a_retirer(conn, track_id: int, genius_id) -> bool:
        """La fiche ou une sœur porte encore paroles, LRC ou observation LRC."""
        ids = [track_id, *ids_soeurs(conn, track_id, genius_id)[0]]
        cible = bindparam("ids", expanding=True)
        return bool(
            conn.execute(
                text(
                    "SELECT 1 FROM tracks WHERE id IN :ids AND ((lyrics IS NOT NULL "
                    "AND lyrics <> '') OR lyrics_synced IS NOT NULL) UNION ALL "
                    "SELECT 1 FROM observations WHERE track_id IN :ids "
                    "AND field = 'lyrics_synced' LIMIT 1"
                ).bindparams(cible),
                {"ids": ids},
            ).first()
        )

    def lever_constat_instrumental(self, track_id: int) -> bool:
        """Remet le constat « instrumental » à NULL (jamais constaté), sœurs
        comprises — quand il a été posé à tort (2026-09-27 : l'héritage rangeait
        les a cappella avec les instrumentaux). Le morceau redevient « à
        chercher » pour les paroles ; rien d'autre n'est touché."""
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)

                def lever(tid: int) -> None:
                    conn.execute(
                        text(
                            "UPDATE tracks SET instrumental = NULL, updated_at = :now "
                            "WHERE id = :id AND instrumental = 1"
                        ),
                        {"id": tid, "now": datetime.now()},
                    )

                lever(track_id)
                effacer_chez_les_soeurs(conn, track_id, lever)
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur lever_constat_instrumental({track_id}): {e}")
            return False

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

    def retirer_mesures_source(
        self, track_id: int, source: str, champs=("bpm", "key", "mode")
    ) -> int:
        """Retire ce qu'UNE source a mesuré (BPM, tonalité…), sœurs comprises —
        pour trancher un désaccord depuis le panneau « À trancher »
        (2026-09-27). Les colonnes audio se lisent des observations : les
        retirer suffit ; `duration` est ré-arbitrée si elle est visée."""
        if source in ("manual",):
            raise ValueError("une saisie manuelle se corrige à la main, pas par retrait")
        total = [0]
        marqueurs = ", ".join(f":c{i}" for i in range(len(champs)))
        params_champs = {f"c{i}": c for i, c in enumerate(champs)}
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)

                def retirer(tid: int) -> None:
                    total[0] += conn.execute(
                        text(
                            "DELETE FROM observations WHERE track_id = :id "
                            f"AND source = :src AND field IN ({marqueurs})"
                        ),
                        {"id": tid, "src": source, **params_champs},
                    ).rowcount
                    if "duration" in champs:
                        self._ecrire_colonnes_discographie(
                            conn, tid, self._arbitrer_discographie(conn, tid, ["duration"])
                        )
                    if "spotify_streams" in champs:
                        # Même règle que `clear_track_spotify_id` : sans
                        # observation restante, la colonne est VIDÉE (sinon
                        # elle garderait le compteur d'un autre morceau).
                        valeurs = self._arbitrer_streams(conn, tid) or {
                            "spotify_streams": None,
                            "spotify_streams_updated": None,
                        }
                        if source == "kworb":
                            valeurs["spotify_daily_streams"] = None
                        conn.execute(update(tracks).where(tracks.c.id == tid).values(**valeurs))

                retirer(track_id)
                effacer_chez_les_soeurs(conn, track_id, retirer)
            return total[0]
        except SQLAlchemyError as e:
            logger.error(f"Erreur retirer_mesures_source({track_id}, {source}): {e}")
            return 0

    def retirer_mesures_heritees(self, track_id: int) -> int:
        """Retire le BPM et la tonalité HÉRITÉS d'une fiche (observations
        `heritage`), sœurs comprises — quand la famille ne les héritait pas (une
        a cappella n'a pas de beat, 2026-09-27). Les colonnes audio se lisent des
        observations : les retirer suffit. Rend le nombre retiré."""
        total = [0]
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)

                def retirer(tid: int) -> None:
                    total[0] += conn.execute(
                        text(
                            "DELETE FROM observations WHERE track_id = :id "
                            "AND source = 'heritage' AND field IN ('bpm', 'key', 'mode')"
                        ),
                        {"id": tid},
                    ).rowcount

                retirer(track_id)
                effacer_chez_les_soeurs(conn, track_id, retirer)
            return total[0]
        except SQLAlchemyError as e:
            logger.error(f"Erreur retirer_mesures_heritees({track_id}): {e}")
            return 0

    def retirer_heritage(
        self, track_id: int, *, garder_ecriture: bool, garder_paroles: bool = False
    ) -> tuple[int, bool]:
        """Retire ce qu'une fiche a HÉRITÉ à tort de son original, sœurs
        comprises : les crédits `source='heritage'` (sauf l'écriture si
        `garder_ecriture`) et des paroles `heritage:<id>`. Décision utilisateur
        2026-09-28 : une démo, une prise alternative, un snippet n'héritent que
        de l'écriture ; une référence de rien — jusque-là ils retombaient sur
        « edition » (paroles ET production). Rend (crédits retirés, paroles
        retirées). `garder_paroles` : une reprise (2026-11-10) garde les paroles
        et l'écriture, seule la production part."""
        from src.models.track import _WRITER_ROLES

        gardes = sorted(r.value for r in _WRITER_ROLES) if garder_ecriture else []
        marqueurs = ", ".join(f":r{i}" for i in range(len(gardes)))
        filtre = f"AND role NOT IN ({marqueurs})" if gardes else ""
        params = {f"r{i}": r for i, r in enumerate(gardes)}
        bilan = [0, False]
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)

                def retirer(tid: int) -> None:
                    bilan[0] += conn.execute(
                        text(
                            "DELETE FROM credits WHERE track_id = :id "
                            f"AND source = 'heritage' {filtre}"
                        ),
                        {"id": tid, **params},
                    ).rowcount
                    if garder_paroles:
                        return
                    bilan[1] |= (
                        conn.execute(
                            text(
                                "UPDATE tracks SET lyrics = NULL, has_lyrics = 0, "
                                "lyrics_source = NULL, lyrics_scraped_at = NULL, "
                                "updated_at = :now WHERE id = :id AND lyrics_source LIKE 'heritage%'"
                            ),
                            {"id": tid, "now": datetime.now()},
                        ).rowcount
                        > 0
                    )

                retirer(track_id)
                effacer_chez_les_soeurs(conn, track_id, retirer)
            return bilan[0], bilan[1]
        except SQLAlchemyError as e:
            logger.error(f"Erreur retirer_heritage({track_id}): {e}")
            return 0, False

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
                # le juge du refus qui suit (`credits_refuses_par_personne`).
                cle = cle_de_doublon(name, role)

                def retirer(tid: int) -> int:
                    lignes = conn.execute(
                        text("SELECT id, name FROM credits WHERE track_id = :t AND role = :r"),
                        {"t": tid, "r": role},
                    ).fetchall()
                    ids = [i for i, n in lignes if cle and cle_de_doublon(n, role) == cle]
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
        from src.utils.credit_sources import fondre_graphies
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

    def record_secondary_role(self, track_id: int, role: str | None) -> bool:
        """Écrit VERBATIM le rôle secondaire (`save_track` le passe en COALESCE :
        il ne sait pas le remplacer par un rôle plus juste, « Writer » → « Cover »)."""
        try:
            with self.engine.begin() as conn:
                conn.execute(
                    update(tracks)
                    .where(tracks.c.id == track_id)
                    .values(secondary_role=role, updated_at=datetime.now())
                )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur record_secondary_role({track_id}): {e}")
            return False

    def record_relationships(self, track_id: int, relationships: list) -> bool:
        """Écrit la colonne `relationships` VERBATIM, `[]` compris.

        Pendant de `record_certifications`, pour la même raison de fond. Nuance
        honnête : le producteur (`genius_api.apply_song_metadata`) est ADDITIF
        (`if rels and not track.relationships`), donc aucune victime connue — on
        aligne pour la cohérence et pour rendre le vidage POSSIBLE, pas pour
        réparer un défaut constaté.

        Écrit sur UNE ligne, donc deux règles des sœurs s'appliquent ici
        (2026-10-19, `soeurs_divergentes` 10 → 48) : jamais de clé locale à la
        machine (`relations_a_stocker` : le `cover_path` d'un sample) ; les
        relations posées À LA MAIN chez une sœur sont gardées
        (`avec_relations_manuelles`, comme l'alignement des sœurs).
        """
        brut = serialiser_relations(relations_a_stocker(relationships))
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
                gid = conn.execute(
                    text("SELECT genius_id FROM tracks WHERE id = :id"), {"id": track_id}
                ).scalar()
                jumelles, _ = ids_soeurs(conn, track_id, gid)
                if jumelles:
                    # Re-sérialisé sous LA forme stockée : deux sœurs se
                    # comparent comme des chaînes.
                    brut = serialiser_relations(
                        json.loads(
                            avec_relations_manuelles(
                                brut,
                                [
                                    conn.execute(
                                        text("SELECT relationships FROM tracks WHERE id = :id"),
                                        {"id": tid},
                                    ).scalar()
                                    for tid in jumelles
                                ],
                            )
                        )
                    )
                # La lecture qu'on écrit est la plus récente de la famille : elle
                # vaut chez TOUTES les sœurs. Écrite sur une seule ligne APRÈS
                # l'alignement de `save_track`, elle divergeait (« Cudi Montage »,
                # 2026-11-13 : l'adresse renommée de « SKELETONS (Demo) » chez
                # KIDS SEE GHOSTS seulement ; à horloges égales, l'alignement
                # suivant aurait rendu l'ancienne, celle du plus petit id).
                for tid in [track_id, *jumelles]:
                    if tid != track_id:
                        self._toucher(conn, tid)
                    conn.execute(
                        text("UPDATE tracks SET relationships = :rels WHERE id = :id"),
                        {"rels": brut, "id": tid},
                    )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur record_relationships({track_id}): {e}")
            return False

    def retirer_contenus(self, track_id: int, contenu_ids) -> int:
        """Retire la relation `contient` du medley vers `contenu_ids`, sur la
        ligne ET ses jumelles d'une même transaction : `record_relationships`
        rendrait une relation hors page gardée chez une sœur. Le refus qui
        l'empêche de revenir est consigné par l'appelant
        (`liens_contenus.delier`). Rend le nombre de lignes modifiées."""
        from src.utils.contenants import TYPE

        cibles = {int(i) for i in contenu_ids}
        faites = 0
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                gid = conn.execute(
                    text("SELECT genius_id FROM tracks WHERE id = :id"), {"id": track_id}
                ).scalar()
                jumelles, _ = ids_soeurs(conn, track_id, gid)
                # Chez une jumelle, la relation vise la ligne contenue de SON
                # artiste : on la reconnaît à la page Genius du contenu.
                urls = {
                    u
                    for (u,) in conn.execute(
                        text("SELECT genius_url FROM tracks WHERE id IN :ids").bindparams(
                            bindparam("ids", expanding=True)
                        ),
                        {"ids": sorted(cibles)},
                    )
                    if u
                }

                def visee(r) -> bool:
                    return r.get("type") == TYPE and (
                        r.get("track_id") in cibles or (r.get("url") or None) in urls
                    )

                for tid in [track_id, *jumelles]:
                    brut = conn.execute(
                        text("SELECT relationships FROM tracks WHERE id = :id"), {"id": tid}
                    ).scalar()
                    relations = json.loads(brut) if brut else []
                    gardees = [r for r in relations if not visee(r)]
                    if len(gardees) == len(relations):
                        continue
                    self._toucher(conn, tid)
                    conn.execute(
                        text("UPDATE tracks SET relationships = :rels WHERE id = :id"),
                        {"rels": serialiser_relations(gardees), "id": tid},
                    )
                    faites += 1
            return faites
        except SQLAlchemyError as e:
            logger.error(f"Erreur retirer_contenus({track_id}): {e}")
            return 0

    def retirer_cles_locales_des_relations(self, *, appliquer: bool = False) -> list[int]:
        """Réparation : retire des `relationships` stockées les clés locales à
        la machine (`CLES_LOCALES_DES_RELATIONS`, le `cover_path` des samples
        posé par `media_enricher` jusqu'au 2026-10-19). Rend les fiches
        concernées ; n'écrit qu'avec `appliquer` (sinon : lecture seule).
        L'alignement des sœurs suit par `realigner_soeurs`."""
        motifs = " OR ".join(
            f"relationships LIKE :m{n}" for n in range(len(CLES_LOCALES_DES_RELATIONS))
        )
        params = {f"m{n}": f'%"{c}"%' for n, c in enumerate(CLES_LOCALES_DES_RELATIONS)}
        a_reecrire: dict[int, str] = {}
        with self.engine.connect() as conn:
            for tid, brut in conn.execute(
                text(f"SELECT id, relationships FROM tracks WHERE {motifs}"), params  # noqa: S608
            ):
                try:
                    relations = json.loads(brut)
                except (TypeError, ValueError):
                    continue
                propres = relations_a_stocker(relations)
                if propres != relations:
                    # LA forme stockée : deux sœurs se comparent comme des chaînes.
                    a_reecrire[tid] = serialiser_relations(propres)
        if appliquer and a_reecrire:
            # Aucun verdict ne dépend des relations : rien à recalculer.
            with self._ecrire() as conn:
                for tid, brut in a_reecrire.items():
                    conn.execute(
                        text("UPDATE tracks SET relationships = :r WHERE id = :t"),
                        {"r": brut, "t": tid},
                    )
        return sorted(a_reecrire)

    def record_spotify_streams(
        self,
        track_id: int,
        streams: int,
        source: str,
        updated_at=None,
        *,
        daily_streams: int | None = None,
    ) -> bool:
        """Enregistre ce qu'UNE source a vu, puis arbitre la valeur de la colonne.

        updated_at : fraîcheur RÉELLE de la source — date « Last updated » de la
        page Kworb, instant du scrape pour Spotify web — sinon now().

        `source` nomme qui a lu la valeur. La clé d'upsert d'une observation étant
        `(track_id, field, source)`, deux sources coexistent sans s'écraser : c'est
        ce qui rend la comparaison Kworb / Spotify possible sans rien dupliquer.

        **La colonne n'est pas écrite par l'appelant : elle est ARBITRÉE ici.**
        Chaque source ne déclare que ce qu'elle a vu ; la valeur inscrite est le
        verdict de `reconcile_spotify_streams`, recalculé dans la MÊME transaction
        à partir de toutes les observations du morceau. L'ordre d'exécution des
        sources n'a donc aucun effet : « Kworb puis Spotify » et « Spotify puis
        Kworb » laissent la base dans le même état.

        `daily_streams=None` laisse `spotify_daily_streams` INTACT : Spotify web
        ne publie aucun chiffre quotidien, et y écrire None effacerait la valeur
        de Kworb, seule source à en donner.
        """
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                # seen_at = fraîcheur de la source VERBATIM (chemin text() de
                # `_upsert_observations`) : date « Last updated » pour Kworb,
                # instant du scrape pour Spotify.
                self._upsert_observations(
                    conn,
                    track_id,
                    # Champ canonique : `reconcile.SPOTIFY_STREAMS_FIELD` (importé
                    # localement dans `_arbitrer_streams`, cf. cycle d'imports).
                    [Observation("spotify_streams", streams, source, seen_at=updated_at)],
                )
                if daily_streams is not None:
                    # Avant l'arbitrage, qui lit ce rythme.
                    conn.execute(
                        update(tracks)
                        .where(tracks.c.id == track_id)
                        .values(spotify_daily_streams=daily_streams)
                    )
                values = self._arbitrer_streams(conn, track_id)
                if daily_streams is not None:
                    values["spotify_daily_streams"] = daily_streams
                if values:
                    conn.execute(update(tracks).where(tracks.c.id == track_id).values(**values))
                # Historique : l'ID PRINCIPAL de la fiche (une source à valeur
                # unique ne s'alimente que depuis lui), jamais bloquant.
                principal = conn.execute(
                    select(tracks.c.spotify_id).where(tracks.c.id == track_id)
                ).scalar()
                self._noter_lecture_compteur(
                    conn, principal, source, streams, daily_streams, updated_at
                )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur record_spotify_streams (track_id={track_id}): {e}")
            return False

    #: Au-delà, une lecture d'historique est purgée (au passage d'une nouvelle).
    LECTURES_COMPTEURS_JOURS = 180

    @staticmethod
    def _noter_lecture_compteur(
        conn, spotify_id, source: str, valeur, quotidien, lu_le=None
    ) -> None:
        """Historique des compteurs (e61) — écrivain dédié, ADDITIF, jamais bloquant.

        Une lecture par (ID Spotify, source, jour) : la plus récente du jour
        l'emporte. Écrit dans la transaction de l'appelant (`conn`) ; un échec est
        journalisé et n'empêche jamais l'écriture du compteur qu'il accompagne.
        Les lectures de cet ID de plus de `LECTURES_COMPTEURS_JOURS` jours sont
        purgées au passage. Aucune colonne de fiche n'en dépend : rien à
        recalculer.
        """
        if not spotify_id or valeur is None:
            return
        try:
            if isinstance(lu_le, str):
                lu_le = datetime.fromisoformat(lu_le)
            lu_le = (lu_le or datetime.now()).replace(tzinfo=None)
            conn.execute(
                text(
                    "INSERT INTO lectures_compteurs "
                    "(spotify_id, source, valeur, quotidien, lu_le, jour) "
                    "VALUES (:sid, :source, :valeur, :quotidien, :lu_le, :jour) "
                    "ON CONFLICT(spotify_id, source, jour) DO UPDATE SET "
                    "valeur = excluded.valeur, quotidien = excluded.quotidien, "
                    "lu_le = excluded.lu_le WHERE excluded.lu_le >= lu_le"
                ),
                {
                    "sid": spotify_id,
                    "source": source,
                    "valeur": int(valeur),
                    "quotidien": None if quotidien is None else int(quotidien),
                    "lu_le": lu_le.strftime("%Y-%m-%d %H:%M:%S"),
                    "jour": lu_le.strftime("%Y-%m-%d"),
                },
            )
            limite = datetime.now() - timedelta(days=TrackRepository.LECTURES_COMPTEURS_JOURS)
            conn.execute(
                text("DELETE FROM lectures_compteurs WHERE spotify_id = :sid AND lu_le < :limite"),
                {"sid": spotify_id, "limite": limite.strftime("%Y-%m-%d %H:%M:%S")},
            )
        except (SQLAlchemyError, ValueError, TypeError) as e:
            logger.warning(f"Historique des compteurs non écrit ({spotify_id}, {source}): {e}")

    def historique_compteurs(self, spotify_ids) -> list[tuple[int, datetime]]:
        """Lectures passées d'un ou plusieurs ID Spotify : `[(valeur, lu_le)]`, triées.

        Même format que `compteurs_partages.lectures`. Toutes sources confondues
        (Kworb et Spotify web), les ID réunis (deux fiches qui se partagent un
        compteur se lisent d'un seul tenant en passant les deux).
        """
        ids = [spotify_ids] if isinstance(spotify_ids, str) else [i for i in spotify_ids if i]
        if not ids:
            return []
        requete = text(
            "SELECT valeur, lu_le FROM lectures_compteurs "
            "WHERE spotify_id IN :ids ORDER BY lu_le, id"
        ).bindparams(bindparam("ids", expanding=True))
        with self.engine.connect() as conn:
            lignes = conn.execute(requete, {"ids": ids}).all()
        return [
            (int(v), lu if isinstance(lu, datetime) else datetime.fromisoformat(str(lu)))
            for v, lu in lignes
        ]

    def forget_spotify_streams_observation(self, track_id: int, source: str) -> bool:
        """Retire l'observation de streams d'UNE source, puis ré-arbitre la colonne.

        Pendant de `record_spotify_streams`, pour une observation que sa source ne
        confirme plus (2026-09-23) : l'arbitrage est une priorité PURE, sans
        fraîcheur, donc une valeur Kworb qu'aucun run ne réécrit plus garde la
        colonne indéfiniment — Kanye « Runaway » affichait 35 M (une ligne Kworb
        d'avant la règle des IDs partagés) contre 1,26 Md lus sur Spotify.

        S'il ne reste AUCUNE observation, la colonne est VIDÉE (comme
        `clear_track_spotify_id`) : laisser le chiffre en place en ferait une
        valeur sans source. Le quotidien ne vient que de Kworb et n'est pas
        arbitré : il part avec l'observation Kworb.
        """
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)

                # Lignes sœurs comprises : laissée chez l'une, l'observation
                # reviendrait par l'union de fin de transaction.
                def oublier(tid: int) -> int:
                    supprimees = conn.execute(
                        text(
                            "DELETE FROM observations WHERE track_id = :tid "
                            "AND field = 'spotify_streams' AND source = :src"
                        ),
                        {"tid": tid, "src": source},
                    ).rowcount
                    if supprimees:
                        valeurs = self._arbitrer_streams(conn, tid) or {
                            "spotify_streams": None,
                            "spotify_streams_updated": None,
                        }
                        if source == "kworb":
                            valeurs["spotify_daily_streams"] = None
                        conn.execute(update(tracks).where(tracks.c.id == tid).values(**valeurs))
                    return supprimees

                if not oublier(track_id):
                    return False
                effacer_chez_les_soeurs(conn, track_id, oublier)
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur forget_spotify_streams_observation({track_id}, {source}): {e}")
            return False

    def _arbitrer_streams(self, conn, track_id: int) -> dict:
        """Colonnes de streams à écrire, d'après TOUTES les observations du morceau.

        Le `seen_at` retenu est celui de l'observation GAGNANTE, pas l'instant du
        présent appel : sans quoi une écriture Spotify daterait d'aujourd'hui une
        valeur qui vient en réalité de la dernière mise à jour de Kworb.
        """
        # Import LOCAL : `src.enrichment.reconcile` tire `src.utils.*`, dont
        # l'`__init__` importe `DataEnricher` — un import au sommet reboucle sur
        # ce module. C'est l'idiome anti-cycle déjà en place chez les providers.
        from src.enrichment.reconcile import SPOTIFY_STREAMS_FIELD, reconcile_spotify_streams

        if self._compteur_partage(conn, track_id):
            # Règle 2a (2026-10-27) : Spotify partage ce compteur avec une autre
            # fiche, qui le porte ; ici il ne compte pas. Les observations restent.
            return {
                "spotify_streams": None,
                "spotify_streams_updated": None,
                "spotify_daily_streams": None,
            }
        observations = [
            o for o in self._get_observations(conn, track_id) if o.field == SPOTIFY_STREAMS_FIELD
        ]
        rythme = conn.execute(
            select(tracks.c.spotify_daily_streams).where(tracks.c.id == track_id)
        ).scalar()
        verdict = reconcile_spotify_streams(observations, settings.streams_master, rythme)
        if verdict is None and observations:
            # Que des « 0 » : aucune mesure, la colonne se vide.
            return {
                "spotify_streams": None,
                "spotify_streams_updated": None,
                "spotify_daily_streams": None,
            }
        if verdict is None:
            return {}
        value = self._as_int_or_none(verdict.value)
        if value is None:
            logger.warning(
                f"Streams non numériques pour track_id={track_id} "
                f"(source {verdict.source}, valeur {verdict.value!r}) — colonne inchangée"
            )
            return {}
        gagnante = next((o for o in observations if o.source == verdict.source), None)
        vue_le = gagnante.seen_at if gagnante is not None else None
        return {
            "spotify_streams": value,
            "spotify_streams_updated": date_bind(vue_le or datetime.now()),
        }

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
        from src.enrichment.reconcile import (
            DISCOGRAPHY_PRIORITIES,
            resolve_by_priority,
            resoudre_date_de_sortie,
            resoudre_duree,
        )
        from src.utils.dates import completer as _completer

        observations = self._get_observations(conn, track_id)
        from src.utils.concordance_paroles import paroles_de_reference

        fiche = conn.execute(
            text("SELECT title, lyrics, lyrics_source, artist_id FROM tracks WHERE id = :id"),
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
        """Durées des éditions connues de la fiche (`track_editions`), pour le
        veto du vote — lues seulement s'il est levé (`reconcile.VETO_DU_VOTE`)."""
        from src.enrichment import reconcile as _reconcile

        if not _reconcile.VETO_DU_VOTE:
            return ()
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
        conn.execute(
            text(f"UPDATE tracks SET {sets}, updated_at = :now WHERE id = :tid"),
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

    def _rearbitrer_lrc(self, conn, track_id: int) -> None:
        """Le verdict LRC (`reconcile._reconcile_lyrics_synced` — la MÊME
        fonction que la lecture appliquait : départage par la durée, démenti
        par les paroles Genius, rien pour un instrumental constaté) écrit en
        colonne (chantier A, lot 4). Sans observation, ou si le moteur ne
        conclut pas, la colonne reste."""
        from src.enrichment.reconcile import _reconcile_lyrics_synced
        from src.utils.concordance_paroles import paroles_de_reference
        from src.utils.lrc_garde import CHAMP_DUREE_AUDIO, audios_des_lrc

        lues = [
            Observation(r[0], r[2], r[1], seen_at=r[3])
            for r in conn.execute(
                text(
                    "SELECT field, source, value, seen_at FROM observations "
                    "WHERE track_id = :t AND field IN ('lyrics_synced', 'duration', :audio)"
                ),
                {"t": track_id, "audio": CHAMP_DUREE_AUDIO},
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
        res = _reconcile_lyrics_synced(
            obs,
            _clean_duration(ligne["duration"]),
            paroles_de_reference(ligne["lyrics"], ligne["lyrics_source"]),
            bool(ligne["instrumental"]),
            duree_confirmee=self._duree_confirmee(conn, track_id, ligne["duration"]),
            titre=ligne["title"],
            audios=audios_des_lrc(lues),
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
            if gid:
                jumelles = ids_soeurs(conn, tid, gid)[0]
                # Les observations de l'ENREGISTREMENT d'abord : un écrivain
                # qui n'en pose que sur SA ligne laissait la sœur recalculer
                # sans elles (« Outro » : 167 s chez Josman, 421 s chez Népal,
                # 2026-10-29). Les retraits, eux, passent par
                # `effacer_chez_les_soeurs` — garde : `test_retraits_d_observations`.
                if jumelles:
                    unir_observations(conn, [tid, *jumelles])
                    # Les ÉDITIONS aussi : leur durée entre dans le verdict de
                    # la durée (« Make Her Say » notée chez Kid Cudi, pas chez
                    # Kanye, 2026-10-29).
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

    def realigner_soeurs(self, *, appliquer: bool = False) -> dict[int, int]:
        """Rejoue `synchroniser_soeurs` sur chaque famille de lignes sœurs (même
        `genius_id` chez plusieurs artistes), puis rematérialise ses membres —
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
        change le total d'une fiche hors famille est recalculée avec elle."""
        changes: dict[int, int] = {}
        with self.engine.connect() as conn:
            try:
                familles = conn.execute(
                    text(
                        "SELECT genius_id, MIN(id) FROM tracks WHERE genius_id IS NOT NULL "
                        "GROUP BY genius_id HAVING COUNT(DISTINCT artist_id) > 1"
                    )
                ).all()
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
                        changes[gid] = reecrites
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

    def etat_parution_apple(self, release_id: int) -> tuple[str | None, Any]:
        """`(collectionId Apple rattaché ou None, date de la dernière recherche
        par code-barres ou None)` d'une parution (e56)."""
        with self.engine.connect() as conn:
            collection = conn.execute(
                text(
                    "SELECT external_id FROM release_identifiers "
                    "WHERE release_id = :r AND source = 'apple_music' LIMIT 1"
                ),
                {"r": release_id},
            ).scalar()
            vu = conn.execute(
                text("SELECT apple_checked_at FROM releases WHERE id = :r"), {"r": release_id}
            ).scalar()
        return (str(collection) if collection is not None else None), vu

    def noter_parution_apple(
        self, release_id: int, artist_id: int, collection_id: str | int | None
    ) -> None:
        """Une recherche Apple par code-barres a RÉPONDU : datée ; l'album
        trouvé devient un identifiant de la parution (les fiches iTunes de ses
        pistes la rejoignent alors par `_release_par_identifiant`)."""
        now = datetime.now()
        with self.engine.begin() as conn:
            conn.execute(
                text("UPDATE releases SET apple_checked_at = :now WHERE id = :r"),
                {"now": now, "r": release_id},
            )
            if collection_id is not None:
                conn.execute(
                    text(
                        "INSERT OR IGNORE INTO release_identifiers "
                        "(release_id, artist_id, source, external_id, created_at) "
                        "VALUES (:r, :a, 'apple_music', :ext, :now)"
                    ),
                    {"r": release_id, "a": artist_id, "ext": str(collection_id), "now": now},
                )

    def oublier_parution_apple(self, release_id: int, collection_id: str | int) -> bool:
        """Défait un rattachement Apple jugé faux (geste humain) : l'album
        Apple n'est plus un identifiant de la parution, la date du constat
        reste (pas redemandé avant expiration). Les liens déjà posés par cet
        identifiant se défont à part (`unlink_track_from_release`). Rend True
        si l'identifiant était là. Le retrait se REFUSE (nature `album_apple`,
        par disque Deezer) : sans refus, la recherche par code-barres suivante
        le reposait (SCH « Loup noir », défait le 30/10, revenu le 14/11)."""
        from src.utils.corrections_fiches import memoriser_album_apple_refuse

        with self.engine.begin() as conn:
            retire = (
                conn.execute(
                    text(
                        "DELETE FROM release_identifiers WHERE release_id = :r "
                        "AND source = 'apple_music' AND external_id = :ext"
                    ),
                    {"r": release_id, "ext": str(collection_id)},
                ).rowcount
                > 0
            )
            parution = conn.execute(
                text(
                    "SELECT a.name, r.deezer_album_id, r.title FROM releases r "
                    "JOIN artists a ON a.id = r.artist_id WHERE r.id = :r"
                ),
                {"r": release_id},
            ).first()
        if parution is not None and parution[1] is not None:
            memoriser_album_apple_refuse(parution[0], parution[1], collection_id, parution[2])
        return retire

    def etat_parution_spotify(self, release_id: int) -> tuple[str | None, Any]:
        """`(ID d'album Spotify de la parution ou None, date de la dernière
        recherche MusicBrainz ou None)` (e57). L'album Spotify est un
        identifiant `spotify_web`, la source des parutions Spotify."""
        with self.engine.connect() as conn:
            album = conn.execute(
                text(
                    "SELECT external_id FROM release_identifiers "
                    "WHERE release_id = :r AND source = 'spotify_web' LIMIT 1"
                ),
                {"r": release_id},
            ).scalar()
            vu = conn.execute(
                text("SELECT mb_checked_at FROM releases WHERE id = :r"), {"r": release_id}
            ).scalar()
        return (str(album) if album is not None else None), vu

    def parutions_sans_musicbrainz(self, artiste: str | None = None) -> list[dict]:
        """Les parutions à album Deezer que MusicBrainz n'a jamais jugées (ni
        `mb_checked_at`, ni `mb_live`) : `[{id, artist_id, artiste, title, upc,
        deezer_album_id}]`, par artiste puis parution
        (`scripts/completer_parutions_musicbrainz.py`)."""
        sql = (
            "SELECT r.id, r.artist_id, a.name AS artiste, r.title, r.upc, r.deezer_album_id "
            "FROM releases r JOIN artists a ON a.id = r.artist_id "
            "WHERE r.deezer_album_id IS NOT NULL "
            "AND r.mb_checked_at IS NULL AND r.mb_live IS NULL"
        )
        params: dict = {}
        if artiste:
            sql += " AND a.name = :nom"
            params["nom"] = artiste
        with self.engine.connect() as conn:
            lignes = conn.execute(text(sql + " ORDER BY a.name, r.id"), params).mappings()
            return [dict(r) for r in lignes]

    def poser_upc_parution(self, release_id: int, upc: str) -> bool:
        """Pose le code-barres d'une parution qui n'en a pas (lu chez Deezer).
        Une parution qui en a un le garde : un code-barres ne se remplace pas.
        Rend True si la ligne a changé."""
        if not cle_upc(upc):
            return False
        with self.engine.begin() as conn:
            return bool(
                conn.execute(
                    text(
                        "UPDATE releases SET upc = :u, updated_at = :now "
                        "WHERE id = :r AND upc IS NULL"
                    ),
                    {"u": str(upc), "r": release_id, "now": datetime.now()},
                ).rowcount
            )

    def noter_parution_musicbrainz(
        self,
        release_id: int,
        artist_id: int,
        spotify_album_id: str | None,
        live: bool | None = None,
    ) -> None:
        """Une recherche MusicBrainz par code-barres a RÉPONDU : datée ; l'album
        Spotify retenu (garde : lien Deezer = notre album) devient un
        identifiant `spotify_web` de la parution ; `live` (e64) dit si son
        release-group est un album live (None : rien de connu, rien d'écrit)."""
        now = datetime.now()
        with self.engine.begin() as conn:
            conn.execute(
                text("UPDATE releases SET mb_checked_at = :now WHERE id = :r"),
                {"now": now, "r": release_id},
            )
            if live is not None:
                conn.execute(
                    text("UPDATE releases SET mb_live = :l WHERE id = :r"),
                    {"l": bool(live), "r": release_id},
                )
            if spotify_album_id:
                conn.execute(
                    text(
                        "INSERT OR IGNORE INTO release_identifiers "
                        "(release_id, artist_id, source, external_id, created_at) "
                        "VALUES (:r, :a, 'spotify_web', :ext, :now)"
                    ),
                    {"r": release_id, "a": artist_id, "ext": str(spotify_album_id), "now": now},
                )

    def get_release_id_for_deezer_album(self, artist_id: int, deezer_album_id: int) -> int | None:
        try:
            with self.engine.connect() as conn:
                row = conn.execute(
                    text(
                        "SELECT release_id FROM release_identifiers WHERE artist_id = :aid "
                        "AND source = 'deezer' AND external_id = :ext"
                    ),
                    {"aid": artist_id, "ext": str(int(deezer_album_id))},
                ).first()
            return int(row[0]) if row else None
        except SQLAlchemyError as e:
            logger.error(
                f"Erreur get_release_id_for_deezer_album({artist_id}, {deezer_album_id}): {e}"
            )
            return None

    # ── Crédits d'ALBUM Genius (e66) ─────────────────────────────────────────
    # Clé = l'ID d'album Genius ; l'album se relie à ses parutions par
    # `release_identifiers` (source `genius`). Aucune colonne de fiche n'en
    # dépend : écrivain hors `_ecrire`.

    def albums_genius_de_l_artiste(
        self, artist_id: int, track_ids: Iterable[int] | None = None
    ) -> list[int]:
        """Les ID d'album Genius des parutions À l'artiste (`scope='own'`),
        restreintes à celles qui portent l'une des `track_ids` si elles sont
        données. Triés, sans doublon."""
        sql = (
            "SELECT DISTINCT CAST(ri.external_id AS INTEGER) FROM release_identifiers ri "
            "JOIN releases r ON r.id = ri.release_id "
            "WHERE ri.source = 'genius' AND r.artist_id = :aid AND r.scope = 'own'"
        )
        params: dict[str, Any] = {"aid": artist_id}
        if track_ids is not None:
            ids = sorted({int(t) for t in track_ids})
            if not ids:
                return []
            sql += (
                " AND EXISTS (SELECT 1 FROM release_tracks rt WHERE rt.release_id = r.id "
                "AND rt.track_id IN :tids)"
            )
            params["tids"] = ids
        stmt = text(sql)
        if track_ids is not None:
            stmt = stmt.bindparams(bindparam("tids", expanding=True))
        with self.engine.connect() as conn:
            return sorted(int(r[0]) for r in conn.execute(stmt, params) if r[0])

    def lectures_credits_album(self, genius_album_ids: Iterable[int]) -> dict[int, dict]:
        """`{id: {issue, nb_credits, detail, lu_le}}` — la dernière lecture des
        crédits d'album de chaque ID connu."""
        ids = sorted({int(i) for i in genius_album_ids})
        if not ids:
            return {}
        stmt = text(
            "SELECT genius_album_id, issue, nb_credits, detail, lu_le "
            "FROM genius_album_lectures WHERE genius_album_id IN :ids"
        ).bindparams(bindparam("ids", expanding=True))
        with self.engine.connect() as conn:
            return {
                int(r["genius_album_id"]): {
                    "issue": r["issue"],
                    "nb_credits": r["nb_credits"],
                    "detail": r["detail"],
                    "lu_le": r["lu_le"],
                }
                for r in conn.execute(stmt, {"ids": ids}).mappings()
            }

    def enregistrer_credits_album(
        self,
        genius_album_id: int,
        issue: str,
        credits_album: list | None = None,
        *,
        detail: str | None = None,
        lu_le: datetime | None = None,
    ) -> None:
        """Écrivain DÉDIÉ des crédits d'album (une transaction par album).

        `issue` « lu » ou « absent » : Genius a répondu, ses crédits REMPLACENT
        ceux de l'album (aucun pour « absent »). « echec » : pas de réponse,
        les crédits d'avant restent, seule la lecture est notée."""
        from src.utils.credits_album_genius import ABSENT, ECHEC, LU

        if issue not in (LU, ABSENT, ECHEC):
            raise ValueError(f"issue de lecture inconnue : {issue!r}")
        aid = int(genius_album_id)
        credits_album = list(credits_album or []) if issue == LU else []
        lu_le = (lu_le or datetime.now()).replace(microsecond=0)
        with self.engine.begin() as conn:
            if issue != ECHEC:
                conn.execute(
                    text("DELETE FROM genius_album_credits WHERE genius_album_id = :a"),
                    {"a": aid},
                )
                for c in credits_album:
                    conn.execute(
                        text(
                            "INSERT OR IGNORE INTO genius_album_credits "
                            "(genius_album_id, name, role, role_detail, libelle, "
                            "genius_artist_id) VALUES (:a, :n, :r, :d, :l, :g)"
                        ),
                        {
                            "a": aid,
                            "n": c.name,
                            "r": c.role,
                            "d": c.role_detail,
                            "l": c.libelle,
                            "g": c.genius_artist_id,
                        },
                    )
            nb = conn.execute(
                text("SELECT COUNT(*) FROM genius_album_credits WHERE genius_album_id = :a"),
                {"a": aid},
            ).scalar()
            conn.execute(
                text(
                    "INSERT INTO genius_album_lectures "
                    "(genius_album_id, issue, nb_credits, detail, lu_le) "
                    "VALUES (:a, :i, :n, :d, :lu) ON CONFLICT(genius_album_id) DO UPDATE SET "
                    "issue = excluded.issue, nb_credits = excluded.nb_credits, "
                    "detail = excluded.detail, lu_le = excluded.lu_le"
                ),
                {"a": aid, "i": issue, "n": int(nb or 0), "d": detail, "lu": lu_le},
            )

    def credits_album(self, release_id: int) -> list[dict[str, Any]]:
        """Les crédits d'album d'une parution, par son ID d'album Genius :
        `[{name, role, role_detail, libelle, genius_artist_id, genius_album_id}]`,
        dans l'ordre de Genius. Vide si la parution n'a pas d'ID Genius ou si
        l'album n'a pas encore été lu (voir `lectures_credits_album`)."""
        with self.engine.connect() as conn:
            return [
                dict(r)
                for r in conn.execute(
                    text(
                        "SELECT c.name, c.role, c.role_detail, c.libelle, "
                        "c.genius_artist_id, c.genius_album_id "
                        "FROM genius_album_credits c "
                        "WHERE c.genius_album_id IN (SELECT CAST(ri.external_id AS INTEGER) "
                        "FROM release_identifiers ri WHERE ri.release_id = :r "
                        "AND ri.source = 'genius') ORDER BY c.genius_album_id, c.id"
                    ),
                    {"r": release_id},
                ).mappings()
            ]

    @staticmethod
    def _purger_credits_album_sans_parution(conn) -> int:
        """Retire les crédits et lectures d'album dont plus AUCUNE parution ne
        porte l'ID Genius (dernière parution supprimée avec son artiste).
        Dans la transaction de l'appelant."""
        sans = (
            "genius_album_id NOT IN (SELECT CAST(external_id AS INTEGER) "
            "FROM release_identifiers WHERE source = 'genius')"
        )
        n = conn.execute(
            text(f"DELETE FROM genius_album_credits WHERE {sans}")
        ).rowcount  # noqa: S608
        conn.execute(text(f"DELETE FROM genius_album_lectures WHERE {sans}"))  # noqa: S608
        return n or 0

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
                    "SELECT rt.id AS rt_id, rt.position_source, r.title FROM release_tracks rt "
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

    def album_de_la_fiche(self, track_id: int) -> tuple[str | None, int | None] | None:
        """`(album, album_override)` tels qu'écrits, None si la fiche manque —
        pour l'appelant qui vient de changer l'album repère et tient la fiche
        en mémoire (`revue_actions._sortir_du_disque`)."""
        with self.engine.connect() as conn:
            ligne = conn.execute(
                select(tracks.c.album, tracks.c.album_override).where(tracks.c.id == track_id)
            ).first()
        return (ligne[0], ligne[1]) if ligne is not None else None

    def clear_track_album(self, track_id: int) -> bool:
        """Détache un morceau de son album (édition MANUELLE : album_override=1
        empêche l'API de re-remplir le champ au prochain prefill). Par `_ecrire`
        (2026-10-29) : l'album entre dans le score de la recherche YouTube, donc
        dans le total YTM (`_videos_exclues`)."""
        try:
            stmt = (
                update(tracks)
                .where(tracks.c.id == track_id)
                .values(album=None, album_override=1, updated_at=datetime.now())
            )
            with self._ecrire() as conn:
                self._toucher(conn, track_id)
                conn.execute(stmt)
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur clear_track_album (track_id={track_id}): {e}")
            return False

    def oublier_pochettes(self, chemins) -> int:
        """Vide `cover_path` de TOUTES les lignes qui désignent un de ces fichiers
        (relatifs à IMAGES_DIR), lignes sœurs comprises : la colonne est
        partagée, une sœur qui le garderait le rendrait. `save_track` ne le peut
        pas (`COALESCE`). Sert au retrait des photos d'artiste que Genius sert à
        la place d'une pochette (2026-11-03). Renvoie le nombre de lignes."""
        chemins = sorted(set(chemins))
        if not chemins:
            return 0
        try:
            with self._ecrire() as conn:
                ids = [
                    r[0]
                    for r in conn.execute(
                        select(tracks.c.id).where(tracks.c.cover_path.in_(chemins))
                    )
                ]
                for track_id in ids:
                    self._toucher(conn, track_id)
                if ids:
                    conn.execute(
                        update(tracks)
                        .where(tracks.c.id.in_(ids))
                        .values(cover_path=None, updated_at=datetime.now())
                    )
            return len(ids)
        except SQLAlchemyError as e:
            logger.error(f"Erreur oublier_pochettes ({len(chemins)} fichiers): {e}")
            return 0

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

    def cas_de_projets(self, artist_id: int) -> list[dict]:
        """Les cas du panneau « même projet ? » (`projets_en_base.cas_de_projets`)."""
        with self.engine.connect() as conn:
            return cas_de_projets(conn, artist_id)

    def memoriser_meme_projet(self, artist_id: int, release_ids) -> BilanProjets:
        """Geste du panneau : ces éditions sont du même projet (décision gardée)."""
        with self.engine.begin() as conn:
            return memoriser_meme_projet(conn, artist_id, release_ids)

    def oublier_meme_projet(self, artist_id: int, release_ids) -> BilanProjets:
        """« ↩ Rétablir » du geste : les règles reprennent la main."""
        with self.engine.begin() as conn:
            return oublier_meme_projet(conn, artist_id, release_ids)

    def poser_second_disque(self, artist_id: int, release_id: int, oui: bool = True) -> bool:
        """Type une édition « second disque » du projet, ou l'oublie (décision
        gardée, `projets_en_base.poser_second_disque`)."""
        with self.engine.begin() as conn:
            change = poser_second_disque(conn, artist_id, release_id, oui)
            regrouper_en_base(conn, artist_id)  # la base du projet en dépend
            return change

    def projet_d_album(
        self, artist_id: int, titre: str, spotify_album_ids: str | None = None
    ) -> int | None:
        """Le projet qu'un album nommé par une source désigne (`projet_de`)."""
        with self.engine.connect() as conn:
            return projet_de(conn, artist_id, spotify_album_ids=spotify_album_ids, titre=titre)

    @staticmethod
    def _artistes_des_parutions(conn, track_id: int) -> list[int]:
        """Les artistes dont une parution porte la fiche (projets à refaire)."""
        return [
            a
            for (a,) in conn.execute(
                text(
                    "SELECT DISTINCT r.artist_id FROM release_tracks rt "
                    "JOIN releases r ON r.id = rt.release_id WHERE rt.track_id = :t ORDER BY 1"
                ),
                {"t": track_id},
            )
        ]

    def artistes_qui_apparaissent_chez(self, artist_id: int) -> list[tuple[int, str]]:
        """Les AUTRES artistes de la base dont une édition d'apparition est créditée
        à cet artiste (les membres d'un groupe, `projets_en_base.reunies_par_l_hote`),
        ou qui séparent un disque que lui réunit (`reunies_par_identifiant`)."""
        from src.utils.cert_normalize import normalize_text

        with self.engine.connect() as conn:
            nom = conn.execute(
                text("SELECT name FROM artists WHERE id = :a"), {"a": artist_id}
            ).scalar()
            if not nom:
                return []
            cle = normalize_text(nom)
            divergents = {
                artiste
                for artiste, _, _ in disques_divergents(
                    conn.execute(
                        text(SQL_DISQUES_PARTAGES.format(filtre="hi.artist_id = :a")),
                        {"a": artist_id},
                    )
                )
            }
            return sorted(
                {
                    (aid, autre)
                    for aid, autre in conn.execute(text("SELECT id, name FROM artists"))
                    if aid in divergents
                }
                | {
                    (aid, membre)
                    for aid, membre, credit in conn.execute(
                        text(
                            "SELECT DISTINCT r.artist_id, a.name, r.credited_artist_name "
                            "FROM releases r JOIN artists a ON a.id = r.artist_id "
                            "WHERE r.scope = 'appearance' AND r.artist_id != :a "
                            "AND r.credited_artist_name IS NOT NULL"
                        ),
                        {"a": artist_id},
                    )
                    if credit and normalize_text(credit) == cle
                }
            )

    def regrouper_projets(self, artist_id: int) -> BilanProjets:
        """Réunit les éditions de l'artiste en projets (e67, `utils/projets_disques`).
        Idempotent ; appelé en fin des étapes qui écrivent des parutions
        (discographie, identité) et par les gestes qui en créent ou en
        suppriment. Écrivain par lots, hors `_ecrire` (aucune fiche touchée)."""
        with self.engine.begin() as conn:
            return regrouper_en_base(conn, artist_id)

    def singles_fondus(self, *, appliquer: bool = False) -> list[dict[str, Any]]:
        """Sépare les parutions d'album fondues avec le single de leur titre.

        Le single Deezer « Vinyl Days » (1 piste) avait adopté AU TITRE la
        parution de l'album Genius du même nom (`_adopter_parution_heritee`
        avant `_parution_compatible`, 2026-11-13) : la parution portait l'ID
        Deezer, le code-barres, le type et la date du single, et les contrôles
        Apple / MusicBrainz / Spotify faits sur ce code-barres. Pour chacune
        (`forme_parution.single_fondu`) :

        - le single retrouve SA parution (`deezer:<id>`) : ID Deezer, code-barres,
          type, date, la place de sa piste et ce qui dérive du code-barres
          (identifiant `spotify_web`, constats Apple et MusicBrainz) ; l'ID
          Apple aussi quand toutes ses places sur la parution sont celles du
          single, ou qu'il n'en a aucune et vient donc du code-barres (sinon
          c'est l'album Apple, il reste) ;
        - la parution de l'album perd tout cela ; elle est fondue dans la
          parution de l'album Deezer du même titre quand elle existe (même
          artiste et périmètre, type album / EP, la moitié au moins de ses
          pistes déjà liées) — garde : l'album Deezer.

        Rend le plan `[{release_id, titre, artist_id, single, pistes_single,
        apple_au_single, album_deezer, pistes, communes}]` ; n'écrit qu'avec
        `appliquer`, en une transaction."""
        with self.engine.begin() as conn:
            plan = self._plan_singles_fondus(conn)
            if appliquer:
                for cas in plan:
                    self._separer_single_fondu(conn, cas)
        return plan

    @staticmethod
    def _pistes_de_parution(conn, release_id: int) -> set[int]:
        return {
            int(t)
            for (t,) in conn.execute(
                text("SELECT track_id FROM release_tracks WHERE release_id = :r"),
                {"r": release_id},
            )
        }

    @staticmethod
    def _plan_singles_fondus(conn) -> list[dict[str, Any]]:
        lignes = (
            conn.execute(
                text(
                    "SELECT r.*, (SELECT COUNT(*) FROM release_tracks rt WHERE rt.release_id = r.id) "
                    "AS n, (SELECT COUNT(*) FROM release_tracks rt WHERE rt.release_id = r.id "
                    "AND (rt.source = 'deezer' OR EXISTS (SELECT 1 FROM release_track_sources "
                    "rts WHERE rts.release_track_id = rt.id AND rts.source = 'deezer'))) "
                    "AS n_deezer "
                    "FROM releases r WHERE r.record_type = 'single' ORDER BY r.id"
                )
            )
            .mappings()
            .all()
        )
        plan = []
        for r in lignes:
            if not single_fondu(r["record_type"], int(r["n"]), int(r["n_deezer"])):
                continue
            rid = int(r["id"])
            ids = conn.execute(
                text("SELECT source, external_id FROM release_identifiers WHERE release_id = :r"),
                {"r": rid},
            ).all()
            deezer = [e for s, e in ids if s == "deezer"]
            if len(deezer) != 1:
                continue  # rien ne désigne le single sans ambiguïté : à l'humain
            sources = conn.execute(
                text(
                    "SELECT rts.source, rt.track_id FROM release_track_sources rts "
                    "JOIN release_tracks rt ON rt.id = rts.release_track_id "
                    "WHERE rt.release_id = :r"
                ),
                {"r": rid},
            ).all()
            pistes_single = sorted({int(t) for s, t in sources if s == "deezer"})
            apple = {int(t) for s, t in sources if s == "apple_music"}
            pistes = TrackRepository._pistes_de_parution(conn, rid)
            album, communes = None, 0
            candidates = (
                conn.execute(
                    text(
                        "SELECT r.id, r.title, r.record_type FROM releases r WHERE r.artist_id = :a "
                        "AND r.scope = :s AND r.id <> :r AND r.status = 'confirmed' "
                        "AND EXISTS (SELECT 1 FROM release_identifiers ri "
                        "WHERE ri.release_id = r.id AND ri.source = 'deezer') ORDER BY r.id"
                    ),
                    {"a": r["artist_id"], "s": r["scope"], "r": rid},
                )
                .mappings()
                .all()
            )
            for a in candidates:
                if cle_album(a["title"]) != cle_album(r["title"]):
                    continue
                if str(a["record_type"] or "").lower() not in TYPES_LONGS:
                    continue
                n = len(pistes & TrackRepository._pistes_de_parution(conn, int(a["id"])))
                if n * 2 >= len(pistes) and n > communes:
                    album, communes = int(a["id"]), n
            plan.append(
                {
                    "release_id": rid,
                    "artist_id": int(r["artist_id"]),
                    "titre": r["title"],
                    "single": {
                        "deezer": deezer[0],
                        "upc": r["upc"],
                        "date": r["release_date"],
                        "spotify_web": [e for s, e in ids if s == "spotify_web"],
                        "apple": [e for s, e in ids if s == "apple_music"],
                    },
                    "pistes_single": pistes_single,
                    # Sans aucune place, l'album Apple vient du code-barres
                    # (`apple_parutions`) : celui du single.
                    "apple_au_single": (apple <= set(pistes_single) if apple else bool(r["upc"])),
                    "album_deezer": album,
                    "pistes": len(pistes),
                    "communes": communes,
                }
            )
        return plan

    def _separer_single_fondu(self, conn, cas: dict[str, Any]) -> None:
        now = datetime.now()
        rid, single = cas["release_id"], cas["single"]
        r = conn.execute(text("SELECT * FROM releases WHERE id = :r"), {"r": rid}).mappings().one()
        sources_du_single = sorted(
            {"deezer", "spotify_web"} | ({"apple_music"} if cas["apple_au_single"] else set())
        )
        cle_du_single = f"deezer:{single['deezer']}"
        if r["identity_key"] == cle_du_single:
            # Forme inverse : la parution est née du single, l'album s'y est
            # greffé (SCH « Le classico organisé », *BULLY*). La parution de
            # l'album prend la clé de sa page Genius, sinon celle d'un album
            # hérité (`legacy:<artiste>:<titre>`, comme e31).
            genius = conn.execute(
                text(
                    "SELECT external_id FROM release_identifiers "
                    "WHERE release_id = :r AND source = 'genius' ORDER BY id LIMIT 1"
                ),
                {"r": rid},
            ).scalar()
            cle_album_seul = (
                f"genius:{genius}"
                if genius
                else f"legacy:{r['artist_id']}:{str(r['title']).strip().lower()}"
            )
            conn.execute(
                text("UPDATE releases SET identity_key = :k WHERE id = :r"),
                {"k": cle_album_seul, "r": rid},
            )
        nouvelle = int(
            conn.execute(
                text(
                    "INSERT INTO releases (artist_id, title, credited_artist_name, release_date, "
                    "record_type, deezer_album_id, scope, status, identity_key, upc, "
                    "apple_checked_at, mb_checked_at, mb_live, created_at, updated_at) VALUES "
                    "(:a, :t, :c, :d, 'single', :dz, :s, 'confirmed', :k, :upc, :ac, :mc, :ml, "
                    ":now, :now)"
                ),
                {
                    "a": r["artist_id"],
                    "t": r["title"],
                    "c": r["credited_artist_name"],
                    "d": r["release_date"],
                    "dz": r["deezer_album_id"],
                    "s": r["scope"],
                    "k": cle_du_single,
                    "upc": r["upc"],
                    "ac": r["apple_checked_at"],
                    "mc": r["mb_checked_at"],
                    "ml": r["mb_live"],
                    "now": now,
                },
            ).lastrowid
        )
        for source in sources_du_single:
            conn.execute(
                text(
                    "UPDATE release_identifiers SET release_id = :n "
                    "WHERE release_id = :r AND source = :s"
                ),
                {"n": nouvelle, "r": rid, "s": source},
            )
        for track_id in cas["pistes_single"]:
            self._rendre_la_piste_au_single(conn, rid, nouvelle, track_id, sources_du_single, now)
        # La parution de l'album perd ce qui venait du single, sa date comprise
        # (la plus ancienne vue : celle du single) ; la discographie la repose.
        conn.execute(
            text(
                "UPDATE releases SET deezer_album_id = NULL, upc = NULL, record_type = NULL, "
                "release_date = NULL, apple_checked_at = NULL, mb_checked_at = NULL, "
                "mb_live = NULL, updated_at = :now WHERE id = :r"
            ),
            {"r": rid, "now": now},
        )
        if cas["album_deezer"] is not None:
            self._absorber_parution(conn, cas["album_deezer"], rid)
        else:
            # La parution du single est née ou a changé de nature (e67).
            regrouper_en_base(conn, r["artist_id"])

    @staticmethod
    def _rendre_la_piste_au_single(
        conn, album: int, single: int, track_id: int, sources: list[str], now
    ) -> None:
        lien = (
            conn.execute(
                text("SELECT * FROM release_tracks WHERE release_id = :r AND track_id = :t"),
                {"r": album, "t": track_id},
            )
            .mappings()
            .one()
        )
        dz = (
            conn.execute(
                text(
                    "SELECT external_track_id, matched_by FROM release_track_sources "
                    "WHERE release_track_id = :l AND source = 'deezer'"
                ),
                {"l": lien["id"]},
            )
            .mappings()
            .first()
        )
        place = lien["position_source"] in sources
        nouveau_lien = conn.execute(
            text(
                "INSERT INTO release_tracks (release_id, track_id, disc_number, track_number, "
                "source, matched_by, external_track_id, position_source, position_brute, "
                "created_at, updated_at) VALUES (:r, :t, :d, :n, 'deezer', :m, :x, :ps, :pb, "
                ":now, :now)"
            ),
            {
                "r": single,
                "t": track_id,
                "d": lien["disc_number"] if place else None,
                "n": lien["track_number"] if place else None,
                "ps": lien["position_source"] if place else None,
                "pb": lien["position_brute"] if place else None,
                "m": dz["matched_by"] if dz else lien["matched_by"],
                "x": dz["external_track_id"] if dz else None,
                "now": now,
            },
        ).lastrowid
        for source in sources:
            conn.execute(
                text(
                    "UPDATE release_track_sources SET release_track_id = :n "
                    "WHERE release_track_id = :l AND source = :s"
                ),
                {"n": nouveau_lien, "l": lien["id"], "s": source},
            )
        if place:
            conn.execute(
                text(
                    "UPDATE release_tracks SET disc_number = NULL, track_number = NULL, "
                    "position_source = NULL, position_brute = NULL, updated_at = :now "
                    "WHERE id = :l"
                ),
                {"l": lien["id"], "now": now},
            )
        reste = conn.execute(
            text("SELECT COUNT(*) FROM release_track_sources WHERE release_track_id = :l"),
            {"l": lien["id"]},
        ).scalar()
        if not reste:  # la piste n'était sur l'album que par le single
            conn.execute(text("DELETE FROM release_tracks WHERE id = :l"), {"l": lien["id"]})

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
            *TrackRepository._forme_de_parution(conn, release_id),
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
                date = completer(la_plus_ancienne(date, connue)) or date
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
            return "removed"
        except SQLAlchemyError as e:
            logger.error(f"Erreur unlink_track_from_release({release_id}, {track_id}): {e}")
            return "missing"

    def upsert_album(
        self,
        artist_id: int,
        title: str,
        streams: int,
        daily_streams: int,
        spotify_album_ids: str = None,
        updated_at=None,
        source: str = "kworb",
        editions_json: str = None,
    ) -> bool:
        """Le total Spotify d'un album, posé sur son PROJET (e68) — celui que
        désignent ses ID d'album Spotify, sinon son titre (`projet_de`). Rend
        False si aucun projet n'est désigné : un total sans disque n'a pas de
        lecteur (la table `albums`, clé : le titre, est retirée en e69).

        `source` dit QUI a calculé le total, et les deux ne mesurent pas la même
        chose : Kworb ne somme que les morceaux DE L'ARTISTE, Spotify **toutes**
        les pistes du disque. D'où la seule règle d'arbitrage : **un total Kworb
        n'écrase jamais un total Spotify** ; les ID d'édition fusionnent
        toujours ; le total de chaque édition (`editions_json`) va sur
        l'édition (`projets_en_base.poser_streams_spotify`)."""
        try:
            with self.engine.begin() as conn:
                projet = projet_de(
                    conn, artist_id, spotify_album_ids=spotify_album_ids, titre=title
                )
                if projet is None:
                    logger.info(f"💿 « {title} » : aucun disque en base, total Spotify non posé")
                    return False
                poser_streams_spotify(
                    conn,
                    projet,
                    streams=streams,
                    daily_streams=daily_streams,
                    spotify_album_ids=spotify_album_ids,
                    updated_at=date_bind(updated_at or datetime.now()),
                    source=source,
                    editions_json=editions_json,
                )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur upsert_album (artist_id={artist_id}, title={title!r}): {e}")
            return False

    RECORD_TYPES = ("album", "ep", "single", "compile")

    def set_album_record_type(
        self,
        artist_id: int,
        title: str,
        record_type: str | None,
        *,
        source: str = "deezer",
        deezer_album_id: int | None = None,
    ) -> bool:
        """Pose la nature du disque (e26), SOURCÉE : `deezer` ou `manual`.

        Depuis e68 la nature vit sur l'ÉDITION (Deezer, par son ID d'album) et
        son verdict sur le PROJET (`projets_en_base`) ; un titre que ne porte
        aucune parution n'a nulle part où la ranger (rend False).

        **Une valeur `manual` n'est jamais écrasée par `deezer`** (même règle
        que Kworb face à Spotify) ; `record_type=None` avec `source="manual"`
        efface la saisie.

        Returns:
            True si quelque chose a été écrit.
        """
        if record_type is not None and record_type not in self.RECORD_TYPES:
            raise ValueError(f"record_type inconnu : {record_type!r}")
        if source not in ("deezer", "manual"):
            raise ValueError(f"source inconnue : {source!r}")
        title = (title or "").strip()
        if not title:
            return False
        try:
            with self.engine.begin() as conn:
                # (e68) Deezer décrit UNE édition : sa nature va sur les
                # parutions de cet ID, et leur projet se recalcule (une nature
                # `manual` du projet ne bouge pas) ; une saisie à la main va au
                # projet que désigne le titre.
                if source == "deezer" and deezer_album_id is not None:
                    return poser_nature_edition(conn, artist_id, deezer_album_id, record_type) > 0
                projet = projet_de(conn, artist_id, deezer_album_id=deezer_album_id, titre=title)
                if projet is None:
                    return False
                if source == "manual":
                    poser_nature_manuelle(conn, projet, record_type)
                    return True
                # Deezer sans ID d'album : la nature au projet du titre, sauf
                # saisie manuelle.
                return bool(
                    conn.execute(
                        text(
                            "UPDATE projets SET nature = :n, nature_source = 'deezer', "
                            "nature_maj = :q WHERE id = :p AND nature_source IS NOT 'manual' "
                            "AND nature IS NOT :n"
                        ),
                        {"n": record_type, "q": datetime.now(), "p": projet},
                    ).rowcount
                )
        except SQLAlchemyError as e:
            logger.error(f"Erreur set_album_record_type({artist_id}, {title!r}): {e}")
            return False

    def get_albums_for_artist(self, artist_id: int) -> list[dict[str, Any]]:
        """Les disques de l'artiste, lus dans les PROJETS (e68) : une ligne par
        TITRE d'édition (titre normalisé distinct) d'un projet qui a au moins
        une fiche, portant la nature et les streams du PROJET, l'ID Deezer de
        cette édition, `projet_id` et `projet_titre`. Les lecteurs qui
        cherchent un disque par son titre (vue Albums, Timeline du studio,
        identité, écarts Deezer, validation) le trouvent sous chacun de ses
        titres ; ceux qui AGISSENT par disque dédoublonnent par `projet_id`.
        Triés par streams Spotify décroissants.

        Le disque d'un autre artiste (apparition) n'y est que s'il porte des
        streams d'album ou une nature saisie. Un projet sans fiche (disque d'un
        homonyme dont les fiches ont été retirées) n'y est pas : l'oracle d'identité Deezer le compterait comme
        connu (WZRD, CFR, The Graduates : 43 lignes `albums`, 2026-11-13)."""
        try:
            # `text()` brut : les TIMESTAMP reviennent en chaînes verbatim
            # (piège E2), comme du temps de la table `albums`.
            with self.engine.connect() as conn:
                rows = (
                    conn.execute(
                        text(
                            "SELECT p.id AS projet_id, p.titre AS projet_titre, r.title, "
                            "r.deezer_album_id, r.release_date, r.id AS release_id, "
                            "p.spotify_streams, p.spotify_daily_streams, "
                            "p.spotify_streams_updated, p.spotify_streams_source, "
                            "p.spotify_album_ids, p.ytm_streams, p.nature, p.nature_source, "
                            "p.nature_maj FROM projets p JOIN releases r ON r.projet_id = p.id "
                            "WHERE p.artist_id = :aid AND EXISTS (SELECT 1 FROM release_tracks rt "
                            "WHERE rt.release_id = r.id) "
                            # Le disque d'un AUTRE (apparition) n'est un album de
                            # l'artiste que s'il porte ses streams d'album, comme
                            # du temps de `albums` (Kworb et YTM seuls y écrivaient).
                            "AND (r.scope = 'own' OR p.spotify_streams IS NOT NULL "
                            "OR p.ytm_streams IS NOT NULL OR p.nature_source = 'manual') "
                            "ORDER BY p.spotify_streams DESC, p.id, r.id = p.edition_reference_id "
                            "DESC, r.deezer_album_id IS NULL, r.id"
                        ),
                        {"aid": artist_id},
                    )
                    .mappings()
                    .all()
                )
                editions_spotify = self._totaux_spotify_par_edition(conn, artist_id)
            vus: set[tuple[int, str]] = set()
            albums_lus = []
            for row in rows:
                cle = (row["projet_id"], normalize_title(row["title"] or ""))
                if cle in vus:
                    continue
                vus.add(cle)
                albums_lus.append(
                    {
                        "title": row["title"],
                        "projet_id": row["projet_id"],
                        "projet_titre": row["projet_titre"],
                        "spotify_streams": row["spotify_streams"],
                        "spotify_daily_streams": row["spotify_daily_streams"],
                        "spotify_streams_updated": row["spotify_streams_updated"],
                        # Kworb ne somme que les morceaux de l'artiste, Spotify
                        # toutes les pistes : un total sans sa provenance ne se
                        # lit pas (2026-09-05).
                        "spotify_streams_source": row["spotify_streams_source"],
                        "spotify_editions_json": editions_spotify.get(row["projet_id"]),
                        # IDs d'édition : la passe Spotify atteint par eux une
                        # réédition que la page artiste ne liste pas.
                        "spotify_album_ids": row["spotify_album_ids"],
                        "ytm_streams": row["ytm_streams"],
                        # Nature du PROJET : `manual`, `deezer` ou `parution`.
                        "record_type": row["nature"],
                        "record_type_source": row["nature_source"],
                        "record_type_updated": row["nature_maj"],
                        "deezer_album_id": row["deezer_album_id"],
                    }
                )
            return albums_lus
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_albums_for_artist (artist_id={artist_id}): {e}")
            return []

    def projets_sans_album_spotify(self, artist_id: int) -> list[dict[str, Any]]:
        """Les projets de l'artiste SANS ID d'album Spotify dont une fiche a un
        ID Spotify principal (2026-11-23) : `projet_id`, `nature`, `titres` (ceux
        de ses éditions), `signatures` ((titre, crédit) de chaque édition, pour
        `participation.signe_son_disque`) et `pistes` (ID Spotify de ses fiches).
        La passe des albums Spotify les rattache à un album par l'une de leurs
        pistes : la page artiste ne cite que ~10 disques par rayon (mesuré : 25
        albums ou EP propres sur 41 jamais cités, donc jamais totalisés)."""
        try:
            with self.engine.connect() as conn:
                rows = (
                    conn.execute(
                        text(
                            "SELECT p.id AS projet_id, p.nature, r.title, "
                            "r.credited_artist_name, t.spotify_id "
                            "FROM projets p JOIN releases r ON r.projet_id = p.id "
                            "JOIN release_tracks rt ON rt.release_id = r.id "
                            "JOIN tracks t ON t.id = rt.track_id "
                            "WHERE p.artist_id = :aid "
                            "AND COALESCE(p.spotify_album_ids, '') = '' "
                            "AND t.spotify_id IS NOT NULL "
                            "ORDER BY p.id, r.id, rt.disc_number, rt.track_number, t.id"
                        ),
                        {"aid": artist_id},
                    )
                    .mappings()
                    .all()
                )
        except SQLAlchemyError as e:
            logger.error(f"Erreur projets_sans_album_spotify (artist_id={artist_id}): {e}")
            return []
        projets: dict[int, dict[str, Any]] = {}
        for row in rows:
            projet = projets.setdefault(
                row["projet_id"],
                {
                    "projet_id": row["projet_id"],
                    "nature": row["nature"],
                    "titres": [],
                    "signatures": [],
                    "pistes": [],
                },
            )
            if row["title"] and row["title"] not in projet["titres"]:
                projet["titres"].append(row["title"])
                projet["signatures"].append((row["title"], row["credited_artist_name"]))
            if row["spotify_id"] not in projet["pistes"]:
                projet["pistes"].append(row["spotify_id"])
        return list(projets.values())

    def get_projets_for_artist(self, artist_id: int) -> list[dict[str, Any]]:
        """Les PROJETS de l'artiste (e67/e68), chacun avec ses éditions — ce que
        lit la Timeline du studio (voie (b), décision utilisateur 2026-11-20 :
        « autant être cohérent partout ») : un disque et sa réédition sont un
        projet à deux éditions, au lieu d'une réédition devinée sur les dates.

        `[{projet_id, titre, scope, nature, nature_source, spotify_streams,
        spotify_streams_source, ytm_streams, edition_reference_id,
        track_ids: [...], editions: [{release_id, titre, date, type,
        track_ids, places}], certifications: [...]}]` (`track_ids` d'une édition dans
        l'ordre du disque — disque, place —, `places` leurs numéros, None
        quand la parution n'en donne pas, ceux du projet dans l'ordre de la
        première édition qui les porte ; `certifications` : e72, les
        certifs d'album du disque au format `album_certifications`), éditions de la plus ancienne à la plus récente, `type` =
        « base » (l'édition de référence), « second_disque » (décidé à la main)
        ou « bonus » ; seuls les projets qui ont au moins une fiche."""
        try:
            with self.engine.connect() as conn:
                projets = {
                    r["id"]: {
                        "projet_id": r["id"],
                        "titre": r["titre"],
                        "scope": None,
                        "nature": r["nature"],
                        "nature_source": r["nature_source"],
                        "spotify_streams": r["spotify_streams"],
                        "spotify_streams_source": r["spotify_streams_source"],
                        "ytm_streams": r["ytm_streams"],
                        "edition_reference_id": r["edition_reference_id"],
                        "track_ids": [],
                        "editions": [],
                    }
                    for r in conn.execute(
                        text(
                            "SELECT id, titre, nature, nature_source, spotify_streams, "
                            "spotify_streams_source, ytm_streams, edition_reference_id "
                            "FROM projets WHERE artist_id = :a ORDER BY id"
                        ),
                        {"a": artist_id},
                    ).mappings()
                }
                editions: dict[int, dict[str, Any]] = {}
                seconds = seconds_disques(conn, artist_id)
                for r in conn.execute(
                    text(
                        "SELECT r.id, r.projet_id, r.title, r.release_date, r.scope, rt.track_id, "
                        "rt.track_number "
                        "FROM releases r JOIN release_tracks rt ON rt.release_id = r.id "
                        "WHERE r.artist_id = :a AND r.projet_id IS NOT NULL "
                        # Les pistes d'une édition dans l'ORDRE DU DISQUE (disque,
                        # place) : le studio n'a pas d'autre tracklist quand les
                        # fiches n'ont pas de numéro (2026-12-09, B.B. Jacques).
                        "ORDER BY r.release_date IS NULL, r.release_date, r.id, "
                        "rt.disc_number IS NULL, rt.disc_number, "
                        "rt.track_number IS NULL, rt.track_number, rt.track_id"
                    ),
                    {"a": artist_id},
                ).mappings():
                    projet = projets.get(r["projet_id"])
                    if projet is None:
                        continue
                    projet["scope"] = r["scope"]
                    ed = editions.get(r["id"])
                    if ed is None:
                        ed = editions[r["id"]] = {
                            "release_id": r["id"],
                            "titre": r["title"],
                            "date": str(r["release_date"])[:10] if r["release_date"] else None,
                            "type": (
                                "base"
                                if r["id"] == projet["edition_reference_id"]
                                else "second_disque" if r["id"] in seconds else "bonus"
                            ),
                            "track_ids": [],
                            "places": [],
                        }
                        projet["editions"].append(ed)
                    ed["track_ids"].append(r["track_id"])
                    ed["places"].append(r["track_number"])
                    if r["track_id"] not in projet["track_ids"]:
                        projet["track_ids"].append(r["track_id"])
                # (e72) Les certifs d'album du disque, au format colonne.
                from src.utils.certifs_projets import certifs_du_projet

                certifs = certifs_du_projet(conn, projets)
                for pid, projet in projets.items():
                    projet["certifications"] = certifs.get(pid, [])
            return [p for p in projets.values() if p["track_ids"]]
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_projets_for_artist({artist_id}): {e}")
            return []

    @staticmethod
    def _totaux_spotify_par_edition(conn, artist_id: int) -> dict[int, str]:
        """`{projet_id: JSON {ID d'album Spotify: total}}` des éditions qui ont le
        leur — la forme de l'ancienne `albums.spotify_editions_json`."""
        par_projet: dict[int, dict[str, int]] = {}
        for pid, ext, total in conn.execute(
            text(
                "SELECT r.projet_id, ri.external_id, r.spotify_streams FROM releases r "
                "JOIN release_identifiers ri ON ri.release_id = r.id AND ri.source = 'spotify_web' "
                "WHERE r.artist_id = :a AND r.projet_id IS NOT NULL "
                "AND r.spotify_streams IS NOT NULL"
            ),
            {"a": artist_id},
        ):
            par_projet.setdefault(pid, {})[ext] = total
        return {pid: json.dumps(d, sort_keys=True) for pid, d in par_projet.items()}

    def record_ytm_compteurs(self, track_id: int, compteurs: dict[str, int]) -> bool:
        """Enregistre les compteurs YouTube Music qu'un run a COMPTÉS sans mesure
        exacte derrière — piste d'album sans videoId (clé `COMPTEUR_SANS_VIDEO…`)
        ou vidéo dont l'API n'a pas rendu de `viewCount` (clé = videoId, compteur
        arrondi d'ytmusicapi). Ce sont des FAITS, lus tels quels : le total
        `ytm_streams` n'est calculé que par `_rematerialiser_fiche`, qui les
        ajoute aux vues des vidéos mesurées (2026-10-20 : le run écrivait son
        total, que le recalcul suivant remplaçait — le dernier écrivain gagnait).

        La lecture la plus récente REMPLACE la précédente (le run relit toute la
        fiche) ; vide, elle retire le fait."""
        try:
            with self._ecrire() as conn:
                self._toucher(conn, track_id)
                if compteurs:
                    self._upsert_observations(
                        conn,
                        track_id,
                        [
                            Observation(
                                self.CHAMP_COMPTEURS_YTM,
                                json.dumps(dict(sorted(compteurs.items()))),
                                "ytmusic",
                                seen_at=datetime.now(),
                            )
                        ],
                    )
                else:
                    conn.execute(
                        text("DELETE FROM observations WHERE track_id = :t AND field = :f"),
                        {"t": track_id, "f": self.CHAMP_COMPTEURS_YTM},
                    )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur record_ytm_compteurs (track_id={track_id}): {e}")
            return False

    CHAMP_COMPTEURS_YTM = CHAMP_COMPTEURS_YTM
    COMPTEUR_SANS_VIDEO = COMPTEUR_SANS_VIDEO

    @classmethod
    def _compteurs_ytm(cls, conn, track_id: int) -> dict[str, int]:
        valeur = conn.execute(
            text("SELECT value FROM observations WHERE track_id = :t AND field = :f"),
            {"t": track_id, "f": cls.CHAMP_COMPTEURS_YTM},
        ).scalar()
        return lire_compteurs_ytm(valeur, track_id)

    def recalculer_vues_ytm(self, track_id: int) -> int | None:
        """Recalcule `ytm_streams` depuis les vidéos de la fiche déjà mesurées et
        ses compteurs sans mesure exacte (`record_ytm_compteurs`), hors les
        vidéos qui ne sont pas le morceau (`utils.vues_comptees`, relues en
        base, verdicts « ✓ Normal » compris) et hors celles qu'une autre fiche du
        même artiste porte (règle du run YTM). Sans rien de comptable, le total
        est VIDÉ — une valeur ancienne y compterait encore la vidéo écartée. Rend
        le nouveau total (ou None).

        Les exclusions ne viennent plus de l'appelant (2026-11-22, chantier A) :
        un ensemble passé à la main donnait un total que le verdict de la
        colonne (`_rematerialiser_fiche`, exclusions relues en base) défaisait
        au prochain recalcul. Par `_ecrire` : la fiche et ses sœurs suivent."""
        try:
            with self._ecrire() as conn:
                self._toucher(conn, track_id)
                return self._recalculer_vues_ytm(conn, track_id)
        except SQLAlchemyError as e:
            logger.error(f"Erreur recalculer_vues_ytm (track_id={track_id}): {e}")
            return None

    def _recalculer_vues_ytm(self, conn, track_id: int) -> int | None:
        """Corps de `recalculer_vues_ytm`, dans la transaction de l'appelant."""
        aid = conn.execute(
            text("SELECT artist_id FROM tracks WHERE id = :t"), {"t": track_id}
        ).scalar()
        # Les vidéos PROPRES à la fiche (aucune autre fiche de l'artiste ne les
        # porte), mesurées ou non.
        propres = dict(
            conn.execute(
                text("""
            SELECT v.video_id, v.views FROM track_videos v
            WHERE v.track_id = :t AND NOT EXISTS (
                SELECT 1 FROM track_videos o JOIN tracks t ON t.id = o.track_id
                WHERE o.video_id = v.video_id AND o.track_id != :t
                  AND t.artist_id = :aid
            )"""),
                {"t": track_id, "aid": aid},
            ).all()
        )
        exclues = self._videos_exclues(conn, track_id, aid)
        total = total_ytm(propres, self._compteurs_ytm(conn, track_id), exclues)
        if total is not None:
            # La date du RELEVÉ, pas celle du calcul : un recalcul ne relit rien.
            # À l'heure du calcul, un simple alignement des sœurs datait du jour
            # 11 240 fiches relevées des jours plus tôt (2026-12-21).
            releve = self._date_du_releve_ytm(conn, track_id, propres, exclues) or datetime.now()
            conn.execute(
                update(tracks)
                .where(tracks.c.id == track_id)
                .values(ytm_streams=total, ytm_streams_updated=releve)
            )
            self._upsert_observations(
                conn,
                track_id,
                [Observation("ytm_streams", total, "ytmusic", seen_at=releve)],
            )
            return total
        # Sans total, pas de date de relevé (686 fiches la gardaient, 2026-12-23).
        conn.execute(
            update(tracks)
            .where(tracks.c.id == track_id)
            .values(ytm_streams=None, ytm_streams_updated=None)
        )
        conn.execute(
            text("DELETE FROM observations WHERE track_id = :t AND field = 'ytm_streams'"),
            {"t": track_id},
        )
        return None

    def _date_du_releve_ytm(self, conn, track_id: int, propres, exclues) -> datetime | None:
        """La lecture la plus récente parmi les faits du total : vues des vidéos
        comptées et compteurs du run (`record_ytm_compteurs`). None : aucune
        n'est datée."""
        dates = [
            quand
            for vid, quand in conn.execute(
                text("SELECT video_id, views_updated FROM track_videos WHERE track_id = :t"),
                {"t": track_id},
            )
            if propres.get(vid) is not None and vid not in exclues
        ]
        dates.append(
            conn.execute(
                text("SELECT seen_at FROM observations WHERE track_id = :t AND field = :f"),
                {"t": track_id, "f": self.CHAMP_COMPTEURS_YTM},
            ).scalar()
        )
        return max((datetime.fromisoformat(str(d)) for d in dates if d), default=None)

    def update_track_video_views(
        self, track_id: int, views: int | None, kind: str | None = None
    ) -> bool:
        """Met à jour les vues de LA vidéo YouTube d'un morceau + sa catégorie.

        SÉPARÉ de `update_track_ytm_streams` (qui somme audio+clip) : c'est la
        réponse au « différencier un clip d'un morceau classique ». Écriture en
        `text()` non typé + `CURRENT_TIMESTAMP` (pas de bind date typé →
        contourne le piège TIMESTAMP double-face). `kind` en COALESCE : un appel
        sans catégorie ne l'efface pas ; « unknown » (le classement n'a rien
        reconnu) ne remplace pas une nature connue — ce n'est pas un constat.
        Les sœurs suivent en fin de transaction (`aligner_lien_youtube_des_soeurs`).

        Ces colonnes décrivent la vidéo du LIEN `youtube_url` : sans lien, rien
        n'est écrit. Une nature posée sur une ligne sans lien échappait à
        l'alignement des sœurs, qui ne regarde que les lignes à lien (propriété
        hypothesis, 2026-10-30 : « audio » chez Swing, « clip » chez Isha).
        """
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
                conn.execute(
                    text(
                        "UPDATE tracks SET youtube_video_views = :views, "
                        "youtube_video_kind = CASE WHEN :kind IS NULL OR (:kind = 'unknown' "
                        "AND COALESCE(youtube_video_kind, '') NOT IN ('', 'unknown')) "
                        "THEN youtube_video_kind ELSE :kind END, "
                        "youtube_video_views_updated = CURRENT_TIMESTAMP, "
                        "updated_at = :now WHERE id = :tid "
                        "AND youtube_url IS NOT NULL AND youtube_url != ''"
                    ),
                    {"views": views, "kind": kind, "now": datetime.now(), "tid": track_id},
                )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur update_track_video_views (track_id={track_id}): {e}")
            return False

    def update_track_youtube_url(self, track_id: int, url: str, source: str) -> bool:
        """Persiste le lien YouTube d'un morceau + sa provenance.

        Priorité des sources : 'manual' (choix utilisateur) ≥ 'genius_media' >
        'search_auto'. Un lien 'manual' ou 'genius_media' écrase n'importe quoi ;
        un 'search_auto' ne remplace JAMAIS un 'genius_media' ni un 'manual'.
        """
        protected = ("manual", "genius_media")
        if extract_video_id(url) in self._videos_refusees(track_id):
            logger.info(f"🚫 Lien YouTube {url} refusé pour le morceau #{track_id} — ignoré")
            return False
        try:
            stmt = (
                update(tracks)
                .where(
                    tracks.c.id == track_id,
                    or_(
                        literal(source).in_(protected),
                        tracks.c.youtube_url.is_(None),
                        tracks.c.youtube_url == "",
                        func.coalesce(tracks.c.youtube_url_source, "").notin_(protected),
                    ),
                )
                .values(youtube_url=url, youtube_url_source=source, updated_at=datetime.now())
            )
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
                conn.execute(stmt)
                # Un ✔️ vaut pour l'ENREGISTREMENT : la sœur qui a déjà un lien
                # ne le recevrait jamais par le comblement (2026-10-26).
                aligner_lien_youtube_des_soeurs(conn, track_id, page_relue=source == "genius_media")
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur update_track_youtube_url (track_id={track_id}): {e}")
            return False

    def renommer_album(self, artist_id: int, ancien: str, nouveau: str) -> tuple[int, int]:
        """Renomme un disque partout où son TITRE est stocké, pour un artiste.

        Deux magasins portent ce titre en clair — `tracks.album` (l'album
        REPÈRE) et `releases.title` (le catalogue des parutions) — et les
        laisser diverger ferait deux disques là où il y en a un (le titre du
        projet suit son édition de référence au prochain regroupement). Rend (morceaux, parutions) touchés.

        `album_override` n'est PAS posé : ce n'est pas une saisie humaine mais
        le nettoyage d'une convention de Genius, et le marquer en manuel
        empêcherait toute correction ultérieure par la source.

        Par `_ecrire` (2026-10-29) : l'album entre dans le total YTM (score de
        la recherche, `_videos_exclues`) — les morceaux du disque (quelques
        dizaines au plus) sont recalculés.
        """
        if not ancien or not nouveau or ancien == nouveau:
            return 0, 0
        try:
            with self._ecrire() as conn:
                self._toucher(
                    conn,
                    *(
                        r[0]
                        for r in conn.execute(
                            text(
                                "SELECT id FROM tracks WHERE artist_id = :aid AND album = :ancien"
                            ),
                            {"aid": artist_id, "ancien": ancien},
                        )
                    ),
                )
                morceaux = conn.execute(
                    text(
                        "UPDATE tracks SET album = :nouveau, updated_at = :now "
                        "WHERE artist_id = :aid AND album = :ancien"
                    ),
                    {"nouveau": nouveau, "ancien": ancien, "aid": artist_id, "now": datetime.now()},
                ).rowcount
                parutions = conn.execute(
                    text(
                        "UPDATE releases SET title = :nouveau, updated_at = :now "
                        "WHERE artist_id = :aid AND title = :ancien"
                    ),
                    {"nouveau": nouveau, "ancien": ancien, "aid": artist_id, "now": datetime.now()},
                ).rowcount
            logger.info(f"💿 Album renommé : {ancien!r} → {nouveau!r} ({morceaux} morceau(x))")
            return int(morceaux or 0), int(parutions or 0)
        except SQLAlchemyError as e:
            logger.error(f"Erreur renommer_album({ancien!r} → {nouveau!r}): {e}")
            return 0, 0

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

    def clear_track_youtube_link(self, track_id: int) -> bool:
        """Efface le lien YouTube et sa provenance (repasse en recherche live),
        chez les lignes sœurs aussi quand elles portent la MÊME vidéo : laissé
        chez l'une, `_aligner_lien_youtube` le rendait à la synchronisation
        suivante (« Ghost Town », « Sky High », retirés par la règle
        `video_partagee` le 2026-10-29 chez une seule ligne)."""
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
                lien = conn.execute(
                    text("SELECT youtube_url FROM tracks WHERE id = :t"), {"t": track_id}
                ).scalar()
                video = extract_video_id(lien) if lien else None

                def vider(tid: int) -> None:
                    if tid != track_id:
                        sien = conn.execute(
                            text("SELECT youtube_url FROM tracks WHERE id = :t"), {"t": tid}
                        ).scalar()
                        if not video or not sien or extract_video_id(sien) != video:
                            return
                    conn.execute(
                        update(tracks).where(tracks.c.id == tid)
                        # La nature et les vues décrivaient la vidéo du lien :
                        # elles partent avec lui (sans lien, l'alignement des
                        # sœurs ne les voit plus).
                        .values(
                            youtube_url=None,
                            youtube_url_source=None,
                            youtube_video_kind=None,
                            youtube_video_views=None,
                            youtube_video_views_updated=None,
                            updated_at=datetime.now(),
                        )
                    )

                vider(track_id)
                effacer_chez_les_soeurs(conn, track_id, vider)
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur clear_track_youtube_link (track_id={track_id}): {e}")
            return False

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

    # ──────────────────────────────────────────────────────────────────────────
    # Vidéos YouTube d'un morceau (table `track_videos`, e20)
    # ──────────────────────────────────────────────────────────────────────────

    def recalculer_streams(self, track_id: int) -> bool:
        """Recalcule la fiche et ses sœurs (`_ecrire` + `_toucher`) après un
        refus de compteur posé ou levé (règle 2a) : rien d'autre ne bouge, seul
        le verdict des streams change."""
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur recalculer_streams({track_id}): {e}")
            return False

    def _compteur_partage(self, conn, track_id: int) -> bool:
        """L'ID Spotify PRINCIPAL de la fiche a son compteur refusé ici
        (`corrections_fiches.compteurs_refuses`) : il compte sur une autre fiche."""
        from types import SimpleNamespace

        r = conn.execute(
            text(
                "SELECT t.title, t.album, t.genius_id, a.name, t.spotify_id FROM tracks t "
                "LEFT JOIN artists a ON a.id = t.artist_id WHERE t.id = :id"
            ),
            {"id": track_id},
        ).first()
        if r is None or not r[3] or not r[4]:
            return False
        fiche = SimpleNamespace(
            title=r[0], album=r[1], genius_id=r[2], artist=SimpleNamespace(name=r[3])
        )
        return r[4] in compteurs_refuses(fiche)

    def _videos_refusees(self, track_id: int) -> set[str]:
        """Les vidéos que l'utilisateur a rejetées pour cette fiche (`fiches.json`)."""
        from types import SimpleNamespace

        try:
            with self.engine.connect() as conn:
                r = conn.execute(
                    text(
                        "SELECT t.title, t.album, t.genius_id, a.name FROM tracks t "
                        "LEFT JOIN artists a ON a.id = t.artist_id WHERE t.id = :id"
                    ),
                    {"id": track_id},
                ).first()
        except SQLAlchemyError as e:
            # Base indisponible : l'écriture qui suit échouera et rendra son
            # propre repli — ce filtre ne doit pas lever à sa place.
            logger.warning(f"Refus de vidéos illisibles (track_id={track_id}): {e}")
            return set()
        if r is None or not r[3]:
            return set()
        fiche = SimpleNamespace(
            title=r[0], album=r[1], genius_id=r[2], artist=SimpleNamespace(name=r[3])
        )
        return videos_refusees(fiche)

    def retirer_lrc(self, track_id: int, lrc: str, retirees: list | None = None) -> int:
        """Retire UN LRC jugé faux (panneau « À trancher »), sœurs comprises :
        ses observations `lyrics_synced` (toute source qui l'a servi) puis la
        colonne, ré-arbitrée depuis ce qui reste — même arbitrage que
        `reverifier_lrc`. Rend le nombre d'observations retirées.

        `retirees` reçoit les lignes supprimées (`track_id`, `source`, `value`,
        `confidence`, `seen_at`) : c'est ce qui rend une correction AUTOMATIQUE
        rétablissable (`restaurer_observations`)."""
        from src.enrichment.reconcile import _reconcile_lyrics_synced
        from src.utils.concordance_paroles import paroles_de_reference

        total = [0]
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)

                def retirer(tid: int) -> None:
                    ligne = conn.execute(
                        text(
                            "SELECT lyrics, lyrics_source, duration, lyrics_synced "
                            "FROM tracks WHERE id = :id"
                        ),
                        {"id": tid},
                    ).first()
                    if ligne is None:
                        return
                    texte, source_texte, duree, colonne = ligne
                    obs = conn.execute(
                        text(
                            "SELECT id, source, value, confidence, seen_at FROM observations "
                            "WHERE track_id = :id AND field = 'lyrics_synced'"
                        ),
                        {"id": tid},
                    ).all()
                    visees = [o.id for o in obs if o.value == lrc]
                    for o in obs:
                        if o.id in visees:
                            conn.execute(
                                text("DELETE FROM observations WHERE id = :i"), {"i": o.id}
                            )
                            if retirees is not None:
                                retirees.append(
                                    {
                                        "track_id": tid,
                                        "field": "lyrics_synced",
                                        "source": o.source,
                                        "value": o.value,
                                        "confidence": o.confidence,
                                        "seen_at": str(o.seen_at) if o.seen_at else None,
                                    }
                                )
                    total[0] += len(visees)
                    if colonne != lrc and not visees:
                        return
                    restantes = [
                        Observation("lyrics_synced", o.value, o.source)
                        for o in obs
                        if o.id not in visees
                    ]
                    res = _reconcile_lyrics_synced(
                        restantes, _clean_duration(duree), paroles_de_reference(texte, source_texte)
                    )
                    valeur, source, conf = (
                        (res.value, res.source, res.confidence) if res else (None, None, None)
                    )
                    conn.execute(
                        text(
                            "UPDATE tracks SET lyrics_synced = :v, lyrics_synced_source = :s, "
                            "lyrics_synced_confidence = :c, updated_at = :now WHERE id = :id"
                        ),
                        {
                            "v": valeur,
                            "s": source,
                            "c": int(conf) if conf is not None else None,
                            "now": datetime.now(),
                            "id": tid,
                        },
                    )

                retirer(track_id)
                effacer_chez_les_soeurs(conn, track_id, retirer)
            return total[0]
        except SQLAlchemyError as e:
            logger.error(f"Erreur retirer_lrc({track_id}): {e}")
            return 0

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

    def record_track_videos(self, track_id: int, videos) -> int:
        """Enregistre ce qu'UNE passe a vu des vidéos d'un morceau. Écrivain DÉDIÉ.

        `save_track` n'écrit JAMAIS cette table — même raison que pour
        `certifications` et `relationships` (2026-09-06) : une façade appelée par
        treize flux dont douze ignorent la donnée ne peut pas l'écrire sans
        rendre tout retrait impossible.

        **Additif par construction**, à la manière des observations : aucun
        producteur ne connaît la liste COMPLÈTE des vidéos d'un morceau — le
        catalogue Genius en donne une, le canal YTM une autre, la recherche une
        troisième. Une écriture « autoritative » qui remplacerait tout ferait
        perdre à chaque passe ce que les autres ont trouvé. Le retrait est donc
        un geste EXPLICITE (`forget_track_video`), jamais un effet de bord.

        Un champ à None laisse la valeur en place : la passe des vues ne connaît
        pas la provenance du lien, celle des streams ne connaît pas les vues.
        `views_updated` n'est daté que quand des vues sont réellement écrites —
        sinon une passe de streams daterait d'aujourd'hui des vues qu'elle n'a
        pas relevées. La provenance suit `source_lien_retenue`, la même règle que
        la colonne `tracks.youtube_url`.

        Returns:
            Nombre de vidéos écrites (insérées ou mises à jour).
        """
        videos = [v for v in (videos or []) if v and v.video_id]
        if videos:
            # Une vidéo rejetée À LA MAIN ne revient par aucun producteur.
            refusees = self._videos_refusees(track_id)
            videos = [v for v in videos if v.video_id not in refusees]
        if not videos:
            return 0
        now = datetime.now()
        ecrites = 0
        try:
            # Chantier A : le total `ytm_streams` (et celui des sœurs) suit les
            # vues écrites, en fin de transaction — sans quoi la colonne gardait
            # la somme du relevé précédent (invariant `colonne_verdict`).
            with self._ecrire() as conn:
                # La fiche, et les autres fiches de l'artiste qui portent ces
                # vidéos : une vidéo partagée n'est comptée par AUCUNE.
                self._toucher(
                    conn,
                    track_id,
                    *self._porteurs_des_videos(conn, track_id, [v.video_id for v in videos]),
                )
                existantes = {
                    r["video_id"]: r
                    for r in conn.execute(
                        text(
                            "SELECT video_id, url, kind, source, views, title, duration, "
                            "channel, channel_id FROM track_videos WHERE track_id = :tid"
                        ),
                        {"tid": track_id},
                    )
                    .mappings()
                    .all()
                }
                for video in videos:
                    ancienne = existantes.get(video.video_id)
                    if ancienne is None:
                        conn.execute(
                            text(
                                "INSERT INTO track_videos (track_id, video_id, url, kind, "
                                "source, views, views_updated, created_at, title, recherche, "
                                "duration, channel, channel_id) "
                                "VALUES (:tid, :vid, :url, :kind, :source, :views, :vu, :now, "
                                ":title, :recherche, :duration, :channel, :channel_id)"
                            ),
                            {
                                "tid": track_id,
                                "vid": video.video_id,
                                "url": video.url,
                                "kind": video.kind,
                                "source": video.source,
                                "views": video.views,
                                "vu": now if video.views is not None else None,
                                "now": now,
                                "title": video.title,
                                "recherche": _recherche_en_json(video.recherche),
                                "duration": _duree_video(video.duration),
                                "channel": video.channel or None,
                                "channel_id": video.channel_id or None,
                            },
                        )
                    else:
                        conn.execute(
                            text(
                                "UPDATE track_videos SET url = :url, kind = :kind, "
                                "source = :source, views = :views, title = :title, "
                                "views_updated = COALESCE(:vu, views_updated), "
                                "recherche = COALESCE(:recherche, recherche), "
                                "duration = :duration, "
                                "channel = COALESCE(:channel, channel), "
                                "channel_id = COALESCE(:channel_id, channel_id) "
                                "WHERE track_id = :tid AND video_id = :vid"
                            ),
                            {
                                "tid": track_id,
                                "vid": video.video_id,
                                "url": video.url or ancienne["url"],
                                "kind": video.kind or ancienne["kind"],
                                "title": video.title or ancienne["title"],
                                "source": source_lien_retenue(ancienne["source"], video.source),
                                "views": (
                                    video.views if video.views is not None else ancienne["views"]
                                ),
                                "vu": now if video.views is not None else None,
                                "recherche": _recherche_en_json(video.recherche),
                                # La vidéo est la même : une durée lue remplace
                                # l'ancienne, une absence ne vide jamais.
                                "duration": _duree_video(video.duration) or ancienne["duration"],
                                # De même pour la chaîne (e63).
                                "channel": video.channel or None,
                                "channel_id": video.channel_id or None,
                            },
                        )
                    ecrites += 1
            return ecrites
        except SQLAlchemyError as e:
            logger.error(f"Erreur record_track_videos (track_id={track_id}): {e}")
            return 0

    def poser_recherches_videos(self, faits) -> int:
        """Remplit `track_videos.recherche` (e60) des vidéos `search_auto` posées
        AVANT qu'on garde ce que la recherche avait vu. `faits` : `(track_id,
        video_id, {"titre", "artistes", "album"})`. Ne remplace jamais une
        valeur en place ; les totaux YTM concernés suivent en fin de
        transaction (le verdict des vues comptées les rejuge). Rend le nombre
        de vidéos remplies."""
        faits = [(t, v, _recherche_en_json(r)) for t, v, r in faits or []]
        faits = [(t, v, r) for t, v, r in faits if r]
        if not faits:
            return 0
        remplies = 0
        try:
            with self._ecrire() as conn:
                for track_id, video_id, recherche in faits:
                    n = conn.execute(
                        text(
                            "UPDATE track_videos SET recherche = :r WHERE track_id = :t "
                            "AND video_id = :v AND source = 'search_auto' AND recherche IS NULL"
                        ),
                        {"r": recherche, "t": track_id, "v": video_id},
                    ).rowcount
                    if n:
                        self._toucher(conn, track_id)
                        remplies += n
            return remplies
        except SQLAlchemyError as e:
            logger.error(f"Erreur poser_recherches_videos : {e}")
            return 0

    #: Sources d'une durée tirée des vidéos (`duree_youtube`).
    _SOURCES_DUREE_VIDEO = ("youtube", "youtube_video", "youtube_officiel")

    def _retirer_durees_video(self, conn, track_id: int, sauf: str | None = None) -> int:
        """Ôte les durées tirées des vidéos (hors la source `sauf`). Plus aucune
        durée observée : le ré-arbitrage du commit ne touche pas une colonne
        sans observation (celles d'avant les observations), qui gardait donc la
        durée de la vidéo rejetée (« DJ Aktive Mix », 18 s d'un skit,
        2026-10-27). Le retrait ôte la provenance : la colonne suit."""
        self._toucher(conn, track_id)

        # Lignes sœurs comprises : laissée chez l'une, la durée reviendrait par
        # l'union de fin de transaction.
        def retirer(tid: int) -> int:
            retirees = 0
            for source in self._SOURCES_DUREE_VIDEO:
                if source == sauf:
                    continue
                retirees += conn.execute(
                    text(
                        "DELETE FROM observations WHERE track_id = :tid "
                        "AND field = 'duration' AND source = :s"
                    ),
                    {"tid": tid, "s": source},
                ).rowcount
            if (
                retirees
                and not conn.execute(
                    text("SELECT 1 FROM observations WHERE track_id = :tid AND field = 'duration'"),
                    {"tid": tid},
                ).first()
            ):
                conn.execute(
                    text("UPDATE tracks SET duration = NULL WHERE id = :tid"), {"tid": tid}
                )
            return retirees

        retirees = retirer(track_id)
        effacer_chez_les_soeurs(conn, track_id, retirer)
        return retirees

    def retirer_durees_video(self, track_id: int, sauf: str | None = None) -> int:
        """Le run YTM a relu TOUTES les vidéos de la fiche et n'en tire plus la
        durée qu'il avait déclarée (vidéo devenue partagée, refusée par le
        score, chaîne qui n'est pas un « - Topic »…) : l'observation part, sauf
        celle de la source `sauf` qu'il vient de déclarer. Laissée là, elle
        gardait la colonne — « La balade des indépendants (Remix) » 257 s d'une
        vidéo de FLYNTMC contre 399 s Spotify (2026-10-27). Rend le nombre
        d'observations retirées."""
        try:
            with self._ecrire() as conn:
                return self._retirer_durees_video(conn, track_id, sauf)
        except SQLAlchemyError as e:
            logger.error(f"Erreur retirer_durees_video({track_id}) : {e}")
            return 0

    def poser_durees_audio_lrc(self, faits) -> int:
        """Pose `lrc_duree_audio` (`lrc_garde.CHAMP_DUREE_AUDIO`) des LRC lus
        AVANT qu'on la garde (2026-10-27). `faits` : `(track_id, source, lrc,
        seen_at, duree)` — `lrc` et `seen_at` sont ceux de l'observation
        `lyrics_synced` de cette source, que la durée accompagne. Rien n'est
        posé si cette observation a changé depuis (la source a relu : la durée
        dirait l'audio d'un autre LRC) ou si une durée de la même lecture existe
        déjà. Le verdict LRC des fiches suit en fin de transaction. Rend le
        nombre posé."""
        from src.utils.lrc_garde import CHAMP_DUREE_AUDIO

        posees = 0
        try:
            with self._ecrire() as conn:
                for track_id, source, lrc, seen_at, duree in faits or []:
                    if not duree or duree <= 0:
                        continue
                    lue = conn.execute(
                        text(
                            "SELECT value, seen_at FROM observations WHERE track_id = :t "
                            "AND field = 'lyrics_synced' AND source = :s"
                        ),
                        {"t": track_id, "s": source},
                    ).first()
                    if lue is None or lue[0] != lrc or str(lue[1]) != str(seen_at):
                        continue
                    deja = conn.execute(
                        text(
                            "SELECT 1 FROM observations WHERE track_id = :t AND field = :f "
                            "AND source = :s AND seen_at = :vu"
                        ),
                        {"t": track_id, "f": CHAMP_DUREE_AUDIO, "s": source, "vu": lue[1]},
                    ).first()
                    if deja:
                        continue
                    self._upsert_observations(
                        conn,
                        track_id,
                        [Observation(CHAMP_DUREE_AUDIO, int(round(duree)), source, seen_at=lue[1])],
                    )
                    posees += 1
            return posees
        except SQLAlchemyError as e:
            logger.error(f"Erreur poser_durees_audio_lrc : {e}")
            return 0

    def forget_track_video(self, track_id: int, video_id: str) -> bool:
        """Retire UNE vidéo d'un morceau (rejet d'un lien automatique erroné).

        Pendant explicite de l'additivité de `record_track_videos` : c'est le
        seul chemin par lequel une vidéo quitte la table.

        La vidéo quitte aussi les lignes SŒURS (même page Genius chez un autre
        artiste) : laissée là, l'union des sœurs la rendait à la fiche au
        prochain `save_track` — un rejet ✖️ qui ne tenait pas (invariant d'audit
        `refus_vivant`, 2026-10-12).
        """
        try:
            # Chantier A : son total, celui des sœurs, et celui des autres
            # fiches de chaque artiste qui la portaient (elle cesse d'être
            # partagée) suivent, en fin de transaction.
            with self._ecrire() as conn:
                supprimees = [0]

                def oublier(tid):
                    self._toucher(conn, tid, *self._porteurs_des_videos(conn, tid, [video_id]))
                    n = conn.execute(
                        text("DELETE FROM track_videos WHERE track_id = :tid AND video_id = :vid"),
                        {"tid": tid, "vid": video_id},
                    ).rowcount
                    supprimees[0] += n
                    if n:
                        # La durée tirée des vidéos ne dit pas de QUELLE vidéo
                        # elle vient (cause n°4 de l'audit) : elle part avec le
                        # rejet, la colonne est ré-arbitrée au commit, et le run
                        # YTM suivant la redéclare si les vidéos restantes la
                        # justifient (Kid Cudi « Whatever U Want (Remix) », 2026-10-13).
                        self._retirer_durees_video(conn, tid)

                oublier(track_id)
                effacer_chez_les_soeurs(conn, track_id, oublier)
            return supprimees[0] > 0
        except SQLAlchemyError as e:
            logger.error(f"Erreur forget_track_video({track_id}, {video_id!r}): {e}")
            return False

    # ──────────────────────────────────────────────────────────────────────────
    # Éditions de diffusion d'un morceau (table `track_editions`, e37)
    # ──────────────────────────────────────────────────────────────────────────

    _COLONNES_EDITION = (
        "title",
        "source",
        "duration",
        "spotify_id",
        "deezer_id",
        "isrc",
        "genius_id",
    )

    def titres_des_fiches(self, artist_id: int) -> list[tuple[int, str]]:
        """`[(id, titre)]` des fiches de l'artiste (gate d'identité Spotify)."""
        with self.engine.connect() as conn:
            return [
                (i, t)
                for i, t in conn.execute(
                    text("SELECT id, title FROM tracks WHERE artist_id = :a"), {"a": artist_id}
                )
            ]

    def albums_deezer_live(self) -> set[int]:
        """Les albums Deezer dont la parution est LIVE selon MusicBrainz
        (`releases.mb_live`, e64), tous artistes."""
        with self.engine.connect() as conn:
            lignes = conn.execute(
                text(
                    "SELECT r.deezer_album_id FROM releases r WHERE r.mb_live = 1 "
                    "AND r.deezer_album_id IS NOT NULL "
                    "UNION SELECT CAST(i.external_id AS INTEGER) FROM release_identifiers i "
                    "JOIN releases r ON r.id = i.release_id "
                    "WHERE r.mb_live = 1 AND i.source = 'deezer'"
                )
            ).scalars()
            return {int(x) for x in lignes if x is not None}

    def marquer_parutions_live(self, lives: dict[int, bool]) -> int:
        """Pose `releases.mb_live` (e64) `{release_id: live}` — ce que
        MusicBrainz dit du release-group, relu dans le brut
        (`scripts/marquer_parutions_live.py`). Ne date rien (`mb_checked_at`
        reste la recherche de l'album Spotify). Rend le nombre de lignes changées."""
        n = 0
        with self.engine.begin() as conn:
            for release_id, live in lives.items():
                n += conn.execute(
                    text(
                        "UPDATE releases SET mb_live = :l WHERE id = :r "
                        "AND (mb_live IS NULL OR mb_live != :l)"
                    ),
                    {"l": bool(live), "r": release_id},
                ).rowcount
        return n

    def corriger_dates_de_parutions(self, dates: dict[int, str]) -> int:
        """Remplace `releases.release_date` `{release_id: date}` — la seule voie
        qui RAJEUNIT une parution (`_complete_release` garde la plus ancienne date
        vue). Le juge est `utils.dates_parutions.date_juste`. Rend le nombre de
        lignes changées."""
        n = 0
        with self.engine.begin() as conn:
            for release_id, date in dates.items():
                n += conn.execute(
                    text("UPDATE releases SET release_date = :d, updated_at = :now WHERE id = :r"),
                    {"d": date, "now": datetime.now(), "r": release_id},
                ).rowcount
        return n

    def parutions_pour_live(self) -> list[dict]:
        """Les parutions et ce qui désigne leur code-barres : `[{id, upc,
        deezer_album_ids, mb_live}]` (`utils.parutions_live`)."""
        with self.engine.connect() as conn:
            lignes = conn.execute(
                text("SELECT id, upc, deezer_album_id, mb_live FROM releases ORDER BY id")
            ).mappings()
            parutions = {
                r["id"]: {
                    "id": r["id"],
                    "upc": r["upc"],
                    "deezer_album_ids": (
                        {int(r["deezer_album_id"])} if r["deezer_album_id"] else set()
                    ),
                    "mb_live": r["mb_live"],
                }
                for r in lignes
            }
            for rid, ext in conn.execute(
                text(
                    "SELECT release_id, external_id FROM release_identifiers WHERE source = 'deezer'"
                )
            ):
                if rid in parutions and str(ext).isdigit():
                    parutions[rid]["deezer_album_ids"].add(int(ext))
        return list(parutions.values())

    def parution_live(self, release_id: int) -> bool:
        """La parution est-elle un album live selon MusicBrainz (e64) ?"""
        with self.engine.connect() as conn:
            return bool(
                conn.execute(
                    text("SELECT mb_live FROM releases WHERE id = :r"), {"r": release_id}
                ).scalar()
            )

    def ids_spotify_du_disque(self, artist_id: int, album: str) -> list[str]:
        """IDs Spotify (principaux) des fiches de l'artiste rangées sur ce disque,
        hors titres GÉNÉRIQUES — eux-mêmes à prouver (gate d'identité Spotify,
        preuve par la pochette). Comparaison par `cle_album`."""
        cle = cle_album(album)
        with self.engine.connect() as conn:
            lignes = conn.execute(
                text(
                    "SELECT title, album, spotify_id FROM tracks WHERE artist_id = :a "
                    "AND spotify_id IS NOT NULL AND spotify_id != '' AND album IS NOT NULL "
                    "ORDER BY id"
                ),
                {"a": artist_id},
            ).all()
        return [
            sid
            for titre, disque, sid in lignes
            if cle_album(disque) == cle and not titre_generique(titre or "")
        ]

    def durees_observees_des_fiches(self, ids) -> dict[int, dict[str, float]]:
        """`{id: {source: durée}}` observées des fiches `ids` (garde « titre +
        année nue », `titre_annee` : la durée indépendante d'une jumelle)."""
        ids = [int(i) for i in ids if i is not None]
        if not ids:
            return {}
        marques = ", ".join(f":t{n}" for n in range(len(ids)))
        durees: dict[int, dict[str, float]] = {}
        with self.engine.connect() as conn:
            for tid, source, valeur in conn.execute(
                text(
                    "SELECT track_id, source, value FROM observations "
                    f"WHERE field = 'duration' AND track_id IN ({marques})"
                ),
                {f"t{n}": tid for n, tid in enumerate(ids)},
            ):
                try:
                    durees.setdefault(tid, {})[source] = float(valeur)
                except (TypeError, ValueError):
                    continue
        return durees

    def titres_des_fiches_propres(self, artist_id: int) -> list[tuple[int, str]]:
        """`[(id, titre)]` des fiches PROPRES de l'artiste — ni ligne d'invité,
        ni rôle secondaire (gate d'identité Spotify, `sienne_homonyme`)."""
        with self.engine.connect() as conn:
            return [
                (i, t)
                for i, t in conn.execute(
                    text(
                        "SELECT id, title FROM tracks WHERE artist_id = :a "
                        "AND COALESCE(is_featuring, 0) = 0 AND secondary_role IS NULL"
                    ),
                    {"a": artist_id},
                )
            ]

    def record_track_edition(self, track_id: int, label: str, **champs) -> bool:
        """Enregistre une édition de diffusion (« Radio Edit ») du morceau.

        ADDITIF, comme `record_track_videos` : une ligne par (morceau, libellé) ;
        une seconde source COMPLÈTE ce que la première n'avait pas (Kworb donne
        l'ID Spotify, Deezer la durée et l'ISRC), jamais ne remplace.

        Par `_ecrire` (2026-10-29) : la durée d'une édition entre dans le
        verdict de la durée (`_durees_editions`), et l'édition rejoint les
        lignes sœurs en fin de transaction (`unir_editions`)."""
        valeurs = {k: v for k, v in champs.items() if k in self._COLONNES_EDITION and v is not None}
        try:
            with self._ecrire() as conn:
                self._toucher(conn, track_id)
                ligne = (
                    conn.execute(
                        text("SELECT * FROM track_editions WHERE track_id = :t AND label = :l"),
                        {"t": track_id, "l": label},
                    )
                    .mappings()
                    .first()
                )
                if ligne is None:
                    cols = ", ".join(["track_id", "label", "created_at", *valeurs])
                    params = ", ".join([":track_id", ":label", ":now", *(f":{k}" for k in valeurs)])
                    conn.execute(
                        text(f"INSERT INTO track_editions ({cols}) VALUES ({params})"),
                        {"track_id": track_id, "label": label, "now": datetime.now(), **valeurs},
                    )
                    return True
                manquants = {k: v for k, v in valeurs.items() if ligne[k] in (None, "")}
                if manquants:
                    sets = ", ".join(f"{k} = :{k}" for k in manquants)
                    conn.execute(
                        text(f"UPDATE track_editions SET {sets} WHERE id = :id"),
                        {"id": ligne["id"], **manquants},
                    )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur record_track_edition({track_id}, {label}): {e}")
            return False

    def deplacer_edition(self, de_track_id: int, label: str, vers_track_id: int) -> bool:
        """Rend une édition notée sur la mauvaise fiche à celle dont elle est
        l'édition (« Suzy (Version radio) » notée sur la démo « Suzy » au lieu
        de « Suzy 2003 », 2026-10-27). Refuse si la fiche visée a déjà une
        édition de ce libellé (rien ne s'écrase). Les durées d'édition entrent
        dans le verdict de la durée : les deux fiches sont recalculées."""
        try:
            with self._ecrire() as conn:
                if conn.execute(
                    text("SELECT 1 FROM track_editions WHERE track_id = :t AND label = :l"),
                    {"t": vers_track_id, "l": label},
                ).first():
                    return False
                deplacees = conn.execute(
                    text(
                        "UPDATE track_editions SET track_id = :vers "
                        "WHERE track_id = :de AND label = :l"
                    ),
                    {"vers": vers_track_id, "de": de_track_id, "l": label},
                ).rowcount
                if deplacees:
                    # Les sœurs de la fiche quittée la portaient aussi (union
                    # des éditions) : elle part de chez elles, sinon l'union de
                    # fin de transaction la rendrait. Celles de la fiche visée
                    # la reçoivent par cette union.
                    def retirer(jumelle):
                        if jumelle != vers_track_id:
                            conn.execute(
                                text(
                                    "DELETE FROM track_editions WHERE track_id = :t AND label = :l"
                                ),
                                {"t": jumelle, "l": label},
                            )

                    effacer_chez_les_soeurs(conn, de_track_id, retirer)
                    self._toucher(conn, de_track_id)
                    self._toucher(conn, vers_track_id)
                return bool(deplacees)
        except SQLAlchemyError as e:
            logger.error(f"Erreur deplacer_edition({de_track_id}, {label}, {vers_track_id}): {e}")
            return False

    def retirer_edition(self, track_id: int, label: str) -> bool:
        """Retire une édition notée à tort sur la fiche — deux pages Deezer de
        #12092 posées en « autre édition » sur « La Gamberge - Live 2006 »
        (#8199) par une règle du panneau, 2026-10-26. Sa durée entrait dans le
        verdict de la durée : la fiche est recalculée. Rend True si une ligne
        est partie. L'édition part aussi de chez les lignes SŒURS : l'union des
        éditions de fin de transaction la rendrait (2026-10-29)."""
        try:
            with self._ecrire() as conn:

                def retirer(tid):
                    return conn.execute(
                        text("DELETE FROM track_editions WHERE track_id = :t AND label = :l"),
                        {"t": tid, "l": label},
                    ).rowcount

                retirees = retirer(track_id)
                if retirees:
                    effacer_chez_les_soeurs(conn, track_id, retirer)
                    self._toucher(conn, track_id)
                return bool(retirees)
        except SQLAlchemyError as e:
            logger.error(f"Erreur retirer_edition({track_id}, {label}): {e}")
            return False

    def fiches_portant_page_deezer(self, artist_id: int, deezer_id: int) -> set[int]:
        """Les fiches de l'artiste qui portent cette page Deezer, en ID
        principal ou en ÉDITION (`track_editions`) — la règle R3 des liens
        Deezer (2026-10-27) : une page déjà à une fiche n'est pas rattachée à
        une autre."""
        try:
            with self.engine.connect() as conn:
                return {
                    int(tid)
                    for (tid,) in conn.execute(
                        text(
                            "SELECT id FROM tracks WHERE artist_id = :a AND deezer_id = :d "
                            "UNION SELECT e.track_id FROM track_editions e "
                            "JOIN tracks t ON t.id = e.track_id "
                            "WHERE t.artist_id = :a AND e.deezer_id = :d"
                        ),
                        {"a": artist_id, "d": int(deezer_id)},
                    )
                }
        except SQLAlchemyError as e:
            logger.error(f"Erreur fiches_portant_page_deezer({artist_id}, {deezer_id}): {e}")
            return set()

    def get_artist_edition_durations(self, artist_id: int) -> dict[int, tuple[int, ...]]:
        """`{track_id: (durées des éditions connues)}` des fiches de l'artiste."""
        try:
            with self.engine.connect() as conn:
                rows = conn.execute(
                    text(
                        "SELECT e.track_id, e.duration FROM track_editions e "
                        "JOIN tracks t ON t.id = e.track_id "
                        "WHERE t.artist_id = :a AND e.duration IS NOT NULL"
                    ),
                    {"a": artist_id},
                ).fetchall()
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_artist_edition_durations({artist_id}): {e}")
            return {}
        durees: dict[int, list[int]] = {}
        for tid, d in rows:
            durees.setdefault(tid, []).append(int(d))
        return {tid: tuple(v) for tid, v in durees.items()}

    def get_artist_edition_deezer_ids(self, artist_id: int) -> frozenset[int]:
        """Les ID Deezer notés en ÉDITION d'une fiche de l'artiste (`track_editions`)."""
        try:
            with self.engine.connect() as conn:
                rows = conn.execute(
                    text(
                        "SELECT e.deezer_id FROM track_editions e "
                        "JOIN tracks t ON t.id = e.track_id "
                        "WHERE t.artist_id = :a AND e.deezer_id IS NOT NULL"
                    ),
                    {"a": artist_id},
                ).fetchall()
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_artist_edition_deezer_ids({artist_id}): {e}")
            return frozenset()
        return frozenset(int(d) for (d,) in rows)

    def pages_deezer_rattachees(self, artist_id: int) -> frozenset[int]:
        """Les pages Deezer déjà rattachées à une PARUTION d'une fiche de
        l'artiste, ou d'une fiche d'un MEMBRE de la formation par l'ISRC.

        L'ID principal et les éditions ne les retiennent pas toutes : une
        édition a pour clé (fiche, libellé), et trois pages d'*The Marshall
        Mathers LP* portent le même — la troisième se perdait, « Steve Berman »
        ressortait absent et se rattachait à chaque run (13 fois, 2026-12-23).
        Chez un membre, seule la preuve `isrc` compte : c'est celle que pose
        `revue_actions._rattacher_aux_fiches_des_membres` (IAM, *Monde N.YC*)."""
        membres = [
            int(r.related_artist_id)
            for r in self.get_artist_relations(artist_id)
            if r.kind == "has_member" and r.related_artist_id is not None
        ]
        try:
            with self.engine.connect() as conn:
                rows = conn.execute(
                    text(
                        "SELECT DISTINCT s.external_track_id FROM release_track_sources s "
                        "JOIN release_tracks rt ON rt.id = s.release_track_id "
                        "JOIN tracks t ON t.id = rt.track_id "
                        "WHERE s.source = 'deezer' AND s.external_track_id IS NOT NULL "
                        "AND (t.artist_id = :a OR (s.matched_by = 'isrc' AND t.artist_id IN "
                        f"({', '.join(map(str, membres)) or 'NULL'})))"
                    ),
                    {"a": artist_id},
                ).scalars()
                return frozenset(int(d) for d in rows)
        except SQLAlchemyError as e:
            logger.error(f"Erreur pages_deezer_rattachees({artist_id}): {e}")
            return frozenset()

    def get_artist_edition_isrcs(self, artist_id: int) -> dict[int, dict[str, str]]:
        """`{track_id: {libellé: ISRC}}` des éditions à ISRC des fiches de l'artiste."""
        try:
            with self.engine.connect() as conn:
                rows = conn.execute(
                    text(
                        "SELECT e.track_id, e.label, e.isrc FROM track_editions e "
                        "JOIN tracks t ON t.id = e.track_id "
                        "WHERE t.artist_id = :a AND e.isrc IS NOT NULL AND e.isrc != ''"
                    ),
                    {"a": artist_id},
                ).fetchall()
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_artist_edition_isrcs({artist_id}): {e}")
            return {}
        isrcs: dict[int, dict[str, str]] = {}
        for tid, label, isrc in rows:
            isrcs.setdefault(tid, {})[label] = isrc.strip().upper()
        return isrcs

    def get_track_editions(self, track_id: int) -> list[dict]:
        try:
            with self.engine.connect() as conn:
                return [
                    dict(r)
                    for r in conn.execute(
                        text(
                            "SELECT label, title, source, duration, spotify_id, deezer_id, isrc, "
                            "genius_id FROM track_editions WHERE track_id = :t ORDER BY label"
                        ),
                        {"t": track_id},
                    ).mappings()
                ]
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_track_editions({track_id}): {e}")
            return []

    def get_artist_edition_genius_ids(self, artist_id: int) -> set[int]:
        """Pages Genius absorbées comme ÉDITIONS par les fiches de l'artiste :
        l'import discographie ne les recrée pas."""
        try:
            with self.engine.connect() as conn:
                return {
                    int(g)
                    for (g,) in conn.execute(
                        text(
                            "SELECT e.genius_id FROM track_editions e JOIN tracks t "
                            "ON t.id = e.track_id WHERE t.artist_id = :a "
                            "AND e.genius_id IS NOT NULL"
                        ),
                        {"a": artist_id},
                    )
                }
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_artist_edition_genius_ids({artist_id}): {e}")
            return set()

    def get_track_videos(self, track_id: int) -> list[TrackVideo]:
        """Vidéos connues d'un morceau, les plus vues d'abord."""
        try:
            with self.engine.connect() as conn:
                rows = (
                    conn.execute(
                        text(
                            "SELECT track_id, video_id, url, kind, source, views, "
                            "views_updated, title, recherche, duration, channel, channel_id "
                            "FROM track_videos "
                            "WHERE track_id = :tid"
                        ),
                        {"tid": track_id},
                    )
                    .mappings()
                    .all()
                )
            return self._grouper_videos(rows).get(track_id, [])
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_track_videos({track_id}): {e}")
            return []

    def get_artist_track_videos(self, artist_id: int) -> dict[int, list[TrackVideo]]:
        """Vidéos de TOUS les morceaux d'un artiste, groupées par `track_id`."""
        try:
            with self.engine.connect() as conn:
                return self._videos_by_artist(conn, artist_id)
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_artist_track_videos({artist_id}): {e}")
            return {}

    def _videos_by_artist(self, conn, artist_id: int) -> dict[int, list[TrackVideo]]:
        """Vidéos de tous les morceaux d'un artiste, en UNE requête (pas de N+1)."""
        rows = (
            conn.execute(
                text(
                    "SELECT v.track_id, v.video_id, v.url, v.kind, v.source, v.views, "
                    "v.views_updated, v.title, v.recherche, v.duration, v.channel, "
                    "v.channel_id FROM track_videos v "
                    "JOIN tracks t ON t.id = v.track_id WHERE t.artist_id = :aid"
                ),
                {"aid": artist_id},
            )
            .mappings()
            .all()
        )
        return self._grouper_videos(rows)

    @staticmethod
    def _grouper_videos(rows) -> dict[int, list[TrackVideo]]:
        """Lignes `track_videos` → `TrackVideo` groupés par morceau.

        Tri : les plus vues d'abord, puis par `video_id`. Un ordre STABLE, pour
        que l'affichage ne danse pas d'une lecture à l'autre.
        """
        par_track: dict[int, list[TrackVideo]] = {}
        for r in rows:
            par_track.setdefault(r["track_id"], []).append(
                TrackVideo(
                    video_id=r["video_id"],
                    url=r["url"],
                    kind=r["kind"],
                    source=r["source"],
                    views=r["views"],
                    views_updated=r["views_updated"],
                    title=r["title"],
                    recherche=recherche_de_ligne(r["recherche"]),
                    duration=duree_video_de_ligne(r["duration"]),
                    channel=chaine_de_ligne(r["channel"]),
                    channel_id=chaine_de_ligne(r["channel_id"]),
                )
            )
        for videos in par_track.values():
            videos.sort(key=lambda v: (-(v.views or 0), v.video_id))
        return par_track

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

    def retirer_duree_manuelle(self, track_id: int) -> bool:
        """Retire la seule durée `manual` (sœurs comprises) : le verdict revient
        aux autres sources (rétablir une `coupe_catalogue`, 2026-11-04)."""
        try:
            with self._ecrire() as conn:
                self._delete_observations(conn, track_id, "duration", ("manual",))
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur retirer_duree_manuelle (track_id={track_id}): {e}")
            return False

    def clear_track_duration(self, track_id: int) -> bool:
        """Efface la durée d'un morceau, **colonne ET observations**.

        Geste SÉPARÉ de `clear_track_spotify_id`, et c'est délibéré : effacer une
        durée est une décision humaine, pas une conséquence prouvée.

        ⚠️ Les OBSERVATIONS partent avec la colonne, et c'est indispensable
        depuis que la durée est un champ ARBITRÉ (lot B) : la colonne n'en est
        que la matérialisation. Vider la seule colonne laissait l'observation
        `legacy` en place, et la réconciliation la restaurait à la relecture
        suivante — constaté le 2026-09-09 sur « Yacht Music », effacée puis
        relue à 248 s. C'est la troisième forme du même défaut dans ce chantier :
        rendre un champ arbitrable oblige à faire passer TOUTES ses voies
        d'écriture ET d'effacement par les observations.
        """
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
                self._delete_observations(conn, track_id, "duration")

                def vider(tid: int) -> None:
                    conn.execute(
                        text(
                            "UPDATE tracks SET duration = NULL, updated_at = :now WHERE id = :tid"
                        ),
                        {"tid": tid, "now": datetime.now()},
                    )

                vider(track_id)
                effacer_chez_les_soeurs(conn, track_id, vider)
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur clear_track_duration (track_id={track_id}): {e}")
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

    def record_variant_streams(
        self,
        track_id: int,
        spotify_id: str,
        streams: int,
        daily_streams: int | None,
        seen_at,
        label: str | None = None,
        variant_track_id: int | None = None,
    ) -> bool:
        """Compteur d'une RENDITION du morceau (e28) — écrivain dédié.

        `variant_track_id` (e29) : la version a sa propre fiche — l'indication
        reste sur le souche, les streams vivent sur la fiche.

        Une rendition (« DKR - Bonus Track ») se rattache au morceau souche avec
        son compteur PROPRE : ni observation, ni arbitrage, ni colonne
        `spotify_streams` — elle s'affiche après le total et n'y entre jamais.
        Source unique (Kworb) à ce jour ; la valeur est remplacée à chaque passe.

        Une ligne déjà connue comme ÉDITION n'est pas requalifiée ici (rien
        n'est écrit, `False`) : la nature d'un ID ne change pas au détour d'un
        compteur.
        """
        if not spotify_id:
            return False
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
                nature = conn.execute(
                    text(
                        "SELECT kind FROM track_spotify_ids "
                        "WHERE track_id = :tid AND spotify_id = :sid"
                    ),
                    {"tid": track_id, "sid": spotify_id},
                ).scalar()
                if nature is not None and nature != "rendition":
                    logger.warning(
                        f"record_variant_streams : {spotify_id} est une {nature} du "
                        f"morceau #{track_id}, compteur de rendition ignoré"
                    )
                    return False
                params = {
                    "tid": track_id,
                    "sid": spotify_id,
                    "streams": int(streams),
                    "daily": daily_streams,
                    "at": seen_at,
                    "label": label,
                    "fiche": variant_track_id,
                }
                if nature is None:
                    conn.execute(
                        text(
                            "INSERT INTO track_spotify_ids "
                            "(track_id, spotify_id, source, is_primary, seen_at, kind, label, "
                            "streams, daily_streams, streams_at, variant_track_id) "
                            "VALUES (:tid, :sid, 'kworb', 0, :at, 'rendition', :label, "
                            ":streams, :daily, :at, :fiche)"
                        ),
                        params,
                    )
                else:
                    conn.execute(
                        text(
                            "UPDATE track_spotify_ids SET streams = :streams, "
                            "daily_streams = :daily, streams_at = :at, "
                            "label = COALESCE(:label, label), seen_at = :at, "
                            "variant_track_id = COALESCE(:fiche, variant_track_id) "
                            "WHERE track_id = :tid AND spotify_id = :sid"
                        ),
                        params,
                    )
                # Une rendition est lue par SON ID : c'est une lecture d'historique.
                self._noter_lecture_compteur(
                    conn, spotify_id, "kworb", streams, daily_streams, seen_at
                )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur record_variant_streams (track_id={track_id}): {e}")
            return False

    def update_album_ytm_streams(
        self, artist_id: int, title: str, streams: int, updated_at=None
    ) -> bool:
        """Le total YouTube Music d'un album, posé sur l'édition que nomme le
        titre et sur son PROJET (e68, `poser_streams_ytm`). False sans disque.
        `updated_at` : la date de la lecture, pour un recalcul hors ligne."""
        try:
            with self.engine.begin() as conn:
                projet = projet_de(conn, artist_id, titre=title)
                if projet is None:
                    return False
                poser_streams_ytm(conn, projet, streams, updated_at, titre=title)
            return True
        except SQLAlchemyError as e:
            logger.error(
                f"Erreur update_album_ytm_streams (artist_id={artist_id}, title={title!r}): {e}"
            )
            return False
