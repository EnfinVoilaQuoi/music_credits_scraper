"""Héritage transversal : ce qu'une VERSION reçoit de son morceau SOCLE (2026-09-21).

Une fiche de version (live, acoustique, radio edit, chopped & screwed…) n'a
pas de page Genius : elle naîtrait vide. Or des données ne changent PAS d'une
version à l'autre — les paroles d'un live sont celles de l'original, les
auteurs aussi, et un radio edit est le même enregistrement raccourci. Décision
utilisateur : « on ne remplit pas pour remplir, mais il y a des éléments qui ne
changent pas selon les versions ». La table est FERMÉE, une ligne par famille
de `version_descriptors` :

    famille                    paroles  écriture  production
    edition / remaster           oui      oui       oui    (même enregistrement)
    chopped / vitesse            oui      oui       oui    (effets sur le master)
    performance (live, acoust.)  oui      oui       NON    (autre prise)
    instrumental                 NON      oui       oui    (constat instrumental)
    a cappella                   oui      oui       NON*   (la voix seule)
    remix tiers / collab         NON      oui       NON    (le remixeur produit)
    démo / alternate / snippet   NON      NON       NON    (autre prise, autre équipe)
    reference                    NON      NON       NON    (chantée par un autre)
    reprise (relation cover_of)  oui      oui       NON    (autre artiste, autre prise)

* L'a cappella hérite de l'ENREGISTREMENT (ingénieurs d'enregistrement et
« Engineer », assistants et additionnels compris) : c'est la prise de voix même
de l'original. Ni producteurs, ni programmeurs, ni mixage ou mastering
(décision utilisateur du 2026-11-10, « Where They At (Acapella) » : GETOUT! et
IBØ ont enregistré la voix ; BoogzDaBeast et Dem Jointz ont fait le beat).

Démo, prise alternative et snippet : décision utilisateur du 2026-09-28 — une
démo n'était dans aucune ligne et retombait sur « edition » (paroles ET
production de l'original), alors que son texte diffère souvent. Depuis le
2026-10-09 ils n'héritent plus des AUTEURS non plus : ceux de la version finale
incluent souvent des gens arrivés après la démo (« Hurricane (Donda Demo) »
héritait de The Weeknd et Lil Baby). Une référence est l'œuvre d'un AUTRE
artiste pour celui-ci : elle n'hérite de rien. Le remix garde les auteurs : ceux
de l'original le sont aussi du remix (leur refrain, leur couplet y sont).

Règles d'écriture : UNION, jamais remplacement — un crédit ou des paroles que la
version porte déjà priment ; la provenance est EXPLICITE (`Credit.source =
"heritage"`, `lyrics.source = "heritage:<id du socle>"`) pour que l'écran dise
« hérité de l'original », jamais « Genius ». Les paroles SYNCHRONISÉES ne sont
jamais copiées (le timing diffère) ; ni les paroles entières sur un EXTRAIT
(`extrait_sans_les_paroles`). Module PUR.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cached_property

from src.models.track import _PRODUCER_ROLES, _WRITER_ROLES, Credit, CreditRole
from src.utils.duree_youtube import segment_de_dj_mix, trop_courte_pour_les_paroles
from src.utils.sources_par_id import CATALOGUES
from src.utils.title_matching import names_match_as_words
from src.utils.version_descriptors import Kind, parse_variant, titre_generique

SOURCE = "heritage"

_STUDIO_ROLES = frozenset(
    {
        CreditRole.MIXING_ENGINEER,
        CreditRole.MASTERING_ENGINEER,
        CreditRole.RECORDING_ENGINEER,
        CreditRole.ENGINEER,
        CreditRole.ASSISTANT_MIXING_ENGINEER,
        CreditRole.ASSISTANT_MASTERING_ENGINEER,
        CreditRole.ASSISTANT_RECORDING_ENGINEER,
        CreditRole.ASSISTANT_ENGINEER,
        CreditRole.ADDITIONAL_MIXING,
        CreditRole.ADDITIONAL_MASTERING,
        CreditRole.ADDITIONAL_RECORDING,
        CreditRole.ADDITIONAL_ENGINEERING,
        CreditRole.PROGRAMMER,
        CreditRole.DRUM_PROGRAMMER,
    }
)
_PRODUCTION = _PRODUCER_ROLES | _STUDIO_ROLES

#: Ceux qui ont ENREGISTRÉ la prise (une partie du studio) : ce qu'hérite une
#: a cappella, qui est la prise de voix de l'original (`Regle.enregistrement`).
_ENREGISTREMENT = frozenset(
    {
        CreditRole.RECORDING_ENGINEER,
        CreditRole.ASSISTANT_RECORDING_ENGINEER,
        CreditRole.ADDITIONAL_RECORDING,
        CreditRole.ENGINEER,
        CreditRole.ASSISTANT_ENGINEER,
        CreditRole.ADDITIONAL_ENGINEERING,
    }
)


@dataclass(frozen=True)
class Regle:
    paroles: bool
    ecriture: bool
    production: bool
    #: L'enregistrement seul, quand la production ne passe pas (a cappella).
    enregistrement: bool = False

    def transmet(self, role) -> bool:
        """Le rôle passe-t-il de l'original à la version ? Le seul juge, pour
        la pose (`heriter`) comme pour le recalcul (`heritage_sans_source`)."""
        return (
            (self.ecriture and role in _WRITER_ROLES)
            or (self.production and role in _PRODUCTION)
            or (self.enregistrement and role in _ENREGISTREMENT)
        )


#: Familles de rendition (`version_descriptors._FAMILLES_RENDITION`) et remix.
REGLES: dict[str, Regle] = {
    "edition": Regle(paroles=True, ecriture=True, production=True),
    # La même prise, autre minutage (edit, extended, mix DJ) : tout, sauf le
    # LRC (`lrc_garde.MEME_ENREGISTREMENT`).
    "montage": Regle(paroles=True, ecriture=True, production=True),
    "remaster": Regle(paroles=True, ecriture=True, production=True),
    "chopped": Regle(paroles=True, ecriture=True, production=True),
    "vitesse": Regle(paroles=True, ecriture=True, production=True),
    "performance": Regle(paroles=True, ecriture=True, production=False),
    "instrumental": Regle(paroles=False, ecriture=True, production=True),
    "a_cappella": Regle(paroles=True, ecriture=True, production=False, enregistrement=True),
    "remix_named": Regle(paroles=False, ecriture=True, production=False),
    "remix_bare": Regle(paroles=False, ecriture=True, production=False),
    "demo": Regle(paroles=False, ecriture=False, production=False),
    "alternate": Regle(paroles=False, ecriture=False, production=False),
    "snippet": Regle(paroles=False, ecriture=False, production=False),
    "reference": Regle(paroles=False, ecriture=False, production=False),
    # La page d'une REPRISE (relation Genius `cover_of`) : le même texte, les
    # mêmes auteurs, un autre enregistrement — jamais la production de
    # l'original, quel que soit son titre (« Heartless (Studio Version) » de
    # Kris Allen, rangée « edition » par son titre, héritait des 19 crédits de
    # production de Kanye ; 2026-11-10).
    "reprise": Regle(paroles=True, ecriture=True, production=False),
}


def est_reprise(relations) -> bool:
    """PUR. La page se dit REPRISE d'un autre morceau (relation Genius
    `cover_of`). `relations` : la liste `Track.relationships`, ou la colonne
    JSON telle quelle."""
    if isinstance(relations, str):
        import json

        try:
            relations = json.loads(relations or "[]")
        except ValueError:
            return False
    return any(isinstance(r, dict) and r.get("type") == "cover_of" for r in relations or ())


def famille_de_fiche(titre: str | None, relations) -> str | None:
    """La famille d'héritage d'une FICHE : celle de son titre, sauf une reprise
    (`est_reprise`), qui est toujours « reprise » quand son titre est une
    version. Le seul point qui décide pour `heriter` et pour l'audit."""
    famille = famille_de(titre or "")
    if famille is not None and est_reprise(relations):
        return "reprise"
    return famille


