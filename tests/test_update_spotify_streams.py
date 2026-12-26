"""Orchestrateur du scrape Spotify — sans réseau, scraper injecté.

Ce qui est vérifié ici n'est pas « ça marche » mais « ça n'écrit pas n'importe
où » : le gate d'identité, l'attribution par ID, et le fait qu'un morceau qui ne
nous appartient pas ne touche jamais une colonne.
"""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace

from src.utils.update_spotify_streams import _build_queue, _crawl, resultat_vide

_NOUS = 1
_AUTRE = 2

# Deux IDs à nous, un à un autre artiste de la base, un inconnu.
_ID_A = "aaaaaaaaaaaaaaaaaaaaaa"
_ID_B = "bbbbbbbbbbbbbbbbbbbbbb"
_ID_ETRANGER = "cccccccccccccccccccccc"
_ID_INCONNU = "dddddddddddddddddddddd"


class _Artist:
    def __init__(self, name="ISHA"):
        self.id = _NOUS
        self.name = name
        self.spotify_id = "artist00000000000000000"[:22]


class _Track:
    def __init__(self, track_id, spotify_id, title="T", album=None, streams=1000):
        self.id = track_id
        self.spotify_id = spotify_id
        self.title = title
        self.album = album
        self.secondary_role = None
        # Les refus se lisent par enregistrement (page Genius) depuis le
        # chantier C : un vrai `Track` a toujours ce champ.
        self.genius_id = None
        self.streams = SimpleNamespace(spotify_streams=streams, compte_sur=None)


class _DataManager:
    """Enregistre les écritures au lieu de les faire."""

    def __init__(self, tracks=None, albums=None):
        self._tracks = tracks or [_Track(10, _ID_A), _Track(11, _ID_B)]
        self._albums = albums if albums is not None else [{"title": "Mon Album"}]
        self.streams_calls = []
        self.listeners_calls = []
        self.album_calls = []
        self.duration_calls = []

    def get_track_ids_by_spotify_id(self):
        # Une LISTE par ID (2026-09-08) : un même enregistrement existe une fois
        # par artiste crédité, et l'ancienne carte `id → une paire` en écrasait
        # silencieusement toutes les lignes sauf une.
        return {
            _ID_A: [(10, _NOUS)],
            _ID_B: [(11, _NOUS)],
            _ID_ETRANGER: [(99, _AUTRE)],
        }

    def get_stream_observation_dates(self, source):
        return {}

    def get_principal_spotify_ids(self, track_ids):
        principaux = {10: _ID_A, 11: _ID_B, 99: _ID_ETRANGER}
        principaux.update(getattr(self, "principaux", {}))
        return {t: principaux[t] for t in track_ids if principaux.get(t)}

    def get_artist_tracks(self, artist_id):
        return self._tracks

    def lectures_web_par_id(self, spotify_ids):
        return {}

    def get_albums_for_artist(self, artist_id):
        return self._albums

    def upsert_album(self, artist_id, title, streams, daily, **kw):
        self.album_calls.append({"title": title, "streams": streams, "daily": daily, **kw})
        return True

    def update_artist_monthly_listeners(self, artist_id, spotify_listeners=None, **kw):
        self.listeners_calls.append((artist_id, spotify_listeners))
        return True

    def record_spotify_streams(self, track_id, streams, source, seen_at=None, **kw):
        self.streams_calls.append(
            {"track_id": track_id, "streams": streams, "source": source, **kw}
        )
        return True

    def record_duration_observation(self, track_id, seconds, source, seen_at=None):
        self.duration_calls.append((track_id, seconds, source))
        return True

    def update_track_spotify_id(self, track_id, spotify_id, source="kworb"):
        self.id_calls = getattr(self, "id_calls", []) + [(track_id, spotify_id, source)]
        self.principaux = {**getattr(self, "principaux", {}), track_id: spotify_id}
        return True

    def noter_lecture_edition(self, spotify_id, valeur, source, lu_le=None):
        self.editions_lues = [*getattr(self, "editions_lues", []), (spotify_id, valeur)]
        return True


class _Scraper:
    """Rend des pages préparées ; compte les visites."""

    def __init__(self, artist_page, track_pages=None, album_pages=None):
        self.artist_page = artist_page
        self.track_pages = track_pages or {}
        self.album_pages = album_pages or {}
        self.visited = []

    @asynccontextmanager
    async def session(self):
        yield self

    async def afetch_artist(self, sess, artist_id):
        return self.artist_page

    async def afetch_track(self, sess, track_id):
        self.visited.append(track_id)
        return self.track_pages.get(track_id)

    async def afetch_album(self, sess, album_id):
        return self.album_pages.get(album_id)


def _page_artiste(nom="ISHA", auditeurs=387860, playcounts=None, albums=None):
    return {
        "name": nom,
        "monthly_listeners": auditeurs,
        "playcounts": playcounts or {},
        "albums": albums or {},
    }


def _run(dm, scraper, artist=None, stop=None, fiches=None):
    result = resultat_vide()
    return asyncio.run(
        _crawl(artist or _Artist(), dm, scraper, "artistid", stop, result, fiches=fiches)
    )


# ── Gate d'identité ───────────────────────────────────────────────────────────
def test_identite_fausse_n_ecrit_absolument_rien():
    """Le précédent qui justifie ce test : les streams de Limsa d'Aulnay écrits
    sur Isha (2026-07-02), et des auditeurs mensuels posés sur un mauvais canal —
    ces derniers n'étant même pas purgeables après coup (WIP)."""
    dm = _DataManager()
    page = _page_artiste(nom="Limsa d'Aulnay", playcounts={_ID_A: 500})
    result = _run(dm, _Scraper(page))

    assert result["aborted"]
    assert dm.streams_calls == []
    assert dm.listeners_calls == []


