"""Crédits, vocabulaire et clé des personnes : revue du 2026-12-25 (K3, N6, S1)."""

import pytest

from scripts.reprendre_credits_genius import manquants, perdus_a_la_lecture
from src.models import Artist, Track
from src.models.track import Credit, CreditRole
from src.scrapers.genius_scraper_v3 import GeniusScraperV3
from src.utils.credit_normalize import cle_de_doublon, identity_key
from src.utils.credits_genius_api import credits_du_detail
from src.utils.version_descriptors import porte_une_version, titres_equivalents


def _c(nom, role, detail=None, source="genius"):
    return Credit(name=nom, role=role, role_detail=detail, source=source)


OTHER = CreditRole.OTHER


class TestDeuxMetiersSansRole:
    """N6 : « Video Gaffer : Bob » et « Video Grip : Bob » donnaient un seul crédit."""

    def test_le_scrape_garde_les_deux(self):
        scraper = GeniusScraperV3.__new__(GeniusScraperV3)
        lus = [_c("Bob", OTHER, "Video Gaffer"), _c("bob ", OTHER, "Video Grip")]
        assert scraper._deduplicate_credits([*lus, lus[0]]) == lus
        # Un rôle à lui n'a pas besoin de libellé : le doublon part.
        producteurs = [_c("Bob", CreditRole.PRODUCER), _c("Bob", CreditRole.PRODUCER)]
        assert len(scraper._deduplicate_credits(producteurs)) == 1

    def test_l_api_aussi(self):
        bob = [{"id": 7, "name": "Bob"}]
        song = {
            "custom_performances": [
                {"label": "Video Gaffer", "artists": bob},
                {"label": "Video Grip", "artists": bob},
            ]
        }
        assert {c.role_detail for c in credits_du_detail(song)} == {"Video Gaffer", "Video Grip"}

    def test_la_reprise(self):
        presents = [
            _c("Maybach Music", CreditRole.LABEL),
            _c("Bob", OTHER, "Video Gaffer"),
            _c("Discogs Seul", CreditRole.PRODUCER, source="discogs"),
        ]
        lus = [
            _c("Maybach Music", CreditRole.LABEL),
            _c("Maybach Music", OTHER, "Nouveau métier"),
            _c("Bob", OTHER, "Video Grip"),
            _c("Discogs Seul", OTHER, "Video Grip"),
            _c("Absent De La Fiche", OTHER, "Video Grip"),
        ]
        assert [c.role_detail for c in manquants(presents, lus, set())] == [
            "Nouveau métier",
            "Video Grip",
        ]
        assert manquants(presents, lus[2:3], {("bob", "Other")}) == []


def test_un_credit_perdu_par_la_deduplication_vient_de_la_page():
    """Sous `genius_api`, 12 775 crédits repris le 2026-12-25 passaient pour « non
    confirmés par la page », alors qu'elle les portait."""
    credits = [
        _c("BMG", CreditRole.PHONOGRAPHIC_COPYRIGHT),
        _c("BMG", CreditRole.COPYRIGHT, source="genius_api"),
        _c("BMG", CreditRole.PRODUCER, source="genius_api"),  # un rôle à lui : pas perdu ainsi
        _c("Seul", CreditRole.COPYRIGHT, source="genius_api"),
    ]
    assert perdus_a_la_lecture(credits) == credits[1:2]


def test_une_ligature_n_est_pas_une_autre_personne():
    """S1 : « Yung Cœur » (Genius) et « Yung Coeur » (Discogs), 33 fiches."""
    assert identity_key("Yung Cœur") == identity_key("Yung Coeur")
    assert cle_de_doublon("IBØ") == cle_de_doublon("Ibo")
    assert identity_key("Yung Cœur") != identity_key("Yung Cour")


class TestVersionsEnFrancais:
    """K3 : « (A Capella) » et « (Maquette) » passaient pour l'original."""

    @pytest.mark.parametrize(
        "titre", ["Les gosses (A Capella)", "Nom (Maquette)", "Nom (ChoppedNotSlopped)"]
    )
    def test_sont_des_versions(self, titre):
        assert porte_une_version(titre)
        assert not titres_equivalents(titre, titre.split(" (")[0])

    @pytest.mark.parametrize("titre", ["A Capella", "Maquette", "La maquette"])
    def test_un_titre_reste_un_titre(self, titre):
        assert not porte_une_version(titre)

    def test_les_graphies_se_valent(self):
        assert titres_equivalents("Les gosses (A Capella)", "Les gosses (Acappella)")


@pytest.mark.parametrize("avant", ["heritage:4906", "LyricFind", None])
def test_le_texte_de_la_page_est_signe_genius(monkeypatch, avant):
    """K4 : une version née avec les paroles de l'original gardait « heritage:… »
    sur le texte de sa propre page (66 fiches), qu'un nettoyage aurait effacé."""
    scraper = GeniusScraperV3.__new__(GeniusScraperV3)
    texte = "[Couplet 1]\nLes paroles de cette version, chantées sur scène ce soir-là"
    monkeypatch.setattr(scraper, "_extract_lyrics_bs4", lambda _soup: texte, raising=False)
    track = Track(title="SICKO MODE (Live at Astroworld)", artist=Artist(name="Travis Scott"))
    track.lyrics.text, track.lyrics.source = "celles de l'original", avant
    scraper._apply_lyrics_from_html("<html></html>", track)
    assert "chantées sur scène" in track.lyrics.text and track.lyrics.source == "genius"
