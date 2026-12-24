"""Le magasin commun aux sources de certifs (`cert_depot`, 2026-12-24).

BPI, RIAA et BRMA en portaient chacun leur copie ; F1, F2, F3, F7 et F12 de la
revue du 2026-12-22 étaient des divergences entre elles.
"""

import json
from datetime import date

import pandas as pd
import pytest

from src.utils import cert_depot
from src.utils.cert_depot import Depot, aligner_en_texte, texte

COLONNES = ["artist", "title", "niveau", "unites", "scraped_at"]


@pytest.fixture
def appels(monkeypatch):
    vus = []
    monkeypatch.setattr("src.utils.cert_matcher.reset_cert_matcher", lambda: vus.append("reset"))
    return vus


@pytest.fixture
def depot(tmp_path, appels):
    def deriver(df, rapport):
        if rapport is not None:
            rapport["vus"] = len(df)
        appels.append("derive")
        return df[df["title"] != ""].sort_values("title", ignore_index=True)

    return Depot(
        nom="TEST",
        brut=tmp_path / "brut.csv",
        clean=tmp_path / "clean.csv",
        meta=tmp_path / "metadata.json",
        aligner=lambda df: aligner_en_texte(df, COLONNES),
        deriver=deriver,
        identite=[c for c in COLONNES if c != "scraped_at"],
    )


def _ligne(titre, **autres):
    return {"artist": "A", "title": titre, "niveau": "Or", "unites": 400000, **autres}


def _meta(depot):
    return json.loads(depot.meta.read_text(encoding="utf-8"))


def _sauvegardes(depot):
    return sorted(p.name for p in (depot.brut.parent / "backups").glob("*"))


@pytest.mark.parametrize(
    ("valeur", "attendu"),
    [(None, ""), (float("nan"), ""), (400000.0, "400000"), ("400000.0", "400000"), (" x ", "x")],
)
def test_texte(valeur, attendu):
    assert texte(valeur) == attendu


class TestFusion:
    def test_accumule_et_derive(self, depot, appels):
        assert depot.fusionner([_ligne("T"), _ligne("")]) == (1, 2)
        assert depot.fusionner([_ligne("U")]) == (2, 1)
        assert len(depot.lire_brut()) == 3 and depot.compter() == 2
        assert appels.count("reset") == 2, "un clean réécrit prévient le matcher"

    def test_la_date_de_collecte_ne_double_pas_le_brut(self, depot):
        depot.fusionner([_ligne("T", scraped_at="hier"), _ligne("", scraped_at="hier")])
        assert depot.fusionner([_ligne("T", scraped_at="ce jour")])[1] == 0
        # Sans titre : vide à l'écriture, il se relisait NaN et le brut BRMA
        # reprenait la même compilation à chaque lecture.
        assert depot.fusionner([_ligne("", scraped_at="ce jour")])[1] == 0
        assert len(depot.lire_brut()) == 2

    def test_aucune_ligne_n_ecrit_rien(self, depot):
        assert depot.fusionner([]) == (0, 0)
        assert not depot.brut.exists() and not depot.meta.exists()

    def test_artiste_sans_neuf_n_ecrit_que_la_fraicheur(self, depot, appels):
        depot.fusionner([_ligne("T")], partial="en cours")
        appels.clear()
        assert depot.fusionner([_ligne("T")], source="ARTIST") == (1, 0)
        assert appels == [] and _sauvegardes(depot) == []
        meta = _meta(depot)
        assert set(meta["updates"]) == {"GLOBAL", "ARTIST"}
        assert meta["partial"] == {"GLOBAL": "en cours"}, "le motif global reste"

    def test_une_seule_sauvegarde_par_run(self, depot):
        depot.fusionner([_ligne("T")])
        depot.fusionner([_ligne("U")], backup=False)
        assert _sauvegardes(depot) == []
        depot.fusionner([_ligne("V")])
        assert len(_sauvegardes(depot)) == 2  # le brut et le clean

    def test_les_champs_propres_a_la_source(self, depot):
        depot.fusionner([_ligne("T")], extra=lambda clean: {"titres": len(clean)})
        assert _meta(depot)["titres"] == 1 and _meta(depot)["count"] == 1

    def test_amorce_du_brut_depuis_le_clean(self, depot):
        pd.DataFrame([_ligne("NULL")]).to_csv(depot.clean, index=False, encoding="utf-8-sig")
        assert depot.lire_brut()["title"].tolist() == ["NULL"]


class TestCloture:
    """F1, F2 et F3 : une lecture incomplète horodatée comme un succès."""

    JOURS = (date(2026, 1, 1), date(2026, 1, 31))

    def test_une_lecture_incomplete_ne_bouge_pas_le_repere(self, depot):
        depot.fusionner([_ligne("T")])
        assert not depot.clore_lecture("GLOBAL", "2 non lues", periode=self.JOURS, amorce=True)
        meta = _meta(depot)
        assert meta["partial"] == {"GLOBAL": "2 non lues"} and "couvert_jusqu_au" not in meta

    def test_une_lecture_entiere_efface_le_motif_et_avance(self, depot):
        depot.fusionner([_ligne("T")], partial="en cours")
        assert depot.clore_lecture("GLOBAL", periode=self.JOURS, amorce=True)
        meta = _meta(depot)
        assert "partial" not in meta and meta["couvert_jusqu_au"] == "2026-01-31"


class TestLigneDeCommande:
    def test_un_rapport_en_erreur_sort_en_1(self, capsys):
        assert (
            cert_depot.code_nettoyage(
                lambda apply: {"error": "vide"}, str, a_blanc=True, dire=print
            )
            == 1
        )
        assert (
            cert_depot.code_nettoyage(lambda apply: {"rows_in": 1}, str, a_blanc=False, dire=print)
            == 0
        )

    def test_from_sans_to_est_mal_formee(self, capsys):
        assert cert_depot.code_periode(lambda *_: True, "01-01-2026", None, dire=print) == 2
        assert (
            cert_depot.code_periode(lambda *_: False, "01-01-2026", "02-01-2026", dire=print) == 1
        )


class TestNettoyage:
    def test_a_blanc_n_ecrit_rien(self, depot):
        depot.fusionner([_ligne("T")])
        avant = {p.name: p.read_bytes() for p in depot.brut.parent.glob("*.*")}
        rapport = depot.nettoyer(apply=False, compteurs={"vus": 0, "autre": 0})
        assert (rapport["applied"], rapport["deja_propre"], rapport["vus"]) == (False, True, 1)
        assert rapport["autre"] == 0
        assert {p.name: p.read_bytes() for p in depot.brut.parent.glob("*.*")} == avant

    def test_purge_le_brut_et_previent_le_matcher(self, depot, appels):
        depot.fusionner([_ligne("T")])
        double = pd.concat([cert_depot.lire_csv(depot.brut)] * 2)
        double.to_csv(depot.brut, index=False, encoding="utf-8-sig")
        appels.clear()
        rapport = depot.nettoyer()
        assert rapport["applied"] and rapport["brut_purge"] == 1 and not rapport["deja_propre"]
        assert len(cert_depot.lire_csv(depot.brut)) == 1
        assert "reset" in appels and _meta(depot)["last_source"] == "CLEAN"
        assert rapport["backup"]

    def test_un_brut_vide_est_une_erreur(self, depot):
        """BPI rendait un rapport sans erreur, et sa CLI un code 0."""
        assert "vide" in depot.nettoyer()["error"]
        assert not depot.clean.exists()
