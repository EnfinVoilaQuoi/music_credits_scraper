"""Deux fiches, deux ID Spotify, UN compteur : Spotify cumule les écoutes.

Constats utilisateur du 2026-10-27 : Spotify montre le même compteur pour les
parutions d'un même enregistrement (« Coldest Winter » sur l'album et sur le
best-of), et parfois pour une version proche (« The Corner » et son
instrumental, « Keep My Spirit Alive » et « pt 2 », 98 % de paroles communes
mais deux ISRC). Les deux ID sont justes ; seul le compteur, lu sur chacun,
entre deux fois dans les totaux de l'artiste.

Deux lectures prises à des dates différentes ne sont pas égales : on juge la
TRAJECTOIRE. La lecture de l'une, à sa date, doit tomber sur la courbe de
l'autre au rythme quotidien que donne Kworb (± 1,5 jour : Spotify compte par
paliers) ; sans rythme connu, il faut l'égalité exacte à moins de 2 jours.
Garde contre le hasard : les titres sont parents (le titre principal de
l'un, mots entiers, dans celui de l'autre) et le compteur est au-dessus du
plancher Kworb.

Une ÉGALITÉ EXACTE se passe de parenté et de rythme (décision utilisateur
2026-12-24) : deux lectures du lecteur web à moins de 14 jours, au même nombre
à l'unité (« Purple Hills » / « Purple Pills », 245 330 400). 29 partages déjà
décidés sur 37 comparables, et 21 paires que la courbe ne voyait pas. Seuls des
titres sans aucun rapport restent à l'humain : un des deux ID est douteux.

Le compteur va ensuite à UNE fiche, par ordre : l'original quand toutes les
autres en sont des versions (décision utilisateur 2026-12-25 : « HUMBLE. » était
vide, ses 3 milliards comptés sur « HUMBLE. (Mixed) »), puis celle que Kworb a
rattachée (2026-10-27 : il ne liste qu'un ID par compteur partagé), puis la page
principale (titre de l'original, avec paroles, première parution). Module PUR.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date, datetime
from difflib import SequenceMatcher

from src.utils.duree_youtube import segment_de_dj_mix
from src.utils.title_matching import contains_as_words, normalize_title, strip_featuring
from src.utils.version_descriptors import (
    porte_une_version,
    premiere_partie,
    rendition_instrumentale,
)

#: Spotify ne met pas ses compteurs à jour en continu : un écart d'un jour et
#: demi d'écoutes entre deux lectures reste « la même courbe ».
TOLERANCE_JOURS = 1.5
#: Sans rythme quotidien connu : égalité exacte, lue à moins de ce délai.
DELAI_EGALITE_JOURS = 2
#: Plancher Kworb : en dessous, deux compteurs égaux peuvent être un hasard
#: (« DON'T KILL THE PARTY (Sped Up) » / « Unbreakable (Live) », 49 207).
PLANCHER = 100_000
#: Fenêtre de recherche des paires : deux compteurs lus à quelques semaines
#: d'écart restent à 5 % l'un de l'autre ; `meme_compteur` juge ensuite. Vaut
#: aussi pour une égalité exacte : au-delà, Kworb compte deux morceaux (« Deuces
#: (Remix) » 22,8 M / 17,6 M) ou l'égalité est un hasard (Caballero « NEW » /
#: « Gambinos », 1 017 993 lus à des jours différents, 2026-12-24).
FENETRE_COMPTEUR = 1.05

_PARENTHESE = re.compile(r"[\(\[]")


def lectures(observations: Iterable) -> list[tuple[int, datetime]]:
    """`[(compteur, lu le)]` d'une fiche : ses observations `spotify_streams`."""
    sortie = []
    for o in observations or ():
        if o.field != "spotify_streams" or o.value is None or o.seen_at is None:
            continue
        try:
            valeur = int(o.value)
        except (TypeError, ValueError):
            continue
        vu = (
            o.seen_at if isinstance(o.seen_at, datetime) else datetime.fromisoformat(str(o.seen_at))
        )
        sortie.append((valeur, vu.replace(tzinfo=None)))
    return sortie


def meme_compteur(a: Sequence, b: Sequence, rythme: int | None) -> bool:
    """PUR. Toutes les lectures de `a` et de `b` sont-elles sur UNE courbe ?"""
    if not a or not b:
        return False
    if min(v for v, _ in (*a, *b)) < PLANCHER:
        return False
    for va, ta in a:
        for vb, tb in b:
            jours = (tb - ta).total_seconds() / 86400
            if rythme:
                if abs((vb - va) - rythme * jours) > TOLERANCE_JOURS * rythme:
                    return False
            elif vb != va or abs(jours) > DELAI_EGALITE_JOURS:
                return False
    return True


