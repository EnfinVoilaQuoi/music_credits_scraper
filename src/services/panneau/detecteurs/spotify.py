"""ID Spotify et de catalogue : proposé, d'une autre version, porté par deux fiches ;
même compteur ; identité dérivée d'un ID refusé ; sœurs divergentes.
"""

from __future__ import annotations

from src.services.panneau.detecteurs.doublons import doublon_de_titre
from src.utils.catalogue_designe import meme_enregistrement_prouve
from src.utils.compteurs_partages import (
    PLANCHER,
    compteurs_separes,
    lectures,
    meme_compteur,
    paires_au_compteur_exact,
    titres_parents,
    titres_sans_rapport,
    version_proche,
)
from src.utils.concordance_paroles import paroles_de_reference, recouvrement_bigrammes
from src.utils.spotify_identity import CHAMP_ID_PROPOSE, remix_d_autres_artistes, variante_etrangere
from src.utils.title_matching import names_match_as_words
from src.utils.version_descriptors import reeditions_evidentes, remixeur_du_titre


def id_spotify_propose(track, ctx):
    """Un ID Spotify PROPOSÉ par une source qui n'a plus le droit d'en poser
    (SongBPM, ② de l'étape Identité — 2026-09-28) et que la fiche ne porte pas.
    Fiche sans ID : l'utilisateur peut le poser. Fiche à un AUTRE ID : peut-être
    une autre édition, peut-être l'ID de la fiche est faux — c'est dit, rien
    n'est tranché. Un ID déjà refusé (`retirer_id_spotify`) n'est plus montré."""
    proposes = {
        str(o.value): o.source
        for o in ctx.obs.get(track.id, [])
        if o.field == CHAMP_ID_PROPOSE and o.value
    }
    connus = set(track.get_all_spotify_ids())
    candidats = sorted(sid for sid in proposes if sid not in connus)
    if not candidats:
        return None
    from src.utils.corrections_fiches import ids_refuses

    refuses = ids_refuses(track)
    candidats = [sid for sid in candidats if sid not in refuses]
    if not candidats:
        return None
    sid = candidats[0]
    source = proposes[sid]
    if track.spotify_id:
        motif = f"{source} désigne l'ID Spotify {sid} — la fiche porte {track.spotify_id}"
    else:
        motif = f"{source} propose l'ID Spotify {sid} (fiche sans ID)"
    return motif, {
        "spotify_id_propose": sid,
        "spotify_id_fiche": track.spotify_id,
        "source": source,
    }


def id_spotify_autre_version(track, _ctx=None):
    """Le titre de la page Spotify porte un descripteur de version que la fiche
    n'a pas, ou l'inverse : « Repose en paix (Remix) » portait l'ID de
    *Repose en paix*, « Waves (OG) » celui de *waves* de Miguel (la signature
    des 73 variantes de 2026-09-21, sur des ID antérieurs au gate). Un remix
    dont le REMIXEUR est crédité sur la page est bien le remix (« Know No
    Better (BROHUG Remix) », titré « Know No Better » chez Spotify)."""
    page = track.spotify_page_title
    if not track.spotify_id or not page:
        return None
    titre, _, credits = page.partition(" • ")
    if not variante_etrangere(track, {"name": titre}):
        # Un remix nu dont la page crédite d'autres artistes que les siens (et
        # pas ses invités) : un autre remix, que le titre seul ne trahit pas.
        autre = remix_d_autres_artistes(track, titre, credits.split(", "))
        if autre is None:
            return None
        inconnus, absents = autre
        return (
            f"l'ID Spotify sert « {titre} », crédité à {', '.join(inconnus)} sans "
            f"{', '.join(absents)} — un autre remix ?",
            {"spotify_id": track.spotify_id, "spotify_sert": titre, "credites": credits},
        )
    remixeur = remixeur_du_titre(track.title)
    if remixeur and names_match_as_words(remixeur, credits):
        return None
    return (
        f"l'ID Spotify sert « {titre} » — une autre version ?",
        {"spotify_id": track.spotify_id, "spotify_sert": titre},
    )


