"""Service cycle — `executer_etape` est le SEUL aiguillage vers les services.

Complète `test_services_cycle.py` : chaque étape reçoit ce que le cycle lui
prépare (sélection `--manquants` PAR flux, intersection avec `track_ids`
pour les streams, certifs = recherche PUIS application sur la discographie
rechargée), une étape inconnue lève, et `resume`/`resume_etape` délèguent.
"""

import asyncio
from types import SimpleNamespace

import pytest

from src.models import Artist, Track
from src.services import certifs, credits, cycle, discographie, enrichissement, streams
from src.services.runtime import Bilan, Hooks, Manque, Runtime


@pytest.fixture(autouse=True)
def _aucune_absence_memorisee(monkeypatch):
    """Les faux runtimes de ce fichier n'ont pas de base : la lecture des
    constats d'absence (e46) est neutralisée — aucun constat."""
    monkeypatch.setattr("src.services.runtime.absences_recentes", lambda runtime, sources: {})


def _rt(tracks):
    dm = SimpleNamespace(discographie_reunie=lambda a: list(tracks))
    disabled = SimpleNamespace(load_disabled_tracks=lambda nom: set())
    return Runtime(
        data_manager=dm, genius_api=None, data_enricher=None, deleted=None, disabled=disabled
    )


def _artist(tracks):
    a = Artist(name="Swing", genius_id=1)
    a.id = 7
    a.tracks = tracks
    return a


def _track(tid, *, bpm=None, streams_ok=False):
    t = Track(title=f"T{tid}", artist=Artist(name="Swing"))
    t.id = tid
    t.genius_url = f"https://genius.com/Swing-t{tid}-lyrics"
    t.audio.bpm, t.audio.key = bpm, ("C" if bpm else None)
    if streams_ok:
        t.streams.spotify_streams, t.streams.ytm_streams = 1, 1
    return t


class TestManquesCredits:
    def test_toutes_les_familles(self):
        o = credits.OptionsCredits()
        assert cycle.manques_credits(o) == [
            Manque.CREDITS_GENIUS,
            Manque.CREDITS_DISCOGS,
            Manque.PAROLES,
            Manque.TIMESTAMPS,
        ]

    def test_aucune(self):
        o = credits.OptionsCredits(
            genius=False,
            discogs=False,
            paroles_genius=False,
            paroles_ytm=False,
            sync_lrclib=False,
            sync_ytm=False,
        )
        assert cycle.manques_credits(o) == []


