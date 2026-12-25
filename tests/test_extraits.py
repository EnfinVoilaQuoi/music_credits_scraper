"""Le segment d'un DJ mix, EXTRAIT des morceaux qu'il passe (décision utilisateur
2026-12-25). Titres de la base : 618 segments, 376 reliés."""

import pytest

from src.models import Artist, Track
from src.models.track import Credit, CreditRole
from src.presentation.fiche import onglet_samples
from src.services.liens_contenus import lier_extraits
from src.utils.extraits import manquantes, morceaux_du_segment, originaux_du_segment
from tests.aide_fiches import artiste_en_base, fiche_en_base


def _f(titre, artiste="Kendrick Lamar", principal=None, role=None, album=None, credites=()):
    t = Track(title=titre, artist=Artist(name=artiste), album=album)
    t.primary_artist_name, t.is_featuring, t.secondary_role = principal, bool(principal), role
    t.genius_url = f"https://genius.com/{titre}"
    t.credits = [Credit(name=n, role=CreditRole.FEATURED, source="genius") for n in credites]
    return t


def _lies(segment, *fiches):
    return [f.title for f in originaux_du_segment(segment, [segment, *fiches])]


@pytest.mark.parametrize(
    ("titre", "morceaux"),
    [
        ("HUMBLE. (Mixed)", ["HUMBLE."]),
        ("Silent Hill (Mixed) [Trap Testament 3]", ["Silent Hill"]),
        ("Unholy / Sticky (Mixed)", ["Unholy", "Sticky"]),
        ("Freestyle #1 (Live From Tramps, New York / 1999) [Mixed]", None),
        ("Know No Better [BROHUG Remix] [Mixed]", ["Know No Better [BROHUG Remix]"]),
    ],
)
def test_les_morceaux_du_titre(titre, morceaux):
    attendu = morceaux or ["Freestyle #1 (Live From Tramps, New York / 1999)"]
    assert morceaux_du_segment(titre) == attendu


def test_le_morceau_et_jamais_un_autre_segment():
    assert _lies(_f("HUMBLE. (Mixed)"), _f("HUMBLE."), _f("HUMBLE. (Mixed) [NYE]")) == ["HUMBLE."]
    assert _lies(_f("HUMBLE."), _f("HUMBLE. (Mixed)")) == []


def test_un_remix_joue_ne_designe_pas_l_original():
    joue = _f("New Gold [Dom Dolla Remix] [Mixed]")
    assert _lies(joue, _f("New Gold")) == []
    assert _lies(joue, _f("New Gold"), _f("New Gold (Dom Dolla Remix)")) == [
        "New Gold (Dom Dolla Remix)"
    ]


def test_un_remix_sans_nom_ne_designe_personne():
    """« Hotline Bling (Remix) » joué par un DJ n'est pas celui de DaBaby."""
    joue = _f("Hotline Bling (Remix) [Mixed]", "Drake")
    assert _lies(joue, _f("Hotline Bling (Remix)", "Drake", "DaBaby")) == []


def test_une_reprise_n_est_pas_le_morceau_joue():
    joue = _f("Chroma / Bad Blood [Mixed]", principal="Virtual Riot")
    assert _lies(joue, _f("Bad Blood", principal="KIDZ BOP Kids", role="Cover")) == []


def test_un_enchainement_prend_le_morceau_de_l_artiste():
    joue = _f("Supersonic / Rap God (Mixed)", "Eminem", "J.J. Fad")
    assert _lies(joue, _f("Rap God", "Eminem"), _f("Rap God", "Eminem", "Un Autre")) == ["Rap God"]


def test_un_seul_morceau_exige_son_interprete():
    joue = _f("Like That (Mixed)", "Future", "Metro Boomin")
    assert _lies(joue, _f("Like That", "Future")) == []
    assert _lies(joue, _f("Like That", "Future", credites=["Metro Boomin"])) == ["Like That"]


def test_un_titre_generique_ne_se_relie_pas():
    assert _lies(_f("Intro (Mixed)"), _f("Intro")) == []


def test_le_lien_se_pose_une_fois_chez_les_soeurs(data_manager):
    """La cible se dit par sa page : la relation est la MÊME chez les deux artistes,
    et le second passage n'ajoute rien."""
    fiches = {}
    for nom, principal in (("Future", None), ("Kendrick Lamar", "Future")):
        a = artiste_en_base(data_manager, nom)
        commun = {"primary_artist_name": principal, "is_featuring": bool(principal)}
        fiche_en_base(data_manager, a, "Like That", genius_id=1, **commun)
        fiche_en_base(data_manager, a, "Like That (Mixed)", genius_id=2, **commun)
        fiches[nom] = a.id

    def passe(nom):
        return lier_extraits(data_manager, nom, data_manager.get_artist_tracks(fiches[nom]))

    assert len(passe("Future")) == 1
    assert passe("Kendrick Lamar") == [] and passe("Future") == []
    for aid in fiches.values():
        segment = next(t for t in data_manager.get_artist_tracks(aid) if "Mixed" in t.title)
        (r,) = segment.relationships
        assert (r["type"], r["title"], r["artist"]) == ("extrait_de", "Like That", "Future")
        assert "track_id" not in r
        assert onglet_samples(segment).sections[0].titre == "Extrait de"


def test_manquantes_dit_l_interprete():
    (r,) = manquantes(_f("X (Mixed)"), [_f("X")], "Kendrick Lamar")
    assert (r["artist"], r["origine"]) == ("Kendrick Lamar", "regle:dj_mix")
