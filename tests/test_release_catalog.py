"""Parutions e31 : N↔N, garde-fous d'identité et reprise des albums legacy."""

from sqlalchemy import text

from src.models import Artist, ReleaseObservation, Track
from src.services import ecarts_deezer as ed
from tests.aides_parutions import parution_sans_piste, poser_parution


def _artist(dm, name="Diam's", deezer_id=123):
    artist = Artist(name=name, deezer_id=deezer_id)
    artist.id = dm.save_artist(artist)
    return artist


def _track(dm, artist, title="Car tu portes mon nom", **kwargs):
    track = Track(title=title, artist=artist, **kwargs)
    track.id = dm.save_track(track)
    return track


def test_un_morceau_peut_etre_lie_a_trois_parutions_sans_dupliquer_sa_fiche(data_manager):
    artist = _artist(data_manager)
    track = _track(data_manager, artist, album="Dans ma bulle")
    poser_parution(data_manager, track.id, "Dans ma bulle")
    poser_parution(data_manager, track.id, "Dans ma bulle — Deluxe")
    poser_parution(
        data_manager,
        track.id,
        "Hits 2007",
        credited_artist_name="Compilation",
        scope="appearance",
    )

    assert len(data_manager.get_artist_tracks(artist.id)) == 1
    assert [r["title"] for r in data_manager.get_track_releases(track.id)] == [
        "Dans ma bulle",
        "Dans ma bulle — Deluxe",
        "Hits 2007",
    ]
    assert [r["title"] for r in data_manager.get_release_tracks_for_artist(artist.id)] == [
        "Dans ma bulle",
        "Dans ma bulle — Deluxe",
    ]


def test_le_repere_se_reconnait_malgre_la_graphie_du_distributeur(data_manager):
    """« Donda » (Genius, fiche) face à « DONDA » (Deezer, parution) : 509 liens
    en base où l'égalité exacte ne voyait pas le repère (2026-09-24)."""
    artist = _artist(data_manager)
    track = _track(data_manager, artist, album="Don’t Panik Tape ")
    original = poser_parution(data_manager, track.id, "Don't Panik Tape")
    poser_parution(data_manager, track.id, "Deluxe")

    assert data_manager.unlink_track_from_release(original, track.id) == "needs_replacement"
    assert (
        data_manager.unlink_track_from_release(original, track.id, clear_reference=True)
        == "removed"
    )
    assert data_manager.get_artist_tracks(artist.id)[0].album is None


def test_delier_un_lien_absent(data_manager):
    artist = _artist(data_manager)
    track = _track(data_manager, artist, album="A")
    release = parution_sans_piste(data_manager, artist.id, "B")
    assert data_manager.unlink_track_from_release(release, track.id) == "missing"


def test_remplacant_qui_ne_contient_pas_le_morceau_refuse(data_manager):
    import pytest

    artist = _artist(data_manager)
    track = _track(data_manager, artist, album="A")
    a = poser_parution(data_manager, track.id, "A")
    ailleurs = parution_sans_piste(data_manager, artist.id, "Ailleurs")
    with pytest.raises(ValueError):
        data_manager.unlink_track_from_release(a, track.id, replacement_release_id=ailleurs)
    assert [r["title"] for r in data_manager.get_track_releases(track.id)] == ["A"]


def test_quitter_un_autre_disque_ne_deplace_pas_le_repere(data_manager):
    """Georgio, 8 fiches de *Héra* sorties de « XX5 » (2026-11-25)."""
    artist = _artist(data_manager)
    track = _track(data_manager, artist, album="Héra")
    poser_parution(data_manager, track.id, "Héra")
    reedition = poser_parution(data_manager, track.id, "Ἥρα (Héra réédition)")
    xx5 = poser_parution(data_manager, track.id, "XX5")
    assert (
        data_manager.unlink_track_from_release(
            xx5, track.id, replacement_release_id=reedition, clear_reference=True
        )
        == "removed"
    )
    assert data_manager.get_artist_tracks(artist.id)[0].album == "Héra"


def test_retrait_de_l_album_de_reference_exige_un_choix_explicite(data_manager):
    artist = _artist(data_manager)
    track = _track(data_manager, artist, album="Original")
    original = poser_parution(data_manager, track.id, "Original")
    deluxe = poser_parution(data_manager, track.id, "Deluxe")

    assert data_manager.unlink_track_from_release(original, track.id) == "needs_replacement"
    assert (
        data_manager.unlink_track_from_release(original, track.id, replacement_release_id=deluxe)
        == "removed"
    )
    assert data_manager.get_artist_tracks(artist.id)[0].album == "Deluxe"


def test_lien_idempotent_et_fusion_reunit_les_parutions(data_manager):
    artist = _artist(data_manager)
    keep = _track(data_manager, artist, "Titre")
    # save_track normalise les doublons de casse : créer une seconde ligne brute
    # est nécessaire ici pour exercer la mécanique de fusion.
    with data_manager.engine.begin() as conn:
        conn.exec_driver_sql(
            "INSERT INTO tracks (title, artist_id) VALUES ('Titre bis', ?)", (artist.id,)
        )
        duplicate_id = conn.exec_driver_sql("SELECT last_insert_rowid()").scalar_one()
    poser_parution(data_manager, keep.id, "Album A")
    poser_parution(data_manager, duplicate_id, "Album B")
    assert data_manager.merge_tracks(keep.id, duplicate_id)
    assert {r["title"] for r in data_manager.get_track_releases(keep.id)} == {"Album A", "Album B"}


def test_deezer_lie_une_identite_forte_et_ne_coche_pas_titre_duree(data_manager):
    artist = _artist(data_manager)
    known = _track(data_manager, artist, deezer_id=900, duration=200)
    album = ed.AlbumDeezer(
        id=8,
        title="Compilation",
        artist_id=999,
        artist_name="Tiers",
        pistes=[ed.PisteDeezer(id=900, title=known.title, duration=200, position=4)],
    )
    links, _ = ed.classer([album], [known], [], artist.deezer_id)
    assert [(e.nature, e.matched_by, e.coche) for e in links] == [("link", "deezer_id", True)]

    # Sur le disque d'un AUTRE, le titre ne prouve rien tant que l'artiste
    # n'y est pas crédité (homonyme) ; crédité, c'est une apparition connue.
    weak = ed.AlbumDeezer(
        id=9,
        title="Autre compilation",
        artist_id=999,
        artist_name="Tiers",
        pistes=[ed.PisteDeezer(id=901, title=known.title, duration=200, position=4)],
    )
    assert ed.classer([weak], [known], [], artist.deezer_id) == ([], ["Autre compilation"])
    weak.pistes[0].contributors = [(artist.deezer_id, artist.name)]
    links, _ = ed.classer([weak], [known], [], artist.deezer_id)
    assert [(e.nature, e.matched_by, e.coche) for e in links] == [("link", "title_duration", True)]


