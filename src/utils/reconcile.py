"""Moteur de réconciliation des observations (phase E5).

Prend les `Observation` d'UN morceau (toutes sources, tous champs confondus) et
rend un verdict par champ (`Resolution`) que l'orchestrateur applique en triple
écriture. Le moteur est PUR : aucune I/O, aucun effet de bord sur `Track`.

Stratégies par champ :
  - **bpm** : délègue à `reconcile_bpm` (§8.2 borne unique + §8.3 demi/double).
    Sémantique figée — ce module ne fait que reformater les observations en
    candidats `(source, valeur)`, la logique de vote ne change PAS.
  - **key / mode APPARIÉS** : la paire d'une même source est l'unité fiable. Une
    source qui ne fournit que l'un des deux = observation incomplète, battue par
    TOUTE source complète (key + mode). À complétude égale, départage par
    confiance puis fiabilité de source. Sans aucune source complète, repli par
    champ indépendamment (donnée partielle, mieux que rien).
  - **défaut (tout autre champ)** : « meilleure confiance » (puis fiabilité de
    source à égalité).
  - **LRC** : `_reconcile_lyrics_synced`, appelée par le dépôt seul
    (`utils/depot`), qui lit les textes ; `reconcile` ne rend aucun LRC.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from src.utils.bpm_vote import BPM_SOURCE_RANK, reconcile_bpm, sanitize_bpm
from src.utils.logger import get_logger
from src.utils.lyrics_sync import RECUL_FAUTIF_S, compare_synced, en_ordre, recul_du_minutage
from src.utils.morceaux_caches import LABEL_LRC, SOURCE_LRC, durees_du_morceau_seul
from src.utils.seuils_durees import AUTRE_VERSION_S, MEME_ENREGISTREMENT_S, MEME_FICHIER_S
from src.utils.sources_par_id import CATALOGUES

logger = get_logger(__name__)

# Champs de la paire audio traitée comme une unité (cf. docstring).
KEY_MODE_FIELDS = ("key", "mode")

# Slugs des sources de paroles synchronisées (cohérents avec les slugs bpm).
# LRCLIB (source 1) + YTM (source 2) sont croisés par `compare_synced` ;
# Musixmatch (source 3) sert de repli direct (asymétrie assumée).
LYRICS_SYNCED_FIELD = "lyrics_synced"

# Source d'une correction/mesure HUMAINE explicite (saisie GUI ✏️). Elle
# court-circuite le vote (bpm ET paire key/mode) : une valeur posée à la main
# gagne TOUJOURS, sinon le vote inter-runs la réécraserait à la lecture — le bug
# corrigé en tête de phase E7 (une saisie manuelle disparaissait au rechargement
# de l'artiste, le mapper E6 réconciliant les observations concurrentes).
MANUAL_SOURCE = "manual"

# Source du BACKFILL des morceaux enrichis AVANT l'ère per-source (E7-D0, Chantier
# 3 : arrêt écriture legacy + drop des colonnes audio). La colonne portait DÉJÀ la
# valeur réconciliée → l'observation `legacy` la reprend VERBATIM. Elle ne sert
# QUE seule : dès qu'une source réelle existe pour le champ, elle est écartée du
# vote (un candidat fantôme sinon — même écueil que les obs à source combinée
# purgées par `e5_drop_combined_bpm_observations`). Inerte tant que le backfill
# n'a pas tourné (aucune observation `legacy` en base).
LEGACY_SOURCE = "legacy"
#: Sources de REPLI : reprises telles quelles si SEULES, écartées dès qu'une
#: source réelle existe. `heritage` = ce qu'une version tient de son original
#: (BPM et tonalité d'un instrumental, 2026-09-26 — le même beat).
_SOURCES_DE_REPLI = frozenset({LEGACY_SOURCE, "heritage"})


def _manual_obs(observations: list):
    """Première observation `source='manual'` d'une liste, ou None."""
    for obs in observations:
        if obs.source == MANUAL_SOURCE:
            return obs
    return None


def _drop_legacy(observations: list) -> list:
    """Écarte les observations `legacy` s'il existe AU MOINS une source réelle
    pour ce champ (elles ne servent que seules). Sans source réelle, la liste est
    rendue telle quelle — la donnée backfillée est le seul recours."""
    real = [o for o in observations if o.source not in _SOURCES_DE_REPLI]
    return real if real else observations


@dataclass(frozen=True)
class Resolution:
    """Verdict du moteur pour UN champ : valeur retenue + provenance.

    `source` peut être composite pour le BPM (« reccobeats+deezer », sources du
    cluster gagnant). `alt` n'est renseigné que pour le BPM (autre octave
    proposée, `bpm_alt` côté colonne legacy) et vaut `None` partout ailleurs.
    """

    field: str
    value: Any
    source: str
    confidence: float | None = None
    alt: Any = None


def _source_rank(source: str) -> int:
    """Fiabilité d'une source (départage à confiance égale). Inconnue = 0."""
    return BPM_SOURCE_RANK.get(source, 0)


def _confidence_key(confidence: float | None) -> float:
    """Clé de tri : `None` = confiance la plus faible."""
    return confidence if confidence is not None else float("-inf")


#: Champs de DISCOGRAPHIE arbitrés par priorité (lot B, 2026-09-08), avec
#: l'ordre de leurs sources. Ils n'avaient AUCUNE provenance jusque-là : c'est
#: précisément ce qui manquait pour voir qu'une durée avait suivi un mauvais
#: identifiant Spotify (99 lignes nettoyées le même jour).
#:
#: ⚠️ `reccobeats` est VOLONTAIREMENT en queue de l'ordre `duration` : c'est la
#: source qui a écrit les durées contaminées, parce qu'elle s'interroge PAR le
#: Track ID Spotify et rend la durée du morceau que cet ID désigne. Deezer est
#: canonique (`CLAUDE.md` l'énonçait déjà en prose ; l'ordre le fait descendre
#: dans le moteur), YTM son secours. `songbpm` s'intercale devant `reccobeats`
#: (2026-09-09) : sa durée accompagne le morceau que SA recherche a rapproché,
#: elle ne suit pas un identifiant venu d'ailleurs — mais elle est lue au texte
#: d'une page (« 2:30 »), donc à la seconde affichée, ce qui la place derrière
#: les deux sources qui donnent la valeur du fichier.
#: Champs DÉCLARÉS, jamais arbitrés (2026-09-28, prérequis du lot B) : une
#: source les rapporte pour qu'on puisse RECOUPER (panneau « À trancher »),
#: aucune colonne ne les porte. `reconcile` les saute : sinon, dès qu'une
#: seconde source en déclarait un, le repli générique le tranchait à l'échelle
#: de fiabilité BPM — qui ne le concerne pas. Un champ entre ici, pas dans
#: `DISCOGRAPHY_PRIORITIES`, tant que sa source n'est pas indépendante et ne
#: porte pas sur le même enregistrement.
CHAMPS_DECLARES: frozenset[str] = frozenset(
    # `discogs_position` (2026-10-10, CORRECTIFS 2.6) : la place de la piste sur
    # le disque Discogs (« B3 », « 12 »), qui dit à quelles pistes un crédit
    # de disque se rapporte — stockée pour que l'audit se rejoue sans réseau.
    # `lrc_duree_audio` (2026-10-27) : la durée de l'audio sur lequel le LRC
    # d'UNE source est calé (`lrc_garde.CHAMP_DUREE_AUDIO`) — lue par la
    # stratégie `lyrics_synced`, source par source ; jamais un verdict (LRCLIB
    # et YTM ensemble tombaient dans le repli, un avertissement par fiche).
    # `lrc_fournisseur` (2026-12-26) : de même, qui a fait le LRC (LyricFind, Musixmatch).
    # `songbpm_page` (2026-10-27) : la page SongBPM d'où viennent les mesures
    # (`corrections_fiches.CHAMP_PAGE_SONGBPM`) — un retrait en fait un refus.
    # `getsongbpm_page` (2026-10-29) : son pendant GetSongBPM (ID de la chanson).
    {
        "spotify_id_propose",
        "apple_music_id_propose",
        "discogs_position",
        "lrc_duree_audio",
        "lrc_fournisseur",
        "songbpm_page",
        "getsongbpm_page",
    }
)

