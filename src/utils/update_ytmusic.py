"""Mise à jour des streams YouTube Music pour les morceaux et albums d'un artiste.

Architecture quota-optimisée :
  Étape 1  — ytmusicapi collecte tous les videoId (tous albums, zéro quota YT)
  Étape 2  — UN seul passage YouTube Data API v3 avec tous les IDs en batch
  Étape 3  — Matching normalisé titre → DB, vidéos du CANAL par morceau
  Étape 3b — Vidéos HORS canal déjà connues de la base (`track_videos`, e20)
  Étape 4  — Découverte d'une version audio pour les morceaux hors canal
  Étape 5  — UN second batch pour toutes ces vidéos hors canal
  Étape 6  — Les FAITS par morceau, une vidéo une fois (dédup par videoId) ; le
             total `ytm_streams` est calculé par le repository (2026-10-20)

Ce que les étapes 3b/6 ont réparé (2026-09-07) : le clip officiel d'un morceau
porte un videoId DIFFÉRENT de sa version audio et ne vit pas sur le canal
« - Topic ». Il n'était additionné que pour les feats repérés par Kworb — les
vues du clip d'un morceau d'album n'étaient donc comptées nulle part.
"""

import re
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from types import SimpleNamespace

import requests
from sqlalchemy.exc import SQLAlchemyError
from ytmusicapi.exceptions import YTMusicError

from src.api.ytmusic_api import YTMusicAPI
from src.config import YTM_IDENTITY_MIN_MATCHED, YTM_IDENTITY_MIN_RATIO, settings
from src.models import TrackVideo
from src.observability.repository import SourceUsageRepository, cle_absence
from src.utils.credit_normalize import display_name
from src.utils.duree_youtube import duree_a_declarer
from src.utils.logger import get_logger

# Extraction du video id : helper partagé (factorisé, cf. youtube_utils). Alias
# privé conservé pour ne pas toucher les appelants internes.
from src.utils.spotify_identity import artistes_connus
from src.utils.titre_annee import EXCLUES_YOUTUBE, garde_parmi
from src.utils.youtube_utils import artiste_de_recherche
from src.utils.youtube_utils import extract_video_id as _extract_video_id
from src.utils.ytm_disques import CacheDesDisques, disque_d_une_autre_version, piste_concorde

logger = get_logger(__name__)


# Normaliseur PARTAGÉ (même matching que update_kworb — cf. title_matching.py).
# L'ancien normaliseur local ratait "MURDER INC"/"MURDER INC.", "SOAB"/"S.O.A.B",
# "L’Augmentation - Pt. 2"/"L’augmentation, Pt. 2".
from src.utils.title_matching import normalize_name
from src.utils.title_matching import normalize_title as _normalize_title
from src.utils.version_descriptors import meme_disque, titre_generique


def _infer_channel_from_youtube_links(
    api, artist, data_manager, max_votes: int = 8, max_attempts: int = 15
) -> "str | None":
    """
    Déduit le canal YTM de l'artiste par vote majoritaire sur les chaînes
    propriétaires des vidéos. Fiable à ~99% dès 2-3 morceaux connus.

    Source des vidéos : d'abord les `youtube_url` déjà en base (Genius media,
    prioritaire — confiance 1.0), puis, seulement s'il en manque, la recherche
    live (ancien système, fallback pour les rares titres sans lien Genius).
    """
    try:
        tracks = data_manager.get_artist_tracks(artist.id)
    except SQLAlchemyError as e:
        logger.debug(f"Lecture morceaux DB échouée (inférence canal): {e}")
        return None
    if not tracks:
        return None

    video_ids = []

    # 1) Liens déjà en base (Genius media ou recherche persistée ≥ 0.9)
    tracks_without_link = []
    for t in tracks:
        if len(video_ids) >= max_votes:
            break
        vid = _extract_video_id(getattr(t, "youtube_url", None))
        if vid:
            video_ids.append(vid)
        else:
            tracks_without_link.append(t)

    if video_ids:
        logger.info(
            f"🎫 Inférence canal : {len(video_ids)} lien(s) YouTube depuis la base (Genius)"
        )

    # 2) Complément éventuel : recherche live (fallback, rare) — uniquement si
    #    la base ne fournit pas assez de votes pour être fiable (< 3)
    if len(video_ids) < 3 and tracks_without_link:
        try:
            from src.utils.youtube_integration import youtube_integration
        except ImportError:
            youtube_integration = None

        if youtube_integration:
            attempts = 0
            for t in tracks_without_link:
                if len(video_ids) >= max_votes or attempts >= max_attempts:
                    break
                attempts += 1
                try:
                    res = youtube_integration.get_youtube_link_for_track(
                        artist.name, t.title, album=getattr(t, "album", None)
                    )
                except (AttributeError, TypeError, KeyError):
                    continue
                if res.get("type") == "direct" and res.get("confidence", 0) >= 0.8:
                    vid = _extract_video_id(res.get("url"))
                    if vid:
                        video_ids.append(vid)

    if len(video_ids) < 2:
        logger.debug(f"Inférence canal YT: seulement {len(video_ids)} vidéo(s) fiable(s)")
        return None

    logger.info(f"🗳️ Inférence du canal via {len(video_ids)} vidéo(s) à confiance ≥ 0.8")
    return api.infer_channel_from_videos(video_ids)


# ── Gate d'identité : valider le canal AVANT toute écriture ────────────────────
# Contrairement à Kworb (`_scrape_validated`), YTM écrivait streams + auditeurs
# même sur un homonyme ne matchant presque rien de la base. On confronte donc la
# discographie du canal à la base par TITRES (signal primaire, déjà collectés) +
# ALBUMS (repêchage/départage). Un canal MANUEL n'est jamais bloqué (warning) ;
# un canal inféré/recherché suspect → abort sans aucune écriture.
# Seuils configurables via Settings (config.py) : dérivés ici en constantes
# module (l'alias local reste lu par `_identity_suspect` + monkeypatchable).
_IDENTITY_MIN_MATCHED = YTM_IDENTITY_MIN_MATCHED  # plancher absolu de titres communs
_IDENTITY_MIN_RATIO = YTM_IDENTITY_MIN_RATIO  # part des titres YTM retrouvés en base


def _channel_identity_report(
    pistes_par_disque, db_norm_titles: set, ytm_album_titles, db_norm_albums: set
) -> dict:
    """Confronte la discographie du canal YTM à la base.

    Ratio calculé CÔTÉ YTM (part des titres YTM uniques retrouvés en base) :
    robuste à une base plus complète que le canal — un « - Topic » de 8 morceaux
    matche ~100 % de SES titres, un mauvais homonyme quasi 0 %.

    `pistes_par_disque` : la liste des pistes de chaque disque.

    Returns:
        {"ytm_titles": n uniques (dédup _normalize_title), "matched": n,
         "ratio": float, "album_overlap": n albums YTM au titre normalisé en base}
    """
    ytm_norm_titles = set()
    for raw_tracks in pistes_par_disque:
        for entry in raw_tracks:
            title = entry.get("title") if isinstance(entry, dict) else None
            if title:
                ytm_norm_titles.add(_normalize_title(title))
    matched = len(ytm_norm_titles & db_norm_titles)
    ytm_titles = len(ytm_norm_titles)
    ratio = matched / ytm_titles if ytm_titles else 0.0
    album_overlap = sum(1 for a in ytm_album_titles if a and _normalize_title(a) in db_norm_albums)
    return {
        "ytm_titles": ytm_titles,
        "matched": matched,
        "ratio": ratio,
        "album_overlap": album_overlap,
    }


def _identity_suspect(report: dict) -> bool:
    """Canal suspect si trop peu de titres communs, OU ratio faible SANS album commun.

    Un album entier en commun (album_overlap ≥ 1) REPÊCHE un ratio faible : canal
    Topic incomplet / artiste niche dont la base est plus fournie que le canal.
    """
    if report["matched"] < _IDENTITY_MIN_MATCHED:
        return True
    return report["ratio"] < _IDENTITY_MIN_RATIO and report["album_overlap"] == 0


# ── À qui est la chaîne ? ─────────────────────────────────────────────────────
# Le vote sur les vidéos élit la chaîne d'un AUTRE quand l'artiste a surtout des
# morceaux de groupe ou en commun (2026-12-22 : une vingtaine d'artistes — André
# 3000 et Big Boi sur OutKast, OrelSan sur Casseurs Flowters, Souffrance sur Jungle
# Jack). Le gate d'identité ne le voit pas : ces morceaux sont bien dans la base.
# La page artiste, elle, ANNONCE son artiste, même ouverte par une chaîne de clips
# ou de label (« 113VEVO » → 113, « chambrefroideprod » → Hugo TSR). Décision
# utilisateur du 2026-12-22 : sa propre chaîne d'abord ; celle d'un autre est
# refusée, sauf choisie à la main ou au nom d'un alias ; sans chaîne à lui, aucun
# chiffre plutôt qu'un faux. L'homonyme parfait reste l'affaire du gate.
#: Chaînes au nom de l'artiste essayées, les plus présentes parmi ses vidéos d'abord.
_CHAINES_A_SON_NOM_MAX = 4


