"""Deux profils Genius d'une MÊME personne (2026-12-18).

Depuis e74, chaque crédit porte l'ID Genius de sa personne, et deux ID
différents ne se fondent jamais (`credit_normalize.ids_genius`). Or Genius a des
doublons : « Leoh » / « Leoh (FRA) », « Wolf » / « Wolf (Producer) », « Loko » /
« Loko (Producer) », « Gash (FRA) » / « Gash (Producer) » — une personne, deux
pages, que le studio dessinait en deux cercles. Inversement « SLOAN (Producer) »
(Eric Sloan Jr.) et « Sloan » (un groupe canadien) sont deux personnes.

Le juge (`juger_paire`, décision utilisateur 2026-12-18) :

1. condition NÉCESSAIRE : les deux ID ne sont jamais crédités sur une même
   page — sinon deux personnes ;
2. preuve FORTE, suffisante seule : un même compte Instagram, Twitter ou
   Facebook, ou le nom de l'un parmi les autres noms (`alternate_names`) de
   l'autre ;
3. preuve CONTRAIRE : chacun a ses comptes, aucun en commun — deux personnes ;
4. preuve de CONTEXTE : la même famille de rôle et un artiste principal en
   commun, ou deux artistes reliés par une formation en base ; un profil vide
   (ni photo, ni compte, ni description) est un indice de plus, jamais une
   preuve seule ;
5. le reste est INDÉCIDABLE : au panneau, avec son contexte.

Les décisions — de la règle comme de l'humain — vivent dans un fichier
VERSIONNÉ, `data/corrections/profils_genius.json`, une entrée par paire :

    {"paires": [
        {"ids": [6667, 4639834], "verdict": "meme", "origine": "regle:contexte",
         "noms": ["Loko", "Loko (Producer)"], "decide_le": "2026-12-18", "motif": "…"}
    ]}

`verdict` : `meme` (une personne) ou `deux` (deux personnes, gardé pour que le
panneau ne la repose pas). `origine` : `humain`, ou `regle:<preuve>` — une
décision humaine n'est jamais remplacée par une règle. Les ID d'une même
personne se ramènent au plus PETIT (`canonique`), lu par les juges des crédits.
Écriture atomique ; un fichier illisible n'est jamais réécrit et ne décide rien.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from src.config import DATA_DIR
from src.utils.fichiers_json import MemoireIllisible, ecrire_atomique, lire_memoire

FICHIER = Path(DATA_DIR) / "corrections" / "profils_genius.json"

MEME, DEUX, INDECIDABLE = "meme", "deux", "indecidable"
HUMAIN = "humain"

#: Familles de rôle : deux profils d'une même personne y font le même métier.
FAMILLES_DE_ROLE = {
    "production": {
        "Producer",
        "Co-Producer",
        "Additional Production",
        "Executive Producer",
        "Programmer",
        "Composer",
    },
    "ingenierie": {
        "Mixing Engineer",
        "Recording Engineer",
        "Mastering Engineer",
        "Engineer",
        "Assistant Mixing Engineer",
        "Assistant Recording Engineer",
        "Assistant Mastering Engineer",
        "Additional Engineering",
    },
    "ecriture": {"Writer", "Lyricist", "Songwriter"},
    "voix": {"Featured Artist", "Vocals", "Additional Vocals", "Background Vocals"},
}


def famille_de_role(role: str) -> str:
    """La famille d'un rôle (`CreditRole.value`) ; un autre rôle est sa propre famille."""
    return next((f for f, roles in FAMILLES_DE_ROLE.items() if role in roles), role)


# ── Le juge ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Profil:
    """Ce que `GET /artists/{id}` dit d'une personne."""

    id: int
    nom: str
    autres_noms: tuple[str, ...] = ()
    comptes: frozenset[tuple[str, str]] = frozenset()
    a_une_photo: bool = False
    a_une_description: bool = False

    @property
    def vide(self) -> bool:
        return not self.comptes and not self.a_une_photo and not self.a_une_description


