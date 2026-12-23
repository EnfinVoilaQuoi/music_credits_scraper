"""Reprise des crédits Topic « Other » sans libellé (`scripts/reprendre_credits_topic.py`)."""

from sqlalchemy import text

from scripts.reprendre_credits_topic import plan
from src.models import Artist, Credit, CreditRole, Track

DESCRIPTION = (
    "Provided to YouTube by Universal Music Group\n\n"
    "Titre · Booba\n\nUltra\n\n"
    "Composer  Lyricist: Elie Yaffa\n"
    "Mixer: Jean Mix\n"
    "Recorder: Bruiteur\n"
    "Associated Performer: Booba\n"
)


def _topic(nom, detail=None):
    return Credit(name=nom, role=CreditRole.OTHER, role_detail=detail, source="youtube_topic")


def test_chaque_ligne_retrouve_son_role_et_l_absente_reste():
    mix = Credit(name="Jean Mix", role=CreditRole.MIXING_ENGINEER, source="genius")
    noms = ("Elie Yaffa", "Jean Mix", "Bruiteur", "Booba", "Inconnu")
    p = plan([mix, *map(_topic, noms)], [DESCRIPTION], "Booba")
    assert [(c.name, c.role.value, c.role_detail) for c in p["ajouter"]] == [
        ("Elie Yaffa", "Composer", None),
        ("Elie Yaffa", "Lyricist", None),
        ("Bruiteur", "Other", "Recorder"),
    ]
    assert [(a is mix, c.name) for a, c in p["confirmer"]] == [(True, "Jean Mix")]
    # L'interprète part (la description le montre) ; « Inconnu », rien ne le montre.
    assert p["retirer"] == ["Elie Yaffa", "Jean Mix", "Bruiteur", "Booba"]
    assert p["laisses"] == ["Inconnu"]


def test_une_seconde_passe_ne_trouve_plus_rien():
    p = plan([_topic("Bruiteur", "Recorder")], [DESCRIPTION], "Booba")
    assert not any(p.values())


def test_l_ecrivain_garde_un_other_qui_a_son_libelle(data_manager):
    artiste = Artist(name="Booba")
    artiste.id = data_manager.save_artist(artiste)
    t = Track(title="Titre", artist=artiste)
    t.credits = [_topic("Bruiteur"), _topic("Bruiteur", "Sound Designer")]
    t.id = data_manager.save_track(t)
    rendu = data_manager.remplacer_credits_youtube(
        t.id,
        [("Bruiteur", "Other", "youtube_topic")],
        [("Bruiteur", "Other", "youtube_topic", "Recorder")],
    )
    assert rendu == (1, 1)
    with data_manager.engine.connect() as conn:
        details = conn.execute(
            text("SELECT role_detail FROM credits WHERE track_id = :t ORDER BY 1"), {"t": t.id}
        ).scalars()
        assert list(details) == ["Recorder", "Sound Designer"]
