"""Un ID Spotify que Spotify ne sert plus se remplace par la parution d'aujourd'hui
(demande utilisateur, 2026-12-25)."""

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from src.models import Track
from src.utils import corrections_fiches as cf
from src.utils import remplacants_spotify as rs
from src.utils import update_spotify_streams as mod
from tests.aide_fiches import artiste_en_base

ISRC = "FRZ000000001"


class _Scraper:
    """Les pages de quelques ID : `(compteur, indisponible)`."""

    def __init__(self, **pages):
        self.pages, self.lues = pages, []

    @asynccontextmanager
    async def session(self):
        yield self

    async def afetch_album(self, _sess, album_id):
        self.lues.append(album_id)
        return self.pages[album_id]

    async def afetch_track(self, _sess, sid):
        self.lues.append(sid)
        n, indisponible = self.pages[sid]
        return {
            "playcounts": {sid: n} if n else {},
            "durations": {sid: 295},
            "sans_compteur": not n,
            "indisponible": indisponible,
        }


class _ReccoBeats:
    def __init__(self, *ids):
        self.ids, self.relire = list(ids), None

    def spotify_ids_par_isrc(self, isrcs, *, relire=False):
        self.relire = relire
        return {i.upper(): self.ids for i in isrcs}


@pytest.fixture
def vitrine(data_manager):
    """Vald et Damso « Vitrine », deux lignes d'une même page, l'ID bloqué à 61 M."""
    fiches = []
    for nom in ("Damso", "Vald"):
        a = artiste_en_base(data_manager, nom)
        t = Track(title="Vitrine", artist=a, genius_id=9, isrc=ISRC)
        t.id = data_manager.save_track(t)
        fiches.append(t)
    data_manager.update_track_spotify_id(fiches[0].id, "ANCIEN", source="genius_media")
    data_manager.record_spotify_streams(fiches[0].id, 60_904_148, "spotify_web")
    return fiches


def _relue(dm, t):
    return next(x for x in dm.get_artist_tracks(t.artist.id) if x.id == t.id)


def _remplacer(dm, fiche, scraper, client, *, gate=True, budget=10):
    result = {**mod.resultat_vide(), "ids_bloques": {"ANCIEN"}}
    return rs.remplacer_ids_bloques(
        fiche.artist,
        dm,
        scraper,
        result,
        budget=budget,
        client=client,
        gate=lambda _t, _sid: gate,
    )


def test_la_parution_d_aujourd_hui_prend_la_place(data_manager, vitrine):
    damso, vald = vitrine
    client = _ReccoBeats("ANCIEN", "NEUF")
    data_manager.record_duration_observation(damso.id, 270, "spotify_web")
    scraper = _Scraper(NEUF=(61_029_208, False))
    assert _remplacer(data_manager, damso, scraper, client) == 1
    assert client.relire and scraper.lues == ["NEUF"]
    for fiche in (_relue(data_manager, damso), _relue(data_manager, vald)):
        assert fiche.spotify_id == "NEUF" and fiche.streams.spotify_streams == 61_029_208
    # La durée suit l'ID (« Fœtus » de Booba gardait celle de l'ancien).
    assert _relue(data_manager, damso).duration == 295
    # L'ancien était juste : il reste à la fiche, et n'est pas refusé.
    ids = {e.spotify_id for e in data_manager.get_track_spotify_ids(damso.id)}
    assert ids == {"ANCIEN", "NEUF"} and not cf.ids_refuses(damso)


@pytest.mark.parametrize(
    ("page", "gate"),
    [
        ((81_644, False), True),  # « Spectre » : même ISRC, un autre upload
        ((61_029_208, True), True),  # lui aussi injouable
        ((None, False), True),
        ((61_029_208, False), False),  # le gate d'identité refuse
    ],
)
def test_dans_le_doute_l_ancien_reste(data_manager, vitrine, page, gate):
    damso, _ = vitrine
    scraper = _Scraper(NEUF=page)
    assert _remplacer(data_manager, damso, scraper, _ReccoBeats("NEUF"), gate=gate) == 0
    fiche = _relue(data_manager, damso)
    assert fiche.spotify_id == "ANCIEN" and fiche.streams.spotify_streams == 60_904_148


def test_ni_un_id_refuse_ni_celui_d_un_autre_morceau(data_manager, vitrine):
    damso, vald = vitrine
    autre = Track(title="Autre", artist=vald.artist, genius_id=10)
    autre.id = data_manager.save_track(autre)
    data_manager.update_track_spotify_id(autre.id, "PRIS", source="kworb")
    cf.memoriser_id_refuse(damso, "REFUSE")
    scraper = _Scraper()
    assert _remplacer(data_manager, damso, scraper, _ReccoBeats("REFUSE", "PRIS")) == 0
    assert scraper.lues == []


