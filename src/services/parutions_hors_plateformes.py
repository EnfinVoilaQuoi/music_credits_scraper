"""Parutions hors plateformes d'un artiste : MusicBrainz, Discogs.

Décision utilisateur 2026-12-19. Pour un artiste « archives » (Redbong, Karlit &
Kabok), les plateformes n'ont qu'une partie du travail : mesuré le jour même,
Discogs porte *Coup De Grisou* et son album de remixes (CD seulement, 16
morceaux absents de Deezer et Spotify), MusicBrainz *Karkool Krew* (11 morceaux,
d'avant les plateformes). Cette étape crée ces morceaux, APRÈS la voie Deezer de
la discographie (`discographie._run_par_deezer`).

Identité : jamais par le nom. Les parutions Discogs sont celles de l'ID Discogs
donné à l'ajout ; l'artiste MusicBrainz est celui que MusicBrainz relie à ce
profil Discogs ou au profil Spotify donné (`artiste_par_lien`).

Ce qui ne crée RIEN (mesuré sur Bonobo : MusicBrainz +76 et Discogs +61 morceaux,
surtout du bruit) : les émissions, mixes de DJ, compilations, lives, entretiens
(`motif_d_ecart`) ; les bootlegs ; une piste dont la base a déjà le morceau
(même titre à la graphie près, même ISRC, ou même PLACE sur le même disque —
deux sources écrivent un titre chacune à sa façon) ; une piste supprimée à la
main (par son titre, ces fiches n'ont pas d'ID). MusicBrainz passe avant
Discogs : ses pistes ont l'ISRC et la durée de l'enregistrement.

Ouverte aux artistes À page Genius (étape Identité, décision utilisateur
2026-12-19) : simulée sur vingt artistes, la première version créait 786 fiches,
surtout du bruit. Les règles qui trient, piste par piste (`planifier`) :
- ni making-of, clip, piste cachée ou inconnue, ni média vidéo ;
- « (Vocal) », « (Album Version) », « (Radio Edit) » : le morceau lui-même ;
  « (Instru) » et « (Version Instrumentale) » : une seule version (`cle_de_version`) ;
- une version (instrumental, a cappella, remix) n'entre qu'avec son original,
  auquel elle est reliée, ou si l'artiste en est le remixeur ;
- sur un disque PARTAGÉ, seules les pistes qui créditent l'artiste ; sur le
  sien, toutes (principe fondateur) ;
- un titre de plus sur un disque dont la base a déjà toutes les pistes, ou à la
  durée d'une fiche du même disque, en est une autre graphie (« T'as pas
  envie » / « J'ai pas envie », *La Garde* de Faf Larage) ;
- un titre presque égal à un titre connu, sans preuve : rien, dit au journal.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from difflib import SequenceMatcher
from functools import lru_cache

from src.enrichment.observation import Observation
from src.models import ReleaseObservation
from src.models.track import Credit, CreditRole, Track
from src.utils.logger import get_logger
from src.utils.title_matching import (
    clean_stored_title,
    names_match_as_words,
    normalize_name,
    normalize_title,
)
from src.utils.version_descriptors import (
    graphies_equivalentes,
    meme_titre_a_la_graphie_pres,
    meme_titre_normalise,
    porte_une_version,
    titre_generique,
)

logger = get_logger(__name__)

MUSICBRAINZ = "musicbrainz"
DISCOGS = "discogs"

#: Types secondaires MusicBrainz et descriptions de format Discogs d'une parution
#: qui n'est pas un disque de l'artiste : morceaux des autres (compilation, mix),
#: prises d'un concert ou d'une émission, paroles sans musique.
QUALIFICATIFS_ECARTES = frozenset(
    {
        "compilation",
        "dj-mix",
        "mixed",
        "live",
        "interview",
        "spokenword",
        "audiobook",
        "audio drama",
        "field recording",
    }
)
#: Types primaires MusicBrainz qui ne sont pas un disque.
TYPES_ECARTES = frozenset({"broadcast", "other"})
#: Statuts MusicBrainz d'une parution qui n'est pas de l'artiste.
STATUTS_ECARTES = frozenset({"bootleg", "pseudo-release"})

#: Supports d'IMAGES : leurs pistes sont des clips, des concerts filmés.
_SUPPORTS_VIDEO = re.compile(r"dvd|vhs|blu-?ray|laserdisc|cd-?rom", re.IGNORECASE)
#: Une piste qui n'est pas un morceau.
_BRUIT = re.compile(
    r"making[- ]?of|\b(?:video|vidéo)?clips?\b|\bteaser\b|\btrailer\b|\bvid[ée]o\b|cd-?rom|\bdvd\b|"
    r"\blogiciel\b|^\W*(?:unknown|untitled|silence|credits|data track|hidden track)\W*$",
    re.IGNORECASE,
)
#: Personne : la piste n'a pas d'interprète à qui la donner.
_PERSONNE = frozenset({"various artists", "various", "no artist", "unknown artist", "unknown"})
#: Mots d'un descripteur qui ne désignent pas une autre prise.
_MOTS_NEUTRES = frozenset(
    [
        "version",
        "vocal",
        "vocals",
        "album",
        "lp",
        "original",
        "originale",
        "main",
        "explicit",
        "clean",
        "censuree",
        "radio",
        "edit",
        "single",
        "sale",
        "propre",
        "tv",
        "track",
        "inedit",
        "bonus",
        "officiel",
        "officielle",
        "official",
        "the",
        "a",
        "by",
        "de",
        "la",
        "du",
    ]
)
_SYNONYMES = {
    **dict.fromkeys(("instru", "instrumentale", "instrumentals", "intstrumental"), "instrumental"),
    **dict.fromkeys(("cappella", "capella", "acapella", "accapella"), "acappella"),
    "rmx": "mix",
    "remix": "mix",
}
_MOTS_DE_VERSION = frozenset(
    ["instrumental", "acappella", "mix", "dub", "live", "acoustic", "acoustique", "demo", "rework"]
)
#: « (Original Mix) » : le mixage du disque, pas un remix.
_MIX_D_ORIGINE = re.compile(r"^(?:the )?(?:original|main|album|lp) (?:re)?mix$")
#: Le descripteur écrit sans parenthèses, en fin de titre.
_DESCRIPTEUR_NU = re.compile(
    r"\s+(instru(?:mentale?)?|a ?cappella|acc?apella|version instrumentale|remix|rmx|radio edit|"
    r"album version|vocal (?:sale|propre))\s*$",
    re.IGNORECASE,
)
_GROUPES = re.compile(r"[\(\[][^\)\]]*[\)\]]")
_LIVE_DANS_LE_TITRE = re.compile(
    r"\blive\b|\ben concert\b|\bau z[ée]nith\b|\b[àa] l['’]olympia\b", re.IGNORECASE
)
_SUFFIXE_DISCOGS = re.compile(r"\s\(\d+\)$")


@dataclass(frozen=True)
class PisteExterne:
    titre: str
    duree: int | None = None
    numero: int | None = None
    disque: int | None = None
    place_brute: str | None = None
    isrc: str | None = None
    #: Artistes crédités de la PISTE (vide : ceux du disque).
    artistes: tuple[str, ...] = ()
    id_externe: str | None = None


@dataclass(frozen=True)
class ParutionExterne:
    source: str
    id: str
    titre: str
    #: « AAAA », « AAAA-MM » ou « AAAA-MM-JJ » : la précision de la source.
    date: str | None = None
    #: album, ep, single… (`releases.record_type`).
    type: str | None = None
    #: Types secondaires MusicBrainz, descriptions de format Discogs.
    qualificatifs: tuple[str, ...] = ()
    statut: str | None = None
    artistes: tuple[str, ...] = ()
    upc: str | None = None
    pistes: tuple[PisteExterne, ...] = ()


@dataclass
class Plan:
    a_creer: list[tuple[ParutionExterne, PisteExterne]] = field(default_factory=list)
    parutions_ecartees: list[str] = field(default_factory=list)
    deja_en_base: int = 0
    supprimees: int = 0
    #: Ni un morceau, ni une piste de l'artiste.
    bruit: int = 0
    #: Non créées faute de preuve, avec la raison.
    douteuses: list[str] = field(default_factory=list)


# ── Lecture (PUR) ────────────────────────────────────────────────────────────
def _date_mb(valeur: str | None) -> str | None:
    return valeur if valeur and re.fullmatch(r"\d{4}(-\d{2}){0,2}", valeur) else None


def _noms_mb(credit) -> tuple[str, ...]:
    return tuple((c.get("artist") or {}).get("name") or c.get("name") for c in credit or [] if c)


def depuis_musicbrainz(r: dict) -> ParutionExterne:
    """PUR. Une parution `/ws/2/release` (avec `recordings+isrcs+release-groups+
    artist-credits`). La date est la PREMIÈRE sortie du release-group : une
    réédition garde la date du disque."""
    groupe = r.get("release-group") or {}
    medias = r.get("media") or []
    plusieurs = len(medias) > 1
    pistes = []
    for m in medias:
        if _SUPPORTS_VIDEO.search(m.get("format") or ""):
            continue
        for t in m.get("tracks") or []:
            enreg = t.get("recording") or {}
            isrcs = enreg.get("isrcs") or []
            longueur = t.get("length") or enreg.get("length")
            numero = t.get("position")
            pistes.append(
                PisteExterne(
                    titre=t.get("title") or enreg.get("title") or "",
                    duree=round(longueur / 1000) if longueur else None,
                    numero=int(numero) if numero else None,
                    disque=m.get("position") if plusieurs else None,
                    place_brute=(
                        f"{m.get('position')}-{t.get('number')}" if plusieurs else t.get("number")
                    ),
                    # Plusieurs ISRC pour un enregistrement : aucun ne le désigne seul.
                    isrc=isrcs[0] if len(isrcs) == 1 else None,
                    artistes=_noms_mb(t.get("artist-credit")),
                    id_externe=enreg.get("id"),
                )
            )
    return ParutionExterne(
        source=MUSICBRAINZ,
        id=r["id"],
        titre=r.get("title") or groupe.get("title") or "",
        date=_date_mb(groupe.get("first-release-date")) or _date_mb(r.get("date")),
        type=(groupe.get("primary-type") or "").lower() or None,
        qualificatifs=tuple(groupe.get("secondary-types") or ()),
        statut=r.get("status"),
        artistes=_noms_mb(r.get("artist-credit")),
        upc=r.get("barcode") or None,
        pistes=tuple(pistes),
    )


def _secondes(duree: str | None) -> int | None:
    """« 3:34 » ou « 1:02:03 » → secondes ; None si illisible."""
    if not duree or not re.fullmatch(r"\d+(:\d{1,2}){1,2}", duree.strip()):
        return None
    total = 0
    for morceau in duree.strip().split(":"):
        total = total * 60 + int(morceau)
    return total or None


def _nom_discogs(nom: str) -> str:
    """« Redbong (2) » → « Redbong » : le numéro d'homonyme de Discogs."""
    return _SUFFIXE_DISCOGS.sub("", nom or "").strip()


