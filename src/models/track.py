"""Modèles pour représenter les morceaux et crédits"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from src.enrichment.observation import Observation
    from src.models.artist import Artist
    from src.models.release import ReleaseObservation

# NB : les utilitaires de src.utils sont importés LOCALEMENT dans les méthodes
# (et non au niveau module) : src/utils/__init__.py charge DataManager/DataEnricher,
# qui importent Track — un import module-niveau ici créerait un cycle.
logger = logging.getLogger(__name__)


class CreditRole(Enum):
    """Types de rôles dans les crédits"""

    # Rôles d'écriture
    WRITER = "Writer"
    COMPOSER = "Composer"
    LYRICIST = "Lyricist"
    TRANSLATOR = "Translator"

    # Rôles de production musicale
    PRODUCER = "Producer"
    CO_PRODUCER = "Co-Producer"
    EXECUTIVE_PRODUCER = "Executive Producer"
    VOCAL_PRODUCER = "Vocal Producer"
    ADDITIONAL_PRODUCTION = "Additional Production"
    PROGRAMMER = "Programmer"
    DRUM_PROGRAMMER = "Drum Programmer"
    ARRANGER = "Arranger"

    # Rôles studio
    MIXING_ENGINEER = "Mixing Engineer"
    MASTERING_ENGINEER = "Mastering Engineer"
    RECORDING_ENGINEER = "Recording Engineer"
    ENGINEER = "Engineer"
    ASSISTANT_MIXING_ENGINEER = "Assistant Mixing Engineer"
    ASSISTANT_MASTERING_ENGINEER = "Assistant Mastering Engineer"
    ASSISTANT_RECORDING_ENGINEER = "Assistant Recording Engineer"
    ASSISTANT_ENGINEER = "Assistant Engineer"
    STUDIO_PERSONNEL = "Studio Personnel"
    ADDITIONAL_MIXING = "Additional Mixing"
    ADDITIONAL_MASTERING = "Additional Mastering"
    ADDITIONAL_RECORDING = "Additional Recording"
    ADDITIONAL_ENGINEERING = "Additional Engineering"
    PREPARER = "Preparer"

    # Rôles liés au chant
    VOCALS = "Vocals"
    LEAD_VOCALS = "Lead Vocals"
    BACKGROUND_VOCALS = "Background Vocals"
    ADDITIONAL_VOCALS = "Additional Vocals"
    CHOIR = "Choir"
    AD_LIBS = "Ad-Libs"

    # Label / Rôles liés à l'édition
    LABEL = "Label"
    PUBLISHER = "Publisher"
    DISTRIBUTOR = "Distributor"
    COPYRIGHT = "Copyright ©"
    PHONOGRAPHIC_COPYRIGHT = "Phonographic Copyright ℗"
    MANUFACTURER = "Manufacturer"

    # Rôles liés aux instruments
    GUITAR = "Guitar"
    BASS_GUITAR = "Bass Guitar"
    ACOUSTIC_GUITAR = "Acoustic Guitar"
    ELECTRIC_GUITAR = "Electric Guitar"
    RHYTHM_GUITAR = "Rhythm Guitar"
    CELLO = "Cello"
    DRUMS = "Drums"
    BASS = "Bass"
    KEYBOARD = "Keyboard"
    PERCUSSION = "Percussion"
    PIANO = "Piano"
    VIOLIN = "Violin"
    ORGAN = "Organ"
    SYNTHESIZER = "Synthesizer"
    STRINGS = "Strings"
    TRUMPET = "Trumpet"
    VIOLA = "Viola"
    SAXOPHONE = "Saxophone"
    TROMBONE = "Trombone"
    SCRATCHES = "Scratches"
    INSTRUMENTATION = "Instrumentation"

    # Lieux
    RECORDED_AT = "Recorded At"
    MASTERED_AT = "Mastered At"
    MIXED_AT = "Mixed At"

    # Crédits pour la jaquette
    ARTWORK = "Artwork"
    ART_DIRECTION = "Art Direction"
    GRAPHIC_DESIGN = "Graphic Design"
    ILLUSTRATION = "Illustration"
    LAYOUT = "Layout"
    PHOTOGRAPHY = "Photography"

    # Crédits vidéo
    VIDEO_DIRECTOR = "Video Director"
    VIDEO_PRODUCER = "Video Producer"
    VIDEO_DIRECTOR_OF_PHOTOGRAPHY = "Video Director of Photography"
    VIDEO_CINEMATOGRAPHER = "Video Cinematographer"
    VIDEO_DIGITAL_IMAGING_TECHNICIAN = "Video Digital Imaging Technician"
    VIDEO_CAMERA_OPERATOR = "Video Camera Operator"
    VIDEO_DRONE_OPERATOR = "Video Drone Operator"
    VIDEO_SET_DECORATOR = "Video Set Decorator"
    VIDEO_EDITOR = "Video Editor"
    VIDEO_COLORIST = "Video Colorist"

    # Rôles liés à l'album
    A_AND_R = "A&R"

    # Autres
    FEATURED = "Featured Artist"
    # 2026-09-21 : qui a retravaillé le morceau. Genius l'écrit « Remixer »
    # (66 crédits en base, jusqu'ici rangés en Other), Discogs « Remix ».
    REMIXER = "Remixer"
    SAMPLE = "Sample"
    INTERPOLATION = "Interpolation"
    OTHER = "Other"


_PRODUCER_ROLES = frozenset(
    {
        CreditRole.PRODUCER,
        CreditRole.CO_PRODUCER,
        CreditRole.EXECUTIVE_PRODUCER,
        CreditRole.VOCAL_PRODUCER,
        CreditRole.ADDITIONAL_PRODUCTION,
    }
)

_WRITER_ROLES = frozenset({CreditRole.WRITER, CreditRole.COMPOSER, CreditRole.LYRICIST})


#: Rôles qui valent PRÉSENCE d'une personne sur un morceau : écriture,
#: production, performance (décision utilisateur du 2026-09-08).
#:
#: Sert à la discographie réunie d'un **collectif** — L'Animalerie n'est pas un
#: groupe, tout le monde n'y travaille pas sur tout, donc seuls les morceaux où
#: le membre est réellement là lui reviennent. Pour un GROUPE la question ne se
#: pose pas : tous ses morceaux comptent.
#:
#: Volontairement plus ÉTROIT que `get_music_credits()`, qui rend tout ce qui
#: n'est pas de la vidéo : quelqu'un qui a seulement mixé, masterisé, distribué
#: ou édité un morceau du collectif n'a pas ce morceau dans SA discographie.
#: Les métiers du son, le label, l'édition, la pochette et la vidéo sont donc
#: exclus — de même que `TRANSLATOR`, traduire un texte n'étant pas l'écrire.
#:
#: `EXECUTIVE_PRODUCER` est le seul arbitrage discutable : c'est souvent un rôle
#: de financement. Il est retenu parce que l'énumération le range elle-même sous
#: « production musicale », et l'en retirer serait imposer ma taxinomie à celle
#: du projet. Une ligne à ôter si l'usage le dément.
ROLES_DE_PRESENCE: frozenset = frozenset(
    {
        # Écriture
        CreditRole.WRITER,
        CreditRole.COMPOSER,
        CreditRole.LYRICIST,
        # Production musicale
        CreditRole.PRODUCER,
        CreditRole.CO_PRODUCER,
        CreditRole.EXECUTIVE_PRODUCER,
        CreditRole.VOCAL_PRODUCER,
        CreditRole.ADDITIONAL_PRODUCTION,
        CreditRole.PROGRAMMER,
        CreditRole.DRUM_PROGRAMMER,
        CreditRole.ARRANGER,
        # Performance — voix
        CreditRole.FEATURED,
        CreditRole.VOCALS,
        CreditRole.LEAD_VOCALS,
        CreditRole.BACKGROUND_VOCALS,
        CreditRole.ADDITIONAL_VOCALS,
        CreditRole.CHOIR,
        CreditRole.AD_LIBS,
        # Performance — instruments (jouer EST une performance)
        CreditRole.GUITAR,
        CreditRole.BASS_GUITAR,
        CreditRole.ACOUSTIC_GUITAR,
        CreditRole.ELECTRIC_GUITAR,
        CreditRole.RHYTHM_GUITAR,
        CreditRole.CELLO,
        CreditRole.DRUMS,
        CreditRole.BASS,
        CreditRole.KEYBOARD,
        CreditRole.PERCUSSION,
        CreditRole.PIANO,
        CreditRole.VIOLIN,
        CreditRole.ORGAN,
        CreditRole.SYNTHESIZER,
        CreditRole.STRINGS,
        CreditRole.TRUMPET,
        CreditRole.VIOLA,
        CreditRole.SAXOPHONE,
        CreditRole.TROMBONE,
        CreditRole.SCRATCHES,
        CreditRole.INSTRUMENTATION,
    }
)

_VIDEO_ROLES = frozenset(
    {
        CreditRole.VIDEO_DIRECTOR,
        CreditRole.VIDEO_PRODUCER,
        CreditRole.VIDEO_DIRECTOR_OF_PHOTOGRAPHY,
        CreditRole.VIDEO_CINEMATOGRAPHER,
        CreditRole.VIDEO_DIGITAL_IMAGING_TECHNICIAN,
        CreditRole.VIDEO_CAMERA_OPERATOR,
        CreditRole.VIDEO_DRONE_OPERATOR,
        CreditRole.VIDEO_SET_DECORATOR,
        CreditRole.VIDEO_EDITOR,
        CreditRole.VIDEO_COLORIST,
        CreditRole.PHOTOGRAPHY,  # Considéré comme vidéo
    }
)

# Rôles OTHER dont le détail évoque un métier vidéo (départage par mots-clés)
_VIDEO_KEYWORDS = (
    "video",
    "vidéo",
    "clip",
    "director",
    "réalisateur",
    "cinematographer",
    "camera",
    "caméra",
    "drone",
    "steadicam",
    "gimbal",
    "electrician",
    "électricien",
    "lighting",
    "éclairage",
    "gaffer",
    "grip",
    "focus puller",
    "makeup artist",
    "maquilleur",
    "maquilleuse",
    "hair",
    "coiffeur",
    "costume",
    "wardrobe",
    "styliste",
    "styling",
    "editor",
    "monteur",
    "monteuse",
    "colorist",
    "étalonnage",
    "motion graphics",
    "vfx",
    "visual effects",
    "effets visuels",
    "set decorator",
    "décorateur",
    "props",
    "accessoires",
    "location",
    "repérage",
    "casting director",
    "video producer",
    "production manager",
    "assistant director",
    "script supervisor",
    "continuity",
)

# Exclusions pour éviter les faux positifs (métiers musicaux mal étiquetés OTHER)
_MUSIC_EXCLUSIONS = (
    "songwriter",
    "composer",
    "producer",
    "mix",
    "master",
    "guitar",
    "piano",
    "drums",
    "bass",
    "vocal",
    "engineer",
)


def _est_heritage(source: str | None) -> bool:
    """Même juge que `version_heritage.est_herite` (non importé : cycle)."""
    return bool(source) and source.split(":")[0] == "heritage"


@dataclass
class Credit:
    """Représente un crédit sur un morceau"""

    name: str
    role: CreditRole
    role_detail: str | None = None  # Qualifie le RÔLE : "Guitar", "Piano"…
    # Pistes de la galette d'où vient le crédit ("A1,B3") — Discogs seul.
    # SÉPARÉ de `role_detail` (e18) : les deux y cohabitaient, et le code
    # écrasait l'un avec l'autre selon le sens du `or`.
    tracks: str | None = None
    source: str = "genius"  # Source de l'information
    # Les AUTRES sources qui donnent le même crédit (même clé de table : nom,
    # rôle, détail), colonne `credits.confirme_par` (e70, 2026-11-23). La table
    # ne garde qu'une ligne par clé : sans elles, la confirmation par une
    # seconde source était perdue (1 crédit 🎫 confirmé sur 189). Hors de
    # l'égalité : deux crédits restent « le même » quelle que soit leur preuve.
    confirmations: frozenset[str] = field(default_factory=frozenset, compare=False)
    # La graphie des sources qui n'écrivent pas `name` (« Al Tarba » de Discogs
    # sur la ligne Genius « Al’Tarba »), colonne `credits.graphies` (e71).
    graphies: dict[str, str] = field(default_factory=dict, compare=False)
    # L'ID Genius de la PERSONNE créditée (colonne `credits.genius_artist_id`,
    # e74, 2026-12-18), quand une source le donne (page ou API Genius) : deux
    # homonymes au même nom affiché ne se confondent plus (« Lucci’ (FRA) »,
    # producteur 1839505, et « Lucci (LTF) », rappeur 316221). None = inconnu.
    # Hors de l'égalité, comme la preuve : la clé de la table reste le nom.
    genius_artist_id: int | None = field(default=None, compare=False)

    @property
    def noms(self) -> tuple[str, ...]:
        """Le nom de la ligne, puis les autres graphies que ses sources donnent."""
        return (self.name, *sorted(set(self.graphies.values()) - {self.name}))

    def nom_selon(self, source: str) -> str:
        """Le nom que cette source donne à la personne."""
        return self.graphies.get(source, self.name)

    @property
    def sources(self) -> frozenset[str]:
        """Toutes les sources qui donnent ce crédit : la sienne et les autres."""
        return frozenset({self.source}) | self.confirmations

    def confirmer_par(self, autre: "Credit") -> None:
        """Note les sources d'`autre` (même crédit) comme confirmations. Un
        héritage ne confirme rien : ce n'est pas une source, c'est une copie
        d'une autre fiche (`version_heritage`), recalculée à chaque passage."""
        if self.genius_artist_id is None and autre.genius_artist_id is not None:
            # L'ID d'une source qui le connaît complète la ligne qui l'ignore.
            self.genius_artist_id = autre.genius_artist_id
        ajout = frozenset(s for s in autre.sources if s and not _est_heritage(s)) - {self.source}
        nouvelles = ajout - self.confirmations
        for s in nouvelles:
            if autre.nom_selon(s) != self.name:
                self.graphies = {**self.graphies, s: autre.nom_selon(s)}
        if nouvelles:
            self.confirmations = self.confirmations | ajout

    def to_dict(self) -> dict:
        """Convertit le crédit en dictionnaire (utilisé par Track.to_dict / export JSON)"""
        return {
            "name": self.name,
            "role": self.role.value,
            "role_detail": self.role_detail,
            "source": self.source,
        }

    @staticmethod
    def from_role_and_names(role: str, names: list[str]) -> list["Credit"]:
        """Crée une liste de crédits à partir d'un rôle (texte) et de noms"""
        credits = []

        # Mapper le rôle texte vers l'enum
        try:
            # Essayer de trouver le rôle exact
            credit_role = None
            for role_enum in CreditRole:
                if role_enum.value.lower() == role.lower():
                    credit_role = role_enum
                    break

            if not credit_role:
                # Si pas trouvé, utiliser OTHER
                credit_role = CreditRole.OTHER

        except (ValueError, AttributeError):
            credit_role = CreditRole.OTHER

        # Créer un crédit pour chaque nom
        for name in names:
            name = name.strip()
            if name:  # S'assurer que le nom n'est pas vide
                credit = Credit(
                    name=name,
                    role=credit_role,
                    role_detail=role if credit_role == CreditRole.OTHER else None,
                    source="genius",
                )
                credits.append(credit)

        return credits


