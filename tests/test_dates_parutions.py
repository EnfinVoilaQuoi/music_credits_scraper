"""La date d'une parution que Genius et Deezer démentent (2026-12-22)."""

import pytest

from src.utils.dates_parutions import date_d_album, date_juste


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


@pytest.mark.parametrize(
    ("parution", "genius", "deezer", "fiches", "attendu"),
    [
        # Dosseh *Trop tôt pour mourir* : « RS-28 » sorti deux mois avant
        ("2022-07-19", "2022-09-30", "2023-11-16", ["2022-07-19", "2022-09-30"], "2022-09-30"),
        # Deezer un jour plus tôt que Genius
        ("2021-06-23", "2021-07-02", "2021-07-01", ["2021-06-23"], "2021-07-01"),
        # Le 1er janvier de Deezer est une année seule
        ("2011-12-12", "2012-12-17", "2012-01-01", ["2011-12-12"], "2012-12-17"),
        # Deezer seul, appuyé par la moitié des fiches
        (
            "2017-03-26",
            None,
            "2018-02-23",
            ["2017-03-26", "2018-01-01"] + ["2018-02-23"] * 2,
            "2018-02-23",
        ),
        # Deezer seul, sans appui : une arrivée tardive
        ("1995-12-11", None, "2009-03-31", ["1995-12-11"], None),
        # La moitié des fiches porte la date en base : le témoin date une réédition
        ("1998-01-01", "2013-09-30", None, ["1998-01-01"] * 3 + ["1997-01-01"], None),
        # La date en base n'est celle d'aucune piste
        ("2000-01-01", "2007-05-28", "2007-05-28", ["2007-05-28"], None),
        # Genius à l'année seule, ou au 1er janvier
        ("2000-05-05", "2001", None, ["2000-05-05"], None),
        ("1999-01-01", "2000-01-01", None, ["1999-01-01"], None),
        # Quelques jours : la même sortie
        ("2020-07-03", "2020-07-08", None, ["2020-07-03"], None),
        # Genius plus tôt : rien à rajeunir
        ("2020-07-03", "2019-01-08", None, ["2020-07-03"], None),
    ],
)
def test_date_d_album(parution, genius, deezer, fiches, attendu):
    assert date_d_album(parution, genius, deezer, fiches) == attendu


def test_l_audit_montre_un_album_date_de_son_single(data_manager, tmp_path):
    """La date vient du brut, sans réseau ; la date juste posée, le cas part."""
    import json
    import sqlite3
    import zlib
    from contextlib import closing

    from src.services import audit as au

    with data_manager.engine.begin() as conn:
        for sql in (
            "INSERT INTO artists (id, name) VALUES (1, 'Dosseh')",
            "INSERT INTO tracks (id, title, artist_id, release_date) VALUES "
            "(1, 'RS-28', 1, '2022-07-19'), (2, 'Mode S', 1, '2022-09-30')",
            "INSERT INTO releases (id, artist_id, title, identity_key, scope, status, release_date) "
            "VALUES (5, 1, 'Trop tôt pour mourir', 'genius:923032', 'own', 'confirmed', "
            "'2022-07-19')",
            "INSERT INTO release_identifiers (release_id, artist_id, source, external_id) "
            "VALUES (5, 1, 'genius', '923032')",
            "INSERT INTO release_tracks (release_id, track_id) VALUES (5, 1), (5, 2)",
        ):
            conn.exec_driver_sql(sql)
    chemin = tmp_path / "brut.db"
    corps = {
        "response": {"album": {"release_date_components": {"year": 2022, "month": 9, "day": 30}}}
    }
    with closing(sqlite3.connect(chemin)) as b, b:
        b.execute("CREATE TABLE brut (source, requete, corps, derniere_lecture)")
        b.execute(
            "INSERT INTO brut VALUES ('genius_api', 'https://api.genius.com/albums/923032', ?, 1)",
            (zlib.compress(json.dumps(corps).encode()),),
        )

    def cas():
        with closing(au._connexion(data_manager.db_path)) as c:
            return au.dates_d_album(c, au._pistes(c, None), chemin)

    (trouve,) = cas()
    assert trouve.artiste == "Dosseh" and "album du 2022-09-30" in trouve.libelle
    data_manager.corriger_dates_de_parutions({5: "2022-09-30"})
    assert cas() == []


def test_genius_sans_date_d_album_ne_donne_pas_celle_du_morceau():
    """Aucune source ne date un album de la sortie d'un de ses morceaux."""
    from pathlib import Path

    for fichier in ("src/api/genius_api.py", "src/services/tracklists_genius.py"):
        assert "date_de_l_album(album) or" not in Path(fichier).read_text(encoding="utf-8")
        assert "date_de_l_album(album_data) or" not in Path(fichier).read_text(encoding="utf-8")
