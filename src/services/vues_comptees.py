"""Quelles vidéos comptent leurs vues dans les streams YouTube Music d'une fiche
(décision utilisateur 2026-10-10).

Le lien posé sur la page Genius est une provenance PROTÉGÉE, mais ses
contributeurs y mettent parfois la vidéo où le morceau a été MONTRÉ, pas une
publication du morceau : la pub G-SHOCK (2,8 M de vues) liée au « Skit - Limits »
de Médine, dont la vraie piste fait 52 000 vues ; le podcast où Kanye dévoile
« NORTH'S SIDE » ; le sketch où OrelSan joue « Batfreestyle ». Mesuré : 205
liens Genius sur 6 250 ne nomment pas leur morceau, 258 M de vues.

Règle : une vidéo liée par Genius qui ne NOMME pas le morceau (le juge du
détecteur 🎬, `revue.video_nomme`) reste affichée, mais ses vues ne comptent pas
— sauf validation humaine : ✔️ dans la fiche (le lien passe en `manual`, une
autre provenance que celle-ci) ou « ✓ Normal » dans le panneau (verdict mémorisé
sur le cas 🎬 de cette vidéo). Les autres provenances ne sont pas concernées :
la chaîne de l'artiste et notre recherche (seuil 0,85) n'en produisent presque
pas (11 et 2, surtout des graphies — « BLKKK SKKKN HEAD »).

Une vidéo posée par la RECHERCHE (`search_auto`) compte tant que ce que la
recherche a vu en la posant (`TrackVideo.recherche`, e60 : titre, artistes,
disque du résultat) passe le score COURANT (`youtube_searcher.relevance_score`,
seuil de pose) — décision utilisateur 2026-10-20 (option A). Une règle de
rapprochement durcie ne rejugeait pas les liens déjà posés : Django « Chaos »
gardait le « Chaos » de Jango Jack. Réversible : la vidéo reste affichée, ses
vues cessent de compter ; ✔️ dans la fiche (le lien passe en `manual`) la fait
compter. Sans faits de pose (inconnus), on ne conclut pas : elle compte.
"""

from __future__ import annotations

from types import SimpleNamespace

from src.services.revue import cle_du_cas, video_nomme
from src.utils.contenants import video_de_disque

DETECTEUR = "video_etrangere"


def cles_validees(dm, artist_id: int) -> set[str]:
    """Les cas 🎬 marqués « ✓ Normal » pour cet artiste. « Indécidable » n'en est
    pas un : il ne fait pas compter les vues (B11, 2026-12-22)."""
    return {
        cle
        for (det, cle), v in dm.verdicts_revue(artist_id).items()
        if det == DETECTEUR and v["verdict"] == "normal"
    }


#: Catalogues lus par identifiant : témoins de la durée d'une vidéo trouvée
#: sous le titre d'une fiche absorbée (règle A).
CATALOGUES_TEMOINS = ("deezer", "spotify_web", "apple_music", "reccobeats")

#: Écart toléré entre la vidéo et un catalogue de la fiche (règle A).
ECART_DUREE_S = 2


#: Les groupes CONFIRMÉS d'un artiste, pour `fiche.groupes_artiste` : un groupe
#: apporte tous ses morceaux au membre, un collectif non (principe fondateur).
#: Partagé par le chargement des fiches, le verdict de la colonne et l'audit.
SQL_GROUPES = (
    "SELECT DISTINCT artist_id, related_name FROM artist_relations "
    "WHERE kind = 'member_of' AND formation = 'groupe' AND status = 'confirmed' "
    "AND related_name IS NOT NULL"
)


def _score_suffit(fiche, recherche: dict, titre: str, noms=None) -> bool:
    from src.config import YOUTUBE_CONFIDENCE_THRESHOLD
    from src.youtube.youtube_searcher import relevance_score

    if noms is None:
        noms = [
            n for n in (fiche.artist.name if fiche.artist else None, fiche.primary_artist_name) if n
        ]
    return any(
        relevance_score(
            recherche["titre"],
            recherche.get("artistes") or [],
            nom,
            titre,
            album=fiche.album,
            result_album=recherche.get("album"),
            artistes_connus=[
                *noms,
                *(n.strip() for n in (fiche.featured_artists or "").split(",")),
            ],
        )
        >= YOUTUBE_CONFIDENCE_THRESHOLD
        for nom in noms
    )