#: Deux lectures du lecteur web prises à moins de ce délai se comparent…
DELAI_SEPARATION_JOURS = 14
#: … et disent deux compteurs quand elles s'écartent de plus de cette part.
ECART_SEPARATION = 0.10


def compteurs_separes(a: tuple | None, b: tuple | None) -> bool | None:
    """PUR. Spotify a-t-il SÉPARÉ deux compteurs qu'il additionnait ? `a`, `b` :
    `(compteur, lu le)`. None : les lectures ne se comparent pas (manquantes, ou
    trop éloignées dans le temps). « Back Like That » et son remix : 24,2 M lus
    sur les deux en novembre 2026, 14,5 M et 10,0 M le 2026-12-22."""
    if not a or not b or abs((a[1] - b[1]).total_seconds()) > DELAI_SEPARATION_JOURS * 86400:
        return None
    return abs(a[0] - b[0]) > ECART_SEPARATION * max(a[0], b[0])


def paires_au_compteur_exact(lectures_web: Mapping[str, Sequence]) -> dict[frozenset, int]:
    """PUR. `{frozenset({id, id}): compteur}` : les ID Spotify dont deux lectures
    du lecteur web, prises à moins de `DELAI_SEPARATION_JOURS`, donnent le même
    nombre à l'unité (`PLANCHER` au moins). Pas ceux que Spotify a séparés
    depuis (`compteurs_separes` sur la dernière lecture de chacun). S'il y a
    plusieurs égalités, la plus haute. `lectures_web` : `{id: [(compteur, lu le)]}`."""
    par_valeur: dict[int, list] = defaultdict(list)
    for sid, lues in lectures_web.items():
        for valeur, lu in lues:
            if valeur >= PLANCHER:
                par_valeur[valeur].append((sid, lu))
    derniere = {s: max(lues, key=lambda x: x[1]) for s, lues in lectures_web.items() if lues}
    paires: dict[frozenset, int] = {}
    for valeur, lues in par_valeur.items():
        for i, (sa, ta) in enumerate(lues):
            for sb, tb in lues[i + 1 :]:
                if sa == sb or abs((ta - tb).total_seconds()) > DELAI_SEPARATION_JOURS * 86400:
                    continue
                if compteurs_separes(derniere[sa], derniere[sb]):
                    continue
                cle = frozenset((sa, sb))
                paires[cle] = max(valeur, paires.get(cle, 0))
    return paires


#: Au-dessous, deux morceaux d'un disque peuvent avoir le même compteur par hasard.
COMPTEUR_PARTAGE_MIN = 10_000


def compteurs_sans_doublon(compteurs: list[int]) -> list[int]:
    """PUR. Les compteurs des pistes d'un disque, chacun compté UNE fois.

    Spotify sert le même compteur à toutes les parutions d'un enregistrement :
    « Ms. Jackson » et « Ms. Jackson - Radio Mix », deux titres du même projet,
    additionnaient deux fois 1,73 Md (*Stankonia* : 4,71 Md au lieu de 2,48). Deux
    compteurs ÉGAUX À L'UNITÉ, à partir de `COMPTEUR_PARTAGE_MIN`, sont le même —
    mesuré le 2026-12-22 sur 1 283 projets : 72 égalités, 72 fois le même morceau
    (radio edit, remaster, censuré, bonus, instrumental, autre graphie)."""
    vus: set[int] = set()
    gardes = []
    for n in compteurs:
        if n >= COMPTEUR_PARTAGE_MIN:
            if n in vus:
                continue
            vus.add(n)
        gardes.append(n)
    return gardes


def _titre_principal(titre: str | None) -> str:
    return normalize_title(_PARENTHESE.split(titre or "", maxsplit=1)[0])


def titres_parents(a: str | None, b: str | None) -> bool:
    """PUR. « The Corner » / « The Corner (Last Poet Reprise) », « Keep My
    Spirit Alive » / « … pt 2 » : le titre principal de l'un, mots entiers,
    dans le titre de l'autre."""
    pa, pb = _titre_principal(a), _titre_principal(b)
    na, nb = normalize_title(a or ""), normalize_title(b or "")
    return bool(pa and pb) and (contains_as_words(pa, nb) or contains_as_words(pb, na))


