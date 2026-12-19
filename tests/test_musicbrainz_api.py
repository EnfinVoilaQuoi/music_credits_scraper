"""Client MusicBrainz — la logique qui décide QUI est qui (lot 3).

Aucun réseau. Les fragments de réponse ci-dessous sont des extraits AUTHENTIQUES
relevés sur l'API le 2026-09-07 (IAM, Akhenaton, la requête « Swing ») : ce sont
eux qui ont dicté les trois décisions du module, ils servent donc à les geler.
"""

import pytest

from src.api.musicbrainz_api import (
    MEMBRE_DE_GROUPE,
    CandidatArtiste,
    autres_preuves,
    candidats_exacts,
    compter_albums_communs,
    departager,
    relations_membre,
)
from src.utils.title_matching import normalize_title

# ── Extraits réels ───────────────────────────────────────────────────────────

#: Ce que rend la requête `artist:"Swing"` — l'ordre est celui de MusicBrainz.
_CANDIDATS_SWING = [
    {"id": "m0", "name": "Swing Out Sister", "country": "GB", "score": 100},
    {"id": "m1", "name": "Dutch Swing College Band", "country": "NL", "score": 96},
    {"id": "m2", "name": "Swing", "type": "Group", "country": "HK", "score": 90},
    {"id": "m3", "name": "Diablo Swing Orchestra", "country": "SE", "score": 81},
    {
        "id": "m4",
        "name": "Swing",
        "type": "Person",
        "country": "BE",
        "score": 85,
        "disambiguation": "Belgian rapper Siméon Zuyten",
    },
]

#: IAM interrogé en tant que GROUPE : direction backward, la cible est le membre.
_IAM = {
    "name": "IAM",
    "type": "Group",
    "relations": [
        {
            "type": "member of band",
            "type-id": MEMBRE_DE_GROUPE,
            "direction": "backward",
            "begin": "1989-10",
            "end": "2009",
            "ended": True,
            "artist": {"id": "a-freeman", "name": "Freeman", "type": "Person"},
        },
        {
            "type": "collaboration",
            "type-id": "autre-uuid",
            "direction": "backward",
            "artist": {"id": "a-x", "name": "Quelqu'un", "type": "Person"},
        },
    ],
}

#: Akhenaton interrogé en tant que PERSONNE : direction forward, la cible est le groupe.
_AKHENATON = {
    "name": "Akhenaton",
    "type": "Person",
    "relations": [
        {
            "type": "member of band",
            "type-id": MEMBRE_DE_GROUPE,
            "direction": "forward",
            "begin": None,
            "end": None,
            "ended": False,
            "artist": {"id": "a-iam", "name": "IAM", "type": "Group"},
        }
    ],
}


class TestCandidatsExacts:
    """L'égalité EXACTE, et non `names_match_as_words`.

    Le prédicat par mots entiers est le bon outil ailleurs — il sauve « Jul »
    face à « Jul & SCH ». Ici son relâchement est fatal : mesuré sur la vraie
    requête « Swing », il accepte 17 artistes étrangers.
    """

    def test_les_noms_englobants_sont_ecartes(self):
        retenus = [a["name"] for a in candidats_exacts("Swing", _CANDIDATS_SWING)]
        assert retenus == ["Swing", "Swing"]
        assert "Swing Out Sister" not in retenus
        assert "Diablo Swing Orchestra" not in retenus

    def test_lapostrophe_et_la_casse_ne_font_pas_obstacle(self):
        """Notre base écrit « Shurik'N », MusicBrainz « Shurik’n »."""
        candidats = [{"id": "x", "name": "Shurik’n"}]
        assert candidats_exacts("Shurik'N", candidats) == candidats

    def test_les_accents_non_plus(self):
        assert candidats_exacts("Felé Flingue", [{"id": "x", "name": "Félé Flingue"}])

    def test_nom_vide(self):
        assert candidats_exacts("", _CANDIDATS_SWING) == []

    def test_candidat_sans_nom_ignore(self):
        assert candidats_exacts("Swing", [{"id": "x"}]) == []