def test_une_page_notee_en_edition_n_est_plus_proposee(data_manager):
    """Kanye « Ni**as In Paris (Album Version Edited) » : notée en édition de la
    fiche, la page ressortait « absent » à chaque run (2026-10-27)."""
    from src.utils.editions import rattacher

    artist = _artist(data_manager)
    known = _track(data_manager, artist, duration=219)
    album = ed.AlbumDeezer(
        id=11,
        title="Album",
        artist_id=artist.deezer_id,
        artist_name=artist.name,
        pistes=[ed.PisteDeezer(id=903, title="Clean (Album Version Edited)", duration=219)],
    )
    ecarts, _ = ed.classer([album], [known], [], artist.deezer_id)
    assert [e.nature for e in ecarts] == ["album_absent"]

    rattacher(data_manager, known, "Clean (Album Version Edited)", "deezer", deezer_id=903)
    connues = data_manager.get_artist_edition_deezer_ids(artist.id)
    assert connues == {903}
    ecarts, _ = ed.classer([album], [known], [], artist.deezer_id, editions_connues=connues)
    assert ecarts == []


def test_deezer_propose_sans_lier_titre_identique_duree_incompatible(data_manager):
    artist = _artist(data_manager)
    known = _track(data_manager, artist, duration=200)
    album = ed.AlbumDeezer(
        id=10,
        title="Live",
        artist_id=artist.deezer_id,
        artist_name=artist.name,
        pistes=[ed.PisteDeezer(id=902, title=known.title, duration=300, position=1)],
    )
    ecarts, _ = ed.classer([album], [known], [], artist.deezer_id)
    assert [(e.nature, e.matched_by) for e in ecarts] == [
        ("link_candidate", "title_duration_conflict")
    ]
    assert not ecarts[0].coche


def test_une_observation_deezer_adopte_la_parution_heritee(data_manager):
    """Un album connu de `tracks.album` n'ouvre pas une seconde parution au
    premier rattachement Deezer : la parution héritée reçoit l'identifiant.
    Une seconde édition Deezer du même titre reste une parution distincte."""
    artist = _artist(data_manager)
    track = _track(data_manager, artist, album="Dans ma bulle")
    heritee = poser_parution(
        data_manager, track.id, "Dans Ma Bulle", source="legacy", confidence="legacy"
    )

    data_manager.record_release_observations(
        track.id,
        [ReleaseObservation(title="Dans ma bulle", source="deezer", external_release_id=12)],
    )
    assert [(r["id"], r["deezer_album_id"]) for r in data_manager.get_track_releases(track.id)] == [
        (heritee, 12)
    ]
    data_manager.record_release_observations(
        track.id,
        [ReleaseObservation(title="Dans ma bulle", source="deezer", external_release_id=13)],
    )
    assert [r["deezer_album_id"] for r in data_manager.get_track_releases(track.id)] == [12, 13]


def test_observations_multi_sources_partagent_la_parution_sans_modifier_le_repere(data_manager):
    artist = _artist(data_manager)
    track = _track(data_manager, artist, album="Original")
    track.release_observations.extend(
        [
            ReleaseObservation(
                title="Deluxe",
                source="deezer",
                external_release_id=12,
                external_track_id=99,
                release_date="2020-01-01",
            ),
            ReleaseObservation(
                title="Deluxe",
                source="genius",
                external_release_id=44,
                external_track_id=track.genius_id,
                release_date="2020-01-01",
                confidence="confirmed",
            ),
            ReleaseObservation(
                title="Compilation ambiguë",
                source="genius",
                confidence="suggested",
                scope="appearance",
            ),
        ]
    )
    data_manager.save_track(track)

    releases = data_manager.get_track_releases(track.id)
    assert track.album == "Original"
    assert [(row["title"], row["status"]) for row in releases] == [
        ("Deluxe", "confirmed"),
        ("Compilation ambiguë", "suggested"),
    ]
    with data_manager.engine.connect() as conn:
        identifiers = conn.exec_driver_sql(
            "SELECT source, external_id FROM release_identifiers ORDER BY source"
        ).fetchall()
        proofs = conn.exec_driver_sql(
            "SELECT source FROM release_track_sources ORDER BY source"
        ).fetchall()
    assert identifiers == [("deezer", "12"), ("genius", "44")]
    assert proofs == [("deezer",), ("genius",), ("genius",)]


def test_changer_album_repere_ne_supprime_aucun_lien(data_manager):
    artist = _artist(data_manager)
    track = _track(data_manager, artist, album="Original")
    poser_parution(data_manager, track.id, "Original")
    deluxe = poser_parution(data_manager, track.id, "Deluxe")

    assert data_manager.set_track_reference_release(track.id, deluxe)
    assert data_manager.get_artist_tracks(artist.id)[0].album == "Deluxe"
    assert {row["title"] for row in data_manager.get_track_releases(track.id)} == {
        "Original",
        "Deluxe",
    }


def test_lien_deezer_prouve_est_ecrit_sans_rester_dans_le_bilan(data_manager):
    artist = _artist(data_manager)
    track = _track(data_manager, artist, deezer_id=900)
    album = ed.AlbumDeezer(
        id=81,
        title="Deluxe",
        artist_id=artist.deezer_id,
        artist_name=artist.name,
        pistes=[ed.PisteDeezer(id=900, title=track.title, position=2)],
    )
    ecarts, _ = ed.classer([album], [track], [], artist.deezer_id)
    bilan = ed.BilanEcarts(ecarts=ecarts)

    assert ed.rattacher_liens_confirmes(data_manager, artist, bilan) == 1
    assert bilan.ecarts == [] and bilan.rattachements_auto == 1
    assert [
        (row["title"], row["track_number"]) for row in data_manager.get_track_releases(track.id)
    ] == [("Deluxe", 2)]


# ── Lot 2 (2026-09-22) : un lien renseigne la fiche ──────────────────────────


