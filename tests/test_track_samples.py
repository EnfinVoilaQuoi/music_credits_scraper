"""Table de faits `track_samples` (e79) : écrivain par source et backfill.

La fixture `data_manager` donne une base migrée jusqu'à head : ces tests valident
donc aussi que la migration e79 (création + backfill) s'applique proprement.
"""

from sqlalchemy import text

from src.models import Artist, Track
from src.utils.depot.samples import SQL_BACKFILL_SAMPLES


def _fiche(data_manager, titre: str, genius_id: int) -> Track:
    artiste = Artist(name=f"Artiste {genius_id}")
    artiste.id = data_manager.save_artist(artiste)
    t = Track(title=titre, artist=artiste)
    t.genius_id = genius_id
    data_manager.save_track(t)
    return t


def test_ecrivain_aller_retour(data_manager):
    t = _fiche(data_manager, "Dragons Aquatiques", 111)
    assert data_manager.record_samples(
        t.id,
        "whosampled",
        [
            {
                "type": "samples",
                "element": "Multiple Elements",
                "sampled_title": "Les Fleurs",
                "sampled_artist": "Patrice Gelsi",
                "sampled_year": 1983,
                "sampled_url": "/sample/1/x/",
                "minutage_morceau": "at 0:15",
            },
            {"type": "cover_of", "sampled_title": "NON — hors table"},
        ],
    )
    rows = data_manager.get_track_samples(t.id)
    assert len(rows) == 1  # le cover_of est rejeté
    (r,) = rows
    assert (r["source"], r["type"], r["element"]) == ("whosampled", "samples", "Multiple Elements")
    assert (r["sampled_artist"], r["sampled_year"]) == ("Patrice Gelsi", 1983)
    assert r["minutage_morceau"] == "at 0:15"


def test_relecture_ne_remplace_que_sa_source(data_manager):
    t = _fiche(data_manager, "T", 222)
    data_manager.record_samples(
        t.id, "genius", [{"type": "samples", "sampled_title": "G", "sampled_url": "/g/"}]
    )
    data_manager.record_samples(
        t.id, "whosampled", [{"type": "samples", "sampled_title": "W", "sampled_url": "/w/"}]
    )
    # Relecture WhoSampled : remplace SES lignes, laisse la ligne genius.
    data_manager.record_samples(
        t.id, "whosampled", [{"type": "interpolates", "sampled_title": "W2", "sampled_url": "/w2/"}]
    )
    vu = {
        (r["source"], r["type"], r["sampled_title"]) for r in data_manager.get_track_samples(t.id)
    }
    assert ("genius", "samples", "G") in vu
    assert ("whosampled", "interpolates", "W2") in vu
    assert ("whosampled", "samples", "W") not in vu
    assert len(vu) == 2


def test_backfill_prend_les_samples_pas_les_covers(data_manager):
    t = _fiche(data_manager, "Coeur", 333)
    data_manager.record_relationships(
        t.id,
        [
            {
                "type": "samples",
                "title": "Solaire",
                "artist": "Yaron Herman",
                "url": "/s/",
                "year": 2017,
            },
            {"type": "interpolates", "title": "I", "artist": "Z", "url": "/i/"},
            {"type": "cover_of", "title": "C", "artist": "Y", "url": "/c/"},
            {
                "type": "samples",
                "title": "Manuel",
                "artist": "M",
                "url": "/m/",
                "origine": "manuel",
            },
        ],
    )
    with data_manager.engine.begin() as conn:
        conn.execute(text(SQL_BACKFILL_SAMPLES))
    rows = data_manager.get_track_samples(t.id)
    vu = sorted((r["type"], r["source"]) for r in rows)
    assert ("samples", "genius") in vu
    assert ("interpolates", "genius") in vu
    assert ("samples", "manual") in vu  # origine=manuel → source manual
    assert all(r["type"] != "cover_of" for r in rows)
    assert len(rows) == 3
    # Idempotent : relancer n'ajoute rien (clé unique).
    with data_manager.engine.begin() as conn:
        conn.execute(text(SQL_BACKFILL_SAMPLES))
    assert len(data_manager.get_track_samples(t.id)) == 3
