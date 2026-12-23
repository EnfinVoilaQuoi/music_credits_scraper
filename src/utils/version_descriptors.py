"""Descripteurs de version d'un titre : rendition, remix, ou rien.

Un titre Spotify (ou Genius) porte souvent, après ` - ` ou entre parenthèses
finales, ce qui distingue une VERSION d'un morceau de son socle :

    « DKR - Bonus Track »                   → RENDITION  (socle « DKR »)
    « Le cœur des filles - Unplugged »      → RENDITION
    « Facts (Charlie Heat Version) »        → RENDITION  (« Version » l'emporte)
    « Dolce Camara - Snight B Remix »       → REMIX_NAMED, remixeur « Snight B »
    « 5G Remix » / « XNX (feat. SCH) - RMX » → REMIX_BARE (aucun remixeur nommé)
    « Matrix (Intro) » / « Interlude * »    → NONE       (le titre EST le morceau)

La taxonomie (décision utilisateur, 2026-09-21) :
  · une RENDITION est une autre prise du MÊME morceau par l'artiste (live,
    radio edit, acoustique, instrumental, démo, bonus track, remaster, sped up /
    slowed, chopped & screwed, « Version X ») — elle se RATTACHE au morceau
    souche, ses streams s'affichent après le total sans y entrer ;
  · un REMIX est retravaillé par quelqu'un : par un TIERS (remixeur nommé,
    l'artiste y tient un rôle secondaire) ou en COLLABORATION (nouveaux invités,
    l'artiste reste principal). Le remixeur nommé n'est qu'un DÉFAUT de
    proposition : c'est l'humain qui tranche, jamais ce module.

Le vocabulaire est FERMÉ, comme `title_matching._MARQUEURS_EDITION` : un mot hors
liste ne fait pas un descripteur (« Rentre dans le Cercle - Belgique #1 »,
« L'augmentation - Pt. 2 » restent des titres entiers). Un seul verdict, un seul
endroit : les indices du dialogue Kworb et le gate d'identité Spotify
(« la base attend « X (Remix) », Spotify sert « X » ») passent tous par ici.
Module PUR : aucune I/O, aucune dépendance au reste du projet hors
`title_matching`.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache

from src.utils.title_matching import normalize_title, strip_featuring


class Kind(StrEnum):
    NONE = "none"
    RENDITION = "rendition"
    REMIX_NAMED = "remix_named"
    REMIX_BARE = "remix_bare"


@dataclass(frozen=True)
class Variant:
    #: Titre sans son descripteur (featurings retirés, graphie conservée).
    socle: str
    #: Le descripteur tel qu'écrit (« Snight B Remix »), None si NONE.
    descriptor: str | None
    kind: Kind
    #: Remixeur en graphie d'origine (REMIX_NAMED seulement).
    remixer: str | None = None
    #: Édition de DIFFUSION (« Radio Edit », « Explicit Version », « 2011
    #: Remaster ») : même enregistrement, même fiche (décision utilisateur
    #: 2026-09-24). Le titre vaut alors `NONE` — c'est le morceau — et le libellé
    #: de l'édition est gardé ici.
    edition: str | None = None

    @property
    def est_remix(self) -> bool:
        return self.kind in (Kind.REMIX_NAMED, Kind.REMIX_BARE)


#: Mots qui, entre parenthèses, désignent le morceau LUI-MÊME et non une version
#: (« Matrix (Intro) » est un morceau nommé Matrix, pas une intro de Matrix).
MOTS_DE_MEME_MORCEAU = frozenset({"intro", "outro", "interlude", "skit", "prelude"})

#: Une autre prise du même morceau par l'artiste.
RENDITION_WORDS = frozenset(
    {
        "live",
        "unplugged",
        "acoustic",
        "acoustique",
        "instrumental",
        # Le français (IAM « La fin de leur monde (Instrumentale) », 2026-11-23).
        "instrumentale",
        "demo",
        "radio",
        "edit",
        "edited",
        "version",
        "bonus",
        "remaster",
        "remastered",
        "remasterise",  # Oxmo « Le tango des belles dames - Remasterisé »
        "remasterisee",
        "sped",
        "slowed",
        "chopped",
        "screwed",
        "crewed",  # « $crewed » une fois le « $ » écrasé par la normalisation
        "cappella",
        "acapella",
        "extended",
        "symphonic",
        "symphonique",
        "session",
        "piano",
        "stripped",
        "solo",
        "mixed",  # tag Genius « [Mixed] » des versions DJ-mix
        "original",
        # 2026-09-28 — les versions INÉDITES des pages Genius (fuites) : sans ces
        # mots, « All Day (Kendrick Lamar Reference) » passait pour l'original et
        # recevait son LRC, sa durée, son BPM et sa tonalité SongBPM.
        "reference",
        "ref",
        "snippet",
        "alternate",
        "alt",
        "og",
        "sessions",  # « AOL Sessions »
        "orchestral",
        # Une version PUBLIÉE puis retouchée (« FE!N (First Edition Version) » —
        # UTOPIA modifié après sa sortie ; le premier pressage de BULLY) : mots
        # composés, « first » seul ferait de « (First Time) » un descripteur.
        "firstedition",
        "firstpressing",
        "colors",  # « Loup noir - A COLORS SHOW » : la session live d'un morceau
        # 2026-10-14 — une REPRISE : Kanye « Paradise (Jeremih Cover) »
        # portait l'ID de « Paradise ». Autre voix, autre production.
        "cover",
    }
)

#: Mots composés lus comme UN mot de vocabulaire (cf. `_tokens`).
_MOTS_COMPOSES = (
    (re.compile(r"\bfirst\s+edition\b"), "firstedition"),
    (re.compile(r"\bfirst\s+pressing\b"), "firstpressing"),
    # « Intro (Mix-Tape Evolution) » est l'intro d'une MIXTAPE, pas un remix
    # (2026-10-11 : lue « remix nu », son original devenait l'Intro d'un autre projet).
    (re.compile(r"\bmix\s+tapes?\b"), "mixtape"),
    # 2026-10-25 — « Speed Up », « Speedup », « Spedup » : les autres graphies
    # de « Sped Up » (SDM « Catalina (Speed up) », Kanye « Jesus (Speed Up) »
    # passaient pour l'original). « Speed » seul n'est pas un descripteur.
    (re.compile(r"\bspeed\s*up\b|\bspedup\b"), "sped"),
    # 2026-12-23 — les graphies d'« a cappella » (« (Acappella) » d'Outkast,
    # « (Accapella) » de Youssoupha) et « Instru » : hors du vocabulaire, elles
    # se fondaient dans l'original (« Menace de mort (Instru) » rattachée en
    # édition de « Menace de mort »). « Instru » en FIN seulement : « (instru :
    # Fonky Flav') » nomme le beatmaker d'un clip chanté (1995).
    (re.compile(r"\bac{1,2}ap{1,2}el{1,2}as?\b"), "acapella"),
    (re.compile(r"\binstrus?\s*$"), "instrumental"),
)

#: Un groupe qui porte l'un de ces mots n'est PAS une version : « Return of the
#: Moon Man (Original Score) » est une bande originale.
_HORS_VERSION = frozenset({"score", "soundtrack"})

#: « [V3] », « (V10) » : une prise numérotée (Kanye West en compte des centaines).
_NUMERO_DE_VERSION = re.compile(r"^v\d{1,2}$")

#: Un retravail par quelqu'un. Le mot se lit en FIN de descripteur, le remixeur
#: étant ce qui le précède.
#: « Freemix » (2026-10-14) : un couplet posé sur le remix d'un autre — Travis
#: Scott « Know No Better (Afrojack Freemix) » passait pour l'original.
REMIX_WORDS = ("remix", "rmx", "dub", "mix", "bootleg", "rework", "flip", "refix", "freemix")

#: Mots qui précèdent « Remix » sans nommer personne (« Club Remix », « Radio
#: Mix », « 2021 Remix Extended ») : un remix ainsi qualifié reste NU.
_MOTS_NEUTRES = frozenset(
    {
        "club",
        "radio",
        "extended",
        "edit",
        "version",
        "original",
        "official",
        "continuous",
        "the",
        "le",
        "la",
        "les",
        "a",
        "an",
        "de",
        "du",
        "new",
        "full",
        "vocal",
        "instrumental",
        "main",
        "single",
        "album",
    }
)

#: Édition de DIFFUSION : le MÊME enregistrement coupé, censuré ou remasterisé
#: (décision utilisateur 2026-09-24 : « aucun intérêt à avoir deux fiches »).
#: Un mot FORT est exigé — « Version 2006 » (Diam's « Marine ») est une autre
#: prise, « Album Version » une simple édition ; « Edit » seul désigne souvent
#: un remix léger (« Martin Jensen Edit »).
DIFFUSION_FORTS = frozenset(
    {
        "radio",
        "clean",
        "superclean",  # Eminem « Shake That (Album Version Edited - SUPERCLEAN) »
        "explicit",
        "dirty",
        "album",
        "single",
        "edited",
        "remaster",
        "remastered",
        "remasterise",
        "remasterisee",
        "remast",  # abréviation du SNEP (« JE DANSE LE MIA REMAST 2016 »)
        # « (Bonus Track) » : le même enregistrement rangé en fin de disque
        # (décision utilisateur 2026-10-15). Mesuré le 2026-10-14 : Deezer et
        # Apple le placent comme le titre nu (PLK « Enfant du hall (Bonus
        # Track) » / « Enfant du hall », même place du même UPC) ; le corpus
        # de paires en montrait 4 paires de fiches doublons.
        "bonus",
        "mono",
        "stereo",
        "censored",
        "uncensored",
    }
)
_DIFFUSION_COMPAGNONS = frozenset({"version", "edit", "mix", "the", "track"})
#: Le degré d'une version CENSURÉE (« Super Clean », « Extra Clean ») : seulement
#: à côté de « clean », sinon ces mots gardent leur sens (2026-12-22).
_DEGRES_DE_CENSURE = frozenset({"super", "extra", "squeaky"})
#: Le jubilé d'un REMASTER (« 30 Years Remaster », « 25th Anniversary
#: Remaster ») n'en fait pas une autre prise ; sans lui, « 25 Year Remix » et
#: « 30 Years » gardent leur sens (House of Pain, 2026-11-25).
_REMASTERS = frozenset({"remaster", "remastered", "remasterise", "remasterisee"})
_JUBILE_RE = re.compile(r"years?|anniversary|\d+(?:st|nd|rd|th)")

_VOCABULAIRE = RENDITION_WORDS | frozenset(REMIX_WORDS) | DIFFUSION_FORTS

_REMIX_RE = re.compile(r"\b(" + "|".join(REMIX_WORDS) + r")\b(?![\s\-]*tapes?\b)", re.IGNORECASE)
_REMIX_DE_RE = re.compile(r"\b(?:remix|rmx)\s+(?:de|par|by)\s+(\S.*)$", re.IGNORECASE)
_GROUPE_FINAL_RE = re.compile(r"\s*[\(\[]([^()\[\]]*)[\)\]]\s*$")
_TIRET_RE = re.compile(r"\s+[-–—]\s+")
_CITATION_RE = re.compile(r"[\"“”]([^\"“”]*)[\"“”]|(?<!\w)'([^']*)'(?!\w)")
_ANNEE_RE = re.compile(r"\b(19|20)\d{2}\b")


#: Ce qui peut accompagner un mot de même morceau sans lui donner d'identité.
_NUMEROTATION = frozenset({"part", "pt", "partie", "vol", "chapitre"})


def titre_generique(titre: str | None) -> bool:
    """PUR. Le titre ne désigne-t-il qu'une PLACE dans un projet (« Intro »,
    « Interlude * », « Intro (0.9) », « Interlude ****** (Pt. 3) ») ?

    Chaque projet a son intro, parfois plusieurs interludes : un tel titre ne
    désigne jamais une fiche à lui seul — l'album ou l'identifiant tranche.
    « Matrix (Intro) » n'est PAS générique (le morceau s'appelle Matrix).
    """
    mots = _tokens(strip_featuring(titre or ""))
    if not set(mots) & MOTS_DE_MEME_MORCEAU:
        return False
    return all(m in MOTS_DE_MEME_MORCEAU or m in _NUMEROTATION or m.isdigit() for m in mots)


def est_skit(titre: str | None) -> bool:
    """PUR. Le titre se dit-il un skit (« Paul (Skit) », « Skit », « Steve
    Berman Skit ») ? Un skit récurrent porte le même nom d'un disque à l'autre
    sans être le même enregistrement (Eminem : « Paul », « Steve Berman »,
    « Curtains Up », 2026-11-13)."""
    return "skit" in _tokens(strip_featuring(titre or ""))


_GROUPE_FINAL = re.compile(r"^(?P<titre>.*?)\s*[\(\[](?P<groupe>[^\(\)\[\]]+)[\)\]]\s*$")


_SEGMENT_FINAL = re.compile(r"^(?P<titre>.*?)\s+[-–]\s+(?P<groupe>\S.*)$")

#: « Savoir & vivre ensemble » / « Savoir et Vivre Ensemble » : `normalize_title`
#: retire l'esperluette et garde le mot.
_LIAISONS_DE_DISQUE = frozenset({"et", "and"})


def _sans_liaison(nu: str) -> str:
    """PUR. Un nom de disque déjà normalisé, sans ses liaisons ni ses espaces."""
    return "".join(m for m in nu.split() if m not in _LIAISONS_DE_DISQUE)


def generique_a_sous_titre(titre: str | None) -> bool:
    """PUR. Un titre générique suivi d'un sous-titre, quel qu'il soit : « Intro
    (Capitale Du Crime) », « Outro [Fréquences sombres] », « Intro - CDCR ». Le
    sous-titre NOMME un disque : la fiche n'est pas l'« Intro » nue d'un autre.
    Contrairement à `titre_sans_son_disque`, le nom n'a pas à être celui de
    l'album de la fiche (« Ils sont pas au courant, Vol. 1 » pour *I.S.P.A.C 1*)."""
    titre = strip_featuring(titre or "")
    if titre_generique(titre):
        return False
    m = _GROUPE_FINAL.match(titre) or _SEGMENT_FINAL.match(titre)
    return bool(m) and titre_generique(m["titre"])


