"""Étape Identité (`src/services/identite.py`) — ordre, pannes, sélection.

Le test central est `test_l_id_spotify_est_juge_avec_la_duree_deezer` : c'est la
raison d'être de l'étape (73 variantes avaient reçu l'ID de l'original parce
que la durée « suivait » l'ID fautif — sans durée indépendante au moment du
jugement, le gate ne voyait rien).
"""

import copy
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import update

from src.models.artist import Artist
from src.models.track import Track
from src.persistence.schema import regles_appliquees
from src.services import identite
from src.services.passe_artiste import PASSE_ARTISTE_JOURS, derniere_passe, noter_passe
from src.services.runtime import Hooks, Manque, est_manquant
from src.utils.peremption import constat_perime


class _DM:
    """Base en mémoire : chaque relecture rend des COPIES (comme la vraie)."""

    def __init__(self, tracks):
        self.stock = {t.id: t for t in tracks}
        self.spotify_artiste = []

    def discographie_reunie(self, artist):
        return [copy.deepcopy(t) for t in self.stock.values()]

    def get_artist_tracks(self, artist_id):
        return self.discographie_reunie(None)

    def get_albums_for_artist(self, artist_id):
        return []

    def update_artist_spotify_id(self, artist_id, sid):
        self.spotify_artiste.append(sid)


def _runtime(tracks):
    return SimpleNamespace(
        data_manager=_DM(tracks),
        disabled=SimpleNamespace(load_disabled_tracks=lambda nom: set()),
    )


def _artist(rt):
    a = Artist(name="Isha")
    a.id = 1
    a.tracks = rt.data_manager.discographie_reunie(a)
    return a


def _t(tid, **kw):
    t = Track(id=tid, title=f"t{tid}", artist=Artist(name="Isha"))
    for k, v in kw.items():
        setattr(t, k, v)
    return t


@pytest.fixture(autouse=True)
def passes(monkeypatch):
    """Les passes d'artiste notées, en mémoire (la vraie table : `TestPasseDArtiste`)."""
    notees = {}
    monkeypatch.setattr(identite, "derniere_passe", lambda dm, a: notees.get(a))
    monkeypatch.setattr(identite, "noter_passe", lambda dm, a: notees.update({a: datetime.now()}))
    return notees


@pytest.fixture
def espions(monkeypatch):
    """Chaque couche remplacée par un espion qui note son passage."""
    appels = []

    def catalogue(runtime, artist, hooks, force_id=None):
        appels.append("deezer")
        return identite.CatalogueDeezer(deezer_id=1236609)

    def mb(runtime, artist):
        appels.append("musicbrainz")
        return identite.PropositionsIdentite(identite_mb="MusicBrainz : Isha")

    def passage(runtime, artist, tracks, source, hooks, tache):
        appels.append(f"passage:{source}")
        return SimpleNamespace(traites=len(tracks), complete=True, motif="")

    monkeypatch.setattr(identite, "catalogue_deezer", catalogue)
    monkeypatch.setattr(identite, "proposer_formations", mb)
    monkeypatch.setattr(identite, "_passage", passage)
    monkeypatch.setattr(
        identite, "_artiste_spotify", lambda *a: appels.append("spotify") or "mémorisée"
    )
    monkeypatch.setattr(identite, "_nature_des_disques", lambda *a: appels.append("nature"))
    monkeypatch.setattr(
        identite, "verifier_apple_music", lambda *a, **k: appels.append("apple") or (0, 0)
    )
    monkeypatch.setattr(
        "src.utils.update_kworb.relier_ids_kworb",
        lambda artist, dm: appels.append("kworb")
        or {"ids_poses": 0, "editions": 0, "lignes": 0, "page": True},
    )
    return appels


def test_l_ordre_des_couches_est_celui_de_la_preuve(espions):
    rt = _runtime([_t(1), _t(2)])
    bilan = identite.run(rt, _artist(rt), identite.OptionsIdentite(), Hooks())
    # 1c avant Kworb (il lui faut l'ID d'artiste), Kworb avant le scraper (②).
    assert espions == [
        "deezer",
        "musicbrainz",
        "passage:deezer",
        "apple",
        "spotify",
        "kworb",
        "passage:spotify_id",
        "nature",
    ]
    assert bilan.complete


class TestPasseDArtiste:
    """`--fiches` ne relit pas l'artiste moins de 7 jours après une passe complète
    (décision utilisateur 2026-12-25)."""

    PAR_FICHE = ["passage:deezer", "apple", "spotify", "passage:spotify_id"]

    def _run(self, rt, espions, **options):
        espions.clear()
        return identite.run(rt, _artist(rt), identite.OptionsIdentite(**options), Hooks())

    def test_les_couches_par_fiche_seules(self, espions):
        rt = _runtime([_t(1), _t(2)])
        fiches = frozenset({1})
        self._run(rt, espions, track_ids=fiches)
        assert "deezer" in espions and "kworb" in espions  # aucune passe connue : tout
        bilan = self._run(rt, espions, track_ids=fiches)
        assert espions == self.PAR_FICHE and bilan.complete
        assert "non relue" in bilan.artistes["passe d'artiste"]

    @pytest.mark.parametrize(
        "options", [{}, {"force": True}, {"sans_delais": True}, {"deezer_id": 7}]
    )
    def test_une_demande_expresse_relit_l_artiste(self, espions, options):
        rt = _runtime([_t(1)])
        self._run(rt, espions)
        self._run(rt, espions, **({"track_ids": frozenset({1})} if options else {}), **options)
        assert "deezer" in espions and "musicbrainz" in espions

    def test_une_passe_partielle_ne_compte_pas(self, espions, passes):
        rt = _runtime([_t(1)])
        self._run(rt, espions, kworb=False)
        assert passes == {}
        self._run(rt, espions, track_ids=frozenset({1}))
        assert "deezer" in espions and "Isha" in passes

    def test_la_passe_vit_en_base_et_vieillit(self, data_manager):
        assert derniere_passe(data_manager, "Isha") is None
        noter_passe(data_manager, "Isha")
        noter_passe(data_manager, "Isha")
        assert derniere_passe(data_manager, "Isha") is not None
        assert derniere_passe(data_manager, "Josman") is None
        vieille = datetime.now() - timedelta(days=PASSE_ARTISTE_JOURS, minutes=1)
        with data_manager.engine.begin() as conn:
            conn.execute(update(regles_appliquees).values(applique_le=vieille))
        assert derniere_passe(data_manager, "Isha") is None


