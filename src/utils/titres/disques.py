"""Deux noms de disque désignent-ils le même ? Tomes, parties, éditions, graphies."""

from __future__ import annotations

import re
from functools import lru_cache

from src.utils.title_matching import normalize_title
from src.utils.titres.generiques import _sans_liaison
from src.utils.titres.parties import memes_parties

_GROUPE_DE_DISQUE = re.compile(r"\s*(?:[\(\[][^\)\]]*[\)\]]|\s[-–]\s.*$)")


_DISQUE_DOUBLE = re.compile(
    r"^(?P<a>.*?\S)\s*(?P<tome_a>\d+(?:\.\d+)?)\s+\+\s+(?P<tome_b>\d+(?:\.\d+)?)$"
)


def _tomes_du_disque_double(nom: str) -> tuple[str, ...]:
    """PUR. Les deux tomes d'une édition double NUMÉROTÉE (« The Documentary 2 +
    2.5 (Collector's Edition) » → « The Documentary 2 », « The Documentary 2.5 ») ;
    rien d'autre : « Red Hot + Cool » n'est pas un disque double."""
    m = _DISQUE_DOUBLE.match(_GROUPE_DE_DISQUE.sub("", nom).strip())
    if not m:
        return ()
    return (f"{m['a']} {m['tome_a']}", f"{m['a']} {m['tome_b']}")


def meme_disque(a: str | None, b: str | None) -> bool:
    """PUR. Deux noms de disque désignent-ils le même album, éditions comprises ?
    Le juge UNIQUE du « titre générique sur son disque » (2026-10-30) : les
    gates avaient chacun le leur — Deezer l'égalité des clés (« OCHO » ≠
    « OCHO (Deluxe) »), YouTube et YTM `meme_album` (pas « Paradisiaque /
    Mc Solaar »), Spotify et GetSongBPM un socle sans groupes ni segment
    « - … » inclus par mots entiers dans l'autre (pas « 444Nuits (Version
    rouge) » / « 444 Nuits »). Ici l'un OU l'autre. Pas de garde du numéro
    de partie : « Chambre 140 (Part. 3) » (32 pistes) est l'édition qui
    CUMULE les parts 1 et 2, Deezer y place à bon droit l'« Interlude *
    (Part. 1) » (mesuré le 2026-10-30). À la liaison près (« Savoir & vivre
    ensemble » / « Savoir et Vivre Ensemble ») ; une édition DOUBLE contient ses
    deux tomes (« The Documentary 2 + 2.5 », `_tomes_du_disque_double`, 2026-11-06).
    Faux si l'un manque."""
    from src.utils.title_matching import either_contains_as_words, meme_album

    if not a or not b:
        return False
    if meme_album(a, b):
        return True
    # « Vol. 2 », « Volume 2 », « Vol.2 » et « 2 » numérotent le même tome :
    # 11 doublons d'édition legacy / Deezer (« Kushtape Volume 2 » / « Kushtape,
    # Vol. 2 », « ASADACHI TAPE Vol. 3 » / « ASADACHI TAPE 3 ») restaient deux
    # disques (2026-11-20) ; deux NUMÉROS différents restent deux disques.
    va, vb = _volume_nu(a), _volume_nu(b)
    if (va, vb) != (a, b) and meme_disque(va, vb):
        return True
    if any(meme_disque(t, b) for t in _tomes_du_disque_double(a)) or any(
        meme_disque(a, t) for t in _tomes_du_disque_double(b)
    ):
        return True
    nus = [normalize_title(_GROUPE_DE_DISQUE.sub("", x)) for x in (a, b)]
    if not nus[0]:
        return False
    if nus[0] == nus[1] or (
        # Un nom réduit à sa liaison (« E.T. » → « et ») n'est le nom de rien.
        (cle := _sans_liaison(nus[0]))
        and cle == _sans_liaison(nus[1])
    ):
        return True
    return either_contains_as_words(nus[0], nus[1])


#: Un nombre DÉTACHÉ du mot qui le précède fait partie du NOM du disque (« The
#: Marshall Mathers LP 2 » = « … LP2 ») — sauf après un mot de partie ou de
#: volume, où il numérote la suite (« Or Noir Part 2 », « Untold Story Vol 2 »).
_NOMBRE_DU_NOM = re.compile(
    r"\b(?!(?:part|pt|partie|vol|volume|tome|chapitre|chapter|saison|season|episode)\b)"
    r"([^\W\d_]{2,}) (?=\d+\b)",
    re.IGNORECASE,
)