def test_identite_tolere_une_graphie_proche():
    dm = _DataManager()
    result = _run(dm, _Scraper(_page_artiste(nom="ISHA ")))
    assert result["aborted"] is None
    assert result["artist_name"] == "ISHA "


def test_auditeurs_mensuels_ecrits_apres_le_gate():
    dm = _DataManager()
    result = _run(dm, _Scraper(_page_artiste(auditeurs=387860)))
    assert dm.listeners_calls == [(_NOUS, 387860)]
    assert result["monthly_listeners"] == 387860


# ── Attribution ───────────────────────────────────────────────────────────────
def test_un_morceau_a_nous_est_releve_sous_sa_source():
    dm = _DataManager()
    _run(dm, _Scraper(_page_artiste(playcounts={_ID_A: 8186033})))
    (appel,) = dm.streams_calls
    assert appel["track_id"] == 10
    assert appel["streams"] == 8186033
    assert appel["source"] == "spotify_web"


def test_un_morceau_etranger_est_releve_lui_aussi():
    """La récolte croisée : sur une base où les artistes se croisent, une page
    rend des compteurs qui appartiennent à d'autres. Les relever est sûr, car
    aucune valeur n'est imposée en colonne — l'arbitrage tranche ailleurs."""
    dm = _DataManager()
    result = _run(dm, _Scraper(_page_artiste(playcounts={_ID_ETRANGER: 1234})))
    (appel,) = dm.streams_calls
    assert appel["track_id"] == 99
    assert result["harvested_foreign"] == 1
    assert result["recorded"] == 0


def test_un_id_inconnu_de_la_base_n_ecrit_rien():
    dm = _DataManager()
    result = _run(dm, _Scraper(_page_artiste(playcounts={_ID_INCONNU: 7})))
    assert dm.streams_calls == []
    assert result["unknown_ids"] == 1


def test_aucun_quotidien_n_est_declare():
    """Spotify n'en publie pas. En déclarer un — fût-il None — écraserait celui
    de Kworb, seule source à en donner."""
    dm = _DataManager()
    _run(dm, _Scraper(_page_artiste(playcounts={_ID_A: 1})))
    assert "daily_streams" not in dm.streams_calls[0]


# ── Économie du crawl ─────────────────────────────────────────────────────────
def test_un_morceau_recolte_n_est_pas_revisite():
    """Le cœur de l'économie : la page artiste rend déjà le top 10, donc ces
    morceaux-là n'ont plus besoin de leur propre page."""
    dm = _DataManager()
    scraper = _Scraper(_page_artiste(playcounts={_ID_A: 1, _ID_B: 2}))
    _run(dm, scraper)
    assert scraper.visited == []


def test_les_morceaux_non_recoltes_sont_visites():
    dm = _DataManager()
    scraper = _Scraper(
        _page_artiste(playcounts={_ID_A: 1}),
        track_pages={_ID_B: {"playcounts": {_ID_B: 99}}},
    )
    _run(dm, scraper)
    assert scraper.visited == [_ID_B]
    assert {c["track_id"] for c in dm.streams_calls} == {10, 11}


class TestFichesNommees:
    """`--fiches` : la page titre de ces seules fiches (2026-11-10 — un run
    d'une fiche de Kery James ouvrait 120 pages, 20 min)."""

    def _album(self):
        return _Scraper(
            _page_artiste(albums={"album1": "Mon Album"}),
            track_pages={
                _ID_A: {"playcounts": {_ID_A: 5}, "durations": {_ID_A: 200}},
                _ID_B: {"playcounts": {_ID_B: 7}},
            },
            album_pages={"album1": {"tracks": [(_ID_A, "T"), (_ID_B, "U")]}},
        )

    def test_seule_la_fiche_nommee_est_visitee(self):
        dm, scraper = _DataManager(), self._album()
        result = _run(dm, scraper, fiches=frozenset({10}))
        assert scraper.visited == [_ID_A]
        assert result["pages"] == 2  # la page artiste, la page titre
        assert dm.duration_calls == [(10, 200, "spotify_web")]

    def test_la_passe_des_albums_est_sautee(self):
        dm, scraper = _DataManager(), self._album()
        result = _run(dm, scraper, fiches=frozenset({10, 11}))
        assert dm.album_calls == []
        assert result["albums_totalises"] == 0

    def test_une_fiche_fraiche_ou_deja_recoltee_est_relue(self):
        dm, scraper = _DataManager(), self._album()
        dm.get_stream_observation_dates = lambda source: {10: datetime.now()}
        scraper.artist_page["playcounts"] = {_ID_A: 5}
        _run(dm, scraper, fiches=frozenset({10}))
        assert scraper.visited == [_ID_A]

    def test_aucune_fiche_nommee_n_ouvre_que_la_page_artiste(self):
        dm, scraper = _DataManager(), self._album()
        result = _run(dm, scraper, fiches=frozenset())
        assert scraper.visited == []
        assert result["pages"] == 1

    def test_sans_fiches_la_file_entiere_est_visitee(self):
        dm, scraper = _DataManager(), self._album()
        _run(dm, scraper)
        assert set(scraper.visited) == {_ID_A, _ID_B}


def test_le_plafond_de_pages_est_respecte(monkeypatch):
    from src.config import settings

    monkeypatch.setattr(settings, "spotify_web_max_pages_per_run", 1)
    dm = _DataManager()
    scraper = _Scraper(_page_artiste(), track_pages={_ID_A: {"playcounts": {}}})
    _run(dm, scraper)
    # La page artiste consomme le budget : aucune page titre.
    assert scraper.visited == []