@dataclass
class Audio:
    """Données audio réconciliées d'un morceau (BPM / key / mode + provenance).

    Sous-objet de `Track` (Phase 5). Regroupe les champs audio historiquement
    plats. Pilotés par le moteur de réconciliation (`apply_resolutions`) depuis
    les observations ; posés à None par le mapper au chargement. Accès via
    `track.audio.<champ>`.
    """

    bpm: int | None = None  # BPM retenu (octave du consensus, `reconcile_bpm`)
    bpm_alt: int | None = None  # L'autre octave, ex. 71 pour 142, 150 pour 75
    bpm_source: str | None = None  # Source(s) du BPM retenu (vote §8.3)
    bpm_confidence: int | None = None  # Nb de sources concordantes
    key: int | None = None  # Pitch class 0-11 (posé par le moteur, ex-attr dynamique)
    mode: int | None = None  # 0=mineur, 1=majeur (ex-attr dynamique)
    key_mode_source: str | None = None  # Source de key/mode (peut différer du BPM)
    musical_key: str | None = None  # Notation FR canonique (ex. "Do# mineur")
    time_signature: str | None = None  # ex. "4/4"
    reccobeats_resolution: str | None = None  # 'isrc' | 'spotify_id' — voie ReccoBeats


@dataclass
class Streams:
    """Compteurs de streams d'un morceau (Spotify via Kworb + YouTube Music).

    Sous-objet de `Track` (Phase 5). Écrits en base par write-through
    (update_kworb / update_ytmusic) puis relus par le mapper ; noms de champs
    alignés sur les colonnes DB. Accès via `track.streams.<champ>`.
    """

    spotify_streams: int | None = None
    spotify_daily_streams: int | None = None
    spotify_streams_updated: datetime | None = None
    ytm_streams: int | None = None
    ytm_streams_updated: datetime | None = None
    #: Règle 2a (2026-10-27) : le compteur Spotify de l'ID principal est compté
    #: sur une AUTRE fiche, dont c'est le titre (lu à la lecture, jamais écrit).
    compte_sur: str | None = None


