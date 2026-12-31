"""
Paroles synchronisées : cross-check des sources + alignement d'affichage.

Deux rôles :

1. **Cross-check des sources** (`compare_synced`) : croise le LRC LRCLIB (source 1) et
   le LRC YTM (source 2). Si les deux concordent → `confidence=2` (on garde LRCLIB).
   Sinon on **départage par la durée réelle** du morceau (`sync_error`) et on pose
   `confidence=1`. Une seule source → `confidence=1`. C'est le LRC retenu qui part en
   base (`track.lyrics.synced`) avec sa source/confidence.

2. **Découpage temporel** (`extract_sections`) : retrouve, pour chaque en-tête de
   section `[Couplet : artiste]`, l'intervalle `(start, end)` en secondes, en
   alignant sa 1ʳᵉ ligne sur le LRC. Le matching est **monotone** (recherche en
   avant uniquement) pour éviter qu'une ligne de refrain répétée ne se cale sur une
   occurrence antérieure → intervalles non croissants / incohérents.

3. **Alignement d'affichage** (`annotate_sections`) : habillage texte de (2) — annote
   chaque en-tête avec son intervalle `⏱ 0:12 → 0:45`. Les consommateurs qui veulent
   les temps (dataviz « Structure ») passent par `extract_sections`, pas par le texte.
"""

import re
from bisect import bisect_left
from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass
from difflib import SequenceMatcher

_LRC_RE = re.compile(r"\[(\d+):(\d+)(?:[.:](\d+))?\]\s*(.*)")


def parse_lrc(lrc: str) -> list[tuple[float, str]]:
    """Texte LRC → [(secondes, texte)]."""
    out = []
    for line in (lrc or "").splitlines():
        m = _LRC_RE.match(line.strip())
        if not m:
            continue
        mn, sc, cs, txt = m.groups()
        t = int(mn) * 60 + int(sc) + (int(cs) / 100 if cs else 0)
        out.append((t, txt.strip()))
    return out


#: Un minutage qui recule de plus que ça n'est pas un arrondi (deux voix notées à
#: quelques centièmes l'une de l'autre).
RECUL_MAX_S = 1.0
#: Au-delà, ce ne sont plus deux voix qui se chevauchent : une ligne est minutée
#: ailleurs dans le morceau (« Complexion », 263 s puis 202 s).
RECUL_FAUTIF_S = 10.0


def recul_du_minutage(lrc: str | None) -> float:
    """PUR. Le plus grand retour en arrière d'une ligne à la suivante, en secondes."""
    temps = [t for t, _ in parse_lrc(lrc or "")]
    return max((a - b for a, b in zip(temps, temps[1:], strict=False)), default=0.0)


def en_ordre(lrc: str) -> str:
    """PUR. Le LRC, ses lignes remises dans l'ordre du temps s'il recule de plus de
    `RECUL_MAX_S` (revue du 2026-12-25, P11) : LRCLIB note parfois la seconde voix
    après la première. Une ligne sans minutage reste derrière celle qu'elle suit."""
    if recul_du_minutage(lrc) <= RECUL_MAX_S:
        return lrc
    temps, lignes = float("-inf"), []
    for ligne in lrc.splitlines():
        if lue := parse_lrc(ligne):
            temps = lue[0][0]
        lignes.append((temps, ligne))
    return "\n".join(ligne for _t, ligne in sorted(lignes, key=lambda x: x[0]))


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]", " ", (s or "").lower())
    # collapse espaces fait dans l'appelant


def _norm2(s: str) -> str:
    return " ".join(_norm(s).split())


def _fmt(t: float) -> str:
    m, s = int(t) // 60, int(t) % 60
    return f"{m}:{s:02d}"


# Longueur normalisée minimale du début commun pour valoir alignement : en
# dessous, « j'te jure » ouvrirait n'importe quelle ligne.
_PREFIX_MIN = 15


