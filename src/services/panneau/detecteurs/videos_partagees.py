"""Vidéo portée par PLUSIEURS fiches : à qui est-elle, et sur quel témoin ?"""

from __future__ import annotations

import re

from src.services.panneau.modele import DECISION, INFORMATION
from src.utils.seuils_durees import AUTRE_VERSION_S, MEME_ENREGISTREMENT_S, MEME_FICHIER_S
from src.utils.sources_par_id import TEMOINS_HORS_VIDEO
from src.utils.title_matching import cle_album, contains_as_words, normalize_name, normalize_title
from src.utils.version_descriptors import (
    meme_titre_de_base,
    meme_titre_normalise,
    meme_version_publiee,
    porte_une_version,
    titre_d_original,
)
from src.utils.video_nommee import _FREESTYLE_RE, _mots, _place_de_l_artiste, video_nomme
from src.utils.vote_durees import famille

# ── Vidéos, streams, dates ──────────────────────────────────────────────────


def _proprietaires_des_videos(ctx) -> dict[str, list]:
    """`{video_id: [fiches qui la portent]}` — mémorisé par ouverture."""

    def fabrique():
        par_video: dict[str, list] = {}
        for t in ctx.disco:
            for v in t.videos or []:
                if v.video_id:
                    par_video.setdefault(v.video_id, []).append(t)
        return par_video

    return ctx.memo("proprietaires_videos", fabrique)


def _nombre_de_pages(proprietaires: dict, video_id: str) -> int:
    """Combien d'ENREGISTREMENTS portent la vidéo : les lignes sœurs (même
    page Genius, chez un groupe et chez son membre, réunis par la
    discographie) n'en font qu'un — compter les lignes en faisait un partage."""
    return len({_page(t) for t in proprietaires.get(video_id, ())})


#: « Artiste - Titre » : la tête d'un titre de vidéo, avant le premier tiret.
_TETE_DE_VIDEO_RE = re.compile(r"^(.+?)\s+[-–—]\s+")


#: Les invités de la tête (« Kid Cudi feat Arie Dixon & … ») ne sont pas
#: l'interprète principal.
_INVITES_DE_TETE_RE = re.compile(r"\s+(?:feat\.?|ft\.?|featuring|avec|w/)\s.*$", re.IGNORECASE)


def interprete_principal_de_la_video(v) -> str | None:
    """L'interprète PRINCIPAL d'une vidéo : le premier artiste que la recherche
    a vu (e60) ; sinon la tête « Artiste - Titre » de son titre, invités
    coupés. None si le titre n'a pas cette forme (« KING », « Moon - Kanye
    West » donne « Moon », qui ne nomme personne)."""
    if v.recherche and v.recherche.get("artistes"):
        return v.recherche["artistes"][0]
    m = _TETE_DE_VIDEO_RE.match(v.title or "")
    return _INVITES_DE_TETE_RE.sub("", m.group(1)) if m else None


def _page(track):
    """L'enregistrement d'une fiche : sa page Genius (les lignes sœurs n'en
    font qu'un), sinon la fiche elle-même."""
    return track.genius_id or f"fiche:{track.id}"


#: Plusieurs interprètes dans la queue d'un titre (« Moon - Kanye West, Sunday
#: Service ») : elle ne désigne personne.
_PLUSIEURS_INTERPRETES_RE = re.compile(r",|&|\s+x\s+|/", re.IGNORECASE)


#: Mots d'édition d'un titre d'album (« Cruis'n USA (Deluxe) », « The
#: Graduates EP ») : la vidéo nomme le disque sans eux.
_EDITION_D_ALBUM_RE = re.compile(r"\s*[\(\[][^)\]]*[\)\]]|\s+(?:ep|deluxe)\s*$", re.IGNORECASE)


def _elue(fiches, predicat):
    """La page que `predicat` désigne SEULE parmi `fiches`, sinon None."""
    elues = {_page(t) for t in fiches if predicat(t)}
    return elues.pop() if len(elues) == 1 else None


