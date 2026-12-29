"""Durées : aberrantes, démenties, segments ; et la couverture des catalogues."""

from __future__ import annotations

import collections
import re
from types import SimpleNamespace

from src.services.familles_audit.modele import (
    ERREUR,
    INDECIDABLE,
    SOURCES_DUREE_PLATEFORME,
    Cas,
    _lib,
)
from src.utils.concordance_paroles import paroles_de_reference
from src.utils.duree_youtube import (
    DUREE_MAX_MORCEAU,
    DUREE_MIN_MORCEAU,
    FICHE_EMISSION,
    NON_MORCEAU,
    court_par_nature,
    dementie_par_les_paroles,
    est_un_clip,
    segment_de_dj_mix,
    trop_courte_pour_les_paroles,
)
from src.utils.seuils_durees import MEME_ENREGISTREMENT_S, MEME_FICHIER_S
from src.utils.sources_par_id import CATALOGUES
from src.utils.video_nommee import video_nomme


def durees(c, pistes) -> list[Cas]:
    ids = {t["id"]: t for t in pistes}
    cas = []
    videos = collections.defaultdict(list)
    for r in c.execute("SELECT track_id, title, source FROM track_videos"):
        if r["track_id"] in ids and r["title"]:
            videos[r["track_id"]].append(SimpleNamespace(title=r["title"], source=r["source"]))
    for r in c.execute(
        "SELECT track_id, value FROM observations WHERE field='duration' AND source='youtube_video'"
    ):
        t = ids.get(r["track_id"])
        if t is None or str(t["duration"]) != str(r["value"]):
            continue  # seule la durée RETENUE en colonne compte
        # La MÊME règle que le run YTM (`duree_youtube`, CORRECTIFS 1.10).
        fiche = SimpleNamespace(title=t["title"])
        vids = videos.get(t["id"], [])
        # Une vidéo confirmée à la main ne se juge plus sur son titre : la page Genius a
        # changé de titre, pas elle (« Souleros [V2] » devenu « Me2 [V2] », 2026-12-29).
        if not any(
            v.source == "manual"
            or (
                not NON_MORCEAU.search(v.title)
                and not est_un_clip(v.title, fiche.title)
                and video_nomme(fiche, v)
            )
            for v in vids
        ):
            cas.append(
                Cas(
                    "duree_video",
                    t["artiste"],
                    [t["id"]],
                    f"{_lib(t)} {t['duration']}s ← «{(vids[0].title if vids else '?')[:70]}»",
                )
            )
    suspectes = {}
    for t in pistes:
        try:
            d = int(t["duration"]) if t["duration"] is not None else None
        except (TypeError, ValueError):
            d = None
        if d is not None and (
            d < DUREE_MIN_MORCEAU and not court_par_nature(t["title"]) or d > DUREE_MAX_MORCEAU
        ):
            suspectes[t["id"]] = (t, d)
    observees = collections.defaultdict(dict)
    if suspectes:
        from src.utils.track_mapper import _clean_duration

        for r in c.execute(
            "SELECT track_id, source, value FROM observations WHERE field='duration'"
        ):
            if r["track_id"] in suspectes:
                observees[r["track_id"]][r["source"]] = _clean_duration(r["value"])
    ouvertures = ouvertures_de_disque(c) if suspectes else set()
    editions = collections.defaultdict(list)
    if suspectes:
        for r in c.execute(
            "SELECT track_id, duration FROM track_editions WHERE duration IS NOT NULL"
        ):
            if r["track_id"] in suspectes:
                editions[r["track_id"]].append(int(r["duration"]))
    for tid, (t, d) in suspectes.items():
        if not duree_aberrante(
            t["title"],
            d,
            observees[tid],
            paroles_de_reference(t["lyrics"], t["lyrics_source"]),
            ouverture=tid in ouvertures,
            editions=editions[tid],
        ):
            continue
        cas.append(
            Cas(
                "duree_aberrante",
                t["artiste"],
                [t["id"]],
                f"{_lib(t)} {d}s",
                _nature_d_une_duree(observees[tid]),
            )
        )
    cas += lrc_trop_longs(c, pistes)
    segments = segments_de_mixtape_de(c)
    rapides = []
    for t in pistes:
        ref = paroles_de_reference(t["lyrics"], t["lyrics_source"])
        if (
            t["duration"]
            and trop_courte_pour_les_paroles(t["duration"], ref)
            and not segment_de_dj_mix(t["title"], t["album"])
            and not est_un_segment(t, segments)
        ):
            rapides.append((t, ref))
    durees_rapides = collections.defaultdict(dict)
    if rapides:
        from src.utils.track_mapper import _clean_duration

        suivies = {t["id"] for t, _ in rapides}
        for r in c.execute(
            "SELECT track_id, source, value FROM observations WHERE field='duration'"
        ):
            if r["track_id"] in suivies:
                durees_rapides[r["track_id"]][r["source"]] = _clean_duration(r["value"])
    for t, ref in rapides:
        if not paroles_heritees_hors_debit(
            t["lyrics_source"], int(t["duration"]), durees_rapides[t["id"]]
        ):
            mots = len(ref.split())
            cas.append(
                Cas(
                    "duree_paroles",
                    t["artiste"],
                    [t["id"]],
                    f"{_lib(t)} {t['duration']}s, {mots} mots",
                )
            )
    return cas


