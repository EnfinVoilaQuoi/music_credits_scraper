"""Pages Genius SUPPRIMÉES (2026-11-23) : le « Oops! Page not found » reconnu
au crawl, constat daté sans rien effacer, désactivation en fin de cycle des
seules pages sans identifiant de plateforme, retour de la page (même ID qui
répond, ou page recréée sous un autre ID) — `services.pages_supprimees`."""

from datetime import datetime, timedelta

import pytest

from src.models import Artist, Track
from src.models.track import Credit, CreditRole
from src.observability.repository import ABSENCE_LISTE_GENIUS
from src.scrapers import genius_scraper_v3
from src.scrapers.genius_scraper_v3 import GeniusScraperV3, page_introuvable
from src.services import credits, pages_supprimees
from src.services import runtime as module_runtime
from src.services.pages_supprimees import MOTIF_PAGE_SUPPRIMEE, ORIGINE_REGLE
from src.utils import disabled_tracks_manager as dtm
from src.utils.disabled_tracks_manager import DisabledTracksManager

_A = Artist(name="Logic")

#: Extrait de la page servie pour https://genius.com/Logic-summer-99-lyrics
#: (brut `genius_scrape`, lu le 2026-11-23 : ~350 Ko, sans conteneur de paroles).
_PAGE_INTROUVABLE = """<!DOCTYPE html><html><head><title>Burrr! | Genius</title></head>
<body><div class="global_messages"><!----></div>
<div class="render_404">
  <img class="render_404-image" src="https://assets.genius.com/images/winking_sgnarly.gif">
  <h1 class="render_404-headline">Oops! Page not found</h1>
  <p>Sorry, we didn't mean for that to happen!</p>
</div></body></html>"""

_PAGE_LUE = """<html><body>
<div data-lyrics-container="true">[Couplet 1]<br/>Un deux trois quatre cinq six</div>
<div class="Credit__Container-x"><div class="Credit__Label-x">Producer</div>
<div class="Credit__Contributor-x">6ix</div></div>
</body></html>"""


def _fiche(tid, titre=None, **kw):
    t = Track(title=titre or f"Titre {tid}", artist=_A)
    t.id = tid
    t.genius_id = 1000 + tid
    t.genius_url = f"https://genius.com/logic-{tid}-lyrics"
    for k, v in kw.items():
        setattr(t, k, v)
    return t


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setattr(dtm, "DATA_DIR", tmp_path)
    return DisabledTracksManager()


class _Constats:
    """Les constats d'absence en mémoire (`runtime.constater_absences` /
    `absences_recentes`) : la base n'est pas en jeu ici."""

    def __init__(self, monkeypatch):
        self.poses: dict[int, datetime] = {}
        #: Pages vivantes hors de la liste de l'artiste (D13).
        self.hors_liste: dict[int, datetime] = {}
        self.appels: list = []
        monkeypatch.setattr(module_runtime, "constater_absences", self._constater)
        monkeypatch.setattr(module_runtime, "absences_recentes", self._recentes)

    def _constater(self, rt, cle, poser, retirer=()):
        poser, retirer = list(poser), list(retirer)
        self.appels.append((cle, poser, retirer))
        magasin = {
            module_runtime.ABSENCE_PAGE_GENIUS: self.poses,
            ABSENCE_LISTE_GENIUS: self.hors_liste,
        }.get(cle)
        if magasin is None:
            return
        magasin.update(poser)
        for tid in retirer:
            magasin.pop(tid, None)

    def _recentes(self, rt, sources):
        if ABSENCE_LISTE_GENIUS in sources:
            return {tid: {ABSENCE_LISTE_GENIUS} for tid in self.hors_liste}
        if module_runtime.ABSENCE_PAGE_GENIUS not in sources:
            return {}
        return {tid: {module_runtime.ABSENCE_PAGE_GENIUS} for tid in self.poses}


@pytest.fixture
def constats(monkeypatch):
    return _Constats(monkeypatch)


def _scraper(monkeypatch, html):
    s = GeniusScraperV3.__new__(GeniusScraperV3)
    s.derniers_ecarts_api = None
    s._crawl_page = lambda **kw: html
    monkeypatch.setattr(genius_scraper_v3.time, "sleep", lambda *_: None)
    return s


