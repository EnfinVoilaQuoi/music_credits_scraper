"""Ce que partagent les classes du dépôt : l'erreur d'homonymie, les compteurs YTM,
le choix d'un lien et de l'ID Spotify principal.
"""

import json

from src.utils.logger import get_logger
from src.utils.title_matching import cle_album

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
            **({"clip": True} if recherche.get("clip") else {}),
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
