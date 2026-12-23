"""La clé d'un titre (`cle_titre`) et les questions sur deux clés : même
enregistrement, même œuvre, même graphie."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache

from src.utils.title_matching import normalize_title, strip_featuring
from src.utils.titres.generiques import _GROUPE_FINAL, titre_generique, titre_sans_sous_titre
from src.utils.titres.lecture import Kind, Variant, parse_variant
from src.utils.titres.parties import (
    _PARTIE_DU_MORCEAU,
    _ROMAIN_FINAL,
    _principal,
    memes_parties,
    parties_du_morceau,
    valeur_de_partie,
)
from src.utils.titres.versions import _sans_espaces, meme_famille

# ── Le JUGE : une clé par titre, des questions sur deux clés (chantier D) ──────
#
# Chaque prédicat de titre recalculait de son côté la normalisation, le socle,
# la version, les parties — et chacun les combinait à sa façon. La clé les
# calcule UNE fois ; les questions sont des fonctions pures sur deux clés, et
# les prédicats historiques (`titres_equivalents`, `meme_socle`…) n'en sont plus
# que des appels. Le corpus de paires réelles (`tests/fixtures/paires_titres.json`)
# fige leurs verdicts : aucune paire ne change sans être nommée.


def _sans_parentheses(titre: str) -> str:
    return re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", titre).strip()


#: Lettres MASQUÉES par la plateforme (« F****d Up », « Sh!t », « N**** ») :
#: étoiles ou « ! » DANS un mot, ou au moins deux étoiles en fin de mot —
#: jamais l'astérisque seule et finale d'un inédit (« Drugs 2* », `inedits`).
_CENSURE = re.compile(r"(?<=\w)(?:[*!]+(?=\w)|\*{2,})")


_SIGNES_MASQUANTS = str.maketrans({"*": "a", "!": "i"})


_JOKER = re.compile(r"qzxj([ai]+b?)jqzx")


def _joker(masque: re.Match) -> str:
    """Le masque, ses signes gardés : « * » → a, « ! » → i, et b en fin de mot."""
    signes = masque.group(0).translate(_SIGNES_MASQUANTS)
    suite = masque.string[masque.end() : masque.end() + 1]
    return f"qzxj{signes}{'' if suite.isalnum() else 'b'}jqzx"


def _motif_censure(titre: str) -> re.Pattern | None:
    """Le titre normalisé où chaque signe masque UNE lettre, ou None : « * »
    n'importe laquelle, « ! » un i ; en fin de mot, une de plus au besoin (Kworb :
    « Just Don't Give a F** »). « Des lettres » sans les compter lisait « Sh!t »
    comme « Shoutout » (Future) ; mesuré le 2026-12-24 sur 85 310 titres de la base
    et des certifs, les 37 accords d'une autre longueur étaient tous faux (C16 de
    la revue du 2026-12-22)."""
    if not _CENSURE.search(titre):
        return None
    # La normalisation retire des groupes entiers (« (feat. …) »), et leurs masques
    # avec : le joker porte ses signes, on ne compte pas les masques à part.
    norme = re.escape(normalize_title(_CENSURE.sub(_joker, titre)))
    return re.compile(
        _JOKER.sub(lambda m: m.group(1).replace("a", r"\w").replace("b", r"\w?"), norme)
    )


def _symboles_monetaires(texte: str) -> list[str]:
    return [c for c in texte if unicodedata.category(c) == "Sc"]


def symboles_en_toutes_lettres(titre: str) -> str:
    """PUR. Un titre fait de symboles MONÉTAIRES seuls (« € », « $ », « ¥$ »)
    que `normalize_title` réduirait à rien, écrit en toutes lettres comme Genius
    l'écrit (« € (Euro Sign) ») : chaque symbole par son nom Unicode (« EURO
    SIGN »). La glose finale qui ne fait que nommer ces symboles part d'abord,
    sinon « € (Euro Sign) » vaudrait « euro sign euro sign ». Un symbole parmi
    des lettres (« LM$ », « $tay », « 50k€ ») ne change rien. 404Billy, « € » /
    « € (Euro Sign) », même enregistrement de *Supernova* (2026-12-02)."""
    symboles = _symboles_monetaires(titre)
    if not symboles:
        return titre
    m = _GROUPE_FINAL.match(titre)
    if m and _symboles_monetaires(m["titre"]):
        noms = [unicodedata.name(c, "") for c in _symboles_monetaires(m["titre"])]
        glose = normalize_title(m["groupe"])
        if glose and glose in {normalize_title(" ".join(noms)), normalize_title(noms[0])}:
            titre = m["titre"]
    if normalize_title(_sans_parentheses(titre)):
        return titre
    return "".join(
        f" {unicodedata.name(c, c)} " if unicodedata.category(c) == "Sc" else c for c in titre
    ).strip()


@dataclass(frozen=True)
class CleTitre:
    #: Le titre tel que reçu (vide si None).
    titre: str
    #: `normalize_title(titre)`.
    norme: str
    #: `norme` sans espaces : « 3 G » / « 3G », « A V L D » / « AVLD ».
    compact: str
    variant: Variant
    #: Socle normalisé (titre sans son descripteur de version).
    socle: str
    #: Numéros de PARTIE (« Pt. 1 », « Chapitre II ») — deux parties, deux morceaux.
    parties: frozenset[int]
    #: Titre générique hors parenthèses (« Intro », « Interlude », « Skit »).
    generique: bool
    #: Le titre aux lettres masquées, en motif (`_motif_censure`), ou None.
    censure: re.Pattern | None = None


@lru_cache(maxsize=1 << 16)
def cle_titre(titre: str | None) -> CleTitre:
    """PUR (et mis en cache). La clé de jugement d'un titre."""
    recu = titre or ""
    t = symboles_en_toutes_lettres(recu)
    v = parse_variant(t)
    norme = normalize_title(t)
    return CleTitre(
        titre=recu,
        norme=norme,
        compact=norme.replace(" ", ""),
        variant=v,
        # Le marqueur de PARTIE sort du socle : les numéros se comparent à part
        # (`parties`), et « Bouge de là (Part. 1) » / « Bouge de là, Pt. 1 »
        # (Deezer / Apple, même place du même disque) donnaient « part1 » /
        # « pt1 » (2026-10-14).
        # Le chiffre romain final aussi (« Solaar Pleure II » / « Solaar
        # pleure (part. 2) », 2026-10-31) ; un nombre final reste au socle.
        socle=normalize_title(_ROMAIN_FINAL.sub(" ", _PARTIE_DU_MORCEAU.sub(" ", v.socle))),
        parties=parties_du_morceau(t),
        generique=titre_generique(_sans_parentheses(t)),
        censure=_motif_censure(t),
    )


