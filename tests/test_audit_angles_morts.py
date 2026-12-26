"""Les familles tirées de ce que l'audit ne voyait pas (revue du 2026-12-25, M)."""

import json
from contextlib import closing
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import text

from src.enrichment.observation import Observation
from src.models import Track
from src.services import audit as au
from src.services.familles_audit import angles_morts as am
from src.services.panneau.modele import RUN
from tests.aide_fiches import artiste_en_base


@pytest.fixture
def isha(data_manager):
    return artiste_en_base(data_manager, "Isha")


def _fiche(dm, artiste, titre, **kw):
    t = Track(title=titre, artist=artiste, **kw)
    t.id = dm.save_track(t)
    return t


def _sql(dm, sql, **params):
    with dm.engine.begin() as conn:
        conn.execute(text(sql), params)


def _cas(dm, famille, *args):
    with closing(au._connexion(dm.db_path)) as c:
        return famille(c, au._pistes(c, None), *args)


def test_un_disque_ne_fait_pas_moins_que_sa_piste(data_manager, isha):
    """Outkast « Ms. Jackson / Sole Sunday » : 41 M pour le disque, 1,77 Md la piste."""
    t = _fiche(data_manager, isha, "Ms. Jackson", genius_id=1)
    for pid, rid, total, scope in ((1, 11, 41, "own"), (2, 12, 1700, "own"), (3, 13, 5, "app")):
        _sql(
            data_manager,
            "INSERT INTO projets (id, artist_id, titre, spotify_streams) VALUES (:p, :a, :t, :n)",
            p=pid,
            a=isha.id,
            t=f"Disque {pid}",
            n=total,
        )
        _sql(
            data_manager,
            "INSERT INTO releases (id, artist_id, title, identity_key, scope, projet_id) "
            "VALUES (:r, :a, 'D', :k, :s, :p)",
            r=rid,
            a=isha.id,
            k=f"deezer:{rid}",
            s=scope,
            p=pid,
        )
        _sql(
            data_manager,
            "INSERT INTO release_tracks (release_id, track_id) VALUES (:r, :t)",
            r=rid,
            t=t.id,
        )
    _sql(data_manager, "UPDATE tracks SET spotify_streams = 1772")
    (cas,) = _cas(data_manager, am.totaux_sous_une_piste)  # 1 700 : dans la marge
    assert cas.nature == RUN and "« Disque 1 » : 41 streams" in cas.libelle


def test_une_page_oubliee_se_voit(data_manager, isha):
    """Akhenaton : 31 pages en base depuis plus d'un mois, jamais lues."""
    oubliee, lue, desactivee, neuve = (
        _fiche(data_manager, isha, t, genius_id=i) for i, t in enumerate("ABCD", 1)
    )
    _sql(data_manager, "UPDATE tracks SET created_at = '2026-01-01 00:00:00'")
    hier = str(datetime.now() - timedelta(days=5))
    _sql(data_manager, "UPDATE tracks SET created_at = :j WHERE id = :i", i=neuve.id, j=hier)
    _sql(data_manager, "UPDATE tracks SET lyrics_scraped_at = '2026-02-01' WHERE id = :i", i=lue.id)
    (cas,) = _cas(data_manager, am.pages_jamais_lues, {desactivee.id})
    assert cas.pistes == [oubliee.id] and cas.nature == RUN
    # Supprimée par Genius : lue, le constat le dit (183 des 226 cas du 2026-12-25).
    _sql(
        data_manager,
        "INSERT INTO source_track_absences (track_id, source_key, premiere_absence, "
        "derniere_absence) VALUES (:i, 'genius_scrape:page', '2026-12-18', '2026-12-18')",
        i=oubliee.id,
    )
    assert _cas(data_manager, am.pages_jamais_lues, {desactivee.id}) == []


