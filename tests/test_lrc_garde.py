"""Garde des paroles synchronisées (CORRECTIFS 1.5 / 1.7 / 1.8, 2026-10-09).

Cas réels de l'audit du 2026-10-09 : « Fin » portait le LRC d'« Histoire sans
fin », « 3500 (Chopped & Screwed) » celui de « 3500 », « Boulbi (Instrumental) »
des paroles et un LRC.
"""

import pytest

from src.enrichment.observation import Observation
from src.models.artist import Artist
from src.models.track import Track
from src.services.versions import constater_instrumentaux
from src.utils.lrc_garde import GardeLrc, sans_lrc
from src.utils.synced_lyrics_resolver import resolve_track_synced_lyrics
from src.utils.version_heritage import est_instrumental
from tests.lrc_verdict import verdict_lrc

_TEXTE = (
    "le temps passe et rien ne change jamais vraiment dans la ville "
    "où les rêves se perdent entre les murs gris du quartier "
    "on avance quand même la tête haute malgré les doutes "
    "chaque jour une histoire sans fin qui recommence encore"
)
_MOTS = _TEXTE.split()
_PAROLES = "\n".join(" ".join(_MOTS[i : i + 6]) for i in range(0, len(_MOTS), 6))
_LRC = "\n".join(
    f"[00:{10 + 5 * i:02d}.00] {' '.join(_MOTS[j : j + 6])}"
    for i, j in enumerate(range(0, len(_MOTS), 6))
)


def _t(titre, *, tid, gid=None, paroles=None, lrc=None, instrumental=None):
    t = Track(title=titre, artist=Artist(name="BEN plg"), genius_id=gid)
    t.id = tid
    t.lyrics.text, t.lyrics.source = paroles, ("genius" if paroles else None)
    t.lyrics.synced, t.lyrics.instrumental = lrc, instrumental
    return t


class TestInstrumental:
    @pytest.mark.parametrize(
        "titre",
        [
            "Boulbi (Instrumental)",
            "I Am Somebody (Instrumental)",
            "Ma France à Moi (Version Instrumentale)",
            "Tallac (Instru)",
        ],
    )
    def test_titres_instrumentaux(self, titre):
        assert est_instrumental(titre)

    @pytest.mark.parametrize(
        "titre", ["Instrumental", "Hot Shit (Acapella)", "Boulbi", "Heartless (Remix)"]
    )
    def test_titres_qui_n_en_sont_pas(self, titre):
        assert not est_instrumental(titre)

    def test_aucun_lrc_pour_un_instrumental(self):
        assert sans_lrc(_t("Boulbi (Instrumental)", tid=1))
        assert sans_lrc(_t("Ultra", tid=2, instrumental=True))
        assert GardeLrc().motif(_t("Boulbi (Instrumental)", tid=1), _LRC)

    def test_le_resolveur_ne_cherche_rien_pour_un_instrumental(self):
        class _Interdit:
            def __getattr__(self, nom):
                raise AssertionError(f"aucune source interrogée ({nom})")

        out = resolve_track_synced_lyrics(
            _t("Boulbi (Instrumental)", tid=1),
            "Booba",
            lrclib=_Interdit(),
            ytm=_Interdit(),
            need_sync=True,
            need_text=True,
            sync_ytm=True,
        )
        assert out.lyrics_synced is None and out.text is None and out.observations == []

    def test_l_arbitrage_ne_retient_aucun_lrc_pour_un_instrumental_constate(self):
        obs = [Observation("lyrics_synced", _LRC, "lrclib")]
        verdict = verdict_lrc(obs, instrumental=True)
        assert verdict.value is None
        assert verdict_lrc(obs).value == _LRC

    def test_constat_par_le_titre_vide_paroles_et_lrc(self):
        class _DM:
            constates: list = []

            def constater_instrumental(self, tid):
                self.constates.append(tid)
                return True

        a_vider = _t("Boulbi (Instrumental)", tid=1, paroles=_PAROLES, lrc=_LRC)
        deja = _t("Tallac (Instrumental)", tid=2, instrumental=True)
        chante = _t("Boulbi", tid=3, paroles=_PAROLES, lrc=_LRC)
        dm = _DM()
        assert constater_instrumentaux(dm, [a_vider, deja, chante]) == 1
        assert dm.constates == [1]
        assert a_vider.lyrics.instrumental is True
        assert a_vider.lyrics.text is None and a_vider.lyrics.synced is None
        assert chante.lyrics.synced == _LRC

    def test_constat_de_la_page_perd_les_paroles_heritees(self):
        """« Jesus Walks (Orchestral) » : page Genius instrumentale, paroles de
        l'original reposées par l'héritage (2026-11-12). Des paroles d'une
        source DIRECTE sur une fiche constatée ne sont pas touchées ici."""

        class _DM:
            constates: list = []

            def constater_instrumental(self, tid):
                self.constates.append(tid)
                return True

        herite = _t("Jesus Walks (Orchestral)", tid=1, paroles=_PAROLES, instrumental=True)
        herite.lyrics.source = "heritage:6795"
        directes = _t("Suzy - Live", tid=2, paroles=_PAROLES, instrumental=True)
        sans_constat = _t("Hey Mama (Live)", tid=3, paroles=_PAROLES)
        sans_constat.lyrics.source = "heritage:6694"
        dm = _DM()
        assert constater_instrumentaux(dm, [herite, directes, sans_constat]) == 1
        assert dm.constates == [1]
        assert herite.lyrics.text is None and herite.lyrics.instrumental is True
        assert sans_constat.lyrics.text == _PAROLES


