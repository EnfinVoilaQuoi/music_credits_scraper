"""Projets : les ÉDITIONS d'un même disque réunies (e67, plan du 2026-11-20).

Une parution (`releases`) est une ÉDITION ; un PROJET est ce que l'artiste a
sorti comme UN disque, toutes éditions confondues (*M.A.N* + *M.A.N (Bonus)*).
Le niveau projet porte ce qui n'appartient à aucune édition seule (nature,
streams d'album, crédits d'album Genius lus par l'édition) ; plan et mesures :
`therapie_studio/notes/scraper/projets_albums_2026-11-20.md`.

Règles (simulées sur la base entière le 2026-11-20 avant d'être gardées :
4 557 projets, 167 à plusieurs éditions ; échantillons vérifiés à la main) :

1. même code-barres (`cle_upc`) → même projet ;
2. toutes les fiches d'une édition (≥ 2) sont sur l'autre, au même nom de
   disque (`meme_disque`) → même projet ;
2bis. même nom de disque et ≥ 80 % des fiches de la plus petite en commun →
   même projet (décision utilisateur 2026-11-20, « Vas-y » : 30 / 30 justes) ;
   le même nom s'entend aussi à la GRAPHIE près (`meme_disque_a_la_graphie_pres` :
   « Or Noir Part II » / « Part 2 », « Double F**k » / « Fuck », élisions,
   lettre triplée ; décision utilisateur 2026-11-24) ;

3. la MÊME liste de fiches (≥ 80 % de leur réunion, 4 fiches au moins, 3 au
   même nom) sous deux noms (« VVRDL », « CDC4 », « HHHH² (Au carré) ») → même
   projet, sauf deux VERSIONS du disque (instrumental, remix, live…) ;

4. l'album de base et son édition augmentée sous un nom lié (« La fête est finie
   – Épilogue », « Stamina, memento ») : ≥ 80 % de la plus petite (4 fiches au
   moins), moins de trois ans d'écart, ni coffret ni version → même projet ;
   l'humain type l'édition (bonus / second disque), le studio la choisit
   (décision utilisateur 2026-11-25, 22 paires, toutes relues) ;

jamais :
- avec une édition `single` (un single ne rejoint jamais l'album du même titre,
  décision du 2026-11-12) ;
- un live avec un studio (`releases.mb_live`) ;
- un best-of ou une compilation (titre) ;
- une SUITE qui reprend les précédentes : même nom de disque mais pas la même
  partie (« Chambre 140 (Part. 2) » / « (Part. 3) », « Or Noir » / « Or Noir
  Part 2 ») — un autre projet (décision utilisateur 2026-11-20) ; deux
  éditions aux mêmes fiches (≥ 80 % dans les DEUX sens) ne sont jamais une
  suite (« Bolide » / « Bolide Vol. 2 ») : une suite AJOUTE des morceaux.

Garde « édition cumulée » : un groupe où deux éditions d'au moins 3 fiches ne
partagent RIEN est recollé par une édition qui en cumule deux (« Abysses &
Ivresse des profondeurs », « The Documentary 2 + 2.5 ») : il n'est pas formé,
ses éditions restent chacune leur projet et le groupe est rendu « à trancher ».
Sauf si toutes portent le même nom à un marqueur d'édition près : deux relevés
partiels d'un même disque (« Under Pressure »), rien n'y est recollé.

Séparés sans l'humain (`cas_a_trancher`) : un disque et le coffret qui en
réunit au moins deux (« Magnum 567 », « Rimes essentielles ») ; un maxi et le
disque dont il porte un titre (« For The Night »), comme un single.
Jamais de regroupement au seul titre.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

from src.utils.codes_barres import cle_upc
from src.utils.title_matching import meme_personne, normalize_title
from src.utils.version_descriptors import (
    meme_disque,
    meme_disque_a_la_graphie_pres,
    meme_disque_edition,
    memes_parties_de_disque,
)

#: Une compilation de l'artiste n'est pas une édition d'un de ses disques
#: (« Immortel (Mini Best Of) » de Sinik, fondu dans *Immortel* à la première
#: simulation). Liste FERMÉE.
_COMPILATION = re.compile(
    r"\b(best of|greatest hits|the hits|compilation|anthologie|anthology)\b", re.IGNORECASE
)

#: Un disque qui se dit une VERSION d'un autre n'a pas la même liste, même aux
#: mêmes fiches (« Artefact (Instrumentale) »). Liste FERMÉE.
_VERSION_DE_DISQUE = re.compile(
    r"\b(instrumentals?|instrumentales?|acoustic|acoustique|remix(es)?|chopped|screwed|live"
    r"|unplugged|mixed by|mixé par|rough|unmastered)\b",
    re.IGNORECASE,
)

#: Une édition augmentée n'est pas un coffret (« … (Deluxe) »). Liste FERMÉE.
_EDITION_AUGMENTEE = re.compile(
    r"\b(deluxe|preluxe|édition|edition|réédition|reissue|collector|anniversary|anniversaire)\b",
    re.IGNORECASE,
)

#: Un disque ou des titres BONUS (« (Bonus Disc) », « (Bonus Track Version) ») :
#: jamais l'édition de référence. À part de `_EDITION_AUGMENTEE`, qui juge aussi
#: les regroupements : ce marqueur ne sert qu'au choix de la référence.
_EDITION_BONUS = re.compile(r"\bbonus\b", re.IGNORECASE)

#: Un maxi : peu de titres, et bien moins que le disque dont il vient.
MAXI_FICHES_MAX = 6

#: Part des fiches de la plus petite édition qu'il faut en commun (règle 2bis).
PART_COMMUNE = 0.8


@dataclass(frozen=True)
class Edition:
    """Une parution confirmée, vue par le regroupement."""

    id: int
    titre: str
    record_type: str | None = None
    upc: str | None = None
    live: bool | None = None
    date: str | None = None
    pistes: frozenset[int] = frozenset()
    #: Titres des fiches de l'édition (pour reconnaître un maxi à son nom).
    titres_des_pistes: frozenset[str] = frozenset()
    #: `own` (disque de l'artiste) ou `appearance` (disque d'un autre où il
    #: figure : ses streams d'album en dépendent aussi). Jamais mêlés.
    scope: str = "own"
    #: Les interprètes principaux de ses fiches (celles qui en nomment un).
    interpretes: frozenset[str] = frozenset()


@dataclass
class Regroupement:
    #: Les projets, chacun la liste triée des ID de ses éditions (singletons compris).
    projets: list[list[int]] = field(default_factory=list)
    #: Groupes NON formés (édition cumulée) : chacun la liste de ses éditions.
    a_trancher: list[list[int]] = field(default_factory=list)
    #: Paires séparées comme suites (même nom, autre partie).
    suites: list[tuple[int, int]] = field(default_factory=list)


def _reunion_nommee(a: Edition, b: Edition) -> bool:
    """`a` s'intitule « X / Y » et `b` est X ou Y : la parution qui RÉUNIT deux
    disques (« OSO / Hat Trick », double album de Caballero et JeanJass sorti
    le même jour) n'est l'édition d'aucun des deux — chacun le sien, et la
    réunion à part (décision utilisateur 2026-11-26)."""
    parties = [normalize_title(p) for p in a.titre.split(" / ")]
    return len(parties) == 2 and all(parties) and normalize_title(b.titre) in parties


def _jamais_ensemble(a: Edition, b: Edition) -> bool:
    if "single" in (a.record_type, b.record_type):
        return True
    if _reunion_nommee(a, b) or _reunion_nommee(b, a):
        return True
    if (a.live is True) != (b.live is True) and True in (a.live, b.live):
        return True
    return bool(_COMPILATION.search(a.titre) or _COMPILATION.search(b.titre))


def _meme_liste(a: Edition, b: Edition) -> bool:
    """Règle 3 : la même liste de fiches, ni l'une ni l'autre une autre version."""
    commun = len(a.pistes & b.pistes)
    if commun < 3 or commun < PART_COMMUNE * len(a.pistes | b.pistes):
        return False
    if _autre_version(a, b):
        return False
    return commun >= 4 or meme_disque(a.titre, b.titre)


def _contenue(a: Edition, b: Edition) -> bool:
    return len(a.pistes & b.pistes) >= PART_COMMUNE * len(a.pistes)


def _coffret(petite: Edition, grande: Edition, editions: list[Edition]) -> bool:
    """`grande` réunit `petite` ET un autre disque qui n'a rien de commun avec
    elle : un coffret ou une trilogie, son propre projet. Une édition augmentée
    (« Deluxe ») n'en est un que si son nom annonce les deux (« 2 + 2.5 »)."""
    if _EDITION_AUGMENTEE.search(grande.titre) and "+" not in grande.titre:
        return False
    if not _contenue(petite, grande):
        return False
    return any(
        e.scope == grande.scope
        and e.record_type != "single"
        and 3 <= len(e.pistes) < len(grande.pistes)
        and not (e.pistes & petite.pistes)
        and _contenue(e, grande)
        for e in editions
    )


