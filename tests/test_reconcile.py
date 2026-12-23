"""Tests du moteur de réconciliation (src/enrichment/reconcile).

Le moteur est PUR : il prend des `Observation` et rend un verdict par champ.
- BPM : on vérifie que la sémantique de `reconcile_bpm` (§8.3) est préservée à
  travers la couche observations (mêmes cas que test_bpm_vote, format différent).
- key/mode : la paire d'une source complète bat toute source incomplète.
- défaut : « meilleure confiance » puis fiabilité de source.
"""

import pytest

from src.enrichment.observation import Observation
from src.enrichment.reconcile import (
    LEGACY_SOURCE,
    MANUAL_SOURCE,
    apply_resolutions,
    reconcile,
    reconcile_spotify_streams,
)
from src.models import Artist, Track

# Attrs routés vers le sous-objet track.audio par le helper _track (Phase 5).
_AUDIO_ATTRS = {
    "bpm",
    "bpm_alt",
    "bpm_source",
    "bpm_confidence",
    "key",
    "mode",
    "key_mode_source",
    "musical_key",
    "time_signature",
    "reccobeats_resolution",
}


def _obs(field, value, source, confidence=None):
    return Observation(field=field, value=value, source=source, confidence=confidence)


class TestReconcileBpm:
    def test_deux_octaves_double_confirme(self):
        # Parité avec test_bpm_vote : 74 + 145 → valeur haute mesurée, alt basse.
        res = reconcile([_obs("bpm", 74, "deezer"), _obs("bpm", 145, "reccobeats")])
        bpm = res["bpm"]
        assert bpm.value == 145
        assert bpm.alt == 74
        assert bpm.confidence == 2
        assert bpm.source == "reccobeats+deezer"

    def test_deezer_seul_ne_fait_pas_monter_l_octave(self):
        # A2H « Petit Cœur » : le verdict de lecture suit le consensus
        # indépendant (ReccoBeats et SongBPM 75), pas le ×2 de Deezer.
        res = reconcile(
            [
                _obs("bpm", 150, "deezer"),
                _obs("bpm", 75, "reccobeats"),
                _obs("bpm", 75, "songbpm"),
            ]
        )
        assert (res["bpm"].value, res["bpm"].alt) == (75, 150)

    def test_source_isolee_gardee_telle_quelle(self):
        # Plus de doublement d'un BPM isolé sous 90 (retiré le 2026-10-30).
        res = reconcile([_obs("bpm", 71, "deezer")])
        assert res["bpm"].value == 71
        assert res["bpm"].alt == 142

    def test_valeurs_invalides_ignorees(self):
        # 900 hors borne, "abc" non numérique → seul 120 subsiste.
        res = reconcile(
            [
                _obs("bpm", 900, "deezer"),
                _obs("bpm", "abc", "songbpm"),
                _obs("bpm", 120, "getsongbpm"),
            ]
        )
        assert res["bpm"].value == 120

    def test_aucun_bpm_valide_pas_de_resolution(self):
        res = reconcile([_obs("bpm", None, "deezer"), _obs("bpm", 900, "songbpm")])
        assert "bpm" not in res

    def test_le_vote_prime_sur_la_fiabilite(self):
        res = reconcile(
            [
                _obs("bpm", 100, "deezer"),
                _obs("bpm", 101, "songbpm"),
                _obs("bpm", 150, "reccobeats"),
            ]
        )
        assert res["bpm"].value == 101
        assert res["bpm"].confidence == 2


