"""Tests de la matérialisation Certification + apply_certifications (phase E7g).

Deux invariants :
- **Golden round-trip** : `Certification.from_match(dict).to_column_dict()` doit
  reproduire À L'IDENTIQUE le dict de `cert_matcher._format` (contrat colonne
  JSON lu par le mapper/GUI — aucun champ perdu, même via un niveau hors enum).
- **apply_certifications** pose `track.certs.entries`/`album_certifications` et
  les champs de rétro-compat, via un matcher factice (offline, déterministe).
"""

from src.models import Artist, Track
from src.models.certification import Certification
from src.utils.certification_enricher import apply_certifications


def _match(**over):
    """Dict au format exact de cert_matcher._format (11 clés)."""
    base = {
        "certification": "Double Platine",
        "title": "Mon Titre",
        "artist_name": "Isha",
        "category": "single",
        "certification_date": "2021-05-01",
        "release_date": "2020-01-01",
        "publisher": "Capitol",
        "detail_url": "http://x",
        "country": "FR",
        "body": "SNEP",
        "flag": "🇫🇷",
    }
    base.update(over)
    return base


class TestGoldenRoundTrip:
    def test_round_trip_identique(self):
        d = _match()
        assert Certification.from_match(d).to_column_dict() == d

    def test_niveau_hors_enum_preserve(self):
        # Un niveau non modélisé par CertificationLevel ne doit PAS être perdu.
        d = _match(certification="Quintuple Diamant")
        out = Certification.from_match(d).to_column_dict()
        assert out["certification"] == "Quintuple Diamant"
        assert out == d

    def test_toutes_les_cles_preservees(self):
        d = _match(country="US", body="RIAA", flag="🇺🇸", category="album")
        assert Certification.from_match(d).to_column_dict() == d

    def test_ordre_des_cles_stable(self):
        # Byte-compatibilité : même ordre de clés que _format.
        d = _match()
        assert list(Certification.from_match(d).to_column_dict()) == list(d)


class _FakeMatcher:
    """Matcher déterministe : renvoie les certifs préparées par (artiste, titre)."""

    def __init__(self, tracks=None):
        self._tracks = tracks or {}

    def get_track_certifications(self, artist, title, extra_artists=None, **_):
        return self._tracks.get(title, [])


class TestApplyCertifications:
    def _artist(self):
        return Artist(name="Isha")

    def test_pose_les_certifs_et_backcompat(self):
        artist = self._artist()
        track = Track(title="Mon Titre", artist=artist, album="Mon Album")
        matcher = _FakeMatcher(tracks={"Mon Titre": [_match()]})

        n = apply_certifications(artist, [track], matcher)

        assert n == 1
        assert track.certs.entries == [_match()]
        assert track.certs.has is True
        assert track.certs.level == "Double Platine"
        assert track.certs.date == "2021-05-01"

    def test_sans_certif_reset_backcompat(self):
        artist = self._artist()
        track = Track(title="Inconnu", artist=artist)
        track.certs.has = True  # état sale préexistant

        n = apply_certifications(artist, [track], _FakeMatcher())

        assert n == 0
        assert track.certs.entries == []
        assert track.certs.has is False
        assert track.certs.level is None

    def test_titre_normalise_avant_match(self):
        # L'apostrophe courbe est normalisée → match sur la clé ASCII.
        artist = self._artist()
        track = Track(title="L’Odyssée", artist=artist)
        matcher = _FakeMatcher(tracks={"L'Odyssée": [_match(title="L'Odyssée")]})

        n = apply_certifications(artist, [track], matcher)
        assert n == 1
        assert track.certs.entries[0]["title"] == "L'Odyssée"

    def test_liste_vide_renvoie_zero(self):
        assert apply_certifications(self._artist(), [], _FakeMatcher()) == 0


