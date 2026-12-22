"""Panneau « À trancher », niveau FORMEL : corrections sans attendre, journal,
« ↩ Rétablir » (`services/revue_auto`, 2026-09-27)."""

from types import SimpleNamespace

import pytest

from src.enrichment.observation import Observation
from src.models import Artist, Track
from src.services import revue, revue_auto
from src.utils.corrections_fiches import (
    certifs_refusees,
    cle_certif,
    empreinte_lrc,
    isrcs_refuses,
    lrc_refuses,
    mesures_songbpm_refusees,
)

ORIGINAL = " ".join(f"ligne{i} mot{i}" for i in range(30))
#: Le LRC de l'original : un vrai LRC horodaté (l'arbitrage n'en retient pas d'autre).
LRC = chr(10).join(f"[00:{i:02d}.00]ligne{i} mot{i}" for i in range(30))
#: Les MÊMES mots que l'original (l'oracle ordinaire ne dément rien : 100 % de
#: mots communs), mais presque aucune phrase commune (15 % de paires) — le cas
#: réel des démos qui ont reçu le LRC de l'original.
DEMO = (
    " ".join(f"ligne{i} mot{i}" for i in range(5))
    + " "
    + " ".join(f"mot{i} ligne{i}" for i in range(29, 4, -1))
)
FAUSSE = {
    "body": "SNEP",
    "certification": "Or",
    "certification_date": "2003-01-21",
    "title": "TEMPS MORT",
}


@pytest.fixture
def artiste(data_manager):
    a = Artist(name="Kanye West")
    a.id = data_manager.save_artist(a)
    return a


def _charger(dm, artiste):
    artiste.tracks = dm.get_artist_tracks(artiste.id)
    return {t.title: t for t in artiste.tracks}


def _disco(dm, artiste):
    """Une démo qui porte le LRC de l'original, un morceau à la certif d'un autre titre."""
    o = Track(title="Ghost Town", artist=artiste, genius_id=1)
    o.lyrics.text, o.lyrics.source, o.lyrics.present = ORIGINAL, "genius", True
    dm.save_track(o)
    d = Track(title="Ghost Town (Demo)", artist=artiste, genius_id=2)
    d.lyrics.text, d.lyrics.source, d.lyrics.present = DEMO, "genius", True
    d.observations.append(Observation("lyrics_synced", LRC, "ytmusic"))
    d.lyrics.synced, d.lyrics.synced_source = LRC, "YouTube Music"
    dm.save_track(d)
    c = Track(title="Temps mort 2.0", artist=artiste, genius_id=3, release_date="2015-04-13")
    tid = dm.save_track(c)
    dm.record_certifications(tid, [FAUSSE], [])
    return _charger(dm, artiste)


def test_les_cas_formels_sont_corriges_et_journalises(data_manager, artiste):
    fiches = _disco(data_manager, artiste)
    assert {c.detecteur for c in revue_auto.cas_surs(revue.analyser(data_manager, artiste))} == {
        "lrc_autre_fiche",
        "certif_autre_titre",
    }

    bilan = revue_auto.corriger(data_manager, artiste)
    assert len(bilan.appliquees) == 2 and not bilan.echecs

    relues = _charger(data_manager, artiste)
    assert relues["Ghost Town (Demo)"].lyrics.synced is None
    assert relues["Temps mort 2.0"].certs.entries == []
    # Mémoire de refus posée : les producteurs ne reposeront pas la donnée.
    assert empreinte_lrc(LRC) in lrc_refuses(relues["Ghost Town (Demo)"])
    assert cle_certif(FAUSSE) in certifs_refusees(relues["Temps mort 2.0"])
    # Journal : de quoi défaire.
    journal = data_manager.corrections_revue(artiste.id)
    assert {c["action"] for c in journal} == {"retirer_lrc", "retirer_certif"}
    lrc = next(c for c in journal if c["action"] == "retirer_lrc")
    assert lrc["annulation"]["observations"][0]["source"] == "ytmusic"
    # L'original garde ses paroles, et rien ne se représente.
    assert fiches["Ghost Town"].lyrics.text == ORIGINAL
    assert not revue_auto.corriger(data_manager, artiste).appliquees


def test_retablir_defait_et_ne_se_refait_pas(data_manager, artiste):
    _disco(data_manager, artiste)
    revue_auto.corriger(data_manager, artiste)
    for correction in data_manager.corrections_revue(artiste.id):
        revue_auto.retablir(data_manager, artiste, correction)

    relues = _charger(data_manager, artiste)
    assert relues["Ghost Town (Demo)"].lyrics.synced == LRC
    assert relues["Temps mort 2.0"].certs.entries == [FAUSSE]
    assert not lrc_refuses(relues["Ghost Town (Demo)"])
    assert not certifs_refusees(relues["Temps mort 2.0"])
    assert data_manager.corrections_revue(artiste.id) == []
    assert len(data_manager.corrections_revue(artiste.id, retablies=True)) == 2
    # Le cas est marqué « normal » : la passe suivante ne le recorrige pas.
    r = revue.analyser(data_manager, artiste)
    assert not revue_auto.cas_surs(r)
    assert {c.detecteur for c in r.masques} >= {"lrc_autre_fiche", "certif_autre_titre"}
    assert not revue_auto.corriger(data_manager, artiste).appliquees


def test_apres_run_ne_leve_jamais(data_manager, artiste, monkeypatch):
    def casse(*_a, **_k):
        raise RuntimeError("boum")

    monkeypatch.setattr(revue_auto, "corriger", casse)
    bilan = revue_auto.corriger_apres_run(data_manager, artiste)
    assert bilan.echecs and not bilan.appliquees


def test_resume():
    assert revue_auto.BilanCorrections().resume() == ""
    assert "2 correction(s)" in revue_auto.BilanCorrections(appliquees=["a", "b"]).resume()


def test_mesures_songbpm_de_l_original_retirees_puis_retablies(data_manager, artiste):
    o = Track(title="All Day", artist=artiste, genius_id=10)
    o.observations += [
        Observation("duration", "310", "deezer"),
        Observation("bpm", "123", "reccobeats"),
    ]
    data_manager.save_track(o)
    r = Track(title="All Day (Kendrick Lamar Reference)", artist=artiste, genius_id=11)
    r.observations += [
        Observation("duration", "311", "songbpm"),
        Observation("bpm", "123", "songbpm"),
        Observation("key", "5", "songbpm"),
    ]
    data_manager.save_track(r)
    _charger(data_manager, artiste)

    bilan = revue_auto.corriger(data_manager, artiste)
    assert len(bilan.appliquees) == 1 and "SongBPM" in bilan.appliquees[0]
    ref = _charger(data_manager, artiste)["All Day (Kendrick Lamar Reference)"]
    assert ref.audio.bpm is None and ref.duration is None

    (correction,) = data_manager.corrections_revue(artiste.id)
    revue_auto.retablir(data_manager, artiste, correction)
    ref = _charger(data_manager, artiste)["All Day (Kendrick Lamar Reference)"]
    assert ref.audio.bpm == 123 and ref.duration == 311
    assert not revue_auto.corriger(data_manager, artiste).appliquees  # marqué normal


def test_songbpm_d_un_titre_contenu_retire_puis_retabli(data_manager, artiste):
    """« Reste » portait les mesures SongBPM de « reste à vivre » (205 s, que
    Deezer et Spotify confirment), ses catalogues à 186 s : elles partent par
    règle ; « ↩ Rétablir » les rend et la règle ne les reprend plus."""
    mesures = (("bpm", 140), ("key", 5), ("mode", 1), ("duration", 205))
    for titre, gid, d in (("Reste", 20, 186), ("reste à vivre", 21, 204)):
        t = Track(title=titre, artist=artiste, genius_id=gid)
        t.observations += [Observation("duration", d, "deezer")]
        t.observations += [Observation("duration", d, "spotify_web")]
        t.observations += [Observation(c, v, "songbpm") for c, v in mesures]
        data_manager.save_track(t)
    _charger(data_manager, artiste)

    bilan = revue_auto.corriger(data_manager, artiste)
    assert len(bilan.appliquees) == 1 and "Reste" in bilan.appliquees[0]
    fiches = _charger(data_manager, artiste)
    assert fiches["Reste"].audio.bpm is None and fiches["Reste"].duration == 186
    assert fiches["reste à vivre"].audio.bpm == 140  # la propriétaire garde

    (correction,) = data_manager.corrections_revue(artiste.id)
    assert correction["action"] == "regle:retirer_champs_songbpm"
    reste = fiches["Reste"]
    assert mesures_songbpm_refusees(reste) == [
        {"bpm": "140", "duration": "205", "key": "5", "mode": "1"}
    ]
    revue_auto.retablir(data_manager, artiste, correction)
    assert _charger(data_manager, artiste)["Reste"].audio.bpm == 140
    assert mesures_songbpm_refusees(reste) == []
    assert not revue_auto.corriger(data_manager, artiste).appliquees


def test_coupe_du_meme_morceau_perd_sa_duree_seule_puis_retablie(data_manager, artiste):
    """Décision utilisateur 2026-10-30 : « Jesus Walks Snippet » portait les
    mesures de « Jesus Walks (Intro) » (194 s, que Discogs confirme) — même
    morceau, même tempo : la DURÉE seule part, refusée champ par champ ; BPM et
    tonalité restent. « ↩ Rétablir » rend la durée et lève le refus."""
    mesures = (("bpm", 87), ("key", 3), ("mode", 0), ("duration", 194))
    snippet = Track(title="Jesus Walks Snippet", artist=artiste, genius_id=30)
    snippet.observations += [Observation(c, v, "songbpm") for c, v in mesures]
    data_manager.save_track(snippet)
    intro = Track(title="Jesus Walks (Intro)", artist=artiste, genius_id=31)
    intro.observations += [Observation("duration", 193, "discogs")]
    intro.observations += [Observation(c, v, "songbpm") for c, v in mesures]
    data_manager.save_track(intro)
    _charger(data_manager, artiste)

    bilan = revue_auto.corriger(data_manager, artiste)
    assert len(bilan.appliquees) == 1 and "Snippet" in bilan.appliquees[0]
    fiches = _charger(data_manager, artiste)
    s = fiches["Jesus Walks Snippet"]
    # Le tempo reste, celui de la propriétaire de la page.
    assert s.audio.bpm and s.audio.bpm == fiches["Jesus Walks (Intro)"].audio.bpm
    assert s.audio.key == 3
    assert not s.duration  # la durée part, colonne comprise
    assert fiches["Jesus Walks (Intro)"].duration in (193, 194)
    assert mesures_songbpm_refusees(s) == [{"duration": "194"}]

    (correction,) = data_manager.corrections_revue(artiste.id)
    assert correction["action"] == "regle:retirer_champs_songbpm"
    revue_auto.retablir(data_manager, artiste, correction)
    assert _charger(data_manager, artiste)["Jesus Walks Snippet"].duration == 194
    assert mesures_songbpm_refusees(s) == []
    assert not revue_auto.corriger(data_manager, artiste).appliquees


