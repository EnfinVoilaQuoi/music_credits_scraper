"""Recalcule hors ligne les totaux d'album que deux défauts avaient faussés.

Spotify : deux pistes au même compteur (« Ms. Jackson » et « … - Radio Mix »)
s'additionnaient (`compteurs_sans_doublon`, 2026-12-22) ; deux morceaux au même
titre d'une édition comptaient une fois (`enregistrements_distincts`, 2026-12-25).
Relus dans le brut, sans réseau. Un total n'est réécrit que si le brut redonne
EXACTEMENT le total faux de la base : c'est la preuve qu'on relit la même lecture ;
sinon le projet est signalé, un run `streams` le refera.

Spotify, déduits : un total sous le compteur d'une de ses pistes devient la somme des
fiches (`utils.totaux_spotify_deduits`), comme en fin de run.

YouTube Music : recalculés depuis les fiches (`utils.totaux_ytm`), comme en fin de run.

    python scripts/recalculer_totaux_albums.py                  # à blanc
    python scripts/recalculer_totaux_albums.py --artiste Kanye  # un artiste (sous-chaîne)
    python scripts/recalculer_totaux_albums.py --seulement ytm  # ou spotify, deduits
    python scripts/recalculer_totaux_albums.py --base copie.db  # sur une copie
    python scripts/recalculer_totaux_albums.py --apply          # backup + écriture

Chaque total garde la date de sa LECTURE, pas celle du calcul.
"""

import argparse
import collections
import json
import sys
from pathlib import Path

from sqlalchemy import text

from src.utils import totaux_spotify_deduits
from src.utils.totaux_ytm import remettre_a_jour, totaux_perimes


def totaux_faux(compositions: dict[str, dict]) -> set[int]:
    """PUR. Ce que donnaient les deux défauts sur ces éditions : un titre = un
    morceau, puis (avant le 2026-12-22) chaque compteur partagé additionné."""
    from src.utils.compteurs_partages import compteurs_sans_doublon
    from src.utils.title_matching import normalize_title

    par_titre: dict[str, int] = {}
    for album in compositions.values():
        for track_id, titre in album["tracks"]:
            par_titre.setdefault(normalize_title(titre), album["playcounts"][track_id])
    comptes = list(par_titre.values())
    return {sum(comptes), sum(compteurs_sans_doublon(comptes))}


def _composition(album_id: str) -> dict | None:
    """Les pistes lisibles de l'album dans sa dernière lecture au brut, ou None."""
    from src.api import spotify_pathfinder as sp
    from src.persistence import brut

    variables = {
        "uri": f"spotify:album:{album_id}",
        "offset": 0,
        "limit": sp.PISTES_PAR_PAGE,
    }
    lues = brut.lectures(
        "spotify_pathfinder", sp.URL_REQUETES, sp._parametres(sp.OP_PISTES_ALBUM, variables)
    )
    if not lues:
        return None
    page = sp.lire_page_album(json.loads(lues[0]["corps"]), album_id)
    if not page:
        return None
    pistes = [p for p in page[0] if p.jouable is not False]
    if any(p.compteur is None for p in pistes):
        return None
    return {
        "tracks": [(p.id, p.titre) for p in pistes],
        "playcounts": {p.id: p.compteur for p in pistes},
        "durations": {p.id: p.duree_s for p in pistes},
    }


