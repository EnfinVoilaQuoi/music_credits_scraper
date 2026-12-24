"""Budget Genius, runs ciblés réunis, file déroulée, arrêt après une tâche (2026-12-22)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta

import pytest

from src.taches import budget, client
from src.taches import ressources as R
from src.taches.estimation import simuler
from src.taches.gardes import autres_ecrivains
from src.taches.modele import Etat, Origine, Tache
from src.taches.stockage import Stockage
from tests.test_taches_superviseur import ajouter, monde, stockage, sup  # noqa: F401

# Les fixtures du superviseur, reprises telles quelles.
# ruff: noqa: F811

MIDI = datetime(2026, 12, 22, 12, 0)


def muet(_):
    return None


def tache(i, *args, etat=Etat.EN_ATTENTE, **kw):
    return Tache(
        args, " ".join(args), id=i, rang=i, etat=etat, ressources=R.ressources_de(args), **kw
    )


class TestBudgetGenius:
    @pytest.fixture
    def base(self, tmp_path):
        chemin = tmp_path / "music_credits.db"
        with closing(sqlite3.connect(chemin)) as c:
            c.execute(
                "CREATE TABLE source_usage_daily "
                "(day TEXT, source_key TEXT, issue TEXT, n_attempts INT, last_seen TEXT)"
            )
            c.commit()

        def poser(*lignes):
            with closing(sqlite3.connect(chemin)) as c:
                c.executemany("INSERT INTO source_usage_daily VALUES (?, ?, ?, ?, ?)", lignes)
                c.commit()
            return chemin

        return poser

    def test_la_veille_compte_pour_les_heures_qui_restent(self):
        assert budget.estimer(4000, 6000, MIDI) == 7000

    def test_au_seuil_les_discographies_attendent(self, base):
        chemin = base(
            ("2026-12-22", "genius_api", "ok", 7000, "2026-12-22T09:00:00"),
            ("2026-12-21", "genius_api", "ok", 4000, "2026-12-21T09:00:00"),
            ("2026-12-22", "genius_scrape", "ok", 9000, "2026-12-22T09:00:00"),
        )
        assert "~9000" in budget.raison_d_attendre(chemin, MIDI)
        assert budget.raison_d_attendre(chemin, MIDI + timedelta(hours=6)) is None

    def test_un_refus_recent_vaut_mieux_que_le_compte(self, base):
        chemin = base(("2026-12-22", "genius_api", "blocked", 1, "2026-12-22T11:30:00"))
        assert "refusé à 11:30" in budget.raison_d_attendre(chemin, MIDI)
        assert budget.raison_d_attendre(chemin, MIDI + timedelta(hours=1)) is None

    def test_un_compteur_illisible_ne_bloque_rien(self, tmp_path):
        assert budget.raison_d_attendre(tmp_path / "absente.db", MIDI) is None

    def test_la_suite_passe_devant_la_discographie_retenue(self, monde, stockage, sup):
        sup.r.budget_genius = True
        sup.dep.budget = lambda *_: "attend le quota Genius : ~9500 requêtes"
        ajouter(stockage, "disco", "X")
        ajouter(stockage, "streams", "X", "--fiches", "1")
        sup.tour()
        assert [p.cmd[3] for p in monde.procs] == ["streams"]
        assert "quota Genius" in sup.message


class TestRunsReunis:
    @pytest.fixture
    def file(self, tmp_path):
        return Stockage(tmp_path / "t.db")

    def test_deux_listes_du_meme_run_n_en_font_qu_une(self, file):
        client.mettre_en_file(file, ["streams", "Isha", "--fiches", "10,2"], ecrire=muet)
        t = client.mettre_en_file(file, ["streams", "Isha", "--fiches", "2,3"], ecrire=muet)
        assert [x.args for x in file.lister()] == [("streams", "Isha", "--fiches", "2,3,10")]
        assert t.titre == "streams — Isha (3 fiches)"

    @pytest.mark.parametrize(
        "args",
        [
            ["credits", "Isha", "--fiches", "3"],
            ["streams", "Django", "--fiches", "3"],
            ["streams", "Isha", "--fiches", "3", "--force"],
            ["streams", "Isha", "--artiste-entier"],
        ],
    )
    def test_une_autre_demande_reste_a_part(self, file, args):
        client.mettre_en_file(file, ["streams", "Isha", "--fiches", "2"], ecrire=muet)
        client.mettre_en_file(file, args, ecrire=muet)
        assert len(file.lister()) == 2

    def test_un_lot_garde_ses_lignes_et_une_heure_sa_tache(self, file):
        args = ["streams", "Isha", "--fiches"]
        client.mettre_en_file(file, [*args, "1"], origine=Origine.LOT, ecrire=muet)
        client.mettre_en_file(file, [*args, "2"], origine=Origine.LOT, ecrire=muet)
        client.mettre_en_file(file, [*args, "3"], pas_avant=MIDI, ecrire=muet)
        client.mettre_en_file(file, [*args, "4"], ecrire=muet)
        assert len(file.lister()) == 4


class TestFileDeroulee:
    def test_a_la_suite_en_parallele_et_dans_la_fenetre(self):
        taches = [
            tache(1, "streams", "A", etat=Etat.EN_COURS, debut=MIDI - timedelta(minutes=5)),
            tache(2, "enrich", "A", "--fiches", "1"),
            tache(3, "certifs", "update", "SNEP"),
            tache(4, "credits", "B", "--fiches", "1", fenetre="23:00-07:00"),
        ]
        passages = {p.tache.id: p for p in simuler(taches, lambda t: 600.0, MIDI)}
        heures = {i: (f"{p.debut:%H:%M}", f"{p.fin:%H:%M}") for i, p in passages.items()}
        assert heures == {
            1: ("11:55", "12:05"),
            2: ("12:05", "12:15"),
            3: ("12:00", "12:10"),  # à côté du run
            4: ("23:00", "23:10"),
        }

    def test_apres_une_duree_inconnue_tout_est_au_plus_tot(self):
        taches = [tache(1, "cycle", "A"), tache(2, "streams", "B", "--fiches", "1")]
        duree = {1: None, 2: 60.0}
        a, b = simuler(taches, lambda t: duree[t.id], MIDI)
        assert not a.sure and not b.sure and b.debut == MIDI

    def test_au_dela_de_l_horizon_rien_n_est_promis(self):
        loin = tache(1, "streams", "A", "--fiches", "1", pas_avant=MIDI + timedelta(days=9))
        assert simuler([loin], lambda t: 60.0, MIDI) == []


class TestArretApres:
    def test_les_suivantes_attendent_puis_la_file_est_retenue(self, monde, stockage, sup):
        premiere = ajouter(stockage, "streams", "A", "--fiches", "1")
        seconde = ajouter(stockage, "streams", "B", "--fiches", "2")
        ajouter(stockage, "certifs", "update", "SNEP")  # pourrait tourner à côté
        sup.arret_apres = seconde.id
        sup.tour()
        monde.procs[-1].returncode = 0
        sup.tour()
        assert [p.cmd[4] for p in monde.procs] == ["A", "B"] and not sup.retenue
        monde.procs[-1].returncode = 0
        sup.tour()
        assert sup.retenue and sup.arret_apres is None
        assert not [p for p in monde.procs if p.cmd[3] == "certifs"]
        assert stockage.etat(premiere.id) is Etat.OK


def test_une_reparation_qui_ecrit_est_un_autre_ecrivain():
    vus = [
        (1, r"python C:\x\passe_correcteur.py --apply"),
        (2, r"python C:\x\passe_correcteur.py"),
        (3, r"python scripts/synchro_publications.py --apply"),
    ]
    assert autres_ecrivains(vus, set()) == [1]
