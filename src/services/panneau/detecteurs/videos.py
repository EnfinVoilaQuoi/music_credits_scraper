"""Vidéos d'UNE fiche : recherche périmée ou démentie, chaîne d'un autre, coupe de
catalogue, trop longue, morte, étrangère ; vues anormales.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

from src.services.panneau.detecteurs.doublons import _PARENTHESE
from src.services.panneau.detecteurs.videos_partagees import (
    _chaine_de,
    _nombre_de_pages,
    _page,
    _proprietaires_des_videos,
)
from src.services.panneau.modele import DECISION, INFORMATION
from src.utils.duree_youtube import CLIP, segment_de_dj_mix, trop_courte_pour_les_paroles
from src.utils.seuils_durees import AUTRE_VERSION_S, MEME_ENREGISTREMENT_S
from src.utils.sources_par_id import TEMOINS_HORS_VIDEO
from src.utils.title_matching import contains_as_words
from src.utils.version_descriptors import meme_version_publiee, porte_une_version
from src.utils.video_nommee import (
    _DUREES_DE_VIDEO,
    _DUREES_HORS_JUGE,
    _place_de_l_artiste,
    video_nomme,
)
from src.utils.vote_durees import famille

#: Vues YouTube au-delà desquelles un écart avec Spotify devient suspect, et
#: rapport qui le rend anormal (Booba « Cruella » : 5,5 M contre 316 k).
VUES_YTM_MIN = 500_000


RAPPORT_YTM_SPOTIFY = 10


def raison_du_refus_de_recherche(track, recherche: dict) -> str:
    """Pourquoi le score refuse ce que la recherche a vu : « artiste » (aucun
    artiste du résultat n'est un artiste de la fiche — « Outro » de Dimeh
    Todo sur celui de Di-Meh), « version » (un remixeur étranger à la fiche —
    « In Common (Kaskade Remix) » sur le remix avec Travis), sinon « titre »
    (ressemblance, titre générique sans disque, partie) : l'humain."""
    from src.utils.title_matching import noms_de_meme_graphie
    from src.utils.version_heritage import remixeur_etranger
    from src.youtube.youtube_searcher import formes_publiees, invites_nommes

    titre = recherche.get("titre") or ""
    connus = [
        n
        for n in (
            track.artist.name if track.artist else None,
            track.primary_artist_name,
            *track.featured_artists_list,
        )
        if n and n.strip()
    ]
    vus = [*(recherche.get("artistes") or []), *invites_nommes(titre)]
    if vus and not any(noms_de_meme_graphie(v, c) for v in vus for c in connus):
        return "artiste"
    if any(remixeur_etranger(track.title, forme, connus) for forme in formes_publiees(titre)):
        return "version"
    return "titre"


#: Les refus que les données MONTRENT : une règle retire le lien.
RAISONS_MONTREES = ("artiste", "version")


def recherche_perimee(track, _ctx=None):
    """Une vidéo posée par la RECHERCHE que le score courant refuse : ses vues
    ne comptent déjà plus (`vues_comptees`, décision 2026-10-20) ; reste à
    retirer le lien, ou à le valider (✔️ : il passe en `manual`). Ce qui était
    une famille de l'audit (2026-10-29) : le panneau le tranche. UN cas par
    fiche, une raison montrée d'abord."""
    from src.utils.vues_comptees import recherche_valide

    refusees = [
        (raison_du_refus_de_recherche(track, v.recherche), v)
        for v in track.videos or []
        if v.source == "search_auto"
        and v.recherche
        and not recherche_valide(track, v.recherche, v.duration)
    ]
    if not refusees:
        return None
    raison, v = min(refusees, key=lambda rv: (rv[0] not in RAISONS_MONTREES, -(rv[1].views or 0)))
    vus = ", ".join(v.recherche.get("artistes") or []) or "?"
    return (
        f"la recherche a vu « {v.recherche.get('titre')} » ({vus}) : le score le refuse "
        f"({raison}), ses vues ne comptent pas",
        {
            "video_id": v.video_id,
            "track_ids": [track.id],
            "raison": raison,
            "impact": v.views or 0,
        },
    )


