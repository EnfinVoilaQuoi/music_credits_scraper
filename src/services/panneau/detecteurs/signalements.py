"""Ce que seuls les RUNS savent (Kworb, Deezer, Spotify) : l'enregistrer, et dire
s'il vaut encore.
"""

from __future__ import annotations

import json

from src.services.panneau.detecteurs.durees import _editions, durees_du_vote
from src.services.panneau.detecteurs.table import nature_de
from src.services.panneau.modele import Cas, impact
from src.utils.cles_revue import cle_du_cas
from src.utils.vote_durees import ISOLEE, SOUTENUE, voter


def enregistrer_audit_spotify(data_manager, artiste, ecarts, *, retires=()) -> int:
    """Les écarts d'un audit Spotify COMPLET deviennent des signalements
    (« 🔍 Vérifier les identifiants »), moins ceux qui viennent d'être retirés."""
    par_id = {t.id: t for t in artiste.tracks or []}
    enleves = {(e["track_id"], e["spotify_id"]) for e in retires}
    cas = []
    for e in ecarts:
        if (e["track_id"], e["spotify_id"]) in enleves:
            continue
        marque = (
            "🚨 "
            if e["artiste_etranger"] or e.get("artiste_homonyme")
            else ("🔀 " if e.get("variante_etrangere") else "")
        )
        track = par_id.get(e["track_id"])
        preuves = {"spotify_id": e["spotify_id"], "spotify_sert": e["spotify"]["name"]}
        motif = f"{marque}{e['motif']} — Spotify sert « {e['spotify']['name']} »"
        if track is None:
            cas.append(
                Cas(
                    "spotify_audit",
                    e["track_id"],
                    e["titre"],
                    motif,
                    0,
                    preuves,
                    f"t{e['track_id']}|{e['spotify_id']}",
                )
            )
        else:
            cas.append(
                cas_de_run("spotify_audit", track, e["titre"], motif, preuves, impact(track))
            )
    return data_manager.remplacer_signalements(artiste.id, "spotify_audit", cas)


def enregistrer_homonymes_spotify(data_manager, artiste, homonymes) -> int:
    """Les profils Spotify HOMONYMES vus par un audit complet (`profils_homonymes`)
    : l'ID Spotify de l'artiste n'est pas connu, Spotify crédite son nom sous
    plusieurs URI. À trancher : poser le bon ID de l'artiste — le garde
    d'identité refusera alors les morceaux de l'autre (`artiste_homonyme`)."""
    cas = []
    for h in homonymes:
        if h["artiste"] != artiste.name:
            continue
        detail = " ; ".join(
            f"spotify:artist:{uri} ({len(titres)} : {', '.join(titres[:3])}"
            + ("…" if len(titres) > 3 else "")
            + ")"
            for uri, titres in h["uris"].items()
        )
        cas.append(
            cas_de_run(
                "spotify_homonymes",
                None,
                h["artiste"],
                f"{len(h['uris'])} profils Spotify au nom « {h['artiste']} » — {detail}",
                {"uris": sorted(h["uris"])},
            )
        )
    return data_manager.remplacer_signalements(artiste.id, "spotify_homonymes", cas)


def cas_de_run(detecteur: str, track, morceau: str, motif: str, preuves, impact=0) -> Cas:
    """Un cas trouvé par un RUN, avec la même clé stable que les autres.

    L'empreinte prime aussi SANS fiche (2026-12-22) : toute la réponse de Deezer
    était dans la clé, et « Schoolboy Q » devenu « ScHoolboy Q » chez elle
    suffisait à perdre un « ne pas créer » (19 décisions reprises deux fois).
    Les clés d'avant : migration e75."""
    if track is None and "empreinte" not in preuves:
        cle = f"artiste|{morceau}|" + json.dumps(preuves, sort_keys=True, default=str)
    else:
        cle = cle_du_cas(track, preuves)
    return Cas(
        detecteur, track.id if track is not None else None, morceau, motif, impact, preuves, cle
    )


#: Signalements Kworb qui disent « cet ID Spotify est porté par plusieurs
#: fiches » : ils ne valent que tant que c'est vrai.
_CODES_ID_PARTAGE = ("kworb_id_partage", "kworb_doublon")


def ids_spotify_encore_partages(tracks) -> set[str]:
    """Les ID Spotify que plusieurs fiches portent AUJOURD'HUI — même index que
    le run Kworb. Une fusion faite depuis (A2H « J'observe et je retiens »,
    « L'histoire est simple », « Pornostar », runs du 2026-10-01) laissait le
    signalement de la fiche gardée au panneau jusqu'au run suivant."""
    from src.utils.update_kworb import construire_index

    index = construire_index(tracks)
    return set(index.ids_partages) | set(index.doublons)


#: Écarts Deezer qui disent « cette piste n'est sur aucune fiche ».
_CODES_DEEZER_PISTE_ORPHELINE = (
    "deezer_absent",
    "deezer_album_absent",
    "deezer_version",
    "deezer_apparition",
    "deezer_link_candidate",
)


