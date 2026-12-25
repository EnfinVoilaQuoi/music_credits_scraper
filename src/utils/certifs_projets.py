"""Les certifs d'ALBUM portées par le PROJET (e72, décisions utilisateur 2026-12-07/08).

Avant : chaque fiche cherchait les certifs d'album sous `track.album`, le champ
Genius. Une démo ou un inédit rangé sous l'album en héritait, et un single rangé
sous l'album rendait son projet « certifié » (étude du 2026-12-07 sur copie :
1 280 projets certifiés, 458 à bon droit). Désormais la certif se rapproche du
PROJET (ses éditions = `releases.projet_id`), puis chaque fiche hérite de celles
des projets qui la contiennent. `tracks.album_certifications` en devient la
COPIE, posée par ce seul écrivain ; ses lecteurs (GUI, studio, audit) ne
changent pas.

Règles (« v4 », validées le 2026-12-07) :

1. **Titre** : le titre de la certif contre le nom de chaque ÉDITION et le titre
   du projet, par `titres_equivalents`, `meme_disque_edition` ou l'égalité
   normalisée — jamais `meme_disque` ni le repli « contient », trop larges
   (« Song Machine » prenait *Season One – Strange Timez*). Le titre de la certif
   se lit aussi sans le préfixe « X PRESENTS - » (*Life in 1472*) ni la formule
   de bande originale (« MUSIC FROM AND INSPIRED BY THE MOTION PICTURE 8 MILE »,
   *Black Panther*) — décisions du 2026-12-08.
2. **Le disque de l'artiste** : une édition en `scope='own'`, ou dont le crédit
   est signé par l'artiste, un alias ou un groupe (`participation._signe`), hors
   compilation « X Presents ». Les noms acceptés en tête de la certif sont alors
   ceux de l'artiste et les signataires de ces crédits (« CASSEURS FLOWTERS »).
3. **Preuve par la certif** : une certif SIGNÉE par l'artiste, au titre d'une
   édition du projet, prouve le disque même en apparition au crédit vide
   (*Mauvais œil* chez Booba).
4. **Hôte** : un projet d'apparition sans certif à l'artiste porte celles de
   l'HÔTE (crédit de l'édition, à défaut l'artiste de l'album Genius, à défaut
   le principal des fiches), marquées `hote` : seule une fiche PROD les lit.
5. **Gardes** (2026-12-08, « G1 + G3 ») : un projet de nature single ou EP ne
   garde pas une certif qu'un projet de nature album de l'artiste porte (G1) ;
   un projet dont TOUTES les fiches sont sur un plus grand projet portant la
   même certif la lui laisse (G3 — aucune fiche n'y perd).

Une fiche hérite des certifs de TOUS les projets qui la contiennent, best-of
compris (décision du 2026-12-07) ; une page d'alias prend les disques de
l'artiste principal par la preuve de la certif (même décision).
"""

from __future__ import annotations

import functools
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import text

from src.models.certification import Certification
from src.utils.logger import get_logger

logger = get_logger(__name__)

#: Crédits d'organisme qui ne nomment personne.
INCONNUS = frozenset(
    {"various artists", "multi interpretes", "multi-interpretes", "artistes divers"}
)

#: « JERMAINE DUPRI PRESENTS - LIFE IN 1472 » → « LIFE IN 1472 ».
_PRESENTE = re.compile(r"^\s*.+?\s+pr[eé]sente?s?\s*[-–:]\s*", re.IGNORECASE)
#: « CAM'RON PRESENTS THE DIPLOMATS » → [« CAM'RON », « THE DIPLOMATS »].
_PRESENTES_DU_CREDIT = re.compile(r"\s+pr[eé]sente?s?\s+", re.IGNORECASE)
#: « MUSIC FROM AND INSPIRED BY THE MOTION PICTURE 8 MILE » → « 8 MILE ».
_FORMULE_BO = re.compile(
    r"\b(?:music|songs)\s+from\s+and\s+inspired\s+by"
    r"(?:\s+the)?(?:\s+(?:original\s+)?(?:motion\s+picture|film|movie))?\b",
    re.IGNORECASE,
)


