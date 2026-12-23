"""Étape crédits : la sauvegarde au fil de l'eau et le rejeu des pages Genius.

2026-12-06 : Future, 2 112 pages Genius lues en 4 h 40 puis Discogs à 71 %, tué
par le délai de 6 h du lot — rien en base, l'étape n'écrivait qu'à la fin.
Les pages étaient restées au brut : `--rejeu-genius` les relit sans navigateur.
"""

from datetime import datetime, timedelta

import pytest

from src import cli
from src.models import Artist
from src.services import credits
from src.services.runtime import Hooks
from tests.test_services_credits import _DM, _clients, _Genius, _rt, _track


class _Tue(BaseException):
    """Le processus tué par le délai du lot : rien ne le rattrape."""


@pytest.fixture(autouse=True)
def _sans_base(monkeypatch):
    monkeypatch.setattr("src.services.runtime.absences_recentes", lambda runtime, sources: {})
    monkeypatch.setattr("src.services.runtime.morceaux_en_echec", lambda runtime, sources: set())
    monkeypatch.setattr("src.services.runtime.constater_absences", lambda *a: None)


@pytest.fixture
def a_chaque_fiche(monkeypatch):
    """Une sauvegarde à chaque fiche finie (intervalle nul)."""
    monkeypatch.setattr(credits, "INTERVALLE_SAUVEGARDE", timedelta(0))


_SEULES_CREDITS = dict(
    discogs=False,
    youtube=False,
    paroles_genius=False,
    paroles_ytm=False,
    sync_lrclib=False,
    sync_ytm=False,
)


class _GeniusTue(_Genius):
    """Lit les pages une à une, puis le processus est tué avant la dernière."""

    def scrape_multiple_tracks(self, tracks, progress_callback=None, should_stop=None):
        for i, t in enumerate(tracks[:-1], 1):
            t.lyrics.text = "lu"
            progress_callback(i, len(tracks), t.title)
        raise _Tue()


class TestSauvegardeAuFil:
    def test_rien_avant_l_intervalle_puis_le_paquet(self):
        dm = _DM()
        maintenant = [datetime(2026, 12, 6, 9, 0)]
        au_fil = credits.SauvegardeAuFil(
            _rt(dm), Artist(name="Swing"), timedelta(minutes=10), lambda: maintenant[0]
        )
        a, b = _track("A"), _track("B")
        au_fil.fiche_finie(a)
        assert dm.saved == []
        maintenant[0] += timedelta(minutes=10)
        au_fil.fiche_finie(b)
        assert dm.saved == ["A", "B"] and au_fil.sauvees == 2
        au_fil.sauver()
        assert dm.saved == ["A", "B"]  # rien en attente, rien de réécrit

    def test_un_run_tue_pendant_genius_garde_les_pages_finies(self, a_chaque_fiche):
        dm = _DM()
        tracks = [_track("A"), _track("B"), _track("C")]
        cl, _, _ = _clients(genius=_GeniusTue())
        with pytest.raises(_Tue):
            credits.run(
                _rt(dm),
                Artist(name="Swing"),
                tracks,
                credits.OptionsCredits(**_SEULES_CREDITS),
                Hooks(),
                cl,
            )
        assert dm.saved == ["A", "B"]

    def test_un_run_tue_pendant_discogs_garde_les_fiches_finies(self, a_chaque_fiche):
        dm = _DM()
        tracks = [_track("A"), _track("B")]

        class _Discogs:
            def enrich_track_data(self, t, force_update=False, fiches=None):
                if t.title == "B":
                    raise _Tue()
                return True

        cl, _, _ = _clients()
        cl.discogs = lambda: _Discogs()
        opts = credits.OptionsCredits(**{**_SEULES_CREDITS, "genius": False, "discogs": True})
        with pytest.raises(_Tue):
            credits.run(_rt(dm), Artist(name="Swing"), tracks, opts, Hooks(), cl)
        assert dm.saved == ["A"]

    @pytest.mark.parametrize("force, sauvees", [(False, ["A"]), (True, [])])
    def test_un_run_tue_pendant_les_paroles_genius(self, a_chaque_fiche, force, sauvees):
        """Écrite d'un bloc jusqu'au 2026-12-23 (D18). Forcée, elle a vidé
        d'avance : rien ne s'écrit avant `_retablir_sans_reponse`."""

        class _Paroles(_Genius):
            def scrape_lyrics_batch(self, tracks, progress_callback=None, should_stop=None):
                tracks[0].lyrics.text, tracks[0].lyrics.present = "lu", True
                progress_callback(1, len(tracks), tracks[0].title)
                raise _Tue()

        dm = _DM()
        tracks = [_track("A"), _track("B")]
        for t in tracks:
            t.genius_url = f"https://genius.com/{t.title}-lyrics"
            if force:
                t.lyrics.text, t.lyrics.present = "vieux", True
        cl, _, _ = _clients(genius=_Paroles())
        opts = credits.OptionsCredits(
            **{**_SEULES_CREDITS, "genius": False, "paroles_genius": True}, force_paroles=force
        )
        with pytest.raises(_Tue):
            credits.run(_rt(dm), Artist(name="Swing"), tracks, opts, Hooks(), cl)
        assert dm.saved == sauvees
        assert tracks[0].lyrics.source == "genius"

    @pytest.mark.parametrize("option, lues", [(False, 0), (True, 1)])
    def test_sans_delais_relit_une_page_recente(self, option, lues):
        """`--sans-delais` n'avait aucun effet sur les pages Genius (D11)."""
        vues = []

        class _Lit(_Genius):
            def scrape_multiple_tracks(self, tracks, progress_callback=None, should_stop=None):
                vues.extend(tracks)
                return {}

        t = _track("A")
        t.genius_url, t.last_scraped = "https://genius.com/A-lyrics", datetime.now()
        cl, _, _ = _clients(genius=_Lit())
        opts = credits.OptionsCredits(**_SEULES_CREDITS, sans_delais=option)
        credits.run(_rt(_DM()), Artist(name="Swing"), [t], opts, Hooks(), cl)
        assert len(vues) == lues

    def test_une_synchro_forcee_n_ecrit_rien_avant_de_retablir(self, a_chaque_fiche):
        """Forcer vide d'avance ce que `_retablir_sans_reponse` rend à la fin :
        écrire au milieu graverait le vide."""
        dm = _DM()
        a = _track("A")
        a.lyrics.synced = "[00:01.00]vieux"

        class _Lyrics:
            def enrich(self, t, nom, **kw):
                raise _Tue()

            def close(self):
                pass

        cl, _, _ = _clients(lyrics=_Lyrics())
        opts = credits.OptionsCredits(
            genius=False,
            discogs=False,
            youtube=False,
            paroles_genius=False,
            paroles_ytm=False,
            force_sync=True,
        )
        with pytest.raises(_Tue):
            credits.run(_rt(dm), Artist(name="Swing"), [a], opts, Hooks(), cl)
        assert dm.saved == []


