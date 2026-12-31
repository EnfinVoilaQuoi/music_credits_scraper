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
from urllib.parse import urlencode

from src.models.track import Credit
from src.persistence import brut
from src.utils.credit_normalize import cle_de_doublon
from src.utils.credits_genius_api import credits_du_detail, est_credite
from src.utils.image_downloader import est_url_par_defaut
from src.utils.title_matching import meme_personne, normalize_name
from src.utils.version_descriptors import (
    meme_socle,
    meme_titre_normalise,
    titres_equivalents,
)

URL_DEEZER = "https://api.deezer.com/{genre}/{id}"
URL_GENIUS = "https://api.genius.com/songs/{id}?text_format=plain"
URL_LRCLIB = "https://lrclib.net/api"
URL_RECCOBEATS = "https://api.reccobeats.com/v1/track/"


@dataclass(frozen=True)
class Page:
    """Ce qu'une page dit du morceau, réduit à ce que la base en garde."""

    titre: str
    artistes: tuple[str, ...]
    duree_s: float | None = None
    isrc: str | None = None
    compteur: int | None = None
    #: La sortie de la piste, celle de son album et le titre de l'album (Deezer).
    date: str | None = None
    date_album: str | None = None
    album: str = ""
    lu_le: str = ""
    #: Une page « embed », lue une fois à la recherche d'ID : sa durée peut dater.
    embed: bool = False


@dataclass(frozen=True)
class PageGenius:
    titre: str
    principal_id: int | None
    principal: str
    #: Tous les crédits de la réponse (`credits_du_detail`).
    credits: tuple[Credit, ...]
    #: La dernière fois que Genius a servi cette réponse.
    lu_le: str
    #: À la précision de Genius (« 2011 », « 2006-02 »).
    date: str | None = None
    #: Samples, reprises, remixes, à la forme de `tracks.relationships` ; None si la
    #: réponse n'en dit rien.
    relations: tuple[dict, ...] | None = None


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
        url = URL_DEEZER.format(genre="track", id=deezer_id)
        d = self._derniere("deezer", url)
        if d is None or not d.get("title"):
            return None
        album = d.get("album") or {}
        noms = [x.get("name") for x in d.get("contributors") or []]
        noms.append((d.get("artist") or {}).get("name"))
        return Page(
            titre=d["title"],
            artistes=tuple(n for n in dict.fromkeys(noms) if n),
            duree_s=d.get("duration") or None,
            isrc=d.get("isrc") or None,
            date=recevable_deezer(d.get("release_date")),
            date_album=recevable_deezer(album.get("release_date")),
            album=album.get("title") or "",
            lu_le=self._lu_le("deezer", url),
        )

    def album_deezer(self, album_id) -> tuple[str, frozenset[str]] | None:
        """(titre, ID de ses pistes) de l'album Deezer."""
        d = self._derniere("deezer", URL_DEEZER.format(genre="album", id=album_id))
        if d is None or not d.get("title"):
            return None
        pistes = (d.get("tracks") or {}).get("data") or []
        return d["title"], frozenset(str(p["id"]) for p in pistes if p.get("id"))

    def date_album_deezer(self, album_id) -> str | None:
        d = self._derniere("deezer", URL_DEEZER.format(genre="album", id=album_id))
        return recevable_deezer(d.get("release_date")) if d else None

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

    def credits_affiches(self, genius_url: str | None, depuis: str) -> list[Credit] | None:
        """Les crédits que la page WEB gardée affiche, si elle fut lue après `depuis` (la
        réponse de l'API) ; None sinon, ou si elle n'en montre aucun. L'API gardée peut dater :
        la page relue depuis dit seule ce que Genius crédite."""
        from src.scrapers.genius_scraper_v3 import GeniusScraperV3

        source = GeniusScraperV3.HEALTH_KEY
        lue_le = self._lu_le(source, genius_url) if genius_url else None
        if not lue_le or lue_le < depuis:
            return None
        html = next(self._corps(source, genius_url), b"").decode("utf-8", "replace")
        return GeniusScraperV3()._extract_fallback_bs4(html) or None

    def chanson_genius(self, genius_id) -> dict | None:
        """La clé `song` de la dernière réponse de l'API."""
        d = self._derniere("genius_api", URL_GENIUS.format(id=genius_id))
        s = (d.get("response") or d).get("song") if d else None
        return s if isinstance(s, dict) and s.get("title") else None

    def photos_genius(self, genius_id) -> dict[int, str]:
        """`{ID Genius de la personne: adresse de sa photo}` des artistes que la page crédite."""
        photos: dict[int, str] = {}
        a_lire: list = [self.chanson_genius(genius_id)]
        while a_lire:
            x = a_lire.pop()
            if isinstance(x, list):
                a_lire += x
            elif isinstance(x, dict):
                artiste = x.get("id") and "/artists/" in str(x.get("api_path") or "")
                if artiste and not est_url_par_defaut(x.get("image_url")):
                    photos[int(x["id"])] = x["image_url"]
                a_lire += [v for v in x.values() if isinstance(v, dict | list)]
        return photos

    def genius(self, genius_id) -> PageGenius | None:
        s = self.chanson_genius(genius_id)
        if s is None:
            return None
        from src.api.genius_api import GeniusAPI

        principal = s.get("primary_artist") or {}
        return PageGenius(
            titre=s["title"],
            principal_id=principal.get("id"),
            principal=principal.get("name") or "",
            credits=tuple(credits_du_detail(s)),
            lu_le=self._lu_le("genius_api", URL_GENIUS.format(id=genius_id)),
            date=GeniusAPI._precision_du_detail(s),
            relations=(
                tuple(GeniusAPI._extract_relationships(s)) if s.get("song_relationships") else None
            ),
        )

    def reccobeats(self) -> tuple[dict[str, tuple], dict[str, tuple]]:
        """`({ID Spotify : (BPM, tonalité)}, {ISRC : (BPM, tonalité)})` : une page de mesures
        se demande par un ID interne à ReccoBeats, que la fiche ne garde pas."""
        par_id, par_isrc = {}, {}
        for (corps,) in self._conn.execute(
            "SELECT corps FROM brut WHERE source = 'reccobeats' AND requete >= ? "
            "AND requete < ? ORDER BY derniere_lecture",
            (URL_RECCOBEATS, URL_RECCOBEATS + "~"),
        ):
            try:
                d = json.loads(zlib.decompress(corps))
            except (ValueError, zlib.error):
                continue
            if not isinstance(d, dict) or d.get("tempo") is None:
                continue
            mesure = (d["tempo"], d.get("key"))
            if d.get("href"):
                par_id[d["href"].rsplit("/", 1)[1]] = mesure
            if d.get("isrc"):
                par_isrc[d["isrc"]] = mesure
        return par_id, par_isrc

    def page_web(self, url: str) -> tuple[str, str] | None:
        """(HTML, lue le) de la page Genius du morceau."""
        for corps in self._corps("genius_scrape", url):
            return corps.decode("utf-8", "replace"), self._lu_le("genius_scrape", url)
        return None

    def lrclib(self, artiste: str, album: str) -> Iterator[dict]:
        """Les réponses LRCLIB pour cet artiste : ses recherches, puis ses lectures exactes
        sur cet album."""
        for debut in (
            f"{URL_LRCLIB}/search?{urlencode({'artist_name': artiste})}&",
            f"{URL_LRCLIB}/get?{urlencode({'album_name': album, 'artist_name': artiste})}&",
        ):
            for (corps,) in self._conn.execute(
                "SELECT corps FROM brut WHERE source = 'lrclib' AND requete >= ? AND requete < ?",
                (debut, debut + "~"),
            ):
                try:
                    lu = json.loads(zlib.decompress(corps))
                except (ValueError, zlib.error):
                    continue
                for x in lu if isinstance(lu, list) else [lu]:
                    if isinstance(x, dict) and x.get("syncedLyrics"):
                        yield x