DISCOGRAPHY_PRIORITIES: dict[str, tuple[str, ...]] = {
    # Mesuré le 2026-09-22 : cet ordre était en partie DÉCLARATIF — `ytmusic`
    # et `spotify_web` n'avaient jamais écrit UNE observation (0 en base contre
    # 3 284 reccobeats), et Deezer 368 seulement, sa recherche par morceau
    # étant morte. Depuis : Deezer par le CATALOGUE de l'artiste (écarts, lien
    # → fiche) et par la recherche libre gardée ; YTM déclare `duration_seconds`
    # du hit dont le titre concorde (flux paroles) ; `spotify_web` déclare les
    # durées des pages titre et album du run streams. Ces deux-là lisent PAR
    # l'ID, comme ReccoBeats, qui reste bon dernier (c'est lui qui a contaminé)
    # — un ID rejeté emporte leurs durées (`clear_track_spotify_id`).
    # `youtube` (audio d'une chaîne Topic, le fichier du distributeur : 97-99 %
    # à ≤ 2 s de Deezer) passe devant SongBPM ; `youtube_video` (vidéo
    # ordinaire, fiche hors plateformes) ne sert qu'en l'absence de tout le
    # reste — ReccoBeats reste en queue (il exige un ID Spotify, que ces fiches
    # n'ont pas : les deux ne se croisent pas) (2026-09-27).
    # `apple_music` (lot B6, 2026-09-29) : la fiche iTunes d'un identifiant
    # VÉRIFIÉ — le fichier du distributeur, comme l'audio Topic (mesuré à ±1 s).
    # `ytmusic` passe derrière `youtube` et `apple_music` (2026-10-29) : il lit
    # le HIT d'une recherche de paroles par titre, eux lisent par identifiant
    # (« Monster » de Kanye : 150 s contre 379 s chez Apple, Discogs et Topic).
    # Simulé sur la base : 15 durées changent, 12 d'1 s vers le fichier du
    # distributeur, aucune contre le témoin des autres catalogues.
    "duration": (
        "deezer",
        "youtube",
        "apple_music",
        "ytmusic",
        "songbpm",
        # Durée de la piste sur le disque Discogs, saisie par des contributeurs
        # (35/36 à ±5 s de Deezer, 2026-09-29) : après SongBPM.
        "discogs",
        "spotify_web",
        # `youtube_officiel` : vidéo hors clip d'une chaîne officielle déclarée
        # (`chaines_youtube`). Placée en TÊTE le 2026-10-13 (« HLM 3 »), puis
        # ramenée ici le 2026-10-14 : simulée sur la base, elle changeait 22
        # durées dont la plupart à tort (extraits « Son Officiel » de 13 à
        # 88 s, vidéo « Lyrics » raccourcie, clip sans le mot « clip »). Elle ne
        # fait la durée que hors plateformes ; ailleurs, elle témoigne au vote.
        "youtube_officiel",
        "youtube_video",
        "reccobeats",
    ),
    "release_date": ("genius", "deezer", "spotify_web"),
    "isrc": ("deezer",),
}


#: Streams Spotify. Deux sources l'alimentent depuis le 2026-09-05 (Kworb et le
#: scrape des pages Spotify) : c'est ce qui rend l'arbitrage nécessaire, là où
#: E7e pouvait s'en passer en le déclarant mono-source.
SPOTIFY_STREAMS_FIELD = "spotify_streams"

#: Ordre de repli par défaut, quand le maître demandé n'a rien observé.
STREAMS_SOURCES = ("kworb", "spotify_web")


#: Vidéos ORDINAIRES (ni l'audio Topic, ni un catalogue) : sous
#: `duree_youtube.DUREE_MIN_MORCEAU`, leur durée est celle d'un EXTRAIT.
_VIDEOS_ORDINAIRES = frozenset({"youtube_video", "youtube_officiel"})

#: Sources lues par le TITRE, jamais par un identifiant de catalogue : les
#: vidéos ordinaires et les sources fragiles du vote (`vote_durees.FRAGILES`).
#: Une durée de l'une d'elles que les paroles Genius ne peuvent pas tenir
#: (`duree_youtube.trop_courte_pour_les_paroles`) est celle d'un autre morceau
#: ou d'un extrait. Une source lue par un ID (Deezer, Apple, Spotify) n'est
#: pas visée : c'est alors la page Genius qui peut être la fausse.
_LUES_PAR_LE_TITRE = _VIDEOS_ORDINAIRES | frozenset({"songbpm", "discogs", "legacy"})

#: Au-delà, une durée YouTube Music trouvée par le TITRE (recherche de paroles)
#: que démentent les catalogues lus par ID, sans qu'aucun la soutienne, n'est
#: pas celle du morceau (2026-11-24 : 6 colonnes tenues contre Spotify, toutes
#: fausses à l'écoute — « Enfants terribles » 248 s pour 3:52, lives de Mac
#: Miller, coupes de mixtape de Sinik).
ECART_YTM_CONTRE_CATALOGUE_S = AUTRE_VERSION_S


def ytm_dementie_par_les_catalogues(d: int, observations: list) -> bool:
    """PUR. La durée `ytmusic` `d` contredite de plus de
    `ECART_YTM_CONTRE_CATALOGUE_S` par un catalogue lu par ID, et soutenue
    (± 2 s) par aucun."""
    from src.utils.track_mapper import _clean_duration

    catalogues = [_clean_duration(o.value) for o in observations if o.source in CATALOGUES]
    catalogues = [c for c in catalogues if c]
    return (
        bool(catalogues)
        and not any(abs(c - d) <= MEME_FICHIER_S for c in catalogues)
        and any(abs(c - d) > ECART_YTM_CONTRE_CATALOGUE_S for c in catalogues)
    )