def titres_de_la_certif(titre: str | None) -> list[str]:
    """PUR. Le titre de la certif, puis ses lectures sans préfixe « X Presents - »
    ni formule de bande originale (dans cet ordre, sans doublon ni vide)."""
    vus: list[str] = []
    for t in (
        titre,
        _PRESENTE.sub("", titre or ""),
        _FORMULE_BO.sub(" ", titre or ""),
        _FORMULE_BO.sub(" ", _PRESENTE.sub("", titre or "")),
    ):
        t = re.sub(r"\s+", " ", (t or "").strip(" -–:"))
        if t and t not in vus:
            vus.append(t)
    return vus


def meme_titre(norm, nom_du_disque: str | None, titre_certif: str | None) -> bool:
    """Le titre de la certif désigne-t-il ce nom d'édition ou de projet ?"""
    from src.utils.version_descriptors import meme_disque_edition, titres_equivalents

    if not nom_du_disque:
        return False
    for t in titres_de_la_certif(titre_certif):
        if titres_equivalents(nom_du_disque, t) or meme_disque_edition(nom_du_disque, t):
            return True
        if norm(nom_du_disque) == norm(t):
            return True
    return False


@dataclass(frozen=True)
class EditionDuProjet:
    release_id: int
    projet_id: int
    titre: str
    credit: str | None
    scope: str
    #: Qui signe le disque quand le crédit manque (album Genius, principal).
    hote: str | None = None
    #: Sa sortie (« 2020-04-10 », « 2020 »), telle que la base la porte.
    sortie: str | None = None


@dataclass
class DonneesArtiste:
    """Ce que la pose lit de la base pour un artiste."""

    nom: str
    alias: tuple[str, ...] = ()
    groupes: tuple[str, ...] = ()
    formations: tuple[str, ...] = ()
    editions: list[EditionDuProjet] = field(default_factory=list)
    titres: dict[int, str] = field(default_factory=dict)
    natures: dict[int, str | None] = field(default_factory=dict)
    pistes: dict[int, set[int]] = field(default_factory=dict)

    @property
    def signeurs(self) -> list[str]:
        return [self.nom, *self.alias, *(g for g in self.groupes if g not in self.alias)]

    @property
    def formations_hors_groupes(self) -> list[str]:
        return [f for f in self.formations if f not in self.groupes]


def cle(entree: dict) -> tuple:
    """La clé d'une certif : organisme, titre, niveau, date."""
    return (
        entree.get("body") or "",
        entree.get("title") or "",
        entree.get("certification") or "",
        str(entree.get("certification_date") or "")[:10],
    )


def _index_des_tetes(matcher) -> dict[str, list]:
    """Les lignes d'ALBUM du magasin, par nom normalisé en tête du crédit (mémoïsé
    sur le matcher : le magasin est immuable pendant sa vie)."""
    index = getattr(matcher, "_index_tetes_album", None)
    if index is not None:
        return index
    from src.utils.certification_enricher import _tete_du_credit, interpretes_en_tete
    from src.utils.participation import _SEPARATEURS_DU_CREDIT

    index = defaultdict(list)
    df = matcher.df
    if not df.empty:
        album = df[df["cat"] == "album"]
        for i, credit in zip(album.index, album["artist_name"], strict=True):
            tete = _tete_du_credit(credit)
            noms = {matcher._norm(n) for n in interpretes_en_tete(credit)}
            noms.add(matcher._norm(tete))
            noms |= {matcher._norm(n) for n in _SEPARATEURS_DU_CREDIT.split(tete or "") if n}
            # « CAM'RON PRESENTS THE DIPLOMATS » : le disque est aussi celui des
            # présentés (hôte de *Diplomatic Immunity*, décision du 2026-12-08).
            presentes = _PRESENTES_DU_CREDIT.split(tete or "", maxsplit=1)
            if len(presentes) == 2:
                noms.add(matcher._norm(presentes[1]))
            for n in noms:
                if n:
                    index[n].append(i)
    matcher._index_tetes_album = index
    return index