_TYPES_DISCOGS = {
    "album": "album",
    "lp": "album",
    "ep": "ep",
    "mini-album": "ep",
    "single": "single",
}


def depuis_discogs(d: dict) -> ParutionExterne:
    """PUR. Une parution `/releases/{id}` de l'API Discogs."""
    descriptions = [x for f in d.get("formats") or [] for x in f.get("descriptions") or []]
    supports = [f.get("name") or "" for f in d.get("formats") or []]
    video = bool(supports) and all(_SUPPORTS_VIDEO.search(x) for x in supports)
    type_ = next(
        (_TYPES_DISCOGS[x.lower()] for x in descriptions if x.lower() in _TYPES_DISCOGS), None
    )
    sortie = (d.get("released") or "").replace("-00", "")
    date = _date_mb(sortie) or (str(d["year"]) if d.get("year") else None)
    pistes = []
    rang = 0
    for t in d.get("tracklist") or []:
        if (t.get("type_") or "track") != "track" or not t.get("title"):
            continue
        rang += 1
        position = (t.get("position") or "").strip() or None
        pistes.append(
            PisteExterne(
                titre=t["title"],
                duree=_secondes(t.get("duration")),
                numero=rang,
                place_brute=position,
                artistes=tuple(_nom_discogs(a.get("name")) for a in t.get("artists") or []),
            )
        )
    return ParutionExterne(
        source=DISCOGS,
        id=str(d["id"]),
        titre=d.get("title") or "",
        date=date if date and date != "0" else None,
        type=type_,
        qualificatifs=(*descriptions, *(["Vidéo"] if video else [])),
        artistes=tuple(_nom_discogs(a.get("name")) for a in d.get("artists") or []),
        pistes=tuple(pistes),
    )


