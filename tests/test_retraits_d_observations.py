"""Crible : un retrait d'observation vaut pour TOUTES les lignes sœurs.

Depuis le 2026-10-29, la fin de transaction d'un écrivain (`_recalculer_touchees`)
unit les observations de chaque famille de lignes sœurs : une observation posée
sur UNE ligne rejoint les autres (« Outro » : 167 s chez Josman, 421 s chez
Népal). Le revers : une observation retirée d'une seule ligne REVIENT par cette
union. Toute fonction de `track_repository` qui exécute un
`DELETE FROM observations` appelle donc `effacer_chez_les_soeurs` — sauf la
liste FERMÉE ci-dessous, chacune avec sa raison. Une AIDE exemptée qui retire
sur une ligne reporte l'exigence sur son appelant.
"""

import ast
from pathlib import Path

RACINE = Path(__file__).resolve().parents[1]
FICHIER = RACINE / "src" / "utils" / "track_repository.py"

#: Fonctions qui retirent des observations sans passer par les sœurs, et pourquoi.
EXCEPTIONS = {
    # La ligne disparaît : ses sœurs gardent ce qu'elles ont.
    "delete_track": "ligne supprimée",
    "merge_tracks": "ligne absorbée par une autre",
    # La ligne CHANGE de page Genius, donc de famille : ses anciennes sœurs
    # gardent la page.
    "rattacher_page_genius": "la ligne quitte sa famille",
    # Totaux YTM propres à CHAQUE ligne : `unir_observations` ne les unit pas.
    "record_ytm_compteurs": "ytm_compteurs, propre à la ligne",
    "_recalculer_vues_ytm": "ytm_streams, propre à la ligne",
    # Parcourt elle-même toute la page Genius (`WHERE genius_id = :g`).
    "clear_track_apple_music_id": "boucle sur la famille",
}

#: Aides qui retirent sur UNE ligne, dans la transaction de l'appelant : c'est
#: leur APPELANT qui doit passer chez les sœurs (`chez_la_soeur`). Le crible les
#: suit jusqu'à lui — `clear_orphan_reccobeats_measures` retirait sur une seule
#: ligne par `_retirer_mesures_par_isrc` sans que rien ne le voie (2026-10-29).
AIDES = {
    "_retirer_mesures_par_isrc",
    "_retirer_id_deezer",
    "_retirer_isrc",
    "_retirer_id_spotify",
    "_retirer_disque_discogs",
}


#: ÉDITIONS (`track_editions`) : unies entre sœurs en fin de transaction depuis
#: le 2026-10-29 (`unir_editions`) — même revers, même exigence. Un DÉPLACEMENT
#: (`UPDATE … SET track_id`) est un retrait pour la fiche quittée.
MOTIFS_EDITIONS = ("DELETE FROM track_editions", "UPDATE track_editions SET track_id")
EXCEPTIONS_EDITIONS = {
    "delete_track": "ligne supprimée",
    "merge_tracks": "ligne absorbée par une autre",
}

#: VIDÉOS (`track_videos`) : unies entre sœurs en fin de transaction depuis le
#: 2026-11-06 (`unir_videos`) — même revers, même exigence.
MOTIFS_VIDEOS = ("DELETE FROM track_videos",)
EXCEPTIONS_VIDEOS = {
    "delete_track": "ligne supprimée",
    "merge_tracks": "ligne absorbée par une autre",
}

#: CRÉDITS (`credits`) : unis entre sœurs par `synchroniser_soeurs` — même
#: revers. `forget_credit` ne retirait que d'une ligne (A1, 2026-12-23).
MOTIFS_CREDITS = ("DELETE FROM credits",)
EXCEPTIONS_CREDITS = {
    "delete_track": "ligne supprimée",
    "merge_tracks": "ligne absorbée par une autre",
    "purger_credits_relations_deguisees": "toute la base",
    "reclasser_credits": "par ID de crédit : l'appelant désigne les lignes des sœurs",
    "forget_discogs_credits": "boucle sur la famille",
    "remplacer_credits_youtube": "boucle sur la famille",
    "remplacer_credits": "l'appelant décide pour chaque ligne de la famille",
}


def _fonctions(motifs=("DELETE FROM observations",)):
    """(nom, texte SQL qui retire, appels) de chaque fonction du module."""
    arbre = ast.parse(FICHIER.read_text(encoding="utf-8"))
    for noeud in ast.walk(arbre):
        if not isinstance(noeud, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        # Une fonction IMBRIQUÉE est jugée avec celle qui la contient
        # (`ast.walk` la parcourt) ; seules celles de premier niveau comptent.
        textes = [
            n.value
            for n in ast.walk(noeud)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)
        ]
        appels = {
            n.func.id if isinstance(n.func, ast.Name) else n.func.attr
            for n in ast.walk(noeud)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name | ast.Attribute)
        }
        yield noeud.name, any(m in t for t in textes for m in motifs), appels


