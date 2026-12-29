"""Chantier B — l'audit des données comme définition de « fini ».

Les invariants de persistance ont une cible ZÉRO : chacun est montré ici sur
une base saine (rien), puis sur la base qu'on abîme exprès (le défaut se voit).
"""

import json

import pytest
from sqlalchemy import text

from src.models import Artist, Track
from src.services import audit as au
from src.services.familles_audit import images
from tests.aide_fiches import executer_sql as _sql


@pytest.fixture
def isha(data_manager):
    a = Artist(name="Isha")
    a.id = data_manager.save_artist(a)
    t = Track(title="Durag", artist=a)
    t.genius_id = 4242
    data_manager.save_track(t)
    return a, t


def _familles(audit):
    return audit.compte()


class TestInvariants:
    def test_base_saine_aucun_invariant(self, data_manager, isha):
        audit = au.auditer(data_manager)
        assert not any(_familles(audit).get(f) for f in au.INVARIANTS)

    def test_colonne_qui_ne_suit_pas_ses_observations(self, data_manager, isha):
        """La colonne `duration` dit 999 s, ses observations disent 200 s."""
        _, t = isha
        from src.utils.observation import Observation

        data_manager.record_discography_observations(t.id, [Observation("duration", 200, "deezer")])
        _sql(data_manager, "UPDATE tracks SET duration = 999 WHERE id = :t", t=t.id)

        audit = au.auditer(data_manager, ["Isha"])
        (cas,) = [c for c in audit.cas if c.famille == "colonne_verdict"]
        assert cas.pistes == [t.id] and "duration 999 → 200" in cas.libelle

    def test_soeurs_divergentes(self, data_manager, isha):
        _, t = isha
        swing = Artist(name="Swing")
        swing.id = data_manager.save_artist(swing)
        soeur = Track(title="Durag", artist=swing)
        soeur.genius_id = 4242
        data_manager.save_track(soeur)
        _sql(data_manager, "UPDATE tracks SET lyrics_synced = '[00:01.00] a' WHERE id = :t", t=t.id)
        _sql(
            data_manager,
            "UPDATE tracks SET lyrics_synced = '[00:01.00] b' WHERE id = :t",
            t=soeur.id,
        )

        audit = au.auditer(data_manager, ["Isha"])
        cas = [c for c in audit.cas if c.famille == "soeurs_divergentes"]
        assert len(cas) == 1 and "lyrics_synced : 2 valeurs sur 2 lignes" in cas[0].libelle

    def test_soeur_sans_l_id_de_l_autre(self, data_manager, isha):
        """Une sœur vide à côté d'une sœur qui a l'ID Spotify : synchronisation
        manquée, que l'invariant ne voyait pas (2026-12-08, 9 familles)."""
        _, t = isha
        swing = Artist(name="Swing")
        swing.id = data_manager.save_artist(swing)
        soeur = Track(title="Durag", artist=swing)
        soeur.genius_id = 4242
        data_manager.save_track(soeur)
        # En contournant l'écrivain (qui comble les sœurs).
        _sql(
            data_manager,
            "UPDATE tracks SET spotify_id = '3VXzVGAWFSrH47dBtTOPws' WHERE id = :t",
            t=soeur.id,
        )
        _sql(data_manager, "UPDATE tracks SET spotify_id = NULL WHERE id = :t", t=t.id)

        audit = au.auditer(data_manager, ["Isha"])
        cas = [c for c in audit.cas if c.famille == "soeurs_divergentes"]
        assert any("spotify_id : 2 valeurs sur 2 lignes" in c.libelle for c in cas)

    def test_soeurs_aux_editions_divergentes(self, data_manager, isha):
        """« Make Her Say » notée en édition chez Kid Cudi, pas chez Kanye
        (2026-10-29) : l'édition décrit l'enregistrement, l'invariant la voit."""
        _, t = isha
        swing = Artist(name="Swing")
        swing.id = data_manager.save_artist(swing)
        soeur = Track(title="Durag", artist=swing)
        soeur.genius_id = 4242
        data_manager.save_track(soeur)
        # En contournant l'écrivain (qui unit les éditions des sœurs).
        _sql(
            data_manager,
            "INSERT INTO track_editions (track_id, label, duration) VALUES (:t, 'Radio Edit', 200)",
            t=t.id,
        )
        audit = au.auditer(data_manager, ["Isha"])
        cas = [c for c in audit.cas if c.famille == "soeurs_divergentes"]
        assert len(cas) == 1 and "éditions : 2 jeux sur 2 lignes" in cas[0].libelle

        data_manager.realigner_soeurs(appliquer=True)
        audit = au.auditer(data_manager, ["Isha"])
        assert not [c for c in audit.cas if c.famille == "soeurs_divergentes"]

    def test_un_horodatage_different_n_est_pas_une_divergence(self, data_manager, isha):
        assert au._volatile("lyrics_scraped_at") and au._volatile("youtube_video_views")
        assert not au._volatile("lyrics_synced")

    def test_refus_vivant(self, data_manager, isha):
        """Une vidéo refusée à la main, revenue en contournant le filtre des
        écrivains : l'invariant la voit — chez la fiche ET chez une sœur."""
        from src.utils import corrections_fiches as cf

        a, t = isha
        swing = Artist(name="Swing")
        swing.id = data_manager.save_artist(swing)
        soeur = Track(title="Durag", artist=swing)
        soeur.genius_id = 4242
        data_manager.save_track(soeur)
        cf.memoriser_video_refusee(t, "V" * 11)
        assert not _familles(au.auditer(data_manager, persistance=True, revue=False)).get(
            "refus_vivant"
        )
        _sql(
            data_manager,
            "INSERT INTO track_videos (track_id, video_id) VALUES (:t, :v)",
            t=soeur.id,
            v="V" * 11,
        )
        audit = au.auditer(data_manager, ["Swing"], revue=False)
        (cas,) = [c for c in audit.cas if c.famille == "refus_vivant"]
        assert cas.pistes == [soeur.id] and "video" in cas.libelle

    def test_refus_vivant_id_apple(self, data_manager, isha):
        """Nature `id_apple` (2026-11-09) : une fiche qui porte encore un ID Apple
        refusé pour son enregistrement."""
        _, t = isha
        _sql(
            data_manager,
            "INSERT INTO refus (cle_fiche, genius_id, artiste, titre, nature, valeur) "
            "VALUES ('g4242', 4242, 'Isha', 'Durag', 'id_apple', '1440')",
        )
        assert not _familles(au.auditer(data_manager, ["Isha"], revue=False)).get("refus_vivant")
        _sql(data_manager, "UPDATE tracks SET apple_music_id = '1440' WHERE id = :t", t=t.id)
        audit = au.auditer(data_manager, ["Isha"], revue=False)
        (cas,) = [c for c in audit.cas if c.famille == "refus_vivant"]
        assert cas.pistes == [t.id] and "id_apple 1440" in cas.libelle

    def test_isrc_d_une_edition_porte_par_une_autre_fiche(self, data_manager, isha):
        """« La Gamberge - Live 2006 » (#8199) portait en édition les pages
        Deezer de l'EP (#12092, FRZ110600957) ; la même édition sur une SŒUR
        de la même page Genius n'est pas un défaut."""
        a, t = isha
        ep = Track(title="Durag (Version EP)", artist=a)
        ep.isrc = "FRZ110600957"
        ep.id = data_manager.save_track(ep)
        data_manager.record_track_edition(
            ep.id, "Collector", source="deezer", deezer_id=3113153, isrc="FRZ110600957"
        )
        assert not _familles(au.auditer(data_manager, revue=False)).get("isrc_edition_autre_fiche")
        data_manager.record_track_edition(
            t.id,
            "Au Tour De Ma Bulle Live",
            source="deezer",
            deezer_id=3437202,
            isrc="frz110600957",
        )
        audit = au.auditer(data_manager, ["Isha"], revue=False)
        (cas,) = [c for c in audit.cas if c.famille == "isrc_edition_autre_fiche"]
        assert cas.pistes == [t.id, ep.id] and "3437202" in cas.libelle

        swing = Artist(name="Swing")
        swing.id = data_manager.save_artist(swing)
        soeur = Track(title="Durag", artist=swing)
        soeur.genius_id = 4242
        soeur.isrc = "FRZ120000001"
        data_manager.save_track(soeur)
        data_manager.record_track_edition(t.id, "Radio Edit", source="deezer", isrc="FRZ120000001")
        audit = au.auditer(data_manager, ["Isha"], revue=False)
        assert len([c for c in audit.cas if c.famille == "isrc_edition_autre_fiche"]) == 1

    def test_la_meme_page_deezer_chez_un_autre_artiste_n_est_pas_un_defaut(
        self, data_manager, isha
    ):
        """« Mélomane » de Swift Guad et Paco (2026-12-21) : la même page Deezer
        chez les deux ; sous un autre titre, c'est une page mal placée."""
        _, t = isha
        swing = Artist(name="Swing")
        swing.id = data_manager.save_artist(swing)
        autre = Track(title="Durag", artist=swing)
        autre.isrc, autre.deezer_id = "FRPIW1700160", 462508682
        autre.id = data_manager.save_track(autre)
        data_manager.record_track_edition(
            t.id, "Mixtape", source="deezer", deezer_id=462508682, isrc="FRPIW1700160"
        )
        famille = "isrc_edition_autre_fiche"
        assert not _familles(au.auditer(data_manager, revue=False)).get(famille)
        _sql(data_manager, "UPDATE tracks SET title = 'Ailleurs' WHERE id = :t", t=autre.id)
        assert _familles(au.auditer(data_manager, revue=False)).get(famille)

    def test_edition_a_l_isrc_de_sa_fiche_n_est_pas_un_defaut(self, data_manager, isha):
        """« ICE CUBE & MACK 10 » d'Aketo (2026-11-27) : sa page d'album en édition
        porte l'ISRC de la fiche, que la ligne de l'invité (sans page Genius,
        donc sans sœur reconnue) porte aussi."""
        a, t = isha
        _sql(data_manager, "UPDATE tracks SET isrc = 'FR9W12646678' WHERE id = :t", t=t.id)
        akh = Artist(name="Akhenaton")
        akh.id = data_manager.save_artist(akh)
        invite = Track(title="Durag", artist=akh)
        invite.isrc = "FR9W12646678"
        data_manager.save_track(invite)
        data_manager.record_track_edition(
            t.id, "Album", source="deezer", deezer_id=4336492122, isrc="FR9W12646678"
        )
        audit = au.auditer(data_manager, ["Isha"], revue=False)
        assert not [c for c in audit.cas if c.famille == "isrc_edition_autre_fiche"]

    def test_orphelin_et_schema_sur_la_base_entiere(self, data_manager, isha):
        _sql(
            data_manager,
            "INSERT INTO credits (track_id, name, role, source) VALUES (999, 'X', 'Writer', 'g')",
        )
        audit = au.auditer(data_manager)
        (cas,) = [c for c in audit.cas if c.famille == "orphelin"]
        assert cas.libelle == "credits : 1 ligne(s) sans fiche"
        # Sur un artiste, ni orphelins ni schéma : ils ne portent sur personne.
        assert "orphelin" not in _familles(au.auditer(data_manager, ["Isha"]))

    def test_orphelins_derives_du_schema(self, data_manager, isha):
        """2026-11-09 : `revue_signalements`, `kworb_decisions`, `artist_id` et
        `release_id` n'étaient pas vérifiés ; les exclusions restent muettes."""
        a, _ = isha
        for sql in (
            "INSERT INTO revue_signalements (artist_id, detecteur, cle, track_id) "
            f"VALUES ({a.id}, 'kworb', 'k', 999)",
            "INSERT INTO release_tracks (release_id, track_id) VALUES (777, 1)",
            "INSERT INTO revue_verdicts (artist_id, detecteur, cle, verdict) "
            "VALUES (888, 'd', 'c', 'normal')",
            # Exclusions : l'historique d'usage survit à l'artiste, le journal
            # d'une page supprimée à sa fiche.
            "INSERT INTO source_usage_daily (day, source_key, artist_id, flow, issue) "
            "VALUES ('2026-11-09', 's', 888, 'f', 'ok')",
            "INSERT INTO revue_corrections (artist_id, detecteur, cle, track_id, action, "
            f"annulation) VALUES ({a.id}, 'annotee', 'c', 999, 'x', "
            """'{"type": "page_supprimee"}')""",
        ):
            _sql(data_manager, sql)
        libelles = sorted(
            c.libelle for c in au.auditer(data_manager).cas if c.famille == "orphelin"
        )
        assert libelles == [
            "release_tracks.release_id : 1 ligne(s) sans parution",
            "revue_signalements : 1 ligne(s) sans fiche",
            "revue_verdicts.artist_id : 1 ligne(s) sans artiste",
        ]

    def test_toute_colonne_de_lien_est_verifiee_ou_exclue(self, data_manager):
        """Garde : une table neuve qui désigne une fiche, un artiste ou une
        parution (par son nom de colonne ou par une clé étrangère) est vérifiée
        par `orphelins`, ou exclue avec sa raison dans `EXCLUSIONS_D_ORPHELINS`."""
        from contextlib import closing

        from src.persistence.schema import metadata

        visees = set(au.CIBLES_DES_LIENS.values())
        attendues = {
            (table.name, col.name)
            for table in metadata.tables.values()
            for col in table.columns
            if col.name in au.CIBLES_DES_LIENS
            or any(fk.column.table.name in visees for fk in col.foreign_keys)
        }
        with closing(au._connexion(data_manager.db_path)) as c:
            verifiees = {(t, k) for t, k, _ in au.colonnes_liees(c)}
        assert attendues - verifiees - set(au.EXCLUSIONS_D_ORPHELINS) == set()
        assert {"revue_signalements", "kworb_decisions", "releases"} <= {t for t, _ in verifiees}

    def test_artiste_inconnu(self, data_manager, isha):
        with pytest.raises(ValueError, match="Personne"):
            au.auditer(data_manager, ["Personne"])


