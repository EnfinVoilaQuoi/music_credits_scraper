"""Les gestes de la fiche, sans fenêtre (G10 de la revue du 2026-12-22)."""

import pytest

from src.models import Artist, Track
from src.services import gestes_fiche as g
from src.utils import corrections_fiches as cf
from src.utils import youtube_integration as yi
from src.utils.deleted_tracks_manager import DeletedTracksManager

SID = "a" * 22
VIDEO = "abcdefghijk"


@pytest.fixture(autouse=True)
def _sans_recherche(monkeypatch):
    """`reject_youtube_link` purge le cache de recherche : pas de client réel."""

    class Chercheur:
        def forget(self, *_):
            pass

    monkeypatch.setattr(yi.youtube_integration, "_searcher", Chercheur())


@pytest.fixture
def fiche(data_manager):
    artiste = Artist(name="Isha")
    artiste.id = data_manager.save_artist(artiste)
    t = Track(title="Ailleurs", artist=artiste, genius_id=7, album="La vie augmente")
    t.spotify_id, t.deezer_id = SID, 42
    data_manager.save_track(t)
    return t


def _relire(dm, track) -> Track | None:
    return next((t for t in dm.get_artist_tracks(track.artist.id) if t.id == track.id), None)


class TestSaisie:
    def test_lire(self):
        m = g.lire_mesures(" 94,6 ", "G# minor", "1:02:03")
        assert (m.bpm, m.duree) == (95, 3723) and m.tonalite[2]
        assert g.lire_mesures("", "", "204").duree == 204
        assert not g.lire_mesures("", " ", "")

    @pytest.mark.parametrize(
        "saisie",
        [("vite",), ("0",), ("inf",), ("", "bizarre"), ("", "", "3:xx"), ("", "", "-4")],
    )
    def test_une_valeur_incomprise_leve(self, saisie):
        with pytest.raises(g.SaisieInvalide):
            g.lire_mesures(*saisie)

    def test_titre_deja_pris_n_ecrit_pas_les_mesures(self, data_manager, fiche):
        autre = Track(title="Pris", artist=fiche.artist, genius_id=8)
        data_manager.save_track(autre)
        with pytest.raises(g.SaisieInvalide, match="Pris"):
            g.saisir(data_manager, fiche, "Pris", g.lire_mesures("95"))
        assert _relire(data_manager, fiche).audio.bpm is None

    def test_saisir_tout(self, data_manager, fiche):
        texte = g.saisir(data_manager, fiche, "Ailleurs (bis)", g.lire_mesures("95"))
        assert "Titre = Ailleurs (bis)" in texte and "BPM = 95" in texte
        relu = _relire(data_manager, fiche)
        assert (relu.title, relu.audio.bpm) == ("Ailleurs (bis)", 95)


class TestDecisions:
    def test_un_id_refuse_part_et_se_montre_puis_se_leve(self, data_manager, fiche):
        g.refuser(data_manager, fiche.artist, fiche, g.SPOTIFY, SID)
        relu = _relire(data_manager, fiche)
        assert relu.spotify_id is None
        (refus,) = g.decisions_de(relu).refus
        assert (refus.nature, refus.valeur, refus.a_la_main) == (g.SPOTIFY, SID, True)
        g.retablir(data_manager, relu, g.SPOTIFY, refus.valeur, etait_refuse=True)
        assert g.decisions_de(relu) == g.RIEN_DE_TRANCHE
        assert _relire(data_manager, fiche).spotify_id is None, "lever un refus ne repose rien"
        with pytest.raises(LookupError):
            g.retablir(data_manager, relu, g.SPOTIFY, SID, etait_refuse=True)

    def test_un_refus_pose_chez_deux_soeurs_se_montre_une_fois(self, data_manager, fiche):
        autre = Artist(name="Limsa")
        autre.id = data_manager.save_artist(autre)
        soeur = Track(title="Ailleurs", artist=autre, genius_id=7)
        data_manager.save_track(soeur)
        cf.memoriser_video_refusee(soeur, VIDEO, origine="une règle")
        cf.memoriser_video_refusee(fiche, VIDEO)
        (refus,) = g.decisions_de(fiche).refus
        assert refus.a_la_main
        g.retablir(data_manager, fiche, g.VIDEO, VIDEO, etait_refuse=True)
        assert not cf.videos_refusees(fiche) and not cf.videos_refusees(soeur)

    def test_accepter_puis_refuser_ne_laisse_pas_les_deux(self, data_manager, fiche):
        g.confirmer(data_manager, fiche, g.SPOTIFY, SID)
        assert g.decisions_de(fiche).ids_acceptes == {SID}
        g.refuser(data_manager, fiche.artist, fiche, g.SPOTIFY, SID)
        d = g.decisions_de(fiche)
        assert not d.ids_acceptes and len(d.refus) == 1

    def test_deezer(self, data_manager, fiche):
        g.refuser(data_manager, fiche.artist, fiche, g.DEEZER, 42)
        assert _relire(data_manager, fiche).deezer_id is None
        assert cf.deezer_refuses(fiche) == {42}

    def test_video_choisie_refusee_reprise(self, data_manager, fiche):
        url = f"https://www.youtube.com/watch?v={VIDEO}"
        g.poser_lien_youtube(data_manager, fiche, url)
        assert _relire(data_manager, fiche).youtube_url_source == "manual"
        g.refuser(data_manager, fiche.artist, fiche, g.VIDEO, VIDEO)
        assert _relire(data_manager, fiche).youtube_url is None
        g.confirmer(data_manager, fiche, g.VIDEO, VIDEO)
        assert not cf.videos_refusees(fiche), "la choisir de nouveau lève son refus"
        g.retablir(data_manager, fiche, g.VIDEO, VIDEO, etait_refuse=False)
        relu = _relire(data_manager, fiche)
        assert relu.youtube_url is None and not relu.videos and not cf.videos_refusees(relu)

    def test_lien_invalide(self, data_manager, fiche):
        with pytest.raises(g.SaisieInvalide):
            g.poser_lien_youtube(data_manager, fiche, "https://example.org")

    def test_certif_refusee_se_leve_par_sa_cle(self, data_manager, fiche):
        entree = {
            "body": "SNEP",
            "title": "AILLEURS",
            "certification": "Or",
            "certification_date": "2022-01-02",
        }
        data_manager.record_certifications(fiche.id, [entree], [])
        fiche.certs.entries = [entree]
        g.refuser(data_manager, fiche.artist, fiche, g.CERTIF, entree)
        assert not _relire(data_manager, fiche).certs.entries
        (refus,) = g.decisions_de(fiche).refus
        assert refus.libelle.startswith("SNEP • Or")
        g.retablir(data_manager, fiche, g.CERTIF, refus.valeur, etait_refuse=True)
        assert not cf.certifs_refusees(fiche)

    def test_lrc_refuse_se_leve_sans_son_texte(self, data_manager, fiche):
        cf.memoriser_lrc_refuse(fiche, "[00:01.00] autre chose")
        (refus,) = g.decisions_de(fiche).refus
        g.retablir(data_manager, fiche, g.LRC, refus.valeur, etait_refuse=True)
        assert not cf.lrc_refuses(fiche)