#: Veto du vote dans le verdict de durée — PROPOSITION, interrupteur BAISSÉ
#: (2026-10-27). Levé, la source en tête de l'ordre cède quand sa valeur est
#: ISOLÉE au vote des catalogues (`vote_durees.voter` : au moins deux
#: catalogues solides la démentent) : la suivante non démentie fait la
#: colonne. À ne lever qu'après simulation contre un témoin indépendant
#: (`scripts/simuler_veto_duree.py`) ET une fois les durées des éditions
#: passées aussi au chemin de lecture (`track_mapper` → `reconcile`), qui ne
#: les a pas : sans elles les deux verdicts divergeraient.
VETO_DU_VOTE = False


def _veto_du_vote(observations: list, ordre, editions) -> list:
    """Les observations privées de celles que le vote ISOLE, tant qu'il reste
    une source de l'ordre non démentie ; sinon telles quelles (le veto choisit
    entre des valeurs, il ne vide jamais la colonne)."""
    from src.utils.track_mapper import _clean_duration
    from src.utils.vote_durees import ISOLEE, voter

    durees = {o.source: _clean_duration(o.value) for o in observations}
    durees = {s: d for s, d in durees.items() if d}
    isolees = set()
    for o in observations:
        vote = voter(durees, durees.get(o.source), editions=editions)
        if vote is not None and vote.nature == ISOLEE:
            isolees.add(o.source)
    restantes = [o for o in observations if o.source not in isolees]
    if not any(o.source in ordre and o.value is not None for o in restantes):
        return observations
    return restantes


def _sans_deezer_seul(observations: list, editions, colonne) -> list:
    """Les observations sans la durée de Deezer quand elle est seule contre tous
    (`vote_durees.deezer_seul_contre_tous`). Le lecteur d'une fiche n'a pas les durées
    d'éditions : il garde Deezer si la colonne écrite le porte encore."""
    from src.utils.track_mapper import _clean_duration
    from src.utils.vote_durees import deezer_seul_contre_tous

    durees = {o.source: _clean_duration(o.value) for o in observations}
    if not deezer_seul_contre_tous(durees, editions):
        return observations
    if colonne is not _ECRIVAIN and _clean_duration(colonne) == durees["deezer"]:
        return observations
    return [o for o in observations if o.source != "deezer"]


#: DT1 (2026-10-31) : écart au-delà duquel le LRC confirmé dément une vidéo,
#: et écart en deçà duquel un autre témoin la confirme (mesures du rapport
#: panneau-familles, groupe de contrôle à ≥ 2 catalogues).
ECART_LRC_CONTRE_VIDEO_S = AUTRE_VERSION_S
ACCORD_TEMOIN_VIDEO_S = 3

#: Pas de colonne passée : l'appelant est l'écrivain (le repository).
_ECRIVAIN = object()


def _clean_duration_lrc(lrc_obs) -> int | None:
    """La durée de l'audio du LRC LRCLIB, telle qu'observée (lecture seule)."""
    from src.utils.track_mapper import _clean_duration

    return next(
        (
            _clean_duration(x.value)
            for x in lrc_obs
            if x.field == "lrc_duree_audio" and x.source == "lrclib"
        ),
        None,
    )


def _video_dementie_par_le_lrc(
    o, d, observations, titre, paroles, lrc_obs, voisines, colonne=_ECRIVAIN
) -> bool:
    """DT1 (2026-10-31). La durée d'une VIDÉO ordinaire (`youtube_video`) d'un
    ORIGINAL est démentie, de plus de `ECART_LRC_CONTRE_VIDEO_S`, par l'audio
    sur lequel LRCLIB a calé un LRC que les paroles Genius confirment (et qui
    tient dans cet audio). Mesuré sur les fiches à catalogues : la vidéo du
    lien y est fausse 9,8 % du temps, et ce démenti juste 302 fois sur 306.
    Gardes : aucun autre témoin ne confirme la vidéo à `ACCORD_TEMOIN_VIDEO_S`
    près ; aucune AUTRE fiche de l'artiste dont le titre contient celui-ci n'a
    la durée du LRC (« out for the night » portait le LRC de la pt. 2) — les
    versions restent hors règle (le LRC d'un remix est souvent l'original).
    `colonne` : la durée que le REPOSITORY a écrite. Un LECTEUR (`reconcile`
    au chargement : ni le texte des LRC, ni les fiches voisines) s'en remet à
    elle : la vidéo démentie par l'audio du LRC reste écartée tant que la
    colonne ne la porte pas."""
    if o.source != "youtube_video" or not lrc_obs:
        return False
    if colonne is not _ECRIVAIN:
        audio = _clean_duration_lrc(lrc_obs)
        return bool(audio) and abs(d - audio) > ECART_LRC_CONTRE_VIDEO_S and colonne != d
    if not paroles:
        return False
    from src.utils.concordance_paroles import SEUIL_JUSTE, lrc_dementi, recouvrement
    from src.utils.lrc_garde import audios_des_lrc, fin_du_lrc
    from src.utils.track_mapper import _clean_duration
    from src.utils.version_descriptors import titre_d_original

    audios = audios_des_lrc(lrc_obs)
    audio = audios.get("lrclib")
    if not audio or abs(d - audio) <= ECART_LRC_CONTRE_VIDEO_S or not titre_d_original(titre):
        return False
    lrc = next(
        (x.value for x in lrc_obs if x.field == "lyrics_synced" and x.source == "lrclib"), None
    )
    fin, score = fin_du_lrc(lrc), recouvrement(paroles, lrc)
    if not fin or fin > audio + MEME_ENREGISTREMENT_S or score is None or score < SEUIL_JUSTE:
        return False
    if lrc_dementi(paroles, lrc):
        return False
    temoins = [_clean_duration(x.value) for x in observations if x is not o]
    if any(t and abs(t - d) <= ACCORD_TEMOIN_VIDEO_S for t in [*temoins, *audios.values()]):
        return False
    return not any(
        abs(v - audio) <= MEME_ENREGISTREMENT_S for v in (voisines() if voisines else ())
    )