class TestUneExceptionNEfaceRien:
    """Un matcher qui hoquette ne doit pas VIDER les certifs en base (2026-09-09).

    `record_certifications` est délibérément AUTORITATIF : il peut retirer. Le
    repli d'exception posait pourtant deux listes vides avec
    `needs_write = True`, soit « recalculé, et vide » — indiscernable d'un vrai
    retrait. Une seule ligne du magasin à la date illisible (un `NaN` là où on
    attend une chaîne, cas déjà rencontré côté RIAA) suffisait donc à effacer en
    base les certifications d'un morceau, sans qu'aucun garde-fou ne bronche :
    l'écriture, elle, réussissait.

    Une exception est un REFUS DE CONCLURE, jamais un résultat vide.
    """

    class _MatcherQuiCasse(_FakeMatcher):
        def get_track_certifications(self, artist, title, extra_artists=None, **_):
            if title == "Casse":
                raise TypeError("date en NaN")
            return self._tracks.get(title, [])

    def test_le_morceau_fautif_n_est_PAS_marque_a_ecrire(self):
        artist = Artist(name="Isha")
        track = Track(title="Casse", artist=artist)

        apply_certifications(artist, [track], self._MatcherQuiCasse())

        assert track.certs.needs_write is False, "le vide serait écrit et écraserait la base"

    def test_les_autres_morceaux_sont_enrichis_normalement(self):
        """Le reste de la discographie ne doit pas payer pour un morceau."""
        artist = Artist(name="Isha")
        casse = Track(title="Casse", artist=artist)
        sain = Track(title="Mon Titre", artist=artist)
        matcher = self._MatcherQuiCasse(tracks={"Mon Titre": [_match()]})

        n = apply_certifications(artist, [casse, sain], matcher)

        assert n == 1
        assert sain.certs.entries == [_match()]
        assert sain.certs.needs_write is True

    def test_un_vrai_retrait_reste_ecrit(self):
        """Le pendant : sans exception, « aucune certif » est un VERDICT.

        C'est ce qui permet à `record_certifications` de retirer un rattachement
        fautif — la distinction que le repli avait effacée.
        """
        artist = Artist(name="Isha")
        track = Track(title="Mon Titre", artist=artist)

        apply_certifications(artist, [track], _FakeMatcher())

        assert track.certs.entries == []
        assert track.certs.needs_write is True


