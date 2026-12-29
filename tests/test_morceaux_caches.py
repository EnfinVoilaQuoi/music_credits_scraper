"""Le morceau caché au bout d'un fichier a sa fiche (décision utilisateur 2026-12-28)."""

from __future__ import annotations

import pytest

from src.models import Artist, Track
from src.presentation.fiche import onglet_samples, onglet_streams
from src.services import morceaux_caches as service
from src.services import revue, revue_actions
from src.utils import morceaux_caches as mc
from src.utils.observation import Observation
from src.utils.track_soeurs import relations_de_la_page

TEXTE = "[Couplet 1 : Vald]\nJ'ai du taga\n\n"
CACHE = '[Morceau caché  - "Poisson"]\n[Refrain : Vald]\nJe suis un poisson'


@pytest.fixture
def vald(data_manager):
    a = Artist(name="Vald")
    a.id = data_manager.save_artist(a)
    return a


def _fiche(dm, artiste, titre="Taga", paroles=TEXTE + CACHE, durees=(), **champs):
    t = Track(title=titre, artist=artiste, album="NQNT 2")
    t.genius_id = champs.pop("genius_id", 1)
    t.genius_url = f"https://genius.com/{t.genius_id}"
    t.lyrics.text, t.lyrics.source = paroles, "genius"
    for k, v in champs.items():
        setattr(t, k, v)
    t.observations = [Observation("duration", d, s) for d, s in durees]
    t.id = dm.save_track(t)
    dm.record_pending(t)
    return _relue(dm, artiste, t.id)


def _relue(dm, artiste, tid):
    return next(t for t in dm.get_artist_tracks(artiste.id) if t.id == tid)


@pytest.mark.parametrize(
    ("ligne", "titre"),
    [
        ('[Morceau caché  - "Poisson"]', "Poisson"),
        ('MORCEAU CACHÉ: "Un Endroit" (Prod: Kings)', "Un Endroit"),
        ("Morceau caché - Des astres (Produit par Hologram Lo') (5:09)", "Des astres"),
        ("A Mi-Chemin (morceau caché)", "A Mi-Chemin"),
        ('[Chanson cachée : "Impasse Désillusion"]', "Impasse Désillusion"),
        ("[Croissant céleste: son caché (Prod Seeks) ]", "Croissant céleste"),
        ("Morceau caché (Produit par PR, Congo Bill & Ocho) (4:03)", None),
        ("[MORCEAU CACHÉ]", None),
        ("[Ghost Track]", None),
    ],
)
def test_l_annonce_et_son_titre(ligne, titre):
    """Les graphies de la base, au 2026-12-28."""
    assert mc.annonce(f"[Couplet]\nun vers\n\n{ligne}\n[Couplet]\nun autre") == ligne
    assert mc.titre_annonce(ligne) == titre


@pytest.mark.parametrize(
    "vers",
    [
        "Laisse-moi être un ghost track, j’étais déjà un gosse las",
        "I give 'em a hidden track and then tell 'em to spin it backwards",
        "Un son caché dans la brume et personne ne le voit",
    ],
)
def test_un_vers_n_annonce_rien(vers):
    assert mc.annonce(f"[Couplet]\n{vers}\nfin") is None


def test_les_paroles_se_separent_et_la_relecture_ne_les_recolle_pas(data_manager, vald):
    taga = _fiche(data_manager, vald)
    poisson = _fiche(data_manager, vald, "Poisson", None, genius_id=2)
    assert service.relier(
        data_manager, taga, poisson, "Vald", coupure='[Morceau caché  - "Poisson"]'
    )
    taga = _relue(data_manager, vald, taga.id)
    assert taga.lyrics.text == TEXTE.rstrip()
    assert "Je suis un poisson" in _relue(data_manager, vald, poisson.id).lyrics.text

    taga.lyrics.text = TEXTE + CACHE  # la page Genius, relue par un run crédits
    data_manager.save_track(taga)
    assert _relue(data_manager, vald, taga.id).lyrics.text == TEXTE.rstrip()


