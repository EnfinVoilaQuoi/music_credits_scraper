"""Tests du modèle brut+clean RIAA (riaa_raw.csv accumulé → certif_riaa.csv dérivé).

Les fonctions de update_riaa écrivent dans des fichiers module-niveau : on
monkeypatch les chemins vers tmp_path pour tester sans toucher aux vraies données.
"""

import json
import os
from datetime import date, datetime, timedelta

import pandas as pd
import pytest

import src.utils.update_riaa as u
from src.utils import cert_store


@pytest.fixture
def riaa_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(u, "_RIAA_DIR", tmp_path)
    monkeypatch.setattr(u, "CERTIF_CSV", tmp_path / "certif_riaa.csv")
    monkeypatch.setattr(u, "RIAA_RAW", tmp_path / "riaa_raw.csv")
    monkeypatch.setattr(u, "RIAA_META", tmp_path / "metadata.json")
    return tmp_path


def _row(artist="A", title="T", level="Gold", date="2020-01-01", fmt="SINGLE"):
    return {
        "Artist": artist,
        "Title": title,
        "Certification_Type": level,
        "Certification_Date": date,
        "Format_Type": fmt,
    }


def test_merge_accumule_brut_et_derive_clean(riaa_tmp):
    total, added = u._merge_certif_csv(
        [_row("A", "T"), _row("A", "T"), _row("B", "U", date="2021-01-01")]
    )
    raw = pd.read_csv(riaa_tmp / "riaa_raw.csv")
    clean = pd.read_csv(riaa_tmp / "certif_riaa.csv")
    assert len(raw) == 2  # brut : dédup EXACTE (2 A/T identiques → 1)
    assert len(clean) == 2
    assert total == 2


def _etat(dossier):
    return {f.relative_to(dossier).as_posix(): f.read_bytes() for f in dossier.rglob("*.csv")}


def test_une_recherche_sans_ligne_nouvelle_ne_reecrit_rien(riaa_tmp, monkeypatch):
    """17 s de dérivation et deux sauvegardes à chaque nom, pour rien (F6)."""
    u._merge_certif_csv([_row("A", "T")], source="ARTIST")
    avant = _etat(riaa_tmp)
    derive = []
    vrai = u._clean_from_raw
    monkeypatch.setattr(u, "_clean_from_raw", lambda df, r=None: derive.append(1) or vrai(df, r))

    assert u._merge_certif_csv([_row("A", "T")], source="ARTIST") == (1, 0)
    assert _etat(riaa_tmp) == avant and not derive
    assert "ARTIST" in json.loads((riaa_tmp / "metadata.json").read_text("utf-8"))["updates"]

    # La mise à jour globale, elle, dérive toujours : une règle a pu changer.
    u._merge_certif_csv([_row("A", "T")], source="GLOBAL")
    assert derive == [1]


def test_un_clean_plus_vieux_que_le_brut_est_refait(riaa_tmp):
    u._merge_certif_csv([_row("A", "T")], source="ARTIST")
    (riaa_tmp / "certif_riaa.csv").write_text("Artist,Title\n", encoding="utf-8")
    os.utime(riaa_tmp / "certif_riaa.csv", (1_000, 1_000))
    assert u._merge_certif_csv([_row("A", "T")], source="ARTIST") == (1, 0)


def test_un_genre_none_n_est_pas_une_ligne_nouvelle(riaa_tmp):
    """Écrit « None », relu vide par pandas : « WATCH THE THRONE » était ajouté
    puis perdu à chaque recherche (2026-12-22)."""
    u._merge_certif_csv([{**_row("A", "T"), "Genre": "None"}], source="ARTIST")
    avant = _etat(riaa_tmp)
    assert u._merge_certif_csv([{**_row("A", "T"), "Genre": "None"}], source="ARTIST")[1] == 0
    assert u._merge_certif_csv([_row("A", "T")], source="ARTIST")[1] == 0
    assert _etat(riaa_tmp) == avant


