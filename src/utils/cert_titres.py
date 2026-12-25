"""Une certification appartient-elle à CE morceau ? (CORRECTIFS 1.9, 2026-10-09)

Le matcher (`cert_matcher`) rapproche par MOTS CONTENUS, dans les deux sens :
un titre court y prenait la certif d'un titre plus long (Booba « Life » ←
« TUBA LIFE », Diamant ; « 92i » ← « 92I VEYRON » ; « La zone » ← « J'FAIS
PLAISIR À LA ZONE »), et un titre de certif qui n'était que le DÉBUT du titre
de la fiche passait pour une troncature (« Remote Control pt 2 » ←
« REMOTE CONTROL », « Drill FR 4 » ← « DRILL FR »). Ce module tranche APRÈS le
matcher, qui reste un pré-filtre rapide.

Décision utilisateur du 2026-10-09 — titres équivalents, plus ces seuls écarts :
featuring ; édition du même enregistrement (« REMAST 2016 », radio edit) ;
titre COUPÉ par la source (« QUI SEME LE VENT » pour « Qui sème le vent
récolte le tempo ») ; sous-titre entre parenthèses (« Make Her Say (I Poke Her
Face) » ← « MAKE HER SAY »). Refusés : mots en plus côté certif hors
parenthèses, numéro de partie, version (live, remix, freestyle — l'écho ↩
seulement), certif d'album sur un morceau (filtrée par l'appelant).

Le sous-titre est admis des DEUX côtés, entre parenthèses seulement : « DAY 'N'
NITE (NIGHTMARE) » est le même morceau que « Day 'N' Nite ». Quand une AUTRE
fiche porte exactement le titre de la certif, elle seule la reçoit
(`certification_enricher`, exclusivité) — c'est ce qui départage un original et
sa version au descripteur inconnu (« Mr. Rager (Prime Day Show x Kid Cudi) »).
"""

from __future__ import annotations

import re

from src.utils.cert_normalize import normalize_text
from src.utils.contenants import parties_du_titre
from src.utils.title_matching import names_match_as_words
from src.utils.version_descriptors import (
    Kind,
    est_edition_de_diffusion,
    parse_variant,
    parties_du_morceau,
    titre_generique,
    titres_equivalents,
)

