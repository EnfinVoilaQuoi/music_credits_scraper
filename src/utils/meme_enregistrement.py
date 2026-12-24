"""Deux fiches aux titres non équivalents, le même enregistrement — le juge de
la famille d'audit `meme_enregistrement` (vague 3, 2026-11-10), lu aussi par
`scripts/simuler_regles_audit.py --regle f`.

Deux fiches d'un artiste que le juge des titres ne rapproche pas, mais que les
DONNÉES disent identiques : des paroles Genius à ≥ 90 % (`recouvrement_bigrammes`,
seuil de `catalogue_designe.meme_enregistrement_prouve`), corroborées par une
durée lue par un identifiant QU'ELLES NE PARTAGENT PAS, à ± 2 s (une durée lue
par un ID ne corrobore jamais cet ID). Simulé le 2026-11-09 sur toute la base :
12 paires, 10 vraiment le même enregistrement sur deux pages (« (Deluxe) »,
« (Physical Edition) », graphies Promise / Promised Land), 1 déjà tranchée par
règle (« Keep My Spirit Alive » / « pt 2 »), 1 non tranchée.

La branche IDENTIFIANT commun (ISRC, Spotify, Deezer, Apple) est jugée ici
pour le script, pas pour l'audit : 12 paires dans toute la base, toutes déjà
rapprochées par le juge ou vues par `id_partage`.
"""

import collections
import json
import re
import sqlite3
from contextlib import closing
from functools import lru_cache
from pathlib import Path

from src.utils.catalogue_designe import PAROLES_MEME_ENREGISTREMENT
from src.utils.compteurs_partages import titres_parents
from src.utils.concordance_paroles import (
    bigrammes,
    jugeable,
    paroles_de_reference,
    recouvrement_bigrammes,
)
from src.utils.contenants import parties_du_titre
from src.utils.duree_youtube import segment_de_dj_mix
from src.utils.lrc_garde import ACCORD_CATALOGUES_S
from src.utils.seuils_durees import AUTRE_VERSION_S, MEME_FICHIER_S
from src.utils.sources_par_id import TEMOINS_DE_L_AUDIO
from src.utils.title_matching import meme_album, normalize_title
from src.utils.version_descriptors import (
    autre_partie,
    meme_socle,
    porte_une_version,
    sous_titres,
    titres_equivalents,
)

#: Au-delà, deux durées par identifiant disent deux enregistrements.
ECART_DEMENTI_S = AUTRE_VERSION_S
#: Source de durée (`TEMOINS_DE_L_AUDIO`) → l'identifiant par lequel elle est lue.
IDENTIFIANT_DE_LA_SOURCE = {
    "deezer": "deezer",
    "spotify_web": "spotify",
    "apple_music": "apple",
    "youtube": "video",
}
#: Paroles plus courtes : pas de quoi juger (comme `paroles_identiques`).
PAROLES_MIN = 200

MEME = "meme_enregistrement (paroles + durée)"
VERSION = "information (mêmes paroles, autre durée : version non nommée)"
#: Deux ISRC différents et deux compteurs Spotify différents : Spotify tient
#: deux enregistrements (il montre le même compteur pour les parutions d'un
#: même enregistrement) — une version retravaillée, pas une fusion
#: (« INTERLUDE RELOADED » / « interlude » de Vald, 4,0 M contre 2,8 M,
#: remix confirmé par l'utilisateur le 2026-11-10).
DEUX_ENREGISTREMENTS = "information (ISRC et compteurs Spotify différents : autre version)"
#: Deux compteurs plus proches que cette part l'un de l'autre sont « égaux » :
#: lus à des jours différents, ceux d'un même enregistrement ont bougé.
ECART_COMPTEURS = 0.02
PAROLES_SEULES = "indécidable (paroles seules)"
MEME_PAR_ID = "meme_enregistrement"
ID_DEMENTI = "identifiant démenti (durées indépendantes > 10 s)"
ID_SEUL = "indécidable (identifiant seul)"

#: Corrections humaines qui disent déjà ce que sont DEUX fiches l'une pour
#: l'autre (`corrections.action`) : la paire est tranchée.
CORRECTIONS_DE_PAIRE = (
    "version_de",
    "departager_id_avec",
    "cover_de",
    "sample_de",
    "contient",
    "fusionner_dans",
)


def identifiants_communs(ia: dict[str, set], ib: dict[str, set]) -> dict[str, set]:
    """PUR. Par nature d'identifiant, les valeurs que les deux fiches portent."""
    return {k: v for k in ia if (v := ia[k] & ib.get(k, set()))}


def durees_hors_identifiants(
    da: dict[str, int], db: dict[str, int], communs: dict[str, set]
) -> tuple[bool | None, int | None]:
    """PUR. (même durée à ± 2 s ?, écart min) sur les seules sources lues par un
    identifiant que les deux fiches ne PARTAGENT pas ; (None, None) sans paire."""
    garder = {s for s in set(da) | set(db) if IDENTIFIANT_DE_LA_SOURCE.get(s) not in communs}
    va = {v for s, v in da.items() if s in garder}
    vb = {v for s, v in db.items() if s in garder}
    if not va or not vb:
        return None, None
    ecart = min(abs(x - y) for x in va for y in vb)
    return ecart <= MEME_FICHIER_S, ecart