#: Un GROUPE du titre (parenthèses, crochets, ou segment après « - ») qui dit
#: « instrumental » : « (Instru) », « (Version Instrumentale) », « (Instrumental
#: - BTB Version) » — ce dernier rangé « edition » par `parse_variant`.
_SANS_VOIX = re.compile(
    r"[\(\[][^\)\]]*\binstru(?:mental|mentale|mentaux)?\b[^\)\]]*[\)\]]"
    r"|\s[-–]\s[^-–]*\binstru(?:mental|mentale)?\b",
    re.IGNORECASE,
)


def est_instrumental(titre: str | None) -> bool:
    """Le TITRE désigne-t-il une version instrumentale ? Famille `instrumental`,
    ou un descripteur qui le dit autrement : « (Version Instrumentale) » range
    sous « edition » (*Version* l'emporte dans `parse_variant`) alors que ce
    n'est pas le même enregistrement. Décision utilisateur 2026-10-09 : un tel
    titre est CONSTATÉ instrumental — ni paroles ni LRC."""
    if not titre:
        return False
    if famille_de(titre) == "instrumental":
        return True
    return bool(_SANS_VOIX.search(titre))


_SEPARATEURS_DE_REMIXEURS = re.compile(r"\s+(?:x|&|and|et|vs\.?)\s+|\s*,\s*", re.IGNORECASE)