class TestCeQueLePlafondLaisse:
    """Future, 2026-12-04 : 359 morceaux lus sur 1 035, étape dite complète."""

    def _deux(self, monkeypatch, plafond, **kw):
        from src.config import settings

        monkeypatch.setattr(settings, "spotify_web_max_pages_per_run", plafond)
        dm = _DataManager(tracks=[_Track(10, _ID_A), _Track(11, _ID_B)], **kw)
        page = {"playcounts": {}}
        return dm, _Scraper(_page_artiste(), track_pages={_ID_A: page, _ID_B: page})

    def test_les_morceaux_non_lus_sont_comptes(self, monkeypatch, caplog):
        dm, scraper = self._deux(monkeypatch, 2)
        assert _run(dm, scraper)["non_lus"] == 1
        assert "1 morceau(x) non lu(s)" in caplog.text

    def test_rien_a_dire_quand_tout_est_lu(self, monkeypatch):
        dm, scraper = self._deux(monkeypatch, 3)
        result = _run(dm, scraper)
        assert (result["non_lus"], result["albums_reportes"]) == (0, 0)

    def test_les_albums_jamais_ouverts_sont_comptes(self, monkeypatch):
        dm, scraper = self._deux(monkeypatch, 3, albums=[{"title": "Disque A"}])
        scraper.page_artiste = None
        monkeypatch.setattr(
            scraper, "afetch_artist", _rend(_page_artiste(albums={_ID_ALBUM: "Disque A"}))
        )
        assert _run(dm, scraper)["albums_reportes"] == 1


def _rend(valeur):
    async def lire(*_a, **_k):
        return valeur

    return lire


def test_l_arret_est_teste_entre_deux_morceaux():
    dm = _DataManager()
    scraper = _Scraper(
        _page_artiste(),
        track_pages={_ID_A: {"playcounts": {}}, _ID_B: {"playcounts": {}}},
    )
    _run(dm, scraper, stop=lambda: True)
    assert scraper.visited == []


# ── File d'attente ────────────────────────────────────────────────────────────
def test_le_plus_perime_passe_en_premier():
    now = datetime.now()
    dm = _DataManager(tracks=[_Track(10, _ID_A), _Track(11, _ID_B)])
    dates = {
        10: (now - timedelta(days=100)).isoformat(),
        11: (now - timedelta(days=30)).isoformat(),
    }
    file = _build_queue(_Artist(), dm, dates, now, set())
    assert file == [_ID_A, _ID_B]


def test_un_morceau_frais_n_est_pas_revisite():
    now = datetime.now()
    dm = _DataManager(tracks=[_Track(10, _ID_A)])
    dates = {10: (now - timedelta(days=1)).isoformat()}
    assert _build_queue(_Artist(), dm, dates, now, set()) == []


def test_un_morceau_jamais_vu_passe_avant_un_morceau_ancien():
    now = datetime.now()
    dm = _DataManager(tracks=[_Track(10, _ID_A), _Track(11, _ID_B)])
    dates = {10: (now - timedelta(days=100)).isoformat()}  # B jamais vu
    assert _build_queue(_Artist(), dm, dates, now, set()) == [_ID_B, _ID_A]


def test_un_morceau_sans_id_spotify_n_est_pas_dans_la_file():
    dm = _DataManager(tracks=[_Track(10, None)])
    assert _build_queue(_Artist(), dm, {}, datetime.now(), set()) == []


# ── Totaux d'album ────────────────────────────────────────────────────────────
_ID_ALBUM = "eeeeeeeeeeeeeeeeeeeeee"
_ID_ALBUM_BIS = "gggggggggggggggggggggg"
# Même enregistrement que _ID_A, mais publié sur l'autre édition : Spotify lui
# donne un identifiant DIFFÉRENT et le MÊME compteur.
_ID_A_REEDITION = "hhhhhhhhhhhhhhhhhhhhhh"
_ID_PISTE_TIERS = "ffffffffffffffffffffff"


def _page_album(tracks, titre="Mon Album", durations=None):
    page = {"title": titre, "tracks": tracks, "track_ids": [t for t, _ in tracks]}
    if durations is not None:
        page["durations"] = durations
    return page


# ── Lot 4 (2026-09-22) : les durées lues suivent l'ID, sous `spotify_web` ────


def test_la_page_titre_declare_sa_duree_sous_spotify_web():
    dm = _DataManager()
    scraper = _Scraper(
        _page_artiste(),
        track_pages={_ID_A: {"playcounts": {_ID_A: 100}, "durations": {_ID_A: 203}}},
    )
    result = _run(dm, scraper)
    assert dm.duration_calls == [(10, 203, "spotify_web")] and result["durees"] == 1


def test_les_lignes_d_album_declarent_leurs_durees_par_id():
    dm = _DataManager(albums=[{"title": "Mon Album"}])
    scraper = _Scraper(
        _page_artiste(playcounts={_ID_A: 100, _ID_B: 200}, albums={_ID_ALBUM: "Mon Album"}),
        album_pages={
            _ID_ALBUM: _page_album(
                [(_ID_A, "A"), (_ID_B, "B"), (_ID_ETRANGER, "E"), (_ID_INCONNU, "I")],
                durations={_ID_A: 180, _ID_B: 190, _ID_ETRANGER: 200, _ID_INCONNU: 210},
            )
        },
    )
    _run(dm, scraper)
    # Les lignes connues de la base, y compris celle d'un AUTRE artiste ; jamais
    # l'inconnue (on n'attribue que par ID).
    assert sorted(dm.duration_calls) == [
        (10, 180, "spotify_web"),
        (11, 190, "spotify_web"),
        (99, 200, "spotify_web"),
    ]


