"""Service crédits / paroles / timestamps (`src/services/credits.py`).

Règles extraites du worker `scraping.py` : « forcer » ne retire que les crédits
de SA source, `need_sync`/`need_text` par morceau, nom d'artiste = le principal
pour un feat, clients fermés même en cas d'échec, et — nouveauté du service —
le travail fait est SAUVÉ même sur arrêt demandé.
"""

import zlib
from types import SimpleNamespace

import pytest

from src.models import Artist, Track
from src.models.track import Credit, CreditRole
from src.services import credits
from src.services.runtime import Hooks, Runtime

#: Constats d'absence posés par le run (`runtime.constater_absences`) : la
#: fausse façade n'a pas de base.
CONSTATS: list = []


@pytest.fixture(autouse=True)
def _constats(monkeypatch):
    CONSTATS.clear()
    monkeypatch.setattr(
        "src.services.runtime.constater_absences",
        lambda rt, cle, poser, retirer=(): CONSTATS.append((cle, list(poser), list(retirer))),
    )
    # La sélection des pages utiles lit constats et échecs : sans base, aucun.
    monkeypatch.setattr("src.services.runtime.absences_recentes", lambda rt, sources: {})
    monkeypatch.setattr("src.services.runtime.morceaux_en_echec", lambda rt, sources: set())


class _Genius:
    def __init__(self):
        self.closed = False
        self.credits_calls = 0
        self.lyrics_calls = 0

    def scrape_multiple_tracks(self, tracks, progress_callback=None, should_stop=None):
        self.credits_calls += 1
        for t in tracks:
            t.credits.append(Credit(name="Beat", role=CreditRole.PRODUCER, source="genius"))
        return {"success": len(tracks), "failed": 0, "errors": []}

    def scrape_lyrics_batch(self, tracks, progress_callback=None, should_stop=None):
        self.lyrics_calls += 1
        for t in tracks:
            if not t.lyrics.text:
                t.lyrics.text, t.lyrics.present = "la la", True
        return {"success": len(tracks), "failed": 0, "errors": [], "lyrics_scraped": 1}

    def close(self):
        self.closed = True


class _Lyrics:
    def __init__(self):
        self.appels = []
        self.closed = False

    def enrich(self, track, artist_name, *, need_sync, need_text, garde=None):
        self.appels.append((track.title, artist_name, need_sync, need_text))
        return SimpleNamespace(
            lyrics_synced="[00:01.00] x" if need_sync else None,
            synced_kind="lrclib",
            synced_is_cross=True,
            text=None,
            sources_repondues={"lrclib"} if need_sync else set(),
        )

    def close(self):
        self.closed = True


class _DM:
    def __init__(self):
        self.saved = []
        self.obs_deleted = []

    def save_track(self, t):
        self.saved.append(t.title)

    def record_pending(self, t):
        pass

    def delete_observations(self, tid, field, sources=None):
        self.obs_deleted.append((tid, field, tuple(sources or ())))


def _rt(dm=None):
    return Runtime(
        data_manager=dm or _DM(), genius_api=None, data_enricher=None, deleted=None, disabled=None
    )


def _track(title, **kw):
    t = Track(title=title, artist=Artist(name="Swing"))
    # `zlib.crc32`, pas `hash()` : celui-ci change à chaque processus et tombait
    # parfois sur 0 (« pas d'identifiant »), d'où un test instable sous xdist.
    t.id = zlib.crc32(title.encode()) % 100000 + 1
    # Une page Genius : sans elle, le run ne la lirait pas (`avec_page_genius`).
    t.genius_url = f"https://genius.com/Swing-{t.id}-lyrics"
    for k, v in kw.items():
        setattr(t, k, v)
    return t


def _clients(genius=None, lyrics=None):
    genius = genius or _Genius()
    lyrics = lyrics or _Lyrics()
    return (
        credits.Clients(genius=lambda: genius, discogs=lambda: None, lyrics=lambda o: lyrics),
        genius,
        lyrics,
    )


