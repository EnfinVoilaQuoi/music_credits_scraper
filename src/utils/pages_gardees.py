"""La page qui se trouve derrière l'identifiant d'une fiche, telle que la source l'a
servie en dernier (le brut), et ce qu'elle dit d'autre que la base.

L'audit compare la base à elle-même : une valeur fausse posée partout y est « cohérente ».
Ici, le témoin est la source. Sans réseau : la dernière réponse est déjà gardée (idée de
l'utilisateur, 2026-12-26 : « en interrogeant les sources, on peut faire mieux ? »).
"""

from __future__ import annotations

import json
import sqlite3
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

from src.persistence import brut
from src.utils.title_matching import contains_as_words, normalize_name
from src.utils.version_descriptors import (
    meme_socle,
    meme_titre_normalise,
    titres_equivalents,
)

URL_DEEZER = "https://api.deezer.com/{genre}/{id}"
URL_GENIUS = "https://api.genius.com/songs/{id}?text_format=plain"


@dataclass(frozen=True)
class Page:
    """Ce qu'une page dit du morceau, réduit à ce que la base en garde."""

    titre: str
    artistes: tuple[str, ...]
    duree_s: float | None = None
    isrc: str | None = None
    compteur: int | None = None
    #: Une page « embed », lue une fois à la recherche d'ID : sa durée peut dater.
    embed: bool = False


@dataclass(frozen=True)
class PageGenius:
    titre: str
    principal_id: int | None
    principal: str
    #: {rôle de la base : {(ID Genius, nom)}}, producteurs et invités seulement.
    credits: dict[str, frozenset[tuple[int, str]]]
    #: La dernière fois que Genius a servi cette réponse.
    lu_le: str


class PagesGardees:
    """Lecteur du brut, une requête par identifiant (l'index du brut).
    `contextlib.closing` la ferme."""

    def __init__(self, chemin: Path | str | None = None) -> None:
        fichier = Path(brut.chemin_lu(chemin))
        if not fichier.exists():
            raise brut.DonneesAbsentes(f"aucun brut : {fichier}")
        self._conn = sqlite3.connect(f"file:{fichier.as_posix()}?mode=ro", uri=True)

    def close(self) -> None:
        self._conn.close()

    def _corps(self, source: str, requete: str) -> Iterator[bytes]:
        """Les réponses gardées de la requête, la plus récente d'abord."""
        for (corps,) in self._conn.execute(
            "SELECT corps FROM brut WHERE source = ? AND requete = ? "
            "ORDER BY derniere_lecture DESC",
            (source, requete),
        ):
            try:
                yield zlib.decompress(corps)
            except zlib.error:
                continue

    def _derniere(self, source: str, requete: str) -> dict | None:
        """La dernière réponse LISIBLE (JSON sans erreur) de la requête."""
        for corps in self._corps(source, requete):
            try:
                d = json.loads(corps)
            except ValueError:
                continue
            if isinstance(d, dict) and "error" not in d:
                return d
        return None

    def _lu_le(self, source: str, requete: str) -> str:
        return self._conn.execute(
            "SELECT MAX(derniere_lecture) FROM brut WHERE source = ? AND requete = ?",
            (source, requete),
        ).fetchone()[0]

    def deezer(self, deezer_id) -> Page | None:
        d = self._derniere("deezer", URL_DEEZER.format(genre="track", id=deezer_id))
        if d is None or not d.get("title"):
            return None
        noms = [x.get("name") for x in d.get("contributors") or []]
        noms.append((d.get("artist") or {}).get("name"))
        return Page(
            titre=d["title"],
            artistes=tuple(n for n in dict.fromkeys(noms) if n),
            duree_s=d.get("duration") or None,
            isrc=d.get("isrc") or None,
        )

    def album_deezer(self, album_id) -> tuple[str, frozenset[str]] | None:
        """(titre, ID de ses pistes) de l'album Deezer."""
        d = self._derniere("deezer", URL_DEEZER.format(genre="album", id=album_id))
        if d is None or not d.get("title"):
            return None
        pistes = (d.get("tracks") or {}).get("data") or []
        return d["title"], frozenset(str(p["id"]) for p in pistes if p.get("id"))

    def spotify(self, spotify_id: str) -> Page | None:
        """La piste du lecteur web, sinon la page « embed » de la recherche d'ID (la moitié
        des fiches n'a que celle-là)."""
        return self._piste_spotify(spotify_id) or self._embed_spotify(spotify_id)

    def _embed_spotify(self, spotify_id: str) -> Page | None:
        from src.scrapers.spotify_id_scraper_v2 import SpotifyIDScraper

        for corps in self._corps("spotify_embed", SpotifyIDScraper._url_embed(spotify_id)):
            lu = SpotifyIDScraper._identite_depuis_embed(corps.decode("utf-8", "replace"))
            if lu and lu.get("name"):
                return Page(
                    titre=lu["name"],
                    artistes=tuple(lu.get("artists") or ()),
                    duree_s=lu.get("duration"),
                    embed=True,
                )
        return None

    def _piste_spotify(self, spotify_id: str) -> Page | None:
        """None aussi pour une piste retirée : Spotify la rend sans nom (« Spectre »)."""
        from src.api import spotify_pathfinder as sp

        params = sp._parametres("getTrack", {"uri": f"spotify:track:{spotify_id}"})
        d = self._derniere(sp.SOURCE, brut._requete(sp.SOURCE, sp.URL_REQUETES, params))
        if d is None:
            return None
        try:
            piste = sp.lire_piste(d)
        except sp.StructureInattendue:
            return None
        if piste is None or not piste.titre:
            return None
        return Page(
            titre=piste.titre,
            artistes=tuple(nom for nom, _ in piste.artistes),
            duree_s=piste.duree_s,
            compteur=piste.compteur,
        )

    def profil_spotify(self, artiste_id: str) -> str | None:
        """Le nom de l'artiste dont c'est la page."""
        from src.api import spotify_pathfinder as sp

        params = sp._parametres(sp.OP_ARTISTE, sp.variables_artiste(artiste_id))
        d = self._derniere(sp.SOURCE, brut._requete(sp.SOURCE, sp.URL_REQUETES, params))
        try:
            artiste = sp.lire_artiste(d) if d else None
        except sp.StructureInattendue:
            return None
        return artiste.nom if artiste else None

    def genius(self, genius_id) -> PageGenius | None:
        d = self._derniere("genius_api", URL_GENIUS.format(id=genius_id))
        s = (d.get("response") or d).get("song") if d else None
        if not isinstance(s, dict) or not s.get("title"):
            return None
        principal = s.get("primary_artist") or {}
        return PageGenius(
            titre=s["title"],
            principal_id=principal.get("id"),
            principal=principal.get("name") or "",
            credits={
                role: frozenset(
                    (int(x["id"]), x["name"])
                    for x in s.get(champ) or []
                    if x.get("id") and x.get("name")
                )
                for role, champ in (
                    ("Producer", "producer_artists"),
                    ("Featured Artist", "featured_artists"),
                )
            },
            lu_le=self._lu_le("genius_api", URL_GENIUS.format(id=genius_id)),
        )


