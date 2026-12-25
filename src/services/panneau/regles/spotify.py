"""ID Spotify : proposé par SongBPM, porté par deux fiches, même compteur, même ID
de catalogue sur deux pages, ID d'une autre version.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from src.services.panneau.detecteurs.doublons import _titre_sans_feat
from src.services.panneau.modele import ECART_FICHIER_S, ECART_VERSION_S, Arbitrage
from src.services.panneau.regles.durees import _durees
from src.utils.seuils_durees import MEME_ENREGISTREMENT_S
from src.utils.sources_par_id import CATALOGUES
from src.utils.version_descriptors import titre_d_original, titre_generique
from src.utils.vote_durees import FRAGILES, famille

# ── ID Spotify proposé par SongBPM ──────────────────────────────────────────


#: Mots qui ne font pas un autre titre (articles, liaison, crédit).
_MOTS_VIDES = frozenset(
    {"the", "a", "an", "le", "la", "les", "de", "du", "des", "of", "and", "et", "feat", "ft"}
)


def _mots_de(texte: str | None) -> set[str]:
    import unicodedata

    t = unicodedata.normalize("NFKD", texte or "").encode("ascii", "ignore").decode().casefold()
    return set(re.findall(r"[a-z0-9]+", t))


def refus_id_propose(track, identite: dict) -> Arbitrage | None:
    """Refus À LA POSE d'un ID proposé (2026-10-31), quand les preuves
    MONTRENT qu'il n'est pas celui de la fiche :
      · IP2 — un catalogue lu par son identifiant (Apple, Deezer) s'écarte de
        la durée de l'ID de plus de `ECART_VERSION_S`, et aucune durée
        indépendante ne la confirme (« Pursuit of Happiness [Steve Aoki
        Remix] [Mixed] » : Apple 165 s, l'ID sert l'« Extended » de 374 s) ;
      · IP1 — Spotify sert un AUTRE titre (des mots en plus, « Je n'oublie
        pas » pour « Oublie », « Jacques Chirac 2.0 »), aucune durée
        indépendante (clip compris) ne confirme celle de l'ID, et les mots en
        plus ne sont pas dans l'album de la fiche (« Heartless - The Voice
        Performance » d'une fiche de *The Voice: Season 1* : sans doute juste).
    None : rien de montré, l'humain."""
    from src.utils.version_descriptors import titres_equivalents

    nom, servie = identite.get("name") or "", identite.get("duration")
    durees = _durees(track)
    confirment = [
        s
        for s, d in durees.items()
        if s not in FRAGILES and s not in ("heritage", "reccobeats") and d and servie
        if abs(int(d) - int(servie)) <= ECART_FICHIER_S
    ]
    if confirment:
        return None
    contre = [
        f"{s} {durees[s]} s"
        for s in ("apple_music", "deezer")
        if durees.get(s) and servie and abs(int(durees[s]) - int(servie)) > ECART_VERSION_S
    ]
    servi = f"Spotify sert « {nom} » ({servie} s)"
    if contre:
        return Arbitrage(
            "un catalogue dément la durée de l'ID : refuser",
            "refuser_id",
            f"{servi} ; {', '.join(contre)}",
            regle="id_propose.duree_dementie",
        )
    if not nom or titres_equivalents(_titre_sans_feat(nom), _titre_sans_feat(track.title)):
        return None
    en_plus = _mots_de(nom) - _mots_de(track.title) - _MOTS_VIDES
    if not en_plus or en_plus & _mots_de(track.album):
        return None
    return Arbitrage(
        "Spotify sert un autre titre : refuser l'ID",
        "refuser_id",
        f"{servi} ; mots en plus : {', '.join(sorted(en_plus))} ; aucune durée indépendante",
        regle="id_propose.autre_titre",
    )


def _familles_qui_confirment(durees: dict, servie) -> set:
    """Familles de catalogues INDÉPENDANTS de l'ID (ni fragiles, ni vidéo
    ordinaire, ni la colonne Deezer, souvent une autre édition) qui
    confirment à `ECART_FICHIER_S` la durée que Spotify sert."""
    return {
        famille(s)
        for s, d in durees.items()
        if s not in FRAGILES
        and s not in ("legacy", "heritage", "manual", "youtube_video", "deezer")
        and d
        and servie
        and abs(d - servie) <= ECART_FICHIER_S
    }


