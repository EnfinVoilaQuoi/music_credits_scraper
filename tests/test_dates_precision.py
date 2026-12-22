"""La PRÉCISION d'une date de sortie (lot 3, 2026-09-22).

Genius est en tête de l'ordre des sources et fabrique `datetime(année, 1, 1)`
dès que `release_date_components` n'a que l'année — **719 dates en base tombent
au 1ᵉʳ janvier**. Le suivre aveuglément fait perdre la vraie date de Deezer.

Le choix qui décide de tout : la précision est la FORME de la valeur
(`"2018"` / `"2018-05"` / `"2018-05-14"`), déclarée par le PRODUCTEUR ; la
colonne `tracks.release_date`, elle, reste toujours une date complète.
"""

from datetime import datetime

import pytest

from src.enrichment.observation import Observation
from src.enrichment.reconcile import (
    MANUAL_SOURCE,
    resoudre_date_de_sortie,
)
from src.utils import dates


class TestPrecision:
    @pytest.mark.parametrize(
        ("valeur", "attendu"),
        [
            ("2018", dates.ANNEE),
            ("2018-05", dates.MOIS),
            ("2018-05-14", dates.JOUR),
            ("2018-05-14T00:00:00Z", dates.JOUR),
            (datetime(2018, 5, 14), dates.JOUR),
            (None, None),
            ("pas une date", None),
            (12345, None),
        ],
    )
    def test_la_forme_porte_la_precision(self, valeur, attendu):
        assert dates.precision(valeur) is attendu or dates.precision(valeur) == attendu

    def test_un_datetime_vaut_TOUJOURS_le_jour(self):
        """Il ne porte pas sa précision : c'est au producteur de la déclarer.
        C'est pourquoi les 719 `YYYY-01-01` déjà en base ne sont pas
        retronqués — rien ne les distingue d'un vrai 1ᵉʳ janvier."""
        assert dates.precision(datetime(2018, 1, 1)) == dates.JOUR


class TestFormes:
    @pytest.mark.parametrize(
        ("valeur", "attendu"),
        [
            (datetime(2018, 5, 14), "2018-05-14"),
            ("2018-05-14 00:00:00", "2018-05-14"),
            ("2018-05", "2018-05"),
            ("2018", "2018"),
        ],
    )
    def test_forme_canonique_d_une_observation(self, valeur, attendu):
        assert dates.normaliser_observation(valeur) == attendu

    @pytest.mark.parametrize(
        ("valeur", "attendu"),
        [("2018", "2018-01-01"), ("2018-05", "2018-05-01"), ("2018-05-14", "2018-05-14")],
    )
    def test_la_COLONNE_reste_une_date_complete(self, valeur, attendu):
        """Contrat avec la GUI, le tri, `albums_grouping`, `artist_loader`
        (`[:4]`) et la Timeline du dépôt privé."""
        complete = dates.completer(valeur)
        assert complete == attendu and len(complete) == 10


class TestMemeJour:
    def test_tolere_les_formats_et_les_precisions(self):
        assert dates.meme_jour("2018-05-14", datetime(2018, 5, 14))
        assert dates.meme_jour("2018-05-14 00:00:00", "2018-05-14")
        assert dates.meme_jour("2018", "2018-01-01")

    def test_deux_jours_differents(self):
        assert not dates.meme_jour("2018-05-14", "2018-05-15")
        assert not dates.meme_jour(None, "2018-05-14")


class TestLaPlusAncienne:
    def test_entre_deux_editions_la_premiere_gagne(self):
        """« Loto » : single le 02/05/2018, album J.O.$ le 14/09. La colonne du
        MORCEAU porte la date de l'enregistrement."""
        assert dates.la_plus_ancienne("2018-09-14", "2018-05-02") == "2018-05-02"

    @pytest.mark.parametrize(
        ("a", "b"), [("2018", "2018-05-14"), ("2018-05-14", "2018"), ("2018-05", "2018-05-14")]
    )
    def test_une_date_MOINS_PRECISE_n_est_pas_une_date_ANTERIEURE(self, a, b):
        """« 2018-05-14 » RAFFINE « 2018 », il ne lui succède pas. Comparer les
        formes complétées ferait gagner le 1ᵉʳ janvier et perdrait le jour."""
        assert dates.la_plus_ancienne(a, b) == "2018-05-14"

    def test_des_periodes_DISJOINTES_se_departagent_par_l_anteriorite(self):
        assert dates.la_plus_ancienne("2017", "2018-05") == "2017"

    def test_une_absence_ne_gagne_jamais(self):
        assert dates.la_plus_ancienne(None, "2019-02-01") == "2019-02-01"
        assert dates.la_plus_ancienne("2019-02-01", None) == "2019-02-01"
        assert dates.la_plus_ancienne(None, None) is None


