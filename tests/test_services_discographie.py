"""Service discographie (`src/services/discographie.py`).

Ces règles vivaient dans une closure GUI (`retrieval.py`) et n'étaient
testables qu'en cliquant : dédup à trois niveaux, préservation des données
enrichies à la fusion, reprise de `track.id`, historique des suppressions,
ordre save → record_pending, honnêteté du bilan sur arrêt demandé.
"""

from types import SimpleNamespace

import pytest

from src.models import Artist, Track
from src.models.track import Credit, CreditRole
from src.services import discographie as disco
from src.services.runtime import Hooks, Runtime


def _t(title, *, gid=None, album=None, tid=None):
    t = Track(title=title, artist=Artist(name="A"), genius_id=gid, album=album)
    t.id = tid
    return t


class TestFusionner:
    def test_niveau_1_genius_id(self):
        exist = _t("Ancien titre", gid=10, tid=1)
        nouveau = _t("Titre renommé", gid=10)
        f = disco.fusionner([nouveau], [exist])
        assert (f.nouveaux, f.mis_a_jour) == (0, 1) and nouveau.id == 1

    def test_l_album_de_la_base_revient_a_la_page_non_relue(self):
        """MàJ (2026-11-22) : sans album sur l'objet, la pose des certifs
        avant le save vidait les certifs d'album (Dosseh 68 → 0)."""
        exist = _t("Milli'", gid=10, album="YURI", tid=1)
        nouveau = _t("Milli'", gid=10)
        disco.fusionner([nouveau], [exist])
        assert nouveau.album == "YURI"
        relu = _t("Milli'", gid=10, album="YURI (Réédition)")
        disco.fusionner([relu], [exist])
        assert relu.album == "YURI (Réédition)"

    def test_niveau_2_titre_album(self):
        exist = _t("Mood", album="Album", tid=2)
        nouveau = _t("mood ", gid=99, album="ALBUM")
        disco.fusionner([nouveau], [exist])
        assert nouveau.id == 2

    def test_niveau_3_titre_seul_prend_le_plus_complet(self):
        # Albums différents du nouveau (sans album) : le niveau 2 ne matche pas,
        # c'est bien le niveau 3 (titre seul) qui départage.
        pauvre = _t("Boss", tid=3, album="Y")
        riche = _t("BOSS", tid=4, album="X")
        riche.audio.bpm = 90
        nouveau = _t("boss", gid=5)
        f = disco.fusionner([nouveau], [pauvre, riche])
        assert nouveau.id == 4 and f.doublons_evites == 1

    def test_un_homonyme_d_un_autre_genius_id_n_est_pas_repris(self):
        """Lucio « Freestyle n°3 » et celui de Mani Deïz (feat. Lucio) : deux
        pages Genius. Reprendre l'id de la fiche Lucio faisait réécrire sa fiche
        avec l'autre morceau (e36)."""
        lucio = _t("Freestyle n°3", gid=138641, album="Autistic Machine", tid=1)
        mani = _t("Freestyle n°3", gid=243762, album="Autistic Machine")
        f = disco.fusionner([mani], [lucio])
        assert (f.nouveaux, f.mis_a_jour) == (1, 0) and mani.id is None

    def test_une_fiche_sans_genius_id_est_adoptee(self):
        deezer = _t("Durag", tid=7)
        genius = _t("Durag", gid=111)
        disco.fusionner([genius], [deezer])
        assert genius.id == 7

    def test_une_fiche_sans_genius_id_n_est_adoptee_qu_une_fois(self):
        """Kanye « Reborn » : KIDS SEE GHOSTS puis la cover de Dirty Nice se
        rattachaient tous deux à la même fiche Deezer."""
        deezer = _t("Reborn", tid=9918)
        ksg = _t("Reborn", gid=3720970)
        cover = _t("Reborn", gid=4286164)
        f = disco.fusionner([ksg, cover], [deezer])
        assert ksg.id == 9918 and cover.id is None
        assert (f.nouveaux, f.mis_a_jour) == (1, 1)

    def test_un_titre_generique_ne_s_adopte_que_dans_son_album(self):
        """« Interlude » : un par projet — jamais rapproché par le titre seul."""
        deezer = _t("Interlude", album="Qui sème le vent récolte le tempo", tid=9)
        autre = _t("Interlude", gid=5, album="Paradisiaque")
        assert disco.fusionner([autre], [deezer]).nouveaux == 1 and autre.id is None
        sien = _t("Interlude", gid=6, album="Qui Sème Le Vent Récolte Le Tempo")
        assert disco.fusionner([sien], [deezer]).mis_a_jour == 1 and sien.id == 9

    @pytest.mark.parametrize(
        ("en_base", "genius"),
        [
            ("J'observe et je retiens", "J’observe et je retiens"),
            ("Pornostar (feat. Driver)", "Pornostar"),
            ("Car Tu Portes Mon Nom (Live 2006)", "Car tu portes mon nom - Live 2006"),
            ("La Boulette (Pt. 2; Live 2006)", "La Boulette - Pt. 2 - Live 2006"),
            ("Mové Lang Remix", "Mové lang (Remix)"),
            ("Cœur propre & mains sales", "Coeur propre & mains sales"),
            ("3 G", "3G"),
            ("A V L D", "AVLD"),
        ],
    )
    def test_niveau_4_titre_equivalent_d_une_autre_graphie(self, en_base, genius):
        """CORRECTIFS 1.1 (2026-10-09) : la complétion des tracklists Genius
        doublait les fiches créées par les écarts Deezer à une apostrophe près."""
        deezer = _t(en_base, tid=9637)
        page = _t(genius, gid=4589960)
        f = disco.fusionner([page], [deezer])
        assert page.id == 9637 and (f.nouveaux, f.mis_a_jour) == (0, 1)

    def test_niveau_4_jamais_une_autre_version(self):
        deezer = _t("Téléphone (Extrait de CRCLR MVT SAISON II)", tid=9743)
        page = _t("Téléphone", gid=6783685)
        assert disco.fusionner([page], [deezer]).nouveaux == 1 and page.id is None

    def test_niveau_4_jamais_une_fiche_qui_a_sa_page(self):
        autre_page = _t("J'observe et je retiens", gid=1, tid=5)
        page = _t("J’observe et je retiens", gid=2)
        assert disco.fusionner([page], [autre_page]).nouveaux == 1 and page.id is None

    def test_niveau_4_ambigu_ne_choisit_pas(self):
        a = _t("L'histoire", album="A", tid=1)
        b = _t("L'histoire", album="B", tid=2)
        page = _t("L’histoire", gid=3)
        assert disco.fusionner([page], [a, b]).nouveaux == 1 and page.id is None
        page_b = _t("L’histoire", gid=4, album="B")
        disco.fusionner([page_b], [a, b])
        assert page_b.id == 2

    @pytest.mark.parametrize(
        ("en_base", "genius"),
        [("Intro (Adamant-ium)", "Intro"), ("Intro", "Intro (Adamant-ium)")],
    )
    def test_niveau_4_generique_nomme_par_son_disque(self, en_base, genius):
        """Shurik'n, 2026-10-22 : « Intro (Adamant-ium) » (sans page) et la page
        « Intro » du même disque — la disco créait un doublon (même ISRC, mêmes
        ID Deezer et Spotify) faute de retirer le disque du titre."""
        sans_page = _t(en_base, album="Adamant-ium", tid=12087)
        page = _t(genius, gid=2905127, album="Adamant-ium")
        f = disco.fusionner([page], [sans_page])
        assert page.id == 12087 and (f.nouveaux, f.mis_a_jour) == (0, 1)

    def test_niveau_4_le_disque_d_un_autre_titre_ne_compte_pas(self):
        """Le groupe final n'est retiré que s'il nomme le disque de la fiche."""
        sans_page = _t("Intro (Adamant-ium)", album="Autre disque", tid=1)
        page = _t("Intro", gid=2, album="Autre disque")
        assert disco.fusionner([page], [sans_page]).nouveaux == 1 and page.id is None

    def test_niveau_4_generique_dans_son_album_seulement(self):
        deezer = _t("Intro’", album="Autre", tid=1)
        page = _t("Intro'", gid=2, album="Projet")
        assert disco.fusionner([page], [deezer]).nouveaux == 1

    def test_roles_connus_pour_maj(self):
        """MàJ : la vérification au détail des rôles secondaires n'est payée que
        pour les morceaux nouveaux (2026-09-24)."""
        cover = _t("Heartless", gid=1)
        cover.is_featuring, cover.secondary_role = True, "Cover"
        feat = _t("Company", gid=2)
        feat.is_featuring = True
        roles = disco.roles_connus_pour_maj([cover, feat, _t("Solo", gid=3), _t("Deezer")])
        assert roles == {1: ("secondary", "Cover"), 2: ("feat", None), 3: ("primary", None)}

    def test_nouveau_compte_comme_nouveau(self):
        f = disco.fusionner([_t("Inédit", gid=1)], [_t("Autre", gid=2, tid=9)])
        assert (f.nouveaux, f.mis_a_jour) == (1, 0)

    def test_preserve_ce_que_genius_ne_fournit_pas(self):
        exist = _t("T", gid=1, tid=1)
        exist.audio.bpm, exist.audio.musical_key = 120, "C major"
        exist.lyrics.text, exist.lyrics.present = "la la", True
        exist.credits = [Credit(name="P", role=CreditRole.PRODUCER)]
        exist.certs.entries = [{"level": "Or"}]
        nouveau = _t("T", gid=1)
        disco.fusionner([nouveau], [exist])
        assert nouveau.audio.bpm == 120 and nouveau.audio.musical_key == "C major"
        assert nouveau.lyrics.text == "la la" and nouveau.lyrics.present
        assert nouveau.credits == exist.credits and nouveau.certs.entries == exist.certs.entries

    def test_ne_remplace_pas_ce_que_le_nouveau_porte(self):
        exist = _t("T", gid=1, tid=1)
        exist.credits = [Credit(name="Ancien", role=CreditRole.PRODUCER)]
        nouveau = _t("T", gid=1)
        nouveau.credits = [Credit(name="Frais", role=CreditRole.PRODUCER)]
        disco.fusionner([nouveau], [exist])
        assert nouveau.credits[0].name == "Frais"

    def test_should_stop_interrompt(self):
        f = disco.fusionner([_t("a"), _t("b")], [], should_stop=lambda: True)
        assert f.nouveaux == 0


