"""Certifs d'ALBUM portées par le PROJET (e72, décisions utilisateur 2026-12-07/08).

Cas de contrôle de l'étude sur copie : la fiche hérite du projet qui la contient,
une démo hors du disque ne prend rien, un single-titre ou une édition contenue
laisse la certif au vrai disque (G1, G3), le disque d'un autre ne certifie que la
fiche PROD (hôte), la certif signée prouve le disque au crédit vide."""

import json
import re

import pandas as pd
import pytest
from sqlalchemy import text

from src.models import Artist, Track
from src.utils import certifs_projets as cp
from src.utils.cert_matcher import CertMatcher
from src.utils.cert_normalize import normalize_text
from src.utils.regles_a_rejouer import A_REJOUER


def _matcher(lignes):
    """Un vrai `CertMatcher` sur un magasin fabriqué (aucun CSV lu)."""
    m = CertMatcher.__new__(CertMatcher)
    m._norm = normalize_text
    m._cache_artiste = {}
    rows = []
    for artiste, titre, cat, niveau, date, corps in lignes:
        rows.append(
            {
                "artist_clean": normalize_text(artiste),
                "title_clean": normalize_text(titre),
                "cat": cat,
                "level": niveau,
                "date": date,
                "country": "FR" if corps == "SNEP" else "US",
                "body": corps,
                "flag": "",
                "artist_name": artiste,
                "title": titre,
                "release_date": "",
                "publisher": "",
                "detail_url": "",
            }
        )
    m.df = pd.DataFrame(rows)
    return m


def _ed(rid, pid, titre, credit=None, scope="own", hote=None):
    return cp.EditionDuProjet(rid, pid, titre, credit, scope, hote)


def _donnees(nom, editions, pistes, natures=None, **k):
    titres = {}
    for e in editions:
        titres.setdefault(e.projet_id, e.titre)
    return cp.DonneesArtiste(
        nom=nom,
        editions=editions,
        titres=titres,
        natures=natures or {},
        pistes={p: set(f) for p, f in pistes.items()},
        **k,
    )


def _titres(out, pid, hote=False):
    return sorted(k[1] for k in (out.hote if hote else out.propres).get(pid, {}))


class TestTitre:
    @pytest.mark.parametrize(
        ("certif", "attendu"),
        [
            ("JERMAINE DUPRI PRESENTS - LIFE IN 1472", "LIFE IN 1472"),
            ("MUSIC FROM AND INSPIRED BY THE MOTION PICTURE 8 MILE", "8 MILE"),
            ("BLACK PANTHER THE ALBUM MUSIC FROM AND INSPIRED BY", "BLACK PANTHER THE ALBUM"),
        ],
    )
    def test_lectures_sans_prefixe_ni_formule(self, certif, attendu):
        assert attendu in cp.titres_de_la_certif(certif)

    def test_le_titre_brut_reste_la_premiere_lecture(self):
        assert cp.titres_de_la_certif("NI") == ["NI"]

    def test_contenir_le_nom_ne_suffit_pas(self):
        # « Song Machine » prenait *Season One – Strange Timez* (repli « contient »).
        assert not cp.meme_titre(
            normalize_text, "Song Machine Episode 3", "SONG MACHINE SEASON ONE STRANGE TIMEZ"
        )

    def test_marqueur_d_edition(self):
        assert cp.meme_titre(normalize_text, "Stankonia (25th Anniversary)", "STANKONIA")


