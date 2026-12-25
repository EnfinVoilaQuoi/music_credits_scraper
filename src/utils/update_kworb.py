"""Mise à jour des streams Spotify (kworb.net) pour les morceaux et albums d'un artiste.

v2 — refonte après session d'exploration du site (JOURNAL 2026-07-02) :
  · VALIDATION D'IDENTITÉ : le <title> de la page Kworb donne le nom de l'artiste ;
    mismatch → re-vote de l'ID (sans les feats !) → re-scrape → abort si toujours faux.
    (Bug historique : l'ID d'Isha pointait vers Limsa d'Aulnay, élu par un vote
    dominé par les pages de ses feats.)
  · MATCHING PAR SPOTIFY ID d'abord (les lignes Kworb contiennent l'URL du track),
    titre normalisé en fallback. Les spotify_id manquants sont posés par
    `relier_ids_kworb`, dans l'étape Identité (2026-09-28) — ce run COMPTE.
  · Fraîcheur = date "Last updated" de la page Kworb (pas now()).
  · Totaux artiste (récap Total/As lead/As feature) stockés sur artists.
  · Albums : total calculé sur les MORCEAUX de l'album, jamais en sommant les
    lignes d'édition de Kworb (corrigé le 2026-09-05 — ses compteurs sont ceux de
    Spotify, cumulés PAR ENREGISTREMENT, donc deux éditions d'un même disque
    portent les mêmes titres et les additionner les compte deux fois). Les IDs
    d'édition restent conservés. Filtrés aux albums PROPRES (≥2 morceaux de
    l'artiste en base sur l'album — garde les projets communs type Bitume Caviar,
    écarte les simples apparitions).
"""

import difflib
import json
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

from playwright.sync_api import Error as PlaywrightError
from sqlalchemy.exc import SQLAlchemyError

from src.scrapers.kworb_scraper import KworbScraper
from src.utils import corrections_fiches, spotify_identity
from src.utils.compteurs_partages import compteurs_sans_doublon
from src.utils.discogs_identity import nom_sans_suffixe
from src.utils.logger import get_logger
from src.utils.seuils_durees import AUTRE_VERSION_S, MEME_FICHIER_S
from src.utils.spotify_identity import (
    artiste_etranger,
    duree_temoin,
    est_accepte,
    identite_concorde,
    valider_identite,
)
from src.utils.version_descriptors import (
    MOTS_DE_MEME_MORCEAU,
    doublons_evidents,
    edition_de_diffusion,
    est_remix_nomme,
    est_une_rendition,
    graphie_censuree,
    libelle_de_la_version,
    meme_prise_du_morceau,
    meme_version_stricte,
    nature_de_version,
    porte_une_version,
    reeditions_evidentes,
    remix_du_meme_morceau,
    remixeur_du_titre,
    socle_du_titre,
    socle_normalise,
    titre_generique,
    titres_equivalents,
)

logger = get_logger(__name__)


# Normaliseur PARTAGÉ (même matching que update_ytmusic — cf. title_matching.py)
from src.utils.title_matching import (
    base_album_key,
    cle_album,
    contains_as_words,
    names_match_as_words,
)
from src.utils.title_matching import normalize_title as _normalize_title


def _names_match(page_name: str | None, artist_name: str) -> bool:
    """Le nom affiché par la page Kworb correspond-il à notre artiste ?

    C'est le GARDE-FOU d'identité de tout le passage Kworb : un faux positif ici
    ne se trompe pas d'un morceau, il fait écrire le catalogue de streams d'un
    INCONNU sur notre artiste (plus ses totaux et ses albums).

    L'inclusion ne compte qu'en MOTS ENTIERS (2026-09-04). La comparaison était
    une sous-chaîne nue : sur les 2 515 noms d'artistes réellement croisés en
    base, 18 pages étaient acceptées à tort — « SCH » matchait « Coline
    Schneider », « Sébastien Tedeschi », « ScHoolboy Q » ; « Isha » matchait
    « Misha Van Der Werf ». Après correctif il en reste 4, toutes légitimes :
    « ISHA », « Isha (7) », « Sch (5) » (suffixes de désambiguïsation Genius)
    et « Jazzy Jazz », retenue par le repli difflib et non par l'inclusion.

    Le repli `difflib ≥ 0,8` est RETIRÉ (CORRECTIFS 1.14, 2026-10-09) : mesuré
    sur les 17 035 noms en base, il n'acceptait rien de légitime en dehors des
    suffixes d'homonymes (« Booba (2) », « Travis Scott (2) »), désormais
    retirés avant de comparer — et il acceptait Damso pour Diam's, Sting pour
    Swing, AISHA pour Isha, Medeline pour Médine, Jazzy Jazz pour Jazzy Bazz.
    Kworb affiche le nom Spotify EXACT : il n'y a pas de coquille à tolérer.
    """
    if not page_name:
        return False
    a = _normalize_title(nom_sans_suffixe(page_name))
    b = _normalize_title(nom_sans_suffixe(artist_name))
    if not a or not b:
        return False
    return a == b or contains_as_words(a, b) or contains_as_words(b, a)


def _vote_artist_spotify_id(
    artist, data_manager, max_pages: int = 5, *, detail: dict | None = None
) -> str | None:
    """
    Déduit l'ID Spotify de l'ARTISTE par vote majoritaire sur les crédits de
    plusieurs de ses morceaux (pages embed). Doubles garde-fous anti-Limsa
    (bug historique : projets communs Isha × Limsa) :
      · ne vote que sur les NON-FEATS ;
      · vote NAME-AWARE : seul l'artiste crédité portant le bon nom vote —
        un morceau dont aucun crédité ne matche s'abstient.
    Secours : recherche par nom si pas assez de morceaux propres avec spotify_id.

    `detail` (optionnel) reçoit COMMENT l'ID a été obtenu — `methode` = « vote »
    (avec `voix`/`total`) ou « nom » (recherche par nom, homonymes possibles) :
    un bilan qui ne le dit pas présente un repli fragile comme un vote.
    """
    detail = detail if detail is not None else {}
    from collections import Counter

    try:
        from src.scrapers.spotify_id_scraper_v2 import SpotifyIDScraper
    except ImportError as e:
        logger.error(f"SpotifyIDScraper indisponible: {e}")
        return None

    try:
        tracks = data_manager.get_artist_tracks(artist.id)
    except SQLAlchemyError:
        tracks = []
    track_ids = [
        t.spotify_id
        for t in tracks
        if getattr(t, "spotify_id", None) and not getattr(t, "is_featuring", False)
    ]

    from src.utils.corrections_fiches import profils_spotify_refuses

    # Un profil refusé à la main (homonyme) ne vote ni ne sort de la recherche
    # par nom (The Classmates, 2026-11-16).
    refuses = profils_spotify_refuses(artist.name)
    votes = Counter()
    try:
        with SpotifyIDScraper(headless=True) as scraper:
            for sid in track_ids[:max_pages]:
                aid = scraper.get_artist_id_from_track(sid, expected_name=artist.name)
                if aid and aid not in refuses:
                    votes[aid] += 1
            if votes:
                best, count = votes.most_common(1)[0]
                total = sum(votes.values())
                if (count >= 2 and count > total / 2) or total == 1:
                    logger.info(f"🗳️ ID artiste Spotify: {best} ({count}/{total} voix, non-feats)")
                    detail.update(methode="vote", voix=count, total=total)
                    return best
                logger.warning(f"🗳️ Vote ID artiste non concluant: {dict(votes)}")
            # Secours : recherche par nom (ambiguïté possible)
            detail.update(methode="nom", voix=0, total=sum(votes.values()))
            par_nom = scraper.get_artist_spotify_id(artist.name)
            if par_nom in refuses:
                logger.info(f"🗳️ Profil Spotify {par_nom} refusé pour {artist.name} — écarté")
                return None
            return par_nom
    except (PlaywrightError, AttributeError, KeyError, TypeError, ValueError) as e:
        logger.error(f"Vote ID artiste Spotify échoué: {e}")
        return None


def _resolve_homonym(
    candidates, artist_name: str, credited_norm: set[str], premier: str | None = None
):
    """Départage des HOMONYMES par les artistes crédités du track Spotify.

    Deux morceaux distincts peuvent porter le même titre (« MEILLEUR » de
    Souffrance vs « Meilleur » de Goldee Money — cf. JOURNAL). On compare
    l'artiste principal de chaque candidat aux artistes crédités sur la page
    embed. ABSTENTION dès qu'il n'y a pas exactement UN candidat compatible :
    attribuer les streams au mauvais morceau est pire que ne rien écrire.

    Fonction PURE : les crédits sont fournis en entrée, le scraping reste au
    site d'appel (extraite d'une closure le 2026-09-03 pour être testable).
    """
    if not credited_norm:
        return None
    matches = []
    for cand in candidates:
        primary = (
            getattr(cand, "primary_artist_name", None)
            if getattr(cand, "is_featuring", False)
            else None
        ) or artist_name
        p = _normalize_title(primary)
        # Inclusion en MOTS ENTIERS (2026-09-04) : la comparaison était une
        # sous-chaîne nue, qui faisait passer « IAM » pour « WILLIAMS ». Le
        # relâchement voulu reste entier — « Jul » matche toujours « Jul & SCH ».
        if any(p == c or contains_as_words(p, c) or contains_as_words(c, p) for c in credited_norm):
            matches.append((cand, p))
    if len(matches) > 1:
        # Depuis e36, un titre peut désigner plusieurs fiches compatibles (Kanye
        # « Forever » : Drake, Lil Wayne, ¥$ et son leak — Spotify crédite Drake,
        # Kanye, Wayne, Eminem). Départage filtre par filtre, sans jamais vider
        # la liste : l'artiste principal est le PREMIER crédité par Spotify ;
        # puis une fiche sortie, connue de Spotify, rangée sur un album.
        filtres = (
            lambda c, p: premier is not None and p == premier,
            lambda c, p: not getattr(c, "unreleased", False),
            lambda c, p: bool(getattr(c, "spotify_id", None)),
            lambda c, p: bool(getattr(c, "album", None)),
        )
        for filtre in filtres:
            restants = [m for m in matches if filtre(*m)]
            if restants:
                matches = restants
            if len(matches) == 1:
                break
    return matches[0][0] if len(matches) == 1 else None


#: « Mercy.1 » : suffixe d'homonymie de Spotify, collé à une LETTRE — « Tokyo
#: 2.0 » n'est pas concerné.
_SUFFIXE_UPLOAD = re.compile(r"(?<=[^\d\s.])\.\d{1,2}$")


def _fuzzy_unique(entry_title, tracks, threshold: float = 0.87):
    """Rapproche un titre Kworb d'UN SEUL morceau en base par similarité
    (difflib sur titre normalisé) — attrape les coquilles (« Rhythm is love »
    vs « Rythm is love », « Judgmental C**t »). GARDE-FOUS anti-fusion : ne matche QUE s'il existe
    exactement UN candidat au-dessus du seuil (abstention si ambigu, ex.
    plusieurs variantes « My Love »). Ne strippe PAS les descripteurs de
    version (Acoustic/Intro/Remix) → studio et acoustique restent distincts.
    """
    nk = _normalize_title(entry_title)
    if titre_generique(entry_title):
        # « Interlude 1 » ressemble à 90 % à « Interlude 2 » : chaque projet a les
        # siens, une ressemblance n'en désigne aucun (2026-10-11).
        return None, 0.0
    numeros = re.findall(r"\d+", entry_title)
    hits = []
    for t in tracks:
        # Une coquille, pas une AUTRE VERSION : « The New Workout Plan - Live
        # Version » ressemblait à 91 % à « (Long Version) » (2026-09-24).
        if not meme_version_stricte(entry_title, t.title):
            continue
        # Ni une autre PARTIE : « Freestyle 2 » / « Freestyle 3 », « Bande
        # organisée 2 » / « Bande organisée » (63 paires en base, 2026-10-11).
        if re.findall(r"\d+", t.title) != numeros or titre_generique(t.title):
            continue
        nt = _normalize_title(t.title)
        # Ni un titre COURT : une lettre y change le mot (« Seul » / « Seuil »,
        # « Hate » / « Hater », « Love » / « Loved » — 224 paires de fiches
        # distinctes en zone de flou). Mesuré le 2026-10-11 : les 4 rapprochements
        # flous du rejeu complet ont tous ≥ 6 lettres (décision utilisateur).
        if min(len(nk), len(nt)) < 6:
            continue
        r = difflib.SequenceMatcher(None, nk, nt).ratio()
        # La ressemblance se juge aussi sur le MORCEAU, sans la version qu'ils
        # partagent : un long suffixe live commun faisait passer « IV My People
        # - Live au Zénith de Paris 1998 » pour « That's My People (Live…) »
        # (92 %), « Intro - Live à l'AccorHotels Arena 2019 » pour « Police
        # (Live…) » (87 %) — audit du 2026-11-18, Suprême NTM.
        sk, st = socle_normalise(entry_title), socle_normalise(t.title)
        if (sk, st) != (nk, nt):
            if min(len(sk), len(st)) < 6:
                continue
            r = min(r, difflib.SequenceMatcher(None, sk, st).ratio())
        if r >= threshold:
            hits.append((r, t))
    return (hits[0][1], hits[0][0]) if len(hits) == 1 else (None, 0.0)


def _best_candidate(entry_title, tracks):
    """Meilleur candidat unique dans la bande INCERTAINE [0.55, 0.87) — pour
    proposer une confirmation à l'utilisateur (ex. « Matrix » vs
    « Matrix (Intro) ») sans écrire. Unique = pas de 2e candidat proche."""
    nk = _normalize_title(entry_title)
    scored = sorted(
        ((difflib.SequenceMatcher(None, nk, _normalize_title(t.title)).ratio(), t) for t in tracks),
        key=lambda x: x[0],
        reverse=True,
    )
    if not scored:
        return None, 0.0
    best_r, best_t = scored[0]
    if not (0.55 <= best_r < 0.87):
        return None, 0.0
    # écart net avec le 2e (évite de proposer quand plusieurs se valent)
    if len(scored) > 1 and (best_r - scored[1][0]) < 0.08:
        return None, 0.0
    return best_t, best_r


@dataclass
class Index:
    """Ce que la base sait des morceaux de l'artiste, indexé pour le rapprochement.

    Construit UNE fois par run (`construire_index`) — les IDs de TOUS les
    magasins (colonne + table e23), par nature ; les titres normalisés ; les
    socles (titre sans descripteur de version) des morceaux qui n'en portent
    pas, pour rattacher une rendition.
    """

    by_id: dict[int, object] = field(default_factory=dict)
    by_edition_id: dict[str, object] = field(default_factory=dict)
    by_rendition_id: dict[str, object] = field(default_factory=dict)
    #: ID porté par ≥ 2 lignes de l'artiste (défaut C) : rien ne lui sera attribué.
    ids_partages: dict[str, list] = field(default_factory=dict)
    #: ID porté par des DOUBLONS évidents (même titre / même prise) : attribué
    #: à la première fiche (id le plus bas) — écrire sur chacune gonflerait le
    #: total d'album d'un morceau ; les autres restent à fusionner.
    doublons: dict[str, list] = field(default_factory=dict)
    #: Parmi `doublons`, les RÉÉDITIONS (`reeditions_evidentes` : album et sa
    #: Deluxe, même durée) : attribuées à la fiche de l'album d'origine, et
    #: rien à trancher (décision utilisateur 2026-10-26).
    reeditions: set[str] = field(default_factory=set)
    by_title: dict[str, list] = field(default_factory=dict)
    by_socle: dict[str, list] = field(default_factory=dict)
    #: Titre sans sous-titre final → [(fiche, sous-titre)] (6D, `sous_titre`).
    by_titre_court: dict[str, list] = field(default_factory=dict)
    tracks: list = field(default_factory=list)