class TestReconcileKeyMode:
    def test_source_complete_bat_source_incomplete(self):
        # reccobeats fournit key+mode ; getsongbpm seulement key → paire reccobeats.
        res = reconcile(
            [
                _obs("key", 5, "reccobeats"),
                _obs("mode", 1, "reccobeats"),
                _obs("key", 7, "getsongbpm"),
            ]
        )
        assert res["key"].value == 5
        assert res["key"].source == "reccobeats"
        assert res["mode"].value == 1
        assert res["mode"].source == "reccobeats"

    def test_complete_bat_incomplete_meme_avec_confiance_moindre(self):
        # getsongbpm complet (conf None) bat reccobeats incomplet (conf haute).
        res = reconcile(
            [
                _obs("key", 3, "getsongbpm"),
                _obs("mode", 0, "getsongbpm"),
                _obs("key", 9, "reccobeats", confidence=5),
            ]
        )
        assert res["key"].source == "getsongbpm"
        assert res["mode"].source == "getsongbpm"

    def test_deux_sources_completes_la_fiabilite_tranche(self):
        # reccobeats (rang 3) > getsongbpm (rang 2) à confiance égale (None).
        res = reconcile(
            [
                _obs("key", 5, "reccobeats"),
                _obs("mode", 1, "reccobeats"),
                _obs("key", 7, "getsongbpm"),
                _obs("mode", 0, "getsongbpm"),
            ]
        )
        assert res["key"].value == 5
        assert res["mode"].value == 1

    def test_deux_voix_battent_la_source_la_plus_fiable(self):
        # Kanye / Kid Cudi « Erase Me » : GetSongBPM et SongBPM la majeur (deux
        # voix) contre ReccoBeats si mineur (avant : si mineur, rang 3).
        obs = [
            _obs("key", 9, "getsongbpm"),
            _obs("mode", 1, "getsongbpm"),
            _obs("key", 11, "reccobeats"),
            _obs("mode", 0, "reccobeats"),
            _obs("key", 9, "songbpm"),
            _obs("mode", 1, "songbpm"),
        ]
        res = reconcile(obs)
        assert (res["key"].value, res["mode"].value) == (9, 1)
        assert res["key"].source == "songbpm"

    def test_reccobeats_et_songbpm_ne_font_qu_une_voix(self):
        # Une voix contre une : la fiabilité tranche, comme avant.
        res = reconcile(
            [
                _obs("key", 9, "getsongbpm"),
                _obs("mode", 1, "getsongbpm"),
                _obs("key", 4, "reccobeats"),
                _obs("mode", 0, "reccobeats"),
                _obs("key", 4, "songbpm"),
                _obs("mode", 0, "songbpm"),
            ]
        )
        assert res["key"].source == "reccobeats"

    def test_la_relative_vote_avec_la_tonalite(self):
        # do majeur (GetSongBPM) et la mineur (Deezer) : même armure, deux voix
        # contre ReccoBeats mi majeur ; la plus fiable de l'armure gagnante.
        res = reconcile(
            [
                _obs("key", 0, "getsongbpm"),
                _obs("mode", 1, "getsongbpm"),
                _obs("key", 9, "deezer"),
                _obs("mode", 0, "deezer"),
                _obs("key", 4, "reccobeats"),
                _obs("mode", 1, "reccobeats"),
            ]
        )
        assert (res["key"].value, res["mode"].value) == (0, 1)

    def test_aucune_source_complete_rien_emis(self):
        # deezer ne donne que key, songbpm que mode : aucune paire complète →
        # aucun verdict (mais les observations sont conservées côté persistance
        # pour le run suivant, hors périmètre du moteur pur).
        res = reconcile([_obs("key", 4, "deezer"), _obs("mode", 1, "songbpm")])
        assert "key" not in res
        assert "mode" not in res

    def test_key_seul_sans_mode_rien_emis(self):
        res = reconcile([_obs("key", 4, "deezer")])
        assert res == {}


