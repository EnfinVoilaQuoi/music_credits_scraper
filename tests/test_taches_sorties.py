"""Les runs ciblés des nouveaux morceaux à leur sortie (décisions utilisateur 2026-12-20)."""

from datetime import datetime
from types import SimpleNamespace

import pytest

from src import cli
from src.enrichment.observation import Observation
from src.models import Artist, Track
from src.services import sorties as service
from src.services.discographie import BilanDisco
from src.services.runtime import Bilan, Hooks
from src.taches import lien_run, sorties
from src.taches.gardes import run_non_cible
from src.taches.modele import Etat
from src.taches.ordonnanceur import choisir
from src.taches.stockage import Stockage

MAINTENANT = datetime(2026, 12, 22, 14, 0)


@pytest.fixture
def stockage(tmp_path):
    return Stockage(tmp_path / "taches.db")


def _file(stockage):
    return [(t.args, t.pas_avant) for t in stockage.lister([Etat.EN_ATTENTE])]


class TestPlan:
    @pytest.mark.parametrize(
        "date,fin",
        [
            ("2027-01-15", datetime(2027, 1, 15)),
            ("2027-02", datetime(2027, 2, 28)),
            ("2027", datetime(2027, 12, 31)),
            (None, None),
        ],
    )
    def test_une_date_partielle_attend_la_fin_de_sa_periode(self, date, fin):
        assert sorties.fin_de_periode(date) == fin

    def test_les_deux_passages(self):
        plan = sorties.planifier(
            {1: "2026-12-25", 2: "2026-12-21", 3: "2019-05-03", 4: None}, MAINTENANT
        )
        assert plan.maintenant == [2, 3]  # sortis : tout de suite
        assert dict(plan.plus_tard) == {
            (datetime(2026, 12, 26), 1): [1],  # à venir : le lendemain
            (datetime(2026, 12, 25), 2): [2],  # sorti hier : le second, quatre jours après
        }
        assert plan.a_dater == [4]

    def test_apres_un_cycle_seul_ce_qui_reste_a_venir(self):
        plan = sorties.planifier(
            {1: "2026-12-25", 2: "2026-12-21", 3: "2019-05-03"}, MAINTENANT, deja_traites=True
        )
        assert plan.maintenant == []
        assert set(plan.plus_tard) == {(datetime(2026, 12, 26), 1), (datetime(2026, 12, 25), 2)}

    def test_le_second_passage_est_le_dernier(self):
        plan = sorties.planifier({1: "2026-12-18"}, MAINTENANT, passage=2)
        assert plan.maintenant == [1] and not plan.plus_tard

    def test_une_sortie_repoussee_se_replanifie(self):
        plan = sorties.planifier({1: "2027-01-10"}, MAINTENANT, passage=2)
        assert plan.maintenant == [] and list(plan.plus_tard) == [(datetime(2027, 1, 14), 2)]


class TestFile:
    def test_les_etapes_ciblees_sont_acceptees_et_lisibles_par_la_cli(self, stockage):
        plan = sorties.planifier({7: "2019", 5: "2019"}, MAINTENANT)
        sorties.mettre_en_file(stockage, "A2H", plan, lambda _: None)
        assert [a for a, _ in _file(stockage)] == [
            ("identite", "A2H", "--fiches", "5,7", "--sans-delais"),
            ("credits", "A2H", "--fiches", "5,7", "--sans-delais"),
            ("enrich", "A2H", "--fiches", "5,7", "--sans-delais"),
            ("streams", "A2H", "--fiches", "5,7"),
        ]
        for args, _ in _file(stockage):
            assert not run_non_cible(args)
            assert cli.build_parser().parse_args(list(args)).fiches == "5,7"

    def test_une_seule_tache_par_artiste_jour_et_passage(self, stockage):
        for fiches in ({1: "2026-12-25"}, {2: "2026-12-25", 3: "2026-12-30"}):
            plan = sorties.planifier(fiches, MAINTENANT)
            sorties.mettre_en_file(stockage, "A2H", plan, lambda _: None)
        assert _file(stockage) == [
            (("sorties", "A2H", "--fiches", "1,2", "--passage", "1"), datetime(2026, 12, 26)),
            (("sorties", "A2H", "--fiches", "3", "--passage", "1"), datetime(2026, 12, 31)),
        ]
        a = cli.build_parser().parse_args(list(_file(stockage)[0][0]))
        assert (a.commande, a.nom, a.fiches, a.passage) == ("sorties", "A2H", "1,2", 1)
        # Retenue jusqu'à son jour, puis elle part seule.
        assert choisir(stockage.lister(), MAINTENANT).lancer == ()
        assert len(choisir(stockage.lister(), datetime(2026, 12, 26, 0, 1)).lancer) == 1


