"""Maintenance des magasins de certifs, hors de toute fenêtre (F15, 2026-12-24)."""

import ast
from pathlib import Path

import pandas as pd
import pytest

from src.services import certifs
from src.services import certifs_maintenance as m
from src.utils import cert_fixes_io, snep_slugs, update_bpi
from src.utils.cert_trous import BRUTS_PAR_SOURCE

ENTETE = (
    "Interprète;Titre;Éditeur / Distributeur;Catégorie;Certification;Date de sortie;Date de constat"
)


@pytest.fixture
def donnees(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "DATA_PATH", str(tmp_path))
    monkeypatch.setattr(cert_fixes_io, "chemin_fixes", lambda s: tmp_path / f"{s}.json")
    for dossier, _ in BRUTS_PAR_SOURCE.values():
        (tmp_path / "certifications" / dossier).mkdir(parents=True)
    return tmp_path


def _ligne_bpi(jour, titre="T"):
    return {
        "artist": "A",
        "title": titre,
        "category": "Album",
        "certification_level": "Gold",
        "certification_date": jour,
        "format_id": "1",
        "artist_id": "2",
        "title_id": titre,
    }


@pytest.fixture
def bpi(donnees, monkeypatch):
    dossier = donnees / "certifications" / "bpi"
    monkeypatch.setattr(update_bpi, "CERTIF_CSV", dossier / "certif_bpi.csv")
    monkeypatch.setattr(update_bpi, "BPI_RAW", dossier / "bpi_raw.csv")
    monkeypatch.setattr(update_bpi, "BPI_META", dossier / "metadata.json")
    update_bpi._merge_certif_csv([_ligne_bpi("2020-01-05"), _ligne_bpi("2020-03-05", "U")])
    return dossier


class TestValider:
    @pytest.mark.parametrize("source", list(BRUTS_PAR_SOURCE))
    def test_un_brut_absent_se_dit(self, donnees, source):
        with pytest.raises(FileNotFoundError, match=source):
            m.valider(source)

    def test_rapport_et_bilan(self, bpi):
        constat = m.valider("BPI")
        assert "BPI" in constat.resume and constat.texte
        assert f"{len(constat.trous)} mois" in constat.resume


class TestNettoyer:
    def test_a_blanc_par_defaut(self, bpi):
        (bpi / "certif_bpi.csv").unlink()
        constat = m.nettoyer("BPI")
        assert constat.ok and not constat.deja_propre
        assert not (bpi / "certif_bpi.csv").exists()

    def test_applique_puis_deja_propre(self, bpi):
        (bpi / "certif_bpi.csv").unlink()
        assert "2 → 2" in m.nettoyer("BPI", appliquer=True).resume
        assert m.nettoyer("BPI").deja_propre

    def test_un_brut_vide_est_un_echec(self, bpi):
        for nom in ("bpi_raw.csv", "certif_bpi.csv"):
            (bpi / nom).unlink()
        constat = m.nettoyer("BPI", appliquer=True)
        assert not constat.ok and "❌" in constat.resume

    def test_les_quatre_ont_leur_nettoyeur(self, donnees):
        (donnees / "certifications" / "snep" / "certif-.csv").write_text(ENTETE, encoding="utf-8")
        for source in BRUTS_PAR_SOURCE:
            if source == "BRMA":  # construit son updater sur le vrai dossier
                continue
            geste, formater = m._nettoyeur(source)
            assert callable(geste) and callable(formater), source


class TestRattrapage:
    def test_un_brut_absent_n_est_pas_zero_trou(self, donnees):
        assert m.trous("RIAA") == {"erreur": "fichier brut introuvable"}

    def test_le_plan_montre_ce_qu_il_lancera(self):
        plan = m.plan_de_rattrapage("BPI", ["2020-02", "2020-04"])
        assert len(plan.commandes) == 2
        assert Path(plan.commandes[0][1]) == certifs.SCRIPTS / "update_bpi.py"
        assert "update_bpi.py --from 01-02-2020 --to 01-03-2020" in plan.apercu
        assert m.plan_de_rattrapage("BPI", []).commandes == []

    def test_les_echecs_sont_comptes(self):
        """Douze rattrapages en échec s'affichaient « ✅ 12 période(s) »."""
        codes = iter([0, 1, 1])
        bilan = m.rattraper(
            "BPI", [["py", "s"]] * 3, lancer=lambda *a, **k: (next(codes), "dernière")
        )
        assert not bilan.complete and "2 période(s) sur 3" in bilan.motif
        assert len(bilan.lignes) == 3

    def test_l_arret_ne_lance_pas_la_suite(self):
        lances = []
        bilan = m.rattraper(
            "BPI",
            [["py", "s"]] * 3,
            should_stop=lambda: bool(lances),
            lancer=lambda *a, **k: lances.append(a) or (0, "ok"),
        )
        assert len(lances) == 1 and not bilan.complete


