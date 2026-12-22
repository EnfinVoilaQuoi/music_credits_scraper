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

from PyQt6.QtCore import QSettings, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QDesktopServices, QFont
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.gui_qt import theme
from src.gui_qt.chronologie import FenetreChronologie
from src.gui_qt.file_taches import FileTaches, args_des_echecs
from src.gui_qt.planifications import FenetrePlanifications
from src.gui_qt.theme import TOKENS
from src.taches.estimation import annonce
from src.taches.modele import A_REGARDER, ACTIFS, Etat, Tache, artiste_de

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


def resume_tache(t: Tache, maintenant: datetime, prevue: float | None = None) -> str:
    """`prevue` : la durée que l'historique annonce (`taches.estimation`)."""
    morceaux = [f"#{t.id} {t.titre}", LIBELLES.get(t.etat, t.etat.value)]
    pct = pourcentage(t)
    if t.etat in ACTIFS and pct is not None:
        morceaux.append(f"{pct} %")
    if t.debut is not None:
        morceaux.append(duree(((t.fin or maintenant) - t.debut).total_seconds()))
    duree_dite = annonce(t, prevue, maintenant)
    if duree_dite:
        morceaux.append(duree_dite)
    if t.pas_avant is not None and t.etat is Etat.EN_ATTENTE and t.pas_avant > maintenant:
        morceaux.append(f"pas avant {t.pas_avant:%d/%m %H:%M}")
    if t.fenetre is not None and t.etat is Etat.EN_ATTENTE:
        morceaux.append(f"entre {t.fenetre}")
    return " · ".join(morceaux)


def fin_du_journal(chemin: str | None, n: int = LIGNES_DE_JOURNAL) -> str:
    if not chemin:
        return ""
    try:
        lignes = Path(chemin).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(lignes[-n:])


def _infobulle_de_pause(t: Tache | None) -> str:
    texte = "Arrêt entre deux morceaux, file retenue ; « Reprendre la file » relance ce run."
    if t is not None and any(a == "--tout" or a.startswith("--force") for a in t.args):
        return texte + "\n⚠ Ce run force la relecture : il reprendra du DÉBUT."
    return texte


_ROLE_ID = Qt.ItemDataRole.UserRole
_ROLE_CLE = Qt.ItemDataRole.UserRole + 1

#: Les catégories, dans l'ordre d'affichage.
_TITRES = {
    "actives": "En cours",
    "attente": "En attente",
    "planifiees": "Planifiées",
    "finies": "Terminées",
}
#: Ce que dit une catégorie vide ; sans texte ici, vide, elle n'est pas montrée.
_VIDES = {
    "actives": "Aucun run en cours.",
    "attente": "Rien en attente.",
    "planifiees": "Aucune tâche planifiée.",
}

_CLE_REPLIES = "taches/categories_repliees"
_CLE_SEPARATEUR = "taches/separateur"


