"""Les règles de validation d'un morceau (refonte du 2026-09-22).

Chaque test GÈLE une décision prise par l'utilisateur, avec la mesure qui l'a
motivée quand il y en a une. Module pur : ni base, ni réseau, ni Tk.
"""

import pytest

from src.models import Artist, Track
from src.models.track import Credit, CreditRole
from src.utils import track_validation as tv
from src.utils.inedits import constat_a_ecrire
from src.utils.title_matching import cle_album


def morceau(**kw):
    """Un morceau VALIDE, que chaque test abîme sur un seul point."""
    t = Track(
        title=kw.pop("title", "Titre"),
        artist=Artist(name=kw.pop("artiste", "A2H")),
        release_date=kw.pop("release_date", "2021-06-15"),
        duration=kw.pop("duration", 203),
    )
    t.id = kw.pop("id", 1)
    t.album = kw.pop("album", "Bipolaire")
    t.lyrics.text = kw.pop("lyrics", "des paroles")
    t.lyrics.present = bool(t.lyrics.text)
    t.lyrics.synced = kw.pop("synced", "[00:01.00] la")
    t.lyrics.instrumental = kw.pop("instrumental", None)
    t.audio.bpm = kw.pop("bpm", 142)
    t.audio.key, t.audio.mode = kw.pop("key", "C"), kw.pop("mode", "Major")
    t.spotify_id = kw.pop("spotify_id", "0000000000000000000000")
    t.streams.spotify_streams = kw.pop("sp", 1000)
    t.streams.ytm_streams = kw.pop("yt", 500)
    t.spotify_id_checked_at = kw.pop("checked", None)
    t.isrc = kw.pop("isrc", None)
    t.unreleased = kw.pop("unreleased", None)
    for nom, role in kw.pop("credits", [("P", CreditRole.PRODUCER), ("W", CreditRole.WRITER)]):
        t.add_credit(Credit(name=nom, role=role))
    assert not kw, f"paramètres inconnus : {sorted(kw)}"
    return t


def contexte(types_albums=None, types_morceaux=None, desactives=()):
    return tv.Contexte(
        desactives=frozenset(desactives),
        types_par_album=types_albums or {},
        types_par_morceau=types_morceaux or {},
    )


#: La clé du catalogue : « Bipolaire » normalisé.
ALBUM = cle_album("Bipolaire")


class TestBase:
    def test_un_morceau_complet_est_valide(self):
        constat = tv.evaluer(morceau(), contexte({ALBUM: "album"}))
        assert constat.verdict is tv.Verdict.VALIDE and constat.icone == "✅"
        assert constat.manques == () and constat.compte_a_valider

    @pytest.mark.parametrize(
        ("champ", "manque"),
        [
            ("release_date", tv.Manque.DATE),
            ("duration", tv.Manque.DUREE),
            ("bpm", tv.Manque.BPM),
        ],
    )
    def test_une_absence_suffit_a_rendre_incomplet(self, champ, manque):
        constat = tv.evaluer(morceau(**{champ: None}), contexte({ALBUM: "album"}))
        assert constat.verdict is tv.Verdict.INCOMPLET and manque in constat.manques

    def test_key_ou_musical_key(self):
        t = morceau(key=None, mode=None)
        assert tv.Manque.KEY_MODE in tv.evaluer(t).manques
        t.audio.musical_key = "Do majeur"
        assert tv.Manque.KEY_MODE not in tv.evaluer(t).manques