def titre_sans_son_disque(titre: str | None, album: str | None, annee: str | None = None) -> str:
    """PUR. Le titre générique sans le nom de SON disque, que Genius ajoute
    pour distinguer ses intros : « Intro (0.9) » sur *0.9* → « Intro »,
    « Intro (Vieilles merdes vol.II) » sur *Vieilles Merdes, Vol. II*. Là où
    Deezer et Spotify écrivent « Intro » (Booba, 2026-10-18 : l'Intro de
    *0.9* proposée absente chez Deezer, son ID refusé chez Spotify). Rendu
    inchangé si le groupe final n'est pas le disque de la fiche. Aussi en segment
    final, à la liaison près (« Intro - Savoir et Vivre Ensemble » sur *Savoir &
    vivre ensemble*, 2026-11-06). Avec `annee` (celle de la sortie de la
    fiche), l'année entre parenthèses part aussi : « Outro (2026) » sur *Les
    monstres* (2026), où Deezer écrit « Outro » (Sheldon, 2026-12-18)."""
    titre = titre or ""
    m = _GROUPE_FINAL.match(titre) or _SEGMENT_FINAL.match(titre)
    if not m or not titre_generique(m["titre"]):
        return titre
    if annee and m["groupe"].strip() == str(annee)[:4]:
        return m["titre"]
    if not album:
        return titre
    groupe = _sans_liaison(normalize_title(m["groupe"]))
    if groupe and groupe == _sans_liaison(normalize_title(album)):
        return m["titre"]
    if _sigle_du_disque(m["groupe"], album):
        return m["titre"]
    return titre


def _sigle_du_disque(groupe: str, album: str) -> bool:
    """Le groupe est le SIGLE du disque, ses initiales (trois au moins) :
    « Intro - CDCR » sur *CAPITALE DU CRIME RADIO*, où Deezer écrit « Intro »
    (La Fouine, 2026-12-18)."""
    lettres = "".join(ch for ch in normalize_title(groupe) if ch.isalnum())
    initiales = "".join(mot[0] for mot in normalize_title(album).split() if mot[:1].isalnum())
    return len(lettres) >= 3 and lettres == initiales


#: Un groupe entre parenthèses ou crochets. UNE définition : une seconde, plus bas,
#: remplaçait celle-ci en silence (crible `test_noms_de_module_uniques`, 2026-11-25).
_GROUPE = re.compile(r"[\(\[]([^\)\]]*)[\)\]]")


def titre_sans_sous_titre(titre: str | None) -> str | None:
    """PUR. Le titre sans ses SOUS-TITRES : les groupes entre parenthèses ou
    crochets qui ne portent aucun mot de version (« Make Her Say (I Poke Her
    Face) » → « Make Her Say », « Man on the Moon (The Anthem) », « La Tess
    (Sambterlude) »). Les plateformes et les vidéos les omettent souvent ; un
    descripteur (« (Live) », « (Remix) ») reste, lui. None s'il n'y a rien à
    retirer, ou si ce qui reste est vide ou GÉNÉRIQUE (« Intro (A2) » : la
    parenthèse seule le distingue). Sert la RESSEMBLANCE du score de recherche
    YouTube (2026-10-25) ; le juge des vidéos Genius (`video_nommee.video_nomme`),
    qui ne juge pas la version, retire, lui, TOUS les groupes."""
    if not titre:
        return None
    sans = _GROUPE.sub(lambda m: m[0] if _porte_vocabulaire(m[1]) else "", titre).strip()
    if not sans or sans == titre.strip() or titre_generique(sans):
        return None
    return sans


def sous_titres(titre: str | None) -> list[str]:
    """PUR. Les SOUS-TITRES du titre, tels qu'écrits : ses groupes entre
    parenthèses ou crochets qui ne portent aucun mot de version, featuring
    retiré (« C'est nous les condés (Police Nationale) » → [« Police
    Nationale »] ; « Suzy (Live) » → []). Le pendant de `titre_sans_sous_titre`."""
    if not titre:
        return []
    return [
        m[1].strip()
        for m in _GROUPE.finditer(strip_featuring(titre))
        if m[1].strip() and not _porte_vocabulaire(m[1])
    ]


def _tokens(texte: str) -> list[str]:
    """Mots normalisés d'un descripteur (ascii, minuscules, ponctuation écrasée).

    Pas `normalize_title` : elle colle un chiffre au mot qui le précède
    (« Version 2006 » → « version2006 »), ce qui cacherait le mot de vocabulaire.
    """
    texte = unicodedata.normalize("NFKD", texte).encode("ascii", "ignore").decode("ascii")
    texte = re.sub(r"[^\w\s]", " ", texte).lower()
    for motif, mot in _MOTS_COMPOSES:
        texte = motif.sub(mot, texte)
    return texte.split()


def _porte_vocabulaire(texte: str) -> bool:
    tokens = _tokens(texte)
    if _HORS_VERSION & set(tokens):
        return False
    return any(t in _VOCABULAIRE or _NUMERO_DE_VERSION.match(t) for t in tokens)


#: Le contenu d'un groupe IMBRIQUÉ lisible : un texte, puis UN groupe final
#: (« Grandtheft Remix (Clean) », « Junior Sanchez (Deep In The Sheets Remix) »).
_CONTENU_IMBRIQUE = re.compile(r"^(?P<a>[^\(\)\[\]]*?\S)\s*[\(\[](?P<b>[^\(\)\[\]]*\S)\s*[\)\]]$")


def _groupe_final_imbrique(titre: str) -> tuple[int, str, list[str]] | None:
    """Le groupe final du titre quand il en CONTIENT un autre, à sa fin :
    `(début, contenu, [texte, groupe intérieur])` — « … [Grandtheft Remix
    (Clean)] » → `[« Grandtheft Remix », « Clean »]`. None sinon : pas de
    groupe final, groupe simple (`_GROUPE_FINAL_RE` le lit), groupe intérieur
    au milieu (« (GOOD (DON'T DIE) Original) ») ou sur plusieurs niveaux."""
    t = titre.rstrip()
    if not t or t[-1] not in ")]":
        return None
    profondeur = 0
    for i in range(len(t) - 1, -1, -1):
        if t[i] in ")]":
            profondeur += 1
        elif t[i] in "([":
            profondeur -= 1
            if profondeur == 0:
                contenu = t[i + 1 : -1].strip()
                m = _CONTENU_IMBRIQUE.match(contenu)
                if not m:
                    return None
                return i, contenu, [m.group("a").strip(), m.group("b").strip()]
    return None


