"""« Titres studio » : ni live, ni version instrumentale d'un morceau en base."""

import pytest

from src.models.track import Track
from src.presentation import table
from src.presentation.filtres import Filtre, filtrer
from src.utils.titres_studio import titres_hors_studio
from src.utils.track_validation import Contexte
from src.utils.version_descriptors import prise_de_concert


def _t(titre, album=None, feat=False, rels=None, duree=None):
    t = Track(title=titre, album=album, is_featuring=feat, duration=duree)
    t.relationships = rels or []
    return t


def _studio(*tracks):
    hors = titres_hors_studio(tracks)
    return [t.title for t in tracks if id(t) not in hors]


@pytest.mark.parametrize(
    ("titre", "attendu"),
    [
        ("Rap God (Concert Version)", True),
        ("Forever (Free Larry Hoover Benefit Concert Version)", True),
        ("Les temps changent (Live)", True),
        ("Imagine ce son en concert", False),
        ("Better Way to Live", False),
        ("À l’ombre du Zénith", False),
    ],
)
def test_prise_de_concert(titre, attendu):
    assert prise_de_concert(titre) is attendu


def test_live_final_nu_seulement_si_le_morceau_est_en_base():
    assert _studio(_t("YOUVOI"), _t("YOUVOI LIVE"), _t("Life I Live"), _t("Can I Live")) == [
        "YOUVOI",
        "Life I Live",
        "Can I Live",
    ]


def test_remix_et_acoustique_comptent():
    titres = ["X", "X (Acoustic)", "X (Snight B Remix)"]
    assert _studio(*map(_t, titres)) == titres


def test_un_segment_de_dj_mix_ne_compte_jamais():
    """Décision utilisateur 2026-12-25, avec ou sans le morceau en base."""
    segments = [_t("X (Mixed)"), _t("Y [Mixed] [Trap Testament 3]"), _t("Z", "Lost Lands [DJ Mix]")]
    assert _studio(_t("X"), *segments) == ["X"]


class TestVersionInstrumentale:
    def test_retiree_si_le_morceau_est_en_base_meme_en_featuring(self):
        assert _studio(_t("X", feat=True), _t("X (Instrumental)")) == ["X"]

    def test_gardee_si_le_morceau_manque(self):
        assert _studio(_t("Y"), _t("Kendra (Instrumental)")) == ["Y", "Kendra (Instrumental)"]

    def test_un_live_ou_un_remix_n_est_pas_son_original(self):
        assert _studio(_t("X (Live)"), _t("X (Instrumental)")) == ["X (Instrumental)"]
        assert len(_studio(_t("X (DJ Y Remix)"), _t("X (Instrumental)"))) == 2

    def test_l_instrumentale_d_un_remix_suit_le_remix(self):
        remix, instru = _t("X (DJ Y Remix)"), _t("X (DJ Y Remix) [Instrumental]")
        assert _studio(remix, instru) == ["X (DJ Y Remix)"]
        assert len(_studio(_t("X"), instru)) == 2

    def test_le_meme_remixeur_sous_une_autre_graphie(self):
        remix = _t("C’est arrivé près de chez toi (Remix de B.O.S.S)")
        instru = _t("C'est arrivé près d'chez toi (B.O.S.S. Remix Instrumental)")
        assert _studio(remix, instru) == [remix.title]

    def test_l_original_nomme_par_une_relation(self):
        rels = [{"type": "version_of", "title": "De Personne Je Ne Serai La Cible"}]
        original = _t("De Personne Je Ne Serai La Cible")
        assert _studio(original, _t("La cible (Instrumental)", rels=rels)) == [original.title]

    def test_la_graphie_pres_sur_le_meme_disque_seulement(self):
        instru = _t("64 Bullets (Instrumental)", "Enter The Dojo Vol. 1")
        assert len(_studio(_t("64 Bullet", "Enter the Dojo Vol.1", feat=True), instru)) == 1
        assert len(_studio(_t("64 Bullet", "Autre disque"), instru)) == 2

    def test_le_numero_et_le_sous_titre_de_l_original(self):
        sp98 = _t("SP 98 (Instrumental)", "Sea Dweller (Version physique)")
        assert _studio(_t("SP98", "Sea Dweller"), sp98) == ["SP98"]
        bp = _t("Bitch Please II (Instrumental)", duree=287)
        assert len(_studio(_t("Bitch Please 2", "MMLP", duree=288), bp)) == 1
        assert len(_studio(_t("Bitch Please 2", "MMLP", duree=240), bp)) == 2
        assert len(_studio(_t("BBL Love (Interlude)"), _t("BBL Love (Instrumental)"))) == 1
        assert len(_studio(_t("Intro (Jefe)"), _t("Intro (Instrumental)"))) == 2


def test_le_filtre_de_la_table():
    lignes = table.construire_lignes([_t("X"), _t("X (Live)"), _t("X (Remix)")], Contexte(), ("A",))
    assert len(filtrer(lignes, Filtre())) == 3
    f = Filtre(hors_studio=False)
    assert [ligne.track.title for ligne in filtrer(lignes, f)] == ["X", "X (Remix)"]
    assert f.categories_reduites
