"""Extraction des crédits depuis Discogs (`discogs_api`).

141 statements non couverts (32 %). Discogs est la source la plus riche en
crédits d'ingénierie et d'instruments : sa table de correspondance
rôle Discogs → `CreditRole` décide de la façon dont chaque contribution est
classée en base. Une correspondance ratée ne perd pas la donnée, elle la range
en « OTHER » — invisible dans les regroupements par rôle.

Aucun réseau : `DiscogsClient.__new__` + de faux objets `Release` reproduisant
la forme de `discogs_client` (attributs + le dict `data` des crédits).
"""

import pytest

from src.api.discogs_api import DiscogsClient
from src.models import Artist, Track
from src.models.track import Credit, CreditRole
from src.utils.credit_roles import _DISCOGS, roles_discogs


@pytest.fixture
def client():
    """Client sans `__init__` (qui construit un vrai client discogs_client)."""
    c = DiscogsClient.__new__(DiscogsClient)
    c.client = None
    c.rate_limit_remaining = 60
    c.rate_limit_used = 0
    return c


class _Piste:
    def __init__(self, title, position="A1", duration="3:34"):
        self.title = title
        self.position = position
        self.duration = duration


class _Credit:
    """Un crédit Discogs : un objet Artist portant un dict `data`."""

    def __init__(self, name, role="Producer", tracks=None):
        self.name = name
        self.data = {"role": role}
        if tracks:
            self.data["tracks"] = tracks


class _Label:
    def __init__(self, name):
        self.name = name


class _Release:
    def __init__(self, **kw):
        self.title = kw.get("title", "Mon Album")
        self.id = kw.get("id", 12345)
        self.url = kw.get("url", "https://discogs.com/release/12345")
        self.tracklist = kw.get("tracklist", [_Piste("Bande organisée")])
        for champ in ("genres", "styles", "year", "labels", "credits", "extraartists", "artists"):
            if champ in kw:
                setattr(self, champ, kw[champ])


class TestNormalisation:
    @pytest.mark.parametrize(
        ("entree", "attendu"),
        [
            ("Bande Organisée", "bande organisée"),
            ("  Titre  ", "titre"),
            ("Titre (Remix)", "titre"),
            ("Titre [Live]", "titre"),
            ("Titre feat. SCH", "titre"),
            ("Titre ft. SCH", "titre"),
            ("Titre (feat. SCH)", "titre"),
        ],
    )
    def test_formes_equivalentes(self, client, entree, attendu):
        assert client._normalize_string(entree) == attendu

    @pytest.mark.parametrize("apostrophe", ["’", "‘", "`", "´"])
    def test_apostrophes_unifiees(self, client, apostrophe):
        assert client._normalize_string(f"L{apostrophe}empire") == "l'empire"


def _roles(libelle):
    return [r for r, _ in roles_discogs(libelle)]