class TestReconcileManual:
    """La source `manual` court-circuite le vote (correction humaine gagne toujours)."""

    def test_manual_bat_un_vote_bpm_a_trois_sources(self):
        # 3 sources concordent sur 120 (confiance 3), mais une saisie manuelle à
        # 95 doit primer : verdict verbatim, sans départage demi/double.
        res = reconcile(
            [
                _obs("bpm", 120, "deezer"),
                _obs("bpm", 120, "getsongbpm"),
                _obs("bpm", 120, "reccobeats"),
                _obs("bpm", 95, "manual"),
            ]
        )
        assert res["bpm"].value == 95
        assert res["bpm"].source == "manual"
        assert res["bpm"].alt is None

    def test_manual_bpm_isole_non_double(self):
        # 71 seul via une source auto serait doublé (142) ; manuel = verbatim.
        res = reconcile([_obs("bpm", 71, "manual")])
        assert res["bpm"].value == 71
        assert res["bpm"].source == "manual"

    def test_manual_bpm_invalide_retombe_sur_le_vote(self):
        # Valeur manuelle hors borne → ignorée, le vote reprend la main.
        res = reconcile([_obs("bpm", 900, "manual"), _obs("bpm", 120, "deezer")])
        assert res["bpm"].value == 120
        assert res["bpm"].source == "deezer"

    def test_manual_key_mode_bat_une_paire_complete(self):
        # reccobeats fournit une paire complète, mais la saisie manuelle prime.
        res = reconcile(
            [
                _obs("key", 5, "reccobeats"),
                _obs("mode", 1, "reccobeats"),
                _obs("key", 8, "manual"),
                _obs("mode", 0, "manual"),
            ]
        )
        assert res["key"].value == 8
        assert res["key"].source == "manual"
        assert res["mode"].value == 0
        assert res["mode"].source == "manual"

    def test_manual_key_mode_seuls_emettent(self):
        # Manuel = paire complète à lui seul → verdict même sans autre source.
        res = reconcile([_obs("key", 2, "manual"), _obs("mode", 1, "manual")])
        assert res["key"].value == 2
        assert res["mode"].value == 1


class TestReconcileDefault:
    """Le repli GÉNÉRIQUE : les champs sans stratégie déclarée.

    Ces tests utilisaient `duration` comme exemple ; il a depuis (lot B) son
    propre ordre de priorité et ne passe donc plus par ici. `genre` reste un
    vrai champ générique — c'est-à-dire un champ dont personne n'a encore eu
    besoin de trancher les sources.
    """

    def test_meilleure_confiance_gagne(self):
        res = reconcile(
            [
                _obs("genre", "rap", "deezer", confidence=1),
                _obs("genre", "trap", "songbpm", confidence=3),
            ]
        )
        assert res["genre"].value == "trap"
        assert res["genre"].source == "songbpm"

    def test_confiance_none_perd_contre_numerique(self):
        res = reconcile(
            [_obs("genre", "rap", "deezer"), _obs("genre", "trap", "songbpm", confidence=0)]
        )
        assert res["genre"].value == "trap"

    def test_egalite_confiance_la_fiabilite_tranche(self):
        # reccobeats (rang 3) > deezer (rang 0) à confiance égale.
        res = reconcile(
            [
                _obs("genre", "rap", "deezer", confidence=1),
                _obs("genre", "trap", "reccobeats", confidence=1),
            ]
        )
        assert res["genre"].value == "trap"


