"""Étape 4 (2026-09-24) : une fiche, plusieurs éditions de diffusion.

Décision utilisateur : original, radio edit, clean, explicit, album/single
version et remaster sont UN morceau ; la ligne de la fiche garde les données
de l'original, chaque édition vit dans `track_editions`.
"""

from src.enrichment.observation import Observation
from src.models import Artist, Track
from src.services import editions


def _t(titre, id_=None, secondary_role=None, relationships=None):
    t = Track(title=titre, artist=Artist(name="Kanye West"))
    t.id = id_
    t.secondary_role = secondary_role
    t.relationships = relationships or []
    return t


class TestSocle:
    def test_original_unique(self):
        fiches = [_t("Impossible", 1), _t("Impossible (Radio Edit)", 2)]
        assert editions.socle_de("Impossible (Radio Edit)", fiches).id == 1

    def test_pas_une_edition(self):
        assert editions.socle_de("Impossible (Live)", [_t("Impossible", 1)]) is None

    def test_la_cover_d_un_tiers_n_est_pas_l_original(self):
        """« Runaway » de Kanye et trois covers depuis e36 : l'édition va à Kanye."""
        fiches = [_t("Runaway", 1), _t("Runaway", 2, "Cover"), _t("Runaway", 3, "Cover")]
        assert editions.socle_de("Runaway (Explicit)", fiches).id == 1

    def test_au_sous_titre_pres_a_la_duree(self):
        """Kid Cudi (2026-10-31) : Deezer omet « (The Anthem) » ; la durée de la
        fiche (ou d'une de ses éditions) à 10 s près le confirme."""
        fiche = _t("Man on the Moon (The Anthem)", 1)
        fiche.duration, fiche.durees_editions = 207, ()
        titre = "Man On The Moon (Album Version Explicit)"
        assert editions.socle_au_sous_titre_pres(titre, 211, [fiche]) is fiche
        assert editions.socle_au_sous_titre_pres(titre, 260, [fiche]) is None
        assert editions.socle_au_sous_titre_pres(titre, None, [fiche]) is None
        fiche.durees_editions = (258,)
        assert editions.socle_au_sous_titre_pres(titre, 260, [fiche]) is fiche
        autre = _t("Man on the Moon (Remix)", 2)
        autre.duration, autre.durees_editions = 211, ()
        assert editions.socle_au_sous_titre_pres(titre, 211, [autre]) is None  # une version
        homonyme = _t("Man on the Moon (Moonshot)", 3)
        homonyme.duration, homonyme.durees_editions = 211, ()
        assert editions.socle_au_sous_titre_pres(titre, 211, [fiche, homonyme]) is None

    def test_chez_le_membre_l_original_du_groupe_a_un_role_secondaire(self):
        """André 3000 (2026-12-02) : chez le membre, l'original d'OutKast porte
        un rôle (« Lead Vocals »), comme les reprises de tiers (« Writer ») ;
        sans autre départage, « Ms. Jackson (Radio Mix) » restait une fiche à
        part. L'interprète principal de l'édition désigne son original."""
        fiches = [_t("Ms. Jackson", 1, "Writer"), _t("Ms. Jackson", 2, "Writer")]
        fiches.append(_t("Ms. Jackson", 3, "Lead Vocals"))
        fiches[0].primary_artist_name = "Hell Or Highwater"
        fiches[1].primary_artist_name = "The Vines"
        fiches[2].primary_artist_name = "OutKast"
        assert editions.socle_de("Ms. Jackson (Radio Mix)", fiches, principal="Outkast").id == 3
        assert editions.socle_de("Ms. Jackson (Radio Mix)", fiches) is None
        assert editions.socle_de("Ms. Jackson (Radio Mix)", fiches, principal="Hole") is None

    def test_deux_originaux_ne_tranche_pas(self):
        fiches = [_t("Intro", 1), _t("Intro", 2)]
        assert editions.socle_de("Intro (Clean)", fiches) is None

    def test_l_edition_d_un_remix_va_au_remix(self):
        fiches = [_t("Boulbi", 1), _t("Boulbi (Jaykill & SubLife Remix)", 2)]
        socle = editions.socle_de("Boulbi (Jaykill & SubLife Remix) (Radio Edit)", fiches)
        assert socle.id == 2


