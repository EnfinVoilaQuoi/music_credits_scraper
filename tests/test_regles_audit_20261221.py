"""Règles issues de l'audit complet du 2026-12-21, sur les cas réels de la base.

Aucune base, aucun réseau : des fiches et des contextes en mémoire."""

from datetime import datetime
from types import SimpleNamespace

import pytest

from src.enrichment.observation import Observation
from src.models import Artist, Track
from src.models.track import Credit, CreditRole
from src.services import ecarts_deezer as ed
from src.services import politiques_revue as pol
from src.services import revue
from src.utils.spotify_identity import identite_concorde

_A = Artist(name="Outkast")
_LU = datetime(2026, 12, 21, 12, 0)


def _t(titre="X", tid=1, artiste=None, **kw):
    t = Track(title=titre, artist=Artist(name=artiste) if artiste else _A)
    t.id = tid
    t.durees_editions = ()
    for k, v in kw.items():
        setattr(t, k, v)
    return t


def _cas(detecteur, track=None, preuves=None):
    return revue.Cas(detecteur, track.id if track else None, "M", "", 0, preuves or {}, "k")


def _ecart(titre, duree, disque, matched_by=None, piste_id=900):
    return {
        "ecart": {
            "piste": {"id": piste_id, "title": titre, "duration": duree},
            "album": {"id": 5, "title": disque, "artist_id": 7, "record_type": "album"},
            "matched_by": matched_by,
        }
    }


class TestAudioConfirmeLId:
    """La page Deezer de la fiche est un autre fichier ; l'audio YouTube lu par
    son ID a la durée de Spotify, au même titre : l'ID est juste."""

    @staticmethod
    def _juger(titre, duree, servi, duree_servie, artiste="ScHoolboy Q", **obs):
        t = _t(titre, artiste=artiste, duration=duree, durations_observees=obs)
        return identite_concorde(
            t, {"name": servi, "artists": [artiste], "duration": duree_servie}
        )[0]

    def test_numb_numb_juice(self):
        assert self._juger("Numb Numb Juice", 116, "Numb Numb Juice", 107, deezer=116, youtube=108)

    @pytest.mark.parametrize(
        "titre, duree, servi, lue, obs",
        [
            # Flynt : 64 s d'écart, une autre version — l'humain.
            ("Rap théorie", 262, "Rap Théorie", 198, {"deezer": 262, "youtube": 198}),
            # « We Back » : la durée posée à la main l'emporte.
            ("We Back", 55, "We Back", 48, {"manual": 55, "youtube": 48}),
            # Un autre titre.
            ("Numb Numb Juice", 116, "Numb", 107, {"deezer": 116, "youtube": 108}),
            # Un titre générique ne se prouve pas à la durée.
            ("Intro", 60, "Intro", 53, {"deezer": 60, "youtube": 53}),
            # La recherche par titre et le clip ne sont pas des témoins.
            ("Numb Numb Juice", 116, "Numb Numb Juice", 107, {"deezer": 116, "ytmusic": 107}),
            ("Numb Numb Juice", 116, "Numb Numb Juice", 107, {"deezer": 116, "youtube_video": 107}),
        ],
    )
    def test_la_duree_continue_de_garder(self, titre, duree, servi, lue, obs):
        assert not self._juger(titre, duree, servi, lue, **obs)


class TestIdProposeAuCreditPres:
    @pytest.mark.parametrize(
        "titre, servi, attendu",
        [
            ("We Ball", "We Ball (feat. Young Thug)", True),
            ("They Sayin", "They Sayin' - Bonus", True),
            ("Au nom de la foi", "Au Nom De La Foi - Feat. Arsenik", True),
            ("Breathe", "Breathe - Radio Mix", False),
            ("Heartless", "Heartless - The Voice Performance", False),
            ("Wait", "I Can't Wait (feat. X)", False),
            ("Intro", "Intro (feat. X)", False),
        ],
    )
    def test_le_credit_et_le_bonus_seuls(self, titre, servi, attendu):
        assert pol._meme_original_a_la_mention_pres(titre, servi) is attendu

    @staticmethod
    def _autre_id(servi="Day 'N' Nite (Nightmare)", duree=221, artistes=("Kid Cudi",)):
        t = _t(
            "Day ’N’ Nite (Nightmare)",
            artiste="Kid Cudi",
            spotify_id="LE_SIEN",
            durations_observees={"spotify_web": 221},
        )
        cas = _cas("id_spotify_propose", t, {"spotify_id_propose": "AUTRE"})
        identite = {"name": servi, "duration": duree, "artists": list(artistes)}
        return pol.arbitrage_id_propose(cas, t, None, lire=lambda _s: identite)

    def test_autre_id_du_meme_enregistrement(self):
        assert self._autre_id().action == "normal"
        assert ("id_spotify_propose", "normal") in pol.REGLES_ID_PROPOSE

    def test_autre_id_douteux_l_humain(self):
        assert self._autre_id(duree=240) is None
        assert self._autre_id(servi="Day 'N' Nite (Nightmare) - Remix") is None
        assert self._autre_id(artistes=("Un autre",)) is None


