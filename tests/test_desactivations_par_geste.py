"""Une IHM ouverte ne défait pas ce qu'un run a désactivé (revue 2026-12-22, G2).

Elle réécrivait la liste COMPLÈTE chargée à l'ouverture de l'artiste : les pages
désactivées par une règle entre-temps repartaient actives, notées « réactivées à
la main » — donc exemptées de la règle à vie, sans aucun geste de l'utilisateur.
"""

from pathlib import Path

import pytest

from src.utils import disabled_tracks_manager as dtm
from src.utils.disabled_tracks_manager import DisabledTracksManager

SRC = Path(__file__).resolve().parents[1] / "src"


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setattr(dtm, "DATA_DIR", tmp_path)
    return DisabledTracksManager()


class TestGesteDeLIhm:
    def test_desactiver_garde_ce_qu_un_run_a_desactive_depuis(self, manager):
        manager.desactiver_a_la_main("Jul", {1})  # l'IHM a chargé {1}
        manager.desactiver("Jul", {2, 3}, "page_supprimee", "regle:page_supprimee")

        assert manager.desactiver_a_la_main("Jul", {4}) == {1, 2, 3, 4}
        assert manager.load_reactivees_a_la_main("Jul") == {}
        assert set(manager.load_motifs("Jul")) == {2, 3}

    def test_reactiver_ne_touche_que_la_page_visee(self, manager):
        manager.desactiver_a_la_main("Jul", {1})
        manager.desactiver("Jul", {2, 3}, "page_supprimee", "regle:page_supprimee")

        assert manager.reactiver_a_la_main("Jul", {2}) == {1, 3}
        # Ce geste-là EST celui de l'utilisateur : la règle s'incline.
        assert set(manager.load_reactivees_a_la_main("Jul")) == {2}

    def test_aucune_ihm_ne_reecrit_la_liste_complete(self):
        fautifs = [
            str(f.relative_to(SRC))
            for dossier in ("gui", "gui_qt")
            for f in (SRC / dossier).rglob("*.py")
            if "save_disabled_tracks" in f.read_text(encoding="utf-8")
        ]
        assert fautifs == []


class TestFichierIllisible:
    @pytest.mark.parametrize("octets", [b'{"disabled_track_ids": [1, 2', b'{"a": "\xe9"}'])
    def test_il_n_est_jamais_reecrit(self, manager, octets):
        fichier = manager._get_artist_file("Jul")
        fichier.write_bytes(octets)

        assert manager.load_disabled_tracks("Jul") == set()
        assert manager.desactiver("Jul", {9}, "page_vide", "regle:page_vide") is False
        assert manager.desactiver_a_la_main("Jul", {9}) == set()
        assert fichier.read_bytes() == octets