def _principal_de_la_fiche(t) -> str:
    return normalize_name(t.primary_artist_name or (t.artist.name if t.artist else ""))


def _par_interprete(fiches, v):
    """L'interprète principal de la vidéo (`interprete_principal_de_la_video`)
    désigne sa fiche. Sinon, pour un titre « Titre - Artiste » (« ON MY OWN -
    CONSEQUENCE ft. KID CUDI », « Sky High - KiD CuDi », 2026-10-29), la
    QUEUE, invités coupés — si elle ne nomme qu'un interprète."""
    principal = interprete_principal_de_la_video(v)
    if principal:
        cible = normalize_name(principal)
        elues = {_page(t) for t in fiches if contains_as_words(_principal_de_la_fiche(t), cible)}
        if elues or (v.recherche and v.recherche.get("artistes")):
            return (elues.pop(), principal) if len(elues) == 1 else None
    m = _TETE_DE_VIDEO_RE.match(v.title or "")
    if not m:
        return None
    queue = _INVITES_DE_TETE_RE.sub("", re.sub(r"[\(\[][^)\]]*[\)\]]", "", v.title[m.end() :]))
    if not queue.strip() or _PLUSIEURS_INTERPRETES_RE.search(queue):
        return None
    cible = normalize_name(queue)
    page = _elue(fiches, lambda t: contains_as_words(_principal_de_la_fiche(t), cible))
    return (page, queue.strip()) if page else None


def _lien_de(t, video_id):
    return next((x for x in t.videos or [] if x.video_id == video_id), None)


def _album_nu(album: str | None) -> str:
    return normalize_title(_EDITION_D_ALBUM_RE.sub("", album or "")) if album else ""


def _temoins_du_proprietaire(fiches, v) -> list[tuple[str, str]]:
    """`[(page désignée, témoin)]` : ce qui, dans la base, désigne la page à qui
    revient la vidéo (tri des 47 `video_partagee` du 2026-10-29)."""
    temoins = []
    if (par := _par_interprete(fiches, v)) is not None:
        temoins.append((par[0], f"interprète principal de la vidéo : {par[1]}"))
    # Un lien posé À LA MAIN sur une seule page (« Reborn » sur *KIDS SEE
    # GHOSTS*, et non le remix de Dirty Nice que la page d'album YTM porte).
    manuelle = _elue(
        fiches, lambda t: (lien := _lien_de(t, v.video_id)) is not None and lien.source == "manual"
    )
    if manuelle:
        temoins.append((manuelle, "lien posé à la main"))
    # L'album nommé par le titre de la vidéo (« Low (Cruis'n Usa) »), s'il n'est
    # pas le titre du morceau lui-même (un single éponyme se nommerait partout).
    titre_video = normalize_title(v.title or "")
    nomme = _elue(
        fiches,
        lambda t: len(a := _album_nu(t.album)) >= 4
        and a != normalize_title(t.title or "")
        and contains_as_words(a, titre_video),
    )
    if nomme:
        temoins.append((nomme, "album nommé par la vidéo"))
    # Ce que la recherche a vu, sur l'une quelconque des lignes qui portent la
    # vidéo (« Double Discours - Live » : sur la ligne de *Jihad* seulement).
    vus = {
        (lien.recherche or {}).get("album")
        for t in fiches
        if (lien := _lien_de(t, v.video_id)) is not None and (lien.recherche or {}).get("album")
    }
    if len({_album_nu(a) for a in vus}) == 1:
        vu = vus.pop()
        recherche = _elue(fiches, lambda t: _album_nu(t.album) == _album_nu(vu))
        if recherche:
            temoins.append((recherche, f"album vu par la recherche : {vu}"))
    seule = _elue(fiches, lambda t: video_nomme(t, v))
    if seule:
        temoins.append((seule, "seule page que la vidéo nomme"))
    if (par_duree := _par_la_duree(fiches, v.video_id)) is not None:
        temoins.append(par_duree)
    if (par_chaine := _par_la_chaine(fiches, v.video_id)) is not None:
        temoins.append(par_chaine)
    if (par_album := _par_l_album_ytm(fiches, v.video_id)) is not None:
        temoins.append(par_album)
    return temoins


