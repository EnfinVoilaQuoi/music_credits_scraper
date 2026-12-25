"""Rapprochement Kworb ↔ base et écriture des streams (`update_kworb`).

Module à 8 % de couverture pour la fonction qui ÉCRIT les streams Spotify en
base. Ses quatre niveaux de rapprochement (ID → titre exact → flou → décision
mémorisée) vivaient en partie dans des closures, donc inatteignables autrement
qu'en bout de chaîne : elles ont été remontées au niveau module le 2026-09-03
(`_resolve_homonym`, `_fuzzy_unique`, `_best_candidate`), sans changement de
comportement.

Le principe qui traverse tout le fichier : en cas d'ambiguïté, on ABSTIENT.
Attribuer des streams au mauvais morceau est pire que ne rien écrire — et
invisible une fois en base.
"""

from datetime import datetime

import pytest

from src.models.track import Track, TrackSpotifyId
from src.utils import update_kworb as uk
from src.utils.update_kworb import (
    _best_candidate,
    _fuzzy_unique,
    _names_match,
    _resolve_homonym,
    editions_seules_sur_la_page,
    sommer_editions,
    update_kworb_streams,
)
from tests.conftest import load_fixture


def _track(id_, titre, spotify_id=None, album=None, feat=False, primary=None):
    t = Track(title=titre)
    t.id = id_
    t.spotify_id = spotify_id
    t.album = album
    t.is_featuring = feat
    t.primary_artist_name = primary
    return t


def _entry(titre, streams=1000, daily=10, spotify_id=None):
    return {
        "title": titre,
        "streams": streams,
        "daily_streams": daily,
        "spotify_id": spotify_id,
    }


class _Artist:
    def __init__(self, name="Jul", spotify_id="ART1", id_=1):
        self.id = id_
        self.name = name
        self.spotify_id = spotify_id


class _DataManager:
    """Faux DataManager qui ENREGISTRE les écritures au lieu de les faire."""

    def __init__(self, tracks):
        self._tracks = tracks
        self.streams_writes = []
        self.streams_kwargs = []
        self.album_writes = []
        self.totals = None
        self.artist_spotify_id = None
        self.track_spotify_ids = []
        self.variant_writes = []
        self.variant_fiches = []
        self.oublis = []
        self.editions = []

    def get_artist_tracks(self, artist_id):
        return self._tracks

    def get_stream_observation_values(self, source):
        return getattr(self, "lus", {}).get(source, {})

    def get_track_releases(self, track_id):
        return getattr(self, "parutions", {}).get(track_id, [])

    def record_spotify_streams(self, track_id, streams, source, updated_at=None, **kw):
        # L'appelant ne DÉCLARE que ce qu'il a vu : la valeur retenue en colonne
        # est arbitrée côté repository (`reconcile_spotify_streams`).
        self.streams_writes.append((track_id, streams, kw.get("daily_streams"), updated_at))
        self.streams_kwargs.append({"source": source, **kw})
        return True

    def record_track_edition(self, track_id, label, **champs):
        self.editions.append((track_id, label, champs.get("spotify_id")))
        return True

    def forget_spotify_streams_observation(self, track_id, source):
        self.oublis.append((track_id, source))
        return True

    def update_track_spotify_id(self, track_id, spotify_id):
        self.track_spotify_ids.append((track_id, spotify_id))
        return True

    def update_artist_spotify_id(self, artist_id, spotify_id):
        self.artist_spotify_id = spotify_id
        return True

    def update_artist_kworb_totals(self, artist_id, **kwargs):
        self.totals = kwargs
        return True

    #: `{titre d'album: projet}` : deux titres d'un même projet se somment.
    projets: dict = {}
    #: `{projet: {fiche: {streams, daily}}}`, les pistes chiffrées de ses disques.
    pistes: dict = {}

    def projet_d_album(self, artist_id, titre, spotify_album_ids=None):
        return self.projets.get(titre)

    def compteurs_du_projet(self, projet_id):
        return self.pistes.get(projet_id, {})

    def upsert_album(self, artist_id, titre, streams, daily, **kwargs):
        self.album_writes.append((titre, streams, daily, kwargs))
        return True

    def record_variant_streams(
        self, track_id, spotify_id, streams, daily, seen_at, label=None, variant_track_id=None
    ):
        self.variant_writes.append((track_id, spotify_id, streams, daily, label))
        self.variant_fiches.append((track_id, spotify_id, variant_track_id))
        return True


class _Scraper:
    absente = False

    def __init__(self, songs=None, albums=None):
        self._songs = songs
        self._albums = albums or {"entries": [], "last_updated": None}
        self.songs_calls = []

    def scrape_songs(self, spotify_id):
        self.songs_calls.append(spotify_id)
        return self._songs(spotify_id) if callable(self._songs) else self._songs

    def scrape_albums(self, spotify_id):
        return self._albums


def _page(entries, nom="Jul", maj=None, summary=None):
    return {
        "artist_name": nom,
        "entries": entries,
        "last_updated": maj or datetime(2026, 9, 1),
        "summary": summary,
    }


@pytest.fixture(autouse=True)
def _memoire_isolee(tmp_path, monkeypatch):
    """Neutralise la mémoire des décisions (elle vit dans data/kworb_links)."""

    class _Vide:
        def load(self, artist_name):
            return {"confirmed": {}, "rejected": []}

    monkeypatch.setattr("src.utils.kworb_links_manager.KworbLinksManager", _Vide)
    return _Vide


# ─────────────────────────────────────────────────────── briques de décision


class TestNomsCorrespondent:
    @pytest.mark.parametrize(
        ("page", "artiste"),
        [("Jul", "Jul"), ("JUL", "jul"), ("Jul", "Jul & SCH"), ("Angele", "Angèle")],
    )
    def test_correspondances(self, page, artiste):
        assert _names_match(page, artiste) is True

    @pytest.mark.parametrize(
        ("page", "artiste"),
        [("Limsa d'Aulnay", "Isha"), (None, "Jul"), ("", "Jul"), ("Jul", "")],
    )
    def test_non_correspondances(self, page, artiste):
        assert _names_match(page, artiste) is False

    @pytest.mark.parametrize(
        ("page", "artiste"),
        [
            ("Damso", "Diam’s"),
            ("Sting", "Swing"),
            ("AISHA", "Isha"),
            ("Medeline", "Médine"),
            ("Jazzy Jazz", "Jazzy Bazz"),
            ("SDRM", "SDM"),
        ],
    )
    def test_un_nom_voisin_n_est_pas_le_notre(self, page, artiste):
        """CORRECTIFS 1.14 (2026-10-09) : le repli difflib ≥ 0,8 acceptait ces
        noms (mesuré sur 17 035 noms en base) — retiré, Kworb affiche le nom
        Spotify exact."""
        assert _names_match(page, artiste) is False

    @pytest.mark.parametrize(
        "page",
        [
            "Coline Schneider",
            "Sébastien Tedeschi",
            "Vicky Schoukroun",
            "Salomé Fleischmann",
            "ScHoolboy Q",
        ],
    )
    def test_un_inconnu_dont_le_nom_contient_le_notre_est_refuse(self, page):
        """CORRIGÉ le 2026-09-04. « sch » est une sous-chaîne de tous ces noms
        sans y être un mot. C'est le garde-fou d'identité du passage Kworb : un
        faux positif fait écrire le catalogue de streams d'un INCONNU sur notre
        artiste. Mesuré sur les 2 515 noms réellement croisés en base : 18 pages
        acceptées à tort avant, 4 après — toutes légitimes."""
        assert _names_match(page, "SCH") is False

    def test_misha_nest_pas_isha(self):
        assert _names_match("Misha Van Der Werf", "Isha") is False

    @pytest.mark.parametrize(
        ("page", "artiste"),
        [("Isha (7)", "Isha"), ("Sch (5)", "SCH"), ("Booba (2)", "Booba"), ("PLK", "PLK (5)")],
    )
    def test_suffixe_de_desambiguisation_genius_conserve(self, page, artiste):
        """Ce que le correctif devait épargner : « Isha (7) » reste notre Isha."""
        assert _names_match(page, artiste) is True


class TestHomonymes:
    """Deux morceaux au même titre : c'est l'artiste crédité qui départage."""

    def test_un_seul_candidat_compatible(self):
        souffrance = _track(1, "MEILLEUR", feat=True, primary="Souffrance")
        goldee = _track(2, "Meilleur", feat=True, primary="Goldee Money")
        gagnant = _resolve_homonym([souffrance, goldee], "Jul", {"souffrance"})
        assert gagnant is souffrance

    def test_artiste_principal_par_defaut(self):
        """Un morceau NON-feat appartient à l'artiste courant."""
        propre = _track(1, "Titre")
        autre = _track(2, "Titre", feat=True, primary="Quelqu'un")
        assert _resolve_homonym([propre, autre], "Jul", {"jul"}) is propre

    def test_aucun_credit_exploitable(self):
        """Page embed muette → on ne devine pas."""
        assert _resolve_homonym([_track(1, "T"), _track(2, "T")], "Jul", set()) is None

    def test_aucun_candidat_compatible(self):
        cands = [
            _track(1, "T", feat=True, primary="Alpha Wann"),
            _track(2, "T", feat=True, primary="Bekar"),
        ]
        assert _resolve_homonym(cands, "Jul", {"dinos"}) is None

    def test_le_premier_credite_est_l_artiste_principal(self):
        """Kanye « Forever » (e36) : Drake, Lil Wayne et ¥$ sont tous crédités par
        Spotify — le PREMIER crédité (Drake) désigne le morceau."""
        drake = _track(1, "Forever", feat=True, primary="Drake")
        wayne = _track(2, "Forever", feat=True, primary="Lil Wayne")
        credites = {"drake", "kanye west", "lil wayne", "eminem"}
        assert _resolve_homonym([drake, wayne], "Kanye West", credites, "drake") is drake

    def test_une_fiche_sortie_l_emporte_sur_un_leak(self):
        """Kanye « Famous » : TLOP contre une page sans album, inédite."""
        tlop = _track(1, "Famous", spotify_id="SP", album="The Life of Pablo")
        leak = _track(2, "Famous")
        leak.unreleased = True
        assert _resolve_homonym([tlop, leak], "Kanye West", {"kanye west"}, "kanye west") is tlop

    def test_deux_candidats_compatibles_abstention(self):
        """Ambiguïté non levée : ne rien écrire plutôt qu'écrire au hasard."""
        cands = [_track(1, "T"), _track(2, "T")]
        assert _resolve_homonym(cands, "Jul", {"jul"}) is None

    def test_correspondance_par_inclusion(self):
        """« Jul » doit matcher un crédit « Jul & SCH »."""
        cible = _track(1, "T", feat=True, primary="Jul")
        autre = _track(2, "T", feat=True, primary="Ninho")
        assert _resolve_homonym([cible, autre], "X", {"jul and sch"}) is cible

    def test_sous_chaine_nue_ne_departage_plus(self):
        """CORRIGÉ le 2026-09-04 : l'inclusion ne compte qu'en MOTS ENTIERS.
        « IAM » est contenu dans « WILLIAMS » mais n'y est pas un mot — le crédit
        d'un homonyme faisait donc élire le mauvais morceau, et lui attribuait
        les streams. Abstention désormais, ce qui est le comportement voulu :
        ne rien écrire vaut mieux qu'écrire au hasard."""
        iam = _track(1, "T", feat=True, primary="IAM")
        autre = _track(2, "T", feat=True, primary="Ninho")
        assert _resolve_homonym([iam, autre], "X", {"williams"}) is None

    def test_le_vrai_iam_est_toujours_reconnu(self):
        iam = _track(1, "T", feat=True, primary="IAM")
        autre = _track(2, "T", feat=True, primary="Ninho")
        assert _resolve_homonym([iam, autre], "X", {"iam akhenaton"}) is iam


class TestRapprochementFlou:
    def test_coquille_rapprochee(self):
        tracks = [_track(1, "Rythm is love"), _track(2, "Complètement autre chose")]
        trouve, score = _fuzzy_unique("Rhythm is love", tracks)
        assert trouve.id == 1
        assert score >= 0.87

    def test_aucun_candidat(self):
        assert _fuzzy_unique("Inconnu", [_track(1, "Rien à voir")]) == (None, 0.0)

    def test_deux_candidats_abstention(self):
        """Garde-fou anti-fusion : deux variantes proches → on ne choisit pas."""
        tracks = [_track(1, "My Love"), _track(2, "My Lovee")]
        assert _fuzzy_unique("My Lovee", tracks) == (None, 0.0)

    def test_descripteurs_de_version_non_strippes(self):
        """Le studio et l'acoustique sont deux morceaux : les fusionner
        additionnerait leurs streams sur un seul."""
        tracks = [_track(1, "Titre"), _track(2, "Titre - Acoustic")]
        trouve, _ = _fuzzy_unique("Titre", tracks)
        assert trouve is None or trouve.id == 1

    def test_le_suffixe_live_commun_ne_fait_pas_la_ressemblance(self):
        """Audit du 2026-11-18, Suprême NTM : deux lives d'un même concert ne
        se ressemblent que par leur suffixe — le morceau, lui, diffère."""
        paires = [
            (
                "IV My People - Live au Zénith de Paris 1998",
                "That's My People (Live au Zénith de Paris 1998)",
            ),
            (
                "Come Again - Live à l'AccorHotels Arena 2019",
                "C'est clair (Live à l'AccorHotels Arena 2019)",
            ),
            (
                "Intro - Live à l'AccorHotels Arena 2019",
                "Police (Live à l'AccorHotels Arena 2019)",
            ),
        ]
        for kworb, base in paires:
            assert _fuzzy_unique(kworb, [_track(1, base)]) == (None, 0.0), kworb

    def test_le_meme_live_reste_rapproche(self):
        fiche = _track(1, "Rythm is love (Live au Zénith de Paris 1998)")
        assert _fuzzy_unique("Rhythm is love - Live au Zénith de Paris 1998", [fiche])[0] is fiche

    def test_liste_vide(self):
        assert _fuzzy_unique("Titre", []) == (None, 0.0)

    def test_seuil_ajustable(self):
        tracks = [_track(1, "Quelque chose de different")]
        assert _fuzzy_unique("Quelque chose", tracks) == (None, 0.0)
        trouve, _ = _fuzzy_unique("Quelque chose", tracks, threshold=0.5)
        assert trouve.id == 1


class TestSuggestions:
    def test_candidat_dans_la_bande_incertaine(self):
        tracks = [_track(1, "Matrix (Intro)"), _track(2, "Rien de comparable ici")]
        cand, score = _best_candidate("Matrix", tracks)
        assert cand.id == 1
        assert 0.55 <= score < 0.87

    def test_trop_ressemblant_laisse_au_flou(self):
        """≥ 0,87 : c'est le niveau 3 (écriture directe) qui s'en occupe, pas
        une suggestion — sinon on demanderait confirmation pour rien."""
        assert _best_candidate("Matrix", [_track(1, "Matrix")]) == (None, 0.0)

    def test_trop_different_ignore(self):
        assert _best_candidate("Matrix", [_track(1, "Absolument rien à voir")]) == (None, 0.0)

    def test_deux_candidats_serres_abstention(self):
        """Écart < 0,08 avec le deuxième : proposer l'un plutôt que l'autre
        serait arbitraire."""
        tracks = [_track(1, "Matrix Intro"), _track(2, "Matrix Outro")]
        assert _best_candidate("Matrix", tracks) == (None, 0.0)

    def test_liste_vide(self):
        assert _best_candidate("Matrix", []) == (None, 0.0)


# ─────────────────────────────────────────────────────── chaîne complète