class TestAutreMorceau:
    def test_le_lrc_confirme_par_une_autre_fiche_est_refuse(self):
        """BEN plg « Fin » (sans paroles Genius) recevait celui d'« Histoire sans fin »."""
        histoire = _t("Histoire sans fin", tid=7673, gid=1, paroles=_PAROLES, lrc=_LRC)
        fin = _t("Fin", tid=12025, gid=2)
        motif = GardeLrc([histoire, fin]).motif(fin, _LRC)
        assert motif and "Histoire sans fin" in motif

    def test_la_fiche_qui_le_porte_le_garde(self):
        histoire = _t("Histoire sans fin", tid=7673, gid=1, paroles=_PAROLES, lrc=_LRC)
        assert GardeLrc([histoire]).motif(histoire, _LRC) is None

    def test_une_autre_fiche_dont_les_paroles_ne_le_confirment_pas_ne_compte_pas(self):
        sans = _t("Histoire sans fin", tid=7673, gid=1, lrc=_LRC)
        fin = _t("Fin", tid=12025, gid=2)
        assert GardeLrc([sans, fin]).motif(fin, _LRC) is None

    def test_une_ligne_soeur_partage_son_lrc(self):
        """Même page Genius chez un autre artiste : même enregistrement."""
        chez_a = _t("Histoire sans fin", tid=1, gid=9, paroles=_PAROLES, lrc=_LRC)
        chez_b = _t("Histoire sans fin (feat. X)", tid=2, gid=9)
        assert GardeLrc([chez_a]).motif(chez_b, _LRC) is None

    def test_noter_rend_un_lrc_du_run_visible(self):
        garde = GardeLrc()
        histoire = _t("Histoire sans fin", tid=7673, gid=1, paroles=_PAROLES, lrc=_LRC)
        garde.noter(histoire)
        assert garde.motif(_t("Fin", tid=12025, gid=2), _LRC)


