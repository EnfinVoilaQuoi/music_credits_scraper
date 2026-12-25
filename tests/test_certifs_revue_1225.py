"""Certifs : les défauts de la revue du 2026-12-25 (Q1 à Q5, Q7, Q8)."""

import asyncio
import contextlib

import pandas as pd
import pytest

from src.models import Artist, Track
from src.scrapers import bpi_scraper, riaa_scraper_v2
from src.utils import certifs_projets as cp
from src.utils import update_bpi
from src.utils.cert_matcher import CertMatcher, _norm_cat
from src.utils.cert_normalize import normalize_text
from src.utils.cert_titres import certif_du_morceau, equivalents_ou_numerotes
from src.utils.certification_enricher import apply_certifications


def _matcher(*lignes):
    """Un vrai `CertMatcher` : `(crédit, titre, cat, sortie déclarée)`, aucun CSV lu."""
    m = CertMatcher.__new__(CertMatcher)
    m._norm, m._cache_artiste = normalize_text, {}
    m.df = pd.DataFrame(
        {
            "artist_clean": m._norm_credit(credit),
            "title_clean": normalize_text(titre),
            "title_len": len(normalize_text(titre)),
            "cat": cat,
            "level": "Platinum",
            "date": "2021-01-01",
            "country": "UK",
            "body": "BPI",
            "flag": "",
            "artist_name": credit,
            "title": titre,
            "release_date": sortie,
            "publisher": "",
            "detail_url": "",
        }
        for credit, titre, cat, sortie in lignes
    )
    return m


def _pose(artiste, matcher, **fiche):
    a = Artist(name=artiste)
    t = Track(artist=a, **fiche)
    apply_certifications(a, [t], matcher)
    return [e["title"] for e in t.certs.entries]


class TestCreditABarres:
    """Q1 : « RIHANNA/KANYE WEST/MCCARTNEY » se normalisait en un seul mot."""

    LIGNE = ("RIHANNA/KANYE WEST/MCCARTNEY", "FOURFIVESECONDS", "single", "2015-01-24")

    def test_la_fiche_recoit_la_certif(self):
        fiche = {"title": "FourFiveSeconds", "is_featuring": True, "primary_artist_name": "Rihanna"}
        assert _pose("Kanye West", _matcher(self.LIGNE), **fiche) == ["FOURFIVESECONDS"]

    def test_l_audit_la_voit(self):
        m = _matcher(self.LIGNE)
        assert len(m.get_artist_certifications("Kanye West")) == 1
        assert m.get_artist_certifications("West McCartney") == []

    def test_un_nom_a_barre_se_retrouve(self):
        assert len(_matcher(("AC/DC", "TNT", "single", "")).get_artist_certifications("AC/DC")) == 1


