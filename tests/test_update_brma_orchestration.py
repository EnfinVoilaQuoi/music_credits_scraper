"""BRMA — ce qui entoure le parseur : relances, dédup du brut, écriture
atomique, rattrapage des pages manquantes, runs manuel/programmé.

Aucun navigateur : `fetch_page` est remplacé, `time.sleep` neutralisé, et
l'updater vit dans `tmp_path` (il écrit des logs au setup).
"""

import pandas as pd
import pytest
from bs4 import BeautifulSoup

from src.utils import update_brma as ub
from src.utils.update_brma import UltratopUpdater


@pytest.fixture(autouse=True)
def _sans_attente(monkeypatch):
    monkeypatch.setattr(ub.time, "sleep", lambda *_: None)
    monkeypatch.setattr(ub.random, "uniform", lambda a, b: 0)


@pytest.fixture
def updater(tmp_path):
    return UltratopUpdater(
        database_path=str(tmp_path / "certif_brma.csv"), output_dir=str(tmp_path)
    )


def _soup(html="<div></div>"):
    return BeautifulSoup(html, "html.parser")


class TestLoggerPrint:
    def test_stdout_ferme_ne_casse_pas_le_run(self, updater, monkeypatch, caplog):
        def casse(*a, **k):
            raise ValueError("I/O operation on closed file")

        monkeypatch.setattr("builtins.print", casse)
        with caplog.at_level("INFO"):
            updater.logger_print("message")
        assert any(r.message == "message" for r in caplog.records)


class TestFetchPageWithRetry:
    def test_relance_jusqu_au_succes(self, updater, monkeypatch):
        reponses = [None, None, _soup()]
        attentes = []
        monkeypatch.setattr(updater, "fetch_page", lambda y, c: reponses.pop(0))
        monkeypatch.setattr(ub.time, "sleep", attentes.append)
        assert updater.fetch_page_with_retry(2024, "albums") is not None
        assert attentes == [10, 20]  # 10 s, 20 s — jamais avant la 1ʳᵉ tentative

    def test_epuisement_rend_none(self, updater, monkeypatch, caplog):
        appels = []
        monkeypatch.setattr(updater, "fetch_page", lambda y, c: appels.append(1))
        with caplog.at_level("ERROR"):
            assert updater.fetch_page_with_retry(2024, "albums", max_retries=2) is None
        assert len(appels) == 2 and any("Échec après 2" in r.message for r in caplog.records)


class TestExtractionResiliente:
    def test_une_ligne_qui_leve_est_comptee_sans_arreter_les_autres(self, updater, monkeypatch):
        """Le parseur de dates lève sur la 1ʳᵉ ligne : elle compte en erreur,
        la 2ᵉ est lue quand même (boucle batch résiliente)."""
        ligne = (
            '<div style="display:table-row">'
            '<div class="chart_title"><a href="/fr/song/x">{a}<br>T</a></div>'
            '<div class="company">01/01/2021: Or</div></div>'
        )
        vrai = updater.parse_certification_date
        n = {"v": 0}

        def parse(text):
            n["v"] += 1
            if n["v"] == 1:
                raise ValueError("format inattendu")
            return vrai(text)

        monkeypatch.setattr(updater, "parse_certification_date", parse)
        bilan = {}
        certs = updater.extract_certifications(
            _soup(ligne.format(a="A") + ligne.format(a="B")), 2021, "singles", bilan
        )
        assert [c["artist"] for c in certs] == ["B"] and bilan["erreurs"] == 1


class TestDedupDatabase:
    def test_brut_vide_rend_une_erreur(self, updater):
        report = updater.dedup_database(apply=False)
        assert "error" in report and not report.get("applied")

    def test_regenere_le_clean_depuis_le_brut(self, updater, tmp_path):
        raw = pd.DataFrame(
            [
                {
                    "artist": "A",
                    "title": "T",
                    "category": "singles",
                    "certification_level": "Or",
                    "certification_date": "2021-01-01",
                    "year_page": 2021,
                    "detail_url": "",
                },
                {
                    "artist": "A",
                    "title": "T",
                    "category": "singles",
                    "certification_level": "Or",
                    "certification_date": "2021-01-01",
                    "year_page": 2021,
                    "detail_url": "",
                },
            ]
        )
        raw.to_csv(updater.raw_path, index=False, encoding="utf-8-sig")
        apercu = updater.dedup_database(apply=False)
        assert apercu["rows_in"] == 2 and apercu["rows_out"] == 1
        assert not updater.database_path.exists()  # dry-run : rien d'écrit
        report = updater.dedup_database(apply=True)
        assert report["applied"] and updater.database_path.exists()
        assert report["levels"] == {"Or": 1}
        assert len(pd.read_csv(updater.database_path)) == 1

    def test_fantome_d_encodage_purge_quand_la_version_saine_existe(self, updater):
        """Un œ mal décodé (octet cp1252 0x9C lu en latin-1 → U+009C) doublait
        20 certifications du clean ; le crible du 2026-09-06 ne cherchait que
        le « ? ». La ligne cassée part, la saine reste — et une cassée SANS
        version saine reste, seule trace de la certification."""

        def ligne(artist, title):
            return {
                "artist": artist,
                "title": title,
                "category": "singles",
                "certification_level": "Or",
                "certification_date": "2021-01-01",
                "year_page": 2021,
                "detail_url": "",
            }

        casse, sain = "C" + chr(0x9C) + "ur de Pirate", "Cœur de Pirate"
        raw = pd.DataFrame(
            [
                ligne(casse, "Comme des enfants"),
                ligne(sain, "Comme des enfants"),
                ligne(casse, "Seule trace"),
            ]
        )
        raw.to_csv(updater.raw_path, index=False, encoding="utf-8-sig")
        report = updater.dedup_database(apply=True)
        # Depuis le 2026-10-13 le libellé est RÉPARÉ au clean (`reparer_encodage`) :
        # la ligne cassée devient le doublon de la saine, et la cassée seule
        # garde sa certification sous le bon nom.
        assert report["duplicates_removed"] == 1
        clean = pd.read_csv(updater.database_path, encoding="utf-8-sig")
        assert sorted(clean["artist"]) == [sain, sain]