def id_spotify_partage(track, ctx):
    """Deux fiches qui ne sont pas des lignes sœurs (pages Genius différentes)
    portent la même édition Spotify : c'est le MÊME enregistrement, deux pages
    Genius pour un morceau (Kanye « Castro » ×2, « SKY CITY » / « Sky City »).
    UN cas par groupe ; un doublon de titre déjà signalé n'en refait pas un."""

    def fabrique():
        par_id: dict[str, list] = {}
        for t in ctx.disco:
            for sid in set(t.spotify_ids or ([t.spotify_id] if t.spotify_id else [])):
                par_id.setdefault(sid, []).append(t)
        return par_id

    index = ctx.memo("par_spotify_id", fabrique)
    for sid in track.spotify_ids or ([track.spotify_id] if track.spotify_id else []):
        autres = [
            t
            for t in index.get(sid, ())
            if t is not track and not (t.genius_id and t.genius_id == track.genius_id)
        ]
        if not autres or any(
            t.id is not None and track.id is not None and t.id < track.id for t in autres
        ):
            continue
        if sid == track.spotify_id and _porteuses_de_l_id(ctx, "spotify_id", sid):
            continue  # `id_catalogue_partage` le juge
        if all(doublon_de_titre(t, ctx) or doublon_de_titre(track, ctx) for t in autres):
            continue
        return (
            f"même ID Spotify que « {autres[0].title} »"
            + (f" ({autres[0].artist.name})" if autres[0].artist else "")
            + " — même enregistrement, deux pages Genius ?",
            {"autres": [t.id for t in autres], "spotify_id": sid},
        )
    return None


#: Colonnes d'identité qu'un catalogue sert (titre, interprète, album, date).
CHAMPS_DU_CATALOGUE = ("spotify_id", "deezer_id")


def _id_du_catalogue(track, champ: str):
    return track.spotify_id if champ == "spotify_id" else track.deezer_id


def _porteuses_de_l_id(ctx, champ: str, valeur) -> list:
    """Les fiches de l'artiste qui portent `valeur` en `champ` PRINCIPAL, quand
    elles sont au moins deux PAGES Genius différentes (ni lignes sœurs, ni
    fiche sans page) et pas une réédition évidente ; [] sinon."""

    def fabrique():
        groupes: dict = {}
        for t in ctx.disco:
            for c in CHAMPS_DU_CATALOGUE:
                v = _id_du_catalogue(t, c)
                if v:
                    groupes.setdefault((c, str(v)), []).append(t)
        retenus = {}
        for cle, ts in groupes.items():
            pages = {t.genius_id for t in ts}
            if len(pages) < 2 or None in pages:
                continue
            if reeditions_evidentes([(t.title, t.album, t.duration) for t in ts]):
                continue
            retenus[cle] = ts
        return retenus

    return ctx.memo("porteuses_par_id_de_catalogue", fabrique).get((champ, str(valeur)), [])


def id_catalogue_partage(track, ctx):
    """Le même ID Spotify ou Deezer PRINCIPAL sur deux pages Genius : la même
    recherche de titre l'a posé sur les deux (« Forever » de Lil Wayne et celui
    de Drake, 2026-10-27). Ce que sert le catalogue pour l'ID désigne la page
    (`politiques_revue.politique_catalogue_designe`) ; UN cas par fiche
    porteuse, pour que chacune garde ou perde l'ID par sa propre correction."""
    for champ in CHAMPS_DU_CATALOGUE:
        valeur = _id_du_catalogue(track, champ)
        porteuses = _porteuses_de_l_id(ctx, champ, valeur) if valeur else []
        if track not in porteuses:
            continue
        autres = [t for t in porteuses if t is not track]
        catalogue = "Spotify" if champ == "spotify_id" else "Deezer"
        memes = [t for t in autres if meme_enregistrement_prouve(track, t)]
        if memes:
            return (
                f"même enregistrement que « {memes[0].title} » (#{memes[0].id}), deux pages : "
                "à fusionner — même ISRC sur deux pages Deezer, mêmes paroles, même durée",
                {champ: valeur, "autres": [t.id for t in autres], "meme_enregistrement": True},
            )
        return (
            f"même ID {catalogue} que « {autres[0].title} »"
            + (f" et {len(autres) - 1} autre(s)" if len(autres) > 1 else "")
            + " — à quelle page est-il ?",
            {champ: valeur, "autres": [t.id for t in autres]},
        )
    return None


