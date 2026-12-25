"""Héritage des fiches de version existantes (2026-09-26).

Deux décisions utilisateur : la table d'héritage s'applique aux versions DÉJÀ en
base (pas seulement à la création), et un INSTRUMENTAL reçoit aussi le BPM et la
tonalité de son original — le même beat. En observations de REPLI : une vraie
mesure de la version l'emporte toujours.
"""

import pytest
from sqlalchemy import text

from src.enrichment.observation import Observation
from src.enrichment.reconcile import reconcile
from src.models import Artist, Track
from src.models.track import Credit, CreditRole
from src.services.versions import heriter_versions
from src.utils.version_heritage import extrait_sans_les_paroles, heriter, socle_parmi


def _t(titre, **kw):
    t = Track(title=titre, artist=Artist(name="Booba"))
    for k, v in kw.items():
        setattr(t, k, v)
    return t


def _original():
    o = _t("Boulbi")
    o.credits = [
        Credit("Booba", CreditRole.WRITER),
        Credit("Animalsons", CreditRole.PRODUCER),
    ]
    o.audio.bpm, o.audio.key, o.audio.mode = 88, 1, 0
    return o


class TestRepli:
    def test_heritage_seul_fait_foi(self):
        r = reconcile([Observation("bpm", 88, "heritage")])
        assert r["bpm"].value == 88 and r["bpm"].source == "heritage"

    def test_une_vraie_mesure_l_emporte(self):
        r = reconcile([Observation("bpm", 88, "heritage"), Observation("bpm", 92, "songbpm")])
        assert r["bpm"].value == 92

    def test_tonalite_heritee_seule_puis_ecartee(self):
        seule = reconcile([Observation("key", 1, "heritage"), Observation("mode", 0, "heritage")])
        assert seule["key"].source == "heritage"
        avec = reconcile(
            [
                Observation("key", 1, "heritage"),
                Observation("mode", 0, "heritage"),
                Observation("key", 5, "reccobeats"),
                Observation("mode", 1, "reccobeats"),
            ]
        )
        assert avec["key"].value == 5


class TestInstrumental:
    def test_production_ecriture_bpm_et_tonalite(self):
        v = _t("Boulbi (Instrumental)")
        b = heriter(v, _original())
        assert {(c.name, c.role) for c in v.credits} == {
            ("Booba", CreditRole.WRITER),
            ("Animalsons", CreditRole.PRODUCER),
        }
        assert b.mesures
        assert {(o.field, o.value, o.source) for o in v.observations} == {
            ("bpm", 88, "heritage"),
            ("key", 1, "heritage"),
            ("mode", 0, "heritage"),
        }
        assert v.lyrics.instrumental is True

    def test_une_tonalite_incomplete_ne_passe_pas(self):
        o = _original()
        o.audio.mode = None
        v = _t("Boulbi (Instrumental)")
        heriter(v, o)
        assert {o.field for o in v.observations} == {"bpm"}

    def test_un_live_n_herite_pas_des_mesures(self):
        v = _t("Boulbi (Live)")
        assert not heriter(v, _original()).mesures
        assert not v.observations


class TestSocle:
    def test_original_unique(self):
        o = _original()
        assert socle_parmi("Boulbi (Instrumental)", [o, _t("Autre")]) is o

    def test_pas_une_version(self):
        assert socle_parmi("Boulbi", [_original()]) is None

    def test_homonymes_sans_choix(self):
        assert socle_parmi("Boulbi (Instrumental)", [_original(), _original()]) is None


def test_heriter_versions_en_base(data_manager):
    a = Artist(name="Booba")
    a.id = data_manager.save_artist(a)
    o = Track(title="Boulbi", artist=a)
    o.credits = [Credit("Animalsons", CreditRole.PRODUCER)]
    o.observations += [
        Observation("bpm", 88, "songbpm"),
        Observation("key", 1, "songbpm"),
        Observation("mode", 0, "songbpm"),
    ]
    data_manager.save_track(o)
    v = Track(title="Boulbi (Instrumental)", artist=a)
    vid = data_manager.save_track(v)

    tracks = data_manager.get_artist_tracks(a.id)
    assert heriter_versions(data_manager, tracks) == 1
    relues = {t.id: t for t in data_manager.get_artist_tracks(a.id)}
    relue = relues[vid]
    # Le BPM ARBITRÉ de l'original (la règle d'octave peut le doubler), pas
    # une observation brute : l'instrumental montre ce que l'original montre.
    assert relue.audio.bpm == relues[o.id].audio.bpm and relue.audio.key == 1
    assert relue.audio.bpm_source == "heritage"
    assert ("Animalsons", "heritage") in {(c.name, c.source) for c in relue.credits}
    # Idempotent : rien de plus à recevoir, la fiche n'est pas réécrite.
    assert heriter_versions(data_manager, data_manager.get_artist_tracks(a.id)) == 0
    with data_manager.engine.connect() as conn:
        assert (
            conn.execute(
                text(
                    "SELECT COUNT(*) FROM observations WHERE track_id = :i AND source = 'heritage'"
                ),
                {"i": vid},
            ).scalar()
            == 3
        )


