"""Liens Deezer d'une fiche : à confirmer, ou à délier."""

from __future__ import annotations

from src.services.panneau.modele import ECART_FICHIER_S, ECART_VERSION_S, Arbitrage
from src.services.panneau.regles.deezer_fiches import fiche_de_la_place_restante
from src.services.panneau.regles.durees import _dementie, _durees, politique_durees
from src.utils.version_descriptors import titre_d_original, titre_generique
from src.utils.vote_durees import FRAGILES, SOUTENUE, famille, voter

# ── Liens Deezer ────────────────────────────────────────────────────────────


def _autre_que_la_page_deezer_de_la_fiche(track, piste) -> str | None:
    """La fiche a déjà SA page Deezer, dont la durée est confirmée par un
    autre catalogue lu par son ID (Spotify, Apple) ; la piste candidate, une
    AUTRE page au même titre, a un autre ISRC et s'en écarte de plus de
    `ECART_VERSION_S` : c'est une autre version (2026-10-31, DL1). Le vote
    général ne le voyait pas : il remplace la durée Deezer de la fiche par
    celle de la candidate, et il ne reste que Spotify, une voix. La raison,
    sinon None."""
    duree, isrc = piste.get("duration"), (piste.get("isrc") or "").upper()
    if not (duree and isrc and track.isrc and track.deezer_id):
        return None
    if str(track.deezer_id) == str(piste.get("id")) or isrc == str(track.isrc).upper():
        return None
    if not titre_d_original(track.title):
        return None
    durees = _durees(track)
    sienne = durees.get("deezer")
    temoins = [
        s
        for s in ("spotify_web", "apple_music")
        if sienne and durees.get(s) and abs(int(durees[s]) - int(sienne)) <= ECART_FICHIER_S
    ]
    if not temoins or abs(int(duree) - int(sienne)) <= ECART_VERSION_S:
        return None
    return (
        f"page de la fiche {track.deezer_id} : {sienne} s = {', '.join(temoins)} ; "
        f"candidate {piste.get('id')} : {duree} s, ISRC {isrc} ≠ {track.isrc}"
    )


def _seconde_page_du_meme_enregistrement(track, piste, vote, meme_titre) -> str | None:
    """La fiche a déjà SA page Deezer ; la candidate est une AUTRE page au même
    titre (deux originaux), dont le vote des catalogues SOUTIENT la durée par
    deux voix indépendantes de Deezer (MC Solaar « Clic clic » : single 2011
    à 175 s, Apple et Spotify à 172 s ; 2026-10-31). Une seconde page du même
    enregistrement est une ÉDITION, avec sa durée (décision utilisateur
    2026-10-19) — exactement ce que le motif du cas annonçait (« rattachement
    sûr », `revue._vote_de_parution`). La raison, sinon None."""
    if not (meme_titre and vote and vote.nature == SOUTENUE and track.deezer_id):
        return None
    if str(track.deezer_id) == str(piste.get("id")):
        return None
    if not (titre_d_original(track.title) and titre_d_original(piste.get("title"))):
        return None
    voix = sorted(s for s in vote.pour if famille(s) != famille("deezer"))
    if len(voix) < 2:
        return None
    return (
        f"page {piste.get('id')} ({piste.get('duration')} s) soutenue par "
        f"{', '.join(voix)} ; la fiche garde sa page {track.deezer_id}"
    )