class TestDetection:
    def test_la_page_introuvable_est_reconnue(self):
        assert page_introuvable(_PAGE_INTROUVABLE)

    def test_une_page_lue_ne_l_est_pas(self):
        assert not page_introuvable(_PAGE_LUE)
        assert not page_introuvable(None) and not page_introuvable("")

    def test_le_mot_seul_dans_des_paroles_ne_suffit_pas(self):
        html = '<div data-lyrics-container="true">render_404 Oops! Page not found</div>'
        assert not page_introuvable(html)


class TestScrapeSansRienEffacer:
    def _fiche_pleine(self):
        t = _fiche(1)
        t.credits = [Credit(name="6ix", role=CreditRole.PRODUCER, source="genius")]
        t.lyrics.text = "[Couplet]\nDes paroles déjà lues"
        t.lyrics.present = True
        t.last_scraped = datetime(2026, 1, 1)
        t.album = "Young Sinatra"
        return t

    def test_les_credits_et_paroles_en_base_restent(self, monkeypatch):
        s = _scraper(monkeypatch, _PAGE_INTROUVABLE)
        t = self._fiche_pleine()
        assert s.scrape_track_credits(t) == []
        assert s.derniere_page_introuvable
        assert [c.name for c in t.credits] == ["6ix"]
        assert t.lyrics.text == "[Couplet]\nDes paroles déjà lues" and t.lyrics.present
        # Pas lue : la date de lecture des crédits ne bouge pas.
        assert t.last_scraped == datetime(2026, 1, 1)

    def test_le_lot_compte_un_constat_pas_un_echec(self, monkeypatch):
        s = _scraper(monkeypatch, _PAGE_INTROUVABLE)
        res = s.scrape_multiple_tracks([self._fiche_pleine()])
        assert res["introuvables"] == [1]
        assert res["failed"] == 0 and res["success"] == 0

    def test_les_paroles_ne_sont_pas_videes(self, monkeypatch):
        s = _scraper(monkeypatch, _PAGE_INTROUVABLE)
        t = _fiche(2)
        t.lyrics.present = None
        res = s.scrape_lyrics_batch([t])
        assert res["introuvables"] == [2] and res["failed"] == 0
        assert t.lyrics.present is None

    def test_une_page_lue_reste_une_lecture(self, monkeypatch):
        s = _scraper(monkeypatch, _PAGE_LUE)
        t = _fiche(3)
        s.scrape_track_credits(t)
        assert not s.derniere_page_introuvable and t.last_scraped is not None


class TestConstat:
    def test_la_cle_fait_taire_les_credits_genius_pas_les_paroles(self):
        cle = module_runtime.ABSENCE_PAGE_GENIUS
        assert cle in module_runtime.SOURCES_DU_MANQUE[module_runtime.Manque.CREDITS_GENIUS]
        assert cle not in module_runtime.SOURCES_DU_MANQUE[module_runtime.Manque.PAROLES]

    def test_l_etape_credits_pose_le_constat(self, monkeypatch, constats):
        monkeypatch.setattr(module_runtime, "morceaux_en_echec", lambda rt, sources: set())
        perdue, lue = _fiche(1), _fiche(2)
        perdue.credits = [Credit(name="6ix", role=CreditRole.PRODUCER, source="genius")]
        constats.poses[2] = datetime.now() - timedelta(days=1)  # page revenue

        class _Genius:
            def scrape_multiple_tracks(self, tracks, progress_callback=None, should_stop=None):
                lue.last_scraped = datetime.now()
                return {"success": 1, "failed": 0, "errors": [], "introuvables": [1]}

            def close(self):
                pass

        clients = credits.Clients(genius=lambda: _Genius())
        opts = credits.OptionsCredits(
            genius=True,
            discogs=False,
            youtube=False,
            paroles_genius=False,
            paroles_ytm=False,
            sync_lrclib=False,
            sync_ytm=False,
            force_credits=True,
        )
        rt = type("Rt", (), {"data_manager": None, "disabled": None})()
        monkeypatch.setattr(credits, "_sauver", lambda rt, a, t, bilan: bilan)
        monkeypatch.setattr(credits, "_phase_albums", lambda *a, **k: None)
        bilan = credits.run(rt, _A, [perdue, lue], opts, credits.Hooks(), clients)
        assert bilan.genius_introuvables == 1
        assert set(constats.poses) == {1}  # posé pour la perdue, levé pour la revenue
        assert [c.name for c in perdue.credits] == ["6ix"]

    def test_la_phase_des_paroles_ne_rouvre_pas_une_page_supprimee(self, constats):
        constats.poses[1] = datetime.now()
        rt = object()
        a, b = _fiche(1), _fiche(2)
        assert credits.sans_page_supprimee(rt, [a, b], force=False) == [b]
        # Forcé (ou sans délais) : on redemande.
        assert credits.sans_page_supprimee(rt, [a, b], force=True) == [a, b]