class TestForcer:
    def test_force_credits_ne_purge_rien_d_avance(self):
        # 2026-09-27 : le service vidait les crédits `genius` AVANT le scrape ;
        # une page illisible les perdait. C'est le scraper qui remplace les
        # siens, et seulement quand la page est lue.
        t = _track("A")
        t.credits = [
            Credit(name="G", role=CreditRole.PRODUCER, source="genius"),
            Credit(name="D", role=CreditRole.PRODUCER, source="discogs"),
        ]
        cl, genius, _ = _clients()
        opts = credits.OptionsCredits(
            genius=True,
            discogs=False,
            force_credits=True,
            paroles_genius=False,
            paroles_ytm=False,
            sync_lrclib=False,
            sync_ytm=False,
        )
        credits.run(_rt(), Artist(name="Swing"), [t], opts, Hooks(), cl)
        assert {c.name for c in t.credits} == {"G", "D", "Beat"} and genius.credits_calls == 1

    def test_force_sync_purge_les_observations(self):
        dm = _DM()
        t = _track("A")
        t.lyrics.synced = "vieux"
        cl, _, lyr = _clients()
        opts = credits.OptionsCredits(
            genius=False,
            discogs=False,
            paroles_genius=False,
            paroles_ytm=False,
            sync_lrclib=True,
            force_sync=True,
        )
        credits.run(_rt(dm), Artist(name="Swing"), [t], opts, Hooks(), cl)
        # Le LRC et la durée de son audio partent ensemble, pour la seule source
        # qui a répondu (2026-10-27).
        assert dm.obs_deleted == [
            (t.id, "lyrics_synced", ("lrclib",)),
            (t.id, "lrc_duree_audio", ("lrclib",)),
            (t.id, "lrc_fournisseur", ("lrclib",)),
        ]
        assert lyr.appels and lyr.appels[0][2] is True  # need_sync malgré l'ancien LRC

    def test_force_sync_sans_reponse_garde_l_ancien_lrc(self):
        # Aucune source ne rend de synchro : rien n'est effacé (2026-09-27).
        dm = _DM()
        t = _track("A")
        t.lyrics.synced, t.lyrics.synced_source = "vieux", "lrclib"
        lyr = _Lyrics()
        lyr.enrich = lambda track, artist_name, **kw: SimpleNamespace(
            lyrics_synced=None, synced_kind=None, synced_is_cross=False, text=None
        )
        cl, _, _ = _clients(lyrics=lyr)
        opts = credits.OptionsCredits(
            genius=False,
            discogs=False,
            paroles_genius=False,
            paroles_ytm=False,
            sync_lrclib=True,
            force_sync=True,
        )
        credits.run(_rt(dm), Artist(name="Swing"), [t], opts, Hooks(), cl)
        assert dm.obs_deleted == []
        assert (t.lyrics.synced, t.lyrics.synced_source) == ("vieux", "lrclib")

    def test_force_paroles_sans_reponse_garde_le_texte(self):
        class _GeniusMuet(_Genius):
            def scrape_lyrics_batch(self, tracks, progress_callback=None, should_stop=None):
                self.lyrics_calls += 1
                return {"success": 0, "failed": len(tracks), "errors": []}

        t = _track("A")
        t.lyrics.text, t.lyrics.present, t.lyrics.source = "vieux", True, "heritage:7"
        cl, genius, _ = _clients(genius=_GeniusMuet())
        opts = credits.OptionsCredits(
            genius=False,
            discogs=False,
            paroles_ytm=False,
            sync_lrclib=False,
            sync_ytm=False,
            force_paroles=True,
        )
        credits.run(_rt(), Artist(name="Swing"), [t], opts, Hooks(), cl)
        assert genius.lyrics_calls == 1
        assert (t.lyrics.text, t.lyrics.source, t.lyrics.present) == ("vieux", "heritage:7", True)


class TestNeed:
    def test_morceau_deja_synchro_et_avec_texte_est_saute(self):
        t = _track("A")
        t.lyrics.synced, t.lyrics.present, t.lyrics.text = "lrc", True, "txt"
        cl, _, lyr = _clients()
        opts = credits.OptionsCredits(genius=False, discogs=False, paroles_genius=False)
        credits.run(_rt(), Artist(name="Swing"), [t], opts, Hooks(), cl)
        assert lyr.appels == []

    def test_nom_artiste_principal_pour_un_feat(self):
        t = _track("A", is_featuring=True, primary_artist_name="Isha")
        assert credits.nom_artiste_pour(t, Artist(name="Swing")) == "Isha"
        assert credits.nom_artiste_pour(_track("B"), Artist(name="X")) == "Swing"