def _piste(id_, title, *, duration=None, isrc=None, position=1, link=None):
    return ed.PisteDeezer(
        id=id_, title=title, duration=duration, isrc=isrc, position=position, link=link
    )


def _album(id_, title, pistes, artist, *, artist_id=None, artist_name=None):
    return ed.AlbumDeezer(
        id=id_,
        title=title,
        artist_id=artist_id if artist_id is not None else artist.deezer_id,
        artist_name=artist_name or artist.name,
        pistes=pistes,
    )


def _colonnes(dm, track_id):
    from sqlalchemy import text

    with dm.engine.connect() as conn:
        return (
            conn.execute(
                text(
                    "SELECT duration, isrc, release_date, deezer_id, deezer_url "
                    "FROM tracks WHERE id = :t"
                ),
                {"t": track_id},
            )
            .mappings()
            .one()
        )


def _observations(dm, track_id):
    from sqlalchemy import text

    with dm.engine.connect() as conn:
        return {
            (r[0], r[1]): r[2]
            for r in conn.execute(
                text("SELECT field, source, value FROM observations WHERE track_id = :t"),
                {"t": track_id},
            )
        }


def test_un_lien_au_titre_seul_renseigne_la_fiche(data_manager):
    """Fiche sans durée, sans id, sans ISRC : c'est exactement le cas des 40 %
    que la recherche par morceau ne sert plus — le catalogue les comble."""
    artist = _artist(data_manager)
    track = _track(data_manager, artist, album="Album")
    piste = _piste(900, track.title, duration=203, isrc="FRXXX0000001", link="https://d/900")
    album = _album(81, "Album", [piste], artist)
    album.release_date = "2020-01-01"
    ecarts, _ = ed.classer([album], [track], [], artist.deezer_id)
    assert [(e.nature, e.matched_by) for e in ecarts] == [("link", "title")]
    bilan = ed.BilanEcarts(ecarts=ecarts)
    assert ed.rattacher_liens_confirmes(data_manager, artist, bilan) == 1

    col = _colonnes(data_manager, track.id)
    assert (col["deezer_id"], col["deezer_url"], col["isrc"], col["duration"]) == (
        900,
        "https://d/900",
        "FRXXX0000001",
        203,
    )
    obs = _observations(data_manager, track.id)
    assert obs[("duration", "deezer")] == "203" and obs[("isrc", "deezer")] == "FRXXX0000001"
    # La date d'une parution est celle de l'ÉDITION : jamais observée par un lien.
    assert ("release_date", "deezer") not in obs and col["release_date"] is None
    # L'objet suit.
    assert (track.deezer_id, track.isrc, track.duration) == (900, "FRXXX0000001", 203)


def test_le_lien_ne_remplace_aucune_identite(data_manager):
    artist = _artist(data_manager)
    track = _track(data_manager, artist, deezer_id=1, isrc="FRAAA0000001", duration=200)
    piste = _piste(2, track.title, duration=201, isrc="FRBBB0000002")
    ecarts, _ = ed.classer([_album(82, "Best-of", [piste], artist)], [track], [], artist.deezer_id)
    assert ecarts[0].matched_by == "title_duration"
    ed.rattacher_liens_confirmes(data_manager, artist, ed.BilanEcarts(ecarts=ecarts))
    col = _colonnes(data_manager, track.id)
    assert (col["deezer_id"], col["isrc"]) == (1, "FRAAA0000001")
    # Aucune observation ISRC divergente : elle remplacerait la colonne à l'arbitrage.
    assert ("isrc", "deezer") not in _observations(data_manager, track.id)
    assert col["duration"] == 201  # deezer est en tête de l'ordre : déclarée, arbitrée


def test_deux_parutions_meme_fiche_le_repere_renseigne_l_id(data_manager):
    artist = _artist(data_manager)
    track = _track(data_manager, artist, album="Album")
    best_of = _album(83, "Best-of", [_piste(77, track.title, duration=200)], artist)
    album = _album(84, "Album", [_piste(78, track.title, duration=200)], artist)
    ecarts, _ = ed.classer([best_of, album], [track], [], artist.deezer_id)
    assert [e.album.id for e in ecarts] == [83, 84]  # lus dans cet ordre…
    ed.rattacher_liens_confirmes(data_manager, artist, ed.BilanEcarts(ecarts=ecarts))
    # … mais c'est la piste de l'album REPÈRE qui renseigne `deezer_id`.
    assert _colonnes(data_manager, track.id)["deezer_id"] == 78
    assert {r["title"] for r in data_manager.get_track_releases(track.id)} == {"Album", "Best-of"}


def test_titres_liens_a_durees_divergentes_deviennent_des_candidats():
    artist = Artist(name="Isha", deezer_id=1)
    track = Track(title="Durag", artist=artist)
    a = _album(1, "A", [_piste(10, "Durag", duration=200)], artist)
    b = _album(2, "B", [_piste(11, "Durag", duration=240)], artist)
    ecarts, _ = ed.classer([a, b], [track], [], 1)
    assert [(e.nature, e.coche) for e in ecarts] == [("link_candidate", False)] * 2
    assert "durées Deezer divergentes" in ecarts[0].motifs[-1]
    # À 1 s près : deux éditions, les deux liens tiennent.
    b.pistes[0].duration = 201
    ecarts, _ = ed.classer([a, b], [track], [], 1)
    assert [e.nature for e in ecarts] == ["link", "link"]


def test_un_titre_porte_par_deux_fiches_est_un_doute():
    artist = Artist(name="Josman", deezer_id=1)
    base = [Track(title="BOSS", artist=artist), Track(title="Boss", artist=artist)]
    ecarts, _ = ed.classer([_album(1, "A", [_piste(10, "Boss")], artist)], base, [], 1)
    assert [(e.nature, e.matched_by, e.coche) for e in ecarts] == [
        ("link_candidate", "title_ambigu", False)
    ]


def test_un_candidat_confirme_renseigne_aussi_la_fiche(data_manager):
    artist = _artist(data_manager)
    track = _track(data_manager, artist, duration=200)
    piste = _piste(90, track.title, duration=240, isrc="FRCCC0000003")
    ecarts, _ = ed.classer([_album(85, "Live", [piste], artist)], [track], [], artist.deezer_id)
    assert ecarts[0].matched_by == "title_duration_conflict"
    comptes = ed.creer_lignes(data_manager, artist, ecarts)
    assert "id Deezer" in comptes[0] and "ISRC" in comptes[0]
    col = _colonnes(data_manager, track.id)
    assert (col["deezer_id"], col["isrc"], col["duration"]) == (90, "FRCCC0000003", 240)


