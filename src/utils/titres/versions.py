"""Deux versions sont-elles la même ? Familles de rendition, prises nommées,
qualificatifs qui s'excluent."""

from __future__ import annotations

import re

from src.utils.title_matching import normalize_title, strip_featuring
from src.utils.titres.lecture import Kind, Variant, _tokens, parse_variant
from src.utils.titres.parties import _PARTIE_DU_MORCEAU
from src.utils.titres.vocabulaire import (
    _GROUPE,
    _MOTS_NEUTRES,
    _NUMERO_DE_VERSION,
    _REMASTERS,
    RENDITION_WORDS,
)

#: Familles de renditions : deux mots d'une même famille désignent la même prise.
#: LIVE et ACOUSTIQUE sont deux familles (2026-09-24). Elles n'en faisaient
#: qu'une (« performance ») sur la foi de l'audit du 2026-09-21, qui croyait que
#: Genius « (Live at AK Studios) » et Spotify « - Acoustic » désignaient la même
#: session d'A2H. Faux : la session AK Studios (2020) n'est pas sur Spotify, les
#: « - Acoustic » sont l'album REWORKS (2025) — les fiches AK Studios portaient
#: donc les IDs et les streams d'un autre enregistrement. Unplugged est rangé
#: avec l'acoustique (Spotify sert « Le cœur des filles - Unplugged »).
_FAMILLES_RENDITION = {
    "live": frozenset(
        {"live", "session", "sessions", "symphonic", "symphonique", "orchestral", "colors"}
    ),
    "acoustique": frozenset({"acoustic", "acoustique", "unplugged", "stripped", "piano"}),
    "solo": frozenset({"solo"}),
    "reprise": frozenset({"cover"}),
    # Le beat seul et la voix seule sont deux enregistrements DIFFÉRENTS
    # (2026-09-27 : ils partageaient une famille « sans voix », si bien qu'une
    # a cappella héritait du BPM et d'un constat « instrumental »).
    "instrumental": frozenset({"instrumental", "instrumentale"}),
    "a_cappella": frozenset({"cappella", "acapella"}),
    "demo": frozenset({"demo"}),
    # Chantée par un AUTRE pour l'artiste (« Kendrick Lamar Reference ») : autre
    # voix, souvent autre texte — une famille à elle (décision utilisateur
    # 2026-09-28 : elle n'hérite de rien).
    "reference": frozenset({"reference", "ref"}),
    "snippet": frozenset({"snippet"}),
    # Une autre prise, nommée ou numérotée (« Alternate », « [V3] » — les
    # numéros sont rattachés par `_mots_de_rendition`), ou une version
    # ANTÉRIEURE : « OG », « (Original) » des pages de fuites (« Go2DaMoon
    # (Original) », « Wolves (Original Version) »), « First Edition », « First
    # Pressing » (décision utilisateur 2026-09-28 : comme les démos).
    "alternate": frozenset(
        {"alternate", "alt", "og", "vN", "original", "firstedition", "firstpressing"}
    ),
    # « Version », « Edit », « Radio Edit », « Bonus Track », « Original » :
    # des éditions d'une même prise studio. Mesuré (2026-09-21) : mettre « demo »
    # ou « chopped » avec elles faisait de « Jesus Walks - Live Version » la
    # même prise que « Jesus Walks (Demo) ».
    "edition": frozenset({"radio", "edit", "edited", "version", "bonus", "extended", "mixed"}),
    "remaster": _REMASTERS,
    "vitesse": frozenset({"sped", "slowed"}),
    "chopped": frozenset({"chopped", "screwed", "crewed"}),
}


_VITESSES = frozenset({"sped", "slowed"})


def _mots_de_rendition(v: Variant) -> set[str]:
    mots = set()
    for t in _tokens(v.descriptor or ""):
        if t in RENDITION_WORDS:
            mots.add(t)
        elif _NUMERO_DE_VERSION.match(t):
            mots.add("vN")
    return mots