def paroles_heritees_hors_debit(source: str | None, duree: int, observees: dict) -> bool:
    """PUR. Des paroles HÉRITÉES d'une autre fiche (`heritage:<id>`) ne
    démentent pas une durée que deux catalogues donnent à ± 2 s : un extrait de
    live porte le texte entier du studio (« Le monde de demain (Live à
    Paris-Bercy 2008) », 34 s, 540 mots ; décision utilisateur 2026-11-25,
    simulée sur toute la base : les 3 cas, 281 fiches concernées)."""
    if not (source or "").lower().startswith("heritage"):
        return False
    accords = [
        s
        for s in CATALOGUES
        if observees.get(s) is not None and abs(int(observees[s]) - duree) <= MEME_FICHIER_S
    ]
    return len(accords) >= 2


def lrc_trop_longs(c, pistes) -> list[Cas]:
    """Un LRC minuté au-delà de la durée : l'un des deux est faux (2026-10-13).
    Durée CONFIRMÉE, la garde du résolveur le refuse — le voir ici dit qu'il a
    échappé à la garde ; durée isolée, c'est peut-être elle qui ment (« Swagger
    Like Us » à 167 s) : à trancher."""
    from src.utils.lrc_garde import duree_confirmee, fin_du_lrc
    from src.utils.track_mapper import _clean_duration

    avec_lrc = {t["id"]: t for t in pistes if t["lyrics_synced"] and t["duration"]}
    durees_vues = collections.defaultdict(dict)
    for r in c.execute("SELECT track_id, source, value FROM observations WHERE field='duration'"):
        if r["track_id"] in avec_lrc:
            durees_vues[r["track_id"]][r["source"]] = _clean_duration(r["value"])
    cas = []
    for tid, t in avec_lrc.items():
        fin = fin_du_lrc(t["lyrics_synced"])
        try:
            d = int(t["duration"])
        except (TypeError, ValueError):
            continue
        if not fin or fin <= d + MEME_ENREGISTREMENT_S:
            continue
        fiche = SimpleNamespace(duration=d, durations_observees=durees_vues[tid])
        etat = "confirmée" if duree_confirmee(fiche) else "non confirmée"
        cas.append(
            Cas(
                "lrc_trop_long",
                t["artiste"],
                [tid],
                f"{_lib(t)} LRC jusqu'à {fin}s, durée {d}s ({etat})",
                _nature_d_une_duree(durees_vues[tid]),
            )
        )
    return cas


def _nature_d_une_duree(observees: dict) -> str:
    """PUR. Une durée suspecte sans AUCUNE source qui fait foi
    (`SOURCES_DUREE_PLATEFORME`) est indécidable : un choix entre sources
    faibles (BULLY V1 : Discogs 2 711 s, une vidéo 1 278 s). Sinon, une erreur."""
    return ERREUR if SOURCES_DUREE_PLATEFORME & set(observees) else INDECIDABLE


#: Une durée écrite dans le titre : « 16'30 », « 16’30'' », « 16 min 30 ».
_DUREE_DU_TITRE = re.compile(r"\b(\d{1,2})\s*(?:['’′]|min\s*)(\d{2})\b")


def duree_annoncee_par_le_titre(titre: str | None) -> int | None:
    """PUR. La durée (s) que le titre annonce, s'il en écrit une."""
    m = _DUREE_DU_TITRE.search(titre or "")
    if not m or int(m.group(2)) >= 60:
        return None
    return int(m.group(1)) * 60 + int(m.group(2))


def ouvertures_de_disque(c) -> set[int]:
    """Les fiches en PREMIÈRE place d'un disque qui n'est pas un single (place
    Deezer ou Apple, `release_tracks.track_number`)."""
    return {
        r[0]
        for r in c.execute(
            "SELECT rt.track_id FROM release_tracks rt JOIN releases r ON r.id = rt.release_id "
            "WHERE rt.track_number = 1 AND COALESCE(rt.disc_number, 1) = 1 "
            "AND COALESCE(r.record_type, '') != 'single'"
        )
    }


#: Mots par seconde sous lesquels des paroles tiennent dans une durée courte.
MOTS_PAR_SECONDE_COURT = 1.0


def paroles_breves(paroles: str | None, duree: int) -> bool:
    """PUR. Des paroles Genius, hors descriptions entre crochets (« [Bruit de
    pas] »), qui tiennent largement dans la durée (≤ 1 mot/s)."""
    if paroles is None:
        return False
    texte = re.sub(r"\[[^\]]*\]", " ", paroles)
    return len(texte.split()) <= MOTS_PAR_SECONDE_COURT * duree


