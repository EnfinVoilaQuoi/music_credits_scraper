"""Écarts de discographie Deezer : classification (pure) et création (base tmp).

Les cas sont ceux mesurés le 2026-09-21 : AD$ (Chopped & $crewed) est un disque
d'Ocho où Freeze contribue ; Au tour de ma bulle (Live 2006) est un disque de
versions ; Lucio Bukowski a de vrais trous et deux EP jumeaux « … » / « ... ».
"""

import asyncio
import dataclasses
import json
from pathlib import Path

import pytest

from src.models import Artist, Track, TrackSpotifyId
from src.models.track import CreditRole
from src.services import ecarts_deezer as ed

NOUS = 1236609


def _piste(id_, title, short=None, version="", artist_id=NOUS, isrc=None, contributors=()):
    return ed.PisteDeezer(
        id=id_,
        title=title,
        title_short=short or title,
        title_version=version,
        isrc=isrc,
        duration=200,
        position=1,
        artist_id=artist_id,
        artist_name="Nous" if artist_id == NOUS else "Autre",
        contributors=list(contributors),
    )


def _album(id_, title, pistes, artist_id=NOUS, record_type="album", label="Label X"):
    return ed.AlbumDeezer(
        id=id_,
        title=title,
        record_type=record_type,
        artist_id=artist_id,
        artist_name="Nous" if artist_id == NOUS else "Ocho",
        release_date="2024-02-08",
        label=label,
        pistes=pistes,
    )


def _track(title, album=None, isrc=None):
    t = Track(title=title)
    t.album, t.isrc = album, isrc
    return t