#: `lyrics_source` d'une page Genius LUE qui n'avait pas encore de paroles
#: (placeholder « yet to be transcribed »). Préfixe `genius` : les purges des
#: paroles Genius (`LIKE 'genius%'`) l'emportent avec elles.
SOURCE_NON_TRANSCRITES = "genius:non_transcrites"
#: Délai avant de relire une telle page : ses paroles arrivent avec la sortie.
RELIRE_NON_TRANSCRITES = timedelta(days=30)
#: Délai de relecture du DÉTAIL `GET /songs/{id}` déjà lu (e45) : Genius y
#: ajoute ses liens media et ses relations au fil du temps, mais pas d'un run à
#: l'autre.
RELIRE_DETAIL_GENIUS = timedelta(days=30)


@dataclass
class Lyrics:
    """Paroles d'un morceau (texte + synchro LRC + provenance).

    Sous-objet de `Track` (Phase 5). Champs renommés (le sous-objet porte déjà le
    contexte « lyrics ») : accès via `track.lyrics.text.text`, `.synced`, etc. Les
    colonnes DB gardent leurs noms (`lyrics`, `has_lyrics`, `lyrics_synced`…).
    """

    text: str | None = None  # Paroles complètes (colonne DB `lyrics`)
    present: bool = False  # Présence de paroles (colonne DB `has_lyrics`)
    scraped_at: datetime | None = None  # Date de récupération (colonne `lyrics_scraped_at`)
    source: str | None = None  # Provenance (colonne `lyrics_source`)
    synced: str | None = None  # LRC retenu LRCLIB>YTM (colonne `lyrics_synced`)
    synced_source: str | None = None  # colonne `lyrics_synced_source`
    synced_confidence: int | None = None  # colonne `lyrics_synced_confidence`
    # Drapeau « parental advisory » de Deezer (colonne `explicit_lyrics`, e19).
    # TRI-ÉTAT : None = jamais mesuré, False = Deezer dit que non. Ce n'est PAS
    # un texte — il n'y a rien à croiser avec les paroles de Genius.
    explicit: bool | None = None
    # « Genius dit que c'est un instrumental » (colonne `instrumental`, e27).
    # TRI-ÉTAT : None = jamais constaté, True = la page Genius l'affiche
    # (placeholder « This song is an instrumental »), False = des paroles ont
    # été trouvées. Distingue « pas de paroles PAR NATURE » d'un scrape raté —
    # sans lui, un interlude était compté en échec et re-scrapé à chaque run.
    instrumental: bool | None = None

    def a_chercher(self) -> bool:
        """Vrai s'il reste des paroles à aller chercher : ni texte en base, ni
        constat d'instrumental. SEUL prédicat « paroles manquantes » du projet
        (flux, sélection `--manquants`, GUI) — le dupliquer, c'est oublier le
        tri-état quelque part."""
        # Le TEXTE fait foi : `present` n'est que la colonne `has_lyrics`, qui
        # en dérive à l'écriture.
        return not self.instrumental and not (self.text or "").strip()

    def non_transcrites(self) -> bool:
        """La page Genius a été LUE et affichait « Lyrics for this song have yet
        to be transcribed » (constat daté, `source = SOURCE_NON_TRANSCRITES`)."""
        return self.source == SOURCE_NON_TRANSCRITES and not (self.text or "").strip()

    def page_genius_a_relire(self, maintenant: datetime | None = None) -> bool:
        """Faut-il (re)lire la PAGE Genius pour ses paroles ?

        `a_chercher()`, sauf si la page a été lue il y a moins de
        `RELIRE_NON_TRANSCRITES` et n'avait pas encore de paroles : sans ce
        constat daté, ~30 pages étaient re-crawlées à CHAQUE run (12 s de
        timeout chacune) et comptées en échec (2026-09-29). Le délai reste court
        parce que ces paroles ARRIVENT (souvent le jour de la sortie). Seul le
        scrape Genius le consulte : YTM continue de chercher le texte, un
        morceau sorti pouvant y avoir ses paroles."""
        if not self.a_chercher():
            return False
        if not self.non_transcrites() or not self.scraped_at:
            return True
        lu = self.scraped_at
        if isinstance(lu, str):
            try:
                lu = datetime.fromisoformat(lu)
            except ValueError:
                return True
        return (maintenant or datetime.now()) - lu >= RELIRE_NON_TRANSCRITES