def cle_de_socle(titre: str | None) -> str:
    """PUR. Clé d'INDEX du morceau souche, à la graphie de la PARTIE près :
    le socle sans son marqueur de partie, puis les numéros (« Scellé pt. 2
    (Chopped & $crewed) » et « Scellé Part. 2 » → `scelle|2`, 2026-10-31 :
    le classement Deezer cherchait `scelle pt2` parmi les `scelle part2`).
    Pour un dictionnaire ; deux titres se comparent par `cle_titre`. Vide
    quand rien ne reste de la souche (« Part 2 » seul) : à ne pas indexer."""
    k = cle_titre(titre)
    if not k.socle:
        return ""
    # Un nombre final NU (« Le chill 2 », « SP 98 ») reste au socle : le redire en
    # partie séparait « SP 98 » de « SP98 » (2026-12-19).
    parties = set(k.parties)
    final = re.search(r"\s(\d{1,3})$", _principal(titre or ""))
    annoncees = {m.group(1) for m in _PARTIE_DU_MORCEAU.finditer(titre or "")}
    if final and final.group(1) not in annoncees:
        parties.discard(int(final.group(1)))
    return f"{k.socle}|{','.join(str(n) for n in sorted(parties))}"


def premiere_partie(titres: Sequence[str]) -> int | None:
    """PUR. L'indice, dans `titres`, de la PREMIÈRE partie d'un même morceau :
    même souche, un seul numéro de partie chacun, tous différents (« A Week
    Ago (Part 1) » / « A Week Ago, Part 2 » → 0). None sinon."""
    cles = [cle_titre(t) for t in titres]
    if len(cles) < 2 or not cles[0].socle or len({k.socle for k in cles}) != 1:
        return None
    if any(len(k.parties) != 1 for k in cles):
        return None
    numeros = [next(iter(k.parties)) for k in cles]
    if len(set(numeros)) != len(numeros):
        return None
    return numeros.index(min(numeros))


