"""Streams Spotify lus sur open.spotify.com — le repli quand Kworb est muet.

Kworb ne couvre pas tous les artistes : page absente = artiste sans aucun stream,
définitivement (`update_kworb._scrape_validated`). Ce module comble ce trou, et
apporte au passage les **auditeurs mensuels**, dont la colonne existait depuis
toujours sans que rien ne l'écrive.

La voie normale est celle des requêtes internes du lecteur web
(`spotify_pathfinder_scraper`, 2026-11-20). Ce qui suit décrit le REPLI, la page
ouverte dans un navigateur (mesuré en session live le 2026-09-04) :

  · **une page par morceau** — aucune page Spotify ne rend les compteurs d'un
    album d'un coup, la page album n'en affiche aucun ;
  · **mais chaque page en rend jusqu'à 16** (le morceau + 5 recommandés + 10
    titres populaires) → chaque visite est une RÉCOLTE, et la file raccourcit
    d'elle-même ;
  · d'où un crawl **hiérarchisé, plafonné et reprenable** : la page artiste
    d'abord (auditeurs mensuels + top 10 pour une seule page), puis les pages
    titre par ordre de péremption, sous plafond.

Trois règles encadrent la récolte, sans lesquelles elle fabrique des faux :

  1. **Attribution par ID Spotify uniquement**, jamais par le nom affiché — mais
     sur TOUTE la base : les recommandations d'une page sont pleines de
     collaborateurs, et sur un corpus de rap français c'est loin d'être marginal.
  2. **Ce module ne décide RIEN de ce qui atterrit en colonne.** Il déclare ce
     que Spotify a montré ; l'arbitrage entre sources appartient à
     `reconcile_spotify_streams`, appliqué par le repository. C'est ce qui rend
     la récolte croisée sûre — noter le morceau d'un autre artiste ne risque pas
     d'écraser une valeur dont on ignore ici la fraîcheur — et ce qui rend
     l'ordre des deux passes sans effet sur le résultat.
  3. **Gate d'identité avant toute écriture.** Le projet a déjà écrit les streams
     de Limsa d'Aulnay sur Isha (2026-07-02) et des auditeurs mensuels sur un
     mauvais canal (E8) — ces derniers n'étant même pas purgeables après coup.
"""

import json
from datetime import datetime, timedelta

from src.concurrency import async_loop
from src.config import settings
from src.scrapers.crawl4ai_scraper_base import ChronoPages, CrawlAIScraperBase
from src.scrapers.spotify_pathfinder_scraper import (
    PART_MIN_DE_L_ARTISTE,
    chemin_pris,
    part_de_l_artiste,
    plafonds,
    scraper_des_streams,
    trouve_l_album_par_piste,
)
from src.utils.compteurs_partages import compteurs_sans_doublon, jumeaux
from src.utils.logger import get_logger
from src.utils.remplacants_spotify import remplacer_ids_bloques
from src.utils.title_matching import base_album_key, normalize_title

logger = get_logger(__name__)

#: Provenance écrite dans les observations. Même `field` que Kworb
#: (`spotify_streams`), source différente : la clé d'upsert étant
#: `(track_id, field, source)`, les deux coexistent et deviennent comparables.
_SOURCE = "spotify_web"

#: La passe des albums s'arrête après autant d'albums refusés DE SUITE faute de
#: budget (2026-11-10). Chaque refus coûte la page de l'album, relue au run
#: suivant : en fin de budget, dix albums de suite étaient ouverts pour rien
#: (Kery James, ~90 s). Trois et non un : un single ou un album déjà récolté
#: passe encore après un gros album refusé (« La sans pitax », même journal).
_REFUS_DE_BUDGET_DE_SUITE = 3


def _parse_seen_at(raw) -> datetime | None:
    """`seen_at` d'une observation — rendu BRUT par le repository (string ou
    datetime selon le chemin d'écriture). Illisible ⇒ traité comme périmé :
    mieux vaut repayer une page que sauter un morceau sur une date douteuse."""
    if isinstance(raw, datetime):
        return raw
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw))
    except ValueError:
        return None


def _is_fresh(raw, now: datetime, max_age_days: int) -> bool:
    seen = _parse_seen_at(raw)
    return seen is not None and (now - seen) < timedelta(days=max_age_days)


class _ConstatsSansCompteur:
    """Les pages titre lues SANS compteur (`CLE_SANS_COMPTEUR`, 2026-11-15) :
    Spotify n'affiche pas un petit compteur. Une page constatée n'est rouverte
    par les files (sans stream, péremption) qu'à l'expiration du constat, selon
    l'âge de la sortie (`peremption.sans_compteur_perime`) ; une fiche NOMMÉE est
    toujours relue. Sans moteur (faux des tests), rien n'est lu ni écrit."""

    def __init__(self, data_manager, now: datetime):
        from src.observability.repository import CLE_SANS_COMPTEUR, SourceUsageRepository

        self._cle = CLE_SANS_COMPTEUR
        self._now = now
        try:
            engine = data_manager.engine
        except AttributeError:
            engine = None
        self._depot = SourceUsageRepository(engine) if engine is not None else None
        self._dates = self._depot.dates_absences(self._cle) if self._depot else {}
        #: Les ID que Spotify ne sert plus et sans compteur (`remplacants_spotify`).
        self.bloques: set[str] = set()

    def tait(self, track) -> bool:
        """Le constat de `track` vaut encore : ne pas rouvrir sa page."""
        from src.utils.peremption import sans_compteur_perime

        vu = self._dates.get(track.id)
        return vu is not None and not sans_compteur_perime(vu, track.release_date, self._now)

    def noter(self, spotify_id: str, data: dict, id_map: dict) -> None:
        """Pose le constat sur les fiches de `spotify_id` si la page n'a pas de
        compteur pour lui, le lève si elle en a un."""
        if data and data.get("indisponible") and data.get("sans_compteur"):
            self.bloques.add(spotify_id)
        if self._depot is None or not data:
            return
        fiches = [tid for tid, _aid in id_map.get(spotify_id) or []]
        if not fiches:
            return
        if spotify_id in (data.get("playcounts") or {}):
            self._depot.constater_absences(self._cle, [], fiches)
        elif data.get("sans_compteur"):
            self._depot.constater_absences(self._cle, [(tid, self._now) for tid in fiches])


