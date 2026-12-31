"""Ce qu'une fusion ne doit plus perdre (2026-11-26).

Mesuré sur les 44 ressorties 🪞 à fusionner (page Genius gardée, fiche Deezer
absorbée) : une certification RIAA (« Bitch Please II » d'Eminem, la page
« Bitch Please 2 » n'en avait aucune), le contenu explicite (19) et le genre
(5) de la fiche Deezer. Et, sans garde-fou, une fusion qui gardait une fiche
SANS page en absorbant la page Genius perdait la page entière (ID, adresse,
paroles, relations) — sauf l'édition, qui la note avant de fusionner.
"""

import json

from sqlalchemy import text

from src.models import Artist, Credit, CreditRole, Track
from tests.aide_fiches import fiche_en_base as _fiche


def _colonnes(dm, tid, *cols):
    with dm.engine.connect() as conn:
        return (
            conn.execute(text(f"SELECT {', '.join(cols)} FROM tracks WHERE id = :t"), {"t": tid})
            .mappings()
            .one()
        )


def _poser(dm, tid, **valeurs):
    with dm.engine.begin() as conn:
        for col, v in valeurs.items():
            conn.execute(text(f"UPDATE tracks SET {col} = :v WHERE id = :t"), {"v": v, "t": tid})


OR_RIAA = {"certification": "Gold", "title": "BITCH PLEASE II", "body": "RIAA", "country": "US"}
PLATINE_SNEP = {"certification": "Platine", "title": "BITCH PLEASE II", "body": "SNEP"}


def test_les_certifs_des_deux_fiches_se_reunissent(data_manager):
    dm = data_manager
    a = Artist(name="Eminem")
    a.id = dm.save_artist(a)
    page = _fiche(dm, a, "Bitch Please 2", genius_id=1)
    deezer = _fiche(dm, a, "Bitch Please II", deezer_id=2)
    _poser(dm, page.id, certifications=json.dumps([PLATINE_SNEP]))
    _poser(dm, deezer.id, certifications=json.dumps([OR_RIAA, PLATINE_SNEP]))

    assert dm.merge_tracks(page.id, deezer.id)

    certifs = json.loads(_colonnes(dm, page.id, "certifications")["certifications"])
    assert sorted(c["body"] for c in certifs) == ["RIAA", "SNEP"]  # sans doublon


def test_explicite_et_genre_remplissent_la_fiche_gardee(data_manager):
    dm = data_manager
    a = Artist(name="Aketo")
    a.id = dm.save_artist(a)
    page = _fiche(dm, a, "Cracheur 2 venin", genius_id=1)
    deezer = _fiche(dm, a, "Cracheurs 2 Venin", deezer_id=2)
    _poser(dm, deezer.id, explicit_lyrics=1, genre="Rap/Hip Hop")

    assert dm.merge_tracks(page.id, deezer.id)

    gardee = _colonnes(dm, page.id, "explicit_lyrics", "genre")
    assert (gardee["explicit_lyrics"], gardee["genre"]) == (1, "Rap/Hip Hop")


def test_le_genre_de_la_fiche_gardee_ne_change_pas(data_manager):
    dm = data_manager
    a = Artist(name="Aketo")
    a.id = dm.save_artist(a)
    page = _fiche(dm, a, "Cracheur 2 venin", genius_id=1)
    deezer = _fiche(dm, a, "Cracheurs 2 Venin", deezer_id=2)
    _poser(dm, page.id, genre="Hip Hop", explicit_lyrics=0)
    _poser(dm, deezer.id, genre="Rap/Hip Hop", explicit_lyrics=1)

    assert dm.merge_tracks(page.id, deezer.id)

    gardee = _colonnes(dm, page.id, "explicit_lyrics", "genre")
    assert (gardee["explicit_lyrics"], gardee["genre"]) == (0, "Hip Hop")