def test_les_paroles_du_cache_ne_sont_jamais_remplacees(data_manager, vald):
    taga = _fiche(data_manager, vald)
    poisson = _fiche(data_manager, vald, "Poisson", "[Refrain]\nLa vraie page", genius_id=2)
    service.relier(data_manager, taga, poisson, "Vald", coupure="[Morceau caché")
    assert _relue(data_manager, vald, poisson.id).lyrics.text == "[Refrain]\nLa vraie page"


def test_une_coupure_introuvable_leve_sans_rien_ecrire(data_manager, vald):
    taga = _fiche(data_manager, vald)
    with pytest.raises(ValueError, match="introuvable"):
        service.creer(data_manager, vald, taga, "Poisson", coupure="[Partie 9]")
    assert [t.title for t in data_manager.get_artist_tracks(vald.id)] == ["Taga"]


def test_le_principal_garde_sa_duree_seul(data_manager, vald):
    """« Taga » : 315 s chez Deezer et Spotify, 190 s sur le CD (Discogs)."""
    durees = [(315, "deezer"), (314, "spotify_web"), (190, "discogs"), (187, "ytmusic")]
    taga = _fiche(data_manager, vald, durees=durees)
    assert taga.duration == 315
    service.creer(data_manager, vald, taga, "Poisson")
    assert _relue(data_manager, vald, taga.id).duration in (187, 190)


@pytest.mark.parametrize(
    ("durees", "gardees"),
    [
        ([(541, "deezer"), (542, "ytmusic")], ["deezer", "ytmusic"]),  # rien ne les sépare
        ([(241, "deezer"), (247, "youtube")], ["deezer", "youtube"]),  # deux masterings
        ([(525, "deezer"), (282, "discogs")], ["discogs"]),
        ([(525, "manual"), (282, "discogs")], ["manual", "discogs"]),
        ([], []),
    ],
)
def test_durees_du_morceau_seul(durees, gardees):
    obs = [Observation("duration", d, s) for d, s in durees]
    assert [o.source for o in mc.durees_du_morceau_seul(obs)] == gardees


def test_la_fiche_creee_suit_le_principal(data_manager, vald):
    casino = _fiche(data_manager, vald, "Casino", primary_artist_name="Espiiem", is_featuring=True)
    cree = service.creer(
        data_manager, vald, casino, "Un Endroit", duree=(200, "genius"), producteurs=("Kings",)
    )
    relue = _relue(data_manager, vald, cree.id)
    assert (relue.album, relue.primary_artist_name, relue.duration) == ("NQNT 2", "Espiiem", 200)
    assert [c.name for c in relue.credits] == ["Kings"]


def test_jamais_deux_fiches_au_meme_titre(data_manager, vald):
    taga = _fiche(data_manager, vald)
    _fiche(data_manager, vald, "Poisson", None, genius_id=2)
    with pytest.raises(ValueError, match="existe déjà"):
        service.creer(data_manager, vald, taga, "Poisson")


def test_le_cache_dit_ou_ses_streams_sont_comptes(data_manager, vald):
    taga = _fiche(data_manager, vald)
    service.creer(data_manager, vald, taga, "Poisson")
    fiches = data_manager.get_artist_tracks(vald.id)
    taga, poisson = (next(t for t in fiches if t.title == n) for n in ("Taga", "Poisson"))
    assert mc.principaux_par_cache(fiches) == {poisson.id: [taga]}

    def textes(onglet):
        return [e.libelle for s in onglet.sections for e in s.entrees]

    assert "Compté avec « Taga » (morceau caché)" in textes(onglet_streams(poisson, [taga]))
    assert onglet_samples(poisson, cache_dans=[taga]).sections[0].titre == "Caché dans"
    assert onglet_samples(taga).sections[0].titre == "Morceau caché"
    poisson.streams.spotify_streams = 653341  # « Samedi soir » : sa propre piste
    assert not any("Compté avec" in t for t in textes(onglet_streams(poisson, [taga])))


