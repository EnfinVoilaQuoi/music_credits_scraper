"""Quand l'étape Identité a lu l'ARTISTE en entier pour la dernière fois.

`identite --fiches` relisait le catalogue Deezer, MusicBrainz, les codes-barres et Kworb
de l'artiste à chaque rattrapage, quelques heures après la passe précédente : 145 h
depuis fin octobre, dont ~38 h évitables à 7 jours (mesure du 2026-12-25). La date vit
dans `regles_appliquees`, sous un portier que `services.regles` ne rejoue pas.
"""

from __future__ import annotations

from datetime import datetime, timedelta

#: En deçà, `identite --fiches` ne relit pas l'artiste (décision utilisateur 2026-12-25).
PASSE_ARTISTE_JOURS = 7

PORTIER = "passe:identite"


def noter_passe(dm, artiste: str) -> None:
    """Une passe d'artiste COMPLÈTE vient de finir."""
    from sqlalchemy import text

    with dm.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO regles_appliquees (artiste, portier, empreinte, applique_le) "
                "VALUES (:a, :p, 'complete', :le) ON CONFLICT (artiste, portier) DO UPDATE "
                "SET applique_le = excluded.applique_le"
            ),
            {"a": artiste, "p": PORTIER, "le": datetime.now()},
        )


def derniere_passe(dm, artiste: str) -> datetime | None:
    """La dernière passe complète si elle a moins de `PASSE_ARTISTE_JOURS`, sinon None."""
    from sqlalchemy import select

    from src.persistence.schema import regles_appliquees as r

    with dm.engine.connect() as conn:
        le = conn.execute(
            select(r.c.applique_le).where(r.c.artiste == artiste, r.c.portier == PORTIER)
        ).scalar()
    recente = le is not None and datetime.now() - le < timedelta(days=PASSE_ARTISTE_JOURS)
    return le if recente else None