def _autre_id_du_meme_enregistrement(cas, track, lire: Callable) -> Arbitrage | None:
    """La fiche a DÉJÀ un ID, un autre est proposé (2026-12-21) : Spotify sert
    sous les deux le même titre, descripteur de version compris, à ± 2 s
    (`spotify_web`, lue par l'ID de la fiche), par l'artiste attendu — la même
    prise sur une autre parution (12 lives de NTM, en coffret et en album), dont
    Spotify affiche le même compteur : rien à changer. Sinon, l'humain."""
    from src.utils.spotify_identity import artiste_homonyme, noms_attendus
    from src.utils.title_matching import names_match_as_words
    from src.utils.version_descriptors import meme_titre_normalise

    identite = lire(cas.preuves.get("spotify_id_propose"))
    sienne = _durees(track).get("spotify_web")
    duree = (identite or {}).get("duration")
    if not (duree and sienne) or abs(int(duree) - int(sienne)) > ECART_FICHIER_S:
        return None
    servi = identite.get("name") or ""
    if titre_generique(track.title) or not (
        meme_titre_normalise(servi, track.title)
        or _meme_original_a_la_mention_pres(track.title, servi)
    ):
        return None
    artistes = [a for a in identite.get("artists") or [] if a]
    if artiste_homonyme(track, identite) or not any(
        names_match_as_words(n, a) for n in noms_attendus(track) for a in artistes
    ):
        return None
    return Arbitrage(
        "autre ID du même enregistrement : ✓ Normal",
        "normal",
        f"Spotify sert « {servi} » ({duree} s) ; l'ID de la fiche {track.spotify_id} : {sienne} s",
        regle="id_propose.autre_id_meme_enregistrement",
    )


def politique_id_propose(lire: Callable, gate: Callable) -> Callable:
    """Une fiche SANS ID (à un AUTRE ID, seul le même enregistrement prouvé est
    tranché : `_autre_id_du_meme_enregistrement`). `lire(sid)` rend l'identité de la page embed
    (None : jamais lue, non jugé) ; `gate(track, sid)` est le gate d'identité
    STRICT (artiste, durée, version, titre). Refusé par le gate : refuser
    l'ID, sauf si deux catalogues (un seul quand Deezer la dément) confirment la
    durée de l'ID et que le refus n'est pas celui d'un homonyme prouvé par l'URI. Accepté ET une durée
    INDÉPENDANTE (un catalogue lu par un autre identifiant) confirme à 2 s la durée de l'ID : poser l'ID. Accepté sans
    durée indépendante : l'humain."""

    def juger(cas, track, _ctx):
        from src.utils.spotify_identity import artiste_homonyme

        if track is None:
            return None
        if track.spotify_id:
            return _autre_id_du_meme_enregistrement(cas, track, lire)
        sid = cas.preuves.get("spotify_id_propose")
        identite = lire(sid)
        if identite is None:
            return None
        durees = _durees(track)
        temoins = ", ".join(f"{s} {d} s" for s, d in sorted(durees.items()) if d) or "aucune"
        servi = f"Spotify sert « {identite.get('name')} » ({identite.get('duration')} s)"
        if not gate(track, sid):
            # L'URI passe avant les durées : elles concordent parce que tout le
            # monde lit le morceau de l'homonyme (Sniper « Hustle Di Money » :
            # Spotify crédite un autre « Sniper », Deezer, Apple et YTM aussi).
            homonyme = artiste_homonyme(track, identite)
            if homonyme:
                return Arbitrage(
                    "l'URI de l'artiste désigne un homonyme : refuser",
                    "refuser_id",
                    homonyme,
                    regle="id_propose.homonyme",
                )
            # Le gate compare la durée de Spotify à la COLONNE de la fiche : si
            # deux catalogues indépendants confirment celle de Spotify, c'est la
            # colonne (souvent une autre édition Deezer) qui dément, pas l'ID —
            # Kanye « Comfy » : Spotify 212 s, YTM 212, ReccoBeats 211, Deezer
            # 206 en colonne (2026-10-21). L'humain tranche. UN suffit quand
            # c'est Deezer qui dément (L3, 2026-12-25) : une voix contre deux, et
            # le refus est définitif (Logic « In Retrospect » : Spotify 288, YTM
            # 289, Deezer 301).
            confirment = _familles_qui_confirment(durees, identite.get("duration"))
            deezer = durees.get("deezer")
            deezer_dement = bool(
                deezer
                and identite.get("duration")
                and abs(deezer - identite["duration"]) > MEME_ENREGISTREMENT_S
            )
            if len(confirment) >= 2 or (confirment and deezer_dement):
                return None
            return Arbitrage(
                "le gate d'identité refuse l'ID : refuser",
                "refuser_id",
                f"{servi} ; durées de la fiche : {temoins}",
                regle="id_propose.gate_refuse",
            )
        duree_id = identite.get("duration") or durees.get("songbpm")
        accord = sorted(
            s
            for s, d in durees.items()
            if s not in FRAGILES
            # Un CLIP ne donne jamais la durée du morceau (règle du projet).
            and s not in ("legacy", "heritage", "manual", "youtube_video")
            and d
            and duree_id
            and abs(d - duree_id) <= ECART_FICHIER_S
        )
        if not accord:
            return refus_id_propose(track, identite)
        return Arbitrage(
            "poser l'ID",
            "poser_id",
            f"{servi} ; gate strict passé ; {duree_id} s = {', '.join(accord)} "
            f"(durées de la fiche : {temoins})",
            regle="id_propose.pose",
        )

    return juger


