"""Suivi des échecs PAR MORCEAU (`source_track_failures`, e44, 2026-09-30).

« Garder de côté ce qui ne passe pas » : une ligne par (morceau, source), posée
au premier échec de communication, retirée dès que la source RÉPOND pour ce
morceau (`ok` ou `absent`). C'est ce que `--echecs` retente. Base réelle
(vrai bootstrap Alembic), aucun réseau.
"""

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from src.models import Artist, Track
from src.models.track import Credit, CreditRole
from src.observability.issues import IssueKind
from src.observability.repository import SourceUsageRepository
from src.observability.source_usage import Verdict
from src.services import cycle, enrichissement
from src.services.credits import OptionsCredits
from src.services.runtime import (
    ABSENCE_CREDITS_GENIUS,
    Manque,
    Runtime,
    selection_morceaux,
)

_T0 = datetime(2026, 9, 30, 10, 0, 0)


def _v(issue, track_id=1, source="deezer", at=_T0, **extra):
    return Verdict(
        source_key=source,
        issue=issue,
        flow=extra.get("flow", "enrichment"),
        artist_id=extra.get("artist_id", 3),
        track_id=track_id,
        detail=extra.get("detail", ""),
        status_code=extra.get("status_code"),
        at=at,
    )


#: Fiches posées d'office (IDs 1 à 9) : le suivi ne vaut que pour une fiche
#: qui existe (`_fiches_existantes`, 2026-11-09).
_FICHES_D_OFFICE = range(1, 10)


def _poser_fiches(engine, ids=_FICHES_D_OFFICE):
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO artists (id, name) VALUES (900, 'Témoin')"))
        for i in ids:
            conn.execute(
                text("INSERT INTO tracks (id, title, artist_id) VALUES (:i, :t, 900)"),
                {"i": i, "t": f"Fiche {i}"},
            )


@pytest.fixture
def repo(data_manager):
    _poser_fiches(data_manager.engine)
    return SourceUsageRepository(data_manager.engine)


