"""Invariants de persistance : leur cible est ZÉRO."""

from __future__ import annotations

import collections

from src.services.familles_audit.modele import Cas, _lib
from src.services.panneau.modele import RUN
from src.utils.track_soeurs import SQL_RELATIONS_PENDANTES

# ── Invariants de persistance (cible : zéro) ──────────────────────────────────


def colonnes_verdict(dm, pistes) -> list[Cas]:
    """Colonne dérivée ≠ ce que ses observations donnent : le passage à blanc
    de `rematerialiser` (le point UNIQUE de ce calcul) rend ce qui changerait."""
    ids = {t["id"]: t for t in pistes}
    cas = []
    for tid, diff in dm.rematerialiser(list(ids)).items():
        t = ids[tid]
        for col, (avant, apres) in diff.items():
            cas.append(
                Cas("colonne_verdict", t["artiste"], [tid], f"{_lib(t)} {col} {avant} → {apres}")
            )
    return cas


def _volatile(colonne: str) -> bool:
    """Ce qui diverge par NATURE entre deux lignes d'un même enregistrement :
    l'instant d'une lecture, un compteur relevé à des dates différentes, la
    pochette de l'album de CHAQUE artiste."""
    return (
        colonne.endswith(("_at", "_updated", "_views"))
        or colonne == "cover_path"
        or "checked" in colonne
    )


#: Verdicts DÉRIVÉS des observations de l'enregistrement : hors de
#: `COLONNES_PARTAGEES` (ils voyagent par leurs observations), ils doivent
#: pourtant être les mêmes sur chaque ligne — « Outro », 167 s chez Josman et
#: 421 s chez Népal, ne se voyait pas (2026-10-29). Pas `ytm_streams` : total
#: propre à chaque ligne.
VERDICTS_D_ENREGISTREMENT = ("duration", "release_date", "isrc", "spotify_streams")


#: Colonnes où « vide chez l'une, plein chez l'autre » est AUSSI une divergence :
#: un verdict calculé sur les mêmes observations ne peut pas être vide d'un côté
#: seulement (« G.O.O.D. Friday » : 296 s chez Kid Cudi, rien chez Kanye,
#: 2026-11-06). Les autres colonnes partagées se comblent à la synchronisation.
VERDICTS_PLEIN_CONTRE_VIDE = (*VERDICTS_D_ENREGISTREMENT, "lyrics_synced")


#: Les identifiants de catalogue se COMBLENT entre sœurs : une sœur vide à côté
#: d'une sœur renseignée est une synchronisation manquée (2026-12-08 : 9 familles
#: sans ID Spotify d'un côté, invisibles à l'invariant).
IDENTITES_PLEIN_CONTRE_VIDE = ("spotify_id", "deezer_id", "discogs_id", "apple_music_id")