def _familles_de_rendition(v: Variant) -> set[str]:
    mots = _mots_de_rendition(v)
    return {nom for nom, membres in _FAMILLES_RENDITION.items() if mots & membres}


#: Ce qu'une « édition » nomme sans changer d'enregistrement : le SUPPORT ou
#: la sortie (« Bonus Track », « Physical Version », « CD Version », « Studio
#: Version » face au live, « Non-Album Version »).
_MOTS_DU_SUPPORT = frozenset(
    {
        "bonus",
        "track",
        "physical",
        "physique",
        "cd",
        "digital",
        "streaming",
        "album",
        "non",
        "explicit",
        "clean",
        "dirty",
        "censored",
        "uncensored",
        "main",
        "lp",
        "single",
        "studio",
        "deluxe",
    }
)


def titre_sans_support(titre: str | None) -> str:
    """PUR. Le titre sans une mention d'édition de SUPPORT seule (« Bonus
    Track », « Album Version », « Clean », « Explicit », « Single Version ») :
    le même enregistrement sur un autre support, pas une autre version. Une
    mention de MONTAGE (« Radio Edit », « Extended ») reste. Invités retirés.
    Sert la ressemblance de la recherche YouTube (2026-10-20 : Kanye « Love
    Lockdown » ← « Love Lockdown (Album Version) » tombait sous le seuil)."""
    v = parse_variant(strip_featuring(titre or ""))
    if (
        v.kind == Kind.NONE
        and v.edition
        and v.socle
        and set(_tokens(v.edition)) <= _MOTS_DU_SUPPORT | {"version"}
    ):
        return v.socle
    return strip_featuring(titre or "")


#: La même prise, autre MONTAGE : coupée, rallongée, celle du clip, mixée par
#: un DJ (« Edit », « Extended », « Version longue », « UnCut 9 Min », « Video
#: Version », « Version clip », « [Mixed] »).
_MOTS_DU_MONTAGE = frozenset(
    {
        "edit",
        "edited",
        "radio",
        "extended",
        "long",
        "longue",
        "full",
        "uncut",
        "min",
        "video",
        "visual",
        "clip",
        "mv",
        "music",
        "ig",
        "mixed",
        "outro",
        "uk",
        "u",
        "k",
    }
)


_MOTS_DE_LIAISON = frozenset({"version", "the", "a", "of", "and", "de", "la", "le", "du", "des"})


#: Une captation nommée par son événement (« Yeezus Tour Version », « Free
#: Larry Hoover Benefit Concert Version », « Grammy Version »).
_MOTS_DE_CAPTATION = frozenset(
    {"tour", "concert", "benefit", "festival", "grammy", "grammys", "bet", "awards"}
)


def _qualificatif(v: Variant) -> str:
    """Le qualificatif de version du descripteur : ses groupes entre
    parenthèses ou crochets qui portent un mot de version, s'il en a — un titre
    de VIDÉO « Kanye West - The New Workout Plan (Long Version) » a pour
    descripteur tout ce qui suit « - », titre compris."""
    d = v.descriptor or ""
    groupes = [g for g in _GROUPE.findall(d) if _mots_de_rendition_texte(g)]
    return " ".join(groupes) if groupes else d


def _mots_de_rendition_texte(texte: str) -> bool:
    return any(t in RENDITION_WORDS for t in _tokens(texte))


def _noms_d_edition(v: Variant) -> frozenset[str]:
    """Les mots qui NOMMENT une édition (« 2 Chainz », « Stem Player »)."""
    return frozenset(
        m for m in _tokens(_qualificatif(v)) if m not in _MOTS_DE_LIAISON and not m.isdigit()
    )


