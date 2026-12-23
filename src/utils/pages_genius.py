"""Ce que les pages Genius disent d'elles-mêmes (étape 2 du plan streams, 2026-09-24).

Trois règles PURES, sans réseau ni base :

  · `page_non_morceau` — Genius publie sous l'artiste des pages qui ne sont pas
    des morceaux : TRADUCTIONS (« New Slaves (Azərbaycanca Tərcümə) », ID Genius
    propre, lien YouTube de l'original recopié) et LIVRETS (« A7 [Livret] », qui
    portait l'ID Spotify d'« A7 » et ses 71 M de streams), et depuis le
    2026-09-26 les pages NON MUSICALES (interviews, discours, tweets, dates de
    tournée — `_NON_MUSIQUE`). Écartées à l'import.
  · `role_de_version` — une relation `cover_of` / `remix_of` vers un morceau de
    l'artiste lui-même, sur une page où il n'est PAS principal, fait de la fiche
    une version d'un TIERS : rôle secondaire « Cover » / « Remix » (calque du
    « tiers » Kworb). Genius le disait déjà (Justice Der « Astrothunder » →
    `cover_of` Travis Scott), la fiche restait en « Writer ».
  · `titre_affiche` — le titre MONTRÉ (tableau, fiche), jamais le titre stocké,
    qui est la clé de rapprochement Genius / Kworb / YTM / certifs.
"""

from __future__ import annotations

import re

from src.utils.title_matching import names_match_as_words, normalize_title
from src.utils.version_descriptors import est_un_remix

#: « (Azərbaycanca Tərcümə) », « (Türkçe Çeviri) », « (Deutsche Übersetzung) »,
#: « (Traduction Française) », « (English Translation) »… Genius nomme ses pages
#: de traduction « <titre> (<langue> <mot>) » dans la langue d'arrivée.
_TRADUCTION = re.compile(
    r"\((?:[^()]*\s)?(?:Translation|Traduction|Tərcümə|Çeviri|Übersetzung|Tradução|"
    r"Traducción|Traduzione|Tłumaczenie|Vertaling|Перевод|Переклад|翻訳|번역|ترجمة)\)\s*$",
    re.IGNORECASE,
)
#: La même mention SANS parenthèses ou la langue derrière : « Ms. Jackson Türkçe
#: Çeviri », « Civilisè (Traduzione Italiana) » (2026-12-20). La langue est exigée,
#: en fin de titre : « Traduction » seul peut être un morceau. « (Translated Into
#: Spanish) » aussi (2026-12-21) ; une « (Spanish Version) » est chantée.
_TRADUCTION_NOMMEE = re.compile(
    r"(?:\btürkçe çeviri(?:si)?|\bazərbaycanca tərcümə(?:si)?|\bdeutsche übersetzung"
    r"|\btraduzione (?:italiana|in italiano)|\btraducción (?:al español|española)"
    r"|\btradução (?:em português|portuguesa)|\btłumaczenie polskie|\bpolskie tłumaczenie"
    r"|\bnederlandse vertaling|\bрусский перевод|\bперевод на русский"
    r"|\btranslated (?:in)?to (?:english|french|spanish|german|italian|portuguese|russian"
    r"|turkish|hindi|arabic|polish|dutch|japanese|korean|chinese))[)\]]?\s*$",
    re.IGNORECASE,
)
#: Pages éditoriales rattachées à un album : « A7 [Livret] », « … [Tracklist] ».
_LIVRET = re.compile(
    r"\[(?:Livret|Booklet|Liner Notes|Tracklist(?: \+ Album Art)?|Credits)\]\s*$",
    re.IGNORECASE,
)

#: Pages NON MUSICALES : interviews, discours, rants, tweets, dates de tournée,
#: setlists, tracklists d'émission, magazines, scripts… Décision utilisateur
#: 2026-09-26 : « je ne veux pas garder d'itw en base, on pourrait les
#: confondre ». Aucun oracle côté Genius — le tag « Non-Music » couvre aussi
#: les vrais skits d'album (*Wake Up Mr. West*), l'API n'expose rien —, d'où
#: des motifs FORTS, mesurés sur la base : 100 titres, 2 seuls faux positifs,
#: deux skits d'album intitulés « Interview » tout court, que la règle laisse
#: passer. Les 136 pages déjà en base ont été supprimées (historique).
_NON_MUSIQUE = re.compile(
    r"^(?!interview\s*$).*\binterview\b"
    r"|\bspeech\b|\brant\b|\bsetlist\b|tour dates|\btracklist\b"
    r"|\blecture\b(?! al[ée]atoire)|\bstatement\b|\bcommercial\b|\bmagazine\b"
    r"|cover shoot|\(script\)|studio notepad|artist archive|videography"
    r"|twitter (?:note|poetry|rant)|\bmonologue\b|campaign (?:ad|rally)|\btedx\b"
    r"|liste des [ée]pisodes|^tatouages|thank you letter|acceptance"
    r"|excerpts?\)?$|phone conversation|takes over|\bq&a\b|album art$|\bad$"
    r"|appearance\]|response to|^kanye speaks|\[\w+ \d{1,2}, \d{4}\]$",
    re.IGNORECASE,
)

