"""P4 du gestionnaire de tâches : planifications, fenêtres horaires, veilles."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from src import cli
from src.models import Artist, Track
from src.services import veille as service
from src.taches import client, lien_run, veille
from src.taches import ressources as R
from src.taches.gardes import run_non_cible
from src.taches.modele import Etat, Origine, Tache
from src.taches.ordonnanceur import choisir
from src.taches.planification import (
    RECETTES,
    Planification,
    a_confirmer,
    dans_la_fenetre,
    echue,
    normaliser_fenetre,
)
from src.taches.stockage import Stockage
from src.taches.superviseur import Reglages, Superviseur

MIDI = datetime(2026, 12, 22, 12, 0)
MINUIT_30 = datetime(2026, 12, 23, 0, 30)


@pytest.fixture
def stockage(tmp_path):
    return Stockage(tmp_path / "taches.db", horloge=lambda: MIDI)


def _args(stockage):
    file = stockage.lister([Etat.EN_ATTENTE])
    return [t.args for t in sorted(file, key=client.ordre_de_file)]


def muet(_):
    return None


class TestFenetre:
    def test_a_cheval_sur_minuit(self):
        nuit = normaliser_fenetre("23h-7h30")
        assert nuit == "23:00-07:30"
        assert dans_la_fenetre(nuit, MINUIT_30) and not dans_la_fenetre(nuit, MIDI)
        assert dans_la_fenetre("09:00-13:00", MIDI) and dans_la_fenetre(None, MIDI)
        assert not dans_la_fenetre("09:00-12:00", MIDI)  # la fin n'y est pas

    @pytest.mark.parametrize("texte", ["la nuit", "25-7", "7-7"])
    def test_illisible_est_refusee(self, texte):
        with pytest.raises(ValueError):
            normaliser_fenetre(texte)

    def test_la_tache_attend_sa_fenetre_sans_retenir_la_file(self):
        nuit = Tache(("a",), "a", id=1, rang=1, fenetre="23:00-07:00", ressources={R.ECRITURE})
        jour = Tache(("b",), "b", id=2, rang=2, ressources={R.ECRITURE})
        assert [t.id for t in choisir([nuit, jour], MIDI).lancer] == [2]
        assert [t.id for t in choisir([nuit, jour], MINUIT_30).lancer] == [1]


class TestPlanifications:
    def test_au_jour_pres_et_une_seule_occurrence(self, stockage):
        p = Planification(("veille", "audit"), "Audit", 7, derniere=MIDI)
        assert not echue(p, MIDI + timedelta(days=6, hours=11))
        assert echue(p, MIDI + timedelta(days=7, hours=-3))  # plus tôt dans la journée
        stockage.planifier(p)
        un_mois = MIDI + timedelta(days=30)
        stockage._horloge = lambda: un_mois
        assert len(client.echoir(stockage, un_mois, muet)) == 1  # quatre échéances manquées
        assert client.echoir(stockage, un_mois, muet) == []

    def test_pas_de_seconde_occurrence_pendant_que_la_premiere_tourne(self, stockage):
        stockage.planifier(Planification(("veille", "audit"), "Audit", 1))
        (t,) = client.echoir(stockage, MIDI, muet)
        stockage.changer_etat(t.id, Etat.EN_COURS)
        assert client.echoir(stockage, MIDI + timedelta(days=1), muet) == []

    def test_replanifier_garde_la_derniere_occurrence(self, stockage):
        stockage.planifier(Planification(("veille", "audit"), "Audit", 1))
        client.echoir(stockage, MIDI, muet)
        p = stockage.planifier(Planification(("veille", "audit"), "Audit", 3, "23:00-07:00"))
        assert p.derniere == MIDI and p.cadence_j == 3 and len(stockage.planifications()) == 1

    def test_le_bandeau_ne_montre_que_ce_qui_attend_un_oui(self):
        commun = {"titre": "t", "cadence_j": 1}
        montree = Planification(("a",), **commun)
        planifs = [
            montree,
            Planification(("b",), auto=True, **commun),
            Planification(("c",), active=False, **commun),
            Planification(("d",), fenetre="23:00-07:00", **commun),
        ]
        assert a_confirmer(planifs, MIDI) == [montree]

    def test_les_recettes_sont_des_commandes_de_la_cli(self):
        for r in RECETTES:
            assert cli.build_parser().parse_args(list(r.args)).commande == "veille"
            assert R.ECRITURE not in R.ressources_de(r.args)

    @pytest.mark.parametrize("planifier,attendu", [(True, 1), (False, 0)])
    def test_seul_un_superviseur_de_l_app_les_sert(self, stockage, tmp_path, planifier, attendu):
        """`lot_runs` sert SON lot : une planification échue ne s'y invite pas."""
        stockage.planifier(Planification(("veille", "audit"), "Audit", 1))
        sup = Superviseur(
            stockage, Reglages(racine=tmp_path, planifier=planifier, anti_veille=False)
        )
        sup.retenue = True
        sup.tour()
        assert len(stockage.lister()) == attendu

    def test_la_cli_planifie_puis_retire(self, stockage, capsys):
        def lancer(*args):
            return client.main(cli.build_parser().parse_args(["taches", *args]), stockage=stockage)

        assert lancer("planifier", "--tous", "7", "--fenetre", "23-7", "--", "veille", "audit") == 0
        (p,) = stockage.planifications()
        assert p.fenetre == "23:00-07:00" and p.titre == RECETTES[2].titre
        assert lancer("planifier", "--tous", "7", "--", "credits", "X") == client.NON_CIBLE
        assert lancer("planifier", "--tous", "7", "--fenetre", "x", "--", "veille", "audit") == 1
        assert lancer("deplanifier", str(p.id)) == 0 and stockage.planifications() == []