#: Écart au-delà duquel une durée dément la vidéo : celui des actions
#: DESTRUCTIVES (`politiques_revue.ECART_VERSION_S`) — « Banlieue » de 113 et
#: la vidéo de Rim'K (membre du groupe), 9 s d'écart, restent à l'humain.
_ECART_LIEN_ETRANGER_S = AUTRE_VERSION_S


def video_d_une_autre_chaine(track, ctx=None):
    """Une vidéo que la fiche porte SEULE, dont la chaîne (e63, « X - Topic » ou
    officielle déclarée) nomme un artiste ÉTRANGER à la fiche (ni son
    principal, ni un invité, ni l'artiste de la ligne) ET dont la durée (e62)
    contredit, de plus de `_ECART_LIEN_ETRANGER_S`, TOUTES les durées de la fiche
    — au moins un catalogue lu par ID parmi elles, aucune source hors vidéo
    d'accord : le morceau d'un autre (« Viser la victoire » d'Admiral T portait
    « Promis à la victoire » de Kery James). La chaîne seule ne prouve rien :
    groupe, label, artiste en tête de la parution (320 vidéos sur 409 à la
    durée des catalogues, mesuré le 2026-10-29) ; sans durée à comparer, ou
    une durée d'accord (« Welcome To The World », Discogs 185 s = la vidéo
    de Kevin Rudolf 184 s, l'ID Spotify à 254 s peut être le faux), rien."""
    if not track.videos:
        return None
    proprietaires = _proprietaires_des_videos(ctx) if ctx is not None else {}
    observees = track.durations_observees or {}
    catalogues = [int(d) for s in TEMOINS_HORS_VIDEO if (d := observees.get(s))]
    hors_video = [
        int(d) for s, d in observees.items() if d and s not in _DUREES_DE_VIDEO and s != "legacy"
    ]
    if not catalogues:
        return None
    for v in track.videos:
        if not v.duration or not v.channel:
            continue
        if len({_page(t) for t in proprietaires.get(v.video_id, [track])}) > 1:
            continue  # partagée : `video_partagee` la juge
        chaine = _chaine_de([track], v.video_id)
        if chaine is None or _place_de_l_artiste(track, chaine[1]) != "étranger":
            continue
        if any(abs(d - v.duration) <= _ECART_LIEN_ETRANGER_S for d in hors_video):
            continue
        return (
            f"vidéo de « {chaine[0]} » ({v.duration} s) : ni l'artiste ni la durée de la "
            f"fiche ({', '.join(f'{d} s' for d in sorted(set(catalogues)))})",
            {
                "video_id": v.video_id,
                "track_ids": [track.id],
                "chaine": chaine[0],
                "duree_video": v.duration,
                "impact": v.views or 0,
            },
        )
    return None