class TestEcritureAtomique:
    def test_echec_d_ecriture_nettoie_le_temporaire_et_releve(self, updater, monkeypatch):
        def casse(self, path, *a, **k):
            open(path, "w").close()  # le tmp existe au moment de l'échec
            raise OSError("disque plein")

        monkeypatch.setattr(pd.DataFrame, "to_csv", casse)
        with pytest.raises(OSError):
            updater._write_raw(pd.DataFrame([{"a": 1}]))
        assert not updater.raw_path.with_suffix(".rawtmp").exists()
        with pytest.raises(OSError):
            updater._write_clean(pd.DataFrame([{"a": 1}]))
        assert not updater.database_path.with_suffix(".tmp").exists()


class TestAnneesRecentes:
    """F10 de la revue du 2026-12-22 : les pages récentes étaient lues deux fois."""

    def _lecteur(self, updater, monkeypatch, pannes):
        """`fetch_page` : None pour une page en panne tant que son compte n'est pas épuisé."""
        vus = []

        def fetch(year, category):
            vus.append((year, category))
            if pannes.get((year, category), 0) > 0:
                pannes[(year, category)] -= 1
                return None
            return object()

        def extraire(soup, year, category, bilan):
            return [{"artist": f"{year}/{category}"}]

        monkeypatch.setattr(updater, "fetch_page", fetch)
        monkeypatch.setattr(updater, "extract_certifications", extraire)
        monkeypatch.setattr(ub, "verdict_page", lambda bilan, annee_revolue: ("ok", ""))
        monkeypatch.setattr(ub.time, "sleep", lambda s: None)
        return vus

    def test_chaque_page_une_seule_fois(self, updater, monkeypatch):
        vus = self._lecteur(updater, monkeypatch, {})
        assert len(updater.update_recent_years(2)) == 6
        assert len(vus) == 6 == len(set(vus))
        assert updater._motif_partiel() == ""

    def test_seule_la_page_en_echec_est_reprise_et_le_bilan_est_complet(self, updater, monkeypatch):
        an = ub.datetime.now().year
        vus = self._lecteur(updater, monkeypatch, {(an, "albums"): 2})
        assert len(updater.update_recent_years(1)) == 4
        assert vus.count((an, "albums")) == 3 and len(vus) == 6
        assert updater.bilan_run["demandees"] == 4 == updater.bilan_run["lues"]
        assert updater._motif_partiel() == ""

    def test_une_page_qui_leve_ne_coute_pas_les_autres(self, updater, monkeypatch):
        an = ub.datetime.now().year
        self._lecteur(updater, monkeypatch, {})

        def extraire(soup, year, category, bilan):
            if category == "albums":
                raise ValueError("html inattendu")
            return [{"artist": "A"}]

        monkeypatch.setattr(updater, "extract_certifications", extraire)
        assert len(updater.update_recent_years(0)) == 1
        assert updater.bilan_run["demandees"] == 2 and updater.bilan_run["echouees"] == 1
        assert "1/2" in updater._motif_partiel() and an


class TestRuns:
    def test_run_manuel_enchaine_et_rend_le_verdict(self, updater, monkeypatch):
        journal = []
        monkeypatch.setattr(
            updater, "update_recent_years", lambda n: journal.append(("recent", n)) or []
        )
        monkeypatch.setattr(updater, "save_updated_database", lambda c: journal.append("save"))
        assert updater.run_manual_update(years_back=3) is True
        assert journal == [("recent", 3), "save"]

    def test_run_manuel_qui_leve_rend_false(self, updater, monkeypatch):
        def casse(n):
            raise RuntimeError("cloudflare")

        monkeypatch.setattr(updater, "update_recent_years", casse)
        assert updater.run_manual_update() is False
