"""Artiste SANS page Genius : ajout par son ID Deezer, discographie Deezer.

Cas d'origine (2026-11-08) : Redbong (Deezer 58651), aucune page Genius, ni en
principal ni en invité ; la CLI ne pouvait pas l'ajouter (`resoudre` exige
Genius). La cassette `brut_deezer_redbong.json` porte les réponses RÉELLES de
l'API Deezer (profil, 3 disques, 43 pistes et leurs fiches `/track/{id}`),
réduites aux champs lus — enregistrées depuis l'API publique, l'artiste n'ayant
encore aucun brut en base.
"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.concurrency import async_loop
from src.models import Artist
from src.services import artiste
from src.services import discographie as disco
from src.services.runtime import Hooks, Runtime
from src.utils.deleted_tracks_manager import DeletedTracksManager

CASSETTE = json.loads(
    (Path(__file__).parent / "fixtures" / "cassettes" / "brut_deezer_redbong.json").read_text(
        encoding="utf-8"
    )
)
REDBONG = CASSETTE["deezer_id"]


class _Genius:
    def __init__(self, candidats=(), panne=False):
        self.candidats = list(candidats)
        self.panne = panne
        self.disco_demandee = False

    def search_artist_candidates(self, nom, max_candidates=6):
        if self.panne:
            raise ConnectionError("hors ligne")
        return self.candidats

    def search_songs(self, q):
        return []

    def get_artist_songs(self, *a, **k):
        self.disco_demandee = True
        return []


class _Deezer:
    """Le client async de `ecarts_deezer.detecter_async`, servi par la cassette."""

    def __init__(self, sans=frozenset()):
        self.sans = set(sans)  # disques absents de la réponse (sortie « plus tard »)

    async def get_artist_albums_async(self, http, aid):
        assert aid == REDBONG
        return [a for a in CASSETTE["albums_de_l_artiste"] if a["id"] not in self.sans]

    async def get_album_async(self, http, album_id):
        return CASSETTE["albums"][str(album_id)]

    async def get_album_tracks_async(self, http, album_id):
        return CASSETTE["pistes"][str(album_id)]

    async def get_track_async(self, http, tid):
        return CASSETTE["details"].get(str(tid))


@pytest.fixture(autouse=True)
def _sans_effets(monkeypatch):
    monkeypatch.setattr(
        "src.utils.database_backup.get_backup_manager",
        lambda: SimpleNamespace(create_backup=lambda tag: None),
    )
    yield
    async_loop.shutdown(timeout=2.0)


@pytest.fixture
def deleted(tmp_path, monkeypatch):
    monkeypatch.setattr("src.utils.deleted_tracks_manager.DATA_DIR", tmp_path)
    return DeletedTracksManager()


def _runtime(dm, genius=None, deezer=None, deleted=None):
    return Runtime(
        data_manager=dm,
        genius_api=genius or _Genius(),
        data_enricher=SimpleNamespace(deezer_client=deezer or _Deezer(), http=None),
        deleted=deleted or SimpleNamespace(load_deleted_deezer_ids=lambda nom: set()),
        disabled=None,
    )


def _profil(nom="Redbong"):
    return lambda aid: {"id": aid, "name": nom} if aid == REDBONG else None


def _ajouter(runtime, **k):
    return artiste.ajouter_sans_genius(
        runtime, "Redbong", deezer_id=REDBONG, lire_artiste_deezer=_profil(), **k
    )


OPTIONS = disco.OptionsDisco(download_images=False)


class TestAjout:
    def test_ajout_sans_genius_pose_deezer_et_spotify(self, data_manager):
        a = _ajouter(_runtime(data_manager), spotify_id="0ASLvbhdtNTgD3SRpYrWWi")
        relu = data_manager.get_artist_by_name("Redbong")
        assert (relu.genius_id, relu.deezer_id, relu.spotify_id) == (
            None,
            REDBONG,
            "0ASLvbhdtNTgD3SRpYrWWi",
        )
        assert a.id == relu.id and a.tracks == []

    def test_le_nom_deezer_doit_etre_le_notre(self, data_manager):
        with pytest.raises(artiste.AjoutRefuse, match="Redbone"):
            artiste.ajouter_sans_genius(
                _runtime(data_manager),
                "Redbong",
                deezer_id=REDBONG,
                lire_artiste_deezer=_profil("Redbone"),
            )
        assert data_manager.get_artist_by_name("Redbong") is None

    def test_un_id_deezer_inconnu_est_refuse(self, data_manager):
        with pytest.raises(artiste.AjoutRefuse, match="aucun artiste"):
            artiste.ajouter_sans_genius(
                _runtime(data_manager), "Redbong", deezer_id=1, lire_artiste_deezer=_profil()
            )

    def test_genius_connait_l_artiste_refuse(self, data_manager):
        genius = _Genius([Artist(name="Redbong", genius_id=77)])
        with pytest.raises(artiste.AjoutRefuse, match="--genius-id 77"):
            _ajouter(_runtime(data_manager, genius=genius))
        assert data_manager.get_artist_by_name("Redbong") is None

    def test_un_homonyme_approchant_sur_genius_ne_bloque_pas(self, data_manager):
        genius = _Genius([Artist(name="Redbone", genius_id=5)])
        assert _ajouter(_runtime(data_manager, genius=genius)).genius_id is None

    def test_genius_injoignable_ne_prouve_pas_l_absence(self, data_manager):
        with pytest.raises(artiste.AjoutRefuse, match="injoignable"):
            _ajouter(_runtime(data_manager, genius=_Genius(panne=True)))
        assert data_manager.get_artist_by_name("Redbong") is None

    def test_deja_en_base_sous_un_autre_id_deezer(self, data_manager):
        _ajouter(_runtime(data_manager))
        with pytest.raises(artiste.AjoutRefuse, match="déjà en base"):
            artiste.ajouter_sans_genius(
                _runtime(data_manager),
                "Redbong",
                deezer_id=999,
                lire_artiste_deezer=lambda aid: {"id": aid, "name": "Redbong"},
            )

    def test_l_ajout_classique_reste_ambigu_sans_genius(self, data_manager, monkeypatch):
        """Sans `--sans-genius`, rien ne change : jamais d'artiste créé par défaut."""
        monkeypatch.setattr(artiste, "fetch_artist_from_genius_url", lambda url, nom: None)
        with pytest.raises(artiste.ArtisteAmbigu):
            artiste.charger_ou_ajouter(_runtime(data_manager), "Redbong")
        assert data_manager.get_artist_by_name("Redbong") is None


