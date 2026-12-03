"""Poser le principal Deezer des pistes d'un autre sur un disque de l'artiste (2026-12-03).

    python scripts/poser_principal_deezer.py                 # à blanc (défaut)
    python scripts/poser_principal_deezer.py --apply         # backup + écriture
    python scripts/poser_principal_deezer.py --base copie.db # sur une autre base

Une piste « absente » d'un disque de l'artiste que Deezer crédite à un AUTRE
(règle fondatrice : le disque garde toutes ses pistes) naissait sans principal
(`ecarts_deezer._ligne`) : le gate Spotify n'attendait que l'artiste et refusait
l'ID juste que l'ISRC désignait (17 / 17 pistes d'*Echelon* de Vald). Le code
pose désormais le principal à la création ; ce script le pose sur les fiches déjà
créées, d'après l'interprète de la piste Deezer gardé dans les preuves de la
création (`revue_corrections`, action `regle:deezer_appliquer`). Seules les
fiches sans page Genius (la page désigne son principal), ni featuring, ni
principal sont touchées. La prochaine étape `identite` ciblée relit leur ID
Spotify.
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path


def piste_de(cle: str) -> tuple[str | None, dict]:
    """`(nature, piste Deezer)` des preuves rangées dans la clé du cas."""
    try:
        preuves = json.loads(cle[cle.index("|{") + 1 :])
    except (ValueError, json.JSONDecodeError):
        return None, {}
    ecart = preuves.get("ecart") or {}
    return ecart.get("nature"), ecart.get("piste") or {}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="écrit (backup automatique avant)")
    parser.add_argument("--base", type=Path, help="autre base que data/music_credits.db")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    import src.utils.data_manager as module_dm
    from src.services.ecarts_deezer import _est_l_artiste
    from src.services.revue_auto import PREFIXE_REGLE
    from src.utils.database_backup import DatabaseBackupManager, get_backup_manager
    from src.utils.logger import configurer_journaux

    configurer_journaux()
    if args.base:
        module_dm.DATABASE_URL = f"sqlite:///{args.base.resolve().as_posix()}"
    dm = module_dm.DataManager()
    print(f"Base : {dm.db_path}")
    a_poser = []  # (artiste, fiche, principal)
    for artiste in dm.artistes_de_la_base():
        corrections = [
            c
            for c in dm.corrections_revue(artiste.id)
            if c["action"] == f"{PREFIXE_REGLE}deezer_appliquer" and not c.get("retablie_at")
        ]
        if not corrections:
            continue
        fiches = {t.deezer_id: t for t in dm.get_artist_tracks(artiste.id) if t.deezer_id}
        for c in corrections:
            nature, piste = piste_de(c["cle"])
            nom = piste.get("artist_name")
            if nature == "apparition" or not nom or not piste.get("id"):
                continue
            if _est_l_artiste(artiste, piste.get("artist_id"), nom):
                continue
            fiche = fiches.get(int(piste["id"]))
            if fiche is None or fiche.genius_id or fiche.is_featuring or fiche.primary_artist_name:
                continue
            a_poser.append((artiste, fiche, nom))
    par_artiste = Counter(a.name for a, _, _ in a_poser)
    print(f"{len(a_poser)} fiche(s) sans principal :")
    for a, f, nom in a_poser:
        print(f"   {a.name} #{f.id} « {f.title} » → {nom}")
    print("Par artiste : " + ", ".join(f"{n} {k}" for k, n in par_artiste.most_common()))
    if not args.apply or not a_poser:
        print("(à blanc — relancer avec --apply pour écrire)")
        return 0
    sauvegarde = (
        DatabaseBackupManager(
            db_path=str(dm.db_path), backup_dir=str(Path(dm.db_path).parent / "backups")
        )
        if args.base
        else get_backup_manager()
    )
    backup = sauvegarde.create_backup("before_poser_principal_deezer")
    if not backup:
        print("❌ Backup impossible — abandon (règle projet : jamais d'écriture sans backup).")
        return 1
    print(f"💾 Backup : {backup}")
    for _a, fiche, nom in a_poser:
        fiche.primary_artist_name = nom
        dm.save_track(fiche)
    print(
        f"✅ {len(a_poser)} principal(aux) posé(s). Fiches par artiste, pour `identite --fiches` :"
    )
    for nom in sorted(par_artiste):
        ids = ",".join(str(f.id) for a, f, _ in a_poser if a.name == nom)
        print(f'   identite "{nom}" --fiches {ids}')
    return 0


if __name__ == "__main__":
    sys.exit(main())
