"""Écarts Deezer : la piste se RATTACHE à une fiche existante (original, édition,
prise, générique de son disque).
"""

from __future__ import annotations

from collections.abc import Callable

from src.services.panneau.detecteurs.analyse import cibles_des_rattachements
from src.services.panneau.modele import ECART_FICHIER_S, ECART_VERSION_S, Arbitrage
from src.services.panneau.regles.deezer_credits import credits_de_complaisance
from src.services.panneau.regles.deezer_fiches import (
    TYPES_DU_DISQUE_D_ORIGINE,
    edition_du_meme_disque,
    fiche_de_l_edition_de_support,
    fiche_de_la_place_restante,
    fiche_de_la_prise,
    fiche_de_la_version,
    fiche_du_disque_aux_mots_pres,
    fiche_du_disque_d_un_autre_principal,
    fiche_du_meme_disque,
    fiche_generique_du_disque,
    fiche_sans_duree_du_disque,
    fiches_de_l_isrc,
)
from src.services.panneau.regles.durees import _durees
from src.utils.version_descriptors import titre_generique
from src.utils.vote_durees import FRAGILES, SOUTENUE, famille, voter

# ── Écarts Deezer et propositions Kworb : par CAS TYPIQUE ───────────────────


def politique_ecarts_deezer(
    isrcs_connus: dict, ids_artiste: set, rejoues: set | None = None
) -> Callable:
    """Pas de règle unique : chaque écart est rangé dans un CAS TYPIQUE, avec le
    sens qu'une politique lui donnerait — à valider cas typique par cas typique.
    `isrcs_connus` : {ISRC: titre} de toute la base ; `ids_artiste` : ID Deezer
    de l'artiste (et de ses formations) ; `rejoues` : les `(nature, piste)` que
    le classement D'AUJOURD'HUI produit encore, rejoué hors ligne depuis le brut
    (None : pas de rejeu) — un signalement qu'il ne produit plus est périmé."""
    from src.utils.version_descriptors import nature_de_l_edition, titre_generique
    from src.utils.version_heritage import famille_de

    def juger(cas, _track, _ctx):
        ecart = cas.preuves.get("ecart") or {}
        piste, album = ecart.get("piste") or {}, ecart.get("album") or {}
        titre = piste.get("title") or cas.morceau
        isrc = (piste.get("isrc") or "").upper()
        propre = album.get("artist_id") in ids_artiste
        d = cas.detecteur
        if rejoues is not None and (d.removeprefix("deezer_"), piste.get("id")) not in rejoues:
            return Arbitrage(
                "le classement d'aujourd'hui ne le produit plus : un run Deezer le retire",
                "run",
                "rejeu hors ligne depuis le brut",
                regle="ecart.perime",
            )
        if d in ("deezer_absent", "deezer_album_absent") and not propre:
            return None  # disque d'un autre (collaboratif, label) : l'humain
        if isrc and isrc in isrcs_connus:
            return Arbitrage(
                f"ISRC déjà porté par « {isrcs_connus[isrc]} » : rattacher, ne pas créer",
                "deezer_rattacher_isrc",
                isrc,
                regle="ecart.isrc_connu",
            )
        if d in ("deezer_absent", "deezer_album_absent"):
            if titre_generique(titre):
                return None  # « Intro » d'un disque : l'humain
            return Arbitrage(
                "créer la fiche (disque propre, ISRC inconnu en base)",
                "deezer_appliquer",
                f"disque « {album.get('title')} »"
                + (" — page Genius trouvée" if ecart.get("genius") else ""),
                regle="ecart.disque_propre",
            )
        if d == "deezer_version":
            fam = famille_de(titre)
            if fam in (None, "edition"):
                # « diffusion » : édition de DIFFUSION (« Radio Edit », « Explicit »).
                nature = nature_de_l_edition(titre)
                if nature in ("diffusion", "edition", "montage"):
                    return Arbitrage(
                        "ÉDITION de la fiche du socle (décision du 2026-10-19 : une "
                        "fiche, la version en édition avec SA durée), pas de fiche",
                        "deezer_edition",
                        f"{nature} : « {titre} »",
                        regle="ecart.edition_du_socle",
                    )
            # DV1 (« instrumental / a cappella : pas de fiche », 2026-10-31) levée
            # par la règle C (décision utilisateur 2026-11-19) : une version qui
            # peut avoir des streams est une fiche secondaire
            # (`_version_d_un_disque_de_versions`).
            if ecart.get("genius"):
                return Arbitrage(
                    "créer la fiche (version à page Genius)",
                    "deezer_appliquer",
                    f"famille {fam}, page Genius trouvée",
                    regle="ecart.version_page_genius",
                )
            return None
        if d == "deezer_apparition":
            if ecart.get("genius"):
                return Arbitrage(
                    "créer la fiche (apparition à page Genius)",
                    "deezer_appliquer",
                    f"disque de {album.get('artist_name')}",
                    regle="ecart.apparition_page_genius",
                )
            # DA2 (2026-10-31) : sans page Genius, Deezer crédite l'artiste
            # par SON identifiant (vérifié) parmi les contributeurs : un
            # featuring réel (« 600K » de Heuss L'enfoiré avec PLK).
            credite = [nom for cid, nom in piste.get("contributors") or [] if cid in ids_artiste]
            noms = [nom for _, nom in piste.get("contributors") or []]
            if credite and not credits_de_complaisance(
                titre, noms, piste.get("artist_name") or album.get("artist_name")
            ):
                return Arbitrage(
                    "créer la fiche (Deezer crédite l'artiste par son ID)",
                    "deezer_appliquer",
                    f"disque de {album.get('artist_name')} ; contributeur {credite[0]}",
                    regle="ecart.apparition_creditee",
                )
            return None
        return None

    return juger


