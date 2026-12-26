"""Normalisation de titres pour le matching inter-sources (Kworb, YTM, Genius, DB).

UN SEUL normaliseur partagé : les divergences entre copies locales ont déjà
coûté des faux non-matchés ("MURDER INC" vs "MURDER INC.", "S.O.A.B" vs "SOAB",
"L'augmentation - Pt. 2" vs "L’augmentation, Pt. 2" — cf. JOURNAL 2026-07-02).
"""

import re
import unicodedata
from functools import lru_cache

from src.utils.encodage import reparer_c1

# Superpositions décoratives que Genius laisse dans certains titres
# (« F̶i̶e̶s̶t̶a̶ ») : barres et solidus combinants. Ce ne sont JAMAIS des accents,
# contrairement au reste du bloc U+0300-U+036F — les retirer en bloc casserait
# les caractères accentués écrits en forme décomposée.
_DECORATIVE_OVERLAYS = {0x0335, 0x0336, 0x0337, 0x0338}


def contains_as_words(needle: str, haystack: str) -> bool:
    """`needle` apparaît-il dans `haystack` comme MOT (ou suite de mots) ENTIER ?

    Une comparaison par sous-chaîne nue rend les noms courts dangereux : « IAM »
    est contenu dans « WILLIAMS », « Jul » dans « Julien ». Le piège a déjà mordu
    trois fois dans ce projet (certifs, départage d'homonymes Kworb, appariement
    d'artiste LRCLIB/Musixmatch) — d'où cette fonction unique plutôt qu'une limite
    de mot recopiée à chaque site.

    Ce qu'elle NE casse PAS : le relâchement utile reste entier, « Jul » matche
    toujours « Jul & SCH » — c'est bien un mot du tout.

    Les deux arguments doivent être NORMALISÉS par l'appelant (casse, accents,
    ponctuation) : cette fonction ne fait que l'ancrage.
    """
    if not needle or not haystack:
        return False
    # Sans autre signe que des espaces (le cas des noms et titres normalisés), les
    # bords de mot sont des espaces : même réponse, vingt fois plus vite.
    if haystack.replace(" ", "").isalnum() and needle == needle.strip():
        return f" {needle} " in f" {haystack} "
    # `(?<!\w)…(?!\w)` et non `\b…\b` : `\b` ne s'ancre pas après une apostrophe
    # ni avant un « $ » — une aiguille « ridin' » ne se contenait pas elle-même
    # (défaut vu dans `cert_matcher` le 2026-10-12). Neutre pour les appelants
    # actuels, qui normalisent en `[a-z0-9 ]` (mesuré : 0 nom ni titre en base
    # à bord non-mot après `normalize_name`/`normalize_title`).
    return re.search(rf"(?<!\w){re.escape(needle)}(?!\w)", haystack) is not None


def either_contains_as_words(a: str, b: str) -> bool:
    """L'un contient-il l'autre en MOTS ENTIERS, dans un sens ou dans l'autre ?

    Les deux chaînes doivent être NORMALISÉES par l'appelant — pour des TITRES,
    par `normalize_title` ou l'équivalent local (`_title_core`, `_title_key`).

    Mesuré sur le corpus réel (1 599 titres normalisés distincts, 2026-09-05) :
    l'inclusion NUE fabrique 1 212 rapprochements entre titres différents, dont
    **942 franchissent le seuil d'acceptation 0,72** des clients de paroles —
    « toi » ⊂ « etoile », « quoi » ⊂ « pourquoi », « og » ⊂ « yoga »,
    « gang » ⊂ « gangrene ». L'ancrage par mot les ramène à 249, en préservant
    ce que le bonus visait (« song » ⊂ « song pt ii », « ceo » ⊂ « ceo bonus »).
    Un simple plancher de longueur, lui, n'en écartait que 899 sur 1 212 et
    gardait « ares » ⊂ « la paresse » ou « casse » ⊂ « carcasse » : le défaut
    n'est pas la brièveté, c'est le franchissement de frontière de mot.
    """
    return contains_as_words(a, b) or contains_as_words(b, a)