_GROUPE_FINAL = re.compile(r"^(.*\S)\s*[\(\[]([^()\[\]]+)[\)\]]\s*$")


def somme_connue(valeurs) -> int | None:
    """PUR. Somme des valeurs CONNUES ; None si aucune ne l'est.

    Kworb laisse la colonne « Daily » vide quand il n'a pas de donnée : sommer
    avec `or 0` transformait « inconnu » en « 0 écoute par jour » (2026-09-25).
    """
    connues = [v for v in valeurs if v is not None]
    return sum(connues) if connues else None


#: Écart relatif sous lequel deux compteurs Spotify sont le MÊME compteur (lus
#: à quelques heures d'intervalle).
ECART_MEME_COMPTEUR = 0.001
#: Le même, quand le titre de la ligne est EXACTEMENT celui de la fiche, suivi
#: d'une provenance (« - From <film> », « - Music From… », « - studio ») :
#: Kworb et Spotify sont alors lus à des semaines d'écart (2026-12-22 : 0,3 à
#: 0,8 % sur les neuf lignes de ce type).
ECART_MEME_COMPTEUR_AU_TITRE_EXACT = 0.01
#: Ce qui suit le titre et dit d'où vient la parution, pas quelle version c'est.
_PROVENANCE = re.compile(
    r"\s+-\s+(?:music\s+)?from\b.*$|\s+-\s+studio$|"
    r"\s*\([^()]*\b(?:soundtrack|motion picture)\b[^()]*\)$",
    re.IGNORECASE,
)


def compteur_d_une_fiche_reliee(titre: str, streams, reliees) -> object | None:
    """PUR. La fiche déjà reliée dont une ligne Kworb sans fiche porte le MÊME
    compteur (à 0,1 % près), le titre de base de la fiche étant un mot entier
    du titre de la ligne : une autre parution du même enregistrement, dont
    Spotify montre le compteur (« Last One Standing … - From Venom » 226 M,
    « Venom - Music From The Motion Picture » 984 M, « Costa Rica (with Bas &
    JID …) » 240 M ; décision utilisateur 2026-11-14). Rien n'y manque : ce
    n'est pas un cas `kworb_non_relie`. `reliees` = `[(fiche, streams)]`.
    À 1 % près quand seule une provenance suit le titre exact de la fiche."""
    from src.utils.title_matching import contains_as_words, normalize_title, strip_featuring
    from src.utils.version_descriptors import titre_de_base

    if not streams:
        return None
    ligne = normalize_title(strip_featuring(titre or ""))
    sans_provenance, n = _PROVENANCE.subn("", titre or "")
    nu = normalize_title(strip_featuring(sans_provenance)) if n else None
    for fiche, compteur in reliees:
        if not compteur:
            continue
        exact = nu is not None and nu == normalize_title(strip_featuring(fiche.title or ""))
        ecart = ECART_MEME_COMPTEUR_AU_TITRE_EXACT if exact else ECART_MEME_COMPTEUR
        if abs(compteur - streams) > ecart * max(compteur, streams):
            continue
        base = normalize_title(titre_de_base(fiche.title) or fiche.title or "")
        if base and contains_as_words(base, ligne):
            return fiche
    return None


def sous_titre(titre: str | None) -> tuple[str, str] | None:
    """PUR (6D, 2026-09-24). `(titre court normalisé, sous-titre)` quand le titre
    finit par un groupe entre parenthèses qui n'est PAS un descripteur de version
    — un sous-titre (« Make Her Say (I Poke Her Face) »), un contexte (« Skit #1
    (Kanye West/Late Registration) ») ou une mention d'édition (« … (Album
    Version Edited) »). « (Remix) », « (Live) » restent des versions : None."""
    from src.utils.title_matching import strip_featuring
    from src.utils.version_descriptors import est_edition_de_diffusion

    m = _GROUPE_FINAL.match(strip_featuring(titre or "").strip())
    if not m:
        return None
    court, groupe = m.group(1), m.group(2).strip()
    if porte_une_version(f"x ({groupe})") and not est_edition_de_diffusion(groupe):
        return None
    return _normalize_title(court), groupe


def _socle_au_sous_titre(titre: str, fiches) -> object | None:
    """La fiche UNIQUE de l'artiste (hors rôle secondaire) dont le titre SANS
    SES SOUS-TITRES est l'original de l'édition de diffusion `titre` : Spotify
    omet le sous-titre Genius (« Pursuit Of Happiness - Radio Edit », 3,6 M,
    pour « Pursuit of Happiness (Nightmare) », seules trois reprises au titre
    exact ; Kid Cudi, 2026-11-14). Sans durée, comme `_par_sous_titre` : le radio
    edit est souvent bien plus court (242 s contre 295). Jamais un générique.
    Une candidate dont les sous-titres CONTIENNENT strictement ceux d'une autre
    en est une déclinaison (« … (Nightmare) (Prime Day Show x Kid Cudi) », une
    prestation) : elle s'efface devant elle."""
    from src.utils.editions import titre_sans_edition
    from src.utils.version_descriptors import (
        meme_titre_normalise,
        sous_titres,
        titre_sans_sous_titre,
    )

    cible = titre_sans_edition(titre)
    if cible is None or titre_generique(cible):
        return None
    candidats = {
        t.id: t
        for t in fiches
        if not t.secondary_role
        and not edition_de_diffusion(t.title)
        and meme_titre_normalise(titre_sans_sous_titre(t.title), cible)
    }
    groupes = {
        tid: {_normalize_title(g) for g in sous_titres(t.title)} for tid, t in candidats.items()
    }
    gardes = [
        t
        for tid, t in candidats.items()
        if not any(autre < groupes[tid] for o, autre in groupes.items() if o != tid)
    ]
    return gardes[0] if len(gardes) == 1 else None


def _par_sous_titre(titre: str, norm: str, index: "Index"):
    """La fiche UNIQUE dont le titre ne diffère de la ligne que par un sous-titre,
    d'un côté ou de l'autre (Kworb « Make Her Say » / Genius « Make Her Say (I
    Poke Her Face) » ; Kworb « Skit #1 (Kanye West/Late Registration) » / Genius
    « Skit #1 »). Un titre GÉNÉRIQUE (une intro par projet) n'est rapproché que
    si le sous-titre nomme l'album de la fiche."""
    paires = [(f, g) for f, g in index.by_titre_court.get(norm, [])]
    st = sous_titre(titre)
    if st:
        paires += [(f, st[1]) for f in index.by_title.get(st[0], [])]
    if any(not f.secondary_role for f, _ in paires):
        paires = [(f, g) for f, g in paires if not f.secondary_role]
    fiches = {f.id: (f, g) for f, g in paires}
    if len(fiches) != 1:
        return None
    fiche, groupe = next(iter(fiches.values()))
    if titre_generique(fiche.title) and not (
        fiche.album and contains_as_words(_normalize_title(fiche.album), _normalize_title(groupe))
    ):
        return None
    return fiche


def _a_trancher(result, detecteur, track, motif, preuves, impact=0, *, morceau=None) -> None:
    """Un cas pour le panneau « À trancher » (2026-09-27), rattaché à sa FICHE —
    `track` None pour une ligne Kworb sans fiche en base."""
    result["a_trancher"].append(
        {
            "detecteur": detecteur,
            "track": track,
            "morceau": morceau or (track.title if track is not None else ""),
            "motif": motif,
            "preuves": preuves,
            "impact": impact or 0,
        }
    )


def preuves_de_ligne(titre: str, spotify_id: str | None) -> dict:
    """Les preuves d'un cas sur une LIGNE Kworb : son titre et l'ID Spotify
    qu'elle affiche — sans lui, impossible de rejuger le cas plus tard par la
    durée de l'ID (2026-11-10 : les 8 `kworb_flou` de la base ne l'avaient pas).
    L'empreinte reste celle du seul titre : la clé du cas, donc les verdicts
    déjà posés, ne changent pas."""
    empreinte = json.dumps({"titre_kworb": titre}, sort_keys=True, ensure_ascii=False)
    return {"titre_kworb": titre, "spotify_id": spotify_id, "empreinte": empreinte}


def _ligne_ecartee(result, track, titre, streams, spotify_id=None) -> None:
    _a_trancher(
        result,
        "kworb_ecartee",
        track,
        f"ligne Kworb « {titre} » ({streams:,} streams) écartée — autre enregistrement ?".replace(
            ",", " "
        ),
        preuves_de_ligne(titre, spotify_id),
        streams,
    )


def construire_index(tracks) -> Index:
    index = Index(tracks=list(tracks))
    porteurs: dict[str, list] = defaultdict(list)
    for t in tracks:
        index.by_id[t.id] = t
        index.by_title.setdefault(_normalize_title(t.title), []).append(t)
        st = sous_titre(t.title)
        if st:
            index.by_titre_court.setdefault(st[0], []).append((t, st[1]))
        if not porte_une_version(t.title):
            index.by_socle.setdefault(_normalize_title(t.title), []).append(t)
        editions = set()
        if getattr(t, "spotify_id", None):
            editions.add(t.spotify_id)
        for e in getattr(t, "spotify_id_entries", None) or []:
            if e.est_rendition:
                index.by_rendition_id[e.spotify_id] = t
            else:
                editions.add(e.spotify_id)
        for sid in editions:
            porteurs[sid].append(t)
    for sid, ts in porteurs.items():
        if len(ts) > 1 and doublons_evidents([(t.title, t.album) for t in ts]):
            premiere, *autres = sorted(ts, key=lambda t: t.id)
            index.by_edition_id[sid] = premiere
            index.doublons[sid] = autres
        elif len(ts) > 1 and reeditions_evidentes([(t.title, t.album, t.duration) for t in ts]):
            # L'album d'origine d'abord : sa clé est la plus courte (« TYCOON »
            # devant « TYCOON (Deluxe) »).
            origine, *autres = sorted(ts, key=lambda t: (len(cle_album(t.album)), t.id))
            index.by_edition_id[sid] = origine
            index.doublons[sid] = autres
            index.reeditions.add(sid)
        elif len(ts) > 1:
            index.ids_partages[sid] = ts
        else:
            index.by_edition_id[sid] = ts[0]
    return index


@dataclass
class Rapprochement:
    """Verdict de `rapprocher` pour UNE ligne Kworb."""

    track: object = None
    via: str | None = None
    score: float = 0.0
    #: Le morceau SOUCHE quand la ligne est une rendition à rattacher (auto ou
    #: mémorisée) ; `track` reste None.
    rendition_de: object = None
    #: Proposition pour le dialogue (remix, ou suggestion floue) — rien n'est écrit.
    suggestion: dict | None = None
    #: Pourquoi rien : id_partage | ambigu | rejete | ignore | aucun | autre_duree.
    motif: str | None = None


def sommer_editions(lignes: list[dict], tolerance: float = 0.02) -> dict:
    """Total d'un morceau qui a PLUSIEURS lignes Kworb — sommées, sauf doublons purs.

    Décision utilisateur (2026-09-21) après mesure : sur 67 paires de lignes au
    même titre, 64 ont des compteurs DISTINCTS (uploads séparés — Runaway
    1,26 Md + 35 M ; tout le catalogue MC Solaar re-sorti en 2021) : toutes les
    écoutes de l'enregistrement, on ADDITIONNE. 3 sont des doublons purs
    (« La zone » 19 422 364 / 19 411 834 — le même compteur relevé deux jours
    différents), et les additionner double le morceau : une ligne dont le
    compteur est à moins de `tolerance` d'une ligne déjà retenue compte UNE fois.
    """
    tri = sorted(lignes, key=lambda x: -(x.get("streams") or 0))
    retenues: list[dict] = []
    ecartees: list[dict] = []
    for ligne in tri:
        v = ligne.get("streams") or 0
        if any(
            r["streams"] and abs(r["streams"] - v) <= tolerance * max(r["streams"], 1)
            for r in retenues
        ):
            ecartees.append(ligne)
        else:
            retenues.append(ligne)
    return {
        "streams": sum(r["streams"] or 0 for r in retenues),
        "daily": somme_connue(r.get("daily") for r in retenues),
        "retenues": retenues,
        "ecartees": ecartees,
    }


def _departager_homonymes(lignes: list[dict], track, lire_identite) -> tuple[list, list]:
    """Plusieurs lignes Kworb sur un morceau : sont-elles bien SON enregistrement ?

    Deux uploads d'un même morceau (à sommer — décision utilisateur, 2026-09-21)
    et deux morceaux DIFFÉRENTS au même titre nu (« Forever » de Drake, 809 M,
    et « FOREVER » de Vultures 2) se présentent pareil : deux IDs, un titre.
    Ce qui les sépare est l'ARTISTE crédité par l'embed : une ligne dont aucun
    artiste attendu n'est crédité est un autre morceau, écartée (rendue, pour
    le rapport).

    La DURÉE ne départage PAS, et c'est mesuré : un catalogue re-sorti (MC
    Solaar 2021, Vultures 1 réédité) donne deux uploads du même morceau à
    durées différentes — les écarter perdait 21 morceaux chez Solaar et ~150 M
    de streams chez Kanye. Elle ne tranche que pour les titres GÉNÉRIQUES
    (« Intro », « Interlude », « Outro », « Skit »), où deux morceaux distincts
    du même artiste portent couramment le même mot : là, seules les lignes dont
    la durée concorde avec la ligne de base restent.

    Ne coûte une lecture que lorsqu'il y a litige : ≥ 2 lignes à IDs distincts
    et compteurs distincts (les compteurs ≈ identiques sont des doublons purs,
    `sommer_editions` s'en charge). Sans ID, on ne peut rien lire : on garde.
    """
    avec_id = [x for x in lignes if x.get("spotify_id")]
    if len({x["spotify_id"] for x in avec_id}) < 2:
        return lignes, []
    valeurs = sorted(x["streams"] or 0 for x in avec_id)
    if valeurs[-1] and (valeurs[-1] - valeurs[0]) <= 0.02 * valeurs[-1]:
        return lignes, []
    identites = {x["spotify_id"]: lire_identite(x["spotify_id"]) for x in avec_id}
    generique = bool(set(_normalize_title(track.title).split()) & MOTS_DE_MEME_MORCEAU)
    retenues, ecartees = [], []
    for x in lignes:
        identite = identites.get(x.get("spotify_id"))
        etranger = (
            identite is not None
            and not est_accepte(track, x.get("spotify_id"))
            and (
                artiste_etranger(track, identite)
                or (generique and not identite_concorde(track, identite)[0])
            )
        )
        (ecartees if etranger else retenues).append(x)
    if not retenues:
        # Aucune ne concorde : on ne sait pas laquelle est la bonne, on garde
        # tout plutôt que d'écrire zéro (l'abstention vaut pour l'ÉCART, pas
        # pour le morceau entier).
        return lignes, []
    return retenues, ecartees


#: Écart au-delà duquel l'ID d'une ligne ne dure pas comme sa fiche.
ECART_AUTRE_FICHE_S = AUTRE_VERSION_S
#: Accord de durée avec la fiche qui reçoit la ligne.
ACCORD_AUTRE_FICHE_S = MEME_FICHIER_S