def _sans_fermantes_en_trop(titre: str) -> str:
    """Les « ) » FINALES sans ouvrante, saisies en trop par Genius : « H.O.O.D
    (Sam Interface Remix Instrumental)) » (KNEECAP, 2026-12-06) ne se lisait
    plus comme une version — tout le titre devenait le socle. Seule la queue
    est touchée ; 3 titres sur la base entière."""
    while titre.endswith(")") and titre.count(")") > titre.count("("):
        titre = titre[:-1].rstrip()
    return titre


_OUVRANTES = {")": "(", "]": "["}
#: Une captation nommée par son année, devant « (Live) » : « Bercy 2008 (Live) ».
_CAPTATION = re.compile(r"^\S+ (?:19|20)\d\d\s*[(\[]live\b", re.IGNORECASE)
_PREMIER_GROUPE = re.compile(r"[(\[].*$", re.DOTALL)


def _couper_au_tiret(titre: str) -> list[str]:
    """Le titre coupé au ` - ` qui ouvre son DESCRIPTEUR : le premier dont le
    segment porte lui-même un mot de version. Coupé au premier tiret venu, « Enfant
    du destin - David - Acoustic » avait pour socle « Enfant du destin », et les
    sept acoustiques de Médine n'étaient qu'un morceau (2026-12-22 : deux portaient
    les paroles d'une autre).

    Un mot de version dans le groupe FINAL (« A - B (Remix) ») n'est pas celui du
    segment : le groupe se pèle ensuite, sans couper. Sinon (« A - B (Hydro Remix)
    FREE DL », « Booba - Du biff (Instrumental) (Son Officiel) »), le premier
    tiret, comme avant.

    Jamais dans un groupe fermé : le tiret d'« ATLiens (Bad Boy Remix -
    Instrumental) » appartient à la parenthèse (2026-12-19). Une parenthèse jamais
    refermée ne protège rien. Une captation nommée (« X - Bercy 2008 (Live) »)
    reste un descripteur entier."""
    tirets = []
    for m in _TIRET_RE.finditer(titre):
        avant, apres = titre[: m.start()], titre[m.end() :]
        if not any(avant.count(o) > avant.count(f) and f in apres for o, f in ("()", "[]")):
            tirets.append(m)
    if not tirets:
        return [titre]
    premier = [titre[: tirets[0].start()], titre[tirets[0].end() :]]
    if _porte_vocabulaire(premier[0]):
        # « Throw It In The Bag Remix - Digital 45 - Explicit Version » : la version
        # est déjà dans le titre, la suite n'en est que le support.
        return premier
    for m, suivant in zip(tirets, [*tirets[1:], None], strict=True):
        segment = titre[m.end() : suivant.start() if suivant else len(titre)]
        # « X - (Demo V2) » : le segment n'est QUE son groupe.
        if _porte_vocabulaire(_PREMIER_GROUPE.sub("", segment).strip() or segment):
            return [titre[: m.start()], titre[m.end() :]]
    final = titre[titre.rstrip().rfind(_OUVRANTES.get(titre.rstrip()[-1:], " ")) :]
    if final[:1] in "([" and _porte_vocabulaire(final) and not _CAPTATION.search(premier[1]):
        return [titre]
    return premier


def _sans_edition_au_tiret(contenu: str) -> list[str]:
    """Le contenu d'un groupe, son ÉDITION de diffusion finale à part :
    « Chab Remix - Radio Edit » → `[« Chab Remix », « Radio Edit »]`, comme les
    deux groupes « (Chab Remix) (Radio Edit) ». Entier si la fin n'est pas une
    édition ou si le début ne porte aucune version."""
    parts = _TIRET_RE.split(contenu)
    debut = " - ".join(parts[:-1])
    if len(parts) > 1 and est_edition_de_diffusion(parts[-1]) and _porte_vocabulaire(debut):
        return [debut, parts[-1]]
    return [contenu]


def _detacher_descripteur(titre: str) -> tuple[str, list[str]]:
    """Sépare le titre de ses descripteurs candidats, dans l'ordre d'apparition.

    Trois formes, de la plus sûre à la moins sûre :
      1. tout ce qui suit le premier ` - ` (convention Spotify — les segments
         suivants sont conservés : « Live Symphonic - Paris La Défense Aréna ») ;
      2. les groupes finaux entre parenthèses ou crochets, pelés un à un
         (« Praise God (DANNE Remix) [Mixed] » en donne deux) ; un groupe qui en
         CONTIENT un à sa fin en donne deux aussi (« [Grandtheft Remix
         (Clean)] », `_groupe_final_imbrique`) ;
      3. un dernier mot nu « Remix » / « RMX » (« 5G Remix »).
    Un segment n'est retenu comme descripteur que s'il PORTE un mot du
    vocabulaire ; sinon il reste dans le titre.
    """
    groupes: list[str] = []
    parts = _couper_au_tiret(titre)
    if len(parts) == 2 and _porte_vocabulaire(parts[1]):
        titre, queue = parts[0], parts[1]
        groupes.append(queue)
    # Groupes finaux — pelés tant qu'ils portent du vocabulaire (ou un mot de
    # même morceau, qui arrête la lecture sans faire de descripteur).
    while True:
        m = _GROUPE_FINAL_RE.search(titre)
        imbrique = None if m else _groupe_final_imbrique(titre)
        if imbrique is not None:
            # « X [A (B)] » se lit « X (A) (B) » (2026-10-30) : « Whole Lotta
            # Lovin' [Grandtheft Remix (Clean)] » est le remix Grandtheft en
            # édition Clean, pas l'original.
            debut, contenu, sous_groupes = imbrique
            tokens = _tokens(contenu)
            if (tokens and all(t in MOTS_DE_MEME_MORCEAU for t in tokens)) or not (
                _porte_vocabulaire(contenu)
            ):
                break
            avant = titre[:debut].strip()
            if not avant:
                break
            titre = avant
            groupes[0:0] = sous_groupes
            continue
        if not m or not m.group(1).strip():
            break
        contenu = m.group(1).strip()
        tokens = _tokens(contenu)
        if tokens and all(t in MOTS_DE_MEME_MORCEAU for t in tokens):
            break
        if not _porte_vocabulaire(contenu):
            break
        # Un titre fait du SEUL groupe (« (Fivio Foreign Reference Track) »,
        # segment d'un titre de vidéo) reste le titre : le peler ne laissait
        # rien, l'ancien `or titre` le gardait et la boucle tournait sans fin
        # (simulation figée 7 h sur « 530 (Reference) », 2026-10-27).
        avant = titre[: m.start()].strip()
        if not avant:
            break
        titre = avant
        groupes[0:0] = _sans_edition_au_tiret(contenu)
    # Dernier mot nu : « 5G Remix », « Décadent instrumental ». Pas « live »
    # (« Long Live » est un titre) ni les mots d'édition.
    m = re.search(
        r"\s+(remix|rmx|instrumentale?|acoustic|acoustique|unplugged)$", titre, re.IGNORECASE
    )
    if m and titre[: m.start()].strip():
        groupes.append(m.group(1))
        titre = titre[: m.start()].strip()
    return titre.strip(), groupes


def _remixeur(descripteur: str) -> str | None:
    """Ce qui précède le mot de remix, débarrassé des citations, années et mots
    neutres — ou None si rien ne nomme personne."""
    avant = _REMIX_RE.split(descripteur, maxsplit=1)[0]
    avant = _CITATION_RE.sub(" ", avant)
    avant = _ANNEE_RE.sub(" ", avant)
    mots = avant.split()
    while mots and normalize_title(mots[0]) in _MOTS_NEUTRES:
        mots.pop(0)
    while mots and normalize_title(mots[-1]) in _MOTS_NEUTRES:
        mots.pop()
    # Un « x » ou « & » orphelin en bout (« Dee Mad x ») n'est pas un nom.
    while mots and mots[-1].lower() in ("x", "&", "and", "et"):
        mots.pop()
    nom = " ".join(mots).strip(" -–—,;:")
    if nom:
        return nom
    # « Remix de B.O.S.S », « Remix by Chi » : le nom suit le mot (2026-12-19).
    m = _REMIX_DE_RE.search(descripteur)
    return (m[1].strip(" -–—,;:") or None) if m else None


def est_edition_de_diffusion(descripteur: str) -> bool:
    """PUR. Un descripteur fait UNIQUEMENT de mots de diffusion (au moins un mot
    fort), d'années et de compagnons : « Radio Edit », « Explicit Version »,
    « Album Version (Edited) », « 2011 Remaster »."""
    mots = [t for t in _tokens(descripteur) if not t.isdigit()]
    # « Original Mix » : le mix NON remixé, le même enregistrement que le titre nu.
    if mots and set(mots) == {"original", "mix"}:
        return True
    # « Full Mix » aussi, seul ou en édition (« Full Mix - Clean », OutKast
    # « Git Up, Git Out », 2026-12-19) — jamais « Full Album », un disque entier.
    if {"full", "mix"} <= set(mots):
        reste = [t for t in mots if t not in ("full", "mix")]
        return all(t in DIFFUSION_FORTS or t in _DIFFUSION_COMPAGNONS for t in reste)
    if not mots or not any(t in DIFFUSION_FORTS for t in mots):
        return False
    jubile = bool(_REMASTERS & set(mots))
    censure = "clean" in mots
    return all(
        t in DIFFUSION_FORTS
        or t in _DIFFUSION_COMPAGNONS
        or (jubile and _JUBILE_RE.fullmatch(t) is not None)
        or (censure and t in _DEGRES_DE_CENSURE)
        for t in mots
    )


def parse_variant(title: str | None) -> Variant:
    """Lit le descripteur de version d'un titre — cf. le module."""
    if not title or not title.strip():
        return Variant("", None, Kind.NONE)
    brut = _sans_fermantes_en_trop(strip_featuring(title).strip())
    socle, groupes = _detacher_descripteur(brut)
    if not groupes:
        return Variant(brut, None, Kind.NONE)
    # Éditions de diffusion EN QUEUE (« Boulbi (Remix) (Radio Edit) » : le radio
    # edit appartient au REMIX) — retirées, puis le reste est lu normalement.
    edition = []
    while groupes and est_edition_de_diffusion(groupes[-1]):
        edition.insert(0, groupes.pop())
    if edition:
        libelle = " ".join(edition)
        if not groupes:
            return Variant(socle, None, Kind.NONE, edition=libelle)
        v = parse_variant(_recomposer(socle, groupes))
        return Variant(v.socle, v.descriptor, v.kind, v.remixer, edition=libelle)
    descripteur = " ".join(groupes)
    if _REMIX_RE.search(descripteur):
        # Le remixeur se lit dans le groupe qui porte le mot de remix.
        porteur = next(g for g in groupes if _REMIX_RE.search(g))
        nom = _remixeur(porteur)
        if nom:
            return Variant(socle, descripteur, Kind.REMIX_NAMED, nom)
        return Variant(socle, descripteur, Kind.REMIX_BARE)
    return Variant(socle, descripteur, Kind.RENDITION)