class TestReconcileLyricsSynced:
    """Stratégie `lyrics_synced` : délègue à `compare_synced`, repli Musixmatch."""

    # LRC concordants (mêmes lignes, même timeline) → confidence 2, LRCLIB gagne.
    _LRC = "[00:01.00]alpha\n[00:05.00]beta\n[00:10.00]gamma\n[00:15.00]delta"
    # Décalé de +30 s (divergence), durée réelle proche du second.
    _LRC_LATE = "[00:30.00]alpha\n[01:00.00]beta\n[02:00.00]gamma\n[03:00.00]delta"
    _LRC_EARLY = "[00:00.00]alpha\n[00:30.00]beta\n[01:30.00]gamma\n[02:30.00]delta"

    def test_deux_sources_concordantes_confidence_2(self):
        res = reconcile(
            [
                _obs("lyrics_synced", self._LRC, "lrclib"),
                _obs("lyrics_synced", self._LRC, "ytmusic"),
            ]
        )
        r = res["lyrics_synced"]
        assert r.source == "LRCLIB"
        assert r.confidence == 2.0
        assert r.value == self._LRC

    def test_une_seule_source_confidence_1(self):
        res = reconcile([_obs("lyrics_synced", self._LRC, "lrclib")])
        r = res["lyrics_synced"]
        assert r.source == "LRCLIB"
        assert r.confidence == 1.0

    def test_delegation_compare_synced_ytm_seul(self):
        res = reconcile([_obs("lyrics_synced", self._LRC, "ytmusic")])
        assert res["lyrics_synced"].source == "YouTube Music"

    def test_divergence_departagee_par_la_duree(self):
        # LRCLIB finit à 3:00, YTM à 2:30 ; durée réelle 150 s → YTM plus proche.
        res = reconcile(
            [
                _obs("lyrics_synced", self._LRC_LATE, "lrclib"),
                _obs("lyrics_synced", self._LRC_EARLY, "ytmusic"),
            ],
            track_duration=150,
        )
        assert res["lyrics_synced"].source == "YouTube Music"
        assert res["lyrics_synced"].confidence == 1.0

    def test_repli_musixmatch_seul(self):
        res = reconcile([_obs("lyrics_synced", self._LRC, "musixmatch")])
        r = res["lyrics_synced"]
        assert r.source == "Musixmatch"
        assert r.confidence == 1.0
        assert r.value == self._LRC

    def test_lrclib_ytm_prioritaires_sur_musixmatch(self):
        # LRCLIB/YTM présents → compare_synced tranche, Musixmatch ignoré.
        res = reconcile(
            [
                _obs("lyrics_synced", self._LRC, "lrclib"),
                _obs("lyrics_synced", self._LRC, "ytmusic"),
                _obs("lyrics_synced", "[00:02.00]autre", "musixmatch"),
            ]
        )
        assert res["lyrics_synced"].source == "LRCLIB"

    def test_apply_resolutions_pilote_les_trois_colonnes(self):
        track = Track(title="X", artist=Artist(name="A"))
        apply_resolutions(
            track,
            reconcile(
                [
                    _obs("lyrics_synced", self._LRC, "lrclib"),
                    _obs("lyrics_synced", self._LRC, "ytmusic"),
                ]
            ),
        )
        assert track.lyrics.synced == self._LRC
        assert track.lyrics.synced_source == "LRCLIB"
        assert track.lyrics.synced_confidence == 2  # INTEGER legacy (float casté)


class TestReconcileEmpty:
    def test_aucune_observation(self):
        assert reconcile([]) == {}


class TestApplyResolutions:
    """apply_resolutions pilote les colonnes legacy (remplace BpmBallot.finalize)."""

    def _track(self, **attrs):
        track = Track(title="X", artist=Artist(name="A"))
        for name, value in attrs.items():
            setattr(track.audio if name in _AUDIO_ATTRS else track, name, value)
        return track

    def test_bpm_pilote_les_quatre_colonnes(self):
        track = self._track()
        apply_resolutions(
            track, reconcile([_obs("bpm", 74, "deezer"), _obs("bpm", 145, "reccobeats")])
        )
        assert track.audio.bpm == 145
        assert track.audio.bpm_alt == 74
        assert track.audio.bpm_source == "reccobeats+deezer"
        assert track.audio.bpm_confidence == 2  # INTEGER legacy (float du moteur casté)

    def test_time_signature_pilote(self):
        # E7-D2 : time_signature reconstruit depuis son observation (write-through).
        track = self._track()
        apply_resolutions(track, reconcile([_obs("time_signature", "4/4", "getsongbpm")]))
        assert track.audio.time_signature == "4/4"

    def test_key_mode_normalises_et_musical_key(self):
        # songbpm "minor" + reccobeats numériques → paire complète, mode=0 (fix bug).
        track = self._track()
        obs = [
            _obs("key", 8, "reccobeats"),
            _obs("mode", 0, "reccobeats"),
            _obs("key", 8, "songbpm"),
            _obs("mode", 0, "songbpm"),
        ]
        apply_resolutions(track, reconcile(obs))
        assert track.audio.key == 8
        assert track.audio.mode == 0
        assert track.audio.key_mode_source == "reccobeats"
        assert track.audio.musical_key == "Sol#/Lab mineur"

    def test_champ_absent_non_touche(self):
        # Aucune observation bpm → bpm existant préservé (pas d'écrasement).
        track = self._track(bpm=99, bpm_source="manuel")
        apply_resolutions(track, reconcile([_obs("key", 5, "deezer")]))
        assert track.audio.bpm == 99
        assert track.audio.bpm_source == "manuel"

    def test_paire_incomplete_ne_pilote_pas(self):
        # key seul (pas de mode) → moteur n'émet rien → track.audio.key inchangé.
        track = self._track()
        apply_resolutions(track, reconcile([_obs("key", 5, "deezer")]))
        assert track.audio.key is None


