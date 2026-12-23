"""Un artiste au suffixe Genius (« DA Uzi (FRA) ») reçoit ses certifs.

Aucun organisme n'écrit « (FRA) » : cherché tel quel, il n'avait que 3 fiches
certifiées sur 303, et l'audit, qui comparait le même nom, n'en disait rien
(revue du 2026-12-22, F4).
"""

import pytest

from src.models import Artist, Track
from src.services import audit as au
from src.services.certifs import options_de_pose
from src.services.familles_audit import assemblage
from src.utils.certification_enricher import apply_certifications
from tests.test_certifs_non_reliees import _certif, _magasin


@pytest.fixture
def da_uzi(data_manager):
    a = Artist(name="DA Uzi (FRA)")
    a.id = data_manager.save_artist(a)
    data_manager.save_track(Track(title="Plus belle la vie", artist=a, genius_id=1))
    return a


MAGASIN = (
    _certif("SNEP", "DA UZI", "PLUS BELLE LA VIE"),
    _certif("SNEP", "UZI", "PLUS BELLE LA VIE", palier="Platine"),
)


def test_la_pose_le_reconnait_sous_son_nom_de_credit(data_manager, da_uzi):
    fiches = data_manager.get_artist_tracks(da_uzi.id)
    options = options_de_pose(data_manager, da_uzi.id, da_uzi.name)
    assert options["alias"] == ("DA Uzi",)
    apply_certifications(da_uzi, fiches, _magasin(*MAGASIN), **options)
    assert [e["artist_name"] for e in fiches[0].certs.reelles] == ["DA UZI"]


def test_l_audit_voit_la_certif_qui_manque(data_manager, da_uzi, monkeypatch):
    m = _magasin(*MAGASIN)
    monkeypatch.setattr(assemblage, "magasin_des_certifs", lambda: m)
    audit = au.auditer(data_manager, [da_uzi.name], revue=False, persistance=False)
    assert audit.compte_critere().get("certif_non_reliee") == 1


def test_un_artiste_sans_suffixe_ne_gagne_aucun_nom(data_manager):
    b = Artist(name="Booba")
    b.id = data_manager.save_artist(b)
    assert options_de_pose(data_manager, b.id, b.name)["alias"] == ()