#: Lettres que la décomposition Unicode NE TRAITE PAS, et qu'un passage en ASCII
#: SUPPRIME donc en silence. NFKD ne décompose `œ` ni `æ` — elles n'ont pas de
#: décomposition de compatibilité — et `ß`, `ø`, `ł`, `đ`, `þ`, `ð` sont des
#: lettres à part entière, pas des lettres accentuées.
#:
#: Sans cette table, `normalize_title('Peine de cœur')` rendait « peine de cur »
#: et `normalize_name('Sœur')` « s ur » : deux façons différentes de casser le
#: même mot, l'une en avalant la lettre, l'autre en la remplaçant par une
#: coupure de mot. Constaté le 2026-09-09 dans les logs — un identifiant Spotify
#: JUSTE refusé parce que « Peine de coeur » ne rejoignait pas « Peine de cœur ».
#:
#: Les deux casses sont présentes : ces fonctions ne normalisent pas la casse au
#: même moment, et une table à sens unique manquerait la moitié des titres.
_LIGATURES = {
    "œ": "oe",
    "Œ": "OE",
    "æ": "ae",
    "Æ": "AE",
    "ß": "ss",
    "ø": "o",
    "Ø": "O",
    "ł": "l",
    "Ł": "L",
    "đ": "d",
    "Đ": "D",
    "þ": "th",
    "Þ": "TH",
    "ð": "d",
    "Ð": "D",
}


def developper_ligatures(s: str) -> str:
    """Développe les ligatures AVANT toute décomposition Unicode.

    L'ordre n'est pas indifférent : après un passage en ASCII, il n'y a plus rien
    à développer — le caractère a disparu. C'est pour la même raison que
    `cert_normalize` place ses remplacements après sa suppression d'accents mais
    avant son filtre de ponctuation.

    ⚠️ `cert_normalize.normalize_text` porte sa PROPRE table, limitée à `Œ` et
    `Æ`, et ne l'a pas encore adoptée : mesuré le 2026-09-09, les fichiers de
    certifications contiennent `ß` (6), `ø` (12), `Ø` (63) et `ð` (6) qu'elle ne
    traite pas. Élargir sa table changerait ses clés de fusion — et son magasin
    ACCUMULE, ce qui fabriquerait des lignes fantômes exactement comme le
    2026-09-06 (130 lignes, « AU C?UR D'IAM » face à « AU CŒUR D'IAM »). Cette
    adoption demande sa propre passe mesurée, avec reconstruction et détection
    de fantômes. La divergence est donc CONNUE et datée, pas oubliée.
    """
    if not s:
        return ""
    for ligature, developpe in _LIGATURES.items():
        if ligature in s:
            s = s.replace(ligature, developpe)
    return s


def _strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def normalize_name(s: str) -> str:
    """Normalise un NOM d'artiste pour comparaison : minuscules, sans accents,
    tout ce qui n'est pas alphanumérique devient une espace.

    Après passage, la chaîne ne contient que ``[a-z0-9 ]`` — ce qui rend l'ancrage
    par limite de mot de `contains_as_words` prévisible. À ne pas confondre avec
    `normalize_title`, qui ampute les suffixes « feat. X » : sur un nom d'artiste
    ce serait une mutilation.
    """
    s = _strip_accents(developper_ligatures(s or "").lower())
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def names_match_as_words(a: str, b: str) -> bool:
    """Deux libellés d'artiste désignent-ils le même ? Égalité, ou inclusion en
    MOTS ENTIERS dans un sens ou dans l'autre.

    Prédicat BOOLÉEN, sans repli flou, destiné aux sites qui confirmaient jusqu'ici
    par sous-chaîne nue (``a in b or b in a``). Le repli `difflib` de
    `_artist_match` / `update_kworb._names_match` n'est délibérément PAS repris :
    on cherche à retirer un faux positif, pas à élargir l'acceptation.

    Ce qui est refusé : « IAM » face à « Williams », « Isha » face à « Misha Van
    Der Werf », « SCH » face à « ScHoolboy Q ».
    Ce qui reste accepté : « Jul » face à « Jul & SCH », « Isha » face à
    « Isha (7) » (suffixe de désambiguïsation Genius).
    """
    na, nb = normalize_name(a), normalize_name(b)
    if not na or not nb:
        return False
    return na == nb or either_contains_as_words(na, nb)


def noms_de_meme_graphie(a: str, b: str) -> bool:
    """`names_match_as_words`, ou les mêmes lettres une fois espaces et signes
    retirés, « $ » lu « s » : « 20 Syl » / « 20syl », « Ma$e » / « Mase »
    (mesuré le 2026-10-26 : les deux seules fausses alertes de la simulation
    « artistes crédités par Spotify » sur les remix nus)."""

    def lettres(n: str) -> str:
        return normalize_name(n.replace("$", "s")).replace(" ", "")

    return names_match_as_words(a, b) or bool(lettres(a)) and lettres(a) == lettres(b)