class TestDesactivation:
    def test_seule_la_page_sans_identifiant_est_desactivee(self):
        nue, deezer, spotify, apple = (
            _fiche(1),
            _fiche(2, deezer_id=5),
            _fiche(3, spotify_id="x"),
            _fiche(4, apple_music_id="9"),
        )
        vivante = _fiche(5)
        pages = pages_supprimees.a_desactiver(
            [nue, deezer, spotify, apple, vivante], set(), {1, 2, 3, 4}
        )
        assert pages == [nue]

    def test_en_fin_de_cycle_avec_son_motif(self, manager, constats):
        constats.poses[1] = datetime.now()
        rt = type("Rt", (), {"disabled": manager, "data_manager": _DM()})()
        assert pages_supprimees.desactiver_pages_supprimees(rt, _A, [_fiche(1), _fiche(2)]) == 1
        assert manager.load_disabled_tracks("Logic") == {1}
        motif = manager.load_motifs("Logic")[1]
        assert motif["motif"] == MOTIF_PAGE_SUPPRIMEE and motif["origine"] == ORIGINE_REGLE

    def test_une_page_reactivee_a_la_main_ne_l_est_plus(self, manager, constats):
        constats.poses[1] = datetime.now()
        rt = type("Rt", (), {"disabled": manager, "data_manager": _DM()})()
        pages_supprimees.desactiver_pages_supprimees(rt, _A, [_fiche(1)])
        manager.save_disabled_tracks("Logic", set())  # réactivée dans l'IHM
        assert pages_supprimees.desactiver_pages_supprimees(rt, _A, [_fiche(1)]) == 0
        assert manager.load_disabled_tracks("Logic") == set()

    def test_le_cycle_la_desactive_apres_identite_credits_streams(self, monkeypatch):
        from src.services import cycle
        from src.services.runtime import Bilan

        appels = []
        monkeypatch.setattr(
            pages_supprimees, "desactiver_pages_supprimees", lambda *a: appels.append(a) or 3
        )
        rt = type("Rt", (), {"disabled": object()})()
        a = Artist(name="Logic")
        a.tracks = []
        incomplet = cycle.BilanCycle(etapes={"identite": Bilan(), "credits": Bilan()})
        cycle._desactiver_pages_supprimees(rt, a, incomplet)
        assert appels == []
        complet = cycle.BilanCycle(etapes={e: Bilan() for e in ("identite", "credits", "streams")})
        cycle._desactiver_pages_supprimees(rt, a, complet)
        assert complet.pages_supprimees_desactivees == 3


class _Api:
    def __init__(self, repondent):
        self.repondent = set(repondent)
        self.appels = []

    def page_repond(self, genius_id, track_id=None):
        self.appels.append(genius_id)
        return genius_id in self.repondent


class TestMemePageQuiRevient:
    def test_la_page_qui_repond_est_reactivee_et_son_constat_leve(self, manager, constats):
        manager.desactiver("Logic", {1, 2}, MOTIF_PAGE_SUPPRIMEE, ORIGINE_REGLE)
        constats.poses.update({1: datetime.now(), 2: datetime.now()})
        api = _Api({1001})
        rt = type("Rt", (), {"disabled": manager, "genius_api": api})()
        n = pages_supprimees.reactiver_pages_revenues(rt, _A, [_fiche(1), _fiche(2)])
        assert n == 1
        assert manager.load_disabled_tracks("Logic") == {2}
        assert set(constats.poses) == {2}

    def test_une_desactivation_a_la_main_n_est_jamais_levee(self, manager, constats):
        manager.save_disabled_tracks("Logic", {1})
        api = _Api({1001})
        rt = type("Rt", (), {"disabled": manager, "genius_api": api})()
        assert pages_supprimees.reactiver_pages_revenues(rt, _A, [_fiche(1)]) == 0
        assert manager.load_disabled_tracks("Logic") == {1} and api.appels == []