def test_une_page_sans_duree_ne_declare_rien():
    """Les anciens fakes (sans clé `durations`) restent valides."""
    dm = _DataManager()
    scraper = _Scraper(_page_artiste(), track_pages={_ID_A: {"playcounts": {_ID_A: 100}}})
    result = _run(dm, scraper)
    assert dm.duration_calls == [] and result["durees"] == 0


def test_le_total_somme_TOUTES_les_pistes():
    """La décision de l'utilisateur : un album de duo ou de groupe EST l'album de
    l'artiste, tous ses morceaux le concernent. Sommer sa part seule — la
    convention de Kworb — donne une donnée incomplète."""
    dm = _DataManager(albums=[{"title": "Mon Album"}])
    scraper = _Scraper(
        _page_artiste(playcounts={_ID_A: 100, _ID_B: 200}, albums={_ID_ALBUM: "Mon Album"}),
        track_pages={_ID_PISTE_TIERS: {"playcounts": {_ID_PISTE_TIERS: 700}}},
        album_pages={
            _ID_ALBUM: _page_album([(_ID_A, "A"), (_ID_B, "B"), (_ID_PISTE_TIERS, "Tiers")])
        },
    )
    result = _run(dm, scraper)
    (album,) = dm.album_calls
    assert album["streams"] == 1000  # 100 + 200 + 700, la piste tierce COMPRISE
    assert album["source"] == "spotify_web"
    assert result["albums_totalises"] == 1


class TestFraicheurDesTotaux:
    """2026-10-31 : un total `spotify_web` frais n'est pas refait (Médine :
    120 pages pour 12 compteurs, chaque run rouvrait tous les albums), et les
    albums jamais totalisés passent avant les plus anciens."""

    def _scraper(self):
        return _Scraper(
            _page_artiste(playcounts={_ID_A: 100, _ID_B: 200}, albums={_ID_ALBUM: "Mon Album"}),
            album_pages={_ID_ALBUM: _page_album([(_ID_A, "A"), (_ID_B, "B")])},
        )

    def test_un_total_frais_n_est_pas_refait(self):
        hier = (datetime.now() - timedelta(days=1)).isoformat()
        album = {
            "title": "Mon Album",
            "spotify_streams_source": "spotify_web",
            "spotify_streams_updated": hier,
        }
        dm = _DataManager(albums=[album])
        result = _run(dm, self._scraper())
        assert dm.album_calls == [] and result["albums_totalises"] == 0

    def test_un_total_perime_ou_de_kworb_est_refait(self):
        vieux = (datetime.now() - timedelta(days=30)).isoformat()
        for source, date in (("spotify_web", vieux), ("kworb", datetime.now().isoformat())):
            album = {
                "title": "Mon Album",
                "spotify_streams_source": source,
                "spotify_streams_updated": date,
            }
            dm = _DataManager(albums=[album])
            assert _run(dm, self._scraper())["albums_totalises"] == 1, source

    def test_ordre_jamais_totalise_puis_le_plus_ancien(self):
        from src.utils.totaux_albums_spotify import albums_a_totaliser

        now = datetime(2026, 10, 31)
        totaux = {
            "recent": ("spotify_web", "2026-10-10T00:00:00"),
            "ancien": ("spotify_web", "2026-09-01T00:00:00"),
            "kworb": ("kworb", "2026-10-30T00:00:00"),
            "jamais": (None, None),
            "frais": ("spotify_web", "2026-10-30T00:00:00"),
            # Déduit des fiches : la même page redonnerait le même total impossible.
            "deduit": ("fiches", "2026-10-30T00:00:00"),
        }
        groupes = {c: [c] for c in totaux}
        assert albums_a_totaliser(groupes, totaux, now) == ["kworb", "jamais", "ancien", "recent"]


def test_deux_editions_ne_comptent_pas_deux_fois_le_meme_enregistrement():
    """Le piège mesuré le 2026-09-05 sur Bitume Caviar (vol.1) : les deux
    éditions n'ont AUCUN track_id commun, mais un titre présent sur les deux y
    porte le MÊME compteur (Spotify compte par enregistrement, pas par
    identifiant). Les additionner gonflait l'album de +81 %."""
    dm = _DataManager(albums=[{"title": "Mon Album"}])
    scraper = _Scraper(
        _page_artiste(
            playcounts={_ID_A: 100, _ID_A_REEDITION: 100, _ID_B: 50},
            albums={_ID_ALBUM: "Mon Album", _ID_ALBUM_BIS: "Mon Album"},
        ),
        album_pages={
            _ID_ALBUM: _page_album([(_ID_A, "Clio 4")]),
            # La réédition : le même titre sous un autre ID, plus un inédit.
            _ID_ALBUM_BIS: _page_album([(_ID_A_REEDITION, "Clio 4"), (_ID_B, "Inédit")]),
        },
    )
    _run(dm, scraper)
    (album,) = dm.album_calls
    assert album["streams"] == 150  # 100 (une seule fois) + 50, PAS 250
    assert album["spotify_album_ids"].count(",") == 1  # les deux éditions notées


def test_le_detail_par_edition_est_conserve():
    """« Garde les deux données quelque part, ça me servira plus tard. »"""
    import json

    dm = _DataManager(albums=[{"title": "Mon Album"}])
    scraper = _Scraper(
        _page_artiste(
            playcounts={_ID_A: 100, _ID_A_REEDITION: 100, _ID_B: 50},
            albums={_ID_ALBUM: "Mon Album", _ID_ALBUM_BIS: "Mon Album"},
        ),
        album_pages={
            _ID_ALBUM: _page_album([(_ID_A, "Clio 4")]),
            _ID_ALBUM_BIS: _page_album([(_ID_A_REEDITION, "Clio 4"), (_ID_B, "Inédit")]),
        },
    )
    _run(dm, scraper)
    detail = json.loads(dm.album_calls[0]["editions_json"])
    assert detail == {_ID_ALBUM: 100, _ID_ALBUM_BIS: 150}


