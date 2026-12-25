"""Reprend les crédits Genius qu'une personne à deux métiers avait perdus (N6 de la
revue du 2026-12-25 : ~11 250 lignes, 6 027 fiches, dont ℗ 6 173 et © 4 111).

    python scripts/reprendre_credits_genius.py                 # à blanc (défaut)
    python scripts/reprendre_credits_genius.py --apply         # backup + écriture
    python scripts/reprendre_credits_genius.py --base copie.db # sur une autre base

La déduplication ignorait le libellé des « Other » : « Phonographic Copyright ℗ : X » et
« Copyright © : X », alors sans rôle à eux, n'en faisaient qu'un, et une page lue n'est
plus relue. Aucun réseau : la dernière réponse `songs/<id>` gardée au brut. Ne s'ajoute
qu'un crédit dont la PERSONNE est déjà sur la fiche par Genius (un crédit retiré à la
main reste retiré), sous `genius_api` : le prochain scrape de la page le remplace. Ceux
que la page portait et que la déduplication avait perdus (`perdus_a_la_lecture`)
reçoivent leur vraie source, `genius`.
"""

import argparse
import collections
import dataclasses
import json
import sys
from pathlib import Path

from sqlalchemy import text

PREFIXE = "https://api.genius.com/songs/"

#: Les rôles que la table d'avant le 2026-12-23 (C9) rangeait « Other » : c'est entre eux
#: que la déduplication en perdait.
SANS_ROLE_AVANT = frozenset(
    {
        "Ad-Libs",
        "Additional Mastering",
        "Additional Mixing",
        "Additional Recording",
        "Copyright ©",
        "Drum Programmer",
        "Instrumentation",
        "Interpolation",
        "Layout",
        "Manufacturer",
        "Mastered At",
        "Mixed At",
        "Organ",
        "Other",
        "Phonographic Copyright ℗",
        "Preparer",
        "Recorded At",
        "Studio Personnel",
        "Translator",
        "Viola",
    }
)


def perdus_a_la_lecture(credits) -> list:
    """PUR. Les crédits `genius_api` d'une fiche que la PAGE portait : la même personne y a
    un autre crédit alors sans rôle, celui que la déduplication avait gardé. Leur source
    est la page ; sous `genius_api`, le panneau les disait « non confirmés » (12 775 sur
    13 419 le 2026-12-25)."""
    from src.utils.credit_normalize import cle_de_lettres

    def sans_role(c) -> bool:
        return (c.role if isinstance(c.role, str) else c.role.value) in SANS_ROLE_AVANT

    gardees = {cle_de_lettres(c.name) for c in credits if c.source == "genius" and sans_role(c)}
    return [
        c
        for c in credits
        if c.source == "genius_api" and sans_role(c) and cle_de_lettres(c.name) in gardees
    ]


def manquants(presents, lus, refuses) -> list:
    """PUR. Les crédits `lus` (réponse de l'API) qui manquent aux `presents` de la fiche.
    `refuses` : `{(clé de la personne, rôle)}`."""
    from src.utils.credit_normalize import cle_de_lettres, role_et_libelle

    siens = [c for c in presents if (c.source or "").startswith("genius")]
    personnes = {cle_de_lettres(c.name) for c in siens}
    vus = {(cle_de_lettres(c.name), role_et_libelle(c)) for c in presents}
    neufs = []
    for c in lus:
        personne, metier = cle_de_lettres(c.name), role_et_libelle(c)
        if personne not in personnes or (personne, metier) in vus:
            continue
        if (personne, c.role.value) in refuses:
            continue
        vus.add((personne, metier))
        neufs.append(c)
    return neufs


def confirmations(dm, deja: dict) -> dict[int, tuple[list, list]]:
    """Les crédits `genius_api` en base que la page portait : `{fiche: (retirer, ajouter)}`,
    le même crédit à sa vraie source. `deja` : les fiches que ce passage complète."""
    rendu = {}
    for artiste in dm.artistes_de_la_base():
        for t in dm.get_artist_tracks(artiste.id):
            perdus = perdus_a_la_lecture(t.credits) if t.id not in deja else []
            if perdus:
                rendu[t.id] = (perdus, [dataclasses.replace(c, source="genius") for c in perdus])
    return rendu