def _chaine_de(fiches, video_id) -> tuple[str, str] | None:
    """`(nom de la chaîne, artiste qu'elle nomme)` de la vidéo (e63), lue sur
    l'une quelconque des lignes qui la portent, ou None."""
    from src.utils.chaines_youtube import artiste_de_la_chaine

    for t in fiches:
        lien = _lien_de(t, video_id)
        if lien is not None and lien.channel:
            artiste = artiste_de_la_chaine(lien.channel, lien.channel_id)
            return (lien.channel, artiste) if artiste else None
    return None


def _par_la_chaine(fiches, video_id):
    """`(page, témoin)` : la chaîne de la vidéo (e63, « X - Topic » ou chaîne
    officielle déclarée) nomme l'interprète principal d'UNE page, et aucun
    artiste — principal, invité, artiste de la ligne — des autres (2026-10-29 :
    « Castro » de « Yo Gotti - Topic » → Yo Gotti, pas CyHi ; « Hiver » de
    « aladin 135 - Topic » → Aladin 135, pas PLK)."""
    chaine = _chaine_de(fiches, video_id)
    if chaine is None:
        return None
    nom, artiste = chaine
    places: dict = {}
    for t in fiches:
        places.setdefault(_page(t), set()).add(_place_de_l_artiste(t, artiste))
    principales = [p for p, s in places.items() if "principal" in s]
    if len(principales) != 1:
        return None
    if any(s != {"étranger"} for p, s in places.items() if p != principales[0]):
        return None
    return principales[0], f"chaîne de l'interprète : {nom}"


#: Écart au-delà duquel une page n'est pas l'enregistrement de la vidéo (la
#: tolérance du vote, `MEME_ENREGISTREMENT_S`).
_ECART_AUTRE_PAGE_S = MEME_ENREGISTREMENT_S


def _par_la_duree(fiches, video_id):
    """`(page, témoin)` : la durée de la VIDÉO (`track_videos.duration`, e62)
    est celle des catalogues d'UNE page, à 2 s, et toutes les autres pages
    ont des catalogues à plus de `_ECART_AUTRE_PAGE_S` (2026-10-29 : « KING »
    157 s, VULTURES 1 157 s, BULLY 126 s ; « I CAN'T WAIT » 128 s, BULLY
    127 s, DELUXE 137 s). Une page sans durée de catalogue ne se juge pas :
    rien."""
    duree = next(
        (
            lien.duration
            for t in fiches
            if (lien := _lien_de(t, video_id)) is not None and lien.duration
        ),
        None,
    )
    if not duree:
        return None
    proches = set()
    for t in fiches:
        catalogues = [
            int(d)
            for s in TEMOINS_HORS_VIDEO
            if (d := (t.durations_observees or {}).get(s)) is not None
        ]
        if not catalogues:
            return None
        if all(abs(d - duree) <= MEME_FICHIER_S for d in catalogues):
            proches.add(_page(t))
        elif not all(abs(d - duree) > _ECART_AUTRE_PAGE_S for d in catalogues):
            return None  # ni elle, ni nettement une autre : rien ne se dit
    if len(proches) != 1:
        return None
    return next(iter(proches)), f"durée de la vidéo ({duree} s) = ses catalogues seuls"


