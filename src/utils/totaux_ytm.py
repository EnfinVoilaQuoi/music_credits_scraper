"""Le total YouTube Music des disques, tenu à jour depuis les fiches.

Il est DÉRIVÉ (`streams_calculator.totaux_albums_ytm`) : il doit bouger dès que les vues,
les vidéos ou l'album d'une fiche bougent. Il ne se recalculait qu'à la fin d'une étape
YouTube Music d'artiste entier : un run ciblé, une ligne sœur mise à jour chez un autre
artiste, une règle rejouée laissaient l'ancien. 1 860 totaux périmés le 2026-12-26, dont
86 du simple au double.

La base entière se lit en quelques secondes : chaque fin de run la remet à jour, sans
avoir à savoir quelles fiches il a touchées.
"""

from __future__ import annotations

import collections
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from types import SimpleNamespace

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from src.utils.logger import get_logger
from src.utils.projets_en_base import poser_streams_ytm, projet_de, sommer_ytm
from src.utils.streams_calculator import totaux_albums_ytm
from src.utils.title_matching import cle_album

logger = get_logger(__name__)


@dataclass(frozen=True)
class Perime:
    artist_id: int
    projet_id: int
    titre: str
    en_base: int | None
    #: None : le disque n'a aucune des fiches de ce total, il est à retirer.
    total: int | None
    #: La plus récente lecture des fiches du disque : la date du total. None = les
    #: éditions sont justes, c'est leur somme que le projet n'a pas suivie.
    lu_le: str | None
    #: Le total se pose sur le projet, sans édition : aucune fiche ne nomme le disque.
    au_projet: bool = False


def _fiches(conn, artist_ids: set[int] | None) -> dict[int, list[SimpleNamespace]]:
    """Ce que `totaux_albums_ytm` lit d'une fiche, sans charger les discographies."""
    videos = collections.defaultdict(list)
    for tid, vid, vues, titre in conn.execute(
        text("SELECT track_id, video_id, views, title FROM track_videos WHERE views > 0")
    ):
        videos[tid].append(SimpleNamespace(video_id=vid, views=vues, title=titre))
    par_artiste = collections.defaultdict(list)
    for r in conn.execute(
        text(
            "SELECT id, artist_id, album, genius_id, is_featuring, ytm_streams, "
            "ytm_streams_updated FROM tracks ORDER BY id"
        )
    ):
        if artist_ids is not None and r.artist_id not in artist_ids:
            continue
        streams = SimpleNamespace(
            ytm_streams=r.ytm_streams, ytm_streams_updated=r.ytm_streams_updated
        )
        par_artiste[r.artist_id].append(
            SimpleNamespace(
                id=r.id,
                album=r.album,
                genius_id=r.genius_id,
                is_featuring=bool(r.is_featuring),
                videos=videos.get(r.id, []),
                streams=streams,
            )
        )
    return par_artiste


def _projets_mal_sommes(conn, artist_ids: set[int] | None) -> list[Perime]:
    """Les projets dont le total n'est pas la somme de leurs éditions."""
    sommes: dict[int, dict[str, int]] = collections.defaultdict(dict)
    for pid, titre, n in conn.execute(
        text(
            "SELECT projet_id, title, ytm_streams FROM releases WHERE projet_id > 0 "
            "AND ytm_streams IS NOT NULL ORDER BY ytm_streams_updated, id"
        )
    ):
        sommes[pid][cle_album(titre)] = n  # le plus récent par titre, comme `sommer_ytm`
    return [
        Perime(r.artist_id, r.id, r.titre, r.ytm_streams, somme, None)
        for r in conn.execute(text("SELECT id, artist_id, titre, ytm_streams FROM projets"))
        if r.id in sommes
        and (artist_ids is None or r.artist_id in artist_ids)
        and (somme := sum(sommes[r.id].values())) != r.ytm_streams
    ]


