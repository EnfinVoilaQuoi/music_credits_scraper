"""L'oracle d'identité Deezer : jamais le premier hit, jamais un homonyme sur une égalité.

Cas mesurés le 2026-09-21 : « Isha » rend d'abord 259696952 (5 fans) alors que
le nôtre est 1236609 ; « A2H » rend un artiste UK.
"""

import asyncio

import pytest

from src.models import Artist, Track
from src.services import deezer_identite as di


def _hit(id_, name, nb_album=1, nb_fan=1):
    return {"id": id_, "name": name, "nb_album": nb_album, "nb_fan": nb_fan}


class TestCandidatsExacts:
    def test_nom_exact_normalise_seulement(self):
        hits = [_hit(1, "ISHA"), _hit(2, "Isha"), _hit(3, "Isha Bel"), _hit(4, "Sounds of Isha")]
        assert [c.id for c in di.candidats_exacts("Isha", hits)] == [1, 2]

    def test_cle_album_jamais_vide(self):
        assert di.cle_album("…") == di.cle_album("...") == "..."
        assert di.cle_album("Bitume Caviar (vol.1)") == "bitume caviar vol1"


class TestDepartager:
    def test_candidat_unique_accepte_sans_recouvrement(self):
        (seul,) = di.candidats_exacts("Lucio Bukowski", [_hit(9, "Lucio Bukowski")])
        assert di.departager([seul]) is seul

    def test_pluralite_nette(self):
        a, b = di.CandidatDeezer(1, "Isha", recouvrement=6), di.CandidatDeezer(
            2, "ISHA", recouvrement=0
        )
        assert di.departager([a, b]) is a

    def test_egalite_ne_tranche_pas(self):
        a, b = di.CandidatDeezer(1, "A2H", recouvrement=0), di.CandidatDeezer(
            2, "A2H", recouvrement=0
        )
        assert di.departager([a, b]) is None
        a.recouvrement = b.recouvrement = 2
        assert di.departager([a, b]) is None


class _Client:
    def __init__(self, hits, albums_par_artiste, pistes=None):
        self.hits, self.albums, self.pistes = hits, albums_par_artiste, pistes or {}

    async def search_artists_async(self, http, name, limit=50):
        return self.hits

    async def get_artist_async(self, http, artist_id):
        return {"id": artist_id, "name": "x"} if artist_id in self.albums else None

    async def get_artist_albums_async(self, http, artist_id):
        return self.albums.get(artist_id, [])

    async def get_track_async(self, http, track_id, *, exiger=False):
        return self.pistes.get(track_id)


class _DM:
    def __init__(self, albums, tracks):
        self._albums, self._tracks, self.ecrit = albums, tracks, None

    def get_albums_for_artist(self, artist_id):
        return self._albums

    def get_artist_tracks(self, artist_id):
        return self._tracks

    def update_artist_deezer_id(self, artist_id, deezer_id):
        self.ecrit = deezer_id
        return True


def _artist(deezer_id=None, name="Isha"):
    a = Artist(name=name)
    a.id, a.deezer_id = 1, deezer_id
    return a


