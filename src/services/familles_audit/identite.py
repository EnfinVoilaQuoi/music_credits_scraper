"""Identité : doublons, ID partagés, même enregistrement, ISRC ou ID d'un autre."""

from __future__ import annotations

import collections
from pathlib import Path

from src.services.familles_audit.modele import ERREUR, Cas, _lib, _par_artiste
from src.services.panneau.detecteurs.doublons import _titre_sans_feat
from src.services.panneau.modele import DECISION, INFORMATION
from src.utils import meme_enregistrement as me
from src.utils.meme_enregistrement import fusion_par_isrc
from src.utils.title_matching import normalize_name
from src.utils.version_descriptors import meme_titre_normalise, titre_generique, titres_equivalents

# ── Suspicions ──────────────────────────────────────────────────────────────


def doublons_equivalents(par) -> list[Cas]:
    cas = []
    for ts in par.values():
        avec = [t for t in ts if t["genius_id"]]
        for s in (t for t in ts if not t["genius_id"]):
            if titre_generique(s["title"]):
                continue
            for g in avec:
                if titre_generique(g["title"]):
                    continue
                if titres_equivalents(_titre_sans_feat(s["title"]), _titre_sans_feat(g["title"])):
                    cas.append(
                        Cas(
                            "doublon_equivalent",
                            s["artiste"],
                            [s["id"], g["id"]],
                            f"{_lib(s)} (sans page) = {_lib(g)} g{g['genius_id']}",
                        )
                    )
    return cas


def ids_partages(par, durees: dict[int, dict] | None = None) -> list[Cas]:
    """Le même ID sur deux fiches d'un artiste qui ne sont pas lignes sœurs.

    Branche ISRC (règle du 2026-11-09, simulée : 5 cas sur 6) : deux fiches
    dont l'une JOINT au bout de son titre celui de l'autre et dont les durées
    lues par identifiant (`durees`) concordent à ± 2 s sont le MÊME
    enregistrement sous deux pages (« 93 Empire » de Kery James,
    `meme_enregistrement.fusion_par_isrc`) : une décision de fusion, que montre
    le panneau (`revue:meme_enregistrement`, 2026-11-10) — plus de cas ici.
    « Tigini (Remix) » (même ISRC, deux remix différents) reste une erreur."""
    durees = durees or {}
    cas = []
    for ts in par.values():
        for col in ("spotify_id", "deezer_id", "isrc", "apple_music_id"):
            groupes = collections.defaultdict(list)
            for t in ts:
                if t[col]:
                    groupes[t[col]].append(t)
            for valeur, g in groupes.items():
                pages = {t["genius_id"] for t in g}
                if col in ("spotify_id", "deezer_id") and None not in pages:
                    # Entre pages Genius : le panneau le juge (`revue:id_catalogue_partage`).
                    continue
                if len(g) > 1 and (len(pages) > 1 or None in pages):
                    if col == "isrc" and len(g) == 2 and fusion_par_isrc(g[0], g[1], durees):
                        # Le même enregistrement sous deux pages : la décision de
                        # fusion est au panneau (`revue:meme_enregistrement`).
                        continue
                    libelle = f"{col} {valeur} : " + " | ".join(_lib(t) for t in g)
                    cas.append(
                        Cas("id_partage", g[0]["artiste"], [t["id"] for t in g], libelle, ERREUR)
                    )
    return cas


#: Colonnes d'identité comparées entre artistes (`ids_partages_entre_artistes`).
COLONNES_D_ID_PARTAGE = ("spotify_id", "deezer_id", "isrc", "apple_music_id")


def fiches_lues_par_le_panneau(dm, noms: list[str]) -> dict[str, set[int]]:
    """`{nom: ID des fiches}` que la fenêtre « À trancher » ouvre pour chaque
    artiste — sa discographie RÉUNIE (`discographie_reunie` : groupes entiers,
    part dans ses collectifs, périodes datées). Un artiste à la fois, seuls les
    ID gardés (toute la base en objets : ~950 Mo, 2026-11-10). `a_trancher` les
    note au passage ; cette fonction ne sert que sans le panneau."""
    lues = {}
    for nom in noms:
        artiste = dm.get_artist_by_name(nom)
        if artiste is not None:
            lues[nom] = {t.id for t in dm.discographie_reunie(artiste)}
    return lues