def deux_enregistrements(isrc_a, isrc_b, streams_a, streams_b) -> bool:
    """PUR. ISRC des deux côtés, aucun en commun, et deux compteurs Spotify qui
    diffèrent de plus de `ECART_COMPTEURS` : deux enregistrements. Un seul
    compteur ne dit rien (« WTC » / « Astronaut pussy »)."""
    if not isrc_a or not isrc_b or set(isrc_a) & set(isrc_b):
        return False
    if not streams_a or not streams_b:
        return False
    return abs(streams_a - streams_b) > ECART_COMPTEURS * max(streams_a, streams_b)


def verdict(
    communs: dict[str, set],
    paroles: float | None,
    meme_duree: bool | None,
    ecart: int | None,
    deux: bool = False,
) -> str | None:
    """PUR. None = pas de cas. `deux` : `deux_enregistrements`."""
    paroles_memes = paroles is not None and paroles >= PAROLES_MEME_ENREGISTREMENT
    if communs:
        if meme_duree is False and ecart is not None and ecart > ECART_DEMENTI_S:
            return ID_DEMENTI
        if meme_duree or paroles_memes:
            return MEME_PAR_ID
        return ID_SEUL
    if not paroles_memes:
        return None
    if meme_duree:
        return DEUX_ENREGISTREMENTS if deux else MEME
    if meme_duree is False:
        return VERSION
    return PAROLES_SEULES


def _norme(k: str, v) -> str:
    return str(v).strip().upper() if k == "isrc" else str(v).strip()


class Identifiants:
    """Tous les identifiants des fiches de `pistes` (colonnes, ID Spotify
    secondaires, éditions, ISRC observés, vidéos), lus une fois. Les colonnes
    viennent des `pistes` déjà lues : relire `tracks` coûte ~9 s."""

    def __init__(self, c, pistes):
        self.par = collections.defaultdict(lambda: collections.defaultdict(set))
        for t in pistes:
            for k, col in (
                ("isrc", "isrc"),
                ("spotify", "spotify_id"),
                ("deezer", "deezer_id"),
                ("apple", "apple_music_id"),
            ):
                if t[col]:
                    self.par[t["id"]][k].add(_norme(k, t[col]))
        ids = {t["id"] for t in pistes}
        requetes = (
            ("spotify", "SELECT track_id, spotify_id FROM track_spotify_ids"),
            ("deezer", "SELECT track_id, deezer_id FROM track_editions WHERE deezer_id"),
            ("isrc", "SELECT track_id, isrc FROM track_editions WHERE isrc"),
            ("isrc", "SELECT track_id, value FROM observations WHERE field = 'isrc'"),
            ("video", "SELECT track_id, video_id FROM track_videos"),
        )
        for k, sql in requetes:
            for tid, v in c.execute(sql):
                if v and tid in ids:
                    self.par[tid][k].add(_norme(k, v))

    def de(self, tid: int) -> dict[str, set]:
        return self.par.get(tid, {})


def rapproches_par_le_juge(a: str | None, b: str | None) -> bool:
    """Le juge des titres a déjà son mot sur la paire : il les rapproche (les
    familles actuelles les voient), il y lit deux PARTIES différentes (« Keep My
    Spirit Alive » / « pt 2 » : une suite nommée, pas un doublon), ou l'un est un
    titre JOINT dont une partie est l'autre (medley, contenant)."""
    if titres_equivalents(a, b) or meme_socle(a, b) or autre_partie(a, b):
        return True
    for long, court in ((a, b), (b, a)):
        if any(titres_equivalents(p, court) for p in parties_du_titre(long) or ()):
            return True
    return False


def paroles_jugeables(t) -> str | None:
    """Les paroles Genius de la fiche, si elles suffisent à juger."""
    ref = paroles_de_reference(t["lyrics"], t["lyrics_source"])
    return ref if ref and len(ref) > PAROLES_MIN and jugeable(ref) else None


def paires_par_paroles(fiches: list, paroles: dict[int, str]) -> set[frozenset]:
    """Paires d'un artiste aux paroles Genius proches : index inversé des
    bigrammes (les très fréquents ignorés), confirmé par `recouvrement_bigrammes`.
    Retenu pour les mêmes textes : l'ouverture du panneau le demandait trois
    fois (B7, 2026-12-22)."""
    return set(_paires_par_paroles(tuple((t["id"], paroles.get(t["id"])) for t in fiches)))


@lru_cache(maxsize=2)
def _paires_par_paroles(textes: tuple[tuple[int, str | None], ...]) -> frozenset[frozenset]:
    paroles = {tid: texte for tid, texte in textes if texte is not None}
    bgs = {tid: bigrammes(texte) for tid, texte in paroles.items()}
    index = collections.defaultdict(list)
    for tid, bg in bgs.items():
        for x in bg:
            index[x].append(tid)
    communs = collections.Counter()
    for porteurs in index.values():
        if 1 < len(porteurs) <= 30:
            for i, a in enumerate(porteurs):
                for b in porteurs[i + 1 :]:
                    communs[a, b] += 1
    out = set()
    for (a, b), n in communs.items():
        if n >= 0.5 * min(len(bgs[a]), len(bgs[b])):
            score = recouvrement_bigrammes(paroles[a], paroles[b])
            if score is not None and score >= PAROLES_MEME_ENREGISTREMENT:
                out.add(frozenset((a, b)))
    return frozenset(out)