def recherche_dementie(track, ctx=None):
    """Une vidéo posée par la RECHERCHE, que la fiche porte seule, dont le titre
    VU n'est pas celui de la fiche (titre contenu, mot en plus : « Final
    Disconnect » de Seven sur « Disconnect ») ET dont la durée (e62) est
    démentie de plus de `_ECART_LIEN_ETRANGER_S` par au moins deux catalogues
    lus par ID, d'accord entre eux à `MEME_ENREGISTREMENT_S` : un autre morceau, dont la
    durée prenait la colonne et les vues comptaient (2026-11-01 : simulé sur la
    base, 6 vidéos sur 59 titres non équivalents, toutes un autre morceau ou
    une autre partie — « I Want Your Love » sur « I Want You », l'« Article 2 »
    sur l'« Article 3 »). Le gate Spotify et SongBPM exigent déjà une durée
    pour un titre contenu (2026-10-15, `cccebc7`) ; la recherche YouTube non."""
    from src.utils.version_descriptors import titres_equivalents

    if not track.videos:
        return None
    observees = track.durations_observees or {}
    temoins = {s: int(d) for s in TEMOINS_HORS_VIDEO if (d := observees.get(s))}
    catalogues = sorted(temoins.values())
    # ReccoBeats relaie Spotify : une seule voix (S5).
    if len({famille(s) for s in temoins}) < 2 or (
        catalogues[-1] - catalogues[0] > MEME_ENREGISTREMENT_S
    ):
        return None
    proprietaires = _proprietaires_des_videos(ctx) if ctx is not None else {}
    for v in sorted(track.videos, key=lambda x: -(x.views or 0)):
        if v.source != "search_auto" or not v.recherche or not v.duration:
            continue
        vu = v.recherche.get("titre") or ""
        if titres_equivalents(track.title, vu):
            continue
        if len({_page(t) for t in proprietaires.get(v.video_id, [track])}) > 1:
            continue  # partagée : `video_partagee` la juge
        if any(abs(d - v.duration) <= _ECART_LIEN_ETRANGER_S for d in catalogues):
            continue
        return (
            f"la recherche a posé « {vu} » ({v.duration} s) : ni le titre ni la durée "
            f"des catalogues ({', '.join(f'{d} s' for d in sorted(set(catalogues)))})",
            {
                "video_id": v.video_id,
                "track_ids": [track.id],
                "titre_vu": vu,
                "duree_video": v.duration,
                "impact": v.views or 0,
            },
        )
    return None


#: Une vidéo Genius qui ne NOMME pas le morceau et dure plus de 3 fois sa
#: durée n'est pas le morceau : concert, émission, compilation. Mesuré sur la
#: copie du 2026-10-30 (7 877 vidéos `genius_media` à durée connue) : les
#: vidéos muettes d'une seule page au-delà de 3,8 × sont toutes de cette sorte
#: (Tiny Desk entier 6,1 ×, « 1 son en 1H » de Booska-P 4,3 ×, « Freshmen
#: Adjustment Mixtape Tracks 1-5 » 3,9 ×, set de Rolling Loud 3,8 ×), puis
#: rien jusqu'à 1,8 × (« I Luv The Hood », le morceau lui-même, que le titre
#: nomme mal) : 3 est au milieu de l'écart.
RATIO_VIDEO_MUETTE = 3


#: Une vidéo qui NOMME le morceau peut être un clip long : court métrage, film
#: (« WTP » de Teyana Taylor 3,1 ×, « Runaway (Full-length Film) » 3,8 ×,
#: « Neverland (Short Film) » 2,4 ×). Au-delà de 4 ×, titre et durée se
#: contredisent (version longue, original samplé — « Sinnerman » de Nina
#: Simone sur le morceau d'une soul mix) : l'humain.
RATIO_VIDEO_NOMMEE = 4


#: Garde-fous de `coupe_de_catalogue` : le débit des paroles sur la vidéo doit
#: être celui d'un morceau (We Back, So Wrong, Poison Bananas : 2,9 à 3 mots/s),
#: pas d'un film ni d'une émission ; la vidéo ne dépasse pas 15 min.
DEBIT_VIDEO_COMPLETE = (1.5, 5.0)


VIDEO_COMPLETE_MAX_S = 900


MOTS_MIN_COUPE = 100


