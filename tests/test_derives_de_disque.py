"""Ce qui se déduit des fiches d'un disque et se remet à jour en fin de run : le total
YouTube Music (`totaux_ytm`), le total Spotify impossible (`totaux_spotify_deduits`) et le numéro de piste (`numeros_de_piste`) ; les familles
d'audit qui disent ce qui y échappe (banc d'injection rejoué le 2026-12-26)."""

from __future__ import annotations

import json
import sqlite3
import zlib
from contextlib import closing
from datetime import datetime

import pytest
from sqlalchemy import text

from src.persistence import brut
from src.services import audit as au
from src.utils import numeros_de_piste, totaux_spotify_deduits, totaux_ytm
from src.utils.totaux_spotify_deduits import total_deduit
from src.utils.totaux_ytm import projet_par_ses_fiches
from tests.aide_fiches import artiste_en_base

LUE = "2026-12-20 10:00:00"


def _sql(dm, requete, **p):
    with dm.engine.begin() as conn:
        return conn.execute(text(requete), p).lastrowid


def _fiche(dm, artiste, titre, album="Disque", genius_id=None, vues=None, **colonnes) -> int:
    tid = _sql(
        dm,
        "INSERT INTO tracks (artist_id, title, album, genius_id, ytm_streams, "
        "ytm_streams_updated, created_at, updated_at) VALUES (:a, :t, :al, :g, :v, :q, :q, :q)",
        a=artiste.id,
        t=titre,
        al=album,
        g=genius_id,
        v=vues,
        q=LUE,
    )
    for colonne, valeur in colonnes.items():
        _sql(dm, f"UPDATE tracks SET {colonne} = :v WHERE id = :i", v=valeur, i=tid)
    return tid


def _disque(dm, artiste, titre="Disque", ytm=None, deezer=None) -> tuple[int, int]:
    projet = _sql(
        dm,
        "INSERT INTO projets (artist_id, titre, ytm_streams, created_at, updated_at) "
        "VALUES (:a, :t, :y, :q, :q)",
        a=artiste.id,
        t=titre,
        y=ytm,
        q=LUE,
    )
    parution = _sql(
        dm,
        "INSERT INTO releases (artist_id, title, scope, identity_key, status, projet_id, "
        "ytm_streams, deezer_album_id, created_at, updated_at) "
        "VALUES (:a, :t, 'own', :k, 'confirmed', :p, :y, :d, :q, :q)",
        a=artiste.id,
        t=titre,
        k=f"{titre}-{projet}",
        p=projet,
        y=ytm,
        d=deezer,
        q=LUE,
    )
    return projet, parution


def _ranger(dm, parution, fiche, numero=None, disque=None) -> int:
    return _sql(
        dm,
        "INSERT INTO release_tracks (release_id, track_id, track_number, disc_number, source, "
        "matched_by, created_at, updated_at) VALUES (:r, :t, :n, :d, 'legacy', 'legacy', :q, :q)",
        r=parution,
        t=fiche,
        n=numero,
        d=disque,
        q=LUE,
    )


def _lire(dm, requete, **p):
    with dm.engine.connect() as conn:
        return conn.execute(text(requete), p).all()