def test_sans_budget_rien_n_est_lu(data_manager, vitrine):
    client = _ReccoBeats("NEUF")
    assert _remplacer(data_manager, vitrine[0], _Scraper(), client, budget=0) == 0
    assert client.relire is None


def test_la_passe_des_streams_l_appelle(data_manager, vitrine, monkeypatch):
    """De la page injouable au nouvel ID, par `update_spotify_streams`."""
    damso, _ = vitrine
    monkeypatch.setattr(mod, "_resolve_artist_id", lambda *_a: None)
    monkeypatch.setattr(
        "src.api.reccobeats_api.ReccoBeatsIntegratedClient", lambda: _ReccoBeats("NEUF")
    )
    monkeypatch.setattr("src.utils.spotify_identity.valider_par_isrc", lambda _t, _sid: True)
    scraper = _Scraper(ANCIEN=(0, True), NEUF=(61_029_208, False))
    result = mod.update_spotify_streams(
        SimpleNamespace(id=damso.artist.id, name="Damso", spotify_id=None),
        data_manager,
        scraper=scraper,
        fiches={damso.id},
    )
    assert result["ids_bloques"] == ["ANCIEN"] and result["ids_remplaces"] == 1
    assert _relue(data_manager, damso).spotify_id == "NEUF"
    with data_manager.engine.connect() as conn:
        lus = conn.execute(text("SELECT COUNT(*) FROM track_spotify_ids")).scalar()
    assert lus == 4  # deux ID, deux lignes sœurs


def _album(*pistes):
    """`(ID, titre, compteur, durée)` -> la page d'album du scraper."""
    return {
        "tracks": [(s, t) for s, t, _n, _d in pistes],
        "playcounts": {s: n for s, _t, n, _d in pistes},
        "durations": {s: d for s, _t, _n, d in pistes},
    }


@pytest.fixture
def fade(data_manager):
    """Kanye West « Fade » : l'ID n'est plus servi, *The Life of Pablo* en porte deux."""
    a = artiste_en_base(data_manager, "Kanye West")
    t = Track(title="Fade", artist=a, genius_id=2307999, duration=199)
    t.id = data_manager.save_track(t)
    data_manager.update_track_spotify_id(t.id, "ANCIEN", source="genius_media")
    data_manager.record_spotify_streams(t.id, 303_596_733, "kworb")
    with data_manager.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO projets (id, artist_id, titre, spotify_album_ids) "
                "VALUES (1, :a, 'TLOP', 'ALB')"
            ),
            {"a": a.id},
        )
        conn.execute(
            text(
                "INSERT INTO releases (id, artist_id, title, identity_key, scope, projet_id) "
                "VALUES (1, :a, 'TLOP', 'k', 'own', 1)"
            ),
            {"a": a.id},
        )
        conn.execute(
            text("INSERT INTO release_tracks (release_id, track_id) VALUES (1, :t)"), {"t": t.id}
        )
    return t


def _par_l_album(dm, fiche, scraper, mort=(19_523_284, 199.6), budget=10):
    result = {**mod.resultat_vide(), "ids_morts": {"ANCIEN": mort}}
    return rs.remplacer_par_l_album(fiche.artist, dm, scraper, result, budget=budget)


VERSION = ("VERSION", "Fade", 284_178_114, 193.7)
SUITE = ("SUITE", "Fade", 19_522_824, 199.4)


def test_la_suite_de_l_id_mort_est_sur_l_album(data_manager, fade):
    """Même durée, même compteur : pas l'autre « Fade », au compteur bien plus haut."""
    scraper = _Scraper(ALB=_album(VERSION, SUITE))
    assert _par_l_album(data_manager, fade, scraper) == 1
    fiche = _relue(data_manager, fade)
    assert fiche.spotify_id == "SUITE" and scraper.lues == ["ALB"]
    assert fiche.streams.spotify_streams == 303_596_733  # Kworb, qui somme les deux, reste


@pytest.mark.parametrize(
    "pistes",
    [
        (VERSION,),
        (SUITE, ("SUITE2", "Fade", 19_522_824, 199.4)),
        (("X", "Wolves", 19_522_824, 199),),
    ],
)
def test_sans_suite_certaine_l_id_mort_se_constate(data_manager, fade, pistes):
    scraper = _Scraper(ALB=_album(*pistes))
    assert _par_l_album(data_manager, fade, scraper) == 0
    fiche = _relue(data_manager, fade)
    assert fiche.spotify_id == "ANCIEN" and fiche.streams.spotify_streams == 303_596_733
    # Constaté : le run suivant ne rouvre pas l'album.
    assert _par_l_album(data_manager, fade, scraper) == 0 and scraper.lues == ["ALB"]


def test_hors_budget_rien_n_est_constate(data_manager, fade):
    scraper = _Scraper(ALB=_album(SUITE))
    assert _par_l_album(data_manager, fade, scraper, budget=0) == 0 and scraper.lues == []
    assert _par_l_album(data_manager, fade, scraper) == 1
