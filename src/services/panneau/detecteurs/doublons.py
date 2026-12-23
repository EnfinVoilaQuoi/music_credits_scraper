"""Doublons : même titre, même place, même enregistrement sous deux pages."""

from __future__ import annotations

import re

from src.utils.concordance_paroles import (
    SEUIL_FAUX_BIGRAMMES,
    paroles_de_reference,
    recouvrement_bigrammes,
)
from src.utils.title_matching import cle_album, normalize_title
from src.utils.version_descriptors import (
    meme_titre_a_la_graphie_pres,
    meme_titre_de_base,
    meme_version,
    titre_de_base,
    titre_generique,
)
from src.utils.video_nommee import _mots
from src.utils.vote_durees import TOLERANCE_S


def _titre_sans_feat(titre: str | None) -> str:
    """« Cavaliero (Feat. Koba LaD) » et « CAVALIERO » : la même fiche en double,
    pas une autre fiche."""
    return cle_doublon(re.sub(r"[\(\[]\s*(?:feat|ft)\b[^\)\]]*[\)\]]", "", titre or "", flags=re.I))


def cle_doublon(titre: str | None) -> str:
    """Le titre à la casse, aux accents et à la ponctuation près — mais AVEC ses
    descripteurs : « Heartless » et « Heartless (Live) » sont deux fiches
    légitimes (`normalize_title` les confondait : 465 faux doublons chez Kanye)."""
    return _mots(titre).replace(" ", "")


def _interprete(track) -> str:
    """L'interprète de la fiche : depuis e36 le titre n'est plus une identité,
    deux « Heartless » (l'original, une reprise d'un tiers) sont légitimes."""
    return cle_doublon(track.primary_artist_name) if track.is_featuring else ""


def _index_doublons(disco) -> dict[tuple, list]:
    index: dict[tuple, list] = {}
    for t in disco:
        if not t.secondary_role:
            index.setdefault((cle_doublon(t.title), _interprete(t)), []).append(t)
    return index


def _disques_distincts(a, b) -> bool:
    """Deux fiches rangées sur deux disques DIFFÉRENTS (ni sans album, ni
    éditions d'un même disque — « BULLY » / « BULLY - DELUXE ») : deux morceaux
    au même titre, pas un doublon (« Intro » de College Dropout et de
    Graduation, « OUTSIDE » de 2016 et de JACKBOYS 2 — relevé le 2026-09-28)."""
    ca, cb = cle_album(a.album), cle_album(b.album)
    return bool(ca and cb) and not (ca.startswith(cb) or cb.startswith(ca))


def _paroles_distinctes(a, b) -> bool:
    """Les paroles Genius des deux pages DÉMENTENT le doublon : moins de
    `SEUIL_FAUX_BIGRAMMES` de paires de mots communes (l'oracle des LRC : deux
    morceaux différents y tombent à 99 %). Deux morceaux au même titre, pas un
    doublon (« Famous » de *The Life of Pablo* et celui avec Playboi Carti et
    Future, 3 % ; 2026-10-29). Sans paroles jugeables, rien n'est dit."""
    ra = paroles_de_reference(a.lyrics.text, a.lyrics.source)
    rb = paroles_de_reference(b.lyrics.text, b.lyrics.source)
    paires = recouvrement_bigrammes(ra, rb) if ra and rb else None
    return paires is not None and paires < SEUIL_FAUX_BIGRAMMES


def doublon_de_titre(track, ctx):
    """Deux fiches de l'artiste au même titre, à la casse et à la ponctuation
    près (Booba « 3G » / « 3 G ») : doublon à fusionner, ou deux morceaux
    distincts à renommer. UN cas par groupe, porté par la fiche d'identifiant le
    plus bas (une paire en faisait deux, 2026-09-28)."""
    if track.secondary_role:
        return None
    cle = (cle_doublon(track.title), _interprete(track))
    autres = [
        t
        for t in ctx.memo("doublons", lambda: _index_doublons(ctx.disco)).get(cle, [])
        if t is not track
        and not (t.genius_id and track.genius_id and t.genius_id == track.genius_id)
        and not _disques_distincts(t, track)
        and not _paroles_distinctes(t, track)
    ]
    if autres and any(
        t.id is not None and track.id is not None and t.id < track.id for t in autres
    ):
        return None
    if cle[0] and autres:
        return (
            f"même titre que « {autres[0].title} »"
            + (f" ({autres[0].album})" if autres[0].album else " (sans album)")
            + (f" (+{len(autres) - 1})" if len(autres) > 1 else "")
            + (f" — celle-ci : {track.album}" if track.album else ""),
            {"autres": [t.id for t in autres]},
        )
    return None