class TestTotalYouTubeMusic:
    def test_un_total_perime_suit_ses_fiches(self, data_manager):
        a = artiste_en_base(data_manager, "Isha")
        projet, _ = _disque(data_manager, a, ytm=100)
        _fiche(data_manager, a, "Un", genius_id=1, vues=700)
        _fiche(data_manager, a, "Deux", genius_id=2, vues=300)
        assert totaux_ytm.remettre_a_jour(data_manager.engine) == 1
        (ligne,) = _lire(
            data_manager,
            "SELECT ytm_streams, ytm_streams_updated FROM projets WHERE id = :p",
            p=projet,
        )
        assert ligne[0] == 1000 and str(ligne[1]).startswith("2026-12-20")  # date de la LECTURE
        assert totaux_ytm.remettre_a_jour(data_manager.engine) == 0

    def test_le_disque_d_un_autre_artiste_aussi(self, data_manager):
        """La ligne sœur mise à jour par le run d'un invité : ses disques suivent."""
        isha, limsa = (artiste_en_base(data_manager, n) for n in ("Isha", "Limsa"))
        for artiste in (isha, limsa):
            _disque(data_manager, artiste, ytm=10)
            _fiche(data_manager, artiste, "Commun", genius_id=7, vues=50)
        assert totaux_ytm.remettre_a_jour(data_manager.engine) == 2

    def test_sans_vue_comptee_le_total_part(self, data_manager):
        """Damso *OKLM Freestyles* : la vidéo est écartée, l'ancien total la comptait
        encore (décision utilisateur 2026-12-27)."""
        a = artiste_en_base(data_manager, "Isha")
        projet, _ = _disque(data_manager, a, ytm=100)
        _fiche(data_manager, a, "Un", genius_id=1)
        assert totaux_ytm.remettre_a_jour(data_manager.engine) == 1
        assert _lire(data_manager, "SELECT ytm_streams FROM projets") == [(None,)]
        assert totaux_ytm.remettre_a_jour(data_manager.engine) == 0

    def test_deux_disques_a_egalite_de_fiches_ne_s_ecrivent_pas(self, data_manager):
        """Rien ne dit lequel ; face à un single, c'est le disque."""
        a = artiste_en_base(data_manager, "Future")
        parutions = [_disque(data_manager, a, "FUTURE")[1] for _ in range(2)]
        fiches = [_fiche(data_manager, a, t, "FUTURE", i, 10) for i, t in enumerate("ABCD", 1)]
        for f in fiches[:2]:
            _ranger(data_manager, parutions[0], f)
        _ranger(data_manager, parutions[1], fiches[2])
        assert totaux_ytm.remettre_a_jour(data_manager.engine) == 1
        _sql(data_manager, "UPDATE releases SET ytm_streams = NULL")
        _ranger(data_manager, parutions[1], fiches[3])
        assert totaux_ytm.remettre_a_jour(data_manager.engine) == 0

    def test_au_meme_titre_le_disque_qui_a_les_fiches(self, data_manager):
        """*FUTURE* : 20 de ses fiches sur l'un, 5 sur l'autre. *Loyal To The Game* : le
        total était sur l'homonyme qui n'en a aucune."""
        a = artiste_en_base(data_manager, "Future")
        disque, sa_parution = _disque(data_manager, a, "FUTURE")
        homonyme, autre = _disque(data_manager, a, "FUTURE", ytm=30)
        for i, t in enumerate("ABC", 1):
            _ranger(data_manager, sa_parution, _fiche(data_manager, a, t, "FUTURE", i, 10))
        for i, t in enumerate("DE", 4):
            _ranger(data_manager, autre, _fiche(data_manager, a, t, None, i, 10))
        assert totaux_ytm.remettre_a_jour(data_manager.engine) == 2
        totaux = dict(_lire(data_manager, "SELECT id, ytm_streams FROM projets"))
        assert totaux == {disque: 30, homonyme: None}
        assert totaux_ytm.remettre_a_jour(data_manager.engine) == 0

    @pytest.mark.parametrize(
        ("candidats", "projet"),
        [
            ({1: ({1, 2}, False, False), 2: ({1}, True, True)}, 1),
            ({1: ({1, 2}, False, True), 2: ({1, 2}, True, False)}, 2),  # à lui d'abord
            ({1: ({1, 2}, True, True), 2: ({1, 2}, True, False)}, 1),
            ({1: ({1}, True, False), 2: ({2}, True, False)}, None),
            ({1: ({8}, True, True), 2: ({9}, True, False)}, None),
        ],
    )
    def test_quel_disque(self, candidats, projet):
        assert projet_par_ses_fiches({1, 2}, candidats) == projet

    def test_un_disque_qu_aucune_fiche_ne_nomme(self, data_manager):
        """*Street Lourd*, dont la fiche dit *Street Lourd Hall Stars* : figé depuis la
        migration des projets. À l'artiste : la somme de ses fiches ; à un tiers, ou sans
        vues : retiré ; sans total : rien (décisions utilisateur 2026-12-26 et 27)."""
        a = artiste_en_base(data_manager, "Aketo")
        projets = {}
        for titre, ytm, scope, vues in (
            ("Street Lourd", 54_733, "own", 54_736),
            ("100 titres de RAP", 2_391, "appearance", 2_391),
            ("Rap 2007", 397_911, "own", None),
            ("Sans total", None, "own", 10),
        ):
            projet, parution = _disque(data_manager, a, titre)
            _sql(data_manager, "UPDATE projets SET ytm_streams = :y WHERE id = :p", y=ytm, p=projet)
            _sql(data_manager, "UPDATE releases SET scope = :s WHERE id = :r", s=scope, r=parution)
            fiche = _fiche(data_manager, a, f"Piste de {titre}", f"{titre} Hall Stars", vues=vues)
            _ranger(data_manager, parution, fiche)
            projets[projet] = titre
        assert totaux_ytm.remettre_a_jour(data_manager.engine) == 3
        lus = _lire(data_manager, "SELECT id, ytm_streams FROM projets")
        assert {projets[p]: n for p, n in lus} == {
            "Street Lourd": 54_736,
            "100 titres de RAP": None,
            "Rap 2007": None,
            "Sans total": None,
        }
        assert totaux_ytm.remettre_a_jour(data_manager.engine) == 0

    def test_le_projet_suit_la_somme_de_ses_editions(self, data_manager):
        a = artiste_en_base(data_manager, "Isha")
        projet, _ = _disque(data_manager, a, ytm=700)
        _fiche(data_manager, a, "Un", genius_id=1, vues=700)
        _sql(data_manager, "UPDATE projets SET ytm_streams = 9999")
        assert totaux_ytm.remettre_a_jour(data_manager.engine) == 1
        assert _lire(data_manager, "SELECT ytm_streams FROM projets WHERE id = :p", p=projet) == [
            (700,)
        ]

    def test_l_audit_le_dit(self, data_manager):
        a = artiste_en_base(data_manager, "Isha")
        _disque(data_manager, a, ytm=100)
        fiche = _fiche(data_manager, a, "Un", genius_id=1, vues=700)
        with closing(au._connexion(data_manager.db_path)) as c:
            (cas,) = au.totaux_ytm_perimes(data_manager.engine, au._pistes(c, None))
        assert cas.famille == "total_ytm_perime" and cas.pistes == [fiche]
        assert cas.nature == "run"