def test_un_titre_null_survit_a_la_relecture(riaa_tmp):
    u._merge_certif_csv([_row("NA", "NULL")])
    total, _ = u._merge_certif_csv([_row("B", "U")])
    assert total == 2


def test_un_award_ecrit_avec_et_sans_ses_invites_est_un_seul(riaa_tmp):
    """« LOVE GALORE » (import) et « LOVE GALORE (FEAT. TRAVIS SCOTT) » (site) :
    152 paliers en double sur des fiches (2026-12-22)."""
    u._merge_certif_csv(
        [
            {**_row("SZA", "LOVE GALORE"), "Release_Date": "2017-04-28"},
            {**_row("SZA", "LOVE GALORE (FEAT. TRAVIS SCOTT)"), "Award_Family": "DI"},
            _row("SZA", "LOVE GALORE (REMIX)"),
        ]
    )
    clean = pd.read_csv(riaa_tmp / "certif_riaa.csv").fillna("")
    assert len(clean) == 2  # le remix reste un autre award
    assert (clean.iloc[0]["Award_Family"], clean.iloc[0]["Release_Date"]) == ("DI", "2017-04-28")


def test_clean_retire_les_vides(riaa_tmp):
    u._merge_certif_csv([_row("A", "T"), _row("A", "")])  # titre vide
    raw = pd.read_csv(riaa_tmp / "riaa_raw.csv").fillna("")
    clean = pd.read_csv(riaa_tmp / "certif_riaa.csv").fillna("")
    assert len(raw) == 2  # brut garde tout
    assert len(clean) == 1  # clean retire l'entrée à titre vide


def test_niveaux_distincts_conserves(riaa_tmp):
    # Règle JOURNAL : ne jamais supprimer un palier réel.
    u._merge_certif_csv(
        [
            _row("A", "T", level="Platinum", date="2020-01-01"),
            _row("A", "T", level="2x Platinum", date="2021-01-01"),
        ]
    )
    clean = pd.read_csv(riaa_tmp / "certif_riaa.csv")
    assert len(clean) == 2


def test_meta_ecrite(riaa_tmp):
    u._merge_certif_csv([_row("A", "T")])
    assert (riaa_tmp / "metadata.json").exists()


def test_clean_certif_csv_derive_du_brut(riaa_tmp):
    pd.DataFrame([_row("A", "T"), _row("A", "T")]).to_csv(
        riaa_tmp / "riaa_raw.csv", index=False, encoding="utf-8-sig"
    )
    rapport = u.clean_certif_csv()
    clean = pd.read_csv(riaa_tmp / "certif_riaa.csv")
    assert rapport["rows_out"] == 1  # dédup depuis le brut
    assert rapport["duplicates_removed"] == 1
    assert rapport["applied"] is True
    assert len(clean) == 1


def test_clean_certif_csv_dry_run_n_ecrit_rien(riaa_tmp):
    """Aperçu avant application, comme le nettoyeur SNEP : le bouton « Nettoyer »
    ne doit plus demander de valider à l'aveugle."""
    pd.DataFrame([_row("A", "T"), _row("A", "T")]).to_csv(
        riaa_tmp / "riaa_raw.csv", index=False, encoding="utf-8-sig"
    )
    rapport = u.clean_certif_csv(apply=False)
    assert rapport["applied"] is False
    assert rapport["rows_out"] == 1
    assert not (riaa_tmp / "certif_riaa.csv").exists()


def test_le_rapport_de_nettoyage_detaille_ce_qui_est_retire(riaa_tmp):
    """Le nettoyeur RIAA ne disait qu'une chose : « X → Y lignes »."""
    pd.DataFrame(
        [
            _row("A", "T"),
            _row("A", "T"),
            _row("", "SANS ARTISTE"),
            {**_row("B", "U"), "Certification_Type": "3x Multi-Platinum"},
        ]
    ).to_csv(riaa_tmp / "riaa_raw.csv", index=False, encoding="utf-8-sig")

    rapport = u.clean_certif_csv(apply=False)
    assert rapport["empty_removed"] == 1
    assert rapport["duplicates_removed"] == 1
    # Niveau non canonique : désormais NORMALISÉ (uniformité du fichier), et
    # compté comme tel dans le rapport.
    assert rapport["niveaux_normalises"] == 1
    assert "3x Multi-Platinum → 3x Platinum" in rapport["level_changes"]

    texte = u.format_clean_report(rapport)
    assert "DRY-RUN" in texte
    assert "Doublons retirés" in texte
    assert "SANS ARTISTE" in texte