class TestCorrespondanceDesRoles:
    @pytest.mark.parametrize(
        ("libelle", "attendu"),
        [
            ("Producer", CreditRole.PRODUCER),
            ("PRODUCER", CreditRole.PRODUCER),
            ("Co-producer", CreditRole.CO_PRODUCER),
            ("Executive-Producer", CreditRole.EXECUTIVE_PRODUCER),
            ("Vocal Producer", CreditRole.VOCAL_PRODUCER),
            ("  mixed by  ", CreditRole.MIXING_ENGINEER),
            ("Mastered By", CreditRole.MASTERING_ENGINEER),
            ("Recorded By", CreditRole.RECORDING_ENGINEER),
            ("Assistant Engineer", CreditRole.ASSISTANT_ENGINEER),
            # Le TIRET : 504 crédits d'écriture en Other pour un caractère (2026-09-22).
            ("Written-By", CreditRole.WRITER),
            ("Written By", CreditRole.WRITER),
            ("Written-By, Performer", CreditRole.WRITER),
            ("Written-By [Gimme The Loot]", CreditRole.WRITER),
            ("Songwriter", CreditRole.WRITER),
            ("Composed By", CreditRole.COMPOSER),
            ("Lyrics By", CreditRole.LYRICIST),
            ("Words By", CreditRole.LYRICIST),
            ("Programmed By", CreditRole.PROGRAMMER),
            ("Drum Programming", CreditRole.DRUM_PROGRAMMER),
            ("Arranged By [Strings]", CreditRole.ARRANGER),
            ("Lead Vocals", CreditRole.LEAD_VOCALS),
            ("Backing Vocals", CreditRole.BACKGROUND_VOCALS),
            ("Guitar", CreditRole.GUITAR),
            ("Bass Guitar", CreditRole.BASS_GUITAR),
            ("Double Bass", CreditRole.BASS),
            ("Bass Trombone", CreditRole.TROMBONE),
            ("Drums", CreditRole.DRUMS),
            ("Trumpet", CreditRole.TRUMPET),
            ("Percussion", CreditRole.PERCUSSION),
            ("Violin", CreditRole.VIOLIN),
            ("Cello", CreditRole.CELLO),
            ("Tenor Saxophone", CreditRole.SAXOPHONE),
            ("Artwork By", CreditRole.ARTWORK),
            ("Cover", CreditRole.ARTWORK),
            ("Graphics", CreditRole.GRAPHIC_DESIGN),
            ("Logo", CreditRole.GRAPHIC_DESIGN),
            ("Photography By", CreditRole.PHOTOGRAPHY),
            ("Art Direction", CreditRole.ART_DIRECTION),
            ("Illustration", CreditRole.ILLUSTRATION),
            ("Featuring", CreditRole.FEATURED),
            ("A&R", CreditRole.A_AND_R),
            ("DJ Mix, Scratches", CreditRole.SCRATCHES),
            ("Direct Metal Mastering By", CreditRole.MASTERING_ENGINEER),
            ("Lacquer Cut By", CreditRole.MASTERING_ENGINEER),
            ("Film Editor", CreditRole.VIDEO_EDITOR),
        ],
    )
    def test_roles_connus(self, libelle, attendu):
        assert roles_discogs(libelle) == [(attendu, None)]

    def test_toute_cle_de_la_table_est_atteignable(self):
        for cle, attendu in _DISCOGS.items():
            assert _roles(cle) == [attendu], cle

    @pytest.mark.parametrize(
        "libelle",
        ["Music By", "Realization", "Project Manager", "Management", "Production Manager"],
    )
    def test_libelles_laisses_en_other_deliberement(self, libelle):
        """DÉCISION, pas un oubli : l'oracle Genius est partagé sur « Music By »
        et « Realization » ; les autres n'ont aucun équivalent dans l'enum. Les
        ranger inventerait une précision que la donnée n'a pas."""
        assert roles_discogs(libelle) == [(CreditRole.OTHER, libelle)]

    @pytest.mark.parametrize(
        "libelle",
        [
            "Bassoon",
            "Bass Clarinet",
            "Sound Designer",
            "Costume Designer",
            "Coordinator [Photography And Art Coordination]",
            "Directed By [Choir]",
            'Performer ["Represent" Scratches]',
            "Compilation Producer",
            "Producer [Assistant]",
            "Reissue Producer",
            # Les 14 « Editor » du brut sont du montage numérique, de l'image ou
            # du texte : jamais de la vidéo (alias du 2026-09-03 démenti).
            "Editor [Digital Editing By]",
            "Booklet Editor",
            "Tape Op",
            "",
        ],
    )
    def test_un_mot_voisin_n_est_pas_le_role(self, libelle):
        """La table se cherchait par sous-chaîne dans le libellé entier (2026-12-23)."""
        assert roles_discogs(libelle) == [(CreditRole.OTHER, libelle)]

    @pytest.mark.parametrize(
        ("libelle", "attendus"),
        [
            ("Composed By, Lyrics By", [CreditRole.COMPOSER, CreditRole.LYRICIST]),
            ("Producer, Mixed By", [CreditRole.PRODUCER, CreditRole.MIXING_ENGINEER]),
            ("Violin, Viola", [CreditRole.VIOLIN, CreditRole.VIOLA]),
            (
                "Producer [Additional, Part 2], Vocals [Additional]",
                [CreditRole.ADDITIONAL_PRODUCTION, CreditRole.ADDITIONAL_VOCALS],
            ),
            ("Producer, Music By", [CreditRole.PRODUCER]),
            ("Mixed By, Engineer [Mix]", [CreditRole.MIXING_ENGINEER]),
        ],
    )
    def test_un_credit_par_role_du_libelle(self, libelle, attendus):
        """9 498 crédits du brut perdaient au moins un rôle (2026-12-23)."""
        assert roles_discogs(libelle) == [(r, None) for r in attendus]

    @pytest.mark.parametrize(
        ("libelle", "attendu"),
        [
            ("Engineer [Assistant]", CreditRole.ASSISTANT_ENGINEER),
            ("Engineer [Assistant Mix Engineer]", CreditRole.ASSISTANT_MIXING_ENGINEER),
            ("Engineer [Recording @ 54 Sound]", CreditRole.RECORDING_ENGINEER),
            ("Engineer [Mix Engineer]", CreditRole.MIXING_ENGINEER),
            ("Engineer [Recording And Mix]", CreditRole.ENGINEER),
            ("Engineer [Assistant, At Conway Recording Studios]", CreditRole.ASSISTANT_ENGINEER),
            ("Mixed By [Assisted By]", CreditRole.ASSISTANT_MIXING_ENGINEER),
            ("Recorded By [Asst. Recording Engineer]", CreditRole.ASSISTANT_RECORDING_ENGINEER),
            ("Recorded By [Additional]", CreditRole.ADDITIONAL_RECORDING),
            ("Producer [Additional]", CreditRole.ADDITIONAL_PRODUCTION),
            ("Producer [Vocal]", CreditRole.VOCAL_PRODUCER),
            ("Vocals [Background]", CreditRole.BACKGROUND_VOCALS),
            ("Rap [Featuring]", CreditRole.FEATURED),
            ("Coordinator [A&R Coordinator]", CreditRole.A_AND_R),
            ("Other [Mixed By Assistant]", CreditRole.ASSISTANT_MIXING_ENGINEER),
            ("Other [Programmer]", CreditRole.PROGRAMMER),
        ],
    )
    def test_le_qualificatif_entre_crochets(self, libelle, attendu):
        """Oracle Genius : « Recorded By [Assisted By] » est un assistant 115 fois
        sur 127, « Engineer [Recording Engineer] » 183 fois sur 183."""
        assert roles_discogs(libelle) == [(attendu, None)]