def soeurs_divergentes(c, pistes) -> list[Cas]:
    """Deux lignes sœurs (même `genius_id`, ou mêmes identifiants sans page ;
    artistes différents) aux valeurs
    différentes d'une colonne d'ENREGISTREMENT. La synchronisation ne fait que
    combler (jamais remplacer) : une fois divergées, elles le restent — le
    symptôme que le chantier A doit faire tomber à zéro. Pour un verdict dérivé,
    le vide compte comme une valeur (`VERDICTS_PLEIN_CONTRE_VIDE`)."""
    from src.utils.track_soeurs import (
        COLONNES_PARTAGEES,
        COLONNES_SANS_PAGE,
        SQL_MEME_ENREGISTREMENT_SANS_PAGE,
    )

    colonnes = [
        col for col in (*COLONNES_PARTAGEES, *VERDICTS_D_ENREGISTREMENT) if not _volatile(col)
    ]
    gids = {t["genius_id"] for t in pistes if t["genius_id"]}
    sans_page = {t["id"] for t in pistes if not t["genius_id"]}
    lire = (
        "SELECT t.id, t.title, t.genius_id, t.isrc AS isrc_, a.name AS artiste, "
        + ", ".join(f"t.{col}" for col in colonnes)
        + " FROM tracks t JOIN artists a ON a.id = t.artist_id WHERE "
    )
    familles = collections.defaultdict(list)
    for r in c.execute(
        lire + "t.genius_id IN (SELECT genius_id FROM tracks WHERE genius_id IS NOT NULL "
        "GROUP BY genius_id HAVING COUNT(DISTINCT artist_id) > 1)"
    ):
        if r["genius_id"] in gids:
            familles[r["genius_id"]].append(r)
    # Sans page, l'enregistrement se reconnaît à ses identifiants (2026-12-26).
    for r in c.execute(
        lire + "t.id IN (SELECT a.id FROM tracks a JOIN tracks b ON b.isrc = a.isrc "
        f"WHERE {SQL_MEME_ENREGISTREMENT_SANS_PAGE})"
    ):
        familles[r["isrc_"]].append(r)
    familles = {
        cle: lignes
        for cle, lignes in familles.items()
        if cle in gids or any(r["id"] in sans_page for r in lignes)
    }
    editions = _editions_par_ligne(c, [r["id"] for lignes in familles.values() for r in lignes])
    cas = []
    propres = {c for c in COLONNES_PARTAGEES if c not in COLONNES_SANS_PAGE} | {"lyrics_synced"}
    for lignes in familles.values():
        sans_page_ = not lignes[0]["genius_id"]
        for col in colonnes:
            if sans_page_ and col in propres:
                continue  # propre à chaque ligne
            valeurs = {str(r[col]) for r in lignes if r[col] not in (None, "")}
            if col in (*VERDICTS_PLEIN_CONTRE_VIDE, *IDENTITES_PLEIN_CONTRE_VIDE) and any(
                r[col] in (None, "") for r in lignes
            ):
                valeurs.add("vide")
            if len(valeurs) > 1:
                t = lignes[0]
                cas.append(
                    Cas(
                        "soeurs_divergentes",
                        t["artiste"],
                        [r["id"] for r in lignes],
                        f"{_lib(t)} {col} : {len(valeurs)} valeurs sur {len(lignes)} lignes",
                    )
                )
        # Les ÉDITIONS décrivent l'enregistrement (`unir_editions`, 2026-10-29) :
        # même jeu chez chaque sœur, libellés et identifiants compris.
        jeux = {editions.get(r["id"], frozenset()) for r in lignes}
        if len(jeux) > 1 and not sans_page_:
            t = lignes[0]
            cas.append(
                Cas(
                    "soeurs_divergentes",
                    t["artiste"],
                    [r["id"] for r in lignes],
                    f"{_lib(t)} éditions : {len(jeux)} jeux sur {len(lignes)} lignes",
                )
            )
    return cas


def _editions_par_ligne(c, ids) -> dict[int, frozenset]:
    """`{track_id: jeu de ses éditions}` (libellé + colonnes renseignées)."""
    from src.utils.track_soeurs import COLONNES_D_EDITION

    if (
        not ids
        or not c.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'track_editions'"
        ).fetchone()
    ):
        return {}
    voulus = set(ids)
    jeux: dict[int, set] = collections.defaultdict(set)
    for r in c.execute(
        "SELECT track_id, label, " + ", ".join(COLONNES_D_EDITION) + " FROM track_editions"
    ):
        if r[0] in voulus:
            jeux[r[0]].add(tuple(str(v) if v not in (None, "") else None for v in tuple(r)[1:]))
    return {tid: frozenset(jeu) for tid, jeu in jeux.items()}


#: Les colonnes qui DÉSIGNENT une ligne d'une autre table, et cette table.
#: Toute table de la base qui en porte une est vérifiée (2026-11-09 : la liste
#: fermée d'avant oubliait `revue_signalements`, `kworb_decisions` et tout
#: `artist_id` / `release_id`). Vérifié table par table le 2026-11-09 : chaque
#: `artist_id` désigne `artists.id` (pour `releases`, l'artiste dont on lit le
#: catalogue, qui existe toujours). Les `external_track_id` sont des
#: ID de SOURCE, pas des clés de la base.
CIBLES_DES_LIENS = {
    "track_id": "tracks",
    "artist_id": "artists",
    "release_id": "releases",
    "variant_track_id": "tracks",
    "related_artist_id": "artists",
    "release_track_id": "release_tracks",
    "projet_id": "projets",
    "edition_reference_id": "releases",
}