class TestNiveauxDeRapprochement:
    def _run(self, tracks, entries, **kw):
        dm = _DataManager(tracks)
        scraper = _Scraper(songs=_page(entries))
        res = update_kworb_streams(_Artist(), dm, scraper=scraper, **kw)
        return res, dm

    def test_niveau_1_par_spotify_id(self):
        """L'ID prime sur le titre : c'est la seule clé sans ambiguïté."""
        t = _track(1, "Titre en base", spotify_id="SP1")
        res, dm = self._run([t], [_entry("Titre Kworb Différent", 5000, 50, "SP1")])
        assert res["matched_by_id"] == 1
        assert dm.streams_writes == [(1, 5000, 50, datetime(2026, 9, 1))]

    def test_niveau_2_par_titre_unique(self):
        t = _track(1, "Bande organisée")
        res, dm = self._run([t], [_entry("bande organisee", 3000)])
        assert res["matched_by_title"] == 1
        assert dm.streams_writes[0][1] == 3000

    def test_niveau_2_titre_ambigu_sans_id_passe(self):
        """Homonymes sans spotify_id sur la ligne Kworb : rien à départager."""
        tracks = [_track(1, "Meilleur"), _track(2, "MEILLEUR")]
        res, dm = self._run(tracks, [_entry("Meilleur")])
        assert res["unmatched"] == 1
        assert dm.streams_writes == []

    def test_niveau_3_flou(self):
        t = _track(1, "Rythm is love")
        res, _ = self._run([t], [_entry("Rhythm is love")])
        assert res["matched_by_fuzzy"] == 1
        assert res["fuzzy_matched"][0][0] == "Rhythm is love"

    def test_niveau_4_suggestion_non_ecrite(self):
        """Une suggestion attend l'utilisateur : ni écrite, ni comptée
        « non matchée » (elle n'est pas un échec, juste en attente).
        (« Matrix » / « Matrix (Intro) » se rapproche désormais par sous-titre :
        l'exemple est un rapprochement flou.)"""
        t = _track(1, "Le Temps Passe")
        res, dm = self._run([t], [_entry("Le Temps", 900, 9)])
        assert res["unmatched"] == 0
        assert dm.streams_writes == []
        assert res["suggestions"] == [
            {
                "kworb_title": "Le Temps",
                "streams": 900,
                "daily": 9,
                "track_id": 1,
                "db_title": "Le Temps Passe",
                "score": pytest.approx(res["suggestions"][0]["score"]),
            }
        ]

    def test_aucun_rapprochement(self):
        res, dm = self._run([_track(1, "Un titre")], [_entry("Absolument rien à voir")])
        assert res["unmatched"] == 1
        assert res["unmatched_titles"] == ["Absolument rien à voir"]
        assert dm.streams_writes == []

    def test_non_matches_tries_par_streams(self):
        """La GUI affiche les plus gros écarts d'abord : c'est là qu'est l'enjeu."""
        res, _ = self._run(
            [_track(1, "Un titre")],
            [_entry("Zzz inconnu un", 100), _entry("Zzz inconnu deux", 9000)],
        )
        assert [s for _, s in res["unmatched_details"]] == [9000, 100]


class TestFlouConfirme:
    """Kanye « Don't Like.1 » (Kworb, apostrophe droite) / la fiche « Don’t
    Like.1 » : rapprochés à 100 %, même durée, confirmés à la main le
    2026-10-31 — un flou à 100 % que la durée de l'ID confirme n'est plus
    soumis. « New God Flow.1 » : l'ID de la ligne est REFUSÉ sur la fiche, le
    cas reste au panneau."""

    def _run(self, track, entry, lire):
        dm = _DataManager([track])
        scraper = _Scraper(songs=_page([entry]))
        return update_kworb_streams(_Artist(), dm, scraper=scraper, lire_identite=lire), dm

    def _fiche(self):
        t = _track(1, "Don’t Like.1", spotify_id="FICHE")
        t.duration = 216
        return t

    def _codes(self, res):
        return [c["detecteur"] for c in res["a_trancher"]]

    def test_meme_titre_meme_duree_confirme(self):
        entree = _entry("Don't Like.1", 5000, 50, "KWORB")
        res, dm = self._run(self._fiche(), entree, lambda sid: {"duration": 217})
        assert res["flous_confirmes"] == [("Don't Like.1", "Don’t Like.1")]
        assert "kworb_flou" not in self._codes(res)
        assert dm.streams_writes[0][:2] == (1, 5000)

    def test_la_duree_se_lit_dans_le_brut(self):
        from src.persistence import brut

        corps = load_fixture("spotify_embed/track.html").encode("utf-8")  # 244 s
        brut.consigner("spotify_embed", "https://open.spotify.com/embed/track/KWORB", 200, corps)
        t = self._fiche()
        t.duration = 245
        res, _ = self._run(t, _entry("Don't Like.1", 5000, 50, "KWORB"), lambda sid: None)
        assert res["flous_confirmes"] and "kworb_flou" not in self._codes(res)

    def test_id_refuse_jamais_confirme(self, monkeypatch):
        from src.utils import corrections_fiches

        monkeypatch.setattr(corrections_fiches, "ids_refuses", lambda track: {"KWORB"})
        res, _ = self._run(
            self._fiche(), _entry("Don't Like.1", 5000, 50, "KWORB"), lambda s: {"duration": 216}
        )
        assert res["flous_confirmes"] == [] and "kworb_flou" in self._codes(res)

    @pytest.mark.parametrize("duree", [None, 222])
    def test_sans_duree_qui_tranche_le_cas_reste(self, duree):
        """Une coquille sans durée de l'ID, ou à 3-10 s de la fiche : rien n'est
        prouvé."""
        t = _track(1, "Gangbangn 101", spotify_id="FICHE")
        t.duration = 216
        res, _ = self._run(
            t, _entry("Gangbangin' 101", 5000, 50, "KWORB"), lambda s: {"duration": duree}
        )
        assert res["flous_confirmes"] == [] and "kworb_flou" in self._codes(res)

    @pytest.mark.parametrize("duree", [None, 222])
    def test_le_titre_de_la_fiche_ecrit_autrement_est_confirme(self, duree):
        """Sniper « J' te parle » (273 / 270 s) : titres équivalents, aucune
        durée qui contredit, rien à soumettre (2026-11-06)."""
        t = _track(1, "J’te parle", spotify_id="FICHE")
        t.duration = 216
        res, dm = self._run(
            t, _entry("J' te parle", 5000, 50, "KWORB"), lambda s: {"duration": duree}
        )
        assert res["flous_confirmes"] == [("J' te parle", "J’te parle")]
        assert "kworb_flou" not in self._codes(res) and dm.streams_writes[0][:2] == (1, 5000)

    def test_une_autre_duree_reste_a_l_humain(self):
        """Même titre écrit autrement, 40 s d'écart, sans lettre masquée : rien
        ne dit que c'est une édition du même enregistrement."""
        t = _track(1, "J’te parle", spotify_id="FICHE")
        t.duration = 270
        res, _ = self._run(t, _entry("J' te parle", 5000, 50, "KWORB"), lambda s: {"duration": 230})
        assert res["flous_confirmes"] == [] and "kworb_flou" in self._codes(res)

    def test_une_edition_censuree_se_somme_malgre_sa_duree(self):
        """Eminem « Just Don't Give a F** » (227 / 242 s) : édition de support,
        comme un « Bonus Track » (décision utilisateur 2026-11-06)."""
        t = _track(1, "Just Don’t Give a Fuck", spotify_id="FICHE")
        t.duration = 242
        res, dm = self._run(
            t, _entry("Just Don't Give a F**", 5000, 50, "KWORB"), lambda s: {"duration": 227}
        )
        assert res["flous_confirmes"] == [("Just Don't Give a F**", "Just Don’t Give a Fuck")]
        assert "kworb_flou" not in self._codes(res) and dm.streams_writes[0][:2] == (1, 5000)

    def test_une_edition_censuree_a_l_id_refuse_reste_exclue(self, monkeypatch):
        from src.utils import corrections_fiches

        monkeypatch.setattr(corrections_fiches, "ids_refuses", lambda track: {"KWORB"})
        t = _track(1, "Just Don’t Give a Fuck", spotify_id="FICHE")
        t.duration = 242
        res, _ = self._run(
            t, _entry("Just Don't Give a F**", 5000, 50, "KWORB"), lambda s: {"duration": 227}
        )
        assert res["flous_confirmes"] == [] and "kworb_flou" in self._codes(res)

    def test_un_id_refuse_n_est_pas_confirme_par_le_titre(self, monkeypatch):
        from src.utils import corrections_fiches

        monkeypatch.setattr(corrections_fiches, "ids_refuses", lambda track: {"KWORB"})
        t = _track(1, "J’te parle", spotify_id="FICHE")
        t.duration = 216
        res, _ = self._run(t, _entry("J' te parle", 5000, 50, "KWORB"), lambda s: {"duration": 216})
        assert res["flous_confirmes"] == [] and "kworb_flou" in self._codes(res)

    def test_une_coquille_a_la_meme_duree_est_confirmee(self):
        """The Game « Gangbangin' 101 » / la fiche « Gangbangn 101 », 243 s des
        deux côtés (2026-11-03) : la durée de l'ID prouve ce que le titre
        laisse deviner."""
        t = _track(1, "Gangbangn 101")
        t.duration = 243
        res, dm = self._run(
            t, _entry("Gangbangin' 101", 900, spotify_id="K"), lambda s: {"duration": 243}
        )
        assert res["flous_confirmes"] == [("Gangbangin' 101", "Gangbangn 101")]
        assert "kworb_flou" not in self._codes(res)
        assert dm.streams_writes[0][:2] == (1, 900)

    def test_une_autre_duree_n_est_pas_la_fiche(self):
        """The Game « Celebration L.A. » (318 s) n'est pas la fiche « Celebration »
        (289 s, cinq catalogues) : ni streams, ni signalement ; la ligne reste
        sans fiche (« Kworb : introuvable en base »)."""
        t = _track(1, "Celebration")
        t.duration = 289
        entree = _entry("Celebration L.A. (feat. Bone Thugs & Harmony)", spotify_id="K")
        res, dm = self._run(t, entree, lambda s: {"duration": 318})
        assert dm.streams_writes == [] and "kworb_flou" not in self._codes(res)
        assert res["unmatched_titles"] == [entree["title"]]

    def test_un_titre_equivalent_a_une_autre_duree_reste_a_l_humain(self):
        """Une autre édition du même morceau, peut-être (hors graphie censurée,
        sommée : `test_une_edition_censuree_se_somme_malgre_sa_duree`)."""
        t = _track(1, "Y’a pas de mérite")
        t.duration = 247
        entree = _entry("Y a pas de mérite", spotify_id="K")
        res, dm = self._run(t, entree, lambda s: {"duration": 200})
        assert "kworb_flou" in self._codes(res) and dm.streams_writes

    def test_une_decision_memorisee_rattache_quand_meme(self, monkeypatch):
        """Une confirmation humaine passe avant la règle : elle la défait."""
        from src.utils.title_matching import normalize_title

        class _Memoire:
            def load(self, artist_name):
                return {"confirmed": {normalize_title("Don't Like"): 1}, "rejected": []}

        monkeypatch.setattr("src.utils.kworb_links_manager.KworbLinksManager", _Memoire)
        _, dm = self._run(
            self._fiche(), _entry("Don't Like.1", 5000, 50, "KWORB"), lambda s: {"duration": 230}
        )
        assert dm.streams_writes[0][:2] == (1, 5000)


class TestTitreEquivalent:
    """2026-11-06 : une ligne au titre de la fiche sous une autre graphie, que le
    flou ne voit pas (« Airplanes, Pt. II » : « un numéro de plus », 86 %), n'est
    plus soumise — sauf durée qui la dément, homonymes, ID refusé ou rejet."""

    def _run(self, tracks, entry, lire=lambda sid: None, memoire=None, monkeypatch=None):
        if memoire is not None:
            from src.utils import kworb_links_manager

            monkeypatch.setattr(
                kworb_links_manager.KworbLinksManager, "load", lambda self, nom: memoire
            )
        dm = _DataManager(tracks)
        scraper = _Scraper(songs=_page([entry]))
        return update_kworb_streams(_Artist(), dm, scraper=scraper, lire_identite=lire), dm

    @pytest.mark.parametrize(
        ("kworb", "fiche"),
        [
            ("Airplanes, Pt. II (feat. Eminem & Hayley Williams of Paramore)", "Airplanes, Pt. 2"),
            ("Love The Way You Lie (Part II) - Pt. 2", "Love the Way You Lie, Pt. II"),
            ("F*ck a B*tch (feat. Nipsey Hussle)", "Fuck a Bitch"),
        ],
    )
    def test_rattachee_sans_rien_soumettre(self, kworb, fiche):
        t = _track(1, fiche)
        t.duration = 224
        res, dm = self._run([t], _entry(kworb, 900, spotify_id="K"), lambda s: {"duration": 228})
        assert dm.streams_writes[0][:2] == (1, 900)
        assert res["suggestions"] == [] and res["flous_confirmes"] == [(kworb, fiche)]

    def test_une_edition_censuree_hors_du_flou_se_somme(self):
        t = _track(1, "Fuck a Bitch")
        t.duration = 224
        res, dm = self._run(
            [t], _entry("F*ck a B*tch (feat. X)", 900, spotify_id="K"), lambda s: {"duration": 180}
        )
        assert dm.streams_writes[0][:2] == (1, 900) and res["suggestions"] == []

    def test_une_autre_duree_reste_proposee(self):
        t = _track(1, "Airplanes, Pt. 2")
        t.duration = 319
        res, dm = self._run(
            [t],
            _entry("Airplanes, Pt. II (feat. X)", 900, spotify_id="K"),
            lambda s: {"duration": 200},
        )
        assert dm.streams_writes == [] and len(res["suggestions"]) == 1

    def test_deux_fiches_equivalentes_restent_proposees(self):
        res, dm = self._run(
            [_track(1, "Airplanes, Pt. 2"), _track(2, "Airplanes Pt 2")],
            _entry("Airplanes, Pt. II", 900, spotify_id="K"),
        )
        assert dm.streams_writes == []

    def test_une_autre_partie_ne_passe_pas(self):
        res, dm = self._run(
            [_track(1, "Airplanes, Pt. 1")], _entry("Airplanes, Pt. II", 900, spotify_id="K")
        )
        assert dm.streams_writes == []

    def test_un_rejet_passe_avant(self, monkeypatch):
        memoire = {"confirmed": {}, "rejected": ["airplanes pt ii"], "decisions": {}}
        _, dm = self._run(
            [_track(1, "Airplanes, Pt. 2")],
            _entry("Airplanes, Pt. II", 900, spotify_id="K"),
            memoire=memoire,
            monkeypatch=monkeypatch,
        )
        assert dm.streams_writes == []


class TestMemeMorceauParLaDuree:
    """« Kworb : même morceau ? » (titre proche, 55-87 %) : la durée de l'ID
    de la ligne répond quand elle le peut (panneau de The Game, 2026-11-03 :
    « DRAKE with the BRAIDS - Interlude » à 84 s comme la fiche ; « Better » à
    336 s contre 132 s pour la fiche « Gutter »)."""

    def _run(self, fiche, entree, duree, memoire=None, monkeypatch=None):
        if memoire is not None:

            class _Memoire:
                def load(self, artist_name):
                    return memoire

            monkeypatch.setattr("src.utils.kworb_links_manager.KworbLinksManager", _Memoire)
        dm = _DataManager([fiche])
        scraper = _Scraper(songs=_page([entree]))
        res = update_kworb_streams(
            _Artist(), dm, scraper=scraper, lire_identite=lambda sid: {"duration": duree}
        )
        return res, dm

    def _fiche(self, titre="Le Temps Passe", duree=200):
        t = _track(1, titre)
        t.duration = duree
        return t

    def test_meme_duree_rattachee(self):
        res, dm = self._run(self._fiche(), _entry("Le Temps", 900, spotify_id="K"), 201)
        assert res["suggestions"] == []
        assert dm.streams_writes[0][:2] == (1, 900)
        assert res["flous_confirmes"] == [("Le Temps", "Le Temps Passe")]

    def test_autre_duree_pas_la_fiche(self):
        res, dm = self._run(self._fiche(), _entry("Le Temps", 900, spotify_id="K"), 336)
        assert res["suggestions"] == [] and dm.streams_writes == []
        assert res["unmatched_titles"] == ["Le Temps"]

    @pytest.mark.parametrize("duree", [None, 206])
    def test_sans_duree_qui_tranche_la_question_reste(self, duree):
        res, dm = self._run(self._fiche(), _entry("Le Temps", 900, spotify_id="K"), duree)
        assert len(res["suggestions"]) == 1 and dm.streams_writes == []

    def test_meme_duree_mais_autre_version_reste(self):
        """MC Solaar « Lost Horse » (258 s) / la fiche « Lost Horse (Remix) »
        (258 s) : rejeté à la main — une autre version n'est pas confirmée."""
        res, dm = self._run(
            self._fiche("Lost Horse (Remix)", 258), _entry("Lost Horse", spotify_id="K"), 258
        )
        assert dm.streams_writes == [] and res["flous_confirmes"] == []

    @pytest.mark.parametrize(
        "titre_kworb, titre_fiche",
        [
            ("Le Temps - Radio Edit", "Le Temps Passe"),
            # Kid Cudi, confirmé à la main (225 s / 365 s) : même remix, monté.
            ("Memories - F*** Me I'm Famous ! Remix Edit", "Memories [F*** Me I’m Famous ! Remix]"),
        ],
    )
    def test_une_edition_n_est_pas_dementie_par_sa_duree(self, titre_kworb, titre_fiche):
        from src.utils.update_kworb import duree_de_la_ligne

        fiche = self._fiche(titre_fiche, 365)
        entree = _entry(titre_kworb, spotify_id="K")
        assert duree_de_la_ligne(entree, fiche, lambda sid: {"duration": 225}) is None

    def test_id_refuse_jamais_confirme(self, monkeypatch):
        from src.utils import corrections_fiches

        monkeypatch.setattr(corrections_fiches, "ids_refuses", lambda track: {"K"})
        res, dm = self._run(self._fiche(), _entry("Le Temps", 900, spotify_id="K"), 200)
        assert dm.streams_writes == [] and len(res["suggestions"]) == 1

    def test_confirme_a_la_main_malgre_une_autre_duree(self, monkeypatch):
        """La décision humaine passe avant la règle : elle la défait."""
        memoire = {"confirmed": {"le temps": 1}, "rejected": []}
        _, dm = self._run(
            self._fiche(), _entry("Le Temps", 900, spotify_id="K"), 336, memoire, monkeypatch
        )
        assert dm.streams_writes[0][:2] == (1, 900)

    def test_rejete_a_la_main_malgre_la_meme_duree(self, monkeypatch):
        memoire = {"confirmed": {}, "rejected": ["le temps"]}
        res, dm = self._run(
            self._fiche(), _entry("Le Temps", 900, spotify_id="K"), 200, memoire, monkeypatch
        )
        assert dm.streams_writes == [] and res["suggestions"] == []


