"""Une certification appartient-elle à CE morceau ? (CORRECTIFS 1.9, 2026-10-09)

Cas réels de l'audit : les refus sont des certifs qui étaient rattachées à tort.
"""

import pytest

from src.models import Artist, Track
from src.utils.cert_titres import certif_du_morceau, remix_d_un_autre
from src.utils.certification_enricher import apply_certifications


@pytest.mark.parametrize(
    ("fiche", "certif"),
    [
        ("Sale mood", "SALE MOOD"),
        ("Cavaliero (Feat. Koba LaD)", "CAVALIERO"),
        ("Paranoid", "PARANOID (FEAT. MR HUDSON)"),
        ("Father Stretch My Hands, Pt. 1", "FATHER STRETCH MY HANDS PT. 1"),
        ("Je danse le mia", "JE DANSE LE MIA REMAST 2016"),
        ("Qui sème le vent récolte le tempo", "QUI SEME LE VENT"),  # coupé par la source
        ("L’empire du côté obscur", "L'empire du c"),  # coupé en plein mot
        ("Make Her Say (I Poke Her Face)", "MAKE HER SAY"),  # sous-titre côté fiche
        ("Day ‘N’ Nite", "DAY 'N' NITE (NIGHTMARE)"),  # sous-titre côté certif
        ("Suzy", "SUZY (LIVE 2006)"),  # version sans fiche : l'original la garde
        ("Bitch Please 2", "BITCH PLEASE II (FEAT. DR. DRE, SNOOP DOGG)"),  # partie en romain
        ("Pound Cake / Paris Morton Music 2", "POUND CAKE/PARIS MORTON MUSIC 2"),  # les deux
    ],
)
def test_admis(fiche, certif):
    assert certif_du_morceau(fiche, certif)


@pytest.mark.parametrize(
    ("fiche", "certif"),
    [
        ("Life", "TUBA LIFE"),
        ("92i", "92I VEYRON"),
        ("La Mort", "LA MORT LEUR VA SI BIEN"),
        ("La zone", "J'FAIS PLAISIR À LA ZONE"),
        ("Oublie", "JE N'OUBLIE PAS"),
        ("Caroline", "COMME CAROLINE"),
        ("Scellé", "SCELLÉ PART.2"),
        ("Bande organisée", "BANDE ORGANISÉE 2"),
        ("Bitch Please 2", "BITCH PLEASE III"),  # autre partie, même en romain
        ("Serrure #667", "SERRURE #5"),  # autre numéro
        ("Remote Control pt 2", "REMOTE CONTROL"),
        ("Drill FR 4", "DRILL FR"),
        ("Bad Boys de Marseille (Part. 2)", "BAD BOYS DE MARSEILLE"),
        ("Stronger (Snippet)", "STRONGER"),
        ("Jesus Walks (Orchestral)", "JESUS WALKS"),
        ("Desiigner - A COLORS SHOW", "DESIIGNER"),
        ("Up", "PICK UP THE PHONE"),
        # Deux morceaux joints : la certif d'un seul (2026-12-24)
        ("The Way You Move/Hey Ya! - Long Versions", "THE WAY YOU MOVE (FT. SLEEPY BROWN)"),
    ],
)
def test_refuse(fiche, certif):
    assert not certif_du_morceau(fiche, certif)


class _Matcher:
    def __init__(self, certifs):
        self.certifs = certifs

    def get_track_certifications(self, artist, title, extra_artists=None, **_):
        return list(self.certifs)


def _certif(titre, categorie="single", artiste="BOOBA"):
    return {
        "certification": "Diamant",
        "title": titre,
        "artist_name": artiste,
        "category": categorie,
        "certification_date": "2022-07-21",
        "release_date": "2017-01-01",
        "publisher": "X",
        "detail_url": "",
        "country": "FR",
        "body": "SNEP",
        "flag": "",
    }


def test_une_certif_d_album_ne_va_pas_sur_le_morceau_eponyme():
    """Booba « Trône » prenait le Diamant de l'ALBUM *Trône*."""
    booba = Artist(name="Booba")
    trone = Track(title="Trône", artist=booba)
    apply_certifications(booba, [trone], _Matcher([_certif("TRÔNE", "album")]))
    assert trone.certs.entries == []


def test_la_fiche_au_titre_exact_garde_seule_la_certif():
    """« Mr. Rager (Prime Day Show x Kid Cudi) » : descripteur inconnu, mais la
    fiche « Mr. Rager » existe — elle seule reçoit « MR RAGER »."""
    cudi = Artist(name="Kid Cudi")
    original = Track(title="Mr. Rager", artist=cudi)
    live = Track(title="Mr. Rager (Prime Day Show x Kid Cudi)", artist=cudi)
    apply_certifications(
        cudi, [original, live], _Matcher([_certif("MR RAGER", artiste="KID CUDI")])
    )
    assert len(original.certs.entries) == 1 and live.certs.entries == []


def test_certif_d_une_version_portee_par_l_original():
    """CORRECTIFS 1.16 : la fiche morceau le dit (« ↩ certif de … »)."""
    from src.utils.cert_titres import certif_d_une_version

    assert certif_d_une_version("Dolce Camara", "DOLCE CAMARA (SNIGHT B REMIX)")
    assert not certif_d_une_version("Dolce Camara", "DOLCE CAMARA")
    assert not certif_d_une_version(
        "Dolce Camara (Snight B Remix)", "DOLCE CAMARA (SNIGHT B REMIX)"
    )


