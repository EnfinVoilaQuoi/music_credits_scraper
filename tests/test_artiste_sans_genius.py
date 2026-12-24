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
from src.services.ecarts_deezer import AlbumDeezer, PreuvesProfil, etrangers_du_premier_passage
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
    # Les parutions hors plateformes ont leurs propres tests (aucun réseau ici).
    monkeypatch.setattr(disco, "clients_hors_plateformes", lambda artist: (None, None))
    monkeypatch.setattr(disco, "lecteur_de_chaines", lambda: lambda chaine: [])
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
        deleted=deleted
        or SimpleNamespace(
            load_deleted_deezer_ids=lambda nom: set(), load_deleted_titres=lambda nom: set()
        ),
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
        monkeypatch.setattr(
            artiste, "fetch_artist_from_genius_url", lambda url, nom, api=None: None
        )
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

    def test_sans_aucun_id_la_fiche_est_notee_par_son_titre(self, deleted):
        """Une fiche hors plateformes (MusicBrainz, Discogs) n'a aucun ID : son
        titre la retient (2026-12-19)."""
        assert deleted.add_deleted("X", None, "Coup de grisou")
        assert deleted.load_deleted_titres("X") == {"coup de grisou"}
        assert deleted.load_deleted_deezer_ids("X") == set()
        assert deleted.load_deleted_ids("X") == set()

    def test_ni_id_ni_titre_rien_n_est_note(self, deleted):
        assert not deleted.add_deleted("X", None, "  ")
        assert deleted.load_deleted_titres("X") == set()

    def test_une_fiche_a_id_n_est_pas_un_titre_supprime(self, deleted):
        deleted.add_deleted("X", None, "Un mek", deezer_id=12)
        deleted.add_deleted("X", 5, "Korky")
        assert deleted.load_deleted_titres("X") == set()


PROFIL = 2108


def _disque(id_, titre, genres, artiste=PROFIL, nom="Bonobo"):
    return AlbumDeezer(
        id=id_, title=titre, artist_id=artiste, artist_name=nom, genres=list(genres), pistes=[1]
    )


class TestPremierPassage:
    """Le premier passage d'un artiste ajouté sans page Genius (décision
    utilisateur 2026-12-19) : aucun disque n'est connu, la règle « tout à
    l'humain » n'y créait rien. Cas tirés de la mesure du profil Deezer de
    Bonobo (59 disques, genre majoritaire « Electro »)."""

    DISQUES = [
        _disque(1, "Migration", ["Electro"]),
        _disque(2, "Black Sands", ["Electro", "Dans"]),
        _disque(6, "Fragments", ["Electro"]),
        _disque(7, "The North Borders", ["Electro"]),
        _disque(3, "Animal Magic", ["Dans"]),  # vrai disque, mal classé par Deezer
        _disque(4, "City Lounge, Vol 1.1", ["Electro"], artiste=99, nom="Gush"),
        _disque(5, "Ibrik", ["Dans"]),
    ]

    def _juger(self, spotify=None, discogs=None):
        return etrangers_du_premier_passage(
            self.DISQUES, {d.id for d in self.DISQUES}, PreuvesProfil(PROFIL, spotify, discogs)
        )

    def test_le_genre_majoritaire_du_profil_passe(self):
        etrangers = self._juger(spotify=())
        assert 1 not in etrangers and 2 not in etrangers

    def test_un_autre_genre_sur_le_profil_spotify_passe(self):
        etrangers = self._juger(spotify=("Animal Magic", "Ibrik"))
        assert 3 not in etrangers and 5 not in etrangers

    def test_un_autre_genre_dans_discogs_passe(self):
        etrangers = self._juger(spotify=("Ibrik",), discogs=("Animal Magic",))
        assert 3 not in etrangers

    def test_un_autre_genre_sans_autre_preuve_va_a_l_humain(self):
        etrangers = self._juger(spotify=("Ibrik",))
        assert "ni sur Spotify ni sur Discogs" in etrangers[3]

    def test_le_disque_d_un_autre_artiste_va_a_l_humain(self):
        """Même au bon genre et même nommé ailleurs : *City Lounge* est de Gush."""
        etrangers = self._juger(spotify=("City Lounge, Vol 1.1",))
        assert "Gush" in etrangers[4]

    def test_sans_preuve_lue_le_genre_seul_decide(self):
        assert set(self._juger()) == {3, 4, 5}


