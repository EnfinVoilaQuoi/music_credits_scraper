"""Totaux d'album lus chez Spotify : ce qui se DÉCIDE, sans réseau ni base.

Module PUR (2026-12-25), sorti de `update_spotify_streams`, dont la passe des
albums lit les pages et écrit les totaux : quels disques lire et dans quel ordre,
quelles pistes d'un disque sont des enregistrements distincts, et leur somme.

**Toutes les pistes, pas seulement celles de l'artiste** (arbitrage utilisateur) :
un album de duo (Limsa d'Aulnay × ISHA) ou de groupe (L'Or du Commun pour Swing)
EST l'album de l'artiste, tous ses morceaux le concernent.

**Mais pas la somme des éditions.** Mesuré le 2026-09-05 sur « Bitume Caviar
(vol.1) » : l'originale fait 11 pistes, la réédition 15, sans aucun `track_id`
commun, et « Clio 4 », présent sur les deux, y affiche le même compteur. Spotify
compte par ENREGISTREMENT : additionner les éditions compterait deux fois les 11
titres partagés (+81 %). Voir `enregistrements_distincts`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from src.config import settings
from src.utils.compteurs_partages import compteurs_sans_doublon
from src.utils.title_matching import base_album_key, normalize_title

#: Provenance écrite dans les observations. Même `field` que Kworb
#: (`spotify_streams`), source différente : la clé d'upsert étant
#: `(track_id, field, source)`, les deux coexistent et deviennent comparables.
SOURCE = "spotify_web"
#: Total déduit des fiches du disque (`totaux_spotify_deduits`) : le total lu était
#: impossible.
SOURCE_FICHES = "fiches"

#: Deux lignes d'une MÊME édition au même titre et à moins de cet écart sont le
#: même enregistrement ; au-delà, deux morceaux (deux « Interlude », ou les trois
#: titres en symboles de PLK).
MEME_PISTE_S = 3


def parse_seen_at(raw) -> datetime | None:
    """`seen_at` d'une observation — rendu BRUT par le repository (string ou
    datetime selon le chemin d'écriture). Illisible ⇒ traité comme périmé :
    mieux vaut repayer une page que sauter un morceau sur une date douteuse."""
    if isinstance(raw, datetime):
        return raw
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw))
    except ValueError:
        return None


def est_frais(raw, now: datetime, max_age_days: int) -> bool:
    seen = parse_seen_at(raw)
    return seen is not None and (now - seen) < timedelta(days=max_age_days)


# ── Quels disques lire ────────────────────────────────────────────────────────
@dataclass
class Disques:
    """Les disques de l'artiste connus de la base, par clé de titre."""

    titres: dict[str, str] = field(default_factory=dict)
    editions: dict[str, list[str]] = field(default_factory=dict)  # ID d'albums Spotify
    totaux: dict[str, tuple] = field(default_factory=dict)  # (source, date) du total en base
    #: Un disque = un PROJET (e68), rendu sous chacun de ses titres d'édition : le
    #: premier titre le représente, les autres y renvoient — sinon le même disque
    #: était lu et totalisé une fois par titre.
    renvois: dict[str, str] = field(default_factory=dict)

    def cle(self, titre: str | None) -> str:
        cle = normalize_title(titre or "")
        return self.renvois.get(cle, cle)

    def ailleurs(self, cle: str) -> set[str]:
        """Les albums Spotify déjà reliés à un AUTRE disque."""
        return {a for autre, ids in self.editions.items() if autre != cle for a in ids}


