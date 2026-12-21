"""Tiret dans une parenthèse, « Full Mix », « Remix de X », nombre final, élision
parlée (2026-12-19, trouvés en cherchant l'original des « (Instrumental) »)."""

import pytest

from src.utils.version_descriptors import (
    cle_de_socle,
    elisions_developpees,
    meme_version,
    memes_parties,
    parse_variant,
    titres_equivalents,
)


@pytest.mark.parametrize(
    ("titre", "socle", "nature", "remixeur", "edition"),
    [
        ("ATLiens (Bad Boy Remix - Instrumental)", "ATLiens", "remix_named", "Bad Boy", None),
        ("DARE (Chab Remix - Radio Edit)", "DARE", "remix_named", "Chab", "Radio Edit"),
        ("Takeover (Instrumental - BTB Version)", "Takeover", "rendition", None, None),
        ("DARE (Album Version - Edit)", "DARE", "none", None, "Album Version - Edit"),
        ("Git Up, Git Out (Full Mix - Clean)", "Git Up, Git Out", "none", None, "Full Mix Clean"),
        ("X (Full Mix)", "X", "none", None, "Full Mix"),
        ("Ma benz (Remix de B.O.S.S)", "Ma benz", "remix_named", "B.O.S.S", None),
        ("Revolver (Remix by Chi)", "Revolver", "remix_named", "Chi", None),
        # Hors d'un groupe, ou dans une parenthèse jamais refermée : comme avant.
        ("Dolce Camara - Snight B Remix", "Dolce Camara", "remix_named", "Snight B", None),
        ("X (feat. Y) - Live", "X", "rendition", None, None),
    ],
)
def test_lecture(titre, socle, nature, remixeur, edition):
    v = parse_variant(titre)
    assert (v.socle, v.kind.value, v.remixer, v.edition) == (socle, nature, remixeur, edition)


def test_un_disque_entier_n_est_pas_une_edition():
    assert parse_variant("X (Full Album)").edition is None


def test_deux_mix_de_remixeurs_differents():
    a, b = "Git Up, Git Out (Goodie Mob Mix - Clean)", "Git Up, Git Out (OutKast Mix - Clean)"
    assert not meme_version(a, b)
    assert not titres_equivalents("Git Up, Git Out (Full Mix - Clean)", a)
    assert not titres_equivalents("Revolver (Remix by Chi)", "Revolver (Remix by Keor Meteor)")


def test_l_instrumental_d_un_concert_n_est_pas_celui_du_studio():
    live = "Bonnie & Clyde (Live In Vegas Instrumental)"
    studio = "Bonnie & Clyde (Instrumental - BTB Version)"
    assert not titres_equivalents(live, studio)
    assert not meme_version(live, studio)
    assert meme_version("X (Instrumental)", "X (Instrumental - BTB Version)")


def test_nombre_final_nu_sans_partie():
    assert cle_de_socle("SP 98 (Instrumental)") == cle_de_socle("SP98")
    assert cle_de_socle("Le chill") != cle_de_socle("Le chill 2")
    assert cle_de_socle("Scellé Part. 2") == cle_de_socle("Scellé pt. 2 (Chopped & $crewed)")
    assert cle_de_socle("Scellé Part. 2") != cle_de_socle("Scellé Part. 3")
    assert not memes_parties("Freestyle - Part 1", "Freestyle - Part 2")


def test_elision_parlee():
    assert titres_equivalents("C'est arrivé près d'chez toi", "C’est arrivé près de chez toi")
    assert titres_equivalents("J'déboule (Live)", "Je déboule (Live)")
    assert not titres_equivalents("J'déboule (Live)", "Je déboule")
    # Le français ordinaire ne bouge pas, ni les élisions ambiguës.
    for titre in ("L'école d'antan", "J'ai vu", "T'fais quoi", "l'début"):
        assert elisions_developpees(titre) == titre