# ── Règles VALIDÉES (politiques_revue.REGLES_VALIDEES, 2026-10-20) ──────────


def _fiche_durees(dm, artiste, titre, gid, durees, **kw):
    t = Track(title=titre, artist=artiste, genius_id=gid, **kw)
    t.observations += [Observation("duration", d, s) for s, d in durees.items()]
    dm.save_track(t)


@pytest.fixture
def regles(monkeypatch):
    monkeypatch.setattr(revue_auto, "REGLES_BRANCHEES", True)


def test_interrupteur_baisse_rien_par_regle(data_manager, artiste, monkeypatch):
    monkeypatch.setattr(revue_auto, "REGLES_BRANCHEES", False)
    durees = {"deezer": 146, "spotify_web": 146, "apple_music": 147, "youtube": 337}
    _fiche_durees(data_manager, artiste, "Chaos", 10, durees)
    _charger(data_manager, artiste)
    assert revue_auto.corriger(data_manager, artiste).appliquees == []


def test_temoin_isole_d_un_original_marque_normal_par_regle(data_manager, artiste, regles):
    durees = {"deezer": 146, "spotify_web": 146, "apple_music": 147, "youtube": 337}
    _fiche_durees(data_manager, artiste, "Chaos", 10, durees)
    # Une VERSION aux mêmes durées reste à l'humain (décision utilisateur).
    _fiche_durees(data_manager, artiste, "Chaos (Remix)", 11, durees)
    _charger(data_manager, artiste)

    bilan = revue_auto.corriger(data_manager, artiste)
    assert len(bilan.appliquees) == 1 and "Chaos" in bilan.appliquees[0]
    verdicts = data_manager.verdicts_revue(artiste.id)
    ((det, _cle),) = [k for k, v in verdicts.items() if v["note"] == "regle:duree_isolee"]
    assert det == "duree_isolee"
    actifs = revue.analyser(data_manager, artiste).actifs
    assert [c.morceau for c in actifs if c.detecteur == "duree_isolee"] == ["Chaos (Remix)"]

    # « ↩ Rétablir » : le cas revient à l'humain, et la règle ne le reprend plus.
    (correction,) = data_manager.corrections_revue(artiste.id)
    assert correction["action"] == "regle:normal"
    revue_auto.retablir(data_manager, artiste, correction)
    assert not data_manager.verdicts_revue(artiste.id)
    assert revue_auto.corriger(data_manager, artiste).appliquees == []
    actifs = revue.analyser(data_manager, artiste).actifs
    assert sorted(c.morceau for c in actifs if c.detecteur == "duree_isolee") == [
        "Chaos",
        "Chaos (Remix)",
    ]


def test_id_spotify_d_un_autre_enregistrement_retire_puis_retabli(data_manager, artiste, regles):
    from src.utils.corrections_fiches import ids_refuses, origine_du_refus

    durees = {
        "spotify_web": 202,
        "reccobeats": 202,
        "deezer": 224,
        "youtube": 225,
        "apple_music": 224,
    }
    _fiche_durees(data_manager, artiste, "I’m Leanin’", 12, durees, spotify_id="SPX")
    _charger(data_manager, artiste)

    bilan = revue_auto.corriger(data_manager, artiste)
    assert any("SPX" in a for a in bilan.appliquees), bilan
    fiche = _charger(data_manager, artiste)["I’m Leanin’"]
    assert fiche.spotify_id is None and "SPX" in ids_refuses(fiche)
    assert origine_du_refus(fiche, "id_spotify", "SPX") == "regle:duree_spotify"

    (correction,) = [
        c
        for c in data_manager.corrections_revue(artiste.id)
        if c["action"] == "regle:retirer_spotify"
    ]
    revue_auto.retablir(data_manager, artiste, correction)
    fiche = _charger(data_manager, artiste)["I’m Leanin’"]
    assert fiche.spotify_id == "SPX" and "SPX" not in ids_refuses(fiche)


def test_un_id_accepte_a_la_main_n_est_pas_retire_par_regle(data_manager, artiste, regles):
    """Kery James (2026-11-14) : l'ID accepté à la main de « Le Ghetto Français
    (version acoustique) » a été retiré et refusé par `compteur_partage`. Une
    règle ne défait pas un geste humain."""
    from src.utils.corrections_fiches import ids_refuses, memoriser_id_accepte

    durees = {
        "spotify_web": 202,
        "reccobeats": 202,
        "deezer": 224,
        "youtube": 225,
        "apple_music": 224,
    }
    _fiche_durees(data_manager, artiste, "I’m Leanin’", 12, durees, spotify_id="SPX")
    memoriser_id_accepte(_charger(data_manager, artiste)["I’m Leanin’"], "SPX")
    _charger(data_manager, artiste)

    bilan = revue_auto.corriger(data_manager, artiste)
    assert not any("SPX" in a for a in bilan.appliquees), bilan
    fiche = _charger(data_manager, artiste)["I’m Leanin’"]
    assert fiche.spotify_id == "SPX" and "SPX" not in ids_refuses(fiche)


# ── Famille « ID Spotify proposé » (NON validée : interrupteur baissé) ───────


def _fiche_proposee(dm, artiste, titre, gid, sid):
    from src.utils.spotify_identity import CHAMP_ID_PROPOSE

    t = Track(title=titre, artist=artiste, genius_id=gid)
    t.observations += [
        Observation("duration", 203, "deezer"),
        Observation("duration", 203, "apple_music"),
        Observation(CHAMP_ID_PROPOSE, sid, "songbpm"),
    ]
    dm.save_track(t)


def _id_propose(monkeypatch, verdict_du_gate: bool):
    from src.services import politiques_revue

    vrai = politiques_revue.arbitrage_id_propose
    monkeypatch.setattr(
        politiques_revue,
        "arbitrage_id_propose",
        lambda c, t, x: vrai(
            c,
            t,
            x,
            lire=lambda _sid: {"name": "Gold Digger", "duration": 204},
            gate=lambda *_: verdict_du_gate,
        ),
    )
    monkeypatch.setattr(revue_auto, "REGLES_ID_PROPOSE_BRANCHEES", True)
    # Le correcteur revalide au moment d'écrire : même verdict que la politique.
    monkeypatch.setattr(
        "src.utils.spotify_identity.valider_identite", lambda *a, **k: verdict_du_gate
    )


def test_id_propose_interrupteur_baisse_rien(data_manager, artiste, monkeypatch):
    monkeypatch.setattr(revue_auto, "REGLES_ID_PROPOSE_BRANCHEES", False)
    _fiche_proposee(data_manager, artiste, "Gold Digger", 20, "SPG")
    _charger(data_manager, artiste)
    assert revue_auto.corriger(data_manager, artiste).appliquees == []


def test_id_propose_pose_puis_retabli(data_manager, artiste, monkeypatch):
    _fiche_proposee(data_manager, artiste, "Gold Digger", 20, "SPG")
    _fiche_proposee(data_manager, artiste, "Gold Digger (Remix)", 21, "SPR")
    _charger(data_manager, artiste)
    _id_propose(monkeypatch, True)

    bilan = revue_auto.corriger(data_manager, artiste)
    assert len(bilan.appliquees) == 1 and "SPG" in bilan.appliquees[0]
    fiches = _charger(data_manager, artiste)
    assert fiches["Gold Digger"].spotify_id == "SPG"
    assert fiches["Gold Digger (Remix)"].spotify_id is None  # une version : l'humain

    (correction,) = [
        c for c in data_manager.corrections_revue(artiste.id) if c["action"] == "regle:poser_id"
    ]
    revue_auto.retablir(data_manager, artiste, correction)
    assert _charger(data_manager, artiste)["Gold Digger"].spotify_id is None


def test_id_propose_refuse_par_le_gate_puis_retabli(data_manager, artiste, monkeypatch):
    from src.utils.corrections_fiches import ids_refuses, origine_du_refus

    _fiche_proposee(data_manager, artiste, "Gold Digger", 20, "SPG")
    _charger(data_manager, artiste)
    _id_propose(monkeypatch, False)

    revue_auto.corriger(data_manager, artiste)
    fiche = _charger(data_manager, artiste)["Gold Digger"]
    assert fiche.spotify_id is None and "SPG" in ids_refuses(fiche)
    assert origine_du_refus(fiche, "id_spotify", "SPG") == "regle:id_spotify_propose"

    (correction,) = data_manager.corrections_revue(artiste.id)
    revue_auto.retablir(data_manager, artiste, correction)
    assert "SPG" not in ids_refuses(_charger(data_manager, artiste)["Gold Digger"])


# ── Famille « écarts Deezer » (NON validée : interrupteur baissé) ────────────


def _ecarts_deezer(dm, artiste, *pistes):
    from src.services import ecarts_deezer as ed

    artiste.deezer_id = 77
    alb = ed.AlbumDeezer(id=500, title="Hourvari", artist_id=77, artist_name=artiste.name)
    bilan = ed.BilanEcarts(deezer_id=77, artiste=artiste.name)
    bilan.ecarts = [ed.Ecart("absent", alb, p) for p in pistes]
    ed.enregistrer_signalements(dm, artiste, bilan)


def test_deezer_interrupteur_baisse_rien(data_manager, artiste, monkeypatch):
    from src.services import ecarts_deezer as ed

    _ecarts_deezer(data_manager, artiste, ed.PisteDeezer(id=9, title="Inédit", duration=200))
    _charger(data_manager, artiste)
    monkeypatch.setattr(revue_auto, "REGLES_DEEZER_BRANCHEES", False)
    assert revue_auto.corriger(data_manager, artiste).appliquees == []


def test_deezer_fiche_absente_creee_puis_retablie(data_manager, artiste, monkeypatch):
    from src.services import ecarts_deezer as ed

    monkeypatch.setattr(revue_auto, "REGLES_DEEZER_BRANCHEES", True)
    _ecarts_deezer(
        data_manager,
        artiste,
        ed.PisteDeezer(id=9, title="Inédit", duration=200, isrc="FRX1"),
        ed.PisteDeezer(id=10, title="Interlude", duration=230, isrc="FRX2"),
    )
    _charger(data_manager, artiste)

    bilan = revue_auto.corriger(data_manager, artiste)
    assert len(bilan.appliquees) == 1, bilan
    fiches = _charger(data_manager, artiste)
    assert "Inédit" in fiches and "Interlude" not in fiches  # un générique : l'humain

    (correction,) = data_manager.corrections_revue(artiste.id)
    assert correction["action"] == "regle:deezer_appliquer"
    revue_auto.retablir(data_manager, artiste, correction)
    assert "Inédit" not in _charger(data_manager, artiste)
    # Défaite : la règle ne la recrée pas.
    assert revue_auto.corriger(data_manager, artiste).appliquees == []