# ── Famille « ID Spotify proposé » — VALIDÉE le 2026-10-20 ─────────────────

#: Validée par l'utilisateur sur le passage à blanc restreint du 2026-10-20
#: (46 corrections : 40 poses, 6 refus).
REGLES_ID_PROPOSE = frozenset(
    {
        ("id_spotify_propose", "poser_id"),
        ("id_spotify_propose", "refuser_id"),
        # 2026-12-21 : `_autre_id_du_meme_enregistrement`.
        ("id_spotify_propose", "normal"),
    }
)


def _meme_original_a_la_mention_pres(titre: str, servi: str | None) -> bool:
    """PUR. Le titre servi est celui de la fiche plus un CRÉDIT ou une mention
    de support (« (feat. X) », « - Feat. X », « - Bonus Track »), jamais un mot de
    version, un montage (« - Radio Mix ») ni un autre sous-titre."""
    from src.utils.title_matching import strip_featuring
    from src.utils.version_descriptors import (
        edition_de_diffusion,
        meme_titre_normalise,
        titre_sans_edition,
    )

    nu = re.sub(r"\s+-\s+(?:with|avec|feat\.?|ft\.?)\s.*$", "", servi or "", flags=re.IGNORECASE)
    nu = strip_featuring(nu).strip()
    if re.search(r"\bbonus\b", edition_de_diffusion(nu) or "", re.IGNORECASE):
        nu = titre_sans_edition(nu) or nu
    return titre_d_original(nu) and meme_titre_normalise(nu, titre)