#: Caractères SANS LARGEUR : espace de largeur nulle, liants, joint insécable,
#: BOM. Ils ne se voient pas — et c'est précisément le danger : ils DISTINGUENT
#: deux chaînes que l'œil lit comme identiques. Genius en sème dans ses titres
#: (« ​bank », et quatre `U+200B` devant « très tard le soir »), et comme
#: l'unicité d'un morceau est `UNIQUE(title, artist_id)`, deux fiches naissent
#: pour un seul morceau — doublon fusionné à la main le 2026-09-07, dont chaque
#: moitié portait des données que l'autre n'avait pas.
_SANS_LARGEUR = {0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF}

#: Caractères « tag » (U+E0000–U+E007F) : invisibles eux aussi, Genius en sert
#: (JeanJass #12434, « \U000E006Aintro », 2026-11-23). Seule leur raison d'être est
#: gardée : la suite qui suit le drapeau noir et finit par CANCEL TAG fait les
#: drapeaux de sous-région (🏴 + tags = Angleterre, Écosse, pays de Galles).
_DRAPEAU_A_TAGS_RE = re.compile("(\U0001f3f4[\U000e0020-\U000e007e]+\U000e007f)")
_TAGS_RE = re.compile("[\U000e0000-\U000e007f]+")


def _sans_tags(texte: str) -> str:
    morceaux = _DRAPEAU_A_TAGS_RE.split(texte)
    # split avec groupe : les indices impairs sont les drapeaux, gardés tels quels.
    return "".join(m if i % 2 else _TAGS_RE.sub("", m) for i, m in enumerate(morceaux))


def clean_stored_title(title: str) -> str:
    """Titre tel qu'il doit être ENREGISTRÉ : sans caractère invisible.

    À ne pas confondre avec ses deux voisines : `normalize_title` sert au
    MATCHING (elle écrase casse, accents et ponctuation, et ampute les
    featurings — illisible), `clean_display_title` sert à l'AFFICHAGE (elle
    retire en plus les barres décoratives, qui font pourtant partie du titre et
    doivent rester en base). Celle-ci ne retire que ce qui n'a AUCUN sens : des
    caractères qui ne s'impriment pas et ne servent qu'à fabriquer des doublons.

    Appliquée à l'écriture (`save_track`, `rename_track`), elle est ce qui rend
    le défaut auto-correctif : un titre pollué ne crée plus une seconde fiche,
    il retombe sur l'existante. Les octets d'un autre encodage aussi (« Le
    myst\x8fre feminin » sert « mystère », `encodage.reparer_c1`, 2026-11-06).
    """
    if not title:
        return ""
    propre = "".join(ch for ch in reparer_c1(title) if ord(ch) not in _SANS_LARGEUR)
    propre = _sans_tags(propre)
    return unicodedata.normalize("NFC", propre).strip()


def clean_display_title(title: str) -> str:
    """Titre prêt à l'affichage : accents recomposés, décorations barrées retirées.

    `normalize_title` est réservé au matching (il écrase la casse et la
    ponctuation) ; ici on ne touche qu'à ce qui empêcherait un rendu propre.
    """
    if not title:
        return ""
    text = clean_stored_title(title)
    return "".join(ch for ch in text if ord(ch) not in _DECORATIVE_OVERLAYS).strip()


def split_title_paren(title: str) -> tuple[str, str | None]:
    """Sépare un titre de sa parenthèse FINALE, pour l'affichage.

        « Fiesta (Interlude) »  → ("Fiesta", "(Interlude)")
        « Outro (Labrador bleu) » → ("Outro", "(Labrador bleu)")
        « McQueen / Givenchy »  → ("McQueen / Givenchy", None)

    Contrairement à `normalize_title` (qui écrase la ponctuation et sert au
    matching), on préserve la graphie : la dataviz « Structure » rend le titre en
    SemiBold et sa parenthèse en Light. Seule la parenthèse en fin de chaîne est
    détachée — une parenthèse interne (« 3ein (part 1) / Risotto ») reste dans le
    titre.
    """
    if not title:
        return "", None
    stripped = title.strip()
    match = re.search(r"\s*(\([^()]*\))$", stripped)
    if not match:
        return stripped, None
    head = stripped[: match.start()].strip()
    # Un titre entièrement parenthésé n'a pas de « tête » : on le laisse entier.
    return (head, match.group(1)) if head else (stripped, None)