class TestRetablirNeSupprimeQueSaFiche:
    """« Rétablir » une création Deezer supprimait la fiche qui porte son ID
    Deezer AUJOURD'HUI : la page Genius, si la fiche créée y a été fusionnée
    depuis (126 corrections exposées, revue du 2026-12-22, B1)."""

    def _creer(self, dm, artiste, monkeypatch):
        from src.services import ecarts_deezer as ed

        monkeypatch.setattr(revue_auto, "REGLES_DEEZER_BRANCHEES", True)
        piste = ed.PisteDeezer(id=9, title="Inédit", duration=200, isrc="FRX1")
        _ecarts_deezer(dm, artiste, piste)
        _charger(dm, artiste)
        assert len(revue_auto.corriger(dm, artiste).appliquees) == 1
        (correction,) = dm.corrections_revue(artiste.id)
        return _charger(dm, artiste)["Inédit"], correction

    @staticmethod
    def _ancienne(correction):
        """La même, comme elle s'écrivait avant : l'ID Deezer seul."""
        return {**correction, "annulation": {"type": "fiche_deezer", "deezer_id": 9}}

    def test_l_annulation_note_la_fiche_creee(self, data_manager, artiste, monkeypatch):
        fiche, correction = self._creer(data_manager, artiste, monkeypatch)
        assert correction["annulation"]["creee"] == fiche.id
        assert revue.fiches_creees_par_regle([correction], [fiche]).keys() == {fiche.id}

    @pytest.mark.parametrize("ancienne", [False, True])
    def test_la_page_genius_ou_elle_a_ete_fusionnee_reste(
        self, data_manager, artiste, monkeypatch, ancienne
    ):
        fiche, correction = self._creer(data_manager, artiste, monkeypatch)
        page = Track(title="Make Her Say", artist=artiste, genius_id=3819)
        data_manager.save_track(page)
        assert data_manager.merge_tracks(page.id, fiche.id)
        gardee = _charger(data_manager, artiste)["Make Her Say"]
        assert gardee.deezer_id == 9  # l'ID de la fiche absorbée : le piège

        correction = self._ancienne(correction) if ancienne else correction
        with pytest.raises(LookupError):
            revue_auto.retablir(data_manager, artiste, correction)
        assert "Make Her Say" in _charger(data_manager, artiste)
        assert data_manager.corrections_revue(artiste.id)  # toujours en vigueur

    @pytest.mark.parametrize("ancienne", [False, True])
    def test_la_page_genius_adoptee_depuis_reste(
        self, data_manager, artiste, monkeypatch, ancienne
    ):
        fiche, correction = self._creer(data_manager, artiste, monkeypatch)
        fiche.genius_id = 77
        data_manager.save_track(fiche)
        correction = self._ancienne(correction) if ancienne else correction
        with pytest.raises(LookupError, match="page Genius"):
            revue_auto.retablir(data_manager, artiste, correction)
        assert "Inédit" in _charger(data_manager, artiste)

    def test_une_fiche_d_avant_la_correction_reste(self, data_manager, artiste, monkeypatch):
        from datetime import timedelta

        fiche, correction = self._creer(data_manager, artiste, monkeypatch)
        correction = self._ancienne(correction)
        correction["applied_at"] = fiche.created_at + timedelta(hours=1)
        with pytest.raises(LookupError, match="existait avant"):
            revue_auto.retablir(data_manager, artiste, correction)
        assert "Inédit" in _charger(data_manager, artiste)

    def test_une_fiche_qui_en_a_absorbe_une_autre_reste(self, data_manager, artiste, monkeypatch):
        from src.utils.corrections_fiches import memoriser_fusion

        _fiche, correction = self._creer(data_manager, artiste, monkeypatch)
        memoriser_fusion(artiste.name, {"titre": "Inedit"}, {"titre": "Inédit"})
        with pytest.raises(LookupError, match="fusionnée"):
            revue_auto.retablir(data_manager, artiste, correction)
        assert "Inédit" in _charger(data_manager, artiste)

    def test_une_ancienne_correction_juste_se_defait_encore(
        self, data_manager, artiste, monkeypatch
    ):
        _fiche, correction = self._creer(data_manager, artiste, monkeypatch)
        revue_auto.retablir(data_manager, artiste, self._ancienne(correction))
        assert "Inédit" not in _charger(data_manager, artiste)

    def test_rien_de_cree_rien_de_supprime(self, data_manager, artiste, monkeypatch):
        fiche, correction = self._creer(data_manager, artiste, monkeypatch)
        correction["annulation"]["creee"] = None
        assert "rien n'est supprimé" in revue_auto.retablir(data_manager, artiste, correction)
        assert "Inédit" in _charger(data_manager, artiste)

    def test_kworb_une_fiche_retrouvee_n_est_pas_creee(self, data_manager, artiste):
        """La décision Kworb peut tomber sur une fiche déjà en base."""
        t = Track(title="Heartless (Remix)", artist=artiste, genius_id=5)
        data_manager.save_track(t)
        avant = data_manager.dernier_id_de_fiche()
        annulation = revue_auto._annulation_kworb(
            data_manager, artiste, "Heartless - Remix", t.id, avant
        )
        assert annulation["creee"] is None
        cas = _cas_kworb("Heartless - Remix", {})
        data_manager.journaliser_correction(
            artiste.id, cas, "regle:kworb_version", "rattaché", annulation
        )
        (correction,) = data_manager.corrections_revue(artiste.id)
        revue_auto.retablir(data_manager, artiste, correction)
        assert t.title in _charger(data_manager, artiste)


def test_deux_editions_rejoignent_la_meme_fiche_en_une_passe(data_manager, artiste, monkeypatch):
    """La Fouine, « Aller retour (Intro) » sur *Aller Retour* et sa Digital
    Deluxe (2026-12-21) : la première rattachée, la seconde suit par l'ISRC."""
    from src.services import ecarts_deezer as ed

    monkeypatch.setattr(revue_auto, "REGLES_DEEZER_BRANCHEES", True)
    page = Track(title="Bois d’Arcy", artist=artiste, duration=201)
    page.album, page.genius_id = "Hourvari", 26378
    data_manager.save_track(page)
    titre = "Bois d'Arcy - Adaptation du titre San Francisco"
    _ecarts_deezer(
        data_manager,
        artiste,
        *(ed.PisteDeezer(id=i, title=titre, duration=200, isrc="FRX1") for i in (9, 10)),
    )
    _charger(data_manager, artiste)

    bilan = revue_auto.corriger(data_manager, artiste)

    assert len(bilan.appliquees) == 2 and not bilan.echecs, bilan
    assert list(_charger(data_manager, artiste)) == ["Bois d’Arcy"]


def test_son_disque_cree_aussi_la_piste_d_un_autre(data_manager, artiste, monkeypatch):
    """Règle fondatrice (rappel utilisateur 2026-12-03) : un disque de l'artiste
    récupère TOUTES ses pistes, même celles que Deezer crédite au seul Garry
    (*G-Code* de The Game, « Sahnewal » ; le 2026-11-03, elle n'avait pas de
    fiche, à tort)."""
    from src.services import ecarts_deezer as ed

    monkeypatch.setattr(revue_auto, "REGLES_DEEZER_BRANCHEES", True)
    credits = {9: [{"id": 4680956, "name": "Garry"}], 10: [{"id": 77, "name": "Kanye West"}]}
    monkeypatch.setattr(
        "src.utils.deezer_identity.lire_piste_http",
        lambda i: {"id": i, "contributors": credits[i]},
    )
    _ecarts_deezer(
        data_manager,
        artiste,
        ed.PisteDeezer(
            id=9,
            title="Sahnewal",
            duration=151,
            isrc="ZA41",
            artist_id=4680956,
            artist_name="Garry",
        ),
        ed.PisteDeezer(id=10, title="Dope Shit", duration=212, isrc="ZA42"),
    )
    _charger(data_manager, artiste)

    bilan = revue_auto.corriger(data_manager, artiste)
    assert len(bilan.appliquees) == 2 and not bilan.echecs, bilan
    fiches = _charger(data_manager, artiste)
    assert set(fiches) == {"Dope Shit", "Sahnewal"}
    # Garry est le principal de SA piste (le gate Spotify l'attend), pas un invité.
    sahnewal = fiches["Sahnewal"]
    assert sahnewal.primary_artist_name == "Garry" and not sahnewal.is_featuring
    assert "Garry" not in {c.name for c in sahnewal.credits if c.role.name == "FEATURED"}
    assert fiches["Dope Shit"].primary_artist_name is None


def test_deezer_isrc_connu_rattache_malgre_le_descripteur(data_manager, artiste, monkeypatch):
    """« Love64 (Interlude) » n'est pas un titre d'original, mais son ISRC est
    celui de « Love64 » et les autres catalogues de la fiche soutiennent sa
    durée : rattachée. Une durée qu'ils ne soutiennent pas reste à l'humain."""
    from src.services import ecarts_deezer as ed

    monkeypatch.setattr(revue_auto, "REGLES_DEEZER_BRANCHEES", True)
    durees = {"spotify_web": 100, "youtube": 101}
    _fiche_durees(data_manager, artiste, "Love64", 40, durees, isrc="FRIDO2417302")
    _fiche_durees(data_manager, artiste, "Joe Le Taxi", 41, durees, isrc="FR2P70800140")
    _ecarts_deezer(
        data_manager,
        artiste,
        ed.PisteDeezer(id=9, title="Love64 (Interlude)", duration=100, isrc="FRIDO2417302"),
        ed.PisteDeezer(id=10, title="Joe Le Taxi (Inedit)", duration=285, isrc="FR2P70800140"),
    )
    _charger(data_manager, artiste)

    bilan = revue_auto.corriger(data_manager, artiste)
    assert len(bilan.appliquees) == 1 and "Love64" in bilan.appliquees[0], bilan
    fiches = _charger(data_manager, artiste)
    assert fiches["Love64"].deezer_id == 9 and fiches["Joe Le Taxi"].deezer_id is None


