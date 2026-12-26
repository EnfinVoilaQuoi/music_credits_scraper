"""Le fournisseur des LRC de YouTube Music (LyricFind, Musixmatch), relu dans le brut.

    python scripts/poser_fournisseurs_lrc.py            # à blanc (défaut)
    python scripts/poser_fournisseurs_lrc.py --apply    # backup + écriture

`lrc_fournisseur` se pose à la lecture depuis le 2026-12-26. Pour les LRC d'avant, la réponse
gardée qui porte CE texte synchronisé le nomme (`sourceMessage`). Rien de deviné : un texte
absent du brut, ou servi sous deux fournisseurs, reste sans. Hors ligne, ~4 min.
"""

import argparse
import collections
import json
import sys

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from sqlalchemy import text

PAGES_DE_PAROLES = "https://music.youtube.com/youtubei/v1/browse?alt=json&browseId=MPLY"
#: Fiches par transaction : un run peut écrire à côté.
PAR_LOT = 500


def _chercher(objet, cle: str):
    """La première valeur de `cle` dans une réponse imbriquée."""
    if isinstance(objet, dict):
        if cle in objet:
            return objet[cle]
        objet = list(objet.values())
    if isinstance(objet, list):
        for valeur in objet:
            trouve = _chercher(valeur, cle)
            if trouve is not None:
                return trouve
    return None


def fournisseurs_du_brut(lectures) -> dict[str, str]:
    """PUR. `{LRC: fournisseur}` depuis les réponses YouTube Music gardées
    (`brut.parcourir("ytmusic")`)."""
    from src.api.ytmusic_api import YTMusicAPI
    from src.utils.lrc_garde import fournisseur_du_lrc

    vus = collections.defaultdict(set)
    for _, corps, *_ in lectures:
        if b"timedLyricsData" not in corps:
            continue
        try:
            lu = json.loads(corps)
        except ValueError:
            continue
        lignes = [
            {
                "text": x.get("lyricLine", ""),
                "start_time": (x.get("cueRange") or {}).get("startTimeMilliseconds"),
            }
            for x in _chercher(lu, "timedLyricsData") or []
        ]
        lrc = YTMusicAPI._format_lrc(lignes)
        fournisseur = fournisseur_du_lrc(_chercher(lu, "sourceMessage"))
        if lrc and fournisseur:
            vus[lrc].add(fournisseur)
    return {lrc: noms.pop() for lrc, noms in vus.items() if len(noms) == 1}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="backup puis écriture")
    args = parser.parse_args(argv)

    from src.persistence import brut
    from src.utils.data_manager import DataManager

    dm = DataManager()
    connus = fournisseurs_du_brut(brut.parcourir("ytmusic", debut=PAGES_DE_PAROLES))
    with dm.engine.connect() as conn:
        sans = conn.execute(
            text(
                "SELECT o.track_id, o.value FROM observations o WHERE o.field = 'lyrics_synced' "
                "AND o.source = 'ytmusic' AND NOT EXISTS (SELECT 1 FROM observations f WHERE "
                "f.track_id = o.track_id AND f.source = 'ytmusic' AND f.field = 'lrc_fournisseur')"
                " ORDER BY o.track_id"
            )
        ).all()
    faits = [(tid, lrc, connus[lrc]) for tid, lrc in sans if lrc in connus]
    compte = collections.Counter(f for _, _, f in faits)
    print(f"{len(faits)} fournisseur(s) retrouvé(s) sur {len(sans)} LRC : {dict(compte)}")
    if not args.apply:
        print("À blanc : rien n'est écrit (--apply pour appliquer).")
        return 0

    from src.utils.database_backup import get_backup_manager

    if not get_backup_manager().create_backup("before_fournisseurs_lrc"):
        print("❌ Sauvegarde impossible : rien n'est écrit.")
        return 1
    poses = sum(
        dm.poser_fournisseurs_lrc(faits[i : i + PAR_LOT]) for i in range(0, len(faits), PAR_LOT)
    )
    print(f"✅ {poses} fournisseur(s) posé(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
