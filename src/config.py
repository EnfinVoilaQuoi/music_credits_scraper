"""Configuration centralisée du projet.

Config typée et validée via **pydantic-settings**. Les valeurs viennent des
variables d'environnement Windows (prioritaires) puis du fichier ``.env``
(fallback) — même sémantique qu'avant (``override=False``).

Règle : ne plus écrire de valeur applicative « en dur » ici. Pour ajouter un
réglage, déclarer un **champ typé** dans :class:`Settings` (validé au démarrage :
un champ invalide fait crasher au lancement, pas un ``None`` silencieux trois
couches plus loin). Les constantes module-niveau historiques
(``GENIUS_API_KEY``, ``DELAY_BETWEEN_REQUESTS``, ``LOG_LEVEL``…) restent exposées
pour compatibilité : elles sont désormais dérivées de l'objet ``settings``.
"""

from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Chemins du projet — dérivés du code source, jamais de l'environnement.
BASE_DIR = Path(__file__).parent.parent
DATA_DIR = BASE_DIR / "data"
ARTISTS_DIR = DATA_DIR / "artists"
LOGS_DIR = DATA_DIR / "logs"
# Chantier « Media » : images téléchargées (photos d'artistes, covers, vignettes
# YouTube). Sous-dossiers dédiés par catégorie. Contenu gitignoré (data/images/*).
IMAGES_DIR = DATA_DIR / "images"
ARTIST_IMAGES_DIR = IMAGES_DIR / "artistes"
COVER_IMAGES_DIR = IMAGES_DIR / "covers"
VIGNETTE_IMAGES_DIR = IMAGES_DIR / "vignettes"
# Photos The BACKPACKERZ (usage autorisé avec citation) : un dossier par artiste,
# avec son sidecar `credits.json` — cf. `src/utils/backpackerz_photos.py`.
BACKPACKERZ_IMAGES_DIR = IMAGES_DIR / "backpackerz"
# Caches des sources (JSON reconstructibles). Sous `data/`, que le worktree figé
# d'un lot partage par sa jonction : à la racine du code, chaque lot repartait de
# caches vides et les perdait avec son worktree (2026-12-23).
CACHES_DIR = DATA_DIR / "caches"
ENV_FILE = BASE_DIR / ".env"

# Charger .env comme FALLBACK sans écraser les variables Windows (override=False) :
# Windows reste prioritaire. On garde load_dotenv EN PLUS de pydantic-settings car
# plusieurs modules lisent des clés directement via os.getenv (MUSIXMATCH_*,
# GENIUS_CDP_URL, SCRAPER_BROWSER_CHANNEL, DISCOGS_USER_TOKEN…) : elles doivent
# rester injectées dans os.environ.
load_dotenv(ENV_FILE, override=False)

# Créer les dossiers s'ils n'existent pas
ARTISTS_DIR.mkdir(parents=True, exist_ok=True)
LOGS_DIR.mkdir(parents=True, exist_ok=True)
for _img_dir in (ARTIST_IMAGES_DIR, COVER_IMAGES_DIR, VIGNETTE_IMAGES_DIR, BACKPACKERZ_IMAGES_DIR):
    _img_dir.mkdir(parents=True, exist_ok=True)

_VALID_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}