def test_deezer_edition_au_sous_titre_omis_notee_puis_retablie(data_manager, artiste, monkeypatch):
    """Kid Cudi « Make Her Say (Album Version Edited) » (2026-10-31) : Deezer
    omet le sous-titre Genius « (I Poke Her Face) » — une édition de la fiche,
    pas une fiche à créer."""
    from src.services import ecarts_deezer as ed

    monkeypatch.setattr(revue_auto, "REGLES_DEEZER_BRANCHEES", True)
    durees = {"deezer": 238, "spotify_web": 238}
    _fiche_durees(data_manager, artiste, "Make Her Say (I Poke Her Face)", 40, durees, duration=238)
    _ecarts_deezer(
        data_manager,
        artiste,
        ed.PisteDeezer(id=9, title="Make Her Say (Album Version Edited)", duration=236),
    )
    _charger(data_manager, artiste)

    bilan = revue_auto.corriger(data_manager, artiste)
    assert len(bilan.appliquees) == 1 and "édition" in bilan.appliquees[0], bilan
    fiches = _charger(data_manager, artiste)
    assert set(fiches) == {"Make Her Say (I Poke Her Face)"}
    fiche = fiches["Make Her Say (I Poke Her Face)"]
    assert 9 in data_manager.get_artist_edition_deezer_ids(artiste.id)

    (correction,) = data_manager.corrections_revue(artiste.id)
    assert correction["action"] == "regle:deezer_edition"
    revue_auto.retablir(data_manager, artiste, correction)
    assert 9 not in data_manager.get_artist_edition_deezer_ids(artiste.id)
    assert fiche.id in {t.id for t in _charger(data_manager, artiste).values()}
    assert revue_auto.corriger(data_manager, artiste).appliquees == []


def test_deezer_piste_de_la_fiche_du_disque_rattachee_puis_retablie(
    data_manager, artiste, monkeypatch
):
    """Eminem « Em Calls Paul (Skit) [2004] » (2026-11-02) : Genius ajoute
    l'année au titre d'un skit récurrent ; la piste « absente » d'*Encore*,
    à la durée de la fiche du même disque, est la sienne — rattachée, pas
    créée."""
    from src.services import ecarts_deezer as ed

    monkeypatch.setattr(revue_auto, "REGLES_DEEZER_BRANCHEES", True)
    _fiche_durees(
        data_manager,
        artiste,
        "Em Calls Paul (Skit) [2004]",
        40,
        {"youtube": 72},
        album="Hourvari (Deluxe)",
        duration=72,
    )
    _ecarts_deezer(
        data_manager, artiste, ed.PisteDeezer(id=9, title="Em Calls Paul (Skit)", duration=72)
    )
    _charger(data_manager, artiste)

    bilan = revue_auto.corriger(data_manager, artiste)
    assert len(bilan.appliquees) == 1, bilan
    fiches = _charger(data_manager, artiste)
    assert set(fiches) == {"Em Calls Paul (Skit) [2004]"}
    assert fiches["Em Calls Paul (Skit) [2004]"].deezer_id == 9

    (correction,) = data_manager.corrections_revue(artiste.id)
    assert correction["action"] == "regle:deezer_rattacher_fiche"
    revue_auto.retablir(data_manager, artiste, correction)
    assert _charger(data_manager, artiste)["Em Calls Paul (Skit) [2004]"].deezer_id is None
    assert revue_auto.corriger(data_manager, artiste).appliquees == []


def _ecart_deezer(dm, artiste, nature, piste, album_titre="Hourvari", socle=None):
    from src.services import ecarts_deezer as ed

    artiste.deezer_id = 77
    alb = ed.AlbumDeezer(id=501, title=album_titre, artist_id=77, artist_name=artiste.name)
    bilan = ed.BilanEcarts(deezer_id=77, artiste=artiste.name)
    bilan.ecarts = [ed.Ecart(nature, alb, piste, socle=socle)]
    ed.enregistrer_signalements(dm, artiste, bilan)


def test_deezer_edition_de_support_rattachee_puis_retablie(data_manager, artiste, monkeypatch):
    """A1, Eminem « The King and I (From the Original Motion Picture
    Soundtrack ELVIS) » (2026-11-02) : le single de la bande originale, au
    même ISRC et à la durée de la page Deezer de la fiche, est une ÉDITION de
    la fiche. Rétablir retire l'édition et garde la durée de la page de la
    fiche (même valeur : `delier` l'emportait)."""
    from src.services import ecarts_deezer as ed

    monkeypatch.setattr(revue_auto, "REGLES_DEEZER_BRANCHEES", True)
    _fiche_durees(
        data_manager,
        artiste,
        "The King and I",
        40,
        {"deezer": 193},
        duration=193,
        isrc="USUG12105254",
        deezer_id=100,
    )
    titre = "The King and I (From the Original Motion Picture Soundtrack ELVIS)"
    _ecart_deezer(
        data_manager,
        artiste,
        "album_absent",
        ed.PisteDeezer(id=9, title=titre, duration=193, isrc="USUG12105254"),
        album_titre=titre,
    )
    _charger(data_manager, artiste)

    bilan = revue_auto.corriger(data_manager, artiste)
    assert len(bilan.appliquees) == 1 and not bilan.echecs, bilan
    fiches = _charger(data_manager, artiste)
    assert set(fiches) == {"The King and I"}
    fiche = fiches["The King and I"]
    assert fiche.deezer_id == 100
    assert 9 in data_manager.get_artist_edition_deezer_ids(artiste.id)

    (correction,) = data_manager.corrections_revue(artiste.id)
    assert correction["action"] == "regle:deezer_rattacher_edition"
    revue_auto.retablir(data_manager, artiste, correction)
    assert 9 not in data_manager.get_artist_edition_deezer_ids(artiste.id)
    fiche = _charger(data_manager, artiste)["The King and I"]
    assert fiche.deezer_id == 100 and fiche.durations_observees.get("deezer") == 193
    assert revue_auto.corriger(data_manager, artiste).appliquees == []


def test_formation_mb_discogs_confirmee_en_collectif_puis_retablie(
    data_manager, artiste, monkeypatch
):
    """MusicBrainz et Discogs d'accord : « collectif », sans rien réunir de plus
    que la part du membre. Rétablir rend le lien « proposé », SANS la nature."""
    from src.models.artist import ArtistRelation

    monkeypatch.setattr(revue_auto, "REGLES_ETENDUES_BRANCHEES", True)
    data_manager.propose_artist_relations(
        artiste.id,
        [
            ArtistRelation(related_name="Sniper", kind="member_of", source="discogs+musicbrainz"),
            ArtistRelation(related_name="Aketo", kind="has_member", source="discogs+musicbrainz"),
            ArtistRelation(related_name="Solo", kind="member_of", source="musicbrainz"),
        ],
    )
    _charger(data_manager, artiste)

    bilan = revue_auto.corriger(data_manager, artiste)
    assert len(bilan.appliquees) == 2 and not bilan.echecs, bilan
    confirmes = {r.related_name: r for r in data_manager.get_artist_relations(artiste.id)}
    assert confirmes["Sniper"].formation == "collectif"
    assert confirmes["Aketo"].formation is None
    assert "Solo" not in confirmes
    assert data_manager.ids_discographie_reunie(artiste.id) == [artiste.id]

    for correction in data_manager.corrections_revue(artiste.id):
        revue_auto.retablir(data_manager, artiste, correction)
    assert not data_manager.get_artist_relations(artiste.id)
    proposes = {
        r.related_name: r for r in data_manager.get_artist_relations(artiste.id, status="proposed")
    }
    assert proposes["Sniper"].formation is None
    assert revue_auto.corriger(data_manager, artiste).appliquees == []


def test_formation_a_la_nature_deja_choisie_chez_un_autre_membre(
    data_manager, artiste, monkeypatch
):
    """La nature est une propriété de la formation : un groupe confirmé par un
    humain chez un membre le reste chez l'autre (`nature_connue_pour`)."""
    from src.models.artist import ArtistRelation

    monkeypatch.setattr(revue_auto, "REGLES_ETENDUES_BRANCHEES", True)
    autre = data_manager.get_artist_by_name("Autre membre") or Artist(name="Autre membre")
    data_manager.save_artist(autre)
    data_manager.propose_artist_relations(
        autre.id, [ArtistRelation(related_name="IAM", kind="member_of", source="musicbrainz")]
    )
    assert data_manager.set_relation_status(
        autre.id, "IAM", "member_of", "confirmed", formation="groupe"
    )
    data_manager.propose_artist_relations(
        artiste.id,
        [ArtistRelation(related_name="IAM", kind="member_of", source="discogs+musicbrainz")],
    )
    _charger(data_manager, artiste)
    assert not revue_auto.corriger(data_manager, artiste).echecs
    (iam,) = data_manager.get_artist_relations(artiste.id)
    assert iam.formation == "groupe"


def test_edition_a_la_duree_de_l_id_spotify_rattachee_puis_retablie(
    data_manager, artiste, monkeypatch
):
    """Kery James « 28 Décembre 1977 » : la page de *92.2012* a la durée de l'ID
    Spotify. Notée en édition, elle garde la page de la fiche, et le
    `duree_spotify` tombe seul. Rétablir retire l'édition."""
    from src.services import ecarts_deezer as ed

    monkeypatch.setattr(revue_auto, "REGLES_DEEZER_BRANCHEES", True)
    _fiche_durees(
        data_manager,
        artiste,
        "28 décembre 1977",
        41,
        {"deezer": 581, "spotify_web": 537, "youtube": 582, "ytmusic": 582},
        duration=581,
        isrc="FRN370102110",
        deezer_id=100,
        spotify_id="SP537",
    )
    fiche = _charger(data_manager, artiste)["28 décembre 1977"]
    artiste.deezer_id = 77
    album = ed.AlbumDeezer(id=501, title="92.2012", artist_id=77, artist_name=artiste.name)
    # Même ISRC : une édition du disque. Le vrai *92.2012* (autre ISRC, 44 s
    # sous la page de la fiche) est un réenregistrement (règle 1, 2026-11-22).
    piste = ed.PisteDeezer(id=9, title="28 Décembre 1977", duration=537, isrc="FRN370102110")
    bilan = ed.BilanEcarts(deezer_id=77, artiste=artiste.name)
    bilan.ecarts = [
        ed.Ecart("link_candidate", album, piste, existing_track=fiche, matched_by="title")
    ]
    ed.enregistrer_signalements(data_manager, artiste, bilan)
    _charger(data_manager, artiste)
    assert "duree_spotify" in {c.detecteur for c in revue.analyser(data_manager, artiste).actifs}

    bilan = revue_auto.corriger(data_manager, artiste)
    assert not bilan.echecs, bilan
    assert 9 in data_manager.get_artist_edition_deezer_ids(artiste.id)
    fiche = _charger(data_manager, artiste)["28 décembre 1977"]
    assert fiche.deezer_id == 100 and fiche.durations_observees["deezer"] == 581
    assert "duree_spotify" not in {
        c.detecteur for c in revue.analyser(data_manager, artiste).actifs
    }

    correction = next(
        c
        for c in data_manager.corrections_revue(artiste.id)
        if c["action"] == "regle:deezer_rattacher_edition"
    )
    revue_auto.retablir(data_manager, artiste, correction)
    assert 9 not in data_manager.get_artist_edition_deezer_ids(artiste.id)
    fiche = _charger(data_manager, artiste)["28 décembre 1977"]
    assert fiche.deezer_id == 100 and fiche.durations_observees["deezer"] == 581


