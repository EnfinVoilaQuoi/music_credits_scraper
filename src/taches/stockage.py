"""`data/taches.db` : la file des tâches et l'historique des exécutions.

Base À PART de `music_credits.db` (plan du 2026-12-18) : le writer de la base
musicale ne bloque jamais la file, et ni `rematerialiser`, ni les sauvegardes, ni
Alembic n'y touchent. Son schéma est créé ici (`create_all`) et versionné par
`PRAGMA user_version` : une version nouvelle s'ajoute dans `_MIGRATIONS`.

Les dates sont stockées en texte ISO (le piège `TIMESTAMP` de SQLite n'a pas
lieu d'être ici) ; listes et ensembles en JSON.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy import (
    Column,
    Float,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    func,
    select,
    text,
)
from sqlalchemy.engine import Connection, Engine, RowMapping

from src.persistence.moteur import creer_moteur
from src.taches.modele import Etat, Execution, Origine, Tache
from src.taches.planification import Planification

NOM_DE_FICHIER = "taches.db"

#: Version du schéma (`PRAGMA user_version`).
VERSION = 2

metadata = MetaData()

taches = Table(
    "taches",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("args", Text, nullable=False),  # JSON : liste des arguments de src.cli
    Column("titre", Text, nullable=False),
    Column("etat", String(20), nullable=False, index=True),
    Column("rang", Float, nullable=False),
    Column("priorite", Integer, nullable=False, server_default="0"),
    Column("origine", String(20), nullable=False),
    Column("cree_le", String(32), nullable=False),
    Column("pas_avant", String(32)),
    Column("depend_de", Text, nullable=False, server_default="[]"),
    Column("ressources", Text, nullable=False, server_default="[]"),
    Column("groupe", Text, index=True),
    Column("commit_code", String(64)),
    Column("fenetre", String(16)),
    Column("maj_le", String(32), nullable=False),
    # Suivi : posé par le superviseur…
    Column("debut", String(32)),
    Column("fin", String(32)),
    Column("pid", Integer),
    Column("journal", Text),
    Column("code", Integer),
    # … et la progression, par le run lui-même (`lien_run`).
    Column("courant", Integer, nullable=False, server_default="0"),
    Column("total", Integer, nullable=False, server_default="0"),
    Column("libelle", Text, nullable=False, server_default=""),
    Column("etape", Text, nullable=False, server_default=""),
    Column("progression_le", String(32)),
)

executions = Table(
    "executions",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("tache_id", Integer, index=True),
    Column("args", Text, nullable=False),
    Column("commande", String(32), nullable=False, index=True),
    Column("debut", String(32), nullable=False),
    Column("fin", String(32)),
    Column("duree_s", Float),
    Column("issue", String(20), nullable=False),
    Column("code", Integer),
    Column("commit_code", String(64)),
    Column("journal", Text),
    Column("source", String(20), nullable=False),
    Column("groupe", Text),
    # Un import de `lot.log` rejoué n'ajoute rien (idempotent).
    UniqueConstraint("source", "groupe", "debut", "args", name="ux_executions_passage"),
)

#: Une seule ligne : le superviseur vivant (battement) et ce qu'il dit aux clients.
superviseur = Table(
    "superviseur",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("pid", Integer),
    Column("depuis", String(32)),
    Column("battement", String(32)),
    Column("message", Text, nullable=False, server_default=""),
)

planifications = Table(
    "planifications",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("args", Text, nullable=False, unique=True),
    Column("titre", Text, nullable=False),
    Column("cadence_j", Integer, nullable=False),
    Column("fenetre", String(16)),
    Column("auto", Integer, nullable=False, server_default="0"),
    Column("active", Integer, nullable=False, server_default="1"),
    Column("derniere", String(32)),
)

#: Ce qu'une veille a déjà demandé (`taches.veille`) : pas redemandé avant un délai.
veille_vus = Table(
    "veille_vus",
    metadata,
    Column("regle", String(20), primary_key=True),
    Column("cle", Text, primary_key=True),
    Column("vu_le", String(32), nullable=False),
)


def _vers_2(cx: Connection) -> None:
    """Fenêtre horaire, planifications, mémoire des veilles. Rejouable : un code plus
    ancien (run au code figé) pouvait remettre `user_version` en arrière."""
    colonnes = {r[1] for r in cx.exec_driver_sql("PRAGMA table_info(taches)")}
    if "fenetre" not in colonnes:
        cx.exec_driver_sql("ALTER TABLE taches ADD COLUMN fenetre VARCHAR(16)")
    metadata.create_all(cx, tables=[planifications, veille_vus])


#: version cible → fonction qui y mène depuis la précédente.
_MIGRATIONS: dict[int, Callable[[Connection], None]] = {2: _vers_2}


def _iso(d: datetime | None) -> str | None:
    return d.isoformat(timespec="seconds") if d is not None else None


def _date(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


def _tache(r: RowMapping) -> Tache:
    return Tache(
        id=r["id"],
        args=tuple(json.loads(r["args"])),
        titre=r["titre"],
        etat=Etat(r["etat"]),
        rang=r["rang"],
        priorite=r["priorite"],
        origine=Origine(r["origine"]),
        cree_le=_date(r["cree_le"]),
        pas_avant=_date(r["pas_avant"]),
        depend_de=tuple(json.loads(r["depend_de"])),
        ressources=frozenset(json.loads(r["ressources"])),
        groupe=r["groupe"],
        commit=r["commit_code"],
        fenetre=r["fenetre"],
        debut=_date(r["debut"]),
        fin=_date(r["fin"]),
        pid=r["pid"],
        journal=r["journal"],
        code=r["code"],
        courant=r["courant"],
        total=r["total"],
        libelle=r["libelle"],
        etape=r["etape"],
        progression_le=_date(r["progression_le"]),
    )


def _execution(r: RowMapping) -> Execution:
    return Execution(
        id=r["id"],
        tache_id=r["tache_id"],
        args=tuple(json.loads(r["args"])),
        debut=datetime.fromisoformat(r["debut"]),
        fin=_date(r["fin"]),
        issue=Etat(r["issue"]),
        code=r["code"],
        commit=r["commit_code"],
        journal=r["journal"],
        source=r["source"],
        groupe=r["groupe"],
    )


class TacheInconnue(LookupError):
    pass


class Stockage:
    """Accès à `taches.db`. `horloge` est injectable (tests)."""

    def __init__(self, chemin: Path, horloge: Callable[[], datetime] = datetime.now) -> None:
        self.chemin = Path(chemin)
        self.chemin.parent.mkdir(parents=True, exist_ok=True)
        self._horloge = horloge
        #: Dans un run : la fenêtre de SA tâche, dont héritent celles qu'il met en
        #: file (`lien_run`) — les suites d'une veille de nuit partent la nuit.
        self.fenetre_heritee: str | None = None
        self.moteur: Engine = creer_moteur(self.chemin)
        self._installer()

    def _installer(self) -> None:
        with self.moteur.begin() as cx:
            version = cx.exec_driver_sql("PRAGMA user_version").scalar() or 0
            if version == 0:
                metadata.create_all(cx)
            else:
                for cible in range(version + 1, VERSION + 1):
                    _MIGRATIONS[cible](cx)
            if version < VERSION:
                cx.exec_driver_sql(f"PRAGMA user_version = {VERSION}")

    def _maintenant(self) -> str:
        return _iso(self._horloge())

    # ── la file ──
    def ajouter(self, tache: Tache) -> Tache:
        """Stocke `tache` (sans id) en fin de file, sauf rang donné (≠ 0)."""
        if tache.id is not None:
            raise ValueError("tâche déjà stockée")
        maintenant = self._maintenant()
        with self.moteur.begin() as cx:
            rang = tache.rang
            if not rang:
                dernier = cx.execute(select(func.max(taches.c.rang))).scalar()
                rang = (dernier or 0.0) + 1.0
            nouvel_id = cx.execute(
                taches.insert().values(
                    args=json.dumps(list(tache.args), ensure_ascii=False),
                    titre=tache.titre,
                    etat=tache.etat.value,
                    rang=rang,
                    priorite=tache.priorite,
                    origine=tache.origine.value,
                    cree_le=_iso(tache.cree_le) or maintenant,
                    pas_avant=_iso(tache.pas_avant),
                    depend_de=json.dumps(list(tache.depend_de)),
                    ressources=json.dumps(sorted(tache.ressources)),
                    groupe=tache.groupe,
                    commit_code=tache.commit,
                    fenetre=tache.fenetre,
                    maj_le=maintenant,
                )
            ).inserted_primary_key[0]
        return self.tache(nouvel_id)

    def tache(self, tache_id: int) -> Tache:
        with self.moteur.connect() as cx:
            r = cx.execute(select(taches).where(taches.c.id == tache_id)).mappings().first()
        if r is None:
            raise TacheInconnue(tache_id)
        return _tache(r)

    def lister(self, etats: Iterable[Etat] | None = None) -> list[Tache]:
        """Les tâches (toutes, ou de ces états), dans l'ordre d'insertion."""
        requete = select(taches).order_by(taches.c.id)
        if etats is not None:
            requete = requete.where(taches.c.etat.in_([e.value for e in etats]))
        with self.moteur.connect() as cx:
            return [_tache(r) for r in cx.execute(requete).mappings()]

    def redefinir(self, tache_id: int, args: tuple[str, ...], titre: str) -> Tache:
        """Change ce que fera une tâche encore EN ATTENTE (fiches ajoutées)."""
        with self.moteur.begin() as cx:
            n = cx.execute(
                taches.update()
                .where(taches.c.id == tache_id, taches.c.etat == Etat.EN_ATTENTE.value)
                .values(
                    args=json.dumps(list(args), ensure_ascii=False),
                    titre=titre,
                    maj_le=self._maintenant(),
                )
            )
        if n.rowcount == 0:
            raise TacheInconnue(tache_id)
        return self.tache(tache_id)

    def changer_etat(self, tache_id: int, etat: Etat, **suivi: object) -> Tache:
        """Change l'état ; `suivi` pose aussi `commit`, `debut`, `fin`, `pid`,
        `journal`, `code` (réservé au superviseur)."""
        inconnus = set(suivi) - {"commit", "debut", "fin", "pid", "journal", "code"}
        if inconnus:
            raise TypeError(f"champs de suivi inconnus : {sorted(inconnus)}")
        valeurs: dict[str, object] = {"etat": etat.value, "maj_le": self._maintenant()}
        for cle, valeur in suivi.items():
            colonne = "commit_code" if cle == "commit" else cle
            valeurs[colonne] = _iso(valeur) if isinstance(valeur, datetime) else valeur
        with self.moteur.begin() as cx:
            n = cx.execute(taches.update().where(taches.c.id == tache_id).values(**valeurs))
        if n.rowcount == 0:
            raise TacheInconnue(tache_id)
        return self.tache(tache_id)

    def noter_progression(
        self, tache_id: int, courant: int, total: int, libelle: str, etape: str
    ) -> None:
        """La progression qu'un run publie (`lien_run`) ; une étape vide garde
        la précédente. N'écrit que ces colonnes : l'état reste au superviseur."""
        valeurs: dict[str, object] = {
            "courant": courant,
            "total": total,
            "libelle": libelle,
            "progression_le": self._maintenant(),
        }
        if etape:
            valeurs["etape"] = etape
        with self.moteur.begin() as cx:
            cx.execute(taches.update().where(taches.c.id == tache_id).values(**valeurs))

    def etat(self, tache_id: int) -> Etat | None:
        """L'état seul (lecture légère, pour le run qui guette son arrêt)."""
        with self.moteur.connect() as cx:
            valeur = cx.execute(select(taches.c.etat).where(taches.c.id == tache_id)).scalar()
        return Etat(valeur) if valeur is not None else None

    def deplacer(self, tache_id: int, avant: int | None) -> Tache:
        """Place la tâche juste AVANT la tâche `avant` (None = en fin de file).
        Seul le rang de la tâche déplacée change (rang réel, à mi-chemin)."""
        with self.moteur.begin() as cx:
            rangs = dict(cx.execute(select(taches.c.id, taches.c.rang)).all())
            if tache_id not in rangs:
                raise TacheInconnue(tache_id)
            autres = sorted((r, i) for i, r in rangs.items() if i != tache_id)
            if avant is None:
                rang = (autres[-1][0] if autres else 0.0) + 1.0
            else:
                if avant not in rangs:
                    raise TacheInconnue(avant)
                cible = rangs[avant]
                precedents = [r for r, i in autres if r < cible]
                rang = (precedents[-1] + cible) / 2 if precedents else cible - 1.0
            cx.execute(
                taches.update()
                .where(taches.c.id == tache_id)
                .values(rang=rang, maj_le=self._maintenant())
            )
        return self.tache(tache_id)

    # ── les planifications ──
    def planifications(self) -> list[Planification]:
        with self.moteur.connect() as cx:
            lignes = cx.execute(select(planifications).order_by(planifications.c.id)).mappings()
            return [
                Planification(
                    id=r["id"],
                    args=tuple(json.loads(r["args"])),
                    titre=r["titre"],
                    cadence_j=r["cadence_j"],
                    fenetre=r["fenetre"],
                    auto=bool(r["auto"]),
                    active=bool(r["active"]),
                    derniere=_date(r["derniere"]),
                )
                for r in lignes
            ]

    def planifier(self, p: Planification) -> Planification:
        """Pose ou remplace la planification de cette commande (une par commande) ;
        sa dernière occurrence est gardée."""
        args = json.dumps(list(p.args), ensure_ascii=False)
        valeurs = {
            "titre": p.titre,
            "cadence_j": p.cadence_j,
            "fenetre": p.fenetre,
            "auto": int(p.auto),
            "active": int(p.active),
        }
        with self.moteur.begin() as cx:
            n = cx.execute(
                planifications.update().where(planifications.c.args == args).values(**valeurs)
            ).rowcount
            if n == 0:
                cx.execute(
                    planifications.insert().values(args=args, derniere=_iso(p.derniere), **valeurs)
                )
        return next(x for x in self.planifications() if x.args == p.args)

    def noter_occurrence(self, planif_id: int) -> None:
        with self.moteur.begin() as cx:
            cx.execute(
                planifications.update()
                .where(planifications.c.id == planif_id)
                .values(derniere=self._maintenant())
            )

    def deplanifier(self, planif_id: int) -> bool:
        with self.moteur.begin() as cx:
            requete = planifications.delete().where(planifications.c.id == planif_id)
            return cx.execute(requete).rowcount > 0

    # ── la mémoire des veilles ──
    def vus(self, regle: str, depuis: datetime) -> set[str]:
        requete = select(veille_vus.c.cle).where(
            veille_vus.c.regle == regle, veille_vus.c.vu_le >= _iso(depuis)
        )
        with self.moteur.connect() as cx:
            return set(cx.execute(requete).scalars())

    def noter_vus(self, regle: str, cles: Iterable[str]) -> None:
        with self.moteur.begin() as cx:
            for cle in sorted(cles):
                cx.execute(
                    text(
                        "INSERT OR REPLACE INTO veille_vus (regle, cle, vu_le) VALUES (:r, :c, :v)"
                    ),
                    {"r": regle, "c": cle, "v": self._maintenant()},
                )

    # ── l'historique ──
    def noter_execution(self, ex: Execution) -> bool:
        """Ajoute une exécution ; False si ce passage est déjà noté."""
        with self.moteur.begin() as cx:
            resultat = cx.execute(
                text(
                    "INSERT OR IGNORE INTO executions (tache_id, args, commande, debut, fin, "
                    "duree_s, issue, code, commit_code, journal, source, groupe) VALUES "
                    "(:tache_id, :args, :commande, :debut, :fin, :duree_s, :issue, :code, "
                    ":commit_code, :journal, :source, :groupe)"
                ),
                {
                    "tache_id": ex.tache_id,
                    "args": json.dumps(list(ex.args), ensure_ascii=False),
                    "commande": ex.commande,
                    "debut": _iso(ex.debut),
                    "fin": _iso(ex.fin),
                    "duree_s": ex.duree_s,
                    "issue": ex.issue.value,
                    "code": ex.code,
                    "commit_code": ex.commit,
                    "journal": ex.journal,
                    "source": ex.source,
                    "groupe": ex.groupe,
                },
            )
        return resultat.rowcount > 0

    def executions(self, commande: str | None = None) -> list[Execution]:
        """L'historique (d'une sous-commande, ou tout), du plus ancien au plus récent."""
        requete = select(executions).order_by(executions.c.debut, executions.c.id)
        if commande is not None:
            requete = requete.where(executions.c.commande == commande)
        with self.moteur.connect() as cx:
            return [_execution(r) for r in cx.execute(requete).mappings()]