# ─────────────────────────────────────── aplatissement des données scrapées


class TestAplatissement:
    """`_flatten_records` : scrape → schéma certif_riaa.csv.

    Avec « MORE DETAILS », une fiche RIAA porte l'HISTORIQUE de ses paliers :
    chacun doit devenir sa propre ligne (dédup additive), sinon seul le dernier
    palier survit et l'historique de certification est perdu.
    """

    def test_fiche_sans_historique(self):
        rows = u._flatten_records(
            [
                {
                    "artist": "DRAKE",
                    "title": "VIEWS",
                    "label": "OVO",
                    "format": "ALBUM",
                    "certification_date": "January 5, 2018",
                    "release_date": "April 29, 2016",
                    "certification_level": "Diamond",
                }
            ]
        )
        assert len(rows) == 1
        assert rows[0]["Artist"] == "DRAKE"
        assert rows[0]["Certification_Type"] == "Diamond"
        assert rows[0]["Label"] == "OVO"

    def test_historique_eclate_en_lignes(self):
        rows = u._flatten_records(
            [
                {
                    "artist": "DRAKE",
                    "title": "VIEWS",
                    "format": "ALBUM",
                    "history": [
                        {"certification_level": "Gold", "certification_date": "June 1, 2016"},
                        {"certification_level": "Platinum", "certification_date": "July 1, 2016"},
                        {"certification_level": "Diamond", "certification_date": "January 5, 2018"},
                    ],
                }
            ]
        )
        assert [r["Certification_Type"] for r in rows] == ["Gold", "Platinum", "Diamond"]
        assert all(r["Artist"] == "DRAKE" for r in rows)

    def test_palier_sans_niveau_ecarte(self):
        """Une entrée d'historique sans niveau n'est pas une certification."""
        rows = u._flatten_records(
            [
                {
                    "artist": "A",
                    "title": "B",
                    "history": [
                        {"certification_level": "", "certification_date": "x"},
                        {"certification_level": "Gold", "certification_date": "June 1, 2016"},
                    ],
                }
            ]
        )
        assert len(rows) == 1
        assert rows[0]["Certification_Type"] == "Gold"

    def test_multiplicateur_normalise(self):
        """« 4x Multi-Platinum » et « 4x Platinum » désignent le même palier :
        les laisser diverger créerait deux lignes pour une seule certification."""
        rows = u._flatten_records(
            [{"artist": "A", "title": "B", "certification_level": "4x Multi-Platinum"}]
        )
        assert rows[0]["Certification_Type"] == "4x Platinum"

    def test_date_du_palier_prime_sur_celle_de_la_fiche(self):
        rows = u._flatten_records(
            [
                {
                    "artist": "A",
                    "title": "B",
                    "certification_date": "January 1, 2020",
                    "history": [
                        {"certification_level": "Gold", "certification_date": "June 1, 2016"}
                    ],
                }
            ]
        )
        assert rows[0]["Certification_Date"] == "June 1, 2016"

    def test_date_de_la_fiche_en_repli(self):
        rows = u._flatten_records(
            [
                {
                    "artist": "A",
                    "title": "B",
                    "certification_date": "January 1, 2020",
                    "history": [{"certification_level": "Gold"}],
                }
            ]
        )
        assert rows[0]["Certification_Date"] == "January 1, 2020"

    def test_aucun_enregistrement(self):
        assert u._flatten_records([]) == []