def test_aucun_album_hors_discographie_n_est_invente():
    """Une compilation extérieure qui porte un titre de l'artiste n'est pas son
    album : Spotify complète la discographie, il ne la crée pas."""
    dm = _DataManager(albums=[])  # rien en base
    scraper = _Scraper(
        _page_artiste(albums={_ID_ALBUM: "Compil Booska-P"}),
        album_pages={_ID_ALBUM: _page_album([(_ID_A, "A")], titre="Compil Booska-P")},
    )
    _run(dm, scraper)
    assert dm.album_calls == []


def test_le_total_ou_rien():
    """Une somme partielle est un nombre faux qui a l'air juste : si une piste
    reste illisible, on n'écrit pas."""
    dm = _DataManager(albums=[{"title": "Mon Album"}])
    scraper = _Scraper(
        _page_artiste(playcounts={_ID_A: 100}, albums={_ID_ALBUM: "Mon Album"}),
        track_pages={},  # la piste manquante ne rend rien
        album_pages={_ID_ALBUM: _page_album([(_ID_A, "A"), (_ID_PISTE_TIERS, "Tiers")])},
    )
    _run(dm, scraper)
    assert dm.album_calls == []


def test_le_budget_epuise_n_ecrit_pas_de_total_partiel(monkeypatch):
    """Plutôt que de dépenser les dernières pages pour un total qu'on ne pourra
    pas finir, on renonce — le prochain run reprendra."""
    from src.config import settings

    monkeypatch.setattr(settings, "spotify_web_max_pages_per_run", 2)
    dm = _DataManager(tracks=[], albums=[{"title": "Mon Album"}])
    scraper = _Scraper(
        _page_artiste(albums={_ID_ALBUM: "Mon Album"}),
        track_pages={_ID_PISTE_TIERS: {"playcounts": {_ID_PISTE_TIERS: 1}}},
        album_pages={
            _ID_ALBUM: _page_album([(_ID_A, "A"), (_ID_B, "B"), (_ID_PISTE_TIERS, "Tiers")])
        },
    )
    _run(dm, scraper)
    assert dm.album_calls == []


class TestRefusDeBudgetDeSuite:
    """En fin de budget, chaque album refusé coûte sa page pour rien : la passe
    s'arrête après trois refus de suite (2026-11-10, Kery James : dix pages)."""

    def _monter(self, monkeypatch, plafond, tailles):
        from src.config import settings

        monkeypatch.setattr(settings, "spotify_web_max_pages_per_run", plafond)
        titres = [f"Disque {chr(65 + i)}" for i in range(len(tailles))]
        pages = {
            f"album{i}": _page_album([(f"piste{i}x{j}", f"T{i}x{j}") for j in range(n)])
            for i, n in enumerate(tailles)
        }
        dm = _DataManager(tracks=[], albums=[{"title": t} for t in titres])
        scraper = _Scraper(
            _page_artiste(
                playcounts={"piste2x0": 50},
                albums={f"album{i}": t for i, t in enumerate(titres)},
            ),
            album_pages=pages,
        )
        ouverts = []
        lire = scraper.afetch_album

        async def afetch_album(sess, album_id):
            ouverts.append(album_id)
            return await lire(sess, album_id)

        scraper.afetch_album = afetch_album
        return dm, scraper, ouverts

    def test_trois_refus_de_suite_arretent_la_passe(self, monkeypatch):
        dm, scraper, ouverts = self._monter(monkeypatch, 7, [10, 10, 10, 10, 10])
        _run(dm, scraper)
        assert ouverts == ["album0", "album1", "album2"]
        assert dm.album_calls == []

    def test_les_albums_refuses_et_jamais_ouverts_sont_comptes(self, monkeypatch):
        dm, scraper, _ = self._monter(monkeypatch, 7, [10, 10, 10, 10, 10])
        assert _run(dm, scraper)["albums_reportes"] == 5

    def test_un_album_totalise_remet_le_compte_a_zero(self, monkeypatch):
        # Le troisième disque (une piste, déjà récoltée) passe après deux refus.
        dm, scraper, ouverts = self._monter(monkeypatch, 9, [10, 10, 1, 10, 10, 10, 10])
        _run(dm, scraper)
        assert [c["title"] for c in dm.album_calls] == ["Disque C"]
        assert len(ouverts) == 6


def test_le_titre_de_la_base_prime_sur_celui_de_spotify():
    """L'upsert se fait sur le titre EN BASE : une graphie Spotify légèrement
    différente ne doit pas créer un album en double."""
    dm = _DataManager(albums=[{"title": "Mon  Album"}])
    scraper = _Scraper(
        _page_artiste(playcounts={_ID_A: 5}, albums={_ID_ALBUM: "Mon Album"}),
        album_pages={_ID_ALBUM: _page_album([(_ID_A, "A")])},
    )
    _run(dm, scraper)
    assert dm.album_calls[0]["title"] == "Mon  Album"