def paires_deja_tranchees(c, pistes) -> set[frozenset]:
    """Les paires de fiches qu'un HUMAIN a déjà jugées l'une POUR l'autre : un
    verdict du panneau posé à la main qui nomme l'autre fiche (`revue_verdicts`,
    clé `g<page>|{…, "autre": <fiche>}`), ou une correction entre deux fiches
    (`CORRECTIONS_DE_PAIRE` : version de, départage, fusion…). Le verdict d'une
    RÈGLE (`note` « regle:… ») ne tranche pas : `compteur_partage` dit où compter
    les streams de « FLORIDA FLOW » et de sa « (Physical Edition) », pas s'il
    faut les fusionner (décision utilisateur 2026-11-10)."""
    par_page = collections.defaultdict(set)  # (artiste, page) → fiches
    par_titre = collections.defaultdict(set)  # (artiste, titre, album) → fiches
    artiste_de = {}
    for t in pistes:
        artiste_de[t["artist_id"]] = t["artiste"]
        if t["genius_id"]:
            par_page[t["artiste"], int(t["genius_id"])].add(t["id"])
        par_titre[t["artiste"], t["title"], t["album"]].add(t["id"])

    def designees(artiste, d) -> set[int]:
        if not isinstance(d, dict):
            return set()
        if d.get("genius_id"):
            return par_page.get((artiste, int(d["genius_id"])), set())
        return par_titre.get((artiste, d.get("titre"), d.get("album")), set())

    paires = set()
    for artist_id, cle, note in c.execute("SELECT artist_id, cle, note FROM revue_verdicts"):
        if (note or "").startswith("regle:"):
            continue
        page, _, reste = (cle or "").partition("|")
        if not page.startswith("g") or not page[1:].isdigit():
            continue
        try:
            detail = json.loads(reste)
        except ValueError:
            continue
        autre = detail.get("autre") if isinstance(detail, dict) else None
        if isinstance(autre, int):
            for tid in par_page.get((artiste_de.get(artist_id), int(page[1:])), ()):
                paires.add(frozenset((tid, autre)))
    marques = ",".join("?" * len(CORRECTIONS_DE_PAIRE))
    for artiste, fiche, valeur in c.execute(
        f"SELECT artiste, fiche, valeur FROM corrections WHERE action IN ({marques})",
        CORRECTIONS_DE_PAIRE,
    ):
        try:
            gauche, droite = json.loads(fiche or "null"), json.loads(valeur or "null")
        except ValueError:
            continue
        cotes = droite if isinstance(droite, list) else [droite]
        for a in designees(artiste, gauche):
            for d in cotes:
                for b in designees(artiste, d):
                    if a != b:
                        paires.add(frozenset((a, b)))
    return paires


def accord_des_durees(da: dict | None, db: dict | None) -> bool | None:
    """PUR. Deux fiches ont-elles une durée lue par identifiant commune à
    ± `ACCORD_CATALOGUES_S` ? None si l'une n'en a aucune (rien à comparer)."""
    va, vb = set((da or {}).values()), set((db or {}).values())
    if not va or not vb:
        return None
    return min(abs(x - y) for x in va for y in vb) <= ACCORD_CATALOGUES_S


def titre_joint_a_l_autre(a: str | None, b: str | None) -> bool:
    """PUR. L'un des titres JOINT des parties (`contenants.parties_du_titre`,
    jamais « 24/7 ») dont la dernière est l'autre titre, ou l'un de ses
    sous-titres : « #Jesuispasséchezso : Épisode 6 / 93 Empire » et « 93
    Empire », « Episode 5 / Police Nationale » et « C'est nous les condés
    (Police Nationale) »."""
    for long, court in ((a, b), (b, a)):
        parties = parties_du_titre(long)
        if parties and court:
            dernier = parties[-1]
            if any(titres_equivalents(dernier, f) for f in (court, *sous_titres(court))):
                return True
    return False


def fusion_par_isrc(a, b, durees: dict[int, dict]) -> bool:
    """Deux fiches au même ISRC dont l'une JOINT au bout de son titre celui de
    l'autre et dont les durées lues par identifiant concordent à ± 2 s : le même
    enregistrement sous deux pages (« 93 Empire » de Kery James, règle du
    2026-11-09, simulée : 5 cas sur 6) — une décision de fusion."""
    return bool(
        titre_joint_a_l_autre(a["title"], b["title"])
        and accord_des_durees(durees.get(a["id"]), durees.get(b["id"]))
    )


def paires_au_meme_isrc(ts) -> list[tuple]:
    """PUR. Les paires de fiches d'un artiste SEULES à porter un ISRC, qui ne
    sont pas lignes sœurs (deux pages, ou une fiche sans page) — la branche ISRC
    de `audit.ids_partages`, fiche d'identifiant le plus bas d'abord."""
    groupes = collections.defaultdict(list)
    for t in ts:
        if t["isrc"]:
            groupes[t["isrc"]].append(t)
    paires = []
    for g in groupes.values():
        pages = {t["genius_id"] for t in g}
        if len(g) == 2 and (len(pages) > 1 or None in pages):
            paires.append(tuple(sorted(g, key=lambda t: t["id"])))
    return paires


def durees_par_identifiant(c, ids=None) -> dict[int, dict[str, int]]:
    """`{fiche: {source: secondes}}` des durées lues par l'IDENTIFIANT de la
    fiche (`sources_par_id.TEMOINS_DE_L_AUDIO`), jamais par une recherche de titre :
    le témoin indépendant des règles qui jugent deux fiches."""
    out: dict[int, dict[str, int]] = collections.defaultdict(dict)
    sources = ",".join("?" * len(TEMOINS_DE_L_AUDIO))
    for r in c.execute(
        "SELECT track_id, source, value FROM observations "
        f"WHERE field = 'duration' AND source IN ({sources})",
        TEMOINS_DE_L_AUDIO,
    ):
        if ids is not None and r["track_id"] not in ids:
            continue
        try:
            out[r["track_id"]][r["source"]] = int(float(r["value"]))
        except (TypeError, ValueError):
            continue
    return out