class TestClasser:
    def test_socle_a_la_graphie_de_la_partie_pres(self):
        """2026-10-31 : « Scellé pt. 2 (Chopped & $crewed) » d'Ocho est une
        version de « Scellé Part. 2 » (#2823 de Freeze) ; le socle n'était pas
        trouvé (`scelle pt2` / `scelle part2`)."""
        base = [_track("Scellé Part. 2", "LMF"), _track("Scellé", "Ashe Tape, Vol. 2")]
        p = _piste(
            10,
            "Scellé pt. 2 (Chopped & $crewed)",
            short="Scellé pt. 2",
            version="(Chopped & $crewed)",
            contributors=[(9, "Ocho"), (NOUS, "Nous")],
        )
        albums = [_album(1, "LM$ (Chopped & $crewed)", [p], artist_id=9)]
        (e,) = ed.classer(albums, base, [], NOUS)[0]
        assert e.nature == "apparition" and e.socle is base[0]

    def test_le_socle_n_est_pas_la_fiche_ou_l_artiste_n_est_que_producteur(self):
        """2026-11-22 : la démo de « The Return of Chip Douglas » de Kid Cudi
        visait « The Return Of Chip Douglas » de Nuevo (USA), qu'il produit
        (#3960), et non le sien (#3638) — quel que soit l'ordre de la base."""
        nuevo = _track("The Return Of Chip Douglas", "God’s Experiment")
        nuevo.secondary_role = "Producer"
        cudi = _track("The Return of Chip Douglas", "Speedin’ Bullet 2 Heaven")
        p = _piste(
            10,
            "The Return of Chip Douglas (Demo)",
            short="The Return of Chip Douglas",
            version="(Demo)",
        )
        for base in ([nuevo, cudi], [cudi, nuevo]):
            albums = [_album(1, "Speedin' Bullet 2 Heaven", [p])]
            (e,) = ed.classer(albums, base, [], NOUS)[0]
            assert e.socle is cudi
        # Sans autre fiche, celle du producteur reste l'original.
        (e,) = ed.classer([_album(1, "Speedin' Bullet 2 Heaven", [p])], [nuevo], [], NOUS)[0]
        assert e.socle is nuevo

    def test_une_partie_seule_n_est_le_socle_de_personne(self):
        base = [_track("Part 2", "A")]
        p = _piste(10, "Pt. 2 (Remix)", "Pt. 2", "(Remix)", contributors=[(NOUS, "Nous")])
        (e,) = ed.classer([_album(1, "B (Remix)", [p], artist_id=9)], base, [], NOUS)[0]
        assert e.socle is None

    def test_trou_sur_disque_connu(self):
        base = [_track("Chardons", "Chardons Bleus")]
        albums = [_album(1, "Chardons Bleus", [_piste(10, "Chardons"), _piste(11, "Coal lla")])]
        ecarts, jumelles = ed.classer(albums, base, [], NOUS)
        # « Chardons » est CONNU : rattaché à la parution sans confirmation.
        assert [(e.nature, e.titre, e.coche) for e in ecarts] == [
            ("link", "Chardons", True),
            ("absent", "Coal lla", True),
        ]
        assert jumelles == []

    def test_titre_a_l_espace_pres_est_connu(self):
        """Booba « 3 G » créé par les écarts à côté de « 3G » (CORRECTIFS 1.3)."""
        base = [_track("3G", "Temps mort"), _track("AVLD", "Temps mort")]
        albums = [_album(1, "Temps mort", [_piste(10, "3 G"), _piste(11, "A V L D")])]
        ecarts, _ = ed.classer(albums, base, [], NOUS)
        assert {e.nature for e in ecarts} == {"link"}

    def test_titre_a_la_graphie_pres_est_connu(self):
        """2026-10-18 : Booba « Strass & paillettes » (*Temps mort* 2018) et
        Flynt « 1 pour la plume » proposés absents — la base les écrit « Strass
        et paillettes » et « Un pour la plume »."""
        base = [_track("Strass et paillettes", "Temps mort"), _track("Un pour la plume", "X")]
        albums = [
            _album(1, "Temps mort", [_piste(10, "Strass & paillettes")]),
            _album(2, "X", [_piste(20, "1 pour la plume")]),
        ]
        ecarts, _ = ed.classer(albums, base, [], NOUS)
        assert [(e.nature, e.existing_track.title) for e in ecarts] == [
            ("link", "Strass et paillettes"),
            ("link", "Un pour la plume"),
        ]

    def test_mention_de_bande_originale_designe_la_fiche(self):
        """2026-12-09 : « Lose Yourself (From "8 Mile" Soundtrack) » de
        *Curtain Call* proposée absente et cochée à côté de « Lose Yourself ».
        Un sous-titre LIBRE (« Solo (Reprise) ») ne désigne rien."""
        base = [_track("Lose Yourself", "8 Mile"), _track("Solo", "X")]
        albums = [
            _album(
                1,
                "Curtain Call",
                [
                    _piste(10, 'Lose Yourself (From "8 Mile" Soundtrack)'),
                    _piste(11, "Solo (Reprise)"),
                ],
            )
        ]
        ecarts, _ = ed.classer(albums, base, [], NOUS)
        par_titre = {e.titre: e for e in ecarts}
        lose = par_titre['Lose Yourself (From "8 Mile" Soundtrack)']
        assert lose.nature != "absent" and lose.existing_track.title == "Lose Yourself"
        assert par_titre["Solo (Reprise)"].existing_track is None

    def test_intro_nommee_par_son_disque(self):
        """Genius écrit « Intro (0.9) », Deezer « Intro » sur *0.9* (Booba,
        2026-10-18 : proposée absente et cochée). L'Intro d'un AUTRE disque
        n'en profite pas."""
        intro_09 = _track("Intro (0.9)", "0.9")
        base = [_track("Intro", "Autopsie Vol. 3"), intro_09]
        albums = [_album(1, "0.9", [_piste(10, "Intro")])]
        ecarts, _ = ed.classer(albums, base, [], NOUS)
        # Sans durée, un titre générique reste à confirmer — sur la BONNE fiche.
        assert [(e.nature, e.existing_track.title) for e in ecarts] == [
            ("link_candidate", "Intro (0.9)")
        ]
        intro_09.duration = 200
        ecarts, _ = ed.classer(albums, base, [], NOUS)
        assert [(e.nature, e.existing_track.title) for e in ecarts] == [("link", "Intro (0.9)")]

    def test_disque_d_un_autre_connu_par_un_feat_n_est_pas_le_notre(self):
        """Freeze Corleone invité chez Jack Many (2026-10-18) : le disque était
        « connu » par sa ligne d'invité, ses 13 autres pistes proposées
        « absentes » et cochées."""
        feat = _track("Pas la peine (feat. Nous)", "MJ")
        feat.is_featuring, feat.primary_artist_name = True, "Ocho"
        albums = [
            _album(
                7,
                "MJ",
                [
                    _piste(70, "Ziak", artist_id=999, contributors=[(999, "Ocho")]),
                    _piste(71, "MJ", artist_id=999, contributors=[(999, "Ocho"), (NOUS, "Nous")]),
                ],
                artist_id=999,
            )
        ]
        ecarts, _ = ed.classer(albums, [feat], [], NOUS)
        assert [(e.nature, e.titre, e.coche) for e in ecarts] == [("apparition", "MJ", False)]

    def test_disque_d_un_autre_relie_par_son_id_sous_un_autre_titre(self):
        """La base l'appelle « Des flingues et des roses », Deezer « MJ Des
        flingues et des roses » : relié par son ID, il restait « le nôtre »
        (cassette Freeze, 2026-10-19 : les 13 absents cochés revenaient)."""
        feat = _track("Drapeaux hissés", "Des flingues et des roses")
        feat.is_featuring, feat.primary_artist_name = True, "Ocho"
        albums = [
            _album(
                7,
                "MJ Des flingues et des roses",
                [
                    _piste(70, "Ziak", artist_id=999, contributors=[(999, "Ocho")]),
                    _piste(
                        71,
                        "Drapeaux hissés",
                        artist_id=999,
                        contributors=[(999, "Ocho"), (NOUS, "Nous")],
                    ),
                ],
                artist_id=999,
            )
        ]
        albums_base = [{"deezer_album_id": 7, "title": "Des flingues et des roses"}]
        ecarts, _ = ed.classer(albums, [feat], albums_base, NOUS)
        assert [e.nature for e in ecarts if e.nature in ("absent", "album_absent")] == []

    def test_disque_absent_de_l_artiste_principal(self):
        albums = [_album(2, "Hourvari", [_piste(20, "Wunderlich"), _piste(21, "Ceux qui")])]
        ecarts, _ = ed.classer(albums, [_track("Autre chose")], [], NOUS)
        assert {e.nature for e in ecarts} == {"album_absent"} and all(e.coche for e in ecarts)

    def test_disque_de_versions_reste_version(self):
        base = [_track("Suzy", "Brut de femme"), _track("Marine", "Dans ma bulle")]
        albums = [
            _album(
                3,
                "Au Tour De Ma Bulle Live",
                [
                    _piste(30, "Suzy (Live 2006)", "Suzy", "(Live 2006)"),
                    _piste(31, "Marine (Live 2006)", "Marine", "(Live 2006)"),
                    _piste(32, "Intro Live"),
                ],
            )
        ]
        ecarts, _ = ed.classer(albums, base, [], NOUS)
        assert [e.nature for e in ecarts] == ["version", "version", "version"]
        assert ecarts[0].socle.title == "Suzy" and not ecarts[0].coche
        assert "version de « Suzy »" in ecarts[0].motifs

    def test_version_par_parse_variant_sans_title_version(self):
        base = [_track("Evasion", "Brut de femme")]
        albums = [
            _album(4, "Brut de femme", [_piste(40, "Evasion - Radio Edit", "Evasion - Radio Edit")])
        ]
        ecarts, _ = ed.classer(albums, base, [], NOUS)
        # Décision 2026-09-24 : un radio edit est le MÊME morceau — rattaché à la
        # fiche connue (parution), pas proposé comme version.
        assert ecarts[0].nature == "link" and ecarts[0].existing_track.title == "Evasion"

    def test_disque_d_un_autre_ne_garde_que_nos_contributions(self):
        base = [_track("MW2", "LMF")]
        ad = _album(
            5,
            "AD$ (Chopped & $crewed)",
            [
                _piste(
                    50,
                    "MW2 (Chopped & $crewed)",
                    "MW2",
                    "(Chopped & $crewed)",
                    999,
                    contributors=[(999, "Ocho"), (NOUS, "Nous")],
                ),
                _piste(51, "Interlude Ocho", artist_id=999, contributors=[(999, "Ocho")]),
            ],
            artist_id=999,
        )
        ecarts, _ = ed.classer([ad], base, [], NOUS)
        assert [(e.nature, e.titre) for e in ecarts] == [("apparition", "MW2 (Chopped & $crewed)")]
        assert not ecarts[0].coche and "disque de Ocho" in ecarts[0].motifs

    def test_disque_connu_credite_a_un_autre_reste_le_notre(self):
        """« Chardons Bleus » est en base ; Deezer le crédite à Mani Deiz : ses
        pistes manquantes sont des TROUS, pas des apparitions."""
        base = [_track("Chardons", "Chardons Bleus")]
        albums = [_album(1, "Chardons Bleus", [_piste(11, "Coal lla", artist_id=77)], artist_id=77)]
        ecarts, _ = ed.classer(albums, base, [], NOUS)
        assert [(e.nature, e.coche) for e in ecarts] == [("absent", True)]

    def test_editions_jumelles_ne_sont_pas_des_ecarts(self):
        base = [_track("Boulevard", "…"), _track("Cercueil", "…")]
        albums = [_album(6, "...", [_piste(60, "Boulevard"), _piste(61, "Cercueil")])]
        ecarts, jumelles = ed.classer(albums, base, [], NOUS)
        # « … » et « ... » sont le MÊME disque (clé NFKD) : ni écart, ni jumelle —
        # ses pistes connues sont des liens automatiques (titre, sans durée en base).
        assert [(e.nature, e.matched_by, e.coche) for e in ecarts] == [("link", "title", True)] * 2
        assert jumelles == []
        albums = [_album(6, "EP sans nom", [_piste(60, "Boulevard"), _piste(61, "Cercueil")])]
        ecarts, jumelles = ed.classer(albums, base, [], NOUS)
        # Un disque INCONNU dont on connaît toutes les pistes : jumelle ET liens.
        assert [e.nature for e in ecarts] == ["link", "link"] and jumelles == ["EP sans nom"]
        # Deja rattachees ET renseignees : plus rien a dire, le disque reste
        # une jumelle. (Un lien connu dont la fiche est VIDE est REPROPOSE.)
        for t, pid in zip(base, (60, 61), strict=True):
            t.deezer_id = pid
            t.durations_observees = {"deezer": 200}
        liens = {(6, base[0].id), (6, base[1].id)}
        assert ed.classer(albums, base, [], NOUS, liens_connus=liens) == ([], ["EP sans nom"])

    def test_titre_generique_sans_duree_reste_a_confirmer(self):
        base = [_track("Intro", "Album A"), _track("Outro", "Album A")]
        base[1].duration = 60
        albums = [_album(9, "Album A", [_piste(90, "Intro"), _piste(91, "Outro")])]
        albums[0].pistes[0].duration = None
        albums[0].pistes[1].duration = 61
        ecarts, _ = ed.classer(albums, base, [], NOUS)
        # Deux « Intro » sans durée comparable : rien ne dit que c'est la même ;
        # « Outro » du même disque à 1 s près : lien.
        assert [(e.nature, e.matched_by, e.coche) for e in ecarts] == [
            ("link_candidate", "title_generique", False),
            ("link", "title_duration", True),
        ]

    def test_titre_generique_d_un_autre_disque_reste_a_confirmer_meme_a_duree_egale(self):
        """Freeze Corleone, 2026-10-10 : l'« Intro » de *Projet Blue Beam* reliée
        à l'« INTRO » de *RIYAD SADIO* (214 s des deux côtés). Chaque projet a
        son intro : la durée ne suffit pas, il faut le même disque."""
        base = [_track("INTRO", "RIYAD SADIO")]
        base[0].duration = 200
        albums = [_album(9, "Projet Blue Beam", [_piste(90, "Intro")])]
        ecarts, _ = ed.classer(albums, base, [], NOUS)
        assert [(e.nature, e.matched_by) for e in ecarts] == [("link_candidate", "title_generique")]

    def test_piste_du_disque_ne_va_pas_a_la_ligne_d_invite_d_un_autre(self):
        """Diam's, 2026-10-10 : « Par amour » de *Dans ma bulle* posé sur la
        ligne « Par Amour » de Dinos feat. Diam's (même titre, durée égale)."""
        invite = _track("Par Amour", "Hiver à Paris")
        invite.is_featuring, invite.primary_artist_name = True, "Dinos"
        invite.duration = 200
        sienne = _track("Par amour", "Dans ma bulle")
        albums = [_album(9, "Dans ma bulle", [_piste(90, "Par amour")])]
        ecarts, _ = ed.classer(albums, [invite, sienne], [], NOUS)
        assert [(e.nature, e.existing_track) for e in ecarts] == [("link", sienne)]
        # Seule la ligne d'invité porte ce titre : à confirmer, jamais d'office.
        ecarts, _ = ed.classer(albums, [invite], [], NOUS)
        assert [(e.nature, e.matched_by) for e in ecarts] == [
            ("link_candidate", "title_autre_principal")
        ]
        # Le principal crédité sur la piste : c'est bien ce morceau.
        albums[0].pistes[0].contributors = [(77, "Dinos")]
        ecarts, _ = ed.classer(albums, [invite], [], NOUS)
        assert [(e.nature, e.matched_by) for e in ecarts] == [("link", "title_duration")]

    def test_edition_generique_rejoint_le_socle_par_isrc(self):
        base = [_track("Pas de côté", "Chansons", isrc="FR123")]
        albums = [_album(7, "Chansons", [_piste(70, "Pas de coté (Version)", isrc="FR123")])]
        ecarts, _ = ed.classer(albums, base, [], NOUS)
        assert [(e.nature, e.matched_by) for e in ecarts] == [("link", "isrc")]

    def test_album_version_generique_n_est_pas_une_nouvelle_version(self):
        base = [_track("Argent, drogue et sexe", "Album")]
        base[0].duration = 200
        albums = [
            _album(
                71,
                "Album bis",
                [_piste(71, "Argent, Drogue et Sexe", "Argent, Drogue et Sexe", "Album Version")],
            )
        ]
        ecarts, _ = ed.classer(albums, base, [], NOUS)
        assert [(e.nature, e.matched_by) for e in ecarts] == [("link", "title_duration")]

    def test_meme_titre_duree_differente_est_un_doute_explicite(self):
        base = [_track("Fucked Up", "Matrix")]
        base[0].duration = 201
        albums = [_album(72, "Autre album", [_piste(72, "Fucked Up")])]
        albums[0].pistes[0].duration = 198

        ecarts, _ = ed.classer(albums, base, [], NOUS)

        assert [(e.nature, e.matched_by) for e in ecarts] == [
            ("link_candidate", "title_duration_conflict")
        ]
        assert ecarts[0].motifs == [
            "même titre, durée différente (Deezer 198 s / base 201 s) — à confirmer"
        ]

    def test_album_connu_par_son_id_deezer(self):
        albums = [_album(8, "Titre Deezer différent", [_piste(80, "Inédit")])]
        ecarts, _ = ed.classer(
            albums, [_track("X", "Autre")], [{"title": "Autre", "deezer_album_id": 8}], NOUS
        )
        assert ecarts[0].nature == "absent"