def test_une_mesure_heritee_suit_son_original_et_part_avec_elle(data_manager):
    """K5 (2026-12-25) : la tonalité ne se rafraîchissait jamais (« Boulbi »), et un
    BPM que l'original n'a plus restait (« On contrôle la zone »)."""
    a = Artist(name="Booba")
    a.id = data_manager.save_artist(a)
    o = Track(title="Boulbi", artist=a)
    o.observations += [Observation("key", 1, "songbpm"), Observation("mode", 0, "songbpm")]
    oid = data_manager.save_track(o)
    v = Track(title="Boulbi (Instrumental)", artist=a)
    v.observations += [
        Observation("bpm", 174, "heritage"),
        Observation("key", 5, "heritage"),
        Observation("mode", 1, "heritage"),
    ]
    vid = data_manager.save_track(v)

    def passe():
        n = heriter_versions(data_manager, data_manager.get_artist_tracks(a.id))
        audio = {t.id: t for t in data_manager.get_artist_tracks(a.id)}[vid].audio
        return n, audio.bpm, audio.key, audio.mode

    assert passe() == (1, None, 1, 0)
    assert passe() == (0, None, 1, 0)
    for champ in ("key", "mode"):
        data_manager.delete_observations(oid, champ)
    assert passe() == (1, None, None, None)
    assert passe()[0] == 0


def test_un_bpm_seulement_herite_suit_le_verdict_courant_de_l_original(data_manager):
    # « Boulbi (Instrumental) » portait 174 en héritage : le verdict de
    # l'original sous la règle retirée le 2026-10-30 (un BPM isolé sous 90
    # doublé). L'héritage suit le verdict COURANT, sans attendre une mesure.
    a = Artist(name="Booba")
    a.id = data_manager.save_artist(a)
    o = Track(title="Boulbi", artist=a)
    o.observations.append(Observation("bpm", 87, "songbpm"))
    data_manager.save_track(o)
    v = Track(title="Boulbi (Instrumental)", artist=a)
    v.observations.append(Observation("bpm", 174, "heritage"))
    vid = data_manager.save_track(v)

    assert heriter_versions(data_manager, data_manager.get_artist_tracks(a.id)) == 1
    relue = {t.id: t for t in data_manager.get_artist_tracks(a.id)}[vid]
    assert (relue.audio.bpm, relue.audio.bpm_source) == (87, "heritage")
    # Idempotent, et une vraie mesure de la version n'est jamais remplacée.
    assert heriter_versions(data_manager, data_manager.get_artist_tracks(a.id)) == 0


def test_un_bpm_mesure_de_la_version_n_est_pas_remplace(data_manager):
    a = Artist(name="Booba")
    a.id = data_manager.save_artist(a)
    o = Track(title="Boulbi", artist=a)
    o.observations.append(Observation("bpm", 87, "songbpm"))
    data_manager.save_track(o)
    v = Track(title="Boulbi (Instrumental)", artist=a)
    v.observations.append(Observation("bpm", 90, "reccobeats"))
    vid = data_manager.save_track(v)

    heriter_versions(data_manager, data_manager.get_artist_tracks(a.id))
    relue = {t.id: t for t in data_manager.get_artist_tracks(a.id)}[vid]
    assert (relue.audio.bpm, relue.audio.bpm_source) == (90, "reccobeats")


class TestACappella:
    """Une a cappella est la VOIX seule (2026-09-27) : elle était rangée avec les
    instrumentaux, héritait du BPM et recevait un constat « instrumental »."""

    def test_paroles_et_ecriture_sans_mesures_ni_constat(self):
        o = _original()
        o.lyrics.text, o.lyrics.present = "des paroles", True
        v = _t("Boulbi (Acapella)")
        b = heriter(v, o)
        assert b.famille == "a_cappella" and not b.mesures and not v.observations
        assert v.lyrics.text == "des paroles" and v.lyrics.instrumental is None
        assert {(c.name, c.role) for c in v.credits} == {("Booba", CreditRole.WRITER)}