def _noms_du_credit(matcher, credit: str | None) -> set[str]:
    from src.utils.participation import _SEPARATEURS_DU_CREDIT

    if not credit or matcher._norm(credit) in INCONNUS:
        return set()
    noms = {matcher._norm(credit)}
    noms |= {matcher._norm(n) for n in _SEPARATEURS_DU_CREDIT.split(credit) if n}
    return {n for n in noms if n and n not in INCONNUS}


def _entree(matcher, i) -> dict:
    return matcher._format(matcher.df.loc[[i]])[0]


@dataclass
class CertifsDesProjets:
    #: projet → {clé: entrée} : les certifs du disque de l'artiste.
    propres: dict[int, dict[tuple, dict]] = field(default_factory=dict)
    #: projet → {clé: entrée} : celles de l'hôte (projet d'apparition).
    hote: dict[int, dict[tuple, dict]] = field(default_factory=dict)
    #: projet → {clé: « edition » | « certif »}.
    preuves: dict[int, dict[tuple, str]] = field(default_factory=dict)
    #: (projet, clé) retirées par une garde, avec la garde (« G1 », « G3 »).
    retirees: list[tuple[int, tuple, str]] = field(default_factory=list)


def rapprocher(matcher, d: DonneesArtiste) -> CertifsDesProjets:
    """PUR (lit le matcher). Les certifs d'album de chaque projet de l'artiste."""
    from src.utils.participation import _compilation_presentee, _signe

    norm = matcher._norm
    df = matcher.df
    index = _index_des_tetes(matcher)
    signeurs = d.signeurs
    formations = d.formations_hors_groupes
    noms_artiste = {norm(n) for n in signeurs if n} - {""}
    par_projet: dict[int, list[EditionDuProjet]] = defaultdict(list)
    for e in d.editions:
        par_projet[e.projet_id].append(e)

    def son_disque(e: EditionDuProjet) -> bool:
        if _compilation_presentee(e.titre, signeurs):
            return False
        return e.scope == "own" or bool(e.credit and _signe(e.credit, signeurs, formations))

    # Les lignes signées par l'artiste (règle 3), une fois pour tous ses projets.
    signees = [
        i
        for i in sorted({i for n in noms_artiste for i in index.get(n, ())})
        if _signe(df.at[i, "artist_name"], signeurs, formations)
    ]

    # Mêmes noms, mêmes titres d'un projet à l'autre : chaque couple se juge une
    # fois (Kanye West : 402 333 appels pour 61 129 couples, 91 s → 22 s).
    @functools.cache
    def au_nom(nom: str, titre: str | None) -> bool:
        return meme_titre(norm, nom, titre)

    out = CertifsDesProjets()
    for pid, eds in par_projet.items():
        noms_du_disque = [e.titre for e in eds] + [d.titres.get(pid) or ""]

        def au_titre(i, noms_du_disque=noms_du_disque) -> bool:
            return any(au_nom(n, df.at[i, "title"]) for n in noms_du_disque if n)

        trouvees: dict[tuple, dict] = {}
        preuves: dict[tuple, str] = {}
        siennes = [e for e in eds if son_disque(e)]
        if siennes:
            noms = set(noms_artiste)
            for e in siennes:
                if e.credit and _signe(e.credit, signeurs, formations):
                    noms |= _noms_du_credit(matcher, e.credit)
            for i in sorted({i for n in noms for i in index.get(n, ())}):
                if au_titre(i):
                    entree = _entree(matcher, i)
                    trouvees.setdefault(cle(entree), entree)
                    preuves.setdefault(cle(entree), "edition")
        for i in signees:
            if au_titre(i):
                entree = _entree(matcher, i)
                trouvees.setdefault(cle(entree), entree)
                preuves.setdefault(cle(entree), "certif")
        out.propres[pid] = trouvees
        out.preuves[pid] = preuves
        if trouvees:
            continue
        noms_hote: set[str] = set()
        for e in eds:
            noms_hote |= _noms_du_credit(matcher, e.credit or e.hote)
        hote: dict[tuple, dict] = {}
        for i in sorted({i for n in noms_hote for i in index.get(n, ())}):
            if au_titre(i):
                entree = _entree(matcher, i)
                hote.setdefault(cle(entree), entree)
        out.hote[pid] = hote
    _gardes(norm, out, d)
    return out