class TestResolveur:
    def test_la_PRECISION_passe_devant_l_ordre_des_sources(self):
        """Le cas qui motive le lot : Genius est premier, mais son 1ᵉʳ janvier
        est fabriqué."""
        verdict = resoudre_date_de_sortie(
            [
                Observation("release_date", "2018", "genius"),
                Observation("release_date", "2018-05-02", "deezer"),
            ]
        )
        assert verdict.value == "2018-05-02" and verdict.source == "deezer"

    @pytest.mark.parametrize(
        ("genius", "deezer", "attendu"),
        [
            ("1996", "2017-03-10", "1996"),  # « 16 rimes » : une ressortie
            ("2002-09", "2002-11-04", "2002-09"),
            ("2002-09", "2002-09-24", "2002-09-24"),
        ],
    )
    def test_une_source_plus_precise_ne_fait_que_PRECISER(self, genius, deezer, attendu):
        verdict = resoudre_date_de_sortie(
            [
                Observation("release_date", deezer, "deezer"),
                Observation("release_date", genius, "genius"),
            ]
        )
        assert verdict.value == attendu

    def test_a_precision_EGALE_l_ordre_tranche(self):
        verdict = resoudre_date_de_sortie(
            [
                Observation("release_date", "2018-05-02", "deezer"),
                Observation("release_date", "2018-05-14", "genius"),
            ]
        )
        assert verdict.source == "genius"

    def test_manual_court_circuite_meme_moins_precis(self):
        verdict = resoudre_date_de_sortie(
            [
                Observation("release_date", "2018-05-02", "deezer"),
                Observation("release_date", "2017", MANUAL_SOURCE),
            ]
        )
        assert verdict.value == "2017" and verdict.source == MANUAL_SOURCE

    def test_legacy_ne_sert_que_SEUL(self):
        seul = resoudre_date_de_sortie([Observation("release_date", "2018-01-01", "legacy")])
        assert seul.value == "2018-01-01" and seul.source == "legacy"
        avec = resoudre_date_de_sortie(
            [
                Observation("release_date", "2018-01-01", "legacy"),
                Observation("release_date", "2018", "genius"),
            ]
        )
        assert avec.source == "genius"

    def test_aucune_observation_lisible(self):
        assert resoudre_date_de_sortie([]) is None
        assert resoudre_date_de_sortie([Observation("release_date", None, "genius")]) is None

    def test_une_source_hors_de_l_ordre_ne_fait_pas_perdre_la_donnee(self):
        verdict = resoudre_date_de_sortie([Observation("release_date", "2018-05-14", "inconnue")])
        assert verdict.value == "2018-05-14"