def duree_aberrante(
    titre,
    duree: int,
    observees: dict,
    paroles: str | None,
    *,
    ouverture: bool = False,
    editions=(),
) -> bool:
    """PUR. Une durée hors de 25 s - 15 min qui reste INEXPLIQUÉE.

    Expliquée : deux catalogues indépendants la donnent (« ISABELLA » 9 s,
    « 13 Organisé » 24 min, les interludes d'IAM) — `lrc_garde.duree_confirmee`
    — ou, au-delà de 15 min, la fiche est une émission (Grünt, Rentre dans le
    Cercle, freestyle, live) : la MÊME règle que la pose de la durée
    (`duree_youtube.FICHE_EMISSION`), sauf si ses paroles la démentent
    (`dementie_par_les_paroles`, le juge du verdict).

    Sous 25 s, une durée qu'une plateforme qui fait foi donne est expliquée
    par l'OUVERTURE du disque (première place, hors single : l'intro de
    l'album) ou par des paroles brèves (`paroles_breves`) — « Je vous l'ai
    dit » d'Oxmo Puccino, 22 s, cinq mots, première piste de *L'amour est
    mort* (décision utilisateur 2026-11-25). Une plateforme et une autre
    ÉDITION du même enregistrement à ± 2 s (`track_editions` : l'original et
    son remaster) l'expliquent aussi, à toute durée (même décision)."""
    from src.utils.lrc_garde import duree_confirmee

    fiche = SimpleNamespace(duration=duree, durations_observees=observees)
    if duree_confirmee(fiche):
        return False
    if SOURCES_DUREE_PLATEFORME & set(observees) and any(
        abs(int(e) - duree) <= MEME_FICHIER_S for e in editions
    ):
        return False
    if (
        duree < DUREE_MIN_MORCEAU
        and SOURCES_DUREE_PLATEFORME & set(observees)
        and (ouverture or paroles_breves(paroles, duree))
    ):
        return False
    if (annoncee := duree_annoncee_par_le_titre(titre)) and abs(annoncee - duree) <= 30:
        # « 16'30 contre la censure » (Akhenaton, 1 012 s) : le titre le dit
        # (constat utilisateur 2026-11-24).
        return False
    if duree > DUREE_MAX_MORCEAU and FICHE_EMISSION.search(titre or ""):
        return dementie_par_les_paroles(duree, paroles)
    return True


def segments_de_mixtape_de(c) -> tuple[set[int], set[tuple[str, str, str]]]:
    """Fiches décidées SEGMENT de mixtape (`memoriser_segment_de_mixtape`) :
    `(pages Genius, {(artiste, titre, album)} des fiches sans page)`."""
    pages, sans_page = set(), set()
    for gid, artiste, titre, album in c.execute(
        "SELECT genius_id, artiste, titre, album FROM acceptations "
        "WHERE nature = 'segment_mixtape'"
    ):
        if gid is not None:
            pages.add(int(gid))
        else:
            sans_page.add((artiste, titre, album or ""))
    return pages, sans_page


def est_un_segment(t, segments) -> bool:
    """PUR. La ligne `t` (genius_id, artiste, title, album) est-elle un segment décidé ?"""
    pages, sans_page = segments
    if t["genius_id"] is not None:
        return int(t["genius_id"]) in pages
    return (t["artiste"], t["title"], t["album"] or "") in sans_page


def couverture_des_durees(c, pistes) -> dict[str, int]:
    """Combien de durées en colonne n'ont AUCUNE source qui fait foi
    (`SOURCES_DUREE_PLATEFORME`) — une mesure de couverture, pas une famille :
    une durée lue sur une vidéo ou Discogs n'est pas fausse pour autant, elle
    n'est juste démentie par personne (2026-11-09 : 5 565 / 22 067, dont 4 009
    sur la seule vidéo). Rend `{durees, sans_source_qui_fait_foi,
    seule_youtube_video}`."""
    sources = collections.defaultdict(set)
    for r in c.execute("SELECT track_id, source FROM observations WHERE field = 'duration'"):
        sources[r["track_id"]].add(r["source"])
    avec = [t for t in pistes if t["duration"] not in (None, "")]
    sans = [t for t in avec if not SOURCES_DUREE_PLATEFORME & sources[t["id"]]]
    return {
        "durees": len(avec),
        "sans_source_qui_fait_foi": len(sans),
        "seule_youtube_video": sum(1 for t in sans if sources[t["id"]] == {"youtube_video"}),
    }


def _ligne_de_couverture(couverture: dict) -> str | None:
    if not couverture.get("durees"):
        return None
    n, total = couverture["sans_source_qui_fait_foi"], couverture["durees"]

    def nombre(x: int) -> str:
        return f"{x:,}".replace(",", " ")

    return (
        f"Couverture des durées : {nombre(n)} / {nombre(total)} ({n / total:.0%}) sans source "
        f"qui fait foi (Deezer, Spotify, Apple, manuel), dont "
        f"{nombre(couverture['seule_youtube_video'])} sur la seule vidéo — hors critère"
    )