#: Lignes qui ne désignent légitimement plus rien : `(table, colonne)` → clause
#: SQL qui les écarte, ou None pour toute la colonne. Aucune cascade en base
#: (`PRAGMA foreign_keys` est éteint) : chaque exclusion dit pourquoi la ligne
#: survit.
EXCLUSIONS_D_ORPHELINS: dict[tuple[str, str], str | None] = {
    # Le journal d'une page `annotee` supprimée, écrit APRÈS la suppression ;
    # « Rétablir » n'y relit que `annulation` (page Genius et titre,
    # `revue_auto`), jamais `track_id` (8 lignes le 2026-11-06, 9 le 2026-11-09).
    ("revue_corrections", "track_id"): (
        "AND COALESCE(x.annulation, '') NOT LIKE '%page_supprimee%'"
    ),
    # L'historique de santé des sources survit à l'artiste : `delete_artist` ne
    # le purge pas (usage par jour, fenêtre des 50 derniers échecs par source).
    # Son `track_id`, lui, est remis à NULL à la suppression : il reste vérifié.
    ("source_usage_daily", "artist_id"): None,
    ("source_usage_failures", "artist_id"): None,
}


def colonnes_liees(c) -> list[tuple[str, str, str]]:
    """`(table, colonne, table visée)` pour chaque colonne de lien de la base
    (`CIBLES_DES_LIENS`), exclusions entières retirées — dérivé de la base
    elle-même, pour qu'une table neuve soit vérifiée sans qu'on y pense."""
    liees = []
    for (table,) in c.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
        "ORDER BY name"
    ):
        for col in c.execute(f"PRAGMA table_info({table})"):  # noqa: S608 — nom lu de la base
            nom = col[1]
            cible = CIBLES_DES_LIENS.get(nom)
            if cible is None:
                continue
            if (table, nom) in EXCLUSIONS_D_ORPHELINS and not EXCLUSIONS_D_ORPHELINS[table, nom]:
                continue
            liees.append((table, nom, cible))
    return liees


def orphelins(c) -> list[Cas]:
    """Lignes liées à une fiche, un artiste ou une parution disparus — une
    suppression ou une fusion qui a oublié une table (aucune cascade en base)."""
    cas = []
    for table, col, cible in colonnes_liees(c):
        n = c.execute(
            f"SELECT COUNT(*) FROM {table} x "  # noqa: S608 — noms lus de la base
            f"WHERE x.{col} IS NOT NULL "
            f"AND NOT EXISTS (SELECT 1 FROM {cible} t WHERE t.id = x.{col}) "
            + (EXCLUSIONS_D_ORPHELINS.get((table, col)) or "")
        ).fetchone()[0]
        if n:
            quoi = {
                "tracks": "fiche",
                "artists": "artiste",
                "releases": "parution",
                "release_tracks": "piste de parution",
                "projets": "projet",
            }[cible]
            libelle = f"{table} : {n} ligne(s) sans {quoi}"
            if col != "track_id":
                libelle = f"{table}.{col} : {n} ligne(s) sans {quoi}"
            cas.append(Cas("orphelin", "—", [], libelle))
    cas += _credits_album_orphelins(c)
    if pendantes := c.execute(SQL_RELATIONS_PENDANTES).fetchall():
        fiches = sorted({ligne[0] for ligne in pendantes})
        libelle = f"relations : {len(pendantes)} ligne(s) sans fiche"
        cas.append(Cas("orphelin", "—", fiches, libelle))
    return cas


