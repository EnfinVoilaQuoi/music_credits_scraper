"""Toute colonne de LIEN (clé étrangère) a un index PLEIN qui commence par elle.

Piège SQLite de PROJET.md, mécanisé le 2026-12-08 : `tracks.artist_id` n'avait
que deux index PARTIELS (`WHERE genius_id IS [NOT] NULL`), que SQLite n'emploie
pas pour une recherche sans leur condition — toute lecture « les fiches de X »
parcourait les 50 820 fiches, et une jointure `tracks JOIN artists` les relisait
pour chaque artiste (82 s contre 0,5 s, migration e73).

Un index partiel, une contrainte UNIQUE ou une clé primaire ne compte que s'il
s'applique à toute la table (pas de `WHERE`). La liste des exceptions est
FERMÉE, avec sa raison : une nouvelle clé étrangère sans index fait rougir ce
test, et l'y ajouter est une décision.
"""

from sqlalchemy import PrimaryKeyConstraint, UniqueConstraint

from src.persistence.schema import metadata

EXCEPTIONS = {
    ("artist_relations", "related_artist_id"): "lue par artist_id ; quelques centaines de lignes",
    ("monthly_listeners_history", "artist_id"): "historique, lu par lot, jamais par fiche",
    ("revue_corrections", "artist_id"): "journal des gestes du panneau, lu par lot",
    ("source_usage_daily", "artist_id"): "observabilité, lue par jour (index `day`)",
    ("scraping_errors", "track_id"): "journal d'erreurs, lu par lot",
    ("source_track_failures", "artist_id"): "lue par (source, track_id), sa clé",
    ("source_usage_failures", "artist_id"): "observabilité, lue par lot",
    ("source_usage_failures", "track_id"): "observabilité, lue par lot",
    ("release_identifiers", "release_id"): "lue par (source, identifiant) ; à indexer si un "
    "chemin chaud la lit par parution",
}


def _sans_index_plein() -> set[tuple[str, str]]:
    manque = set()
    for table in metadata.sorted_tables:
        tetes = {
            list(i.columns)[0].name
            for i in table.indexes
            if list(i.columns) and i.dialect_options["sqlite"].get("where") is None
        }
        tetes |= {
            list(c.columns)[0].name
            for c in table.constraints
            if isinstance(c, UniqueConstraint | PrimaryKeyConstraint) and list(c.columns)
        }
        manque |= {
            (table.name, c.name) for c in table.columns if c.foreign_keys and c.name not in tetes
        }
    return manque


def test_toute_colonne_de_lien_a_un_index_plein():
    hors_liste = _sans_index_plein() - set(EXCEPTIONS)
    assert not hors_liste, (
        "Clé étrangère sans index plein en tête (un index partiel ne sert pas une "
        f"recherche sans sa condition) — ajouter l'index, ou justifier l'exception : {hors_liste}"
    )


def test_les_exceptions_ne_gardent_pas_de_mort():
    """Une colonne indexée depuis sort des exceptions (cliquet)."""
    mortes = set(EXCEPTIONS) - _sans_index_plein()
    assert not mortes, f"Indexée désormais, retirer des EXCEPTIONS : {mortes}"


def test_un_index_partiel_ne_compte_pas():
    """`tracks.artist_id` (e73) : retiré, l'index plein manquerait — les deux
    index partiels qui commencent par `artist_id` ne le remplacent pas."""
    tracks = metadata.tables["tracks"]
    pleins = [
        i
        for i in tracks.indexes
        if [c.name for c in i.columns][:1] == ["artist_id"]
        and i.dialect_options["sqlite"].get("where") is None
    ]
    partiels = [
        i
        for i in tracks.indexes
        if [c.name for c in i.columns][:1] == ["artist_id"]
        and i.dialect_options["sqlite"].get("where") is not None
    ]
    assert [i.name for i in pleins] == ["ix_tracks_artist_id"]
    assert len(partiels) == 2
