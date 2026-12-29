"""L'ID Genius de la personne créditée (e74, 2026-12-18) : deux homonymes au même
nom affiché ne se confondent plus.

Cas d'origine : « Lucci’ (FRA) » (producteur, Genius 1839505) et « Lucci (LTF) »
(rappeur, 316221), que `display_name` réduit tous deux à un « Lucci » ; « Paco »
rappeur 14191 contre l'ingénieur de mixage 3261778.
"""

from pathlib import Path

from src.models.artist import Artist
from src.models.track import Credit, CreditRole, Track
from src.utils.credit_normalize import (
    credits_sous_deux_graphies,
    credits_youtube_en_double,
    graphies_a_fondre,
)
from src.utils.credits_genius_api import credits_du_detail, personnes_du_detail
from src.utils.credits_genius_ids import AMBIGU, id_du_credit
from src.utils.genius_page_etat import cle_adresse, etat_precharge, ids_par_adresse
from src.utils.participation import Participation, a_produit, participation

PAGE = Path(__file__).parent / "fixtures" / "genius" / "song_page.html"
PRODUCTEUR, RAPPEUR = 1839505, 316221


def _c(nom, role=CreditRole.PRODUCER, source="genius", gid=None, **kw):
    return Credit(name=nom, role=role, source=source, genius_artist_id=gid, **kw)


class TestLecteurDePage:
    def test_l_etat_precharge_donne_l_id_de_chaque_artiste_lie(self):
        ids = ids_par_adresse(PAGE.read_text(encoding="utf-8"))
        assert ids[cle_adresse("https://genius.com/artists/Eazy-dew")] == 335885
        assert ids[cle_adresse("http://genius.com/artists/Josman/")] == 153477

    def test_chaque_credit_de_la_page_porte_l_id_de_son_lien(self):
        from src.scrapers.genius_scraper_v3 import GeniusScraperV3

        scraper = GeniusScraperV3.__new__(GeniusScraperV3)
        credits = scraper._extract_fallback_bs4(PAGE.read_text(encoding="utf-8"))
        ids = {(c.name, c.role.value): c.genius_artist_id for c in credits}
        assert ids[("Eazy Dew", "Producer")] == 335885
        assert ids[("Marius Gonzalez", "Video Director")] == 690708
        assert ids[("Choke Industry", "Label")] == 1112111

    def test_un_dollar_ne_prive_pas_la_page_de_ses_id(self, caplog):
        """« Ty Dolla \\$ign » : JavaScript échappe le dollar, JSON refuse l'échappement, et la
        page perdait tous ses ID sans rien dire (4 372 en un après-midi, 2026-12-29)."""
        page = (
            r"""<script>window.__PRELOADED_STATE__ = JSON.parse('{\"entities\":{\"artists\":"""
            r"""{\"24\":{\"id\":24,\"name\":\"Ty Dolla \$ign, l\'ami \\\"né\\\" \u00e9\","""
            r"""\"url\":\"https://genius.com/artists/Ty-dolla-sign\"}}}}');</script>"""
        )
        assert ids_par_adresse(page) == {"genius.com/artists/ty-dolla-sign": 24}
        nom = etat_precharge(page)["entities"]["artists"]["24"]["name"]
        assert nom == 'Ty Dolla $ign, l\'ami "né" é'
        assert not caplog.records

    def test_un_etat_illisible_se_signale(self, caplog):
        page = "<script>window.__PRELOADED_STATE__ = JSON.parse('{oups');</script>"
        assert ids_par_adresse(page) == {}
        assert "illisible" in caplog.text

    def test_sans_etat_precharge_aucun_id(self):
        assert ids_par_adresse("<html></html>") == {}


class TestLecteurApi:
    SONG = {
        "producer_artists": [{"id": PRODUCTEUR, "name": "Lucci’ (FRA)"}],
        "writer_artists": [{"id": RAPPEUR, "name": "Lucci (LTF)"}],
        "custom_performances": [
            {"label": "Mixing Engineer", "artists": [{"id": 3261778, "name": "Paco"}]}
        ],
    }

    def test_chaque_credit_porte_l_id_de_la_personne(self):
        ids = {(c.name, c.role.value): c.genius_artist_id for c in credits_du_detail(self.SONG)}
        assert ids == {
            ("Lucci’ (FRA)", "Producer"): PRODUCTEUR,
            ("Lucci (LTF)", "Writer"): RAPPEUR,
            ("Paco", "Mixing Engineer"): 3261778,
        }

    def test_personnes_du_detail(self):
        assert ("Paco", "Mixing Engineer", 3261778) in personnes_du_detail(self.SONG)