class _DM:
    def __init__(self):
        self.rattachees = []

    def pages_candidates(self):
        return {}

    def rattacher_page_genius(self, track_id, **kw):
        self.rattachees.append((track_id, kw["genius_id"]))
        return True


def _page_neuve(gid, titre, **kw):
    t = Track(title=titre, artist=_A)
    t.genius_id = gid
    t.genius_url = f"https://genius.com/logic-{gid}-lyrics"
    for k, v in kw.items():
        setattr(t, k, v)
    return t


class TestPageRecreee:
    def test_meme_titre_au_juge(self):
        assert pages_supprimees.meme_titre("Summer '99", "Summer 99")
        assert pages_supprimees.meme_titre("Make Her Say (I Poke Her Face)", "Make Her Say")
        assert not pages_supprimees.meme_titre("Summer '99 (Remix)", "Summer '99")
        assert not pages_supprimees.meme_titre("Pieces pt. 2", "Pieces")

    def test_une_seule_fiche_au_meme_titre_est_rattachee(self):
        fiche = _fiche(1, "Summer '99")
        page = _page_neuve(9, "Summer 99")
        r = pages_supprimees.pages_recreees([page], [fiche, _fiche(2, "Autre")], {1})
        assert r.rattacher == [(page, fiche)] and r.a_trancher == []

    def test_une_page_connue_n_est_pas_une_recreation(self):
        fiche = _fiche(1, "Summer '99")
        page = _page_neuve(1001, "Summer '99")
        assert pages_supprimees.pages_recreees([page], [fiche], {1}).rattacher == []

    def test_deux_fiches_au_meme_titre_on_ne_devine_pas(self):
        a, b = _fiche(1, "Intro"), _fiche(2, "Intro")
        page = _page_neuve(9, "Intro", album="X")
        a.album = b.album = "X"
        r = pages_supprimees.pages_recreees([page], [a, b], {1, 2})
        assert r.rattacher == [] and r.a_trancher == [(page, [a, b])]

    def test_un_titre_seulement_proche_est_a_trancher(self):
        fiche = _fiche(1, "Summer '99")
        page = _page_neuve(9, "Summer '99 (Live)")
        r = pages_supprimees.pages_recreees([page], [fiche], {1})
        assert r.rattacher == [] and r.a_trancher == [(page, [fiche])]

    def test_un_generique_exige_le_meme_disque(self):
        fiche = _fiche(1, "Intro", album="Under Pressure")
        page = _page_neuve(9, "Intro", album="The Incredible True Story")
        assert pages_supprimees.pages_recreees([page], [fiche], {1}).rattacher == []

    def test_seule_une_fiche_a_la_page_supprimee_est_candidate(self):
        page = _page_neuve(9, "Summer '99")
        r = pages_supprimees.pages_recreees([page], [_fiche(1, "Summer '99")], set())
        assert r.rattacher == [] and r.a_trancher == []

    def test_rattachee_la_fiche_est_reactivee(self, manager, constats):
        manager.desactiver("Logic", {1}, MOTIF_PAGE_SUPPRIMEE, ORIGINE_REGLE)
        manager.save_disabled_tracks("Logic", {1, 3})  # 3 : à la main
        constats.poses.update({1: datetime.now(), 3: datetime.now()})
        dm = _DM()
        rt = type("Rt", (), {"disabled": manager, "data_manager": dm})()
        existants = [_fiche(1, "Summer '99"), _fiche(3, "Gang Related")]
        nouveaux = [_page_neuve(9, "Summer 99"), _page_neuve(8, "Gang Related")]
        faits = pages_supprimees.rattacher_pages_recreees(rt, _A, nouveaux, existants)
        # La fiche désactivée à la main n'est pas candidate.
        assert dm.rattachees == [(1, 9)] and len(faits) == 1
        assert manager.load_disabled_tracks("Logic") == {3}
        assert set(constats.poses) == {3}

    def test_une_fiche_active_au_constat_recent_reprend_aussi_sa_page(self, manager, constats):
        """Une fiche gardée par un identifiant de plateforme (jamais désactivée)
        reprend la page recréée de la même façon."""
        constats.poses[1] = datetime.now()
        dm = _DM()
        rt = type("Rt", (), {"disabled": manager, "data_manager": dm})()
        fiche = _fiche(1, "Summer '99", spotify_id="abc")
        faits = pages_supprimees.rattacher_pages_recreees(
            rt, _A, [_page_neuve(9, "Summer '99")], [fiche]
        )
        assert dm.rattachees == [(1, 9)] and faits