class Settings(BaseSettings):
    """Réglages applicatifs typés (env Windows prioritaire, ``.env`` en fallback)."""

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",  # .env contient des clés hors Settings (MUSIXMATCH_*, GENIUS_CDP_URL…)
    )

    # --- Clés API (optionnelles : l'app démarre sans, mais la source liée est inactive) ---
    genius_api_key: str | None = None
    discogs_token: str | None = None
    last_fm_api_key: str | None = None
    spotify_client_id: str | None = None
    spotify_client_secret: str | None = None
    getsongbpm_api_key: str | None = None
    youtube_api_key: str | None = None  # optionnel, fallback sur ytmusicapi

    # --- Application ---
    debug: bool = False
    log_level: str = "INFO"  # piloté par l'env LOG_LEVEL (fin du « DEBUG » en dur)
    # Dossier de la sauvegarde VERSIONNÉE des décisions humaines (refus,
    # acceptations, corrections, décisions Kworb, verdicts de revue), écrite en
    # fin de run CLI et par `scripts/exporter_decisions.py` (décision
    # utilisateur 2026-10-19 : elles vivent en base, hors git). Vide → aucun
    # export automatique. Un chemin relatif part de la racine du dépôt. Le dépôt
    # public ne connaît aucun autre dépôt : le chemin vient de l'environnement.
    decisions_dir: str = ""
    # Dossier des copies du BRUT (`data/brut/brut.db`, ~21 Go) : aucune autre
    # sauvegarde ne le couvre, et la lecture PRÉCÉDENTE d'une page ne se
    # reconstruit pas (2026-10-20). Copie QUOTIDIENNE en fin de run CLI, les 2
    # dernières gardées plus une d'environ une semaine (`src/persistence/brut_sauvegarde.py`). Idéalement un
    # AUTRE disque que `data/`. Vide → aucune copie (et le run le dit).
    brut_backup_dir: str = ""
    brut_backup_jours: int = 1
    # Copie HORS DISQUE des sauvegardes de `music_credits.db` (`data/backups/`,
    # toutes sur le disque de la base) : la dernière de chaque jour sur 7 jours
    # + la dernière de chaque semaine sur 4 (`src/utils/sauvegardes_hors_disque`),
    # en fin de run CLI. Vide → aucune copie.
    base_backup_externe_dir: str = ""
    # Le data/ RÉEL à lire depuis un worktree git (dont data/ est vide) : brut,
    # pages désactivées, en LECTURE SEULE (`src/utils/donnees_lues.py`). Vide →
    # le data/ du code ; dans un worktree sans brut, sa lecture lève (2026-11-23 :
    # une mesure y lisait un brut vide en silence). Relatif → depuis la racine.
    donnees_lues_dir: str = ""

    # --- Scraping ---
    selenium_timeout: int = 30  # secondes
    max_retries: int = 3
    delay_between_requests: float = 1.0  # secondes
    # API Deezer : 50 requêtes par 5 s admises. À 1 s, l'étape identité y passait 58 h
    # en 30 jours (173 700 requêtes à 1,2 s, aucun quota dépassé, 2026-12-23).
    deezer_delay: float = 0.15  # secondes
    # Attente d'un défi Cloudflare en fenêtre visible : 0 = sans limite (un humain le
    # résout). Un lot la borne (`scripts/lot_runs.py`) : personne n'est devant l'écran.
    fenetre_visible_max_s: int = 0
    # Pages Genius de l'étape crédits : en fenêtre hors de l'écran (False) ou sans
    # fenêtre (True). Mesuré le 2026-11-30 : sans fenêtre, le cookie Cloudflare ne
    # tient pas (défi une page sur deux, ~170 s chacun) ; en fenêtre, un seul défi
    # puis 5 pages sur 5 en 5 à 7 s.
    genius_crawl_headless: bool = False
    # Pages Genius par le VRAI Chrome de debug (route CDP, `cdp_chrome`, comme
    # Ultratop), lancé s'il ne tourne pas ; repli sur la fenêtre patchright s'il ne
    # répond pas. Mesuré le 2026-12-05 : 24 pages sur 24 en 2 h 46, 1 à 8 s, aucun
    # défi à lever, le cookie Cloudflare renouvelé seul à chaque passage.
    genius_crawl_cdp: bool = True

    # --- Genius API ---
    genius_timeout: int = 30
    genius_retries: int = 2
    genius_sleep_time: float = 0.5

    # --- Interface ---
    window_width: int = 1200
    window_height: int = 800
    theme: str = "dark"  # "dark" ou "light"

    # --- YouTube ---
    youtube_quota_limit: int = 10000
    youtube_cache_ttl_hours: int = 24
    youtube_auto_select_album_tracks: bool = True
    youtube_verify_official_channels: bool = True
    youtube_confidence_threshold: float = 0.85  # seuil auto-sélection
    youtube_persist_confidence: float = 0.90  # seuil pour PERSISTER un lien trouvé par recherche

    # --- Spotify ID : plancher de pertinence du scraper ---
    # CALIBRÉ sur données le 2026-09-09, jamais au jugé (36 requêtes réelles,
    # chaque identifiant retenu confronté à l'oracle embed) :
    #
    #   score ≥ 0,80  →  15 identifiants, 0 faux
    #   score = 0,60  →   1 juste, 3 faux        (zone grise)
    #   score ≤ 0,50  →   0 juste, 16 faux
    #
    # 0,60 est le seul plancher qui écarte les faux SANS perdre un seul
    # identifiant juste : à 0,70 on en perd un, à 0,50 on garde 14 faux.
    # YouTube avait son seuil depuis toujours ; ce chemin-là n'en avait aucun,
    # et rendait donc `found_tracks[0]` quel que fût son score.
    spotify_id_min_relevance: float = 0.60

    # --- Musixmatch : fenêtre de repos après un jeton refusé ---
    # `token.get` est l'endpoint que Musixmatch bride le plus par IP. Quand il
    # cesse de rendre un jeton utilisable, insister ne sert à rien : chaque
    # morceau rejouait DEUX requêtes de plus sur une IP déjà bridée, et un
    # WARNING par morceau. On cesse d'interroger la source pendant ce délai,
    # puis on reprend seul — jamais de disjoncteur définitif, la source doit
    # pouvoir revenir dans le même run. 0 désactive la mise au repos.
    musixmatch_token_cooldown_s: int = 600
    # Hôte FERMÉ : HTTP 403 du répartiteur (`awselb`, page HTML), mesuré le
    # 2026-11-26 sur toute adresse de `apic.musixmatch.com`, jeton ou non, quel
    # que soit le client. Ce n'est pas un jeton à refaire : un blocage de l'IP,
    # qui ne se lève pas en 10 min. Repos long, jamais de contournement.
    musixmatch_hote_ferme_repos_s: int = 24 * 3600
    # Transport. Mesuré le 2026-09-23 : le client `web-desktop-app-v1.0` (celui
    # de syncedlyrics, YTubic, lyrics-api…) ne rend plus que le jeton LEURRE sur
    # notre IP (56 zéros), le client iOS rend un vrai jeton et de vraies paroles.
    # Réglable pour pouvoir basculer sans toucher au code le jour où il tombe.
    musixmatch_app_id: str = "mac-ios-v2.0"
    musixmatch_api_base: str = "https://apic.musixmatch.com/ws/1.1"
    # Plancher entre deux `token.get`, tous process confondus (horloge stockée
    # dans le fichier du jeton) : un second appel dans la minute est refusé en
    # 401 `captcha` — c'est la FRÉQUENCE de cet appel que Musixmatch bride.
    musixmatch_token_get_min_interval_s: int = 300
    # Absence constatée (Musixmatch répond, sans synchro pour ce morceau) : pas
    # de nouvelle demande avant ce délai. Mesuré : 2 synchros sur 30 morceaux
    # candidats, les deux tiers ne sont pas du tout chez Musixmatch — les
    # redemander à chaque run ne rapporte rien.
    musixmatch_absent_retry_days: int = 30

    # --- Désambiguïsation canal YTM (gate d'identité, update_ytmusic) ---
    # Un canal inféré/recherché est jugé suspect (→ abort sans écriture) si trop
    # peu de titres communs avec la base, ou ratio faible SANS album commun.
    ytm_identity_min_matched: int = 2  # plancher de titres YTM communs avec la base
    ytm_identity_min_ratio: float = 0.3  # part min des titres YTM retrouvés en base
    #: Un disque ancien du canal ne change pas de pistes : relu au bout de ce délai.
    ytm_disque_relecture_jours: int = 90

    # --- ReccoBeats : péremption du cache NÉGATIF ---
    # Un Spotify ID / ISRC inconnu de ReccoBeats est mémorisé comme tel. Sans
    # péremption, une absence serait figée pour toujours ; sans lecture du tout
    # (le cas jusqu'au 2026-09-04), l'ID était re-demandé à CHAQUE passage — 164
    # entrées sur 930 dans le cache réel. Un mois est le compromis : le catalogue
    # ReccoBeats bouge lentement, mais un morceau ajouté finit par être repêché.
    reccobeats_not_found_ttl_days: int = 30
    # --- Spotify par les requêtes internes du lecteur web (2026-11-20) ---
    # Délai de GARDE d'un appel `spotify_pathfinder` (relances de SpotAPI
    # comprises) : après un 429, SpotAPI met l'hôte en pause jusqu'à son
    # `Retry-After`, plafonné à une HEURE — sans borne, un run attendrait.
    spotify_pathfinder_delai_s: float = 60.0
    # La passe Spotify de l'étape streams lit les requêtes internes d'abord, les
    # pages du navigateur en repli (`spotify_pathfinder_scraper`). Mêmes
    # observations `spotify_web` ; à False, les pages seules (l'ancien chemin).
    # Activée après simulation (`scripts/simuler_spotify_pathfinder.py`,
    # 2026-11-20 : 200 / 200 pistes, compteurs × 1,0001 à 1,19 = la croissance
    # depuis le relevé, aucun en baisse, durées identiques à la seconde ; 40 / 40
    # totaux d'album recalculés, médiane × 1,002 ; aucun échec).
    spotify_streams_par_pathfinder: bool = True
    # Délai pendant lequel une source qui a RÉPONDU « rien » pour un morceau
    # n'est pas redemandée hors mode forcé (`source_track_absences`, e46). Même
    # valeur que les mémoires d'absence existantes (ReccoBeats, Musixmatch,
    # relecture Genius) : un mois.
    delai_absence_jours: int = 30
    # « Pas sur Spotify / Deezer / Apple » (`*_checked_at`) : un constat qui
    # EXPIRE, jamais définitif (décision utilisateur 2026-10-12) — un catalogue
    # peut arriver des années après (litige avec un label, MC Solaar). 30 j si
    # la sortie a moins d'un an (les distributeurs mettent en ligne en retard),
    # 180 j sinon (~3 300 introuvables partout : freestyles, lives, leaks).
    delai_constat_sortie_recente_jours: int = 30
    delai_constat_jours: int = 180
    fenetre_sortie_recente_jours: int = 365
    # Page titre Spotify LUE sans compteur (Spotify n'affiche pas un petit
    # compteur) : constat daté (`CLE_SANS_COMPTEUR`), page rouverte à son
    # expiration seulement — un morceau récent a plus de chances de passer le
    # seuil (décision utilisateur 2026-11-15) : 30 j sous un an, 90 j sous
    # trois ans, 180 j au-delà ou date inconnue.
    delai_sans_compteur_recent_jours: int = 30
    delai_sans_compteur_jours: int = 90
    delai_sans_compteur_ancien_jours: int = 180
    fenetre_sans_compteur_ancien_jours: int = 3 * 365

    # --- Streams Spotify : qui écrit la colonne, et à quel rythme scraper ---
    # `streams_master` désigne la source qui écrit `tracks.spotify_streams` ;
    # l'autre ne pose que son observation. La priorité vit ICI et NULLE PART
    # ailleurs : ni en dur dans un updater, ni déduite de l'ordre des appels du
    # worker. C'est ce qui rend la bascule triviale — et réversible — le jour où
    # la comparaison des deux sources tranchera. Les deux updaters restent
    # symétriques et ignorants de qui est maître.
    streams_master: Literal["kworb", "spotify_web"] = "kworb"
    # Le scrape Spotify coûte UNE PAGE PAR MORCEAU (aucune page ne rend un album
    # d'un coup, mesuré le 2026-09-04) : sans plafond, un gros catalogue ferait
    # un run interminable. Le rattrapage s'étale sur plusieurs sessions.
    spotify_web_max_pages_per_run: int = 120
    # Péremption d'un compteur : en deçà, on ne redépense pas une page. Vaut pour
    # toute observation `spotify_web`, quel que soit le run qui l'a écrite — une
    # valeur récoltée sur la page d'un autre artiste compte comme fraîche.
    spotify_web_freshness_days: int = 14
    # Mode léger (page artiste seule) : les morceaux qui ont un ID Spotify et
    # AUCUN stream (sous le plancher Kworb de 100 000) sont visités quand même,
    # sous ce plafond — 881 mesurés le 2026-09-23, le rattrapage s'étale.
    spotify_web_pages_sans_stream: int = 40
    # Les mêmes plafonds pour les REQUÊTES internes (`spotify_pathfinder`),
    # DISTINCTS de ceux des pages (décision utilisateur 2026-11-20) : un seul
    # réglage relevé pour les requêtes laisserait un repli massif ouvrir autant de
    # pages. Les pages du repli restent sous `spotify_web_max_pages_per_run`.
    # 360 et 120 jusqu'au 2026-12-22, calculés sur ~4 s par requête ; mesuré sur
    # cinq runs coupés : 0,4 à 0,55 s. Le plafond n'est plus qu'un cran d'arrêt
    # (~25 min) : le plus gros artiste de la base a 1 143 fiches à ID Spotify.
    spotify_pathfinder_max_requetes_par_run: int = 3000
    spotify_pathfinder_requetes_sans_stream: int = 1500

    # --- BPI (certifications UK) : plafond de pagination ---
    # Le corpus fait ~26 500 lignes à 24 par page, soit ~1 105 pages (mesuré le
    # 2026-09-07). Le plafond n'est PAS une limite de collecte mais un cran
    # d'arrêt : il n'existe que pour qu'une pagination qui ne se terminerait plus
    # (page N rendant éternellement des lignes) s'arrête au lieu de tourner sans
    # fin. Le dépassement est SIGNALÉ, jamais silencieux. À relever si le corpus
    # grossit — le franchir doit rester un événement, pas la normale.
    bpi_max_pages: int = 1500

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: object) -> str:
        level = str(value).strip().upper()
        if level not in _VALID_LOG_LEVELS:
            raise ValueError(
                f"LOG_LEVEL invalide: {value!r} "
                f"(attendu: {', '.join(sorted(_VALID_LOG_LEVELS))})"
            )
        return level

    @field_validator("theme", mode="before")
    @classmethod
    def _normalize_theme(cls, value: object) -> str:
        theme = str(value).strip().lower()
        if theme not in {"dark", "light"}:
            raise ValueError(f"THEME invalide: {value!r} (attendu: dark ou light)")
        return theme


