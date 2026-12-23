"""BPM et tonalité : les sources ne s'accordent pas."""

from __future__ import annotations

from src.services.panneau.modele import _mesures

#: Tolérance d'accord entre deux BPM, après correction d'octave. 5 % (2026-11-22,
#: simulé sur la base : 34 des 133 cas BPM partent, tous le même tempo arrondi par
#: deux analyseurs — 71/74, 133/138 — ; un demi-ton de vitesse fait 5,9 %).
TOLERANCE_BPM = 0.05


# ── Mesures audio ───────────────────────────────────────────────────────────


def _meme_tempo(a: float, b: float) -> bool:
    return any(abs(a * k - b) <= TOLERANCE_BPM * b for k in (0.5, 1, 2))


#: Source isolée dans 61 des 64 désaccords à trois sources (2026-09-28) : un
#: désaccord À DEUX où elle est seule contre une source fiable s'explique.
SOURCE_PEU_FIABLE = "getsongbpm"


def _desaccord_explique(valeurs: dict, retenue, meme) -> bool:
    """Le désaccord ne demande rien à l'utilisateur (2026-09-28, panneau le
    moins rempli possible) : la valeur RETENUE est celle d'un CONSENSUS de
    voix indépendantes (ReccoBeats et SongBPM n'en font qu'une, `voix_de`) —
    au moins deux voix la mesurent, octaves confondues pour le BPM, plus que
    les voix dont aucune source ne la rejoint (décision utilisateur 2026-12-22 :
    « King's Dead », Deezer 164 et GetSongBPM 82 contre 137) —, ou celle de la source fiable face à GetSongBPM seul contre
    elle. Booba « Futur » : Deezer et GetSongBPM 133 contre ReccoBeats et
    SongBPM 89, deux voix contre une (2026-10-31).

    La majorité stricte de SOURCES (2026-09-28) explique toujours : la paire
    ReccoBeats + SongBPM d'accord contre Deezer seul n'est qu'une voix contre
    une, mais c'est Deezer qui est isolé (sur les 88 désaccords à trois voix
    de la base, la voix isolée est Deezer 49 fois, GetSongBPM 28,
    ReccoBeats + SongBPM 8 — mesure du 2026-10-31) ; la retirer rendait 50
    cas à l'humain."""
    from src.utils.bpm_vote import voix_de

    if retenue is None:
        return False
    d_accord = [s for s, v in valeurs.items() if meme(retenue, v)]
    if len(d_accord) * 2 > len(valeurs):
        return True
    voix = {voix_de(s) for s in valeurs}
    pour = {voix_de(s) for s in d_accord}
    if len(pour) >= 2 and len(pour) > len(voix - pour):
        return True
    return (
        len(valeurs) == 2
        and SOURCE_PEU_FIABLE in valeurs
        and d_accord == [s for s in valeurs if s != SOURCE_PEU_FIABLE]
    )


def bpm_desaccord(track, ctx):
    """Les sources de BPM se contredisent (hors octave) et le vote a tranché
    SANS le dire (Booba « Lunatic » : GetSongBPM 83, ReccoBeats et SongBPM 130).
    Un désaccord que la majorité, le consensus des voix ou la fiabilité
    explique n'est pas montré."""
    bpms = {s: float(v) for s, v in _mesures(ctx, track, "bpm").items()}
    vals = list(bpms.values())
    retenu = float(track.audio.bpm) if track.audio.bpm is not None else None
    if _desaccord_explique(bpms, retenu, _meme_tempo):
        return None
    if len(vals) > 1 and not all(_meme_tempo(vals[0], v) for v in vals[1:]):
        detail = ", ".join(f"{s} {v:g}" for s, v in sorted(bpms.items()))
        return (f"BPM en désaccord : {detail}", {"bpm": bpms})
    return None


def _meme_tonalite(a: tuple[int, int], b: tuple[int, int]) -> bool:
    """Identiques, ou RELATIVES (do majeur / la mineur : même armure, la
    confusion classique des analyseurs — mesuré, elle faisait l'essentiel du
    bruit)."""
    if a == b:
        return True
    (ka, ma), (kb, mb) = a, b
    if ma == mb:
        return False
    majeur, mineur = (ka, kb) if ma == 1 else (kb, ka)
    return (mineur + 3) % 12 == majeur


def tonalite_desaccord(track, ctx):
    """Les sources de tonalité se contredisent (paires COMPLÈTES seulement : une
    tonalité sans mode — SongBPM en omet — n'est pas un désaccord)."""
    cles, modes = _mesures(ctx, track, "key"), _mesures(ctx, track, "mode")
    paires = {}
    for s, k in cles.items():
        try:
            paires[s] = (int(float(k)), int(float(modes[s])))
        except (KeyError, ValueError):
            continue
    vals = list(paires.values())
    retenue = (
        (int(track.audio.key), int(track.audio.mode))
        if track.audio.key is not None and track.audio.mode is not None
        else None
    )
    if _desaccord_explique(paires, retenue, _meme_tonalite):
        return None
    if len(vals) > 1 and not all(_meme_tonalite(vals[0], v) for v in vals[1:]):
        noms = ("do", "do♯", "ré", "mi♭", "mi", "fa", "fa♯", "sol", "la♭", "la", "si♭", "si")
        detail = ", ".join(
            f"{s} {noms[k % 12]} {'majeur' if m else 'mineur'}"
            for s, (k, m) in sorted(paires.items())
        )
        return (f"tonalité en désaccord : {detail}", {"tonalites": paires})
    return None