def test_deezer_version_sans_fiche_creee_en_secondaire_puis_retablie(
    data_manager, artiste, monkeypatch
):
    """A1 : le live Deezer d'une fiche, qu'aucune fiche ne porte (MC Solaar,
    *Le tour de la question*), devient une fiche, version de l'original."""
    from src.services import ecarts_deezer as ed

    monkeypatch.setattr(revue_auto, "REGLES_DEEZER_BRANCHEES", True)
    _fiche_durees(data_manager, artiste, "Caroline", 40, {"deezer": 260}, duration=260)
    socle = _charger(data_manager, artiste)["Caroline"]
    _ecart_deezer(
        data_manager,
        artiste,
        "version",
        ed.PisteDeezer(id=9, title="Caroline (Live)", duration=301, isrc="FRZ1"),
        album_titre="Le tour de la question",
        socle=socle,
    )
    _charger(data_manager, artiste)

    bilan = revue_auto.corriger(data_manager, artiste)
    assert len(bilan.appliquees) == 1 and not bilan.echecs, bilan
    fiches = _charger(data_manager, artiste)
    live = fiches["Caroline (Live)"]
    assert live.deezer_id == 9
    assert any(
        r.get("type") == "version_of" and r.get("track_id") == socle.id
        for r in live.relationships or []
    )

    (correction,) = data_manager.corrections_revue(artiste.id)
    assert correction["action"] == "regle:deezer_appliquer"
    revue_auto.retablir(data_manager, artiste, correction)
    assert set(_charger(data_manager, artiste)) == {"Caroline"}
    assert revue_auto.corriger(data_manager, artiste).appliquees == []


def test_pages_non_musique_desactivee_supprimee_puis_retablies(data_manager, artiste):
    """Pages « Non-Music » sans trace (décision utilisateur 2026-11-01) : un
    sketch jamais sorti est désactivé, un texte supprimé et noté supprimé ;
    les deux se rétablissent, et la règle ne les reprend pas."""
    from src.utils.deleted_tracks_manager import DeletedTracksManager
    from src.utils.disabled_tracks_manager import DisabledTracksManager

    for titre, gid, texte in (
        ("Kim’s New Man (Skit)", 50, "[Skit: Eminem mocking Kim]\nIt’s alright, just come out!"),
        (
            "Berzerk Explained",
            51,
            "I had met Paul, Em's manager, a few years ago and we always talked about"
            " the possibility of getting together to work on something down the line",
        ),
    ):
        t = Track(title=titre, artist=artiste, genius_id=gid)
        t.genius_url = f"https://genius.com/page-{gid}-annotated"
        t.lyrics.text, t.lyrics.source, t.lyrics.present = texte, "genius", True
        t.anecdotes = "Une note de la page."
        data_manager.save_track(t)
    fiches = _charger(data_manager, artiste)
    skit = fiches["Kim’s New Man (Skit)"]

    bilan = revue_auto.corriger(data_manager, artiste)
    assert len(bilan.appliquees) == 2, bilan
    assert skit.id in DisabledTracksManager().load_disabled_tracks(artiste.name)
    assert DeletedTracksManager().load_deleted_ids(artiste.name) == {51}
    assert set(_charger(data_manager, artiste)) == {"Kim’s New Man (Skit)"}

    for correction in data_manager.corrections_revue(artiste.id):
        _charger(data_manager, artiste)
        revue_auto.retablir(data_manager, artiste, correction)
    assert skit.id not in DisabledTracksManager().load_disabled_tracks(artiste.name)
    assert DeletedTracksManager().load_deleted_ids(artiste.name) == set()
    _charger(data_manager, artiste)
    assert revue_auto.corriger(data_manager, artiste).appliquees == []


def test_retablir_un_rattachement_retire_l_autre_edition_deezer(data_manager, artiste):
    """#8199, corrections 679/680 du 2026-10-26 : le rattachement « autre
    édition Deezer » avait noté la page en édition de la fiche. Rétablir délie
    la parution ET retire l'édition — elle restait."""
    from src.services import ecarts_deezer as ed

    artiste.deezer_id = 77
    data_manager.save_artist(artiste)
    fiche = Track(title="La Gamberge", artist=artiste, genius_id=2240910, deezer_id=3359811)
    fiche.id = data_manager.save_track(fiche)
    data_manager.record_duration_observation(fiche.id, 166, "deezer")
    fiche = _charger(data_manager, artiste)["La Gamberge"]
    piste = ed.PisteDeezer(id=3113153, title="La Gamberge", duration=170, position=4)
    alb = ed.AlbumDeezer(
        id=301, title="Dans Ma Bulle Edition Collector", artist_id=77, artist_name=artiste.name
    )
    e = ed.Ecart("link", alb, piste, existing_track=fiche, matched_by="title")
    ed.creer_lignes(data_manager, artiste, [e])
    assert [x["deezer_id"] for x in data_manager.get_track_editions(fiche.id)] == [3113153]

    cas = revue.Cas("deezer_link_candidate", fiche.id, "La Gamberge", "", 0, {}, "k")
    annulation = {"type": "lien_deezer", "track_id": fiche.id, "ecart": ed.ecart_vers_dict(e)}
    data_manager.journaliser_correction(
        artiste.id, cas, "regle:deezer_appliquer", "rattaché", annulation
    )
    _charger(data_manager, artiste)
    (correction,) = data_manager.corrections_revue(artiste.id)
    compte = revue_auto.retablir(data_manager, artiste, correction)
    assert "édition(s) retirée(s) : Dans Ma Bulle Edition Collector" in compte
    assert data_manager.get_track_editions(fiche.id) == []
    assert data_manager.get_track_releases(fiche.id) == []


# ── Famille « liens Deezer » (délier ; branchée le 2026-10-29) ───────────────


def test_liens_deezer_interrupteur_leve():
    assert revue_auto.REGLES_LIENS_DEEZER_BRANCHEES is True


def test_lien_deezer_dementi_delie_puis_retabli(data_manager, artiste):
    """Interrupteur levé d'office : la fin de run délie, « ↩ Rétablir » rend
    l'ID, sa durée et retire le refus de la règle."""
    from src.utils.corrections_fiches import deezer_refuses, origine_du_refus

    durees = {"deezer": 262, "apple_music": 198, "youtube": 198, "spotify_web": 197}
    _fiche_durees(data_manager, artiste, "Rap théorie", 30, durees, deezer_id=4242)
    _charger(data_manager, artiste)

    bilan = revue_auto.corriger(data_manager, artiste)
    assert any("4242" in a for a in bilan.appliquees), bilan
    fiche = _charger(data_manager, artiste)["Rap théorie"]
    assert fiche.deezer_id is None and 4242 in deezer_refuses(fiche)
    assert origine_du_refus(fiche, "id_deezer", 4242) == "regle:duree_deezer"

    (correction,) = [
        c
        for c in data_manager.corrections_revue(artiste.id)
        if c["action"] == "regle:delier_deezer"
    ]
    revue_auto.retablir(data_manager, artiste, correction)
    fiche = _charger(data_manager, artiste)["Rap théorie"]
    assert fiche.deezer_id == 4242 and 4242 not in deezer_refuses(fiche)
    assert fiche.durations_observees.get("deezer") == 262


def test_alias_confirme_par_deux_sources_puis_retabli(data_manager, artiste, monkeypatch):
    """Familles étendues (2026-10-26) : « Yeezy », alias que MusicBrainz ET
    Discogs donnent, est confirmé par règle ; rétablir le rend « proposé »."""
    from src.models import ArtistRelation

    monkeypatch.setattr(revue_auto, "REGLES_ETENDUES_BRANCHEES", True)
    data_manager.propose_artist_relations(
        artiste.id,
        [ArtistRelation(related_name="Yeezy", kind="alias", source="musicbrainz+discogs")],
    )
    _charger(data_manager, artiste)
    bilan = revue_auto.corriger(data_manager, artiste)
    assert any("Yeezy" in a for a in bilan.appliquees)
    confirmes = [r.related_name for r in data_manager.get_artist_relations(artiste.id)]
    assert confirmes == ["Yeezy"]

    (correction,) = [
        c for c in data_manager.corrections_revue(artiste.id) if c["detecteur"] == "liens_proposes"
    ]
    revue_auto.retablir(data_manager, artiste, correction)
    assert data_manager.get_artist_relations(artiste.id) == []


def test_video_d_un_homonyme_retiree_par_regle_puis_retablie(data_manager, artiste, monkeypatch):
    """2026-10-27 : la vidéo de Slum Village portée aussi par le « Selfish » de
    *DONDA 2* quitte celui-ci, refus de règle ; rétablir la rend, lien
    principal et durée tirée de la vidéo compris."""
    from src.models.track import TrackVideo
    from src.utils.corrections_fiches import origine_du_refus, videos_refusees

    monkeypatch.setattr(revue_auto, "REGLES_ETENDUES_BRANCHEES", True)
    clip = TrackVideo(
        video_id="S_3ZQM_vLQo",
        url="https://www.youtube.com/watch?v=S_3ZQM_vLQo",
        source="genius_media",
        views=5_356_748,
        title="Slum Village Ft. Kanye West & John Legend - Selfish [Official Music Video]",
    )
    donda = Track(title="Selfish", artist=artiste, genius_id=11, album="DONDA 2")
    donda.youtube_url, donda.youtube_url_source = clip.url, "genius_media"
    donda.observations.append(Observation("duration", 225, "youtube"))
    slum = Track(
        title="Selfish",
        artist=artiste,
        genius_id=12,
        album="Detroit Deli",
        primary_artist_name="Slum Village",
    )
    for t in (donda, slum):
        data_manager.save_track(t)
        data_manager.record_track_videos(t.id, [clip])
    _charger(data_manager, artiste)

    bilan = revue_auto.corriger(data_manager, artiste)
    assert any("gardée par" in a for a in bilan.appliquees), bilan
    fiches = {t.id: t for t in data_manager.get_artist_tracks(artiste.id)}
    assert [v.video_id for v in fiches[slum.id].videos] == ["S_3ZQM_vLQo"]
    assert fiches[donda.id].videos == [] and fiches[donda.id].youtube_url is None
    assert "S_3ZQM_vLQo" in videos_refusees(fiches[donda.id])
    assert origine_du_refus(fiches[donda.id], "video", "S_3ZQM_vLQo") == "regle:video_partagee"
    assert "youtube" not in fiches[donda.id].durations_observees

    (correction,) = [
        c
        for c in data_manager.corrections_revue(artiste.id)
        if c["action"] == "regle:retirer_video_partagee"
    ]
    _charger(data_manager, artiste)
    revue_auto.retablir(data_manager, artiste, correction)
    fiche = {t.id: t for t in data_manager.get_artist_tracks(artiste.id)}[donda.id]
    assert [v.video_id for v in fiche.videos] == ["S_3ZQM_vLQo"]
    assert fiche.youtube_url == clip.url and "S_3ZQM_vLQo" not in videos_refusees(fiche)
    assert fiche.durations_observees.get("youtube") == 225


