"""La liste de tâches (icône ☰✓ de la barre du haut) : le HUB de ce que fait
l'application — en cours, en attente, planifié, terminé (décision utilisateur
2026-11-22), lu dans la FILE des tâches (`taches.db`, P2 du gestionnaire).

En cours : progression, étape, temps restant estimé, journal du run, arrêt
(entre deux morceaux, jamais au milieu d'un enregistrement). En attente : dans
l'ordre de la file, à déplacer ou annuler. Finies : issue, remise en file.
Les runs tournent en sous-processus (`src.cli`) : fermer cette fenêtre ne les
touche pas.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from src.gui_qt.file_taches import FileTaches
from src.taches.modele import A_REGARDER, ACTIFS, Etat, Tache

#: Libellés des états, pour l'humain.
LIBELLES = {
    Etat.EN_ATTENTE: "en attente",
    Etat.EN_COURS: "en cours",
    Etat.ARRET_DEMANDE: "arrêt demandé",
    Etat.OK: "terminé",
    Etat.PARTIEL: "partiel",
    Etat.AMBIGU: "ambigu — à trancher",
    Etat.EN_HAUSSE: "audit en hausse — à regarder",
    Etat.ERREUR: "erreur",
    Etat.DELAI: "tué : délai dépassé",
    Etat.FIGEE: "tué : figé",
    Etat.ARRETEE: "arrêté",
    Etat.ANNULEE: "annulé",
    Etat.BLOQUEE: "bloqué (dépendance en échec)",
    Etat.INTERROMPUE: "interrompu",
}

#: Lignes du journal d'un run montrées (la fin du fichier).
LIGNES_DE_JOURNAL = 400


def duree(secondes: float) -> str:
    m, s = divmod(int(secondes), 60)
    h, m = divmod(m, 60)
    return f"{h} h {m:02d}" if h else f"{m} min {s:02d}"


def pourcentage(t: Tache) -> int | None:
    if t.total <= 1:
        return None
    return min(100, t.courant * 100 // t.total)


def restant(t: Tache, maintenant: datetime) -> float | None:
    """Secondes restantes ESTIMÉES pour l'étape en cours, au rythme observé
    depuis le début du run ; None tant qu'on ne peut rien dire."""
    pct = pourcentage(t)
    if t.etat not in ACTIFS or not pct or pct >= 100 or t.debut is None:
        return None
    ecoule = (maintenant - t.debut).total_seconds()
    return ecoule * (100 - pct) / pct


def resume_tache(t: Tache, maintenant: datetime) -> str:
    morceaux = [f"#{t.id} {t.titre}", LIBELLES.get(t.etat, t.etat.value)]
    pct = pourcentage(t)
    if t.etat in ACTIFS and pct is not None:
        morceaux.append(f"{pct} %")
    if t.debut is not None:
        morceaux.append(duree(((t.fin or maintenant) - t.debut).total_seconds()))
    r = restant(t, maintenant)
    if r is not None:
        morceaux.append(f"reste ~{duree(r)}")
    if t.pas_avant is not None and t.etat is Etat.EN_ATTENTE and t.pas_avant > maintenant:
        morceaux.append(f"pas avant {t.pas_avant:%d/%m %H:%M}")
    return " · ".join(morceaux)


def fin_du_journal(chemin: str | None, n: int = LIGNES_DE_JOURNAL) -> str:
    if not chemin:
        return ""
    try:
        lignes = Path(chemin).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(lignes[-n:])


_ROLE_ID = Qt.ItemDataRole.UserRole

_SECTIONS = (
    ("actives", "En cours", "Aucun run en cours."),
    ("attente", "En attente", "Rien en attente."),
    ("planifiees", "Planifiées", "Aucune tâche planifiée."),
    ("finies", "Terminées", ""),
)