class TestRapprocher:
    def test_le_projet_de_l_artiste_porte_la_certif(self):
        m = _matcher([("ORELSAN", "PERDU D'AVANCE", "album", "Platine", "2015-01-01", "SNEP")])
        d = _donnees("OrelSan", [_ed(1, 10, "Perdu d’avance")], {10: [1, 2]})
        out = cp.rapprocher(m, d)
        assert _titres(out, 10) == ["PERDU D'AVANCE"]
        assert out.preuves[10][next(iter(out.propres[10]))] == "edition"

    def test_le_disque_d_un_autre_porte_la_certif_de_l_hote(self):
        m = _matcher([("RIHANNA", "ANTI", "album", "Platinum", "2016-01-01", "RIAA")])
        d = _donnees(
            "Travis Scott", [_ed(1, 10, "ANTI", credit="Rihanna", scope="appearance")], {10: [5]}
        )
        out = cp.rapprocher(m, d)
        assert _titres(out, 10) == [] and _titres(out, 10, hote=True) == ["ANTI"]

    def test_l_hote_presente_par_un_autre(self):
        # *Diplomatic Immunity* : « CAM'RON PRESENTS THE DIPLOMATS », hôte The Diplomats.
        m = _matcher(
            [
                (
                    "CAM'RON PRESENTS THE DIPLOMATS",
                    "DIPLOMATIC IMMUNITY",
                    "album",
                    "Gold",
                    "2003",
                    "RIAA",
                )
            ]
        )
        d = _donnees(
            "Kanye West",
            [_ed(1, 10, "Diplomatic Immunity", scope="appearance", hote="The Diplomats")],
            {10: [7]},
        )
        assert _titres(cp.rapprocher(m, d), 10, hote=True) == ["DIPLOMATIC IMMUNITY"]

    # Repris de l'ancienne pose par fiche (`TestPoseRattrapee`, 2026-11-16/18),
    # retirée le 2026-12-08 : la pose par projet garde ces trois rattrapages.
    def test_certif_d_album_sous_un_alias(self):
        """« GAME » (alias confirmé de The Game)."""
        m = _matcher([("GAME", "THE DOCUMENTARY", "album", "Gold", "2005-01-01", "BPI")])
        d = _donnees("The Game", [_ed(1, 10, "The Documentary")], {10: [1]}, alias=("Game",))
        assert _titres(cp.rapprocher(m, d), 10) == ["THE DOCUMENTARY"]

    def test_certif_d_album_d_un_groupe_chez_le_membre(self):
        """Un GROUPE apporte tous ses morceaux : House of Pain chez Everlast."""
        m = _matcher([("HOUSE OF PAIN", "HOUSE OF PAIN", "album", "Platinum", "1992", "RIAA")])
        d = _donnees(
            "Everlast",
            [_ed(1, 10, "House of Pain", credit="House of Pain", scope="appearance")],
            {10: [1]},
            groupes=("House of Pain",),
            formations=("House of Pain",),
        )
        assert _titres(cp.rapprocher(m, d), 10) == ["HOUSE OF PAIN"]

    def test_pas_la_certif_d_album_d_un_collectif(self):
        """Un COLLECTIF n'apporte que les morceaux où le membre est présent :
        son album n'est pas celui du membre (seulement celui de l'hôte)."""
        m = _matcher([("LA CONFRERIE", "DISQUE DU COLLECTIF", "album", "Or", "2020", "SNEP")])
        d = _donnees(
            "PLK",
            [_ed(1, 10, "Disque du collectif", credit="La Confrérie", scope="appearance")],
            {10: [1]},
            formations=("La Confrérie",),
        )
        out = cp.rapprocher(m, d)
        assert _titres(out, 10) == [] and _titres(out, 10, hote=True) == ["DISQUE DU COLLECTIF"]

    def test_album_coupe_par_la_source(self):
        """« TANT QUON EST LA » : l'apostrophe coupée par la source."""
        m = _matcher([("HUGO TSR", "TANT QUON EST LA", "album", "Or", "2020-01-01", "SNEP")])
        d = _donnees("Hugo TSR", [_ed(1, 10, "Tant qu'on est là")], {10: [1]})
        assert _titres(cp.rapprocher(m, d), 10) == ["TANT QUON EST LA"]

    def test_la_certif_signee_prouve_le_disque_au_credit_vide(self):
        m = _matcher([("LUNATIC", "MAUVAIS OEIL", "album", "Or", "2000-01-01", "SNEP")])
        d = _donnees(
            "Booba",
            [_ed(1, 10, "Mauvais œil", scope="appearance")],
            {10: [1]},
            groupes=("Lunatic",),
        )
        out = cp.rapprocher(m, d)
        assert _titres(out, 10) == ["MAUVAIS OEIL"]
        assert set(out.preuves[10].values()) == {"certif"}

    def test_g1_le_single_titre_laisse_la_certif_a_l_album(self):
        m = _matcher([("SCH", "A7", "album", "Platine", "2016-01-01", "SNEP")])
        d = _donnees(
            "SCH",
            [_ed(1, 10, "A7"), _ed(2, 20, "A7")],
            {10: range(1, 16), 20: [99]},
            natures={10: "album", 20: "single"},
        )
        out = cp.rapprocher(m, d)
        assert _titres(out, 10) == ["A7"] and _titres(out, 20) == []
        assert [g for _, _, g in out.retirees] == ["G1"]

    def test_g1_garde_l_ep_quand_aucun_album_ne_porte_la_certif(self):
        m = _matcher([("LAYLOW", ".RAW-Z", "album", "Or", "2020-01-01", "SNEP")])
        d = _donnees("Laylow", [_ed(1, 10, ".RAW-Z")], {10: range(1, 11)}, natures={10: "ep"})
        assert _titres(cp.rapprocher(m, d), 10) == [".RAW-Z"]

    def test_g3_l_edition_contenue_laisse_la_certif_au_disque(self):
        m = _matcher([("LOGIC", "EVERYBODY", "album", "Gold", "2017-01-01", "RIAA")])
        d = _donnees(
            "Logic",
            [_ed(1, 10, "Everybody"), _ed(2, 20, "Everybody (Deluxe Edition)")],
            {10: range(1, 14), 20: [3]},
        )
        out = cp.rapprocher(m, d)
        assert _titres(out, 10) == ["EVERYBODY"] and _titres(out, 20) == []
        assert [g for _, _, g in out.retirees] == ["G3"]

    def test_g3_garde_l_edition_qui_a_sa_propre_fiche(self):
        # *So Far Gone (EP)* : une fiche hors du disque, la certif reste.
        m = _matcher([("DRAKE", "SO FAR GONE", "album", "Platinum", "2009-01-01", "RIAA")])
        d = _donnees(
            "Drake",
            [_ed(1, 10, "So Far Gone"), _ed(2, 20, "So Far Gone (EP)")],
            {10: range(1, 19), 20: [1, 2, 50]},
        )
        out = cp.rapprocher(m, d)
        assert _titres(out, 20) == ["SO FAR GONE"]