class TestAnneeAbsurde:
    """2026-11-09 : Genius sert tel quel « 0011-04-24 » (KAVKAZ DRILL),
    « 0001-01-10 » (Libre Maintenant) — saisies de contributeurs, lues dans le
    brut. Une année avant 1000 est irrecevable dans le VERDICT."""

    @pytest.mark.parametrize(
        ("valeur", "attendu"),
        [
            ("0011-04-24", False),
            ("0001", False),
            ("0020-02", False),
            ("0999-12-31 00:00:00", False),
            (datetime(13, 1, 29), False),
            ("1000", True),
            ("1792-12-05", True),
            ("2031-01-01", True),
            (None, True),
            ("pas une date", True),
        ],
    )
    def test_recevable(self, valeur, attendu):
        assert dates.recevable(valeur) is attendu

    def test_la_colonne_suit_la_meilleure_autre_observation(self):
        verdict = resoudre_date_de_sortie(
            [
                Observation("release_date", "0011-04-24", "genius"),
                Observation("release_date", "2021-04-24", "deezer"),
            ]
        )
        assert verdict.value == "2021-04-24" and verdict.source == "deezer"

    def test_seule_elle_ne_donne_rien_meme_avec_legacy(self):
        assert (
            resoudre_date_de_sortie(
                [
                    Observation("release_date", "0011-04-24", "genius"),
                    Observation("release_date", "0011-04-24 00:00:00", "legacy"),
                ]
            )
            is None
        )

    def test_les_dates_anciennes_justes_et_futures_restent(self):
        for valeur in ("1792-12-05", "1965", "2031-03-01"):
            verdict = resoudre_date_de_sortie([Observation("release_date", valeur, "genius")])
            assert verdict.value == valeur

    def test_manual_reste_souverain(self):
        verdict = resoudre_date_de_sortie([Observation("release_date", "0500", MANUAL_SOURCE)])
        assert verdict.source == MANUAL_SOURCE


def test_les_DEUX_chemins_d_arbitrage_partagent_la_MEME_fonction():
    """`reconcile()` (enrichissement) et `_arbitrer_discographie` (écriture en
    base) doivent rendre le même verdict : en brancher un seul ferait dépendre
    la date du flux qui a écrit. Gel par IDENTITÉ de fonction, comme
    `test_cert_referentiels_uniques`."""
    import inspect

    from src.enrichment import reconcile as module_reconcile
    from src.utils import track_repository

    source = inspect.getsource(track_repository.TrackRepository._arbitrer_discographie)
    assert "resoudre_date_de_sortie" in source, (
        "`_arbitrer_discographie` doit appeler la stratégie de date, pas "
        "`resolve_by_priority` (dont le repli départage par la fiabilité BPM)."
    )
    assert callable(module_reconcile.resoudre_date_de_sortie)


class TestGeniusDeclareSaPrecision:
    @pytest.mark.parametrize(
        ("composants", "attendu"),
        [
            ({"year": 2018, "month": 5, "day": 14}, "2018-05-14"),
            ({"year": 2018, "month": 5}, "2018-05"),
            ({"year": 2018}, "2018"),
            ({}, None),
            ({"year": None}, None),
            ({"year": "mauvais"}, None),
        ],
    )
    def test_la_precision_reellement_connue(self, composants, attendu):
        from src.api.genius_api import GeniusAPI

        assert GeniusAPI.precision_de_la_date({"release_date_components": composants}) == attendu

    def test_sans_composants(self):
        from src.api.genius_api import GeniusAPI

        assert GeniusAPI.precision_de_la_date({}) is None

    @pytest.mark.parametrize(
        ("detail", "attendu"),
        [
            # Réponses RÉELLES de `GET /songs/{id}` (2026-10-10) : pas de
            # composants, la date partielle ne vit que dans l'affichage.
            (
                {"release_date": "2026-05-29", "release_date_for_display": "May 29, 2026"},
                "2026-05-29",
            ),
            ({"release_date": None, "release_date_for_display": "February 2006"}, "2006-02"),
            ({"release_date": None, "release_date_for_display": "2011"}, "2011"),
            ({"release_date": None, "release_date_for_display": None}, None),
            ({"release_date": None, "release_date_for_display": "Spring 2011"}, None),
        ],
    )
    def test_reponse_de_detail(self, detail, attendu):
        """Le détail n'a pas `release_date_components` : sans ce repli,
        `chimeres_genius.reposer_page` ne déclarait AUCUNE date."""
        from src.api.genius_api import GeniusAPI

        assert (
            GeniusAPI.precision_de_la_date({"release_date_components": None, **detail}) == attendu
        )

    @pytest.mark.parametrize(
        ("album", "attendu"),
        [
            # Objet `album` d'un morceau (`GET /songs/7520925`, brut du 2026-11-08).
            (
                {"name": "C.P.C.D.M.C, Vol. 2", "release_date_for_display": "December 24, 2021"},
                "2021-12-24",
            ),
            ({"name": "X", "release_date_for_display": "2011"}, "2011"),
            ({"name": "X", "release_date_for_display": "February 2006"}, "2006-02"),
            ({"name": "X"}, None),
            (None, None),
        ],
    )
    def test_date_de_l_album(self, album, attendu):
        """Swift Guad (2026-11-26) : la parution prenait la date du MORCEAU lu."""
        from src.api.genius_api import GeniusAPI

        assert GeniusAPI.date_de_l_album(album) == attendu


