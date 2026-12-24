"""Ce qu'une commande `src.cli` TIENT pendant qu'elle tourne (PUR).

L'ordonnanceur ne lance deux tâches ensemble que si leurs ressources sont
disjointes. Toute ressource est EXCLUSIVE : une à la fois la tient.

- `ECRITURE` : la base `music_credits.db` n'a qu'UN écrivain à la fois (règle des
  lots). Un passage À BLANC qui écrit puis annule en est un (`rematerialiser`,
  donc l'invariant `colonne_verdict` de l'audit) : toute étape sur un artiste se
  termine par son audit, elle écrit.
- `FIN_DE_RUN` : l'export des décisions, la sauvegarde du brut et la copie des
  sauvegardes hors disque. Sous le superviseur, chaque run les DIFFÈRE
  (`TACHES_FIN_DE_RUN=differee`, `lien_run`) et la commande `fin-de-run` les
  fait une fois par lot : elle seule tient cette ressource (lecture de la base
  seulement, elle peut tourner pendant le run suivant).
- Les sources réseau partagées (quota Genius de 24 h, le Chrome de debug que
  Genius ET la BRMA empruntent, plafonds Spotify…) : déclarées dès maintenant,
  PAR ÉTAPE, pour qu'un jour une étape réseau d'un run puisse chevaucher une
  autre étape du run suivant (troisième idée du plan).

Une commande inconnue tient l'écriture (prudence : la file reste en série).
"""

from __future__ import annotations

from collections.abc import Sequence

ECRITURE = "base:ecriture"
FIN_DE_RUN = "fin_de_run"
GENIUS = "genius"
CHROME_CDP = "chrome_cdp"
DEEZER = "deezer"
SPOTIFY = "spotify"
APPLE = "apple"
MUSICBRAINZ = "musicbrainz"
DISCOGS = "discogs"
YOUTUBE = "youtube"
KWORB = "kworb"
LRC = "lrc"
MESURES = "mesures"  # SongBPM, ReccoBeats, GetSongBPM

SOURCES_CERTIFS = ("SNEP", "BRMA", "RIAA", "BPI")
#: BRMA : route CDP obligatoire. RIAA : en repli d'un échec sans fenêtre.
CERTIFS_PAR_CHROME = frozenset({"BRMA", "RIAA"})


def certifs(source: str) -> str:
    return f"certifs:{source.upper()}"


#: Ressources réseau de chaque étape du cycle (`cycle.ETAPES`).
RESEAU_DES_ETAPES: dict[str, frozenset[str]] = {
    "disco": frozenset({GENIUS, DEEZER}),
    "identite": frozenset({DEEZER, SPOTIFY, APPLE, MUSICBRAINZ}),
    "credits": frozenset({GENIUS, CHROME_CDP, DISCOGS, LRC, YOUTUBE}),
    "enrich": frozenset({MESURES, DISCOGS, SPOTIFY}),
    "streams": frozenset({SPOTIFY, KWORB, YOUTUBE}),
    "certifs": frozenset({CHROME_CDP, *(certifs(s) for s in SOURCES_CERTIFS)}),
}

ETAPES = tuple(RESEAU_DES_ETAPES)


def _valeurs_apres(args: Sequence[str], option: str) -> list[str]:
    """Les valeurs données après `option` (`--only disco identite` ou
    `--only disco,identite`), jusqu'à l'option suivante."""
    valeurs: list[str] = []
    for i, mot in enumerate(args):
        if mot != option:
            continue
        for suivant in args[i + 1 :]:
            if suivant.startswith("--"):
                break
            valeurs.extend(v for v in suivant.split(",") if v)
    return valeurs


def etapes_du_cycle(args: Sequence[str]) -> tuple[str, ...]:
    """Les étapes qu'un `cycle` lancera, `--only` et `--skip` compris."""
    seules = _valeurs_apres(args, "--only")
    sautees = set(_valeurs_apres(args, "--skip"))
    retenues = [e for e in ETAPES if (not seules or e in seules) and e not in sautees]
    return tuple(retenues)


def _certifs(args: Sequence[str]) -> frozenset[str]:
    action = args[1] if len(args) > 1 else ""
    if action == "apply":
        return frozenset({ECRITURE})
    if action in ("update", "nettoyer", "combler"):
        sources = [a.upper() for a in args[2:] if not a.startswith("--")] or list(SOURCES_CERTIFS)
        tenues = {certifs(s) for s in sources}
        if CERTIFS_PAR_CHROME & set(sources) and action != "nettoyer":
            tenues.add(CHROME_CDP)
        # Elle ne fait que TÉLÉCHARGER (corpus CSV) : la pose part en tâches
        # `certifs apply`. Elle tourne donc pendant un run qui n'emprunte pas le
        # Chrome de debug.
        return frozenset(tenues)
    if action == "noms":  # noms libres : le corpus seulement
        return RESEAU_DES_ETAPES["certifs"]
    # search (et toute autre action) : par artiste, sur les quatre sources.
    return frozenset({ECRITURE}) | RESEAU_DES_ETAPES["certifs"]


def ressources_de(args: Sequence[str]) -> frozenset[str]:
    """Les ressources que tient `python -m src.cli <args>`."""
    if not args:
        return frozenset({ECRITURE})
    commande = args[0]
    if commande == "fin-de-run":
        return frozenset({FIN_DE_RUN})
    tenues: frozenset[str]
    if commande in RESEAU_DES_ETAPES and commande != "certifs":
        tenues = frozenset({ECRITURE}) | RESEAU_DES_ETAPES[commande]
    elif commande == "cycle":
        reseau = frozenset().union(*(RESEAU_DES_ETAPES[e] for e in etapes_du_cycle(args)))
        tenues = frozenset({ECRITURE}) | reseau
    elif commande == "certifs":
        tenues = _certifs(args)
    elif commande == "artiste":
        tenues = frozenset({ECRITURE, GENIUS})
    elif commande == "deezer":
        tenues = frozenset({DEEZER} | ({ECRITURE} if "--creer" in args else set()))
    elif commande == "revue":
        tenues = frozenset({ECRITURE}) if "--corriger" in args else frozenset()
    elif commande == "veille":  # regarde, met en file ; n'écrit pas la base
        tenues = frozenset({GENIUS}) if "nouveautes" in args[1:2] else frozenset()
    elif commande == "sorties":
        tenues = frozenset({GENIUS})  # relit les dates, met en file ; n'écrit pas la base
    elif commande in ("kworb", "echecs"):
        tenues = frozenset()  # rejeu hors ligne, rapport : lecture seule
    elif commande == "audit":
        tenues = frozenset({ECRITURE})  # `colonne_verdict` écrit puis annule
    else:
        tenues = frozenset({ECRITURE})
    return tenues