def resoudre_duree(
    observations: list,
    ordre,
    titre: str | None,
    paroles: str | None = None,
    editions=(),
    veto: bool | None = None,
    lrc_obs: list | None = None,
    voisines=None,
    colonne=_ECRIVAIN,
    fichier_commun: bool = False,
) -> Resolution | None:
    """Verdict `duration` : `resolve_by_priority`, deux vidéos ordinaires
    écartées (2026-10-27) :
      · moins de 25 s quand le titre n'annonce pas un morceau court (intro,
        skit…) — un extrait (« SICKO MODE (ref. CyHi) » 12 s, « I Could Tell »
        24 s) ; sans titre connu, pas de filtre ;
      · plus de 15 min que les paroles Genius démentent — l'entretien entier
        (« Kanye West Sway Freestyle » : 73 mots pour 34 min).
    Et toute durée lue par le TITRE (`_LUES_PAR_LE_TITRE` : vidéo ordinaire,
    SongBPM, Discogs, legacy) trop courte pour les paroles Genius (plus de 8
    mots/s, 2026-10-29) : « Boss Cypher » 189 s SongBPM pour 6 223 mots, la
    vidéo de 34 min fait la colonne ; « Shemale » 27 s, un extrait, plus rien.
    Règle de VERDICT : l'observation reste, la colonne cesse de la porter, y
    compris pour ce qui a été posé avant elle. La même fonction pour
    `reconcile` et le repository.

    La durée de Deezer cède quand au moins deux autres catalogues, d'accord entre eux,
    la démentent et que rien ne la soutient (`_sans_deezer_seul`, 2026-12-29).

    `veto` (None = `VETO_DU_VOTE`) : écarte en plus les valeurs que le vote des
    catalogues isole (`_veto_du_vote`) ; `editions` = durées des autres
    éditions connues de la fiche, qui expliquent un témoin au lieu de
    l'accuser.

    `lrc_obs` (observations `lyrics_synced` et `lrc_duree_audio` de la fiche)
    et `voisines` (appelable : durées des autres fiches de l'artiste dont le
    titre contient celui-ci) arment DT1 (`_video_dementie_par_le_lrc`) : le
    repository, qui écrit la colonne, passe les deux ; `reconcile` (lecture
    d'une fiche) passe `lrc_obs` et la `colonne` écrite, à laquelle il s'en
    remet quand elle porte encore la vidéo.

    `fichier_commun` : un morceau caché suit celui-ci dans son fichier ; les durées des
    deux ensemble sont écartées (`morceaux_caches.durees_du_morceau_seul`)."""
    from src.utils.duree_youtube import (
        DUREE_MIN_MORCEAU,
        court_par_nature,
        dementie_par_les_paroles,
        trop_courte_pour_les_paroles,
    )
    from src.utils.track_mapper import _clean_duration

    court = titre is None or court_par_nature(titre)

    def recevable(o) -> bool:
        if o.source == "ytmusic":
            d = _clean_duration(o.value) or 0
            return not ytm_dementie_par_les_catalogues(d, observations)
        if o.source not in _LUES_PAR_LE_TITRE:
            return True
        d = _clean_duration(o.value) or 0
        if trop_courte_pour_les_paroles(d, paroles):
            return False
        if o.source not in _VIDEOS_ORDINAIRES:
            return True
        if _video_dementie_par_le_lrc(
            o, d, observations, titre, paroles, lrc_obs, voisines, colonne
        ):
            return False
        return (court or d >= DUREE_MIN_MORCEAU) and not dementie_par_les_paroles(d, paroles)

    retenues = [o for o in observations if recevable(o)]
    if fichier_commun:
        retenues = durees_du_morceau_seul(retenues)
    retenues = _sans_deezer_seul(retenues, editions, colonne)
    if VETO_DU_VOTE if veto is None else veto:
        retenues = _veto_du_vote(retenues, ordre, editions)
    return resolve_by_priority(retenues, "duration", ordre)


def resolve_by_priority(observations: list, field: str, ordre) -> Resolution | None:
    """Verdict d'un champ dont les sources mesurent la MÊME grandeur.

    **Aucun vote numérique, et c'est délibéré** : quand deux sources mesurent la
    même chose, un écart entre elles est un décalage de FRAÎCHEUR ou d'édition,
    pas un désaccord de mesure. Moyenner, ou prendre le maximum, fabriquerait un
    nombre que personne ne publie — exactement le genre de chiffre faux qui a
    l'air juste. On ORDONNE donc les sources ; la suivante ne sert que de repli
    quand la précédente n'a rien pour ce morceau.

    C'est l'inverse du BPM, où les sources mesurent la même grandeur mais se
    trompent INDÉPENDAMMENT (octave, arrondi) — là, la concordance de plusieurs
    sources est une information, et le vote a un sens.

    Trois règles héritées, valables pour tous les champs :
      · `manual` COURT-CIRCUITE — une saisie humaine prime sur toute mesure
        automatique, sinon elle serait écrasée à la relecture suivante ;
      · `legacy` est écarté de l'ordre, mais sert de dernier recours s'il est
        SEUL (`_drop_legacy`, même règle que partout) ;
      · une source hors de l'ordre (renommage, source non déclarée) ne fait pas
        perdre la donnée, mais ne passe pas pour un verdict d'une source connue.
    """
    manual = _manual_obs(observations)
    if manual is not None:
        return Resolution(field, manual.value, MANUAL_SOURCE)

    by_source = {obs.source: obs for obs in observations if obs.source != LEGACY_SOURCE}
    for source in ordre:
        obs = by_source.get(source)
        if obs is not None and obs.value is not None:
            return Resolution(field, obs.value, source, obs.confidence)

    restantes = [o for o in observations if o.value is not None]
    if restantes:
        best = _best(restantes)
        return Resolution(field, best.value, best.source, best.confidence)
    return None


def resoudre_date_de_sortie(observations: list, ordre=None) -> Resolution | None:
    """Verdict de `release_date` : l'ordre des sources, puis la PRÉCISION.

    Genius est en tête de l'ordre des sources, mais il fabrique
    `datetime(année, 1, 1)` dès que `release_date_components` n'a que l'année
    (719 dates en base tombent au 1ᵉʳ janvier). Le suivre aveuglément ferait
    perdre le « 2018-05-02 » de Deezer, qui est la vraie date. Une source plus
    précise PRÉCISE donc celle de tête, quand elle dit la même année (le même
    mois si la tête en a un). Sinon c'est une RESSORTIE : « 16 rimes » de Booba,
    1996 chez Genius, affichait le 2017 de Deezer (36 fiches, 2026-12-22).

    ⚠️ La précision est la FORME de la valeur (`"2018"` / `"2018-05"` /
    `"2018-05-14"`) : c'est le producteur qui la déclare. Une source qui écrit
    un `datetime` dit « au jour près », et personne ne pourra la contredire.

    Mêmes règles héritées qu'ailleurs : `manual` court-circuite, `legacy` ne
    sert que s'il est seul.
    """
    from src.utils import dates as _dates

    ordre = ordre or DISCOGRAPHY_PRIORITIES["release_date"]
    manual = _manual_obs(observations)
    if manual is not None:
        return Resolution("release_date", manual.value, MANUAL_SOURCE)

    # Une année avant l'an 1000 n'est pas une sortie : Genius sert tel quel ce
    # qu'un contributeur a saisi (« 0011-04-24 », « 0001-01-10 », mesuré dans
    # le brut le 2026-11-09). Irrecevable ici, dans le VERDICT, pour que le
    # recalcul rattrape les fiches déjà écrites ; la colonne suit alors la
    # meilleure autre observation, ou se vide.
    observations = [o for o in observations if _dates.recevable(o.value)]
    reelles = [o for o in observations if o.source != LEGACY_SOURCE and _dates.precision(o.value)]
    if not reelles:
        legacy = [o for o in observations if o.value is not None]
        if not legacy:
            return None
        return Resolution("release_date", legacy[0].value, legacy[0].source, legacy[0].confidence)

    rang = {source: i for i, source in enumerate(ordre)}
    par_ordre = sorted(reelles, key=lambda o: rang.get(o.source, len(rang)))
    tete = par_ordre[0]
    if _dates.precision(tete.value) != _dates.JOUR:
        debut = str(tete.value).strip()
        memes = [o for o in par_ordre if _dates.normaliser_observation(o.value).startswith(debut)]
        # `max` garde le premier à égalité : l'ordre des sources.
        tete = max(memes or [tete], key=lambda o: _dates.precision(o.value))
    return Resolution("release_date", tete.value, tete.source, tete.confidence)


