"""Règles issues du troisième audit complet du 2026-12-22, sur les cas réels.

Aucune base, aucun réseau : des fiches et des contextes en mémoire."""

from datetime import datetime

import pytest

from src.enrichment.observation import Observation
from src.models import Artist, Track
from src.models.track import TrackVideo
from src.services import politiques_revue as pol
from src.services import revue
from src.utils.appartenance_disque import _apple_sur_une_autre_edition

_LU = datetime(2026, 12, 22, 3, 0)


def _t(titre="X", tid=1, artiste="Youssoupha", **kw):
    t = Track(title=titre, artist=Artist(name=artiste))
    t.id = tid
    t.durees_editions = ()
    for k, v in kw.items():
        setattr(t, k, v)
    return t


def _cas(detecteur, track=None, preuves=None):
    return revue.Cas(detecteur, track.id if track else None, "M", "", 0, preuves or {}, "k")


def _texte(debut, n=80):
    return " ".join(f"mot{i}" for i in range(debut, debut + n))


class TestParolesDeLOriginal:
    """Kendrick : « Money Trees [Remix] [Mixed] » porte le texte de « Money
    Trees », que la parodie « Money Waterfalls » reprend aussi."""

    @staticmethod
    def _fiches(avec_original):
        parodie = _t("Money Waterfalls", 1, genius_id=1)
        original = _t("Money Trees", 2, genius_id=2)
        version = _t("Money Trees (Remix)", 3, genius_id=3)
        for t in (parodie, original):
            t.lyrics.text, t.lyrics.source = _texte(0), "genius"
        version.lyrics.text, version.lyrics.source = _texte(0), "Source: LyricFind"
        fiches = [parodie, original, version] if avec_original else [parodie, version]
        return version, revue.contexte(fiches, {}, [])

    def test_le_texte_de_l_original_ne_fait_pas_un_cas(self):
        assert revue.paroles_d_une_autre_fiche(*self._fiches(True)) is None

    def test_sans_l_original_le_cas_reste(self):
        _motif, preuves = revue.paroles_d_une_autre_fiche(*self._fiches(False))
        assert preuves["autre"] == 1


class TestLrcEtSonAudio:
    @staticmethod
    def _juger(detecteur, audio, communs=40, autre=None, preuves=None, source="lrclib", **durees):
        t = _t("Versace (TXL Remix)", 1, durations_observees=durees)
        t.lyrics.text, t.lyrics.source = _texte(0), "genius"
        t.lyrics.synced = "[00:10.00] " + _texte(80 - communs, 80)
        t.lyrics.synced_source = {"lrclib": "LRCLIB", "ytmusic": "YouTube Music"}[source]
        obs = [
            Observation("lyrics_synced", t.lyrics.synced, source, seen_at=_LU),
            Observation("lrc_duree_audio", str(audio), source, seen_at=_LU),
        ]
        fiches = [t] + ([autre] if autre else [])
        ctx = revue.contexte(fiches, {t.id: obs}, [])
        return pol.politique_lrc(_cas(detecteur, t, preuves or {}), t, ctx)

    @pytest.mark.parametrize("detecteur", ["lrc_live", "doublon_lrc"])
    def test_cale_sur_deux_catalogues_il_reste(self, detecteur):
        """IAM « Pause (Live) », Little Simz « Venom (Remix) »."""
        a = self._juger(detecteur, 158, deezer=158, spotify_web=158)
        assert a.action == "normal"
        assert (detecteur, "normal") in pol.REGLES_ETENDUES

    def test_l_audio_de_l_autre_prise_le_retire(self):
        autre = _t("Versace (Remix)", 2, duration=246)
        preuves = {"autre": 2, "bigrammes_autre": 0.93}
        juger = lambda **d: self._juger(  # noqa: E731
            "doublon_lrc", 247, autre=autre, preuves=preuves, source="ytmusic", **d
        )
        assert juger(youtube_video=272, ytmusic=247).action == "retirer_lrc"
        # La durée de la fiche est aussi celle de l'audio : rien ne tranche.
        assert juger(youtube_video=247) is None

    def test_un_autre_fichier_et_la_moitie_du_texte(self):
        """Drake « Freak In You (Remix) » : audio 273 s, vidéo de la page 261 s."""
        assert self._juger("lrc_douteux", 273, youtube_video=261).action == "retirer_lrc"
        assert self._juger("lrc_douteux", 268, youtube_video=261) is None  # moins de 10 s
        assert self._juger("lrc_douteux", 273) is None  # aucune durée : l'humain
        assert self._juger("lrc_douteux", 273, ytmusic=261) is None  # recherche au titre