settings = Settings()

# --- Compat : noms module-niveau historiques dérivés de `settings` ---------------
# (54 fichiers importent ces constantes ; ne pas les retirer sans migrer les appels.)

# Clés API
GENIUS_API_KEY = settings.genius_api_key
DISCOGS_TOKEN = settings.discogs_token
LAST_FM_API_KEY = settings.last_fm_api_key
SPOTIFY_CLIENT_ID = settings.spotify_client_id
SPOTIFY_CLIENT_SECRET = settings.spotify_client_secret
GETSONGBPM_API_KEY = settings.getsongbpm_api_key
YOUTUBE_API_KEY = settings.youtube_api_key

# Application
DEBUG = settings.debug
LOG_LEVEL = settings.log_level

# Scraping
SELENIUM_TIMEOUT = settings.selenium_timeout
MAX_RETRIES = settings.max_retries
DELAY_BETWEEN_REQUESTS = settings.delay_between_requests
#: Délai propre à un domaine, au lieu de `DELAY_BETWEEN_REQUESTS`.
DELAIS_PAR_DOMAINE = {"api.deezer.com": settings.deezer_delay}

# Genius API
GENIUS_TIMEOUT = settings.genius_timeout
GENIUS_RETRIES = settings.genius_retries
GENIUS_SLEEP_TIME = settings.genius_sleep_time