class TestAutreEnregistrement:
    """Règle 1 (décision utilisateur 2026-11-22) : une page Deezer d'un AUTRE
    ISRC, à plus de 10 s des catalogues de la fiche lus par leur ID, est une
    VERSION, pas une édition (*92.2012* de Kery James : « L'impasse »
    réenregistrée, rangée en édition de l'original)."""

    @staticmethod
    def _fiche(**observees):
        t = _track("L'impasse", "Si c'était à refaire", isrc="FRN370102111")
        t.id, t.deezer_id, t.duration = 5, 100, 432
        t.durations_observees = observees or {"deezer": 432, "spotify_web": 391}
        return t

    @staticmethod
    def _classer(fiche, isrc="FR9W11201877", duree=391, titre="L'impasse"):
        p = _piste(10, titre, isrc=isrc)
        p.duration = duree
        return ed.classer([_album(1, "92.2012", [p])], [fiche], [], NOUS)[0]

    def test_une_version_pas_un_lien(self):
        fiche = self._fiche()
        (e,) = self._classer(fiche)
        assert e.nature == "version" and e.socle is fiche and not e.coche
        assert e.existing_track is None
        assert any("autre enregistrement" in m for m in e.motifs)

    @pytest.mark.parametrize(
        "kw",
        [
            {"isrc": "FRN370102111"},  # le même ISRC : le même enregistrement
            {"isrc": None},  # sans ISRC, rien ne se montre
            {"duree": 425},  # à 10 s au plus
        ],
    )
    def test_reste_un_lien(self, kw):
        (e,) = self._classer(self._fiche(), **kw)
        assert e.nature.startswith("link")

    def test_l_id_spotify_ne_temoigne_pas(self):
        """La durée Spotify peut être celle du réenregistrement : seule, elle
        ne fait pas la règle."""
        (e,) = self._classer(self._fiche(spotify_web=432))
        assert e.nature.startswith("link")

    def test_apple_temoigne(self):
        fiche = self._fiche(apple_music=432)
        fiche.deezer_id = None
        (e,) = self._classer(fiche)
        assert e.nature == "version"

    def test_une_edition_de_diffusion_reste_une_edition(self):
        """Radio edit, « Clean » : une fiche (décision utilisateur 2026-10-19)."""
        (e,) = self._classer(self._fiche(), titre="L'impasse (Radio Edit)")
        assert e.nature != "version"

    def test_la_duree_d_une_edition_connue(self):
        """Kid Cudi « Make Her Say » 216 s, ISRC propre : l'« Album Version
        Edited » déjà notée en édition à 216 s."""
        fiche = self._fiche()
        fiche.durees_editions = (390,)
        (e,) = self._classer(fiche)
        assert e.nature.startswith("link")

    def test_juge_pur(self):
        fiche = self._fiche()
        assert ed.autre_enregistrement("FR9W11201877", 391, 10, fiche)
        # La page de la fiche elle-même ne témoigne pas contre elle.
        assert ed.autre_enregistrement("FR9W11201877", 391, 100, fiche) is None


class TestCocherParDefaut:
    def test_version_cochee_si_kworb_la_connait(self):
        socle = _track("DKR")
        socle.spotify_id_entries = [
            TrackSpotifyId(spotify_id="SPB", kind="rendition", label="DKR - Live", streams=108)
        ]
        e = ed.Ecart(
            "version",
            _album(1, "Ultra", []),
            _piste(1, "DKR (Live)", "DKR", "(Live)"),
            socle=socle,
        )
        ed.cocher_par_defaut([e], [socle])
        assert e.coche and e.kworb_spotify_id == "SPB"

    def test_version_cochee_si_genius_la_connait(self):
        e = ed.Ecart(
            "version", _album(1, "A", []), _piste(1, "Suzy (Live 2006)"), socle=_track("Suzy")
        )
        e.genius = {"id": 1, "title": "Suzy (Live)", "url": "u"}
        ed.cocher_par_defaut([e], [])
        assert e.coche

    def test_version_inconnue_decochee(self):
        e = ed.Ecart(
            "version", _album(1, "A", []), _piste(1, "Suzy (Live 2006)"), socle=_track("Suzy")
        )
        ed.cocher_par_defaut([e], [])
        assert not e.coche


class TestAccrocherGenius:
    class _Genius:
        def __init__(self, hits):
            self.hits, self.requetes = hits, []

        def search_songs(self, q, limit=10):
            self.requetes.append(q)
            return self.hits

    def test_hit_unique_artiste_et_titre_identiques(self):
        artist = Artist(name="Lucio Bukowski")
        e = ed.Ecart("absent", _album(1, "Chansons", []), _piste(1, "Pas de coté"))
        g = self._Genius(
            [
                {
                    "id": 5,
                    "title": "Pas de côté",
                    "url": "u",
                    "primary_artist": {"name": "Lucio Bukowski"},
                },
                {
                    "id": 6,
                    "title": "Pas de côté",
                    "url": "v",
                    "primary_artist": {"name": "Quelqu'un"},
                },
            ]
        )
        ed.accrocher_genius([e], artist, g)
        assert e.genius["id"] == 5

    def test_deux_hits_plausibles_n_accrochent_rien(self):
        artist = Artist(name="X")
        e = ed.Ecart("absent", _album(1, "A", []), _piste(1, "Intro"))
        g = self._Genius(
            [{"id": 1, "title": "Intro", "url": "u", "primary_artist": {"name": "X"}}] * 2
        )
        ed.accrocher_genius([e], artist, g)
        assert e.genius is None

    def test_apparition_jamais_cherchee(self):
        e = ed.Ecart("apparition", _album(1, "A", [], artist_id=9), _piste(1, "T"))
        g = self._Genius([])
        ed.accrocher_genius([e], Artist(name="X"), g)
        assert g.requetes == []