def reponses_du_brut(pages: set[int]) -> dict[int, dict]:
    """`{page Genius: chanson}`, la dernière réponse gardée de chacune."""
    from src.persistence import brut

    rendu = {}
    for requete, corps, _premiere, _derniere in brut.parcourir("genius_api"):
        if not requete.startswith(PREFIXE):
            continue
        ident = requete[len(PREFIXE) :].split("?")[0]
        if not ident.isdigit() or int(ident) not in pages:
            continue
        try:
            lu = json.loads(corps)
        except ValueError:
            continue
        chanson = (lu.get("response") or lu).get("song")
        if chanson:
            rendu[int(ident)] = {
                k: chanson.get(k)
                for k in ("custom_performances", "producer_artists", "writer_artists")
            }
    return rendu


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="écrit (backup automatique avant)")
    parser.add_argument("--base", type=Path, help="autre base que data/music_credits.db")
    parser.add_argument("--exemples", type=int, default=10, help="fiches montrées en détail")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    import src.utils.data_manager as module_dm
    from src.utils.corrections_fiches import credits_refuses_des_lignes
    from src.utils.credit_normalize import cle_de_lettres
    from src.utils.credits_genius_api import credits_du_detail
    from src.utils.database_backup import DatabaseBackupManager, get_backup_manager

    if args.base:
        module_dm.DATABASE_URL = f"sqlite:///{args.base.resolve().as_posix()}"
    dm = module_dm.DataManager()
    print(f"Base : {dm.db_path}")
    with dm.engine.connect() as conn:
        fiches = {
            tid: (gid, titre)
            for tid, gid, titre in conn.execute(
                text(
                    "SELECT id, genius_id, title FROM tracks t WHERE genius_id IS NOT NULL AND "
                    "EXISTS (SELECT 1 FROM credits c WHERE c.track_id = t.id AND c.source = 'genius')"
                )
            )
        }
        presents = collections.defaultdict(list)
        for r in conn.execute(
            text("SELECT track_id, name, role, role_detail, source FROM credits")
        ):
            presents[r.track_id].append(r)
    reponses = reponses_du_brut({g for g, _ in fiches.values()})
    print(f"{len(fiches)} fiche(s) lue(s) sur leur page, {len(reponses)} page(s) au brut")

    changements, metiers = {}, collections.Counter()
    with dm.engine.connect() as conn:
        for tid, (gid, titre) in sorted(fiches.items()):
            if gid not in reponses:
                continue
            lus = credits_du_detail(reponses[gid])
            neufs = manquants(presents[tid], lus, set())
            if neufs:
                refus = {
                    (cle_de_lettres(nom), role)
                    for nom, role in credits_refuses_des_lignes(conn, [tid]).get(tid, ())
                }
                neufs = manquants(presents[tid], neufs, refus)
            if not neufs:
                continue
            for c in perdus_a_la_lecture([*presents[tid], *neufs]):
                c.source = "genius"
            changements[tid] = ([], neufs)
            metiers.update(c.role_detail or c.role.value for c in neufs)
            if len(changements) <= args.exemples:
                noms = ", ".join(f"{c.name} ({c.role_detail or c.role.value})" for c in neufs[:6])
                print(f"  #{tid} {titre} : {noms}")
    total = sum(len(n) for _, n in changements.values())
    print(f"{total} crédit(s) à reprendre sur {len(changements)} fiche(s)")
    print(", ".join(f"{m} {n}" for m, n in metiers.most_common(20)))
    a_confirmer = confirmations(dm, changements)
    nombre = sum(len(retires) for retires, _ in a_confirmer.values())
    print(f"{nombre} crédit(s) déjà repris à rendre à la page, sur {len(a_confirmer)} fiche(s)")
    changements.update(a_confirmer)
    if not args.apply:
        print("(à blanc — relancer avec --apply pour écrire)")
        return 0
    gestionnaire = (
        DatabaseBackupManager(
            db_path=str(dm.db_path), backup_dir=str(Path(dm.db_path).parent / "backups")
        )
        if args.base
        else get_backup_manager()
    )
    backup = gestionnaire.create_backup("before_reprendre_credits_genius")
    if not backup:
        print("❌ Backup impossible — abandon.")
        return 1
    print(f"💾 Backup : {backup}")
    _, ajoutes = dm.remplacer_credits(changements)
    print(f"✅ {ajoutes} crédit(s) repris")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