# ── L'écriture ────────────────────────────────────────────────────────────────
class TestSuivi:
    def test_un_echec_est_garde(self, repo):
        repo.record([_v(IssueKind.TIMEOUT, detail="délai", status_code=None)])
        (ligne,) = repo.echecs_suivis()
        assert ligne["track_id"] == 1 and ligne["source_key"] == "deezer"
        assert ligne["issue"] == "timeout" and ligne["message"] == "délai"
        assert ligne["n_echecs"] == 1

    def test_les_echecs_suivants_mettent_a_jour_sans_dupliquer(self, repo):
        repo.record([_v(IssueKind.TIMEOUT)])
        repo.record([_v(IssueKind.BLOCKED, at=_T0 + timedelta(hours=1), status_code=403)])
        (ligne,) = repo.echecs_suivis()
        assert ligne["n_echecs"] == 2
        assert ligne["issue"] == "blocked" and ligne["status_code"] == 403
        assert str(ligne["premier_echec"]).startswith("2026-09-30T10:00")
        assert str(ligne["dernier_echec"]).startswith("2026-09-30T11:00")

    @pytest.mark.parametrize("reponse", [IssueKind.OK, IssueKind.ABSENT])
    def test_une_reponse_de_la_source_retire_la_ligne(self, repo, reponse):
        """Une ABSENCE est une réponse : il n'y a rien à retenter."""
        repo.record([_v(IssueKind.UNREACHABLE)])
        repo.record([_v(reponse)])
        assert repo.echecs_suivis() == []

    @pytest.mark.parametrize(
        "neutre", [IssueKind.SKIPPED, IssueKind.CONFIG, IssueKind.INDETERMINATE]
    )
    def test_sans_reponse_ni_echec_rien_ne_bouge(self, repo, neutre):
        """Pas appelée, pas configurée, aucun signal : on ne sait pas si la source
        aurait répondu — la ligne reste, et aucune n'est créée."""
        repo.record([_v(IssueKind.TIMEOUT, track_id=1), _v(neutre, track_id=2)])
        repo.record([_v(neutre, track_id=1)])
        assert [r["track_id"] for r in repo.echecs_suivis()] == [1]

    def test_une_source_sans_besoin_solde_l_echec(self, repo, data_manager):
        """2026-11-08 : SongBPM, sauté parce que BPM, tonalité et durée sont là,
        ne répondait plus jamais ; son échec restait suivi à vie (71 lignes)."""
        from src.observability.issues import SANS_BESOIN

        repo.record([_v(IssueKind.UNREACHABLE, source="songbpm")])
        repo.record([_v(IssueKind.SKIPPED, source="songbpm", detail="autre motif")])
        assert len(repo.echecs_suivis()) == 1
        repo.record([_v(IssueKind.SKIPPED, source="songbpm", detail=SANS_BESOIN)])
        assert repo.echecs_suivis() == []
        with data_manager.engine.connect() as conn:
            constats = conn.execute(text("SELECT COUNT(*) FROM source_track_absences")).scalar()
        assert constats == 0  # elle n'a rien répondu : aucun constat d'absence

    def test_le_solde_ne_vaut_que_pour_le_meme_flux(self, repo):
        """`spotify_embed` sert l'identité ET les streams : une fiche qui n'a
        plus d'ID à chercher ne solde pas l'échec d'une lecture de streams."""
        from src.observability.issues import SANS_BESOIN

        repo.record(
            [
                _v(IssueKind.UNREACHABLE, source="spotify_embed", flow="identite"),
                _v(IssueKind.TIMEOUT, source="spotify_embed", flow="streams", track_id=2),
            ]
        )
        for tid in (1, 2):
            repo.record(
                [
                    _v(
                        IssueKind.SKIPPED,
                        source="spotify_embed",
                        flow="identite",
                        track_id=tid,
                        detail=SANS_BESOIN,
                    )
                ]
            )
        assert [(r["track_id"], r["flow"]) for r in repo.echecs_suivis()] == [(2, "streams")]

    def test_sans_besoin_emet_un_verdict_par_flux(self, monkeypatch):
        from src.observability import source_usage

        emis = []
        monkeypatch.setattr(source_usage, "_emit", emis.append)
        source_usage.sans_besoin("genius_api", 4, flux=("disco", "identite"))
        source_usage.sans_besoin("genius_api", None)
        assert [(v.flow, v.track_id, v.issue) for v in emis] == [
            ("disco", 4, IssueKind.SKIPPED),
            ("identite", 4, IssueKind.SKIPPED),
        ]

    def test_un_verdict_sans_morceau_est_ignore(self, repo):
        repo.record([_v(IssueKind.TIMEOUT, track_id=None)])
        assert repo.echecs_suivis() == []
        # … et un succès sans morceau n'efface rien.
        repo.record([_v(IssueKind.TIMEOUT, track_id=1)])
        repo.record([_v(IssueKind.OK, track_id=None)])
        assert len(repo.echecs_suivis()) == 1

    def test_l_ordre_du_lot_est_respecte(self, repo):
        repo.record([_v(IssueKind.TIMEOUT), _v(IssueKind.OK)])
        assert repo.echecs_suivis() == []
        repo.record([_v(IssueKind.OK), _v(IssueKind.TIMEOUT)])
        assert len(repo.echecs_suivis()) == 1

    def test_par_source_et_par_morceau(self, repo):
        repo.record(
            [
                _v(IssueKind.TIMEOUT, track_id=1, source="deezer"),
                _v(IssueKind.TIMEOUT, track_id=1, source="lrclib"),
                _v(IssueKind.PARSE, track_id=2, source="lrclib"),
            ]
        )
        repo.record([_v(IssueKind.OK, track_id=1, source="lrclib")])
        assert repo.morceaux_en_echec(["lrclib"]) == {2}
        assert repo.morceaux_en_echec(["deezer", "lrclib"]) == {1, 2}
        assert repo.morceaux_en_echec() == {1, 2}
        assert repo.morceaux_en_echec([]) == set()
        assert [r["source_key"] for r in repo.echecs_suivis(track_ids=[1])] == ["deezer"]

    def test_rien_n_est_rogne(self, repo, data_manager):
        """Contrairement à la fenêtre de diagnostic (50 par source)."""
        with data_manager.engine.begin() as conn:
            for i in range(10, 121):
                conn.execute(
                    text("INSERT INTO tracks (id, title, artist_id) VALUES (:i, :t, 900)"),
                    {"i": i, "t": f"Fiche {i}"},
                )
        repo.record([_v(IssueKind.TIMEOUT, track_id=i) for i in range(1, 121)])
        assert len(repo.morceaux_en_echec(["deezer"])) == 120