# Un qualificatif de VERSION n'est pas un nom de personne : « French Remix »,
# « Street Mix », « VIP Mix » et consorts décrivent une prise, sans révéler qui
# l'a remixée. Le titre ne suffit donc pas à créer un crédit. Liste volontairement
# conservatrice : mieux vaut manquer un nom ambigu que créditer « Soul » comme
# remixeur. Les vrais pseudonymes nommés restent acceptés (Snight B, R3HAB…).
_REMIXEURS_DESCRIPTIFS = frozenset(
    {
        "alternate",
        "chill",
        "clean",
        "club",
        "dirty",
        "drill",
        "explicit",
        "extended",
        "freestyle",
        "french",
        "home",
        "international",
        "japanese",
        "mega",
        "original",
        "radio",
        "re",
        "reception",
        "reggae",
        "rough",
        "soul",
        "soundcloud",
        "street",
        "video",
        "vip",
    }
)


def _remixeur_nomme(nom: str) -> bool:
    """Un candidat issu du titre est-il un nom, plutôt qu'un descripteur ?"""
    normalise = " ".join(nom.casefold().split())
    if not normalise or normalise in _REMIXEURS_DESCRIPTIFS:
        return False
    # Parenthèse/crochet restant = capture tronquée par une structure imbriquée,
    # par exemple « Kanye West - POWER (Rap Blvd Remix) ».
    if any(signe in nom for signe in "()[]"):
        return False
    # Une décennie (« 90's Remix ») est un style, pas une personne.
    if re.fullmatch(r"(?:19|20)?\d0['’]?s", normalise):
        return False
    return not bool(re.fullmatch(r"(?:\d+(?:st|nd|rd|th)?|[a-z])", normalise))


def remixeurs_du_titre(titre: str | None) -> list[str]:
    """PUR. Les remixeurs que NOMME un titre de remix (« Dolce Camara - Snight
    B Remix » → Snight B ; « Boulbi (Jaykill & SubLife Remix) » → Jaykill,
    SubLife), [] sinon. Mesuré le 2026-10-14 : quand MusicBrainz connaît le
    remixeur d'un remix nommé, c'est celui du titre, 10 fois sur 10."""
    v = parse_variant(titre or "")
    if v.kind != Kind.REMIX_NAMED or not v.remixer:
        return []
    return [
        n.strip() for n in _SEPARATEURS_DE_REMIXEURS.split(v.remixer) if _remixeur_nomme(n.strip())
    ]


