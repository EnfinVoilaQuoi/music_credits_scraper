"""Normalisation des noms de crédits (producteurs, feats…) pour le regroupement.

Fonctions **pures** (aucun état, aucune DB), pensées pour le graphe de
graphe de collaborations (consommateur externe). Deux niveaux :

- `display_name(name)` : nettoyage **léger** pour l'affichage — retire les
  caractères invisibles et le suffixe Genius « (Producer) », normalise les
  espaces, mais **garde casse, accents et apostrophes** (le nom reste lisible).
- `identity_key(name)` : clé de **regroupement agressive** — deux graphies du
  même producteur doivent donner la même clé (fusion des nœuds). Dérive de
  `display_name`, puis normalise apostrophes → NFD sans marques combinantes
  (garde les lettres de base, contrairement à `title_matching` NFKD+ascii-ignore
  qui détruit les caractères non-latins) → casefold.

Ne PAS confondre avec `cert_normalize.normalize_text` (majuscules ASCII, dédié
aux titres de certifs) ni avec `title_matching` (rapprochement de titres).
Golden master : `tests/test_credit_normalize.py`.
"""

import re
import unicodedata
from functools import lru_cache

from src.utils.title_matching import developper_ligatures

# Caractères Unicode invisibles rencontrés en DB (un `.strip()` ne les attrape
# pas) : zero-width space / non-joiner / joiner, word joiner, BOM.
_INVISIBLE = "​‌‍⁠﻿"
_INVISIBLE_TABLE = {ord(ch): None for ch in _INVISIBLE}

# Suffixe ajouté par Genius sur les crédits producteur : « Kalim (Producer) »,
# « Arty (Beatmaker) » (même rôle, décision utilisateur 2026-12-02 : YouTube
# écrit « Arty », la page Genius « Arty (Beatmaker) »).
# Ancré en fin de chaîne, insensible à la casse.
_PRODUCER_SUFFIX_RE = re.compile(r"\s*\(\s*(?:producer|beatmaker)\s*\)\s*$", re.IGNORECASE)

# Suffixe de désambiguïsation régionale Genius : « Lucci' (FRA) », « X (UK) ».
# 2-4 lettres MAJUSCULES uniquement (pas re.I : un vrai nom entre parenthèses
# reste minuscule/mixte et ne doit pas sauter).
_REGION_SUFFIX_RE = re.compile(r"\s*\(\s*[A-Z]{2,4}\s*\)\s*$")

# Suffixe de désambiguïsation Discogs : « Equus (2) », « Jesse Jackson (10) »
# (7 659 lignes Discogs au 2026-12-18, recopiées par l'héritage et parfois par
# Genius ; ~258 paires de doublons avec la graphie Genius sans suffixe).
# Des chiffres seuls entre parenthèses, en fin de nom.
_DISCOGS_SUFFIX_RE = re.compile(r"\s+\(\d+\)\s*$")

# Apostrophes / accents isolés → apostrophe droite (même parti pris que
# `cert_normalize`) : ‘ ’ ` ´ sont autant de graphies du même caractère.
_APOSTROPHE_TABLE = {
    ord("‘"): "'",  # ‘ guillemet-apostrophe ouvrant
    ord("’"): "'",  # ’ guillemet-apostrophe fermant (le plus fréquent)
    ord("`"): "'",  # ` accent grave / backtick
    ord("´"): "'",  # ´ accent aigu isolé
}


def display_name(name: str | None) -> str:
    """Nettoyage léger pour l'affichage (garde casse, accents, apostrophes).

    Retire les caractères invisibles, les suffixes Genius ` (Producer)`, ` (Beatmaker)` et
    ` (FRA)`/` (UK)`… (désambiguïsation régionale), le numéro Discogs ` (2)`
    (désambiguïsation d'homonymes), et normalise les espaces
    (y compris insécables) en une seule espace.
    """
    if not name:
        return ""
    text = name.translate(_INVISIBLE_TABLE)
    text = re.sub(r"\s+", " ", text).strip()
    text = _PRODUCER_SUFFIX_RE.sub("", text).strip()
    text = _REGION_SUFFIX_RE.sub("", text).strip()
    sans_numero = _DISCOGS_SUFFIX_RE.sub("", text).strip()
    return sans_numero or text