def _identity_ok(page_name: str | None, artist_name: str) -> bool:
    """Le nom porté par la page Spotify est-il bien le nôtre ?

    Délègue à `update_kworb._names_match` — LE garde-fou d'identité du projet,
    corrigé le 2026-09-04 (l'inclusion ne compte qu'en mots entiers : « SCH »
    n'est plus accepté dans « ScHoolboy Q »). Le réimplémenter ici serait la
    faute déjà commise deux fois : deux copies d'un matcher, dont une seule
    reçoit le correctif suivant.
    """
    from src.utils.update_kworb import _names_match

    return _names_match(page_name, artist_name)


class _Jumeaux:
    """Les compteurs que Spotify semble partager se lisent ENSEMBLE : dès que
    l'un est lu, l'autre l'est juste après, même frais
    (`compteurs_partages.jumeaux`, 2026-12-24). Une lecture par jumeau et par
    run, sous le plafond du run."""

    def __init__(
        self, sess, scraper, artist, data_manager, id_map, releves, stop, result, constats
    ):
        fiches = data_manager.get_artist_tracks(artist.id)
        self._liens = jumeaux(
            fiches, data_manager.lectures_web_par_id([t.spotify_id for t in fiches])
        )
        self._sess, self._scraper = sess, scraper
        self._artist, self._dm, self._id_map = artist, data_manager, id_map
        self._releves, self._stop, self._result = releves, stop, result
        self._constats = constats
        self._tentes: set[str] = set()

    async def suivre(self, lus) -> int:
        """Lit les jumeaux des ID `lus` que ce run n'a pas encore lus. Rend le
        nombre de lectures faites (elles comptent au budget de l'appelant)."""
        file = [j for sid in list(lus) for j in sorted(self._liens.get(sid, ()))]
        faites = 0
        for sid in dict.fromkeys(file):
            if sid in self._releves or sid in self._tentes:
                continue
            if self._result["pages"] >= plafonds(self._scraper).par_run:
                break
            if self._stop and self._stop():
                break
            self._tentes.add(sid)
            data = await self._scraper.afetch_track(self._sess, sid)
            faites += 1
            self._result["pages"] += 1
            self._result["jumeaux"] += 1
            if not data:
                continue
            self._constats.noter(sid, data, self._id_map)
            _record(
                data["playcounts"],
                self._artist,
                self._dm,
                self._id_map,
                self._releves,
                self._result,
            )
            _declarer_durees(data.get("durations"), self._dm, self._id_map, self._result)
        return faites


def resultat_vide() -> dict:
    """Le résumé d'une passe, avant toute lecture."""
    return {
        "recorded": 0,  # morceaux de CET artiste observés
        "harvested_foreign": 0,  # récoltés au passage, autres artistes
        "unknown_ids": 0,  # vus sur les pages, inconnus de la base
        "albums_totalises": 0,  # totaux RÉELS écrits (toutes pistes)
        "durees": 0,  # durées déclarées `spotify_web` (lot 4), par ID
        "ids_resolus": 0,  # fiches sans ID retrouvées sur une page album (6B)
        "sans_stream": 0,  # pages titre des morceaux à ID sans stream (6C)
        "ids_bloques": [],  # ID que Spotify ne sert plus, lus sans compteur
        "ids_remplaces": 0,  # dont remplacés par la parution d'aujourd'hui (même ISRC)
        "jumeaux": 0,  # lectures d'un compteur partagé, avec celui de sa paire
        "pages": 0,
        # Ce que le PLAFOND a laissé (2026-12-22) : l'étape n'est pas complète.
        "non_lus": 0,  # morceaux
        "albums_reportes": 0,  # totaux d'album
        "monthly_listeners": None,
        "artist_name": None,
        "spotify_artist_id": None,
        "aborted": None,
    }


def update_spotify_streams(
    artist,
    data_manager,
    scraper=None,
    stop_requested=None,
    full_crawl: bool = True,
    fiches=None,
) -> dict:
    """Scrape open.spotify.com et met à jour streams et auditeurs mensuels.

    Args:
        artist: objet Artist (`id`, `name`, `spotify_id`).
        data_manager: instance de DataManager.
        scraper: scraper injecté (tests / provider) ; sinon `scraper_des_streams()`.
        stop_requested: callable testé ENTRE deux morceaux (jamais au milieu
            d'une écriture), pour une fermeture propre du worker.
        full_crawl: à False, SEULE la page artiste est ouverte — auditeurs
            mensuels et top 10, pour UNE page. Les passes par morceau et par
            album, qui coûtent une page chacune, sont sautées. C'est le mode
            qu'on peut se permettre à chaque run.
        fiches: ID de base NOMMÉS par l'appelant (`--fiches`). La page artiste,
            puis la page titre de ces seules fiches, fraîches ou non ; ni file
            par péremption, ni passe des albums.

    Returns:
        dict résumé {recorded, harvested_foreign, unknown_ids, pages,
                     monthly_listeners, artist_name, spotify_artist_id, aborted}
    """
    result = resultat_vide()

    spotify_artist_id = _resolve_artist_id(artist, data_manager, result)
    if not spotify_artist_id:
        if not any(t.spotify_id for t in data_manager.get_artist_tracks(artist.id)):
            return result
        # Sans profil (2026-12-18) : un collectif dont Spotify range les
        # morceaux sous les profils de ses membres (75e Session) n'a pas de
        # page artiste, mais ses fiches ont des ID, jugés par l'étape Identité.
        # Leurs pages titre se lisent seules : ni auditeurs, ni albums.
        result["aborted"] = None
        logger.warning(
            f"Spotify web : pas de profil pour '{artist.name}' — pages titre de "
            f"ses fiches seules (ni auditeurs, ni albums)"
        )
    result["spotify_artist_id"] = spotify_artist_id

    own_scraper = scraper is None
    scraper = scraper or scraper_des_streams()
    # Temps par type de page et par phase (2026-10-31) : un VRAI scraper
    # seulement, les faux des tests n'en ont pas.
    chronometre = isinstance(scraper, CrawlAIScraperBase)
    if chronometre:
        scraper.chrono = ChronoPages()
    try:
        async_loop.run_sync(
            _crawl(
                artist,
                data_manager,
                scraper,
                spotify_artist_id,
                stop_requested,
                result,
                full_crawl,
                fiches,
            )
        )
        if result["ids_bloques"]:
            result["ids_remplaces"] = remplacer_ids_bloques(
                artist,
                data_manager,
                scraper,
                result,
                budget=plafonds(scraper).par_run - result["pages"],
                arret=stop_requested,
            )
        result["ids_bloques"] = sorted(result["ids_bloques"])
        return result
    finally:
        result.update(chemin_pris(scraper, result["pages"]))
        if result["replis"] or result["bascule"]:
            logger.warning(
                f"Spotify '{artist.name}' : {result['replis']} page(s) ouverte(s) en repli"
                + (
                    " — bascule sur les pages après des échecs de suite"
                    if result["bascule"]
                    else ""
                )
            )
        if chronometre:
            result["chrono"] = scraper.chrono.resume()
            for ligne in result["chrono"]:
                logger.info(f"⏱️ Pages Spotify — {ligne}")
        if own_scraper:
            scraper.close()