# ── Jugement (PUR) ───────────────────────────────────────────────────────────
def motif_d_ecart(p: ParutionExterne) -> str | None:
    """PUR. Pourquoi cette parution ne crée rien, ou None si c'est un disque de
    l'artiste."""
    if (p.statut or "").lower() in STATUTS_ECARTES:
        return f"statut {p.statut}"
    if (p.type or "") in TYPES_ECARTES:
        return f"type {p.type}"
    ecartes = [q for q in p.qualificatifs if q.lower() in QUALIFICATIFS_ECARTES]
    if ecartes:
        return ", ".join(ecartes)
    if "Vidéo" in p.qualificatifs:
        return "support vidéo"
    if _LIVE_DANS_LE_TITRE.search(p.titre):
        return "live (titre)"
    if not p.pistes:
        return "aucune piste"
    return None


def titre_sans_l_artiste(titre: str, nom_artiste: str) -> str:
    """PUR. « Redbong - Fatcap » → « Fatcap » : la tracklist d'une compilation
    écrit « Artiste - Titre » (Discogs, *La Crise Sur Le Gateau*)."""
    if " - " in titre:
        tete, reste = titre.split(" - ", 1)
        if normalize_name(tete) == normalize_name(nom_artiste) and reste.strip():
            return reste.strip()
    return titre


def _rang_du_disque(p: ParutionExterne) -> tuple:
    rang = {"album": 0, "ep": 1, "single": 3}.get(p.type or "", 2)
    return (0 if p.source == MUSICBRAINZ else 1, rang, p.date or "9999")


def meme_edition(a: str | None, b: str | None) -> bool:
    """PUR. Deux noms d'un même disque, sous-titres entre parenthèses ou
    crochets retirés, à la graphie près : « La France qui se leve tard .... »
    / « La France Qui Se Lève Tard (Et Qui T'Emmerde...) », « Divisés (Pour
    mieux régner) » / « Divisés [Pour Mieux Régner] ». Jamais un nom qui en
    CONTIENT un autre (`meme_disque` l'accepte pour les éditions) : *Coup De
    Grisou Remix* n'est pas *Coup De Grisou*."""
    if not a or not b:
        return False
    a, b = _GROUPES.sub(" ", a), _GROUPES.sub(" ", b)
    return bool(normalize_title(a)) and (
        meme_titre_normalise(a, b) or meme_titre_a_la_graphie_pres(a, b)
    )


