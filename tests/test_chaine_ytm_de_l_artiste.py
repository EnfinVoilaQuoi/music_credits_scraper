"""La chaîne YouTube Music d'un artiste est la SIENNE (décision utilisateur 2026-12-22).

Le vote sur ses vidéos élisait la chaîne d'un groupe ou d'un partenaire : André 3000
affichait les 42 M d'auditeurs d'OutKast, et ses albums n'étaient jamais lus.
"""

from collections import Counter
from types import SimpleNamespace

import pytest

import src.utils.update_ytmusic as mod
from src.models import Artist, TrackVideo
from tests.aides_ytm import constats  # noqa: F401 — fixture d'office


def _t(*chaines, album="Alb", titre="T"):
    videos = [
        TrackVideo(video_id=f"{cid}{i}", url="u", channel=nom, channel_id=cid)
        for i, (cid, nom) in enumerate(chaines)
    ]
    return SimpleNamespace(title=titre, album=album, videos=videos, youtube_url=None)


def _page(nom, albums=("Alb",), auditeurs=1000):
    return {
        "albums": [{"title": a, "browseId": f"B_{a}"} for a in albums],
        "monthly_listeners": auditeurs,
        "nom": nom,
    }


class _API:
    def __init__(self, pages, recherche=()):
        self.pages, self.recherche, self.lues = pages, list(recherche), Counter()

    def get_artist_info(self, cid):
        self.lues[cid] += 1
        return self.pages.get(cid, {"albums": [], "monthly_listeners": None})

    def get_artist_channel_candidates(self, nom):
        return self.recherche


class _DM:
    def __init__(self, pin=(None, None), alias=()):
        self.pin, self.alias = pin, set(alias)

    def get_artist_ytm_channel_info(self, _id):
        return self.pin

    def noms_de_lartiste(self, _id, nom):
        return {nom} | self.alias


@pytest.fixture
def vote(monkeypatch):
    elue = {"id": None}
    monkeypatch.setattr(mod, "_infer_channel_from_youtube_links", lambda *a, **k: elue["id"])
    return elue


def _choisir(api, dm, tracks=(), nom="André 3000"):
    return mod.choisir_le_canal(api, SimpleNamespace(id=1, name=nom), dm, list(tracks), {"alb"})


class TestChoixDuCanal:
    def test_la_chaine_du_groupe_cede_a_la_sienne(self, vote):
        api = _API({"UCout": _page("OutKast"), "UCandre": _page("André 3000", auditeurs=171)})
        fiches = [_t(("UCout", "OutKast - Topic")), _t(("UCandre", "André 3000 - Topic"))]
        c = _choisir(api, _DM(("UCout", "inferred")), fiches)
        assert (c.channel_id, c.info["monthly_listeners"], c.source) == ("UCandre", 171, "inferred")
        assert c.pin_a_retirer and c.pin_d_un_autre

    def test_la_page_dit_son_artiste_meme_ouverte_par_une_chaine_de_clips(self, vote):
        """« 113VEVO » est la page de 113 ; épinglée chez Rim'K, elle est d'un autre."""
        api = _API({"UCvevo": _page("113"), "UCrimk": _page("Rim'K")})
        dm = _DM(("UCvevo", "inferred"))
        c = _choisir(api, dm, nom="113")
        assert c.channel_id == "UCvevo" and c.epingle and not c.pin_a_retirer
        c = _choisir(api, dm, [_t(("UCrimk", "Rim'k"))], nom="Rim’K")
        assert c.channel_id == "UCrimk"

    def test_une_page_mal_etiquetee_reste_a_sa_chaine(self, vote):
        """YouTube Music appelle « DA » la page de DA Uzi ; sa chaîne, elle, le nomme."""
        api = _API({"UCda": _page("DA"), "UCautre": _page("Boosie")})
        fiches = [_t(("UCda", "DA Uzi"), ("UCautre", "Boosie - Topic"))]
        assert _choisir(api, _DM(("UCda", "inferred")), fiches, nom="DA Uzi (FRA)").epingle
        c = _choisir(api, _DM(("UCautre", "inferred")), fiches, nom="DA Uzi (FRA)")
        assert c.channel_id == "UCda" and c.pin_d_un_autre

    def test_une_saisie_manuelle_n_est_jamais_jugee(self, vote):
        api = _API({"UCout": _page("OutKast"), "UCandre": _page("André 3000")})
        fiches = [_t(("UCandre", "André 3000 - Topic"))]
        c = _choisir(api, _DM(("UCout", "manual")), fiches)
        assert (c.channel_id, c.source) == ("UCout", "manual") and not c.pin_a_retirer

    def test_un_alias_confirme_est_lui(self, vote):
        api = _API({"UCmac": _page("Mac Miller")})
        dm = _DM(("UCmac", "inferred"), alias={"Mac Miller"})
        assert _choisir(api, dm, nom="Larry Fisherman").epingle

    def test_une_page_non_lue_ne_prouve_rien(self, vote):
        """Bridage : la page n'annonce personne. Les auditeurs ne partent pas."""
        c = _choisir(_API({}), _DM(("UCout", "inferred")))
        assert not c.pin_a_retirer and not c.pin_d_un_autre and not c.sans_chaine_a_lui
        assert c.channel_id == "UCout"

    def test_sans_chaine_a_lui_aucun_chiffre(self, vote):
        vote["id"] = "UCisha"
        api = _API({"UCisha": _page("ISHA"), "UCautre": _page("Boosie")}, [("UCautre", "Boosie")])
        c = _choisir(api, _DM(("UCisha", "inferred")), nom="Lucci")
        assert c.info is None and c.sans_chaine_a_lui and c.pin_d_un_autre and c.pin_a_retirer

    def test_le_vote_reste_quand_sa_page_est_la_sienne(self, vote):
        vote["id"] = "UClabel"
        c = _choisir(_API({"UClabel": _page("Hugo TSR ")}), _DM(), nom="Hugo TSR")
        assert c.channel_id == "UClabel" and c.source == "inferred"

    def test_l_homonyme_se_departage_par_les_albums(self, vote):
        api = _API({"UC1": _page("Django", ("Djangology",)), "UC2": _page("Django", ("Alb",))})
        fiches = [_t(("UC1", "Django - Topic"), ("UC2", "Django - Topic"))]
        assert _choisir(api, _DM(), fiches, nom="Django").channel_id == "UC2"