def _resolve_artist_id(artist, data_manager, result: dict) -> str | None:
    """ID artiste Spotify — CONSOMMÉ, jamais voté ici (② de l'étape Identité,
    2026-09-28 : seule l'étape Identité produit l'identité d'artiste)."""
    if artist.spotify_id:
        return artist.spotify_id
    result["aborted"] = "aucun ID artiste Spotify — lancer l'étape Identité"
    result["sans_identite"] = True
    logger.warning(f"Spotify web : pas d'ID artiste pour '{artist.name}' — étape Identité d'abord")
    return None


async def _crawl(
    artist,
    data_manager,
    scraper,
    spotify_artist_id: str | None,
    stop_requested,
    result: dict,
    full_crawl: bool = True,
    fiches=None,
) -> dict:
    """Les deux passes, sous UNE session navigateur.

    Une session au lieu d'un contexte par page : `acrawl_page` relance un
    navigateur à chaque appel, ce qui sur trois cents morceaux ferait trois cents
    lancements.
    """
    now = datetime.now()
    id_map = data_manager.get_track_ids_by_spotify_id()
    seen_dates = data_manager.get_stream_observation_dates(_SOURCE)
    # Carte des compteurs vus PENDANT ce run. C'est un dict et non un set :
    # le total d'un album se somme sur ses pistes, y compris celles qui ne
    # sont pas en base (un album commun en contient toujours).
    releves: dict[str, int] = {}
    constats = _ConstatsSansCompteur(data_manager, now)
    result["ids_bloques"] = constats.bloques

    async with scraper.session() as sess:
        paires = _Jumeaux(
            sess,
            scraper,
            artist,
            data_manager,
            id_map,
            releves,
            stop_requested,
            result,
            constats,
        )
        if not spotify_artist_id:
            # Sans profil : les fiches nommées, sinon celles à ID sans stream.
            if fiches is not None:
                await _visiter_fiches(
                    sess,
                    scraper,
                    artist,
                    data_manager,
                    id_map,
                    fiches,
                    releves,
                    stop_requested,
                    result,
                    constats,
                    paires,
                )
            else:
                await _visiter_sans_stream(
                    sess,
                    scraper,
                    artist,
                    data_manager,
                    id_map,
                    seen_dates,
                    now,
                    releves,
                    stop_requested,
                    result,
                    constats,
                    paires,
                )
            return result

        # ── Passe A : la page artiste (une seule page, toujours) ─────────────
        page = await scraper.afetch_artist(sess, spotify_artist_id)
        result["pages"] += 1
        if not page:
            result["aborted"] = "page artiste illisible"
            return result

        if not _identity_ok(page["name"], artist.name):
            result["aborted"] = f"page Spotify = '{page['name']}' ≠ '{artist.name}'"
            logger.error(
                f"🚨 {result['aborted']} — ID artiste erroné ? "
                f"AUCUNE écriture (streams comme auditeurs mensuels)"
            )
            return result
        result["artist_name"] = page["name"]

        if page["monthly_listeners"] is not None:
            data_manager.update_artist_monthly_listeners(
                artist.id, spotify_listeners=page["monthly_listeners"]
            )
            result["monthly_listeners"] = page["monthly_listeners"]

        _record(page["playcounts"], artist, data_manager, id_map, releves, result)
        await paires.suivre(releves)

        if fiches is not None:
            # Des fiches NOMMÉES (2026-11-10) : leurs pages, rien d'autre. Sans
            # cela, un run d'UNE fiche ouvrait 120 pages (file par péremption,
            # puis les albums) : 20 min au lieu d'une vingtaine de secondes.
            await _visiter_fiches(
                sess,
                scraper,
                artist,
                data_manager,
                id_map,
                fiches,
                releves,
                stop_requested,
                result,
                constats,
                paires,
            )
            return result

        if not full_crawl:
            # 6C : sauf les morceaux à ID Spotify SANS AUCUN stream — sous le
            # plancher Kworb (100 000), seule leur page titre en donne un. Sans
            # cette passe ils restaient à zéro tant qu'on ne cochait pas le crawl
            # complet (881 mesurés le 2026-09-23).
            await _visiter_sans_stream(
                sess,
                scraper,
                artist,
                data_manager,
                id_map,
                seen_dates,
                now,
                releves,
                stop_requested,
                result,
                constats,
                paires,
            )
            # Mode léger : la page artiste seule. Elle rend déjà les auditeurs
            # mensuels — que Kworb ne donne pas du tout — et le top 10, soit
            # justement les morceaux que Kworb couvre le mieux, donc la
            # comparaison des deux sources. Tout le reste se paie une page par
            # morceau : c'est un choix, pas un défaut.
            logger.info(f"Spotify web '{artist.name}' : page artiste seule (mode léger)")
            return result

        # ── Passe B : les pages titre, par péremption, sous plafond ──────────
        queue = _build_queue(artist, data_manager, seen_dates, now, releves, constats.tait)
        budget = plafonds(scraper).par_run - result["pages"]
        logger.info(
            f"Spotify web '{artist.name}' : {len(queue)} morceau(x) à visiter, "
            f"plafond {max(budget, 0)} page(s)"
        )
        for i, spotify_id in enumerate(queue):
            if budget <= 0:
                _noter_non_lus(result, artist, queue[i:], releves)
                break
            if stop_requested and stop_requested():
                logger.info("Arrêt demandé — interruption entre deux morceaux")
                break
            if spotify_id in releves:
                continue  # déjà récolté sur une page précédente : page économisée

            data = await scraper.afetch_track(sess, spotify_id)
            budget -= 1
            result["pages"] += 1
            if not data:
                continue
            constats.noter(spotify_id, data, id_map)
            _record(data["playcounts"], artist, data_manager, id_map, releves, result)
            _declarer_durees(data.get("durations"), data_manager, id_map, result)
            budget -= await paires.suivre([spotify_id, *data["playcounts"]])

        # ── Passe C : les totaux d'album ────────────────────────────────
        budget = await _totaliser_albums(
            sess,
            scraper,
            artist,
            data_manager,
            page["albums"],
            releves,
            budget,
            stop_requested,
            result,
            id_map=id_map,
        )
        await paires.suivre(releves)

    return result