def ids_partages_entre_artistes(pistes, lus_ensemble=()) -> list[Cas]:
    """PUR. Le même ID Spotify, Deezer, ISRC ou Apple sur des fiches
    d'artistes DIFFÉRENTS qui ne sont pas des lignes sœurs (2026-11-09) — ce que
    `ids_partages`, qui lit un artiste à la fois, ne voit pas. Base entière
    seulement. Ne recompte ni une paire d'un même artiste (`ids_partages`), ni
    un ID Spotify / Deezer entre deux PAGES que le panneau lit ENSEMBLE
    (`revue:id_catalogue_partage`) : `lus_ensemble` porte, par artiste, les ID
    des fiches de sa discographie réunie — la règle exacte du panneau, pas une
    approximation par les liens de formation (un collectif n'apporte que les
    morceaux où le membre est présent, 2026-11-10).

    Deux natures, selon ce que les fiches sont :
    - deux pages Genius différentes : l'une porte l'ID d'une autre — une ERREUR
      (`id_partage_artistes` ; « Lollipop (French Remix) » de Booba sur l'ID
      Apple du « Lollipop (Remix) » de Kanye West, 2026-11-09) ;
    - une fiche SANS page au même ID qu'une fiche d'un autre artiste : le plus
      souvent la même piste vue par la plateforme chez l'invité, une ligne sœur
      que rien n'a reliée (« Gangsta Shit » d'Isha, sans page, à l'ISRC de la
      page d'Aketo) — une DÉCISION (`soeur_non_reliee`) : relier ou fusionner.
      Sauf la piste d'un autre sur le disque de l'artiste
      (`_pistes_d_un_autre_sur_son_disque`) : juste, rien à relier.
    Deux fiches SANS page de deux artistes au même ID ne sont pas un cas : la
    piste vue chez chaque artiste crédité (18 groupes le 2026-11-09, tous des
    collaborations sans page Genius)."""
    lectures: dict[int, set[int]] = collections.defaultdict(set)
    for i, fiches in enumerate(lus_ensemble):
        for tid in fiches:
            lectures[tid].add(i)
    cas = []
    for col in COLONNES_D_ID_PARTAGE:
        groupes = collections.defaultdict(list)
        for t in pistes:
            valeur = str(t[col] or "").strip().upper()
            if valeur:
                groupes[valeur].append(t)
        for valeur, g in sorted(groupes.items()):
            if len({t["artist_id"] for t in g}) < 2:
                continue
            # L'enregistrement d'une fiche : sa page, sinon elle-même. Un artiste
            # qui porte déjà deux de ces enregistrements le montre à `ids_partages`.
            par_artiste = collections.defaultdict(set)
            for t in g:
                par_artiste[t["artist_id"]].add(t["genius_id"] or f"#{t['id']}")
            impliquees: dict[int, object] = {}
            for i, a in enumerate(g):
                for b in g[i + 1 :]:
                    if a["artist_id"] == b["artist_id"]:
                        continue
                    if a["genius_id"] and a["genius_id"] == b["genius_id"]:
                        continue  # lignes sœurs
                    if not a["genius_id"] and not b["genius_id"]:
                        # Deux fiches sans page : la même piste vue chez chaque
                        # artiste crédité, des lignes sœurs que rien ne peut relier
                        # (pas de page) — 18 cas le 2026-11-09, tous ainsi.
                        continue
                    paire = {a["genius_id"] or f"#{a['id']}", b["genius_id"] or f"#{b['id']}"}
                    if any(paire <= portes for portes in par_artiste.values()):
                        continue  # vu par `ids_partages` chez un artiste
                    if (
                        col in ("spotify_id", "deezer_id")
                        and a["genius_id"]
                        and b["genius_id"]
                        and lectures[a["id"]] & lectures[b["id"]]
                    ):
                        continue  # une même fenêtre du panneau lit les deux fiches
                    impliquees[a["id"]] = a
                    impliquees[b["id"]] = b
            if not impliquees:
                continue
            fiches = sorted(impliquees.values(), key=lambda t: t["id"])
            pages = {t["genius_id"] for t in fiches if t["genius_id"]}
            sans_page = any(not t["genius_id"] for t in fiches)
            famille, nature = (
                ("soeur_non_reliee", DECISION)
                if sans_page and len(pages) <= 1
                else ("id_partage_artistes", ERREUR)
            )
            if famille == "soeur_non_reliee" and _pistes_d_un_autre_sur_son_disque(fiches):
                nature = INFORMATION
            cas.append(
                Cas(
                    famille,
                    fiches[0]["artiste"],
                    [t["id"] for t in fiches],
                    f"{col} {valeur} : "
                    + " | ".join(
                        f"{_lib(t)} {t['artiste']}"
                        + (f" g{t['genius_id']}" if t["genius_id"] else " (sans page)")
                        for t in fiches
                    ),
                    nature,
                )
            )
    return cas


