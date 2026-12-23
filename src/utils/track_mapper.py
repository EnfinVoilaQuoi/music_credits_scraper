"""Mapper ligne DB → objet Track.

C'est le **seul** endroit du projet où les coercitions de types depuis la base
sont légales (règle refacto Phase 4, couche « Frontière DB → objet ») : durées
`"3:48"` → 228, littéraux `'None'`/`'NULL'` → None, JSON certifications, etc.
Le domaine (`models/`, logique métier) accède aux attributs directement, sans
`getattr`/`hasattr` défensif.

`track_from_row(row, artist)` est une fonction pure (aucun accès DB) : elle
prend une `sqlite3.Row` de la table `tracks` + l'`Artist` déjà construit, et
renvoie un `Track` — ou `None` si la ligne est inexploitable (id/titre absent).
Le chargement des crédits reste à l'appelant (il a besoin du curseur).
"""

import json
from datetime import datetime

from src.models import Artist, Track
from src.utils.logger import get_logger

logger = get_logger(__name__)

_NULL_LITERALS = ("None", "NULL", "")


def _clean(value, default=None):
    """Valeur telle quelle, sauf littéraux DB vides ('None'/'NULL'/'') → default."""
    if value is None or str(value) in _NULL_LITERALS:
        return default
    return value


def recherche_de_ligne(value) -> dict | None:
    """`track_videos.recherche` (JSON, e60) → `{"titre", "artistes", "album"}`,
    ou None si absente ou illisible (on ne conclut pas)."""
    if _clean(value) is None:
        return None
    try:
        faits = json.loads(value)
    except (TypeError, ValueError):
        logger.warning(f"track_videos.recherche illisible : {value!r:.80}")
        return None
    if not isinstance(faits, dict) or not faits.get("titre"):
        return None
    artistes = faits.get("artistes")
    return {
        "titre": str(faits["titre"]),
        "artistes": [str(a) for a in artistes] if isinstance(artistes, list) else [],
        "album": _clean(faits.get("album")),
    }


def duree_video_de_ligne(value) -> int | None:
    """`track_videos.duration` (e62) → secondes entières > 0, ou None (absente,
    nulle ou illisible : une durée inconnue ne se devine pas)."""
    if _clean(value) is None:
        return None
    try:
        secondes = int(value)
    except (TypeError, ValueError):
        logger.warning(f"track_videos.duration illisible : {value!r:.80}")
        return None
    return secondes if secondes > 0 else None


def chaine_de_ligne(value) -> str | None:
    """`track_videos.channel` / `channel_id` (e63) → texte, ou None (absente
    ou vide : une chaîne inconnue ne se devine pas)."""
    texte = _clean(value)
    if texte is None:
        return None
    return str(texte).strip() or None


def _clean_datetime(value):
    """Horodatage DB (chemin `text()` : string ISO verbatim) → `datetime`.

    `created_at`/`updated_at` arrivaient en STRING et `Track.to_dict()` (export
    JSON) appelait `.isoformat()` dessus : l'export d'un artiste chargé depuis
    la base crashait (trouvé en test, 2026-09-15). Une valeur non parsable est
    rendue telle quelle plutôt que perdue.
    """
    value = _clean(value)
    if value is None or isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return value


def _clean_int(value, default=None, allow_string=False):
    """Convertit en int. allow_string=True : renvoie la string d'origine si non
    convertible (key/mode peuvent être int 0-11/0-1 OU string 'G'/'major')."""
    if value is None or str(value) in _NULL_LITERALS:
        return default
    try:
        return int(value)
    except (ValueError, TypeError):
        if allow_string and isinstance(value, str):
            return value
        return default


def _clean_duration(value, default=None):
    """Durée en secondes (int > 0). Supporte int, float, '180', '228.6',
    '3:00' (MM:SS) et '1:02:30' (H:MM:SS).

    Une durée nulle ou négative n'en est pas une : elle rend `default` (audit du
    2026-09-24 — « -5 » et « 0 » passaient, « 1:02:30 » et « 228.6 » non)."""
    if value is None or str(value) in _NULL_LITERALS or isinstance(value, bool):
        return default

    secondes = None
    if isinstance(value, (int, float)):
        secondes = round(value)
    elif isinstance(value, str):
        texte = value.strip()
        try:
            if ":" in texte:
                parts = [int(p) for p in texte.split(":")]
                if len(parts) not in (2, 3) or any(p < 0 for p in parts):
                    return default
                secondes = 0
                for p in parts:
                    secondes = secondes * 60 + p
            elif texte:
                secondes = round(float(texte))
        except ValueError:
            return default
    else:
        try:
            secondes = round(float(value))
        except (ValueError, TypeError):
            return default

    if secondes is None or secondes <= 0:
        return default
    return secondes