class TestFermetureEtSauvegarde:
    def test_clients_fermes_et_tout_sauve(self):
        dm = _DM()
        cl, genius, lyr = _clients()
        tracks = [_track("A"), _track("B")]
        bilan = credits.run(
            _rt(dm),
            Artist(name="Swing"),
            tracks,
            credits.OptionsCredits(discogs=False),
            Hooks(),
            cl,
        )
        assert genius.closed and lyr.closed
        assert dm.saved == ["A", "B"] and bilan.complete and bilan.sauves == 2

    def test_arret_apres_genius_sauve_quand_meme(self):
        """Avant l'extraction, un arrêt après la phase Genius `return`ait AVANT
        la boucle de sauvegarde : les crédits scrapés étaient perdus."""
        dm = _DM()
        cl, genius, lyr = _clients()
        bilan = credits.run(
            _rt(dm),
            Artist(name="Swing"),
            [_track("A")],
            credits.OptionsCredits(discogs=False),
            Hooks(should_stop=lambda: True),
            cl,
        )
        assert genius.credits_calls == 1 and lyr.appels == []
        assert dm.saved == ["A"] and not bilan.complete

    def test_aucun_morceau(self):
        bilan = credits.run(_rt(), Artist(name="S"), [], credits.OptionsCredits(), Hooks())
        assert not bilan.complete

    def test_rien_a_traiter_est_complet(self):
        """La restriction a tout écarté : rien n'a manqué (2026-11-06)."""
        fiche = Track(title="T", artist=Artist(name="S"))
        fiche.id = 1
        artist = Artist(name="S")
        artist.tracks = [fiche]
        bilan = credits.run(_rt(), artist, [], credits.OptionsCredits(), Hooks())
        assert bilan.complete and bilan.motif == "rien à traiter"

    def test_fiches_d_un_autre_artiste_restent_un_echec(self):
        fiche = Track(title="T", artist=Artist(name="S"))
        fiche.id = 1
        artist = Artist(name="S")
        artist.tracks = [fiche]
        options = credits.OptionsCredits(track_ids=frozenset({999}))
        bilan = credits.run(_rt(), artist, [], options, Hooks())
        assert not bilan.complete and "aucun morceau" in bilan.motif


def test_un_credit_herite_ne_dispense_pas_de_la_description_youtube():
    """Une version acoustique hérite ses auteurs : sa production n'est connue que
    par SA description Topic, qui doit donc être lue (2026-09-24)."""
    from src.models.track import Credit, CreditRole, Track
    from src.services.credits import _manque_production

    t = Track(title="Grenadine (Acoustic)")
    t.credits = [Credit(name="A2H", role=CreditRole.WRITER, source="heritage")]
    assert _manque_production(t)
    t.credits.append(Credit(name="Tefa", role=CreditRole.PRODUCER, source="youtube_topic"))
    assert not _manque_production(t)


def test_la_garde_lrc_lit_la_discographie_en_base_si_rien_n_est_charge():
    """2026-10-10 : un lanceur passait l'artiste sans ses morceaux ; la garde ne
    voyait que la SÉLECTION, sans l'original — « Kids See Ghosts (Orchestral) »
    a pris le LRC de « Kids See Ghosts »."""
    original = _track("Kids See Ghosts")
    original.lyrics.synced = "[00:01.00] x"
    version = _track("Kids See Ghosts (Orchestral)")

    class _DMDisco(_DM):
        def get_artist_tracks(self, artist_id):
            return [original, version]

    class _LyricsGarde(_Lyrics):
        def enrich(self, track, artist_name, *, need_sync, need_text, garde=None):
            self.garde = garde
            return super().enrich(
                track, artist_name, need_sync=need_sync, need_text=need_text, garde=garde
            )

    lyr = _LyricsGarde()
    cl, _, _ = _clients(lyrics=lyr)
    artiste = Artist(name="Kid Cudi")
    artiste.id = 20
    opts = credits.OptionsCredits(
        genius=False, discogs=False, paroles_genius=False, paroles_ytm=False, sync_lrclib=True
    )
    credits.run(_rt(_DMDisco()), artiste, [version], opts, Hooks(), cl)
    assert lyr.garde.motif(version, "[00:01.00] x") is not None


