"""Un morceau est-il INÉDIT ? — la règle, à UN seul endroit (e34, 2026-09-23).

Genius référence des morceaux pas encore sortis (leaks, snippets, titres
annoncés) et la communauté les marque d'une **astérisque finale** dans le
titre : « Drugs 2* », « Némésis* », « Turn To Gold* ». 168 en base.

Ce qui a été ESSAYÉ ET ÉCARTÉ, avant d'écrire une ligne : le champ
`lyrics_state` de l'API Genius. Mesuré sur les 168 marqués et 168 témoins
(`scripts/mesurer_lyrics_state.py`), **91 % des inédits sont `complete`** et six
témoins sans astérisque sont `unreleased`, dont « Mouvement » d'A2H, qui a
26 312 streams Spotify et une date de sortie. Ce champ décrit l'état des
PAROLES sur Genius, pas celui du morceau.

Le marqueur vaut aussi pour des **titres de DISQUE** (« D9* », « H1* »,
« ESCAPISM* ») et `titre_sans_marqueur` les nettoie au même point d'entrée.
⚠️ **Mais il ne se propage PAS aux morceaux du disque** : ce sont des projets
annoncés sous lesquels Genius range aussi les singles déjà sortis qu'on leur
prête — sur leurs 14 morceaux, **6 ont une trace de plateforme**, dont
« Goosebumps » de Travis Scott rangé sous « H1* ». « Disque inédit ⇒ morceaux
inédits » serait faux pour 43 % d'entre eux. Le constat d'un morceau se prend
sur SON titre et se lève sur SA trace.

Module PUR : ni base, ni réseau, ni `src.models` (canard-typage — `src/utils/
__init__` tire `DataEnricher`).
"""

from __future__ import annotations

import re
from datetime import date

from src.utils.dates import completer

#: L'astérisque d'inédit : une étoile FINALE collée à un caractère.
#:
#: Mesuré sur les 171 titres finissant par « * » : 168 marqueurs et **trois
#: contre-exemples réels** que ce motif écarte — « Jeune N**** » de Josman
#: (étoile sur étoile, censure), « * » et « Interlude * » de PLK (étoile
#: DÉTACHÉE, qui est le titre lui-même). C'est ce trio qui interdit de
#: « simplifier » en `\*$`, et le test le gèle nommément.
MARQUEUR = re.compile(r"[^\s*]\*$")


def porte_le_marqueur(titre: str | None) -> bool:
    """Ce titre porte-t-il l'astérisque d'inédit ?"""
    return bool(titre) and bool(MARQUEUR.search(titre.rstrip()))


def titre_sans_marqueur(titre: str | None) -> str:
    """Le titre débarrassé de son astérisque — inchangé s'il n'en porte pas.

    ⚠️ **Ce retrait n'a PAS sa place dans `clean_stored_title`**, qui est le
    point de passage unique des titres vers la base précisément parce qu'il ne
    retire que ce qui n'a AUCUN sens (caractères sans largeur). L'astérisque,
    elle, porte du sens : son retrait est une DÉCISION, prise une fois, là où
    le constat est posé — sans quoi l'information disparaîtrait sans laisser de
    trace.
    """
    if not titre:
        return titre or ""
    depouille = titre.rstrip()
    if not MARQUEUR.search(depouille):
        return titre
    return depouille[:-1].rstrip()


def trace_de_plateforme(track) -> bool:
    """Une plateforme de streaming connaît-elle ce morceau ? (⇒ il est SORTI)

    C'est ce qui LÈVE le constat : sans quoi un inédit le resterait pour
    toujours, Genius retirant l'astérisque de son côté sans que rien ne nous le
    dise — 7 des 168 sont déjà sortis (B.B. Jacques « Amertume* », 5,5 M de
    streams).

    ⚠️ **YouTube n'est pas une trace** : son catalogue est plus large que celui
    des plateformes de streaming (leaks, extraits, lyrics vidéos de projets
    jamais sortis) et 41 des 168 y ont des vues. Même asymétrie que pour les
    streams dans `track_validation.streams_valides` : l'absence de YouTube ne
    prouve rien, sa présence non plus.
    """
    if getattr(track, "spotify_id", None):
        return True
    streams = getattr(track, "streams", None)
    return bool(getattr(streams, "spotify_streams", None))