class TestEchoDesVersions:
    """Une certification d'une VERSION reste la sienne ; le socle en porte l'écho
    (décision 2026-09-21) — visible, jamais compté."""

    def _disco(self):
        # Le crédit des certifs factices est « Isha » (`_match`) : il doit
        # nommer l'interprète en tête (2026-10-11).
        artist = Artist(name="Isha")
        socle = Track(title="Suzy", artist=artist)
        socle.id = 1
        live = Track(title="Suzy (Live 2006)", artist=artist)
        live.id = 2
        live.relationships = [{"type": "version_of", "title": "Suzy", "track_id": 1}]
        return artist, socle, live

    def test_le_socle_porte_l_echo_sans_le_compter(self):
        artist, socle, live = self._disco()
        matcher = _FakeMatcher(
            tracks={
                "Suzy": [_match(title="Suzy", certification="Or")],
                "Suzy (Live 2006)": [_match(title="Suzy (Live 2006)", certification="Platine")],
            }
        )
        n = apply_certifications(artist, [socle, live], matcher)
        assert n == 2
        assert socle.certs.level == "Or"  # jamais le Platine du live
        assert [e["certification"] for e in socle.certs.reelles] == ["Or"]
        (echo,) = socle.certs.echos
        assert (echo["certification"], echo["echo_de"], echo["echo_titre"]) == (
            "Platine",
            2,
            "Suzy (Live 2006)",
        )
        assert live.certs.level == "Platine" and live.certs.echos == []

    def test_le_matcher_par_mots_ne_double_plus_la_version_sur_le_socle(self):
        """Le rapprochement par mots entiers posait aussi « Suzy (Live 2006) »
        sur « Suzy » : avec une fiche de version, le socle ne la garde qu'en écho."""
        artist, socle, live = self._disco()
        cert_live = _match(title="Suzy (Live 2006)", certification="Platine")
        matcher = _FakeMatcher(tracks={"Suzy": [cert_live], "Suzy (Live 2006)": [cert_live]})
        apply_certifications(artist, [socle, live], matcher)
        assert socle.certs.reelles == [] and socle.certs.has is False
        assert len(socle.certs.echos) == 1
        assert live.certs.reelles == [cert_live]

    def test_sans_fiche_de_version_le_socle_garde_la_certif(self):
        artist, socle, _ = self._disco()
        cert_live = _match(title="Suzy (Live 2006)", certification="Platine")
        matcher = _FakeMatcher(tracks={"Suzy": [cert_live]})
        apply_certifications(artist, [socle], matcher)
        assert socle.certs.reelles == [cert_live] and socle.certs.echos == []

    def test_l_echo_va_au_vrai_morceau_pas_a_la_reprise_homonyme(self):
        """Depuis e36, la reprise de Coone « All Of The Lights » (Kanye auteur)
        cohabite avec le morceau de Kanye ; listée en premier, elle recevait
        les échos du Remix (2026-09-26)."""
        kanye = Artist(name="Kanye West")
        reprise = Track(title="All Of The Lights", artist=kanye, is_featuring=True)
        reprise.id, reprise.primary_artist_name, reprise.secondary_role = 10, "Coone", "Cover"
        original = Track(title="All of the Lights", artist=kanye)
        original.id = 11
        remix = Track(title="All of the Lights (Remix)", artist=kanye)
        remix.id = 12
        remix.relationships = [{"type": "remix_of", "title": "All of the Lights"}]
        matcher = _FakeMatcher(
            tracks={
                "All of the Lights (Remix)": [
                    _match(artist_name="KANYE WEST", title="ALL OF THE LIGHTS (REMIX)")
                ]
            }
        )
        apply_certifications(kanye, [reprise, original, remix], matcher)
        assert len(original.certs.echos) == 1
        assert reprise.certs.echos == []

    def test_une_version_ne_prend_pas_les_certifs_de_l_original(self):
        """Le titre tronqué rapprochait « DOUBLE PONEY » de « Double Poney
        (Instrumental) » (2026-09-26)."""
        booba = Artist(name="Booba")
        instru = Track(title="Double Poney (Instrumental)", artist=booba)
        instru.id = 1
        matcher = _FakeMatcher(
            tracks={
                "Double Poney (Instrumental)": [
                    _match(artist_name="BOOBA", title="DOUBLE PONEY", certification="Diamant"),
                    _match(
                        artist_name="BOOBA", title="DOUBLE PONEY (INSTRUMENTAL)", certification="Or"
                    ),
                ]
            }
        )
        apply_certifications(booba, [instru], matcher)
        assert [e["certification"] for e in instru.certs.reelles] == ["Or"]

    def _remix_de_kanye(self):
        kanye = Artist(name="Kanye West")
        remix = Track(title="Alors on danse", artist=kanye, is_featuring=True)
        remix.id = 1
        remix.primary_artist_name = "Stromae"
        remix.relationships = [
            {"type": "remix_of", "title": "Alors on danse", "artist": "Stromae", "url": "u"}
        ]
        return kanye, remix

    def test_une_version_que_seul_genius_nomme_ne_prend_pas_les_certifs_de_l_original(self):
        """Kanye « Alors on danse » est le remix (relation Genius `remix_of`) :
        les certifs créditées à Stromae seul sont celles de l'original (2026-10-29)."""
        kanye, remix = self._remix_de_kanye()
        matcher = _FakeMatcher(
            tracks={
                "Alors on danse": [
                    _match(artist_name="STROMAE", title="ALORS ON DANSE", certification="Diamant"),
                    _match(
                        artist_name="STROMAE FEAT. KANYE WEST",
                        title="ALORS ON DANSE",
                        certification="Or",
                    ),
                ]
            }
        )
        apply_certifications(kanye, [remix], matcher)
        assert [e["certification"] for e in remix.certs.reelles] == ["Or"]

    def test_la_relation_vers_notre_propre_artiste_ne_retire_rien(self):
        """Deux pages Kanye « Life Of The Party » liées entre elles : la certif
        de Kanye n'est pas « celle d'un autre »."""
        kanye = Artist(name="Kanye West")
        t = Track(title="Life Of The Party", artist=kanye)
        t.relationships = [
            {"type": "remix_of", "title": "Life Of The Party", "artist": "Kanye West"}
        ]
        matcher = _FakeMatcher(
            tracks={
                "Life Of The Party": [_match(artist_name="KANYE WEST", title="LIFE OF THE PARTY")]
            }
        )
        apply_certifications(kanye, [t], matcher)
        assert len(t.certs.reelles) == 1

    def test_une_relation_vers_un_autre_titre_ne_retire_rien(self):
        kanye, remix = self._remix_de_kanye()
        remix.relationships = [{"type": "remix_of", "title": "Autre chose", "artist": "Stromae"}]
        matcher = _FakeMatcher(
            tracks={"Alors on danse": [_match(artist_name="STROMAE", title="ALORS ON DANSE")]}
        )
        apply_certifications(kanye, [remix], matcher)
        assert len(remix.certs.reelles) == 1

    def test_l_echo_est_recalcule_a_chaque_application(self):
        artist, socle, live = self._disco()
        matcher = _FakeMatcher(tracks={"Suzy (Live 2006)": [_match(title="Suzy (Live 2006)")]})
        apply_certifications(artist, [socle, live], matcher)
        apply_certifications(artist, [socle, live], matcher)
        assert len(socle.certs.echos) == 1

    def test_socle_par_le_titre_quand_la_relation_manque(self):
        artist, socle, live = self._disco()
        live.relationships = []
        matcher = _FakeMatcher(tracks={"Suzy (Live 2006)": [_match(title="Suzy (Live 2006)")]})
        apply_certifications(artist, [socle, live], matcher)
        assert len(socle.certs.echos) == 1