def test_une_tracklist_TRONQUEE_n_ecrit_aucun_total():
    """Le défaut le plus dangereux rencontré (2026-09-05) : la tracklist est
    virtualisée, et la MÊME page album a rendu 15 pistes à un appel puis 7 au
    suivant. Sommer ce qui est visible donnait 35 528 471 au lieu de ~52 800 000
    — un total plausible, faux, et surtout SILENCIEUX. Seul le nombre de pistes
    annoncé par la page permet de savoir qu'il manque quelque chose."""
    dm = _DataManager(albums=[{"title": "Mon Album"}])
    page = _page_album([(_ID_A, "A")])
    page["announced"] = 12  # la page en annonce 12, elle n'en a rendu qu'une
    scraper = _Scraper(
        _page_artiste(playcounts={_ID_A: 100}, albums={_ID_ALBUM: "Mon Album"}),
        album_pages={_ID_ALBUM: page},
    )
    _run(dm, scraper)
    assert dm.album_calls == []


def test_une_tracklist_complete_ecrit_le_total():
    """La contrepartie : quand la page rend bien ce qu'elle annonce, on écrit."""
    dm = _DataManager(albums=[{"title": "Mon Album"}])
    page = _page_album([(_ID_A, "A"), (_ID_B, "B")])
    page["announced"] = 2
    scraper = _Scraper(
        _page_artiste(playcounts={_ID_A: 100, _ID_B: 50}, albums={_ID_ALBUM: "Mon Album"}),
        album_pages={_ID_ALBUM: page},
    )
    _run(dm, scraper)
    assert dm.album_calls[0]["streams"] == 150


class TestPisteIndisponible:
    """Une ligne rendue sans lien (piste indisponible sur Spotify) n'est pas une
    ligne manquante : le total est celui des pistes lisibles (décision
    utilisateur 2026-11-10 — « Nique le casino », 12 liens pour 13 lignes)."""

    def _lancer(self, indisponibles, annonce):
        dm = _DataManager(albums=[{"title": "Mon Album"}])
        page = _page_album([(_ID_A, "A"), (_ID_B, "B")])
        page["announced"] = annonce
        page["indisponibles"] = indisponibles
        scraper = _Scraper(
            _page_artiste(playcounts={_ID_A: 100, _ID_B: 50}, albums={_ID_ALBUM: "Mon Album"}),
            album_pages={_ID_ALBUM: page},
        )
        _run(dm, scraper)
        return dm.album_calls

    def test_le_total_des_pistes_lisibles_est_ecrit(self):
        assert self._lancer(1, 3)[0]["streams"] == 150

    def test_une_ligne_non_rendue_en_plus_reste_tronquee(self):
        assert self._lancer(1, 4) == []


# ── Mode léger────────────────────────────────────────────────────────────────
def test_mode_leger_n_ouvre_que_la_page_artiste():
    """Une page pour les auditeurs mensuels et le top 10 : ce qu'on peut se
    permettre à chaque run. Les pages titre et les albums, eux, coûtent une page
    par morceau — d'où une case à part dans le dialog."""
    dm = _DataManager(albums=[{"title": "Mon Album"}])
    scraper = _Scraper(
        _page_artiste(playcounts={_ID_A: 100}, albums={_ID_ALBUM: "Mon Album"}),
        track_pages={_ID_B: {"playcounts": {_ID_B: 5}}},
        album_pages={_ID_ALBUM: _page_album([(_ID_A, "A")])},
    )
    result = asyncio.run(
        _crawl(
            _Artist(),
            dm,
            scraper,
            "artistid",
            None,
            resultat_vide(),
            False,
        )
    )
    assert result["pages"] == 1
    assert scraper.visited == [], "aucune page titre"
    assert dm.album_calls == [], "aucun total d'album"
    # Mais l'essentiel est là : les auditeurs mensuels et le top de la page.
    assert result["monthly_listeners"] == 387860
    assert result["recorded"] == 1


def test_les_editions_connues_de_la_BASE_sont_visitees():
    """La page artiste ne liste qu'une vingtaine d'albums : une réédition
    confidentielle n'y figure pas. Kworb, lui, la voit et son identifiant est
    stocké — sans cette amorce, le total restait amputé en silence (constaté sur
    « DOM PERIGNON CRYING », ~10 % sous son vrai total)."""
    dm = _DataManager(
        albums=[{"title": "Mon Album", "spotify_album_ids": f"{_ID_ALBUM},{_ID_ALBUM_BIS}"}]
    )
    page_base = _page_album([(_ID_A, "Clio 4")])
    page_base["announced"] = 1
    page_bis = _page_album([(_ID_B, "Inédit")])
    page_bis["announced"] = 1
    scraper = _Scraper(
        # La page artiste ne connaît QUE l'édition de base.
        _page_artiste(playcounts={_ID_A: 100, _ID_B: 50}, albums={_ID_ALBUM: "Mon Album"}),
        album_pages={_ID_ALBUM: page_base, _ID_ALBUM_BIS: page_bis},
    )
    _run(dm, scraper)
    (album,) = dm.album_calls
    assert album["streams"] == 150, "l'édition connue de la base est comptée"
    assert album["spotify_album_ids"].count(",") == 1


