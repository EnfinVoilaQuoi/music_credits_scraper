"""`python -m src.cli` : chaque drapeau atterrit dans le bon champ d'options, les
codes de sortie disent l'état du run, et l'artiste ambigu est LISTÉ, jamais
choisi. Aucun service réel n'est appelé."""

from types import SimpleNamespace

import pytest

from src import cli
from src.services import artiste, cycle
from src.services.runtime import Bilan


def _parse(*argv):
    return cli.build_parser().parse_args(list(argv))


class TestParsingDisco:
    def test_defauts_gui(self):
        o = cli.options_disco(_parse("disco", "Swing"))
        assert o.max_songs is None and o.include_features and o.prefill and o.download_images
        assert not o.update_only and o.include_secondary and o.respect_deleted

    def test_chaque_case(self):
        o = cli.options_disco(
            _parse(
                "disco",
                "Swing",
                "--max-songs",
                "10",
                "--no-features",
                "--no-prefill",
                "--no-secondaires",
                "--no-respecter-supprimes",
                "--no-images",
                "--maj",
            )
        )
        assert o.max_songs == 10 and not o.include_features and not o.prefill
        assert not o.include_secondary and not o.respect_deleted and not o.download_images
        assert o.update_only


class TestParsingCredits:
    def test_defauts_et_forces(self):
        o = cli.options_credits(_parse("credits", "Swing"))
        assert o.genius and o.discogs and o.paroles_genius and o.paroles_ytm
        assert o.sync_lrclib and o.sync_ytm and not o.sync_musixmatch
        o = cli.options_credits(
            _parse(
                "credits",
                "Swing",
                "--no-discogs",
                "--force-credits",
                "--no-paroles-ytm",
                "--musixmatch",
                "--force-sync",
                "--no-ytm",
            )
        )
        assert not o.discogs and o.force_credits and not o.paroles_ytm
        assert o.sync_musixmatch and o.force_sync and not o.sync_ytm

    def test_manquants(self):
        assert _parse("credits", "Swing", "--manquants").manquants
        assert not _parse("credits", "Swing").manquants

    def test_echecs(self):
        assert _parse("credits", "Swing", "--echecs").echecs
        assert _parse("enrich", "Swing", "--echecs").echecs
        assert cli.options_cycle(_parse("cycle", "Swing", "--echecs")).echecs
        assert not cli.options_etape_seule(_parse("credits", "Swing"), "credits").echecs
        # Streams n'a pas d'échec par morceau (pages artiste/album) : pas de drapeau.
        with pytest.raises(SystemExit):
            _parse("streams", "Swing", "--echecs")


class TestParsingEnrichStreams:
    def test_enrich(self):
        o = cli.options_enrich(_parse("enrich", "S", "--sources", "reccobeats, deezer", "--force"))
        assert o.sources == ("reccobeats", "deezer") and o.force_update
        assert cli.options_enrich(_parse("enrich", "S")).sources is None

    def test_drapeaux_deplaces_vers_identite(self, capsys):
        """2026-09-28 : reconnus pour DIRE où ils sont passés, rien n'est lancé."""
        assert cli.executer(_parse("enrich", "S", "--no-musicbrainz"), runtime=None) == cli.ERREUR
        assert "identite S --no-musicbrainz" in capsys.readouterr().out
        assert cli.executer(_parse("disco", "S", "--deezer-id", "42"), runtime=None) == cli.ERREUR
        assert "identite S --deezer-id 42" in capsys.readouterr().out

    def test_streams(self):
        o = cli.options_streams(
            _parse("streams", "S", "--no-kworb", "--spotify-full", "--ytm-channel", "@x")
        )
        assert not o.kworb and o.spotify_full and o.ytm and o.ytm_channel == "@x"

    @pytest.mark.parametrize(
        ("drapeaux", "page", "crawl"),
        [
            ((), True, True),
            (("--no-spotify-web",), False, False),
            (("--no-spotify-full",), True, False),
            (("--no-spotify-web", "--no-spotify-full"), False, False),
            (("--no-spotify-web", "--spotify-full"), False, True),
        ],
    )
    @pytest.mark.parametrize("commande", ["streams", "cycle"])
    def test_no_spotify_web_seul_coupe_tout_spotify(self, commande, drapeaux, page, crawl):
        """Lot E4 du 2026-12-23 : le crawl complet, vrai par défaut, rouvrait les
        pages Spotify d'un run voulu YouTube Music seul. Demandé, il reste."""
        o = cli.options_streams(_parse(commande, "S", *drapeaux))
        assert (o.spotify_web, o.spotify_full) == (page, crawl)
        assert o.spotify_web_effectif is (page or crawl)