class _MatcherParArtiste:
    """Répond selon l'ARTISTE cherché : c'est ce que les règles d'homonymie
    décident (2026-09-25)."""

    def __init__(self, par_artiste):
        self.par_artiste = par_artiste
        self.cherches = []

    def get_track_certifications(self, artist, title, extra_artists=None, **_):
        self.cherches.append(artist)
        out = []
        for a in [artist, *(extra_artists or [])]:
            out += self.par_artiste.get(a, [])
        return out


class TestHomonymesDepuisE36:
    """Les fiches homonymes d'un artiste ne reçoivent plus les certifs de
    l'enregistrement certifié (2026-09-25)."""

    def test_reprise_ou_l_artiste_n_est_qu_auteur_sans_certif(self):
        from src.models.track import Credit, CreditRole  # noqa: F401

        kanye = Artist(name="Kanye West")
        glee = Track(title="American Boy", artist=kanye, is_featuring=True)
        glee.primary_artist_name, glee.secondary_role = "Glee Cast", "Writer"
        m = _MatcherParArtiste(
            {"Kanye West": [_match(artist_name="ESTELLE FT KANYE WEST", title="AMERICAN BOY")]}
        )
        apply_certifications(kanye, [glee], m)
        assert glee.certs.entries == []
        assert m.cherches == []  # rien n'est même cherché

    def test_production_compte_par_l_interprete(self):
        """« Si t'as fait la prod, t'as participé activement au morceau. »"""
        kanye = Artist(name="Kanye West")
        t = Track(title="Heaven", artist=kanye, is_featuring=True)
        t.primary_artist_name, t.secondary_role = "John Legend", "Producer"
        m = _MatcherParArtiste(
            {
                "John Legend": [_match(artist_name="JOHN LEGEND", title="HEAVEN")],
                "Kanye West": [_match(artist_name="KANYE WEST", title="HEAVEN")],
            }
        )
        apply_certifications(kanye, [t], m)
        assert [e["artist_name"] for e in t.certs.entries] == ["JOHN LEGEND"]

    def test_production_lue_dans_les_credits(self):
        """Genius range « Additional Vocals » AVANT « Producer » : le rôle seul
        aurait privé un vrai producteur de ses certifs."""
        from src.models.track import Credit, CreditRole

        kanye = Artist(name="Kanye West")
        t = Track(title="X", artist=kanye, is_featuring=True)
        t.primary_artist_name, t.secondary_role = "Autre", "Additional Vocals"
        t.credits = [Credit(name="Kanye West", role=CreditRole.PRODUCER)]
        m = _MatcherParArtiste({"Autre": [_match(artist_name="AUTRE", title="X")]})
        apply_certifications(kanye, [t], m)
        assert len(t.certs.entries) == 1

    def test_feat_homonyme_ne_prend_pas_la_certif_de_l_artiste(self):
        """« Diamonds » de Teairra Marí ft. Kanye ≠ « DIAMONDS » de Kanye."""
        kanye = Artist(name="Kanye West")
        t = Track(title="Diamonds", artist=kanye, is_featuring=True)
        t.primary_artist_name = "Teairra Marí"
        m = _MatcherParArtiste({"Kanye West": [_match(artist_name="KANYE WEST", title="DIAMONDS")]})
        apply_certifications(kanye, [t], m)
        assert t.certs.entries == []

    def test_feat_garde_la_certif_qui_credite_un_autre_invite(self):
        """« Bande organisée » : principal Genius « 13 Organisé » (projet), le
        SNEP crédite « JUL FEAT. SCH, NAPS… » — Jul est un invité du morceau."""
        from src.models.track import Credit, CreditRole

        sch = Artist(name="SCH")
        t = Track(title="Bande organisée", artist=sch, is_featuring=True)
        t.primary_artist_name = "13 Organisé"
        t.credits = [
            Credit(name="JuL", role=CreditRole.FEATURED),
            Credit(name="SCH", role=CreditRole.FEATURED),
        ]
        m = _MatcherParArtiste(
            {"SCH": [_match(artist_name="JUL FEAT. SCH, NAPS, KOFS", title="BANDE ORGANISÉE")]}
        )
        apply_certifications(sch, [t], m)
        assert len(t.certs.entries) == 1

    def test_suffixe_genius_retire(self):
        orelsan = Artist(name="OrelSan")
        t = Track(title="Millions", artist=orelsan, is_featuring=True)
        t.primary_artist_name = "No Limit (FRA)"
        m = _MatcherParArtiste(
            {"OrelSan": [_match(artist_name="NO LIMIT, ORELSAN, NINHO", title="MILLIONS")]}
        )
        apply_certifications(orelsan, [t], m)
        assert len(t.certs.entries) == 1


