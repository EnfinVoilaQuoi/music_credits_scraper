"""Un hit de recherche Deezer désigne-t-il BIEN le morceau qu'on cherchait ?

Pendant de `spotify_identity`, né du même défaut mesuré sur l'autre source
(2026-09-22). La recherche avancée `artist:"X" track:"Y"` ne rend plus RIEN
côté Deezer — pour personne, pas seulement pour Isha (sondé : Kanye West
« Heartless », Travis Scott « SICKO MODE », 0 hit) — et le repli par id
d'artiste prenait le PREMIER hit de l'artiste sans regarder le titre :
`("Isha", "Durag")` rendait « Tueur de dragon (Vent) ». Sur 60 fiches à
`deezer_id` confrontées à `/track/{id}`, 3 (5 %) désignaient « Rolling 200
Deep » de DJ Kay Slay — et un hit faux écrit l'ID, l'ISRC, la durée, une date,
un BPM et une parution, exactement la contamination de ReccoBeats par un ID
Spotify faux.

Trois règles, comme pour Spotify, à une différence près : **le titre est
OBLIGATOIRE**. Chez Spotify il est conditionnel parce que l'ID vient d'une
page précise et que l'artiste + la durée corroborent ; ici le hit vient d'une
recherche LIBRE classée par popularité, et c'est justement l'absence de règle
de titre qui a produit les 5 %.

**Refuser est un bon résultat** : « pas sur Deezer » se constate, un hit
étranger ne se rattrape pas.
"""

from __future__ import annotations

from src.utils.logger import get_logger
from src.utils.title_matching import cle_album, names_match_as_words
from src.utils.track_mapper import _clean_duration
from src.utils.version_descriptors import (
    meme_disque,
    studio_sur_disque_live,
    titre_generique,
    titres_equivalents,
)
from src.utils.version_heritage import remixeur_etranger

logger = get_logger(__name__)

#: Même fichier chez le même distributeur : ± 2 s (tolérance des écarts Deezer),
#: plus étroit que les 5 s inter-plateformes de `spotify_identity`.
TOLERANCE_DUREE = 2


#: Albums Deezer LIVE selon MusicBrainz (`releases.mb_live`, e64) :
#: `() -> set[int]`. Posé par `DataManager` — ce module ne touche jamais la
#: base. `None` (tests purs, scripts sans base) ⇒ seul le titre du disque dit
#: le live.
fournisseur_albums_live = None


def album_live(hit: dict | None) -> bool:
    """L'album Deezer du hit est-il un album live selon MusicBrainz ?"""
    album_id = ((hit or {}).get("album") or {}).get("id")
    if album_id is None or fournisseur_albums_live is None:
        return False
    return int(album_id) in fournisseur_albums_live()


def titre_deezer(hit: dict | None) -> str:
    """Titre COMPLET d'un hit : `title`, sinon `title_short` + `title_version`
    (les pistes d'album n'ont parfois que les deux morceaux)."""
    if not hit:
        return ""
    if hit.get("title"):
        return str(hit["title"])
    court = str(hit.get("title_short") or "")
    version = str(hit.get("title_version") or "").strip()
    return f"{court} {version}".strip()


def _artistes_du_hit(hit: dict) -> list[tuple[int | None, str]]:
    """`(id, nom)` de l'artiste principal et des contributeurs (fiche `/track/{id}`)."""
    out: list[tuple[int | None, str]] = []
    principal = hit.get("artist") or {}
    if principal.get("name") or principal.get("id"):
        out.append((principal.get("id"), str(principal.get("name") or "")))
    for c in hit.get("contributors") or []:
        if c.get("name") or c.get("id"):
            out.append((c.get("id"), str(c.get("name") or "")))
    return out


def artiste_etranger(
    hit: dict | None,
    *,
    artist_name: str,
    artist_deezer_id: int | None = None,
    noms_acceptes=(),
) -> bool:
    """L'artiste attendu n'est pas parmi ceux du hit (principal + contributeurs).

    Le motif le plus SÛR — celui sur lequel la réparation retire. Par id SEUL
    quand on le connaît (e30 : `artists.deezer_id` tranché par l'oracle) — le
    nom ne rattrape pas un id étranger, c'est justement le cas de l'homonyme
    (« Isha » 259696952, 5 fans, contre 1236609) ; sinon par
    `names_match_as_words` (jamais par sous-chaîne : « Isha » ⊂ « Misha »).

    `noms_acceptes` = les FORMATIONS et ALIAS confirmés (`artist_relations`,
    lot 3) : Deezer crédite « KIDS SEE GHOSTS » là où la fiche est chez Kanye
    West ou Kid Cudi, « THE SCOTTS » chez Travis Scott. Un groupe a son PROPRE
    id Deezer — l'accepter par le NOM ne rouvre pas la porte aux homonymes,
    qui portent celui de l'artiste et ne sont pas dans cette liste. Un album
    d'un TIERS où l'artiste est invité (Médine chez BRAV) n'y est pas non
    plus : il reste signalé.
    """
    if not hit:
        return False
    artistes = _artistes_du_hit(hit)
    if not artistes:
        return False
    if artist_deezer_id is not None and any(
        aid is not None and int(aid) == int(artist_deezer_id) for aid, _ in artistes
    ):
        return False
    attendus = (
        list(noms_acceptes) if artist_deezer_id is not None else [artist_name, *noms_acceptes]
    )
    return not any(
        names_match_as_words(attendu, nom)
        for attendu in attendus
        if attendu
        for _, nom in artistes
        if nom
    )