def test_un_morceau_ecoute_est_sorti(data_manager, isha):
    """« Intro 1/2 » : 675 000 streams, sortie d'août 2027 d'après Deezer."""
    sorti = _fiche(data_manager, isha, "Intro 1/2", release_date="2027-08-31")
    _fiche(data_manager, isha, "À venir", release_date="2027-08-31")
    _sql(data_manager, "UPDATE tracks SET spotify_streams = 675102 WHERE id = :i", i=sorti.id)
    with closing(au._connexion(data_manager.db_path)) as c:
        pistes = au._pistes(c, None)
    (cas,) = am.dates_futures_dementies(pistes, date(2026, 12, 25))
    assert cas.pistes == [sorti.id] and cas.nature == au.ERREUR
    assert not am.dates_futures_dementies(pistes, date(2027, 8, 31))


def test_l_isrc_d_un_autre_se_voit(data_manager, isha):
    """K1 : la page Deezer d'un autre morceau. « legacy » ne prouve rien."""
    t = _fiche(data_manager, isha, "Outro", isrc="FR1")
    data_manager.upsert_observations(t.id, [Observation("isrc", "FR2", "legacy")])
    assert not _cas(data_manager, am.isrc_dementis)
    _sql(
        data_manager,
        "INSERT INTO observations (track_id, field, value, source) "
        "VALUES (:t, 'isrc', 'FR2', 'deezer')",
        t=t.id,
    )
    (cas,) = _cas(data_manager, am.isrc_dementis)
    assert "FR1" in cas.libelle and "FR2" in cas.libelle


@pytest.mark.parametrize(
    ("porteuse", "vu"), [("HUMBLE. (Skrillex Remix)", True), ("HUMBLE", False)]
)
def test_le_compteur_de_l_original_sur_sa_version(data_manager, isha, porteuse, vu):
    from src.utils.corrections_fiches import memoriser_compteur_refuse

    t = _fiche(data_manager, isha, "HUMBLE.", genius_id=1, spotify_id="SID")
    memoriser_compteur_refuse(t, "SID", origine="regle:compteur_partage", porteuse=porteuse)
    assert bool(_cas(data_manager, am.compteurs_chez_une_version)) is vu


def test_les_familles_sont_declarees():
    neuves = {
        "total_sous_une_piste",
        "page_jamais_lue",
        "date_future_dementie",
        "isrc_dementi",
        "compteur_sur_version",
    }
    assert neuves <= set(au.FAMILLES)
    assert {"total_sous_une_piste", "page_jamais_lue"} <= set(au.FAMILLES_HORS_CRITERE)


@pytest.mark.parametrize(
    "origine, vus", [("regle:compteur_partage", 1), ("utilisateur_20261225", 0), (None, 0)]
)
def test_un_compteur_donne_a_la_version_par_l_humain_se_tait(data_manager, isha, origine, vus):
    """« Neva End » : la décision de l'utilisateur sortait en erreur le soir même."""
    from src.utils.corrections_fiches import memoriser_compteur_refuse

    t = _fiche(data_manager, isha, "Neva End", genius_id=71644, spotify_id="7KyEgCM3EdWPYi5WHuhc1y")
    memoriser_compteur_refuse(t, t.spotify_id, origine=origine, porteuse="Neva End (Remix)")
    assert len(_cas(data_manager, am.compteurs_chez_une_version)) == vus


def test_l_audit_admet_la_certif_de_l_invite_au_remix(data_manager):
    """Le même juge que la pose (décision utilisateur 2026-12-25) : 14 certifs justes
    sortaient en erreur `certif_version`."""
    kendrick = artiste_en_base(data_manager, "Kendrick Lamar")

    def certifier(credit, principal="Taylor Swift"):
        _sql(data_manager, "DELETE FROM tracks")
        t = _fiche(
            data_manager,
            kendrick,
            "Bad Blood (Remix)",
            is_featuring=True,
            primary_artist_name=principal,
        )
        _sql(
            data_manager,
            "UPDATE tracks SET certifications = :c WHERE id = :i",
            c=f'[{{"title": "BAD BLOOD", "artist_name": "{credit}", "body": "BPI"}}]',
            i=t.id,
        )
        with closing(au._connexion(data_manager.db_path)) as c:
            return [x.famille for x in au.certifs(au._pistes(c, None))]

    assert certifier("TAYLOR SWIFT FT KENDRICK LAMAR") == []
    assert certifier("TAYLOR SWIFT") == ["certif_version"]
    assert certifier("TAYLOR SWIFT FT KENDRICK LAMAR", "Un Autre") == ["certif_version"]


