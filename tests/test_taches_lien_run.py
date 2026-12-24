"""Le côté run du gestionnaire de tâches (P1a) : progression et arrêt par
`taches.db`, fin de run différée et commande `fin-de-run`."""

from __future__ import annotations

import pytest
from sqlalchemy.exc import OperationalError

from src import cli
from src.taches import lien_run
from src.taches import ressources as R
from src.taches.modele import Etat, Tache
from src.taches.stockage import Stockage
from tests.test_cli import sans_effets  # noqa: F401 — fixture partagée


class Horloge:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def stockage(tmp_path):
    return Stockage(tmp_path / "taches.db")


@pytest.fixture
def tache(stockage):
    return stockage.ajouter(Tache(args=("credits", "X"), titre="Crédits X"))


class TestLienTache:
    def test_progression_espacee(self, stockage, tache):
        h = Horloge()
        lien = lien_run.LienTache(stockage, tache.id, horloge=h)
        lien.progress(1, 10, "A", "Genius")
        lien.progress(2, 10, "B")  # dans l'intervalle : tue
        t = stockage.tache(tache.id)
        assert (t.courant, t.total, t.libelle, t.etape) == (1, 10, "A", "Genius")
        h.t = 1.5
        lien.progress(3, 10, "C")  # étape vide : la précédente reste
        t = stockage.tache(tache.id)
        assert (t.courant, t.libelle, t.etape) == (3, "C", "Genius")
        assert t.progression_le is not None
        assert t.etat is Etat.EN_ATTENTE  # le run n'écrit jamais l'état

    def test_arret_lu_puis_retenu(self, stockage, tache):
        h = Horloge()
        lien = lien_run.LienTache(stockage, tache.id, horloge=h)
        assert lien.arret_demande() is False
        stockage.changer_etat(tache.id, Etat.ARRET_DEMANDE)
        assert lien.arret_demande() is False  # relu au tour suivant seulement
        h.t = 2
        assert lien.arret_demande() is True
        stockage.changer_etat(tache.id, Etat.EN_COURS)
        assert lien.arret_demande() is True  # un arrêt demandé ne se reprend pas

    def test_base_indisponible_ne_fait_pas_tomber_le_run(self, stockage, tache, monkeypatch):
        def panne(*a, **k):
            raise OperationalError("x", {}, Exception("locked"))

        monkeypatch.setattr(stockage, "noter_progression", panne)
        monkeypatch.setattr(stockage, "etat", panne)
        lien = lien_run.LienTache(stockage, tache.id, horloge=Horloge())
        lien.progress(1, 2, "A")
        assert lien.arret_demande() is False

    def test_depuis_l_environnement(self, tmp_path, tache):
        base = str(tmp_path / "taches.db")
        assert lien_run.depuis_l_environnement({}) is None
        assert lien_run.depuis_l_environnement({"TACHE_ID": "x", "TACHES_DB": base}) is None
        lien = lien_run.depuis_l_environnement({"TACHE_ID": str(tache.id), "TACHES_DB": base})
        assert lien is not None and lien.tache_id == tache.id

    def test_fin_differee(self):
        assert lien_run.fin_de_run_differee({"TACHES_FIN_DE_RUN": "differee"})
        assert not lien_run.fin_de_run_differee({})


class TestCli:
    @pytest.fixture
    def fins(self, monkeypatch):
        vues: list[str] = []
        monkeypatch.setattr(cli, "_exporter_decisions", lambda rt: vues.append("export"))
        monkeypatch.setattr(cli, "_sauvegarder_brut", lambda: vues.append("brut"))
        monkeypatch.setattr(cli, "_copier_sauvegardes_hors_disque", lambda: vues.append("copie"))
        monkeypatch.delenv(lien_run.ENV_FIN_DE_RUN, raising=False)
        monkeypatch.delenv(lien_run.ENV_TACHE, raising=False)
        return vues

    def _artiste(self, monkeypatch):
        from types import SimpleNamespace

        art = SimpleNamespace(name="X", genius_id=1, tracks=[])
        monkeypatch.setattr(cli.artiste, "charger_ou_ajouter", lambda rt, nom, genius_id=None: art)

    def test_fin_de_run_complete_par_defaut(self, sans_effets, monkeypatch, fins):  # noqa: F811
        self._artiste(monkeypatch)
        assert cli.main(["artiste", "add", "X"]) == cli.COMPLET
        assert fins == ["export", "brut", "copie"]

    def test_fin_de_run_differee_sous_le_superviseur(
        self, sans_effets, monkeypatch, fins  # noqa: F811
    ):
        self._artiste(monkeypatch)
        monkeypatch.setenv(lien_run.ENV_FIN_DE_RUN, lien_run.FIN_DIFFEREE)
        assert cli.main(["artiste", "add", "X"]) == cli.COMPLET
        assert fins == []

    def test_la_commande_fin_de_run_fait_tout_meme_differee(
        self, sans_effets, monkeypatch, fins  # noqa: F811
    ):
        monkeypatch.setenv(lien_run.ENV_FIN_DE_RUN, lien_run.FIN_DIFFEREE)
        assert cli.main(["fin-de-run"]) == cli.COMPLET
        assert fins == ["export", "brut", "copie"]

    def test_hooks_lies_a_la_tache(self, monkeypatch, tmp_path, stockage, tache):
        monkeypatch.setenv(lien_run.ENV_TACHE, str(tache.id))
        monkeypatch.setenv(lien_run.ENV_BASE, str(tmp_path / "taches.db"))
        hooks = cli._hooks()
        hooks.progress(4, 8, "Morceau", "Genius")
        assert stockage.tache(tache.id).courant == 4
        stockage.changer_etat(tache.id, Etat.ARRET_DEMANDE)
        assert hooks.should_stop() is True  # première lecture : pas d'intervalle à attendre

    def test_hooks_sans_superviseur(self, monkeypatch):
        monkeypatch.delenv(lien_run.ENV_TACHE, raising=False)
        assert cli._hooks().should_stop is cli.lifecycle.stop_requested


def test_seule_la_fin_de_run_tient_la_fin_de_run():
    assert R.ressources_de(("fin-de-run",)) == {R.FIN_DE_RUN}
    for args in (("credits", "X"), ("kworb", "X"), ("audit",), ("certifs", "update")):
        assert R.FIN_DE_RUN not in R.ressources_de(args)