class TestExtractionDesCredits:
    def test_credits_simples(self, client):
        release = _Release(credits=[_Credit("Kore", "Producer")])
        credits = client._extract_credits_from_release(release)
        assert credits == [{"name": "Kore", "role": "Producer", "tracks": None}]

    def test_pistes_concernees_conservees(self, client):
        """Discogs précise les pistes d'un crédit (« A1, B4 ») : l'information
        distingue un producteur d'album d'un producteur d'un seul morceau.

        La clé s'appelait `role_detail` (e18) alors qu'elle portait les PISTES :
        c'est cette confusion de nom qui a fait cohabiter deux données dans une
        seule colonne."""
        release = _Release(credits=[_Credit("Kore", "Producer", tracks="A1, B4")])
        assert client._extract_credits_from_release(release)[0]["tracks"] == "A1, B4"

    def test_deux_sources_fusionnees(self, client):
        """Les crédits arrivent dans `credits` ET `extraartists` selon les
        releases : les deux sont lus."""
        release = _Release(
            credits=[_Credit("Kore", "Producer")],
            extraartists=[_Credit("DJ Bellek", "Mixed By")],
        )
        noms = [c["name"] for c in client._extract_credits_from_release(release)]
        assert noms == ["Kore", "DJ Bellek"]

    def test_credit_sans_data(self, client):
        credit = _Credit("Kore")
        del credit.data
        release = _Release(credits=[credit])
        assert client._extract_credits_from_release(release)[0]["role"] == "Unknown"

    def test_release_sans_credit(self, client):
        assert client._extract_credits_from_release(_Release()) == []

    def test_objet_inexploitable(self, client):
        assert client._extract_credits_from_release(object()) == []