def _recomposer(socle: str, groupes: list[str]) -> str:
    """Le titre sans ses éditions de diffusion, groupes restants en parenthèses."""
    return socle + "".join(f" ({g})" for g in groupes)


def titre_sans_edition(title: str | None) -> str | None:
    """Le titre du morceau dont `title` est une édition de diffusion, ou None :
    « Boulbi (Jaykill & SubLife Remix) (Radio Edit) » → « Boulbi (Jaykill &
    SubLife Remix) », « Forever (Explicit Version) » → « Forever »."""
    if not title:
        return None
    brut = strip_featuring(title).strip()
    socle, groupes = _detacher_descripteur(brut)
    if not groupes or not est_edition_de_diffusion(groupes[-1]):
        return None
    while groupes and est_edition_de_diffusion(groupes[-1]):
        groupes.pop()
    return _recomposer(socle, groupes)


def socle_normalise(title: str | None) -> str:
    """Clé de matching du morceau SOUCHE (sans son descripteur)."""
    return normalize_title(parse_variant(title).socle)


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


#: Marqueur d'une PARTIE du morceau (« Pt. 1 », « Partie 2 », « Episode 4 »).
#: Pas « Vol », ni « # » : dans un descripteur de version, ils numérotent la
#: VERSION (« Radio Edit #2 », « Demo #2 », « Jeanius Level Musik Vol. 2 Remix »)
#: — mesuré le 2026-10-12, les compter séparait 30 paires qui ont les mêmes
#: paroles. (La garde de la recherche YouTube, `youtube_searcher.
#: numeros_de_partie`, est plus large à dessein : elle compare un titre de
#: VIDÉO à une fiche, où « Vol. 2 » distingue deux vidéos.)
#: Un numéro de partie : des chiffres, ou un romain BIEN FORMÉ de 1 à 39. La
#: classe « [ivx]{1,4} » laissait passer « XII » et « VIX », que la table (1 à
#: 10) ne connaissait pas : `cle_titre("Chapitre XII")` levait (2026-12-22).
NUMERO_DE_PARTIE = r"\d{1,3}|x{1,3}(?:ix|iv|v?i{0,3})|ix|iv|vi{0,3}|i{1,3}"

_PARTIE_DU_MORCEAU = re.compile(
    r"\b(?:part|pt|partie|chapitre|chapter|episode|épisode)\b\.?\s*(" + NUMERO_DE_PARTIE + r")\b",
    re.IGNORECASE,
)


def valeur_de_partie(numero: str) -> int:
    """PUR. La valeur d'un `NUMERO_DE_PARTIE` : « 12 », « XII » → 12."""
    if numero.isdigit():
        return int(numero)
    valeurs = [{"i": 1, "v": 5, "x": 10}[c] for c in numero.lower()]
    return sum(
        -v if v < suivant else v for v, suivant in zip(valeurs, [*valeurs[1:], 0], strict=True)
    )


#: Chiffre romain FINAL, en capitales et d'au moins deux lettres : « Solaar
#: Pleure II » est « Solaar pleure (part. 2) » (2026-10-31). Ni « I », « V »,
#: « X » seuls (« Malcolm X », « Generation X »), ni une minuscule (un mot).
_ROMAIN_FINAL = re.compile(r"\s(II|III|IV|VI|VII|VIII|IX)$")


def _principal(texte: str) -> str:
    return re.split(r"\s[-–]\s|[(\[]", texte, maxsplit=1)[0].strip()


def partie_finale(texte: str | None) -> int | None:
    """PUR. Le numéro de partie isolé en FIN de titre principal, sans
    marqueur : un nombre (« Le chill 2 ») ou un chiffre romain en capitales
    (« Solaar Pleure II », `_ROMAIN_FINAL`). Partagé avec la garde de la
    recherche YouTube (`youtube_searcher.numeros_de_partie`)."""
    principal = _principal(texte or "")
    if m := re.search(r"\s(\d{1,3})$", principal):
        return int(m.group(1))
    if m := _ROMAIN_FINAL.search(principal):
        return valeur_de_partie(m.group(1))
    return None


@lru_cache(maxsize=1 << 16)
def parties_du_morceau(titre: str | None) -> frozenset[int]:
    """PUR. Les numéros de PARTIE d'un titre : après « Pt », « Part »,
    « Partie », « Chapitre », « Épisode » — où qu'ils soient, descripteur
    compris —, plus un nombre ou un chiffre romain isolé en FIN de titre
    principal (« Le chill 2 », « Solaar Pleure II » : `partie_finale`)."""
    texte = titre or ""
    numeros = {valeur_de_partie(m.group(1)) for m in _PARTIE_DU_MORCEAU.finditer(texte)}
    if (n := partie_finale(texte)) is not None:
        numeros.add(n)
    return frozenset(numeros)


def memes_parties(a: str | None, b: str | None) -> bool:
    """Deux titres désignent-ils la même PARTIE (ou aucune) ? Garde commune des
    prédicats de titre : `parse_variant` détache « Pt. 1- Live 2006 » EN ENTIER
    comme descripteur, le numéro de partie partait avec, et « La Boulette -
    Pt. 1 - Live 2006 » valait sa « Pt. 2 » (2026-10-12, chantier D)."""
    return parties_du_morceau(a) == parties_du_morceau(b)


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
_JOKER = re.compile(r"qzxj([ai]+)jqzx")