class TestParsingCycle:
    def test_only_et_skip_exclusifs(self):
        with pytest.raises(SystemExit):
            _parse("cycle", "S", "--only", "disco", "--skip", "enrich")

    def test_etapes(self):
        o = cli.options_cycle(_parse("cycle", "S", "--skip", "streams,certifs", "--manquants"))
        assert o.etapes() == ["disco", "identite", "credits", "enrich"] and o.manquants
        o = cli.options_cycle(_parse("cycle", "S", "--only", "enrich"))
        assert o.etapes() == ["enrich"]

    def test_etape_inconnue(self):
        with pytest.raises(ValueError):
            cli.options_cycle(_parse("cycle", "S", "--only", "bidule")).etapes()

    def test_genius_id_et_sources_certifs(self):
        o = cli.options_cycle(
            _parse("cycle", "S", "--genius-id", "42", "--certifs-sources", "SNEP")
        )
        assert o.genius_id == 42 and o.certifs_sources == ("SNEP",)


class TestCertifsUpdate:
    def test_sources_positionnelles(self):
        a = _parse("certifs", "update", "SNEP", "BPI")
        assert a.sources == ["SNEP", "BPI"]
        assert _parse("certifs", "update").sources == []


@pytest.fixture
def sans_effets(monkeypatch, tmp_path):
    """Ni Runtime réel, ni fermeture, ni observabilité."""
    rt = SimpleNamespace(
        data_manager=SimpleNamespace(engine=None, db_path=tmp_path / "b.db"), data_enricher=None
    )
    monkeypatch.setattr(cli.Runtime, "build", staticmethod(lambda: rt))
    monkeypatch.setattr(cli, "_fermer", lambda runtime: None)
    monkeypatch.setattr(cli, "_installer_ctrl_c", lambda: None)
    monkeypatch.setattr(cli.usage_repository, "attach", lambda engine: None)
    rt.disques = []
    monkeypatch.setattr(cli, "_remettre_les_disques_a_jour", rt.disques.append)
    # L'audit de fin de run lit une vraie base : neutralisé ici, testé à part.
    from src.services import audit

    rt.audits = []

    def faux_audit(dm, art, dossier=None):
        rt.audits.append(art.name)
        return audit.Audit(date="d", perimetre=art.name), rt.hausse, rt.avait_reference

    rt.hausse, rt.avait_reference = {}, False
    monkeypatch.setattr(audit, "apres_run", faux_audit)
    return rt


class TestCodesDeSortie:
    def test_ambigu_liste_les_candidats(self, sans_effets, monkeypatch, capsys):
        def lever(runtime, nom, genius_id=None):
            raise artiste.ArtisteAmbigu(nom, [SimpleNamespace(name="Swing", genius_id=7)])

        monkeypatch.setattr(cli.artiste, "charger_ou_ajouter", lever)
        assert cli.main(["artiste", "add", "Swing"]) == cli.AMBIGU
        assert "--genius-id 7" in capsys.readouterr().out

    def test_cycle_complet_et_partiel(self, sans_effets, monkeypatch):
        art = SimpleNamespace(name="S", id=1, tracks=[])
        monkeypatch.setattr(cli.artiste, "charger", lambda rt, nom: art)

        def faux_run(runtime, nom, options, hooks):
            b = cycle.BilanCycle(artist_name="S")
            b.etapes["disco"] = Bilan()
            return b

        monkeypatch.setattr(cli.cycle, "run", faux_run)
        monkeypatch.setattr(cli.cycle, "resume_etape", lambda *a: "ok")
        assert cli.main(["cycle", "S"]) == cli.COMPLET

        def faux_partiel(runtime, nom, options, hooks):
            b = cycle.BilanCycle(artist_name="S")
            b.interrompu("arrêt demandé")
            return b

        monkeypatch.setattr(cli.cycle, "run", faux_partiel)
        assert cli.main(["cycle", "S"]) == cli.PARTIEL

    def test_etape_seule_sur_artiste_absent_est_une_erreur(self, sans_effets, monkeypatch, capsys):
        monkeypatch.setattr(cli.artiste, "charger", lambda rt, nom: None)
        assert cli.main(["credits", "Inconnu"]) == cli.ERREUR
        assert "artiste add" in capsys.readouterr().out

    def test_exception_est_une_erreur_tracee(self, sans_effets, monkeypatch):
        def boom(*a, **k):
            raise RuntimeError("réseau mort")

        monkeypatch.setattr(cli.artiste, "charger_ou_ajouter", boom)
        assert cli.main(["artiste", "add", "S"]) == cli.ERREUR