def spotify(dm, artistes: dict[int, str], apply: bool) -> None:
    from src.utils.projets_en_base import poser_streams_spotify
    from src.utils.totaux_albums_spotify import total_du_disque

    print("\n== Spotify : pistes au même compteur mal comptées")
    with dm.engine.connect() as conn:
        projets = conn.execute(
            text(
                "SELECT id, artist_id, titre, spotify_album_ids, spotify_streams, "
                "spotify_streams_updated FROM projets WHERE spotify_streams_source = "
                "'spotify_web' AND spotify_album_ids IS NOT NULL ORDER BY spotify_streams DESC"
            )
        ).all()
    lus = corriges = 0
    for pid, aid, titre, ids, base, quand in projets:
        if aid not in artistes:
            continue
        editions = [i.strip() for i in ids.split(",") if i.strip()]
        compositions = {}
        for album_id in editions:
            pistes = _composition(album_id)
            if pistes is None:
                break
            compositions[album_id] = pistes
        if len(compositions) != len(editions):
            continue
        lus += 1
        compteurs = {k: n for c in compositions.values() for k, n in c["playcounts"].items()}
        total = total_du_disque(compositions, compteurs)
        faux = totaux_faux(compositions) - {total.streams}
        if not faux or base == total.streams:
            continue
        libelle = f"{artistes[aid]} — {titre}"
        if base not in faux:
            print(f"  ⏭ {libelle} : {base:,} en base, {max(faux):,} au brut — à refaire par un run")
            continue
        corriges += 1
        print(f"  {libelle} : {base:,} → {total.streams:,}")
        if apply:
            with dm.engine.begin() as conn:
                poser_streams_spotify(
                    conn,
                    pid,
                    streams=total.streams,
                    daily_streams=None,
                    spotify_album_ids=ids,
                    updated_at=quand,
                    source="spotify_web",
                    editions_json=json.dumps(total.editions),
                )
    print(f"  {lus} projet(s) relus au brut, {corriges} corrigé(s)")


def deduits(dm, artistes: dict[int, str], apply: bool) -> None:
    """Le même calcul qu'en fin de run, limité à ces artistes."""
    print("\n== Spotify : totaux sous une de leurs pistes, déduits des fiches")
    with dm.engine.connect() as conn:
        siens = totaux_spotify_deduits.totaux_a_deduire(conn, artistes)
    for d in sorted(siens, key=lambda d: -d.total):
        print(f"  {artistes[d.artist_id]} — {d.titre} ({d.source}) : {d.en_base:,} → {d.total:,}")
    print(f"  {len(siens)} total(aux) à écrire")
    if apply:
        totaux_spotify_deduits.remettre_a_jour(dm.engine, artistes)


def ytm(dm, artistes: dict[int, str], apply: bool) -> None:
    """Le même calcul qu'en fin de run (`utils.totaux_ytm`), limité à ces artistes."""
    print("\n== YouTube Music : totaux recalculés depuis les fiches")
    with dm.engine.connect() as conn:
        perimes = totaux_perimes(conn, artistes)
    par_artiste = collections.defaultdict(list)
    for p in perimes:
        par_artiste[artistes[p.artist_id]].append(p)
    for nom, siens in sorted(par_artiste.items()):
        neufs = sum(p.en_base is None for p in siens)
        haut = sum(p.en_base is not None and (p.total or 0) > p.en_base for p in siens)
        print(
            f"  {nom} : {neufs} sans total, {haut} en hausse, {len(siens) - neufs - haut} en baisse"
        )
    print(f"  {len(perimes)} total(aux) à écrire")
    if apply:
        remettre_a_jour(dm.engine, artistes)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="écrit (backup automatique avant)")
    parser.add_argument("--base", type=Path, help="autre base que data/music_credits.db")
    parser.add_argument("--artiste", help="limite à un artiste (sous-chaîne du nom)")
    parser.add_argument("--seulement", choices=("spotify", "deduits", "ytm"))
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    import src.utils.data_manager as module_dm
    from src.utils.database_backup import DatabaseBackupManager, get_backup_manager

    if args.base:
        module_dm.DATABASE_URL = f"sqlite:///{args.base.resolve().as_posix()}"
    dm = module_dm.DataManager()
    print(f"Base : {dm.db_path}")
    if args.apply:
        gestionnaire = (
            DatabaseBackupManager(
                db_path=str(dm.db_path), backup_dir=str(Path(dm.db_path).parent / "backups")
            )
            if args.base
            else get_backup_manager()
        )
        backup = gestionnaire.create_backup("before_recalculer_totaux_albums")
        if not backup:
            print("❌ Backup impossible — abandon.")
            return 1
        print(f"💾 Backup : {backup}")
    with dm.engine.connect() as conn:
        artistes = {
            i: nom
            for i, nom in conn.execute(text("SELECT id, name FROM artists ORDER BY name"))
            if not args.artiste or args.artiste.lower() in nom.lower()
        }
    if args.seulement in (None, "spotify"):
        spotify(dm, artistes, args.apply)
    if args.seulement in (None, "deduits"):
        deduits(dm, artistes, args.apply)
    if args.seulement in (None, "ytm"):
        ytm(dm, artistes, args.apply)
    if not args.apply:
        print("\n(à blanc — relancer avec --apply pour écrire)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