def _pistes_d_un_autre_sur_son_disque(fiches) -> bool:
    """PUR. Chaque fiche sans page du groupe est la piste d'un AUTRE interprète
    posée sur un disque de l'artiste, au titre même de la page (« Echelon Music »
    de Suikon Blaz AD chez Vald) : la page ne crédite pas l'artiste, il n'y a
    rien à relier. Mesuré le 2026-12-21 au détail Genius : 0 page sur 15 ne
    crédite l'artiste. Une fiche sans principal ou au nom de l'artiste, ou un
    autre titre, reste à décider."""
    from src.utils.participation import _est_l_artiste

    pages = [t for t in fiches if t["genius_id"]]
    return all(
        t["primary_artist_name"]
        and not _est_l_artiste(t["primary_artist_name"], (t["artiste"],))
        and any(meme_titre_normalise(t["title"], p["title"]) for p in pages)
        for t in fiches
        if not t["genius_id"]
    )


#: Les familles qui jugent déjà une PAIRE de fiches d'un artiste : une paire
#: qu'elles montrent n'est pas reprise par `meme_enregistrement`.
FAMILLES_DE_PAIRES = ("doublon_equivalent", "id_partage", "paroles_identiques")


def meme_enregistrement(
    c,
    pistes,
    durees: dict[int, dict],
    cas_existants: list[Cas] = (),
    desactivees: set[int] = frozenset(),
) -> list[Cas]:
    """Deux fiches d'un artiste aux titres que le juge ne rapproche pas, aux
    paroles Genius à ≥ 90 % et aux durées par identifiant DIFFÉRENTES : une
    version que le titre ne nomme pas, pour INFORMATION. Aux durées à ± 2 s,
    c'est le même enregistrement sous deux pages, une DÉCISION de fusion : elle
    est au panneau « À trancher » (`revue:meme_enregistrement`, 2026-11-10), qui
    retient le « non » — l'audit la compte par là, plus ici. Sans durée d'un
    côté : indécidable, pas de cas.

    Juge : `utils.meme_enregistrement` (simulé le 2026-11-09 : 12 paires, 10
    justes ; branche identifiant non branchée, `id_partage` la couvre). Une
    paire déjà jugée — par une famille de paires (`FAMILLES_DE_PAIRES`), un
    verdict du panneau posé à la main qui nomme l'autre fiche ou une correction
    humaine — ne ressort pas ; le verdict d'une règle ne la tranche pas, et deux
    parties nommées (« Keep My Spirit Alive » / « pt 2 ») ne sont pas un doublon."""
    deja = me.paires_deja_tranchees(c, pistes)
    for x in cas_existants:
        if x.famille in FAMILLES_DE_PAIRES:
            deja |= {frozenset((a, b)) for a in x.pistes for b in x.pistes if a != b}
    jugees = [t for t in pistes if t["id"] not in desactivees]
    cas = []
    for x in me.juger_paires(_par_artiste(jugees), me.Identifiants(c, jugees), durees):
        if x["communs"] or x["paire"] in deja:
            continue  # branche identifiant : `id_partage`
        if x["verdict"] == me.VERSION:
            quoi = "durées différentes : version non nommée"
        elif x["verdict"] == me.DEUX_ENREGISTREMENTS:
            quoi = "ISRC et compteurs Spotify différents : autre version"
        else:
            continue  # `me.MEME` : la décision de fusion est au panneau
        nature = INFORMATION
        a, b = x["fiches"]
        cas.append(
            Cas(
                "meme_enregistrement",
                a["artiste"],
                [a["id"], b["id"]],
                f"{_lib(a)} et {_lib(b)} : paroles à {x['paroles']:.0%}, durées par "
                f"identifiant à {x['ecart']} s — {quoi}",
                nature,
            )
        )
    return cas