class TestVersions:
    @pytest.mark.parametrize(
        "version",
        [
            "3500 (Chopped & Screwed)",
            "3500 (Live)",
            "3500 (Remix)",
            "3500 (Demo)",
            "3500 (Sped Up)",
            "3500 (Acapella)",
            "3500 (Radio Edit)",
            # Une « Version » NOMMÉE, un autre montage (règle revue le
            # 2026-10-13, paquet 3) : « FRANCHISE (Promo CD Version) » a une
            # ligne de plus, « Parking Lot (Mixed) » est mixée par un DJ.
            "3500 (Promo CD Version)",
            "3500 (2 Chainz Version)",
            "3500 (UnCut 9 Min Version)",
            "3500 (Mixed)",
            "3500 (Extended)",
            "3500 (Edit)",
            "3500 (Twinsmatic Edit)",
            "3500 (Version 2)",
        ],
    )
    def test_une_autre_prise_ne_garde_pas_le_lrc_de_l_original(self, version):
        original = _t("3500", tid=1, gid=1, paroles=_PAROLES, lrc=_LRC)
        v = _t(version, tid=2, gid=2)
        motif = GardeLrc([original]).motif(v, _LRC)
        assert motif and "original" in motif

    @pytest.mark.parametrize(
        "version",
        [
            "3500 (Remastered 2016)",
            "3500 (Bonus Track)",
            "3500 - Bonus",
            "3500 (Physical Version)",
            "3500 (CD Version)",
            "3500 (Version physique)",
        ],
    )
    def test_le_meme_enregistrement_garde_le_lrc_de_l_original(self, version):
        original = _t("3500", tid=1, gid=1, paroles=_PAROLES, lrc=_LRC)
        assert GardeLrc([original]).motif(_t(version, tid=2, gid=2), _LRC) is None

    def test_le_resolveur_ecarte_le_lrc_refuse_par_la_garde(self):
        class _LRCLIB:
            def get_synced(self, *a, **k):
                return {"lyrics_synced": _LRC}

        original = _t("3500", tid=1, gid=1, paroles=_PAROLES, lrc=_LRC)
        version = _t("3500 (Chopped & Screwed)", tid=2, gid=2)
        out = resolve_track_synced_lyrics(
            version,
            "Travis Scott",
            lrclib=_LRCLIB(),
            need_sync=True,
            need_text=False,
            sync_ytm=False,
            garde=GardeLrc([original]),
        )
        assert out.lyrics_synced is None and out.observations == []


class TestLrclibSansParoles:
    """CORRECTIFS 1.6 : sans paroles Genius pour juger, LRCLIB doit rendre le
    même socle de titre (comme YTM)."""

    class _LRCLIB:
        def __init__(self, titre):
            self.titre = titre

        def get_synced(self, *a, **k):
            return {"lyrics_synced": _LRC, "title": self.titre}

    def _resoudre(self, track, titre_lrclib):
        return resolve_track_synced_lyrics(
            track,
            "BEN plg",
            lrclib=self._LRCLIB(titre_lrclib),
            need_sync=True,
            need_text=False,
            sync_ytm=False,
        )

    def test_un_autre_titre_est_refuse(self):
        assert self._resoudre(_t("Fin", tid=1), "Histoire sans fin").lyrics_synced is None

    def test_le_meme_titre_passe(self):
        assert self._resoudre(_t("Fin", tid=1), "Fin").lyrics_synced == _LRC

    def test_des_paroles_qui_confirment_suffisent(self):
        """Avec paroles jugeables, c'est la concordance qui décide, pas le titre."""
        fiche = _t("1 pour la plume", tid=1, paroles=_PAROLES)
        assert self._resoudre(fiche, "Un pour la plume").lyrics_synced == _LRC


class TestDementiParLaDuree:
    """« X Version » range en « édition » ; la durée DÉMENT (2026-10-10)."""

    def test_version_nommee_de_duree_differente(self):
        original = _t("PABLO", tid=1, gid=1, paroles=_PAROLES, lrc=_LRC)
        original.duration = 180
        stem = _t("PABLO (Stem Player Version)", tid=2, gid=2)
        stem.duration = 372
        assert GardeLrc([original]).motif(stem, _LRC)

    def test_l_original_garde_son_lrc(self):
        original = _t("PABLO", tid=1, gid=1, paroles=_PAROLES, lrc=_LRC)
        original.duration = 180
        stem = _t("PABLO (Stem Player Version)", tid=2, gid=2, lrc=_LRC)
        stem.duration = 372
        assert GardeLrc([original, stem]).motif(original, _LRC) is None

    def test_meme_duree_meme_enregistrement(self):
        original = _t("FRANCHISE", tid=1, gid=1, paroles=_PAROLES, lrc=_LRC)
        original.duration = 202
        promo = _t("FRANCHISE (Physical Version)", tid=2, gid=2)
        promo.duration = 203
        assert GardeLrc([original]).motif(promo, _LRC) is None