class TestJugeDuRattrapage:
    PAGE = [
        ("Lucci’ (FRA)", "Producer", PRODUCTEUR),
        ("Lucci (LTF)", "Writer", RAPPEUR),
        ("Paco", "Mixing Engineer", 3261778),
    ]

    def test_nom_exact_et_meme_role(self):
        assert id_du_credit(_c("Lucci’ (FRA)"), self.PAGE) == PRODUCTEUR
        assert id_du_credit(_c("Lucci (LTF)", CreditRole.WRITER), self.PAGE) == RAPPEUR

    def test_le_role_departage_les_homonymes(self):
        """« Lucci » d'une chaîne Topic au rôle Producer : le producteur, jamais
        le rappeur que la page crédite comme auteur."""
        assert id_du_credit(_c("Lucci", source="youtube_topic"), self.PAGE) == PRODUCTEUR

    def test_autre_role_rien(self):
        assert id_du_credit(_c("Paco", CreditRole.WRITER), self.PAGE) is None

    def test_deux_id_au_meme_nom_et_au_meme_role_ambigu(self):
        page = [("Lucci’ (FRA)", "Producer", PRODUCTEUR), ("Lucci (LTF)", "Producer", RAPPEUR)]
        assert id_du_credit(_c("Lucci", source="discogs"), page) == AMBIGU
        assert id_du_credit(_c("Lucci (LTF)"), page) == RAPPEUR

    def test_role_other_par_son_libelle(self):
        page = [("Studio X", "Produced At", 42)]
        credit = _c("Studio X", CreditRole.OTHER, role_detail="Produced At")
        assert id_du_credit(credit, page) == 42
        assert (
            id_du_credit(_c("Studio X", CreditRole.OTHER, role_detail="Remastered At"), page)
            is None
        )


class TestGraphiesJamaisDeuxId:
    def test_deux_id_ne_se_fondent_pas(self):
        credits = [
            _c("M.A.T", source="genius", gid=1),
            _c("MAT", source="discogs", gid=2),
        ]
        assert credits_sous_deux_graphies(credits) == []
        assert graphies_a_fondre(credits) == []

    def test_une_graphie_sans_id_se_fond_dans_la_ligne_a_id(self):
        credits = [_c("Al’Tarba", gid=7), _c("Al Tarba", source="discogs")]
        [(gagnant, perdants)] = graphies_a_fondre(credits)
        assert gagnant.name == "Al’Tarba" and gagnant.genius_artist_id == 7
        assert [p.name for p in perdants] == ["Al Tarba"]

    def test_youtube_devant_deux_homonymes_reste(self):
        credits = [
            _c("Lucci’ (FRA)", gid=PRODUCTEUR),
            _c("Lucci (LTF)", source="genius_api", gid=RAPPEUR),
            _c("Lucci", source="youtube_topic"),
        ]
        assert credits_youtube_en_double(credits) == []

    def test_la_fusion_garde_l_id(self):
        gagnant, perdant = _c("Al’Tarba"), _c("Al Tarba", source="discogs", gid=7)
        gagnant.confirmer_par(perdant)
        assert gagnant.genius_artist_id == 7


class TestParticipation:
    def _fiche(self, credit):
        t = Track(title="X", is_featuring=True)
        t.primary_artist_name, t.secondary_role = "Sheldon", "Additional Vocals"
        t.artist = Artist(name="Lucci’ (FRA)", genius_id=PRODUCTEUR)
        t.credits = [credit]
        return t

    NOMS = ("Lucci’ (FRA)", "Lucci")

    def test_le_credit_d_un_homonyme_ne_fait_pas_produire_l_artiste(self):
        t = self._fiche(_c("Lucci", gid=RAPPEUR))
        assert not a_produit(t, self.NOMS)
        assert participation(t, self.NOMS) is Participation.SECONDAIRE

    def test_le_credit_a_son_id_ou_sans_id_compte(self):
        assert a_produit(self._fiche(_c("Lucci", gid=PRODUCTEUR)), self.NOMS)
        assert a_produit(self._fiche(_c("Lucci")), self.NOMS)

    def test_les_noms_d_un_autre_que_l_artiste_de_la_ligne_ne_filtrent_rien(self):
        """Le membre d'une formation lit la fiche de la formation : l'ID de
        l'artiste de la ligne ne dit rien de lui."""
        t = self._fiche(_c("Membre", gid=99))
        t.artist = Artist(name="Groupe", genius_id=1)
        assert a_produit(t, ("Membre",))


