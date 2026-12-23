"""Vidéos YouTube : partagée, d'une autre chaîne, étrangère, trop longue, morte,
trouvée par une recherche périmée ou démentie.
"""

from __future__ import annotations

import re

from src.services import revue
from src.services.panneau.durees import _durees
from src.services.panneau.modele import ECART_FICHIER_S, Arbitrage
from src.utils.sources_par_id import CATALOGUES
from src.utils.version_descriptors import titre_d_original
from src.utils.video_nommee import _FREESTYLE_RE, video_nomme
from src.utils.vote_durees import famille


def politique_recherche_perimee(cas, track, _ctx):
    """Une vidéo de la recherche que le score refuse, pour une raison que les
    données MONTRENT (`revue.RAISONS_MONTREES` : artiste étranger, autre
    remix) : le lien part, par un refus de règle. Une ressemblance de titre
    trop faible reste à l'humain (« Home Sweet Home (Episode 2) » d'A2H, la
    bonne vidéo sous une page Genius au titre générique)."""
    from src.services.revue import RAISONS_MONTREES

    preuves = cas.preuves or {}
    if cas.detecteur != "recherche_perimee" or track is None:
        return None
    if preuves.get("raison") not in RAISONS_MONTREES:
        return None
    return Arbitrage(
        "vidéo d'un autre morceau : retirer le lien",
        "retirer_video_recherche",
        cas.motif,
    )


def politique_video_partagee(cas, _track, _ctx):
    """Une vidéo que plusieurs pages portent revient à la fiche que ses
    témoins désignent (`revue.proprietaire_et_temoin`, qui a posé `garder`) :
    elle quitte les autres, par un refus de règle."""
    preuves = cas.preuves or {}
    if cas.detecteur != "video_partagee" or not preuves.get("garder"):
        return None
    return Arbitrage(
        "vidéo d'une autre page : la retirer des autres fiches",
        "retirer_video_partagee",
        preuves.get("temoin") or f"interprète principal de la vidéo : {preuves.get('principal')}",
    )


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
        meme_titre_de_base,
        meme_titre_normalise,
        porte_une_version,
        socle_du_titre,
    )
    from src.utils.version_heritage import famille_de_fiche, socle_designe

    if meme_titre_normalise(q.title, p.title):
        return False  # homonymes : rien ne les départage ici
    designe = socle_designe(q, fiches)
    if designe is not None:
        return revue._page(designe) == revue._page(p)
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
    from src.utils.version_descriptors import meme_version_publiee, porte_une_version
    from src.utils.version_heritage import socle_designe

    pages: dict = {}
    for t in fiches:
        pages.setdefault(revue._page(t), []).append(t)
    if len(pages) < 2:
        return None
    reps = {page: lignes[0] for page, lignes in pages.items()}
    designes = {
        revue._page(d) for t in reps.values() if (d := socle_designe(t, fiches)) is not None
    }
    candidates = [
        p
        for page, p in reps.items()
        if socle_designe(p, fiches) is None
        and not porte_une_version(p.title)
        and (titre_d_original(p.title) or page in designes)
    ]
    trouves = []
    for p in candidates:
        versions = [
            q for page, q in reps.items() if page != revue._page(p) and _version_de(q, p, fiches)
        ]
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
    retirees = {revue._page(q) for q in versions}
    return p, [t for t in fiches if revue._page(t) in retirees]


def politique_video_autre_chaine(cas, track, _ctx):
    """Le détecteur exige déjà les deux témoins (chaîne d'un artiste étranger,
    durée contredite par toutes celles de la fiche) : le lien part, par un
    refus de règle (« ↩ Rétablir » le rend)."""
    if cas.detecteur != "video_autre_chaine" or track is None:
        return None
    return Arbitrage(
        "vidéo d'un autre artiste : retirer le lien", "retirer_video_recherche", cas.motif
    )


#: Une vidéo qui ne nomme pas le morceau ET dure autrement que TOUTES ses durées
#: lues par identifiant de plus de tant de secondes n'est pas la sienne.
ECART_VIDEO_ETRANGERE_S = 5