def sortie_a_venir(track, aujourd_hui: date | None = None) -> str | None:
    """La date (`AAAA-MM-JJ`) d'une sortie POSTÉRIEURE à aujourd'hui, sinon None.

    Même idée que l'inédit 🔒, mais on SAIT quand ça sort (décision utilisateur
    2026-09-30 : l'album à paraître de Django, celui de BEN plg). La colonne
    est une date complète dont une précision moindre donne la BORNE BASSE
    (« 2026 » → 2026-01-01) : un doute ne met donc jamais un morceau sorti « à
    venir ». Le jour venu, le verdict tombe de lui-même — rien n'est stocké.
    """
    jour = completer(track.release_date) if track.release_date else None
    if not jour:
        return None
    return jour if jour > (aujourd_hui or date.today()).isoformat() else None


def est_inedit(track) -> bool:
    """Le morceau n'est pas sorti : le constat de Genius (tri-état, seul `True`
    compte), ou une sortie À VENIR qu'aucune plateforme ne dément (décision
    utilisateur 2026-12-25 : 63 fiches datées par Genius seul, dont une vingtaine
    de fuites à la date de fantaisie). La date reste ; rien n'est écrit, le verdict
    tombe de lui-même le jour venu, ou dès qu'un ID Spotify apparaît."""
    if getattr(track, "unreleased", None) is True:
        return True
    return sortie_a_venir(track) is not None and not trace_de_plateforme(track)


def constat_a_ecrire(track) -> bool | None:
    """Le constat à poser au moment d'une sauvegarde — tri-état préservé.

    **Ne dit « sorti » que pour LEVER un constat d'inédit.** L'absence de
    marqueur ne prouve rien (Genius ne marque pas tout), et une trace de
    plateforme sur un morceau dont on n'a jamais rien constaté n'apprend rien
    non plus : écrire `0` partout remplacerait « jamais regardé » par une
    affirmation, ce qui est exactement le défaut que le tri-état évite.

    Ce qu'elle fait, en revanche, c'est rendre le constat AUTO-RÉPARATEUR :
    Genius retire l'astérisque de son côté sans nous le dire, mais un
    identifiant Spotify apparaît — 7 des 168 inédits sont déjà sortis
    (B.B. Jacques « Amertume* », 5,5 M de streams).
    """
    connu = getattr(track, "unreleased", None)
    if connu and trace_de_plateforme(track):
        return False
    return connu


#: Mention d'inédit ÉCRITE dans le titre (« Gagarine (Unreleased) », « Joe Le
#: Taxi (Inedit) »), à ne pas confondre avec « [Snippet] » ou « (Leak) » : un
#: extrait ou une fuite est une VERSION (fiche propre, décision utilisateur).
MENTION_INEDIT = re.compile(r"\s*[\(\[](?:unreleased|inédit|inedit)[\)\]]\s*$", re.IGNORECASE)


def doublons_inedits(tracks) -> list[tuple]:
    """PUR (2026-09-24). `[(absorbée, gardée)]` : une fiche dont le titre est celui
    d'une autre fiche de l'artiste + « (Unreleased) » / « (Inédit) » est le MÊME
    morceau, décrit par deux pages Genius (SCH « Gagarine (Unreleased) » et
    « Gagarine* », toutes deux sans date) ou par Deezer (Médine « Joe Le Taxi
    (Inedit) » sur le même disque).

    Il faut une preuve de plus que le titre : l'autre fiche est CONSTATÉE inédite,
    ou les deux sont rangées sur le même disque ; et leurs années ne se
    contredisent pas (BEN plg « Les deux pieds dans la ville (unreleased) » 2024
    face à la version sortie en 2022 : écarté). Une seule candidate, jamais deux.
    """
    from src.utils.title_matching import cle_album, normalize_title

    par_titre: dict[str, list] = {}
    for t in tracks:
        if not MENTION_INEDIT.search(t.title or ""):
            par_titre.setdefault(normalize_title(t.title or ""), []).append(t)
    paires = []
    for t in tracks:
        titre = t.title or ""
        if not MENTION_INEDIT.search(titre):
            continue
        autres = par_titre.get(normalize_title(MENTION_INEDIT.sub("", titre)), [])
        if len(autres) != 1:
            continue
        autre = autres[0]
        meme_disque = bool(t.album and autre.album) and cle_album(t.album) == cle_album(autre.album)
        if not (autre.unreleased or meme_disque):
            continue
        annees = {str(d)[:4] for d in (t.release_date, autre.release_date) if d}
        if len(annees) > 1:
            continue
        paires.append((t, autre))
    return paires
