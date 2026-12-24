"""Titres génériques (« Intro », « Outro »), sous-titres, et le nom de son disque
dans un titre."""

from __future__ import annotations

import re

from src.utils.title_matching import normalize_title, strip_featuring
from src.utils.titres.lecture import _porte_vocabulaire, _tokens
from src.utils.titres.vocabulaire import _GROUPE, MOTS_DE_MEME_MORCEAU

#: Ce qui peut accompagner un mot de même morceau sans lui donner d'identité.
_NUMEROTATION = frozenset({"part", "pt", "partie", "vol", "chapitre"})


def titre_generique(titre: str | None) -> bool:
    """PUR. Le titre ne désigne-t-il qu'une PLACE dans un projet (« Intro »,
    « Interlude * », « Intro (0.9) », « Interlude ****** (Pt. 3) ») ?

    Chaque projet a son intro, parfois plusieurs interludes : un tel titre ne
    désigne jamais une fiche à lui seul — l'album ou l'identifiant tranche.
    « Matrix (Intro) » n'est PAS générique (le morceau s'appelle Matrix).
    """
    mots = _tokens(strip_featuring(titre or ""))
    if not set(mots) & MOTS_DE_MEME_MORCEAU:
        return False
    return all(m in MOTS_DE_MEME_MORCEAU or m in _NUMEROTATION or m.isdigit() for m in mots)


def est_skit(titre: str | None) -> bool:
    """PUR. Le titre se dit-il un skit (« Paul (Skit) », « Skit », « Steve
    Berman Skit ») ? Un skit récurrent porte le même nom d'un disque à l'autre
    sans être le même enregistrement (Eminem : « Paul », « Steve Berman »,
    « Curtains Up », 2026-11-13)."""
    return "skit" in _tokens(strip_featuring(titre or ""))


_GROUPE_FINAL = re.compile(r"^(?P<titre>.*?)\s*[\(\[](?P<groupe>[^\(\)\[\]]+)[\)\]]\s*$")


_SEGMENT_FINAL = re.compile(r"^(?P<titre>.*?)\s+[-–]\s+(?P<groupe>\S.*)$")


#: « Savoir & vivre ensemble » / « Savoir et Vivre Ensemble » : `normalize_title`
#: retire l'esperluette et garde le mot.
_LIAISONS_DE_DISQUE = frozenset({"et", "and"})


def _sans_liaison(nu: str) -> str:
    """PUR. Un nom de disque déjà normalisé, sans ses liaisons ni ses espaces."""
    return "".join(m for m in nu.split() if m not in _LIAISONS_DE_DISQUE)


def generique_a_sous_titre(titre: str | None) -> bool:
    """PUR. Un titre générique suivi d'un sous-titre, quel qu'il soit : « Intro
    (Capitale Du Crime) », « Outro [Fréquences sombres] », « Intro - CDCR ». Le
    sous-titre NOMME un disque : la fiche n'est pas l'« Intro » nue d'un autre.
    Contrairement à `titre_sans_son_disque`, le nom n'a pas à être celui de
    l'album de la fiche (« Ils sont pas au courant, Vol. 1 » pour *I.S.P.A.C 1*)."""
    titre = strip_featuring(titre or "")
    if titre_generique(titre):
        return False
    m = _GROUPE_FINAL.match(titre) or _SEGMENT_FINAL.match(titre)
    return bool(m) and titre_generique(m["titre"])


def titre_sans_son_disque(titre: str | None, album: str | None, annee: str | None = None) -> str:
    """PUR. Le titre générique sans le nom de SON disque, que Genius ajoute
    pour distinguer ses intros : « Intro (0.9) » sur *0.9* → « Intro »,
    « Intro (Vieilles merdes vol.II) » sur *Vieilles Merdes, Vol. II*. Là où
    Deezer et Spotify écrivent « Intro » (Booba, 2026-10-18 : l'Intro de
    *0.9* proposée absente chez Deezer, son ID refusé chez Spotify). Rendu
    inchangé si le groupe final n'est pas le disque de la fiche. Aussi en segment
    final, à la liaison près (« Intro - Savoir et Vivre Ensemble » sur *Savoir &
    vivre ensemble*, 2026-11-06). Avec `annee` (celle de la sortie de la
    fiche), l'année entre parenthèses part aussi : « Outro (2026) » sur *Les
    monstres* (2026), où Deezer écrit « Outro » (Sheldon, 2026-12-18)."""
    titre = titre or ""
    m = _GROUPE_FINAL.match(titre) or _SEGMENT_FINAL.match(titre)
    if not m or not titre_generique(m["titre"]):
        return titre
    if annee and m["groupe"].strip() == str(annee)[:4]:
        return m["titre"]
    if not album:
        return titre
    groupe = _sans_liaison(normalize_title(m["groupe"]))
    if groupe and groupe == _sans_liaison(normalize_title(album)):
        return m["titre"]
    if _sigle_du_disque(m["groupe"], album):
        return m["titre"]
    return titre


def _sigle_du_disque(groupe: str, album: str) -> bool:
    """Le groupe est le SIGLE du disque, ses initiales (trois au moins) :
    « Intro - CDCR » sur *CAPITALE DU CRIME RADIO*, où Deezer écrit « Intro »
    (La Fouine, 2026-12-18)."""
    lettres = "".join(ch for ch in normalize_title(groupe) if ch.isalnum())
    initiales = "".join(mot[0] for mot in normalize_title(album).split() if mot[:1].isalnum())
    return len(lettres) >= 3 and lettres == initiales


def titre_sans_sous_titre(titre: str | None) -> str | None:
    """PUR. Le titre sans ses SOUS-TITRES : les groupes entre parenthèses ou
    crochets qui ne portent aucun mot de version (« Make Her Say (I Poke Her
    Face) » → « Make Her Say », « Man on the Moon (The Anthem) », « La Tess
    (Sambterlude) »). Les plateformes et les vidéos les omettent souvent ; un
    descripteur (« (Live) », « (Remix) ») reste, lui. None s'il n'y a rien à
    retirer, ou si ce qui reste est vide ou GÉNÉRIQUE (« Intro (A2) » : la
    parenthèse seule le distingue). Sert la RESSEMBLANCE du score de recherche
    YouTube (2026-10-25) ; le juge des vidéos Genius (`video_nommee.video_nomme`),
    qui ne juge pas la version, retire, lui, TOUS les groupes."""
    if not titre:
        return None
    sans = _GROUPE.sub(lambda m: m[0] if _porte_vocabulaire(m[1]) else "", titre).strip()
    if not sans or sans == titre.strip() or titre_generique(sans):
        return None
    return sans


def sous_titres(titre: str | None) -> list[str]:
    """PUR. Les SOUS-TITRES du titre, tels qu'écrits : ses groupes entre
    parenthèses ou crochets qui ne portent aucun mot de version, featuring
    retiré (« C'est nous les condés (Police Nationale) » → [« Police
    Nationale »] ; « Suzy (Live) » → []). Le pendant de `titre_sans_sous_titre`."""
    if not titre:
        return []
    return [
        m[1].strip()
        for m in _GROUPE.finditer(strip_featuring(titre))
        if m[1].strip() and not _porte_vocabulaire(m[1])
    ]