def _de_l_annee(fiche, annee: str, annees_de) -> bool:
    """La fiche est-elle de l'année `annee` (date de la fiche ou d'une de ses
    parutions) ? Vrai quand l'une des deux dates manque."""
    connues = set(annees_de(fiche.id)) | (
        {str(fiche.release_date)[:4]} if fiche.release_date else set()
    )
    return not annee or not connues or annee in connues


def lignes_d_une_autre_fiche(
    lignes: list[dict], track, fiches, lire_identite, annees_de=lambda tid: set()
):
    """Parmi les lignes sommées sur `track`, celles qui sont une AUTRE fiche de
    l'artiste du même morceau souche (`titre_de_base` pour les éditions et
    sous-titres, `cle_de_socle` pour les versions) : l'ID de la ligne (embed)
    dure plus de `ECART_AUTRE_FICHE_S` autrement que `track`, et une seule
    autre fiche a sa durée à `ACCORD_AUTRE_FICHE_S` près, de la même année que
    l'ID quand les dates sont connues (date de la fiche ou d'une de ses
    parutions, `annees_de` : les lives de MC Solaar sont datés de leur
    réédition Deezer, 2006, leur disque de 1998), et jamais une fiche
    instrumentale que Spotify ne dit pas instrumentale (« We Made You
    (Instrumental) » à 288 s, la ligne à 287 s). Rend `(gardées, [(ligne,
    autre fiche)])`.

    La durée seule ne départage pas (`_departager_homonymes` : rééditions et
    radio edits du même enregistrement durent autrement) ; ici, c'est la fiche
    qui porte EXACTEMENT cette durée qui tranche. Simulé le 2026-11-14 sur les
    91 fiches à plusieurs lignes : 15 lignes, toutes justes au témoin (date de
    l'ID) — Logic « Ballin » 231 M (166 s) → « Ballin' (Soundtrack Version) »
    168 s, et non la fiche de *Young Sinatra* (229 s) ; dix lives de MC Solaar
    (*Le tour de la question*) ; « Steve Berman - Skit » et « Ken Kaniff -
    Skit » d'Eminem → les skits de 2002 et 1999 ; « Jimmy Crack Corn (Remix) » ;
    « Outside (2022) » de The Game. Sans les gardes d'année et d'instrumental,
    3 de plus, faux. Une édition de diffusion nommée par Spotify (« Radio
    Edit ») reste à sa fiche. Ne coûte une lecture que dans le litige de
    `_departager_homonymes`."""
    from src.utils.title_matching import strip_featuring
    from src.utils.version_descriptors import cle_de_socle, titre_de_base
    from src.utils.version_heritage import est_instrumental

    avec_id = [x for x in lignes if x.get("spotify_id")]
    if len({x["spotify_id"] for x in avec_id}) < 2 or not track.duration:
        return lignes, []
    valeurs = sorted(x["streams"] or 0 for x in avec_id)
    if valeurs[-1] and (valeurs[-1] - valeurs[0]) <= 0.02 * valeurs[-1]:
        return lignes, []

    def souches(titre) -> set[str]:
        titre = strip_featuring(titre or "")
        edition = titre_de_base(titre) or titre
        return {_normalize_title(edition), cle_de_socle(titre), cle_de_socle(edition)} - {"", "|"}

    socle = souches(track.title)
    soeurs = [f for f in fiches if f.id != track.id and f.duration and souches(f.title) & socle]
    if not soeurs:
        return lignes, []
    gardees, deplacees = [], []
    for ligne in lignes:
        identite = lire_identite(ligne["spotify_id"]) if ligne.get("spotify_id") else None
        duree = (identite or {}).get("duration")
        if (
            not duree
            or abs(duree - track.duration) <= ECART_AUTRE_FICHE_S
            or edition_de_diffusion((identite or {}).get("name") or ligne["title"])
        ):
            gardees.append(ligne)
            continue
        annee = str((identite or {}).get("release_date") or "")[:4]
        nom = (identite or {}).get("name") or ""

        autres = [
            f
            for f in soeurs
            if abs(f.duration - duree) <= ACCORD_AUTRE_FICHE_S
            and _de_l_annee(f, annee, annees_de)
            and not (est_instrumental(f.title) and not est_instrumental(nom))
        ]
        if len(autres) == 1:
            deplacees.append((ligne, autres[0]))
        else:
            gardees.append(ligne)
    return gardees, deplacees


@dataclass
class Socle:
    """La fiche ORIGINALE d'une version Kworb, telle que `original_de` l'a trouvée."""

    fiche: object = None
    #: Fiches qui portaient ce socle quand aucune n'a pu être retenue.
    candidats: list = field(default_factory=list)
    #: Trouvée par un SOUS-TITRE (« Pursuit of Happiness (Nightmare) ») : jamais
    #: de rattachement automatique, une proposition seulement.
    par_sous_titre: bool = False


def original_de(socle: str, index: Index) -> Socle:
    """La fiche ORIGINALE dont `socle` (titre normalisé) est le titre nu.

    Le même titre existe souvent deux fois chez l'artiste : sa fiche et une
    ligne en RÔLE SECONDAIRE (Kid Cudi « Day ‘N’ Nite » #3509 et le remix de Le
    Boeuf #9993, Diam's « Marine » et la reprise d'Amel Bent) — exiger un
    parent unique laissait 13 propositions sur 21 sans socle (2026-10-10).
    Même règle que pour les lignes au titre nu : une fiche en rôle secondaire
    n'est jamais l'original de SA page Kworb. Entre plusieurs fiches
    principales, celle où l'artiste n'est pas invité l'emporte si elle est seule.

    Sans fiche principale au titre nu, la fiche à SOUS-TITRE unique est l'original
    (« Pursuit of Happiness (Nightmare) ») — un titre générique jamais.
    """
    parents = index.by_socle.get(socle, [])
    principales = [p for p in parents if not p.secondary_role]
    if len(principales) > 1:
        siennes = [p for p in principales if not p.is_featuring]
        if len(siennes) == 1:
            principales = siennes
    if len(principales) == 1:
        return Socle(fiche=principales[0])
    if principales or titre_generique(socle):
        return Socle(candidats=principales or parents)
    fiches = {
        f.id: f
        for f, _ in index.by_titre_court.get(socle, [])
        if not f.secondary_role and not porte_une_version(f.title)
    }
    if len(fiches) == 1:
        return Socle(fiche=next(iter(fiches.values())), par_sous_titre=True)
    return Socle(candidats=list(fiches.values()) or parents)


def _fiche_de_la_version(titre: str, index: Index):
    """Une FICHE de cette version existe-t-elle déjà (« Nudes (Live at AK
    Studios) » chez Genius pour « Nudes - Acoustic » chez Spotify) ? Alors la
    ligne est À ELLE — un morceau, pas une variante du souche. Unique, sinon rien."""
    fiches = [t for t in index.tracks if meme_prise_du_morceau(t.title, titre)]
    return fiches[0] if len(fiches) == 1 else None


def _candidats_remix_existants(titre: str, index: Index) -> list:
    """Lignes de base qui SONT déjà ce remix : par relation `remix_of` vers le
    socle (Genius : « DCR (Dolce Camara Remix) » → Dolce Camara), ou par leur
    propre titre (« X (Remix) »)."""
    socle = socle_normalise(titre)
    out = []
    for t in index.tracks:
        if remix_du_meme_morceau(t.title, titre):
            out.append(t)
            continue
        for rel in getattr(t, "relationships", None) or []:
            if rel.get("type") == "remix_of" and _normalize_title(rel.get("title") or "") == socle:
                out.append(t)
                break
    return out


def _proposition_remix(entry, index: Index, artist, lire_identite, motifs) -> dict:
    """Le dict que le dialogue affiche pour un remix — jamais écrit d'office."""
    socle = socle_normalise(entry["title"])
    trouve = original_de(socle, index)
    parent = trouve.fiche
    if parent is None and not trouve.candidats:
        parents = index.by_title.get(socle) or []
        parent = parents[0] if len(parents) == 1 else None
    identite = lire_identite(entry["spotify_id"]) if entry.get("spotify_id") else None
    credited = [a for a in (identite or {}).get("artists") or [] if a]
    remixeur = remixeur_du_titre(entry["title"])
    proposition = "tiers" if est_remix_nomme(entry["title"]) else "collab"
    if remixeur and credited:
        remixeur_credite = any(names_match_as_words(remixeur, a) for a in credited)
        deja_collaborateur = parent is not None and any(
            names_match_as_words(remixeur, c.name) for c in parent.get_music_credits()
        )
        if remixeur_credite and not deja_collaborateur:
            motifs.append(f"« {remixeur} » est crédité par Spotify et absent des crédits du socle")
    if entry.get("is_feature"):
        motifs.append("Kworb : l'artiste n'est pas premier crédité (*)")
        proposition = "tiers"
    existants = _candidats_remix_existants(entry["title"], index)
    if existants:
        motifs.append(
            "un morceau en base est déjà ce remix : " + " | ".join(t.title for t in existants)
        )
    return {
        "kworb_title": entry["title"],
        "streams": entry["streams"],
        "daily": entry["daily_streams"],
        "spotify_id": entry.get("spotify_id"),
        "is_feature": bool(entry.get("is_feature")),
        "kind": nature_de_version(entry["title"]),
        "socle": socle_du_titre(entry["title"]),
        "remixer": remixeur,
        "parent_track_id": parent.id if parent else None,
        "parent_title": parent.title if parent else None,
        "credited": credited,
        "identite": identite,
        "existants": [(t.id, t.title) for t in existants],
        "proposition": "existant" if len(existants) == 1 else proposition,
        "motifs": motifs,
        # Champs de la suggestion historique, pour un dialogue qui ne saurait
        # pas encore les nouveaux.
        "track_id": existants[0].id if len(existants) == 1 else (parent.id if parent else None),
        "db_title": (
            existants[0].title if len(existants) == 1 else (parent.title if parent else None)
        ),
        "score": 0.0,
    }


def _recevable(fiche, sid, lire_identite) -> bool:
    """Une fiche en RÔLE SECONDAIRE ne reçoit une ligne trouvée par son TITRE
    que si Spotify crédite son principal. Sans principal connu, rien à
    vérifier ; sans identité lisible, rien n'est PROUVÉ (refus)."""
    if not fiche.secondary_role or not fiche.primary_artist_name:
        return True
    identite = lire_identite(sid) if sid else None
    credites = [a for a in (identite or {}).get("artists") or [] if a]
    return any(names_match_as_words(fiche.primary_artist_name, a) for a in credites)


def _avec_memoire(lire_identite):
    """Le même lecteur, qui ne relit pas une page `/embed/` déjà lue : ni dans ce run
    (plusieurs juges interrogent la même ligne), ni au BRUT, d'un run d'avant. Un
    échec (None) se redemande."""
    lues: dict[str, dict] = {}

    def lire(sid: str) -> dict | None:
        if sid not in lues:
            identite = _identite_embed(sid, lire_identite)
            if identite is None:
                return None
            lues[sid] = identite
        return lues[sid]

    return lire


def _page_embed_gardee(sid: str) -> str | None:
    """La dernière page `/embed/` d'un ID gardée au BRUT, hors réponses bridées."""
    from src.persistence import brut

    for lu in brut.lectures("spotify_embed", f"https://open.spotify.com/embed/track/{sid}"):
        if not brut.bridee(lu["statut"], lu["corps"]):
            return lu["corps"].decode("utf-8", "replace")
    return None


def _identite_embed(sid: str, lire_identite) -> dict | None:
    """L'identité d'un ID lue à sa page `/embed/` : la dernière lecture gardée
    dans le BRUT d'abord (zéro réseau, rejeu compris), sinon le lecteur."""
    from src.scrapers.spotify_id_scraper_v2 import SpotifyIDScraper

    page = _page_embed_gardee(sid)
    return lire_identite(sid) if page is None else SpotifyIDScraper._identite_depuis_embed(page)


def _en_notant_les_muettes(lire_identite, muettes: set[str]):
    """Le même lecteur, qui note dans `muettes` les ID dont la page n'a PAS répondu.
    Une page qui répond sans morceau (ID disparu) est une réponse, pas un silence."""

    def lire(sid: str) -> dict | None:
        identite = lire_identite(sid)
        if identite is None and _page_embed_gardee(sid) is None:
            muettes.add(sid)
        return identite

    return lire


#: Au-delà, la ligne n'est pas l'enregistrement de la fiche (même seuil que
#: les démentis de durée du panneau).
ECART_AUTRE_ENREGISTREMENT = AUTRE_VERSION_S


def duree_de_la_ligne(entry, track, lire_identite) -> str | None:
    """La durée de l'ID de la ligne, lue à son embed, contre une durée
    INDÉPENDANTE de la fiche (`duree_temoin`) : « meme » à ± 2 s, « autre »
    au-delà de 10 s, None quand elle ne tranche pas.

    Juge des lignes rapprochées par la seule RESSEMBLANCE des titres (flou,
    « même morceau ? »). Cas d'origine : Kanye « Don't Like.1 » / « Don’t
    Like.1 » (2026-10-31) ; panneau de The Game (2026-11-03) — « Gangbangin'
    101 » / « Gangbangn 101 » à 243 s des deux côtés, « Better » / « Gutter »
    à 336 / 132 s. Témoin : les verdicts humains du panneau (« Slow Jamz »
    de Twista écartée à 212 / 316 s ; « Narco skit » / « Abso skit » et « Did
    It Again » rejetés, à 52 / 89 s et 227 / 193 s).

    Gardes : jamais un ID REFUSÉ sur la fiche (« New God Flow.1 ») ;
    « meme » exige la même version (« Lost Horse » à la durée de la fiche
    « Lost Horse (Remix) », rejeté à la main) ; « autre » ne vaut ni pour une
    édition de diffusion ni entre deux versions de même famille, dont la durée
    diffère par nature (« Memories … Remix Edit » confirmé à la main sur le
    remix, 225 / 365 s), ni entre deux titres ÉQUIVALENTS : une autre durée y
    désigne une autre édition du même morceau — l'humain, sauf édition censurée,
    sommée à l'original (`equivalence_confirmee`, Eminem « Just Don't Give a
    F** », 227 / 242 s, décision utilisateur 2026-11-06).
    Sans durée de l'un ou l'autre côté, rien n'est prouvé."""
    sid = entry.get("spotify_id")
    if not sid or sid in corrections_fiches.ids_refuses(track):
        return None
    temoin = duree_temoin(track)
    if not temoin:
        return None
    duree = (_identite_embed(sid, lire_identite) or {}).get("duration")
    if not duree:
        return None
    titre = _SUFFIXE_UPLOAD.sub("", entry["title"])
    meme_version = meme_version_stricte(titre, track.title)
    ecart = abs(temoin - duree)
    if ecart <= MEME_FICHIER_S:
        return "meme" if meme_version else None
    if (
        ecart <= ECART_AUTRE_ENREGISTREMENT
        or edition_de_diffusion(titre)
        or titres_equivalents(titre, _SUFFIXE_UPLOAD.sub("", track.title))
    ):
        return None
    if meme_version and (porte_une_version(titre) or porte_une_version(track.title)):
        return None
    return "autre"


