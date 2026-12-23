"""Durées : ce que le vote des catalogues dément, ou laisse isolé."""

from __future__ import annotations

from src.utils.duree_youtube import SOURCE_AUDIO
from src.utils.version_descriptors import titre_generique
from src.utils.vote_durees import ISOLEE, MAJORITAIRE, SOUTENUE, voter

#: Écart de durée au-delà duquel deux sources ne décrivent plus le même fichier
#: (2 s = même fichier ; 5 s = tolérance inter-plateformes, comme la revue des
#: liens Deezer).
ECART_DUREE_S = 5


#: Sources de durée lues PAR l'identifiant Spotify de la fiche.
_SOURCES_PAR_ID_SPOTIFY = ("spotify_web", "reccobeats")


# ── Durées ──────────────────────────────────────────────────────────────────


def _editions(track) -> tuple:
    """Durées des AUTRES éditions connues de la fiche (`track_editions`), posées
    par `analyser` : elles expliquent un témoin au lieu de l'accuser."""
    return tuple(getattr(track, "durees_editions", ()) or ())


#: ReccoBeats lu par l'ISRC (`reccobeats_resolution`) a lu la piste Spotify de
#: l'ISRC, pas celle de l'ID : quand la page de l'ID donne sa durée, il n'est
#: pas la voix de Spotify (2026-10-27, 6 cas du panneau). Kid Cudi « Erase
#: Me » : page de l'ID 192 s comme YouTube et Discogs, ReccoBeats 199 s par un
#: ISRC d'une autre parution — c'est l'ID qu'on accusait. Interrupteur simulé
#: par `scripts/simuler_durees_panneau.py`.
RECCOBEATS_ISRC_HORS_VOIX = True


def durees_du_vote(track) -> dict:
    """`{source: secondes}` que lisent les détecteurs et les politiques de
    durée : les durées observées, moins ReccoBeats lu par l'ISRC quand la page
    de l'ID Spotify donne la sienne (`RECCOBEATS_ISRC_HORS_VOIX`)."""
    durees = dict(track.durations_observees or {})
    if (
        RECCOBEATS_ISRC_HORS_VOIX
        and durees.get("spotify_web")
        and track.audio.reccobeats_resolution == "isrc"
    ):
        durees.pop("reccobeats", None)
    return durees


def _duree_youtube(track) -> int | None:
    return (track.durations_observees or {}).get(SOURCE_AUDIO)


def duree_songbpm_dementie(track, _ctx=None):
    """L'audio Topic dément la durée SongBPM : la page SongBPM était sans doute
    celle d'une autre version, son BPM et sa tonalité sont suspects aussi (cas
    « Blues (Live at AK Studios) » → page de « Blues »)."""
    yt, sb = _duree_youtube(track), (track.durations_observees or {}).get("songbpm")
    if yt and sb and abs(yt - sb) > ECART_DUREE_S:
        if voter(durees_du_vote(track), yt, editions=_editions(track)).nature == ISOLEE:
            return None  # c'est l'audio YouTube que les catalogues démentent (`duree_isolee`)
        return (
            f"durée SongBPM {sb} s ≠ audio YouTube {yt} s — page d'une autre version ? "
            "(BPM et tonalité SongBPM suspects)",
            {"youtube": yt, "songbpm": sb},
        )
    return None


#: Durées INDÉPENDANTES d'un identifiant, et l'écart qui les dément : l'audio
#: Topic et la piste YTM sont le fichier du distributeur (97-99 % à ≤ 2 s) ;
#: Deezer est une autre plateforme, dont les éditions diffèrent de quelques
#: secondes (mesuré 2026-09-29 : un écart de 6 s sur 400 fiches, une édition).
_DUREES_TEMOINS = (
    (SOURCE_AUDIO, ECART_DUREE_S),
    ("ytmusic", ECART_DUREE_S),
    ("apple_music", ECART_DUREE_S),
    ("deezer", 10),
)


