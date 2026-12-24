"""💿 Hors du disque : une édition physique contient la piste."""

from __future__ import annotations

from src.services.panneau.modele import Arbitrage

# ── 💿 Hors du disque : une édition physique la contient (R3, 2026-11-13) ──

#: Validée le 2026-11-13 sur la simulation (8 cas ; la règle « Deezer + Apple »
#: écartée : 6 erreurs sur 19).
REGLES_HORS_DISQUE = frozenset({("hors_du_disque", "normal")})


def parution_discogs_du_brut(release_id) -> dict | None:
    """La parution Discogs `/releases/{id}` gardée au brut (lecture seule), sa
    liste de pistes comprise ; None si jamais lue."""
    import json

    from src.persistence import brut

    for corps in brut.corps_gardes(
        "discogs", f"https://api.discogs.com/releases/{int(release_id)}"
    ):
        try:
            d = json.loads(corps)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("tracklist"):
            return d
    return None


def arbitrage_hors_disque(cas, track, _ctx, lire_discogs=None) -> Arbitrage | None:
    """R3 (décision utilisateur 2026-11-13) : la fiche que Deezer (et Apple)
    sortent du disque où Genius la range, quand l'ÉDITION PHYSIQUE Discogs de
    ce disque — la parution Discogs de la fiche, au même nom de disque — la
    liste : elle y est, ✓ Normal (Dosseh « Tout est neuf » sur *VIDALO$$A*,
    Vald « PTSD » sur *PANDEMONIUM*). Simulé sur la copie du 13/11 : la règle
    « Deezer + Apple l'excluent » aurait eu tort 6 fois sur 19 ; 8 cas tranchés
    ainsi. Sans parution Discogs lue, rien n'est prouvé : l'humain."""
    from src.utils.version_descriptors import meme_disque, meme_titre_de_base, titres_equivalents

    if cas.detecteur != "hors_du_disque" or track is None:
        return None
    # Le témoin Apple, indépendant de Deezer, la contient : par son titre dans la
    # liste iTunes du code-barres (« Swimming Pools (Drank) » sur *good kid…*, où
    # Deezer range l'« Extended Version »), ou par une autre édition du disque
    # (`appartenance_disque`). 2026-12-22.
    apple = str((cas.preuves or {}).get("apple") or "")
    if apple.startswith("apple : dans le disque"):
        return Arbitrage(
            "Apple la range sur ce disque : ✓ Normal",
            "normal",
            apple,
            regle="hors_disque.apple",
        )
    if not track.discogs_id:
        return None
    parution = (cas.preuves or {}).get("parution") or ""
    lire = lire_discogs or parution_discogs_du_brut
    d = lire(track.discogs_id)
    if not d or not meme_disque(d.get("title"), parution):
        return None
    titres = [p.get("title") or "" for p in d.get("tracklist") or [] if isinstance(p, dict)]
    if not any(
        titres_equivalents(t, track.title) or meme_titre_de_base(t, track.title) for t in titres
    ):
        return None
    return Arbitrage(
        "une édition physique du disque la contient : ✓ Normal",
        "normal",
        f"Discogs {track.discogs_id} « {d.get('title')} » liste « {track.title} »",
        regle="hors_disque.edition_physique",
    )