@dataclass
class Certs:
    """Certifications d'un morceau (plus haute + listes détaillées).

    Sous-objet de `Track` (Phase 5). Renommé (`certs`) pour éviter la collision
    avec la liste `certifications` : accès via track.certs.level / .date /
    .entries … Les colonnes/JSON DB gardent leurs noms.
    """

    # Ces quatre champs sont DÉRIVÉS de `entries` (la plus haute certification),
    # recalculés à la lecture (track_mapper) comme à l'enrichissement
    # (certification_enricher) : AUCUN n'a de colonne DB. Seules `certifications`
    # et `album_certifications` (les listes JSON ci-dessous) sont persistées.
    has: bool = False  # y a-t-il au moins une certification ?
    level: str | None = None  # palier de la plus haute (entries[0])
    date: datetime | None = None  # date de la plus haute
    duration_days: int | None = None  # écart sortie→certif de la plus haute
    entries: list[dict[str, Any]] = field(default_factory=list)  # colonne `certifications`
    album_entries: list[dict[str, Any]] = field(default_factory=list)  # `album_certifications`
    # « Recalculé ce run, pas encore enregistré ». Posé par
    # `certification_enricher.apply_certifications`, effacé par
    # `TrackRepository.record_certifications`. Sert à distinguer une liste VIDE
    # parce qu'on a recalculé d'une liste vide parce que l'objet ne porte pas
    # l'information — `save_track` n'écrit plus ces colonnes, et un morceau qui
    # resterait marqué en fin de flux signale un enregistrement oublié.
    needs_write: bool = field(default=False, repr=False)

    # Écho (2026-09-21) : une certification obtenue par une VERSION du morceau
    # (un live, un Colors) reste la sienne ; le morceau souche en porte l'écho
    # — entrée `{"echo": True, "echo_de": <id>, "echo_titre": …}` — pour la fiche,
    # l'Analyse d'album et le pictogramme Timeline, jamais comptée.
    @property
    def reelles(self) -> list[dict[str, Any]]:
        return [e for e in self.entries if not e.get("echo")]

    @property
    def echos(self) -> list[dict[str, Any]]:
        return [e for e in self.entries if e.get("echo")]


@dataclass
class Media:
    """Images (pochette/vignette) et vidéo YouTube d'un morceau.

    Sous-objet de `Track` (Phase 5). Accès via track.media.<champ> ; noms alignés
    sur les colonnes DB (inchangées).
    """

    artwork_url: str | None = None  # URL de la pochette
    cover_path: str | None = None  # Pochette album/single/sample sur disque
    yt_thumbnail_path: str | None = None  # Vignette YouTube (shows/lives)
    youtube_video_kind: str | None = None  # 'clip'/'show'/'audio'/'unknown'
    youtube_video_views: int | None = None
    youtube_video_views_updated: datetime | None = None


@dataclass
class TrackSpotifyId:
    """UN identifiant Spotify d'un morceau (table `track_spotify_ids`, e23).

    Un morceau en a souvent plusieurs — le single et l'album, une réédition —
    et n'en garder qu'un faisait qu'« accepter un ID alternatif » revenait à
    écraser le précédent.

    `source` ∈ genius_media · kworb · scraper · manual · legacy — la provenance
    de l'ID. `is_primary` matérialise `tracks.spotify_id`, l'ID qu'on OUVRE et
    qu'on INTERROGE ; le verdict reste la colonne, ce drapeau n'en est que le
    reflet, maintenu par l'écrivain.

    ⚠️ Plusieurs IDs = plusieurs ÉDITIONS DU MÊME enregistrement, qui portent
    les MÊMES compteurs : on les RECONNAÎT toutes, on n'en SOMME jamais deux.

    Depuis e28 le pluriel a DEUX natures (`kind`) : l'ÉDITION ci-dessus, et la
    RENDITION — une autre prise du même morceau par l'artiste (« DKR - Bonus
    Track », « … - Unplugged »), reconnue par son titre Spotify (`label`) et
    portant son compteur PROPRE (`streams`, `daily_streams`, `streams_at`,
    mono-source Kworb), affiché après le total du morceau sans jamais y entrer.
    `Track.spotify_ids` ne liste que les éditions ; `spotify_id_entries` porte
    tout.
    """

    spotify_id: str = ""
    source: str | None = None
    is_primary: bool = False
    seen_at: datetime | None = None
    kind: str = "edition"
    label: str | None = None
    streams: int | None = None
    daily_streams: int | None = None
    streams_at: datetime | None = None
    #: e29 : la version a SA PROPRE fiche (id du morceau) — le souche garde
    #: l'indication, les streams vivent sur la fiche.
    variant_track_id: int | None = None

    @property
    def est_rendition(self) -> bool:
        return self.kind == "rendition"


@dataclass
class TrackVideo:
    """UNE vidéo YouTube d'un morceau (table `track_videos`, e20).

    Un morceau en a souvent deux — le clip et la version « audio » du canal
    « - Topic » — et n'en garder qu'une perdait les vues de l'autre. La clé est
    le `video_id` (11 caractères) et non l'URL : `youtu.be/X` et `watch?v=X`
    désignent la même vidéo, les sommer la compterait deux fois.

    `kind` ∈ clip · audio · show · unknown (`youtube_utils.classify_video_kind`).
    `source` ∈ genius_media · search_auto · ytm_album · manual — provenance du
    LIEN, qui décide de sa priorité.
    """

    video_id: str = ""
    url: str | None = None
    kind: str | None = None
    source: str | None = None
    views: int | None = None
    views_updated: datetime | None = None
    # Titre de la vidéo tel que YouTube le publie (e21). Il dit ce que la vidéo
    # COUVRE : « B.B. Jacques - Donjon & 2h22 » est un clip double légitime.
    title: str | None = None
    # Ce que la RECHERCHE a vu en la posant (e60) : `{"titre", "artistes",
    # "album"}` du résultat ytmusicapi — le verdict des vues comptées la
    # rejuge au score courant. None = inconnu (autre provenance, ou d'avant).
    recherche: dict | None = None
    # Durée de la vidéo elle-même, en secondes (e62) — pas celle de la fiche.
    # None = inconnue.
    duration: int | None = None
    # Chaîne de la vidéo (e63) : nom affiché et identifiant. None = inconnue.
    channel: str | None = None
    channel_id: str | None = None