def _par_l_album_ytm(fiches, video_id):
    """`(page, témoin)` : la vidéo est, pour UNE page seulement, la piste de sa
    page d'album YouTube Music (`ytm_album`), et sa durée (e62) est celle des
    catalogues de cette page, à 2 s — les autres n'ont aucun catalogue à moins
    de `_ECART_AUTRE_PAGE_S` (une page SANS catalogue ne dément rien : c'est
    ce qui distingue ce témoin de `_par_la_duree`). « 530 » : l'audio
    « ¥$ - Topic » (288 s) de *VULTURES 2* (288 s), posée aussi par Genius sur
    « 530 (Haikou LP) », sans catalogue (2026-10-30). Un titre fait de signes
    seuls (« * (Part. 1) ») ne se rapproche pas sûrement d'une piste d'album
    (« * * * * * » posée sur la Part. 1, 39 s, au lieu de la Part. 3) : rien."""
    album = {
        _page(t)
        for t in fiches
        if (lien := _lien_de(t, video_id)) is not None and lien.source == "ytm_album"
    }
    if len(album) != 1:
        return None
    page = album.pop()
    duree = next(
        (
            lien.duration
            for t in fiches
            if (lien := _lien_de(t, video_id)) is not None and lien.duration
        ),
        None,
    )
    if not duree:
        return None
    for t in fiches:
        catalogues = [
            int(d)
            for s in TEMOINS_HORS_VIDEO
            if (d := (t.durations_observees or {}).get(s)) is not None
        ]
        if _page(t) == page:
            if not _titre_sans_parentheses(t) or not catalogues:
                return None
            if not all(abs(d - duree) <= MEME_FICHIER_S for d in catalogues):
                return None
        elif any(abs(d - duree) <= _ECART_AUTRE_PAGE_S for d in catalogues):
            return None
    return page, f"piste de l'album YouTube Music, durée ({duree} s) = ses catalogues"


def partage_a_juger(fiches) -> bool:
    """Une vidéo portée par `fiches` est-elle un partage à juger ? Il faut
    deux PAGES (les lignes sœurs n'en font qu'une), pas toutes sur le même
    disque (clip double compté au niveau de l'album, décision utilisateur
    2026-10-10). Le seul juge : le panneau et l'audit l'appellent tous deux."""
    pages = {_page(t) for t in fiches}
    albums = {cle_album(t.album) for t in fiches if t.album}
    return len(pages) >= 2 and not (all(t.album for t in fiches) and len(albums) == 1)


def _titre_sans_parentheses(track) -> str:
    return _mots(re.sub(r"\s*[\(\[][^)\]]*[\)\]]", "", track.title or ""))


def pages_homonymes(fiches) -> bool:
    """Deux des fiches portent-elles le même titre, l'un CONTENU dans l'autre
    (parenthèses ôtées) : « KING » / « KING », « 530 » / « 530 (Haikou LP) »,
    « Jeunes entrepreneurs » / « Booska Jeunes entrepreneurs » ? Une vidéo qui
    les nomme toutes ne départage rien. Un titre fait de signes seuls (« * »,
    « *** » de *Chambre 140*) n'a pas de mots : il vaut tous les autres."""
    titres = [_titre_sans_parentheses(t) for t in fiches]
    return any(
        not a or not b or contains_as_words(a, b) or contains_as_words(b, a)
        for i, a in enumerate(titres)
        for b in titres[i + 1 :]
    )


def proprietaire_et_temoin(fiches, v):
    """`(fiche, témoin)` à qui revient une vidéo que plusieurs PAGES portent,
    sinon `(None, None)`. Le motif dominant des vidéos partagées est
    l'HOMONYME : « Selfish » de Slum Village (feat. Kanye) posé aussi sur le
    « Selfish » de *DONDA 2*. Les témoins (`_temoins_du_proprietaire`) doivent
    tous désigner la MÊME page, et la vidéo nommer la fiche gardée. Rien ne
    départage (deux pages du même interprète, titre sans tête), des témoins
    en désaccord, ou toutes les fiches sur le même disque (clip double, compté
    au niveau de l'album) : None. Simulé sur toute la base le 2026-10-27
    (interprète seul : 41 des 90 vidéos partagées tranchées, aucune démentie
    par les témoins) ; les quatre autres témoins le 2026-10-29."""
    if not partage_a_juger(fiches):
        return None, None
    temoins = _temoins_du_proprietaire(fiches, v)
    if not temoins or len({page for page, _ in temoins}) != 1:
        return None, None
    gagnante = next(t for t in fiches if _page(t) == temoins[0][0])
    if not video_nomme(gagnante, v):
        return None, None
    return gagnante, " ; ".join(temoin for _, temoin in temoins)