def identite_derivee(track, ctx):
    """L'ISRC ou l'ID Apple d'une AUTRE page, restés après le retrait de l'ID
    de catalogue qui les avait apportés : la fiche REFUSE un ID Spotify ou
    Deezer que l'autre page porte (`id_catalogue_partage`, ou à la main), elle
    n'est donc pas cet enregistrement — ce qui en dérive part avec lui
    (2026-11-02 : « Higher » de The Game & Dr. Dre gardait l'ISRC, l'ID Apple
    et la durée du « Higher » d'Eminem, et l'enrichissement relisait ReccoBeats
    par cet ISRC). Rien sans ce refus : deux pages au même ISRC sans autre
    preuve restent à `id_partage`. Une ÉDITION notée avec l'ID refusé, à
    l'ISRC de l'autre page, est la sienne (2026-11-03 : « Cellphone » de
    The Game gardait l'édition Bonus de « Cellphone ft. Dubb »)."""
    from src.utils.corrections_fiches import deezer_refuses, ids_refuses

    isrc = (track.isrc or "").upper() or None
    apple = str(track.apple_music_id) if track.apple_music_id else None
    editions = ctx.isrc_editions.get(track.id, {})
    if not isrc and not apple and not editions:
        return None
    isrcs_editions = set(editions.values())
    autres = [
        t
        for t in ctx.disco
        if t is not track
        and not (t.genius_id and t.genius_id == track.genius_id)
        and (
            (isrc and (t.isrc or "").upper() == isrc)
            or (apple and t.apple_music_id and str(t.apple_music_id) == apple)
            or (t.isrc and t.isrc.upper() in isrcs_editions)
        )
    ]
    if not autres:
        return None
    refuses_spotify, refuses_deezer = ids_refuses(track), deezer_refuses(track)
    for autre in autres:
        preuve = (
            f"ID Spotify {autre.spotify_id}"
            if autre.spotify_id and autre.spotify_id in refuses_spotify
            else (
                f"ID Deezer {autre.deezer_id}"
                if autre.deezer_id and int(autre.deezer_id) in refuses_deezer
                else None
            )
        )
        if preuve is None:
            continue
        preuves = {"autre": autre.id, "autre_titre": autre.title, "refus": preuve}
        if isrc and (autre.isrc or "").upper() == isrc:
            preuves["isrc"] = isrc
        if apple and autre.apple_music_id and str(autre.apple_music_id) == apple:
            preuves["apple_music_id"] = apple
        a_rendre = sorted(
            label for label, i in editions.items() if autre.isrc and i == autre.isrc.upper()
        )
        if a_rendre:
            preuves["editions"] = a_rendre
        portes = " et ".join(
            [
                f"{nom} {preuves[cle]}"
                for nom, cle in (("ISRC", "isrc"), ("ID Apple", "apple_music_id"))
                if cle in preuves
            ]
            + [f"l'édition « {label} »" for label in a_rendre]
        )
        return (
            f"{portes} de « {autre.title} » (#{autre.id}), dont la fiche refuse l'{preuve}",
            preuves,
        )
    return None


#: Fenêtre de recherche des paires : deux compteurs lus à quelques semaines
#: d'écart restent à 5 % l'un de l'autre ; `meme_compteur` juge ensuite. Vaut
#: aussi pour une égalité exacte : au-delà, Kworb compte deux morceaux (« Deuces
#: (Remix) » 22,8 M / 17,6 M) ou l'égalité est un hasard (Caballero « NEW » /
#: « Gambinos », 1 017 993 lus à trois jours d'écart, 2026-12-24).
_FENETRE_COMPTEUR = 1.05


def _paires_de_compteur(ctx) -> dict:
    """`{track_id: [(autre fiche, recouvrement des paroles, compteur exact)]}` :
    deux fiches (pages Genius et ID Spotify différents) dont les compteurs
    Spotify sont égaux à l'unité (`paires_au_compteur_exact`), ou, titres
    parents, suivent UNE courbe (`compteurs_partages.meme_compteur`)."""
    fiches = sorted(
        (t for t in ctx.disco if t.spotify_id and (t.streams.spotify_streams or 0) >= PLANCHER),
        key=lambda t: t.streams.spotify_streams,
    )
    exacts = paires_au_compteur_exact(
        {t.spotify_id: ctx.lectures_web.get(t.spotify_id, ()) for t in fiches}
    )
    paires: dict = {}

    def noter(a, b, exact):
        ra = paroles_de_reference(a.lyrics.text, a.lyrics.source)
        rb = paroles_de_reference(b.lyrics.text, b.lyrics.source)
        rec = recouvrement_bigrammes(ra, rb) if ra and rb else None
        paires.setdefault(a.id, []).append((b, rec, exact))
        paires.setdefault(b.id, []).append((a, rec, exact))

    par_id: dict = {}
    for t in fiches:
        par_id.setdefault(t.spotify_id, []).append(t)
    for ids, compteur in exacts.items():
        sa, sb = sorted(ids)
        for a in par_id[sa]:
            for b in par_id[sb]:
                bas, haut = sorted((a.streams.spotify_streams, b.streams.spotify_streams))
                if haut > bas * _FENETRE_COMPTEUR or (a.genius_id and a.genius_id == b.genius_id):
                    continue
                noter(a, b, compteur)
    for i, a in enumerate(fiches):
        for b in fiches[i + 1 :]:
            if b.streams.spotify_streams > a.streams.spotify_streams * _FENETRE_COMPTEUR:
                break
            if a.spotify_id == b.spotify_id or (a.genius_id and a.genius_id == b.genius_id):
                continue
            if frozenset((a.spotify_id, b.spotify_id)) in exacts:
                continue
            if not titres_parents(a.title, b.title):
                continue
            rythme = max(a.streams.spotify_daily_streams or 0, b.streams.spotify_daily_streams or 0)
            if not meme_compteur(
                lectures(ctx.obs.get(a.id)), lectures(ctx.obs.get(b.id)), rythme or None
            ):
                continue
            noter(a, b, None)
    return paires


