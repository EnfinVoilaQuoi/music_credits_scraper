"""Répare les derniers cas PROUVÉS faux de la revue du 2026-12-25 (suite de
`reparer_revue_20261225.py`), après leurs correctifs. Chaque geste vérifie que le cas est
encore là, passe par les écrivains du projet, et se refuse quand il le faut.

- M4 : audio d'un homonyme (« Rich Nigga Shit » de 21 Savage chez Young Thug) ;
- L4 : édition Deezer d'une AUTRE fiche, rendue à la sienne ;
- L5 : l'audio de « All the Time (Original) », donné à « All The Time » ;
- L3 : ID Spotify refusés pour toujours sur la seule durée de Deezer, contre YouTube Music ;
- J3 : la durée d'audio du LRC d'une édition, collée à l'original ;
- « Intro 1/2 », sortie en 2021 et datée d'août 2027 par Deezer ;
- N1, N2 : absences Discogs et SongBPM posées sur une panne : à redemander.

    python scripts/reparer_revue_20261225_bis.py                  # à blanc
    python scripts/reparer_revue_20261225_bis.py --base copie.db  # sur une copie
    python scripts/reparer_revue_20261225_bis.py --apply          # backup + écriture
"""

import argparse
import sys
from pathlib import Path

from sqlalchemy import text

ORIGINE = "revue_20261225"

#: `(fiche, vidéo, pourquoi)`.
VIDEOS_D_UN_HOMONYME = (
    (10284, "jyNU8NjgtAc", "21 Savage, 191 s contre 177 chez quatre catalogues"),
    (52942, "mMiQo0xfd_A", "« Ça va ! » de DJ Bens, 155 s contre 200 chez quatre catalogues"),
)
#: `(fiche qui la porte, libellé, fiche de l'édition, pourquoi)`.
EDITIONS_D_UNE_AUTRE = (
    (20789, "Égotripes (Intro)", 20792, "plage 10 du disque, 37 s ; #20789 est la plage 11"),
    (30240, "La fin de leur monde", 54601, "la version CHANTÉE, sur l'instrumentale"),
    (30240, "Saison 5", 54601, "la version CHANTÉE, sur l'instrumentale"),
    (5922, "Jesus Lord pt 2", 55048, "726 s, la version de *Donda (Deluxe)*"),
)
#: `(fiche, plafond)` : l'observation Kworb est celle de la version chantée.
KWORB_D_UNE_AUTRE = ((30240, 1_000_000),)
#: `(fiche, ID Spotify)` : une autre source à ± 2 s de Spotify, Deezer seul dément.
IDS_A_REJUGER = (
    (18788, "4hVAgC3mRItQvInJD0SO5b"),
    (20484, "5oXFL5mTiQlSZJNzrvDl5G"),
    (46510, "1yuLcaHMj3JG8v1O1qJG1F"),
    (34464, "5V8H2yBQIBx7El1uRsGouX"),
    (20515, "7qxFyo9MDcvlnpT2BTJZVa"),
)
AUDIO_DE_L_ORIGINAL = ("9V2EORNrq-A", 49897, 49722)
DATE_FAUSSE = (35203, "2027-08-31")
LRC_D_UNE_EDITION = (49341, "lrclib", 262)
#: Fiches datées « absentes » dans les secondes d'un 429 de Discogs, d'une attente vaine
#: de SongBPM.
ABSENCES = {
    "discogs": (
        735,
        858,
        12006,
        16615,
        21759,
        21988,
        21997,
        22046,
        22142,
        22224,
        22371,
        22444,
        22473,
        22494,
        22565,
        22619,
        22641,
        22683,
        22781,
        22792,
        30762,
        30798,
        31470,
        45157,
        52295,
        52812,
        53372,
        53890,
        53916,
        54042,
        54154,
        54393,
        54488,
        54507,
        55156,
    ),
    "songbpm": (45613, 46853, 48209, 48448, 48333, 48380, 48419, 48942, 49032, 49627, 49737, 49227),
}