class TestTotalSpotifyDeduit:
    """Un disque ne fait pas moins qu'une de ses pistes (décision utilisateur 2026-12-26)."""

    def _curtain_call(self, dm, source="kworb", total=883):
        a = artiste_en_base(dm, "Eminem")
        projet, parution = _disque(dm, a, "Curtain Call")
        _sql(
            dm,
            "UPDATE projets SET spotify_streams = :n, spotify_streams_source = :s, "
            "spotify_daily_streams = 7, spotify_album_ids = 'ALB'",
            n=total,
            s=source,
        )
        fiches = [
            _fiche(dm, a, t, album="Autre", spotify_streams=n, spotify_streams_updated=q)
            for t, n, q in (
                ("Without Me", 33_454, "2026-12-26 02:38:24"),
                ("Without Me (Radio Edit)", 33_454, LUE),
                ("Stan", 15_980, LUE),
                ("Intro", None, None),
            )
        ]
        for f in fiches:
            _ranger(dm, parution, f)
        return projet, parution, fiches

    def _projet(self, dm, projet):
        (ligne,) = _lire(
            dm,
            "SELECT spotify_streams, spotify_streams_source, substr(spotify_streams_updated, 1, 10), "
            "spotify_album_ids FROM projets WHERE id = :p",
            p=projet,
        )
        return tuple(ligne)

    @pytest.mark.parametrize("source", ["kworb", "spotify_web"])
    def test_un_total_impossible_devient_la_somme_des_fiches(self, data_manager, source):
        projet, _, fiches = self._curtain_call(data_manager, source)
        assert totaux_spotify_deduits.remettre_a_jour(data_manager.engine) == 1
        attendu = 33_454 + 15_980  # le compteur partagé compte une fois
        assert self._projet(data_manager, projet) == (attendu, "fiches", "2026-12-26", "ALB")
        assert totaux_spotify_deduits.remettre_a_jour(data_manager.engine) == 0
        # Déduit, il suit ses fiches ; Kworb qui repose le sien est corrigé au run suivant.
        _sql(data_manager, "UPDATE tracks SET spotify_streams = 16000 WHERE id = :i", i=fiches[2])
        assert totaux_spotify_deduits.remettre_a_jour(data_manager.engine) == 1
        assert self._projet(data_manager, projet)[0] == 33_454 + 16_000

    def test_une_lecture_vraisemblable_reprend_la_main(self, data_manager):
        projet, *_ = self._curtain_call(data_manager)
        totaux_spotify_deduits.remettre_a_jour(data_manager.engine)
        ((artiste,),) = _lire(data_manager, "SELECT id FROM artists")
        assert data_manager.upsert_album(
            artiste, "Curtain Call", streams=60_000, daily_streams=None, source="spotify_web"
        )
        assert totaux_spotify_deduits.remettre_a_jour(data_manager.engine) == 0
        assert self._projet(data_manager, projet)[:2] == (60_000, "spotify_web")

    def test_sur_le_disque_d_un_tiers_rien_ne_se_deduit(self, data_manager):
        self._curtain_call(data_manager)
        _sql(data_manager, "UPDATE releases SET scope = 'appearance'")
        assert totaux_spotify_deduits.remettre_a_jour(data_manager.engine) == 0

    @pytest.mark.parametrize(
        ("en_base", "source", "compteurs", "total"),
        [
            (100, "kworb", [90, 80], None),  # partiel, mais au-dessus de ses pistes
            (100, "kworb", [109, 5], None),  # deux dates de lecture
            (100, "kworb", [111, 5], 116),
            (116, "fiches", [111, 6], 117),
            (117, "fiches", [111, 6], None),
            (100, "fiches", [], None),
        ],
    )
    def test_quand_deduire(self, en_base, source, compteurs, total):
        assert total_deduit(en_base, source, compteurs) == total