class TestRelationsMembre:
    """La direction est RELATIVE à l'entité interrogée — le piège de l'API."""

    def test_depuis_le_groupe_la_cible_est_un_membre(self):
        (rel,) = relations_membre(_IAM)
        assert rel.kind == "has_member"
        assert (rel.nom, rel.mbid) == ("Freeman", "a-freeman")
        assert (rel.begin, rel.end, rel.ended) == ("1989-10", "2009", True)

    def test_depuis_la_personne_la_cible_est_le_groupe(self):
        (rel,) = relations_membre(_AKHENATON)
        assert rel.kind == "member_of"
        assert rel.nom == "IAM"
        assert rel.ended is False

    def test_les_autres_types_de_relation_sont_ignores(self):
        """`collaboration` et `founder` cohabitent dans la même liste."""
        assert len(relations_membre(_IAM)) == 1

    def test_le_filtrage_porte_sur_luuid_pas_sur_le_libelle(self):
        """Le libellé est du texte d'interface, l'UUID est le contrat."""
        renomme = {
            "relations": [
                {
                    "type": "membre du groupe",  # libellé traduit
                    "type-id": MEMBRE_DE_GROUPE,
                    "direction": "forward",
                    "artist": {"id": "a", "name": "Groupe"},
                }
            ]
        }
        assert len(relations_membre(renomme)) == 1

    def test_une_relation_sans_cible_exploitable_est_ecartee(self):
        bancale = {
            "relations": [
                {"type-id": MEMBRE_DE_GROUPE, "direction": "forward", "artist": {"name": "X"}}
            ]
        }
        assert relations_membre(bancale) == []

    def test_aucune_relation(self):
        assert relations_membre({}) == []
        assert relations_membre({"relations": None}) == []


class TestOracleAlbums:
    def test_recouvrement_normalise(self):
        detail = {"release-groups": [{"title": "ALT F4"}, {"title": "Au Revoir Siméon"}]}
        assert compter_albums_communs(detail, {"alt f4", "au revoir simeon"}) == 2

    def test_aucun_album_de_notre_cote(self):
        """Sans base de comparaison, l'oracle ne dit RIEN — il ne rend pas 0
        comme un verdict, il est simplement muet."""
        assert compter_albums_communs({"release-groups": [{"title": "X"}]}, set()) == 0

    def test_candidat_sans_discographie(self):
        assert compter_albums_communs({}, {"alt f4"}) == 0


class TestDepartager:
    """Même règle que le départage des canaux YTM : pluralité NETTE ou rien."""

    def _c(self, nom, communs):
        return CandidatArtiste(mbid=nom, nom=nom, albums_communs=communs)

    def test_le_recouvrement_designe_le_bon_homonyme(self):
        """Le cas mesuré : 8 homonymes exacts pour « Swing », seul le rappeur
        belge a des albums communs — alors que le score classait premier un duo
        de Hong Kong."""
        retenu = departager([self._c("hk", 0), self._c("be", 3), self._c("us", 0)])
        assert retenu.nom == "be"

    def test_un_seul_candidat_sans_rien_a_comparer_passe(self):
        """Base sans album : rien à lui opposer, le seul candidat reste admis."""
        assert departager([self._c("seul", 0)]).nom == "seul"
        assert departager([self._c("seul", 0)], a_comparer=False).nom == "seul"

    def test_egalite_en_tete_non_tranchee(self):
        """L'ordre y serait arbitraire, et se tromper produit des relations
        crédibles vers quelqu'un d'autre."""
        assert departager([self._c("a", 2), self._c("b", 2)]) is None

    def test_aucun_recouvrement_du_tout(self):
        assert departager([self._c("a", 0), self._c("b", 0)]) is None

    def test_aucun_candidat(self):
        assert departager([]) is None


