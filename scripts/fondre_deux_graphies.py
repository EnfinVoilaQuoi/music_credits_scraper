"""Deux graphies d'une même personne (ou d'un même label), à un rôle, que le juge
des graphies ne fond pas d'office (`credit_normalize.cle_de_doublon` diffère).
Décision HUMAINE, appliquée sur toutes les fiches d'un artiste qui portent les
deux noms à ce rôle :

- la ligne au nom `--fondre` part, et se REFUSE sur la fiche (sinon la source
  qui l'a donnée la reposerait au prochain run : sa clé n'est pas celle de
  `--garder`) ;
- ses sources passent en confirmation de la ligne au nom `--garder`.

Remplace les scripts ponctuels du 2026-12-02 (Drake « Q&A » : Royal / Royall)
et du 2026-12-14 (Django « Sobre » : Shiruken / Shiruken Music). Appliqué le
2026-12-14 à Django, label « Dkz Records » (Topic) dans « DKZ Record » (Genius).

    python scripts/fondre_deux_graphies.py --artiste Django --role Label \\
        --garder "DKZ Record" --fondre "Dkz Records"            # à blanc
    python scripts/fondre_deux_graphies.py … --apply             # backup, puis écrit
"""

import argparse
import sys

from sqlalchemy import text

from src.utils.corrections_fiches import memoriser_credit_refuse
from src.utils.credit_normalize import cle_de_doublon
from src.utils.credit_sources import lire
from src.utils.data_manager import DataManager
from src.utils.database_backup import get_backup_manager


def a_fondre(dm, artiste_id: int, role: str, garder: str, fondre: str) -> list[tuple]:
    """`[(fiche, id de la ligne gardée, sources de la ligne fondue)]`, lecture."""
    with dm.engine.connect() as conn:
        lignes = conn.execute(
            text(
                "SELECT c.id, c.track_id, c.name, c.source, c.confirme_par FROM credits c "
                "JOIN tracks t ON t.id = c.track_id "
                "WHERE t.artist_id = :a AND c.role = :r AND c.name IN (:g, :f) ORDER BY c.id"
            ),
            {"a": artiste_id, "r": role, "g": garder, "f": fondre},
        ).fetchall()
    par_fiche: dict[int, dict[str, list]] = {}
    for ligne in lignes:
        par_fiche.setdefault(ligne.track_id, {}).setdefault(ligne.name, []).append(ligne)
    plan = []
    for tid, noms in sorted(par_fiche.items()):
        if garder in noms and fondre in noms:
            sources = set()
            for x in noms[fondre]:
                sources |= {x.source} | lire(x.confirme_par)
            plan.append((tid, noms[garder][0].id, sources))
    return plan


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--artiste", required=True)
    parser.add_argument("--role", required=True, help="rôle tel qu'en base (Producer, Label…)")
    parser.add_argument("--garder", required=True, help="le nom gardé (celui de Genius)")
    parser.add_argument("--fondre", required=True, help="le nom qui part")
    parser.add_argument("--apply", action="store_true", help="écrit (backup automatique avant)")
    args = parser.parse_args(argv)

    if cle_de_doublon(args.garder) == cle_de_doublon(args.fondre):
        # Même clé : le juge des graphies les fond déjà, et le refus emporterait
        # aussi le nom gardé.
        print("Même clé de doublon : rien à décider, le juge les fond déjà.")
        return 1
    dm = DataManager()
    artiste = dm.get_artist_by_name(args.artiste)
    if artiste is None:
        print(f"Artiste introuvable : {args.artiste!r}")
        return 1
    plan = a_fondre(dm, artiste.id, args.role, args.garder, args.fondre)
    fiches = {t.id: t for t in dm.get_artist_tracks(artiste.id)}
    for tid, _gid, sources in plan:
        print(f"  #{tid} « {fiches[tid].title} » : {args.fondre} ({', '.join(sorted(sources))})")
    print(f"{len(plan)} fiche(s) : « {args.fondre} » → « {args.garder} » ({args.role})")
    if not plan or not args.apply:
        print("(à blanc)" if plan else "Rien à faire.")
        return 0
    print(get_backup_manager().create_backup("before_fondre_deux_graphies"))
    retirees = 0
    for tid, _gid, _sources in plan:
        memoriser_credit_refuse(fiches[tid], args.fondre, args.role)
        retirees += dm.forget_credit(tid, args.fondre, args.role)
    confirmees = dm.ajouter_confirmations_credits({gid: s for _t, gid, s in plan})
    print(f"✅ {retirees} ligne(s) retirée(s), {confirmees} confirmation(s) ajoutée(s)")
    from src.services import heritage_perime

    n = heritage_perime.retirer_heritages_perimes(dm)
    print(f"✅ héritage recalculé : {n} crédit(s) hérité(s) sans source retiré(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