def test_une_couche_en_panne_rend_incomplet_sans_arreter_les_suivantes(espions, monkeypatch):
    def en_panne(*a, **k):
        espions.append("deezer")
        return identite.CatalogueDeezer(motif="Deezer injoignable (timeout)", panne=True)

    monkeypatch.setattr(identite, "catalogue_deezer", en_panne)
    rt = _runtime([_t(1)])
    bilan = identite.run(rt, _artist(rt), identite.OptionsIdentite(), Hooks())
    assert not bilan.complete and "Deezer" in bilan.motif
    assert espions[-1] == "nature" and "passage:spotify_id" in espions
    assert bilan.artistes["deezer"].startswith("panne")


def test_mb_qui_leve_est_une_panne_dite(espions, monkeypatch):
    def sature(*a):
        raise RuntimeError("MusicBrainz saturé")

    monkeypatch.setattr(identite, "proposer_formations", sature)
    rt = _runtime([_t(1)])
    bilan = identite.run(rt, _artist(rt), identite.OptionsIdentite(), Hooks())
    assert not bilan.complete and "saturé" in bilan.artistes["musicbrainz"]


def test_une_ambiguite_est_un_resultat_complet(espions, monkeypatch):
    monkeypatch.setattr(
        identite,
        "catalogue_deezer",
        lambda *a, **k: identite.CatalogueDeezer(motif="artiste Deezer ambigu"),
    )
    rt = _runtime([_t(1)])
    bilan = identite.run(rt, _artist(rt), identite.OptionsIdentite(), Hooks())
    assert bilan.complete and bilan.artistes["deezer"].startswith("ambiguë")


def test_arret_demande_entre_deux_couches(espions):
    rt = _runtime([_t(1)])
    arrets = iter([False, True])
    hooks = Hooks(should_stop=lambda: next(arrets, True))
    bilan = identite.run(rt, _artist(rt), identite.OptionsIdentite(), hooks)
    assert espions == ["deezer"] and not bilan.complete
    assert "MusicBrainz" in bilan.motif


def test_l_id_spotify_est_juge_avec_la_duree_deezer(monkeypatch):
    """3a entièrement AVANT 3b, et 3b reçoit les fiches RELUES après 3a."""
    rt = _runtime([_t(1), _t(2)])
    vus = {}

    def passage(runtime, artist, tracks, source, hooks, tache):
        if source == "deezer":
            for t in tracks:  # le provider déclare sa durée, en base
                stocke = rt.data_manager.stock[t.id]
                stocke.duration = 200
                stocke.durations_observees = {"deezer": 200}
        else:
            vus.update({t.id: dict(t.durations_observees) for t in tracks})
            for t in tracks:
                rt.data_manager.stock[t.id].spotify_id = f"sp{t.id}"
        return SimpleNamespace(traites=len(tracks), complete=True, motif="")

    monkeypatch.setattr(identite, "_passage", passage)
    options = identite.OptionsIdentite(
        deezer=True, musicbrainz=False, spotify_artiste=False, nature_disques=False
    )
    monkeypatch.setattr(identite, "catalogue_deezer", lambda *a, **k: identite.CatalogueDeezer())
    bilan = identite.run(rt, _artist(rt), options, Hooks())
    assert vus == {1: {"deezer": 200}, 2: {"deezer": 200}}
    assert bilan.spotify_sans_duree == 0
    assert bilan.avant["spotify_id"] == 0 and bilan.apres["spotify_id"] == 2


def test_un_id_spotify_sans_duree_independante_est_compte(monkeypatch):
    rt = _runtime([_t(1, durations_observees={"reccobeats": 180})])

    def passage(runtime, artist, tracks, source, hooks, tache):
        if source == "spotify_id":
            rt.data_manager.stock[1].spotify_id = "sp1"
        return SimpleNamespace(traites=len(tracks), complete=True, motif="")

    monkeypatch.setattr(identite, "_passage", passage)
    options = identite.OptionsIdentite(
        deezer=False, musicbrainz=False, spotify_artiste=False, nature_disques=False
    )
    bilan = identite.run(rt, _artist(rt), options, Hooks())
    assert bilan.spotify_sans_duree == 1