# ── Suppression et fusion de fiches : pas de cascade FK ───────────────────────
def _fiche(dm, artiste, titre):
    t = Track(title=titre, artist=artiste)
    return dm.save_track(t)


def _lignes(dm):
    with dm.engine.connect() as conn:
        return {
            tuple(r)
            for r in conn.execute(text("SELECT track_id, source_key FROM source_track_failures"))
        }


class TestFiches:
    def test_un_verdict_vide_du_tampon_apres_la_suppression_n_ecrit_rien(
        self, data_manager, repo, monkeypatch
    ):
        """2026-11-08, « Vidéo Clash Booba » (#25232) : l'absence LRCLIB lue à
        02:41:37 attendait dans le tampon de `source_usage` ; la règle
        non-musique a supprimé la page à 02:42:31, puis le vidage a écrit le
        constat sur une fiche qui n'existait plus (ligne orpheline)."""
        from src.observability import source_usage as su

        a = Artist(name="Booba")
        a.id = data_manager.save_artist(a)
        fiche = _fiche(data_manager, a, "Vidéo Clash Booba")
        monkeypatch.setattr(su, "_sink", None)
        su.reset()
        try:
            with su.track_scope(fiche):
                with su.observe("lrclib") as obs:
                    obs.absent("aucune parole")
                with su.observe("deezer") as obs:
                    obs.fail(IssueKind.TIMEOUT, "délai")
            assert data_manager.delete_track(fiche)
            repo.record(su.flush())
        finally:
            su.reset()
        repo.constater_absences(ABSENCE_CREDITS_GENIUS, [(fiche, datetime.now())])
        with data_manager.engine.connect() as conn:
            for table in ("source_track_absences", "source_track_failures"):
                n = conn.execute(
                    text(f"SELECT COUNT(*) FROM {table} WHERE track_id = :t"), {"t": fiche}
                ).scalar()
                assert n == 0, table

    def test_delete_track_purge(self, data_manager, repo):
        a = Artist(name="ISHA")
        a.id = data_manager.save_artist(a)
        t1, t2 = _fiche(data_manager, a, "Un"), _fiche(data_manager, a, "Deux")
        repo.record([_v(IssueKind.TIMEOUT, track_id=t1), _v(IssueKind.TIMEOUT, track_id=t2)])
        assert data_manager.delete_track(t1)
        assert _lignes(data_manager) == {(t2, "deezer")}

    def test_merge_tracks_garde_les_echecs_de_la_fiche_conservee(self, data_manager, repo):
        a = Artist(name="ISHA")
        a.id = data_manager.save_artist(a)
        garde, doublon = _fiche(data_manager, a, "Garde"), _fiche(data_manager, a, "Doublon")
        repo.record(
            [
                _v(IssueKind.TIMEOUT, track_id=garde, source="lrclib"),
                _v(IssueKind.TIMEOUT, track_id=doublon, source="deezer"),
            ]
        )
        assert data_manager.merge_tracks(garde, doublon)
        assert _lignes(data_manager) == {(garde, "lrclib")}


