"""track_samples : samples et interpolations, un fait par source

Revision ID: e79_track_samples
Revises: e78_colonnes_mortes
Create Date: 2026-12-31

WhoSampled ajouté comme source des samples (décision utilisateur 2026-12-31), en
PAIR de Genius. Les samples/interpolations vivent désormais dans une table de
FAITS avec provenance (`track_samples`) ; `relationships` en deviendra la
matérialisation (commit suivant). La table se remplit ici des samples et
interpolations DÉJÀ posés par Genius (source `genius`, ou `manual` si la relation
était posée à la main) ; `relationships` reste INCHANGÉE à ce commit.

Les cover_of / remix_of / version_of ne sont PAS versés : ils pilotent l'héritage
de versions et restent dans `relationships`.

Définition identique à `src/persistence/schema.py`.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e79_track_samples"
down_revision: str | Sequence[str] | None = "e78_colonnes_mortes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "track_samples",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("track_id", sa.Integer(), sa.ForeignKey("tracks.id"), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("element", sa.Text(), nullable=True),
        sa.Column("sampled_track_id", sa.Integer(), nullable=True),
        sa.Column("sampled_title", sa.Text(), nullable=True),
        sa.Column("sampled_artist", sa.Text(), nullable=True),
        sa.Column("sampled_year", sa.Integer(), nullable=True),
        sa.Column("sampled_url", sa.Text(), nullable=True),
        sa.Column("minutage_morceau", sa.Text(), nullable=True),
        sa.Column("minutage_original", sa.Text(), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(), nullable=True),
        sa.Column("updated_at", sa.TIMESTAMP(), nullable=True),
        sqlite_autoincrement=True,
    )
    # Clé par source, null-safe (cf. ux_credits_cle) : expression → op.execute.
    op.execute(
        "CREATE UNIQUE INDEX ux_track_samples_cle ON track_samples "
        "(track_id, source, type, IFNULL(sampled_url, ''), IFNULL(sampled_title, ''))"
    )
    op.create_index("ix_track_samples_track_id", "track_samples", ["track_id"])
    op.create_index("ix_track_samples_sampled_track_id", "track_samples", ["sampled_track_id"])

    # Backfill : les samples/interpolations déjà posés dans relationships. INSERT
    # OR IGNORE pour la clé unique ; relationships n'est pas touchée.
    op.execute(
        "INSERT OR IGNORE INTO track_samples "
        "(track_id, type, source, sampled_title, sampled_artist, sampled_year, "
        " sampled_track_id, sampled_url, created_at, updated_at) "
        "SELECT t.id, "
        "       json_extract(r.value, '$.type'), "
        "       CASE WHEN json_extract(r.value, '$.origine') = 'manuel' "
        "            THEN 'manual' ELSE 'genius' END, "
        "       json_extract(r.value, '$.title'), "
        "       json_extract(r.value, '$.artist'), "
        "       json_extract(r.value, '$.year'), "
        "       json_extract(r.value, '$.track_id'), "
        "       json_extract(r.value, '$.url'), "
        "       CURRENT_TIMESTAMP, CURRENT_TIMESTAMP "
        "FROM tracks t, json_each("
        "       CASE WHEN json_valid(t.relationships) THEN t.relationships END) r "
        "WHERE json_extract(r.value, '$.type') IN ('samples', 'interpolates')"
    )


def downgrade() -> None:
    op.drop_index("ix_track_samples_sampled_track_id", table_name="track_samples")
    op.drop_index("ix_track_samples_track_id", table_name="track_samples")
    op.drop_index("ux_track_samples_cle", table_name="track_samples")
    op.drop_table("track_samples")