@pytest.mark.parametrize("deja", [False, True])
def test_le_panneau_propose_et_l_humain_separe(data_manager, vald, deja):
    taga = _fiche(data_manager, vald)
    if deja:
        _fiche(data_manager, vald, "Poisson", None, genius_id=2)
    vald.tracks = data_manager.get_artist_tracks(vald.id)

    def cas():
        return [
            c for c in revue.analyser(data_manager, vald).actifs if c.detecteur == "morceau_cache"
        ]

    (trouve,) = cas()
    assert trouve.track_id == taga.id and trouve.nature == revue.DECISION
    (action,) = revue_actions.actions_pour(trouve)
    ctx = revue_actions.ContexteAction(data_manager, vald, {t.id: t for t in vald.tracks})
    action.executer(ctx, trouve)
    vald.tracks = data_manager.get_artist_tracks(vald.id)
    assert sorted(t.title for t in vald.tracks) == ["Poisson", "Taga"]
    assert cas() == []


def test_une_relation_a_la_main_ne_bloque_pas_celles_de_genius():
    manuelle = {"type": mc.TYPE, "title": "Poisson", "origine": "manuel"}
    sample = {"type": "samples", "title": "X", "artist": "Y"}
    assert relations_de_la_page([manuelle], [sample]) == [sample, manuelle]
    assert relations_de_la_page(None, [sample]) == [sample]
    assert relations_de_la_page([sample, manuelle], [sample]) is None
    assert relations_de_la_page([manuelle], []) is None


def _disque(*pistes, notes=""):
    return {
        "tracklist": [{"position": p, "title": t, "type_": "track"} for p, t in pistes],
        "notes": notes,
    }


@pytest.mark.parametrize(
    ("disque", "attendu"),
    [
        # Sinik, *La main sur le cœur* : « 13b ».
        (
            _disque(("13", "100 Mesures De Haine"), ("13b", "(Hidden Bonus Track)")),
            [("100 Mesures De Haine", None)],
        ),
        # *Double Hélice 2*, CD : la piste les joint, la note le redit.
        (
            _disque(
                ("13", "Voler / Blessé (Hidden Track)"),
                notes='Track 13 include a hidden track named "Blessé" exclusive to CD release',
            ),
            [("Voler", "Blessé")],
        ),
        (
            _disque(("18", "On S'en Sort Bien"), notes="Track 18 contains a hidden track (18.2)."),
            [("On S'en Sort Bien", None)],
        ),
        (
            _disque(("10", "C'est Ici Que La Vie Commence"), notes="10b is a hidden track"),
            [("C'est Ici Que La Vie Commence", None)],
        ),
        # Kanye, *Late Registration* : « Late » a sa place et son titre.
        (
            _disque(("20", "We Can Make It"), ("21", "Late"), notes="Track 21 is a hidden track."),
            [],
        ),
        (_disque(("42", "Late (Hidden Track)")), []),
        (_disque(("1", "Hidden Sign")), []),
        (_disque(("1", "Titre")), []),
    ],
)
def test_ce_que_discogs_annonce(disque, attendu):
    assert mc.annonces_discogs(disque) == attendu


def test_le_panneau_lit_discogs_une_seule_fois_par_lien(data_manager, vald):
    taga = _fiche(data_manager, vald, paroles=TEXTE)
    ctx = revue.contexte([taga])
    assert revue.morceau_cache_annonce(taga, ctx) is None
    ctx.caches_discogs = {taga.id: None}
    motif, preuves = revue.morceau_cache_annonce(taga, ctx)
    assert "Discogs" in motif and preuves["titre"] is None
    service.creer(data_manager, vald, taga)
    assert revue.morceau_cache_annonce(_relue(data_manager, vald, taga.id), ctx) is None


LRC = """[00:01.00] j'ai du taga pour mon anniv
[01:00.00] ta gueule quand on arrive
[03:18.00] je suis un poisson dans l'eau
[03:20.00] je nage dans l'ocean bleu
[03:22.00] et j'aime les algues vertes
[03:24.00] personne ne me voit passer"""
VERS = """[Refrain : Vald]
Je suis un poisson, dans l'eau
Je nage dans l'océan bleu
[Couplet]
Et j'aime les algues vertes
Personne ne me voit passer"""


@pytest.mark.parametrize("entete", ["", "Refrain/intro:\n"])  # « Poisson »
def test_les_paroles_synchronisees_se_separent(entete):
    debut = mc.debut_dans_le_lrc(LRC, entete + VERS)
    assert debut == 198.0
    principal, cache = mc.separer_lrc(LRC, debut)
    assert principal.splitlines()[-1] == "[01:00.00] ta gueule quand on arrive"
    assert cache.splitlines()[0] == "[00:00.00] je suis un poisson dans l'eau"
    assert cache.splitlines()[-1].startswith("[00:06.00]")