# ── La sélection `--echecs` ───────────────────────────────────────────────────
def _runtime(dm, disabled=frozenset()):
    return Runtime(
        data_manager=dm,
        genius_api=None,
        data_enricher=SimpleNamespace(get_available_sources=lambda: ["deezer", "spotify_id"]),
        deleted=None,
        disabled=SimpleNamespace(load_disabled_tracks=lambda nom: set(disabled)),
    )


def _artiste():
    a = Artist(name="A")
    a.tracks = [Track(title=f"T{i}", artist=a) for i in (1, 2, 3)]
    for i, t in enumerate(a.tracks, 1):
        t.id = i
        t.audio.bpm, t.audio.key = 100, 2  # rien ne « manque »
    return a


class TestSelection:
    def test_echecs_retient_les_morceaux_non_servis_par_ces_sources(self, data_manager, repo):
        repo.record(
            [
                _v(IssueKind.TIMEOUT, track_id=2, source="lrclib"),
                _v(IssueKind.TIMEOUT, track_id=3, source="deezer"),
            ]
        )
        sel = selection_morceaux(_runtime(data_manager), _artiste(), echecs=["lrclib"])
        assert [t.id for t in sel] == [2]

    def test_union_avec_manquants(self, data_manager, repo):
        a = _artiste()
        a.tracks[0].audio.bpm = None  # 1 manque son audio
        repo.record([_v(IssueKind.TIMEOUT, track_id=3, source="deezer")])
        sel = selection_morceaux(
            _runtime(data_manager), a, manquants=[Manque.AUDIO], echecs=["deezer"]
        )
        assert [t.id for t in sel] == [1, 3]

    def test_les_desactives_restent_exclus(self, data_manager, repo):
        repo.record([_v(IssueKind.TIMEOUT, track_id=2, source="deezer")])
        sel = selection_morceaux(
            _runtime(data_manager, disabled={2}), _artiste(), echecs=["deezer"]
        )
        assert sel == []

    def test_sources_suivies_de_l_enrichissement(self, data_manager):
        rt = _runtime(data_manager)
        # Par défaut, pas de recherche d'ID Spotify (étape Identité).
        assert enrichissement.sources_suivies(rt, enrichissement.OptionsEnrich()) == ("deezer",)
        explicite = enrichissement.OptionsEnrich(sources=("spotify_id", "reccobeats"))
        assert enrichissement.sources_suivies(rt, explicite) == ("spotify_embed", "reccobeats")

    def test_sources_suivies_des_credits(self):
        o = OptionsCredits(discogs=False, sync_musixmatch=True)
        assert o.sources_suivies() == (
            "genius_scrape",
            "genius_api",
            "lrclib",
            "ytmusic",
            "deezer_paroles",
            "musixmatch",
        )

    def test_le_cycle_passe_les_sources_du_flux(self, monkeypatch):
        vus = {}

        def selection(runtime, artist, *, manquants=(), echecs=(), track_ids=None, **options):
            vus["echecs"] = tuple(echecs)
            return []

        monkeypatch.setattr(cycle, "selection_morceaux", selection)
        monkeypatch.setattr(cycle.credits, "run", lambda *a, **k: None)
        opts = cycle.OptionsCycle(
            echecs=True, credits=OptionsCredits(genius=False, paroles_genius=False)
        )
        cycle.executer_etape(
            SimpleNamespace(), Artist(name="A"), "credits", opts, SimpleNamespace()
        )
        assert "discogs" in vus["echecs"] and "genius_scrape" not in vus["echecs"]