def _is_prefix_match(a: str, b: str) -> bool:
    """Les deux lignes normalisées partagent-elles un DÉBUT assez long ?

    Les deux sources ne découpent pas les vers pareil et le match exact comme la
    similarité globale s'y cassent, alors que l'ancrage temporel est certain :
    - Genius agrège plusieurs lignes LRC en une (« …pas différents : moi aussi,
      j'en veux… » = 2 lignes LRC) → l'une est préfixe de l'autre ;
    - Genius double une ligne de hook (« chaque jour… chaque jour… ») là où le
      LRC la joint à la suivante → ni l'une ni l'autre n'est préfixe, mais le
      début commun est franc.
    Comparaison **par mots** (jamais au milieu d'un mot) pour éviter les
    faux positifs.
    """
    wa, wb = a.split(), b.split()
    shared: list[str] = []
    for x, y in zip(wa, wb, strict=False):
        if x != y:
            break
        shared.append(x)
    return len(" ".join(shared)) >= _PREFIX_MIN


def _is_header(line: str) -> bool:
    stripped = line.strip()
    return stripped.startswith("[") and stripped.endswith("]")


@dataclass(frozen=True)
class LyricSection:
    """Une section de paroles datée : `[Couplet 1 : Isha]` → 12.0 s → 45.0 s.

    `label` = en-tête SANS les crochets. `header_index` = index de la ligne
    d'en-tête dans le texte structuré. `start`/`end` sont `None` quand la section
    n'a pas pu être alignée sur le LRC (aucune de ses 3 premières lignes retrouvée).

    `content_lines == 0` distingue le **non-alignable** de l'**échec d'alignement** :
    un en-tête de regroupement (« [Partie 2 : Risotto Gambas] » sur un 2-en-1) ou
    une « [Outro Instrumentale] » n'a aucune parole à ancrer — ce n'est pas un raté.

    `end` = borne d'AFFICHAGE (début de la section suivante) ; `sung_end` = dernière
    ligne réellement chantée. L'écart entre les deux est une **plage instrumentale**
    (solo, interlude non chanté) : c'est lui qui permet de la colorer à part.
    """

    label: str
    header_index: int
    start: float | None
    end: float | None
    content_lines: int = 0  # lignes de paroles sous l'en-tête (0 = rien à aligner)
    sung_end: float | None = None  # dernière ligne CHANTÉE (≠ `end` si plage instru)


#: En dessous, une ligne unique (« yeah ») ne prouve pas où l'on est.
_REPERE_MIN = 10
#: Similarité à partir de laquelle deux lignes sont la même, écrite autrement.
_SIMILAIRE = 0.82


def _a_un_quasi_double(ligne: str, autres: Collection[str]) -> bool:
    """PUR. Une AUTRE ligne dit presque la même chose : même début, ou similaire."""
    juge = SequenceMatcher(None, "", ligne)
    for autre in autres:
        if autre == ligne:
            continue
        if _is_prefix_match(ligne, autre):
            return True
        juge.set_seq1(autre)
        if (
            juge.real_quick_ratio() >= _SIMILAIRE
            and juge.quick_ratio() >= _SIMILAIRE
            and juge.ratio() >= _SIMILAIRE
        ):
            return True
    return False


def _reperes(lignes: list[str], lrc: list[str]) -> list[tuple[int, int]]:
    """PUR. Paires (ligne des paroles, ligne du LRC) SÛRES, croissantes des deux côtés :
    la ligne est la même, et unique dans chacun des deux textes (normalisés). Un vers de
    refrain dont une seule reprise est écrite autrement n'est pas unique pour autant : il
    bornait au mauvais refrain (« Re Magnificat » de Vald)."""
    n_lignes, n_lrc = Counter(lignes), Counter(lrc)
    place = {x: i for i, x in enumerate(lrc) if n_lrc[x] == 1 and len(x) >= _REPERE_MIN}
    toutes = sorted(n_lignes.keys() | n_lrc.keys())
    paires = [
        (g, place[x])
        for g, x in enumerate(lignes)
        if x in place and n_lignes[x] == 1 and not _a_un_quasi_double(x, toutes)
    ]
    # Plus longue suite croissante : une ligne déplacée d'un texte à l'autre s'écarte.
    queues: list[int] = []
    bouts: list[int] = []
    avant: list[int | None] = []
    for i, (_, pos) in enumerate(paires):
        k = bisect_left(queues, pos)
        avant.append(bouts[k - 1] if k else None)
        if k == len(queues):
            queues.append(pos)
            bouts.append(i)
        else:
            queues[k], bouts[k] = pos, i
    suite, i = [], bouts[-1] if bouts else None
    while i is not None:
        suite.append(paires[i])
        i = avant[i]
    return suite[::-1]