def remixeur_etranger(titre_fiche: str | None, titre_servi: str | None, artistes) -> str | None:
    """PUR. Le remixeur que NOMME le titre servi par une plateforme quand la
    fiche est un remix NU (« (Remix) ») et qu'aucun des remixeurs nommés n'est
    un artiste connu de l'enregistrement (`artistes`) : c'est un AUTRE remix.
    None sinon — fiche qui n'est pas un remix nu, titre servi sans remixeur
    nommé (« Official Remix », « French Remix »), ou remixeur connu.

    `meme_famille` tient un remix nu pour le même qu'un remix nommé « jusqu'à
    preuve du contraire » ; la preuve, ce sont les artistes. 2026-10-25 :
    « In Common (Remix) » d'Alicia Keys, avec Kanye et Travis Scott, portait
    l'ID Spotify du « Black Coffee Remix » et l'ID Deezer du « Kaskade Remix ».
    Simulé le jour même sur toute la base (98 liens Spotify et 77 Deezer de
    310 remix nus) : 8 liens tombent, tous d'autres remix (Cahill, Fatboy
    Slim, Dada Life, Crookers, Mike Skinner, Chase B) ; aucun remixeur nommé
    n'était un artiste connu. Un STYLE (« 90's Remix ») n'est pas un remixeur
    (`_remixeur_nomme`) : la règle ne le juge pas."""
    if parse_variant(titre_fiche or "").kind != Kind.REMIX_BARE:
        return None
    nommes = remixeurs_du_titre(titre_servi)
    connus = [a for a in artistes or () if a]
    if not nommes or any(names_match_as_words(n, a) for n in nommes for a in connus):
        return None
    return nommes[0]


def famille_de(titre: str) -> str | None:
    """La famille d'héritage d'un titre de version, None si ce n'est pas une version."""
    from src.utils.version_descriptors import _familles_de_rendition, nature_d_edition

    v = parse_variant(titre)
    if v.kind == Kind.NONE:
        return None
    if _titre_du_remix(titre):
        return "instrumental"  # l'instrumental d'un remix est un instrumental
    if v.est_remix:
        return v.kind.value
    familles = _familles_de_rendition(v)
    # Live, acoustique et solo sont des prises distinctes entre elles, mais
    # héritent de la même façon : une autre prise du même texte.
    if familles & {"live", "acoustique", "solo", "reprise"}:
        familles.add("performance")
    # Une prise (live/acoustique) l'emporte sur une mention d'édition (« Live
    # Version ») : c'est elle qui décide si la production est la même.
    for nom in (
        # Une référence est chantée par un autre : rien de ce qui suit ne compte.
        "reference",
        "performance",
        "instrumental",
        "a_cappella",
        # Autre prise studio, souvent autre texte : avant les effets et éditions
        # (« Hurricane (Donda Demo) [Mixed] » reste une démo).
        "demo",
        "alternate",
        "snippet",
        "chopped",
        "vitesse",
        "remaster",
    ):
        if nom in familles:
            return nom
    # « Version », « Edit », « Bonus », « Mixed » — ou aucun mot de version :
    # ce que le descripteur NOMME décide (règle revue le 2026-10-13).
    if _SANS_VOIX.search(titre):
        return "instrumental"  # « (Version Instrumentale) », « (Instrumental - BTB Version) »
    return nature_d_edition(v)


@dataclass
class Heritage:
    famille: str | None = None
    credits: list[Credit] | None = None
    paroles: bool = False
    #: BPM et tonalité transmis (instrumental : le même beat).
    mesures: bool = False

    @property
    def vide(self) -> bool:
        return not self.credits and not self.paroles and not self.mesures


_INSTRUMENTAL = re.compile(r"\binstrumental\b", re.IGNORECASE)


def _titre_du_remix(titre: str) -> str | None:
    """« Louisville (Remix) [Instrumental] » → « Louisville (Remix) » : le titre
    du remix dont c'est l'instrumental ; None si ce n'est pas le cas."""
    if not parse_variant(titre).est_remix or not _INSTRUMENTAL.search(titre):
        return None
    t = _INSTRUMENTAL.sub("", titre)
    t = re.sub(r"\(\s*\)|\[\s*\]", "", t)
    t = re.sub(r"\s+-\s*$", "", t)
    t = re.sub(r"\s+([)\]])", r"\1", t)
    t = re.sub(r"([(\[])\s+", r"\1", t)
    return " ".join(t.split()) or None


#: « 06h16 - » en tête de titre : les pistes de *Orelsan et Gringe sont les
#: Casseurs Flowters*, que leurs lives nomment sans l'heure (2026-11-25).
_HORAIRE = re.compile(r"^\d{1,2}h\d{2} - ")


#: Mots de liaison que la normalisation garde, alors qu'elle efface « & » :
#: « Madeleine White et Mâchoire » est « Madeleine White & machoire »
#: (Redbong, 2026-12-19). Pour la recherche de l'ORIGINAL seulement :
#: `normalize_title` est une clé d'index, il ne change pas.
_LIAISONS = frozenset({"et", "and"})