def proprietaire_de_la_video(fiches, v):
    """La fiche à qui revient la vidéo (`proprietaire_et_temoin`), sinon None."""
    return proprietaire_et_temoin(fiches, v)[0]


def video_partagee(ctx):
    """Une vidéo portée par PLUSIEURS fiches qui n'en nomme pas au moins une
    (album entier, EP complet, film, freestyle collectif mal rattaché) : UN
    cas, avec les fiches concernées — ses vues sont comptées sur chacune.
    Quand les témoins désignent SA fiche (`proprietaire_et_temoin`), le cas porte la fiche à garder (`garder`)
    et les autres (`track_ids`) : une règle le tranche. Une vidéo qui nomme
    toutes ses fiches n'est un cas que si elles sont HOMONYMES
    (`pages_homonymes`) : rien ne dit laquelle elle est (`homonymes`) ; un
    clip double qui nomme deux titres distincts n'en est pas un.

    C'est le SEUL juge des vidéos partagées : l'audit compte ses cas
    (`revue:video_partagee`), il n'a plus sa famille (2026-10-29 : 33 erreurs
    à l'audit, 11 informations au panneau pour les mêmes vidéos)."""
    cas = []
    for video_id, fiches in _proprietaires_des_videos(ctx).items():
        if len(fiches) < 2 or not partage_a_juger(fiches):
            continue
        v = next(x for x in fiches[0].videos if x.video_id == video_id)
        if not v.title:
            continue
        # Ce que la recherche a vu est sur la ligne qu'elle a posée.
        vue = next(
            (x for t in fiches for x in t.videos or [] if x.video_id == video_id and x.recherche),
            v,
        )
        # Le clip d'une page principale que ses autres porteuses déclinent
        # (démo, freestyle, édition) lui revient, quels que soient les autres
        # témoins (décision utilisateur 2026-11-22 : jamais à la démo).
        principale = versions_de_la_page_principale(fiches, vue)
        if principale is not None and _audio_dementi(principale[0], vue):
            principale = None
        if principale is not None:
            gagnante, autres = principale
            temoin = "page principale, les autres porteuses en sont des versions"
        else:
            gagnante, temoin = proprietaire_et_temoin(fiches, vue)
            autres = [t for t in fiches if gagnante is not None and _page(t) != _page(gagnante)]
        if gagnante is not None:
            noms = ", ".join(f"« {t.title} » (#{t.id})" for t in autres)
            cas.append(
                (
                    v.title,
                    f"{temoin} : elle revient à « {gagnante.title} » "
                    f"(#{gagnante.id}), pas à {noms}",
                    {
                        "video_id": video_id,
                        "kind": video_id,
                        "track_ids": [t.id for t in autres],
                        "garder": gagnante.id,
                        "temoin": temoin,
                        "impact": v.views or 0,
                    },
                )
            )
            continue
        muettes = [t for t in fiches if not video_nomme(t, v)]
        if not muettes:
            if pages_homonymes(fiches):
                noms = ", ".join(f"« {t.title} » (#{t.id})" for t in fiches[:4])
                cas.append(
                    (
                        v.title,
                        f"vidéo portée par {len(fiches)} pages au même titre ({noms}) : "
                        "rien dans la base ne dit laquelle elle est",
                        {
                            "video_id": video_id,
                            "kind": video_id,
                            "track_ids": [t.id for t in fiches],
                            "homonymes": True,
                            "impact": v.views or 0,
                        },
                    )
                )
            continue
        noms = ", ".join(f"« {t.title} »" for t in muettes[:4])
        if len(muettes) > 4:
            noms += f" et {len(muettes) - 4} autre(s)"
        cas.append(
            (
                v.title,
                f"vidéo portée par {len(fiches)} fiches, ne nomme pas {noms}",
                {
                    "video_id": video_id,
                    "kind": video_id,
                    "track_ids": [t.id for t in muettes],
                    "impact": v.views or 0,
                },
            )
        )
    return cas