def test_absorber_garde_l_original_et_note_l_edition(data_manager):
    a = Artist(name="Kanye West")
    a.id = data_manager.save_artist(a)
    socle = Track(title="Impossible", artist=a, duration=240)
    socle.genius_id = 1
    socle.id = data_manager.save_track(socle)
    radio = Track(title="Impossible (Radio Edit)", artist=a, duration=198)
    radio.genius_id = 2
    radio.id = data_manager.save_track(radio)
    data_manager.upsert_observations(radio.id, [Observation("duration", 198, "deezer")])

    assert editions.absorber(data_manager, socle, radio)

    (fiche,) = data_manager.get_artist_tracks(a.id)
    assert fiche.id == socle.id and fiche.duration == 240  # l'original garde SA durée
    (e,) = data_manager.get_track_editions(socle.id)
    assert (e["label"], e["duration"], e["genius_id"]) == ("Radio Edit", 198, 2)
    # La page Genius absorbée n'est pas recréée par l'import.
    assert data_manager.get_artist_edition_genius_ids(a.id) == {2}


def test_absorber_consigne_la_fusion(data_manager):
    """2026-11-22 : 130 fusions d'édition (fin d'étape discographie, one-shot du
    10/11) sans ligne `fusionner_dans` — ni exportées, ni lues par les juges."""
    from src.utils import corrections_fiches as cf

    a = Artist(name="Sofiane")
    a.id = data_manager.save_artist(a)
    socle = Track(title="93 Empire", artist=a, duration=251)
    socle.genius_id = 2817838
    socle.id = data_manager.save_track(socle)
    episode = Track(title="#Jesuispasséchezso : Épisode 6 / 93 Empire", artist=a, duration=251)
    episode.genius_id = 2973005
    episode.id = data_manager.save_track(episode)

    assert editions.absorber(data_manager, socle, episode)

    assert cf.genius_ids_absorbes("Sofiane") == {2973005}
    assert cf.charger()["Sofiane"] == [
        {"fiche": {"genius_id": 2973005}, "fusionner_dans": {"genius_id": 2817838}}
    ]


def test_absorber_les_editions_de_la_discographie(data_manager):
    """Branché en fin d'étape discographie (2026-11-02) : 40 pages d'édition
    chez Eminem. Un original absent n'est jamais deviné ; à blanc, rien ne bouge."""
    a = Artist(name="Eminem")
    a.id = data_manager.save_artist(a)
    for gid, titre in ((1, "Stan"), (2, "Stan (Clean)"), (3, "Crushed (Clean Radio Edit)")):
        t = Track(title=titre, artist=a)
        t.genius_id = gid
        data_manager.save_track(t)
    fiches = data_manager.get_artist_tracks(a.id)

    absorbees, sans = editions.absorber_les_editions(data_manager, fiches, appliquer=False)
    assert [(f.title, s.title) for f, s in absorbees] == [("Stan (Clean)", "Stan")]
    assert [f.title for f in sans] == ["Crushed (Clean Radio Edit)"]
    assert len(data_manager.get_artist_tracks(a.id)) == 3

    editions.absorber_les_editions(data_manager, fiches)
    restantes = {t.title for t in data_manager.get_artist_tracks(a.id)}
    assert restantes == {"Stan", "Crushed (Clean Radio Edit)"}
    assert data_manager.get_artist_edition_genius_ids(a.id) == {2}


def test_une_seconde_source_complete_l_edition(data_manager):
    a = Artist(name="Kanye West")
    a.id = data_manager.save_artist(a)
    tid = data_manager.save_track(Track(title="Impossible", artist=a))
    data_manager.record_track_edition(tid, "Radio Edit", source="kworb", spotify_id="SPR")
    data_manager.record_track_edition(
        tid, "Radio Edit", source="deezer", duration=198, spotify_id="X"
    )
    (e,) = data_manager.get_track_editions(tid)
    assert (e["source"], e["spotify_id"], e["duration"]) == ("kworb", "SPR", 198)