class TestDecisionsMemorisees:
    def _run_avec_memoire(self, monkeypatch, memoire, tracks, entries):
        class _Memoire:
            def load(self, artist_name):
                return memoire

        monkeypatch.setattr("src.utils.kworb_links_manager.KworbLinksManager", _Memoire)
        dm = _DataManager(tracks)
        res = update_kworb_streams(_Artist(), dm, scraper=_Scraper(songs=_page(entries)))
        return res, dm

    def test_confirmation_appliquee_sans_redemander(self, monkeypatch):
        memoire = {"confirmed": {"matrix": 1}, "rejected": []}
        res, dm = self._run_avec_memoire(
            monkeypatch, memoire, [_track(1, "Matrix (Intro)")], [_entry("Matrix", 900)]
        )
        assert res["suggestions"] == []
        assert dm.streams_writes == [(1, 900, 10, datetime(2026, 9, 1))]

    def test_rejet_reste_silencieux(self, monkeypatch):
        """Rejeté une fois = plus jamais proposé, et pas signalé non plus."""
        memoire = {"confirmed": {}, "rejected": ["matrix"]}
        res, dm = self._run_avec_memoire(
            monkeypatch, memoire, [_track(1, "Matrix (Intro)")], [_entry("Matrix")]
        )
        assert res["suggestions"] == []
        assert res["unmatched"] == 1
        assert dm.streams_writes == []

    def test_confirmation_sur_un_morceau_disparu(self, monkeypatch):
        """Le morceau confirmé a été supprimé depuis : on ne plante pas."""
        memoire = {"confirmed": {"matrix": 999}, "rejected": []}
        res, dm = self._run_avec_memoire(
            monkeypatch, memoire, [_track(1, "Autre chose entièrement")], [_entry("Matrix")]
        )
        assert dm.streams_writes == []
        assert res["unmatched"] == 1

    def test_memoire_illisible(self, monkeypatch):
        class _Casse:
            def load(self, artist_name):
                raise OSError("fichier illisible")

        monkeypatch.setattr("src.utils.kworb_links_manager.KworbLinksManager", _Casse)
        dm = _DataManager([_track(1, "Bande organisée")])
        res = update_kworb_streams(
            _Artist(), dm, scraper=_Scraper(songs=_page([_entry("bande organisee")]))
        )
        assert res["matched"] == 1  # le rapprochement direct fonctionne quand même


class TestAgregationEtBackfill:
    def test_plusieurs_lignes_kworb_sommees(self):
        """Un morceau sorti en single puis en album a deux lignes Kworb : leurs
        streams s'ADDITIONNENT, ils ne s'écrasent pas."""
        dm = _DataManager([_track(1, "Titre")])
        res = update_kworb_streams(
            _Artist(),
            dm,
            scraper=_Scraper(songs=_page([_entry("Titre", 1000, 10), _entry("Titre", 500, 5)])),
        )
        assert dm.streams_writes == [(1, 1500, 15, datetime(2026, 9, 1))]
        assert res["matched"] == 2  # deux lignes matchées, une seule écriture

    def test_le_comptage_n_ecrit_plus_d_id(self):
        """② de l'étape Identité (2026-09-28) : les streams vont à la fiche
        rapprochée par titre, l'ID reste à poser par `relier_ids_kworb`."""
        dm = _DataManager([_track(1, "Titre")])
        res = update_kworb_streams(
            _Artist(), dm, scraper=_Scraper(songs=_page([_entry("Titre", spotify_id="SP9")]))
        )
        assert dm.track_spotify_ids == [] and res["matched"] == 1
        assert "spotify_ids_backfilled" not in res

    def test_l_etape_identite_pose_l_id(self):
        """Kworb donne l'URL du track : l'étape Identité en profite."""
        dm = _DataManager([_track(1, "Titre")])
        res = uk.relier_ids_kworb(
            _Artist(), dm, scraper=_Scraper(songs=_page([_entry("Titre", spotify_id="SP9")]))
        )
        assert dm.track_spotify_ids == [(1, "SP9")]
        assert res == {"ids_poses": 1, "editions": 0, "lignes": 1, "page": True}
        assert dm.streams_writes == []  # l'identité ne compte rien

    def test_le_rejeu_juge_chaque_ligne_sans_rien_ecrire(self):
        """`kworb <artiste>` (chantier E, 2026-10-13) : le verdict de chaque
        ligne, aucune écriture — ni ID, ni streams."""
        dm = _DataManager([_track(1, "Titre"), _track(2, "Autre", spotify_id="SPA")])
        page = _page(
            [
                _entry("Titre", spotify_id="SP9"),
                _entry("Autre", spotify_id="SPA"),
                _entry("Inconnue", spotify_id="SPX"),
            ]
        )
        lignes = uk.rapprochements(_Artist(), dm, scraper=_Scraper(songs=page))
        assert dm.track_spotify_ids == [] and dm.streams_writes == []
        par_titre = {x["titre"]: x for x in lignes}
        assert par_titre["Titre"]["fiche"] == {"id": 1, "titre": "Titre"}
        assert par_titre["Autre"]["via"] == "id"
        assert par_titre["Inconnue"]["fiche"] is None

    def test_le_rejeu_sans_page_rend_none(self):
        assert uk.rapprochements(_Artist(), _DataManager([]), scraper=_Scraper(songs=None)) is None

    def test_id_existant_jamais_ecrase(self):
        dm = _DataManager([_track(1, "Titre", spotify_id="DEJA")])
        uk.relier_ids_kworb(
            _Artist(), dm, scraper=_Scraper(songs=_page([_entry("Titre", spotify_id="SP9")]))
        )
        assert dm.track_spotify_ids == []

    def test_sans_id_d_artiste_rien_n_est_relie(self):
        dm = _DataManager([_track(1, "Titre")])
        artiste = _Artist()
        artiste.spotify_id = None
        res = uk.relier_ids_kworb(artiste, dm, scraper=_Scraper(songs=_page([_entry("Titre")])))
        assert res["page"] is False and dm.track_spotify_ids == []

    def test_totaux_artiste(self):
        dm = _DataManager([])
        summary = {
            "streams": {"total": 1_000_000, "as_lead": 800_000, "as_feature": 200_000},
            "daily": {"total": 5000},
        }
        update_kworb_streams(
            _Artist(),
            dm,
            scraper=_Scraper(songs=_page([_entry("Peu importe")], summary=summary)),
        )
        assert dm.totals["total"] == 1_000_000
        assert dm.totals["lead"] == 800_000
        assert dm.totals["feat"] == 200_000

    def test_pas_de_totaux_sans_recap(self):
        dm = _DataManager([])
        update_kworb_streams(_Artist(), dm, scraper=_Scraper(songs=_page([_entry("Peu importe")])))
        assert dm.totals is None

    def test_fraicheur_de_la_page_pas_maintenant(self):
        """La date vient du « Last updated » de Kworb : dater de now() ferait
        croire à une donnée fraîche alors que la page ne l'est peut-être pas."""
        dm = _DataManager([_track(1, "Titre")])
        page = _page([_entry("Titre")], maj=datetime(2020, 1, 15))
        update_kworb_streams(_Artist(), dm, scraper=_Scraper(songs=page))
        assert dm.streams_writes[0][3] == datetime(2020, 1, 15)


class TestAlbums:
    def _run(self, tracks, album_entries, song_entries=None):
        dm = _DataManager(tracks)
        scraper = _Scraper(
            # Au moins une entrée songs : une page vide est refusée par la
            # validation d'identité (cf. TestValidationDIdentite).
            songs=_page(song_entries or [_entry("Morceau quelconque")]),
            albums={"entries": album_entries, "last_updated": datetime(2026, 9, 1)},
        )
        return update_kworb_streams(_Artist(), dm, scraper=scraper), dm

    def test_album_propre_ecrit(self):
        tracks = [_track(1, "A", album="Mon Album"), _track(2, "B", album="Mon Album")]
        res, dm = self._run(
            tracks,
            [_entry("Mon Album", 50000, 500)],
            song_entries=[_entry("A", 30000, 300), _entry("B", 20000, 200)],
        )
        assert res["albums_updated"] == 1
        assert dm.album_writes[0][:3] == ("Mon Album", 50000, 500)

    def test_simple_apparition_ecartee(self):
        """Un seul morceau à nous sur l'album : ses streams sont déjà comptés au
        niveau du morceau, les compter en album ferait un doublon."""
        tracks = [_track(1, "A", album="Album d'un autre")]
        res, dm = self._run(tracks, [_entry("Album d'un autre", 50000)])
        assert res["albums_updated"] == 0
        assert res["albums_excluded"] == ["Album d'un autre"]
        assert dm.album_writes == []

    def test_projet_commun_conserve(self):
        """≥ 2 morceaux en base : c'est un vrai projet (type Bitume Caviar)."""
        tracks = [_track(1, "A", album="Bitume Caviar"), _track(2, "B", album="Bitume Caviar")]
        res, _ = self._run(
            tracks,
            [_entry("Bitume Caviar", 10)],
            song_entries=[_entry("A", 7, 1), _entry("B", 3, 1)],
        )
        assert res["albums_updated"] == 1

    def test_le_total_vient_des_MORCEAUX_pas_des_lignes_d_album(self):
        """CORRIGÉ le 2026-09-05. Kworb liste une ligne par édition, mais ses
        compteurs sont ceux de Spotify, **cumulés par ENREGISTREMENT** : une
        réédition ne repart pas de zéro, donc les deux lignes d'un album réédité
        portent les mêmes titres. Les sommer comptait deux fois les titres
        partagés — 99 206 484 sur « Bitume Caviar (vol.1) » au lieu de 50 342 979,
        la ligne de l'édition originale étant INTÉGRALEMENT constituée des titres
        que la réédition reprend.

        Le total se calcule donc sur les MORCEAUX, où chaque enregistrement
        n'apparaît qu'une fois. Les lignes d'album (ici 30 000 + 30 000 = 60 000)
        ne servent plus qu'à nommer le disque et collecter ses IDs d'édition."""
        tracks = [_track(1, "A", album="Mon Album"), _track(2, "B", album="Mon Album")]
        res, dm = self._run(
            tracks,
            [_entry("Mon Album", 30000, 300, "AL1"), _entry("mon album", 30000, 300, "AL2")],
            song_entries=[_entry("A", 30000, 300), _entry("B", 20000, 200)],
        )
        assert res["albums_updated"] == 1
        titre, streams, daily, kwargs = dm.album_writes[0]
        assert (streams, daily) == (50000, 500), "somme des MORCEAUX, pas des lignes d'album"
        assert kwargs["spotify_album_ids"] == "AL1,AL2", "les deux éditions restent tracées"

    def test_une_edition_ecartee_legue_son_identifiant(self):
        """« … (Bonus) » n'a aucun morceau propre en base : Kworb l'écartait, et
        son IDENTIFIANT d'édition se perdait avec elle. Le scrape Spotify ne
        pouvait alors plus atteindre cette édition pour totaliser le disque —
        constaté sur « DOM PERIGNON CRYING (Bonus) », dont l'album ressortait
        ~10 % sous son vrai total, sans que rien ne le signale."""
        tracks = [_track(1, "A", album="Mon Album"), _track(2, "B", album="Mon Album")]
        res, dm = self._run(
            tracks,
            [_entry("Mon Album", 100, 1, "AL1"), _entry("Mon Album (Bonus)", 50, 1, "AL2")],
            song_entries=[_entry("A", 30000, 300), _entry("B", 20000, 200)],
        )
        assert res["albums_updated"] == 1
        assert res["albums_excluded"] == [], "l'édition n'est plus un album à part"
        titre, streams, _, kwargs = dm.album_writes[0]
        assert titre == "Mon Album", "le titre de BASE, pas celui de l'édition"
        assert kwargs["spotify_album_ids"] == "AL1,AL2"
        assert streams == 50000, "toujours la somme des MORCEAUX, pas des lignes"

    def test_une_SUITE_reste_un_album_distinct(self):
        """Le pendant : « Mon Album 2 » n'est pas une édition de « Mon Album »."""
        tracks = [_track(1, "A", album="Mon Album"), _track(2, "B", album="Mon Album")]
        res, dm = self._run(
            tracks,
            [_entry("Mon Album", 100, 1, "AL1"), _entry("Mon Album 2", 50, 1, "AL2")],
            song_entries=[_entry("A", 30000, 300), _entry("B", 20000, 200)],
        )
        assert res["albums_updated"] == 1
        assert dm.album_writes[0][3]["spotify_album_ids"] == "AL1"

    def test_le_total_est_celui_des_pistes_du_projet(self):
        """Soprano, *Cosmopolitanie* : deux interludes seuls rangés sur ce titre
        faisaient le total, 702 363 pour ~170 M. Et deux pistes au compteur égal à
        l'unité sont le même enregistrement."""
        tracks = [
            _track(1, "Interlude 1", album="Cosmopolitanie"),
            _track(2, "Interlude 2", album="Cosmopolitanie"),
            _track(3, "Cosmo", album="Cosmopolitanie (Deluxe)"),
            _track(4, "Cosmo (Radio Edit)", album=None),
        ]
        dm = _DataManager(tracks)
        dm.projets = {"Cosmopolitanie": 7}
        dm.pistes = {
            7: {
                1: {"streams": 346_170, "daily": 10},
                2: {"streams": 356_193, "daily": None},
                3: {"streams": 160_000_000, "daily": 5},
                4: {"streams": 160_000_000, "daily": None},
            }
        }
        update_kworb_streams(
            _Artist(),
            dm,
            scraper=_Scraper(
                songs=_page([_entry("Interlude 1", 346_170, 10, "A")]),
                albums=_page([_entry("Cosmopolitanie", 9, 9, "ALB")]),
            ),
        )
        assert [w[:3] for w in dm.album_writes] == [("Cosmopolitanie", 160_702_363, 15)]

    def test_deux_titres_d_un_meme_projet_se_somment(self, monkeypatch):
        """« Stamina, » et « Stamina, memento » : des fiches disjointes, un projet ;
        écrits l'un après l'autre, le dernier effaçait l'autre (2026-11-25)."""
        monkeypatch.setattr(_DataManager, "projets", {"Stamina": 7, "Stamina memento": 7})
        tracks = [_track(i, n, album="Stamina") for i, n in ((1, "Alpha"), (2, "Bravo"))]
        tracks += [_track(i, n, album="Stamina memento") for i, n in ((3, "Charlie"), (4, "Delta"))]
        res, dm = self._run(
            tracks,
            [_entry("Stamina", 9, 1, "AL1"), _entry("Stamina memento", 9, 1, "AL2")],
            song_entries=[
                _entry("Alpha", 30000, 300),
                _entry("Bravo", 20000, 200),
                _entry("Charlie", 5000, 50),
                _entry("Delta", 1000, 10),
            ],
        )
        (ecrit,) = dm.album_writes
        assert ecrit[0:3] == ("Stamina", 56000, 560), ecrit
        assert set(ecrit[3]["spotify_album_ids"].split(",")) == {"AL1", "AL2"}

    def test_album_sans_morceau_chiffre_n_est_pas_remis_a_zero(self):
        """Aucun morceau de l'album n'a de compteur ce run : écrire 0 effacerait
        un total valide par une valeur qui n'en est pas une."""
        tracks = [_track(1, "A", album="Mon Album"), _track(2, "B", album="Mon Album")]
        res, dm = self._run(tracks, [_entry("Mon Album", 50000, 500)])
        assert res["albums_updated"] == 0
        assert dm.album_writes == []

    def test_aucun_album(self):
        res, dm = self._run([_track(1, "A")], [])
        assert res["albums_updated"] == 0
        assert dm.album_writes == []