def jumeaux(fiches: Iterable, lectures_web: Mapping[str, Sequence]) -> dict[str, set[str]]:
    """PUR. `{ID Spotify: {ID à lire en même temps}}` (idée utilisateur
    2026-12-24) : lus à des semaines d'écart, deux compteurs ne se comparent
    plus, et une séparation ne se voit pas (9 partages sur 45). Trois raisons :
    le compteur de l'une compte déjà sur l'autre (`Streams.compte_sur`) ; il a
    été lu égal à l'unité ; titres parents et totaux dans la fenêtre."""
    avec_id = [t for t in fiches if t.spotify_id]
    liens: dict[str, set[str]] = defaultdict(set)

    def lier(a: str, b: str) -> None:
        if a != b:
            liens[a].add(b)
            liens[b].add(a)

    par_titre = defaultdict(list)
    for t in avec_id:
        par_titre[t.title].append(t.spotify_id)
    for t in avec_id:
        for sid in par_titre[t.streams.compte_sur] if t.streams.compte_sur else ():
            lier(t.spotify_id, sid)
    comptees = sorted(
        (t for t in avec_id if (t.streams.spotify_streams or 0) >= PLANCHER),
        key=lambda t: t.streams.spotify_streams,
    )
    lues = {t.spotify_id: lectures_web.get(t.spotify_id, ()) for t in comptees}
    exacts = paires_au_compteur_exact(lues)
    for i, a in enumerate(comptees):
        for b in comptees[i + 1 :]:
            if b.streams.spotify_streams > a.streams.spotify_streams * FENETRE_COMPTEUR:
                break
            if a.genius_id and a.genius_id == b.genius_id:
                continue
            if frozenset((a.spotify_id, b.spotify_id)) in exacts or titres_parents(
                a.title, b.title
            ):
                lier(a.spotify_id, b.spotify_id)
    return dict(liens)


#: Un mot commun d'au moins tant de lettres, ou des titres proches à cette part :
#: assez pour ne plus croire à un ID posé sur le mauvais morceau. Large exprès :
#: la preuve est le compteur, pas le titre.
_LETTRES_MOT_COMMUN = 4
_TITRES_PROCHES = 0.6


def titres_sans_rapport(a: str | None, b: str | None) -> bool:
    """PUR. Rien ne rapproche les deux titres (Ideal J « Cash (Remix) » /
    « Attaque contre-attaque ») : à compteur égal, un des deux ID est douteux.
    « I'll Call B4 I Cum » / « I'll Call Before I Come », « Come On Everybody » /
    « Cum On Everybody », « Calypso I » / « II » ont un rapport."""
    if titres_parents(a, b):
        return False
    pa, pb = _titre_principal(a), _titre_principal(b)
    if any(len(m) >= _LETTRES_MOT_COMMUN for m in set(pa.split()) & set(pb.split())):
        return False
    return SequenceMatcher(None, pa, pb).ratio() < _TITRES_PROCHES


def _nb_mots(titre: str | None) -> int:
    return len(normalize_title(titre or "").split())


def _instrumental(page) -> bool:
    return bool(page.lyrics.instrumental) or rendition_instrumentale(page.title)


def _sortie(page) -> str | None:
    """La date de sortie sous sa forme canonique (« 2011 », « 2011-09 »,
    « 2011-09-01 », `dates.normaliser_observation`). La fiche la porte en
    CHAÎNE (« 2011-09-01 ») : n'accepter qu'un `date` rendait le critère
    « première parution » mort (« Come On Baby » 2011 / 2021, 2026-11-10)."""
    from src.utils.dates import normaliser_observation

    d = page.release_date
    if isinstance(d, date) and not isinstance(d, datetime):
        d = datetime(d.year, d.month, d.day)
    return normaliser_observation(d)


def _avant(a: str, b: str) -> bool:
    """`a` est STRICTEMENT antérieure à `b` : une date moins précise qui
    contient l'autre (« 2018 » / « 2018-05-14 ») n'est pas antérieure
    (`dates.la_plus_ancienne`)."""
    from src.utils.dates import completer

    return not (a.startswith(b) or b.startswith(a)) and completer(a) < completer(b)