def test_selection_manquants_et_force(monkeypatch):
    lie = _t(1, deezer_id=5, spotify_id="sp")
    maintenant = datetime.now().isoformat(timespec="seconds")
    date = _t(2, deezer_id=6, spotify_id_checked_at=maintenant)  # « pas sur Spotify »
    vierge = _t(3)
    rt = _runtime([lie, date, vierge])
    recus = {}

    def passage(runtime, artist, tracks, source, hooks, tache):
        recus.setdefault(source, []).append(sorted(t.id for t in tracks))
        return SimpleNamespace(traites=len(tracks), complete=True, motif="")

    monkeypatch.setattr(identite, "_passage", passage)
    monkeypatch.setattr(identite, "catalogue_deezer", lambda *a, **k: identite.CatalogueDeezer())
    base = dict(musicbrainz=False, spotify_artiste=False, nature_disques=False)
    identite.run(rt, _artist(rt), identite.OptionsIdentite(**base), Hooks())
    assert recus == {"deezer": [[3]], "spotify_id": [[3]]}
    recus.clear()
    identite.run(rt, _artist(rt), identite.OptionsIdentite(force=True, **base), Hooks())
    # Forcer REDEMANDE : tout pour Deezer (lu par id), les sans-ID datés pour
    # Spotify — jamais une fiche qui a déjà son ID (on ne remplace pas).
    assert recus == {"deezer": [[1, 2, 3]], "spotify_id": [[2, 3]]}


def test_une_fiche_qui_ne_cherche_plus_solde_son_echec_spotify(monkeypatch):
    """2026-11-07 : 6 fiches de Kaaris en échec `spotify_embed` (coupure DNS)
    avaient trouvé leur ID ensuite ; l'étape ne les cherchait plus, l'échec
    restait à vie. Seule l'identité est soldée (l'embed sert aussi les streams)."""
    from src.observability import source_usage

    lie = _t(1, deezer_id=5, spotify_id="sp")
    maintenant = datetime.now().isoformat(timespec="seconds")
    date = _t(2, deezer_id=6, spotify_id_checked_at=maintenant)  # « pas sur Spotify »
    vierge = _t(3)
    rt = _runtime([lie, date, vierge])
    soldes = []
    monkeypatch.setattr(
        source_usage, "sans_besoin", lambda s, t, flux=None: soldes.append((s, t, flux))
    )
    monkeypatch.setattr(
        identite,
        "_passage",
        lambda *a: SimpleNamespace(traites=1, complete=True, motif=""),
    )
    monkeypatch.setattr(identite, "catalogue_deezer", lambda *a, **k: identite.CatalogueDeezer())
    base = dict(musicbrainz=False, spotify_artiste=False, nature_disques=False)
    identite.run(rt, _artist(rt), identite.OptionsIdentite(**base), Hooks())
    assert sorted(soldes) == [
        ("spotify_embed", 1, ("identite",)),
        ("spotify_embed", 2, ("identite",)),
    ]


def test_predicats_manque():
    assert est_manquant(_t(1), Manque.IDENTITE_DEEZER)
    assert not est_manquant(_t(1, deezer_id=3), Manque.IDENTITE_DEEZER)
    date = _t(2, spotify_id_checked_at=datetime.now().isoformat(timespec="seconds"))
    assert not est_manquant(date, Manque.IDENTITE_SPOTIFY)
    assert est_manquant(date, Manque.IDENTITE_SPOTIFY_FORCE)
    assert not est_manquant(_t(3, spotify_id="x"), Manque.IDENTITE_SPOTIFY_FORCE)


class TestConstatQuiExpire:
    """Décision utilisateur 2026-10-12 : « pas sur la plateforme » n'est jamais
    définitif — 30 j si la sortie a moins d'un an, 180 j sinon."""

    _AUJ = datetime(2026, 10, 12)

    @pytest.mark.parametrize(
        ("vu", "sortie", "a_redemander"),
        [
            (None, None, True),  # jamais constaté
            ("2026-09-20T10:00:00", "2026-06-01", False),  # sortie récente, 22 j
            ("2026-09-01T10:00:00", "2026-06-01", True),  # sortie récente, 41 j
            ("2026-09-01T10:00:00", "2015-03-02", False),  # ancienne, 41 j
            ("2026-03-01 10:00:00.5", "2015-03-02", True),  # ancienne, > 180 j
            ("2026-09-01T10:00:00", None, False),  # date inconnue : 180 j
            ("illisible", None, True),
        ],
    )
    def test_delais(self, vu, sortie, a_redemander):
        assert constat_perime(vu, sortie, self._AUJ) is a_redemander

    def test_sortie_en_objet_datetime(self):
        assert constat_perime("2026-09-01", datetime(2026, 6, 1), self._AUJ)

    def test_est_manquant_suit_l_expiration(self):
        vieux = _t(4, spotify_id_checked_at="2020-01-01T00:00:00")
        assert est_manquant(vieux, Manque.IDENTITE_SPOTIFY)


class TestArtisteSpotify:
    def _run(self, monkeypatch, artist_sid=None, vote="VOTE", methode="vote", **opts):
        rt = _runtime([])
        artist = _artist(rt)
        artist.spotify_id = artist_sid

        def _vote(a, dm, detail=None):
            (detail if detail is not None else {}).update(methode=methode, voix=4, total=5)
            return vote

        monkeypatch.setattr("src.utils.update_kworb._vote_artist_spotify_id", _vote)
        etat = identite._artiste_spotify(rt, artist, identite.OptionsIdentite(**opts), Hooks())
        return etat, rt.data_manager.spotify_artiste

    def test_force_manuel(self, monkeypatch):
        etat, ecrits = self._run(monkeypatch, spotify_id="MAIN")
        assert etat.startswith("forcée") and ecrits == ["MAIN"]

    def test_memorise_non_redemande(self, monkeypatch):
        etat, ecrits = self._run(monkeypatch, artist_sid="OLD")
        assert etat.startswith("mémorisée") and ecrits == []

    def test_forcer_ne_remplace_pas_un_desaccord(self, monkeypatch):
        etat, ecrits = self._run(monkeypatch, artist_sid="OLD", force=True)
        assert "non appliqué" in etat and ecrits == []

    def test_vote(self, monkeypatch):
        etat, ecrits = self._run(monkeypatch)
        assert etat == "votée (VOTE, 4/5 voix)" and ecrits == ["VOTE"]

    def test_le_repli_par_nom_est_dit(self, monkeypatch):
        """Faute de voix, le vote cherche par NOM (homonymes) : le bilan le dit."""
        etat, ecrits = self._run(monkeypatch, methode="nom")
        assert "cherchée par NOM" in etat and "à vérifier" in etat and ecrits == ["VOTE"]


