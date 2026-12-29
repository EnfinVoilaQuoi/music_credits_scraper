"""Les graphies d'une même personne décidées À LA MAIN (2026-12-14).

Le juge des graphies (`credit_normalize.cle_de_doublon`) ne garde que les
lettres et les chiffres : il réunit « Lucci » et « Lucci’ (FRA) », jamais
« Shiruken » (clip YouTube) et « Shiruken Music » (page Genius), ni « DKZ
Record » et « Dkz Records ». Fondues fiche par fiche le 2026-12-14 (Analyse de
*Troisième Terme*, Django), elles revenaient au premier morceau qu'une source
relirait. Ce fichier VERSIONNÉ, `data/corrections/graphies.json`, les décide
une fois pour toutes ; le juge le lit, la décision vaut donc partout : à
l'écriture des crédits (`credit_sources.fondre_graphies`), dans l'invariant
d'audit `credit_doublon`, dans le refus d'un crédit, et dans le graphe du
studio (`credit_normalize.cles_fondues`).

Forme du fichier — une entrée par personne :

    {"personnes": [
        {"garder": "Shiruken Music", "autres": ["Shiruken"],
         "roles": null, "sources": null, "artistes": null,
         "decide_le": "2026-12-14", "motif": "…"}
    ]}

- `garder` : la graphie affichée ; une ligne écrite sous une `autres` prend ce
  nom, la graphie de sa source reste dans `credits.graphies` (e71) ;
- `roles` : `null` (tous rôles) ou la liste des valeurs de `CreditRole` où la
  décision vaut ;
- `sources` : `null`, ou les sources dont une ligne écrite sous une `autres` est
  la personne (« Vaz » d'un clip YouTube est Vaz Studio, celui d'une page
  Genius pas forcément ; demande utilisateur 2026-12-14) ;
- `artistes` : `null`, ou les artistes dont les fiches sont visées (nom de
  l'artiste de la fiche, à la clé près) ; sans artiste connu, une entrée ainsi
  limitée ne s'applique pas ;
- deux noms d'une même entrée ont la même clé de doublon (`cle_de_personne`).

Lecture et écriture atomiques (`fichiers_json`) : un fichier illisible n'est
JAMAIS réécrit (`MemoireIllisible`) ; le juge, lui, le tient alors pour vide et
le dit au journal. Lu une fois par processus (`recharger` après une écriture).
Rattrapage de la base : `scripts/appliquer_graphies_personnes.py`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from src.config import DATA_DIR
from src.utils.fichiers_json import MemoireIllisible, ecrire_atomique, lire_memoire

FICHIER = Path(DATA_DIR) / "corrections" / "graphies.json"


class EntreeInvalide(ValueError):
    """Une entrée qui ne décide rien de sûr (nom vide, graphie dans deux entrées)."""


@dataclass(frozen=True)
class Personne:
    """Une décision : `garder` et ses `autres` graphies, pour `roles` (None = tous)."""

    garder: str
    autres: tuple[str, ...]
    roles: frozenset[str] | None = None
    decide_le: str | None = None
    motif: str | None = None
    sources: frozenset[str] | None = None
    artistes: frozenset[str] | None = None

    def vaut_pour(self, role: str | None) -> bool:
        return self.roles is None or (role is not None and role in self.roles)

    def autre_vaut_pour(self, source: str | None, artiste: str | None) -> bool:
        """Une ligne écrite sous une `autres` graphie est-elle la personne ?"""
        if self.sources is not None and source not in self.sources:
            return False
        return self.artistes is None or (
            artiste is not None and _cle_brute(artiste) in {_cle_brute(a) for a in self.artistes}
        )

    def to_dict(self) -> dict:
        return {
            "garder": self.garder,
            "autres": list(self.autres),
            "roles": sorted(self.roles) if self.roles is not None else None,
            "sources": sorted(self.sources) if self.sources is not None else None,
            "artistes": sorted(self.artistes) if self.artistes is not None else None,
            "decide_le": self.decide_le,
            "motif": self.motif,
        }


_cache: tuple[Personne, ...] | None = None
_index: dict[str, list[Personne]] = {}
_chemin_lu: Path | None = None


def _cle_brute(nom: str | None) -> str:
    # La clé SANS le fichier : celle de `cle_de_doublon` avant ses alias.
    from src.utils.credit_normalize import identity_key

    return "".join(ch for ch in identity_key(nom) if ch.isalnum())


def _depuis_dict(d: dict) -> Personne:
    garder = (d.get("garder") or "").strip()
    autres = tuple(a.strip() for a in d.get("autres") or [] if a and a.strip())
    if not _cle_brute(garder) or not autres or any(not _cle_brute(a) for a in autres):
        raise EntreeInvalide(f"entrée sans graphie gardée ou sans autre graphie : {d!r}")
    roles, sources, artistes = d.get("roles"), d.get("sources"), d.get("artistes")
    return Personne(
        garder=garder,
        autres=autres,
        roles=frozenset(roles) if roles else None,
        sources=frozenset(sources) if sources else None,
        artistes=frozenset(artistes) if artistes else None,
        decide_le=d.get("decide_le"),
        motif=d.get("motif"),
    )


def verifier(personnes) -> None:
    """Lève `EntreeInvalide` si une graphie tient dans deux entrées pour un même
    rôle : le juge ne saurait laquelle garder."""
    vues: dict[str, list[Personne]] = {}
    for p in personnes:
        for nom in (p.garder, *p.autres):
            for autre in vues.get(_cle_brute(nom), []):
                if autre is not p and (
                    p.roles is None or autre.roles is None or p.roles & autre.roles
                ):
                    raise EntreeInvalide(f"« {nom} » est dans deux entrées ({autre.garder})")
            vues.setdefault(_cle_brute(nom), []).append(p)


def lire(chemin: Path | None = None) -> tuple[Personne, ...]:
    """Les entrées du fichier ; `()` s'il n'existe pas ; `MemoireIllisible` s'il
    ne se relit pas, `EntreeInvalide` si une entrée ne décide rien de sûr."""
    donnees = lire_memoire(chemin or FICHIER)
    personnes = tuple(_depuis_dict(d) for d in donnees.get("personnes", []))
    verifier(personnes)
    return personnes


def ecrire(personnes, chemin: Path | None = None) -> None:
    """Réécrit le fichier (atomique), entrées triées par graphie gardée. Refuse
    d'écraser un fichier illisible : `lire` lève avant."""
    chemin = chemin or FICHIER
    lire(chemin)  # illisible → MemoireIllisible, rien n'est écrit
    personnes = sorted(personnes, key=lambda p: p.garder.casefold())
    verifier(personnes)
    ecrire_atomique(chemin, {"personnes": [p.to_dict() for p in personnes]}, fin="\n")
    recharger()


