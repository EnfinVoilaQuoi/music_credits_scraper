"""Répare les fiches que les six défauts de la revue du 2026-12-25 avaient faussées.

À lancer APRÈS les correctifs du même jour (branche `revue-1225`) : avant eux, le run
suivant refaisait les mêmes erreurs. Chaque geste passe par les écrivains du projet et
se refuse quand il le faut (un ID retiré sans refus revient).

- K2 / M2 : ID Spotify d'un AUTRE enregistrement (segment de DJ mix à l'ID du morceau
  entier, morceau d'un autre artiste) : retiré et refusé, avec ce qui en découle.
- K1 : page Deezer d'un autre disque écrite sur « Outro » (Busta Flex, Kool Shen) et
  « Intro » (Soprano) : retirée et refusée, sa parution défaite.
- M1 : compteur partagé porté par une version : rendu à l'original
  (`compteurs_partages.page_du_compteur`, la règle d'aujourd'hui), sur toute la base.
- P1 : compteur Kworb gonflé d'Everlast « Weakness » : oublié, le prochain run le refait.
- P6 : vues des clips doubles, recalculées chez les lignes sœurs.

    python scripts/reparer_revue_20261225.py                  # à blanc
    python scripts/reparer_revue_20261225.py --base copie.db  # sur une copie
    python scripts/reparer_revue_20261225.py --apply          # backup + écriture

À blanc, rien ne s'écrit : le script dit ce qu'il ferait. Idempotent.
"""

import argparse
import sys
from pathlib import Path

from sqlalchemy import text

ORIGINE = "revue_20261225"

#: `(fiche, ID Spotify, pourquoi)`.
IDS_SPOTIFY = (
    (40362, "7KXjTSCq5nL1LoYtL7XAwS", "segment de DJ mix, l'ID est celui de « HUMBLE. »"),
    (40302, "2LNKkr8176aEugVwjse9Ay", "segment de DJ mix, l'ID est celui du morceau entier"),
    (16011, "3dgQqOiQ9fCKVhNOedd2lf", "la page est « Started From the Bottom » de Drake"),
    (26472, "4mhZxyaOCwHojGHj4zOLig", "la page est « Locked Up » d'Akon et Booba"),
)
#: `(fiche, ID Deezer, pourquoi)`. La sœur #31208 suit #38483 (`clear_track_deezer_id`).
IDS_DEEZER = (
    (38483, 749765, "« Outro » de Sexe Violence Rap et Flooze Vol2, 163 s contre 69"),
    (54161, 549711262, "« Intro » de Cosmopolitanie, 40 s contre 96"),
)
#: `(fiche, disque quitté, disque repère)` : l'autre disque l'avait prise avec sa page.
DISQUES = ((38483, "Sexe Violence Rap et Flooze Vol2", "Busta Flex"),)
#: Fiches dont le compteur était compté sur une de celles qui perdent leur ID ci-dessus.
COMPTEURS_LIBERES = (40711,)
#: `(fiche, plafond)` : l'observation Kworb part si elle dépasse le plafond.
KWORB_GONFLES = ((33611, 1_000_000),)


def _fiches(dm, ids):
    """`{id: Track}` des fiches demandées, avec leur artiste."""
    with dm.engine.connect() as conn:
        artistes = {
            a
            for (a,) in conn.execute(
                text(
                    f"SELECT DISTINCT artist_id FROM tracks WHERE id IN ({','.join(map(str, ids))})"
                )
            )
        }
    voulus = set(ids)
    return {t.id: t for a in sorted(artistes) for t in dm.get_artist_tracks(a) if t.id in voulus}


def retirer_ids_spotify(dm, apply: bool) -> None:
    from src.utils.corrections_fiches import ids_refuses, memoriser_id_refuse
    from src.utils.spotify_audit import rejeter_spotify_id

    print("\n== ID Spotify d'un autre enregistrement")
    fiches = _fiches(dm, [f for f, *_ in IDS_SPOTIFY])
    for fid, attendu, pourquoi in IDS_SPOTIFY:
        t = fiches.get(fid)
        sid = t.spotify_id if t else None
        if sid != attendu or sid in ids_refuses(t):
            print(f"  ⏭ #{fid} : l'ID n'y est plus")
            continue
        print(f"  #{fid} « {t.title} » {sid} ({t.streams.spotify_streams or 0:,}) : {pourquoi}")
        if apply:
            memoriser_id_refuse(t, sid, origine=ORIGINE)
            rejeter_spotify_id(dm, t, sid)


def retirer_ids_deezer(dm, apply: bool) -> None:
    from src.utils.corrections_fiches import memoriser_deezer_refuse

    print("\n== Page Deezer d'un autre disque")
    fiches = _fiches(dm, [f for f, *_ in IDS_DEEZER])
    for fid, did, pourquoi in IDS_DEEZER:
        t = fiches.get(fid)
        if t is None or t.deezer_id is None or int(t.deezer_id) != did:
            print(f"  ⏭ #{fid} : l'ID n'y est plus")
            continue
        print(f"  #{fid} « {t.title} » Deezer {did}, {t.duration} s : {pourquoi}")
        if apply:
            memoriser_deezer_refuse(t, did, origine=ORIGINE)
            dm.clear_track_deezer_id(fid, did)