def homonyme_par_la_duree(entry, candidates, lire_identite):
    """Le candidat UNIQUE que la durée de l'ID de la ligne désigne, quand les
    artistes crédités n'ont pas départagé des homonymes du même artiste, ou None.

    Il faut que la durée lue à l'embed soit à ± 2 s de la durée INDÉPENDANTE
    d'un seul candidat, même version (`duree_de_la_ligne` == « meme »), et que
    chacun des autres ait une durée indépendante HORS de ± 2 s : un candidat
    sans durée pourrait être la ligne. Jamais un titre générique (chaque projet
    a son intro). Cas d'origine (2026-11-10) : Travis Scott « OUTSIDE », second
    upload de JACKBOYS 2 (183 s) contre « outside » de *Birds in the Trap*
    (176 s) ; Kanye « KING » de VULTURES 1 (157 s) contre celui de BULLY
    (126 s). Simulé sur toute la base avec l'embed : 3 lignes ambiguës, 2
    tranchées, chacune confirmée par le compteur Spotify de la fiche élue
    (0,5 % et 0,2 % d'écart) ; l'« Interlude » de Jazzy Bazz reste ambigu."""
    sid = entry.get("spotify_id")
    if not sid or titre_generique(entry["title"]):
        return None
    duree = (_identite_embed(sid, lire_identite) or {}).get("duration")
    if not duree:
        return None
    memes = []
    for c in candidates:
        if duree_de_la_ligne(entry, c, lire_identite) == "meme":
            memes.append(c)
            continue
        temoin = duree_temoin(c)
        if not temoin or abs(temoin - duree) <= MEME_FICHIER_S:
            return None
    return memes[0] if len(memes) == 1 else None


def equivalence_confirmee(entry, track, lire_identite) -> bool:
    """La ligne porte le titre de la fiche sous une autre GRAPHIE (titres
    ÉQUIVALENTS, même version : « Airplanes, Pt. II » / « Airplanes, Pt. 2 »,
    « F*ck a B*tch » / « Fuck a Bitch », 2026-11-06), son ID n'est pas refusé,
    et aucune durée ne la contredit : l'un des deux sans durée, ou l'ID à moins
    de `ECART_AUTRE_ENREGISTREMENT` d'un témoin INDÉPENDANT de la fiche (228 /
    224 s, 273 / 270 s, le même morceau dans les deux cas). Au-delà, à l'humain,
    sauf une graphie CENSURÉE (`graphie_censuree`) : édition de support du même
    morceau, sommée à l'original quelle que soit sa durée, comme un « Bonus Track »
    (Eminem « Just Don't Give a F** », 227 / 242 s, décision utilisateur
    2026-11-06)."""
    titre = _SUFFIXE_UPLOAD.sub("", entry["title"])
    fiche = _SUFFIXE_UPLOAD.sub("", track.title)
    if not titres_equivalents(titre, fiche) or not meme_version_stricte(titre, fiche):
        return False
    sid = entry.get("spotify_id")
    if sid and sid in corrections_fiches.ids_refuses(track):
        return False
    if graphie_censuree(titre, fiche):
        return True
    temoin = duree_temoin(track)
    duree = (_identite_embed(sid, lire_identite) or {}).get("duration") if sid else None
    return not temoin or not duree or abs(temoin - duree) <= ECART_AUTRE_ENREGISTREMENT


def _fiche_equivalente(entry, index: Index, lire_identite):
    """L'UNIQUE fiche dont le titre équivaut à celui de la ligne sans lui être
    égal une fois normalisé, si `equivalence_confirmee` la rattache ; sinon
    None. Ni titre générique (chaque projet a les siens), ni homonymes : deux
    fiches au titre équivalent restent à l'humain ; une fiche en rôle secondaire
    ne passe qu'à défaut, si Spotify crédite son principal (`_recevable`)."""
    titre = _SUFFIXE_UPLOAD.sub("", entry["title"])
    if titre_generique(titre):
        return None
    fiches = [t for t in index.tracks if titres_equivalents(titre, t.title)]
    principales = [t for t in fiches if not t.secondary_role]
    fiches = principales or fiches
    if len(fiches) != 1 or not _recevable(fiches[0], entry.get("spotify_id"), lire_identite):
        return None
    return fiches[0] if equivalence_confirmee(entry, fiches[0], lire_identite) else None


def flou_confirme(entry, track, lire_identite) -> bool:
    """Un rapprochement FLOU qui n'en est pas un : la durée de l'ID de la
    ligne est celle de la fiche (`duree_de_la_ligne`), ou le titre est le sien
    sous une autre graphie (`equivalence_confirmee`) — rien à soumettre."""
    return duree_de_la_ligne(entry, track, lire_identite) == "meme" or equivalence_confirmee(
        entry, track, lire_identite
    )


def lien_tranche(entry, track, decisions: dict) -> bool:
    """Le lien ligne Kworb → `track` a-t-il déjà été TRANCHÉ à la main : titre
    confirmé (ou décidé) vers cette fiche dans `kworb_decisions`, ou ID
    accepté sur elle (`acceptations`) ? Alors un titre Spotify d'une autre
    « version » n'est qu'un libellé, rien à signaler : Diam's « Marine -
    Version 2006 » EST la fiche « Marine » (décision du 2026-10-13), et les
    lives de l'EP sont les fiches « Version EP » (2026-10-14) — 5 des 6
    `kworb_variante` justes du 2026-10-27."""
    if est_accepte(track, entry.get("spotify_id")):
        return True
    norm = _normalize_title(_SUFFIXE_UPLOAD.sub("", entry["title"]))
    if (decisions.get("confirmed") or {}).get(norm) == track.id:
        return True
    decision = (decisions.get("decisions") or {}).get(norm) or {}
    return decision.get("kind") not in (None, "ignore", "rendition") and (
        decision.get("track_id") == track.id
    )


#: Kworb coupe les titres longs à 99 caractères (« … - Lucky Date VIP Dru ») :
#: un titre de cette longueur ne se lit que par son début.
TITRE_KWORB_MAX = 99


def variante_suspecte(entry, track, decisions: dict) -> bool:
    """La ligne trouvée par l'ID de `track` porte-t-elle le titre d'une AUTRE
    version ? Pas quand le lien est tranché à la main (`lien_tranche`), ni
    quand le libellé désigne la version de la fiche au qualificatif près
    (Diam's « La Gamberge - Live 2006 » : fiche « (Live 2006; Version EP) »)
    ou par son seul début, coupé par Kworb (« Cudi the Kid (Lucky Date VIP
    Drumstep Edit) », 2026-10-31), ni quand l'ISRC a désigné l'ID et que Spotify
    omet seulement la version (`prouve_par_isrc`, 2026-12-24)."""
    from src.utils.spotify_identity import prouve_par_isrc

    titre = entry["title"]
    if lien_tranche(entry, track, decisions) or prouve_par_isrc(track, entry["spotify_id"], titre):
        return False
    tronque = len(titre) >= TITRE_KWORB_MAX
    return not libelle_de_la_version(titre, track.title, tronque=tronque)


#: Signalements Kworb qu'une décision PRISE DEPUIS LE RUN peut avoir réglés.
CODES_DECIDABLES = (
    "kworb_a_confirmer",
    "kworb_proposition",
    "kworb_ecartee",
    "kworb_flou",
    "kworb_variante",
)


def signalement_resolu(detecteur: str, preuves: dict, track, decisions: dict) -> bool:
    """Un signalement Kworb d'un run que les décisions PRÉSENTES règlent : il
    ne vit que jusqu'au run suivant, et une décision prise entre-temps le
    laissait au panneau (SCH « Solvable », confirmé le 2026-10-30 après le run
    du matin ; 2026-10-31). « Même morceau ? » : le titre a une décision,
    quelle qu'elle soit. Variante à classer : une décision de la taxonomie
    seulement — un rejet de l'ancienne question ne la classe pas (le run la
    repropose exprès : Kanye « Birthday Song - Chopped Not Slopped »). Ligne
    écartée ou rapprochée au flou : son lien vers la fiche est tranché, ou le
    titre rejeté. Variante d'ID : `variante_suspecte` ne la retient plus."""
    if detecteur in ("kworb_a_confirmer", "kworb_proposition"):
        norm = _normalize_title(preuves.get("kworb_title") or "")
        if norm in (decisions.get("decisions") or {}):
            return bool(norm)
        return (
            detecteur == "kworb_a_confirmer"
            and bool(norm)
            and (
                norm in (decisions.get("confirmed") or {})
                or norm in (decisions.get("rejected") or [])
            )
        )
    if track is None:
        return False
    if detecteur in ("kworb_ecartee", "kworb_flou"):
        titre = preuves.get("titre_kworb")
        if not titre:
            return False
        entree = {"title": titre, "spotify_id": preuves.get("spotify_id")}
        return lien_tranche(entree, track, decisions) or _normalize_title(titre) in (
            decisions.get("rejected") or []
        )
    if detecteur == "kworb_variante":
        titre = preuves.get("titre_spotify")
        entree = {"title": titre, "spotify_id": preuves.get("spotify_id")}
        return bool(titre) and not variante_suspecte(entree, track, decisions)
    return False


def _revient_au_titre(entry, fiche, page) -> bool:
    """La ligne dont l'ID est posé sur une AUTRE fiche revient-elle à `fiche`,
    celle qui porte son titre (Kanye « Only » / « Only One », 2026-09-24) ?

    Pas quand l'ID y est REFUSÉ à la main, ni quand la page Kworb a une AUTRE
    ligne au même titre : deux lignes au même titre sont deux enregistrements,
    et l'ID les départage — la fiche a déjà la sienne. Diam's « La Gamberge -
    Live 2006 » : la ligne de l'édition Collector de l'EP (170 s, sur la fiche
    « Version EP ») s'ajoutait à celle de l'album 2007 (166 s), +132 394
    streams comptés deux fois ; « Jeune demoiselle » de même, malgré le refus
    de l'ID posé le 2026-10-14 (2026-10-27)."""
    sid = entry.get("spotify_id")
    if sid in corrections_fiches.ids_refuses(fiche):
        return False
    norm = _normalize_title(_SUFFIXE_UPLOAD.sub("", entry["title"]))
    return not any(
        e.get("spotify_id") != sid and _normalize_title(_SUFFIXE_UPLOAD.sub("", e["title"])) == norm
        for e in page
    )


def _generique_d_un_autre_disque(sid: str | None, fiche) -> bool:
    """PUR. L'édition d'un titre GÉNÉRIQUE va-t-elle à une fiche qui a déjà son
    propre ID ? Chaque disque a son intro : « Intro - Remasterisé » (Oxmo) allait
    à l'« Intro » de *Lafiya Sessions*, seule fiche à ce titre nu (2026-12-22)."""
    propres = {fiche.spotify_id, *(e.spotify_id for e in fiche.spotify_id_entries or [])} - {None}
    return titre_generique(fiche.title) and bool(propres) and sid not in propres


def _titre_de_ligne(entry) -> str:
    """Le titre normalisé d'une ligne Kworb. Spotify nomme parfois un second
    upload « Mercy.1 », « Cold.1 » (131 M chez Kanye) : même titre, suffixe
    d'homonymie de la plateforme."""
    return _normalize_title(_SUFFIXE_UPLOAD.sub("", entry["title"]))


def _par_id_connu(entry, norm: str, index: Index, page) -> Rapprochement | None:
    """① et ② : l'ID de la ligne est partagé (rien), ou connu comme ÉDITION."""
    sid = entry.get("spotify_id")
    if sid and sid in index.ids_partages:
        return Rapprochement(motif="id_partage")
    if not sid or sid not in index.by_edition_id:
        return None
    porteur = index.by_edition_id[sid]
    if not titres_equivalents(_SUFFIXE_UPLOAD.sub("", entry["title"]), porteur.title):
        # L'ID est posé sur une AUTRE fiche que celle du titre (« Only » porte
        # l'ID d'« Only One », 2026-09-24) : si UNE fiche porte exactement le
        # titre de la ligne, les streams vont à elle et l'ID est SIGNALÉ.
        # Jamais sur un titre GÉNÉRIQUE : chaque projet a son intro, parfois
        # plusieurs interludes — « Interlude * » ne désigne pas une fiche,
        # l'ID (« Interlude ****** (Pt. 3) ») est la seule identité fiable.
        # `page` : toutes les lignes de la page (`_revient_au_titre`).
        # Un ID ACCEPTÉ à la main sur sa fiche y reste : Kery James « Le
        # ghetto français » (ID de la version acoustique de 92.2012) allait
        # à la page d'Ideal J au titre exact (2026-11-14).
        generique = titre_generique(entry["title"])
        bonnes = [t for t in index.by_title.get(norm, []) if t.id != porteur.id]
        if (
            len(bonnes) == 1
            and not generique
            and not est_accepte(porteur, sid)
            and _revient_au_titre(entry, bonnes[0], page)
        ):
            return Rapprochement(track=bonnes[0], via="id_mal_place", motif=porteur.title)
    return Rapprochement(track=porteur, via="id")


def _par_edition_de_diffusion(entry, norm: str, index: Index) -> Rapprochement | None:
    """Édition de DIFFUSION (« Impossible - Radio Edit », « Put On - Album
    Version (Edited) ») : même enregistrement, même fiche — la ligne rejoint
    l'original et ses streams S'ADDITIONNENT (décision utilisateur 2026-09-24).
    Une fiche qui porte EXACTEMENT ce titre (pas encore fusionnée) garde la main."""
    if index.by_title.get(norm):
        return None
    from src.utils.editions import socle_de

    socle_ed = socle_de(entry["title"], index.tracks) or _socle_au_sous_titre(
        entry["title"], index.tracks
    )
    if socle_ed is None or _generique_d_un_autre_disque(entry.get("spotify_id"), socle_ed):
        return None
    return Rapprochement(track=socle_ed, via="edition")


def _par_id_de_rendition(entry, norm: str, index: Index) -> Rapprochement | None:
    """② : l'ID est connu comme RENDITION ⇒ la variante, sauf si le titre désigne
    désormais une fiche à part entière."""
    sid = entry.get("spotify_id")
    if not sid or sid not in index.by_rendition_id:
        return None
    devenue = index.by_title.get(norm) or []
    if len(devenue) == 1:
        return Rapprochement(track=devenue[0], via="id")
    fiche = _fiche_de_la_version(entry["title"], index)
    if fiche is not None:
        return Rapprochement(track=fiche, via="fiche")
    return Rapprochement(track=index.by_rendition_id[sid], via="rendition_id")


def _par_titre_exact(entry, norm: str, index: Index, artist, lire_identite) -> Rapprochement | None:
    """③ : la fiche au titre exact, les homonymes départagés par les artistes
    crédités, puis par la durée."""
    sid = entry.get("spotify_id")
    candidates = index.by_title.get(norm, [])
    # Une fiche en RÔLE SECONDAIRE (reprise, page d'un autre où l'artiste n'est
    # qu'auteur) n'est jamais une ligne de SA page Kworb : Spotify ne crédite pas
    # Kanye sur la reprise de The Fray. Depuis e36, « Heartless » a neuf fiches
    # chez Kanye — sans ce filtre, chaque titre à succès coûtait une lecture de
    # l'embed, et restait sans streams si elle échouait (2026-09-24).
    principales = [c for c in candidates if not c.secondary_role]
    if principales and len(principales) < len(candidates):
        candidates = principales
    if not candidates:
        return None
    if len(candidates) == 1:
        # Seule une fiche en RÔLE SECONDAIRE porte ce titre : Kanye auteur d'un
        # « Don't Like » de ticklemytip recevait les 303 M de SON « Don't Like »
        # (2026-10-10). Elle n'est la ligne que si Spotify crédite son principal.
        if not _recevable(candidates[0], sid, lire_identite):
            return None
        return Rapprochement(track=candidates[0], via="title")
    # Homonymes (« MEILLEUR » Souffrance / « Meilleur » Goldee Money) :
    # les artistes crédités du track Spotify départagent.
    identite = lire_identite(sid) if sid else None
    credites = [a for a in (identite or {}).get("artists") or [] if a]
    credited_norm = {_normalize_title(a) for a in credites}
    premier = _normalize_title(credites[0]) if credites else None
    track = _resolve_homonym(candidates, artist.name, credited_norm, premier)
    if track:
        return Rapprochement(track=track, via="title+artistes")
    track = homonyme_par_la_duree(entry, candidates, lire_identite)
    if track:
        return Rapprochement(track=track, via="title+duree")
    return Rapprochement(motif="ambigu")