def cle_sans_liaisons(titre: str | None) -> str:
    """PUR. Le titre normalisé sans ses mots de liaison (« et », « and ») :
    la clé de REPLI sous laquelle une version cherche son original, quand le
    titre exact ne trouve rien (« Amour et jalousie » et « Amour jalousie » chez
    un même artiste restent deux candidats distincts au titre exact). Inchangée
    si rien d'autre ne resterait."""
    from src.utils.title_matching import normalize_title

    mots = normalize_title(titre or "").split()
    reste = [m for m in mots if m not in _LIAISONS]
    return " ".join(reste or mots)


class IndexSocles:
    """Les fiches d'un artiste rangées par titre normalisé, calculé UNE fois :
    `socle_parmi` sur toute une discographie comparait chaque version à chaque
    fiche en renormalisant les titres (Kanye, 3 700 fiches : le panneau « À
    trancher » mettait des minutes à s'ouvrir, 2026-09-27)."""

    def __init__(self, fiches):
        from src.utils.title_matching import normalize_title

        self.par_cle: dict[str, list] = {}
        #: Repli : les mêmes, sans leurs mots de liaison (`cle_sans_liaisons`).
        self.sans_liaisons: dict[str, list] = {}
        #: Les titres à HORAIRE (« 06h16 - Des histoires à raconter »), sans lui.
        self.sans_horaire: dict[str, list] = {}
        self.nues: set[int] = set()
        for t in fiches:
            self.par_cle.setdefault(normalize_title(t.title or ""), []).append(t)
            self.sans_liaisons.setdefault(cle_sans_liaisons(t.title), []).append(t)
            if m := _HORAIRE.match(t.title or ""):
                reste = normalize_title(t.title[m.end() :])
                self.sans_horaire.setdefault(reste, []).append(t)
            if parse_variant(t.title or "").kind == Kind.NONE:
                self.nues.add(id(t))
        self._fiches = fiches

    @cached_property
    def par_id(self) -> dict:
        """Les fiches par ID, pour une relation Genius (`socle_designe`)."""
        return {t.id: t for t in self._fiches}

    @cached_property
    def par_url(self) -> dict:
        return {t.genius_url: t for t in self._fiches if t.genius_url}


#: Relations Genius qui désignent l'original d'une version.
TYPES_DESIGNANT_L_ORIGINAL = ("remix_of", "version_of")


def socle_designe(version, fiches, index: IndexSocles | None = None) -> object | None:
    """PUR. L'original que GENIUS désigne pour la version : relation
    `remix_of` / `version_of` vers une fiche de `fiches` (même artiste), par
    son `track_id` ou l'adresse de sa page ; une seule. Jamais pour un medley
    « A / B » : il a plusieurs originaux. `index` : celui des mêmes `fiches`
    (rebâtir les deux dictionnaires par version coûtait 4 des 4,3 s du calcul
    de Kanye West, C13 de la revue du 2026-12-22)."""
    import json

    from src.utils.contenants import parties_du_titre

    if parties_du_titre(version.title):
        return None
    relations = version.relationships or []
    if isinstance(relations, str):
        try:
            relations = json.loads(relations)
        except ValueError:
            return None
    relations = [
        r for r in relations if isinstance(r, dict) and r.get("type") in TYPES_DESIGNANT_L_ORIGINAL
    ]
    if not relations:
        return None
    if index is None:
        par_id = {f.id: f for f in fiches}
        par_url = {f.genius_url: f for f in fiches if f.genius_url}
    else:
        par_id, par_url = index.par_id, index.par_url
    trouves = set()
    for r in relations:
        f = par_id.get(r.get("track_id")) or par_url.get(r.get("url"))
        if f is not None and f.id != version.id:
            trouves.add(f.id)
    return par_id[trouves.pop()] if len(trouves) == 1 else None


