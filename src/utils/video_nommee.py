"""Le juge « cette vidéo nomme-t-elle ce morceau ? » (`video_nomme`) et ses aides.

Lu par le panneau (`services.revue`), l'audit, les vues comptées et la mise à
jour YouTube Music. Son code fait partie de l'empreinte du portier
« recherche_youtube » (`services.regles`)."""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

from src.utils.seuils_durees import MEME_FICHIER_S
from src.utils.title_matching import contains_as_words, developper_ligatures, normalize_name
from src.utils.version_descriptors import porte_une_version, socle_du_titre, titre_generique
from src.utils.version_heritage import famille_de

#: Recouvrement flou minimal entre le titre d'une fiche et celui d'une vidéo.
SIMILARITE_VIDEO = 0.8


def _mots(texte: str | None) -> str:
    t = developper_ligatures(texte or "")
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().casefold()
    return " ".join(re.sub(r"[\W_]+", " ", t).split())


#: Sessions et émissions (décision utilisateur 2026-09-28 : une catégorie « live »
#: qui regroupe versions live, Grünt, COLORS, OKLM, Skyrock). COLORS est lu par le
#: vocabulaire des versions (famille live) ; « OKLM » ou « Planète rap » seuls
#: sont aussi des TITRES (Booba), d'où le contexte exigé.
_SESSION_RE = re.compile(r"gr[uü]nt|#\s*plan[eè]te\s*rap", re.IGNORECASE)

_EMISSION_RE = re.compile(r"plan[eè]te\s*rap|skyrock|oklm", re.IGNORECASE)

_CONTEXTE_RE = re.compile(r"freestyle|session|live|radio|couvre[\s-]*feu", re.IGNORECASE)


def session_live(track) -> bool:
    """Version live, session (COLORS) ou freestyle d'émission (Grünt, Planète Rap,
    Skyrock, OKLM) : leurs LRC se jugent à part — un freestyle collectif de vingt
    minutes n'a au mieux qu'un couplet synchronisé quelque part."""
    titre = track.title or ""
    if famille_de(titre) == "performance" or _SESSION_RE.search(titre):
        return True
    return bool(_EMISSION_RE.search(titre) and _CONTEXTE_RE.search(titre))


def _video_couvre(socle: str, titre_video: str) -> bool:
    if not socle:
        return True
    if set(socle.split()) <= set(titre_video.split()):
        return True
    if socle.replace(" ", "") in titre_video.replace(" ", ""):
        return True  # « N°10 » / « N° 10 »
    mots_socle = socle.split()
    if len(mots_socle) >= 4 and "".join(m[0] for m in mots_socle) in titre_video.split():
        # Le SIGLE du titre (« LMLVSB » pour « La mort leur va si bien »),
        # mot entier, à partir de quatre mots (2026-09-28 : faux positifs relevés
        # en échantillon ; en deçà, deux ou trois lettres se trouvent partout).
        return True
    n = len(socle)
    fenetres = (titre_video[i : i + n] for i in range(max(1, len(titre_video) - n + 1)))
    return max((SequenceMatcher(None, socle, f).ratio() for f in fenetres), default=0) >= (
        SIMILARITE_VIDEO
    )


def _une_lettre_pres(a: str, b: str) -> bool:
    """Distance d'édition ≤ 1 (« vu » / « vue »), même initiale."""
    if a == b:
        return True
    if not a or not b or a[0] != b[0] or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b, strict=True)) == 1
    court, long_ = (a, b) if len(a) < len(b) else (b, a)
    return any(long_[:i] + long_[i + 1 :] == court for i in range(len(long_)))


def _mots_a_une_lettre(socle: str, titre_video: str) -> bool:
    """Chaque mot du titre (≥ 3 mots) se retrouve dans la vidéo à une lettre
    près : « Vu D'Ici » / « Vue d'ici » (2026-09-28, faux positifs relevés)."""
    mots_socle, mots_video = socle.split(), titre_video.split()
    return len(mots_socle) >= 3 and all(
        any(_une_lettre_pres(m, v) for v in mots_video) for m in mots_socle
    )


_FREESTYLE_RE = re.compile(r"\bfreestyles?\b", re.IGNORECASE)


def _freestyle_d_emission(track, titre_video: str) -> bool:
    """Un freestyle (ou une session d'émission) n'a pas de « titre » que la
    vidéo reprendrait : « Gros freestyle de L'Entourage en live dans Planète
    Rap ! » est publié « L'Entourage - Freestyle [Part. 1] #PlanèteRap ». Une
    vidéo de freestyle ou de l'émission le couvre (2026-09-28)."""
    titre = track.title or ""
    if not (_FREESTYLE_RE.search(titre) or session_live(track)):
        return False
    return bool(_FREESTYLE_RE.search(titre_video) or _EMISSION_RE.search(titre_video))