class TestHausse:
    def _audit(self, **compte):
        a = au.Audit(date="d", perimetre="p")
        for famille, n in compte.items():
            a.cas += [au.Cas(famille, "A", [], "") for _ in range(n)]
        return a

    def test_une_famille_qui_monte(self):
        ref = self._audit(id_partage=2, duree_aberrante=5).vers_dict()
        assert au.en_hausse(self._audit(id_partage=3, duree_aberrante=1), ref) == {
            "id_partage": (2, 3)
        }

    def test_seuls_les_cas_du_critere_montent(self):
        """2026-10-19 : un run qui ajoute des cas « à faire par un run » ou
        « pour information » n'a rien dégradé — le critère du gel ne compte que
        les erreurs et les décisions."""
        ref = self._audit(**{"revue:credits_api": 1}).vers_dict()
        audit = self._audit()
        audit.cas += [au.Cas("revue:credits_api", "A", [], "", au.RUN) for _ in range(3)]
        audit.cas += [au.Cas("revue:video_etrangere", "A", [], "", au.INFORMATION)]
        audit.cas += [au.Cas("revue:doublon", "A", [], "", au.DECISION)]
        assert au.en_hausse(audit, ref) == {"revue:doublon": (0, 1)}
        assert audit.critere() == 1
        assert audit.par_nature() == {
            au.ERREUR: 0,
            au.DECISION: 1,
            au.RUN: 3,
            au.INFORMATION: 1,
            au.INDECIDABLE: 0,
        }
        texte = au.tableau(audit, ref)
        assert "panneau : à faire par un run (3)" in texte and "pour information (1)" in texte
        assert "CRITÈRE de fin du gel (erreurs + décisions) : 1 (avant : 1)" in texte

    def test_reference_d_avant_les_natures(self):
        """Une référence sans `compte_critere` : tous ses cas comptaient — la
        comparaison est plus indulgente, jamais une fausse hausse."""
        ref = {"compte": {"revue:credits_api": 5}, "cas": []}
        audit = self._audit()
        audit.cas += [au.Cas("revue:credits_api", "A", [], "", au.RUN) for _ in range(9)]
        assert au.en_hausse(audit, ref) == {}

    def test_sans_reference_seuls_les_invariants_montent(self):
        audit = self._audit(duree_aberrante=4, colonne_verdict=1)
        assert au.en_hausse(audit, None) == {"colonne_verdict": (0, 1)}

    def test_la_reference_suit_la_base(self, data_manager, isha, tmp_path):
        """Fin de run : comparé au PRÉCÉDENT audit du même artiste, puis le
        remplace — la référence suit la base, un même défaut ne crie qu'une fois."""
        a, t = isha
        _, hausse, avait = au.apres_run(data_manager, a, tmp_path)
        assert hausse == {} and not avait

        from src.utils.observation import Observation

        # Une durée que fait une plateforme (sans elle : indécidable, hors critère).
        data_manager.record_discography_observations(t.id, [Observation("duration", 5, "deezer")])
        _sql(data_manager, "UPDATE tracks SET duration = 5 WHERE id = :t", t=t.id)
        audit, hausse, avait = au.apres_run(data_manager, a, tmp_path)
        assert avait and hausse["duree_aberrante"] == (0, 1)
        assert "duree_aberrante : 0 → 1" in au.resume_fin_de_run(audit, hausse, avait)

        # La hausse laisse une trace : la référence, elle, vient d'être remplacée.
        (ligne,) = (tmp_path / "hausses.jsonl").read_text(encoding="utf-8").splitlines()
        trace = json.loads(ligne)
        assert trace["hausse"] == {"duree_aberrante": [0, 1]}
        assert [c["pistes"] for c in trace["nouveaux"]] == [[t.id]]

        _, hausse, _ = au.apres_run(data_manager, a, tmp_path)
        assert "duree_aberrante" not in hausse
        assert len((tmp_path / "hausses.jsonl").read_text(encoding="utf-8").splitlines()) == 1

    def test_un_cas_nouveau_monte_a_compte_egal(self):
        """2026-11-09 : un cas réparé et un cas créé dans la même famille ne se
        compensent pas — la comparaison se fait par CAS, pas au seul compte."""
        ref = au.Audit(date="d", perimetre="p")
        ref.cas = [au.Cas("id_partage", "A", [1, 2], "x"), au.Cas("orphelin", "—", [], "credits")]
        audit = au.Audit(date="d", perimetre="p")
        audit.cas = [
            au.Cas("id_partage", "A", [3, 4], "y"),
            au.Cas("orphelin", "—", [], "credits"),
            au.Cas("revue:credits_api", "A", [9], "hors critère", au.RUN),
        ]
        assert au.en_hausse(audit, ref.vers_dict()) == {"id_partage": (1, 1)}
        audit.nouveaux = au.cas_nouveaux(audit, ref.vers_dict())
        assert [c.pistes for c in audit.nouveaux] == [[3, 4]]
        resume = au.resume_fin_de_run(audit, {"id_partage": (1, 1)}, True)
        assert "id_partage : 1 → 1 (1 nouveau(x))" in resume and "• y" in resume

    def test_les_indecidables_en_hausse_avertissent_sans_monter(self):
        """2026-11-09 : rien ne plafonnait les indécidables (31 → 55) — une ligne
        d'avertissement, ni `en_hausse` ni code de sortie."""
        ref = au.Audit(
            date="d", perimetre="p", cas=[au.Cas("duree_video", "A", [1], "x", au.INDECIDABLE)]
        )
        audit = au.Audit(date="d", perimetre="p")
        audit.cas = [au.Cas("duree_video", "A", [i], "x", au.INDECIDABLE) for i in (1, 2)]
        assert au.en_hausse(audit, ref.vers_dict()) == {}
        audit.indecidables_avant = au.indecidables_de(ref.vers_dict())
        resume = au.resume_fin_de_run(audit, {}, True)
        assert "⚠ Indécidables en hausse : 1 → 2" in resume
        assert "✔ Aucune famille en hausse" in resume
        # Stables, ou sans référence : rien.
        audit.indecidables_avant = 2
        assert "Indécidables" not in au.resume_fin_de_run(audit, {}, True)
        assert au.indecidables_de(None) is None
        assert "Indécidables" not in au.resume_fin_de_run(audit, {}, False)

    def test_le_libelle_d_un_cas_de_fiche_ne_fait_pas_un_cas_nouveau(self):
        """Durées et compteurs bougent dans le libellé : la fiche désigne le cas."""
        ref = au.Audit(date="d", perimetre="p", cas=[au.Cas("ytm_incoherent", "A", [1], "10")])
        audit = au.Audit(date="d", perimetre="p", cas=[au.Cas("ytm_incoherent", "A", [1], "12")])
        assert au.en_hausse(audit, ref.vers_dict()) == {}

    def test_le_tableau_montre_les_familles_hors_critere(self):
        """2026-11-09 : elles s'affichaient à 0 parmi les erreurs, et nulle part
        ailleurs (1 319 cas cachés)."""
        audit = au.Audit(date="d", perimetre="p")
        audit.cas = [
            au.Cas("id_spotify_sans_compteur", "A", [1], "", au.RUN),
            au.Cas("fiche_sans_participation", "A", [2], "", au.INFORMATION),
            au.Cas("certif_autre", "A", [3], "", au.INFORMATION),
        ]
        erreurs, reste = au.tableau(audit).split("── indécidables")
        assert "id_spotify_sans_compteur" not in erreurs
        assert "fiche_sans_participation" not in erreurs
        run = reste.split("à faire par un run (1)")[1].split("── panneau")[0]
        assert "     1" in run and "id_spotify_sans_compteur" in run
        info = reste.split("pour information (2)")[1]
        assert "fiche_sans_participation" in info and "certif_autre" in info


def test_couverture_des_durees_hors_critere(data_manager, isha):
    """2026-11-09 : une durée qu'aucune source qui fait foi ne porte n'est pas
    une erreur, mais la part de ces durées se suit — une ligne du tableau, un
    champ de `vers_dict`, aucun cas."""
    from src.utils.observation import Observation

    a, t = isha
    for titre, sources in (("Vidéo", ["youtube_video"]), ("Discogs", ["discogs", "legacy"])):
        f = Track(title=titre, artist=a)
        data_manager.save_track(f)
        data_manager.record_discography_observations(
            f.id, [Observation("duration", 200, s) for s in sources]
        )
    data_manager.record_discography_observations(
        t.id,
        [Observation("duration", 200, "deezer"), Observation("duration", 201, "youtube_video")],
    )
    audit = au.auditer(data_manager, revue=False)
    assert audit.couverture_durees == {
        "durees": 3,
        "sans_source_qui_fait_foi": 2,
        "seule_youtube_video": 1,
    }
    assert audit.vers_dict()["couverture_durees"] == audit.couverture_durees
    assert "Couverture des durées : 2 / 3 (67%)" in au.tableau(audit)
    assert "dont 1 sur la seule vidéo" in au.tableau(audit)
    # Sans durée en base, pas de ligne.
    assert "Couverture" not in au.tableau(au.Audit(date="d", perimetre="p"))


class TestATrancher:
    """Chantier B, lot 3 : l'audit compte ce que le panneau « À trancher »
    montre — un « ✓ Normal » le retire du compte, comme du panneau."""

    def test_un_doublon_de_titre_est_compte_puis_masque(self, data_manager, isha):
        a, _ = isha
        for titre in ("Boss", "BOSS"):
            data_manager.save_track(Track(title=titre, artist=a))

        audit = au.auditer(data_manager, ["Isha"], persistance=False)
        doublons = [c for c in audit.cas if c.famille == "revue:doublon"]
        assert doublons and "revue:doublon" in au.toutes_les_familles()

        from src.services import revue

        artiste = data_manager.get_artist_by_name("Isha")
        artiste.tracks = data_manager.discographie_reunie(artiste)
        for cas in revue.analyser(data_manager, artiste).actifs:
            if cas.detecteur == "doublon":
                data_manager.trancher_cas(a.id, cas.detecteur, cas.cle)

        audit = au.auditer(data_manager, ["Isha"], persistance=False)
        assert not [c for c in audit.cas if c.famille == "revue:doublon"]

    def test_sans_revue(self, data_manager, isha):
        a, _ = isha
        for titre in ("Boss", "BOSS"):
            data_manager.save_track(Track(title=titre, artist=a))
        audit = au.auditer(data_manager, ["Isha"], persistance=False, revue=False)
        assert not any(c.famille.startswith("revue:") for c in audit.cas)


@pytest.mark.parametrize(
    "titre, court",
    [
        ("Interlude : Lucien", True),
        ("YZY SND (Skit)", True),
        ("Hasta La Vista (Intro)", True),
        ("Intro", True),
        ("ISABELLA", False),
        ("RXN", False),
        ("Introspection", False),
    ],
)
def test_un_titre_qui_annonce_un_morceau_court(titre, court):
    """2026-10-13 : les « Interlude : … » des Cool Sessions de MC Solaar (15-24 s)
    criaient « durée aberrante » ; un titre qui annonce un morceau court n'est
    pas suspect sous 25 s — « ISABELLA » à 9 s, si."""
    from src.services.audit import court_par_nature

    assert court_par_nature(titre) is court


@pytest.mark.parametrize(
    "titre, duree, observees, paroles, aberrante",
    [
        # Deux catalogues la donnent : le morceau EST court (ou long).
        ("ISABELLA", 9, {"deezer": 9, "spotify_web": 8, "discogs": 8}, "", False),
        ("13 Organisé", 1471, {"deezer": 1471, "spotify_web": 1471}, "", False),
        # Une émission longue, ses paroles à la mesure de la vidéo.
        ("Grünt #55", 1933, {"youtube_video": 1933}, "mot " * 5386, False),
        ("Runaway (Live at Sydney 2014)", 907, {"youtube_video": 907}, "mot " * 1634, False),
        # … ou sans paroles : rien ne la dément.
        ("A TRAUMA Freestyle", 1697, {"youtube_video": 1697}, None, False),
        # L'entretien entier sous la page d'un freestyle de 73 mots.
        ("Kanye West Sway Freestyle", 2055, {"youtube_video": 2055}, "mot " * 73, True),
        # Un extrait de 12 s, seule source : inexpliqué.
        ("SICKO MODE (ref. CyHi)", 12, {"youtube_video": 12}, None, True),
        # Long et pas une émission.
        ("Morts pour rien", 3840, {"youtube_video": 3840}, None, True),
        # Le titre annonce sa durée (2026-11-24) — à ± 30 s seulement.
        ("16'30 contre la censure", 1012, {"deezer": 1012}, None, False),
        ("16'30 contre la censure", 1300, {"deezer": 1300}, None, True),
    ],
)
def test_une_duree_hors_norme_expliquee_n_est_pas_aberrante(
    titre, duree, observees, paroles, aberrante
):
    from src.services.audit import duree_aberrante

    assert duree_aberrante(titre, duree, observees, paroles) is aberrante


def test_paroles_identiques_sur_deux_titres_non_equivalents():
    """Chantier D, 2026-10-13 : le pendant de `lrc_emprunte` pour les paroles."""
    texte = "\n".join(
        f"[Couplet {i}]\nligne numéro {i} du texte qui parle de la ville et du temps qui passe"
        for i in range(12)
    )

    def fiche(id_, titre, genius_id, paroles=texte):
        return {
            "id": id_,
            "title": titre,
            "genius_id": genius_id,
            "lyrics": paroles,
            "lyrics_source": "genius",
            "artiste": "Josman",
        }

    par = {
        1: [
            fiche(1, "Fais le vide", 10),
            fiche(2, "Tous Les Jours", 11),
            fiche(3, "Tous Les Jours (Remix)", 12),  # version de 2 : pas d'emprunt entre elles
            fiche(4, "Fais le vide", 10),  # ligne sœur : même page
        ]
    }
    cas = au.paroles_identiques(par)
    assert {tuple(c.pistes) for c in cas} == {(1, 2), (1, 3), (2, 4), (3, 4)}
    assert all(c.famille == "paroles_identiques" for c in cas)
    assert all(c.nature == au.ERREUR for c in cas)


def test_deux_versions_aux_memes_paroles_pour_information():
    """« Any Man (Acapella) » / « Fucking Crazy (Any Man Demo Version) » d'Eminem
    (2026-11-02) : deux versions d'un morceau ont ses paroles."""
    texte = "\n".join(
        f"[Couplet {i}]\nligne numéro {i} du texte qui parle de la ville et du temps qui passe"
        for i in range(12)
    )
    par = {
        1: [
            {
                "id": i,
                "title": titre,
                "genius_id": i,
                "lyrics": texte,
                "lyrics_source": "genius",
                "artiste": "Eminem",
            }
            for i, titre in ((1, "Any Man (Acapella)"), (2, "Fucking Crazy (Any Man Demo Version)"))
        ]
    }
    (cas,) = au.paroles_identiques(par)
    assert cas.nature == au.INFORMATION


