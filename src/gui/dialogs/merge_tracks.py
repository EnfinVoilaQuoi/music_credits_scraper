"""Fusion de deux morceaux cochés (clic droit → 🔀 Fusionner).

Cas nominal (doublon pur, mêmes données) : fusion DIRECTE, sans dialogue.
Le dialogue de résolution n'apparaît QUE si des champs remplis diffèrent
entre les deux fiches — l'utilisateur choisit alors la fiche qui gagne.

La fiche gardée est complétée avec les champs qui lui manquent, ses crédits
sont enrichis de ceux de l'autre (sans doublons — cf. data_manager.merge_tracks),
et la fusion est consignée (`corrections_fiches.memoriser_fusion`) pour que le
doublon ne revienne pas au prochain import de discographie.
Backup DB systématique AVANT la fusion (règle projet).
"""

from tkinter import messagebox

import customtkinter as ctk

from src.gui.dialogs import report
from src.utils.logger import get_logger

logger = get_logger(__name__)

# Champs comparés (conflit = les DEUX remplis ET différents) puis complétés.
# Phase 5 : les champs regroupés en sous-objets sont désignés par un CHEMIN
# POINTÉ (`audio.bpm`, `lyrics.text`…) — cf. `_get`/`_set`. Sans ça, l'ancien
# `getattr(t, "bpm")` plat renvoyait None (aucun __getattr__ de compat) → conflit
# jamais détecté, recopie jamais faite.
_FIELDS = [
    ("title", "Titre"),
    ("album", "Album"),
    ("track_number", "N° piste"),
    ("release_date", "Date de sortie"),
    ("audio.bpm", "BPM"),
    ("audio.musical_key", "Tonalité"),
    ("duration", "Durée"),
    ("spotify_id", "Spotify ID"),
    ("isrc", "ISRC"),
    ("discogs_id", "Discogs ID"),
    ("youtube_url", "Lien YouTube"),
]
# Identité : comparée et montrée, mais recopiée par `merge_tracks` SEUL, qui lit
# les refus. Recopiée ici, un ID refusé revenait sur la fiche gardée (2026-12-22).
_IDENTITE = ("spotify_id", "isrc", "discogs_id", "youtube_url", "youtube_url_source")
# Champs volumineux : comparés par contenu mais affichés par longueur
_TEXT_FIELDS = [("lyrics.text", "Paroles (texte)"), ("lyrics.synced", "Paroles synchronisées")]
# Champs recopiés silencieusement si manquants sur la fiche gardée
_FILL_ONLY = [
    "audio.key",
    "audio.mode",
    "audio.bpm_source",
    "audio.key_mode_source",
    "lyrics.source",
    "lyrics.synced_source",
    "lyrics.synced_confidence",
    "lyrics.scraped_at",
    "youtube_url_source",
    "anecdotes",
    "lyrics.present",
    "genius_url",
    # Les vues YouTube Music, recopiées si la fiche gardée n'en a pas.
    #
    # `merge_tracks` ré-arbitre les streams SPOTIFY depuis les observations, mais
    # `ytm_streams` n'est arbitré par personne — aucune autre source ne publie de
    # compteur YTM — donc rien ne le remet d'aplomb après une fusion. Mesuré le
    # 2026-09-08 sur le doublon Josman « BOSS »/« Boss » : garder la ligne à
    # 66 vues aurait perdu les 68 182 de l'autre, en silence.
    #
    # Le recopier ICI rend l'erreur IMPOSSIBLE plutôt que de demander à
    # l'utilisateur de se souvenir laquelle des deux lignes garder.
    "streams.ytm_streams",
    "streams.ytm_streams_updated",
]

# Champs TRI-ÉTAT : seul `None` est une absence.
#
# Ils étaient dans `_FILL_ONLY`, dont le test d'absence est `in (None, "", False)`
# — or `False` y est une VALEUR (« des paroles ont été trouvées », « le morceau
# est sorti »), pas un vide. Une fiche gardée disant « 0 » se faisait donc
# écraser par le « 1 » de l'autre : on pouvait obtenir des PAROLES et un constat
# d'instrumental sur la même ligne, contradiction qui n'existe nulle part en base
# (mesuré le 2026-09-23 : 0 cas sur 9 766). C'est le piège que le tri-état existe
# précisément pour éviter, refait dans le code qui le consomme.
_FILL_TRI_ETAT = [
    "lyrics.instrumental",
    "unreleased",  # e34 — le dialogue l'ignorait complètement
]


def _get(obj, path):
    """Lit un attribut éventuellement niché (`"audio.bpm"` → `obj.audio.bpm`)."""
    for part in path.split("."):
        obj = getattr(obj, part)
    return obj


def _set(obj, path, value):
    """Écrit un attribut éventuellement niché (`"audio.bpm"` → `obj.audio.bpm = …`)."""
    parts = path.split(".")
    for part in parts[:-1]:
        obj = getattr(obj, part)
    setattr(obj, parts[-1], value)