#: La sortie que l'organisme déclare désigne un projet à ce délai près (jours)…
_SORTIE_DECLAREE_JOURS = 60
#: … et dément celui dont aucune édition n'est à moins de tant.
_AUTRE_SORTIE_JOURS = 300


def _ecart_a_la_sortie(editions, declaree: str | None) -> int | None:
    """Jours entre la sortie déclarée et l'édition du projet la plus proche ; None si
    l'une des deux n'est pas datée au jour."""
    from datetime import date

    def lire(jour) -> date | None:
        try:
            return date.fromisoformat(str(jour or "")[:10])
        except ValueError:
            return None

    if (voulue := lire(declaree)) is None:
        return None
    ecarts = [abs((voulue - j).days) for e in editions if (j := lire(e.sortie))]
    return min(ecarts, default=None)


#: Deux disques au MÊME titre, dont aucun n'est à la date déclarée : la certif va au
#: plus proche, s'il l'est de tant de jours de plus que l'autre.
_PLUS_PROCHE_JOURS = 2 * 365

#: Un projet d'au moins tant de fiches est un disque entier, pas l'ombre d'un doublon.
_FICHES_D_UN_DISQUE = 5


def _d_une_autre_sortie(norm, p: int, k: tuple, pids, out, d: DonneesArtiste) -> bool:
    """G4 (2026-12-25, Q2) : la certif est celle d'un AUTRE disque au titre voisin.
    L'Or de *High & Fines Herbes* (sortie déclarée 2020-04-10) allait aussi au
    *Volume 2* de 2023, dont une édition s'appelle « High & Fines Herbes - Édition
    420 » (62 fiches), et l'album de Future de 2017 certifiait celui de 2013.

    Exigé : un autre projet porteur, disque ENTIER, sort à la date déclarée ; celui-ci
    en est loin et n'a aucune fiche en commun ; et son titre ne le dit pas réédition.
    Simulé sur la base : *8 Mile (Expanded Edition)*, *Busta Flex* 20ᵉ anniversaire et
    *Mauvais œil (Réédition)* la gardent, comme *808s & Heartbreak*, rangé en deux
    projets dont le plus ancien n'a qu'une fiche.

    Au MÊME titre, être le plus proche suffit (décision utilisateur 2026-12-25) : la
    BPI date *FUTURE* du 2018-01-12, à onze mois de l'album de 2017 et à cinq ans de
    la mixtape de 2013, qui portait la même certif."""
    from src.utils.version_descriptors import meme_disque_edition

    entree = out.propres[p][k]
    declaree, titre = entree.get("release_date"), entree.get("title")

    def ecart(projet: int) -> int | None:
        return _ecart_a_la_sortie([e for e in d.editions if e.projet_id == projet], declaree)

    sien = ecart(p)
    if sien is None or sien <= _AUTRE_SORTIE_JOURS:
        return False
    nom = d.titres.get(p)
    if any(
        norm(nom or "") != norm(t) and meme_disque_edition(nom, t)
        for t in titres_de_la_certif(titre)
    ):
        return False
    siennes = d.pistes.get(p, set())
    for q in pids - {p}:
        autres = d.pistes.get(q, set())
        a_la_date = ecart(q)
        if (
            a_la_date is not None
            and (
                a_la_date <= _SORTIE_DECLAREE_JOURS
                or (
                    norm(nom or "") == norm(d.titres.get(q) or "")
                    and sien - a_la_date > _PLUS_PROCHE_JOURS
                )
            )
            and len(autres) >= _FICHES_D_UN_DISQUE
            and not siennes & autres
        ):
            return True
    return False