class TestContratDuModule:
    def test_luuid_de_member_of_band_est_gele(self):
        """Relevé sur l'API réelle. S'il change, tout le lot 3 devient muet —
        mieux vaut un test rouge qu'un silence."""
        assert MEMBRE_DE_GROUPE == "5be4c609-9afa-4ea0-910b-12ffb71e3821"

    @pytest.mark.parametrize("champ", ["User-Agent"])
    def test_len_tete_identifiante_est_posee(self, champ):
        """Sans elle, l'API rend 503 — mesuré. C'est le contrat, pas une politesse."""
        from src.api.musicbrainz_api import MusicBrainzAPI

        api = MusicBrainzAPI()
        try:
            ua = api.session.headers[champ]
        finally:
            api.close()
        assert "MusicCreditsScraper" in ua
        assert "(" in ua and ")" in ua  # contact exigé par MusicBrainz


# ── Transport : le 503 est un ALÉA, pas un verdict ───────────────────────────


class _Reponse:
    def __init__(self, status, payload=None, retry_after=None):
        self.status_code = status
        self._payload = payload
        self.headers = {} if retry_after is None else {"Retry-After": retry_after}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


def _client(monkeypatch, reponses):
    """Client dont la session sert `reponses` dans l'ordre, sans réseau ni attente."""
    import src.api.musicbrainz_api as mb

    monkeypatch.setattr(mb.time, "sleep", lambda s: None)
    api = mb.MusicBrainzAPI()
    file = list(reponses)
    api.session.get = lambda *a, **k: file.pop(0)
    return api, file


class TestReessaiSur503:
    """Mesuré le 2026-09-15 : à cadence respectée, 3 lookups sur 6 rendaient
    « server is currently busy » avec `Retry-After: 0`. Un lookup en 503 sauté
    (`continue`) faisait disparaître le SEUL homonyme exact de Kid Cudi, et la
    GUI concluait « ambiguïté » sur un aléa de transport."""

    def test_un_503_puis_200_rend_le_200(self, monkeypatch):
        api, file = _client(
            monkeypatch, [_Reponse(503, retry_after="0"), _Reponse(200, {"name": "Kid Cudi"})]
        )
        assert api.details_artiste("mbid")["name"] == "Kid Cudi"
        assert file == []

    def test_503_persistant_leve_et_ne_rend_jamais_none(self, monkeypatch):
        from src.api.musicbrainz_api import _TENTATIVES, MusicBrainzSature

        api, file = _client(monkeypatch, [_Reponse(503)] * (_TENTATIVES + 2))
        with pytest.raises(MusicBrainzSature):
            api.details_artiste("mbid")
        assert len(file) == 2  # exactement _TENTATIVES essais, pas un de plus

    def test_recherche_saturee_leve_plutot_que_liste_vide(self, monkeypatch):
        """`[]` se lirait « aucun artiste de ce nom » : un verdict, sur une panne."""
        from src.api.musicbrainz_api import _TENTATIVES, MusicBrainzSature

        api, _ = _client(monkeypatch, [_Reponse(503)] * _TENTATIVES)
        with pytest.raises(MusicBrainzSature):
            api.rechercher_artiste("Kid Cudi")

    def test_resoudre_propage_la_saturation_au_lieu_de_conclure_ambigu(self, monkeypatch):
        from src.api.musicbrainz_api import _TENTATIVES, MusicBrainzSature

        recherche = _Reponse(
            200, {"artists": [{"id": "e0e1", "name": "Kid Cudi", "type": "Person"}]}
        )
        api, _ = _client(monkeypatch, [recherche] + [_Reponse(503)] * _TENTATIVES)
        with pytest.raises(MusicBrainzSature):
            api.resoudre_artiste("Kid Cudi", set())

    def test_un_seul_homonyme_dont_le_lookup_passe_au_2e_essai_est_retenu(self, monkeypatch):
        recherche = _Reponse(
            200, {"artists": [{"id": "e0e1", "name": "Kid Cudi", "type": "Person"}]}
        )
        lookup = _Reponse(200, {"name": "Kid Cudi", "relations": [], "release-groups": []})
        api, _ = _client(monkeypatch, [recherche, _Reponse(503), lookup])
        assert api.resoudre_artiste("Kid Cudi", set()).mbid == "e0e1"

    def test_autre_erreur_http_nest_pas_reessayee(self, monkeypatch):
        api, file = _client(monkeypatch, [_Reponse(404), _Reponse(200, {})])
        with pytest.raises(RuntimeError, match="HTTP 404"):
            api.details_artiste("mbid")
        assert len(file) == 1


