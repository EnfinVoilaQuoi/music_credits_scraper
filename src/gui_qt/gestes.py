"""Les gestes sur UN morceau : ✓ / ✖ et crayon de la fiche, et ce que le clic droit
de la table ajoute (saisir, lien YouTube, renommer, parutions, supprimer).

Chaque geste demande d'abord (saisie, choix, confirmation), PUIS écrit par
`services/gestes_fiche` sous le verrou d'écrivain (`ecriture.ecrire`), puis fait
relire l'artiste. Aucune règle ici.
"""

from __future__ import annotations

from collections.abc import Callable

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from src.gui_qt.ecriture import ecrire
from src.gui_qt.pont import en_fond
from src.presentation import format as fmt
from src.services import gestes_fiche
from src.services.gestes_fiche import SaisieInvalide
from src.utils.logger import get_logger

logger = get_logger(__name__)


class DialogueSaisie(QDialog):
    """Titre, BPM, tonalité, durée. Une valeur incomprise se dit DANS la fenêtre, qui
    garde la saisie. Un champ inchangé ou vidé ne s'écrit pas."""

    def __init__(self, track, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Saisie manuelle")
        self.setMinimumWidth(440)
        self.mesures = gestes_fiche.Mesures()
        couche = QVBoxLayout(self)
        champs = QFormLayout()
        self._avant = {
            "titre": track.title or "",
            "bpm": str(track.audio.bpm or ""),
            "tonalite": track.audio.musical_key or "",
            "duree": fmt.duree(track.duration) or "",
        }
        self.champs: dict[str, QLineEdit] = {}
        for cle, libelle, exemple in (
            ("titre", "Titre", ""),
            ("bpm", "BPM", "ex. 95"),
            ("tonalite", "Tonalité", "ex. G# minor, Sol# mineur"),
            ("duree", "Durée", "ex. 3:24 ou 204"),
        ):
            champ = QLineEdit(self._avant[cle])
            champ.setPlaceholderText(exemple)
            self.champs[cle] = champ
            champs.addRow(libelle, champ)
        couche.addLayout(champs)
        self.erreur = QLabel()
        self.erreur.setObjectName("discret")
        self.erreur.setWordWrap(True)
        couche.addWidget(self.erreur)
        couche.addWidget(_boutons(self, "Enregistrer"))

    def _saisi(self, cle: str) -> str:
        texte = self.champs[cle].text().strip()
        return "" if texte == self._avant[cle] else texte

    @property
    def titre(self) -> str:
        return self._saisi("titre")

    def accept(self) -> None:
        try:
            self.mesures = gestes_fiche.lire_mesures(
                self._saisi("bpm"), self._saisi("tonalite"), self._saisi("duree")
            )
        except SaisieInvalide as e:
            self.erreur.setText(str(e))
            return
        super().accept()


class DialogueParution(QDialog):
    """Rattacher à une parution : son titre, et si c'est le disque d'un autre."""

    def __init__(self, track, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Rattacher à une parution")
        self.setMinimumWidth(440)
        couche = QVBoxLayout(self)
        texte = QLabel(
            f"« {track.title} » sera rattaché à ce disque ; son album repère ne change pas."
        )
        texte.setWordWrap(True)
        couche.addWidget(texte)
        champs = QFormLayout()
        self.titre = QLineEdit()
        champs.addRow("Album ou compilation", self.titre)
        self.tiers = QCheckBox("Disque d'un autre artiste (« Aussi présent sur »)")
        champs.addRow("", self.tiers)
        self.credite = QLineEdit()
        self.credite.setPlaceholderText("facultatif")
        self.credite.setEnabled(False)
        self.tiers.toggled.connect(self.credite.setEnabled)
        champs.addRow("Artiste crédité", self.credite)
        couche.addLayout(champs)
        boutons = _boutons(self, "Rattacher")
        ok = boutons.button(QDialogButtonBox.StandardButton.Ok)
        ok.setEnabled(False)
        self.titre.textChanged.connect(lambda t: ok.setEnabled(bool(t.strip())))
        couche.addWidget(boutons)


def _boutons(dialogue: QDialog, libelle: str) -> QDialogButtonBox:
    boutons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
    )
    boutons.button(QDialogButtonBox.StandardButton.Ok).setText(libelle)
    boutons.button(QDialogButtonBox.StandardButton.Cancel).setText("Annuler")
    boutons.accepted.connect(dialogue.accept)
    boutons.rejected.connect(dialogue.reject)
    return boutons


class GestesDuMorceau(QObject):
    """`artiste` rend l'artiste chargé ; `modifie` dit de le relire ; `dit` porte le
    compte rendu (barre d'état)."""

    modifie = pyqtSignal()
    dit = pyqtSignal(str)

    def __init__(
        self,
        runtime,
        artiste: Callable[[], object],
        sauvegarder: Callable[[str], object],
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self.runtime = runtime
        self.dm = runtime.data_manager
        self.artiste = artiste
        #: Sauvegarde de la base avant une suppression (injectée : un test ne copie
        #: jamais la vraie base).
        self.sauvegarder = sauvegarder
        self.fenetre = parent

    # ── le clic droit ──
    def completer_le_menu(self, menu: QMenu, track, parutions: list[dict]) -> None:
        """Ce que le clic droit de CustomTkinter proposait en plus. Une entrée sans
        objet est grisée. `parutions` : `get_track_releases`, lues par l'appelant."""
        confirmees = [p for p in parutions if p.get("status", "confirmed") == "confirmed"]
        proposees = [p for p in parutions if p.get("status") == "suggested"]
        menu.addSeparator()
        menu.addAction("Saisir titre, BPM, tonalité, durée…", lambda: self.saisir(track))
        menu.addAction("Lien YouTube…", lambda: self.lien_youtube(track))
        menu.addSeparator()
        menu.addAction("Rattacher à une parution…", lambda: self.rattacher(track))
        for libelle, geste, choix in (
            ("Retirer d'une parution…", self.retirer, parutions),
            ("Définir l'album repère…", self.album_repere, confirmees),
            ("Confirmer une parution proposée…", self.confirmer_parution, proposees),
        ):
            action = menu.addAction(libelle, lambda g=geste, c=choix: g(track, c))
            action.setEnabled(bool(choix))
        menu.addSeparator()
        menu.addAction("Supprimer définitivement…", lambda: self.supprimer(track))

    # ── écrire, puis dire ──
    def ecrire(self, action: Callable[[], object], compte_rendu: str = "") -> bool:
        """Fait `action` sous le verrou. Son échec se montre, et rien n'est relu si
        l'écriture n'a pas eu lieu."""
        rendu: list[object] = []
        try:
            fait = ecrire(
                self.fenetre, self.dm.db_path, self.artiste().name, lambda: rendu.append(action())
            )
        except (SaisieInvalide, LookupError, ValueError, RuntimeError, OSError) as e:
            logger.warning(f"Geste non fait : {e}")
            QMessageBox.warning(self.fenetre, "Rien n'est fait", str(e))
            # Une partie a pu s'écrire avant l'échec : l'écran suit la base.
            self.modifie.emit()
            return False
        if fait:
            self.dit.emit(rendu[0] if isinstance(rendu[0], str) else compte_rendu)
            self.modifie.emit()
        return fait

    def _choisir(self, titre: str, texte: str, parutions: list[dict]) -> dict | None:
        """Une parution dans une liste : titre, année, artiste crédité."""
        libelles = []
        for p in parutions:
            details = [str(p["release_date"])[:4] if p.get("release_date") else ""]
            details.append(p.get("credited_artist_name") or "")
            suite = ", ".join(d for d in details if d)
            libelles.append(f"{p['title']} ({suite})" if suite else p["title"])
            if libelles.count(libelles[-1]) > 1:  # deux éditions au même titre
                libelles[-1] += f" #{p['id']}"
        choix, ok = QInputDialog.getItem(self.fenetre, titre, texte, libelles, 0, False)
        return parutions[libelles.index(choix)] if ok and choix in libelles else None

    # ── la fiche ──
    def sur_geste(self, ligne, geste, action: str) -> None:
        """Un clic sur ✓, ✖ ou un carré décidé."""
        from src.presentation.formations import Decision

        track, artiste = ligne.track, self.artiste()
        if action == "confirmer":
            self.ecrire(lambda: gestes_fiche.confirmer(self.dm, track, geste.nature, geste.valeur))
        elif action == "refuser":
            self.ecrire(
                lambda: gestes_fiche.refuser(self.dm, artiste, track, geste.nature, geste.valeur)
            )
        else:
            refuse = geste.etat is Decision.REFUSE
            self.ecrire(
                lambda: gestes_fiche.retablir(
                    self.dm, track, geste.nature, geste.valeur, etait_refuse=refuse
                )
            )

    def saisir(self, track) -> None:
        d = DialogueSaisie(track, self.fenetre)
        if d.exec() != QDialog.DialogCode.Accepted or not (d.titre or d.mesures):
            return

        self.ecrire(lambda: gestes_fiche.saisir(self.dm, track, d.titre, d.mesures))

    def lien_youtube(self, track) -> None:
        """Le lien en place, sinon le meilleur de la recherche (en fond)."""

        def demander(propose: object = "") -> None:
            url, ok = QInputDialog.getText(
                self.fenetre,
                "Lien YouTube",
                f"« {track.title} »\n\nCollez ou validez le lien du morceau. La valeur proposée "
                "peut venir de la recherche : vérifiez qu'elle est bien CE morceau.\n"
                "Vide : retour à la recherche.",
                QLineEdit.EchoMode.Normal,
                str(propose or ""),
            )
            if ok and url.strip() != (track.youtube_url or ""):
                self.ecrire(
                    lambda: gestes_fiche.poser_lien_youtube(self.dm, track, url),
                    f"Lien YouTube de « {track.title} » enregistré",
                )

        if track.youtube_url:
            demander(track.youtube_url)
            return
        self.dit.emit(f"Recherche du lien YouTube de « {track.title} »…")
        nom = self.artiste().name
        en_fond(
            lambda: gestes_fiche.lien_propose(track, nom),
            demander,
            lambda _message: demander(),
            nom="qt:lien-youtube",
        )

    # ── parutions ──
    def rattacher(self, track) -> None:
        d = DialogueParution(track, self.fenetre)
        if d.exec() != QDialog.DialogCode.Accepted:
            return
        titre, tiers = d.titre.text().strip(), d.tiers.isChecked()
        credite = d.credite.text() if tiers else ""
        self.ecrire(
            lambda: gestes_fiche.rattacher_parution(
                self.dm, track, titre, tiers=tiers, credite=credite
            ),
            f"« {track.title} » rattaché à « {titre} »",
        )

    def retirer(self, track, parutions: list[dict]) -> None:
        choisie = self._choisir(
            "Retirer d'une parution",
            f"« {track.title} » quitte ce disque, et n'y reviendra pas aux prochains runs :",
            parutions,
        )
        if choisie is None:
            return
        remplacement = None
        candidates = gestes_fiche.remplacantes(parutions, choisie["id"], track.album)
        if candidates:
            autre = self._choisir(
                "Album repère",
                f"« {choisie['title']} » est l'album repère du morceau. Son remplaçant :",
                candidates,
            )
            if autre is None:
                return
            remplacement = autre["id"]
        self.ecrire(
            lambda: gestes_fiche.retirer_parution(
                self.dm, self.artiste(), track, choisie, remplacement
            )
        )

    def album_repere(self, track, parutions: list[dict]) -> None:
        choisie = self._choisir(
            "Album repère", f"L'album affiché pour « {track.title} » :", parutions
        )
        if choisie is None:
            return
        self.ecrire(
            lambda: _reussi(
                self.dm.set_track_reference_release(track.id, choisie["id"]),
                f"Album repère de « {track.title} » : « {choisie['title']} »",
            )
        )

    def confirmer_parution(self, track, parutions: list[dict]) -> None:
        choisie = self._choisir(
            "Confirmer une parution", f"« {track.title} » est bien sur :", parutions
        )
        if choisie is None:
            return
        self.ecrire(
            lambda: _reussi(
                self.dm.confirm_release_suggestion(track.id, choisie["id"]),
                f"« {choisie['title']} » confirmée",
            )
        )

    # ── suppression ──
    def supprimer(self, track) -> None:
        r = QMessageBox.warning(
            self.fenetre,
            "Supprimer le morceau",
            f"Supprimer définitivement « {track.title} » ?\n\nLe morceau, ses crédits et ses "
            "données partent de la base, et la discographie ne le recréera pas. Une sauvegarde "
            "de la base est faite avant.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if r != QMessageBox.StandardButton.Yes:
            return
        self.ecrire(
            lambda: gestes_fiche.supprimer(
                self.dm,
                self.runtime.deleted,
                self.artiste(),
                track,
                lambda: self.sauvegarder("suppression_morceau"),
            ),
            f"« {track.title} » supprimé",
        )


def _reussi(fait: bool, compte_rendu: str) -> str:
    """Un écrivain qui rend `False` a journalisé pourquoi : ça se montre."""
    if not fait:
        raise RuntimeError("Changement impossible (voir le journal).")
    return compte_rendu