def profil_de(artiste: dict) -> Profil:
    """Un `Profil` depuis la clé `artist` d'une réponse `GET /artists/{id}`."""
    comptes = frozenset(
        (reseau, valeur.strip().lstrip("@").casefold())
        for reseau in ("instagram", "twitter", "facebook")
        if (valeur := artiste.get(f"{reseau}_name")) and isinstance(valeur, str) and valeur.strip()
    )
    image = artiste.get("image_url") or ""
    description = (artiste.get("description") or {}).get("plain") or ""
    return Profil(
        id=int(artiste["id"]),
        nom=artiste.get("name") or "",
        autres_noms=tuple(n for n in artiste.get("alternate_names") or [] if n),
        comptes=comptes,
        # Genius sert une image générique aux profils sans photo.
        a_une_photo=bool(image) and "default_avatar" not in image,
        a_une_description=bool(description.strip()) and description.strip() != "?",
    )


@dataclass(frozen=True)
class Contexte:
    """Ce que la base dit de la paire (`contexte_de_la_base`)."""

    meme_page: bool = False
    familles_communes: frozenset[str] = frozenset()
    principaux_communs: frozenset[str] = frozenset()
    #: Une formation en base relie un artiste principal de l'un à un de l'autre.
    formation: str | None = None


@dataclass(frozen=True)
class Verdict:
    verdict: str
    preuve: str
    motif: str
    indices: tuple[str, ...] = field(default=())


def _cle_nom(nom: str) -> str:
    from src.utils.credit_normalize import cle_de_lettres

    return cle_de_lettres(nom)


def _cite_le_nom(a: Profil, b: Profil) -> bool:
    """Le nom COMPLET de `b`, suffixe compris, est un autre nom de `a`. Le nom
    nu ne prouve rien : « Proof (FRA) » donne « Proof » parmi ses autres noms,
    qui est aussi le nom du Proof de D12 (mesuré le 2026-12-18)."""
    from src.utils.credit_normalize import display_name

    nom = b.nom.strip()
    if not nom or display_name(nom) == nom:
        return False
    return nom.casefold() in {n.strip().casefold() for n in a.autres_noms}


def _region(nom: str) -> str | None:
    from src.utils.credit_normalize import _region as region

    return region(nom)


def juger_paire(a: Profil, b: Profil, ctx: Contexte) -> Verdict:
    """MEME, DEUX ou INDECIDABLE, avec la preuve qui tranche (PUR)."""
    if ctx.meme_page:
        return Verdict(DEUX, "meme_page", "crédités tous deux sur une même page")
    communs = a.comptes & b.comptes
    if communs:
        reseau, compte = sorted(communs)[0]
        return Verdict(MEME, "compte", f"même compte {reseau} « {compte} »")
    if _cite_le_nom(a, b) or _cite_le_nom(b, a):
        return Verdict(MEME, "autre_nom", "le nom de l'un est un autre nom de l'autre")
    ra, rb = _region(a.nom), _region(b.nom)
    if ra and rb and ra != rb:
        # Même règle que les graphies : « M.A.T (FRA) » / « M.A.T. (USA) » sont deux.
        return Verdict(DEUX, "suffixes", f"suffixes Genius différents : {ra} / {rb}")
    if a.comptes and b.comptes:
        return Verdict(
            DEUX,
            "comptes",
            "comptes différents : "
            + " / ".join(", ".join(f"{r} {c}" for r, c in sorted(p.comptes)) for p in (a, b)),
        )
    indices = tuple(f"profil vide : {p.nom} ({p.id})" for p in (a, b) if p.vide)
    if ctx.familles_communes and (ctx.principaux_communs or ctx.formation):
        lien = (
            f"artiste principal commun : {', '.join(sorted(ctx.principaux_communs))}"
            if ctx.principaux_communs
            else f"formation en base : {ctx.formation}"
        )
        return Verdict(
            MEME,
            "contexte",
            f"même rôle ({', '.join(sorted(ctx.familles_communes))}), {lien}",
            indices,
        )
    return Verdict(INDECIDABLE, "", "aucune preuve ne tranche", indices)