# ── Comparer (pur) ───────────────────────────────────────────────────────────
def recevable_deezer(date: str | None) -> str | None:
    """« 0000-00-00 » : Deezer ne sait pas."""
    return date if date and not str(date).startswith("0000") else None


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
    for c in sorted(page.credits, key=lambda c: (c.role.value, c.name)):
        role, nom = c.role.value, c.name
        if compte_supprime(nom) or normalize_name(nom) in refuses:
            continue
        cle = cle_de_doublon(nom, role)
        if any(
            (i and i == c.genius_artist_id)
            or meme_personne(nom, n)
            or cle_de_doublon(n, role) == cle
            for i, n in en_base.get(role, ())
        ):
            continue
        absents.append((role, nom))
    return list(dict.fromkeys(absents))


def credits_en_trop(
    page: PageGenius, de_genius: list[tuple[str, str, int | None]]
) -> list[tuple[str, str]]:
    """`[(rôle, nom)]` des crédits `(nom, rôle, ID Genius)` que la fiche ne tient que de
    Genius et que la page n'a plus. Sans ID, la personne n'a pas de page : l'API ne la
    donne jamais, son silence ne dit rien."""
    if not page.credits:
        return []
    return sorted(
        (role, nom)
        for nom, role, gid in de_genius
        if gid and not est_credite(page.credits, nom, role, gid)
    )


def compte_supprime(nom: str) -> bool:
    """« Deleted Artist 2 », « DEACTIVEDACCOUNT22 » : Genius ne nomme plus personne."""
    n = normalize_name(nom).replace(" ", "")
    return n.startswith(("deletedartist", "deactiv"))
