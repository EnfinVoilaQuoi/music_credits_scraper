"""Matérialisation PURE de `relationships` depuis `track_samples` (flip 2b)."""

from src.utils.samples_materialisation import materialiser_relations


def test_garde_les_relations_hors_samples():
    rel = [{"type": "cover_of", "title": "C"}, {"type": "version_of", "title": "V"}]
    assert materialiser_relations(rel, []) == rel


def test_remplace_les_samples_par_les_faits():
    rel = [{"type": "cover_of", "title": "C"}, {"type": "samples", "title": "ANCIEN"}]
    lignes = [
        {
            "source": "genius",
            "type": "samples",
            "sampled_title": "Solaire",
            "sampled_artist": "Yaron",
            "sampled_url": "genius/s",
            "sampled_year": 2017,
        }
    ]
    out = materialiser_relations(rel, lignes)
    assert {"type": "cover_of", "title": "C"} in out
    assert not any(r.get("title") == "ANCIEN" for r in out)
    (s,) = [r for r in out if r["type"] == "samples"]
    assert s["title"] == "Solaire" and s["year"] == 2017 and s["sources"] == ["genius"]
    assert "element" not in s  # Genius n'en donne pas


def test_union_de_deux_sources_sur_le_meme_original():
    lignes = [
        {
            "source": "genius",
            "type": "samples",
            "sampled_track_id": 42,
            "sampled_title": "O",
            "sampled_artist": "A",
            "sampled_url": "genius/o",
            "sampled_year": 1990,
        },
        {
            "source": "whosampled",
            "type": "samples",
            "sampled_track_id": 42,
            "sampled_title": "O (ws)",
            "sampled_url": "/sample/9/",
            "element": "Multiple Elements",
        },
    ]
    (s,) = materialiser_relations([], lignes)
    assert s["sources"] == ["genius", "whosampled"]
    assert s["element"] == "Multiple Elements"
    assert s["url"] == "genius/o"  # adresse Genius préférée
    assert s["track_id"] == 42 and s["year"] == 1990


def test_conflit_de_type_tranche_par_priorite():
    lignes = [
        {"source": "whosampled", "type": "samples", "sampled_track_id": 7},
        {"source": "genius", "type": "interpolates", "sampled_track_id": 7},
    ]
    (s,) = materialiser_relations([], lignes)
    assert s["type"] == "interpolates"  # genius > whosampled
    assert s["sources"] == ["genius", "whosampled"]


def test_source_manuelle_prime():
    lignes = [
        {"source": "whosampled", "type": "samples", "sampled_track_id": 5, "sampled_title": "W"},
        {"source": "manual", "type": "interpolates", "sampled_track_id": 5, "sampled_title": "M"},
    ]
    (s,) = materialiser_relations([], lignes)
    assert s["type"] == "interpolates" and s["title"] == "M"


def test_ordre_deterministe():
    lignes = [
        {"source": "genius", "type": "samples", "sampled_title": "Zzz", "sampled_url": "g/z"},
        {"source": "genius", "type": "interpolates", "sampled_title": "Aaa", "sampled_url": "g/a"},
    ]
    out = materialiser_relations([], lignes)
    assert [r["type"] for r in out] == ["interpolates", "samples"]  # trié par type
    assert materialiser_relations([], lignes) == out  # idempotent