class TestDiscographieDeezer:
    def _redbong(self, dm, **k):
        rt = _runtime(dm, **k)
        a = _ajouter(rt)
        return rt, a

    def test_redbong_43_fiches_sur_3_disques_sans_genius(self, data_manager):
        rt, a = self._redbong(data_manager)
        bilan = disco.run(rt, a, OPTIONS, Hooks())
        assert bilan.complete, bilan.motif
        fiches = data_manager.get_artist_tracks(a.id)
        assert len(fiches) == bilan.nouveaux == 43
        assert not rt.genius_api.disco_demandee
        par_disque = {}
        for t in fiches:
            par_disque.setdefault(t.album, []).append(t)
        assert {k: len(v) for k, v in par_disque.items()} == {
            "La France qui se leve tard ....": 14,
            "Divisés (Pour mieux régner)": 18,
            "La crise sur le gâteau": 11,
        }
        assert all(t.deezer_id and t.isrc and t.duration for t in fiches)
        assert all(t.genius_id is None and not t.is_featuring for t in fiches)
        # Les trois « Comme un lundi (…) » sont trois fiches, pas une.
        assert sum(1 for t in fiches if t.title.startswith("Comme un lundi")) == 3
        # La piste créditée « Redbong - High Tone » sur SON disque est la sienne.
        flute = next(t for t in fiches if t.title == "Le joueur de Flute")
        assert flute.album == "La France qui se leve tard ...."

    def test_un_second_passage_ne_cree_rien(self, data_manager):
        rt, a = self._redbong(data_manager)
        disco.run(rt, a, OPTIONS, Hooks())
        a.tracks = data_manager.get_artist_tracks(a.id)
        bilan = disco.run(rt, a, OPTIONS, Hooks())
        assert bilan.complete and bilan.nouveaux == 0
        assert len(data_manager.get_artist_tracks(a.id)) == 43

    def test_un_nouveau_disque_entre_au_passage_suivant(self, data_manager):
        plus_recent = CASSETTE["albums_de_l_artiste"][0]["id"]
        rt, a = self._redbong(data_manager, deezer=_Deezer(sans={plus_recent}))
        disco.run(rt, a, OPTIONS, Hooks())
        avant = len(data_manager.get_artist_tracks(a.id))
        rt.data_enricher.deezer_client = _Deezer()
        a.tracks = data_manager.get_artist_tracks(a.id)
        bilan = disco.run(rt, a, OPTIONS, Hooks())
        n_disque = len(CASSETTE["pistes"][str(plus_recent)])
        assert bilan.nouveaux == n_disque and avant + n_disque == 43

    def test_une_fiche_supprimee_a_la_main_ne_revient_pas(self, data_manager, deleted):
        rt, a = self._redbong(data_manager, deleted=deleted)
        disco.run(rt, a, OPTIONS, Hooks())
        picsou = next(t for t in data_manager.get_artist_tracks(a.id) if t.title == "Picsou")
        # Le geste de l'IHM (`tracks_table`) : suppression notée, puis retirée.
        assert deleted.add_deleted(
            a.name, picsou.genius_id, picsou.title, deezer_id=picsou.deezer_id
        )
        data_manager.delete_track(picsou.id)
        a.tracks = data_manager.get_artist_tracks(a.id)
        bilan = disco.run(rt, a, OPTIONS, Hooks())
        titres = {t.title for t in data_manager.get_artist_tracks(a.id)}
        assert "Picsou" not in titres and len(titres) == 42 and bilan.supprimes_ignores == 1

    def test_sans_id_deezer_l_etape_le_dit(self, data_manager):
        a = Artist(name="Personne")
        data_manager.save_artist(a)
        bilan = disco.run(_runtime(data_manager), a, OPTIONS, Hooks())
        assert not bilan.complete and "--sans-genius" in bilan.motif

    def test_un_disque_d_homonyme_ou_une_version_ne_se_cree_pas_d_office(self):
        def ecart(nature, coche, etranger=False):
            e = SimpleNamespace(
                nature=nature,
                coche=coche,
                disque_etranger=etranger,
                album=SimpleNamespace(record_type="album", release_date="2020-01-01"),
            )
            return e

        a, b, c, d = (
            ecart("album_absent", True),
            ecart("album_absent", False, etranger=True),
            ecart("version", False),
            ecart("apparition", False),
        )
        assert disco.a_creer_d_office([a, b, c, d]) == [a]

    def test_l_album_passe_avant_le_single(self):
        def ecart(rt, date):
            return SimpleNamespace(album=SimpleNamespace(record_type=rt, release_date=date))

        single, album, ep = (
            ecart("single", "2014-01-01"),
            ecart("album", "2014-06-04"),
            ecart("ep", "2010-01-01"),
        )
        assert disco.ordre_de_creation([single, album, ep]) == [album, ep, single]


class TestHistoriqueDesSupprimes:
    def test_une_piste_deezer_est_notee_sans_toucher_les_genius_id(self, deleted):
        assert deleted.add_deleted("X", 12, "Page")
        assert deleted.add_deleted("X", None, "Fiche Deezer", deezer_id=345)
        assert deleted.load_deleted_ids("X") == {12}
        assert deleted.load_deleted_deezer_ids("X") == {345}
        # Relu puis réécrit, l'entrée sans genius_id survit.
        assert deleted.remove_deleted("X", 12)
        assert deleted.load_deleted_deezer_ids("X") == {345}

    def test_sans_aucune_cle_rien_n_est_note(self, deleted):
        assert not deleted.add_deleted("X", None, "Rien")
        assert deleted.load_deleted_deezer_ids("X") == set()
