"""La date d'une parution que Genius et Deezer démentent (2026-12-22)."""

import pytest

from src.utils.dates_parutions import date_juste


@pytest.mark.parametrize(
    ("parution", "genius", "deezer", "fiches", "attendu"),
    [
        # Flynt *J'éclaire ma ville*
        ("2005-01-01", "2007-05-28", "2007-05-28", "2007-05-28", "2007-05-28"),
        # Diam's *Sang froid* : Deezer sert la réédition
        ("2005-03-29", "2006-04-03", "2010-11-22", "2006-04-01", "2006-04-03"),
        # Youssoupha : le 1er janvier de Deezer est une année seule
        ("2011-12-12", "2012-12-17", "2012-01-01", "2012-01-01", "2012-12-17"),
        # Outkast *Idlewild* : quatre mois entre les deux témoins
        ("2005-12-13", "2006-04-22", "2006-08-22", "2006-06-06", None),
        # Akhenaton *Galaxie* : une fiche quinze ans plus tôt
        ("1993-01-01", "2009", "2009-07-10", "1994-01-01", None),
        # NTM *Live* : un seul témoin
        ("1995-12-11", None, "2009-03-31", "2009-03-31", None),
        # Genius confirme la date en base
        ("2007-01-01", "2007", "2009-06-15", "2009-06-15", None),
    ],
)
def test_date_juste(parution, genius, deezer, fiches, attendu):
    assert date_juste(parution, genius, deezer, fiches) == attendu