def test_le_clip_quitte_l_edition_de_la_page_principale_puis_revient(
    data_manager, artiste, monkeypatch
):
    """Décision utilisateur 2026-11-22 : le clip de « The Real Slim Shady »,
    porté aussi par sa page « - Clean(Ish) », quitte l'édition (refus de
    règle `regle:video_partagee`) ; rétablir le rend."""
    from src.models.track import TrackVideo
    from src.utils.corrections_fiches import origine_du_refus, videos_refusees

    monkeypatch.setattr(revue_auto, "REGLES_ETENDUES_BRANCHEES", True)
    clip = TrackVideo(
        video_id="eJO5HU_7_1w",
        url="https://www.youtube.com/watch?v=eJO5HU_7_1w",
        source="genius_media",
        views=1_203_887_972,
        title="Eminem - The Real Slim Shady (Official Video - Clean Version)",
    )
    page = Track(title="The Real Slim Shady", artist=artiste, genius_id=531)
    clean = Track(title="The Real Slim Shady - Clean(Ish)", artist=artiste, genius_id=6614924)
    for t in (page, clean):
        data_manager.save_track(t)
        data_manager.record_track_videos(t.id, [clip])
    _charger(data_manager, artiste)

    bilan = revue_auto.corriger(data_manager, artiste)
    assert any("gardée par « The Real Slim Shady »" in a for a in bilan.appliquees), bilan
    fiches = {t.id: t for t in data_manager.get_artist_tracks(artiste.id)}
    assert [v.video_id for v in fiches[page.id].videos] == ["eJO5HU_7_1w"]
    assert fiches[clean.id].videos == []
    assert origine_du_refus(fiches[clean.id], "video", "eJO5HU_7_1w") == "regle:video_partagee"

    (correction,) = [
        c
        for c in data_manager.corrections_revue(artiste.id)
        if c["action"] == "regle:retirer_video_partagee"
    ]
    _charger(data_manager, artiste)
    revue_auto.retablir(data_manager, artiste, correction)
    fiche = {t.id: t for t in data_manager.get_artist_tracks(artiste.id)}[clean.id]
    assert [v.video_id for v in fiche.videos] == ["eJO5HU_7_1w"]
    assert "eJO5HU_7_1w" not in videos_refusees(fiche)


def test_video_etrangere_a_une_autre_duree_retiree(data_manager, artiste, monkeypatch):
    """2026-12-22 : « Dunk Contest » (211 s) sur « Grippy » (234 s) — le cas ne
    liste pas ses fiches, la correction échouait en « aucune fiche »."""
    from src.models.track import TrackVideo
    from src.utils.corrections_fiches import origine_du_refus, videos_refusees

    monkeypatch.setattr(revue_auto, "REGLES_ETENDUES_BRANCHEES", True)
    clip = TrackVideo(
        video_id="-pSRoJYErwA",
        source="ytm_album",
        views=8_759_190,
        title="Cash Cobain - Dunk Contest [Official Video]",
        channel="Cash Cobain",
        duration=211,
    )
    t = Track(title="Grippy", artist=artiste, genius_id=31, deezer_id=5, spotify_id="S" * 22)
    t.observations += [Observation("duration", 234, s) for s in ("deezer", "spotify_web")]
    data_manager.save_track(t)
    data_manager.upsert_observations(t.id, t.observations)
    data_manager.record_track_videos(t.id, [clip])
    _charger(data_manager, artiste)
    bilan = revue_auto.corriger(data_manager, artiste)
    assert not bilan.echecs
    fiche = next(x for x in data_manager.get_artist_tracks(artiste.id) if x.id == t.id)
    assert not fiche.videos and "-pSRoJYErwA" in videos_refusees(fiche)
    assert origine_du_refus(fiche, "video", "-pSRoJYErwA") == "regle:video_etrangere"


def test_video_de_recherche_d_un_autre_artiste_retiree_puis_retablie(
    data_manager, artiste, monkeypatch
):
    """2026-10-29 : la recherche avait posé l'« In Common (Kaskade Remix) » sur
    le remix avec Kanye — un AUTRE remix, que le score refuse : le lien part,
    refus de règle ; rétablir le rend. Une ressemblance de titre trop faible
    (la bonne vidéo d'A2H sous un titre Genius générique) reste à l'humain."""
    from src.models.track import TrackVideo
    from src.utils.corrections_fiches import origine_du_refus, videos_refusees

    monkeypatch.setattr(revue_auto, "REGLES_ETENDUES_BRANCHEES", True)
    kaskade = TrackVideo(
        video_id="1LPMUVgEDRI",
        source="search_auto",
        views=81_828,
        title="In Common (Kaskade Remix)",
        recherche={"titre": "In Common (Kaskade Remix)", "artistes": ["Alicia Keys"]},
    )
    episode = TrackVideo(
        video_id="dyvjk44I6SM",
        source="search_auto",
        views=360,
        title="Home Sweet Home (Episode 2)",
        recherche={"titre": "Home Sweet Home (Episode 2)", "artistes": ["Kanye West"]},
    )
    remix = Track(
        title="In Common (Remix)", artist=artiste, genius_id=21, primary_artist_name="Alicia Keys"
    )
    ep = Track(title="En attendant l’album (Episode 2)", artist=artiste, genius_id=22)
    for t, v in ((remix, kaskade), (ep, episode)):
        data_manager.save_track(t)
        data_manager.record_track_videos(t.id, [v])
    _charger(data_manager, artiste)

    bilan = revue_auto.corriger(data_manager, artiste)
    assert len([a for a in bilan.appliquees if "1LPMUVgEDRI" in a]) == 1, bilan
    fiches = {t.id: t for t in data_manager.get_artist_tracks(artiste.id)}
    assert fiches[remix.id].videos == []
    assert origine_du_refus(fiches[remix.id], "video", "1LPMUVgEDRI") == "regle:recherche_perimee"
    assert [v.video_id for v in fiches[ep.id].videos] == ["dyvjk44I6SM"]

    (correction,) = [
        c
        for c in data_manager.corrections_revue(artiste.id)
        if c["action"] == "regle:retirer_video_recherche"
    ]
    _charger(data_manager, artiste)
    revue_auto.retablir(data_manager, artiste, correction)
    fiche = {t.id: t for t in data_manager.get_artist_tracks(artiste.id)}[remix.id]
    assert [v.video_id for v in fiche.videos] == ["1LPMUVgEDRI"]
    assert "1LPMUVgEDRI" not in videos_refusees(fiche)


def test_remix_tiers_cree_par_regle_puis_retabli(data_manager, artiste):
    """Rétablir une fiche « remix par un tiers » créée par règle la supprime et
    rend la ligne Kworb à la proposition (2026-10-26)."""
    from src.services import revue_actions

    titre = "One Man Can Change The World - Rudimental Remix"
    t = Track(title="One Man Can Change the World (Rudimental Remix)", artist=artiste)
    data_manager.save_track(t)
    revue_actions._kworb_links().decide(artiste.name, titre, "tiers", t.id)
    cas = revue.Cas("kworb_proposition", None, titre, "", 0, {"kworb_title": titre}, "k")
    annulation = {"type": "fiche_kworb", "kworb_title": titre, "creee": t.id}
    data_manager.journaliser_correction(artiste.id, cas, "regle:kworb_tiers", "créée", annulation)
    _charger(data_manager, artiste)

    (correction,) = data_manager.corrections_revue(artiste.id)
    revue_auto.retablir(data_manager, artiste, correction)
    assert t.title not in _charger(data_manager, artiste)
    assert revue_actions._kworb_links().load(artiste.name)["decisions"] == {}


def _cas_kworb(titre, preuves):
    return revue.Cas(
        "kworb_proposition", None, titre, "", 0, {"kworb_title": titre, **preuves}, "k"
    )


def _observations_kworb(dm, track):
    return [
        o.value
        for o in dm.get_artist_observations(track.artist.id).get(track.id, [])
        if o.field == "spotify_streams" and o.source == "kworb"
    ]


def test_ligne_kworb_sommee_par_regle_puis_retablie(data_manager, artiste):
    """Règle du 2026-11-23 : la ligne va au remix existant (même durée) — ID
    posé, compteur Kworb ; Rétablir retire l'ID, le compteur, la décision."""
    from src.services import revue_actions

    t = Track(title="Back dans les bacs (Remix)", artist=artiste, duration=207)
    t.observations.append(Observation("duration", 207, "deezer"))
    data_manager.save_track(t)
    titre = "Back dans les bacs - IV My People Remix"
    identite = {"name": titre, "artists": [artiste.name], "duration": 208}
    cas = _cas_kworb(
        titre,
        {
            "spotify_id": "4uLU6hMCjMI75M1A2tKUQC",
            "streams": 162700,
            "daily": 12,
            "proposition": "existant",
            "existants": [[t.id, t.title]],
            "identite": identite,
        },
    )
    _charger(data_manager, artiste)
    compte_rendu, annulation = revue_auto._kworb_sommer(data_manager, None, cas, artiste=artiste)
    fiche = _charger(data_manager, artiste)[t.title]
    assert [int(v) for v in _observations_kworb(data_manager, fiche)] == [162700]
    assert fiche.spotify_id == annulation["spotify_id"] == "4uLU6hMCjMI75M1A2tKUQC"
    decisions = revue_actions._kworb_links().load(artiste.name)["decisions"]
    assert [d["kind"] for d in decisions.values()] == ["existant"]

    data_manager.journaliser_correction(
        artiste.id, cas, "regle:kworb_sommer", compte_rendu, annulation
    )
    (correction,) = data_manager.corrections_revue(artiste.id)
    revue_auto.retablir(data_manager, artiste, correction)
    fiche = _charger(data_manager, artiste)[t.title]
    assert fiche.spotify_id is None
    assert _observations_kworb(data_manager, fiche) == []
    assert revue_actions._kworb_links().load(artiste.name)["decisions"] == {}