# ── Le contexte de la base ───────────────────────────────────────────────────


def contexte_de_la_base(conn, a: int, b: int) -> Contexte:
    """Le contexte d'une paire, lu dans la base (connexion `sqlite3` en lecture,
    `row_factory` quelconque)."""
    lignes = conn.execute(
        "SELECT c.genius_artist_id AS gid, c.role AS role, t.genius_id AS page, "
        "ar.name AS proprietaire, COALESCE(t.primary_artist_name, ar.name) AS principal "
        "FROM credits c JOIN tracks t ON t.id = c.track_id "
        "JOIN artists ar ON ar.id = t.artist_id "
        "WHERE c.genius_artist_id IN (?, ?)",
        (a, b),
    ).fetchall()
    pages: dict[int, set] = {a: set(), b: set()}
    familles: dict[int, set] = {a: set(), b: set()}
    principaux: dict[int, set] = {a: set(), b: set()}
    artistes: dict[int, set] = {a: set(), b: set()}
    for gid, role, page, proprietaire, principal in lignes:
        if page:
            pages[gid].add(page)
        familles[gid].add(famille_de_role(role))
        if principal:
            principaux[gid].add(principal)
        artistes[gid].add(proprietaire)
    formation = _formation_qui_relie(conn, principaux[a] | artistes[a], principaux[b] | artistes[b])
    return Contexte(
        meme_page=bool(pages[a] & pages[b]),
        familles_communes=frozenset(familles[a] & familles[b]),
        principaux_communs=frozenset(principaux[a] & principaux[b]),
        formation=formation,
    )


def _formation_qui_relie(conn, noms_a: set, noms_b: set) -> str | None:
    """Une formation confirmée en base entre un nom de chaque côté (artiste
    principal ou artiste de la fiche) : le membre et sa formation (« Souffrance »
    / « L'uZine »), ou deux membres d'une même formation."""
    from src.utils.credit_normalize import identity_key

    if not noms_a or not noms_b:
        return None
    formations: dict[str, set[str]] = {}
    graphie: dict[str, str] = {}
    for membre, formation in conn.execute(
        "SELECT a.name, r.related_name FROM artist_relations r "
        "JOIN artists a ON a.id = r.artist_id "
        "WHERE r.kind = 'member_of' AND r.status = 'confirmed' AND r.related_name IS NOT NULL"
    ).fetchall():
        km, kf = identity_key(membre), identity_key(formation)
        formations.setdefault(km, set()).add(kf)
        graphie[kf] = formation
        graphie[km] = membre
    cles_a = {identity_key(n) for n in noms_a} - {""}
    cles_b = {identity_key(n) for n in noms_b} - {""}
    for x in sorted(cles_a):
        for y in sorted(cles_b):
            if x == y:
                continue
            if y in formations.get(x, ()) or x in formations.get(y, ()):
                return f"{graphie.get(x, x)} / {graphie.get(y, y)}"
            commun = formations.get(x, set()) & formations.get(y, set())
            if commun:
                return graphie.get(min(commun), min(commun))
    return None


# ── Les décisions ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Decision:
    ids: tuple[int, int]
    verdict: str
    origine: str
    noms: tuple[str, ...] = ()
    decide_le: str | None = None
    motif: str | None = None

    def to_dict(self) -> dict:
        return {
            "ids": list(self.ids),
            "verdict": self.verdict,
            "origine": self.origine,
            "noms": list(self.noms),
            "decide_le": self.decide_le,
            "motif": self.motif,
        }


def _paire(a: int, b: int) -> tuple[int, int]:
    return (min(int(a), int(b)), max(int(a), int(b)))


def _depuis_dict(d: dict) -> Decision:
    ids = d.get("ids") or []
    if len(ids) != 2 or int(ids[0]) == int(ids[1]) or d.get("verdict") not in (MEME, DEUX):
        raise MemoireIllisible(f"décision de profils invalide : {d!r}")
    return Decision(
        ids=_paire(*ids),
        verdict=d["verdict"],
        origine=d.get("origine") or HUMAIN,
        noms=tuple(d.get("noms") or ()),
        decide_le=d.get("decide_le"),
        motif=d.get("motif"),
    )