def test_alias_confirme_vaut_fiche_propre():
    """« PABLO » : interprète « Ye » = Kanye West sous alias confirmé. Genius lit
    un rôle de production, c'est pourtant SA fiche (2026-09-25)."""
    kanye = Artist(name="Kanye West")
    t = Track(title="PABLO", artist=kanye, is_featuring=True)
    t.primary_artist_name, t.secondary_role = "Ye", "Producer"
    m = _MatcherParArtiste({"Kanye West": [_match(artist_name="KANYE WEST", title="PABLO")]})
    apply_certifications(kanye, [t], m, alias=("Ye",))
    assert len(t.certs.entries) == 1
    apply_certifications(kanye, [t], m)  # sans l'alias : un autre interprète
    assert t.certs.entries == []


def test_une_certif_refusee_a_la_main_n_est_plus_rattachee(monkeypatch, tmp_path):
    """Panneau « À trancher » (2026-09-27) : sans mémoire, le matcher reposerait
    la certification retirée au prochain « Appliquer les certifs »."""
    from src.utils import corrections_fiches

    monkeypatch.setattr(corrections_fiches, "FICHIER", tmp_path / "fiches.json")
    corrections_fiches._cache.update(chemin=None)
    artist = Artist(name="Booba")
    track = Track(title="Temps mort 2.0", artist=artist, genius_id=5)
    fausse = _match(
        artist_name="BOOBA", title="TEMPS MORT", certification="Or", certification_date="2003-01-21"
    )
    juste = _match(
        artist_name="BOOBA",
        title="TEMPS MORT 2.0",
        certification="Or",
        certification_date="2016-02-01",
    )
    matcher = _FakeMatcher(tracks={"Temps mort 2.0": [fausse, juste]})

    corrections_fiches.memoriser_certif_refusee(track, fausse)
    apply_certifications(artist, [track], matcher)
    assert track.certs.entries == [juste]


class TestTeteDuCreditEtHomonymes:
    """2026-10-11 : une certif ne va plus à la ligne d'invité du disque d'un
    autre, ni deux fois à deux pages homonymes d'un même artiste."""

    def test_un_invite_du_credit_n_est_pas_l_interprete(self):
        """« AYA NAKAMURA FEAT. SDM » allait au « Daddy » de SDM (feat. Booba,
        2021) — SDM n'y est qu'invité, c'est le disque d'Aya Nakamura."""
        sdm = Artist(name="SDM")
        le_sien = Track(title="Daddy", artist=sdm, release_date="2021-04-08")
        chez_aya = Track(title="Daddy", artist=sdm, release_date="2023-01-27", is_featuring=True)
        chez_aya.primary_artist_name = "Aya Nakamura"
        aya = _match(artist_name="AYA NAKAMURA FEAT. SDM", title="DADDY", release_date="2023-01-27")
        a_lui = _match(artist_name="SDM FEAT. BOOBA", title="DADDY", release_date="2021-04-08")
        m = _MatcherParArtiste({"SDM": [aya, a_lui]})
        apply_certifications(sdm, [le_sien, chez_aya], m)
        assert [e["artist_name"] for e in le_sien.certs.entries] == ["SDM FEAT. BOOBA"]
        assert [e["artist_name"] for e in chez_aya.certs.entries] == ["AYA NAKAMURA FEAT. SDM"]

    def test_la_fiche_au_bon_millesime_garde_la_certif(self):
        """Travis « OUTSIDE » (2025) portait le Gold 2024 du « outside » de 2016."""
        travis = Artist(name="Travis Scott")
        v2016 = Track(title="outside", artist=travis, release_date="2016-09-02")
        v2025 = Track(title="OUTSIDE", artist=travis, release_date="2025-07-13")
        gold = _match(
            artist_name="TRAVIS SCOTT",
            title="OUTSIDE",
            certification="Gold",
            certification_date="2024-08-28",
            release_date="2016-09-01",
            body="RIAA",
        )
        apply_certifications(travis, [v2016, v2025], _MatcherParArtiste({"Travis Scott": [gold]}))
        assert len(v2016.certs.entries) == 1
        assert v2025.certs.entries == []

    def test_une_page_datee_passe_avant_une_page_sans_date(self):
        kanye = Artist(name="Kanye West")
        datee = Track(title="Famous", artist=kanye, release_date="2016-02-14")
        sans_date = Track(title="Famous", artist=kanye)
        m = _MatcherParArtiste({"Kanye West": [_match(artist_name="KANYE WEST", title="FAMOUS")]})
        apply_certifications(kanye, [datee, sans_date], m)
        assert len(datee.certs.entries) == 1
        assert sans_date.certs.entries == []

    def test_a_egalite_les_deux_fiches_la_gardent(self):
        """Une égalité est une fusion à faire, pas un choix à deviner."""
        kanye = Artist(name="Kanye West")
        a = Track(title="Life Of The Party", artist=kanye, release_date="2021-08-29")
        b = Track(title="Life of the Party", artist=kanye, release_date="2021-08-29")
        m = _MatcherParArtiste(
            {"Kanye West": [_match(artist_name="KANYE WEST", title="LIFE OF THE PARTY")]}
        )
        apply_certifications(kanye, [a, b], m)
        assert len(a.certs.entries) == len(b.certs.entries) == 1

    def test_un_projet_principal_passe_toujours_par_ses_interpretes(self):
        """Le principal Genius est parfois un PROJET (« 13 Organisé ») que
        l'organisme ne crédite pas : il nomme Jul, en tête."""
        sch = Artist(name="SCH")
        t = Track(title="Bande organisée", artist=sch, is_featuring=True)
        t.primary_artist_name = "13 Organisé"
        from src.models.track import Credit, CreditRole

        t.credits = [Credit(name="Jul", role=CreditRole.FEATURED)]
        m = _MatcherParArtiste(
            {"SCH": [_match(artist_name="JUL FEAT. SCH, KOFS", title="BANDE ORGANISÉE")]}
        )
        apply_certifications(sch, [t], m)
        assert len(t.certs.entries) == 1


