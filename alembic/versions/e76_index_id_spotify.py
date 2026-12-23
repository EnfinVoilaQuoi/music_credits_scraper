"""Index : tracks.spotify_id, track_spotify_ids.spotify_id, release_identifiers.release_id

Revision ID: e76_index_id_spotify
Revises: e75_cles_de_cas_stables
Create Date: 2026-12-23

« Qui porte cet ID Spotify ? » (`lignes_du_spotify_id`, posée pour chaque ID
vérifié) parcourait `tracks` puis `track_spotify_ids` : 182 ms par ID contre
0,04 ms avec l'index, sur la base du 2026-12-23. Les identifiants d'une parution,
lus par parution (`apple_parutions`, `spotify_parutions`) : 2,7 ms contre
0,01 ms. Définition identique à `src/persistence/schema.py`.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "e76_index_id_spotify"
down_revision: str | Sequence[str] | None = "e75_cles_de_cas_stables"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEX = (
    ("ix_tracks_spotify_id", "tracks", "spotify_id"),
    ("ix_track_spotify_ids_spotify_id", "track_spotify_ids", "spotify_id"),
    ("ix_release_identifiers_release_id", "release_identifiers", "release_id"),
)


def upgrade() -> None:
    for nom, table, colonne in INDEX:
        op.create_index(nom, table, [colonne])


def downgrade() -> None:
    for nom, table, _ in INDEX:
        op.drop_index(nom, table_name=table)
