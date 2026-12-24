"""Paroles calées sur l'audio : préparation du texte, LRC, recevabilité.

Aucune source publique n'a de LRC pour une partie des disques (Flynt, A2H, Oster
Lapwass…). Quand la fiche a ses paroles Genius et qu'on a l'audio du disque, un
alignement forcé (`scripts/caler_paroles.py`, venv d'analyse) date chaque ligne.

Module PUR (bibliothèque standard seulement), lu par les deux venvs.

Mesure du 2026-12-24, 14 morceaux au LRC connu, lignes au texte identique. Score
≥ 0,65 et audio du disque : 191 lignes sur 192 à moins d'une seconde du LRC
publié (6 morceaux, dont un sans ligne comparable). Score < 0,65 (7 morceaux) :
68 sur 122. Seuil lu sur ce même
échantillon, petit : à revoir quand il y en aura d'autres.
⚠ Un CLIP trompe les deux gardes : « Mon pote » de Flynt, calé sur l'audio de son
clip (211 s, comme le disque), a un bon score et tout est décalé de 3,9 s. L'audio
doit venir du disque ; rien ici ne peut le vérifier.
"""

import re
import unicodedata

#: Score moyen des lignes sous lequel un calage n'est pas recevable.
SCORE_MIN = 0.65
#: Écart admis entre l'audio et la durée de la fiche : `seuils_durees.MEME_FICHIER_S`,
#: que le venv d'analyse ne peut pas importer (`src/utils/__init__` tire le projet).
ECART_AUDIO_DISQUE_S = 2

_ENTETE = re.compile(r"\[[^\]]*\]")
_SEPARATEURS = re.compile(r"[\s\-/,.!?;:()\"«»…]+")


def lignes_chantees(paroles: str | None) -> list[str]:
    """PUR. Les lignes de paroles, sans les en-têtes « [Couplet 1] » ni les vides."""
    lignes = (ligne.strip() for ligne in (paroles or "").splitlines())
    return [ligne for ligne in lignes if ligne and not _ENTETE.fullmatch(ligne)]


def mots_a_caler(ligne: str, nombre_en_lettres=str) -> list[str]:
    """PUR. Les mots d'une ligne dans l'alphabet du modèle (a-z et apostrophe).
    `nombre_en_lettres(int)` écrit les nombres (« 16 » → « seize »)."""
    texte = ligne.replace("’", "'").lower().replace("œ", "oe").replace("æ", "ae")
    texte = re.sub(r"\d{1,6}", lambda m: f" {nombre_en_lettres(int(m[0]))} ", texte)
    texte = unicodedata.normalize("NFD", texte)
    mots = (re.sub(r"[^a-z']", "", mot).strip("'") for mot in _SEPARATEURS.split(texte))
    return [mot for mot in mots if mot]


def lrc_du_calage(lignes: list[dict]) -> str | None:
    """PUR. Le LRC des lignes calées `{debut, texte}` ; une ligne sans début est omise."""
    sorties = []
    for ligne in lignes:
        if ligne.get("debut") is None:
            continue
        centiemes = round(float(ligne["debut"]) * 100)
        sorties.append(
            f"[{centiemes // 6000:02d}:{centiemes // 100 % 60:02d}.{centiemes % 100:02d}]"
            f"{ligne['texte']}"
        )
    return "\n".join(sorties) or None


def motif_de_refus(score: float, duree_audio: float, duree_fiche: float | None) -> str | None:
    """PUR. Pourquoi ce calage n'est pas recevable, ou None."""
    if not duree_fiche:
        return "la fiche n'a pas de durée : rien ne dit que l'audio est celui du disque"
    if abs(duree_audio - duree_fiche) > ECART_AUDIO_DISQUE_S:
        return f"audio de {duree_audio:.0f} s, fiche de {duree_fiche:.0f} s : autre version"
    if score < SCORE_MIN:
        return f"score {score:.2f} sous {SCORE_MIN}"
    return None