def isrc_d_une_autre_fiche(c, pistes) -> list[Cas]:
    """Une ÉDITION (`track_editions`) dont l'ISRC est celui d'une AUTRE fiche
    (ni elle, ni une sœur de la même page Genius) : l'édition est la page d'un
    autre enregistrement, posée sur la mauvaise fiche — les deux pages Deezer
    de « La Gamberge (Live 2006; Version EP) » (#12092) notées sur « La
    Gamberge - Live 2006 » (#8199), 2026-10-27.

    Une édition à l'ISRC de SA fiche ne désigne pas un autre enregistrement :
    qu'une autre ligne porte aussi cet ISRC (la ligne d'un invité, sans page
    Genius, donc sans sœur reconnue) relève de `id_partage` (2026-11-27 :
    « ICE CUBE & MACK 10 » d'Aketo et sa ligne chez Akhenaton).

    La même page Deezer, au même titre, chez un AUTRE artiste est le même
    enregistrement vu de deux artistes, pas une page mal placée (« Mélomane »
    et « En fin de compte » de Swift Guad et Paco, 2026-12-21)."""
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "track_editions" not in tables:
        return []
    par_isrc = collections.defaultdict(list)
    isrc_de = {}
    for r in c.execute(
        "SELECT id, title, genius_id, isrc, artist_id, deezer_id FROM tracks "
        "WHERE isrc IS NOT NULL AND isrc != ''"
    ):
        par_isrc[r["isrc"].strip().upper()].append(r)
        isrc_de[r["id"]] = r["isrc"].strip().upper()
    artiste_de = dict(c.execute("SELECT id, artist_id FROM tracks").fetchall())
    fiches = {t["id"]: t for t in pistes}
    cas = []
    for e in c.execute(
        "SELECT track_id, label, isrc, deezer_id FROM track_editions "
        "WHERE isrc IS NOT NULL AND isrc != '' ORDER BY track_id, label"
    ):
        f = fiches.get(e["track_id"])
        if f is None or isrc_de.get(f["id"]) == e["isrc"].strip().upper():
            continue
        autres = [
            t
            for t in par_isrc.get(e["isrc"].strip().upper(), [])
            if t["id"] != f["id"]
            and not (f["genius_id"] and t["genius_id"] and f["genius_id"] == t["genius_id"])
            and not (
                e["deezer_id"]
                and str(t["deezer_id"]) == str(e["deezer_id"])
                and t["artist_id"] != artiste_de.get(f["id"])
                and meme_titre_normalise(t["title"], f["title"])
            )
        ]
        if autres:
            cas.append(
                Cas(
                    "isrc_edition_autre_fiche",
                    f["artiste"],
                    [f["id"], *(t["id"] for t in autres)],
                    f"{_lib(f)} édition « {e['label']} » (Deezer {e['deezer_id'] or '—'}) : "
                    f"ISRC {e['isrc']} de " + " | ".join(_lib(t) for t in autres),
                )
            )
    return cas