def arbitrage_id_propose(cas, track, ctx, lire=None, gate=None) -> Arbitrage | None:
    """L'arbitrage de la famille « ID Spotify proposé ». `lire` (page embed)
    et `gate` (gate d'identité STRICT) sont injectables ; par défaut, la page
    est lue (réseau, gardée au brut) et le gate est celui des runs.

    Toute fiche sans ID passe par le gate, comme à l'étape Identité ; ce qu'il
    refuse est refusé par règle (rétablissable) — un titre générique dont le
    disque n'est pas montré le même, un freestyle auquel Spotify sert le
    titre d'une autre fiche (2026-10-31). Une POSE exige en plus une durée
    indépendante à ± 2 s, et le titre servi : un original sans ambiguïté pour
    un original ; pour une VERSION, le MÊME titre, descripteur compris
    (« Testify - Instrumental » = « Testify (Instrumental) » ; « Hustlin' -
    Remix » n'est pas « Hustlin' (French Remix) »). Décision utilisateur du
    2026-10-31, qui lève pour ce seul cas celle du 2026-10-20 (« une version
    ne reçoit jamais d'ID par règle ») : ce qui trompait le gate sur une
    version, c'est un autre nom de version, que le même titre exclut."""
    from src.utils.spotify_identity import artiste_homonyme
    from src.utils.version_descriptors import meme_titre_normalise

    if cas.detecteur != "id_spotify_propose" or track is None:
        return None
    if lire is None:
        from src.utils.spotify_identity import lire_identite_http as lire
    if gate is None:
        from src.utils.spotify_identity import valider_identite

        def gate(t, sid):
            return bool(valider_identite(t, sid, lire, lire_album=lambda _sid: None))

    arbitrage = politique_id_propose(lire, gate)(cas, track, ctx)
    if arbitrage is not None and arbitrage.action == "poser_id":
        # Le titre SERVI doit lui aussi être un original sans ambiguïté :
        # « Heartless - The Voice Performance » passait le gate (2026-10-20).
        servi = (lire(cas.preuves.get("spotify_id_propose")) or {}).get("name")
        if titre_d_original(track.title):
            # Un crédit (« We Ball (feat. Young Thug) ») ou une mention de
            # support (« They Sayin' - Bonus ») n'est pas une version : 25 ID
            # justes restaient à l'humain (2026-12-21).
            if not titre_d_original(servi) and not _meme_original_a_la_mention_pres(
                track.title, servi
            ):
                return None
        elif not meme_titre_normalise(servi, track.title):
            return None
    if (
        arbitrage is not None
        and arbitrage.action == "refuser_id"
        and not titre_d_original(track.title)
        and not titre_generique(track.title)
    ):
        # Une version que le gate refuse sur son seul NOM (« Liberation Time -
        # Hip Hop RMX » pour « (Remix) ») quand un catalogue lu à part a la
        # durée servie : rien n'est montré, l'humain. Un titre générique dont
        # le disque n'est pas montré le même se refuse (gate, 2026-10-13).
        identite = lire(cas.preuves.get("spotify_id_propose")) or {}
        if _familles_qui_confirment(
            _durees(track), identite.get("duration")
        ) and not artiste_homonyme(track, identite):
            return None
    if arbitrage is not None and (cas.detecteur, arbitrage.action) in REGLES_ID_PROPOSE:
        return arbitrage
    return None


# ── Famille « ID Spotify porté par deux fiches » — VALIDÉE le 2026-10-26 ────

#: Simulée sur toute la base le 2026-10-26 : 2 ID partagés en tout (Kanye),
#: l'un réédition (`reeditions_evidentes`, plus signalé), l'autre tranché par
#: le gate — « I CAN'T WAIT » / « Wait », morceaux différents (décision
#: utilisateur : « on a déjà les infos pour le savoir »).
REGLES_ID_PARTAGE = frozenset(
    {("kworb_id_partage", "retirer_spotify"), ("kworb_id_partage", "normal")}
)


def _ids_d_edition(track) -> set[str]:
    ids = {track.spotify_id} if track.spotify_id else set()
    return ids | {e.spotify_id for e in (track.spotify_id_entries or []) if not e.est_rendition}


def politique_id_partage(gate: Callable) -> Callable:
    """Un ID Spotify porté par plusieurs fiches de l'artiste : le gate
    d'identité STRICT est rejoué sur chacune. Une SEULE le passe : l'ID est le
    sien (« ✓ Normal » pour elle) et se retire des autres — le gate qui le
    refuse est la preuve montrable. Aucune, ou plusieurs : l'humain. Originaux
    sans ambiguïté seulement (`titre_d_original`), sur TOUTES les porteuses."""

    def juger(cas, track, ctx):
        if cas.detecteur != "kworb_id_partage" or track is None:
            return None
        sid = (cas.preuves or {}).get("spotify_id")
        porteuses = [t for t in ctx.disco if sid and sid in _ids_d_edition(t)]
        if len(porteuses) < 2 or track.id not in {t.id for t in porteuses}:
            return None
        if not all(titre_d_original(t.title) for t in porteuses):
            return None
        passent = [t for t in porteuses if gate(t, sid)]
        if len(passent) != 1:
            return None
        gardee = passent[0]
        if gardee.id == track.id:
            autres = ", ".join(f"« {t.title} »" for t in porteuses if t.id != track.id)
            return Arbitrage(
                "l'ID est celui de cette fiche",
                "normal",
                f"seule à passer le contrôle d'identité ; retiré de {autres}",
                regle="id_partage.de_cette_fiche",
            )
        return Arbitrage(
            "l'ID est celui d'une autre fiche : retirer",
            "retirer_spotify",
            f"« {gardee.title} » seule passe le contrôle d'identité de {sid}",
            regle="id_partage.d_une_autre",
        )

    return juger