class _MatcherAuJuge:
    """Répond par le JUGE passé (le pré-filtre du vrai matcher ne voit que des
    titres équivalents) : sans juge, rien."""

    def __init__(self, certifs):
        self.certifs = certifs

    def get_track_certifications(self, artist, title, extra_artists=None, juge=None):
        noms = {artist, *(extra_artists or [])}
        return [
            m for a, m in self.certifs if a in noms and juge is not None and juge(title, m["title"])
        ]


class TestCertifsNonReliees20261124:
    """Les certifs que l'audit `certif_non_reliee` disait admises mais que la
    pose ne posait pas (2026-11-24)."""

    def test_le_sous_titre_omis_par_l_organisme_quand_il_nomme_l_invite(self):
        from src.models.track import Credit, CreditRole

        cudi = Artist(name="Kid Cudi")
        t = Track(title="Pursuit of Happiness (Nightmare)", artist=cudi)
        t.credits = [
            Credit(name="MGMT", role=CreditRole.FEATURED),
            Credit(name="Ratatat", role=CreditRole.FEATURED),
        ]
        bpi = _match(
            title="PURSUIT OF HAPPINESS", artist_name="KID CUDI FT MGMT & RATATAT", body="BPI"
        )
        riaa = _match(title="PURSUIT OF HAPPINESS (NIGHTMARE)", artist_name="KID CUDI", body="RIAA")
        m = _MatcherAuJuge([("Kid Cudi", bpi), ("Kid Cudi", riaa)])
        apply_certifications(cudi, [t], m)
        assert sorted(e["body"] for e in t.certs.entries) == ["BPI", "RIAA"]
        # Sans organisme qui la certifie sous son titre complet : rien.
        t2 = Track(title="Pursuit of Happiness (Nightmare)", artist=cudi)
        t2.credits = list(t.credits)
        apply_certifications(cudi, [t2], _MatcherAuJuge([("Kid Cudi", bpi)]))
        assert t2.certs.entries == []

    def test_l_invite_seul_ne_suffit_pas(self):
        """« Runaway (Film) », où Pusha T est crédité : simulé le 2026-11-24."""
        from src.models.track import Credit, CreditRole

        cudi = Artist(name="Kid Cudi")
        t = Track(title="Runaway (Film)", artist=cudi)
        t.credits = [Credit(name="Pusha T", role=CreditRole.FEATURED)]
        bpi = _match(title="RUNAWAY", artist_name="KANYE WEST FT PUSHA T", body="BPI")
        apply_certifications(cudi, [t], _MatcherAuJuge([("Kid Cudi", bpi)]))
        assert t.certs.entries == []

    def test_le_principal_prouve_quand_l_artiste_n_est_qu_invite(self):
        """Ninho, invité de Kore sur « Mon poto (Extrait de la BO…) » : la BRMA
        « Mon poto » (Kore & Ninho) se pose, la SNEP l'ayant au titre complet ;
        le même Diamant SNEP sous le titre court ne se pose pas deux fois
        (2026-12-07)."""
        ninho = Artist(name="Ninho")
        t = Track(
            title='Mon poto (Extrait de la BO de "En Passant Pécho")',
            artist=ninho,
            is_featuring=True,
        )
        t.primary_artist_name = "Kore"
        snep = _match(
            title="MON POTO (EXTRAIT DE LA BO DE « EN PASSANT PÉCHO »)",
            artist_name="KORE & NINHO",
            body="SNEP",
            certification="Diamant",
            certification_date="2021-12-09",
        )
        snep_court = {**snep, "title": "MON POTO"}
        brma = _match(
            title="Mon poto",
            artist_name="Kore & Ninho",
            body="BRMA",
            certification="Or",
            certification_date="2022-02-13",
        )
        m = _MatcherAuJuge([("Ninho", snep), ("Ninho", snep_court), ("Ninho", brma)])
        apply_certifications(ninho, [t], m)
        assert sorted(e["body"] for e in t.certs.entries) == ["BRMA", "SNEP"]

    def test_le_principal_seul_dans_le_credit_ne_prouve_rien(self):
        """« Champions » (Kanye West, Travis Scott en invité) ne prend pas la
        certif de « CHAMPION » créditée à Kanye seul (simulé le 2026-12-07)."""
        travis = Artist(name="Travis Scott")
        t = Track(title="Champions", artist=travis, is_featuring=True)
        t.primary_artist_name = "Kanye West"
        exact = _match(title="CHAMPIONS", artist_name="KANYE WEST & TRAVIS SCOTT", body="RIAA")
        autre = _match(
            title="CHAMPION", artist_name="KANYE WEST", body="BPI", certification_date="2023-12-01"
        )
        m = _MatcherAuJuge([("Travis Scott", exact), ("Travis Scott", autre)])
        apply_certifications(travis, [t], m)
        assert [e["title"] for e in t.certs.entries] == ["CHAMPIONS"]

    def test_la_formation_du_credit_de_la_fiche_est_cherchee(self):
        kanye = Artist(name="Kanye West")
        t = Track(title="CARNIVAL", artist=kanye)
        t.primary_artist_name = "¥$, Kanye West & Ty Dolla $ign"
        brma = _match(
            title="Carnival", artist_name="¥$ feat. Rich The Kid & Playboi Carti", body="BRMA"
        )
        m = _MatcherParArtiste({"¥$": [brma]})
        apply_certifications(kanye, [t], m, formations=("¥$",))
        assert [e["body"] for e in t.certs.entries] == ["BRMA"]

    def test_le_remix_d_un_autre_remixeur_n_est_pas_la_version_certifiee(self):
        from src.utils.version_descriptors import meme_version_certifiee

        assert not meme_version_certifiee(
            "DOLCE CAMARA (SNIGHT B REMIX)", "Dolce Camara (Dee Mad x Akalex Remix)"
        )
        assert meme_version_certifiee(
            "DOLCE CAMARA (SNIGHT B REMIX)", "Dolce Camara (Snight B Remix)"
        )


