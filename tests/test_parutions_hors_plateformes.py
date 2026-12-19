"""Parutions hors plateformes d'un artiste sans page Genius (MusicBrainz, Discogs).

La cassette `parutions_hors_plateformes.json` porte les réponses RÉELLES,
allégées, de MusicBrainz (`/ws/2/release?artist=…`) et de Discogs
(`/releases/{id}` des parutions « Main ») pour Redbong et Karlit & Kabok,
enregistrées le 2026-12-19.
"""

import json
from pathlib import Path
from types import SimpleNamespace as N

from src.services import parutions_hors_plateformes as h

CASSETTE = json.loads(
    (
        Path(__file__).parent / "fixtures" / "cassettes" / "parutions_hors_plateformes.json"
    ).read_text(encoding="utf-8")
)


DEEZER = json.loads(
    (Path(__file__).parent / "fixtures" / "cassettes" / "brut_deezer_redbong.json").read_text(
        encoding="utf-8"
    )
)


def _base_deezer_de_redbong():
    """Les 43 fiches que la voie Deezer crée (cassette réelle de son catalogue)."""
    return [
        N(title=p["title"], album=a["title"], track_number=p["track_position"], isrc=p["isrc"])
        for aid, a in DEEZER["albums"].items()
        for p in DEEZER["pistes"][aid]
    ]


def _mb(cle):
    return [h.depuis_musicbrainz(r) for r in CASSETTE["musicbrainz"][cle]]


def _dg(cle):
    return [h.depuis_discogs(r) for r in CASSETTE["discogs"][cle]]


def _parution(titre="Disque", pistes=("A",), **k):
    return h.ParutionExterne(
        source=k.pop("source", h.MUSICBRAINZ),
        id=k.pop("id", "1"),
        titre=titre,
        pistes=tuple(h.PisteExterne(titre=t, numero=i + 1) for i, t in enumerate(pistes)),
        **k,
    )


def _fiche(titre, album=None, numero=None, isrc=None):
    return N(title=titre, album=album, track_number=numero, isrc=isrc)


class TestLecture:
    def test_musicbrainz_karkool_krew(self):
        """Le disque de Karlit & Kabok d'avant les plateformes : sans date ni ISRC."""
        karkool = next(p for p in _mb("karlit") if p.titre == "Karkool Krew")
        assert (karkool.source, karkool.type, karkool.date, karkool.statut) == (
            "musicbrainz",
            "album",
            None,
            "Official",
        )
        assert len(karkool.pistes) == 13
        assert karkool.pistes[1].titre and karkool.pistes[1].numero == 2

    def test_musicbrainz_date_isrc_et_code_barres(self):
        musik = next(p for p in _mb("karlit") if p.titre.startswith("Musik"))
        assert musik.date == "2008-04-14" and musik.upc == "3700426904186"
        assert all(p.isrc for p in musik.pistes)
        assert all(p.duree for p in musik.pistes)

    def test_discogs_coup_de_grisou(self):
        grisou = next(p for p in _dg("redbong") if p.titre == "Coup De Grisou")
        assert (grisou.source, grisou.type, grisou.date) == ("discogs", "album", "2004")
        assert [p.numero for p in grisou.pistes] == list(range(1, 14))
        assert grisou.pistes[-1].titre == "Défoncé(s)" and grisou.pistes[-1].duree == 159

    def test_secondes_et_suffixe_d_homonyme(self):
        assert h._secondes("3:34") == 214 and h._secondes("1:02:03") == 3723
        assert h._secondes("") is None and h._secondes("3'34") is None
        assert h._nom_discogs("Redbong (2)") == "Redbong"


class TestEcart:
    def test_les_disques_de_l_artiste_passent(self):
        assert all(h.motif_d_ecart(p) is None for p in _mb("redbong") + _dg("redbong"))

    def test_mix_compilation_live_et_emission_sont_ecartes(self):
        assert "Compilation" in h.motif_d_ecart(_parution(qualificatifs=("Compilation",)))
        assert "DJ-mix" in h.motif_d_ecart(_parution(qualificatifs=("DJ-mix",)))
        assert "Mixed" in h.motif_d_ecart(_parution(source="discogs", qualificatifs=("Mixed",)))
        assert "Live" in h.motif_d_ecart(_parution(qualificatifs=("Live",)))
        assert h.motif_d_ecart(_parution("Live at Alexandra Palace")) == "live (titre)"
        assert h.motif_d_ecart(_parution(type="broadcast")) == "type broadcast"
        assert h.motif_d_ecart(_parution(statut="Bootleg")) == "statut Bootleg"
        assert h.motif_d_ecart(_parution(pistes=())) == "aucune piste"

    def test_une_mixtape_ou_un_disque_de_remixes_passe(self):
        assert h.motif_d_ecart(_parution(qualificatifs=("Mixtape/Street",))) is None
        assert h.motif_d_ecart(_parution(qualificatifs=("Remix",))) is None


class TestMemeEdition:
    def test_sous_titres_et_graphie(self):
        assert h.meme_edition(
            "La France qui se leve tard ....", "La France Qui Se Lève Tard (Et Qui T'Emmerde...)"
        )
        assert h.meme_edition("Divisés (Pour mieux régner)", "Divisés [Pour Mieux Régner]")

    def test_un_nom_qui_en_contient_un_autre_n_est_pas_le_meme_disque(self):
        assert not h.meme_edition("Coup de grisou", "Coup De Grisou Remix")
        assert not h.meme_edition(None, "Coup de grisou")


