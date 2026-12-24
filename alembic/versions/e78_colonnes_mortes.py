"""retrait de tracks.spotify_url, scraping_errors et release_tracks.source_track_id

Revision ID: e78_colonnes_mortes
Revises: e77_sources_uniques_et_invites
Create Date: 2026-12-24

A14 (revue du 2026-12-22, retrait accordé par l'utilisateur le 2026-12-24) :
- `tracks.spotify_url` : aucune valeur sur 53 743 fiches ; le lien se déduit de l'ID ;
- `scraping_errors` : aucune ligne, plus aucun producteur (les échecs sont dans
  `source_track_failures` et `source_usage_failures`) ;
- `release_tracks.source_track_id` : remplacée par `release_track_sources.
  external_track_id` depuis e32. Deux valeurs restaient (liens Deezer posés à la
  main, sans leur ligne de source) : versées là avant le retrait.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e78_colonnes_mortes"
down_revision: str | Sequence[str] | None = "e77_sources_uniques_et_invites"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "INSERT OR IGNORE INTO release_track_sources "
        "(release_track_id, source, external_track_id, matched_by, created_at) "
        "SELECT id, COALESCE(source, 'legacy'), CAST(source_track_id AS TEXT), "
        "COALESCE(matched_by, 'legacy'), CURRENT_TIMESTAMP "
        "FROM release_tracks WHERE source_track_id IS NOT NULL"
    )
    # ALTER direct (SQLite 3.35+) : pas de reconstruction de la table, ses index restent.
    op.execute("ALTER TABLE release_tracks DROP COLUMN source_track_id")
    op.execute("ALTER TABLE tracks DROP COLUMN spotify_url")
    op.drop_table("scraping_errors")


def downgrade() -> None:
    # Reviennent VIDES, comme elles l'étaient (les ID de piste restent dans
    # `release_track_sources`).
    op.create_table(
        "scraping_errors",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("track_id", sa.Integer(), sa.ForeignKey("tracks.id"), nullable=False),
        sa.Column("error_message", sa.Text()),
        sa.Column("error_time", sa.TIMESTAMP()),
        sqlite_autoincrement=True,
    )
    op.add_column("tracks", sa.Column("spotify_url", sa.Text(), nullable=True))
    op.add_column("release_tracks", sa.Column("source_track_id", sa.Integer(), nullable=True))