def test_les_chaines_a_son_nom_les_plus_frequentes_d_abord():
    fiches = [
        _t(("UCa", "Orelsan - Topic"), ("UCb", "orelsan"), ("UCx", "OrelSan & Gringe")),
        _t(("UCa", "Orelsan - Topic"), ("UCy", "Casseurs Flowters - Topic")),
    ]
    trouvees = mod.chaines_a_son_nom(fiches, frozenset({mod._cle_de_nom("OrelSan")}))
    assert [c for c, _ in trouvees] == ["UCa", "UCb"]


def test_le_run_retire_les_auditeurs_de_l_autre_et_epingle_la_sienne(monkeypatch, vote):
    from tests import test_ytmusic_identity_gate as gate

    titres = ["A", "B", "C", "D"]
    api = gate.FakeAPI(
        channel_albums={"UCmoi": [{"title": "Alb", "browseId": "B"}]}, raw={"B": gate._raw(titres)}
    )
    lire = api.get_artist_info
    noms = {"UCautre": "Jungle Jack", "UCmoi": "Isha"}
    api.get_artist_info = lambda cid: {**lire(cid), "nom": noms.get(cid)}
    fiches = [gate._track(i, t) for i, t in enumerate(titres)]
    fiches[0].videos = _t(("UCmoi", "Isha - Topic")).videos
    dm = gate.FakeDM(fiches, channel_info=("UCautre", "inferred"))
    monkeypatch.setattr(mod, "YTMusicAPI", lambda: api)
    resultat = mod.update_ytmusic_streams(gate._ARTIST, dm)
    assert dm.auditeurs_oublies and dm.cleared
    assert resultat["identity"]["status"] == "ok"
    assert dm.set_calls == [("UCmoi", "inferred")] and dm.monthly_writes == [1000]


def test_oublier_les_auditeurs_garde_ceux_de_spotify(data_manager):
    a = Artist(name="André 3000")
    a.id = data_manager.save_artist(a)
    data_manager.update_artist_monthly_listeners(a.id, spotify_listeners=1000)
    data_manager.update_artist_monthly_listeners(a.id, ytm_listeners=42_000)
    data_manager.update_artist_monthly_listeners(a.id, spotify_listeners=1100, ytm_listeners=43_000)
    assert data_manager.oublier_auditeurs_ytm(a.id)
    relu = data_manager.get_artist_by_name(a.name)
    assert (relu.spotify_monthly_listeners, relu.ytm_monthly_listeners) == (1100, None)
    historique = data_manager.get_monthly_listeners_history(a.id)
    assert sorted(h["spotify_listeners"] for h in historique) == [1000, 1100]
    assert all(h["ytm_listeners"] is None for h in historique)
