"""La carte « Maintenance » de la fenêtre Certifications (mode Debug, décision
utilisateur du 2026-11-22) : valider le brut d'une base, la nettoyer, combler ses
trous, corriger les libellés SNEP cassés, auditer les certifs d'un artiste.

Regarder se fait en fond (`services/certifs_maintenance`) ; ce qui ÉCRIT un corpus
part dans la file des tâches (`certifs nettoyer`, `certifs combler`), qui n'en
laisse écrire qu'un à la fois.
"""

from __future__ import annotations

from collections.abc import Callable

from PyQt6.QtCore import Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QDesktopServices
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.gui_qt.pont import en_fond
from src.gui_qt.theme import TOKENS
from src.presentation import certifs as presentation
from src.services import certifs as service
from src.services import certifs_maintenance as maintenance

#: (commande, titre) -> en file ?
MettreEnFile = Callable[..., bool]


class FenetreRapport(QDialog):
    """Un rapport à chasse fixe, et les gestes qui ne se décident qu'à sa lecture."""

    def __init__(self, titre: str, texte: str, actions=(), parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(titre)
        self.resize(820, 600)
        couche = QVBoxLayout(self)
        self.texte = QPlainTextEdit(texte)
        self.texte.setReadOnly(True)
        self.texte.setStyleSheet("font-family: Consolas, monospace;")
        couche.addWidget(self.texte)
        boutons = QHBoxLayout()
        self.boutons: dict[str, QPushButton] = {}
        for libelle, geste in actions:
            b = QPushButton(libelle)
            b.clicked.connect(lambda _=False, g=geste: (self.accept(), g()))
            self.boutons[libelle] = b
            boutons.addWidget(b)
        boutons.addStretch()
        fermer = QPushButton("Fermer")
        fermer.clicked.connect(self.accept)
        boutons.addWidget(fermer)
        couche.addLayout(boutons)


class DialogueLibelles(QDialog):
    """Les libellés SNEP cassés (« ? » entre deux lettres) ou coupés par la source.
    Artiste et titre se corrigent sur place ; « Correct » dit qu'un libellé est bon tel
    quel, et il ne revient plus. Les « ? » probablement vrais sont masqués d'abord."""

    _COLONNES = ("Artiste", "Titre", "Correct", "")

    def __init__(self, libelles: list[maintenance.Libelle], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Libellés SNEP à corriger")
        self.resize(980, 620)
        self.libelles = libelles
        couche = QVBoxLayout(self)
        aide = QLabel(
            "Orange : caractère perdu. Violet : libellé coupé par la source ; « Reprendre » pose "
            "le titre lu dans l'adresse de sa page, accents et apostrophes à remettre. Les "
            "corrections s'appliquent au prochain nettoyage du SNEP."
        )
        aide.setObjectName("discret")
        aide.setWordWrap(True)
        couche.addWidget(aide)
        surs = sum(1 for x in libelles if not x.suspect)
        self.tous = QCheckBox(f"Montrer aussi les {surs} libellé(s) au « ? » probablement vrai")
        self.tous.setChecked(surs == len(libelles))
        self.tous.toggled.connect(self._filtrer)
        couche.addWidget(self.tous)
        self.table = QTableWidget(len(libelles), len(self._COLONNES))
        self.table.setHorizontalHeaderLabels(self._COLONNES)
        self.table.verticalHeader().setVisible(False)
        for rang, libelle in enumerate(libelles):
            self._remplir(rang, libelle)
        self.table.setColumnWidth(0, 300)
        self.table.setColumnWidth(1, 330)
        self.table.setColumnWidth(3, 220)
        couche.addWidget(self.table, 1)
        boutons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        boutons.button(QDialogButtonBox.StandardButton.Save).setText("Enregistrer")
        boutons.button(QDialogButtonBox.StandardButton.Cancel).setText("Annuler")
        boutons.accepted.connect(self.accept)
        boutons.rejected.connect(self.reject)
        couche.addWidget(boutons)
        self._filtrer()

    def _remplir(self, rang: int, libelle: maintenance.Libelle) -> None:
        corrige = libelle.correction or {}
        # La suggestion ne se pré-remplit pas : enregistrer une seule correction
        # validerait sinon toutes les autres, sans leurs accents.
        valeurs = (
            (corrige.get("artist") or libelle.artiste, libelle.artiste),
            (corrige.get("title") or libelle.titre, libelle.titre),
        )
        for colonne, (texte, d_origine) in enumerate(valeurs):
            item = QTableWidgetItem(texte)
            item.setToolTip(f"Au SNEP : {d_origine}")
            if couleur := presentation.couleur_du_libelle(d_origine):
                item.setForeground(QBrush(QColor(TOKENS[couleur])))
            self.table.setItem(rang, colonne, item)
        correct = QTableWidgetItem()
        correct.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
        correct.setCheckState(Qt.CheckState.Unchecked)
        self.table.setItem(rang, 2, correct)
        if libelle.suggestion:
            self.table.setCellWidget(rang, 3, self._suggestion(rang, *libelle.suggestion))

    def _suggestion(self, rang: int, titre: str, url: str) -> QWidget:
        boite = QWidget()
        h = QHBoxLayout(boite)
        h.setContentsMargins(4, 0, 4, 0)
        reprendre = QPushButton("Reprendre")
        reprendre.setToolTip(titre)
        reprendre.clicked.connect(lambda: self.table.item(rang, 1).setText(titre))
        page = QPushButton("Page")
        page.setToolTip(url)
        page.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(url)))
        h.addWidget(reprendre)
        h.addWidget(page)
        return boite

    def _filtrer(self, *_) -> None:
        for rang, libelle in enumerate(self.libelles):
            self.table.setRowHidden(rang, not (libelle.suspect or self.tous.isChecked()))

    def decisions(self) -> list[maintenance.Decision]:
        """Une ligne inchangée ne décide rien (`enregistrer_libelles`)."""
        return [
            maintenance.Decision(
                libelle.artiste,
                libelle.titre,
                self.table.item(rang, 0).text(),
                self.table.item(rang, 1).text(),
                self.table.item(rang, 2).checkState() is Qt.CheckState.Checked,
            )
            for rang, libelle in enumerate(self.libelles)
        ]