def test_version_kworb_creee_par_regle_puis_retablie(data_manager, artiste, monkeypatch):
    """L'instrumental d'un remix devient une fiche à part, version du REMIX
    (`socle_de_version`) ; Rétablir la supprime et rend la proposition."""
    from src.services import revue_actions

    monkeypatch.setattr(
        "src.scrapers.spotify_web_scraper.lire_identite_page", lambda _sid: None, raising=False
    )
    socle = Track(title="Pose ton gun", artist=artiste, duration=220)
    remix = Track(title="Pose ton gun - IV My People Remix", artist=artiste, duration=228)
    data_manager.save_track(socle)
    data_manager.save_track(remix)
    titre = "Pose ton Gun - IV My People Remix (Instrumental)"
    cas = _cas_kworb(
        titre,
        {
            "spotify_id": "73VBwDGrq1VBwDCMHA21ji",
            "streams": 134821,
            "daily": 5,
            "proposition": "existant",
            "existants": [[remix.id, remix.title]],
            "parent_track_id": socle.id,
            "parent_title": socle.title,
            "remixer": "IV My People",
            "identite": {"name": titre, "artists": [artiste.name], "duration": 231},
        },
    )
    _charger(data_manager, artiste)
    compte_rendu, annulation = revue_auto._kworb_version(data_manager, None, cas, artiste=artiste)
    fiches = _charger(data_manager, artiste)
    creee = fiches[titre]
    assert annulation == {
        "type": "fiche_kworb",
        "kworb_title": titre,
        "creee": creee.id,
        "genius_id": None,
    }
    assert not creee.is_featuring
    assert [(r["type"], r["title"]) for r in creee.relationships] == [("version_of", remix.title)]

    data_manager.journaliser_correction(
        artiste.id, cas, "regle:kworb_version", compte_rendu, annulation
    )
    (correction,) = data_manager.corrections_revue(artiste.id)
    revue_auto.retablir(data_manager, artiste, correction)
    assert titre not in _charger(data_manager, artiste)
    assert revue_actions._kworb_links().load(artiste.name)["decisions"] == {}


def test_page_songbpm_retiree_par_regle_refusee_puis_levee_au_retablissement(data_manager, artiste):
    from src.utils.corrections_fiches import (
        CHAMP_PAGE_SONGBPM,
        origine_du_refus,
        pages_songbpm_refusees,
    )

    o = Track(title="All Day", artist=artiste, genius_id=10)
    o.observations += [
        Observation("duration", "310", "deezer"),
        Observation("bpm", "123", "reccobeats"),
    ]
    data_manager.save_track(o)
    r = Track(title="All Day (Kendrick Lamar Reference)", artist=artiste, genius_id=11)
    r.observations += [
        Observation("duration", "311", "songbpm"),
        Observation("bpm", "123", "songbpm"),
        Observation("key", "5", "songbpm"),
        Observation(CHAMP_PAGE_SONGBPM, "/@kanye-west/all-day", "songbpm"),
    ]
    data_manager.save_track(r)
    _charger(data_manager, artiste)

    assert len(revue_auto.corriger(data_manager, artiste).appliquees) == 1
    ref = _charger(data_manager, artiste)["All Day (Kendrick Lamar Reference)"]
    assert pages_songbpm_refusees(ref) == {"/@kanye-west/all-day"}
    assert origine_du_refus(ref, "page_songbpm", "/@kanye-west/all-day").startswith("regle:")

    (correction,) = data_manager.corrections_revue(artiste.id)
    revue_auto.retablir(data_manager, artiste, correction)
    ref = _charger(data_manager, artiste)["All Day (Kendrick Lamar Reference)"]
    assert pages_songbpm_refusees(ref) == set()
    assert ref.duration == 311


def test_l_isrc_et_l_apple_de_l_autre_page_partent_avec_l_id_refuse(data_manager, artiste):
    """« Higher » de The Game & Dr. Dre gardait l'ISRC, l'ID Apple et la durée
    Apple du « Higher » d'Eminem après le retrait (et le refus) de ses ID
    Spotify / Deezer par `id_catalogue_partage` (2026-11-02)."""
    from src.utils.corrections_fiches import memoriser_id_refuse

    eminem = Track(title="Higher", artist=artiste, genius_id=1, album="MTBMB Side B")
    eminem.spotify_id = "3eMs"
    eminem.observations += [
        Observation("isrc", "USUM72024267", "deezer"),
        Observation("duration", "222", "deezer"),
    ]
    data_manager.save_track(eminem)
    game = Track(title="Higher", artist=artiste, genius_id=2, album="Sirius Bizzness")
    game.observations += [
        Observation("isrc", "USUM72024267", "deezer"),
        Observation("duration", "222", "apple_music"),
    ]
    data_manager.save_track(game)
    _charger(data_manager, artiste)
    ids = {t.genius_id: t.id for t in artiste.tracks}
    for gid in (1, 2):
        data_manager.record_apple_music(ids[gid], "1545468585")
    _charger(data_manager, artiste)
    game = next(t for t in artiste.tracks if t.genius_id == 2)
    assert game.isrc == "USUM72024267" and game.apple_music_id == "1545468585"
    # Sans le refus : rien (deux pages au même ISRC restent à `id_partage`).
    assert revue.identite_derivee(game, revue.charger_contexte(data_manager, artiste)) is None

    memoriser_id_refuse(game, "3eMs", origine="regle:id_catalogue_partage")
    bilan = revue_auto.corriger(data_manager, artiste)
    assert any("ISRC USUM72024267" in a for a in bilan.appliquees), bilan.appliquees
    _charger(data_manager, artiste)
    game = next(t for t in artiste.tracks if t.genius_id == 2)
    eminem = next(t for t in artiste.tracks if t.genius_id == 1)
    assert game.isrc is None and game.apple_music_id is None and game.duration is None
    assert eminem.isrc == "USUM72024267" and eminem.apple_music_id == "1545468585"
    # Refusé, pas seulement retiré : un run le reposait, la règle le retirait
    # de nouveau (6 fois en décembre, B4).
    assert isrcs_refuses(game) == {"USUM72024267"} and not isrcs_refuses(eminem)

    (correction,) = [
        c for c in data_manager.corrections_revue(artiste.id) if c["track_id"] == game.id
    ]
    revue_auto.retablir(data_manager, artiste, correction)
    _charger(data_manager, artiste)
    game = next(t for t in artiste.tracks if t.genius_id == 2)
    assert game.isrc == "USUM72024267" and game.apple_music_id == "1545468585"
    assert game.duration == 222 and not isrcs_refuses(game)


def test_l_edition_a_l_isrc_de_l_autre_page_lui_est_rendue(data_manager, artiste):
    """« Cellphone » de The Game gardait l'édition Bonus (Deezer 102718188)
    notée avec la page Deezer 87204097, partie ensuite chez « Cellphone ft.
    Dubb » par `id_catalogue_partage` : son ISRC est celui de l'autre page
    (invariant `isrc_edition_autre_fiche`, 2026-11-03)."""
    from src.utils.corrections_fiches import memoriser_deezer_refuse

    dubb = Track(title="Cellphone ft. Dubb", artist=artiste, genius_id=1)
    dubb.deezer_id = 87204097
    dubb.observations += [Observation("isrc", "USKO11401324", "deezer")]
    data_manager.save_track(dubb)
    cell = Track(title="Cellphone", artist=artiste, genius_id=2, album="Blood Moon")
    data_manager.save_track(cell)
    _charger(data_manager, artiste)
    ids = {t.genius_id: t.id for t in artiste.tracks}
    label = "Blood Moon: Year Of The Wolf (Bonus Edition)"
    data_manager.record_track_edition(
        ids[2], label, source="deezer", deezer_id=102718188, isrc="USKO11401324", duration=239
    )
    cell = next(t for t in artiste.tracks if t.genius_id == 2)
    # Sans le refus : rien.
    assert revue.identite_derivee(cell, revue.charger_contexte(data_manager, artiste)) is None

    memoriser_deezer_refuse(cell, 87204097, origine="regle:id_catalogue_partage")
    bilan = revue_auto.corriger(data_manager, artiste)
    assert any(label in a for a in bilan.appliquees), bilan.appliquees
    assert data_manager.get_track_editions(ids[2]) == []
    assert [e["label"] for e in data_manager.get_track_editions(ids[1])] == [label]

    (correction,) = [
        c for c in data_manager.corrections_revue(artiste.id) if c["track_id"] == ids[2]
    ]
    revue_auto.retablir(data_manager, artiste, correction)
    assert [e["label"] for e in data_manager.get_track_editions(ids[2])] == [label]
    assert data_manager.get_track_editions(ids[1]) == []


def test_deezer_isrc_d_un_membre_rattache_chez_le_membre_puis_retabli(
    data_manager, artiste, monkeypatch
):
    """*OSO / Hat Trick* (2026-11-20) : la réédition créditée à Caballero &
    JeanJass réunit les albums SOLO des deux membres ; l'ISRC est celui d'une
    fiche de Caballero. La parution va à SA fiche, chez lui ; rien n'est créé
    chez le duo. Rétablie, le lien part de chez le membre."""
    from src.models.artist import ArtistRelation
    from src.services import ecarts_deezer as ed

    monkeypatch.setattr(revue_auto, "REGLES_DEEZER_BRANCHEES", True)
    membre = Artist(name="Caballero")
    membre.id = data_manager.save_artist(membre)
    data_manager.save_track(Track(title="Ya no sé", artist=membre, genius_id=6662568, isrc="BEEO1"))
    data_manager.record_artist_relations(
        artiste.id, [ArtistRelation(related_name="Caballero", kind="has_member")]
    )
    _ecarts_deezer(
        data_manager, artiste, ed.PisteDeezer(id=9, title="Ya no se", duration=180, isrc="BEEO1")
    )
    _charger(data_manager, artiste)

    bilan = revue_auto.corriger(data_manager, artiste)
    assert len(bilan.appliquees) == 1 and not bilan.echecs, bilan
    assert _charger(data_manager, artiste) == {}  # rien créé chez la formation
    (fiche,) = data_manager.get_artist_tracks(membre.id)
    assert "Hourvari" in {r["title"] for r in data_manager.get_track_releases(fiche.id)}

    (correction,) = data_manager.corrections_revue(artiste.id)
    revue_auto.retablir(data_manager, artiste, correction)
    assert "Hourvari" not in {r["title"] for r in data_manager.get_track_releases(fiche.id)}