@pytest.fixture
def liste_deezer(tmp_path, monkeypatch):
    """Un brut où la liste de l'album Deezer 55 est gardée."""
    chemin = tmp_path / "brut.db"
    pistes = [
        {"id": 100 + n, "title": f"P{n}", "isrc": f"FR{n}", "disk_number": 1, "track_position": n}
        for n in (1, 2, 3)
    ]
    with closing(sqlite3.connect(chemin)) as c:
        c.execute(
            "CREATE TABLE brut (id INTEGER PRIMARY KEY, source TEXT, requete TEXT, corps BLOB, "
            "derniere_lecture TEXT)"
        )
        c.execute(
            "INSERT INTO brut (source, requete, corps, derniere_lecture) VALUES (?, ?, ?, ?)",
            (
                "deezer",
                "https://api.deezer.com/album/55/tracks?limit=100",
                zlib.compress(json.dumps({"data": pistes}).encode()),
                LUE,
            ),
        )
        c.commit()
    monkeypatch.setattr(brut, "chemin_lu", lambda *_: chemin)
    return chemin


class TestNumeroDePiste:
    def _numeros(self, dm):
        return dict(
            tuple(r)
            for r in _lire(
                dm,
                "SELECT t.title, rt.track_number FROM release_tracks rt "
                "JOIN tracks t ON t.id = rt.track_id",
            )
        )

    def test_la_liste_gardee_rend_la_place(self, data_manager, liste_deezer):
        a = artiste_en_base(data_manager, "SCH")
        _, parution = _disque(data_manager, a, deezer=55)
        for titre, colonnes in (
            ("Par l'ID", {"deezer_id": "101"}),
            ("Par l'ISRC", {"isrc": "fr2"}),
            ("P3", {"deezer_id": "999"}),  # le titre seul ne prouve rien
        ):
            _ranger(data_manager, parution, _fiche(data_manager, a, titre, **colonnes))
        with closing(au._connexion(data_manager.db_path)) as c:
            cas = au.pistes_sans_numero(data_manager.engine, au._pistes(c, None))
        assert [x.famille for x in cas] == ["piste_sans_numero"] * 2
        # Deux liens, puis les deux fiches.
        assert numeros_de_piste.numeroter(data_manager.engine) == 4
        assert self._numeros(data_manager) == {"Par l'ID": 1, "Par l'ISRC": 2, "P3": None}
        assert numeros_de_piste.numeroter(data_manager.engine) == 0

    def test_une_place_prise_ou_disputee_ne_se_donne_pas(self, data_manager, liste_deezer):
        a = artiste_en_base(data_manager, "SCH")
        _, parution = _disque(data_manager, a, deezer=55)
        _ranger(data_manager, parution, _fiche(data_manager, a, "En place"), numero=1)
        for titre, deezer in (("Prise", "101"), ("Double 1", "102"), ("Double 2", "102")):
            _ranger(data_manager, parution, _fiche(data_manager, a, titre, deezer_id=deezer))
        assert numeros_de_piste.numeroter(data_manager.engine) == 1  # la fiche « En place »


