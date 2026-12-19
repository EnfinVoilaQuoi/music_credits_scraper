"""`python -m src.cli` — exécution : progression console, Ctrl-C, fermeture,
sous-commandes `artiste add` / `certifs update` / `certifs apply`, et les
sorties d'exception (ambigu sans candidat, `SystemExit` non textuel ré-élevé,
`KeyboardInterrupt` = PARTIEL). Complète `test_cli.py` (parsing + codes)."""

import signal
from types import SimpleNamespace

import pytest

from src import cli
from src.concurrency import lifecycle
from src.services import artiste, certifs
from tests.test_cli import sans_effets  # noqa: F401 — fixture partagée


class TestRecitConsole:
    def test_l_avancement_passe_par_le_recit_et_non_par_print(self, capsys, caplog):
        """La CLI n'imprime plus chaque morceau : son hook est le récit espacé,
        le même que la console de la GUI (`tests/test_journal_recit.py`)."""
        caplog.set_level("INFO", logger="recit")
        cli._hooks().progress(0, 0, "SNEP…", "Certifs")
        assert capsys.readouterr().out == ""
        assert "▸ Certifs — SNEP…" in caplog.text

    def test_verbeux_passe_la_console_en_mode_tout(self, monkeypatch):
        vus = []
        monkeypatch.setattr(cli, "configurer_journaux", lambda console=None: vus.append(console))
        cli._configurer_console(cli.build_parser().parse_args(["-v", "disco", "Isha"]))
        cli._configurer_console(cli.build_parser().parse_args(["disco", "Isha"]))
        assert vus == ["tout", "recit"]


class TestCtrlC:
    def test_premier_demande_l_arret_le_second_sort(self, monkeypatch, capsys):
        poses = {}
        monkeypatch.setattr(cli.signal, "signal", lambda sig, h: poses.update(sig=sig, h=h))
        monkeypatch.setattr(cli.lifecycle, "request_stop", lambda: poses.update(stop=True))
        cli._installer_ctrl_c()
        assert poses["sig"] == signal.SIGINT
        poses["h"](signal.SIGINT, None)
        assert poses["stop"] is True
        with pytest.raises(KeyboardInterrupt):
            poses["h"](signal.SIGINT, None)
        out = capsys.readouterr().out
        assert "Arrêt demandé" in out and "Second Ctrl-C" in out


class TestFermer:
    def test_chaque_etape_est_best_effort(self, monkeypatch):
        journal = []
        monkeypatch.setattr(cli.lifecycle, "shutdown_workers", lambda: journal.append("workers"))

        def casse():
            journal.append("close")
            raise RuntimeError("enricher")

        def stop_pw():
            journal.append("playwright")
            raise RuntimeError("pw")

        monkeypatch.setattr("src.scrapers.playwright_manager.stop_playwright", stop_pw)
        cli._fermer(SimpleNamespace(data_enricher=SimpleNamespace(close=casse)))
        assert journal == ["workers", "close", "playwright"]


