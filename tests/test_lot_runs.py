"""Le lanceur de lots (`scripts/lot_runs.py`) : garde de la règle « Lots de runs
en fond » de PROJET.md (2026-10-21 : un run figé, 10 h perdues). Les runs des
tests sont de petits `python -c`, jamais la CLI ; aucune base réelle."""

import importlib.util
import itertools
import os
import sys
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("lot_runs", RACINE / "scripts" / "lot_runs.py")
lot_runs = importlib.util.module_from_spec(_spec)
sys.modules["lot_runs"] = lot_runs  # ses dataclasses relisent leur module
_spec.loader.exec_module(lot_runs)


class TestLireLot:
    def test_une_ligne_un_run_commentaires_ignores(self):
        texte = '# nuit du 22\n\ncredits "Kanye West"\nstreams "Shurik’n" --no-kworb\n'
        assert lot_runs.lire_lot(texte) == [
            ["credits", "Kanye West"],
            ["streams", "Shurik’n", "--no-kworb"],
        ]

    def test_le_bom_ne_fait_pas_du_commentaire_un_run(self):
        """2026-11-24 : un lot écrit par PowerShell commençait par un BOM."""
        assert lot_runs.lire_lot("﻿# lot\ncredits Booba --fiches 1\n") == [
            ["credits", "Booba", "--fiches", "1"]
        ]

    def test_nom_de_journal_sans_caractere_interdit(self):
        nom = lot_runs.nom_de_journal(3, ["streams", "Shurik’n", "--no-kworb"])
        assert nom.startswith("run_03_streams_Shurik") and nom.endswith(".txt")
        assert not set(nom) & set(' "/\\:*?<>|')