class TestDetecterAsync:
    class _Client:
        def __init__(self):
            self.pistes_lues = []

        async def get_artist_albums_async(self, http, aid):
            return [{"id": 1, "title": "LMF"}, {"id": 2, "title": "AD$ (Chopped & $crewed)"}]

        async def get_album_async(self, http, album_id):
            if album_id == 1:
                return {
                    "id": 1,
                    "title": "LMF",
                    "record_type": "album",
                    "artist": {"id": NOUS, "name": "Nous"},
                }
            return {
                "id": 2,
                "title": "AD$ (Chopped & $crewed)",
                "record_type": "album",
                "artist": {"id": 999, "name": "Ocho"},
            }

        async def get_album_tracks_async(self, http, album_id):
            if album_id == 1:
                return [
                    {"id": 10, "title": "MW2", "artist": {"id": NOUS}},
                    {"id": 11, "title": "Inédit", "artist": {"id": NOUS}},
                ]
            return [
                {
                    "id": 20,
                    "title": "MW2 (Chopped & $crewed)",
                    "title_short": "MW2",
                    "title_version": "(Chopped & $crewed)",
                    "artist": {"id": 999},
                }
            ]

        async def get_track_async(self, http, tid, *, exiger=False):
            self.pistes_lues.append(tid)
            return {
                "id": tid,
                "contributors": [{"id": 999, "name": "Ocho"}, {"id": NOUS, "name": "Nous"}],
            }

    class _DM:
        def discographie_reunie(self, artist, **_options):
            return [_track("MW2", "LMF")]

        def get_artist_edition_durations(self, aid):
            return {}

        def get_artist_edition_deezer_ids(self, aid):
            return frozenset()

        def pages_deezer_rattachees(self, aid):
            return frozenset()

        def get_albums_for_artist(self, aid):
            return []

        def get_deezer_release_links(self, aid):
            return set()

    def _detecter(self, client):
        artist = Artist(name="Nous")
        artist.id = 1
        return asyncio.run(ed.detecter_async(client, None, self._DM(), artist, deezer_id=NOUS))

    def test_un_disque_sans_reponse_rend_la_lecture_incomplete(self):
        """Les signalements ne se remplacent que sur une lecture COMPLÈTE (D6)."""
        from src.observability.issues import IssueKind, SansReponse

        client = self._Client()
        lire = client.get_album_tracks_async

        async def quota(http, album_id):
            if album_id == 1:
                raise SansReponse("deezer", IssueKind.THROTTLED, "quota")
            return await lire(http, album_id)

        client.get_album_tracks_async = quota
        bilan = self._detecter(client)
        assert not bilan.complete and "1 disque(s) sans réponse" in bilan.motif
        assert bilan.albums_lus == 1  # le suivant est lu quand même

        artist = Artist(name="Nous")
        artist.id = 1
        assert ed.enregistrer_signalements(None, artist, bilan) == 0  # rien n'est remplacé

    def test_des_contributeurs_sans_reponse_aussi(self):
        from src.observability.issues import IssueKind, SansReponse

        client = self._Client()

        async def muette(http, tid, *, exiger=False):
            raise SansReponse("deezer", IssueKind.THROTTLED, "quota")

        client.get_track_async = muette
        assert not self._detecter(client).complete

    def test_lecture_classement_et_contributeurs(self):
        client = self._Client()
        artist = Artist(name="Nous")
        artist.id = 1
        bilan = asyncio.run(ed.detecter_async(client, None, self._DM(), artist, deezer_id=NOUS))
        assert bilan.complete and bilan.albums_lus == 2
        # Le catalogue lu est exposé (nature des disques, sans relire Deezer).
        assert len(bilan.albums) == 2
        assert [(e.nature, e.titre) for e in bilan.ecarts] == [
            ("link", "MW2"),
            ("absent", "Inédit"),
            ("apparition", "MW2 (Chopped & $crewed)"),
        ]
        assert client.pistes_lues == [20]  # seules les pistes inconnues d'un disque étranger

    def test_arret_demande_rend_un_bilan_incomplet(self):
        artist = Artist(name="Nous")
        artist.id = 1
        bilan = asyncio.run(
            ed.detecter_async(
                self._Client(), None, self._DM(), artist, deezer_id=NOUS, should_stop=lambda: True
            )
        )
        assert not bilan.complete and bilan.albums_lus == 0


