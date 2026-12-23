"""release_track_sources : clé unique qui tient sur NULL ; tracks.featured_artists retirée

Revision ID: e77_sources_uniques_et_invites
Revises: e76_index_id_spotify
Create Date: 2026-12-23

A13 (revue du 2026-12-22) : deux NULL sont distincts dans un UNIQUE SQLite, donc
`INSERT OR IGNORE` ajoutait une ligne à chaque relecture d'une source sans ID de
piste (Discogs, page Genius) : 17 groupes, 18 lignes de trop. Même piège que
`e47_credits_cle_null_sure`. La plus ancienne ligne de chaque groupe reste.

A9 : `tracks.featured_artists` n'était plus écrite (45 fiches sur 21 569 à
invités, toutes redites par leurs crédits), et plus lue depuis `88f19002`.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e77_sources_uniques_et_invites"
down_revision: str | Sequence[str] | None = "e76_index_id_spotify"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CLE = "release_track_id, source, IFNULL(external_track_id, ''), matched_by"


def upgrade() -> None:
    op.execute(
        "DELETE FROM release_track_sources WHERE id NOT IN "
        f"(SELECT MIN(id) FROM release_track_sources GROUP BY {_CLE})"
    )
    op.execute(
        f"CREATE UNIQUE INDEX ux_release_track_sources_cle ON release_track_sources ({_CLE})"
    )
    # ALTER direct (SQLite 3.35+) : pas de reconstruction de la table, ses index restent.
    op.execute("ALTER TABLE tracks DROP COLUMN featured_artists")


def downgrade() -> None:
    # Revient VIDE : les invités vivent dans `credits`.
    op.add_column("tracks", sa.Column("featured_artists", sa.Text(), nullable=True))
    op.drop_index("ux_release_track_sources_cle", table_name="release_track_sources")