#: Faux « albums » Genius qui ne rangent que du non musical : une page n'y a
#: pas de titre reconnaissable (« On Politics » dans *Kanye West's Visionary
#: Streams of Consciousness*), c'est le disque qui la trahit. Mesuré sur 137
#: pages non musicales et 5 773 vrais morceaux : « titre OU album » les attrape
#: TOUTES sans perdre un morceau, contre 99 au titre seul. Motifs tirés de ces
#: données, gardés étroits (« Artist Archives », pas « Archives » : un vrai
#: album peut s'appeler *Les Archives*). Le tag Genius « Non-Music » n'ajoute
#: rien : c'est l'URL `-annotated`, qui couvre aussi les vrais skits.
_ALBUM_NON_MUSIQUE = re.compile(
    r"\binterviews?\b|\bmagazine\b|\btracklists\b|artist archives|\bscripts\b"
    r"|streams of consciousness",
    re.IGNORECASE,
)

_ROLES = {"cover_of": "Cover", "remix_of": "Remix"}


def titre_de_traduction(titre: str | None) -> bool:
    """PUR. Le titre finit par une mention de traduction qui nomme sa langue,
    dans la langue d'arrivée. Lu à l'import et par le détecteur des pages déjà
    en base (`revue.est_page_de_traduction`)."""
    return bool(_TRADUCTION_NOMMEE.search(titre or ""))


def _cle_de_piste(titre: str | None) -> str:
    return normalize_title(titre or "").replace(" ", "")


def pistes_du_catalogue(tracks) -> frozenset[str]:
    """PUR. Les titres des fiches qu'une plateforme distribue (ID Deezer ou
    Spotify) : ce sont des morceaux, quoi qu'en dise leur titre."""
    cles = {_cle_de_piste(t.title) for t in tracks or () if t.deezer_id or t.spotify_id}
    return frozenset(cles - {""})


def page_non_morceau(
    titre: str | None, album: str | None = None, catalogue: frozenset[str] = frozenset()
) -> str | None:
    """« traduction » / « livret » / « non-musique » si la page Genius n'est
    pas un morceau. `album` (le disque Genius, s'il est connu) ne sert qu'à la
    non-musique — il n'est connu qu'après la fiche détail.

    `catalogue` (`pistes_du_catalogue` de l'artiste) : un titre que Deezer ou
    Spotify distribue n'est jamais « non-musique ». « Freedom Of Speech » (J. Cole)
    et « Monologue » (JeanJass) restaient sans page Genius, « Campaign Speech »
    d'Eminem était écartée à chaque import (C7 de la revue du 2026-12-22)."""
    titre = titre or ""
    if _TRADUCTION.search(titre) or titre_de_traduction(titre):
        return "traduction"
    if _LIVRET.search(titre):
        return "livret"
    if _NON_MUSIQUE.search(titre.strip()) or _ALBUM_NON_MUSIQUE.search(album or ""):
        return None if _cle_de_piste(titre) in catalogue else "non-musique"
    return None


def role_de_version(relationships, artiste: str, role_actuel: str | None) -> str | None:
    """« Cover » / « Remix » quand la fiche est la version d'un TIERS d'un morceau
    de `artiste`. Seulement si l'artiste n'y CHANTE pas (`role_actuel` = son rôle
    secondaire : Writer, Producer…) — en feat sur le remix de son propre titre
    (Booba « Friday (Remix) ») ou dans un duo (Kanye chez ¥$), c'est encore lui
    qu'on entend, pas la version d'un tiers. Mesuré 2026-09-24 : sans cette
    restriction, 244 fiches ; avec, les vraies covers/remix de tiers."""
    if not role_actuel or not artiste:
        return None
    for rel in relationships or []:
        role = _ROLES.get(rel.get("type"))
        if role and rel.get("artist") and names_match_as_words(rel["artist"], artiste):
            return role
    return None


def _dit_deja(titre: str, role: str) -> bool:
    if role == "Remix":
        return est_un_remix(titre)
    return re.search(r"\bcover\b|\breprise\b", titre, re.IGNORECASE) is not None


def titre_affiche(titre: str, secondary_role: str | None, annee: str | None = None) -> str:
    """Titre montré : « (Cover) » / « (Remix) » ajouté quand le rôle secondaire
    l'indique et que le titre ne le dit pas déjà ; « · 2016 » quand `annee` est
    fourni (l'appelant ne le passe qu'aux homonymes VISIBLES)."""
    affiche = titre or ""
    if secondary_role in ("Cover", "Remix") and not _dit_deja(affiche, secondary_role):
        affiche = f"{affiche} ({secondary_role})"
    if annee:
        affiche = f"{affiche} · {annee}"
    return affiche
