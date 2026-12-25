"""Le lanceur de lots (`scripts/lot_runs.py`) : garde de la règle « Lots de runs
en fond » de PROJET.md (2026-10-21 : un run figé, 10 h perdues).

Depuis le gestionnaire de tâches (2026-12-18), le lot met ses lignes en file dans
`taches.db` et le SUPERVISEUR les sert : les gardes pures se testent dans
`src/taches/gardes.py`, le lot de bout en bout avec de petits `python -c` lancés
à la place de la CLI (le superviseur lance `python -m src.cli <ligne>` : ici, la
ligne EST le code). Aucune base réelle, aucun processus réel compté comme écrivain.
"""

import importlib.util
import itertools
import os
import shlex
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from src.taches import gardes
from src.taches.modele import Etat, Tache
from src.taches.stockage import Stockage
from src.taches.superviseur import Dependances, Reglages, Superviseur, Verrou
from src.utils.database_backup import SauvegardeImpossible

RACINE = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("lot_runs", RACINE / "scripts" / "lot_runs.py")
lot_runs = importlib.util.module_from_spec(_spec)
sys.modules["lot_runs"] = lot_runs
_spec.loader.exec_module(lot_runs)


class TestLireLot:
    def test_une_ligne_un_run_commentaires_ignores(self):
        texte = '# nuit du 22\n\ncredits "Kanye West"\nstreams "Shurik’n" --no-kworb\n'
        assert gardes.lire_lot(texte) == [
            ["credits", "Kanye West"],
            ["streams", "Shurik’n", "--no-kworb"],
        ]

    def test_le_bom_ne_fait_pas_du_commentaire_un_run(self):
        """2026-11-24 : un lot écrit par PowerShell commençait par un BOM."""
        assert gardes.lire_lot("\ufeff# lot\ncredits Booba --fiches 1\n") == [
            ["credits", "Booba", "--fiches", "1"]
        ]

    def test_nom_de_journal_sans_caractere_interdit(self):
        nom = gardes.nom_de_journal(3, ["streams", "Shurik’n", "--no-kworb"])
        assert nom.startswith("run_0003_streams_Shurik") and nom.endswith(".txt")
        assert not set(nom) & set(' "/\\:*?<>|')