def _rattacher_par_isrc(cas, ctx, isrcs_connus: dict, ids_artiste: set) -> Arbitrage | None:
    """La piste Deezer « absente » dont l'ISRC est celui d'UNE fiche de
    l'artiste, sa durée SOUTENUE par les autres catalogues de cette fiche
    (vote sans Deezer, dont l'observation peut venir de la piste même) : c'est
    elle, quel que soit le descripteur du titre (« Love64 (Interlude) » /
    « Love64 », « Joe Le Taxi (Inedit) »). Deux témoins indépendants, le code
    de l'enregistrement et la durée — la restriction aux originaux protège les
    rapprochements par TITRE, pas celui-ci (2026-10-27)."""
    if cas.detecteur == "deezer_link_candidate":
        return None
    arbitrage = politique_ecarts_deezer(isrcs_connus, ids_artiste)(cas, None, ctx)
    if arbitrage is None or arbitrage.action != "deezer_rattacher_isrc":
        return None
    piste = cas.preuves["ecart"]["piste"]
    isrc = str(piste.get("isrc")).upper()
    fiches = fiches_de_l_isrc(isrc, ctx.disco)
    if len(fiches) != 1 or not piste.get("duration"):
        return None
    durees = {s: d for s, d in _durees(fiches[0]).items() if famille(s) != famille("deezer")}
    vote = voter(durees, int(piste["duration"]), editions=tuple(fiches[0].durees_editions or ()))
    if vote is None or vote.nature != SOUTENUE:
        return None
    return Arbitrage(
        arbitrage.sens,
        arbitrage.action,
        f"{isrc}, durée {piste['duration']} s soutenue par {', '.join(sorted(vote.pour))}",
        regle="deezer.isrc_duree_soutenue",
    )


def _version_portee_par_une_fiche(cas, ctx) -> Arbitrage | None:
    """`fiche_de_la_version` pour une version Deezer : rattacher, ne pas créer."""
    if cas.detecteur != "deezer_version" or ctx is None:
        return None
    ecart = (cas.preuves or {}).get("ecart") or {}
    if ecart.get("genius"):
        return None
    piste = ecart.get("piste") or {}
    fiche = fiche_de_la_version(piste, cibles_des_rattachements(ctx))
    if fiche is None:
        return None
    return Arbitrage(
        f"version déjà portée par « {fiche.title} » : rattacher, ne pas créer",
        "deezer_rattacher_version",
        f"« {piste.get('title')} » {piste.get('duration')} s ; #{fiche.id} {fiche.duration} s",
        cible_id=fiche.id,
        regle="deezer.version_portee",
    )