class TestFiches:
    def test_heritage_union_des_projets_et_hote_pour_la_prod(self):
        out = cp.CertifsDesProjets(
            propres={10: {("SNEP", "A", "Or", "2020"): _entree("A")}, 20: {}},
            hote={20: {("RIAA", "B", "Gold", "2020"): _entree("B", corps="RIAA")}},
        )
        pistes = {10: {1, 2}, 20: {2, 3, 4}}
        rendu = cp.entrees_des_fiches(out, pistes, prod={4})
        assert [e["title"] for e in rendu[1]] == ["A"]
        assert [e["title"] for e in rendu[2]] == ["A"]
        assert rendu[3] == []
        assert [e["title"] for e in rendu[4]] == ["B"]
        assert 5 not in rendu  # hors de tout projet : aucune certif d'album


def _entree(titre, corps="SNEP"):
    return {
        "certification": "Or",
        "title": titre,
        "artist_name": "X",
        "category": "album",
        "certification_date": "2020-01-01",
        "release_date": "",
        "publisher": "",
        "detail_url": "",
        "country": "FR",
        "body": corps,
        "flag": "",
    }


def _sql(dm, sql, **p):
    with dm.engine.begin() as conn:
        conn.execute(text(sql), p)


def _val(dm, sql):
    with dm.engine.connect() as conn:
        return conn.execute(text(sql)).scalar()