def extract_sections(structured: str, lrc: str) -> list[LyricSection]:
    """Sections du texte structuré, datées par alignement sur le LRC.

    Renvoie `[]` si pas de LRC, pas de texte ou aucun en-tête `[...]`. L'`end` de
    la dernière section vaut le DERNIER TIMESTAMP du LRC (pas la durée du morceau :
    une coda instrumentale n'est pas couverte — c'est à l'appelant de l'étendre).

    Le matching est **monotone** : chaque section cherche après la dernière ligne
    alignée, ce qui empêche un refrain répété de se caler sur une occurrence
    antérieure (piège documenté dans CLAUDE.md, verrouillé par les tests).

    Il est aussi BORNÉ par les lignes uniques aux deux textes (`_reperes`) : une
    section ne se cale jamais au-delà d'une ligne sûre qui la suit. Sans borne, un
    pont mal retrouvé partait sur celui de la fin et avalait le couplet (« Mort Ce
    soir » de Josman, 2026-12-31).
    """
    lrc_lines = parse_lrc(lrc)
    if not lrc_lines or not structured:
        return []

    norm_lrc = [(_norm2(txt), t) for t, txt in lrc_lines if txt.strip()]
    n_lrc = len(norm_lrc)

    def find_from(text: str, start_idx: int, stop_idx: int, pending: list[str]):
        """
        Timestamp alignant `text` dans [start_idx, stop_idx[ (recherche EN AVANT).
        Trois passes, de la plus sûre à la plus permissive : match exact, **préfixe**
        (découpage différent des deux sources, cf. `_PREFIX_MIN`), puis similarité
        >= 0.82. Renvoie (time, index) ou None.
        La contrainte « en avant » impose la monotonie.

        `pending` = lignes de la section PRÉCÉDENTE pas encore passées, au même début :
        autant d'occurrences à ignorer. Parmi des lignes IDENTIQUES, celle qui a sa
        propre ligne dans le LRC n'en consomme aucune : comptée, elle envoyait le
        couplet de « La Danse de la Joie » (Josman) sur le refrain final.
        Borné au dernier candidat : un décompte trop grand ne fait jamais échouer.
        """
        nt = _norm2(text)
        if len(nt) < 3:
            return None
        passes = (
            lambda other: other == nt,
            lambda other: _is_prefix_match(nt, other),
            lambda other: SequenceMatcher(None, nt, other).ratio() >= _SIMILAIRE,
        )
        meme_debut = [p for p in pending if p == nt or _is_prefix_match(nt, p)]
        ailleurs = {norm_lrc[i][0] for i in range(start_idx, stop_idx)} - {nt}
        for rang_passe, matches in enumerate(passes):
            hits = [i for i in range(start_idx, stop_idx) if matches(norm_lrc[i][0])]
            if hits:
                skip = sum(1 for p in meme_debut if rang_passe or p not in ailleurs)
                i = hits[min(skip, len(hits) - 1)]
                return norm_lrc[i][1], i
        return None

    lines = structured.splitlines()

    # Sections = (index en-tête, premières lignes de contenu)
    sections = []
    cur = None
    for idx, ln in enumerate(lines):
        if _is_header(ln):
            cur = {"idx": idx, "lines": []}
            sections.append(cur)
        elif cur is not None and ln.strip():
            cur["lines"].append(ln.strip())

    if not sections:
        return []

    # Rang de la 1ʳᵉ ligne de chaque section parmi toutes les lignes de paroles.
    rangs, contenu = [], []
    for sec in sections:
        rangs.append(len(contenu))
        contenu.extend(_norm2(line) for line in sec["lines"])
    reperes = _reperes(contenu, [txt for txt, _ in norm_lrc])
    repere_de = dict(reperes)

    # Start de chaque section = timestamp de sa 1ʳᵉ ligne alignable (parmi les 3 premières).
    starts: list[float | None] = []
    indexes: list[int | None] = []
    cursor = 0
    # Lignes de la section précédente NON encore consommées : si la section
    # courante s'ouvre sur l'une d'elles, la 1ʳᵉ occurrence rencontrée appartient
    # à la précédente, pas à celle-ci. « On peut t'éteindre… » clôt l'[Intro] ET
    # ouvre le [Couplet unique] de « 3ein / Risotto Gambas » — sans ce décompte
    # le couplet démarrait 7 s trop tôt, sur la ligne de l'intro.
    pending: list[tuple[int, str]] = []
    for sec, rang in zip(sections, rangs, strict=True):
        found, matched_pos = None, 0
        # Dernière ligne sûre avant la section : on repart après elle, et les lignes de
        # la section précédente qui la précèdent sont déjà passées.
        g_avant, l_avant = next((r for r in reversed(reperes) if r[0] < rang), (-1, -1))
        debut = max(cursor, l_avant + 1)
        reste = [p for g, p in pending if g > g_avant]
        for pos, line in enumerate(sec["lines"][:3]):
            g = rang + pos
            fin = next((lu + (gu == g) for gu, lu in reperes if gu >= g), n_lrc)
            found = find_from(line, debut, fin, reste)
            if found is not None:
                matched_pos = pos
                break
        if found is None and sec["lines"] and rang - 1 in repere_de:
            # Section introuvable (vocalises écrites autrement), mais la ligne qui la
            # précède est sûre : elle commence à la suivante, si celle-ci est libre.
            suivante = repere_de[rang - 1] + 1
            fin = next((lu for gu, lu in reperes if gu >= rang), n_lrc)
            if cursor <= suivante < fin:
                found = norm_lrc[suivante][1], suivante
        if found is None:
            # Ses trois premières lignes manquent, une plus lointaine est sûre.
            sienne = next((lu for gu, lu in reperes if rang <= gu < rang + len(sec["lines"])), None)
            if sienne is not None and sienne >= cursor:
                found = norm_lrc[sienne][1], sienne
        if found is not None:
            starts.append(found[0])
            indexes.append(found[1])
            cursor = found[1] + 1  # la section suivante repart après ce point
            pending = [
                (rang + i, _norm2(line)) for i, line in enumerate(sec["lines"]) if i > matched_pos
            ]
        else:
            starts.append(None)  # non alignée : on ne recule pas le curseur
            indexes.append(None)

    last_t = lrc_lines[-1][0]
    out: list[LyricSection] = []
    for i, sec in enumerate(sections):
        st = starts[i]
        # Fin = start de la 1ʳᵉ section alignée suivante, sinon dernier timestamp.
        nxt = next((j for j in range(i + 1, len(sections)) if starts[j] is not None), None)
        en = None if st is None else (starts[nxt] if nxt is not None else last_t)
        out.append(
            LyricSection(
                label=lines[sec["idx"]].strip().strip("[]").strip(),
                header_index=sec["idx"],
                start=st,
                end=en,
                content_lines=len(sec["lines"]),
                sung_end=_sung_end(norm_lrc, indexes[i], indexes[nxt] if nxt is not None else None),
            )
        )
    return out