class TestCredits:
    """Décision utilisateur : producteur + auteur, toute source. Exiger la
    concordance Genius↔Discogs ne couvrirait que 1 311 morceaux sur 9 766."""

    def test_producteur_seul_est_incomplet(self):
        t = morceau(credits=[("P", CreditRole.PRODUCER)])
        assert tv.Manque.CREDITS in tv.evaluer(t).manques

    def test_auteur_seul_est_incomplet(self):
        t = morceau(credits=[("W", CreditRole.WRITER)])
        assert tv.Manque.CREDITS in tv.evaluer(t).manques

    def test_compositeur_vaut_auteur(self):
        t = morceau(credits=[("P", CreditRole.PRODUCER), ("C", CreditRole.COMPOSER)])
        assert tv.credits_valides(t)

    def test_des_credits_DISCOGS_SEULS_valident(self):
        """Discogs ne référence ni freestyles ni lives, mais quand il est là,
        il vaut Genius : la source n'entre pas dans la règle."""
        t = morceau(credits=[])
        t.add_credit(Credit(name="P", role=CreditRole.PRODUCER, source="discogs"))
        t.add_credit(Credit(name="W", role=CreditRole.WRITER, source="discogs"))
        assert tv.credits_valides(t)

    def test_le_croisement_est_AFFICHE_jamais_exige(self):
        t = morceau(credits=[])
        t.add_credit(Credit(name="P", role=CreditRole.PRODUCER, source="genius"))
        t.add_credit(Credit(name="W", role=CreditRole.WRITER, source="genius"))
        constat = tv.evaluer(t, contexte({ALBUM: "album"}))
        # Pas de Discogs : valide quand même, simplement pas « confirmé ».
        assert constat.verdict is tv.Verdict.VALIDE and not constat.credits_confirmes
        t.add_credit(Credit(name="Graveur", role=CreditRole.OTHER, source="discogs"))
        assert tv.evaluer(t, contexte({ALBUM: "album"})).credits_confirmes


class TestParoles:
    def test_album_et_ep_exigent_les_timestamps(self):
        for type_disque in ("album", "ep"):
            t = morceau(synced=None)
            assert tv.Manque.TIMESTAMPS in tv.evaluer(t, contexte({ALBUM: type_disque})).manques

    @pytest.mark.parametrize("type_disque", ["single", "compile"])
    def test_single_et_compilation_ne_les_exigent_pas(self, type_disque):
        t = morceau(synced=None)
        constat = tv.evaluer(t, contexte({ALBUM: type_disque}))
        assert tv.Manque.TIMESTAMPS not in constat.manques
        assert constat.verdict is tv.Verdict.VALIDE

    def test_un_morceau_sans_disque_se_contente_du_texte(self):
        """2 330 morceaux sont dans ce cas : on n'est pas extrait d'un disque
        qu'on n'a pas."""
        t = morceau(album=None, synced=None)
        assert tv.evaluer(t).verdict is tv.Verdict.VALIDE

    def test_un_freestyle_sur_un_disque_n_exige_pas_les_timestamps(self):
        """Un Planète Rap regroupé dans une compilation reste un freestyle."""
        for titre, album in (
            ("Grünt #33", "Grünt"),
            ("Freestyle", "Planète Rap PLK #Polak"),
            ("Rentre dans le Cercle - Épisode 9", "Rentre dans le Cercle - Saison 1"),
        ):
            t = morceau(title=titre, album=album, synced=None)
            ctx = contexte({cle_album(album): "album"})
            assert tv.Manque.TIMESTAMPS not in tv.evaluer(t, ctx).manques, titre

    def test_type_inconnu_n_exige_pas_et_le_DIT(self):
        """2 374 parutions n'ont aucun type : un ⚠️ qu'on ne sait pas justifier
        serait perpétuel, et se taire rendrait le trou invisible."""
        t = morceau(synced=None)
        constat = tv.evaluer(t, contexte({ALBUM: None}))
        assert tv.Manque.TIMESTAMPS not in constat.manques
        assert any("nature du disque" in d for d in constat.details)

    def test_un_disque_inconnu_de_la_carte_est_aussi_un_doute(self):
        constat = tv.evaluer(morceau(synced=None), contexte({}))
        assert tv.Manque.TIMESTAMPS not in constat.manques
        assert any("nature du disque" in d for d in constat.details)

    def test_le_catalogue_des_parutions_prime_sur_l_album_repere(self):
        """Il sait qu'un enregistrement vit sur plusieurs disques."""
        t = morceau(synced=None)
        ctx = contexte({ALBUM: "single"}, types_morceaux={1: "album"})
        assert tv.Manque.TIMESTAMPS in tv.evaluer(t, ctx).manques

    def test_invite_sur_l_album_d_un_autre_pas_de_timestamps(self):
        """1 462 fiches exigeaient les timestamps de l'album d'un AUTRE (2026-09-30)."""
        t = morceau(synced=None)
        ctx = tv.Contexte(types_par_album={ALBUM: "album"}, invite=frozenset({1}))
        constat = tv.evaluer(t, ctx)
        assert tv.Manque.TIMESTAMPS not in constat.manques
        assert any("invité sur le disque d'un autre" in d for d in constat.details)

    def test_le_catalogue_de_ses_disques_prime_sur_l_invitation(self):
        """Le catalogue ne connaît que ses disques propres : *Black Album* de
        Lunatic reste un album de Booba même si Genius le dit invité."""
        t = morceau(synced=None)
        ctx = tv.Contexte(types_par_morceau={1: "album"}, invite=frozenset({1}))
        assert tv.Manque.TIMESTAMPS in tv.evaluer(t, ctx).manques

    def test_paroles_absentes_partout(self):
        t = morceau(lyrics=None, synced=None)
        assert tv.Manque.PAROLES in tv.evaluer(t, contexte({ALBUM: "single"})).manques

    def test_un_instrumental_constate_est_valide_sans_rien(self):
        t = morceau(lyrics=None, synced=None, instrumental=True)
        constat = tv.evaluer(t, contexte({ALBUM: "album"}))
        assert constat.verdict is tv.Verdict.VALIDE
        assert any("instrumental" in d for d in constat.details)