def file_sans_stream(
    tracks, seen_dates: dict, now: datetime, releves: dict, tait=None
) -> list[str]:
    """PUR. IDs Spotify des morceaux SANS AUCUN stream (colonne vide), non
    observés récemment par `spotify_web` : un morceau déjà vu à zéro ou
    illisible n'est pas revisité à chaque run. `tait(track)` vrai = page lue
    sans compteur, constat encore valable (`_ConstatsSansCompteur`)."""
    max_age = settings.spotify_web_freshness_days
    return [
        t.spotify_id
        for t in tracks
        if t.spotify_id
        and not t.streams.spotify_streams
        and t.spotify_id not in releves
        and not _is_fresh(seen_dates.get(t.id), now, max_age)
        and not (tait and tait(t))
    ]


def _noter_non_lus(result: dict, artist, reste, releves) -> None:
    """Les morceaux que le plafond laisse : comptés au résultat, que l'étape
    signale. Une simple ligne d'INFO laissait l'étape se dire complète (Future,
    2026-12-04 : 359 lus sur 1 035)."""
    non_lus = len({sid for sid in reste if sid not in releves})
    if non_lus:
        result["non_lus"] += non_lus
        logger.warning(
            f"Spotify '{artist.name}' : plafond de lectures atteint — {non_lus} morceau(x) "
            "non lu(s), au prochain run"
        )


async def _visiter_sans_stream(
    sess,
    scraper,
    artist,
    data_manager,
    id_map,
    seen_dates,
    now,
    releves,
    stop_requested,
    result,
    constats=None,
    paires=None,
) -> None:
    tait = constats.tait if constats else None
    entiere = file_sans_stream(
        data_manager.get_artist_tracks(artist.id), seen_dates, now, releves, tait
    )
    maximum = plafonds(scraper).sans_stream
    file = entiere[:maximum]
    if file:
        logger.info(f"Spotify web '{artist.name}' : {len(file)} morceau(x) à ID sans stream")
    for spotify_id in file:
        if stop_requested and stop_requested():
            break
        if spotify_id in releves:
            continue
        data = await scraper.afetch_track(sess, spotify_id)
        result["pages"] += 1
        result["sans_stream"] += 1
        if not data:
            continue
        if constats:
            constats.noter(spotify_id, data, id_map)
        _record(data["playcounts"], artist, data_manager, id_map, releves, result)
        _declarer_durees(data.get("durations"), data_manager, id_map, result)
        if paires:
            await paires.suivre([spotify_id, *data["playcounts"]])
    _noter_non_lus(result, artist, entiere[maximum:], releves)


async def _visiter_fiches(
    sess,
    scraper,
    artist,
    data_manager,
    id_map,
    fiches,
    releves,
    stop_requested,
    result,
    constats=None,
    paires=None,
) -> None:
    """La page titre de chaque fiche nommée, par son ID PRINCIPAL. Pas de
    filtre de fraîcheur : qui nomme une fiche veut la relire. La page est
    ouverte même si la page artiste a déjà rendu son compteur — elle seule
    donne la durée. Le plafond de pages vaut ici aussi."""
    file = [
        t.spotify_id
        for t in data_manager.get_artist_tracks(artist.id)
        if t.id in fiches and t.spotify_id
    ]
    budget = plafonds(scraper).par_run - result["pages"]
    logger.info(
        f"Spotify web '{artist.name}' : {len(file)} fiche(s) nommée(s) à visiter "
        f"(sur {len(fiches)}), sans file ni passe des albums"
    )
    file = list(dict.fromkeys(file))
    for i, spotify_id in enumerate(file):
        if budget <= 0:
            # Nommée, une fiche se relit même si la page artiste a son compteur.
            _noter_non_lus(result, artist, file[i:], ())
            break
        if stop_requested and stop_requested():
            logger.info("Arrêt demandé — interruption entre deux morceaux")
            break
        data = await scraper.afetch_track(sess, spotify_id)
        budget -= 1
        result["pages"] += 1
        if not data:
            continue
        if constats:
            constats.noter(spotify_id, data, id_map)
        _record(data["playcounts"], artist, data_manager, id_map, releves, result)
        _declarer_durees(data.get("durations"), data_manager, id_map, result)
        if paires:
            budget -= await paires.suivre([spotify_id, *data["playcounts"]])


