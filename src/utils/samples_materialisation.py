"""Matérialisation des samples/interpolations dans `relationships` depuis les
faits `track_samples` (flip 2b, 2026-12-31). PUR : aucune base de données.

`relationships` reçoit {les relations HORS samples, inchangées} + {un item par
original échantillonné, UNION des sources (genius, whosampled, manual)}. Les
cover_of / remix_of / version_of / translation_fr restent gérés par la page
(héritage de versions) et ne passent JAMAIS par ici.

Un item matérialisé garde la forme d'une relation Genius (`type`, `title`,
`artist`, `url`, `year`, `track_id`) et porte EN PLUS `element` (l'élément pris,
WhoSampled) et `sources` (les sources qui le donnent). Deux sources qui donnent
le même original le confirment ; un type divergent (sample vs interpolation) est
tranché par priorité de source — le panneau « À trancher » voit le conflit.
"""

from __future__ import annotations

from src.utils.title_matching import normalize_name, normalize_title

#: Types portés par `track_samples` (jamais cover/remix/version).
TYPES_SAMPLE = ("samples", "interpolates")


def rels_en_samples(rels: list | None) -> list[dict]:
    """PUR. Convertit des relations (forme Genius : `title`, `artist`, `url`,
    `year`, `track_id`) en lignes `track_samples`, en ne gardant que les
    samples/interpolations. Partagé par les producteurs (genius_api, rafraîchir,
    record_relationships)."""
    return [
        {
            "type": r.get("type"),
            "sampled_title": r.get("title"),
            "sampled_artist": r.get("artist"),
            "sampled_year": r.get("year"),
            "sampled_url": r.get("url"),
            "sampled_track_id": r.get("track_id"),
        }
        for r in (rels or [])
        if isinstance(r, dict) and r.get("type") in TYPES_SAMPLE
    ]


#: Priorité quand des sources divergent (type, titre, url à garder) : une
#: décision humaine prime, puis Genius (page canonique), puis WhoSampled.
_PRIORITE = {"manual": 3, "genius": 2, "whosampled": 1}


def _rang(ligne: dict) -> int:
    return _PRIORITE.get(ligne.get("source") or "", 0)


def cle_original(ligne: dict) -> tuple:
    """Identité de l'original, inter-sources : la fiche en base si rapprochée,
    sinon le couple (titre, artiste) normalisé. Les adresses diffèrent d'une
    source à l'autre (page Genius vs page /sample/), elles ne dédoublonnent pas.

    Juge UNIQUE du regroupement par original : la matérialisation (union) et le
    détecteur de conflits du panneau le partagent (`un verdict, un seul endroit`)."""
    tid = ligne.get("sampled_track_id")
    if tid:
        return ("track", int(tid))
    return (
        "titre",
        normalize_title(ligne.get("sampled_title") or ""),
        normalize_name(ligne.get("sampled_artist") or ""),
    )


def _premier(lignes: list[dict], champ: str):
    """La première valeur renseignée du champ, les lignes déjà triées par rang."""
    for ligne in lignes:
        valeur = ligne.get(champ)
        if valeur not in (None, ""):
            return valeur
    return None


def _url_preferee(lignes: list[dict]) -> str | None:
    """L'adresse à garder : celle de Genius d'abord (page canonique que l'app
    relie), sinon n'importe laquelle renseignée."""
    for source in ("genius", "manual", "whosampled"):
        for ligne in lignes:
            if ligne.get("source") == source and ligne.get("sampled_url"):
                return ligne["sampled_url"]
    return None


def _fusionner_groupe(lignes: list[dict]) -> dict:
    """Un item de relation à partir des lignes `track_samples` d'un même original."""
    lignes = sorted(lignes, key=_rang, reverse=True)
    item: dict = {
        "type": _premier(lignes, "type"),  # rang le plus fort
        "title": _premier(lignes, "sampled_title"),
        "artist": _premier(lignes, "sampled_artist"),
        "url": _url_preferee(lignes),
    }
    annee = _premier(lignes, "sampled_year")
    if annee:
        item["year"] = annee
    tid = _premier(lignes, "sampled_track_id")
    if tid:
        item["track_id"] = tid
    element = _premier(lignes, "element")
    if element:
        item["element"] = element
    item["sources"] = sorted({ligne["source"] for ligne in lignes if ligne.get("source")})
    return item


def materialiser_relations(relations: list | None, lignes_samples: list[dict]) -> list:
    """PUR. La liste `relationships` à écrire : les relations HORS samples telles
    quelles, suivies des samples/interpolations dérivés de `track_samples`
    (triés, déterministes : les sœurs produisent le même résultat)."""
    autres = [
        r for r in (relations or []) if not (isinstance(r, dict) and r.get("type") in TYPES_SAMPLE)
    ]
    groupes: dict[tuple, list[dict]] = {}
    for ligne in lignes_samples or []:
        if ligne.get("type") in TYPES_SAMPLE:
            groupes.setdefault(cle_original(ligne), []).append(ligne)
    samples = [_fusionner_groupe(g) for g in groupes.values()]
    samples.sort(
        key=lambda r: (r["type"], r.get("url") or "", normalize_title(r.get("title") or ""))
    )
    return autres + samples