class TestTropLong:
    """Un LRC minuté au-delà de la durée CONFIRMÉE de la fiche est celui d'un
    autre audio (2026-10-13 : « Pharaon revient » 66 s, LRC de 8 min 34)."""

    _LONG = "[00:00.00] ♪\n[03:19.00] fin"

    def _interlude(self, **durees):
        t = _t("Interlude", tid=1)
        t.duration = 38
        t.durations_observees = durees
        return t

    def test_duree_confirmee_refuse_le_lrc(self):
        t = self._interlude(deezer=38, spotify_web=38)
        assert "199 s" in GardeLrc().motif(t, self._LONG)

    def test_duree_isolee_ne_tranche_pas(self):
        """« Swagger Like Us » à 167 s : c'est peut-être la durée qui ment."""
        t = self._interlude(apple_music=38)
        assert GardeLrc().motif(t, self._LONG) is None

    def test_un_meme_catalogue_ne_confirme_qu_une_fois(self):
        assert GardeLrc().motif(self._interlude(spotify_web=38, reccobeats=38), self._LONG) is None
        assert GardeLrc().motif(self._interlude(youtube_video=38, ytmusic=38), self._LONG) is None

    def test_sources_sans_preuve_ignorees(self):
        assert GardeLrc().motif(self._interlude(legacy=38, songbpm=38), self._LONG) is None

    def test_lrc_dans_la_duree_accepte(self):
        t = self._interlude(deezer=38, spotify_web=38)
        assert GardeLrc().motif(t, "[00:00.00] début\n[00:41.50] fin") is None

    def test_fin_du_lrc(self):
        from src.utils.lrc_garde import fin_du_lrc

        assert fin_du_lrc(self._LONG) == 199
        assert fin_du_lrc("pas de minutage") is None


class TestTropLongEnColonne:
    """2026-10-20 : la garde ne jugeait le LRC qu'à la POSE. Une durée confirmée
    APRÈS laissait le LRC en colonne (9 fiches — Médine « Skit - Dream Bank »
    39 s, LRC jusqu'à 3 min 47) : le verdict de la colonne l'applique désormais."""

    _LONG = "[00:00.00] ♪\n[03:47.00] fin"

    def _fiche(self, data_manager):
        a = Artist(name="Médine")
        a.id = data_manager.save_artist(a)
        t = Track(title="Skit - Dream Bank", artist=a)
        data_manager.save_track(t)
        data_manager.upsert_observations(
            t.id, [Observation("lyrics_synced", self._LONG, "ytmusic")]
        )
        return t

    def _lrc(self, data_manager, tid):
        from sqlalchemy import text

        with data_manager.engine.connect() as conn:
            return conn.execute(
                text("SELECT lyrics_synced FROM tracks WHERE id = :t"), {"t": tid}
            ).scalar()

    def test_une_duree_confirmee_apres_coup_retire_le_lrc(self, data_manager):
        t = self._fiche(data_manager)
        assert self._lrc(data_manager, t.id) == self._LONG
        data_manager.upsert_observations(
            t.id,
            [Observation("duration", 39, "deezer"), Observation("duration", 39, "spotify_web")],
        )
        assert self._lrc(data_manager, t.id) is None

    def test_une_duree_isolee_ne_retire_rien(self, data_manager):
        """« Swagger Like Us » à 167 s : c'est peut-être la durée qui ment."""
        t = self._fiche(data_manager)
        data_manager.upsert_observations(t.id, [Observation("duration", 39, "apple_music")])
        assert self._lrc(data_manager, t.id) == self._LONG