class TestReconcileLegacy:
    """Règle backfill `source='legacy'` (E7-D0) : verbatim si seule, écartée du
    vote dès qu'une source réelle existe."""

    def test_bpm_legacy_seul_verbatim_pas_de_re_vote(self):
        # Colonne 88 (consensus, non doublé) + bpm_alt 176 : la legacy reprend 88
        # TEL QUEL. Un re-vote la doublerait à 176 (candidat isolé < 90) → le test
        # échouerait, prouvant que la branche verbatim est bien empruntée.
        res = reconcile([_obs("bpm", 88, "legacy"), _obs("bpm_alt", 176, "legacy")])
        assert res["bpm"].value == 88
        assert res["bpm"].alt == 176
        assert res["bpm"].source == "legacy"

    def test_bpm_legacy_seul_sans_alt(self):
        res = reconcile([_obs("bpm", 120, "legacy")])
        assert res["bpm"].value == 120
        assert res["bpm"].alt is None

    def test_bpm_legacy_ecartee_si_source_reelle(self):
        # legacy 88 + songbpm 140 : la legacy est écartée, seul songbpm vote.
        res = reconcile([_obs("bpm", 88, "legacy"), _obs("bpm", 140, "songbpm")])
        assert res["bpm"].value == 140
        assert res["bpm"].source == "songbpm"

    def test_paire_key_mode_legacy_seule_utilisee(self):
        res = reconcile([_obs("key", 5, "legacy"), _obs("mode", 1, "legacy")])
        assert res["key"].value == 5
        assert res["mode"].value == 1
        assert res["key"].source == "legacy"

    def test_key_mode_legacy_ecartee_si_source_reelle(self):
        # legacy (5,1) + songbpm complet (8,0) : la paire réelle gagne.
        res = reconcile(
            [
                _obs("key", 5, "legacy"),
                _obs("mode", 1, "legacy"),
                _obs("key", 8, "songbpm"),
                _obs("mode", 0, "songbpm"),
            ]
        )
        assert res["key"].value == 8
        assert res["mode"].value == 0
        assert res["key"].source == "songbpm"

    def test_champ_defaut_legacy_seul_puis_ecarte(self):
        # time_signature (stratégie par défaut) : legacy seul utilisé…
        res = reconcile([_obs("time_signature", "4/4", "legacy")])
        assert res["time_signature"].value == "4/4"
        # …mais écarté dès qu'une source réelle existe.
        res = reconcile(
            [_obs("time_signature", "4/4", "legacy"), _obs("time_signature", "3/4", "songbpm")]
        )
        assert res["time_signature"].value == "3/4"

    def test_bpm_alt_seul_n_emet_aucun_verdict(self):
        # bpm_alt n'est jamais un verdict autonome (consommé par la stratégie bpm).
        res = reconcile([_obs("bpm_alt", 90, "legacy")])
        assert "bpm" not in res
        assert "bpm_alt" not in res


