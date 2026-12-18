"""Deux profils Genius d'une même personne (décision utilisateur 2026-12-18).

Les cinq paires vues ce jour-là : « Leoh » / « Leoh (FRA) », « Wolf » / « Wolf
(Producer) », « Loko » / « Loko (Producer) », « Gash (FRA) » / « Gash
(Producer) » — une personne ; « SLOAN (Producer) » / « Sloan » — deux.
"""

import sqlite3

import pytest

from src.models.track import Credit, CreditRole
from src.utils import profils_genius as pg
from src.utils.credit_normalize import cles_des_homonymes, credits_sous_deux_graphies


def _p(gid, nom, comptes=(), autres=(), photo=True):
    return pg.Profil(gid, nom, tuple(autres), frozenset(comptes), photo, False)


class TestJuge:
    def test_cocredites_sur_une_meme_page_deux_personnes(self):
        v = pg.juger_paire(_p(1, "A"), _p(2, "A"), pg.Contexte(meme_page=True))
        assert v.verdict == pg.DEUX and v.preuve == "meme_page"

    def test_un_meme_compte_suffit(self):
        v = pg.juger_paire(
            _p(1, "Leoh", {("instagram", "leoh")}),
            _p(2, "Leoh (FRA)", {("instagram", "leoh"), ("twitter", "x")}),
            pg.Contexte(),
        )
        assert v.verdict == pg.MEME and v.preuve == "compte"

    def test_le_nom_de_l_un_parmi_les_autres_noms_de_l_autre(self):
        v = pg.juger_paire(
            _p(1, "Wolf", autres=["Wolf (Producer)"]), _p(2, "Wolf (Producer)"), pg.Contexte()
        )
        assert v.verdict == pg.MEME and v.preuve == "autre_nom"

    def test_le_nom_nu_parmi_les_autres_noms_ne_prouve_rien(self):
        """« Proof (FRA) » donne « Proof » parmi ses autres noms : c'est aussi le
        nom du Proof de D12."""
        v = pg.juger_paire(
            _p(1333, "Proof"), _p(181338, "Proof (FRA)", autres=["Proof"]), pg.Contexte()
        )
        assert v.verdict == pg.INDECIDABLE

    def test_suffixes_de_pays_differents_deux_personnes(self):
        ctx = pg.Contexte(
            familles_communes=frozenset({"ecriture"}), principaux_communs=frozenset({"Lunatic"})
        )
        v = pg.juger_paire(_p(1806, "Ali (FRA)"), _p(181590, "Ali (CHE)"), ctx)
        assert v.verdict == pg.DEUX and v.preuve == "suffixes"

    def test_des_comptes_differents_deux_personnes(self):
        """Sloan : bagboisloan (Eric Sloan Jr.) contre sloanmusic (un groupe)."""
        v = pg.juger_paire(
            _p(1, "SLOAN (Producer)", {("instagram", "bagboisloan")}),
            _p(2, "Sloan", {("instagram", "sloanmusic")}),
            pg.Contexte(familles_communes=frozenset({"production"}), principaux_communs={"X"}),
        )
        assert v.verdict == pg.DEUX and v.preuve == "comptes"

    def test_meme_role_et_principal_commun(self):
        ctx = pg.Contexte(
            familles_communes=frozenset({"production"}),
            principaux_communs=frozenset({"A2H"}),
        )
        v = pg.juger_paire(_p(1, "Leoh"), _p(2, "Leoh (FRA)", photo=False), ctx)
        assert v.verdict == pg.MEME and v.preuve == "contexte"
        assert v.indices == ("profil vide : Leoh (FRA) (2)",)

    def test_meme_role_et_formation(self):
        ctx = pg.Contexte(
            familles_communes=frozenset({"production"}), formation="Souffrance / L'uZine"
        )
        assert pg.juger_paire(_p(1, "Gash (FRA)"), _p(2, "Gash"), ctx).verdict == pg.MEME

    def test_sans_preuve_indecidable(self):
        ctx = pg.Contexte(principaux_communs=frozenset({"A2H"}))  # rôles différents
        assert pg.juger_paire(_p(1, "A"), _p(2, "A"), ctx).verdict == pg.INDECIDABLE

    def test_profil_de_la_reponse_api(self):
        p = pg.profil_de(
            {
                "id": 7,
                "name": "Loko",
                "instagram_name": "@Loko",
                "twitter_name": "",
                "alternate_names": ["Loko Beats"],
                "image_url": "https://assets.genius.com/images/default_avatar_300.png",
                "description": {"plain": "?"},
            }
        )
        assert p.comptes == {("instagram", "loko")} and p.autres_noms == ("Loko Beats",)
        assert not p.a_une_photo and not p.a_une_description