class TestExtractionDuMorceau:
    def test_morceau_trouve(self, client):
        release = _Release(
            tracklist=[_Piste("Autre"), _Piste("Bande organisée", position="B2")],
            year=2020,
            genres=["Hip Hop"],
            styles=["Rap"],
            labels=[_Label("D'or et de platine")],
            credits=[_Credit("Kore", "Producer")],
        )
        data = client._extract_track_from_release(release, "Bande organisée", "Jul")
        assert data["album"] == "Mon Album"
        assert data["position"] == "B2"
        assert data["year"] == 2020
        assert data["genres"] == ["Hip Hop"]
        assert data["labels"] == ["D'or et de platine"]
        assert data["credits"][0]["name"] == "Kore"

    def test_place_convertie_et_code_barres(self, client):
        """2026-10-14 : « B1 » sur un vinyle = 3ᵉ piste de la liste, intertitre
        sauté ; le code-barres du disque est lu (clé sans espaces)."""
        release = _Release(
            tracklist=[
                _Piste("Un", "A1"),
                _Piste("Deux", "A2"),
                _Piste("Face B", ""),
                _Piste("Bande organisée", "B1"),
            ]
        )
        release.data = {"identifiers": [{"type": "Barcode", "value": "3 596974 281424"}]}
        data = client._extract_track_from_release(release, "Bande organisée", "Jul")
        assert (data["position"], data["disque"], data["numero"]) == ("B1", None, 3)
        assert data["upc"] == "3596974281424"

    def test_titre_present_deux_fois_pas_de_place(self, client):
        """« Intro » sur deux disques : laquelle ? Le libellé reste, pas la place."""
        release = _Release(tracklist=[_Piste("Intro", "1-1"), _Piste("Intro", "2-1")])
        data = client._extract_track_from_release(release, "Intro", "Jul")
        assert (data["position"], data["numero"], data["upc"]) == ("1-1", None, None)

    def test_titre_normalise_avant_comparaison(self, client):
        """La tracklist Discogs écrit « Bande Organisée (feat. SCH) » là où notre
        base a « Bande organisée » : sans normalisation, aucun crédit ne
        remonterait."""
        release = _Release(tracklist=[_Piste("Bande Organisée (feat. SCH)")])
        assert client._extract_track_from_release(release, "Bande organisée", "Jul") is not None

    def test_morceau_absent_de_la_tracklist(self, client):
        release = _Release(tracklist=[_Piste("Un autre morceau")])
        assert client._extract_track_from_release(release, "Bande organisée", "Jul") is None

    def test_tracklist_vide(self, client):
        assert client._extract_track_from_release(_Release(tracklist=[]), "T", "A") is None

    def test_release_sans_tracklist(self, client):
        release = _Release()
        del release.tracklist
        assert client._extract_track_from_release(release, "T", "A") is None

    def test_champs_optionnels_absents(self, client):
        """Une release minimale ne doit pas produire de clés vides parasites."""
        data = client._extract_track_from_release(_Release(), "Bande organisée", "Jul")
        assert "year" not in data
        assert "genres" not in data
        assert "credits" not in data

    def test_objet_inexploitable(self, client):
        assert client._extract_track_from_release(object(), "T", "A") is None


class TestRateLimit:
    def test_compteurs_relus(self, client):
        """Discogs renvoie son quota dans les en-têtes : on le suit pour ne pas
        se faire couper en plein enrichissement."""

        class _Fetcher:
            rate_limit_remaining = 42
            rate_limit_used = 18

        client.client = type("C", (), {"_fetcher": _Fetcher()})()
        client._check_rate_limit()
        assert client.rate_limit_remaining == 42
        assert client.rate_limit_used == 18

    def test_quota_faible_declenche_une_pause(self, client, monkeypatch):
        pauses = []
        monkeypatch.setattr("src.api.discogs_api.time.sleep", lambda s: pauses.append(s))

        class _Fetcher:
            rate_limit_remaining = 2
            rate_limit_used = 58

        client.client = type("C", (), {"_fetcher": _Fetcher()})()
        client._check_rate_limit()
        assert pauses == [60]

    def test_client_sans_compteur(self, client):
        """Toutes les versions de discogs_client n'exposent pas le quota :
        l'absence ne doit pas interrompre l'enrichissement."""
        client.client = object()
        client._check_rate_limit()  # ne lève pas


# ────────────────────────── enrichissement d'un Track (sans réseau)


def _track(titre="Titre", artiste="ISHA", **extra):
    t = Track(title=titre, artist=Artist(name=artiste), **extra)
    return t


def _donnees(**extra):
    """Le dict rendu par `search_track`, surchargeable."""
    base = {"discogs_id": 42, "genres": ["Hip Hop"], "styles": ["Boom Bap"], "credits": []}
    base.update(extra)
    return base