@dataclass(frozen=True)
class EtatSuperviseur:
    pid: int | None
    depuis: datetime | None
    battement: datetime | None
    message: str


def _battre(stockage: Stockage, pid: int, depuis: datetime | None, message: str) -> None:
    valeurs = {
        "pid": pid,
        "depuis": _iso(depuis),
        "battement": stockage._maintenant(),
        "message": message,
    }
    with stockage.moteur.begin() as cx:
        if (
            cx.execute(superviseur.update().where(superviseur.c.id == 1).values(**valeurs)).rowcount
            == 0
        ):
            cx.execute(superviseur.insert().values(id=1, **valeurs))


def battre(stockage: Stockage, pid: int, depuis: datetime | None, message: str = "") -> None:
    """Le superviseur dit qu'il vit (à chaque tour) et ce qu'il attend."""
    _battre(stockage, pid, depuis, message)


def etat_superviseur(stockage: Stockage) -> EtatSuperviseur | None:
    with stockage.moteur.connect() as cx:
        r = cx.execute(select(superviseur).where(superviseur.c.id == 1)).mappings().first()
    if r is None:
        return None
    return EtatSuperviseur(r["pid"], _date(r["depuis"]), _date(r["battement"]), r["message"])


def chemin_par_defaut() -> Path:
    """`data/taches.db` du dépôt (import paresseux : la config lit le `.env`)."""
    from src.config import DATA_DIR

    return Path(DATA_DIR) / NOM_DE_FICHIER