def _partie_ecrite(m: re.Match) -> str:
    """« Pt. XII », « Partie 12 » → « part 12 » : une seule graphie."""
    mot = normalize_title(m.group(0))
    genre = "part" if mot.startswith(("part", "pt")) else mot[:4]
    return f" {genre} {valeur_de_partie(m.group(1))} "


def _souche_ecrite(k: CleTitre) -> str:
    """La souche telle qu'écrite, toutes écritures : casse, espaces et
    ponctuation retirées, sauf quand elle n'est QUE ponctuation."""
    texte = _PARTIE_DU_MORCEAU.sub(_partie_ecrite, k.variant.socle or k.titre)
    texte = unicodedata.normalize("NFKC", texte).casefold()
    return "".join(c for c in texte if c.isalnum()) or "".join(texte.split())


def meme_enregistrement(a: CleTitre, b: CleTitre) -> bool:
    """Le MÊME morceau dans la MÊME version (voir `titres_equivalents`)."""
    if not a.titre or not b.titre:
        return False
    if not a.socle and not b.socle:
        # Rien ne reste des deux souches (« 愛 », « ??? », « Chapitre 1 ») : deux
        # vides ne sont pas une égalité (2026-12-22), les titres écrits jugent.
        return _souche_ecrite(a) == _souche_ecrite(b) and meme_famille(a.variant, b.variant)
    if a.norme and a.norme == b.norme:
        return True
    # Apple masque les gros mots (« F****d Up 3 ») que Deezer et Genius
    # écrivent en clair — même place du même disque (2026-10-14, Josman).
    if (a.censure and a.censure.fullmatch(b.norme)) or (b.censure and b.censure.fullmatch(a.norme)):
        return True
    # Le socle se compare AUX ESPACES PRÈS (« J’te parle » / « J' te parle »,
    # « Y’a pas » / « Y a pas », « Gold Digger » / « Golddigger »,
    # 2026-11-06) : la version et la partie restent jugées, et `normalize_title`,
    # clé d'index partout, ne change pas.
    if a.parties != b.parties or _sans_espaces(a.socle) != _sans_espaces(b.socle):
        return _graphies_equivalentes(a, b)
    return meme_famille(a.variant, b.variant)


_LIAISONS = frozenset({"et", "and"})


_FEAT_EXPLICITE = re.compile(r"[\(\[]\s*(?:feat|ft|featuring)\.?\s+([^\)\]]+)[\)\]]", re.IGNORECASE)


#: Nombres écrits en lettres que Deezer écrit en chiffres (« 1 pour la plume »
#: / Genius « Un pour la plume »). Ni « neuf » (aussi « nouveau ») ni « cent ».
_NOMBRES_EN_LETTRES = {
    "un": "1",
    "une": "1",
    "deux": "2",
    "trois": "3",
    "quatre": "4",
    "cinq": "5",
    "six": "6",
    "sept": "7",
    "huit": "8",
    "dix": "10",
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "seven": "7",
    "eight": "8",
    "nine": "9",
    "ten": "10",
}


def _en_chiffres(norme: str) -> str:
    """`norme` aux nombres en chiffres, recollés comme `normalize_title`."""
    mots = " ".join(_NOMBRES_EN_LETTRES.get(m, m) for m in norme.split())
    return re.sub(r"\s+(?=\d)", "", mots)


#: Élision devant une CONSONNE : une graphie parlée du mot entier (« d'chez » =
#: « de chez », « j'déboule » = « je déboule »). Devant une voyelle, c'est le
#: français. Ni « l' » (le / la), ni « t' » (te / tu), ni « s' » (se / ce).
_ELISION_PARLEE = re.compile(r"\b(d|j|m|n|c|qu)[’'`´]\s?(?=[bcdfgjklmnpqrstvwxz])", re.IGNORECASE)