@pytest.mark.parametrize(
    "durees, nature",
    [
        # « Best Day Ever » / « BDE Bonus » de Mac Miller : 159 / 243 s.
        ({1: {"deezer": 159}, 2: {"spotify_web": 243}}, au.INFORMATION),
        # Mêmes durées : un doublon peut-être, mais aucun cas ne l'a validé.
        ({1: {"deezer": 159}, 2: {"spotify_web": 160}}, au.ERREUR),
        # Sans durée lue par identifiant d'un côté : rien ne tranche.
        ({1: {"deezer": 159}}, au.ERREUR),
    ],
)
def test_paroles_identiques_aux_durees_differentes_version_non_nommee(durees, nature):
    """2026-11-09, simulé : 3 cas sur 11, les faux positifs de CORRECTIFS."""
    texte = "\n".join(
        f"[Couplet {i}]\nligne numéro {i} du texte qui parle de la ville et du temps qui passe"
        for i in range(12)
    )
    par = {
        1: [
            {
                "id": i,
                "title": titre,
                "genius_id": i,
                "lyrics": texte,
                "lyrics_source": "genius",
                "artiste": "Mac Miller",
            }
            for i, titre in ((1, "Best Day Ever"), (2, "BDE Bonus"))
        ]
    }
    (cas,) = au.paroles_identiques(par, durees)
    assert cas.nature == nature
    assert ("version non nommée" in cas.libelle) is (nature == au.INFORMATION)


@pytest.mark.parametrize(
    "source_b, relations_b, nature, mention",
    [
        # « It must be » / « Must be me » de The Game : deux pages Genius au même
        # texte, rien ne départage doublon et version → l'humain, au panneau ♊
        # depuis le 2026-11-11 (l'audit n'en garde que l'information).
        ("genius", None, au.INFORMATION, "décision au panneau (♊"),
        # « ’Til I Collapse Freestyle » : remix (Genius) de « Green Lantern ».
        (
            "genius",
            '[{"type": "remix_of", "title": "A", "url": "https://genius.com/X-a-lyrics/"}]',
            au.INFORMATION,
            "liées par Genius",
        ),
        # Un texte HÉRITÉ par notre code d'une autre fiche : il peut être faux.
        ("heritage:1", None, au.ERREUR, None),
    ],
)
def test_paroles_identiques_texte_de_leurs_pages(source_b, relations_b, nature, mention):
    """2026-11-10 : les 7 erreurs de la vague 3 avaient toutes le texte de LEURS
    pages Genius — aucun posé par notre code."""
    texte = "\n".join(
        f"[Couplet {i}]\nligne numéro {i} du texte qui parle de la ville et du temps qui passe"
        for i in range(12)
    )
    fiches = [
        {
            "id": 1,
            "title": "Must be me",
            "genius_id": 1,
            "genius_url": "https://genius.com/X-a-lyrics",
            "relationships": None,
            "lyrics": texte,
            "lyrics_source": "genius",
            "artiste": "The Game",
        },
        {
            "id": 2,
            "title": "It must be",
            "genius_id": 2,
            "genius_url": "https://genius.com/X-b-lyrics",
            "relationships": relations_b,
            "lyrics": texte,
            "lyrics_source": source_b,
            "artiste": "The Game",
        },
    ]
    (cas,) = au.paroles_identiques({1: fiches}, {1: {"deezer": 239}})
    assert cas.nature == nature
    assert mention is None or mention in cas.libelle


def test_deux_pages_au_meme_texte_au_panneau(data_manager, isha):
    """2026-11-11 : « It must be » / « Must be me » de The Game, une page sans
    durée par identifiant — la décision de fusion est au ♊, que la branche
    « paroles + durée » ne voyait pas."""
    from src.services import revue

    a, t = isha
    autre = Track(title="Bavardage", artist=a)
    autre.genius_id = 4243
    data_manager.save_track(autre)
    texte = "\n".join(
        f"[Couplet {i}]\nligne numéro {i} du texte qui parle de la ville et du temps qui passe"
        for i in range(12)
    )
    for tid, page in ((t.id, "a"), (autre.id, "b")):
        _sql(
            data_manager,
            "UPDATE tracks SET lyrics = :l, lyrics_source = 'genius', genius_url = :u "
            "WHERE id = :t",
            l=texte,
            u=f"https://genius.com/Isha-{page}-lyrics",
            t=tid,
        )
    audit = au.auditer(data_manager, masquer_justes=False)
    (cas,) = [c for c in audit.cas if c.famille == "revue:meme_enregistrement"]
    assert cas.pistes == [t.id] and "même texte Genius" in cas.libelle
    (info,) = [c for c in audit.cas if c.famille == "paroles_identiques"]
    assert info.nature == au.INFORMATION
    a.tracks = data_manager.discographie_reunie(a)
    (du_panneau,) = [
        c for c in revue.analyser(data_manager, a).actifs if c.detecteur == "meme_enregistrement"
    ]
    data_manager.trancher_cas(a.id, du_panneau.detecteur, du_panneau.cle)
    audit = au.auditer(data_manager, masquer_justes=False)
    assert not [c for c in audit.cas if c.famille == "revue:meme_enregistrement"]


def test_lrc_minute_au_dela_de_la_duree(data_manager, isha):
    """Un LRC qui court après la fin du morceau : l'un des deux est faux, et
    l'audit dit si la durée était confirmée (2026-10-13)."""
    from src.utils.observation import Observation

    _, t = isha
    data_manager.record_discography_observations(
        t.id, [Observation("duration", 38, "deezer"), Observation("duration", 38, "spotify_web")]
    )
    _sql(
        data_manager,
        "UPDATE tracks SET lyrics_synced = '[00:00.00] a\n[03:19.00] b' WHERE id = :t",
        t=t.id,
    )
    (cas,) = [c for c in au.auditer(data_manager, ["Isha"]).cas if c.famille == "lrc_trop_long"]
    assert cas.pistes == [t.id] and "199s" in cas.libelle and "(confirmée)" in cas.libelle
    assert cas.nature == au.ERREUR

    _sql(data_manager, "UPDATE tracks SET lyrics_synced = '[00:30.00] a' WHERE id = :t", t=t.id)
    assert not _familles(au.auditer(data_manager, ["Isha"])).get("lrc_trop_long")


class TestYtmIncoherent:
    """`ytm_incoherent` juge la colonne avec LE calcul de la colonne
    (`track_repository.total_ytm`) : vidéos propres + compteurs du run YTM sans
    mesure exacte (2026-10-20). Il comparait aux seules vidéos : une fiche à
    compteur sans videoId sortait à tort."""

    def test_un_compteur_sans_video_fait_partie_du_total(self, data_manager, isha):
        from src.models import TrackVideo

        _, t = isha
        data_manager.record_ytm_compteurs(t.id, {"_novid_Alb_durag": 1000})
        data_manager.record_track_videos(t.id, [TrackVideo(video_id="a" * 11, views=500)])

        audit = au.auditer(data_manager, ["Isha"], revue=False)

        assert "ytm_incoherent" not in _familles(audit)

    def test_une_colonne_fausse_sort_toujours(self, data_manager, isha):
        from src.models import TrackVideo

        _, t = isha
        data_manager.record_ytm_compteurs(t.id, {"_novid_Alb_durag": 1000})
        data_manager.record_track_videos(t.id, [TrackVideo(video_id="a" * 11, views=500)])
        _sql(data_manager, "UPDATE tracks SET ytm_streams = 9000 WHERE id = :t", t=t.id)

        audit = au.auditer(data_manager, ["Isha"], revue=False)

        (cas,) = [c for c in audit.cas if c.famille == "ytm_incoherent"]
        assert "colonne 9,000 / vidéos et compteurs 1,500" in cas.libelle

    @pytest.mark.parametrize(("verdict", "sort"), [("normal", False), ("indecidable", True)])
    def test_le_verdict_d_une_ligne_soeur_vaut_aussi(self, data_manager, isha, verdict, sort):
        """WZRD « Teleport 2 Me, Jamie », validée chez Kid Cudi (2026-12-24) :
        l'écrivain comptait la vidéo, l'audit criait à l'écart. « Indécidable »
        ne la fait pas compter."""
        from src.models import TrackVideo
        from src.utils.cles_revue import cle_du_cas
        from src.utils.vues_comptees import DETECTEUR

        _, t = isha
        _sql(data_manager, "UPDATE tracks SET genius_id = 64672 WHERE id = :t", t=t.id)
        t.genius_id = 64672
        autre = Artist(name="Kid Cudi")
        autre.id = data_manager.save_artist(autre)
        titre = "Tout autre chose (Official Video)"
        data_manager.trancher_cas(
            autre.id,
            DETECTEUR,
            cle_du_cas(t, {"video_id": "b" * 11, "titre": titre}),
            verdict=verdict,
        )
        data_manager.record_track_videos(
            t.id,
            [
                TrackVideo(video_id="a" * 11, views=5000, source="ytm_album"),
                TrackVideo(video_id="b" * 11, views=2000, source="genius_media", title=titre),
            ],
        )
        _sql(data_manager, "UPDATE tracks SET ytm_streams = 7000 WHERE id = :t", t=t.id)

        familles = _familles(au.auditer(data_manager, ["Isha"], revue=False))

        assert ("ytm_incoherent" in familles) is sort


class TestRecherchePerimee:
    """Une vidéo de la recherche que le score courant refuse : ses vues ne
    comptent pas, et le PANNEAU la montre à trancher (`revue:recherche_perimee`,
    2026-10-29 — c'était une famille de l'audit, comptée deux fois sinon)."""

    def test_la_video_refusee_est_a_trancher(self, data_manager):
        from src.models import TrackVideo

        a = Artist(name="Django")
        a.id = data_manager.save_artist(a)
        t = Track(title="Chaos", artist=a, album="Anthracite")
        t.genius_id = 711
        data_manager.save_track(t)
        vu = {"titre": "Chaos", "artistes": ["Jango Jack"], "album": None}
        data_manager.record_track_videos(
            t.id,
            [TrackVideo(video_id="FC05EcH6dUw", source="search_auto", views=400, recherche=vu)],
        )
        sans_revue = au.auditer(data_manager, ["Django"], revue=False)
        assert "recherche_perimee" not in _familles(sans_revue)
        assert "ytm_incoherent" not in _familles(sans_revue)
        audit = au.auditer(data_manager, ["Django"])
        (cas,) = [c for c in audit.cas if c.famille == "revue:recherche_perimee"]
        # La règle `recherche_perimee` retire ce lien (artiste étranger) au
        # prochain passage du correcteur : à faire par un run (2026-11-10).
        assert cas.nature == au.RUN and "Jango Jack" in cas.libelle
        bloc = au.tableau(audit).split("panneau : à faire par un run")[1].split("── panneau")[0]
        assert "revue:recherche_perimee" in bloc


class TestVideoPartagee:
    """Une vidéo portée par plusieurs fiches n'a qu'UN juge, le panneau
    (`revue.video_partagee`, `revue.partage_a_juger`) : l'audit en comptait 33
    en erreurs que le panneau tenait pour information ou ne voyait pas
    (2026-10-29). L'audit compte le cas du panneau, avec SA nature."""

    @staticmethod
    def _fiches(dm, albums, titres=("KING", "KING"), video_titre="KING"):
        from src.models import TrackVideo

        a = Artist(name="Ye")
        a.id = dm.save_artist(a)
        for i, (titre, album) in enumerate(zip(titres, albums, strict=True)):
            t = Track(title=titre, artist=a, album=album)
            t.genius_id = 900 + i
            dm.save_track(t)
            dm.record_track_videos(
                t.id, [TrackVideo(video_id="g6vAQpxo35g", title=video_titre, views=800)]
            )

    def test_l_audit_compte_le_cas_du_panneau_avec_sa_nature(self, data_manager):
        from src.services import revue

        self._fiches(data_manager, ("BULLY", "VULTURES 1"))
        assert "video_partagee" not in au.FAMILLES
        assert not any(
            "video_partagee" in f for f in _familles(au.auditer(data_manager, ["Ye"], revue=False))
        )

        audit = au.auditer(data_manager, ["Ye"], persistance=False)
        (cas,) = [c for c in audit.cas if "video_partagee" in c.famille]
        artiste = data_manager.get_artist_by_name("Ye")
        artiste.tracks = data_manager.discographie_reunie(artiste)
        (panneau,) = [
            c
            for c in revue.analyser(data_manager, artiste).actifs
            if c.detecteur == "video_partagee"
        ]
        assert (cas.famille, cas.nature) == ("revue:video_partagee", panneau.nature)
        # Deux pages homonymes d'un même artiste : ses vues ne comptent nulle
        # part, rien dans la base ne départage — une information.
        assert panneau.nature == au.INFORMATION and panneau.preuves["homonymes"]

    def test_meme_disque_ni_audit_ni_panneau(self, data_manager):
        """Clip double d'un même album : compté au niveau de l'album
        (décision utilisateur 2026-10-10), un cas pour personne."""
        self._fiches(data_manager, ("BULLY", "BULLY"), ("KING", "Album entier"), "Ye - BULLY")
        audit = au.auditer(data_manager, ["Ye"], persistance=False)
        assert not [c for c in audit.cas if "video_partagee" in c.famille]

    def test_clip_qui_nomme_deux_titres_distincts_n_est_pas_un_cas(self, data_manager):
        """« Prélude avant l'amour / A4 » d'A2H : la vidéo nomme chacune."""
        self._fiches(data_manager, ("L'amour", "A4"), ("Prélude", "A4"), "Ye - Prélude / A4")
        audit = au.auditer(data_manager, ["Ye"], persistance=False)
        assert not [c for c in audit.cas if "video_partagee" in c.famille]


def test_id_de_catalogue_entre_pages_laisse_au_panneau():
    """Spotify / Deezer entre deux PAGES : `revue:id_catalogue_partage` le
    compte (une fois) ; un ISRC, ou une fiche sans page, reste à l'audit."""

    def _r(tid, genius_id, **ids):
        return {
            "id": tid,
            "title": "Famous",
            "artiste": "Kanye West",
            "genius_id": genius_id,
            "spotify_id": None,
            "deezer_id": None,
            "isrc": None,
            "apple_music_id": None,
            **ids,
        }

    par = {1: [_r(1, 10, deezer_id=7, isrc="US1"), _r(2, 11, deezer_id=7, isrc="US1")]}
    assert [c.libelle.split(" ")[0] for c in au.ids_partages(par)] == ["isrc"]
    sans_page = {1: [_r(1, 10, spotify_id="SP"), _r(2, None, spotify_id="SP")]}
    assert [c.libelle.split(" ")[0] for c in au.ids_partages(sans_page)] == ["spotify_id"]