def duree_au_catalogue(fiche, duree: int | None) -> bool:
    """La durée de la vidéo est-elle à ± `ECART_DUREE_S` d'un catalogue de la
    fiche lu par identifiant (`CATALOGUES_TEMOINS`) ? `fiche.durations_observees` :
    `{source: secondes}` (une `Track`, ou la fiche légère de l'audit et du dépôt)."""
    if not duree:
        return False
    durees = fiche.durations_observees or {}
    return any(
        durees.get(s) and abs(int(durees[s]) - int(duree)) <= ECART_DUREE_S
        for s in CATALOGUES_TEMOINS
    )


def recherche_valide(fiche, recherche: dict | None, duree: int | None = None) -> bool:
    """Ce que la recherche a vu passe-t-il le score COURANT pour cette fiche ?
    Sous le nom de l'artiste de la fiche OU de son principal (la recherche
    d'un featuring se fait sous le principal, `artiste_de_recherche`).
    `fiche` : `title`, `album`, `artist.name`, `primary_artist_name`,
    `featured_artists` (les invités jugent un remixeur nommé, 2026-10-26).

    Règle A (décision utilisateur 2026-11-19) : une fiche qui en a ABSORBÉ une
    autre par une fusion consignée (`titres_absorbes`) garde ce que la
    recherche avait trouvé sous le titre de l'absorbée — la vidéo est jugée
    contre ce titre-là, et sa durée (`duree`) doit être à ± 2 s d'un catalogue
    de la fiche lu par identifiant (« Je vous passe le salam » dans « Salam » ;
    simulée : 26 vidéos, 24 rendues, 2 que la durée dément).

    Un GROUPE confirmé de l'artiste vaut son nom, à la même condition de durée
    (décision utilisateur 2026-12-22 : « Inaya » chez Soprano, l'audio de
    « Psy 4 De La Rime - Topic » était refusé, et son retrait par règle aurait
    valu aussi pour la ligne de Psy 4). `fiche.groupes_artiste` : `SQL_GROUPES`."""
    if not recherche:
        return True  # faits inconnus : on ne conclut pas
    if _score_suffit(fiche, recherche, fiche.title):
        return True
    if not duree_au_catalogue(fiche, duree):
        return False
    if fiche.groupes_artiste and _score_suffit(
        fiche, recherche, fiche.title, noms=fiche.groupes_artiste
    ):
        return True
    from src.utils.corrections_fiches import titres_absorbes

    return any(_score_suffit(fiche, recherche, t) for t in titres_absorbes(fiche))


def vue_comptee(
    fiche,
    video_id: str,
    titre: str | None,
    source: str | None,
    valides,
    recherche: dict | None = None,
    duree: int | None = None,
) -> bool:
    # Le disque ENTIER (« FULL EP ») n'est pas le morceau : compté une fois
    # au niveau de l'album (`streams_calculator.clips_doubles`), quelle que
    # soit la provenance du lien (2026-10-29).
    if video_de_disque(titre, fiche.album):
        return False
    if source == "search_auto":
        return recherche_valide(fiche, recherche, duree)
    if source != "genius_media" or not titre:
        return True  # titre inconnu : on ne conclut pas
    video = SimpleNamespace(title=titre, source=source)
    if video_nomme(fiche, video):
        return True
    return cle_du_cas(fiche, {"video_id": video_id, "titre": titre}) in valides


def videos_exclues(fiche, videos, valides) -> set[str]:
    """`video_id` des vidéos de `fiche` dont les vues ne comptent pas.
    `videos` : objets à `video_id`, `title`, `source`, `recherche`, `duration`
    (`TrackVideo`)."""
    return {
        v.video_id
        for v in videos
        if v.video_id
        and not vue_comptee(fiche, v.video_id, v.title, v.source, valides, v.recherche, v.duration)
    }


def apres_verdict(dm, cas) -> None:
    """« ✓ Normal » (ou son annulation) sur un cas 🎬 change ce qui compte : le
    total de la fiche suit tout de suite, sans attendre le prochain run YTM.
    Seulement si la vidéo a des vues mesurées — sinon rien ne change, et un
    recalcul viderait un total ancien qu'aucune vidéo mesurée n'explique."""
    if cas.detecteur == DETECTEUR and cas.track_id and cas.preuves.get("impact"):
        dm.recalculer_vues_ytm(cas.track_id)