class TestLrcParSesPaires:
    PAGE = " ".join(f"mot{i}" for i in range(60))

    def _juger(self, lrc_mots, audio, detecteur="lrc_douteux", **durees):
        t = _t("Hip Hop", durations_observees=durees)
        t.lyrics.text, t.lyrics.source = self.PAGE, "genius"
        t.lyrics.synced = "[00:10.00] " + lrc_mots
        t.lyrics.synced_source = "YouTube Music"
        obs = [
            Observation("lyrics_synced", t.lyrics.synced, "ytmusic", seen_at=_LU),
            Observation("lrc_duree_audio", str(audio), "ytmusic", seen_at=_LU),
        ]
        ctx = revue.contexte([t], {t.id: obs}, [])
        return pol.politique_lrc(_cas(detecteur, t, {}), t, ctx)

    #: Les mêmes mots, dans un autre ordre : aucune paire commune.
    ETRANGER = " ".join(f"mot{i}" for i in [*range(0, 60, 2), *range(1, 60, 2)])
    PROCHE = " ".join(f"mot{i}" for i in range(30)) + " " + ETRANGER

    def test_sans_paire_commune_le_lrc_est_d_un_autre_morceau(self):
        assert self._juger(self.ETRANGER, 272).action == "retirer_lrc"

    def test_un_catalogue_a_la_duree_de_l_audio_le_garde(self):
        assert self._juger(self.ETRANGER, 272, deezer=272) is None

    @pytest.mark.parametrize("detecteur", ["lrc_douteux", "lrc_live"])
    def test_deux_catalogues_a_la_duree_de_l_audio(self, detecteur):
        arbitrage = self._juger(self.PROCHE, 165, detecteur, deezer=164, youtube=165)
        assert arbitrage.action == "normal"
        assert (detecteur, "normal") in pol.REGLES_ETENDUES

    def test_un_seul_catalogue_l_humain(self):
        assert self._juger(self.PROCHE, 165, deezer=164) is None


class TestGeneriqueAuNomAbregeDuDisque:
    @pytest.mark.parametrize(
        "titre, album, disque, attendu",
        [
            ("Intro (Speakerboxxx)", "Speakerboxxx/The Love Below", None, True),
            ("Intro (on est là là volume 2)", "On est là là, Vol. 2", "On est la la, vol. 2", True),
            (
                "Intro (on est là là volume 2)",
                "On est là là, Vol. 2",
                "On est la la, vol. 3",
                False,
            ),
        ],
    )
    def test_meme_disque_jamais_un_autre_tome(self, titre, album, disque, attendu):
        fiche = _t(titre, album=album, duration=73)
        piste = {"id": 9, "title": "Intro", "duration": 73}
        trouvee = pol.fiche_du_meme_disque(piste, disque or album, [fiche])
        assert (trouvee is fiche) is attendu

    def test_l_intro_d_un_autre_disque_n_est_pas_une_version(self):
        """Busta Flex : l'« Intro » de *Moonrock* rangée « version » de celle
        d'un autre disque sortait des règles des génériques."""
        autre = Track(title="Intro")
        autre.album = "Eclipse"
        piste = ed.PisteDeezer(
            id=9,
            title="Intro",
            title_short="Intro",
            title_version="",
            isrc=None,
            duration=176,
            position=1,
            artist_id=7,
            artist_name="Busta Flex",
            contributors=[],
        )
        album = ed.AlbumDeezer(
            id=5,
            title="Moonrock",
            record_type="ep",
            artist_id=7,
            artist_name="Busta Flex",
            release_date="2019-02-15",
            label="L",
            pistes=[piste],
        )
        natures = [e.nature for e in ed.classer([album], [autre], [], 7)[0]]
        assert "version" not in natures