def coupe_de_catalogue(track, ctx=None):
    """Tous les catalogues servent une COUPE : les paroles Genius ne tiennent
    pas dans la durée (plus de 8 mots/s), et la vidéo de la page, elle, est le
    morceau entier (D12 « We Back » : Deezer et YTM 48 s pour 727 mots, vidéo de
    251 s ; Young Buck « So Wrong » : 72 s, vidéo de 261 s). Décision utilisateur
    2026-11-04 : le catalogue passe en édition, la durée est celle de la vidéo.

    Exception à « un clip ne donne jamais sa durée » : elle ne joue qu'au-delà
    de 8 mots/s, et seulement si TOUS les garde-fous passent — une seule vidéo
    de la page, qui nomme le morceau, dans sa version, aucune mention de clip,
    portée par cette seule page, interprète principal nommé au titre ou à la
    chaîne, débit de morceau, moins de 15 min. Simulée sur toute la base : 3 cas
    (dont « Poison Bananas », un ID d'un autre retiré à part) ; entre 5 et 8
    mots/s, elle n'agit pas, même quand les garde-fous passeraient."""
    paroles = track.lyrics.text
    mots = len((paroles or "").split())
    if not track.duration or mots < MOTS_MIN_COUPE:
        return None
    if not trop_courte_pour_les_paroles(track.duration, paroles):
        return None
    if segment_de_dj_mix(track.title, track.album):
        return None
    from src.utils.corrections_fiches import segment_de_mixtape

    if segment_de_mixtape(track):
        return None
    media = [v for v in track.videos or [] if v.source == "genius_media" and v.duration]
    if len(media) != 1:
        return None
    v = media[0]
    if v.duration > VIDEO_COMPLETE_MAX_S:
        return None
    if not DEBIT_VIDEO_COMPLETE[0] <= mots / v.duration <= DEBIT_VIDEO_COMPLETE[1]:
        return None
    if CLIP.search(v.title or "") or not video_nomme(track, v):
        return None
    if not meme_version_publiee(track.title, v.title):
        return None
    if porte_une_version(v.title) and not porte_une_version(track.title):
        return None
    proprietaires = _proprietaires_des_videos(ctx) if ctx is not None else {}
    if _nombre_de_pages(proprietaires, v.video_id) > 1:
        return None
    principal = track.primary_artist_name or (track.artist.name if track.artist else None)
    if not principal or not (
        contains_as_words(principal, v.title) or contains_as_words(principal, v.channel or "")
    ):
        return None
    return (
        f"coupe de catalogue : {track.duration} s pour {mots} mots, "
        f"vidéo de la page « {v.title} » {v.duration} s",
        {
            "video_id": v.video_id,
            "duree_video": v.duration,
            "duree_catalogue": track.duration,
            "empreinte": v.video_id,
        },
    )


def video_trop_longue(track, ctx=None):
    """Une vidéo posée par la page Genius (`genius_media`), qu'aucune autre
    page ne porte, BIEN plus longue que le morceau : plus de
    `RATIO_VIDEO_MUETTE` fois la plus longue de ses durées indépendantes
    (catalogues, SongBPM, Discogs, hit YTM — ni vidéo, ni legacy) quand son
    titre ne nomme pas le morceau — le concert, l'émission, la compilation où
    il passe (« BlackBird » de Planète Rap, 58 min, sur « LEGO » de B.B.
    Jacques) : `retirer`, une règle retire le lien. Plus de
    `RATIO_VIDEO_NOMMEE` fois quand le titre le nomme : titre et durée se
    contredisent, l'humain. La vidéo d'un disque ENTIER (comptée à l'album,
    `contenants.video_de_disque`), une page qui en CONTIENT d'autres (medley,
    album entier), une vidéo portée par plusieurs pages (`video_partagee`) ou
    une fiche sans durée indépendante : rien. Un CLIP qui nomme le morceau
    (court métrage, film) non plus : il ne donne jamais sa durée, ses vues
    comptent (BEN plg « Quitter la fête (Court métrage) », 2026-10-31)."""
    from src.utils.contenants import est_contenant, video_de_disque

    if not track.videos or est_contenant(track):
        return None
    durees = []
    for source, d in (track.durations_observees or {}).items():
        if d and source not in _DUREES_HORS_JUGE:
            try:
                durees.append(int(float(d)))
            except (TypeError, ValueError):
                continue
    reference = max(durees, default=0)
    if reference <= 0:
        return None
    proprietaires = _proprietaires_des_videos(ctx) if ctx is not None else {}
    for v in sorted(track.videos, key=lambda x: -(x.views or 0)):
        if v.source != "genius_media" or not v.duration:
            continue
        if len({_page(t) for t in proprietaires.get(v.video_id, [track])}) > 1:
            continue  # partagée : `video_partagee` la juge
        if video_de_disque(v.title, track.album):
            continue
        nommee = video_nomme(track, v)
        if nommee and CLIP.search(v.title or ""):
            continue  # un clip qui le nomme ne donne pas sa durée : rien à juger
        ratio = v.duration / reference
        if ratio <= (RATIO_VIDEO_NOMMEE if nommee else RATIO_VIDEO_MUETTE):
            continue
        fois = f"{ratio:.1f}".replace(".", ",")
        if nommee:
            motif = (
                f"vidéo « {v.title} » ({v.duration} s) : {fois} fois la durée du morceau "
                f"({reference} s), mais elle le nomme — version longue, film, autre enregistrement ?"
            )
        else:
            motif = (
                f"vidéo « {v.title} » ({v.duration} s) : {fois} fois la durée du morceau "
                f"({reference} s), et elle ne le nomme pas — concert, émission ou compilation"
            )
        return (
            motif,
            {
                "video_id": v.video_id,
                "track_ids": [track.id],
                "duree_video": v.duration,
                "duree_fiche": reference,
                "retirer": not nommee,
                "impact": v.views or 0,
            },
        )
    return None