@lru_cache(maxsize=20_000)
def _decoupe(titre: str) -> tuple[str, tuple[str, ...]]:
    """PUR. (souche, descripteurs) : groupes entre parenthèses, suite d'un tiret,
    descripteur nu en fin de titre."""
    nu = re.sub(r"\s[–—]\s", " - ", titre.strip())
    descripteurs = [g[1:-1] for g in _GROUPES.findall(nu)]
    souche = _GROUPES.sub(" ", nu).strip()
    if " - " in souche:
        souche, reste = souche.split(" - ", 1)
        descripteurs.append(reste)
    m = _DESCRIPTEUR_NU.search(souche)
    if m and normalize_title(souche[: m.start()]):
        descripteurs.append(m.group(1))
        souche = souche[: m.start()]
    return souche, tuple(descripteurs)


@lru_cache(maxsize=20_000)
def _compact(titre: str) -> str:
    return normalize_title(titre).replace(" ", "")


@lru_cache(maxsize=20_000)
def cle_de_version(titre: str) -> tuple[str, frozenset[str]]:
    """PUR. (souche, ce qui distingue la prise). « Gemmes (Vocal) » et
    « Gemmes » ont la même clé, « Gemmes (Instru) » et « Gemmes - Version
    Instrumentale » aussi. Un sous-titre (« Ta Meuf (La Caille) ») reste dans la
    souche : il nomme le morceau."""
    souche, descripteurs = _decoupe(titre)
    mots = {
        _SYNONYMES.get(x, x)
        for d in descripteurs
        if not _MIX_D_ORIGINE.match(normalize_title(d))
        for x in normalize_title(d).split()
    }
    distincts = frozenset(mots - _MOTS_NEUTRES)
    une_version = bool(distincts & _MOTS_DE_VERSION) or porte_une_version(titre)
    if not _compact(souche) or (distincts and not une_version):
        return _compact(titre), frozenset()
    return _compact(souche), distincts


@lru_cache(maxsize=20_000)
def titre_net(titre: str) -> str:
    """PUR. Le titre sans sa mention neutre : « Eah-Koi (Main Version) » →
    « Eah-Koi ». Une version ou un sous-titre restent."""
    groupes = _GROUPES.findall(titre)
    net = titre
    for g in groupes:
        mots = set(normalize_title(g[1:-1]).split())
        if mots and mots <= _MOTS_NEUTRES:
            net = net.replace(g, " ")
    net = " ".join(net.split())
    return net if normalize_title(net) else titre


@lru_cache(maxsize=200_000)
def _meme_graphie(a: str, b: str) -> bool:
    return (
        meme_titre_normalise(a, b)
        or meme_titre_a_la_graphie_pres(a, b)
        or graphies_equivalentes(a, b)
    )


def _presque_egal(a: str, b: str) -> bool:
    """PUR. Deux souches compactes qu'une graphie sépare peut-être (« breves de
    mintomanes » / « breves de mythoman ») : le doute, jamais une preuve. Pas
    deux numéros du même titre."""
    if min(len(a), len(b)) < 6 or re.findall(r"\d+", a) != re.findall(r"\d+", b):
        return False
    return SequenceMatcher(None, a, b).ratio() >= 0.8


def generique_de_son_disque(titre: str, disque: str) -> str:
    """PUR. « Intro » → « Intro (Première Faze) » : sans page Genius, deux fiches
    d'un artiste ne peuvent pas porter le même titre (`ux_tracks_titre_sans_genius`),
    la seconde « Intro » écraserait la première."""
    return f"{titre} ({disque})"


def generique_sans_son_disque(titre: str, disque: str | None) -> str:
    """PUR. L'inverse : le titre que la source donne à cette fiche."""
    suffixe = f" ({disque})"
    if disque and titre.endswith(suffixe) and titre_generique(titre[: -len(suffixe)]):
        return titre[: -len(suffixe)]
    return titre


@dataclass
class _Connue:
    titre: str
    album: str | None
    numero: int | None
    isrc: str | None
    duree: int | None = None
    #: Parution d'où elle vient d'être planifiée (None : déjà en base).
    parution: str | None = None

    def __post_init__(self) -> None:
        self.cle = cle_de_version(self.titre)
        #: La souche sans sous-titre : « Shamrocks and Shenanigans (Boom Shalock
        #: Lock Boom) » est l'original de « Shamrocks and Shenanigans (Remix) ».
        souche, descripteurs = _decoupe(self.titre)
        self.nue = _compact(souche)
        self.sous_titre = (
            frozenset()
            if self.cle[1]
            else frozenset(x for d in descripteurs for x in normalize_title(d).split())
        )


def original_de(titre: str, fiches) -> object | None:
    """PUR. La fiche dont `titre` est une version, parmi `fiches` (`.title`) : la
    même souche, sous-titre ou graphie près (« 1 pour la plume » / « Un pour la
    plume »). None si aucune, ou si plusieurs titres différents y répondent."""
    souche, _ = _decoupe(titre)
    nue = _compact(souche)
    if not nue:
        return None
    trouvees = []
    for f in fiches:
        c = _Connue(f.title or "", None, None, None)
        if c.cle[1]:
            continue
        if c.nue == nue or _meme_graphie(f.title, souche):
            trouvees.append((c.cle[0] != nue, f))
    trouvees.sort(key=lambda x: x[0])
    if not trouvees:
        return None
    exactes = [f for sans, f in trouvees if not sans]
    if exactes:
        return exactes[0]
    return trouvees[0][1] if len({_compact(f.title or "") for _, f in trouvees}) == 1 else None