def _motif_censure(titre: str) -> re.Pattern | None:
    """Le titre normalisé où chaque signe masque UNE lettre, ou None : « * »
    n'importe laquelle, « ! » un i. « Des lettres » sans les compter lisait
    « Sh!t » comme « Shoutout » (Future) ; mesuré le 2026-12-24 sur 85 310 titres
    de la base et des certifs, les 37 accords d'une autre longueur étaient tous
    faux (C16 de la revue du 2026-12-22)."""
    if not _CENSURE.search(titre):
        return None
    # Le joker porte ses signes (« * » → a, « ! » → i) : la normalisation retire
    # des groupes entiers (« (feat. …) »), et leurs masques avec.
    jokers = _CENSURE.sub(lambda m: f"qzxj{m.group(0).translate(_SIGNES_MASQUANTS)}jqzx", titre)
    return re.compile(
        _JOKER.sub(lambda m: m.group(1).replace("a", r"\w"), re.escape(normalize_title(jokers)))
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


# ── Questions des GATES (chantier D, délégation, 2026-10-29) ───────────────────
#
# Les gates (Spotify, Deezer, Apple, Kworb, SongBPM, YouTube, LRC…) ne lisent
# plus les primitives (`parse_variant`, `meme_famille`, `meme_prise`, `Kind`) :
# ils posent l'une de ces questions, sur des TITRES, et le juge répond par la
# clé (`cle_titre`, en cache). Crible : `tests/test_juge_unique_des_titres.py`.


#: Débuts d'un sous-titre qui DÉCRIT la place du morceau sans en faire une
#: autre version : l'introduction d'un projet, l'extrait d'une bande originale.
_DEBUTS_DESCRIPTIFS = (
    ("intro", "to"),
    ("intro", "de"),
    ("intro", "du"),
    ("outro", "to"),
    ("extrait", "de"),
    ("extrait", "du"),
    ("extrait", "des"),
    ("tire", "de"),
    ("tire", "du"),
    ("from",),
    ("theme", "from"),
)


def sous_titre_descriptif(titre: str | None) -> bool:
    """PUR. L'unique sous-titre du titre DÉCRIT sa place (« 1985 (Intro to "The
    Fall Off") », « Mon poto (Extrait de la BO de "En Passant Pécho") », « Last
    One Standing (From Venom) ») : les organismes certifient le titre seul.
    Jamais un sous-titre libre (« Runaway (Film) », « Solo (Reprise) ») —
    décision utilisateur 2026-12-07, J. Cole « 1985 »."""
    groupes = sous_titres(titre)
    if len(groupes) != 1 or not titre_sans_sous_titre(titre):
        return False
    mots = _tokens(groupes[0])
    return any(
        len(mots) > len(debut) and tuple(mots[: len(debut)]) == debut
        for debut in _DEBUTS_DESCRIPTIFS
    )


def sigle_developpe(titre: str | None) -> bool:
    """PUR. Le titre est un SIGLE que son unique sous-titre développe, lettre
    pour lettre (« B.O.B. (Bombs Over Baghdad) », « U.O.E.N.O. » non : pas de
    sous-titre ; « Runaway (Film) » non : pas un sigle)."""
    groupes = sous_titres(titre)
    sans = titre_sans_sous_titre(titre)
    if len(groupes) != 1 or not sans:
        return False
    lettres = re.sub(r"[^a-z0-9]", "", normalize_title(sans))
    initiales = "".join(m[0] for m in re.findall(r"[a-z0-9]+", normalize_title(groupes[0])))
    return len(lettres) >= 2 and lettres == initiales


def porte_un_remix(titre: str | None) -> bool:
    """PUR. UN des groupes du titre, pas seulement le dernier, est un remix
    (« Poetic Justice [Remix] [Mixed] [Ushuaïa Ibiza 2024] », « DNA. (Mr.
    Carmack Remix) [Mixed] ») : la fiche est un autre enregistrement que son
    original, quels que soient les groupes qui suivent. Le MOT « remix » est
    exigé : « (Mixed) [Global Mix 1] » nomme le DJ mix, pas un remix."""
    if not titre:
        return False
    return any(_MOT_REMIX.search(m[1]) for m in _GROUPE.finditer(strip_featuring(titre)))


_MOT_REMIX = re.compile(r"\bremix(?:es)?\b", re.IGNORECASE)


def est_remix_nu(titre: str | None) -> bool:
    """PUR. « X (Remix) » : un remix dont le titre ne nomme pas le remixeur."""
    return cle_titre(titre).variant.kind == Kind.REMIX_BARE


def porte_une_version(titre: str | None) -> bool:
    """PUR. Le titre porte un descripteur de VERSION (remix, live, acoustique…) —
    une édition de diffusion (« Radio Edit ») n'en est pas une."""
    return cle_titre(titre).variant.kind != Kind.NONE


def prise_live(titre: str | None) -> bool:
    """PUR. Le titre (d'un morceau ou d'un DISQUE) désigne une prise LIVE :
    rendition de la famille live (« Les temps changent (Live) », « Le tour de
    la question (live) » chez iTunes). Une session ou un « Symphonic » en sont,
    comme dans `_FAMILLES_RENDITION`."""
    v = cle_titre(titre).variant
    return v.kind == Kind.RENDITION and "live" in _familles_de_rendition(v)


def prise_acoustique(titre: str | None) -> bool:
    """PUR. Le titre (d'un morceau ou d'un DISQUE) désigne une prise
    ACOUSTIQUE (« The Life Acoustic », « MTV Unplugged ») : rendition de la
    famille acoustique de `_FAMILLES_RENDITION`."""
    v = cle_titre(titre).variant
    return v.kind == Kind.RENDITION and "acoustique" in _familles_de_rendition(v)


#: Un disque dont le titre COMMENCE par « Live at / au / à… » (« Live At Open
#: Air Gampel (2004) » d'Everlast, que MusicBrainz ne type pas).
_DISQUE_LIVE_EN_TETE = re.compile(r"^live\s+(?:at|in|from|au|aux|à|a|du|de)\b", re.IGNORECASE)


#: Le même, au LIEU seulement : ce qu'un gate peut tenir pour un concert sans
#: autre preuve. « Live in My Bed », *Live From Section 8* et *Live From Compton*
#: (mixtapes) ne sont pas live ; les 8 « Live at / au / à » du brut Deezer le sont
#: (2026-12-23).
_DISQUE_LIVE_AU_LIEU = re.compile(r"^live\s+(?:at|au|aux|à)\s", re.IGNORECASE)


def disque_live(titre: str | None, *, live: bool = False) -> bool:
    """PUR. Le disque est live : MusicBrainz le dit (`live`, e64), son titre
    est une prise live (`prise_live`) ou commence par « Live at… »."""
    return bool(live or prise_live(titre) or _DISQUE_LIVE_EN_TETE.match(titre or ""))


def titre_de_la_prise_du_disque(
    titre: str | None,
    disque: str | None,
    *,
    live: bool = False,
    autre_enregistrement: bool = False,
) -> str | None:
    """PUR. Le titre COMPLÉTÉ de la piste au titre nu d'un disque live (`live` :
    MusicBrainz le dit, e64 ; ou `prise_live` du titre du disque) ou
    acoustique (`prise_acoustique`) : « Come Again » de *Live à Paris* →
    « Come Again (Live) ». Deezer omet le descripteur ; la fiche créée sous le
    titre nu aurait celui de l'original (décision utilisateur 2026-11-26).
    Sur un autre disque, la piste qu'on sait AUTRE ENREGISTREMENT du morceau
    connu (`autre_enregistrement`) prend le nom du disque : « Cash-misère » de
    *Flashback (mixtape retrospective 2006-2017)* → « Cash-misère (Version
    Flashback) », une version (décision utilisateur 2026-12-03, prises de
    mixtape reprises sur les compilations de Swift Guad). None si le titre
    porte déjà une version ou si rien ne la nomme."""
    if not titre or porte_une_version(titre):
        return None
    if disque_live(disque, live=live):
        return f"{titre} (Live)"
    if prise_acoustique(disque):
        return f"{titre} (Acoustic)"
    nom = _nom_court_du_disque(disque)
    if autre_enregistrement and nom:
        return f"{titre} (Version {nom})"
    return None


def _nom_court_du_disque(disque: str | None) -> str:
    """PUR. Le nom du disque sans ses groupes entre parenthèses ou crochets
    (« Flashback (mixtape retrospective 2006-2017) » → « Flashback ») ; le nom
    entier s'il n'en resterait rien."""
    court = re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", disque or "").strip(" -–")
    return court or (disque or "").strip()


def studio_sur_disque_live(
    titre: str | None, album: str | None, disque: str | None, *, live: bool = False
) -> bool:
    """PUR. Une piste du disque `disque`, LIVE (`live` : MusicBrainz le dit,
    e64 ; ou son titre, `prise_live`), désignerait-elle une fiche STUDIO —
    titre sans version, disque Genius ni live ni le même ? « Live à Paris » en
    est un aussi (`_DISQUE_LIVE_AU_LIEU`). Alors ce n'est pas
    son enregistrement : MC Solaar « Les temps changent » (*Paradisiaque*,
    197 s) portait les ID Deezer, Apple et Spotify du live de *Le tour de la
    question* (219 s), corrigé à la main le 2026-10-31. La page Genius d'une
    piste du live (« Galaktika », disque *Le tour de la question*) en est une."""
    if not (live or prise_live(disque) or _DISQUE_LIVE_AU_LIEU.match(disque or "")):
        return False
    if porte_une_version(titre) or disque_live(album):
        return False
    return not meme_disque(album, disque)


#: Mots d'un titre AMBIGU (version, prise, titre générique) — en mots entiers.
_MOTS_AMBIGUS = re.compile(
    r"\b(?:intro|outro|interlude|skit|prelude|prélude|remix|rmx|mix|live|edit|version|"
    r"demo|démo|acoustic|acoustique|instrumentale?|chopped|screwed|slowed|sped|reprise|"
    r"freestyle|session|snippet|extended|radio)\b",
    re.IGNORECASE,
)


def titre_d_original(titre: str | None) -> bool:
    """PUR. Le titre est celui d'un ORIGINAL sans ambiguïté — PRUDENT à
    dessein : un groupe entre parenthèses ou crochets, un « - » suffixe, un mot
    de version ou de titre générique suffisent à le rendre à l'humain (« Nuit
    (Interlude) », « … [ChoppedNotSlopped] » que `parse_variant` ne lit pas).
    Les règles du panneau (`politiques_revue`) et le verdict de durée le
    partagent (déplacé ici le 2026-10-31)."""
    if not titre:
        return False
    if re.search(r"[\(\[]| - ", titre) or _MOTS_AMBIGUS.search(titre):
        return False
    return not porte_une_version(titre) and not titre_generique(titre)


def titre_d_original_a_la_mention_pres(titre: str | None) -> bool:
    """PUR. `titre_d_original`, aux MENTIONS près : édition de diffusion
    (« (Bonus Track) », « (2024 Remastered) », « (Album Version Edited) ») et
    sous-titre sans version (« (From "8 Mile" Soundtrack) », « (feat. Oldpee) »,
    « [G-Code] »). Jamais un mot de version, de prise ni de titre générique,
    même en sous-titre (« J'déboule (Intro) », « … (Live) » restent ambigus).
    Règle R5 des écarts Deezer (décision utilisateur 2026-11-13)."""
    if titre_d_original(titre):
        return True
    if not titre:
        return False
    sans_edition = titre_sans_edition(titre) or titre
    if _MOTS_AMBIGUS.search(sans_edition):
        return False
    base = titre_de_base(sans_edition)
    return bool(base) and titre_d_original(base)


def meme_famille_de_version(a: str | None, b: str | None) -> bool:
    """PUR. Les DESCRIPTEURS des deux titres désignent la même version
    (`meme_famille`) ; le reste du titre n'est pas jugé ici."""
    return meme_famille(cle_titre(a).variant, cle_titre(b).variant)


def version_au_qualificatif_pres(a: str | None, b: str | None) -> bool:
    """PUR. Deux descripteurs de la même famille de PRISE qui ne diffèrent que
    par un qualificatif de plus d'un seul côté (« Live 2006; Version EP » /
    « Live 2006 ») : le titre ne départage pas (gate Spotify, 2026-10-15)."""
    va, vb = cle_titre(a).variant, cle_titre(b).variant
    return not meme_famille(va, vb) and meme_famille(va, vb, compter_qualificatifs=False)


def debut_de_titre(tronque: str | None, complet: str | None) -> bool:
    """PUR. `tronque`, un titre COUPÉ en fin par un affichage de longueur
    limitée, est-il le début de `complet`, invités retirés ? Son dernier mot,
    peut-être coupé, n'est que le début du mot correspondant (Kworb « Cudi the
    Kid (feat. …) - Lucky Date VIP Dru » pour « Cudi the Kid (Lucky Date VIP
    Drumstep Edit) », 2026-10-31). Par MOTS entiers, sauf le dernier."""
    a = _tokens(strip_featuring(tronque or ""))
    b = _tokens(strip_featuring(complet or ""))
    if len(a) < 2 or len(a) > len(b):
        return False
    *tete, fin = a
    return b[: len(tete)] == tete and b[len(tete)].startswith(fin)


def libelle_de_la_version(libelle: str | None, titre: str | None, *, tronque=False) -> bool:
    """PUR. Le libellé d'un catalogue pour un ID (« La Gamberge - Live 2006 »)
    désigne-t-il la version de `titre` (« La Gamberge (Live 2006; Version EP) ») ?
    Même famille de descripteurs, ou un qualificatif de plus d'un seul côté :
    le libellé ne départage pas, l'ID a été jugé par sa durée (gate Spotify).
    `tronque` : le libellé est coupé en fin (`debut_de_titre`)."""
    return (
        meme_famille_de_version(libelle, titre)
        or version_au_qualificatif_pres(libelle, titre)
        or (tronque and debut_de_titre(libelle, titre))
    )


def meme_version_stricte(a: str | None, b: str | None) -> bool:
    """PUR. Deux titres qu'un rapprochement FLOU peut confondre : même absence
    de descripteur (une coquille), même remix, ou même PRISE (`meme_prise` :
    « Live » ≈ « Acoustic », mais « Live Version » ≠ « Long Version », que la
    famille « édition » réunissait par le seul mot « Version ») — flou Kworb."""
    va, vb = cle_titre(a).variant, cle_titre(b).variant
    if va.kind == Kind.NONE and vb.kind == Kind.NONE:
        return True
    if va.est_remix and vb.est_remix:
        return meme_famille(va, vb)
    return meme_prise(va, vb)


def meme_version_certifiee(titre_certif: str | None, titre_version: str | None) -> bool:
    """PUR. La certif `titre_certif` est-elle celle de la VERSION `titre_version`
    (même nature ; deux remix de la même famille — deux remixeurs nommés
    différents sont deux remix —, ou la même PRISE : `meme_prise`) ? Un titre
    sans descripteur n'est la version de rien (échos des certifs, 2026-09-26).
    2026-11-24 : la certif de « DOLCE CAMARA (SNIGHT B REMIX) » quittait
    l'original pour la fiche « Dolce Camara (Dee Mad x Akalex Remix) », qui ne
    la prenait pas — perdue (audit `certif_non_reliee`)."""
    ec, ev = cle_titre(titre_certif).variant, cle_titre(titre_version).variant
    if ec.kind == Kind.NONE or ec.kind != ev.kind:
        return False
    return meme_famille(ec, ev) if ev.est_remix else meme_prise(ec, ev)


def meme_prise_du_morceau(a: str | None, b: str | None) -> bool:
    """PUR. Deux renditions du MÊME morceau (même socle normalisé) dans la même
    PRISE (`meme_prise`) — une ligne Kworb « Nudes - Acoustic » est à la fiche
    « Nudes (Live at AK Studios) » si elle existe."""
    ka, kb = cle_titre(a), cle_titre(b)
    return normalize_title(ka.variant.socle) == normalize_title(kb.variant.socle) and meme_prise(
        ka.variant, kb.variant
    )


def remix_du_meme_morceau(a: str | None, b: str | None) -> bool:
    """PUR. `a` est un remix (nu ou nommé) du morceau dont `b` a le socle — une
    fiche « X (Remix) » est candidate pour la ligne Kworb « X - Y Remix »."""
    ka, kb = cle_titre(a), cle_titre(b)
    return ka.variant.est_remix and normalize_title(ka.variant.socle) == normalize_title(
        kb.variant.socle
    )


#: Mots qui font d'un titre une COUPE du morceau qu'il nomme : le même morceau,
#: donc le même tempo, une autre durée (« Extrait ULTRA », « Jesus Walks
#: Snippet » — décision utilisateur 2026-10-30).
MOTS_DE_COUPE = frozenset({"extrait", "extraits", "extract", "excerpt", "snippet", "preview"})

#: Relations de deux titres dont l'un contient l'autre (`relation_des_titres`).
COUPE, PARTIE, VERSION, AUTRE_MORCEAU = "coupe", "partie", "version", "autre_morceau"

#: « BULLY V1 » : une prise numérotée hors parenthèses (« [V2] » est déjà un
#: descripteur de `parse_variant`).
_NUMERO_DE_VERSION_NU = re.compile(r"(?:^|\s)v\d{1,2}(?:\s|$)")


def titre_numerote(titre: str | None) -> bool:
    """PUR. Le titre porte un numéro de PARTIE (« Civilisé, partie 1 »,
    « HIGHS AND LOWS 2 ») — le côté numéroté d'une relation `PARTIE`."""
    return bool(cle_titre(titre).parties)


def _socle_sans_numero(k: CleTitre) -> str:
    """Le socle sans le nombre FINAL qui en fait une partie (« highs and lows2 »
    — la normalisation colle le chiffre au mot)."""
    return re.sub(r"\s*\d{1,3}$", "", k.socle).strip() if k.parties else k.socle


def _reste_hors_coupe(k: CleTitre) -> str | None:
    """Le titre normalisé sans ses mots de COUPE, s'il en porte ; sinon None."""
    mots = k.norme.split()
    if not any(m in MOTS_DE_COUPE for m in mots):
        return None
    return " ".join(m for m in mots if m not in MOTS_DE_COUPE)


def relation_des_titres(a: str | None, b: str | None) -> str | None:
    """PUR. Ce que les TITRES disent de deux fiches d'un artiste dont l'un
    contient l'autre (mesures SongBPM partagées, décision utilisateur
    2026-10-30) :

    - `COUPE` — l'un est une coupe de l'autre, qu'il nomme : « Extrait ULTRA » /
      « Ultra », « Jesus Walks Snippet » / « Jesus Walks (Intro) » (un mot de
      même morceau entre parenthèses ne compte pas) ;
    - `VERSION` — l'un porte une version (« Bad Mood (Demo) », « [Mixed] »,
      « BULLY V1 »), ou une édition de diffusion : le tempo peut différer ;
    - `PARTIE` — même socle, un seul des deux numéroté (« Civilisé, partie 1 » /
      « Civilisé », « Argent noir » / « Argent noir part. 3 ») : partie d'un
      tout ou suite, le titre ne le dit pas — les paroles et les durées, si ;
    - `AUTRE_MORCEAU` — deux socles différents sans marqueur (« Tree » / « That
      Tree », « Night » / « through the late night »), ou deux parties
      différentes ;
    - None — titres vides ou égaux."""
    ka, kb = cle_titre(a), cle_titre(b)
    if not ka.norme or not kb.norme or ka.norme == kb.norme:
        return None
    for x, y in ((ka, kb), (kb, ka)):
        reste = _reste_hors_coupe(x)
        if reste and _reste_hors_coupe(y) is None:
            entier = {y.norme, y.socle, normalize_title(_sans_parentheses(y.titre))}
            if reste in entier or normalize_title(x.variant.socle) in entier:
                return COUPE
    for k in (ka, kb):
        if (
            k.variant.kind != Kind.NONE
            or k.variant.edition
            or _NUMERO_DE_VERSION_NU.search(k.norme)
        ):
            return VERSION
    if ka.parties != kb.parties and _socle_sans_numero(ka) == _socle_sans_numero(kb):
        return PARTIE if not (ka.parties and kb.parties) else AUTRE_MORCEAU
    return AUTRE_MORCEAU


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


#: Mots qu'une graphie ajoute ou retire sans changer le titre (« Rue des
#: bergères » / « Rue de bergères », « J'viens » / « Je viens »).
_MOTS_LEGERS_DU_TITRE = _MOTS_VIDES_DU_NOM | {"de", "des", "du", "je"}
#: Une lettre finale qu'une graphie ajoute (« Hémophile » / « Hémophiles »,
#: « Noms d'oiseau » / « oiseaux », « Joint de beu » / « beuh »).
_LETTRES_FINALES_LEGERES = frozenset("sxeh")


def _mots_graphiques(titre: str) -> list[str]:
    t = re.sub(r"[’'`´]", " ", titre)
    mots = re.findall(r"[a-z]+|\d+", normalize_title(t))
    out = []
    for m in mots:
        m = _ROMAINS_DU_NOM.get(m, m)
        if m == "i" and out and out[-1] in _ANNONCE_DE_NUMERO:
            m = "1"  # « Part I » = « Part. 1 » (« I » seul reste un pronom)
        if m in _MOTS_LEGERS_DU_TITRE or m in _ELISIONS:
            continue
        out.append(m)
    return [m for k, m in enumerate(out) if not (m in _ANNONCE_DE_NUMERO and k + 1 < len(out))]


def _accord_de_nombre(a: str, b: str) -> bool:
    """Le même mot au singulier et au pluriel (« Espoir » / « Espoirs »)."""
    court, long_ = sorted((a, b), key=len)
    return len(court) >= 3 and long_ == court + long_[-1] and long_[-1] in "sx"


def _une_lettre_de_graphie(a: str, b: str) -> bool:
    """Deux mots à une lettre près, jamais l'initiale ni un chiffre : une lettre
    finale légère en plus (`_LETTRES_FINALES_LEGERES`), ou, sur un mot d'au
    moins quatre lettres, une lettre changée, ajoutée ou retirée (« Épouventail »,
    « Cauhemar », « Mississipi »). « IO Love » / « No Love » : initiale, non."""
    if a == b:
        return True
    if a.isdigit() or b.isdigit() or not a or not b or a[0] != b[0]:
        return False
    court, long_ = sorted((a, b), key=len)
    if len(long_) - len(court) > 1:
        return False
    if len(long_) == len(court) + 1 and long_[:-1] == court:
        return long_[-1] in _LETTRES_FINALES_LEGERES or len(court) >= 4
    if len(court) < 4:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b, strict=True)) == 1
    return any(long_[:k] + long_[k + 1 :] == court for k in range(1, len(long_)))