class TestRattrapageDiscogs:
    def test_rien_si_memorisee(self):
        rt = _runtime([_t(1, discogs_id=9)])
        a = _artist(rt)
        a.discogs_id = 4
        assert identite.rattraper_discogs(rt, a) is None

    def test_rien_sans_disque_non_feat(self, monkeypatch):
        rt = _runtime([_t(1, discogs_id=9, is_featuring=True)])
        monkeypatch.setattr(identite, "proposer_formations", pytest.fail)
        assert identite.rattraper_discogs(rt, _artist(rt)) is None

    def test_retente_quand_des_disques_ont_ete_lus(self, monkeypatch):
        rt = _runtime([_t(1, discogs_id=9)])
        monkeypatch.setattr(
            identite, "proposer_formations", lambda rt, a: identite.PropositionsIdentite()
        )
        assert identite.rattraper_discogs(rt, _artist(rt)) is not None


def test_les_passages_nomment_leur_source_et_rien_d_autre(monkeypatch):
    """Le VRAI `_passage` (jamais simulé ici) : le 2026-09-28 il passait encore
    deux options retirées à `OptionsEnrich` — TypeError en réel, invisible tant
    que les tests le remplaçaient."""
    from src.services import enrichissement

    vus = []
    monkeypatch.setattr(
        enrichissement, "run", lambda rt, a, t, o, h, tache: vus.append((o, tache)) or "b"
    )
    assert identite._passage(None, None, [], "deezer", Hooks(), "Deezer par morceau") == "b"
    identite._passage(None, None, [], "spotify_id", Hooks(), "Spotify par morceau")
    assert [o.sources for o, _ in vus] == [("deezer",), ("spotify_id",)]
    assert [t for _, t in vus] == ["Deezer par morceau", "Spotify par morceau"]
    rt = SimpleNamespace(data_enricher=SimpleNamespace(get_available_sources=lambda: []))
    assert enrichissement.sources_effectives(rt, vus[0][0]) == ["deezer"]


def test_resume_dit_l_essentiel(espions):
    rt = _runtime([_t(1)])
    a = _artist(rt)
    bilan = identite.run(rt, a, identite.OptionsIdentite(), Hooks())
    texte = identite.resume(bilan, a)
    assert "Identité — Isha" in texte and "deezer : résolue (1236609)" in texte


def test_nature_des_disques_nourrie_par_le_catalogue_et_les_hits(monkeypatch):
    """Catalogue d'abord (zéro requête), puis les hits TRANSITOIRES de 3a,
    rendus aux fiches relues."""
    import asyncio

    from src.services.ecarts_deezer import AlbumDeezer, BilanEcarts

    ecrits, fiches_demandees = [], []

    class _Client:
        async def get_album_async(self, http, album_id):
            fiches_demandees.append(album_id)
            return {"id": album_id, "title": "Autre", "record_type": "album", "nb_tracks": 12}

    rt = _runtime([_t(1, album="LVA"), _t(2, album="LVA"), _t(3, album="Autre")])
    rt.data_enricher = SimpleNamespace(deezer_client=_Client(), http=None)
    rt.data_manager.set_album_record_type = lambda aid, title, r, deezer_album_id: (
        ecrits.append((title, r, deezer_album_id)) or True
    )
    monkeypatch.setattr("src.concurrency.async_loop.run_sync", asyncio.run)
    ecarts = BilanEcarts(deezer_id=7)
    ecarts.albums = [AlbumDeezer(id=10, title="LVA", record_type="ep", artist_id=7, nb_tracks=10)]
    bilan = identite.BilanIdentite(catalogue=identite.CatalogueDeezer(deezer_id=7, ecarts=ecarts))

    identite._nature_des_disques(
        rt, _artist(rt), identite.OptionsIdentite(), bilan, hits_albums={3: 99}
    )
    assert sorted(ecrits) == [("Autre", "album", 99), ("LVA", "ep", 10)]
    assert fiches_demandees == [99]  # seul l'album hors catalogue coûte une requête
    assert bilan.types_albums == 2 and bilan.complete


def test_flux_identite_ventile_a_part():
    from src.observability.registry import Flow

    assert Flow.IDENTITY == "identite"


# ── 1b porté depuis `test_services_enrichissement.TestFinDeRun` (2026-09-28) ──
# La fin de run MusicBrainz d'Enrich est devenue la couche 1b : ses tests
# suivent la voie survivante, avec les VRAIS `chercher_formations` et
# `liens_a_proposer` (seuls les clients réseau sont simulés).


class _DMFormations:
    def __init__(self):
        self.proposes = []

    def get_artist_tracks(self, artist_id):
        return [Track(title="x", album="Album A")]

    def get_albums_for_artist(self, artist_id):
        return []

    def get_artist_relations(self, artist_id, status="confirmed"):
        return []

    def record_artist_spotify_ids(self, artist_id, ids, source):
        return len(ids)

    def nature_connue_pour(self, nom):
        return None

    def propose_artist_relations(self, artist_id, relations, status="proposed"):
        self.proposes.append((status, [r.related_name for r in relations]))
        return len(relations)