def _par_titre_voisin(
    entry, norm: str, index: Index, rejete: bool, lire_identite
) -> Rapprochement | None:
    """③, suite : un sous-titre en plus ou en moins, puis le flou à candidat unique."""
    sid = entry.get("spotify_id")
    # Un rapprochement REJETÉ par l'utilisateur ne revient jamais par une règle.
    fiche = None if rejete else _par_sous_titre(entry["title"], norm, index)
    if fiche is not None and _recevable(fiche, sid, lire_identite):
        return Rapprochement(track=fiche, via="sous_titre")

    ftrack, fscore = _fuzzy_unique(entry["title"], index.tracks)
    # Un titre qui ressemble, mais dont l'ID dure autre chose que la fiche, n'est
    # pas la fiche (`duree_de_la_ligne`) : une décision mémorisée peut encore
    # la rattacher, sinon la ligne reste sans fiche.
    if (
        ftrack
        and _recevable(ftrack, sid, lire_identite)
        and duree_de_la_ligne(entry, ftrack, lire_identite) != "autre"
    ):
        return Rapprochement(track=ftrack, via="fuzzy", score=fscore)
    return None


def _par_decision(norm: str, index: Index, decisions: dict) -> Rapprochement | None:
    """③, fin : ce que l'utilisateur a déjà tranché pour ce titre."""
    confirmed = decisions.get("confirmed", {})
    if norm in confirmed:
        track = index.by_id.get(confirmed[norm])
        if track:
            return Rapprochement(track=track, via="confirmed")

    decision = (decisions.get("decisions") or {}).get(norm)
    if decision:
        kind, tid = decision.get("kind"), decision.get("track_id")
        cible = index.by_id.get(tid) if tid else None
        if kind == "ignore":
            return Rapprochement(motif="ignore")
        if kind == "rendition" and cible is not None:
            return Rapprochement(rendition_de=cible, via="decision")
        if cible is not None:
            return Rapprochement(track=cible, via="decision")
        # Décision orpheline (morceau supprimé) : on retombe sur la proposition.
    return None


def _sans_descripteur(entry, index: Index, rejete: bool, lire_identite) -> Rapprochement:
    """④ sans descripteur de version : la durée ou une autre graphie répondent,
    sinon « même morceau ? » est proposé."""
    if rejete:
        return Rapprochement(motif="rejete")
    sid = entry.get("spotify_id")
    cand, score = _best_candidate(entry["title"], index.tracks)
    # « Même morceau ? » : la durée de l'ID répond quand elle le peut
    # (`duree_de_la_ligne`, panneau de The Game, 2026-11-03).
    verdict = duree_de_la_ligne(entry, cand, lire_identite) if cand else None
    if verdict == "meme" and _recevable(cand, sid, lire_identite):
        return Rapprochement(track=cand, via="duree", score=score)
    # Le titre de la fiche sous une autre graphie (2026-11-06).
    equivalente = _fiche_equivalente(entry, index, lire_identite)
    if equivalente is not None and not _generique_d_un_autre_disque(sid, equivalente):
        return Rapprochement(track=equivalente, via="equivalent")
    if verdict == "autre":
        return Rapprochement(motif="autre_duree")
    if cand:
        return Rapprochement(
            suggestion={
                "kworb_title": entry["title"],
                "streams": entry["streams"],
                "daily": entry["daily_streams"],
                "track_id": cand.id,
                "db_title": cand.title,
                "score": score,
            }
        )
    return Rapprochement(motif="aucun")


def _par_rendition(entry, index: Index, rejete: bool, motifs: list[str]) -> Rapprochement:
    """④ pour une RENDITION : la fiche de cette version, sinon le socle unique
    (rattachement automatique), sinon une proposition."""
    sid = entry.get("spotify_id")
    socle = socle_normalise(entry["title"])
    fiche = _fiche_de_la_version(entry["title"], index)
    if fiche is not None:
        return Rapprochement(track=fiche, via="fiche")
    trouve = original_de(socle, index)
    parent, parents = trouve.fiche, trouve.candidats
    # Kworb `*` : l'artiste n'est pas premier crédité — la version est la
    # sortie d'un autre (« Jour Meilleur (feat. Orelsan) - Lost Frequencies
    # Edit », un remix nommé que la taxonomie lit « Edit ») : proposée.
    tiers = bool(entry.get("is_feature"))
    if parent is not None and sid and not rejete and not trouve.par_sous_titre and not tiers:
        return Rapprochement(rendition_de=parent, via="rendition_auto")
    if parent is None and not parents:
        return Rapprochement(motif="aucun")
    if trouve.par_sous_titre:
        motifs.append(f"socle trouvé par son sous-titre : « {parent.title} »")
    if tiers:
        motifs.append("Kworb : l'artiste n'est pas premier crédité (*)")
    if parent is None:
        motifs.append(
            f"{len(parents)} fiche(s) en rôle secondaire portent ce socle"
            if all(p.secondary_role for p in parents)
            else f"{len(parents)} morceaux portent ce socle"
        )
    return Rapprochement(
        suggestion={
            "kworb_title": entry["title"],
            "streams": entry["streams"],
            "daily": entry["daily_streams"],
            "spotify_id": sid,
            "is_feature": tiers,
            "kind": nature_de_version(entry["title"]),
            "socle": socle_du_titre(entry["title"]),
            "remixer": None,
            "parent_track_id": parent.id if parent else None,
            "parent_title": parent.title if parent else None,
            "credited": [],
            "identite": None,
            "existants": [],
            "proposition": "rendition" if parent else "ignore",
            "motifs": motifs,
            "track_id": parent.id if parent else None,
            "db_title": parent.title if parent else None,
            "score": 0.0,
        }
    )


def rapprocher(
    entry, index: Index, artist, decisions: dict, lire_identite, page=()
) -> Rapprochement:
    """À quel morceau de la base appartient cette ligne Kworb ?

    Niveaux, du plus sûr au moins sûr :
      ① ID partagé par deux lignes de l'artiste ⇒ rien (défaut C) ;
      ② ID connu comme ÉDITION ⇒ le morceau ; comme RENDITION ⇒ la variante
         (sauf si le titre Kworb désigne désormais une ligne de base à part
         entière : la variante est devenue morceau, l'ID est à elle) ;
      ③ titre exact unique / homonymes départagés par les artistes crédités /
         flou à candidat unique / confirmation mémorisée — inchangé ;
      ④ sinon le DESCRIPTEUR de version tranche : rien ⇒ suggestion floue ;
         RENDITION dont une FICHE de même famille existe ⇒ ce morceau ; sinon à
         socle unique ⇒ rattachement automatique au souche ; REMIX ⇒ jamais
         automatique, proposition pour le dialogue (décision mémorisée ensuite).

    Un niveau par fonction ; le premier qui répond l'emporte, l'ORDRE est la règle.
    """
    norm = _titre_de_ligne(entry)
    rejete = norm in (decisions.get("rejected") or [])
    trouve = (
        _par_id_connu(entry, norm, index, page)
        or _par_edition_de_diffusion(entry, norm, index)
        or _par_id_de_rendition(entry, norm, index)
        or _par_titre_exact(entry, norm, index, artist, lire_identite)
        or _par_titre_voisin(entry, norm, index, rejete, lire_identite)
        or _par_decision(norm, index, decisions)
    )
    if trouve is not None:
        return trouve
    if not porte_une_version(entry["title"]):
        return _sans_descripteur(entry, index, rejete, lire_identite)

    motifs = []
    if rejete:
        # L'ancien dialogue posait une AUTRE question (« même morceau ? ») :
        # un rejet n'a pas répondu à celle-ci. Reproposé UNE fois — la décision
        # prise ferme la porte.
        motifs.append("précédemment rejeté (ancienne question « même morceau ? »)")
    if est_une_rendition(entry["title"]):
        return _par_rendition(entry, index, rejete, motifs)
    return Rapprochement(suggestion=_proposition_remix(entry, index, artist, lire_identite, motifs))


COMPTEUR_DE_LA_FICHE_TOLERANCE = 0.02


def compteur_de_la_fiche_sur_la_page(track, sid: str, lus_web: dict[int, int], lignes) -> bool:
    """PUR (2026-11-15). Une AUTRE ligne de la page, au titre de la fiche,
    porte-t-elle le compteur que Spotify lit sur l'ID de la fiche (± 2 %) ?

    Alors l'upload de la fiche EST sur la page, sous un autre ID (Spotify relie
    les rééditions : l'ID « 10th Anniversary » de Mac Miller, absent de Kworb,
    lit les 194 M de la ligne d'origine) : une ligne plus petite au même titre
    est un SECOND upload, qui se somme, pas un upload qui prendrait sa place."""
    from src.utils.version_descriptors import meme_titre_normalise

    lu = lus_web.get(track.id) or 0
    if lu <= 0:
        return False
    return any(
        (e.get("spotify_id") or "") != (sid or "")
        and e.get("streams")
        and abs(e["streams"] - lu) <= COMPTEUR_DE_LA_FICHE_TOLERANCE * lu
        and meme_titre_normalise(e.get("title"), track.title)
        for e in lignes or ()
    )


#: Voies où le TITRE seul désigne la fiche : l'ID de la ligne peut être celui
#: d'un autre upload (`autre_upload_que_la_fiche`).
VOIES_PAR_TITRE = (
    "title",
    "title+artistes",
    "title+duree",
    "fuzzy",
    "duree",
    "equivalent",
    "sous_titre",
)


def autre_upload_que_la_fiche(
    track, sid: str, streams: int, ids_page: set, lus_web: dict[int, int], lignes=None
) -> bool:
    """PUR (6F, 2026-09-24). Une ligne Kworb rapprochée par le TITRE, portant
    l'ID `sid`, est-elle un AUTRE upload que celui de la fiche ?

    Oui seulement si l'ID PROPRE de la fiche n'est sur AUCUNE ligne de la page
    ET que Spotify (pages web, qui n'attribuent que par ID) le lit à plus du
    DOUBLE de la ligne : Kid Cudi « Day 'N' Nite », un autre upload à 9 M contre
    66 M lus sur l'ID de la fiche. Mesuré au rejeu (2026-09-24), les deux
    conditions sont nécessaires : « ID différent » seul écartait 396 lignes
    justes (seconds uploads qui se SOMMENT, « Boulbi » 38 M) ; « lu plus haut »
    en écartait encore 139 — l'ID propre est souvent une autre ÉDITION du même
    enregistrement, et Spotify compte par enregistrement : même nombre, un peu
    plus frais (11 M contre 10,8 M). Un autre upload diffère d'un ordre.

    Sauf quand une autre ligne au titre de la fiche porte déjà le compteur lu
    sur son ID (`compteur_de_la_fiche_sur_la_page`) : la ligne plus petite est
    alors un second upload, sommé (Mac Miller, *Watching Movies*, 2026-11-15).
    """
    propres = {track.spotify_id, *(e.spotify_id for e in track.spotify_id_entries or [])} - {None}
    if not propres or sid in propres or propres & ids_page:
        return False
    if lus_web.get(track.id, 0) <= 2 * (streams or 0):
        return False
    return not compteur_de_la_fiche_sur_la_page(track, sid, lus_web, lignes)


def editions_seules_sur_la_page(
    track, lignes: list[dict], total: int, ids_page: set, lus_web: dict[int, int], page=None
) -> bool:
    """PUR. Kworb ne liste que d'AUTRES parutions de la fiche : son ID principal n'est
    sur aucune ligne de la page, et Spotify le lit à plus du double de leur somme.
    Même critère que `autre_upload_que_la_fiche`, pour des lignes rapprochées par
    leur ID d'édition : « Wanna Move » de Big Boi, deux fois sur *Press Play* chez
    Spotify, 967 793 à l'ID de la fiche et 232 124 à l'autre, le seul que Kworb
    suive (2026-12-23). En deçà du double, Kworb reste : c'est le plus souvent le
    même compteur, relevé un autre jour (49 fiches sur 53).

    Ni quand une autre ligne au même titre porte le compteur lu sur l'ID de la
    fiche (`compteur_de_la_fiche_sur_la_page`) : cet ID peut être celui d'un AUTRE
    morceau (« Nice » de The Game portait l'ID de « Nice » de Chris Brown). Un ID
    d'édition ACCEPTÉ à la main n'y change rien : l'accord porte sur l'identité,
    pas sur le total ; un titre Kworb confirmé à la main, si."""
    principal = track.spotify_id
    if not principal or principal in ids_page:
        return False
    if any(ligne.get("spotify_id") in (None, principal) for ligne in lignes):
        return False
    if lus_web.get(track.id, 0) <= 2 * (total or 0):
        return False
    return not any(
        compteur_de_la_fiche_sur_la_page(track, ligne["spotify_id"], lus_web, page)
        for ligne in lignes
    )


def _scrape_validated(scraper, artist, data_manager, spotify_artist_id, *, revoter=True):
    """Scrape la page songs et valide l'identité. Re-vote une fois si mismatch.

    `revoter=False` pour le COMPTAGE (② de l'étape Identité, 2026-09-28) : seul
    l'étape Identité produit l'identité d'artiste ; un run de streams qui tombe
    sur une page d'un homonyme s'arrête et le DIT, sans remplacer l'ID.

    Returns:
        (page_songs, spotify_artist_id_corrigé) — page_songs=None si échec/identité fausse.
    """
    page = scraper.scrape_songs(spotify_artist_id)
    page_name = page.get("artist_name") if page else None

    if page and page["entries"] and _names_match(page_name, artist.name):
        return page, spotify_artist_id

    if page is None and scraper.absente and not revoter:
        # 404 au COMPTAGE : Kworb ne suit pas cet artiste (sous son seuil).
        # Conseiller de relancer l'Identité bouclait — elle a fait le même
        # constat (B.B. Jacques, 2026-09-29).
        logger.info(
            f"ℹ️ '{artist.name}' n'a pas de page Kworb (sous son seuil) : "
            "les streams viennent des pages Spotify"
        )
        return None, spotify_artist_id

    if page and page_name and not _names_match(page_name, artist.name):
        logger.warning(
            f"🚨 Page Kworb de {spotify_artist_id} = '{page_name}' ≠ '{artist.name}' "
            f"— ID artiste erroné (homonyme/collab), re-vote sans feats"
        )
    else:
        logger.warning(f"⚠️ Page Kworb vide/absente pour {spotify_artist_id} — re-vote")

    if not revoter:
        logger.warning("   Streams ne revote pas l'ID d'artiste : relancer l'étape Identité")
        return None, spotify_artist_id
    revoted = _vote_artist_spotify_id(artist, data_manager)
    if not revoted or revoted == spotify_artist_id:
        return None, spotify_artist_id

    page = scraper.scrape_songs(revoted)
    page_name = page.get("artist_name") if page else None
    if page and page["entries"] and _names_match(page_name, artist.name):
        logger.info(f"🔁 ID artiste corrigé: {spotify_artist_id} → {revoted}")
        data_manager.update_artist_spotify_id(artist.id, revoted)
        artist.spotify_id = revoted
        return page, revoted

    if page_name:
        logger.error(f"🚨 Après re-vote, page = '{page_name}' ≠ '{artist.name}' — abandon")
    return None, spotify_artist_id