class TestRunsCibles:
    """2026-11-14 : un lot de rattrapage lançait `streams` et `credits` sur
    l'artiste entier pour quelques fiches (~10 h, puis 3 170 pages Genius)."""

    def test_une_etape_d_artiste_entier_est_refusee(self):
        runs = gardes.lire_lot(
            'credits "Kanye West"\nstreams Booba --fiches 1,2\n'
            'disco SCH --maj\ncycle "IAM" --genius-id 1770\n'
        )
        assert lot_runs.runs_non_cibles(runs) == ["credits Kanye West"]

    def test_une_liste_de_fiches_vide_n_est_pas_ciblee(self):
        runs = [["streams", "A", "--fiches", ""], ["credits", "B", "--fiches"]]
        assert lot_runs.runs_non_cibles(runs) == ["streams A --fiches ", "credits B --fiches"]

    def test_albums_seuls_est_cible(self):
        assert lot_runs.runs_non_cibles([["credits", "IAM", "--albums-seuls"]]) == []

    def test_la_marque_rend_l_artiste_entier_voulu_et_part_avant_l_appel(self):
        run = ["streams", "Booba", "--artiste-entier"]
        assert lot_runs.runs_non_cibles([run]) == []
        assert gardes.sans_marque(run) == ["streams", "Booba"]

    def test_le_lot_entier_est_refuse_avant_de_figer(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(lot_runs, "RACINE", tmp_path)
        lot = tmp_path / "lot.txt"
        lot.write_text("streams Booba\n", encoding="utf-8")
        dep = Dependances(figer=lambda *a: pytest.fail("ne doit pas figer"))
        assert lot_runs.main([str(lot)], dep=dep) == 5
        assert "streams Booba" in capsys.readouterr().out
        assert not (tmp_path / "data" / "taches.db").exists()


class TestSourcesMuettes:
    """2026-12-15 : une source muette se nomme au journal du LOT, sous le run."""

    def test_les_lignes_du_run_sans_couleur_ni_doublon(self, tmp_path):
        journal = tmp_path / "run.txt"
        ligne = "🔇 Source muette : Spotify — 29 appels, aucune réponse (parse ×29)"
        journal.write_text(
            f"\x1b[33m{ligne}\x1b[0m\nautre\n\x1b[33m{ligne}\x1b[0m\n", encoding="utf-8"
        )
        assert gardes.sources_muettes_du_run(journal) == [ligne]

    def test_une_voie_a_l_essai_aussi(self, tmp_path):
        journal = tmp_path / "run.txt"
        ligne = "🔇 Source muette (à l'essai, étape non touchée) : Deezer, piste — 12 appels"
        journal.write_text(f"\x1b[33m{ligne}\x1b[0m\n", encoding="utf-8")
        assert gardes.sources_muettes_du_run(journal) == [ligne]

    def test_un_journal_absent_ne_dit_rien(self, tmp_path):
        assert gardes.sources_muettes_du_run(tmp_path / "absent.txt") == []


class TestVerdict:
    def test_un_run_qui_bouge_continue(self):
        assert gardes.verdict(1000, debut=0, derniere_activite=990, delai_s=7200, gel_s=60) is None

    def test_plus_rien_ne_bouge_est_fige(self):
        assert (
            gardes.verdict(1000, debut=0, derniere_activite=900, delai_s=7200, gel_s=60) == "figé"
        )

    def test_une_activite_d_avant_le_run_ne_compte_pas(self):
        """Le gel se compte depuis le début du run, pas depuis une vieille écriture."""
        assert gardes.verdict(30, debut=0, derniere_activite=-500, delai_s=7200, gel_s=60) is None

    def test_le_delai_passe_avant_le_gel(self):
        assert (
            gardes.verdict(8000, debut=0, derniere_activite=7999, delai_s=7200, gel_s=60) == "délai"
        )


def test_meme_commande_reconnait_le_lanceur_du_venv():
    app = ["C:/venv/Scripts/python.exe", "-m", "src.gui_qt"]
    assert gardes.meme_commande(app, ["C:/Python313/python.exe", "-m", "src.gui_qt"])
    assert not gardes.meme_commande(["powershell.exe", "-m", "src.gui_qt"], app)
    assert not gardes.meme_commande(["python.exe", "-m", "src.cli", "disco", "X"], app)


def test_autres_ecrivains():
    vus = [
        (1, "python -m src.cli credits Booba"),
        (2, "python scripts/lot_runs.py lot.txt"),
        (3, "python -m src.gui_qt"),
        (4, "python -m pytest"),
        (5, "python -m src.cli streams Isha"),
    ]
    assert gardes.autres_ecrivains(vus, exclus={5}) == [1, 3]


def test_consulter_la_file_n_est_pas_ecrire():
    """2026-12-24 : un `taches liste` en terminal retardait la file de l'app."""
    vus = [(1, "python -m src.cli taches liste"), (2, "python -m src.cli taches servir")]
    assert gardes.autres_ecrivains(vus, exclus=set()) == []


def test_l_attente_nomme_ce_qui_ecrit():
    """« PID [22900, 27108…] » n'apprenait rien ; le lanceur du venv comptait double."""
    run = r"C:\venv\Scripts\python.exe -m src.cli streams Laylow --fiches 36281"
    script = r"C:\venv\Scripts\python.exe scripts\passe.py --apply"
    vus = [(1, run), (2, run), (3, script), (4, "python -m src.gui_qt"), (5, "python autre.py")]
    assert gardes.decrire(vus, [1, 2, 3, 4]) == (
        "streams Laylow --fiches 36281 (PID 1), passe.py --apply (PID 3), src.gui_qt (PID 4)"
    )
    assert len(gardes.decrire([(1, run + "," * 200)], [1])) < 80


def test_seul_un_python_est_un_ecrivain():
    """2026-10-29 : deux bash dont la commande citait « src.cli » ont arrêté le lot."""
    assert gardes.est_python([r"C:\proj\venv\Scripts\python.exe", "-m", "src.cli"])
    assert gardes.est_python(["/usr/bin/python3", "-m", "src.cli"])
    assert not gardes.est_python([r"C:\Program Files\Git\bin\bash.exe", "-c", "grep src.cli"])
    assert not gardes.est_python([])


# ── Le lot de bout en bout : la ligne du lot est un `python -c` ──


def _lancer_python_c(lances: list | None = None):
    """Le `lancer` du superviseur : `python -m src.cli <code>` devient
    `python -c <code>` ; la fin de run, `pass`."""

    def lancer(cmd, cwd, env, sortie):
        code = "pass" if cmd[3] == "fin-de-run" else cmd[3]
        if lances is not None:
            lances.append((code, Path(cwd), Path(cwd).exists(), dict(env)))
        return subprocess.Popen(
            [sys.executable, "-c", code], cwd=cwd, env=env, stdout=sortie, stderr=subprocess.STDOUT
        )

    return lancer


def _dep(**kw) -> Dependances:
    base = {
        "lancer": _lancer_python_c(),
        "processus": lambda: [],
        "controler": lambda *_: None,
        "sauvegarder": lambda racine, recente_s: None,
        "anti_veille": lambda actif: None,
        "navigateur": lambda: None,
    }
    return Dependances(**{**base, **kw})


def _lot(tmp_path, codes, *options, dep=None, monkeypatch):
    """Un lot de `python -c` sur le code vivant d'un « dépôt » temporaire."""
    depot = tmp_path / "depot"
    (depot / "data" / "brut").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(lot_runs, "RACINE", depot)
    monkeypatch.setattr(sys.stdout, "reconfigure", lambda **_: None, raising=False)
    lot = tmp_path / "lot.txt"
    lot.write_text("".join(shlex.quote(c) + "\n" for c in codes), encoding="utf-8")
    sortie = tmp_path / "sortie"
    argv = [str(lot), "--code", str(depot), "--sortie", str(sortie), *options]
    code = lot_runs.main(argv, dep=dep or _dep(), intervalle_s=0.1)
    journal = (sortie / "lot.log").read_text(encoding="utf-8") if sortie.exists() else ""
    return code, journal, Stockage(depot / "data" / "taches.db")


def test_le_lot_passe_par_la_file_et_finit_une_seule_fois(tmp_path, monkeypatch):
    lances = []
    code, journal, stockage = _lot(
        tmp_path,
        ["print('a')", "print('b')"],
        dep=_dep(lancer=_lancer_python_c(lances)),
        monkeypatch=monkeypatch,
    )
    assert code == 0
    assert [c for c, *_ in lances] == ["print('a')", "print('b')", "pass"]  # fin de run : une
    assert journal.count("FIN (ok") == 3 and "LOT TERMINÉ" in journal
    assert {t.etat for t in stockage.lister()} == {Etat.OK}


def test_un_run_fige_est_tue_et_le_lot_continue(tmp_path, monkeypatch):
    """Horloge et activité injectées : le premier run ne bouge plus jamais, le
    second est toujours actif, quel que soit le temps qu'il met à démarrer."""
    temps = itertools.count(0, 100)  # chaque lecture de l'horloge : 100 s de plus

    def activite(data, journal):
        return 0.0 if "time" in journal.name else float("inf")

    code, journal, _ = _lot(
        tmp_path,
        ["import time; time.sleep(60)", "print('suivant')"],
        "--gel",
        "0.01",
        dep=_dep(horloge=lambda: next(temps), activite=activite),
        monkeypatch=monkeypatch,
    )
    assert code == 1
    assert "FIN (figé" in journal and "FIN (ok, " in journal.split("FIN (figé")[1]


def test_un_run_hors_delai_est_tue(tmp_path, monkeypatch):
    code_run = "import time; [(print('vivant', flush=True), time.sleep(0.1)) for _ in range(600)]"
    code, journal, _ = _lot(tmp_path, [code_run], "--delai", "0.02", monkeypatch=monkeypatch)
    assert code == 1 and "FIN (délai" in journal


def test_arreter_si_fige(tmp_path, monkeypatch):
    temps = itertools.count(0, 100)
    lances = []
    code, journal, stockage = _lot(
        tmp_path,
        ["import time; time.sleep(60)", "print('jamais')"],
        "--gel",
        "0.01",
        "--arreter-si-fige",
        dep=_dep(
            horloge=lambda: next(temps),
            activite=lambda data, journal: 0.0,
            lancer=_lancer_python_c(lances),
        ),
        monkeypatch=monkeypatch,
    )
    assert code == 1 and "--arreter-si-fige" in journal
    assert "print('jamais')" not in [c for c, *_ in lances]
    assert Etat.ANNULEE in {t.etat for t in stockage.lister()}


def test_un_code_de_sortie_non_nul_est_un_echec(tmp_path, monkeypatch):
    code, journal, _ = _lot(
        tmp_path, ["import sys; sys.exit(2)", "print('ok')"], monkeypatch=monkeypatch
    )
    assert code == 1 and "FIN (code 2" in journal and "FIN (ok" in journal


def test_un_autre_ecrivain_arrete_le_lot_avant_de_lancer(tmp_path, monkeypatch):
    lances = []
    dep = _dep(
        processus=lambda: [(424242, "python -m src.cli credits Booba")],
        lancer=_lancer_python_c(lances),
    )
    code, _, stockage = _lot(tmp_path, ["print('rien')"], dep=dep, monkeypatch=monkeypatch)
    assert code == 3 and not lances and stockage.lister() == []


def test_un_superviseur_deja_lance_recoit_le_lot(tmp_path, monkeypatch):
    """La GUI (ou `taches servir`) tient le verrou : le lot rejoint sa file."""
    depot = tmp_path / "depot"
    (depot / "data").mkdir(parents=True)
    lances = []
    with Verrou(depot / "data" / "taches.db"):
        code, journal, stockage = _lot(
            tmp_path,
            ["print('a')"],
            dep=_dep(lancer=_lancer_python_c(lances)),
            monkeypatch=monkeypatch,
        )
    assert code == 0 and not lances and journal == ""
    assert [t.etat for t in stockage.lister()] == [Etat.EN_ATTENTE]


class TestFichierDArret:
    """Sans lui, arrêter un lot demandait une sentinelle posée au bon moment (2026-11-04)."""

    RUNS = [["streams", "Sheldon"], ["certifs", "search", "Sheldon"], ["artiste", "add", "Logic"]]

    def _raison(self, tmp_path, contenu, n):
        fichier = tmp_path / "ARRET"
        fichier.write_bytes(contenu)
        return gardes.arret_demande(fichier, self.RUNS, n)

    def test_sans_fichier_le_lot_continue(self, tmp_path):
        assert gardes.arret_demande(tmp_path / "ARRET", self.RUNS, 1) is None

    def test_vide_arrete_avant_le_prochain_run(self, tmp_path):
        assert self._raison(tmp_path, b"", 1) == "demandé"

    def test_une_ligne_du_lot_est_la_derniere_lancee(self, tmp_path):
        ligne = b"certifs search Sheldon\n"
        assert self._raison(tmp_path, ligne, 2) is None
        assert "certifs search Sheldon" in self._raison(tmp_path, ligne, 3)

    def test_une_ligne_ecrite_par_powershell(self, tmp_path):
        """Fin de ligne CRLF et BOM UTF-8, ce que produit `>` sous PowerShell."""
        assert self._raison(tmp_path, "\ufeffcertifs search Sheldon\r\n".encode(), 2) is None

    def test_une_ligne_hors_du_lot_arrete(self, tmp_path):
        """« certifs Sheldon » pour « certifs search Sheldon » : Logic ne doit pas partir."""
        assert "pas dans le lot" in self._raison(tmp_path, b"certifs Sheldon", 1)

    def test_un_fichier_illisible_arrete(self, tmp_path):
        assert "illisible" in self._raison(tmp_path, "certifs".encode("utf-16"), 1)
        assert "illisible" in self._raison(tmp_path, b'certifs "sans fin', 1)

    def test_le_run_en_cours_va_au_bout_et_le_suivant_ne_part_pas(self, tmp_path, monkeypatch):
        arret = (tmp_path / "sortie" / "ARRET").as_posix()
        lances = []
        code, journal, stockage = _lot(
            tmp_path,
            [f"open({arret!r}, 'w').close()", "print('jamais')"],
            dep=_dep(lancer=_lancer_python_c(lances)),
            monkeypatch=monkeypatch,
        )
        assert "print('jamais')" not in [c for c, *_ in lances]
        assert "1 tâche(s) laissée(s) en file" in journal
        assert "FIN (ok, 0 min) : fin-de-run" in journal  # la fin du lot se fait
        etats = sorted(t.etat.value for t in stockage.lister())
        assert etats == ["annulee", "ok", "ok"]
        assert code == 1  # une ligne du lot n'est pas passée


class TestCodeRefuse:
    """Un worktree neuf a son propre `data/`, sans la base (2026-11-04)."""

    def _jonction(self, cible, lien):
        if sys.platform == "win32":
            import _winapi

            _winapi.CreateJunction(str(cible), str(lien))
        else:
            lien.symlink_to(cible, target_is_directory=True)

    def test_le_depot_lui_meme_est_accepte(self, tmp_path):
        assert gardes.refus_du_code(tmp_path, tmp_path) is None

    def test_un_vrai_dossier_data_est_refuse(self, tmp_path):
        depot, fige = tmp_path / "depot", tmp_path / "fige"
        (depot / "data").mkdir(parents=True)
        (fige / "data").mkdir(parents=True)
        assert "autre base" in gardes.refus_du_code(fige, depot)

    def test_une_jonction_vers_le_data_du_depot_est_acceptee(self, tmp_path):
        depot, fige = tmp_path / "depot", tmp_path / "fige"
        (depot / "data").mkdir(parents=True)
        fige.mkdir()
        self._jonction(depot / "data", fige / "data")
        try:
            assert gardes.refus_du_code(fige, depot) is None
        finally:
            (fige / "data").rmdir() if sys.platform == "win32" else (fige / "data").unlink()

    def test_le_env_du_depot_est_exige(self, tmp_path):
        depot, fige = tmp_path / "depot", tmp_path / "fige"
        (depot / "data").mkdir(parents=True)
        (depot / ".env").write_text("X=1\n", encoding="utf-8")
        fige.mkdir()
        self._jonction(depot / "data", fige / "data")
        try:
            assert ".env" in gardes.refus_du_code(fige, depot)
            (fige / ".env").write_text("X=1\n", encoding="utf-8")
            assert gardes.refus_du_code(fige, depot) is None
        finally:
            (fige / "data").rmdir() if sys.platform == "win32" else (fige / "data").unlink()

    def test_une_jonction_vers_ailleurs_est_refusee(self, tmp_path):
        depot, fige = tmp_path / "depot", tmp_path / "fige"
        (depot / "data").mkdir(parents=True)
        (tmp_path / "autre").mkdir()
        fige.mkdir()
        self._jonction(tmp_path / "autre", fige / "data")
        try:
            assert gardes.refus_du_code(fige, depot)
        finally:
            (fige / "data").rmdir() if sys.platform == "win32" else (fige / "data").unlink()

    def test_le_lot_refuse_ne_lance_rien(self, tmp_path, monkeypatch, capsys):
        depot, fige = tmp_path / "depot", tmp_path / "fige"
        (depot / "data").mkdir(parents=True)
        (fige / "data").mkdir(parents=True)
        lot = tmp_path / "lot.txt"
        lot.write_text("credits Booba --fiches 1\n", encoding="utf-8")
        monkeypatch.setattr(lot_runs, "RACINE", depot)
        monkeypatch.setattr(sys.stdout, "reconfigure", lambda **_: None, raising=False)
        lances = []
        dep = _dep(lancer=_lancer_python_c(lances))
        assert lot_runs.main([str(lot), "--code", str(fige)], dep=dep, intervalle_s=0.1) == 2
        assert not lances and "autre base" in capsys.readouterr().out
        # La ligne n'est pas restée en file pour un prochain superviseur.
        assert [t.etat for t in Stockage(depot / "data" / "taches.db").lister()] == [Etat.ANNULEE]


def test_la_base_du_lot_est_sauvegardee(tmp_path):
    import sqlite3

    (tmp_path / "data").mkdir()
    base = tmp_path / "data" / "music_credits.db"
    assert gardes.sauvegarder_avant_lot(tmp_path) is None  # pas de base : rien à protéger
    base.write_bytes(b"pas une base" * 100)
    with pytest.raises(SauvegardeImpossible, match="impossible"):
        gardes.sauvegarder_avant_lot(tmp_path)
    base.unlink()
    conn = sqlite3.connect(base)
    conn.execute("CREATE TABLE artists (id INTEGER)")
    conn.commit()
    conn.close()
    copie = gardes.sauvegarder_avant_lot(tmp_path, recente_s=3600)
    copies = [f.name for f in (tmp_path / "data" / "backups").glob("backup_before_lot_*.db.zst")]
    assert copies == [copie]
    # L'app : une copie récente suffit ; un lot en veut toujours une à lui.
    assert gardes.sauvegarder_avant_lot(tmp_path, recente_s=3600) is None
    assert gardes.sauvegarder_avant_lot(tmp_path)


def _depot_git(tmp_path):
    """Un petit dépôt : un module, un fichier suivi sous `data/`, la « base » et
    un `.env` non suivis."""
    depot = tmp_path / "depot"
    (depot / "src").mkdir(parents=True)
    (depot / "data" / "brut").mkdir(parents=True)
    (depot / "src" / "module.py").write_text("VERSION = 1\n", encoding="utf-8")
    (depot / "data" / "suivi.json").write_text("{}", encoding="utf-8")
    (depot / ".gitignore").write_text(
        ".env\n.claude/\ndata/*.db*\ndata/*.lock\ndata/logs/\n", encoding="utf-8"
    )
    (depot / ".env").write_text("CLE=x\n", encoding="utf-8")
    (depot / "data" / "music_credits.db").write_bytes(b"base")

    def git(*args):
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t.invalid", *args],
            cwd=depot,
            check=True,
            capture_output=True,
        )

    git("init", "-q")
    git("add", "src/module.py", "data/suivi.json", ".gitignore")
    git("commit", "-q", "-m", "init")
    return depot, git