def variante_etrangere(hit: dict | None, *, title: str, artistes=()) -> bool:
    """Le titre du hit et le titre attendu ne désignent pas le même morceau ou
    pas la même VERSION (« MW2 » face à « MW2 (Chopped & $crewed) »), ou le hit
    est le remix d'un remixeur qui n'est aucun des `artistes` de la fiche quand
    elle est un remix nu (« In Common (Kaskade Remix) » face à « In Common
    (Remix) », `remixeur_etranger` — jugé seulement si `artistes` est donné :
    sans artistes, tout remixeur serait étranger). Second motif de
    réparation : il se MONTRE (le titre servi est dans le rapport)."""
    if not hit or not title:
        return False
    servi = titre_deezer(hit)
    if not servi:
        return False
    if not titres_equivalents(title, servi):
        return True
    return bool(artistes) and remixeur_etranger(title, servi, artistes) is not None


def hit_concorde(
    hit: dict | None,
    *,
    artist_name: str,
    title: str,
    previous_duration=None,
    artist_deezer_id: int | None = None,
    noms_acceptes=(),
    tolerance: int = TOLERANCE_DUREE,
    album: str | None = None,
    autres_albums: frozenset = frozenset(),
    artistes_connus=(),
) -> tuple[bool, str]:
    """Le hit est-il le morceau cherché ? → `(verdict, motif)`.

    1. **Artiste** — par id si connu, sinon par mots entiers, plus les
       FORMATIONS et alias confirmés (`noms_acceptes`) — cf. `artiste_etranger`.
    2. **Titre** — OBLIGATOIRE : `titres_equivalents` (mêmes titres normalisés,
       ou même socle avec descripteurs de version de la même famille) ; face à
       un remix nu, le remixeur nommé par Deezer doit être un artiste de la
       fiche (`artist_name`, `noms_acceptes`, `artistes_connus` : invités,
       crédits) — sinon c'est un autre remix.
    3. **Disque** — un hit du disque d'une AUTRE fiche au titre équivalent
       (`autres_albums`, clés `cle_album`) est la piste de cette fiche-là.
    4. **Durée** — seulement quand la fiche en a une (`previous_duration`) :
       au-delà de `tolerance`, c'est un autre enregistrement.

    `hit=None` rend `(False, "aucun hit")` : contrairement à Spotify, on ne juge
    pas un ID déjà écrit mais un CANDIDAT — rien à retenir.
    """
    if not hit:
        return False, "aucun hit"
    if artiste_etranger(
        hit,
        artist_name=artist_name,
        artist_deezer_id=artist_deezer_id,
        noms_acceptes=noms_acceptes,
    ):
        credites = ", ".join(nom for _, nom in _artistes_du_hit(hit) if nom)
        return False, f"artiste : Deezer crédite {credites}, attendu {artist_name}"
    if variante_etrangere(hit, title=title):
        return False, f"titre : Deezer sert « {titre_deezer(hit)} », attendu « {title} »"
    remixeur = remixeur_etranger(
        title, titre_deezer(hit), (artist_name, *noms_acceptes, *artistes_connus)
    )
    if remixeur:
        return False, (
            f"remix : Deezer sert « {titre_deezer(hit)} », remixé par {remixeur}, "
            f"qui n'est aucun des artistes de la fiche"
        )
    # Un titre GÉNÉRIQUE (« Intro ») ne désigne une fiche que dans SON disque :
    # l'« Intro » de *0.9* allait sur celle d'*Autopsie Vol. 3* (Booba,
    # 2026-10-10 — même titre, même durée de 18 s).
    disque = ((hit.get("album") or {}).get("title")) or ""
    if album and disque and titre_generique(title) and not meme_disque(disque, album):
        return False, f"titre générique : piste du disque « {disque} », attendu « {album} »"
    # Une piste d'album LIVE n'est pas la fiche studio (MC Solaar « Les temps
    # changent » : le live de *Le tour de la question*, 2026-10-31).
    if disque and studio_sur_disque_live(title, album, disque, live=album_live(hit)):
        return False, f"piste de l'album live « {disque} », la fiche est studio"
    # La piste d'un disque où une AUTRE fiche au titre équivalent a sa place
    # est la sienne : Kanye « GONE » (VULTURES 3) portait la « Gone » de *Late
    # Registration*, « KING » (VULTURES 1) celle de *BULLY* (2026-10-13).
    if (
        album
        and disque
        and cle_album(disque) != cle_album(album)
        and cle_album(disque) in autres_albums
    ):
        return False, f"piste du disque « {disque} », celui d'une autre fiche au même titre"
    duree_base = _clean_duration(previous_duration)
    duree_hit = _clean_duration(hit.get("duration"))
    if duree_base and duree_hit and abs(duree_base - duree_hit) > tolerance:
        return False, f"durée : {duree_base} s attendus, {duree_hit} s chez Deezer"
    return True, ""