def fusions_a_decider(db_path, ids_fiches) -> dict[int, dict]:
    """`{fiche: {"autre", "paroles", "ecart"}}` : les paires de `ids_fiches`
    (les fiches ACTIVES d'un panneau) que les données disent le même
    enregistrement sous deux pages (`MEME`), portées par la fiche d'identifiant
    le plus bas (par les paroles et la durée, ou par l'ISRC d'un titre joint :
    `fusion_par_isrc`) — ce que montre le détecteur `meme_enregistrement` du panneau
    « À trancher » (2026-11-10 : la décision y a sa mémoire, « ✓ Normal » retient
    le NON). Une paire qu'un humain a déjà jugée (`paires_deja_tranchees`) ou
    qui partage un identifiant (`id_partage`) n'en est pas. Depuis le
    2026-11-11 aussi : deux pages Genius au même texte (`juger_textes_identiques`,
    clé `texte`) et deux fiches d'un disque au même compteur Spotify
    (`juger_meme_compteur`, clé `compteur`), versées de l'audit. Depuis le
    2026-11-22 (règle 3) : deux pages aux titres liés, durées, artistes et
    crédits compatibles (`deux_pages_a_proposer`, clé `deux_pages`). Lecture
    seule."""
    ids = sorted(set(ids_fiches))
    if not ids:
        return {}
    with closing(sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)) as c:
        c.row_factory = sqlite3.Row
        pistes = []
        for i in range(0, len(ids), 500):
            lot = ids[i : i + 500]
            pistes += c.execute(
                "SELECT t.*, a.name AS artiste FROM tracks t "
                "JOIN artists a ON a.id = t.artist_id "
                f"WHERE t.id IN ({','.join('?' * len(lot))})",
                lot,
            ).fetchall()
        par = collections.defaultdict(list)
        for t in pistes:
            par[t["artist_id"]].append(t)
        deja = paires_deja_tranchees(c, pistes)
        durees = durees_par_identifiant(c, set(ids))
        identifiants = Identifiants(c, pistes)
        jugees = juger_paires(par, identifiants, durees)
        deux_pages = deux_pages_a_proposer(c, par, deja, identifiants)
        au_meme_compteur = [p for ts in par.values() for p in paires_au_meme_compteur(c, ts)]
        places = places_par_fiche(c, [t["id"] for p in au_meme_compteur for t in p])
    out: dict[int, dict] = {}
    for x in sorted(jugees, key=lambda x: sorted(x["paire"])):
        if x["communs"] or x["verdict"] != MEME or x["paire"] in deja:
            continue
        a, b = x["fiches"]
        out.setdefault(
            a["id"], {"autre": b["id"], "paroles": round(x["paroles"], 2), "ecart": x["ecart"]}
        )
    for ts in par.values():
        for a, b in paires_au_meme_isrc(ts):
            if frozenset((a["id"], b["id"])) not in deja and fusion_par_isrc(a, b, durees):
                out.setdefault(a["id"], {"autre": b["id"], "isrc": a["isrc"]})
        # Versés de l'audit le 2026-11-11 (`paroles_identiques`, `streams_double`).
        for a, b in paires_au_meme_texte(ts):
            a, b = sorted((a, b), key=lambda t: t["id"])
            if frozenset((a["id"], b["id"])) in deja:
                continue
            if juger_textes_identiques(a, b, durees) == TEXTE_PAGES:
                out.setdefault(a["id"], {"autre": b["id"], "texte": True})
    for a, b in au_meme_compteur:
        if frozenset((a["id"], b["id"])) in deja:
            continue
        if juger_meme_compteur(a, b, places, durees) == COMPTEUR_FUSION:
            out.setdefault(a["id"], {"autre": b["id"], "compteur": a["spotify_streams"]})
    # Règle 3 (2026-11-22) : deux pages aux titres liés que rien ne dément.
    for fiche, paire in deux_pages.items():
        out.setdefault(fiche, paire)
    return out


def juger_paires(par, ids: Identifiants, durees: dict[int, dict]) -> list[dict]:
    """Toutes les paires candidates de chaque artiste (`par` : artiste →
    fiches jugées), avec leur verdict (jamais None). Écartées : lignes sœurs,
    titres que le juge rapproche, segment d'un DJ mix (il reprend le texte d'un
    autre enregistrement : Eminem « Nuthin' But A "G" Thang [Remix] [Mixed] »
    sur l'a cappella de « Hazardous Youth »)."""
    out = []
    for ts in par.values():
        fiche = {t["id"]: t for t in ts}
        paroles = {t["id"]: p for t in ts if (p := paroles_jugeables(t))}
        paires = paires_par_paroles(ts, paroles)
        index = collections.defaultdict(set)
        for t in ts:
            for k, vs in ids.de(t["id"]).items():
                if k != "video":
                    for v in vs:
                        index[k, v].add(t["id"])
        for porteurs in index.values():
            if 1 < len(porteurs) <= 6:
                p = sorted(porteurs)
                paires |= {frozenset((a, b)) for i, a in enumerate(p) for b in p[i + 1 :]}
        for paire in paires:
            a, b = (fiche[i] for i in sorted(paire))
            if a["genius_id"] and a["genius_id"] == b["genius_id"]:
                continue
            if rapproches_par_le_juge(a["title"], b["title"]):
                continue
            if any(segment_de_dj_mix(t["title"], t["album"]) for t in (a, b)):
                continue
            communs = identifiants_communs(ids.de(a["id"]), ids.de(b["id"]))
            communs.pop("video", None)
            score = (
                recouvrement_bigrammes(paroles[a["id"]], paroles[b["id"]])
                if a["id"] in paroles and b["id"] in paroles
                else None
            )
            # Une vidéo commune lie aussi les durées `youtube` des deux fiches.
            videos = ids.de(a["id"]).get("video", set()) & ids.de(b["id"]).get("video", set())
            meme, ecart = durees_hors_identifiants(
                durees.get(a["id"], {}),
                durees.get(b["id"], {}),
                {**communs, "video": videos} if videos else communs,
            )
            deux = deux_enregistrements(
                ids.de(a["id"]).get("isrc"),
                ids.de(b["id"]).get("isrc"),
                a["spotify_streams"],
                b["spotify_streams"],
            )
            v = verdict(communs, score, meme, ecart, deux)
            if v is None:
                continue
            out.append(
                {
                    "paire": paire,
                    "fiches": (a, b),
                    "communs": communs,
                    "paroles": score,
                    "ecart": ecart,
                    "verdict": v,
                }
            )
    return out