# ── Streams Spotify : deux sources, aucun vote numerique ─────────────────────
class TestArbitrageStreamsSpotify:
    """Kworb et le scrape des pages Spotify mesurent la MEME grandeur.

    Un ecart entre eux est un decalage de FRAICHEUR (Kworb porte sa date
    « Last updated », parfois vieille de plusieurs mois), pas un desaccord de
    mesure : moyenner ou prendre le maximum fabriquerait un nombre que personne
    ne publie. On designe donc une source maitre, l'autre servant de repli.
    """

    @staticmethod
    def _obs(source, value, confidence=None):
        return Observation(
            field="spotify_streams", value=value, source=source, confidence=confidence
        )

    def test_le_maitre_gagne_meme_avec_la_valeur_la_plus_basse(self):
        """Le point du dispositif : ce n'est PAS le plus grand nombre qui gagne."""
        obs = [self._obs("kworb", 100), self._obs("spotify_web", 999)]
        assert reconcile_spotify_streams(obs, "kworb").value == 100

    @staticmethod
    def _lues(kworb, spotify, lu_k="2026-06-06 00:00:00", lu_s="2026-06-16 00:00:00"):
        return [
            Observation("spotify_streams", kworb, "kworb", seen_at=lu_k),
            Observation("spotify_streams", spotify, "spotify_web", seen_at=lu_s),
        ]

    @pytest.mark.parametrize(
        "obs, rythme, attendu",
        [
            # Plus récent ET plus haut : la lecture la plus fraîche du compteur.
            ((100, 150), 5, 150),
            ((100, 150), None, 150),
            # Plus bas : Kworb somme des éditions (« Day 'N' Nite »).
            ((300, 150), 5, 300),
            # Plus haut mais plus ANCIEN, ou de date inconnue : Kworb.
            ((100, 150, "2026-06-16 00:00:00", "2026-06-06 00:00:00"), 5, 100),
            ((100, 150, None), 5, 100),
            # « 365 jours (Version instrumentale) » : fondu dans l'original.
            ((244_487, 7_106_145, "2026-06-06", "2026-11-25 15:03:54"), 24, 244_487),
            # « AMERICA HAS A PROBLEM » : le remix chez Kworb, l'original ici.
            ((144_992_065, 203_446_822, "2026-12-21", "2026-12-22 11:55:05"), 20_973, 144_992_065),
            # « La Symphonie Des Chargeurs » : 3 fois le rythme, une vraie hausse.
            ((302_001, 349_430, "2026-03-18", "2026-12-17 00:00:00"), 58, 349_430),
            # « Acacia » de Vald : un rythme de 1 par jour ne dément pas +0,06 %.
            ((5_888_324, 5_891_912, "2026-12-04", "2026-12-18 22:03:19"), 1, 5_891_912),
        ],
    )
    def test_spotify_plus_recent_et_plus_haut_devance_kworb(self, obs, rythme, attendu):
        """Décision utilisateur 2026-12-23 (E6)."""
        assert reconcile_spotify_streams(self._lues(*obs), "kworb", rythme).value == attendu

    def test_une_saisie_reste_devant_la_plus_fraiche(self):
        obs = [*self._lues(100, 150), self._obs("manual", 5)]
        assert reconcile_spotify_streams(obs, "kworb", 5).value == 5

    def test_la_bascule_tient_en_un_reglage(self):
        obs = [self._obs("kworb", 100), self._obs("spotify_web", 999)]
        assert reconcile_spotify_streams(obs, "spotify_web").value == 999

    def test_l_ordre_des_observations_est_sans_effet(self):
        """Consequence recherchee : « Kworb puis Spotify » et l'inverse laissent
        la base dans le meme etat."""
        a = [self._obs("kworb", 100), self._obs("spotify_web", 999)]
        b = [self._obs("spotify_web", 999), self._obs("kworb", 100)]
        assert reconcile_spotify_streams(a, "kworb") == reconcile_spotify_streams(b, "kworb")

    def test_repli_quand_le_maitre_n_a_rien(self):
        """La raison d'etre du chantier : Kworb ne couvre pas tous les artistes."""
        obs = [self._obs("spotify_web", 777)]
        verdict = reconcile_spotify_streams(obs, "kworb")
        assert verdict.value == 777
        assert verdict.source == "spotify_web"

    def test_une_saisie_manuelle_court_circuite(self):
        obs = [self._obs("kworb", 100), self._obs("manual", 5)]
        verdict = reconcile_spotify_streams(obs, "kworb")
        assert verdict.value == 5
        assert verdict.source == MANUAL_SOURCE

    def test_une_observation_legacy_ne_bat_pas_une_source_reelle(self):
        obs = [self._obs(LEGACY_SOURCE, 1), self._obs("spotify_web", 777)]
        assert reconcile_spotify_streams(obs, "kworb").value == 777

    def test_aucune_valeur_exploitable(self):
        assert reconcile_spotify_streams([self._obs("kworb", None)], "kworb") is None
        assert reconcile_spotify_streams([], "kworb") is None

    def test_une_source_inattendue_n_est_pas_perdue(self):
        """Renommage ou source non declaree : on garde la donnee, mais sans la
        faire passer pour le verdict d'une source connue."""
        verdict = reconcile_spotify_streams([self._obs("source_inconnue", 42)], "kworb")
        assert verdict.value == 42
        assert verdict.source == "source_inconnue"

    def test_le_champ_passe_par_reconcile_complet(self):
        """L'arbitrage doit etre atteint par `reconcile()`, pas seulement en appel
        direct : sinon le repli generique (`BPM_SOURCE_RANK`, ou les deux sources
        valent 0) trancherait au hasard."""
        obs = [self._obs("kworb", 100), self._obs("spotify_web", 999)]
        res = reconcile(obs, streams_master="spotify_web")
        assert res["spotify_streams"].value == 999