def doublon_inedit(track, ctx):
    """« X (Unreleased) » à côté de « X » : normalement fusionnés en fin de run
    discographie (`inedits.doublons_inedits`) — un reste ici est un run
    interrompu."""
    from src.utils.inedits import doublons_inedits

    paires = ctx.memo("inedits", lambda: {id(a): g for a, g in doublons_inedits(ctx.disco)})
    gardee = paires.get(id(track))
    if gardee is not None:
        return (f"inédit en double de « {gardee.title} »", {"garde": gardee.id})
    return None


def _index_des_places(ctx) -> dict[tuple, list]:
    """`{emplacement: [fiche]}` des places COMPARABLES de la discographie."""
    from src.utils.positions_disque import cle_d_emplacement

    par_id = {t.id: t for t in ctx.disco if t.id is not None}
    index: dict[tuple, list] = {}
    for tid, places in ctx.positions.items():
        if tid not in par_id:
            continue
        for p in places:
            cle = cle_d_emplacement(p)
            if cle is not None and par_id[tid] not in index.setdefault(cle, []):
                index[cle].append(par_id[tid])
    return index


#: Deux durées d'une même prise (± 2 s, comme le départage des prises du gate
#: Spotify et la garde `titre_annee`).
MEME_PRISE_S = 2


def _meme_cle_doublon(a, b) -> bool:
    return (cle_doublon(a.title), _interprete(a)) == (cle_doublon(b.title), _interprete(b))


def verdict_de_place(a, b) -> str:
    """Ce que disent deux fiches à la même place : la place seule ne prouve rien
    (mesuré le 2026-10-30 sur toute la base : 6 paires, 3 doublons, 2 liens de
    parution faux — « Par Amour » de Dinos rangé sur *Dans ma bulle* de Diam's,
    « Loup noir (A COLORS SHOW) » sur le single « Loup noir » —, 1 à juger par
    Genius), d'où un cas à l'humain, la durée et la version en appui."""
    if a.duration and b.duration and abs(a.duration - b.duration) > TOLERANCE_S:
        return (
            f"durées {a.duration} s / {b.duration} s : deux morceaux, un lien de parution est faux"
        )
    if not meme_version(a.title, b.title):
        return "deux versions : un lien de parution est faux"
    if not (a.duration and b.duration):
        return "même version, durée inconnue"
    if abs(a.duration - b.duration) > MEME_PRISE_S:
        return f"même version, durées voisines ({a.duration} s / {b.duration} s)"
    deux_pages = bool(a.genius_id and b.genius_id)
    return f"même durée ({a.duration} s), même version : un seul morceau ?" + (
        " — deux pages Genius, à juger d'abord par ce qu'en dit Genius" if deux_pages else ""
    )


def meme_place(track, ctx):
    """Deux fiches de l'artiste au MÊME emplacement d'un même disque (même
    parution, même disque, même numéro, numérotation comparable : Deezer ou
    Apple — 2026-10-30, WIP « le numéro de piste comme preuve »). Un seul
    morceau, ou un lien de parution faux : jamais deux morceaux à la même
    place. Les paires au même titre sont aux 👯, qui affichent déjà la place
    (`_appoint_des_places`). Une ligne de rôle secondaire en est (« Par Amour »
    de Dinos, choeurs de Diam's : son lien de parution peut être faux aussi).
    UN cas par paire, porté par la fiche d'identifiant le plus bas."""
    from src.utils.positions_disque import cle_d_emplacement

    if track.id is None:
        return None
    index = ctx.memo("places", lambda: _index_des_places(ctx))
    for p in ctx.positions.get(track.id) or []:
        cle = cle_d_emplacement(p)
        for autre in index.get(cle, []) if cle else []:
            if (
                autre is track
                or autre.id < track.id
                or (autre.genius_id and autre.genius_id == track.genius_id)
                or _meme_cle_doublon(autre, track)
            ):
                continue
            piste = f"{cle[1]}-{cle[2]}" if cle[1] != 1 else str(cle[2])
            return (
                f"même place que « {autre.title} » sur « {p['title']} » (piste {piste}) — "
                + verdict_de_place(track, autre),
                {
                    "autres": [autre.id],
                    "parution": cle[0],
                    "piste": piste,
                    "empreinte": f"{autre.genius_id or f't{autre.id}'}|{cle[0]}|{piste}",
                },
            )
    return None