#: Hausse de Kworb à Spotify au-delà de laquelle ce n'est plus le même compteur,
#: en multiples du rythme quotidien que donne Kworb. Mesuré le 2026-12-23 sur
#: 5 698 enregistrements : les hausses vraies vont jusqu'à 5,2 ; au-delà de 26,
#: quatre cas, dont deux compteurs d'un AUTRE enregistrement (« 365 jours (Version
#: instrumentale) » d'Oxmo Puccino, que Spotify a fondu dans l'original : 0,24 M →
#: 7,1 M ; « AMERICA HAS A PROBLEM », le remix chez Kworb, l'original chez Spotify).
HAUSSE_MAX_EN_RYTHMES = 10
#: En deçà de cette part, une hausse n'est jamais suspecte : le rythme de Kworb
#: tombe parfois à 1 par jour (« Acacia » de Vald, +0,06 %). Les quatre cas
#: ci-dessus vont de +20 % à +2 800 %.
HAUSSE_TOUJOURS_ADMISE = 0.15


def spotify_devance_kworb(kworb, spotify, rythme: int | None) -> bool:
    """PUR. L'observation Spotify, lue APRÈS celle de Kworb et plus HAUTE, est la
    plus fraîche du même compteur (décision utilisateur 2026-12-23, E6 de la revue
    du 2026-12-22 : Kworb figeait des compteurs vieux de plusieurs mois). Un
    compteur ne fait que croître : plus bas, Kworb somme des éditions et reste
    maître. `rythme` : les streams quotidiens de Kworb, inconnus pour un artiste
    hors de ses listes ; connus, ils bornent la hausse (`HAUSSE_MAX_EN_RYTHMES`)."""
    if kworb is None or spotify is None:
        return False
    try:
        avant, apres = float(kworb.value), float(spotify.value)
    except (TypeError, ValueError):
        return False
    lu_k, lu_s = _instant(kworb.seen_at), _instant(spotify.seen_at)
    if lu_k is None or lu_s is None or lu_s <= lu_k or apres <= avant:
        return False
    if not rythme or apres - avant <= HAUSSE_TOUJOURS_ADMISE * avant:
        return True
    jours = max((lu_s - lu_k).total_seconds() / 86400, 1)
    return apres - avant <= HAUSSE_MAX_EN_RYTHMES * rythme * jours


def _instant(vu) -> datetime | None:
    """`seen_at` d'une observation (datetime, ou chaîne telle que stockée)."""
    if vu is None:
        return None
    try:
        lu = vu if isinstance(vu, datetime) else datetime.fromisoformat(str(vu))
    except ValueError:
        return None
    return lu.replace(tzinfo=None)


def reconcile_spotify_streams(observations: list, master: str, rythme: int | None = None) -> Any:
    """Valeur à inscrire en colonne pour les streams Spotify.

    Cas particulier de `resolve_by_priority` : la source MAÎTRE est un réglage
    (`settings.streams_master`), l'autre son repli. L'écart entre Kworb et le
    scrape des pages Spotify est un décalage de FRAÎCHEUR — Kworb porte sa date
    « Last updated », parfois vieille de plusieurs mois. Kworb maître cède donc à
    un Spotify plus récent ET plus haut (`spotify_devance_kworb`).

    Un « 0 » n'est pas une mesure : Spotify le sert pour une piste indisponible
    ou sous son seuil d'affichage (2026-12-22). Une saisie humaine, si.
    """
    ordre = (master, *(s for s in STREAMS_SOURCES if s != master))
    mesures = [o for o in observations if o.source == MANUAL_SOURCE or not _est_zero(o.value)]
    if master == "kworb":
        par_source = {o.source: o for o in mesures}
        if spotify_devance_kworb(par_source.get("kworb"), par_source.get("spotify_web"), rythme):
            ordre = ("spotify_web", "kworb")
    return resolve_by_priority(mesures, SPOTIFY_STREAMS_FIELD, ordre)


def _est_zero(valeur) -> bool:
    try:
        return float(valeur) == 0
    except (TypeError, ValueError):
        return False


def _best(observations: list) -> Any:
    """Meilleure observation : confiance décroissante, puis fiabilité de source."""
    return max(
        observations,
        key=lambda o: (_confidence_key(o.confidence), _source_rank(o.source)),
    )


def _reconcile_bpm(observations: list, alt_observations: list) -> Resolution | None:
    """Vote BPM sur les observations `bpm` (sémantique `reconcile_bpm` inchangée).

    Une observation `source='manual'` court-circuite le vote : sa valeur est
    retenue VERBATIM (aucun départage demi/double), une correction humaine
    primant sur toute mesure automatique. `alt=None` (pas d'autre octave posée
    à la main), `confidence` = celle de l'observation (None en pratique).

    Une observation `source='legacy'` SEULE (aucune source réelle) est reprise
    VERBATIM elle aussi : la colonne backfillée portait déjà le BPM réconcilié,
    et rien ne dit plus de quelles mesures il venait — son octave (peut-être
    doublée par une règle retirée le 2026-10-30) ne se corrige pas sans preuve
    (« on ne retire que ce qu'on peut montrer ») ; une source réelle la remplace. Son
    `bpm_alt` — valeur DÉRIVÉE non recalculable pour un candidat unique — vient de
    l'observation `bpm_alt` legacy (`alt_observations`). Dès qu'une source réelle
    existe, la legacy est écartée et le vote normal reprend.
    """
    manual = _manual_obs(observations)
    if manual is not None:
        value = sanitize_bpm(manual.value)
        if value is not None:
            return Resolution("bpm", value, MANUAL_SOURCE, manual.confidence, alt=None)

    real = [o for o in observations if o.source not in _SOURCES_DE_REPLI]
    if not real and observations:
        # `legacy` d'abord (la colonne backfillée), sinon l'héritage.
        legacy = min(observations, key=lambda o: o.source != LEGACY_SOURCE)
        value = sanitize_bpm(legacy.value)
        if value is None:
            return None
        alt = sanitize_bpm(alt_observations[0].value) if alt_observations else None
        return Resolution("bpm", value, legacy.source, legacy.confidence, alt=alt)

    candidates = []
    for obs in real:
        value = sanitize_bpm(obs.value)
        if value is not None:
            candidates.append((obs.source, value))
    bpm, alt, source, confidence = reconcile_bpm(candidates)
    if bpm is None:
        return None
    return Resolution("bpm", bpm, source, float(confidence), alt=alt)