def meme_titre_a_la_graphie_pres(a: str | None, b: str | None) -> bool:
    """PUR. Deux titres SANS version (ni remix, ni live, ni démo…), aux mêmes
    parties, qui ne diffèrent que par la GRAPHIE : élisions et petits mots
    (« J'viens d' l'incendie » / « J'viens de l'incendie », « Rue des bergères »
    / « Rue de bergères »), chiffres romains, une lettre sur UN mot
    (« Hémophile » / « Hémophiles », « Épouventail » / « Épouvantail »), les
    accords de nombre (« Espoir et peine » / « Espoirs et peines »), mots
    collés. C'est la forme des RESSORTIES : une mixtape lue par Genius, ressortie
    des années plus tard sur les plateformes sous une autre graphie, où Deezer a
    créé une seconde fiche (« Hémophiles » de Kaaris, Z.E.R.O, 2026-11-26).
    Jamais un titre de moins de six lettres ; un nombre différent, un mot de
    plus (« Puissance » / « Puissance 10 ») ou l'initiale d'un mot changée
    (« IO Love » / « No Love ») ne passent pas. Ne juge que le titre : l'appelant
    exige le même disque."""
    if not a or not b or porte_une_version(a) or porte_une_version(b):
        return False
    if not memes_parties(a, b):
        return False
    ma, mb = _mots_graphiques(a), _mots_graphiques(b)
    if len("".join(ma)) < 6 or len("".join(mb)) < 6:
        return False
    if "".join(ma) == "".join(mb):
        return True
    if len(ma) != len(mb):
        return False
    ecarts = [(x, y) for x, y in zip(ma, mb, strict=True) if x != y]
    # Les accords de nombre (« Espoirs et peines ») autant qu'il y en a, et une
    # seule autre lettre de graphie.
    autres = [e for e in ecarts if not _accord_de_nombre(*e)]
    return len(autres) <= 1 and all(_une_lettre_de_graphie(*e) for e in autres)


def edition_de_diffusion(titre: str | None) -> str | None:
    """PUR. Le libellé de l'ÉDITION de diffusion que porte le titre (« Radio
    Edit », « 2011 Remaster » : même fiche que l'original), ou None."""
    return cle_titre(titre).variant.edition