def _credits_album_orphelins(c) -> list[Cas]:
    """Crédits d'album Genius (e66) dont plus aucune parution ne porte l'ID
    d'album : leur clé est un ID de SOURCE, que `colonnes_liees` ne voit pas.
    `delete_artist` les purge (`_purger_credits_album_sans_parution`)."""
    cas = []
    for table in ("genius_album_credits", "genius_album_lectures"):
        existe = c.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()
        if not existe:
            continue
        n = c.execute(
            # IN non corrélé : l'ensemble des ID Genius n'est lu qu'une fois.
            f"SELECT COUNT(*) FROM {table} WHERE genius_album_id NOT IN ("  # noqa: S608 — liste fermée
            "SELECT CAST(external_id AS INTEGER) FROM release_identifiers "
            "WHERE source = 'genius')"
        ).fetchone()[0]
        if n:
            cas.append(Cas("orphelin", "—", [], f"{table} : {n} ligne(s) sans parution"))
    return cas


def refus_vivants(c, pistes) -> list[Cas]:
    """Une valeur REFUSÉE à la main (table `refus`, e48) encore portée : ID
    Spotify, Deezer, Apple ou disque Discogs, vidéo, LRC, page SongBPM — sur la fiche désignée ou, pour ce que les
    sœurs partagent, sur toute ligne de la même page Genius. Un écrivain de
    retrait qui oublie une ligne, ou un producteur qui ne relit pas le refus,
    se voit ici (CORRECTIFS : « valeur refusée encore vivante chez une sœur »)."""
    from src.utils.corrections_fiches import (
        CHAMP_PAGE_GETSONGBPM,
        CHAMP_PAGE_SONGBPM,
        champs_songbpm_refuses,
        cle_parution,
        designe,
        empreinte_lrc,
        mesure_de_cle,
    )

    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "refus" not in tables:
        return []
    par_genius = collections.defaultdict(list)
    par_artiste = collections.defaultdict(list)
    for t in pistes:
        if t["genius_id"]:
            par_genius[int(t["genius_id"])].append(t)
        par_artiste[t["artiste"]].append(t)
    spotify = collections.defaultdict(set)
    for r in c.execute("SELECT track_id, spotify_id FROM track_spotify_ids"):
        spotify[r["track_id"]].add(r["spotify_id"])
    videos = collections.defaultdict(set)
    for r in c.execute("SELECT track_id, video_id FROM track_videos"):
        videos[r["track_id"]].add(r["video_id"])
    pages_songbpm = collections.defaultdict(set)
    for r in c.execute(
        "SELECT track_id, value FROM observations WHERE field = ? AND source = 'songbpm'",
        (CHAMP_PAGE_SONGBPM,),
    ):
        pages_songbpm[r["track_id"]].add(r["value"])
    mesures_songbpm = collections.defaultdict(dict)
    for r in c.execute(
        "SELECT track_id, field, value FROM observations WHERE source = 'songbpm' "
        "AND field IN ('bpm', 'key', 'mode', 'duration')"
    ):
        mesures_songbpm[r["track_id"]][r["field"]] = r["value"]
    pages_getsongbpm = collections.defaultdict(set)
    for r in c.execute(
        "SELECT track_id, value FROM observations WHERE field = ? AND source = 'getsongbpm'",
        (CHAMP_PAGE_GETSONGBPM,),
    ):
        pages_getsongbpm[r["track_id"]].add(str(r["value"]))
    disques = collections.defaultdict(set)
    if c.execute("SELECT 1 FROM refus WHERE nature = 'parution' LIMIT 1").fetchone():
        for r in c.execute(
            "SELECT rt.track_id, r.title FROM release_tracks rt "
            "JOIN releases r ON r.id = rt.release_id"
        ):
            disques[r["track_id"]].add(cle_parution(r["title"]))

    def porte(t, nature, valeur) -> bool:
        if nature == "id_spotify":
            return t["spotify_id"] == valeur or valeur in spotify[t["id"]]
        if nature == "id_deezer":
            return str(t["deezer_id"] or "") == valeur
        if nature == "id_apple":
            return str(t["apple_music_id"] or "") == valeur
        if nature == "id_discogs":
            return str(t["discogs_id"] or "") == valeur
        if nature == "isrc":
            return str(t["isrc"] or "").upper() == valeur.upper()
        if nature == "video":
            return valeur in videos[t["id"]]
        if nature == "lrc":
            return bool(t["lyrics_synced"]) and empreinte_lrc(t["lyrics_synced"]) == valeur
        if nature == "paroles":
            return bool(t["lyrics"]) and empreinte_lrc(t["lyrics"]) == valeur
        if nature == "page_songbpm":
            return valeur in pages_songbpm[t["id"]]
        if nature == "page_getsongbpm":
            return valeur in pages_getsongbpm[t["id"]]
        if nature == "mesure_songbpm":
            return bool(champs_songbpm_refuses([mesure_de_cle(valeur)], mesures_songbpm[t["id"]]))
        if nature == "parution":
            return valeur in disques[t["id"]]
        if nature == "constat_instrumental":
            return t["instrumental"] == 1
        if nature == "date":
            return str(t["release_date"] or "")[: len(valeur)] == valeur
        return False

    cas = []
    for r in c.execute(
        "SELECT genius_id, artiste, titre, album, nature, valeur FROM refus "
        "WHERE nature IN ('id_spotify', 'id_deezer', 'id_apple', 'id_discogs','isrc', 'video', 'lrc', 'paroles', "
        "'page_songbpm', "
        "'page_getsongbpm', 'mesure_songbpm', 'parution', 'constat_instrumental', 'date')"
    ):
        if r["genius_id"] is not None:
            visees = par_genius.get(int(r["genius_id"]), [])
        else:
            visees = [
                t
                for t in par_artiste.get(r["artiste"], [])
                if designe(
                    {"titre": r["titre"], "album": r["album"]},
                    genius_id=t["genius_id"],
                    titre=t["title"],
                    album=t["album"],
                )
            ]
        for t in visees:
            if porte(t, r["nature"], r["valeur"]):
                cas.append(
                    Cas(
                        "refus_vivant",
                        t["artiste"],
                        [t["id"]],
                        f"{_lib(t)} porte encore {r['nature']} {r['valeur'][:24]} refusé",
                    )
                )
    return cas


