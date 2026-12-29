"""Les graphies d'une même personne décidées à la main (`data/corrections/graphies.json`,
2026-12-14) : le juge des graphies les lit, la décision vaut à l'écriture, dans
l'audit `credit_doublon`, dans un refus et dans le graphe du studio."""

import json

import pytest
from sqlalchemy import text

from scripts import appliquer_graphies_personnes as script
from src.models import Artist, Track
from src.models.track import Credit, CreditRole
from src.services import audit as au
from src.utils import graphies_personnes as gp
from src.utils.credit_normalize import (
    cle_de_doublon,
    cles_fondues,
    credits_youtube_en_double,
    graphies_a_fondre,
)
from src.utils.credit_sources import fondre_graphies, retirer_source
from src.utils.fichiers_json import MemoireIllisible

DECISIONS = {
    "personnes": [
        {"garder": "Shiruken Music", "autres": ["Shiruken"], "roles": None},
        {"garder": "DKZ Record", "autres": ["Dkz Records"], "roles": None},
        {"garder": "Ruff Ryders", "autres": ["Ruff Ryders Ent"], "roles": ["Label"]},
        {
            "garder": "Vaz Studio",
            "autres": ["Vaz"],
            "sources": ["youtube_clip", "youtube_topic"],
            "artistes": ["Django"],
        },
    ]
}


@pytest.fixture
def decisions(tmp_path, monkeypatch):
    chemin = tmp_path / "graphies.json"
    chemin.write_text(json.dumps(DECISIONS), encoding="utf-8")
    monkeypatch.setattr(gp, "FICHIER", chemin)
    gp.recharger()
    yield chemin
    gp.recharger()


def _c(nom, source, role=CreditRole.PRODUCER, **k):
    return Credit(name=nom, role=role, source=source, **k)


def _lignes(dm, track_id):
    with dm.engine.connect() as conn:
        return [
            tuple(r)
            for r in conn.execute(
                text(
                    "SELECT name, role, source, confirme_par, graphies FROM credits "
                    "WHERE track_id = :t ORDER BY name, role"
                ),
                {"t": track_id},
            )
        ]


def _fiche(dm, credits=(), titre="Arès"):
    a = Artist(name="Django")
    a.id = dm.save_artist(a)
    t = Track(title=titre, artist=a)
    t.credits = list(credits)
    dm.save_track(t)
    return t


class TestFichier:
    def test_aller_retour(self, decisions):
        gp.ajouter("Al’Tarba", ["Al Tarba Beats"], motif="test", decide_le="2026-12-14")
        relu = {p.garder: p for p in gp.lire()}
        assert relu["Al’Tarba"].autres == ("Al Tarba Beats",)
        assert relu["Al’Tarba"].motif == "test"
        assert relu["Ruff Ryders"].roles == frozenset({"Label"})
        assert relu["Vaz Studio"].sources == frozenset({"youtube_clip", "youtube_topic"})
        assert relu["Vaz Studio"].artistes == frozenset({"Django"})
        # Une seconde écriture ne change rien (forme stable, triée).
        avant = decisions.read_text(encoding="utf-8")
        gp.ecrire(gp.lire())
        assert decisions.read_text(encoding="utf-8") == avant
        # Le juge voit l'ajout sans relance du processus.
        assert cle_de_doublon("Al Tarba Beats") == cle_de_doublon("Al’Tarba")

    def test_un_fichier_illisible_n_est_jamais_reecrit(self, decisions):
        decisions.write_text("{pas du json", encoding="utf-8")
        with pytest.raises(MemoireIllisible):
            gp.ajouter("X", ["Y"])
        assert decisions.read_text(encoding="utf-8") == "{pas du json"
        # Le juge retombe sur ses seules lettres.
        gp.recharger()
        assert cle_de_doublon("Shiruken") == "shiruken"

    def test_une_graphie_dans_deux_entrees_est_refusee(self, decisions):
        with pytest.raises(gp.EntreeInvalide):
            gp.ajouter("Shiruken Prod", ["Shiruken"])

    def test_le_fichier_du_depot_se_lit(self, monkeypatch):
        # Le fichier versionné : lisible, et ses trois premières décisions.
        gp.recharger()
        gardees = {p.garder for p in gp.lire(gp.FICHIER)}
        assert {"Shiruken Music", "DKZ Record", "Vaz Studio"} <= gardees