def test_une_page_genius_recente_n_est_pas_relue_sans_forcer():
    """Décision utilisateur 2026-10-10 : un run sans `--manquants` relisait
    TOUTES les pages Genius, même lues la veille."""
    from datetime import datetime, timedelta

    maintenant = datetime(2026, 10, 10)
    recente = _track("Récente", last_scraped=maintenant - timedelta(days=3))
    ancienne = _track("Ancienne", last_scraped=maintenant - timedelta(days=45))
    jamais = _track("Jamais")
    assert credits.pages_a_relire(
        [recente, ancienne, jamais], force=False, maintenant=maintenant
    ) == [
        ancienne,
        jamais,
    ]
    assert len(credits.pages_a_relire([recente, ancienne, jamais], force=True)) == 3


def test_le_run_ne_passe_au_scraper_que_les_pages_a_relire():
    from datetime import datetime

    recente = _track("Récente", last_scraped=datetime.now())
    ancienne = _track("Ancienne")
    lues = []

    class _GeniusTrace(_Genius):
        def scrape_multiple_tracks(self, tracks, progress_callback=None, should_stop=None):
            lues.extend(t.title for t in tracks)
            return super().scrape_multiple_tracks(tracks, progress_callback)

    cl, _, _ = _clients(genius=_GeniusTrace())
    opts = credits.OptionsCredits(
        genius=True, discogs=False, paroles_genius=False, paroles_ytm=False, sync_lrclib=False
    )
    bilan = credits.run(_rt(), Artist(name="Swing"), [recente, ancienne], opts, Hooks(), cl)
    assert lues == ["Ancienne"] and bilan.genius_recents == 1


class TestPagesGeniusUtiles:
    """2026-11-14 : `credits "Kanye West"` ouvrait 3 170 pages Genius pour 57
    cas — toute page de plus de 30 j était relue, même aux crédits déjà en
    base, dès que la fiche était là pour son LRC ou Discogs."""

    @staticmethod
    def _complete(titre):
        from datetime import datetime, timedelta

        t = _track(titre, last_scraped=datetime.now() - timedelta(days=60))
        t.credits = [Credit(name="G", role=CreditRole.PRODUCER, source="genius")]
        return t

    def _lues(self, tracks, **opts):
        lues = []

        class _GeniusTrace(_Genius):
            def scrape_multiple_tracks(self, tracks, progress_callback=None, should_stop=None):
                lues.extend(t.title for t in tracks)
                return super().scrape_multiple_tracks(tracks, progress_callback)

        cl, _, _ = _clients(genius=_GeniusTrace())
        opts = credits.OptionsCredits(
            genius=True,
            discogs=False,
            paroles_genius=False,
            paroles_ytm=False,
            sync_lrclib=False,
            **opts,
        )
        bilan = credits.run(_rt(), Artist(name="Swing"), tracks, opts, Hooks(), cl)
        return lues, bilan

    def test_une_page_ancienne_aux_credits_en_base_n_est_pas_relue(self):
        complete, sans = self._complete("Complète"), _track("Sans crédit")
        lues, bilan = self._lues([complete, sans])
        assert lues == ["Sans crédit"] and bilan.genius_complets == 1

    def test_une_lecture_en_echec_est_relue_meme_complete(self, monkeypatch):
        complete = self._complete("En échec")
        monkeypatch.setattr(
            "src.services.runtime.morceaux_en_echec",
            lambda rt, sources: {complete.id} if credits.LECTURE_GENIUS in sources else set(),
        )
        assert self._lues([complete])[0] == ["En échec"]

    def test_forcer_relit_tout(self):
        assert self._lues([self._complete("Complète")], force_credits=True)[0] == ["Complète"]


