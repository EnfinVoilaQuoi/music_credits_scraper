"""Lot B6 : l'`apple_music_id` que porte Genius se VÉRIFIE (iTunes lookup).

Cas réels mesurés le 2026-09-29 sur 40 fiches tirées au hasard. Aucun réseau.
"""

from src.api import itunes_api
from src.models import Artist, Track
from src.utils.apple_identity import fiche_concorde


def _t(titre, artiste, **kw):
    t = Track(title=titre, artist=Artist(name=artiste))
    for k, v in kw.items():
        setattr(t, k, v)
    return t


def test_genius_porte_des_faux_refuses_par_l_artiste():
    ok, motif = fiche_concorde(
        _t("Gold Digger", "Kanye West"), {"artistName": "Beau Monga", "trackName": "Gold Digger"}
    )
    assert not ok and "Beau Monga" in motif
    t = _t("Heartless", "Kid Cudi", primary_artist_name="Kanye West")
    assert not fiche_concorde(t, {"artistName": "Kris Allen", "trackName": "Heartless"})[0]


def test_un_invite_credite_dans_le_titre():
    """« Première Catégorie (Featuring Calbo Et Booba) » est crédité à Lino."""
    t = _t("Première catégorie", "Booba", primary_artist_name="Lino")
    fiche = {"artistName": "Lino", "trackName": "Première Catégorie (Featuring Calbo Et Booba)"}
    assert fiche_concorde(t, fiche)[0]
    t = _t("3.5.7", "Booba")
    assert fiche_concorde(t, {"artistName": "USKY & Booba", "trackName": "3.5.7"})[0]


def test_titre_et_duree_contredisent():
    t = _t("Stronger", "Kanye West", duration=311)
    assert not fiche_concorde(t, {"artistName": "Kanye West", "trackName": "Stronger (Live)"})[0]
    fiche = {"artistName": "Kanye West", "trackName": "Stronger", "trackTimeMillis": 250000}
    assert "durée" in fiche_concorde(t, fiche)[1]
    assert not fiche_concorde(t, None)[0]


class TestGeneriqueSurSonDisque:
    """Chaque disque a son « Intro » (Ninho, 2026-12-17 : celle d'*I.S.P.A.C 2*
    portait l'ID Apple de celle de *M.I.L.S 3*, que sa page Genius déclare)."""

    FICHE = {
        "artistName": "Ninho",
        "trackName": "Intro",
        "collectionName": "M.I.L.S 3 (Réédition)",
        "trackTimeMillis": 164000,
    }

    def test_l_intro_d_un_autre_disque_est_refusee(self):
        t = _t("Intro", "Ninho", album="I.S.P.A.C 2")
        ok, motif = fiche_concorde(t, self.FICHE)
        assert not ok and "titre générique" in motif

    def test_la_duree_d_apple_ne_se_corrobore_pas(self):
        t = _t("Intro", "Ninho", album="I.S.P.A.C 2")
        t.durations_observees = {"apple_music": 164, "legacy": 164, "youtube_video": 169}
        assert not fiche_concorde(t, self.FICHE)[0]

    def test_une_duree_independante_prouve(self):
        """Fababy « Outro », sortie aussi en single (« Outro - Single »)."""
        t = _t("Intro", "Ninho", album="I.S.P.A.C 2")
        t.durations_observees = {"youtube": 164}
        assert fiche_concorde(t, self.FICHE)[0]

    def test_son_disque_a_l_edition_et_a_la_graphie_pres(self):
        assert fiche_concorde(_t("Intro", "Ninho", album="M.I.L.S 3"), self.FICHE)[0]
        fiche = {**self.FICHE, "artistName": "Senamo"}
        fiche["collectionName"] = "Des lendemains sans nuages"
        t = _t("Intro", "Senamo", album="Des lendemains sans nuage")
        assert fiche_concorde(t, fiche)[0]

    def test_sans_album_ou_titre_propre_rien_ne_change(self):
        assert fiche_concorde(_t("Intro", "Ninho"), self.FICHE)[0]
        fiche = {**self.FICHE, "trackName": "Jefe"}
        assert fiche_concorde(_t("Jefe", "Ninho", album="Autre"), fiche)[0]


def test_lookup_par_lots_et_par_boutique(monkeypatch):
    """Un identifiant absent de la boutique FR est redemandé aux US."""
    demandes = []

    class _Resp:
        status_code = 200
        headers: dict = {}

        def __init__(self, results):
            self._r = results

        def raise_for_status(self):
            pass

        def json(self):
            return {"results": self._r}

    catalogue = {"fr": {"1": "A"}, "us": {"2": "B"}}

    def get(url, params, timeout):
        demandes.append((params["country"], params["id"]))
        ids = params["id"].split(",")
        return _Resp(
            [
                {"wrapperType": "track", "trackId": int(i), "trackName": n}
                for i, n in catalogue[params["country"]].items()
                if i in ids
            ]
        )

    # Sous le capteur (`requests_get` doit voir la réponse, sinon le verdict
    # serait `indeterminate` — une panne, et le lookup lèverait).
    monkeypatch.setattr("requests.get", get)
    monkeypatch.setattr(itunes_api, "_INTERVALLE_S", 0)
    trouves = itunes_api.ITunesAPI().lookup(["1", "2", "3"])
    assert set(trouves) == {"1", "2"}
    assert demandes == [("fr", "1,2,3"), ("us", "2,3")]