def arbitrage_id_partage(cas, track, ctx, gate=None) -> Arbitrage | None:
    """L'arbitrage de la famille « ID partagé ». `gate` injectable ; par
    défaut, le gate des runs sur la page embed (réseau, gardée au brut)."""
    if cas.detecteur != "kworb_id_partage":
        return None
    if gate is None:
        from src.utils.spotify_identity import lire_identite_http, valider_identite

        def gate(t, sid):
            return bool(valider_identite(t, sid, lire_identite_http, lire_album=lambda _s: None))

    arbitrage = politique_id_partage(gate)(cas, track, ctx)
    if arbitrage is not None and (cas.detecteur, arbitrage.action) in REGLES_ID_PARTAGE:
        return arbitrage
    return None


# ── Famille « même compteur Spotify, deux fiches » (règle 2a) — 2026-10-27 ──

#: Simulée sur toute la base le 2026-10-27 (lecture seule) : 15 paires sur une
#: courbe ; 8 versions proches, la page gardée = l'ID que Kworb affiche (6 / 6
#: quand il en affiche un) ; 4 ID d'un autre morceau, que Spotify nomme (retirés
#: à la main le même jour) ; « Back Like That » / son remix, deux ID justes.
REGLES_COMPTEUR = frozenset(
    {
        ("compteur_partage", "normal"),
        ("compteur_partage", "partager_compteur"),
        ("compteur_partage", "retirer_spotify"),
        ("compteur_separe", "recompter"),
    }
)


def _garde_du_compteur(track, autre, ctx, preuve: str) -> Arbitrage | None:
    from src.utils.compteurs_partages import page_du_compteur
    from src.utils.participation import compte_comme_sien, participation

    kworb = {
        t.id
        for t in (track, autre)
        if any(o.field == "spotify_streams" and o.source == "kworb" for o in ctx.obs.get(t.id, ()))
    }

    def compte(t) -> bool:
        noms = (t.artist.name,) if t.artist else ()
        return compte_comme_sien(participation(t, noms, t.groupes_artiste))

    choix = page_du_compteur([track, autre], kworb, compte)
    if choix is None:
        return None
    critere, gardee = choix
    if gardee is track:
        return Arbitrage(
            "le compteur est celui de cette fiche",
            "normal",
            f"{preuve} ; {critere}",
            regle="compteur.porte",
        )
    return Arbitrage(
        "le compteur compte sur l'autre fiche",
        "partager_compteur",
        f"{preuve} ; {critere} : « {gardee.title} » (#{gardee.id}) le porte",
        regle="compteur.porte_par_l_autre",
    )


