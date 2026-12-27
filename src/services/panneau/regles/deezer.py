"""Écarts Deezer : la chaîne des juges (`arbitrage_deezer`) et sa table."""

from __future__ import annotations

import copy
import functools

from src.services.panneau.detecteurs.analyse import cibles_des_rattachements
from src.services.panneau.modele import A_L_HUMAIN
from src.services.panneau.regles.deezer_credits import (
    _nom_de_l_artiste,
    _piste_creditee_sur_le_disque_d_un_autre,
    _piste_d_un_autre_artiste,
    _solo_d_un_membre,
)
from src.services.panneau.regles.deezer_creer import (
    _autre_enregistrement_d_un_disque_live,
    _generique_d_un_disque_propre,
    _live_sans_original,
    _medley_aux_parties_connues,
    _piste_nommee_sans_fiche,
    _piste_nue_d_un_disque_live,
    _une_fiche_porte_deja,
    _version_d_un_disque_de_versions,
    _version_d_un_disque_propre,
)
from src.services.panneau.regles.deezer_rattacher import (
    _edition_a_dix_secondes,
    _edition_a_la_duree_de_l_id_spotify,
    _edition_d_une_fiche,
    _edition_de_support,
    _edition_du_disque,
    _generique_de_son_disque,
    _piste_du_disque_d_un_autre_principal,
    _prise_deja_portee,
    _rattacher_a_la_fiche_du_disque,
    _rattacher_par_isrc,
    _version_portee_par_une_fiche,
    politique_ecarts_deezer,
)
from src.services.panneau.regles.liens_deezer import politique_liens_deezer
from src.utils.version_descriptors import titre_d_original, titre_d_original_a_la_mention_pres

# ── Famille « écarts Deezer » — VALIDÉE le 2026-10-21 ──────────────────────

#: Validée sur les originaux sans ambiguïté, piste ET fiche (45 corrections au
#: passage à blanc) ; les autres cas se sont ajoutés depuis, une ligne chacun. Un
#: titre ambigu ou une version se tranche aussi quand l'ISRC, ou la durée à 2 s avec
#: le même titre, le prouve (décision utilisateur 2026-12-24 : 354 rattachés, aucun
#: défait). Reste à l'humain ce qu'aucune ligne ne nomme : délier, par exemple.
REGLES_DEEZER = frozenset(
    {
        ("deezer_absent", "deezer_appliquer"),
        ("deezer_album_absent", "deezer_appliquer"),
        ("deezer_apparition", "deezer_appliquer"),
        ("deezer_absent", "deezer_rattacher_isrc"),
        ("deezer_album_absent", "deezer_rattacher_isrc"),
        ("deezer_apparition", "deezer_rattacher_isrc"),
        ("deezer_link_candidate", "deezer_appliquer"),
        ("deezer_link_candidate", "normal"),
        # 2026-11-06 : l'autre page Deezer a la durée de l'ID Spotify de la fiche
        # (Kery James, *92.2012*) ; validée le 2026-11-06 sur la simulation.
        ("deezer_link_candidate", "deezer_rattacher_edition"),
        # 2026-10-31 : édition de diffusion d'une fiche au sous-titre omis par
        # Deezer (Kid Cudi) ; simulée sur la copie, 3 / 4 `deezer_absent`.
        ("deezer_absent", "deezer_edition"),
        ("deezer_album_absent", "deezer_edition"),
        # 2026-11-02 : la piste d'une fiche de son disque, au titre de base et
        # à la durée de la fiche (Eminem, 9 / 16 `deezer_absent`).
        ("deezer_absent", "deezer_rattacher_fiche"),
        ("deezer_album_absent", "deezer_rattacher_fiche"),
        # 2026-12-09 : la piste générique de la place restante d'un disque,
        # à la seule fiche sans place (Dicidens « Interlude 2 »).
        ("deezer_link_candidate", "deezer_rattacher_fiche"),
        # 2026-12-18 : la « version » d'un générique est la fiche de son disque
        # au même titre de base et à ± 2 s (Sheldon, « Outro (2026) »).
        ("deezer_version", "deezer_rattacher_fiche"),
        # A1 (décision utilisateur 2026-10-31) : l'édition de SUPPORT d'une
        # fiche (même ISRC, « Clean », BO) lui est rattachée ; la version
        # d'un autre enregistrement (live, remix, démo) devient une fiche
        # secondaire — le geste de DA1.
        ("deezer_version", "deezer_rattacher_edition"),
        ("deezer_album_absent", "deezer_rattacher_edition"),
        ("deezer_absent", "deezer_rattacher_edition"),
        ("deezer_apparition", "deezer_rattacher_edition"),
        ("deezer_version", "deezer_appliquer"),
        # 2026-10-27 : l'ISRC d'UNE fiche, sa durée soutenue par les autres
        # catalogues, quel que soit le descripteur (`_rattacher_par_isrc`).
        ("deezer_version", "deezer_rattacher_isrc"),
        # 2026-12-22 : l'autre ÉDITION du disque de la fiche (`_edition_du_disque`,
        # *Donda (Deluxe)*).
        ("deezer_version", "deezer_edition"),
        # 2026-11-03 : la piste d'un autre que Deezer ne crédite pas à l'artiste,
        # sur un disque crédité à l'artiste (The Game, *G-Code*, BO de *Bosco*).
        ("deezer_absent", "normal"),
        ("deezer_album_absent", "normal"),
        # 2026-12-22 : le disque solo d'un membre, crédité en bloc à son groupe
        # (Ill Bill / La Coka Nostra ; simulé sur toute la base : ce groupe seul).
        ("deezer_apparition", "normal"),
        ("deezer_version", "normal"),
        # Règle C (2), décision utilisateur 2026-11-19 : le générique d'une
        # compilation se rattache à la fiche du disque le plus ancien.
        ("deezer_absent", "deezer_rattacher_generique"),
        ("deezer_album_absent", "deezer_rattacher_generique"),
        # Règle C : la version portée par une fiche sous un autre libellé.
        ("deezer_version", "deezer_rattacher_version"),
        # 2026-12-21 : la prise que son disque porte déjà, à ± 2 s
        # (`fiche_de_la_prise`, Outkast *Big Boi & Dre Present…*).
        ("deezer_version", "deezer_rattacher_prise"),
        # 2026-12-21 : la « version » d'un générique, reprise d'un disque ancien.
        ("deezer_version", "deezer_rattacher_generique"),
    }
)