def disques_connus(albums_en_base: list[dict], albums_spotify: dict[str, str]) -> Disques:
    """PUR. Les disques de la base et leurs éditions Spotify.

    **On ne totalise QUE des albums déjà en base.** Spotify complète la
    discographie, il ne l'invente pas : une compilation extérieure portant un titre
    de l'artiste n'est pas son album. Le filtre s'appuie sur le titre lu dans la
    page ARTISTE (`albums_spotify`), donc avant d'ouvrir quoi que ce soit.

    Les éditions DÉJÀ connues de la base comptent aussi : Kworb en voit que la page
    artiste, limitée à une vingtaine d'albums, ne liste pas (« DOM PERIGNON
    CRYING », ~10 % sous son vrai total sans elles).
    """
    disques = Disques()
    representant: dict[int, str] = {}
    for album in albums_en_base:
        if not album.get("title"):
            continue
        cle = normalize_title(album["title"])
        projet = album.get("projet_id")
        if projet is not None:
            rep = representant.setdefault(projet, cle)
            if rep != cle:
                disques.renvois[cle] = rep
                continue
        disques.titres[cle] = album["title"]
        disques.totaux[cle] = (
            album.get("spotify_streams_source"),
            album.get("spotify_streams_updated"),
        )
        ids = [i.strip() for i in (album.get("spotify_album_ids") or "").split(",") if i.strip()]
        if ids:
            disques.editions[cle] = ids

    for album_id, titre in albums_spotify.items():
        cle = base_album_key(
            normalize_title(titre or ""), set(disques.titres) | set(disques.renvois)
        )
        cle = disques.renvois.get(cle, cle)
        if cle and album_id not in disques.editions.setdefault(cle, []):
            disques.editions[cle].append(album_id)
    return disques


def projets_a_rattacher(
    projets: list[dict], noms, formations, connus: dict, vers: dict, groupes: dict
) -> dict[str, list[str]]:
    """PUR. `{clé du disque: [ID Spotify de ses pistes]}` des projets dont la
    passe des albums cherchera l'album par une piste (2026-11-23) : signés par
    l'artiste (`signe_son_disque` sur le crédit de leurs éditions — `scope='own'`
    ne dit que l'interprète de la PISTE : sa piste sur *Rap 2007* est « own »),
    hors singles (leur total est celui de leur piste), connus de la base sous un
    de leurs titres, et sans édition déjà reliée."""
    from src.utils.participation import signe_son_disque

    rattacher: dict[str, list[str]] = {}
    for projet in projets:
        if projet.get("nature") == "single" or not projet.get("pistes"):
            continue
        if not signe_son_disque(projet.get("signatures") or [], noms, formations):
            continue
        cles = [normalize_title(t or "") for t in projet.get("titres") or []]
        cle = next((vers.get(c, c) for c in cles if vers.get(c, c) in connus), None)
        if cle is None or groupes.get(cle) or cle in rattacher:
            continue
        rattacher[cle] = list(projet["pistes"])
    return rattacher


def albums_a_totaliser(groupes: dict, totaux: dict, now: datetime) -> list[str]:
    """PUR. Les albums dont le total se recalcule à ce run, dans l'ordre où le
    budget de pages les servira (2026-10-31). `totaux` : `{clé: (source,
    date)}` du total en base.

    · Un total `spotify_web` (ou `fiches`) de moins de `spotify_web_freshness_days` n'est pas
      refait : la même péremption que les pages titre. Sans elle, chaque run
      rouvrait les pages de TOUS les albums connus — Médine : 120 pages pour
      12 compteurs relevés et 2 totaux, 13 compteurs seulement étaient périmés.
    · D'abord les albums jamais totalisés par Spotify, puis du plus ancien au
      plus récent : un album abandonné faute de budget (« le total, ou rien »)
      passe en tête au run suivant au lieu d'être recommencé derrière les autres.
    """
    max_age = settings.spotify_web_freshness_days

    def deja_totalise(cle) -> bool:
        # Un total déduit a déjà eu sa lecture : la même page redonnerait le même total.
        return (totaux.get(cle) or (None, None))[0] in (SOURCE, SOURCE_FICHES)

    restants = [
        c for c in groupes if not (deja_totalise(c) and est_frais(totaux[c][1], now, max_age))
    ]

    def anciennete(cle):
        if not deja_totalise(cle):
            return (False, datetime.min)
        return (True, parse_seen_at(totaux[cle][1]) or datetime.min)

    return sorted(restants, key=anciennete)