class TestInstrumentalDUnRemix:
    """L'instrumental d'un remix a le beat du REMIX (décision utilisateur)."""

    def test_le_modele_est_la_fiche_du_remix(self):
        remix = _t("Boulbi (Remix)")
        remix.audio.bpm = 140
        fiches = [_original(), remix]
        assert socle_parmi("Boulbi (Remix) [Instrumental]", fiches) is remix
        v = _t("Boulbi (Remix) [Instrumental]")
        heriter(v, remix)
        assert ("bpm", 140, "heritage") in {(o.field, o.value, o.source) for o in v.observations}

    def test_sans_fiche_du_remix_rien_n_est_herite_de_l_original(self):
        assert socle_parmi("Boulbi (Remix) [Instrumental]", [_original()]) is None


def test_ecrivains_de_reparation(data_manager):
    a = Artist(name="Flynt")
    a.id = data_manager.save_artist(a)
    v = Track(title="Haut la main (Acapella)", artist=a)
    v.observations += [Observation("bpm", 156, "heritage"), Observation("bpm", 90, "songbpm")]
    vid = data_manager.save_track(v)
    data_manager.constater_instrumental(vid)

    assert data_manager.retirer_mesures_heritees(vid) == 1
    assert data_manager.lever_constat_instrumental(vid)
    relue = {t.id: t for t in data_manager.get_artist_tracks(a.id)}[vid]
    assert relue.lyrics.instrumental is None and relue.audio.bpm_source == "songbpm"


def test_rien_a_heriter_quand_la_version_a_ses_propres_auteurs():
    # 2026-09-27 : l'héritage ajoutait des crédits que `save_track` retirait
    # (source directe) — la fiche était réécrite à chaque run, 302 chez Kanye.
    v = _t("Boulbi (Acoustic)")
    v.credits = [Credit("Booba", CreditRole.WRITER, source="youtube_topic")]
    b = heriter(v, _original())
    assert b.vide
    assert [(c.name, c.source) for c in v.credits] == [("Booba", "youtube_topic")]


def test_retirer_heritage_garde_l_ecriture_si_demande(data_manager):
    """Réparation du 2026-09-28 : une démo avait hérité paroles et production."""
    a = Artist(name="Kanye West")
    a.id = data_manager.save_artist(a)
    d = Track(title="Monster [Demo]", artist=a)
    d.credits = [
        Credit("Kanye West", CreditRole.WRITER, source="heritage"),
        Credit("Mike Dean", CreditRole.PRODUCER, source="heritage"),
        Credit("Hype Williams", CreditRole.VIDEO_DIRECTOR, source="genius"),
    ]
    d.lyrics.text, d.lyrics.present, d.lyrics.source = "Paroles de Monster", True, "heritage:1"
    tid = data_manager.save_track(d)

    assert data_manager.retirer_heritage(tid, garder_ecriture=True) == (1, True)
    (relue,) = data_manager.get_artist_tracks(a.id)
    assert {(c.name, c.source) for c in relue.credits} == {
        ("Kanye West", "heritage"),
        ("Hype Williams", "genius"),
    }
    assert relue.lyrics.text is None and not relue.lyrics.present
    # Une référence : rien de l'héritage ne reste, le crédit direct si.
    assert data_manager.retirer_heritage(tid, garder_ecriture=False) == (1, False)
    (relue,) = data_manager.get_artist_tracks(a.id)
    assert [c.name for c in relue.credits] == ["Hype Williams"]