class TestCodeFige:
    """2026-11-11 : `hors-du-disque` fusionné dans `main` en plein run d'Aketo ; le
    correcteur et l'audit, importés paresseusement, ont lu un code à moitié neuf.
    Le lot fige désormais son code d'office."""

    def test_le_code_fige_ne_suit_pas_une_fusion(self, tmp_path):
        depot, git = _depot_git(tmp_path)
        fige, commit = gardes.figer_le_code(depot, "lot-essai")
        try:
            (depot / "src" / "module.py").write_text("VERSION = 2\n", encoding="utf-8")
            git("commit", "-q", "-am", "fusion")
            assert (fige / "src" / "module.py").read_text(encoding="utf-8") == "VERSION = 1\n"
            assert len(commit) == 40
            assert gardes.refus_du_code(fige, depot) is None  # data en jonction, .env copié
            assert (fige / "data" / "music_credits.db").read_bytes() == b"base"
        finally:
            assert gardes.retirer_le_code_fige(depot, fige) is None

    def test_le_retrait_garde_le_vrai_data(self, tmp_path):
        depot, _ = _depot_git(tmp_path)
        fige, _ = gardes.figer_le_code(depot, "lot-essai")
        assert gardes.retirer_le_code_fige(depot, fige) is None
        assert not fige.exists()
        assert (depot / "data" / "music_credits.db").read_bytes() == b"base"
        assert (depot / "data" / "suivi.json").exists()

    def test_le_non_commite_est_signale(self, tmp_path):
        depot, _ = _depot_git(tmp_path)
        assert gardes.modifications_hors_du_fige(depot) == []
        (depot / "src" / "module.py").write_text("VERSION = 3\n", encoding="utf-8")
        assert gardes.modifications_hors_du_fige(depot) == ["src/module.py"]

    def _main(self, depot, tmp_path, monkeypatch, *options, dep):
        lot = tmp_path / "lot.txt"
        lot.write_text("\"print('a')\"\n", encoding="utf-8")
        monkeypatch.setattr(lot_runs, "RACINE", depot)
        monkeypatch.setattr(sys.stdout, "reconfigure", lambda **_: None, raising=False)
        argv = [str(lot), "--sortie", str(tmp_path / "s"), *options]
        return lot_runs.main(argv, dep=dep, intervalle_s=0.1)

    def test_le_lot_ne_part_pas_sans_sauvegarde(self, tmp_path, monkeypatch, capsys):
        """2026-12-22 : `identite` fusionne des fiches sans copie à elle."""
        depot, _ = _depot_git(tmp_path)
        lances = []

        def ratee(racine, recente_s):
            raise SauvegardeImpossible("disque trop plein")

        dep = _dep(lancer=_lancer_python_c(lances), sauvegarder=ratee)
        assert self._main(depot, tmp_path, monkeypatch, dep=dep) == 2 and not lances
        assert "disque trop plein" in capsys.readouterr().out
        assert not list((depot / gardes.DOSSIER_FIGES).glob("*"))  # le code figé est retiré

    def test_le_fige_d_une_session_tuee_part_au_lot_suivant(self, tmp_path, monkeypatch):
        """Revue du 2026-12-25 (R8) : sa jonction menait encore au vrai `data/`."""
        depot, git = _depot_git(tmp_path)
        orphelin, _ = gardes.figer_le_code(depot, "lot-20261201_030000")
        git("worktree", "add", "-b", "lot-a-moi", ".claude/worktrees/lot-a-moi")
        dep = _dep(processus=lambda: [(999_999, "python -m src.cli streams Laylow")])
        sup = Superviseur(Stockage(depot / "data" / "taches.db"), Reglages(depot), dep)
        sup.sortie = tmp_path
        sup._retirer_les_figes_abandonnes()
        assert orphelin.exists()  # un run de cette session tourne peut-être encore dedans
        assert self._main(depot, tmp_path, monkeypatch, dep=_dep()) == 0
        assert not orphelin.exists() and (depot / ".claude/worktrees/lot-a-moi").exists()
        assert (depot / "data" / "music_credits.db").read_bytes() == b"base"
        assert "interrompue" in (tmp_path / "s" / "lot.log").read_text(encoding="utf-8")

    def test_le_lot_tourne_sur_le_fige_et_le_retire(self, tmp_path, monkeypatch):
        depot, _ = _depot_git(tmp_path)
        lances, sauvees = [], []
        dep = _dep(
            lancer=_lancer_python_c(lances), sauvegarder=lambda *a: sauvees.append(a) or "copie"
        )
        assert self._main(depot, tmp_path, monkeypatch, dep=dep) == 0
        assert sauvees == [(depot, 0.0)]  # une fois, avant le premier run
        assert "SAUVEGARDE : copie" in (tmp_path / "s" / "lot.log").read_text(encoding="utf-8")
        _, cwd, existait, _ = lances[0]
        assert existait and cwd.parent == depot / gardes.DOSSIER_FIGES
        assert "figé au commit" in (tmp_path / "s" / "lot.log").read_text(encoding="utf-8")
        assert not cwd.exists()  # retiré à la fin
        assert (depot / "data" / "music_credits.db").read_bytes() == b"base"

    def test_le_fige_est_retire_meme_si_le_lot_tombe(self, tmp_path, monkeypatch):
        depot, _ = _depot_git(tmp_path)
        vus = []

        def lancer(cmd, cwd, env, sortie):
            vus.append(Path(cwd))
            raise KeyboardInterrupt

        with pytest.raises(KeyboardInterrupt):
            self._main(depot, tmp_path, monkeypatch, dep=_dep(lancer=lancer))
        assert vus and not vus[0].exists()
        assert (depot / "data" / "music_credits.db").read_bytes() == b"base"

    def test_code_point_lance_le_code_vivant(self, tmp_path, monkeypatch):
        depot, _ = _depot_git(tmp_path)
        monkeypatch.chdir(depot)
        lances = []
        dep = _dep(lancer=_lancer_python_c(lances))
        assert self._main(depot, tmp_path, monkeypatch, "--code", ".", dep=dep) == 0
        assert lances[0][1] == depot.resolve()
        assert "le code vivant du dépôt" in (tmp_path / "s" / "lot.log").read_text("utf-8")
        assert not (depot / gardes.DOSSIER_FIGES).exists()