def _disques_sans_nom(conn, par_artiste, nommes) -> list[Perime]:
    """Les disques à total qu'aucune fiche ne justifie : aucune ne porte leur titre, ou
    celles qui le portent n'ont pas de vue comptée. Rien ne les remettait à jour (518 le 2026-12-26, restés aux valeurs d'octobre et novembre ; *Street Lourd*,
    dont la fiche dit *Street Lourd Hall Stars*). Décision utilisateur 2026-12-26 : le
    disque de l'artiste vaut la somme des fiches qui y sont rangées ; sur celui d'un tiers,
    un ou deux morceaux ne font pas un total, il se retire. Un disque sans total n'en
    reçoit pas. Aucune vue comptée sur ses fiches (vidéo écartée par `vues_comptees`, ou
    retirée) : l'ancien total comptait ce qui ne compte plus, il part aussi (2026-12-27).
    `nommes` : `{(artiste, clé de titre)}` qui ont un total calculé."""
    disques: dict[int, dict] = {}
    for r in conn.execute(
        text(
            "SELECT p.id, p.artist_id, p.titre, p.ytm_streams, r.title, r.scope, rt.track_id "
            "FROM projets p JOIN releases r ON r.projet_id = p.id "
            "LEFT JOIN release_tracks rt ON rt.release_id = r.id WHERE p.ytm_streams IS NOT NULL"
        )
    ):
        if r.artist_id not in par_artiste:
            continue
        d = disques.setdefault(r.id, {"projet": r, "nomme": False, "a_lui": False, "fiches": set()})
        d["nomme"] |= (r.artist_id, cle_album(r.title)) in nommes
        d["a_lui"] |= r.scope == "own"
        d["fiches"].add(r.track_id)
    perimes = []
    for d in disques.values():
        p = d["projet"]
        if d["nomme"]:
            continue
        total, lu_le = None, str(datetime.now())
        if d["a_lui"]:
            siennes = [
                SimpleNamespace(**{**vars(t), "album": p.titre})
                for t in par_artiste[p.artist_id]
                if t.id in d["fiches"]
            ]
            total = sum(n for _, n in totaux_albums_ytm(siennes).values()) or None
            lus = [str(t.streams.ytm_streams_updated or "") for t in siennes]
            lu_le = max(lus, default="") or lu_le
        if total != p.ytm_streams:
            perimes.append(Perime(p.artist_id, p.id, p.titre, p.ytm_streams, total, lu_le, True))
    return perimes


def projet_par_ses_fiches(
    fiches: set[int], candidats: dict[int, tuple[set[int], bool, bool]]
) -> int | None:
    """PUR. Le disque d'un total, quand plusieurs portent son titre : celui qui a le plus
    de ses fiches (*FUTURE* : 20 contre 5), puis le disque de l'artiste devant celui d'un
    tiers, puis celui qui a déjà ce total. None s'ils restent à égalité, ou s'ils n'en ont
    aucune. `candidats` : `{projet: (ses fiches, est à lui, a déjà le total)}`."""
    rangs = {p: (len(f & fiches), a_lui, deja) for p, (f, a_lui, deja) in candidats.items()}
    meilleur = max(rangs.values(), default=(0, False, False))
    retenus = [p for p, rang in rangs.items() if rang == meilleur]
    return retenus[0] if meilleur[0] and len(retenus) == 1 else None


def _candidats(conn, siennes) -> dict[int, tuple[set[int], bool, bool]]:
    sortie = {}
    for projet in {p for p, _ in siennes}:
        lignes = conn.execute(
            text(
                "SELECT rt.track_id, r.scope FROM releases r "
                "LEFT JOIN release_tracks rt ON rt.release_id = r.id WHERE r.projet_id = :p"
            ),
            {"p": projet},
        ).all()
        sortie[projet] = (
            {t for t, _ in lignes if t is not None},
            any(scope == "own" for _, scope in lignes),
            any(p == projet and n is not None for p, n in siennes),
        )
    return sortie


