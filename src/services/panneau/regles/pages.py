"""Pages Genius : doublons, jumelle « titre + année », traduction, « Non-Music »."""

from __future__ import annotations

import re

from src.services.panneau.detecteurs.jumelles import ACTIONS_JUMELLE
from src.services.panneau.modele import Arbitrage


def politique_jumelle_annee(cas, track, _ctx):
    """La donnée qu'une fiche partage avec sa JUMELLE « titre + année nue »
    revient à la jumelle quand la source le dit (`revue.donnee_de_la_jumelle`
    a posé `retirer`) : la fiche la perd, par un refus de règle. Les
    identifiants (ID Spotify, Deezer, ISRC) restent à l'humain."""
    preuves = cas.preuves or {}
    if cas.detecteur != "jumelle_annee" or track is None or not preuves.get("retirer"):
        return None
    action = ACTIONS_JUMELLE.get(preuves.get("donnee"))
    if action is None:
        return None
    return Arbitrage(
        "donnée de la jumelle : la retirer de la fiche",
        action,
        cas.motif,
        regle="page.donnee_de_la_jumelle",
    )


#: Au-delà de cette part de paires de mots communes, deux pages au même titre
#: peuvent être la même transcription : la fusion se décide à la main (D1).
PAROLES_DEUX_ENREGISTREMENTS_MAX = 0.9


def artistes_de_la_page(track) -> str | None:
    """Les artistes que la page Genius crédite, tels que son ADRESSE les écrit
    (« kanye-west-and-lauryn-hill » dans `…/Kanye-west-and-lauryn-hill-i-
    cant-wait-lyrics`) : Genius compose l'adresse des interprètes, puis du
    titre. None quand l'adresse ne finit pas par le titre de la fiche."""
    import unicodedata

    m = re.search(r"genius\.com/([^/?#]+)-lyrics", track.genius_url or "", re.I)
    if not m or not track.title:
        return None
    titre = unicodedata.normalize("NFKD", track.title).encode("ascii", "ignore").decode()
    titre = re.sub(r"[^a-z0-9]+", "-", re.sub(r"['’.]", "", titre.lower())).strip("-")
    adresse = m.group(1).lower()
    if not titre or not adresse.endswith("-" + titre):
        return None
    return adresse[: -len(titre) - 1] or None


def politique_doublon(cas, track, ctx):
    """D1 (2026-10-31) : deux pages Genius au même titre sont deux
    ENREGISTREMENTS quand Genius leur crédite des artistes différents (son
    adresse) ET que leurs paroles, présentes des deux côtés, ont moins de
    `PAROLES_DEUX_ENREGISTREMENTS_MAX` de paires de mots communes (« I CAN'T
    WAIT » avec et sans Lauryn Hill, 0,78). ✓ Normal ; des paroles quasi
    identiques ou les mêmes artistes : une fusion possible, l'humain."""
    from src.utils.concordance_paroles import paroles_de_reference, recouvrement_bigrammes

    if cas.detecteur != "doublon" or track is None:
        return None
    ids = set((cas.preuves or {}).get("autres") or ())
    autres = [t for t in ctx.disco if t.id in ids]
    if not autres or len(autres) != len(ids):
        return None
    mes_artistes = artistes_de_la_page(track)
    mes_paroles = paroles_de_reference(track.lyrics.text, track.lyrics.source)
    preuves = []
    for autre in autres:
        siens = artistes_de_la_page(autre)
        if not mes_artistes or not siens or siens == mes_artistes:
            return None
        part = recouvrement_bigrammes(
            mes_paroles, paroles_de_reference(autre.lyrics.text, autre.lyrics.source)
        )
        if part is None or part >= PAROLES_DEUX_ENREGISTREMENTS_MAX:
            return None
        preuves.append(f"« {siens} » contre « {mes_artistes} », paroles communes {part:.2f}")
    return Arbitrage(
        "deux enregistrements : ✓ Normal",
        "normal",
        " ; ".join(preuves),
        regle="page.deux_enregistrements",
    )