#: Au-delà, un nom lié ne dit plus une édition du disque (« Flashback » 2009 /
#: « Flashback (mixtape retrospective 2006-2017) » 2019).
ECART_D_EDITION_MAX_JOURS = 3 * 365


def _autre_version(a: Edition, b: Edition) -> bool:
    return bool(_VERSION_DE_DISQUE.search(a.titre)) != bool(_VERSION_DE_DISQUE.search(b.titre))


def _jour(e: Edition) -> date | None:
    try:
        return date.fromisoformat((e.date or "")[:10])
    except ValueError:
        return None


def edition_augmentee(a: Edition, b: Edition, editions: list[Edition]) -> bool:
    """Règle 4 : l'une des deux éditions est l'autre, augmentée, sous un nom lié."""
    if a.scope != b.scope or _jamais_ensemble(a, b) or _autre_version(a, b):
        return False
    petite, grande = sorted((a, b), key=lambda e: len(e.pistes))
    if len(petite.pistes & grande.pistes) < 4 or not _contenue(petite, grande):
        return False
    if not meme_disque(a.titre, b.titre) or not memes_parties_de_disque(a.titre, b.titre):
        return False
    ja, jb = _jour(a), _jour(b)
    if ja is None or jb is None or abs((ja - jb).days) > ECART_D_EDITION_MAX_JOURS:
        return False
    return not _coffret(petite, grande, editions)