def albums_des_homonymes(track, fiches) -> frozenset:
    """PUR. Les disques (`cle_album`) des AUTRES fiches de l'artiste au titre
    équivalent à celui de `track` — critère `autres_albums` de `hit_concorde`."""
    return frozenset(
        cle_album(f.album)
        for f in fiches or ()
        if f is not track
        and (track.id is None or f.id != track.id)
        and f.album
        and titres_equivalents(f.title, track.title)
    )


def choisir_hit(hits, **criteres) -> dict | None:
    """Le premier hit qui passe `hit_concorde` — jamais `data[0]`. Les refus
    sont tracés en debug (c'est l'observabilité du gate)."""
    for hit in hits or []:
        ok, motif = hit_concorde(hit, **criteres)
        if ok:
            return hit
        logger.debug(f"Hit Deezer écarté ({criteres.get('title')!r}) : {motif}")
    return None


def _lire_json(url: str, params=None, *, quoi: str):
    """Le JSON d'une lecture de l'API Deezer, None si illisible.

    Pendant un REJEU (`brut.rejeu`, l'audit et le correcteur rejoué) : la
    dernière lecture gardée au brut, jamais le réseau (2026-12-08 : l'audit de
    la base appelait l'API pour de bon, ~5 s par appel — 75 s du panneau de
    20Syl sur 90). Hors rejeu : `requests` nu."""
    import json

    from src.persistence import brut

    if brut.rejeu_actif():
        lu = brut.servir("deezer", url, params)
        if lu is None or lu[0] >= 400:
            return None
        try:
            return json.loads(lu[1])
        except ValueError:
            return None
    import requests

    try:
        resp = requests.get(url, params=params, timeout=15)
    except requests.RequestException as e:
        logger.debug(f"{quoi} illisible : {e}")
        return None
    if not resp.ok:
        return None
    try:
        return resp.json()
    except ValueError:
        return None


def lire_piste_http(deezer_id: int) -> dict | None:
    """Oracle par DÉFAUT de l'audit : `GET /track/{id}` (la fiche porte
    `contributors`, `title_short`, `title_version`, `duration`, `isrc`), le
    brut en rejeu (`_lire_json`). Neutralisé en test (conftest) : aucun test ne
    parle à Deezer."""
    data = _lire_json(
        f"https://api.deezer.com/track/{int(deezer_id)}", quoi=f"Fiche Deezer ({deezer_id})"
    )
    if not isinstance(data, dict) or data.get("error") or not data.get("id"):
        return None
    return data


def lire_pistes_album_http(album_id: int) -> list[dict] | None:
    """Les pistes d'un disque Deezer (`GET /album/{id}/tracks`, 300 au plus),
    comme `lire_piste_http` (règle R2 des écarts Deezer, 2026-11-13). En rejeu,
    le brut les garde par pages de 100 (client Deezer) : elles se suivent par
    `next`. Neutralisé en test (conftest). None : illisible."""
    from src.persistence import brut

    url = f"https://api.deezer.com/album/{int(album_id)}/tracks"
    quoi = f"Pistes du disque Deezer ({album_id})"
    if not brut.rejeu_actif():
        data = _lire_json(url, {"limit": 300}, quoi=quoi)
        if not isinstance(data, dict) or data.get("error"):
            return None
        return [p for p in data.get("data") or [] if isinstance(p, dict)]
    pistes: list[dict] = []
    page, params = url, {"limit": 100}
    for _ in range(10):  # 1 000 pistes au plus : jamais une boucle sans fin
        data = _lire_json(page, params, quoi=quoi)
        if not isinstance(data, dict) or data.get("error"):
            return pistes or None
        pistes += [p for p in data.get("data") or [] if isinstance(p, dict)]
        page, params = data.get("next"), None
        if not page:
            break
    return pistes


def lire_piste_isrc_http(isrc: str) -> dict | None:
    """Pendant de `lire_piste_http` pour l'audit des ISRC hérités (lot 2,
    2026-09-23) : `GET /track/isrc:{isrc}`. Même forme (brut en rejeu, verdict
    par le même `hit_concorde`), neutralisé en test."""
    data = _lire_json(
        f"https://api.deezer.com/track/isrc:{isrc}", quoi=f"Fiche Deezer (ISRC {isrc})"
    )
    if not isinstance(data, dict) or data.get("error") or not data.get("id"):
        return None
    return data
