"""Le superviseur du gestionnaire de tâches (P1b), processus et horloges simulés."""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from src.taches import lien_run
from src.taches import ressources as R
from src.taches.modele import Etat, Tache
from src.taches.stockage import Stockage, etat_superviseur
from src.taches.superviseur import (
    Dependances,
    Fermeture,
    Reglages,
    Superviseur,
    SuperviseurDejaLance,
    Verrou,
)
from src.utils.database_backup import SauvegardeImpossible


class FauxProc:
    def __init__(self, pid: int, cmd: list[str], env: dict, cwd: Path):
        self.pid, self.cmd, self.env, self.cwd = pid, cmd, env, cwd
        self.returncode: int | None = None

    def poll(self) -> int | None:
        return self.returncode


class Monde:
    """Horloges, processus et git simulés."""

    def __init__(self, racine: Path) -> None:
        self.racine = racine
        self.t = 1000.0
        self.dt = datetime(2026, 12, 18, 22, 0, 0)
        self.procs: list[FauxProc] = []
        self.autres: list[tuple[int, str]] = []
        self.lanceurs: set[int] = set()
        self.tues: list[int] = []
        self.activite = 1000.0
        self.refus_verdicts: str | None = None
        self.sauvegardes: list[float] = []
        self.veille: list[bool] = []

    def lancer(self, cmd, cwd, env, sortie):
        sortie.write("journal\n")
        p = FauxProc(100 + len(self.procs), list(cmd), env, cwd)
        self.procs.append(p)
        return p

    def dep(self) -> Dependances:
        return Dependances(
            lancer=self.lancer,
            horloge=lambda: self.t,
            maintenant=lambda: self.dt,
            processus=lambda: list(self.autres),
            lanceurs=lambda pid: set(self.lanceurs),
            descendants=lambda pid: {pid, pid + 1000},  # le vrai Python du venv
            tuer=lambda pid: self.tues.append(pid) or {pid},
            vivant=lambda pid: False,
            activite=lambda data, journal: self.activite,
            figer=lambda racine, nom: (racine, "abcdef1234567890"),
            retirer=lambda racine, dossier: None,
            hors_du_fige=lambda racine: [],
            controler=lambda code, noms, _: self.refus_verdicts,
            sauvegarder=lambda racine, recente_s: self.sauvegardes.append(recente_s),
            anti_veille=self.veille.append,
            navigateur=lambda: None,
            python="python",
        )

    def avancer(self, minutes: float) -> None:
        self.t += minutes * 60
        self.dt += timedelta(minutes=minutes)

    def proc(self, premier_arg: str) -> FauxProc:
        return next(p for p in self.procs if p.cmd[3] == premier_arg)


@pytest.fixture
def monde(tmp_path):
    (tmp_path / "data").mkdir()
    return Monde(tmp_path)


@pytest.fixture
def stockage(tmp_path):
    return Stockage(tmp_path / "data" / "taches.db")


@pytest.fixture
def sup(monde, stockage):
    s = Superviseur(stockage, Reglages(racine=monde.racine), monde.dep())
    s.demarrer()
    return s


def ajouter(stockage, *args, **kw) -> Tache:
    return stockage.ajouter(
        Tache(args=tuple(args), titre=" ".join(args), ressources=R.ressources_de(args), **kw)
    )


def lot_log(sup_or_dir) -> str:
    dossiers = sorted((sup_or_dir / "data" / "logs" / "lots").iterdir())
    return "\n".join((d / "lot.log").read_text(encoding="utf-8") for d in dossiers)


class TestMajDesCertifsPendantUnRun:
    """P3 (2026-12-22) : la MàJ ne fait que télécharger, elle n'attend pas l'écrivain."""

    def test_un_run_part_pendant_la_maj(self, monde, stockage, sup):
        ajouter(stockage, "certifs", "update", "SNEP")
        sup.tour()
        maj = monde.proc("certifs")
        # Le vrai Python de la MàJ, enfant du lanceur du venv : pas un AUTRE écrivain.
        monde.autres = [(maj.pid + 1000, "python -m src.cli certifs update SNEP")]
        ajouter(stockage, "credits", "X", "--fiches", "1")
        sup.tour()
        assert monde.proc("credits").returncode is None and len(sup.suivis) == 2

    def test_la_maj_n_attend_pas_le_controle_des_verdicts(self, monde, stockage, sup):
        monde.refus_verdicts = "3 fiche(s) changent"
        ajouter(stockage, "credits", "X", "--fiches", "1")
        ajouter(stockage, "certifs", "update", "BPI")
        sup.tour()
        assert [p.cmd[3] for p in monde.procs] == ["certifs"] and sup.refus

    def test_son_gel_ne_se_lit_que_dans_son_journal(self, monde, stockage, sup, monkeypatch):
        """La base qui bouge pour le run d'à côté cachait une MàJ figée."""
        from src.taches import gardes

        sup.dep.activite = None
        lus = []
        monkeypatch.setattr(gardes, "derniere_activite", lambda c: lus.append(list(c)) or 1000.0)
        ajouter(stockage, "certifs", "update", "SNEP")
        sup.tour()
        sup.tour()
        (journal,) = lus[-1]
        assert journal.name.startswith("run_0001_certifs")