# ── Versés de l'audit le 2026-11-11 : `paroles_identiques`, `streams_double` ─
#
# Les deux familles laissaient des DÉCISIONS sans action ni mémoire : deux
# pages Genius au même texte (5 paires sur la base, dont une au moins sans
# durée par identifiant, que la branche « paroles + durée » ne voit pas), et
# deux fiches d'un même disque au même compteur Spotify (2 paires). Le juge vit
# ici ; l'audit (pour information) et le panneau ♊ (la décision) le lisent.

#: Verdicts de `juger_textes_identiques` (None : pas un cas).
TEXTE_VERSIONS = "versions"  # deux versions d'un même morceau : expliqué
TEXTE_DUREES = "durees"  # durées par identifiant différentes : version non nommée
TEXTE_GENIUS = "genius"  # une relation Genius relie les deux pages
TEXTE_PAGES = "pages"  # le texte de leurs propres pages : décision (panneau ♊)
TEXTE_ERREUR = "erreur"  # un texte qu'un héritage a posé sur une fiche

_INDICATION = re.compile(
    r"^(?:couplet|refrain|verse|chorus|intro|outro|hook|pont|bridge|pre-chorus)\b"
)


def texte_compare(texte: str) -> str:
    """PUR. Les lignes de paroles, ponctuation et indications de structure retirées."""
    lignes = (re.sub(r"\W+", " ", ligne).strip().lower() for ligne in texte.splitlines())
    return "\n".join(ligne for ligne in lignes if ligne and not _INDICATION.match(ligne))