def test_credits_api_confirmes_normaux_le_reste_indecidable(data_manager, artiste):
    """Décision utilisateur 2026-11-22 : un crédit 🎫 confirmé au même rôle par
    une autre source → ✓ Normal ; sans autre info → indécidable."""
    from datetime import datetime

    from src.models.track import Credit, CreditRole
    from src.utils.revue_repository import VERDICT_INDECIDABLE, VERDICT_NORMAL

    lu = datetime(2026, 11, 15)
    a = Track(title="Arguing", artist=artiste, genius_id=21, last_scraped=lu)
    a.credits = [
        Credit("Plain Pat", CreditRole.PRODUCER, source="genius"),
        Credit("Kid Cudi", CreditRole.PROGRAMMER, source="genius_api"),
    ]
    data_manager.save_track(a)
    b = Track(title="Liberian", artist=artiste, genius_id=22, last_scraped=lu)
    b.credits = [
        Credit("Plain Pat", CreditRole.PRODUCER, source="genius"),
        Credit(
            "Mike Dean",
            CreditRole.MIXING_ENGINEER,
            source="genius_api",
            confirmations=frozenset({"discogs"}),
        ),
    ]
    data_manager.save_track(b)
    _charger(data_manager, artiste)

    bilan = revue_auto.corriger(data_manager, artiste, seulement=frozenset({"credits_api"}))
    assert len(bilan.appliquees) == 2
    verdicts = {
        v["morceau"]: v["verdict"] for v in data_manager.verdicts_revue(artiste.id).values()
    }
    assert verdicts == {"Arguing": VERDICT_INDECIDABLE, "Liberian": VERDICT_NORMAL}
    actifs = revue.analyser(data_manager, artiste).actifs
    assert not [c for c in actifs if c.detecteur == "credits_api"]

    # « ↩ Rétablir » rend le cas à l'humain ; la règle ne le reprend plus.
    corrections = {c["morceau"]: c for c in data_manager.corrections_revue(artiste.id)}
    assert corrections["Arguing"]["action"] == "regle:indecidable"
    revue_auto.retablir(data_manager, artiste, corrections["Arguing"])
    assert "Arguing" not in {v["morceau"] for v in data_manager.verdicts_revue(artiste.id).values()}
    assert (
        revue_auto.corriger(data_manager, artiste, seulement=frozenset({"credits_api"})).appliquees
        == []
    )


def test_credits_api_confirmes_par_un_role_voisin(data_manager, artiste):
    """Décision utilisateur 2026-11-23 : la même personne dans la même famille
    de rôles (production, écriture) confirme un crédit 🎫, page Genius comprise ;
    chanter n'est pas écrire (« Lil B (Vocals) » / Writer)."""
    from datetime import datetime

    from src.models.track import Credit, CreditRole
    from src.utils.revue_repository import VERDICT_INDECIDABLE, VERDICT_NORMAL

    lu = datetime(2026, 11, 15)
    a = Track(title="BGYCFMB", artist=artiste, genius_id=31, last_scraped=lu)
    a.credits = [
        Credit("Lil B", CreditRole.WRITER, source="genius"),
        Credit("Lil B", CreditRole.LYRICIST, source="genius_api"),
        Credit("Lil B", CreditRole.COMPOSER, source="genius_api"),
        Credit("Plain Pat", CreditRole.ADDITIONAL_PRODUCTION, source="genius"),
        Credit("Plain Pat", CreditRole.PRODUCER, source="genius_api"),
    ]
    data_manager.save_track(a)
    b = Track(title="Vocals", artist=artiste, genius_id=32, last_scraped=lu)
    b.credits = [
        Credit("Lil B", CreditRole.WRITER, source="genius"),
        Credit("Lil B", CreditRole.VOCALS, source="genius_api"),
    ]
    data_manager.save_track(b)
    _charger(data_manager, artiste)

    bilan = revue_auto.corriger(data_manager, artiste, seulement=frozenset({"credits_api"}))
    assert len(bilan.appliquees) == 2
    verdicts = {
        v["morceau"]: v["verdict"] for v in data_manager.verdicts_revue(artiste.id).values()
    }
    assert verdicts == {"BGYCFMB": VERDICT_NORMAL, "Vocals": VERDICT_INDECIDABLE}


def test_credits_api_d_une_page_a_relire_ne_sont_pas_tranches(data_manager, artiste):
    """Page jamais relue depuis le détail API : un run peut les confirmer."""
    from datetime import datetime

    from src.models.track import Credit, CreditRole

    t = Track(title="Rapline II", artist=artiste, genius_id=23, last_scraped=datetime(2026, 11, 15))
    t.genius_detail_checked_at = "2026-11-20T13:22:32"
    t.credits = [Credit("Kid Cudi", CreditRole.PROGRAMMER, source="genius_api")]
    data_manager.save_track(t)
    _charger(data_manager, artiste)
    assert (
        revue_auto.corriger(data_manager, artiste, seulement=frozenset({"credits_api"})).appliquees
        == []
    )


def test_l_isrc_d_un_autre_artiste_n_est_pas_deja_en_base(data_manager):
    """*Avant Goût*, *Balafrés* : disques en duo de Swift Guad et Paco. La fiche de
    Swift Guad ne peut recevoir la participation de Paco, qui a la sienne ; lue
    sur toute la base, elle faisait échouer « rattacher » à chaque run (2026-12-21,
    40 cas). Les fiches des membres d'une formation, elles, comptent (*OSO*)."""
    from src.models import Artist, ArtistRelation, Track
    from src.services.revue_auto import contexte_deezer

    def artiste(nom, isrc=None):
        a = Artist(name=nom)
        a.id = data_manager.save_artist(a)
        if isrc:
            data_manager.save_track(Track(title=f"De {nom}", artist=a, isrc=isrc))
        a.tracks = data_manager.get_artist_tracks(a.id)
        return a

    artiste("Swift Guad", "FRPIW1700010")
    membre = artiste("Caballero", "BEP011900001")
    paco = artiste("Paco", "FRPIW2000190")
    duo = artiste("Caballero & JeanJass")
    data_manager.record_artist_relations(
        duo.id,
        [
            ArtistRelation(
                related_name=membre.name,
                kind="has_member",
                source="musicbrainz",
                status="confirmed",
                related_artist_id=membre.id,
            )
        ],
    )
    assert set(contexte_deezer(data_manager, paco)[0]) == {"FRPIW2000190"}
    assert set(contexte_deezer(data_manager, duo)[0]) == {"BEP011900001"}


def test_un_geste_qui_ignore_la_fiche_du_cas_est_sans_fiche():
    """Un correcteur dont le paramètre s'appelle `_track` n'attend aucune fiche :
    hors de `_SANS_FICHE`, un cas sans fiche désignée échoue (« fiche
    introuvable »). `deezer_rattacher_prise` y manquait (2026-12-21 : Outkast
    *Big Boi & Dre Present…*, « Steve Berman (skit) », « LAST BREATH »)."""
    import inspect

    #: Ses cas portent toujours leur fiche, qu'il relit lui-même.
    avec_fiche = {"retirer_video_recherche"}
    ignorent = {
        action
        for action, geste in revue_auto._CORRECTEURS_DE_REGLE.items()
        if "_track" in inspect.signature(geste).parameters
    }
    assert ignorent - avec_fiche <= revue_auto._SANS_FICHE


# ── Revue du 2026-12-22 : la chaîne des règles ───────────────────────────────


@pytest.mark.parametrize("humain", [True, False])
def test_une_garde_a_l_humain_arrete_la_chaine(monkeypatch, humain):
    """« Pas ma règle » passe à la suivante ; « à l'humain », non (B2)."""
    from src.services import politiques_revue as pol

    suivante = pol.Arbitrage("rattacher", "deezer_appliquer", "même titre")
    monkeypatch.setattr(pol, "arbitrage_deezer", lambda *a, **k: pol.A_L_HUMAIN if humain else None)
    monkeypatch.setattr(pol, "arbitrage_etendu", lambda *a: suivante)
    cas = revue.Cas("deezer_link_candidate", 1, "X", "", 0, {}, "k", nature=revue.DECISION)
    panneau = SimpleNamespace(actifs=[cas])
    rendu = revue_auto.cas_par_regle(panneau, {}, None, deezer=({}, set()), etendues=True)
    assert rendu == ([] if humain else [(cas, suivante)])


def test_le_correcteur_prend_la_fiche_designee(monkeypatch):
    """Il la recherchait dans un autre ordre, et en trouvait une autre (B3)."""
    a, b = Track(id=10, title="Interlude (HLM)"), Track(id=11, title="Interlude 2 (HLM)")
    artiste = SimpleNamespace(id=1, tracks=[a, b])
    monkeypatch.setattr(
        revue_auto, "_rattacher_a", lambda dm, art, preuve, fiche, par: (fiche.id, {})
    )
    cas = revue.Cas("deezer_absent", None, "Interlude", "", 0, {"ecart": {}}, "k")
    rendu = revue_auto._deezer_rattacher_fiche(None, None, cas, artiste=artiste, cible_id=11)
    assert rendu[0] == 11

    monkeypatch.setattr(revue_auto, "charger_contexte", lambda *a: None)
    monkeypatch.setattr(revue_auto, "cibles_des_rattachements", lambda ctx: [])
    with pytest.raises(LookupError):
        revue_auto._deezer_rattacher_fiche(None, None, cas, artiste=artiste, cible_id=99)


def test_un_geste_sans_effet_rend_le_cas_normal(monkeypatch):
    """« existe déjà — rien » revenait à chaque run, compté comme une correction (B4)."""
    from src.services import revue_actions

    tranches = []
    dm = SimpleNamespace(
        dernier_id_de_fiche=lambda: 0, trancher_cas=lambda *a, **k: tranches.append(a)
    )
    monkeypatch.setattr(
        revue_actions, "_deezer_appliquer", lambda ctx, cas: "« X » existe déjà — rien"
    )
    cas = revue.Cas("deezer_absent", None, "X", "", 0, {"ecart": {"piste": {"id": 9}}}, "k")
    _, annulation = revue_auto._deezer_appliquer(
        dm, None, cas, artiste=SimpleNamespace(id=1, tracks=[])
    )
    assert annulation == {"type": "verdict"} and tranches == [(1, "deezer_absent", "k")]