def _cle_de_nom(nom: "str | None") -> str:
    """Aux espaces près (« LuvResval »), sans le « - Topic » des chaînes générées."""
    nu = display_name(nom).removesuffix(" - Topic")
    return normalize_name(nu).replace(" ", "")


def noms_de_page(data_manager, artist) -> frozenset:
    """Les noms (normalisés) sous lesquels une page artiste est celle de l'artiste :
    le sien, ses alias confirmés. Ni ses groupes, ni leurs membres."""
    noms = data_manager.noms_de_lartiste(artist.id, artist.name) | {artist.name}
    return frozenset(filter(None, map(_cle_de_nom, noms)))


def page_d_un_autre(info: "dict | None", noms: frozenset, affichee: "str | None" = None) -> bool:
    """PUR. La page annonce un artiste qui n'est pas le nôtre. Une page sans nom (non
    lue, bridée, simple chaîne) ne prouve rien. `affichee` : le nom de la CHAÎNE qui y
    mène — à celui de l'artiste, elle est la sienne même si YouTube Music étiquette mal
    sa page (« DA » pour DA Uzi, « Karybde & Scylla » pour Scylla)."""
    cle = _cle_de_nom((info or {}).get("nom"))
    return bool(cle and noms) and cle not in noms and _cle_de_nom(affichee) not in noms


def _nom_de_la_chaine(tracks, channel_id: str) -> "str | None":
    """PUR. Le nom de cette chaîne, relevé avec les vidéos de l'artiste."""
    return next(
        (v.channel for t in tracks for v in t.videos or [] if v.channel_id == channel_id), None
    )


def chaines_a_son_nom(tracks, noms: frozenset) -> list:
    """PUR. `[(id, nom)]` des chaînes au nom exact de l'artiste (« X », « X - Topic »)
    parmi celles de ses vidéos connues, les plus fréquentes d'abord."""
    voix: Counter = Counter()
    affiches: dict = {}
    for t in tracks:
        for v in t.videos or []:
            if v.channel_id and _cle_de_nom(v.channel) in noms:
                voix[v.channel_id] += 1
                affiches[v.channel_id] = v.channel
    ordre = sorted(voix, key=lambda c: (-voix[c], c))
    return [(c, affiches[c]) for c in ordre[:_CHAINES_A_SON_NOM_MAX]]


def _score_candidate_albums(ytm_album_titles, db_norm_albums) -> int:
    """Nb d'albums YTM dont le titre normalisé figure en colonne `album` de la base."""
    return sum(1 for a in ytm_album_titles if a and _normalize_title(a) in db_norm_albums)


def _pick_best_candidate(api, candidates, db_norm_albums, noms=frozenset()) -> tuple:
    """Départage les homonymes par RECOUVREMENT d'albums avec la base.

    Charge `get_artist_info` pour chaque candidat (≤5, ytmusicapi, zéro quota YT).
    Retenu si son score (nb d'albums communs) est > 0 ET strictement devant le 2ᵉ
    (même esprit de pluralité nette que le vote sur les vidéos). Sinon fallback
    statu quo : premier candidat avec albums, sinon le tout premier — le gate
    d'identité protège désormais ce fallback. `db_norm_albums` vide → dégénère
    exactement en comportement historique. Renvoie `(None, None)` si aucun candidat.
    `noms` (`noms_de_page`) : une page au nom d'un autre n'est pas candidate.
    """
    infos = [(cid, cname, api.get_artist_info(cid)) for cid, cname in candidates]
    for cid, cname, info in infos:
        if page_d_un_autre(info, noms, cname):
            logger.info(f"Canal YTMusic refusé : {cid} est la page de « {info['nom']} »")
    infos = [i for i in infos if not page_d_un_autre(i[2], noms, i[1])]
    if not infos:
        return (None, None)
    # Une chaîne YouTube sans page artiste n'est pas un candidat, sauf s'il n'y a
    # qu'elles (l'appelant se replie alors sur la recherche par nom).
    infos = [i for i in infos if not i[2].get("sans_page_artiste")] or infos

    if db_norm_albums:
        scored = sorted(
            (
                (_score_candidate_albums([a["title"] for a in info["albums"]], db_norm_albums), i)
                for i, (_, _, info) in enumerate(infos)
            ),
            key=lambda x: x[0],
            reverse=True,
        )
        best_score, best_i = scored[0]
        runner_up = scored[1][0] if len(scored) > 1 else 0
        if best_score > 0 and best_score > runner_up:
            cid, cname, info = infos[best_i]
            logger.info(
                f"Canal YTMusic départagé par albums: '{cname}' ({cid}) — "
                f"{best_score} album(s) commun(s) avec la base"
            )
            return cid, info

    # Fallback statu quo : premier candidat avec albums, sinon le tout premier.
    for cid, cname, info in infos:
        if info.get("albums"):
            logger.info(f"Canal YTMusic retenu: '{cname}' ({cid}) — {len(info['albums'])} album(s)")
            return cid, info
    cid, _, info = infos[0]
    return cid, info


@dataclass
class ChoixDuCanal:
    """La chaîne retenue pour l'artiste, et ce qu'il faut défaire de l'ancienne."""

    channel_id: str | None = None
    info: dict | None = None
    #: `manual`, `inferred` (épinglée, à son nom ou élue par le vote) ou `search`.
    source: str = "search"
    #: C'est la chaîne déjà épinglée.
    epingle: bool = False
    #: La chaîne épinglée (jamais une saisie manuelle) ne vaut plus…
    pin_a_retirer: bool = False
    #: … et c'est la page d'un AUTRE : ses auditeurs partent avec elle.
    pin_d_un_autre: bool = False
    #: Des pages ont répondu, aucune n'est au nom de l'artiste : un constat.
    sans_chaine_a_lui: bool = False


def choisir_le_canal(api, artist, data_manager, db_tracks, db_norm_albums) -> ChoixDuCanal:
    """La chaîne YouTube Music de l'artiste. N'ÉCRIT RIEN : l'appelant défait l'ancien
    pin, et n'épingle la nouvelle qu'après le gate d'identité (1b).

    Une saisie manuelle n'est jamais remplacée. Sinon, dans l'ordre : la chaîne
    épinglée si sa page est au nom de l'artiste, une chaîne à son nom parmi ses
    vidéos, l'élue du vote, la recherche par nom. À chaque étape, la page d'un autre
    est refusée, et une page sans album lisible passe la main à la suivante."""
    try:
        pinned, pinned_source = data_manager.get_artist_ytm_channel_info(artist.id)
    except SQLAlchemyError:
        pinned, pinned_source = None, None
    if pinned and pinned_source != "inferred":
        logger.info(f"📌 Canal YTM utilisé: {pinned} (manual)")
        return ChoixDuCanal(pinned, api.get_artist_info(pinned), "manual", epingle=True)

    noms = noms_de_page(data_manager, artist)
    choix = ChoixDuCanal()
    #: Le premier canal qui a répondu sans album : nommé au bilan si rien ne vient.
    illisible: tuple | None = None
    if pinned:
        info = api.get_artist_info(pinned)
        choix.pin_d_un_autre = page_d_un_autre(info, noms, _nom_de_la_chaine(db_tracks, pinned))
        if not choix.pin_d_un_autre and info["albums"]:
            logger.info(f"📌 Canal YTM utilisé: {pinned} (inferred)")
            return ChoixDuCanal(pinned, info, "inferred", epingle=True)
        if choix.pin_d_un_autre:
            logger.warning(
                f"📌 Canal YTM de « {artist.name} » : c'est la page de « {info['nom']} » — "
                "retiré, ses auditeurs avec"
            )
        else:
            illisible = (pinned, info, "inferred")

    def du_vote() -> list:
        elue = _infer_channel_from_youtube_links(api, artist, data_manager)
        return [(elue, _nom_de_la_chaine(db_tracks, elue))] if elue else []

    refusees = choix.pin_d_un_autre
    for source, trouver in (
        ("inferred", lambda: chaines_a_son_nom(db_tracks, noms)),
        # Un pin sans album a déjà été élu par ce vote : il redonnerait la même.
        ("inferred", (lambda: []) if illisible else du_vote),
        ("search", lambda: api.get_artist_channel_candidates(artist.name)),
    ):
        candidats = [c for c in trouver() if c[0] != pinned]
        if not candidats:
            continue
        channel_id, info = _pick_best_candidate(api, candidats, db_norm_albums, noms)
        if info is None:
            refusees = True
            continue
        if info["albums"]:
            choix.channel_id, choix.info, choix.source = channel_id, info, source
            choix.pin_a_retirer = bool(pinned)
            return choix
        illisible = illisible or (channel_id, info, source)

    choix.pin_a_retirer = choix.pin_d_un_autre
    if illisible is not None:
        choix.channel_id, choix.info, choix.source = illisible
        choix.epingle = choix.channel_id == pinned
        # Sa page a répondu, sans un album : un constat, comme n'en avoir aucune.
        choix.sans_chaine_a_lui = bool(choix.info.get("nom") or choix.info.get("sans_page_artiste"))
    elif refusees:
        choix.sans_chaine_a_lui = True
        logger.info(f"Aucune page YouTube Music au nom de « {artist.name} » : pas d'auditeurs")
    else:
        logger.error(f"Artiste '{artist.name}' introuvable sur YouTube Music.")
    return choix