class TestCreerLignes:
    def _artiste(self, dm):
        a = Artist(name="Lucio Bukowski")
        a.id = dm.save_artist(a)
        return a

    def test_la_prise_d_un_disque_live_a_son_titre_complete(self, data_manager):
        """Décision utilisateur 2026-11-26 : la version au titre nu d'un disque
        live se crée « X (Live) », version de l'original — sous le titre nu,
        la création se croyait déjà faite (l'original a ce titre)."""
        artist = self._artiste(data_manager)
        socle = Track(title="Come Again", artist=artist, album="Paris sous les bombes")
        socle.isrc, socle.duration, socle.genius_id = "FR0001", 240, 555
        socle.genius_url = "https://genius.com/come-again"
        socle.id = data_manager.save_track(socle)
        piste = _piste(70, "Come Again", isrc="FR9W1")
        e = ed.Ecart("version", _album(7, "Live à Bercy (Live)", [piste]), piste, socle=socle)
        # La recherche Genius au titre nu a trouvé la page de l'ORIGINAL.
        e.genius = {"id": 555, "title": "Come Again", "url": socle.genius_url}
        assert e.titre_a_creer == "Come Again (Live)"

        (compte,) = ed.creer_lignes(data_manager, artist, [e])

        fiches = {t.title: t for t in data_manager.get_artist_tracks(artist.id)}
        assert set(fiches) == {"Come Again", "Come Again (Live)"}, compte
        assert fiches["Come Again (Live)"].genius_id is None

    def test_une_creation_n_ecrase_pas_la_fiche_au_meme_titre(self, data_manager):
        """Paco, 2026-12-21 : l'« Outro » de *Pacman* s'écrivait sur celle de
        *Balafrés* (clé (artiste, titre) d'une fiche sans page)."""
        artist = self._artiste(data_manager)
        outro = Track(title="Outro", artist=artist, album="Balafrés")
        outro.isrc, outro.duration, outro.deezer_id = "FR0001", 145, 1
        outro.id = data_manager.save_track(outro)
        piste = dataclasses.replace(_piste(2, "Outro", isrc="FR0002"), duration=114)
        ed.creer_lignes(
            data_manager, artist, [ed.Ecart("absent", _album(7, "Pacman", [piste]), piste)]
        )
        fiches = {t.title: t for t in data_manager.get_artist_tracks(artist.id)}
        assert set(fiches) == {"Outro", "Outro (Pacman)"}
        assert (fiches["Outro"].deezer_id, fiches["Outro"].duration) == (1, 145)
        # Une troisième prise du même disque : ni écrasée, ni créée.
        autre = dataclasses.replace(_piste(3, "Outro", isrc="FR0003"), duration=60)
        (compte,) = ed.creer_lignes(
            data_manager, artist, [ed.Ecart("absent", _album(7, "Pacman", [autre]), autre)]
        )
        assert "rien créé" in compte
        assert len(data_manager.get_artist_tracks(artist.id)) == 2

    def test_le_live_d_un_autre_concert_n_existe_pas_deja(self):
        """2026-11-26 : « C'est clair (Live au Zénith de Paris 1995) » de NTM
        se croyait déjà en base sous « (Live au Bataclan 1995) ». Deux lieux
        nommés sont deux enregistrements, même sans ISRC (décision utilisateur
        2026-12-22) ; un seul lieu nommé : l'ISRC et la durée départagent."""
        titre = "C'est clair (Live au Zénith de Paris 1995)"
        piste = _piste(1, titre, isrc="FRZ089503060")
        piste = dataclasses.replace(piste, duration=159)

        def deja(fiche, p):
            return ed._deja_en_base(ed.Ecart("version", _album(7, "Live", [p]), p), [fiche])

        bataclan = _track("C'est clair (Live au Bataclan 1995)", isrc="FRZ089603280")
        bataclan.duration = 170
        assert deja(bataclan, piste) == (None, None)
        assert deja(bataclan, dataclasses.replace(piste, isrc=None)) == (None, None)

        sans_lieu = _track("C'est clair (Live 1995)", isrc="FRZ089603280")
        sans_lieu.duration = 170
        assert deja(sans_lieu, piste) == (None, None)
        meme = dataclasses.replace(piste, duration=171)
        assert deja(sans_lieu, meme) == (sans_lieu, "title")
        assert deja(sans_lieu, dataclasses.replace(piste, isrc=None)) == (sans_lieu, "title")

    def test_sans_socle_ou_sur_un_disque_studio_le_titre_de_la_piste(self):
        piste = _piste(70, "Come Again")
        assert ed.Ecart("version", _album(7, "Studio", [piste]), piste).titre_a_creer == (
            "Come Again"
        )
        live = _album(7, "Live (Live)", [piste])
        assert ed.Ecart("absent", live, piste).titre_a_creer == "Come Again"

    def test_l_autre_enregistrement_d_un_disque_studio_porte_le_nom_du_disque(self):
        """Décision utilisateur 2026-12-03 : la prise d'un autre disque, autre
        enregistrement du morceau connu, est « X (Version <disque>) » ; sans le
        motif, le titre de la piste."""
        piste = _piste(70, "Cash-misère")
        socle = _track("Cash-misère", isrc="FR0001")
        album = _album(7, "Flashback (mixtape retrospective 2006-2017)", [piste])
        motif = "autre enregistrement : ISRC FR9 ≠ FR0001, 221 s contre deezer 312 s"
        e = ed.Ecart("version", album, piste, socle=socle, motifs=[motif])
        assert e.titre_a_creer == "Cash-misère (Version Flashback)"
        assert ed.Ecart("version", album, piste, socle=socle).titre_a_creer == "Cash-misère"

    def test_le_generique_d_un_autre_disque_porte_le_nom_du_sien(self):
        """Busta Flex, 2026-12-21 : l'« Intro » de *Moonrock* n'est ni une version
        ni une prise de celle de *Busta Flex*."""
        socle = Track(title="Intro", artist=Artist(name="Busta Flex"))
        socle.album = "Busta Flex"
        piste = ed.PisteDeezer(id=9, title="Intro", duration=176, isrc="FR8GV1842420")
        e = ed.Ecart("version", _album(7, "Moonrock (Réédition)", [piste]), piste, socle=socle)
        e.motifs.append("autre enregistrement : ISRC, 176 s contre deezer 75 s")
        assert e.titre_a_creer == "Intro (Moonrock)"
        assert not ed._ligne(Artist(name="Busta Flex"), e, []).relationships

    def test_une_ligne_complete_depuis_deezer(self, data_manager):
        artist = self._artiste(data_manager)
        # Son profil Deezer : le disque est le SIEN (`own`), donc un de ses
        # albums — depuis e68, la nature vit sur le projet de cette parution.
        artist.deezer_id = NOUS
        piste = _piste(
            70,
            "Coal lla",
            isrc="FRX",
            # Deezer liste parfois la même personne deux fois (deux rôles).
            contributors=[(NOUS, "Lucio Bukowski"), (5, "DJ Fly"), (5, "DJ Fly")],
        )
        e = ed.Ecart("absent", _album(7, "Chardons Bleus", [piste]), piste)
        e.genius = {"id": 4242, "title": "Coal lla", "url": "https://genius.com/x"}

        comptes = ed.creer_lignes(data_manager, artist, [e])

        (t,) = data_manager.get_artist_tracks(artist.id)
        assert t.title == "Coal lla" and t.album == "Chardons Bleus" and t.track_number == 1
        assert (t.deezer_id, t.isrc, t.duration) == (70, "FRX", 200)
        assert str(t.release_date)[:10] == "2024-02-08"
        assert (t.genius_id, t.genius_url) == (4242, "https://genius.com/x")
        assert {(c.name, c.role) for c in t.credits} == {
            ("DJ Fly", CreditRole.FEATURED),
            ("Label X", CreditRole.LABEL),
        }
        assert len(t.credits) == 2
        obs = data_manager.get_observations(t.id)
        assert {(o.field, o.source) for o in obs} >= {
            ("duration", "deezer"),
            ("isrc", "deezer"),
            ("release_date", "deezer"),
        }
        (album,) = data_manager.get_albums_for_artist(artist.id)
        assert (album["title"], album["record_type"], album["deezer_album_id"]) == (
            "Chardons Bleus",
            "album",
            7,
        )
        assert "page Genius accrochée" in comptes[0]

    def test_idempotent(self, data_manager):
        artist = self._artiste(data_manager)
        piste = _piste(70, "Coal lla")
        e = ed.Ecart("absent", _album(7, "Chardons Bleus", [piste]), piste)
        ed.creer_lignes(data_manager, artist, [e])
        comptes = ed.creer_lignes(data_manager, artist, [e])
        assert len(data_manager.get_artist_tracks(artist.id)) == 1 and "déjà en base" in comptes[0]

    def test_ecart_perime_isrc_d_une_fiche_fusionnee_rien_cree(self):
        """A2H « Home Sweet Home (Episode 2) » (CORRECTIFS 1.2) : fusionné à la
        main dans « En attendant l'album (Episode 2) », qui portait l'ISRC, puis
        recréé depuis un signalement périmé. Titres différents : on ne crée pas,
        on n'affirme pas non plus le lien (un ISRC en base peut être faux)."""
        gardee = _track("En attendant l’album (Episode 2)", isrc="FR6V82386863")

        class _DM:
            def get_artist_tracks(self, _):
                return [gardee]

            def save_track(self, _):
                raise AssertionError("aucune fiche ne doit être créée")

        artist = Artist(name="A2H")
        artist.id = 1
        piste = _piste(76807198, "Home Sweet Home (Episode 2)", isrc="FR6V82386863")
        e = ed.Ecart("absent", _album(7, "En attendant l'album", [piste]), piste)
        (compte,) = ed.creer_lignes(_DM(), artist, [e])
        assert "rien créé" in compte and "En attendant" in compte

    def test_ecart_perime_titre_d_une_autre_graphie_rien_cree(self, data_manager):
        artist = self._artiste(data_manager)
        data_manager.save_track(Track(title="J'observe et je retiens", artist=artist))
        piste = _piste(81449104, "J’observe et je retiens")
        e = ed.Ecart("absent", _album(7, "Christmas Tape", [piste]), piste)
        (compte,) = ed.creer_lignes(data_manager, artist, [e])
        assert len(data_manager.get_artist_tracks(artist.id)) == 1 and "existe déjà" in compte

    def test_stop_ne_demarre_pas_la_prochaine_ecriture(self, data_manager):
        artist = self._artiste(data_manager)
        piste = _piste(71, "Premier")
        e = ed.Ecart("absent", _album(7, "Chardons Bleus", [piste]), piste)

        comptes = ed.creer_lignes(data_manager, artist, [e], should_stop=lambda: True)

        assert comptes == []
        assert data_manager.get_artist_tracks(artist.id) == []

    def test_apparition_en_featuring_sans_album(self, data_manager):
        artist = self._artiste(data_manager)
        piste = _piste(
            50,
            "MW2 (Chopped & $crewed)",
            "MW2",
            "(Chopped & $crewed)",
            999,
            contributors=[(999, "Ocho"), (NOUS, "Lucio Bukowski")],
        )
        e = ed.Ecart(
            "apparition", _album(5, "AD$ (Chopped & $crewed)", [piste], artist_id=999), piste
        )
        ed.creer_lignes(data_manager, artist, [e])
        (t,) = data_manager.get_artist_tracks(artist.id)
        assert (t.is_featuring, t.primary_artist_name, t.album) == (True, "Ocho", None)
        assert data_manager.get_albums_for_artist(artist.id) == []

    @pytest.mark.parametrize(
        "interprete, attendu",
        [
            # « Booba Le Duc » : son morceau, sur une compilation.
            ((NOUS, "Lucio Bukowski"), (False, None)),
            # « J'aime pas » de Sniper avec Diam's.
            ((460, "Sniper"), (True, "Sniper")),
        ],
    )
    def test_compilation_l_interprete_est_celui_de_la_piste(
        self, data_manager, interprete, attendu
    ):
        """« Various Artists » n'est l'interprète de rien (2026-12-21, 24 fiches)."""
        artist = self._artiste(data_manager)
        piste = _piste(51, "J'aime pas", "J'aime pas", "", interprete[0])
        piste.artist_id, piste.artist_name = interprete
        piste.contributors = [interprete, (NOUS, "Lucio Bukowski")]
        album = _album(5, "Rap", [piste], artist_id=ed.ID_VARIOUS_ARTISTS)
        ed.creer_lignes(data_manager, artist, [ed.Ecart("apparition", album, piste)])
        (t,) = data_manager.get_artist_tracks(artist.id)
        assert (bool(t.is_featuring), t.primary_artist_name) == attendu
        assert "Sniper" not in [c.name for c in t.credits]

    def test_version_deja_variante_kworb_reprend_ses_streams(self, data_manager):
        artist = self._artiste(data_manager)
        socle = Track(title="DKR", artist=artist)
        socle.spotify_id = "0QLjm2PNqKRJfWsxDPa9Ra"
        data_manager.save_track(socle)
        data_manager.record_variant_streams(socle.id, "SPBONUS", 108, 3, None, label="DKR - Live")
        (socle,) = data_manager.get_artist_tracks(artist.id)
        piste = _piste(80, "DKR (Live)", "DKR", "(Live)")
        e = ed.Ecart("version", _album(8, "Ultra (Bonus)", [piste]), piste, socle=socle)
        ed.cocher_par_defaut([e], [socle])
        assert e.coche and e.kworb_spotify_id == "SPBONUS"

        ed.creer_lignes(data_manager, artist, [e])

        lignes = {t.title: t for t in data_manager.get_artist_tracks(artist.id)}
        fiche = lignes["DKR (Live)"]
        assert fiche.streams.spotify_streams == 108 and fiche.spotify_id == "SPBONUS"
        (var,) = [x for x in lignes["DKR"].spotify_id_entries if x.est_rendition]
        assert var.variant_track_id == fiche.id
        assert (
            fiche.relationships[0]["type"] == "version_of"
            and fiche.relationships[0]["track_id"] == socle.id
        )

    def test_la_version_nomme_l_interprete_de_l_original(self, data_manager):
        """NTM « Un ange dans le ciel (Live …) » #34979 (2026-11-22) : l'original
        est la fiche de Kool Shen #31136 ; la relation disait « Suprême NTM »,
        l'artiste qui créait la version."""
        groupe = Artist(name="Suprême NTM")
        groupe.id = data_manager.save_artist(groupe)
        membre = Artist(name="Kool Shen")
        membre.id = data_manager.save_artist(membre)
        socle = Track(title="Un ange dans le ciel", artist=membre)
        data_manager.save_track(socle)
        (socle,) = data_manager.get_artist_tracks(membre.id)
        piste = _piste(81, "Un ange dans le ciel (Live)", "Un ange dans le ciel", "(Live)")
        e = ed.Ecart("version", _album(9, "Live", [piste]), piste, socle=socle)
        e.coche = True

        ed.creer_lignes(data_manager, groupe, [e])

        (fiche,) = data_manager.get_artist_tracks(groupe.id)
        relation = fiche.relationships[0]
        assert (relation["artist"], relation["track_id"]) == ("Kool Shen", socle.id)

    def test_la_version_nomme_le_principal_que_la_page_de_l_original_donne(self):
        artist = Artist(name="Lucio Bukowski")
        socle = Track(title="Socle", artist=artist, genius_id=12)
        socle.primary_artist_name = "Mani Deïz"
        assert ed.artiste_de_l_original(socle, artist) == "Mani Deïz"
        assert ed.artiste_de_l_original(Track(title="Socle", artist=artist), artist) == (
            "Lucio Bukowski"
        )

    def test_sans_page_genius_le_principal_n_est_que_l_hote_du_disque(self):
        """2026-11-22 : une fiche créée depuis Deezer porte en principal l'artiste
        du DISQUE où elle apparaît (« Dimanche 31 » d'Anton Serra, sur un disque
        d'Oster Lapwass) : il ne fait pas l'interprète de l'original."""
        artist = Artist(name="Anton Serra")
        socle = Track(title="Dimanche 31", artist=artist)
        socle.is_featuring, socle.primary_artist_name = True, "Oster Lapwass"
        assert ed.artiste_de_l_original(socle, artist) == "Anton Serra"

    def test_la_version_ne_prend_pas_un_id_kworb_refuse(self, data_manager):
        from src.utils import corrections_fiches as cf

        artist = self._artiste(data_manager)
        socle = Track(title="DKR", artist=artist)
        socle.spotify_id = "0QLjm2PNqKRJfWsxDPa9Ra"
        data_manager.save_track(socle)
        data_manager.record_variant_streams(socle.id, "SPBONUS", 108, 3, None, label="DKR - Live")
        (socle,) = data_manager.get_artist_tracks(artist.id)
        piste = _piste(80, "DKR (Live)", "DKR", "(Live)")
        e = ed.Ecart("version", _album(8, "Ultra (Bonus)", [piste]), piste, socle=socle)
        ed.cocher_par_defaut([e], [socle])
        cf.memoriser_id_refuse(
            Track(title="DKR (Live)", artist=artist, album="Ultra (Bonus)"), "SPBONUS"
        )

        ed.creer_lignes(data_manager, artist, [e])

        fiche = {t.title: t for t in data_manager.get_artist_tracks(artist.id)}["DKR (Live)"]
        assert fiche.spotify_id is None

    def test_heritage_injecte(self, data_manager):
        artist = self._artiste(data_manager)
        socle = Track(title="Suzy", artist=artist)
        data_manager.save_track(socle)
        piste = _piste(90, "Suzy (Live 2006)", "Suzy", "(Live 2006)")
        e = ed.Ecart("version", _album(9, "Live", [piste]), piste, socle=socle)
        vus = []
        ed.creer_lignes(
            data_manager, artist, [e], heriter=lambda v, s: vus.append((v.title, s.title))
        )
        assert vus == [("Suzy (Live 2006)", "Suzy")]

    def test_l_instrumental_d_un_remix_herite_du_remix(self, data_manager):
        """Règle C (2026-11-19) : l'écart désigne l'original « Authentik », le
        juge de l'héritage (`socle_de_version`, celui de l'audit) le remix."""
        artist = self._artiste(data_manager)
        socle = Track(title="Authentik", artist=artist)
        data_manager.save_track(socle)
        data_manager.save_track(Track(title="Authentik (Remix)", artist=artist))
        piste = _piste(91, "Authentik (Remix Instrumental)", "Authentik", "(Remix Instrumental)")
        e = ed.Ecart("version", _album(9, "Authentik", [piste]), piste, socle=socle)
        vus = []
        ed.creer_lignes(
            data_manager, artist, [e], heriter=lambda v, s: vus.append((v.title, s.title))
        )
        assert vus == [("Authentik (Remix Instrumental)", "Authentik (Remix)")]


