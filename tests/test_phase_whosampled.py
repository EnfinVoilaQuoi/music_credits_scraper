"""Phase WhoSampled de l'étape Crédits (hors ligne, fixtures réelles).

Le fetch est injecté (`Clients.whosampled_fetch`) : aucun réseau, aucune route
CDP. La base est un faux en mémoire — on vérifie le rapprochement (ID YouTube),
le contrôle d'identité (Discogs), la sélection, et ce qui est posé / sauté.
"""

import pytest

from src.models import Artist, Track, TrackVideo
from src.scrapers.whosampled_parse import parser_page_artiste
from src.services import credits
from src.services import whosampled_samples as ws
from src.services.runtime import Hooks, Runtime
from tests.conftest import load_fixture

DISCOGS_JUNGLE_JACK = 13944712
YOUTUBE_DRAGONS = "GOMoxXz7H4c"


@pytest.fixture(autouse=True)
def _sans_observabilite(monkeypatch):
    """Ni absences ni échecs lus en base (faux DM sans moteur)."""
    monkeypatch.setattr("src.services.runtime.absences_recentes", lambda rt, s: {})
    monkeypatch.setattr("src.services.runtime.morceaux_en_echec", lambda rt, s: set())
    monkeypatch.setattr("src.services.runtime.constater_absences", lambda *a, **k: None)


class _FauxDM:
    def __init__(self, deja=None):
        self.deja = deja or {}
        self.recorded = []

    def get_artist_samples(self, artist_id):
        return self.deja

    def record_samples(self, track_id, source, lignes):
        self.recorded.append((track_id, source, lignes))
        return True


def _fetch_fixtures(url):
    if url == "/Jungle-Jack/":
        return load_fixture("whosampled/artist.html")
    if "Dragons-Aquatiques" in url:
        return load_fixture("whosampled/track.html")
    return None


def _artiste():
    a = Artist(name="Jungle Jack")
    a.id = 1
    a.discogs_id = DISCOGS_JUNGLE_JACK
    return a


def _track(titre="Dragons Aquatiques", videos=(YOUTUBE_DRAGONS,)):
    t = Track(title=titre, artist=_artiste())
    t.id = 42
    t.videos = [TrackVideo(video_id=v) for v in videos]
    return t


def _passage(dm, tracks, fetch=_fetch_fixtures, artist=None, **opts):
    return credits._Passage(
        runtime=Runtime(
            data_manager=dm, genius_api=None, data_enricher=None, deleted=None, disabled=None
        ),
        artist=artist or _artiste(),
        tracks=tracks,
        options=credits.OptionsCredits(whosampled=True, **opts),
        hooks=Hooks(),
        clients=credits.Clients(whosampled_fetch=fetch),
        bilan=credits.BilanCredits(morceaux=len(tracks)),
        au_fil=None,
    )


def test_pose_les_samples_confirmes_par_youtube():
    dm = _FauxDM()
    p = _passage(dm, [_track()])
    credits._phase_whosampled(p)
    stats = p.bilan.whosampled
    assert stats["pages"] == 1 and stats["confirmes_youtube"] == 1 and stats["confirmes_titre"] == 0
    assert stats["samples_poses"] == 3
    track_id, source, lignes = dm.recorded[0]
    assert (track_id, source) == (42, "whosampled") and len(lignes) == 3
    gelsi = next(ligne for ligne in lignes if "Fleurs" in (ligne["sampled_title"] or ""))
    assert gelsi["sampled_artist"] == "Patrice Gelsi" and gelsi["element"] == "Multiple Elements"


def test_identite_discogs_non_concordante_ecarte_la_phase():
    dm = _FauxDM()
    autre = _artiste()
    autre.discogs_id = 999  # homonyme : le Discogs ne concorde pas
    p = _passage(dm, [_track()], artist=autre)
    credits._phase_whosampled(p)
    assert dm.recorded == []
    assert not p.bilan.complete and "identité" in (p.bilan.motif or "")


def test_id_youtube_etranger_ne_pose_rien():
    # Notre fiche porte une AUTRE vidéo que celle de la page WhoSampled.
    dm = _FauxDM()
    p = _passage(dm, [_track(videos=("autrevideo0",))])
    credits._phase_whosampled(p)
    assert dm.recorded == [] and p.bilan.whosampled["non_confirmes"] == 1


def test_morceau_sans_page_whosampled_est_compte():
    dm = _FauxDM()
    p = _passage(dm, [_track(titre="Titre Introuvable Chez Eux")])
    credits._phase_whosampled(p)
    assert dm.recorded == [] and p.bilan.whosampled["sans_page"] == 1


def test_fiche_ayant_deja_un_sample_whosampled_est_sautee():
    dm = _FauxDM(deja={42: [{"source": "whosampled", "type": "samples"}]})
    p = _passage(dm, [_track()])
    credits._phase_whosampled(p)
    # Déjà couverte (et pas forcée) : rien de relu.
    assert dm.recorded == [] and p.bilan.whosampled["pages"] == 0


def test_forcer_relit_meme_une_fiche_deja_couverte():
    dm = _FauxDM(deja={42: [{"source": "whosampled", "type": "samples"}]})
    p = _passage(dm, [_track()], force_credits=True)
    credits._phase_whosampled(p)
    assert p.bilan.whosampled["pages"] == 1 and dm.recorded


# ── Helpers purs ─────────────────────────────────────────────────────────────


def test_identite_concorde_par_discogs_puis_par_nom():
    page = parser_page_artiste(load_fixture("whosampled/artist.html"), slug="Jungle-Jack")
    assert ws.identite_concorde(page, _artiste())
    mauvais = _artiste()
    mauvais.discogs_id = 1
    assert not ws.identite_concorde(page, mauvais)


def test_url_du_morceau_par_titre_equivalent():
    page = parser_page_artiste(load_fixture("whosampled/artist.html"), slug="Jungle-Jack")
    assert (
        ws.url_du_morceau("Dragons Aquatiques", page.morceaux) == "/Jungle-Jack/Dragons-Aquatiques/"
    )
    assert ws.url_du_morceau("Titre Absent", page.morceaux) is None


def test_slug_artiste():
    assert ws.slug_artiste("Jazzy  Bazz") == "Jazzy-Bazz"