def _rt_formations(monkeypatch, mb):
    import src.api.discogs_api as dg_mod
    import src.api.musicbrainz_api as mb_mod

    class _Dg:
        def candidats_artiste(self, nom):
            return []

        def artistes_du_disque(self, release_id):
            return None

        def get_artist_groups(self, nom, attendues=None, artist_id=None):
            return {"proposees": [], "confirmees": set(), "candidats": 0}

    monkeypatch.setattr(mb_mod, "MusicBrainzAPI", lambda: mb)
    monkeypatch.setattr(dg_mod, "DiscogsClient", lambda token: _Dg())
    monkeypatch.setattr(dg_mod, "token_discogs", lambda: "t")
    return SimpleNamespace(data_manager=_DMFormations())


def _artiste_formations():
    a = Artist(name="A")
    a.id = 1
    a.tracks = [Track(title="a", album="Album A")]
    return a


def test_formations_et_alias_proposes_jamais_confirmes(monkeypatch):
    from src.api.musicbrainz_api import AliasArtiste, RelationGroupe

    class _MB:
        def resoudre_artiste(self, nom, nos_albums, **preuves):
            return SimpleNamespace(
                mbid="mb-1",
                relations=[RelationGroupe("member_of", "Panama Bende", "mb-pb", "Group")],
                aliases=[AliasArtiste("Psmaker", "Artist name"), AliasArtiste("M.", "Legal name")],
                desambiguation="Belgian rapper",
                type="Person",
                discogs_ids=[],
                spotify_ids=[],
            )

    rt = _rt_formations(monkeypatch, _MB())
    res = identite.proposer_formations(rt, _artiste_formations())
    assert rt.data_manager.proposes == [
        ("proposed", ["Panama Bende"]),
        ("proposed", ["Psmaker"]),
        ("info", ["M."]),
    ]
    assert (res.formations, res.alias, res.infos) == (1, 1, 1)
    assert res.identite_mb == "MusicBrainz : Belgian rapper"
    texte = identite.resume(identite.BilanIdentite(propositions=res), _artiste_formations())
    assert "1 formation(s), 1 alias (1 pour info)" in texte and "Groupes" in texte


def test_saturation_musicbrainz_est_une_panne(monkeypatch):
    class _MB:
        def resoudre_artiste(self, nom, nos_albums, **preuves):
            raise RuntimeError("503 saturé")

    rt = _rt_formations(monkeypatch, _MB())
    with pytest.raises(RuntimeError, match="503"):
        identite.proposer_formations(rt, _artiste_formations())
    assert rt.data_manager.proposes == []


# ── 1a + 2a portés depuis `test_services_discographie.TestCompleterParDeezer` ──


class TestCatalogueDeezer:
    """Artiste Deezer puis catalogue : liens prouvés écrits AVANT les
    signalements, écarts par le hook, ambiguïté remontée sans bloquer, panne
    DITE (jamais levée)."""

    def _run(self, monkeypatch, *, identite_rendue=None, detection=None, client=True):
        rt = SimpleNamespace(
            data_manager=object(),
            genius_api=None,
            data_enricher=SimpleNamespace(deezer_client=object() if client else None, http=None),
        )
        recus, appels = [], []

        async def _resoudre(*a, **k):
            appels.append("identite")
            if isinstance(identite_rendue, Exception):
                raise identite_rendue
            return identite_rendue or 1236609

        def _detecter(runtime, artist, **kw):
            appels.append("detection")
            if isinstance(detection, Exception):
                raise detection
            return detection

        def _rattacher(dm, artist, bilan, **kw):
            appels.append("rattachement")
            liens = [e for e in bilan.ecarts if e.nature == "link"]
            bilan.ecarts = [e for e in bilan.ecarts if e.nature != "link"]
            bilan.rattachements_auto += len(liens)

        import asyncio

        monkeypatch.setattr("src.services.deezer_identite.resoudre_async", _resoudre)
        monkeypatch.setattr("src.concurrency.async_loop.run_sync", asyncio.run)
        monkeypatch.setattr("src.services.ecarts_deezer.detecter", _detecter)
        monkeypatch.setattr("src.services.ecarts_deezer.rattacher_liens_confirmes", _rattacher)
        monkeypatch.setattr(
            "src.services.ecarts_deezer.relire_contributeurs",
            lambda _dm, _artist: appels.append("relecture"),
        )
        monkeypatch.setattr(
            "src.services.ecarts_deezer.enregistrer_signalements",
            lambda *a, **k: appels.append("signalements"),
        )
        a = Artist(name="A")
        a.id = 1
        res = identite.catalogue_deezer(rt, a, Hooks(confirmer_ecarts=recus.append))
        return res, recus, appels

    def test_liens_ecrits_avant_les_signalements_et_ecarts_par_le_hook(self, monkeypatch):
        from src.services import ecarts_deezer as ed

        b = ed.BilanEcarts(deezer_id=1236609)
        b.ecarts = [SimpleNamespace(nature="link"), SimpleNamespace(nature="absent", coche=True)]
        res, recus, appels = self._run(monkeypatch, detection=b)
        assert appels == ["identite", "detection", "rattachement", "signalements", "relecture"]
        assert recus == [b] and b.rattachements_auto == 1 and not res.panne
        assert res.deezer_id == 1236609

    def test_artiste_ambigu_remonte_les_candidats_sans_panne(self, monkeypatch):
        from src.services.deezer_identite import ArtisteDeezerAmbigu, CandidatDeezer

        exc = ArtisteDeezerAmbigu("A", [CandidatDeezer(1, "A"), CandidatDeezer(2, "A")])
        res, recus, appels = self._run(monkeypatch, identite_rendue=exc)
        assert not res.panne and res.deezer_id is None and "ambigu" in res.motif
        assert [c.id for c in recus[0].ambigu] == [1, 2] and "detection" not in appels

    def test_pas_sur_deezer_est_un_constat_sans_ambiguite_ni_panne(self, monkeypatch):
        from src.services.deezer_identite import ArtistePasSurDeezer

        exc = ArtistePasSurDeezer("A", {392414})
        res, recus, appels = self._run(monkeypatch, identite_rendue=exc)
        assert res.absent and not res.panne and res.deezer_id is None
        assert "pas sur Deezer" in res.motif and "392414" in res.motif
        assert recus == [] and "detection" not in appels
        # Les signalements du profil refusé sont remplacés par une détection vide.
        assert appels == ["identite", "signalements"]

    def test_pas_sur_deezer_vide_les_signalements_deezer(self):
        from src.services import ecarts_deezer as ed

        remplaces = {}
        dm = SimpleNamespace(
            remplacer_signalements=lambda aid, code, cas: len(remplaces.setdefault(code, cas))
        )
        a = Artist(name="La Confrérie")
        a.id = 75
        ed.enregistrer_signalements(dm, a, ed.BilanEcarts(complete=True))
        assert remplaces and all(cas == [] for cas in remplaces.values())
        assert "deezer_album_absent" in remplaces

    def test_deezer_en_panne_est_dit_jamais_leve(self, monkeypatch):
        res, recus, _ = self._run(monkeypatch, detection=RuntimeError("timeout"))
        assert res.panne and "timeout" in res.motif and recus == []

    def test_sans_client_rien_n_est_appele(self, monkeypatch):
        res, recus, appels = self._run(monkeypatch, client=False)
        assert res.panne and appels == [] and "indisponible" in res.motif