class TestNumeroDeLaFiche:
    def _numeroter(self, dm) -> dict:
        numeros_de_piste.numeroter(dm.engine)
        assert numeros_de_piste.numeroter(dm.engine) == 0
        return dict(tuple(r) for r in _lire(dm, "SELECT title, track_number FROM tracks"))

    def test_le_numero_suit_l_album_de_la_fiche(self, data_manager, liste_deezer):
        """Le « 1 » du single reste quand le morceau passe sur l'album (« 600K » de PLK)."""
        a = artiste_en_base(data_manager, "PLK")
        _, single = _disque(data_manager, a, "600K")
        _, album = _disque(data_manager, a)
        fiche = _fiche(data_manager, a, "600K", track_number=1)
        _ranger(data_manager, single, fiche, numero=1)
        _ranger(data_manager, album, fiche, numero=11)
        _fiche(data_manager, a, "Sans lien", track_number=4)
        assert self._numeroter(data_manager) == {"600K": 11, "Sans lien": 4}

    def test_le_deuxieme_disque_continue_le_premier(self, data_manager, liste_deezer):
        """La liste Deezer dit que le premier CD a 3 pistes, la base n'en a qu'une."""
        a = artiste_en_base(data_manager, "IAM")
        _, parution = _disque(data_manager, a, deezer=55)
        for titre, disque in (("Un", 1), ("Deux", 2)):
            _ranger(data_manager, parution, _fiche(data_manager, a, titre), 1, disque)
        assert self._numeroter(data_manager) == {"Un": 1, "Deux": 4}

    def test_l_edition_qui_place_le_plus_de_fiches(self, data_manager, liste_deezer):
        a = artiste_en_base(data_manager, "ZKR")
        (_, courte), (_, longue) = (_disque(data_manager, a) for _ in range(2))
        un, deux = (_fiche(data_manager, a, t) for t in ("Un", "Deux"))
        _ranger(data_manager, courte, un, 1)
        _ranger(data_manager, longue, un, 7)
        _ranger(data_manager, longue, deux, 8)
        assert self._numeroter(data_manager) == {"Un": 7, "Deux": 8}


class TestSauts:
    def _lectures(self, dm, *valeurs, source="spotify_web"):
        for jour, valeur in enumerate(valeurs, start=1):
            _sql(
                dm,
                "INSERT INTO lectures_compteurs (spotify_id, source, valeur, lu_le, jour) "
                "VALUES ('SP', :s, :v, :l, :l)",
                s=source,
                v=valeur,
                l=f"2026-12-{jour:02d}",
            )

    @pytest.mark.parametrize(
        ("valeurs", "vus"),
        [
            ((200_000, 2_000_000), 1),
            ((2_000_000, 200_000), 1),
            ((200_000, 900_000), 0),  # un morceau qui perce
            ((2_000_000, 0), 0),  # injouable
            ((200_000, 2_000_000, 2_010_000), 0),  # déjà relu : la hausse tient
            ((2_000, 90_000), 0),
        ],
    )
    def test_compteur(self, data_manager, valeurs, vus):
        a = artiste_en_base(data_manager, "Isha")
        _fiche(data_manager, a, "Un", spotify_id="SP")
        self._lectures(data_manager, *valeurs)
        with closing(au._connexion(data_manager.db_path)) as c:
            assert len(au.compteurs_qui_sautent(c, au._pistes(c, None))) == vus

    @pytest.mark.parametrize(("apres", "vus"), [(900_000, 1), (60_000, 1), (400_000, 0)])
    def test_auditeurs(self, data_manager, apres, vus):
        a = artiste_en_base(data_manager, "Isha")
        _fiche(data_manager, a, "Un")
        for jour, n in ((1, 200_000), (2, None), (3, apres)):
            _sql(
                data_manager,
                "INSERT INTO monthly_listeners_history (artist_id, spotify_listeners, "
                "ytm_listeners, recorded_at) VALUES (:a, 5000, :n, :q)",
                a=a.id,
                n=n,
                q=datetime(2026, 12, jour),
            )
        with closing(au._connexion(data_manager.db_path)) as c:
            cas = au.auditeurs_qui_sautent(c, au._pistes(c, None))
        assert [x.famille for x in cas] == ["auditeurs_sautent"] * vus


def test_la_meme_certif_deux_fois(data_manager):
    a = artiste_en_base(data_manager, "Isha")
    or_ = {"body": "SNEP", "title": "Un", "artist_name": "ISHA", "certification": "Or"}
    certifs = [
        {**or_, "certification_date": "2024-01-01"},
        {**or_, "certification_date": "2024-01-01"},
        {**or_, "certification_date": "2024-01-01", "echo": True},
        {**or_, "certification": "Platine", "certification_date": "2025-01-01"},
    ]
    _fiche(data_manager, a, "Un", certifications=json.dumps(certifs))
    with closing(au._connexion(data_manager.db_path)) as c:
        cas = [x for x in au.certifs(au._pistes(c, None)) if x.famille == "certif_en_double"]
    assert len(cas) == 1 and "×2" in cas[0].libelle