def _build_queue(
    artist, data_manager, seen_dates: dict, now: datetime, releves: dict, tait=None
) -> list[str]:
    """Morceaux de l'artiste à visiter, du plus périmé au moins.

    Sont écartés : ceux sans ID Spotify (rien à ouvrir) et ceux dont
    l'observation est encore fraîche — **quel que soit le run qui l'a écrite**.
    Sur une base où les artistes se croisent, chaque run allège donc les suivants.

    Rien n'est écarté au motif qu'une autre source a la donnée : c'est
    l'arbitrage qui tranche, et une observation Spotify garde sa valeur de
    comparaison même quand Kworb gagne la colonne.
    """
    max_age = settings.spotify_web_freshness_days
    candidates = []
    for track in data_manager.get_artist_tracks(artist.id):
        if not track.spotify_id or track.spotify_id in releves:
            continue
        raw = seen_dates.get(track.id)
        if _is_fresh(raw, now, max_age):
            continue
        if tait and tait(track):
            continue  # lue sans compteur, constat encore valable (2026-11-15)
        # Sans AUCUN compteur d'abord (2026-10-10 : chez Kanye, le budget de
        # pages s'épuisait sur des morceaux que Kworb couvre déjà, et 114
        # morceaux restaient sans stream) ; puis jamais vu → tout en haut
        # (None trie avant n'importe quelle date).
        candidates.append(
            (
                bool(track.streams.spotify_streams),
                _parse_seen_at(raw) or datetime.min,
                track.spotify_id,
            )
        )
    candidates.sort(key=lambda c: (c[0], c[1]))
    return [spotify_id for _, _, spotify_id in candidates]


def _declarer_durees(durees: dict | None, data_manager, id_map: dict, result: dict) -> None:
    """Déclare les durées lues sur une page, par ID, sous `spotify_web`.

    Lot 4 (2026-09-22) : la durée suit l'ID comme les streams — attribuée aux
    mêmes lignes (`id_map`, toute la base), jamais par le titre affiché. Elle
    est DÉCLARÉE (`record_duration_observation`), pas arbitrée ici :
    `spotify_web` est 4ᵉ de l'ordre, derrière Deezer, YTM et SongBPM, et un
    ID rejeté emporte sa durée (`clear_track_spotify_id` purge la source).
    Pas de gate de fraîcheur : une durée ne vieillit pas, l'upsert est
    idempotent.
    """
    if not durees:
        return
    # Seul l'ID PRINCIPAL dit la durée de la fiche (2026-10-14). Une fiche
    # porte aussi ses autres éditions (`track_spotify_ids`), d'une autre durée
    # parfois, et la source n'a qu'UNE valeur : la dernière page lue gagnait.
    # Diam's « Jeune demoiselle - Live 2006 » (233 s) prenait les 294 s de
    # l'album live de 2007, dont l'ID lui était venu par son ISRC.
    principaux = data_manager.get_principal_spotify_ids(
        tid for sid in durees for tid, _owner in id_map.get(sid) or []
    )
    seen_at = datetime.now()
    for spotify_id, secondes in durees.items():
        for track_id, _owner in id_map.get(spotify_id) or []:
            if principaux.get(track_id) != spotify_id:
                continue
            if data_manager.record_duration_observation(track_id, secondes, _SOURCE, seen_at):
                result["durees"] += 1


def _record(
    playcounts: dict,
    artist,
    data_manager,
    id_map: dict,
    releves: dict,
    result: dict,
) -> None:
    """Écrit ce qu'une page a rendu, en n'attribuant QUE par ID.

    Ce module ne décide PAS de ce qui atterrit en colonne : il déclare ce que
    Spotify a montré, et l'arbitrage (`reconcile_spotify_streams`, appliqué par
    le repository) tranche entre les sources. C'est ce qui permet de récolter au
    passage les morceaux d'AUTRES artistes de la base sans risquer d'écraser une
    valeur dont on ignore la fraîcheur ici.

    Un ID inconnu de la base n'écrit rien : il est seulement compté. On ne
    reconnaît un morceau que par son ID Spotify, jamais par le nom affiché — les
    recommandations d'une page appartiennent souvent à quelqu'un d'autre.

    Seul l'ID PRINCIPAL dit le compteur de la fiche, comme sa durée
    (`_declarer_durees`) : la source n'a qu'UNE valeur, et la page d'une ÉDITION
    lue en dernier la remplaçait (« Elevators (ONP 86 Edit) », 5,0 M → 50 862 ;
    311 fiches exposées, 2026-12-25). La lecture d'une édition va à l'historique,
    sous SON ID.

    Aucun `daily_streams` : Spotify ne publie aucun chiffre quotidien, et en
    écrire un effacerait celui de Kworb, seule source à en donner.
    """
    seen_at = datetime.now()
    principaux = data_manager.get_principal_spotify_ids(
        tid for sid in playcounts for tid, _owner in id_map.get(sid) or []
    )
    for spotify_id, streams in playcounts.items():
        releves[spotify_id] = streams
        if not streams:
            continue  # « 0 » affiché : sous le seuil de Spotify, pas une mesure
        lignes = id_map.get(spotify_id)
        if not lignes:
            result["unknown_ids"] += 1
            continue
        # TOUTES les lignes de l'ID, pas une seule : un même enregistrement
        # existe une fois par artiste crédité (`UNIQUE(title, artist_id)`), et
        # n'en servir qu'une laissait l'autre éternellement sans observation —
        # donc éternellement « périmée », donc revisitée à chaque run.
        siennes = [(tid, owner) for tid, owner in lignes if principaux.get(tid) == spotify_id]
        if not siennes:
            data_manager.noter_lecture_edition(spotify_id, streams, _SOURCE, seen_at)
        for track_id, owner_id in siennes:
            data_manager.record_spotify_streams(track_id, streams, _SOURCE, seen_at)
            if owner_id == artist.id:
                result["recorded"] += 1
            else:
                result["harvested_foreign"] += 1


def _noter_compteurs_lus(
    playcounts: dict | None, artist, data_manager, id_map: dict, ecrits: set, result: dict
) -> None:
    """Écrit sur les fiches les compteurs qu'une page de la passe des albums a
    rendus, pour les seuls ID connus de la base et pas encore écrits ce run.

    Avant le 2026-12-06, la passe ne s'en servait que pour le total de l'album :
    lus (une requête d'album sert le compteur de chaque piste), puis jetés, et la
    fiche attendait la passe titre d'un run suivant.
    """
    connus = {
        sid: n for sid, n in (playcounts or {}).items() if sid in id_map and sid not in ecrits
    }
    if connus:
        _record(connus, artist, data_manager, id_map, {}, result)
        ecrits.update(connus)