def nature_d_edition(v: Variant) -> str:
    """PUR. Ce que désigne VRAIMENT une rendition de la famille « edition »
    (règle revue le 2026-10-13, paquet 3 : « 2 Chainz Version », « UnCut 9 Min
    Version », « Promo CD Version », « Parking Lot (Mixed) » passaient pour le
    même enregistrement que l'original et en recevaient le LRC) :

    - ``edition`` : le même enregistrement, sur un autre support (« Bonus
      Track » — Booba « DKR », Isha « Dans la tête » —, « Physical Version ») ;
    - ``montage`` : la même prise, autre minutage (edit, extended, clip, mix DJ) ;
    - ``remix_named`` : l'edit d'un producteur (« Twinsmatic Edit ») ;
    - ``performance`` : une captation nommée par son événement ;
    - ``vitesse`` : « Nightcore Version » ;
    - ``alternate`` : tout autre nom — une personne (« 2 Chainz Version »), un
      numéro (« Version 2 »), une langue, un genre, un projet (« Stem Player »,
      « LP2 »), une date, ou rien d'autre que « Version ».

    « <Nom> Edit » remesuré le 2026-10-30 (CORRECTIFS « Edit signé par un
    tiers ») : 15 titres nommés en base. 11 sont l'edit d'un DJ ou d'un
    producteur — nom crédité sur la page Genius (Twinsmatic, Martin Jensen,
    Lucky Date, C-Salt, ISOxo, Ahmed 2.0 ; E-Smoove sur sa « Hard Mix Edit »)
    ou page d'un mix de DJ
    (Ravenscoon, DubVision, DJ DOUBLE CC, David Guetta) ; 3 n'en sont pas —
    « Summer Edit » (produit par l'artiste lui-même), « Restored Skate 3
    Edit » (le montage du jeu), « FV Edit V1 » (déjà `alternate`) ; 1 est
    indécis (« Freaky Girl Edit »). Aucun critère de TEXTE ne sépare
    « Summer » ou « Restored Skate 3 » de « Ravenscoon » ou « DubVision » :
    la règle reste « edit nommé = remix » (ne prive que de la production
    héritée), et les crédits hérités à tort sont partis (seuls des auteurs
    restent hérités, sur 2 fiches).
    """
    mots = _tokens(_qualificatif(v))
    noms = _noms_d_edition(v)
    if not noms and not any(m.isdigit() for m in mots):
        return "edition"  # « (Version) » seul ne nomme rien
    if noms and noms <= _MOTS_DU_SUPPORT:
        return "edition"
    if noms and noms <= _MOTS_DU_SUPPORT | _MOTS_DU_MONTAGE:
        return "montage"
    if "edit" in mots and "version" not in mots:
        return "remix_named"
    if _MOTS_DE_CAPTATION & noms or _LIEU.search(_qualificatif(v)):
        return "performance"
    if "nightcore" in noms:
        return "vitesse"
    return "alternate"


_ANNEE = re.compile(r"\b(?:19|20)\d\d\b")


_LIEU = re.compile(r"\b(?:at|au|aux|à|from|in|@)\s+\S", re.IGNORECASE)


_MIX_SEUL = re.compile(r"\bmix\b", re.IGNORECASE)


_REMIX = re.compile(r"\bremix\b", re.IGNORECASE)


_EXTENDED = re.compile(r"\bextended\b", re.IGNORECASE)


def _nombre_de_qualificatifs(descripteur: str) -> int:
    """Les segments « ; » d'un descripteur, hors numéro de PARTIE — jugé à
    part (`memes_parties`) : Diam's « La Boulette - Pt. 1; Live 2006 » (Spotify)
    est « - Pt. 1- Live 2006 » (Genius), un seul qualificatif (2026-10-13)."""
    return len(
        [
            s
            for s in descripteur.split(";")
            if s.strip() and not _PARTIE_DU_MORCEAU.fullmatch(s.strip())
        ]
    )


def _prises(v: Variant) -> set[str]:
    """Les familles de PRISE d'un descripteur (démo, live, instrumental…),
    hors mentions d'édition et de remaster. « Original Remix » est le remix
    lui-même : « original » n'y nomme pas une autre prise."""
    mots = _mots_de_rendition(v) - {"original"}
    familles = {nom for nom, membres in _FAMILLES_RENDITION.items() if mots & membres}
    return familles - {"edition", "remaster"}