class TestPlan:
    def test_redbong_les_deux_disques_absents_des_plateformes(self):
        """Mesuré sur les réponses réelles : la base Deezer a les 3 albums des
        plateformes ; *Coup De Grisou* (MusicBrainz, + la 13ᵉ piste du CD Discogs)
        et *Coup De Grisou Remix* (Discogs seul) sont à créer, rien d'autre."""
        base = _base_deezer_de_redbong()
        assert len(base) == 43
        plan = h.planifier(_mb("redbong") + _dg("redbong"), base, "Redbong")
        disques = {p.titre for p, _ in plan.a_creer}
        assert {"Coup de grisou", "Coup De Grisou", "Coup De Grisou Remix"} >= disques
        grisou = [x for p, x in plan.a_creer if p.titre.lower() == "coup de grisou"]
        assert len(grisou) == 13
        # Le même morceau sous les deux graphies (MusicBrainz, Discogs) : une fiche.
        assert sum(1 for x in grisou if "daniel" in x.titre.lower()) == 2  # intro et outro
        assert [
            x.titre
            for p, x in plan.a_creer
            if p.source == "discogs" and p.titre == "Coup De Grisou"
        ] == ["Défoncé(s)"]
        assert sum(1 for p, _ in plan.a_creer if p.titre == "Coup De Grisou Remix") == 13

    def test_musicbrainz_avant_discogs(self):
        plan = h.planifier(_dg("redbong") + _mb("redbong"), [], "Redbong")
        premier = plan.a_creer[0][0]
        assert premier.source == "musicbrainz"

    def test_meme_titre_ou_meme_isrc_ou_meme_place_est_deja_en_base(self):
        p = h.ParutionExterne(
            source="discogs",
            id="9",
            titre="Musik D'Ascenseur Pour Kages D'Eskalier",
            pistes=(
                h.PisteExterne("Korky", numero=10),
                h.PisteExterne("Autre graphie", numero=12),
                h.PisteExterne("Nouveau", numero=13, isrc="FR1"),
                h.PisteExterne("Encore", numero=14, isrc="FR2"),
            ),
        )
        base = [
            _fiche("Korky", "Musik d'ascenseur pour kages d'escalier", 10),
            _fiche("Un mek", "Musik d'ascenseur pour kages d'escalier", 12),
            _fiche("Ailleurs", "Autre disque", 3, isrc="FR2"),
        ]
        plan = h.planifier([p], base, "Karlit & Kabok")
        assert [x.titre for _, x in plan.a_creer] == ["Nouveau"]
        assert plan.deja_en_base == 3

    def test_un_titre_generique_n_est_connu_que_sur_son_disque(self):
        p = _parution("Karkool Krew", pistes=("Intro", "Interlude"))
        base = [_fiche("Intro", "Musik d'ascenseur pour kages d'escalier", 1)]
        plan = h.planifier([p], base, "Karlit & Kabok")
        assert [x.titre for _, x in plan.a_creer] == ["Intro", "Interlude"]

    def test_une_piste_supprimee_ne_revient_pas(self):
        p = _parution("Karkool Krew", pistes=("Kisoymort", "Gang Bang"))
        plan = h.planifier([p], [], "Karlit & Kabok", titres_supprimes={"kisoymort"})
        assert [x.titre for _, x in plan.a_creer] == ["Gang Bang"] and plan.supprimees == 1

    def test_une_parution_ecartee_est_dite(self):
        plan = h.planifier([_parution("Fabric 68", qualificatifs=("DJ-mix",))], [], "Bonobo")
        assert plan.a_creer == [] and plan.parutions_ecartees == [
            "Fabric 68 (musicbrainz) : DJ-mix"
        ]

    def test_le_titre_au_format_compilation(self):
        assert h.titre_sans_l_artiste("Redbong - Fatcap", "Redbong") == "Fatcap"
        assert h.titre_sans_l_artiste("Tefa - Fatcap", "Redbong") == "Tefa - Fatcap"


class TestFiche:
    ARTISTE = N(name="Redbong", id=1)

    def test_observations_a_la_precision_de_la_source(self):
        p = h.ParutionExterne(
            source="discogs",
            id="7",
            titre="Coup De Grisou",
            date="2004",
            type="album",
            pistes=(h.PisteExterne("Lost My Way", duree=799, numero=12, place_brute="12"),),
        )
        t = h.fiche(self.ARTISTE, p, p.pistes[0])
        assert (t.title, t.album, t.track_number, t.duration) == (
            "Lost My Way",
            "Coup De Grisou",
            12,
            799,
        )
        assert {(o.field, o.value, o.source) for o in t.observations} == {
            ("duration", 799, "discogs"),
            ("release_date", "2004", "discogs"),
        }
        obs = t.release_observations[0]
        assert (obs.source, obs.external_release_id, obs.position_brute, obs.scope) == (
            "discogs",
            "7",
            "12",
            "own",
        )

    def test_la_piste_d_un_autre_sur_son_disque_le_met_en_principal(self):
        p = _parution(pistes=())
        piste = h.PisteExterne("Skit", artistes=("Piloophaz",))
        t = h.fiche(self.ARTISTE, p, piste)
        assert t.primary_artist_name == "Piloophaz" and not t.credits

    def test_les_autres_artistes_de_sa_piste_sont_ses_invites(self):
        piste = h.PisteExterne("Rumeurs", artistes=("Redbong", "Alif Sound System"), isrc="FR3")
        t = h.fiche(self.ARTISTE, _parution(pistes=()), piste)
        assert t.primary_artist_name is None
        assert [(c.name, c.role.name) for c in t.credits] == [("Alif Sound System", "FEATURED")]
        assert ("isrc", "FR3", "musicbrainz") in {
            (o.field, o.value, o.source) for o in t.observations
        }