def resoudre_ids_par_album(album: dict, artiste_nom: str, fiches: list, deja_pris) -> list:
    """PUR. `[(fiche, spotify_id)]` : les fiches SANS ID d'un album de l'artiste
    retrouvées dans la tracklist de sa page album Spotify (étape 6B, 2026-09-24).

    La page album était lue pour les totaux et les IDs inconnus JETÉS — 941
    fiches jamais cherchées (créations Deezer, tracklists Genius, réparations).
    Le rapprochement se fait par TITRE, mais DANS l'album : un titre unique
    sur le disque, une fiche unique. L'identité passe ensuite par le gate
    commun, jugée sur ce que la page montre (titre, durée de la ligne ; l'album
    est celui de l'artiste — la passe ne lit que des albums connus de la base
    et listés par sa page artiste) : aucune requête de plus.
    `deja_pris(spotify_id)` : l'ID appartient déjà à une fiche (jamais repris).
    """
    from src.utils.spotify_identity import valider_identite
    from src.utils.title_matching import strip_featuring

    cle = lambda t: normalize_title(strip_featuring(t or ""))  # noqa: E731
    pistes: dict[str, list[tuple[str, str]]] = {}
    for spotify_id, titre in album.get("tracks") or []:
        pistes.setdefault(cle(titre), []).append((spotify_id, titre))
    par_titre: dict[str, list] = {}
    for f in fiches:
        par_titre.setdefault(cle(f.title), []).append(f)
    durees = album.get("durations") or {}
    trouves = []
    for titre_cle, candidats in par_titre.items():
        lignes = {sid: t for sid, t in pistes.get(titre_cle, [])}
        if len(candidats) != 1 or len(lignes) != 1:
            continue  # homonymes sur le disque ou en base : jamais deviné
        (spotify_id, titre), fiche = next(iter(lignes.items())), candidats[0]
        if deja_pris(spotify_id):
            continue
        identite = {"name": titre, "artists": [artiste_nom], "duration": durees.get(spotify_id)}
        if valider_identite(fiche, spotify_id, lambda _sid, i=identite: i):
            trouves.append((fiche, spotify_id))
    return trouves


def projets_a_rattacher(
    projets: list[dict], noms, formations, connus: dict, vers: dict, groupes: dict
) -> dict[str, list[str]]:
    """PUR. `{clé du disque: [ID Spotify de ses pistes]}` des projets dont la
    passe des albums cherchera l'album par une piste (2026-11-23) : signés par
    l'artiste (`signe_son_disque` sur le crédit de leurs éditions — `scope='own'`
    ne dit que l'interprète de la PISTE : sa piste sur *Rap 2007* est « own »),
    hors singles (leur total est celui de leur piste), connus de la base sous un
    de leurs titres, et sans édition déjà reliée."""
    from src.utils.participation import signe_son_disque

    rattacher: dict[str, list[str]] = {}
    for projet in projets:
        if projet.get("nature") == "single" or not projet.get("pistes"):
            continue
        if not signe_son_disque(projet.get("signatures") or [], noms, formations):
            continue
        cles = [normalize_title(t or "") for t in projet.get("titres") or []]
        cle = next((vers.get(c, c) for c in cles if vers.get(c, c) in connus), None)
        if cle is None or groupes.get(cle) or cle in rattacher:
            continue
        rattacher[cle] = list(projet["pistes"])
    return rattacher


def albums_a_totaliser(groupes: dict, totaux: dict, now: datetime) -> list[str]:
    """PUR. Les albums dont le total se recalcule à ce run, dans l'ordre où le
    budget de pages les servira (2026-10-31). `totaux` : `{clé: (source,
    date)}` du total en base.

    · Un total `spotify_web` de moins de `spotify_web_freshness_days` n'est pas
      refait : la même péremption que les pages titre. Sans elle, chaque run
      rouvrait les pages de TOUS les albums connus — Médine : 120 pages pour
      12 compteurs relevés et 2 totaux, 13 compteurs seulement étaient périmés.
    · D'abord les albums jamais totalisés par Spotify, puis du plus ancien au
      plus récent : un album abandonné faute de budget (« le total, ou rien »)
      passe en tête au run suivant au lieu d'être recommencé derrière les autres.
    """
    max_age = settings.spotify_web_freshness_days

    def deja_totalise(cle) -> bool:
        return (totaux.get(cle) or (None, None))[0] == _SOURCE

    restants = [
        c for c in groupes if not (deja_totalise(c) and _is_fresh(totaux[c][1], now, max_age))
    ]

    def anciennete(cle):
        if not deja_totalise(cle):
            return (False, datetime.min)
        return (True, _parse_seen_at(totaux[cle][1]) or datetime.min)

    return sorted(restants, key=anciennete)