def test_resume_lisible():
    piste = _piste(1, "Coal lla")
    b = ed.BilanEcarts(deezer_id=NOUS, albums_lus=3, pistes_lues=30)
    b.ecarts = [ed.Ecart("absent", _album(1, "Chardons Bleus", [piste]), piste, coche=True)]
    texte = ed.resume(b, "Lucio Bukowski")
    assert "1 écart(s) dont 1 coché(s)" in texte and "[x] ✚ Coal lla" in texte


def test_resume_nomme_l_artiste_sans_qu_on_le_passe():
    """Le hook headless ne passe que le bilan : l'en-tête sortait
    « Deezer —  (id 390) » (2026-10-18)."""
    b = ed.BilanEcarts(deezer_id=390, artiste="Booba")
    assert ed.resume(b).startswith("Deezer — Booba (id 390)")


def test_une_edition_de_diffusion_ne_touche_pas_la_fiche():
    """Un radio edit rattaché apporte SES données (durée coupée, ISRC propre) à
    son ÉDITION, jamais à la fiche de l'original (décision 2026-09-24)."""

    class _DM:
        def __init__(self):
            self.editions, self.identites = [], []

        def record_track_edition(self, track_id, label, **champs):
            self.editions.append((track_id, label, champs))
            return True

        def fill_track_identities(self, *a, **k):
            self.identites.append(k)
            return {}

    dm = _DM()
    fiche = _track("Evasion")
    fiche.id, fiche.duration = 5, 245
    piste = _piste(40, "Evasion - Radio Edit", "Evasion", isrc="FRX1")
    e = ed.Ecart(nature="link", album=_album(4, "Single", [piste]), piste=piste)
    assert ed._renseigner_fiche(dm, e, fiche) == ["édition « Radio Edit »"]
    assert dm.editions == [
        (
            5,
            "Radio Edit",
            {
                "title": "Evasion - Radio Edit",
                "source": "deezer",
                "deezer_id": 40,
                "isrc": "FRX1",
                "duration": 200,
            },
        )
    ]
    assert dm.identites == [] and fiche.duration == 245


def test_contributeur_au_nom_malforme_ecarte():
    """Deezer liste « Soprano) / Ils Disent / Personne n'est Innocent » comme
    contributeur de « La Colombe » (Médine) : un titre mal découpé, pas un
    artiste."""
    from src.services.ecarts_deezer import nom_de_contributeur_plausible

    assert not nom_de_contributeur_plausible("Soprano) / Ils Disent / Personne n'est Innocent")
    assert not nom_de_contributeur_plausible("")
    assert not nom_de_contributeur_plausible("Traditional")
    assert nom_de_contributeur_plausible("Soprano")
    assert nom_de_contributeur_plausible("Swing (BE)")
    # Autant de parenthèses ouvrantes que de fermantes, dans le mauvais ordre
    # (« Le Mal Qu'on Fait », 2026-12-15).
    assert not nom_de_contributeur_plausible(
        "Alpha 5.20) / Syndrome de Stockholm (feat. Sefyu) / La Rue En Direct (feat. Alonzo & Sinik"
    )
    assert nom_de_contributeur_plausible("Mos Def (Yasiin Bey)")