class TestDisquesLusSansCredit:
    """D10 (2026-12-22) : un disque trouvé sans crédit pour la piste ne laissait
    aucun constat ; ~6 800 fiches au disque connu redemandées à chaque run."""

    def test_le_run_pose_le_constat_et_le_leve(self):
        from src.services.runtime import ABSENCE_CREDITS_DISCOGS, SOURCES_DU_MANQUE, Manque

        sans, avec, introuvable = _track("Sans"), _track("Avec"), _track("Introuvable")

        class _Client:
            def enrich_track_data(self, track, force_update=False, fiches=None):
                if track is avec:
                    track.credits.append(
                        Credit(name="Beat", role=CreditRole.PRODUCER, source="discogs")
                    )
                return False if track is introuvable else "not_needed"

        cl, _, _ = _clients()
        cl.discogs = _Client
        opts = credits.OptionsCredits(
            genius=False, discogs=True, paroles_genius=False, paroles_ytm=False, sync_lrclib=False
        )
        credits.run(_rt(), Artist(name="Swing"), [sans, avec, introuvable], opts, Hooks(), cl)
        ((cle, poser, retirer),) = [c for c in CONSTATS if c[0] == ABSENCE_CREDITS_DISCOGS]
        assert [tid for tid, _ in poser] == [sans.id] and retirer == [avec.id]
        assert cle in SOURCES_DU_MANQUE[Manque.CREDITS_DISCOGS]


class TestPagesLuesSansCredit:
    """2026-10-29 : une page Genius LUE sans aucun crédit est une réponse de
    Genius. Le run en pose le constat (`ABSENCE_CREDITS_GENIUS`), daté de la
    lecture ; sans lui, la sélection la comptait manquante pour toujours, puis
    le run l'écartait (`RELECTURE_GENIUS`)."""

    def test_pur_pose_retire_ignore(self):
        from datetime import datetime, timedelta

        maintenant = datetime(2026, 10, 29, 12)
        lue = _track("Lue vide", last_scraped=maintenant - timedelta(days=29))
        vieille = _track("Lue il y a longtemps", last_scraped=maintenant - timedelta(days=31))
        jamais = _track("Jamais lue")
        pleine = _track("Avec crédits", last_scraped=maintenant)
        pleine.credits = [Credit(name="G", role=CreditRole.PRODUCER, source="genius")]
        api = _track("API seule", last_scraped=maintenant)
        api.credits = [Credit(name="A", role=CreditRole.PRODUCER, source="genius_api")]
        sans_page = _track("Sans page", last_scraped=maintenant, genius_url=None)
        poser, retirer = credits.pages_lues_sans_credits(
            [lue, vieille, jamais, pleine, api, sans_page], maintenant
        )
        assert poser == [(lue.id, lue.last_scraped), (api.id, api.last_scraped)]
        assert retirer == [pleine.id]

    def test_le_run_pose_le_constat_des_pages_lues_sans_credit(self):
        from datetime import datetime

        from src.services.runtime import ABSENCE_CREDITS_GENIUS

        vide, pleine = _track("Vide"), _track("Pleine")

        class _GeniusVide(_Genius):
            def scrape_multiple_tracks(self, tracks, progress_callback=None, should_stop=None):
                for t in tracks:
                    t.last_scraped = datetime.now()
                    if t is pleine:
                        t.credits.append(
                            Credit(name="Beat", role=CreditRole.PRODUCER, source="genius")
                        )
                return {"success": 1, "failed": 1, "errors": []}

        cl, _, _ = _clients(genius=_GeniusVide())
        opts = credits.OptionsCredits(
            genius=True, discogs=False, paroles_genius=False, paroles_ytm=False, sync_lrclib=False
        )
        bilan = credits.run(_rt(), Artist(name="Swing"), [vide, pleine], opts, Hooks(), cl)
        ((cle, poser, retirer),) = CONSTATS
        assert cle == ABSENCE_CREDITS_GENIUS
        assert [tid for tid, _ in poser] == [vide.id] and retirer == [pleine.id]
        assert bilan.genius_sans_credit == 1

    def test_une_page_recente_non_relue_pose_aussi_son_constat(self):
        """Les pages lues il y a moins de 30 j ne sont pas relues : leur
        lecture, datée, suffit — sinon elles resteraient « manquantes »
        jusqu'à la relecture (A2H : 37 pages lues le 30/09)."""
        from datetime import datetime, timedelta

        lue = datetime.now() - timedelta(days=10)
        recente = _track("Récente vide", last_scraped=lue)
        cl, genius, _ = _clients()
        opts = credits.OptionsCredits(
            genius=True, discogs=False, paroles_genius=False, paroles_ytm=False, sync_lrclib=False
        )
        credits.run(_rt(), Artist(name="Swing"), [recente], opts, Hooks(), cl)
        assert CONSTATS[0][1] == [(recente.id, lue)]


