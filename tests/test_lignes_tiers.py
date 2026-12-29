"""Lignes des autres artistes sur une fiche sans page Genius (CORRECTIFS 1.17).

Cas réel : « Dolce Camara (Snight B Remix) », créé par les écarts Deezer chez
Booba seulement, SDM crédité en featuring.
"""

import pytest

from src.models import Artist, ArtistRelation, Track
from src.models.track import Credit, CreditRole
from src.services.lignes_tiers import (
    donner_aux_interpretes,
    interpretes_en_base,
    rattraper,
    retirer_lignes_donnees,
)
from tests.aide_fiches import artiste_en_base as _artiste


def _remix(dm, booba, *roles):
    t = Track(title="Dolce Camara (Snight B Remix)", artist=booba)
    t.deezer_id, t.isrc, t.duration = 2763402631, "FRPZ12345678", 180
    t.credits = [Credit(name="SDM", role=r, source="deezer") for r in roles]
    dm.save_track(t)
    return t


def test_interpretes_en_base_par_le_role():
    sdm = Artist(name="SDM")
    sdm.id = 2
    t = Track(title="X")
    t.credits = [Credit(name="SDM", role=CreditRole.WRITER)]
    assert interpretes_en_base(t, [sdm], 1) == []
    t.credits = [Credit(name="sdm", role=CreditRole.VOCALS)]
    assert interpretes_en_base(t, [sdm], 1) == [sdm]
    assert interpretes_en_base(t, [sdm], 2) == []  # le propriétaire lui-même


def test_l_invite_recoit_sa_ligne(data_manager):
    booba, sdm = _artiste(data_manager, "Booba"), _artiste(data_manager, "SDM")
    remix = _remix(data_manager, booba, CreditRole.FEATURED)

    faits = donner_aux_interpretes(data_manager, remix, booba)

    (ligne,) = data_manager.get_artist_tracks(sdm.id)
    assert faits and ligne.title == remix.title
    assert ligne.is_featuring and ligne.primary_artist_name == "Booba"
    assert (ligne.deezer_id, ligne.isrc) == (2763402631, "FRPZ12345678")
    assert any(c.name == "SDM" for c in ligne.credits)


@pytest.mark.parametrize("principal, attendu", [("Lomepal", "Lomepal"), ("SDM", None)])
def test_la_ligne_garde_le_principal_de_la_fiche(data_manager, principal, attendu):
    """« Bio parade » de Lomepal, chez Caballero puis Keroué (2026-12-21)."""
    booba, sdm = _artiste(data_manager, "Booba"), _artiste(data_manager, "SDM")
    remix = _remix(data_manager, booba, CreditRole.FEATURED)
    remix.primary_artist_name, remix.is_featuring = principal, True

    donner_aux_interpretes(data_manager, remix, booba)

    (ligne,) = data_manager.get_artist_tracks(sdm.id)
    assert ligne.primary_artist_name == attendu and ligne.is_featuring == bool(attendu)
    assert retirer_lignes_donnees(data_manager, remix, booba)
    assert not data_manager.get_artist_tracks(sdm.id)


@pytest.mark.parametrize(
    ("contributeurs", "donnee"),
    [
        ([(1, "Booba"), (77, "SDM")], True),
        ([(1, "Booba"), (99, "SDM")], False),  # un homonyme : « Lorenzo », 2004
        ([(1, "Booba"), (99, "SDM"), (77, "SDM")], True),
        ([(1, "Booba")], True),  # la page ne le nomme pas : rien ne le dément
        (None, True),  # page illisible
    ],
)
def test_un_homonyme_sur_deezer_ne_recoit_pas_la_ligne(
    data_manager, monkeypatch, contributeurs, donnee
):
    booba, sdm = _artiste(data_manager, "Booba"), _artiste(data_manager, "SDM")
    data_manager.update_artist_deezer_id(sdm.id, 77)
    remix = _remix(data_manager, booba, CreditRole.FEATURED)
    piste = contributeurs and {"contributors": [{"id": i, "name": n} for i, n in contributeurs]}
    monkeypatch.setattr("src.utils.deezer_identity.lire_piste_http", lambda _id: piste)
    assert bool(donner_aux_interpretes(data_manager, remix, booba)) == donnee
    assert len(data_manager.get_artist_tracks(sdm.id)) == donnee