class TestParutions:
    def _titres(self, dm, fiche):
        return {p["title"] for p in dm.get_track_releases(fiche.id)}

    def test_retirer_se_retient_et_rattacher_leve_le_refus(self, data_manager, fiche):
        g.rattacher_parution(data_manager, fiche, " Compile ", tiers=True, credite="Booska-P")
        (p,) = [x for x in data_manager.get_track_releases(fiche.id) if x["title"] == "Compile"]
        assert (p["scope"], p["credited_artist_name"]) == ("appearance", "Booska-P")
        g.retirer_parution(data_manager, fiche.artist, fiche, p)
        assert "Compile" not in self._titres(data_manager, fiche)
        assert cf.parutions_refusees(fiche)
        g.rattacher_parution(data_manager, fiche, "Compile", tiers=True)
        assert "Compile" in self._titres(data_manager, fiche)
        assert not cf.parutions_refusees(fiche)

    def test_sans_titre(self, data_manager, fiche):
        with pytest.raises(g.SaisieInvalide):
            g.rattacher_parution(data_manager, fiche, "  ")

    def test_remplacantes_du_seul_album_repere(self):
        ps = [
            {"id": 1, "title": "Album", "scope": "own"},
            {"id": 2, "title": "Réédition", "scope": "own"},
            {"id": 3, "title": "Compile", "scope": "appearance"},
        ]
        assert [p["id"] for p in g.remplacantes(ps, 1, "ALBUM")] == [2]
        assert g.remplacantes(ps, 2, "Album") == [] and g.remplacantes(ps, 1, None) == []


class TestSupprimer:
    @pytest.fixture
    def supprimes(self, tmp_path):
        m = DeletedTracksManager()
        m.deleted_tracks_dir = tmp_path
        return m

    def test_sauvegarde_d_abord_et_page_retenue(self, data_manager, fiche, supprimes):
        vues = []
        g.supprimer(
            data_manager,
            supprimes,
            fiche.artist,
            fiche,
            lambda: vues.append(_relire(data_manager, fiche) is not None),
        )
        assert vues == [True] and _relire(data_manager, fiche) is None
        assert supprimes.load_deleted_ids("Isha") == {7}

    def test_une_fiche_sans_page_genius_se_retient_par_sa_piste_deezer(
        self, data_manager, fiche, supprimes
    ):
        """La discographie d'un artiste sans page Genius la recréerait depuis Deezer."""
        sans_page = Track(title="Sans page", artist=fiche.artist)
        sans_page.deezer_id = 43
        data_manager.save_track(sans_page)
        g.supprimer(data_manager, supprimes, fiche.artist, sans_page)
        assert supprimes.load_deleted_deezer_ids("Isha") == {43}
        assert supprimes.load_deleted_ids("Isha") == set()

    def test_sans_sauvegarde_rien_ne_part(self, data_manager, fiche, supprimes):
        def rate():
            raise RuntimeError("disque plein")

        with pytest.raises(RuntimeError):
            g.supprimer(data_manager, supprimes, fiche.artist, fiche, rate)
        assert _relire(data_manager, fiche) is not None