class TestKnownGeniusIds:
    def test_search_auto_ne_compte_pas_comme_complet(self):
        t = _t("T", gid=1, album="A")
        t.spotify_id, t.youtube_url = "sp", "yt"
        t.youtube_url_source = "search_auto"
        assert disco.known_genius_ids_pour_maj([t]) == set()
        t.youtube_url_source = "genius_media"
        assert disco.known_genius_ids_pour_maj([t]) == {1}


class _DM:
    def __init__(self, existants):
        self.existants = existants
        self.journal = []
        self.next_id = 100

    def noms_de_lartiste(self, artist_id, nom):
        return {nom}

    def noms_des_formations(self, artist_id):
        return set()

    def get_artist_relations(self, artist_id, status="confirmed"):
        return []

    def save_track(self, t):
        if t.id is None:
            t.id = self.next_id
            self.next_id += 1
        self.journal.append(("save", t.title))

    def record_pending(self, t):
        self.journal.append(("pending", t.title))

    def certifications_non_enregistrees(self, tracks):
        return []

    def get_artist_edition_genius_ids(self, artist_id):
        return set()

    def get_artist_by_name(self, nom):
        return None

    def deezer_ids_des_artistes(self):
        return {"Booba": 2}

    def get_artist_tracks(self, aid):
        return self.existants + [t for t in self.saved_new()]

    def saved_new(self):
        return []

    def set_artist_image_path(self, *a):
        pass