class TestValidationDIdentite:
    def test_page_d_un_homonyme_refusee(self, monkeypatch):
        """Bug historique : l'ID d'Isha pointait vers Limsa d'Aulnay. Une page
        au mauvais nom ne doit RIEN écrire."""
        monkeypatch.setattr(uk, "_vote_artist_spotify_id", lambda *a, **k: None)
        dm = _DataManager([_track(1, "Titre")])
        scraper = _Scraper(songs=_page([_entry("Titre")], nom="Limsa d'Aulnay"))
        res = update_kworb_streams(_Artist(name="Isha"), dm, scraper=scraper)
        assert res["matched"] == 0
        assert dm.streams_writes == []
        assert res["artist_name"] is None

    def test_revote_corrige_l_identite(self, monkeypatch):
        monkeypatch.setattr(uk, "_vote_artist_spotify_id", lambda *a, **k: "BONID")
        pages = {
            "ART1": _page([_entry("Titre")], nom="Limsa d'Aulnay"),
            "BONID": _page([_entry("Titre", 700)], nom="Isha"),
        }
        # Le COMPTAGE ne revote plus (② 2026-09-28) : il s'arrête sans rien écrire…
        dm = _DataManager([_track(1, "Titre")])
        res = update_kworb_streams(
            _Artist(name="Isha"), dm, scraper=_Scraper(songs=lambda sid: pages.get(sid))
        )
        assert res["matched"] == 0 and dm.streams_writes == []
        assert dm.artist_spotify_id is None
        # … c'est l'étape Identité qui corrige l'ID d'artiste, puis relie.
        dm = _DataManager([_track(1, "Titre")])
        res = uk.relier_ids_kworb(
            _Artist(name="Isha"), dm, scraper=_Scraper(songs=lambda sid: pages.get(sid))
        )
        assert res["page"] is True and dm.artist_spotify_id == "BONID"

    def test_revote_infructueux_abandonne(self, monkeypatch):
        """Deuxième page toujours au mauvais nom : abandon, aucune écriture."""
        monkeypatch.setattr(uk, "_vote_artist_spotify_id", lambda *a, **k: "AUTRE")
        pages = {
            "ART1": _page([_entry("T")], nom="Limsa d'Aulnay"),
            "AUTRE": _page([_entry("T")], nom="Encore quelqu'un d'autre"),
        }
        dm = _DataManager([_track(1, "T")])
        res = update_kworb_streams(
            _Artist(name="Isha"), dm, scraper=_Scraper(songs=lambda sid: pages.get(sid))
        )
        assert res["matched"] == 0
        assert dm.streams_writes == []

    def test_page_sans_aucun_morceau_refusee(self, monkeypatch):
        """Une page qui ne liste RIEN est traitée comme non validée, au même
        titre qu'une page au mauvais nom : Kworb sert parfois une page vide pour
        un ID erroné, et l'accepter écrirait des totaux sans les morceaux."""
        monkeypatch.setattr(uk, "_vote_artist_spotify_id", lambda *a, **k: None)
        dm = _DataManager([_track(1, "T")])
        res = update_kworb_streams(_Artist(), dm, scraper=_Scraper(songs=_page([])))
        assert res["artist_name"] is None
        assert dm.totals is None

    def test_page_absente(self, monkeypatch):
        monkeypatch.setattr(uk, "_vote_artist_spotify_id", lambda *a, **k: None)
        dm = _DataManager([_track(1, "T")])
        res = update_kworb_streams(_Artist(), dm, scraper=_Scraper(songs=None))
        assert res["matched"] == 0

    def test_sans_id_artiste_le_comptage_ne_vote_pas(self, monkeypatch):
        """② (2026-09-28) : l'identité d'artiste se pose dans l'étape Identité."""
        votes = []
        monkeypatch.setattr(uk, "_vote_artist_spotify_id", lambda *a, **k: votes.append(1))
        dm = _DataManager([_track(1, "Titre")])
        scraper = _Scraper(songs=_page([_entry("Titre")]))
        res = update_kworb_streams(_Artist(spotify_id=None), dm, scraper=scraper)
        assert votes == [] and scraper.songs_calls == [] and res["matched"] == 0
        assert "Identité" in res["error"]

    def test_sans_id_artiste_et_vote_infructueux(self, monkeypatch):
        """Aucune identité fiable : on s'arrête avant même de scraper."""
        monkeypatch.setattr(uk, "_vote_artist_spotify_id", lambda *a, **k: None)
        dm = _DataManager([_track(1, "T")])
        scraper = _Scraper(songs=_page([_entry("T")]))
        res = update_kworb_streams(_Artist(spotify_id=None), dm, scraper=scraper)
        assert res["matched"] == 0
        assert scraper.songs_calls == []


class _EmbedScraper:
    """Faux scraper de pages embed Spotify (contexte + méthodes utilisées)."""

    instances = []

    def __init__(self, headless=True):
        self.closed = False
        self.votes = {}
        self.track_artists = {}
        self.by_name = None
        _EmbedScraper.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.closed = True
        return False

    def close(self):
        self.closed = True

    def get_artist_id_from_track(self, sid, expected_name=None):
        return self.votes.get(sid)

    def get_artist_spotify_id(self, name):
        return self.by_name

    def get_track_artists(self, spotify_id):
        return self.track_artists.get(spotify_id, [])


@pytest.fixture
def embed(monkeypatch):
    """Installe le faux scraper embed et rend une fabrique de configuration."""
    _EmbedScraper.instances = []
    config = {}

    def _fabrique(headless=True):
        s = _EmbedScraper(headless)
        s.votes = config.get("votes", {})
        s.by_name = config.get("by_name")
        s.track_artists = config.get("track_artists", {})
        return s

    monkeypatch.setattr("src.scrapers.spotify_id_scraper_v2.SpotifyIDScraper", _fabrique)
    return config


class TestVoteIdArtiste:
    """Garde-fou anti-Limsa : l'ID artiste est élu sur les NON-FEATS.

    Bug historique (JOURNAL 2026-07-02) : l'ID d'Isha pointait vers Limsa
    d'Aulnay parce que le vote était dominé par les pages de ses featurings.
    """

    def test_majorite_l_emporte(self, embed):
        embed["votes"] = {"S1": "BON", "S2": "BON", "S3": "MAUVAIS"}
        tracks = [_track(i, f"T{i}", spotify_id=f"S{i}") for i in (1, 2, 3)]
        assert uk._vote_artist_spotify_id(_Artist(), _DataManager(tracks)) == "BON"

    def test_une_seule_voix_suffit(self, embed):
        """Un seul morceau exploitable : sa page fait foi, faute de mieux."""
        embed["votes"] = {"S1": "SEUL"}
        tracks = [_track(1, "T1", spotify_id="S1")]
        assert uk._vote_artist_spotify_id(_Artist(), _DataManager(tracks)) == "SEUL"

    def test_vote_non_concluant_repli_sur_le_nom(self, embed):
        """Deux voix qui se valent : aucune majorité, on retombe sur la
        recherche par nom (ambiguë mais explicite)."""
        embed["votes"] = {"S1": "A", "S2": "B"}
        embed["by_name"] = "PAR_NOM"
        tracks = [_track(i, f"T{i}", spotify_id=f"S{i}") for i in (1, 2)]
        assert uk._vote_artist_spotify_id(_Artist(), _DataManager(tracks)) == "PAR_NOM"

    def test_featurings_exclus_du_vote(self, embed):
        """LE garde-fou : un feat vote pour l'artiste principal du morceau."""
        embed["votes"] = {"S1": "LIMSA", "S2": "ISHA"}
        embed["by_name"] = None
        tracks = [
            _track(1, "Feat", spotify_id="S1", feat=True, primary="Limsa d'Aulnay"),
            _track(2, "Propre", spotify_id="S2"),
        ]
        assert uk._vote_artist_spotify_id(_Artist(name="Isha"), _DataManager(tracks)) == "ISHA"

    def test_morceaux_sans_id_ignores(self, embed):
        embed["votes"] = {"S2": "BON"}
        tracks = [_track(1, "Sans id"), _track(2, "Avec id", spotify_id="S2")]
        assert uk._vote_artist_spotify_id(_Artist(), _DataManager(tracks)) == "BON"

    def test_nombre_de_pages_plafonne(self, embed):
        """Chaque page est un aller-retour réseau : on n'en ouvre pas 300."""
        embed["votes"] = {f"S{i}": "BON" for i in range(10)}
        embed["by_name"] = None
        tracks = [_track(i, f"T{i}", spotify_id=f"S{i}") for i in range(10)]
        uk._vote_artist_spotify_id(_Artist(), _DataManager(tracks), max_pages=2)
        # 2 pages consultées → 2 voix → majorité atteinte sans ouvrir les 8 autres
        assert _EmbedScraper.instances[0].closed is True

    def test_aucune_voix_repli_sur_le_nom(self, embed):
        embed["votes"] = {}
        embed["by_name"] = "PAR_NOM"
        tracks = [_track(1, "T", spotify_id="S1")]
        assert uk._vote_artist_spotify_id(_Artist(), _DataManager(tracks)) == "PAR_NOM"

    def test_base_indisponible(self, embed):
        """Une erreur SQL ne doit pas remonter : on vote sur zéro morceau."""
        from sqlalchemy.exc import SQLAlchemyError

        class _DMCasse(_DataManager):
            def get_artist_tracks(self, artist_id):
                raise SQLAlchemyError("base verrouillée")

        embed["by_name"] = "PAR_NOM"
        assert uk._vote_artist_spotify_id(_Artist(), _DMCasse([])) == "PAR_NOM"

    def test_scraper_en_erreur(self, monkeypatch):
        from playwright.sync_api import Error as PlaywrightError

        def _boom(headless=True):
            raise PlaywrightError("navigateur mort")

        monkeypatch.setattr("src.scrapers.spotify_id_scraper_v2.SpotifyIDScraper", _boom)
        assert uk._vote_artist_spotify_id(_Artist(), _DataManager([])) is None


class TestDesambiguisationParEmbed:
    """Deux morceaux au même titre, départagés par les artistes crédités de
    l'embed — lus par le lecteur d'identité INJECTÉ (`lire_identite`), le même
    que le gate et l'audit : plus de navigateur ouvert dans ce module."""

    def _run(self, identites, tracks, entries):
        dm = _DataManager(tracks)
        res = update_kworb_streams(
            _Artist(),
            dm,
            scraper=_Scraper(songs=_page(entries)),
            lire_identite=lambda sid: identites.get(sid),
        )
        return res, dm

    def test_homonyme_resolu(self):
        identites = {"SPX": {"name": "Meilleur", "artists": ["Souffrance"], "duration": 200}}
        tracks = [
            _track(1, "Meilleur", feat=True, primary="Souffrance"),
            _track(2, "Meilleur", feat=True, primary="Goldee Money"),
        ]
        res, dm = self._run(identites, tracks, [_entry("Meilleur", 4000, 40, "SPX")])
        assert res["matched_by_title"] == 1
        assert dm.streams_writes == [(1, 4000, 40, datetime(2026, 9, 1))]

    def test_embed_muet_abstention(self):
        identites = {"SPX": {"name": "Meilleur", "artists": [], "duration": None}}
        tracks = [_track(1, "Meilleur"), _track(2, "MEILLEUR")]
        res, dm = self._run(identites, tracks, [_entry("Meilleur", spotify_id="SPX")])
        assert res["unmatched"] == 1
        assert dm.streams_writes == []

    def test_embed_illisible_abstention(self):
        """Un lecteur qui rend None (page illisible) ne tranche pas."""
        tracks = [_track(1, "Meilleur"), _track(2, "MEILLEUR")]
        res, dm = self._run({}, tracks, [_entry("Meilleur", spotify_id="SPX")])
        assert res["unmatched"] == 1
        assert dm.streams_writes == []


class TestHomonymeParLaDuree:
    """Deux morceaux de l'artiste au même titre, que les artistes crédités ne
    départagent pas : la durée de l'ID de la ligne désigne celui dont la durée
    indépendante est à ± 2 s, si tous les autres en ont une hors de ± 2 s
    (Travis Scott « OUTSIDE » de JACKBOYS 2, 183 s, contre « outside » de
    *Birds in the Trap*, 176 s ; 2026-11-10)."""

    def _fiche(self, id_, titre, duree, album=None):
        t = _track(id_, titre, spotify_id=f"SP{id_}", album=album)
        t.duration = duree
        return t

    def _run(self, tracks, entree, duree):
        dm = _DataManager(tracks)
        identite = {"name": entree["title"], "artists": ["Jul"], "duration": duree}
        res = update_kworb_streams(
            _Artist(),
            dm,
            scraper=_Scraper(songs=_page([entree])),
            lire_identite=lambda sid: identite,
        )
        return res, dm

    def test_la_duree_designe_la_fiche(self):
        tracks = [
            self._fiche(1, "OUTSIDE", 183, "JACKBOYS 2"),
            self._fiche(2, "outside", 176, "Birds in the Trap"),
        ]
        res, dm = self._run(tracks, _entry("OUTSIDE", 22_117_110, 9, "AUTRE"), 183)
        assert dm.streams_writes[0][:2] == (1, 22_117_110)
        assert res["unmatched"] == 0

    def test_un_candidat_sans_duree_abstient(self):
        tracks = [self._fiche(1, "OUTSIDE", 183), self._fiche(2, "outside", None)]
        res, dm = self._run(tracks, _entry("OUTSIDE", spotify_id="AUTRE"), 183)
        assert dm.streams_writes == [] and res["unmatched"] == 1

    def test_deux_candidats_a_la_duree_abstient(self):
        tracks = [self._fiche(1, "OUTSIDE", 183), self._fiche(2, "outside", 184)]
        res, dm = self._run(tracks, _entry("OUTSIDE", spotify_id="AUTRE"), 183)
        assert dm.streams_writes == [] and res["unmatched"] == 1

    def test_aucun_candidat_a_la_duree_abstient(self):
        tracks = [self._fiche(1, "OUTSIDE", 183), self._fiche(2, "outside", 176)]
        res, dm = self._run(tracks, _entry("OUTSIDE", spotify_id="AUTRE"), 200)
        assert dm.streams_writes == [] and res["unmatched"] == 1

    def test_un_titre_generique_abstient(self):
        """Chaque projet a son interlude : l'« Interlude » de Jazzy Bazz reste ambigu."""
        tracks = [self._fiche(1, "Interlude", 66), self._fiche(2, "Interlude", 79)]
        res, dm = self._run(tracks, _entry("Interlude", spotify_id="AUTRE"), 66)
        assert dm.streams_writes == [] and res["unmatched"] == 1


class TestKworbDeclareSansArbitrer:
    """Kworb ne decide pas de ce qui atterrit en colonne.

    Il nomme sa source et livre ce qu'il a vu ; l'arbitrage entre sources vit
    dans `reconcile_spotify_streams`. C'est ce qui rend l'ordre des passes sans
    effet sur la donnee.
    """

    def test_kworb_nomme_sa_source(self):
        dm = _DataManager([_track(1, "Titre")])
        update_kworb_streams(_Artist(), dm, scraper=_Scraper(songs=_page([_entry("Titre")])))
        assert dm.streams_kwargs[0]["source"] == "kworb"

    def test_kworb_transmet_le_quotidien_dont_il_est_seule_source(self):
        """Spotify n'en publie aucun : c'est la seule donnee que Kworb garde
        pour lui, et elle ne doit pas se perdre dans le passage a l'arbitrage."""
        dm = _DataManager([_track(1, "Titre")])
        update_kworb_streams(
            _Artist(), dm, scraper=_Scraper(songs=_page([_entry("Titre", daily=42)]))
        )
        assert dm.streams_kwargs[0]["daily_streams"] == 42


# ─────────────────────────────────────── 2026-09-21 : variantes, remix, sommation


def _memoire(monkeypatch, **data):
    data.setdefault("confirmed", {})
    data.setdefault("rejected", [])
    data.setdefault("decisions", {})

    class _Memoire:
        def load(self, artist_name):
            return data

    monkeypatch.setattr("src.utils.kworb_links_manager.KworbLinksManager", _Memoire)


def _de_l_artiste(*ids):
    """Les pages `/embed/` de ces ID répondent : des morceaux de l'artiste."""
    return {i: {"name": None, "artists": ["Jul"], "duration": None} for i in ids}


