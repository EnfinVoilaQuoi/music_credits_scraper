"""Deux lectures du lecteur web au même nombre à l'unité : un compteur partagé,
sans parenté de titre exigée (décision utilisateur 2026-12-24)."""

from datetime import datetime, timedelta

import pytest

from src.models import Artist, Track
from src.services import politiques_revue as pol
from src.services import revue
from src.utils.cles_revue import cle_du_cas
from src.utils.compteurs_partages import jumeaux, paires_au_compteur_exact, titres_sans_rapport

_J = datetime(2026, 11, 10)
_N = 245_330_400


class TestPaires:
    def test_egales_a_l_unite_meme_si_l_une_a_ete_relue_depuis(self):
        """« Purple Hills » / « Purple Pills » : égales le 10, l'une relue le 14."""
        lues = {"A": [(_N, _J)], "B": [(_N, _J), (245_581_424, _J + timedelta(days=4))]}
        assert paires_au_compteur_exact(lues) == {frozenset("AB"): _N}

    def test_une_unite_d_ecart_n_est_pas_une_egalite(self):
        assert paires_au_compteur_exact({"A": [(_N, _J)], "B": [(_N + 1, _J)]}) == {}

    def test_plus_de_quatorze_jours(self):
        lues = {"A": [(_N, _J)], "B": [(_N, _J + timedelta(days=15))]}
        assert paires_au_compteur_exact(lues) == {}

    def test_sous_le_plancher_un_hasard(self):
        assert paires_au_compteur_exact({"A": [(49_207, _J)], "B": [(49_207, _J)]}) == {}

    def test_separes_depuis(self):
        """« Back Like That » : 24,2 M sur les deux, puis 14,5 M et 10,0 M."""
        apres = _J + timedelta(days=42)
        lues = {
            "A": [(24_169_883, _J), (14_481_415, apres)],
            "B": [(24_169_883, _J), (9_989_265, apres)],
        }
        assert paires_au_compteur_exact(lues) == {}


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Come On Everybody", "Cum On Everybody"),
        ("Purple Hills", "Purple Pills"),
        ("I'll Call Before I Come (feat. Gangsta Boo & Eco)", "I’ll Call B4 I Cum"),
        ("Calypso I", "Calypso II"),
        ("Oooooh", "Ooooh (feat. Young Scooter)"),
        ("Le monde à l’envers", "Un monde à l'envers, Pt. 2"),
    ],
)
def test_titres_qui_ont_un_rapport(a, b):
    assert not titres_sans_rapport(a, b)


def test_titres_sans_rapport():
    assert titres_sans_rapport("Cash (Remix)", "Attaque contre-attaque")


def _paire(ta, tb):
    fiches = []
    for i, titre in enumerate((ta, tb), 1):
        t = Track(title=titre, artist=Artist(name="Eminem"))
        t.id, t.genius_id, t.spotify_id = i, 10 + i, f"S{i}"
        t.streams.spotify_streams = _N
        fiches.append(t)
    fiches[1].release_date = "2001-06-05"
    fiches[0].release_date = "2001-07-05"
    ctx = revue.contexte(fiches)
    ctx.lectures_web = {"S1": [(_N, _J)], "S2": [(_N, _J)]}
    return fiches, ctx


def _juger(track, ctx, lire=lambda _s: None, **de_plus):
    motif, preuves = revue.compteur_partage(track, ctx)
    cas = revue.Cas("compteur_partage", track.id, track.title, motif, 0, preuves | de_plus, "k")
    return pol.politique_compteur_partage(lire)(cas, track, ctx)


class TestDuDetecteurALaRegle:
    def test_une_seule_fiche_garde_le_compteur(self):
        (a, b), ctx = _paire("Purple Hills", "Purple Pills")
        assert _juger(a, ctx).action == "partager_compteur"
        assert _juger(b, ctx).action == "normal"

    def test_kworb_compte_deux_morceaux(self):
        """« Deuces (Remix) » : 17 561 484 lus sur les deux ID, mais Kworb en
        compte 22,8 M à l'une — ce n'est pas le même compteur."""
        (a, b), ctx = _paire("Deuces (Remix)", "Deuces (Drake Remix)")
        b.streams.spotify_streams = int(_N * 1.3)
        assert revue.compteur_partage(a, ctx) is None

    def test_titres_sans_rapport_a_l_humain(self):
        """Ideal J : même si Spotify sert à chacun son titre."""
        (a, b), ctx = _paire("Cash (Remix)", "Attaque contre-attaque")
        servis = {"S1": {"name": "Cash (Remix)"}, "S2": {"name": "Attaque contre-attaque"}}
        assert "titres sans rapport" in revue.compteur_partage(a, ctx)[0]
        assert _juger(a, ctx, servis.get) is None and _juger(b, ctx, servis.get) is None

    def test_un_id_faux_se_retire_encore(self):
        """L'égalité ne cache pas l'ID d'un autre morceau (Diam's)."""
        (a, _b), ctx = _paire("Freestyle Dans ma bulle", "Dans ma bulle")
        arbitrage = _juger(a, ctx, lambda _s: {"name": "Dans Ma Bulle"}, paroles=0.05)
        assert arbitrage.action == "retirer_spotify"

    def test_paroles_differentes_et_page_illisible_on_attend(self):
        (a, _b), ctx = _paire("Purple Hills", "Purple Pills")
        assert _juger(a, ctx, paroles=0.05) is None

    def test_un_verdict_deja_rendu_tient(self):
        """Les preuves nouvelles n'entrent pas dans la clé du cas."""
        (a, _b), ctx = _paire("Cash (Remix)", "Attaque contre-attaque")
        _motif, preuves = revue.compteur_partage(a, ctx)
        avant = {
            k: v for k, v in preuves.items() if k not in ("compteur_exact", "titres_sans_rapport")
        }
        assert len(avant) == len(preuves) - 2 and cle_du_cas(a, preuves) == cle_du_cas(a, avant)