def _edition_de_support(cas, ctx) -> Arbitrage | None:
    """A1 : la piste « version » ou d'un disque absent est l'édition de
    support d'une fiche (`fiche_de_l_edition_de_support`) : rattacher — une
    seconde page Deezer, une édition de diffusion, notées en ÉDITION de la
    fiche (`ecarts_deezer._renseigner_fiche`), jamais une fiche."""
    if (
        cas.detecteur
        not in ("deezer_version", "deezer_album_absent", "deezer_absent", "deezer_apparition")
        or ctx is None
    ):
        return None
    piste = ((cas.preuves or {}).get("ecart") or {}).get("piste") or {}
    trouvee = fiche_de_l_edition_de_support(piste, ctx.disco)
    if trouvee is None:
        return None
    fiche, preuve = trouvee
    return Arbitrage(
        f"édition de support de « {fiche.title} » : rattacher, ne pas créer",
        "deezer_rattacher_edition",
        f"« {piste.get('title')} » ; #{fiche.id} ; {preuve}",
        cible_id=fiche.id,
        regle="deezer.edition_de_support",
    )


def _edition_a_la_duree_de_l_id_spotify(cas, track) -> Arbitrage | None:
    """Une AUTRE page Deezer, au même titre, a la durée de l'ID Spotify de la
    fiche à ± 2 s : les deux catalogues ont la même édition du disque, dont la
    durée diffère de la page principale de la fiche. Elle se note en édition, et
    `duree_spotify` tombe seul : le vote lit les durées d'édition. Un
    rapprochement ambigu ou un titre générique reste à l'humain, une page
    refusée n'est jamais rattachée, ni un AUTRE enregistrement
    (`ecarts_deezer.autre_enregistrement`, règle 1 du 2026-11-22) : le cas qui
    l'avait fait écrire, « 28 Décembre 1977 » de *92.2012* (537 s, la fiche à
    581 s), était un réenregistrement à l'ISRC neuf, et l'ID Spotify de la
    fiche celui de *92.2012* (Kery James, 2026-11-14)."""
    from src.utils.corrections_fiches import deezer_refuses
    from src.utils.version_descriptors import meme_titre_normalise

    if cas.detecteur != "deezer_link_candidate" or track is None:
        return None
    ecart = (cas.preuves or {}).get("ecart") or {}
    piste = ecart.get("piste") or {}
    duree, spotify = piste.get("duration"), _durees(track).get("spotify_web")
    if ecart.get("matched_by") != "title" or not (duree and spotify and track.spotify_id):
        return None
    if not track.deezer_id or str(track.deezer_id) == str(piste.get("id")):
        return None
    if abs(int(duree) - int(spotify)) > ECART_FICHIER_S:
        return None
    if not meme_titre_normalise(piste.get("title"), track.title) or titre_generique(track.title):
        return None
    if int(piste.get("id") or 0) in deezer_refuses(track):
        return None
    # Règle 1 (2026-11-22) : l'ID Spotify peut être celui du réenregistrement
    # (le cas même de *92.2012*) ; la page Deezer et Apple de la fiche, eux,
    # disent si la piste est un autre enregistrement.
    from src.services.ecarts_deezer import autre_enregistrement

    if autre_enregistrement(piste.get("isrc"), duree, piste.get("id"), track):
        return None
    disque = (ecart.get("album") or {}).get("title")
    return Arbitrage(
        f"édition du disque « {disque} » : rattacher à « {track.title} »",
        "deezer_rattacher_edition",
        f"page {piste.get('id')} {duree} s = ID Spotify {spotify} s ; "
        f"page de la fiche {track.deezer_id}",
        cible_id=track.id,
        regle="deezer.duree_de_l_id_spotify",
    )