def test_un_run_tue_qui_traine_n_est_pas_un_autre_ecrivain(tmp_path, monkeypatch):
    """« streams Django » (2026-10-30) : tué pendant une copie calée vers le
    disque externe, le processus traînait encore et le lot s'arrêtait (code 3)."""
    temps = itertools.count(0, 100)
    traine = []

    def tuer(pid):
        gardes.tuer_arbre(pid)
        traine.append((424242, "python -m src.cli streams Django"))
        return {424242}

    lances = []
    code, journal, _ = _lot(
        tmp_path,
        ["import time; time.sleep(60)", "print('suivant')"],
        "--gel",
        "0.01",
        dep=_dep(
            horloge=lambda: next(temps),
            activite=lambda data, journal: 0.0 if "time" in journal.name else float("inf"),
            processus=lambda: list(traine),
            tuer=tuer,
            lancer=_lancer_python_c(lances),
        ),
        monkeypatch=monkeypatch,
    )
    assert "print('suivant')" in [c for c, *_ in lances] and "FIN (figé" in journal


def test_un_lot_borne_la_fenetre_cloudflare(tmp_path, monkeypatch):
    """Personne devant l'écran : un défi non levé ne doit pas figer le run."""
    monkeypatch.delenv("FENETRE_VISIBLE_MAX_S", raising=False)
    lances = []
    _lot(tmp_path, ["pass"], dep=_dep(lancer=_lancer_python_c(lances)), monkeypatch=monkeypatch)
    assert lances[0][3]["FENETRE_VISIBLE_MAX_S"] == str(gardes.FENETRE_VISIBLE_MAX_S)


