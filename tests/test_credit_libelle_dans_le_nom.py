"""Nom de crédit qui garde un libellé de rôle (2026-12-14 et 15).

« Prod coordinator: Lucas Courtin » donnait le producteur « coordinator: Lucas
Courtin » (« Panorama » de Jazzy Bazz) ; la même forme restait possible pour les
autres rôles du clip (« Réalisation : Lindis. Make up: Emy Lee ») et dans les
Topic (« Mastering Engineer: Master by Alex Gopher »). Juge commun
`credits_description.libelle_dans_le_nom`, famille d'audit
`credit_libelle_dans_le_nom` (sources lues dans du texte seulement).
"""

import pytest

from src.models import Artist, Track
from src.models.track import Credit, CreditRole
from src.services import audit as au
from src.utils.credits_description import (
    DEUX_POINTS_DANS_LE_NOM,
    POSTE_DANS_LE_NOM,
    libelle_dans_le_nom,
    parse_description_clip,
    parse_description_topic,
    sans_introducteur,
)


@pytest.mark.parametrize(
    "nom",
    [
        "coordinator: Lucas Courtin",
        "mastering : Cadillac",
        "Lindis. Make up: Emy Lee",
        "produit par Bien Vu",
        "Recorded by JA7",
        "Master by Alex Gopher for Translab",
    ],
)
def test_un_libelle_de_poste_dans_le_nom(nom):
    assert libelle_dans_le_nom(nom) == POSTE_DANS_LE_NOM


def test_un_autre_deux_points_est_a_verifier():
    assert libelle_dans_le_nom("MENTALITY : A.a") == DEUX_POINTS_DANS_LE_NOM


@pytest.mark.parametrize(
    "nom", ["5:AM (FRA)", "HL:DR", "Psalm 144:1 Music", "Kamal", "Paroles D'homme", "Marti Mix"]
)
def test_un_nom_reste_un_nom(nom):
    assert libelle_dans_le_nom(nom) is None


def test_sans_introducteur():
    assert sans_introducteur("Recorded by JA7") == "JA7"
    assert sans_introducteur("Kamal") == "Kamal"


def test_le_clip_refuse_un_poste_dans_le_nom_pour_tout_role():
    assert parse_description_clip("Réalisation : Lindis. Make up: Emy Lee") == []
    assert [c.name for c in parse_description_clip("Réalisation : Lindis")] == ["Lindis"]


def test_la_topic_retire_le_role_repete_dans_le_nom():
    texte = (
        "Provided to YouTube by X\n\n66% · 404Billy\n\nAlbum\n\n"
        "Mastering Engineer: Master by Alex Gopher\nRecording Engineer: Recorded by JA7\n"
    )
    noms = {(c.role, c.name) for c in parse_description_topic(texte) or []}
    assert (CreditRole.MASTERING_ENGINEER, "Alex Gopher") in noms
    assert (CreditRole.RECORDING_ENGINEER, "JA7") in noms


def _fiche(dm):
    a = Artist(name="Swift Guad")
    a.id = dm.save_artist(a)
    t = Track(title="Père Fouettard", artist=a)
    t.genius_id = 4242
    t.credits = [
        Credit(
            name="Lindis. Make up: Emy Lee", role=CreditRole.VIDEO_DIRECTOR, source="youtube_clip"
        ),
        Credit(name="MENTALITY : A.a", role=CreditRole.PRODUCER, source="youtube_clip"),
        # Une ENTITÉ Genius : hors de la famille.
        Credit(name="Beat By Jeff", role=CreditRole.PRODUCER, source="genius"),
    ]
    dm.save_track(t)
    return t


def test_la_famille_d_audit(data_manager):
    _fiche(data_manager)
    cas = [
        c
        for c in au.auditer(data_manager, revue=False, masquer_justes=False).cas
        if c.famille == "credit_libelle_dans_le_nom"
    ]
    par_nature = {c.nature: c.libelle for c in cas}
    assert len(cas) == 2
    assert "Lindis. Make up: Emy Lee" in par_nature[au.ERREUR]
    assert "MENTALITY : A.a" in par_nature[au.INFORMATION]
    assert "credit_libelle_dans_le_nom" in au.FAMILLES