class TestCandidatSeulSansPreuve:
    """Swing (rap FR), 2026-11-22 : seul candidat au nom exact, un duo de Hong
    Kong sans album commun — profil Spotify, membres (Eric Kwok, Jerald Chan)
    et alias « Snowman » posés chez le rappeur."""

    def _c(self, nom, communs):
        return CandidatArtiste(mbid=nom, nom=nom, albums_communs=communs)

    def test_seul_sans_album_commun_est_refuse_quand_la_base_compare(self):
        assert departager([self._c("hk", 0)], a_comparer=True) is None

    def test_seul_avec_un_album_commun_est_accepte(self):
        assert departager([self._c("be", 1)], a_comparer=True).nom == "be"

    def test_resoudre_refuse_le_seul_homonyme_sans_album_commun(self, monkeypatch):
        recherche = _Reponse(200, {"artists": [{"id": "hk", "name": "Swing", "type": "Group"}]})
        lookup = _Reponse(
            200,
            {
                "name": "Swing",
                "relations": [],
                "release-groups": [{"title": "Snowman"}],
            },
        )
        api, _ = _client(monkeypatch, [recherche, lookup])
        assert api.resoudre_artiste("Swing", {normalize_title("Marée noire")}) is None

    def test_resoudre_accepte_le_seul_homonyme_qui_partage_un_album(self, monkeypatch):
        recherche = _Reponse(200, {"artists": [{"id": "be", "name": "Swing", "type": "Person"}]})
        lookup = _Reponse(
            200, {"name": "Swing", "relations": [], "release-groups": [{"title": "Marée noire"}]}
        )
        api, _ = _client(monkeypatch, [recherche, lookup])
        assert api.resoudre_artiste("Swing", {normalize_title("Marée noire")}).mbid == "be"

    def test_seul_avec_une_autre_preuve_est_accepte(self):
        seul = CandidatArtiste(mbid="crs", nom="crs", preuves=["single:Us Placers"])
        assert departager([seul], a_comparer=True) is seul

    def test_une_preuve_ne_departage_pas_plusieurs_homonymes(self):
        """Les preuves hors albums ne servent qu'au candidat SEUL : le
        départage des homonymes reste celui des albums."""
        a = CandidatArtiste(mbid="a", nom="a", preuves=["single:X"])
        b = CandidatArtiste(mbid="b", nom="b")
        assert departager([a, b], a_comparer=True) is None