# ── Lot 5 (2026-09-22) : un lien connu contredit par une durée d'ailleurs ────


class TestLienARevoir:
    def _cas(self, duree_fiche, source, duree_piste=240, observees=None):
        artist = Artist(name="Isha", deezer_id=1)
        track = Track(title="Durag", artist=artist)
        track.id, track.duration, track.duration_source = 7, duree_fiche, source
        # Lien déjà COMPLET (la fiche a reçu ce que la piste portait) : sans ça
        # il serait reproposé pour être complété, pas pour être revu.
        track.deezer_id = 10
        if observees is None:
            observees = {"deezer": duree_piste}
            if source and source != "deezer" and duree_fiche:
                observees[source] = duree_fiche
        track.durations_observees = observees
        album = _album(1, "A", [_piste(10, "Durag", duration=duree_piste)], artist)
        return ed.classer([album], [track], [], 1, liens_connus={(1, 7)})[0]

    def test_divergent_avec_source_independante_est_a_revoir(self):
        ecarts = self._cas(200, "youtube")
        assert [(e.nature, e.matched_by, e.coche) for e in ecarts] == [
            ("link_review", "known_link", False)
        ]
        assert "Deezer 240 s / fiche 200 s (youtube)" in ecarts[0].motifs[0]

    def test_concordant_reste_muet(self):
        assert self._cas(236, "songbpm") == []  # 4 s : écart d'encodage

    def test_sans_source_independante_reste_muet(self):
        assert self._cas(200, "deezer") == []
        assert self._cas(200, None) == []
        assert self._cas(None, "songbpm") == []

    def test_une_source_fragile_seule_ne_leve_rien(self):
        """Décision utilisateur 2026-10-21 (Kanye « FOREVER », Discogs 87 s
        contre Deezer 136 s) : legacy, SongBPM, Discogs peuvent contredire,
        jamais prouver — seuls contre Deezer, le lien tient."""
        assert self._cas(200, "legacy") == []
        assert self._cas(200, "songbpm") == []

    def test_une_duree_independante_perdante_a_l_arbitrage_contredit_quand_meme(self):
        # deezer a gagné la colonne (240) ; youtube (200) survit en observation.
        ecarts = self._cas(240, "deezer", observees={"deezer": 240, "youtube": 200})
        assert [e.nature for e in ecarts] == ["link_review"]
        assert "(youtube)" in ecarts[0].motifs[0]
        assert self._cas(240, "deezer", observees={"deezer": 240, "youtube": 238}) == []


def test_delier_retire_le_lien_et_purge_deezer_si_l_id_vient_de_la_piste(data_manager):
    artist = _artist(data_manager)
    track = _track(data_manager, artist, album="Album")
    data_manager.record_duration_observation(track.id, 200, "youtube")
    best_of = _album(83, "Best-of", [_piste(77, track.title, duration=240)], artist)
    # 1ᵉʳ run : la fiche n'a pas encore de durée arbitrée en mémoire → lien au titre.
    track.duration = None
    ecarts, _ = ed.classer([best_of], [track], [], artist.deezer_id)
    ed.rattacher_liens_confirmes(data_manager, artist, ed.BilanEcarts(ecarts=ecarts))
    assert _colonnes(data_manager, track.id)["duration"] == 240  # deezer en tête
    # 2ᵉ run, fiche relue : deezer a gagné la colonne, mais la durée youtube
    # (200 s) survit dans `durations_observees` et contredit le lien.
    relue = next(t for t in data_manager.get_artist_tracks(artist.id) if t.id == track.id)
    assert (relue.duration, relue.duration_source) == (240, "deezer")
    assert relue.durations_observees == {"deezer": 240, "youtube": 200}
    ecarts, _ = ed.classer(
        [best_of],
        [relue],
        [],
        artist.deezer_id,
        liens_connus=data_manager.get_deezer_release_links(artist.id),
    )
    assert [e.nature for e in ecarts] == ["link_review"]

    comptes = ed.creer_lignes(data_manager, artist, ecarts)
    assert "délié de « Best-of »" in comptes[0] and "id Deezer 77 retiré" in comptes[0]
    assert data_manager.get_track_releases(track.id) == []
    col = _colonnes(data_manager, track.id)
    assert col["deezer_id"] is None and col["duration"] == 200
    assert ("duration", "deezer") not in _observations(data_manager, track.id)


def test_delier_retire_la_duree_du_lien_quand_la_fiche_garde_son_id(data_manager):
    """La fiche porte déjà l'id Deezer 10 ; un lien au titre seul vers la piste
    77 d'un best-of écrit sa durée (240) en observation `deezer`, qui gagne la
    colonne. Délier ce lien doit emporter cette durée — sinon la valeur que la
    revue contestait reste en place, l'id de la fiche n'étant pas celui de la
    piste (2026-09-24)."""
    artist = _artist(data_manager)
    track = _track(data_manager, artist, album="Album")
    data_manager.fill_track_identities(track.id, deezer_id=10)
    data_manager.record_duration_observation(track.id, 200, "youtube")
    best_of = _album(83, "Best-of", [_piste(77, track.title, duration=240)], artist)
    track.duration, track.deezer_id = None, 10
    ecarts, _ = ed.classer([best_of], [track], [], artist.deezer_id)
    ed.rattacher_liens_confirmes(data_manager, artist, ed.BilanEcarts(ecarts=ecarts))
    assert _colonnes(data_manager, track.id)["duration"] == 240

    relue = next(t for t in data_manager.get_artist_tracks(artist.id) if t.id == track.id)
    ecarts, _ = ed.classer(
        [best_of],
        [relue],
        [],
        artist.deezer_id,
        liens_connus=data_manager.get_deezer_release_links(artist.id),
    )
    assert [e.nature for e in ecarts] == ["link_review"]

    comptes = ed.creer_lignes(data_manager, artist, ecarts)
    assert "durée Deezer 240 s retirée" in comptes[0]
    col = _colonnes(data_manager, track.id)
    assert (col["deezer_id"], col["duration"]) == (10, 200)
    assert ("duration", "deezer") not in _observations(data_manager, track.id)