def test_deplacer_une_edition_vers_sa_fiche(data_manager):
    """« Suzy (Version radio) » notée sur la démo « Suzy » revient à « Suzy
    2003 » ; une édition du même libellé déjà là n'est pas écrasée."""
    a = Artist(name="Diam’s")
    a.id = data_manager.save_artist(a)
    demo = data_manager.save_track(Track(title="Suzy", artist=a))
    suzy = data_manager.save_track(Track(title="Suzy 2003", artist=a))
    autre = data_manager.save_track(Track(title="Marine", artist=a))
    data_manager.record_track_edition(demo, "Version radio", source="deezer", duration=223)
    data_manager.record_track_edition(autre, "Version radio", source="deezer", duration=200)

    assert data_manager.deplacer_edition(demo, "Version radio", suzy)
    assert data_manager.get_track_editions(demo) == []
    (e,) = data_manager.get_track_editions(suzy)
    assert (e["label"], e["duration"]) == ("Version radio", 223)

    assert not data_manager.deplacer_edition(autre, "Version radio", suzy)
    assert [e["duration"] for e in data_manager.get_track_editions(autre)] == [200]
    assert not data_manager.deplacer_edition(demo, "Version radio", suzy)  # plus rien à déplacer


def test_retirer_une_edition_posee_a_tort(data_manager):
    """Les pages Deezer de l'EP (#12092) notées en édition de « La Gamberge -
    Live 2006 » (#8199) partent ; l'autre édition et l'autre fiche restent."""
    a = Artist(name="Diam’s")
    a.id = data_manager.save_artist(a)
    album = data_manager.save_track(Track(title="La Gamberge - Live 2006", artist=a))
    ep = data_manager.save_track(Track(title="La Gamberge (Live 2006; Version EP)", artist=a))
    for fiche in (album, ep):
        data_manager.record_track_edition(
            fiche, "Dans Ma Bulle Edition Collector", source="deezer", deezer_id=3113153
        )
    data_manager.record_track_edition(album, "Radio Edit", source="deezer", duration=150)

    assert data_manager.retirer_edition(album, "Dans Ma Bulle Edition Collector")
    assert [e["label"] for e in data_manager.get_track_editions(album)] == ["Radio Edit"]
    assert len(data_manager.get_track_editions(ep)) == 1
    assert data_manager.fiches_portant_page_deezer(a.id, 3113153) == {ep}
    assert not data_manager.retirer_edition(album, "Dans Ma Bulle Edition Collector")


def test_fiches_portant_page_deezer_id_principal_et_edition(data_manager):
    a = Artist(name="Diam’s")
    a.id = data_manager.save_artist(a)
    ep = Track(title="La Gamberge (Live 2006; Version EP)", artist=a)
    ep.deezer_id = 3437202
    ep.id = data_manager.save_track(ep)
    autre = data_manager.save_track(Track(title="Marine", artist=a))
    data_manager.record_track_edition(autre, "Live", source="deezer", deezer_id=3437202)
    assert data_manager.fiches_portant_page_deezer(a.id, 3437202) == {ep.id, autre}
    assert data_manager.fiches_portant_page_deezer(a.id, 1) == set()