class TestResoudre:
    def test_isha_tranche_par_les_albums(self):
        client = _Client(
            [_hit(259696952, "Isha", 7, 5), _hit(1236609, "ISHA", 44, 84468)],
            {
                259696952: [{"id": 11, "title": "Dear. Me"}],
                1236609: [
                    {"id": 22, "title": "La Vie Augmente Vol. 1"},
                    {"id": 23, "title": "Bitume Caviar"},
                ],
            },
        )
        dm = _DM([{"title": "La vie augmente vol.1", "deezer_album_id": None}], [])
        t = Track(title="Durag")
        t.album = "Bitume Caviar"
        dm._tracks = [t]
        artist = _artist()

        assert asyncio.run(di.resoudre_async(client, None, dm, artist)) == 1236609
        assert dm.ecrit == 1236609 and artist.deezer_id == 1236609

    def test_id_d_album_en_base_pese_plus_que_tout(self):
        client = _Client(
            [_hit(1, "A2H"), _hit(2, "A2H")],
            {1: [{"id": 500, "title": "Zzz"}], 2: [{"id": 600, "title": "Yyy"}]},
        )
        dm = _DM([{"title": "Autre", "deezer_album_id": 600}], [])
        assert asyncio.run(di.resoudre_async(client, None, dm, _artist(name="A2H"))) == 2

    def test_egalite_remonte_les_candidats_sans_ecrire(self):
        client = _Client([_hit(1, "A2H"), _hit(2, "A2H")], {1: [], 2: []})
        dm = _DM([], [])
        with pytest.raises(di.ArtisteDeezerAmbigu) as exc:
            asyncio.run(di.resoudre_async(client, None, dm, _artist(name="A2H")))
        assert [c.id for c in exc.value.candidats] == [1, 2]
        assert dm.ecrit is None

    def test_memorise_court_circuite_la_recherche(self):
        client = _Client([], {})
        assert (
            asyncio.run(di.resoudre_async(client, None, _DM([], []), _artist(1236609))) == 1236609
        )

    def test_force_verifie_la_fiche_puis_ecrit(self):
        client = _Client([], {7: []})
        dm = _DM([], [])
        assert asyncio.run(di.resoudre_async(client, None, dm, _artist(), force_id=7)) == 7
        assert dm.ecrit == 7
        with pytest.raises(di.ArtisteDeezerAmbigu):
            asyncio.run(di.resoudre_async(client, None, dm, _artist(), force_id=99))

    def test_aucun_homonyme_exact(self):
        client = _Client([_hit(3, "Isha Bel")], {})
        with pytest.raises(di.ArtisteDeezerAmbigu):
            asyncio.run(di.resoudre_async(client, None, _DM([], []), _artist()))


class TestCandidatSeulSansPreuve:
    """The Graduates, 2026-11-13 : seul profil au nom exact, un groupe pop-rock
    sans rien en commun avec la base — 47 fiches d'homonyme créées d'office."""

    def test_seul_sans_recouvrement_va_a_l_humain(self):
        client = _Client(
            [_hit(392414, "The Graduates")],
            {392414: [{"id": 14838267, "title": "Up in Downtown"}]},
        )
        t = Track(title="Day ‘n’ Nite")
        t.album = "The Graduates EP"
        dm = _DM([], [t])
        with pytest.raises(di.ArtisteDeezerAmbigu) as exc:
            asyncio.run(di.resoudre_async(client, None, dm, _artist(name="The Graduates")))
        assert [c.id for c in exc.value.candidats] == [392414]
        assert dm.ecrit is None

    def test_seul_avec_un_disque_commun_accepte(self):
        client = _Client(
            [_hit(9, "Lucio Bukowski")], {9: [{"id": 1, "title": "L'art raffiné de l'ecchymose"}]}
        )
        t = Track(title="X")
        t.album = "L'art raffiné de l'ecchymose"
        dm = _DM([], [t])
        artist = _artist(name="Lucio Bukowski")
        assert asyncio.run(di.resoudre_async(client, None, dm, artist)) == 9

    def test_seul_sans_rien_a_comparer_accepte(self):
        client = _Client([_hit(9, "Lucio Bukowski")], {9: []})
        dm = _DM([], [Track(title="X")])
        artist = _artist(name="Lucio Bukowski")
        assert asyncio.run(di.resoudre_async(client, None, dm, artist)) == 9


