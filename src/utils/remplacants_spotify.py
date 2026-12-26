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

Sans remplaçant par l'ISRC, l'ID se cherche parmi les pistes de l'album de la fiche
(validé par l'utilisateur le 2026-12-26) : même titre, même durée, même compteur. *The
Life of Pablo* porte deux « Fade » : 19,5 M et 199 s, la suite de l'ancien, et 284 M en
194 s, une autre version. Rien trouvé : le compteur reste, l'ID mort est constaté.
"""

from collections.abc import Callable
from datetime import datetime

from src.utils.logger import get_logger
from src.utils.seuils_durees import MEME_FICHIER_S
from src.utils.title_matching import normalize_title, strip_featuring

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


def _poser(dm, t, sid: str, source: str, compteur: int, duree) -> bool:
    from src.utils.corrections_fiches import ids_refuses

    if sid in ids_refuses(t):
        return False
    dm.update_track_spotify_id(t.id, sid, source=source)
    if not dm.changer_id_spotify_principal(t.id, sid):
        return False
    t.spotify_id = sid
    lu_le = datetime.now()
    dm.record_spotify_streams(t.id, compteur, "spotify_web", lu_le)
    if duree:
        # Celle de l'ancien ID restait (« Fœtus » : 270 s pour 295, 2026-12-26).
        dm.record_duration_observation(t.id, duree, "spotify_web", lu_le)
    return True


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
        if not _poser(dm, t, sid, SOURCE_ISRC, compteurs[sid], durees.get(sid)):
            continue
        remplaces += 1
        logger.info(
            f"🔁 « {t.title} » : l'ID Spotify {ancien} n'est plus servi, {sid} (même ISRC) "
            f"le remplace, {compteurs[sid]:,} streams"
        )
    return remplaces


def suite_sur_l_album(fiche, album: dict, ancien: tuple[int | None, float | None], pris) -> list:
    """PUR. Les pistes de `album` qui sont la suite de l'ID mort de `fiche` : même titre,
    même durée, et le compteur de l'ancien (sans lui, un compteur qui ne recule pas).
    `ancien` : (compteur, durée) lus sur l'ID mort ; `pris(sid)` : ID d'une autre fiche."""
    compteur, duree = ancien
    durees, compteurs = album.get("durations") or {}, album.get("playcounts") or {}
    cle = normalize_title(strip_featuring(fiche.title or ""))
    suites = []
    for sid, titre in album.get("tracks") or []:
        lu = compteurs.get(sid)
        if sid == fiche.spotify_id or not lu or not duree or not durees.get(sid) or pris(sid):
            continue
        if normalize_title(strip_featuring(titre or "")) != cle:
            continue
        if abs(durees[sid] - duree) > MEME_FICHIER_S:
            continue
        if compteur:
            suite = abs(lu - compteur) <= RECUL_ADMIS * max(lu, compteur)
        else:
            suite = lu >= (fiche.streams.spotify_streams or 0) * (1 - RECUL_ADMIS)
        if suite:
            suites.append(sid)
    return suites


async def _lire_les_albums(scraper, ids: list[str], budget: int, result: dict, arret) -> dict:
    """`{ID d'album: page}` (None : Spotify ne sert plus l'album), dans la limite du budget."""
    albums = {}
    if ids and budget > 0:
        async with scraper.session() as sess:
            for album_id in ids[:budget]:
                if arret and arret():
                    break
                albums[album_id] = await scraper.afetch_album(sess, album_id)
                result["pages"] += 1
    return albums


def remplacer_par_l_album(artist, dm, scraper, result: dict, *, budget: int, arret=None) -> int:
    """Cherche sur l'album de la fiche la suite des ID que Spotify ne sert plus
    (`result["ids_morts"]`), et constate ceux que rien ne remplace. Rend le nombre de
    fiches passées au nouvel ID."""
    from src.concurrency import async_loop
    from src.observability.repository import CLE_ID_SPOTIFY_MORT, SourceUsageRepository
    from src.utils.corrections_fiches import ids_refuses
    from src.utils.peremption import sans_compteur_perime
    from src.utils.photo_fiches import avec_les_soeurs
    from src.utils.spotify_identity import valider_identite

    morts = result["ids_morts"]
    depot = SourceUsageRepository(dm.engine)
    constats = depot.dates_absences(CLE_ID_SPOTIFY_MORT)
    fiches = [
        t
        for t in dm.get_artist_tracks(artist.id)
        if t.spotify_id in morts and sans_compteur_perime(constats.get(t.id), t.release_date)
    ]
    if not fiches:
        return 0
    albums_de = {t.id: dm.albums_spotify_de_la_fiche(t.id) for t in fiches}
    file = list(dict.fromkeys(a for ids in albums_de.values() for a in ids))
    lus = async_loop.run_sync(_lire_les_albums(scraper, file, budget, result, arret))
    id_map = dm.get_track_ids_by_spotify_id()
    with dm.engine.connect() as conn:
        familles = {t.id: set(avec_les_soeurs(conn, [t.id])) for t in fiches}
    remplaces, sans_suite = 0, []
    for t in fiches:
        if any(a not in lus for a in albums_de[t.id]):
            continue  # hors budget ou arrêt : au prochain run, rien n'est constaté
        siennes, refuses = familles[t.id], ids_refuses(t)

        def pris(sid, siennes=siennes, refuses=refuses):
            return sid in refuses or any(tid not in siennes for tid, _ in id_map.get(sid) or [])

        ancien = t.spotify_id
        suites = {
            sid: lus[a]
            for a in albums_de[t.id]
            if lus[a]
            for sid in suite_sur_l_album(t, lus[a], morts[ancien], pris)
        }
        if len(suites) == 1:
            ((sid, album),) = suites.items()
            compteur, duree = album["playcounts"][sid], album["durations"][sid]
            vue = {"name": dict(album["tracks"])[sid], "artists": [artist.name], "duration": duree}
            if valider_identite(t, sid, lambda _sid, v=vue: v) and _poser(
                dm, t, sid, "spotify_web", compteur, duree
            ):
                remplaces += 1
                logger.info(
                    f"🔁 « {t.title} » : l'ID Spotify {ancien} n'est plus servi, {sid} (même "
                    f"piste de l'album) le remplace, {compteur:,} streams"
                )
                continue
        sans_suite.append(t)
        logger.info(f"« {t.title} » : l'ID Spotify {ancien} n'est plus servi, rien ne le remplace")
    maintenant = datetime.now()
    depot.constater_absences(CLE_ID_SPOTIFY_MORT, [(t.id, maintenant) for t in sans_suite])
    return remplaces