class TestRequalification:
    """CORRECTIFS 1.13 : les lignes écrites avant le correctif de classement."""

    def test_absence_retiree_annulation_en_timeout(self, repo):
        repo.record(
            [
                _v(IssueKind.CRASH, 1, "ytmusic", detail="pas de paroles pour cette vidéo"),
                _v(IssueKind.CRASH, 2, "songbpm", detail="CancelledError: "),
                _v(IssueKind.CRASH, 3, "ytmusic", detail="KeyError: 'videoId'"),
            ]
        )
        assert repo.requalifier_anciens_echecs() == (1, 1)
        restes = {r["track_id"]: r["issue"] for r in repo.echecs_suivis()}
        assert restes == {2: "timeout", 3: "crash"}

    def test_absence_lrclib_repondue_devient_un_constat(self, repo):
        """2026-10-11 : `/search` en 200 sans rien après un `/get` tombé était
        classé `unreachable` (313 morceaux) ; BPM Finder est retiré du projet."""
        aucune = "aucune parole pour ce morceau"
        repo.record(
            [
                _v(IssueKind.UNREACHABLE, 1, "lrclib", detail=aucune, status_code=200),
                _v(IssueKind.UNREACHABLE, 2, "lrclib", detail=aucune, status_code=503),
                _v(IssueKind.AUTH, 3, "bpmfinder", detail="session"),
            ]
        )
        assert repo.requalifier_anciens_echecs() == (2, 0)
        assert [r["track_id"] for r in repo.echecs_suivis()] == [2]
        assert repo.absences_recentes(["lrclib"], _T0 - timedelta(days=1)) == {1: {"lrclib"}}


# ── Les absences constatées (e46, 2026-10-11) ─────────────────────────────────
class TestAbsences:
    """Une source qui a RÉPONDU « rien » n'est plus redemandée hors mode forcé,
    pendant `settings.delai_absence_jours` — Discogs n'a rien pour 146 des 173
    morceaux d'Isha, qui étaient redemandés à chaque run."""

    def test_une_absence_est_datee_et_un_succes_la_retire(self, repo):
        maintenant = datetime.now()
        repo.record([_v(IssueKind.ABSENT, source="discogs", at=maintenant)])
        assert repo.absences_recentes(["discogs"], maintenant - timedelta(days=1)) == {
            1: {"discogs"}
        }
        repo.record([_v(IssueKind.OK, source="discogs", at=maintenant)])
        assert repo.absences_recentes(["discogs"], maintenant - timedelta(days=1)) == {}

    def test_un_echec_ne_pose_ni_ne_retire_d_absence(self, repo):
        maintenant = datetime.now()
        repo.record([_v(IssueKind.ABSENT, source="discogs", at=maintenant)])
        repo.record([_v(IssueKind.TIMEOUT, source="discogs", at=maintenant)])
        assert repo.absences_recentes(["discogs"], maintenant - timedelta(days=1)) == {
            1: {"discogs"}
        }

    def test_une_absence_recente_n_est_plus_un_manque(self, data_manager, repo):
        a = _artiste()
        a.tracks[0].audio.bpm = None
        a.tracks[1].audio.bpm = None
        repo.record([_v(IssueKind.ABSENT, track_id=1, source="getsongbpm", at=datetime.now())])
        sel = selection_morceaux(_runtime(data_manager), a, manquants=[Manque.AUDIO])
        assert [t.id for t in sel] == [2]

    def test_une_absence_trop_ancienne_redevient_un_manque(self, data_manager, repo):
        a = _artiste()
        a.tracks[0].audio.bpm = None
        ancienne = datetime.now() - timedelta(days=400)
        repo.record([_v(IssueKind.ABSENT, track_id=1, source="getsongbpm", at=ancienne)])
        sel = selection_morceaux(_runtime(data_manager), a, manquants=[Manque.AUDIO])
        assert [t.id for t in sel] == [1]

    def test_l_absence_d_une_autre_famille_ne_couvre_pas(self, data_manager, repo):
        """Discogs qui n'a rien ne dispense pas de chercher un BPM."""
        a = _artiste()
        a.tracks[0].audio.bpm = None
        repo.record([_v(IssueKind.ABSENT, track_id=1, source="discogs", at=datetime.now())])
        sel = selection_morceaux(_runtime(data_manager), a, manquants=[Manque.AUDIO])
        assert [t.id for t in sel] == [1]