class TestContributeursDesPistes:
    """Suikon Blaz AD, 2026-12-19 : seul profil au nom exact, un single, aucun
    disque en commun ; mais nos fiches Deezer le créditent en CONTRIBUTEUR."""

    @staticmethod
    def _fiches(n):
        out = []
        for i in range(n):
            t = Track(title=f"Feat {i}")
            t.album = f"Disque d'un autre {i}"
            t.deezer_id = 100 + i
            out.append(t)
        return out

    @staticmethod
    def _piste(principal, *contributeurs):
        return {
            "artist": {"id": principal},
            "contributors": [{"id": c} for c in (principal, *contributeurs)],
        }

    def test_seul_credite_par_la_majorite_des_pistes_accepte(self):
        pistes = {100: self._piste(5, 8910768), 101: self._piste(6, 8910768), 102: self._piste(7)}
        client = _Client([_hit(8910768, "Suikon Blaz AD")], {8910768: []}, pistes)
        dm = _DM([], self._fiches(3))
        artist = _artist(name="Suikon Blaz AD")
        assert asyncio.run(di.resoudre_async(client, None, dm, artist)) == 8910768

    def test_seul_credite_par_une_minorite_va_a_l_humain(self):
        pistes = {100: self._piste(5, 12053950), 101: self._piste(6), 102: self._piste(7)}
        client = _Client([_hit(12053950, "Paco")], {12053950: []}, pistes)
        dm = _DM([], self._fiches(3))
        with pytest.raises(di.ArtisteDeezerAmbigu):
            asyncio.run(di.resoudre_async(client, None, dm, _artist(name="Paco")))
        assert dm.ecrit is None

    def test_les_contributeurs_departagent_deux_candidats(self):
        pistes = {100: self._piste(5, 2), 101: self._piste(6, 2, 3)}
        client = _Client([_hit(2, "Isha"), _hit(3, "Isha")], {2: [], 3: []}, pistes)
        dm = _DM([], self._fiches(2))
        assert asyncio.run(di.resoudre_async(client, None, dm, _artist())) == 2


class TestProfilRefuse:
    """« Pas sur Deezer » (2026-11-14) : The Graduates (392414, groupe pop-rock),
    La Confrérie, les profils VIDES de Delusional Thomas, Cool Connexion et Larry
    Fisherman finissaient « ambigus » à chaque run identité."""

    @pytest.fixture
    def refuses(self, monkeypatch):
        import src.utils.corrections_fiches as cf

        table: dict[str, set[int]] = {}
        monkeypatch.setattr(cf, "profils_deezer_refuses", lambda nom: table.get(nom, set()))
        return table

    def test_tous_refuses_pas_sur_deezer(self, refuses):
        refuses["The Graduates"] = {392414}
        client = _Client([_hit(392414, "The Graduates")], {392414: []})
        dm = _DM([], [])
        with pytest.raises(di.ArtistePasSurDeezer) as exc:
            asyncio.run(di.resoudre_async(client, None, dm, _artist(name="The Graduates")))
        assert exc.value.refuses == {392414} and dm.ecrit is None

    def test_un_nouveau_profil_reste_candidat(self, refuses):
        refuses["The Graduates"] = {392414}
        client = _Client(
            [_hit(392414, "The Graduates"), _hit(777, "The Graduates")],
            {392414: [], 777: [{"id": 5, "title": "The Graduates EP"}]},
        )
        t = Track(title="Day ‘n’ Nite")
        t.album = "The Graduates EP"
        dm = _DM([], [t])
        artist = _artist(name="The Graduates")
        assert asyncio.run(di.resoudre_async(client, None, dm, artist)) == 777

    def test_profil_memorise_puis_refuse_s_efface(self, refuses):
        refuses["Delusional Thomas"] = {166097197}
        client = _Client([_hit(166097197, "Delusional Thomas")], {166097197: []})
        dm = _DM([], [])
        artist = _artist(166097197, name="Delusional Thomas")
        with pytest.raises(di.ArtistePasSurDeezer):
            asyncio.run(di.resoudre_async(client, None, dm, artist))
        assert dm.ecrit is None and artist.deezer_id is None

    def test_sans_refus_aucun_candidat_reste_ambigu(self, refuses):
        client = _Client([], {})
        with pytest.raises(di.ArtisteDeezerAmbigu) as exc:
            asyncio.run(di.resoudre_async(client, None, _DM([], []), _artist()))
        assert not isinstance(exc.value, di.ArtistePasSurDeezer)