def _edition_a_dix_secondes(cas, track) -> Arbitrage | None:
    """Une AUTRE page Deezer au même titre, à plus de 2 s et à
    `ECART_VERSION_S` au plus de la page de la fiche, que rien n'a tranchée
    jusqu'ici : la version ré-éditée quasi identique (décision utilisateur
    2026-10-19), notée en ÉDITION avec SA durée — Mac Miller *Watching Movies*
    2013 / 2023 (226 et 220 s), Outkast « Player's Ball » du best-of, Swift Guad
    « Reconnection » (2026-12-21). Une fiche SANS page Deezer reste à l'humain :
    rien ne dit alors que la piste n'est pas un remix au titre nu (Eminem
    *Infinite EP*, 2026 : « Infinite » 251 s est le « F.B.T. Remix »)."""
    from src.utils.corrections_fiches import deezer_refuses
    from src.utils.version_descriptors import meme_titre_normalise

    if cas.detecteur != "deezer_link_candidate" or track is None or not track.deezer_id:
        return None
    ecart = (cas.preuves or {}).get("ecart") or {}
    piste, sienne = ecart.get("piste") or {}, _durees(track).get("deezer")
    duree = piste.get("duration")
    if ecart.get("matched_by") != "title_duration_conflict" or not (duree and sienne):
        return None
    if str(track.deezer_id) == str(piste.get("id")) or titre_generique(track.title):
        return None
    if abs(int(duree) - int(sienne)) > ECART_VERSION_S:
        return None
    if not meme_titre_normalise(piste.get("title"), track.title):
        return None
    if int(piste.get("id") or 0) in deezer_refuses(track):
        return None
    disque = (ecart.get("album") or {}).get("title")
    return Arbitrage(
        f"édition du disque « {disque} », à {ECART_VERSION_S} s au plus : en ÉDITION de "
        f"« {track.title} »",
        "deezer_rattacher_edition",
        f"page {piste.get('id')} {duree} s ; page de la fiche {track.deezer_id} {sienne} s",
        cible_id=track.id,
        regle="deezer.edition_a_dix_secondes",
    )


def _piste_du_disque_d_un_autre_principal(cas, ctx) -> Arbitrage | None:
    """`fiche_du_disque_d_un_autre_principal` pour une parution à confirmer."""
    if cas.detecteur != "deezer_link_candidate" or ctx is None:
        return None
    ecart = (cas.preuves or {}).get("ecart") or {}
    if ecart.get("matched_by") != "title_autre_principal":
        return None
    piste, album = ecart.get("piste") or {}, ecart.get("album") or {}
    fiche = fiche_du_disque_d_un_autre_principal(piste, album.get("title"), ctx.disco)
    if fiche is None:
        return None
    return Arbitrage(
        f"piste de « {fiche.title} » (même disque, crédité à {fiche.primary_artist_name}) : "
        "rattacher",
        "deezer_rattacher_fiche",
        f"« {piste.get('title')} » {piste.get('duration')} s de « {album.get('title')} » ; "
        f"#{fiche.id} {fiche.duration} s sur « {fiche.album} »",
        cible_id=fiche.id,
        regle="deezer.autre_principal",
    )


def _edition_d_une_fiche(cas, ctx, ids_artiste: set) -> Arbitrage | None:
    """La piste Deezer « absente » d'un disque PROPRE est une édition de
    diffusion (« Album Version Edited », « Explicit ») d'une fiche dont Deezer
    omet le sous-titre Genius, à la durée de la fiche ou d'une de ses
    éditions (`editions.socle_au_sous_titre_pres`) : le même enregistrement,
    noté en ÉDITION avec sa durée (décision utilisateur 2026-10-19), pas une
    fiche à créer (Kid Cudi, 2026-10-31)."""
    from src.utils.editions import socle_au_sous_titre_pres

    if cas.detecteur not in ("deezer_absent", "deezer_album_absent") or ctx is None:
        return None
    ecart = (cas.preuves or {}).get("ecart") or {}
    piste, album = ecart.get("piste") or {}, ecart.get("album") or {}
    if album.get("artist_id") not in ids_artiste:
        return None
    titre = piste.get("title") or cas.morceau
    socle = socle_au_sous_titre_pres(titre, piste.get("duration"), ctx.disco)
    if socle is None:
        return None
    return Arbitrage(
        f"ÉDITION de « {socle.title} » (sa durée propre), pas de fiche",
        "deezer_edition",
        f"« {titre} » {piste.get('duration')} s ; « {socle.title} » {socle.duration} s",
        cible_id=socle.id,
        regle="deezer.edition_d_une_fiche",
    )