def socle_de_version(version, fiches, index: IndexSocles | None = None) -> object | None:
    """PUR. L'original d'une version : par le titre (`socle_parmi`), sinon
    celui que Genius désigne (`socle_designe`). Le juge commun de l'héritage
    et de son audit (2026-11-14). Simulé sur la base : la relation trouve un
    original à 111 versions que le titre laisse sans (remixes de « Pursuit Of
    Happiness » → la page « (Nightmare) », lives de Kery James et de Diam's).
    Quand les deux en désignent un DIFFÉRENT (42), la page de la relation est
    souvent la moins renseignée : la mettre devant retirait 20 crédits justes
    (« Scott Mescudi (Writer) » des remixes de « Day 'N' Nite », la production
    de « Fugitif (Instrumental) ») — le titre garde la main."""
    return socle_parmi(version.title, fiches, index) or socle_designe(version, fiches, index)


def socle_parmi(titre: str | None, fiches, index: IndexSocles | None = None) -> object | None:
    """PUR. L'original UNIQUE d'une version parmi `fiches` (même artiste) : même
    socle de titre, sans descripteur de version. None si absent ou ambigu —
    jamais de choix entre homonymes ; une version d'un tiers (rôle secondaire)
    ne sert d'original que faute d'autre candidat. `index` : celui des mêmes
    `fiches`, à passer quand on interroge toute une discographie."""
    from src.utils.title_matching import normalize_title

    if not titre or parse_variant(titre).kind == Kind.NONE:
        return None
    index = index or IndexSocles(fiches)
    remix = _titre_du_remix(titre)
    if remix:
        # L'instrumental d'un remix a le beat du REMIX : son modèle est la fiche
        # du remix, jamais l'original (décision utilisateur 2026-09-27).
        candidats = index.par_cle.get(normalize_title(remix), []) or index.sans_liaisons.get(
            cle_sans_liaisons(remix), []
        )
        return candidats[0] if len(candidats) == 1 else None
    socle = parse_variant(titre).socle
    if titre_generique(socle):
        # Chaque projet a son intro : « Intro (Live) » ne désigne pas, à lui seul,
        # l'unique « Intro » d'un AUTRE disque (même règle que `fusionner`,
        # `save_track` et le gate Deezer, qui exigent le même album).
        return None
    cle = normalize_title(socle)
    candidats = [t for t in index.par_cle.get(cle, []) if id(t) in index.nues]
    if not candidats:
        candidats = [t for t in index.sans_horaire.get(cle, []) if id(t) in index.nues]
    if not candidats:
        candidats = [
            t for t in index.sans_liaisons.get(cle_sans_liaisons(socle), []) if id(t) in index.nues
        ]
    if len(candidats) > 1:
        candidats = [t for t in candidats if not t.secondary_role]
    return candidats[0] if len(candidats) == 1 else None


def extrait_sans_les_paroles(version, texte: str | None) -> bool:
    """PUR. La version est un EXTRAIT : les paroles entières de l'original n'y
    tiennent pas (`trop_courte_pour_les_paroles`), selon la plus LONGUE durée
    des catalogues lus par son identifiant. « Le monde de demain (Live à
    Paris-Bercy 2008) » dure 34 s (2026-12-24, 6 fiches). Sans catalogue, on ne
    conclut pas ; un segment de DJ mix n'est pas jugé au débit (décision
    utilisateur 2026-10-29)."""
    durees = [d for s in CATALOGUES if (d := (version.durations_observees or {}).get(s))]
    return (
        bool(durees)
        and trop_courte_pour_les_paroles(max(durees), texte)
        and not segment_de_dj_mix(version.title, version.album)
    )