def politique_compteur_partage(lire_spotify: Callable) -> Callable:
    """Deux fiches au même compteur Spotify. Version PROCHE montrée (ISRC,
    instrumental, paroles) : le compteur ne compte qu'une fois, sur l'original
    d'une version, sinon la fiche que Kworb a rattachée (`page_du_compteur`). Sinon, ce que
    Spotify sert pour chaque ID (`catalogue_designe`) : le titre de l'AUTRE
    fiche, aux paroles différentes, désigne un ID faux (retiré) ; chacun son
    titre, ce sont deux ID justes au compteur partagé. À défaut, un compteur égal
    à l'unité suffit (décision utilisateur 2026-12-24), une fois lu ce que sert
    Spotify quand les paroles diffèrent. Titres sans rapport, et le reste :
    l'humain."""
    from src.utils.catalogue_designe import page_designee, servi_spotify
    from src.utils.compteurs_partages import PAROLES_DIFFERENTES

    def juger(cas, track, ctx):
        if cas.detecteur != "compteur_partage" or track is None:
            return None
        preuves = cas.preuves or {}
        autre = next((t for t in ctx.disco if t.id == preuves.get("autre")), None)
        if (
            autre is None
            or track.spotify_id != preuves.get("spotify_id")
            or autre.spotify_id != preuves.get("autre_spotify_id")
        ):
            return None
        if preuves.get("titres_sans_rapport"):
            return None
        if preuves.get("version_proche"):
            return _garde_du_compteur(track, autre, ctx, preuves["version_proche"])

        def designee(fiche):
            servi = ctx.memo(
                f"catalogue_servi|spotify_id|{fiche.spotify_id}",
                lambda: servi_spotify(lire_spotify(fiche.spotify_id)),
            )
            verdict = page_designee(servi, [track, autre])
            return (servi, *verdict) if verdict else (servi, None, None)

        servi_t, critere_t, page_t = designee(track)
        servi_a, _critere_a, page_a = designee(autre)
        paroles = preuves.get("paroles")
        differentes = paroles is not None and paroles < PAROLES_DIFFERENTES
        if page_t is autre and differentes:
            return Arbitrage(
                "l'ID est celui de l'autre morceau : retirer",
                "retirer_spotify",
                f"Spotify sert « {servi_t.titre} » : {critere_t} désigne « {autre.title} » "
                f"(#{autre.id}) ; paroles communes {paroles:.0%}",
                regle="compteur.id_de_l_autre",
            )
        if page_a is track and differentes:
            return Arbitrage(
                "l'ID est celui de cette fiche",
                "normal",
                f"l'ID de « {autre.title} » sert « {servi_a.titre} », ce morceau",
                regle="compteur.id_de_cette_fiche",
            )
        # Les DEUX ID servent l'autre morceau, quelles que soient les paroles
        # (2026-10-29, « Champions » de Travis à 0,86, « Open Arms (just SZA) »
        # à 0,71 : Deezer et YouTube lui donnent 216 s, l'ID sert la version
        # avec Travis, 239 s). Simulé sur toute la base : 1 cas actif, juste.
        if page_t is autre and page_a is autre:
            commun = "" if paroles is None else f" ; paroles communes {paroles:.0%}"
            return Arbitrage(
                "les deux ID servent l'autre morceau : retirer celui-ci",
                "retirer_spotify",
                f"Spotify sert « {servi_t.titre} » pour les deux ID : {critere_t} désigne "
                f"« {autre.title} » (#{autre.id}){commun}",
                regle="compteur.deux_id_pour_l_autre",
            )
        if page_t is track and page_a is autre:
            return _garde_du_compteur(track, autre, ctx, "Spotify sert le titre de chaque fiche")
        exact = preuves.get("compteur_exact")
        if exact and not (differentes and (servi_t is None or servi_a is None)):
            return _garde_du_compteur(track, autre, ctx, f"compteur égal à l'unité ({exact:,})")
        return None

    return juger


def arbitrage_compteur(cas, track, ctx, lire_spotify=None) -> Arbitrage | None:
    """L'arbitrage de la famille « même compteur ». Lecteur injectable ; par
    défaut l'embed Spotify (gardé au brut)."""
    if cas.detecteur == "compteur_separe" and track is not None:
        # Le détecteur ne montre que deux lectures comparables et distinctes.
        return Arbitrage(
            "Spotify a séparé les compteurs : la fiche compte de nouveau le sien",
            "recompter",
            cas.motif,
            regle="compteur.separe",
        )
    if cas.detecteur != "compteur_partage":
        return None
    if lire_spotify is None:
        from src.utils.spotify_identity import lire_identite_http as lire_spotify
    arbitrage = politique_compteur_partage(lire_spotify)(cas, track, ctx)
    if arbitrage is not None and (cas.detecteur, arbitrage.action) in REGLES_COMPTEUR:
        return arbitrage
    return None


# ── Famille « même ID de catalogue, deux pages » — 2026-10-27 ───────────────

#: Simulée sur la base d'avant les retraits à la main du 2026-10-27 (rejeu du
#: brut, `catalogue_designe`) : 6 ID partagés, 6 tranchés comme l'utilisateur
#: et les témoins (Deuces : 274 s servis contre 338-339 s du long remix).
REGLES_CATALOGUE = frozenset(
    {
        ("id_catalogue_partage", "normal"),
        ("id_catalogue_partage", "retirer_spotify"),
        ("id_catalogue_partage", "delier_deezer"),
        # 2026-11-02 (décision utilisateur) : ce qui dérive d'un ID retiré part
        # avec lui — ISRC et ID Apple de l'autre page (« Higher » de The Game).
        ("identite_derivee", "retirer_identite_derivee"),
    }
)