def _fiches(dm, ids):
    ids = sorted(set(ids))
    with dm.engine.connect() as conn:
        artistes = {
            a
            for (a,) in conn.execute(
                text(
                    f"SELECT DISTINCT artist_id FROM tracks WHERE id IN ({','.join(map(str, ids))})"
                )
            )
        }
    return {t.id: t for a in sorted(artistes) for t in dm.get_artist_tracks(a) if t.id in ids}


def retirer_les_homonymes(dm, apply: bool) -> None:
    from src.utils.corrections_fiches import memoriser_video_refusee

    print("\n== Audio d'un homonyme")
    fiches = _fiches(dm, [f for f, *_ in VIDEOS_D_UN_HOMONYME])
    for fid, video, pourquoi in VIDEOS_D_UN_HOMONYME:
        t = fiches.get(fid)
        portee = next((v for v in (t.videos if t else ()) if v.video_id == video), None)
        if portee is None:
            print(f"  ⏭ #{fid} : {video} n'y est plus")
            continue
        print(f"  #{fid} « {t.title} » perd {video} ({portee.views or 0:,} vues) : {pourquoi}")
        if apply:
            memoriser_video_refusee(t, video, origine=ORIGINE)
            dm.forget_track_video(fid, video)
            dm.retirer_durees_video(fid)


def rendre_les_editions(dm, apply: bool) -> None:
    from src.utils.corrections_fiches import memoriser_deezer_refuse

    print("\n== Édition Deezer d'une autre fiche")
    fiches = _fiches(dm, [f for de, _l, vers, _p in EDITIONS_D_UNE_AUTRE for f in (de, vers)])
    for de, label, vers, pourquoi in EDITIONS_D_UNE_AUTRE:
        porteuse, sienne = fiches.get(de), fiches.get(vers)
        edition = next((e for e in dm.get_track_editions(de) if e["label"] == label), None)
        if edition is None or sienne is None:
            print(f"  ⏭ #{de} : l'édition « {label} » n'y est plus")
            continue
        did, isrc, duree = edition["deezer_id"], edition["isrc"], edition["duration"]
        suite = "en édition" if sienne.deezer_id else "en page principale"
        print(f"  #{de} → #{vers} « {sienne.title} », Deezer {did} {suite} : {pourquoi}")
        if not apply:
            continue
        dm.retirer_edition(de, label)
        memoriser_deezer_refuse(porteuse, did, origine=ORIGINE)
        if sienne.deezer_id:
            champs = {"deezer_id": did, "isrc": isrc, "duration": duree, "source": "deezer"}
            dm.record_track_edition(vers, label, **champs)
        else:
            dm.fill_track_identities(vers, deezer_id=did, isrc=isrc)
            dm.record_duration_observation(vers, duree, "deezer")


def oublier_le_kworb_d_une_autre(dm, apply: bool) -> None:
    print("\n== Compteur Kworb d'une autre version")
    for fid, plafond in KWORB_D_UNE_AUTRE:
        with dm.engine.connect() as conn:
            lu = conn.execute(
                text(
                    "SELECT value FROM observations WHERE track_id = :t "
                    "AND field = 'spotify_streams' AND source = 'kworb'"
                ),
                {"t": fid},
            ).scalar()
        if not lu or float(lu) < plafond:
            print(f"  ⏭ #{fid} : plus de compteur Kworb au-dessus de {plafond:,}")
            continue
        print(f"  #{fid} : l'observation Kworb ({int(float(lu)):,}) part")
        if apply:
            dm.forget_spotify_streams_observation(fid, "kworb")


def rejuger_les_ids(dm, apply: bool) -> None:
    from src.utils.corrections_fiches import ids_refuses, oublier_id_refuse

    print("\n== ID Spotify refusé contre un catalogue qui le confirme")
    fiches = _fiches(dm, [f for f, _ in IDS_A_REJUGER])
    for fid, sid in IDS_A_REJUGER:
        t = fiches.get(fid)
        if t is None or sid not in ids_refuses(t):
            print(f"  ⏭ #{fid} : {sid} n'est plus refusé")
            continue
        print(f"  #{fid} « {t.title} » : {sid} redevient proposable")
        if apply:
            oublier_id_refuse(t, sid)