class CarteMaintenance(QWidget):
    """`mettre_en_file` : sans elle (tests, fenêtre seule), rien ne s'écrit."""

    dit = pyqtSignal(str)

    def __init__(
        self, runtime, artist, mettre_en_file: MettreEnFile | None, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.runtime = runtime
        self.artist = artist
        self.mettre_en_file = mettre_en_file
        self.rapports: list[FenetreRapport] = []
        self.setObjectName("carte")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        h = QHBoxLayout(self)
        h.setContentsMargins(14, 10, 14, 10)
        h.addWidget(QLabel("Maintenance"))
        self.source = QComboBox()
        self.source.addItems(list(presentation.PAYS))
        h.addWidget(self.source)
        self.b_valider = self._bouton("Valider le brut", self.valider, "Rapport, sans rien écrire.")
        self.b_nettoyer = self._bouton(
            "Nettoyer…", self.nettoyer, "Aperçu d'abord ; l'application part en file."
        )
        self.b_libelles = self._bouton(
            "Libellés SNEP…", self.corriger_libelles, "Titres cassés ou coupés par la source."
        )
        self.b_audit = self._bouton(
            "Audit SNEP de l'artiste",
            self.auditer,
            "Les certifs SNEP de l'artiste chargé qui ne se rattachent à aucun morceau.",
        )
        self.b_audit.setEnabled(bool(artist is not None and artist.tracks))
        for b in (self.b_valider, self.b_nettoyer, self.b_libelles, self.b_audit):
            h.addWidget(b)
        h.addStretch()

    @staticmethod
    def _bouton(libelle: str, geste: Callable[[], None], infobulle: str) -> QPushButton:
        b = QPushButton(libelle)
        b.setToolTip(infobulle)
        b.clicked.connect(lambda: geste())
        return b

    def _en_fond(
        self, bouton: QPushButton, attente: str, lire: Callable[[], object], fini: Callable
    ) -> None:
        bouton.setEnabled(False)
        self.dit.emit(attente)

        def rappel(resultat) -> None:
            bouton.setEnabled(True)
            fini(resultat)

        def echec(message: str) -> None:
            bouton.setEnabled(True)
            self.dit.emit(message)

        en_fond(lire, rappel, echec, nom="qt:certifs-maintenance")

    def _montrer(self, titre: str, constat: maintenance.Constat, actions=()) -> None:
        self.dit.emit(constat.resume)
        f = FenetreRapport(titre, constat.texte, actions, self.window())
        self.rapports.append(f)
        f.finished.connect(lambda _: self.rapports.remove(f))
        f.show()

    def _en_file(self, args: tuple[str, ...], titre: str, portee: str) -> None:
        if self.mettre_en_file is not None and self.mettre_en_file(args, titre, None, portee):
            self.dit.emit(f"« {titre} » mis en file — suivi dans la liste de tâches.")

    # ── gestes ──
    def valider(self) -> None:
        source = self.source.currentText()

        def fini(constat: maintenance.Constat) -> None:
            actions = []
            if constat.trous:
                actions.append(("Combler les trous…", lambda: self.combler(source, constat.trous)))
            self._montrer(f"Validation — {source}", constat, actions)

        self._en_fond(
            self.b_valider,
            f"Validation du brut {source}…",
            lambda: maintenance.valider(source),
            fini,
        )

    def combler(self, source: str, mois: list[str]) -> None:
        plan = maintenance.plan_de_rattrapage(source, mois)
        if not plan.commandes:
            QMessageBox.information(self, "Certifications", "Aucune période ciblable.")
            return
        self._en_file(("certifs", "combler", source), f"Combler {source}", plan.apercu)

    def nettoyer(self) -> None:
        source = self.source.currentText()

        def fini(constat: maintenance.Constat) -> None:
            actions = []
            if constat.ok and not constat.deja_propre:
                actions.append(
                    (
                        "Appliquer…",
                        lambda: self._en_file(
                            ("certifs", "nettoyer", source),
                            f"Nettoyer {source}",
                            "Le corpus se régénère depuis son brut, sauvegarde faite avant",
                        ),
                    )
                )
            self._montrer(f"Nettoyage — {source} (aperçu)", constat, actions)

        self._en_fond(
            self.b_nettoyer,
            f"Nettoyage de {source} : aperçu…",
            lambda: maintenance.nettoyer(source),
            fini,
        )

    def corriger_libelles(self) -> None:
        def fini(libelles: list[maintenance.Libelle]) -> None:
            if not libelles:
                self.dit.emit("Aucun libellé cassé ou coupé à arbitrer.")
                return
            d = DialogueLibelles(libelles, self.window())
            if d.exec() != QDialog.DialogCode.Accepted:
                return
            corriges, valides = maintenance.enregistrer_libelles(d.decisions())
            self.dit.emit(
                f"{corriges} correction(s), {valides} libellé(s) validé(s) tels quels — "
                "nettoyer le SNEP pour les appliquer."
            )

        self._en_fond(
            self.b_libelles,
            "Lecture des libellés SNEP et de l'index du site…",
            maintenance.libelles_a_corriger,
            fini,
        )

    def auditer(self) -> None:
        artist = self.artist
        titres = [t.title for t in artist.tracks if t.title]
        albums = sorted({t.album for t in artist.tracks if t.album})

        def lire() -> maintenance.Constat:
            noms, ecartes = service.noms_d_audit_pour(self.runtime, artist)
            return maintenance.auditer_artiste(
                artist.name, titres, albums, autres_noms=noms[1:], ecartes=ecartes
            )

        self._en_fond(
            self.b_audit,
            f"Audit des certifs SNEP de {artist.name}…",
            lire,
            lambda constat: self._montrer(f"Audit certifs — {artist.name}", constat),
        )