def test_une_fiche_sans_page_n_absorbe_pas_une_page_genius(data_manager):
    dm = data_manager
    a = Artist(name="Swift Guad")
    a.id = dm.save_artist(a)
    deezer = _fiche(dm, a, "Espoirs et peines", deezer_id=2)
    page = _fiche(dm, a, "Espoir et peine", genius_id=7520925)

    assert not dm.merge_tracks(deezer.id, page.id)

    assert _colonnes(dm, page.id, "genius_id")["genius_id"] == 7520925  # rien n'a bougé


def test_l_edition_notee_peut_absorber_sa_page(data_manager):
    """`editions.absorber` note la page de l'édition avant de fusionner."""
    dm = data_manager
    a = Artist(name="Kid Cudi")
    a.id = dm.save_artist(a)
    socle = _fiche(dm, a, "Make Her Say", deezer_id=2)
    edition = _fiche(dm, a, "Make Her Say (Clean)", genius_id=99)
    dm.record_track_edition(socle.id, "Clean", title=edition.title, genius_id=99)

    assert dm.merge_tracks(socle.id, edition.id)


def _lignes(dm):
    with dm.engine.connect() as conn:
        return [
            conn.execute(text(f"SELECT COUNT(*) FROM {t}")).scalar()
            for t in ("tracks", "credits", "observations")
        ]


def test_une_fusion_sans_ses_deux_fiches_est_refusee(data_manager):
    """Revue du 2026-12-22 (A6) : avec elle-même, la fiche disparaissait ; dans
    une fiche absente, l'absorbée était supprimée et ses lignes orphelines."""
    dm = data_manager
    a = Artist(name="Aketo")
    a.id = dm.save_artist(a)
    t = Track(title="Mon titre", artist=a, genius_id=1, duration=180)
    t.add_credit(Credit(name="Beat", role=CreditRole.PRODUCER, source="genius"))
    t.id = dm.save_track(t)
    avant = _lignes(dm)
    assert avant[:2] == [1, 1]

    assert dm.merge_tracks(t.id, t.id) is False
    assert dm.merge_tracks(99999999, t.id) is False
    assert dm.merge_tracks(t.id, 99999999) is False
    assert _lignes(dm) == avant


# ── A7 de la revue du 2026-12-22 : deux pages Genius ────────────────────────

#: Colonnes que la gardée ne reçoit PAS de l'absorbée quand elle ne les a pas, et
#: pourquoi. Liste FERMÉE : une colonne nouvelle de `tracks` se range ici ou dans
#: la fusion.
COLONNES_NON_REPRISES = {
    "genius_url": "l'adresse de SA page",
    "genius_detail_checked_at": "la lecture de SA page",
    "last_scraped": "la lecture de SA page",
    # Ce que l'artiste est sur le morceau : vide veut dire « principal ».
    "secondary_role": "vide = principal",
    "primary_artist_name": "vide = principal",
    # Verdicts dérivés des observations, des vidéos et des certifs, unies à part.
    "duration": "observations",
    "release_date": "observations",
    "lyrics_synced": "observations",
    "lyrics_synced_source": "observations",
    "lyrics_synced_confidence": "observations",
    "spotify_streams": "observations",
    "spotify_daily_streams": "observations",
    "spotify_streams_updated": "observations",
    "ytm_streams": "vidéos",
    "ytm_streams_updated": "vidéos",
}

_VALEURS = {
    # cover_of : une relation qui RESTE dans la colonne. Depuis le flip 2b les
    # samples sont matérialisés depuis track_samples et n'y survivent pas
    # verbatim ; leur conservation en fusion vit dans track_samples
    # (test_la_fusion_reprend_les_samples_de_l_absorbee).
    "relationships": json.dumps([{"type": "cover_of", "title": "Autre"}]),
    "certifications": json.dumps([OR_RIAA]),
    "album_certifications": json.dumps([OR_RIAA]),
}


