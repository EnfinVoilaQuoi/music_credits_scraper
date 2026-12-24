"""Spotify sépare parfois deux compteurs qu'il additionnait (« Back Like That »,
2026-12-22) : le refus de la règle 2a tombe, et une ligne Kworb n'est plus
écartée sur une lecture périmée."""

from datetime import datetime, timedelta
from types import SimpleNamespace

from src.models import Artist, Track
from src.models.track import TrackSpotifyId
from src.services import politiques_revue as pol
from src.services import revue, revue_auto
from src.utils.compteurs_partages import compteurs_separes
from src.utils.update_kworb import update_kworb_streams
from tests.test_update_kworb import _Artist, _DataManager, _entry, _page, _Scraper, _track

_J = datetime(2026, 12, 22)


def test_deux_lectures_proches_et_distinctes():
    assert compteurs_separes((14_481_415, _J), (9_989_265, _J)) is True
    # La même courbe, lue à quelques jours d'écart.
    assert compteurs_separes((24_169_883, _J), (24_162_252, _J - timedelta(days=1))) is False


def test_des_lectures_eloignees_ne_se_comparent_pas():
    """L'original relu, le remix resté à novembre : rien n'est prouvé."""
    assert compteurs_separes((24_162_252, _J - timedelta(days=39)), (9_989_265, _J)) is None
    assert compteurs_separes(None, (9_989_265, _J)) is None


def _f(tid, titre, compteur, jour=_J, ailleurs=None):
    t = Track(title=titre, artist=Artist(name="Kanye West"))
    t.id, t.genius_id, t.spotify_id = tid, tid, f"S{tid}"
    t.streams.compte_sur = ailleurs
    return t, [
        SimpleNamespace(field="spotify_streams", source="spotify_web", value=compteur, seen_at=jour)
    ]


def _cas(*fiches):
    ctx = revue.contexte([t for t, _ in fiches])
    ctx.obs = {t.id: o for t, o in fiches}
    return revue.compteur_separe(fiches[0][0], ctx)


class TestDetecteur:
    def test_les_compteurs_separes_se_montrent_et_se_tranchent(self):
        a = _f(1, "Back Like That", 14_481_415, ailleurs="Back Like That (Remix)")
        motif, preuves = _cas(a, _f(2, "Back Like That (Remix)", 9_989_265))
        assert "séparés" in motif and preuves["autre"] == 2
        cas = revue.Cas("compteur_separe", 1, "Back Like That", motif, 0, preuves, "k")
        assert pol.arbitrage_compteur(cas, a[0], None).action == "recompter"

    def test_compteur_toujours_commun(self):
        a = _f(1, "Eazy", 120_385_638, ailleurs="Eazy (Remix)")
        assert _cas(a, _f(2, "Eazy (Remix)", 120_385_638)) is None

    def test_deux_fiches_au_titre_de_la_porteuse(self):
        """« The Way » de Mac Miller : une homonyme à 106 661 ne prouve rien si
        l'autre a toujours le compteur de la fiche."""
        a = _f(1, "The Way (Spanglish)", 645_874_869, ailleurs="The Way")
        assert _cas(a, _f(2, "The Way", 106_661), _f(3, "The Way", 645_874_869)) is None

    def test_sans_refus_rien(self):
        assert _cas(_f(1, "A", 5_000_000), _f(2, "B", 9_000_000)) is None


def test_le_correcteur_leve_le_refus_puis_le_retablit(data_manager):
    """De bout en bout : deux lectures du lecteur web, le correcteur, « Rétablir »."""
    from src.utils.corrections_fiches import memoriser_compteur_refuse

    artiste = Artist(name="Kanye West")
    data_manager.save_artist(artiste)
    ids = {}
    for titre, page, compteur in (
        ("Back Like That", 21061, 14_481_415),
        ("Back Like That (Remix)", 21098, 9_989_265),
    ):
        t = Track(title=titre, artist=artiste, genius_id=page)
        t.spotify_id = f"{page:022d}"
        ids[titre] = data_manager.save_track(t)
        if titre == "Back Like That":
            memoriser_compteur_refuse(
                t, t.spotify_id, "regle:compteur_partage", "Back Like That (Remix)"
            )
        data_manager.record_spotify_streams(ids[titre], compteur, "spotify_web")

    def lire():
        artiste.tracks = data_manager.get_artist_tracks(artiste.id)
        lue = next(x for x in artiste.tracks if x.title == "Back Like That")
        return lue.streams.spotify_streams, lue.streams.compte_sur

    assert lire() == (None, "Back Like That (Remix)")
    revue_auto.corriger(data_manager, artiste)
    assert lire() == (14_481_415, None)
    (correction,) = data_manager.corrections_revue(artiste.id)
    revue_auto.retablir(data_manager, artiste, correction)
    assert lire() == (None, "Back Like That (Remix)")


