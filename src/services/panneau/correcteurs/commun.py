"""Ce que partagent les correcteurs : l'origine de règle, les verdicts « ✓ Normal »
et « indécidable », le contexte d'action.
"""

from __future__ import annotations

from src.services.panneau.modele import Cas

#: Préfixe de la note d'un « ✓ Normal » posé par une règle (et de l'origine
#: d'un refus) — un humain n'en pose jamais.
PREFIXE_REGLE = "regle:"


def _rendus_a_l_humain(dm, artist_id: int) -> set[tuple[str, str]]:
    """Les cas dont une correction PAR RÈGLE a été défaite (« ↩ Rétablir ») :
    l'humain a dit non, la règle ne les reprend plus."""
    return {
        (c["detecteur"], c["cle"])
        for c in dm.corrections_revue(artist_id, retablies=True)
        if c.get("retablie_at") and str(c.get("action") or "").startswith(PREFIXE_REGLE)
    }


def _marquer_normal(dm, artist_id: int, cas: Cas) -> tuple[str, dict]:
    dm.trancher_cas(
        artist_id,
        cas.detecteur,
        cas.cle,
        morceau=cas.morceau,
        motif=cas.motif,
        note=f"{PREFIXE_REGLE}{cas.detecteur}",
    )
    return (f"« {cas.morceau} » marqué normal par règle — {cas.motif}", {"type": "verdict"})


def _marquer_indecidable(dm, artist_id: int, cas: Cas) -> tuple[str, dict]:
    """Verdict « indécidable » posé par une règle (aucune donnée ne tranche,
    décision utilisateur) : hors du panneau et du critère, compté parmi les
    indécidables ; « ↩ Rétablir » le rend à l'humain (type `verdict`)."""
    from src.utils.revue_repository import VERDICT_INDECIDABLE

    dm.trancher_cas(
        artist_id,
        cas.detecteur,
        cas.cle,
        verdict=VERDICT_INDECIDABLE,
        morceau=cas.morceau,
        motif=cas.motif,
        note=f"{PREFIXE_REGLE}{cas.detecteur}",
    )
    return (f"« {cas.morceau} » indécidable par règle — {cas.motif}", {"type": "verdict"})


def _contexte_action(dm, artiste):
    from src.services import revue_actions
    from src.utils.deezer_identity import lire_piste_http

    tracks = {t.id: t for t in artiste.tracks or []}
    # Sans lecteur, une fiche créée n'a pas les contributeurs de SA piste (la liste
    # d'un album ne les donne pas) : même lecture que la fenêtre « À trancher ».
    return revue_actions.ContexteAction(
        dm, artiste, tracks, renvois={"lire_piste_deezer": lire_piste_http}
    )