def _meme_prise(a: frozenset[str], b: frozenset[str], sous_titres: frozenset[str]) -> bool:
    """PUR. « DJ Bizznizz remix » / « DJ Biznizz mix » : une seule prise ; le
    sous-titre du morceau n'en fait pas partie."""
    a, b = a - sous_titres, b - sous_titres
    if a == b:
        return True
    if not a or not b or (a & _MOTS_DE_VERSION) != (b & _MOTS_DE_VERSION):
        return False
    ca, cb = ("".join(sorted(x - _MOTS_DE_VERSION)) for x in (a, b))
    return _presque_egal(ca, cb)


def _est_lui(noms, nom_artiste: str) -> bool:
    return any(names_match_as_words(n, nom_artiste) for n in noms)


def planifier(
    parutions: list[ParutionExterne],
    base: list,
    nom_artiste: str,
    *,
    titres_supprimes: set[str] = frozenset(),
) -> Plan:
    """PUR. Les pistes à créer, dans l'ordre : MusicBrainz avant Discogs, album
    avant EP et single, puis par date ; les versions après les originaux. Chaque
    piste planifiée compte ensuite comme connue (deux sources du même disque ne
    créent pas deux fiches). `base` : les fiches de l'artiste ET de ses groupes
    et les pistes lues sur son profil Deezer, que la voie Deezer traite
    (`title`, `album`, `track_number`, `isrc`, `duration`)."""
    plan = Plan()
    connues = [
        _Connue(
            generique_sans_son_disque(t.title or "", t.album),
            t.album,
            t.track_number,
            t.isrc,
            t.duration,
        )
        for t in base
    ]
    connues = list({(c.titre, c.album, c.numero, c.isrc, c.duree): c for c in connues}.values())

    cles_par_disque = {
        f"{p.source}:{p.id}": {cle_de_version(titre_net(x.titre)) for x in p.pistes}
        for p in parutions
    }

    def connue(p: ParutionExterne, piste: PisteExterne, titre: str, cle) -> bool:
        ici = f"{p.source}:{p.id}"
        nue = _compact(_decoupe(titre)[0])
        if cle[1]:
            memes = [c for c in connues if nue in (c.nue, c.cle[0])]
            sous_titres = frozenset(x for c in memes for x in c.sous_titre)
            if any(c.cle[1] and _meme_prise(cle[1], c.cle[1], sous_titres) for c in memes):
                return True
        for c in connues:
            if piste.isrc and c.isrc and piste.isrc == c.isrc:
                return True
            meme_titre = cle == c.cle or _meme_graphie(c.titre, titre)
            # Un titre générique (Intro, Interlude…) n'est le même morceau que
            # sur le même disque (`TestTitreGenerique`).
            if meme_titre and (not titre_generique(titre) or meme_edition(c.album, p.titre)):
                return True
            # Deux pistes d'une MÊME parution sont deux morceaux, quelles que
            # soient leurs durées (« Râga VS cumulards », Lucio Bukowski).
            if (
                cle[1] != c.cle[1]
                or c.parution == ici
                or c.cle in cles_par_disque[ici]
                or not meme_edition(c.album, p.titre)
            ):
                continue
            # Même place sur le même disque (graphies propres à chaque source :
            # « Intro Pr Daniel » / « Intro pour Daniel ») ; jamais sur un disque
            # en plusieurs volets, où la place ne dit pas le volet.
            if piste.numero and piste.disque in (None, 1) and c.numero == piste.numero:
                return True
            if piste.duree and c.duree and abs(piste.duree - c.duree) <= 1:
                return True
        return False

    candidates: list[tuple[ParutionExterne, PisteExterne, str, tuple]] = []
    for p in sorted(parutions, key=_rang_du_disque):
        motif = motif_d_ecart(p)
        if motif:
            plan.parutions_ecartees.append(f"{p.titre} ({p.source}) : {motif}")
            continue
        partage = len(p.artistes) > 1
        sur_le_disque = {c.cle for c in connues if c.titre and meme_edition(c.album, p.titre)}
        complet = len(sur_le_disque) >= len(p.pistes)
        # Un échantillon (« 6 extraits de l'album ») réemploie l'intro du disque.
        deja = sum(
            connue(p, x, t, cle_de_version(t))
            for x in p.pistes
            if normalize_title(t := titre_net(titre_sans_l_artiste(x.titre, nom_artiste)))
        )
        reemploi = not sur_le_disque and deja * 2 >= len(p.pistes)
        for piste in p.pistes:
            titre = titre_net(titre_sans_l_artiste(piste.titre, nom_artiste))
            if not normalize_title(titre):
                continue
            etrangere = bool(piste.artistes) and not _est_lui(piste.artistes, nom_artiste)
            if (
                _BRUIT.search(titre)
                or (etrangere and partage)
                or (etrangere and normalize_name(piste.artistes[0]) in _PERSONNE)
            ):
                plan.bruit += 1
                continue
            if normalize_title(titre) in titres_supprimes:
                plan.supprimees += 1
                continue
            cle = cle_de_version(titre)
            if (
                connue(p, piste, titre, cle)
                or (complet and not cle[1])
                or (reemploi and titre_generique(titre))
            ):
                plan.deja_en_base += 1
                continue
            candidates.append((p, piste, titre, cle))
    # Les originaux d'abord : une version suit le sien, créé ou non.
    for p, piste, titre, cle in sorted(candidates, key=lambda c: bool(c[3][1])):
        if connue(p, piste, titre, cle):
            plan.deja_en_base += 1
            continue
        motif = _doute(titre, cle, connues, p, piste, nom_artiste)
        if motif:
            plan.douteuses.append(f"{titre} [{p.titre}, {p.source}] : {motif}")
            continue
        plan.a_creer.append((p, piste))
        connues.append(
            _Connue(titre, p.titre, piste.numero, piste.isrc, piste.duree, f"{p.source}:{p.id}")
        )
    return plan