def _decisions_memorisees(nom: str) -> dict:
    """Ce que l'utilisateur a déjà tranché pour cet artiste (confirmé, rejeté,
    décidé), pour ne pas redemander ; vide si la mémoire est illisible."""
    try:
        from src.utils.kworb_links_manager import KworbLinksManager

        return KworbLinksManager().load(nom)
    except (OSError, ValueError):
        return {"confirmed": {}, "rejected": [], "decisions": {}}


def relier_ids_kworb(artist, data_manager, scraper=None, lire_identite=None) -> dict:
    """Les ID Spotify que la page Kworb de l'artiste RELIE à ses fiches — et
    rien d'autre : ni stream, ni total, ni signalement (② de l'étape Identité,
    décision utilisateur 2026-09-28 : Kworb lit le vrai catalogue Spotify, il
    déménage dans l'étape qui relie ; le run Streams ne fait plus que COMPTER).

    Même page validée, même index, même `rapprocher`, mêmes décisions
    mémorisées et même garde « autre upload » que le comptage : deux verdicts
    de rapprochement divergents seraient deux vérités. Écrit : l'ID d'une
    ÉDITION sur l'édition (`editions.rattacher`), l'ID d'une fiche qui n'en a
    pas après le gate d'identité (le plus fort des deux — la durée de Deezer
    est connue quand l'étape l'appelle).

    Rend `{ids_poses, editions, lignes, page}` ; `page` = False si aucune page
    validée (artiste Spotify inconnu, homonyme) — rien n'est écrit alors.
    """
    res = {"ids_poses": 0, "editions": 0, "lignes": 0, "page": False}
    spotify_artist_id = getattr(artist, "spotify_id", None)
    if not spotify_artist_id:
        logger.info(f"Kworb (identité) : pas d'ID Spotify pour '{artist.name}' — rien à relier")
        return res
    scraper = scraper or KworbScraper()
    page_songs, _ = _scrape_validated(scraper, artist, data_manager, spotify_artist_id)
    if not page_songs:
        return res
    res["page"] = True
    index = construire_index(data_manager.get_artist_tracks(artist.id))
    lire_identite = _avec_memoire(lire_identite or spotify_identity.lire_identite_http)
    decisions = _decisions_memorisees(artist.name)
    lus_web = data_manager.get_stream_observation_values("spotify_web")
    ids_page = {e["spotify_id"] for e in page_songs["entries"] if e.get("spotify_id")}

    for entry in page_songs["entries"]:
        res["lignes"] += 1
        sid = entry.get("spotify_id")
        if not sid:
            continue
        r = rapprocher(entry, index, artist, decisions, lire_identite, page_songs["entries"])
        # Variantes, propositions, lignes sans fiche : l'affaire du comptage.
        if r.track is None or r.suggestion is not None or r.rendition_de is not None:
            continue
        if r.via == "rendition_id":
            continue
        track, via = r.track, r.via
        if via in VOIES_PAR_TITRE and autre_upload_que_la_fiche(
            track, sid, entry["streams"], ids_page, lus_web, page_songs["entries"]
        ):
            continue
        if via == "edition":
            # L'ID de l'édition est noté SUR l'édition, jamais comme ID principal
            # de l'original (la récolte Spotify lui attribuerait son compteur).
            from src.utils.editions import rattacher

            rattacher(data_manager, track, entry["title"], "kworb", spotify_id=sid)
            res["editions"] += 1
            continue
        if (  # noqa: SIM102
            via != "id"
            and not track.spotify_id
            # Kworb rapproche par titre avant de livrer son lien : l'ID peut
            # désigner un autre morceau (1 cas sur 130 mesuré). Une requête
            # n'est dépensée que lorsqu'un ID est sur le point d'être écrit.
            and valider_identite(track, sid, lire_identite=lire_identite)
        ):
            if data_manager.update_track_spotify_id(track.id, sid):
                track.spotify_id = sid
                res["ids_poses"] += 1
    logger.info(
        f"🔗 Kworb (identité) : {res['ids_poses']} ID posé(s), {res['editions']} édition(s) "
        f"sur {res['lignes']} lignes"
    )
    return res


def rapprochements(artist, data_manager, scraper=None, lire_identite=None) -> list[dict] | None:
    """Le verdict de `rapprocher` pour CHAQUE ligne de la page Kworb, sans rien
    écrire (chantier E, 2026-10-13) : sous `brut.rejeu()`, la page et les
    lectures d'identité Spotify viennent du brut gardé — une règle changée se
    juge en comparant deux sorties. Même page validée (sans re-vote), même
    index, mêmes décisions mémorisées que le comptage. None sans page."""
    spotify_artist_id = getattr(artist, "spotify_id", None)
    if not spotify_artist_id:
        return None
    scraper = scraper or KworbScraper()
    page, _ = _scrape_validated(scraper, artist, data_manager, spotify_artist_id, revoter=False)
    if not page:
        return None
    index = construire_index(data_manager.get_artist_tracks(artist.id))
    lire_identite = _avec_memoire(lire_identite or spotify_identity.lire_identite_http)
    decisions = _decisions_memorisees(artist.name)

    return [
        verdict_vers_dict(
            entry, rapprocher(entry, index, artist, decisions, lire_identite, page["entries"])
        )
        for entry in page["entries"]
    ]


def verdict_vers_dict(entry, r: "Rapprochement") -> dict:
    """PUR. Le verdict d'une ligne, comparable d'un rejeu à l'autre."""

    def fiche(t):
        return {"id": t.id, "titre": t.title} if t is not None else None

    return {
        "titre": entry["title"],
        "spotify_id": entry.get("spotify_id"),
        "streams": entry.get("streams"),
        "fiche": fiche(r.track),
        "via": r.via,
        "rendition_de": fiche(r.rendition_de),
        "suggestion": bool(r.suggestion),
        "motif": r.motif,
    }


#: Relectures de compteur par artiste, au plus (`_relire_si_perimee`).
RELECTURES_MAX = 20

# ── Le comptage : lire, décider, écrire ───────────────────────────────────────
#
# `update_kworb_streams` enchaîne trois temps, pour les morceaux puis pour les
# albums. LIRE rassemble la page et la base (`Lecture`). DÉCIDER n'écrit rien :
# il remplit une `Decision` et le bilan, et ne sort que par les lecteurs que la
# `Lecture` lui donne. ÉCRIRE applique la `Decision`, dans l'ordre des lignes.


@dataclass
class Lecture:
    """Ce que la page Kworb et la base disent, lu avant toute décision."""

    artist: object
    entries: list[dict]
    kworb_date: datetime | None
    index: Index
    decisions: dict
    #: Compteurs `spotify_web` par fiche ; une relecture l'y met à jour.
    lus_web: dict[int, int]
    dates_web: dict
    ids_page: set[str]
    #: Lecteurs appelés au besoin : l'identité d'un ID (embed), les années des
    #: parutions d'une fiche, le compteur actuel d'un ID (None : hors ligne).
    lire_identite: object
    annees_de: object
    relire_compteur: object = None


@dataclass
class Rendition:
    """Un compteur à noter sur la VARIANTE d'un morceau souche, hors total."""

    parent: object
    entry: dict
    via: str
    #: La fiche de la version quand elle en a une : le souche n'en garde que
    #: l'indication, et la ligne n'est ni comptée ni perdue par cette écriture.
    fiche: object = None
    ecrite: bool = False


@dataclass
class Relecture:
    """Un compteur Spotify relu pendant la décision, à enregistrer."""

    track_id: int
    compteur: int
    lu_le: datetime


@dataclass
class Decision:
    """Ce que les lignes de la page font aux fiches. Rien n'est encore écrit."""

    #: Renditions et relectures, dans l'ordre des lignes de la page.
    au_fil: list = field(default_factory=list)
    #: `{fiche: {streams, daily}}` : le compteur Kworb de chaque fiche.
    compteurs: dict[int, dict] = field(default_factory=dict)
    #: Fiches à qui une ligne a été refusée : leur ancienne lecture part.
    refusees: set[int] = field(default_factory=set)
    #: `(titre, streams, rendition)` des lignes sans fiche ; avec une rendition,
    #: la ligne n'est perdue que si son écriture échoue.
    sans_fiche: list[tuple] = field(default_factory=list)
    #: Fiches dont un compteur a déjà été redemandé.
    relues: set[int] = field(default_factory=set)
    #: ID de lignes en litige dont la page n'a pas répondu : personne ne sait si la
    #: ligne est à la fiche.
    muettes: set[str] = field(default_factory=set)


def _bilan_vide() -> dict:
    """Le bilan d'un comptage, avant la première ligne."""
    return {
        "matched": 0,
        "unmatched": 0,
        "albums_updated": 0,
        "unmatched_titles": [],
        "unmatched_details": [],  # [(titre kworb, streams)] triés desc — pour la GUI
        "matched_by_id": 0,
        "matched_by_title": 0,
        "matched_by_fuzzy": 0,
        "fuzzy_matched": [],  # [(titre kworb, titre base, score)] — à vérifier côté GUI
        # Flous et « même morceau ? » que la durée de l'ID confirme : non soumis.
        "flous_confirmes": [],  # [(titre kworb, titre base)]
        # Rapprochements INCERTAINS (bande sous le seuil auto) : NON écrits,
        # à confirmer/rejeter par l'utilisateur (mémorisé ensuite).
        "suggestions": [],  # [{kworb_title, streams, daily, track_id, db_title, score}]
        "albums_excluded": [],
        "artist_name": None,
        "kworb_updated": None,
        # 2026-09-21 — ce que le rapprochement SIGNALE (cf. `rapprocher`) :
        "ids_partages": [],  # [(spotify_id, [titres])] : un ID sur 2 lignes, rien écrit
        "doublons_evidents": [],  # [(spotify_id, [titres])] : écrit sur la 1ʳᵉ fiche, à fusionner
        "renditions_rattachees": [],  # [(titre kworb, titre parent, streams)]
        "variantes_suspectes": [],  # [(titre base, titre spotify, id)] : ID mal attribué ?
        #: ID porté par une autre fiche que celle du titre : streams à la bonne
        #: fiche, ID à déplacer (`scripts/deplacer_ids_spotify.py`).
        "ids_mal_places": [],  # [(id, fiche porteuse, fiche au bon titre)]
        "multi_lignes": [],  # [(titre, n lignes, n comptées, total)]
        #: Titres au compteur LAISSÉ : une de leurs lignes n'a pas pu être identifiée.
        "abstentions": [],
        "lignes_ecartees": [],  # [(titre kworb, streams, titre base)] : autre enregistrement
        # Le même contenu, par FICHE, pour le panneau « À trancher » (2026-09-27) :
        # [{detecteur, track, morceau, motif, preuves, impact}] — `services/streams`
        # en fait des signalements (`revue_signalements`).
        "a_trancher": [],
        #: Fiches dont l'observation Kworb a été retirée (ID non attribuable).
        "observations_retirees": [],
    }


# ── Lire ──────────────────────────────────────────────────────────────────────


def _lire_pour_compter(artist, data_manager, page, lire_identite, relire_compteur) -> Lecture:
    """TEMPS 1 : la base, une fois la page validée."""

    def annees_de(tid) -> set[str]:
        return {
            str(p["release_date"])[:4]
            for p in data_manager.get_track_releases(tid)
            if p.get("release_date")
        }

    return Lecture(
        artist=artist,
        entries=page["entries"],
        kworb_date=page["last_updated"],
        index=construire_index(data_manager.get_artist_tracks(artist.id)),
        decisions=_decisions_memorisees(artist.name),
        lus_web=data_manager.get_stream_observation_values("spotify_web"),
        dates_web=(
            data_manager.get_stream_observation_dates("spotify_web") if relire_compteur else {}
        ),
        ids_page={e["spotify_id"] for e in page["entries"] if e.get("spotify_id")},
        # lu dans son module À L'APPEL : importé par nom, l'original était figé et la
        # neutralisation des tests (conftest) ne l'atteignait pas — le test de backfill
        # interrogeait le vrai open.spotify.com (mesuré 2026-09-28)
        lire_identite=_avec_memoire(lire_identite or spotify_identity.lire_identite_http),
        annees_de=annees_de,
        relire_compteur=relire_compteur,
    )


# ── Décider ───────────────────────────────────────────────────────────────────


def _signaler_ids_en_double(index: Index, result: dict) -> None:
    """Les ID portés par plusieurs fiches : partagés (rien ne leur sera attribué)
    ou doublons à fusionner (la première fiche reçoit la ligne)."""
    result["ids_partages"] = [
        (sid, sorted(t.title for t in ts)) for sid, ts in sorted(index.ids_partages.items())
    ]
    for sid, titres in result["ids_partages"]:
        logger.warning(
            f"⚠️ ID Spotify {sid} porté par {len(titres)} morceaux de l'artiste "
            f"({' | '.join(titres)}) — aucune ligne Kworb ne lui sera attribuée"
        )
    result["doublons_evidents"] = [
        (sid, sorted([index.by_edition_id[sid].title] + [t.title for t in ts]))
        for sid, ts in sorted(index.doublons.items())
        if sid not in index.reeditions
    ]
    for sid, ts in sorted(index.ids_partages.items()):
        for t in ts:
            autres = sorted(x.title for x in ts if x is not t)
            _a_trancher(
                result,
                "kworb_id_partage",
                t,
                f"ID Spotify {sid} porté aussi par « {' | '.join(autres)} » — aucun stream écrit",
                {"spotify_id": sid},
            )
    for sid, ts in sorted(index.doublons.items()):
        if sid in index.reeditions:
            continue
        fiches = [index.by_edition_id[sid], *ts]
        for t in fiches:
            autres = sorted(x.title for x in fiches if x is not t)
            _a_trancher(
                result,
                "kworb_doublon",
                t,
                f"même ID Spotify {sid} que « {' | '.join(autres)} » — doublon à fusionner",
                {"spotify_id": sid},
            )


def _relire_si_perimee(track, lu: Lecture, decision: Decision) -> bool:
    """La lecture Spotify qui ferait écarter une ligne Kworb est PÉRIMÉE : la
    refaire, et rendre True si elle a répondu (`lus_web` est alors à jour, et la
    relecture attend d'être écrite).

    Spotify peut séparer deux compteurs qu'il additionnait (« Back Like That
    (Remix) », 24,2 M en novembre, 10,0 M le 2026-12-22, comme la ligne écartée).
    Une seule relecture par fiche ; `relire_compteur` None : hors ligne."""
    from src.config import settings

    if lu.relire_compteur is None or not track.spotify_id or track.id in decision.relues:
        return False
    if len(decision.relues) >= RELECTURES_MAX:
        return False
    vu = lu.dates_web.get(track.id)
    vu = datetime.fromisoformat(vu) if isinstance(vu, str) else vu
    if vu is not None and (datetime.now() - vu).days < settings.spotify_web_freshness_days:
        return False
    decision.relues.add(track.id)
    compteur = lu.relire_compteur(track.spotify_id)
    if compteur is None:
        return False
    decision.au_fil.append(Relecture(track.id, compteur, datetime.now()))
    lu.lus_web[track.id] = compteur
    return True


def _autre_upload(track, sid, streams, lu: Lecture, decision: Decision) -> bool:
    """`autre_upload_que_la_fiche`, sur un compteur à jour."""
    args = (track, sid, streams, lu.ids_page, lu.lus_web, lu.entries)
    return autre_upload_que_la_fiche(*args) and not (
        _relire_si_perimee(track, lu, decision) and not autre_upload_que_la_fiche(*args)
    )


