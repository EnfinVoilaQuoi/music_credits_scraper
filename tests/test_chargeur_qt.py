"""`gui_qt.chargeur` : quelle réponse vaut encore pour l'écran, quand plusieurs lectures
de l'artiste sont parties en fond et reviennent dans le désordre."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

pytest.importorskip("PyQt6")

from src.gui_qt import chargeur as module  # noqa: E402


def _artiste(nom: str, version: int = 1):
    return SimpleNamespace(artist=SimpleNamespace(id=nom, name=nom), version=version)


@pytest.fixture
def banc(qtbot, monkeypatch):
    """Le chargeur, ses lectures en attente (à rendre à la main) et ce qu'il annonce."""
    attente = []
    monkeypatch.setattr(
        module, "en_fond", lambda f, ok, echec=None, nom="": attente.append((ok, echec))
    )
    c = module.Chargeur(SimpleNamespace())
    dits = []
    c.arrive.connect(lambda x, relecture: dits.append((x.artist.name, x.version, relecture)))
    c.absent.connect(lambda nom: dits.append(("absent", nom)))
    c.echec.connect(lambda message: dits.append(("échec", message)))
    return SimpleNamespace(c=c, attente=attente, dits=dits)


def _charge(banc, nom: str) -> None:
    banc.c.charger(nom)
    banc.attente[-1][0](_artiste(nom))
    banc.dits.clear()


def test_un_nom_vide_ne_demande_rien(banc):
    banc.c.charger("   ")
    assert banc.attente == []


def test_le_dernier_artiste_demande_l_emporte(banc):
    banc.c.charger("A")
    banc.c.charger("B")
    banc.attente[1][0](_artiste("B"))
    banc.attente[0][0](_artiste("A"))
    banc.attente[0][1]("trop tard")  # l'échec d'une demande dépassée se tait aussi
    assert banc.dits == [("B", 1, False)] and banc.c.nom == "B"


def test_une_relecture_plus_vieille_ne_remontre_pas_l_etat_d_avant(banc):
    _charge(banc, "A")
    banc.c.relire()
    banc.c.relire()
    banc.attente[-1][0](_artiste("A", version=3))
    banc.attente[-2][0](_artiste("A", version=2))
    assert banc.dits == [("A", 3, True)] and banc.c.chargement.version == 3


def test_une_relecture_n_annule_pas_un_changement_d_artiste(banc):
    """La relecture d'A part APRÈS la demande de B, et revient avant."""
    _charge(banc, "A")
    banc.c.charger("B")
    banc.c.relire()
    banc.attente[-1][0](_artiste("A", version=2))
    banc.attente[-2][0](_artiste("B"))
    assert banc.dits == [("A", 2, True), ("B", 1, False)] and banc.c.nom == "B"


def test_une_relecture_ne_rouvre_pas_l_artiste_supprime(banc):
    _charge(banc, "A")
    banc.c.relire()
    banc.c.vider()
    banc.attente[-1][0](_artiste("A"))
    assert banc.dits == [] and banc.c.chargement is None


def test_absent_et_echec_se_disent(banc):
    banc.c.charger("X")
    banc.attente[-1][0](None)
    banc.c.charger("Y")
    banc.attente[-1][1]("base illisible")
    assert banc.dits == [("absent", "X"), ("échec", "base illisible")]


def test_sans_artiste_rien_a_relire(banc):
    banc.c.relire()
    assert banc.attente == []