class TestEnrichissementDuTrack:
    """Trois retours DISTINCTS, et c'est la distinction qui compte : `True` =
    du neuf, `"not_needed"` = release matchée sans rien de nouveau (ni succès ni
    échec dans les compteurs), `False` = aucune release ne matche.

    Confondre les deux derniers faisait compter Discogs dans `all_failed` et
    afficher « ❌ discogs ÉCHEC » alors que tout allait bien.
    """

    def _stub(self, client, monkeypatch, donnees):
        monkeypatch.setattr(client, "search_track", lambda *a, **k: donnees)

    def test_aucune_release_ne_matche(self, client, monkeypatch):
        self._stub(client, monkeypatch, None)
        assert client.enrich_track_data(_track()) is False

    def test_rien_de_nouveau_a_poser(self, client, monkeypatch):
        """La release matche, mais l'ID et le genre sont déjà là."""
        self._stub(client, monkeypatch, _donnees())
        track = _track(discogs_id=42, genre="Rap")

        assert client.enrich_track_data(track) == "not_needed"

    def test_la_position_de_la_piste_est_declaree(self, client, monkeypatch):
        """CORRECTIFS 2.6 : la position (« B3 ») dit quels crédits de disque
        concernent la piste — stockée pour rejouer l'audit sans réseau."""
        self._stub(client, monkeypatch, _donnees(position="B3"))
        track = _track()
        client.enrich_track_data(track)
        assert ("discogs_position", "B3", "discogs") in [
            (o.field, o.value, o.source) for o in track.observations
        ]

    def test_la_place_rejoint_la_parution_du_code_barres(self, client, monkeypatch):
        """Avec un code-barres, la place convertie part en observation de
        parution « rattacher seulement » : jamais une parution par pressage."""
        self._stub(
            client,
            monkeypatch,
            _donnees(album="Civilisation", position="2-1", disque=2, numero=1, upc="3596974281424"),
        )
        track = _track()
        client.enrich_track_data(track)
        (obs,) = track.release_observations
        assert (obs.source, obs.external_release_id, obs.disc_number, obs.track_number) == (
            "discogs",
            42,
            2,
            1,
        )
        assert (obs.position_brute, obs.upc, obs.rattacher_seulement) == (
            "2-1",
            "3596974281424",
            True,
        )

    def test_un_credit_herite_cede_la_place_a_discogs(self, client, monkeypatch):
        """2026-10-20 : à la même clé, l'héritage bloquait le crédit Discogs
        dans `add_credit` (même défaut que le scrape Genius)."""
        from src.models.track import Credit, CreditRole

        self._stub(client, monkeypatch, _donnees(credits=[{"name": "Ponko", "role": "Producer"}]))
        track = _track()
        track.credits = [Credit("Ponko", CreditRole.PRODUCER, source="heritage")]
        client.enrich_track_data(track)
        assert [(c.name, c.source) for c in track.credits] == [("Ponko", "discogs")]

    def test_sans_code_barres_aucune_parution(self, client, monkeypatch):
        self._stub(client, monkeypatch, _donnees(album="X", position="A1", numero=1))
        track = _track()
        client.enrich_track_data(track)
        assert track.release_observations == []

    def test_la_duree_de_la_piste_est_declaree(self, client, monkeypatch):
        """Lot B5 : lue avec le disque, elle était jetée — déclarée, jamais posée
        en colonne (arbitrée en bas de l'ordre)."""
        self._stub(client, monkeypatch, _donnees(duration="3:31"))
        track = _track(discogs_id=42, genre="Rap")
        assert client.enrich_track_data(track) is True
        assert [(o.field, o.value, o.source) for o in track.observations] == [
            ("duration", 211, "discogs")
        ]
        assert track.duration is None
        # Déjà connue à l'identique : rien de neuf.
        track.observations.clear()
        track.durations_observees = {"discogs": 211}
        assert client.enrich_track_data(track) == "not_needed"
        # Durée illisible ou absente : rien.
        self._stub(client, monkeypatch, _donnees(duration=""))
        assert client.enrich_track_data(_track(discogs_id=42, genre="Rap")) == "not_needed"

    def test_discogs_id_pose(self, client, monkeypatch):
        self._stub(client, monkeypatch, _donnees(genres=None))
        track = _track()

        assert client.enrich_track_data(track) is True
        assert track.discogs_id == 42

    def test_id_existant_non_ecrase(self, client, monkeypatch):
        self._stub(client, monkeypatch, _donnees(genres=None))
        track = _track(discogs_id=7)

        client.enrich_track_data(track)
        assert track.discogs_id == 7

    def test_force_update_ecrase(self, client, monkeypatch):
        self._stub(client, monkeypatch, _donnees(genres=None))
        track = _track(discogs_id=7)

        assert client.enrich_track_data(track, force_update=True) is True
        assert track.discogs_id == 42

    def test_genres_et_styles_fusionnes_et_plafonnes(self, client, monkeypatch):
        self._stub(
            client,
            monkeypatch,
            _donnees(genres=["Hip Hop", "Rap"], styles=["Boom Bap", "Trap", "Cloud"]),
        )
        track = _track()

        client.enrich_track_data(track)
        assert track.genre == "Hip Hop, Rap, Boom Bap"  # 3 maximum

    def test_credits_ajoutes(self, client, monkeypatch):
        credits = [
            {"name": "Producteur X", "role": "Producer"},
            {"name": "Ingé Y", "role": "Mixed By"},
        ]
        self._stub(client, monkeypatch, _donnees(discogs_id=None, genres=None, credits=credits))
        track = _track()

        assert client.enrich_track_data(track) is True
        assert {c.name for c in track.credits} == {"Producteur X", "Ingé Y"}
        assert all(c.source == "discogs" for c in track.credits)

    def test_libelle_brut_conserve_pour_un_role_inconnu(self, client, monkeypatch):
        """Un rôle sans équivalent dans l'enum tombe en OTHER, mais le libellé
        Discogs reste lisible dans `role_detail` — c'est ce qui a permis
        d'inventorier les rôles manquants en base."""
        credits = [{"name": "Quelqu'un", "role": "Tape Op"}]
        self._stub(client, monkeypatch, _donnees(discogs_id=None, genres=None, credits=credits))
        track = _track()

        client.enrich_track_data(track)
        assert track.credits[0].role == CreditRole.OTHER
        assert track.credits[0].role_detail == "Tape Op"

    def test_le_libelle_ET_les_pistes_survivent_ensemble(self, client, monkeypatch):
        """Deux corrections successives sur le même défaut, et seule la seconde
        le règle. Le code d'origine posait `pistes or (libellé si OTHER)` : quand
        Discogs fournissait les deux, le LIBELLÉ disparaissait. Inverser la
        priorité (2026-09-04) n'a fait que déplacer la perte sur les PISTES.

        Ce test portait alors l'ancienne assertion — il gelait la moitié perdue.
        Une colonne pour chacune (e18) le rend enfin vrai des deux côtés."""
        credits = [{"name": "Quelqu'un", "role": "Tape Op", "tracks": "A1, A2"}]
        self._stub(client, monkeypatch, _donnees(discogs_id=None, genres=None, credits=credits))
        track = _track()

        client.enrich_track_data(track)
        assert track.credits[0].role_detail == "Tape Op"
        assert track.credits[0].tracks == "A1, A2"

    def test_un_credit_video_range_en_other_reste_detectable(self, client, monkeypatch):
        """La conséquence concrète du correctif : `get_video_credits` retrouve le
        crédit vidéo là où le numéro de piste le lui cachait."""
        credits = [{"name": "Quelqu'un", "role": "Camera Operator", "tracks": "16"}]
        self._stub(client, monkeypatch, _donnees(discogs_id=None, genres=None, credits=credits))
        track = _track()

        client.enrich_track_data(track)
        assert track.credits[0].role == CreditRole.OTHER
        assert track.get_video_credits() == track.credits
        assert track.get_music_credits() == []

    def test_credit_malforme_ignore_sans_perdre_les_autres(self, client, monkeypatch):
        credits = [{"role": "Producer"}, {"name": "Bon", "role": "Producer"}]
        self._stub(client, monkeypatch, _donnees(discogs_id=None, genres=None, credits=credits))
        track = _track()

        client.enrich_track_data(track)
        assert [c.name for c in track.credits] == ["Bon"]

    def test_labels_journalises_sans_effet(self, client, monkeypatch):
        """Les labels sont lus mais n'ont pas de champ de destination."""
        self._stub(client, monkeypatch, _donnees(discogs_id=None, genres=None, labels=["Def Jam"]))
        assert client.enrich_track_data(_track()) == "not_needed"

    def test_erreur_inattendue_rend_false(self, client, monkeypatch):
        def _lever(*a, **k):
            raise RuntimeError("bug d'orchestration")

        monkeypatch.setattr(client, "search_track", _lever)
        assert client.enrich_track_data(_track()) is False