def _recollee(ids: list[int], par_id: dict[int, Edition]) -> bool:
    """Deux éditions du groupe n'ont rien en commun, mais une édition AUGMENTÉE
    les réunit (« … – Side B (Deluxe Edition) » = l'album + « … : Side B ») :
    ce n'est pas un coffret, le groupe tient."""
    gros = [par_id[i] for i in ids if len(par_id[i].pistes) >= 3]
    return all(
        any(
            _EDITION_AUGMENTEE.search(g.titre)
            and "+" not in g.titre
            and _contenue(x, g)
            and _contenue(y, g)
            for g in gros
        )
        for k, x in enumerate(gros)
        for y in gros[k + 1 :]
        if not (x.pistes & y.pistes)
    )


def _maxi(petite: Edition, grande: Edition) -> bool:
    """`petite` est le maxi d'un titre de `grande` : elle en porte le nom."""
    if len(petite.pistes) > MAXI_FICHES_MAX or len(petite.pistes) * 3 > len(grande.pistes):
        return False
    if meme_disque(petite.titre, grande.titre):
        return False
    nu = _titre_nu(petite.titre)
    return bool(nu) and any(_titre_nu(t) == nu for t in petite.titres_des_pistes)


def _titre_nu(titre: str) -> str:
    return normalize_title(re.sub(r"\s*[(\[].*$", "", titre))


def meme_projet(a: Edition, b: Edition) -> str | None:
    """PUR. La règle qui réunit ces deux éditions, ou None. « suite » quand
    elles sont deux parties d'une suite (jamais réunies)."""
    if a.scope != b.scope:
        return None
    if a.upc and b.upc and cle_upc(a.upc) == cle_upc(b.upc):
        return "upc"
    if _jamais_ensemble(a, b):
        return None
    commun = len(a.pistes & b.pistes)
    # Même nom à la graphie près (« Or Noir Part II » / « Part 2 », « Double
    # F**k » / « Fuck ») : un même nom de disque (décision utilisateur 2026-11-24).
    graphie = meme_disque_a_la_graphie_pres(a.titre, b.titre)
    liste = "meme_liste" if _meme_liste(a, b) else None
    if commun < 2 or not (graphie or meme_disque(a.titre, b.titre)):
        return liste
    if commun < PART_COMMUNE * max(len(a.pistes), len(b.pistes)) and not memes_parties_de_disque(
        a.titre, b.titre
    ):
        return "suite"
    # Dans le doute, séparer (décision utilisateur 2026-11-20) : réunir sans
    # l'humain exige le même nom à un marqueur d'édition près ; un nom contenu
    # dans l'autre (tome d'un double album) va au panneau « même projet ? ».
    if not (graphie or meme_disque_edition(a.titre, b.titre)):
        return liste
    petite = min(len(a.pistes), len(b.pistes))
    if commun == petite:
        return "contenue"
    if commun >= PART_COMMUNE * petite:
        return "commune"
    return None