# ── Comparer (pur) ───────────────────────────────────────────────────────────
def meme_personne(a: str, b: str) -> bool:
    """Un nom dans l'autre, en mots entiers (« Sniper » / « Tunisiano (Sniper) »)."""
    a, b = normalize_name(a), normalize_name(b)
    return bool(a and b) and (a == b or contains_as_words(a, b) or contains_as_words(b, a))


def artiste_inconnu(noms: set[str], page: Page) -> bool:
    """Aucun nom de la page n'est celui de la fiche, à la graphie près (« B.S Adebisi » /
    « BS Adebisi », « The WRLDFMS Tony Williams ») : au bon titre, c'est peut-être un
    HOMONYME, que ni la durée ni les streams ne trahissent."""
    return bool(page.artistes) and not any(
        meme_personne(a, b) or _graphies_voisines(a, b) for a in page.artistes for b in noms
    )


def _graphies_voisines(a: str, b: str) -> bool:
    a, b = normalize_name(a), normalize_name(b)
    if len(set(a.split()) & set(b.split()) - {"the", "le", "la", "les", "de"}) >= 2:
        return True
    a, b = a.replace(" ", ""), b.replace(" ", "")
    return min(len(a), len(b)) >= 6 and SequenceMatcher(None, a, b).ratio() >= 0.85


def page_d_un_autre(titre: str, noms: set[str], page: Page) -> bool:
    """Ni le titre, ni aucun des noms de la fiche : la page est celle d'un autre morceau.
    L'un des deux suffit à la fiche : un titre s'écrit de dix façons, et l'artiste
    d'une apparition n'est souvent nommé que dans les crédits."""
    if (
        titres_equivalents(titre, page.titre)
        or meme_titre_normalise(titre, page.titre)
        or meme_socle(titre, page.titre)
    ):
        return False
    return not any(meme_personne(a, b) for a in page.artistes for b in noms)


def credits_absents(
    page: PageGenius, en_base: dict[str, set[tuple[int | None, str]]], refuses: set[str]
) -> list[tuple[str, str]]:
    """`[(rôle, nom)]` que la page crédite et que la fiche n'a pas : ni par l'ID Genius,
    ni par le nom, ni parmi les crédits refusés à la main."""
    absents = []
    for role, personnes in sorted(page.credits.items()):
        siens = en_base.get(role, set())
        ids = {i for i, _ in siens if i}
        noms = {normalize_name(n) for _, n in siens}
        for i, nom in sorted(personnes, key=lambda p: p[1]):
            if i in ids or compte_supprime(nom) or normalize_name(nom) in refuses:
                continue
            if any(meme_personne(nom, n) for n in noms):
                continue
            absents.append((role, nom))
    return absents


def compte_supprime(nom: str) -> bool:
    """« Deleted Artist 2 », « DEACTIVEDACCOUNT22 » : Genius ne nomme plus personne."""
    n = normalize_name(nom).replace(" ", "")
    return n.startswith(("deletedartist", "deactiv"))
