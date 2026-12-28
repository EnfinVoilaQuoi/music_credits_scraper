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
