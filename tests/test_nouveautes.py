"""« Y a-t-il des titres que nous n'avons pas ? » — un appel, une fois par jour.

Aucun test ne parle à Genius : le client est un faux qui COMPTE ses appels,
c'est lui qui gèle le plafond journalier.
"""

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
import requests

from src.models import Track
from src.services import nouveautes
from src.utils import nouveautes_cache


@pytest.fixture(autouse=True)
def _cache_isole(tmp_path, monkeypatch):
    """Le cache est un FICHIER : sans redirection, un test écrirait dans
    `data/` réel (défaut mesuré le 2026-09-03 sur les fixtures dataviz). Même
    chose pour `fiches.json` (pages fusionnées), lu par `genius_ids_ecartes`."""
    from src.utils import corrections_fiches

    monkeypatch.setattr(nouveautes_cache, "FICHIER", tmp_path / "nouveautes_cache.json")
    monkeypatch.setattr(corrections_fiches, "charger", lambda: {})


class _Genius:
    def __init__(self, songs=None, erreur=None):
        self._songs = songs if songs is not None else []
        self._erreur = erreur
        self.appels = 0

    def artist_songs(self, artist_id, sort=None, per_page=None, page=None):
        self.appels += 1
        self.demande = {"id": artist_id, "sort": sort, "per_page": per_page, "page": page}
        if self._erreur:
            raise self._erreur
        return {"songs": self._songs}


def _runtime(genius, tracks=(), supprimes=(), editions=()):
    return SimpleNamespace(
        genius_api=SimpleNamespace(genius=genius),
        data_manager=SimpleNamespace(
            discographie_reunie=lambda artist: list(tracks),
            get_artist_edition_genius_ids=lambda aid: set(editions),
            get_artist_relations=lambda aid: [],
        ),
        deleted=SimpleNamespace(load_deleted_ids=lambda nom: set(supprimes)),
    )


def _artist(genius_id=1236609, tracks=None):
    return SimpleNamespace(id=7, name="Isha", genius_id=genius_id, tracks=tracks)


def _song(sid, titre):
    return {"id": sid, "title": titre, "primary_artist": {"name": "ISHA"}}


def test_titres_inconnus_sont_des_nouveautes():
    genius = _Genius([_song(1, "Durag"), _song(2, "Karma"), _song(3, "Inédit")])
    base = [Track(title="X", genius_id=1), Track(title="X", genius_id=2)]
    v = nouveautes.verifier(_runtime(genius, base), _artist())
    assert [n.titre for n in v.nouveautes] == ["Inédit"]
    assert v.concluante and v.nombre == 1 and not v.depuis_le_cache
    # UN appel, page 1, triée par date de sortie.
    assert genius.appels == 1 and genius.demande["page"] == 1
    assert genius.demande["sort"] == "release_date"


def test_ce_que_l_import_ecarte_n_est_pas_une_nouveaute():
    """Django (2026-09-30) : 4 morceaux d'un homonyme, supprimés en juillet, que
    l'import ignore mais que le badge 🆕 reproposait après chaque run Disco."""
    genius = _Genius(
        [
            _song(1, "Migalhas (Ao Vivo)"),  # supprimé par l'utilisateur
            _song(2, "Édition deluxe"),  # édition rattachée à sa fiche
            _song(3, "Interview with Isha"),  # page non musicale
            _song(4, "Vrai inédit"),
        ]
    )
    v = nouveautes.verifier(_runtime(genius, supprimes={1}, editions={2}), _artist())
    assert [n.titre for n in v.nouveautes] == ["Vrai inédit"]


def test_une_page_fusionnee_n_est_pas_une_nouveaute(monkeypatch):
    from src.utils import corrections_fiches

    monkeypatch.setattr(
        corrections_fiches,
        "charger",
        lambda: {"Isha": [{"fiche": {"genius_id": 5}, "fusionner_dans": {"titre": "X"}}]},
    )
    v = nouveautes.verifier(_runtime(_Genius([_song(5, "Doublon")])), _artist())
    assert v.nouveautes == ()