class TestPistesEtLibelleNeSeDisputentPlusLaColonne:
    """`role_detail` qualifie le RÔLE ; `tracks` dit d'où vient le crédit.

    Les deux partageaient `role_detail` : le code écrivait `pistes or (libellé si
    OTHER)`, donc perdait le libellé ; l'inverse (2026-09-04) perdait les pistes.
    Mesuré avant correction : 209 lignes portaient une référence de piste dans
    `role_detail`, dont 21 en `OTHER` — les seules NUISIBLES, puisque
    `Track.get_video_credits` reclasse un OTHER en crédit vidéo d'après les MOTS
    de `role_detail`.
    """

    def _enrichir(self, client, monkeypatch, role, tracks):
        monkeypatch.setattr(
            client,
            "search_track",
            lambda *a, **k: _donnees(credits=[{"name": "X", "role": role, "tracks": tracks}]),
        )
        track = _track()
        client.enrich_track_data(track)
        return track.credits[0]

    def test_un_role_inconnu_garde_son_libelle_ET_ses_pistes(self, client, monkeypatch):
        """Le cas qui perdait de l'information dans les deux versions du code."""
        credit = self._enrichir(client, monkeypatch, "Stylist", "A1,B3")

        assert credit.role == CreditRole.OTHER
        assert credit.role_detail == "Stylist"  # le libellé, lisible
        assert credit.tracks == "A1,B3"  # et les pistes, à leur place

    def test_un_role_mappe_n_a_pas_de_libelle_redondant(self, client, monkeypatch):
        """Le rôle mappé dit déjà tout : répéter « Producer » dans `role_detail`
        n'ajouterait rien et rouvrirait la confusion."""
        credit = self._enrichir(client, monkeypatch, "Producer", "A1")

        assert credit.role == CreditRole.PRODUCER
        assert credit.role_detail is None
        assert credit.tracks == "A1"

    def test_sans_piste_le_libelle_reste(self, client, monkeypatch):
        credit = self._enrichir(client, monkeypatch, "Stylist", None)
        assert credit.role_detail == "Stylist" and credit.tracks is None

    def test_une_reference_de_piste_ne_declenche_plus_de_faux_credit_video(
        self, client, monkeypatch
    ):
        """La conséquence concrète du mélange : `get_video_credits` cherche des
        MOTS dans `role_detail`. Un numéro de piste n'a rien à y faire."""
        credit = self._enrichir(client, monkeypatch, "Video Editor", "A1")

        assert credit.role_detail != "A1"