def ajouter(
    garder: str,
    autres,
    *,
    roles=None,
    sources=None,
    artistes=None,
    motif: str | None = None,
    decide_le: str | None = None,
    chemin: Path | None = None,
) -> Personne:
    """Ajoute (ou complète) la décision de `garder` et l'écrit."""
    chemin = chemin or FICHIER
    personnes = list(lire(chemin))
    nouvelle = _depuis_dict(
        {
            "garder": garder,
            "autres": list(autres),
            "roles": list(roles) if roles else None,
            "sources": list(sources) if sources else None,
            "artistes": list(artistes) if artistes else None,
            "decide_le": decide_le or date.today().isoformat(),
            "motif": motif,
        }
    )
    personnes = [p for p in personnes if _cle_brute(p.garder) != _cle_brute(garder)] + [nouvelle]
    ecrire(personnes, chemin)
    return nouvelle


def recharger() -> None:
    """Oublie la lecture gardée : la prochaine question relit le fichier."""
    global _cache, _chemin_lu
    _cache = None
    _index.clear()
    _chemin_lu = None


def personnes() -> tuple[Personne, ...]:
    """Les entrées, lues une fois par processus. Un fichier illisible ou invalide
    ne décide rien (journal en ERREUR) : le juge retombe sur ses seules lettres."""
    global _cache, _chemin_lu
    if _cache is None or _chemin_lu != FICHIER:
        try:
            _cache = lire(FICHIER)
        except (MemoireIllisible, EntreeInvalide) as e:
            from src.utils.logger import get_logger

            get_logger(__name__).error(f"Graphies des personnes ignorées : {e}")
            _cache = ()
        _index.clear()
        for p in _cache:
            for n in (p.garder, *p.autres):
                _index.setdefault(_cle_brute(n), []).append(p)
        _chemin_lu = FICHIER
    return _cache


def personne_de(
    nom: str | None,
    role: str | None = None,
    source: str | None = None,
    artiste: str | None = None,
) -> Personne | None:
    """L'entrée dont `nom` est une graphie, pour `role` : la graphie gardée, ou
    une autre écrite par une `source` et chez un `artiste` que l'entrée vise."""
    personnes()
    if not _index:
        return None
    cle = _cle_brute(nom)
    for p in _index.get(cle, ()):
        if not p.vaut_pour(role):
            continue
        if cle == _cle_brute(p.garder) or p.autre_vaut_pour(source, artiste):
            return p
    return None


def cle_de_personne(
    nom: str | None,
    role: str | None = None,
    source: str | None = None,
    artiste: str | None = None,
) -> str:
    """La clé de doublon de `nom` : celle de la graphie gardée si une entrée le
    décide, sinon ses seules lettres et chiffres."""
    p = personne_de(nom, role, source, artiste)
    return _cle_brute(p.garder if p else nom)


def cle_de_refus(nom: str | None, role: str | None = None) -> str:
    """La clé que vise le REFUS de `nom`. Refuser la graphie gardée refuse la
    personne, sous toutes ses graphies. Refuser une AUTRE graphie ne vise qu'elle :
    ce refus dit « ce nom-là est un doublon », il laisse la personne sur la fiche
    (« Shiruken » refusé emportait « Shiruken Music » de « Sobre », 2026-12-29)."""
    p = personne_de(nom, role)
    if p is not None and _cle_brute(nom) != _cle_brute(p.garder):
        return _cle_brute(nom)
    return cle_de_personne(nom, role)


def graphie_gardee(
    nom: str | None,
    role: str | None = None,
    source: str | None = None,
    artiste: str | None = None,
) -> str | None:
    """La graphie à afficher pour `nom`, si une entrée la décide et qu'elle
    diffère ; sinon None."""
    p = personne_de(nom, role, source, artiste)
    if p is None or nom == p.garder:
        return None
    return p.garder