#: Prises qu'un NOM distingue : qui la chante (démo, « reference »), où (live).
_PRISES_NOMMEES = ("demo", "reference", "live")


#: Mots d'un tel descripteur qui ne nomment ni personne ni lieu.
_MOTS_SANS_NOM = (
    RENDITION_WORDS
    | _MOTS_NEUTRES
    | _MOTS_DU_SUPPORT
    | _MOTS_DU_MONTAGE
    | _MOTS_DE_LIAISON
    | _MOTS_DE_CAPTATION
    | frozenset(
        [
            "at",
            "from",
            "in",
            "on",
            "au",
            "aux",
            "en",
            "par",
            "by",
            "with",
            "avec",
            "feat",
            "ft",
            "for",
            "pour",
            "et",
            "l",
            "d",
            "un",
            "une",
            "concert",
            "concerts",
            "show",
            "performance",
            "freestyle",
            "studios",
            "arena",
            "stadium",
            "stade",
            "hall",
            "theatre",
            "theater",
            "opera",
            "house",
            "club",
            "festival",
            "tournee",
            "tour",
            "room",
            "salle",
            "scene",
            "early",
            "old",
            "new",
            "first",
            "second",
            "third",
            "rough",
            "alternative",
            "unreleased",
            "leak",
            "leaked",
            "cdq",
            "audio",
            "officiel",
            "officielle",
            "lyrics",
            "hd",
            "hq",
            "take",
            "part",
            "pt",
            "vol",
            "demos",
            "references",
            "rare",
            "movie",
            "film",
            "special",
            "lounge",
            "public",
            "publique",
            "direct",
            "enregistre",
        ]
    )
)


#: Le même concert sous deux noms : la salle et le quartier, la salle et
#: l'événement, la salle et le disque. Lus à la simulation du 2026-12-22.
_MEMES_CONCERTS = (
    frozenset({"apollo", "harlem"}),
    frozenset({"kia", "pop"}),  # The Pop Out, Kendrick Lamar, au Kia Forum
    frozenset({"manchester", "days"}),  # Demon Days Live, à l'opéra de Manchester
)


_ORDINAL = re.compile(r"^(\d{1,2})(?:st|nd|rd|th|er|e|eme)$")


_ROMAINS_DE_PRISE = {"i": "1", "ii": "2", "iii": "3", "iv": "4"}


def _mots_bruts(texte: str) -> list[str]:
    """`_tokens`, l'apostrophe recollée (« Noodle’s » = « Noodle's »)."""
    return _tokens(re.sub(r"[’'`´]", "", texte))


def _noms_de_prise(v: Variant) -> tuple[frozenset[str], frozenset[str]]:
    """PUR. `(mots, numéros)` qui NOMMENT une démo, une « reference » ou un live :
    « Live at Abbey Road Studios » → abbey, road ; « 2nd KIRBY Reference » →
    kirby, 2. Une année n'est pas un nom (« Live 2006 » ≈ « Live au Zénith »)."""
    noms, numeros = set(), set()
    mots = _mots_bruts(_qualificatif(v))
    if ("reference", "track") in zip(mots, mots[1:], strict=False):
        return frozenset(), frozenset()  # « Drake Reference Track » : POUR Drake, pas par lui
    for m in mots:
        ordinal = _ORDINAL.match(m)
        if ordinal or m in _ROMAINS_DE_PRISE or (m.isdigit() and len(m) < 3):
            numeros.add(ordinal[1] if ordinal else _ROMAINS_DE_PRISE.get(m, m))
        elif not (len(m) < 2 or m.isdigit() or m in _MOTS_SANS_NOM or _NUMERO_DE_VERSION.match(m)):
            noms.add(m)
    return frozenset(noms), frozenset(numeros)