def arbitrage_deezer(cas, track, ctx, *args, **kwargs):
    """`_arbitrer`, sans les fiches qui REFUSENT la piste : une règle ne repose pas,
    en principal ni en édition, un ID retiré à la main (Eminem « 313 » et « Tonite »,
    les remixes de l'*Infinite EP* rendus aux originaux par `fiche_du_meme_disque`,
    2026-12-27). Une autre fiche peut encore la recevoir ; sinon l'humain, jamais une
    création : le refus ne dit pas si la piste est un autre enregistrement ou une
    édition (Vald « Quidam », 274 s avec son morceau caché)."""
    from src.utils.corrections_fiches import fiches_refusant_deezer

    piste = ((cas.preuves or {}).get("ecart") or {}).get("piste") or {}
    fiches = cibles_des_rattachements(ctx) if ctx is not None else []
    if track is not None and all(t is not track for t in fiches):
        fiches = [*fiches, track]
    refusent = fiches_refusant_deezer(piste.get("id"), fiches)
    if not refusent:
        return _arbitrer(cas, track, ctx, *args, **kwargs)
    if ctx is not None:
        ctx = copy.copy(ctx)
        ctx.disco = [t for t in ctx.disco if t.id not in refusent]
        ctx.pages_supprimees = {i: t for i, t in ctx.pages_supprimees.items() if i not in refusent}
    arbitrage = _arbitrer(cas, track, ctx, *args, **kwargs)
    if arbitrage is None or arbitrage is A_L_HUMAIN or arbitrage.action == "normal":
        return arbitrage
    if arbitrage.cible_id is None or arbitrage.cible_id in refusent:
        return A_L_HUMAIN
    return arbitrage