def test_synchro_forcee_garde_le_lrc_d_une_source_muette(data_manager):
    """2026-10-27, « Écorchée Vive » : à la relance forcée, seul YTM répond.
    Le LRC LRCLIB d'avant reste en lice : une source muette ne prouve pas
    qu'elle n'a plus son LRC. Celui de YTM, qui a répondu, est remplacé."""
    from src.enrichment.observation import Observation

    lrclib, ancien_ytm, nouveau_ytm = (
        "[00:01.00] studio\n[04:59.00] fin",
        "[00:01.00] vieux\n[04:00.00] fin",
        "[00:01.00] live\n[06:10.00] fin",
    )
    a = Artist(name="Diam’s")
    a.id = data_manager.save_artist(a)
    t = Track(title="Écorchée Vive", artist=a)
    data_manager.save_track(t)
    data_manager.upsert_observations(
        t.id,
        [
            Observation("lyrics_synced", lrclib, "lrclib"),
            Observation("lyrics_synced", ancien_ytm, "ytmusic"),
        ],
    )
    (t,) = data_manager.get_artist_tracks(a.id)

    class _SeulYtm(_Lyrics):
        def enrich(self, track, artist_name, *, need_sync, need_text, garde=None):
            track.observations.append(Observation("lyrics_synced", nouveau_ytm, "ytmusic"))
            track.lyrics.synced, track.lyrics.synced_source = nouveau_ytm, "YouTube Music"
            return SimpleNamespace(
                lyrics_synced=nouveau_ytm,
                synced_kind="ytm",
                synced_is_cross=False,
                text=None,
                sources_repondues={"ytmusic"},
            )

    cl, _, _ = _clients(lyrics=_SeulYtm())
    opts = credits.OptionsCredits(
        genius=False, discogs=False, paroles_genius=False, paroles_ytm=False, force_sync=True
    )
    rt = Runtime(
        data_manager=data_manager, genius_api=None, data_enricher=None, deleted=None, disabled=None
    )
    credits.run(rt, a, [t], opts, Hooks(), cl)
    from sqlalchemy import text

    with data_manager.engine.connect() as conn:
        restantes = dict(
            conn.execute(
                text(
                    "SELECT source, value FROM observations "
                    "WHERE track_id = :t AND field = 'lyrics_synced'"
                ),
                {"t": t.id},
            ).all()
        )
    assert restantes == {"lrclib": lrclib, "ytmusic": nouveau_ytm}


def test_une_fiche_sautee_par_la_synchro_solde_ses_echecs(monkeypatch):
    """2026-11-26 : 458 des 611 échecs LRCLIB suivis portaient sur des fiches
    qui ont déjà un LRC (YTM ou LRCLIB). Sélectionnées pour cet échec, elles
    étaient sautées par la synchro sans rien dire : l'échec restait à vie. Le
    saut solde « sans besoin » les sources de la synchro ; la fiche appelée,
    elle, garde son verdict d'appel."""
    soldes = []
    monkeypatch.setattr(
        credits.source_usage, "sans_besoin", lambda cle, tid, **kw: soldes.append((cle, tid))
    )
    avec_lrc, sans = _track("Avec LRC"), _track("Sans LRC")
    avec_lrc.lyrics.synced = "[00:01.00] déjà là"
    instrumental = _track("Beat")
    instrumental.lyrics.instrumental = True  # constaté
    complete = _track("Complète")  # sautée aussi, mais sans échec : rien à solder
    complete.lyrics.synced = "[00:01.00] là"
    en_echec = {"lrclib": {avec_lrc.id, instrumental.id}, "ytmusic": {avec_lrc.id}}
    monkeypatch.setattr(
        "src.services.runtime.morceaux_en_echec",
        lambda runtime, sources: set().union(*(en_echec.get(s, set()) for s in sources)),
    )
    cl, _, lyrics = _clients()
    opts = credits.OptionsCredits(
        genius=False, discogs=False, paroles_genius=False, paroles_ytm=False
    )
    fiches = [avec_lrc, sans, instrumental, complete]
    credits.run(_rt(), Artist(name="Swing"), fiches, opts, Hooks(), cl)
    assert [a[0] for a in lyrics.appels] == ["Sans LRC"]
    assert sorted(soldes) == sorted(
        [("lrclib", avec_lrc.id), ("ytmusic", avec_lrc.id), ("lrclib", instrumental.id)]
    )


