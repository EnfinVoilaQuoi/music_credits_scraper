"""Les corrections du panneau rejugées par les règles d'aujourd'hui (L4 de la revue du
2026-12-25)."""

from __future__ import annotations

import collections
import json

from src.services.familles_audit.modele import DECISION, Cas
from src.utils.seuils_durees import MEME_FICHIER_S

#: Les gestes qui rangent une piste Deezer sur une fiche ou en édition : une fois rangée,
#: la piste est « connue » et ne ressort plus, même quand la règle s'est améliorée ou que
#: sa vraie fiche est née depuis.
_ACTIONS_REJUGEES = (
    "regle:deezer_edition",
    "regle:deezer_rattacher_edition",
    "regle:deezer_rattacher_fiche",
    "regle:deezer_rattacher_version",
    "regle:deezer_rattacher_prise",
)


def _ecart_de(annulation: str | None) -> tuple[dict | None, int | None]:
    try:
        a = json.loads(annulation or "{}")
    except ValueError:
        return None, None
    return a.get("ecart") or (a.get("preuves") or {}).get("ecart"), a.get("track_id")


def _porte_encore(c, track_id: int, piste: int) -> bool:
    return (
        c.execute(
            "SELECT 1 FROM track_editions WHERE track_id = ? AND deezer_id = ? "
            "UNION SELECT 1 FROM tracks WHERE id = ? AND deezer_id = ?",
            (track_id, piste, track_id, piste),
        ).fetchone()
        is not None
    )


def _rien_ne_dement(fiche, cible, piste: dict) -> bool:
    """PUR. La fiche en place a la durée de la piste, l'autre n'en a aucune (La Fouine
    « Aller retour (Intro) », 58 s) : rien ne montre que l'autre serait la bonne."""
    return (
        not cible.duration
        and bool(fiche.duration)
        and abs(fiche.duration - (piste.get("duration") or 0)) <= MEME_FICHIER_S
    )


def corrections_dementies(dm, c) -> list[Cas]:
    """Une piste Deezer rangée par une règle, que la règle d'aujourd'hui donnerait à une
    AUTRE fiche (Kery James « Égotripes (Intro) », en édition d'« Égotripes »). Rejeu du
    brut, sans réseau. Base entière (~30 s)."""
    from src.persistence import brut
    from src.services.panneau.modele import Cas as CasDuPanneau
    from src.services.panneau.modele import contexte
    from src.services.panneau.regles.deezer import arbitrage_deezer

    par_artiste = collections.defaultdict(list)
    for r in c.execute(
        "SELECT artist_id, detecteur, morceau, annulation FROM revue_corrections "
        f"WHERE retablie_at IS NULL AND action IN ({','.join('?' * len(_ACTIONS_REJUGEES))}) "
        "ORDER BY id",
        _ACTIONS_REJUGEES,
    ):
        ecart, tid = _ecart_de(r["annulation"])
        # Déjà défaite, ou reprise à la main : rien à rejuger.
        if ecart and tid and _porte_encore(c, tid, ecart["piste"]["id"]):
            par_artiste[r["artist_id"]].append((r["detecteur"], r["morceau"], ecart, tid))
    cas = []
    for artiste in dm.artistes_de_la_base():
        if artiste.id not in par_artiste:
            continue
        artiste.tracks = dm.discographie_reunie(artiste)
        for t in artiste.tracks:
            t.durees_editions = ()  # sinon la correction se confirme elle-même
        ctx, par_id = contexte(artiste.tracks), {t.id: t for t in artiste.tracks}
        profils = {int(artiste.deezer_id)} if artiste.deezer_id else set()
        with brut.rejeu():
            for detecteur, morceau, ecart, tid in par_artiste[artiste.id]:
                if tid not in par_id:
                    continue
                piste = ecart["piste"]
                du_panneau = CasDuPanneau(
                    detecteur, None, morceau, "", 0, {"ecart": ecart, "piste_deezer": piste["id"]}
                )
                arbitrage = arbitrage_deezer(du_panneau, None, ctx, {}, profils)
                cible = par_id.get(arbitrage.cible_id) if arbitrage else None
                if cible is None or cible.id == tid or _rien_ne_dement(par_id[tid], cible, piste):
                    continue
                cas.append(
                    Cas(
                        "correction_dementie",
                        artiste.name,
                        [tid, cible.id],
                        f"piste Deezer {piste['id']} « {piste['title']} » ({piste['duration']} s) "
                        f"rangée sur #{tid} « {par_id[tid].title} » ({par_id[tid].duration} s) ; "
                        f"la règle d'aujourd'hui dit #{cible.id} « {cible.title} » "
                        f"({cible.duration} s)",
                        DECISION,
                    )
                )
    return cas