class TestSignalementsDuPanneau:
    """Les écarts d'une détection deviennent des signalements « À trancher »
    (2026-09-27) ; ce que l'utilisateur vient d'appliquer en sort."""

    def _bilan(self):
        alb = _album(10, "Hourvari", [_piste(1, "Inédit"), _piste(2, "Autre")])
        e1 = ed.Ecart("absent", alb, alb.pistes[0], motifs=["piste 1"])
        e2 = ed.Ecart("absent", alb, alb.pistes[1])
        return ed.BilanEcarts(ecarts=[e1, e2]), e1

    def _dm(self):
        ecrits = {}

        def remplacer(aid, code, cas):
            ecrits[code] = cas
            return len(cas)

        return ecrits, type("DM", (), {"remplacer_signalements": staticmethod(remplacer)})()

    def test_un_detecteur_par_nature_et_les_traites_retires(self):
        from src.models import Artist

        ecrits, dm = self._dm()
        bilan, e1 = self._bilan()
        artiste = Artist(name="Lucio Bukowski")
        artiste.id = 3
        assert ed.enregistrer_signalements(dm, artiste, bilan) == 2
        assert set(ecrits) == {f"deezer_{n}" for n in ed.NATURES_A_TRANCHER}
        assert [c.morceau for c in ecrits["deezer_absent"]] == ["Inédit", "Autre"]
        assert "Hourvari" in ecrits["deezer_absent"][0].motif
        ed.enregistrer_signalements(dm, artiste, bilan, traites=[e1])
        assert [c.morceau for c in ecrits["deezer_absent"]] == ["Autre"]

    def test_detection_incomplete_ou_ambigue_n_efface_rien(self):
        from src.models import Artist

        ecrits, dm = self._dm()
        bilan, _ = self._bilan()
        bilan.interrompu("réseau")
        assert ed.enregistrer_signalements(dm, Artist(name="X"), bilan) == 0
        assert ecrits == {}


def test_un_ecart_se_reconstruit_depuis_son_signalement():
    """Le panneau « À trancher » agit sur un écart ENREGISTRÉ (2026-09-27) :
    sérialisé à la détection, reconstruit à l'action, fiches par leur id."""
    import json

    socle = _track("Hourvari")
    socle.id = 12
    alb = _album(10, "Hourvari (Live)", [_piste(1, "Hourvari - Live", contributors=[(5, "X")])])
    e = ed.Ecart("version", alb, alb.pistes[0], socle=socle, motifs=["live"], matched_by="title")
    d = json.loads(json.dumps(ed.ecart_vers_dict(e)))  # comme en base
    r = ed.ecart_depuis(d, {12: socle})
    assert (r.nature, r.album.title, r.piste.title, r.socle) == (
        "version",
        "Hourvari (Live)",
        "Hourvari - Live",
        socle,
    )
    assert r.piste.contributors == [(5, "X")] and r.coche and r.album.pistes == []


class TestHomonymesDeLaBase:
    def test_disque_d_un_autre_va_a_sa_ligne(self):
        """Kid Cudi, 2026-10-10 : « Reborn » de KIDS SEE GHOSTS posé sur le
        « Reborn » de Dirty Nice (même titre, durée égale)."""
        ksg = _track("Reborn", "KIDS SEE GHOSTS")
        ksg.is_featuring, ksg.primary_artist_name, ksg.duration = True, "KIDS SEE GHOSTS", 200
        autre = _track("Reborn")
        autre.is_featuring, autre.primary_artist_name, autre.duration = True, "Dirty Nice", 200
        piste = _piste(90, "Reborn", artist_id=555, contributors=[(NOUS, "Nous")])
        piste.artist_name = "KIDS SEE GHOSTS"
        albums = [_album(9, "KIDS SEE GHOSTS", [piste], artist_id=555)]
        for base in ([autre, ksg], [ksg, autre]):
            ecarts, _ = ed.classer(albums, base, [], NOUS)
            assert [(e.matched_by, e.existing_track) for e in ecarts] == [("title_duration", ksg)]

    def test_deux_fiches_meme_titre_meme_duree_a_confirmer(self):
        a, b = _track("Boss", "X"), _track("BOSS", "Y")
        a.duration = b.duration = 200
        albums = [_album(9, "Z", [_piste(90, "Boss")])]
        ecarts, _ = ed.classer(albums, [a, b], [], NOUS)
        assert [(e.nature, e.matched_by) for e in ecarts] == [("link_candidate", "title_ambigu")]


class TestMemoireDesRefus:
    """2026-10-10 : un ID Deezer délié n'avait AUCUNE mémoire — « L.U.N.A.T.I.C. »
    et « Par Amour » le reprenaient au run suivant."""

    def test_piste_deliee_ne_revient_pas_sur_la_fiche(self, data_manager):
        from src.models import Artist
        from src.utils.corrections_fiches import memoriser_deezer_refuse

        fiche = _track("Par amour", "Dans ma bulle")
        fiche.artist = Artist(name="Diam's")
        fiche.duration = 200
        albums = [_album(9, "Dans ma bulle", [_piste(90, "Par amour")])]
        assert [e.nature for e in ed.classer(albums, [fiche], [], NOUS)[0]] == ["link"]
        memoriser_deezer_refuse(fiche, 90)
        ecarts, _ = ed.classer(albums, [fiche], [], NOUS)
        # Plus rattachée : la piste redevient un écart (à créer ou non, au choix).
        assert all(e.existing_track is None for e in ecarts)

    def test_provider_ignore_une_piste_refusee(self, data_manager):
        from types import SimpleNamespace

        from src.enrichment.providers.deezer import DeezerProvider
        from src.models import Artist
        from src.utils.corrections_fiches import memoriser_deezer_refuse

        fiche = _track("L.U.N.A.T.I.C.", "Black Album")
        fiche.artist = Artist(name="Booba")
        memoriser_deezer_refuse(fiche, 479308372)
        resultat = {
            "success": True,
            "data": {"deezer_track_id": 479308372, "deezer_duration": 214, "isrc": "FR8R61000008"},
            "verifications": {},
        }
        ctx = SimpleNamespace(force_update=False)
        assert DeezerProvider()._apply_result(fiche, ctx, resultat, None, None) is False
        assert fiche.deezer_id is None and fiche.isrc is None


def test_interprete_entre_crochets_credite_sur_la_piste():
    """Genius : « Skit - Dream Bank [Sofiane Pamart] » ; Deezer : « Skit - Dream
    Bank », Sofiane Pamart crédité (Médine, *Storyteller*, doublon créé le
    2026-09-22). Un « [Remix] » non crédité reste une autre piste."""
    skit = _track("Skit - Dream Bank [Sofiane Pamart]", "Storyteller")
    remix = _track("Lecture aléatoire [Remix]", "Storyteller")
    albums = [
        _album(
            9,
            "Storyteller",
            [
                _piste(90, "Skit - Dream Bank", contributors=[(4, "Sofiane Pamart")]),
                _piste(91, "Lecture aléatoire", contributors=[(4, "Sofiane Pamart")]),
            ],
        )
    ]
    ecarts, _ = ed.classer(albums, [skit, remix], [], NOUS)
    par_titre = {e.titre: e for e in ecarts}
    assert par_titre["Skit - Dream Bank"].existing_track is skit
    assert par_titre["Lecture aléatoire"].existing_track is not remix


def test_le_lien_vers_une_edition_connue_n_est_pas_a_revoir():
    """Booba « Avant De Partir (Radio Edit) » (250 s), notée en édition de la
    fiche album (325 s) : le lien ressortait « à revoir » à chaque run, faute
    des durées d'édition au classement (2026-10-19)."""
    fiche = _track("Avant de partir", "Panthéon")
    fiche.id, fiche.duration = 8984, 325
    fiche.durations_observees = {"deezer": 325, "discogs": 325, "spotify_web": 324}
    albums = [
        _album(
            5,
            "Avant De Partir (Radio Edit)",
            [dataclasses.replace(_piste(50, "Avant De Partir (Radio Edit)"), duration=250)],
        )
    ]
    sans, _ = ed.classer(albums, [fiche], [], NOUS, liens_connus={(5, 8984)})
    fiche.durees_editions = (250,)
    avec, _ = ed.classer(albums, [fiche], [], NOUS, liens_connus={(5, 8984)})
    assert [e.nature for e in sans] == ["link_review"]
    assert "link_review" not in [e.nature for e in avec]