def totaux_perimes(conn, artist_ids: Iterable[int] | None = None) -> list[Perime]:
    """Les totaux en base qui ne sont plus ceux des fiches (tous les artistes par
    défaut). Un titre se rattache à son disque comme à la pose (`projet_de`), et par ses
    fiches quand plusieurs disques le portent (décision utilisateur 2026-12-26)."""
    voulus = set(artist_ids) if artist_ids is not None else None
    editions = collections.defaultdict(list)
    for r in conn.execute(
        text("SELECT artist_id, projet_id, title, ytm_streams FROM releases WHERE projet_id > 0")
    ):
        editions[(r.artist_id, cle_album(r.title))].append((r.projet_id, r.ytm_streams))
    perimes = _projets_mal_sommes(conn, voulus)
    nommes: set[tuple[int, str]] = set()
    par_artiste = _fiches(conn, voulus)
    for artist_id, fiches in par_artiste.items():
        dates: dict[str, str] = {}
        par_cle: dict[str, set[int]] = collections.defaultdict(set)
        for t in fiches:
            if t.album:
                par_cle[cle_album(t.album)].add(t.id)
        for t in fiches:
            if t.album and t.streams.ytm_streams_updated:
                cle = cle_album(t.album)
                dates[cle] = max(dates.get(cle, ""), str(t.streams.ytm_streams_updated))
        for cle, (titres, total) in totaux_albums_ytm(fiches).items():
            if total > 0:
                nommes.add((artist_id, cle))
            siennes = editions.get((artist_id, cle), [])
            if total <= 0 or all(n == total for _, n in siennes):
                continue
            titre = min(titres)
            projet = projet_de(conn, artist_id, titre=titre)
            lu_le = dates.get(cle) or str(datetime.now())
            if projet is None and siennes:
                candidats = _candidats(conn, siennes)
                projet = projet_par_ses_fiches(par_cle[cle], candidats)
                # Ce total posé sur un homonyme qui n'a aucune de ses fiches est faux
                # (*Loyal To The Game*, 303 M sur la parution de trois autres pistes).
                perimes += [
                    Perime(artist_id, p, titre, n, None, lu_le)
                    for p, n in siennes
                    if projet is not None and n is not None and not candidats[p][0] & par_cle[cle]
                ]
            en_base = next((n for p, n in siennes if p == projet and n != total), total)
            if en_base != total:
                perimes.append(Perime(artist_id, projet, titre, en_base, total, lu_le))
    return perimes + _disques_sans_nom(conn, par_artiste, nommes)


def remettre_a_jour(engine, artist_ids: Iterable[int] | None = None) -> int:
    """Écrit les totaux périmés (toute la base par défaut) ; rend leur nombre. Ne lève pas : un
    total resté ancien ne rend pas incomplet le run qui l'a précédé, l'audit le dit
    (`total_ytm_perime`)."""
    try:
        with engine.connect() as conn:
            perimes = totaux_perimes(conn, artist_ids)
        if perimes:
            with engine.begin() as conn:
                # Les sommes d'abord : poser une édition refait celle de son projet.
                for p in perimes:
                    if p.lu_le is None:
                        sommer_ytm(conn, p.projet_id)
                    elif p.au_projet:
                        conn.execute(
                            text("UPDATE releases SET ytm_streams = NULL WHERE projet_id = :p"),
                            {"p": p.projet_id},
                        )
                        poser_streams_ytm(conn, p.projet_id, p.total, p.lu_le)
                    else:
                        poser_streams_ytm(conn, p.projet_id, p.total, p.lu_le, titre=p.titre)
    except SQLAlchemyError:
        logger.exception("Totaux YouTube Music des disques non remis à jour")
        return 0
    if perimes:
        logger.info(f"💿 {len(perimes)} total(aux) YouTube Music de disque remis à jour")
    return len(perimes)