class CentreTaches(QDialog):
    ouvrir_artiste = pyqtSignal(str)

    def __init__(self, file: FileTaches, parent=None, reglages: QSettings | None = None) -> None:
        super().__init__(parent)
        self.file = file
        self.reglages = reglages
        self._structure: list[tuple[str, list[int]]] = []
        self._items: dict[int, QTreeWidgetItem] = {}
        self._comptes: dict[str, int] = {}
        self._courant: int | None = None
        replies = str(reglages.value(_CLE_REPLIES, "") or "") if reglages is not None else ""
        self._replies = {c for c in replies.split(",") if c in _TITRES}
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
        self.b_chronologie = QPushButton("Chronologie")
        self.b_chronologie.setToolTip("Ce qui a tourné, et ce qui vient, heure par heure.")
        self.b_chronologie.clicked.connect(
            lambda: FenetreChronologie(self.file, LIBELLES, self).show()
        )
        self.b_planifications = QPushButton("⏰ Planifications")
        self.b_planifications.clicked.connect(self._ouvrir_planifications)
        haut = QHBoxLayout()
        haut.addWidget(self.statut, 1)
        for b in (
            self.b_chronologie,
            self.b_planifications,
            self.b_reessayer,
            self.b_retenir,
            self.b_reprendre,
        ):
            haut.addWidget(b)

        self.liste = QTreeWidget()
        self.liste.setObjectName("taches")
        self.liste.setHeaderHidden(True)
        self.liste.setRootIsDecorated(False)  # la flèche est dans le titre
        self.liste.setExpandsOnDoubleClick(False)
        self.liste.setIndentation(18)
        self.liste.currentItemChanged.connect(lambda item, _: self._choisie(item))
        self.liste.itemClicked.connect(lambda item, _: self._basculer(item))
        self.liste.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.liste.customContextMenuRequested.connect(self._montrer_menu)
        self.liste.itemExpanded.connect(self._pliage)
        self.liste.itemCollapsed.connect(self._pliage)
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
        self.pause = QPushButton("⏸ Pause")
        self.pause.clicked.connect(lambda: self._agir(self.file.mettre_en_pause))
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
            self.pause,
            self.arreter,
        ):
            boutons.addWidget(b)

        self.journal = QPlainTextEdit()
        self.journal.setReadOnly(True)
        self.journal.setMaximumBlockCount(5000)
        titre = QLabel("Journal du run")
        titre.setObjectName("discret")
        bas = QWidget()
        detail = QVBoxLayout(bas)
        detail.setContentsMargins(0, 0, 0, 0)
        detail.addLayout(boutons)
        detail.addWidget(self.barre)
        detail.addWidget(self.message)
        detail.addWidget(titre)
        detail.addWidget(self.journal, 1)
        self.separateur = QSplitter(Qt.Orientation.Vertical)
        self.separateur.addWidget(self.liste)
        self.separateur.addWidget(bas)
        self.separateur.setChildrenCollapsible(False)
        self.separateur.setHandleWidth(12)
        self.separateur.setSizes([300, 300])
        if reglages is not None and (etat := reglages.value(_CLE_SEPARATEUR)):
            self.separateur.restoreState(etat)
        self.separateur.splitterMoved.connect(lambda *_: self._garder_separateur())
        couche = QVBoxLayout(self)
        couche.addLayout(haut)
        couche.addWidget(self.separateur, 1)
        file.changee.connect(self._rafraichir)
        self._rafraichir()

    # ── liste ──
    def id_courant(self) -> int | None:
        """La tâche choisie : cliquer une catégorie ne la fait pas perdre."""
        return self._courant

    def _choisie(self, item: QTreeWidgetItem | None) -> None:
        tache_id = item.data(0, _ROLE_ID) if item is not None else None
        if tache_id is not None:
            self._courant = tache_id
            self._afficher_courante()

    def selectionner(self, tache_id: int) -> None:
        item = self._items.get(tache_id)
        if item is not None:
            item.parent().setExpanded(True)
            self.liste.setCurrentItem(item)

    def textes(self) -> list[str]:
        lignes = []
        for i in range(self.liste.topLevelItemCount()):
            section = self.liste.topLevelItem(i)
            lignes.append(section.text(0))
            lignes += [section.child(j).text(0) for j in range(section.childCount())]
        return lignes

    def _titrer(self, item: QTreeWidgetItem) -> None:
        cle = item.data(0, _ROLE_CLE)
        fleche = "▾" if item.isExpanded() else "▸"
        item.setText(0, f"{fleche}  {_TITRES[cle].upper()}  ({self._comptes[cle]})")

    def _basculer(self, item: QTreeWidgetItem) -> None:
        if item.data(0, _ROLE_CLE) is not None:
            item.setExpanded(not item.isExpanded())

    def _pliage(self, item: QTreeWidgetItem) -> None:
        (self._replies.discard if item.isExpanded() else self._replies.add)(item.data(0, _ROLE_CLE))
        self._titrer(item)
        self._montrer_courante()
        if self.reglages is not None:
            self.reglages.setValue(_CLE_REPLIES, ",".join(sorted(self._replies)))

    def _montrer_courante(self) -> None:
        """Surligne la tâche choisie, sauf dans une catégorie repliée : Qt déplie
        la catégorie d'une ligne courante pour la montrer."""
        item = self._items.get(self._courant)
        if item is None:
            return
        section = item.parent()
        self.liste.setCurrentItem(item if section.isExpanded() else section)

    def _rafraichir(self) -> None:
        if not self.isVisible() and self._structure:
            return  # fermée : relue à la prochaine ouverture (`showEvent`)
        sections = {
            cle: taches for cle, taches in self.file.sections().items() if taches or _VIDES.get(cle)
        }
        self._comptes = {cle: len(taches) for cle, taches in sections.items()}
        # Relue chaque seconde : les lignes ne sont refaites que si la file change,
        # sinon le défilement et la sélection sauteraient.
        structure = [(cle, [t.id for t in sections[cle]]) for cle in _TITRES if cle in sections]
        if structure != self._structure:
            self._refaire(structure)
        maintenant = self.file.horloge()
        for taches in sections.values():
            for t in taches:
                self._ecrire_ligne(self._items[t.id], t, maintenant)
        self._statut()
        self._afficher_courante()

    def _ecrire_ligne(self, item: QTreeWidgetItem, t: Tache, maintenant: datetime) -> None:
        texte = resume_tache(t, maintenant, self.file.duree_prevue(t))
        if item.text(0) != texte:
            item.setText(0, texte)
        a_regarder = t.etat in A_REGARDER
        item.setToolTip(0, "À regarder" if a_regarder else "")
        item.setForeground(0, QBrush(QColor(TOKENS["alerte" if a_regarder else "texte"])))

    def _refaire(self, structure: list[tuple[str, list[int]]]) -> None:
        defilement = self.liste.verticalScrollBar().value()
        self.liste.blockSignals(True)
        self.liste.clear()
        self._items = {}
        for cle, ids in structure:
            section = QTreeWidgetItem(self.liste)
            section.setData(0, _ROLE_CLE, cle)
            section.setFlags(Qt.ItemFlag.ItemIsEnabled)
            police = QFont(theme.POLICE_SEMIGRAS)
            police.setPointSize(9)
            section.setFont(0, police)
            section.setForeground(0, QBrush(QColor(TOKENS["texte_discret"])))
            section.setBackground(0, QBrush(QColor(TOKENS["carte"])))
            section.setToolTip(0, "Cliquer pour réduire ou afficher")
            for tache_id in ids:
                item = QTreeWidgetItem(section)
                item.setData(0, _ROLE_ID, tache_id)
                self._items[tache_id] = item
            if not ids:
                vide = QTreeWidgetItem(section, [_VIDES[cle]])
                vide.setFlags(Qt.ItemFlag.NoItemFlags)
                vide.setForeground(0, QBrush(QColor(TOKENS["texte_discret"])))
        if self._courant not in self._items:
            self._courant = next(iter(self._items), None)
        for i in range(self.liste.topLevelItemCount()):
            section = self.liste.topLevelItem(i)
            section.setExpanded(section.data(0, _ROLE_CLE) not in self._replies)
            self._titrer(section)
        self._montrer_courante()
        self.liste.blockSignals(False)
        self.liste.doItemsLayout()
        self.liste.verticalScrollBar().setValue(defilement)
        self._structure = structure

    def _garder_separateur(self) -> None:
        if self.reglages is not None:
            self.reglages.setValue(_CLE_SEPARATEUR, self.separateur.saveState())

    def _statut(self) -> None:
        f = self.file
        if not f.heberge:
            texte = f.externe or "Superviseur absent : les tâches attendent."
        elif f.retenue:
            texte = "⏸ File retenue : rien de nouveau ne part."
        else:
            texte = "Superviseur hébergé par l'app."
        if (borne := f.tache(f.arret_apres)) is not None:
            texte += f" Arrêt après #{borne.id} {borne.titre}."
        if fin := f.annonce_de_fin():
            texte += f"\n{fin}."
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
        self.pause.setEnabled(self.arreter.isEnabled() and self.file.heberge)
        self.pause.setToolTip(_infobulle_de_pause(t))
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
        self.etape.setText(" — ".join(x for x in (t.etape, t.libelle) if x) or t.titre)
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

    # ── clic droit ──
    def _montrer_menu(self, position) -> None:
        item = self.liste.itemAt(position)
        tache_id = item.data(0, _ROLE_ID) if item is not None else None
        if tache_id is not None:
            self.menu(tache_id).exec(self.liste.viewport().mapToGlobal(position))

    def menu(self, tache_id: int) -> QMenu:
        """Ce qu'on peut faire de cette tâche : seulement ce qui a un effet."""
        t, f = self.file.tache(tache_id), self.file
        m = QMenu(self)
        m.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        attente, en_cours = t.etat is Etat.EN_ATTENTE, t.etat is Etat.EN_COURS
        if attente:
            m.addAction("Mettre en tête", lambda: f.deplacer(tache_id, "tete"))
        if f.heberge and (attente or en_cours):
            if f.arret_apres == tache_id:
                m.addAction("Ne plus arrêter après celle-ci", lambda: f.arreter_apres(None))
            else:
                m.addAction("Arrêter après celle-ci", lambda: f.arreter_apres(tache_id))
        if en_cours and f.heberge:
            m.addAction("Pause", lambda: f.mettre_en_pause(tache_id))
        if en_cours:
            m.addAction("Arrêter", lambda: f.arreter(tache_id))
        if attente:
            m.addAction("Annuler", lambda: f.annuler(tache_id))
        else:  # en attente, la même demande n'entre pas deux fois dans la file
            m.addAction("Dupliquer", lambda: f.dupliquer(tache_id))
        if t.finie and args_des_echecs(t.args) is not None:
            m.addAction("Relancer ses échecs", lambda: f.relancer_ses_echecs(tache_id))
        nom = artiste_de(t)
        if nom or t.journal:
            m.addSeparator()
        if nom:
            m.addAction(f"Ouvrir {nom}", lambda: self.ouvrir_artiste.emit(nom))
        if t.journal:
            m.addAction(
                "Ouvrir le journal", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(t.journal))
            )
        return m

    def _ouvrir_planifications(self) -> None:
        FenetrePlanifications(self.file.stockage, self).show()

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