def regrouper(
    editions: list[Edition], reunies: frozenset[frozenset[int]] = frozenset()
) -> Regroupement:
    """PUR. Les projets d'un artiste à partir de ses éditions confirmées.
    `reunies` : les paires d'éditions qu'un HUMAIN a dites du même projet
    (panneau « même projet ? ») — réunies quoi que disent les règles, et un
    groupe qui en contient une n'est jamais défait par la garde « édition
    cumulée »."""
    par_id = {e.id: e for e in editions}
    parent = {e.id: e.id for e in editions}

    def racine(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    # Paires candidates : au moins deux fiches communes, ou le même code-barres.
    par_piste: dict[int, list[int]] = defaultdict(list)
    for e in editions:
        for t in e.pistes:
            par_piste[t].append(e.id)
    communes: dict[tuple[int, int], int] = defaultdict(int)
    for ids in par_piste.values():
        ids = sorted(ids)
        for i, x in enumerate(ids):
            for y in ids[i + 1 :]:
                communes[(x, y)] += 1
    candidates = {p for p, n in communes.items() if n >= 2}
    par_upc: dict[str, list[int]] = defaultdict(list)
    for e in editions:
        if e.upc and (cle := cle_upc(e.upc)):
            par_upc[cle].append(e.id)
    for ids in par_upc.values():
        ids = sorted(ids)
        candidates |= {(x, y) for i, x in enumerate(ids) for y in ids[i + 1 :]}

    out = Regroupement()
    for x, y in sorted(candidates):
        verdict = meme_projet(par_id[x], par_id[y])
        if verdict == "suite":
            out.suites.append((x, y))
        elif verdict or edition_augmentee(par_id[x], par_id[y], editions):
            parent[racine(x)] = racine(y)
    for paire in reunies:
        x, y = sorted(paire)
        if x in parent and y in parent:
            parent[racine(x)] = racine(y)

    groupes: dict[int, list[int]] = defaultdict(list)
    for e in editions:
        groupes[racine(e.id)].append(e.id)
    for ids in groupes.values():
        ids.sort()
        gros = [i for i in ids if len(par_id[i].pistes) >= 3]
        decide = any(frozenset((a, b)) in reunies for k, a in enumerate(ids) for b in ids[k + 1 :])
        meme_nom = all(
            meme_disque_edition(par_id[a].titre, par_id[b].titre)
            for k, a in enumerate(ids)
            for b in ids[k + 1 :]
        )
        cumule = (
            not decide
            and not meme_nom
            and not _recollee(ids, par_id)
            and any(
                not (par_id[a].pistes & par_id[b].pistes)
                for k, a in enumerate(gros)
                for b in gros[k + 1 :]
            )
        )
        if cumule:
            out.a_trancher.append(ids)
            out.projets.extend([i] for i in ids)
        else:
            out.projets.append(ids)
    out.projets.sort()
    return out


@dataclass(frozen=True)
class CasDeProjet:
    """Un regroupement que les règles ne tranchent pas : au panneau « même
    projet ? » (décision utilisateur 2026-11-20)."""

    editions: tuple[int, ...]
    motif: str


def cas_a_trancher(editions: list[Edition], regroupement: Regroupement) -> list[CasDeProjet]:
    """PUR. Ce qui reste à l'humain après `regrouper` (mesuré sur la base le
    2026-11-20 : ~13 groupes, ~22 + ~69 paires) :

    - un groupe recollé par une édition CUMULÉE (« Abysses & Ivresse ») ;
    - deux éditions au même nom de disque, ≥ 2 fiches communes, mais moins de
      80 % de la plus petite (« Chambre 140 » hors suites, éditions
      internationales) ;
    - deux éditions aux noms différents qui partagent ≥ 3 fiches et ≥ 80 % de
      la plus petite (doublons d'édition legacy / Deezer, « HHHH » / « HHHH² »).

    Jamais : deux éditions déjà du même projet, un single, un live contre un
    studio, une compilation, une apparition contre un disque de l'artiste, une
    suite, un coffret contre l'un de ses disques, un maxi contre son album, une
    version (instrumental, remix…) contre son original."""
    par_id = {e.id: e for e in editions}
    projet_de = {i: k for k, ids in enumerate(regroupement.projets) for i in ids}
    cas = [
        CasDeProjet(tuple(ids), "plusieurs disques recollés par une édition qui les cumule")
        for ids in regroupement.a_trancher
    ]
    suites = {frozenset(p) for p in regroupement.suites}
    par_piste: dict[int, list[int]] = defaultdict(list)
    for e in editions:
        for t in e.pistes:
            par_piste[t].append(e.id)
    communes: dict[tuple[int, int], int] = defaultdict(int)
    for ids in par_piste.values():
        ids = sorted(ids)
        for i, x in enumerate(ids):
            for y in ids[i + 1 :]:
                communes[(x, y)] += 1
    deja = {i for c in cas for i in c.editions}
    for (x, y), n in sorted(communes.items()):
        a, b = par_id[x], par_id[y]
        if projet_de.get(x) == projet_de.get(y) or frozenset((x, y)) in suites:
            continue
        if x in deja and y in deja or a.scope != b.scope or _jamais_ensemble(a, b):
            continue
        petite, grande = sorted((a, b), key=lambda e: len(e.pistes))
        if _coffret(petite, grande, editions) or _maxi(petite, grande):
            continue
        # Une version du disque (instrumental, remix…) est un autre projet
        # (décision utilisateur 2026-11-25).
        if _autre_version(a, b):
            continue
        petite = len(petite.pistes)
        if n >= 2 and meme_disque(a.titre, b.titre) and memes_parties_de_disque(a.titre, b.titre):
            cas.append(
                CasDeProjet(
                    (x, y), f"même disque, {n} fiches communes sur {petite} : même projet ?"
                )
            )
        elif n >= 3 and n >= PART_COMMUNE * petite and not meme_disque(a.titre, b.titre):
            cas.append(
                CasDeProjet(
                    (x, y), f"titres différents, {n} fiches communes sur {petite} : même projet ?"
                )
            )
    return cas


def _augmente_une_autre(e: Edition, editions: list[Edition]) -> bool:
    """`e` est l'édition augmentée d'une autre du groupe, sous un autre nom : un
    disque qu'elle contient et qui en fait au moins la moitié (« Enna Boost »,
    mal datée, n'est pas la base d'« Enna ») — jamais d'un relevé partiel."""
    return any(
        x.id != e.id
        and _contenue(x, e)
        and 2 * len(x.pistes) >= len(e.pistes)
        and 1.15 * len(x.pistes) < len(e.pistes)
        and not meme_disque_edition(x.titre, e.titre)
        for x in editions
    )


def edition_de_reference(editions: list[Edition]) -> int:
    """PUR. L'édition de BASE, qui donne son titre au projet : pas live, sans
    marqueur d'édition augmentée au titre, ni augmentation d'un autre disque du
    groupe (« (Edition Collector) » datée comme l'original, « Enna Boost » mal
    datée), puis la plus ancienne, à date
    connue d'abord ; à égalité, le plus petit ID."""
    return min(
        editions,
        key=lambda e: (
            e.live is True,
            bool(_EDITION_AUGMENTEE.search(e.titre) or _EDITION_BONUS.search(e.titre)),
            _augmente_une_autre(e, editions),
            not e.date,
            e.date or "",
            e.id,
        ),
    ).id


#: Les nombres d'un nom de disque (« Vol. 2 », « 3 », « 1st », « CD 2 ») : deux
#: éditions d'apparition aux nombres différents sont deux disques.
_NOMBRES_DU_NOM = re.compile(r"\b(\d+|1st|2nd|3rd|\d+th|cd\s*\d)\b", re.IGNORECASE)

#: Crédits qui ne nomment personne : compatibles avec tout crédit.
_CREDITS_ANONYMES = frozenset(
    {"", "various artists", "multi interpretes", "multi-interpretes", "artistes divers"}
)


#: Les marqueurs d'édition du verdict des apparitions : ceux d'une édition
#: augmentée, plus « Extended » et « Bonus » (décision utilisateur 2026-12-08).
#: À part de `_EDITION_AUGMENTEE`, qui sert aussi à la référence et aux coffrets.
_EDITION_D_APPARITION = re.compile(r"\b(extended|bonus)\b", re.IGNORECASE)


def _marquee(titre: str) -> bool:
    return bool(_EDITION_AUGMENTEE.search(titre) or _EDITION_D_APPARITION.search(titre))


def _signataires(credit: str | None) -> frozenset[str]:
    from src.utils.cert_normalize import normalize_text
    from src.utils.participation import _SEPARATEURS_DU_CREDIT

    return frozenset(
        n for n in (normalize_text(x) for x in _SEPARATEURS_DU_CREDIT.split(credit or "")) if n
    )


def credits_compatibles(a: str | None, b: str | None) -> bool:
    """PUR. Deux crédits d'édition peuvent-ils signer le même disque ? Oui s'ils
    sont égaux, si l'un est vide ou anonyme (« Various Artists »), ou si les
    signataires de l'un sont parmi ceux de l'autre (« Boîte noire & Ninho » /
    « Boîte noire »)."""
    from src.utils.cert_normalize import normalize_text

    if {normalize_text(a or "").lower(), normalize_text(b or "").lower()} & _CREDITS_ANONYMES:
        return True
    sa, sb = _signataires(a), _signataires(b)
    return not sa or not sb or sa <= sb or sb <= sa


def interpretes_etrangers(a: Edition, b: Edition) -> bool:
    """PUR. Les fiches des deux éditions nomment des interprètes, et pas un commun (« ¥$,
    Kanye West & Ty Dolla $ign » et « Ty Dolla $ign » le sont). Une édition muette ne
    prouve rien."""
    return bool(a.interpretes and b.interpretes) and not any(
        meme_personne(x, y) for x in a.interpretes for y in b.interpretes
    )


def verdict_d_apparitions(
    a: Edition, b: Edition, credit_a: str | None, credit_b: str | None, *, hote_en_base: bool
) -> bool | None:
    """PUR. Deux éditions d'APPARITION au même nom de disque, sans morceau commun
    (la page d'un membre ne voit que ses fiches) : même disque (True), deux
    disques (False) ou indécidable (None, au panneau « même projet ? »).
    Décidable par règle autant en acceptation qu'en refus (décision utilisateur
    2026-12-08) :

    - pas le même nom (`meme_disque_edition`), ou paire interdite
      (`_jamais_ensemble`) → deux disques ;
    - l'hôte est en base → c'est son regroupement qui fait foi
      (`projets_en_base.reunies_par_l_hote`), la règle n'a rien à dire ;
    - crédits incompatibles (`credits_compatibles`) → deux disques ;
    - aucun interprète commun → deux disques (décision utilisateur 2026-12-26) : deux
      reprises du même titre, « God's Plan » par William Singe et par Fame on Fire, ou
      deux « Spotify Singles » ;
    - années différentes : le marqueur d'édition (« Deluxe », « 25th
      Anniversary », « Extended », « Bonus ») sur la plus RÉCENTE seule → même disque (une réédition,
      ce que le juge de l'hôte réunirait sur les titres) ; marqueur sur la plus
      ancienne, ou des deux côtés → indécidable ; sans marqueur → deux disques ;
    - une année inconnue : le nom nu d'un côté, un marqueur de l'autre → même
      disque ; sinon indécidable ;
    - même année, autres nombres au nom → deux disques ; sinon le même.
    Décisions utilisateur 2026-12-08 (A : réédition plus récente ; B : date
    manquante)."""
    if not meme_disque_edition(a.titre, b.titre) or _jamais_ensemble(a, b):
        return False
    if hote_en_base or not credits_compatibles(credit_a, credit_b):
        return False
    if interpretes_etrangers(a, b):
        return False

    def nombres(t: str) -> set[str]:
        return {re.sub(r"\s+", "", m.lower()) for m in _NOMBRES_DU_NOM.findall(t)}

    def _sans_groupe(t: str) -> str:
        return t.split("(")[0].split("[")[0]

    ma, mb = _marquee(a.titre), _marquee(b.titre)
    # Une réédition : les nombres comptent hors parenthèses (« (20th Anniversary) »).
    reedition = ma != mb and nombres(_sans_groupe(a.titre)) == nombres(_sans_groupe(b.titre))
    da, db = (a.date or "")[:10], (b.date or "")[:10]
    if not da or not db:
        return True if reedition else None
    if da[:4] != db[:4]:
        if reedition and (mb if da < db else ma):
            return True
        return None if ma or mb else False
    return nombres(a.titre) == nombres(b.titre)