class TestAlbumAuTitreVoisin:
    """Q2 : l'Or de *High & Fines Herbes* (2020) allait au *Volume 2* de 2023."""

    LIGNE = ("CABALLERO & JEANJASS", "HIGH & FINES HERBES", "album", "2020-04-10")

    def _porteurs(
        self, titre, edition, sortie="2023-07-05", siennes=(7, 8, 9), du_vrai=6, declaree=None
    ):
        editions = [
            cp.EditionDuProjet(1, 10, "High & Fines Herbes", None, "own", None, "2020-04-10"),
            cp.EditionDuProjet(2, 20, edition, None, "own", None, sortie),
        ]
        d = cp.DonneesArtiste(
            nom="Caballero",
            editions=editions,
            titres={10: "High & Fines Herbes", 20: titre},
            natures={10: "album", 20: "album"},
            pistes={10: set(range(1, du_vrai + 1)), 20: set(siennes)},
        )
        ligne = (*self.LIGNE[:3], declaree or self.LIGNE[3])
        out = cp.rapprocher(_matcher(ligne), d)
        return {p for p, certs in out.propres.items() if certs}

    VOLUME_2 = ("High & Fines Herbes Volume 2", "High & Fines Herbes - Édition 420")

    def test_le_disque_d_une_autre_annee_la_perd(self):
        assert self._porteurs(*self.VOLUME_2) == {10}

    def test_le_meme_titre_d_une_autre_annee_aussi(self):
        """Future, *FUTURE* 2013 et *FUTURE* 2017."""
        assert self._porteurs("High & Fines Herbes", "High & Fines Herbes") == {10}

    def test_une_reedition_la_garde(self):
        """*Busta Flex* 20ᵉ anniversaire : aucune piste commune en base."""
        titre = "High & Fines Herbes (Édition 20ème Anniversaire)"
        assert self._porteurs(titre, titre) == {10, 20}

    def test_une_fiche_commune_ou_une_sortie_inconnue_ne_prouvent_rien(self):
        assert self._porteurs(*self.VOLUME_2, siennes=(1, 8, 9)) == {10, 20}
        assert self._porteurs(*self.VOLUME_2, sortie=None) == {10, 20}

    def test_un_doublon_de_projet_n_est_pas_un_autre_disque(self):
        """*808s & Heartbreak* en deux projets, le plus ancien à une fiche."""
        assert self._porteurs("High & Fines Herbes", "High & Fines Herbes", du_vrai=1) == {10, 20}

    def test_au_meme_titre_la_plus_proche_de_la_date_l_emporte(self):
        """La BPI date *FUTURE* de janvier 2018 : ni 2013 ni 2017, mais l'album de 2017."""
        nom = "High & Fines Herbes"
        assert self._porteurs(nom, nom, sortie="2017-04-10", declaree="2021-03-05") == {10}
        # Moins de deux ans d'écart entre les deux : rien ne tranche.
        assert self._porteurs(nom, nom, sortie="2019-04-10", declaree="2021-03-05") == {10, 20}
        # Un titre voisin n'a pas ce droit : la sortie déclarée doit désigner l'autre.
        assert self._porteurs(*self.VOLUME_2, declaree="2016-01-01") == {10, 20}


class TestPlaceEnLettreGrecque:
    """Q5 : *Ipséité* de Damso, « Γ. » chez Genius, « C. » à la SNEP."""

    @pytest.mark.parametrize(
        ("fiche", "certif", "attendu"),
        [
            ("Γ. Mosaïque solitaire", "C. MOSAÏQUE SOLITAIRE", True),
            ("Α. Nwaar Is The New Black", "A. NWAAR IS THE NEW BLACK", True),
            ("Θ. Macarena", "MACARENA", True),
            ("Θ. Macarena", "A. NWAAR IS THE NEW BLACK", False),
            # Sans lettre grecque, la lettre fait partie du titre.
            ("Mosaïque solitaire", "C. MOSAÏQUE SOLITAIRE", False),
        ],
    )
    def test_le_juge(self, fiche, certif, attendu):
        assert certif_du_morceau(fiche, certif) is attendu
        assert equivalents_ou_numerotes(fiche, certif) is attendu

    def test_la_recherche_la_ramene(self):
        m = _matcher(("DAMSO", "C. MOSAÏQUE SOLITAIRE", "single", "2017-04-28"))
        assert _pose("Damso", m, title="Γ. Mosaïque solitaire") == ["C. MOSAÏQUE SOLITAIRE"]