class TestEcrivain:
    def _fiche(self, dm, nom, titre, credits):
        artiste = Artist(name=nom)
        artiste.id = dm.save_artist(artiste)
        t = Track(title=titre, artist=artiste)
        t.genius_id = 123
        t.credits = list(credits)
        dm.save_track(t)
        return artiste

    @staticmethod
    def _ids(dm, artiste):
        return {c.name: c.genius_artist_id for c in dm.get_artist_tracks(artiste.id)[0].credits}

    def test_l_id_fait_l_aller_retour_en_base(self, data_manager):
        artiste = self._fiche(
            data_manager,
            "Sheldon",
            "Firefly",
            [_c("Lucci (LTF)", CreditRole.WRITER, gid=RAPPEUR), _c("Sans ID")],
        )
        assert self._ids(data_manager, artiste) == {"Lucci (LTF)": RAPPEUR, "Sans ID": None}

    def test_le_rattrapage_ne_remplace_jamais_un_id(self, data_manager):
        from sqlalchemy import text

        artiste = self._fiche(
            data_manager,
            "Lesram",
            "Kyubi",
            [_c("Lucci (LTF)", CreditRole.WRITER, gid=RAPPEUR), _c("Autre")],
        )
        with data_manager.engine.connect() as conn:
            ids = dict(conn.execute(text("SELECT name, id FROM credits")).fetchall())
        n = data_manager.poser_ids_genius_credits({ids["Lucci (LTF)"]: 1, ids["Autre"]: 77})
        assert n == 1
        assert self._ids(data_manager, artiste) == {"Lucci (LTF)": RAPPEUR, "Autre": 77}


class TestInvariantDAudit:
    def _base(self, data_manager, gid_du_credit):
        artiste = Artist(name="Lucci’ (FRA)", genius_id=PRODUCTEUR)
        artiste.id = data_manager.save_artist(artiste)
        t = Track(title="Firefly", artist=artiste, is_featuring=False)
        t.genius_id = 777
        t.primary_artist_name = "Sheldon"
        t.credits = [_c("Lucci (LTF)", CreditRole.WRITER, gid=gid_du_credit)]
        data_manager.save_track(t)
        return t

    def _cas(self, data_manager):
        from contextlib import closing

        from src.services import audit

        with closing(audit._connexion(data_manager.db_path)) as c:
            return audit.credits_d_un_homonyme(c, audit._pistes(c, None))

    def test_fiche_rattachee_par_le_seul_credit_d_un_homonyme(self, data_manager):
        t = self._base(data_manager, RAPPEUR)
        [cas] = self._cas(data_manager)
        assert cas.famille == "credit_d_un_homonyme" and cas.pistes == [t.id]

    def test_credit_a_son_id_ou_sans_id_rien(self, data_manager):
        self._base(data_manager, PRODUCTEUR)
        assert self._cas(data_manager) == []

    def test_famille_invariante(self):
        from src.services.audit import FAMILLES, INVARIANTS

        assert "credit_d_un_homonyme" in INVARIANTS and "credit_d_un_homonyme" in FAMILLES


class TestClesDesHomonymes:
    """Le studio regroupe les personnes par `identity_key` : deux homonymes au
    même nom affiché y faisaient un seul cercle (décision utilisateur
    2026-12-18 : distingués par l'ID, jamais par le suffixe « (FRA) »)."""

    @staticmethod
    def _pistes(*credits_par_piste):
        from types import SimpleNamespace

        return [SimpleNamespace(credits=list(cs), artist=None) for cs in credits_par_piste]

    def test_le_plus_credite_garde_la_cle_l_autre_est_separe(self):
        from src.utils.credit_normalize import cle_du_credit, cles_des_homonymes

        proof_fra = _c("Proof (FRA)", gid=181338)
        proof_us = _c("Proof", gid=1333)
        sans_id = _c("Proof", source="discogs")
        pistes = self._pistes([proof_fra], [proof_fra], [proof_us, sans_id])
        homonymes = cles_des_homonymes(pistes)
        assert homonymes == {("proof", 1333): "proof~1333"}
        assert cle_du_credit(proof_fra, homonymes) == "proof"
        assert cle_du_credit(proof_us, homonymes) == "proof~1333"
        assert cle_du_credit(sans_id, homonymes) == "proof"

    def test_un_seul_id_rien_ne_change(self):
        from src.utils.credit_normalize import cles_des_homonymes

        assert cles_des_homonymes(self._pistes([_c("Lucci’ (FRA)", gid=PRODUCTEUR)])) == {}

    def test_l_homonyme_separe_ne_fond_pas_la_cle_de_l_autre(self):
        """Les graphies du rappeur (« Lucci (LTF) » = « Lucci » d'une autre
        source sur sa ligne) ne fondent pas la clé que garde le producteur."""
        from src.utils.credit_normalize import cles_fondues

        rappeur = _c("Lucci (LTF)", CreditRole.WRITER, gid=RAPPEUR)
        rappeur.graphies = {"discogs": "Lucky Lucci"}
        rappeur.confirmations = frozenset({"discogs"})
        prod = _c("Lucci (LTF)", gid=PRODUCTEUR)
        pistes = self._pistes([prod], [prod], [rappeur])
        assert cles_fondues(pistes) == {}
