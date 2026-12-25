"""Totaux d'album Spotify : quels enregistrements se somment."""

from src.utils.totaux_albums_spotify import enregistrements_distincts, total_du_disque


def _ed(*pistes):
    """Une édition : (id, titre, durée, compteur)."""
    return {
        "tracks": [(i, t) for i, t, _d, _c in pistes],
        "durations": {i: d for i, _t, d, _c in pistes if d},
        "playcounts": {i: c for i, _t, _d, c in pistes},
    }


class TestEnregistrementsDistincts:
    """Revue du 2026-12-25 (P11) : deux morceaux au même titre d'une édition n'en
    faisaient qu'un dans le total (« Chambre 140 », trois titres en symboles)."""

    def test_deux_interludes_du_meme_disque(self):
        album = {"a": _ed(("i1", "Interlude", 40, 10), ("i2", "Interlude", 47, 20))}
        assert enregistrements_distincts(album) == ["i1", "i2"]
        assert total_du_disque(album, {"i1": 10, "i2": 20}).streams == 30

    def test_le_meme_morceau_deux_fois_sur_le_disque(self):
        """« Trop cher » de Seyté, 165 et 166 s : un seul enregistrement."""
        album = {"a": _ed(("t1", "Trop cher", 165, 10), ("t2", "Trop cher", 166, 7))}
        assert enregistrements_distincts(album) == ["t1"]

    def test_sans_duree_un_titre_reste_un_morceau(self):
        album = {"a": _ed(("i1", "Interlude", None, 10), ("i2", "Interlude", 47, 20))}
        assert enregistrements_distincts(album) == ["i1"]

    def test_d_une_edition_a_l_autre_le_titre_suffit(self):
        """Une réédition remasterisée, plus longue, n'est pas un morceau de plus."""
        album = {"a": _ed(("c1", "Clio 4", 180, 10)), "b": _ed(("c2", "Clio 4", 190, 10))}
        assert enregistrements_distincts(album) == ["c1"]

    def test_l_edition_n_ajoute_que_la_ligne_de_trop(self):
        """La plus éloignée, quel que soit l'ordre du disque."""
        album = {
            "a": _ed(("i1", "Interlude", 40, 10)),
            "b": _ed(("i3", "Interlude", 90, 30), ("i2", "Interlude", 41, 10)),
        }
        assert enregistrements_distincts(album) == ["i1", "i3"]

    def test_le_total_ou_rien(self):
        album = {"a": _ed(("t1", "Un", 100, 10), ("t2", "Deux", 100, 20))}
        assert total_du_disque(album, {"t1": 10}) is None
