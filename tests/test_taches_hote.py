"""L'hôte du superviseur dans l'application (P2) : boucle sur un fil, pilotée
par des demandes ; file retenue ; refus levé."""

from __future__ import annotations

import os
import sys
import threading
import time

import pytest

from src.taches.hote import Hote
from src.taches.modele import Etat
from src.taches.stockage import Stockage
from src.taches.superviseur import (
    Fermeture,
    Reglages,
    Superviseur,
    SuperviseurDejaLance,
    Verrou,
)
from tests.test_taches_superviseur import Monde, ajouter


def _fil(corps, nom):
    threading.Thread(target=corps, name=nom, daemon=True).start()  # noqa: TID251 (test)


@pytest.fixture
def monde(tmp_path):
    (tmp_path / "data").mkdir()
    return Monde(tmp_path)


@pytest.fixture
def stockage(tmp_path):
    return Stockage(tmp_path / "data" / "taches.db")


def _hote(monde, stockage) -> Hote:
    sup = Superviseur(stockage, Reglages(racine=monde.racine, intervalle_s=0.01), monde.dep())
    return Hote(sup, lancer_fil=_fil)


def _attendre(condition, delai=5.0) -> None:
    fin = threading.Event()
    for _ in range(int(delai / 0.01)):
        if condition():
            return
        fin.wait(0.01)
    raise AssertionError("condition jamais vraie")


def test_l_hote_lance_la_file_puis_ferme_apres_la_courante(monde, stockage):
    hote = _hote(monde, stockage)
    t = ajouter(stockage, "streams", "X", "--fiches", "1")
    hote.demarrer()
    _attendre(lambda: stockage.tache(t.id).etat is Etat.EN_COURS)
    hote.fermer(Fermeture.APRES_COURANTE)
    monde.proc("streams").returncode = 0
    _attendre(lambda: any(p.cmd[3] == "fin-de-run" for p in monde.procs))
    monde.proc("fin-de-run").returncode = 0
    assert hote.fini.wait(5)
    assert stockage.tache(t.id).etat is Etat.OK
    assert hote.erreur is None
    with Verrou(stockage.chemin):  # rendu à la sortie
        pass


def test_un_superviseur_deja_lance_fait_de_l_app_un_client(monde, stockage):
    with Verrou(stockage.chemin), pytest.raises(SuperviseurDejaLance):
        _hote(monde, stockage).demarrer()


def test_file_retenue_au_rattrapage_puis_relachee(monde, stockage):
    hote = _hote(monde, stockage)
    t = ajouter(stockage, "streams", "X", "--fiches", "1")
    hote.demarrer(retenue=True)
    threading.Event().wait(0.1)
    assert stockage.tache(t.id).etat is Etat.EN_ATTENTE and not monde.procs
    hote.retenir(False)
    _attendre(lambda: stockage.tache(t.id).etat is Etat.EN_COURS)
    hote.fermer(Fermeture.MAINTENANT)
    assert stockage.tache(t.id).etat in (Etat.EN_COURS, Etat.ARRET_DEMANDE)
    _attendre(lambda: stockage.tache(t.id).etat is Etat.ARRET_DEMANDE)
    monde.proc("streams").returncode = 2
    _attendre(lambda: any(p.cmd[3] == "fin-de-run" for p in monde.procs))
    monde.proc("fin-de-run").returncode = 0
    assert hote.fini.wait(5)


def test_les_taches_d_un_superviseur_mort_sont_dites_interrompues(monde, stockage):
    t = ajouter(stockage, "streams", "X", "--fiches", "1")
    stockage.changer_etat(t.id, Etat.EN_COURS, pid=4242)
    hote = _hote(monde, stockage)
    (interrompue,) = hote.demarrer(retenue=True)
    assert interrompue.id == t.id
    assert stockage.tache(t.id).etat is Etat.INTERROMPUE
    hote.fermer(Fermeture.APRES_COURANTE)
    assert hote.fini.wait(5)


def test_un_refus_de_verdicts_se_retente(monde, stockage):
    monde.refus_verdicts = "verdicts en retard"
    hote = _hote(monde, stockage)
    t = ajouter(stockage, "streams", "X", "--fiches", "1")
    hote.demarrer()
    _attendre(lambda: hote.sup.code_refus == 4)
    assert stockage.tache(t.id).etat is Etat.EN_ATTENTE
    monde.refus_verdicts = None
    hote.reessayer()
    _attendre(lambda: stockage.tache(t.id).etat is Etat.EN_COURS)
    hote.fermer(Fermeture.MAINTENANT)
    monde.proc("streams").returncode = 0
    _attendre(lambda: any(p.cmd[3] == "fin-de-run" for p in monde.procs))
    monde.proc("fin-de-run").returncode = 0
    assert hote.fini.wait(5)


def test_fermer_pendant_le_controle_des_verdicts_le_lache(monde, stockage):
    from src.taches import gardes

    hote = _hote(monde, stockage)
    dedans = threading.Event()

    def controler(code, noms, interrompre):
        dedans.set()
        _attendre(interrompre)
        raise gardes.ControleInterrompu

    hote.sup.dep.controler = controler
    t = ajouter(stockage, "streams", "X", "--fiches", "1")
    hote.demarrer()
    assert dedans.wait(5)
    hote.fermer(Fermeture.APRES_COURANTE)
    assert hote.fini.wait(5)
    assert hote.sup.session is None and not monde.procs
    assert stockage.tache(t.id).etat is Etat.EN_ATTENTE  # reste en file


def test_un_controle_interrompu_est_tue(tmp_path):
    from src.taches import gardes

    temoin = tmp_path / "fini.txt"
    code = f"import time; time.sleep(20); open({str(temoin)!r}, 'w')"
    debut = time.monotonic()
    with pytest.raises(gardes.ControleInterrompu):
        gardes.lancer_interruptible(
            [sys.executable, "-c", code],
            cwd=tmp_path,
            env=dict(os.environ),
            interrompre=lambda: True,
        )
    assert time.monotonic() - debut < 15 and not temoin.exists()
    fini = gardes.lancer_interruptible(
        [sys.executable, "-c", "print('ok')"],
        cwd=tmp_path,
        env=dict(os.environ),
        interrompre=lambda: False,
    )
    assert fini.returncode == 0 and fini.stdout.strip() == "ok"


def test_une_tache_qu_on_arretait_n_est_pas_a_rattraper(monde, stockage):
    t = ajouter(stockage, "cycle", "X")
    stockage.changer_etat(t.id, Etat.ARRET_DEMANDE, pid=4242)
    hote = _hote(monde, stockage)
    assert hote.demarrer(retenue=True) == []
    assert stockage.tache(t.id).etat is Etat.ARRETEE
    hote.fermer(Fermeture.APRES_COURANTE)
    assert hote.fini.wait(5)