def _gardes(norm, out: CertifsDesProjets, d: DonneesArtiste) -> None:
    """G1 puis G3 (décision utilisateur 2026-12-08), puis G4 (`_d_une_autre_sortie`)."""
    porteurs: dict[tuple, set[int]] = defaultdict(set)
    for pid, certs in out.propres.items():
        for k in certs:
            porteurs[k].add(pid)
    a_retirer: set[tuple[int, tuple]] = set()
    for k, pids in porteurs.items():
        if len(pids) < 2:
            continue
        albums = {p for p in pids if d.natures.get(p) == "album"}
        for p in pids:
            if d.natures.get(p) in ("single", "ep") and albums - {p}:
                a_retirer.add((p, k))
                out.retirees.append((p, k, "G1"))
                continue
            if _d_une_autre_sortie(norm, p, k, pids, out, d):
                a_retirer.add((p, k))
                out.retirees.append((p, k, "G4"))
                continue
            fiches = d.pistes.get(p, set())
            for q in pids - {p}:
                plus_grand = d.pistes.get(q, set())
                if fiches and fiches < plus_grand:
                    a_retirer.add((p, k))
                    out.retirees.append((p, k, "G3"))
                    break
    for p, k in a_retirer:
        out.propres[p].pop(k, None)
        out.preuves[p].pop(k, None)


def entrees_des_fiches(
    out: CertifsDesProjets, pistes: dict[int, set[int]], prod: set[int], ordre=None
) -> dict[int, list[dict]]:
    """PUR. Les certifs d'album de chaque fiche : l'union de celles des projets qui
    la contiennent, plus celles de l'hôte si la fiche est PROD. Une fiche hors de
    tout projet n'en a aucune. `ordre` : la clé de tri du matcher."""
    par_fiche: dict[int, dict[tuple, dict]] = defaultdict(dict)
    for pid, tids in pistes.items():
        for tid in tids:
            par_fiche[tid].update(out.propres.get(pid, {}))
            if tid in prod:
                for k, e in out.hote.get(pid, {}).items():
                    par_fiche[tid].setdefault(k, e)
    rendu = {}
    for tid, certs in par_fiche.items():
        matches = sorted(certs.values(), key=ordre) if ordre else list(certs.values())
        rendu[tid] = [Certification.from_match(m).to_column_dict() for m in matches]
    return rendu


# ---------------------------------------------------------------- base de données


def charger(
    conn, artist_id: int, nom: str, *, alias=(), groupes=(), formations=()
) -> DonneesArtiste:
    """Les éditions confirmées de l'artiste rangées en projets, et ce qui signe
    un disque au crédit vide (album Genius majoritaire, sinon principal)."""
    d = DonneesArtiste(
        nom=nom, alias=tuple(alias), groupes=tuple(groupes), formations=tuple(formations)
    )
    for pid, titre, nature in conn.execute(
        text("SELECT id, titre, nature FROM projets WHERE artist_id = :a"), {"a": artist_id}
    ):
        d.titres[pid] = titre
        d.natures[pid] = nature
    album_artist = dict(
        conn.execute(
            text(
                "SELECT o.track_id, o.value FROM observations o JOIN tracks t ON t.id = o.track_id "
                "WHERE o.field = 'album_artist' AND t.artist_id = :a"
            ),
            {"a": artist_id},
        ).all()
    )
    principal = dict(
        conn.execute(
            text("SELECT id, primary_artist_name FROM tracks WHERE artist_id = :a"),
            {"a": artist_id},
        ).all()
    )
    par_parution: dict[int, set[int]] = defaultdict(set)
    for rid, pid, tid in conn.execute(
        text(
            "SELECT r.id, r.projet_id, rt.track_id FROM releases r "
            "JOIN release_tracks rt ON rt.release_id = r.id "
            "WHERE r.artist_id = :a AND r.status = 'confirmed' AND r.projet_id IS NOT NULL"
        ),
        {"a": artist_id},
    ):
        par_parution[rid].add(tid)
        d.pistes.setdefault(pid, set()).add(tid)

    def majoritaire(valeurs) -> str | None:
        valeurs = [v for v in valeurs if v]
        return Counter(valeurs).most_common(1)[0][0] if valeurs else None

    for rid, pid, titre, credit, scope, sortie in conn.execute(
        text(
            "SELECT id, projet_id, title, credited_artist_name, scope, release_date FROM releases "
            "WHERE artist_id = :a AND status = 'confirmed' AND projet_id IS NOT NULL"
        ),
        {"a": artist_id},
    ):
        fiches = par_parution.get(rid, set())
        hote = majoritaire(album_artist.get(t) for t in fiches) or majoritaire(
            principal.get(t) for t in fiches
        )
        jour = str(sortie)[:10] if sortie else None
        d.editions.append(EditionDuProjet(rid, pid, titre, credit, scope, hote, jour))
    return d