def _a_la_meme_place(a, b, ctx) -> bool:
    """Les deux fiches partagent un emplacement : c'est un 📀 `meme_place`."""
    from src.utils.positions_disque import cle_d_emplacement

    cles = {cle_d_emplacement(p) for p in ctx.positions.get(a.id) or []} - {None}
    return any(cle_d_emplacement(p) in cles for p in ctx.positions.get(b.id) or [])


def _ids_de_catalogue(t) -> set:
    return {x for x in (t.spotify_id, t.deezer_id, t.isrc) if x}


def _premier_mot(titre: str) -> str:
    mots = normalize_title(titre).split()
    return mots[0] if mots else ""


def _index_pages_genius(ctx) -> dict[str, list]:
    """`{premier mot du titre de base: [page]}` : un tri
    grossier, `meme_titre_de_base` juge ensuite."""
    index: dict[str, list] = {}
    for t in ctx.disco:
        base = titre_de_base(t.title) if t.genius_id else None
        if base:
            index.setdefault(_premier_mot(base), []).append(t)
    return index


def verdict_page_et_plateforme(page, fiche) -> str:
    """Ce que les durées disent d'une fiche Genius et d'une fiche sans page au
    même titre de base (`page_et_fiche_plateforme`)."""
    if not _ids_de_catalogue(page):
        if page.duration and fiche.duration and abs(page.duration - fiche.duration) <= MEME_PRISE_S:
            return (
                f"même durée ({fiche.duration} s), la page n'a aucun identifiant : la fiche "
                "sans page porte sans doute les siens — doublon, à fusionner vers la page"
            )
        return "la page n'a aucun identifiant de catalogue : doublon ou autre prise ?"
    if not (page.duration and fiche.duration):
        return "deux identifiants de catalogue, durée inconnue"
    if abs(page.duration - fiche.duration) <= MEME_PRISE_S:
        return (
            f"même durée ({fiche.duration} s), deux identifiants : deux parutions du même "
            "enregistrement (édition) ou un doublon"
        )
    return (
        f"durées {page.duration} s (page) / {fiche.duration} s (sans page) : une édition — "
        "laquelle est l'original, celle de la page ou l'autre (forme « Make Her Say ») ?"
    )


def skits_de_deux_disques(page, fiche) -> bool:
    """Un skit RÉCURRENT : la page se dit skit, les deux fiches sont rangées
    sur des disques différents et leurs durées (verdicts des catalogues) diffèrent
    au-delà d'une même prise (`MEME_PRISE_S`) — deux enregistrements, pas une édition (« Paul »
    de *The Marshall Mathers LP*, 11 s, et « Paul (Skit) » de *The Slim Shady
    LP*, 15 s ; décision utilisateur 2026-11-13). Un disque inconnu ne dit rien."""
    from src.utils.version_descriptors import est_skit, meme_disque

    if not (est_skit(page.title) or est_skit(fiche.title)):
        return False
    if not (page.album and fiche.album) or meme_disque(page.album, fiche.album):
        return False
    if not (page.duration and fiche.duration):
        return False
    return abs(page.duration - fiche.duration) > MEME_PRISE_S