# Interface
WINDOW_WIDTH = settings.window_width
WINDOW_HEIGHT = settings.window_height
THEME = settings.theme

# YouTube
YOUTUBE_QUOTA_LIMIT = settings.youtube_quota_limit
YOUTUBE_CACHE_TTL_HOURS = settings.youtube_cache_ttl_hours
YOUTUBE_AUTO_SELECT_ALBUM_TRACKS = settings.youtube_auto_select_album_tracks
YOUTUBE_VERIFY_OFFICIAL_CHANNELS = settings.youtube_verify_official_channels
YOUTUBE_CONFIDENCE_THRESHOLD = settings.youtube_confidence_threshold
YOUTUBE_PERSIST_CONFIDENCE = settings.youtube_persist_confidence
SPOTIFY_ID_MIN_RELEVANCE = settings.spotify_id_min_relevance

# Musixmatch (fenêtre de repos après un jeton refusé)
MUSIXMATCH_TOKEN_COOLDOWN_S = settings.musixmatch_token_cooldown_s
MUSIXMATCH_HOTE_FERME_REPOS_S = settings.musixmatch_hote_ferme_repos_s
MUSIXMATCH_APP_ID = settings.musixmatch_app_id
MUSIXMATCH_API_BASE = settings.musixmatch_api_base
MUSIXMATCH_TOKEN_GET_MIN_INTERVAL_S = settings.musixmatch_token_get_min_interval_s
MUSIXMATCH_ABSENT_RETRY_DAYS = settings.musixmatch_absent_retry_days