@lru_cache(maxsize=1 << 16)
def identity_key(name: str | None) -> str:
    """Clé de regroupement agressive : deux graphies du même nom → même clé.

    `display_name` puis apostrophes normalisées → NFD sans marques combinantes
    (les accents tombent, `é` → `e`, mais les lettres de base et les scripts
    non-latins survivent) → casefold. Vide si `name` est vide.
    """
    text = display_name(name)
    if not text:
        return ""
    # Une ligature n'est pas un accent : « Yung Cœur » et « Yung Coeur » faisaient deux
    # personnes sur 33 fiches (S1, 2026-12-25).
    text = developper_ligatures(text.translate(_APOSTROPHE_TABLE))
    text = unicodedata.normalize("NFD", text)
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    return text.casefold()


def cle_de_doublon(
    name: str | None,
    role: str | None = None,
    source: str | None = None,
    artiste: str | None = None,
) -> str:
    """Clé « même personne » d'un crédit sur UN morceau : `identity_key` sans
    ponctuation ni espaces (lettres et chiffres seuls, tous scripts).

    Plus lâche que `identity_key`, qui reste la clé du graphe du studio : sur
    un seul morceau et un seul rôle, « Lucci » = « Lucci’ (FRA) », « Babz
    Beats » = « Babzbeats », « Shurik'n » = « Shurik’n » (mesuré le 2026-11-03 :
    55 crédits YouTube doublaient ainsi un crédit déjà là). Vide si le nom n'a
    ni lettre ni chiffre.

    Les graphies qu'aucune lettre ne réunit (« Shiruken » / « Shiruken Music »)
    se décident à la main dans `data/corrections/graphies.json`
    (`graphies_personnes`, 2026-12-14) : deux noms d'une même entrée ont la
    clé de la graphie gardée — pour `role`, la `source` de la ligne et
    l'`artiste` de la fiche si l'entrée est limitée à des rôles, des sources
    ou des artistes."""
    from src.utils.graphies_personnes import cle_de_personne

    return cle_de_personne(name, role, source, artiste)


def _lettres(name: str | None) -> str:
    """La clé de doublon sans les décisions humaines : lettres et chiffres."""
    return "".join(ch for ch in identity_key(name) if ch.isalnum())


#: Nom public de `_lettres` (juges des ID Genius de personne, e74).
cle_de_lettres = _lettres


def _cle(credit, artiste: str | None) -> str:
    """`cle_de_doublon` d'un crédit, avec son rôle et sa source."""
    return cle_de_doublon(credit.name, _role(credit), credit.source, artiste)


#: Sources des crédits lus dans une description YouTube : ils ne s'AJOUTENT
#: qu'à ce que la fiche n'a pas déjà (`services.credits._phase_youtube`).
SOURCES_YOUTUBE = ("youtube_topic", "youtube_clip")


def credits_youtube_en_double(credits, artiste: str | None = None) -> list:
    """Les crédits YouTube qui redisent un crédit déjà porté (même rôle, même
    `cle_de_doublon`) : par une autre source, ou par une ligne YouTube qui les
    précède. Le juge commun de l'écrivain, de l'audit (`credit_doublon`) et de
    la réparation (`scripts/retirer_credits_youtube_doublons.py`)."""
    vus = {
        (_cle(c, artiste), role_et_libelle(c))
        for c in credits
        if c.source not in SOURCES_YOUTUBE and _cle(c, artiste)
    }
    # Deux homonymes (deux ID Genius) au même rôle et à la même clé : rien ne
    # dit lequel la description nomme, la ligne YouTube reste (e74).
    ids: dict[tuple, set[int]] = {}
    for c in credits:
        if gid := _id_genius(c):
            ids.setdefault((_cle(c, artiste), role_et_libelle(c)), set()).add(gid)
    en_double = []
    for c in credits:
        if c.source not in SOURCES_YOUTUBE:
            continue
        cle = (_cle(c, artiste), role_et_libelle(c))
        if len(ids.get(cle, ())) > 1:
            continue
        if cle in vus:
            en_double.append(c)
        else:
            vus.add(cle)
    return en_double