def ecrire(conn, artist_id: int, out: CertifsDesProjets) -> int:
    """Autoritatif par artiste : ses lignes sont remplacées. Rend le nombre écrit."""
    conn.execute(text("DELETE FROM projet_certifications WHERE artist_id = :a"), {"a": artist_id})
    maintenant = datetime.now()
    lignes = []
    for hote, certs in ((0, out.propres), (1, out.hote)):
        for pid, entrees in certs.items():
            for k, e in entrees.items():
                lignes.append(
                    {
                        "p": pid,
                        "a": artist_id,
                        "b": k[0],
                        "t": k[1],
                        "n": e.get("artist_name"),
                        "c": k[2],
                        "d": k[3],
                        "pays": e.get("country"),
                        "h": hote,
                        "preuve": None if hote else out.preuves.get(pid, {}).get(k),
                        "e": json.dumps(
                            Certification.from_match(e).to_column_dict(),
                            ensure_ascii=False,
                            default=str,
                        ),
                        "q": maintenant,
                    }
                )
    if lignes:
        conn.execute(
            text(
                "INSERT OR IGNORE INTO projet_certifications (projet_id, artist_id, body, "
                "title, artist_name, certification, certification_date, country, hote, "
                "preuve, entree, created_at) VALUES (:p, :a, :b, :t, :n, :c, :d, :pays, "
                ":h, :preuve, :e, :q)"
            ),
            lignes,
        )
    return len(lignes)


def certifs_du_projet(conn, projet_ids) -> dict[int, list[dict[str, Any]]]:
    """Les certifs (non-hôte) de ces projets, au format colonne — ce que lit le
    studio (`get_projets_for_artist`)."""
    ids = sorted({int(p) for p in projet_ids})
    if not ids:
        return {}
    rendu: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for pid, entree in conn.execute(
        text(
            "SELECT projet_id, entree FROM projet_certifications WHERE hote = 0 AND projet_id IN ("
            + ",".join(str(i) for i in ids)
            + ") ORDER BY id"
        )
    ):
        try:
            rendu[pid].append(json.loads(entree))
        except ValueError:
            continue
    return dict(rendu)


def retirer_celles_du_disque_quitte(conn, track_id: int, release_id: int) -> int:
    """La fiche vient de quitter la parution `release_id` : elle rend les certifs
    d'album de son projet qu'aucun de ses projets restants ne porte. Rend
    le nombre retiré. Dans la transaction de l'appelant, sans magasin : tout se lit
    dans `projet_certifications`.

    La colonne n'est qu'une copie, refaite au seul passage `certifs` : l'Or de
    *Eat at Whitey's* restait sur le titre de Santana sorti du disque (Everlast,
    2026-12-24)."""
    projet_id = conn.execute(
        text("SELECT projet_id FROM releases WHERE id = :r"), {"r": release_id}
    ).scalar()
    if projet_id is None:
        return 0
    restants = {
        p
        for (p,) in conn.execute(
            text(
                "SELECT r.projet_id FROM release_tracks rt JOIN releases r ON r.id = rt.release_id "
                "WHERE rt.track_id = :t AND r.projet_id IS NOT NULL"
            ),
            {"t": track_id},
        )
    }
    quittees: set[tuple] = set()
    gardees: set[tuple] = set()
    for p in restants | {projet_id}:
        cles = {
            (body or "", titre or "", niveau or "", str(jour or "")[:10])
            for body, titre, niveau, jour in conn.execute(
                text(
                    "SELECT body, title, certification, certification_date "
                    "FROM projet_certifications WHERE projet_id = :p"
                ),
                {"p": p},
            )
        }
        (gardees if p in restants else quittees).update(cles)
    a_retirer = quittees - gardees
    if not a_retirer:
        return 0
    brut = conn.execute(
        text("SELECT album_certifications FROM tracks WHERE id = :t"), {"t": track_id}
    ).scalar()
    try:
        entrees = json.loads(brut) if brut else []
    except ValueError:
        return 0
    reste = [e for e in entrees if cle(e) not in a_retirer]
    if len(reste) == len(entrees):
        return 0
    conn.execute(
        text("UPDATE tracks SET album_certifications = :c WHERE id = :t"),
        {"c": json.dumps(reste, ensure_ascii=False), "t": track_id},
    )
    return len(entrees) - len(reste)