# ReccoBeats (péremption du cache négatif)
RECCOBEATS_NOT_FOUND_TTL_DAYS = settings.reccobeats_not_found_ttl_days

# Spotify par les requêtes internes du lecteur web (délai de garde d'un appel)
SPOTIFY_PATHFINDER_DELAI_S = settings.spotify_pathfinder_delai_s
SPOTIFY_STREAMS_PAR_PATHFINDER = settings.spotify_streams_par_pathfinder

# Désambiguïsation canal YTM (gate d'identité)
YTM_IDENTITY_MIN_MATCHED = settings.ytm_identity_min_matched
YTM_IDENTITY_MIN_RATIO = settings.ytm_identity_min_ratio

# BPI (cran d'arrêt de pagination)
BPI_MAX_PAGES = settings.bpi_max_pages

# Chemins dérivés (non configurables par l'environnement)
DATABASE_URL = f"sqlite:///{DATA_DIR}/music_credits.db"
DATA_PATH = str(DATA_DIR)

# Sauvegarde versionnée des décisions (`src/services/decisions.py`) ; None = pas
# d'export automatique en fin de run.
DECISIONS_DIR = (BASE_DIR / settings.decisions_dir).resolve() if settings.decisions_dir else None

# Copies du brut (`brut_sauvegarde`) ; None = aucune copie automatique.
BRUT_BACKUP_DIR = (
    (BASE_DIR / settings.brut_backup_dir).resolve() if settings.brut_backup_dir else None
)
# Copie hors disque des sauvegardes de la base ; None = aucune.
BASE_BACKUP_EXTERNE_DIR = (
    (BASE_DIR / settings.base_backup_externe_dir).resolve()
    if settings.base_backup_externe_dir
    else None
)