def elisions_developpees(titre: str) -> str:
    """PUR. « C'est arrivé près d'chez toi » → « … près de chez toi »."""
    return _ELISION_PARLEE.sub(lambda m: f"{m.group(1)}e ", titre)


def _graphies_equivalentes(a: CleTitre, b: CleTitre) -> bool:
    """Deux graphies du même titre que les plateformes écrivent autrement
    (2026-10-15, Deezer / Apple à la même place d'un même code-barres) :
      · « & » face à « et » / « and » (« Argent, Drogue & Sexe » / « …
        Drogue et Sexe ») — corpus : 4 paires basculent, toutes justes
        (« HOTEL LOBBY (Unc & Phew) » / « (UNC AND PHEW) »…) ;
      · l'invité entre parenthèses sans « feat. » face au « (feat. X) » de
        l'autre (« Today Is a Good Day (Darina) » / « (feat. Darina) ») ;
      · un nombre en lettres face au même en chiffres (2026-10-19, Flynt
        « Un pour la plume » / Deezer « 1 pour la plume », même ISRC) —
        corpus : 2 paires basculent, toutes justes (« … 3 Milliards » /
        « … trois milliards ») ;
      · une élision parlée face au mot entier (2026-12-19, NTM « … d'chez toi »
        / « … de chez toi »), version et partie toujours jugées."""
    da, db = elisions_developpees(a.titre), elisions_developpees(b.titre)
    if (da, db) != (a.titre, b.titre) and meme_enregistrement(cle_titre(da), cle_titre(db)):
        return True
    if any(c.isdigit() for c in a.norme + b.norme) and _en_chiffres(a.norme) == _en_chiffres(
        b.norme
    ):
        return True
    if "&" in a.titre or "&" in b.titre:
        ma = [m for m in a.norme.split() if m not in _LIAISONS]
        mb = [m for m in b.norme.split() if m not in _LIAISONS]
        if ma and ma == mb:
            return True
    for x, y in ((a, b), (b, a)):
        m = _FEAT_EXPLICITE.search(y.titre)
        g = re.search(r"[\(\[]([^\)\]]+)[\)\]]\s*$", x.titre)
        if (
            m
            and g
            and normalize_title(g.group(1)) == normalize_title(m.group(1))
            and normalize_title(x.titre[: g.start()]) == normalize_title(strip_featuring(y.titre))
        ):
            return True
    return False


def graphies_equivalentes(a: str | None, b: str | None) -> bool:
    """PUR. Le MÊME titre écrit autrement par deux catalogues : lettres
    masquées, « & » / « et », invité entre parenthèses, nombre en lettres / en
    chiffres. Plus étroit que `titres_equivalents` (pas d'équivalence entre
    versions de même famille) : pour retrouver une fiche quand le titre
    normalisé ne la donne pas (écarts Deezer, 2026-10-19)."""
    ka, kb = cle_titre(a), cle_titre(b)
    if not ka.titre or not kb.titre:
        return False
    if (ka.censure and ka.censure.fullmatch(kb.norme)) or (
        kb.censure and kb.censure.fullmatch(ka.norme)
    ):
        return True
    return _graphies_equivalentes(ka, kb)


def graphie_censuree(a: str | None, b: str | None) -> bool:
    """PUR. L'un des deux titres est l'autre aux lettres MASQUÉES près (« Just
    Don't Give a F** » / « Just Don’t Give a Fuck ») : l'édition censurée du même
    morceau, pas une simple ressemblance."""
    ka, kb = cle_titre(a), cle_titre(b)
    return bool(ka.titre and kb.titre) and bool(
        (ka.censure and ka.censure.fullmatch(kb.norme))
        or (kb.censure and kb.censure.fullmatch(ka.norme))
    )


def meme_oeuvre(a: CleTitre, b: CleTitre) -> bool:
    """Le même MORCEAU, en une version ou une autre (voir `meme_socle`)."""
    if meme_enregistrement(a, b):
        return True
    return a.parties == b.parties and bool(a.socle) and a.socle == b.socle