class TestUnLot:
    def test_run_puis_fin_de_run_puis_session_close(self, monde, stockage, sup):
        t = ajouter(stockage, "credits", "X", "--fiches", "1,2", "--artiste-entier")
        sup.tour()
        p = monde.proc("credits")
        assert p.cmd == ["python", "-m", "src.cli", "credits", "X", "--fiches", "1,2"]
        assert p.env[lien_run.ENV_TACHE] == str(t.id)
        assert p.env[lien_run.ENV_FIN_DE_RUN] == lien_run.FIN_DIFFEREE
        assert p.env[lien_run.ENV_BASE] == str(stockage.chemin)
        assert p.env["FENETRE_VISIBLE_MAX_S"] == "180"
        en_cours = stockage.tache(t.id)
        assert en_cours.etat is Etat.EN_COURS and en_cours.pid == p.pid
        assert en_cours.commit == "abcdef1234567890"
        assert monde.veille == [True]

        monde.avancer(7)
        p.returncode = 4
        sup.tour()  # fin du run, puis la fin de run part d'office
        assert stockage.tache(t.id).etat is Etat.EN_HAUSSE
        (ex,) = stockage.executions("credits")
        assert ex.duree_s == 420 and ex.code == 4 and ex.tache_id == t.id
        fin = monde.proc("fin-de-run")
        fin.returncode = 0
        sup.tour()
        assert sup.session is None and sup.inactif
        assert monde.veille == [True, False]
        texte = lot_log(monde.racine)
        assert "CODE : figé au commit abcdef1234" in texte
        assert "FIN (code 4, 7 min) : credits X --fiches 1,2 --artiste-entier" in texte
        assert "FIN (ok, 0 min) : fin-de-run" in texte
        assert texte.rstrip().endswith("LOT TERMINÉ")

    def test_un_seul_ecrivain_a_la_suite(self, monde, stockage, sup):
        a = ajouter(stockage, "streams", "A", "--fiches", "1")
        b = ajouter(stockage, "streams", "B", "--fiches", "2")
        sup.tour()
        assert [p.cmd[4] for p in monde.procs] == ["A"]
        monde.proc("streams").returncode = 0
        sup.tour()
        assert [p.cmd[4] for p in monde.procs] == ["A", "B"]
        assert stockage.tache(a.id).etat is Etat.OK
        assert stockage.tache(b.id).etat is Etat.EN_COURS

    def test_la_fin_de_run_tourne_pendant_le_run_suivant(self, monde, stockage, sup):
        ajouter(stockage, "streams", "A", "--fiches", "1")
        sup.tour()
        monde.procs[0].returncode = 0
        sup.tour()  # file vide : fin de run lancée
        ajouter(stockage, "streams", "B", "--fiches", "2")
        sup.tour()
        assert [p.cmd[3] for p in monde.procs] == ["streams", "fin-de-run", "streams"]