class TestSortieDeclaree:
    """« CHOUPETTA » (SNEP, SOFIANE seul, sortie 26/06/2020) est le
    « Choupetta » de HMZ ft. Sofiane sorti le même jour (2026-11-24)."""

    def _feat(self, sortie):
        sofiane = Artist(name="Sofiane")
        t = Track(title="Choupetta", artist=sofiane, is_featuring=True)
        t.primary_artist_name, t.release_date = "HMZ", sortie
        return sofiane, t

    def test_meme_sortie_le_feat_prend_la_certif(self):
        sofiane, t = self._feat("2020-06-26")
        snep = _match(title="CHOUPETTA", artist_name="SOFIANE", release_date="2020-06-26")
        apply_certifications(sofiane, [t], _MatcherParArtiste({"Sofiane": [snep]}))
        assert len(t.certs.entries) == 1

    def test_autre_sortie_rien(self):
        sofiane, t = self._feat("2019-01-11")
        snep = _match(title="CHOUPETTA", artist_name="SOFIANE", release_date="2020-06-26")
        apply_certifications(sofiane, [t], _MatcherParArtiste({"Sofiane": [snep]}))
        assert t.certs.entries == []


class TestGeneriqueDeSonDisque:
    """SNEP « INTRO » et « OUTRO » de NINHO, sortie 03/12/2021 = « Intro (Jefe) »
    et « Outro (Jefe) » ; l'« Outro » de *Destin* les portait (2026-12-17)."""

    def _fiche(self, titre, album, sortie, tid):
        t = Track(title=titre, artist=Artist(name="Ninho"), id=tid)
        t.album, t.release_date = album, sortie
        return t

    def _poser(self, fiches, *certifs):
        class Matcher:  # par titre, comme le vrai : « Intro (Jefe) » ne rend rien
            def get_track_certifications(self, artist, title, extra_artists=None, juge=None):
                return [dict(m) for m in certifs if m["title"].lower() == title.lower()]

        apply_certifications(Artist(name="Ninho"), fiches, Matcher())

    def test_la_certif_du_titre_nu_va_a_la_fiche_du_disque_sorti_ce_jour(self):
        jefe = self._fiche("Intro (Jefe)", "Jefe", "2021-12-03", 1)
        mils = self._fiche("Intro (M.I.L.S 3)", "M.I.L.S 3", "2020-03-07", 2)
        snep = _match(title="INTRO", artist_name="NINHO", release_date="2021-12-03")
        self._poser([jefe, mils], snep)
        assert len(jefe.certs.entries) == 1
        assert mils.certs.entries == []

    def test_l_outro_d_un_autre_disque_la_rend(self):
        destin = self._fiche("Outro", "Destin", "2019-03-22", 1)
        jefe = self._fiche("Outro (Jefe)", "Jefe", "2021-12-03", 2)
        snep = _match(title="OUTRO", artist_name="NINHO", release_date="2021-12-03")
        self._poser([destin, jefe], snep)
        assert destin.certs.entries == []
        assert len(jefe.certs.entries) == 1

    def test_sans_fiche_a_cette_sortie_le_titre_nu_la_garde(self):
        """SCH « Interlude » de *Rooftop* : la SNEP écrit 2023 pour 2019."""
        t = self._fiche("Interlude", "Rooftop", "2019-11-29", 1)
        snep = _match(title="INTERLUDE", artist_name="NINHO", release_date="2023-11-29")
        self._poser([t], snep)
        assert len(t.certs.entries) == 1

    def test_un_sous_titre_qui_n_est_pas_son_disque_ne_prend_rien(self):
        t = self._fiche("Intro (Remix)", "Jefe", "2021-12-03", 1)
        snep = _match(title="INTRO", artist_name="NINHO", release_date="2021-12-03")
        self._poser([t], snep)
        assert t.certs.entries == []