def heriter(version, socle, *, famille: str | None = None) -> Heritage:
    """Pose sur `version` ce que sa famille hérite de `socle`. Rend ce qui a été posé.

    UNION : un crédit déjà porté par la version (même nom, même rôle) n'est pas
    doublé ; des paroles déjà présentes ne sont pas remplacées. Un instrumental
    (`instrumental`) reçoit le CONSTAT `lyrics.instrumental = True` (e27), jamais
    les paroles ; une version de toute famille qui porte déjà ce constat non plus.
    """
    famille = famille or famille_de_fiche(version.title, version.relationships)
    bilan = Heritage(famille=famille, credits=[])
    if famille is None or socle is None:
        return bilan
    regle = REGLES.get(famille) or REGLES["edition"]

    deja = {(c.name, c.role) for c in version.credits}
    for c in socle.credits:
        if c.source == SOURCE:
            continue  # on n'hérite pas d'un héritage : la source reste le socle
        if regle.transmet(c.role) and (c.name, c.role) not in deja:
            herite = Credit(
                name=c.name,
                role=c.role,
                role_detail=c.role_detail,
                source=SOURCE,
                genius_artist_id=c.genius_artist_id,
            )
            version.credits.append(herite)
            bilan.credits.append(herite)
            deja.add((c.name, c.role))
    # Ce qu'une source DIRECTE de la version couvre déjà ne survivrait pas à
    # `save_track` (même règle) : l'ajouter faisait réécrire la fiche à chaque
    # run pour rien — 302 fiches de Kanye West, mesuré le 2026-09-27.
    version.credits = sans_heritage_couvert(version.credits)
    bilan.credits = [c for c in bilan.credits if any(c is x for x in version.credits)]

    if famille == "instrumental":
        if version.lyrics.instrumental is None and not version.lyrics.text:
            version.lyrics.instrumental = True
        # Le même beat : BPM et tonalité de l'original, en observations de
        # REPLI (`reconcile._SOURCES_DE_REPLI`) — une vraie mesure de la
        # version l'emporte toujours. La durée ne passe pas (un instrumental
        # peut être raccourci ou rallongé). Décision utilisateur 2026-09-26.
        bilan.mesures = _heriter_mesures(version, socle)
    elif (
        regle.paroles
        and socle.lyrics.text
        and not version.lyrics.text
        # Un CONSTAT d'instrumental (page Genius « This song is an
        # instrumental », titre, ou décision) vaut pour la version : elle n'a
        # pas de paroles, celles de l'original n'y reviennent pas. Sans cette
        # garde, la page vidait les paroles et l'héritage de fin d'étape les
        # reposait (9 fiches le 2026-11-12, « Jesus Walks (Orchestral) »,
        # « Every Hour (Piano Solo) » ; déjà 14 retirées à la main le 2026-10-13).
        and version.lyrics.instrumental is not True
        and not extrait_sans_les_paroles(version, socle.lyrics.text)
    ):
        version.lyrics.text = socle.lyrics.text
        version.lyrics.present = True
        version.lyrics.source = f"{SOURCE}:{socle.id}" if socle.id else SOURCE
        version.lyrics.scraped_at = socle.lyrics.scraped_at
        bilan.paroles = True
    return bilan


def _heriter_mesures(version, socle) -> bool:
    from src.enrichment.observation import Observation

    # Une version qui a DÉJÀ une valeur (mesurée, ou héritée à un run
    # précédent — relue de la base, elle n'expose que les valeurs arbitrées)
    # ne reçoit rien : idempotent, et une vraie mesure n'est pas doublée.
    deja = {(o.field, o.source) for o in version.observations}
    poses = False
    valeurs = []
    # Un BPM qui ne vient QUE de l'héritage suit le verdict COURANT de
    # l'original : une copie figée garderait l'octave d'une règle retirée
    # (doublement d'un BPM isolé, octave haute d'office — 2026-10-30).
    bpm_herite_perime = (
        version.audio.bpm_source == SOURCE
        and socle.audio.bpm is not None
        and version.audio.bpm != socle.audio.bpm
    )
    if version.audio.bpm is None or bpm_herite_perime:
        valeurs.append(("bpm", socle.audio.bpm))
    if version.audio.key is None and socle.audio.key is not None and socle.audio.mode is not None:
        valeurs += [("key", socle.audio.key), ("mode", socle.audio.mode)]  # en PAIRE
    for champ, valeur in valeurs:
        if valeur is not None and (champ, SOURCE) not in deja:
            version.observations.append(Observation(champ, valeur, SOURCE))
            poses = True
    return poses


def est_herite(source: str | None) -> bool:
    return bool(source) and source.split(":")[0] == SOURCE


