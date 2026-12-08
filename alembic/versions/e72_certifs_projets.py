"""projet_certifications : les certifs d'ALBUM portées par le projet

Revision ID: e72_certifs_projets
Revises: e71_credits_graphies
Create Date: 2026-12-08

Les certifs d'album étaient recopiées fiche par fiche (`tracks.album_certifications`),
cherchées sous `track.album`, le champ Genius : démos et inédits rangés sous
l'album en héritaient, un single rangé sous l'album rendait son projet
« certifié » (étude du 2026-12-07 : 1 280 projets certifiés, 458 à bon droit).
La certif vit désormais sur le PROJET (`utils/certifs_projets`) ; la colonne des
fiches en devient la copie, posée par le même écrivain. La table naît vide : elle
se remplit à l'étape certifs de chaque artiste, ou d'un coup par
`scripts/poser_certifs_projets.py`.
Définition identique à `src/persistence/schema.py`.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e72_certifs_projets"
down_revision: str | Sequence[str] | None = "e71_credits_graphies"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "projet_certifications",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("projet_id", sa.Integer(), sa.ForeignKey("projets.id"), nullable=False),
        sa.Column("artist_id", sa.Integer(), sa.ForeignKey("artists.id"), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("artist_name", sa.Text(), nullable=True),
        sa.Column("certification", sa.Text(), nullable=False),
        sa.Column("certification_date", sa.Text(), nullable=False),
        sa.Column("country", sa.Text(), nullable=True),
        sa.Column("hote", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("preuve", sa.Text(), nullable=True),
        sa.Column("entree", sa.Text(), nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(), nullable=True),
        sa.UniqueConstraint(
            "projet_id", "body", "title", "certification", "certification_date", "hote"
        ),
    )
    op.create_index("ix_projet_certifications_artist", "projet_certifications", ["artist_id"])


def downgrade() -> None:
    op.drop_index("ix_projet_certifications_artist", table_name="projet_certifications")
    op.drop_table("projet_certifications")
