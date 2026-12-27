"""Un « crédit » « Titre by\u00a0Artiste » est une RELATION (Remixes, Samples,
Translations…) que le LLM prenait pour une personne — 7 867 lignes mesurées le
2026-09-21. Écarté à l'extraction, purgé en base par l'écrivain dédié."""

from src.scrapers.genius_scraper_v3 import est_relation_deguisee


def test_predicat():
    assert est_relation_deguisee("Dolce Camara by\u00a0Booba (Ft.\u00a0SDM)")
    assert est_relation_deguisee("Hot by\u00a0Young\u00a0Thug (Ft.\u00a0Gunna)")
    # Espace ordinaire : un éditeur, une vraie entité.
    assert not est_relation_deguisee("Built by Music")
    assert not est_relation_deguisee("Naughty By Nature")
    assert not est_relation_deguisee(None) and not est_relation_deguisee("")