@pytest.mark.parametrize("paroles", [None, "[Refrain]\nUn seul vers", "a\nb\nc\nd\ne"])
def test_un_lrc_du_seul_principal_ne_se_coupe_pas(paroles):
    assert mc.debut_dans_le_lrc(LRC, paroles) is None


# ── Le LRC du fichier commun, coupé au recalcul (2026-12-29) ─────────────────

VERS_CACHES = """[Refrain : Vald]
Je suis un poisson dans l'eau
Je nage dans l'ocean bleu
Et j'aime les algues vertes
Personne ne me voit passer"""
VERS_DU_PRINCIPAL = "[Couplet]\nPremier couplet du morceau principal\nVoici le dernier vers ici"
LRC_COMMUN = "\n".join(
    [
        "[00:10.00] premier couplet du morceau principal",
        "[02:30.00] voici le dernier vers ici",
        "[03:20.00] je suis un poisson dans l'eau",
        "[03:24.00] je nage dans l'ocean bleu",
        "[03:28.00] et j'aime les algues vertes",
        "[03:32.00] personne ne me voit passer",
    ]
)


def _avec_lrc_commun(dm, vald, duree_cache=(124, "deezer")):
    cache = _fiche(
        dm, vald, "Poisson", VERS_CACHES, [duree_cache] if duree_cache else (), genius_id=2
    )
    taga = _fiche(dm, vald, "Taga", VERS_DU_PRINCIPAL, [(315, "deezer"), (190, "discogs")])
    dm.upsert_observations(taga.id, [Observation("lyrics_synced", LRC_COMMUN, "lrclib")])
    assert service.relier(dm, taga, cache, "Vald")
    return _relue(dm, vald, taga.id), _relue(dm, vald, cache.id)


def test_le_recalcul_donne_a_chacun_sa_part_du_lrc(data_manager, vald):
    """« Poisson », 124 s au bout de 315 : il commence à 191 s, neuf secondes de musique
    avant son premier vers. L'observation de la source reste entière."""
    taga, poisson = _avec_lrc_commun(data_manager, vald)
    assert taga.lyrics.synced.splitlines()[-1] == "[02:30.00] voici le dernier vers ici"
    assert taga.lyrics.synced_source == "LRCLIB"
    lignes = poisson.lyrics.synced.splitlines()
    assert lignes[0] == "[00:09.00] je suis un poisson dans l'eau"
    assert lignes[-1] == "[02:04.00]"  # la fin du fichier
    assert poisson.lyrics.synced_source == mc.LABEL_LRC
    assert data_manager.rematerialiser() == {}  # le recalcul est stable


def test_un_lrc_publie_pour_le_cache_seul_passe_devant(data_manager, vald):
    _, poisson = _avec_lrc_commun(data_manager, vald)
    sien = mc.decouper_lrc(LRC_COMMUN, VERS_CACHES, [315], 124)[1].replace("09.00", "09.50")
    data_manager.upsert_observations(poisson.id, [Observation("lyrics_synced", sien, "lrclib")])
    assert _relue(data_manager, vald, poisson.id).lyrics.synced_source == "LRCLIB"


def test_sans_duree_la_part_du_cache_commence_a_son_premier_vers(data_manager, vald):
    _, poisson = _avec_lrc_commun(data_manager, vald, duree_cache=None)
    lignes = poisson.lyrics.synced.splitlines()
    assert (lignes[0][:10], lignes[-1]) == ("[00:00.00]", "[01:55.00]")  # 315 - 200


def test_une_intro_ecrite_autrement_se_retrouve_au_silence():
    """« Règlement de compte » de Sinik : Genius ouvre sur des mots que le LRC n'a pas."""
    intro = "[Intro]\nPour Yonea Neochrome\nIls sont la depuis\nToujours inquiets\nInclassable\n"
    assert mc.debut_dans_le_lrc(LRC_COMMUN, intro + VERS_CACHES) == 200.0
    assert mc.debut_dans_le_lrc(LRC_COMMUN, intro + "Un tout autre texte\nsans rapport") is None