class TestVideoSousUnAutreTitre:
    @staticmethod
    def _juger(titre, chaine, duree, video="Freestyle", source="ytm_album", album=None, **durees):
        t = _t(titre, artiste="Suprême NTM", durations_observees=durees, album=album)
        t.videos = [
            TrackVideo(video_id="V", title=video, channel=chaine, duration=duree, source=source)
        ]
        return pol.politique_video_etrangere(_cas("video_etrangere", t, {"video_id": "V"}), t, None)

    D = {"deezer": 281, "spotify_web": 281}

    def test_a_la_duree_du_morceau_sur_la_chaine_de_l_artiste(self):
        a = self._juger("Hardcore sur le beat", "Suprême NTM - Topic", 282, **self.D)
        assert a.action == "normal"

    def test_a_une_autre_duree_le_lien_part(self):
        a = self._juger("Grippy", "Cash Cobain", 211, "Dunk Contest", **self.D)
        assert a.action == "retirer_video_recherche"

    def test_l_humain(self):
        juger, d = self._juger, self.D
        assert juger("Hardcore", "Un autre", 282, **d) is None  # une autre chaîne
        assert juger("Hardcore", "Suprême NTM", 285, **d) is None  # l'entre-deux
        assert juger("Hardcore", "Suprême NTM", 211, deezer=281) is None  # un seul catalogue
        assert juger("Hardcore", "Suprême NTM", 211, source="manual", **d) is None
        # Bekar : la bande-annonce du disque dure comme la piste, à 2 s près.
        assert juger("À minuit", "Suprême NTM", 282, "Bekar - X (premier album)", **d) is None
        annonce = "Bekar - Plus fort que l'orage (premier album le 31 mars)"
        album = "Plus fort que l’orage"
        assert juger("À minuit", "Suprême NTM", 282, annonce, album=album, **d) is None


class TestIdAuTitreNu:
    @staticmethod
    def _juger(servi, sid="S", **durees):
        t = _t("Séquelles (Live)", spotify_id="S", durations_observees=durees)
        cas = _cas("kworb_variante", t, {"spotify_id": sid, "titre_spotify": servi})
        return pol.politique_id_au_titre_nu(cas, t, None)

    def test_le_disque_live_omet_live(self):
        assert self._juger("Séquelles", spotify_web=215, deezer=216).action == "normal"

    def test_l_humain(self):
        assert self._juger("Séquelles", spotify_web=215) is None  # un seul catalogue
        assert self._juger("Séquelles", spotify_web=215, deezer=240) is None
        assert self._juger("Caroline", spotify_web=215, deezer=216) is None
        assert self._juger("Séquelles", sid="AUTRE", spotify_web=215, deezer=216) is None


class TestAppleRangeLaFiche:
    def test_une_autre_edition_du_disque_chez_apple(self):
        autres = [
            {"title": "Malpolis", "source": "deezer"},
            {"title": "Tombolo", "source": "apple_music"},
        ]
        assert "dans le disque" in _apple_sur_une_autre_edition(autres, "Tombolo")
        assert _apple_sur_une_autre_edition(autres, "INTENSE") is None

    @pytest.mark.parametrize(
        "apple, attendu",
        [
            ("apple : dans le disque (titre)", "normal"),
            ("apple : dans le disque (édition « Tombolo »)", "normal"),
            ("apple : hors du disque", None),
            ("apple : parution inconnue", None),
        ],
    )
    def test_le_temoin_apple_garde_la_fiche(self, apple, attendu):
        t = _t("Malpolis")
        a = pol.arbitrage_hors_disque(_cas("hors_du_disque", t, {"apple": apple}), t, None)
        assert (a and a.action) == attendu


