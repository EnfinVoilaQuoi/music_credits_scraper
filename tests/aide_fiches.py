"""Fabriques communes des tests : un artiste, une fiche, une requête, une migration.

Ces aides étaient recopiées à l'identique jusqu'à treize fois (H13 de la revue du
2026-12-22). Une variante propre à un fichier y reste ; une copie de plus d'une
aide d'ici est refusée par `tests/test_aides_sans_copie.py`.
"""

import asyncio
from pathlib import Path

from sqlalchemy import create_engine, text

from alembic import command
from src.models import Artist, Track
from src.persistence.bootstrap import make_alembic_config


def artiste_en_base(dm, nom: str) -> Artist:
    a = Artist(name=nom)
    a.id = dm.save_artist(a)
    return a


def fiche_en_base(dm, artiste, titre, **kw) -> Track:
    t = Track(title=titre, artist=artiste)
    for k, v in kw.items():
        setattr(t, k, v)
    t.id = dm.save_track(t)
    return t


def executer_sql(dm, requete, **params):
    with dm.engine.begin() as conn:
        conn.execute(text(requete), params)


def colonne(dm, tid, col):
    """La colonne `col` de la fiche `tid`, telle qu'en base."""
    with dm.engine.connect() as conn:
        return conn.execute(text(f"SELECT {col} FROM tracks WHERE id = :t"), {"t": tid}).scalar()


def enrichir(provider, track, ctx):
    return asyncio.run(provider.enrich_async(track, ctx))


def migrer(db_path: Path, revision: str, *, descendre: bool = False) -> None:
    """Amène la base à `revision` (montée, ou descente si `descendre`)."""
    engine = create_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        with engine.connect() as conn:
            config = make_alembic_config(conn)
            if descendre:
                command.downgrade(config, revision)
            else:
                command.upgrade(config, revision)
            conn.commit()
    finally:
        engine.dispose()