_FEAT_DANS_UN_GROUPE = re.compile(
    r"([\(\[][^\(\)\[\]]*?)\s*[-–]?\s*\b(?:feat|ft|featuring)\b\.?\s+[^\(\)\[\]]*(?=[\)\]])",
    re.IGNORECASE,
)


_GROUPE_D_INVITES = re.compile(
    r"\s*[\(\[]\s*(feat|ft|avec|with)\b\.?([^\)\]]*)[\)\]]", re.IGNORECASE
)

#: Un groupe « (with …) » / « (avec …) » qui porte l'un de ces mots n'est pas
#: une liste d'invités : « (With You Remix) » est un remix, « (with DJ Akademiks
#: Intro) » une version (2026-10-11, mesuré sur 58 275 titres de la base et des
#: certifs : ces deux-là, plus « (WITHOUT YOU) » que l'absence de limite de mot
#: lisait comme « with »). Pas de règle d'article : « (with The Weeknd) ».
_PAS_DES_INVITES = frozenset(
    {"remix", "rmx", "mix", "edit", "version", "intro", "outro", "interlude", "live", "skit"}
)


#: Un groupe d'invités que la source a COUPÉ, sans parenthèse fermante, en fin
#: de titre : Kworb tronque à 100 signes (« Costa Rica (with Bas & JID feat.
#: Guapdad 4000, … Buddy & Ski Ma », 2026-11-14).
_GROUPE_D_INVITES_TRONQUE = re.compile(
    r"\s*[\(\[]\s*(feat|ft|featuring|avec|with)\b\.?([^\(\)\[\]]*)$", re.IGNORECASE
)

#: « Titre ft. X » sans parenthèses : la mention court jusqu'à la fin, ou
#: jusqu'à un « - Descripteur » FINAL qui la suit (« … feat. Kid Cudi & Travis
#: Barker - Remix » : le « - Remix » reste, 2026-11-14). Seul un descripteur
#: court : « Artiste feat. X - Titre (Clip) » (titres de vidéos) ne change pas.
_FEAT_NU = re.compile(
    r"\s+(?:feat|ft)\.?\s+.*?(?=\s+[-–]\s+(?:[\w']+\s+){0,2}(?:remix|rmx|mix|edit|live)\s*$|$)",
    re.IGNORECASE,
)


#: « Titre feat. X (Remix) » : le groupe FINAL qui dit une version reste
#: (« YO feat. Headie One (Remix) » était lu « YO », C12, 2026-12-22). Pas quand
#: un tiret suit les invités : « Artiste feat. X - Titre (Remix) » (vidéos).
_FEAT_NU_AVANT_VERSION = re.compile(
    r"\s+(?:feat|ft)\.?\s+(?:(?!\s[-–])[^\(\[])+"
    r"(?=[\(\[][^\(\)\[\]]*\b(?:remix|rmx|mix|edit|live)\b[^\(\)\[\]]*[\)\]]\s*$)",
    re.IGNORECASE,
)


def _retirer_si_invites(m: re.Match) -> str:
    if m.group(1).lower() in ("feat", "ft", "featuring"):
        return ""
    mots = re.findall(r"[a-z0-9]+", _strip_accents(m.group(2).lower()))
    if not mots or _PAS_DES_INVITES & set(mots):
        return m.group(0)
    return ""


def strip_featuring(s: str) -> str:
    """Retire les mentions de featuring d'un titre, graphie conservée par ailleurs.

        « Titre (feat. X) » / « Titre [ft. X] » → « Titre »
        « Ronaldinho qui jongle ft. ISHA »      → « Ronaldinho qui jongle »

    Première étape de `normalize_title`, exposée seule parce que la lecture des
    descripteurs de version (`version_descriptors`) doit voir « Evasion (feat.
    China) - Version Radio » comme « Evasion - Version Radio » AVANT de chercher
    le descripteur — sans écraser la ponctuation qui porte ce descripteur.
    """
    if not s:
        return ""
    # Retirer les suffixes featuring : "Titre (feat. X)" / "[feat. X]" → "Titre"
    s = _GROUPE_D_INVITES.sub(_retirer_si_invites, s)
    # « Titre (Remix feat. X) » : la mention d'invité DANS un groupe ouvert part
    # seule, le groupe reste (« (Remix) »). Sans ce cran, l'expression suivante
    # coupait de « feat. » jusqu'à la fin — parenthèse fermante comprise — et
    # le descripteur devenait illisible (« Can't Tell Me Nothing (Remix » lu
    # comme le titre nu). Mesuré le 2026-10-10 sur 68 915 titres en base : 9
    # changent, tous en mieux.
    s = _FEAT_DANS_UN_GROUPE.sub(r"\1", s)
    s = _GROUPE_D_INVITES_TRONQUE.sub(_retirer_si_invites, s)
    # "Titre ft. X" sans parenthèses (vu sur kworb : "Ronaldinho qui jongle ft. ISHA")
    s = _FEAT_NU_AVANT_VERSION.sub(" ", s)
    return _FEAT_NU.sub("", s)