def _run(tracks, entries, identites=None, **kw):
    dm = _DataManager(tracks)
    res = update_kworb_streams(
        _Artist(),
        dm,
        scraper=_Scraper(songs=_page(entries)),
        lire_identite=lambda sid: (identites or {}).get(sid),
        **kw,
    )
    return res, dm


def _relier(tracks, entries, identites=None):
    """L'étape Identité sur la même page (② : c'est elle qui pose les ID)."""
    dm = _DataManager(tracks)
    res = uk.relier_ids_kworb(
        _Artist(),
        dm,
        scraper=_Scraper(songs=_page(entries)),
        lire_identite=lambda sid: (identites or {}).get(sid),
    )
    return res, dm


def _identite(nom, artistes, duree):
    return {"name": nom, "artists": artistes, "duration": duree}


class TestSommerEditions:
    def test_uploads_distincts_sommes(self):
        """Runaway : 1,26 Md + 35 M sont deux uploads, toutes leurs écoutes comptent."""
        r = sommer_editions(
            [{"streams": 1_262_752_224, "daily": 100}, {"streams": 35_465_477, "daily": 5}]
        )
        assert (r["streams"], r["daily"]) == (1_298_217_701, 105)
        assert r["ecartees"] == []

    def test_doublon_pur_compte_une_fois(self):
        """« La zone » : 19 422 364 / 19 411 834, le même compteur relevé deux
        jours différents — additionner doublait le morceau (38,8 M chez Booba)."""
        r = sommer_editions(
            [{"streams": 19_422_364, "daily": 10}, {"streams": 19_411_834, "daily": 10}]
        )
        assert (r["streams"], r["daily"]) == (19_422_364, 10)
        assert len(r["ecartees"]) == 1

    def test_vide(self):
        assert sommer_editions([])["streams"] == 0


class TestEditionsDeDiffusion:
    def test_la_ligne_radio_edit_rejoint_l_original_et_s_additionne(self):
        """Décision utilisateur 2026-09-24 : un radio edit est le MÊME morceau,
        ses streams comptent dans son total (« Put On - Album Version (Edited) »,
        336 M, restait hors total)."""
        tracks = [_track(1, "Impossible", spotify_id="SP1")]
        res, dm = _run(
            tracks,
            [
                _entry("Impossible", 1000, 10, "SP1"),
                _entry("Impossible - Radio Edit", 400, 4, "SPR"),
            ],
            _de_l_artiste("SP1", "SPR"),
        )
        assert [(tid, st) for tid, st, *_ in dm.streams_writes] == [(1, 1400)]
        assert dm.editions == []  # le comptage ne relie rien (②)
        _, dm = _relier(
            tracks,
            [
                _entry("Impossible", 1000, 10, "SP1"),
                _entry("Impossible - Radio Edit", 400, 4, "SPR"),
            ],
        )
        assert dm.editions == [(1, "Radio Edit", "SPR")]
        assert dm.track_spotify_ids == []  # jamais l'ID principal

    def test_l_original_au_sous_titre_pres(self):
        """Kid Cudi (2026-11-14) : « Pursuit Of Happiness - Radio Edit » (3,6 M)
        restait sans fiche : au titre exact, seules trois reprises (rôle
        secondaire) ; l'original est « Pursuit of Happiness (Nightmare) »."""
        reprises = [_track(i, "Pursuit of Happiness", primary="Lissie") for i in (2, 3)]
        for r in reprises:
            r.secondary_role = "Cover"
        tracks = [
            _track(1, "Pursuit of Happiness (Nightmare)", spotify_id="SP1"),
            # Une prestation : ses sous-titres contiennent ceux de l'original.
            _track(4, "Pursuit Of Happiness (Nightmare) (Prime Day Show x Kid Cudi)"),
            *reprises,
        ]
        _, dm = _run(
            tracks,
            [
                _entry("Pursuit Of Happiness (Nightmare)", 1000, 10, "SP1"),
                _entry("Pursuit Of Happiness - Radio Edit", 400, 4, "SPR"),
            ],
            _de_l_artiste("SP1", "SPR"),
        )
        assert [(tid, st) for tid, st, *_ in dm.streams_writes] == [(1, 1400)]

    def test_deux_originaux_au_sous_titre_pres_ne_recoivent_rien(self):
        tracks = [_track(1, "Song (Part A)"), _track(2, "Song (Nightmare)")]
        _, dm = _run(tracks, [_entry("Song - Radio Edit", 400, 4, "SPR")])
        assert dm.streams_writes == []

    def test_une_fiche_au_titre_exact_garde_la_main(self):
        tracks = [_track(1, "Impossible", spotify_id="SP1"), _track(2, "Impossible - Radio Edit")]
        _, dm = _run(tracks, [_entry("Impossible - Radio Edit", 400, 4, "SPR")])
        assert [tid for tid, *_ in dm.streams_writes] == [2] and dm.editions == []


class TestLigneDUneAutreFiche:
    """Logic (2026-11-14) : « Ballin » 231 M (166 s, 2018) était sommé à la fiche
    de *Young Sinatra* (229 s) ; c'est « Ballin' (Soundtrack Version) » (168 s,
    2018), seule fiche du même titre de base à sa durée."""

    @staticmethod
    def _fiches():
        ys = _track(1, "Ballin", spotify_id="SP1", album="Young Sinatra")
        ys.duration, ys.release_date = 229, "2013-05-07"
        bo = _track(2, "Ballin’ (Soundtrack Version)", album="Uncle Drew")
        bo.duration, bo.release_date = 168, "2018-06-15"
        return [ys, bo]

    @staticmethod
    def _identites(duree_bo=166, nom="Ballin"):
        return {
            "SP1": _identite("Ballin", ["Logic"], 229) | {"release_date": "2021-06-25"},
            "SPB": _identite(nom, ["Logic"], duree_bo) | {"release_date": "2018-06-15"},
        }

    def _lignes(self):
        return [_entry("Ballin", 8_500_000, 1, "SP1"), _entry("Ballin", 231_000_000, 9, "SPB")]

    def test_la_ligne_va_a_la_fiche_de_sa_duree(self):
        _, dm = _run(self._fiches(), self._lignes(), identites=self._identites())
        assert sorted((tid, st) for tid, st, *_ in dm.streams_writes) == [
            (1, 8_500_000),
            (2, 231_000_000),
        ]

    def test_sans_fiche_a_sa_duree_la_ligne_reste_sommee(self):
        _, dm = _run(self._fiches(), self._lignes(), identites=self._identites(duree_bo=190))
        assert [(tid, st) for tid, st, *_ in dm.streams_writes] == [(1, 239_500_000)]

    def test_un_live_date_de_sa_reedition_rejoint_sa_fiche_par_son_disque(self):
        """MC Solaar : « Caroline » (312 s, 1998) est « Caroline (Live 1998) »,
        datée 2006 (réédition Deezer) mais rangée sur *Le tour de la question*
        (1998) ; l'original dure 283 s."""
        studio = _track(1, "Caroline", spotify_id="SP1")
        studio.duration, studio.release_date = 283, "1991-10-15"
        live = _track(2, "Caroline (Live 1998)", album="Le tour de la question")
        live.duration, live.release_date = 312, "2006-04-18"
        identites = {
            "SP1": _identite("Caroline", ["MC Solaar"], 283) | {"release_date": "1991-10-15"},
            "SPL": _identite("Caroline", ["MC Solaar"], 312) | {"release_date": "1998-10-02"},
        }
        lignes = [
            _entry("Caroline", 15_000_000, 1, "SP1"),
            _entry("Caroline", 13_000_000, 1, "SPL"),
        ]
        dm = _DataManager([studio, live])
        update_kworb_streams(
            _Artist(), dm, scraper=_Scraper(songs=_page(lignes)), lire_identite=identites.get
        )
        # Sans le disque de 1998, la fiche live n'est datée que de 2006 : sommée.
        assert sorted((tid, st) for tid, st, *_ in dm.streams_writes) == [(1, 28_000_000)]
        dm = _DataManager([studio, live])
        dm.parutions = {2: [{"release_date": "1998-07-21"}]}
        update_kworb_streams(
            _Artist(), dm, scraper=_Scraper(songs=_page(lignes)), lire_identite=identites.get
        )
        assert sorted((tid, st) for tid, st, *_ in dm.streams_writes) == [
            (1, 15_000_000),
            (2, 13_000_000),
        ]

    def test_jamais_une_instrumentale_que_spotify_ne_dit_pas(self):
        """Eminem : « We Made You » (287 s) n'est pas « We Made You
        (Instrumental) » (288 s), à la même durée par hasard."""
        fiches = self._fiches()
        fiches[1].title = "Ballin (Instrumental)"
        _, dm = _run(fiches, self._lignes(), identites=self._identites())
        assert [(tid, st) for tid, st, *_ in dm.streams_writes] == [(1, 239_500_000)]

    def test_un_radio_edit_nomme_reste_a_sa_fiche(self):
        identites = self._identites(nom="Ballin - Radio Edit")
        _, dm = _run(self._fiches(), self._lignes(), identites=identites)
        assert [(tid, st) for tid, st, *_ in dm.streams_writes] == [(1, 239_500_000)]


def test_suffixe_d_homonymie_spotify():
    """Spotify nomme un second upload « Mercy.1 » (131 M chez Kanye)."""
    tracks = [_track(1, "Mercy", spotify_id="SP1")]
    lignes = [_entry("Mercy", 1000, 1, "SP1"), _entry("Mercy.1", 300, 1, "SP2")]
    _, dm = _run(tracks, lignes, _de_l_artiste("SP1", "SP2"))
    assert [(tid, st) for tid, st, *_ in dm.streams_writes] == [(1, 1300)]


def test_le_flou_ne_rapproche_pas_deux_versions_differentes():
    """Kanye (2026-09-24) : « The New Workout Plan - Live Version » était
    rattaché à 91 % à « The New Workout Plan (Long Version) »."""
    tracks = [_track(1, "The New Workout Plan (Long Version)")]
    track, _ = _fuzzy_unique("The New Workout Plan - Live Version", tracks)
    assert track is None
    assert _fuzzy_unique("Rhythm is love", [_track(2, "Rythm is love")])[0].id == 2


class TestIdsPartages:
    def test_un_id_sur_deux_lignes_ne_recoit_rien(self):
        """« OUTSIDE » (Jackboys 2) et « outside » (Birds in the Trap) portent le
        même ID : le dict d'avant en désignait UNE au hasard."""
        tracks = [
            _track(1, "OUTSIDE", spotify_id="SPX", album="Jackboys 2"),
            _track(2, "outside", spotify_id="SPX", album="Birds in the Trap"),
        ]
        res, dm = _run(tracks, [_entry("outside", 108_000_000, 9, "SPX")])
        assert dm.streams_writes == []
        assert res["ids_partages"] == [("SPX", ["OUTSIDE", "outside"])]
        assert res["unmatched"] == 0  # signalé à part, pas « non matché »

    def test_des_doublons_evidents_recoivent_tous_deux_la_ligne(self):
        """A2H « Pour de Vrai » / « Pour de vrai » (même disque), « Le cœur des
        filles (Acoustic) » / « (Unplugged) » : deux pages, UN enregistrement —
        signalé « à fusionner », pas « à départager »."""
        tracks = [
            _track(1, "Pour de Vrai", spotify_id="SPX", album="Art"),
            _track(2, "Pour de vrai", spotify_id="SPX", album="Art"),
            _track(3, "Le coeur des filles (Acoustic)", spotify_id="SPY"),
            _track(4, "Le cœur des filles (Unplugged)", spotify_id="SPY"),
        ]
        res, dm = _run(
            tracks,
            [_entry("Pour de vrai", 1000, 9, "SPX"), _entry("Le cœur des filles", 500, 2, "SPY")],
        )
        # Sur la PREMIÈRE fiche seulement : écrire sur chacune gonflerait le
        # total d'album ; l'autre attend la fusion.
        assert sorted((tid, st) for tid, st, *_ in dm.streams_writes) == [(1, 1000), (3, 500)]
        assert res["ids_partages"] == []
        assert [sid for sid, _ in res["doublons_evidents"]] == ["SPX", "SPY"]

    def test_une_reedition_n_est_ni_partagee_ni_a_fusionner(self):
        """Kanye « DON'T KILL THE PARTY » sur TYCOON et TYCOON (Deluxe), même
        durée : décision utilisateur 2026-10-26, « ya rien de bizarre ». La
        ligne va à la fiche de l'album d'origine, rien n'est signalé."""
        deluxe = _track(1, "DON’T KILL THE PARTY", spotify_id="SPX", album="TYCOON (Deluxe)")
        origine = _track(2, "DON’T KILL THE PARTY", spotify_id="SPX", album="TYCOON")
        deluxe.duration, origine.duration = 133, 132
        res, dm = _run([deluxe, origine], [_entry("DON'T KILL THE PARTY", 1000, 9, "SPX")])
        assert [(tid, st) for tid, st, *_ in dm.streams_writes] == [(2, 1000)]
        assert res["ids_partages"] == []
        assert res["doublons_evidents"] == []
        assert not [
            c
            for c in res.get("a_trancher", [])
            if c.get("detecteur") in ("kworb_id_partage", "kworb_doublon")
        ]

    def test_id_partage_retire_l_observation_kworb_perimee(self):
        """Kanye « Runaway » : l'ID est aussi sur « Runaway (Film) », le run
        n'écrit plus rien — mais la vieille observation (35 M) restait MAÎTRE
        contre 1,26 Md lus sur Spotify. Le refus explicite la retire."""
        tracks = [
            _track(1, "OUTSIDE", spotify_id="SPX", album="Jackboys 2"),
            _track(2, "outside", spotify_id="SPX", album="Birds in the Trap"),
            _track(3, "Autre", spotify_id="SPZ"),
        ]
        res, dm = _run(tracks, [_entry("Autre", 5, 1, "SPZ")])
        assert dm.oublis == [(1, "kworb"), (2, "kworb")]
        assert res["observations_retirees"] == ["OUTSIDE", "outside"]

    def test_doublon_non_retenu_retire_la_premiere_garde(self):
        tracks = [
            _track(1, "Pour de Vrai", spotify_id="SPX", album="Art"),
            _track(2, "Pour de vrai", spotify_id="SPX", album="Art"),
        ]
        _, dm = _run(tracks, [_entry("Pour de vrai", 1000, 9, "SPX")])
        assert dm.oublis == [(2, "kworb")]

    def test_une_fiche_simplement_non_reecrite_garde_son_observation(self):
        """« Non réécrit » n'est PAS « périmé » : mesuré, « Wolves » gardait
        la bonne valeur pendant que son ID désignait une autre fiche."""
        tracks = [_track(1, "Wolves", spotify_id="SP1"), _track(2, "B", spotify_id="SP2")]
        _, dm = _run(tracks, [_entry("B", 5, 1, "SP2")])
        assert dm.oublis == []

    def test_les_ids_de_la_table_comptent_aussi(self):
        t1 = _track(1, "A", spotify_id="SP1")
        t1.spotify_id_entries = [TrackSpotifyId(spotify_id="SP2", source="kworb")]
        t2 = _track(2, "B", spotify_id="SP2")
        res, dm = _run([t1, t2], [_entry("B", 500, 5, "SP2")])
        assert dm.streams_writes == []
        assert [sid for sid, _ in res["ids_partages"]] == ["SP2"]