# ── côté base ────────────────────────────────────────────────────────────────


def _artiste(*tracks):
    a = Artist(name="A2H")
    a.id = 1
    for t in tracks:
        t.artist = t.artist or a
    a.tracks = list(tracks)
    return a


def _t(tid, date=None, **k):
    t = Track(title=f"T{tid}", genius_id=1000 + tid, release_date=date, **k)
    t.id = tid
    return t


def _runtime(observations, genius=None, desactives=()):
    from src.api.genius_api import GeniusAPI

    lues = []

    def song(gid):
        lues.append(gid)
        return {"song": genius[gid]} if genius and gid in genius else None

    api = SimpleNamespace(
        genius=SimpleNamespace(song=song), precision_de_la_date=GeniusAPI.precision_de_la_date
    )
    dm = SimpleNamespace(
        get_observations=lambda tid: [Observation("release_date", *o) for o in observations[tid]]
    )
    disabled = SimpleNamespace(load_disabled_tracks=lambda nom: set(desactives))
    return SimpleNamespace(genius_api=api, data_manager=dm, disabled=disabled), lues


def test_seules_les_fiches_neuves_de_l_artiste():
    groupe = Artist(name="Groupe")
    groupe.id = 2
    d_un_groupe = _t(9)
    d_un_groupe.artist = groupe
    a = _artiste(
        _t(1), _t(2), _t(3), _t(4), _t(5, unreleased=True), _t(6), d_un_groupe
    )  # fmt: skip
    assert [t.id for t in service.fiches_creees(a, {1, 2, 3}, desactives={6})] == [4]


def test_un_artiste_tout_juste_ajoute_n_a_que_son_cycle():
    a = _artiste(*(_t(i) for i in range(1, 10)))
    assert service.fiches_creees(a, {1, 2}) == []
    assert service.fiches_creees(a, ()) == []


def test_la_date_est_relue_sur_genius_au_moment_de_partir():
    runtime, lues = _runtime(
        {1: [("2026-12-25", "genius")], 2: [("2026", "genius"), ("2026-12-19", "deezer")]},
        genius={1001: {"release_date": "2027-01-15"}},
    )
    tracks = [_t(1), _t(2)]
    assert service.dates_de_sortie(runtime, tracks) == {1: "2026-12-25", 2: "2026-12-19"}
    assert lues == []
    # Repoussée ; et sans réponse de Genius, la base garde la main.
    dates = service.dates_de_sortie(runtime, tracks, relire=True)
    assert dates == {1: "2027-01-15", 2: "2026-12-19"} and lues == [1001, 1002]


@pytest.fixture
def lien(monkeypatch, stockage):
    monkeypatch.setattr(
        lien_run, "depuis_l_environnement", lambda *a: SimpleNamespace(stockage=stockage)
    )


def _disco(avant):
    return BilanDisco(ids_avant=frozenset(avant))


def test_une_discographie_met_en_file_le_run_de_ses_nouveaux(stockage, lien, capsys):
    runtime, _ = _runtime({3: [("2019-01-01", "genius")], 4: []})
    a = _artiste(_t(1), _t(2), _t(3), _t(4))
    cli._planifier_les_sorties(runtime, a, {"disco": _disco({1, 2})}, Hooks())
    assert [x[0] for x, _ in _file(stockage)] == list(sorties.ETAPES)
    assert "À dater (aucun run planifié) : T4" in capsys.readouterr().out