class TestAuditDeFin:
    """Chantier B : une étape sur un artiste se termine par son audit, comparé
    au précédent ; un run COMPLET qui fait monter une famille rend 4."""

    def _etape(self, monkeypatch, bilan=None):
        art = SimpleNamespace(name="S", id=1, tracks=[])
        monkeypatch.setattr(cli.artiste, "charger", lambda rt, nom: art)
        monkeypatch.setattr(
            cli.cycle, "executer_etape", lambda *a: bilan if bilan is not None else Bilan()
        )
        monkeypatch.setattr(cli.cycle, "resume_etape", lambda *a: "ok")

    def test_famille_en_hausse_rend_4(self, sans_effets, monkeypatch, capsys):
        self._etape(monkeypatch)
        sans_effets.hausse, sans_effets.avait_reference = {"id_partage": (2, 3)}, True
        assert cli.main(["enrich", "S"]) == cli.EN_HAUSSE
        assert "id_partage : 2 → 3" in capsys.readouterr().out
        assert sans_effets.disques == [sans_effets]  # totaux et numéros, avant l'audit

    def test_premier_audit_ne_change_pas_le_code(self, sans_effets, monkeypatch):
        """Sans référence, les invariants non nuls ne sont pas imputés au run."""
        self._etape(monkeypatch)
        sans_effets.hausse, sans_effets.avait_reference = {"soeurs_divergentes": (0, 4)}, False
        assert cli.main(["enrich", "S"]) == cli.COMPLET

    def test_un_run_partiel_reste_partiel(self, sans_effets, monkeypatch):
        b = Bilan()
        b.interrompu("arrêt demandé")
        self._etape(monkeypatch, b)
        sans_effets.hausse, sans_effets.avait_reference = {"id_partage": (2, 3)}, True
        assert cli.main(["enrich", "S"]) == cli.PARTIEL

    def test_sans_audit(self, sans_effets, monkeypatch):
        self._etape(monkeypatch)
        assert cli.main(["enrich", "S", "--sans-audit"]) == cli.COMPLET
        assert sans_effets.audits == []

    def _revue(self, monkeypatch):
        from src.services import revue, revue_auto

        art = SimpleNamespace(name="S", id=1, tracks=[])
        monkeypatch.setattr(cli.artiste, "charger", lambda rt, nom: art)
        monkeypatch.setattr(
            revue_auto, "corriger", lambda dm, a: SimpleNamespace(appliquees=["x"], echecs=[])
        )
        monkeypatch.setattr(revue, "analyser", lambda dm, a: SimpleNamespace(actifs=[], masques=[]))

    def test_les_commandes_de_lecture_ne_s_auditent_pas(self, sans_effets, monkeypatch):
        self._revue(monkeypatch)
        assert cli.main(["revue", "S"]) == cli.COMPLET
        assert sans_effets.audits == []

    def test_revue_corriger_s_audite(self, sans_effets, monkeypatch, capsys):
        """`revue --corriger` écrit : il se termine par l'audit de l'artiste, et
        une hausse rend 4 (2026-11-20, règle C appliquée sans audit de fin)."""
        self._revue(monkeypatch)
        sans_effets.hausse, sans_effets.avait_reference = {"disque_homonyme": (0, 2)}, True
        assert cli.main(["revue", "S", "--corriger"]) == cli.EN_HAUSSE
        assert sans_effets.audits == ["S"]
        assert "disque_homonyme : 0 → 2" in capsys.readouterr().out

    def test_revue_corriger_sans_audit(self, sans_effets, monkeypatch):
        self._revue(monkeypatch)
        assert cli.main(["revue", "S", "--corriger", "--sans-audit"]) == cli.COMPLET
        assert sans_effets.audits == []


class TestEtapeSeule:
    def test_credits_passe_par_executer_etape_avec_manquants(self, sans_effets, monkeypatch):
        art = SimpleNamespace(name="S", id=1, tracks=[])
        monkeypatch.setattr(cli.artiste, "charger", lambda rt, nom: art)
        vus = {}

        def faux(runtime, artist, etape, options, hooks):
            vus.update(etape=etape, manquants=options.manquants, discogs=options.credits.discogs)
            return Bilan()

        monkeypatch.setattr(cli.cycle, "executer_etape", faux)
        monkeypatch.setattr(cli.cycle, "resume_etape", lambda *a: "ok")
        assert cli.main(["credits", "S", "--manquants", "--no-discogs"]) == cli.COMPLET
        assert vus == {"etape": "credits", "manquants": True, "discogs": False}


