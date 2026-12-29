"""L'état préchargé d'une page Genius (`window.__PRELOADED_STATE__`) : l'ID de
chaque artiste qu'elle lie.

Le parseur des crédits lit des LIENS (`<a href="https://genius.com/artists/…">`)
et leur texte : le nom seul ne distingue pas deux homonymes (« Lucci’ (FRA) »,
producteur 1839505, et « Lucci (LTF) », rappeur 316221, que `display_name`
réduit tous deux à « Lucci »). La page sert, dans son état préchargé, chaque
artiste qu'elle cite avec son adresse et son ID (`entities.artists`, vérifié sur
`tests/fixtures/genius/song_page.html` le 2026-12-18) : l'adresse du lien donne
l'ID (e74, `credits.genius_artist_id`). PUR.
"""

from __future__ import annotations

import json
import re

from src.utils.logger import get_logger

logger = get_logger(__name__)

_ETAT = re.compile(r"window\.__PRELOADED_STATE__\s*=\s*JSON\.parse\('(.*?)'\);", re.S)
#: Un échappement JavaScript : `\$` ou `\'` y valent le caractère seul, JSON les refuse.
_ECHAPPEMENT = re.compile(r"\\(.)", re.S)
_CONNUS_DE_JSON = frozenset('"\\/bfnrtu')


def etat_precharge(html: str | None) -> dict | None:
    """L'objet `__PRELOADED_STATE__` de la page, None s'il manque ou se lit mal.

    Il est servi en chaîne JavaScript entre apostrophes, contenant du JSON :
    les échappements JavaScript (`\\'`, `\\$`) se ramènent à ceux de JSON, puis la
    chaîne se lit deux fois (littéral, puis le JSON qu'il contient). Un état
    présent mais illisible se SIGNALE : un « $ » (A$AP, Ty Dolla $ign) privait en
    silence toute la page de ses ID (2026-12-29)."""
    if not html:
        return None
    m = _ETAT.search(html)
    if not m:
        return None
    try:
        litteral = _ECHAPPEMENT.sub(
            lambda e: e.group(0) if e.group(1) in _CONNUS_DE_JSON else e.group(1), m.group(1)
        )
        etat = json.loads(json.loads('"' + litteral + '"'))
    except ValueError as e:
        logger.warning(f"Page Genius : état préchargé illisible, crédits sans ID ({e})")
        return None
    return etat if isinstance(etat, dict) else None


def cle_adresse(url: str | None) -> str:
    """Une adresse d'artiste comparable : sans protocole ni barre finale, en
    minuscules (Genius sert `https://genius.com/artists/Eazy-dew`)."""
    u = (url or "").strip().lower()
    u = re.sub(r"^https?://(www\.)?", "", u)
    return u.split("?")[0].split("#")[0].rstrip("/")


def ids_par_adresse(html: str | None) -> dict[str, int]:
    """`{cle_adresse(url): ID Genius}` des artistes de l'état préchargé."""
    etat = etat_precharge(html)
    artistes = ((etat or {}).get("entities") or {}).get("artists") or {}
    rendus: dict[str, int] = {}
    if not isinstance(artistes, dict):
        return rendus
    for cle, art in artistes.items():
        if not isinstance(art, dict) or not art.get("url"):
            continue
        try:
            rendus[cle_adresse(art["url"])] = int(art.get("id") or cle)
        except (TypeError, ValueError):
            continue
    return rendus
