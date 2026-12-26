"""Un ID Spotify que Spotify ne sert plus se fait remplacer par la parution d'aujourd'hui
(demande utilisateur, 2026-12-25), comme un clip au lien mort (`update_ytmusic`).

Un disque retiré puis remis en ligne change d'ID de piste : l'ancien répond « piste
injouable », sans compteur, et la fiche gardait un chiffre figé (Vald et Damso
« Vitrine », 61 M ; Logic « 44 Bars », 155 M) ou aucun. L'ISRC, lui, ne change pas :
ReccoBeats en rend tous les pressings, et Spotify montre sous le nouvel ID le compteur
de l'enregistrement, ancienne parution comprise.

L'ancien ID et ses lectures restent à la fiche : il était juste. Trois gardes sur le
nouveau : le gate d'identité (`valider_par_isrc`), un compteur lu, et un compteur qui ne
recule pas (Youssoupha « Spectre » : 81 644 sous le même ISRC contre 2,08 M, c'est un
autre upload, pas la suite de l'ancien).
"""

from collections.abc import Callable
from datetime import datetime

from src.utils.logger import get_logger

logger = get_logger(__name__)

#: Pressings essayés par ISRC, le plus populaire d'abord.
CANDIDATS_MAX = 3
#: Un compteur lu à la même date bouge d'une source à l'autre, jamais de plus.
RECUL_ADMIS = 0.02


def candidats(fiches, par_isrc: dict[str, list[str]], bloques, id_map: dict) -> dict:
    """PUR. `{track_id: [ID à essayer]}` : ni un ID bloqué, ni un ID refusé à la
    fiche, ni celui d'une fiche d'un autre enregistrement."""
    from src.utils.corrections_fiches import ids_refuses

    rendu = {}
    lignes = {t.id for t in fiches}
    for t in fiches:
        refuses = ids_refuses(t)
        essais = [
            sid
            for sid in par_isrc.get((t.isrc or "").upper(), [])
            if sid not in bloques
            and sid not in refuses
            and not [tid for tid, _ in id_map.get(sid) or [] if tid not in lignes]
        ]
        if essais:
            rendu[t.id] = essais[:CANDIDATS_MAX]
    return rendu


def retenu(fiche, essais: list[str], compteurs: dict[str, int], gate: Callable) -> str | None:
    """Le premier essai à compteur lu, qui ne recule pas, et que le gate accepte."""
    connu = fiche.streams.spotify_streams or 0
    for sid in essais:
        lu = compteurs.get(sid)
        if not lu:
            continue
        if lu < connu * (1 - RECUL_ADMIS):
            logger.info(
                f"« {fiche.title} » : {sid} a le même ISRC mais {lu:,} streams contre "
                f"{connu:,} — un autre upload, l'ancien compteur reste"
            )
            continue
        if gate(fiche, sid):
            return sid
    return None


async def _lire_les_pages(
    scraper, essais: list[str], budget: int, result: dict, arret
) -> tuple[dict[str, int], dict[str, float]]:
    """({ID: compteur}, {ID: durée}) des pressings essayés."""
    compteurs: dict[str, int] = {}
    durees: dict[str, float] = {}
    async with scraper.session() as sess:
        for sid in essais[: max(budget, 0)]:
            if arret and arret():
                break
            data = await scraper.afetch_track(sess, sid)
            result["pages"] += 1
            if data and not data.get("indisponible") and data["playcounts"].get(sid):
                compteurs[sid] = data["playcounts"][sid]
                durees |= data.get("durations") or {}
    return compteurs, durees


def remplacer_ids_bloques(
    artist, dm, scraper, result: dict, *, budget: int, arret=None, client=None, gate=None
) -> int:
    """Cherche la parution d'aujourd'hui des ID bloqués que la passe vient de lire
    (`result["ids_bloques"]`). Rend le nombre de fiches passées au nouvel ID."""
    from src.concurrency import async_loop
    from src.utils.spotify_identity import SOURCE_ISRC, valider_par_isrc

    bloques = result["ids_bloques"]
    fiches = [t for t in dm.get_artist_tracks(artist.id) if t.spotify_id in bloques and t.isrc]
    if not fiches or budget <= 0:
        return 0
    if client is None:
        from src.api.reccobeats_api import ReccoBeatsIntegratedClient

        client = ReccoBeatsIntegratedClient()
    # Le cache ne garde qu'un pressing par ISRC, souvent celui qui est bloqué.
    par_isrc = client.spotify_ids_par_isrc({t.isrc for t in fiches}, relire=True)
    essais = candidats(fiches, par_isrc, bloques, dm.get_track_ids_by_spotify_id())
    if not essais:
        return 0
    file = list(dict.fromkeys(sid for sids in essais.values() for sid in sids))
    compteurs, durees = async_loop.run_sync(_lire_les_pages(scraper, file, budget, result, arret))
    remplaces = 0
    for t in fiches:
        sid = retenu(t, essais.get(t.id, []), compteurs, gate or valider_par_isrc)
        if sid is None:
            continue
        ancien = t.spotify_id
        dm.update_track_spotify_id(t.id, sid, source=SOURCE_ISRC)
        if not dm.changer_id_spotify_principal(t.id, sid):
            continue
        t.spotify_id = sid
        lu_le = datetime.now()
        dm.record_spotify_streams(t.id, compteurs[sid], "spotify_web", lu_le)
        if durees.get(sid):
            # Celle de l'ancien ID restait (« Fœtus » : 270 s pour 295, 2026-12-26).
            dm.record_duration_observation(t.id, durees[sid], "spotify_web", lu_le)
        remplaces += 1
        logger.info(
            f"🔁 « {t.title} » : l'ID Spotify {ancien} n'est plus servi, {sid} (même ISRC) "
            f"le remplace, {compteurs[sid]:,} streams"
        )
    return remplaces