class TestGardes:
    def test_un_autre_ecrivain_retient_les_ecrivains_seulement(self, monde, stockage, sup):
        monde.autres = [(999, "python -m src.cli credits X")]
        ajouter(stockage, "credits", "X", "--fiches", "1")
        lecture = ajouter(stockage, "kworb", "X")
        sup.tour()
        assert [p.cmd[3] for p in monde.procs] == ["kworb"]
        assert stockage.tache(lecture.id).etat is Etat.EN_COURS
        assert "999" in etat_superviseur(stockage).message

    def test_les_verdicts_ne_se_controlent_qu_avant_un_ecrivain(self, monde, stockage, sup):
        controles = []
        sup.dep.controler = lambda code, noms, _: controles.append(noms)
        ajouter(stockage, "kworb", "X")
        sup.tour()
        assert controles == []  # une lecture ne déclenche pas le contrôle
        ajouter(stockage, "credits", "X", "--fiches", "1")
        ajouter(stockage, "streams", "X", "--fiches", "1")
        sup.tour()
        monde.proc("credits").returncode = 0
        sup.tour()
        assert controles == [["X"]]  # une fois par artiste et par session

    def test_les_verdicts_se_controlent_pour_les_artistes_de_la_file(self, monde, stockage, sup):
        """2026-12-22 : un run de 3 fiches attendait le contrôle de toute la base."""
        controles = []
        sup.dep.controler = lambda code, noms, _: controles.append(noms)
        ajouter(stockage, "enrich", "Sniper", "--fiches", "1")
        ajouter(stockage, "enrich", "A2H", "--fiches", "2")
        sup.tour()
        assert controles == [["A2H", "Sniper"]]  # le lot est jugé AVANT de partir
        ajouter(stockage, "autre")  # sans artiste : toute la base, à son tour
        for proc in list(monde.procs):
            proc.returncode = 0
        sup.tour()
        assert controles == [["A2H", "Sniper"]]
        monde.procs[-1].returncode = 0
        sup.tour()
        assert controles == [["A2H", "Sniper"], None]

    def test_un_artiste_ajoute_en_route_est_controle(self, monde, stockage, sup):
        controles = []
        sup.dep.controler = lambda code, noms, _: controles.append(noms)
        ajouter(stockage, "enrich", "Sniper", "--fiches", "1")
        sup.tour()
        ajouter(stockage, "enrich", "A2H", "--fiches", "2")
        monde.procs[-1].returncode = 0
        sup.tour()
        assert controles == [["Sniper"], ["A2H"]]

    def test_le_superviseur_et_ses_runs_ne_sont_pas_d_autres_ecrivains(self, monde, stockage, sup):
        monde.autres = [(sup.pid, "python -m src.cli taches servir")]
        ajouter(stockage, "credits", "X", "--fiches", "1")
        sup.tour()
        assert len(monde.procs) == 1

    def test_le_lanceur_du_venv_n_est_pas_un_autre_ecrivain(self, monde, stockage, sup):
        """2026-12-22 : l'app attendait son propre `python.exe` de venv, sans fin."""
        monde.autres = [(3392, "python.exe -m src.gui_qt"), (sup.pid, "python.exe -m src.gui_qt")]
        ajouter(stockage, "credits", "X", "--fiches", "1")
        sup.tour()
        assert monde.procs == []  # une autre app ouverte, elle, fait attendre
        monde.lanceurs = {3392}
        sup.tour()
        assert len(monde.procs) == 1

    @pytest.mark.parametrize("minutes,activite,issue", [(21, 0, Etat.FIGEE), (121, 1, Etat.DELAI)])
    def test_chien_de_garde(self, monde, stockage, sup, minutes, activite, issue):
        t = ajouter(stockage, "credits", "X", "--fiches", "1")
        sup.tour()
        monde.avancer(minutes)
        monde.activite = monde.t - activite  # 0 = rien n'a bougé depuis le début
        if activite == 0:
            monde.activite = 1000.0
        sup.tour()
        assert monde.tues == [monde.procs[0].pid]
        assert stockage.tache(t.id).etat is issue
        assert ("figé" if issue is Etat.FIGEE else "délai") in lot_log(monde.racine)

    def test_arret_demande_puis_partiel_est_arretee(self, monde, stockage, sup):
        t = ajouter(stockage, "credits", "X", "--fiches", "1")
        sup.tour()
        stockage.changer_etat(t.id, Etat.ARRET_DEMANDE)  # le client
        monde.procs[0].returncode = 2
        sup.tour()
        assert stockage.tache(t.id).etat is Etat.ARRETEE

    def test_dependance_echouee_bloque(self, monde, stockage, sup):
        disco = ajouter(stockage, "disco", "X")
        identite = ajouter(stockage, "identite", "X", "--fiches", "1", depend_de=(disco.id,))
        sup.tour()
        monde.procs[0].returncode = 1
        sup.tour()
        assert stockage.tache(identite.id).etat is Etat.BLOQUEE
        assert [p.cmd[3] for p in monde.procs] == ["disco", "fin-de-run"]

    def test_verdicts_perimes_rien_ne_part(self, monde, stockage, sup):
        monde.refus_verdicts = "12 fiche(s) changent"
        t = ajouter(stockage, "credits", "X", "--fiches", "1")
        sup.tour()
        assert not monde.procs
        assert stockage.tache(t.id).etat is Etat.EN_ATTENTE
        assert "12 fiche(s) changent" in etat_superviseur(stockage).message
        sup.tour()
        assert not monde.procs  # le refus tient jusqu'au prochain démarrage

    def test_la_base_se_sauvegarde_une_fois_par_session(self, monde, stockage, sup):
        """2026-12-22 (`main`) : `identite` fusionne des fiches sans copie à elle."""
        ajouter(stockage, "certifs", "update", "SNEP")
        sup.tour()
        assert monde.procs and monde.sauvegardes == []  # n'écrit pas la base
        ajouter(stockage, "identite", "X", "--fiches", "1")
        ajouter(stockage, "credits", "X", "--fiches", "1")
        sup.tour()
        assert monde.sauvegardes == [0.0]
        for _ in range(4):
            for p in monde.procs:
                p.returncode = 0
            sup.tour()
        assert sup.session is None and monde.sauvegardes == [0.0]
        ajouter(stockage, "credits", "X", "--fiches", "2")
        sup.tour()
        assert monde.sauvegardes == [0.0, 0.0]  # session suivante

    def test_sans_sauvegarde_rien_ne_part(self, monde, stockage):
        def ratee(racine, recente_s):
            raise SauvegardeImpossible("disque plein")

        sup = Superviseur(stockage, Reglages(racine=monde.racine), monde.dep())
        sup.dep.sauvegarder = ratee
        sup.demarrer()
        t = ajouter(stockage, "identite", "X", "--fiches", "1")
        sup.tour()
        assert not monde.procs and stockage.tache(t.id).etat is Etat.EN_ATTENTE
        assert sup.code_refus == 2 and "disque plein" in etat_superviseur(stockage).message
        sup.dep.sauvegarder = lambda racine, recente_s: "copie"
        sup.reessayer()
        sup.tour()
        assert len(monde.procs) == 1

    def test_les_runs_importent_le_code_de_la_session(self, monde, stockage, sup):
        ajouter(stockage, "credits", "X", "--fiches", "1")
        sup.tour()
        chemins = monde.procs[0].env["PYTHONPATH"].split(os.pathsep)
        assert chemins[0] == str(monde.racine.resolve())

    def test_code_vivant_sans_figer_ni_controle(self, monde, stockage):
        reglages = Reglages(racine=monde.racine, figer=False, controler_verdicts=False)
        monde.refus_verdicts = "ne doit pas être lu"
        sup = Superviseur(stockage, reglages, monde.dep())
        sup.demarrer()
        ajouter(stockage, "credits", "X", "--fiches", "1")
        sup.tour()
        assert monde.procs[0].cwd == monde.racine
        assert "CODE : le code vivant du dépôt" in lot_log(monde.racine)