# ---------------------------------------------------------------- pose


def poser(
    dm, artist, tracks, matcher, *, alias=(), formations=(), groupes=(), persister=True
) -> int:
    """Rapproche les certifs des projets de l'artiste, les écrit (`persister`),
    puis pose sur chaque fiche (déjà recalculée, `needs_write`) les certifs
    d'album héritées. Rend le nombre de projets certifiés. NE persiste PAS les
    fiches : comme `apply_certifications`, c'est `record_pending` qui les écrira.
    `persister=False` : à blanc (`scripts/repair_certifications.py`)."""
    from src.utils.participation import Participation, participation

    if artist is None or artist.id is None:
        return 0
    if getattr(matcher, "df", None) is None or not hasattr(matcher, "_norm"):
        # Un matcher sans magasin (doublure de test) : rien à rapprocher, les
        # fiches gardent ce que `apply_certifications` leur a posé.
        return 0
    with dm.engine.begin() if persister else dm.engine.connect() as conn:
        d = charger(
            conn, artist.id, artist.name, alias=alias, groupes=groupes, formations=formations
        )
        out = rapprocher(matcher, d)
        if persister:
            ecrire(conn, artist.id, out)
    noms = tuple(dm.noms_de_lartiste(artist.id, artist.name))
    forms = tuple(dm.noms_des_formations(artist.id))
    prod = {
        t.id
        for t in tracks
        if t.id is not None and participation(t, noms, forms) is Participation.PROD
    }
    entrees = entrees_des_fiches(out, d.pistes, prod, ordre=matcher._cle_de_tri)
    for t in tracks:
        if t.id is None or not t.certs.needs_write:
            continue
        t.certs.album_entries = entrees.get(t.id, [])
    certifies = sum(1 for c in out.propres.values() if c)
    if out.retirees:
        logger.info(
            f"💿 Certifs d'album : {len(out.retirees)} retirée(s) d'un single, d'un EP ou "
            "d'un projet contenu dans un plus grand (gardes G1 / G3)"
        )
    logger.info(f"💿 {certifies} projet(s) de {artist.name} portent une certif d'album")
    return certifies


def reposer_les_fiches(dm, artist, tracks, matcher, **options) -> int:
    """Après un regroupement des projets : la pose reprise sur toutes les fiches,
    seules celles dont les certifs d'album changent sont réécrites."""
    avant = {t.id: json.dumps(t.certs.album_entries, sort_keys=True, default=str) for t in tracks}
    drapeaux = {t.id: t.certs.needs_write for t in tracks}
    for t in tracks:
        # Une fiche de formation se repose chez elle (`apply_certifications`).
        t.certs.needs_write = not t.via_group
    poser(dm, artist, tracks, matcher, **options)
    reecrites = 0
    for t in tracks:
        if t.id is None:
            continue
        if json.dumps(t.certs.album_entries, sort_keys=True, default=str) != avant.get(t.id):
            dm.record_certifications(t.id, t.certs.entries, t.certs.album_entries)
            reecrites += 1
        t.certs.needs_write = drapeaux.get(t.id, False)
    return reecrites