class TestPairesAuPanneau:
    """La paire que la discographie ne rattache pas va au panneau ♊
    (décision utilisateur 2026-11-23), désactivées comprises."""

    def test_la_page_vivante_plus_recente_au_meme_titre_porte_le_cas(self):
        morte, vivante = _fiche(1, "Summer '99", album="X"), _fiche(5, "Summer '99", album="X")
        p = pages_supprimees.paires_au_panneau([morte, vivante], {1}, {1})
        assert p == {5: {"autre": 1, "page_recreee": True}}

    def test_une_page_plus_ancienne_n_est_pas_une_recreation(self):
        morte, vivante = _fiche(5, "Summer '99"), _fiche(1, "Summer '99")
        assert pages_supprimees.paires_au_panneau([morte, vivante], {5}, set()) == {}

    def test_un_titre_seulement_proche_ou_un_autre_disque_ne_va_pas_au_panneau(self):
        """Simulé le 2026-11-23 : le titre de base rapprochait 37 paires, presque
        toutes deux morceaux (remixes nommés différents, freestyles)."""
        morte = _fiche(1, "Flashing Lights (Diplo Remix)", album="Sky High")
        remix = _fiche(5, "Flashing Lights (Original)")
        autre_disque = _fiche(6, "Anamnèse", album="Klassik")
        morte2 = _fiche(2, "Anamnèse", album="Noctambus")
        fiches = [morte, morte2, remix, autre_disque]
        assert pages_supprimees.paires_au_panneau(fiches, {1, 2}, {1, 2}) == {}

    def test_une_page_desactivee_a_la_main_ne_porte_pas_de_cas(self):
        morte, vivante = _fiche(1, "Summer '99"), _fiche(5, "Summer '99")
        assert pages_supprimees.paires_au_panneau([morte, vivante], {1}, {1, 5}) == {}

    def test_le_detecteur_montre_la_fiche_desactivee(self):
        from src.services import revue

        morte, vivante = _fiche(1, "Summer '99", album="X"), _fiche(5, "Summer '99", album="X")
        ctx = revue.contexte([vivante])
        ctx.fusions = {5: {"autre": 1, "page_recreee": True}}
        ctx.pages_supprimees = {1: morte}
        message, preuves = revue.meme_enregistrement(vivante, ctx)
        assert "supprimée" in message and preuves["autres"] == [1]
        assert preuves["empreinte"] == "g1001"

    def test_le_contexte_verse_la_paire_sans_remplacer(self, monkeypatch):
        from src.services import revue

        morte, vivante = _fiche(1, "Summer '99"), _fiche(5, "Summer '99")
        artiste = Artist(name="Logic")
        artiste.tracks = [morte, vivante]
        monkeypatch.setattr(pages_supprimees, "supprimees_de", lambda dm, nom: ({1}, {1}))
        ctx = revue.contexte([vivante])
        revue._paires_pages_recreees(ctx, None, artiste)
        assert ctx.fusions[5]["autre"] == 1 and ctx.pages_supprimees == {1: morte}
        ctx = revue.contexte([vivante])
        ctx.fusions = {5: {"autre": 9, "paroles": 0.95, "ecart": 1}}
        revue._paires_pages_recreees(ctx, None, artiste)
        assert ctx.fusions[5]["autre"] == 9


def test_la_base_rend_les_pages_constatees_supprimees(data_manager):
    from src.observability.repository import SourceUsageRepository

    artiste = Artist(name="Logic")
    artiste.id = data_manager.save_artist(artiste)
    tid = data_manager.save_track(Track(title="Summer '99", artist=artiste))
    repo = SourceUsageRepository(data_manager.engine)
    repo.constater_absences(module_runtime.ABSENCE_PAGE_GENIUS, [(tid, datetime.now())], [])
    assert data_manager.pages_genius_supprimees() == {tid}
    vieux = datetime.now() - timedelta(days=400)
    repo.constater_absences(module_runtime.ABSENCE_PAGE_GENIUS, [], [tid])
    repo.constater_absences(module_runtime.ABSENCE_PAGE_GENIUS, [(tid, vieux)], [])
    assert data_manager.pages_genius_supprimees() == set()