class TestSousCommandes:
    def test_artiste_add(self, sans_effets, monkeypatch, capsys):  # noqa: F811
        art = SimpleNamespace(name="Swing", genius_id=7, tracks=[1, 2])
        monkeypatch.setattr(cli.artiste, "charger_ou_ajouter", lambda rt, nom, genius_id=None: art)
        assert cli.main(["artiste", "add", "Swing", "--genius-id", "7"]) == cli.COMPLET
        assert "✅ Swing — ID Genius 7 — 2 morceau(x) en base" in capsys.readouterr().out

    def test_artiste_add_sans_genius(self, sans_effets, monkeypatch, capsys):  # noqa: F811
        vus = {}

        def ajouter(rt, nom, *, deezer_id, spotify_id=None, discogs_id=None):
            vus.update(nom=nom, deezer_id=deezer_id, spotify_id=spotify_id, discogs_id=discogs_id)
            return SimpleNamespace(name=nom, genius_id=None, deezer_id=deezer_id, tracks=[])

        monkeypatch.setattr(cli.artiste, "ajouter_sans_genius", ajouter)
        argv = ["artiste", "add", "Redbong", "--sans-genius", "--deezer-id", "58651"]
        argv += ["--spotify-artist-id", "0ASL", "--discogs-artist-id", "442813"]
        assert cli.main(argv) == cli.COMPLET
        assert vus == {
            "nom": "Redbong",
            "deezer_id": 58651,
            "spotify_id": "0ASL",
            "discogs_id": 442813,
        }
        assert "Redbong — sans page Genius (Deezer 58651)" in capsys.readouterr().out

    def test_artiste_add_sans_genius_exige_l_id_deezer(
        self, sans_effets, monkeypatch, capsys  # noqa: F811
    ):
        monkeypatch.setattr(cli.artiste, "ajouter_sans_genius", pytest.fail)
        assert cli.main(["artiste", "add", "Redbong", "--sans-genius"]) == cli.ERREUR
        argv = ["artiste", "add", "R", "--sans-genius", "--deezer-id", "1", "--genius-id", "2"]
        assert cli.main(argv) == cli.ERREUR
        assert "exige --deezer-id" in capsys.readouterr().out

    def test_artiste_add_sans_genius_refuse(self, sans_effets, monkeypatch, capsys):  # noqa: F811
        def refuser(rt, nom, *, deezer_id, spotify_id=None, discogs_id=None):
            raise artiste.AjoutRefuse("ID Deezer 1 = « Redbone », pas « Redbong »")

        monkeypatch.setattr(cli.artiste, "ajouter_sans_genius", refuser)
        assert cli.main(["artiste", "add", "Redbong", "--sans-genius", "--deezer-id", "1"]) == (
            cli.ERREUR
        )
        assert "Redbone" in capsys.readouterr().out

    def test_certifs_update(self, sans_effets, monkeypatch, capsys):  # noqa: F811
        vus = {}

        def maj(noms, *, should_stop, progres):
            vus["noms"] = noms
            return certifs.BilanCertifs(lignes=["SNEP : ok", "BPI : ok"])

        monkeypatch.setattr(cli.certifs, "mettre_a_jour", maj)
        # Jamais le vrai corpus (`data/`) : la pose des nouvelles est rejouée à vide.
        monkeypatch.setattr(cli.certifs, "cles_du_corpus", lambda: {"avant"})
        monkeypatch.setattr(
            cli.certifs,
            "reposer_apres_maj",
            lambda rt, avant, progres=None: vus.setdefault("avant", avant) and [],
        )
        assert cli.main(["certifs", "update", "SNEP", "BPI"]) == cli.COMPLET
        assert vus["avant"] == {"avant"}
        assert vus["noms"] == ["SNEP", "BPI"] and "SNEP : ok\nBPI : ok" in capsys.readouterr().out
        # Sans source : `None` = toutes.
        cli.main(["certifs", "update"])
        assert vus["noms"] is None

    def test_certifs_nettoyer(self, sans_effets, monkeypatch, capsys):  # noqa: F811
        from src.services import certifs_maintenance as m

        vus = []

        def nettoyer(source, *, appliquer):
            vus.append((source, appliquer))
            return m.Constat("le rapport", "BPI nettoyé", ok=source == "BPI")

        monkeypatch.setattr(m, "nettoyer", nettoyer)
        assert cli.main(["certifs", "nettoyer", "bpi"]) == cli.COMPLET
        assert cli.main(["certifs", "nettoyer", "SNEP", "--a-blanc"]) == cli.ERREUR
        assert vus == [("BPI", True), ("SNEP", False)]
        assert "le rapport" in capsys.readouterr().out

    def test_certifs_combler(self, sans_effets, monkeypatch, capsys):  # noqa: F811
        from src.services import certifs_maintenance as m

        trous = ["2020-02"]
        monkeypatch.setattr(m, "valider", lambda s: m.Constat("", "", trous=trous))
        lances = []

        def rattraper(source, commandes, **_):
            lances.append((source, len(commandes)))
            b = certifs.BilanCertifs(lignes=["BPI 1/1 : ok"])
            b.interrompu("1 en échec")
            return b

        monkeypatch.setattr(m, "rattraper", rattraper)
        poses = []
        monkeypatch.setattr(cli.certifs, "cles_du_corpus", set)
        monkeypatch.setattr(
            cli.certifs, "reposer_apres_maj", lambda rt, avant, progres=None: poses.append(1)
        )
        assert cli.main(["certifs", "combler", "BPI", "--a-blanc"]) == cli.COMPLET
        assert "--from 01-02-2020" in capsys.readouterr().out and not lances
        assert cli.main(["certifs", "combler", "BPI"]) == cli.PARTIEL
        assert lances == [("BPI", 1)] and poses, "ce qui est arrivé se pose, même partiel"
        trous.clear()
        assert cli.main(["certifs", "combler", "BPI"]) == cli.COMPLET and len(lances) == 1

    def test_certifs_apply(self, sans_effets, monkeypatch, capsys):  # noqa: F811
        art = SimpleNamespace(name="S", id=1, tracks=[])
        monkeypatch.setattr(cli.artiste, "charger", lambda rt, nom: art)
        b = certifs.BilanCertifs(rapport="3 morceau(x) certifié(s)")
        b.interrompu("aucun morceau chargé")
        monkeypatch.setattr(cli.certifs, "appliquer", lambda rt, a: b)
        assert cli.main(["certifs", "apply", "S"]) == cli.PARTIEL
        assert "3 morceau(x) certifié(s)" in capsys.readouterr().out


class TestSorties:
    def test_ambigu_sans_candidat(self, sans_effets, monkeypatch, capsys):  # noqa: F811
        def lever(runtime, nom, genius_id=None):
            raise artiste.ArtisteAmbigu(nom, [])

        monkeypatch.setattr(cli.artiste, "charger_ou_ajouter", lever)
        assert cli.main(["artiste", "add", "Nobody"]) == cli.AMBIGU
        assert "(aucun)" in capsys.readouterr().out

    def test_system_exit_non_textuel_est_reeleve(self, sans_effets, monkeypatch):  # noqa: F811
        def lever(runtime, nom, genius_id=None):
            raise SystemExit(3)

        monkeypatch.setattr(cli.artiste, "charger_ou_ajouter", lever)
        with pytest.raises(SystemExit) as exc:
            cli.main(["artiste", "add", "S"])
        assert exc.value.code == 3

    def test_keyboard_interrupt_est_partiel(self, sans_effets, monkeypatch, capsys):  # noqa: F811
        def lever(runtime, nom, genius_id=None):
            raise KeyboardInterrupt

        monkeypatch.setattr(cli.artiste, "charger_ou_ajouter", lever)
        assert cli.main(["artiste", "add", "S"]) == cli.PARTIEL
        assert "Interrompu" in capsys.readouterr().out


@pytest.fixture(autouse=True)
def _drapeau_propre():
    yield
    lifecycle.reset()
