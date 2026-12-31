"""Parseurs PURS des pages WhoSampled (HTML → objets), testés hors ligne sur
fixtures (`tests/fixtures/whosampled/`, `tests/test_whosampled_fixtures.py`).

Aucun réseau ici : le fetch vit dans `whosampled_fetch`. Sélecteurs relevés le
2026-12-31 (cf. l'en-tête de `whosampled_fetch`). Un seul juge des titres ailleurs
(`version_descriptors`) : ce module ne RAPPROCHE rien, il ne fait que lire la page.

Correspondance des TYPES avec les relations Genius (`genius_api._REL_UPSTREAM`) :
« Direct Sample » → ``samples`` · « Interpolation » → ``interpolates`` ·
« Cover » → ``cover_of`` · « Remix » → ``remix_of``. Sur la page MORCEAU, les
connexions amont sont toutes sous « Contains samples of » (le type fin est sur la
page `/sample/`) : on les pose donc en ``samples`` PROVISOIRE, à préciser par la
page sample (tranche minutage) ou le panneau en cas de conflit avec Genius.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from bs4 import BeautifulSoup

#: « Direct Sample of Multiple Elements » / « Interpolation of … » / « Cover of … ».
_TYPE_PAR_LIBELLE = {
    "direct sample": "samples",
    "sample": "samples",
    "interpolation": "interpolates",
    "cover": "cover_of",
    "remix": "remix_of",
}

#: En-tête d'une section AMONT (ce que CE morceau prend). « Was sampled in … »,
#: « Was covered in … » sont l'AVAL (ce qu'il a engendré) : jamais pris, comme
#: Genius jette `sampled_in` / `*_by`.
_PREFIXE_AMONT = "contains"


def _soup(html: str | BeautifulSoup) -> BeautifulSoup:
    return html if isinstance(html, BeautifulSoup) else BeautifulSoup(html, "html.parser")


def _texte(noeud) -> str:
    return re.sub(r"\s+", " ", noeud.get_text(" ", strip=True)).strip() if noeud else ""


def _annee(texte: str) -> int | None:
    m = re.fullmatch(r"(\d{4})", texte.strip())
    return int(m.group(1)) if m else None


def _data_id(noeud) -> str | None:
    """L'ID YouTube d'un `div.youtube-placeholder[data-id]` sous `noeud`."""
    el = noeud.select_one(".youtube-placeholder[data-id], [data-id]") if noeud else None
    val = el.get("data-id") if el else None
    return val or None


# ── Page MORCEAU ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ConnexionSample:
    """Une ligne de la section « Contains samples of » d'une page morceau."""

    titre: str  # titre du morceau d'ORIGINE
    artiste: str | None  # artiste de l'origine (featuring éventuel dans la chaîne)
    annee: int | None
    element: str | None  # « Multiple Elements », « Vocals / Lyrics », « Drums »…
    sample_url: str  # « /sample/<id>/… » (page du détail : type fin + minutage)
    type: str = "samples"  # provisoire : amont, type fin sur la page /sample/


@dataclass(frozen=True)
class PageMorceau:
    titre: str | None
    artiste: str | None
    youtube_id: str | None  # ID YouTube du morceau (preuve de correspondance)
    connexions: list[ConnexionSample] = field(default_factory=list)


def _titre_artiste_du_titre_html(soup: BeautifulSoup) -> tuple[str | None, str | None]:
    """« Titre by Artiste - Samples… | WhoSampled » → (titre, artiste)."""
    brut = _texte(soup.find("title"))
    brut = re.sub(r"\s*\|\s*WhoSampled\s*$", "", brut)
    brut = re.sub(r"\s*-\s*Samples,?\s.*$", "", brut)
    if " by " in brut:
        titre, artiste = brut.rsplit(" by ", 1)
        return titre.strip() or None, artiste.strip() or None
    return brut.strip() or None, None


def _section_amont(tr) -> bool:
    """La ligne appartient-elle à une section AMONT (« Contains… ») ?"""
    titre = tr.find_previous(["h3", "h2"])
    return bool(titre) and _texte(titre).lower().startswith(_PREFIXE_AMONT)


def _connexion_de_ligne(tr) -> ConnexionSample | None:
    lien = tr.select_one(
        'td.tdata__td2 a.trackName[href*="/sample/"], a.trackName[href*="/sample/"]'
    )
    if not lien or not lien.get("href"):
        return None
    titre = _texte(lien)
    if not titre:
        return None
    # td.tdata__td3 dans l'ordre : artiste / année / élément. On lit par NATURE
    # (l'artiste porte un lien, l'année est 4 chiffres) pour résister à l'ordre.
    cellules = [(_texte(td), td) for td in tr.select("td.tdata__td3")]
    artiste = next((t for t, td in cellules if td.find("a")), None)
    annee = next((_annee(t) for t, _ in cellules if _annee(t)), None)
    restants = [t for t, td in cellules if t != artiste and _annee(t) is None]
    element = restants[-1] if restants else None
    return ConnexionSample(
        titre=titre,
        artiste=artiste,
        annee=annee,
        element=element or None,
        sample_url=lien["href"],
    )


