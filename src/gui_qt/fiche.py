"""La fiche d'un morceau — UN widget, posé dans le panneau latéral (qui suit la
sélection) ou dans une fenêtre détachée (double-clic). Son contenu vient de
`presentation.fiche` ; ✓, ✖ et le crayon n'écrivent rien ici : ils le DEMANDENT
(`geste_demande`, `saisie_demandee`), et `gui_qt.gestes` écrit.
"""

from __future__ import annotations

import html
from collections.abc import Callable

from PyQt6.QtCore import QSize, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from src.gui_qt import icones
from src.gui_qt.formations import bouton_decision
from src.gui_qt.theme import TOKENS
from src.presentation import fiche as presentation_fiche
from src.presentation.fiche import Fiche, Geste, Onglet, Section
from src.presentation.formations import Decision

_LOGOS = {
    "genius": ("brand-genius", "genius"),
    "spotify": ("brand-spotify", "spotify"),
    "youtube": ("brand-youtube", "youtube"),
}


def _lien(texte: str, url: str | None) -> str:
    t = html.escape(texte)
    if not url:
        return t
    return f'<a style="color:{TOKENS["texte_doux"]}" href="{html.escape(url)}">{t}</a>'


def _label(texte: str, *, discret: bool = False, riche: bool = False) -> QLabel:
    lbl = QLabel(texte)
    lbl.setWordWrap(True)
    lbl.setTextInteractionFlags(
        Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.LinksAccessibleByMouse
    )
    if riche:
        lbl.setTextFormat(Qt.TextFormat.RichText)
        lbl.setOpenExternalLinks(True)
    else:
        lbl.setTextFormat(Qt.TextFormat.PlainText)
    if discret:
        lbl.setObjectName("discret")
    return lbl


#: Ce que demande un clic : (geste, « confirmer » | « refuser » | « retablir »).
SurGeste = Callable[[Geste, str], None]

_TAILLE_CARRE = 24


def _carres(geste: Geste, sur_geste: SurGeste) -> QWidget:
    """À décider : ✓ et ✖ pleins ; décidé : le seul carré choisi, en contour, à sa
    place (convention de la fenêtre Alias • Formations)."""
    boite = QWidget()
    h = QHBoxLayout(boite)
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(4)

    def carre(oui: bool, plein: bool, infobulle: str, action: str) -> None:
        b = bouton_decision(oui, plein, infobulle, _TAILLE_CARRE)
        b.clicked.connect(lambda: sur_geste(geste, action))
        h.addWidget(b)

    if geste.etat is Decision.CONFIRME:
        carre(True, False, "Confirmé — clic : rétablir", "retablir")
        h.addSpacing(_TAILLE_CARRE + 4)
    elif geste.etat is Decision.REFUSE:
        h.addSpacing(_TAILLE_CARRE + 4)
        carre(False, False, "Refusé — clic : lever le refus", "retablir")
    else:
        if geste.confirmable:
            carre(True, True, "C'est le bon", "confirmer")
        else:
            h.addSpacing(_TAILLE_CARRE + 4)
        carre(False, True, "Ce n'est pas ce morceau (ne reviendra pas)", "refuser")
    return boite