class TestCiblesDesRattachements:
    """NTM, remixes du *Clash* (2026-11-24) : les fiches « (Remix de B.O.S.S) »,
    désactivées parce que leur page Genius est supprimée, étaient invisibles
    des règles ; la règle C a créé 5 doublons Deezer et le correcteur a sauté
    les lignes Kworb du même remix."""

    def test_une_fiche_qui_recoit_un_identifiant_revient(self, manager):
        manager.desactiver("Logic", {1, 2}, MOTIF_PAGE_SUPPRIMEE, ORIGINE_REGLE)
        manager.save_disabled_tracks(
            "Logic", manager.load_disabled_tracks("Logic") | {3}, manager.load_motifs("Logic")
        )
        avec_id = _fiche(1, deezer_id=555331)
        sans_id = _fiche(2)
        a_la_main = _fiche(3, deezer_id=7)  # désactivée sans motif : jamais levée seule
        n = pages_supprimees.reactiver_avec_identifiant(
            manager, "Logic", [avec_id, sans_id, a_la_main]
        )
        assert n == 1 and manager.load_disabled_tracks("Logic") == {2, 3}

    def test_la_regle_c_vise_la_fiche_desactivee(self):
        from src.services import politiques_revue as pol
        from src.services import revue

        remix = _fiche(1, "Tout n’est pas si facile (Remix de B.O.S.S)", duration=333)
        ctx = revue.contexte([])
        ctx.pages_supprimees = {1: remix}
        piste = {"title": "Tout n'est pas si facile (B.O.S.S. Remix)", "duration": 330}
        cas = revue.Cas(
            "deezer_version", None, piste["title"], "m", 0, {"ecart": {"piste": piste}}, "k"
        )
        arb = pol._version_portee_par_une_fiche(cas, ctx)
        assert arb.action == "deezer_rattacher_version" and "#1" in arb.raison

    def test_la_variante_kworb_vise_la_fiche_desactivee(self):
        from src.services import politiques_revue as pol
        from src.services import revue

        remix = _fiche(1, "Tout n’est pas si facile (Remix de B.O.S.S)")
        remix.durations_observees = {"ytmusic": 333}
        ctx = revue.contexte([])
        ctx.pages_supprimees = {1: remix}
        preuves = {
            "kworb_title": "Tout n'est pas si facile - B.O.S.S. Remix",
            "spotify_id": "SID",
            "proposition": "existant",
            "existants": [[1, remix.title]],
            "remixer": "B.O.S.S.",
        }
        cas = revue.Cas("kworb_proposition", 1, "x", "m", 0, preuves, "k")
        arb = pol.politique_kworb_variante(
            cas, None, ctx, lire_identite=lambda _s: {"duration": 332, "artists": ["NTM"]}
        )
        assert arb.action == "kworb_sommer"


class _ApiRecherche:
    """`pages` : {id: (interprète, titre, album, artiste crédité ?)} ; l'album
    « MORTE » dit une page que la recherche rend encore sans détail."""

    def __init__(self, pages, repondent=()):
        self.pages, self.repondent, self.requetes = pages, set(repondent), []

    def search_songs(self, requete, limit=10):
        self.requetes.append(requete)
        return [
            {"id": i, "title": p[1], "url": f"u{i}", "primary_artist": {"name": p[0]}}
            for i, p in self.pages.items()
        ]

    def _verify_artist_credit(self, gid, artiste_id, detail_out=None):
        _, _, album, credite = self.pages[gid]
        if album == "MORTE":
            return None
        if detail_out is not None:
            detail_out["song"] = {"id": gid, "url": f"u{gid}", "album": {"name": album}}
            detail_out["song"]["primary_artist"] = {"name": self.pages[gid][0]}
        return ("feat", None) if credite else None

    def page_repond(self, genius_id, track_id=None):
        return genius_id in self.repondent

    def precision_de_la_date(self, song):
        return "2006-03-14"

    def _extract_album_from_song(self, song):
        return song["album"]["name"]


class _DMRecherche(_DM):
    def __init__(self, tracks, durees=()):
        super().__init__()
        self.tracks, self.durees, self.relations = tracks, list(durees), []

    def get_artist_tracks(self, artist_id):
        return self.tracks

    def get_track_releases(self, track_id):
        return []

    def get_artist_relations(self, artist_id):
        return self.relations

    def durees_de_la_page(self, genius_id):
        return self.durees