class TestMigration:
    def test_une_file_d_avant_garde_ses_taches(self, tmp_path):
        chemin = tmp_path / "taches.db"
        s = Stockage(chemin)
        s.ajouter(Tache(("streams", "X"), "X"))
        s.moteur.dispose()
        with closing(sqlite3.connect(chemin)) as c:
            c.execute("ALTER TABLE taches DROP COLUMN fenetre")
            c.execute("DROP TABLE planifications")
            c.execute("DROP TABLE veille_vus")
            c.execute("PRAGMA user_version = 1")
            c.commit()
        for _ in range(2):
            s = Stockage(chemin)
            assert [t.fenetre for t in s.lister()] == [None] and s.planifications() == []
            s.moteur.dispose()
            with closing(sqlite3.connect(chemin)) as c:
                c.execute("PRAGMA user_version = 1")  # un code plus ancien repasse derrière


class TestVeilles:
    def test_les_suites_d_une_veille_de_nuit_partent_la_nuit(self, stockage):
        nuit = stockage.ajouter(Tache(("veille", "certifs"), "v", fenetre="23:00-07:00"))
        lien = lien_run.depuis_l_environnement(
            {lien_run.ENV_TACHE: str(nuit.id), lien_run.ENV_BASE: str(stockage.chemin)}
        )
        veille.certifs(lien.stockage, ["SNEP"], muet)
        assert stockage.lister()[-1].fenetre == "23:00-07:00"

    def test_un_titre_que_la_discographie_ecarte_ne_revient_pas(self, stockage):
        veille.nouveautes(stockage, {"Isha": [1, 2]}, MIDI, muet)
        assert _args(stockage) == [("disco", "Isha", "--maj")]
        stockage.changer_etat(1, Etat.OK)
        veille.nouveautes(stockage, {"Isha": [1, 2]}, MIDI + timedelta(days=7), muet)
        assert _args(stockage) == []
        veille.nouveautes(stockage, {"Isha": [1, 2, 3]}, MIDI + timedelta(days=7), muet)
        assert _args(stockage) == [("disco", "Isha", "--maj")]

    def test_les_rattrapages_sont_cibles_et_passent_avant_les_nouveaux(self, stockage):
        client.mettre_en_file(stockage, ["streams", "Isha", "--fiches", "9"], ecrire=muet)
        client.mettre_en_file(stockage, ["cycle", "Nouveau"], ecrire=muet)
        a_faire = {("streams", "Isha"): [2, 1], ("credits", "Django"): [5]}
        veille.rattrapages(stockage, a_faire, MIDI, {"Isha", "Django"}, muet)
        assert _args(stockage) == [
            ("streams", "Isha", "--fiches", "1,2,9"),  # réunies à celle qui attendait
            ("credits", "Django", "--fiches", "5"),
            ("cycle", "Nouveau"),
        ]
        assert not any(run_non_cible(a) for a in _args(stockage))
        assert stockage.lister()[-1].origine is Origine.REGLE
        # Resté sans effet, il n'est redemandé qu'après une semaine.
        n = len(stockage.lister())
        veille.rattrapages(stockage, a_faire, MIDI + timedelta(days=6), {"Isha"}, muet)
        assert len(stockage.lister()) == n

    def test_les_fiches_a_rattraper_viennent_de_l_audit(self, data_manager, tmp_path, monkeypatch):
        from src.services.familles_audit import reference

        # Le dossier par défaut, comme la commande : son nom a déménagé une fois (2026-12-23).
        monkeypatch.setattr(reference, "_dossier_references", lambda: tmp_path)
        isha = Artist(name="Isha")
        data_manager.save_artist(isha)
        fiches = []
        for i, titre in enumerate(("Sans compteur", "Désactivée", "Crédits"), start=1):
            t = Track(title=titre, artist=isha, genius_id=i)
            if titre != "Crédits":
                t.spotify_id = f"{i:022d}"
            data_manager.save_track(t)
            fiches.append(t.id)
        sans, desactivee, credits_ = fiches
        cas = [
            {
                "famille": "revue:credits_api",
                "artiste": "Isha",
                "pistes": [credits_],
                "nature": "run",
            },
            {
                "famille": "revue:credits_api",
                "artiste": "Isha",
                "pistes": [sans],
                "nature": "information",
            },
            {"famille": "revue:credits_api", "artiste": "Isha", "pistes": [99999], "nature": "run"},
            {
                "famille": "colonne_sans_provenance",
                "artiste": "Isha",
                "pistes": [sans],
                "nature": "run",
            },
        ]
        (tmp_path / "artiste_1.json").write_text(json.dumps({"cas": cas}), encoding="utf-8")
        (tmp_path / "artiste_2.json").write_text("{tronqué", encoding="utf-8")
        assert service.fiches_a_rattraper(data_manager.db_path, {desactivee}) == {
            ("streams", "Isha"): [sans],
            ("credits", "Isha"): [credits_],
        }

    def test_genius_muet_n_est_pas_rien_de_neuf(self, monkeypatch, stockage):
        from src.services import nouveautes

        artistes = {n: SimpleNamespace(name=n, genius_id=1) for n in ("A", "B")}
        dm = SimpleNamespace(
            get_artist_names=lambda: list(artistes), get_artist_by_name=artistes.get
        )
        neuf = nouveautes.Verification(nouveautes=(nouveautes.Nouveaute(7, "T"),))
        reponses = {"A": neuf, "B": nouveautes.Verification(motif="Genius injoignable")}
        monkeypatch.setattr(nouveautes, "verifier", lambda rt, art: reponses[art.name])
        absents, muets = service.titres_absents(SimpleNamespace(data_manager=dm))
        assert absents == {"A": [7]} and muets == 1

    @pytest.mark.parametrize("a_blanc", [True, False])
    def test_la_commande_met_en_file_sauf_a_blanc(self, stockage, monkeypatch, a_blanc):
        monkeypatch.setattr(service, "certifs_perimees", lambda: ["SNEP"])
        lien = SimpleNamespace(stockage=stockage)
        monkeypatch.setattr(lien_run, "depuis_l_environnement", lambda *_: lien)
        a = cli.build_parser().parse_args(["veille", "certifs"] + ["--a-blanc"] * a_blanc)
        hooks = SimpleNamespace(should_stop=lambda: False, progress=lambda *_: None)
        assert cli._executer_veille(a, None, hooks) == cli.COMPLET
        assert _args(stockage) == ([] if a_blanc else [("certifs", "update", "SNEP")])