class TestVersionDUnDisquePropre:
    @staticmethod
    def _juger(titre, duree, disque, *fiches, socle=None, artiste_id=7, isrcs=None):
        ecart = {
            "piste": {"id": 900, "title": titre, "duration": duree, "isrc": "NEUF"},
            "album": {"id": 5, "title": disque, "artist_id": artiste_id, "record_type": "album"},
            "socle_id": socle,
        }
        ctx = revue.contexte(list(fiches), {}, [])
        return pol._version_d_un_disque_propre(
            _cas("deezer_version", None, {"ecart": ecart}), ctx, isrcs or {}, {7}
        )

    def test_la_prise_live_sans_original(self):
        juger, disque = self._juger, "Live à la Cigale de Paris 2009"
        assert juger("Itinéraire (Live)", 297, disque).action == "deezer_appliquer"
        assert juger("Itinéraire (Live)", 297, disque, artiste_id=8) is None  # chez un tiers
        assert juger("Itinéraire (Live)", 297, disque, isrcs={"NEUF": [1]}) is None
        assert juger("Itinéraire", 297, disque) is None

    def test_un_autre_concert(self):
        """Oxmo : *Minutes magiques* (263 s) et *Black Tour Desperado* (225 s)."""
        titre = "J'ai mal au mic (Live)"
        autre = _t(titre, 2, album="Minutes magiques (Live)", duration=263, isrc="FR1")
        juger = lambda duree, disque: self._juger(  # noqa: E731
            titre, duree, disque, autre, socle=2
        )
        assert juger(225, "Black Tour Desperado (Live)").action == "deezer_appliquer"
        assert juger(258, "Black Tour Desperado (Live)") is None  # à 5 s
        assert juger(225, "Minutes magiques (Live)") is None  # le même concert

    def test_le_concert_nomme_des_deux_cotes_n_en_est_pas_un_autre(self):
        titre = "Come Again (Live au Zénith de Paris 1995)"
        autre = _t(titre, 2, album="Live", duration=211, isrc="FR1")
        assert self._juger(titre, 245, "L'intégrale", autre, socle=2) is None


class TestAutreEditionDuDisque:
    @staticmethod
    def _juger(titre, duree, disque, fiche, socle=2, genius=None, genre="album"):
        ecart = {
            "piste": {"id": 900, "title": titre, "duration": duree, "isrc": "NEUF"},
            "album": {"id": 5, "title": disque, "artist_id": 7, "record_type": genre},
            "socle_id": socle,
            "genius": genius,
        }
        ctx = revue.contexte([fiche], {}, [])
        return pol._edition_du_disque(_cas("deezer_version", None, {"ecart": ecart}), ctx)

    def test_point_final_sans_son_morceau_cache(self):
        fiche = _t("Point Final", 2, album="Fenêtre sur rue", duration=402, deezer_id=1)
        juger = self._juger
        assert juger("Point Final", 164, "Fenêtre Sur Rue", fiche).action == "deezer_edition"
        assert juger("Point Final", 164, "Un autre disque", fiche) is None
        assert juger("Point Final", 164, "Fenêtre Sur Rue", fiche, socle=3) is None
        assert juger("Point Final", 164, "Fenêtre Sur Rue", fiche, genius={"id": 1}) is None
        # La vidéo de la page a la durée de la piste : la fiche se trompe de page.
        fiche.durations_observees = {"deezer": 402, "youtube": 165}
        assert juger("Point Final", 164, "Fenêtre Sur Rue", fiche) is None

    def test_jamais_un_single(self):
        """Swift Guad : le single « Poignée de punchlines » n'est pas la série."""
        fiche = _t("Poignée de punchlines", 2, album="Poignée de punchlines", duration=178)
        fiche.deezer_id = 1
        juger = self._juger
        assert juger("Poignée de punchlines", 354, fiche.album, fiche, genre="single") is None

    def test_jamais_un_generique(self):
        intro = _t("Intro", 2, album="Stankonia", duration=70, deezer_id=1)
        assert self._juger("Intro", 54, "Stankonia", intro) is None