def parser_page_morceau(html: str | BeautifulSoup) -> PageMorceau:
    """Lit une page morceau : titre, artiste, ID YouTube, et les connexions AMONT
    (« Contains samples of »). Une page sans section amont (ou la page artiste
    servie en redirection) rend `connexions` vide."""
    soup = _soup(html)
    titre, artiste = _titre_artiste_du_titre_html(soup)
    youtube_id = _data_id(soup)
    connexions: list[ConnexionSample] = []
    vus: set[str] = set()
    for tr in soup.select("tr"):
        if not tr.select_one('a.trackName[href*="/sample/"]'):
            continue
        if not _section_amont(tr):
            continue
        conn = _connexion_de_ligne(tr)
        if conn and conn.sample_url not in vus:
            vus.add(conn.sample_url)
            connexions.append(conn)
    return PageMorceau(titre=titre, artiste=artiste, youtube_id=youtube_id, connexions=connexions)


# ── Page ARTISTE ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class PageArtiste:
    nom: str | None
    discogs_id: int | None  # preuve d'identité contre les homonymes
    slug: str | None  # segment d'URL (« Jungle-Jack »)
    morceaux: list[tuple[str, str]] = field(default_factory=list)  # (titre, url)


_RE_DISCOGS_ARTISTE = re.compile(r"discogs\.com/artist/(\d+)")


def parser_page_artiste(html: str | BeautifulSoup, slug: str | None = None) -> PageArtiste:
    """Lit une page artiste : nom, ID Discogs (identité), et les liens vers ses
    pages morceau `/<slug>/<Titre>/`. `slug` borne la liste des morceaux à CET
    artiste (sinon déduit du premier lien morceau plausible)."""
    soup = _soup(html)
    nom = _texte(soup.find("h1")) or None
    discogs_id = None
    for a in soup.select('a[href*="discogs.com/artist/"]'):
        m = _RE_DISCOGS_ARTISTE.search(a.get("href") or "")
        if m:
            discogs_id = int(m.group(1))
            break
    morceaux: list[tuple[str, str]] = []
    vus: set[str] = set()
    prefixe = f"/{slug}/" if slug else None
    for a in soup.select("a[href]"):
        href = a.get("href") or ""
        # « /<slug>/<Titre>/ » : deux segments, pas une liste (samples, sampled…).
        m = re.fullmatch(r"/([^/]+)/([^/]+)/", href)
        if not m or m.group(2) in ("samples", "sampled", "covers", "remixes"):
            continue
        if prefixe and not href.startswith(prefixe):
            continue
        titre = _texte(a)
        if titre and href not in vus:
            vus.add(href)
            morceaux.append((titre, href))
    if not slug and morceaux:
        slug = morceaux[0][1].split("/")[1]
    return PageArtiste(nom=nom, discogs_id=discogs_id, slug=slug, morceaux=morceaux)


# ── Page SAMPLE (détail) ────────────────────────────────────────────────────


@dataclass(frozen=True)
class PageSample:
    type: str | None  # « samples » / « interpolates » / « cover_of » / « remix_of »
    element: str | None  # « Multiple Elements », « Vocals / Lyrics »…
    youtube_morceau: str | None  # ID YouTube du morceau qui échantillonne
    youtube_original: str | None  # ID YouTube du morceau d'origine
    minutage_morceau: str | None = None  # « 0:15 », « 0:00 (and throughout) »…
    minutage_original: str | None = None


_RE_CONNEXION = re.compile(r"(direct sample|interpolation|cover|remix)\s+of\s+(.+)", re.IGNORECASE)


def parser_page_sample(html: str | BeautifulSoup) -> PageSample:
    """Lit une page `/sample/<id>/` : type (sample / interpolation / cover / remix),
    élément pris, et les ID YouTube des deux morceaux (morceau puis original).

    Le minutage (« appears at 0:15 ») n'a pas de sélecteur figé ici : il est
    extrait au mieux du texte, à affiner sur la fixture réelle."""
    soup = _soup(html)
    type_ = element = None
    for noeud in soup.select("h2, h3, .sampleTitle, .connectionInfo, .timing, p, span"):
        m = _RE_CONNEXION.search(_texte(noeud))
        if m:
            type_ = _TYPE_PAR_LIBELLE.get(m.group(1).lower().strip())
            element = m.group(2).strip() or None
            break
    placeholders = soup.select(".youtube-placeholder[data-id]")
    yt_morceau = placeholders[0].get("data-id") if placeholders else None
    yt_original = placeholders[1].get("data-id") if len(placeholders) > 1 else None
    minutages = re.findall(r"\bat\s+\d+:\d+(?:\s*\(and throughout\))?", _texte(soup), re.IGNORECASE)
    return PageSample(
        type=type_,
        element=element,
        youtube_morceau=yt_morceau or None,
        youtube_original=yt_original or None,
        minutage_morceau=minutages[0] if minutages else None,
        minutage_original=minutages[1] if len(minutages) > 1 else None,
    )