#: Paroles Genius au moins aussi proches : une version proche (« Keep My
#: Spirit Alive » / « pt 2 » 0,98 ; mesuré le 2026-10-27, les versions proches
#: sont à 0,92-1,0, les autres paires à 0,01-0,69).
PAROLES_PROCHES = 0.9
#: … et au plus aussi proches : deux morceaux différents (les 7 paires du
#: 2026-10-27 hors versions : 0,01-0,39 ; « Tree » / « That Tree » 0,39 reste
#: à l'humain).
PAROLES_DIFFERENTES = 0.3


def version_proche(a, b, recouvrement: float | None) -> str | None:
    """PUR. Ce qui MONTRE que les deux fiches sont des versions proches d'un
    même morceau, dont Spotify peut partager le compteur ; None sinon. Deux
    paroles qui diffèrent disent plutôt qu'un des ID est celui de l'autre
    morceau (Diam's « Freestyle Dans ma bulle ») : c'est à l'humain."""
    if a.isrc and a.isrc == b.isrc:
        return "même ISRC"
    if _instrumental(a) != _instrumental(b) and titres_parents(a.title, b.title):
        return "l'une est l'instrumental de l'autre"
    if recouvrement is not None and recouvrement >= PAROLES_PROCHES:
        return f"paroles communes à {recouvrement:.0%}"
    return None


def _dite_version(page) -> bool:
    """Le titre dit que la fiche n'est pas l'original : une version, un segment de
    DJ mix, ou un groupe après le titre (« (Clean Radio Edit) », « (studio) »,
    « (From "Black Panther") »). Un invité entre parenthèses n'en est pas un."""
    titre = strip_featuring(page.title or "")
    return (
        porte_une_version(titre)
        or _instrumental(page)
        or segment_de_dj_mix(titre, page.album)
        or normalize_title(titre) != _titre_principal(titre)
    )


def original_des_versions(pages: Sequence) -> object | None:
    """PUR. La seule fiche au titre nu, quand toutes les autres sont des versions
    d'elle ; None sinon (deux versions, deux titres nus, titres sans parenté, ou
    deux parties : « A Week Ago, Part 2 » n'est pas l'original de « (Part 1) »)."""
    nues = [p for p in pages if not _dite_version(p)]
    if len(nues) != 1:
        return None
    (nue,) = nues
    titre = normalize_title(nue.title or "")
    autres = [p for p in pages if p is not nue]
    d_elle = all(
        _titre_principal(p.title) == titre
        or (porte_une_version(p.title) and titres_parents(nue.title, p.title))
        for p in autres
    )
    return nue if autres and d_elle else None


def page_du_compteur(
    pages: Sequence, rattachees_par_kworb: set, compte: Callable = lambda _page: True
) -> tuple[str, object] | None:
    """PUR. `(critère, page)` qui garde le compteur partagé ; None : l'humain.
    `rattachees_par_kworb` : les ID des fiches qui ont une lecture Kworb.
    `compte(page)` : la fiche entre-t-elle dans les totaux de l'artiste ? Un
    original où il n'est pas ne passe pas devant le remix où il est (Kanye,
    « Back Like That »)."""
    original = original_des_versions(pages)
    if original is not None and compte(original):
        return "original des versions", original
    kworb = [p for p in pages if p.id in rattachees_par_kworb]
    if len(kworb) == 1:
        return "rattachée par Kworb", kworb[0]
    # Original : sans descripteur de version lu, pas un instrumental, au titre
    # le plus court (« Keep My Spirit Alive » avant « … pt 2 »).
    sans_version = [p for p in pages if not porte_une_version(p.title) and not _instrumental(p)]
    if sans_version:
        court = min(_nb_mots(p.title) for p in sans_version)
        originaux = [p for p in sans_version if _nb_mots(p.title) == court]
        if len(originaux) == 1:
            return "titre de l'original", originaux[0]
    avec_paroles = [p for p in pages if not _instrumental(p)]
    if len(avec_paroles) == 1:
        return "avec paroles", avec_paroles[0]
    # Parties d'un même morceau : l'original est la première (The Game « A Week
    # Ago » Part 1 / Part 2, même disque, même compteur, 2026-11-03).
    if (i := premiere_partie([p.title for p in pages])) is not None:
        return "première partie", pages[i]
    sorties = [(s, p) for p in pages if (s := _sortie(p))]
    if len(sorties) == len(pages):
        retenues = [p for s, p in sorties if all(_avant(s, t) for t, q in sorties if q is not p)]
        if len(retenues) == 1:
            return "première parution", retenues[0]
    return None