def _norm(v):
    """None si vide ; sinon représentation comparable (dates → YYYY-MM-DD,
    nombres → float pour éviter les faux conflits '105' vs '105.0')."""
    if v is None:
        return None
    s = str(v).strip()
    if not s or s.lower() in ("none", "null"):
        return None
    try:
        return float(s)
    except ValueError:
        pass
    if len(s) >= 10 and s[4:5] == "-":  # date/datetime ISO → jour seul
        return s[:10]
    return s


def _find_conflicts(t1, t2):
    """[(libellé, valeur_affichée_A, valeur_affichée_B)] pour les champs où
    les deux fiches ont une valeur ET qu'elle diffère.

    Titre et album sont comparés via le normaliseur UNIFIÉ (title_matching) :
    deux doublons réels diffèrent presque toujours par la casse/ponctuation
    (« My Love (Acoustic) » vs « My love [acoustic] ») — sans ça, le dialogue
    apparaîtrait à chaque fusion. « Matrix (Intro) » vs « Matrix » reste un
    conflit (descripteur conservé) : c'est peut-être deux morceaux distincts."""
    from src.utils.title_matching import normalize_title

    conflicts = []
    for attr, label in _FIELDS:
        a, b = _norm(_get(t1, attr)), _norm(_get(t2, attr))
        if a is not None and b is not None and a != b:
            if attr in ("title", "album") and normalize_title(str(a)) == normalize_title(str(b)):
                continue  # variante de casse/ponctuation → même chose
            conflicts.append((label, _get(t1, attr), _get(t2, attr)))
    for attr, label in _TEXT_FIELDS:
        a, b = _get(t1, attr) or "", _get(t2, attr) or ""
        if a.strip() and b.strip() and a.strip() != b.strip():
            conflicts.append((label, f"présentes ({len(a)} car.)", f"présentes ({len(b)} car.)"))
    return conflicts


def _score(t):
    """Nombre de champs remplis — sert à choisir la fiche gardée par défaut."""
    return sum(1 for attr, _ in _FIELDS + _TEXT_FIELDS if _norm(_get(t, attr)) is not None)


def merge_selected_tracks(app):
    """Point d'entrée du clic droit : fusionne les 2 morceaux cochés."""
    # La sélection porte des IDENTIFIANTS (2026-09-22) : un morceau non
    # enregistré n'est plus cochable, la garde `not t.id` devient impossible à
    # déclencher — elle reste, elle ne coûte rien et documente l'exigence.
    par_id = {t.id: t for t in (app.current_artist.tracks or []) if t.id is not None}
    coches = [par_id[i] for i in sorted(app.selected_tracks) if i in par_id]
    if len(coches) != 2:
        messagebox.showwarning("Fusion", "Cochez exactement 2 morceaux à fusionner (colonne ☑).")
        return
    fusionner_paire(app, *coches)


def fusionner_paire(app, t1, t2):
    """Fusionne DEUX fiches données — point d'entrée partagé par le clic droit
    et le panneau « À trancher » (doublons)."""
    if not t1.id or not t2.id:
        messagebox.showwarning("Fusion", "Les deux morceaux doivent être sauvegardés en base.")
        return

    # Fiche gardée par défaut : la plus remplie ; à égalité, la plus ancienne (ID bas)
    if (_score(t2), -(t2.id or 0)) > (_score(t1), -(t1.id or 0)):  # noqa: SIM108
        default_keep = t2
    else:
        default_keep = t1

    conflicts = _find_conflicts(t1, t2)
    if not conflicts:
        # Doublon pur : fusion directe, pas de dialogue (choix utilisateur)
        _do_merge(app, default_keep, t2 if default_keep is t1 else t1)
    else:
        _ConflictDialog(app, t1, t2, conflicts, default_keep)