class TestExecuterEtape:
    def test_credits_recoit_la_selection_manquants(self, monkeypatch):
        vus = {}
        monkeypatch.setattr(
            cycle.credits, "run", lambda rt, a, tracks, o, h: vus.update(t=tracks) or Bilan()
        )
        tracks = [_track(1), _track(2)]
        tracks[0].credits.append(
            SimpleNamespace(source="genius"),
        )
        opts = cycle.OptionsCycle(
            manquants=True,
            credits=credits.OptionsCredits(
                discogs=False,
                paroles_genius=False,
                paroles_ytm=False,
                sync_lrclib=False,
                sync_ytm=False,
            ),
        )
        cycle.executer_etape(_rt(tracks), _artist(tracks), "credits", opts, Hooks())
        assert [t.id for t in vus["t"]] == [2]

    def test_credits_restreint_aux_fiches_demandees(self, monkeypatch):
        """`credits --fiches` (2026-10-31) : seules ces fiches, même complètes
        quand l'option force."""
        vus = {}
        monkeypatch.setattr(
            cycle.credits, "run", lambda rt, a, tracks, o, h: vus.update(t=tracks) or Bilan()
        )
        tracks = [_track(1), _track(2), _track(3)]
        opts = cycle.OptionsCycle(
            credits=credits.OptionsCredits(force_credits=True, track_ids=frozenset({1, 3}))
        )
        cycle.executer_etape(_rt(tracks), _artist(tracks), "credits", opts, Hooks())
        assert [t.id for t in vus["t"]] == [1, 3]

    def test_enrich_restreint_aux_fiches_demandees(self, monkeypatch):
        vus = {}
        monkeypatch.setattr(
            cycle.enrichissement, "run", lambda rt, a, tracks, o, h: vus.update(t=tracks) or Bilan()
        )
        tracks = [_track(1), _track(2), _track(3)]
        opts = cycle.OptionsCycle(
            enrich=enrichissement.OptionsEnrich(force_update=True, track_ids=frozenset({2}))
        )
        cycle.executer_etape(_rt(tracks), _artist(tracks), "enrich", opts, Hooks())
        assert [t.id for t in vus["t"]] == [2]

    def test_enrich_ne_garde_que_l_audio_absent(self, monkeypatch):
        vus = {}
        monkeypatch.setattr(
            cycle.enrichissement,
            "run",
            lambda rt, a, tracks, o, h: vus.update(t=tracks) or Bilan(),
        )
        tracks = [_track(1, bpm=90), _track(2)]
        opts = cycle.OptionsCycle(manquants=True)
        cycle.executer_etape(_rt(tracks), _artist(tracks), "enrich", opts, Hooks())
        assert [t.id for t in vus["t"]] == [2]

    def test_streams_intersecte_manquants_et_track_ids(self, monkeypatch):
        vus = {}
        monkeypatch.setattr(cycle.streams, "track_ids_actifs", lambda rt, a, ids, **k: ids)
        monkeypatch.setattr(
            cycle.streams, "run", lambda rt, a, o, h: vus.update(ids=o.track_ids) or Bilan()
        )
        tracks = [_track(1), _track(2), _track(3, streams_ok=True)]
        opts = cycle.OptionsCycle(
            manquants=True, streams=streams.OptionsStreams(track_ids=frozenset({2, 3}))
        )
        cycle.executer_etape(_rt(tracks), _artist(tracks), "streams", opts, Hooks())
        assert vus["ids"] == frozenset({2})  # 1 hors track_ids, 3 déjà pourvu

    def test_streams_sans_manquants_transmet_les_ids_tels_quels(self, monkeypatch):
        vus = {}
        monkeypatch.setattr(cycle.streams, "track_ids_actifs", lambda rt, a, ids, **k: ids)
        monkeypatch.setattr(cycle.streams, "run", lambda rt, a, o, h: vus.update(o=o) or Bilan())
        opts = cycle.OptionsCycle(streams=streams.OptionsStreams(kworb=False, ytm_channel="@x"))
        cycle.executer_etape(_rt([]), _artist([]), "streams", opts, Hooks())
        assert vus["o"].track_ids is None and not vus["o"].kworb and vus["o"].ytm_channel == "@x"

    def test_streams_dit_si_les_ids_sont_tous_les_actifs_ou_une_selection(self, monkeypatch):
        vus = {}
        monkeypatch.setattr(
            cycle.streams, "track_ids_actifs", lambda rt, a, ids, **k: frozenset({1, 2})
        )
        monkeypatch.setattr(cycle.streams, "run", lambda rt, a, o, h: vus.update(o=o) or Bilan())
        cycle.executer_etape(_rt([]), _artist([]), "streams", cycle.OptionsCycle(), Hooks())
        assert vus["o"].tous_les_actifs
        nommee = streams.OptionsStreams(track_ids=frozenset({2}), fiches=frozenset({2}))
        opts = cycle.OptionsCycle(streams=nommee)
        cycle.executer_etape(_rt([]), _artist([]), "streams", opts, Hooks())
        assert not vus["o"].tous_les_actifs

    def test_certifs_recherche_puis_applique_sur_la_disco_rechargee(self, monkeypatch):
        journal = []
        monkeypatch.setattr(cycle.certifs, "noms_de_recherche_pour", lambda rt, a: ["Swing"])

        def recherche(noms, *, sources, progres, artiste=None, should_stop):
            progres("SNEP…")
            journal.append(("recherche", noms, sources))
            journal.append(("registre", artiste))
            b = certifs.BilanCertifs(lignes=["SNEP : ok"], rapport="rapport")
            return b

        def appliquer(rt, a):
            journal.append(("appliquer", len(a.tracks)))
            b = certifs.BilanCertifs(certifies=3, rapport="3 certifiés")
            b.erreurs.append("X")
            return b

        monkeypatch.setattr(cycle.certifs, "rechercher_artiste", recherche)
        monkeypatch.setattr(cycle.certifs, "appliquer", appliquer)
        progres = []
        hooks = Hooks(progress=lambda c, t, m, tache: progres.append((m, tache)))
        art = _artist([])
        rt = _rt([_track(1), _track(2)])  # la disco RÉUNIE relue avant l'application
        b = cycle.executer_etape(rt, art, "certifs", cycle.OptionsCycle(), hooks)
        assert journal == [
            ("recherche", ["Swing"], certifs.SOURCES_PAR_ARTISTE),
            ("registre", "Swing"),  # le run est noté au nom de l'artiste (cert_runs)
            ("appliquer", 2),
        ]
        assert b.certifies == 3 and b.erreurs == ["X"] and b.rapport == "rapport\n\n3 certifiés"
        assert progres == [("SNEP…", "Certifs")]

    def test_etape_inconnue_leve(self):
        with pytest.raises(ValueError):
            cycle.executer_etape(_rt([]), _artist([]), "bidule", cycle.OptionsCycle(), Hooks())