class TestLibelles:
    def test_candidats_sans_reseau(self, donnees, monkeypatch):
        brut = donnees / "certifications" / "snep" / "certif-.csv"
        brut.write_text(
            f"{ENTETE}\nDES?REE;LIFE;X;Singles;Or;01/01/2000;01/01/2001\n"
            "A;SAIN;X;Singles;Or;01/01/2000;01/01/2001\n",
            encoding="utf-8",
        )

        def coupe(progres=None):
            raise OSError("pas de réseau")

        monkeypatch.setattr(snep_slugs, "rafraichir", coupe)
        monkeypatch.setattr(snep_slugs, "charger", lambda: None)
        [libelle] = m.libelles_a_corriger()
        assert (libelle.suspect, libelle.artiste, libelle.suggestion) == (True, "DES?REE", None)

    def test_enregistrer(self, donnees):
        assert m.enregistrer_libelles(
            [
                m.Decision("DES?REE", "LIFE", "DES'REE", " LIFE "),
                m.Decision("A", "QUOI ?", "A", "QUOI ?", correct=True),
                m.Decision("B", "INCHANGÉ", "", ""),
            ]
        ) == (1, 1)
        assert len(cert_fixes_io.charger_fixes("snep")) == 1
        assert len(cert_fixes_io.charger_acceptes("snep")) == 1


def test_l_audit_separe_le_coupe_de_l_absent(monkeypatch):
    def orpheline(titre, ratio, nom=None):
        return {
            "title": titre,
            "certification": "Or",
            "category": "Singles",
            "certification_date": "2020-01-01T00",
            "closest": "x",
            "ratio": ratio,
            "nom": nom,
        }

    class Matcher:
        def audit_artist_certifications(self, nom, morceaux, albums, autres_noms):
            assert autres_noms == ["G"]
            return {
                "artist": nom,
                "total": 3,
                "orphans": [orpheline("COUP", 0.8, "G"), orpheline("AILLEURS", 0.2)],
            }

    monkeypatch.setattr("src.utils.cert_matcher.get_cert_matcher", Matcher)
    constat = m.auditer_artiste("A", ["t"], [], autres_noms=["G"], ecartes=["C"])
    texte = constat.texte
    assert texte.index("tronquées") < texte.index("COUP") < texte.index("Absentes")
    assert "sous « G »" in texte and "Collectifs non audités    : C" in texte
    assert not constat.ok and "2 certif(s) orpheline(s) sur 3" in constat.resume


def test_la_fenetre_ne_porte_plus_de_logique_metier():
    """Le crible de F15 : ni pandas, ni sous-processus, ni corpus dans la GUI."""
    for fenetre in ("src/gui/certification_update_gui.py", "src/gui_qt/certifs.py"):
        arbre = ast.parse(Path(fenetre).read_text(encoding="utf-8"))
        importes = {
            n.module if isinstance(n, ast.ImportFrom) else a.name
            for n in ast.walk(arbre)
            if isinstance(n, ast.Import | ast.ImportFrom)
            for a in n.names
        }
        interdits = {"pandas", "subprocess", "src.utils.cert_matcher", "src.utils.cert_rescrape"}
        assert not importes & interdits, fenetre
        assert not {i for i in importes if i and i.endswith(("_validator", "_cleaner"))}, fenetre


def test_les_trous_affiches_viennent_du_brut(bpi):
    assert m.trous("BPI")["total"] == len(pd.read_csv(bpi / "bpi_raw.csv"))