def politique_catalogue_designe(lire_spotify: Callable, lire_deezer: Callable) -> Callable:
    """Ce que sert le catalogue pour l'ID partagé désigne UNE page
    (`catalogue_designe.page_designee`) : elle le garde (« ✓ Normal »), les
    autres le perdent. Rien de servi, ou aucun critère qui n'en retienne
    qu'une : l'humain. `lire_*` : `id -> lecture brute | None`."""
    from src.utils.catalogue_designe import page_designee, servi_deezer, servi_spotify

    def juger(cas, track, ctx):
        if cas.detecteur != "id_catalogue_partage" or track is None:
            return None
        preuves = cas.preuves or {}
        if preuves.get("meme_enregistrement"):
            return None  # à fusionner : décision humaine, l'ID n'a pas à partir
        if preuves.get("spotify_id"):
            champ, valeur, action = "spotify_id", preuves["spotify_id"], "retirer_spotify"
            if track.spotify_id != valeur:
                return None

            def lire():
                return servi_spotify(lire_spotify(valeur))

        elif preuves.get("deezer_id"):
            champ, valeur, action = "deezer_id", preuves["deezer_id"], "delier_deezer"
            if track.deezer_id is None or int(track.deezer_id) != int(valeur):
                return None

            def lire():
                return servi_deezer(lire_deezer(int(valeur)))

        else:
            return None
        porteuses = [track] + [t for t in ctx.disco if t.id in set(preuves.get("autres") or ())]
        # Une lecture par ID, pas une par porteuse.
        servi = ctx.memo(f"catalogue_servi|{champ}|{valeur}", lire)
        verdict = page_designee(servi, porteuses)
        if verdict is None:
            return None
        critere, gardee = verdict
        if gardee is track:
            return Arbitrage(
                "l'ID est celui de cette page",
                "normal",
                f"le catalogue sert « {servi.titre} » : seule page retenue par {critere}",
                regle="catalogue.de_cette_page",
            )
        return Arbitrage(
            "l'ID est celui d'une autre page : retirer",
            action,
            f"le catalogue sert « {servi.titre} » : {critere} désigne « {gardee.title} » "
            f"(#{gardee.id})",
            regle="catalogue.d_une_autre_page",
        )

    return juger


def arbitrage_catalogue(cas, track, ctx, lire_spotify=None, lire_deezer=None) -> Arbitrage | None:
    """L'arbitrage de la famille « même ID de catalogue ». Lecteurs injectables ;
    par défaut, l'embed Spotify (gardé au brut) et `GET /track` de Deezer."""
    if cas.detecteur == "identite_derivee" and track is not None:
        # Le détecteur exige déjà la preuve : l'ID de l'autre page est refusé ici.
        return Arbitrage(
            "ISRC / ID Apple de l'autre page : retirer",
            "retirer_identite_derivee",
            cas.motif,
            regle="catalogue.identite_derivee",
        )
    if cas.detecteur != "id_catalogue_partage":
        return None
    if lire_spotify is None:
        from src.utils.spotify_identity import lire_identite_http as lire_spotify
    if lire_deezer is None:
        from src.utils.deezer_identity import lire_piste_http as lire_deezer
    arbitrage = politique_catalogue_designe(lire_spotify, lire_deezer)(cas, track, ctx)
    if arbitrage is not None and (cas.detecteur, arbitrage.action) in REGLES_CATALOGUE:
        return arbitrage
    return None


def _autre_fichier(version, d_id: int) -> bool:
    """La version nommée (`version`, sa fiche) n'est pas le fichier de l'ID
    (`d_id` s) : plus de `ECART_VERSION_S` d'écart, ou plus
    d'`ECART_FICHIER_S` quand deux catalogues lus par leur ID confirment sa
    durée à `ECART_FICHIER_S` près."""
    ecart = abs(int(version.duration) - d_id)
    if ecart > ECART_VERSION_S:
        return True
    durees = _durees(version)
    confirmee = sum(
        1
        for s in CATALOGUES
        if durees.get(s) and abs(int(durees[s]) - int(version.duration)) <= ECART_FICHIER_S
    )
    return ecart > ECART_FICHIER_S and confirmee >= 2