class TestAutresPreuves:
    """Mesuré sur le brut le 2026-11-22 : les trois justes que l'exigence
    d'un album commun aurait perdus."""

    def test_single_au_titre_d_un_morceau(self):
        """Child Rebel Soldier, THE SCOTTS : des singles, aucun album."""
        detail = {
            "release-groups": [
                {"title": "Us Placers", "primary-type": "Single"},
                {"title": "Shrink", "primary-type": "Single"},
            ]
        }
        titres = {normalize_title("Us Placers"), normalize_title("Engine Light")}
        assert autres_preuves(detail, nos_titres=titres) == ["single:Us Placers"]

    def test_un_album_au_titre_d_un_morceau_ne_prouve_pas(self):
        """Swing de Hong Kong : « On Fire », « For Sale »… sont des albums ;
        un morceau homonyme chez le rappeur ne prouverait rien."""
        detail = {"release-groups": [{"title": "On Fire", "primary-type": "Album"}]}
        assert autres_preuves(detail, nos_titres={normalize_title("On Fire")}) == []

    def test_profil_spotify_ou_discogs_deja_connu(self):
        """Karlit & Kabok : l'album s'écrit « eskalier » chez MusicBrainz, mais
        la fiche lie le profil Spotify que la base tient pour le duo."""
        detail = {
            "relations": [
                {"url": {"resource": "https://open.spotify.com/artist/5CoxowK3mnGyw6jx6Uszi2"}},
                {"url": {"resource": "https://www.discogs.com/artist/1030931"}},
            ]
        }
        assert autres_preuves(
            detail, profils_spotify={"5CoxowK3mnGyw6jx6Uszi2"}, profils_discogs={1030931}
        ) == ["spotify:5CoxowK3mnGyw6jx6Uszi2", "discogs:1030931"]
        assert autres_preuves(detail, profils_spotify={"6LdLJ6nh1qFyveuaXwxdXQ"}) == []

    def test_resoudre_accepte_le_seul_homonyme_par_son_single(self, monkeypatch):
        recherche = _Reponse(
            200, {"artists": [{"id": "sc", "name": "THE SCOTTS", "type": "Group"}]}
        )
        lookup = _Reponse(
            200,
            {
                "name": "THE SCOTTS",
                "relations": [],
                "release-groups": [{"title": "THE SCOTTS", "primary-type": "Single"}],
            },
        )
        api, _ = _client(monkeypatch, [recherche, lookup])
        retenu = api.resoudre_artiste(
            "THE SCOTTS",
            {normalize_title("Fortnite Present: Astronomical")},
            nos_titres={normalize_title("THE SCOTTS")},
        )
        assert retenu.mbid == "sc"


class TestVerdictDUsage:
    """Avant le 2026-09-29, un succès n'était jamais déclaré et `_get` ne
    relevait aucune tentative : tous les appels réussis sortaient
    `indeterminate` (15 sur 15 le 29/09), le panneau ne voyait rien."""

    @pytest.fixture(autouse=True)
    def _propre(self):
        from src.observability import source_usage as su

        su.reset()
        su.set_sink(None)
        yield
        su.reset()
        su.set_sink(None)

    def _verdicts(self):
        from src.observability import source_usage as su

        return [(v.issue, v.attempts) for v in su.flush()]

    def test_recherche_reussie_est_ok(self, monkeypatch):
        from src.observability.issues import IssueKind

        api, _ = _client(monkeypatch, [_Reponse(200, {"artists": [{"id": "e0e1"}]})])
        api.rechercher_artiste("Kid Cudi")
        assert self._verdicts() == [(IssueKind.OK, 1)]

    def test_recherche_vide_est_absent(self, monkeypatch):
        from src.observability.issues import IssueKind

        api, _ = _client(monkeypatch, [_Reponse(200, {"artists": []})])
        api.rechercher_artiste("Personne")
        assert self._verdicts() == [(IssueKind.ABSENT, 1)]

    def test_lookup_reussi_apres_un_503_est_ok(self, monkeypatch):
        """Le 503 compte comme tentative bridée ; le verdict reste le succès."""
        from src.observability.issues import IssueKind

        api, _ = _client(monkeypatch, [_Reponse(503, retry_after="0"), _Reponse(200, {})])
        api.details_artiste("mbid")
        assert self._verdicts() == [(IssueKind.OK, 2)]

    def test_503_persistant_est_bride(self, monkeypatch):
        from src.api.musicbrainz_api import _TENTATIVES, MusicBrainzSature
        from src.observability.issues import IssueKind

        api, _ = _client(monkeypatch, [_Reponse(503)] * _TENTATIVES)
        with pytest.raises(MusicBrainzSature):
            api.details_artiste("mbid")
        assert self._verdicts() == [(IssueKind.THROTTLED, _TENTATIVES)]


