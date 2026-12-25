"""Les mots et les motifs qui disent une version, une édition ou un remix."""

from __future__ import annotations

import re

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
    # « (A Capella) », en deux mots : la graphie française (K3, 2026-12-25).
    (re.compile(r"\ba\s?c{1,2}ap{1,2}el{1,2}as?\b"), "acapella"),
    # « (Maquette) » : la démo, en français (Keny Arkana, Rim'K).
    (re.compile(r"\bmaquette\b"), "demo"),
    (re.compile(r"\bchoppednotslopped\b"), "chopped"),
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


#: Un groupe entre parenthèses ou crochets. UNE définition : une seconde, plus bas,
#: remplaçait celle-ci en silence (crible `test_noms_de_module_uniques`, 2026-11-25).
_GROUPE = re.compile(r"[\(\[]([^\)\]]*)[\)\]]")