class TestRenditions:
    def test_bonus_track_rattache_au_socle(self):
        """« DKR - Live » (108 M) : rendition de « DKR », rattachée
        automatiquement — hors colonne, hors total."""
        res, dm = _run([_track(1, "DKR", spotify_id="SP1")], [_entry("DKR - Live", 108, 1, "SPB")])
        assert dm.streams_writes == []
        assert dm.variant_writes == [(1, "SPB", 108, 1, "DKR - Live")]
        assert res["renditions_rattachees"] == [("DKR - Live", "DKR", 108)]
        assert res["unmatched"] == 0

    def test_un_id_connu_comme_rendition_va_sur_la_variante(self):
        t = _track(1, "DKR", spotify_id="SP1")
        t.spotify_id_entries = [
            TrackSpotifyId(spotify_id="SP1", source="genius_media"),
            TrackSpotifyId(spotify_id="SPB", source="kworb", kind="rendition"),
        ]
        res, dm = _run([t], [_entry("DKR", 1000, 10, "SP1"), _entry("DKR - Live", 108, 1, "SPB")])
        assert dm.streams_writes == [(1, 1000, 10, datetime(2026, 9, 1))]
        assert dm.variant_writes == [(1, "SPB", 108, 1, "DKR - Live")]

    def test_bonus_track_est_le_morceau_ses_streams_comptent(self):
        """Décision utilisateur 2026-10-15 : « DKR - Bonus Track » est DKR (même
        enregistrement rangé en fin de disque) — ses streams s'ajoutent au
        total, comme ceux d'un « Radio Edit ». Avant : rendition hors total
        (Booba « E.L.E.P.H.A.N.T - Bonus Track », 41 M, sur la cassette)."""
        res, dm = _run(
            [_track(1, "DKR", spotify_id="SP1")],
            [_entry("DKR", 1000, 10, "SP1"), _entry("DKR - Bonus Track", 108, 1, "SPB")],
            _de_l_artiste("SP1", "SPB"),
        )
        assert dm.variant_writes == []
        assert dm.streams_writes == [(1, 1108, 11, datetime(2026, 9, 1))]
        assert res["renditions_rattachees"] == []

    def test_une_variante_devenue_morceau_reprend_son_id(self):
        """La rendition a depuis sa propre ligne en base : l'ID est à elle."""
        parent = _track(1, "DKR", spotify_id="SP1")
        parent.spotify_id_entries = [
            TrackSpotifyId(spotify_id="SPB", source="kworb", kind="rendition")
        ]
        propre = _track(2, "DKR (Live)")
        res, dm = _run([parent, propre], [_entry("DKR - Live", 108, 1, "SPB")])
        assert dm.variant_writes == []
        assert dm.streams_writes == [(2, 108, 1, datetime(2026, 9, 1))]

    def test_une_fiche_de_la_version_prend_la_ligne(self):
        """« Nudes (Acoustic) » a sa page Genius : « Nudes - Acoustic » est CE
        morceau, pas une variante de « Nudes »."""
        tracks = [_track(1, "Nudes", spotify_id="SP1"), _track(2, "Nudes (Unplugged)")]
        res, dm = _run(tracks, [_entry("Nudes - Acoustic", 14_000_000, 100, "SPA")])
        assert dm.streams_writes == [(2, 14_000_000, 100, datetime(2026, 9, 1))]
        # Le souche garde l'indication, avec le pointeur vers la fiche.
        assert dm.variant_fiches == [(1, "SPA", 2)]
        assert dm.track_spotify_ids == []  # le comptage ne relie rien (②)
        _, dm = _relier(tracks, [_entry("Nudes - Acoustic", 14_000_000, 100, "SPA")])
        assert dm.track_spotify_ids == [(2, "SPA")]  # l'étape Identité lui pose l'ID

    def test_une_variante_deja_rattachee_rejoint_sa_fiche(self):
        parent = _track(1, "Blues", spotify_id="SP1")
        parent.spotify_id_entries = [
            TrackSpotifyId(spotify_id="SPA", source="kworb", kind="rendition")
        ]
        fiche = _track(2, "Blues (Unplugged)")
        res, dm = _run([parent, fiche], [_entry("Blues - Acoustic", 342, 3, "SPA")])
        assert dm.streams_writes == [(2, 342, 3, datetime(2026, 9, 1))]
        # L'indication reste sur « Blues », désormais pointée vers sa fiche.
        assert dm.variant_fiches == [(1, "SPA", 2)]

    def test_une_fiche_live_ne_prend_pas_la_ligne_acoustique(self):
        """A2H : la session « Live at AK Studios » (2020) n'est pas l'album
        acoustique REWORKS (2025) que Spotify sert en « - Acoustic »."""
        tracks = [_track(1, "Nudes", spotify_id="SP1"), _track(2, "Nudes (Live at AK Studios)")]
        res, dm = _run(tracks, [_entry("Nudes - Acoustic", 14_000_000, 100, "SPA")])
        assert all(w[0] != 2 for w in dm.streams_writes)
        assert (2, "SPA") not in dm.track_spotify_ids

    def test_socle_ambigu_devient_proposition(self):
        tracks = [_track(1, "Meilleur"), _track(2, "MEILLEUR")]
        res, dm = _run(tracks, [_entry("Meilleur - Live", 100, 1, "SPL")])
        assert dm.variant_writes == []
        (s,) = res["suggestions"]
        assert s["kind"] == "rendition" and s["proposition"] == "ignore"

    def test_sans_socle_en_base_rien(self):
        res, dm = _run([_track(1, "Autre")], [_entry("Inconnu - Live", 100, 1, "SPL")])
        assert res["unmatched"] == 1 and dm.variant_writes == []


def _secondaire(id_, titre, primary, role):
    t = _track(id_, titre, feat=True, primary=primary)
    t.secondary_role = role
    return t


class TestSocleAmbigu:
    """2026-10-10 — 13 propositions sur 21 restaient sans socle : le même titre
    existe chez l'artiste en fiche principale ET en rôle secondaire."""

    def test_la_fiche_principale_est_le_socle(self):
        """Diam's « Marine » #8155 et la reprise d'Amel Bent #9958."""
        tracks = [_track(1, "Marine"), _secondaire(2, "Marine", "Amel Bent", "Cover")]
        res, dm = _run(tracks, [_entry("Marine - Version 2006", 100, 1, "SPV")])
        assert dm.variant_writes == [(1, "SPV", 100, 1, "Marine - Version 2006")]

    def test_un_remix_reste_une_proposition_avec_son_socle(self):
        """Kid Cudi « Day ‘N’ Nite » #3509 / remix de Le Boeuf #9993 : le
        remix nommé n'est jamais rattaché d'office, mais il a son socle."""
        tracks = [
            _track(1, "Day ‘N’ Nite", spotify_id="SP1"),
            _secondaire(2, "Day ‘N’ Nite", "Le Boeuf", "Remix"),
        ]
        res, dm = _run(tracks, [_entry("Day 'N' Nite - Crookers Remix", 50, 1, "SPR")])
        assert dm.variant_writes == [] and dm.streams_writes == []
        (s,) = res["suggestions"]
        assert (s["kind"], s["parent_track_id"]) == ("remix_named", 1)

    def test_l_artiste_invite_s_efface_devant_sa_fiche(self):
        tracks = [_track(1, "Mood"), _track(2, "Mood", feat=True, primary="Autre")]
        res, dm = _run(tracks, [_entry("Mood - Live", 100, 1, "SPL")])
        assert [w[0] for w in dm.variant_writes] == [1]

    def test_seules_des_fiches_secondaires_ne_font_pas_un_socle(self):
        """Une reprise n'est jamais l'original de la page Kworb de l'artiste —
        même seule (elle était rattachée d'office avant)."""
        tracks = [_secondaire(1, "Marine", "Amel Bent", "Cover")]
        res, dm = _run(tracks, [_entry("Marine - Version 2006", 100, 1, "SPV")])
        assert dm.variant_writes == []
        (s,) = res["suggestions"]
        assert s["parent_track_id"] is None and s["proposition"] == "ignore"
        assert any("rôle secondaire" in m for m in s["motifs"])

    def test_socle_a_sous_titre_propose_sans_rattacher(self):
        """« Pursuit of Happiness (Nightmare) » est l'original ; le titre nu
        n'existe qu'en reprises. Proposé, jamais d'office."""
        tracks = [
            _track(1, "Pursuit of Happiness (Nightmare)", spotify_id="SP1"),
            _secondaire(2, "Pursuit of Happiness", "Lissie", "Cover"),
            _secondaire(3, "Pursuit of Happiness", "Chance Peña", "Cover"),
        ]
        res, dm = _run(tracks, [_entry("Pursuit of Happiness - Live", 100, 1, "SPL")])
        assert dm.variant_writes == []
        (s,) = res["suggestions"]
        assert (s["parent_track_id"], s["proposition"]) == (1, "rendition")
        assert any("sous-titre" in m for m in s["motifs"])

    def test_une_version_ou_l_artiste_n_est_pas_premier_credite_est_proposee(self):
        """OrelSan : « Jour Meilleur (feat. Orelsan) - Lost Frequencies Edit »
        (Kworb `*`) est la sortie de Lost Frequencies, pas une prise d'OrelSan."""
        tracks = [_track(1, "Jour meilleur"), _secondaire(2, "Jour meilleur", "Styleto", "Cover")]
        e = _entry("Jour Meilleur (feat. Orelsan) - Lost Frequencies Edit", 3_735_179, 1, "SPE")
        e["is_feature"] = True
        res, dm = _run(tracks, [e])
        assert dm.variant_writes == []
        (s,) = res["suggestions"]
        assert (s["parent_track_id"], s["proposition"]) == (1, "rendition")
        assert any("premier crédité" in m for m in s["motifs"])

    def test_deux_fiches_principales_restent_ambigues(self):
        tracks = [_track(1, "Meilleur"), _track(2, "MEILLEUR")]
        assert uk.original_de("meilleur", uk.construire_index(tracks)).fiche is None

    def test_un_titre_generique_a_sous_titre_n_est_pas_un_socle(self):
        tracks = [_track(1, "Intro (Late Registration)")]
        assert uk.original_de("intro", uk.construire_index(tracks)).fiche is None


class TestRemix:
    def test_remix_nomme_propose_tiers_sans_ecrire(self):
        identites = {
            "SPR": _identite("Dolce Camara - Snight B Remix", ["Booba", "Snight B", "SDM"], 144)
        }
        res, dm = _run(
            [_track(1, "Dolce Camara", spotify_id="SP1")],
            [_entry("Dolce Camara - Snight B Remix", 25_000_000, 100, "SPR")],
            identites,
        )
        assert dm.streams_writes == [] and dm.variant_writes == []
        (s,) = res["suggestions"]
        assert (s["kind"], s["remixer"], s["proposition"], s["parent_track_id"]) == (
            "remix_named",
            "Snight B",
            "tiers",
            1,
        )
        assert s["credited"] == ["Booba", "Snight B", "SDM"]
        assert any("Snight B" in m for m in s["motifs"])
        assert res["unmatched"] == 0

    def test_remix_nu_propose_collab(self):
        res, _ = _run([_track(1, "5G", spotify_id="SP1")], [_entry("5G Remix", 500, 5, "SPR")])
        (s,) = res["suggestions"]
        assert (s["kind"], s["proposition"]) == ("remix_bare", "collab")

    def test_etoile_kworb_penche_vers_tiers(self):
        e = _entry("5G Remix", 500, 5, "SPR")
        e["is_feature"] = True
        res, _ = _run([_track(1, "5G", spotify_id="SP1")], [e])
        assert res["suggestions"][0]["proposition"] == "tiers"

    def test_remix_deja_en_base_par_relation(self):
        """« DCR (Dolce Camara Remix) » existe (Genius, `remix_of → Dolce Camara`) :
        la ligne Kworb lui est proposée, pas de création."""
        dcr = _track(2, "DCR (Dolce Camara Remix)")
        dcr.relationships = [{"type": "remix_of", "title": "Dolce Camara", "artist": "Booba"}]
        res, dm = _run(
            [_track(1, "Dolce Camara", spotify_id="SP1"), dcr],
            [_entry("Dolce Camara - Snight B Remix", 25_000_000, 100, "SPR")],
        )
        (s,) = res["suggestions"]
        assert s["proposition"] == "existant"
        assert s["existants"] == [(2, "DCR (Dolce Camara Remix)")]
        assert s["track_id"] == 2

    def test_rejet_ancien_repropose_une_fois(self, monkeypatch):
        _memoire(monkeypatch, rejected=["dolce camara snight b remix"])
        res, _ = _run(
            [_track(1, "Dolce Camara", spotify_id="SP1")],
            [_entry("Dolce Camara - Snight B Remix", 25, 1, "SPR")],
        )
        (s,) = res["suggestions"]
        assert any("précédemment rejeté" in m for m in s["motifs"])

    def test_decision_ignore_reste_silencieuse(self, monkeypatch):
        _memoire(
            monkeypatch,
            rejected=["dolce camara snight b remix"],
            decisions={"dolce camara snight b remix": {"kind": "ignore", "track_id": None}},
        )
        res, dm = _run(
            [_track(1, "Dolce Camara", spotify_id="SP1")],
            [_entry("Dolce Camara - Snight B Remix", 25, 1, "SPR")],
        )
        assert res["suggestions"] == [] and dm.streams_writes == []

    def test_decision_rendition_memorisee(self, monkeypatch):
        _memoire(monkeypatch, decisions={"x club remix": {"kind": "rendition", "track_id": 1}})
        res, dm = _run([_track(1, "X", spotify_id="SP1")], [_entry("X - Club Remix", 25, 1, "SPR")])
        assert dm.variant_writes == [(1, "SPR", 25, 1, "X - Club Remix")]

    def test_decision_morceau_memorisee(self, monkeypatch):
        _memoire(monkeypatch, decisions={"x club remix": {"kind": "existant", "track_id": 2}})
        res, dm = _run(
            [_track(1, "X", spotify_id="SP1"), _track(2, "X (Remix)")],
            [_entry("X - Club Remix", 25, 1, "SPR")],
        )
        assert dm.streams_writes == [(2, 25, 1, datetime(2026, 9, 1))]


class TestHomonymesATitreNu:
    def test_deux_morceaux_differents_au_meme_titre(self):
        """« Forever » (Drake, 809 M) et « FOREVER » (Vultures 2, 7 M, crédité ¥$)
        sur une base qui n'a qu'une ligne « Forever » : l'ARTISTE sépare."""
        identites = {
            "SPD": _identite("Forever", ["Drake", "Kanye West"], 357),
            "SPV": _identite("FOREVER", ["¥$"], 180),
        }
        t = _track(1, "Forever", feat=True, primary="Drake")
        t.artist, t.duration = _Artist(), 357
        res, dm = _run(
            [t], [_entry("Forever", 809, 8, "SPD"), _entry("Forever", 7, 1, "SPV")], identites
        )
        assert dm.streams_writes == [(1, 809, 8, datetime(2026, 9, 1))]
        assert res["lignes_ecartees"] == [("Forever", 7, "Forever")]
        assert res["unmatched"] == 1

    def test_deux_uploads_a_durees_differentes_sommes(self):
        """Le catalogue MC Solaar re-sorti en 2021 : deux uploads de « Caroline »,
        même artiste, durées différentes — toutes les écoutes comptent."""
        identites = {
            "SP1": _identite("Caroline", ["Jul"], 258),
            "SP2": _identite("Caroline", ["Jul"], 245),
        }
        t = _track(1, "Caroline")
        t.artist, t.duration = _Artist(), 258
        res, dm = _run(
            [t], [_entry("Caroline", 14, 1, "SP1"), _entry("Caroline", 13, 1, "SP2")], identites
        )
        assert dm.streams_writes == [(1, 27, 2, datetime(2026, 9, 1))]
        assert res["lignes_ecartees"] == []

    def test_un_titre_generique_se_departage_par_la_duree(self):
        """Trois « Interlude » de Jazzy Bazz sont trois morceaux : seule la ligne
        dont la durée concorde avec la base est la sienne."""
        identites = {
            "SP1": _identite("Interlude", ["Jul"], 61),
            "SP2": _identite("Interlude", ["Jul"], 95),
        }
        t = _track(1, "Interlude")
        t.artist, t.duration = _Artist(), 61
        res, dm = _run(
            [t],
            [_entry("Interlude", 1342, 1, "SP1"), _entry("Interlude", 343, 1, "SP2")],
            identites,
        )
        assert dm.streams_writes == [(1, 1342, 1, datetime(2026, 9, 1))]
        assert res["lignes_ecartees"] == [("Interlude", 343, "Interlude")]

    def test_deux_uploads_du_meme_enregistrement_sommes(self):
        identites = {
            "SP1": _identite("Runaway", ["Kanye West"], 548),
            "SP2": _identite("Runaway", ["Kanye West"], 549),
        }
        res, dm = _run(
            [_track(1, "Runaway")],
            [_entry("Runaway", 1_262, 10, "SP1"), _entry("Runaway", 35, 1, "SP2")],
            identites,
        )
        assert dm.streams_writes == [(1, 1_297, 11, datetime(2026, 9, 1))]
        assert res["multi_lignes"] == [("Runaway", 2, 2, 1_297)]


class TestVariantesSuspectes:
    def test_id_en_base_dont_le_titre_spotify_est_une_autre_version(self):
        """« Heartless (Remix) » porte l'ID de « Heartless » : on écrit ce que
        l'ID affirme, mais on le DIT — la vérification des identifiants répare."""
        res, dm = _run(
            [_track(1, "Heartless (Remix)", spotify_id="SPH")],
            [_entry("Heartless", 2_109, 9, "SPH")],
        )
        assert dm.streams_writes == [(1, 2_109, 9, datetime(2026, 9, 1))]
        assert res["variantes_suspectes"] == [("Heartless (Remix)", "Heartless", "SPH")]