class TestIsrcDUnTitreJoint:
    """2026-11-09, simulé : 5 cas sur 6. Même ISRC, l'un JOINT au bout de son
    titre celui de l'autre, durées par identifiant à ± 2 s : le même
    enregistrement sous deux pages — une décision de fusion, pas une erreur."""

    @staticmethod
    def _par(titre_a, titre_b):
        def r(tid, titre):
            return {
                "id": tid,
                "title": titre,
                "artiste": "Sofiane",
                "genius_id": 100 + tid,
                "spotify_id": None,
                "deezer_id": None,
                "isrc": "FRPJW1600870",
                "apple_music_id": None,
            }

        return {1: [r(1, titre_a), r(2, titre_b)]}

    @pytest.mark.parametrize(
        "titre_a, titre_b",
        [
            ("93 Empire", "#Jesuispasséchezso : Épisode 6 / 93 Empire"),
            # Le titre de l'autre n'est que son SOUS-TITRE entre parenthèses.
            (
                "C’est nous les condés (Police Nationale)",
                "#Jesuispasséchezso : Episode 5 / Police Nationale",
            ),
        ],
    )
    def test_titre_joint_et_memes_durees_decision(self, titre_a, titre_b):
        # La décision est au panneau (`revue:meme_enregistrement`) : plus de cas
        # d'audit, et le juge commun dit la fusion.
        from src.utils.meme_enregistrement import fusion_par_isrc, paires_au_meme_isrc

        par = self._par(titre_a, titre_b)
        durees = {1: {"deezer": 201}, 2: {"spotify_web": 199}}
        assert not au.ids_partages(par, durees)
        ((a, b),) = paires_au_meme_isrc(par[1])
        assert (a["id"], b["id"]) == (1, 2) and fusion_par_isrc(a, b, durees)

    def test_la_fusion_par_l_isrc_est_au_panneau(self, data_manager, isha):
        # « 93 Empire » / « … : Épisode 6 / 93 Empire » : comptée par le panneau,
        # une fois, et « ✓ Normal » retient le non.
        from src.services import revue

        a, t = isha
        autre = Track(title=f"#Jesuispasséchezso : Épisode 6 / {t.title}", artist=a)
        autre.genius_id = 4343
        data_manager.save_track(autre)
        for tid, source, duree in ((t.id, "deezer", 201), (autre.id, "spotify_web", 199)):
            _sql(data_manager, "UPDATE tracks SET isrc = 'FRPJW1600870' WHERE id = :t", t=tid)
            _sql(
                data_manager,
                "INSERT INTO observations (track_id, field, value, source) "
                "VALUES (:t, 'duration', :v, :s)",
                t=tid,
                v=str(duree),
                s=source,
            )
        audit = au.auditer(data_manager)
        (cas,) = [c for c in audit.cas if c.famille == "revue:meme_enregistrement"]
        assert cas.pistes == [t.id] and "ISRC" in cas.libelle and cas.nature == au.DECISION
        assert not [c for c in audit.cas if c.famille == "id_partage"]
        a.tracks = data_manager.discographie_reunie(a)
        (du_panneau,) = [
            c
            for c in revue.analyser(data_manager, a).actifs
            if c.detecteur == "meme_enregistrement"
        ]
        data_manager.trancher_cas(a.id, du_panneau.detecteur, du_panneau.cle)
        audit = au.auditer(data_manager)
        assert not [
            c for c in audit.cas if c.famille.endswith(("meme_enregistrement", "id_partage"))
        ]

    @pytest.mark.parametrize(
        "titre_b, durees",
        [
            # Durées à plus de 2 s : deux enregistrements possibles.
            (
                "#Jesuispasséchezso : Épisode 6 / 93 Empire",
                {1: {"deezer": 201}, 2: {"deezer": 230}},
            ),
            # Sans durée lue par identifiant d'un côté : rien ne le montre.
            ("#Jesuispasséchezso : Épisode 6 / 93 Empire", {1: {"deezer": 201}}),
            # « 24/7 » n'est pas une jointure.
            ("24/7", {1: {"deezer": 201}, 2: {"deezer": 201}}),
            # Même titre (« Tigini (Remix) », deux remix) : rien n'est joint.
            ("93 Empire", {1: {"deezer": 201}, 2: {"deezer": 201}}),
        ],
    )
    def test_sinon_erreur(self, titre_b, durees):
        (cas,) = au.ids_partages(self._par("93 Empire", titre_b), durees)
        assert cas.nature == au.ERREUR

    def test_les_durees_lues_par_identifiant_seulement(self, data_manager, isha):
        """`durees_par_identifiant` ne lit que les catalogues lus par ID."""
        from src.utils.observation import Observation

        _, t = isha
        data_manager.record_discography_observations(
            t.id, [Observation("duration", 201, "deezer"), Observation("duration", 150, "legacy")]
        )
        from contextlib import closing

        with closing(au._connexion(data_manager.db_path)) as c:
            assert au.durees_par_identifiant(c)[t.id] == {"deezer": 201}


@pytest.mark.parametrize(
    "titre, titre_certif, nature",
    [
        # Admis par le juge de la pose (décisions utilisateur du 2026-10-09) :
        # sous-titre, titre coupé par la source, édition, invités entre
        # parenthèses, certif d'une version sur l'original sans fiche de version.
        ("Make Her Say (I Poke Her Face)", "MAKE HER SAY", au.INFORMATION),
        ("L'empire du côté obscur", "L'empire du c", au.INFORMATION),
        ("Je danse le mia", "JE DANSE LE MIA REMAST 2016", au.INFORMATION),
        ("Euphoria", "EUPHORIA (KAASH PAIGE & TRAVIS SCOTT)", au.INFORMATION),
        ("Dolce Camara", "DOLCE CAMARA (SNIGHT B REMIX)", au.INFORMATION),
        # Refusé par le juge : posé avant une règle, pas rejoué.
        ("Life", "TUBA LIFE", au.ERREUR),
        ("Suzy (Live 2006)", "SUZY", au.ERREUR),
    ],
)
def test_certif_admise_par_le_juge_n_est_qu_une_information(titre, titre_certif, nature):
    """Un verdict, un seul endroit (2026-10-29) : l'audit ne compte en erreur
    que ce que `certif_du_morceau` refuse."""
    piste = {
        "id": 1,
        "title": titre,
        "artiste": "X",
        "album": None,
        "release_date": None,
        "primary_artist_name": None,
        "certifications": json.dumps([{"title": titre_certif, "category": "single"}]),
    }
    (cas,) = au.certifs([piste])
    assert cas.nature == nature


def test_la_certif_du_remix_nomme_l_invite_par_son_alias():
    """L'or « NAS / N.T.M. » sur le remix de Nas avec Suprême NTM : l'audit juge avec
    les mêmes noms que la pose, alias compris (2026-12-29)."""
    certif = {
        "title": "AFFIRMATIVE ACTION",
        "artist_name": "NAS / N.T.M.",
        "category": "single",
        "release_date": "1997-01-15",
    }
    piste = {
        "id": 1,
        "artist_id": 1,
        "title": "Affirmative Action (Saint-Denis Style Remix)",
        "artiste": "Suprême NTM",
        "primary_artist_name": "Nas",
        "is_featuring": 1,
        "album": "Best of Nas",
        "release_date": "1996-12-30",
        "certifications": json.dumps([certif]),
    }
    assert [c.famille for c in au.certifs([piste])] == ["certif_version"]
    assert au.certifs([piste], lambda _t: ("Suprême NTM", "N.T.M.")) == []


def test_la_certif_du_generique_de_son_disque_n_est_pas_un_cas():
    """SNEP « INTRO » sur « Intro (Jefe) » : le juge de la pose, partagé ; à une
    autre sortie, c'est l'« Intro » d'un autre disque (2026-12-17)."""

    def cas(sortie):
        certif = {"title": "INTRO", "category": "single", "release_date": sortie}
        return au.certifs(
            [
                {
                    "id": 1,
                    "title": "Intro (Jefe)",
                    "artiste": "Ninho",
                    "album": "Jefe",
                    "release_date": "2021-12-03",
                    "certifications": json.dumps([certif]),
                }
            ]
        )

    assert cas("2021-12-03T00:00:00") == []
    assert [c.nature for c in cas("2015-01-01")] == [au.ERREUR]


@pytest.mark.parametrize(
    "duree, paroles, fausse",
    [
        # L'« Outro » de Di-Meh (12 rappeurs) sous l'audio de 167 s de Népal.
        (167, "mot " * 1350, True),
        # Le même texte à sa vraie durée.
        (330, "mot " * 1350, False),
        # Un rap rapide reste sous le plafond (Flynt, 7,6 mots/s).
        (102, "mot " * 773, False),
        (167, None, False),
        (None, "mot " * 1350, False),
    ],
)
def test_une_duree_trop_courte_pour_ses_paroles(duree, paroles, fausse):
    from src.utils.duree_youtube import trop_courte_pour_les_paroles

    assert trop_courte_pour_les_paroles(duree, paroles) is fausse


@pytest.mark.parametrize(
    "titre, album, segment",
    [
        # Décision utilisateur 2026-10-29 : le segment d'un DJ mix (46 s).
        ("Know No Better [BROHUG Remix] [Mixed]", "Nostalgix at EDC (DJ Mix)", True),
        ("Parking Lot (Mixed)", None, True),
        ("Goosebumps", "Today’s Hits, November 2022 (DJ Mix)", True),
        # « Mixed » hors d'un groupe, ou un autre montage : pas un DJ mix.
        ("Mixed Feelings", None, False),
        ("Know No Better (BROHUG Remix)", "Know No Better (Remixes)", False),
    ],
)
def test_un_segment_de_dj_mix_n_est_pas_juge_au_debit(titre, album, segment):
    from src.utils.duree_youtube import segment_de_dj_mix

    assert segment_de_dj_mix(titre, album) is segment


def test_duree_discogs_dementie_par_deezer_et_apple_hors_critere(data_manager, isha):
    """CORRECTIFS D (2026-10-29) : 33 durées Discogs démenties par Deezer ET
    Apple (B.B. Jacques « Donjon » 170 s pour 134 s). L'erreur est dans la
    tracklist Discogs elle-même (release 24758360 : « Donjon » 2:50, « 2h22 »
    2:14), pas dans le rapprochement par titre ; le run la repose. Discogs est
    FRAGILE (contredit, ne soutient jamais) et 7e des priorités : la colonne
    garde les catalogues, et l'audit ne compte rien au critère."""
    from src.utils.observation import Observation

    _, t = isha
    data_manager.record_discography_observations(
        t.id,
        [
            Observation("duration", 134, "deezer"),
            Observation("duration", 134, "apple_music"),
            Observation("duration", 134, "spotify_web"),
            Observation("duration", 170, "discogs"),
        ],
    )
    with data_manager.engine.connect() as conn:
        colonne = conn.execute(
            text("SELECT duration FROM tracks WHERE id = :t"), {"t": t.id}
        ).scalar()
    assert int(colonne) == 134
    audit = au.auditer(data_manager, ["Isha"])
    assert [c for c in audit.cas if t.id in c.pistes and c.nature in au.NATURES_DU_CRITERE] == []


@pytest.mark.parametrize(
    ("observees", "nature"),
    [
        # BULLY V1 : Discogs contre une vidéo, aucune source qui fait foi.
        ({"discogs": 2711, "youtube_video": 1278}, au.INDECIDABLE),
        ({"legacy": 159}, au.INDECIDABLE),
        ({"apple_music": 167, "lrclib": 327}, au.ERREUR),
        ({"manual": 147}, au.ERREUR),
    ],
)
def test_une_duree_sans_plateforme_est_indecidable(observees, nature):
    """Décision utilisateur 2026-10-31 : un choix entre sources faibles n'est
    pas une erreur démontrable — hors du critère, gardé à l'affichage."""
    assert au._nature_d_une_duree(observees) == nature
    assert au.INDECIDABLE not in au.NATURES_DU_CRITERE


def test_un_cas_tranche_indecidable_reste_compte_hors_critere(isha, data_manager, monkeypatch):
    """Décision utilisateur 2026-10-31 : un cas du panneau qu'aucune donnée ne
    tranche quitte le panneau et le critère, mais l'audit le garde parmi les
    indécidables ; un verdict « normal » le fait disparaître tout à fait."""
    from src.services import revue
    from src.utils.revue_repository import VERDICT_INDECIDABLE

    a, t = isha
    lrc = revue.Cas("lrc_douteux", t.id, "Durag", "LRC douteux", cle="g4242|lrc")
    bpm = revue.Cas("bpm", t.id, "Durag", "BPM en désaccord", cle="g4242|bpm")
    monkeypatch.setattr(
        revue, "analyser", lambda dm, artiste, ctx=None: revue.Revue(actifs=[], masques=[lrc, bpm])
    )
    data_manager.trancher_cas(a.id, "lrc_douteux", lrc.cle, verdict=VERDICT_INDECIDABLE)
    data_manager.trancher_cas(a.id, "bpm", bpm.cle)

    cas = au.a_trancher(data_manager, ["Isha"])

    assert [(c.famille, c.nature) for c in cas] == [("revue:lrc_douteux", au.INDECIDABLE)]
    assert au.INDECIDABLE not in au.NATURES_DU_CRITERE


def test_un_cas_de_fiche_n_est_compte_qu_une_fois(data_manager, isha, monkeypatch):
    """La discographie réunie montre le même cas chez l'artiste, son groupe et
    ses lignes sœurs (16 cas du critère comptés deux ou trois fois, 2026-11-09) :
    une décision, un cas. Un cas d'artiste et une certif restent par artiste."""
    from src.services import revue

    autre = Artist(name="Caballero")
    autre.id = data_manager.save_artist(autre)
    _, t = isha
    partage = [
        revue.Cas("lrc_douteux", t.id, "Durag", "LRC douteux", cle="g4242|lrc"),
        revue.Cas("liens_proposes", None, "Sniper", "formation", cle="artiste|sniper"),
        revue.Cas("certif_date", t.id, "Durag", "certif", cle="g4242|certif"),
    ]
    monkeypatch.setattr(
        revue,
        "analyser",
        lambda dm, artiste, ctx=None: revue.Revue(actifs=list(partage), masques=[]),
    )

    cas = au.a_trancher(data_manager, ["Isha", "Caballero"])

    assert sorted((c.famille, c.artiste) for c in cas) == [
        ("revue:certif_date", "Caballero"),
        ("revue:certif_date", "Isha"),
        ("revue:liens_proposes", "Caballero"),
        ("revue:liens_proposes", "Isha"),
        ("revue:lrc_douteux", "Isha"),
    ]