# ── Entrée publique : résolution de l'ID artiste et propriété du scraper ──────
class TestEntreePublique:
    def test_sans_id_artiste_aucun_vote_ici(self, monkeypatch):
        """② (2026-09-28) : Streams CONSOMME l'ID d'artiste, l'étape Identité le
        pose. Sans lui ni ID sur ses fiches, rien n'est voté ni crawlé, et c'est dit."""
        import src.utils.update_spotify_streams as uss

        artist = _Artist()
        artist.spotify_id = None
        dm = _DataManager(tracks=[_Track(10, None), _Track(11, None)])
        votes = []
        monkeypatch.setattr(
            "src.utils.update_kworb._vote_artist_spotify_id", lambda a, d: votes.append(1)
        )
        result = uss.update_spotify_streams(artist, dm)
        assert result["aborted"].startswith("aucun ID artiste") and result["pages"] == 0
        assert "Identité" in result["aborted"] and votes == []

    def _sans_profil(self, monkeypatch, dm, scraper, fiches=None):
        import src.utils.update_spotify_streams as uss

        artist = _Artist()
        artist.spotify_id = None
        monkeypatch.setattr(uss.async_loop, "run_sync", lambda coro: asyncio.run(coro))
        return uss.update_spotify_streams(artist, dm, scraper=scraper, fiches=fiches)

    def test_sans_profil_les_fiches_nommees_sont_lues(self, monkeypatch):
        """75e Session (2026-12-18) : un collectif sans profil Spotify à lui, ses
        morceaux rangés chez ses membres. Ses fiches ont des ID : leurs pages
        titre se lisent, sans page artiste ni auditeurs."""
        dm = _DataManager()
        scraper = _Scraper(None, track_pages={_ID_A: {"playcounts": {_ID_A: 4321}}})
        result = self._sans_profil(monkeypatch, dm, scraper, fiches={10})
        assert result["aborted"] is None
        assert scraper.visited == [_ID_A]
        assert dm.listeners_calls == []
        assert result["recorded"] == 1

    def test_sans_profil_hors_fiches_seules_les_fiches_sans_stream(self, monkeypatch):
        dm = _DataManager(tracks=[_Track(10, _ID_A, streams=None), _Track(11, _ID_B)])
        scraper = _Scraper(None, track_pages={_ID_A: {"playcounts": {_ID_A: 4321}}})
        result = self._sans_profil(monkeypatch, dm, scraper)
        assert result["aborted"] is None
        assert scraper.visited == [_ID_A], "la fiche qui a déjà un compteur n'est pas relue"
        assert dm.listeners_calls == [] and dm.album_calls == []

    def test_avec_id_artiste_le_crawl_le_consomme(self, monkeypatch):
        import src.utils.update_spotify_streams as uss

        artist = _Artist()
        artist.spotify_id = "voted0000000000000000x"
        dm = _DataManager()
        dm.ids_poses = []
        ferme = []

        class _ScraperMuet:
            def close(self):
                ferme.append(True)

        monkeypatch.setattr(uss, "scraper_des_streams", lambda: _ScraperMuet())

        async def faux_crawl(artist, dm, scraper, sid, stop, result, full, fiches):
            result["spotify_artist_id_vu"] = sid
            return result

        monkeypatch.setattr(uss, "_crawl", faux_crawl)
        monkeypatch.setattr(uss.async_loop, "run_sync", lambda coro: asyncio.run(coro))
        result = uss.update_spotify_streams(artist, dm)
        assert dm.ids_poses == []
        assert result["spotify_artist_id"] == "voted0000000000000000x"
        assert ferme == [True]  # scraper créé ici → fermé ici

    def test_scraper_fourni_n_est_pas_ferme(self, monkeypatch):
        import src.utils.update_spotify_streams as uss

        ferme = []

        class _Fourni:
            def close(self):
                ferme.append(True)

        async def faux_crawl(artist, dm, scraper, sid, stop, result, full, fiches):
            return result

        monkeypatch.setattr(uss, "_crawl", faux_crawl)
        monkeypatch.setattr(uss.async_loop, "run_sync", lambda coro: asyncio.run(coro))
        uss.update_spotify_streams(_Artist(), _DataManager(), scraper=_Fourni())
        assert ferme == []


# ── 6B (2026-09-24) : la page album nomme les fiches sans ID ────────────────
from src.utils.update_spotify_streams import resoudre_ids_par_album  # noqa: E402

_ID_X = "xxxxxxxxxxxxxxxxxxxxxx"


def _fiche(tid, titre, album="Mon Album", duration=None):
    from src.models import Artist, Track

    t = Track(title=titre, artist=Artist(name="ISHA"), album=album, duration=duration)
    t.id = tid
    return t


def test_une_fiche_sans_id_est_retrouvee_dans_son_album():
    album = _page_album([(_ID_X, "Grenadine - Acoustic")], durations={_ID_X: 200})
    fiche = _fiche(20, "Grenadine (Acoustic)", duration=201)
    assert resoudre_ids_par_album(album, "ISHA", [fiche], lambda s: False) == [(fiche, _ID_X)]


def test_homonymes_duree_et_id_deja_pris_ne_resolvent_rien():
    album = _page_album([(_ID_X, "Intro")], durations={_ID_X: 60})
    # Deux fiches « Intro » rangées sur ce disque : jamais deviné.
    assert (
        resoudre_ids_par_album(
            album, "ISHA", [_fiche(1, "Intro"), _fiche(2, "Intro")], lambda s: False
        )
        == []
    )
    # L'ID appartient déjà à une fiche.
    assert resoudre_ids_par_album(album, "ISHA", [_fiche(1, "Intro")], lambda s: True) == []
    # Durée contredite (32 s contre 60) : autre enregistrement.
    assert (
        resoudre_ids_par_album(album, "ISHA", [_fiche(1, "Intro", duration=32)], lambda s: False)
        == []
    )


def test_la_passe_album_pose_l_id_et_ses_streams():
    fiche = _Track(20, None, title="Grenadine (Acoustic)", album="Mon Album")
    fiche.duration, fiche.is_featuring, fiche.primary_artist_name = None, False, None
    fiche.artist = _Artist()
    dm = _DataManager(tracks=[_Track(10, _ID_A), fiche], albums=[{"title": "Mon Album"}])
    page = _page_album([(_ID_A, "A"), (_ID_X, "Grenadine - Acoustic")])
    scraper = _Scraper(
        _page_artiste(playcounts={_ID_A: 100}, albums={_ID_ALBUM: "Mon Album"}),
        track_pages={_ID_X: {"playcounts": {_ID_X: 7}}},
        album_pages={_ID_ALBUM: page},
    )
    result = _run(dm, scraper)
    assert dm.id_calls == [(20, _ID_X, "spotify_web")] and result["ids_resolus"] == 1
    assert {c["track_id"]: c["streams"] for c in dm.streams_calls}[20] == 7