#: Mémorisée : le regroupement des projets de Kanye normalisait 83 000 fois les mêmes
#: ~2 000 titres, à chaque geste (A10 de la revue du 2026-12-22).
@lru_cache(maxsize=1 << 16)
def normalize_title(s: str) -> str:
    """Normalise un titre : feat (avec/sans parenthèses), apostrophes, accents,
    points (acronymes), ponctuation, espaces avant chiffres, casse."""
    if not s:
        return ""
    s = strip_featuring(s)
    # Unifier/supprimer les apostrophes (typographiques ou droites)
    s = re.sub(r"['’‘`´]", "", s)
    # AVANT le passage en ASCII : après, la ligature a disparu (cf. la table).
    s = developper_ligatures(s)
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    # Points supprimés (acronymes : "S.O.A.B"→"SOAB", "Pt. 2"→"Pt 2")
    s = s.replace(".", "")
    # Autre ponctuation → espace ("L'augmentation - Pt 2" ≈ "…, Pt 2")
    s = re.sub(r"[^\w\s]", " ", s)
    # Espace avant chiffre supprimé ("Vol.3"/"Vol. 3"→"vol3", "Pt 2"→"pt2")
    s = re.sub(r"\s+(?=\d)", "", s)
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s


#: Suffixes qui désignent une ÉDITION d'un disque, et non un autre disque.
#: Liste FERMÉE, et c'est le point : un simple préfixe commun rattacherait une
#: suite (« Matrix II ») à son aînée.
_MARQUEURS_EDITION = re.compile(
    r"^\s*(bonus|deluxe|de luxe|reedition|reissue|edition|version|remaster\w*"
    r"|anniversaire|collector|integrale)\b",
    re.IGNORECASE,
)


def cle_album(titre: str | None) -> str:
    """Clé de comparaison d'un titre d'album — jamais vide : « … » et « ... »
    normalisent à la chaîne vide (points supprimés), le titre brut sert alors.
    Partagée par les écarts Deezer et le catalogue des parutions (une parution
    Deezer ADOPTE la parution héritée de `tracks.album` qui porte la même clé)."""
    brut = (titre or "").strip()
    return normalize_title(brut) or unicodedata.normalize("NFKD", brut).lower()


def base_album_key(titre_normalise: str, cles_connues) -> str | None:
    """Album de la base auquel rattacher une entrée d'album, ou None.

    Correspondance exacte d'abord. Sinon, une entrée qui PROLONGE un titre connu
    par un marqueur d'édition (« [Bonus] », « (Deluxe) »…) est une édition du
    même disque, pas un autre album.

    Partagé par le scrape Spotify (pour additionner les pistes d'une réédition)
    et par Kworb (pour ne pas perdre l'identifiant d'une édition qu'il écarte).
    Une seule implémentation : deux copies d'un matcher, c'est la garantie qu'un
    futur correctif n'en touchera qu'une (cf. JOURNAL 2026-09-04).
    """
    if titre_normalise in cles_connues:
        return titre_normalise
    for cle in cles_connues:
        reste = titre_normalise[len(cle) :]
        if titre_normalise.startswith(cle) and _MARQUEURS_EDITION.match(reste):
            return cle
    return None


def meme_album(album: str | None, autre: str | None) -> bool:
    """Deux noms de disque désignent-ils le même disque (ou une édition de
    lui : « Temps mort » / « Temps mort (Réédition) », « 444 Nuits » /
    « 444Nuits (Version rouge) ») ? Faux si l'un manque."""
    if not album or not autre:
        return False
    a, b = (re.sub(r"(?<=\d) (?=[a-z])", "", cle_album(x)) for x in (album, autre))
    return base_album_key(a, {b}) is not None or base_album_key(b, {a}) is not None


def meme_personne(a: str, b: str) -> bool:
    """Un nom dans l'autre, en mots entiers (« Sniper » / « Tunisiano (Sniper) »)."""
    a, b = normalize_name(a), normalize_name(b)
    return bool(a and b) and (a == b or contains_as_words(a, b) or contains_as_words(b, a))