def _arbitrer(
    cas,
    track,
    ctx,
    isrcs_connus: dict,
    ids_artiste: set,
    lire_deezer=None,
    lire_album=None,
    nom_artiste: str = "",
    membres: frozenset = frozenset(),
):
    """L'arbitrage de la famille « écarts Deezer » : les originaux sans ambiguïté
    (titre de la PISTE et de la fiche), et les autres sur preuve (`REGLES_DEEZER`).
    `lire_deezer` (`id -> GET /track`) : par défaut, Deezer."""
    if not any(cas.detecteur == d for d, _ in REGLES_DEEZER):
        return None
    prise_du_disque = _autre_enregistrement_d_un_disque_live(cas, ctx, isrcs_connus, ids_artiste)
    if prise_du_disque is not None:
        return prise_du_disque
    portee_par_le_disque = _prise_deja_portee(cas, ctx)
    if portee_par_le_disque is not None:
        return portee_par_le_disque
    if _piste_nue_d_un_disque_live(cas):
        return A_L_HUMAIN
    if ((cas.preuves or {}).get("ecart") or {}).get("disque_etranger"):
        return A_L_HUMAIN  # un homonyme sur le même profil Deezer ?
    if lire_deezer is None:
        from src.utils.deezer_identity import lire_piste_http as lire_deezer
    lire_deezer = functools.lru_cache(maxsize=None)(lire_deezer)
    nom_artiste = nom_artiste or _nom_de_l_artiste(ctx)
    if lire_album is None:
        from src.utils.deezer_identity import lire_pistes_album_http as lire_album
    d_un_autre = _piste_d_un_autre_artiste(cas, ids_artiste, lire_deezer, nom_artiste)
    if d_un_autre is not None:
        return d_un_autre
    solo, pas_de_fiche = _solo_d_un_membre(cas, ids_artiste, membres, lire_deezer)
    par_isrc = _rattacher_par_isrc(cas, ctx, isrcs_connus, ids_artiste)
    if par_isrc is not None:
        return par_isrc
    edition = _edition_d_une_fiche(cas, ctx, ids_artiste)
    if edition is not None:
        return edition
    du_disque = _rattacher_a_la_fiche_du_disque(cas, ctx)
    if du_disque is not None:
        return du_disque
    autre_principal = _piste_du_disque_d_un_autre_principal(cas, ctx)
    if autre_principal is not None:
        return autre_principal
    du_meme_disque = _edition_du_disque(cas, ctx)
    if du_meme_disque is not None:
        return du_meme_disque
    de_support = _edition_de_support(cas, ctx)
    if de_support is not None:
        return de_support
    a_la_duree_spotify = _edition_a_la_duree_de_l_id_spotify(cas, track)
    if a_la_duree_spotify is not None:
        return a_la_duree_spotify
    # Après les rattachements (une fiche existante reçoit sa piste), avant toute
    # création.
    if solo:
        return pas_de_fiche
    creditee = _piste_creditee_sur_le_disque_d_un_autre(cas, ids_artiste, lire_deezer, nom_artiste)
    if creditee is not None:
        return creditee
    live = _live_sans_original(cas, ctx, isrcs_connus, ids_artiste)
    if live is not None:
        return live
    medley = _medley_aux_parties_connues(cas, ctx, ids_artiste)
    if medley is not None:
        return medley if medley.action else None
    generique = _generique_d_un_disque_propre(cas, ctx, ids_artiste)
    if generique is not None:
        return generique
    if cas.detecteur == "deezer_version":
        # Une version n'est jamais un original : la fiche secondaire d'une
        # version qu'aucune fiche ne porte (A1 ; instrumental et a cappella
        # compris depuis la règle C, 2026-11-19).
        arbitrage = politique_ecarts_deezer(isrcs_connus, ids_artiste)(cas, track, ctx)
        if arbitrage is not None and arbitrage.action == "deezer_rattacher_isrc":
            return None  # l'ISRC d'une fiche (peut-être d'un autre artiste) : l'humain
        portee = _version_portee_par_une_fiche(cas, ctx)
        if portee is not None:
            return portee
        propre = _version_d_un_disque_propre(cas, ctx, isrcs_connus, ids_artiste)
        if propre is not None:
            return propre
        return _version_d_un_disque_de_versions(cas, ctx, lire_album)
    piste = ((cas.preuves or {}).get("ecart") or {}).get("piste") or {}
    disque_de_versions = _version_d_un_disque_de_versions(cas, ctx, lire_album)
    if disque_de_versions is not None:
        return disque_de_versions
    generique = _generique_de_son_disque(cas, track, ctx)
    if generique is not None:
        return generique
    titre_piste = piste.get("title") or cas.morceau
    aux_mentions_pres = False
    if not titre_d_original(titre_piste):
        if cas.detecteur == "deezer_link_candidate":
            return None
        if not titre_d_original_a_la_mention_pres(titre_piste):
            if str(piste.get("isrc") or "").upper() in isrcs_connus:
                return None
            return _piste_nommee_sans_fiche(cas, ctx, ids_artiste)
        # R5 (décision utilisateur 2026-11-13) : une mention de support (« Bonus
        # Track », bande originale, feat.) ne rend pas le titre ambigu — pour
        # CRÉER seulement, et si aucune fiche n'a ce titre de base ni cet ISRC
        # (sinon c'est elle, ou une édition à prouver par la durée : l'humain).
        if _une_fiche_porte_deja(piste, titre_piste, ctx):
            return None
        aux_mentions_pres = True
    if track is not None and not titre_d_original(track.title):
        return None
    if cas.detecteur == "deezer_link_candidate":
        # Un rapprochement par titre AMBIGU (ligne d'invité d'un autre
        # principal, titre générique, plusieurs fiches au même titre) reste à
        # l'humain : c'est l'ambiguïté même que le classement signale.
        preuve = ((cas.preuves or {}).get("ecart") or {}).get("matched_by")
        if preuve in ("title_autre_principal", "title_generique", "title_ambigu"):
            return None
        arbitrage = politique_liens_deezer(cas, track, ctx) or _edition_a_dix_secondes(cas, track)
    else:
        arbitrage = politique_ecarts_deezer(isrcs_connus, ids_artiste)(cas, track, ctx)
    if aux_mentions_pres and (arbitrage is None or arbitrage.action != "deezer_appliquer"):
        return None
    if arbitrage is not None and (cas.detecteur, arbitrage.action) in REGLES_DEEZER:
        return arbitrage
    return None