def sans_heritage_couvert(credits: list) -> list:
    """Les crédits sans l'héritage qu'une source DIRECTE couvre (2026-09-24).

    L'héritage comble ce qu'on ne sait pas d'une version ; dès que Genius,
    Discogs, Deezer ou la description YouTube créditent l'ÉCRITURE (resp. la
    PRODUCTION) de la version elle-même, les crédits hérités de cette famille
    s'effacent. Mesuré sur A2H « Le cœur des filles (Acoustic) » : l'héritage
    y avait recopié un faux compositeur de l'original, et une UNION l'aurait
    gardé à côté des vrais (Clyde Bessi, Noé Berne). Famille par famille : une
    production directe ne chasse pas l'écriture héritée ; un ingénieur direct ne
    dit rien des PRODUCTEURS, qu'il chassait (« Feel Good Inc. (Instrumental) »,
    5 fiches, C16 de la revue du 2026-12-22). L'inverse reste : une source qui
    donne les producteurs de la version chasse le studio hérité (un remaster a
    son propre mastering).
    """
    # (rôles hérités, rôles directs qui les couvrent)
    familles = (
        (_WRITER_ROLES, _WRITER_ROLES),
        (_PRODUCER_ROLES, _PRODUCER_ROLES),
        (_STUDIO_ROLES, _PRODUCTION),
    )
    directs = {c.role for c in credits if not est_herite(c.source)}
    couverts = {r for herites, couvrants in familles if directs & couvrants for r in herites}
    return [c for c in credits if not (est_herite(c.source) and c.role in couverts)]


#: Pourquoi un crédit hérité n'a plus de source (`heritage_sans_source`).
ROLE_NON_TRANSMIS = "rôle que sa famille n'hérite plus"
ABSENT_DE_L_ORIGINAL = "absent de l'original"


def heritage_sans_source(
    titre: str | None, herites, credits_du_socle, *, relations=None
) -> list[tuple]:
    """PUR. Les crédits HÉRITÉS `(nom, rôle)` d'une version de titre `titre`
    que l'héritage d'aujourd'hui ne poserait plus, avec leur motif : rôle que
    la règle de sa famille ne transmet plus (`REGLES`, une a cappella n'hérite
    plus de la production), ou crédit que l'original ne porte plus en source
    directe (`credits_du_socle`, `(nom, rôle, source)` : Genius a retiré ou
    scindé le crédit — « Gamble & Huff » devenu Kenneth Gamble et Leon Huff).
    L'héritage est une UNION qui ne retire rien : ces crédits restaient, sans
    source (2026-11-10, 37 crédits). Un rôle inconnu n'est pas jugé.
    `relations` : celles de la fiche (une reprise n'hérite pas de la
    production, `famille_de_fiche`)."""
    famille = famille_de_fiche(titre, relations)
    if famille is None:
        return []
    regle = REGLES.get(famille) or REGLES["edition"]
    directs = {(n, r) for n, r, s in credits_du_socle if not est_herite(s)}
    rendus = []
    for nom, role in herites:
        try:
            r = CreditRole(role)
        except ValueError:
            continue
        if not regle.transmet(r):
            rendus.append((nom, role, ROLE_NON_TRANSMIS))
        elif (nom, role) not in directs:
            rendus.append((nom, role, ABSENT_DE_L_ORIGINAL))
    return rendus


def credits_herites_perimes(version, socle) -> list[tuple]:
    """PUR. Les crédits HÉRITÉS de `version` (objets `Track`) que l'héritage
    d'aujourd'hui depuis `socle` ne poserait plus, `(nom, rôle, motif)` — le
    même juge que l'audit (`heritage_sans_source`). L'héritage n'étant qu'une
    UNION, ces crédits restaient (2026-11-10) : le passage suivant les retire.
    `socle` None (original absent ou ambigu) : seul un rôle que la famille
    de la fiche ne transmet pas (la production d'une REPRISE) — le reste,
    rien ne dit d'où il vient, on ne retire que ce qu'on peut montrer. Même
    règle que l'audit (`audit.heritages_perimes`)."""
    herites = [(c.name, c.role.value) for c in version.credits if est_herite(c.source)]
    if not herites:
        return []
    if socle is None:
        return [
            p
            for p in heritage_sans_source(
                version.title, herites, [], relations=version.relationships
            )
            if p[2] == ROLE_NON_TRANSMIS
        ]
    du_socle = [(c.name, c.role.value, c.source) for c in socle.credits]
    return heritage_sans_source(version.title, herites, du_socle, relations=version.relationships)