def _sung_end(norm_lrc, idx: int | None, next_idx: int | None) -> float | None:
    """Timestamp de la DERNIÈRE ligne chantée d'une section.

    `end` est la borne d'affichage (début de la section suivante) ; entre les
    deux il peut y avoir une longue plage instrumentale (solo, interlude non
    chanté). `sung_end` donne le vrai bout du chant : la dernière ligne LRC
    située avant le début de la section suivante.
    """
    if idx is None:
        return None
    last = (len(norm_lrc) - 1) if next_idx is None else (next_idx - 1)
    return norm_lrc[max(idx, min(last, len(norm_lrc) - 1))][1]


def annotate_sections(structured: str, lrc: str) -> str:
    """
    Retourne les paroles structurées avec, sur chaque en-tête `[...]`, l'intervalle
    de temps inséré DANS les crochets (pour rester décoré par l'affichage) :
        [Couplet 1 : Isha]  →  [Couplet 1 : Isha ⏱ 0:12 → 0:45]
    Si pas de LRC ou aucun alignement, retourne `structured` inchangé.

    Habillage texte de `extract_sections` (qui porte toute la logique temporelle).
    """
    sections = extract_sections(structured, lrc)
    if not sections:
        return structured

    lines = structured.splitlines()
    annotated = list(lines)
    any_annotated = False
    for sec in sections:
        if sec.start is None:
            continue
        h = lines[sec.header_index].strip()
        if h.endswith("]"):
            annotated[sec.header_index] = (
                f"{h[:-1].rstrip()}  ⏱ {_fmt(sec.start)} → {_fmt(sec.end)}]"
            )
            any_annotated = True

    return "\n".join(annotated) if any_annotated else structured