class TestRunsCibles:
    """2026-11-14 : un lot de rattrapage lançait `streams` et `credits` sur
    l'artiste entier pour quelques fiches (~10 h, puis 3 170 pages Genius)."""

    def test_une_etape_d_artiste_entier_est_refusee(self):
        runs = lot_runs.lire_lot(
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
        assert lot_runs.sans_marque(run) == ["streams", "Booba"]

    def test_le_lot_entier_est_refuse_avant_de_figer(self, tmp_path, monkeypatch, capsys):
        lot = tmp_path / "lot.txt"
        lot.write_text("streams Booba\n", encoding="utf-8")
        monkeypatch.setattr(sys, "argv", ["lot_runs.py", str(lot)])
        monkeypatch.setattr(lot_runs, "figer_le_code", lambda *a: pytest.fail("ne doit pas figer"))
        assert lot_runs.main() == 5
        assert "streams Booba" in capsys.readouterr().out


class TestSourcesMuettes:
    """2026-12-15 : une source muette se nomme au journal du LOT, sous le run."""

    def test_les_lignes_du_run_sans_couleur_ni_doublon(self, tmp_path):
        journal = tmp_path / "run.txt"
        ligne = "🔇 Source muette : Spotify — 29 appels, aucune réponse (parse ×29)"
        journal.write_text(
            f"\x1b[33m{ligne}\x1b[0m\nautre\n\x1b[33m{ligne}\x1b[0m\n", encoding="utf-8"
        )
        assert lot_runs.sources_muettes_du_run(journal) == [ligne]

    def test_une_voie_a_l_essai_aussi(self, tmp_path):
        journal = tmp_path / "run.txt"
        ligne = "🔇 Source muette (à l'essai, étape non touchée) : Deezer, piste — 12 appels"
        journal.write_text(f"\x1b[33m{ligne}\x1b[0m\n", encoding="utf-8")
        assert lot_runs.sources_muettes_du_run(journal) == [ligne]

    def test_un_journal_absent_ne_dit_rien(self, tmp_path):
        assert lot_runs.sources_muettes_du_run(tmp_path / "absent.txt") == []


class TestVerdict:
    def test_un_run_qui_bouge_continue(self):
        assert (
            lot_runs.verdict(1000, debut=0, derniere_activite=990, delai_s=7200, gel_s=60) is None
        )

    def test_plus_rien_ne_bouge_est_fige(self):
        assert (
            lot_runs.verdict(1000, debut=0, derniere_activite=900, delai_s=7200, gel_s=60) == "figé"
        )

    def test_une_activite_d_avant_le_run_ne_compte_pas(self):
        """Le gel se compte depuis le début du run, pas depuis une vieille écriture."""
        assert lot_runs.verdict(30, debut=0, derniere_activite=-500, delai_s=7200, gel_s=60) is None

    def test_le_delai_passe_avant_le_gel(self):
        assert (
            lot_runs.verdict(8000, debut=0, derniere_activite=7999, delai_s=7200, gel_s=60)
            == "délai"
        )


def test_autres_ecrivains():
    vus = [
        (1, "python -m src.cli credits Booba"),
        (2, "python scripts/lot_runs.py lot.txt"),
        (3, "python -m src.gui_qt"),
        (4, "python -m pytest"),
        (5, "python -m src.cli streams Isha"),
    ]
    assert lot_runs.autres_ecrivains(vus, exclus={5}) == [1, 3]


def test_seul_un_python_est_un_ecrivain():
    """2026-10-29 : deux bash dont la commande citait « src.cli » ont arrêté le lot."""
    assert lot_runs.est_python([r"C:\proj\venv\Scripts\python.exe", "-m", "src.cli"])
    assert lot_runs.est_python(["/usr/bin/python3", "-m", "src.cli"])
    assert not lot_runs.est_python([r"C:\Program Files\Git\bin\bash.exe", "-c", "grep src.cli"])
    assert not lot_runs.est_python([])


def _executer(tmp_path, codes_python, **kw):
    """Un lot de `python -c <code>` ; la « base » et le « brut » sont des
    fichiers du dossier temporaire."""
    data = tmp_path / "data"
    (data / "brut").mkdir(parents=True)
    runs = [[c] for c in codes_python]
    return lot_runs.executer_lot(
        runs,
        sortie=tmp_path / "sortie",
        data=data,
        code=tmp_path,
        commande=lambda a: [sys.executable, "-c", a[0]],
        intervalle_s=0.2,
        anti_veille=False,
        processus=lambda: [],
        ecrire=lambda _: None,
        **kw,
    )


def test_un_run_fige_est_tue_et_le_lot_continue(tmp_path):
    """Horloge et activité injectées : le premier run ne bouge plus jamais, le
    second est toujours actif, quel que soit le temps qu'il met à démarrer (il
    passait pour figé, `gel_s=1` en temps réel, sur une machine chargée)."""
    temps = itertools.count(0, 100)  # chaque lecture de l'horloge : 100 s de plus

    def activite(journal):
        return 0.0 if journal.name.startswith("run_01_") else float("inf")

    lot = _executer(
        tmp_path,
        ["import time; time.sleep(60)", "print('suivant')"],
        delai_s=float("inf"),
        gel_s=1,
        horloge=lambda: next(temps),
        activite=activite,
    )
    assert [r.statut for r in lot.resultats] == ["figé", "ok"] and lot.code == 1
    # Tué au premier relevé (une lecture pour le début, une pour le verdict).
    assert lot.resultats[0].duree_s == 200
    assert "FIN (figé" in (tmp_path / "sortie" / "lot.log").read_text(encoding="utf-8")


def test_un_run_hors_delai_est_tue(tmp_path):
    code = "import time\nfor _ in range(600):\n    print('vivant', flush=True); time.sleep(0.1)"
    lot = _executer(tmp_path, [code], delai_s=1, gel_s=600)
    assert lot.resultats[0].statut == "délai"


def test_arreter_si_fige(tmp_path):
    lot = _executer(
        tmp_path,
        ["import time; time.sleep(60)", "print('jamais')"],
        delai_s=600,
        gel_s=1,
        arreter_si_fige=True,
    )
    assert len(lot.resultats) == 1


def test_un_code_de_sortie_non_nul_est_un_echec(tmp_path):
    lot = _executer(tmp_path, ["import sys; sys.exit(2)", "print('ok')"])
    assert [r.statut for r in lot.resultats] == ["code 2", "ok"] and lot.code == 1


def test_un_autre_ecrivain_arrete_le_lot_avant_de_lancer(tmp_path):
    data = tmp_path / "data"
    (data / "brut").mkdir(parents=True)
    lot = lot_runs.executer_lot(
        [["print('rien')"]],
        sortie=tmp_path / "sortie",
        data=data,
        code=tmp_path,
        commande=lambda a: [sys.executable, "-c", a[0]],
        anti_veille=False,
        processus=lambda: [(424242, "python -m src.cli credits Booba")],
        ecrire=lambda _: None,
    )
    assert lot.resultats == [] and lot.code == 3


class TestFichierDArret:
    """Sans lui, arrêter un lot demandait une sentinelle posée au bon moment (2026-11-04)."""

    RUNS = [["streams", "Sheldon"], ["certifs", "search", "Sheldon"], ["artiste", "add", "Logic"]]

    def _raison(self, tmp_path, contenu, n):
        fichier = tmp_path / "ARRET"
        fichier.write_bytes(contenu)
        return lot_runs.arret_demande(fichier, self.RUNS, n)

    def test_sans_fichier_le_lot_continue(self, tmp_path):
        assert lot_runs.arret_demande(tmp_path / "ARRET", self.RUNS, 1) is None

    def test_vide_arrete_avant_le_prochain_run(self, tmp_path):
        assert self._raison(tmp_path, b"", 1) == "demandé"

    def test_une_ligne_du_lot_est_la_derniere_lancee(self, tmp_path):
        ligne = b"certifs search Sheldon\n"
        assert self._raison(tmp_path, ligne, 2) is None
        assert "certifs search Sheldon" in self._raison(tmp_path, ligne, 3)

    def test_une_ligne_ecrite_par_powershell(self, tmp_path):
        """Fin de ligne CRLF et BOM UTF-8, ce que produit `>` sous PowerShell."""
        assert self._raison(tmp_path, "﻿certifs search Sheldon\r\n".encode(), 2) is None

    def test_une_ligne_hors_du_lot_arrete(self, tmp_path):
        """« certifs Sheldon » pour « certifs search Sheldon » : Logic ne doit pas partir."""
        assert "pas dans le lot" in self._raison(tmp_path, b"certifs Sheldon", 1)

    def test_un_fichier_illisible_arrete(self, tmp_path):
        assert "illisible" in self._raison(tmp_path, "certifs".encode("utf-16"), 1)
        assert "illisible" in self._raison(tmp_path, b'certifs "sans fin', 1)

    def test_le_run_en_cours_va_au_bout_et_le_suivant_ne_part_pas(self, tmp_path):
        arret = (tmp_path / "sortie" / "ARRET").as_posix()
        lot = _executer(tmp_path, [f"open({arret!r}, 'w').close()", "print('jamais')"])
        assert [r.statut for r in lot.resultats] == ["ok"] and lot.code == 0
        assert "1 run(s) non lancé(s)" in (tmp_path / "sortie" / "lot.log").read_text("utf-8")


class TestCodeRefuse:
    """Un worktree neuf a son propre `data/`, sans la base (2026-11-04)."""

    def _jonction(self, cible, lien):
        if sys.platform == "win32":
            import _winapi

            _winapi.CreateJunction(str(cible), str(lien))
        else:
            lien.symlink_to(cible, target_is_directory=True)

    def test_le_depot_lui_meme_est_accepte(self, tmp_path):
        assert lot_runs.refus_du_code(tmp_path, tmp_path) is None

    def test_un_vrai_dossier_data_est_refuse(self, tmp_path):
        depot, fige = tmp_path / "depot", tmp_path / "fige"
        (depot / "data").mkdir(parents=True)
        (fige / "data").mkdir(parents=True)
        assert "autre base" in lot_runs.refus_du_code(fige, depot)

    def test_une_jonction_vers_le_data_du_depot_est_acceptee(self, tmp_path):
        depot, fige = tmp_path / "depot", tmp_path / "fige"
        (depot / "data").mkdir(parents=True)
        fige.mkdir()
        self._jonction(depot / "data", fige / "data")
        try:
            assert lot_runs.refus_du_code(fige, depot) is None
        finally:
            (fige / "data").rmdir() if sys.platform == "win32" else (fige / "data").unlink()

    def test_le_env_du_depot_est_exige(self, tmp_path):
        depot, fige = tmp_path / "depot", tmp_path / "fige"
        (depot / "data").mkdir(parents=True)
        (depot / ".env").write_text("X=1\n", encoding="utf-8")
        fige.mkdir()
        self._jonction(depot / "data", fige / "data")
        try:
            assert ".env" in lot_runs.refus_du_code(fige, depot)
            (fige / ".env").write_text("X=1\n", encoding="utf-8")
            assert lot_runs.refus_du_code(fige, depot) is None
        finally:
            (fige / "data").rmdir() if sys.platform == "win32" else (fige / "data").unlink()

    def test_une_jonction_vers_ailleurs_est_refusee(self, tmp_path):
        depot, fige = tmp_path / "depot", tmp_path / "fige"
        (depot / "data").mkdir(parents=True)
        (tmp_path / "autre").mkdir()
        fige.mkdir()
        self._jonction(tmp_path / "autre", fige / "data")
        try:
            assert lot_runs.refus_du_code(fige, depot)
        finally:
            (fige / "data").rmdir() if sys.platform == "win32" else (fige / "data").unlink()

    def test_le_lot_refuse_ne_lance_rien(self, tmp_path, monkeypatch, capsys):
        depot, fige = tmp_path / "depot", tmp_path / "fige"
        (depot / "data").mkdir(parents=True)
        (fige / "data").mkdir(parents=True)
        lot = tmp_path / "lot.txt"
        lot.write_text("credits Booba --fiches 1\n", encoding="utf-8")
        monkeypatch.setattr(lot_runs, "RACINE", depot)
        monkeypatch.setattr(sys, "argv", ["lot_runs", str(lot), "--code", str(fige)])
        monkeypatch.setattr(sys.stdout, "reconfigure", lambda **_: None, raising=False)
        lance = []
        monkeypatch.setattr(lot_runs, "executer_lot", lambda *a, **k: lance.append(a))
        assert lot_runs.main() == 2 and not lance
        assert "Lot refusé" in capsys.readouterr().out


def test_la_base_du_lot_est_sauvegardee(tmp_path):
    import sqlite3

    (tmp_path / "data").mkdir()
    base = tmp_path / "data" / "music_credits.db"
    assert lot_runs.sauvegarder_avant_lot(tmp_path) is None  # pas de base : rien à protéger
    base.write_bytes(b"pas une base" * 100)
    assert "impossible" in lot_runs.sauvegarder_avant_lot(tmp_path)
    base.unlink()
    conn = sqlite3.connect(base)
    conn.execute("CREATE TABLE artists (id INTEGER)")
    conn.commit()
    conn.close()
    assert lot_runs.sauvegarder_avant_lot(tmp_path) is None
    assert len(list((tmp_path / "data" / "backups").glob("backup_before_lot_*.db.zst"))) == 1


def _depot_git(tmp_path):
    """Un petit dépôt : un module, un fichier suivi sous `data/`, la « base » et
    un `.env` non suivis."""
    import subprocess

    depot = tmp_path / "depot"
    (depot / "src").mkdir(parents=True)
    (depot / "data").mkdir()
    (depot / "src" / "module.py").write_text("VERSION = 1\n", encoding="utf-8")
    (depot / "data" / "suivi.json").write_text("{}", encoding="utf-8")
    (depot / ".gitignore").write_text(".env\n.claude/\ndata/*.db\n", encoding="utf-8")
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

    @pytest.fixture(autouse=True)
    def _verdicts_a_jour(self, monkeypatch):
        # Le contrôle des verdicts (`TestVerdictsAJour`) lancerait le vrai script.
        monkeypatch.setattr(lot_runs, "controler_verdicts", lambda code: None)
        # La « base » du petit dépôt n'est pas une base SQLite.
        self.sauvegardes = []
        monkeypatch.setattr(
            lot_runs, "sauvegarder_avant_lot", lambda racine: self.sauvegardes.append(racine)
        )

    def test_le_lot_ne_part_pas_sans_sauvegarde(self, tmp_path, monkeypatch, capsys):
        """2026-12-22 : `identite` fusionne des fiches sans copie à elle."""
        depot, _ = _depot_git(tmp_path)
        lot = tmp_path / "lot.txt"
        lot.write_text("identite Booba --fiches 1\n", encoding="utf-8")
        monkeypatch.setattr(lot_runs, "RACINE", depot)
        monkeypatch.setattr(sys, "argv", ["lot_runs", str(lot), "--sortie", str(tmp_path / "s")])
        monkeypatch.setattr(sys.stdout, "reconfigure", lambda **_: None, raising=False)
        monkeypatch.setattr(lot_runs, "sauvegarder_avant_lot", lambda racine: "disque trop plein")
        lance = []
        monkeypatch.setattr(lot_runs, "executer_lot", lambda *a, **k: lance.append(a))
        assert lot_runs.main() == 2 and not lance
        assert "Lot refusé : disque trop plein" in capsys.readouterr().out

    def test_le_code_fige_ne_suit_pas_une_fusion(self, tmp_path):
        depot, git = _depot_git(tmp_path)
        fige, commit = lot_runs.figer_le_code(depot, "lot-essai")
        try:
            (depot / "src" / "module.py").write_text("VERSION = 2\n", encoding="utf-8")
            git("commit", "-q", "-am", "fusion")
            assert (fige / "src" / "module.py").read_text(encoding="utf-8") == "VERSION = 1\n"
            assert len(commit) == 40
            assert lot_runs.refus_du_code(fige, depot) is None  # data en jonction, .env copié
            assert (fige / "data" / "music_credits.db").read_bytes() == b"base"
        finally:
            assert lot_runs.retirer_le_code_fige(depot, fige) is None

    def test_le_retrait_garde_le_vrai_data(self, tmp_path):
        depot, _ = _depot_git(tmp_path)
        fige, _ = lot_runs.figer_le_code(depot, "lot-essai")
        assert lot_runs.retirer_le_code_fige(depot, fige) is None
        assert not fige.exists()
        assert (depot / "data" / "music_credits.db").read_bytes() == b"base"
        assert (depot / "data" / "suivi.json").exists()

    def test_le_non_commite_est_signale(self, tmp_path):
        depot, _ = _depot_git(tmp_path)
        assert lot_runs.modifications_hors_du_fige(depot) == []
        (depot / "src" / "module.py").write_text("VERSION = 3\n", encoding="utf-8")
        assert lot_runs.modifications_hors_du_fige(depot) == ["src/module.py"]

    def test_le_lot_tourne_sur_le_fige_et_le_retire(self, tmp_path, monkeypatch, capsys):
        depot, _ = _depot_git(tmp_path)
        lot = tmp_path / "lot.txt"
        lot.write_text("credits Booba --fiches 1\n", encoding="utf-8")
        monkeypatch.setattr(lot_runs, "RACINE", depot)
        monkeypatch.setattr(sys, "argv", ["lot_runs", str(lot), "--sortie", str(tmp_path / "s")])
        monkeypatch.setattr(sys.stdout, "reconfigure", lambda **_: None, raising=False)
        vus = {}

        def executer(runs, **kw):
            vus.update(kw, existait=kw["code"].exists())
            return lot_runs.Lot()

        monkeypatch.setattr(lot_runs, "executer_lot", executer)
        assert lot_runs.main() == 0
        assert vus["existait"] and vus["code"].parent == depot / lot_runs.DOSSIER_FIGES
        assert "figé au commit" in vus["code_libelle"]
        assert self.sauvegardes == [depot]
        assert not vus["code"].exists()  # retiré à la fin
        assert (depot / "data" / "music_credits.db").exists()

    def test_le_fige_est_retire_meme_si_le_lot_tombe(self, tmp_path, monkeypatch):
        depot, _ = _depot_git(tmp_path)
        lot = tmp_path / "lot.txt"
        lot.write_text("credits Booba --fiches 1\n", encoding="utf-8")
        monkeypatch.setattr(lot_runs, "RACINE", depot)
        monkeypatch.setattr(sys, "argv", ["lot_runs", str(lot), "--sortie", str(tmp_path / "s")])
        monkeypatch.setattr(sys.stdout, "reconfigure", lambda **_: None, raising=False)
        vus = {}

        def executer(runs, **kw):
            vus["code"] = kw["code"]
            raise KeyboardInterrupt

        monkeypatch.setattr(lot_runs, "executer_lot", executer)
        try:
            lot_runs.main()
        except KeyboardInterrupt:
            pass
        assert not vus["code"].exists()
        assert (depot / "data" / "music_credits.db").exists()

    def test_code_point_lance_le_code_vivant(self, tmp_path, monkeypatch):
        depot, _ = _depot_git(tmp_path)
        lot = tmp_path / "lot.txt"
        lot.write_text("credits Booba --fiches 1\n", encoding="utf-8")
        monkeypatch.setattr(lot_runs, "RACINE", depot)
        monkeypatch.chdir(depot)
        monkeypatch.setattr(
            sys, "argv", ["lot_runs", str(lot), "--code", ".", "--sortie", str(tmp_path / "s")]
        )
        monkeypatch.setattr(sys.stdout, "reconfigure", lambda **_: None, raising=False)
        vus = {}
        monkeypatch.setattr(
            lot_runs, "executer_lot", lambda runs, **kw: vus.update(kw) or lot_runs.Lot()
        )
        assert lot_runs.main() == 0
        assert vus["code"] == depot.resolve() and vus["code_libelle"] == "le code vivant du dépôt"
        assert not (depot / lot_runs.DOSSIER_FIGES).exists()


def test_un_run_tue_qui_traine_n_est_pas_un_autre_ecrivain(tmp_path):
    """« streams Django » (2026-10-30) : tué pendant une copie calée vers le
    disque externe, le processus traînait encore et le lot s'arrêtait (code 3).

    Horloge et activité injectées, comme `test_un_run_fige_est_tue_et_le_lot_continue` :
    le second run passait pour figé sur une machine chargée (`gel_s=1` en temps réel)."""
    data = tmp_path / "data"
    (data / "brut").mkdir(parents=True)
    vus = []
    temps = itertools.count(0, 100)  # chaque lecture de l'horloge : 100 s de plus

    def activite(journal):
        return 0.0 if journal.name.startswith("run_01_") else float("inf")

    def tuer(proc):
        lot_runs.tuer_arbre(proc)
        return {424242}

    lot = lot_runs.executer_lot(
        [["import time; time.sleep(60)"], ["print('suivant')"]],
        sortie=tmp_path / "sortie",
        data=data,
        code=tmp_path,
        commande=lambda a: [sys.executable, "-c", a[0]],
        intervalle_s=0.2,
        delai_s=float("inf"),
        gel_s=1,
        horloge=lambda: next(temps),
        activite=activite,
        anti_veille=False,
        processus=lambda: vus or [],
        ecrire=lambda _: vus.append((424242, "python -m src.cli streams Django")),
        tuer=tuer,
    )
    assert [r.statut for r in lot.resultats] == ["figé", "ok"] and not lot.autre_ecrivain


def test_un_lot_borne_la_fenetre_cloudflare(tmp_path, monkeypatch):
    """Personne devant l'écran : un défi non levé ne doit pas figer le run."""
    monkeypatch.delenv("FENETRE_VISIBLE_MAX_S", raising=False)
    vu = tmp_path / "vu.txt"
    code = f"import os,pathlib;pathlib.Path({str(vu)!r}).write_text(os.environ['FENETRE_VISIBLE_MAX_S'])"
    _executer(tmp_path, [code])
    assert vu.read_text() == str(lot_runs.FENETRE_VISIBLE_MAX_S)


def test_qui_reste_devant_leve_la_limite(tmp_path, monkeypatch):
    monkeypatch.setenv("FENETRE_VISIBLE_MAX_S", "0")
    vu = tmp_path / "vu.txt"
    code = f"import os,pathlib;pathlib.Path({str(vu)!r}).write_text(os.environ['FENETRE_VISIBLE_MAX_S'])"
    _executer(tmp_path, [code])
    assert vu.read_text() == "0"


class TestVerdictsAJour:
    """Avant le lot, `rematerialiser.py` à blanc ne doit rien changer : sinon une
    règle de verdict fusionnée sans recalcul fait monter `colonne_verdict` à
    chaque run (LD2, 2026-11-11 : +16 sur 8 artistes)."""

    @staticmethod
    def _lancer(sortie, code=0):
        def lancer(cmd, **kw):
            assert cmd[-1] == "scripts/rematerialiser.py" and "--apply" not in cmd
            return lot_runs.subprocess.CompletedProcess(cmd, code, stdout=sortie)

        return lancer

    def test_rien_a_rematerialiser_le_lot_part(self, tmp_path):
        sortie = "0 fiche(s) changent : {}\n(à blanc — relancer avec --apply pour écrire)\n"
        assert lot_runs.controler_verdicts(tmp_path, self._lancer(sortie)) is None

    def test_des_fiches_a_rematerialiser_refusent_le_lot(self, tmp_path):
        sortie = "8 fiche(s) changent : {'lyrics_synced': 8, 'lyrics_synced_source': 8}\n"
        raison = lot_runs.controler_verdicts(tmp_path, self._lancer(sortie))
        assert raison.startswith("8 fiche(s) changent") and "--apply" in raison

    def test_un_controle_qui_n_a_pas_eu_lieu_refuse(self, tmp_path):
        raison = lot_runs.controler_verdicts(tmp_path, self._lancer("Traceback…", code=1))
        assert raison and "impossible" in raison

    def test_lecture_de_la_sortie(self):
        assert lot_runs.fiches_a_rematerialiser("[log]\n12 fiche(s) changent : {}") == 12
        assert lot_runs.fiches_a_rematerialiser("") is None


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
        lot = lot_runs.executer_lot(
            [["scripts/run.py"]],
            sortie=tmp_path / "sortie",
            data=tmp_path / "data",
            code=code,
            commande=lambda a: [sys.executable, *a],
            intervalle_s=0.2,
            anti_veille=False,
            processus=lambda: [],
            ecrire=lambda _: None,
        )
        assert lot.code == 0
        assert Path(vu.read_text()).resolve().is_relative_to(code.resolve())

    def test_le_controle_des_verdicts(self, tmp_path):
        code = self._code(tmp_path)
        (code / "scripts" / "rematerialiser.py").write_text(
            "import src\nprint(f'{src.N} fiche(s) changent : ici')\n", encoding="utf-8"
        )
        assert lot_runs.controler_verdicts(code).startswith("7 fiche(s) changent")

    def test_un_chemin_deja_pose_reste_derriere(self, tmp_path, monkeypatch):
        monkeypatch.setenv("PYTHONPATH", "ailleurs")
        chemins = lot_runs.environnement_du_code(tmp_path)["PYTHONPATH"].split(os.pathsep)
        assert chemins == [str(tmp_path.resolve()), "ailleurs"]


def test_un_run_deja_mene_au_bout_est_signale(tmp_path):
    from datetime import datetime

    from scripts.lot_runs import deja_passes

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
    assert deja_passes(runs, tmp_path, datetime(2026, 12, 10)) == [
        "2026-12-20 01:10 : credits A --fiches 1",
        "2026-12-20 02:10 : enrich A --fiches 1",
    ]