def _autre_parution_seule(
    track, lignes: list[dict], total: int, lu: Lecture, decision: Decision
) -> bool:
    """`editions_seules_sur_la_page`, sur un compteur à jour ; jamais pour un lien
    tranché à la main."""
    if any(lien_tranche({"title": x["title"]}, track, lu.decisions) for x in lignes):
        return False
    args = (track, lignes, total, lu.ids_page, lu.lus_web, lu.entries)
    return editions_seules_sur_la_page(*args) and not (
        _relire_si_perimee(track, lu, decision) and not editions_seules_sur_la_page(*args)
    )


def _ecarter_ligne(ligne, track, decision: Decision, result: dict) -> None:
    """La ligne est un autre enregistrement que `track` : sans fiche, et signalée."""
    titre, streams = ligne["title"], ligne["streams"]
    result["lignes_ecartees"].append((titre, streams, track.title))
    _ligne_ecartee(result, track, titre, streams, ligne.get("spotify_id"))
    decision.sans_fiche.append((titre, streams, None))


def _decider_sans_fiche(entry, motif: str | None, decision: Decision) -> None:
    """`rapprocher` n'a rendu aucune fiche. Un ID partagé est déjà signalé, une
    fois pour toutes (`_signaler_ids_en_double`)."""
    if motif == "id_partage":
        return
    if motif == "ambigu":
        logger.warning(f"⚠️ Titre ambigu NON résolu, passé: '{entry['title']}'")
    elif motif != "rejete":
        logger.debug(f"⚠️ Pas de match en DB: '{entry['title']}'")
    decision.sans_fiche.append((entry["title"], entry["streams"], None))


def _indiquer_au_souche(entry, track, lu: Lecture, decision: Decision) -> None:
    """La version a sa propre fiche : ses streams sont à elle. Le SOUCHE garde
    quand même l'indication (décision utilisateur), avec le pointeur vers la
    fiche — affichée sans compter."""
    trouve = original_de(socle_normalise(entry["title"]), lu.index)
    parent = lu.index.by_rendition_id.get(entry["spotify_id"]) or (
        None if trouve.par_sous_titre else trouve.fiche
    )
    if parent is not None and parent.id != track.id:
        decision.au_fil.append(Rendition(parent, entry, "fiche", fiche=track))


def _signaler_rapprochement(entry, r: Rapprochement, lu: Lecture, result: dict) -> None:
    """Ce qu'une ligne RATTACHÉE donne à vérifier, selon sa voie."""
    track, via = r.track, r.via
    if via in ("duree", "equivalent") or (
        via == "fuzzy" and flou_confirme(entry, track, lu.lire_identite)
    ):
        result["flous_confirmes"].append((entry["title"], track.title))
        logger.info(
            f"🔗 Kworb '{entry['title']}' → '{track.title}' : titre proche, "
            f"même durée ou même titre écrit autrement — confirmé"
        )
    elif via == "fuzzy":
        result["fuzzy_matched"].append((entry["title"], track.title, r.score))
        _a_trancher(
            result,
            "kworb_flou",
            track,
            f"ligne Kworb « {entry['title']} » rapprochée à {r.score:.0%} — même morceau ?",
            preuves_de_ligne(entry["title"], entry.get("spotify_id")),
            entry["streams"],
        )
        logger.info(
            f"≈ Match flou ({r.score:.0%}): Kworb '{entry['title']}' → base '{track.title}'"
        )
    elif via == "title+artistes":
        logger.info(
            f"🔎 Homonyme résolu par artistes crédités: '{entry['title']}' "
            f"→ track #{track.id} ({getattr(track, 'primary_artist_name', None) or lu.artist.name})"
        )
    elif via == "title+duree":
        logger.info(
            f"⏱️ Homonyme résolu par la durée de l'ID : '{entry['title']}' "
            f"→ track #{track.id} « {track.title} »"
        )
    elif via in ("confirmed", "decision"):
        logger.info(f"🔗 Kworb (décision mémorisée): '{entry['title']}' → '{track.title}'")
    elif via == "id_mal_place":
        result["ids_mal_places"].append((entry.get("spotify_id"), r.motif, track.title))
        _a_trancher(
            result,
            "kworb_id_mal_place",
            track,
            f"l'ID {entry.get('spotify_id')} est posé sur « {r.motif} » ; "
            f"la ligne Kworb « {entry['title']} » revient à cette fiche",
            {"spotify_id": entry.get("spotify_id"), "porteur": r.motif},
            entry["streams"],
        )
        logger.warning(
            f"🔀 ID {entry.get('spotify_id')} posé sur « {r.motif} » : la ligne Kworb "
            f"« {entry['title']} » va à la fiche « {track.title} »"
        )
    elif via == "id" and variante_suspecte(entry, track, lu.decisions):
        # L'ID en base dit « ce morceau », son titre Spotify dit une AUTRE
        # version : c'est la signature d'un ID mal attribué (« Heartless
        # (Remix) » qui porte l'ID de « Heartless »). On écrit ce que l'ID
        # affirme — c'est la clé — mais on le DIT, et la vérification des
        # identifiants Spotify (motif « variante ») le répare.
        result["variantes_suspectes"].append((track.title, entry["title"], entry["spotify_id"]))
        _a_trancher(
            result,
            "kworb_variante",
            track,
            f"l'ID {entry['spotify_id']} désigne « {entry['title']} » sur Spotify — "
            "autre version ?",
            {"spotify_id": entry["spotify_id"], "titre_spotify": entry["title"]},
            entry["streams"],
        )
        logger.warning(
            f"🔀 ID {entry['spotify_id']} : la base attend « {track.title} », Spotify "
            f"sert « {entry['title']} » — à vérifier (identifiants Spotify)"
        )


def _decider_ligne(
    entry, lu: Lecture, lignes: dict[int, list[dict]], decision: Decision, result: dict
) -> None:
    """Le sort d'UNE ligne de la page : comptée sur une fiche (`lignes`), notée
    sur une variante, proposée, écartée ou sans fiche."""
    r = rapprocher(entry, lu.index, lu.artist, lu.decisions, lu.lire_identite, lu.entries)

    # Un ID connu comme RENDITION du morceau : son compteur va sur la ligne de
    # la variante, jamais sur le parent.
    parent = r.track if r.via == "rendition_id" else r.rendition_de
    if parent is not None:
        rendition = Rendition(parent, entry, r.via)
        decision.au_fil.append(rendition)
        decision.sans_fiche.append((entry["title"], entry["streams"], rendition))
        return
    if r.suggestion is not None:
        result["suggestions"].append(r.suggestion)
        logger.info(
            f"❓ Proposition ({r.suggestion.get('proposition') or 'même morceau ?'}) : "
            f"Kworb '{entry['title']}' — à confirmer"
        )
        return
    if r.track is None:
        _decider_sans_fiche(entry, r.motif, decision)
        return

    track, via = r.track, r.via
    sid = entry.get("spotify_id")
    if (
        via in VOIES_PAR_TITRE
        and sid
        and not lien_tranche(entry, track, lu.decisions)
        and _autre_upload(track, sid, entry["streams"], lu, decision)
    ):
        decision.refusees.add(track.id)
        _ecarter_ligne(entry, track, decision, result)
        logger.warning(
            f"⚠️ Ligne Kworb '{entry['title']}' ({entry['streams']:,}, ID {sid}) écartée : "
            f"« {track.title} » a son propre ID ({track.spotify_id}), lu sur Spotify"
        )
        return
    if via == "fiche" and sid:
        _indiquer_au_souche(entry, track, lu, decision)
    _signaler_rapprochement(entry, r, lu, result)

    # Plus d'écriture d'ID ici (② de l'étape Identité, 2026-09-28) : les ID
    # d'édition et le backfill sont posés par `relier_ids_kworb`, appelé par
    # l'étape Identité. Ce run ne fait plus que COMPTER.
    lignes.setdefault(track.id, []).append(
        {
            "title": entry["title"],
            "spotify_id": sid,
            "streams": entry["streams"],
            "daily": entry["daily_streams"],
            "via": via,
        }
    )
    result["matched"] += 1
    cle = {"id": "matched_by_id", "fuzzy": "matched_by_fuzzy"}.get(via, "matched_by_title")
    result[cle] += 1
    logger.debug(f"✅ Match ({via}): '{entry['title']}' → {entry['streams']:,} streams")


def _rendre_aux_autres_fiches(
    lignes: dict[int, list[dict]], lu: Lecture, decision: Decision
) -> dict[int, list[dict]]:
    """Les lignes dont la durée désigne une AUTRE fiche du même morceau souche
    passent à elle (`lignes_d_une_autre_fiche`)."""
    lire = _en_notant_les_muettes(lu.lire_identite, decision.muettes)
    for track_id, siennes in list(lignes.items()):
        track = lu.index.by_id[track_id]
        gardees, deplacees = lignes_d_une_autre_fiche(
            siennes, track, lu.index.tracks, lire, lu.annees_de
        )
        for ligne, autre in deplacees:
            logger.info(
                f"Ligne Kworb « {ligne['title']} » : durée de « {autre.title} », "
                f"pas de « {track.title} »"
            )
            lignes.setdefault(autre.id, []).append(ligne)
        lignes[track_id] = gardees
    return {tid: siennes for tid, siennes in lignes.items() if siennes}


def _decider_compteur(
    track, lignes: list[dict], lu: Lecture, decision: Decision, result: dict
) -> None:
    """Le compteur d'UNE fiche : ses lignes, moins celles d'un autre
    enregistrement, sommées (`sommer_editions`). Une ligne en litige dont la page
    Spotify n'a pas répondu : aucun compteur ce run, l'ancien reste (absent ≠
    échec ; Everlast « Weakness », 1,89 M au lieu de 0,54, 2026-12-24)."""
    lire = _en_notant_les_muettes(lu.lire_identite, decision.muettes)
    retenues, ecartees = _departager_homonymes(lignes, track, lire)
    connus = {track.spotify_id, *(e.spotify_id for e in track.spotify_id_entries or ())}
    if any(
        x.get("spotify_id") in decision.muettes - connus
        and not lien_tranche(x, track, lu.decisions)
        for x in lignes
    ):
        result["abstentions"].append(track.title)
        logger.warning(
            f"⚠️ « {track.title} » : une ligne Kworb en litige n'a pas pu être identifiée "
            "(page Spotify muette) — compteur laissé tel quel ce run"
        )
        return
    # Une ligne dont le lien est tranché à la main reste à la fiche
    # (Kanye « Marvin & Chardonnay (10th Anniversary) », confirmée le
    # 2026-10-12, écartée à chaque run jusqu'au 2026-10-31).
    retenues += [ligne for ligne in ecartees if lien_tranche(ligne, track, lu.decisions)]
    ecartees = [ligne for ligne in ecartees if not lien_tranche(ligne, track, lu.decisions)]
    for ligne in ecartees:
        _ecarter_ligne(ligne, track, decision, result)
        result["matched"] -= 1
        logger.warning(
            f"⚠️ Ligne Kworb '{ligne['title']}' ({ligne['streams']:,}) écartée : autre "
            f"enregistrement que « {track.title} » (durée)"
        )
    somme = sommer_editions(retenues)
    if _autre_parution_seule(track, retenues, somme["streams"], lu, decision):
        decision.refusees.add(track.id)
        logger.info(
            f"Kworb ne suit qu'une autre parution de « {track.title} » "
            f"({somme['streams']:,}) ; son ID {track.spotify_id} est lu sur Spotify"
        )
        return
    decision.compteurs[track.id] = {"streams": somme["streams"], "daily": somme["daily"]}
    if len(retenues) > 1 or somme["ecartees"]:
        result["multi_lignes"].append(
            (track.title, len(retenues), len(somme["retenues"]), somme["streams"])
        )
        logger.info(
            f"🎛️ '{track.title}': {len(retenues)} lignes Kworb, "
            f"{len(somme['retenues'])} comptées → {somme['streams']:,}"
        )


def _decider_comptage(lu: Lecture, result: dict) -> Decision:
    """TEMPS 2 : le sort de chaque ligne, puis le compteur de chaque fiche."""
    decision = Decision()
    _signaler_ids_en_double(lu.index, result)
    # Un morceau peut avoir PLUSIEURS lignes Kworb (éditions, uploads séparés).
    lignes: dict[int, list[dict]] = {}
    for entry in lu.entries:
        _decider_ligne(entry, lu, lignes, decision, result)
    for track_id, siennes in _rendre_aux_autres_fiches(lignes, lu, decision).items():
        _decider_compteur(lu.index.by_id[track_id], siennes, lu, decision, result)
    return decision


def observations_a_retirer(lu: Lecture, decision: Decision, lus_kworb: dict[int, int]) -> list[int]:
    """PUR. Les fiches à qui ce run a REFUSÉ d'attribuer : leur observation Kworb part.

    L'arbitrage des streams est une priorité pure : une observation Kworb que
    plus aucun run n'écrit garde la colonne indéfiniment. Mesuré le 2026-09-23 :
    Kanye « Runaway » à 35 M (une ligne d'avant la règle des IDs partagés)
    contre 1,26 Md lus sur Spotify, Freeze « INTRO » à 3,5 M contre 23 M.

    Seul le REFUS explicite est retenu — ID porté par deux fiches de l'artiste,
    ou doublon évident non choisi : ce run SAIT que ce chiffre ne peut pas être
    attribué à cette fiche. « Non réécrit » ne suffit PAS : mesuré, la plupart
    des 102 observations non réécrites sont justes et à leur place, c'est l'ID
    qui a été posé sur une AUTRE fiche (« Wolves » → « Wolves (BOOTS
    Reference) ») — purger là viderait la bonne fiche pour garder la mauvaise.

    Même règle pour l'observation d'un run ANTÉRIEUR (`lus_kworb`) qu'aucune
    ligne n'a réécrite : si l'ID propre de la fiche n'est pas sur la page et que
    Spotify le lit à plus du double, ce chiffre était celui d'un autre upload
    (« Day 'N' Nite », 9 M restés maîtres contre 66 M lus).
    """
    index = lu.index
    refusees = {t.id for ts in index.ids_partages.values() for t in ts}
    refusees |= {t.id for ts in index.doublons.values() for t in ts}
    refusees |= decision.refusees
    refusees |= {
        t.id
        for t in index.by_id.values()
        if t.id not in decision.compteurs
        and t.id in lus_kworb
        and autre_upload_que_la_fiche(t, "", lus_kworb[t.id], lu.ids_page, lu.lus_web)
    }
    return sorted(refusees - set(decision.compteurs))


def _compter_sans_fiche(lu: Lecture, decision: Decision, result: dict) -> None:
    """Le bilan des lignes sans fiche, une fois connu le sort des renditions ;
    celles qu'aucune fiche reliée n'explique vont au panneau."""
    for titre, streams, rendition in decision.sans_fiche:
        if rendition is None or not rendition.ecrite:
            result["unmatched"] += 1
            result["unmatched_titles"].append(titre)
            result["unmatched_details"].append((titre, streams))
    result["unmatched_details"].sort(key=lambda x: x[1], reverse=True)

    ecartees = {titre for titre, _, _ in result["lignes_ecartees"]}
    by_id = lu.index.by_id
    reliees = [(by_id[tid], c["streams"]) for tid, c in decision.compteurs.items()]
    # Une fiche que Kworb ne liste que sous sa bande originale (« Venom ») n'a de
    # compteur que celui des pages Spotify.
    reliees += [
        (by_id[tid], vus)
        for tid, vus in lu.lus_web.items()
        if tid in by_id and tid not in decision.compteurs
    ]
    for titre, streams in result["unmatched_details"]:
        meme = compteur_d_une_fiche_reliee(titre, streams, reliees)
        if meme is not None:
            logger.info(
                f"Ligne Kworb « {titre} » : même compteur que « {meme.title} » "
                "(autre parution du même enregistrement)"
            )
        elif titre not in ecartees:
            _a_trancher(
                result,
                "kworb_non_relie",
                None,
                f"sur Kworb ({streams:,} streams), introuvable en base".replace(",", " "),
                {"titre_kworb": titre},
                streams,
                morceau=titre,
            )