class TestNormalisations:
    @pytest.mark.parametrize(
        ("entree", "attendu"),
        [
            ("SHORT FORM ALBUM", "SHORTFORMALBUM"),
            ("SHORTFORM ALBUM", "SHORTFORMALBUM"),
            ("short  form   album", "SHORTFORMALBUM"),
            ("ALBUM", "ALBUM"),
            ("", ""),
        ],
    )
    def test_format(self, entree, attendu):
        assert u._norm_format(entree) == attendu

    @pytest.mark.parametrize(
        ("entree", "attendu"),
        [
            ("October 17, 2017", "2017-10-17"),
            ("2017-10-17", "2017-10-17"),
            ("", ""),
            ("None", ""),
        ],
    )
    def test_date(self, entree, attendu):
        assert u._riaa_iso(entree) == attendu


# ─────────────────────────────────────── lecture du clean par l'updater


@pytest.fixture
def updater(tmp_path, riaa_tmp):
    return u.RIAADatabaseUpdater(base_dir=tmp_path)


def _ecrire_clean(chemin, lignes):
    entete = "Artist,Title,Certification_Date,Label,Format_Type,Certification_Type"
    chemin.write_text("\n".join([entete, *lignes]) + "\n", encoding="utf-8-sig")


class TestLectureDuClean:
    def test_derniere_date_connue(self, updater, riaa_tmp):
        """La fraîcheur se lit dans le CLEAN (fichier du matcher), pas ailleurs."""
        _ecrire_clean(
            u.CERTIF_CSV,
            [
                'A,B,"January 5, 2018",L,ALBUM,Gold',
                'C,D,"March 15, 2021",L,ALBUM,Gold',
            ],
        )
        assert updater.get_last_update_date() == datetime(2021, 3, 15)

    def test_date_vide_ne_fait_pas_crasher(self, updater, riaa_tmp):
        """Une cellule vide arrive en NaN (un float) : sans `.fillna("")`,
        `_riaa_iso` lève AttributeError, qui n'est PAS rattrapé par le `except`
        de la méthode. Une seule ligne sans date casserait définitivement
        l'affichage de fraîcheur RIAA. Corrigé le 2026-09-03."""
        _ecrire_clean(
            u.CERTIF_CSV,
            ["A,B,,L,ALBUM,Gold", 'C,D,"March 15, 2021",L,ALBUM,Gold'],
        )
        assert updater.get_last_update_date() == datetime(2021, 3, 15)

    def test_toutes_les_dates_vides(self, updater, riaa_tmp):
        """Aucune date exploitable : repli, pas d'exception."""
        _ecrire_clean(u.CERTIF_CSV, ["A,B,,L,ALBUM,Gold"])
        updater.get_last_update_date()  # ne lève pas

    def test_statistiques(self, updater, riaa_tmp):
        _ecrire_clean(
            u.CERTIF_CSV,
            [
                'DRAKE,VIEWS,"January 5, 2018",OVO,ALBUM,Diamond',
                'DRAKE,SCORPION,"March 1, 2019",OVO,ALBUM,Gold',
                'JUL,MY WORLD,"June 1, 2020",L,ALBUM,Gold',
            ],
        )
        stats = updater.get_statistics()
        assert stats["total"] == 3
        assert stats["by_level"]["Gold"] == 2
        assert stats["top_artists"][0] == ("DRAKE", 2)
        assert stats["last_updated"] == "2020-06-01"

    def test_statistiques_sans_fichier(self, updater, riaa_tmp):
        stats = updater.get_statistics()
        assert stats == {"total": 0, "by_level": {}, "top_artists": [], "last_updated": None}


# ─────────────────────────────── la mise à jour automatique (sans réseau)


def _certif(title="VIEWS", date="2018-01-05"):
    return {
        "artist": "DRAKE",
        "title": title,
        "format": "ALBUM",
        "certification_level": "Gold",
        "certification_date": date,
    }