# ── Cross-check des sources (LRCLIB vs YTM) ─────────────────────────────────────


def lrc_last_timestamp(lrc: str) -> float | None:
    """Timestamp (secondes) de la dernière ligne synchronisée, ou None."""
    lines = parse_lrc(lrc)
    return lines[-1][0] if lines else None


def sync_error(lrc: str, duration: float | None) -> float | None:
    """
    Erreur d'une synchro vis-à-vis de la durée réelle (pour départager deux sources).
    Plus petit = meilleur. Le **dépassement** (dernier timestamp au-delà de la durée)
    est plus pénalisant qu'un **déficit** (outro instrumental → normal). None si on ne
    peut pas juger (pas de durée ou LRC vide).
    """
    last = lrc_last_timestamp(lrc)
    if last is None or not duration:
        return None
    over = max(0.0, last - float(duration))
    under = max(0.0, float(duration) - last)
    return over * 2.0 + under


def _line_offsets(lrc_a: str, lrc_b: str) -> list[float]:
    """Décalages temporels (a - b) des lignes communes, UNIQUES dans chaque LRC. Un refrain
    chanté trois fois se comparait à sa première occurrence : 11 272 paires concordantes
    sur 14 516 passaient pour divergentes (2026-12-26)."""

    def uniques(lrc: str) -> dict[str, float]:
        lignes = [(t, _norm2(x)) for t, x in parse_lrc(lrc)]
        compte = Counter(x for _, x in lignes)
        return {x: t for t, x in lignes if x and compte[x] == 1}

    a, b = uniques(lrc_a), uniques(lrc_b)
    return [a[x] - b[x] for x in a.keys() & b.keys()]


#: Deux LRC à moins de ça l'un de l'autre, ligne à ligne, ont le même minutage.
MEME_MINUTAGE_S = 2.0
#: Part des lignes communes qui doivent tomber ensemble.
PART_ENSEMBLE = 0.8
#: L'audio d'un LRC à moins de ça de la durée de la fiche est le sien.
MEME_AUDIO_S = 3
#: Deux lignes au même instant, à l'arrondi du centième près, et la part qu'il en faut pour
#: que ce soit le même LRC.
MEME_LIGNE_S = 0.02
PART_IDENTIQUE = 0.95
#: D'où viennent les LRC de Deezer : 64 sur 64 identiques à ceux que YouTube Music tient de
#: LyricFind, 0 sur 36 à ceux qu'il tient de Musixmatch (2026-12-26).
FOURNISSEUR_DE_DEEZER = "lyricfind"
#: Lignes communes qu'il faut pour comparer deux minutages.
LIGNES_COMMUNES_MIN = 3