# ── Vidéos partagées entre plusieurs morceaux ────────────────────────────────
# Mesuré sur la base réelle le 2026-09-07 : 15 vidéos sont rattachées à
# plusieurs morceaux d'un MÊME artiste, 32 morceaux concernés. Deux causes, que
# rien ne distingue automatiquement :
#
#   · un lien Genius fautif — « Innocent » et « Interlude » (Jazzy Bazz)
#     pointent sur la même vidéo, qui n'appartient qu'à l'un des deux ;
#   · un CLIP DOUBLE légitime — `iIHdTMHWAic` s'intitule « B.B. Jacques -
#     Donjon & 2h22 » et couvre réellement les deux morceaux, qui existent par
#     ailleurs séparément en audio sur le canal « - Topic ».
#
# Dans les DEUX cas, attribuer les vues entières à chaque morceau les
# multiplie : l'album « Honeymoon » affichait 3 × 531 930 pour une vidéo vue
# 531 930 fois. Et aucune répartition n'est défendable — la vidéo est un objet,
# les morceaux sont trois.
#
# La règle est donc de NE PAS COMPTER, et de SIGNALER : c'est la doctrine du
# projet quand il n'y a pas d'oracle (cf. les titres tronqués du SNEP). Elle
# n'ampute rien définitivement — dès que le mauvais lien est rejeté (bouton ✖️),
# la vidéo cesse d'être partagée et recompte pour le morceau qui la garde.
#: Provenances d'un rattachement vidéo ↔ fiche qui l'AFFIRMENT (album du canal
#: YouTube Music, lien saisi à la main, lien donné par Genius) — contre la
#: recherche automatique, qui le SUPPOSE. `chaine_declaree` (2026-12-19) : la
#: vidéo d'une chaîne déclarée qui a fait naître la fiche hors plateformes.
_RATTACHEMENTS_AFFIRMES = frozenset({"ytm_album", "manual", "genius_media", "chaine_declaree"})


def porteurs_d_une_autre_version(vid_counts: dict, titres: dict, fiches: dict) -> list:
    """PUR. `[(track_id, video_id)]` : une vidéo partagée dont le TITRE ne
    désigne qu'une partie de ses fiches quitte les autres (2026-10-10, règle
    asymétrique `meme_version_publiee` — une performance compte pour
    l'original, jamais l'inverse ; un autre montage n'est pas la fiche).

    Mesuré : 21 vidéos partagées sur 98 (648 M de vues) étaient dans ce cas —
    le clip de « Trèfle d'Or » sur la fiche « (Version clip) », l'« OUTRO » de
    *FAITES PAS CHIER* sur « Outro (Labrador bleu) ». Partagées, elles
    n'étaient comptées par AUCUNE fiche. Titre inconnu ⇒ on ne conclut pas ;
    aucune fiche ne l'accepte ⇒ rien (c'est une erreur, pas un arbitrage).
    `titres` : `{video_id: titre}` ; `fiches` : `{track_id: fiche}`.
    """
    from types import SimpleNamespace

    from src.utils.version_descriptors import meme_version_publiee
    from src.utils.video_nommee import video_nomme

    def designe(fiche, titre) -> bool:
        # La vidéo NOMME la fiche (sinon « Glow In The Dark EP », l'EP entier,
        # serait donné au seul titre qu'il ne contredit pas) ET en est la
        # bonne version.
        return meme_version_publiee(fiche.title, titre) and video_nomme(
            fiche, SimpleNamespace(title=titre, source=None)
        )

    par_video: dict = {}
    for track_id, vids in vid_counts.items():
        for video_id in vids:
            par_video.setdefault(video_id, []).append(track_id)
    retraits = []
    for video_id, track_ids in par_video.items():
        titre = titres.get(video_id)
        if len(track_ids) < 2 or not titre:
            continue
        connus = [t for t in track_ids if t in fiches]
        ok = [t for t in connus if designe(fiches[t], titre)]
        if ok and len(ok) < len(connus):
            retraits += [(t, video_id) for t in connus if t not in ok]
    return retraits


def titre_d_une_autre_fiche(fiche, titre: str | None, fiches) -> bool:
    """PUR. Le résultat de recherche porte-t-il le titre EXACT d'une AUTRE
    fiche de l'artiste, et pas celui de `fiche` ? Mesuré le 2026-10-13 : la
    recherche de Kanye « Champions » a rendu l'audio de « Champion »
    (Graduation, 27 M de vues) — à une lettre près, la tolérance aux coquilles
    l'acceptait ; partagée, la vidéo n'était plus comptée par personne."""
    from src.utils.version_descriptors import titres_equivalents

    if not titre or titres_equivalents(fiche.title, titre):
        return False
    return any(
        autre is not fiche and autre.id != fiche.id and titres_equivalents(autre.title, titre)
        for autre in fiches
    )


_MARQUEURS_VIDEO = re.compile(
    r"\s*[\(\[][^\)\]]*\b(?:audio|clip|official|officiel|video|vid[ée]o|lyrics?|paroles"
    r"|visuali[sz]er)\b[^\)\]]*[\)\]]",
    re.IGNORECASE,
)


_INVITE_NU = re.compile(r"\s+(?:feat|ft)\.?\s+[^\(\[]*?(?=\s*[\(\[]|\s+[-–]\s|$)", re.IGNORECASE)


def titre_de_la_video(titre: str | None, artiste: str) -> str:
    """PUR. Le titre du MORCEAU dans un titre de vidéo : sans « Artiste - »
    en tête, sans « (Audio officiel) », « [Clip] », « (Lyrics) »."""
    from src.utils.title_matching import names_match_as_words

    t = _MARQUEURS_VIDEO.sub("", titre or "")
    # « Diam's Feat. X - Titre », « Titre Feat. X (Live …) » : l'invité part
    # SEUL — `strip_featuring` couperait jusqu'au bout du titre, groupes compris.
    t = _INVITE_NU.sub("", t)
    tete, sep, reste = t.partition(" - ")
    if sep and names_match_as_words(artiste, tete):
        t = reste
    return t.strip()


def fiche_que_la_video_nomme(fiche, titre_video: str | None, artiste: str, index: dict):
    """PUR. L'AUTRE fiche que le titre de la vidéo nomme — titres ÉQUIVALENTS,
    versions comprises (« (Live Au tour de ma bulle) » ne nomme pas l'original) —
    quand il ne nomme pas `fiche` ; seule de son titre, sinon None. `index` :
    titre normalisé → fiches."""
    from src.utils.version_descriptors import titres_equivalents

    titre = titre_de_la_video(titre_video, artiste)
    if not titre or titres_equivalents(fiche.title, titre):
        return None
    autres = [
        f
        for f in index.get(_normalize_title(titre), [])
        if f is not fiche and titres_equivalents(f.title, titre)
    ]
    return autres[0] if len(autres) == 1 else None


def videos_echangees(rangements, titres: dict, artiste: str, index: dict) -> dict:
    """PUR. La page d'album YTM range parfois deux vidéos chacune sous la piste
    de L'AUTRE : Diam's « Face au vide » portait « Diam's - À l'ombre de la
    lune (Audio officiel) », et inversement (2026-10-13). `rangements` :
    `[(fiche, video_id)]` de la page ; rend `{video_id: fiche}` pour les seuls
    échanges MUTUELS — mesuré, déplacer toute vidéo qui nomme une autre fiche
    envoyait les clips studio des lives et l'audio d'une a cappella sur
    l'original."""
    nomme = {}
    for fiche, video_id in rangements:
        autre = fiche_que_la_video_nomme(fiche, titres.get(video_id), artiste, index)
        if autre is not None:
            nomme[video_id] = (fiche, autre)
    sortie = {}
    for video_id, (fiche, autre) in nomme.items():
        if any(f is autre and a is fiche for f, a in nomme.values()):
            sortie[video_id] = autre
    return sortie