def _prises_nommees_autrement(a: Variant, b: Variant) -> bool:
    """PUR. Deux démos, deux « references » ou deux lives NOMMÉS des deux côtés
    (décision utilisateur 2026-12-22) sont deux enregistrements :
      · un autre numéro (« Demo 1 » / « Demo 2 ») ;
      · aucun nom de l'un nulle part dans l'autre titre — un titre de vidéo dit le
        nom hors de la parenthèse, un sigle vaut ses mots (« SNL ») ;
      · deux lieux d'une même enseigne : deux mots au moins de chaque côté
        (« Movistar Arena Bogota, Colombia » / « … Santiago, Chile ») ; un seul
        serait une graphie (« Allianz Park » / « Parque »)."""
    communes = _familles_de_rendition(a) & _familles_de_rendition(b)
    if not communes.intersection(_PRISES_NOMMEES):
        return False
    (na, ia), (nb, ib) = _noms_de_prise(a), _noms_de_prise(b)
    if ia and ib and ia != ib:
        return True
    if not (na and nb) or any(na & c and nb & c for c in _MEMES_CONCERTS):
        return False
    mots_a = _mots_bruts(f"{a.socle} {a.descriptor or ''}")
    mots_b = _mots_bruts(f"{b.socle} {b.descriptor or ''}")
    communs = {n for n in na if _dit(n, mots_b)} | {n for n in nb if _dit(n, mots_a)}
    if not communs:
        return True
    return "live" in communes and len(na - communs) > 1 and len(nb - communs) > 1


def _dit(nom: str, mots: list[str]) -> bool:
    """`nom` est l'un de ces mots, ou le sigle de plusieurs (« snl »)."""
    return nom in mots or (len(nom) > 2 and nom in "".join(m[0] for m in mots))


