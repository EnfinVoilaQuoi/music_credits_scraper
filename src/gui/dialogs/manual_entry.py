"""Dialogues de saisie manuelle par morceau (BPM/key, lien YouTube, renommage)"""

from tkinter import messagebox

import customtkinter as ctk

from src.gui import helpers
from src.services import gestes_fiche
from src.utils.corrections_fiches import memoriser_titre_accepte
from src.utils.logger import get_logger
from src.utils.youtube_integration import (
    clear_youtube_link,
    set_youtube_link,
    youtube_integration,
)
from src.utils.youtube_utils import artiste_de_recherche

logger = get_logger(__name__)


def manual_audio_entry(app, index: int):
    """Saisie manuelle BPM / Tonalité / Durée (source 'manual') — UN dialogue.

    Pour les morceaux hors de portée des sources auto : valeurs relevées
    sur Sonoteller ou un autre outil.
    Tonalité EN ou FR ("G# minor", "Sol# mineur"…). Durée "3:24" ou secondes.
    """
    try:
        track = app.current_artist.tracks[index]
    except (IndexError, TypeError):
        return

    _dur = track.duration
    _dur_init = f"{_dur // 60}:{_dur % 60:02d}" if isinstance(_dur, int) and _dur else ""

    # Dialogue unique à 3 champs
    dlg = ctk.CTkToplevel(app.root)
    dlg.title("Saisie manuelle — BPM / Tonalité / Durée")
    dlg.geometry("460x420")
    dlg.minsize(460, 420)
    dlg.transient(app.root)
    dlg.grab_set()

    ctk.CTkLabel(dlg, text=f"« {track.title} »", font=("Arial", 13, "bold")).pack(pady=(15, 10))

    fields = ctk.CTkFrame(dlg, fg_color="transparent")
    fields.pack(fill="x", padx=25)

    def _row(label, value, hint):
        ctk.CTkLabel(fields, text=label, anchor="w").pack(fill="x", pady=(8, 0))
        e = ctk.CTkEntry(fields, placeholder_text=hint)
        if value:
            e.insert(0, value)
        e.pack(fill="x")
        return e

    bpm_entry = _row("BPM", str(track.audio.bpm) if track.audio.bpm else "", "ex. 95")
    key_entry = _row("Tonalité", track.audio.musical_key or "", "ex. G# minor / Sol# mineur")
    dur_entry = _row("Durée", _dur_init, "ex. 3:24 ou 204")

    _result = {"ok": False}

    def _submit():
        _result["ok"] = True
        _result["bpm"] = bpm_entry.get()
        _result["key"] = key_entry.get()
        _result["dur"] = dur_entry.get()
        dlg.destroy()

    btns = ctk.CTkFrame(dlg, fg_color="transparent")
    btns.pack(pady=15)
    ctk.CTkButton(btns, text="Enregistrer", command=_submit).pack(side="left", padx=5)
    ctk.CTkButton(btns, text="Annuler", fg_color="gray", command=dlg.destroy).pack(
        side="left", padx=5
    )

    dlg.wait_window()
    if not _result["ok"]:
        return

    try:
        mesures = gestes_fiche.lire_mesures(_result["bpm"], _result["key"], _result["dur"])
    except gestes_fiche.SaisieInvalide as e:
        messagebox.showerror("Saisie manuelle", str(e))
        return
    if not mesures:
        return
    try:
        gestes_fiche.saisir_mesures(app.data_manager, track, mesures)
        app._populate_tracks_table()
    except Exception as e:
        logger.error(f"Saisie manuelle échouée: {e}")
        messagebox.showerror("Saisie manuelle", f"Sauvegarde échouée : {e}")


def manual_youtube_link(app, index: int):
    """Définit/valide manuellement le lien YouTube d'un morceau.

    Propose le lien en base (Genius/persisté) ou le meilleur résultat de
    recherche comme valeur pré-remplie ; l'utilisateur colle/valide. Stocké
    en source 'manual' (priorité maximale : ni la recherche ni Genius ne
    l'écrasent — choix explicite). Sert notamment aux feats dont la
    recherche auto reste sous le seuil de confiance (ex. Lundi de Pâques).
    """
    from tkinter import simpledialog

    try:
        track = app.current_artist.tracks[index]
    except (IndexError, TypeError):
        return

    proposed = track.youtube_url
    if not proposed:
        # Proposer le meilleur résultat de recherche (même sous le seuil)
        try:
            artist_name = track.artist.name if track.artist else app.current_artist.name
            res = youtube_integration.get_youtube_link_for_track(
                artiste_de_recherche(track, artist_name),
                track.title,
                track.album,
                helpers.get_release_year_safely(track),
            )
            if res.get("type") == "direct" and res.get("url"):
                proposed = res["url"]
        except Exception:
            pass

    url = simpledialog.askstring(
        "Lien YouTube",
        f"« {track.title} »\n\nColle ou valide le lien YouTube du morceau\n"
        "(la valeur proposée vient de la recherche auto — vérifie qu'elle\n"
        "correspond bien AU MORCEAU avant de valider) :",
        initialvalue=proposed or "",
        parent=app.root,
    )
    if url is None:
        return
    url = url.strip()

    if not url:
        # Vider = repasser en recherche live (source effacée)
        clear_youtube_link(app.data_manager, track)
    elif not set_youtube_link(app.data_manager, track, url):
        messagebox.showerror("Lien YouTube", f"Lien YouTube invalide : {url!r}")
        return
    app._populate_tracks_table()


def rename_track(app, index: int):
    """Renomme un morceau en base (ex. aligner « Matrix (Intro) » sur Kworb « Matrix »)."""
    from tkinter import simpledialog

    try:
        track = app.current_artist.tracks[index]
    except (IndexError, TypeError):
        return
    new_title = simpledialog.askstring(
        "Renommer le morceau",
        f"Nouveau titre pour « {track.title} » :",
        initialvalue=track.title,
        parent=app.root,
    )
    if not new_title or new_title.strip() == track.title:
        return
    if app.data_manager.rename_track(track.id, new_title.strip()):
        track.title = new_title.strip()
        memoriser_titre_accepte(track)
        logger.info(f"🏷️ Renommé : #{track.id} → '{track.title}'")
        app._populate_tracks_table()
    else:
        messagebox.showerror(
            "Renommer",
            "Échec : un morceau porte peut-être déjà ce titre (titre unique par artiste).",
        )