def _hors_du_disque_de_la_fiche(track, ecart: dict, ctx):
    """La parution proposée est-elle sur un AUTRE disque que celui de la fiche
    (2026-11-02, skits récurrents d'Eminem : « Steve Berman (Skit) » de *The
    Eminem Show* rattaché en édition à celui de *Relapse*, « Paul (Skit) »
    d'*Encore* à celui du *Slim Shady LP*) ? Rend False si rien ne l'écarte,
    sinon l'arbitrage (None = l'humain) :

    - une AUTRE fiche de l'artiste, du disque de la piste, au même titre de
      base et à sa durée (± 2 s), unique : la piste est la sienne → ✓ Normal ;
    - un titre générique hors du disque de la fiche ne se rattache jamais
      (règle des titres génériques) → ✓ Normal ;
    - un titre générique dont la fiche n'a pas d'album : l'humain.

    Les deux fiches doivent être jugées sur le disque : la règle « même ISRC »
    ou une durée lue par l'ID déjà posé ne prouvent rien si cet ID est celui
    de l'autre disque."""
    from src.utils.version_descriptors import meme_disque, meme_titre_normalise, titre_de_base

    piste, album = ecart.get("piste") or {}, ecart.get("album") or {}
    disque, titre = album.get("title"), piste.get("title") or ""
    if not disque or meme_disque(track.album, disque):
        return False
    base, duree = titre_de_base(titre), piste.get("duration")
    if base and duree and ctx is not None:
        siennes = [
            t
            for t in ctx.disco
            if t.id != track.id
            and meme_disque(t.album, disque)
            and meme_titre_normalise(titre_de_base(t.title), base)
            and t.duration
            and abs(int(t.duration) - int(duree)) <= ECART_FICHIER_S
        ]
        if len(siennes) == 1:
            return Arbitrage(
                "piste d'une autre fiche (même disque) : ne pas rattacher",
                "normal",
                f"« {titre} » de « {disque} » ({duree} s) = « {siennes[0].title} » "
                f"#{siennes[0].id} ({siennes[0].duration} s)",
                regle="lien_deezer.autre_fiche_du_disque",
            )
    generique = titre_generique(titre) or ecart.get("matched_by") == "title_generique"
    if not generique:
        return False
    if not track.album:
        return None
    return Arbitrage(
        "titre générique d'un autre disque : ne pas rattacher",
        "normal",
        f"« {titre} » de « {disque} », fiche sur « {track.album} »",
        regle="lien_deezer.generique_d_un_autre_disque",
    )


def _generique_nomme_par_son_disque(titre: str | None, track, ctx) -> bool:
    """PUR. La piste Deezer au titre générique (« Interlude ») est la fiche que
    Genius nomme de son disque (« Interlude (HLM Rezidants) »), sur ce même
    disque (l'appelant a écarté un autre disque), et aucune AUTRE fiche du
    disque ne porte ce titre (2026-12-09, Dicidens : piste 6, 75 s, = la vidéo
    de la page, 75 s, restée à l'humain)."""
    from src.utils.version_descriptors import (
        meme_disque,
        titre_generique,
        titre_sans_son_disque,
        titres_equivalents,
    )

    if not titre or not titre_generique(titre) or not track.album:
        return False
    sans = titre_sans_son_disque(track.title, track.album)
    if sans == track.title or not titres_equivalents(titre, sans):
        return False
    autres = [
        t
        for t in (ctx.disco if ctx is not None else ())
        if t.id != track.id
        and meme_disque(t.album, track.album)
        and titres_equivalents(titre, titre_sans_son_disque(t.title, t.album))
    ]
    return not autres


def _temoin_d_un_generique(source: str, track) -> bool:
    """PUR. Une durée qui prouve un générique : celle d'un catalogue, ou celle
    de la vidéo du lien quand la page Genius l'a désignée (`genius_media`)."""
    if famille(source) != "youtube":
        return True
    return source == "youtube_video" and track.youtube_url_source == "genius_media"


