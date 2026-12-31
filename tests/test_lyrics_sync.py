"""Tests de lyrics_sync — parsing LRC, arbitrage LRCLIB/YTM, aligneur de sections.

Verrouille en particulier la MONOTONIE de `annotate_sections` (piège documenté
dans CLAUDE.md : un refrain répété ne doit PAS se caler sur sa 1ʳᵉ occurrence).
"""

import pytest

from src.utils.lyrics_sync import (
    annotate_sections,
    compare_synced,
    extract_sections,
    lrc_last_timestamp,
    meme_minutage,
    minutage_contredit,
    parse_lrc,
    sync_error,
)


class TestParseLrc:
    def test_format_standard(self):
        assert parse_lrc("[00:12.34] Hello") == [(12.34, "Hello")]

    def test_sans_centisecondes(self):
        assert parse_lrc("[01:02]Ligne") == [(62.0, "Ligne")]

    def test_separateur_deux_points(self):
        # Variante [mm:ss:cs] acceptée par la regex
        assert parse_lrc("[00:12:34] Hello") == [(12.34, "Hello")]

    def test_lignes_non_lrc_ignorees(self):
        lrc = "titre du morceau\n[00:05.00] Première\npas un timestamp\n[00:10.00] Deuxième"
        assert parse_lrc(lrc) == [(5.0, "Première"), (10.0, "Deuxième")]

    def test_vide_et_none(self):
        assert parse_lrc("") == []
        assert parse_lrc(None) == []


class TestSyncError:
    def test_depassement_penalise_double(self):
        # Dernier timestamp 110 s pour une durée de 100 s → over=10 → erreur 20
        assert sync_error("[01:50.00] fin", 100.0) == 20.0

    def test_deficit_penalite_simple(self):
        # Dernier timestamp 90 s pour une durée de 100 s → under=10 → erreur 10
        assert sync_error("[01:30.00] fin", 100.0) == 10.0

    def test_sans_duree_ou_sans_lrc(self):
        assert sync_error("[01:30.00] fin", None) is None
        assert sync_error("", 100.0) is None

    def test_last_timestamp(self):
        assert lrc_last_timestamp("[00:05.00] a\n[00:42.00] b") == 42.0
        assert lrc_last_timestamp("pas de lrc") is None


class TestCompareSynced:
    def _lrc(self, *lignes: tuple[int, str]) -> str:
        return "\n".join(f"[{t // 60:02d}:{t % 60:02d}.00] {txt}" for t, txt in lignes)

    def test_aucune_source(self):
        assert compare_synced(None, None) is None
        assert compare_synced("pas du lrc", "", duration=100) is None

    def test_source_unique_lrclib(self):
        lrc = self._lrc((5, "hello"))
        res = compare_synced(lrc, None)
        assert res["source"] == "LRCLIB"
        assert res["confidence"] == 1

    def test_source_unique_ytm(self):
        lrc = self._lrc((5, "hello"))
        res = compare_synced(None, lrc)
        assert res["source"] == "YouTube Music"
        assert res["confidence"] == 1

    def test_concordance_confidence_2_garde_lrclib(self):
        # Mêmes lignes, décalage < 2 s → concordant, LRCLIB retenu
        a = self._lrc((5, "premiere ligne"), (15, "deuxieme ligne"), (25, "troisieme ligne"))
        b = self._lrc((6, "premiere ligne"), (16, "deuxieme ligne"), (26, "troisieme ligne"))
        res = compare_synced(a, b, duration=30)
        assert res["source"] == "LRCLIB"
        assert res["confidence"] == 2
        assert res["lrc"] == a

    def test_divergence_duree_favorise_la_source_coherente(self):
        # LRCLIB déborde largement la durée réelle, YTM colle → YTM gagne
        lrclib = self._lrc((5, "premiere"), (15, "deuxieme"), (290, "fin tardive"))
        ytm = self._lrc((5, "autre un"), (15, "autre deux"), (95, "autre fin"))
        res = compare_synced(lrclib, ytm, duration=100)
        assert res["source"] == "YouTube Music"
        assert res["confidence"] == 1

    def test_divergence_sans_duree_priorite_lrclib(self):
        lrclib = self._lrc((5, "premiere"), (15, "deuxieme"), (290, "fin tardive"))
        ytm = self._lrc((5, "autre un"), (15, "autre deux"), (95, "autre fin"))
        res = compare_synced(lrclib, ytm, duration=None)
        assert res["source"] == "LRCLIB"
        assert res["confidence"] == 1


