"""Un seul run qui ÉCRIT à la fois dans la fenêtre CustomTkinter.

Discographie, identité, crédits, enrichissement et streams ne désactivaient que
LEUR bouton : deux runs pouvaient écrire les mêmes fiches ensemble, et
l'observabilité, qui tient UNE pile (artiste, flux, morceau) par process,
attribuait les échecs de l'un à la fiche de l'autre (G4 de la revue du
2026-12-22). Même contrat que `gui_qt.pont.Taches`.

`reserver` se fait sur le fil Tk, juste avant de lancer ; `rendre` dans le
`finally` du worker, quel que soit le fil.
"""

from tkinter import messagebox

from src.utils.logger import get_logger

logger = get_logger(__name__)


def occupe(app) -> bool:
    """Un run est en cours : le dit à l'utilisateur, et rend True."""
    if not app.run_en_cours:
        return False
    logger.info(f"Action refusée : « {app.run_en_cours} » est déjà en cours")
    messagebox.showinfo(
        "Run en cours",
        f"« {app.run_en_cours} » est en cours et écrit dans la base.\n"
        "Attendre sa fin avant de continuer.",
    )
    return True


def reserver(app, nom: str) -> bool:
    """Prend la place du run `nom` ; False (et le dit) si un autre l'occupe."""
    if occupe(app):
        return False
    app.run_en_cours = nom
    app._update_buttons_state()
    return True


def rendre(app) -> None:
    """Le run est fini : les boutons reviennent à l'état de l'artiste affiché."""
    app.run_en_cours = None
    app.root.after(0, app._update_buttons_state)