# ── Ce qu'aucune autre famille ne voit (hors critère) ─────────────────────────

#: Colonnes dérivées dont le champ d'observation porte le même nom.
COLONNES_A_PROVENANCE = ("duration", "release_date", "isrc", "lyrics_synced")


#: Un de ces identifiants soutient une colonne sans observation.
IDS_DE_CATALOGUE = ("spotify_id", "deezer_id", "apple_music_id", "discogs_id")


def colonnes_sans_provenance(c, pistes) -> list[Cas]:
    """Une colonne dérivée remplie sans AUCUNE observation : `_rearbitrer_*` ne
    touche pas ces colonnes, `colonne_verdict` ne peut donc pas les voir, et
    aucun juge ne peut les démentir. Nature `RUN`, pas invariant : ces valeurs
    datent d'avant leurs observations, et une relecture forcée ou le rattrapage
    (`scripts/rattraper_colonnes_sans_provenance.py`) les règle ; à zéro, la
    famille pourra devenir un invariant."""
    observees = collections.defaultdict(set)
    for r in c.execute(
        "SELECT DISTINCT track_id, field FROM observations WHERE field IN "
        f"({','.join('?' * len(COLONNES_A_PROVENANCE))})",
        COLONNES_A_PROVENANCE,
    ):
        observees[r["field"]].add(r["track_id"])
    cas = []
    for t in pistes:
        for col in COLONNES_A_PROVENANCE:
            if t[col] in (None, "") or t["id"] in observees[col]:
                continue
            soutien = "un ID de catalogue" if any(t[i] for i in IDS_DE_CATALOGUE) else "aucun ID"
            cas.append(
                Cas(
                    "colonne_sans_provenance",
                    t["artiste"],
                    [t["id"]],
                    f"{_lib(t)} {col} sans observation ({soutien})",
                    RUN,
                )
            )
    return cas


def ecarts_de_schema(db_path) -> list[Cas]:
    from src.persistence.bootstrap import ecarts_au_schema

    return [Cas("schema", "—", [], e) for e in ecarts_au_schema(str(db_path))]