def test_une_place_dans_le_projet_n_est_pas_un_sous_titre():
    """« ALL OF THE LIGHTS (INTERLUDE) » est l'Interlude, un autre morceau ;
    « Matrix (Intro) » côté fiche reste le morceau Matrix (2026-10-10)."""
    from src.utils.cert_titres import certif_du_morceau

    assert not certif_du_morceau("All of the Lights", "ALL OF THE LIGHTS (INTERLUDE)")
    assert certif_du_morceau("Make Her Say (I Poke Her Face)", "MAKE HER SAY")


@pytest.mark.parametrize(
    "fiche, certif",
    [
        ("Father Stretch My Hands Pt. 1 & Pt. 2", "FATHER STRETCH MY HANDS PT 1"),
        ("Father Stretch My Hands Pt. 1 & Pt. 2", "FATHER STRETCH MY HANDS PT. 1"),
    ],
)
def test_deux_numeros_de_partie_deux_morceaux(fiche, certif):
    """Garde du juge (chantier D, 2026-10-12) : l'enchaînement des deux parties
    ne prend pas la certif de la partie 1 — mesuré sur 1 600 paires réelles,
    3 rattachements retirés, tous faux."""
    assert not certif_du_morceau(fiche, certif)
    assert certif_du_morceau("Father Stretch My Hands, Pt. 1", certif)


def test_un_titre_generique_n_est_pas_un_titre_coupe():
    """2026-10-14, mesuré contre le catalogue Deezer : la certif « INTERLUDE »
    de SCH allait sur ses cinq « Interlude - … » (9 lettres : la règle du
    titre coupé l'admettait). Un titre générique ne désigne que lui-même."""
    assert not certif_du_morceau("Interlude - 420 mètres", "INTERLUDE")
    assert not certif_du_morceau("Interlude - Beretta 92FS", "INTERLUDE")
    assert certif_du_morceau("Interlude", "INTERLUDE")
    # Le titre coupé reste admis hors titre générique.
    assert certif_du_morceau("Qui sème le vent récolte le tempo", "QUI SEME LE VENT")


@pytest.mark.parametrize(
    ("fiche", "certif", "credit", "d_un_autre"),
    [
        (
            "goosebumps (Mike Dean Remix / Tour Version)",
            "GOOSEBUMPS (REMIX)",
            "TRAVIS SCOTT & HVME",
            True,
        ),
        ("S&M (J. Cole Remix)", "S&M REMIX", "RIHANNA", True),
        ("S&M (J. Cole Remix)", "S&M REMIX", "RIHANNA FT J. COLE", False),
        ("Goosebumps (Remix)", "GOOSEBUMPS (REMIX)", "TRAVIS SCOTT & HVME", False),
        ("Stronger (Snight B Remix)", "STRONGER (SNIGHT B REMIX)", "KANYE WEST", False),
    ],
)
def test_un_remix_nu_ne_va_qu_au_remixeur_credite(fiche, certif, credit, d_un_autre):
    assert remix_d_un_autre(fiche, certif, credit) is d_un_autre


def test_la_certif_du_remix_d_un_autre_n_est_pas_posee():
    """Kendrick Lamar #40686 portait le Diamant du remix de HVME (2026-12-24)."""

    class Magasin:
        def get_track_certifications(self, artist, title, extra_artists=None, juge=None):
            return [
                {
                    "title": "GOOSEBUMPS (REMIX)",
                    "artist_name": "TRAVIS SCOTT & HVME",
                    "certification": "Diamant",
                    "category": "single",
                    "certification_date": "2021-08-05",
                    "release_date": "2020-06-12",
                    "body": "SNEP",
                    "country": "FR",
                }
            ]

    artiste = Artist(name="Travis Scott")
    nomme = Track(title="goosebumps (Mike Dean Remix)", artist=artiste)
    nu = Track(title="Goosebumps (Remix)", artist=artiste)
    apply_certifications(artiste, [nomme], Magasin())
    apply_certifications(artiste, [nu], Magasin())
    assert not nomme.certs.entries
    assert [e["certification"] for e in nu.certs.entries] == ["Diamant"]


def test_la_fiche_d_une_formation_ne_se_recalcule_pas_chez_un_membre():
    """Outkast « Hey Ya! » : un run de Big Boi cherchait ses certifs au nom de
    Big Boi, n'en trouvait aucune et vidait la fiche (2026-12-24)."""

    class Magasin:
        def get_track_certifications(self, artist, title, extra_artists=None, juge=None):
            return []

    certifs = [{"title": "HEY YA!", "artist_name": "OUTKAST", "certification": "Diamond"}]
    du_groupe = Track(title="Hey Ya!", artist=Artist(name="Outkast"))
    du_groupe.via_group, du_groupe.certs.entries = "Outkast", list(certifs)
    du_membre = Track(title="Shutterbugg", artist=Artist(name="Big Boi"))
    apply_certifications(du_membre.artist, [du_groupe, du_membre], Magasin())
    assert du_groupe.certs.entries == certifs
    assert not du_groupe.certs.needs_write
    assert du_membre.certs.needs_write