class TestDebordeSonAudio:
    """2026-10-27 : chaque source donne l'audio sur lequel elle a calé SON LRC
    (`lrc_duree_audio`). Un LRC qui court au-delà n'est calé sur aucun audio
    connu — « The Storm » : LRCLIB dit 199 s, la fiche 200 s, le LRC va à 235 s.
    Règle de verdict : elle rejuge les LRC déjà en colonne."""

    _LRC = "[00:00.00] ♪\n[03:55.00] fin"

    def test_pur(self):
        from datetime import datetime

        from src.utils.lrc_garde import audios_des_lrc, deborde_son_audio

        vu = datetime(2026, 10, 27, 1, 37)
        obs = [
            Observation("lyrics_synced", self._LRC, "lrclib", seen_at=vu),
            Observation("lrc_duree_audio", 199, "lrclib", seen_at=vu),
            # Sans LRC de sa source, un audio ne dit rien. Un audio resté d'un
            # autre LRC : voir `TestLaGardeEstChezLEcrivain`.
            Observation("lrc_duree_audio", 240, "ytmusic", seen_at=vu),
        ]
        assert audios_des_lrc(obs) == {"lrclib": 199}
        assert deborde_son_audio(self._LRC, 199)
        assert not deborde_son_audio(self._LRC, 231) and not deborde_son_audio(self._LRC, None)

    def test_en_colonne(self, data_manager):
        a = Artist(name="Kanye West")
        a.id = data_manager.save_artist(a)
        t = Track(title="The Storm", artist=a)
        data_manager.save_track(t)
        data_manager.upsert_observations(t.id, [Observation("lyrics_synced", self._LRC, "lrclib")])
        lrc = TestTropLongEnColonne()._lrc
        assert lrc(data_manager, t.id) == self._LRC
        # Même lecture que le LRC (même `seen_at`) : l'audio de 199 s le dément.
        from sqlalchemy import text

        with data_manager.engine.connect() as conn:
            vu = conn.execute(
                text("SELECT seen_at FROM observations WHERE track_id = :t"), {"t": t.id}
            ).scalar()
        data_manager.upsert_observations(
            t.id, [Observation("lrc_duree_audio", 199, "lrclib", seen_at=vu)]
        )
        assert lrc(data_manager, t.id) is None


class TestCaleSurUnAutreAudio:
    """2026-11-04 : deux LRC, l'un calé à la durée de la fiche, l'autre sur un
    autre audio (« Bruuuh » : le LRC YTM est celui du remix). Règle de verdict :
    elle rejuge les LRC déjà en colonne."""

    _LRCLIB, _YTM = "[00:05.51] J-J-J-JID\n[02:10.00] fin", "[00:05.00] J-J-J-JID\n[03:14.00] fin"

    def _obs(self, audio_lrclib, audio_ytm):
        from datetime import datetime

        vu = datetime(2026, 11, 4, 1, 0)
        return [
            Observation("lyrics_synced", self._LRCLIB, "lrclib", seen_at=vu),
            Observation("lrc_duree_audio", audio_lrclib, "lrclib", seen_at=vu),
            Observation("lyrics_synced", self._YTM, "ytmusic", seen_at=vu),
            Observation("lrc_duree_audio", audio_ytm, "ytmusic", seen_at=vu),
        ]

    def test_pur(self):
        from src.utils.lrc_garde import cale_sur_un_autre_audio as cale

        assert cale("ytmusic", {"lrclib": 134, "ytmusic": 207}, 135)
        assert not cale("lrclib", {"lrclib": 134, "ytmusic": 207}, 135)
        # Seul, l'écart ne prouve rien : la durée de la fiche peut être la fausse.
        assert not cale("ytmusic", {"ytmusic": 207}, 135)
        assert not cale("ytmusic", {"lrclib": 180, "ytmusic": 207}, 135)
        # Un écart de 10 s ou moins reste une autre édition du même morceau.
        assert not cale("ytmusic", {"lrclib": 134, "ytmusic": 145}, 135)
        assert not cale("ytmusic", {"lrclib": 134, "ytmusic": 207}, None)

    def test_le_lrc_de_l_autre_audio_perd_le_verdict(self):
        res = verdict_lrc(self._obs(134, 207), track_duration=135)
        assert res.value == self._LRCLIB
        assert res.source == "LRCLIB"

    def test_la_fiche_du_remix_garde_son_lrc(self):
        res = verdict_lrc(self._obs(207, 207)[2:], track_duration=206)
        assert res.value == self._YTM

    def test_en_colonne(self, data_manager):
        a = Artist(name="JID")
        a.id = data_manager.save_artist(a)
        t = Track(title="Bruuuh", artist=a)
        data_manager.save_track(t)
        data_manager.upsert_observations(t.id, [Observation("duration", 135, "deezer")])
        data_manager.upsert_observations(t.id, self._obs(134, 207))
        assert TestTropLongEnColonne()._lrc(data_manager, t.id) == self._LRCLIB