class TestResumes:
    def test_les_pages_supprimees_desactivees_se_disent(self):
        b = cycle.BilanCycle(artist_name="S", pages_supprimees_desactivees=3)
        assert "3 page(s) supprimée(s) de Genius" in cycle.resume(b, cycle.OptionsCycle())

    def test_une_etape_sans_morceau_a_traiter_laisse_le_cycle_complet(self, monkeypatch):
        """Le vrai parcours : toutes les fiches ont leur audio, la sélection est vide.
        Larry Fisherman rendait le code 2 pour cette seule raison (2026-11-06)."""
        monkeypatch.setattr(
            enrichissement,
            "run",
            lambda *a, **k: asyncio.run(enrichissement.run_async(*a, **k)),
        )
        monkeypatch.setattr(enrichissement, "sources_suivies", lambda runtime, options: ())
        artist = _artist([_track(1, bpm=120)])
        rt = _rt(artist.tracks)
        monkeypatch.setattr("src.services.runtime.est_manquant", lambda track, kind, **k: False)
        options = cycle.OptionsCycle()
        b = cycle.executer_etape(rt, artist, "enrich", options, Hooks())
        assert b.complete and b.motif == "rien à traiter"
        bilan = cycle.BilanCycle(artist_name="Swing", etapes={"enrich": b})
        txt = cycle.resume(bilan, options)
        assert "✅ rien à traiter" in txt and txt.endswith("COMPLET")

    def test_resume_liste_les_non_lancees(self):
        b = cycle.BilanCycle(artist_name="S", non_lancees=["streams", "certifs"])
        b.etapes["disco"] = Bilan()
        b.interrompu("arrêt demandé avant streams")
        txt = cycle.resume(b, cycle.OptionsCycle())
        assert "disco    ✅" in txt and "streams  ⏹️ non lancée" in txt
        assert txt.endswith("INCOMPLET — arrêt demandé avant streams")

    def test_resume_etape_delegue_a_chaque_service(self, monkeypatch):
        monkeypatch.setattr(cycle.discographie, "resume", lambda b, a: "D")
        monkeypatch.setattr(cycle.credits, "resume", lambda b, o: "C")
        monkeypatch.setattr(cycle.enrichissement, "resume", lambda b, o: "E")
        monkeypatch.setattr(cycle.streams, "resume", lambda b, o: "S")
        o, art = cycle.OptionsCycle(), _artist([])
        assert cycle.resume_etape("disco", discographie.BilanDisco(), o, art) == "D"
        assert cycle.resume_etape("credits", credits.BilanCredits(), o, art) == "C"
        assert cycle.resume_etape("enrich", enrichissement.BilanEnrich(), o, art) == "E"
        assert cycle.resume_etape("streams", streams.BilanStreams(), o, art) == "S"
        c = certifs.BilanCertifs(lignes=["a", "b"])
        assert cycle.resume_etape("certifs", c, o, art) == "a\nb"
        c.rapport = "R"
        assert cycle.resume_etape("certifs", c, o, art) == "R"
        b = Bilan()
        assert cycle.resume_etape("bidule", b, o, art) == str(b)

    @pytest.mark.parametrize("etape", list(cycle.ETAPES))
    def test_une_etape_qui_a_leve_se_resume_sans_planter(self, etape):
        """2026-11-08 : crédits d'Alpha Wann en exception (coupure réseau) ; le
        `Bilan` nu du cycle faisait planter `credits.resume`, donc le run, avant
        son audit."""
        b = Bilan(complete=False, motif="exception : ServerNotFoundError")
        txt = cycle.resume_etape(etape, b, cycle.OptionsCycle(), _artist([]))
        assert txt == "⚠️ étape en échec — exception : ServerNotFoundError"

    def test_etapes_disponibles(self):
        assert list(cycle.etapes_disponibles()) == list(cycle.ETAPES)


