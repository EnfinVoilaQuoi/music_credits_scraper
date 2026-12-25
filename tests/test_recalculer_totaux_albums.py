"""`scripts/recalculer_totaux_albums.py` : le total qu'on réécrit est prouvé."""

import importlib.util
from pathlib import Path

_CHEMIN = Path(__file__).resolve().parent.parent / "scripts" / "recalculer_totaux_albums.py"
_spec = importlib.util.spec_from_file_location("recalculer_totaux_albums", _CHEMIN)
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)


def _album(*pistes):
    """Une édition : (titre, compteur, durée), l'ID d'une piste étant son rang."""
    return {
        "tracks": [(f"{i}{t}", t) for i, (t, _n, _d) in enumerate(pistes)],
        "playcounts": {f"{i}{t}": n for i, (t, n, _d) in enumerate(pistes)},
        "durations": {f"{i}{t}": d for i, (t, _n, d) in enumerate(pistes)},
    }


_DIOR = _album(("Dior", 50_000, 200), ("Dior - Bonus", 50_000, 200))


def test_les_totaux_faux_des_deux_defauts():
    """Un compteur partagé additionné deux fois ; deux interludes comptés une fois."""
    assert script.totaux_faux({"a": _DIOR}) == {100_000, 50_000}
    deux = _album(("Interlude", 12, 40), ("Interlude", 30, 60))
    assert script.totaux_faux({"a": deux}) == {12}


def test_deux_morceaux_au_meme_titre_se_recomptent(data_manager, monkeypatch):
    deux = _album(("Interlude", 12, 40), ("Interlude", 30, 60))
    monkeypatch.setattr(script, "_composition", lambda _id: deux)
    aid = _projet(data_manager, 12)
    script.spotify(data_manager, {aid: "A"}, apply=True)
    assert _lire(data_manager)[0] == 42


def _projet(dm, total):
    from sqlalchemy import text

    from src.models import Artist

    aid = dm.save_artist(Artist(name="A"))
    with dm.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO projets (id, artist_id, titre, spotify_streams, "
                "spotify_streams_source, spotify_album_ids, spotify_streams_updated) "
                "VALUES (1, :a, 'P', :s, 'spotify_web', 'x', '2026-12-01 10:00:00')"
            ),
            {"a": aid, "s": total},
        )
    return aid


def _lire(dm):
    from sqlalchemy import text

    with dm.engine.connect() as conn:
        return conn.execute(
            text("SELECT spotify_streams, spotify_streams_updated FROM projets WHERE id = 1")
        ).one()


def test_un_total_que_le_brut_ne_redonne_pas_n_est_pas_touche(data_manager, monkeypatch, capsys):
    monkeypatch.setattr(script, "_composition", lambda _id: _DIOR)
    aid = _projet(data_manager, 90_000)  # une autre lecture que celle du brut
    script.spotify(data_manager, {aid: "A"}, apply=True)
    assert _lire(data_manager)[0] == 90_000 and "à refaire" in capsys.readouterr().out


def test_un_total_ytm_se_recalcule_a_la_date_du_releve(data_manager):
    from sqlalchemy import text

    from src.models import Artist, Track

    a = Artist(name="A")
    a.id = data_manager.save_artist(a)
    t = Track(title="Un", artist=a, genius_id=1, album="Disque")
    data_manager.save_track(t)
    with data_manager.engine.begin() as conn:
        conn.execute(
            text("INSERT INTO projets (id, artist_id, titre) VALUES (1, :a, 'Disque')"), {"a": a.id}
        )
        conn.execute(
            text(
                "INSERT INTO releases (artist_id, title, scope, identity_key, projet_id) "
                "VALUES (:a, 'Disque', 'own', 'disque', 1)"
            ),
            {"a": a.id},
        )
        conn.execute(
            text(
                "UPDATE tracks SET ytm_streams = 700, "
                "ytm_streams_updated = '2026-12-02 08:00:00' WHERE id = :t"
            ),
            {"t": t.id},
        )
    script.ytm(data_manager, {a.id: "A"}, apply=True)
    with data_manager.engine.connect() as conn:
        total, quand = conn.execute(
            text("SELECT ytm_streams, ytm_streams_updated FROM projets WHERE id = 1")
        ).one()
    assert total == 700 and str(quand).startswith("2026-12-02 08:00")


def test_le_total_corrige_garde_la_date_de_sa_lecture(data_manager, monkeypatch):
    monkeypatch.setattr(script, "_composition", lambda _id: _DIOR)
    aid = _projet(data_manager, 100_000)
    script.spotify(data_manager, {aid: "A"}, apply=False)
    assert _lire(data_manager)[0] == 100_000
    script.spotify(data_manager, {aid: "A"}, apply=True)
    total, quand = _lire(data_manager)
    assert total == 50_000 and str(quand).startswith("2026-12-01 10:00")