def test_une_version_au_meme_lrc_et_a_la_meme_duree_est_indecidable():
    """« Just Don't Give A Fuck (EP Version) » 244 s / l'original 242 s : peut-être
    le même audio — le juge de la pose (`lrc_de_l_original`) ne juge pas, l'audit
    ne compte pas d'erreur (2026-11-02). Une durée différente reste une erreur."""
    lrc = "\n".join(f"[00:{i:02d}.00]ligne {i} du couplet" for i in range(40))

    def fiche(id_, titre, duree):
        return {
            "id": id_,
            "title": titre,
            "duration": duree,
            "lyrics": None,
            "lyrics_source": None,
            "lyrics_synced": lrc,
            "lyrics_synced_source": "YouTube Music",
            "genius_id": id_,
            "artiste": "Eminem",
        }

    for duree, nature in ((244, au.INDECIDABLE), (300, au.ERREUR)):
        par = {
            1: [
                fiche(1, "Just Don't Give a Fuck", 242),
                fiche(2, "Just Don't Give A Fuck (EP Version)", duree),
            ]
        }
        (cas,) = [c for c in au.lrc(par) if c.famille == "lrc_version"]
        assert cas.nature == nature


def _fiche_id(tid, artist_id, genius_id, **ids):
    return {
        "id": tid,
        "title": "Gangsta Shit",
        "artist_id": artist_id,
        "artiste": f"A{artist_id}",
        "genius_id": genius_id,
        "spotify_id": None,
        "deezer_id": None,
        "isrc": None,
        "apple_music_id": None,
        "primary_artist_name": None,
        **ids,
    }


class TestIdsPartagesEntreArtistes:
    """2026-11-09 : `ids_partages` ne lit qu'un artiste à la fois."""

    def test_deux_pages_de_deux_artistes_au_meme_id_apple(self):
        """« Lollipop (French Remix) » de Booba sur l'ID Apple du « Lollipop
        (Remix) » de Kanye West : une erreur."""
        pistes = [
            _fiche_id(6550, 1, 7, apple_music_id="1440737575"),
            _fiche_id(8873, 2, 5463611, apple_music_id="1440737575"),
        ]
        (cas,) = au.ids_partages_entre_artistes(pistes)
        assert (cas.famille, cas.nature, cas.pistes) == (
            "id_partage_artistes",
            au.ERREUR,
            [6550, 8873],
        )

    def test_une_fiche_sans_page_a_l_isrc_d_une_page_d_un_autre(self):
        """« Gangsta Shit » d'Isha, sans page, à l'ISRC de la page d'Aketo : une
        ligne sœur non reliée — une décision, pas une donnée fausse."""
        pistes = [
            _fiche_id(9746, 1, None, isrc="FXR142300075"),
            _fiche_id(21707, 2, 9183723, isrc="fxr142300075 "),
        ]
        (cas,) = au.ids_partages_entre_artistes(pistes)
        assert (cas.famille, cas.nature) == ("soeur_non_reliee", au.DECISION)
        assert "soeur_non_reliee" in au.FAMILLES_DECISION

    def test_la_piste_d_un_autre_sur_son_disque_n_est_pas_a_relier(self):
        """« Echelon Music » de Suikon Blaz AD sur le disque de Vald : la page ne
        crédite pas Vald (0 / 15 au détail Genius, 2026-12-21)."""
        page = _fiche_id(53811, 2, 3484579, isrc="X")
        autre = _fiche_id(46897, 1, None, isrc="X", primary_artist_name="Suikon Blaz AD")
        cas = au.ids_partages_entre_artistes([page, autre])
        assert [c.nature for c in cas] == [au.INFORMATION]
        assert au.sans_informations_justes(cas) == []
        # Au nom de l'artiste, ou sous un autre titre : à décider.
        for champs in ({"primary_artist_name": "A1"}, {"title": "Supa Bad"}):
            (cas,) = au.ids_partages_entre_artistes([page, {**autre, **champs}])
            assert cas.nature == au.DECISION

    @pytest.mark.parametrize(
        "pistes",
        [
            # Lignes sœurs : même page.
            [_fiche_id(1, 1, 10, isrc="X"), _fiche_id(2, 2, 10, isrc="X")],
            # Deux fiches sans page : la piste vue chez chaque artiste crédité.
            [_fiche_id(1, 1, None, deezer_id=5), _fiche_id(2, 2, None, deezer_id=5)],
            # Un même artiste : `ids_partages` le compte.
            [_fiche_id(1, 1, 10, isrc="X"), _fiche_id(2, 1, 11, isrc="X")],
            # Deux pages chez A, leurs sœurs chez B (« 93 Empire », Sofiane et
            # Kalash Criminel) : vu par `ids_partages` chez chacun.
            [
                _fiche_id(1, 1, 10, isrc="X"),
                _fiche_id(2, 1, 11, isrc="X"),
                _fiche_id(3, 2, 10, isrc="X"),
                _fiche_id(4, 2, 11, isrc="X"),
            ],
        ],
    )
    def test_ce_qui_n_est_pas_un_cas(self, pistes):
        assert au.ids_partages_entre_artistes(pistes) == []

    def test_spotify_entre_pages_lues_ensemble_laisse_au_panneau(self):
        """Deux fiches qu'une même fenêtre du panneau lit (`lus_ensemble`) : il
        juge l'ID Spotify (`id_catalogue_partage`) ; un ISRC n'y est pas jugé,
        il reste à l'audit."""
        pistes = [
            _fiche_id(1, 1, 10, spotify_id="SP", isrc="X"),
            _fiche_id(2, 2, 11, spotify_id="SP", isrc="X"),
        ]
        cas = au.ids_partages_entre_artistes(pistes, [{1, 2}])
        assert [c.libelle.split(" ")[0] for c in cas] == ["isrc"]
        # Lues chacune dans sa fenêtre : aucune ne voit l'autre.
        assert len(au.ids_partages_entre_artistes(pistes, [{1}, {2}])) == 2

    def test_la_regle_exacte_du_panneau_groupe_et_collectif(self, data_manager):
        """2026-11-10 : un lien de formation ne suffit pas. Un groupe apporte
        tous ses morceaux au membre ; un collectif, seulement ceux où le membre
        est présent — sans lui, le panneau ne voit pas la paire, l'audit la
        compte."""
        from src.models import ArtistRelation, Credit, CreditRole

        def artiste(nom):
            a = Artist(name=nom)
            a.id = data_manager.save_artist(a)
            return a

        def fiche(a, titre, gid, sid, credits=()):
            t = Track(title=titre, artist=a)
            t.genius_id = gid
            t.credits = [Credit(name=n, role=r) for n, r in credits]
            data_manager.save_track(t)
            _sql(data_manager, "UPDATE tracks SET spotify_id = :s WHERE id = :t", s=sid, t=t.id)
            return t

        membre = artiste("Lucio Bukowski")
        collectif = artiste("L'Animalerie")
        groupe = artiste("Groupe")
        fiche(membre, "Solo A", 1, "SP_A")
        fiche(collectif, "Sans lui", 2, "SP_A")
        fiche(membre, "Solo B", 3, "SP_B")
        fiche(collectif, "Avec lui", 4, "SP_B", [("Lucio Bukowski", CreditRole.WRITER)])
        fiche(membre, "Solo C", 5, "SP_C")
        fiche(groupe, "Du groupe", 6, "SP_C")
        data_manager.record_artist_relations(
            membre.id,
            [
                ArtistRelation(
                    related_name="L'Animalerie", kind="member_of", formation="collectif"
                ),
                ArtistRelation(related_name="Groupe", kind="member_of", formation="groupe"),
            ],
        )
        audit = au.auditer(data_manager, revue=False, persistance=False)
        vus = [c.libelle.split(" ")[1] for c in audit.cas if c.famille == "id_partage_artistes"]
        assert vus == ["SP_A"]

    def test_base_entiere_seulement(self, data_manager, isha):
        _, t = isha
        swing = Artist(name="Swing")
        swing.id = data_manager.save_artist(swing)
        autre = Track(title="Autre", artist=swing)
        autre.genius_id = 999
        data_manager.save_track(autre)
        for tid in (t.id, autre.id):
            _sql(data_manager, "UPDATE tracks SET apple_music_id = '42' WHERE id = :t", t=tid)
        entiere = au.auditer(data_manager, revue=False, persistance=False)
        assert _familles(entiere).get("id_partage_artistes") == 1
        par_artiste = au.auditer(data_manager, ["Isha"], revue=False, persistance=False)
        assert "id_partage_artistes" not in _familles(par_artiste)


def _certif(titre, titre_certif, categorie="single"):
    return {
        "id": 1,
        "title": titre,
        "artiste": "X",
        "album": None,
        "release_date": None,
        "primary_artist_name": None,
        "certifications": json.dumps(
            [{"title": titre_certif, "category": categorie, "body": "SNEP"}]
        ),
    }