def profils_spotify_connus(c) -> dict[int, set[str]]:
    """`{artiste: profils Spotify}` connus : le sien (`artists.spotify_id`),
    ceux que lie MusicBrainz (`artist_spotify_ids`, e53) et celui de ses ALIAS
    confirmés — ce que le gate d'identité attend
    (`ArtistRepository.ids_spotify_connus`, alias résolu par son nom normalisé
    quand le lien n'a pas d'ID)."""
    connus = collections.defaultdict(set)
    par_nom = {}
    for r in c.execute("SELECT id, name, spotify_id FROM artists"):
        par_nom.setdefault(normalize_name(r["name"]), r["id"])
        if r["spotify_id"]:
            connus[r["id"]].add(r["spotify_id"])
    for r in c.execute("SELECT artist_id, spotify_id FROM artist_spotify_ids"):
        connus[r["artist_id"]].add(r["spotify_id"])
    propres = {a: set(ids) for a, ids in connus.items()}
    for r in c.execute(
        "SELECT artist_id, related_artist_id, related_name FROM artist_relations "
        "WHERE kind = 'alias' AND status = 'confirmed'"
    ):
        alias = r["related_artist_id"] or par_nom.get(normalize_name(r["related_name"]))
        connus[r["artist_id"]] |= propres.get(alias, set())
    return connus


def uris_de_l_embed(spotify_id: str, chemin: Path | None = None) -> set[str]:
    """Les URI d'artistes que l'embed de l'ID crédite, d'après ses lectures
    gardées dans le brut (`spotify_embed`, lecture seule) ; vide sans lecture."""
    from src.persistence import brut
    from src.scrapers.spotify_id_scraper_v2 import SpotifyIDScraper

    uris = set()
    url = f"https://open.spotify.com/embed/track/{spotify_id}"
    for corps in brut.corps_gardes("spotify_embed", url, chemin):
        identite = SpotifyIDScraper._identite_depuis_embed(corps.decode("utf-8", "replace"))
        uris |= {u for u in (identite or {}).get("artist_ids") or () if u}
    return uris


def juge_des_ids_spotify(c, chemin: Path | None = None):
    """`((artiste, ID Spotify) → bool, ID Spotify → bool)` : l'embed de l'ID
    crédite-t-il un profil
    CONNU de l'artiste ? Un artiste sans profil connu ne se juge pas à l'URI
    (comme le gate, `ids_artiste_attendus` vide) : l'ID suffit. Un embed jamais
    lu ne prouve rien."""
    connus = profils_spotify_connus(c)
    cache: dict[str, set[str]] = {}

    def credite_un_profil_connu(artist_id: int, spotify_id: str) -> bool:
        profils = connus.get(artist_id)
        if not profils:
            return True
        if spotify_id not in cache:
            cache[spotify_id] = uris_de_l_embed(spotify_id, chemin)
        return bool(cache[spotify_id] & profils)

    def embed_lu(spotify_id: str) -> bool:
        """L'embed de l'ID a-t-il été lu (un crédit, quel qu'il soit) ?"""
        if spotify_id not in cache:
            cache[spotify_id] = uris_de_l_embed(spotify_id, chemin)
        return bool(cache[spotify_id])

    return credite_un_profil_connu, embed_lu


def ids_spotify_principaux_desalignes(c, pistes) -> list[Cas]:
    """`tracks.spotify_id` et sa ligne de `track_spotify_ids` en désaccord :
    la colonne sans sa ligne, ou `is_primary` levé sur un autre ID (ou baissé
    sur le sien). `is_primary` MATÉRIALISE la colonne (PROJET, « Colonnes
    d'identité ») ; 88 fiches d'A2H avaient l'ID sans la ligne (2026-10-30).
    Rattrapage : `scripts/aligner_ids_spotify_principaux.py`."""
    fiches = {t["id"]: t for t in pistes}
    lignes = collections.defaultdict(dict)
    for r in c.execute("SELECT track_id, spotify_id, is_primary FROM track_spotify_ids"):
        if r["track_id"] in fiches:
            lignes[r["track_id"]][r["spotify_id"]] = bool(r["is_primary"])
    from src.utils.track_repository import ecart_spotify_principal

    cas = []
    for tid, f in fiches.items():
        motif = ecart_spotify_principal(f["spotify_id"] or None, lignes.get(tid, {}))
        if motif:
            cas.append(Cas("spotify_principal", f["artiste"], [tid], f"{_lib(f)} {motif}"))
    return cas