def test_qui_reste_devant_leve_la_limite(tmp_path, monkeypatch):
    monkeypatch.setenv("FENETRE_VISIBLE_MAX_S", "0")
    lances = []
    _lot(tmp_path, ["pass"], dep=_dep(lancer=_lancer_python_c(lances)), monkeypatch=monkeypatch)
    assert lances[0][3]["FENETRE_VISIBLE_MAX_S"] == "0"


class TestVerdictsAJour:
    """Avant le lot, `rematerialiser.py` à blanc ne doit rien changer : sinon une
    règle de verdict fusionnée sans recalcul fait monter `colonne_verdict` à
    chaque run (LD2, 2026-11-11 : +16 sur 8 artistes)."""

    @staticmethod
    def _lancer(sortie, code=0):
        def lancer(cmd, **kw):
            assert cmd[-1] == "scripts/rematerialiser.py" and "--apply" not in cmd
            return subprocess.CompletedProcess(cmd, code, stdout=sortie)

        return lancer

    def test_rien_a_rematerialiser_le_lot_part(self, tmp_path):
        sortie = "0 fiche(s) changent : {}\n(à blanc — relancer avec --apply pour écrire)\n"
        assert gardes.controler_verdicts(tmp_path, None, lancer=self._lancer(sortie)) is None

    def test_des_fiches_a_rematerialiser_refusent_le_lot(self, tmp_path):
        sortie = "8 fiche(s) changent : {'lyrics_synced': 8, 'lyrics_synced_source': 8}\n"
        raison = gardes.controler_verdicts(tmp_path, None, lancer=self._lancer(sortie))
        assert raison.startswith("8 fiche(s) changent") and "--apply" in raison

    def test_les_seuls_artistes_du_lot(self, tmp_path):
        vus = []

        def lancer(cmd, **kw):
            vus.append(cmd[1:])
            return subprocess.CompletedProcess(cmd, 0, stdout="0 fiche(s) changent : {}\n")

        assert gardes.controler_verdicts(tmp_path, ["A2H", "Sniper"], lancer=lancer) is None
        assert vus == [["scripts/rematerialiser.py", "--artiste", "A2H", "--artiste", "Sniper"]]

    def test_un_controle_qui_n_a_pas_eu_lieu_refuse(self, tmp_path):
        raison = gardes.controler_verdicts(
            tmp_path, None, lancer=self._lancer("Traceback…", code=1)
        )
        assert raison and "impossible" in raison

    def test_lecture_de_la_sortie(self):
        assert gardes.fiches_a_rematerialiser("[log]\n12 fiche(s) changent : {}") == 12
        assert gardes.fiches_a_rematerialiser("") is None

    def test_des_verdicts_en_retard_refusent_le_lot(self, tmp_path, monkeypatch):
        lances = []
        dep = _dep(controler=lambda *_: "3 fiche(s) changent", lancer=_lancer_python_c(lances))
        code, journal, _ = _lot(tmp_path, ["print('a')"], dep=dep, monkeypatch=monkeypatch)
        assert code == 4 and not lances and "3 fiche(s) changent" in journal