# ── Le total d'un disque ──────────────────────────────────────────────────────
def tracklist_tronquee(album: dict) -> bool:
    """PUR. La page annonce plus de pistes qu'elle n'en a rendues.

    Tracklist VIRTUALISÉE : on ne sait pas ce qui manque, et sommer ce qu'on voit
    donnerait un total plausible et FAUX, le pire des résultats puisqu'il ne se
    signale pas (2026-09-05 : la même page a rendu 15 pistes puis 7). Une ligne
    rendue SANS lien (piste indisponible sur Spotify, sans compteur nulle part)
    n'est pas une ligne manquante : le total est celui des pistes lisibles
    (décision utilisateur 2026-11-10), sinon l'album était rouvert à chaque run
    sans jamais être totalisé.
    """
    annonce = album.get("announced")
    rendues = len(album["tracks"]) + (album.get("indisponibles") or 0)
    return annonce is not None and rendues < annonce


def _meme_duree(a: int | None, b: int | None) -> bool:
    return not a or not b or abs(a - b) <= MEME_PISTE_S


def enregistrements_distincts(compositions: dict[str, dict]) -> list[str]:
    """PUR. Un `track_id` par enregistrement du disque, toutes éditions réunies.

    D'une édition à l'autre, un enregistrement se reconnaît à son TITRE, seul lien
    entre deux pressages ; la première édition qui le porte fournit l'ID. Sur UNE
    édition, deux lignes au même titre et à plus de `MEME_PISTE_S` sont deux
    morceaux (revue du 2026-12-25, P11 : 10 projets, 102 M de streams en moins).
    L'édition suivante retrouve chacun au plus proche par la durée ; elle n'en
    ajoute un que si elle en porte davantage. Durée inconnue : un seul morceau.
    """
    connus: dict[str, list[tuple[str, int | None]]] = {}
    for album in compositions.values():
        durees = album.get("durations") or {}
        lignes: dict[str, list[tuple[str, int | None]]] = {}
        for track_id, titre in album["tracks"]:
            # Un titre fait de symboles se normalise en rien (« * * * »).
            cle = normalize_title(titre) or (titre or "").strip()
            memes = lignes.setdefault(cle, [])
            if not any(_meme_duree(durees.get(track_id), d) for _t, d in memes):
                memes.append((track_id, durees.get(track_id)))
        for cle, siennes in lignes.items():
            deja = connus.setdefault(cle, [])
            # Les plus proches d'abord : la ligne de trop est la plus éloignée.
            ecarts = sorted(
                (abs((duree or 0) - (connue or 0)) if duree and connue else 0, i, j)
                for i, (_t, duree) in enumerate(siennes)
                for j, (_c, connue) in enumerate(deja)
            )
            reconnues: set[int] = set()
            prises: set[int] = set()
            for _ecart, i, j in ecarts:
                if i not in reconnues and j not in prises:
                    reconnues.add(i)
                    prises.add(j)
            deja.extend(ligne for i, ligne in enumerate(siennes) if i not in reconnues)
    return [track_id for memes in connus.values() for track_id, _d in memes]


@dataclass(frozen=True)
class Total:
    """Le total d'un disque, et celui de chacune de ses éditions."""

    streams: int
    enregistrements: int
    editions: dict[str, int]


def total_du_disque(compositions: dict[str, dict], compteurs: dict[str, int]) -> Total | None:
    """PUR. La somme des enregistrements distincts, ou None si l'un d'eux n'a pas
    de compteur : **le total, ou rien**, une somme partielle est un nombre faux qui
    a l'air juste. Le détail PAR ÉDITION est une donnée en soi : sans lui on ne
    pourrait plus reconstituer ce que chaque pressage a fait."""
    ids = enregistrements_distincts(compositions)
    if any(tid not in compteurs for tid in ids):
        return None
    comptes = compteurs_sans_doublon([compteurs[tid] for tid in ids])
    return Total(
        streams=sum(comptes),
        enregistrements=len(comptes),
        editions={
            album_id: sum(
                compteurs_sans_doublon(
                    [compteurs[tid] for tid, _t in album["tracks"] if tid in compteurs]
                )
            )
            for album_id, album in compositions.items()
        },
    )