def rattachements_de_recherche_a_retirer(vid_counts: dict, sources: dict) -> list:
    """PUR. `[(track_id, video_id)]` : une vidéo partagée par plusieurs fiches,
    que l'une tient par un rattachement AFFIRMÉ et les autres par la seule
    RECHERCHE, appartient à la première (2026-09-24).

    Mesuré sur A2H : les fiches « (Live at AK Studios) » (session 2020) avaient
    reçu par recherche les vidéos de l'album REWORKS (2025, « (Acoustic) ») que
    le canal range sous d'autres fiches. Partagées, ces vidéos étaient écartées
    de TOUS les totaux — « De juillet à septembre (Acoustic) » restait à zéro.
    `sources` : `{(track_id, video_id): provenance}`.
    """
    par_video: dict = {}
    for track_id, vids in vid_counts.items():
        for video_id in vids:
            par_video.setdefault(video_id, []).append(track_id)
    retraits = []
    for video_id, track_ids in par_video.items():
        if len(track_ids) < 2:
            continue
        affirmes = [t for t in track_ids if sources.get((t, video_id)) in _RATTACHEMENTS_AFFIRMES]
        if not affirmes:
            continue
        retraits += [
            (t, video_id)
            for t in track_ids
            if sources.get((t, video_id)) == "search_auto" and t not in affirmes
        ]
    return sorted(retraits)


def videos_partagees(vid_counts: dict, tracks_par_id: dict | None = None) -> set:
    """videoId rattachés à PLUSIEURS morceaux, donc non attribuables à un seul.

    Fonction pure. `vid_counts` : `{track_id: {video_id: vues}}`. Avec
    `tracks_par_id`, les partages ÉVIDENTS en sont exclus (décision utilisateur
    2026-09-22, mesuré sur A2H) : un clip DOUBLE dont le titre nomme chaque
    morceau (« Avec une rose / Masterclass »), ou des DOUBLONS de fiche (même
    titre, même prise — « (Acoustic) » / « (Live at AK Studios) »). Ils ne
    figurent plus dans la liste « à vérifier » — mais restent NON comptés :
    attribuer la vidéo à chacun gonflerait le total d'album (3 × 531 930 pour
    « Honeymoon », le défaut d'origine).
    """
    vus_par = {}
    for track_id, vids in vid_counts.items():
        for video_id in vids:
            vus_par.setdefault(video_id, set()).add(track_id)
    partagees = {video_id for video_id, tracks in vus_par.items() if len(tracks) > 1}
    if tracks_par_id is None:
        return partagees
    return {v for v in partagees if not partage_evident(v, vus_par[v], tracks_par_id)}


def partage_evident(video_id: str, track_ids, tracks_par_id: dict) -> str | None:
    """« medley » (clip double), « doublon » (mêmes fiches), « reedition »
    (album et sa réédition, même durée) ou None."""
    from src.utils.version_descriptors import (
        doublons_evidents,
        medley_evident,
        reeditions_evidentes,
    )

    fiches = [tracks_par_id[t] for t in track_ids if t in tracks_par_id]
    titres = [f.title for f in fiches]
    if doublons_evidents([(f.title, f.album) for f in fiches]):
        return "doublon"
    if reeditions_evidentes([(f.title, f.album, f.duration) for f in fiches]):
        return "reedition"
    titre_video = next(
        (
            v.title
            for t in track_ids
            if t in tracks_par_id
            for v in tracks_par_id[t].videos
            if v.video_id == video_id and v.title
        ),
        None,
    )
    if medley_evident(titre_video, titres):
        return "medley"
    return None


def _rapport_partagees(partagees: set, vid_counts: dict, tracks_par_id: dict) -> list:
    """De quoi VÉRIFIER chaque vidéo partagée : son titre, son lien, ses morceaux.

    Le titre de la vidéo (`track_videos.title`, e21) est ce qui tranche entre le
    clip double et le lien fautif — quand il est connu, c'est-à-dire après une
    passe « vues des vidéos ». Sinon l'URL suffit à aller voir.
    """
    rapport = []
    for video_id in sorted(partagees):
        morceaux = sorted(
            tracks_par_id[tid].title for tid, vids in vid_counts.items() if video_id in vids
        )
        titre_video = next(
            (
                v.title
                for tid, vids in vid_counts.items()
                if video_id in vids
                for v in tracks_par_id[tid].videos
                if v.video_id == video_id and v.title
            ),
            None,
        )
        vues = next(vids[video_id] for vids in vid_counts.values() if video_id in vids)
        rapport.append(
            {
                "video_id": video_id,
                "url": f"https://www.youtube.com/watch?v={video_id}",
                "titre_video": titre_video,
                "vues": vues,
                "morceaux": morceaux,
            }
        )
    return rapport


_SOURCES_DUREE_VIDEO = frozenset({"youtube", "youtube_video", "youtube_officiel"})


def _durees_video_declarees(fiche) -> set:
    """Sources de durée tirées des vidéos que la fiche porte déjà."""
    return set(fiche.durations_observees or {}) & _SOURCES_DUREE_VIDEO


#: Recherche audio FAITE pour cette fiche (constat daté, `source_track_absences`) :
#: une fiche qui n'a que l'audio de Genius est cherchée une fois, puis au bout de
#: `settings.delai_constat_jours`.
RECHERCHE_FAITE = cle_absence("ytmusic", "recherche_audio")

#: Audios qu'une recherche ne ferait que retrouver.
_AUDIOS_CHERCHES = frozenset({"search_auto", "ytm_album", "manual"})


def a_chercher(fiche, exclues: set[str], deja_cherchee: bool) -> bool:
    """PUR. Faut-il chercher une version audio de cette fiche ? Oui sans audio
    dont les vues comptent ; non quand il vient déjà de la recherche, d'une page
    d'album ou d'un humain. L'audio que donne Genius n'est pas toujours le seul
    (2 879 fiches en ont un second, 8,2 milliards de vues, 2026-12-23) : une
    recherche, puis plus avant l'expiration du constat."""
    audios = {
        v.source
        for v in fiche.videos or []
        if v.kind == "audio" and v.video_id and v.video_id not in exclues
    }
    if not audios:
        return True
    return not (audios & _AUDIOS_CHERCHES) and not deja_cherchee