class TestAudioDementiParLesCatalogues:
    """LD2 (décision utilisateur 2026-10-31) : un LRC LRCLIB dont l'audio est
    contredit de plus de 10 s par deux catalogues concordants lus par ID n'est
    pas recevable — règle de VERDICT de la colonne (« On My Vibe » : audio
    234 s, Deezer 252, Spotify 251, YouTube 252 ; 6 colonnes sur la base).
    Étendu au LRC YouTube Music le 2026-11-11 (13 colonnes sur la base)."""

    _LRC = "[00:00.00] ♪\n[03:40.00] fin"

    def test_pur(self):
        from src.utils.lrc_garde import audio_dementi_par_les_catalogues as dementi

        assert dementi(234, {"deezer": 252, "spotify_web": 251, "youtube": 252})
        # Un seul catalogue, ou une seule voix (Spotify + ReccoBeats) : rien.
        assert not dementi(234, {"deezer": 252})
        assert not dementi(234, {"spotify_web": 252, "reccobeats": 252})
        # Des sources lues par le TITRE ne témoignent pas.
        assert not dementi(234, {"songbpm": 252, "youtube_video": 252, "legacy": 252})
        # Catalogues qui ne concordent pas entre eux, ou écart de 10 s au plus.
        assert not dementi(234, {"deezer": 252, "apple_music": 262})
        assert not dementi(242, {"deezer": 252, "apple_music": 252})
        # L'un des concordants confirme l'audio : rien.
        assert not dementi(234, {"deezer": 234, "apple_music": 235, "spotify_web": 252})
        assert not dementi(None, {"deezer": 252, "apple_music": 252})

    def _obs(self, audio, **durees):
        from datetime import datetime

        vu = datetime(2026, 10, 31, 1, 0)
        return [
            Observation("lyrics_synced", self._LRC, "lrclib", seen_at=vu),
            Observation("lrc_duree_audio", audio, "lrclib", seen_at=vu),
            *(Observation("duration", d, s, seen_at=vu) for s, d in durees.items()),
        ]

    def test_verdict_de_lecture(self):

        res = verdict_lrc(self._obs(234, deezer=252, spotify_web=251), track_duration=252)
        assert res.value is None
        res = verdict_lrc(self._obs(250, deezer=252, spotify_web=251), track_duration=252)
        assert res.value == self._LRC

    _LRC_FIL = "[00:00.00] ♪\n[02:36.00] fin"

    def _obs_ytm(self, audio, lrclib_audio=None):
        from datetime import datetime

        vu = datetime(2026, 10, 31, 1, 0)
        obs = [
            Observation("lyrics_synced", self._LRC_FIL, "ytmusic", seen_at=vu),
            Observation("lrc_duree_audio", audio, "ytmusic", seen_at=vu),
            Observation("duration", 185, "deezer", seen_at=vu),
            Observation("duration", 184, "spotify_web", seen_at=vu),
        ]
        if lrclib_audio is not None:
            obs += [
                Observation("lyrics_synced", "[00:00.00] a\n[02:50.00] b", "lrclib", seen_at=vu),
                Observation("lrc_duree_audio", lrclib_audio, "lrclib", seen_at=vu),
            ]
        return obs

    def test_le_lrc_youtube_music_est_juge(self):
        """Étendu au LRC YouTube Music le 2026-11-11 (décision utilisateur) :
        « Le fil » de Lord Esperanza, 185 s chez les catalogues, portait le LRC
        de sa « Version originale », calé sur 172 s."""
        from src.utils.lrc_garde import audio_dementi_par_les_catalogues as dementi

        assert verdict_lrc(self._obs_ytm(172), track_duration=185).value is None
        assert verdict_lrc(self._obs_ytm(184), track_duration=185).value == self._LRC_FIL
        assert dementi(172, {"deezer": 185, "spotify_web": 184}, "ytmusic").startswith(
            "audio YouTube Music 172 s"
        )

    def test_le_lrc_lrclib_juste_reste_quand_celui_de_youtube_music_part(self):

        res = verdict_lrc(self._obs_ytm(172, lrclib_audio=185), track_duration=185)
        assert res.source == "LRCLIB"

    def test_en_colonne(self, data_manager):
        a = Artist(name="Kanye West")
        a.id = data_manager.save_artist(a)
        t = Track(title="On My Vibe", artist=a)
        data_manager.save_track(t)
        data_manager.upsert_observations(t.id, self._obs(250, deezer=252, apple_music=251))
        lrc = TestTropLongEnColonne()._lrc
        assert lrc(data_manager, t.id) == self._LRC
        data_manager.upsert_observations(t.id, self._obs(234, deezer=252, apple_music=251))
        assert lrc(data_manager, t.id) is None


