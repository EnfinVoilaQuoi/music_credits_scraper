"""La photo d'une fiche et de ses lignes sœurs, pour DÉFAIRE un geste exactement.

« Rétablir » reconstruisait ce que chaque geste avait emporté, champ par champ, et
en oubliait (B5, 2026-12-22 : BPM lus par l'ISRC, provenance d'un ID Spotify, lien
YouTube de la sœur…). Le geste se photographie avant et après ; seule la
DIFFÉRENCE est gardée au journal, et se remet à l'envers.

Une donnée arrivée ENTRE le geste et son annulation l'emporte : une colonne n'est
rendue que si elle vaut encore ce que le geste y a laissé, une ligne effacée ne
revient que si rien n'a pris sa place.
"""

from sqlalchemy import bindparam, text

from src.utils.track_soeurs import ids_soeurs

#: Tables photographiées, une table après celles dont elle dépend.
_TABLES = {
    "tracks": "id IN :ids",
    "observations": "track_id IN :ids",
    "track_spotify_ids": "track_id IN :ids",
    "track_videos": "track_id IN :ids",
    "track_editions": "track_id IN :ids",
    "release_tracks": "track_id IN :ids",
    "release_track_sources": (
        "release_track_id IN (SELECT id FROM release_tracks WHERE track_id IN :ids)"
    ),
}
#: La date de la dernière écriture n'est pas une donnée de la fiche.
_IGNOREES = frozenset({"updated_at"})
#: Ce dont une ligne effacée dépend, et qui doit encore être là pour la remettre.
_PARENTS = {"track_id": "tracks", "release_id": "releases", "release_track_id": "release_tracks"}


def avec_les_soeurs(conn, track_ids) -> list[int]:
    """Ces fiches et leurs lignes sœurs (un geste sur l'enregistrement les touche)."""
    ids = {int(t) for t in track_ids if t is not None}
    for tid in list(ids):
        gid = conn.execute(text("SELECT genius_id FROM tracks WHERE id = :t"), {"t": tid}).scalar()
        ids.update(ids_soeurs(conn, tid, gid)[0])
    return sorted(ids)


def photographier(conn, ids: list[int]) -> dict:
    """`{table: {id de ligne: ligne}}` des fiches `ids`."""
    photo = {}
    for table, ou in _TABLES.items():
        requete = text(f"SELECT * FROM {table} WHERE {ou}").bindparams(
            bindparam("ids", expanding=True)
        )
        photo[table] = {
            r["id"]: {k: v for k, v in r.items() if k not in _IGNOREES}
            for r in conn.execute(requete, {"ids": ids}).mappings()
        }
    return photo


def difference(avant: dict, apres: dict) -> dict:
    """PUR. Ce que le geste a changé : `{table: {effacees, ajoutees, changees}}`,
    `changees` en `{id, avant, apres}` limité aux colonnes qui ont bougé."""
    rendu = {}
    for table in _TABLES:
        a, b = avant.get(table, {}), apres.get(table, {})
        changees = []
        for i in a.keys() & b.keys():
            cols = [k for k in a[i] if a[i][k] != b[i].get(k)]
            if cols:
                changees.append(
                    {
                        "id": i,
                        "avant": {k: a[i][k] for k in cols},
                        "apres": {k: b[i][k] for k in cols},
                    }
                )
        parts = {
            "effacees": [a[i] for i in sorted(a.keys() - b.keys())],
            "ajoutees": [b[i] for i in sorted(b.keys() - a.keys())],
            "changees": changees,
        }
        if any(parts.values()):
            rendu[table] = {k: v for k, v in parts.items() if v}
    return rendu


def fiches_de(diff: dict) -> set[int]:
    """PUR. Les fiches que la différence touche (à recalculer)."""
    ids = {c["id"] for c in diff.get("tracks", {}).get("changees", ())}
    for table, parts in diff.items():
        if table == "tracks":
            continue
        for ligne in [*parts.get("effacees", ()), *parts.get("ajoutees", ())]:
            ids.add(ligne.get("track_id"))
        for c in parts.get("changees", ()):
            ids.update({c["avant"].get("track_id"), c["apres"].get("track_id")})
    return ids - {None}


def reposer(conn, diff: dict) -> None:
    """Remet la différence à l'envers. Lignes et colonnes bougées depuis restent."""
    for table in reversed(_TABLES):
        for ligne in diff.get(table, {}).get("ajoutees", ()):
            conn.execute(
                text(f"DELETE FROM {table} WHERE id = :id AND {_vaut(ligne)}"),
                ligne,
            )
    for table in _TABLES:
        parts = diff.get(table, {})
        for c in parts.get("changees", ()):
            for col, valeur in c["avant"].items():
                conn.execute(
                    text(
                        f'UPDATE OR IGNORE {table} SET "{col}" = :avant '
                        f'WHERE id = :id AND "{col}" IS :apres'
                    ),
                    {"avant": valeur, "apres": c["apres"][col], "id": c["id"]},
                )
        for ligne in parts.get("effacees", ()):
            if not _parents_presents(conn, ligne):
                continue
            cols = ", ".join(f'"{k}"' for k in ligne)
            vals = ", ".join(f":{k}" for k in ligne)
            conn.execute(text(f"INSERT OR IGNORE INTO {table} ({cols}) VALUES ({vals})"), ligne)


def _vaut(ligne: dict) -> str:
    return " AND ".join(f'"{k}" IS :{k}' for k in ligne if k != "id")


def _parents_presents(conn, ligne: dict) -> bool:
    return all(
        conn.execute(text(f"SELECT 1 FROM {t} WHERE id = :i"), {"i": ligne[k]}).first()
        for k, t in _PARENTS.items()
        if ligne.get(k) is not None
    )
