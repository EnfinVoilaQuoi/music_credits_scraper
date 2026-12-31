"""Rapprochement WhoSampled ↔ fiche (PUR) : ID YouTube d'abord, puis juge de
titres + artiste ; appariement d'un sample au même original Genius."""

from types import SimpleNamespace

from src.scrapers.whosampled_parse import ConnexionSample, PageMorceau
from src.utils.whosampled_match import (
    apparier_aux_genius,
    confirme_le_morceau,
    fiche_du_morceau,
    index_videos,
    lignes_du_morceau,
    meme_artiste,
)


def _fiche(titre, artiste="Jungle Jack", videos=()):
    return SimpleNamespace(
        title=titre,
        artist=SimpleNamespace(name=artiste),
        videos=[SimpleNamespace(video_id=v) for v in videos],
    )


def _page(titre="Dragons Aquatiques", artiste="Jungle Jack", youtube_id=None, connexions=()):
    return PageMorceau(
        titre=titre, artiste=artiste, youtube_id=youtube_id, connexions=list(connexions)
    )


def test_rattache_par_id_youtube():
    bonne = _fiche("Dragons Aquatiques", videos=["GOMoxXz7H4c"])
    autre = _fiche("Autre", videos=["xxxxxxxxxxx"])
    r = fiche_du_morceau(_page(youtube_id="GOMoxXz7H4c"), [bonne, autre])
    assert r.track is bonne and r.preuve == "youtube" and r.sur


def test_id_youtube_sur_deux_fiches_reste_ambigu():
    a = _fiche("V1", videos=["PARTAGE0000"])
    b = _fiche("V2", videos=["PARTAGE0000"])
    r = fiche_du_morceau(_page(youtube_id="PARTAGE0000"), [a, b])
    assert r.track is None and r.preuve == "youtube_partage" and not r.sur


def test_repli_titre_et_artiste_quand_id_inconnu():
    # ID présent mais absent de nos vidéos → repli sur le titre + artiste.
    fiche = _fiche("Dragons Aquatiques", videos=["uneautrevid"])
    r = fiche_du_morceau(_page(youtube_id="INCONNU0000"), [fiche])
    assert r.track is fiche and r.preuve == "titre"


def test_titre_equivalent_mais_autre_artiste_ne_rattache_pas():
    fiche = _fiche("Dragons Aquatiques", artiste="Quelqu'un d'autre")
    r = fiche_du_morceau(_page(titre="Dragons Aquatiques", artiste="Jungle Jack"), [fiche])
    assert r.track is None and r.preuve == "absent"


def test_titre_ambigu_ne_rattache_pas():
    a = _fiche("Intro")
    b = _fiche("Intro")
    r = fiche_du_morceau(_page(titre="Intro", youtube_id=None), [a, b])
    assert r.track is None and r.preuve == "titre_ambigu"


def test_meme_artiste_normalise_et_sans_nom():
    f = _fiche("T", artiste="Jazzy Bazz")
    assert meme_artiste("JAZZY BAZZ", f)
    assert not meme_artiste("Nekfeu", f)
    assert meme_artiste(None, f)  # sans nom WhoSampled, le titre portera seul


def test_confirme_par_youtube_et_refuse_un_id_etranger():
    fiche = _fiche("Dragons Aquatiques", videos=["GOMoxXz7H4c"])
    assert confirme_le_morceau(_page(youtube_id="GOMoxXz7H4c"), fiche) == "youtube"
    # ID présent mais pas le nôtre → autre enregistrement, refusé même à titre égal.
    assert confirme_le_morceau(_page(youtube_id="ETRANGER000"), fiche) is None


def test_confirme_par_titre_quand_la_page_n_a_pas_d_id():
    fiche = _fiche("Dragons Aquatiques", artiste="Jungle Jack")
    assert confirme_le_morceau(_page(youtube_id=None), fiche) == "titre"
    autre = _fiche("Tout autre titre", artiste="Jungle Jack")
    assert confirme_le_morceau(_page(youtube_id=None), autre) is None


def test_lignes_du_morceau_mappe_les_connexions():
    conn = ConnexionSample(
        titre="Les Fleurs",
        artiste="Patrice Gelsi",
        annee=1983,
        element="Multiple Elements",
        sample_url="/sample/1/x/",
    )
    (ligne,) = lignes_du_morceau(_page(connexions=[conn]))
    assert ligne == {
        "type": "samples",
        "element": "Multiple Elements",
        "sampled_title": "Les Fleurs",
        "sampled_artist": "Patrice Gelsi",
        "sampled_year": 1983,
        "sampled_url": "/sample/1/x/",
    }


def test_apparier_donne_le_track_id_de_genius():
    ws = [{"type": "samples", "sampled_title": "Solaire", "sampled_artist": "Yaron Herman"}]
    genius = [
        {
            "type": "samples",
            "sampled_title": "Solaire",
            "sampled_artist": "Yaron Herman",
            "sampled_track_id": 77,
        }
    ]
    (out,) = apparier_aux_genius(ws, genius)
    assert out["sampled_track_id"] == 77
    assert ws[0].get("sampled_track_id") is None  # l'entrée d'origine n'est pas modifiée


def test_apparier_laisse_un_sample_que_genius_n_a_pas():
    ws = [{"type": "samples", "sampled_title": "Cra$h", "sampled_artist": "Oxmo Puccino"}]
    genius = [
        {
            "type": "samples",
            "sampled_title": "Solaire",
            "sampled_artist": "Yaron",
            "sampled_track_id": 77,
        }
    ]
    (out,) = apparier_aux_genius(ws, genius)
    assert "sampled_track_id" not in out or out["sampled_track_id"] is None


def test_apparier_concorde_par_titre_equivalent_pas_par_artiste_divergent():
    # Même titre, artistes renseignés qui divergent → pas le même original.
    ws = [{"type": "samples", "sampled_title": "O", "sampled_artist": "A"}]
    genius = [
        {"type": "samples", "sampled_title": "O", "sampled_artist": "B", "sampled_track_id": 9}
    ]
    (out,) = apparier_aux_genius(ws, genius)
    assert out.get("sampled_track_id") is None


def test_index_videos_groupe_par_id():
    a = _fiche("A", videos=["v1", "v2"])
    b = _fiche("B", videos=["v2"])
    idx = index_videos([a, b])
    assert idx["v1"] == [a] and idx["v2"] == [a, b]