class TestCompilationsConnues:
    """Option (c) de « Lose Yourself » (2026-12-09) : la bande originale *8 Mile*
    (Deezer 371899) est créditée à « Various Artists » et n'est donc pas dans
    `/artist/{id}/albums` d'Eminem. La base la relie déjà à une autre fiche
    (« Rap Game ») : elle est lue, et seule la participation de l'artiste y
    compte (R1)."""

    BO = 371899
    TIERS = 5555

    class _Client:
        def __init__(self, bo_artiste=ed.ID_VARIOUS_ARTISTS):
            self.bo_artiste = bo_artiste
            self.pistes_lues = []
            self.disques_lus = []

        async def get_artist_albums_async(self, http, aid):
            return [{"id": 1, "title": "LMF"}]

        async def get_album_async(self, http, album_id):
            if album_id == 1:
                return {"id": 1, "title": "LMF", "artist": {"id": NOUS, "name": "Nous"}}
            return {
                "id": album_id,
                "title": "8 Mile (Music From And Inspired By The Motion Picture)",
                "record_type": "album",
                "artist": {"id": self.bo_artiste, "name": "Various Artists"},
            }

        async def get_album_tracks_async(self, http, album_id):
            self.disques_lus.append(album_id)
            if album_id == 1:
                return [{"id": 10, "title": "MW2", "artist": {"id": NOUS}}]
            return [
                {
                    "id": 30,
                    "title": "Lose Yourself",
                    "isrc": "USIR10211559",
                    "duration": 326,
                    "artist": {"id": NOUS, "name": "Nous"},
                },
                {"id": 31, "title": "Wanksta", "duration": 219, "artist": {"id": 777}},
                {"id": 32, "title": "Inédit BO", "duration": 200, "artist": {"id": NOUS}},
                {"id": 33, "title": "Rap Game", "duration": 353, "artist": {"id": 778}},
            ]

        async def get_track_async(self, http, tid, *, exiger=False):
            self.pistes_lues.append(tid)
            auteur = NOUS if tid == 32 else 777
            return {"id": tid, "contributors": [{"id": auteur, "name": "X"}]}

    def _dm(self):
        lose = _track("Lose Yourself", "Curtain Call: The Hits", isrc="USIR10211559")
        lose.id, lose.duration = 5, 326
        rap = _track("Rap Game", "8 Mile")
        rap.id = 6
        mw2 = _track("MW2", "LMF")
        mw2.id = 7
        bo = self.BO

        class _DM(TestDetecterAsync._DM):
            def discographie_reunie(self, artist, **_options):
                return [mw2, lose, rap]

            def get_deezer_release_links(self, aid):
                return {(1, 7), (bo, 6)}

        return _DM()

    def _detecter(self, client):
        artist = Artist(name="Nous")
        artist.id = 1
        return asyncio.run(ed.detecter_async(client, None, self._dm(), artist, deezer_id=NOUS))

    def test_la_piste_de_l_artiste_sur_la_bo_est_rattachee(self):
        client = self._Client()
        bilan = self._detecter(client)
        assert bilan.complete and bilan.albums_lus == 2
        ecarts = {e.titre: e for e in bilan.ecarts if e.album.id == self.BO}
        assert ecarts["Lose Yourself"].nature == "link"
        assert ecarts["Lose Yourself"].matched_by == "isrc"
        assert ecarts["Lose Yourself"].coche

    def test_les_pistes_des_autres_ne_font_pas_de_fiche(self):
        bilan = self._detecter(self._Client())
        natures = {e.titre: e.nature for e in bilan.ecarts if e.album.id == self.BO}
        assert "Wanksta" not in natures
        # Sa propre piste inconnue est une apparition, jamais cochée d'office.
        assert natures.get("Inédit BO") == "apparition"
        assert not any(e.coche for e in bilan.ecarts if e.titre == "Inédit BO")
        assert not any(e.nature in ("absent", "album_absent") for e in bilan.ecarts)

    def test_le_disque_d_un_autre_interprete_n_est_pas_lu(self):
        client = self._Client(bo_artiste=self.TIERS)
        bilan = self._detecter(client)
        assert client.disques_lus == [1]
        assert bilan.albums_lus == 1

    def test_titre_seul_sur_une_compilation_est_a_confirmer(self):
        fiche = _track("Lose Yourself")
        fiche.duration = None
        bo = _album(
            self.BO,
            "8 Mile",
            [_piste(30, "Lose Yourself")],
            artist_id=ed.ID_VARIOUS_ARTISTS,
        )
        ecarts, _ = ed.classer([bo], [fiche], [], NOUS)
        assert [(e.nature, e.matched_by) for e in ecarts] == [("link_candidate", "title")]

    def test_titre_et_duree_sur_une_compilation_rattachent(self):
        fiche = _track("Lose Yourself")
        fiche.duration = 201
        bo = _album(
            self.BO,
            "8 Mile",
            [_piste(30, "Lose Yourself")],
            artist_id=ed.ID_VARIOUS_ARTISTS,
        )
        ecarts, _ = ed.classer([bo], [fiche], [], NOUS)
        assert [(e.nature, e.matched_by) for e in ecarts] == [("link", "title_duration")]


def _mix(nom):
    """Les deux mixes RÉELS de Bonobo (Deezer, lus le 2026-12-19)."""
    brut = json.loads(
        (Path(__file__).parent / "fixtures" / "cassettes" / "mixes_de_dj.json").read_text(
            encoding="utf-8"
        )
    )[nom]
    pistes = [
        _piste(i, p["titre"], artist_id=NOUS if p["artiste"] == "Bonobo" else 100 + i)
        for i, p in enumerate(brut["pistes"], 1)
    ]
    for p, b in zip(pistes, brut["pistes"], strict=True):
        p.duration = b["duree"]
    return _album(7, brut["titre"], pistes)


class TestMixDeDj:
    """Décision utilisateur 2026-12-19 : un disque garde toutes ses pistes parce
    qu'elles ont été FAITES pour lui ; le mix d'un DJ réunit des morceaux déjà
    parus, il n'apporte que ceux de l'artiste."""

    def _crees(self, album, base=()):
        return [e.piste.title for e in ed.classer([album], list(base), [], NOUS)[0]]

    def test_fabric_n_apporte_que_ses_morceaux(self):
        assert self._crees(_mix("fabric")) == [
            "Flicker (Mixed)",
            "Boston Common (Mixed)",
            "Ibrik (Mixed)",
        ]

    def test_late_night_tales_sans_le_mix_continu(self):
        album = _mix("late_night_tales")
        assert ed.piste_du_mix_continu(album).duration == 4497
        assert self._crees(album) == ["Get Thy Bearings (feat. Szjerdene)"]

    def test_un_disque_de_morceaux_d_autres_garde_tout(self):
        """*Chardons Bleus* de Mani Deiz, *Echelon* de Vald : les pistes des
        autres sont des originaux faits pour le disque."""
        pistes = [_piste(i, f"Morceau {i}", artist_id=100 + i) for i in range(1, 12)]
        album = _album(8, "Echelon, Vol. 1", [_piste(50, "A lui"), *pistes])
        assert not ed.est_un_mix_de_dj(album) and len(self._crees(album)) == 12

    def test_mixed_by_n_est_pas_un_mix(self):
        pistes = [_piste(i, f"Morceau {i} (Mixed by X)") for i in range(1, 6)]
        assert not ed.est_un_mix_de_dj(_album(8, "Mixtape", pistes))

    def test_un_invite_credite_et_un_lien_par_isrc_restent(self):
        album = _mix("fabric")
        album.pistes[2].contributors = [(NOUS, "Nous")]
        album.pistes[3].isrc = "GBX1"
        connue = _track("Hidden Tropics (Mixed)", isrc="GBX1")
        ecarts = ed.classer([album], [connue], [], NOUS)[0]
        assert "Jacquot (Waters Of Praslin) (Mixed)" in [e.piste.title for e in ecarts]
        assert [e.existing_track for e in ecarts if e.nature == "link"] == [connue]

    def test_un_homonyme_de_titre_ne_se_rattache_pas(self):
        assert "Roach (Mixed)" not in self._crees(_mix("fabric"), [_track("Roach")])

    def test_un_mix_inconnu_ne_passe_pas_pour_un_disque_connu(self):
        album = _mix("fabric")
        ecarts = ed.classer([album], [], [], NOUS)[0]
        ed.marquer_disques_etrangers([album], ecarts)
        assert ecarts and all(e.disque_etranger for e in ecarts)