class TestChampsDeclares:
    """Prérequis du lot B (2026-09-28) : un champ DÉCLARÉ se recoupe, il ne se
    tranche pas — même avec deux sources, aucun verdict, aucun avertissement."""

    def test_le_champ_propose_par_songbpm_en_fait_partie(self):
        from src.enrichment.reconcile import CHAMPS_DECLARES
        from src.utils.spotify_identity import CHAMP_ID_PROPOSE

        assert CHAMP_ID_PROPOSE in CHAMPS_DECLARES

    def test_jamais_arbitre(self, caplog):
        from src.enrichment.observation import Observation
        from src.enrichment.reconcile import reconcile

        obs = [
            Observation("spotify_id_propose", "A" * 22, "songbpm"),
            Observation("spotify_id_propose", "B" * 22, "autre"),
        ]
        with caplog.at_level("WARNING"):
            assert "spotify_id_propose" not in reconcile(obs)
        assert not [r for r in caplog.records if "GÉNÉRIQUE" in r.getMessage()]

    def test_la_duree_audio_du_lrc_en_fait_partie(self, caplog):
        """2026-10-27 : la durée de l'audio d'un LRC se lit par source, dans la
        stratégie LRC ; LRCLIB et YTM ensemble ne la font pas trancher."""
        from src.enrichment.observation import Observation
        from src.enrichment.reconcile import reconcile
        from src.utils.lrc_garde import CHAMP_DUREE_AUDIO

        obs = [
            Observation(CHAMP_DUREE_AUDIO, 212, "lrclib"),
            Observation(CHAMP_DUREE_AUDIO, 204, "ytmusic"),
        ]
        with caplog.at_level("WARNING"):
            assert CHAMP_DUREE_AUDIO not in reconcile(obs)
        assert not [r for r in caplog.records if "GÉNÉRIQUE" in r.getMessage()]


class TestDureeYtmDementie:
    """2026-11-24 : la durée YouTube Music trouvée par le TITRE ne tient pas la
    colonne contre un catalogue lu par ID qui la dément de plus de 10 s."""

    @staticmethod
    def _resoudre(**durees):
        from src.enrichment.observation import Observation
        from src.enrichment.reconcile import DISCOGRAPHY_PRIORITIES, resoudre_duree

        obs = [Observation("duration", v, s) for s, v in durees.items()]
        return resoudre_duree(obs, DISCOGRAPHY_PRIORITIES["duration"], "Enfants terribles")

    def test_spotify_seul_contre_ytm_l_emporte(self):
        assert self._resoudre(ytmusic=248, spotify_web=232).value == 232

    def test_un_catalogue_qui_soutient_ytm_la_garde(self):
        r = self._resoudre(ytmusic=295, spotify_web=270, deezer=295)
        assert r.value == 295

    def test_un_petit_ecart_ne_change_rien(self):
        from src.enrichment.observation import Observation
        from src.enrichment.reconcile import ytm_dementie_par_les_catalogues

        assert not ytm_dementie_par_les_catalogues(
            240, [Observation("duration", 235, "spotify_web")]
        )