def politique_liens_deezer(cas, track, _ctx):
    """Parution à confirmer : rattacher si l'ISRC est celui de la fiche, ou si
    une durée indépendante la confirme à 2 s ET que les titres désignent le
    même enregistrement ; refuser si le vote la dément (autre version). Lien à
    revoir : garder si le vote confirme la durée Deezer (délier se juge au seuil
    des retraits, `_arbitrage_du_lien`)."""
    from src.utils.version_descriptors import (
        edition_de_diffusion,
        socle_du_titre,
        titres_equivalents,
    )

    if track is None:
        return None
    ecart = cas.preuves.get("ecart") or {}
    piste = ecart.get("piste") or {}
    if cas.detecteur == "deezer_link_candidate":
        hors_disque = _hors_du_disque_de_la_fiche(track, ecart, _ctx)
        if hors_disque is not False:
            return hors_disque
        restante = fiche_de_la_place_restante(piste, ecart.get("album") or {}, _ctx)
        if restante is not None and restante is not track:
            return Arbitrage(
                f"piste de « {restante.title} » (place restante du disque) : rattacher",
                "deezer_rattacher_fiche",
                f"« {piste.get('title')} » place {piste.get('position')}, "
                f"{piste.get('duration')} s ; #{restante.id} {restante.duration} s, sans place",
                cible_id=restante.id,
                regle="lien_deezer.place_restante",
            )
    duree, isrc = piste.get("duration"), (piste.get("isrc") or "").upper()
    durees = {s: d for s, d in _durees(track).items() if s != "deezer"}
    editions = tuple(track.durees_editions or ())
    vote = voter({**durees, "deezer": duree}, duree, editions=editions) if duree else None
    if cas.detecteur == "deezer_link_review":
        if vote and vote.nature == SOUTENUE:
            return Arbitrage(
                "garder le lien",
                "normal",
                f"{duree} s confirmée",
                regle="lien_deezer.duree_confirmee",
            )
        return None
    meme_titre = titres_equivalents(piste.get("title"), track.title)
    au_nom_du_disque = (
        not meme_titre
        and cas.detecteur == "deezer_link_candidate"
        and _generique_nomme_par_son_disque(piste.get("title"), track, _ctx)
    )
    meme_titre = meme_titre or au_nom_du_disque
    if isrc and track.isrc and isrc == str(track.isrc).upper() and meme_titre:
        return Arbitrage(
            "rattacher",
            "deezer_appliquer",
            "même ISRC, même titre",
            regle="lien_deezer.meme_isrc",
        )
    titre_piste = piste.get("title") or ""
    edition = edition_de_diffusion(titre_piste)
    if edition and titres_equivalents(socle_du_titre(titre_piste), track.title):
        # Décision utilisateur 2026-10-19 : radio edit, version radio = UNE
        # fiche, la parution en ÉDITION avec SA durée — l'écart ne dément rien.
        return Arbitrage(
            "rattacher en ÉDITION (sa durée propre)",
            "deezer_appliquer",
            f"« {edition} » de « {track.title} »",
            regle="lien_deezer.edition_de_diffusion",
        )
    accord = sorted(
        s
        for s, d in durees.items()
        if s not in FRAGILES and d and duree and abs(d - duree) <= ECART_FICHIER_S
    )
    # L'accord d'un seul témoin ne suffit pas s'il est lui-même démenti (Flynt
    # « J'éclaire ma ville » : Deezer 159 s = la vidéo isolée, fiche à 265 s).
    if au_nom_du_disque:
        # Un générique ne se prouve que par un catalogue, ou par la vidéo que
        # SA page Genius désigne — jamais par une vidéo de la recherche.
        accord = [s for s in accord if _temoin_d_un_generique(s, track)]
    if accord and meme_titre and vote and vote.nature == SOUTENUE:
        return Arbitrage(
            "rattacher",
            "deezer_appliquer",
            f"{duree} s = {', '.join(accord)}, même titre",
            regle="lien_deezer.duree_et_titre",
        )
    seconde = _seconde_page_du_meme_enregistrement(track, piste, vote, meme_titre)
    if seconde:
        return Arbitrage(
            "rattacher en ÉDITION (sa durée propre)",
            "deezer_appliquer",
            seconde,
            regle="lien_deezer.seconde_page",
        )
    autre_version = _autre_que_la_page_deezer_de_la_fiche(track, piste)
    if autre_version:
        return Arbitrage(
            "autre version : ne pas rattacher",
            "normal",
            autre_version,
            regle="lien_deezer.autre_que_la_page",
        )
    if duree and _dementie({**durees, "deezer": duree}, "deezer", editions, 2) is not None:
        return Arbitrage(
            "autre version : ne pas rattacher",
            "normal",
            f"Deezer {duree} s démentie par {vote.dementie_par()}",
            regle="lien_deezer.duree_dementie",
        )
    return None


# ── Famille « liens Deezer » (délier) — branchée le 2026-10-29 ─────────────

#: Délier un lien Deezer que la durée dément, au seuil des RETRAITS validés
#: (3 catalogues indépendants d'accord, plus de 10 s) ; garder (✓ Normal) un
#: lien à revoir que plusieurs catalogues confirment. Originaux sans
#: ambiguïté seulement.
REGLES_LIENS_DEEZER = frozenset(
    {
        ("duree_deezer", "delier_deezer"),
        ("deezer_link_review", "delier_deezer"),
        ("deezer_link_review", "normal"),
        # 2026-12-21 : `_lien_deezer_a_garder`.
        ("duree_deezer", "normal"),
    }
)


