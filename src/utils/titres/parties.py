"""Le numéro de PARTIE d'un titre (« Pt. 1 », « Chapitre II ») : deux parties, deux
morceaux."""

from __future__ import annotations

import re
from functools import lru_cache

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