class TestPreuvesDuPremierPassage:
    def _rt(self, dm):
        return _runtime(dm)

    def test_l_id_discogs_donne_a_l_ajout_est_garde_a_la_main(self, data_manager):
        a = _ajouter(_runtime(data_manager), discogs_id=442813)
        relu = data_manager.get_artist_by_name("Redbong")
        assert (relu.discogs_id, relu.discogs_id_source) == (442813, "manuelle")
        assert (a.discogs_id, a.discogs_id_source) == (442813, "manuelle")

    def test_premier_passage_lit_spotify_et_discogs(self, data_manager, monkeypatch):
        async def disques(self, sid):
            assert sid == "0ASLvbhdtNTgD3SRpYrWWi"
            return [("x", "Divisés (Pour mieux régner)")]

        monkeypatch.setattr(
            "src.api.spotify_pathfinder.SpotifyPathfinder.disques_de_l_artiste", disques
        )
        monkeypatch.setattr(
            "src.api.discogs_api.DiscogsClient.__init__", lambda self, token=None: None
        )
        monkeypatch.setattr(
            "src.api.discogs_api.DiscogsClient.titres_des_parutions",
            lambda self, aid: ["Coup De Grisou"],
        )
        rt = _runtime(data_manager)
        a = _ajouter(rt, spotify_id="0ASLvbhdtNTgD3SRpYrWWi", discogs_id=442813)
        preuves = disco.preuves_du_premier_passage(rt, a)
        assert preuves == PreuvesProfil(
            REDBONG, ("Divisés (Pour mieux régner)",), ("Coup De Grisou",)
        )

    def test_une_source_muette_n_est_pas_une_liste_vide(self, data_manager, monkeypatch):
        from src.observability.issues import IssueKind, SansReponse

        async def muette(self, sid):
            raise SansReponse("spotify_pathfinder", IssueKind.TIMEOUT, "délai")

        monkeypatch.setattr(
            "src.api.spotify_pathfinder.SpotifyPathfinder.disques_de_l_artiste", muette
        )
        rt = _runtime(data_manager)
        a = _ajouter(rt, spotify_id="0ASLvbhdtNTgD3SRpYrWWi")
        assert disco.preuves_du_premier_passage(rt, a) == PreuvesProfil(REDBONG, None, None)

    def test_apres_le_premier_passage_plus_de_preuves(self, data_manager):
        rt = _runtime(data_manager)
        a = _ajouter(rt)
        disco.run(rt, a, OPTIONS, Hooks())
        assert disco.preuves_du_premier_passage(rt, a) is None


HORS = json.loads(
    (
        Path(__file__).parent / "fixtures" / "cassettes" / "parutions_hors_plateformes.json"
    ).read_text(encoding="utf-8")
)


class _MusicBrainz:
    def __init__(self):
        self.liens = []

    def artiste_par_lien(self, url):
        self.liens.append(url)
        return "4150ce83" if url.endswith("/442813") else None

    def parutions_de_l_artiste(self, mbid):
        assert mbid == "4150ce83"
        return HORS["musicbrainz"]["redbong"]


class _Discogs:
    def parutions_principales(self, artist_id):
        assert artist_id == 442813
        return HORS["discogs"]["redbong"]


def _discogs_muet(monkeypatch):
    """Les preuves du premier passage liraient les parutions Discogs en ligne."""
    from src.api.discogs_api import DiscogsClient

    monkeypatch.setattr(DiscogsClient, "titres_des_parutions", lambda *_: None)