#: Au-delà, un disque partagé ne dit pas qui joue quoi (*SIGNATAIRES_MAX* de
#: la participation).
_SIGNATAIRES_MAX = 3


def _doute(
    titre: str,
    cle,
    connues: list[_Connue],
    p: ParutionExterne,
    piste: PisteExterne,
    artiste: str,
) -> str | None:
    """PUR. Pourquoi cette piste inconnue ne se crée pas d'office, ou None."""
    souche, prise = cle
    if not piste.artistes and len(p.artistes) > _SIGNATAIRES_MAX:
        return "disque de plus de trois artistes, interprète de la piste non donné"
    souches = {c.cle[0]: c.titre for c in connues if c.cle[0]}
    if " / " in titre and any(
        cle_de_version(partie)[0] in souches for partie in titre.split(" / ") if partie.strip()
    ):
        return "réunit des morceaux connus"
    if prise:
        if original_de(titre, [_Titre(c.titre) for c in connues]) is not None:
            return None
        if any(names_match_as_words(artiste, d) for d in _decoupe(titre)[1]):
            return None
        return "version sans son original"
    if titre_generique(titre) or souche in souches:
        return None  # générique de son disque, ou original dont on n'a que des versions
    if any(souche in groupes for groupes in _sous_titres(connues)):
        return "sous-titre d'un morceau connu"
    # Deux pistes d'un même disque sont deux morceaux (« Intro Pr Daniel » /
    # « Outro Pr Daniel », Redbong).
    voisines = {cle_de_version(titre_net(x.titre))[0] for x in p.pistes}
    proche = next(
        (t for s, t in souches.items() if s not in voisines and _presque_egal(s, souche)), None
    )
    return f"proche de « {proche} »" if proche else None


@dataclass(frozen=True)
class _Titre:
    title: str


def _sous_titres(connues: list[_Connue]):
    for c in connues:
        if c.sous_titre:
            yield [_compact(d) for d in _decoupe(c.titre)[1]]


# ── Fiche (PUR) ──────────────────────────────────────────────────────────────
def _datetime(date: str | None) -> datetime | None:
    if not date:
        return None
    morceaux = [int(x) for x in date.split("-")] + [1, 1]
    return datetime(morceaux[0], morceaux[1] or 1, morceaux[2] or 1)


def fiche(artist, p: ParutionExterne, piste: PisteExterne) -> Track:
    """PUR. La fiche d'une piste hors plateformes, avec ses observations (une
    source à la fois : durée, date à la précision de la source, ISRC)."""
    titre = titre_net(titre_sans_l_artiste(piste.titre, artist.name))
    track = Track(title=clean_stored_title(titre), artist=artist)
    track.album = p.titre
    track.track_number = piste.numero
    track.release_date = _datetime(p.date)
    track.duration = piste.duree
    track.isrc = piste.isrc
    # Un disque de l'artiste garde TOUTES ses pistes (principe fondateur) : la
    # piste d'un autre naît avec lui en principal, sans featuring.
    autres = [a for a in piste.artistes if a and not names_match_as_words(a, artist.name)]
    lui = any(names_match_as_words(a, artist.name) for a in piste.artistes)
    if piste.artistes and not lui:
        track.primary_artist_name = autres[0]
    elif lui:
        # Invité : un autre ouvre le crédit, qui n'est pas celui du disque
        # (cosigné, il reste le sien : « Ill Bill, La Coka Nostra, Non Phixion »).
        if not names_match_as_words(piste.artistes[0], artist.name) and (
            piste.artistes[: len(p.artistes)] != p.artistes
        ):
            track.primary_artist_name = piste.artistes[0]
            track.is_featuring = True
            autres = autres[1:]
        track.credits = [Credit(name=a, role=CreditRole.FEATURED, source=p.source) for a in autres]
    track.release_observations.append(
        ReleaseObservation(
            title=p.titre,
            source=p.source,
            credited_artist_name=", ".join(p.artistes) or None,
            release_date=p.date,
            record_type=p.type,
            scope="own",
            external_release_id=p.id,
            external_track_id=piste.id_externe,
            disc_number=piste.disque,
            track_number=piste.numero,
            position_brute=piste.place_brute,
            upc=p.upc,
            nb_pistes=len(p.pistes),
        )
    )
    obs = []
    if piste.duree:
        obs.append(Observation("duration", piste.duree, p.source))
    if p.date:
        obs.append(Observation("release_date", p.date, p.source))
    if piste.isrc:
        obs.append(Observation("isrc", piste.isrc, p.source))
    track.observations = obs
    return track