class TestAlbumAffiche:
    """Décision utilisateur 2026-09-30 : un single n'est pas nommé dans la
    colonne Album. Seul le type du distributeur décide."""

    def test_un_single_type_n_est_pas_affiche(self):
        t = morceau(title="Nobody", album="Nobody")
        assert tv.album_affiche(t, contexte({cle_album("Nobody"): "single"})) == ""
        assert t.album == "Nobody"  # la donnée ne bouge pas

    @pytest.mark.parametrize("type_disque", ["album", "ep", "compile", None])
    def test_le_reste_est_affiche(self, type_disque):
        t = morceau()
        assert tv.album_affiche(t, contexte({ALBUM: type_disque})) == "Bipolaire"

    def test_un_titre_egal_au_disque_ne_prouve_rien(self):
        """*Rétina* est le titre phare d'un vrai EP de 8 titres."""
        t = morceau(title="Rétina", album="Rétina")
        assert tv.album_affiche(t, contexte({cle_album("Rétina"): "ep"})) == "Rétina"
        assert tv.album_affiche(t, contexte({})) == "Rétina"

    def test_sans_disque(self):
        assert tv.album_affiche(morceau(album=None), contexte()) == ""


class TestStreams:
    def test_les_deux_plateformes_servies(self):
        assert tv.streams_valides(morceau())

    def test_youtube_est_toujours_exige(self):
        assert not tv.streams_valides(morceau(yt=None))

    def test_absence_spotify_CONSTATEE_les_vues_suffisent(self):
        t = morceau(spotify_id=None, sp=None, checked="2026-09-20T10:00:00")
        assert tv.streams_valides(t)

    def test_jamais_cherche_n_est_pas_une_absence(self):
        assert not tv.streams_valides(morceau(spotify_id=None, sp=None, checked=None))

    def test_un_isrc_sans_identifiant_trahit_une_resolution_ratee(self):
        t = morceau(spotify_id=None, sp=None, checked="2026-09-20T10:00:00", isrc="FRX")
        assert not tv.streams_valides(t)