class TestCertifAuTitreNu:
    """SNEP « TA MEUF » sur « Ta meuf (la caille) » (décision utilisateur
    2026-12-21) : simulé sur toute la base, une seule fiche touchée."""

    CERTIF = {
        "title": "TA MEUF",
        "artist_name": "FAF LARAGE",
        "certification": "Or",
        "release_date": "2007-02-18",
    }

    def _poser(self, titre="Ta meuf (la caille)", date="2007-02-12", autres=(), **certif):
        faf = Artist(name="Faf Larage")
        t = Track(title=titre, artist=faf, release_date=date)
        fiches = [t, *(Track(title=x, artist=faf) for x in autres)]
        m = _MatcherAuJuge([("Faf Larage", _match(**{**self.CERTIF, **certif}))])
        apply_certifications(faf, fiches, m)
        return [e["title"] for e in t.certs.entries]

    def test_le_single_au_titre_nu_se_pose(self):
        assert self._poser() == ["TA MEUF"]

    def test_une_seule_preuve_manquante_suffit_a_refuser(self):
        assert self._poser(date="2008-02-12") == []  # autre sortie
        assert self._poser(titre="Ta meuf (Remix)") == []  # une version
        assert self._poser(artist_name="FAF LARAGE & IAM") == []  # crédit partagé
        assert self._poser(category="album") == []

    def test_une_autre_fiche_au_titre_nu_garde_la_certif(self):
        assert self._poser(autres=("Ta meuf",)) == []

    def test_l_interprete_est_un_autre(self):
        faf = Artist(name="Faf Larage")
        t = Track(title="Ta meuf (la caille)", artist=faf, release_date="2007-02-12")
        t.primary_artist_name = "Solo"
        apply_certifications(faf, [t], _MatcherAuJuge([("Faf Larage", _match(**self.CERTIF))]))
        assert t.certs.entries == []