def relier_a_son_original(track: Track, base: list, artist) -> None:
    """Une version (« La Moustafette (remix) », « Striptease (Rmx By DJ
    O'Legg) ») naît reliée à son original et en hérite, comme une version créée
    par la voie Deezer (`ecarts_deezer.creer_lignes`)."""
    from src.services.ecarts_deezer import artiste_de_l_original
    from src.utils import version_heritage
    from src.utils.version_descriptors import est_un_remix, porte_une_version

    if not porte_une_version(track.title) and not cle_de_version(track.title)[1]:
        return
    socle = version_heritage.socle_parmi(track.title, base) or original_de(track.title, base)
    if socle is None:
        return
    track.relationships = [
        {
            "type": "remix_of" if est_un_remix(track.title) else "version_of",
            "title": socle.title,
            "artist": artiste_de_l_original(socle, artist),
            "url": socle.genius_url,
            "track_id": socle.id,
        }
    ]
    track._relationships_pending = True
    modele = version_heritage.socle_de_version(track, base) or socle
    version_heritage.heriter(track, modele)


# ── Lecture des sources et écriture ──────────────────────────────────────────
@dataclass
class BilanHorsPlateformes:
    crees: list[str] = field(default_factory=list)
    parutions_ecartees: list[str] = field(default_factory=list)
    deja_en_base: int = 0
    supprimees: int = 0
    douteuses: list[str] = field(default_factory=list)
    #: Disques Deezer laissés à l'humain (homonyme ?) que ces parutions prouvent.
    disques_prouves: list[str] = field(default_factory=list)
    erreurs: list[str] = field(default_factory=list)


def lire_parutions(
    artist, *, musicbrainz=None, discogs=None
) -> tuple[list[ParutionExterne], list[str]]:
    """Les parutions des profils DONNÉS de l'artiste ; une source illisible est
    nommée dans les erreurs (le reste se crée quand même : chaque piste est
    jugée contre la base, une source muette ne crée rien à tort)."""
    parutions: list[ParutionExterne] = []
    erreurs: list[str] = []
    if musicbrainz is not None:
        liens = []
        if artist.discogs_id:
            liens.append(f"https://www.discogs.com/artist/{int(artist.discogs_id)}")
        if artist.spotify_id:
            liens.append(f"https://open.spotify.com/artist/{artist.spotify_id}")
        mbid = None
        try:
            for lien in liens:
                mbid = musicbrainz.artiste_par_lien(lien)
                if mbid:
                    break
            if mbid:
                parutions += [
                    depuis_musicbrainz(r) for r in musicbrainz.parutions_de_l_artiste(mbid)
                ]
            elif liens:
                logger.info(f"MusicBrainz ne relie aucun artiste aux profils de {artist.name}")
        except Exception as e:  # noqa: BLE001 — source nommée au bilan, l'étape continue
            logger.warning(f"MusicBrainz illisible pour {artist.name} : {e}")
            erreurs.append(f"MusicBrainz : {e}")
    if discogs is not None and artist.discogs_id:
        lues = discogs.parutions_principales(int(artist.discogs_id))
        if lues is None:
            erreurs.append("Discogs : parutions illisibles")
        else:
            parutions += [depuis_discogs(d) for d in lues]
    return parutions, erreurs


def disques_prouves(parutions: list[ParutionExterne], ecarts: list, deezer_id) -> set[int]:
    """PUR. Les disques Deezer que la règle des homonymes retient (« disque entier
    inconnu, genre Jazz ») et que MusicBrainz ou Discogs, lus par le profil de
    l'artiste, lui donnent : le même disque ET la moitié au moins de ses pistes.
    Un titre de disque seul ne prouve rien. (*Sula Bassana* de 20Syl, 2026-12-19.)"""
    prouves: set[int] = set()
    albums = {
        e.album.id: e.album
        for e in ecarts
        if e.disque_etranger and deezer_id and e.album.artist_id == int(deezer_id)
    }
    for aid, album in albums.items():
        pistes = {cle_de_version(e.piste.title) for e in ecarts if e.album.id == aid}
        for p in parutions:
            if motif_d_ecart(p) or not meme_edition(album.title, p.titre):
                continue
            if 2 * len(pistes & {cle_de_version(x.titre) for x in p.pistes}) >= len(pistes):
                prouves.add(aid)
    return prouves


def lever_le_doute(dm, artist, parutions: list[ParutionExterne], bilan_ecarts) -> list[str]:
    """Rend au correcteur du panneau les écarts d'un disque PROUVÉ : ses règles
    habituelles les jugent et les créent, « ↩ Rétablir » les annule. Rien n'est
    créé ici. Rend les titres des disques."""
    from src.services.ecarts_deezer import enregistrer_signalements

    prouves = disques_prouves(parutions, bilan_ecarts.ecarts, artist.deezer_id)
    if not prouves:
        return []
    titres = set()
    for e in bilan_ecarts.ecarts:
        if e.disque_etranger and e.album.id in prouves:
            e.disque_etranger = False
            e.motifs = [m for m in e.motifs if "homonyme sur le même profil" not in m]
            titres.add(e.album.title)
    enregistrer_signalements(dm, artist, bilan_ecarts)
    logger.info(f"💿 Disque(s) prouvé(s) par MusicBrainz / Discogs : {', '.join(sorted(titres))}")
    return sorted(titres)


