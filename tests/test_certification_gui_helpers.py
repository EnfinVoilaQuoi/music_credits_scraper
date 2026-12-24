"""`presentation.certifs.resume_humain` : ce que l'utilisateur LIT à la fin d'une
mise à jour. Retour d'usage du 2026-09-06 : la fenêtre affichait le journal brut
des sous-processus — préfixes de logging, amorçage d'Alembic, et chaque ligne EN
DOUBLE. Douze lignes pour en dire deux.
"""

from src.presentation.certifs import resume_humain, texte_etat

SORTIE_REELLE = """INFO:alembic.runtime.plugins:setup plugin alembic.autogenerate.schemas
INFO:alembic.runtime.migration:Context impl SQLiteImpl.
INFO:alembic.runtime.migration:Will assume non-transactional DDL.
INFO:src.utils.db:Base de données initialisée (schéma Alembic à jour)
2026-09-06 20:14:48,525 - INFO - Dernière mise à jour: 2026-09-04
INFO:RIAA_Updater:Dernière mise à jour: 2026-09-04
2026-09-06 20:14:48,526 - INFO - 2 jour(s) à récupérer
INFO:RIAA_Updater:2 jour(s) à récupérer
INFO:src.scrapers.riaa_scraper_v2:RIAA : 30 certification(s) extraite(s) sur 30 ligne(s)
2026-09-06 20:15:05,637 - INFO - Total: 30 vues, 30 ajoutées, 0 mises à jour (1 période(s))
INFO:RIAA_Updater:Total: 30 vues, 30 ajoutées, 0 mises à jour (1 période(s))"""


class TestResumeHumain:
    def test_les_prefixes_de_logging_sont_retires(self):
        resume = resume_humain(SORTIE_REELLE)

        assert "INFO:" not in resume
        assert "2026-09-06 20:" not in resume

    def test_les_doublons_disparaissent(self):
        """Chaque ligne apparaissait deux fois : une par le handler du module,
        une par celui de la racine."""
        resume = resume_humain(SORTIE_REELLE)

        assert resume.count("2 jour(s) à récupérer") == 1

    def test_le_bruit_damorcage_est_ecarte(self):
        resume = resume_humain(SORTIE_REELLE)

        for bruit in ("alembic", "setup plugin", "Context impl", "non-transactional"):
            assert bruit not in resume

    def test_le_verdict_survit(self):
        """Ce qu'on garde, c'est ce qui répond à « alors, ça a donné quoi ? »."""
        resume = resume_humain(SORTIE_REELLE)

        assert "Total: 30 vues, 30 ajoutées" in resume
        assert len(resume.splitlines()) <= 5

    def test_une_sortie_vide_ne_casse_rien(self):
        assert resume_humain("") == ""

    def test_le_plafond_de_lignes_est_respecte(self):
        sortie = "\n".join(f"ligne {i}" for i in range(50))

        assert len(resume_humain(sortie, lignes_max=3).splitlines()) == 3

    def test_les_dernieres_lignes_sont_gardees(self):
        """Le verdict est en FIN de sortie, pas au début."""
        sortie = "\n".join(f"ligne {i}" for i in range(10))

        assert resume_humain(sortie, lignes_max=2) == "ligne 8\nligne 9"


class TestTexteEtat:
    def _frais(self, **autres):
        base = {"available": True, "last_global": "2026-12-01T10:00:00", "last_artist": None}
        return {**base, "partial": "", "count": 12, **autres}

    def test_une_maj_partielle_n_a_pas_de_coche_verte(self, tmp_path):
        texte = texte_etat(
            [("BPI", self._frais(partial="plafond atteint"), tmp_path)], {}, tmp_path
        )
        assert "✅" not in texte and "PARTIELLE — plafond atteint" in texte

    def test_sans_donnees_et_sans_trace(self, tmp_path):
        clean = tmp_path / "clean.csv"
        clean.write_text("x", encoding="utf-8")
        texte = texte_etat(
            [
                ("SNEP", self._frais(available=False), clean),
                ("RIAA", self._frais(last_global=None), clean),
            ],
            {},
            tmp_path,
        )
        assert "SNEP: ❌ Pas de données" in texte and "RIAA: ⚠️ MàJ globale jamais tracée" in texte

    def test_les_trous_sont_detailles(self, tmp_path):
        trous = {"BPI": {"gaps": ["2020-02"], "total": 3}, "RIAA": {"gaps": [], "total": 1}}
        texte = texte_etat([("BPI", self._frais(), tmp_path)], trous, tmp_path)
        assert "1 période(s) manquante(s)" in texte and "• 2020-02" in texte
        assert "RIAA" not in texte