# ── Questions du panneau, des éditions et du catalogue Deezer (2026-10-30) ─────
# Second passage de la délégation : ces modules lisaient `parse_variant` et
# `Kind` pour une seule réponse à la fois (le socle, le remixeur, « est-ce un
# remix ? ») ; ils posent désormais la question. Chacune rend exactement ce
# que la lecture directe rendait (`cle_titre(t).variant` = `parse_variant(t)`).


def meme_titre_normalise(a: str | None, b: str | None) -> bool:
    """PUR. Les deux titres sont ÉGAUX une fois normalisés (casse, accents,
    ponctuation, featurings — `normalize_title`) : la question la plus étroite,
    sans version ni graphie équivalente (`titres_equivalents` est plus large).
    Un nom de disque se compare de même. Deux vides sont égaux."""
    return normalize_title(a or "") == normalize_title(b or "")


def titre_plus_long(titre: str | None, autre: str | None) -> bool:
    """PUR. `autre` porte tous les mots normalisés de `titre` (featurings
    retirés, `normalize_title`) et d'autres en plus : « Bande organisée » /
    « Bande organisée (Remix) », un titre que la source a complété. Mots pris
    comme ensembles, ordre ignoré."""
    mots, mots_autre = set(normalize_title(titre or "").split()), set(
        normalize_title(autre or "").split()
    )
    return bool(mots_autre - mots) and mots <= mots_autre


def est_un_remix(titre: str | None) -> bool:
    """PUR. Le titre porte un descripteur de REMIX, nommé ou nu."""
    return cle_titre(titre).variant.est_remix


def est_une_rendition(titre: str | None) -> bool:
    """PUR. Le titre porte un descripteur de RENDITION (live, acoustique,
    instrumental, « Version X »…) — ni remix ni édition de diffusion."""
    return cle_titre(titre).variant.kind == Kind.RENDITION


def est_remix_nomme(titre: str | None) -> bool:
    """PUR. Le titre porte un descripteur de REMIX qui NOMME son remixeur
    (« Dolce Camara - Snight B Remix »), à la différence du remix nu."""
    return cle_titre(titre).variant.kind == Kind.REMIX_NAMED


def nature_de_version(titre: str | None) -> str:
    """PUR. La nature de la version que porte le titre, en clair : ``none``
    (le morceau), ``rendition``, ``remix_named`` ou ``remix_bare``. Pour AFFICHER
    ou stocker la nature ; pour décider, poser la question qui la tranche
    (`porte_une_version`, `est_une_rendition`, `est_remix_nomme`…)."""
    return cle_titre(titre).variant.kind.value


def remixeur_du_titre(titre: str | None) -> str | None:
    """PUR. Le remixeur que le titre NOMME (« Snight B » de « Dolce Camara -
    Snight B Remix »), ou None."""
    return cle_titre(titre).variant.remixer


def socle_du_titre(titre: str | None) -> str:
    """PUR. Le titre sans son descripteur de version ni ses featurings, en
    graphie d'origine (« Dolce Camara » ; la clé normalisée est
    `socle_normalise`)."""
    return cle_titre(titre).variant.socle


def descripteur_du_titre(titre: str | None) -> str | None:
    """PUR. Le descripteur de version tel qu'écrit (« Snight B Remix »), None
    sans version."""
    return cle_titre(titre).variant.descriptor


def _dit_instrumental(v: Variant) -> bool:
    return any(t.startswith("instrumental") for t in _tokens(v.descriptor or ""))


def rendition_instrumentale(titre: str | None) -> bool:
    """PUR. Une RENDITION dont le descripteur dit « instrumental »
    (« Boulbi (Instrumental) »)."""
    v = cle_titre(titre).variant
    return v.kind == Kind.RENDITION and _dit_instrumental(v)


def version_instrumentale(titre: str | None) -> bool:
    """PUR. Le descripteur de version dit « instrumental », remix compris
    (« X (Remix) [Instrumental] », que `rendition_instrumentale` range en remix)."""
    return _dit_instrumental(cle_titre(titre).variant)


_MOT_CONCERT = re.compile(r"\bconcerts?\b", re.IGNORECASE)
_LIVE_FINAL_NU = re.compile(r"^(.*\S)\s+live$", re.IGNORECASE)


def prise_de_concert(titre: str | None) -> bool:
    """PUR. `prise_live`, ou un groupe entre parenthèses ou crochets qui dit
    « concert » (« Rap God (Concert Version) ») — jamais le mot nu (« Imagine ce
    son en concert »). Pour COMPTER les titres studio : les juges d'identité
    gardent `prise_live` (décision utilisateur 2026-12-19)."""
    return prise_live(titre) or any(
        _MOT_CONCERT.search(m[1]) for m in _GROUPE.finditer(titre or "")
    )


def titre_sans_live_final(titre: str | None) -> str | None:
    """PUR. Le titre sans son « LIVE » final NU (« YOUVOI LIVE » → « YOUVOI »),
    None s'il n'en a pas. Le mot seul ne prouve rien (« Better Way to Live ») :
    l'appelant exige que ce qui reste soit un morceau connu."""
    m = _LIVE_FINAL_NU.match((titre or "").strip())
    return m[1] if m else None


def meme_prise_de_version(a: str | None, b: str | None) -> bool:
    """PUR. Les descripteurs des deux titres désignent la même PRISE
    (`meme_prise` : « Live » ≈ « Acoustic », « Live Version » ≠ « Long
    Version ») ; le socle n'est pas jugé ici (`meme_prise_du_morceau`)."""
    return meme_prise(cle_titre(a).variant, cle_titre(b).variant)


#: Mentions éditoriales qui ne nomment aucune prise (« Album Version »).
_MENTIONS_EDITORIALES = frozenset(
    {"version", "original version", "version originale", "album version", "version album"}
)


def mention_editoriale(titre: str | None) -> bool:
    """PUR. Le titre ne porte qu'une mention éditoriale, pas une nouvelle prise
    musicale : une édition de DIFFUSION (radio edit, clean, explicit,
    remaster : même enregistrement, même fiche, décision utilisateur
    2026-09-24), ou une rendition « (Version) », « (Album Version) »… —
    classement du catalogue Deezer."""
    v = cle_titre(titre).variant
    if v.kind == Kind.NONE and v.edition:
        return True
    if v.kind != Kind.RENDITION:
        return False
    return normalize_title(v.descriptor or "") in _MENTIONS_EDITORIALES


def nature_de_l_edition(titre: str | None) -> str:
    """PUR. Ce que désigne le titre quand `version_heritage.famille_de` le range
    dans la famille « édition » : ``diffusion`` sans version (« Radio Edit »,
    « Explicit »), sinon `nature_d_edition` (``edition``, ``montage``,
    ``remix_named``, ``performance``, ``vitesse``, ``alternate``)."""
    v = cle_titre(titre).variant
    return "diffusion" if v.kind == Kind.NONE else nature_d_edition(v)


#: Un groupe de titre de VIDÉO qui ne dit rien de la version : la nature de la
#: vidéo, sa qualité, son album, son producteur (« (Clip Officiel) », « [4K
#: Remastered] », « (Réédition album "L'AMOUR") », « (prod. klm) »).
_GROUPE_DE_VIDEO = re.compile(r"\s*[\(\[]([^\(\)\[\]]*)[\)\]]")
_MARQUEUR_DE_VIDEO = re.compile(
    r"\b(?:audio|clip|official|officiel|officielle|video|vid[ée]o|lyrics?|paroles"
    r"|visuali[sz]er|hd|hq|4k)\b",
    re.IGNORECASE,
)
#: Un crédit (« Prod By Akhenaton », « Produced by Caliveli, Mixed by TMK »),
#: ou une année seule (« (2009) ») : jamais une version.
_CREDIT_DE_VIDEO = re.compile(
    r"^\s*(?:prod\b|produced\b|mixed\s+by\b|(?:19|20)\d\d\s*$)", re.IGNORECASE
)
#: « ft. X » nu, jusqu'au groupe ou au séparateur suivant — `strip_featuring`
#: coupe jusqu'au bout du titre (« A2H Ft. 3010 - Mes frères » → « A2H »).
_INVITE_DE_VIDEO = re.compile(
    r"\s+(?:feat|ft)\b\.?\s*:?\s+[^\(\)\[\]\|]*?(?=\s*[\(\)\[\]]|\s+[-–|]\s|$)", re.IGNORECASE
)
_SEPARATEUR_DE_VIDEO = re.compile(r"\s+[-–|]\s+")
#: Mention de qualité nue en fin de segment (« - HD VERSION »).
_QUALITE_DE_VIDEO = re.compile(r"^(?:hd|hq|4k)(?:\s+version)?$", re.IGNORECASE)


def _groupe_sans_version(m: re.Match) -> str:
    """Un groupe de titre de vidéo part s'il ne dit rien de la VERSION : la
    nature de la vidéo (« (Clip Officiel) », « [4K] ») ou un crédit — mais
    « (Video Version) », « [Official Remix] », « (Official Instrumental) »
    restent."""
    contenu = m.group(1)
    mots = set(_tokens(contenu))
    if not mots or _CREDIT_DE_VIDEO.match(contenu) or mots & {"hd", "hq", "4k"}:
        return ""  # vide (invités retirés), crédit, qualité (« [4K Remastered] »)
    porte_une_version = any(
        t in RENDITION_WORDS or t in REMIX_WORDS or _NUMERO_DE_VERSION.match(t) for t in mots
    )
    if (_MARQUEUR_DE_VIDEO.search(contenu) or "album" in mots) and not porte_une_version:
        return ""  # « (Clip Officiel) », « (Réédition album "L'AMOUR") »
    return m.group(0)


def _segments_hors_groupes(titre: str) -> list[str]:
    """Le titre coupé à ses séparateurs « - », « – », « | » HORS parenthèses
    (« FRANCHISE (REMIX - Official Audio) » reste entier)."""
    segments, courant, profondeur, i = [], [], 0, 0
    while i < len(titre):
        c = titre[i]
        if c in "([":
            profondeur += 1
        elif c in ")]" and profondeur:
            profondeur -= 1
        elif profondeur == 0:
            m = _SEPARATEUR_DE_VIDEO.match(titre, i)
            if m:
                segments.append("".join(courant))
                courant, i = [], m.end()
                continue
        courant.append(c)
        i += 1
    segments.append("".join(courant))
    return [s.strip() for s in segments if s.strip()]