def meme_graphie(a: CleTitre, b: CleTitre) -> bool:
    """`meme_enregistrement`, ou les mêmes lettres sans les espaces (voir
    `titres_confondus`) — pour retrouver une fiche, jamais pour une identité."""
    return meme_enregistrement(a, b) or (bool(a.compact) and a.compact == b.compact)


def meme_version_cherchee(a: CleTitre, b: CleTitre) -> bool:
    """Un résultat de RECHERCHE au titre proche est la même version (voir
    `meme_version`) — le socle n'a pas à être égal, l'appelant juge le reste."""
    if not meme_famille(a.variant, b.variant):
        return False
    if a.generique or b.generique:
        return a.norme == b.norme
    return True


def titres_equivalents(a: str | None, b: str | None) -> bool:
    """Deux titres désignent-ils le MÊME morceau dans la MÊME version ?

    Égalité des titres normalisés, ou même socle (aux espaces près) avec des
    descripteurs de la même famille (« Nudes (Live at AK Studios) » ≈ « Nudes -
    Acoustic »). Une asymétrie de descripteur refuse : « MW2 » n'est pas « MW2
    (Chopped & $crewed) ». UN prédicat pour DEUX producteurs de durée (gate Deezer,
    déclaration YTM) — vit ici et non dans `title_matching`, que ce module
    importe déjà (cycle sinon).
    """
    return meme_enregistrement(cle_titre(a), cle_titre(b))


@lru_cache(maxsize=1 << 16)
def _cles_de_presselection(titre: str | None) -> frozenset[str]:
    """PUR. Deux titres équivalents (`meme_enregistrement`) ont au moins une de
    ces clés en commun — une par façon de l'être. L'inverse est faux : elles
    présélectionnent, le juge tranche. Une règle ajoutée au juge s'ajoute ici
    (`test_la_preselection_ne_rate_aucun_equivalent`)."""
    cles: set[str] = set()
    recu = titre or ""
    for t in {recu, elisions_developpees(recu)}:
        k = cle_titre(t)
        cles |= {k.norme, "s:" + _sans_espaces(k.socle), "c:" + _en_chiffres(k.norme)}
        cles.add("l:" + " ".join(m for m in k.norme.split() if m not in _LIAISONS))
        # L'invité entre parenthèses, avec ou sans « feat. ».
        cles.add("f:" + normalize_title(strip_featuring(t)))
        if g := re.search(r"[\(\[]([^\)\]]+)[\)\]]\s*$", t):
            cles.add("f:" + normalize_title(t[: g.start()]))
    return frozenset(cles)


@lru_cache(maxsize=8)
def _positions_par_cle(titres: tuple) -> tuple[dict[str, list[int]], tuple[int, ...]]:
    """PUR. `({clé: positions}, positions des titres aux lettres masquées)`."""
    par_cle: dict[str, list[int]] = {}
    for i, titre in enumerate(titres):
        for cle in _cles_de_presselection(titre):
            par_cle.setdefault(cle, []).append(i)
    # Un titre masqué (« F****d Up ») est un MOTIF : aucune clé ne le range.
    masques = tuple(i for i, titre in enumerate(titres) if cle_titre(titre).censure)
    return par_cle, masques


def au_titre_equivalent(titre: str | None, fiches: Sequence) -> list:
    """PUR. Les `fiches` (dans leur ordre) au titre équivalent à `titre`, sans
    juger toute la discographie : 44 à 82 ms par morceau chez Kanye West, à
    chaque fiche enrichie (C13 de la revue du 2026-12-22)."""
    fiches = list(fiches)
    if cle_titre(titre).censure:
        positions = range(len(fiches))
    else:
        par_cle, masques = _positions_par_cle(tuple(f.title for f in fiches))
        positions = sorted(
            {i for cle in _cles_de_presselection(titre) for i in par_cle.get(cle, ())}
            | set(masques)
        )
    return [fiches[i] for i in positions if titres_equivalents(fiches[i].title, titre)]