class TestReessaiSurCoupure:
    """Une connexion fermée sans réponse est un aléa, comme le 503 : 27 runs de
    lot rendus incomplets par une seule coupure (Future, Josman, Logic…)."""

    @staticmethod
    def _api(monkeypatch, suite):
        import src.api.musicbrainz_api as mb

        monkeypatch.setattr(mb.time, "sleep", lambda s: None)
        api = mb.MusicBrainzAPI()
        file = list(suite)

        def get(*a, **k):
            rendu = file.pop(0)
            if isinstance(rendu, Exception):
                raise rendu
            return rendu

        api.session.get = get
        return api, file

    def test_une_coupure_puis_200_rend_le_200(self, monkeypatch):
        import requests

        suite = [requests.ConnectionError("coupée"), _Reponse(200, {"name": "Future"})]
        api, file = self._api(monkeypatch, suite)
        assert api.details_artiste("mbid")["name"] == "Future"
        assert file == []

    @pytest.mark.parametrize("statut", [500, 502, 504])
    def test_une_erreur_passagere_du_serveur_puis_200(self, monkeypatch, statut):
        suite = [_Reponse(statut), _Reponse(200, {"name": "Fababy"})]
        api, file = self._api(monkeypatch, suite)
        assert api.details_artiste("mbid")["name"] == "Fababy"
        assert file == []

    def test_une_erreur_500_persistante_leve(self, monkeypatch):
        from src.api.musicbrainz_api import _ATTENTES_COUPURE

        api, file = self._api(monkeypatch, [_Reponse(500)] * 6)
        with pytest.raises(RuntimeError, match="HTTP 500"):
            api.details_artiste("mbid")
        assert len(file) == 6 - (len(_ATTENTES_COUPURE) + 1)

    def test_une_coupure_persistante_leve(self, monkeypatch):
        import requests

        from src.api.musicbrainz_api import _ATTENTES_COUPURE

        api, file = self._api(monkeypatch, [requests.ConnectionError("coupée")] * 6)
        with pytest.raises(requests.ConnectionError):
            api.details_artiste("mbid")
        assert len(file) == 6 - (len(_ATTENTES_COUPURE) + 1)

    def test_le_rejeu_hors_ligne_ne_reessaie_pas(self, monkeypatch):
        import requests

        from src.persistence import brut

        monkeypatch.setattr(brut, "rejeu_actif", lambda: True)
        api, file = self._api(monkeypatch, [requests.ConnectionError("brut absent")] * 3)
        with pytest.raises(requests.ConnectionError):
            api.details_artiste("mbid")
        assert len(file) == 2


class TestRetryAfter:
    def test_attentes_croissantes(self):
        """2026-12-01 : 4 essais en ~5 s abandonnaient sur une saturation passagère."""
        from src.api.musicbrainz_api import _ATTENTES_503, _INTERVALLE_MIN_S, _retry_after

        assert _retry_after("0", 1) == max(_ATTENTES_503[0], _INTERVALLE_MIN_S)
        assert _retry_after(None, 2) == _ATTENTES_503[1]
        assert _retry_after("n'importe quoi", 3) == _ATTENTES_503[2]
        attentes = [_retry_after("0", e) for e in range(1, len(_ATTENTES_503) + 1)]
        assert attentes == sorted(attentes) and sum(attentes) >= 60

    def test_honore_un_delai_plus_long(self):
        from src.api.musicbrainz_api import _retry_after

        assert _retry_after("500", 1) == 500.0

    def test_les_essais_attendent_de_plus_en_plus(self, monkeypatch):
        import src.api.musicbrainz_api as mb

        attentes = []
        api, _ = _client(monkeypatch, [_Reponse(503)] * mb._TENTATIVES)
        monkeypatch.setattr(mb.time, "sleep", attentes.append)
        with pytest.raises(mb.MusicBrainzSature):
            api.details_artiste("mbid")
        longues = [a for a in attentes if a >= 2]
        assert longues == list(mb._ATTENTES_503)


