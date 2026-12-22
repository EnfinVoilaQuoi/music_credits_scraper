"""Le verrou d'écrivain entre processus : un run, et les gestes de l'app (2026-12-22)."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from src import cli
from src.models import Artist, Track
from src.persistence import ecrivain
from src.persistence.ecrivain import BaseOccupee, geste, tenir

RACINE = Path(__file__).resolve().parents[1]


@pytest.fixture
def base(data_manager):
    """Kanye et Cudi partagent une page ; Akhenaton est membre d'IAM ; Isha est seul."""
    from src.models.artist import ArtistRelation

    artistes = {}
    for nom in ("Kanye West", "Kid Cudi", "IAM", "Akhenaton", "Isha"):
        artistes[nom] = Artist(name=nom)
        data_manager.save_artist(artistes[nom])
    for nom, page in (("Kanye West", 1), ("Kid Cudi", 1), ("IAM", 2), ("Isha", 3)):
        data_manager.save_track(Track(title=f"T{page}", artist=artistes[nom], genius_id=page))
    data_manager.record_artist_relations(
        artistes["Akhenaton"].id,
        [ArtistRelation(related_name="IAM", kind="member_of", source="manual", formation="groupe")],
    )
    return Path(data_manager.db_path)


@pytest.fixture
def run_ailleurs(base):
    """Un AUTRE processus tient la base, comme un run."""
    lances = []

    def lancer(artiste: str | None):
        code = (
            "import sys, time\nfrom src.persistence.ecrivain import tenir\n"
            "with tenir(sys.argv[1], 'credits', sys.argv[2] or None):\n"
            "    print('tenu', flush=True)\n    time.sleep(60)\n"
        )
        env = {**os.environ, "PYTHONPATH": str(RACINE)}
        p = subprocess.Popen(
            [sys.executable, "-c", code, str(base), artiste or ""],
            stdout=subprocess.PIPE,
            text=True,
            env=env,
            cwd=RACINE,
        )
        assert p.stdout.readline().strip() == "tenu"
        lances.append(p)
        return p

    yield lancer
    from src.taches.gardes import tuer_arbre

    for p in lances:
        tuer_arbre(p.pid)
        p.wait()
        p.stdout.close()


def test_un_geste_n_est_refuse_que_pres_de_l_artiste_du_run(base, run_ailleurs):
    run_ailleurs("Kanye West")
    for nom in ("Kanye West", "Kid Cudi"):  # lui-même, une ligne sœur
        with pytest.raises(BaseOccupee, match="credits"), geste(base, nom):
            pass
    faits = []
    with geste(base, "Isha"):
        faits.append("Isha")
    assert faits == ["Isha"]


def test_le_membre_attend_le_run_de_son_groupe(base):
    assert ecrivain.parents(base, "IAM", "Akhenaton")
    assert ecrivain.parents(base, "Akhenaton", "iam")
    assert not ecrivain.parents(base, "Akhenaton", "Isha")


def test_un_run_sans_artiste_arrete_tous_les_gestes(base, run_ailleurs):
    run_ailleurs(None)
    with pytest.raises(BaseOccupee), geste(base, "Isha"):
        pass


def test_un_second_run_ne_part_pas_et_un_run_tue_rend_la_base(base, run_ailleurs):
    p = run_ailleurs("Isha")
    with pytest.raises(BaseOccupee), tenir(base, "streams", "IAM"):
        pass
    from src.taches.gardes import tuer_arbre

    tuer_arbre(p.pid)
    p.wait()
    with tenir(base, "streams", "IAM", attente_s=10):
        pass
    assert not (base.parent / "ecrivain.json").exists()


def test_un_run_attend_la_fin_d_un_geste(base, monkeypatch):
    essais = iter([False, False, True])
    monkeypatch.setattr(ecrivain.VerrouFichier, "prendre", lambda self: next(essais))
    attentes = []
    with tenir(base, "credits", "Isha", attente_s=60, dormir=attentes.append):
        pass
    assert len(attentes) == 2


def test_un_geste_dans_un_geste_ne_s_attend_pas(base):
    with geste(base, "Isha"):
        with geste(base, "Isha"):
            pass
        verrou = ecrivain.VerrouFichier(base.parent / "ecrivain.lock")
        assert not verrou.prendre()  # le geste intérieur ne l'a pas rendu
    assert verrou.prendre()
    verrou.rendre()


def test_une_erreur_dans_le_geste_rend_la_base(base):
    with pytest.raises(ValueError), geste(base, "Isha"):
        raise ValueError
    with tenir(base, "credits", "Isha"):
        pass


@pytest.mark.parametrize(
    "argv,tient",
    [
        (["-v", "credits", "Isha"], True),
        (["certifs", "update", "SNEP"], True),  # hors du gestionnaire, elle pose
        (["audit"], False),
        (["echecs", "Isha"], False),
        (["revue", "Isha"], False),
        (["revue", "Isha", "--corriger"], True),
    ],
)
def test_les_commandes_qui_ecrivent_tiennent_la_base(base, data_manager, argv, tient):
    from types import SimpleNamespace

    a = cli.build_parser().parse_args(argv)
    with cli._tenir_la_base(a, SimpleNamespace(data_manager=data_manager), argv):
        porteur = ecrivain._porteur(base)
    assert (porteur is not None) == tient
    if tient and "Isha" in argv:
        assert porteur.artiste == "Isha"


def test_le_run_refuse_dit_qui_tient_la_base(base, run_ailleurs, monkeypatch):
    monkeypatch.setattr(ecrivain, "ATTENTE_D_UN_GESTE_S", 0.0)
    run_ailleurs("Kanye West")
    debut = time.monotonic()
    with pytest.raises(BaseOccupee, match="PID"), tenir(base, "streams", "Isha"):
        pass
    assert time.monotonic() - debut < 5
