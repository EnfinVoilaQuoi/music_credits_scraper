"""Écriture ATOMIQUE et relecture prudente des fichiers JSON du projet (2026-10-11).

Deux défauts partagés par une dizaine de modules :

· l'écriture se faisait EN PLACE (`open(path, "w")` puis `json.dump`) : un arrêt
  au milieu — Ctrl-C, fermeture de l'app, disque plein — laissait un fichier
  tronqué, donc illisible ;
· la relecture rendait `{}` sur un fichier illisible, et l'écrivain qui
  relit-modifie-réécrit écrasait alors TOUT le fichier avec sa seule entrée.
  Pour un cache, c'est une perte de temps ; pour une MÉMOIRE (refus décidés à
  la main dans `fiches.json`, morceaux supprimés, décisions Kworb), c'est la
  perte silencieuse de décisions humaines — et le run suivant réécrit les
  données qu'elles écartaient.

`ecrire_atomique` écrit à côté puis remplace (`os.replace`, atomique sur un même
volume). `lire_memoire` distingue « absent » (`{}`) de « illisible » (lève
`MemoireIllisible`, après avoir mis le fichier de côté) : un écrivain de
mémoire refuse alors d'écrire plutôt que d'effacer.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import time
from datetime import datetime
from pathlib import Path


class MemoireIllisible(Exception):
    """Le fichier existe mais ne se relit pas : ne PAS le réécrire par-dessus."""


def remplacer(temporaire, chemin, *, attente_s: float = 10.0) -> None:
    """`os.replace` qui attend un lecteur : sous Windows, un fichier qu'un AUTRE
    processus lit ne se remplace pas (`PermissionError`). Les MàJ de certifs
    tournent pendant un run qui lit leur corpus (2026-12-22)."""
    limite = time.monotonic() + attente_s
    while True:
        try:
            os.replace(temporaire, chemin)
            return
        except PermissionError:
            if time.monotonic() >= limite:
                raise
            time.sleep(0.1)


def ecrire_atomique(path, donnees, *, indent: int | None = 2, fin: str = "") -> None:
    """Sérialise `donnees` dans `path` sans jamais laisser un fichier à moitié écrit."""
    ecrire_texte_atomique(path, json.dumps(donnees, ensure_ascii=False, indent=indent) + fin)


def ecrire_texte_atomique(path, texte: str) -> None:
    """Écrit `texte` dans `path` sans jamais laisser un fichier à moitié écrit
    (un JSON déjà mis en forme : la sauvegarde des décisions, une entrée par ligne)."""
    chemin = Path(path)
    chemin.parent.mkdir(parents=True, exist_ok=True)
    temporaire = chemin.with_name(f"{chemin.name}.{os.getpid()}.tmp")
    try:
        temporaire.write_text(texte, encoding="utf-8")
        remplacer(temporaire, chemin)
    finally:
        if temporaire.exists():
            temporaire.unlink()


#: Délai minimal entre deux écritures d'un même cache pendant un run.
DELAI_ECRITURE_CACHE_S = 30


class CacheEspace:
    """L'écriture d'un gros CACHE, au plus toutes les `DELAI_ECRITURE_CACHE_S`.

    Le fichier entier se réécrit à chaque fois : 0,26 s pour ReccoBeats (10,5 Mo),
    à chaque morceau et sur la boucle asyncio (E11, revue du 2026-12-22). Entre
    deux écritures, les réponses restent en mémoire ; `terminer` (fermeture du
    client, en fin de run) écrit le reste. Un processus tué perd au plus ce
    délai : du temps, pas une donnée, le brut garde les réponses. Jamais pour
    une MÉMOIRE (décisions)."""

    def __init__(self, path):
        self._path = path
        self._ecrit_le: float | None = None
        self._en_attente = False

    def ecrire(self, donnees: dict) -> None:
        maintenant = time.monotonic()
        if self._ecrit_le is not None and maintenant - self._ecrit_le < DELAI_ECRITURE_CACHE_S:
            self._en_attente = True
            return
        ecrire_atomique(self._path, donnees)
        self._ecrit_le, self._en_attente = maintenant, False

    def terminer(self, donnees: dict) -> None:
        """Écrit ce qui attendait ; rien si tout est déjà sur le disque."""
        if self._en_attente:
            ecrire_atomique(self._path, donnees)
            self._ecrit_le, self._en_attente = time.monotonic(), False


def lire_cache(path) -> dict:
    """Contenu d'un CACHE : `{}` s'il manque ou s'il est illisible (on repart à
    vide, la copie illisible restant à côté) — un cache se reconstruit, une
    mémoire non."""
    try:
        return lire_memoire(path)
    except MemoireIllisible:
        return {}


def lire_memoire(path) -> dict:
    """Contenu d'un fichier de MÉMOIRE : `{}` s'il n'existe pas, `MemoireIllisible`
    s'il existe sans se relire (une copie `.illisible-<date>` est laissée à côté
    pour qu'on puisse le réparer à la main)."""
    chemin = Path(path)
    try:
        brut = chemin.read_bytes()
    except FileNotFoundError:
        return {}
    except OSError as e:
        raise MemoireIllisible(f"{chemin} : {e}") from e
    try:
        return json.loads(brut.decode("utf-8"))
    except ValueError as e:  # JSON invalide ou octets qui ne sont pas de l'UTF-8
        copie = chemin.with_name(f"{chemin.name}.illisible-{datetime.now():%Y%m%d_%H%M%S}")
        with contextlib.suppress(OSError):
            shutil.copy2(chemin, copie)
        raise MemoireIllisible(f"{chemin} : {e} (copie : {copie.name})") from e