class TestCommandeEchecs:
    def test_liste_par_source_les_morceaux_de_l_artiste(self, sans_effets, monkeypatch, capsys):
        art = SimpleNamespace(
            name="S",
            id=1,
            tracks=[SimpleNamespace(id=1, title="Un"), SimpleNamespace(id=2, title="Deux")],
        )
        monkeypatch.setattr(cli.artiste, "charger", lambda rt, nom: art)
        vus = {}

        class _Repo:
            def __init__(self, engine):
                pass

            def echecs_suivis(self, *, track_ids):
                vus["ids"] = set(track_ids)
                return [
                    {
                        "track_id": 2,
                        "source_key": "lrclib",
                        "flow": "enrichment",
                        "issue": "timeout",
                        "n_echecs": 3,
                        "dernier_echec": "2026-09-30T10:00:00",
                        "message": "délai",
                    }
                ]

        monkeypatch.setattr("src.observability.repository.SourceUsageRepository", _Repo)
        assert cli.main(["echecs", "S"]) == cli.COMPLET
        sortie = capsys.readouterr().out
        assert vus["ids"] == {1, 2}
        assert "lrclib — 1 morceau(x)" in sortie and "Deux  [timeout ×3" in sortie
        assert 'credits "S" --echecs' in sortie and "identite" not in sortie

    def test_la_reprise_suit_le_flux_de_l_echec(self):
        """Des échecs d'identité et de streams étaient listés avec `credits` et
        `enrich` pour seule reprise, qui ne les retentent pas (G14, 2026-12-24)."""
        lignes = [{"track_id": 7, "flow": "identite"}, {"track_id": 3, "flow": "identite"}]
        assert cli._commandes_de_reprise("S", lignes) == ['identite "S" --fiches 3,7']
        lignes = [{"track_id": 7, "flow": "streams"}, {"track_id": 3, "flow": "enrichment"}]
        assert cli._commandes_de_reprise("S", lignes) == [
            'credits "S" --echecs',
            'enrich "S" --echecs',
            'streams "S" --fiches 7',
        ]


class TestFichesVides:
    @pytest.mark.parametrize("valeur", ["", " ", ","])
    def test_une_liste_vide_ne_vise_pas_l_artiste_entier(self, valeur):
        with pytest.raises(SystemExit, match="--fiches attend"):
            cli._ids_de_fiches(valeur)

    def test_sans_l_option_et_avec_des_id(self):
        assert cli._ids_de_fiches(None) is None
        assert cli._ids_de_fiches("3, 7,") == {3, 7}


class TestParsingIdentite:
    def test_etape_seule(self):
        o = cli.options_etape_seule(
            _parse("identite", "Isha", "--force", "--deezer-id", "1236609", "--no-musicbrainz"),
            "identite",
        ).identite
        assert o.force and o.deezer_id == 1236609 and not o.musicbrainz and o.par_morceau

    def test_dans_le_cycle_les_drapeaux_sont_partages(self):
        o = cli.options_cycle(
            _parse("cycle", "Isha", "--no-deezer", "--force-identite", "--no-nature-disques")
        )
        assert o.identite.deezer is False
        assert o.identite.force and not o.enrich.force_update
        assert not o.identite.nature_disques

    def test_homonyme_deezer_rend_le_code_3(self, capsys):
        from src.services import identite
        from src.services.deezer_identite import CandidatDeezer
        from src.services.ecarts_deezer import BilanEcarts

        e = BilanEcarts(complete=False)
        e.ambigu = [CandidatDeezer(1, "Isha"), CandidatDeezer(2, "Isha")]
        b = identite.BilanIdentite(catalogue=identite.CatalogueDeezer(ecarts=e))
        assert cli._deezer_ambigu(b) is True and "--deezer-id" in capsys.readouterr().out
        assert cli._deezer_ambigu(identite.BilanIdentite()) is False


def test_l_audit_de_la_base_entiere_se_garde_sans_json():
    """~30 min de calcul étaient perdues sans `--json` (H10, 2026-12-23)."""
    from argparse import Namespace

    choisir = cli._json_de_l_audit
    assert choisir(Namespace(json=None, noms=["SCH"])) is None
    assert choisir(Namespace(json="x.json", noms=[])) == "x.json"
    garde = choisir(Namespace(json=None, noms=[])).replace("\\", "/")
    assert "/diagnostics/audit_" in garde and garde.endswith(".json")