def titre_de_video_pour(fiche: str | None, video: str | None) -> str:
    """PUR. Le titre de VIDÉO réduit à ce qui juge la version, pour la fiche
    `fiche` (2026-10-13) : sans marqueurs de vidéo, sans invité nu, et à partir
    du segment qui porte le titre de la fiche — « A2H Ft. 3010 - Mes frères
    (prod KobéBeats) » → « Mes frères », « Travis Scott feat. Future - FRANCHISE
    (REMIX - Official Audio) » → « FRANCHISE (REMIX - Official Audio) », « Weird
    Little Flute ft. Kid Cudi - SNL » → « Weird Little Flute - SNL ». Sans
    segment qui porte ce titre, le titre nettoyé tel quel."""
    from src.utils.title_matching import (
        _FEAT_DANS_UN_GROUPE,
        _GROUPE_D_INVITES,
        _retirer_si_invites,
    )

    t = _GROUPE_D_INVITES.sub(_retirer_si_invites, video or "")
    t = _FEAT_DANS_UN_GROUPE.sub(r"\1", t)
    t = _GROUPE_DE_VIDEO.sub(_groupe_sans_version, t)
    t = _INVITE_DE_VIDEO.sub("", t)
    segments = [
        s
        for s in _segments_hors_groupes(t)
        if not _QUALITE_DE_VIDEO.match(s)
        and not re.match(r"(?i)(?:feat|ft)\b", s)
        and not _CREDIT_DE_VIDEO.match(s)
    ]
    if not segments:
        return (video or "").strip()
    socle = normalize_title(parse_variant(fiche or "").socle)
    for i, s in enumerate(segments):
        if socle and normalize_title(parse_variant(s).socle) == socle:
            return " - ".join(segments[i:])
    return " - ".join(segments)


def meme_version_publiee(a: str | None, b: str | None) -> bool:
    """La vidéo `b` peut-elle compter pour la fiche `a` ? ASYMÉTRIQUE.

    `meme_version`, une mention « Bonus » / « Bonus Track » SEULE valant le
    titre nu : c'est la place du morceau sur une édition, pas une autre prise
    (« LE NOM DU PÈRE (Bonus) » = « LE NOM DU PÈRE »). Pas « Extended », « Radio
    Edit » ni « Mixed », qui sont d'autres montages. Garde de la recherche
    YouTube (2026-10-10).

    Une PERFORMANCE d'un seul morceau vaut aussi le morceau (live, session,
    COLORS, acoustique) : « une vidéo consacrée à un seul morceau, quelle que
    soit la version, compte pour ce morceau » (décision utilisateur 2026-10-10,
    option 2) — ses vues vont à la fiche du titre. Jamais un remix, une démo,
    un instrumental ni un autre montage. Un concert entier ou une émission ne
    nomme pas un seul morceau : la ressemblance du titre les écarte.

    Le titre de la vidéo est jugé NETTOYÉ (`titre_de_video_pour`, 2026-10-13)."""
    b = titre_de_video_pour(a, b)
    if meme_version(a, b):
        return True
    va, vb = parse_variant(a or ""), parse_variant(b or "")

    def bonus_seul(v: Variant) -> bool:
        return v.kind == Kind.RENDITION and _mots_de_rendition(v) == {"bonus"}

    def performance(v: Variant) -> bool:
        familles = _familles_de_rendition(v) if v.kind == Kind.RENDITION else set()
        return bool(familles) and familles <= {"live", "acoustique"}

    if (va.kind == Kind.NONE and bonus_seul(vb)) or (vb.kind == Kind.NONE and bonus_seul(va)):
        return True
    # Une performance compte pour l'ORIGINAL — jamais l'inverse : la fiche
    # d'un live ne reçoit pas le clip studio de l'original.
    return va.kind == Kind.NONE and performance(vb)


def doublons_evidents(fiches) -> bool:
    """Ces fiches d'un même artiste sont-elles À L'ÉVIDENCE le même enregistrement ?

    `fiches` = `[(titre, album)]`. Même titre normalisé SUR LE MÊME DISQUE
    (ou sans disque connu) — « Pour de Vrai » / « Pour de vrai » chez A2H,
    `UNIQUE(title, artist_id)` étant sensible à la casse ; mais PAS « OUTSIDE »
    (Jackboys 2) / « outside » (Birds in the Trap) chez Travis Scott, deux
    morceaux distincts au même titre — c'est l'album qui les sépare. Ou même
    PRISE (« Le cœur des filles (Acoustic) » / « (Unplugged) », « (Acoustic) » /
    « (Live at AK Studios) » — mesuré sur A2H, le live EST unplugged).
    Décision utilisateur 2026-09-22 : un ID Spotify ou une vidéo portés par de
    telles fiches ne sont pas « à départager », ce sont des doublons à
    FUSIONNER — les compteurs s'écrivent sur chacune, le rapport le dit en une
    ligne. Au-delà de deux fiches, toutes les paires doivent l'être.
    """
    from src.utils.title_matching import cle_album

    fiches = [(t, a) for t, a in (fiches or []) if t]
    if len(fiches) < 2:
        return False
    for i, (a, alb_a) in enumerate(fiches):
        ka = cle_titre(a)
        for b, alb_b in fiches[i + 1 :]:
            kb = cle_titre(b)
            if ka.norme == kb.norme:
                if not alb_a or not alb_b or cle_album(alb_a) == cle_album(alb_b):
                    continue
                return False
            if ka.parties != kb.parties:
                return False
            if ka.socle == kb.socle and meme_prise(ka.variant, kb.variant):
                continue
            return False
    return True


#: Écart de durée entre deux fiches d'une RÉÉDITION : deux catalogues d'un même
#: fichier (`vote_durees.TOLERANCE_S`).
ECART_REEDITION_S = 2


def reeditions_evidentes(fiches) -> bool:
    """Ces fiches sont-elles le MÊME enregistrement paru sur un album et sa
    réédition ? `fiches` = `[(titre, album, durée)]`.

    Même titre normalisé, chaque album une édition de l'autre (`meme_album` :
    « TYCOON » / « TYCOON (Deluxe) ») ET la même durée à 2 s : le titre et
    l'album ne suffisent pas, une Deluxe porte parfois une AUTRE prise sous le
    même titre (Kanye « I CAN'T WAIT » : 127 s sur *BULLY*, 137 s avec Lauryn
    Hill sur *BULLY - DELUXE*). Décision utilisateur 2026-10-26 : « Tycoon et
    Tycoon Deluxe, c'est une réédition d'album, ya rien de bizarre » — ni ID
    « partagé », ni doublon à fusionner."""
    from src.utils.title_matching import meme_album

    fiches = list(fiches or [])
    if len(fiches) < 2:
        return False
    for i, (titre_a, album_a, duree_a) in enumerate(fiches):
        for titre_b, album_b, duree_b in fiches[i + 1 :]:
            if not titre_a or cle_titre(titre_a).norme != cle_titre(titre_b or "").norme:
                return False
            if not meme_album(album_a, album_b):
                return False
            if not duree_a or not duree_b or abs(duree_a - duree_b) > ECART_REEDITION_S:
                return False
    return True


def medley_evident(titre_video: str | None, titres) -> bool:
    """Un clip DOUBLE : chaque morceau rattaché est nommé dans le titre de la
    vidéo (« Avec une rose / Masterclass (Clip Officiel) », « Prélude avant
    l'amour / A4 / Seulement L'Amour »). Comparaison par MOTS ENTIERS sur les
    socles normalisés, jamais par sous-chaîne."""
    from src.utils.title_matching import contains_as_words, developper_ligatures

    titres = [t for t in (titres or []) if t]
    if not titre_video or len(titres) < 2:
        return False

    # Pas `normalize_title` : elle colle l'espace devant un chiffre (« Donjon &
    # 2h22 » → « donjon2h22 ») et « 2h22 » cesserait d'être un mot.
    def _mots(texte: str) -> str:
        texte = developper_ligatures(texte)
        texte = unicodedata.normalize("NFKD", texte).encode("ascii", "ignore").decode("ascii")
        texte = re.sub(r"['’]", "", texte)
        return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", texte)).strip().lower()

    video = _mots(titre_video)
    return all(contains_as_words(_mots(parse_variant(t).socle), video) for t in titres)


def indice_meme_morceau(titre_kworb: str, titre_base: str) -> tuple[str, bool]:
    """Indice du dialogue Kworb pour une suggestion FLOUE : (libellé, coché ?).

    Un descripteur de version d'un côté ou de l'autre ⇒ « version différente
    probable » (décoché) ; un mot de même morceau (« Matrix (Intro) ») ⇒ « même
    morceau probable » (coché) ; sinon « à vérifier ». C'est l'ancien
    `_SAME_HINTS/_DIFF_HINTS` du dialogue, ramené au vocabulaire unique.
    """
    if parse_variant(titre_kworb).kind != Kind.NONE or parse_variant(titre_base).kind != Kind.NONE:
        return "⚠️ version différente probable", False
    mots = set(_tokens(titre_kworb)) | set(_tokens(titre_base))
    if mots & MOTS_DE_MEME_MORCEAU:
        return "✓ même morceau probable", True
    return "à vérifier", False


def mots_de_titre(titre: str | None) -> list[str]:
    """PUR. Les mots du titre, sans les invités (règle 3)."""
    return _tokens(strip_featuring(titre or ""))


def titre_contenu_ou_sigle(a: str | None, b: str | None) -> bool:
    """PUR. L'un des titres est-il l'autre en plus court — ses mots, deux au
    moins, à la suite dans l'autre (« Out The Game » / « Getting Out the Game »)
    — ou son SIGLE (« JW » / « James Worthy », « DCR » / « Dolce Camara
    Remix ») ? Jamais un titre générique (« Intro » se trouve partout). La
    question des règle 3 (2026-11-22) : deux pages, un même enregistrement ;
    le titre seul ne prouve rien, d'autres témoins sont exigés."""
    if titre_generique(a) or titre_generique(b):
        return False
    ma, mb = mots_de_titre(a), mots_de_titre(b)
    if not ma or not mb or ma == mb:
        return False
    for court, long_ in ((ma, mb), (mb, ma)):
        n = len(court)
        if (
            n >= 2
            and n < len(long_)
            and any(long_[i : i + n] == court for i in range(len(long_) - n + 1))
        ):
            return True
        if (
            n == 1
            and len(court[0]) >= 2
            and len(long_) == len(court[0])
            and "".join(m[0] for m in long_) == court[0]
        ):
            return True
    return False