def test_forget_discography_observation_ne_touche_qu_a_la_valeur_montree(data_manager):
    artist = _artist(data_manager)
    track = _track(data_manager, artist)
    data_manager.record_duration_observation(track.id, 240, "deezer")
    assert not data_manager.forget_discography_observation(track.id, "duration", "deezer", 250)
    assert _colonnes(data_manager, track.id)["duration"] == 240
    assert data_manager.forget_discography_observation(track.id, "duration", "deezer", 240)
    assert _colonnes(data_manager, track.id)["duration"] is None  # plus aucune source


def test_delier_laisse_l_album_repere_mais_retire_la_page(data_manager):
    """Le disque reste (geste humain, vue Albums) ; la page contestée part avec ce
    qu'elle a écrit et se refuse. Avant : rien ne partait, et le cas se fermait
    (L1 de la revue du 2026-12-25, 43 des 58 liens à revoir)."""
    from src.utils.corrections_fiches import deezer_refuses

    artist = _artist(data_manager)
    track = _track(data_manager, artist, album="Album")
    album = _album(84, "Album", [_piste(78, track.title, duration=240)], artist)
    ecarts, _ = ed.classer([album], [track], [], artist.deezer_id)
    ed.rattacher_liens_confirmes(data_manager, artist, ed.BilanEcarts(ecarts=ecarts))
    relue = next(t for t in data_manager.get_artist_tracks(artist.id) if t.id == track.id)
    relue.duration, relue.duration_source = 200, "youtube"
    ecarts, _ = ed.classer(
        [album],
        [relue],
        [],
        artist.deezer_id,
        liens_connus=data_manager.get_deezer_release_links(artist.id),
    )
    comptes = ed.creer_lignes(data_manager, artist, ecarts)
    assert "album repère" in comptes[0] and "id Deezer 78 retiré" in comptes[0]
    assert [r["title"] for r in data_manager.get_track_releases(track.id)] == ["Album"]
    assert _colonnes(data_manager, track.id)["deezer_id"] is None
    assert ("duration", "deezer") not in _observations(data_manager, track.id)
    assert 78 in {int(i) for i in deezer_refuses(relue)}


def test_un_lien_connu_qui_n_a_rien_donne_est_repropose(data_manager):
    """Les 314 liens écrits AVANT que le lien renseigne la fiche (2026-09-22) :
    `liens_connus` les aurait sautés pour toujours. Reproposé tant qu'il reste
    quelque chose à donner, muet ensuite."""
    artist = _artist(data_manager)
    track = _track(data_manager, artist, album="Album")
    album = _album(
        86, "Album", [_piste(91, track.title, duration=203, isrc="FRDDD0000004")], artist
    )
    # Lien écrit « à l'ancienne » : la parution seule, la fiche intacte.
    from src.models import ReleaseObservation

    data_manager.record_release_observations(
        track.id,
        [
            ReleaseObservation(
                title="Album",
                source="deezer",
                external_release_id=86,
                external_track_id=91,
                confidence="title",
            )
        ],
    )
    liens = data_manager.get_deezer_release_links(artist.id)
    ecarts, _ = ed.classer([album], [track], [], artist.deezer_id, liens_connus=liens)
    assert [(e.nature, e.coche) for e in ecarts] == [("link", True)]
    assert "fiche à compléter (id Deezer, ISRC, durée)" in ecarts[0].motifs[0]

    ed.rattacher_liens_confirmes(data_manager, artist, ed.BilanEcarts(ecarts=ecarts))
    relue = next(t for t in data_manager.get_artist_tracks(artist.id) if t.id == track.id)
    assert (relue.deezer_id, relue.isrc, relue.duration) == (91, "FRDDD0000004", 203)
    # Plus rien à donner : le run suivant est muet.
    assert ed.classer([album], [relue], [], artist.deezer_id, liens_connus=liens)[0] == []


def test_une_autre_page_deezer_devient_une_edition(data_manager):
    """A2H « Pourquoi » (2026-10-14) : la fiche porte la piste de l'album
    (226 s) ; la page du single (même ISRC, 232 s) est gardée en ÉDITION avec
    sa durée — elle ne remplace plus celle de la piste liée."""
    artist = _artist(data_manager)
    track = _track(data_manager, artist, deezer_id=1, isrc="FRAAA0000001")
    data_manager.record_duration_observation(track.id, 226, "deezer")
    relue = next(t for t in data_manager.get_artist_tracks(artist.id) if t.id == track.id)
    piste = _piste(2, track.title, duration=232, isrc="FRAAA0000001")
    ecarts, _ = ed.classer([_album(85, "Single", [piste], artist)], [relue], [], artist.deezer_id)
    ed.rattacher_liens_confirmes(data_manager, artist, ed.BilanEcarts(ecarts=ecarts))
    col = _colonnes(data_manager, track.id)
    assert (col["deezer_id"], col["duration"]) == (1, 226)
    (edition,) = data_manager.get_track_editions(track.id)
    assert (edition["label"], edition["deezer_id"], edition["duration"]) == ("Single", 2, 232)


def _classer_en_base(dm, artist, album):
    ecarts, _ = ed.classer(
        [album],
        dm.get_artist_tracks(artist.id),
        [],
        artist.deezer_id,
        liens_connus=dm.get_deezer_release_links(artist.id),
        editions_connues=dm.get_artist_edition_deezer_ids(artist.id),
        pages_rattachees=dm.pages_deezer_rattachees(artist.id),
    )
    return ecarts


def _rattacher_page(dm, artist, track, album, preuve):
    relue = next(t for t in dm.get_artist_tracks(artist.id) if t.id == track.id)
    (piste,) = album.pistes
    ecart = ed.Ecart("link", album, piste, existing_track=relue, matched_by=preuve)
    assert "rattaché" in ed.creer_une_ligne(dm, artist, ecart)


def test_une_page_rattachee_ne_ressort_pas_quand_son_edition_s_est_perdue(data_manager):
    """Eminem « Steve Berman » (2026-12-23) : trois pages Deezer du même titre
    de disque, une seule édition par libellé. La troisième, retenue par sa
    parution seulement, ressortait absente et se rattachait à chaque run."""
    artist = _artist(data_manager)
    fiche = _track(data_manager, artist, title="Steve Berman (Skit) [2000]", deezer_id=1)
    data_manager.record_duration_observation(fiche.id, 54, "deezer")
    disques = [
        _album(alb, "The Marshall Mathers LP", [_piste(pid, "Steve Berman", duration=54)], artist)
        for alb, pid in ((10, 2), (11, 3))
    ]
    assert [e.nature for e in _classer_en_base(data_manager, artist, disques[1])] == [
        "album_absent"
    ]
    for disque in disques:
        _rattacher_page(data_manager, artist, fiche, disque, "meme_disque")

    assert data_manager.get_artist_edition_deezer_ids(artist.id) == {2}
    assert data_manager.pages_deezer_rattachees(artist.id) == {2, 3}
    assert _classer_en_base(data_manager, artist, disques[1]) == []

    # Déliée, la page ressort : rien n'est tu pour toujours.
    release = data_manager.get_release_id_for_deezer_album(artist.id, 11)
    assert data_manager.unlink_track_from_release(release, fiche.id) == "removed"
    assert len(_classer_en_base(data_manager, artist, disques[1])) == 1