class TestVersionsLiees:
    def test_par_relation_et_par_souche(self):
        suzy = _t("Suzy", 1)
        live = _t("Suzy (Live 2006)", 2)
        cover = _t("Sucy", 3, "Cover", [{"type": "cover_of", "track_id": 1}])
        remix = _t("Suzy (DJ Remix)", 4)
        autre = _t("Marine", 5)
        liees = editions.versions_liees(suzy, [suzy, live, cover, remix, autre])
        assert {(f.id, n) for f, n in liees} == {(2, "version"), (3, "cover"), (4, "remix")}

    def test_par_la_page_genius_de_la_relation(self):
        """Une relation lue chez Genius n'a pas de `track_id` : elle vise la
        fiche par sa page — le socle ne lie pas « Day N Night » à « Day ‘N’
        Nite » (2026-10-26)."""
        original = _t("Day ‘N’ Nite", 1)
        original.genius_url = "https://genius.com/Kid-cudi-day-n-nite-lyrics"
        reprise = _t(
            "Day N Night",
            2,
            relationships=[
                {"type": "cover_of", "url": "https://genius.com/kid-cudi-day-n-nite-lyrics/"}
            ],
        )
        sample = _t(
            "Autre",
            3,
            relationships=[{"type": "samples", "url": original.genius_url}],
        )
        liees = editions.versions_liees(original, [original, reprise, sample])
        assert [(f.id, n) for f, n in liees] == [(2, "cover")]

    def test_l_original_qui_reprend_son_instrumental_ne_s_affiche_pas_chez_lui(self):
        """Genius : « Boulbi » cover_of « Boulbi (Instrumental) ». L'original ne
        s'affiche pas en « reprise » de son instrumental."""
        instru = _t("Boulbi (Instrumental)", 1)
        instru.genius_url = "https://genius.com/Booba-boulbi-instrumental-lyrics"
        original = _t("Boulbi", 2, relationships=[{"type": "cover_of", "url": instru.genius_url}])
        assert editions.versions_liees(instru, [instru, original]) == []

    def test_sans_page_genius_la_relation_sans_track_id_ne_vise_rien(self):
        original = _t("Day ‘N’ Nite", 1)
        reprise = _t("Day N Night", 2, relationships=[{"type": "cover_of", "url": None}])
        assert editions.versions_liees(original, [original, reprise]) == []


class TestGardeeParLeTitre:
    """♊ « Noter en édition » : la fiche gardée est celle dont le titre porte
    l'indice qui la distingue (décision utilisateur 2026-11-19) ; une édition de
    diffusion va toujours sur l'original."""

    def test_l_invite_d_un_remix_distingue(self):
        assert editions.gardee_par_le_titre("W.T.P. (Remix)", "W.T.P. (ft. Yelawolf) (Remix)") == 1

    def test_l_annee_d_un_live_distingue(self):
        assert editions.gardee_par_le_titre("Suzy (Live 2006)", "Suzy (Live)") == 0

    def test_l_edition_de_diffusion_va_sur_l_original(self):
        assert editions.gardee_par_le_titre("Impossible (Radio Edit)", "Impossible") == 1

    def test_deux_titres_sans_indice_a_l_humain(self):
        assert editions.gardee_par_le_titre("Promise Land", "Promised Land") is None
        assert editions.gardee_par_le_titre("Bonjour", "bonjour") is None


class TestEditionsDuGroupe:
    """Big Boi (2026-12-02) : « Sole Sunday (Dirty Mix) », édition de
    « Sole Sunday » chez OutKast, était recréée en fiche chez le membre — dont
    la discographie réunie lit déjà celle du groupe."""

    def _dm(self, relations):
        from types import SimpleNamespace

        editions_par_artiste = {1: {11}, 131: {36307}, 7: {99}}
        return SimpleNamespace(
            get_artist_edition_genius_ids=lambda a: set(editions_par_artiste.get(a, set())),
            get_artist_relations=lambda a: relations,
            get_artist_by_name=lambda nom: SimpleNamespace(id=7) if nom == "Collectif" else None,
        )

    def _rel(self, nom, formation, related_artist_id=None):
        from types import SimpleNamespace

        return SimpleNamespace(
            kind="member_of",
            formation=formation,
            related_name=nom,
            related_artist_id=related_artist_id,
        )

    def test_les_editions_du_groupe_sont_absorbees_chez_le_membre(self):
        from src.services.discographie import editions_absorbees

        dm = self._dm([self._rel("OutKast", "groupe", 131)])
        assert editions_absorbees(dm, Artist(name="Big Boi", id=1)) == {11, 36307}

    def test_pas_celles_d_un_collectif(self):
        from src.services.discographie import editions_absorbees

        dm = self._dm([self._rel("Collectif", "collectif")])
        assert editions_absorbees(dm, Artist(name="Big Boi", id=1)) == {11}
