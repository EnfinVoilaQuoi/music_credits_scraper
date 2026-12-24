"""Ce que partagent les correcteurs : l'origine de règle, les verdicts « ✓ Normal »
et « indécidable », le contexte d'action.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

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


# ── Rétablir ────────────────────────────────────────────────────────────────


@dataclass
class Retablissement:
    """Une correction du journal à défaire (`annulation.retablir`). `track` est
    None pour les gestes `sans_fiche` de `annulation.ANNULATIONS`."""

    dm: object
    artiste: object
    correction: dict
    track: object | None

    @property
    def annulation(self) -> dict:
        return self.correction["annulation"]

    @property
    def photo(self) -> dict | None:
        """Absente des corrections d'avant le 2026-12-23 : le geste se rejoue
        alors à l'envers."""
        return self.annulation.get("photo")


#: Entre la naissance d'une fiche et la ligne de journal de la règle qui la crée
#: (page Spotify lue, lignes des invités écrites). Plus tôt, elle existait déjà.
_DELAI_DE_CREATION = timedelta(minutes=5)


def _fiche_a_supprimer(correction: dict, tracks):
    """La fiche que CETTE correction a créée, ou None si elle n'en a créé aucune.

    Lève quand la fiche retrouvée n'est plus, ou n'a jamais été, la sienne : avant
    le 2026-12-22, l'annulation Deezer ne gardait que l'ID Deezer, et une fiche
    créée puis FUSIONNÉE dans la page Genius lui avait donné cet ID — « Rétablir »
    supprimait la page Genius (126 corrections exposées ; Kid Cudi « Make Her
    Say », 73 crédits). Dans le doute, rien n'est supprimé."""
    from src.utils.corrections_fiches import est_cible_de_fusion

    annulation = correction["annulation"]
    # Les annulations d'avant ne disent ni la page Genius de la fiche créée, ni —
    # pour Deezer — si une fiche a été créée.
    ancienne = "genius_id" not in annulation
    if "creee" in annulation:
        if not annulation["creee"]:
            return None
        fiche = next((t for t in tracks if t.id == annulation["creee"]), None)
    else:
        did = str(annulation.get("deezer_id") or "")
        fiche = next((t for t in tracks if did and str(t.deezer_id or "") == did), None)
    if fiche is None:
        raise LookupError("la fiche créée n'est plus là")
    refus = None
    if ancienne:
        ne_avec_sa_page = "page Genius accrochée" in (correction.get("compte_rendu") or "")
        page_gagnee = bool(fiche.genius_id) and not ne_avec_sa_page
        applique = correction.get("applied_at")
        if not isinstance(applique, datetime):
            applique = datetime.fromisoformat(str(applique)) if applique else None
        if (
            fiche.created_at is None
            or applique is None
            or fiche.created_at < applique - _DELAI_DE_CREATION
        ):
            refus = "elle existait avant la correction"
    else:
        page_gagnee = bool(fiche.genius_id) and fiche.genius_id != annulation["genius_id"]
    if page_gagnee:
        refus = "elle porte une page Genius que la création n'avait pas"
    elif refus is None and est_cible_de_fusion(fiche):
        refus = "une autre fiche y a été fusionnée depuis"
    if refus:
        raise LookupError(f"« {fiche.title} » (#{fiche.id}) n'est pas supprimée : {refus}")
    return fiche