def test_une_page_rattachee_chez_un_membre_ne_ressort_pas_chez_la_formation(data_manager):
    """IAM, *Monde N.YC* : la page va par l'ISRC à la fiche solo d'Akhenaton,
    qu'aucune lecture de la formation ne voyait (7 fois de suite). Une page
    reliée chez le membre par une AUTRE preuve n'y suffit pas."""
    from src.models import ArtistRelation

    iam = _artist(data_manager, name="IAM", deezer_id=48)
    akh = _artist(data_manager, name="Akhenaton", deezer_id=49)
    data_manager.record_artist_relations(
        iam.id, [ArtistRelation(related_name="Akhenaton", kind="has_member")]
    )
    solo = _track(data_manager, akh, title="Un brin de haine", isrc="FRY689701170")
    par_isrc = _album(20, "Monde N.YC", [_piste(5, solo.title, isrc="FRY689701170")], iam)
    par_titre = _album(21, "Monde Asie", [_piste(6, solo.title)], iam)
    _rattacher_page(data_manager, akh, solo, par_isrc, "isrc")
    _rattacher_page(data_manager, akh, solo, par_titre, "title")

    assert data_manager.pages_deezer_rattachees(iam.id) == {5}
    assert _classer_en_base(data_manager, iam, par_isrc) == []
    assert len(_classer_en_base(data_manager, iam, par_titre)) == 1


def test_une_page_deezer_d_une_autre_fiche_n_est_jamais_rattachee(data_manager):
    """R3 (2026-10-27) : « La Gamberge - Live 2006 » (#8199) a reçu en édition
    3437202 (ID principal de l'EP, #12092) et 3113153 (son édition Collector),
    par un signalement rejoué. Ni l'un ni l'autre ne se rattache plus."""
    artist = _artist(data_manager)
    album = _track(data_manager, artist, title="La Gamberge", deezer_id=3359811)
    data_manager.record_duration_observation(album.id, 166, "deezer")
    ep = _track(data_manager, artist, title="La Gamberge (Version EP)", deezer_id=3437202)
    data_manager.record_track_edition(ep.id, "Collector", source="deezer", deezer_id=3113153)
    relue = next(t for t in data_manager.get_artist_tracks(artist.id) if t.id == album.id)
    ecarts = [
        ed.Ecart(
            "link",
            _album(alb, titre, [_piste(pid, "La Gamberge", duration=170)], artist),
            _piste(pid, "La Gamberge", duration=170),
            existing_track=relue,
            matched_by="title",
        )
        for alb, titre, pid in ((1, "Au Tour De Ma Bulle Live", 3437202), (2, "Collector", 3113153))
    ]
    comptes = ed.creer_lignes(data_manager, artist, ecarts)
    assert comptes == ["« La Gamberge » : rattachement impossible"] * 2
    assert data_manager.get_track_editions(album.id) == []
    assert data_manager.get_track_releases(album.id) == []
    assert _colonnes(data_manager, album.id)["deezer_id"] == 3359811
    # Sa vraie fiche se relie toujours, même si une autre la porte à tort.
    data_manager.record_track_edition(album.id, "Collector", source="deezer", deezer_id=3113153)
    relue_ep = next(t for t in data_manager.get_artist_tracks(artist.id) if t.id == ep.id)
    ecarts[1].existing_track = relue_ep
    (compte,) = ed.creer_lignes(data_manager, artist, [ecarts[1]])
    assert "rattaché à « Collector »" in compte


def test_deux_id_deezer_d_un_meme_upc_sont_une_seule_parution(data_manager):
    """e54 : « A V L D » / « AVLD », la même édition sous deux ID Deezer
    (mesuré le 2026-10-14) — le code-barres désigne l'ÉDITION, la seconde
    observation rejoint la première et y ajoute son identifiant."""
    artist = _artist(data_manager, name="Josman")
    a = _track(data_manager, artist, title="Matrix")
    b = _track(data_manager, artist, title="Dans le vide")
    data_manager.record_release_observations(
        a.id,
        [
            ReleaseObservation(
                title="A V L D", source="deezer", external_release_id=102768632, upc="859733291991"
            )
        ],
    )
    data_manager.record_release_observations(
        b.id,
        [
            ReleaseObservation(
                title="AVLD", source="deezer", external_release_id=230952762, upc="859733291991"
            )
        ],
    )
    (ra,) = data_manager.get_track_releases(a.id)
    (rb,) = data_manager.get_track_releases(b.id)
    assert ra["id"] == rb["id"]
    with data_manager.engine.connect() as conn:
        ids = conn.exec_driver_sql(
            "SELECT external_id FROM release_identifiers WHERE release_id = ? ORDER BY external_id",
            (ra["id"],),
        ).fetchall()
        upc = conn.exec_driver_sql("SELECT upc FROM releases WHERE id = ?", (ra["id"],)).scalar()
    assert ids == [("102768632",), ("230952762",)]
    assert upc == "859733291991"


def test_sans_upc_deux_id_restent_deux_parutions(data_manager):
    """Deux éditions Deezer d'un même titre (standard, deluxe) sans code-barres
    commun restent deux parutions — l'UPC rapproche, le titre jamais seul."""
    artist = _artist(data_manager, name="Josman")
    a = _track(data_manager, artist, title="Matrix")
    b = _track(data_manager, artist, title="Dans le vide")
    for t, ext, upc in ((a, 1, "111"), (b, 2, "222")):
        data_manager.record_release_observations(
            t.id,
            [ReleaseObservation(title="J.O.$", source="deezer", external_release_id=ext, upc=upc)],
        )
    assert (
        data_manager.get_track_releases(a.id)[0]["id"]
        != data_manager.get_track_releases(b.id)[0]["id"]
    )