#: Interrupteur de la règle des liens morts, décidée par l'utilisateur le
#: 2026-11-06. Baissé, aucun cas n'en sort ; le relevé des vues pose quand même
#: ses constats, qui ne sont que des faits.
VIDEOS_MORTES_BRANCHEES = True


def video_morte(track, ctx=None):
    """Le lien `youtube_url` d'une vidéo que YouTube a RÉPONDU ne pas avoir
    (`videos_mortes`, constat daté du relevé des vues) : supprimée ou privée.
    Mesuré le 2026-11-06 : 1 126 vidéos sur 1 232 liens sans ligne `track_videos`,
    aucun lot sans réponse. Une vidéo aux VUES relevées autrefois reste, comptée au
    total : elle part pour mille raisons (droits, label), aucune n'annule ses vues
    (décision utilisateur 2026-12-22). Une ligne sans vue ne compte rien : son lien
    part (74 épargnés jusque-là par leur seule ligne)."""
    from src.utils.youtube_utils import extract_video_id

    if ctx is None:
        return None
    vid = extract_video_id(track.youtube_url)
    if not vid or vid not in ctx.videos_mortes.get(track.id, ()):
        return None
    if any(v.video_id == vid and v.views for v in track.videos or []):
        return None
    return (
        f"lien {vid} : YouTube répond qu'il n'a plus cette vidéo",
        {"video_id": vid, "track_ids": [track.id], "impact": 0},
    )


def video_etrangere(track, ctx=None):
    """Une vidéo rattachée dont le titre ne nomme pas le morceau : peut-être
    celle d'un autre (Kanye « Heartless - Recorded At RAK Studios » → vidéo de
    Dermot Kennedy, 918 k vues, comptées dans les streams YouTube). Une vidéo
    PORTÉE PAR PLUSIEURS FICHES se juge une fois, au niveau de l'artiste
    (`video_partagee`) — un « album entier » faisait un cas par titre. La vidéo
    du disque ENTIER (« FULL EP ») n'en est pas un : reconnue, comptée à
    l'album (`contenants.video_de_disque`, 2026-10-29). Un lien confirmé à la main
    (`manual`, le ✔️ de la fiche) ne se conteste plus : « VIE » de Damso, dont la
    vidéo s'appelle « 🖖🏾 », revenait à chaque run (2026-12-27)."""
    from src.utils.contenants import video_de_disque

    proprietaires = _proprietaires_des_videos(ctx) if ctx is not None else {}
    suspectes = [
        v
        for v in track.videos or []
        if v.title
        and v.source != "manual"
        and _nombre_de_pages(proprietaires, v.video_id) < 2
        and not video_nomme(track, v)
        and not video_de_disque(v.title, track.album)
    ]
    if not suspectes:
        return None
    v = max(suspectes, key=lambda x: x.views or 0)
    return (
        f"vidéo « {v.title} » ({v.video_id}) ne nomme pas le morceau",
        {"video_id": v.video_id, "titre": v.title, "impact": v.views or 0},
    )


