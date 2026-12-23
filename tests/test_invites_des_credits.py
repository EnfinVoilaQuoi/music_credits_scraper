"""Les invités d'une fiche se lisent dans ses CRÉDITS (A9, revue du 2026-12-22).

`tracks.featured_artists` n'est plus écrite : ses lecteurs croyaient presque toute
fiche sans invité. 4 527 sections d'invités avaient reçu le nom du principal.
"""

import re
from pathlib import Path

from sqlalchemy import text

from src.models import Artist, Track
from src.models.track import Credit, CreditRole
from src.presentation import fiche as presentation
from src.utils.apple_identity import fiche_concorde
from src.utils.certification_enricher import _extra_artists

SRC = Path(__file__).parents[1] / "src"

#: Les seuls à nommer la colonne : le modèle (repli), la base et ses écrivains.
PORTEURS = {
    "models/track.py",
    "persistence/legacy_migrations.py",
    "persistence/schema.py",
    "utils/track_mapper.py",
    "utils/track_repository.py",
    "utils/track_soeurs.py",
}


def _duo(**kw):
    t = Track(title="93 problèmes", artist=Artist(name="DA Uzi (FRA)"), **kw)
    t.credits = [
        Credit("Dinos", CreditRole.FEATURED, source="genius"),
        Credit("Tyler, The Creator", CreditRole.FEATURED, source="genius"),
        Credit("Dinos", CreditRole.FEATURED, source="deezer"),
    ]
    return t


def test_les_credits_font_foi_sur_la_colonne():
    assert _duo().featured_artists_list == ["Dinos", "Tyler, The Creator"]
    assert _duo(featured_artists="2LF").featured_artists_list == ["Dinos", "Tyler, The Creator"]
    sans_credits = Track(title="X", artist=Artist(name="Y"), featured_artists="A, B")
    assert sans_credits.featured_artists_list == ["A", "B"]


def test_personne_d_autre_ne_lit_la_colonne():
    """`track.featured_artists`, `fiche.featured_artists`, `t.featured_artists` en SQL.
    Le champ du même nom dans les réponses de Genius n'est pas concerné."""
    fautifs = {
        f.relative_to(SRC).as_posix()
        for f in SRC.rglob("*.py")
        if re.search(r"\b\w+\.featured_artists\b", f.read_text(encoding="utf-8"))
    }
    assert fautifs <= PORTEURS


def test_la_fiche_affiche_ses_invites():
    assert "(feat. Dinos, Tyler, The Creator)" in presentation._artiste(_duo())


def test_apple_reconnait_le_disque_d_un_invite():
    ok, motif = fiche_concorde(
        _duo(), {"artistName": "DA Uzi & Dinos", "trackName": "93 Problèmes"}
    )
    assert ok, motif


def test_un_invite_ne_fait_pas_chercher_de_certif_sous_son_nom():
    assert _extra_artists(_duo(featured_artists="Dinos"), "DA Uzi (FRA)") == []


def test_les_tetes_de_paroles_lisent_les_invites_en_base(data_manager):
    from src.utils import tetes_de_paroles as tetes

    a = Artist(name="DA Uzi (FRA)")
    a.id = data_manager.save_artist(a)
    t = _duo()
    t.artist = a
    t.lyrics.text, t.lyrics.source = "[Couplet 1]\nun", "genius"
    data_manager.save_track(t)
    with data_manager.engine.connect() as conn:
        (ligne,) = conn.execute(
            text(
                f"SELECT {tetes.COLONNES_DES_FICHES} FROM tracks t "
                f"JOIN artists a ON a.id = t.artist_id WHERE {tetes.FICHES_A_TETES}"
            )
        ).all()
    assert set(tetes.fiche_depuis(ligne).invites) == {"Dinos", "Tyler, The Creator"}