def _section(section: Section, sur_geste: SurGeste | None = None) -> QWidget:
    cadre = QFrame()
    couche = QVBoxLayout(cadre)
    couche.setContentsMargins(16, 12, 16, 12)
    titre = QHBoxLayout()
    if section.icone:
        ic = QLabel()
        ic.setPixmap(icones.pixmap(section.icone, TOKENS["accent"], 20))
        titre.addWidget(ic)
    t = QLabel(f"<b>{html.escape(section.titre)}</b>")
    t.setStyleSheet("font-size: 13pt;")
    titre.addWidget(t)
    titre.addStretch()
    couche.addLayout(titre)

    if not section.entrees and not section.texte and section.vide:
        couche.addWidget(_label(section.vide, discret=True))

    techniques = any(e.source or e.date for e in section.entrees)
    if techniques:
        grille = QGridLayout()
        grille.setHorizontalSpacing(16)
        for rang, e in enumerate(section.entrees):
            grille.addWidget(_label(e.libelle, discret=e.discret), rang, 0)
            grille.addWidget(_label(_lien(e.valeur, e.url), riche=True), rang, 1)
            grille.addWidget(_label(e.source, discret=True), rang, 2)
            grille.addWidget(_label(e.date, discret=True), rang, 3)
            if e.geste is not None and sur_geste is not None:
                grille.addWidget(_carres(e.geste, sur_geste), rang, 4)
        grille.setColumnStretch(1, 1)
        couche.addLayout(grille)
    else:
        for e in section.entrees:
            texte = e.libelle + (f" — {e.valeur}" if e.valeur else "")
            lbl = _label(_lien(texte, e.url), discret=e.discret, riche=True)
            if e.discret:
                lbl.setContentsMargins(12, 0, 0, 0)
            if e.geste is None or sur_geste is None:
                couche.addWidget(lbl)
                continue
            rangee = QHBoxLayout()
            rangee.addWidget(lbl, 1)
            rangee.addWidget(_carres(e.geste, sur_geste))
            couche.addLayout(rangee)
    if section.texte:
        couche.addWidget(_label(section.texte))
    return cadre


def _bande(texte: str, saisir: Callable[[], None] | None) -> QWidget:
    """La bande violette d'un onglet, et le crayon de la saisie manuelle."""
    bandeau = QLabel(texte)
    bandeau.setObjectName("bandeau")
    bandeau.setWordWrap(True)
    if saisir is None:
        return bandeau
    crayon = QToolButton()
    crayon.setObjectName("discret")
    crayon.setIcon(icones.icone("pencil", TOKENS["texte_sur_accent"], 18))
    crayon.setIconSize(QSize(18, 18))
    crayon.setToolTip("Saisir le titre, le BPM, la tonalité ou la durée")
    crayon.setAccessibleName("Saisie manuelle")
    crayon.clicked.connect(lambda: saisir())
    bande = QWidget()
    bande.setObjectName("bande")
    bande.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    bande.setStyleSheet(f"QWidget#bande {{ background: {TOKENS['cadre']}; }}")
    bande.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
    h = QHBoxLayout(bande)
    h.setContentsMargins(0, 0, 8, 0)
    h.addWidget(bandeau, 1)
    h.addWidget(crayon)
    return bande


def _onglet(
    onglet: Onglet,
    sur_geste: SurGeste | None = None,
    saisir: Callable[[], None] | None = None,
) -> QWidget:
    page = QWidget()
    couche = QVBoxLayout(page)
    couche.setContentsMargins(0, 0, 0, 0)
    couche.setSpacing(0)
    couche.addWidget(_bande(onglet.bandeau, saisir))
    defile = QScrollArea()
    defile.setWidgetResizable(True)
    contenu = QWidget()
    contenu.setObjectName("carte")
    interieur = QVBoxLayout(contenu)
    for section in onglet.sections:
        interieur.addWidget(_section(section, sur_geste))
    interieur.addStretch()
    defile.setWidget(contenu)
    couche.addWidget(defile, 1)
    return page


