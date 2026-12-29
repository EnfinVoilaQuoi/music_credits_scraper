"""La date d'une parution que Genius et Deezer démentent (2026-12-22)."""

import pytest

from src.utils.dates_parutions import (
    date_confirmee,
    date_d_album,
    date_de_parution_retenue,
    date_juste,
    date_portee_par_genius,
)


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


@pytest.mark.parametrize(
    ("parution", "genius", "deezer", "fiches", "ajouts", "attendu"),
    [
        # 1995 *La suite* : 1er janvier par défaut.
        ("2012-01-01", "2012-03-05", None, ["2012-03-05"] * 7 + ["2012-01-20"], [], "2012-03-05"),
        # Alpha Wann *don dada mixtape* : la date d'un single.
        ("2020-12-14", None, "2020-12-18", ["2020-12-18"] * 16 + ["2020-12-14"], [], "2020-12-18"),
        # Le témoin à un jour des pistes : sa date à lui, c'est une date d'album.
        ("2020-01-01", None, "2020-05-07", ["2020-05-08"] * 6, [], "2020-05-07"),
        # *Bitume Caviar (vol.1)* : la réédition à la date de l'original, dite par ses ajouts.
        (
            "2023-12-01",
            None,
            "2024-12-01",
            ["2023-12-01"] * 11 + ["2024-12-01"] * 2,
            ["2024-12-01", "2024-12-01", "2022-06-24"],
            "2024-12-01",
        ),
        # Les pistes seules, ou un témoin seul (arrivée tardive), ne prouvent rien.
        ("2010-06-18", None, None, ["2010-12-06"] * 15, [], None),
        ("2013-04-10", None, "2022-09-10", ["2013-04-10"] * 9, [], None),
        ("2010-06-02", "2010-06-02", "2010-06-02", ["2010-06-21"] * 13, [], None),
        # NTM *Live* : pistes et album datés par Deezer du jour de la mise en ligne.
        ("1995-12-11", None, "2009-03-31", ["2009-03-31"] * 12, [], None),
        # Un témoin imprécis ne confirme pas ; une parution plus tardive ne vieillit pas.
        ("2012-01-01", "2012", None, ["2012-03-05"] * 8, [], None),
        ("2016-08-19", None, "2008-11-24", ["2008-11-24"] * 10, [], None),
        # Moins de la moitié des pistes ; un seul titre ajouté.
        ("2016-01-01", None, "2016-05-05", ["2016-05-05"] * 2 + ["2015-01-02"] * 3, [], None),
        ("2018-11-09", None, "2019-10-10", ["2018-11-09"] * 9, ["2019-10-10"], None),
    ],
)
def test_date_confirmee(parution, genius, deezer, fiches, ajouts, attendu):
    assert date_confirmee(parution, genius, deezer, fiches, ajouts) == attendu


def test_une_autre_source_confirme_un_ecart_de_plus_d_un_an():
    """Booba *Ouest Side* : 2005 par défaut, Deezer et les pages Genius disent 2006."""
    pistes = ["2006-02-12"] * 13
    assert date_confirmee("2005-01-01", None, "2006-02-13", pistes) is None
    assert date_confirmee("2005-01-01", None, "2006-02-12", pistes, (), pistes) == "2006-02-12"


@pytest.mark.parametrize(
    ("parution", "genius", "deezer", "jour", "titre", "attendu"),
    [
        # Drake *Take Care* : la base portait la date d'un single (Wikipedia : 15/11/2011).
        ("2011-06-28", None, None, "2011-11-15", "Take Care (Deluxe Version)", "2011-11-15"),
        # J. Cole *Cole World* : plus d'un an d'écart, les pistes ont raison.
        ("2010-04-30", None, None, "2011-09-27", "Cole World", "2011-09-27"),
        # Busta Flex : l'année de l'album Genius, sans contredire.
        ("2008-01-01", "2008", None, "2008-11-10", "Vol. 2", "2008-11-10"),
        # Demi Portion *8 titres et demi* : Genius dit 2007, les pistes 2009.
        ("2007-01-01", "2007", "2009-06-15", "2009-11-11", "8 titres et demi", None),
        # L'album Genius confirme la base au jour (Lucio Bukowski *L'Homme Alité*).
        ("2015-07-14", "2015-07-14", None, "2015-08-28", "L’Homme Alité", None),
        # Deezer la confirme aussi, la même année (Médine *Grand Médine*).
        ("2020-10-08", None, "2020-10-08", "2020-11-06", "Grand Médine", None),
        # Une réédition que Deezer date plus tard que ses pistes.
        ("1993-01-01", None, "2014-11-24", "1993-11-09", "Ombre (Réédition 2014)", None),
        # Future *EVOL* : six jours, la même sortie.
        ("2016-02-06", None, None, "2016-02-12", "EVOL", None),
        # Au mois près : pas un jour.
        ("2024-01-01", None, None, "2024-09", "Zushiboyz, volume 4", None),
    ],
)
def test_date_portee_par_genius(parution, genius, deezer, jour, titre, attendu):
    pistes = [jour] * 4
    assert date_portee_par_genius(parution, genius, deezer, pistes, pistes, titre) == attendu


def test_les_pistes_de_genius_doivent_etre_la_moitie_du_disque():
    # NTM *Live* : Deezer date seul ; et une minorité de pistes ne dit rien.
    assert date_portee_par_genius("1995-12-11", None, None, ["2009-03-31"] * 5, []) is None
    fiches = ["2011-11-15"] * 4 + ["2012-01-01"] * 5
    assert date_portee_par_genius("2011-06-28", None, None, fiches, fiches[:4]) is None


@pytest.mark.parametrize(
    ("nouvelle", "connue", "attendu"),
    [
        ("2010-01-01", "2010-06-15", "2010-06-15"),
        ("2010-06-15", "2010-01-01", "2010-06-15"),
        ("2009-01-01", "2010-06-15", "2009-01-01"),
        ("2010-03-08", "2010-06-15", "2010-03-08"),
        ("2010", "2010-06-15", "2010-06-15"),
        (None, "2010-06-15", "2010-06-15"),
    ],
)
def test_un_1er_janvier_ne_vieillit_pas_une_date_au_jour(nouvelle, connue, attendu):
    assert date_de_parution_retenue(nouvelle, connue) == attendu


def test_deezer_seul_ne_redate_pas_un_vieux_disque():
    # NTM *Come Again 2 - Le Retour* : 1996 (Wikipedia), mis en ligne en 2008.
    pistes = ["1996-07-02", *["2008-01-07"] * 3]
    assert date_d_album("1996-07-02", None, "2008-01-07", pistes) is None
    pistes = ["2017-12-15", *["2018-03-23"] * 3]
    assert date_d_album("2017-12-15", None, "2018-03-23", pistes) == "2018-03-23"
