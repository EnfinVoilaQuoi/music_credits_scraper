"""Index de lien : tracks.artist_id, release_tracks.track_id, releases.projet_id, projets.artist_id

Revision ID: e73_index_de_lien
Revises: e72_certifs_projets
Create Date: 2026-12-08

`tracks` n'avait que des index PARTIELS en tête `artist_id` (avec ou sans page
Genius) : une recherche par le seul artiste parcourait toute la table, et une
jointure `tracks JOIN artists` la relisait pour chaque artiste (82 s contre
0,5 s mesurées sur la base du 2026-12-08). Définition identique à
`src/persistence/schema.py`.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "e73_index_de_lien"
down_revision: str | Sequence[str] | None = "e72_certifs_projets"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEX = (
    ("ix_tracks_artist_id", "tracks", "artist_id"),
    ("ix_release_tracks_track_id", "release_tracks", "track_id"),
    ("ix_releases_projet_id", "releases", "projet_id"),
    ("ix_projets_artist_id", "projets", "artist_id"),
)


def upgrade() -> None:
    for nom, table, colonne in INDEX:
        op.create_index(nom, table, [colonne])


def downgrade() -> None:
    for nom, table, _ in INDEX:
        op.drop_index(nom, table_name=table)
