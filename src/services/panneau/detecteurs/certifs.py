"""Certifications datées d'avant la sortie, ou d'un autre titre."""

from __future__ import annotations

from datetime import date

from src.services.panneau.detecteurs.doublons import _PARENTHESE, cle_doublon


def _jour(valeur) -> date | None:
    try:
        return date.fromisoformat(str(valeur)[:10])
    except ValueError:
        return None


def _certifs_avant_sortie(track):
    sortie = _jour(track.release_date) if track.release_date else None
    if sortie is None:
        return
    for e in track.certs.reelles:
        certif = _jour(e.get("certification_date") or "")
        if certif and certif < sortie:
            yield e, certif, sortie


def _socle_et_parentheses(titre: str | None) -> tuple[str, frozenset]:
    """« Pursuit Of Happiness (Nightmare) (Prime Day Show) » → (« pursuitofhappiness »,
    {« nightmare », « primedayshow »})."""
    titre = titre or ""
    entre = frozenset(cle_doublon(m) for m in _PARENTHESE.findall(titre) if cle_doublon(m))
    return cle_doublon(_PARENTHESE.sub(" ", titre)), entre


def certif_d_une_autre_oeuvre(track, entree) -> bool:
    """PUR. La certification désigne-t-elle PREUVE À L'APPUI une autre œuvre ?

    - titres différents hors parenthèses : oui (« FATHER » ← « FATHER STRETCH MY
      HANDS PT. 1 », « Nemesis » ← « NERO NEMESIS ») ;
    - même titre, et la FICHE porte une parenthèse que la certif n'a pas : oui,
      c'est la certif de l'original sur une version (« Jesus Walks (Orchestral) »
      ← « JESUS WALKS ») ;
    - même titre, et la CERTIF porte une parenthèse de plus : NON — un sous-titre
      (Kid Cudi « Day 'N' Nite » ← « DAY 'N' NITE (NIGHTMARE) », le bon morceau :
      c'est sa date de sortie qui est fausse). Mesuré 2026-09-27, 4 certifs
      retirées à tort avant cette règle."""
    socle_f, entre_f = _socle_et_parentheses(track.title)
    socle_c, entre_c = _socle_et_parentheses(entree.get("title"))
    if socle_f != socle_c:
        return True
    return entre_c < entre_f


def certif_avant_sortie(track, _ctx=None):
    """Une certification datée AVANT la sortie du morceau, au MÊME titre : la
    date de sortie est peut-être fausse (Kid Cudi « Day 'N' Nite », sortie
    lue en 2020 pour un Or de 2009). À trancher. Un AUTRE titre relève de
    `certif_d_un_autre_titre`, formel."""
    for e, certif, sortie in _certifs_avant_sortie(track):
        if not certif_d_une_autre_oeuvre(track, e):
            return (
                f"{e.get('body', '?')} {e.get('certification', '?')} du {certif:%d/%m/%Y} "
                f"avant la sortie ({sortie:%d/%m/%Y}) — « {e.get('title', '?')} »",
                {"certification": e, "sortie": str(sortie)},
            )
    return None


def certif_d_un_autre_titre(track, _ctx=None):
    """FORMEL. Une certification datée AVANT la sortie, et d'un AUTRE titre :
    le rattachement par mots l'a prise pour ce morceau (« FATHER » ← « FATHER
    STRETCH MY HANDS PT. 1 », « KING » ← l'album « JESUS IS KING », une version
    ← son original). Mesuré 2026-09-27 : 18 cas sur 21, tous faux."""
    for e, certif, sortie in _certifs_avant_sortie(track):
        if certif_d_une_autre_oeuvre(track, e):
            return (
                f"{e.get('body', '?')} {e.get('certification', '?')} de « {e.get('title', '?')} » "
                f"du {certif:%d/%m/%Y}, avant la sortie ({sortie:%d/%m/%Y}) — un autre titre",
                {"certification": e, "sortie": str(sortie)},
            )
    return None