class TestFamillesNues:
    """2026-11-09 : six familles de l'audit qu'aucun test ne nommait."""

    def test_duree_paroles(self, data_manager, isha):
        """L'« Outro » de Di-Meh sous les 167 s de Népal : 1 350 mots en 167 s."""
        a, t = isha
        rapide = Track(title="Rapide", artist=a)
        data_manager.save_track(rapide)
        for tid, duree in ((t.id, 167), (rapide.id, 330)):
            _sql(
                data_manager,
                "UPDATE tracks SET duration = :d, lyrics = :p, lyrics_source = 'genius' "
                "WHERE id = :t",
                d=duree,
                p="mot " * 1350,
                t=tid,
            )
        # Les mêmes paroles venues de YTM ne sont pas un oracle.
        _sql(
            data_manager,
            "UPDATE tracks SET lyrics_source = 'ytmusic', duration = 100 WHERE id = :t",
            t=rapide.id,
        )
        audit = au.auditer(data_manager, ["Isha"], revue=False, persistance=False)
        (cas,) = [c for c in audit.cas if c.famille == "duree_paroles"]
        assert cas.pistes == [t.id] and cas.nature == au.ERREUR
        assert cas.libelle.endswith("167s, 1350 mots")

    def test_des_paroles_heritees_ne_dementent_pas_deux_catalogues(self, data_manager, isha):
        """« Le monde de demain (Live à Paris-Bercy 2008) », 34 s (2026-11-25)."""
        from src.utils.observation import Observation

        _, t = isha
        regle = au.paroles_heritees_hors_debit
        deux = {"deezer": 34, "apple_music": 35}
        assert regle("heritage:1", 34, deux)
        assert not regle("genius", 34, deux)
        assert not regle("heritage:1", 34, {"deezer": 34, "youtube": 34, "manual": 34})
        assert not regle("heritage:1", 34, {"deezer": 34, "apple_music": 238})

        def cas_apres(source):
            _sql(
                data_manager,
                "UPDATE tracks SET duration = 34, lyrics = :p, lyrics_source = :s WHERE id = :t",
                p="mot " * 540,
                s=source,
                t=t.id,
            )
            audit = au.auditer(data_manager, ["Isha"], revue=False, persistance=False)
            return [c for c in audit.cas if c.famille == "duree_paroles"]

        assert cas_apres("heritage:1")
        data_manager.record_discography_observations(
            t.id,
            [Observation("duration", 34, "deezer"), Observation("duration", 34, "apple_music")],
        )
        assert cas_apres("heritage:1") == []
        assert cas_apres("genius")

    def test_un_segment_de_mixtape_decide_n_est_pas_juge_au_debit(self, data_manager, isha):
        """The Game « I'm From The Ghetto » (2026-11-14) : 73 s sur une mixtape
        avec un DJ, Genius transcrit le morceau entier (847 mots)."""
        from src.utils import corrections_fiches as cf

        a, t = isha
        _sql(
            data_manager,
            "UPDATE tracks SET duration = 73, lyrics = :p, lyrics_source = 'genius' WHERE id = :t",
            p="mot " * 847,
            t=t.id,
        )
        assert cf.memoriser_segment_de_mixtape(t) and cf.segment_de_mixtape(t)
        audit = au.auditer(data_manager, ["Isha"], revue=False, persistance=False)
        assert not [c for c in audit.cas if c.famille == "duree_paroles"]
        assert cf.oublier_segment_de_mixtape(t) and not cf.segment_de_mixtape(t)
        audit = au.auditer(data_manager, ["Isha"], revue=False, persistance=False)
        assert [c.pistes for c in audit.cas if c.famille == "duree_paroles"] == [[t.id]]

    def test_un_cas_d_audit_tranche_indecidable_sort_du_critere(self, data_manager, isha):
        """Future « Like I Never Left » (2026-12-07) : 1 549 s sur Spotify seul,
        jugé indécidable à la main. Le cas reste compté, hors critère ; ses
        preuves changent, il revient."""
        from src.utils import corrections_fiches as cf
        from src.utils.observation import Observation

        a, t = isha
        _sql(data_manager, "UPDATE tracks SET duration = 1549 WHERE id = :t", t=t.id)
        data_manager.record_discography_observations(
            t.id, [Observation("duration", 1549, "spotify_web")]
        )

        def cas():
            audit = au.auditer(data_manager, ["Isha"], revue=False, persistance=False)
            return [c for c in audit.cas if c.famille == "duree_aberrante"]

        (avant,) = cas()
        assert avant.nature == au.ERREUR
        assert cf.memoriser_cas_d_audit_indecidable(t, avant.famille, avant.libelle)
        assert [c.nature for c in cas()] == [au.INDECIDABLE]
        _sql(data_manager, "UPDATE tracks SET duration = 1600 WHERE id = :t", t=t.id)
        assert [c.nature for c in cas()] == [au.ERREUR]
        _sql(data_manager, "UPDATE tracks SET duration = 1549 WHERE id = :t", t=t.id)
        assert cf.oublier_cas_d_audit_indecidable(t, avant.famille, avant.libelle)
        assert [c.nature for c in cas()] == [au.ERREUR]

    def test_streams_double(self, data_manager, isha):
        """Le même compteur Spotify sur deux pages aux titres sans parenté."""
        a, t = isha
        autre = Track(title="Bavardage", artist=a)
        autre.genius_id = 4243
        data_manager.save_track(autre)
        for tid in (t.id, autre.id):
            _sql(data_manager, "UPDATE tracks SET spotify_streams = 123456 WHERE id = :t", t=tid)
        audit = au.auditer(
            data_manager, ["Isha"], revue=False, persistance=False, masquer_justes=False
        )
        (cas,) = [c for c in audit.cas if c.famille == "streams_double"]
        assert sorted(cas.pistes) == sorted([t.id, autre.id]) and "123,456" in cas.libelle
        # Sous 1 000 streams, un compteur égal ne dit rien.
        for tid in (t.id, autre.id):
            _sql(data_manager, "UPDATE tracks SET spotify_streams = 900 WHERE id = :t", t=tid)
        audit = au.auditer(
            data_manager, ["Isha"], revue=False, persistance=False, masquer_justes=False
        )
        assert "streams_double" not in _familles(audit)

    @pytest.mark.parametrize(
        "albums, ids, nature, fin",
        [
            # Même disque seul : un doublon à fusionner — une décision, au
            # panneau ♊ depuis le 2026-11-11 (l'audit n'en garde que l'information).
            (
                ("Caravelle", "Caravelle"),
                ("A" * 22, "B" * 22),
                au.INFORMATION,
                "décision au panneau (♊",
            ),
            # Le même ID Spotify sur les deux fiches : une donnée fausse.
            (("X", "Y"), ("A" * 22, "A" * 22), au.ERREUR, "ID Spotify partagé"),
            # Aucun autre signal (« Vrai » / « Demolition man ») : le hasard.
            (("X", "Y"), ("A" * 22, "B" * 22), au.INFORMATION, "égalité de hasard"),
        ],
    )
    def test_streams_double_second_signal(self, data_manager, isha, albums, ids, nature, fin):
        """2026-11-09, simulé sur 4 cas ; la condition « page lue » abandonnée
        (un compteur se récolte normalement dans la ligne d'une autre page)."""
        from contextlib import closing

        a, t = isha
        autre = Track(title="Bavardage", artist=a)
        autre.genius_id = 4243
        data_manager.save_track(autre)
        for tid, album, sid in ((t.id, albums[0], ids[0]), (autre.id, albums[1], ids[1])):
            _sql(
                data_manager,
                "UPDATE tracks SET spotify_streams = 123456, album = :a, spotify_id = :s "
                "WHERE id = :t",
                a=album,
                s=sid,
                t=tid,
            )
        with closing(au._connexion(data_manager.db_path)) as c:
            par = au._par_artiste(au._pistes(c, [a.id]))
            (cas,) = [x for x in au.streams(c, par) if x.famille == "streams_double"]
        assert cas.nature == nature and fin in cas.libelle

    def _meme_compteur_meme_disque(self, data_manager, isha, places=None, durees=(201, 201)):
        a, t = isha
        autre = Track(title="Bavardage", artist=a)
        autre.genius_id = 4243
        data_manager.save_track(autre)
        for tid, sid, duree in ((t.id, "A" * 22, durees[0]), (autre.id, "B" * 22, durees[1])):
            _sql(
                data_manager,
                "UPDATE tracks SET spotify_streams = 823933, album = 'Caravelle', "
                "spotify_id = :s WHERE id = :t",
                s=sid,
                t=tid,
            )
            _sql(
                data_manager,
                "INSERT INTO observations (track_id, field, value, source) "
                "VALUES (:t, 'duration', :v, 'deezer')",
                t=tid,
                v=str(duree),
            )
        if places:
            _sql(
                data_manager,
                "INSERT INTO releases (id, artist_id, title, identity_key) "
                "VALUES (77, :a, 'Caravelle', 'caravelle')",
                a=a.id,
            )
            for tid, n in zip((t.id, autre.id), places, strict=True):
                _sql(
                    data_manager,
                    "INSERT INTO release_tracks (release_id, track_id, track_number) "
                    "VALUES (77, :t, :n)",
                    t=tid,
                    n=n,
                )
        return a, t, autre

    @pytest.mark.parametrize(
        "places, durees, fin",
        [
            # Règle 3 (2026-11-11) : « Calypso I » n° 6 et « Calypso II » n° 15
            # de *Caravelle* — deux morceaux, Spotify leur montre le même compteur.
            ((6, 15), (164, 164), "deux places du disque"),
            # Des durées par identifiant à plus de 2 s : deux enregistrements.
            (None, (201, 230), "deux enregistrements"),
        ],
    )
    def test_meme_compteur_deux_morceaux_pour_information(
        self, data_manager, isha, places, durees, fin
    ):
        from contextlib import closing

        a, _, _ = self._meme_compteur_meme_disque(data_manager, isha, places, durees)
        with closing(au._connexion(data_manager.db_path)) as c:
            par = au._par_artiste(au._pistes(c, [a.id]))
            (cas,) = [x for x in au.streams(c, par) if x.famille == "streams_double"]
        assert cas.nature == au.INFORMATION and fin in cas.libelle
        assert not data_manager.fusions_a_decider([t["id"] for t in par[a.id]])

    def test_meme_compteur_meme_disque_est_au_panneau(self, data_manager, isha):
        """« À la vibe et mektoub » / « A la vibe & mektoub » de Keny Arkana
        (2026-11-11) : la décision de fusion est au ♊, « ✓ Normal » retient le non."""
        from src.services import revue

        a, t, autre = self._meme_compteur_meme_disque(data_manager, isha)
        audit = au.auditer(data_manager, masquer_justes=False)
        (cas,) = [c for c in audit.cas if c.famille == "revue:meme_enregistrement"]
        assert cas.pistes == [t.id] and "compteur Spotify" in cas.libelle
        assert cas.nature == au.DECISION
        (info,) = [c for c in audit.cas if c.famille == "streams_double"]
        assert info.nature == au.INFORMATION
        a.tracks = data_manager.discographie_reunie(a)
        (du_panneau,) = [
            c
            for c in revue.analyser(data_manager, a).actifs
            if c.detecteur == "meme_enregistrement"
        ]
        assert du_panneau.preuves["autres"] == [autre.id]
        data_manager.trancher_cas(a.id, du_panneau.detecteur, du_panneau.cle)
        audit = au.auditer(data_manager, masquer_justes=False)
        assert not [c for c in audit.cas if c.famille == "revue:meme_enregistrement"]

    @pytest.mark.parametrize(
        "piste, famille",
        [
            (_certif("Durag", "Durag", "album"), "certif_album"),
            # Mots EN PLUS dans le titre certifié.
            (_certif("Life", "TUBA LIFE"), "certif_plus_long"),
            # La certif de l'original sur une version à descripteur.
            (_certif("Suzy (Live 2006)", "SUZY"), "certif_version"),
            (_certif("Durag", "Bandana"), "certif_autre"),
        ],
    )
    def test_familles_de_certifs(self, piste, famille):
        (cas,) = au.certifs([piste])
        assert cas.famille == famille and "SNEP" in cas.libelle

    def test_certif_au_bon_titre_ou_echo_n_est_pas_un_cas(self):
        echo = _certif("Durag", "Bandana")
        echo["certifications"] = json.dumps([{"title": "Bandana", "echo": True}])
        assert au.certifs([_certif("Durag (feat. X)", "DURAG"), echo]) == []

    def test_echec_mal_classe(self, data_manager, isha):
        """Une absence (« pas de paroles ») ou une annulation rangée en `crash` ;
        un vrai plantage n'en est pas un, et un (morceau, source) compte une fois."""
        _, t = isha
        for source, issue, message in (
            ("lrclib", "crash", "Pas de paroles trouvées"),
            ("genius", "crash", "CancelledError()"),
            ("deezer", "crash", "KeyError: 'data'"),
            ("ytmusic", "absent", "aucun résultat"),
        ):
            _sql(
                data_manager,
                "INSERT INTO source_track_failures (track_id, source_key, flow, issue, message, "
                "n_echecs) VALUES (:t, :s, 'credits', :i, :m, 1)",
                t=t.id,
                s=source,
                i=issue,
                m=message,
            )
        audit = au.auditer(data_manager, ["Isha"], revue=False, persistance=False)
        cas = sorted(c.libelle for c in audit.cas if c.famille == "echec_mal_classe")
        assert len(cas) == 2
        assert "genius crash : CancelledError()" in cas[0]
        assert "lrclib crash : Pas de paroles" in cas[1]

    def test_echec_perpetuel(self, data_manager, isha):
        """2026-11-26 : 270 recherches Spotify en « timeout » à chaque run depuis
        le 15/10, que rien ne montrait. Un cas par source ; un échec isolé
        (panne d'un jour) n'en est pas un."""
        a, t = isha
        u = Track(title="Autre", artist=a)
        u.genius_id = 4343
        data_manager.save_track(u)
        for tid, source, n in (
            (t.id, "spotify_embed", 5),
            (u.id, "spotify_embed", 3),
            (u.id, "lrclib", 1),
        ):
            _sql(
                data_manager,
                "INSERT INTO source_track_failures (track_id, source_key, flow, issue, message, "
                "n_echecs) VALUES (:t, :s, 'identite', 'timeout', 'aucune page', :n)",
                t=tid,
                s=source,
                n=n,
            )
        audit = au.auditer(data_manager, ["Isha"], revue=False, persistance=False)
        (cas,) = [c for c in audit.cas if c.famille == "echec_perpetuel"]
        assert sorted(cas.pistes) == sorted([t.id, u.id])
        assert "spotify_embed (identite) timeout : 2 fiche(s)" in cas.libelle
        assert "jusqu'à 5" in cas.libelle
        assert cas.nature == au.ERREUR

    def test_une_page_desactivee_n_est_pas_un_echec_perpetuel(self, data_manager, isha):
        """Aucun run ne relit une page désactivée : son échec ne se solde jamais
        (2026-11-26, 22 pages d'Eminem restées en échec LRCLIB)."""
        from src.utils.disabled_tracks_manager import DisabledTracksManager

        a, t = isha
        _sql(
            data_manager,
            "INSERT INTO source_track_failures (track_id, source_key, flow, issue, message, "
            "n_echecs) VALUES (:t, 'lrclib', 'enrichment', 'unreachable', 'x', 5)",
            t=t.id,
        )
        DisabledTracksManager().desactiver("Isha", [t.id], "page_vide", "manuel")
        audit = au.auditer(data_manager, ["Isha"], revue=False, persistance=False)
        assert not [c for c in audit.cas if c.famille == "echec_perpetuel"]


def test_date_ancienne_pour_information(data_manager, isha):
    """2026-11-09 : « Lacrimosa » 1792 (juste), « Suicide » 1861 chez Kanye West
    (douteux) — montrés avec leurs sources, hors critère."""
    from src.utils.observation import Observation

    a, t = isha
    recente = Track(title="Récente", artist=a)
    data_manager.save_track(recente)
    data_manager.record_discography_observations(
        t.id, [Observation("release_date", "1861-01-01", "genius")]
    )
    data_manager.record_discography_observations(
        recente.id, [Observation("release_date", "1950-03-01", "deezer")]
    )
    audit = au.auditer(data_manager, ["Isha"], revue=False)
    (cas,) = [c for c in audit.cas if c.famille == "date_ancienne"]
    assert cas.pistes == [t.id] and cas.nature == au.INFORMATION
    assert "1861-01-01 (genius 1861-01-01)" in cas.libelle
    assert "date_ancienne" in au.FAMILLES_HORS_CRITERE
    assert audit.critere() == 0


class TestDisqueHomonymeParLeProfil:
    """2026-11-09 : un ID Spotify ne prouve l'artiste d'un disque que si son
    embed crédite un profil CONNU de l'artiste (simulé : neutre, 22 / 22)."""

    @staticmethod
    def _p(i, spotify=None):
        return {
            "id": i,
            "artist_id": 1,
            "artiste": "Anton Serra",
            "title": f"Piste {i}",
            "album": "Flute and Piano",
            "genius_id": None,
            "spotify_id": spotify,
            "primary_artist_name": None,
        }

    @pytest.mark.parametrize("prouve, cas", [(True, 0), (False, 1)])
    def test_un_id_ne_suffit_que_s_il_credite_un_profil_connu(self, prouve, cas):
        pistes = [self._p(0), self._p(1), self._p(2, "x")]
        assert len(au.disques_homonymes(pistes, lambda aid, sid: prouve)) == cas

    @staticmethod
    def _embed(*uris):
        import json as _json

        entity = {
            "type": "track",
            "name": "Piste",
            "artists": [{"name": f"A{u}", "uri": f"spotify:artist:{u}"} for u in uris],
            "duration": 200000,
        }
        data = {"props": {"pageProps": {"state": {"data": {"entity": entity}}}}}
        return (
            '<script id="__NEXT_DATA__" type="application/json">' + _json.dumps(data) + "</script>"
        ).encode()

    def test_juge_par_l_embed_du_brut(self, data_manager, isha):
        from contextlib import closing

        from src.persistence import brut

        a, _ = isha
        _sql(data_manager, "UPDATE artists SET spotify_id = 'PROFIL' WHERE id = :a", a=a.id)
        for sid, uri in (("BON", "PROFIL"), ("AUTRE", "HOMONYME")):
            brut.consigner(
                "spotify_embed",
                f"https://open.spotify.com/embed/track/{sid}",
                200,
                self._embed(uri),
            )
        brut.fermer()
        with closing(au._connexion(data_manager.db_path)) as c:
            juge, embed_lu = au.juge_des_ids_spotify(c)
            assert juge(a.id, "BON") is True
            assert juge(a.id, "AUTRE") is False
            assert juge(a.id, "JAMAIS_LU") is False
            assert embed_lu("BON") and not embed_lu("JAMAIS_LU")
            # Un artiste sans profil connu ne se juge pas à l'URI.
            assert juge(a.id + 999, "AUTRE") is True

    def test_profil_d_un_alias_confirme(self, data_manager, isha):
        from contextlib import closing

        a, _ = isha
        alias = Artist(name="Isha Alias")
        data_manager.save_artist(alias)
        _sql(data_manager, "UPDATE artists SET spotify_id = 'ALIAS' WHERE name = 'Isha Alias'")
        _sql(
            data_manager,
            "INSERT INTO artist_relations (artist_id, related_name, kind, status) "
            "VALUES (:a, 'Isha Alias', 'alias', 'confirmed')",
            a=a.id,
        )
        with closing(au._connexion(data_manager.db_path)) as c:
            assert "ALIAS" in au.profils_spotify_connus(c)[a.id]


@pytest.mark.parametrize(
    "titre, cas",
    [
        ("Boulbi (Instrumental)", 1),
        # « (Version Instrumentale) » : le juge le dit instrumental.
        ("Boulbi (Version Instrumentale)", 1),
        # Un mot du titre, pas un descripteur : ni un instrumental, ni un cas.
        ("Mon instru va craquer", 0),
    ],
)
def test_instrumental_lrc_juge_le_titre_comme_le_constat(titre, cas):
    """2026-11-09 : plus d'expression régulière nue, le juge du constat."""
    piste = {
        "id": 1,
        "title": titre,
        "artiste": "Booba",
        "instrumental": 0,
        "lyrics": "",
        "lyrics_synced": "[00:01.00] la",
        "lyrics_synced_source": "lrclib",
    }
    assert len(au.instrumentaux([piste])) == cas