def test_l_album_deezer_porte_son_upc():
    album = ed.AlbumDeezer.depuis({"id": 1, "title": "AVLD", "upc": "859733291991"}, [])
    assert album.upc == "859733291991"
    assert ed.AlbumDeezer.depuis({"id": 1, "title": "AVLD"}, []).upc is None


def _liens(dm, release_id):
    with dm.engine.connect() as conn:
        return conn.exec_driver_sql(
            "SELECT track_id, disc_number, track_number, position_source, position_brute "
            "FROM release_tracks WHERE release_id = ? ORDER BY track_id",
            (release_id,),
        ).fetchall()


def _nb_parutions(dm, artist_id):
    with dm.engine.connect() as conn:
        return conn.exec_driver_sql(
            "SELECT COUNT(*) FROM releases WHERE artist_id = ?", (artist_id,)
        ).scalar()


def _discogs(**kw):
    base = dict(
        title="Civilisation",
        source="discogs",
        external_release_id=24973729,
        upc="3596974281424",
        rattacher_seulement=True,
    )
    base.update(kw)
    return ReleaseObservation(**base)


def test_un_pressage_discogs_rejoint_la_parution_de_son_code_barres(data_manager):
    """2026-10-14 : le CD Discogs de *Civilisation Édition Ultime* porte l'UPC
    de l'album Deezer ; sa place convertie (« 2-1 » → disque 2, piste 1) et
    son libellé brut rejoignent CETTE parution, avec l'ID Discogs."""
    artist = _artist(data_manager, name="OrelSan")
    track = _track(data_manager, artist, title="Intro Civilisation perdue")
    data_manager.record_release_observations(
        track.id,
        [
            ReleaseObservation(
                title="Civilisation Édition Ultime",
                source="deezer",
                external_release_id=366967207,
                upc="3596974281424",
            )
        ],
    )
    (parution,) = data_manager.get_track_releases(track.id)
    data_manager.record_release_observations(
        track.id, [_discogs(disc_number=2, track_number=1, position_brute="2-1")]
    )
    assert _nb_parutions(data_manager, artist.id) == 1
    assert _liens(data_manager, parution["id"]) == [(track.id, 2, 1, "discogs", "2-1")]
    with data_manager.engine.connect() as conn:
        sources = conn.exec_driver_sql(
            "SELECT source, external_id FROM release_identifiers WHERE release_id = ? "
            "ORDER BY source",
            (parution["id"],),
        ).fetchall()
    assert sources == [("deezer", "366967207"), ("discogs", "24973729")]


def test_un_pressage_discogs_sans_code_barres_commun_n_ouvre_rien(data_manager):
    """Chaque pressage Discogs est un objet : sans parution au même code-barres,
    l'observation est ignorée — ni création, ni rapprochement par le titre."""
    artist = _artist(data_manager, name="OrelSan")
    track = _track(data_manager, artist, title="Shonen", album="Civilisation")
    avant = _nb_parutions(data_manager, artist.id)
    data_manager.record_release_observations(
        track.id, [_discogs(upc="1111111111116", disc_number=1, track_number=1)]
    )
    assert _nb_parutions(data_manager, artist.id) == avant
    assert all(r["source"] != "discogs" for r in data_manager.get_track_releases(track.id))


def test_le_code_barres_se_compare_sans_le_zero_de_tete(data_manager):
    """Deezer écrit l'UPC-A (« 859733291991 »), Discogs et MusicBrainz l'EAN-13
    (« 0859733291991 ») : le même code."""
    artist = _artist(data_manager, name="SDM")
    track = _track(data_manager, artist, title="AVLD")
    data_manager.record_release_observations(
        track.id,
        [
            ReleaseObservation(
                title="AVLD", source="deezer", external_release_id=230952762, upc="859733291991"
            )
        ],
    )
    data_manager.record_release_observations(
        track.id,
        [_discogs(title="AVLD", external_release_id=1, upc="0859733291991", track_number=1)],
    )
    assert _nb_parutions(data_manager, artist.id) == 1


def test_une_place_deezer_garde_la_main_et_son_libelle(data_manager):
    """Discogs (rang 2) ne remplace pas la place Deezer (rang 3) — ni son
    libellé : le « A1 » d'un vinyle n'est pas posé à côté d'un numéro Deezer."""
    artist = _artist(data_manager, name="OrelSan")
    track = _track(data_manager, artist, title="Shonen")
    data_manager.record_release_observations(
        track.id,
        [
            ReleaseObservation(
                title="Civilisation",
                source="deezer",
                external_release_id=1,
                upc="3596974281424",
                disc_number=1,
                track_number=1,
            )
        ],
    )
    (parution,) = data_manager.get_track_releases(track.id)
    data_manager.record_release_observations(
        track.id, [_discogs(track_number=3, position_brute="A3")]
    )
    assert _liens(data_manager, parution["id"]) == [(track.id, 1, 1, "deezer", None)]


def test_fusion_des_parutions_d_avant_e54_au_meme_upc(data_manager):
    """« A V L D » / « AVLD » ouvertes AVANT e54 : la réparation ponctuelle les
    réunit — la plus ancienne garde les deux ID, les liens et la place la plus
    sûre ; à blanc, rien ne bouge."""
    artist = _artist(data_manager, name="SDM")
    a = _track(data_manager, artist, title="A V L D")
    b = _track(data_manager, artist, title="AVLD")
    r1 = poser_parution(data_manager, a.id, "A V L D", source="genius", track_number=1)
    # Avant e54, rien ne rapprochait les deux livraisons : l'UPC et l'ID Deezer
    # de la première sont posés à la main, la seconde s'ouvre sous son propre ID
    # (la première, déjà identifiée par Deezer, n'est pas « héritée »).
    with data_manager.engine.begin() as conn:
        conn.exec_driver_sql("UPDATE releases SET upc = '859733291991' WHERE id = ?", (r1,))
        conn.exec_driver_sql(
            "INSERT INTO release_identifiers (release_id, artist_id, source, external_id) "
            "VALUES (?, ?, 'deezer', '102768632')",
            (r1, artist.id),
        )
    r2 = poser_parution(
        data_manager,
        a.id,
        "AVLD",
        source="deezer",
        ident=230952762,
        disc_number=1,
        track_number=1,
    )
    assert r2 != r1
    poser_parution(data_manager, b.id, "AVLD", source="deezer", ident=230952762)
    with data_manager.engine.begin() as conn:
        conn.exec_driver_sql("UPDATE releases SET upc = '0859733291991' WHERE id = ?", (r2,))

    (plan,) = data_manager.fusionner_parutions_meme_upc()
    assert (plan["garde"], plan["absorbees"]) == (r1, [(r2, "AVLD")])
    assert _nb_parutions(data_manager, artist.id) == 2

    data_manager.fusionner_parutions_meme_upc(appliquer=True)
    assert _nb_parutions(data_manager, artist.id) == 1
    assert _liens(data_manager, r1) == [
        (a.id, 1, 1, "deezer", None),
        (b.id, None, None, None, None),
    ]
    with data_manager.engine.connect() as conn:
        ids = conn.exec_driver_sql(
            "SELECT external_id FROM release_identifiers WHERE release_id = ? "
            "AND source = 'deezer' ORDER BY 1",
            (r1,),
        ).fetchall()
    assert ids == [("102768632",), ("230952762",)]
    assert data_manager.fusionner_parutions_meme_upc() == []