class TestCertifFausse:
    """Q7 : la certif d'un autre enregistrement au même titre."""

    def test_le_remix_d_un_inconnu_ne_va_pas_a_l_original(self):
        m = _matcher(
            ("TRAVIS SCOTT & HVME", "GOOSEBUMPS", "single", "2020-10-02"),
            ("TRAVIS SCOTT", "GOOSEBUMPS", "single", "2016-09-02"),
        )
        a = Artist(name="Travis Scott")
        t = Track(title="goosebumps", artist=a, release_date="2016-09-02")
        apply_certifications(a, [t], m)
        assert [e["artist_name"] for e in t.certs.entries] == ["TRAVIS SCOTT"]

    @pytest.mark.parametrize("sortie", ["2016-09-02", ""])
    def test_un_inconnu_a_la_meme_sortie_reste(self, sortie):
        """32 crédits justes nomment quelqu'un que la fiche ne connaît pas."""
        m = _matcher(("TRAVIS SCOTT & HVME", "GOOSEBUMPS", "single", sortie))
        fiche = {"title": "goosebumps", "release_date": "2016-09-02"}
        assert _pose("Travis Scott", m, **fiche) == ["GOOSEBUMPS"]

    def test_un_segment_de_dj_mix_n_est_pas_le_morceau_certifie(self):
        m = _matcher(("MIGUEL FT KENDRICK LAMAR", "HOW MANY DRINKS", "single", "2012-01-01"))
        fiche = {"is_featuring": True, "primary_artist_name": "Miguel"}
        titre = "How Many Drinks?"
        assert _pose("Kendrick Lamar", m, title=titre, **fiche) == ["HOW MANY DRINKS"]
        assert _pose("Kendrick Lamar", m, title=f"{titre} [Mixed] [parismatiq]", **fiche) == []


def test_un_ep_de_la_riaa_est_un_album():
    assert _norm_cat("SHORTFORMALBUM") == "album"


class TestLectureCoupee:
    """Q3, Q4 : une page illisible passait pour la fin, et le repère avançait."""

    def test_bpi_une_page_illisible_se_dit(self):
        assert update_bpi.Collecte([{}], False).manque == ""
        assert "plafond" in update_bpi.Collecte([{}], True).manque
        assert "pas pu être lue" in update_bpi.Collecte([{}], False, True).manque

    def test_bpi_la_periode_reste_a_relire(self, monkeypatch, capsys):
        clos = {}

        class _Depot:
            def clore_lecture(self, source, motif="", **_k):
                clos.update(source=source, motif=motif)
                return not motif

        monkeypatch.setattr(update_bpi, "_depot", _Depot)
        monkeypatch.setattr(update_bpi, "_horodater", lambda lignes: lignes)
        monkeypatch.setattr(update_bpi, "_merge_certif_csv", lambda *_a, **_k: (1, 1))
        monkeypatch.setattr(
            update_bpi, "_collecte", lambda _t: update_bpi.Collecte([{}], False, True)
        )
        assert update_bpi.fetch_periode("2026-10-20", "2026-12-25") is False
        assert "pas pu être lue" in clos["motif"]

    def test_bpi_des_lignes_toutes_hors_fenetre_ne_sont_pas_la_periode(self):
        class _Obs:
            def fail(self, *_a):
                pass

        ligne = [{"certification_date": "2019-01-01"}]
        assert not bpi_scraper.verifier_fenetre(ligne, "2026-10-20", "2026-12-25", _Obs())
        assert bpi_scraper.verifier_fenetre(ligne, "2018-10-20", "2019-12-25", _Obs())

    @pytest.mark.parametrize("bouton_reste", [True, False])
    def test_riaa_un_bouton_sans_reponse_n_est_pas_la_fin(self, bouton_reste):
        class _Bouton:
            async def is_visible(self):
                return bouton_reste

            async def scroll_into_view_if_needed(self):
                pass

            async def click(self):
                pass

        class _Page:
            async def query_selector(self, _s):
                return _Bouton()

            async def query_selector_all(self, _s):
                return [0] * 30

            async def wait_for_timeout(self, _ms):
                pass

        class _Tentatives:
            def aller_retour(self, _quoi):
                return contextlib.nullcontext()

        s = riaa_scraper_v2.RIAAScraperV2(headless=True)
        asyncio.run(s._click_load_more(_Page(), _Tentatives()))
        assert s.tronque is bouton_reste