#: « 1st », « 2nd », « 3rd », « 4th » ; « CD1 », « CD 2 », « Disc 2 » (un numéro
#: de disque nu, jamais « Disc 39 » isolé d'un nom : il faut un mot avant),
#: en FIN de nom : « Stankonia (25th Anniversary) » reste une mention d'édition.
_ORDINAL_DE_PARTIE = re.compile(
    r"(?:\b(\d+)(?:st|nd|rd|th)|(?<=\w )(?:cd|disc|disque)\s*(\d+))(?=\s*(?:$|[-–:(\[]))",
    re.IGNORECASE,
)


def memes_parties_de_disque(a: str | None, b: str | None) -> bool:
    """PUR. Deux titres de DISQUE désignent-ils la même partie (ou aucune) ?
    `memes_parties` lu sur des noms d'album, où un nombre détaché peut
    appartenir au nom (« LP 2 » / « LP2 » : 8 paires d'éditions de *The Marshall
    Mathers LP 2* tenues pour des suites, simulé le 2026-11-20). Sert à séparer
    une SUITE qui reprend les précédentes (« Chambre 140 (Part. 3) »,
    « HHHH² ») d'une réédition (décision utilisateur 2026-11-20)."""
    a, b = a or "", b or ""
    # Un ordinal anglais ou un numéro de disque est un numéro de PARTIE
    # (« Loopin the 1st » ≠ « Loopin the 3rd », « … CD1 » ≠ « … CD2 »,
    # décision utilisateur 2026-12-08).
    a, b = (
        _ORDINAL_DE_PARTIE.sub(lambda m: f" part {m.group(1) or m.group(2)} ", x) for x in (a, b)
    )
    # Deux lectures d'un nombre détaché, la même pour les deux titres :
    # (1) il fait partie du NOM (« LP 2 » = « LP2 »), un « Vol. N » reste un
    #     tome ; (2) c'est le numéro du TOME que Deezer écrit sans « Vol. »
    #     (« ASADACHI TAPE 3 » = « ASADACHI TAPE Vol. 3 »). Même partie si l'une
    #     des deux lectures les accorde ; deux numéros différents, jamais.
    nom = [_NOMBRE_DU_NOM.sub(r"\1", _MARQUEUR_DE_VOLUME.sub(" part ", x)) for x in (a, b)]
    tome = [_volume_nu(x) for x in (a, b)]
    return memes_parties(*nom) or memes_parties(*tome)


def meme_disque_edition(a: str | None, b: str | None) -> bool:
    """PUR. Deux noms désignent-ils le même disque À UN MARQUEUR D'ÉDITION PRÈS
    (« Temps mort » / « Temps mort (Réédition) », « Kushtape, Vol. 2 » /
    « Kushtape Volume 2 ») et la même partie ? Plus strict que `meme_disque`,
    qui accepte un nom CONTENU dans l'autre : c'est le juge qui RÉUNIT deux
    éditions en un projet sans l'humain. Décision utilisateur 2026-11-20 :
    « dans le doute je préfère séparer qu'assembler » — un tome contenu dans
    son double album (« Vertu, vol. 3 » / « Vice & Vertu Vol.3 »), une partie
    d'un tome (« … 2 (Partie 2) » / « …, Vol. 2 ») restent séparés et vont au
    panneau « même projet ? »."""
    from src.utils.title_matching import meme_album

    if not a or not b or not memes_parties_de_disque(a, b):
        return False
    if meme_album(a, b) or meme_album(_volume_nu(a), _volume_nu(b)):
        return True
    ca, cb = _coeur_de_disque(a), _coeur_de_disque(b)
    return bool(ca) and ca == cb


#: Mots sans poids dans un nom de disque : liaisons et articles (« Vice et
#: vertu » / « Vice & vertu », « Le pont de la reine » / « Pont de la reine »).
_MOTS_VIDES_DU_NOM = frozenset(["et", "and", "le", "la", "les", "l", "the", "a", "an", "un", "une"])


#: Suffixes d'ordinal, séparés du nombre par le découpage (« 20 eme », « 10 th »).
_ORDINAUX = frozenset(["st", "nd", "rd", "th", "e", "eme", "er"])


def _mot_d_edition(mot: str) -> bool:
    return mot in _MOTS_D_EDITION or mot in _ORDINAUX or mot.isdigit()


