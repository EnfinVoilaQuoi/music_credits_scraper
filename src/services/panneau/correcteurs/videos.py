"""Retirer une vidéo ; noter la coupe de catalogue en édition."""

from __future__ import annotations

from src.services.panneau.correcteurs.commun import PREFIXE_REGLE, Retablissement
from src.services.panneau.modele import Cas

#: Libellé de l'édition que devient la coupe servie par les catalogues.
LABEL_COUPE = "Coupe de catalogue"


def _corriger_coupe(dm, track, cas: Cas) -> tuple[str, dict]:
    """La coupe des catalogues en ÉDITION, la durée de la vidéo en verdict
    (`revue.coupe_de_catalogue`). Les ID restent : ils sont bien ceux de ce
    morceau, et ses streams s'y lisent."""
    from src.enrichment.observation import Observation

    preuves = cas.preuves
    dm.record_track_edition(
        track.id,
        LABEL_COUPE,
        title=track.title,
        source="regle:coupe_catalogue",
        duration=preuves["duree_catalogue"],
        deezer_id=track.deezer_id,
        spotify_id=track.spotify_id,
        isrc=track.isrc,
    )
    dm.upsert_observations(track.id, [Observation("duration", preuves["duree_video"], "manual")])
    return (
        f"« {track.title} » : {preuves['duree_catalogue']} s en édition, "
        f"durée {preuves['duree_video']} s (vidéo de la page)",
        {"type": "coupe", "label": LABEL_COUPE},
    )


#: Les durées tirées des vidéos, qui partent avec elles (`forget_track_video`).
_SOURCES_DUREE_VIDEO = ("youtube", "youtube_video", "youtube_officiel")


def _retirer_video_partagee(dm, _track, cas: Cas, *, artiste) -> tuple[str, dict]:
    """Retire la vidéo des fiches qui ne sont pas la sienne (`garder` est
    celle de son interprète principal), avec un refus de RÈGLE. Avant, ce
    que le retrait emporte est lu — liens de la vidéo, durées tirées des
    vidéos, lignes sœurs comprises, lien principal de la fiche — de quoi
    rétablir."""
    from sqlalchemy import text

    from src.utils.corrections_fiches import memoriser_video_refusee
    from src.utils.youtube_utils import extract_video_id

    vid = cas.preuves["video_id"]
    fiches = {t.id: t for t in artiste.tracks or []}
    # Un cas d'une seule fiche (`video_etrangere`) ne liste pas ses porteuses.
    ids = cas.preuves.get("track_ids") or [cas.track_id]
    cibles = [fiches[tid] for tid in ids if tid in fiches]
    if not cibles:
        raise LookupError("aucune fiche à qui retirer la vidéo")
    # Entiers seuls dans les listes IN (ID de base, pages Genius).
    pages = ",".join(str(int(t.genius_id)) for t in cibles if t.genius_id) or "NULL"
    fiches_cibles = ",".join(str(int(t.id)) for t in cibles)
    sources = ",".join(f"'{s}'" for s in _SOURCES_DUREE_VIDEO)
    with dm.engine.connect() as conn:
        liens = [
            dict(r)
            for r in conn.execute(
                text(
                    "SELECT track_id, video_id, url, kind, source, views, title, recherche, "
                    "duration, channel, channel_id "
                    "FROM track_videos WHERE video_id = :v AND track_id IN "
                    f"(SELECT id FROM tracks WHERE id IN ({fiches_cibles}) "
                    f"OR genius_id IN ({pages}))"
                ),
                {"v": vid},
            ).mappings()
        ]
        porteuses = ",".join(str(int(r["track_id"])) for r in liens) or "NULL"
        durees = [
            dict(r)
            for r in conn.execute(
                text(
                    "SELECT track_id, field, value, source, confidence, seen_at FROM observations "
                    f"WHERE track_id IN ({porteuses}) AND field = 'duration' "
                    f"AND source IN ({sources})"
                )
            ).mappings()
        ]
    principaux = []
    for t in cibles:
        if extract_video_id(t.youtube_url) == vid:
            principaux.append(
                {"track_id": t.id, "url": t.youtube_url, "source": t.youtube_url_source}
            )
            dm.clear_track_youtube_link(t.id)
            t.youtube_url = t.youtube_url_source = None
        memoriser_video_refusee(t, vid, origine=f"{PREFIXE_REGLE}{cas.detecteur}")
        dm.forget_track_video(t.id, vid)
        t.videos = [v for v in t.videos or [] if v.video_id != vid]
    gardee = fiches.get(cas.preuves.get("garder"))
    retiree = f"vidéo {vid} retirée de {', '.join(f'« {t.title} »' for t in cibles)}"
    return (
        f"{retiree}, gardée par « {gardee.title} »" if gardee else f"{retiree} — {cas.motif}"
    ), {
        "type": "videos",
        "video_id": vid,
        "track_ids": [t.id for t in cibles],
        "liens": liens,
        "observations": [
            {**o, "seen_at": str(o["seen_at"]) if o["seen_at"] else None} for o in durees
        ],
        "principaux": principaux,
    }


def _retablir_coupe(r: Retablissement) -> str:
    r.dm.retirer_duree_manuelle(r.track.id)
    r.dm.retirer_edition(r.track.id, r.annulation["label"])
    return f"Coupe de catalogue rétablie sur « {r.track.title} »"


def _retablir_video(r: Retablissement) -> str:
    from src.utils.corrections_fiches import oublier_video_refusee

    dm, annulation = r.dm, r.annulation
    vid = annulation["video_id"]
    fiches = {t.id: t for t in r.artiste.tracks or []}
    for tid in annulation["track_ids"]:
        if tid in fiches:
            oublier_video_refusee(fiches[tid], vid)
    if r.photo is not None:
        dm.reposer_photo(r.photo)
    else:
        _rejouer_les_videos(dm, annulation)
    return f"vidéo {vid} rétablie sur {len(annulation['track_ids'])} fiche(s)"


def _rejouer_les_videos(dm, annulation: dict) -> None:
    """Une annulation d'avant la photo : liens, mesures, vidéos principales."""
    from src.models.track import TrackVideo
    from src.utils.track_mapper import recherche_de_ligne

    for lien in annulation.get("liens") or []:
        dm.record_track_videos(
            lien["track_id"],
            [
                TrackVideo(
                    video_id=lien["video_id"],
                    url=lien["url"],
                    kind=lien["kind"],
                    source=lien["source"],
                    views=lien["views"],
                    title=lien["title"],
                    recherche=recherche_de_ligne(lien["recherche"]),
                    # Absente des annulations d'avant e62.
                    duration=lien.get("duration"),
                    # Absentes des annulations d'avant e63.
                    channel=lien.get("channel"),
                    channel_id=lien.get("channel_id"),
                )
            ],
        )
    dm.restaurer_observations(annulation.get("observations") or [])
    for p in annulation.get("principaux") or []:
        dm.update_track_youtube_url(p["track_id"], p["url"], p["source"])
