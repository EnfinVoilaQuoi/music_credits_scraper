"""Tests de la table de mapping ``credit_roles.map_role``.

Reprend les cas du scraper Genius pour garantir l'équivalence après
l'extraction, et ajoute les libellés YouTube/Spotify.
"""

import pytest

from src.models.track import CreditRole
from src.utils.credit_roles import map_role


class TestExactMatch:
    def test_producer(self):
        assert map_role("Producer") is CreditRole.PRODUCER

    def test_producers_plural(self):
        assert map_role("Producers") is CreditRole.PRODUCER

    def test_writer(self):
        assert map_role("Writer") is CreditRole.WRITER

    def test_songwriter(self):
        assert map_role("Songwriter") is CreditRole.WRITER

    def test_composers(self):
        assert map_role("Composers") is CreditRole.COMPOSER

    def test_lyricist(self):
        assert map_role("Lyricist") is CreditRole.LYRICIST

    def test_mixing_engineer(self):
        assert map_role("Mixing Engineer") is CreditRole.MIXING_ENGINEER

    def test_mastering_engineer(self):
        assert map_role("Mastering Engineer") is CreditRole.MASTERING_ENGINEER

    def test_recording_engineer(self):
        assert map_role("Recording Engineer") is CreditRole.RECORDING_ENGINEER

    def test_remixer(self):
        assert map_role("Remixer") is CreditRole.REMIXER

    def test_remixed_by(self):
        assert map_role("Remixed By") is CreditRole.REMIXER

    def test_a_and_r(self):
        assert map_role("A&R") is CreditRole.A_AND_R

    def test_label(self):
        assert map_role("Label") is CreditRole.LABEL

    def test_featuring(self):
        assert map_role("Featuring") is CreditRole.FEATURED

    def test_sample(self):
        assert map_role("Sample") is CreditRole.SAMPLE


class TestCaseInsensitive:
    def test_producer_lower(self):
        assert map_role("producer") is CreditRole.PRODUCER

    def test_writer_upper(self):
        assert map_role("WRITER") is CreditRole.WRITER

    def test_mixing_engineer_mixed(self):
        assert map_role("mixing engineer") is CreditRole.MIXING_ENGINEER


class TestFuzzyRules:
    def test_video_director(self):
        assert map_role("Video Director") is CreditRole.VIDEO_DIRECTOR

    def test_video_line_producer(self):
        assert map_role("Video Line Producer") is CreditRole.VIDEO_PRODUCER

    def test_video_before_producer(self):
        assert map_role("Video Line Producer") is CreditRole.VIDEO_PRODUCER

    def test_co_producer(self):
        assert map_role("Co-Producer") is CreditRole.CO_PRODUCER

    def test_executive_producer_fuzzy(self):
        assert map_role("Executive Music Producer") is CreditRole.EXECUTIVE_PRODUCER

    def test_vocal_producer_fuzzy(self):
        assert map_role("Vocal Producer") is CreditRole.VOCAL_PRODUCER

    def test_assistant_mix_engineer(self):
        # L'enum a ses rôles d'assistant : les rabattre sur l'ingénieur titulaire
        # les rendait inatteignables (2026-09-24).
        assert map_role("Assistant Mix Engineer") is CreditRole.ASSISTANT_MIXING_ENGINEER

    def test_lead_vocals(self):
        assert map_role("Lead Vocals") is CreditRole.LEAD_VOCALS

    def test_background_vocals(self):
        assert map_role("Backing Vocals") is CreditRole.BACKGROUND_VOCALS

    def test_bass_guitar(self):
        assert map_role("Bass Guitar") is CreditRole.BASS_GUITAR

    def test_unknown(self):
        assert map_role("Catering") is CreditRole.OTHER


class TestYouTubeSpotifyLabels:
    def test_vocalist(self):
        assert map_role("Vocalist") is CreditRole.VOCALS

    def test_music_by(self):
        assert map_role("Music By") is CreditRole.PRODUCER

    def test_produit_par(self):
        assert map_role("Produit par") is CreditRole.PRODUCER

    def test_ecrit_par(self):
        assert map_role("Écrit par") is CreditRole.WRITER

    def test_interprete_par(self):
        assert map_role("Interprété par") is CreditRole.VOCALS

    def test_paroles(self):
        assert map_role("Paroles") is CreditRole.LYRICIST

    def test_composition(self):
        assert map_role("Composition") is CreditRole.COMPOSER

    def test_source(self):
        assert map_role("Source") is CreditRole.LABEL

    def test_written_by(self):
        assert map_role("Written By") is CreditRole.WRITER

    def test_performed_by(self):
        assert map_role("Performed By") is CreditRole.VOCALS

    def test_produced_by(self):
        assert map_role("Produced By") is CreditRole.PRODUCER

    def test_mixed_by(self):
        assert map_role("Mixed By") is CreditRole.MIXING_ENGINEER

    def test_mastered_by(self):
        assert map_role("Mastered By") is CreditRole.MASTERING_ENGINEER

    def test_recorded_by(self):
        assert map_role("Recorded By") is CreditRole.RECORDING_ENGINEER