def nature_video_partagee(preuves, ctx) -> str:
    """Une vidéo que deux fiches d'un MÊME artiste portent n'est comptée chez
    aucune des deux (`_recalculer_vues_ytm`) : information. Portée par une
    seule fiche d'un artiste (l'autre ligne est d'un groupe, d'un invité), ses
    vues comptent chez lui : à trancher. Une vidéo dont le propriétaire est
    désigné est une DÉCISION, qu'une règle prend (`politiques_revue`)."""
    if preuves.get("garder"):
        return DECISION
    fiches = _proprietaires_des_videos(ctx).get(preuves.get("video_id"), [])
    artistes = [t.artist.id if t.artist else None for t in fiches]
    if fiches and all(a is not None and artistes.count(a) > 1 for a in artistes):
        return INFORMATION
    return DECISION


#: Familles de version dont la page ne garde pas le clip de sa page
#: principale (décision utilisateur 2026-11-22 : démo, freestyle, édition).
#: Ni un live, ni un instrumental, ni un remix nommé par son titre : leur
#: vidéo peut être la leur.
FAMILLES_SANS_LE_CLIP = frozenset({"demo", "alternate", "snippet"})


#: « Dinos x Adidas / NMD_V3 » : une série ou une publicité, nommée avant le
#: titre du morceau.
_PREFIXE_DE_SERIE = re.compile(r"^(?P<serie>[^/]+?)\s+/\s+(?P<titre>\S.*)$")


def _version_de(q, p, fiches) -> bool:
    """PUR. La page `q` est-elle une VERSION de la page principale `p`, au sens
    du juge des titres : l'original que Genius lui désigne (`socle_designe`) ;
    une démo, une prise alternative ou un extrait au même socle
    (« - Clean(Ish) ») ; une édition de diffusion (« (Clean) ») ou un
    freestyle au même titre de base ; ou « <série de l'artiste> / <titre> »."""
    from src.utils.title_matching import contains_as_words, normalize_name
    from src.utils.version_descriptors import (
        edition_de_diffusion,
        socle_du_titre,
    )
    from src.utils.version_heritage import famille_de_fiche, socle_designe

    if meme_titre_normalise(q.title, p.title):
        return False  # homonymes : rien ne les départage ici
    designe = socle_designe(q, fiches)
    if designe is not None:
        return _page(designe) == _page(p)
    if porte_une_version(q.title):
        return (
            meme_titre_normalise(socle_du_titre(q.title), p.title)
            and famille_de_fiche(q.title, q.relationships) in FAMILLES_SANS_LE_CLIP
        )
    if meme_titre_de_base(q.title, p.title):
        # Un sous-titre quelconque (« 530 (Haikou LP) ») peut nommer une autre
        # prise : seuls l'édition de diffusion et le freestyle comptent.
        return bool(edition_de_diffusion(q.title) or _FREESTYLE_RE.search(q.title or ""))
    m = _PREFIXE_DE_SERIE.match(q.title or "")
    if m is None or not meme_titre_normalise(m["titre"], p.title):
        return False
    serie = normalize_name(m["serie"])
    noms = [q.primary_artist_name, q.artist.name if q.artist else None]
    return any(n and contains_as_words(normalize_name(n), serie) for n in noms)


#: Part des mots d'un sous-titre que le titre de la vidéo doit porter pour le
#: NOMMER (graphies du distributeur : « 50cent » pour « 50 Cent »).
_PART_DU_SOUS_TITRE = 0.6