class _FakeScraper:
    """Remplace RIAAScraperV2. `reponses`, consommée appel par appel : une liste
    de lignes, « non lue », ou une exception. Épuisée : une certif par appel."""

    def __init__(self, *reponses):
        self.reponses = list(reponses)
        self.periodes = []
        self.tronque = self.lecture_echouee = False

    def scrape_by_date_range(self, debut, fin, kind):
        self.periodes.append((date.fromisoformat(debut), date.fromisoformat(fin)))
        reponse = self.reponses.pop(0) if self.reponses else [_certif(date=fin)]
        if isinstance(reponse, Exception):
            raise reponse
        self.lecture_echouee = reponse == "non lue"
        return [] if self.lecture_echouee else reponse


@pytest.fixture
def poser(monkeypatch):
    def _install(*reponses):
        fake = _FakeScraper(*reponses)
        monkeypatch.setattr(u, "RIAAScraper", lambda *a, **k: fake)
        return fake

    return _install


def _repere(jours: int) -> date:
    """Pose le repère de couverture à il y a `jours` jours."""
    jour = date.today() - timedelta(days=jours)
    cert_store.avancer_couverture(u.RIAA_META, jour, jour, amorce=True)
    return jour


class TestMiseAJourAutomatique:
    """Trois défauts du 2026-12-22 : le départ avançait avec les recherches par
    artiste, une page non lue comptait comme lue, une tranche tronquée aussi."""

    def test_une_recherche_par_artiste_ne_deplace_pas_le_depart(self, updater, riaa_tmp, poser):
        repere = _repere(40)
        u._merge_certif_csv(
            [_row(date=(date.today() - timedelta(days=2)).isoformat())], source="ARTIST"
        )
        fake = poser()

        assert updater.update_missing_months() is True

        assert min(d for d, _ in fake.periodes) == repere - timedelta(
            days=cert_store.RECOUVREMENT_JOURS
        )
        assert max(f for _, f in fake.periodes) == date.today()
        assert cert_store.lire_couverture(u.RIAA_META) == date.today()

    def test_sans_repere_recule_avant_la_derniere_date(self, updater, riaa_tmp, poser):
        derniere = date.today() - timedelta(days=3)
        u._merge_certif_csv([_row(date=derniere.isoformat())])
        fake = poser()

        assert updater.update_missing_months() is True

        assert min(d for d, _ in fake.periodes) == derniere - timedelta(
            days=cert_store.RECUL_SANS_REPERE_JOURS
        )
        assert cert_store.lire_couverture(u.RIAA_META) == date.today()

    def test_une_tranche_non_lue_garde_le_repere_et_se_dit(self, updater, riaa_tmp, poser):
        """Lue comme vide, elle n'était jamais redemandée."""
        repere = _repere(400)
        poser([_certif()], *["non lue"] * u._ESSAIS_PAR_TRANCHE)

        assert updater.update_missing_months() is False

        assert cert_store.lire_couverture(u.RIAA_META) == repere
        assert "non lue" in json.loads(u.RIAA_META.read_text(encoding="utf-8"))["partial"]["GLOBAL"]

    @pytest.mark.parametrize("reponse", ["non lue", [], RuntimeError("navigateur absent")])
    def test_rien_vu_n_horodate_pas(self, updater, riaa_tmp, poser, reponse):
        """La panne de juillet 2026 : 0 ligne VUE sur un mois n'est jamais normal."""
        _repere(20)
        poser(*[reponse] * 10)

        assert updater.update_missing_months() is False

        assert "updates" not in json.loads(u.RIAA_META.read_text(encoding="utf-8"))

    def test_les_derniers_mois(self, updater, riaa_tmp, poser):
        fake = poser()

        assert updater.update_recent_certifications(months_back=3) is True

        assert fake.periodes == [(date.today() - timedelta(days=90), date.today())]
        assert cert_store.lire_couverture(u.RIAA_META) is None  # n'amorce pas