def _do_merge(app, keep, other):
    # 1. Backup AVANT toute opération destructive (règle projet)
    try:
        from src.utils.database_backup import DatabaseBackupManager

        DatabaseBackupManager(db_path=str(app.data_manager.db_path)).create_backup(
            "before_merge_tracks"
        )
    except Exception as e:
        logger.warning(f"Backup avant fusion impossible: {e}")
        if not messagebox.askyesno(
            "Fusion", "Le backup préalable a échoué.\nFusionner quand même ?"
        ):
            return

    # 2. Compléter les champs manquants de la fiche gardée depuis l'autre
    for attr, _label in _FIELDS + _TEXT_FIELDS:
        if attr in _IDENTITE:
            continue
        if _norm(_get(keep, attr)) is None and _norm(_get(other, attr)) is not None:
            _set(keep, attr, _get(other, attr))
    for attr in _FILL_ONLY:
        if attr in _IDENTITE:
            continue
        kv = _get(keep, attr)
        if kv in (None, "", False) and _get(other, attr) not in (None, "", False):
            _set(keep, attr, _get(other, attr))
    for attr in _FILL_TRI_ETAT:
        if _get(keep, attr) is None and _get(other, attr) is not None:
            _set(keep, attr, _get(other, attr))
    keep.artist = app.current_artist
    app.data_manager.save_track(keep)

    # 3. Transfert crédits/erreurs + suppression du doublon (SQL, dédupliqué)
    if not app.data_manager.merge_tracks(keep.id, other.id):
        report.show_error(app, "Fusion", "La fusion a échoué — voir les logs (backup disponible).")
        return

    # 4. Consigner la fusion (table `corrections`, exportée) : le prochain import
    #    ne recrée pas la page absorbée (`genius_ids_absorbes`) et ses refus
    #    suivent la fiche gardée — règle « une fusion se consigne » (2026-11-19).
    from src.utils.corrections_fiches import designation_de, memoriser_fusion

    memoriser_fusion(app.current_artist.name, designation_de(other), designation_de(keep))

    # 5. L'identité telle que la fusion l'a écrite, puis la GUI
    relues = app.data_manager.get_artist_tracks(app.current_artist.id)
    if (relue := next((t for t in relues if t.id == keep.id), None)) is not None:
        for attr in _IDENTITE:
            _set(keep, attr, _get(relue, attr))
    try:
        app.current_artist.tracks.remove(other)
    except ValueError:
        pass
    app.tracks = list(app.current_artist.tracks)
    app.selected_tracks.clear()
    app._populate_tracks_table()
    app._update_artist_info()
    logger.info(f"🔀 '{other.title}' (ID {other.id}) fusionné dans '{keep.title}' (ID {keep.id})")


class _ConflictDialog:
    """Résolution : n'apparaît que quand des champs remplis diffèrent."""

    def __init__(self, app, t1, t2, conflicts, default_keep):
        self.app, self.t1, self.t2 = app, t1, t2
        win = ctk.CTkToplevel(app.root)
        win.title("Fusionner — données différentes")
        win.transient(app.root)
        win.grab_set()
        self.win = win

        ctk.CTkLabel(
            win, text="⚠️ Ces champs diffèrent entre les deux fiches :", font=("Arial", 13, "bold")
        ).pack(anchor="w", padx=15, pady=(12, 6))

        grid = ctk.CTkFrame(win)
        grid.pack(fill="both", expand=True, padx=15, pady=5)
        heads = ("Champ", f"A — {t1.title} (ID {t1.id})", f"B — {t2.title} (ID {t2.id})")
        for col, txt in enumerate(heads):
            ctk.CTkLabel(grid, text=txt, font=("Arial", 12, "bold")).grid(
                row=0, column=col, sticky="w", padx=8, pady=4
            )
        for r, (label, va, vb) in enumerate(conflicts, start=1):
            ctk.CTkLabel(grid, text=label).grid(row=r, column=0, sticky="w", padx=8, pady=2)
            ctk.CTkLabel(grid, text=str(va)[:60]).grid(row=r, column=1, sticky="w", padx=8, pady=2)
            ctk.CTkLabel(grid, text=str(vb)[:60]).grid(row=r, column=2, sticky="w", padx=8, pady=2)

        self.choice = ctk.StringVar(value="A" if default_keep is t1 else "B")
        radios = ctk.CTkFrame(win, fg_color="transparent")
        radios.pack(anchor="w", padx=15, pady=8)
        ctk.CTkRadioButton(
            radios,
            text=f"Garder la fiche A — {t1.title} (ID {t1.id})",
            variable=self.choice,
            value="A",
        ).pack(anchor="w", pady=2)
        ctk.CTkRadioButton(
            radios,
            text=f"Garder la fiche B — {t2.title} (ID {t2.id})",
            variable=self.choice,
            value="B",
        ).pack(anchor="w", pady=2)

        ctk.CTkLabel(
            win,
            text_color="gray",
            justify="left",
            text="Les champs manquants de la fiche gardée seront complétés depuis l'autre,\n"
            "ses crédits transférés (sans doublons). L'autre fiche est supprimée\n"
            "(backup DB automatique avant la fusion).\n"
            "Le choix du « Lien YouTube » ne porte que sur la vidéo PRINCIPALE :\n"
            "les vidéos des deux fiches sont réunies, aucune vue n'est perdue.",
        ).pack(anchor="w", padx=15)

        btns = ctk.CTkFrame(win, fg_color="transparent")
        btns.pack(pady=12)
        ctk.CTkButton(btns, text="Fusionner", command=self._go).pack(side="left", padx=6)
        ctk.CTkButton(btns, text="Annuler", fg_color="gray", command=win.destroy).pack(
            side="left", padx=6
        )

    def _go(self):
        keep = self.t1 if self.choice.get() == "A" else self.t2
        other = self.t2 if keep is self.t1 else self.t1
        self.win.destroy()
        _do_merge(self.app, keep, other)