def test_couche_kworb_compte_et_panne_dite(espions, monkeypatch):
    rt = _runtime([_t(1)])
    monkeypatch.setattr(
        "src.utils.update_kworb.relier_ids_kworb",
        lambda artist, dm: {"ids_poses": 3, "editions": 1, "lignes": 9, "page": True},
    )
    a = _artist(rt)
    bilan = identite.run(rt, a, identite.OptionsIdentite(), Hooks())
    assert (bilan.kworb_ids, bilan.kworb_editions) == (3, 1)
    assert "Kworb : 3 ID Spotify posé(s), 1 édition(s)" in identite.resume(bilan, a)

    def casse(artist, dm):
        raise RuntimeError("kworb.net injoignable")

    monkeypatch.setattr("src.utils.update_kworb.relier_ids_kworb", casse)
    bilan = identite.run(rt, _artist(rt), identite.OptionsIdentite(), Hooks())
    assert not bilan.complete and "injoignable" in bilan.artistes["kworb"]
    assert espions[-2:] == ["passage:spotify_id", "nature"]  # les suivantes tournent


class TestAppleMusic:
    """3c (lot B6) : Genius PROPOSE, iTunes vérifie, seul un ID concordant est écrit."""

    class _DMApple:
        def __init__(self, obs):
            self.obs, self.ecrits, self.durees, self.parutions = obs, {}, {}, {}

        def get_artist_observations(self, artist_id):
            return self.obs

        def record_apple_music(self, tid, am):
            self.ecrits[tid] = am

        def record_duration_observation(self, tid, secondes, source):
            self.durees[tid] = (secondes, source)

        def record_release_observations(self, tid, observations):
            self.parutions[tid] = observations

        def track_ids_avec_parution(self, artist_id, source):
            return set()

    class _Client:
        def __init__(self, fiches):
            self.fiches, self.demandes = fiches, None

        def lookup(self, ids):
            self.demandes = set(ids)
            return {i: f for i, f in self.fiches.items() if i in self.demandes}

    def _cas(self):
        from src.enrichment.observation import Observation
        from src.models import Artist

        artist = Artist(name="Kanye West")
        artist.id = 1
        bon = Track(title="Stronger", artist=artist)
        faux = Track(title="Gold Digger", artist=artist)
        deja = Track(title="Heartless", artist=artist)
        bon.id, faux.id, deja.id = 1, 2, 3
        deja.apple_music_checked_at = datetime.now().isoformat(timespec="seconds")
        artist.tracks = [bon, faux, deja]
        obs = {
            t.id: [Observation("apple_music_id_propose", am, "genius")]
            for t, am in ((bon, "11"), (faux, "22"), (deja, "33"))
        }
        client = self._Client(
            {
                "11": {
                    "artistName": "Kanye West",
                    "trackName": "Stronger",
                    "trackTimeMillis": 311000,
                    "trackId": 11,
                    "collectionId": 900,
                    "collectionName": "Graduation",
                    "releaseDate": "2007-09-11T07:00:00Z",
                    "trackNumber": 3,
                    "discNumber": 1,
                },
                "22": {"artistName": "Beau Monga", "trackName": "Gold Digger"},
            }
        )
        return artist, self._DMApple(obs), client

    def test_verifie_ecrit_le_bon_date_le_faux(self):
        artist, dm, client = self._cas()
        rt = SimpleNamespace(data_manager=dm)
        assert identite.verifier_apple_music(rt, artist, client=client) == (1, 1)
        assert dm.ecrits == {1: "11", 2: None}
        assert dm.durees == {1: (311, "apple_music")}
        # La parution iTunes et la PLACE de la piste, pour l'ID vérifié seul.
        (parution,) = dm.parutions[1]
        assert (parution.title, parution.source, parution.external_release_id) == (
            "Graduation",
            "apple_music",
            900,
        )
        assert (parution.disc_number, parution.track_number) == (1, 3)
        # La date de la piste n'est pas celle de l'album (2026-12-22).
        assert parution.release_date is None
        assert list(dm.parutions) == [1]
        # Déjà vérifié : pas redemandé, sauf à forcer.
        assert client.demandes == {"11", "22"}
        identite.verifier_apple_music(rt, artist, client=client, force=True)
        assert "33" in client.demandes

    def test_un_id_deja_verifie_recoit_sa_parution_sans_etre_rejuge(self):
        """Les ID posés avant 2026-10-14 n'ont pas de parution iTunes : relus
        dans le même lot, ils la reçoivent ; l'ID et la date ne bougent pas."""
        from src.models import Artist

        artist = Artist(name="Kanye West")
        artist.id = 1
        t = Track(title="Stronger", artist=artist)
        t.id, t.apple_music_id = 1, "11"
        artist.tracks = [t]
        dm = self._DMApple({})
        client = self._Client(
            {
                "11": {
                    "artistName": "Kanye West",
                    "trackName": "Stronger",
                    "collectionId": 900,
                    "collectionName": "Graduation",
                    "trackNumber": 3,
                    "discNumber": 1,
                }
            }
        )
        rt = SimpleNamespace(data_manager=dm)
        assert identite.verifier_apple_music(rt, artist, client=client) == (0, 0)
        assert dm.parutions[1][0].track_number == 3
        assert dm.ecrits == {} and dm.durees == {}

    def test_une_fiche_inedite_ne_recoit_pas_l_id_du_titre_sorti(self):
        """Booba, 2026-10-10 : la page de « Cavaliero (Feat. Koba LaD) » (première
        version, jamais sortie) déclarait l'ID Apple du « CAVALIERO » sorti."""
        from src.enrichment.observation import Observation
        from src.models import Artist

        artist = Artist(name="Booba")
        artist.id = 1
        sorti = Track(title="CAVALIERO", artist=artist)
        inedit = Track(title="Cavaliero (Feat. Koba LaD)", artist=artist)
        sorti.id, inedit.id = 1, 2
        inedit.unreleased = 1
        artist.tracks = [sorti, inedit]
        obs = {
            t.id: [Observation("apple_music_id_propose", "15", "genius")] for t in (sorti, inedit)
        }
        client = self._Client({"15": {"artistName": "Booba", "trackName": "CAVALIERO"}})
        dm = self._DMApple(obs)
        rt = SimpleNamespace(data_manager=dm)
        identite.verifier_apple_music(rt, artist, client=client)
        assert dm.ecrits == {1: "15", 2: None}

    def test_un_id_apple_refuse_n_est_pas_repose(self, monkeypatch):
        """2026-11-09 : « Lollipop (French Remix) » de Booba portait la piste de
        « Tha Carter III ». Retiré, l'ID reste proposé par Genius et la fiche
        iTunes concorde : seul le refus (nature `id_apple`) l'empêche de revenir
        quand la date de vérification expire."""
        artist, dm, client = self._cas()
        monkeypatch.setattr(
            "src.utils.corrections_fiches.apple_refuses",
            lambda track: {"11"} if track.title == "Stronger" else set(),
        )
        rt = SimpleNamespace(data_manager=dm)
        assert identite.verifier_apple_music(rt, artist, client=client) == (0, 2)
        assert dm.ecrits == {1: None, 2: None}
        assert dm.durees == {} and dm.parutions == {}