def compteur_partage(track, ctx):
    """Deux fiches, deux ID Spotify, UN compteur (règle 2a, 2026-10-27) : il
    entre deux fois dans les totaux. Version proche (même ISRC, instrumental,
    paroles communes) : le compteur ne compte que sur une fiche ; sinon un des
    deux ID est souvent celui de l'autre morceau — ce que sert Spotify le dit
    (`politiques_revue.politique_compteur_partage`). Un compteur égal à l'unité
    est une preuve à lui seul, sauf titres sans rapport. UN cas par fiche."""
    paires = ctx.memo("paires_de_compteur", lambda: _paires_de_compteur(ctx))
    for autre, rec, exact in paires.get(track.id, ()):
        preuve = version_proche(track, autre, rec)
        preuves = {
            "spotify_id": track.spotify_id,
            "autre": autre.id,
            "autre_titre": autre.title,
            "autre_spotify_id": autre.spotify_id,
            "version_proche": preuve,
            "paroles": None if rec is None else round(rec, 2),
        }
        suite = preuve or "paroles différentes : un des ID est-il faux ?"
        if exact:
            preuves["compteur_exact"] = exact
            suite = preuve or f"{exact:,} lus sur les deux"
            if titres_sans_rapport(track.title, autre.title):
                preuves["titres_sans_rapport"] = True
                suite = f"{exact:,} lus sur les deux, titres sans rapport : un des ID est-il faux ?"
        return (
            f"même compteur Spotify que « {autre.title} » "
            f"({autre.streams.spotify_streams:,}) — {suite}",
            preuves,
        )
    return None


def _lecture_web(track, ctx):
    """La dernière lecture du compteur par l'ID de la fiche (`spotify_web`)."""
    lues = lectures(o for o in ctx.obs.get(track.id) or () if o.source == "spotify_web")
    return max(lues, key=lambda x: x[1]) if lues else None


def compteur_separe(track, ctx):
    """Le compteur de la fiche est compté sur une autre (règle 2a), mais Spotify
    a SÉPARÉ les deux depuis (« Back Like That », 2026-12-22) : le refus prive la
    fiche de ses propres streams. Jugé sur deux lectures du lecteur web proches
    dans le temps. Si plusieurs fiches ont le titre de la porteuse, une seule au
    même compteur suffit à garder le refus."""
    porteuse = track.streams.compte_sur
    lue = _lecture_web(track, ctx) if porteuse and track.spotify_id else None
    if lue is None:
        return None
    autres = [t for t in ctx.disco if t.id != track.id and t.title == porteuse]
    verdicts = [(compteurs_separes(lue, _lecture_web(t, ctx)), t) for t in autres]
    if not verdicts or any(v is not True for v, _ in verdicts):
        return None
    autre = verdicts[0][1]
    return (
        f"compteur compté sur « {porteuse} », mais Spotify les a séparés : {lue[0]:,} ici, "
        f"{_lecture_web(autre, ctx)[0]:,} là-bas",
        {"spotify_id": track.spotify_id, "autre": autre.id, "autre_titre": porteuse},
    )


def soeurs_identite_divergente(ctx):
    """Deux lignes du MÊME enregistrement (même page Genius, artistes
    différents) portent deux identités différentes — deux ID Spotify, deux
    liens YouTube, un « inédit » d'un côté seulement. Aucune n'est « la plus
    récente » : l'une des deux est fausse, l'utilisateur tranche (décision
    2026-10-12). La synchronisation ne fait que combler, elle ne verra jamais
    ce cas."""
    cas = []
    for d in ctx.soeurs:
        detail = " · ".join(f"{a} : {v}" for a, v in sorted(d["valeurs"].items()))
        cas.append(
            (
                d["titre"],
                f"{d['colonne']} différent selon la ligne — {detail}",
                {
                    "kind": f"{d['colonne']}:{'|'.join(sorted(map(str, d['valeurs'].values())))}",
                    "track_ids": [d["track_id"]],
                },
            )
        )
    return cas
