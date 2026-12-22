"""P3 du gestionnaire de tâches (2026-12-22) : une MàJ de certifs tourne PENDANT
un run. Son corpus ne se lit jamais à moitié écrit, son arrêt tue le script, et la
pose part en tâches."""

from __future__ import annotations

import os
import re
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from src import cli
from src.services import certifs
from src.taches.modele import Etat
from src.taches.stockage import Stockage
from src.utils import cert_store
from src.utils.fichiers_json import remplacer

SRC = Path(__file__).resolve().parents[1] / "src"


def test_aucun_csv_de_certifs_ecrit_en_place():
    """Crible : un `to_csv` direct laisse voir un corpus tronqué, et une pose qui le
    lirait retirerait les certifs manquantes."""
    fautifs = [
        p.name
        for p in (SRC / "utils").glob("*.py")
        if re.match(r"update_(snep|brma|riaa|bpi)|snep_|cert_", p.name)
        and p.name != "cert_store.py"
        and re.search(r"^[^#\n]*\.to_csv\(", p.read_text(encoding="utf-8"), re.M)
    ]
    assert fautifs == []


def test_une_ecriture_en_echec_garde_l_ancien_corpus(tmp_path):
    chemin = tmp_path / "certif_bpi.csv"
    cert_store.ecrire_csv(pd.DataFrame({"a": ["1"]}), chemin)
    avant = chemin.read_bytes()

    def coupe(tmp, **_):
        Path(tmp).write_text("a\n", encoding="utf-8")
        raise OSError("disque plein")

    with pytest.raises(OSError):
        cert_store.ecrire_csv(SimpleNamespace(to_csv=coupe), chemin)
    assert chemin.read_bytes() == avant
    assert os.listdir(tmp_path) == ["certif_bpi.csv"]


@pytest.mark.skipif(sys.platform != "win32", reason="verrou de lecture propre à Windows")
def test_remplacer_attend_la_fin_d_une_lecture(tmp_path):
    cible, neuf = tmp_path / "c.csv", tmp_path / "c.tmp"
    cible.write_text("ancien", encoding="utf-8")
    neuf.write_text("neuf", encoding="utf-8")
    f = cible.open(encoding="utf-8")
    minuterie = threading.Timer(0.3, f.close)
    minuterie.start()
    remplacer(neuf, cible)
    minuterie.join()
    assert cible.read_text(encoding="utf-8") == "neuf"


def test_l_arret_tue_le_script_en_cours():
    debut = time.monotonic()
    with pytest.raises(certifs.MajArretee):
        certifs.run_streaming(
            [sys.executable, "-c", "import time; print('page 1'); time.sleep(60)"],
            "RIAA",
            should_stop=lambda: True,
        )
    assert time.monotonic() - debut < 30


def test_une_source_arretee_arrete_la_maj(monkeypatch):
    vus = []

    def maj(nom, **_):
        vus.append(nom)
        raise certifs.MajArretee(nom)

    monkeypatch.setattr(certifs, "executer_maj", maj)
    bilan = certifs.mettre_a_jour(["SNEP", "BPI"])
    assert vus == ["SNEP"] and not bilan.complete


def _certif(nom, body):
    return {
        "body": body,
        "artist_name": nom,
        "title": "T",
        "category": "single",
        "certification": "Or",
        "certification_date": "2026-12-01",
        "country": "FR",
    }


def test_la_pose_part_en_taches_pour_la_seule_source_mise_a_jour(tmp_path, monkeypatch):
    import src.utils.cert_matcher as matcher

    corpus = [_certif("BOOBA", "SNEP"), _certif("DAVE", "BPI")]
    monkeypatch.setattr(matcher, "reset_cert_matcher", lambda: None)
    monkeypatch.setattr(matcher, "get_cert_matcher", lambda: SimpleNamespace(toutes=lambda: corpus))
    monkeypatch.setattr(certifs, "noms_d_audit_pour", lambda rt, a: ([a.name], []))
    artistes = {n: SimpleNamespace(name=n) for n in ("Booba", "Dave", "Isha")}
    dm = SimpleNamespace(get_artist_names=lambda: list(artistes), get_artist_by_name=artistes.get)
    stockage = Stockage(tmp_path / "taches.db")
    cli._poser_en_file(SimpleNamespace(data_manager=dm), stockage, set(), ["snep"])
    assert [t.args for t in stockage.lister([Etat.EN_ATTENTE])] == [("certifs", "apply", "Booba")]
