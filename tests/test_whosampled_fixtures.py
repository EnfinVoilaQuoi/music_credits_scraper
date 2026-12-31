"""Parseurs WhoSampled rejoués sur des pages RÉELLES, hors ligne.

Ces tests assertent ce que le site fournit VRAIMENT (DOM relevé le 2026-12-31 sur
Jungle Jack « Dragons Aquatiques ») : quand une assertion tombe, la question
n'est pas « quel test assouplir » mais « qu'est-ce qui a changé chez eux ».
Sautés tant que la fixture n'est pas capturée (`load_fixture`).

Capture : `scripts/capture_fixtures.py --only whosampled` (route CDP obligatoire,
cf. `src/scrapers/whosampled_fetch.py`).
"""

from src.scrapers.whosampled_parse import (
    parser_page_artiste,
    parser_page_morceau,
    parser_page_sample,
)
from tests.conftest import load_fixture


def test_page_morceau_lit_les_samples_amont():
    page = parser_page_morceau(load_fixture("whosampled/track.html"))
    assert page.titre == "Dragons Aquatiques"
    assert page.artiste == "Jungle Jack"
    # ID YouTube du morceau : la preuve de correspondance avec notre fiche.
    assert page.youtube_id == "GOMoxXz7H4c"
    # « Contains samples of 3 songs » — l'aval « Was sampled in » n'en est pas.
    assert len(page.connexions) == 3
    gelsi = next(c for c in page.connexions if "Fleurs" in c.titre)
    assert gelsi.artiste == "Patrice Gelsi"
    assert gelsi.annee == 1983
    assert gelsi.element == "Multiple Elements"
    assert gelsi.type == "samples"
    assert gelsi.sample_url.startswith("/sample/")


def test_page_sample_lit_type_element_et_deux_youtube():
    s = parser_page_sample(load_fixture("whosampled/sample.html"))
    assert s.type == "samples"  # « Direct Sample of … »
    assert s.element == "Multiple Elements"
    # Les deux ID YouTube : morceau qui échantillonne, puis original.
    assert s.youtube_morceau == "GOMoxXz7H4c"
    assert s.youtube_original == "CfWMrr9rSvk"
    # Minutage : sélecteur à confirmer — on tolère l'absence, sans jamais crasher.
    assert s.minutage_morceau is None or isinstance(s.minutage_morceau, str)


def test_page_artiste_lit_identite_discogs_et_morceaux():
    a = parser_page_artiste(load_fixture("whosampled/artist.html"), slug="Jungle-Jack")
    assert a.nom == "Jungle Jack"
    # Preuve d'identité contre les homonymes (artists.discogs_id).
    assert a.discogs_id == 13944712
    urls = {href for _, href in a.morceaux}
    assert "/Jungle-Jack/Dragons-Aquatiques/" in urls
    # Les listes (samples, sampled…) ne sont pas des morceaux.
    assert not any(href.endswith("/samples/") for _, href in a.morceaux)