@lru_cache(maxsize=1 << 14)
def _coeur_de_disque(titre: str) -> str:
    """Le CŒUR d'un nom de disque : sans ses groupes d'édition, sans « Vol. »,
    sans une fin faite de mots d'édition (« Infinite EP », « Sol Invictus
    Version 2002 », « Inglourious Bastardz CD1 » — jamais un numéro seul :
    « Summer Crack 2 » garde son 2), sans liaisons ni articles, lettres et
    chiffres collés (« Shady XV » = « SHADYXV », « Take ’Em » = « Take'Em »).
    Deux cœurs égaux : la même graphie d'un même disque ; un mot de titre en
    plus (« Vice & Vertu » / « Vertu », « (Partie 2) », « Refill ») : non."""
    mots = re.findall(r"[a-z]+|\d+", normalize_title(_volume_nu(_sans_groupes_d_edition(titre))))
    fin = len(mots)
    while fin > 0 and _mot_d_edition(mots[fin - 1]):
        fin -= 1
    if fin > 0 and any(m in _MOTS_D_EDITION for m in mots[fin:]):
        mots = mots[:fin]
    return "".join(m for m in mots if m not in _MOTS_VIDES_DU_NOM)


#: Mots d'un groupe d'ÉDITION de disque (« (Expanded Edition) », « (10th
#: Anniversary) », « [Deluxe] », « - Int'l Version ») : liste FERMÉE, comparée
#: après `normalize_title`. Un groupe qui contient un autre mot (« Refill »,
#: « Boost », « les inachevés ») n'est pas une édition sûre : panneau.
_MOTS_D_EDITION = frozenset(
    [
        "deluxe",
        "luxe",
        "de",
        "edition",
        "version",
        "bonus",
        "track",
        "tracks",
        "expanded",
        "anniversary",
        "anniversaire",
        "remaster",
        "remastered",
        "remasterise",
        "remasterisee",
        "reissue",
        "reedition",
        "collector",
        "collectors",
        "special",
        "speciale",
        "limited",
        "platinum",
        "gold",
        "explicit",
        "clean",
        "intl",
        "int",
        "l",
        "international",
        "digital",
        "ans",
        "years",
        "the",
        "super",
        "ultimate",
        "complete",
        "integrale",
        "tour",
        # Graphies de plateforme (Apple, iTunes, support) — 2026-11-20.
        "ep",
        "single",
        "itunes",
        "edited",
        "extended",
        "preluxe",
        "re",
        "us",
        "u",
        "s",
        "release",
        "cd",
        "disc",
    ]
)


_GROUPE_D_EDITION = re.compile(r"\s*(?:[\(\[]([^\)\]]*)[\)\]]|\s[-–]\s(.*)$)")


def _sans_groupes_d_edition(titre: str) -> str:
    """Le nom du disque sans ses groupes d'édition (parenthèses, crochets ou
    « - … » final faits des seuls `_MOTS_D_EDITION` et de nombres)."""

    def retirer(m: re.Match) -> str:
        # Lettres et chiffres séparés : `normalize_title` colle l'espace avant
        # un chiffre (« Édition 20ème » → « edition20eme »).
        mots = re.findall(r"[a-z]+|\d+", normalize_title(m.group(1) or m.group(2) or ""))
        sur = all(_mot_d_edition(w) for w in mots)
        return "" if mots and sur else m.group(0)

    return _GROUPE_D_EDITION.sub(retirer, titre)


#: Marqueur de tome d'un nom de DISQUE : « Vol. 2 », « Volume 2 », « Vol.2 ».
_MARQUEUR_DE_VOLUME = re.compile(r"[,\s]*\b(?:volume|vol)\b\.?\s*(?=\d)", re.IGNORECASE)


def _volume_nu(titre: str) -> str:
    """« Kushtape, Vol. 2 » → « Kushtape 2 » : le numéro du tome sans son
    marqueur, la forme qu'écrit Deezer (« ASADACHI TAPE 3 »)."""
    return _MARQUEUR_DE_VOLUME.sub(" ", titre)


#: Chiffres romains d'un numéro de partie ou de tome écrits en mot (« Or Noir
#: Part II », « Immortel II ») ; « I » seul est un pronom, jamais lu.
_ROMAINS_DU_NOM = {"ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7"}


#: Mots qui ne font qu'annoncer un numéro (« Or Noir Part 3 » = « Or Noir 3 »).
_ANNONCE_DE_NUMERO = frozenset(["part", "pt", "partie", "vol", "volume", "tome"])


#: Élisions détachées par l'apostrophe (« d'or », « n'est », « l'début »).
_ELISIONS = frozenset(["d", "n", "j", "s", "qu", "c", "m", "t"])