class TestTropLongPourUneVersion:
    """Décision utilisateur 2026-10-20 : pour une VERSION d'un autre
    enregistrement, sa durée même isolée suffit — un LRC plus long que la
    version est celui de l'original ou d'une autre prise (53 fiches)."""

    _LONG = "[00:00.00] ♪\n[04:46.00] fin"

    def _fiche(self, titre, **durees):
        t = _t(titre, tid=1)
        t.duration = 75
        t.durations_observees = durees
        return t

    def test_une_version_a_duree_isolee_refuse_le_lrc_plus_long(self):
        t = self._fiche("American Boy [Riordan Remix] [Mixed]", apple_music=75)
        assert "durée de la version" in GardeLrc().motif(t, self._LONG)

    def test_un_original_a_duree_isolee_garde_le_lrc(self):
        """« Swagger Like Us » à 167 s : pour un original, c'est peut-être la
        durée qui ment."""
        assert GardeLrc().motif(self._fiche("American Boy", apple_music=75), self._LONG) is None

    def test_une_edition_du_meme_enregistrement_garde_le_lrc(self):
        t = self._fiche("American Boy (Remastered)", apple_music=75)
        assert GardeLrc().motif(t, self._LONG) is None

    def test_le_verdict_de_la_colonne_applique_la_meme_regle(self, data_manager):
        from sqlalchemy import text

        a = Artist(name="Kanye West")
        a.id = data_manager.save_artist(a)
        t = Track(title="American Boy [Riordan Remix] [Mixed]", artist=a)
        data_manager.save_track(t)
        data_manager.upsert_observations(
            t.id,
            [
                Observation("lyrics_synced", self._LONG, "ytmusic"),
                Observation("duration", 75, "apple_music"),
            ],
        )
        with data_manager.engine.connect() as conn:
            lrc = conn.execute(
                text("SELECT lyrics_synced FROM tracks WHERE id = :t"), {"t": t.id}
            ).scalar()
        assert lrc is None