def sans_groupes(titre: str | None) -> str:
    """PUR. Le titre sans ses parenthèses ni crochets : « Cudi the Kid (Kissy
    Sell Out's Style From the Dark Side) » et « (TAI remix) » sont deux versions
    d'un même morceau, même quand le descripteur n'est pas reconnu."""
    return normalize_title(re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", titre or ""))


def champ(t, cle):
    """La colonne `cle` d'une ligne (`sqlite3.Row` ou dict), None si absente."""
    try:
        return t[cle]
    except (KeyError, IndexError):
        return None


def _adresse(url: str | None) -> str:
    return (url or "").strip().rstrip("/").lower()


def relies_par_genius(a, b) -> bool:
    """Une relation Genius (`remix_of`, `samples`…) de l'une nomme la PAGE de
    l'autre : Genius sait que ce sont deux pages liées (« ’Til I Collapse
    Freestyle » remix de « Green Lantern (Collapse G-Unit Freestyle) »,
    « For What Demo » qui échantillonne « for what? »)."""
    for x, y in ((a, b), (b, a)):
        cible = _adresse(champ(y, "genius_url"))
        if not cible:
            continue
        try:
            relations = json.loads(champ(x, "relationships") or "[]")
        except ValueError:
            continue
        if any(
            isinstance(r, dict) and _adresse(r.get("url")) == cible
            for r in (relations if isinstance(relations, list) else [])
        ):
            return True
    return False


def textes_de_leurs_pages(a, b) -> bool:
    """Les deux textes sont ceux que leurs PROPRES pages Genius servent (source
    `genius`, pas un héritage `heritage:<id>` posé par notre code) : Genius
    tient deux pages au même texte — doublon de pages (« It must be » / « Must
    be me »), version non nommée ou erreur de Genius ; rien dans nos données ne
    départage, c'est une DÉCISION (2026-11-10, les 7 erreurs de la vague 3)."""
    return all(
        (champ(t, "lyrics_source") or "").lower().startswith("genius") and champ(t, "genius_url")
        for t in (a, b)
    )


def paires_au_meme_texte(ts) -> list[tuple]:
    """Les paires de fiches d'un artiste au MÊME texte (`texte_compare` des
    paroles de référence), hors lignes sœurs et titres d'un même morceau
    (équivalents, même socle, mêmes sans leurs groupes)."""
    groupes = collections.defaultdict(list)
    for t in ts:
        ref = paroles_de_reference(t["lyrics"], t["lyrics_source"])
        if ref and len(ref) > PAROLES_MIN and jugeable(ref):
            groupes[texte_compare(ref)].append(t)
    paires = []
    for g in groupes.values():
        for i, a in enumerate(g):
            for b in g[i + 1 :]:
                if a["genius_id"] and a["genius_id"] == b["genius_id"]:
                    continue
                if (
                    titres_equivalents(a["title"], b["title"])
                    or meme_socle(a["title"], b["title"])
                    or sans_groupes(a["title"]) == sans_groupes(b["title"])
                ):
                    continue
                paires.append((a, b))
    return paires


def juger_textes_identiques(a, b, durees: dict[int, dict]) -> str:
    """Le verdict d'une paire de `paires_au_meme_texte` (règles du 2026-11-02,
    2026-11-09 et 2026-11-10 de la famille d'audit `paroles_identiques`).

    Deux VERSIONS (acapella, démo, `[V1]`) d'un même morceau ont ses paroles :
    expliqué. Une seule version : rien ne dit que c'est la sienne (« Tous Les
    Jours (Remix) » aux paroles de « Fais le vide »). Des durées lues par
    identifiant qui DIFFÈRENT : deux enregistrements, version non nommée. Une
    relation Genius entre les pages explique le texte commun. Deux textes de
    leurs propres pages : décision, au panneau ♊ depuis le 2026-11-11. Reste
    une erreur le texte qu'un héritage a posé."""
    if porte_une_version(a["title"]) and porte_une_version(b["title"]):
        return TEXTE_VERSIONS
    if accord_des_durees(durees.get(a["id"]), durees.get(b["id"])) is False:
        return TEXTE_DUREES
    if relies_par_genius(a, b):
        return TEXTE_GENIUS
    if textes_de_leurs_pages(a, b):
        return TEXTE_PAGES
    return TEXTE_ERREUR


#: Verdicts de `juger_meme_compteur` (None : pas un cas de cette règle).
COMPTEUR_DEUX_PLACES = "deux_places"  # deux places d'un même disque : deux morceaux
COMPTEUR_DUREES = "durees"  # durées par identifiant différentes : deux enregistrements
COMPTEUR_FUSION = "fusion"  # même disque, durées d'accord ou inconnues : panneau ♊


def places_par_fiche(c, ids) -> dict[int, set[tuple]]:
    """`{fiche: {(parution, disque, piste)}}` des places NUMÉROTÉES."""
    out: dict[int, set[tuple]] = collections.defaultdict(set)
    ids = sorted(set(ids))
    for i in range(0, len(ids), 500):
        lot = ids[i : i + 500]
        for r in c.execute(
            "SELECT track_id, release_id, disc_number, track_number FROM release_tracks "
            f"WHERE track_number IS NOT NULL AND track_id IN ({','.join('?' * len(lot))})",
            lot,
        ):
            out[r[0]].add((r[1], r[2] or 1, r[3]))
    return out


def deux_places_d_un_disque(pa: set[tuple], pb: set[tuple]) -> bool:
    """PUR. Les deux fiches sont sur une même parution à deux places
    DIFFÉRENTES : deux morceaux du disque (« Calypso I » n° 6 et « Calypso II »
    n° 15 de *Caravelle*, ISRC et paroles différents — Spotify leur montre le
    même compteur ; règle 3 du 2026-11-11)."""
    return any(ra == r and (da, na) != (d, n) for r, d, n in pb for ra, da, na in pa)


def juger_meme_compteur(a, b, places: dict[int, set], durees: dict[int, dict]) -> str:
    """Deux fiches d'un même disque au même compteur Spotify, sans ID Spotify
    partagé (le cas « même disque » de la famille d'audit `streams_double`) :
    deux places du disque → deux morceaux ; des durées par identifiant qui
    diffèrent → deux enregistrements ; sinon le même enregistrement sous deux
    fiches, décision de fusion au panneau ♊ (« À la vibe et mektoub » / « A la
    vibe & mektoub » de Keny Arkana ; « T’inquiète Pas » / « T'inquiètes pas »
    d'Ol' Kainry, piste 8 de deux éditions d'*Au delà des apparences*)."""
    if deux_places_d_un_disque(places.get(a["id"], set()), places.get(b["id"], set())):
        return COMPTEUR_DEUX_PLACES
    if accord_des_durees(durees.get(a["id"]), durees.get(b["id"])) is False:
        return COMPTEUR_DUREES
    return COMPTEUR_FUSION


def paires_au_meme_compteur(c, ts) -> list[tuple]:
    """Les paires d'un artiste SEULES à porter un compteur Spotify (> 1 000),
    de deux pages (ou une fiche sans page), sur le même disque, aux titres qui
    ne sont pas parents (`compteur_partage` du panneau) et sans ID Spotify
    commun (une donnée fausse, `streams_double` en erreur)."""
    groupes = collections.defaultdict(list)
    for t in ts:
        if (t["spotify_streams"] or 0) > 1000:
            groupes[t["spotify_streams"]].append(t)
    candidates = [
        g
        for g in groupes.values()
        if len(g) == 2
        and g[0]["genius_id"] != g[1]["genius_id"]
        and meme_album(g[0]["album"], g[1]["album"])
        and not titres_parents(g[0]["title"], g[1]["title"])
    ]
    if not candidates:
        return []
    ids = [t["id"] for g in candidates for t in g]
    spotify = collections.defaultdict(set)
    for i in range(0, len(ids), 500):
        lot = ids[i : i + 500]
        for r in c.execute(
            "SELECT track_id, spotify_id FROM track_spotify_ids "
            f"WHERE track_id IN ({','.join('?' * len(lot))})",
            lot,
        ):
            spotify[r[0]].add(r[1])
    paires = []
    for a, b in (sorted(g, key=lambda t: t["id"]) for g in candidates):
        sa = spotify[a["id"]] | ({a["spotify_id"]} if a["spotify_id"] else set())
        sb = spotify[b["id"]] | ({b["spotify_id"]} if b["spotify_id"] else set())
        if not sa & sb:
            paires.append((a, b))
    return paires


# ── Règle 3 (décision utilisateur 2026-11-22) : deux pages, un enregistrement ─
#
# Deux pages Genius (ou une page et une fiche sans page) aux titres liés — l'un
# contient l'autre, ou en est le sigle (`titre_contenu_ou_sigle`), ou les deux
# remixent le même original que Genius désigne, le remixeur que l'un nomme étant
# crédité par l'autre — que les autres témoins ne démentent pas : durées
# indépendantes à ± 2 s, artistes (principal et invités) d'une page tous sur
# l'autre, aucun rôle tenu par une personne différente (un crédit peut MANQUER
# d'un côté), paroles Genius à ≥ 90 % quand les deux en ont. Kanye « Out The
# Game » / Consequence « Getting Out the Game », Booba « DCR (Dolce Camara
# Remix) » / « Dolce Camara (Snight B Remix) ». Une PROPOSITION du panneau ♊ :
# fusion ou édition, à l'humain.

#: Rôles qui ne désignent pas qui a fait l'enregistrement : jamais une
#: contradiction (le label de distribution, le fourre-tout « Other ») ; les
#: invités sont jugés avec les artistes.
ROLES_HORS_JUGEMENT = frozenset({"label", "other", "featured artist", "copyright", "publisher"})
#: Sources de durée indépendantes pour la règle 3 : les catalogues lus par
#: identifiant, et la vidéo de la page lue par son ID.
DUREES_DEUX_PAGES = (*TEMOINS_DE_L_AUDIO, "youtube_video")
#: Au-delà, un mot ou un original trop partagé fabriquerait des paires sans fin.
PORTEURS_MAX = 40


def _remix_of(relations: str | None) -> set[str]:
    try:
        rels = json.loads(relations or "[]")
    except (TypeError, ValueError):
        return set()
    if not isinstance(rels, list):
        return set()
    return {
        str(r.get("url") or "").strip().rstrip("/").lower()
        for r in rels
        if isinstance(r, dict) and r.get("type") == "remix_of" and r.get("url")
    } - {""}


def resume_de_fiche(
    t, credits: dict[str, set], durees: dict[str, int], identifiants: dict[str, set]
) -> dict:
    """La fiche telle que la règle 3 la juge (`t` : ligne `tracks` + `artiste`)."""
    from src.utils.title_matching import normalize_name

    principal = normalize_name(t["primary_artist_name"] or t["artiste"] or "")
    invites = credits.get("featured artist", set())
    return {
        "id": t["id"],
        "title": t["title"],
        "genius_id": t["genius_id"],
        "artistes": {principal, *invites} - {""},
        "credits": credits,
        "durees": durees,
        "remix_of": _remix_of(t["relationships"]),
        "paroles": paroles_jugeables(t),
        "identifiants": identifiants,
    }


def _remixeur_credite(a: dict, b: dict) -> bool:
    """Le remixeur que nomme le titre de l'un est-il crédité par l'autre ?"""
    from src.utils.title_matching import normalize_name
    from src.utils.version_descriptors import remixeur_du_titre

    for x, y in ((a, b), (b, a)):
        nom = remixeur_du_titre(x["title"])
        if nom and any(normalize_name(nom) in noms for noms in y["credits"].values()):
            return True
    return False


def credits_contradictoires(ca: dict[str, set], cb: dict[str, set]) -> str | None:
    """PUR. Le premier rôle que les deux fiches créditent à des personnes
    différentes (aucune liste incluse dans l'autre), ou None."""
    for role in sorted(set(ca) & set(cb) - ROLES_HORS_JUGEMENT):
        if ca[role] and cb[role] and not (ca[role] <= cb[role] or cb[role] <= ca[role]):
            return role
    return None


def juger_deux_pages(a: dict, b: dict) -> str | None:
    """PUR. Règle 3 : le motif qui propose la paire (`resume_de_fiche`), ou
    None. Jamais deux lignes sœurs ; au moins une page Genius."""
    from src.utils.version_descriptors import (
        meme_titre_de_base,
        porte_une_version,
        rendition_instrumentale,
        titre_contenu_ou_sigle,
    )
    from src.utils.version_heritage import famille_de

    if a["genius_id"] and a["genius_id"] == b["genius_id"]:
        return None
    if not (a["genius_id"] or b["genius_id"]):
        return None
    ta, tb = a["title"], b["title"]
    if (
        famille_de(ta) != famille_de(tb)
        or porte_une_version(ta) != porte_une_version(tb)
        or rendition_instrumentale(ta) != rendition_instrumentale(tb)
        # Les autres familles du juge des titres : parties, éditions de
        # diffusion, titres joints (`rapproches_par_le_juge`), et la page
        # contre la fiche sans page au même titre de base (🪞).
        or rapproches_par_le_juge(ta, tb)
        or meme_titre_de_base(ta, tb)
    ):
        return None
    ia, ib = a["identifiants"], b["identifiants"]
    if identifiants_communs(ia, ib):
        return None  # un identifiant commun : `id_partage` et les autres branches
    if ia.get("isrc") and ib.get("isrc"):
        return None  # deux ISRC propres : deux enregistrements (*92.2012*)
    # Le même original remixé ne prouve rien entre deux PAGES (deux mixes
    # d'E-Smoove sur « I Want You ») : seulement pour la fiche sans page.
    par_le_remix = (
        not (a["genius_id"] and b["genius_id"])
        and bool(a["remix_of"] & b["remix_of"])
        and _remixeur_credite(a, b)
    )
    if not (par_le_remix or titre_contenu_ou_sigle(a["title"], b["title"])):
        return None
    va, vb = set(a["durees"].values()), set(b["durees"].values())
    if va and vb:
        ecart = min(abs(x - y) for x in va for y in vb)
        if ecart > MEME_FICHIER_S:
            return None
        duree = f"durées à {ecart} s"
    elif par_le_remix:
        duree = "durée d'un seul côté"
    else:
        return None
    if not (a["artistes"] <= b["artistes"] or b["artistes"] <= a["artistes"]):
        return None
    if credits_contradictoires(a["credits"], b["credits"]):
        return None
    paroles = None
    if a["paroles"] and b["paroles"]:
        paroles = recouvrement_bigrammes(a["paroles"], b["paroles"])
        if paroles is None or paroles < PAROLES_MEME_ENREGISTREMENT:
            return None
    lien = "même original remixé, remixeur crédité" if par_le_remix else "titres liés"
    return ", ".join(
        [lien, duree, "artistes et crédits compatibles"]
        + ([f"paroles à {paroles:.0%}"] if paroles is not None else [])
    )


def paires_deux_pages(ts) -> list[tuple]:
    """Les paires candidates de la règle 3 parmi les fiches d'un artiste : les
    deux premiers mots d'un titre à la suite dans l'autre, un sigle, ou un même
    original remixé (`_remix_of`). Fiche d'identifiant le plus bas d'abord."""
    from src.utils.version_descriptors import mots_de_titre

    mots = {t["id"]: mots_de_titre(t["title"]) for t in ts}
    par_bigramme = collections.defaultdict(set)
    par_sigle = collections.defaultdict(set)
    par_original = collections.defaultdict(set)
    for t in ts:
        m = mots[t["id"]]
        for i in range(len(m) - 1):
            par_bigramme[m[i], m[i + 1]].add(t["id"])
        if len(m) >= 2:
            par_sigle["".join(x[0] for x in m)].add(t["id"])
        for url in _remix_of(t["relationships"]):
            par_original[url].add(t["id"])
    paires = set()
    for t in ts:
        m = mots[t["id"]]
        porteurs = set()
        if len(m) >= 2:
            porteurs |= par_bigramme.get((m[0], m[1]), set())
        if len(m) == 1:
            porteurs |= par_sigle.get(m[0], set())
        if len(porteurs) <= PORTEURS_MAX:
            paires |= {frozenset((t["id"], o)) for o in porteurs if o != t["id"]}
    for porteurs in par_original.values():
        if 1 < len(porteurs) <= PORTEURS_MAX:
            p = sorted(porteurs)
            paires |= {frozenset((x, y)) for i, x in enumerate(p) for y in p[i + 1 :]}
    fiche = {t["id"]: t for t in ts}
    return [tuple(fiche[i] for i in sorted(p)) for p in paires]


def credits_par_fiche(c, ids) -> dict[int, dict[str, set]]:
    """`{fiche: {rôle en minuscules: {nom normalisé}}}`."""
    from src.utils.title_matching import normalize_name

    out: dict[int, dict[str, set]] = collections.defaultdict(lambda: collections.defaultdict(set))
    ids = list(ids)
    for i in range(0, len(ids), 500):
        lot = ids[i : i + 500]
        for r in c.execute(
            "SELECT track_id, name, role FROM credits "
            f"WHERE track_id IN ({','.join('?' * len(lot))})",
            lot,
        ):
            if r[1] and r[2]:
                out[r[0]][str(r[2]).strip().lower()].add(normalize_name(r[1]))
    return out


def durees_deux_pages(c, ids) -> dict[int, dict[str, int]]:
    """Les durées de `DUREES_DEUX_PAGES` par fiche."""
    out: dict[int, dict[str, int]] = collections.defaultdict(dict)
    ids = list(ids)
    sources = ",".join("?" * len(DUREES_DEUX_PAGES))
    for i in range(0, len(ids), 500):
        lot = ids[i : i + 500]
        for r in c.execute(
            "SELECT track_id, source, value FROM observations WHERE field = 'duration' "
            f"AND source IN ({sources}) AND track_id IN ({','.join('?' * len(lot))})",
            (*DUREES_DEUX_PAGES, *lot),
        ):
            try:
                out[r[0]][r[1]] = int(float(r[2]))
            except (TypeError, ValueError):
                continue
    return out


def deux_pages_a_proposer(c, par: dict, deja: set, ids: Identifiants) -> dict[int, dict]:
    """`{fiche: {"autre", "deux_pages": motif}}` de la règle 3, sur les fiches
    `par` artiste ; une paire déjà jugée par un humain (`deja`) n'en est pas."""
    candidates = [p for ts in par.values() for p in paires_deux_pages(ts)]
    jugees = {t["id"] for p in candidates for t in p}
    credits, durees = credits_par_fiche(c, jugees), durees_deux_pages(c, jugees)
    resumes: dict[int, dict] = {}
    out: dict[int, dict] = {}
    for a, b in sorted(candidates, key=lambda p: (p[0]["id"], p[1]["id"])):
        if frozenset((a["id"], b["id"])) in deja:
            continue
        for t in (a, b):
            if t["id"] not in resumes:
                resumes[t["id"]] = resume_de_fiche(
                    t, dict(credits.get(t["id"], {})), durees.get(t["id"], {}), ids.de(t["id"])
                )
        motif = juger_deux_pages(resumes[a["id"]], resumes[b["id"]])
        if motif:
            out.setdefault(a["id"], {"autre": b["id"], "deux_pages": motif})
    return out