class TestPositionDansLaPeriode:
    """Appartenance à un groupe (2026-09-24) : n'exclure que ce qui est PROUVÉ
    hors période ; ce que la précision ne tranche pas est une CHARNIÈRE."""

    @pytest.mark.parametrize(
        ("sortie", "debut", "fin", "attendu"),
        [
            # Sans borne, ou sans date de sortie : rien ne prouve l'exclusion.
            ("2010-05-01", None, None, dates.DEDANS),
            (None, "1994", "2003", dates.DEDANS),
            ("pas une date", "1994", "2003", dates.DEDANS),
            # Franchement dedans / dehors.
            ("1998-04-01", "1994", "2003", dates.DEDANS),
            ("2005-06-01", "1994", "2003", dates.DEHORS),
            ("1990", "1994", "2003", dates.DEHORS),
            # L'année de la borne, à la précision de l'année : indécidable.
            ("2003-06-12", "1994", "2003", dates.CHARNIERE),
            ("1994", "1994", "2003", dates.CHARNIERE),
            # Un « 2003 » stocké au 1ᵉʳ janvier n'est PAS avant le 27 mars.
            ("2003", None, "2003-03-27", dates.CHARNIERE),
            # Au jour près des deux côtés : la comparaison exacte tranche.
            ("2003-02-01", None, "2003-03-27", dates.DEDANS),
            ("2003-03-27", None, "2003-03-27", dates.DEDANS),
            ("2003-04-01", None, "2003-03-27", dates.DEHORS),
            # Mois contre mois.
            ("2003-03", None, "2003-03", dates.CHARNIERE),
            ("2003-04", None, "2003-03", dates.DEHORS),
            # Borne ouverte (WZRD 2010– : aucune fin).
            ("2024-01-01", "2010", None, dates.DEDANS),
            (datetime(2009, 5, 1), "2010", None, dates.DEHORS),
        ],
    )
    def test_verdict(self, sortie, debut, fin, attendu):
        assert dates.position_dans_la_periode(sortie, debut, fin) == attendu


class TestDateRefusee:
    """2026-11-14 : « Suicide (dont wanna die anymore) » (2k Mike, Kanye
    producteur) daté de 1861 par Genius. Le refus `date` écarte la valeur du
    verdict de la colonne, chez les sœurs aussi ; chaque relecture de la page
    la reposerait en observation sans la rendre à la colonne."""

    def test_refus_ecarte_la_date_et_se_retablit(self, data_manager):
        from sqlalchemy import text

        from src.models import Artist, Track
        from src.utils import corrections_fiches as cf

        lignes = []
        for nom in ("Kanye West", "2k Mike"):
            artiste = Artist(name=nom)
            artiste.id = data_manager.save_artist(artiste)
            t = Track(title="Suicide", artist=artiste)
            t.genius_id = 9911
            data_manager.save_track(t)
            lignes.append(t)
        kanye, mike = lignes
        data_manager.record_discography_observations(
            kanye.id, [Observation("release_date", "1861-01-01", "genius")]
        )

        def colonnes():
            with data_manager.engine.connect() as conn:
                return [
                    conn.execute(
                        text("SELECT release_date FROM tracks WHERE id = :t"), {"t": t.id}
                    ).scalar()
                    for t in lignes
                ]

        assert all(c and str(c).startswith("1861") for c in colonnes())
        assert cf.memoriser_date_refusee(kanye, "1861-01-01")
        data_manager.rematerialiser([kanye.id, mike.id], appliquer=True)
        assert colonnes() == [None, None]

        assert cf.oublier_date_refusee(kanye, "1861-01-01")
        data_manager.rematerialiser([kanye.id, mike.id], appliquer=True)
        assert all(c and str(c).startswith("1861") for c in colonnes())