_SESSION_NOMMEE_RE = re.compile(
    r"tiny\s*desk|colors|concert|show|tour|unplugged|storytellers|sessions?", re.IGNORECASE
)


def _titres_alternatifs(track) -> list[str]:
    """Le contenu d'une parenthèse qui n'est PAS un descripteur de version est
    un titre alternatif : « Bigger Than You (Do It Alone) », « Intro (Table
    d'écoute) ». Deux mots au moins (un mot seul se trouve partout)."""
    alternatifs = []
    for contenu in re.findall(r"[\(\[]([^)\]]+)[\)\]]", track.title or ""):
        mots_p = _mots(contenu)
        if (
            len(mots_p.split()) >= 2
            and not porte_une_version(f"x ({contenu})")
            # Un nom de SESSION n'est pas un titre : « Temptations (Tiny Desk
            # Home) » était couvert par le Tiny Desk de Ty Dolla $ign.
            and not _CONTEXTE_RE.search(contenu)
            and not _SESSION_NOMMEE_RE.search(contenu)
        ):
            alternatifs.append(mots_p)
    return alternatifs


#: Apostrophes typographiques : `_mots` les PERD (non ASCII) quand l'apostrophe
#: droite fait une coupure — « Qu’est-ce » donnait « quest », « Qu'est » « qu
#: est » (Shurik'n, 2026-10-31).
_APOSTROPHES = str.maketrans({"’": "'", "‘": "'", "ʼ": "'", "´": "'", "`": "'"})

_MOIS = {
    "janvier": "jan",
    "january": "jan",
    "fevrier": "feb",
    "february": "feb",
    "fev": "feb",
    "mars": "mar",
    "march": "mar",
    "avril": "apr",
    "april": "apr",
    "avr": "apr",
    "mai": "may",
    "juin": "jun",
    "june": "jun",
    "juillet": "jul",
    "july": "jul",
    "juil": "jul",
    "aout": "aug",
    "august": "aug",
    "septembre": "sep",
    "september": "sep",
    "sept": "sep",
    "octobre": "oct",
    "october": "oct",
    "novembre": "nov",
    "november": "nov",
    "decembre": "dec",
    "december": "dec",
}

#: Un MOIS ne s'abrège qu'après un jour (« 17 Octobre » / « 17-Oct ») : seul,
#: « Mars » ou « Mai » est un titre.
_DATE_RE = re.compile(r"\b(\d{1,2}) (" + "|".join(_MOIS) + r")\b")

_ORDINAUX = {
    "premier": "1e",
    "premiere": "1e",
    "deuxieme": "2e",
    "troisieme": "3e",
    "quatrieme": "4e",
    "cinquieme": "5e",
    "sixieme": "6e",
    "septieme": "7e",
    "huitieme": "8e",
    "neuvieme": "9e",
    "dixieme": "10e",
    "onzieme": "11e",
    "douzieme": "12e",
    "treizieme": "13e",
    "quatorzieme": "14e",
    "quinzieme": "15e",
    "seizieme": "16e",
    "dix septieme": "17e",
    "dix huitieme": "18e",
    "dix neuvieme": "19e",
    "vingtieme": "20e",
}

_ORDINAL_CHIFFRE_RE = re.compile(r"\b(\d{1,2})(?:e|eme|ieme|er|ere)\b")

_ORDINAL_MOT_RE = re.compile(r"\b(" + "|".join(_ORDINAUX) + r")\b")


def _mots_d_un_titre(texte: str | None) -> str:
    """`_mots` d'un titre comparé à une vidéo, sous une forme commune aux deux
    graphies : apostrophes typographiques, dates abrégées (« 11 Septembre » /
    « 11-Sep »), ordinaux en chiffres (« La Cinquième Saison » / « La 5ème
    saison ») — Médine, MC Solaar, Shurik'n (2026-10-31)."""
    t = _mots((texte or "").translate(_APOSTROPHES))
    t = _DATE_RE.sub(lambda m: f"{m.group(1)} {_MOIS[m.group(2)]}", t)
    t = _ORDINAL_CHIFFRE_RE.sub(r"\1e", t)
    return _ORDINAL_MOT_RE.sub(lambda m: _ORDINAUX[m.group(1)], t)


