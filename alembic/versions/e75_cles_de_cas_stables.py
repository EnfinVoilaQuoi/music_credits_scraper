"""Clés des cas sans fiche : l'empreinte au lieu de toute la réponse de la source

Revision ID: e75_cles_de_cas_stables
Revises: e74_credits_genius_artist_id
Create Date: 2026-12-22

`revue.cas_de_run` mettait dans la clé d'un cas SANS fiche tout le JSON de ses
preuves (contributeurs, genres, label…) alors qu'elles portent une `empreinte`
stable (« apparition:85508146 »). Deezer change une majuscule, et la décision
« ne pas créer » ne concorde plus. Les clés deviennent `artiste|<empreinte>`,
comme `cas_de_run` les écrit désormais.

Deux décisions qui se rejoignent n'en font qu'une : celle de l'humain (note sans
« regle: »), puis la plus récente. Le journal (`revue_corrections`) ne perd rien :
les preuves quittent sa clé pour `annulation`, où « rouvrir » les relit.
"""

import json
from collections import defaultdict
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e75_cles_de_cas_stables"
down_revision: str | Sequence[str] | None = "e74_credits_genius_artist_id"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def preuves_de(cle: str) -> dict | None:
    """Les preuves d'une ancienne clé `artiste|<titre>|<JSON>`, si elles portent
    une empreinte."""
    debut = cle.find("|{")
    if not cle.startswith("artiste|") or debut < 0:
        return None
    try:
        preuves = json.loads(cle[debut + 1 :])
    except ValueError:
        return None
    if not isinstance(preuves, dict) or "empreinte" not in preuves:
        return None
    return preuves


def cle_stable(cle: str) -> str | None:
    """La clé `artiste|<empreinte>` d'une ancienne clé, None pour toute autre."""
    preuves = preuves_de(cle)
    return None if preuves is None else f"artiste|{preuves['empreinte']}"


def _ranger_les_preuves(conn) -> None:
    """Les preuves du journal passent de la clé à `annulation`."""
    for i, cle, annulation in conn.execute(
        sa.text("SELECT id, cle, annulation FROM revue_corrections WHERE cle LIKE 'artiste|%'")
    ).all():
        preuves = preuves_de(cle)
        if preuves is None:
            continue
        try:
            garde = json.loads(annulation or "{}")
        except ValueError:
            continue
        conn.execute(
            sa.text("UPDATE revue_corrections SET annulation = :a WHERE id = :i"),
            {"a": json.dumps({**garde, "preuves": preuves}, ensure_ascii=False), "i": i},
        )


def _convertir(conn, table: str, ordre: str, unique: bool) -> None:
    """`ordre` : la ligne à garder d'abord, quand plusieurs se rejoignent."""
    groupes: dict[tuple, list[int]] = defaultdict(list)
    for i, artiste, detecteur, cle in conn.execute(
        sa.text(
            f"SELECT id, artist_id, detecteur, cle FROM {table} "
            f"WHERE cle LIKE 'artiste|%' ORDER BY {ordre}"
        )
    ).all():
        # Une clé déjà stable compte aussi : la contrainte d'unicité la voit.
        groupes[artiste, detecteur, cle_stable(cle) or cle].append(i)
    for (_, _, cle), ids in groupes.items():
        for i in ids[1:] if unique else ():
            conn.execute(sa.text(f"DELETE FROM {table} WHERE id = :i"), {"i": i})
        for i in ids[:1] if unique else ids:
            conn.execute(sa.text(f"UPDATE {table} SET cle = :c WHERE id = :i"), {"c": cle, "i": i})


def upgrade() -> None:
    conn = op.get_bind()
    _convertir(
        conn,
        "revue_verdicts",
        "COALESCE(note, '') LIKE 'regle:%', decided_at DESC, id DESC",
        unique=True,
    )
    _convertir(conn, "revue_signalements", "seen_at DESC, id DESC", unique=True)
    _ranger_les_preuves(conn)
    _convertir(conn, "revue_corrections", "id", unique=False)


def downgrade() -> None:
    """Rien : l'ancienne clé ne se refait pas, et l'ancien code lit celle-ci."""