class TestRemplacante:
    """2026-12-19, IAM « La fin de leur monde » : la page d'Akhenaton supprimée,
    refaite au nom du groupe."""

    def _chercher(self, manager, api, *fiches, durees=(), relations=()):
        artiste = Artist(name="Akhenaton", genius_id=5)
        artiste.id = 1
        dm = _DMRecherche(list(fiches), durees)
        dm.relations = list(relations)
        deleted = type("D", (), {"load_deleted_ids": lambda self, nom: {77}})()
        champs = {"disabled": manager, "data_manager": dm, "genius_api": api, "deleted": deleted}
        rt = type("Rt", (), champs)()
        return dm, pages_supprimees.chercher_remplacantes(rt, artiste, {1})

    def _fin(self, **kw):
        kw = {"album": "Soldats de fortune", "formations_artiste": ("IAM",), **kw}
        return _fiche(1, "La fin de leur monde", **kw)

    def test_la_page_du_groupe_au_meme_disque_est_rattachee(self, manager, constats):
        manager.desactiver("Akhenaton", {1}, MOTIF_PAGE_SUPPRIMEE, ORIGINE_REGLE)
        constats.poses[1] = datetime.now()
        api = _ApiRecherche({95944: ("IAM", "La fin de leur monde", "Soldats de Fortune", True)})
        fiche = self._fin()
        dm, bilan = self._chercher(manager, api, fiche)
        assert dm.rattachees == [(1, 95944)] and len(bilan.rattachees) == 1
        assert fiche.genius_id == 95944 and not constats.poses
        assert manager.load_disabled_tracks("Akhenaton") == set()
        assert any("IAM" in r for r in api.requetes)

    def test_la_duree_d_une_autre_fiche_de_la_page_confirme(self, manager, constats):
        api = _ApiRecherche({9: ("IAM", "La fin de leur monde", "Best of", True)})
        dm, _ = self._chercher(manager, api, self._fin(duration=608), durees=[607])
        assert dm.rattachees == [(1, 9)]
        dm, bilan = self._chercher(manager, api, self._fin(duration=608), durees=[500])
        assert dm.rattachees == [] and bilan.a_trancher == 1

    @pytest.mark.parametrize(
        "pages",
        [
            {9: ("IAM", "La fin de leur monde", "", True)},  # aucun second indice
            {9: ("IAM", "La fin de leur monde", "Soldats de fortune", False)},  # non crédité
            {
                8: ("IAM", "La fin de leur monde", "Soldats de fortune", True),
                9: ("Akhenaton", "La fin de leur monde", "Soldats de fortune", True),
            },
        ],
    )
    def test_le_doute_va_au_panneau(self, manager, constats, pages):
        from src.observability.repository import PREFIXE_PAGE_CANDIDATE
        from src.services import revue
        from src.services.revue_actions import actions_pour

        fiche = self._fin()
        dm, bilan = self._chercher(manager, _ApiRecherche(pages), fiche)
        assert dm.rattachees == [] and bilan.a_trancher == 1
        ctx = revue.contexte([fiche])
        ctx.pages_candidates = {
            1: {cle.removeprefix(PREFIXE_PAGE_CANDIDATE) for cle, _, _ in constats.appels}
        }
        detecteur = [d for d in revue.DETECTEURS if d.code == "page_remplacante"]
        (cas,) = revue.detecter(ctx, detecteurs=detecteur, detecteurs_artiste=())
        assert "IAM" in cas.motif
        assert [a.code for a in actions_pour(cas)] == [
            f"rattacher_page_{i}" for i, p in pages.items() if p[3]
        ]

    @pytest.mark.parametrize(
        "page",
        [
            ("Autre Artiste", "La fin de leur monde", "Soldats de fortune", False),
            ("IAM", "La fin de leur monde (Remix)", "Soldats de fortune", True),
            ("IAM", "La fin de leur monde", "MORTE", True),
        ],
    )
    def test_ce_qui_n_est_pas_une_remplacante(self, manager, constats, page):
        dm, bilan = self._chercher(manager, _ApiRecherche({9: page}), self._fin())
        assert dm.rattachees == [] and bilan.a_trancher == 0

    def test_une_page_supprimee_a_la_main_ou_une_jumelle_en_base(self, manager, constats):
        page = ("IAM", "La fin de leur monde", "Soldats de fortune", True)
        dm, bilan = self._chercher(manager, _ApiRecherche({77: page}), self._fin())
        assert dm.rattachees == [] and bilan.a_trancher == 0
        jumelle = _fiche(2, "La fin de leur monde")
        dm, bilan = self._chercher(manager, _ApiRecherche({9: page}), self._fin(), jumelle)
        assert dm.rattachees == [] and bilan.a_trancher == 1

    def test_un_artiste_renomme_par_genius_se_reconnait_a_son_credit(self, manager, constats):
        """Kanye West « UNCLE [V11] » : la page vivante est au nom de « Ye »."""
        api = _ApiRecherche({9: ("Ye", "La fin de leur monde", "Soldats de fortune", True)})
        assert self._chercher(manager, api, self._fin())[0].rattachees == [(1, 9)]

    @pytest.mark.parametrize(("nature", "attendu"), [("groupe", [(1, 9)]), ("collectif", [])])
    def test_la_page_du_groupe_vaut_pour_le_membre_non_credite(
        self, manager, constats, nature, attendu
    ):
        """Shurik'n n'est pas crédité sur « La fin de leur monde » d'IAM : il EST IAM."""
        from types import SimpleNamespace

        iam = SimpleNamespace(
            kind="member_of", formation=nature, related_name="IAM", genius_id=1770
        )
        api = _ApiRecherche({9: ("IAM", "La fin de leur monde", "Soldats de fortune", False)})
        dm, _ = self._chercher(manager, api, self._fin(), relations=[iam])
        assert dm.rattachees == attendu

    def test_un_generique_exige_le_disque(self):
        page = pages_supprimees.Candidate(9, "IAM", "Intro", "Autre")
        fiche = _fiche(1, "Intro", duration=60)
        assert pages_supprimees.second_indice(page, fiche, ["Disque"], [60]) is None

    def test_une_fiche_en_attente_au_panneau_n_est_pas_desactivee(self):
        t = _fiche(1)
        assert pages_supprimees.a_desactiver([t], set(), {1}) == [t]
        assert pages_supprimees.a_desactiver([t], set(), {1}, candidates={1}) == []

    def test_la_page_hors_liste_qui_ne_repond_plus_est_constatee(self, manager, constats):
        api = _ApiRecherche({}, repondent={1002})
        rt = type("Rt", (), {"disabled": manager, "data_manager": None, "genius_api": api})()
        fiches = [_fiche(1), _fiche(2), _fiche(3)]
        mortes = pages_supprimees.constater_les_absentes(rt, _A, fiches, {1003}, lambda: False)
        assert mortes == [1] and set(constats.poses) == {1}

    def test_une_page_vivante_hors_liste_n_est_pas_relue_a_chaque_run(self, manager, constats):
        """D13 : 92 s par run chez Kanye, pour jeter chaque réponse."""

        def passe(listees, repondent):
            api = _ApiRecherche({}, repondent=repondent)
            demandees = []
            vraie = api.page_repond
            api.page_repond = lambda gid, tid=None: demandees.append(gid) or vraie(gid, tid)
            rt = type("Rt", (), {"disabled": manager, "data_manager": None, "genius_api": api})()
            fiches = [_fiche(1), _fiche(2)]
            mortes = pages_supprimees.constater_les_absentes(rt, _A, fiches, listees, lambda: False)
            return demandees, mortes

        assert passe({1002}, {1001}) == ([1001], [])
        assert passe({1002}, {1001}) == ([], []), "constatée vivante"
        # Revenue dans la liste, puis repartie : testée tout de suite.
        assert passe({1001, 1002}, {1001}) == ([], [])
        assert passe({1002}, set()) == ([1001], [1])


def test_la_base_garde_les_pages_candidates(data_manager):
    from src.observability.repository import PREFIXE_PAGE_CANDIDATE, SourceUsageRepository

    artiste = Artist(name="Logic")
    artiste.id = data_manager.save_artist(artiste)
    tid = data_manager.save_track(Track(title="Summer '99", artist=artiste))
    page = pages_supprimees.Candidate(9, "Logic", "Summer '99", "A|B")
    SourceUsageRepository(data_manager.engine).constater_absences(
        PREFIXE_PAGE_CANDIDATE + page.en_cle(), [(tid, datetime.now())]
    )
    (suite,) = data_manager.pages_candidates()[tid]
    assert pages_supprimees.Candidate.de_cle(suite).album == "A/B"
    assert data_manager.durees_de_la_page(12) == []