def qualificatifs_incompatibles(a: Variant, b: Variant, *, compter: bool = True) -> bool:
    """PUR. Deux descripteurs d'une même famille qui désignent pourtant deux
    enregistrements — décisions utilisateur du 2026-10-12, chacune mesurée
    sur toutes les paires réelles (chantier D) :

    - une version LONGUE n'est pas l'autre (Booba « Nougat (Grace Kim Remix
      Extended) » ≠ « (Grace Kim Remix) ») ;
    - un descripteur COMPOSÉ porte un qualificatif de plus (Diam's « Ma France
      à moi (Version Yann Tiersen; Live 2006) » ≠ « - Live 2006 ») ;
    - deux ANNÉES différentes, deux captations ou deux démos (les huit
      « Runaway » live passaient pour une seule) ;
    - un live DATÉ face à un live sans date ni lieu (Diam's « DJ (Live) »,
      2004, ≠ « DJ - Live 2006 ») — mais « Live 2006 » ≈ « Live au Zénith »,
      le lieu d'un côté, l'année de l'autre ;
    - un MIX n'est pas un remix (Kanye « Paranoid (NEW Mix) » ≠ « (Remix) »,
      « Rough Mix », « Club Mix », « E-Mix ») sauf même remixeur nommé
      (« Tiësto's Birthday Treatment Mix » / « … Remix »).
    - deux ÉDITIONS de natures différentes (`nature_d_edition` : autre prise,
      edit de producteur, captation… — support et montage restent une fiche,
      le mix d'un DJ non), ou deux versions NOMMÉES autrement
      (Kanye « Hurricane (Big Sean Version) » ≠ « (Sunday Service Choir
      Version) », « Heads Off (Version 2) » ≠ « (Version 3) ») — règle revue
      le 2026-10-13, mesurée sur le corpus : 44 paires de fiches basculées ;
    - deux NUMÉROS de version (« [V3] » ≠ « [V10] »), ou accéléré face à
      ralenti (« Sped Up » ≠ « Slowed »), 2026-12-22 ;
    - deux démos, deux « references » ou deux lives aux NOMS différents
      (« KayCyy Reference » ≠ « Pusha T Reference », « Bataclan » ≠ « Zénith »,
      décision utilisateur 2026-12-22) ; un seul côté nommé ne sépare rien.
    """
    da, db = a.descriptor or "", b.descriptor or ""
    if bool(_EXTENDED.search(da)) != bool(_EXTENDED.search(db)):
        return True
    if compter and _nombre_de_qualificatifs(da) != _nombre_de_qualificatifs(db):
        return True
    ya, yb = set(_ANNEE.findall(da)), set(_ANNEE.findall(db))
    if ya and yb and ya != yb:
        return True
    ta, tb = set(_tokens(da)), set(_tokens(db))
    va = {t for t in ta if _NUMERO_DE_VERSION.match(t)}
    vb = {t for t in tb if _NUMERO_DE_VERSION.match(t)}
    if va and vb and va != vb:
        return True
    if _prises_nommees_autrement(a, b):
        return True
    if {_VITESSES & ta, _VITESSES & tb} == {frozenset({"sped"}), frozenset({"slowed"})}:
        return True
    if (
        "live" in _familles_de_rendition(a)
        and "live" in _familles_de_rendition(b)
        and bool(ya) != bool(yb)
    ):
        sans_date = da if not ya else db
        avec_date = db if not ya else da
        if not (_LIEU.search(sans_date) and not _LIEU.search(avec_date)):
            return True
    if a.est_remix and b.est_remix:

        def mix_seul(d: str) -> bool:
            return bool(_MIX_SEUL.search(d)) and not _REMIX.search(d)

        meme_remixeur = bool(
            a.remixer and b.remixer and normalize_title(a.remixer) == normalize_title(b.remixer)
        )
        if mix_seul(da) != mix_seul(db) and not meme_remixeur:
            return True
        # La DÉMO, le live ou l'instrumental d'un remix n'est pas le remix
        # (2026-10-14) : Kanye « Tiimmy Turner (Remix) (Demo) » portait l'ID de
        # « Tiimmy Turner - Remix ». Les mentions d'édition ne comptent pas.
        if _prises(a) != _prises(b):
            return True
    if (
        a.kind == Kind.RENDITION
        and b.kind == Kind.RENDITION
        and _familles_de_rendition(a) & _familles_de_rendition(b) == {"edition"}
    ):
        # Support et montage restent une même fiche (« Bonus Track » ≈ « Edit »,
        # décision du 2026-09-24 sur les éditions de diffusion) — sauf le mix
        # d'un DJ, une autre piste ; c'est la garde LRC qui les sépare.
        na, nb = nature_d_edition(a), nature_d_edition(b)
        if na != nb and not {na, nb} <= {"edition", "montage"}:
            return True
        if ("mixed" in _mots_de_rendition(a)) != ("mixed" in _mots_de_rendition(b)):
            return True
        if na == nb == "alternate" and _mots_nommes(a) != _mots_nommes(b):
            return True
    return False


def _mots_nommes(v: Variant) -> frozenset[str]:
    """Les mots d'une édition nommée, numéros compris (« Version 2 » ≠ « 3 »)."""
    return frozenset(m for m in _tokens(_qualificatif(v)) if m not in _MOTS_DE_LIAISON)


def meme_prise(a: Variant, b: Variant) -> bool:
    """Deux renditions sont-elles la même PRISE, au sens strict ?

    C'est le critère pour ATTRIBUER une ligne Kworb à la fiche d'une version,
    là où le gate (`meme_famille`) se contente de ne pas REFUSER un ID juste.
    Une famille commune AUTRE que « edition » : live, acoustique, solo, sans
    voix, démo, remaster, vitesse, chopped (« Live » ≠ « Acoustic »).
    « Version », « Edit », « Bonus » ne nomment pas une prise — mesuré :
    « Put On - Album Version (Edited) » (336 M) serait allé sur « Put On (Video
    Version) », « Jesus Walks - Live Version » sur « Jesus Walks (Demo) ».
    """
    if a.kind != Kind.RENDITION or b.kind != Kind.RENDITION:
        return False
    if qualificatifs_incompatibles(a, b):
        return False
    communes = _familles_de_rendition(a) & _familles_de_rendition(b)
    return bool(communes - {"edition"})