class TestHorsDuCompte:
    def test_un_desactive_ne_compte_pas(self):
        constat = tv.evaluer(morceau(id=7, bpm=None), contexte(desactives={7}))
        assert constat.verdict is tv.Verdict.DESACTIVE and constat.icone == "❌"
        assert not constat.compte_a_valider and constat.manques == ()

    def test_un_inedit_ne_compte_pas_et_porte_le_cadenas(self):
        constat = tv.evaluer(morceau(unreleased=True, bpm=None, lyrics=None))
        assert constat.verdict is tv.Verdict.INEDIT and constat.icone == "🔒"
        assert not constat.compte_a_valider and constat.manques == ()

    def test_le_geste_humain_prime_sur_le_constat(self):
        """Un inédit qu'on a désactivé reste ❌."""
        constat = tv.evaluer(morceau(id=7, unreleased=True), contexte(desactives={7}))
        assert constat.verdict is tv.Verdict.DESACTIVE

    def test_un_tri_etat_a_None_n_est_pas_un_inedit(self):
        assert not tv.est_inedit(morceau(unreleased=None))
        assert not tv.est_inedit(morceau(unreleased=False))

    def test_une_date_future_sans_trace_est_un_inedit(self):
        """Décision utilisateur 2026-12-25 : 63 fiches datées par Genius seul. La date
        reste, rien ne s'écrit ; un ID Spotify, ou le jour venu, lève le verdict."""
        from datetime import date, timedelta

        from src.utils.participation import est_inedit

        demain = (date.today() + timedelta(days=1)).isoformat()
        hier = (date.today() - timedelta(days=1)).isoformat()
        annonce = {"unreleased": None, "sp": None, "spotify_id": None}
        for juge in (tv.est_inedit, est_inedit):
            assert juge(morceau(release_date=demain, **annonce))
            assert not juge(morceau(release_date=hier, **annonce))
            assert not juge(morceau(release_date=None, **annonce))
            assert not juge(morceau(release_date=demain, **{**annonce, "spotify_id": "S"}))
        # Le constat écrit ne vient, lui, que de Genius.
        assert constat_a_ecrire(morceau(release_date=demain, **annonce)) is None

    def test_une_sortie_future_est_a_venir(self):
        """Django, BEN plg (2026-09-30) : l'album annoncé ne doit rien réclamer."""
        from datetime import date, timedelta

        demain = (date.today() + timedelta(days=1)).isoformat()
        constat = tv.evaluer(morceau(release_date=demain, bpm=None, lyrics=None, yt=None))
        assert constat.verdict is tv.Verdict.A_VENIR and constat.icone == "📅"
        assert not constat.compte_a_valider and constat.manques == ()
        assert "sortie prévue le" in constat.details[0]

    def test_a_venir_passe_avant_sans_info(self):
        """La page d'un morceau annoncé est vide PAR NATURE : pas 🕳️."""
        from datetime import date, timedelta

        t = morceau(
            release_date=(date.today() + timedelta(days=17)).isoformat(),
            album=None,
            lyrics=None,
            synced=None,
            spotify_id=None,
            sp=None,
            credits=[],
        )
        t.lyrics.scraped_at = "2026-09-29 06:38:01"
        t.last_scraped = "2026-09-29 06:38:01"
        assert tv.evaluer(t).verdict is tv.Verdict.A_VENIR

    @pytest.mark.parametrize(
        ("valeur", "attendu"),
        [
            ("2026-10-16", "2026-10-16"),  # l'album de Django
            ("2026-09-30", None),  # le jour même : sorti
            ("2021-06-15", None),
            ("2026", None),  # précision année : borne basse, jamais « à venir »
            ("2027", "2027-01-01"),
            (None, None),
        ],
    )
    def test_sortie_a_venir(self, valeur, attendu):
        from datetime import date

        t = morceau(release_date=valeur)
        assert tv.sortie_a_venir(t, aujourd_hui=date(2026, 9, 30)) == attendu

    def test_le_geste_humain_prime_sur_la_sortie_future(self):
        from datetime import date, timedelta

        t = morceau(id=7, release_date=(date.today() + timedelta(days=5)).isoformat())
        assert tv.evaluer(t, contexte(desactives={7})).verdict is tv.Verdict.DESACTIVE

    def test_une_icone_distincte_par_verdict(self):
        assert set(tv.ICONES) == set(tv.Verdict)
        assert len(set(tv.ICONES.values())) == len(tv.Verdict)


def test_une_fiche_mal_formee_ne_casse_pas_la_table():
    class _Cassee:
        title = "X"

    constat = tv.evaluer(_Cassee())
    assert constat.verdict is tv.Verdict.INCOMPLET
    assert any("Validation impossible" in d for d in constat.details)


class TestRemixeurProducteur:
    """2026-10-14 (WIP « producteur des remix ») : le remixeur EST le
    producteur d'un remix — mesuré, quand MusicBrainz connaît le remixeur d'un
    remix nommé, c'est celui du titre, 10 fois sur 10."""

    def _t(self, titre, *credits):
        t = Track(title=titre, artist=Artist(name="Booba"))
        t.credits = [Credit(name=n, role=r, source="genius") for n, r in credits]
        return t

    def test_remix_avec_remixeur_et_auteur_est_valide(self):
        t = self._t(
            "Dolce Camara (Snight B Remix)",
            ("Snight B", CreditRole.REMIXER),
            ("Booba", CreditRole.WRITER),
        )
        assert tv.credits_valides(t)

    def test_le_remixeur_ne_produit_pas_un_original(self):
        t = self._t("Dolce Camara", ("Snight B", CreditRole.REMIXER), ("Booba", CreditRole.WRITER))
        assert not tv.credits_valides(t)

    def test_le_titre_seul_ne_suffit_pas(self):
        t = self._t("Dolce Camara (Snight B Remix)", ("Booba", CreditRole.WRITER))
        assert not tv.credits_valides(t)