def _runtime(dm, nouveaux, deleted=frozenset()):
    genius = SimpleNamespace(
        get_artist_songs=lambda *a, **k: list(nouveaux), apply_song_metadata=lambda t: False
    )
    deleted_mgr = SimpleNamespace(
        load_deleted_ids=lambda nom: set(deleted), remove_deleted=lambda nom, gid: None
    )
    return Runtime(
        data_manager=dm, genius_api=genius, data_enricher=None, deleted=deleted_mgr, disabled=None
    )


@pytest.fixture(autouse=True)
def _sans_effets(monkeypatch):
    monkeypatch.setattr(
        "src.utils.database_backup.get_backup_manager",
        lambda: SimpleNamespace(create_backup=lambda tag: None),
    )
    monkeypatch.setattr("src.utils.certification_enricher.apply_certifications", lambda *a, **k: 0)
    # Sans lui, `run()` instanciait le VRAI CertMatcher : 17 s par test à
    # charger les CSV de `data/certifications/` (interdit, et lent).
    monkeypatch.setattr("src.utils.cert_matcher.get_cert_matcher", lambda: None)


class TestRun:
    def test_ordre_save_puis_record_pending_par_morceau(self):
        artist = Artist(name="A", genius_id=1)
        artist.id = 1
        artist.tracks = []
        dm = _DM([])
        bilan = disco.run(
            _runtime(dm, [_t("x", gid=1), _t("y", gid=2)]),
            artist,
            disco.OptionsDisco(download_images=False),
            Hooks(),
        )
        assert dm.journal == [("save", "x"), ("pending", "x"), ("save", "y"), ("pending", "y")]
        assert bilan.complete and bilan.sauves == 2 and bilan.nouveaux == 2

    def test_une_liste_coupee_rend_l_etape_incomplete(self, monkeypatch):
        """Et n'envoie pas constater les pages « disparues » (D5, 2026-12-22 :
        350 requêtes pour une coupure à la page 2)."""
        from src.api.genius_api import MorceauxListes

        constats = []
        monkeypatch.setattr(
            disco, "_constater_les_pages_mortes", lambda *a: constats.append(1) or []
        )
        artist = Artist(name="A", genius_id=1)
        artist.id = 1
        artist.tracks = []
        liste = MorceauxListes([_t("x", gid=1)])
        rt = _runtime(_DM([]), [])
        rt.genius_api.get_artist_songs = lambda *a, **k: liste
        options = disco.OptionsDisco(download_images=False, include_features=True)
        assert disco.run(rt, artist, options, Hooks()).complete and constats == [1]

        liste.coupee = "page 2 : ConnectionError"
        bilan = disco.run(rt, artist, options, Hooks())
        assert not bilan.complete and "coupée" in bilan.motif and constats == [1]

    def test_supprimes_ignores_quand_respect_deleted(self):
        artist = Artist(name="A", genius_id=1)
        artist.id = 1
        artist.tracks = []
        dm = _DM([])
        bilan = disco.run(
            _runtime(dm, [_t("x", gid=1), _t("y", gid=2)], deleted={2}),
            artist,
            disco.OptionsDisco(download_images=False),
            Hooks(),
        )
        assert bilan.supprimes_ignores == 1 and [j[1] for j in dm.journal] == ["x", "x"]

    def test_la_pose_des_certifs_recoit_les_groupes(self, monkeypatch):
        """Comme l'étape certifs : sans les groupes, la discographie retirait
        les certifs d'album de Casseurs Flowters chez OrelSan (2026-11-22)."""
        recu = {}
        monkeypatch.setattr(
            "src.utils.certification_enricher.apply_certifications",
            lambda *a, **k: recu.update(k) or 0,
        )
        # Avec un ID Genius, la fin de discographie pose aussi ceux des formations.
        monkeypatch.setattr(
            "src.services.formations_genius.poser_ids_genius",
            lambda *a, **k: SimpleNamespace(poses=[], signales=[]),
        )
        artist = Artist(name="OrelSan", genius_id=1)
        artist.id = 1
        artist.tracks = []
        dm = _DM([])
        dm.noms_des_formations = lambda aid: {"Casseurs Flowters", "Collectif X"}
        dm.get_artist_relations = lambda aid, status="confirmed": [
            SimpleNamespace(
                kind="member_of",
                formation="groupe",
                related_name="Casseurs Flowters",
                related_artist_id=None,
            ),
            SimpleNamespace(
                kind="member_of",
                formation="collectif",
                related_name="Collectif X",
                related_artist_id=None,
            ),
        ]
        disco.run(
            _runtime(dm, [_t("x", gid=1)]),
            artist,
            disco.OptionsDisco(download_images=False),
            Hooks(),
        )
        assert recu["groupes"] == ("Casseurs Flowters",)

    def test_aucun_morceau_rend_un_bilan_incomplet(self):
        artist = Artist(name="A", genius_id=1)
        artist.id = 1
        artist.tracks = []
        bilan = disco.run(_runtime(_DM([]), []), artist, disco.OptionsDisco(), Hooks())
        assert not bilan.complete and "aucun" in bilan.motif

    def test_arret_pendant_les_details_ecrit_les_fiches_lues(self):
        """Un run coupé a écrit ce qu'il a lu — il n'est PAS complet, et les
        pages non lues attendent le run suivant (2026-12-06)."""
        artist = Artist(name="A", genius_id=1)
        artist.id = 1
        artist.tracks = []
        dm = _DM([])
        appels = {"n": 0}

        def stop():
            appels["n"] += 1
            return appels["n"] > 1  # le détail de « x » est lu, pas celui de « y »

        bilan = disco.run(
            _runtime(dm, [_t("x", gid=1), _t("y", gid=2)]),
            artist,
            disco.OptionsDisco(download_images=False),
            Hooks(should_stop=stop),
        )
        assert not bilan.complete and "arrêt" in bilan.motif
        assert ("save", "x") in dm.journal and ("save", "y") not in dm.journal
        assert bilan.sauves == 1