def graphies_a_fondre(credits, artiste: str | None = None) -> list[tuple]:
    """Les crédits d'UN morceau à réunir en une ligne : `[(gagnant, perdants)]`
    (décision utilisateur 2026-11-25). Le groupe est celui de
    `credits_sous_deux_graphies`, sauf :

    - une même source y donne deux noms (« Manny » / « Manny (FRA) » sur la même
      page) : elle les distingue, rien ne dit qu'ils sont un ;
    - tout est hérité : l'original se fond, l'héritage se recalcule.

    Le gagnant est la ligne que donne la source la plus forte (la page Genius
    d'abord) ; un héritage cède la place à une source directe. Une décision
    HUMAINE (`data/corrections/graphies.json`) passe avant : la ligne à la
    graphie gardée gagne, et une source qui donne deux noms de l'entrée ne la
    défait pas. Juge unique des écrivains, de l'audit (`credit_doublon`) et du
    rattrapage. PUR (le fichier est lu une fois par processus)."""
    from src.utils.credit_sources import promue
    from src.utils.graphies_personnes import personne_de
    from src.utils.version_heritage import est_herite

    rendus = []
    for groupe in credits_sous_deux_graphies(credits, artiste):
        directs = [c for c in groupe if not est_herite(c.source)]
        if not directs:
            continue
        decidee = next(
            (
                p
                for c in groupe
                if (p := personne_de(c.name, _role(c), c.source, artiste))
                and len({_lettres(x.name) for x in groupe}) > 1
            ),
            None,
        )
        noms: dict[str, set[str]] = {}
        for c in directs:
            for s in c.sources:
                noms.setdefault(s, set()).add(c.nom_selon(s))
        if decidee is None and any(len(n) > 1 for n in noms.values()):
            continue
        tete = promue(noms)
        nom = decidee.garder if decidee else next(iter(noms[tete]))
        gagnant = next((c for c in directs if c.name == nom), None) or next(
            (c for c in directs if tete in c.sources), directs[0]
        )
        rendus.append((gagnant, [c for c in groupe if c is not gagnant]))
    partis = {id(p) for _g, ps in rendus for p in ps}
    return rendus + _youtube_a_fondre(credits, partis, artiste)


def graphies_a_renommer(credits, artiste: str | None = None) -> list[tuple]:
    """`[(crédit, graphie gardée)]` : les lignes d'UN morceau écrites sous une
    graphie qu'une décision humaine remplace (`data/corrections/graphies.json` :
    « Shiruken » → « Shiruken Music »). L'écrivain les renomme et garde la
    graphie de la source dans `credits.graphies` (`credit_sources.renommer`).
    PUR."""
    from src.utils.graphies_personnes import graphie_gardee

    rendus = []
    for c in credits:
        garder = graphie_gardee(c.name, _role(c), c.source, artiste)
        if garder:
            rendus.append((c, garder))
    return rendus


def _youtube_a_fondre(credits, partis: set[int], artiste: str | None = None) -> list[tuple]:
    """Les crédits YouTube qui redisent un crédit déjà porté
    (`credits_youtube_en_double`), fondus dans ce crédit — d'une autre source
    d'abord, sinon la ligne YouTube qui les précède. L'écrivain YouTube ne les
    ajoute pas, mais une source arrivée APRÈS eux les laissait en double :
    Genius bloqué par Cloudflare du 2026-11-29 au 2026-12-02, sa page relue
    ensuite a posé « b4u » à côté du « B4U » d'une chaîne Topic (Drake « Q&A »,
    DA Uzi « Demain »)."""
    rendus: dict[int, tuple] = {}
    place = {id(c): i for i, c in enumerate(credits)}
    for p in credits_youtube_en_double(credits, artiste):
        if id(p) in partis:
            continue
        cle = (_cle(p, artiste), role_et_libelle(p))
        porteurs = [
            c
            for c in credits
            if c is not p and id(c) not in partis and (_cle(c, artiste), role_et_libelle(c)) == cle
        ]
        cible = next((c for c in porteurs if c.source not in SOURCES_YOUTUBE), None) or next(
            (c for c in porteurs if place[id(c)] < place[id(p)]), None
        )
        if cible is None:
            continue
        rendus.setdefault(id(cible), (cible, []))[1].append(p)
        partis.add(id(p))
    return list(rendus.values())