def decalage(lrc_a: str | None, lrc_b: str | None) -> tuple[float, float] | None:
    """PUR. (décalage médian de `a` sur `b` en secondes, part des lignes communes qui
    tombent ensemble) ; None s'il y a trop peu de lignes communes."""
    offs = sorted(_line_offsets(lrc_a or "", lrc_b or ""))
    if len(offs) < LIGNES_COMMUNES_MIN:
        return None
    ensemble = sum(abs(o) <= MEME_MINUTAGE_S for o in offs)
    return offs[len(offs) // 2], ensemble / len(offs)


def meme_minutage(lrc_a: str | None, lrc_b: str | None) -> bool | None:
    """PUR. Les deux LRC tombent ensemble, quelques lignes à part (un écho noté ailleurs) ;
    None si on ne peut pas le dire."""
    ecart = decalage(lrc_a, lrc_b)
    return None if ecart is None else ecart[1] >= PART_ENSEMBLE


def meme_lrc(lrc_a: str | None, lrc_b: str | None) -> bool:
    """PUR. Le MÊME LRC, au centième : l'un copie l'autre, ou les deux le même fournisseur.
    Leur accord ne confirme rien (1 658 LRC de LRCLIB sont celui de YouTube Music, sur
    12 489 au fournisseur connu)."""
    offs = _line_offsets(lrc_a or "", lrc_b or "")
    if len(offs) < LIGNES_COMMUNES_MIN:
        return False
    return sum(abs(o) <= MEME_LIGNE_S for o in offs) / len(offs) >= PART_IDENTIQUE


def _selon_l_audio(candidats, duration, audios) -> dict | None:
    """PUR. Celui dont l'audio a la durée du morceau, quand l'autre ne l'a pas."""
    if not duration or not audios:
        return None
    ecarts = [
        abs(audios[source] - float(duration)) if audios.get(source) else None
        for _, source, _ in candidats
    ]
    if None in ecarts or (ecarts[0] <= MEME_AUDIO_S) == (ecarts[1] <= MEME_AUDIO_S):
        return None
    libelle, _, lrc = candidats[0 if ecarts[0] <= MEME_AUDIO_S else 1]
    note = "divergent → l'audio de l'autre n'a pas la durée du morceau"
    return {"lrc": lrc, "source": libelle, "confidence": 1, "note": note}


def _arbitrer(
    lrclib_lrc, ytm_lrc, duration, deezer_lrc, audios, fournisseurs
) -> tuple[dict | None, bool]:
    """PUR. `(verdict, tranché)` de deux LRC qui se contredisent (« Mon p'tit loup » de
    Chilla, 9 s d'écart ; décisions utilisateur 2026-12-26).

    Deezer, lu par l'ID du morceau, confirme le minutage de l'un, ou les dément tous deux et
    donne le sien. Mais Deezer sert le LRC de LyricFind : celui de YouTube Music, quand il en
    vient aussi, n'est pas confirmé par lui, c'est le même. L'audio de chacun tranche alors
    s'il le peut ; sinon ce LRC-là s'affiche (l'ID désigne l'enregistrement, LRCLIB se
    cherche), à confiance 1 et NON tranché."""
    candidats = (("LRCLIB", "lrclib", lrclib_lrc), ("YouTube Music", "ytmusic", ytm_lrc))
    echo = None
    if deezer_lrc:
        accords = [meme_minutage(lrc, deezer_lrc) for _, _, lrc in candidats]
        for (libelle, source, lrc), accord in zip(candidats, accords, strict=True):
            if not accord:
                continue
            meme_voix = (fournisseurs or {}).get(source) == FOURNISSEUR_DE_DEEZER
            if meme_voix or meme_lrc(lrc, deezer_lrc):
                note = "divergent → le même LRC chez Deezer, par l'ID"
                echo = {"lrc": lrc, "source": libelle, "confidence": 1, "note": note}
                break
            note = "divergent → Deezer confirme"
            return {"lrc": lrc, "source": libelle, "confidence": 2, "note": note}, True
        if accords == [False, False]:
            note = "divergent → Deezer dément les deux"
            return {"lrc": deezer_lrc, "source": "Deezer", "confidence": 1, "note": note}, True
    selon_l_audio = _selon_l_audio(candidats, duration, audios)
    if selon_l_audio:
        return selon_l_audio, True
    return echo, False


def minutage_contredit(
    lrclib_lrc, ytm_lrc, duration, deezer_lrc=None, audios=None, fournisseurs=None
) -> bool:
    """PUR. Les deux LRC se contredisent et rien ne dit lequel est décalé."""
    if meme_minutage(lrclib_lrc, ytm_lrc) is not False:
        return False
    return not _arbitrer(lrclib_lrc, ytm_lrc, duration, deezer_lrc, audios, fournisseurs)[1]


def compare_synced(
    lrclib_lrc: str | None,
    ytm_lrc: str | None,
    duration: float | None = None,
    *,
    deezer_lrc: str | None = None,
    audios: dict[str, float] | None = None,
    fournisseurs: dict[str, str | None] | None = None,
) -> dict | None:
    """
    Croise LRCLIB (source 1) et YTM (source 2) et choisit le LRC à conserver.

    Renvoie `{'lrc', 'source', 'confidence', 'note'}` ou None si aucune synchro :
    - **2 sources concordantes** (même timeline) → `confidence=2`, on garde LRCLIB ;
      le même LRC au centième n'est qu'UNE source (`meme_lrc`) → `confidence=1` ;
    - **divergence** → un minutage contredit se tranche par Deezer, puis par l'audio de
      chaque LRC (`_arbitrer`), à défaut par la durée réelle (`sync_error`),
      `confidence=1` ;
    - **une seule source** → `confidence=1`.

    `confidence` suit la sémantique du BPM (nb de sources concordantes) : 2 = croisé/validé,
    1 = source unique ou retenue après divergence (candidate à vérification manuelle).
    """
    has_l = bool(lrclib_lrc and parse_lrc(lrclib_lrc))
    has_y = bool(ytm_lrc and parse_lrc(ytm_lrc))
    if not has_l and not has_y:
        return None
    if has_l and not has_y:
        return {
            "lrc": lrclib_lrc,
            "source": "LRCLIB",
            "confidence": 1,
            "note": "source unique (LRCLIB)",
        }
    if has_y and not has_l:
        return {
            "lrc": ytm_lrc,
            "source": "YouTube Music",
            "confidence": 1,
            "note": "source unique (YTM)",
        }

    # Les deux présentes : concordance = décalage global faible + dispersion faible.
    accord = meme_minutage(lrclib_lrc, ytm_lrc)
    if accord:
        copie = meme_lrc(lrclib_lrc, ytm_lrc)
        return {
            "lrc": lrclib_lrc,
            "source": "LRCLIB",
            "confidence": 1 if copie else 2,
            "note": "le même LRC que YTM" if copie else "concordant avec YTM",
        }
    if accord is False:
        verdict, _ = _arbitrer(lrclib_lrc, ytm_lrc, duration, deezer_lrc, audios, fournisseurs)
        if verdict:
            return verdict

    # Divergence → départage par la durée réelle.
    el = sync_error(lrclib_lrc, duration)
    ey = sync_error(ytm_lrc, duration)
    if el is not None and ey is not None and el != ey:
        if ey < el:
            return {
                "lrc": ytm_lrc,
                "source": "YouTube Music",
                "confidence": 1,
                "note": "divergent → durée favorise YTM",
            }
        return {
            "lrc": lrclib_lrc,
            "source": "LRCLIB",
            "confidence": 1,
            "note": "divergent → durée favorise LRCLIB",
        }

    # Durée indisponible ou ex-æquo → priorité à la source 1 (LRCLIB).
    return {
        "lrc": lrclib_lrc,
        "source": "LRCLIB",
        "confidence": 1,
        "note": "divergent, durée indispo → LRCLIB (source 1)",
    }