def track_from_row(row, artist: Artist, observations=None) -> Track | None:
    """Construit un Track depuis une ligne `SELECT * FROM tracks` (sqlite3.Row).

    Renvoie None si la ligne n'a pas d'id ou de titre exploitable — l'appelant
    passe alors au morceau suivant. Les crédits ne sont PAS chargés ici.

    `observations` (phase E6, bascule lecture) : liste d'`Observation` du morceau.
    Si fournie, le moteur les réconcilie et PILOTE bpm/bpm_alt/source/confidence
    + key/mode/key_mode_source/musical_key (via `apply_resolutions`), écrasant les
    valeurs des colonnes legacy déjà posées ci-dessous. Un champ sans observation
    n'est pas touché → FALLBACK sur la colonne legacy (la triple écriture les
    garde en phase ; un morceau jamais réenrichi lit ses colonnes). Réalise le
    point-2 : l'appariement key/mode inter-runs se fait ici, sur l'union
    persistée des observations.
    """
    track_id = row["id"]
    title = row["title"]

    # Le TITRE échappe aux littéraux nuls ('None'/'NULL') : c'est une donnée
    # d'artiste, pas un reliquat de `str(None)` — « NULL » est un titre possible
    # (« Null » de Travis Scott existe), et la fiche disparaissait des lectures
    # sans trace (validé 2026-09-25). Seul un titre VIDE est illisible.
    if not track_id or not title or not str(title).strip():
        return None

    track = Track(id=track_id, title=str(title).strip())
    track.artist = artist

    track.album = _clean(row["album"])
    track.track_number = _clean_int(row["track_number"])
    track.release_date = _clean(row["release_date"])
    track.genius_id = _clean(row["genius_id"])
    track.spotify_id = _clean(row["spotify_id"])
    track.discogs_id = _clean(row["discogs_id"])
    track.isrc = _clean(row["isrc"])
    track.spotify_id_checked_at = _clean(row["spotify_id_checked_at"])
    track.deezer_id = _clean_int(row["deezer_id"])
    track.deezer_checked_at = _clean(row["deezer_checked_at"])
    track.deezer_url = _clean(row["deezer_url"])
    track.apple_music_id = _clean(row["apple_music_id"])
    track.apple_music_checked_at = _clean(row["apple_music_checked_at"])
    track.genius_detail_checked_at = _clean(row["genius_detail_checked_at"])
    # Tri-état préservé : `bool()` sur un NULL donnerait False, c'est-à-dire
    # « Deezer dit que non » là où on ne sait rien (e19).
    _explicite = _clean_int(row["explicit_lyrics"])
    track.lyrics.explicit = None if _explicite is None else bool(_explicite)
    _instru = _clean_int(row["instrumental"])
    track.lyrics.instrumental = None if _instru is None else bool(_instru)
    # e34 : même tri-état, même coercition — `None` est une VALEUR (jamais
    # constaté), pas une absence à remplacer par False.
    _inedit = _clean_int(row["unreleased"])
    track.unreleased = None if _inedit is None else bool(_inedit)
    # E7-D2 : colonnes AUDIO droppées (bpm, bpm_alt, bpm_source, bpm_confidence,
    # key, mode, key_mode_source, musical_key, time_signature, reccobeats_resolution).
    # Attributs posés à None ici (garantit leur existence) PUIS pilotés par la
    # réconciliation des observations (bas de fonction). reccobeats_resolution est
    # reposé par apply_resolutions quand son observation de provenance existe.
    track.audio.bpm = None
    track.audio.bpm_source = None
    track.audio.bpm_confidence = None
    track.audio.key_mode_source = None
    track.audio.reccobeats_resolution = None
    track.audio.bpm_alt = None
    track.lyrics.source = _clean(row["lyrics_source"])
    track.lyrics.synced = _clean(row["lyrics_synced"])
    track.lyrics.synced_source = _clean(row["lyrics_synced_source"])
    track.lyrics.synced_confidence = _clean_int(row["lyrics_synced_confidence"])
    track.youtube_url = _clean(row["youtube_url"])
    track.youtube_url_source = _clean(row["youtube_url_source"])
    track.streams.spotify_streams = _clean_int(row["spotify_streams"])
    track.streams.spotify_daily_streams = _clean_int(row["spotify_daily_streams"])
    track.streams.spotify_streams_updated = _clean(row["spotify_streams_updated"])
    track.streams.ytm_streams = _clean_int(row["ytm_streams"])
    track.streams.ytm_streams_updated = _clean(row["ytm_streams_updated"])
    track.album_override = _clean_int(row["album_override"])

    # Chantier « Media » : chemins d'images (Text) + vidéo YouTube. La date
    # `youtube_video_views_updated` reste brute (piège TIMESTAMP, comme *_updated).
    track.media.cover_path = _clean(row["cover_path"])
    track.media.yt_thumbnail_path = _clean(row["yt_thumbnail_path"])
    track.media.youtube_video_kind = _clean(row["youtube_video_kind"])
    track.media.youtube_video_views = _clean_int(row["youtube_video_views"])
    track.media.youtube_video_views_updated = _clean(row["youtube_video_views_updated"])

    relationships_raw = row["relationships"]
    try:
        track.relationships = json.loads(relationships_raw) if relationships_raw else []
    except (ValueError, TypeError):
        track.relationships = []

    track.duration = _clean_duration(row["duration"])  # Supporte "3:48" et int
    track.genre = _clean(row["genre"])
    # E7-D2 : key/mode/musical_key/time_signature DROPPÉS → None ici, pilotés par
    # la réconciliation des observations (apply_resolutions, bas de fonction) qui
    # normalise key/mode et RECALCULE musical_key (key_mode_to_french, déjà
    # canonique) — l'ancien self-healing sur la colonne devient inutile.
    track.audio.key = None
    track.audio.mode = None
    track.audio.musical_key = None
    track.audio.time_signature = None
    track.genius_url = _clean(row["genius_url"])
    track.spotify_url = _clean(row["spotify_url"])
    track.spotify_page_title = _clean(row["spotify_page_title"])
    track.created_at = _clean_datetime(row["created_at"])
    track.updated_at = _clean_datetime(row["updated_at"])
    track.last_scraped = _clean_datetime(row["last_scraped"])

    # Propriétés featuring
    track.is_featuring = bool(_clean(row["is_featuring"], False))
    track.primary_artist_name = _clean(row["primary_artist_name"])
    track.featured_artists = _clean(row["featured_artists"])
    track.secondary_role = _clean(row["secondary_role"])

    # Propriétés paroles
    track.lyrics.text = _clean(row["lyrics"])
    track.anecdotes = _clean(row["anecdotes"])
    track.lyrics.present = bool(_clean(row["has_lyrics"], False))
    track.lyrics.scraped_at = _clean(row["lyrics_scraped_at"])

    # Désérialiser les certifications JSON
    certifications_json = row["certifications"]
    try:
        if certifications_json:
            track.certs.entries = json.loads(certifications_json)
            # Champs DÉRIVÉS de la plus haute certification (aucune colonne DB) :
            # recalculés ici comme dans certification_enricher — un seul verdict,
            # `duration_days` inclus (via calculate_certification_duration).
            if track.certs.reelles:
                highest = track.certs.reelles[0]
                track.certs.has = True
                track.certs.level = highest.get("certification")
                track.certs.date = highest.get("certification_date")
                track.calculate_certification_duration()
        else:
            track.certs.entries = []
    except (ValueError, TypeError, json.JSONDecodeError):
        logger.debug(
            f"JSON certifications invalide pour track {track_id}: {certifications_json!r:.100}"
        )
        track.certs.entries = []

    album_certifications_json = row["album_certifications"]
    try:
        if album_certifications_json:
            track.certs.album_entries = json.loads(album_certifications_json)
        else:
            track.certs.album_entries = []
    except (ValueError, TypeError, json.JSONDecodeError):
        logger.debug(
            f"JSON album_certifications invalide pour track {track_id}: "
            f"{album_certifications_json!r:.100}"
        )
        track.certs.album_entries = []

    # E6 : les observations pilotent l'audio réconciliable (bpm/key/mode), en
    # écrasant les colonnes legacy déjà posées ci-dessus. Champ sans observation
    # = colonne legacy conservée (fallback). Import local (anti-cycle utils↔enrich).
    if observations:
        from src.enrichment.reconcile import apply_resolutions, reconcile
        from src.utils.concordance_paroles import paroles_de_reference

        # track.duration posé plus haut (l.135) : alimente la stratégie
        # lyrics_synced (départage par durée réelle dans compare_synced).
        apply_resolutions(
            track,
            reconcile(
                observations,
                track_duration=track.duration,
                paroles=paroles_de_reference(track.lyrics.text, track.lyrics.source),
                instrumental=bool(track.lyrics.instrumental),
                titre=track.title,
                rythme_streams=track.streams.spotify_daily_streams,
            ),
        )
        track.durations_observees = {
            o.source: _clean_duration(o.value) for o in observations if o.field == "duration"
        }

    return track