def _video_nomme_le_sous_titre(q, v) -> bool:
    """PUR. Le titre de la vidéo porte-t-il le SOUS-TITRE qui distingue la page
    `q` (« The Game: My Bitch (Dissin 50cent,Jay-Z,Suge Knight) » : la vidéo
    est celle de « My Bitch (Dissin’ 50 Cent, Jay-Z, Suge Knight) ») ?"""
    from src.utils.title_matching import normalize_name
    from src.utils.version_descriptors import sous_titres

    vus = set(normalize_name(v.title or "").split())
    for sous_titre in sous_titres(q.title):
        mots = [m for m in normalize_name(sous_titre).split() if len(m) >= 3]
        if mots and sum(m in vus for m in mots) / len(mots) >= _PART_DU_SOUS_TITRE:
            return True
    return False


def _audio_dementi(track, v) -> bool:
    """PUR. La décision du 2026-11-22 donne le CLIP à la page principale ; une piste
    audio, elle, a la durée du morceau. Deux catalogues de la page qui la démentent
    disent que c'est l'enregistrement de l'autre (Future « All The Time », 153 s, a
    reçu les 237 s d'« All the Time (Original) » ; L5, 2026-12-25)."""
    if v.kind != "audio" or not v.duration:
        return False
    observees = track.durations_observees or {}
    voix: dict[str, bool] = {}
    for source in (*TEMOINS_HORS_VIDEO, "discogs"):
        if duree := observees.get(source):
            loin = abs(int(duree) - int(v.duration)) > AUTRE_VERSION_S
            voix[famille(source)] = voix.get(famille(source), True) and loin
    return len(voix) >= 2 and all(voix.values())


def versions_de_la_page_principale(fiches, v):
    """PUR. `(page principale, [fiches de ses versions])` quand une vidéo que
    plusieurs PAGES portent est le clip d'une page principale que ses autres
    porteuses déclinent — démo, freestyle, édition (décision utilisateur
    2026-11-22 : Dinos « NMD_V3 » et « Dinos x Adidas / NMD_V3 », Eminem « The
    Real Slim Shady » et sa « - Clean(Ish) », Kid Cudi « Day ’N’ Nite
    (Nightmare) » et le remix « Day ‘N’ Nite » que Genius lui rattache). Le
    clip revient à la page principale, jamais à la démo. Sinon None.

    La page principale n'est pas elle-même une version : titre d'original
    (`titre_d_original`) ou original que Genius désigne pour une porteuse.
    Elle doit être UNIQUE, et la vidéo la nommer (`video_nomme`) ; une
    vidéo qui EST la version d'une porteuse (« … (Demo) » posé sur la démo)
    reste à cette porteuse."""
    from src.utils.version_heritage import socle_designe

    pages: dict = {}
    for t in fiches:
        pages.setdefault(_page(t), []).append(t)
    if len(pages) < 2:
        return None
    reps = {page: lignes[0] for page, lignes in pages.items()}
    designes = {_page(d) for t in reps.values() if (d := socle_designe(t, fiches)) is not None}
    candidates = [
        p
        for page, p in reps.items()
        if socle_designe(p, fiches) is None
        and not porte_une_version(p.title)
        and (titre_d_original(p.title) or page in designes)
    ]
    trouves = []
    for p in candidates:
        versions = [q for page, q in reps.items() if page != _page(p) and _version_de(q, p, fiches)]
        if versions:
            trouves.append((p, versions))
    if len(trouves) != 1:
        return None
    p, versions = trouves[0]
    if not video_nomme(p, v):
        return None
    if porte_une_version(v.title) and any(meme_version_publiee(q.title, v.title) for q in versions):
        return None
    if any(_video_nomme_le_sous_titre(q, v) for q in versions):
        return None
    retirees = {_page(q) for q in versions}
    return p, [t for t in fiches if _page(t) in retirees]
