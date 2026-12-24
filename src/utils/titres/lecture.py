"""Lire un titre : son socle, et la version que son descripteur annonce (`parse_variant`)."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from enum import StrEnum

from src.utils.title_matching import normalize_title, strip_featuring
from src.utils.titres.vocabulaire import (
    _ANNEE_RE,
    _CITATION_RE,
    _DEGRES_DE_CENSURE,
    _DIFFUSION_COMPAGNONS,
    _GROUPE_FINAL_RE,
    _HORS_VERSION,
    _JUBILE_RE,
    _MOTS_COMPOSES,
    _MOTS_NEUTRES,
    _NUMERO_DE_VERSION,
    _REMASTERS,
    _REMIX_DE_RE,
    _REMIX_RE,
    _TIRET_RE,
    _VOCABULAIRE,
    DIFFUSION_FORTS,
    MOTS_DE_MEME_MORCEAU,
)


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