def page_et_fiche_plateforme(track, ctx):
    """Forme « Make Her Say » (WIP, demande utilisateur 2026-10-26) : une fiche
    SANS page Genius (créée depuis une plateforme) et une fiche Genius de
    l'artiste au même titre de base — même version, aux sous-titres et
    éditions de diffusion près, mêmes parties, même interprète principal —,
    sans identifiant de catalogue commun (`id_catalogue_partage` les juge).
    La fiche sans page peut porter l'ORIGINAL pendant que la page porte une
    édition (« Make Her Say », 2026-10-25), ou être un simple doublon de la
    page. Un titre générique n'est rapproché que sur le même disque ; une paire
    à la même place d'un disque est au 📀. Mesuré le 2026-10-30 : 5 cas (4
    doublons dont la page n'a aucun identifiant, 1 session Deezer « Mr. Ocho
    (Enregistré à Paris) »), plus 3 au 📀 ; tous à l'humain : la fusion n'est
    pas réversible."""
    if track.genius_id or track.genius_url or not _ids_de_catalogue(track):
        return None
    base = titre_de_base(track.title)
    if not base:
        return None
    index = ctx.memo("pages_par_titre_de_base", lambda: _index_pages_genius(ctx))
    for page in index.get(_premier_mot(base), []):
        if (
            page is track
            or not meme_titre_de_base(page.title, track.title)
            or _interprete(page) != _interprete(track)
            or _ids_de_catalogue(page) & _ids_de_catalogue(track)
            or (titre_generique(base) and cle_album(page.album) != cle_album(track.album))
            or _a_la_meme_place(page, track, ctx)
            or skits_de_deux_disques(page, track)
        ):
            continue
        return (
            f"fiche sans page Genius, même titre que la page « {page.title} »"
            + (f" ({page.album})" if page.album else "")
            + " — "
            + verdict_page_et_plateforme(page, track),
            {"autres": [page.id], "empreinte": f"g{page.genius_id}"},
        )
    return _ressortie_a_la_graphie_pres(track, ctx)


def _index_pages_par_disque(ctx) -> dict[str, list]:
    index: dict[str, list] = {}
    for t in ctx.disco:
        if t.genius_id and (cle := cle_album(t.album)):
            index.setdefault(cle, []).append(t)
    return index


def _ressortie_a_la_graphie_pres(track, ctx):
    """La forme des RESSORTIES (2026-11-26) : une mixtape lue par Genius,
    ressortie des années plus tard sur les plateformes, où Deezer a créé une
    seconde fiche sous une autre GRAPHIE du titre (« Hémophile » / « Hémophiles »
    de Kaaris sur Z.E.R.O, « Épouventail » / « Épouvantail » d'Aketo) — que
    `meme_titre_de_base` ne rapproche pas. Seulement sur le MÊME disque (la
    graphie seule ne prouve rien d'un disque à l'autre), mêmes gardes que le
    titre de base. Mesuré le 2026-11-26 : 50 paires sur 73 rapprochées sur un
    même disque, toutes des graphies d'un même morceau. À l'humain : la fusion
    n'est pas réversible."""
    cle = cle_album(track.album)
    if not cle:
        return None
    index = ctx.memo("pages_par_disque", lambda: _index_pages_par_disque(ctx))
    for page in index.get(cle, []):
        if (
            page is track
            or not meme_titre_a_la_graphie_pres(page.title, track.title)
            or _interprete(page) != _interprete(track)
            or _ids_de_catalogue(page) & _ids_de_catalogue(track)
            or _a_la_meme_place(page, track, ctx)
        ):
            continue
        return (
            f"fiche sans page Genius sur « {track.album} », même titre à la graphie près "
            f"que la page « {page.title} » (ressortie sur les plateformes ?) — "
            + verdict_page_et_plateforme(page, track),
            {"autres": [page.id], "empreinte": f"g{page.genius_id}"},
        )
    return None


