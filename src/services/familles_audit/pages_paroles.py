"""Les paroles et les LRC contre la page GARDÉE dont ils viennent."""

from __future__ import annotations

import json
from contextlib import closing

from src.persistence.brut import DonneesAbsentes
from src.services.familles_audit.modele import Cas, _lib
from src.services.panneau.modele import DECISION, RUN
from src.utils.concordance_paroles import lrc_dementi, paroles_de_reference, recouvrement
from src.utils.morceaux_caches import coupures
from src.utils.pages_gardees import PagesGardees
from src.utils.paroles_de_la_page import ecart_de_paroles
from src.utils.seuils_durees import MEME_FICHIER_S
from src.utils.version_descriptors import meme_socle, meme_titre_normalise, titres_equivalents
from src.utils.version_heritage import est_instrumental


def paroles_de_leur_page(pistes) -> list[Cas]:
    """Les paroles Genius de la fiche sont celles de sa page. ~2 min 20 sur la base entière
    (50 000 pages web), une seconde par artiste."""
    try:
        pages = PagesGardees()
    except DonneesAbsentes:
        return []
    cas = []
    with closing(pages):
        for t in pistes:
            source = str(t["lyrics_source"] or "genius")
            if not t["genius_url"] or source != "genius" or est_instrumental(t["title"]):
                continue
            page = pages.page_web(t["genius_url"])
            ecart = page and ecart_de_paroles(t["lyrics"], page[0])
            if ecart == "autre":
                texte = f"{_lib(t)} : ses paroles ne sont pas celles de sa page Genius"
                cas.append(Cas("paroles_de_la_page", t["artiste"], [t["id"]], texte))
            elif ecart == "tronquées" and coupures(json.loads(t["relationships"] or "[]")):
                # Le texte de son morceau caché, ôté exprès : le relire ne le rendrait pas.
                continue
            elif ecart:
                texte = f"{_lib(t)} : paroles {ecart} en base, présentes sur sa page Genius"
                cas.append(Cas("paroles_de_la_page", t["artiste"], [t["id"]], texte, RUN))
    return cas


def lrc_d_un_autre(pistes) -> list[Cas]:
    """Le LRC affiché que les paroles Genius démentent. Faute de paroles pour juger, celui que
    LRCLIB range sous un autre titre sans que la durée l'en rapproche : à écouter (Kid Cudi
    « Why », au LRC de « Know Why », peut-être le même morceau avant sa sortie)."""
    cas, sans_juge = [], []
    for t in pistes:
        if not t["lyrics_synced"]:
            continue
        paroles = paroles_de_reference(t["lyrics"], t["lyrics_source"])
        if lrc_dementi(paroles, t["lyrics_synced"], t["duration"]):
            texte = f"{_lib(t)} : LRC démenti par les paroles Genius"
            cas.append(Cas("lrc_d_un_autre", t["artiste"], [t["id"]], texte))
        elif t["lyrics_synced_source"] == "LRCLIB":
            if recouvrement(paroles, t["lyrics_synced"]) is None:
                sans_juge.append(t)
    try:
        pages = PagesGardees()
    except DonneesAbsentes:
        return cas
    with closing(pages):
        for t in sans_juge:
            titre = _titre_chez_lrclib(t, pages)
            if titre:
                texte = f"{_lib(t)} : LRC de « {titre} » selon LRCLIB"
                cas.append(Cas("lrc_au_titre_autre", t["artiste"], [t["id"]], texte, DECISION))
    return cas


def _titre_chez_lrclib(t, pages: PagesGardees) -> str | None:
    """Le titre sous lequel LRCLIB range ce texte, si AUCUN n'est celui de la fiche."""
    texte, autre = t["lyrics_synced"].strip(), None
    for nom in dict.fromkeys(filter(None, (t["artiste"], t["primary_artist_name"]))):
        for x in pages.lrclib(nom, t["album"] or ""):
            if x["syncedLyrics"].strip() != texte:
                continue
            titre = x.get("trackName") or ""
            proche = (
                t["duration"]
                and x.get("duration")
                and abs(x["duration"] - t["duration"]) <= MEME_FICHIER_S
            )
            if proche or any(
                juge(t["title"], titre)
                for juge in (meme_socle, titres_equivalents, meme_titre_normalise)
            ):
                return None
            autre = titre
    return autre
