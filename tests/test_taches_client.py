"""Le client CLI du gestionnaire de tâches (P1c) : `python -m src.cli taches …`."""

from __future__ import annotations

from datetime import datetime

import pytest

from src import cli
from src.taches import client
from src.taches.modele import Etat, Origine
from src.taches.ordonnanceur import ordre_de_file
from src.taches.stockage import Stockage


@pytest.fixture
def stockage(tmp_path):
    return Stockage(tmp_path / "taches.db")


def lancer(stockage, *argv) -> int:
    return client.main(cli.build_parser().parse_args(["taches", *argv]), stockage=stockage)


def en_file(stockage) -> list[str]:
    file = sorted(stockage.lister([Etat.EN_ATTENTE]), key=ordre_de_file)
    return [" ".join(t.args) for t in file]


class TestAjouter:
    def test_ajout_avec_options(self, stockage):
        assert (
            lancer(stockage, "ajouter", "--priorite", "2", "--", "credits", "X", "--fiches", "1")
            == 0
        )
        (t,) = stockage.lister()
        assert t.args == ("credits", "X", "--fiches", "1") and t.priorite == 2
        assert "base:ecriture" in t.ressources and t.origine is Origine.MANUELLE

    def test_run_non_cible_refuse(self, stockage, capsys):
        assert lancer(stockage, "ajouter", "--", "credits", "X") == client.NON_CIBLE
        assert stockage.lister() == [] and "--artiste-entier" in capsys.readouterr().out
        assert lancer(stockage, "ajouter", "--", "credits", "X", "--artiste-entier") == 0

    def test_doublon_en_attente_pas_ajoute(self, stockage):
        lancer(stockage, "ajouter", "--", "disco", "X")
        lancer(stockage, "ajouter", "--", "disco", "X")
        assert len(stockage.lister()) == 1

    def test_apres_et_heure(self, stockage):
        lancer(stockage, "ajouter", "--", "disco", "X")
        lancer(stockage, "ajouter", "--apres", "1", "--a", "2026-12-19 03:00", "--", "cycle", "X")
        t = stockage.tache(2)
        assert t.depend_de == (1,) and t.pas_avant == datetime(2026, 12, 19, 3, 0)

    def test_heure_seule_prochaine_occurrence(self):
        soir = datetime(2026, 12, 18, 22, 0)
        assert client._quand("03:00", soir) == datetime(2026, 12, 19, 3, 0)
        assert client._quand("23:30", soir) == datetime(2026, 12, 18, 23, 30)


class TestImporter:
    def test_lot_en_file(self, stockage, tmp_path):
        lot = tmp_path / "nuit.txt"
        lot.write_text("﻿# commentaire\nstreams A --fiches 1\n\ncertifs search A\n", "utf-8")
        assert lancer(stockage, "importer", str(lot)) == 0
        assert en_file(stockage) == ["streams A --fiches 1", "certifs search A"]
        assert {t.groupe for t in stockage.lister()} == {"nuit"}
        assert {t.origine for t in stockage.lister()} == {Origine.LOT}

    def test_une_ligne_non_ciblee_refuse_tout_le_lot(self, stockage, tmp_path):
        lot = tmp_path / "nuit.txt"
        lot.write_text("streams A --fiches 1\ncredits B\n", "utf-8")
        assert lancer(stockage, "importer", str(lot)) == client.NON_CIBLE
        assert stockage.lister() == []


class TestGestes:
    @pytest.fixture
    def trois(self, stockage):
        for nom in "ABC":
            lancer(stockage, "ajouter", "--", "disco", nom)
        return stockage

    def test_deplacer(self, trois):
        lancer(trois, "deplacer", "3", "--tete")
        assert en_file(trois) == ["disco C", "disco A", "disco B"]
        lancer(trois, "deplacer", "3", "--fin")
        assert en_file(trois) == ["disco A", "disco B", "disco C"]
        lancer(trois, "deplacer", "3", "--avant", "2")
        assert en_file(trois) == ["disco A", "disco C", "disco B"]

    def test_annuler_seulement_en_attente(self, trois):
        trois.changer_etat(1, Etat.EN_COURS)
        lancer(trois, "annuler", "1", "2")
        assert trois.tache(1).etat is Etat.EN_COURS
        assert trois.tache(2).etat is Etat.ANNULEE

    def test_arreter_seulement_en_cours(self, trois):
        trois.changer_etat(1, Etat.EN_COURS)
        lancer(trois, "arreter", "1", "2")
        assert trois.tache(1).etat is Etat.ARRET_DEMANDE
        assert trois.tache(2).etat is Etat.EN_ATTENTE

    def test_tache_inconnue(self, trois):
        assert lancer(trois, "annuler", "99") == client.ERREUR

    def test_liste(self, trois, capsys):
        trois.changer_etat(1, Etat.EN_COURS)
        trois.noter_progression(1, 5, 10, "Morceau", "Genius")
        lancer(trois, "liste")
        sortie = capsys.readouterr().out
        assert "▶ #1" in sortie and "[50% Genius · Morceau]" in sortie
        assert "· #2" in sortie and "· #3" in sortie


def test_historique_importe_les_lots(stockage, tmp_path, monkeypatch, capsys):
    lot = tmp_path / "data" / "logs" / "lots" / "20261218_044146"
    lot.mkdir(parents=True)
    (lot / "lot.log").write_text(
        "=== 2026-12-18 04:41:47 DÉBUT : streams A\n"
        "=== 2026-12-18 04:48:45 FIN (ok, 7 min) : streams A\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("src.config.BASE_DIR", tmp_path)
    assert lancer(stockage, "historique", "--importer-lots") == 0
    assert "1 exécution(s) lue(s), 1 nouvelle(s)" in capsys.readouterr().out


def test_la_cli_ne_construit_pas_de_runtime(tmp_path, monkeypatch, capsys):
    def interdit():
        raise AssertionError("taches ne doit pas ouvrir la base musicale")

    monkeypatch.setattr(cli.Runtime, "build", staticmethod(interdit))
    monkeypatch.setattr(client, "chemin_par_defaut", lambda: tmp_path / "taches.db")
    assert cli.main(["taches", "liste"]) == 0
    assert "File vide." in capsys.readouterr().out
    # `ajouter` a un positionnel : il ne doit pas écraser le dest `commande`
    assert cli.main(["taches", "ajouter", "--", "streams", "A", "--fiches", "1"]) == 0
    assert "+ #1 streams A --fiches 1" in capsys.readouterr().out