def titres_confondus(a: str | None, b: str | None) -> bool:
    """`titres_equivalents`, ou les mêmes lettres une fois les ESPACES retirés,
    quels que soient les descripteurs.

    Pour reconnaître une fiche déjà en base sous une autre GRAPHIE (« 3 G » /
    « 3G », « A V L D » / « AVLD », « POL-AK » / « Polak ») — jamais pour juger
    une identité de plateforme : `titres_equivalents`, lui, compare aussi aux
    espaces près depuis le 2026-11-06, mais exige la même version.
    """
    return meme_graphie(cle_titre(a), cle_titre(b))


def titre_de_base(titre: str | None) -> str | None:
    """Le titre sans sous-titre ni édition de diffusion (« Make Her Say (I Poke
    Her Face) » → « Make Her Say », « Dans la tête (Bonus Track) » → « Dans la
    tête »), None s'il porte une VERSION (live, remix, acoustique…) ou ne
    contient aucun mot. Sert le panneau (forme « Make Her Say », 2026-10-30)."""
    v = parse_variant(titre_sans_sous_titre(titre) or titre)
    return v.socle if v.kind == Kind.NONE and normalize_title(v.socle) else None


def meme_titre_de_base(a: str | None, b: str | None) -> bool:
    """Deux titres au même `titre_de_base` (graphies et lettres masquées près,
    `titres_confondus`) et aux mêmes PARTIES : le même morceau dans la même
    version, aux sous-titres et éditions de diffusion près."""
    ba, bb = titre_de_base(a), titre_de_base(b)
    return bool(ba and bb) and titres_confondus(ba, bb) and memes_parties(a, b)


def meme_socle(a: str | None, b: str | None) -> bool:
    """Deux titres désignent-ils le même MORCEAU, en une version ou une autre ?

    `titres_equivalents`, ou même socle quel que soit le descripteur (« Famous
    (Video Version) » ≈ « Famous »). Plus large que `titres_equivalents` à
    dessein : pour des PAROLES, les versions d'un morceau partagent leur texte.
    Mesuré sur 200 recherches YTM (2026-09-26) : garde 64 LRC justes sur 69,
    refuse 96 faux sur 98 — là où l'équivalence stricte n'en gardait que 43.
    """
    return meme_oeuvre(cle_titre(a), cle_titre(b))


def meme_version(a: str | None, b: str | None) -> bool:
    """Un résultat de RECHERCHE au titre proche est-il la même VERSION ?

    Garde des sources qui rapprochent un titre par inclusion (SongBPM,
    GetSongBPM) : leur appariement assoupli laisserait « Blues (Live at AK
    Studios) » prendre les mesures de « Blues », et « Intro » celles de
    « Doigt D'Honneur (Intro) ». Deux règles : des descripteurs de familles
    DIFFÉRENTES désignent un autre enregistrement ; un titre GÉNÉRIQUE (hors
    parenthèses) n'est reconnu que titre complet égal. Plus large que
    `titres_equivalents` à dessein : le socle n'a pas à être égal, l'appelant
    juge le reste du titre.
    """
    return meme_version_cherchee(cle_titre(a), cle_titre(b))


def meme_version_mesuree(a: str | None, b: str | None) -> bool:
    """`meme_version`, et la même PARTIE (`memes_parties`) — garde des sources
    de MESURES (SongBPM, GetSongBPM), dont le repli par inclusion donnait à
    « Solo Dolo, Pt. IV » le BPM, la tonalité et la durée de « Solo Dolo
    (Nightmare) » (rejeu du brut SongBPM du 2026-10-25 : seul choix changé sur
    431). Pas dans `meme_version` : YouTube le partage et juge des titres de
    vidéo, où « Freeze Corleone 667 - Recette » ou « part1 » se liraient comme
    des parties (83 verdicts vidéo du corpus faussés) ; sa garde est la sienne."""
    return memes_parties(a, b) and meme_version(a, b)


def autre_partie(a: str | None, b: str | None) -> bool:
    """Question du juge : les deux titres nomment-ils des PARTIES différentes
    (« Keep My Spirit Alive » / « Keep My Spirit Alive pt 2 ») ? Une suite
    nommée n'est pas un doublon, même aux paroles proches — l'audit
    `meme_enregistrement` ne la propose pas à la fusion (2026-11-10)."""
    return not memes_parties(a, b)