class CentreTaches(QDialog):
    def __init__(self, file: FileTaches, parent=None) -> None:
        super().__init__(parent)
        self.file = file
        self._lignes: list[tuple[str, int | None]] = []
        self.setWindowTitle("Liste de tâches")
        self.resize(820, 660)
        self.statut = QLabel()
        self.statut.setObjectName("discret")
        self.statut.setWordWrap(True)
        self.b_reprendre = QPushButton("▶ Reprendre la file")
        self.b_reprendre.setToolTip("La file est retenue : rien de nouveau ne part.")
        self.b_reprendre.clicked.connect(lambda: self.file.retenir(False))
        self.b_retenir = QPushButton("⏸ Retenir la file")
        self.b_retenir.setToolTip("Les runs en cours vont au bout ; rien de nouveau ne part.")
        self.b_retenir.clicked.connect(lambda: self.file.retenir(True))
        self.b_reessayer = QPushButton("Réessayer")
        self.b_reessayer.setToolTip("Retenter après un refus (code, verdicts à rematérialiser).")
        self.b_reessayer.clicked.connect(self.file.reessayer)
        haut = QHBoxLayout()
        haut.addWidget(self.statut, 1)
        for b in (self.b_reessayer, self.b_retenir, self.b_reprendre):
            haut.addWidget(b)

        self.liste = QListWidget()
        self.liste.setObjectName("liste")
        self.liste.currentItemChanged.connect(lambda *_: self._afficher_courante())
        self.etape = QLabel()
        self.etape.setWordWrap(True)
        self.barre = QProgressBar()
        self.barre.setTextVisible(True)
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.message.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.arreter = QPushButton("Arrêter")
        self.arreter.setToolTip("Arrêt ENTRE deux morceaux : le morceau en cours se termine.")
        self.arreter.clicked.connect(lambda: self._agir(self.file.arreter))
        self.annuler = QPushButton("Annuler")
        self.annuler.setToolTip("Retirer de la file (elle reste visible, annulée).")
        self.annuler.clicked.connect(lambda: self._agir(self.file.annuler))
        self.en_tete = QPushButton("⤒ En tête")
        self.en_tete.clicked.connect(lambda: self._deplacer("tete"))
        self.monter = QPushButton("↑")
        self.monter.setToolTip("Monter d'un rang")
        self.monter.clicked.connect(lambda: self._deplacer("haut"))
        self.descendre = QPushButton("↓")
        self.descendre.setToolTip("Descendre d'un rang")
        self.descendre.clicked.connect(lambda: self._deplacer("bas"))
        self.remettre = QPushButton("Remettre en file")
        self.remettre.setToolTip("La même commande, remise en fin de file.")
        self.remettre.clicked.connect(lambda: self._agir(self.file.remettre))
        self.ouvrir_journal = QPushButton("Ouvrir le journal")
        self.ouvrir_journal.clicked.connect(self._ouvrir_journal)
        boutons = QHBoxLayout()
        boutons.addWidget(self.etape, 1)
        for b in (
            self.en_tete,
            self.monter,
            self.descendre,
            self.annuler,
            self.remettre,
            self.ouvrir_journal,
            self.arreter,
        ):
            boutons.addWidget(b)

        self.journal = QPlainTextEdit()
        self.journal.setReadOnly(True)
        self.journal.setMaximumBlockCount(5000)
        couche = QVBoxLayout(self)
        couche.addLayout(haut)
        couche.addWidget(self.liste, 2)
        couche.addLayout(boutons)
        couche.addWidget(self.barre)
        couche.addWidget(self.message)
        titre = QLabel("Journal du run")
        titre.setObjectName("discret")
        couche.addWidget(titre)
        couche.addWidget(self.journal, 2)
        file.changee.connect(self._rafraichir)
        self._rafraichir()

    # ── liste ──
    def _section(self, titre: str) -> None:
        item = QListWidgetItem(titre)
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        police = item.font()
        police.setBold(True)
        item.setFont(police)
        self.liste.addItem(item)

    def _vide(self, texte: str) -> None:
        item = QListWidgetItem(f"   {texte}")
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        self.liste.addItem(item)

    def id_courant(self) -> int | None:
        item = self.liste.currentItem()
        return item.data(_ROLE_ID) if item else None

    def selectionner(self, tache_id: int) -> None:
        for i in range(self.liste.count()):
            if self.liste.item(i).data(_ROLE_ID) == tache_id:
                self.liste.setCurrentRow(i)
                return

    def textes(self) -> list[str]:
        return [self.liste.item(i).text() for i in range(self.liste.count())]

    def _rafraichir(self) -> None:
        if not self.isVisible() and self._lignes:
            return  # fermée : relue à la prochaine ouverture (`showEvent`)
        maintenant = self.file.horloge()
        lignes: list[tuple[str, int | None, bool]] = []  # (texte, id, à regarder)
        sections = self.file.sections()
        for cle, titre, vide in _SECTIONS:
            taches = sections[cle]
            if not taches and not vide:
                continue
            lignes.append((titre, None, False))
            if not taches:
                lignes.append((f"   {vide}", None, False))
            for t in taches:
                lignes.append((resume_tache(t, maintenant), t.id, t.etat in A_REGARDER))
        # Relue chaque seconde : la liste n'est refaite que si elle change, sinon
        # le défilement et la sélection sauteraient.
        if [(x, i) for x, i, _ in lignes] != self._lignes:
            self._refaire(lignes)
        self._statut()
        self._afficher_courante()

    def _refaire(self, lignes: list[tuple[str, int | None, bool]]) -> None:
        courant = self.id_courant()
        defilement = self.liste.verticalScrollBar().value()
        self.liste.blockSignals(True)
        self.liste.clear()
        premier = None
        for texte, tache_id, a_regarder in lignes:
            if tache_id is None:
                if texte.startswith("   "):
                    self._vide(texte.strip())
                else:
                    self._section(texte)
                continue
            item = QListWidgetItem(texte)
            item.setData(_ROLE_ID, tache_id)
            if a_regarder:
                item.setToolTip("À regarder")
            self.liste.addItem(item)
            premier = premier or item
            if tache_id == courant:
                self.liste.setCurrentItem(item)
        if self.liste.currentItem() is None and premier is not None:
            self.liste.setCurrentItem(premier)
        self.liste.blockSignals(False)
        self.liste.verticalScrollBar().setValue(defilement)
        self._lignes = [(x, i) for x, i, _ in lignes]

    def _statut(self) -> None:
        f = self.file
        if not f.heberge:
            texte = f.externe or "Superviseur absent : les tâches attendent."
        elif f.retenue:
            texte = "⏸ File retenue : rien de nouveau ne part."
        else:
            texte = "Superviseur hébergé par l'app."
        message = f.message_superviseur
        if message and message != texte:
            texte += f"\n{message}"
        self.statut.setText(texte)
        self.b_reprendre.setVisible(f.heberge and f.retenue)
        self.b_retenir.setVisible(f.heberge and not f.retenue)
        self.b_reessayer.setVisible(f.heberge and bool(f.hote.sup.refus if f.hote else None))

    # ── détail ──
    def _afficher_courante(self) -> None:
        t = self.file.tache(self.id_courant())
        attente = t is not None and t.etat is Etat.EN_ATTENTE
        self.arreter.setEnabled(t is not None and t.etat is Etat.EN_COURS)
        for b in (self.annuler, self.en_tete, self.monter, self.descendre):
            b.setEnabled(attente)
        self.remettre.setEnabled(t is not None and t.finie)
        self.ouvrir_journal.setEnabled(t is not None and bool(t.journal))
        if t is None:
            self.etape.setText("")
            self.barre.setVisible(False)
            self.message.setText("")
            self.journal.clear()
            return
        self.etape.setText(" — ".join(x for x in (t.etape, t.libelle) if x) or " ".join(t.args))
        pct = pourcentage(t)
        self.barre.setVisible(t.etat in ACTIFS)
        self.barre.setRange(0, 0 if pct is None else 100)
        if pct is not None:
            self.barre.setValue(pct)
        details = [" ".join(t.args)]
        if t.code is not None:
            details.append(f"code de sortie {t.code}")
        if t.etat is Etat.ARRET_DEMANDE:
            details.append("arrêt demandé — fin du morceau en cours…")
        self.message.setText(" · ".join(details))
        texte = fin_du_journal(t.journal)
        if self.journal.toPlainText() != texte:
            self.journal.setPlainText(texte)
            self.journal.verticalScrollBar().setValue(self.journal.verticalScrollBar().maximum())

    def _agir(self, action) -> None:
        tache_id = self.id_courant()
        if tache_id is not None:
            action(tache_id)

    def _deplacer(self, sens: str) -> None:
        tache_id = self.id_courant()
        if tache_id is not None:
            self.file.deplacer(tache_id, sens)
            self.selectionner(tache_id)

    def _ouvrir_journal(self) -> None:
        t = self.file.tache(self.id_courant())
        if t is not None and t.journal:
            QDesktopServices.openUrl(QUrl.fromLocalFile(t.journal))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._rafraichir()