def test_un_morceau_du_groupe_en_base_n_est_pas_une_nouveaute():
    """Shurik'n (2026-11-22) : « Eldorado » d'IAM, en base chez IAM, sortait en
    nouveauté chez son membre — la base se lit par la discographie RÉUNIE."""
    genius = _Genius([_song(5007547, "Eldorado"), _song(9, "Vrai inédit")])
    vus = []

    def reunie(artist):
        vus.append(artist.id)
        return [Track(title="X", genius_id=5007547)]  # ligne d'IAM

    rt = _runtime(genius)
    rt.data_manager.discographie_reunie = reunie
    # Comme `get_artist_by_name` : les seules lignes PROPRES sont chargées.
    propres = [Track(title="X", genius_id=42)]
    v = nouveautes.verifier(rt, _artist(tracks=propres))
    assert [n.titre for n in v.nouveautes] == ["Vrai inédit"]
    assert vus == [7]


def test_rien_a_signaler_rend_une_liste_vide():
    genius = _Genius([_song(1, "Durag")])
    v = nouveautes.verifier(_runtime(genius, [Track(title="X", genius_id=1)]), _artist())
    assert v.nouveautes == () and v.concluante
    assert "Aucun titre" in nouveautes.resume(v, "Isha")


def test_la_discographie_chargee_sert_de_reference():
    """La vérification tombe souvent AVANT le chargement des morceaux ; quand
    ils sont là, on ne relit pas la base pour rien."""
    genius = _Genius([_song(1, "Durag")])
    rt = _runtime(genius, tracks=[])
    v = nouveautes.verifier(rt, _artist(tracks=[Track(title="X", genius_id=1)]))
    assert v.nouveautes == ()


def test_cache_evite_un_second_appel_dans_la_journee():
    genius = _Genius([_song(9, "Nouveau")])
    rt, art = _runtime(genius), _artist()
    premiere = nouveautes.verifier(rt, art)
    seconde = nouveautes.verifier(rt, art)
    assert genius.appels == 1
    assert seconde.depuis_le_cache and seconde.nombre == premiere.nombre == 1
    assert [n.titre for n in seconde.nouveautes] == ["Nouveau"]


def test_force_ignore_le_cache():
    genius = _Genius([_song(9, "Nouveau")])
    rt, art = _runtime(genius), _artist()
    nouveautes.verifier(rt, art)
    nouveautes.verifier(rt, art, force=True)
    assert genius.appels == 2


def test_le_cache_perime_repart_sur_le_reseau():
    genius = _Genius([_song(9, "Nouveau")])
    rt, art = _runtime(genius), _artist()
    nouveautes.verifier(rt, art)
    nouveautes.verifier(rt, art, maintenant=datetime.now() + timedelta(hours=25))
    assert genius.appels == 2


def test_genius_injoignable_ne_ment_pas():
    """Une liste vide AVEC un motif : le badge dit « impossible », pas « 0 »."""
    genius = _Genius(erreur=requests.RequestException("timeout"))
    v = nouveautes.verifier(_runtime(genius), _artist())
    assert v.nouveautes == () and not v.concluante
    assert "injoignable" in v.motif
    assert nouveautes.resume(v).startswith("Vérification impossible")


def test_un_artiste_sans_identifiant_genius_ne_conclut_pas():
    genius = _Genius([_song(1, "X")])
    v = nouveautes.verifier(_runtime(genius), _artist(genius_id=None))
    assert not v.concluante and genius.appels == 0


def test_resume_cite_cinq_titres_et_compte_le_reste():
    genius = _Genius([_song(i, f"T{i}") for i in range(1, 9)])
    v = nouveautes.verifier(_runtime(genius), _artist())
    texte = nouveautes.resume(v, "Isha")
    assert texte.startswith("8 titre(s)") and "et 3 autre(s)" in texte


def test_oublier_retire_l_entree_d_un_artiste():
    """Après un run discographie, le badge ne montre plus ce que le run a
    peut-être récupéré (Travis Scott, 2026-09-24)."""
    nouveautes_cache.ecrire(7, {"verifie_le": "2026-09-24T04:12:12", "nouveautes": []})
    nouveautes_cache.ecrire(8, {"verifie_le": "2026-09-24T04:12:12", "nouveautes": []})
    nouveautes_cache.oublier(7)
    assert nouveautes_cache.lire(7) is None
    assert nouveautes_cache.lire(8) is not None
    nouveautes_cache.oublier(99)  # absent : rien ne casse