class TestCertifDeLInviteDUnRemix:
    """Q6, décision utilisateur 2026-12-25 : la certif au titre nu qui nomme l'invité va
    au remix, quand il n'est que là (15 certifs sur 6 fiches, « E.T. », « Slide »…)."""

    NOMMEE = ("TAYLOR SWIFT FT KENDRICK LAMAR", "BAD BLOOD", "single", "2014-10-27")
    SEULE = ("TAYLOR SWIFT", "BAD BLOOD", "single", "2014-10-27")

    def _poser(self, *autres, titre="Bad Blood (Remix)", album=None, feat=True):
        kendrick = Artist(name="Kendrick Lamar")
        fiches = [
            Track(
                title=t,
                artist=kendrick,
                album=al,
                is_featuring=f,
                primary_artist_name=principal,
                release_date="2015-05-17",
            )
            for t, principal, al, f in [(titre, "Taylor Swift", album, feat), *autres]
        ]
        apply_certifications(kendrick, fiches, _matcher(self.NOMMEE, self.SEULE))
        return [e["artist_name"] for e in fiches[0].certs.entries]

    def test_elle_va_au_remix(self):
        assert self._poser() == ["TAYLOR SWIFT FT KENDRICK LAMAR"]
        # Un dérivé du remix, une reprise, un extrait n'y prétendent pas.
        assert self._poser(
            ("Bad Blood (Remix) (Taylor’s Version)", "Taylor Swift", None, True),
            ("Bad Blood", "KIDZ BOP Kids", None, True),
            ("Bad Blood [Remix] [Mixed]", "Taylor Swift", None, True),
        ) == ["TAYLOR SWIFT FT KENDRICK LAMAR"]

    def test_la_reprise_d_un_autre_n_en_recoit_pas_l_echo(self):
        kendrick = Artist(name="Kendrick Lamar")
        remix, reprise = (
            Track(title=t, artist=kendrick, is_featuring=True, primary_artist_name=p)
            for t, p in (("Bad Blood (Remix)", "Taylor Swift"), ("Bad Blood", "KIDZ BOP Kids"))
        )
        apply_certifications(kendrick, [remix, reprise], _matcher(self.NOMMEE))
        assert remix.certs.entries and not reprise.certs.entries

    def test_pas_s_il_est_aussi_sur_l_original(self):
        assert self._poser(("Bad Blood", "Taylor Swift", None, True)) == []

    @pytest.mark.parametrize("titre", ["Bad Blood [Remix] [Mixed]", "Bad Blood (Live)"])
    def test_ni_un_extrait_ni_une_autre_version(self, titre):
        assert self._poser(titre=titre) == []


class TestCertifDuRemixAuMemeCredit:
    """« GOOSEBUMPS » (BPI) de TRAVIS SCOTT & HVME : le SNEP certifie le remix sous son
    titre, au même crédit (simulé sur la base le 2026-12-25 : 3 certifs, 1 fiche)."""

    def _poser(self, *certifs, titre="Goosebumps (Remix)"):
        travis = Artist(name="Travis Scott")
        remix, original = (
            Track(title=t, artist=travis, release_date=d)
            for t, d in ((titre, "2021-01-15"), ("goosebumps", "2016-09-02"))
        )
        lignes = [(c, t, "single", "2020-07-03") for c, t in certifs]
        apply_certifications(travis, [remix, original], _matcher(*lignes))
        return [
            {(e["artist_name"], e["title"]) for e in t.certs.reelles} for t in (remix, original)
        ]

    NUE = ("TRAVIS SCOTT & HVME", "GOOSEBUMPS")

    def test_elle_va_au_remix(self):
        remix, original = self._poser(self.NUE, ("TRAVIS SCOTT & HVME", "GOOSEBUMPS (REMIX)"))
        assert self.NUE in remix and self.NUE not in original

    def test_sans_certif_du_remix_au_meme_credit_rien(self):
        """« Congratulations » de POST MALONE & QUAVO n'est pas au remix avec Future."""
        assert self.NUE not in self._poser(self.NUE)[0]
        autre = ("TRAVIS SCOTT & UN AUTRE", "GOOSEBUMPS (REMIX)")
        assert self.NUE not in self._poser(self.NUE, autre)[0]

    def test_un_seul_interprete_ne_distingue_rien(self):
        seul = ("TRAVIS SCOTT", "GOOSEBUMPS")
        assert seul not in self._poser(seul, ("TRAVIS SCOTT", "GOOSEBUMPS (REMIX)"))[0]