class TestReimportIdempotent:
    """`Track.add_credit` dédoublonne sur (name, role, role_detail). Un ré-import
    avec des rôles CORRIGÉS ajoutait donc le nouveau crédit À CÔTÉ de l'ancien —
    la clé de dédup ayant justement changé, elle ne pouvait pas les rapprocher.
    """

    def _client_rendant(self, client, monkeypatch, role):
        monkeypatch.setattr(
            client,
            "search_track",
            lambda *a, **k: _donnees(credits=[{"name": "Kore", "role": role, "tracks": None}]),
        )

    def test_deux_imports_identiques_ne_doublent_pas(self, client, monkeypatch):
        self._client_rendant(client, monkeypatch, "Producer")
        track = _track()

        client.enrich_track_data(track)
        client.enrich_track_data(track)

        assert len(track.credits) == 1

    def test_un_role_corrige_REMPLACE_au_lieu_de_s_ajouter(self, client, monkeypatch):
        """Le cas qui motivait la purge : sans elle, on obtenait deux crédits
        pour la même personne, l'ancien rôle et le nouveau."""
        self._client_rendant(client, monkeypatch, "Stylist")
        track = _track()
        client.enrich_track_data(track)

        self._client_rendant(client, monkeypatch, "Producer")
        client.enrich_track_data(track)

        assert [(c.name, c.role) for c in track.credits] == [("Kore", CreditRole.PRODUCER)]

    def test_les_credits_des_AUTRES_sources_sont_epargnes(self, client, monkeypatch):
        """Discogs est ADDITIF, pas confirmatif (mesuré 2026-09-03 : 818 paires
        propres à Discogs contre 22 concordantes avec Genius). Purger ses propres
        lignes ne doit jamais toucher celles de Genius."""
        self._client_rendant(client, monkeypatch, "Producer")
        track = _track()
        track.add_credit(Credit(name="Genius Guy", role=CreditRole.WRITER, source="genius"))

        client.enrich_track_data(track)

        sources = sorted(c.source for c in track.credits)
        assert sources == ["discogs", "genius"]


# ────────────── réponse vide et mode forcé (2026-09-27, A2H « Champagne »)


class _ReleaseVide:
    """Disque dont le chargement paresseux rend une réponse VIDE."""

    title = "Art de vivre"

    @property
    def tracklist(self):
        import json

        raise json.JSONDecodeError("Expecting value", "", 0)