def lire(chemin: Path | None = None) -> tuple[Decision, ...]:
    """Les décisions du fichier ; `()` s'il n'existe pas ; `MemoireIllisible`
    s'il ne se relit pas."""
    donnees = lire_memoire(chemin or FICHIER)
    return tuple(_depuis_dict(d) for d in donnees.get("paires", []))


def ecrire(decisions, chemin: Path | None = None) -> None:
    """Réécrit le fichier (atomique), une entrée par paire, triées. Refuse
    d'écraser un fichier illisible (`lire` lève avant)."""
    chemin = chemin or FICHIER
    lire(chemin)
    par_paire = {d.ids: d for d in decisions}
    ecrire_atomique(
        chemin,
        {"paires": [par_paire[k].to_dict() for k in sorted(par_paire)]},
        fin="\n",
    )
    recharger()


def decider(
    a: int,
    b: int,
    verdict: str,
    *,
    origine: str = HUMAIN,
    noms=(),
    motif: str | None = None,
    chemin: Path | None = None,
) -> Decision | None:
    """Pose la décision de la paire et l'écrit. Une règle ne remplace jamais une
    décision humaine : rend alors None sans rien écrire."""
    chemin = chemin or FICHIER
    decisions = {d.ids: d for d in lire(chemin)}
    cle = _paire(a, b)
    deja = decisions.get(cle)
    if deja and deja.origine == HUMAIN and origine != HUMAIN:
        return None
    decisions[cle] = Decision(
        ids=cle,
        verdict=verdict,
        origine=origine,
        noms=tuple(noms),
        decide_le=date.today().isoformat(),
        motif=motif,
    )
    ecrire(decisions.values(), chemin)
    return decisions[cle]


def oublier(a: int, b: int, chemin: Path | None = None) -> bool:
    """Retire la décision de la paire (« Rétablir »)."""
    chemin = chemin or FICHIER
    decisions = {d.ids: d for d in lire(chemin)}
    if decisions.pop(_paire(a, b), None) is None:
        return False
    ecrire(decisions.values(), chemin)
    return True


_cache: tuple[Decision, ...] | None = None
_chemin_lu: Path | None = None
_canon: dict[int, int] = {}


def recharger() -> None:
    global _cache, _chemin_lu
    _cache, _chemin_lu = None, None
    _canon.clear()


def decisions() -> tuple[Decision, ...]:
    """Les décisions, lues une fois par processus ; un fichier illisible ne
    décide rien (journal en ERREUR)."""
    global _cache, _chemin_lu
    if _cache is None or _chemin_lu != FICHIER:
        try:
            _cache = lire(FICHIER)
        except MemoireIllisible as e:
            from src.utils.logger import get_logger

            get_logger(__name__).error(f"Profils Genius ignorés : {e}")
            _cache = ()
        _canon.clear()
        parent: dict[int, int] = {}

        def racine(x: int) -> int:
            while parent.get(x, x) != x:
                x = parent[x]
            return x

        for d in _cache:
            if d.verdict == MEME:
                ra, rb = racine(d.ids[0]), racine(d.ids[1])
                if ra != rb:
                    parent[max(ra, rb)] = min(ra, rb)
        for x in parent:
            _canon[x] = racine(x)
        _chemin_lu = FICHIER
    return _cache


def canonique(gid: int | None) -> int | None:
    """L'ID qui représente la personne : le plus petit des ID qu'une décision
    `meme` réunit ; l'ID lui-même sinon."""
    if not gid:
        return gid
    decisions()
    return _canon.get(int(gid), int(gid))


def decision_de(a: int, b: int) -> Decision | None:
    """La décision posée pour la paire, s'il y en a une."""
    cle = _paire(a, b)
    return next((d for d in decisions() if d.ids == cle), None)


# ── Paires candidates et profils lus ─────────────────────────────────────────


def requete_du_profil(gid: int) -> str:
    """La requête `GET /artists/{id}` telle que la session Genius la garde au brut."""
    return f"https://api.genius.com/artists/{int(gid)}?text_format=plain"