def _sans_espaces(norme: str) -> str:
    """Un texte normalisé sans ses espaces : deux graphies du même mot
    (« West Coast » / « Westcoast »)."""
    return norme.replace(" ", "")


_NUMERO_DE_REMIX = re.compile(r"\bremix\s+(\d{1,2}|ii|iii|iv)\b", re.IGNORECASE)


def _numero_de_remix(v: Variant) -> str | None:
    m = _NUMERO_DE_REMIX.search(v.descriptor or "")
    return m.group(1).lower() if m else None


def _instrumental_du_remixeur(remix: Variant, autre: Variant) -> bool:
    """« Sam Interface Instrumental » est l'instrumental du « Sam Interface Remix
    Instrumental » : la plateforme omet le mot « Remix » (KNEECAP « H.O.O.D »,
    2026-12-07, ID Spotify juste refusé). Le nom doit être EXACTEMENT celui du
    remixeur : « Piano Instrumental », « Original Instrumental » ne nomment
    personne, la taxonomie ne les lit donc pas comme des remix."""
    if remix.kind != Kind.REMIX_NAMED or autre.kind != Kind.RENDITION:
        return False
    if _prises(remix) != {"instrumental"}:
        return False
    return _tokens(autre.descriptor or "") == [*_tokens(remix.remixer or ""), "instrumental"]


def meme_famille(a: Variant, b: Variant, *, compter_qualificatifs: bool = True) -> bool:
    """Deux titres désignent-ils la même VERSION d'un morceau ?

    Même nature, et pour un remix nommé le même remixeur ; pour deux renditions,
    une FAMILLE de version en commun (« Radio Edit » ≈ « Edit », « Live 2006 »
    ≈ « Live au Zénith », mais « Live » ≠ « Acoustic » ≠ « Instrumental »). C'est ce prédicat qui laisse passer « Heartless
    (Remix) » face à « Heartless - Remix » et refuse « Heartless » nu.
    """
    if qualificatifs_incompatibles(a, b, compter=compter_qualificatifs):
        return False
    if a.est_remix and b.est_remix:
        # « Remix 2 » n'est pas « Remix » : un autre remix du même remixeur
        # (« Get Em High (J. Period Remix 2) », 2026-11-06).
        if _numero_de_remix(a) != _numero_de_remix(b):
            return False
        # Genius écrit « (Remix) », une plateforme nomme le remixeur : un remix
        # NU face à un remix NOMMÉ est le même remix jusqu'à preuve du
        # contraire. Deux remixeurs nommés différents, non. La preuve se lit
        # dans les ARTISTES, que ce prédicat de titres n'a pas : les juges
        # d'identité la demandent à `version_heritage.remixeur_etranger`
        # (2026-10-25 : « In Common (Remix) », avec Kanye et Travis Scott, n'est
        # pas « In Common - Black Coffee Remix », pris ici en exemple le 24/09).
        if a.remixer and b.remixer:
            return _sans_espaces(normalize_title(a.remixer)) == _sans_espaces(
                normalize_title(b.remixer)
            )
        return True
    if a.kind != b.kind:
        return _instrumental_du_remixeur(a, b) or _instrumental_du_remixeur(b, a)
    if a.kind == Kind.RENDITION:
        # Le MÊME descripteur des deux côtés est la même version, même hors du
        # vocabulaire des familles : « Intro (Black Album) » face à lui-même
        # était refusé comme « autre version » (2026-10-14, Lunatic).
        da, db = normalize_title(a.descriptor or ""), normalize_title(b.descriptor or "")
        if da and _sans_espaces(da) == _sans_espaces(db):
            return True
        communes = _familles_de_rendition(a) & _familles_de_rendition(b)
        # L'instrumental d'un CONCERT n'est pas celui du studio (Kanye West
        # « Bonnie & Clyde (Live In Vegas Instrumental) » / « (Instrumental - BTB
        # Version) », 2026-12-20).
        en_concert = ["live" in _tokens(v.descriptor or "") for v in (a, b)]
        return bool(communes) and not (communes == {"instrumental"} and any(en_concert))
    return True