class TestReponseVide:
    def test_l_extraction_ne_l_avale_pas(self, client):
        import json

        with pytest.raises(json.JSONDecodeError):
            client._extract_track_from_release(_ReleaseVide(), "Champagne", "A2H")

    def test_la_recherche_la_compte_en_bridage(self, client, monkeypatch):
        from src.observability import source_usage

        client.client = type("C", (), {"search": lambda self, *a, **k: [_ReleaseVide()]})()
        monkeypatch.setattr(client, "_check_rate_limit", lambda: None)
        verdicts = []
        orig = source_usage.Observation.fail

        def espion(self, kind, detail=""):
            verdicts.append(kind.value)
            return orig(self, kind, detail)

        monkeypatch.setattr(source_usage.Observation, "fail", espion)
        assert client.search_track("Champagne", "A2H", "Art de vivre") is None
        assert verdicts == ["throttled"]


class TestModeForce:
    """Une MàJ forcée remplace ce que la source A répondu ; un échec n'efface rien."""

    def _stub(self, client, monkeypatch, donnees):
        monkeypatch.setattr(client, "search_track", lambda *a, **k: donnees)

    def _avec_credit_discogs(self):
        t = _track()
        t.credits = [
            Credit(name="Ancien", role=CreditRole.MIXING_ENGINEER, source="discogs"),
            Credit(name="G", role=CreditRole.PRODUCER, source="genius"),
        ]
        return t

    def test_sans_disque_rien_n_est_efface(self, client, monkeypatch):
        self._stub(client, monkeypatch, None)
        t = self._avec_credit_discogs()
        assert client.enrich_track_data(t, force_update=True) is False
        assert {c.name for c in t.credits} == {"Ancien", "G"}

    def test_disque_trouve_sans_credits_purge_les_siens(self, client, monkeypatch):
        self._stub(client, monkeypatch, _donnees(genres=None))
        t = self._avec_credit_discogs()
        client.enrich_track_data(t, force_update=True)
        assert {c.name for c in t.credits} == {"G"}


class TestTitresDesParutions:
    """Les parutions où l'artiste est PRINCIPAL : preuve du premier passage d'un
    artiste sans page Genius (2026-12-19). Bonobo : 803 parutions, dont 539
    apparitions et 130 remixes qui ne sont pas ses disques."""

    class _Parution:
        def __init__(self, title, role):
            self.data = {"title": title, "role": role}

    def _client(self, client, parutions=None, erreur=None):
        def artist(aid):
            if erreur is not None:
                raise erreur
            return type("A", (), {"releases": parutions})()

        client.client = type("C", (), {"artist": staticmethod(artist)})()
        return client

    def test_seuls_les_disques_de_l_artiste(self, client):
        P = self._Parution
        c = self._client(
            client,
            [P("Coup De Grisou", "Main"), P("Compil", "TrackAppearance"), P("X", "Remix")],
        )
        assert c.titres_des_parutions(442813) == ["Coup De Grisou"]

    def test_illisible_ne_conclut_pas(self, client):
        import requests

        c = self._client(client, erreur=requests.ConnectionError("hors ligne"))
        assert c.titres_des_parutions(442813) is None


class TestParutionsPrincipales:
    """Le détail des parutions où l'artiste est principal : l'édition principale
    d'un master, jamais une apparition (2026-12-19)."""

    class _Objet:
        def __init__(self, data):
            self.data = data
            self.rafraichi = False

        def refresh(self):
            self.rafraichi = True

    def _client(self, client, listing, details):
        lus = []

        def release(rid):
            lus.append(rid)
            return TestParutionsPrincipales._Objet(details[rid])

        client.client = type(
            "C",
            (),
            {
                "artist": staticmethod(lambda aid: type("A", (), {"releases": listing})()),
                "release": staticmethod(release),
            },
        )()
        client._check_rate_limit = lambda: None
        return client, lus

    def test_master_par_son_edition_principale(self, client):
        Obj = self._Objet
        listing = [
            Obj({"id": 10, "type": "master", "main_release": 101, "role": "Main"}),
            Obj({"id": 20, "type": "release", "role": "Main"}),
            Obj({"id": 30, "type": "release", "role": "TrackAppearance"}),
        ]
        details = {101: {"id": 101, "title": "Coup De Grisou"}, 20: {"id": 20, "title": "Remix"}}
        c, lus = self._client(client, listing, details)
        assert [d["title"] for d in c.parutions_principales(442813)] == ["Coup De Grisou", "Remix"]
        assert lus == [101, 20]

    def test_au_plus_la_limite(self, client):
        Obj = self._Objet
        listing = [Obj({"id": i, "type": "release", "role": "Main"}) for i in range(1, 6)]
        c, lus = self._client(client, listing, {i: {"id": i} for i in range(1, 6)})
        assert len(c.parutions_principales(1, limite=2)) == 2 and lus == [1, 2]