def test_les_lectures_du_seul_lecteur_web(data_manager):
    artiste = Artist(name="Eminem")
    data_manager.save_artist(artiste)
    t = Track(title="Purple Hills", artist=artiste, genius_id=94652)
    t.spotify_id = "4Vx3lC2E2wr3ZlT7pA2jOT"
    tid = data_manager.save_track(t)
    data_manager.record_spotify_streams(tid, _N, "spotify_web")
    data_manager.record_spotify_streams(tid, _N + 9, "kworb")
    lues = data_manager.lectures_web_par_id([t.spotify_id, None])
    assert [v for v, _lu in lues.pop(t.spotify_id)] == [_N] and not lues
    assert data_manager.lectures_web_par_id([]) == {}


class TestJumeaux:
    def test_deja_partages(self):
        (a, b), _ctx = _paire("Eazy", "Eazy (Remix)")
        a.streams.spotify_streams, a.streams.compte_sur = None, "Eazy (Remix)"
        assert jumeaux([a, b], {}) == {"S1": {"S2"}, "S2": {"S1"}}

    def test_titres_parents_dans_la_fenetre(self):
        (a, b), _ctx = _paire("Eazy", "Eazy (Remix)")
        assert jumeaux([a, b], {}) == {"S1": {"S2"}, "S2": {"S1"}}
        b.streams.spotify_streams = _N * 2
        assert jumeaux([a, b], {}) == {}

    def test_sans_parente_il_faut_l_egalite_lue(self):
        (a, b), ctx = _paire("Purple Hills", "Purple Pills")
        assert jumeaux([a, b], {}) == {}
        assert jumeaux([a, b], ctx.lectures_web) == {"S1": {"S2"}, "S2": {"S1"}}


class TestPageKworbPartielle:
    """« In the Morning » : 279 M chez J. Cole, 267 chez Drake, dont la page ne liste
    qu'un des deux envois (revue du 2026-12-25, P2)."""

    def _soeurs(self, dm, *noms):
        ids = []
        for nom in noms:
            artiste = Artist(name=nom)
            dm.save_artist(artiste)
            t = Track(title="In the Morning", artist=artiste, genius_id=2414)
            ids.append(dm.save_track(t))
        return ids

    def _streams(self, dm, *tids):
        return [dm.get_stream_observation_values("kworb").get(t) for t in tids]

    def test_la_somme_la_plus_complete_reste(self, data_manager):
        cole, drake = self._soeurs(data_manager, "J. Cole", "Drake")
        data_manager.record_spotify_streams(cole, 279, "kworb", "2026-12-21", daily_streams=9)
        assert data_manager.record_spotify_streams(drake, 267, "kworb", "2026-12-22")
        assert self._streams(data_manager, cole, drake) == [279, 279]
        data_manager.record_spotify_streams(drake, 280, "kworb", "2026-12-23")
        assert self._streams(data_manager, cole, drake) == [280, 280]

    def test_une_correction_finit_par_passer(self, data_manager):
        cole, drake = self._soeurs(data_manager, "J. Cole", "Drake")
        data_manager.record_spotify_streams(cole, 279, "kworb", "2026-12-01")
        data_manager.record_spotify_streams(drake, 267, "kworb", "2026-12-20")
        assert self._streams(data_manager, cole) == [267]  # trop vieille pour tenir
        data_manager.record_spotify_streams(drake, 90, "kworb", "2026-12-21")
        assert self._streams(data_manager, cole) == [90]  # trop loin : un autre compte

    def test_une_fiche_seule_suit_sa_page(self, data_manager):
        (cole,) = self._soeurs(data_manager, "J. Cole")
        data_manager.record_spotify_streams(cole, 279, "kworb", "2026-12-21")
        data_manager.record_spotify_streams(cole, 267, "kworb", "2026-12-22")
        assert self._streams(data_manager, cole) == [267]