@dataclass(frozen=True)
class _Piste:
    """Une piste connue sans être une fiche de l'artiste."""

    title: str
    album: str | None = None
    track_number: int | None = None
    isrc: str | None = None
    duration: int | None = None


def fiches_connues(dm, artist) -> list:
    """Les fiches de l'artiste, de ses formations — PROPOSÉES comprises : le maxi
    *Malade*, que Discogs donne à 20Syl, est de Hocus Pocus, lien encore à
    confirmer — et les titres des fiches fusionnées dans les siennes."""
    from src.utils.corrections_fiches import titres_absorbes

    connues = list(dm.discographie_reunie(artist))
    for r in dm.get_artist_relations(artist.id, status=None):
        if r.kind == "member_of" and r.status == "proposed":
            formation = dm.get_artist_by_name(r.related_name)
            if formation is not None and formation.id != artist.id:
                connues += dm.get_artist_tracks(formation.id)
    connues += [_Piste(titre, t.album) for t in list(connues) for titre in titres_absorbes(t)]
    return connues


def pistes_du_profil(dm, artist, bilan_ecarts) -> list[_Piste]:
    """Les pistes que la voie Deezer traite : les disques de SON profil lus dans
    le même run, et les écarts qui attendent au panneau « À trancher » (Deezer
    non lu dans ce run : elles seraient créées à côté, sans leur ID)."""
    if not artist.deezer_id:
        return []
    pistes = [
        _Piste(p.title, a.title, p.position, p.isrc, p.duration)
        for a in (bilan_ecarts.albums if bilan_ecarts is not None else ())
        if a.artist_id == int(artist.deezer_id)
        for p in a.pistes
    ]
    for s in dm.signalements_revue(artist.id):
        ecart = s["preuves"].get("ecart") or {}
        if s["detecteur"] in ("deezer_absent", "deezer_album_absent") and ecart.get("piste"):
            x, a = ecart["piste"], ecart.get("album") or {}
            pistes.append(
                _Piste(
                    x.get("title") or "",
                    a.get("title"),
                    x.get("position"),
                    x.get("isrc"),
                    x.get("duration"),
                )
            )
    return pistes


def completer(
    dm,
    artist,
    *,
    musicbrainz=None,
    discogs=None,
    titres_supprimes: set[str] = frozenset(),
    ecarts_deezer=None,
    should_stop=lambda: False,
) -> BilanHorsPlateformes:
    """Crée les pistes hors plateformes de l'artiste (après la voie Deezer).
    `ecarts_deezer` : le `BilanEcarts` du même run — ses disques douteux que ces
    parutions prouvent sont rendus au correcteur, ses pistes ne se recréent pas."""
    bilan = BilanHorsPlateformes()
    parutions, bilan.erreurs = lire_parutions(artist, musicbrainz=musicbrainz, discogs=discogs)
    if ecarts_deezer is not None:
        bilan.disques_prouves = lever_le_doute(dm, artist, parutions, ecarts_deezer)
    # Ses groupes compris : le maxi *Malade*, que Discogs donne à 20Syl, est de
    # Hocus Pocus, dont les fiches sont déjà en base.
    plan = planifier(
        parutions,
        fiches_connues(dm, artist) + pistes_du_profil(dm, artist, ecarts_deezer),
        artist.name,
        titres_supprimes=titres_supprimes,
    )
    bilan.douteuses = plan.douteuses
    bilan.parutions_ecartees = plan.parutions_ecartees
    bilan.deja_en_base, bilan.supprimees = plan.deja_en_base, plan.supprimees
    types_poses: set[str] = set()
    base = dm.get_artist_tracks(artist.id)
    for p, piste in plan.a_creer:
        if should_stop():
            logger.info("⏹️ Parutions hors plateformes : arrêt demandé")
            break
        track = fiche(artist, p, piste)
        # Sans page Genius, `save_track` écrit SUR la fiche au même titre, à page
        # Genius ou non (l'« Outro » de Paco, `ecarts_deezer.creer_lignes`).
        titres = {t.title for t in base}
        if track.title in titres and titre_generique(track.title):
            track.title = clean_stored_title(generique_de_son_disque(track.title, p.titre))
        if track.title in titres:
            bilan.douteuses.append(f"{track.title} [{p.titre}, {p.source}] : titre déjà pris")
            continue
        relier_a_son_original(track, base, artist)
        dm.save_track(track)
        dm.record_pending(track)
        base.append(track)
        if track.observations:
            dm.upsert_observations(track.id, track.observations)
        if p.type and p.titre not in types_poses:
            dm.set_album_record_type(artist.id, p.titre, p.type)
            types_poses.add(p.titre)
        bilan.crees.append(f"{track.title} [{p.titre}, {p.source}]")
    for ligne in bilan.parutions_ecartees:
        logger.info(f"   écartée : {ligne}")
    for ligne in bilan.douteuses:
        logger.info(f"   non créée, à voir : {ligne}")
    logger.info(
        f"💿 Hors plateformes : {len(bilan.crees)} fiche(s) créée(s), "
        f"{bilan.deja_en_base} piste(s) déjà en base, {len(bilan.parutions_ecartees)} "
        f"parution(s) écartée(s)"
    )
    return bilan