class TestAliasNomDArtiste:
    """2026-09-28 : MusicBrainz a renommé Kanye West « Ye » ; un alias de type
    « Artist name » vaut le nom, pas un « Search hint » ni un « Legal name »."""

    def test_alias_nom_d_artiste_accepte(self):
        from src.api.musicbrainz_api import candidats_exacts

        ye = {
            "name": "Ye",
            "aliases": [
                {"name": "Kanye West", "type": "Artist name"},
                {"name": "KanYeWest", "type": "Search hint"},
            ],
        }
        assert candidats_exacts("Kanye West", [ye]) == [ye]

    def test_indice_de_recherche_et_etat_civil_refuses(self):
        from src.api.musicbrainz_api import candidats_exacts

        autre = {
            "name": "Quelqu'un",
            "aliases": [
                {"name": "Kanye West", "type": "Search hint"},
                {"name": "Kanye West", "type": "Legal name"},
            ],
        }
        assert candidats_exacts("Kanye West", [autre]) == []


def test_discogs_ids_des_relations_d_url():
    """Les pages Discogs liées (`inc=url-rels`), sans doublon ; les autres
    liens (site officiel, Wikidata) ne comptent pas."""
    from src.api.musicbrainz_api import discogs_ids_de

    detail = {
        "relations": [
            {"type": "discogs", "url": {"resource": "https://www.discogs.com/artist/6244752"}},
            {"type": "discogs", "url": {"resource": "https://www.discogs.com/artist/42-Isha"}},
            {"type": "wikidata", "url": {"resource": "https://www.wikidata.org/wiki/Q1"}},
            {"type": "member of band", "target-type": "artist"},
            {"type": "discogs", "url": {"resource": "https://www.discogs.com/artist/6244752"}},
        ]
    }
    assert discogs_ids_de(detail) == [42, 6244752]
    assert discogs_ids_de({}) == []


def test_spotify_ids_des_relations_d_url():
    """Les profils Spotify que la fiche lie, souvent plusieurs quand Spotify a
    dédoublé l'artiste : référence du garde des homonymes (2026-10-14)."""
    from src.api.musicbrainz_api import spotify_ids_de

    detail = {
        "relations": [
            {
                "type": "free streaming",
                "url": {"resource": "https://open.spotify.com/artist/6dbdXbyAWk2qx8Qttw0knR"},
            },
            {
                "type": "free streaming",
                "url": {
                    "resource": "https://open.spotify.com/intl-fr/artist/0wNxmIGMOHdCqfFWlDOLV0"
                },
            },
            {"type": "free streaming", "url": {"resource": "https://open.spotify.com/album/x"}},
            {"type": "discogs", "url": {"resource": "https://www.discogs.com/artist/42"}},
        ]
    }
    assert spotify_ids_de(detail) == ["0wNxmIGMOHdCqfFWlDOLV0", "6dbdXbyAWk2qx8Qttw0knR"]
    assert spotify_ids_de({}) == []


# ── Parution par code-barres (2026-10-14) ────────────────────────────────────


