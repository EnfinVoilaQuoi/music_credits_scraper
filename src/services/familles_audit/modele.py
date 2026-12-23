"""Le modèle de l'audit : natures, cas, résultat, et les lectures que partagent les familles."""

from __future__ import annotations

import collections
import sqlite3
from dataclasses import asdict, dataclass, field
from pathlib import Path

from src.services.panneau.modele import DECISION, INFORMATION, RUN
from src.utils import meme_enregistrement as me
from src.utils.sources_par_id import CATALOGUES

#: Nature des cas des familles de l'audit (suspicions et invariants).
ERREUR = "erreur"


#: Une donnée suspecte qu'AUCUNE source ne départage : pas de durée plateforme,
#: seulement des sources faibles en désaccord (décision utilisateur 2026-10-31 :
#: « si on ne peut pas trancher entre deux durées, on ne tranche pas »). Hors du
#: critère, mais gardée à l'affichage pour ne pas la perdre de vue.
INDECIDABLE = "indecidable"


#: Sources d'une durée qui FONT FOI : catalogues lus par leur identifiant, et le
#: choix de l'utilisateur. Sans aucune, une durée n'est qu'un choix entre
#: sources faibles (vidéo, Discogs, legacy, SongBPM).
SOURCES_DUREE_PLATEFORME = frozenset({*CATALOGUES, "manual"})


#: Les natures, dans l'ordre d'affichage, et celles que compte le critère de
#: fin du gel (décision utilisateur 2026-10-19).
NATURES = {
    ERREUR: "erreurs",
    DECISION: "décisions",
    RUN: "à faire par un run",
    INFORMATION: "pour information",
    INDECIDABLE: "indécidables (aucune source ne tranche)",
}


NATURES_DU_CRITERE = (ERREUR, DECISION)


@dataclass
class Cas:
    famille: str
    artiste: str
    pistes: list[int]
    libelle: str
    nature: str = ERREUR


@dataclass
class Audit:
    date: str
    perimetre: str
    cas: list[Cas] = field(default_factory=list)
    #: Les cas du critère ABSENTS de l'audit précédent (`apres_run`) : hors de
    #: `vers_dict`, ils ne servent qu'au compte rendu de fin de run.
    nouveaux: list[Cas] = field(default_factory=list)
    #: Indécidables de l'audit précédent (`apres_run`), None sans référence :
    #: hors de `vers_dict`, pour l'avertissement du compte rendu.
    indecidables_avant: int | None = None
    #: Couverture des durées (`couverture_des_durees`) : une mesure, pas une
    #: famille — hors des cas et du critère.
    couverture_durees: dict[str, int] = field(default_factory=dict)

    def compte(self) -> dict[str, int]:
        return dict(collections.Counter(c.famille for c in self.cas))

    def compte_critere(self) -> dict[str, int]:
        """`compte()` restreint aux cas du critère (erreurs et décisions)."""
        return dict(
            collections.Counter(c.famille for c in self.cas if c.nature in NATURES_DU_CRITERE)
        )

    def par_nature(self) -> dict[str, int]:
        compte = dict.fromkeys(NATURES, 0)
        for c in self.cas:
            compte[c.nature] += 1
        return compte

    def critere(self) -> int:
        """Le chiffre du critère de fin du gel : erreurs + décisions."""
        return sum(n for nature, n in self.par_nature().items() if nature in NATURES_DU_CRITERE)

    def vers_dict(self) -> dict:
        return {
            "date": self.date,
            "perimetre": self.perimetre,
            "compte": self.compte(),
            "compte_critere": self.compte_critere(),
            "par_nature": self.par_nature(),
            "critere": self.critere(),
            "couverture_durees": self.couverture_durees,
            "cas": [asdict(x) for x in self.cas],
        }


def _connexion(db_path) -> sqlite3.Connection:
    c = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    return c


def _pistes(c, artistes: list[int] | None):
    sql = "SELECT t.*, a.name AS artiste FROM tracks t JOIN artists a ON a.id = t.artist_id"
    if artistes:
        sql += f" WHERE t.artist_id IN ({','.join('?' * len(artistes))})"
    return c.execute(sql, artistes or []).fetchall()


def _credit_de_la_fiche(t, certs, cles_noms, normalize_text) -> bool:
    """La pose (`certification_enricher._qui_chercher`) ne donne la certif d'un
    morceau dont le principal est un AUTRE (feat, reprise, production) que si
    l'organisme nomme ce principal, ou s'il déclare la sortie de la fiche
    (`meme_sortie_declaree` : « CHOUPETTA » de la compilation *Art de rue*,
    créditée au seul SOFIANE, est le « Choupetta » de HMZ). L'audit ne compte
    en erreur que ce que la pose admet (2026-11-24)."""
    from src.utils.certification_enricher import _noms_du_credit, meme_sortie_declaree
    from src.utils.title_matching import names_match_as_words

    principal = _noms_du_credit(t["primary_artist_name"])
    if not principal or any(normalize_text(n) in cles_noms for n in principal):
        return True
    return any(
        names_match_as_words(n, e["artist_name"] or "")
        or meme_sortie_declaree(e.get("release_date"), t["release_date"])
        for e in certs
        for n in principal
    )


def _par_artiste(pistes) -> dict[int, list]:
    par = collections.defaultdict(list)
    for t in pistes:
        par[t["artist_id"]].append(t)
    return par


def _lib(t) -> str:
    return f"#{t['id']} «{t['title']}»"


_champ = me.champ


def _credits_par_fiche(c, ids, where: str = "") -> dict[int, list]:
    par = collections.defaultdict(list)
    for r in c.execute(f"SELECT * FROM credits {where}"):
        if r["track_id"] in ids:
            par[r["track_id"]].append(r)
    return par