class TestJuge:
    def test_meme_cle_et_portee_par_role(self, decisions):
        assert cle_de_doublon("Shiruken") == cle_de_doublon("Shiruken Music")
        assert cle_de_doublon("Dkz Records") == cle_de_doublon("DKZ Record")
        assert cle_de_doublon("Ruff Ryders Ent", "Label") == cle_de_doublon("Ruff Ryders")
        assert cle_de_doublon("Ruff Ryders Ent", "Producer") == "ruffrydersent"

    def test_portee_par_source_et_par_artiste(self, decisions):
        vaz = cle_de_doublon("Vaz Studio")
        assert cle_de_doublon("Vaz", None, "youtube_clip", "Django") == vaz
        # Une page Genius qui dit « Vaz » : pas forcément le même.
        assert cle_de_doublon("Vaz", None, "genius", "Django") == "vaz"
        # Chez un autre artiste, ou sans artiste connu : rien.
        assert cle_de_doublon("Vaz", None, "youtube_clip", "Booba") == "vaz"
        assert cle_de_doublon("Vaz", None, "youtube_clip") == "vaz"
        # La graphie gardée garde sa clé partout.
        assert cle_de_doublon("Vaz Studio", None, "genius", "Booba") == vaz

    def test_fondus_a_la_graphie_gardee_meme_si_la_page_dit_l_autre(self, decisions):
        out = fondre_graphies([_c("DKZ Record", "discogs"), _c("Dkz Records", "genius")])
        assert [(c.name, c.source, c.sources, c.graphies) for c in out] == [
            (
                "DKZ Record",
                "discogs",
                {"discogs", "genius"},
                {"genius": "Dkz Records"},
            )
        ]

    def test_une_ligne_seule_prend_la_graphie_gardee(self, decisions):
        mix = CreditRole("Mixing Engineer")
        (c,) = fondre_graphies([_c("Vaz", "youtube_clip", role=mix)], "Django")
        assert (c.name, c.graphies) == ("Vaz Studio", {"youtube_clip": "Vaz"})
        # Hors de la portée de l'entrée, rien ne change.
        (c,) = fondre_graphies([_c("Vaz", "genius", role=mix)], "Django")
        assert c.name == "Vaz"
        (c,) = fondre_graphies([_c("Vaz", "youtube_clip", role=mix)], "Booba")
        assert c.name == "Vaz"
        (c,) = fondre_graphies([_c("Ruff Ryders Ent", "genius", role=CreditRole.PRODUCER)])
        assert c.name == "Ruff Ryders Ent"

    def test_la_ligne_youtube_se_fond_dans_la_page_chez_l_artiste(self, decisions):
        mix = CreditRole("Mixing Engineer")
        credits = [_c("Vaz Studio", "genius", role=mix), _c("Vaz", "youtube_clip", role=mix)]
        assert [c.name for c in credits_youtube_en_double(credits, "Django")] == ["Vaz"]
        assert credits_youtube_en_double(credits, "Booba") == []
        (c,) = fondre_graphies(credits, "Django")
        assert (c.name, c.sources) == ("Vaz Studio", {"genius", "youtube_clip"})

    def test_le_nom_de_la_source_revient_si_elle_porte_seule(self, decisions):
        c = _c("Shiruken Music", "genius", confirmations=frozenset({"youtube_clip"}))
        c.graphies = {"youtube_clip": "Shiruken"}
        (reste,) = retirer_source([c], "genius")
        assert reste.name == "Shiruken"
        (refait,) = fondre_graphies([reste])
        assert (refait.name, refait.graphies) == ("Shiruken Music", {"youtube_clip": "Shiruken"})

    def test_youtube_en_double(self, decisions):
        credits = [_c("Shiruken Music", "genius"), _c("Shiruken", "youtube_clip")]
        assert [c.name for c in credits_youtube_en_double(credits)] == ["Shiruken"]

    def test_une_source_qui_donne_les_deux_noms_est_fondue_par_la_decision(self, decisions):
        credits = [_c("Shiruken", "genius"), _c("Shiruken Music", "genius")]
        assert [(g.name, [p.name for p in ps]) for g, ps in graphies_a_fondre(credits)] == [
            ("Shiruken Music", ["Shiruken"])
        ]

    def test_le_studio_fond_sur_deux_morceaux_differents(self, decisions):
        class A:
            def __init__(self, name):
                self.name = name

        class T:
            def __init__(self, credits, artiste="Django"):
                self.credits = credits
                self.artist = A(artiste)

        tracks = [
            T([_c("Shiruken", "youtube_clip")]),
            T([_c("Shiruken", "youtube_clip")]),
            T([_c("Shiruken Music", "genius")]),
        ]
        assert cles_fondues(tracks) == {"shiruken": "shiruken music"}
        # Sans aucune des graphies dans les morceaux, rien n'est rendu.
        assert cles_fondues([T([_c("Autre", "genius")])]) == {}
        # Une décision limitée ne prouve rien hors de sa portée.
        vaz = [T([_c("Vaz", "genius")]), T([_c("Vaz Studio", "genius")])]
        assert cles_fondues(vaz) == {}
        vaz.append(T([_c("Vaz", "youtube_clip")]))
        assert cles_fondues(vaz) == {"vaz": "vaz studio"}
        assert cles_fondues([T([_c("Vaz", "youtube_clip")], "Booba")]) == {}