class TestFraicheurParArtiste:
    def test_un_artiste_ne_touche_pas_la_fraicheur_globale(self, riaa_tmp, monkeypatch):
        cert_store.ecrire_fraicheur(u.RIAA_META, "GLOBAL", partial="balayage en cours")
        avant = json.loads(u.RIAA_META.read_text(encoding="utf-8"))["updates"]["GLOBAL"]

        class _Scraper:
            def __init__(self, headless=True):
                pass

            def scrape_by_artist(self, artist, get_details=False):
                return [_certif()]

        monkeypatch.setattr("src.scrapers.riaa_scraper_v2.RIAAScraperV2", _Scraper)
        u.fetch_artist("Drake")

        meta = json.loads(u.RIAA_META.read_text(encoding="utf-8"))
        assert meta["updates"]["GLOBAL"] == avant and "ARTIST" in meta["updates"]
        assert meta["partial"] == {"GLOBAL": "balayage en cours"}


class TestProgrammeEtUnites:
    """Les deux colonnes qui portent l'échelle d'un award (2026-09-06).

    Le scraper CALCULAIT déjà les unités et les JETAIT à la frontière du CSV :
    c'est précisément pourquoi l'erreur latine (un Platino compté comme un
    Platinum, 60 000 unités contre 1 000 000) est restée invisible si longtemps.
    """

    def test_le_programme_et_les_unites_sont_ecrits(self, riaa_tmp):
        rows = u._flatten_records(
            [
                {
                    "artist": "ROMEO SANTOS",
                    "title": "ODIO",
                    "certification_date": "2026-08-17",
                    "award_level": "61x Platino",
                    "award_programme": "LATIN",
                }
            ]
        )

        assert rows[0]["Award_Programme"] == "LATIN"
        assert rows[0]["Units"] == str(61 * 60_000)

    def test_le_programme_est_herite_par_chaque_palier(self, riaa_tmp):
        """Le programme est une propriété de l'AWARD, pas du palier."""
        rows = u._flatten_records(
            [
                {
                    "artist": "A",
                    "title": "T",
                    "award_programme": "LATIN",
                    "history": [
                        {"certification_level": "2x Platino", "certification_date": "2020-01-01"},
                        {"certification_level": "Oro", "certification_date": "2018-01-01"},
                    ],
                }
            ]
        )

        assert [r["Award_Programme"] for r in rows] == ["LATIN", "LATIN"]
        assert [r["Units"] for r in rows] == ["120000", "30000"]

    def test_le_nettoyage_complete_les_lignes_historiques(self, riaa_tmp):
        """Les lignes antérieures à la collecte de la famille d'award n'ont ni
        programme ni unités : le vocabulaire du niveau les rattrape."""
        pd.DataFrame(
            [
                {**_row("A", "T"), "Certification_Type": "Oro"},
                {**_row("B", "U"), "Certification_Type": "2x Multi-Platinum"},
            ]
        ).to_csv(riaa_tmp / "riaa_raw.csv", index=False, encoding="utf-8-sig")

        u.clean_certif_csv()
        clean = pd.read_csv(riaa_tmp / "certif_riaa.csv", dtype=str).fillna("")

        par_titre = {r["Title"]: r for _, r in clean.iterrows()}
        assert par_titre["T"]["Award_Programme"] == "LATIN"
        assert par_titre["T"]["Units"] == "30000"
        assert par_titre["U"]["Award_Programme"] == "US"
        # Uniformité du libellé : le corpus historique dit « Multi-Platinum »,
        # le scraper « Platinum ». Le fichier ne garde plus les deux formes.
        assert par_titre["U"]["Certification_Type"] == "2x Platinum"
        assert par_titre["U"]["Units"] == "2000000"