def test_ni_apres_un_cycle_ni_apres_un_arret(stockage, lien):
    runtime, _ = _runtime({3: [("2019-01-01", "genius")]})
    a = _artiste(_t(1), _t(2), _t(3))
    cycle = {"disco": _disco({1, 2}), **{e: Bilan() for e in sorties.ETAPES}}
    cli._planifier_les_sorties(runtime, a, cycle, Hooks())
    cli._planifier_les_sorties(
        runtime, a, {"disco": _disco({1, 2})}, Hooks(should_stop=lambda: True)
    )
    cli._planifier_les_sorties(runtime, a, {"streams": Bilan()}, Hooks())
    assert _file(stockage) == []


def test_hors_du_gestionnaire_rien_ne_se_met_en_file(monkeypatch):
    monkeypatch.setattr(lien_run, "depuis_l_environnement", lambda *a: None)
    cli._planifier_les_sorties(None, _artiste(_t(1)), {"disco": _disco(())}, Hooks())


def test_la_tache_planifiee_replanifie_ou_lance(stockage, lien, monkeypatch):
    runtime, _ = _runtime(
        {1: [("2019-01-01", "genius")], 2: [("2019-01-01", "genius")], 3: []},
        genius={1002: {"release_date": "2090-01-15"}},
    )
    monkeypatch.setattr(cli, "_charger", lambda *a, **k: _artiste(_t(1), _t(2)))
    args = cli.build_parser().parse_args(["sorties", "A2H", "--fiches", "1,2,99"])
    assert cli._executer_sorties(args, runtime, Hooks()) == cli.COMPLET
    file = _file(stockage)
    assert {a[3] for a, quand in file if quand is None} == {"1"}
    assert [(a, q) for a, q in file if q] == [
        (("sorties", "A2H", "--fiches", "2", "--passage", "1"), datetime(2090, 1, 16))
    ]


def test_rattrapage_des_fiches_nees_avant_la_regle(data_manager, stockage, capsys):
    a = Artist(name="A2H", genius_id=1)
    a.id = data_manager.save_artist(a)
    ids = {}
    for titre, date in (
        ("Sorti", "2019-01-01"),
        ("Annoncé", "2090-01-15"),
        ("Écarté", "2090-01-15"),
        ("Prévu", "2090-02-01"),
    ):
        t = Track(title=titre, artist=a, release_date=datetime.fromisoformat(date))
        t.observations.append(Observation("release_date", date, "genius"))
        data_manager.save_track(t)
        ids[titre] = t.id
    runtime = SimpleNamespace(
        data_manager=data_manager,
        disabled=SimpleNamespace(load_disabled_tracks=lambda nom: {ids["Écarté"]}),
    )
    assert cli._rattraper_les_sorties(runtime, stockage, appliquer=False) == cli.COMPLET
    sortie = capsys.readouterr().out
    assert "16/01/2090  A2H — Annoncé" in sortie and "2 fiche(s) à planifier" in sortie
    assert _file(stockage) == []
    cli._rattraper_les_sorties(runtime, stockage, appliquer=True)
    attendu = [
        (("sorties", "A2H", "--fiches", str(ids[t]), "--passage", "1"), jour)
        for t, jour in (("Annoncé", datetime(2090, 1, 16)), ("Prévu", datetime(2090, 2, 2)))
    ]
    assert _file(stockage) == attendu
    cli._rattraper_les_sorties(runtime, stockage, appliquer=True)  # rejoué : rien de plus
    assert _file(stockage) == attendu
    assert "0 fiche(s)" in capsys.readouterr().out


def test_sorties_sans_artiste_ni_rattrapage_se_refuse(stockage, lien):
    a = cli.build_parser().parse_args(["sorties"])
    assert cli._executer_sorties(a, None, Hooks()) == cli.ERREUR