class TestReprise:
    def test_une_tache_orpheline_est_interrompue(self, monde, stockage):
        t = ajouter(stockage, "cycle", "X")
        stockage.changer_etat(t.id, Etat.EN_COURS, debut=monde.dt, pid=4242)
        sup = Superviseur(stockage, Reglages(racine=monde.racine), monde.dep())
        (interrompue,) = sup.demarrer()
        assert interrompue.id == t.id
        assert stockage.tache(t.id).etat is Etat.INTERROMPUE
        assert stockage.executions("cycle")[0].issue is Etat.INTERROMPUE
        assert etat_superviseur(stockage).pid == sup.pid


class TestFermeture:
    def test_apres_la_tache_en_cours(self, monde, stockage, sup):
        ajouter(stockage, "credits", "A", "--fiches", "1")
        b = ajouter(stockage, "credits", "B", "--fiches", "2")
        sup.tour()
        sup.fermer(Fermeture.APRES_COURANTE)
        monde.procs[0].returncode = 0
        sup.tour()  # A finie : pas de B, mais la fin de run du lot
        assert [p.cmd[3] for p in monde.procs] == ["credits", "fin-de-run"]
        monde.procs[1].returncode = 0
        sup.tour()
        assert sup.session is None and stockage.tache(b.id).etat is Etat.EN_ATTENTE

    def test_maintenant_demande_l_arret_des_runs(self, monde, stockage, sup):
        t = ajouter(stockage, "credits", "A", "--fiches", "1")
        sup.tour()
        sup.fermer(Fermeture.MAINTENANT)
        assert stockage.tache(t.id).etat is Etat.ARRET_DEMANDE

    def test_servir_jusqu_a_vide(self, monde, stockage):
        ajouter(stockage, "streams", "A", "--fiches", "1")
        sup = Superviseur(stockage, Reglages(racine=monde.racine), monde.dep())

        def dormir(_s):
            for p in monde.procs:
                if p.returncode is None:
                    p.returncode = 0
            monde.avancer(1)

        sup.servir(jusqu_a_vide=True, dormir=dormir)
        assert [p.cmd[3] for p in monde.procs] == ["streams", "fin-de-run"]
        assert sup.session is None


def test_un_seul_superviseur(tmp_path):
    base = tmp_path / "taches.db"
    with Verrou(base), pytest.raises(SuperviseurDejaLance):
        Verrou(base).prendre()
    with Verrou(base):  # rendu : se reprend
        pass