def test_sources_de_la_synchro():
    o = credits.OptionsCredits
    assert credits.sources_de_la_synchro(o()) == ("lrclib", "ytmusic", "deezer_paroles")
    assert credits.sources_de_la_synchro(o(sync_ytm=False, paroles_ytm=False)) == (
        "lrclib",
        "deezer_paroles",
    )
    assert credits.sources_de_la_synchro(o(sync_lrclib=False, sync_musixmatch=True)) == (
        "ytmusic",
        "deezer_paroles",
        "musixmatch",
    )


def test_lrc_sans_duree_audio_ne_relit_que_les_lrc_lrclib_sans_audio(data_manager):
    """2026-10-28 : la relecture forcée de LRCLIB pour Kanye ne tenait pas en 2 h.
    `lrc_sans_duree_audio` ne passe au fournisseur que les fiches dont le LRC
    LRCLIB n'a pas la durée de SON audio."""
    from src.enrichment.observation import Observation
    from src.utils.lrc_garde import CHAMP_DUREE_AUDIO

    lrc = "[00:01.00] x\n[02:00.00] fin"
    a = Artist(name="Kanye West")
    a.id = data_manager.save_artist(a)
    for titre, obs in (
        ("Sans durée", [Observation("lyrics_synced", lrc, "lrclib")]),
        (
            "Avec durée",
            [
                Observation("lyrics_synced", lrc, "lrclib"),
                Observation(CHAMP_DUREE_AUDIO, 130, "lrclib"),
            ],
        ),
        ("LRC YTM seul", [Observation("lyrics_synced", lrc, "ytmusic")]),
        ("Sans LRC", []),
    ):
        t = Track(title=titre, artist=a)
        data_manager.save_track(t)
        if obs:
            data_manager.upsert_observations(t.id, obs)
    fiches = data_manager.get_artist_tracks(a.id)

    cl, _, lyrics = _clients()
    opts = credits.OptionsCredits(
        genius=False,
        discogs=False,
        youtube=False,
        paroles_genius=False,
        paroles_ytm=False,
        sync_ytm=False,
        force_sync=True,
        lrc_sans_duree_audio=True,
    )
    rt = Runtime(
        data_manager=data_manager, genius_api=None, data_enricher=None, deleted=None, disabled=None
    )
    bilan = credits.run(rt, a, fiches, opts, Hooks(), cl)
    assert [titre for titre, *_ in lyrics.appels] == ["Sans durée"]
    assert bilan.morceaux == 1


def test_l_option_lrc_sans_duree_audio_passe_par_la_cli():
    from src.cli import build_parser, options_credits

    a = build_parser().parse_args(
        ["credits", "Kanye West", "--force-sync", "--lrc-sans-duree-audio"]
    )
    assert options_credits(a).lrc_sans_duree_audio
    assert not options_credits(build_parser().parse_args(["credits", "X"])).lrc_sans_duree_audio


def test_l_option_fiches_passe_par_la_cli():
    import pytest

    from src.cli import build_parser, options_credits

    a = build_parser().parse_args(["credits", "Kanye West", "--fiches", "10126, 11721"])
    assert options_credits(a).track_ids == frozenset({10126, 11721})
    assert options_credits(build_parser().parse_args(["credits", "X"])).track_ids is None
    with pytest.raises(SystemExit):
        options_credits(build_parser().parse_args(["credits", "X", "--fiches", "abc"]))


def test_l_option_fiches_vaut_pour_identite_enrich_et_streams():
    from src.cli import build_parser, options_enrich, options_identite, options_streams

    def ids(cmd, options):
        return options(build_parser().parse_args([cmd, "X", "--fiches", "3,1"])).track_ids

    assert ids("identite", options_identite) == frozenset({1, 3})
    assert ids("enrich", options_enrich) == frozenset({1, 3})
    assert ids("streams", options_streams) == frozenset({1, 3})