class TestIsrcVersSpotify:
    """3d (lot B2) : l'ISRC désigne l'enregistrement, ReccoBeats ses pressings."""

    def test_premier_id_qui_passe_le_gate(self, monkeypatch):
        from src.models import Artist

        artist = Artist(name="Isha")
        a, b, deja = (Track(title=t, artist=artist) for t in ("Durag", "Idole", "Frr"))
        a.id, b.id, deja.id = 1, 2, 3
        a.isrc, b.isrc, deja.isrc = "fr1", "FR2", "FR3"
        deja.spotify_id = "X"
        artist.tracks = [a, b, deja]
        ecrits = []
        dm = SimpleNamespace(
            update_track_spotify_id=lambda tid, sid, source: ecrits.append((tid, sid, source))
            or True
        )
        client = SimpleNamespace(
            spotify_ids_par_isrc=lambda isrcs: {"FR1": ["faux", "bon"], "FR2": ["autre"]}
        )
        monkeypatch.setattr(
            "src.utils.spotify_identity.valider_par_isrc",
            lambda t, sid, lire_identite=None: sid == "bon",
        )
        n = identite.relier_par_isrc(SimpleNamespace(data_manager=dm), artist, client=client)
        assert n == 1 and ecrits == [(1, "bon", "reccobeats_isrc")]

    @pytest.mark.parametrize(
        ("titre_spotify", "duree", "artiste", "pose"),
        [
            ("Knock Tha Hustle - Remix", 250, "Cozz", True),  # 7 s, même titre
            ("Knock Tha Hustle - Remix", 253, "Cozz", True),  # la borne, 10 s
            ("Knock Tha Hustle - Remix", 254, "Cozz", False),
            ("Knock Tha Hustle", 250, "Cozz", False),  # une autre version
            ("Life Is But a Dream", 250, "Cozz", False),  # ISRC d'un autre morceau
            ("Knock Tha Hustle - Remix", 250, "Un autre", False),
        ],
    )
    def test_meme_isrc_l_ecart_de_duree_va_jusqu_a_dix_secondes(
        self, titre_spotify, duree, artiste, pose
    ):
        """Cozz « Knock tha Hustle (Remix) » : 243 s chez Deezer, 250 s chez
        Spotify, un seul ISRC (décision utilisateur 2026-12-24)."""
        from src.models import Artist
        from src.utils.spotify_identity import valider_par_isrc

        t = Track(title="Knock tha Hustle (Remix)", artist=Artist(name="Cozz"), duration=243)
        lus = []

        def lire(sid):
            lus.append(sid)
            return {"name": titre_spotify, "artists": [artiste], "duration": duree}

        assert valider_par_isrc(t, "3b5YHReWhnrlfHS7nk7YeQ", lire) is pose
        assert len(lus) == 1

    @pytest.mark.parametrize(
        ("titre", "servi", "duree", "pose"),
        [
            ("Broken (Acoustic)", "Broken", 287, True),
            ("Aquemini (Version Big Boi & Dre Present...OutKast)", "Aquemini", 285, True),
            ("Broken (Acoustic)", "Broken", 290, False),  # au-delà de 2 s : l'original ?
            ("Broken (Acoustic)", "Broken - Live", 287, False),  # une autre version nommée
            ("Broken (Acoustic)", "Autre titre", 287, False),
            ("Broken", "Broken - Instrumental", 287, False),  # la fiche ne dit pas la version
        ],
    )
    def test_spotify_omet_la_version_que_l_isrc_designe(self, titre, servi, duree, pose):
        """131 fiches (décision utilisateur 2026-12-24)."""
        from src.models import Artist
        from src.models.track import TrackSpotifyId
        from src.utils.spotify_identity import prouve_par_isrc, valider_identite, valider_par_isrc

        t = Track(title=titre, artist=Artist(name="Everlast"), duration=287)
        lire = lambda _s: {"name": servi, "artists": ["Everlast"], "duration": duree}  # noqa: E731
        assert valider_par_isrc(t, "ID", lire) is pose
        assert not valider_identite(t, "ID", lire)  # hors de l'ISRC, le gate ne change pas
        if pose:
            t.spotify_id_entries = [TrackSpotifyId(spotify_id="ID", source="genius_media")]
            assert not prouve_par_isrc(t, "ID", servi)
            t.spotify_id_entries[0].source = "reccobeats_isrc"
            assert prouve_par_isrc(t, "ID", servi)

    @pytest.mark.parametrize(
        ("groupes", "duree", "pose"),
        [(("IAM",), 283, True), (("IAM",), 290, False), ((), 283, False)],
    )
    def test_un_groupe_confirme_vaut_l_artiste_par_l_isrc(self, groupes, duree, pose):
        """Akhenaton « Entre la pierre et la plume », créditée à IAM (2026-12-24)."""
        from src.models import Artist
        from src.utils.spotify_identity import valider_par_isrc

        titre = "Entre la pierre et la plume"
        t = Track(title=titre, artist=Artist(name="Akhenaton"), duration=284)
        t.groupes_artiste = groupes
        servi = {"name": titre, "artists": ["IAM"], "duration": duree}
        assert valider_par_isrc(t, "ID", lambda _s: servi) is pose

    def test_un_id_refuse_le_reste_par_l_isrc(self, monkeypatch):
        from src.models import Artist
        from src.utils import corrections_fiches
        from src.utils.spotify_identity import valider_par_isrc

        t = Track(title="Knock tha Hustle (Remix)", artist=Artist(name="Cozz"), duration=250)
        monkeypatch.setattr(
            corrections_fiches, "ids_refuses", lambda _t: {"3b5YHReWhnrlfHS7nk7YeQ"}
        )
        monkeypatch.setattr(corrections_fiches, "origine_du_refus", lambda *_a: None)
        servi = {"name": "Knock Tha Hustle - Remix", "artists": ["Cozz"], "duration": 250}
        assert not valider_par_isrc(t, "3b5YHReWhnrlfHS7nk7YeQ", lambda _s: servi)