class TestExtraitDeDjMix:
    """Le segment d'un DJ mix est un EXTRAIT du morceau : le LRC va au morceau
    (décision utilisateur 2026-12-25 ; depuis le 2026-12-03 pour les remixés :
    « DNA. (Remix) [Mixed] », 252 s, portait le LRC de « DNA. », 186 s)."""

    _LRC = "[00:00.22]I got, I got\n[03:03.00]fin"

    def test_pur(self):
        from src.utils.lrc_garde import extrait_sans_lrc as f

        assert f("DNA. (Remix) [Mixed]") and f("DNA. (Mixed)")
        assert f("The Heart Part 5 (Mixed) [Global Mix 1]")
        assert f("M.A.A.d city / Say (Mixed)")
        assert f("One Dance", "Paris, Vol. 6 (DJ Mix)")
        assert not f("Poetic Justice [Tera Kora & Dave Nunes Remix]")
        assert not f("DNA.", "DAMN.") and not f(None)

    @pytest.mark.parametrize("titre", ["DNA. (Remix) [Mixed]", "DNA. (Mixed)"])
    @pytest.mark.parametrize("source", ["ytmusic", "lrclib", "deezer_paroles"])
    def test_le_lrc_trouve_n_est_pas_recevable(self, source, titre):
        from src.enrichment.reconcile import _reconcile_lyrics_synced

        obs = [Observation("lyrics_synced", self._LRC, source)]
        res = _reconcile_lyrics_synced(obs, 185, titre=titre)
        assert res is not None and res.value is None
        res = _reconcile_lyrics_synced(obs, 185, titre="DNA.")
        assert res is not None and res.value == self._LRC

    def test_il_ne_se_cherche_plus_et_ne_manque_pas(self):
        from src.services.runtime import Manque, est_manquant
        from src.utils.lrc_garde import sans_timestamps

        segment, morceau = _t("DNA. (Mixed)", tid=1), _t("DNA.", tid=2)
        assert sans_timestamps(segment) and not sans_lrc(segment)  # le texte, si
        assert not sans_timestamps(morceau)
        assert not est_manquant(segment, Manque.TIMESTAMPS)
        assert est_manquant(morceau, Manque.TIMESTAMPS)


class TestMinutageQuiRecule:
    """Revue du 2026-12-25 (P11) : 15 morceaux, tous LRCLIB."""

    def _lrc(self, *temps):
        return "\n".join(f"[{t // 60:02d}:{t % 60:02d}.00] ligne {i}" for i, t in enumerate(temps))

    def _verdict(self, duree=200, **lrc):
        return verdict_lrc([Observation("lyrics_synced", v, s) for s, v in lrc.items()], duree)

    def test_deux_voix_se_remettent_en_ordre(self):
        res = self._verdict(lrclib=self._lrc(10, 52, 48, 60))
        assert [x[4:6] for x in res.value.splitlines()] == ["10", "48", "52", "00"]
        assert res.value.splitlines()[1].endswith("ligne 2") and res.source == "LRCLIB"

    def test_une_ligne_minutee_ailleurs_cede_a_l_autre_source(self):
        """« Complexion » : 263 s puis 202 s chez LRCLIB, juste chez YouTube Music."""
        faux, juste = self._lrc(10, 190, 60, 195), self._lrc(10, 50, 60, 150)
        res = self._verdict(lrclib=faux, ytmusic=juste)
        assert (res.source, res.value) == ("YouTube Music", juste)

    def test_sans_autre_source_il_est_remis_en_ordre(self):
        res = self._verdict(lrclib=self._lrc(10, 190, 60, 195))
        assert [x.split()[-1] for x in res.value.splitlines()] == ["0", "2", "1", "3"]

    def test_un_lrc_en_ordre_reste_tel_quel(self):
        brut = "[ti:Titre]\n[00:10.00] a\n[00:09.50] b\n"  # un arrondi, pas un recul
        assert self._verdict(lrclib=brut).value == brut