_FEAT = re.compile(
    r"[\(\[]\s*(?:feat|ft|featuring)\b[^\)\]]*[\)\]]|\s+(?:feat|ft|featuring)\b.*$",
    re.IGNORECASE,
)
#: Ce qui reste d'un titre et désigne une AUTRE partie : « PT 2 », « PART 2 »,
#: « PARTIE 2 », « VOL 3 », « 4 », « II ».
#: Un nombre ou un chiffre romain SEUL n'est une partie que s'il est tout le
#: reste (« I Poke Her Face » n'est pas la partie I).
_PARTIE = re.compile(
    r"^(?:(?:PT|PART|PARTIE|VOL|VOLUME|CHAPITRE|CHAPTER|EPISODE|EP)\s*(?:\d+|[IVX]+)\b"
    r"|(?:\d+|II|III|IV|V|VI|VII|VIII|IX|X)$)"
)
_PARENTHESE_FINALE = re.compile(r"^(.*?)\s*[\(\[]([^\)\]]*)[\)\]]\s*$")
#: Le numéro de partie FINAL, en chiffres ou en romain (« BITCH PLEASE II »).
_NUMERO_FINAL = re.compile(r"\s+(\d{1,3}|II|III|IV|V|VI|VII|VIII|IX|X)$")
_ROMAINS = {"II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6, "VII": 7, "VIII": 8, "IX": 9, "X": 10}


#: La PLACE d'une piste en lettre grecque devant son titre (*Ipséité* de Damso, que
#: Genius numérote de « Α. » à « Ω. »), et la lettre latine que la SNEP met à la place.
_PLACE_GRECQUE = re.compile(r"^\s*[Α-Ωα-ω]\s*\.?\s+(?=\S)")
_PLACE_LATINE = re.compile(r"^\s*[A-Z]\s*\.\s+(?=\S)")


def place_grecque(titre: str | None) -> bool:
    return bool(_PLACE_GRECQUE.match(titre or ""))


def _sans_place(titre_fiche, titre_certif) -> tuple:
    """Les deux titres sans la place de la piste, quand la fiche en porte une en lettre
    grecque : « Γ. Mosaïque solitaire » / SNEP « C. MOSAÏQUE SOLITAIRE » (Q5,
    2026-12-25 : 11 certifs perdues, dont 5 Diamants). Sans lettre grecque, rien :
    « A. » peut faire partie du titre."""
    if not place_grecque(titre_fiche):
        return titre_fiche, titre_certif
    return (
        _PLACE_GRECQUE.sub("", titre_fiche),
        _PLACE_LATINE.sub("", _PLACE_GRECQUE.sub("", titre_certif or "")),
    )


def _numero_final(k: str) -> int | None:
    """Le numéro final d'une clé, romain lu en chiffres (« … II » → 2)."""
    m = _NUMERO_FINAL.search(k)
    if not m:
        return None
    n = m.group(1)
    return int(n) if n.isdigit() else _ROMAINS[n]


def cle(titre: str | None) -> str:
    """Titre comparable : sans featuring, normalisé comme le magasin des certifs."""
    return normalize_text(_FEAT.sub("", titre or "")).strip()


def _sous_titre(titre: str, autre_cle: str) -> bool:
    """`titre` = « <autre> (<sous-titre>) », le sous-titre n'étant ni une
    version, ni une édition, ni un numéro de partie."""
    m = _PARENTHESE_FINALE.match(_FEAT.sub("", titre or "").strip())
    if not m or cle(m.group(1)) != autre_cle:
        return False
    interieur = normalize_text(m.group(2))
    if not interieur or _PARTIE.match(interieur):
        return False
    return parse_variant(titre).kind == Kind.NONE


def certif_d_une_version(titre_fiche: str | None, titre_certif: str | None) -> bool:
    """La certif est celle d'une VERSION (« DOLCE CAMARA (SNIGHT B REMIX) ») que
    la fiche — l'original — porte faute de fiche pour la version : l'écran le
    dit (« ↩ certif de … »), décision utilisateur 2026-10-09."""
    return (
        parse_variant(titre_certif).kind != Kind.NONE
        and parse_variant(titre_fiche).kind == Kind.NONE
    )


def meme_numero_final(titre_fiche: str | None, titre_certif: str | None) -> bool:
    """Même titre au même numéro final, écrit en chiffres d'un côté, en romain
    de l'autre : « Bitch Please 2 » ← RIAA « BITCH PLEASE II » (2026-11-26, la
    fiche Genius gardée par la fusion de sa ressortie). Le numéro se compare
    lui-même : « Serrure #667 » n'est pas « SERRURE #5 ». Partagé par le juge
    de la pose et le pré-filtre du matcher (`equivalents_ou_numerotes`)."""
    f, c = cle(titre_fiche), cle(titre_certif)
    return (
        bool(f and c)
        and (n := _numero_final(f)) is not None
        and n == _numero_final(c)
        and _NUMERO_FINAL.sub("", f) == _NUMERO_FINAL.sub("", c)
    )


def equivalents_ou_numerotes(titre_fiche: str | None, titre_certif: str | None) -> bool:
    """Le juge du PRÉ-FILTRE du matcher (`_indices_par_le_juge`) : l'équivalence
    des titres, plus le même numéro final — sans lui, la pose ne voyait jamais
    la certif que son juge admet (`certif_non_reliee`, Eminem 2026-11-26)."""
    titre_fiche, titre_certif = _sans_place(titre_fiche, titre_certif)
    return titres_equivalents(titre_fiche, titre_certif) or meme_numero_final(
        titre_fiche, titre_certif
    )


def remix_d_un_autre(titre_fiche: str | None, titre_certif: str | None, credit: str | None) -> bool:
    """La certif d'un remix NU (« GOOSEBUMPS (REMIX) », Travis Scott & HVME) sur
    un remix NOMMÉ (« goosebumps (Mike Dean Remix) ») dont le crédit ne nomme
    pas le remixeur : c'est l'autre remix, celui que l'organisme a certifié. Le
    titre seul ne le voit pas, et la bonne fiche peut ne rien porter (Kendrick
    Lamar n'est qu'auteur du remix de HVME). Mesuré le 2026-12-24 : 4 fiches sur
    toute la base, 4 fausses."""
    vf = parse_variant(titre_fiche)
    if vf.kind != Kind.REMIX_NAMED or parse_variant(titre_certif).kind != Kind.REMIX_BARE:
        return False
    return not (vf.remixer and names_match_as_words(vf.remixer, credit or ""))


def certif_du_morceau(titre_fiche: str | None, titre_certif: str | None) -> bool:
    titre_fiche, titre_certif = _sans_place(titre_fiche, titre_certif)
    f, c = cle(titre_fiche), cle(titre_certif)
    if not f or not c:
        return f == c
    if f == c or titres_equivalents(titre_fiche, titre_certif):
        return True
    # Garde du JUGE (chantier D, 2026-10-12) : deux numéros de partie, deux
    # morceaux — « Father Stretch My Hands Pt. 1 & Pt. 2 » (l'enchaînement) ne
    # prend pas la certif de « PT 1 ». Mesuré sur 1 600 paires fiche ↔ certif
    # réelles : 3 rattachements retirés, tous faux. `_PARTIE` reste : il juge
    # le RESTE d'un titre coupé (« 2.0 », « II », « (2023) »), que le juge ne
    # voit pas comme une partie.
    if parties_du_morceau(titre_fiche) != parties_du_morceau(titre_certif):
        return False
    if meme_numero_final(titre_fiche, titre_certif):
        return True
    vc = parse_variant(titre_certif)
    if vc.kind != Kind.NONE and parse_variant(titre_fiche).kind == Kind.NONE:
        # Certif d'une VERSION (« SUZY (LIVE 2006) ») sur l'ORIGINAL : gardée
        # tant que la version n'a pas sa fiche (règle existante) ; quand elle
        # l'a, `echos_de_versions` la lui rend et l'original n'en garde que
        # l'écho ↩. Le socle doit être le titre de la fiche, rien de plus.
        return cle(vc.socle) == f
    if c.startswith(f + " "):
        # Mots EN PLUS côté certif : seulement une édition du même
        # enregistrement, ou un sous-titre entre parenthèses.
        reste = c[len(f) :].strip()
        if titre_generique(reste):
            # « ALL OF THE LIGHTS (INTERLUDE) » : une PLACE dans le projet n'est
            # pas un sous-titre, c'est un autre morceau (l'Interlude de *My
            # Beautiful Dark Twisted Fantasy*, 2026-10-10). Côté fiche, l'inverse
            # reste vrai : « Matrix (Intro) » est le morceau Matrix.
            return False
        return est_edition_de_diffusion(reste.lower()) or _sous_titre(titre_certif, f)
    if f.startswith(c):
        # Certif plus COURTE : coupée par la source (en plein mot, au moins 8
        # caractères), ou la fiche porte un sous-titre — jamais une autre
        # partie, jamais une version de la fiche.
        reste = f[len(c) :].strip()
        if _PARTIE.match(reste) or parse_variant(titre_fiche).kind != Kind.NONE:
            return False
        if titre_generique(c):
            # « INTERLUDE » n'est pas le début coupé d'« Interlude - 420
            # mètres » : un titre GÉNÉRIQUE ne désigne que lui-même (2026-10-14,
            # SCH : la certif allait sur ses cinq interludes). Miroir de la
            # règle des mots en plus côté certif.
            return False
        if any(cle(p) == c for p in parties_du_titre(titre_fiche)):
            # Deux morceaux joints (« The Way You Move/Hey Ya! - Long
            # Versions ») : la certif d'UN des deux n'est pas celle de la page
            # (2026-12-24). Celle qui nomme les deux est un titre équivalent.
            return False
        # Un titre de certif COURT ne vaut que par un sous-titre entre
        # parenthèses : sinon « LA » irait sur « La zone ».
        return len(c) >= 8 or _sous_titre(titre_fiche, c)
    return False