#: Lettres masquées d'un nom (« Double F**k », « Ballon d'## ») : une par lettre.
_LETTRES_MASQUEES = re.compile(r"[*#]+")


_LETTRE_MASQUEE = "\x00"


def _mots_graphiques_du_nom(titre: str) -> list[str]:
    """Les mots du cœur d'un nom de disque à la GRAPHIE près : apostrophes et élisions
    détachées (« l'début » = « le début »), chiffres romains d'un numéro en
    chiffres, annonce du numéro retirée (« Part 3 » = « 3 »), lettre triplée
    réduite à deux (« Niuuum » = « Niuum »), une lettre masquée gardée comme
    joker (une par caractère : « F**k » vaut « Fuck », pas « Fk »)."""
    t = _sans_groupes_d_edition(titre)
    t = re.sub(r"[’'`´]", " ", t)
    t = _LETTRES_MASQUEES.sub(lambda m: f" zjk{'x' * len(m.group(0))}zq ", t)
    mots = re.findall(r"[a-z]+|\d+", normalize_title(t))
    out = []
    for m in mots:
        if j := re.fullmatch(r"zjk(x+)zq", m):
            out.append(_LETTRE_MASQUEE * len(j.group(1)))
            continue
        m = _ROMAINS_DU_NOM.get(m, m)
        if m in _MOTS_VIDES_DU_NOM or m in _ELISIONS:
            continue
        out.append(m)
    # Retire l'annonce d'un numéro (le mot qui précède un nombre).
    out = [
        m
        for k, m in enumerate(out)
        if not (m in _ANNONCE_DE_NUMERO and k + 1 < len(out) and out[k + 1].isdigit())
    ]
    fin = len(out)
    while fin > 0 and _mot_d_edition(out[fin - 1]) and not out[fin - 1].isdigit():
        fin -= 1
    # Trois lettres ou plus réduites à deux : « Niuuum » = « Niuum », mais
    # « Too Good » ≠ « To God ».
    return [re.sub(r"([a-z])\1{2,}", r"\1\1", m) for m in out[:fin]]


def _accord_graphique(a: str, b: str) -> bool:
    if _LETTRE_MASQUEE in a and _LETTRE_MASQUEE in b:
        return False
    if _LETTRE_MASQUEE in b:
        a, b = b, a
    if _LETTRE_MASQUEE not in a:
        return a == b
    motif = "".join("[a-z0-9]" if c == _LETTRE_MASQUEE else re.escape(c) for c in a)
    return bool(re.fullmatch(motif, b))


def meme_disque_a_la_graphie_pres(a: str | None, b: str | None) -> bool:
    """PUR. Deux noms désignent-ils le même disque, à une GRAPHIE près que ni
    `meme_disque` ni `meme_disque_edition` ne lisent : « Or Noir Part II » /
    « Or Noir Part 2 (Deluxe) », « Or Noir 3 » / « Or Noir Part 3 », « Double
    Fuck » / « Double F**k », « Ce n’est que le début » / « Ce n'est que
    l'début », « Johnny Niuuum » / « Johnny Niuum » (décision utilisateur
    2026-11-24 : ces cas-là n'ont pas à aller au panneau « même projet ? »).
    Jamais deux parties différentes ; un nom de moins de trois lettres n'est
    comparé à rien ; un masque qui n'a pas le nombre de lettres du mot
    (« Hôtel sans ***** » / « Hôtel sans étoile ») ne vaut rien."""
    if not a or not b or not memes_parties_de_disque(a, b):
        return False
    ma, mb = _mots_graphiques_du_nom(a), _mots_graphiques_du_nom(b)
    ca, cb = "".join(ma), "".join(mb)
    if len(ca.replace(_LETTRE_MASQUEE, "")) < 3 or len(cb.replace(_LETTRE_MASQUEE, "")) < 3:
        return False
    if _accord_graphique(ca, cb):
        return True
    # Accords de nombre, mot à mot (« Des lendemains sans nuage » / « … sans
    # nuages », Senamo ; décision utilisateur 2026-12-08), comme les titres.
    return (
        _LETTRE_MASQUEE not in ca + cb
        and len(ma) == len(mb)
        and all(x == y or _accord_de_nombre(x, y) for x, y in zip(ma, mb, strict=True))
    )


def _accord_de_nombre(a: str, b: str) -> bool:
    """Le même mot au singulier et au pluriel (« Espoir » / « Espoirs »)."""
    court, long_ = sorted((a, b), key=len)
    return len(court) >= 3 and long_ == court + long_[-1] and long_[-1] in "sx"