def _deux_parutions_au_meme_upc(dm, nom, deezer_id, idents):
    artist = _artist(dm, name=nom, deezer_id=deezer_id)
    track = _track(dm, artist, title=f"Titre de {nom}")
    parutions = [
        poser_parution(dm, track.id, "Nique le Casino 2", source="deezer", ident=ident)
        for ident in idents
    ]
    with dm.engine.begin() as conn:
        for r in parutions:
            conn.exec_driver_sql("UPDATE releases SET upc = '3617052941532' WHERE id = ?", (r,))
    return artist, parutions


def test_la_fin_de_discographie_reunit_les_parutions_au_meme_upc(data_manager):
    """Sadek « Nique le Casino 2 » (2026-10-22) : un doublon au même code-barres né
    d'un run attendait `scripts/fusionner_parutions_upc.py`. La fin d'étape
    discographie le réunit, pour l'artiste du run seulement."""
    from src.services.discographie import regrouper_projets

    sadek, (r1, r2) = _deux_parutions_au_meme_upc(data_manager, "Sadek", 11, (501, 502))
    autre, _ = _deux_parutions_au_meme_upc(data_manager, "Autre", 12, (601, 602))

    regrouper_projets(data_manager, sadek)

    assert _nb_parutions(data_manager, sadek.id) == 1
    assert _nb_parutions(data_manager, autre.id) == 2
    with data_manager.engine.connect() as conn:
        ids = conn.exec_driver_sql(
            "SELECT external_id FROM release_identifiers WHERE release_id = ? "
            "AND source = 'deezer' ORDER BY 1",
            (r1,),
        ).fetchall()
    assert ids == [("501",), ("502",)]


class TestSingleFonduAvecLAlbum:
    """2026-11-13 : le single Deezer « Vinyl Days » (1 piste) avait adopté la
    parution de l'album Genius du même titre (28 pistes) — 9 parutions."""

    def _album_genius(self, dm, artist, n=6):
        pistes = [_track(dm, artist, title=f"Piste {i}", album="Vinyl Days") for i in range(n)]
        titre = _track(dm, artist, title="Vinyl Days", album="Vinyl Days")
        for t in [*pistes, titre]:
            dm.record_release_observations(
                t.id,
                [
                    ReleaseObservation(
                        title="Vinyl Days", source="genius", external_release_id=864280
                    )
                ],
            )
        (album,) = {r["id"] for r in dm.get_track_releases(titre.id)}
        return album, titre

    def test_un_single_n_adopte_pas_l_album_genius_du_meme_titre(self, data_manager):
        artist = _artist(data_manager, name="Logic", deezer_id=1)
        album, titre = self._album_genius(data_manager, artist)
        data_manager.record_release_observations(
            titre.id,
            [
                ReleaseObservation(
                    title="Vinyl Days",
                    source="deezer",
                    external_release_id=318339417,
                    record_type="single",
                    nb_pistes=1,
                    upc="602445958139",
                    track_number=1,
                )
            ],
        )
        parutions = {r["id"]: r for r in data_manager.get_track_releases(titre.id)}
        assert set(parutions) == {album, max(parutions)} and len(parutions) == 2
        assert parutions[album]["deezer_album_id"] is None
        with data_manager.engine.connect() as conn:
            upc = conn.execute(
                text("SELECT upc FROM releases WHERE id = :i"), {"i": album}
            ).scalar()
        assert upc is None
        assert parutions[album]["record_type"] is None
        single = parutions[max(parutions)]
        assert (single["deezer_album_id"], single["record_type"]) == (318339417, "single")

    def test_l_album_deezer_adopte_toujours_la_parution_genius(self, data_manager):
        artist = _artist(data_manager, name="Logic", deezer_id=1)
        album, titre = self._album_genius(data_manager, artist)
        data_manager.record_release_observations(
            titre.id,
            [
                ReleaseObservation(
                    title="Vinyl Days",
                    source="deezer",
                    external_release_id=326303077,
                    record_type="album",
                    nb_pistes=30,
                )
            ],
        )
        assert [r["id"] for r in data_manager.get_track_releases(titre.id)] == [album]

    def test_un_single_adopte_la_parution_heritee_d_une_piste(self, data_manager):
        artist = _artist(data_manager)
        track = _track(data_manager, artist, album="Ma chanson")
        heritee = poser_parution(
            data_manager, track.id, "Ma chanson", source="legacy", confidence="legacy"
        )
        data_manager.record_release_observations(
            track.id,
            [
                ReleaseObservation(
                    title="Ma chanson",
                    source="deezer",
                    external_release_id=7,
                    record_type="single",
                    nb_pistes=1,
                )
            ],
        )
        assert [r["id"] for r in data_manager.get_track_releases(track.id)] == [heritee]


class TestJugeDeLaForme:
    def test_single_contre_album(self):
        from src.utils.forme_parution import parution_compatible, single_fondu

        assert not parution_compatible(None, 28, "single", 1)
        assert not parution_compatible("album", 1, "single", 1)
        assert not parution_compatible("single", 1, "album", 12)
        assert parution_compatible(None, 3, "single", None)
        assert parution_compatible(None, 1, "single", 1)
        assert parution_compatible(None, 28, "album", 20)  # deluxe Genius : admis
        assert parution_compatible(None, 28, None, None)
        assert single_fondu("single", 4) and not single_fondu("single", 3)
        assert not single_fondu("album", 28)