def _reconcile_key_mode(key_obs: list, mode_obs: list) -> dict[str, Resolution]:
    """Réconcilie la paire key/mode : SEULE une source complète (key + mode) émet
    un verdict. Une source qui ne fournit que l'un des deux ne produit AUCUNE
    résolution — rien n'est affiché ni écrit en colonne legacy tant que la paire
    n'est pas formée.

    Mais l'observation incomplète n'est pas perdue : elle est persistée par la
    triple écriture (table `observations`) et rejoint le vote d'un run ultérieur
    (le moteur réconcilie l'union des observations persistées + fraîches). Le
    jour où une autre source fournit la moitié manquante, la paire se complète.

    Une observation `source='manual'` sur key et/ou mode PRIME (posée par-dessus
    l'appariement normal, champ par champ) : une tonalité saisie à la main gagne
    toujours. La saisie GUI pose la paire complète, mais chaque champ reste
    indépendant ici — l'override d'un seul champ n'efface pas l'autre verdict.
    """
    resolutions: dict[str, Resolution] = {}

    # Backfill : une paire legacy ne sert que seule (écartée dès qu'une source
    # réelle fournit key ou mode).
    key_obs = _drop_legacy(key_obs)
    mode_obs = _drop_legacy(mode_obs)

    # Appariement normal : SEULE une source complète (key + mode) émet un verdict.
    key_by_source = {o.source: o for o in key_obs}
    mode_by_source = {o.source: o for o in mode_obs}
    complete = key_by_source.keys() & mode_by_source.keys()
    if complete:
        # Départage : la tonalité que portent le plus de VOIX indépendantes,
        # puis confiance (key) et fiabilité de source.
        def fiabilite(s):
            return (_confidence_key(key_by_source[s].confidence), _source_rank(s))

        winner = max(_tonalite_des_voix(complete, key_by_source, mode_by_source), key=fiabilite)
        resolutions["key"] = _as_resolution("key", key_by_source[winner])
        resolutions["mode"] = _as_resolution("mode", mode_by_source[winner])

    # Court-circuit manuel : prime sur l'appariement, champ par champ.
    manual_key = _manual_obs(key_obs)
    if manual_key is not None:
        resolutions["key"] = _as_resolution("key", manual_key)
    manual_mode = _manual_obs(mode_obs)
    if manual_mode is not None:
        resolutions["mode"] = _as_resolution("mode", manual_mode)

    return resolutions


def _tonalite_des_voix(complete, key_by_source: dict, mode_by_source: dict) -> list:
    """Les sources complètes de la tonalité (à l'armure près : do majeur = la
    mineur) que portent le plus de VOIX indépendantes (ReccoBeats et SongBPM
    n'en font qu'une, `voix_de`), puis le plus de sources ; à égalité, toutes
    — la fiabilité départage (2026-10-31). Kanye « Erase Me » : GetSongBPM et
    SongBPM la majeur, deux voix, contre ReccoBeats si mineur (avant : si
    mineur, la source la plus fiable). Une tonalité illisible ne vote pas."""
    from src.utils.bpm_vote import voix_de

    armures: dict[int, list] = {}
    for s in complete:
        try:
            cle, mode = int(float(key_by_source[s].value)), int(float(mode_by_source[s].value))
        except (TypeError, ValueError):
            return list(complete)
        armures.setdefault((cle + (0 if mode == 1 else 3)) % 12, []).append(s)

    def poids(sources):
        return (len({voix_de(s) for s in sources}), len(sources))

    meilleur = max(poids(sources) for sources in armures.values())
    return [s for sources in armures.values() if poids(sources) == meilleur for s in sources]


def _as_resolution(field: str, obs) -> Resolution:
    return Resolution(field, obs.value, obs.source, obs.confidence)