class TestRejeuGenius:
    DEPUIS = datetime(2026, 12, 6, 8, 46)

    def _brut(self, monkeypatch, lectures_par_url):
        from src.persistence import brut

        monkeypatch.setattr(brut, "lectures", lambda source, url: lectures_par_url.get(url, []))

    def test_seules_les_pages_recentes_et_lisibles(self, monkeypatch):
        recente, ancienne, defi, paroles, absente = (_track(x) for x in "RADPX")
        page = b'<div data-lyrics-container="true">la</div>'
        self._brut(
            monkeypatch,
            {
                recente.genius_url: [
                    {"statut": 429, "corps": b"", "derniere_lecture": "2026-12-06T10:00:00"},
                    {"statut": 200, "corps": page, "derniere_lecture": "2026-12-06T09:00:00"},
                ],
                ancienne.genius_url: [
                    {"statut": 200, "corps": page, "derniere_lecture": "2026-11-02T09:00:00"}
                ],
                defi.genius_url: [
                    {
                        "statut": 200,
                        "corps": b"<title>Just a moment...</title>",
                        "derniere_lecture": "2026-12-06T09:00:00",
                    }
                ],
                paroles.genius_url: [
                    {
                        "statut": 200,
                        "corps": b'<div data-lyrics-container="true">just a moment</div>',
                        "derniere_lecture": "2026-12-06T09:00:00",
                    }
                ],
            },
        )
        gardees = credits.pages_du_brut(
            [recente, ancienne, defi, paroles, absente], self.DEPUIS, "genius_scrape"
        )
        assert gardees == [recente, paroles]

    def test_le_run_ne_lit_que_le_brut_sans_lancer_chrome(self, monkeypatch):
        from src.persistence import brut

        lue, laissee = _track("L"), _track("N")
        monkeypatch.setattr(credits, "pages_du_brut", lambda tracks, depuis, source: [lue])
        vus = {}

        class _GeniusRejeu(_Genius):
            health_key = "genius_scrape"

            def scrape_multiple_tracks(self, tracks, progress_callback=None, should_stop=None):
                vus["rejeu"], vus["lues"] = brut.rejeu_actif(), [t.title for t in tracks]
                return super().scrape_multiple_tracks(tracks, progress_callback)

        genius = _GeniusRejeu()
        cl, _, _ = _clients(genius=genius)
        opts = credits.OptionsCredits(**_SEULES_CREDITS, rejeu_genius_depuis=self.DEPUIS)
        credits.run(_rt(), Artist(name="Swing"), [lue, laissee], opts, Hooks(), cl)
        assert vus == {"rejeu": True, "lues": ["L"]}
        assert genius.closed and not brut.rejeu_actif()

    def test_la_fabrique_ne_lance_pas_chrome_en_rejeu(self, monkeypatch):
        from src.config import settings
        from src.persistence import brut

        def jamais(*a, **k):
            raise AssertionError("Chrome de debug lancé en rejeu")

        monkeypatch.setattr("src.scrapers.cdp_chrome.ensure_cdp_chrome", jamais)
        monkeypatch.setattr(
            "src.scrapers.genius_scraper_v3.GeniusScraperV3",
            lambda headless=True, cdp_url=None: cdp_url,
        )
        monkeypatch.setattr(settings, "genius_crawl_cdp", True)
        with brut.rejeu():
            assert credits._genius_scraper() is None

    def test_option_de_la_cli(self):
        p = cli.build_parser()
        a = p.parse_args(["credits", "Future", "--rejeu-genius", "2026-12-06T08:46"])
        assert cli.options_credits(a).rejeu_genius_depuis == self.DEPUIS
        assert cli.options_credits(p.parse_args(["credits", "Future"])).rejeu_genius_depuis is None
        with pytest.raises(SystemExit):
            p.parse_args(["credits", "Future", "--rejeu-genius", "hier"])