class TestReprise:
    """« Heartless (Studio Version) » de Kris Allen, sur *Season 8 Favorite
    Performances* : rangée « edition » par son titre, la reprise héritait des
    19 crédits de production de Kanye West (2026-11-10)."""

    _REPRISE = [{"type": "cover_of", "title": "Boulbi", "artist": "Booba", "url": "x"}]

    def test_une_reprise_n_herite_pas_de_la_production(self):
        r = _t("Boulbi (Studio Version)", relationships=self._REPRISE)
        bilan = heriter(r, _original())
        assert bilan.famille == "reprise"
        assert {(c.name, c.role) for c in r.credits} == {("Booba", CreditRole.WRITER)}

    def test_le_meme_titre_sans_relation_reste_une_edition(self):
        e = _t("Boulbi (Studio Version)")
        heriter(e, _original())
        assert ("Animalsons", CreditRole.PRODUCER) in {(c.name, c.role) for c in e.credits}

    def test_l_audit_et_la_reparation_jugent_la_production_heritee(self, data_manager):
        from src.utils.version_heritage import ROLE_NON_TRANSMIS, heritage_sans_source

        assert heritage_sans_source(
            "Heartless (Studio Version)",
            [("No I.D.", "Co-Producer"), ("Kanye West", "Writer")],
            [("No I.D.", "Co-Producer", "genius"), ("Kanye West", "Writer", "genius")],
            relations=self._REPRISE,
        ) == [("No I.D.", "Co-Producer", ROLE_NON_TRANSMIS)]

        a = Artist(name="Kanye West")
        a.id = data_manager.save_artist(a)
        r = Track(title="Heartless (Studio Version)", artist=a)
        r.credits = [
            Credit("Kanye West", CreditRole.WRITER, source="genius"),
            Credit("No I.D.", CreditRole.CO_PRODUCER, source="heritage"),
        ]
        r.lyrics.text, r.lyrics.present, r.lyrics.source = "Paroles", True, "heritage:1"
        tid = data_manager.save_track(r)
        assert data_manager.retirer_heritage(tid, garder_ecriture=True, garder_paroles=True) == (
            1,
            False,
        )
        (relue,) = data_manager.get_artist_tracks(a.id)
        assert [c.name for c in relue.credits] == ["Kanye West"]
        assert relue.lyrics.text == "Paroles"


class TestExtraitSansLesParoles:
    """NTM « Le monde de demain (Live à Paris-Bercy 2008) » : 34 s, et les 540
    mots de l'original (2026-12-24). Un extrait n'hérite pas des paroles."""

    TEXTE = " ".join(["mot"] * 540)

    @pytest.mark.parametrize(
        ("durees", "recues"),
        [
            ({"deezer": 34, "spotify_web": 34}, False),
            ({"deezer": 34, "spotify_web": 250}, True),  # catalogues en désaccord
            ({"youtube_video": 34}, True),  # une vidéo ne prouve rien
            ({}, True),
        ],
    )
    def test_les_auteurs_passent_pas_les_paroles(self, durees, recues):
        o, v = _t("Le monde de demain", id=1), _t("Le monde de demain (Live)")
        o.lyrics.text = self.TEXTE
        o.credits = [Credit("Joeystarr", CreditRole.WRITER, source="genius")]
        v.durations_observees = durees
        heriter(v, o)
        assert bool(v.lyrics.text) is recues
        assert [c.name for c in v.credits] == ["Joeystarr"]

    def test_un_segment_de_dj_mix_n_est_pas_juge(self):
        v = _t("Le monde de demain [Mixed]", durations_observees={"apple_music": 34})
        assert not extrait_sans_les_paroles(v, self.TEXTE)

    def test_les_paroles_deja_heritees_partent(self, data_manager):
        a = Artist(name="Suprême NTM")
        a.id = data_manager.save_artist(a)
        o = Track(title="Le monde de demain", artist=a)
        o.genius_id = 1
        o.lyrics.text, o.lyrics.present, o.lyrics.source = self.TEXTE, True, "genius"
        o.credits = [Credit("Joeystarr", CreditRole.WRITER, source="genius")]
        data_manager.save_track(o)
        v = Track(title="Le monde de demain (Live)", artist=a)
        v.genius_id = 2
        data_manager.save_track(v)
        heriter_versions(data_manager, data_manager.get_artist_tracks(a.id))

        def version():
            return next(t for t in data_manager.get_artist_tracks(a.id) if t.id == v.id)

        assert version().lyrics.text
        with data_manager.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO observations (track_id, field, value, source, seen_at) "
                    "VALUES (:t, 'duration', '34', 'deezer', '2026-12-24')"
                ),
                {"t": v.id},
            )

        assert heriter_versions(data_manager, data_manager.get_artist_tracks(a.id)) == 1
        relue = version()
        assert not relue.lyrics.text and not relue.lyrics.source
        assert [c.name for c in relue.credits] == ["Joeystarr"]
        assert heriter_versions(data_manager, data_manager.get_artist_tracks(a.id)) == 0
