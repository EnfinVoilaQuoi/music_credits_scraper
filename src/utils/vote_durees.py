"""Vote des catalogues sur une durée (2026-10-13). Module PUR.

Deux durées en désaccord ne disent pas laquelle est fausse. Les sources, si :
on compte les CATALOGUES indépendants qui donnent chaque valeur. Mesuré sur
les 238 litiges de durée du panneau « À trancher » : dans 179 cas, la majorité
désigne la valeur fausse — souvent pas celle que le détecteur accusait (Diam's
« Vice Versa » : Spotify, Deezer et Apple à 240 s, seul l'audio YouTube à
277 s ; c'est la vidéo, pas l'ID Spotify, qui est d'une autre version).

- Un catalogue ne compte qu'UNE fois : ReccoBeats rend la durée Spotify,
  YTM celle de la vidéo YouTube.
- Les sources FRAGILES ne prouvent rien : `legacy` (sans provenance),
  `songbpm` (page trouvée par une recherche de titre), `discogs` (saisie de
  contributeurs : « 100-8 Zoo » 402 s pour 274 s partout ailleurs). Elles
  peuvent contredire, jamais soutenir.
- Une saisie MANUELLE tranche seule.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from src.utils.seuils_durees import MEME_ENREGISTREMENT_S

#: Sources qui lisent le même catalogue : une seule voix.
FAMILLE_DE_DUREE = {
    "spotify_web": "spotify",
    "reccobeats": "spotify",
    "youtube_video": "youtube",
    "youtube_officiel": "youtube",
    "ytmusic": "youtube",
}

#: Sources qui ne prouvent rien (elles peuvent contredire, jamais soutenir).
FRAGILES = frozenset({"legacy", "songbpm", "discogs"})

#: Hors de tout vote : l'héritage recopie une autre fiche.
HORS_VOTE = frozenset({"heritage"})

#: Une durée à la tolérance du vote d'une ÉDITION connue de la fiche (autre page
#: Deezer du même enregistrement, radio edit noté) est expliquée : ni accusée,
#: ni accusatrice. Même tolérance que l'accord de deux catalogues — 2, 3 ou 5 s
#: donnaient exactement le même panneau (mesuré le 2026-10-14).
TOLERANCE_EDITION_S = MEME_ENREGISTREMENT_S

#: Une édition à la durée de la page Deezer PRINCIPALE n'explique rien : c'est
#: la durée de la fiche elle-même (single et album au même fichier). Gardée,
#: elle rendait Deezer muet dans tous les votes de la fiche — 1 067 des 1 104
#: éditions sont dans ce cas (mesuré le 2026-10-27 ; Médine « Rappeur 2 Force » :
#: Deezer 282 s, édition 282 s, la page Spotify 292 s n'était plus démentie par
#: personne). Appliqué là où les durées d'éditions sont LUES pour un vote
#: (`editions_distinctes`) — pas dans `voter`, dont certains appelants posent
#: sous « deezer » une page CANDIDATE. Interrupteur simulé par
#: `scripts/simuler_durees_panneau.py`.
EDITIONS_HORS_DUREE_PRINCIPALE = True

SOUTENUE = "soutenue"  # ≥ 2 catalogues pour, aucun catalogue solide contre
MAJORITAIRE = "majoritaire"  # ≥ 2 pour, UN seul catalogue solide contre
ISOLEE = "isolee"  # ≥ 2 catalogues solides contre, au plus un pour (elle-même)
INDECISE = "indecise"


def editions_distinctes(editions, principale) -> tuple[int, ...]:
    """PUR. Les durées d'éditions qui DIFFÈRENT de la page Deezer principale de
    la fiche (`principale`, secondes) : les seules qui expliquent un témoin
    (`EDITIONS_HORS_DUREE_PRINCIPALE`)."""
    connues = tuple(int(e) for e in editions or () if e)
    if not EDITIONS_HORS_DUREE_PRINCIPALE or not principale:
        return connues
    return tuple(e for e in connues if abs(e - int(principale)) > TOLERANCE_EDITION_S)


def famille(source: str) -> str:
    return FAMILLE_DE_DUREE.get(source, source)


@dataclass
class Vote:
    nature: str
    pour: set = field(default_factory=set)
    contre: dict = field(default_factory=dict)  # catalogue solide → durée
    fragiles_contre: dict = field(default_factory=dict)  # source fragile → durée

    def dementie_par(self) -> str:
        """« youtube 277 s, apple_music 238 s » — pour un motif."""
        return ", ".join(f"{f} {d} s" for f, d in sorted(self.contre.items()))


def voter(
    durees: dict, valeur: int | None, tolerance: int = MEME_ENREGISTREMENT_S, editions=()
) -> Vote | None:
    """PUR. Le vote des catalogues de `durees` ({source: secondes}) sur `valeur`.
    None si `valeur` est absente.

    `editions` : durées des AUTRES éditions connues de la fiche (2026-10-14,
    A2H « Pourquoi » : album 226 s, single 232 s, même ISRC). Une valeur qui
    en est une est soutenue ; un témoin qui en porte une ne contredit rien."""
    if not valeur:
        return None
    valeur = int(valeur)
    connues = [int(e) for e in editions or () if e]

    def edition(d: int) -> bool:
        return any(abs(int(d) - e) <= TOLERANCE_EDITION_S for e in connues)

    if edition(valeur):
        return Vote(SOUTENUE)
    pour, contre, fragiles = set(), {}, {}
    manuelle = durees.get("manual")
    for source, d in durees.items():
        if not d or source in HORS_VOTE or source == "manual":
            continue
        accord = abs(int(d) - valeur) <= tolerance
        if not accord and edition(d):
            continue  # le témoin porte une autre édition connue : il ne dément rien
        if source in FRAGILES:
            if not accord:
                fragiles[source] = int(d)
        elif accord:
            pour.add(famille(source))
        else:
            contre.setdefault(famille(source), int(d))
    # Un catalogue en désaccord avec LUI-MÊME (ReccoBeats 181 s, page Spotify
    # 210 s pour « Garcimore ») ne soutient rien : il reste du côté du doute.
    pour -= set(contre)
    if manuelle:
        nature = SOUTENUE if abs(int(manuelle) - valeur) <= tolerance else ISOLEE
    elif len(pour) >= 2 and not contre:
        nature = SOUTENUE
    elif len(pour) >= 2 and len(contre) == 1:
        nature = MAJORITAIRE
    elif len(contre) >= 2 and len(pour) <= 1:
        nature = ISOLEE
    else:
        nature = INDECISE
    return Vote(nature, pour, contre, fragiles)


def deezer_seul_contre_tous(durees: dict, editions=()) -> bool:
    """PUR. La durée que Deezer annonce est démentie par au moins deux catalogues
    solides d'accord ENTRE EUX, et aucune source ne la soutient, même fragile.

    Deezer annonce parfois une durée que son propre lecteur ne joue pas : « In
    Retrospect » 301 s, « Numb Numb Juice » 116 s deviennent 288 s et 107 s à la
    lecture, comme partout ailleurs (utilisateur, 2026-12-29). La page est la bonne,
    seule sa durée est fausse. La durée d'un LRC de LRCLIB ne la soutient pas : elle
    recopie souvent celle de Deezer (« Numb Numb Juice » : 116 s aussi). Une durée
    saisie à la main tranche seule : rien à juger."""
    if durees.get("manual"):
        return False
    valeur = durees.get("deezer")
    vote = voter(durees, valeur, editions=editions)
    if vote is None or vote.nature != ISOLEE or vote.pour != {"deezer"}:
        return False
    if any(
        durees.get(s) and abs(int(durees[s]) - int(valeur)) <= MEME_ENREGISTREMENT_S
        for s in FRAGILES
    ):
        return False
    contre = [int(d) for s, d in durees.items() if d and famille(s) in vote.contre]
    return max(contre) - min(contre) <= MEME_ENREGISTREMENT_S