def test_rien_quand_il_a_deja_la_ligne(data_manager):
    booba, sdm = _artiste(data_manager, "Booba"), _artiste(data_manager, "SDM")
    remix = _remix(data_manager, booba, CreditRole.FEATURED)
    donner_aux_interpretes(data_manager, remix, booba)

    assert donner_aux_interpretes(data_manager, remix, booba) == []
    assert len(data_manager.get_artist_tracks(sdm.id)) == 1


def test_un_auteur_ne_recoit_pas_de_ligne(data_manager):
    booba, sdm = _artiste(data_manager, "Booba"), _artiste(data_manager, "SDM")
    remix = _remix(data_manager, booba, CreditRole.WRITER)
    assert donner_aux_interpretes(data_manager, remix, booba) == []
    assert data_manager.get_artist_tracks(sdm.id) == []


def test_une_fiche_avec_page_genius_n_est_pas_concernee(data_manager):
    """Ses lignes sœurs naissent de la page (`track_soeurs`)."""
    booba, _ = _artiste(data_manager, "Booba"), _artiste(data_manager, "SDM")
    remix = _remix(data_manager, booba, CreditRole.FEATURED)
    remix.genius_id = 42
    assert donner_aux_interpretes(data_manager, remix, booba) == []


def test_rattraper_l_existant(data_manager):
    booba, sdm = _artiste(data_manager, "Booba"), _artiste(data_manager, "SDM")
    _remix(data_manager, booba, CreditRole.VOCALS)
    assert len(rattraper(data_manager, booba)) == 1
    assert len(data_manager.get_artist_tracks(sdm.id)) == 1


def test_la_ligne_creee_a_les_totaux_de_ses_observations(data_manager):
    """2026-10-11 : les lignes SDM de « Dolce Camara » recevaient les
    observations Kworb (25,9 M) et les vidéos, sans que leurs colonnes suivent."""
    from sqlalchemy import text

    from src.models import TrackVideo
    from src.utils.observation import Observation

    booba, sdm = _artiste(data_manager, "Booba"), _artiste(data_manager, "SDM")
    remix = _remix(data_manager, booba, CreditRole.FEATURED)
    data_manager.record_spotify_streams(remix.id, 25_900_000, "kworb")
    data_manager.upsert_observations(remix.id, [Observation("duration", 144, "deezer")])
    data_manager.record_track_videos(
        remix.id, [TrackVideo(video_id="dolcecamara", source="genius_media", views=750_000)]
    )

    donner_aux_interpretes(data_manager, remix, booba)

    (ligne,) = data_manager.get_artist_tracks(sdm.id)
    with data_manager.engine.connect() as conn:
        spotify, ytm, duree = conn.execute(
            text("SELECT spotify_streams, ytm_streams, duration FROM tracks WHERE id = :t"),
            {"t": ligne.id},
        ).one()
    assert (spotify, ytm, duree) == (25_900_000, 750_000, 144)


@pytest.mark.parametrize("nature", ["groupe", "collectif"])
def test_le_membre_d_une_formation_ne_recoit_pas_de_copie(data_manager, nature):
    """Bad Meets Evil chez Eminem (2026-11-22) : la discographie réunie du membre
    lit déjà la fiche de la formation ; une ligne à lui serait une copie."""
    groupe, membre = _artiste(data_manager, "Bad Meets Evil"), _artiste(data_manager, "Eminem")
    lien = ArtistRelation(related_name="Bad Meets Evil", kind="member_of", formation=nature)
    data_manager.record_artist_relations(membre.id, [lien])
    t = Track(title="Nuttin' To Do (Instrumental)", artist=groupe)
    t.deezer_id = 11327631
    t.credits = [Credit(name="Eminem", role=CreditRole.FEATURED, source="deezer")]
    data_manager.save_track(t)
    assert donner_aux_interpretes(data_manager, t, groupe) == []
    assert data_manager.get_artist_tracks(membre.id) == []