@pytest.fixture
def base():
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
        CREATE TABLE artists (id INTEGER PRIMARY KEY, name TEXT, genius_id INTEGER);
        CREATE TABLE tracks (id INTEGER PRIMARY KEY, artist_id INTEGER, genius_id INTEGER,
                             primary_artist_name TEXT);
        CREATE TABLE credits (id INTEGER PRIMARY KEY, track_id INTEGER, name TEXT, role TEXT,
                              genius_artist_id INTEGER);
        CREATE TABLE artist_relations (artist_id INTEGER, related_name TEXT, kind TEXT,
                                       status TEXT);
        INSERT INTO artists VALUES (1, 'Souffrance', 10), (2, 'A2H', 20);
        INSERT INTO artist_relations VALUES (1, 'L''uZine', 'member_of', 'confirmed');
        INSERT INTO tracks VALUES (1, 1, 100, 'Souffrance'), (2, 1, 101, 'L''uZine'),
                                  (3, 2, 102, 'A2H'), (4, 2, 103, 'A2H');
        INSERT INTO credits VALUES (1, 1, 'Gash (FRA)', 'Producer', 501),
                                   (2, 2, 'Gash (Producer)', 'Producer', 502),
                                   (3, 3, 'Leoh', 'Producer', 601),
                                   (4, 4, 'Leoh (FRA)', 'Producer', 602),
                                   (5, 3, 'Omen', 'Producer', 701),
                                   (6, 3, 'Omen (Producer)', 'Writer', 702);
        """)
    yield conn
    conn.close()


class TestContexteDeLaBase:
    def test_formation_qui_relie_le_membre_et_son_groupe(self, base):
        ctx = pg.contexte_de_la_base(base, 501, 502)
        assert ctx.formation and "uZine" in ctx.formation
        assert ctx.familles_communes == {"production"} and not ctx.meme_page

    def test_principal_commun(self, base):
        assert pg.contexte_de_la_base(base, 601, 602).principaux_communs == {"A2H"}

    def test_meme_page(self, base):
        assert pg.contexte_de_la_base(base, 701, 702).meme_page

    def test_paires_candidates(self, base):
        paires = {(a, b) for a, b, _ in pg.paires_candidates(base)}
        assert paires == {(501, 502), (601, 602), (701, 702)}
        assert {(a, b) for a, b, _ in pg.paires_candidates(base, 2)} == {(601, 602), (701, 702)}


class TestDecisions:
    def test_meme_personne_reunit_les_id_pour_les_juges(self):
        pg.decider(602, 601, pg.MEME, noms=("Leoh", "Leoh (FRA)"))
        assert pg.canonique(602) == 601 and pg.canonique(601) == 601
        a = Credit(name="Leoh", role=CreditRole.PRODUCER, source="genius", genius_artist_id=601)
        b = Credit(name="Leoh (FRA)", role=CreditRole.PRODUCER, source="discogs")
        b.genius_artist_id = 602
        assert credits_sous_deux_graphies([a, b]) == [[a, b]]

        class _T:
            credits = [a, b]

        assert cles_des_homonymes([_T()]) == {}

    def test_une_regle_ne_remplace_pas_une_decision_humaine(self):
        pg.decider(1, 2, pg.DEUX)
        assert pg.decider(1, 2, pg.MEME, origine="regle:contexte") is None
        assert pg.decision_de(2, 1).verdict == pg.DEUX

    def test_oublier_retablit(self):
        pg.decider(1, 2, pg.MEME)
        assert pg.canonique(2) == 1
        assert pg.oublier(1, 2)
        assert pg.canonique(2) == 2

    def test_paire_decidee_n_est_plus_candidate(self, base):
        pg.decider(601, 602, pg.MEME)
        assert (601, 602) not in {(a, b) for a, b, _ in pg.paires_candidates(base)}


class TestPanneau:
    def test_le_detecteur_rend_l_indecidable_avec_le_contexte(self):
        from src.services import revue

        ctx = revue.Contexte(disco=[])
        ctx.profils_a_trancher = [
            {
                "ids": [1, 2],
                "noms": ["Hal (FRA)", "Hal"],
                "motif": "aucune preuve",
                "profil_non_lu": False,
            },
            {"ids": [3, 4], "noms": ["X", "X (FRA)"], "motif": "non lu", "profil_non_lu": True},
        ]
        cas = revue.detecter(ctx, detecteurs=(), detecteurs_artiste=revue.DETECTEURS_ARTISTE)
        par_nature = {c.morceau: c.nature for c in cas if c.detecteur == "profils_genius"}
        assert par_nature == {
            "Hal (FRA) (1) / Hal (2)": revue.DECISION,
            "X (3) / X (FRA) (4)": revue.RUN,
        }

    def test_l_action_ecrit_la_decision_humaine(self):
        from src.services import revue, revue_actions

        cas = revue.Cas(
            "profils_genius",
            None,
            "Hal (FRA) (1) / Hal (2)",
            "…",
            preuves={"ids": [1, 2], "noms": ["Hal (FRA)", "Hal"], "kind": "1|2"},
        )
        [meme, _deux] = revue_actions.actions_pour(cas)
        meme.executer(None, cas)
        d = pg.decision_de(1, 2)
        assert d.verdict == pg.MEME and d.origine == pg.HUMAIN