def test_l_audit_admet_la_certif_nue_au_credit_exact_du_remix(data_manager):
    """« GOOSEBUMPS » (BPI) au crédit de « GOOSEBUMPS (REMIX) » (SNEP) : la pose la donne
    au remix (2026-12-25), l'audit en faisait trois erreurs dès la première application."""
    travis = artiste_en_base(data_manager, "Travis Scott")

    def familles(*credits):
        certifs = [
            {"title": titre, "artist_name": credit, "body": "BPI"} for titre, credit in credits
        ]
        _sql(data_manager, "DELETE FROM tracks")
        t = _fiche(data_manager, travis, "Goosebumps (Remix)")
        _sql(
            data_manager,
            "UPDATE tracks SET certifications = :c WHERE id = :i",
            c=json.dumps(certifs),
            i=t.id,
        )
        with closing(au._connexion(data_manager.db_path)) as c:
            return [x.famille for x in au.certifs(au._pistes(c, None))]

    remix = ("GOOSEBUMPS (REMIX)", "TRAVIS SCOTT & HVME")
    assert familles(remix, ("GOOSEBUMPS", "TRAVIS SCOTT & HVME")) == []
    # Au crédit de l'original, ou sans certif qui nomme le remix : toujours une erreur.
    assert familles(remix, ("GOOSEBUMPS", "TRAVIS SCOTT")) == ["certif_version"]
    assert familles(("GOOSEBUMPS", "TRAVIS SCOTT & HVME")) == ["certif_version"]


@pytest.mark.parametrize(
    ("duree_en_place", "duree_de_l_autre", "vu"),
    [(222, 37, True), (222, None, True), (37, None, False)],  # Kery James ; La Fouine
)
def test_une_correction_que_la_regle_ne_ferait_plus(
    data_manager, isha, monkeypatch, duree_en_place, duree_de_l_autre, vu
):
    """« Égotripes (Intro) » (37 s), rangée en édition d'« Égotripes » : connue, la piste
    ne ressortait plus (L4 de la revue du 2026-12-25)."""
    from types import SimpleNamespace

    from src.services.familles_audit.corrections import corrections_dementies
    from src.services.panneau.regles import deezer

    en_place = _fiche(data_manager, isha, "Égotripes", genius_id=1, duration=duree_en_place)
    autre = _fiche(data_manager, isha, "Intro Egotripes", genius_id=2, duration=duree_de_l_autre)
    monkeypatch.setattr(
        deezer, "arbitrage_deezer", lambda *a, **k: SimpleNamespace(cible_id=autre.id)
    )
    ecart = {"piste": {"id": 365936561, "title": "Égotripes (Intro)", "duration": 37}}
    _sql(
        data_manager,
        "INSERT INTO revue_corrections (artist_id, detecteur, cle, morceau, action, annulation, "
        "applied_at) VALUES (:a, 'deezer_absent', 'k', 'x', 'regle:deezer_edition', :n, :q)",
        a=isha.id,
        n=json.dumps({"track_id": en_place.id, "ecart": ecart}),
        q="2026-11-01 00:00:00",
    )
    with closing(au._connexion(data_manager.db_path)) as c:
        assert corrections_dementies(data_manager, c) == []  # la piste n'y est plus
        _sql(
            data_manager,
            "INSERT INTO track_editions (track_id, label, deezer_id) VALUES (:t, 'Intro', :d)",
            t=en_place.id,
            d=365936561,
        )
        cas = corrections_dementies(data_manager, c)
    assert [k.pistes for k in cas] == ([[en_place.id, autre.id]] if vu else [])
