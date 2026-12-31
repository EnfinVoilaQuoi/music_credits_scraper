"""🎼 Conflits entre les sources de samples (Genius ↔ WhoSampled).

Un sample/interpolation est un FAIT à provenance (`track_samples`) : Genius et
WhoSampled sont des PAIRS. La matérialisation de `relationships` tranche un
désaccord de TYPE (sample vs interpolation) par priorité (Genius > WhoSampled),
mais elle ne le MONTRE pas — ce détecteur le pose au panneau pour que l'humain
confirme. Rien tant qu'une seule source porte l'original : deux sources qui
s'accordent se confirment en silence (`ne-pas-soumettre-les-cas-evidents`).

PUR : lit `ctx.samples` (chargé par `charger_contexte`), rien d'autre.
"""

from __future__ import annotations

from src.utils.samples_materialisation import cle_original

#: Sources mesurées dont un désaccord de type est un vrai conflit à trancher.
_SOURCES = ("genius", "whosampled")


def _par_original(lignes: list[dict]) -> dict:
    groupes: dict = {}
    for ligne in lignes:
        groupes.setdefault(cle_original(ligne), []).append(ligne)
    return groupes


def type_de_sample_divergent(track, ctx):
    """Genius et WhoSampled donnent le MÊME original avec un type DIFFÉRENT
    (l'un « samples », l'autre « interpolates ») : la colonne garde celui de
    Genius (priorité), l'humain confirme ou corrige."""
    conflits = []
    for groupe in _par_original(ctx.samples.get(track.id) or []).values():
        par_source: dict[str, set] = {}
        for ligne in groupe:
            src = ligne.get("source")
            if src in _SOURCES and ligne.get("type"):
                par_source.setdefault(src, set()).add(ligne["type"])
        tg = par_source.get("genius") or set()
        tw = par_source.get("whosampled") or set()
        if tg and tw and tg != tw:
            titre = next(
                (ligne.get("sampled_title") for ligne in groupe if ligne.get("sampled_title")), "?"
            )
            conflits.append((titre, "/".join(sorted(tg)), "/".join(sorted(tw))))
    if not conflits:
        return None
    apercu = ", ".join(f"« {t} » (Genius {g} vs WhoSampled {w})" for t, g, w in conflits[:2])
    return (
        f"{len(conflits)} sample(s) au type en désaccord : {apercu}"
        + ("…" if len(conflits) > 2 else ""),
        {"conflits": conflits},
    )