class TestDeuxRepresentationsUneCertification:
    """Le brut porte souvent la même certification deux fois : la ligne de
    l'import historique (date « October 17, 2017 », `Release_Date`, `Genre`,
    pas de famille) et celle du scraper (ISO, `Award_Family`, sans sortie ni
    genre). Le clean COMBINE au lieu de garder la première — mesuré le
    2026-09-15 : 17 150 lignes du clean sans famille alors que le brut l'avait."""

    def _deux(self):
        historique = _row(date="October 17, 2017")
        historique.update({"Release_Date": "JANUARY 6, 2017", "Genre": "POP", "Award_Family": ""})
        site = _row(date="2017-10-17")
        site.update({"Release_Date": "", "Genre": "", "Award_Family": "DI"})
        return historique, site

    def test_une_seule_ligne_qui_porte_les_deux(self):
        historique, site = self._deux()
        clean = u._clean_from_raw(u._align_columns(pd.DataFrame([historique, site])))
        assert len(clean) == 1
        (ligne,) = clean.to_dict("records")
        assert ligne["Award_Family"] == "DI"
        assert ligne["Release_Date"] == "JANUARY 6, 2017"
        assert ligne["Genre"] == "POP"

    def test_lordre_du_brut_ne_change_rien(self):
        historique, site = self._deux()
        a = u._clean_from_raw(u._align_columns(pd.DataFrame([historique, site])))
        b = u._clean_from_raw(u._align_columns(pd.DataFrame([site, historique])))
        assert a.to_dict("records") == b.to_dict("records")

    def test_les_unites_suivent_la_famille_combinee(self):
        """Single numérique de 2005 : Gold = 100 000 à l'époque, pas 500 000.
        La famille vient de la ligne du site, les unités doivent la voir."""
        historique = _row(date="March 1, 2005")
        historique.update({"Award_Family": ""})
        site = _row(date="2005-03-01")
        site.update({"Award_Family": "DI"})
        clean = u._clean_from_raw(u._align_columns(pd.DataFrame([historique, site])))
        (ligne,) = clean.to_dict("records")
        assert ligne["Units"] == "100000"

    def test_ordre_de_premiere_apparition_conserve(self):
        lignes = [_row(title="A"), _row(title="B"), _row(title="A")]
        lignes[2]["Award_Family"] = "ST"
        clean = u._clean_from_raw(u._align_columns(pd.DataFrame(lignes)))
        assert list(clean["Title"]) == ["A", "B"]
        assert list(clean["Award_Family"]) == ["ST", ""]

    def test_la_cle_du_clean_ignore_la_ponctuation_du_titre(self):
        """« #BEAUTIFUL » (site) et « BEAUTIFUL » (import), « FAST CAR (FEAT.
        DAKOTA) » et « FAST CAR FEAT. DAKOTA » : la même certification. La clé
        passe par `normalize_text`, comme le matcher — un upper ne suffisait pas
        (3 clés doublées sur 48 254, mesuré le 2026-09-15)."""
        site = _row(title="#BEAUTIFUL", level="2x Platinum", date="2017-07-21")
        site["Award_Family"] = "DI"
        imp = _row(title="BEAUTIFUL", level="2x Platinum", date="July 21, 2017")
        clean = u._clean_from_raw(u._align_columns(pd.DataFrame([imp, site])))
        assert len(clean) == 1
        assert clean.iloc[0]["Award_Family"] == "DI"