def _signalement_deezer_resolu(
    s, par_id: dict, ids_deezer: set, editions_deezer: frozenset = frozenset()
) -> bool:
    """Un écart Deezer que l'état PRÉSENT dément (2026-10-12, A2H) : la piste
    « absente » est aujourd'hui l'ID Deezer d'une fiche (« Yatch Music » —
    l'ID de « Yacht Music », perdu par une fusion puis rétabli) ; le « lien à
    revoir » n'a plus de durée indépendante qui le contredise (« Pardonne
    moi » : la durée SongBPM, d'un autre morceau, a été retirée).

    Une page notée en ÉDITION d'une fiche ou rattachée à une parution
    (`editions_deezer`) n'est plus orpheline non plus ; et un rattachement PROPOSÉ à une fiche tombe quand
    la page est déjà à une AUTRE (R3, 2026-10-27 : les pages de #12092,
    rattachées à #8199 par la règle du panneau le 2026-10-26)."""
    preuves = s["preuves"] or {}
    if s["detecteur"] in _CODES_DEEZER_PISTE_ORPHELINE:
        piste = preuves.get("piste_deezer")
        if piste is not None and piste in editions_deezer:
            return True
        if s["track_id"] is not None:
            # Un rattachement PROPOSÉ à une fiche : résolu si c'est elle qui
            # porte la piste — et sans objet si c'est une autre.
            track = par_id.get(s["track_id"])
            return track is not None and piste is not None and piste in ids_deezer
        return piste in ids_deezer
    if s["detecteur"] == "deezer_link_review":
        from types import SimpleNamespace

        from src.services.ecarts_deezer import _lien_a_revoir

        track = par_id.get(s["track_id"])
        duree = ((preuves.get("ecart") or {}).get("piste") or {}).get("duration")
        if track is None or duree is None:
            return False
        piste = preuves.get("piste_deezer")
        if piste is not None and track.deezer_id != piste:
            return True  # le lien a été délié ou remplacé depuis (A2H « Blues »)
        return _lien_a_revoir(SimpleNamespace(duration=duree), track) is None
    return False


def _cas_des_signalements(
    signalements,
    ids_disco: set,
    tracks=None,
    editions_deezer: frozenset = frozenset(),
    decisions_kworb: dict | None = None,
    disques_deezer_refuses: frozenset = frozenset(),
) -> list[Cas]:
    """Un signalement dont la fiche a disparu depuis le run (fusion,
    suppression) n'a plus d'objet ; avec `tracks`, ceux que l'état présent
    dément non plus (`_signalement_resolu`). `editions_deezer` = pages Deezer
    notées en édition d'une fiche (`track_editions`) ; `decisions_kworb` =
    décisions Kworb de l'artiste (`KworbLinksManager.load`), qui règlent les
    signalements Kworb décidés depuis le run (`update_kworb.signalement_resolu`) ;
    `disques_deezer_refuses` = les disques refusés à la main, dont plus aucune
    piste n'est proposée (*DS2 - Track by Track Commentary*, refusé le
    2026-12-21, tenait encore 30 cas au panneau jusqu'au prochain run)."""
    from src.utils.update_kworb import CODES_DECIDABLES, signalement_resolu

    partages = None
    if tracks is not None and any(s["detecteur"] in _CODES_ID_PARTAGE for s in signalements):
        partages = ids_spotify_encore_partages(tracks)
    par_id = {t.id: t for t in tracks or []}
    ids_deezer = {t.deezer_id for t in tracks or [] if t.deezer_id}

    def vivant(s) -> bool:
        if s["track_id"] is not None and s["track_id"] not in ids_disco:
            return False
        if (
            s["detecteur"].startswith("deezer_")
            and (s["preuves"] or {}).get("album_deezer") in disques_deezer_refuses
        ):
            return False
        if partages is not None and s["detecteur"] in _CODES_ID_PARTAGE:
            return (s["preuves"] or {}).get("spotify_id") in partages
        if decisions_kworb is not None and s["detecteur"] in CODES_DECIDABLES:
            track = par_id.get(s["track_id"])
            if signalement_resolu(s["detecteur"], s["preuves"] or {}, track, decisions_kworb):
                return False
        if tracks is not None:
            return not _signalement_deezer_resolu(s, par_id, ids_deezer, editions_deezer)
        return True

    return [
        Cas(
            s["detecteur"],
            s["track_id"],
            s["morceau"] or "",
            (s["motif"] or "") + _vote_de_parution(s, par_id),
            s["impact"] or 0,
            s["preuves"] or {},
            s["cle"],
            nature_de(s["detecteur"]),
        )
        for s in signalements
        if vivant(s)
    ]


def _vote_de_parution(s, par_id: dict) -> str:
    """Le vote des catalogues sur une PARUTION Deezer à confirmer, ajouté au
    motif (2026-10-13) : confirmée par deux catalogues, le rattachement est
    sûr ; démentie par deux, c'est une autre version."""
    if s["detecteur"] != "deezer_link_candidate":
        return ""
    track = par_id.get(s["track_id"])
    preuves = s["preuves"] or {}
    duree = ((preuves.get("ecart") or {}).get("piste") or {}).get("duration")
    if track is None or not duree:
        return ""
    vote = voter({**durees_du_vote(track), "deezer": duree}, duree, editions=_editions(track))
    if vote.nature == SOUTENUE and len(vote.pour) >= 2:
        return f" — durée confirmée par {', '.join(sorted(vote.pour))} : rattachement sûr"
    if vote.nature == ISOLEE:
        return f" — durée Deezer démentie par {vote.dementie_par()} : autre version probable"
    return ""