#: Nombres en lettres (« Cinq ans de répit » / « 5 Ans de répit », « Pilule six » /
#: « Pilule 6 »). Pas « un » ni « une », qui sont d'abord des articles.
_NOMBRES = {
    "deux": "2",
    "trois": "3",
    "quatre": "4",
    "cinq": "5",
    "six": "6",
    "sept": "7",
    "huit": "8",
    "neuf": "9",
    "dix": "10",
    "onze": "11",
    "douze": "12",
    "treize": "13",
    "quatorze": "14",
    "quinze": "15",
    "seize": "16",
    "vingt": "20",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "seven": "7",
    "eight": "8",
    "nine": "9",
    "ten": "10",
}

#: « Doomsday Pt. 2 » / « Doomsday 2 ». Pas « Volume 1 », le nom d'une série.
_PARTIE_RE = re.compile(r"\b(?:pt|part|partie) (?=\d)")


def _en_chiffres(mots: str) -> str:
    return _PARTIE_RE.sub("", " ".join(_NOMBRES.get(m, m) for m in mots.split()))


_TIRET_RE = re.compile(r"\s+[-–—]\s+")


def _cote_du_tiret(track, titre_video: str) -> bool:
    """« 19h26 - La mort du disque », « Sopico - John Doe ∅ 32 » : la vidéo reprend un côté
    du titre, en mots exacts et de deux mots au moins, ou n'est QUE ce côté (« III - Para »
    / « Para »). Ni le nom de l'artiste, ni une session, ni un côté que l'autre répète (la
    série : « Foot 2 Rue - Générique de la série “Foot 2 Rue” »). Mesuré le 2026-12-27 :
    toutes les vidéos rendues relues une à une."""
    cotes = _TIRET_RE.split(track.title or "")
    if len(cotes) < 2:
        return False
    artiste = getattr(track, "artist", None)
    noms = {
        _mots(n)
        for n in (artiste.name if artiste else None, getattr(track, "primary_artist_name", None))
        if n
    }
    for cote, autre in ((cotes[0], cotes[-1]), (cotes[-1], cotes[0])):
        mots = _mots_d_un_titre(cote)
        if (
            not mots
            or mots in noms
            or titre_generique(mots)
            or porte_une_version(f"x ({cote})")
            or _CONTEXTE_RE.search(cote)
            or _SESSION_NOMMEE_RE.search(cote)
            or contains_as_words(mots, _mots_d_un_titre(autre))
        ):
            continue
        if mots == titre_video or (len(mots.split()) >= 2 and contains_as_words(mots, titre_video)):
            return True
    return False


#: « Entre les lignes : prière » : chaque côté peut être le titre publié.
_DEUX_POINTS_RE = re.compile(r"\s*:\s+")


def _parties_deux_points(track) -> list[str]:
    """Les côtés d'un titre « A : B », sauf un descripteur de version."""
    morceaux = _DEUX_POINTS_RE.split(track.title or "")
    if len(morceaux) < 2:
        return []
    return [
        _mots(m)
        for m in morceaux
        if _mots(m) and not porte_une_version(f"x ({m})") and not _CONTEXTE_RE.search(m)
    ]


def _video_prouvee(track, v) -> bool:
    """Durée de la vidéo à 2 s d'une durée INDÉPENDANTE d'elle (ni tirée d'une
    vidéo, ni legacy : `duree_temoin` retomberait sur la colonne, qui peut venir
    d'elle), ET chaîne « X - Topic » d'un interprète de la fiche ou page d'album
    YTM. Les appelants sans durée ni chaîne n'ont pas cette preuve : rien."""
    duree = getattr(v, "duration", None)
    if not duree:
        return False
    independantes = []
    for source, d in (track.durations_observees or {}).items():
        if d and source not in _DUREES_HORS_JUGE:
            try:
                independantes.append(int(float(d)))
            except (TypeError, ValueError):
                continue
    if not any(abs(d - duree) <= MEME_FICHIER_S for d in independantes):
        return False
    if v.source == "ytm_album":
        return True
    chaine = getattr(v, "channel", None) or ""
    if not chaine.endswith(" - Topic"):
        return False
    return _place_de_l_artiste(track, chaine.removesuffix(" - Topic")) != "étranger"