def _editions_des_albums(entries, tracks) -> list[dict]:
    """PUR. `[{title, ids, fiches}]`, un par disque : `fiches`, celles rangées sur lui.

    Les lignes d'album de Kworb ne servent qu'à nommer le disque et à collecter
    les IDs de ses éditions.

    ⚠️ Leurs STREAMS ne sont volontairement PAS sommés (corrigé le 2026-09-05).
    Kworb liste une ligne par édition, mais ses compteurs sont ceux de Spotify,
    qui sont CUMULÉS PAR ENREGISTREMENT : une réédition ne repart pas de zéro.
    Les deux lignes d'un album réédité comptent donc les mêmes titres, et les
    additionner les compte deux fois. Mesuré sur « Bitume Caviar (vol.1) » : la
    ligne de l'édition originale (46 379 590) est INTÉGRALEMENT constituée des 11
    titres que la réédition reprend, et la somme des deux lignes donnait
    99 206 484 pour un total réel de 50 342 979.
    """
    # Albums connus en base : titre normalisé → morceaux dessus.
    fiches: dict[str, set[int]] = defaultdict(set)
    for track in tracks:
        if track.album:
            fiches[_normalize_title(track.album)].add(track.id)

    editions = defaultdict(lambda: {"title": None, "ids": [], "fiches": set()})
    for entry in entries:
        brut = _normalize_title(entry["title"])
        # Une ligne « … (Bonus) » est une ÉDITION d'un album connu, pas un
        # autre disque : sans ce rattachement elle partait dans son propre
        # groupe, était écartée faute de morceaux en base, et son IDENTIFIANT
        # d'édition se perdait — le scrape Spotify ne pouvait alors plus la
        # totaliser (constaté sur « DOM PERIGNON CRYING (Bonus) », dont
        # l'album ressortait ~10 % sous son vrai total).
        cle = base_album_key(brut, fiches) or brut
        disque = editions[cle]
        if disque["title"] is None or brut == cle:
            disque["title"] = entry["title"]
        if entry.get("spotify_id"):
            disque["ids"].append(entry["spotify_id"])
    for cle, disque in editions.items():
        disque["fiches"] = set(fiches.get(cle, ()))
    return list(editions.values())


def _total_du_disque(fiches, compteurs: dict[int, dict]) -> dict:
    """PUR. `{streams, daily}` : chaque enregistrement du disque compte UNE fois,
    quel que soit le nombre d'éditions qui le portent (deux fiches au compteur égal
    à l'unité sont le même : `compteurs_sans_doublon`)."""
    pistes = [compteurs[tid] for tid in sorted(fiches) if tid in compteurs]
    return {
        "streams": sum(compteurs_sans_doublon([p["streams"] or 0 for p in pistes])),
        "daily": somme_connue(p["daily"] for p in pistes),
    }


def _decider_albums(
    entries, tracks, compteurs: dict[int, dict], projet_de, pistes_du_projet, result
) -> list[dict]:
    """TEMPS 2 des albums : un total par PROJET, celui de ses PISTES. La colonne
    `album` d'une fiche ne nomme qu'un de ses disques : deux interludes restés seuls
    sur *Cosmopolitanie* en faisaient le total, 702 363 pour ~170 M (M3 de la revue
    du 2026-12-25). Deux titres d'album d'un même projet (« Stamina, » / « Stamina,
    memento ») réunissent leurs fiches ; écrits l'un après l'autre, le dernier
    effaçait l'autre (2026-11-25). `projet_de(titre, ids)` : lecteur du projet d'un
    album ; `pistes_du_projet(projet)` : `{fiche: {streams, daily}}` de ses disques,
    aux compteurs en colonne."""
    albums: list[dict] = []
    par_projet: dict[int, dict] = {}
    for disque in _editions_des_albums(entries, tracks):
        n_tracks = len(disque["fiches"])
        if n_tracks < 2:
            # Simple apparition (ex. XX5 de Dinos avec 1 feat) — les streams
            # du morceau sont déjà comptés au niveau track. Les projets
            # communs (Bitume Caviar…) ont ≥2 morceaux en base → gardés.
            result["albums_excluded"].append(disque["title"])
            logger.info(
                f"⏭️ Album écarté (apparition, {n_tracks} morceau en base): '{disque['title']}'"
            )
            continue
        projet = projet_de(disque["title"], ",".join(disque["ids"]) or None)
        vu = par_projet.get(projet) if projet is not None else None
        if vu is None:
            disque["projet"] = projet
            albums.append(disque)
            if projet is not None:
                par_projet[projet] = disque
            continue
        vu["fiches"] |= disque["fiches"]
        vu["ids"] += [i for i in disque["ids"] if i not in vu["ids"]]

    chiffres = []
    for disque in albums:
        pistes = pistes_du_projet(disque["projet"]) if disque["projet"] is not None else {}
        disque |= _total_du_disque(disque["fiches"] | set(pistes), {**compteurs, **pistes})
        if disque["streams"]:
            chiffres.append(disque)
        else:
            # Aucun morceau de cet album n'a de compteur : écrire 0 effacerait un
            # total valide par une valeur qui n'en est pas une.
            logger.info(f"⏭️ Album sans morceau chiffré, total inchangé : '{disque['title']}'")
    return chiffres


# ── Écrire ────────────────────────────────────────────────────────────────────


def _ecrire_totaux(data_manager, artist, page: dict) -> None:
    """Les totaux de l'artiste (tableau récapitulatif de la page)."""
    summary = page.get("summary") or {}
    streams_sum = summary.get("streams") or {}
    daily_sum = summary.get("daily") or {}
    if not streams_sum.get("total"):
        return
    data_manager.update_artist_kworb_totals(
        artist.id,
        total=streams_sum.get("total"),
        daily=daily_sum.get("total"),
        lead=streams_sum.get("as_lead"),
        feat=streams_sum.get("as_feature"),
        kworb_date=page["last_updated"],
    )
    logger.info(
        f"📊 Totaux Kworb: {streams_sum.get('total'):,} streams "
        f"({daily_sum.get('total') or 0:,}/jour)"
    )


def _ecrire_rendition(data_manager, rendition: Rendition, kworb_date, result: dict) -> None:
    parent, entry, fiche = rendition.parent, rendition.entry, rendition.fiche
    rendition.ecrite = data_manager.record_variant_streams(
        parent.id,
        entry.get("spotify_id"),
        entry["streams"],
        entry["daily_streams"],
        kworb_date,
        label=entry["title"],
        variant_track_id=fiche.id if fiche is not None else None,
    )
    if rendition.ecrite and fiche is None:
        result["renditions_rattachees"].append((entry["title"], parent.title, entry["streams"]))
        logger.info(
            f"🎚️ Rendition ({rendition.via}) : Kworb '{entry['title']}' → « {parent.title} » "
            f"({entry['streams']:,} streams, hors total)"
        )


def _ecrire_comptage(data_manager, lu: Lecture, decision: Decision, result: dict) -> None:
    """TEMPS 3 : renditions et relectures dans l'ordre des lignes, puis le
    compteur de chaque fiche."""
    for ecriture in decision.au_fil:
        if isinstance(ecriture, Rendition):
            _ecrire_rendition(data_manager, ecriture, lu.kworb_date, result)
        else:
            data_manager.record_spotify_streams(
                ecriture.track_id, ecriture.compteur, "spotify_web", updated_at=ecriture.lu_le
            )
    # Kworb déclare ce qu'il a vu ; c'est le repository qui ARBITRE la valeur
    # de la colonne à partir de toutes les observations du morceau. Cet
    # updater n'a donc pas à savoir s'il est maître — et l'ordre des sources
    # n'a aucun effet sur le résultat.
    for track_id, compteur in decision.compteurs.items():
        data_manager.record_spotify_streams(
            track_id,
            compteur["streams"],
            "kworb",
            updated_at=lu.kworb_date,
            daily_streams=compteur["daily"],
        )


def _oublier_observations(data_manager, index: Index, fiches: list[int], result: dict) -> None:
    """Retire l'observation Kworb des fiches de `observations_a_retirer`."""
    for track_id in fiches:
        if data_manager.forget_spotify_streams_observation(track_id, "kworb"):
            titre = index.by_id[track_id].title
            result["observations_retirees"].append(titre)
            logger.info(
                f"🧹 Observation Kworb retirée de « {titre} » : ID non attribuable "
                "(partagé ou doublon) — la colonne est ré-arbitrée"
            )


def _ecrire_albums(data_manager, artist, albums: list[dict], vus_le, result: dict) -> None:
    """TEMPS 3 des albums."""
    for album in albums:
        ok = data_manager.upsert_album(
            artist.id,
            album["title"],
            album["streams"],
            album["daily"],
            spotify_album_ids=",".join(album["ids"]) or None,
            updated_at=vus_le,
        )
        if ok:
            result["albums_updated"] += 1
            if len(album["ids"]) > 1:
                logger.info(
                    f"💿 '{album['title']}': {len(album['ids'])} éditions, comptées une "
                    f"seule fois → {album['streams']:,} streams"
                )


# ── Le comptage ───────────────────────────────────────────────────────────────


def _compter_les_morceaux(
    artist, data_manager, page: dict, lire_identite, relire_compteur, result: dict
) -> tuple[Lecture, Decision]:
    """Lire, décider, écrire les morceaux de la page."""
    lu = _lire_pour_compter(artist, data_manager, page, lire_identite, relire_compteur)
    decision = _decider_comptage(lu, result)

    _ecrire_totaux(data_manager, artist, page)
    _ecrire_comptage(data_manager, lu, decision, result)

    # Lu APRÈS les écritures : elles réunissent les lignes sœurs, une fiche peut
    # avoir reçu à l'instant l'observation Kworb de sa jumelle.
    lus_kworb = data_manager.get_stream_observation_values("kworb")
    fiches = observations_a_retirer(lu, decision, lus_kworb)
    _oublier_observations(data_manager, lu.index, fiches, result)

    _compter_sans_fiche(lu, decision, result)
    logger.info(
        f"Songs Kworb: {result['matched']} matchés "
        f"({result['matched_by_id']} par ID, {result['matched_by_title']} par titre), "
        f"{result['unmatched']} non matchés"
    )
    if result["unmatched_titles"]:
        logger.warning(f"Titres non matchés: {result['unmatched_titles']}")
    return lu, decision


def _compter_les_albums(
    artist, data_manager, page: dict | None, lu: Lecture, decision: Decision, result: dict
) -> None:
    """Lire, décider, écrire les albums : le total de leurs morceaux."""

    def projet_de(titre, ids):
        return data_manager.projet_d_album(artist.id, titre, ids)

    if page and page["entries"]:
        albums = _decider_albums(
            page["entries"],
            lu.index.tracks,
            decision.compteurs,
            projet_de,
            data_manager.compteurs_du_projet,
            result,
        )
        vus_le = page["last_updated"] or lu.kworb_date
        _ecrire_albums(data_manager, artist, albums, vus_le, result)
    logger.info(
        f"Albums Kworb: {result['albums_updated']} mis à jour, "
        f"{len(result['albums_excluded'])} écartés (apparitions)"
    )


def update_kworb_streams(
    artist, data_manager, scraper=None, lire_identite=None, relire_compteur=None
) -> dict:
    """Scrape kworb.net et met à jour les streams des morceaux et albums de l'artiste.

    Args:
        artist: objet Artist avec au moins `id`, `name`, `spotify_id`
        data_manager: instance de DataManager
        scraper: KworbScraper injecté (StreamsProvider) ; créé en interne si None
        lire_identite: lecteur d'identité Spotify (embed) injectable ; par défaut
            `lire_identite_http` — sert aux homonymes et aux remix.
        relire_compteur: lecteur du compteur actuel d'un ID (None : hors ligne)

    Returns:
        dict résumé (`_bilan_vide` en donne tous les champs)
    """
    result = _bilan_vide()
    spotify_artist_id: str | None = getattr(artist, "spotify_id", None)
    if not spotify_artist_id:
        # L'identité d'artiste appartient à l'étape Identité (② 2026-09-28) : le
        # comptage ne la vote plus, il la CONSOMME.
        logger.error(
            f"❌ Pas d'ID Spotify pour '{artist.name}' — lancer l'étape Identité. Abandon."
        )
        result["error"] = "ID Spotify d'artiste manquant (étape Identité)"
        result["sans_identite"] = True
        return result

    logger.info(f"🎵 Mise à jour Kworb pour '{artist.name}' (spotify_id={spotify_artist_id})")
    if scraper is None:
        scraper = KworbScraper()

    page, spotify_artist_id = _scrape_validated(
        scraper, artist, data_manager, spotify_artist_id, revoter=False
    )
    if not page:
        if scraper.absente:
            result["absent_de_kworb"] = True
        else:
            logger.error("❌ Impossible d'obtenir une page Kworb validée. Aucune écriture.")
            result["error"] = "page Kworb illisible ou d'un autre artiste"
        return result
    result["artist_name"] = page["artist_name"]
    kworb_date = page["last_updated"]
    result["kworb_updated"] = kworb_date.strftime("%Y-%m-%d") if kworb_date else None

    lu, decision = _compter_les_morceaux(
        artist, data_manager, page, lire_identite, relire_compteur, result
    )
    page_albums = scraper.scrape_albums(spotify_artist_id)
    _compter_les_albums(artist, data_manager, page_albums, lu, decision, result)
    return result


# ── CLI standalone ────────────────────────────────────────────────────────────

if __name__ == "__main__":
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    import argparse

    parser = argparse.ArgumentParser(description="Met à jour les streams Kworb pour un artiste")
    parser.add_argument("artist_name", help="Nom exact de l'artiste dans la DB")
    parser.add_argument(
        "--spotify-id",
        help="ID Spotify artiste (optionnel, sinon récupéré automatiquement)",
    )
    args = parser.parse_args()

    from src.utils.logger import configurer_journaux

    configurer_journaux(console="tout")

    from src.utils.data_manager import DataManager

    dm = DataManager()
    artist = dm.get_artist_by_name(args.artist_name)

    if not artist:
        print(f"❌ Artiste '{args.artist_name}' non trouvé en base de données.")
        sys.exit(1)

    if args.spotify_id:
        artist.spotify_id = args.spotify_id

    summary = update_kworb_streams(artist, dm)
    print("\n── Résumé ──────────────────────────────────")
    print(f"Artiste (page Kworb) : {summary['artist_name']}  (maj {summary['kworb_updated']})")
    print(
        f"Morceaux matchés    : {summary['matched']} "
        f"({summary['matched_by_id']} par ID, {summary['matched_by_title']} par titre)"
    )
    print(f"Morceaux non matchés: {summary['unmatched']}")
    print(
        f"Albums mis à jour   : {summary['albums_updated']} "
        f"(+{len(summary['albums_excluded'])} apparitions écartées)"
    )
    if summary["unmatched_titles"]:
        print(f"Titres non matchés  : {summary['unmatched_titles']}")