class TestParutionsParCodeBarres:
    """MusicBrainz relie les plateformes par le code-barres : la page d'une
    parution lie l'album Spotify, Deezer et Apple de CETTE édition."""

    def test_albums_lies(self):
        from src.api.musicbrainz_api import albums_lies

        detail = {
            "relations": [
                {"url": {"resource": "https://open.spotify.com/album/4kS7bSuU0Jm9LYMosFU2x5"}},
                {"url": {"resource": "https://www.deezer.com/album/486213345"}},
                {"url": {"resource": "https://music.apple.com/fr/album/adc/1707009275"}},
                {"url": {"resource": "https://itunes.apple.com/fr/album/id1471847163"}},
                {"url": {"resource": "https://tidal.com/album/1"}},
            ]
        }
        assert albums_lies(detail) == {
            "apple_music": ["1471847163", "1707009275"],
            "deezer": ["486213345"],
            "spotify": ["4kS7bSuU0Jm9LYMosFU2x5"],
        }

    def test_seul_le_meme_code_barres_est_retenu(self, monkeypatch):
        """La recherche Lucene rend aussi des voisins : vérifié par clé, et
        l'UPC-A Deezer retrouve l'EAN-13 de MusicBrainz."""
        recherche = _Reponse(
            200,
            {
                "releases": [
                    {"id": "m1", "title": "ADC", "barcode": "03701421546227"},
                    {"id": "m2", "title": "Autre", "barcode": "3701421546228"},
                ]
            },
        )
        lookup = _Reponse(
            200, {"relations": [{"url": {"resource": "https://www.deezer.com/album/486213345"}}]}
        )
        api, file = _client(monkeypatch, [recherche, lookup])
        assert api.parutions_par_code_barres("3701421546227") == [
            {
                "mbid": "m1",
                "titre": "ADC",
                "barcode": "03701421546227",
                "albums": {"deezer": ["486213345"]},
                "live": False,
            }
        ]
        assert file == []

    def test_inconnu_ou_pas_un_code_barres(self, monkeypatch):
        api, file = _client(monkeypatch, [_Reponse(200, {"releases": []})])
        assert api.parutions_par_code_barres("859733291991") == []
        assert api.parutions_par_code_barres("LC 0979") == []
        assert file == []


class TestArtisteSansGenius:
    """Les lectures des parutions hors plateformes (2026-12-19) : l'artiste par
    le LIEN de son profil donné à la main, puis ses parutions."""

    @staticmethod
    def _api(monkeypatch, reponses):
        import src.api.musicbrainz_api as mb

        api = mb.MusicBrainzAPI()
        appels = []

        def get(chemin, params):
            appels.append((chemin, dict(params)))
            rendu = reponses.pop(0)
            if isinstance(rendu, Exception):
                raise rendu
            return rendu

        monkeypatch.setattr(api, "_get", get)
        return api, appels

    def test_le_lien_designe_un_seul_artiste(self, monkeypatch):
        lie = {"relations": [{"artist": {"id": "4150ce83", "name": "Redbong"}}]}
        api, appels = self._api(monkeypatch, [lie])
        assert api.artiste_par_lien("https://www.discogs.com/artist/442813") == "4150ce83"
        assert appels[0][1]["resource"] == "https://www.discogs.com/artist/442813"

    def test_deux_artistes_lies_ne_designent_personne(self, monkeypatch):
        deux = {"relations": [{"artist": {"id": "a"}}, {"artist": {"id": "b"}}]}
        api, _ = self._api(monkeypatch, [deux])
        assert api.artiste_par_lien("https://open.spotify.com/artist/x") is None

    def test_une_adresse_inconnue_n_est_pas_une_panne(self, monkeypatch):
        import requests

        erreur = requests.HTTPError(response=type("R", (), {"status_code": 404})())
        api, _ = self._api(monkeypatch, [erreur])
        assert api.artiste_par_lien("https://open.spotify.com/artist/x") is None

    def test_les_parutions_par_pages_de_25(self, monkeypatch):
        page = lambda n: {
            "releases": [{"id": str(i)} for i in range(n)],
            "release-count": 30,
        }  # noqa: E731
        api, appels = self._api(monkeypatch, [page(25), page(5)])
        assert len(api.parutions_de_l_artiste("4150ce83")) == 30
        assert [p["offset"] for _, p in appels] == [0, 25]
        assert "recordings" in appels[0][1]["inc"]