def _joindre(cible, lien):
    cible.mkdir(parents=True, exist_ok=True)
    gardes._creer_jonction(cible, lien)


def _disjoindre(lien):
    os.rmdir(lien) if sys.platform == "win32" else lien.unlink()


class TestUnScriptDuLotLitLeCodeDuLot:
    """`python <script>.py` met le dossier du script en tête du chemin : `import
    src` tombait sur le dépôt principal, installé en `-e` (contrôle des verdicts,
    mises à jour de certifs ; revue du 2026-12-22, H1)."""

    @staticmethod
    def _code(tmp_path):
        code = tmp_path / "fige"
        (code / "src").mkdir(parents=True)
        (code / "scripts").mkdir()
        (code / "src" / "__init__.py").write_text("N = 7\n", encoding="utf-8")
        return code

    def test_un_run_et_ses_sous_processus(self, tmp_path):
        code = self._code(tmp_path)
        vu = tmp_path / "vu.txt"
        (code / "scripts" / "petit.py").write_text(
            f"import pathlib, src\npathlib.Path({str(vu)!r}).write_text(src.__file__)\n",
            encoding="utf-8",
        )
        (code / "scripts" / "run.py").write_text(
            "import subprocess, sys\nsubprocess.run([sys.executable, 'scripts/petit.py'])\n",
            encoding="utf-8",
        )
        depot = tmp_path / "depot"
        stockage = Stockage(depot / "data" / "taches.db")
        stockage.ajouter(Tache(args=("scripts/run.py",), titre="run"))

        def lancer(cmd, cwd, env, sortie):
            script = "import sys" if cmd[3] == "fin-de-run" else None
            args = ["-c", script] if script else [cmd[3]]
            return subprocess.Popen([sys.executable, *args], cwd=cwd, env=env, stdout=sortie)

        dep = _dep(lancer=lancer, figer=lambda *a: (code, "a" * 40), hors_du_fige=lambda racine: [])
        dep.retirer = lambda *a: None
        _joindre(depot / "data", code / "data")
        try:
            Superviseur(stockage, Reglages(racine=depot, intervalle_s=0.1), dep).servir(
                jusqu_a_vide=True
            )
        finally:
            _disjoindre(code / "data")
        assert {t.etat for t in stockage.lister()} == {Etat.OK}
        assert Path(vu.read_text()).resolve().is_relative_to(code.resolve())

    def test_le_controle_des_verdicts(self, tmp_path):
        code = self._code(tmp_path)
        (code / "scripts" / "rematerialiser.py").write_text(
            "import src\nprint(f'{src.N} fiche(s) changent : ici')\n", encoding="utf-8"
        )
        assert gardes.controler_verdicts(code).startswith("7 fiche(s) changent")

    def test_un_chemin_deja_pose_reste_derriere(self, tmp_path, monkeypatch):
        monkeypatch.setenv("PYTHONPATH", "ailleurs")
        chemins = gardes.environnement_du_code(tmp_path)["PYTHONPATH"].split(os.pathsep)
        assert chemins == [str(tmp_path.resolve()), "ailleurs"]