# ── Les constats PAR DONNÉE (2026-10-29, sans migration) ──────────────────────
class TestAbsencesParDonnee:
    """Une page Genius LUE sans aucun crédit pose `genius_scrape:credits`
    (`runtime.ABSENCE_CREDITS_GENIUS`). Avant, 0 constat sur 15 217 lectures :
    la sélection comptait ces pages « manquantes » pour toujours (A2H : 37)."""

    def _sans_credits(self):
        a = _artiste()
        for t in a.tracks:
            t.genius_url = f"https://genius.com/{t.title}-lyrics"
            t.credits = [Credit(name="X", role=CreditRole.PRODUCER, source="genius")]
            t.lyrics.text = "la la"
        a.tracks[0].credits = []
        return a

    def test_constat_pose_date_en_avant_et_leve(self, repo):
        cle = ABSENCE_CREDITS_GENIUS
        lu = datetime.now() - timedelta(days=3)
        repo.constater_absences(cle, [(1, lu)])
        assert repo.absences_recentes([cle], lu - timedelta(days=1)) == {1: {cle}}
        # Une lecture plus ANCIENNE ne recule pas le constat.
        repo.constater_absences(cle, [(1, lu - timedelta(days=20))])
        assert repo.absences_recentes([cle], lu - timedelta(hours=1)) == {1: {cle}}
        repo.constater_absences(cle, [], retirer=[1])
        assert repo.absences_recentes([cle], lu - timedelta(days=30)) == {}

    def test_le_verdict_ok_de_la_source_ne_leve_pas_le_constat_de_la_donnee(self, repo):
        """La page est venue (`ok`) : ça ne dit pas qu'elle a des crédits."""
        maintenant = datetime.now()
        repo.constater_absences(ABSENCE_CREDITS_GENIUS, [(1, maintenant)])
        repo.record([_v(IssueKind.OK, source="genius_scrape", at=maintenant)])
        assert repo.absences_recentes([ABSENCE_CREDITS_GENIUS], maintenant - timedelta(days=1)) == {
            1: {ABSENCE_CREDITS_GENIUS}
        }

    def test_une_page_lue_sans_credit_n_est_plus_un_manque(self, data_manager, repo):
        a = self._sans_credits()
        rt = _runtime(data_manager)
        assert [t.id for t in selection_morceaux(rt, a, manquants=[Manque.CREDITS_GENIUS])] == [1]
        repo.constater_absences(ABSENCE_CREDITS_GENIUS, [(1, datetime.now())])
        assert selection_morceaux(rt, a, manquants=[Manque.CREDITS_GENIUS]) == []

    def test_le_constat_expire_comme_les_autres(self, data_manager, repo):
        a = self._sans_credits()
        repo.constater_absences(ABSENCE_CREDITS_GENIUS, [(1, datetime.now() - timedelta(days=400))])
        sel = selection_morceaux(_runtime(data_manager), a, manquants=[Manque.CREDITS_GENIUS])
        assert [t.id for t in sel] == [1]

    def test_une_page_sans_credit_ne_fait_pas_taire_les_paroles(self, data_manager, repo):
        """Sous la clé nue `genius_scrape`, le constat aurait aussi dispensé de
        chercher les paroles (YTM compris) : c'est pourquoi il est PAR DONNÉE."""
        a = self._sans_credits()
        a.tracks[0].lyrics.text = None
        repo.constater_absences(ABSENCE_CREDITS_GENIUS, [(1, datetime.now())])
        sel = selection_morceaux(_runtime(data_manager), a, manquants=[Manque.PAROLES])
        assert [t.id for t in sel] == [1]