class TestTracklists:
    """Les titres de l'album de l'artiste signés par un autre (2026-09-24)."""

    def _run(self, options):
        artist = Artist(name="MC Solaar", genius_id=1310)
        artist.id = 1
        artist.tracks = []
        dm = _DM([])
        prefill = []
        genius = SimpleNamespace(
            get_artist_songs=lambda *a, **k: [_t("Caroline", gid=31147, album="Qui sème")],
            album_du_morceau=lambda sid: {
                "id": 12001,
                "name": "Qui sème",
                "primary_artist_ids": {1310},
            },
            tracklist_album=lambda aid: [
                {
                    "number": 1,
                    "song": {
                        "id": 378624,
                        "title": "Intro",
                        "primary_artist": {"id": 9, "name": "Jimmy Jay"},
                    },
                },
                {
                    "number": 10,
                    "song": {
                        "id": 31147,
                        "title": "Caroline",
                        "primary_artist": {"id": 1310, "name": "MC Solaar"},
                    },
                },
            ],
            apply_song_metadata=lambda t: prefill.append(t.title),
        )
        runtime = Runtime(
            data_manager=dm,
            genius_api=genius,
            data_enricher=None,
            deleted=SimpleNamespace(load_deleted_ids=lambda nom: set()),
            disabled=None,
        )
        return disco.run(runtime, artist, options, Hooks()), dm, prefill

    def test_le_titre_manquant_est_sauve_et_compte(self, monkeypatch):
        monkeypatch.setattr("src.config.DELAY_BETWEEN_REQUESTS", 0)
        bilan, dm, prefill = self._run(disco.OptionsDisco(download_images=False))
        assert ("save", "Intro") in dm.journal and bilan.titres_album == 1
        assert prefill == ["Caroline", "Intro"]  # le détail de la liste, puis de la tracklist
        assert "1 titre(s) d'album" in disco.resume(bilan, Artist(name="MC Solaar"))

    def test_no_tracklists_n_appelle_rien(self):
        options = disco.OptionsDisco(download_images=False, tracklists=False)
        bilan, dm, _ = self._run(options)
        assert ("save", "Intro") not in dm.journal and bilan.titres_album == 0


def test_une_page_d_edition_est_notee_sur_l_original():
    """Décision 2026-09-24 : « Impossible (Radio Edit) » n'ouvre pas de fiche,
    il devient une édition d'« Impossible » (page Genius comprise)."""

    class _DM:
        def __init__(self):
            self.editions = []

        def record_track_edition(self, track_id, label, **champs):
            self.editions.append((track_id, label, champs.get("genius_id")))
            return True

    dm = _DM()
    original = _t("Impossible", gid=1, tid=10)
    radio = _t("Impossible (Radio Edit)", gid=2)
    autre = _t("Nouveau", gid=3)
    gardes, n = disco._rattacher_editions(dm, [radio, autre], [original])
    assert gardes == [autre] and n == 1
    assert dm.editions == [(10, "Radio Edit", 2)]