class TestEnBase:
    def _base(self, dm):
        _sql(dm, "INSERT INTO artists (id, name) VALUES (1, 'SCH')")
        for i in (1, 2, 3):
            _sql(dm, "INSERT INTO tracks (id, title, artist_id) VALUES (:i, :t, 1)", i=i, t=f"T{i}")
        _sql(
            dm,
            "INSERT INTO releases (id, artist_id, title, identity_key, scope, record_type) "
            "VALUES (10, 1, 'A7', 'deezer:1', 'own', 'album')",
        )
        for i in (1, 2):
            _sql(dm, "INSERT INTO release_tracks (release_id, track_id) VALUES (10, :i)", i=i)
        dm.regrouper_projets(1)

    def test_pose_ecrit_le_projet_et_la_fiche_herite(self, data_manager):
        dm = data_manager
        self._base(dm)
        m = _matcher([("SCH", "A7", "album", "Platine", "2016-01-01", "SNEP")])
        artiste = Artist(name="SCH")
        artiste.id = 1
        fiches = dm.get_artist_tracks(1)
        for t in fiches:
            t.certs.needs_write = True
        assert cp.poser(dm, artiste, fiches, m) == 1
        par_id = {t.id: t for t in fiches}
        assert [e["title"] for e in par_id[1].certs.album_entries] == ["A7"]
        assert par_id[3].certs.album_entries == []
        (projet,) = dm.get_projets_for_artist(1)
        assert [e["title"] for e in projet["certifications"]] == ["A7"]
        # Autoritatif : reposer ne double rien.
        cp.poser(dm, artiste, fiches, m)
        assert _val(dm, "SELECT COUNT(*) FROM projet_certifications") == 1

    def test_a_blanc_rien_n_est_ecrit(self, data_manager):
        dm = data_manager
        self._base(dm)
        m = _matcher([("SCH", "A7", "album", "Platine", "2016-01-01", "SNEP")])
        artiste = Artist(name="SCH")
        artiste.id = 1
        fiches = dm.get_artist_tracks(1)
        for t in fiches:
            t.certs.needs_write = True
        cp.poser(dm, artiste, fiches, m, persister=False)
        assert _val(dm, "SELECT COUNT(*) FROM projet_certifications") == 0
        assert [e["title"] for e in fiches[0].certs.album_entries] == ["A7"]

    def test_le_projet_retire_au_regroupement_emporte_ses_certifs(self, data_manager):
        dm = data_manager
        self._base(dm)
        m = _matcher([("SCH", "A7", "album", "Platine", "2016-01-01", "SNEP")])
        artiste = Artist(name="SCH")
        artiste.id = 1
        cp.poser(dm, artiste, [], m)
        _sql(dm, "UPDATE releases SET status = 'refused' WHERE id = 10")
        dm.regrouper_projets(1)
        assert _val(dm, "SELECT COUNT(*) FROM projet_certifications") == 0

    def test_l_entree_est_au_format_colonne(self, data_manager):
        dm = data_manager
        self._base(dm)
        m = _matcher([("SCH", "A7", "album", "Platine", "2016-01-01", "SNEP")])
        artiste = Artist(name="SCH")
        artiste.id = 1
        cp.poser(dm, artiste, [Track(title="x")], m)
        entree = _val(dm, "SELECT entree FROM projet_certifications")
        assert json.loads(entree)["title"] == "A7"


class TestSortieDuDisque:
    """Une fiche qui quitte un disque rend sa certif d'album (Everlast « Put Your
    Lights On » gardait l'Or d'*Eat at Whitey's*, 2026-12-24)."""

    #: 10 et 11 : deux éditions d'« A7 » ; 20 : « Rooftop », certifié aussi.
    def _base(self, dm, *disques, deezer=None):
        _sql(dm, "INSERT INTO artists (id, name) VALUES (1, 'SCH')")
        _sql(
            dm,
            "INSERT INTO tracks (id, title, artist_id, deezer_id, album_certifications) "
            "VALUES (1, 'T1', 1, :d, :c)",
            d=deezer,
            c=json.dumps([_entree("A7"), _entree("ROOFTOP")]),
        )
        for projet, titre in ((100, "A7"), (200, "ROOFTOP")):
            _sql(
                dm,
                "INSERT INTO projets (id, artist_id, titre, created_at, updated_at) "
                "VALUES (:p, 1, :t, '2026-01-01', '2026-01-01')",
                p=projet,
                t=titre,
            )
            _sql(
                dm,
                "INSERT INTO projet_certifications (projet_id, artist_id, body, title, "
                "certification, certification_date, hote, entree, created_at) "
                "VALUES (:p, 1, 'SNEP', :t, 'Or', '2020-01-01', 0, '{}', '2026-01-01')",
                p=projet,
                t=titre,
            )
        for rid, projet, titre in ((10, 100, "A7"), (11, 100, "A7 (Deluxe)"), (20, 200, "Rooftop")):
            _sql(
                dm,
                "INSERT INTO releases (id, artist_id, title, identity_key, scope, projet_id) "
                "VALUES (:r, 1, :t, :k, 'own', :p)",
                r=rid,
                t=titre,
                k=f"x:{rid}",
                p=projet,
            )
        for rid in disques:
            _sql(
                dm,
                "INSERT INTO release_tracks (id, release_id, track_id) VALUES (:r, :r, 1)",
                r=rid,
            )

    @staticmethod
    def _certifs(dm):
        brut = _val(dm, "SELECT album_certifications FROM tracks WHERE id = 1")
        return [e["title"] for e in json.loads(brut)]

    def test_la_certif_du_disque_quitte_part(self, data_manager):
        self._base(data_manager, 10, 20)
        assert data_manager.unlink_track_from_release(10, 1) == "removed"
        assert self._certifs(data_manager) == ["ROOFTOP"]

    def test_une_autre_edition_du_disque_la_garde(self, data_manager):
        self._base(data_manager, 10, 11, 20)
        assert data_manager.unlink_track_from_release(10, 1) == "removed"
        assert self._certifs(data_manager) == ["A7", "ROOFTOP"]

    def test_un_lien_garde_ne_retire_rien(self, data_manager):
        """L'album repère refusé sans remplacement : rien ne bouge."""
        self._base(data_manager, 10, 20)
        _sql(data_manager, "UPDATE tracks SET album = 'A7' WHERE id = 1")
        assert data_manager.unlink_track_from_release(10, 1) == "needs_replacement"
        assert self._certifs(data_manager) == ["A7", "ROOFTOP"]

    def test_le_retrait_d_un_id_deezer_la_retire_aussi(self, data_manager):
        self._base(data_manager, 10, 20, deezer=77)
        _sql(
            data_manager,
            "INSERT INTO release_track_sources (release_track_id, source, matched_by, external_track_id) "
            "VALUES (10, 'deezer', 'deezer_id', '77')",
        )
        rapport = data_manager.clear_track_deezer_id(1)
        assert rapport["liens_parution_retires"] == 1
        assert self._certifs(data_manager) == ["ROOFTOP"]