def _reconcile_lyrics_synced(
    observations: list,
    track_duration,
    paroles: str | None = None,
    instrumental: bool = False,
    duree_confirmee: int | None = None,
    titre: str | None = None,
    audios: dict[str, int] | None = None,
    catalogues: dict | None = None,
    fournisseurs: dict[str, str] | None = None,
) -> Resolution | None:
    """Départage les LRC synchronisés par source (réutilise `compare_synced`).

    Les observations portent le LRC BRUT par source (slug `lrclib`/`ytmusic`/
    `musixmatch`), `confidence=None`. La stratégie :
      - si LRCLIB et/ou YTM ont répondu → `compare_synced(lrclib, ytm, durée)`
        (fonction pure existante) tranche : concordance=2, divergence/unique=1 ;
      - sinon Deezer (`deezer_paroles`, lu par ID) → verdict direct `confidence=1` ;
      - sinon si Musixmatch a répondu → verdict direct `confidence=1` (source 4,
        asymétrie assumée : jamais croisée) ;
      - sinon, pour un morceau caché, sa part du LRC de son principal (`fichier_commun`) ;
      - sinon le CALAGE des paroles sur l'audio (`calage`), une estimation.
    `Resolution.source` = LABEL du verdict (`LRCLIB`/`YouTube Music`/`Deezer`/`Musixmatch`/
    `Calage audio`)
    → la colonne legacy `lyrics_synced_source` garde exactement sa sémantique.
    La `confidence` (1/2) est calculée ICI, pas portée par les observations.

    Un LRC que les `paroles` Genius DÉMENTENT est écarté AVANT le départage,
    quelle que soit sa source (`concordance_paroles.lrc_dementi`, 2026-09-26 :
    50 % des LRC YTM et 1,8 % des LRCLIB étaient ceux d'un autre morceau, et le
    départage par la durée ne le voyait pas). Sans paroles jugeables, rien
    n'est écarté.

    `duree_confirmee` (deux catalogues indépendants, `lrc_garde.duree_confirmee`) :
    un LRC minuté plus de 5 s au-delà est celui d'un autre audio, écarté comme un
    démenti (2026-10-20). La garde du résolveur le refusait à la POSE ; sans lui,
    un LRC posé AVANT que la durée soit confirmée restait en colonne (9 fiches,
    dont Médine « Skit - Dream Bank » : 39 s, LRC jusqu'à 3 min 47). Avec le
    `titre` d'une VERSION d'un autre enregistrement, sa durée même isolée
    suffit (`lrc_garde.limite_du_lrc`, décision utilisateur du 2026-10-20).

    `audios` (`lrc_garde.audios_des_lrc`, `{source: durée}`) : l'audio sur
    lequel chaque source a calé SON LRC. Un LRC qui court au-delà est écarté
    (`deborde_son_audio`, 2026-10-27) — une règle de verdict, qui rejuge donc
    aussi les LRC déjà posés.

    `catalogues` (`{source: durée}` des durées observées de la fiche) : LD2
    (décision utilisateur 2026-10-31) — un LRC LRCLIB dont l'audio est contredit
    de plus de 10 s par deux catalogues concordants lus par ID n'est pas
    recevable (`lrc_garde.audio_dementi_par_les_catalogues` ; « On My Vibe »).
    Étendu au LRC YouTube Music le 2026-11-11 (décision utilisateur, simulée :
    13 colonnes sur 5 165 ; « Le fil » de Lord Esperanza portait le LRC de sa
    « Version originale », 172 s contre 185 s chez quatre catalogues).

    Un minutage qui RECULE (revue du 2026-12-25, P11) : les lignes sont remises dans
    l'ordre (`lyrics_sync.en_ordre`, deux voix qui se chevauchent) ; au-delà de
    `RECUL_FAUTIF_S`, le LRC cède à celui de l'autre source. L'observation garde le brut.
    """
    from src.utils.concordance_paroles import lrc_dementi
    from src.utils.lrc_garde import (
        SOURCES_LRC_AUDIO_JUGE,
        audio_dementi_par_les_catalogues,
        cale_sur_un_autre_audio,
        deborde_son_audio,
        depasse,
        extrait_sans_lrc,
        limite_du_lrc,
    )

    limite = limite_du_lrc(titre, track_duration, duree_confirmee)
    audios = audios or {}
    extrait = extrait_sans_lrc(titre)

    def trop_long(o) -> bool:
        if extrait and o.source != MANUAL_SOURCE:
            # Le segment d'un DJ mix est un EXTRAIT : le LRC trouvé par le titre
            # est celui du morceau, à un autre minutage (« DNA. (Remix) [Mixed] »,
            # 252 s, portait celui de « DNA. », 186 s ; décisions utilisateur
            # 2026-12-03 pour les remixés, 2026-12-25 pour tous).
            return True
        if o.source in SOURCES_LRC_AUDIO_JUGE and audio_dementi_par_les_catalogues(
            audios.get(o.source), catalogues, o.source
        ):
            return True
        if cale_sur_un_autre_audio(o.source, audios, track_duration):
            return True
        return depasse(o.value, limite) is not None or deborde_son_audio(
            o.value, audios.get(o.source)
        )

    if instrumental:
        # Un instrumental CONSTATÉ n'a aucun LRC (décision utilisateur
        # 2026-10-09) : verdict VIDE, sinon la colonne garderait celui que la
        # page Genius, recopiant les paroles de l'original, avait fait « confirmer ».
        if any(o.source in _SOURCES_LRC for o in observations):
            return Resolution(LYRICS_SYNCED_FIELD, None, None, None)
        return None
    by_source = {
        o.source: o
        for o in observations
        if o.field == LYRICS_SYNCED_FIELD
        and not lrc_dementi(paroles, o.value, track_duration)
        and not trop_long(o)
    }
    croisees = [s for s in ("lrclib", "ytmusic") if s in by_source]
    if croisees:
        # Une ligne minutée ailleurs dans le morceau : l'autre source, s'il y en a une.
        suivies = [
            s for s in croisees if recul_du_minutage(by_source[s].value) <= RECUL_FAUTIF_S
        ] or croisees
        textes = {s: en_ordre(by_source[s].value) for s in suivies}
        temoin = by_source.get("deezer_paroles")
        verdict = compare_synced(
            textes.get("lrclib"),
            textes.get("ytmusic"),
            track_duration,
            deezer_lrc=en_ordre(temoin.value) if temoin is not None else None,
            audios=audios,
            fournisseurs=fournisseurs,
        )
        if verdict is None:
            return None
        return Resolution(
            LYRICS_SYNCED_FIELD, verdict["lrc"], verdict["source"], float(verdict["confidence"])
        )
    deezer = by_source.get("deezer_paroles")
    if deezer is not None:
        # Lu par l'ID du morceau, sans recherche (2026-12-24) : il sert si LRCLIB et YTM
        # n'ont rien, et d'arbitre quand leurs minutages se contredisent (2026-12-26).
        return Resolution(LYRICS_SYNCED_FIELD, en_ordre(deezer.value), "Deezer", 1.0)
    mxm = by_source.get("musixmatch")
    if mxm is not None:
        return Resolution(LYRICS_SYNCED_FIELD, en_ordre(mxm.value), "Musixmatch", 1.0)
    commun = by_source.get(SOURCE_LRC)
    if commun is not None:
        # La part d'un morceau caché dans le LRC de son principal (2026-12-29).
        return Resolution(LYRICS_SYNCED_FIELD, commun.value, LABEL_LRC, 1.0)
    calage = by_source.get("calage")
    if calage is not None:
        # Paroles Genius calées sur l'audio par `scripts/caler_paroles.py`
        # (2026-12-24) : une ESTIMATION, elle cède à tout LRC publié.
        note = calage.confidence if calage.confidence is not None else 1.0
        return Resolution(LYRICS_SYNCED_FIELD, calage.value, "Calage audio", note)
    if any(o.source in _SOURCES_LRC for o in observations):
        # Des sources ont répondu et les paroles (ou la durée confirmée) les
        # DÉMENTENT toutes : le verdict est « pas de LRC » — sans lui la colonne
        # garderait le faux.
        return Resolution(LYRICS_SYNCED_FIELD, None, None, None)
    return None


#: Sources dont une observation `lyrics_synced` est un LRC candidat.
_SOURCES_LRC = frozenset(
    {"lrclib", "ytmusic", "deezer_paroles", "musixmatch", SOURCE_LRC, "calage"}
)


def apply_resolutions(track, resolutions: dict[str, Resolution]) -> None:
    """Applique le verdict du moteur aux colonnes legacy de `track` (E5c-2b-ii).

    Remplace `BpmBallot.finalize` : pilote `bpm` (+ `bpm_alt`/`bpm_source`/
    `bpm_confidence`) et, pour une paire key/mode complète, `key`/`mode`/
    `key_mode_source` + `musical_key` recalculé. Un champ ABSENT du verdict n'est
    pas touché (le COALESCE de save_track préserve l'existant). key/mode
    arrivent normalisés du moteur (pitch class / 0-1) → corrige `mode="minor"`.
    """
    from src.utils.music_theory import key_mode_to_french, note_to_pitch_class, parse_mode
    from src.utils.track_mapper import _clean_duration

    bpm = resolutions.get("bpm")
    if bpm is not None:
        # bpm.value/alt déjà sanitizés (int) par la stratégie bpm du moteur.
        track.audio.bpm = bpm.value
        track.audio.bpm_alt = bpm.alt
        track.audio.bpm_source = bpm.source
        # bpm_confidence est INTEGER en legacy (le moteur rend un float).
        track.audio.bpm_confidence = int(bpm.confidence) if bpm.confidence is not None else None

    key = resolutions.get("key")
    mode = resolutions.get("mode")
    # La valeur d'observation peut être int (émise fraîche) OU str TEXT (relue de
    # la DB en E6) → coercition canonique (mêmes normaliseurs que audio_normalize
    # et le mapper). None si illisible → champ non piloté.
    key_pc = note_to_pitch_class(key.value) if key is not None else None
    mode_val = parse_mode(mode.value) if mode is not None else None
    if key is not None:
        track.audio.key = key_pc
        track.audio.key_mode_source = key.source
    if mode is not None:
        track.audio.mode = mode_val
        track.audio.key_mode_source = mode.source
    # key/mode forment une paire (le moteur les rend ensemble ou pas du tout) :
    # musical_key se recalcule quand les deux sont là.
    if key_pc is not None and mode_val is not None:
        try:
            track.audio.musical_key = key_mode_to_french(key_pc, mode_val)
        except (ValueError, TypeError, KeyError, IndexError) as e:
            logger.warning(f"⚠️ apply_resolutions musical_key: {e}")

    # time_signature (E7-D2) : champ mono-source préservé via observation. Piloté
    # ici pour survivre au drop de la colonne (valeur telle quelle, ex. "4/4").
    time_signature = resolutions.get("time_signature")
    if time_signature is not None:
        track.audio.time_signature = time_signature.value

    # Discographie (lot B) : la colonne SUBSISTE — la GUI, les exports,
    # `cert_matcher` et `structure` lisent tous `track.duration`. Triple
    # écriture, comme pour les paroles et les streams. La durée passe par
    # `_clean_duration`, la coercition PARTAGÉE de la frontière DB→objet : la
    # colonne est hétérogène (1 288 entiers, 19 chaînes « 2:30 »), et une
    # observation `legacy` backfillée depuis elle peut donc porter une chaîne.
    duration = resolutions.get("duration")
    if duration is not None:
        track.duration = _clean_duration(duration.value)
        track.duration_source = duration.source

    release_date = resolutions.get("release_date")
    if release_date is not None:
        # La COLONNE reste une date complète (contrat avec la GUI, le tri et
        # la Timeline du dépôt privé) : la précision ne vit que dans
        # l'observation.
        from src.utils.dates import completer as _completer

        track.release_date = _completer(release_date.value) or release_date.value

    isrc = resolutions.get("isrc")
    if isrc is not None:
        track.isrc = isrc.value

    # reccobeats_resolution : provenance mono-source (voie ISRC/Spotify ID de
    # ReccoBeats) préservée en observation, reposée telle quelle (survit au drop
    # de la colonne e12).
    reccobeats_resolution = resolutions.get("reccobeats_resolution")
    if reccobeats_resolution is not None:
        track.audio.reccobeats_resolution = reccobeats_resolution.value