def test_retirer_un_id_apple_emporte_sa_duree(data_manager):
    from sqlalchemy import text

    from src.models import Artist

    a = Artist(name="Booba")
    a.id = data_manager.save_artist(a)
    t = Track(title="Cavaliero (Feat. Koba LaD)", artist=a, genius_id=9067199)
    data_manager.save_track(t)
    data_manager.record_apple_music(t.id, "1501535559")
    data_manager.record_duration_observation(t.id, 139, "apple_music")
    assert data_manager.clear_track_apple_music_id(t.id)
    with data_manager.engine.connect() as conn:
        ligne = conn.execute(
            text(
                "SELECT apple_music_id, duration, apple_music_checked_at FROM tracks WHERE id = :i"
            ),
            {"i": t.id},
        ).one()
    assert ligne[0] is None and ligne[1] is None and ligne[2] is not None


def test_le_refus_d_un_id_apple_vaut_pour_l_enregistrement(data_manager):
    """Le refus se lit chez la ligne sœur (même page Genius), s'oublie pour
    rétablir, et ne vaut pas pour une autre page."""
    from src.models import Artist
    from src.utils.corrections_fiches import (
        apple_refuses,
        memoriser_apple_refuse,
        oublier_apple_refuse,
    )

    booba, wayne = Artist(name="Booba"), Artist(name="Lil Wayne")
    booba.id, wayne.id = data_manager.save_artist(booba), data_manager.save_artist(wayne)
    fiche = Track(title="Lollipop (French Remix)", artist=booba, genius_id=5463611)
    soeur = Track(title="Lollipop (French Remix)", artist=wayne, genius_id=5463611)
    autre = Track(title="Lollipop (Remix)", artist=wayne, genius_id=7)
    for t in (fiche, soeur, autre):
        data_manager.save_track(t)

    memoriser_apple_refuse(fiche, "1440737575")
    assert apple_refuses(fiche) == apple_refuses(soeur) == {"1440737575"}
    assert apple_refuses(autre) == set()
    # L'oubli se fait depuis la ligne qui a posé le refus (`_oublier`).
    assert oublier_apple_refuse(fiche, "1440737575")
    assert apple_refuses(fiche) == apple_refuses(soeur) == set()