class VueFiche(QWidget):
    """En-tête, liens, onglets, pied de statut. `afficher(None)` vide la fiche.
    Sans `decisions` (lecture de ce qui est tranché), elle est en lecture seule."""

    #: (ligne, `Geste`, « confirmer » | « refuser » | « retablir »)
    geste_demande = pyqtSignal(object, object, str)
    saisie_demandee = pyqtSignal(object)

    def __init__(self, parent=None, contexte_versions=None, decisions=None) -> None:
        super().__init__(parent)
        self.ligne = None
        #: track -> `gestes_fiche.Decisions`, lue en base.
        self.decisions = decisions
        self._onglet_courant = 0
        #: track -> (éditions, fiches chargées), pour l'onglet Versions ; posé par
        #: la fenêtre, qui seule connaît la base et la discographie chargée.
        self.contexte_versions = contexte_versions
        self.couche = QVBoxLayout(self)
        self.couche.setContentsMargins(8, 8, 8, 8)
        self.titre = QLabel()
        self.titre.setStyleSheet("font-size: 15pt; font-weight: 600;")
        self.entete = QWidget()
        self.entete.setObjectName("carte")
        self.grille = QGridLayout(self.entete)
        self.grille.setContentsMargins(16, 8, 16, 8)
        self.liens = QHBoxLayout()
        self.onglets = QTabWidget()
        self.onglets.currentChanged.connect(self._memoriser_onglet)
        self.pied = QLabel()
        self.pied.setObjectName("bandeau")
        self.pied.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.vide = _label("Sélectionnez un morceau pour voir sa fiche.", discret=True)
        for w in (self.titre, self.entete):
            self.couche.addWidget(w)
        self.couche.addLayout(self.liens)
        self.couche.addWidget(self.onglets, 1)
        self.couche.addWidget(self.pied)
        self.couche.addWidget(self.vide)
        self.afficher(None)

    def _memoriser_onglet(self, i: int) -> None:
        if i >= 0:
            self._onglet_courant = i

    def _vider(self, couche) -> None:
        while couche.count():
            item = couche.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    def afficher(self, ligne) -> None:
        """Affiche la fiche d'une `LigneMorceau` (ou rien)."""
        self.ligne = ligne
        visible = ligne is not None
        for w in (self.titre, self.entete, self.onglets, self.pied):
            w.setVisible(visible)
        self.vide.setVisible(not visible)
        if not visible:
            return
        # Une fiche sans ligne en base n'a rien à trancher ni à saisir.
        modifiable = self.decisions is not None and ligne.track.id is not None
        editions, fiches = (
            self.contexte_versions(ligne.track) if self.contexte_versions else ((), ())
        )
        f: Fiche = presentation_fiche.construire(
            ligne.track,
            ligne.constat,
            ligne.contenu_dans,
            editions,
            fiches,
            cache_dans=ligne.cache_dans,
            **({"decisions": self.decisions(ligne.track)} if modifiable else {}),
        )
        self.titre.setText(f.titre)
        self._vider(self.grille)
        moitie = (len(f.entete) + 1) // 2
        for i, e in enumerate(f.entete):
            colonne, rang = divmod(i, moitie)
            self.grille.addWidget(_label(f"{e.libelle} :", discret=True), rang, colonne * 2)
            self.grille.addWidget(_label(e.valeur or "—"), rang, colonne * 2 + 1)
        self._vider(self.liens)
        for lien in f.liens:
            nom, couleur = _LOGOS[lien.libelle]
            ic = QLabel()
            ic.setPixmap(icones.pixmap(nom, TOKENS[couleur], 20))
            self.liens.addWidget(ic)
            self.liens.addWidget(_label(_lien(lien.valeur, lien.url), riche=True))
            self.liens.addSpacing(12)
        self.liens.addStretch()
        courant = self._onglet_courant
        self.onglets.blockSignals(True)
        self.onglets.clear()
        for onglet in f.onglets:
            page = (
                _onglet(
                    onglet,
                    lambda g, action, x=ligne: self.geste_demande.emit(x, g, action),
                    lambda x=ligne: self.saisie_demandee.emit(x),
                )
                if modifiable
                else _onglet(onglet)
            )
            self.onglets.addTab(page, onglet.titre)
        self.onglets.setCurrentIndex(min(courant, self.onglets.count() - 1))
        self.onglets.blockSignals(False)
        self.pied.setText(f.pied)


class FenetreFiche(QDialog):
    """La fiche détachée (double-clic, Entrée avec la touche Maj)."""

    def __init__(self, ligne, parent=None, contexte_versions=None, decisions=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Détails • {ligne.track.title}")
        self.resize(780, 900)
        self.setModal(False)
        couche = QVBoxLayout(self)
        couche.setContentsMargins(0, 0, 0, 0)
        self.vue = VueFiche(self, contexte_versions, decisions)
        couche.addWidget(self.vue)
        self.vue.afficher(ligne)
        from src.gui_qt.fenetres_windows import colorer_barre_titre

        colorer_barre_titre(self, TOKENS["cadre"], TOKENS["texte_sur_accent"])