#: Sépare la clé d'affichage et l'ID Genius dans la clé d'un homonyme.
SEPARATEUR_D_ID = "~"


def cles_des_homonymes(tracks) -> dict[tuple[str, int], str]:
    """`{(identity_key, ID Genius): clé}` des personnes que `identity_key`
    confond parmi les crédits de `tracks` (e74, décision utilisateur
    2026-12-18) : « Proof (FRA) » 181338 / « Proof » 1333, « Lucci (LTF) » /
    « Lucci » d'une chaîne Topic. Le nom affiché ne les distingue pas (les
    suffixes de Genius ne s'affichent pas) : seul l'ID le fait.

    La personne la plus créditée de la clé (à égalité, le plus petit ID) GARDE
    la clé d'affichage — les réglages mémorisés par clé (placements, choix)
    restent les siens, et un crédit SANS ID y reste aussi ; chaque autre ID
    reçoit `identity_key + "~" + ID`. Seuls ceux-là sont rendus. PUR."""
    comptes: dict[str, dict[int, int]] = {}
    for track in tracks:
        for c in track.credits:
            gid = _id_genius(c)
            cle = identity_key(c.name)
            if gid and cle:
                par_id = comptes.setdefault(cle, {})
                par_id[gid] = par_id.get(gid, 0) + 1
    rendus = {}
    for cle, par_id in comptes.items():
        if len(par_id) < 2:
            continue
        gardien = min(par_id, key=lambda g: (-par_id[g], g))
        for gid in par_id:
            if gid != gardien:
                rendus[(cle, gid)] = f"{cle}{SEPARATEUR_D_ID}{gid}"
    return rendus


def cle_du_credit(credit, homonymes: dict[tuple[str, int], str]) -> str:
    """La clé de la personne d'un crédit : `identity_key`, sauf pour un
    homonyme que `cles_des_homonymes` sépare. PUR."""
    cle = identity_key(credit.name)
    return homonymes.get((cle, _id_genius(credit)), cle)


def cles_fondues(tracks) -> dict[str, str]:
    """`identity_key` → `identity_key` retenue, pour les graphies d'UNE personne
    que le juge `credits_sous_deux_graphies` réunit sur un MÊME morceau
    (« Al Tarba » de Discogs / « Al’Tarba » de Genius). Le graphe du studio
    gardait deux nœuds — une fausse collaboration de la personne avec
    elle-même sur 22 fiches de production, 16 chez Swift Guad (2026-11-14).
    Jamais par la seule ressemblance de deux noms sur deux morceaux : sur la
    base entière, 139 paires n'ont aucune preuve sur un même morceau. La clé
    retenue est la plus fréquente parmi les crédits de `tracks`, à égalité la
    première dans l'ordre ; seules les clés à fondre sont rendues. Une décision
    humaine (`data/corrections/graphies.json`) est une preuve sur le morceau où
    une ligne la vérifie (rôle, source, artiste de la fiche), et sa graphie
    gardée est la clé retenue (2026-12-14). La fusion des clés vaut ensuite
    pour tout le graphe, comme celle de toute preuve. PUR."""
    from src.utils.graphies_personnes import personne_de

    parent: dict[str, str] = {}

    def racine(k: str) -> str:
        while parent.get(k, k) != k:
            k = parent[k]
        return k

    frequence: dict[str, int] = {}
    gardees: list[tuple[str, str]] = []
    # Un homonyme séparé (`cles_des_homonymes`) n'apporte aucune preuve à la
    # clé d'affichage qu'il ne porte plus : ses graphies ne sont pas celles de
    # la personne qui la garde.
    tracks = list(tracks)
    homonymes = cles_des_homonymes(tracks)
    for track in tracks:
        artiste = track.artist.name if track.artist else None
        credits = [
            c for c in track.credits if (identity_key(c.name), _id_genius(c)) not in homonymes
        ]
        for c in credits:
            for nom in c.noms:
                k = identity_key(nom)
                if k:
                    frequence[k] = frequence.get(k, 0) + 1
        # La preuve d'une même personne : deux lignes, ou une ligne qui garde la
        # graphie de ses autres sources (e71, `Credit.graphies`).
        preuves = [[c.name for c in g] for g in credits_sous_deux_graphies(credits)]
        preuves += [c.noms for c in credits if len(c.noms) > 1]
        for c in credits:
            for s in c.sources:
                nom = c.nom_selon(s)
                p = personne_de(nom, _role(c), s, artiste)
                if p and identity_key(nom) != identity_key(p.garder):
                    preuves.append([nom, p.garder])
                    gardees.append((identity_key(nom), identity_key(p.garder)))
        for noms in preuves:
            cles = sorted({identity_key(n) for n in noms} - {""})
            for k in cles[1:]:
                a, b = racine(cles[0]), racine(k)
                if a != b:
                    parent[max(a, b)] = min(a, b)
    imposees = {racine(k): garde for k, garde in gardees}
    classes: dict[str, list[str]] = {}
    for k in parent:
        classes.setdefault(racine(k), []).append(k)
    for r, membres in list(classes.items()):
        if r not in membres:
            membres.append(r)
    fondues = {}
    for r, membres in classes.items():
        retenue = imposees.get(r) or min(membres, key=lambda k: (-frequence.get(k, 0), k))
        for k in membres:
            if k != retenue:
                fondues[k] = retenue
    return fondues