def test_toute_suppression_d_un_lien_rend_ses_certifs():
    """Garde : qui retire UN lien de parution appelle la règle. Exceptés la purge
    d'une fiche ou d'un artiste, et les fusions (le lien passe à la gardée)."""
    from pathlib import Path

    racine = Path(cp.__file__).resolve().parent
    exceptes = {"artist_repository.py", "fusion.py", "track_repository.py"}
    for chemin in racine.rglob("*.py"):
        if chemin.name in exceptes:
            continue
        texte = chemin.read_text(encoding="utf-8")
        retraits = texte.count("DELETE FROM release_tracks WHERE")
        if chemin.name == "parutions.py":
            retraits -= 1  # deux parutions réunies : le lien passe à la gardée
        appels = len(re.findall(r"^ +retirer_celles_du_disque_quitte\(", texte, re.M))
        assert appels == retraits, chemin.name


class TestRegroupementDeLHote:
    """La page d'un membre reprend le regroupement du groupe (décision 2026-12-08)."""

    def _base(
        self,
        dm,
        *,
        hote_en_base=True,
        titre_a="Stankonia",
        titre_b="Stankonia (25th Anniversary)",
        hote_deja_cree=False,
    ):
        _sql(dm, "INSERT INTO artists (id, name) VALUES (1, 'André 3000')")
        if hote_en_base and not hote_deja_cree:
            _sql(dm, "INSERT INTO artists (id, name) VALUES (2, 'Outkast')")
        for i in range(1, 30):
            _sql(dm, "INSERT INTO tracks (id, title, artist_id) VALUES (:i, :t, 1)", i=i, t=f"T{i}")
        parutions = [
            (10, 1, titre_a, "deezer:1", "appearance", "Outkast"),
            (11, 1, titre_b, "deezer:2", "appearance", "Outkast"),
        ]
        if hote_en_base:
            parutions += [
                (20, 2, "Stankonia", "deezer:3", "own", "Outkast"),
                (21, 2, "Stankonia (25th Anniversary)", "deezer:4", "own", "Outkast"),
            ]
        for rid, aid, titre, cle, scope, credit in parutions:
            _sql(
                dm,
                "INSERT INTO releases (id, artist_id, title, identity_key, scope, record_type, "
                "credited_artist_name) VALUES (:r, :a, :t, :k, :s, 'album', :c)",
                r=rid,
                a=aid,
                t=titre,
                k=cle,
                s=scope,
                c=credit,
            )
        # Le membre : des fiches DISJOINTES sur les deux éditions (aucune preuve).
        for i in range(1, 20):
            _sql(dm, "INSERT INTO release_tracks (release_id, track_id) VALUES (10, :i)", i=i)
        for i in (20, 21):
            _sql(dm, "INSERT INTO release_tracks (release_id, track_id) VALUES (11, :i)", i=i)
        if hote_en_base:
            # L'hôte : la réédition contient le disque, un seul projet.
            for i in range(1, 22):
                _sql(dm, "INSERT INTO release_tracks (release_id, track_id) VALUES (21, :i)", i=i)
            for i in range(1, 20):
                _sql(dm, "INSERT INTO release_tracks (release_id, track_id) VALUES (20, :i)", i=i)
            dm.regrouper_projets(2)
        dm.regrouper_projets(1)

    #: Sans l'hôte, deux éditions marquées toutes deux et sans date : la règle
    #: (`verdict_d_apparitions`) ne tranche pas, seul l'hôte peut les réunir.
    INDECIDABLE = {"titre_a": "Stankonia (Deluxe Version)"}

    def _projets_du_membre(self, dm):
        with dm.engine.connect() as conn:
            return conn.execute(
                text(
                    "SELECT COUNT(DISTINCT projet_id) FROM releases "
                    "WHERE artist_id = 1 AND projet_id IS NOT NULL"
                )
            ).scalar()

    def test_les_editions_rejoignent_le_projet_de_l_hote(self, data_manager):
        self._base(data_manager)
        assert self._projets_du_membre(data_manager) == 1

    def test_sans_hote_en_base_rien_ne_change(self, data_manager):
        self._base(data_manager, hote_en_base=False, **self.INDECIDABLE)
        assert self._projets_du_membre(data_manager) == 2

    def test_l_audit_montre_le_disque_reste_coupe(self, data_manager):
        from contextlib import closing

        from src.services import audit as au

        self._base(data_manager, hote_en_base=False, **self.INDECIDABLE)
        with closing(au._connexion(data_manager.db_path)) as c:
            cas = au.editions_separees(c, au._pistes(c, None))
        assert [x.famille for x in cas] == ["editions_separees"]
        assert cas[0].nature == au.INFORMATION

    def test_l_audit_se_tait_quand_l_hote_les_reunit(self, data_manager):
        from contextlib import closing

        from src.services import audit as au

        self._base(data_manager)
        with closing(au._connexion(data_manager.db_path)) as c:
            assert au.editions_separees(c, au._pistes(c, None)) == []

    def test_le_single_de_l_hote_au_nom_de_l_album_ne_rend_pas_ambigu(self, data_manager):
        dm = data_manager
        _sql(
            dm,
            "INSERT INTO releases (id, artist_id, title, identity_key, scope, record_type, "
            "credited_artist_name) VALUES (22, 2, 'Stankonia', 'deezer:22', 'own', 'single', "
            "'Outkast')",
        )
        _sql(dm, "INSERT INTO artists (id, name) VALUES (2, 'Outkast')")
        self._base(dm, hote_deja_cree=True)
        assert self._projets_du_membre(dm) == 1

    def test_un_titre_de_single_reste_a_part(self, data_manager):
        self._base(data_manager, titre_b="Stankonia (feat. Big Boi) - Single")
        assert self._projets_du_membre(data_manager) == 2

    def test_le_groupe_regroupe_ses_membres_dans_la_foulee(self, data_manager, monkeypatch):
        """Le membre regroupé AVANT son groupe suit dès que le groupe l'est."""
        from src.models import Artist
        from src.services import discographie, regles

        dm = data_manager
        self._base(dm, hote_en_base=False, **self.INDECIDABLE)  # le membre seul : deux projets
        assert self._projets_du_membre(dm) == 2
        _sql(dm, "INSERT INTO artists (id, name) VALUES (2, 'Outkast')")
        for rid, titre in ((20, "Stankonia"), (21, "Stankonia (25th Anniversary)")):
            _sql(
                dm,
                "INSERT INTO releases (id, artist_id, title, identity_key, scope, record_type, "
                "credited_artist_name) VALUES (:r, 2, :t, :k, 'own', 'album', 'Outkast')",
                r=rid,
                t=titre,
                k=f"deezer:{rid}",
            )
        for i in range(1, 22):
            _sql(dm, "INSERT INTO release_tracks (release_id, track_id) VALUES (21, :i)", i=i)
        for i in range(1, 20):
            _sql(dm, "INSERT INTO release_tracks (release_id, track_id) VALUES (20, :i)", i=i)
        monkeypatch.setattr(
            "src.utils.certifs_projets.reposer_les_fiches", lambda *a, **k: 0, raising=True
        )
        groupe = Artist(name="Outkast")
        groupe.id = 2
        groupe.tracks = []
        discographie.regrouper_projets(dm, groupe)
        assert self._projets_du_membre(dm) == 1
        assert dm.artistes_qui_apparaissent_chez(2) == [(1, "André 3000")]
        assert regles.empreinte_appliquee(dm, "André 3000", "certifs") == A_REJOUER
