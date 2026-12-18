"""credits.genius_artist_id : l'ID Genius de la personne créditée

Revision ID: e74_credits_genius_artist_id
Revises: e73_index_de_lien
Create Date: 2026-12-18

Un crédit n'était gardé que par son NOM, et `credit_normalize.display_name`
retire le suffixe régional de Genius : deux homonymes se confondaient (« Lucci’
(FRA) », producteur, 1839505, et « Lucci (LTF) », rappeur, 316221 ; « Paco »,
rappeur 14191, et l'ingénieur de mixage 3261778). Mesuré le 2026-12-18 au brut :
229 noms de personnes créditées portent au moins deux ID Genius. NULL = inconnu
(source sans ID Genius, ou crédit écrit avant e74 et pas encore rattrapé par
`scripts/poser_ids_genius_credits.py`). Pas une clé étrangère (l'ID n'est pas
celui d'une ligne `artists`) ; lue par l'audit en balayage : pas d'index.
Définition identique à `src/persistence/schema.py`.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e74_credits_genius_artist_id"
down_revision: str | Sequence[str] | None = "e73_index_de_lien"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("credits", sa.Column("genius_artist_id", sa.Integer(), nullable=True))


def downgrade() -> None:
    # Pas de `batch_alter_table` : voir e70.
    op.execute("ALTER TABLE credits DROP COLUMN genius_artist_id")