def _generique_de_son_disque(cas, track, ctx) -> Arbitrage | None:
    """Parution à confirmer d'un titre GÉNÉRIQUE (« Intro », « Outro ») sur le
    disque même de la fiche : pas d'ambiguïté quand la fiche est la SEULE de
    ce disque à ce titre de base et à sa durée (`fiche_du_meme_disque`), et
    qu'un catalogue lu par un autre identifiant que Deezer la confirme à ± 2 s
    (The Game, *LAX* : « Intro (LAX) » 80 s et « Outro (LAX) » 88 s, Spotify
    de la fiche = Deezer ; 2026-11-03). Un générique d'un AUTRE disque est
    jugé par `_hors_du_disque_de_la_fiche`."""
    if cas.detecteur != "deezer_link_candidate" or track is None or ctx is None:
        return None
    ecart = (cas.preuves or {}).get("ecart") or {}
    if ecart.get("matched_by") != "title_generique":
        return None
    piste, album = ecart.get("piste") or {}, ecart.get("album") or {}
    restante = fiche_de_la_place_restante(piste, album, ctx)
    if restante is not None and restante is not track:
        # Le titre désignait le mauvais générique : la place restante du
        # disque désigne la fiche (Dicidens « Interlude 2 », 2026-12-09).
        return Arbitrage(
            f"piste de « {restante.title} » (place restante du disque) : rattacher",
            "deezer_rattacher_fiche",
            f"« {piste.get('title')} » place {piste.get('position')}, "
            f"{piste.get('duration')} s ; #{restante.id} {restante.duration} s, sans place",
            cible_id=restante.id,
            regle="deezer.generique_place_restante",
        )
    if fiche_du_meme_disque(piste, album.get("title"), ctx.disco) is not track:
        return None
    duree = piste.get("duration")
    accord = sorted(
        s
        for s, d in _durees(track).items()
        if s not in FRAGILES
        and s not in ("deezer", "heritage", "manual", "youtube_video")
        and d
        and abs(int(d) - int(duree)) <= ECART_FICHIER_S
    )
    if not accord:
        return None
    return Arbitrage(
        "rattacher (titre générique de son disque)",
        "deezer_appliquer",
        f"« {piste.get('title')} » de « {album.get('title')} » {duree} s = {', '.join(accord)}",
        regle="deezer.generique_de_son_disque",
    )


def _rattacher_a_la_fiche_du_disque(cas, ctx) -> Arbitrage | None:
    """La piste « absente » est celle d'une fiche existante de son disque
    (`fiche_du_meme_disque`) : rattacher, pas créer.

    Une piste dite « version » d'un morceau connu (autre ISRC, autre durée)
    aussi, quand son titre est GÉNÉRIQUE et qu'une fiche SANS page
    Deezer de son disque la porte, au même titre de base et à ± 2 s : le
    classement l'avait comparée au générique d'un autre disque (Sheldon,
    « Outro » de *Les monstres*, 144 s = « Outro (2026) » #17894, jugée
    « version » de l'« Outro » de 2014 à 61 s ; 2026-12-18)."""
    if ctx is None:
        return None
    ecart = (cas.preuves or {}).get("ecart") or {}
    piste, album = ecart.get("piste") or {}, ecart.get("album") or {}
    if cas.detecteur == "deezer_version":
        from src.utils.version_descriptors import est_skit

        if not (titre_generique(piste.get("title")) or est_skit(piste.get("title"))):
            # Un autre titre déjà porté par le disque reste à l'humain (A1,
            # 2026-12-03 : « Hip Hop Fat » / « Hip Hop Fat 2.0 »).
            return None
        fiche = fiche_du_meme_disque(piste, album.get("title"), ctx.disco)
        if fiche is None:
            fiche = fiche_generique_du_disque(piste, album.get("title"), ctx.disco)
        if fiche is None or fiche.deezer_id:
            return None
        return Arbitrage(
            f"piste de « {fiche.title} » (même disque, même durée) : rattacher",
            "deezer_rattacher_fiche",
            f"« {piste.get('title')} » {piste.get('duration')} s de « {album.get('title')} » ; "
            f"#{fiche.id} {fiche.duration} s sur « {fiche.album} »",
            cible_id=fiche.id,
            regle="deezer.fiche_du_disque_duree",
        )
    if cas.detecteur not in ("deezer_absent", "deezer_album_absent"):
        return None
    fiche = fiche_du_meme_disque(piste, album.get("title"), ctx.disco)
    preuve = "même disque, même durée"
    if fiche is None:
        # Une page Genius supprimée reste la cible des rattachements.
        fiche = fiche_sans_duree_du_disque(piste, album.get("title"), cibles_des_rattachements(ctx))
        preuve = "même disque, fiche sans durée"
    if fiche is None:
        fiche = fiche_de_la_place_restante(piste, album, ctx)
        preuve = "place restante du disque"
    if fiche is None:
        fiche = fiche_du_disque_aux_mots_pres(piste, album.get("title"), ctx.disco)
        preuve = "même disque, même durée, mêmes mots"
    if fiche is None:
        fiche = fiche_generique_du_disque(piste, album.get("title"), ctx.disco)
        preuve = "générique de ce disque"
    if fiche is None:
        return None
    return Arbitrage(
        f"piste de « {fiche.title} » ({preuve}) : rattacher, ne pas créer",
        "deezer_rattacher_fiche",
        f"« {piste.get('title')} » {piste.get('duration')} s de « {album.get('title')} » ; "
        f"#{fiche.id} {fiche.duration} s sur « {fiche.album} »",
        cible_id=fiche.id,
        regle="deezer.fiche_du_disque_preuve",
    )