def rendre_l_audio(dm, apply: bool) -> None:
    from src.utils.corrections_fiches import memoriser_video_refusee, oublier_video_refusee

    print("\n== Audio de la version, donné à la page principale")
    video, de, vers = AUDIO_DE_L_ORIGINAL
    fiches = _fiches(dm, (de, vers))
    portee = next((v for v in fiches[de].videos or [] if v.video_id == video), None)
    if portee is None:
        print(f"  ⏭ #{de} : {video} n'y est plus")
        return
    print(f"  {video} ({portee.duration} s) : #{de} → #{vers} « {fiches[vers].title} »")
    if apply:
        memoriser_video_refusee(fiches[de], video, origine=ORIGINE)
        dm.forget_track_video(de, video)
        dm.retirer_durees_video(de)
        oublier_video_refusee(fiches[vers], video)
        portee.source = "genius_media"
        dm.record_track_videos(vers, [portee])


def petits_restes(dm, apply: bool) -> None:
    from src.utils.corrections_fiches import memoriser_date_refusee

    print("\n== Date future, durée d'audio d'une édition")
    fid, date = DATE_FAUSSE
    t = _fiches(dm, [fid]).get(fid)
    if t is not None and str(t.release_date or "").startswith(date):
        print(
            f"  #{fid} « {t.title} » : {date} refusée, déjà {t.streams.spotify_streams:,} streams"
        )
        if apply:
            memoriser_date_refusee(t, date, origine=ORIGINE)
            dm.forget_discography_observation(fid, "release_date", "deezer", date)
    fid, source, duree = LRC_D_UNE_EDITION
    obs = [o for o in dm.get_observations(fid) if o.field == "lrc_duree_audio"]
    if any(o.source == source and int(float(o.value)) == duree for o in obs):
        print(f"  #{fid} : la durée d'audio {source} ({duree} s) part")
        if apply:
            dm.delete_observations(fid, "lrc_duree_audio", sources=(source,))


def redemander_les_absences(dm, apply: bool) -> None:
    print("\n== Absences posées sur une panne")
    for cle, ids in ABSENCES.items():
        params = {f"t{n}": t for n, t in enumerate(ids)}
        filtre = f"source_key = :cle AND track_id IN ({', '.join(f':{k}' for k in params)})"
        with dm.engine.begin() if apply else dm.engine.connect() as conn:
            n = conn.execute(
                text(f"SELECT COUNT(*) FROM source_track_absences WHERE {filtre}"),
                {"cle": cle, **params},
            ).scalar()
            print(f"  {cle} : {n} constat(s) levé(s) sur {len(ids)} fiche(s)")
            if apply:
                conn.execute(
                    text(f"DELETE FROM source_track_absences WHERE {filtre}"),
                    {"cle": cle, **params},
                )


ETAPES = (
    retirer_les_homonymes,
    rendre_les_editions,
    oublier_le_kworb_d_une_autre,
    rejuger_les_ids,
    rendre_l_audio,
    petits_restes,
    redemander_les_absences,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="écrit (backup automatique avant)")
    parser.add_argument("--base", type=Path, help="autre base que data/music_credits.db")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    import src.utils.data_manager as module_dm
    from src.utils.database_backup import DatabaseBackupManager, get_backup_manager
    from src.utils.logger import configurer_journaux

    configurer_journaux()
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
        backup = gestionnaire.create_backup("before_reparer_revue_20261225_bis")
        if not backup:
            print("❌ Backup impossible — abandon.")
            return 1
        print(f"💾 Backup : {backup}")
    for etape in ETAPES:
        etape(dm, args.apply)
    print("\n✅ Fait" if args.apply else "\n(à blanc — relancer avec --apply pour écrire)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