class TestTeteFabriquee:
    """2026-11-07 : le scraper ajoutait « : <artiste de la ligne> » aux têtes
    de section (« [Couplet 1 : Booba] » sur « Fenwick » de Niro). L'invariant
    appelle le juge du rattrapage (`utils.tetes_de_paroles`), sans le brut."""

    def _paroles(self, dm, t, paroles, principal="Niro", feat=False):
        _sql(
            dm,
            "UPDATE tracks SET lyrics = :p, lyrics_source = 'genius', "
            "primary_artist_name = :pr, is_featuring = :f WHERE id = :t",
            p=paroles,
            pr=principal,
            f=feat,
            t=t.id,
        )

    def test_le_nom_de_la_ligne_ajoute_a_la_tete_d_un_autre(self, data_manager, isha):
        _, t = isha
        self._paroles(data_manager, t, "[Couplet 1 : Isha]\nun\n[Refrain : Isha]\ndeux")
        audit = au.auditer(data_manager, ["Isha"], revue=False)
        (cas,) = [c for c in audit.cas if c.famille == "tete_fabriquee"]
        assert cas.pistes == [t.id] and cas.nature == au.ERREUR
        assert "[Couplet 1 : Isha] → [Couplet 1 : Niro] (+1)" in cas.libelle
        assert "tete_fabriquee" in au.INVARIANTS

    def test_une_page_qui_nomme_elle_meme_les_interpretes(self, data_manager, isha):
        """« [Couplet 2 : Niro] » : la page attribue elle-même, rien à dire."""
        _, t = isha
        self._paroles(data_manager, t, "[Couplet 1 : Isha]\nun\n[Couplet 2 : Niro]\ndeux")
        audit = au.auditer(data_manager, ["Isha"], revue=False)
        assert not [c for c in audit.cas if c.famille == "tete_fabriquee"]

    def test_un_feat_nomme_a_sa_tete(self, data_manager, isha):
        _, t = isha
        self._paroles(data_manager, t, "[Couplet 1 : Isha]\nun", feat=True)
        audit = au.auditer(data_manager, ["Isha"], revue=False)
        assert not [c for c in audit.cas if c.famille == "tete_fabriquee"]


class TestPhotoParDefaut:
    """2026-11-03 : 545 silhouettes grises de Deezer gardées comme photos.
    L'invariant appelle le juge du téléchargement (`est_image_par_defaut`)."""

    @staticmethod
    def _image(chemin, silhouette):
        from PIL import Image

        from src.utils.image_downloader import _SILHOUETTE_8X8

        chemin.parent.mkdir(parents=True, exist_ok=True)
        image = Image.new("L", (8, 8))
        if silhouette:
            image.putdata([v for ligne in _SILHOUETTE_8X8 for v in ligne])
        image.save(chemin)

    def test_photo_de_profil_et_photo_de_personne(self, data_manager, isha):
        a, _ = isha
        dossier = images.DOSSIER_IMAGES
        self._image(dossier / "artistes" / "Isha.png", silhouette=True)
        self._image(dossier / "artistes" / "Laylow.png", silhouette=True)
        self._image(dossier / "artistes" / "Niro.png", silhouette=False)
        data_manager.set_artist_image_path(a.id, "artistes/Isha.png")

        par_artiste = au.auditer(data_manager, ["Isha"], revue=False)
        (cas,) = [c for c in par_artiste.cas if c.famille == "photo_par_defaut"]
        assert cas.artiste == "Isha" and "artistes/Isha.png" in cas.libelle

        base = au.auditer(data_manager, revue=False)
        libelles = sorted(c.libelle for c in base.cas if c.famille == "photo_par_defaut")
        assert libelles == ["photo de personne Laylow.png", "photo de profil artistes/Isha.png"]
        assert "photo_par_defaut" in au.INVARIANTS

    def test_une_vraie_photo_n_est_rien(self, data_manager, isha):
        a, _ = isha
        self._image(images.DOSSIER_IMAGES / "artistes" / "Isha.png", silhouette=False)
        data_manager.set_artist_image_path(a.id, "artistes/Isha.png")
        audit = au.auditer(data_manager, revue=False)
        assert not [c for c in audit.cas if c.famille == "photo_par_defaut"]


class TestPochettePhoto:
    """2026-11-03 : Genius sert la photo d'un artiste crédité comme pochette
    d'un morceau sans pochette. Juge du rattrapage, pas sûr : pour information,
    sur la base entière seulement."""

    @staticmethod
    def _page(page, art, photo):
        from src.persistence import brut

        song = {"id": page, "song_art_image_url": art, "primary_artist": {"image_url": photo}}
        corps = json.dumps({"response": {"song": song}}).encode()
        brut.consigner("genius_api", f"https://api.genius.com/songs/{page}", 200, corps)
        brut.fermer()

    def _fichiers(self, data_manager, isha, date):
        import os

        from src.utils.image_downloader import cover_image_path
        from src.utils.pochettes_photo import CORRECTIF_EXTRACTEUR

        a, t = isha
        autre = Track(title="Ailleurs", artist=a)
        autre.genius_id = 4343
        data_manager.save_track(autre)
        self._page(4242, "https://g/photo.png", "https://g/photo.png")
        self._page(4343, "https://g/pochette.png", "https://g/photo.png")
        for titre in ("Durag", "Ailleurs"):
            fichier = images.DOSSIER_IMAGES / "covers" / cover_image_path("Isha", titre).name
            fichier = fichier.with_suffix(".png")
            fichier.parent.mkdir(parents=True, exist_ok=True)
            fichier.write_bytes(titre.encode())
            quand = CORRECTIF_EXTRACTEUR + date
            os.utime(fichier, (quand, quand))
        return t

    def test_photo_de_l_artiste_en_png(self, data_manager, isha):
        t = self._fichiers(data_manager, isha, -86400)
        base = au.auditer(data_manager, revue=False)
        (cas,) = [c for c in base.cas if c.famille == "pochette_photo"]
        assert cas.pistes == [t.id] and cas.nature == au.INFORMATION
        assert "Isha - Durag.png" in cas.libelle
        assert "pochette_photo" in au.FAMILLES_HORS_CRITERE and base.critere() == 0

        par_artiste = au.auditer(data_manager, ["Isha"], revue=False)
        assert not [c for c in par_artiste.cas if c.famille == "pochette_photo"]

    def test_un_fichier_ecrit_apres_le_correctif_n_est_pas_la_photo(self, data_manager, isha):
        """Les 5 cas du 2026-11-10 (Mac Miller, Swift Guad), écrits les 6 et
        8/11 : l'extracteur refusait déjà la photo, ce sont de vraies pochettes."""
        self._fichiers(data_manager, isha, 86400)
        base = au.auditer(data_manager, revue=False)
        assert not [c for c in base.cas if c.famille == "pochette_photo"]


class TestHorsDuDisque:
    """Vague 3 (2026-11-10) : une fiche rangée sur un disque dont la liste
    Deezer ne la contient pas, sa piste Deezer sur un autre disque (« Tulum,
    México » sur M.A.N, 2026-11-03) — une DÉCISION, que montre le panneau
    « À trancher » (`revue:hors_du_disque`, 2026-11-11) : l'audit la compte par
    lui, sa famille ne garde que l'autre édition du disque (information)."""

    @staticmethod
    def _brut(requete, corps):
        from src.persistence import brut

        brut.consigner("deezer", requete, 200, json.dumps(corps).encode())
        brut.fermer()

    def _disque(self, dm, t, *, album_de_la_piste="Tulum, México", place=None, override=0):
        _sql(
            dm,
            "INSERT INTO releases (id, artist_id, title, deezer_album_id, identity_key) "
            "VALUES (1, :a, 'M.A.N', 10, 'man')",
            a=t.artist.id,
        )
        _sql(
            dm,
            "INSERT INTO release_tracks (release_id, track_id, source, position_source) "
            "VALUES (1, :t, 'genius', :p)",
            t=t.id,
            p=place,
        )
        _sql(
            dm,
            "UPDATE tracks SET deezer_id = 2, album_override = :o WHERE id = :t",
            t=t.id,
            o=override,
        )
        self._brut(
            "https://api.deezer.com/album/10/tracks?limit=100",
            {"data": [{"id": 1, "title": "Bubble Prod", "isrc": "FR1"}]},
        )
        if album_de_la_piste:
            self._brut(
                "https://api.deezer.com/track/2",
                {"id": 2, "album": {"id": 20, "title": album_de_la_piste}},
            )

    @staticmethod
    def _cas(audit):
        """Les décisions, comptées par le panneau."""
        return [c for c in audit.cas if c.famille == "revue:hors_du_disque"]

    @staticmethod
    def _informations(audit):
        return [c for c in audit.cas if c.famille == "hors_du_disque"]

    @staticmethod
    def _du_panneau(dm, a):
        from src.services import revue

        a.tracks = dm.discographie_reunie(a)
        return [c for c in revue.analyser(dm, a).actifs if c.detecteur == "hors_du_disque"]

    def test_piste_sur_un_autre_disque_est_une_decision(self, data_manager, isha):
        _, t = isha
        self._disque(data_manager, t)
        for audit in (au.auditer(data_manager), au.auditer(data_manager, ["Isha"])):
            (cas,) = self._cas(audit)
            assert cas.pistes == [t.id] and cas.nature == au.DECISION
            assert "M.A.N" in cas.libelle and "Tulum, México" in cas.libelle
            assert audit.compte_critere()["revue:hors_du_disque"] == 1
            assert not self._informations(audit)  # compté une seule fois
        assert "hors_du_disque" not in au.FAMILLES_DECISION

    def test_sans_le_panneau_l_audit_ne_compte_plus_la_decision(self, data_manager, isha):
        _, t = isha
        self._disque(data_manager, t)
        audit = au.auditer(data_manager, revue=False)
        assert not self._cas(audit) and not self._informations(audit)

    def test_autre_edition_du_disque_pour_information(self, data_manager, isha):
        _, t = isha
        self._disque(data_manager, t, album_de_la_piste="M.A.N (Deluxe)")
        audit = au.auditer(data_manager, masquer_justes=False)
        (cas,) = self._informations(audit)
        assert cas.nature == au.INFORMATION and not self._cas(audit)
        assert "hors_du_disque" in au.FAMILLES_HORS_CRITERE

    def test_le_non_de_l_utilisateur_est_retenu(self, data_manager, isha):
        from src.services import revue

        a, t = isha
        self._disque(data_manager, t)
        (cas,) = self._du_panneau(data_manager, a)
        assert cas.track_id == t.id and cas.preuves["release_id"] == 1
        data_manager.trancher_cas(a.id, cas.detecteur, cas.cle)
        assert not self._cas(au.auditer(data_manager))
        masques = revue.analyser(data_manager, a).masques
        assert [c.cle for c in masques if c.detecteur == "hors_du_disque"] == [cas.cle]

    def test_sortir_du_disque_delie_et_le_lien_ne_se_repose_pas(self, data_manager, isha):
        # « Tulum, México » : la page Genius range toujours la fiche dans M.A.N.
        from src.models import ReleaseObservation
        from src.services import revue_actions
        from src.utils.corrections_fiches import cle_parution, parutions_refusees

        a, t = isha
        self._disque(data_manager, t)
        _sql(data_manager, "UPDATE tracks SET album = 'M.A.N' WHERE id = :t", t=t.id)
        _sql(
            data_manager,
            "INSERT INTO releases (id, artist_id, title, identity_key) "
            "VALUES (2, :a, 'Tulum, México', 'tulum')",
            a=a.id,
        )
        _sql(
            data_manager,
            "INSERT INTO release_tracks (release_id, track_id, source) VALUES (2, :t, 'deezer')",
            t=t.id,
        )
        (cas,) = self._du_panneau(data_manager, a)
        assert cas.preuves["remplacement"] == 2
        (action,) = revue_actions.actions_pour(cas)
        ctx = revue_actions.ContexteAction(data_manager, a, {x.id: x for x in a.tracks})
        revue_actions.executer(action, ctx, cas)

        def liens():
            with data_manager.engine.connect() as conn:
                return sorted(
                    r[0]
                    for r in conn.exec_driver_sql(
                        "SELECT release_id FROM release_tracks WHERE track_id = ?", (t.id,)
                    )
                )

        assert liens() == [2]
        assert data_manager.album_de_la_fiche(t.id) == ("Tulum, México", 1)
        assert parutions_refusees(ctx.tracks[t.id]) == {cle_parution("M.A.N")}
        data_manager.record_release_observations(
            t.id, [ReleaseObservation(title="M.A.N", source="genius", scope="own")]
        )
        assert liens() == [2]  # refusé : la page Genius ne le repose pas
        assert not self._du_panneau(data_manager, a)
        audit = au.auditer(data_manager)
        assert not self._cas(audit)
        assert not [c for c in audit.cas if c.famille == "refus_vivant"]

    def test_sortir_du_disque_quitte_les_disques_du_meme_titre(self, data_manager, isha):
        # Sadek « All Access » (2026-11-26) : deux « Evolution » ; le refus
        # désigne le titre, la fiche ne doit rester sur aucun des deux.
        from src.services import revue_actions

        a, t = isha
        self._disque(data_manager, t)
        _sql(
            data_manager,
            "INSERT INTO releases (id, artist_id, title, identity_key) "
            "VALUES (2, :a, 'Tulum, México', 'tulum'), (3, :a, 'M.A.N', 'man-genius')",
            a=a.id,
        )
        _sql(
            data_manager,
            "INSERT INTO release_tracks (release_id, track_id, source) "
            "VALUES (2, :t, 'deezer'), (3, :t, 'genius')",
            t=t.id,
        )
        (cas,) = [c for c in self._du_panneau(data_manager, a) if c.preuves["release_id"] == 1]
        (action,) = revue_actions.actions_pour(cas)
        ctx = revue_actions.ContexteAction(data_manager, a, {x.id: x for x in a.tracks})
        revue_actions.executer(action, ctx, cas)
        with data_manager.engine.connect() as conn:
            liens = sorted(
                r[0]
                for r in conn.exec_driver_sql(
                    "SELECT release_id FROM release_tracks WHERE track_id = ?", (t.id,)
                )
            )
        assert liens == [2]
        audit = au.auditer(data_manager)
        assert not [c for c in audit.cas if c.famille == "refus_vivant"]

    def test_sortir_du_disque_delie_aussi_la_ligne_soeur(self, data_manager, isha):
        # Lesram « #Boosté » (2026-11-26) : sortie de « G-31 », sa ligne sœur
        # chez Sheldon y restait — le refus vaut pour l'enregistrement.
        from src.services import revue_actions

        a, t = isha
        self._disque(data_manager, t)
        b = Artist(name="Sheldon")
        b.id = data_manager.save_artist(b)
        s = Track(title="Durag", artist=b)
        s.genius_id = 4242
        data_manager.save_track(s)
        _sql(
            data_manager,
            "INSERT INTO release_tracks (release_id, track_id, source) VALUES (1, :s, 'genius')",
            s=s.id,
        )
        (cas,) = self._du_panneau(data_manager, a)
        (action,) = revue_actions.actions_pour(cas)
        ctx = revue_actions.ContexteAction(data_manager, a, {x.id: x for x in a.tracks})
        revue_actions.executer(action, ctx, cas)
        with data_manager.engine.connect() as conn:
            restants = conn.exec_driver_sql(
                "SELECT track_id FROM release_tracks WHERE release_id = 1 AND track_id IN (?, ?)",
                (t.id, s.id),
            ).fetchall()
        assert restants == []
        audit = au.auditer(data_manager)
        assert not [c for c in audit.cas if c.famille == "refus_vivant"]

    def test_le_disque_refuse_ne_revient_pas_par_son_identifiant(self, data_manager, isha):
        """SCH « Loup noir (A COLORS SHOW) » (2026-11-14) : sortie à la main du
        single « Loup noir », elle y revenait par Apple — l'observation porte un
        autre titre (« … (A COLORS SHOW) - Single »), mais son ID de collection
        était noté sur ce disque. La garde juge le disque OÙ la fiche atterrit."""
        from src.models import ReleaseObservation
        from src.utils.corrections_fiches import memoriser_parution_refusee

        a, t = isha
        self._disque(data_manager, t)
        _sql(data_manager, "DELETE FROM release_tracks WHERE track_id = :t", t=t.id)
        _sql(
            data_manager,
            "INSERT INTO release_identifiers (release_id, artist_id, source, external_id) "
            "VALUES (1, :a, 'apple_music', '77')",
            a=a.id,
        )
        a.tracks = data_manager.discographie_reunie(a)
        memoriser_parution_refusee(next(x for x in a.tracks if x.id == t.id), "M.A.N")
        data_manager.record_release_observations(
            t.id,
            [
                ReleaseObservation(
                    title="M.A.N (Live) - Single",
                    source="apple_music",
                    scope="own",
                    external_release_id=77,
                )
            ],
        )
        with data_manager.engine.connect() as conn:
            assert not conn.exec_driver_sql(
                "SELECT 1 FROM release_tracks WHERE track_id = ? AND release_id = 1", (t.id,)
            ).fetchall()

    def test_la_ligne_soeur_nee_apres_le_refus_ne_revient_pas_sur_le_disque(
        self, data_manager, isha
    ):
        """Future « SOUTH OF FRANCE (REMIX) » (2026-12-06) : sortie de *MIXTAPE
        PLUTO* chez Travis Scott le 26/11, la ligne de Future, née le 4/12 de la
        même page Genius, y était remise par la page — le refus n'était relu
        que sur la ligne de l'artiste qui l'avait posé (`refus_vivant`)."""
        from src.models import ReleaseObservation
        from src.utils.corrections_fiches import memoriser_parution_refusee

        a, t = isha
        self._disque(data_manager, t)
        _sql(data_manager, "DELETE FROM release_tracks WHERE track_id = :t", t=t.id)
        a.tracks = data_manager.discographie_reunie(a)
        memoriser_parution_refusee(next(x for x in a.tracks if x.id == t.id), "M.A.N")
        b = Artist(name="Sheldon")
        b.id = data_manager.save_artist(b)
        s = Track(title="Durag", artist=b)
        s.genius_id = 4242
        data_manager.save_track(s)
        data_manager.record_release_observations(
            s.id, [ReleaseObservation(title="M.A.N", source="genius", scope="own")]
        )
        with data_manager.engine.connect() as conn:
            assert not conn.exec_driver_sql(
                "SELECT 1 FROM release_tracks rt JOIN releases r ON r.id = rt.release_id "
                "WHERE rt.track_id = ? AND r.title = 'M.A.N'",
                (s.id,),
            ).fetchall()
        assert not [
            c for c in au.auditer(data_manager, revue=False).cas if c.famille == "refus_vivant"
        ]

    def test_un_disque_refuse_encore_lie_est_un_refus_vivant(self, data_manager, isha):
        from src.utils.corrections_fiches import memoriser_parution_refusee

        a, t = isha
        self._disque(data_manager, t)
        a.tracks = data_manager.discographie_reunie(a)
        memoriser_parution_refusee(next(x for x in a.tracks if x.id == t.id), "M.A.N")
        (cas,) = [
            c for c in au.auditer(data_manager, revue=False).cas if c.famille == "refus_vivant"
        ]
        assert cas.pistes == [t.id]

    @pytest.mark.parametrize(
        "variante",
        [
            {"album_de_la_piste": None},  # piste Deezer inconnue : indécidable
            {"place": "deezer"},  # placée par un catalogue
            {"override": 1},  # album choisi à la main
        ],
    )
    def test_pas_de_cas(self, data_manager, isha, variante):
        _, t = isha
        self._disque(data_manager, t, **variante)
        audit = au.auditer(data_manager)
        assert not self._cas(audit) and not self._informations(audit)

    def test_dans_la_liste_par_le_titre(self, data_manager, isha):
        _, t = isha
        self._disque(data_manager, t)
        self._brut(
            "https://api.deezer.com/album/10/tracks?limit=100",
            {"data": [{"id": 9, "title": "Durag", "isrc": None}]},
        )
        assert not self._cas(au.auditer(data_manager))

    def test_une_page_desactivee_n_est_pas_jugee(self, data_manager, isha):
        from src.utils.disabled_tracks_manager import DisabledTracksManager

        _, t = isha
        self._disque(data_manager, t)
        DisabledTracksManager().desactiver("Isha", [t.id], "manuel", "manuel")
        assert not self._cas(au.auditer(data_manager))