def update_ytmusic_streams(
    artist,
    data_manager,
    api=None,
    track_ids=None,
    should_stop=None,
    totaux_d_album: bool | None = None,
) -> dict:
    """Met à jour les streams YouTube Music des morceaux et albums de l'artiste.

    Args:
        artist: objet Artist avec `id` et `name`
        data_manager: instance de DataManager
        api: YTMusicAPI injecté (StreamsProvider) ; créé en interne si None
        track_ids: restreint les ÉCRITURES et le batch YouTube à ces morceaux
            (case « limiter aux morceaux cochés ») ; None = toute la discographie.
        should_stop: arrêt demandé (2026-12-06 ; avant, aucun point d'arrêt).
            Pendant la lecture des albums, rien n'est écrit : le gate d'identité
            a besoin du canal entier. Pendant les recherches audio, ce qui est
            trouvé est écrit (`result["interrompu"]`).
        totaux_d_album: écrire les totaux d'album. Par défaut, seulement sans
            `track_ids` ; True quand `track_ids` réunit tous les morceaux ACTIFS
            (artiste à pages désactivées), qui n'est pas une sélection.

    Le PARCOURS du canal reste entier même sous sélection : le gate d'identité
    confronte la discographie COMPLÈTE du canal à la base, et le restreindre lui
    ôterait ce qui lui permet de conclure. Seul le coûteux — les compteurs de
    vues — est restreint.

    Sous une vraie sélection, les TOTAUX D'ALBUM ne sont pas écrits : ils s'additionnent
    sur tous les morceaux du disque, dont les compteurs ne sont justement plus
    demandés. Les écrire donnerait un total silencieusement amputé, plus faux
    que pas de total du tout.

    Returns:
        dict résumé {matched, unmatched, albums_processed, yt_api_calls, unmatched_titles}
    """
    result = {
        "matched": 0,
        "unmatched": 0,
        "albums_processed": 0,
        #: Pages d'album à réponse vide (bridage YTM) : non lues ce run.
        "albums_brides": [],
        "yt_api_calls": 0,
        "unmatched_titles": [],
        "feats_covered": 0,  # morceaux hors canal résolus via un lien YouTube
        "ambiguous": 0,  # titres homonymes passés à l'étape 4 (pas d'écriture au hasard)
        # Morceaux dont le total additionne PLUSIEURS vidéos (clip + audio, ou
        # plusieurs éditions). C'est la mesure de ce que la table `track_videos`
        # apporte : avant e20, ces morceaux ne comptaient qu'une de leurs vidéos.
        "multi_video": 0,
        # Vidéos rattachées à plusieurs morceaux : écartées de la somme, et
        # décrites pour que l'utilisateur puisse trancher (clip double légitime
        # ou lien fautif). `vues_non_attribuees` chiffre ce que ça laisse de côté.
        "videos_partagees": [],
        "partages_evidents": 0,  # clips doubles et doublons de fiche : non comptés, non listés
        "vues_non_attribuees": 0,
        #: Vidéos trouvées par RECHERCHE retirées d'une fiche, le canal ou un lien
        #: manuel les rattachant à une autre (2026-09-24).
        "recherches_ecartees": 0,
        #: Arrêt demandé en route : le run n'est pas complet.
        "interrompu": False,
        #: Aucune page YouTube Music n'est au nom de l'artiste (elles ont répondu).
        "sans_chaine_a_lui": False,
    }
    should_stop = should_stop or (lambda: False)
    if totaux_d_album is None:
        totaux_d_album = track_ids is None

    if api is None:
        api = YTMusicAPI()

    # ── Étape 0 : la chaîne de l'artiste ───────────────────────────────────────
    # db_tracks lu UNE fois : trouve la chaîne et départage les homonymes (0), puis
    # sert au gate d'identité (1b).
    db_tracks = data_manager.get_artist_tracks(artist.id)
    db_norm_albums = {_normalize_title(t.album) for t in db_tracks if t.album}
    choix = choisir_le_canal(api, artist, data_manager, db_tracks, db_norm_albums)
    if choix.pin_a_retirer:
        if choix.pin_d_un_autre:
            data_manager.oublier_auditeurs_ytm(artist.id)
        data_manager.clear_artist_ytm_channel(artist.id)
    channel_id, channel_source = choix.channel_id, choix.source
    artist_info = choix.info or {"albums": [], "monthly_listeners": None}
    result["sans_chaine_a_lui"] = choix.sans_chaine_a_lui
    # 6E (2026-09-24) : sans canal lisible (ou validé), les passes par LIEN
    # YouTube tournent quand même — leur identité est le lien, pas le canal. Elles
    # relisent toutes les vidéos DÉJÀ connues de chaque fiche (audio du canal vues
    # aux runs précédents comprises) : les totaux restent complets.
    canal_ok = choix.info is not None

    albums = artist_info["albums"]
    ytm_monthly_listeners = artist_info["monthly_listeners"]

    if not albums:
        canal_ok = False
    if not albums and not choix.sans_chaine_a_lui:
        # Rien de lisible, recherche comprise : ce n'est PAS « aucun stream »,
        # c'est un canal introuvable — le dire au bilan, pas seulement au log.
        logger.error(
            f"Aucun album YTMusic lisible pour '{artist.name}' (canal {channel_id}, "
            f"{channel_source}) — renseigne le champ « Canal YTM » (@handle)"
        )
        result["canal_introuvable"] = {"channel_id": channel_id, "channel_source": channel_source}
        canal_ok = False

    if not db_tracks:
        logger.warning(
            f"Base vide pour '{artist.name}' — rien à valider ni à écrire "
            "(récupère d'abord la discographie)."
        )
        result["identity"] = {
            "status": "aborted",
            "channel_id": channel_id,
            "channel_source": channel_source,
            "matched": 0,
            "ytm_titles": 0,
            "ratio": 0.0,
            "album_overlap": 0,
        }
        return result

    # ── Étape 1 : collecter tous les tracks via ytmusicapi (zéro quota YT) ───
    # Une LISTE : un single au nom de son album, ou une seconde édition, écrasait
    # la tracklist déjà lue (dictionnaire par titre ; 410 pistes perdues chez 32
    # artistes, 2026-12-22).
    disques: list[tuple[str, list[dict]]] = []
    disques_lus: set[str] = set()
    all_video_ids: list[str] = []

    def de_la_suite(disque: str, piste: dict) -> bool:
        """La piste désigne une fiche, et son enregistrement (`piste_concorde`), sans
        prendre la vidéo qu'un humain a donnée à une autre."""
        if piste["video_id"] in posees_a_la_main:
            return False
        fiches = track_index.get(_normalize_title(piste["title"]), [])
        return any(piste_concorde(disque, piste.get("duree"), f) for f in fiches)

    def lire_les_disques(a_lire: list[dict], cache: CacheDesDisques | None = None) -> bool:
        """Leurs pistes, dans `disques`. False : arrêt demandé en route."""
        for album_info in a_lire:
            if should_stop():
                logger.info("⏹️ Arrêt demandé pendant la lecture des albums YTM — rien d'écrit")
                result["interrompu"] = True
                return False
            browse_id = album_info["browseId"]
            if browse_id in disques_lus:
                continue
            disques_lus.add(browse_id)
            raw_tracks = cache.pistes(browse_id) if cache else None
            if raw_tracks is None:
                raw_tracks = api.get_album_tracks_raw(browse_id)
                if cache and raw_tracks:
                    cache.garder(browse_id, raw_tracks)
            if raw_tracks is None:
                # Bridé ou en erreur : l'album est sauté, pas vidé. Ses vidéos déjà connues
                # en base restent mesurées (étape 3b, par lien) ; le bilan le dit.
                result["albums_brides"].append(album_info["title"])
                continue
            if cache:
                raw_tracks = [p for p in raw_tracks if de_la_suite(album_info["title"], p)]
            disques.append((album_info["title"], raw_tracks))
            all_video_ids.extend(t["video_id"] for t in raw_tracks if t.get("video_id"))
        return True

    if canal_ok and not lire_les_disques(albums):
        return result

    logger.info(
        f"ytmusicapi : {len(albums)} album(s), "
        f"{sum(len(v) for _, v in disques)} tracks, "
        f"{len(all_video_ids)} videoId collectés"
    )

    # ── Étape 1b : GATE d'identité — valider le canal AVANT toute écriture ────
    # Placé AVANT fetch_view_counts_batch (économise le quota YT en cas d'abort)
    # ET avant le write des auditeurs mensuels.
    db_norm_titles = {_normalize_title(t.title) for t in db_tracks}
    report = _channel_identity_report(
        [v for _, v in disques], db_norm_titles, [a["title"] for a in albums], db_norm_albums
    )
    result["identity"] = {"channel_id": channel_id, "channel_source": channel_source, **report}

    if not canal_ok:
        result["identity"]["status"] = "aborted"
    elif _identity_suspect(report):
        if channel_source == "manual":
            logger.warning(
                f"⚠️ Canal YTM manuel à l'identité divergente "
                f"({report['matched']}/{report['ytm_titles']} titres, "
                f"ratio {report['ratio']:.0%}) — écriture maintenue (saisie manuelle)."
            )
            result["identity"]["status"] = "warning"
        else:
            logger.error(
                f"🚨 Identité du canal YTM suspecte pour '{artist.name}' "
                f"({report['matched']}/{report['ytm_titles']} titres retrouvés, "
                f"ratio {report['ratio']:.0%}, {report['album_overlap']} album(s) commun(s)) "
                "— rien n'est écrit depuis ce canal (les liens YouTube connus restent "
                "mesurés). Épingle le bon canal (@handle) dans la fenêtre Nb Streams."
            )
            if choix.epingle and channel_source == "inferred":
                data_manager.clear_artist_ytm_channel(artist.id)
                logger.info("Canal inféré erroné dé-épinglé (ré-inférence au prochain run).")
            result["identity"]["status"] = "aborted"
            # 6E : on OUBLIE ce que ce canal a donné, on garde les passes par lien.
            canal_ok = False
            disques, all_video_ids, ytm_monthly_listeners = [], [], None
    else:
        result["identity"]["status"] = "ok"
        # Canal validé : persister le pin inféré/recherché MAINTENANT (jamais
        # par-dessus un manuel, qui est déjà en base avec sa propre source).
        if channel_source != "manual":
            try:
                data_manager.set_artist_ytm_channel(artist.id, channel_id, source="inferred")
            except SQLAlchemyError:
                pass

    # Index titre normalisé → morceaux de la base. Construit AVANT le batch : il
    # sert aussi à savoir quelles vidéos du canal appartiennent aux morceaux
    # retenus, donc quelles vues demander.
    track_index: dict[str, list] = {}
    for t in db_tracks:
        track_index.setdefault(_normalize_title(t.title), []).append(t)

    #: Les vidéos posées à la main : la suite du canal n'a rien à en dire.
    posees_a_la_main = {
        v.video_id for t in db_tracks for v in t.videos or [] if v.source == "manual"
    }

    # ── Étape 1c : la SUITE des rayons (la page artiste n'en montre que dix) ──
    # Après le gate : son périmètre ne change pas, et un canal refusé ne coûte rien.
    if canal_ok and artist_info.get("suites"):
        suite, complet = api.suite_des_disques(artist_info)
        if not complet:
            result["albums_brides"].append("(suite de la liste des disques)")
        cache = CacheDesDisques()
        fini = lire_les_disques(suite, cache)
        cache.enregistrer()
        if not fini:
            return result
        result["disques_de_la_suite"] = len(suite)
        logger.info(f"ytmusicapi : {len(suite)} disque(s) au-delà de la page artiste")

    # Auditeurs mensuels : écrits APRÈS validation (jamais sur un homonyme).
    if canal_ok and ytm_monthly_listeners:
        data_manager.update_artist_monthly_listeners(artist.id, ytm_listeners=ytm_monthly_listeners)
        logger.info(f"Auditeurs mensuels YTMusic : {ytm_monthly_listeners:,}")

    def retenu(track_id) -> bool:
        """Ce morceau fait-il partie de la sélection ? (True si aucune sélection)"""
        return track_ids is None or track_id in track_ids

    if track_ids is not None:
        interessantes = {
            entry["video_id"]
            for _, raw_tracks in disques
            for entry in raw_tracks
            if entry.get("video_id")
            for candidats in [track_index.get(_normalize_title(entry["title"]), [])]
            if len(candidats) == 1 and retenu(candidats[0].id)
        }
        all_video_ids = [v for v in all_video_ids if v in interessantes]
        logger.info(
            f"🎯 {len(track_ids)} morceau(x) retenu(s) (actifs ou cochés), "
            f"{len(all_video_ids)} vidéo(s) du canal à mesurer"
        )

    # ── Étape 2 : UNE seule passe YouTube Data API v3 pour tous les IDs ──────
    # Le même appel rapporte la durée et la chaîne de chaque vidéo (même quota).
    details_videos: dict = {}
    view_counts = api.fetch_view_counts_batch(all_video_ids, details=details_videos)
    # Estimer le nb de requêtes effectuées
    result["yt_api_calls"] = (len(all_video_ids) + 49) // 50 if all_video_ids else 0

    # ── Étape 3 : matching DB + vidéos du CANAL ───────────────────────────────
    covered_track_ids = set()  # tracks dont les streams ont été résolus (passe albums)
    # track_id → {videoId: count} : un morceau sur PLUSIEURS éditions d'album a
    # des videoIds distincts → SOMME des compteurs, dédupliquée par videoId
    # (la même vidéo listée sur deux éditions n'est comptée qu'une fois).
    # C'est le dictionnaire LUI-MÊME qui déduplique : il n'y a pas de somme sur
    # une liste où une vidéo pourrait figurer deux fois.
    vid_counts: dict[int, dict[str, int]] = {}
    # track_id → {videoId: TrackVideo} à enregistrer (e20). Ce que CETTE passe a
    # vu, pas la liste complète : l'écrivain est additif.
    videos_vues: dict[int, dict[str, TrackVideo]] = {}

    echanges = videos_echangees(
        [
            (candidats[0], entry["video_id"])
            for _, raw_tracks in disques
            for entry in raw_tracks
            if entry.get("video_id")
            for candidats in [track_index.get(_normalize_title(entry["title"]), [])]
            if len(candidats) == 1
        ],
        {v: (d or {}).get("title") for v, d in details_videos.items()},
        artist.name,
        track_index,
    )
    for album_title, raw_tracks in disques:
        for entry in raw_tracks:
            streams = api.resolve_streams(entry, view_counts)
            norm = _normalize_title(entry["title"])
            candidates = track_index.get(norm, [])

            if len(candidates) > 1:
                # HOMONYMES en base (deux morceaux distincts au même titre, ex.
                # "MEILLEUR" Souffrance vs "Meilleur" Goldee Money) : ne pas
                # écrire au hasard — les étapes 3b/4 (lien YouTube EXACT par
                # morceau) couvriront chacun individuellement.
                result["ambiguous"] += 1
                logger.info(
                    f"⚠️ Titre ambigu ({len(candidates)} morceaux en base), "
                    f"laissé aux liens par morceau : '{entry['title']}'"
                )
                continue

            matched_track = candidates[0] if candidates else None
            if matched_track and entry.get("video_id") in echanges:
                logger.info(
                    f"↔ Vidéo de « {entry['title']} » rendue à « "
                    f"{echanges[entry['video_id']].title} » (la page d'album les a échangées)"
                )
                matched_track = echanges[entry["video_id"]]
            if (
                matched_track
                and titre_generique(entry["title"])
                and not meme_disque(album_title, matched_track.album)
            ):
                # Un titre générique ne désigne une fiche qu'avec son disque
                # (2026-10-29) : l'« Outro » de Népal (*444 Nuits*) se posait
                # sur celui de Di-Meh (*Reste Calme*), avec sa durée.
                logger.info(
                    f"⏭️ « {entry['title']} » de « {album_title} » non rattaché à la fiche "
                    f"de « {matched_track.album} » (titre générique, autre disque)"
                )
                matched_track = None
            if matched_track and disque_d_une_autre_version(album_title, matched_track):
                logger.info(
                    f"⏭️ « {entry['title']} » de « {album_title} » non rattaché à "
                    f"« {matched_track.title} » (le disque est celui d'une autre version)"
                )
                matched_track = None
            if matched_track:
                if streams is not None and retenu(matched_track.id):
                    video_id = entry.get("video_id")
                    # Préfixe = `TrackRepository.COMPTEUR_SANS_VIDEO`.
                    vid = video_id or f"_novid_{album_title}_{norm}"
                    vid_counts.setdefault(matched_track.id, {})[vid] = streams
                    covered_track_ids.add(matched_track.id)
                    if video_id:
                        videos_vues.setdefault(matched_track.id, {})[video_id] = TrackVideo(
                            video_id=video_id,
                            url=f"https://www.youtube.com/watch?v={video_id}",
                            source="ytm_album",
                            # Vues enregistrées SEULEMENT quand elles viennent du
                            # compteur exact de l'API : `resolve_streams` retombe
                            # sinon sur le « 1,2 M » arrondi d'ytmusicapi, qu'on
                            # ne veut pas figer comme une mesure.
                            views=view_counts.get(video_id),
                        )
                result["matched"] += 1
                logger.debug(
                    f"✅ Match YTM: '{entry['title']}' → " f"{streams:,}"
                    if streams is not None
                    else f"✅ Match YTM: '{entry['title']}' (streams N/A)"
                )
            else:
                result["unmatched"] += 1
                result["unmatched_titles"].append(entry["title"])
                logger.debug(f"⚠️ Pas de match DB: '{entry['title']}'")

        # Sous SÉLECTION, pas de total d'album : il s'additionne sur tous les
        # morceaux du disque, dont les compteurs ne sont plus demandés. L'écrire
        # donnerait un total amputé — plus faux que pas de total du tout.
        # Le total d'ALBUM ne s'écrit plus ici (page album = pistes audio
        # seules) : il est recalculé en fin de run depuis les morceaux, clips
        # compris, plus les clips doubles (`streams_calculator.totaux_albums_ytm`).

        result["albums_processed"] += 1

    # ── Étape 3b : les vidéos HORS canal DÉJÀ connues de la base ──────────────
    # Le clip officiel d'un morceau ne vit presque jamais sur le canal
    # « - Topic » : il vient du catalogue Genius (`youtube_url`) ou d'une
    # validation manuelle, et porte un videoId DIFFÉRENT de la version audio.
    # Jusqu'au 2026-09-07 il n'était additionné qu'à l'étape 4, réservée aux
    # feats repérés par Kworb — un morceau d'album gardait donc les seules vues
    # de son audio, et celles de son clip n'étaient comptées nulle part
    # (mesuré sur « Magot » et « Déluge »). Elles le sont ici, pour TOUS les
    # morceaux, et sans requête supplémentaire : les identifiants sont en base,
    # ils rejoignent simplement le batch de l'étape 5.
    extras: dict[int, dict[str, TrackVideo]] = {}
    for t in db_tracks:
        if not retenu(t.id):
            continue
        connues = {v.video_id: v for v in t.videos if v.video_id}
        clip_vid = _extract_video_id(t.youtube_url)
        if clip_vid and clip_vid not in connues:
            connues[clip_vid] = TrackVideo(
                video_id=clip_vid, url=t.youtube_url, source=t.youtube_url_source
            )
        # Ce que la passe canal vient de chiffrer n'a pas à être redemandé.
        deja_chiffrees = set(vid_counts.get(t.id, {}))
        for video_id, video in connues.items():
            if video_id not in deja_chiffrees:
                extras.setdefault(t.id, {})[video_id] = video

    # ── Étape 4 : DÉCOUVRIR une version audio pour les morceaux hors canal ────
    # Les feats sortis sur les albums d'AUTRES artistes ne passent pas par le
    # canal YTM de l'artiste : leur audio n'est connu de personne. On la cherche
    # (ytmusicapi, filter=songs, avec cache), et seulement pour ceux que Kworb a
    # repérés — une recherche coûte une requête par morceau, et ce gate est ce
    # qui empêche d'en lancer une pour toute la discographie.
    tracks_par_id = {t.id: t for t in db_tracks}
    constats = SourceUsageRepository(data_manager.engine)
    deja_cherchees = constats.absences_recentes(
        [RECHERCHE_FAITE], datetime.now() - timedelta(days=settings.delai_constat_jours)
    )
    from src.utils.vues_comptees import cles_validees, videos_exclues

    valides = cles_validees(data_manager, artist.id)
    candidates = [
        t
        for t in db_tracks
        if t.id not in covered_track_ids
        and t.streams.spotify_streams is not None  # repéré sur Kworb
        and retenu(t.id)
        and a_chercher(t, videos_exclues(t, t.videos or [], valides), t.id in deja_cherchees)
    ]
    cherchees: list[tuple[int, datetime]] = []
    if candidates:
        try:
            from src.config import YOUTUBE_CONFIDENCE_THRESHOLD
            from src.youtube.youtube_searcher import YouTubeSearcher

            searcher = YouTubeSearcher()
        except (ImportError, YTMusicError, requests.RequestException, OSError) as e:
            logger.warning(f"Recherche audio YTM indisponible ({e}) — clips seulement")
            searcher, YOUTUBE_CONFIDENCE_THRESHOLD = None, 1.1

        for t in candidates:
            if not searcher:
                continue
            if should_stop():
                # Les recherches faites restent au cache (`youtube_cache.db`) :
                # le run suivant les relit sans réseau.
                logger.info("⏹️ Arrêt demandé — recherches audio interrompues, le trouvé est écrit")
                result["interrompu"] = True
                break
            try:
                # Pour un feat, chercher sous l'artiste PRINCIPAL (meilleur rappel).
                # Règle PARTAGÉE (`youtube_utils`) : c'est elle qui détermine la
                # clé du cache de recherche, qu'un rejet doit pouvoir purger.
                results = searcher.search_track(
                    artiste_de_recherche(t, artist.name),
                    t.title,
                    max_results=5,
                    album=t.album,
                    artistes_connus=tuple(artistes_connus(t)),
                    garde=garde_parmi(t, db_tracks, EXCLUES_YOUTUBE),
                )
                best = results[0] if results else None
                if best and not best.get("is_search_url"):
                    cherchees.append((t.id, datetime.now()))  # YTM a répondu
                if (
                    best
                    and not best.get("is_search_url")
                    and best.get("relevance_score", 0) >= YOUTUBE_CONFIDENCE_THRESHOLD
                    and best.get("video_id")
                    and not titre_d_une_autre_fiche(t, best.get("title"), db_tracks)
                ):
                    video_id = best["video_id"]
                    extras.setdefault(t.id, {}).setdefault(
                        video_id,
                        TrackVideo(
                            video_id=video_id,
                            url=f"https://www.youtube.com/watch?v={video_id}",
                            source="search_auto",
                            # Ce que la recherche a vu : le verdict des vues
                            # comptées la rejuge au score courant (e60).
                            recherche={
                                "titre": best.get("title"),
                                "artistes": best.get("artists")
                                or [best.get("channel_title") or ""],
                                "album": best.get("album"),
                            },
                        ),
                    )
            except (AttributeError, TypeError, KeyError, IndexError) as e:
                logger.debug(f"Recherche audio YTM échouée '{t.title}': {e}")
        constats.constater_absences(RECHERCHE_FAITE, cherchees)

    # ── Étape 5 : UN batch pour toutes les vidéos hors canal ──────────────────
    if extras:
        all_extra_vids = sorted({v for videos in extras.values() for v in videos})
        logger.info(
            f"🎬 Vidéos hors canal : {len(extras)} morceau(x), "
            f"{len(all_extra_vids)} vidéo(s) (clip Genius, lien manuel, audio trouvée)"
        )
        extra_counts = api.fetch_view_counts_batch(all_extra_vids, details=details_videos)
        result["yt_api_calls"] += (len(all_extra_vids) + 49) // 50
        for track_id, videos in extras.items():
            for video_id, video in videos.items():
                vues = extra_counts.get(video_id)
                if vues is None:
                    logger.debug(f"⚠️ Vidéo sans viewCount : {video_id} (track #{track_id})")
                    continue
                vid_counts.setdefault(track_id, {})[video_id] = vues
                video.views = vues
                videos_vues.setdefault(track_id, {})[video_id] = video
                if track_id not in covered_track_ids:
                    covered_track_ids.add(track_id)
                    result["feats_covered"] += 1

    # ── Étape 6 : écriture des faits — une vidéo comptée une fois ────────────
    # La somme porte sur un dict indexé par videoId : si le lien Genius EST la
    # vidéo audio du canal, elle n'est comptée qu'une fois.
    #
    # Les vidéos PARTAGÉES entre plusieurs morceaux sont écartées de la somme
    # (cf. `videos_partagees`) et signalées : on refuse de conclure plutôt que
    # de multiplier un même compteur.
    # Une vidéo que le canal (ou un lien manuel / Genius) donne à une fiche
    # n'appartient pas à la fiche qui ne l'a trouvée que par recherche.
    sources = {(t.id, v.video_id): v.source for t in db_tracks for v in (t.videos or []) if t.id}
    for track_id, vids in videos_vues.items():
        for video_id, video in vids.items():
            sources[(track_id, video_id)] = video.source or sources.get((track_id, video_id))
    for track_id, video_id in rattachements_de_recherche_a_retirer(vid_counts, sources):
        vid_counts[track_id].pop(video_id, None)
        videos_vues.get(track_id, {}).pop(video_id, None)
        data_manager.forget_track_video(track_id, video_id)
        fiche = tracks_par_id.get(track_id)
        if (
            fiche is not None
            and fiche.youtube_url_source == "search_auto"
            and video_id in (fiche.youtube_url or "")
        ):
            data_manager.clear_track_youtube_link(track_id)
        result["recherches_ecartees"] += 1
        logger.info(
            f"🧹 Vidéo {video_id} retirée de « {fiche.title if fiche else track_id} » "
            "(trouvée par recherche, rattachée ailleurs par le canal ou à la main)"
        )

    # Une vidéo partagée dont le titre ne désigne qu'une partie de ses fiches
    # quitte les autres — refus MÉMORISÉ, sinon le lien Genius la reposerait.
    from src.utils.corrections_fiches import memoriser_video_refusee

    titres_videos = {
        v: (details_videos.get(v) or {}).get("title")
        for vids in vid_counts.values()
        for v in vids
        if (details_videos.get(v) or {}).get("title")
    }
    for t in db_tracks:
        for v in t.videos or []:
            if v.title:
                titres_videos.setdefault(v.video_id, v.title)
    for track_id, video_id in porteurs_d_une_autre_version(
        vid_counts, titres_videos, tracks_par_id
    ):
        if sources.get((track_id, video_id)) == "manual":
            continue  # un choix humain ne se défait jamais par règle (2026-12-23)
        vid_counts[track_id].pop(video_id, None)
        videos_vues.get(track_id, {}).pop(video_id, None)
        fiche = tracks_par_id[track_id]
        memoriser_video_refusee(fiche, video_id, origine="regle:autre_version")
        data_manager.forget_track_video(track_id, video_id)
        if video_id in (fiche.youtube_url or ""):
            data_manager.clear_track_youtube_link(track_id)
        result["recherches_ecartees"] += 1
        logger.info(
            f"🧹 Vidéo « {titres_videos.get(video_id)} » retirée de « {fiche.title} » "
            "(elle désigne une autre version, portée aussi par la bonne fiche)"
        )

    partagees = videos_partagees(vid_counts)
    a_verifier = videos_partagees(vid_counts, tracks_par_id)
    result["partages_evidents"] = len(partagees - a_verifier)
    vues_par_video = {vid: n for vids in vid_counts.values() for vid, n in vids.items()}
    result["videos_partagees"] = _rapport_partagees(a_verifier, vid_counts, tracks_par_id)
    # Montant que la règle laisse de côté : une perte assumée doit être VISIBLE,
    # sans quoi elle se lit comme une baisse inexpliquée des compteurs.
    result["vues_non_attribuees"] = sum(vues_par_video.get(vid, 0) for vid in partagees)

    # Une vidéo liée par Genius qui ne nomme pas le morceau (pub, podcast,
    # sketch) ne compte pas ses vues, sauf validation ✔️ (décision utilisateur
    # 2026-10-10, `utils.vues_comptees`).
    titres_connus = {(t.id, v.video_id): v.title for t in db_tracks for v in (t.videos or [])}
    recherches = {(t.id, v.video_id): v.recherche for t in db_tracks for v in (t.videos or [])}
    for track_id, vids in videos_vues.items():
        for video_id, video in vids.items():
            if video.recherche:
                recherches[(track_id, video_id)] = video.recherche
    result["vues_ecartees"] = 0
    for track_id, vids in sorted(vid_counts.items()):
        fiche = tracks_par_id.get(track_id)
        exclues = (
            videos_exclues(
                fiche,
                [
                    SimpleNamespace(
                        video_id=v,
                        title=(details_videos.get(v) or {}).get("title")
                        or titres_connus.get((track_id, v)),
                        source=sources.get((track_id, v)),
                        recherche=recherches.get((track_id, v)),
                        duration=(details_videos.get(v) or {}).get("duration"),
                    )
                    for v in vids
                ],
                valides,
            )
            if fiche is not None
            else set()
        )
        result["vues_ecartees"] += sum(vids[v] for v in exclues if v in vids)
        comptees = {v: n for v, n in vids.items() if v not in partagees and v not in exclues}
        # Le run ne calcule pas le total : il enregistre des FAITS — les vidéos
        # et leurs vues exactes (`record_track_videos`, plus bas), et ici les
        # compteurs sans mesure exacte (piste sans videoId, compteur arrondi
        # d'ytmusicapi). `ytm_streams` n'est calculé que par le repository
        # (`_rematerialiser_fiche`, 2026-10-20) ; vide, le fait précédent tombe.
        mesurees = videos_vues.get(track_id, {})
        data_manager.record_ytm_compteurs(
            track_id,
            {v: n for v, n in comptees.items() if v not in mesurees or mesurees[v].views is None},
        )
        if not comptees and exclues:
            # Sa seule vidéo n'est pas le morceau : un ancien total la compterait
            # encore — il est recalculé (vidé s'il ne reste rien).
            data_manager.recalculer_vues_ytm(track_id)
            continue
        if not comptees:
            # Toutes ses vidéos sont PARTAGÉES : leurs vues comptent au niveau de
            # l'album (clips doubles, décision du 2026-10-10), jamais sur la
            # fiche. Garder l'ancien total les comptait deux fois (2026-10-11 :
            # 17 fiches, 26 M de vues) ; le recalcul VIDE la colonne (NULL, pas
            # 0 — « jamais écouté » ne s'écrit pas) faute de vidéo propre.
            data_manager.recalculer_vues_ytm(track_id)
            logger.info(
                f"⏸️ « {tracks_par_id[track_id].title} » : "
                "aucune vidéo qui lui soit propre — total recalculé sans les partagées"
            )
            continue
        if len(comptees) > 1:
            result["multi_video"] += 1
            titre = tracks_par_id[track_id].title if track_id in tracks_par_id else track_id
            logger.debug(f"🎛️ « {titre} » : {len(comptees)} vidéos comptées")

    for track_id, videos in videos_vues.items():
        # La durée de CHAQUE vidéo (e62), lue par le même appel que ses vues :
        # celle de la fiche n'en est qu'un verdict (étape 7), et une vidéo
        # partagée par deux pages ne se départage que par la sienne.
        for video_id, video in videos.items():
            detail = details_videos.get(video_id) or {}
            if detail.get("duration"):
                video.duration = detail["duration"]
            # Sa chaîne (e63), du même appel : elle dit à quelle page revient
            # une vidéo partagée, et trahit un lien vers le morceau d'un autre.
            video.channel = detail.get("channel") or video.channel
            video.channel_id = detail.get("channel_id") or video.channel_id
        data_manager.record_track_videos(track_id, list(videos.values()))

    # Totaux d'ALBUM : les morceaux tels qu'écrits ci-dessus + les clips doubles
    # (décision utilisateur 2026-10-10). Sous SÉLECTION, rien : un total qui
    # s'additionne sur des compteurs non relus serait amputé.
    if totaux_d_album:
        from src.utils.streams_calculator import totaux_albums_ytm

        for titres, total in totaux_albums_ytm(data_manager.get_artist_tracks(artist.id)).values():
            if total > 0:
                for titre in titres:
                    data_manager.update_album_ytm_streams(artist.id, titre, total)

    # ── Étape 7 : durée d'après les vidéos PROPRES à la fiche (2026-09-27) ────
    # Audio d'une chaîne Topic = le fichier du distributeur ; vidéo ordinaire
    # seulement hors plateformes (cf. `duree_youtube`). Une vidéo partagée par
    # plusieurs fiches (clip double compris) ne dit la durée d'aucune.
    from src.utils.chaines_youtube import nature_de
    from src.utils.corrections_fiches import videos_refusees
    from src.utils.video_nommee import video_nomme
    from src.utils.vues_comptees import recherche_valide

    result["durees_youtube"] = 0
    result["durees_youtube_retirees"] = 0
    for track_id, vids in vid_counts.items():
        fiche = tracks_par_id.get(track_id)
        if fiche is None:
            continue
        # Une vidéo REFUSÉE à la main ne s'écrit plus sur la fiche ; la recherche
        # la revoit pourtant, et rendait sa durée (JeanJass « Disconnect » : 366 s
        # pour 266 s, 2026-12-23).
        refusees = videos_refusees(fiche)
        propres = [
            {**details_videos[v], "source": sources.get((track_id, v))}
            for v in vids
            if v not in partagees and v in details_videos and v not in refusees
            # Ni une vidéo de la recherche que le score courant refuse, fût-elle
            # l'audio d'une chaîne Topic : Django « Chaos » prenait les 5:37 du
            # « Chaos » de Jango Jack (2026-10-20).
            and (
                sources.get((track_id, v)) != "search_auto"
                or recherche_valide(
                    fiche, recherches.get((track_id, v)), details_videos[v].get("duration")
                )
            )
        ]
        verdict = duree_a_declarer(
            propres,
            not fiche.spotify_id and not fiche.deezer_id,
            titre_fiche=fiche.title,
            # Le juge du panneau « À trancher » (🎬 vidéo étrangère) : une
            # vidéo qui ne nomme pas le morceau ne lui donne pas sa durée.
            recevable=lambda v, fiche=fiche: video_nomme(
                fiche, SimpleNamespace(title=v.get("title"), source=v.get("source"))
            ),
            nature=lambda v: nature_de(artist.name, v),
        )
        if verdict and data_manager.record_duration_observation(track_id, *verdict):
            result["durees_youtube"] += 1
        # Toutes ses vidéos relues : le verdict de ce run fait foi, une durée
        # vidéo d'un run passé qu'il ne justifie plus part (2026-10-27, « La
        # balade des indépendants (Remix) » gardait 257 s d'une vidéo de FLYNTMC
        # rangés en audio Topic, contre 399 s Spotify). Une vidéo restée sans
        # réponse de l'API : rien ne se retire (absent ≠ échec).
        connues = set(vids) | {v.video_id for v in fiche.videos if v.video_id}
        clip_vid = _extract_video_id(fiche.youtube_url)
        if clip_vid:
            connues.add(clip_vid)
        if _durees_video_declarees(fiche) - {verdict and verdict[1]} and all(
            v in details_videos for v in connues
        ):
            result["durees_youtube_retirees"] += data_manager.retirer_durees_video(
                track_id, sauf=verdict[1] if verdict else None
            )
    # Une fiche qui n'a plus AUCUNE vidéo n'a plus de provenance pour une durée
    # vidéo (« Feel A Way » : 252 s sans vidéo, contre 213 s Spotify).
    for fiche in tracks_par_id.values():
        if (
            fiche.id not in vid_counts
            and retenu(fiche.id)
            and not any(v.video_id for v in fiche.videos)
            and not _extract_video_id(fiche.youtube_url)
            and _durees_video_declarees(fiche)
        ):
            result["durees_youtube_retirees"] += data_manager.retirer_durees_video(fiche.id)
    if result["durees_youtube_retirees"]:
        logger.info(
            f"⏱️ Durée YouTube retirée sur {result['durees_youtube_retirees']} observation(s) "
            "que les vidéos ne justifient plus"
        )
    if result["durees_youtube"]:
        logger.info(f"⏱️ Durée YouTube déclarée pour {result['durees_youtube']} morceau(x)")

    logger.info(
        f"YTMusic terminé : {result['matched']} matchés, "
        f"{result['unmatched']} non matchés, "
        f"{result['feats_covered']} morceau(x) hors canal via lien YouTube, "
        f"{result['multi_video']} morceau(x) à plusieurs vidéos, "
        f"{result['albums_processed']} albums, "
        f"{result['yt_api_calls']} requête(s) YouTube API"
    )
    if result["unmatched_titles"]:
        logger.warning(f"Titres YTMusic non matchés : {result['unmatched_titles']}")

    return result