def reconcile(
    observations: list,
    *,
    track_duration=None,
    streams_master: str = "kworb",
    paroles: str | None = None,
    titre: str | None = None,
    rythme_streams: int | None = None,
    fichier_commun: bool = False,
) -> dict[str, Resolution]:
    """Arbitre les observations d'UN morceau → verdict par champ.

    Renvoie un dict `field -> Resolution` (un champ absent des observations est
    absent du dict — le moteur ne fabrique jamais de valeur). Un vote BPM sans
    candidat valide n'émet aucune résolution `bpm`.

    `track_duration` (secondes) est la durée écrite, à laquelle `resoudre_duree`
    s'en remet ; elle entre par PARAMÈTRE pour que le moteur reste pur (aucune
    lecture de `Track`). `paroles` (le texte Genius) et `titre` jugent les durées
    d'extraits. Un LRC n'a pas de verdict ici : le dépôt le rend à l'écriture. `rythme_streams` : les streams quotidiens que
    donne Kworb (`reconcile_spotify_streams`).
    """
    by_field: dict[str, list] = {}
    for obs in observations:
        by_field.setdefault(obs.field, []).append(obs)

    resolutions: dict[str, Resolution] = {}

    if by_field.get("bpm"):
        # `bpm_alt` alimente la seule branche legacy-seul (alt non recalculable).
        bpm_res = _reconcile_bpm(by_field["bpm"], by_field.get("bpm_alt", []))
        if bpm_res is not None:
            resolutions["bpm"] = bpm_res

    key_obs = by_field.get("key", [])
    mode_obs = by_field.get("mode", [])
    if key_obs or mode_obs:
        resolutions.update(_reconcile_key_mode(key_obs, mode_obs))

    streams_obs = by_field.get(SPOTIFY_STREAMS_FIELD, [])
    if streams_obs:
        streams_res = reconcile_spotify_streams(streams_obs, streams_master, rythme_streams)
        if streams_res is not None:
            resolutions[SPOTIFY_STREAMS_FIELD] = streams_res

    # Champs de discographie : ordre EXPLICITE par champ. Sans cette branche ils
    # tomberaient dans le repli générique ci-dessous, dont le `_best` départage
    # par la fiabilité BPM des sources — un classement qui n'a aucun sens pour
    # une durée ou une date de sortie.
    for field, ordre in DISCOGRAPHY_PRIORITIES.items():
        obs_list = by_field.get(field, [])
        if not obs_list:
            continue
        # `release_date` a sa propre stratégie (la précision avant l'ordre) —
        # la MÊME fonction que celle du repository, sinon le verdict
        # dépendrait du flux qui a écrit.
        if field == "release_date":
            res = resoudre_date_de_sortie(obs_list, ordre)
        elif field == "duration":
            res = resoudre_duree(
                obs_list,
                ordre,
                titre,
                paroles,
                lrc_obs=by_field.get(LYRICS_SYNCED_FIELD, []) + by_field.get("lrc_duree_audio", []),
                colonne=track_duration,
                fichier_commun=fichier_commun,
            )
            if res is None and resolve_by_priority(obs_list, field, ordre) is not None:
                # Toutes écartées (extraits) : le verdict est « pas de durée »
                # — sans lui la colonne garderait l'extrait.
                res = Resolution(field, None, None, None)
        else:
            res = resolve_by_priority(obs_list, field, ordre)
        if res is not None:
            resolutions[field] = res

    # `bpm_alt` est consommé par la stratégie bpm (jamais un verdict autonome).
    handled = {
        "bpm",
        "bpm_alt",
        *KEY_MODE_FIELDS,
        LYRICS_SYNCED_FIELD,
        SPOTIFY_STREAMS_FIELD,
        *DISCOGRAPHY_PRIORITIES,
        *CHAMPS_DECLARES,
    }
    for field, obs_list in by_field.items():
        if field in handled:
            continue
        candidats = _drop_legacy(obs_list)
        # Le repli générique départage par `_source_rank`, c'est-à-dire par la
        # fiabilité BPM des sources — un classement qui n'a de sens QUE pour le
        # BPM. Tant qu'un champ n'a qu'une source, cela ne se voit pas ; le jour
        # où il en a deux, il est arbitré par une échelle qui ne le concerne pas
        # (mesuré : « genre » tranché en faveur de ReccoBeats contre Deezer,
        # parce que ReccoBeats a le rang BPM 3). Le piège était SILENCIEUX : il
        # s'annonce désormais, et la réponse est de déclarer un ordre dans
        # `DISCOGRAPHY_PRIORITIES` ou une stratégie dédiée.
        if len({o.source for o in candidats}) > 1:
            logger.warning(
                f"⚖️ Champ « {field} » arbitré par le repli GÉNÉRIQUE alors que "
                f"{len({o.source for o in candidats})} sources le mesurent "
                f"({sorted({o.source for o in candidats})}) — ce repli classe par "
                f"fiabilité BPM, ce qui n'a de sens que pour le BPM. "
                f"Lui déclarer une règle."
            )
        resolutions[field] = _as_resolution(field, _best(candidats))

    return resolutions