def politique_page_traduction(cas, track, _ctx):
    """Supprimée et notée supprimée, comme une page de prose : désactivée, elle
    resterait une ligne qui partage la vidéo de l'original."""
    if cas.detecteur != "page_traduction" or track is None:
        return None
    return Arbitrage(
        "une traduction, pas un morceau : supprimer",
        "supprimer_non_musique",
        "traduction",
        regle="page.traduction",
    )


# ── Pages Genius « Non-Music » sans trace — décision utilisateur 2026-11-01 ──

#: Sections d'une CHANSON (le chant ou le freestyle se garde).
_SECTIONS_CHANT = frozenset(
    {"verse", "couplet", "chorus", "refrain", "hook", "bridge", "pont", "pre-chorus", "post-chorus"}
)


#: Sections et mots de titre d'un SKETCH (désactivé s'il n'est jamais sorti).
_MOTS_SKETCH = ("skit", "interlude", "intro", "outro")


_EN_TETE = re.compile(r"^\s*\[([^\]:]*)")


def nature_non_musique(titre: str | None, paroles: str | None) -> str | None:
    """PUR. Ce qu'est une page Genius « Non-Music » sans trace de plateforme
    (règle décidée par l'utilisateur le 2026-11-01, sur 10 pages tranchées à
    la main) : « chant » (couplets, refrain ; un freestyle) → gardée, même sans sortie
    officielle (mixtape, live filmé, CD bonus ; décision utilisateur 2026-11-10) ;
    « sketch » (skit, interlude, intro, outro, au titre ou en section) et
    « sans_texte » → désactivées ; « texte » (un sample, une prose : entretien,
    article, liste, notes de pochette) → supprimée. Des lignes courtes sans
    section allaient à l'humain jusqu'au 2026-11-10 ; décision utilisateur ce
    jour-là (« à supprimer si bien Non-Music ») : un texte qui n'est ni chant ni
    sketch est un « texte », supprimé (« Bostellan », un poème de Dooz Kawa ;
    « Imitation Kery James », un sketch de Thomas N'Gijol)."""
    from src.utils.paroles_genius import texte_utile
    from src.utils.title_matching import contains_as_words

    sections = {
        m.group(1).strip().lower()
        for ligne in (paroles or "").splitlines()
        if (m := _EN_TETE.match(ligne))
    }
    mots_de_section = {mot for s in sections for mot in re.findall(r"[\w-]+", s)}
    titre_bas = (titre or "").lower()  # `contains_as_words` veut des chaînes normalisées
    if mots_de_section & _SECTIONS_CHANT or contains_as_words("freestyle", titre_bas):
        return "chant"
    if any(contains_as_words(m, titre_bas) for m in _MOTS_SKETCH) or (
        mots_de_section & set(_MOTS_SKETCH)
    ):
        return "sketch"
    texte = texte_utile(paroles)
    lignes = [ligne for ligne in texte.splitlines() if ligne.strip()]
    if not lignes:
        return "sans_texte"
    # Un sample, une prose (entretien, article, notes de pochette), et depuis le
    # 2026-11-10 tout autre texte qui n'est ni chant ni sketch.
    return "texte"


def politique_non_musique(cas, track, _ctx):
    """🏷️ `annotee` : le sens de `nature_non_musique`."""
    if cas.detecteur != "annotee" or track is None:
        return None
    nature = nature_non_musique(track.title, track.lyrics.text)
    if nature == "chant":
        return Arbitrage(
            "chant ou freestyle : garder",
            "normal",
            "sections d'une chanson",
            regle="page.chant_ou_freestyle",
        )
    if nature in ("sketch", "sans_texte"):
        return Arbitrage(
            "jamais sorti : désactiver",
            "desactiver_non_musique",
            "sketch" if nature == "sketch" else "page sans texte",
            regle="page.jamais_sorti",
        )
    if nature == "texte":
        return Arbitrage(
            "un texte, pas un morceau : supprimer",
            "supprimer_non_musique",
            "prose",
            regle="page.texte",
        )
    return None