def test_aucune_colonne_de_contenu_ne_se_perd(data_manager):
    """La gardée vide, l'absorbée pleine : ce qui reste vide est dans la liste."""
    dm = data_manager
    a = Artist(name="Eminem")
    a.id = dm.save_artist(a)
    gardee = _fiche(dm, a, "Titre", genius_id=1)
    absorbee = _fiche(dm, a, "Titre bis", genius_id=2)
    with dm.engine.connect() as conn:
        infos = conn.execute(text("PRAGMA table_info(tracks)")).fetchall()
    jamais = {"id", "title", "artist_id", "genius_id", "created_at", "updated_at"}
    colonnes = [i[1] for i in infos if i[1] not in jamais | {"is_featuring", "instrumental"}]
    valeurs = {
        c: _VALEURS.get(c, 7 if "INT" in str(t).upper() else "2020-01-02 00:00:00")
        for _, c, t, *_ in infos
        if c in colonnes
    }
    _poser(dm, absorbee.id, **valeurs)
    _poser(dm, gardee.id, **dict.fromkeys(colonnes))

    assert dm.merge_tracks(gardee.id, absorbee.id)
    apres = _colonnes(dm, gardee.id, *colonnes)
    perdues = {c for c in colonnes if apres[c] in (None, "", "[]")}
    assert perdues - COLONNES_NON_REPRISES.keys() == set()
    assert COLONNES_NON_REPRISES.keys() - perdues == set(), "exceptions périmées"


def test_une_place_ne_passe_jamais_sans_son_album(data_manager):
    dm = data_manager
    a = Artist(name="Eminem")
    a.id = dm.save_artist(a)
    gardee = _fiche(dm, a, "Titre", genius_id=1, album="A")
    absorbee = _fiche(dm, a, "Titre bis", genius_id=2, album="B", track_number=9)
    assert dm.merge_tracks(gardee.id, absorbee.id)
    assert dict(_colonnes(dm, gardee.id, "album", "track_number")) == {
        "album": "A",
        "track_number": None,
    }


def test_les_relations_des_autres_suivent_la_gardee(data_manager):
    """13 relations pendantes le 2026-12-22, dont 3 sans adresse de repli."""
    dm = data_manager
    a = Artist(name="IAM")
    a.id = dm.save_artist(a)
    gardee, absorbee = _fiche(dm, a, "Titre", genius_id=1), _fiche(dm, a, "Bis", genius_id=2)
    live, medley = _fiche(dm, a, "Titre (Live)"), _fiche(dm, a, "Titre / Bis")
    _poser(
        dm,
        live.id,
        relationships=json.dumps(
            [{"type": "version_of", "title": "Bis", "url": None, "track_id": absorbee.id}]
        ),
    )
    _poser(
        dm,
        medley.id,
        relationships=json.dumps(
            [{"type": "contient", "track_id": t, "title": "x"} for t in (gardee.id, absorbee.id)]
        ),
    )
    _poser(
        dm,
        gardee.id,
        relationships=json.dumps([{"type": "remix_of", "track_id": absorbee.id, "title": "Bis"}]),
    )

    def relations(t):
        return json.loads(_colonnes(dm, t.id, "relationships")["relationships"])

    assert dm.merge_tracks(gardee.id, absorbee.id)
    assert relations(live)[0]["track_id"] == gardee.id
    assert [r["track_id"] for r in relations(medley)] == [gardee.id]  # sans doublon
    assert relations(gardee) == []  # jamais vers elle-même

    assert dm.delete_track(gardee.id)
    assert relations(live) == [{"type": "version_of", "title": "Bis", "url": None}]


def test_l_id_genius_d_une_personne_passe_au_credit_garde(data_manager):
    dm = data_manager
    a = Artist(name="IAM")
    a.id = dm.save_artist(a)
    fiches = []
    for n, gid in enumerate((None, 55), 1):
        credit = Credit(name="Imhotep", role=CreditRole.PRODUCER, source="genius")
        credit.genius_artist_id = gid
        fiches.append(_fiche(dm, a, f"T{n}", genius_id=n, credits=[credit]))
    assert dm.merge_tracks(fiches[0].id, fiches[1].id)
    (fiche,) = dm.get_artist_tracks(a.id)
    assert [c.genius_artist_id for c in fiche.credits] == [55]