class TestReplisParMots:
    """Le repli raisonne sur des MOTS, jamais sur des sous-chaînes (2026-09-24) :
    « co » ⊂ « Record Producer » en faisait un co-producteur."""

    @pytest.mark.parametrize(
        "label, role",
        [
            ("Record Producer", CreditRole.PRODUCER),
            ("Recording Producer", CreditRole.PRODUCER),
            ("Concert Producer", CreditRole.PRODUCER),
            ("Additional Producer", CreditRole.PRODUCER),
            ("Co Producer", CreditRole.CO_PRODUCER),
            ("Coproducer", CreditRole.CO_PRODUCER),
            ("Executive Music Producer", CreditRole.EXECUTIVE_PRODUCER),
            ("Vocals Producer", CreditRole.VOCAL_PRODUCER),
            ("Assistant Mixing Engineer", CreditRole.ASSISTANT_MIXING_ENGINEER),
            ("Assistant Mastering Engineer", CreditRole.ASSISTANT_MASTERING_ENGINEER),
            ("Assistant Recording Engineer", CreditRole.ASSISTANT_RECORDING_ENGINEER),
            ("Assistant Engineer", CreditRole.ASSISTANT_ENGINEER),
            ("Additional Mixing Engineer", CreditRole.MIXING_ENGINEER),
            ("Remix Engineer", CreditRole.ENGINEER),
            ("Audio Engineer", CreditRole.ENGINEER),
            ("Additional Recording Engineer", CreditRole.RECORDING_ENGINEER),
            ("Mastering Engineers", CreditRole.MASTERING_ENGINEER),
            ("Background Vocalist", CreditRole.BACKGROUND_VOCALS),
            ("Lead Vocalist", CreditRole.LEAD_VOCALS),
            ("Additional Vocalist", CreditRole.ADDITIONAL_VOCALS),
            ("Guest Vocals", CreditRole.VOCALS),
            ("Rhythm Guitar", CreditRole.RHYTHM_GUITAR),
            ("Lead Guitar", CreditRole.GUITAR),
            ("Acoustic Guitars", CreditRole.ACOUSTIC_GUITAR),
            ("Electric Guitars", CreditRole.ELECTRIC_GUITAR),
            ("Bass Guitars", CreditRole.BASS_GUITAR),
            ("Video Director Of Photography (2nd unit)", CreditRole.VIDEO_DIRECTOR_OF_PHOTOGRAPHY),
            ("Video Co-Director", CreditRole.VIDEO_DIRECTOR),
            ("Video Executive Producer", CreditRole.VIDEO_PRODUCER),
            ("Video Lead Cinematographer", CreditRole.VIDEO_CINEMATOGRAPHER),
            ("Video Camera Assistant", CreditRole.VIDEO_CAMERA_OPERATOR),
            ("Video Drone Pilot", CreditRole.VIDEO_DRONE_OPERATOR),
            ("Video Assistant Editor", CreditRole.VIDEO_EDITOR),
            ("Video Colorist Assistant", CreditRole.VIDEO_COLORIST),
            ("Video Set Decorator Assistant", CreditRole.VIDEO_SET_DECORATOR),
            ("Video Stylist", CreditRole.OTHER),
            # Un sample n'est pas une voix (2026-09-26).
            ("Vocal Samples", CreditRole.SAMPLE),
            ("Voice Samples", CreditRole.SAMPLE),
            ("Additional Vocal Samples", CreditRole.SAMPLE),
            ("Sampling", CreditRole.SAMPLE),
            # …mais pas tout ce qui commence par « sampl » (2026-11-20).
            ("Sample Clearance", CreditRole.OTHER),
            ("Sample Licensing", CreditRole.OTHER),
            ("Sampler", CreditRole.OTHER),
            ("Sample Programmer", CreditRole.PROGRAMMER),
            ("Sample Arranger", CreditRole.ARRANGER),
            ("Decorator", CreditRole.OTHER),
        ],
    )
    def test_repli(self, label, role):
        assert map_role(label) is role


class TestTousLesRoles:
    @pytest.mark.parametrize("role", [r for r in CreditRole if r is not CreditRole.OTHER])
    def test_chaque_role_est_atteint_par_son_libelle(self, role):
        """21 rôles ne l'étaient pas : 31 961 crédits en Other (2026-12-23)."""
        assert map_role(role.value) is role
        assert map_role(role.value.lower()) is role

    def test_le_pluriel_de_genius(self):
        assert map_role("Keyboards") is CreditRole.KEYBOARD

    @pytest.mark.parametrize(
        ("libelle", "attendu"),
        [
            ("Engineered At", CreditRole.OTHER),
            ("Produced At", CreditRole.OTHER),
            ("Vocal Editor", CreditRole.OTHER),
            ("Post Producer", CreditRole.OTHER),
            ("Assistant Producer", CreditRole.OTHER),
            ("Associate Producer", CreditRole.PRODUCER),
            ("Vocal Arranger", CreditRole.ARRANGER),
            ("Additional Vocal Production", CreditRole.VOCAL_PRODUCER),
            ("Video Casting Director", CreditRole.OTHER),
            ("Video 1st Assistant Director", CreditRole.OTHER),
            ("Video Sound Editor", CreditRole.OTHER),
            ("Video Co-Director", CreditRole.VIDEO_DIRECTOR),
        ],
    )
    def test_un_metier_voisin_n_est_pas_le_role(self, libelle, attendu):
        assert map_role(libelle) is attendu