class TestEtapeIdentite:
    """2026-09-28 : `identite` entre disco et credits ; dans un cycle qui la
    lance, disco ne refait pas Deezer et enrich ni MusicBrainz ni la nature des
    disques (une responsabilité, une étape)."""

    def test_aiguillage(self, monkeypatch):
        from src.services import identite

        vus = []
        monkeypatch.setattr(identite, "run", lambda rt, a, o, h: vus.append(o) or Bilan())
        o = cycle.OptionsCycle(identite=identite.OptionsIdentite(force=True))
        cycle.executer_etape(_rt([]), _artist([]), "identite", o, Hooks())
        assert vus == [o.identite]

    @pytest.mark.parametrize(
        ("etape", "corrige"),
        [("identite", True), ("streams", True), ("credits", False), ("disco", False)],
    )
    def test_une_etape_seule_qui_pose_des_id_passe_le_correcteur(self, monkeypatch, etape, corrige):
        """2026-10-28 : l'identité de Kanye pose deux ID que la règle « le
        catalogue désigne la page » retire — le correcteur ne tournait qu'après
        `credits`, `certifs` et le cycle complet."""
        from src.services import revue_auto

        monkeypatch.setattr(cycle, "executer_etape", lambda *a: Bilan())
        appels = []
        monkeypatch.setattr(
            revue_auto,
            "corriger_apres_run",
            lambda dm, a: appels.append(a.name) or SimpleNamespace(appliquees=["x"]),
        )
        art = _artist([])
        b = cycle.executer_etape_seule(_rt([]), art, etape, cycle.OptionsCycle(), Hooks())
        assert appels == ([art.name] if corrige else [])
        assert b.corrections == (["x"] if corrige else [])

    @pytest.mark.parametrize(
        ("worker", "etape"),
        [("src/gui/workers/identite.py", "identite"), ("src/gui/workers/streams.py", "streams")],
    )
    def test_les_workers_ctk_passent_le_correcteur(self, worker, etape):
        """2026-10-29 : la GUI CTk lance le service de l'étape elle-même ; sans
        l'appel, une Identité ou des Streams lancés depuis l'IHM ne passaient
        jamais le correcteur du panneau (la GUI Qt passe par `cycle.run`)."""
        import ast
        from pathlib import Path

        arbre = ast.parse((Path(__file__).resolve().parents[1] / worker).read_text("utf-8"))
        appels = [
            n
            for n in ast.walk(arbre)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr == "corriger_apres_etape_seule"
        ]
        assert [a.args[2].value for a in appels] == [etape]

    def test_rattrapage_discogs_en_fin_de_cycle(self, monkeypatch):
        from src.services import identite, revue_auto

        monkeypatch.setattr(cycle, "executer_etape", lambda *a: identite.BilanIdentite())
        monkeypatch.setattr(
            cycle.artiste, "charger_ou_ajouter", lambda rt, n, genius_id=None: _artist([])
        )
        monkeypatch.setattr(
            revue_auto, "corriger_apres_run", lambda dm, a: SimpleNamespace(appliquees=[])
        )
        appels = []
        monkeypatch.setattr(
            identite,
            "rattraper_discogs",
            lambda rt, a: appels.append(a.name)
            or identite.PropositionsIdentite(identite_discogs="Discogs : par les disques"),
        )
        bilan = cycle.run(_rt([]), "Swing", cycle.OptionsCycle(only=("identite",)), Hooks())
        assert appels == ["Swing"]
        assert "fin de cycle" in bilan.etapes["identite"].artistes["discogs"]
        appels.clear()
        cycle.run(_rt([]), "Swing", cycle.OptionsCycle(only=("disco",)), Hooks())
        assert appels == []
