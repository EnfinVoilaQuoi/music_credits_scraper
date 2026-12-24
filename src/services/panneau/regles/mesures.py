"""BPM et tonalité : ReccoBeats et SongBPM sont une seule voix."""

from __future__ import annotations

from src.services.panneau.detecteurs.mesures import _meme_tempo, _meme_tonalite
from src.services.panneau.modele import ECART_FICHIER_S, Arbitrage, _mesures
from src.services.panneau.regles.durees import _durees
from src.utils.vote_durees import FRAGILES

# ── BPM et tonalité ─────────────────────────────────────────────────────────

#: ReccoBeats et SongBPM donnent la MÊME donnée (99,4 % d'accord, mesuré) :
#: une seule voix, celle de l'ID Spotify. ReccoBeats est lu PAR l'ID (vérifié
#: par le gate), SongBPM par une recherche de titre.
_VOIX_SPOTIFY = ("reccobeats", "songbpm")


def politique_bpm(cas, track, ctx):
    """Une voix par source INDÉPENDANTE. La valeur retenue est celle de
    ReccoBeats (lue par l'ID) : gardée si UNE seule voix indépendante la
    contredit (Deezer seul, GetSongBPM seul, ou SongBPM seul — même donnée,
    son désaccord dit que sa page est une autre). Deux voix indépendantes
    d'accord contre elle : l'humain."""
    if track is None or track.audio.bpm is None:
        return None
    bpms = {s: float(v) for s, v in _mesures(ctx, track, "bpm").items()}
    retenu = float(track.audio.bpm)
    rb = bpms.get("reccobeats")
    if rb is None or not _meme_tempo(rb, retenu):
        return None
    contre = {s: v for s, v in bpms.items() if not _meme_tempo(v, retenu)}
    if not contre:
        return None
    if len(contre) >= 2:
        valeurs = list(contre.values())
        if all(_meme_tempo(valeurs[0], v) for v in valeurs[1:]):
            return None  # deux voix indépendantes d'accord contre la retenue
    detail = ", ".join(f"{s} {v:g}" for s, v in sorted(contre.items()))
    if set(contre) == {"songbpm"}:
        # Le TÉMOIN d'abord : une page SongBPM à la durée des catalogues est le
        # même enregistrement, seul son tempo diffère — deux estimations
        # (75 / 100 chez Flynt « Seul(s) », 3:4). La retirer effacerait une
        # durée et une tonalité justes : 6 des 7 retraits simulés le
        # 2026-10-26 l'auraient fait.
        durees = _durees(track)
        page = durees.get("songbpm")
        temoins = sorted(
            s
            for s, d in durees.items()
            if s not in FRAGILES
            and s not in ("heritage", "manual", "youtube_video")
            and d
            and page
            and abs(d - page) <= ECART_FICHIER_S
        )
        if temoins:
            return Arbitrage(
                "même enregistrement, deux mesures du tempo : ✓ Normal",
                "normal",
                f"ReccoBeats {rb:g} (par l'ID) contre {detail} ; durée SongBPM {page} s "
                f"= {', '.join(temoins)}",
                regle="bpm.meme_enregistrement",
            )
        return Arbitrage(
            "garder ReccoBeats ; la page SongBPM est un autre morceau : retirer SongBPM",
            "retirer_songbpm",
            f"ReccoBeats {rb:g} (par l'ID) contre {detail}",
            regle="bpm.songbpm_autre_morceau",
        )
    return Arbitrage(
        f"garder {retenu:g} (ReccoBeats, par l'ID) : ✓ Normal",
        "normal",
        f"seuls contre : {detail}",
        regle="bpm.reccobeats_garde",
    )


def politique_tonalite(cas, track, ctx):
    """Même doctrine que le BPM : la tonalité retenue est celle de ReccoBeats ;
    SongBPM, même donnée, ne fait pas une seconde voix. Gardée si les voix
    contre ne sont qu'UNE source indépendante ; GetSongBPM ET SongBPM d'accord
    contre elle : l'humain."""
    if track is None or track.audio.key is None or track.audio.mode is None:
        return None
    paires = (cas.preuves or {}).get("tonalites") or {}
    paires = {s: tuple(v) for s, v in paires.items()}
    retenue = (int(track.audio.key), int(track.audio.mode))
    if paires.get("reccobeats") is None or not _meme_tonalite(paires["reccobeats"], retenue):
        return None
    contre = {s: v for s, v in paires.items() if not _meme_tonalite(v, retenue)}
    if not contre or len(contre) >= 2:
        return None
    (source,) = contre
    return Arbitrage(
        "garder la tonalité de ReccoBeats (par l'ID) : ✓ Normal",
        "normal",
        f"{source} seul contre",
        regle="tonalite.reccobeats_garde",
    )


def politique_songbpm_titre_contenu(cas, track, _ctx):
    """Les mesures SongBPM qu'une fiche partage avec une autre par un titre
    CONTENU (`revue.songbpm_titre_contenu`) partent quand la page est à
    l'autre (`retirer` posé) : toutes (un autre morceau) ou la durée seule
    (une coupe du même morceau), selon `champs` (décision utilisateur
    2026-10-30). Une version (démo, remix), une relation indécise ou une page
    que rien n'attribue restent à l'humain (au moindre doute, le code ne
    tranche pas)."""
    preuves = cas.preuves or {}
    if cas.detecteur != "songbpm_titre_contenu" or track is None or not preuves.get("retirer"):
        return None
    if preuves.get("champs") == ["duration"]:
        # Une COUPE du même morceau (décision utilisateur 2026-10-30) : le
        # tempo est le même, la durée non.
        return Arbitrage(
            "durée SongBPM de l'autre titre (une coupe du même morceau) : la retirer",
            "retirer_champs_songbpm",
            cas.motif,
            regle="songbpm.duree_d_une_coupe",
        )
    return Arbitrage(
        "mesures SongBPM de l'autre titre : les retirer de la fiche",
        "retirer_champs_songbpm",
        cas.motif,
        regle="songbpm.mesures_d_un_autre",
    )