class TestPriseDejaPortee:
    DISQUE = "Big Boi & Dre Present...OutKast"

    def test_la_seconde_page_se_rattache(self):
        original = _t("Aquemini", 1, album="Aquemini", duration=319)
        prise = _t(f"Aquemini (Version {self.DISQUE})", 2, album=self.DISQUE, duration=282)
        piste = {"id": 9, "title": "Aquemini", "duration": 282}
        assert pol.fiche_de_la_prise(piste, self.DISQUE, [original, prise]) is prise
        assert pol.fiche_de_la_prise({**piste, "duration": 300}, self.DISQUE, [prise]) is None

    def test_le_live_d_un_autre_disque_n_est_pas_la_prise(self):
        live = _t("So Fresh, So Clean (Live)", 2, album="Live at Lollapalooza", duration=281)
        piste = {"id": 9, "title": "So Fresh, So Clean", "duration": 281}
        assert pol.fiche_de_la_prise(piste, "Live From Los Angeles", [live]) is None


class TestIsrcDeCopies:
    def test_la_ligne_de_l_interprete(self):
        sienne = _t("Ensemble", 1, isrc="FR1")
        invite = _t("Ensemble", 2, isrc="FR1", is_featuring=True)
        assert pol.fiches_de_l_isrc("FR1", [invite, sienne]) == [sienne]

    def test_deux_morceaux_restent_deux(self):
        fiches = [_t("Ensemble", 1, isrc="FR1"), _t("Seul", 2, isrc="FR1", is_featuring=True)]
        assert pol.fiches_de_l_isrc("FR1", fiches) == fiches


class TestEditionADixSecondes:
    def _juger(self, duree=226, titre="Watching Movies", deezer_id=1, sienne=220):
        t = _t("Watching Movies", deezer_id=deezer_id, durations_observees={"deezer": sienne})
        preuves = _ecart(titre, duree, "Watching Movies", "title_duration_conflict")
        return pol._edition_a_dix_secondes(_cas("deezer_link_candidate", t, preuves), t)

    def test_mac_miller_2013_et_2023(self, monkeypatch):
        monkeypatch.setattr("src.utils.corrections_fiches.deezer_refuses", lambda _t: set())
        assert self._juger().action == "deezer_rattacher_edition"
        assert self._juger(duree=231) is None  # plus de 10 s
        assert self._juger(titre="Watching Movies (Remix)") is None
        assert self._juger(deezer_id=None) is None  # « Infinite » (F.B.T. Remix)


class TestDisqueDUnAutrePrincipal:
    """*Project E.T.* : à DJ ESCO chez Genius, à Future chez Deezer."""

    def test_l_unique_fiche_du_disque(self):
        t = _t("Party Pack", album="Project E.T. (Esco Terrestrial)", duration=180)
        piste = {"id": 9, "title": "Party Pack", "duration": 174}
        juger = pol.fiche_du_disque_d_un_autre_principal
        assert juger(piste, "Project E.T.", [t]) is t
        assert juger(piste, "DS2", [t]) is None
        assert juger({**piste, "duration": 260}, "Project E.T.", [t]) is None


class TestMembreDUneFormation:
    @staticmethod
    def _juger(nom, source, fiches=0, membres=()):
        disco = []
        for i in range(fiches):
            t = _t(f"Titre {i}", i + 1, artiste="Gorillaz")
            t.credits = [Credit(name=nom, role=CreditRole.PRODUCER, source="genius")]
            disco.append(t)
        rel = SimpleNamespace(
            kind="has_member", related_name=nom, source=source, formation=None, detail=None
        )
        ctx = SimpleNamespace(
            relations_proposees=[rel],
            disco=disco,
            natures_formations={},
            formations_prouvees={},
            temoins_liens=SimpleNamespace(membres=set(membres), a_des_membres=bool(membres)),
        )
        return pol._membre_d_une_formation(rel, set(source.split("+")), ctx)

    def test_credite_sur_assez_de_fiches(self):
        assert self._juger("Damon Albarn", "discogs", fiches=3).action == "confirmer_formation"

    def test_discogs_seul_se_tait_quand_la_formation_a_ses_membres(self):
        assert self._juger("Tarik Andrieu", "discogs", membres={"ademo"}).action == "taire_lien"

    def test_la_page_d_une_formation_homonyme_reste_a_l_humain(self):
        """Swing : MusicBrainz donne « Eric Kwok », le duo hongkongais."""
        assert self._juger("Eric Kwok", "musicbrainz") is None


class TestDisqueProuve:
    @staticmethod
    def _ctx(prouvees):
        creee = _t("Aquemini (Version X)", 1)
        autres = [_t(f"P{i}", 10 + i, genius_id=i + 1, spotify_id=f"S{i}") for i in range(prouvees)]
        places = {t.id: [{"release_id": 77}] for t in [creee, *autres]}
        return creee, SimpleNamespace(disco=[creee, *autres], positions=places)

    def test_deux_autres_fiches_prouvent_le_disque(self):
        assert revue._sur_un_disque_prouve(*self._ctx(2))
        assert not revue._sur_un_disque_prouve(*self._ctx(1))