def test_mode_leger_visite_les_morceaux_a_id_sans_stream():
    """6C : sous le plancher Kworb, seule la page titre donne un compteur."""
    dm = _DataManager(tracks=[_Track(10, _ID_A), _Track(11, _ID_B, streams=None)])
    scraper = _Scraper(
        _page_artiste(playcounts={_ID_A: 100}),
        track_pages={_ID_B: {"playcounts": {_ID_B: 42}}},
    )
    result = {
        k: 0
        for k in (
            "recorded",
            "harvested_foreign",
            "unknown_ids",
            "albums_totalises",
            "durees",
            "ids_resolus",
            "sans_stream",
            "pages",
        )
    }
    result.update(monthly_listeners=None, artist_name=None, spotify_artist_id=None, aborted=None)
    asyncio.run(_crawl(_Artist(), dm, scraper, "artistid", None, result, False))
    assert scraper.visited == [_ID_B] and result["sans_stream"] == 1
    assert {c["track_id"]: c["streams"] for c in dm.streams_calls}[11] == 42


def test_un_morceau_sans_aucun_compteur_passe_en_tete():
    """2026-10-10 : chez Kanye, le budget de pages s'épuisait sur des morceaux
    que Kworb couvre déjà — 114 restaient sans stream après le crawl complet."""
    now = datetime.now()
    sans = _Track(11, _ID_B, streams=None)
    dm = _DataManager(tracks=[_Track(10, _ID_A), sans])
    dates = {11: (now - timedelta(days=30)).isoformat()}  # A jamais vu, B vu
    assert _build_queue(_Artist(), dm, dates, now, set()) == [_ID_B, _ID_A]


def test_une_edition_secondaire_ne_donne_pas_sa_duree():
    """Diam's « Jeune demoiselle - Live 2006 » (2026-10-14) : l'ID de l'album
    live de 2007 (294 s), porté en édition secondaire, écrasait la durée de
    l'ID principal (233 s) — seul l'ID principal dit la durée de la fiche."""
    dm = _DataManager()
    dm.principaux = {10: "autre_id_principal"}
    scraper = _Scraper(
        _page_artiste(),
        track_pages={_ID_A: {"playcounts": {_ID_A: 100}, "durations": {_ID_A: 294}}},
    )
    result = _run(dm, scraper)
    assert dm.duration_calls == [] and result["durees"] == 0
    # Ni son compteur (P5, 2026-12-25) : « Elevators (ONP 86 Edit) » passait de 5,0 M
    # à 50 862. La lecture reste à l'historique, sous l'ID de l'édition.
    assert dm.streams_calls == [] and result["recorded"] == 0
    assert dm.editions_lues == [(_ID_A, 100)]


class TestJumeaux:
    """Un compteur partagé se lit avec celui de sa paire (2026-12-24)."""

    def _paire(self, **kw):
        a = _Track(10, _ID_A, title="Eazy", streams=None)
        b = _Track(11, _ID_B, title="Eazy (Remix)", streams=120_385_638)
        a.streams.compte_sur = "Eazy (Remix)"
        dm = _DataManager([a, b])
        # Tous deux lus hier : sans la paire, aucun ne serait relu.
        hier = datetime.now().isoformat()
        dm.get_stream_observation_dates = lambda _s: kw.get("vus", {10: hier, 11: hier})
        pages = {
            i: {"name": "x", "playcounts": {i: 121_000_000}, "durations": {}}
            for i in (_ID_A, _ID_B)
        }
        return dm, pages

    def test_la_fiche_nommee_entraine_l_autre(self):
        dm, pages = self._paire()
        scraper = _Scraper(_page_artiste(), track_pages=pages)
        res = _run(dm, scraper, fiches={10})
        assert scraper.visited == [_ID_A, _ID_B] and res["jumeaux"] == 1
        assert {c["track_id"] for c in dm.streams_calls} == {10, 11}

    def test_un_top_10_entraine_l_autre_meme_frais(self):
        dm, pages = self._paire()
        scraper = _Scraper(_page_artiste(playcounts={_ID_B: 121_000_000}), track_pages=pages)
        assert _run(dm, scraper)["jumeaux"] == 1 and scraper.visited == [_ID_A]

    def test_la_file_les_lit_l_un_apres_l_autre_et_une_fois(self):
        dm, pages = self._paire(vus={})
        scraper = _Scraper(_page_artiste(), track_pages=pages)
        _run(dm, scraper)
        assert sorted(scraper.visited) == [_ID_A, _ID_B]

    def test_une_page_illisible_n_est_tentee_qu_une_fois(self):
        dm, pages = self._paire()
        scraper = _Scraper(
            _page_artiste(playcounts={_ID_B: 121_000_000}), track_pages={_ID_B: pages[_ID_B]}
        )
        _run(dm, scraper)
        assert scraper.visited == [_ID_A]

    def test_le_plafond_du_run_vaut_aussi(self, monkeypatch):
        dm, pages = self._paire()
        monkeypatch.setattr("src.config.settings.spotify_web_max_pages_per_run", 1)
        scraper = _Scraper(_page_artiste(playcounts={_ID_B: 121_000_000}), track_pages=pages)
        _run(dm, scraper)
        assert scraper.visited == []