class TestPaliersMalDates:
    """Une recherche par DATES rend le badge COURANT avec la date de la
    certification qui a matché (2026-10-10 : Kanye « ALL MINE » 3x Platinum au
    2018-09-21, date du Platinum ; le vrai 3x est au 2023-06-14)."""

    def _site(self, level, date, family="DI"):
        r = _row(title="ALL MINE", level=level, date=date)
        r.update({"Release_Date": "", "Award_Family": family})
        return r

    def _timeline(self, level, date):
        r = self._site(level, date)
        r["Release_Date"] = "2018-05-31"
        return r

    def _clean(self, lignes, report=None):
        return u._clean_from_raw(u._align_columns(pd.DataFrame(lignes)), report)

    def test_le_badge_courant_a_la_date_d_un_palier_inferieur_est_ecarte(self):
        report = {}
        clean = self._clean(
            [
                self._site("3x Platinum", "2018-09-21"),
                self._site("3x Platinum", "2023-06-14"),
                self._timeline("Platinum", "2018-09-21"),
            ],
            report,
        )
        assert sorted(
            zip(clean["Certification_Type"], clean["Certification_Date"], strict=True)
        ) == [
            ("3x Platinum", "2023-06-14"),
            ("Platinum", "2018-09-21"),
        ]
        assert report["paliers_mal_dates"] == 1

    def test_une_ligne_confirmee_par_la_timeline_n_est_jamais_ecartee(self):
        clean = self._clean(
            [self._timeline("Platinum", "2015-01-01"), self._site("Platinum", "2020-01-01")]
        )
        assert len(clean) == 2

    def test_un_single_physique_n_est_pas_compare_au_numerique(self):
        clean = self._clean(
            [self._site("Gold", "1999-01-01", "ST"), self._site("Gold", "2010-01-01", "DI")]
        )
        assert len(clean) == 2

    def test_seule_ligne_du_palier_gardee(self):
        assert len(self._clean([self._site("3x Platinum", "2018-09-21")])) == 1

    def test_le_titre_se_compare_sans_featuring(self):
        """Le site affiche le titre de la certification qui a matché : 2 Chainz
        « GOOD DRANK » au 2017-10-06 (Platinum ce jour-là), « GOOD DRANK (FEAT.
        GUCCI MANE, QUAVO) » au vrai 2x Platinum du 2021-06-28."""
        faux = self._site("2x Platinum", "2017-10-06")
        faux["Title"] = "GOOD DRANK"
        vrai = self._site("2x Platinum", "2021-06-28")
        vrai["Title"] = "GOOD DRANK (FEAT. GUCCI MANE, QUAVO)"
        clean = self._clean([faux, vrai])
        assert list(clean["Certification_Date"]) == ["2021-06-28"]

    def test_un_remix_reste_un_autre_award(self):
        remix = self._site("Platinum", "2015-01-01")
        remix["Title"] = "ALL MINE (REMIX)"
        assert len(self._clean([remix, self._site("Platinum", "2020-01-01")])) == 2

    def test_une_ligne_sans_famille_se_compare_a_toutes(self):
        """Ancien scraper, avant la famille : Kanye « BOUND 2 » 5x au 2020-09-23
        (2x ce jour-là), vrai 5x le 2023-10-11 lu par le scraper actuel."""
        clean = self._clean(
            [self._site("5x Platinum", "2020-09-23", ""), self._site("5x Platinum", "2023-10-11")]
        )
        assert list(clean["Certification_Date"]) == ["2023-10-11"]

    def test_une_ligne_avec_famille_ignore_les_lignes_sans_famille(self):
        """Sens inverse : une ligne sans famille plus tardive peut être l'AUTRE
        award (ST ou DI) — on ne s'en sert pas pour accuser."""
        clean = self._clean(
            [self._site("Gold", "1999-01-01", "ST"), self._site("Gold", "2010-01-01", "")]
        )
        assert len(clean) == 2


def test_ajouts_au_brut_jamais_negatifs(riaa_tmp):
    """2026-10-10 : « -21 nouvelle(s) au brut » — des doublons exacts déjà au
    brut étaient retirés par la fusion et décomptés des ajouts."""
    pd.DataFrame([_row("A", "T"), _row("A", "T")]).to_csv(riaa_tmp / "riaa_raw.csv", index=False)
    _, added = u._merge_certif_csv([_row("A", "T")])
    assert added == 0
    _, added = u._merge_certif_csv([_row("B", "U")])
    assert added == 1


def test_un_genre_none_affiche_par_le_site_est_vide_au_clean():
    """La timeline écrit « Genre: None » (Trisha Yearwood, 2026-10-11) : le brut
    le garde, le clean le vide — la ligne relue ne double plus la connue."""
    connu, relu = _row(), {**_row(), "Genre": "None"}
    clean = u._clean_from_raw(u._align_columns(pd.DataFrame([connu, relu])))
    assert list(clean["Genre"]) == [""]