def video_nomme(track, v) -> bool:
    """Le titre de la vidéo `v` nomme-t-il le morceau `track` ?"""
    socle = _mots_d_un_titre(socle_du_titre(track.title))
    # Une parenthèse qui n'est pas un descripteur fait partie du titre Genius
    # (« Pursuit of Happiness (Nightmare) » : le clip officiel ne la porte pas) —
    # sauf sur un titre générique, qu'elle seule distingue (« Intro (A2) »).
    # Le nom de SON disque que Genius ajoute à un générique (« Intro - Savoir
    # et Vivre Ensemble » sur *Savoir & vivre ensemble*, 2026-11-15) part aussi :
    # la vidéo Topic s'appelle « Intro », et le générique exige alors la preuve.
    # Des appelants passent une fiche réduite à son titre (audit `duree_youtube`,
    # désignation YTM) : sans disque, rien à retirer.
    from src.utils.version_descriptors import titre_sans_son_disque

    sans_disque = titre_sans_son_disque(track.title, getattr(track, "album", None))
    nu = _mots_d_un_titre(re.sub(r"\s*[\(\[][^)\]]*[\)\]]", "", sans_disque))
    titre = _mots_d_un_titre(v.title)
    if titre_generique(nu):
        # … mais la vidéo que la page Genius du morceau désigne elle-même, et
        # qui porte le mot générique (« Intro (0.9) » → « Intro », « Outro
        # (A2) » → « Booba - Outro (Son Officiel) »), est bien la sienne.
        if v.source == "genius_media" and set(nu.split()) <= set(titre.split()):
            return True
        # Ou que son disque désigne : chaîne Topic d'un interprète, ou page
        # d'album YTM, ET durée à 2 s d'un catalogue (« Intro (LAX) »).
        if set(nu.split()) <= set(titre.split()) and _video_prouvee(track, v):
            return True
        nu = socle
    variantes = [socle, *_parties_de_medley(track)]
    if _FREESTYLE_RE.search(track.title or ""):
        # « Rap contenders freestyle » est publié « Rap Contenders » : le mot
        # « freestyle » manque souvent à la vidéo, le reste la nomme.
        sans = _mots(_FREESTYLE_RE.sub(" ", socle_du_titre(track.title)))
        if sans:
            variantes.append(sans)
    # « A : B » : A nomme souvent la série (« 8 Mile: … », « DAYS BEFORE RODEO: … ») :
    # mesuré le 2026-11-06, le juge souple sur les deux côtés faisait compter 40 M
    # de vues de scènes de film et un concert de 54 min. Seul le DERNIER côté, de
    # deux mots au moins et en mots exacts, suffit ; un autre exige la preuve.
    nommes = [p for p in _parties_deux_points(track) if set(p.split()) <= set(titre.split())]
    if nommes:
        dernier = _mots(_DEUX_POINTS_RE.split(track.title or "")[-1])
        if (dernier in nommes and len(dernier.split()) >= 2) or _video_prouvee(track, v):
            return True
    return (
        any(_video_couvre(x, titre) or _mots_a_une_lettre(x, titre) for x in variantes)
        or _video_couvre(nu, titre)
        or any(_video_couvre(alt, titre) for alt in _titres_alternatifs(track))
        or _freestyle_d_emission(track, v.title)
        or contains_as_words(_en_chiffres(socle), _en_chiffres(titre))
        or _cote_du_tiret(track, titre)
    )


def _parties_de_medley(track) -> list[str]:
    """« Solitaire / Leçon de vie » : la vidéo d'un medley en nomme une partie."""
    parties = [_mots(p) for p in (track.title or "").split("/")]
    return [p for p in parties if p] if len(parties) > 1 else []


#: Sources de durée de la fiche tirées d'une VIDÉO : elles ne jugent pas une
#: vidéo (l'une d'elles peut venir de celle-ci).
_DUREES_DE_VIDEO = frozenset({"youtube_video", "youtube_officiel"})

#: Durées de la fiche qui ne jugent pas une vidéo : celles tirées des vidéos
#: (l'une peut venir d'elle) et `legacy` (contredit, ne soutient pas).
_DUREES_HORS_JUGE = _DUREES_DE_VIDEO | {"youtube", "legacy"}


def _place_de_l_artiste(t, artiste: str) -> str:
    """Où `artiste` (celui d'une chaîne) se tient sur la fiche `t` :
    « principal », « lié » (invité, ou artiste de la ligne), ou « étranger »."""
    cible = normalize_name(artiste)
    if not cible:
        return "lié"  # un nom qui ne se compare pas ne prouve rien

    def nomme(nom: str | None) -> bool:
        n = normalize_name(nom or "")
        return bool(n) and (contains_as_words(n, cible) or contains_as_words(cible, n))

    if nomme(t.primary_artist_name or (t.artist.name if t.artist else "")):
        return "principal"
    # Sur la REPRISE d'un tiers (`secondary_role` « Cover »), l'artiste de la
    # ligne est l'auteur de l'original, pas un interprète : sa chaîne ne lie
    # pas la vidéo à la reprise (« Ghost Town » de Justice Der, ligne de
    # Kanye, portait l'audio « Kanye West - Topic » de l'original).
    ligne = t.artist.name if t.artist and t.secondary_role != "Cover" else ""
    if nomme(ligne) or any(nomme(a) for a in t.featured_artists_list):
        return "lié"
    return "étranger"