def politique_id_spotify_version(cas, track, ctx):
    """La page Spotify de l'ID nomme une AUTRE version (« Deep Diving - me n ü
    Remix » pour « Deep Diving », « K-POP » pour « K-POP (Chopped &
    Screwed) ») ; l'ID est pourtant celui de la fiche quand trois choses le
    montrent (2026-10-29) :
      · la version nommée a SA fiche chez l'artiste, avec son propre ID
        Spotify — l'ID de la fiche n'est pas le sien ;
      · sa durée diffère de celle de l'ID de plus de `ECART_VERSION_S` ;
      · un catalogue de la fiche lu par SON identifiant (Deezer, Apple) donne
        la durée de l'ID, à `ECART_FICHIER_S` près.
    ✓ Normal : aucune donnée ne change. Deux versions à la même durée
    (instrumental, édition) restent à l'humain.

    L'écart suffit au-delà d'`ECART_FICHIER_S` quand la durée de la version
    nommée est elle-même confirmée par deux catalogues lus par leur ID : deux
    fichiers distincts, sûrement (Travis « FRANCHISE (REMIX) » 207 s, Deezer du
    remix 207 s ; « FRANCHISE » 202 s chez Deezer, Spotify et ReccoBeats ;
    2026-10-31). Rien n'est modifié, l'action n'est pas destructive."""
    preuves = cas.preuves or {}
    sert = preuves.get("spotify_sert")
    if cas.detecteur != "id_spotify_version" or track is None or not sert:
        return None
    durees = _durees(track)
    d_id = durees.get("spotify_web")
    temoin = next(
        (
            (s, durees[s])
            for s in ("deezer", "apple_music")
            if durees.get(s) and d_id and abs(int(durees[s]) - int(d_id)) <= ECART_FICHIER_S
        ),
        None,
    )
    if temoin is None:
        return None
    cle = _titre_sans_feat(sert)
    ids_de_la_fiche = {track.spotify_id, *(track.spotify_ids or [])}
    nommees = [t for t in ctx.disco if t is not track and _titre_sans_feat(t.title) == cle]
    if not nommees or not all(
        t.spotify_id
        and t.spotify_id not in ids_de_la_fiche
        and t.duration
        and _autre_fichier(t, int(d_id))
        for t in nommees
    ):
        return None
    autre = nommees[0]
    return Arbitrage(
        "l'ID est celui de la fiche : la version nommée a sa propre fiche",
        "normal",
        f"« {autre.title} » : ID {autre.spotify_id}, {autre.duration} s ; l'ID de la "
        f"fiche {d_id} s = {temoin[0]} {temoin[1]} s",
        regle="id_spotify.version_a_sa_fiche",
    )


def politique_spotify_confirme(cas, track, _ctx):
    """La durée de l'ID Spotify, démentie par un témoin, est CONFIRMÉE par un
    autre catalogue lu par SON identifiant (Apple, Deezer) à `ECART_FICHIER_S`
    près : l'ID est le bon, le témoin contraire décrit une autre édition
    (2026-10-31, SP1 : « Take 'Em High » Spotify 179 = Apple 179 contre Deezer
    207 ; « Ghetto » Spotify 219 = Apple 220 contre Deezer 204). ✓ Normal."""
    if cas.detecteur != "duree_spotify" or track is None:
        return None
    durees = _durees(track)
    d = durees.get("spotify_web")
    if not d:
        return None
    temoins = [
        f"{s} {durees[s]} s"
        for s in ("apple_music", "deezer")
        if durees.get(s) and abs(int(durees[s]) - int(d)) <= ECART_FICHIER_S
    ]
    if not temoins:
        return None
    return Arbitrage(
        "ID Spotify confirmé par un autre catalogue : ✓ Normal",
        "normal",
        f"spotify_web {d} s = {', '.join(temoins)}",
        regle="id_spotify.confirme_par_un_catalogue",
    )
