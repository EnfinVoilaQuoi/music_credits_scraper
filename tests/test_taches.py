"""Le gestionnaire de tâches, P0 : modèle, ressources, ordonnanceur, stockage,
historique des `lot.log` (plan `gestionnaire_taches_2026-12-18.md` du studio)."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from src.taches import ressources as R
from src.taches.historique_lots import importer_lots, issue_du_statut, lire_lot_log
from src.taches.modele import Etat, Execution, Origine, Tache, issue_du_code
from src.taches.ordonnanceur import choisir
from src.taches.stockage import Stockage, TacheInconnue

T0 = datetime(2026, 12, 18, 3, 0, 0)


def _t(id_, *args, etat=Etat.EN_ATTENTE, rang=None, **kw) -> Tache:
    return Tache(
        id=id_,
        args=tuple(args) or ("credits", "X"),
        titre=f"t{id_}",
        etat=etat,
        rang=float(rang if rang is not None else id_),
        ressources=kw.pop("ressources", R.ressources_de(args or ("credits", "X"))),
        **kw,
    )


class TestModele:
    @pytest.mark.parametrize(
        "code,issue",
        [(0, Etat.OK), (2, Etat.PARTIEL), (3, Etat.AMBIGU), (4, Etat.EN_HAUSSE)]
        + [(c, Etat.ERREUR) for c in (1, 143, 3221225794, -1)],
    )
    def test_issue_du_code_de_la_cli(self, code, issue):
        assert issue_du_code(code) is issue

    def test_duree_et_commande(self):
        ex = Execution(("credits", "X"), T0, Etat.OK, fin=T0 + timedelta(minutes=3))
        assert ex.duree_s == 180 and ex.commande == "credits"
        assert Execution(("cycle",), T0, Etat.INTERROMPUE).duree_s is None


class TestRessources:
    def test_toute_etape_sur_un_artiste_ecrit(self):
        for etape in ("disco", "identite", "credits", "enrich", "streams", "cycle"):
            assert R.ECRITURE in R.ressources_de((etape, "Josman"))

    def test_lectures_seules(self):
        for args in (("kworb", "X"), ("echecs", "X"), ("revue", "X"), ("deezer", "X")):
            assert R.ECRITURE not in R.ressources_de(args)

    def test_ecritures_par_option(self):
        assert R.ECRITURE in R.ressources_de(("revue", "X", "--corriger"))
        assert R.ECRITURE in R.ressources_de(("deezer", "X", "--creer"))

    def test_commande_inconnue_ecrit_par_prudence(self):
        assert R.ECRITURE in R.ressources_de(("nouvelle", "X"))

    def test_cycle_restreint_par_only_et_skip(self):
        assert R.etapes_du_cycle(("cycle", "X", "--only", "disco", "identite")) == (
            "disco",
            "identite",
        )
        assert R.etapes_du_cycle(("cycle", "X", "--only", "disco,credits")) == (
            "disco",
            "credits",
        )
        assert "credits" not in R.etapes_du_cycle(("cycle", "X", "--skip", "credits"))
        tenues = R.ressources_de(("cycle", "X", "--only", "streams"))
        assert R.CHROME_CDP not in tenues and R.SPOTIFY in tenues

    def test_maj_des_certifs_par_source(self):
        snep = R.ressources_de(("certifs", "update", "SNEP"))
        assert R.certifs("SNEP") in snep and R.certifs("RIAA") not in snep
        assert R.CHROME_CDP not in snep
        assert R.CHROME_CDP in R.ressources_de(("certifs", "update", "brma"))
        toutes = R.ressources_de(("certifs", "update"))
        assert all(R.certifs(s) in toutes for s in R.SOURCES_CERTIFS)
        assert R.CHROME_CDP in R.ressources_de(("certifs", "update", "RIAA"))  # son repli

    def test_la_maintenance_d_un_corpus_ne_tient_que_lui(self):
        """Un seul à la fois écrit un corpus ; nettoyer ne télécharge rien."""
        assert R.ressources_de(("certifs", "nettoyer", "RIAA")) == {R.certifs("RIAA")}
        combler = R.ressources_de(("certifs", "combler", "RIAA"))
        assert combler == {R.certifs("RIAA"), R.CHROME_CDP}
        assert combler & R.ressources_de(("certifs", "update", "RIAA"))

    def test_une_maj_des_certifs_ne_fait_que_telecharger(self):
        """La pose part en tâches `certifs apply` : la MàJ tourne pendant un run."""
        for args in (("certifs", "update"), ("certifs", "noms", "Alpha Wann", "1995")):
            assert R.ECRITURE not in R.ressources_de(args)
        snep = R.ressources_de(("certifs", "update", "SNEP"))
        assert not snep & R.ressources_de(("credits", "X"))
        assert snep & R.ressources_de(("certifs", "search", "X"))  # même corpus
        assert R.ECRITURE in R.ressources_de(("certifs", "apply", "X"))

    def test_credits_et_brma_se_disputent_le_chrome(self):
        assert R.CHROME_CDP in R.ressources_de(("credits", "X"))
        assert R.CHROME_CDP in R.ressources_de(("certifs", "search", "X"))


class TestOrdonnanceur:
    def test_un_seul_ecrivain_a_la_fois_dans_l_ordre(self):
        choix = choisir([_t(2), _t(1), _t(3)], T0)
        assert [t.id for t in choix.lancer] == [1]

    def test_rien_ne_part_pendant_un_ecrivain(self):
        assert not choisir([_t(1, etat=Etat.EN_COURS), _t(2)], T0).lancer

    def test_la_priorite_passe_avant_le_rang(self):
        choix = choisir([_t(1), _t(2, priorite=5)], T0)
        assert [t.id for t in choix.lancer] == [2]

    def test_une_tache_qui_ne_gene_personne_double(self):
        lecture = _t(3, ressources=frozenset({"x"}))
        choix = choisir([_t(1, etat=Etat.EN_COURS), _t(2), lecture], T0)
        assert [t.id for t in choix.lancer] == [3]

    def test_la_reservation_garde_l_ordre_des_rivales(self):
        # 2 attend l'écriture ; 3 ne la prend pas, mais veut ce que 2 réserve.
        deux = _t(2, ressources=frozenset({R.ECRITURE, "genius"}))
        trois = _t(3, ressources=frozenset({"genius"}))
        choix = choisir(
            [_t(1, etat=Etat.EN_COURS, ressources=frozenset({R.ECRITURE})), deux, trois], T0
        )
        assert not choix.lancer

    def test_planifiee_attend_son_heure_sans_reserver(self):
        plus_tard = _t(1, pas_avant=T0 + timedelta(hours=1))
        choix = choisir([plus_tard, _t(2)], T0)
        assert [t.id for t in choix.lancer] == [2]
        assert choisir([plus_tard], T0 + timedelta(hours=2)).lancer == (plus_tard,)

    def test_dependance_attendue_puis_liberee(self):
        disco, identite = _t(1, etat=Etat.EN_COURS), _t(2, depend_de=(1,))
        assert not choisir([disco, identite], T0).lancer
        for issue in (Etat.OK, Etat.PARTIEL, Etat.EN_HAUSSE):
            fini = _t(1, etat=issue)
            assert choisir([fini, identite], T0).lancer == (identite,)

    def test_dependance_echouee_bloque(self):
        identite = _t(2, depend_de=(1,))
        for issue in (Etat.ERREUR, Etat.ANNULEE, Etat.FIGEE, Etat.AMBIGU):
            choix = choisir([_t(1, etat=issue), identite], T0)
            assert not choix.lancer
            assert choix.bloquees[0][0] is identite
        assert choisir([identite], T0).bloquees[0][1].startswith("bloquée")

    def test_une_dependance_en_attente_ne_reserve_pas(self):
        # 3 attend 9 (pas encore partie) : 4, après elle, peut partir.
        neuf = _t(9, rang=10)
        trois = _t(3, depend_de=(9,))
        quatre = _t(4)
        choix = choisir([trois, quatre, neuf], T0)
        assert [t.id for t in choix.lancer] == [4]


class TestStockage:
    @pytest.fixture
    def stockage(self, tmp_path):
        horloge = iter(T0 + timedelta(seconds=i) for i in range(10_000))
        return Stockage(tmp_path / "taches.db", horloge=lambda: next(horloge))

    def test_aller_retour(self, stockage):
        t = stockage.ajouter(
            Tache(
                args=("credits", "Lucci’ (FRA)", "--fiches", "1,2"),
                titre="Crédits",
                origine=Origine.REGLE,
                pas_avant=T0 + timedelta(days=1),
                depend_de=(7,),
                ressources=frozenset({"b", "a"}),
                groupe="lot-1",
                priorite=2,
            )
        )
        assert t.id is not None and t.rang == 1.0
        assert t.args[1] == "Lucci’ (FRA)" and t.depend_de == (7,)
        assert t.ressources == {"a", "b"} and t.origine is Origine.REGLE
        assert t.pas_avant == T0 + timedelta(days=1) and t.cree_le is not None

    def test_fin_de_file_et_deplacement(self, stockage):
        a, b, c = (stockage.ajouter(Tache(args=(n,), titre=n)) for n in "abc")
        assert [t.rang for t in (a, b, c)] == [1.0, 2.0, 3.0]
        stockage.deplacer(c.id, avant=b.id)  # a, c, b
        stockage.deplacer(a.id, avant=None)  # c, b, a
        ordre = sorted(stockage.lister(), key=lambda t: t.rang)
        assert [t.titre for t in ordre] == ["c", "b", "a"]
        stockage.deplacer(a.id, avant=c.id)  # a, c, b
        assert [t.titre for t in sorted(stockage.lister(), key=lambda t: t.rang)] == list("acb")

    def test_etats(self, stockage):
        t = stockage.ajouter(Tache(args=("x",), titre="x"))
        stockage.changer_etat(t.id, Etat.EN_COURS, commit="abc")
        assert stockage.tache(t.id).commit == "abc"
        assert [x.id for x in stockage.lister([Etat.EN_COURS])] == [t.id]
        assert stockage.lister([Etat.EN_ATTENTE]) == []
        with pytest.raises(TacheInconnue):
            stockage.changer_etat(999, Etat.OK)

    def test_reouverture_garde_le_schema(self, stockage, tmp_path):
        stockage.ajouter(Tache(args=("x",), titre="x"))
        assert len(Stockage(tmp_path / "taches.db").lister()) == 1

    def test_execution_notee_une_fois(self, stockage):
        ex = Execution(("streams", "X"), T0, Etat.OK, fin=T0 + timedelta(minutes=1), groupe="g")
        assert stockage.noter_execution(ex) is True
        assert stockage.noter_execution(ex) is False
        (lue,) = stockage.executions("streams")
        assert lue.duree_s == 60 and lue.issue is Etat.OK and lue.groupe == "g"
        assert stockage.executions("credits") == []


LOT = """\ufeff=== 2026-12-18 04:41:47 CODE : figé au commit 1ee0e7393e (C:\\x)
=== 2026-12-18 04:41:47 DÉBUT : streams Future --fiches 1,2
=== 2026-12-18 04:48:45 FIN (code 4, 7 min) : streams Future --fiches 1,2
🔇 Source muette : spotify
=== 2026-12-18 04:48:45 DÉBUT : credits Lucci’ (FRA)
=== 2026-12-18 05:49:48 FIN (ok, 61 min) : credits Lucci’ (FRA)
=== 2026-12-18 05:49:48 DÉBUT : cycle Kaaris
=== 2026-12-18 07:49:48 FIN (délai, 120 min) : cycle Kaaris
=== 2026-12-18 07:49:48 DÉBUT : disco Booba
=== 2026-12-18 08:00:00 LOT TERMINÉ (code 1)
"""


class TestHistoriqueDesLots:
    @pytest.mark.parametrize(
        "statut,attendu",
        [
            ("ok", (Etat.OK, 0)),
            ("code 4", (Etat.EN_HAUSSE, 4)),
            ("code 3221225794", (Etat.ERREUR, 3221225794)),
            ("figé", (Etat.FIGEE, None)),
            ("délai", (Etat.DELAI, None)),
            ("bizarre", (Etat.ERREUR, None)),
        ],
    )
    def test_statuts_de_lot_runs(self, statut, attendu):
        assert issue_du_statut(statut) == attendu

    def test_lecture(self):
        exs = lire_lot_log(LOT, groupe="20261218_044146")
        assert [e.commande for e in exs] == ["streams", "credits", "cycle", "disco"]
        streams, credits, cycle, disco = exs
        assert streams.issue is Etat.EN_HAUSSE and streams.duree_s == 418
        assert streams.commit == "1ee0e7393e" and streams.groupe == "20261218_044146"
        assert credits.args == ("credits", "Lucci’", "(FRA)") and credits.issue is Etat.OK
        assert cycle.issue is Etat.DELAI
        assert disco.issue is Etat.INTERROMPUE and disco.fin is None

    def test_bom_dans_les_arguments_retire(self):
        texte = (
            "=== 2026-11-01 01:00:00 DÉBUT : ﻿cycle Kaaris\n"
            "=== 2026-11-01 02:00:00 FIN (ok, 60 min) : ﻿cycle Kaaris\n"
        )
        (ex,) = lire_lot_log(texte)
        assert ex.args == ("cycle", "Kaaris") and ex.commande == "cycle"

    def test_fin_orpheline_ignoree(self):
        texte = "=== 2026-12-18 04:48:45 FIN (ok, 7 min) : streams Future\n"
        assert lire_lot_log(texte) == []

    def test_import_idempotent(self, tmp_path):
        lot = tmp_path / "lots" / "20261218_044146"
        lot.mkdir(parents=True)
        (lot / "lot.log").write_text(LOT, encoding="utf-8")
        stockage = Stockage(tmp_path / "taches.db")
        assert importer_lots(tmp_path / "lots", stockage) == (4, 4)
        assert importer_lots(tmp_path / "lots", stockage) == (4, 0)
        assert len(stockage.executions()) == 4