def profil_au_brut(gid: int, chemin_brut=None) -> Profil | None:
    """Le profil de la DERNIÈRE lecture gardée au brut, None s'il n'y est pas."""
    import json

    from src.persistence import brut

    for corps in reversed(brut.corps_gardes("genius_api", requete_du_profil(gid), chemin_brut)):
        try:
            artiste = (json.loads(corps).get("response") or {}).get("artist")
        except (ValueError, AttributeError):
            continue
        if isinstance(artiste, dict) and artiste.get("id"):
            return profil_de(artiste)
    return None


def paires_candidates(conn, artist_id: int | None = None) -> list[tuple[int, int, tuple[str, str]]]:
    """`[(a, b, (nom de a, nom de b))]` : deux ID Genius de personne sous une
    même `identity_key` (le nom affiché les confond), sur les fiches de
    `artist_id` (toute la base sans lui), qu'aucune décision ne réunit déjà ni
    ne tranche. Triées."""
    import itertools

    from src.utils.credit_normalize import identity_key

    sql = (
        "SELECT c.name, c.genius_artist_id FROM credits c JOIN tracks t ON t.id = c.track_id "
        "WHERE c.genius_artist_id IS NOT NULL"
    )
    params: tuple = ()
    if artist_id is not None:
        sql += " AND t.artist_id = ?"
        params = (artist_id,)
    par_cle: dict[str, dict[int, str]] = {}
    for nom, gid in conn.execute(sql, params).fetchall():
        cle = identity_key(nom)
        if cle:
            par_cle.setdefault(cle, {}).setdefault(canonique(gid), nom)
    paires = []
    for ids in par_cle.values():
        for a, b in itertools.combinations(sorted(ids), 2):
            if decision_de(a, b) is None:
                paires.append((a, b, (ids[a], ids[b])))
    return sorted(set(paires))


def juger_en_base(conn, a: int, b: int, profils: dict) -> Verdict:
    """Le verdict d'une paire : profils donnés (`{id: Profil | None}`), contexte
    lu en base. Un profil non lu : INDÉCIDABLE « profil non lu »."""
    ctx = contexte_de_la_base(conn, a, b)
    if ctx.meme_page:
        return juger_paire(Profil(a, ""), Profil(b, ""), ctx)
    pa, pb = profils.get(a), profils.get(b)
    if pa is None or pb is None:
        return Verdict(INDECIDABLE, "profil_non_lu", "profil Genius non lu (au brut)")
    return juger_paire(pa, pb, ctx)


def paires_a_trancher(db_path, artist_id: int, chemin_brut=None) -> list[dict]:
    """Pour le panneau « À trancher » : les paires de l'artiste que le juge ne
    tranche pas, avec leur contexte. Profils lus au BRUT seulement (aucun
    appel réseau) ; un profil absent fait un cas « à faire par un run »
    (`scripts/reunir_profils_genius.py --relire`). Les paires qu'une règle
    tranche n'y sont pas : le script les décide."""
    import sqlite3
    from contextlib import closing

    rendus = []
    with closing(sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)) as conn:
        for a, b, noms in paires_candidates(conn, artist_id):
            profils = {g: profil_au_brut(g, chemin_brut) for g in (a, b)}
            v = juger_en_base(conn, a, b, profils)
            if v.verdict != INDECIDABLE:
                continue
            ctx = contexte_de_la_base(conn, a, b)
            contexte = [
                f"rôles communs : {', '.join(sorted(ctx.familles_communes)) or 'aucun'}",
                f"principaux communs : {', '.join(sorted(ctx.principaux_communs)) or 'aucun'}",
            ]
            if ctx.formation:
                contexte.append(f"formation : {ctx.formation}")
            rendus.append(
                {
                    "ids": [a, b],
                    "noms": list(noms),
                    "motif": " ; ".join([v.motif, *contexte, *v.indices]),
                    "profil_non_lu": v.preuve == "profil_non_lu",
                }
            )
    return rendus
