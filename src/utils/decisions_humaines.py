"""La décision HUMAINE la plus récente de chaque fiche : le ⚖️ du panneau. L'historique
complet d'une fiche et de sa famille est dans `services.historique`."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text

#: Origine d'une décision posée par une règle (`refus.origine`, notes des verdicts).
PREFIXE_REGLE = "regle:"


@dataclass(frozen=True)
class Decision:
    quand: str
    #: refus · acceptation · correction · kworb · verdict · correction auto
    sorte: str
    fiche: str
    quoi: str
    #: Posée à la main (sinon par une règle) : le panneau la signale.
    humaine: bool

    def ligne(self) -> str:
        qui = "à la main" if self.humaine else "règle"
        return f"{self.quand[:10]}  {self.sorte:15} « {self.fiche} » — {self.quoi} ({qui})"


def marques_par_fiche(conn, artist_id: int) -> dict[int, Decision]:
    """`{track_id: décision HUMAINE la plus récente}` des fiches de l'artiste,
    la fiche et ses sœurs — ce que le panneau signale par ⚖️. Une requête par
    table, pas une famille par fiche."""
    fiches = (
        conn.execute(
            text("SELECT id, title, album, genius_id FROM tracks WHERE artist_id = :a"),
            {"a": artist_id},
        )
        .mappings()
        .all()
    )
    from src.utils.corrections_fiches import _cle_fiche

    par_cle: dict[str, set[int]] = {}
    for f in fiches:
        if f["genius_id"]:
            par_cle.setdefault(f"g{f['genius_id']}", set()).add(f["id"])
        par_cle.setdefault(_cle_fiche({"titre": f["title"], "album": f["album"]}), set()).add(
            f["id"]
        )
    sortie: dict[int, Decision] = {}

    def noter(tids, decision):
        for tid in tids:
            if tid not in sortie or decision.quand > sortie[tid].quand:
                sortie[tid] = decision

    for table, sorte in (("refus", "refus"), ("acceptations", "acceptation")):
        origine = ", origine" if table == "refus" else ""
        for r in conn.execute(
            text(
                f"SELECT cle_fiche, titre, nature, valeur, decide_le{origine} "  # noqa: S608
                f"FROM {table}"
            )
        ).mappings():
            if (r.get("origine") or "").startswith(PREFIXE_REGLE) or r["cle_fiche"] not in par_cle:
                continue
            quoi = f"{r['nature']} {str(r['valeur'])[:30]}"
            noter(
                par_cle[r["cle_fiche"]],
                Decision(str(r["decide_le"]), sorte, r["titre"] or "?", quoi, True),
            )
    for r in conn.execute(text("SELECT cle_fiche, action, decide_le FROM corrections")).mappings():
        if r["cle_fiche"] in par_cle:
            noter(
                par_cle[r["cle_fiche"]],
                Decision(str(r["decide_le"]), "correction", "?", r["action"], True),
            )
    ids = {f["id"] for f in fiches}
    for r in conn.execute(
        text("SELECT titre, statut, track_id, decide_le FROM kworb_decisions")
    ).mappings():
        if r["track_id"] in ids:
            quoi = f"Kworb « {r['titre']} » {r['statut']}"
            noter({r["track_id"]}, Decision(str(r["decide_le"]), "kworb", "?", quoi, True))
    return sortie