def _lrc(debut: float, refrain: bool = False, pas: float = 4) -> str:
    lignes = [f"une ligne bien a elle numero {n}" for n in "abcdefgh"]
    if refrain:
        lignes = [x for ligne in lignes for x in (ligne, "le refrain qui revient")]
    instants = [debut + i * pas for i in range(len(lignes))]
    return "\n".join(
        f"[{int(t // 60):02d}:{t % 60:05.2f}]{x}" for t, x in zip(instants, lignes, strict=True)
    )


class TestMinutagesContredits:
    """Deux LRC du même morceau décalés l'un de l'autre (2026-12-26)."""

    def test_un_refrain_repete_ne_fait_pas_un_desaccord(self):
        res = compare_synced(_lrc(10, refrain=True), _lrc(10.4, refrain=True), 100)
        assert (res["source"], res["confidence"]) == ("LRCLIB", 2)

    @pytest.mark.parametrize(
        ("deezer", "attendu"),
        [
            (19.5, ("YouTube Music", 2)),
            (10.5, ("LRCLIB", 2)),
            (40, ("Deezer", 1)),
        ],
    )
    def test_deezer_departage(self, deezer, attendu):
        res = compare_synced(_lrc(10), _lrc(19), 60, deezer_lrc=_lrc(deezer))
        assert (res["source"], res["confidence"]) == attendu
        assert not minutage_contredit(_lrc(10), _lrc(19), 60, _lrc(deezer))

    @pytest.mark.parametrize(
        ("audios", "attendu"),
        [
            ({"lrclib": 241, "ytmusic": 231}, "YouTube Music"),
            ({"lrclib": 230, "ytmusic": 247}, "LRCLIB"),
            # Les deux audios ont la durée du morceau : rien ne tranche.
            ({"lrclib": 230, "ytmusic": 231}, None),
            ({"lrclib": 230}, None),
        ],
    )
    def test_l_audio_departage(self, audios, attendu):
        a, b = _lrc(10), _lrc(19)
        assert minutage_contredit(a, b, 230, None, audios) is (attendu is None)
        if attendu:
            assert compare_synced(a, b, 230, audios=audios)["source"] == attendu

    def test_un_lrc_copie_n_est_pas_une_seconde_source(self):
        """LRCLIB recopie parfois le LRC de YouTube Music, au centième (2026-12-26)."""
        assert compare_synced(_lrc(10), _lrc(10), 60)["confidence"] == 1
        assert compare_synced(_lrc(10), _lrc(10.4), 60)["confidence"] == 2

    @pytest.mark.parametrize(
        ("fournisseur", "deezer", "confiance", "tranche"),
        [
            ("musixmatch", 19.3, 2, True),
            # Deezer sert LyricFind : YouTube Music aussi, c'est la même voix.
            ("lyricfind", 19.3, 1, False),
            (None, 19, 1, False),
            (None, 19.3, 2, True),
        ],
    )
    def test_deezer_ne_confirme_pas_son_propre_fournisseur(
        self, fournisseur, deezer, confiance, tranche
    ):
        noms = {"ytmusic": fournisseur}
        res = compare_synced(_lrc(10), _lrc(19), 60, deezer_lrc=_lrc(deezer), fournisseurs=noms)
        assert (res["source"], res["confidence"]) == ("YouTube Music", confiance)
        assert minutage_contredit(_lrc(10), _lrc(19), 60, _lrc(deezer), None, noms) is not tranche

    def test_l_audio_tranche_quand_deezer_n_est_qu_un_echo(self):
        audios = {"lrclib": 60, "ytmusic": 75}
        res = compare_synced(_lrc(10), _lrc(19), 60, deezer_lrc=_lrc(19), audios=audios)
        assert res["source"] == "LRCLIB"

    def test_trop_peu_de_lignes_communes(self):
        assert meme_minutage(_lrc(10), "[00:01.00]autre chose") is None