def test_un_id_pose_sur_une_autre_fiche_va_a_la_fiche_du_titre():
    """Kanye « Only » portait l'ID d'« Only One » (120 M) : les streams vont à
    « Only One », l'ID est signalé pour déplacement (2026-09-24)."""
    tracks = [_track(1, "Only", spotify_id="SPX"), _track(2, "Only One")]
    res, dm = _run(tracks, [_entry("Only One", 1000, 10, "SPX")])
    assert [tid for tid, *_ in dm.streams_writes] == [2]
    assert res["ids_mal_places"] == [("SPX", "Only", "Only One")]


def test_un_id_accepte_reste_a_sa_fiche(monkeypatch):
    """Kery James (2026-11-14) : la ligne « Le ghetto français » porte l'ID,
    accepté à la main, de « Le Ghetto Français (version acoustique) » ; elle
    n'est pas rendue à la page d'Ideal J au titre exact."""
    monkeypatch.setattr(uk, "est_accepte", lambda t, sid: (t.id, sid) == (1, "SPA"))
    tracks = [
        _track(1, "Le Ghetto Français (version acoustique)", spotify_id="SPA"),
        _track(2, "Le ghetto français"),
    ]
    res, dm = _run(tracks, [_entry("Le ghetto français", 1000, 10, "SPA")])
    assert [tid for tid, *_ in dm.streams_writes] == [1]
    assert res["ids_mal_places"] == []


def test_un_titre_generique_ne_deplace_pas_l_id():
    """PLK : Kworb sert « Interlude * » avec l'ID d'« Interlude ****** (Pt. 3) »,
    et une fiche Deezer s'appelle « Interlude * ». Chaque projet a son intro, ses
    interludes : un titre générique ne désigne pas une fiche, l'ID fait foi."""
    tracks = [_track(1, "Interlude ****** (Pt. 3)", spotify_id="SPX"), _track(2, "Interlude *")]
    res, dm = _run(tracks, [_entry("Interlude *", 1000, 10, "SPX")])
    assert [tid for tid, *_ in dm.streams_writes] == [1]
    assert res["ids_mal_places"] == []


class TestIdMalPlaceGardes:
    """R1 (2026-10-27) : Diam's « La Gamberge - Live 2006 » et « Jeune demoiselle
    - Live 2006 ». La ligne de l'édition Collector de l'EP, dont l'ID est sur la
    fiche « Version EP », allait à la fiche de l'album 2007 au même titre —
    qui avait déjà SA ligne : +132 394 et +104 185 streams comptés deux fois."""

    @staticmethod
    def _fiches(album_id="ALB", ep_id="EP", collector_id="COL"):
        album = _track(8199, "La Gamberge - Live 2006", spotify_id=album_id)
        ep = _track(12092, "La Gamberge (Live 2006; Version EP)", spotify_id=ep_id)
        ep.spotify_id_entries = [TrackSpotifyId(spotify_id=collector_id, source="kworb")]
        return [album, ep]

    def test_la_fiche_du_titre_a_deja_sa_ligne(self):
        res, dm = _run(
            self._fiches(),
            [
                _entry("La Gamberge - Live 2006", 612_265, 10, "ALB"),
                _entry("La Gamberge - Live 2006", 132_394, 5, "COL"),
            ],
        )
        ecrits = {tid: streams for tid, streams, *_ in dm.streams_writes}
        assert ecrits == {8199: 612_265, 12092: 132_394}
        assert res["ids_mal_places"] == []

    def test_id_refuse_sur_la_fiche_du_titre(self, monkeypatch):
        """#12067 : l'ID de l'édition Collector y est REFUSÉ à la main depuis le
        2026-10-14 — la ligne reste à la fiche qui porte l'ID, même seule."""
        monkeypatch.setattr(
            uk.corrections_fiches,
            "ids_refuses",
            lambda t: {"COL"} if t.id == 8199 else set(),
        )
        res, dm = _run(self._fiches(), [_entry("La Gamberge - Live 2006", 132_394, 5, "COL")])
        assert [tid for tid, *_ in dm.streams_writes] == [12092]
        assert res["ids_mal_places"] == []

    def test_seule_ligne_sans_refus_va_toujours_au_titre(self):
        """Le cas d'origine (« Only » / « Only One ») n'est pas touché."""
        res, dm = _run(self._fiches(), [_entry("La Gamberge - Live 2006", 132_394, 5, "COL")])
        assert [tid for tid, *_ in dm.streams_writes] == [8199]
        assert res["ids_mal_places"] == [
            ("COL", "La Gamberge (Live 2006; Version EP)", "La Gamberge - Live 2006")
        ]

    def test_meme_verdict_au_rejeu(self):
        """`rapprochements` (rejeu hors ligne) juge avec la page : même verdict."""
        lignes = [
            _entry("La Gamberge - Live 2006", 612_265, 10, "ALB"),
            _entry("La Gamberge - Live 2006", 132_394, 5, "COL"),
        ]
        verdicts = uk.rapprochements(
            _Artist(), _DataManager(self._fiches()), scraper=_Scraper(songs=_page(lignes))
        )
        assert [(v["fiche"]["id"], v["via"]) for v in verdicts] == [(8199, "id"), (12092, "id")]


class TestVarianteDejaTranchee:
    """R2 (2026-10-27) : `kworb_variante` ne signale plus un lien tranché à la
    main — Diam's « Marine - Version 2006 » sur la fiche « Marine » (décision
    Kworb confirmée le 2026-10-13, ID accepté le 2026-10-19)."""

    def _cas(self, res):
        return [c["detecteur"] for c in res["a_trancher"] if c["detecteur"] == "kworb_variante"]

    def _lancer(self):
        return _run(
            [_track(8155, "Marine", spotify_id="SPM")],
            [_entry("Marine - Version 2006", 3_844_534, 9, "SPM")],
        )

    def test_sans_trace_ecrite_signale(self):
        res, dm = self._lancer()
        assert self._cas(res) == ["kworb_variante"]

    def test_lien_confirme_non_signale(self, monkeypatch):
        _memoire(monkeypatch, confirmed={"marine version2006": 8155})
        res, dm = self._lancer()
        assert self._cas(res) == [] and res["variantes_suspectes"] == []
        assert dm.streams_writes[0][:2] == (8155, 3_844_534)

    def test_lien_confirme_vers_une_autre_fiche_signale(self, monkeypatch):
        _memoire(monkeypatch, confirmed={"marine version2006": 9999})
        res, _ = self._lancer()
        assert self._cas(res) == ["kworb_variante"]

    def test_decision_existant_non_signalee(self, monkeypatch):
        _memoire(
            monkeypatch,
            decisions={"marine version2006": {"kind": "existant", "track_id": 8155}},
        )
        res, _ = self._lancer()
        assert self._cas(res) == []

    def test_id_accepte_non_signale(self, monkeypatch):
        monkeypatch.setattr(uk, "est_accepte", lambda t, sid: (t.id, sid) == (8155, "SPM"))
        res, _ = self._lancer()
        assert self._cas(res) == []


class TestAutreUploadAuMemeTitre:
    """6F — Kid Cudi « Day 'N' Nite » : Kworb rapproche par titre un autre
    upload (9 M) d'une fiche dont l'ID propre, absent de Kworb, lit 66 M chez
    Spotify. La ligne n'est pas son compteur."""

    def _lancer(self, lus_web, lignes=()):
        fiche = _track(1, "Day 'N' Nite", spotify_id="PROPRE")
        dm = _DataManager([fiche])
        dm.lus = {"spotify_web": lus_web}
        entrees = [_entry("Day 'N' Nite", 9_110_682, 5, "AUTRE"), *lignes]
        res = update_kworb_streams(
            _Artist(),
            dm,
            scraper=_Scraper(songs=_page(entrees)),
            lire_identite=lambda sid: _de_l_artiste(sid)[sid],
        )
        return res, dm

    def test_ligne_ecartee_et_observation_perimee_retiree(self):
        res, dm = self._lancer({1: 66_193_696})
        assert dm.streams_writes == [] and (1, "kworb") in dm.oublis
        assert res["lignes_ecartees"] == [("Day 'N' Nite", 9_110_682, "Day 'N' Nite")]

    def test_sans_lecture_spotify_la_ligne_reste_ecrite(self):
        res, dm = self._lancer({})
        assert [w[0] for w in dm.streams_writes] == [1]

    def test_second_upload_du_meme_enregistrement_reste_somme(self):
        """« Boulbi » : l'ID propre est AUSSI sur la page — la seconde ligne est
        un autre upload du même morceau, les deux se somment."""
        propre = _entry("Day 'N' Nite", 60_000_000, 9, "PROPRE")
        res, dm = self._lancer({1: 66_193_696}, [propre])
        assert [w[0] for w in dm.streams_writes] == [1] and res["lignes_ecartees"] == []

    def test_compteur_de_la_fiche_sous_un_autre_id_la_petite_ligne_se_somme(self):
        """Mac Miller « Objects in the Mirror » (2026-11-15) : l'ID de la fiche
        (réédition 10th Anniversary) n'est pas sur Kworb, mais une AUTRE ligne au
        même titre porte le compteur qu'il lit (194 M) ; la ligne à 8,7 M est un
        second upload, sommé — plus écartée."""
        relie = _entry("Day 'N' Nite", 66_000_000, 9, "RELIE")
        res, dm = self._lancer({1: 66_193_696}, [relie])
        assert res["lignes_ecartees"] == []
        assert [w[0] for w in dm.streams_writes] == [1]
        assert dm.streams_writes[0][1] == 66_000_000 + 9_110_682

    def test_un_compteur_egal_sous_un_autre_titre_ne_compte_pas(self):
        autre = _entry("Pursuit of Happiness", 66_000_000, 9, "RELIE")
        res, dm = self._lancer({1: 66_193_696}, [autre])
        assert res["lignes_ecartees"] == [("Day 'N' Nite", 9_110_682, "Day 'N' Nite")]

    @pytest.mark.parametrize(
        "lu, autres, ecrites",
        [
            # 967 793 à l'ID de la fiche, 228 781 à la parution que Kworb suit.
            (964_993, [], []),
            # Le même compteur, relevé un autre jour : Kworb reste.
            (240_000, [], [228_781]),
            # Pas encore lu sur Spotify : on ne conclut pas.
            (None, [], [228_781]),
            # L'ID de la fiche est aussi sur la page : les deux se somment.
            (964_993, [("PROPRE", 960_000)], [1_188_781]),
        ],
    )
    def test_une_edition_seule_sur_la_page_n_est_pas_le_compteur(self, lu, autres, ecrites):
        """« Wanna Move » de Big Boi : *Press Play* est deux fois sur Spotify. La
        ligne passe par l'ID de l'édition, que la garde du titre ne voit pas."""
        fiche = _track(1, "Wanna Move", spotify_id="PROPRE")
        fiche.spotify_id_entries = [TrackSpotifyId(spotify_id="EDITION", source="manual")]
        dm = _DataManager([fiche])
        dm.lus = {"spotify_web": {1: lu} if lu else {}, "kworb": {1: 228_781}}
        entrees = [_entry("Wanna Move", 228_781, 28, "EDITION")]
        entrees += [_entry("Wanna Move", st, 9, sid) for sid, st in autres]
        res = update_kworb_streams(
            _Artist(),
            dm,
            scraper=_Scraper(songs=_page(entrees)),
            lire_identite=lambda sid: _de_l_artiste(sid)[sid],
        )
        assert [w[1] for w in dm.streams_writes] == ecrites
        assert ((1, "kworb") in dm.oublis) is not bool(ecrites)
        # Rien à trancher : l'édition est reliée, elle ne compte pas seule.
        assert res["unmatched"] == 0

    @pytest.mark.parametrize("acceptee", [False, True])
    def test_l_id_de_l_edition_accepte_ne_vaut_pas_pour_le_total(self, monkeypatch, acceptee):
        """L'ID de la seconde parution a été accepté à la main le 2026-12-22."""
        monkeypatch.setattr(
            "src.utils.corrections_fiches.ids_acceptes",
            lambda _t: {"EDITION"} if acceptee else set(),
        )
        self.test_une_edition_seule_sur_la_page_n_est_pas_le_compteur(964_993, [], [])

    def test_l_id_d_un_autre_morceau_ne_prend_pas_le_compteur(self):
        """« Nice » de The Game : l'ID de la fiche lit le « Nice » de Chris Brown,
        qui est aussi sur la page ; la ligne de *LAX* reste la bonne."""
        fiche = _track(1, "Nice", spotify_id="FAUX")
        fiche.spotify_id_entries = [TrackSpotifyId(spotify_id="LAX", source="kworb")]
        dm = _DataManager([fiche])
        dm.lus = {"spotify_web": {1: 3_683_505}}
        entrees = [
            _entry("Nice", 1_090_247, 640, "LAX"),
            _entry("Nice", 3_708_919, 900, "EXCLUSIVE"),
        ]
        lignes = [{"title": "Nice", "spotify_id": "LAX"}]
        page = {"LAX", "EXCLUSIVE"}
        lus = dm.lus["spotify_web"]
        assert not editions_seules_sur_la_page(fiche, lignes, 1_090_247, page, lus, entrees)
        assert editions_seules_sur_la_page(fiche, lignes, 1_090_247, page, lus, entrees[:1])

    def test_observation_kworb_d_un_ancien_run_retiree(self):
        """La ligne ne rapproche plus (titre ambigu), mais l'observation Kworb
        d'un run antérieur restait maîtresse à 9 M contre 66 M lus."""
        fiche = _track(1, "Day 'N' Nite", spotify_id="PROPRE")
        dm = _DataManager([fiche])
        dm.lus = {"spotify_web": {1: 66_193_696}, "kworb": {1: 9_110_682}}
        update_kworb_streams(
            _Artist(),
            dm,
            scraper=_Scraper(songs=_page([_entry("Autre", 5, 1, "X")])),
            lire_identite=lambda sid: None,
        )
        assert (1, "kworb") in dm.oublis

    def test_id_propre_lu_plus_bas_que_la_ligne(self):
        """L'ID propre est une petite édition : la ligne reste le compteur."""
        res, dm = self._lancer({1: 50_000})
        assert [w[0] for w in dm.streams_writes] == [1]

    def test_ligne_confirmee_a_la_main_n_est_plus_ecartee(self, monkeypatch):
        """Kanye « Marvin & Chardonnay (10th Anniversary) » : confirmée le
        2026-10-12, écartée à chaque run jusqu'au 2026-10-31."""
        _memoire(monkeypatch, confirmed={"day n nite": 1})
        res, dm = self._lancer({1: 66_193_696})
        assert [w[0] for w in dm.streams_writes] == [1]
        assert res["lignes_ecartees"] == []
        assert not [c for c in res["a_trancher"] if c["detecteur"] == "kworb_ecartee"]


class TestSignalementDecideDepuisLeRun:
    """2026-10-31 : un signalement Kworb vit jusqu'au run suivant ; une
    décision prise entre-temps le règle au panneau (SCH « Solvable »)."""

    @staticmethod
    def _decisions(**data):
        return {"confirmed": {}, "rejected": [], "decisions": {}, **data}

    def test_meme_morceau_confirme(self):
        preuves = {"kworb_title": "Solvable"}
        fiche = _track(1806, "Solvable, Partie 1")
        assert not uk.signalement_resolu("kworb_a_confirmer", preuves, fiche, self._decisions())
        decide = self._decisions(confirmed={"solvable": 1806})
        assert uk.signalement_resolu("kworb_a_confirmer", preuves, fiche, decide)

    def test_variante_a_classer_pas_reglee_par_l_ancien_rejet(self):
        """Kanye « Birthday Song - Chopped Not Slopped » : rejetée sur « même
        morceau ? », reproposée exprès pour la taxonomie des variantes."""
        preuves = {"kworb_title": "Birthday Song - Chopped Not Slopped"}
        fiche = _track(6321, "Birthday Song")
        rejete = self._decisions(rejected=["birthday song chopped not slopped"])
        assert not uk.signalement_resolu("kworb_proposition", preuves, fiche, rejete)
        classee = self._decisions(
            decisions={"birthday song chopped not slopped": {"kind": "rendition", "track_id": 6321}}
        )
        assert uk.signalement_resolu("kworb_proposition", preuves, fiche, classee)

    def test_ligne_ecartee_dont_le_lien_est_confirme(self):
        titre = "Marvin & Chardonnay (10th Anniversary) feat. Kanye West & Roscoe Dash"
        fiche = _track(6356, "Marvin & Chardonnay")
        preuves = {"titre_kworb": titre}
        assert not uk.signalement_resolu("kworb_ecartee", preuves, fiche, self._decisions())
        decide = self._decisions(confirmed={"marvin chardonnay10th anniversary": 6356})
        assert uk.signalement_resolu("kworb_ecartee", preuves, fiche, decide)
        ailleurs = self._decisions(confirmed={"marvin chardonnay10th anniversary": 9})
        assert not uk.signalement_resolu("kworb_ecartee", preuves, fiche, ailleurs)