def politique_video_etrangere(cas, track, _ctx):
    """Une vidéo posée par la page d'album YTM ou notre recherche, au titre qui
    ne nomme pas le morceau, jugée sur sa DURÉE et sa CHAÎNE (2026-12-22,
    17 cas) :
      · la durée de deux catalogues lus par ID (± `ECART_FICHIER_S`), sur la
        chaîne de l'interprète principal ou de l'artiste : le morceau sous un
        autre titre (« Down To Fuck » / « DTF », « Suprême NTM - Freestyle
        (Audio) » / « Hardcore sur le beat ») ;
      · à plus de `ECART_VIDEO_ETRANGERE_S` de chacune : un autre morceau ou une
        annonce (« Dunk Contest » sur « Grippy », « Balloonerism … 1.17.25 »).
    Une bande-annonce peut durer autant que la piste (« Plus fort que l'orage
    (premier album le 31 mars) », 135 s pour 133 s) : un titre qui nomme le
    disque reste à l'humain, comme l'entre-deux."""
    from src.utils.title_matching import contains_as_words, names_match_as_words, normalize_title
    from src.utils.version_descriptors import titre_de_base

    if cas.detecteur != "video_etrangere" or track is None:
        return None
    vid = (cas.preuves or {}).get("video_id")
    v = next((x for x in track.videos or [] if x.video_id == vid), None)
    if v is None or not v.duration or v.source == "manual":
        return None
    # Sans `youtube` : cette durée peut être celle de la vidéo JUGÉE, qui se
    # confirmait alors elle-même (« DCR (Dolce Camara Remix) », B10, 2026-12-22).
    lues = {s: int(d) for s, d in _durees(track).items() if s in CATALOGUES and d}
    if len({famille(s) for s in lues}) < 2:
        return None
    detail = f"vidéo {v.duration} s ; " + ", ".join(f"{s} {d} s" for s, d in sorted(lues.items()))
    if all(abs(d - int(v.duration)) > ECART_VIDEO_ETRANGERE_S for d in lues.values()):
        return Arbitrage(
            "ni le titre ni la durée du morceau : retirer le lien",
            "retirer_video_recherche",
            f"« {v.title} » ; {detail}",
        )
    accord = {famille(s) for s, d in lues.items() if abs(d - int(v.duration)) <= ECART_FICHIER_S}
    disque = normalize_title(titre_de_base(track.album) or track.album or "")
    if len(accord) < 2 or (
        (disque and contains_as_words(disque, normalize_title(v.title)))
        or re.search(r"\balbum\b", v.title or "", re.IGNORECASE)
    ):
        return None
    noms = [n for n in (track.primary_artist_name, track.artist and track.artist.name) if n]
    chaine = re.sub(r"\s+-\s+Topic$|VEVO$", "", v.channel or "", flags=re.IGNORECASE)
    if not chaine or not any(
        names_match_as_words(n, chaine) or names_match_as_words(chaine, n) for n in noms
    ):
        return None
    return Arbitrage(
        "le morceau sous un autre titre, à sa durée : ✓ Normal",
        "normal",
        f"« {v.title} » ({v.channel}) ; {detail}",
    )


def politique_video_trop_longue(cas, track, _ctx):
    """Une vidéo Genius qui ne nomme pas le morceau et dure plus de
    `revue.RATIO_VIDEO_MUETTE` fois sa durée (`retirer` posé par le
    détecteur) : concert, émission, compilation — le lien part, par un refus
    de règle. Celle qui le nomme reste à l'humain."""
    if cas.detecteur != "video_trop_longue" or track is None:
        return None
    if not (cas.preuves or {}).get("retirer"):
        return None
    return Arbitrage(
        "vidéo bien plus longue que le morceau, qui ne le nomme pas : retirer le lien",
        "retirer_video_recherche",
        cas.motif,
    )


def politique_video_morte(cas, track, _ctx):
    """Le détecteur exige la RÉPONSE de YouTube : le lien part, par un refus de
    règle, pour que la discographie ne le repose pas (« ↩ Rétablir » le rend).
    Un choix `manual` reste à l'humain."""
    if cas.detecteur != "video_morte" or track is None:
        return None
    if track.youtube_url_source == "manual":
        return None
    return Arbitrage(
        "YouTube n'a plus cette vidéo : retirer le lien", "retirer_video_recherche", cas.motif
    )


def politique_recherche_dementie(cas, track, _ctx):
    """Le détecteur exige déjà les deux témoins (titre vu non équivalent, durée
    démentie par deux catalogues d'accord) : le lien part, par un refus de
    règle (« ↩ Rétablir » le rend)."""
    if cas.detecteur != "recherche_dementie" or track is None:
        return None
    return Arbitrage(
        "vidéo d'un autre morceau (titre et durée) : retirer le lien",
        "retirer_video_recherche",
        cas.motif,
    )