# ── CLI standalone ────────────────────────────────────────────────────────────

if __name__ == "__main__":
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    import argparse

    parser = argparse.ArgumentParser(
        description="Met à jour les streams YouTube Music pour un artiste"
    )
    parser.add_argument("artist_name", help="Nom exact de l'artiste dans la DB")
    args = parser.parse_args()

    from src.utils.logger import configurer_journaux

    configurer_journaux(console="tout")

    from src.utils.data_manager import DataManager

    dm = DataManager()
    artist = dm.get_artist_by_name(args.artist_name)
    if not artist:
        print(f"❌ Artiste '{args.artist_name}' non trouvé en base de données.")
        sys.exit(1)

    summary = update_ytmusic_streams(artist, dm)
    print("\n── Résumé YTMusic ──────────────────────────────────")
    print(f"Morceaux matchés      : {summary['matched']}")
    print(f"Hors canal (lien YT)  : {summary['feats_covered']}")
    print(f"À plusieurs vidéos    : {summary['multi_video']}")
    if summary["videos_partagees"]:
        print(
            f"Vidéos partagées      : {len(summary['videos_partagees'])} "
            f"({summary['vues_non_attribuees']:,} vues non attribuées)".replace(",", " ")
        )
        for v in summary["videos_partagees"]:
            print(f"   • {v['titre_video'] or v['url']} → {', '.join(v['morceaux'])}")
    print(f"Morceaux non matchés  : {summary['unmatched']}")
    print(f"Albums traités        : {summary['albums_processed']}")
    print(f"Requêtes YouTube API  : {summary['yt_api_calls']}")
    if summary["unmatched_titles"]:
        print(f"Titres non matchés    : {summary['unmatched_titles']}")