class TestAnnotateSections:
    def test_sections_annotees_avec_intervalles(self):
        structured = "\n".join(
            [
                "[Couplet 1]",
                "premiere ligne du couplet",
                "",
                "[Refrain]",
                "la ligne du refrain",
            ]
        )
        lrc = "\n".join(
            [
                "[00:05.00] premiere ligne du couplet",
                "[00:30.00] la ligne du refrain",
                "[00:55.00] derniere ligne",
            ]
        )
        out = annotate_sections(structured, lrc)
        lignes = out.splitlines()
        assert lignes[0] == "[Couplet 1  ⏱ 0:05 → 0:30]"
        assert lignes[3] == "[Refrain  ⏱ 0:30 → 0:55]"

    def test_monotonie_refrain_repete(self):
        """RÉGRESSION (CLAUDE.md) : un refrain répété doit se caler sur son
        occurrence SUIVANTE, pas revenir à la première → intervalles croissants."""
        structured = "\n".join(
            [
                "[Couplet 1]",
                "ligne unique du couplet un",
                "",
                "[Refrain]",
                "la la la le refrain",
                "",
                "[Couplet 2]",
                "ligne unique du couplet deux",
                "",
                "[Refrain]",
                "la la la le refrain",
            ]
        )
        lrc = "\n".join(
            [
                "[00:00.00] ligne unique du couplet un",
                "[00:10.00] la la la le refrain",
                "[00:30.00] ligne unique du couplet deux",
                "[00:50.00] la la la le refrain",
                "[01:10.00] outro",
            ]
        )
        out = annotate_sections(structured, lrc)
        lignes = out.splitlines()
        assert "0:10" in lignes[3]  # 1er refrain à 0:10
        assert "0:50" in lignes[9]  # 2e refrain à 0:50, PAS 0:10
        assert "0:10" not in lignes[9]

    def test_sans_lrc_inchange(self):
        structured = "[Couplet]\nune ligne"
        assert annotate_sections(structured, "") == structured

    def test_sans_en_tetes_inchange(self):
        structured = "juste des lignes\nsans sections"
        assert annotate_sections(structured, "[00:05.00] juste des lignes") == structured


class TestCalageDesSections:
    """Deux Structures fausses de *M.A.N* (Josman), vues au tirage du 2026-12-31."""

    def test_un_debut_commun_ne_saute_pas_une_ligne_identique(self):
        # L'intro répète trois lignes au même début ; une seule est celle du couplet.
        # Les trois comptées, le couplet partait sur le refrain final.
        paroles = """[Intro]
Yeah tout le monde
Ça fait longtemps que ça dure
Ça fait longtemps que ça dure encore
Ça fait longtemps que
[Couplet unique]
Ça fait longtemps que ça dure
Un vers du couplet seulement
[Refrain]
Ça fait longtemps que ça dure
Un vers du refrain seulement"""
        lrc = """[00:02.00] Yeah tout le monde
[00:10.00] Ça fait longtemps que ça dure
[00:16.00] Ça fait longtemps que ça dure encore
[00:22.00] Ça fait longtemps que
[00:30.00] Ça fait longtemps que ça dure
[00:34.00] Un vers du couplet seulement
[03:10.00] Ça fait longtemps que ça dure
[03:14.00] Un vers du refrain seulement"""
        assert [s.start for s in extract_sections(paroles, lrc)] == [2.0, 30.0, 190.0]

    def test_une_section_ne_depasse_pas_une_ligne_sure_qui_la_suit(self):
        # Le LRC note le premier pont autrement ; sa ligne n'est identique qu'à la fin.
        # Sans borne, il s'y calait et le couplet disparaissait.
        paroles = """[Refrain]
Dans mon jardin il n'y a rien
Le refrain se termine ici
[Pont]
Tous mes sentiments sont partis
[Couplet unique]
J'ai des envies de voyage
Et puis le couplet continue
[Pont]
Tous mes sentiments sont partis"""
        lrc = """[00:27.00] Dans mon jardin il n'y a rien
[00:38.00] Le refrain se termine ici
[00:44.00] Oh oh oh
[00:58.00] J'ai des envies de voyage
[01:02.00] Et puis le couplet continue
[02:10.00] Tous mes sentiments sont partis"""
        # Le pont introuvable commence après la dernière ligne sûre du refrain.
        assert [s.start for s in extract_sections(paroles, lrc)] == [27.0, 44.0, 58.0, 130.0]

    def test_un_refrain_ecrit_autrement_ne_borne_pas(self):
        # Le LRC écrit la première reprise comme Genius écrit la seconde.
        paroles = """[Refrain]
Regarde dehors comme il fait beau
[Couplet]
Je suis entouré de tous mes amis
Le couplet se finit ici
[Refrain]
Regarde dehors comme il fait trop beau"""
        lrc = """[00:36.00] Regarde dehors comme il fait trop beau
[00:48.00] Je suis entouré de tous mes amis
[00:52.00] Le couplet se finit ici
[01:25.00] Regarde dehors comme il ferait beau"""
        assert [s.start for s in extract_sections(paroles, lrc)] == [36.0, 48.0, 85.0]