class TestVarianteAuLibelle:
    """2026-10-31 : le titre Spotify qui porte la MÊME version n'est pas une
    variante — au qualificatif près, ou coupé par Kworb à 99 caractères."""

    @pytest.mark.parametrize(
        "fiche, libelle",
        [
            ("La Gamberge (Live 2006; Version EP)", "La Gamberge - Live 2006"),
            ("Jeune demoiselle (Live 2006; Version EP)", "Jeune Demoiselle - Live 2006"),
            (
                "Cudi the Kid (Lucky Date VIP Drumstep Edit)",
                "Cudi the Kid (feat. Kid Cudi & Travis Barker) (feat. Kid Cudi & Travis "
                "Barker) - Lucky Date VIP Dru",
            ),
        ],
    )
    def test_meme_version(self, fiche, libelle):
        entree = {"title": libelle, "spotify_id": "X"}
        assert not uk.variante_suspecte(entree, _track(1, fiche), {})

    @pytest.mark.parametrize(
        "fiche, libelle",
        [
            ("Heartless (Remix)", "Heartless"),
            ("Marine", "Marine - Version 2006"),
            # Un titre COURT n'est pas coupé : son début ne suffit pas.
            ("Cudi the Kid (Lucky Date VIP Drumstep Edit)", "Cudi the Kid - Lucky Date VIP Dru"),
        ],
    )
    def test_autre_version(self, fiche, libelle):
        entree = {"title": libelle, "spotify_id": "X"}
        assert uk.variante_suspecte(entree, _track(1, fiche), {})


def test_les_fiches_en_role_secondaire_ne_disputent_pas_le_titre():
    """Kanye « Heartless » : l'original et huit reprises (The Fray, KIDZ BOP…)
    depuis e36. Aucune reprise n'est une ligne de SA page Kworb."""
    original = _track(1, "Heartless")
    reprise = _track(2, "Heartless", feat=True, primary="The Fray")
    reprise.secondary_role = "Cover"
    res, dm = _run([original, reprise], [_entry("Heartless", 2_116_371_399, 9, "EDITION")])
    assert [w[0] for w in dm.streams_writes] == [1]


def test_seule_fiche_en_role_secondaire_exige_son_principal_credite():
    """Kanye, 2026-10-10 : seul « Don't Like » de ticklemytip (Kanye auteur)
    portait ce titre — il recevait les 303 M du « Don't Like » de Kanye."""
    disse = _track(1, "Don't Like", feat=True, primary="ticklemytip")
    disse.secondary_role = "Writer"
    kanye = {"name": "Don't Like", "artists": ["Kanye West", "Pusha T"], "duration": 300}
    res, dm = _run([disse], [_entry("Don't Like", 303_604_342, 9, "KANYE")], {"KANYE": kanye})
    assert dm.streams_writes == []
    # Spotify crédite le principal : c'est bien sa ligne.
    sienne = {"name": "Don't Like", "artists": ["ticklemytip", "Kanye West"], "duration": 300}
    res, dm = _run([disse], [_entry("Don't Like", 5, 1, "TMT")], {"TMT": sienne})
    assert [w[0] for w in dm.streams_writes] == [1]


class TestSousTitre:
    """6D (2026-09-24) — la même chanson, un sous-titre d'un côté ou de l'autre."""

    def test_kworb_sans_le_sous_titre_genius(self):
        """Kworb « Make Her Say » / Genius « Make Her Say (I Poke Her Face) »."""
        t = _track(1, "Make Her Say (I Poke Her Face)", feat=True, primary="Kid Cudi")
        res, dm = _run([t], [_entry("Make Her Say", 117_874_444, 9, "X")])
        assert [w[0] for w in dm.streams_writes] == [1]

    def test_un_skit_n_est_rapproche_que_par_son_album(self):
        """Kworb « Skit #1 (Kanye West/Late Registration) » : le sous-titre nomme
        l'album — une intro ou un skit par projet."""
        bon = _track(1, "Skit #1", album="Late Registration")
        res, dm = _run([bon], [_entry("Skit #1 (Kanye West/Late Registration)", 5, 1, "X")])
        assert [w[0] for w in dm.streams_writes] == [1]
        autre = _track(2, "Skit #1", album="The College Dropout")
        res, dm = _run([autre], [_entry("Skit #1 (Kanye West/Late Registration)", 5, 1, "X")])
        assert dm.streams_writes == []

    def test_une_version_n_est_pas_un_sous_titre(self):
        t = _track(1, "Ego")
        res, dm = _run([t], [_entry("Ego (Remix)", 5, 1, "X")])
        assert dm.streams_writes == []


class TestATrancher:
    """Ce que Kworb trouve à trancher, par FICHE, pour le panneau (2026-09-27)."""

    def _codes(self, res):
        return sorted((d["detecteur"], d["morceau"]) for d in res["a_trancher"])

    def test_id_partage_signale_sur_chaque_fiche(self):
        tracks = [
            _track(1, "OUTSIDE", spotify_id="SPX", album="Jackboys 2"),
            _track(2, "outside", spotify_id="SPX", album="Birds in the Trap"),
        ]
        res, _ = _run(tracks, [_entry("outside", 108_000_000, 9, "SPX")])
        assert self._codes(res) == [
            ("kworb_id_partage", "OUTSIDE"),
            ("kworb_id_partage", "outside"),
        ]

    def test_variante_suspecte_avec_sa_fiche_et_ses_streams(self):
        res, _ = _run(
            [_track(1, "Heartless (Remix)", spotify_id="SPH")],
            [_entry("Heartless", 2_109, 9, "SPH")],
        )
        (cas,) = res["a_trancher"]
        assert cas["detecteur"] == "kworb_variante" and cas["track"].id == 1
        assert cas["impact"] == 2_109 and cas["preuves"]["titre_spotify"] == "Heartless"

    def test_ligne_sans_fiche_signalee_au_niveau_artiste(self):
        res, _ = _run([_track(1, "Autre")], [_entry("Inconnu", 500, 1, "SPZ")])
        non_relies = [d for d in res["a_trancher"] if d["detecteur"] == "kworb_non_relie"]
        assert [(d["track"], d["morceau"], d["impact"]) for d in non_relies] == [
            (None, "Inconnu", 500)
        ]


class TestArtisteAbsentDeKworb:
    """404 au comptage : Kworb ne suit pas l'artiste (sous son seuil). Le run
    conseillait de relancer l'Identité, qui avait fait le même constat — une
    boucle (B.B. Jacques, 2026-09-29). On le DIT, sans erreur ni conseil."""

    def test_404_dit_absent_sans_accuser_l_identite(self, caplog):
        scraper = _Scraper(songs=None)
        scraper.absente = True
        dm = _DataManager([])
        with caplog.at_level("INFO"):
            res = update_kworb_streams(_Artist(), dm, scraper=scraper)
        assert res["absent_de_kworb"] is True
        assert "relancer l'étape Identité" not in caplog.text
        assert not [r for r in caplog.records if r.levelname == "ERROR"]
        assert dm.streams_writes == []

    def test_panne_reseau_reste_une_erreur(self, caplog):
        dm = _DataManager([])
        res = update_kworb_streams(_Artist(), dm, scraper=_Scraper(songs=None))
        assert "absent_de_kworb" not in res
        assert "Impossible d'obtenir une page Kworb validée" in caplog.text


def test_le_signalement_d_une_ligne_garde_son_id_sans_changer_de_cle():
    """2026-11-10 : les 8 `kworb_flou` de la base n'avaient pas l'ID Spotify de
    leur ligne — impossible de les rejuger par la durée. L'ID entre aux
    preuves ; la clé du cas (et donc un verdict déjà posé) ne change pas."""
    from types import SimpleNamespace

    from src.utils.cles_revue import cle_du_cas
    from src.utils.update_kworb import preuves_de_ligne

    fiche = SimpleNamespace(id=1, genius_id=42)
    avant = cle_du_cas(fiche, {"titre_kworb": "Just Don't Give a F**"})
    preuves = preuves_de_ligne("Just Don't Give a F**", "5ldt0nAAAAAAAAAAAAAAAA")
    assert preuves["spotify_id"] == "5ldt0nAAAAAAAAAAAAAAAA"
    assert cle_du_cas(fiche, preuves) == avant


class TestMemeCompteurQuUneFicheReliee:
    """2026-11-14 : une ligne Kworb sans fiche au compteur d'une fiche reliée
    du même titre est une autre parution du même enregistrement — rien n'y
    manque (226 M de « Last One Standing … - From Venom », 984 M de « Venom -
    Music From The Motion Picture »)."""

    @staticmethod
    def _f(titre):
        from types import SimpleNamespace

        return SimpleNamespace(title=titre)

    def test_meme_compteur_meme_titre(self):
        from src.utils.update_kworb import compteur_d_une_fiche_reliee

        venom = self._f("Venom")
        reliees = [(venom, 984_069_450), (self._f("Kamikaze"), 500_000_000)]
        ligne = "Venom - Music From The Motion Picture"
        assert compteur_d_une_fiche_reliee(ligne, 984_239_894, reliees) is venom

    def test_autre_compteur_ou_autre_titre(self):
        from src.utils.update_kworb import compteur_d_une_fiche_reliee

        reliees = [(self._f("Venom"), 984_069_450)]
        assert compteur_d_une_fiche_reliee("Venom (Live)", 12_000_000, reliees) is None
        assert compteur_d_une_fiche_reliee("Rap God", 984_069_450, reliees) is None
        assert compteur_d_une_fiche_reliee("Venomous", 984_069_450, reliees) is None

    def test_une_provenance_au_titre_exact_tolere_un_pour_cent(self):
        """2026-12-22 : les deux compteurs sont lus à des semaines d'écart."""
        from src.utils.update_kworb import compteur_d_une_fiche_reliee

        for titre, fiche, ligne, lu in (
            ("Venom - Music From The Motion Picture", "Venom", 988_431_907, 984_069_450),
            ("Real Gangstaz - studio", "Real Gangstaz", 237_651, 236_742),
            (
                "It's On Again (feat. Kendrick Lamar) - From The Amazing Spider-Man 2 Soundtrack",
                "It’s On Again",
                88_356_129,
                87_870_430,
            ),
        ):
            f = self._f(fiche)
            assert compteur_d_une_fiche_reliee(titre, ligne, [(f, lu)]) is f

    def test_sans_provenance_ou_a_plus_d_un_pour_cent(self):
        from src.utils.update_kworb import compteur_d_une_fiche_reliee

        venom = [(self._f("Venom"), 984_069_450)]
        assert compteur_d_une_fiche_reliee("Venom - Live", 988_431_907, venom) is None
        troublesome = [(self._f("Troublesome"), 285_123)]
        assert compteur_d_une_fiche_reliee("Troublesome - studio", 268_316, troublesome) is None


def test_le_generique_remasterise_n_est_pas_l_intro_d_un_autre_disque():
    """Oxmo « Intro - Remasterisé » (165 k) allait à l'« Intro » de *Lafiya
    Sessions*, qui a son propre ID (2026-12-22)."""
    from types import SimpleNamespace

    from src.utils.update_kworb import _generique_d_un_autre_disque

    def fiche(titre, sid):
        return SimpleNamespace(title=titre, spotify_id=sid, spotify_id_entries=[])

    assert _generique_d_un_autre_disque("b", fiche("Intro", "a"))
    assert not _generique_d_un_autre_disque("a", fiche("Intro", "a"))
    assert not _generique_d_un_autre_disque("b", fiche("Intro", None))
    assert not _generique_d_un_autre_disque("b", fiche("Balance la sauce", "a"))


def test_une_page_embed_ne_se_lit_qu_une_fois_par_run():
    """E17 de la revue du 2026-12-22 ; un échec, lui, se redemande."""
    from src.utils.update_kworb import _avec_memoire

    appels = []

    def lire(sid):
        appels.append(sid)
        return None if sid == "panne" else {"name": sid}

    lire_une_fois = _avec_memoire(lire)
    assert lire_une_fois("a") == {"name": "a"} == lire_une_fois("a")
    assert lire_une_fois("panne") is None is lire_une_fois("panne")
    assert appels == ["a", "panne", "panne"]


class TestDeciderNEcritRien:
    """Le comptage sépare lire, décider, écrire (remaniement du 2026-12-24)."""

    ENTREES = [
        _entry("Alpha", 1000, spotify_id="A"),
        _entry("Alpha - Live", 300, spotify_id="B"),
        _entry("Inconnu au bataillon", 50, spotify_id="C"),
    ]

    def _dm(self):
        return _DataManager([_track(1, "Alpha", spotify_id="A")])

    def test_la_decision_est_prete_avant_la_premiere_ecriture(self):
        dm, result = self._dm(), uk._bilan_vide()
        lu = uk._lire_pour_compter(_Artist(), dm, _page(self.ENTREES), lambda _s: None, None)
        decision = uk._decider_comptage(lu, result)
        assert decision.compteurs == {1: {"streams": 1000, "daily": 10}}
        assert [r.entry["title"] for r in decision.au_fil] == ["Alpha - Live"]
        assert not (dm.streams_writes or dm.variant_writes or dm.oublis or dm.totals)

    def test_aucune_decision_ne_recoit_le_data_manager(self):
        """Une décision qui le prendrait en argument pourrait écrire."""
        import ast
        import inspect

        arbre = ast.parse(inspect.getsource(uk))
        decisions = [
            f
            for f in arbre.body
            if isinstance(f, ast.FunctionDef)
            and f.name.startswith(("_decider_", "_par_", "observations_a_retirer", "rapprocher"))
        ]
        assert len(decisions) >= 12
        fautives = [
            f.name
            for f in decisions
            if any(
                isinstance(n, ast.Name | ast.arg) and "data_manager" in ast.dump(n)
                for n in ast.walk(f)
            )
        ]
        assert fautives == []

    def test_une_rendition_non_ecrite_est_une_ligne_sans_fiche(self):
        dm = self._dm()
        dm.record_variant_streams = lambda *a, **k: False
        res = update_kworb_streams(_Artist(), dm, scraper=_Scraper(songs=_page(self.ENTREES)))
        assert res["renditions_rattachees"] == []
        assert res["unmatched_titles"] == ["Alpha - Live", "Inconnu au bataillon"]


class TestPageSpotifyMuette:
    """Everlast « Weakness », 2026-12-24 : la page de la seconde ligne n'a pas
    répondu, ses 1,35 M se sont ajoutés aux 0,54 M du morceau (P1)."""

    LIGNES = (("Weakness", 542_209, "PROPRE"), ("Weakness", 1_346_319, "AUTRE"))

    def _lancer(self, identites, *editions):
        fiche = _track(1, "Weakness", spotify_id="PROPRE")
        fiche.spotify_id_entries = [TrackSpotifyId(spotify_id=e, source="manual") for e in editions]
        acoustique = _track(2, "Weakness (Acoustic)")
        fiche.duration, acoustique.duration = 306, 232
        lignes = [_entry(t, st, 1, sid) for t, st, sid in self.LIGNES]
        return _run([fiche, acoustique], lignes, identites)

    def test_une_page_muette_laisse_le_compteur(self):
        res, dm = self._lancer(_de_l_artiste("PROPRE"))
        assert dm.streams_writes == [] and dm.oublis == []
        assert res["abstentions"] == ["Weakness"]

    def test_la_page_lue_rend_la_ligne_a_l_acoustique(self):
        autre = {"AUTRE": {"name": "Weakness", "artists": ["Jul"], "duration": 232}}
        res, dm = self._lancer(_de_l_artiste("PROPRE") | autre)
        assert sorted(w[:2] for w in dm.streams_writes) == [(1, 542_209), (2, 1_346_319)]
        assert res["abstentions"] == []

    def test_un_id_deja_a_la_fiche_n_a_rien_a_prouver(self):
        _, dm = self._lancer({}, "AUTRE")
        assert [w[:2] for w in dm.streams_writes] == [(1, 1_888_528)]

    def test_une_page_qui_repond_sans_morceau_est_une_reponse(self, monkeypatch):
        """Un ID disparu : sa page gardée ne dit rien, l'attendre ne servirait à rien."""
        monkeypatch.setattr(uk, "_page_embed_gardee", lambda _sid: "<html></html>")
        _, dm = self._lancer({})
        assert [w[:2] for w in dm.streams_writes] == [(1, 1_888_528)]

    def test_l_etape_le_dit(self):
        from src.services.runtime import Bilan
        from src.services.streams import _dire_l_echec

        bilan = Bilan()
        _dire_l_echec(bilan, "Kworb", {"abstentions": ["Weakness"]})
        assert not bilan.complete and "muette" in bilan.motif