def _role(credit) -> str:
    role = credit.role
    return role if isinstance(role, str) else role.value


def role_et_libelle(credit) -> str:
    """Le rôle, avec son libellé pour un « Other » : « Recorder » et « Sound
    Designer » d'une même personne sont deux rôles, comme dans la clé de la
    table. Sans lui, la sauvegarde fondait le second (2026-12-23)."""
    role = _role(credit)
    if role == "Other" and credit.role_detail:
        return f"{role}|{credit.role_detail.lower()}"
    return role


def _region(name: str | None) -> str | None:
    """Le suffixe régional de Genius (« FRA », « USA ») d'un nom, ou None."""
    trouve = _REGION_SUFFIX_RE.search((name or "").strip())
    return trouve.group(0).strip(" ()").upper() if trouve else None


def credits_sous_deux_graphies(credits, artiste: str | None = None) -> list[list]:
    """Le même crédit sur UN morceau sous plusieurs graphies, TOUTES sources
    (« Eric Chevet » de Discogs / « Éric Chevet » de Genius, « JeanJass » /
    « Jean Jass ») : groupes de crédits au même rôle, même détail de rôle et
    même `cle_de_doublon`, aux noms bruts différents. Généralise le juge des
    crédits YouTube (`credits_youtube_en_double`, dont les lignes restent à
    l'invariant `credit_doublon`). Deux suffixes régionaux différents sont
    deux personnes (« M.A.T (FRA) » / « M.A.T. (USA) »). Mesuré le
    2026-11-10 : 735 groupes, discogs + genius pour 619."""
    groupes: dict[tuple, list] = {}
    for c in credits:
        cle = _cle(c, artiste)
        if cle and c.source not in SOURCES_YOUTUBE:
            groupes.setdefault((cle, _role(c), c.role_detail or ""), []).append(c)
    rendus = []
    for groupe in groupes.values():
        if len({c.name for c in groupe}) < 2:
            continue
        if len({r for r in (_region(c.name) for c in groupe) if r}) > 1:
            continue
        if len(ids_genius(groupe)) > 1:
            continue
        rendus.append(groupe)
    return rendus


def ids_genius(credits) -> set[int]:
    """Les ID Genius de personne (`Credit.genius_artist_id`, e74) que portent
    ces crédits. Deux ID différents sont deux PERSONNES : aucun juge des
    graphies ne les fond, ni une décision humaine de `graphies.json`, qui
    réunit des graphies, pas des homonymes (décision utilisateur 2026-12-18)."""
    return {gid for c in credits if (gid := _id_genius(c))}


def _id_genius(credit) -> int | None:
    """L'ID Genius de personne d'un crédit. Ces juges lisent aussi des lignes qui
    ne sont pas des `Credit` (`Ligne` des scripts de réparation, objets du
    studio) : sans l'attribut, l'ID est inconnu. Deux profils Genius qu'une
    décision dit d'une même personne (`profils_genius`) rendent le même ID."""
    from src.utils.profils_genius import canonique

    return canonique(getattr(credit, "genius_artist_id", None))