def meme_enregistrement(track, ctx):
    """Deux fiches de l'artiste aux titres que le juge ne rapproche pas, aux
    paroles Genius à ≥ 90 % et aux durées à ± 2 s, lues par des identifiants
    qu'elles ne partagent pas (`utils.meme_enregistrement`, `ctx.fusions`) : le
    même enregistrement sous deux pages (« Promise Land » / « Promised Land »),
    ou une réédition que le titre nomme mal (« INTERLUDE RELOADED » de Vald) ;
    ou deux fiches au même ISRC dont un titre est joint à l'autre (« 93 Empire »
    de Kery James, `fusion_par_isrc`, versé de `id_partage` le 2026-11-10) ;
    ou deux pages au même texte Genius, ou deux fiches d'un disque au même
    compteur Spotify (versés de `paroles_identiques` et `streams_double` le
    2026-11-11).
    Versé de l'audit le 2026-11-10 : une suspicion d'audit n'avait ni action ni
    mémoire, le « non » de l'utilisateur ne se retenait nulle part. À l'humain :
    la fusion n'est pas réversible ; « ✓ Normal » retient que ce sont deux
    fiches ; « 📎 Noter en édition » garde l'une, l'autre devient son édition
    (`titre_autre` : le sens que les titres désignent). UN cas par paire, porté
    par la fiche d'identifiant le plus bas."""
    paire = ctx.fusions.get(track.id)
    if paire is None:
        return None
    autre = ctx.memo("par_id", lambda: {t.id: t for t in ctx.disco}).get(paire["autre"])
    autre = autre or ctx.pages_supprimees.get(paire["autre"])
    if autre is None:
        return None
    empreinte = f"g{autre.genius_id}" if autre.genius_id else f"t{autre.id}"
    if paire.get("page_recreee"):
        # Pages Genius supprimées (2026-11-23) : la page recréée sous un autre
        # ID que la discographie n'a pas osé rattacher.
        return (
            f"même titre que « {autre.title} »"
            + (f" ({autre.album})" if autre.album else "")
            + f", dont la page Genius #{autre.genius_id}, plus ancienne, est supprimée : "
            "la page recréée par Genius ? — fusionner (garder l'historique de "
            "l'ancienne fiche), ou « ✓ Normal » si ce sont deux morceaux",
            {
                "autres": [autre.id],
                "titre_autre": autre.title,
                "page_recreee": True,
                "empreinte": empreinte,
            },
        )
    if paire.get("isrc"):
        # Versé de `id_partage` (audit) : même ISRC, titre joint à l'autre.
        return (
            f"même ISRC {paire['isrc']} que « {autre.title} », dont le titre est joint à "
            "celui-ci, durées par identifiant à ± 2 s : le même enregistrement sous deux "
            "pages — fusionner ?",
            {
                "autres": [autre.id],
                "titre_autre": autre.title,
                "isrc": paire["isrc"],
                "empreinte": empreinte,
            },
        )
    if paire.get("texte"):
        # Versé de `paroles_identiques` (audit) le 2026-11-11.
        return (
            f"même texte Genius que « {autre.title} »"
            + (f" ({autre.album})" if autre.album else "")
            + ", servi par les deux pages, sans durée par identifiant pour les départager : "
            "doublon de pages Genius ou version que le titre ne nomme pas — fusionner ?",
            {
                "autres": [autre.id],
                "titre_autre": autre.title,
                "texte": True,
                "empreinte": empreinte,
            },
        )
    if paire.get("deux_pages"):
        # Règle 3 (décision utilisateur 2026-11-22).
        return (
            f"même enregistrement que « {autre.title} »"
            + (f" ({autre.album})" if autre.album else "")
            + f" ? {paire['deux_pages']} — fusionner, ou noter l'une en édition de l'autre ?",
            {
                "autres": [autre.id],
                "titre_autre": autre.title,
                "deux_pages": paire["deux_pages"],
                "empreinte": empreinte,
            },
        )
    if paire.get("compteur"):
        # Versé de `streams_double` (audit) le 2026-11-11.
        return (
            f"même compteur Spotify ({paire['compteur']:,}) que « {autre.title} », sur le même "
            "disque, sans ID Spotify commun ni durées contraires : le même enregistrement "
            "sous deux fiches — fusionner ?",
            {
                "autres": [autre.id],
                "titre_autre": autre.title,
                "compteur": paire["compteur"],
                "empreinte": empreinte,
            },
        )
    return (
        f"mêmes paroles Genius que « {autre.title} »"
        + (f" ({autre.album})" if autre.album else "")
        + f" à {paire['paroles']:.0%}, durées par identifiant à {paire['ecart']} s : "
        "le même enregistrement sous deux pages — fusionner ?",
        {
            "autres": [autre.id],
            "titre_autre": autre.title,
            "paroles": paire["paroles"],
            "empreinte": empreinte,
        },
    )


_PARENTHESE = re.compile(r"[\(\[]([^\)\]]*)[\)\]]")