@dataclass(eq=False)
class Track:
    """Représente un morceau musical"""

    id: int | None = None
    title: str = ""
    artist: Optional["Artist"] = None
    album: str | None = None
    release_date: datetime | None = None

    # Champs internes de marquage
    _album_from_api: bool = field(default=False, repr=False)
    # TRANSITOIRE (jamais en base) : l'album du hit Deezer de CE run, lu par le
    # pas de fin de run qui interroge la fiche album (`record_type`, e26).
    _deezer_album_id: int | None = field(default=None, repr=False)
    _release_date_from_api: bool = field(default=False, repr=False)
    # « Relations posées ce run, pas encore enregistrées » — pendant de
    # `Certs.needs_write` : `save_track` n'écrit plus la colonne `relationships`,
    # c'est `TrackRepository.record_relationships` qui le fait.
    _relationships_pending: bool = field(default=False, repr=False)
    # « Crédits de la page Genius relus ce run » : la page est celle de TOUTES
    # les lignes sœurs (même genius_id), `save_track` y remplace donc les
    # crédits `genius` au lieu de laisser l'union réinjecter les anciens.
    # Consommé et remis à False par ``save_track``.
    _credits_genius_frais: bool = field(default=False, repr=False)
    # Même chose pour Discogs : le disque relu vaut pour toutes les sœurs
    # (2026-10-10, *808s & Heartbreak* chez Kanye et Kid Cudi : chaque ligne
    # relue récupérait par l'union les crédits hors piste de l'autre).
    _credits_discogs_frais: bool = field(default=False, repr=False)
    # Parutions vues pendant le run. Consommées et vidées par ``save_track``.
    release_observations: list["ReleaseObservation"] = field(default_factory=list, repr=False)

    # IDs externes
    genius_id: int | None = None
    spotify_id: str | None = None
    # Tous les IDs Spotify connus du morceau (table `track_spotify_ids`, e23),
    # peuplés à la LECTURE, le principal d'abord. `spotify_ids` reste la liste
    # nue — c'est elle que la GUI affiche depuis toujours ; `spotify_id_entries`
    # y ajoute la provenance, seule capable de dire d'où vient un ID (la fiche
    # morceau la DEVINAIT jusqu'ici, et se trompait pour les 1 071 IDs de la base).
    spotify_ids: list[str] = field(default_factory=list)
    spotify_id_entries: list["TrackSpotifyId"] = field(default_factory=list)
    # IDs découverts CE RUN, pas encore écrits : pendant de `Certs.needs_write`.
    # `save_track` n'écrit pas `track_spotify_ids` (écrivain dédié) — c'est
    # `DataManager.record_pending` qui les verse, juste après.
    _spotify_ids_pending: list["TrackSpotifyId"] = field(default_factory=list, repr=False)
    discogs_id: int | None = None
    isrc: str | None = None  # International Standard Recording Code (pivot inter-sources)
    # Date de la dernière recherche d'ID Spotify MENÉE À TERME (e17). Sans
    # elle, un `spotify_id` vide ne dit pas si le morceau est absent de
    # Spotify ou si personne n'a jamais regardé.
    spotify_id_checked_at: str | None = None
    # Titre servi par la page de l'ID Spotify (« Titre • Artistes ») : dit
    # quelle VERSION l'ID désigne (détecteur `id_spotify_version`).
    spotify_page_title: str | None = None
    # Deezer (e19) : identifiant + lien de la page du morceau. Servent à
    # l'identification et à la vérification, comme les autres IDs externes.
    deezer_id: int | None = None
    # Dernier passage Deezer par morceau AYANT RÉPONDU (e41) — cf. e17.
    deezer_checked_at: str | None = None
    # Dernière lecture du détail Genius `/songs/{id}` AYANT RÉPONDU (e45).
    genius_detail_checked_at: str | None = None
    deezer_url: str | None = None
    # Apple Music (e43) : ID proposé par Genius et VÉRIFIÉ par iTunes, et date
    # de la dernière vérification qui a eu une réponse (retenu ou démenti).
    apple_music_id: str | None = None
    apple_music_checked_at: str | None = None

    # Métadonnées
    # Audio (BPM/key/mode + provenance) regroupé en sous-objet `audio` (Phase 5) :
    # accès via track.audio.<champ> (bpm, key, mode, musical_key…).
    audio: Audio = field(default_factory=Audio)
    duration: int | None = None  # En secondes
    # Source de la durée arbitrée (transitoire, posée par `apply_resolutions`) :
    # les écarts Deezer ne reconfrontent un lien qu'à une durée venue d'AILLEURS.
    duration_source: str | None = field(default=None, repr=False)
    #: Toutes les durées OBSERVÉES `{source: secondes}` (transitoire, mapper) :
    #: après un lien Deezer, `deezer` gagne l'arbitrage — c'est ici que survit
    #: la durée d'une autre source, seule à pouvoir contredire le lien.
    durations_observees: dict = field(default_factory=dict, repr=False)
    genre: str | None = None
    track_number: int | None = None
    #: « Genius référence un morceau pas encore sorti » (colonne `unreleased`,
    #: e34). TRI-ÉTAT : None = jamais constaté, True = inédit, False = sorti
    #: (une trace de plateforme le prouve). L'absence de marqueur ne vaut PAS
    #: « sorti » — Genius ne marque pas tout. Règles dans `src/utils/inedits`.
    unreleased: bool | None = None
    audio_features: dict[str, Any] | None = field(default_factory=dict)

    # Support des features
    # Tri-état (2026-09-25) : None = NON RENSEIGNÉ — `save_track` garde alors la
    # valeur en base (un `Track` neuf sauvé sur une fiche existante la
    # repassait en principal). False/True sont des affirmations et s'écrivent.
    is_featuring: bool | None = None
    featured_artists: str | None = None  # Liste des artistes en featuring
    primary_artist_name: str | None = None  # Nom de l'artiste principal si différent
    secondary_role: str | None = (
        None  # Rôle secondaire (ex: "Additional Voices") si l'artiste n'est ni primary ni feat — rempli = contribution secondaire
    )

    # Paroles (texte + synchro LRC + provenance) regroupées en sous-objet
    # `lyrics` (Phase 5) : accès via track.lyrics.text.text / .synced / .source …
    lyrics: Lyrics = field(default_factory=Lyrics)
    anecdotes: str | None = None  # Anecdotes et informations supplémentaires

    # Métadonnées supplémentaires
    popularity: int | None = None  # Nombre de vues sur Genius
    # Images (pochette/vignette) + vidéo YouTube regroupées en sous-objet `media`
    # (Phase 5) : accès via track.media.cover_path / .youtube_video_views …
    media: Media = field(default_factory=Media)

    # Crédits
    credits: list[Credit] = field(default_factory=list)

    # Relations « inspiré de » (amont) : samples/interpolations/cover_of/remix_of + trad FR
    # Chaque entrée : {type, title, artist, url[, year]}. Source : API Genius song_relationships
    # (`year` : sortie du morceau visé, depuis le 2026-11-20 ; `annees_relations`).
    relationships: list[dict[str, Any]] = field(default_factory=list)

    # URLs
    genius_url: str | None = None
    spotify_url: str | None = None
    youtube_url: str | None = None
    # Provenance du lien YouTube : 'genius_media' (API Genius, prioritaire)
    # ou 'search_auto' (recherche ytmusicapi persistée si confiance ≥ YOUTUBE_PERSIST_CONFIDENCE)
    youtube_url_source: str | None = None
    # 1 = album édité MANUELLEMENT (détaché via la vue Albums…) — l'API ne re-remplit pas
    album_override: int | None = None

    # Métadonnées système
    created_at: datetime = field(default_factory=datetime.now)
    updated_at: datetime = field(default_factory=datetime.now)
    last_scraped: datetime | None = None
    scraping_errors: list[str] = field(default_factory=list)
    # Observations FRAÎCHES du run d'enrichissement en cours (phase E5) — NON une
    # colonne : champ transitoire, vidé par save_track qui les upsert dans SA
    # transaction (triple écriture). Toujours vide après une lecture DB (le mapper
    # ne le peuple pas). Peuplé par les providers migrés `fetch()` (E5c-2).
    observations: list["Observation"] = field(default_factory=list, repr=False)

    # Signal transitoire d'EFFACEMENT audio (E7-D1) : posé par les chemins de
    # nettoyage (clear_track_data) pour que save_track
    # SUPPRIME les observations audio persistées (bpm/key/mode/…) dans SA
    # transaction — sinon la réconciliation les ressusciterait à la lecture. Non
    # une colonne ; toujours False après une lecture DB.
    clear_audio_observations: bool = field(default=False, repr=False)

    # Certifications (plus haute + listes détaillées) regroupées en sous-objet
    # `certs` (Phase 5) : accès via track.certs.level / .date / .entries …
    certs: Certs = field(default_factory=Certs)

    # Streams (Spotify via kworb.net + YouTube Music) regroupés en sous-objet
    # `streams` (Phase 5) : accès via track.streams.<champ>.
    streams: Streams = field(default_factory=Streams)

    # Vidéos YouTube connues du morceau (e20). Peuplée à la LECTURE par
    # `get_artist_tracks` ; écrite par l'écrivain dédié
    # `TrackRepository.record_track_videos`, jamais par `save_track`.
    videos: list[TrackVideo] = field(default_factory=list)

    # D'où ce morceau arrive-t-il dans la discographie AFFICHÉE (lot 3) : None
    # s'il est à l'artiste, sinon le nom de la formation qui l'apporte. Champ
    # TRANSITOIRE — aucune colonne, il décrit une LECTURE et non le morceau, et
    # le même morceau est « via IAM » chez Shurik'N et rien du tout chez IAM.
    via_group: str | None = field(default=None, repr=False)
    # « L'artiste affiché est MEMBRE de la formation qui signe ce morceau »
    # (posé par `discographie_reunie`, jamais en base). Un rôle secondaire dit
    # « il n'est ni l'auteur ni l'invité, il a juste une petite contribution » —
    # ce qui devient FAUX quand il est membre du groupe : sa présence est déjà
    # expliquée par son appartenance, et le marqueur sous-entendrait le
    # contraire. La donnée reste intacte, seul son AFFICHAGE est levé.
    membre_de_la_formation: bool = field(default=False, repr=False)
    # Qui signe les disques de ce morceau : `(titre, crédit)`, posé au chargement
    # (`get_artist_tracks`), jamais en base sous cette forme. `participation` y lit
    # si le morceau d'un autre est sur un disque de l'artiste (2026-11-07).
    signatures_disque: list = field(default_factory=list, repr=False)
    # Les formations de l'artiste de la ligne (groupes, collectifs), posées au même
    # chargement : `participation` y lit qu'un disque cosigné avec l'une d'elles est
    # celui du collectif, même pour un appelant qui ne les lui passe pas (2026-11-10).
    formations_artiste: tuple = field(default=(), repr=False)
    #: Les seuls GROUPES confirmés parmi elles (jamais un collectif), posés au même
    #: chargement : une vidéo au nom du groupe peut être celle de la fiche de son
    #: membre (`vues_comptees.recherche_valide`, 2026-12-22).
    groupes_artiste: tuple = field(default=(), repr=False)
    #: Alias CONFIRMÉS de l'artiste trop courts pour être un nom de recherche
    #: (« Ye » de Kanye West, « Em » d'Eminem : `ALIAS_LETTRES_MIN`), posés au
    #: chargement : ils ne valent que par ÉGALITÉ avec l'interprète de la fiche.
    alias_courts: tuple = field(default=(), repr=False)
    # Durées des ÉDITIONS de la fiche (`track_editions`), posées par les lecteurs
    # qui les jugent (`ecarts_deezer.discographie_de_classement`, le contexte du
    # panneau) ; jamais en base sous cette forme.
    durees_editions: tuple = field(default=(), repr=False)

    def _identity(self) -> tuple:
        """Clé d'identité métier d'un morceau.

        Le `genius_id` prime : deux objets Track qui partagent le même
        `genius_id` désignent le MÊME morceau, même si les autres champs
        diffèrent (ex. version re-scrapée avec des paroles à jour). À défaut de
        `genius_id`, on retombe sur `(titre, nom d'artiste)`. Le discriminant en
        tête empêche un morceau « avec genius_id » d'être jugé égal à un
        morceau « sans genius_id » (garantit la cohérence __eq__/__hash__).
        """
        if self.genius_id is not None:
            return ("genius_id", self.genius_id)
        return ("title_artist", self.title, self.artist.name if self.artist else None)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Track):
            return NotImplemented
        return self._identity() == other._identity()

    def __hash__(self) -> int:
        return hash(self._identity())

    def add_credit(self, credit: Credit):
        """Ajoute un crédit au morceau. Un crédit déjà là (même nom, rôle,
        détail) n'est pas doublé, mais la source qui le redonne est GARDÉE en
        confirmation (`Credit.confirmations`, 2026-11-23) ; et un crédit HÉRITÉ
        cède la place à la source directe qui le donne."""
        for i, existing in enumerate(self.credits):
            if (
                existing.name == credit.name
                and existing.role == credit.role
                and existing.role_detail == credit.role_detail
            ):
                if _est_heritage(existing.source) and not _est_heritage(credit.source):
                    if credit.genius_artist_id is None:
                        credit.genius_artist_id = existing.genius_artist_id
                    self.credits[i] = credit
                else:
                    existing.confirmer_par(credit)
                return
        self.credits.append(credit)

    # `update_release_date` a été RETIRÉE le 2026-09-23. Elle gardait « la date
    # la plus ancienne, toutes sources confondues » — une règle que le lot 3 a
    # SUPPLANTÉE et, surtout, CONTREDITE : la date retenue est désormais la plus
    # PRÉCISE (`reconcile.resoudre_date_de_sortie`), l'antériorité ne tranchant
    # qu'entre éditions d'une même source (`_DATES_PAR_EDITION`). Elle n'avait
    # plus aucun appelant, ici ni dans `therapie_studio` — la laisser invitait à
    # l'appeler et à défaire le verdict du moteur.

    def get_credits_by_role(self, role: CreditRole) -> list[Credit]:
        """Retourne tous les crédits d'un rôle spécifique."""
        return [c for c in self.credits if c.role == role]

    def get_producers(self) -> list[str]:
        """Retourne la liste des producteurs (tous types confondus)."""
        return [c.name for c in self.credits if c.role in _PRODUCER_ROLES]

    def get_writers(self) -> list[str]:
        """Retourne la liste des auteurs (tous types confondus)."""
        return [c.name for c in self.credits if c.role in _WRITER_ROLES]

    # Méthode pour calculer la durée d'obtention
    def calculate_certification_duration(self) -> int | None:
        """Durée (jours) sortie→plus haute certif, POSÉE sur
        `certs.duration_days` (valeur DÉRIVÉE, aucune colonne DB).

        La valeur est toujours réécrite — y compris à None quand une date
        manque, est illisible ou mélange aware/naive. L'ancienne version rendait
        None AVANT d'effacer le champ : une date devenue illisible laissait alors
        la durée d'un état précédent (fantôme).
        """
        from src.utils.dates import parse_flexible

        cert_date = parse_flexible(self.certs.date)
        rel_date = parse_flexible(self.release_date)
        duration = None
        if cert_date is not None and rel_date is not None:
            try:
                jours = (cert_date - rel_date).days
                duration = jours if jours >= 0 else None
            except TypeError:
                # Mélange aware/naive (une date ISO avec 'Z', l'autre non)
                duration = None
        self.certs.duration_days = duration
        return duration

    def certification_milestone_durations(self) -> list[tuple[str, int]]:
        """Délai (jours) sortie→certif pour chaque palier IMPORTANT atteint.

        Un couple `(palier, jours)` par palier de base (Or, Platine, Diamant —
        hors multiplicateurs) présent dans `certifications`, à la date la PLUS
        ANCIENNE où le morceau l'a atteint. Paliers absents, sans date de sortie
        ou aux dates illisibles : ignorés.
        """
        from src.utils.dates import parse_flexible

        rel_date = parse_flexible(self.release_date)
        if rel_date is None:
            return []

        out: list[tuple[str, int]] = []
        for level in ("Or", "Platine", "Diamant"):
            dates = [
                d
                for c in self.certs.reelles
                if c.get("certification") == level
                and (d := parse_flexible(c.get("certification_date"))) is not None
            ]
            if not dates:
                continue
            try:
                days = (min(dates) - rel_date).days
            except TypeError:
                # Mélange aware/naive (une date ISO avec 'Z', l'autre non)
                continue
            if days >= 0:
                out.append((level, days))
        return out

    @property
    def producers(self):
        """Propriété pour la compatibilité avec l'interface - retourne get_producers()"""
        return self.get_producers()

    @property
    def writers(self):
        """Propriété pour la compatibilité avec l'interface - retourne get_writers()"""
        return self.get_writers()

    @property
    def featured_artists_list(self):
        """Les invités : les crédits « Featured Artist », SEULE source à lire.

        La colonne `featured_artists` n'est plus écrite depuis des mois : 45 fiches
        sur 21 569 à invités, toutes redites par leurs crédits (A9, 2026-12-23). Elle
        ne sert que de repli à une fiche sans crédits chargés."""
        noms = [c.name for c in self.get_credits_by_role(CreditRole.FEATURED) if c.name]
        if noms or not self.featured_artists:
            return list(dict.fromkeys(noms))
        return [a.strip() for a in self.featured_artists.split(",") if a.strip()]

    def has_complete_credits(self) -> bool:
        """Vérifie si les crédits semblent complets.

        Complet = au moins 2 crédits musicaux ET au moins un producteur OU auteur.
        """
        music_credits = self.get_music_credits()
        if len(music_credits) < 2:
            return False
        return bool(self.get_producers()) or bool(self.get_writers())

    def personne_presente(self, noms: set[str]) -> bool:
        """Cette personne figure-t-elle au générique de CE morceau ?

        « Présente » au sens du lot 3 : à l'écriture, à la production ou à la
        performance (`ROLES_DE_PRESENCE`) — pas au mixage, pas au label. C'est
        ce qui décide si un morceau de COLLECTIF entre dans la discographie d'un
        de ses membres.

        `noms` : le nom de la personne ET ses alias connus, en clair. Le
        rapprochement se fait par MOTS ENTIERS, ce qui est indispensable ici :
        un crédit peut être une liste (« S.Pri Noir, Eazy Dew, 3010, Josman »)
        où il faut reconnaître un nom sans qu'« IAM » ne matche « Williams ».

        Ce que la règle rate ASSUME de le rater : un morceau où la personne joue
        sans être créditée reste invisible. Mieux vaut une discographie
        incomplète qu'une discographie inventée — et le crédit manquant est un
        défaut de source, réparable par un ré-enrichissement.
        """
        # Import LOCAL : `src/utils/__init__` charge DataManager/DataEnricher,
        # qui importent Track — un import module-niveau reboucle (cf. l'en-tête).
        from src.utils.title_matching import names_match_as_words

        if not noms:
            return False
        for credit in self.credits:
            if credit.role in ROLES_DE_PRESENCE and any(
                names_match_as_words(nom, credit.name) for nom in noms
            ):
                return True
        for champ in (*self.featured_artists_list, self.primary_artist_name):
            if champ and any(names_match_as_words(nom, champ) for nom in noms):
                return True
        return False

    def get_music_credits(self) -> list[Credit]:
        """Retourne les crédits musicaux (tout ce qui n'est pas un crédit vidéo)."""
        video_credits = self.get_video_credits()
        return [c for c in self.credits if c not in video_credits]

    def get_video_credits(self) -> list[Credit]:
        """Retourne les crédits vidéo (rôles vidéo explicites + OTHER par mots-clés)."""
        video_credits = [c for c in self.credits if c.role in _VIDEO_ROLES]

        # Rôles OTHER dont le détail évoque un métier vidéo, hors faux positifs
        for credit in self.credits:
            if credit.role != CreditRole.OTHER or not credit.role_detail:
                continue
            detail = credit.role_detail.lower()
            is_video = any(keyword in detail for keyword in _VIDEO_KEYWORDS)
            is_music = any(exclusion in detail for exclusion in _MUSIC_EXCLUSIONS)
            if is_video and not is_music and credit not in video_credits:
                video_credits.append(credit)

        return video_credits

    def get_display_title(self) -> str:
        """Retourne le titre à afficher (le titre contient déjà « feat. » le cas échéant)."""
        return self.title

    def get_display_artist(self) -> str:
        """Retourne l'artiste à afficher (principal si featuring)"""
        if self.is_featuring:
            # Pour les features : retourner l'artiste principal si disponible
            if self.primary_artist_name:
                return self.primary_artist_name
            # Sinon, extraire l'artiste principal du titre s'il contient "feat."
            if " feat. " in self.title:
                # Le titre est probablement "ArtistePrincipal - Titre feat. ArtisteCherché"
                parts = self.title.split(" feat. ")
                if len(parts) > 1:
                    # Extraire l'artiste principal du début
                    artist_and_title = parts[0]
                    if " - " in artist_and_title:
                        return artist_and_title.split(" - ")[0].strip()
            return "Artiste principal inconnu"

        # Pour les morceaux principaux
        return self.artist.name if self.artist else "Unknown"

    def to_dict(self) -> dict:
        """Convertit le morceau en dictionnaire - VERSION AVEC SÉPARATION VIDÉO ET PAROLES"""
        is_featuring = bool(self.is_featuring)

        music_credits = self.get_music_credits()
        video_credits = self.get_video_credits()

        # Informations sur les paroles
        if self.lyrics.text:
            lyrics_info = {
                "has_lyrics": True,
                "lyrics_word_count": len(self.lyrics.text.split()),
                "lyrics_char_count": len(self.lyrics.text),
                "lyrics_scraped_at": (
                    self.lyrics.scraped_at.isoformat() if self.lyrics.scraped_at else None
                ),
                "lyrics_source": self.lyrics.source,
                "has_synced_lyrics": bool(self.lyrics.synced),
                "lyrics_synced_source": self.lyrics.synced_source,
                "lyrics_synced_confidence": self.lyrics.synced_confidence,
                "instrumental": self.lyrics.instrumental,
            }
        else:
            lyrics_info = {
                "has_lyrics": False,
                "lyrics_word_count": 0,
                "lyrics_char_count": 0,
                "lyrics_scraped_at": None,
                "instrumental": self.lyrics.instrumental,
            }

        return {
            "id": self.id,
            "title": self.title,
            "display_title": self.get_display_title(),
            "artist": self.artist.name if self.artist else None,
            "display_artist": self.get_display_artist(),
            "album": self.album,
            "track_number": self.track_number,
            "release_date": self.release_date.isoformat() if self.release_date else None,
            "genius_id": self.genius_id,
            "spotify_id": self.spotify_id,
            "discogs_id": self.discogs_id,
            "isrc": self.isrc,
            "relationships": self.relationships or [],
            "bpm": self.audio.bpm,
            "bpm_alt": self.audio.bpm_alt,
            "bpm_source": self.audio.bpm_source,
            "bpm_confidence": self.audio.bpm_confidence,
            "key_mode_source": self.audio.key_mode_source,
            "reccobeats_resolution": self.audio.reccobeats_resolution,
            "duration": self.duration,
            "genre": self.genre,
            "is_featuring": is_featuring,
            "featured_artists": self.featured_artists,
            "primary_artist_name": self.primary_artist_name,
            "secondary_role": self.secondary_role,
            "popularity": self.popularity,
            "artwork_url": self.media.artwork_url,
            # Chantier « Media » : chemins d'images + vidéo YouTube
            "cover_path": self.media.cover_path,
            "yt_thumbnail_path": self.media.yt_thumbnail_path,
            "youtube_video_kind": self.media.youtube_video_kind,
            "youtube_video_views": self.media.youtube_video_views,
            # Informations paroles
            **lyrics_info,
            # ✅ SÉPARATION DES CRÉDITS
            "music_credits": [c.to_dict() for c in music_credits],
            "video_credits": [c.to_dict() for c in video_credits],
            "all_credits": [c.to_dict() for c in self.credits],  # Garde la compatibilité
            # Statistiques
            "music_credits_count": len(music_credits),
            "video_credits_count": len(video_credits),
            "total_credits_count": len(self.credits),
            "has_complete_credits": self.has_complete_credits(),
            "genius_url": self.genius_url,
            "spotify_url": self.spotify_url,
            "youtube_url": self.youtube_url,
            "youtube_url_source": self.youtube_url_source,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "last_scraped": self.last_scraped.isoformat() if self.last_scraped else None,
            "scraping_errors": self.scraping_errors,
        }

    # (Méthode GUI _start_lyrics_scraping supprimée le 2026-07-10 : code d'interface
    # copié par erreur dans le modèle — cf. AUDIT.md §3.3. La fonctionnalité vit
    # dans src/gui/workers/scraping.py.)

    def add_spotify_id(self, new_id: str, source: str | None = None) -> bool:
        """Ajoute un Spotify ID à la liste (sans doublons) et le marque à écrire.

        Le marquage est ce qui manquait : la liste existait, était testée et
        affichée par la GUI, mais aucune table ne la portait — elle mourait au
        `save_track`. `_spotify_ids_pending` la fait vivre jusqu'à
        `DataManager.record_pending`, comme `Certs.needs_write` pour les
        certifications.

        Returns:
            bool: True si l'ID a été ajouté, False s'il existait déjà
        """
        if not new_id:
            return False

        # Éviter les doublons
        if new_id in self.spotify_ids:
            return False

        # Ajouter le nouvel ID
        self.spotify_ids.append(new_id)
        self._spotify_ids_pending.append(TrackSpotifyId(spotify_id=new_id, source=source))

        # Mettre à jour spotify_id (compatibilité)
        if not self.spotify_id:
            self.spotify_id = new_id

        return True

    def detail_genius_a_lire(self, maintenant: datetime | None = None) -> bool:
        """Faut-il (re)lire le détail Genius `GET /songs/{id}` (album, media,
        relations, crédits provisoires) ?

        SEUL prédicat, pour le prefill de l'import ET la passe des feats de
        l'enrichissement. Sans constat daté, « il manque quelque chose » restait
        vrai pour toujours : la plupart des morceaux n'ont aucune relation, ou ne
        sont pas sur Spotify — mesuré le 2026-10-10, garde ouverte pour 10 010
        fiches sur 11 368 à CHAQUE run discographie, et une seconde fois pour
        les feats à l'enrichissement. Un détail lu il y a moins de
        `RELIRE_DETAIL_GENIUS` a dit ce que Genius savait.
        """
        if not self.genius_id:
            return False
        lu = self.genius_detail_checked_at
        if lu:
            try:
                lu = datetime.fromisoformat(lu) if isinstance(lu, str) else lu
            except ValueError:
                lu = None
            if lu and (maintenant or datetime.now()) - lu < RELIRE_DETAIL_GENIUS:
                return False
        return (
            (not self.album and not self.album_override)
            or not self.spotify_id
            or not self.youtube_url
            or self.youtube_url_source == "search_auto"
            or not self.relationships
        )

    def get_all_spotify_ids(self) -> list[str]:
        """Retourne tous les Spotify IDs du track (legacy + liste, sans doublons)."""
        ids = []
        if self.spotify_id:
            ids.append(self.spotify_id)
        for sid in self.spotify_ids:
            if sid not in ids:
                ids.append(sid)
        return ids