def _edition_du_disque(cas, ctx) -> Arbitrage | None:
    """La piste « absente » est une édition de la fiche de son disque
    (`edition_du_meme_disque`) : notée sur elle, pas de fiche."""
    if ctx is None or cas.detecteur not in (
        "deezer_absent",
        "deezer_album_absent",
        "deezer_version",
    ):
        return None
    ecart = (cas.preuves or {}).get("ecart") or {}
    piste, album = ecart.get("piste") or {}, ecart.get("album") or {}
    fiche = edition_du_meme_disque(piste, album.get("title"), ctx.disco)
    if fiche is None:
        return None
    if cas.detecteur == "deezer_version" and (
        # L'autre ÉDITION du disque de la fiche (*Donda (Deluxe)*, *Fenêtre sur
        # rue* sans son morceau caché, 2026-12-22) : la fiche même que le
        # classement compare, et aucune page Genius à la piste.
        fiche.id != ecart.get("socle_id")
        or ecart.get("genius")
        or album.get("record_type") not in TYPES_DU_DISQUE_D_ORIGINE
        # La vidéo de la page a la durée de CETTE piste (Tunisiano « Répondez-moi »,
        # 284 s ; la fiche porte les ID de la reprise de 2024, 189 s) : c'est la
        # fiche qui se trompe de page, l'humain.
        or any(
            d and abs(int(d) - int(piste["duration"])) <= ECART_FICHIER_S
            for d in _durees(fiche).values()
        )
    ):
        return None
    return Arbitrage(
        f"ÉDITION de « {fiche.title} » (même disque, sa durée propre), pas de fiche",
        "deezer_edition",
        f"« {piste.get('title')} » {piste.get('duration')} s ; #{fiche.id} {fiche.duration} s",
        cible_id=fiche.id,
        regle="deezer.edition_du_disque",
    )


def _prise_deja_portee(cas, ctx) -> Arbitrage | None:
    """`fiche_de_la_prise` pour une version Deezer : rattacher, ne pas créer."""
    if cas.detecteur != "deezer_version" or ctx is None:
        return None
    ecart = (cas.preuves or {}).get("ecart") or {}
    piste, album = ecart.get("piste") or {}, ecart.get("album") or {}
    fiche = fiche_de_la_prise(piste, album.get("title"), ctx.disco)
    if fiche is None:
        return None
    return Arbitrage(
        f"prise déjà portée par « {fiche.title} » : rattacher, ne pas créer",
        "deezer_rattacher_prise",
        f"« {piste.get('title')} » {piste.get('duration')} s de « {album.get('title')} » ; "
        f"#{fiche.id} {fiche.duration} s",
        cible_id=fiche.id,
        regle="deezer.prise_deja_portee",
    )