async def _totaliser_albums(
    sess,
    scraper,
    artist,
    data_manager,
    albums_spotify: dict,
    releves: dict,
    budget: int,
    stop_requested,
    result: dict,
    id_map: dict | None = None,
) -> int:
    """Totaux d'album — la somme des ENREGISTREMENTS DISTINCTS du disque.

    Deux décisions se superposent ici, et elles ne disent pas la même chose.

    **Toutes les pistes, pas seulement celles de l'artiste** (arbitrage
    utilisateur) : un album de duo (Limsa d'Aulnay × ISHA) ou de groupe (L'Or du
    Commun pour Swing) EST l'album de l'artiste, tous ses morceaux le concernent.
    La convention de Kworb — ne sommer que sa part — rend une donnée incomplète,
    et ces albums sont la majorité du corpus.

    **Mais surtout : pas la somme des éditions.** Mesuré le 2026-09-05 sur
    « Bitume Caviar (vol.1) » — l'originale fait 11 pistes, la réédition 15 (elle
    ajoute un « Disque 2 » de 4 inédits). Les deux n'ont **aucun `track_id`
    commun**, et pourtant « Clio 4 », présent sur les deux, y affiche le même
    compteur. Spotify compte par ENREGISTREMENT, pas par identifiant : une
    réédition ne repart pas de zéro. Additionner les éditions compterait donc
    deux fois les 11 titres partagés (+81 % sur ce disque), alors que le bon
    total est celui des 15 enregistrements distincts. L'identité d'un
    enregistrement passe par son TITRE, seul lien entre deux éditions.

    Deux garde-fous, sans lesquels cette passe ferait plus de mal que de bien :

    · **On ne totalise QUE des albums déjà en base.** Spotify complète la
      discographie, il ne l'invente pas : une compilation extérieure portant un
      titre de l'artiste n'est pas son album. Le filtre s'appuie sur le titre lu
      dans la page ARTISTE — donc avant d'ouvrir quoi que ce soit.
    · **Le total, ou rien.** Une somme partielle est un nombre faux qui a l'air
      juste. Si le budget de pages ne couvre pas les pistes manquantes, on
      n'écrit pas — l'album attendra le prochain run.

    Retourne le budget de pages restant.
    """
    connus: dict[str, str] = {}
    groupes: dict[str, list[str]] = {}
    totaux: dict[str, tuple] = {}
    # Un disque = un PROJET (e68), rendu sous chacun de ses titres d'édition :
    # le premier titre le représente, les autres y renvoient — sinon le même
    # disque était lu et totalisé une fois par titre.
    representant: dict[int, str] = {}
    vers: dict[str, str] = {}
    for album in data_manager.get_albums_for_artist(artist.id):
        if not album.get("title"):
            continue
        cle = normalize_title(album["title"])
        projet = album.get("projet_id")
        if projet is not None:
            rep = representant.setdefault(projet, cle)
            if rep != cle:
                vers[cle] = rep
                continue
        connus[cle] = album["title"]
        totaux[cle] = (album.get("spotify_streams_source"), album.get("spotify_streams_updated"))
        # Éditions DÉJÀ connues de la base — Kworb en voit que la page artiste
        # ne liste pas : celle-ci ne montre qu'une vingtaine d'albums, et une
        # réédition confidentielle n'y figure pas. Sans cette amorce, son total
        # restait amputé sans que rien ne le signale (constaté sur « DOM
        # PERIGNON CRYING », ~10 % sous son vrai total).
        connues = [
            i.strip() for i in (album.get("spotify_album_ids") or "").split(",") if i.strip()
        ]
        if connues:
            groupes[cle] = connues

    # Puis les entrées de la page artiste, qui peuvent en révéler d'autres.
    for album_id, titre in albums_spotify.items():
        cle = base_album_key(normalize_title(titre or ""), set(connus) | set(vers))
        cle = vers.get(cle, cle)
        if cle and album_id not in groupes.setdefault(cle, []):
            groupes[cle].append(album_id)

    # Projets que ni la base ni la page artiste ne relient à un album Spotify
    # (2026-11-23) : leur album se trouve par une de leurs pistes, au premier
    # passage, puis ses ID restent au projet (`upsert_album`).
    par_piste: dict[str, list[str]] = {}
    if budget > 0 and trouve_l_album_par_piste(scraper):
        par_piste = projets_a_rattacher(
            data_manager.projets_sans_album_spotify(artist.id),
            data_manager.noms_de_lartiste(artist.id, artist.name),
            data_manager.noms_des_formations(artist.id),
            connus,
            vers,
            groupes,
        )
        for cle in par_piste:
            groupes.setdefault(cle, [])
    ids_artiste: set[str] | None = None

    # Fiches SANS ID de chaque album connu : la page album les nomme (6B).
    sans_id: dict[str, list] = {}
    if id_map is not None:
        for t in data_manager.get_artist_tracks(artist.id):
            if t.album and not t.spotify_id and not t.secondary_role:
                cle_t = normalize_title(t.album)
                sans_id.setdefault(vers.get(cle_t, cle_t), []).append(t)
    resolus: list[str] = []
    refus_de_suite = 0
    # Compteurs déjà écrits sur les fiches : ceux des passes A et B, puis ceux
    # que cette passe écrit en route.
    ecrits: set[str] = set(releves)

    a_totaliser = albums_a_totaliser(groupes, totaux, datetime.now())
    for i, cle in enumerate(a_totaliser):
        editions = groupes[cle]
        if stop_requested and stop_requested():
            break
        if budget <= 0:
            result["albums_reportes"] += len(a_totaliser) - i
            break
        trouve_par_piste = not editions and cle in par_piste
        if trouve_par_piste:
            pris = {a for c, eds in groupes.items() if c != cle for a in eds}
            for sid in dict.fromkeys(par_piste[cle][:1] + par_piste[cle][-1:]):
                if budget <= 0:
                    break
                album_id = await scraper.afetch_album_de_piste(sess, sid)
                budget -= 1
                result["pages"] += 1
                # Un album déjà relié à un AUTRE projet n'est pas celui-ci.
                if album_id and album_id not in pris and album_id not in editions:
                    editions.append(album_id)
            if not editions:
                continue
        if refus_de_suite >= _REFUS_DE_BUDGET_DE_SUITE:
            logger.info(
                f"{refus_de_suite} albums de suite hors budget ({budget} page(s) restantes) — "
                "la passe des albums reprendra au prochain run"
            )
            result["albums_reportes"] += len(a_totaliser) - i
            break

        compositions = {}
        tronquee = False
        for album_id in editions:
            if budget <= 0:
                break
            album = await scraper.afetch_album(sess, album_id)
            budget -= 1
            result["pages"] += 1
            if album:
                compositions[album_id] = album
                # Les requêtes internes servent le compteur de CHAQUE piste avec
                # la composition (`spotify_pathfinder_scraper`, 2026-11-20) : le
                # total ne paie plus une page par piste. La page web n'en a aucun.
                releves.update(album.get("playcounts") or {})
                if id_map is not None:
                    for fiche, sid in resoudre_ids_par_album(
                        album, artist.name, sans_id.get(cle, []), id_map.__contains__
                    ):
                        if data_manager.update_track_spotify_id(fiche.id, sid, source=_SOURCE):
                            id_map[sid] = [(fiche.id, artist.id)]
                            sans_id[cle].remove(fiche)
                            resolus.append(sid)
                            result["ids_resolus"] += 1
                            logger.info(
                                f"🆔 « {fiche.title} » : ID Spotify {sid} trouvé sur la page "
                                f"de l'album « {connus[cle]} »"
                            )
                    _declarer_durees(album.get("durations"), data_manager, id_map, result)
                    _noter_compteurs_lus(
                        album.get("playcounts"), artist, data_manager, id_map, ecrits, result
                    )
                # Tracklist VIRTUALISÉE : si la page annonce plus de pistes
                # qu'elle n'en a rendues, on ne sait pas ce qui manque. Sommer
                # ce qu'on voit donnerait un total plausible et FAUX — le pire
                # des résultats, puisqu'il ne se signale pas. Mesuré le
                # 2026-09-05 : la même page a rendu 15 pistes puis 7.
                # Une ligne rendue SANS lien (piste indisponible sur Spotify,
                # sans compteur nulle part) n'est pas une ligne manquante : le
                # total est celui des pistes lisibles (décision utilisateur
                # 2026-11-10), sinon l'album était rouvert à chaque run sans
                # jamais être totalisé.
                annonce = album.get("announced")
                rendues = len(album["tracks"]) + (album.get("indisponibles") or 0)
                if annonce is not None and rendues < annonce:
                    tronquee = True
        if trouve_par_piste and compositions:
            if ids_artiste is None:
                ids_artiste = {artist.spotify_id} | data_manager.ids_spotify_connus(artist.id)
                ids_artiste.discard(None)
            etrangers = [
                a
                for a, comp in compositions.items()
                if part_de_l_artiste(comp, ids_artiste) < PART_MIN_DE_L_ARTISTE
            ]
            if etrangers:
                logger.info(
                    f"Album '{connus[cle]}' : l'album Spotify de sa piste ({', '.join(etrangers)}) "
                    "ne crédite pas l'artiste sur la plupart de ses pistes (compilation ?) — ignoré"
                )
                groupes[cle] = []
                continue
            # Chaque fiche du projet doit être une piste des éditions trouvées : une
            # autre parution plus petite (le single d'une de ses pistes) donnerait
            # un total faux qui a l'air juste (« The Ballad of Rooster Jenkins »,
            # simulé le 2026-11-23 : 286 k pour un album à plusieurs millions).
            lues = {tid for comp in compositions.values() for tid in comp["track_ids"]}
            hors = [s for s in par_piste[cle] if s not in lues]
            if hors:
                logger.info(
                    f"Album '{connus[cle]}' : {len(hors)} fiche(s) du projet absente(s) des "
                    "éditions trouvées par piste — total NON écrit (le total, ou rien)"
                )
                continue
        if len(compositions) != len(editions) or tronquee:
            logger.warning(f"Album '{connus[cle]}' : composition incomplète — total NON écrit")
            continue

        # Un enregistrement = un TITRE. La première édition qui le porte fournit
        # l'ID à visiter ; les autres portent le même compteur.
        par_enregistrement: dict[str, str] = {}
        for album in compositions.values():
            for track_id, titre_piste in album["tracks"]:
                par_enregistrement.setdefault(normalize_title(titre_piste), track_id)

        manquants = [tid for tid in par_enregistrement.values() if tid not in releves]
        if len(manquants) > budget:
            logger.info(
                f"Album '{connus[cle]}' : {len(manquants)} piste(s) manquante(s) pour "
                f"{budget} page(s) de budget — total NON écrit (le prochain run reprendra)"
            )
            refus_de_suite += 1
            result["albums_reportes"] += 1
            continue
        refus_de_suite = 0

        for track_id in manquants:
            data = await scraper.afetch_track(sess, track_id)
            budget -= 1
            result["pages"] += 1
            if data:
                releves.update(data["playcounts"])
                if id_map is not None:
                    _declarer_durees(data.get("durations"), data_manager, id_map, result)
                    _noter_compteurs_lus(
                        data["playcounts"], artist, data_manager, id_map, ecrits, result
                    )

        if any(tid not in releves for tid in par_enregistrement.values()):
            logger.warning(f"Album '{connus[cle]}' : piste illisible — total NON écrit")
            continue

        comptes = compteurs_sans_doublon([releves[tid] for tid in par_enregistrement.values()])
        total = sum(comptes)
        # Détail PAR ÉDITION conservé à part : c'est une donnée en soi, et sans
        # elle on ne pourrait plus reconstituer ce que chaque pressage a fait.
        detail = {
            album_id: sum(
                compteurs_sans_doublon(
                    [releves[tid] for tid, _ in album["tracks"] if tid in releves]
                )
            )
            for album_id, album in compositions.items()
        }
        data_manager.upsert_album(
            artist.id,
            connus[cle],
            total,
            None,  # Spotify ne publie aucun quotidien ; `upsert_album` préserve.
            spotify_album_ids=",".join(compositions),
            updated_at=datetime.now(),
            source=_SOURCE,
            editions_json=json.dumps(detail),
        )
        result["albums_totalises"] += 1
        detail_txt = (
            f" ({len(compositions)} éditions, {sum(len(a['tracks']) for a in compositions.values())}"
            f" lignes dédupliquées)"
            if len(compositions) > 1
            else ""
        )
        indisponibles = sum(a.get("indisponibles") or 0 for a in compositions.values())
        if indisponibles:
            detail_txt += f" — {indisponibles} ligne(s) indisponible(s) sur Spotify, hors total"
        logger.info(
            f"Album '{connus[cle]}' : {total:,} streams sur "
            f"{len(comptes)} enregistrements{detail_txt}".replace(",", " ")
        )
    # Les streams des IDs résolus, quand la passe les a lus (pistes visitées
    # pour un total) ; sinon le prochain run les visite (file par péremption).
    lus = {sid: releves[sid] for sid in resolus if sid in releves and sid not in ecrits}
    if lus and id_map is not None:
        _record(lus, artist, data_manager, id_map, {}, result)
    return budget