#: Le détecteur du panneau qui porte la décision de fusion.
CODE_FUSION = "meme_enregistrement"


class TestMemeEnregistrement:
    """Vague 3 (2026-11-10) : deux pages aux titres non équivalents, aux mêmes
    paroles Genius et à la même durée lue par des identifiants différents
    (« Promise Land » / « Promised Land ») — une DÉCISION de fusion, que montre
    le panneau « À trancher » (`revue:meme_enregistrement`) : l'audit la compte
    par lui, sa famille ne garde que la version non nommée (information)."""

    PAROLES = "\n".join(
        f"[Couplet {i}]\nligne {i} du texte qui raconte la rue numéro {i} sans fin"
        for i in range(1, 12)
    )

    def _paire(self, dm, isha, *, durees=(200, 201), paroles_b=None, deezer=(1, 2)):
        a, t = isha
        autre = Track(title="Do Rag", artist=a)
        autre.genius_id = 4343
        dm.save_track(autre)
        for tid, duree, did, texte in (
            (t.id, durees[0], deezer[0], self.PAROLES),
            # Pas tout à fait le même texte : des paroles IDENTIQUES sont
            # déjà une paire de `paroles_identiques`, que la famille ne reprend pas.
            (autre.id, durees[1], deezer[1], paroles_b or self.PAROLES + "\n[Outro]\nfin"),
        ):
            _sql(
                dm,
                "UPDATE tracks SET lyrics = :l, lyrics_source = 'genius', deezer_id = :d "
                "WHERE id = :t",
                l=texte,
                d=did,
                t=tid,
            )
            if duree is not None:
                _sql(
                    dm,
                    "INSERT INTO observations (track_id, field, value, source) "
                    "VALUES (:t, 'duration', :v, 'deezer')",
                    t=tid,
                    v=str(duree),
                )
        return t, autre

    @staticmethod
    def _cas(audit):
        """Les décisions de fusion, comptées par le panneau."""
        return [c for c in audit.cas if c.famille == "revue:meme_enregistrement"]

    @staticmethod
    def _informations(audit):
        return [c for c in audit.cas if c.famille == "meme_enregistrement"]

    def test_memes_paroles_meme_duree_decision_de_fusion(self, data_manager, isha):
        t, _autre = self._paire(data_manager, isha)
        for audit in (au.auditer(data_manager), au.auditer(data_manager, ["Isha"])):
            (cas,) = self._cas(audit)
            assert cas.pistes == [t.id]  # porté par la fiche d'identifiant le plus bas
            assert cas.nature == au.DECISION and "fusionner" in cas.libelle
            assert audit.compte_critere()["revue:meme_enregistrement"] == 1
            assert not self._informations(audit)  # compté une seule fois

    def test_sans_le_panneau_l_audit_ne_compte_plus_la_fusion(self, data_manager, isha):
        self._paire(data_manager, isha)
        audit = au.auditer(data_manager, revue=False)
        assert not self._cas(audit) and not self._informations(audit)

    def test_le_non_de_l_utilisateur_est_retenu(self, data_manager, isha):
        # « INTERLUDE RELOADED » / « interlude » de Vald (2026-11-10) : « ✓ Normal »
        # au panneau, et la paire ne revient ni au panneau ni au critère.
        from src.services import revue

        a, t = isha
        self._paire(data_manager, isha)
        a.tracks = data_manager.discographie_reunie(a)
        (cas,) = [c for c in revue.analyser(data_manager, a).actifs if c.detecteur == CODE_FUSION]
        assert cas.track_id == t.id
        data_manager.trancher_cas(a.id, cas.detecteur, cas.cle)
        assert not self._cas(au.auditer(data_manager))
        masques = revue.analyser(data_manager, a).masques
        assert [c.cle for c in masques if c.detecteur == CODE_FUSION] == [cas.cle]

    def test_autre_duree_version_non_nommee_pour_information(self, data_manager, isha):
        self._paire(data_manager, isha, durees=(200, 260))
        audit = au.auditer(data_manager, masquer_justes=False)
        (cas,) = self._informations(audit)
        assert cas.nature == au.INFORMATION and not self._cas(audit)
        assert "meme_enregistrement" in au.FAMILLES_HORS_CRITERE

    @pytest.mark.parametrize(
        "variante",
        [
            {"durees": (200, None)},  # sans durée d'un côté : indécidable
            {"paroles_b": "\n".join(f"autre texte {i} sans rapport aucun ici" for i in range(30))},
            {"deezer": (1, 1)},  # ID commun : branche identifiant, `id_partage`
        ],
    )
    def test_pas_de_cas(self, data_manager, isha, variante):
        self._paire(data_manager, isha, **variante)
        assert not self._cas(au.auditer(data_manager))

    def test_une_paire_deja_tranchee_par_le_panneau_ne_ressort_pas(self, data_manager, isha):
        a, _ = isha
        _, autre = self._paire(data_manager, isha)
        _sql(
            data_manager,
            "INSERT INTO revue_verdicts (artist_id, detecteur, cle, verdict) "
            "VALUES (:a, 'compteur_partage', :c, 'normal')",
            a=a.id,
            c="g4242|" + json.dumps({"autre": autre.id, "paroles": 0.98}),
        )
        assert not self._cas(au.auditer(data_manager))

    def test_le_verdict_d_une_regle_ne_tranche_pas_la_fusion(self, data_manager, isha):
        # `compteur_partage` dit où compter les streams, pas s'il faut fusionner
        # (« FLORIDA FLOW » / « (Physical Edition) », décision utilisateur 2026-11-10).
        a, _ = isha
        _, autre = self._paire(data_manager, isha)
        _sql(
            data_manager,
            "INSERT INTO revue_verdicts (artist_id, detecteur, cle, verdict, note) "
            "VALUES (:a, 'compteur_partage', :c, 'normal', 'regle:compteur_partage')",
            a=a.id,
            c="g4242|" + json.dumps({"autre": autre.id, "paroles": 0.98}),
        )
        (cas,) = self._cas(au.auditer(data_manager))
        assert cas.nature == au.DECISION

    def test_deux_parties_nommees_ne_sont_pas_un_doublon(self, data_manager, isha):
        # « Keep My Spirit Alive » / « Keep My Spirit Alive pt 2 ».
        t, autre = self._paire(data_manager, isha)
        _sql(
            data_manager,
            "UPDATE tracks SET title = :titre WHERE id = :t",
            titre=f"{t.title} pt 2",
            t=autre.id,
        )
        assert not self._cas(au.auditer(data_manager))

    def test_une_paire_corrigee_a_la_main_ne_ressort_pas(self, data_manager, isha):
        self._paire(data_manager, isha)
        _sql(
            data_manager,
            "INSERT INTO corrections (cle_fiche, artiste, fiche, action, valeur) "
            "VALUES ('g4343', 'Isha', '{\"genius_id\": 4343}', 'version_de', "
            "'{\"genius_id\": 4242}')",
        )
        assert not self._cas(au.auditer(data_manager))


def test_une_intro_courte_datee_par_une_plateforme_n_est_pas_aberrante():
    """« Je vous l'ai dit » d'Oxmo Puccino : 22 s (Deezer), cinq mots, la
    première piste de *L'amour est mort* (2026-11-25)."""
    from src.services.audit import duree_aberrante

    paroles = "[Bruit de pas, une porte claque] Je vous l'ai dit"
    assert not duree_aberrante("Je vous l'ai dit", 22, {"deezer": 22}, paroles)
    assert not duree_aberrante("Je vous l'ai dit", 22, {"deezer": 22}, None, ouverture=True)
    # Ni ouverture ni paroles brèves : toujours suspecte.
    assert duree_aberrante("Je vous l'ai dit", 22, {"deezer": 22}, "mot " * 60)
    # Sans plateforme qui fait foi, l'ouverture ne suffit pas.
    assert duree_aberrante("Je vous l'ai dit", 22, {"youtube_video": 22}, None, ouverture=True)
    # Une autre édition du même enregistrement (le remaster) à la même durée.
    assert not duree_aberrante("X", 22, {"deezer": 22}, "mot " * 60, editions=[23])
    assert duree_aberrante("X", 22, {"deezer": 22}, "mot " * 60, editions=[40])


def test_un_disque_de_versions_de_ses_morceaux_n_est_pas_un_homonyme():
    """Kool Shen *L'avenir est à nous* : live et instrumentaux de morceaux dont
    il a la page (2026-11-24)."""
    from src.services.audit import _disque_de_versions

    fiches = [
        {"title": "Qui suis-je ? (Live)"},
        {"title": "Qui suis-je ? (Instrumental)"},
        {"title": "L'avenir est à nous (Instrumental)"},
        {"title": "Inconnu"},
    ]
    assert _disque_de_versions(fiches, ["Qui suis-je ?", "L’avenir est à nous"])
    assert not _disque_de_versions(fiches, ["Autre chose"])
    assert not _disque_de_versions([{"title": "A"}, {"title": "B"}, {"title": "C"}], ["A"])