def nature_video_etrangere(track, preuves, _ctx) -> str:
    """Un lien posé par la page Genius qui ne nomme pas le morceau ne compte
    déjà pas ses vues (`vues_comptees`, décision utilisateur 2026-10-10) : le
    cas n'est qu'une information. Venue d'une autre provenance (notre
    recherche, la page d'album YTM), la vidéo COMPTE : à trancher."""
    v = next((x for x in track.videos or [] if x.video_id == preuves.get("video_id")), None)
    return INFORMATION if v is not None and v.source == "genius_media" else DECISION


def _publication_du_principal(track, v) -> bool:
    """La vidéo que la page désigne (`genius_media`) est celle de l'interprète
    principal de la page, et l'ID Spotify ne dit pas le contraire (décision
    utilisateur 2026-11-04 : on vérifie le titre d'où viennent les vues). Avec
    un descripteur de version, l'interprète est nommé DANS le descripteur
    (« Eminem - Ass Like That (Termik Remix) », page de Termik) ; sans, dans le
    titre ou la chaîne (« Intro », 50 Cent - Topic : 7 s, que Spotify ne compte
    pas sous 30 s)."""
    principal = track.primary_artist_name or (track.artist.name if track.artist else None)
    if v.source != "genius_media" or not principal:
        return False
    if track.spotify_page_title and not video_nomme(
        track, SimpleNamespace(title=track.spotify_page_title.split(" • ")[0], source=v.source)
    ):
        return False
    if porte_une_version(v.title):
        return any(contains_as_words(principal, p) for p in _PARENTHESE.findall(v.title))
    return contains_as_words(principal, v.title) or contains_as_words(principal, v.channel or "")


def _vues_expliquees(track, ctx) -> bool:
    """Chaque vidéo qui compte des vues est-elle LA publication du morceau ?
    Elle le nomme, aucune autre fiche ne la porte, et elle est dans sa version
    — ou c'est la reprise que la page décrit (« FourfiveSeconds » de Nicole
    Cross : Kanye y est l'auteur, la vidéo « … (Nicole Cross Official Cover
    Video) » est bien la sienne). Le rapport YouTube / Spotify seul ne prouve
    rien : un clip d'un autre où l'artiste est invité, un titre d'avant le
    streaming font ×10 à juste titre (22 des 24 cas du 2026-10-27, contrôlés
    vidéo par vidéo). Sans vidéo, les vues viennent des compteurs du run : rien
    ne les explique."""
    proprietaires = _proprietaires_des_videos(ctx) if ctx is not None else {}
    avec_vues = [v for v in track.videos or [] if v.views]
    if not avec_vues:
        return False
    for v in avec_vues:
        if not v.title or _nombre_de_pages(proprietaires, v.video_id) > 1:
            return False
        if not video_nomme(track, v):
            return False
        if meme_version_publiee(track.title, v.title) or _publication_du_principal(track, v):
            continue
        interprete = track.primary_artist_name
        reprise = re.search(r"(?i)\bcover\b", v.title) and not re.search(
            r"(?i)\bcover\b", track.title or ""
        )
        if not (reprise and interprete and contains_as_words(interprete, v.title)):
            return False
    return True


def vues_youtube_anormales(track, ctx=None):
    """Vues YouTube dix fois au-dessus des streams Spotify : une vidéo d'un
    autre morceau, ou d'un autre artiste, gonfle peut-être le total."""
    sp, yt = track.streams.spotify_streams or 0, track.streams.ytm_streams or 0
    if sp and yt > VUES_YTM_MIN and yt > RAPPORT_YTM_SPOTIFY * sp:
        if _vues_expliquees(track, ctx):
            return None
        return (
            f"{yt:,} vues YouTube pour {sp:,} streams Spotify (×{yt // sp})".replace(",", " "),
            {"ytm": yt, "spotify": sp, "empreinte": ""},
        )
    return None