def duree_spotify_dementie(track, _ctx=None):
    """Une durée indépendante (audio Topic, piste YTM, Deezer) dément celle de
    l'identifiant Spotify : l'ID désigne peut-être un autre enregistrement (ses
    streams et ses mesures avec) — Kanye « New God Flow.1 » (295 s chez Deezer)
    portait l'ID de *New God Flow* (357 s)."""
    if not track.spotify_id:
        return None
    durees = durees_du_vote(track)
    for temoin, ecart in _DUREES_TEMOINS:
        ref = durees.get(temoin)
        for src in _SOURCES_PAR_ID_SPOTIFY:
            d = durees.get(src)
            if ref and d and abs(ref - d) > ecart:
                vote = voter(durees, d, editions=_editions(track))
                if vote.nature in (SOUTENUE, MAJORITAIRE):
                    return None  # le témoin est l'isolé (`duree_isolee`)
                if vote.nature == ISOLEE:
                    motif = (
                        f"durée de l'ID Spotify ({src}) {d} s démentie par "
                        f"{vote.dementie_par()} — autre enregistrement"
                    )
                else:
                    motif = (
                        f"durée de l'ID Spotify ({src}) {d} s ≠ {temoin} {ref} s — "
                        "autre enregistrement ?"
                    )
                return motif, {temoin: ref, src: d, "spotify_id": track.spotify_id}
    return None


def duree_deezer_dementie(track, _ctx=None):
    """L'audio Topic ou la piste YTM dément la durée de l'identifiant Deezer :
    le hit Deezer est peut-être celui d'une autre version."""
    durees = durees_du_vote(track)
    dz = durees.get("deezer")
    if not track.deezer_id or not dz:
        return None
    for temoin, ecart in _DUREES_TEMOINS:
        ref = durees.get(temoin)
        if temoin != "deezer" and ref and abs(ref - dz) > ecart:
            vote = voter(durees, dz, editions=_editions(track))
            if vote.nature in (SOUTENUE, MAJORITAIRE):
                return None  # le témoin est l'isolé (`duree_isolee`)
            if vote.nature == ISOLEE:
                motif = f"durée Deezer {dz} s démentie par {vote.dementie_par()} — autre version"
            else:
                motif = f"durée Deezer {dz} s ≠ {temoin} {ref} s — autre version ?"
            return motif, {temoin: ref, "deezer": dz, "deezer_id": track.deezer_id}
    return None


#: Témoins de durée qu'aucun autre détecteur n'accuse (Spotify et Deezer ont
#: le leur, qui porte l'action sur leur identifiant).
_TEMOINS_ISOLABLES = (SOURCE_AUDIO, "ytmusic", "youtube_officiel", "youtube_video", "apple_music")


def duree_isolee(track, _ctx=None):
    """Un témoin de durée que les autres catalogues démentent : la vidéo, la
    piste YTM ou la fiche Apple est celle d'une autre version (2026-10-13).
    Diam's « Vice Versa » : Spotify, Deezer et Apple à 240 s, l'audio YouTube
    à 277 s — avant le vote, c'est l'ID Spotify qu'on accusait."""
    durees = durees_du_vote(track)
    for source in _TEMOINS_ISOLABLES:
        d = durees.get(source)
        vote = voter(durees, d, editions=_editions(track))
        # Sans catalogue contre, seule la durée `manual` l'isole : c'est déjà
        # tranché, rien à soumettre (« We Back », coupe notée en édition, 2026-11-04).
        if vote and vote.nature == ISOLEE and vote.contre:
            return (
                f"durée {source} {d} s démentie par {vote.dementie_par()} — "
                "vidéo ou piste d'une autre version ?",
                {source: d, **vote.contre},
            )
    return None


def generique_meme_duree(track, ctx):
    """Un titre GÉNÉRIQUE (intro, outro, interlude…) à la même durée qu'un autre
    titre générique de l'artiste : une donnée venue d'un rapprochement par titre
    (les 3 intros d'*Autopsie* à 94 s, toutes celles de SongBPM)."""
    if not titre_generique(track.title) or not track.duration:
        return None
    autres = [
        t
        for t in ctx.disco
        if t is not track and titre_generique(t.title) and t.duration == track.duration
    ]
    if autres:
        return (
            f"même durée ({track.duration} s) que « {autres[0].title} »"
            + (f" (+{len(autres) - 1})" if len(autres) > 1 else ""),
            {"duree": track.duration, "autres": [t.id for t in autres]},
        )
    return None