class TestRelectureAvantDEcarter:
    """« Back Like That (Remix) » : ligne à 10,0 M, 24,2 M lus en novembre."""

    def _lancer(self, vu_le, compteur, lu=24_169_883):
        dm = _DataManager([_track(1, "Back Like That (Remix)", spotify_id="PROPRE")])
        dm.lus = {"spotify_web": {1: lu}}
        dm.get_stream_observation_dates = lambda _s: {1: vu_le.isoformat()}
        demandes = []

        def relire(sid):
            demandes.append(sid)
            return compteur

        res = update_kworb_streams(
            _Artist(),
            dm,
            scraper=_Scraper(
                songs=_page([_entry("Back Like That - Remix", 9_982_986, 5, "AUTRE")])
            ),
            lire_identite=lambda _s: None,
            relire_compteur=relire,
        )
        return res, dm, demandes

    def test_lecture_perimee_refaite_la_ligne_compte(self):
        res, dm, demandes = self._lancer(datetime.now() - timedelta(days=39), 9_989_265)
        assert demandes == ["PROPRE"] and res["lignes_ecartees"] == []
        assert [
            (w[1], k["source"]) for w, k in zip(dm.streams_writes, dm.streams_kwargs, strict=True)
        ] == [
            (9_989_265, "spotify_web"),
            (9_982_986, "kworb"),
        ]

    def test_lecture_perimee_confirmee_la_ligne_reste_ecartee(self):
        res, _dm, demandes = self._lancer(datetime.now() - timedelta(days=39), 24_500_000)
        assert demandes == ["PROPRE"] and len(res["lignes_ecartees"]) == 1

    def test_lecture_fraiche_rien_n_est_relu(self):
        res, _dm, demandes = self._lancer(datetime.now() - timedelta(days=2), 9_989_265)
        assert demandes == [] and len(res["lignes_ecartees"]) == 1

    def test_spotify_muet_l_ancienne_lecture_vaut(self):
        res, _dm, demandes = self._lancer(datetime.now() - timedelta(days=39), None)
        assert demandes == ["PROPRE"] and len(res["lignes_ecartees"]) == 1


class TestRelectureAvantDEcarterUneAutreParution:
    """Kworb ne suit qu'une autre parution de la fiche, rapprochée par son ID
    d'édition : même relecture avant de retirer son compteur (2026-12-24)."""

    def _lancer(self, jours, compteur):
        fiche = _track(1, "Wanna Move", spotify_id="PROPRE")
        fiche.spotify_id_entries = [TrackSpotifyId(spotify_id="EDITION", source="manual")]
        dm = _DataManager([fiche])
        dm.lus = {"spotify_web": {1: 967_793}, "kworb": {1: 228_781}}
        vu_le = datetime.now() - timedelta(days=jours)
        dm.get_stream_observation_dates = lambda _s: {1: vu_le.isoformat()}
        demandes = []

        def relire(sid):
            demandes.append(sid)
            return compteur

        update_kworb_streams(
            _Artist(),
            dm,
            scraper=_Scraper(songs=_page([_entry("Wanna Move", 232_124, 28, "EDITION")])),
            lire_identite=lambda _s: None,
            relire_compteur=relire,
        )
        return [w[1] for w in dm.streams_writes], (1, "kworb") in dm.oublis, demandes

    def test_lecture_perimee_refaite_le_compteur_reste(self):
        """Spotify a séparé les deux parutions depuis la lecture."""
        assert self._lancer(39, 233_000) == ([233_000, 232_124], False, ["PROPRE"])

    def test_lecture_perimee_confirmee_le_compteur_part(self):
        assert self._lancer(39, 990_000) == ([990_000], True, ["PROPRE"])

    def test_lecture_fraiche_rien_n_est_relu(self):
        assert self._lancer(2, 233_000) == ([], True, [])

    def test_spotify_muet_l_ancienne_lecture_vaut(self):
        assert self._lancer(39, None) == ([], True, ["PROPRE"])

    def test_un_lien_tranche_a_la_main_ne_coute_pas_de_relecture(self, monkeypatch):
        import src.utils.update_kworb as uk

        monkeypatch.setattr(uk, "lien_tranche", lambda *_a: True)
        assert self._lancer(39, 990_000) == ([232_124], False, [])