class TestEcriture:
    def test_une_source_future_se_fond(self, decisions, data_manager):
        t = _fiche(data_manager, credits=[_c("Shiruken Music", "genius")])
        relu = data_manager.get_artist_tracks(t.artist.id)[0]
        relu.add_credit(_c("Shiruken", "discogs"))
        data_manager.save_track(relu)
        assert _lignes(data_manager, t.id) == [
            ("Shiruken Music", "Producer", "genius", "discogs", '{"discogs": "Shiruken"}')
        ]

    def test_une_ligne_seule_s_ecrit_a_la_graphie_gardee(self, decisions, data_manager):
        mix = CreditRole("Mixing Engineer")
        t = _fiche(data_manager, credits=[_c("Vaz", "youtube_clip", mix), _c("Vaz", "genius", mix)])
        assert _lignes(data_manager, t.id) == [
            ("Vaz", "Mixing Engineer", "genius", None, None),
            ("Vaz Studio", "Mixing Engineer", "youtube_clip", None, '{"youtube_clip": "Vaz"}'),
        ]

    def test_refuser_la_graphie_gardee_refuse_toutes_les_graphies(self, decisions, data_manager):
        from src.utils.corrections_fiches import memoriser_credit_refuse

        t = _fiche(data_manager, credits=[_c("Shiruken Music", "genius")])
        memoriser_credit_refuse(t, "Shiruken Music", "Producer")
        relu = data_manager.get_artist_tracks(t.artist.id)[0]
        relu.add_credit(_c("Shiruken", "discogs"))
        data_manager.save_track(relu)
        assert _lignes(data_manager, t.id) == []

    def test_refuser_une_autre_graphie_garde_la_personne(self, decisions, data_manager):
        """« Shiruken » refusé comme doublon emportait « Shiruken Music » de
        « Sobre », et « Dkz Records » le label de 13 fiches (2026-12-29)."""
        from src.utils.corrections_fiches import memoriser_credit_refuse

        t = _fiche(data_manager, credits=[_c("Shiruken Music", "genius")])
        memoriser_credit_refuse(t, "Shiruken", "Producer")
        assert data_manager.forget_credit(t.id, "Shiruken", "Producer") == 0
        relu = data_manager.get_artist_tracks(t.artist.id)[0]
        relu.add_credit(_c("Shiruken", "discogs"))
        data_manager.save_track(relu)
        assert _lignes(data_manager, t.id) == [
            ("Shiruken Music", "Producer", "genius", "discogs", '{"discogs": "Shiruken"}')
        ]

    def test_retirer_une_autre_graphie_ne_retire_que_ses_lignes(self, decisions, data_manager):
        t = _fiche(data_manager, credits=[_c("Shiruken Music", "genius")])
        with data_manager.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO credits (track_id, name, role, source) "
                    "VALUES (:t, 'Shiruken', 'Producer', 'discogs')"
                ),
                {"t": t.id},
            )
        assert data_manager.forget_credit(t.id, "Shiruken", "Producer") == 1
        assert [x[0] for x in _lignes(data_manager, t.id)] == ["Shiruken Music"]


class TestRattrapage:
    def _inserer(self, dm, t, lignes):
        with dm.engine.begin() as conn:
            for n, role, s in lignes:
                conn.execute(
                    text(
                        "INSERT INTO credits (track_id, name, role, source) "
                        "VALUES (:t, :n, :r, :s)"
                    ),
                    {"t": t.id, "n": n, "r": role, "s": s},
                )

    def test_a_blanc_puis_applique_et_audit(self, decisions, data_manager, capsys):
        t = _fiche(data_manager)
        self._inserer(
            data_manager,
            t,
            [
                ("Shiruken Music", "Producer", "genius"),
                ("Shiruken", "Producer", "discogs"),
                ("Vaz", "Mixing Engineer", "youtube_clip"),
            ],
        )

        def cas():
            rapport = au.auditer(data_manager, revue=False)
            return [c for c in rapport.cas if c.famille in ("credit_doublon", "credit_graphie")]

        assert [c.famille for c in cas()] == ["credit_doublon"]
        changes = data_manager.fiches_aux_graphies_decidees()
        assert sorted(changes[t.id]) == [
            (("Shiruken", "Producer", None, "discogs"), None),
            (("Vaz", "Mixing Engineer", None, "youtube_clip"), "Vaz Studio"),
        ]
        base = data_manager.db_path
        assert script.main(["--base", str(base)]) == 0
        assert len(_lignes(data_manager, t.id)) == 3  # à blanc : rien d'écrit
        assert script.main(["--base", str(base), "--apply"]) == 0
        assert _lignes(data_manager, t.id) == [
            ("Shiruken Music", "Producer", "genius", "discogs", '{"discogs": "Shiruken"}'),
            ("Vaz Studio", "Mixing Engineer", "youtube_clip", None, '{"youtube_clip": "Vaz"}'),
        ]
        assert data_manager.fiches_aux_graphies_decidees() == {}
        assert cas() == []