def rendre_les_disques(dm, apply: bool) -> None:
    print("\n== Fiche rangée sur le disque de l'autre page")
    for fid, quitte, repere in DISQUES:
        parutions = {p["title"]: p["id"] for p in dm.get_track_releases(fid)}
        if quitte not in parutions or repere not in parutions:
            print(f"  ⏭ #{fid} : n'est plus sur « {quitte} »")
            continue
        print(f"  #{fid} quitte « {quitte} », son album repère est « {repere} »")
        if apply:
            dm.unlink_track_from_release(
                parutions[quitte], fid, replacement_release_id=parutions[repere]
            )


def rendre_les_compteurs(dm, apply: bool) -> None:
    """Un compteur compté sur une version revient à l'original."""
    from src.utils.compteurs_partages import page_du_compteur
    from src.utils.corrections_fiches import memoriser_compteur_refuse, oublier_compteur_refuse
    from src.utils.participation import compte_comme_sien, participation

    print("\n== Compteur partagé porté par une version")
    for fid, t in _fiches(dm, COMPTEURS_LIBERES).items():
        if not t.streams.compte_sur:
            print(f"  ⏭ #{fid} : compte déjà son compteur")
            continue
        print(f"  #{fid} « {t.title} » compte de nouveau (il allait à « {t.streams.compte_sur} »)")
        if apply:
            oublier_compteur_refuse(t, t.spotify_id)
            dm.recalculer_streams(fid)
    with dm.engine.connect() as conn:
        artistes = [
            a
            for (a,) in conn.execute(
                text(
                    "SELECT DISTINCT t.artist_id FROM refus r JOIN tracks t "
                    "ON t.spotify_id = r.valeur WHERE r.nature = 'compteur_spotify' ORDER BY 1"
                )
            )
        ]
    for aid in artistes:
        fiches = dm.get_artist_tracks(aid)
        for t in fiches:
            porteuse = t.streams.compte_sur
            chiffrees = [
                f
                for f in fiches
                if porteuse and f.title == porteuse and f.id != t.id and f.streams.spotify_streams
            ]
            if len(chiffrees) != 1:
                continue
            (autre,) = chiffrees
            choix = page_du_compteur(
                [t, autre],
                {autre.id},
                lambda f: compte_comme_sien(participation(f, (f.artist.name,), f.groupes_artiste)),
            )
            if choix is None or choix[1] is not t or t.id in COMPTEURS_LIBERES:
                continue
            print(
                f"  #{t.id} « {t.title} » reprend {autre.streams.spotify_streams:,} "
                f"à #{autre.id} « {autre.title} »"
            )
            if apply:
                oublier_compteur_refuse(t, t.spotify_id)
                memoriser_compteur_refuse(
                    autre, autre.spotify_id, origine=ORIGINE, porteuse=t.title
                )
                dm.recalculer_streams(t.id)
                dm.recalculer_streams(autre.id)


def oublier_kworb_gonfles(dm, apply: bool) -> None:
    print("\n== Compteur Kworb gonflé par une page muette")
    lus = dm.get_stream_observation_values("kworb")
    for fid, plafond in KWORB_GONFLES:
        if lus.get(fid, 0) <= plafond:
            print(f"  ⏭ #{fid} : déjà juste")
            continue
        print(f"  #{fid} : {lus[fid]:,} oublié")
        if apply:
            dm.forget_spotify_streams_observation(fid, "kworb")


def recalculer_les_vues(dm, apply: bool) -> None:
    """La colonne suit la règle du partage (`vues_comptees.videos_d_un_autre_morceau`)."""
    from src.utils.vues_comptees import SQL_PORTEUSES, videos_d_un_autre_morceau

    print("\n== Vues d'un clip double chez les lignes sœurs")
    par_fiche: dict[int, list] = {}
    with dm.engine.connect() as conn:
        for r in conn.execute(text(SQL_PORTEUSES.format(filtre=""))).mappings():
            par_fiche.setdefault(r["track_id"], []).append(r)
        colonnes = dict(conn.execute(text("SELECT id, ytm_streams FROM tracks")).all())
        vues = {
            (t, v): n
            for t, v, n in conn.execute(text("SELECT track_id, video_id, views FROM track_videos"))
        }
    for fid, porteuses in sorted(par_fiche.items()):
        chez_lui = {p["video_id"] for p in porteuses if p["chez_lui"]}
        neuves = videos_d_un_autre_morceau(porteuses) - chez_lui
        en_trop = sum(vues.get((fid, v)) or 0 for v in neuves)
        # Colonne sous la somme de ses vidéos : elles en étaient déjà écartées.
        attendu = sum(n or 0 for (t, v), n in vues.items() if t == fid and v not in chez_lui)
        if not en_trop or (colonnes[fid] or 0) < attendu:
            continue
        print(f"  #{fid} « {porteuses[0]['titre']} » : {colonnes[fid]:,}, dont {en_trop:,} en trop")
        if apply:
            dm.recalculer_vues_ytm(fid)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="écrit (backup automatique avant)")
    parser.add_argument("--base", type=Path, help="autre base que data/music_credits.db")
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
        backup = gestionnaire.create_backup("before_reparer_revue_20261225")
        if not backup:
            print("❌ Backup impossible — abandon.")
            return 1
        print(f"💾 Backup : {backup}")
    # Les ID d'abord : un segment sans ID ne porte plus de compteur à rendre.
    retirer_ids_spotify(dm, args.apply)
    retirer_ids_deezer(dm, args.apply)
    rendre_les_disques(dm, args.apply)
    rendre_les_compteurs(dm, args.apply)
    oublier_kworb_gonfles(dm, args.apply)
    recalculer_les_vues(dm, args.apply)
    if not args.apply:
        print("\n(à blanc : rien n'est écrit ; --apply pour écrire)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
