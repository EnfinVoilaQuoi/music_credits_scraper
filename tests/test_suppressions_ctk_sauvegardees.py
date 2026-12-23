"""CTk sauvegarde la base avant de supprimer un artiste ou un morceau (G12, 2026-12-22)."""

import ast
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.gui.dialogs import report
from src.gui.panels import tracks_table
from src.models import Artist, Track
from src.utils.database_backup import DatabaseBackupManager

GUI = Path(__file__).resolve().parent.parent / "src" / "gui"


@pytest.fixture
def app(tmp_path, monkeypatch):
    base = tmp_path / "b.db"
    conn = sqlite3.connect(base)
    conn.execute("CREATE TABLE artists (id INTEGER)")
    conn.commit()
    conn.close()
    morceau = Track(title="Solo")
    morceau.id = 7
    artiste = Artist(name="X")
    artiste.tracks = [morceau]
    supprimes = []

    def delete_track(ident):
        # La copie existe DÉJÀ quand la suppression part.
        supprimes.append((ident, len(list((tmp_path / "backups").glob("backup_*.db.zst")))))

    monkeypatch.setattr(tracks_table.messagebox, "askyesno", lambda *a, **k: True)
    monkeypatch.setattr(tracks_table, "populate_tracks_table", lambda _app: None)
    return SimpleNamespace(
        run_en_cours=None,
        current_artist=artiste,
        data_manager=SimpleNamespace(db_path=str(base), delete_track=delete_track),
        deleted_tracks_manager=SimpleNamespace(add_deleted=lambda *a: None),
        selected_tracks=set(),
        _update_artist_info=lambda: None,
        supprimes=supprimes,
    )


def test_un_morceau_supprime_est_sauvegarde_avant(app):
    tracks_table.delete_track_by_index(app, 0)
    assert app.supprimes == [(7, 1)]


def test_sans_sauvegarde_rien_n_est_supprime(app, monkeypatch):
    def _boom(src, dest):
        raise OSError("disque plein")

    erreurs = []
    monkeypatch.setattr(DatabaseBackupManager, "_sqlite_copy", staticmethod(_boom))
    monkeypatch.setattr(report, "show_error", lambda *a: erreurs.append(a[1]))
    tracks_table.delete_track_by_index(app, 0)
    assert app.supprimes == []
    assert len(app.current_artist.tracks) == 1
    assert erreurs == ["Suppression annulée"]


def test_un_nom_d_artiste_a_barre_oblique_se_sauvegarde(app, tmp_path):
    assert report.sauvegarder_avant(app, "suppression_artiste_AC/DC : live")
    (copie,) = (tmp_path / "backups").glob("backup_*.db.zst")
    assert copie.name.startswith("backup_suppression_artiste_AC_DC _ live_")


def test_toute_suppression_ctk_appelle_la_sauvegarde():
    """Crible : une fonction de `src/gui` qui supprime sauvegarde d'abord."""
    vues, fautes = 0, []
    for chemin in sorted(GUI.rglob("*.py")):
        for f in ast.walk(ast.parse(chemin.read_text(encoding="utf-8"))):
            if not isinstance(f, ast.FunctionDef):
                continue
            appels = {
                n.func.attr: n.lineno
                for n in ast.walk(f)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            }
            for geste in {"delete_track", "delete_artist"} & set(appels):
                vues += 1
                if appels.get("sauvegarder_avant", 10**9) > appels[geste]:
                    fautes.append(f"{chemin.name}:{appels[geste]} {geste}")
    assert vues >= 2
    assert not fautes, f"suppression sans sauvegarde avant : {fautes}"