def _fonctions_qui_retirent(motifs=("DELETE FROM observations",), aides=AIDES):
    """Celles qui retirent elles-mêmes ou par une aide, et si elles passent
    chez les sœurs. Une aide qui en appelle une autre est suivie elle aussi."""
    fonctions = list(_fonctions(motifs))
    retirent = {nom for nom, supprime, _ in fonctions if supprime}
    while True:
        par_aide = {
            nom
            for nom, _, appels in fonctions
            if nom not in retirent and appels & (aides & retirent)
        }
        if not par_aide:
            break
        retirent |= par_aide
    for nom, _, appels in fonctions:
        if nom in retirent:
            yield nom, "effacer_chez_les_soeurs" in appels


def _de_premier_niveau():
    """Noms des méthodes de classe et fonctions du module (pas les imbriquées)."""
    arbre = ast.parse(FICHIER.read_text(encoding="utf-8"))
    noms = set()
    for noeud in arbre.body:
        corps = noeud.body if isinstance(noeud, ast.ClassDef) else [noeud]
        noms.update(n.name for n in corps if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef))
    return noms


def test_un_retrait_d_observation_passe_par_les_soeurs():
    premier_niveau = _de_premier_niveau()
    fautives = sorted(
        nom
        for nom, propage in _fonctions_qui_retirent()
        if nom in premier_niveau and not propage and nom not in EXCEPTIONS.keys() | AIDES
    )
    assert not fautives, (
        "retrait d'observation sur UNE ligne : l'union de fin de transaction le "
        f"rendrait — passer par `effacer_chez_les_soeurs` : {fautives}"
    )


def test_les_exceptions_servent_encore():
    sans_soeurs = {nom for nom, propage in _fonctions_qui_retirent() if not propage}
    perimees = sorted((set(EXCEPTIONS) | AIDES) - sans_soeurs)
    assert not perimees, f"exceptions sans objet, à retirer de la liste : {perimees}"


def test_un_retrait_d_edition_passe_par_les_soeurs():
    premier_niveau = _de_premier_niveau()
    retraits = dict(_fonctions_qui_retirent(MOTIFS_EDITIONS, frozenset()))
    fautives = sorted(
        nom
        for nom, propage in retraits.items()
        if nom in premier_niveau and not propage and nom not in EXCEPTIONS_EDITIONS
    )
    assert not fautives, (
        "retrait d'édition sur UNE ligne : l'union de fin de transaction le "
        f"rendrait — passer par `effacer_chez_les_soeurs` : {fautives}"
    )
    # Le crible voit bien les écrivains de retrait (sinon il passerait en silence).
    assert {"retirer_edition", "deplacer_edition"} <= set(retraits)
    perimees = sorted(set(EXCEPTIONS_EDITIONS) - {n for n, p in retraits.items() if not p})
    assert not perimees, f"exceptions sans objet, à retirer de la liste : {perimees}"


def test_un_retrait_de_video_passe_par_les_soeurs():
    premier_niveau = _de_premier_niveau()
    retraits = dict(_fonctions_qui_retirent(MOTIFS_VIDEOS, frozenset()))
    fautives = sorted(
        nom
        for nom, propage in retraits.items()
        if nom in premier_niveau and not propage and nom not in EXCEPTIONS_VIDEOS
    )
    assert not fautives, (
        "retrait de vidéo sur UNE ligne : l'union de fin de transaction le "
        f"rendrait — passer par `effacer_chez_les_soeurs` : {fautives}"
    )
    assert "forget_track_video" in retraits
    perimees = sorted(set(EXCEPTIONS_VIDEOS) - {n for n, p in retraits.items() if not p})
    assert not perimees, f"exceptions sans objet, à retirer de la liste : {perimees}"


def test_un_retrait_de_credit_passe_par_les_soeurs():
    premier_niveau = _de_premier_niveau()
    sans_soeurs = {
        nom
        for nom, propage in _fonctions_qui_retirent(MOTIFS_CREDITS, aides=set())
        if nom in premier_niveau and not propage
    }
    assert sorted(sans_soeurs - EXCEPTIONS_CREDITS.keys()) == []
    assert sorted(EXCEPTIONS_CREDITS.keys() - sans_soeurs) == [], "exceptions périmées"