class TestHorsPlateformes:
    """La discographie d'un artiste sans Genius ajoute ce que les plateformes
    n'ont pas (décision utilisateur 2026-12-19) : Redbong, 43 fiches Deezer,
    puis *Coup De Grisou* et *Coup De Grisou Remix* (CD seulement)."""

    @pytest.fixture
    def redbong(self, data_manager, monkeypatch):
        _discogs_muet(monkeypatch)
        mb = _MusicBrainz()
        monkeypatch.setattr(disco, "clients_hors_plateformes", lambda artist: (mb, _Discogs()))
        rt = _runtime(data_manager)
        return rt, _ajouter(rt, discogs_id=442813), mb

    def test_les_disques_absents_des_plateformes_sont_crees(self, data_manager, redbong):
        rt, a, mb = redbong
        bilan = disco.run(rt, a, OPTIONS, Hooks())
        assert bilan.complete, bilan.motif
        fiches = data_manager.get_artist_tracks(a.id)
        assert len(fiches) == 43 + 26
        assert mb.liens == ["https://www.discogs.com/artist/442813"]
        grisou = [t for t in fiches if t.album and t.album.lower() == "coup de grisou"]
        assert len(grisou) == 13
        lost = next(t for t in grisou if t.title == "Lost My Way")
        assert lost.duration == 799 and str(lost.release_date).startswith("2006")
        assert all(t.genius_id is None and t.deezer_id is None for t in grisou)

    def test_un_remix_nait_relie_a_son_original(self, data_manager, redbong):
        rt, a, _ = redbong
        disco.run(rt, a, OPTIONS, Hooks())
        fiches = data_manager.get_artist_tracks(a.id)
        remix = next(t for t in fiches if t.title == "Striptease (Rmx By DJ O'Legg)")
        assert remix.album == "Coup De Grisou Remix"
        assert [(r["type"], r["title"]) for r in remix.relationships] == [
            ("remix_of", "Striptease")
        ]

    def test_un_second_passage_ne_cree_rien(self, data_manager, redbong):
        rt, a, _ = redbong
        disco.run(rt, a, OPTIONS, Hooks())
        a = data_manager.get_artist_by_name("Redbong")
        bilan = disco.run(rt, a, OPTIONS, Hooks())
        assert bilan.nouveaux == 0
        assert len(data_manager.get_artist_tracks(a.id)) == 69

    def test_une_fiche_supprimee_ne_revient_pas_par_son_titre(
        self, data_manager, deleted, monkeypatch
    ):
        _discogs_muet(monkeypatch)
        monkeypatch.setattr(
            disco, "clients_hors_plateformes", lambda artist: (_MusicBrainz(), _Discogs())
        )
        rt = _runtime(data_manager, deleted=deleted)
        a = _ajouter(rt, discogs_id=442813)
        disco.run(rt, a, OPTIONS, Hooks())
        lost = next(t for t in data_manager.get_artist_tracks(a.id) if t.title == "Lost My Way")
        data_manager.delete_track(lost.id)
        deleted.add_deleted("Redbong", None, lost.title)
        a = data_manager.get_artist_by_name("Redbong")
        disco.run(rt, a, OPTIONS, Hooks())
        titres = {t.title for t in data_manager.get_artist_tracks(a.id)}
        assert "Lost My Way" not in titres and "Lost My Way (Rmx By B R OAD WAY)" in titres


CHAINE = json.loads(
    (Path(__file__).parent / "fixtures" / "cassettes" / "chaine_yeshightek.json").read_text(
        encoding="utf-8"
    )
)


class TestChaineDuLabel:
    """Après Deezer, MusicBrainz et Discogs, la chaîne du label déclarée
    (YES HIGH TECH) : dix lives de Redbong que rien d'autre ne porte."""

    @pytest.fixture
    def redbong(self, data_manager, monkeypatch):
        _discogs_muet(monkeypatch)
        monkeypatch.setattr(
            disco, "clients_hors_plateformes", lambda artist: (_MusicBrainz(), _Discogs())
        )
        lues = []

        def lire(chaine):
            lues.append(chaine)
            return CHAINE["videos"] if chaine == CHAINE["channel_id"] else []

        monkeypatch.setattr(disco, "lecteur_de_chaines", lambda: lire)
        rt = _runtime(data_manager)
        return rt, _ajouter(rt, discogs_id=442813), lues

    def test_les_lives_du_label_sont_crees_et_relies(self, data_manager, redbong):
        rt, a, lues = redbong
        bilan = disco.run(rt, a, OPTIONS, Hooks())
        assert bilan.complete, bilan.motif
        assert CHAINE["channel_id"] in lues
        fiches = data_manager.get_artist_tracks(a.id)
        assert len(fiches) == 43 + 26 + 10
        lost = next(t for t in fiches if t.title == "Lost My Way (Live)")
        assert [(r["type"], r["title"]) for r in lost.relationships] == [
            ("version_of", "Lost My Way")
        ]
        keski = next(t for t in fiches if t.title == "Keskiiiaa (Live)")
        assert keski.youtube_url_source == "chaine_declaree" and keski.duration == 236
        videos = data_manager.get_track_videos(keski.id)
        assert [(v.source, v.channel) for v in videos] == [("chaine_declaree", "YES HIGH TECH")]

    def test_un_second_passage_ne_cree_rien(self, data_manager, redbong):
        rt, a, _ = redbong
        disco.run(rt, a, OPTIONS, Hooks())
        a = data_manager.get_artist_by_name("Redbong")
        assert disco.run(rt, a, OPTIONS, Hooks()).nouveaux == 0