def test_un_run_deja_mene_au_bout_est_signale(tmp_path):
    dossier = tmp_path / "20261220_010000"
    dossier.mkdir()
    (dossier / "lot.log").write_text(
        "=== 2026-12-20 01:10:00 FIN (ok, 9 min) : credits A --fiches 1\n"
        "=== 2026-12-20 02:10:00 FIN (code 4, 9 min) : enrich A --fiches 1\n"
        "=== 2026-12-20 03:10:00 FIN (code 2, 9 min) : streams A --fiches 1\n"
        "=== 2026-12-01 03:10:00 FIN (ok, 9 min) : disco A\n",
        encoding="utf-8",
    )
    runs = [
        ["credits", "A", "--fiches", "1"],
        ["enrich", "A", "--fiches", "1"],
        ["streams", "A", "--fiches", "1"],
        ["disco", "A"],
        ["credits", "A", "--fiches", "2"],
    ]
    assert gardes.deja_passes(runs, tmp_path, datetime(2026, 12, 10)) == [
        "2026-12-20 01:10 : credits A --fiches 1",
        "2026-12-20 02:10 : enrich A --fiches 1",
    ]
    avis = gardes.avis_deja_passes(runs, tmp_path, datetime(2026, 12, 21))
    assert "2 run(s) déjà mené(s) au bout" in avis[0] and len(avis) == 3
    assert gardes.avis_deja_passes(runs[-1:], tmp_path, datetime(2026, 12, 21)) == []


def test_le_lot_dit_ce_qui_a_deja_tourne(tmp_path, monkeypatch, capsys):
    _lot(tmp_path, ["print('a')"], monkeypatch=monkeypatch)
    lots = tmp_path / "depot" / "data" / "logs" / "lots" / "20261220_010000"
    lots.mkdir(parents=True)
    (tmp_path / "sortie" / "lot.log").replace(lots / "lot.log")
    assert "déjà mené" not in capsys.readouterr().out
    _lot(tmp_path, ["print('a')"], monkeypatch=monkeypatch)
    assert "1 run(s) déjà mené(s) au bout" in capsys.readouterr().out