def _lien_deezer_a_garder(track, duree) -> Arbitrage | None:
    """Un lien Deezer qu'aucune règle ne délie se GARDE (2026-12-21) quand
    aucune durée contraire ne désigne une autre version :
      · tous les témoins solides contraires sont à `ECART_VERSION_S` au plus :
        deux fichiers du même enregistrement (fondu, silence) — le pendant de
        `EDITION_SPOTIFY_NORMALE`. Mesuré sur toute la base : l'audio du LRC,
        témoin indépendant, donne raison à Deezer 7 fois sur 15 ;
      · ou le seul contraire est `ytmusic`, la durée d'une recherche de paroles
        PAR LE TITRE, que Deezer lu par son ID dément déjà dans le verdict de la
        colonne (`reconcile.ytm_dementie_par_les_catalogues`) — trois
        « Enfant du destin … - Acoustic » de Médine à la même 208 s."""
    if not duree:
        return None
    contre = {
        s: int(d)
        for s, d in _durees(track).items()
        if s not in FRAGILES
        and s not in ("deezer", "legacy", "heritage")
        and d
        and abs(int(d) - int(duree)) > ECART_FICHIER_S
    }
    if not contre:
        return None
    lus = ", ".join(f"{s} {d} s" for s, d in sorted(contre.items()))
    if set(contre) == {"ytmusic"}:
        return Arbitrage(
            "garder le lien : seule une recherche par titre le contredit",
            "normal",
            f"Deezer {duree} s, lu par son ID ; contre : {lus}",
            regle="lien_deezer.recherche_seule_contre",
        )
    if all(abs(d - int(duree)) <= ECART_VERSION_S for d in contre.values()):
        return Arbitrage(
            "garder le lien : deux fichiers du même enregistrement",
            "normal",
            f"Deezer {duree} s ; {lus}, à {ECART_VERSION_S} s au plus",
            regle="lien_deezer.deux_fichiers",
        )
    return None


def arbitrage_liens_deezer(cas, track, ctx) -> Arbitrage | None:
    """L'arbitrage d'un lien Deezer : délier ou garder sur les preuves
    (`_arbitrage_du_lien`), sinon garder ce que rien ne donne à une autre
    version (`_lien_deezer_a_garder`)."""
    arbitrage = _arbitrage_du_lien(cas, track, ctx)
    if arbitrage is not None or track is None:
        return arbitrage
    if cas.detecteur == "duree_deezer":
        return _lien_deezer_a_garder(track, _durees(track).get("deezer"))
    if cas.detecteur == "deezer_link_review":
        piste = ((cas.preuves or {}).get("ecart") or {}).get("piste") or {}
        return _lien_deezer_a_garder(track, piste.get("duration"))
    return None


def _arbitrage_du_lien(cas, track, ctx) -> Arbitrage | None:
    """Le démenti ne vient que des OBSERVATIONS d'autres catalogues que Deezer,
    jamais de la colonne de la fiche (souvent la durée Deezer elle-même : le
    piège de « Comfy », où le gate comparait à la colonne)."""
    if cas.detecteur not in ("duree_deezer", "deezer_link_review") or track is None:
        return None
    if not titre_d_original(track.title):
        return None
    if cas.detecteur == "duree_deezer":
        arbitrage = politique_durees(3)(cas, track, ctx)
        if arbitrage is None or arbitrage.action != "delier_deezer":
            return None
        return Arbitrage(
            "délier Deezer (autre version)",
            "delier_deezer",
            arbitrage.raison,
            regle="lien_deezer.delier_vote_des_durees",
        )
    piste = ((cas.preuves or {}).get("ecart") or {}).get("piste") or {}
    if not titre_d_original(piste.get("title")):
        return None
    duree = piste.get("duration")
    if not duree:
        return None
    durees = {s: d for s, d in _durees(track).items() if s != "deezer"}
    editions = tuple(track.durees_editions or ())
    ref = _dementie({**durees, "deezer": duree}, "deezer", editions, 3)
    if ref is not None and abs(int(duree) - ref) > ECART_VERSION_S:
        vote = voter({**durees, "deezer": duree}, duree, editions=editions)
        return Arbitrage(
            "délier (autre version)",
            "delier_deezer",
            f"Deezer {duree} s contre {ref} s ({vote.dementie_par()})",
            regle="lien_deezer.delier_duree_de_la_piste",
        )
    arbitrage = politique_liens_deezer(cas, track, ctx)
    if arbitrage is not None and arbitrage.action == "normal":
        return arbitrage
    # Démenti par des sources FRAGILES seules (Discogs, SongBPM — souvent la
    # colonne : le piège de « Comfy ») et par aucun catalogue solide : le lien
    # tient (Kanye « I CAN'T WAIT » : Deezer 137 s, colonne SongBPM 127 s).
    vote = voter({**durees, "deezer": duree}, duree, editions=editions)
    if vote is not None and not vote.contre and vote.fragiles_contre:
        fragiles = ", ".join(f"{s} {d} s" for s, d in sorted(vote.fragiles_contre.items()))
        return Arbitrage(
            "garder le lien : seules des sources fragiles le contredisent",
            "normal",
            f"Deezer {duree} s ; contre : {fragiles} ; aucun catalogue solide contre",
            regle="lien_deezer.fragiles_seules_contre",
        )
    return None
