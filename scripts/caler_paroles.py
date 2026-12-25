"""Cale les paroles Genius d'une fiche sur son audio, quand aucune source n'a de LRC.

Trois étapes, DEUX venvs (celui d'analyse n'a pas les dépendances du projet) :

    # 1. venv du PROJET : les fiches sans LRC qui ont leurs paroles Genius
    venv\\Scripts\\python.exe scripts/caler_paroles.py preparer --fiches 1234,1239

    # 2. venv-audio : voix isolée (HDemucs), puis alignement forcé (MMS_FA)
    venv-audio\\Scripts\\python.exe scripts/caler_paroles.py caler --audio <dossier>

    # 3. venv du PROJET : à blanc, puis écrit (backup d'abord)
    venv\\Scripts\\python.exe scripts/caler_paroles.py appliquer
    venv\\Scripts\\python.exe scripts/caler_paroles.py appliquer --apply

L'audio vient de l'utilisateur : le script ne télécharge aucun morceau. Il doit être
celui du DISQUE, jamais d'un clip (décalé de 3,9 s à durée égale chez Flynt). Un fichier
par fiche, nommé par son ID (« 1234.flac », « 1234 - Joga Bonito.mp3 »).

L'observation `calage` est la DERNIÈRE source du verdict : un LRC publié la
remplace, mais un run ne le cherche que sous `--force-sync` (la fiche a déjà un
LRC). Ce qui est recevable : `src/audio/calage.py`.

Mise en route de `venv-audio` (une fois) : `scripts/pilote_audio.py`, puis
`venv-audio\\Scripts\\pip install num2words`. Les modèles (1,6 Go) se téléchargent
au premier calage ; celui d'alignement (MMS) est sous licence CC BY-NC 4.0.
"""

import argparse
import json
import re
import sys
from pathlib import Path

from src.audio.calage import lignes_chantees, lrc_du_calage, motif_de_refus, mots_a_caler

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

DOSSIER = Path(__file__).resolve().parents[1] / "exports" / "calage_paroles"
A_CALER = DOSSIER / "a_caler.json"
CALES = DOSSIER / "cales.json"
EXTENSIONS = {".mp3", ".flac", ".wav", ".m4a", ".ogg", ".opus"}


def _ecrire_json(chemin: Path, contenu) -> None:
    chemin.parent.mkdir(parents=True, exist_ok=True)
    chemin.write_text(json.dumps(contenu, ensure_ascii=False, indent=1), encoding="utf-8")


# --- 1. venv du projet ------------------------------------------------------


def preparer(args) -> int:
    from sqlalchemy import bindparam, text

    from src.utils.concordance_paroles import jugeable, paroles_de_reference
    from src.utils.data_manager import DataManager

    ids = [int(i) for i in args.fiches.split(",") if i.strip()]
    requete = text(
        "SELECT t.id, t.title, a.name, t.duration, t.lyrics, t.lyrics_source, "
        "t.lyrics_synced, t.instrumental FROM tracks t JOIN artists a ON a.id = t.artist_id "
        "WHERE t.id IN :ids"
    ).bindparams(bindparam("ids", expanding=True))
    with DataManager().engine.connect() as conn:
        lignes = conn.execute(requete, {"ids": ids}).all()
    retenues = []
    for tid, titre, artiste, duree, texte, source, lrc, instrumental in lignes:
        paroles = paroles_de_reference(texte, source)
        if lrc or instrumental or not duree or not jugeable(paroles):
            print(f"⏭ {tid} {artiste} — {titre} : LRC présent, ou sans durée ni paroles Genius")
            continue
        retenues.append(
            {"id": tid, "titre": titre, "artiste": artiste, "duree": duree, "paroles": paroles}
        )
    _ecrire_json(A_CALER, retenues)
    print(f"{len(retenues)} fiche(s) à caler sur {len(ids)} → {A_CALER}")
    return 0


# --- 2. venv-audio ----------------------------------------------------------


def fichiers_par_fiche(noms: list[str]) -> dict[int, str]:
    """PUR. `{ID de fiche: nom}` des fichiers audio dont le nom commence par un ID."""
    trouves = {}
    for nom in sorted(noms):
        m = re.match(r"(\d+)(?=[\s._-])", nom)
        if m and Path(nom).suffix.lower() in EXTENSIONS:
            trouves.setdefault(int(m[1]), nom)
    return trouves


class Caleur:
    """Les deux modèles, chargés une fois. Audio en 44,1 kHz stéréo."""

    TAUX, TAUX_CTC, PAS_CTC = 44100, 16000, 320

    def __init__(self, langue: str):
        import torch
        import torchaudio

        self.torch, self.F, self.langue = torch, torchaudio.functional, langue
        self.materiel = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        ctc = torchaudio.pipelines.MMS_FA
        self.lettres = ctc.get_dict()
        self.ctc = ctc.get_model(with_star=False).to(self.materiel).eval()
        self.separateur = (
            torchaudio.pipelines.HDEMUCS_HIGH_MUSDB_PLUS.get_model().to(self.materiel).eval()
        )

    def _voix(self, y):
        """La voix seule, mono 16 kHz, par segments de 8 s fondus sur 1 s."""
        torch, n = self.torch, y.shape[1]
        segment, fondu = 8 * self.TAUX, self.TAUX
        moyenne, ecart = y.mean(), y.std() + 1e-6
        x = (y - moyenne) / ecart
        fenetre = torch.ones(segment + fondu)
        rampe = torch.linspace(0, 1, fondu) + 1e-3
        fenetre[:fondu], fenetre[-fondu:] = rampe, rampe.flip(0)
        sortie, poids = torch.zeros(n), torch.zeros(n)
        i_voix = self.separateur.sources.index("vocals")
        for debut in range(0, n, segment):
            morceau = x[:, debut : debut + segment + fondu]
            k = morceau.shape[1]
            morceau = torch.nn.functional.pad(morceau, (0, segment + fondu - k))
            with torch.no_grad():
                v = self.separateur(morceau[None].to(self.materiel))[0, i_voix].mean(0).cpu()
            sortie[debut : debut + k] += v[:k] * fenetre[:k]
            poids[debut : debut + k] += fenetre[:k]
        return self.F.resample(sortie / poids, self.TAUX, self.TAUX_CTC)

    def _emissions(self, voix):
        """Log-probabilités par trame de 20 ms, par tranches de 20 s et 2 s de contexte."""
        torch, n = self.torch, len(voix)
        voix = voix / (voix.abs().max() + 1e-6)
        tranche, contexte = 20 * self.TAUX_CTC, 2 * self.TAUX_CTC
        trames = []
        for debut in range(0, n, tranche):
            a = max(0, debut - contexte)
            extrait = voix[a : debut + tranche + contexte]
            extrait = torch.nn.functional.pad(extrait, (0, max(0, self.TAUX_CTC - len(extrait))))
            with torch.no_grad():
                e, _ = self.ctc(extrait[None].to(self.materiel))
            e = torch.log_softmax(e.float(), -1)[0].cpu()
            i = (debut - a) // self.PAS_CTC
            trames.append(e[i : i + (min(n, debut + tranche) - debut) // self.PAS_CTC])
        return torch.cat(trames)

    def caler(self, y, paroles: str) -> tuple[list[dict], float]:
        """`([{debut, texte}], score)`. Une étoile entre deux lignes absorbe ce que
        Genius n'écrit pas (ad-libs, ponts instrumentaux)."""
        from num2words import num2words

        torch = self.torch
        e = self._emissions(self._voix(y))
        etoile = e.shape[1]
        e = torch.cat([e, e.max(1, keepdim=True).values - 1.5], 1)
        lignes, jetons, bornes = lignes_chantees(paroles), [etoile], []
        for ligne in lignes:
            debut = len(jetons)
            for mot in mots_a_caler(ligne, lambda n: num2words(n, lang=self.langue)):
                jetons += [self.lettres[c] for c in mot if c in self.lettres]
            bornes.append((debut, len(jetons)))
            jetons.append(etoile)
        chemin, scores = self.F.forced_align(
            e[None], torch.tensor([jetons], dtype=torch.int32), blank=0
        )
        portees = self.F.merge_tokens(chemin[0], scores[0].exp())
        cales, notes = [], []
        for ligne, (a, b) in zip(lignes, bornes, strict=True):
            if b <= a:
                cales.append({"debut": None, "texte": ligne})
                notes.append(0.0)
                continue
            s = portees[a:b]
            cales.append({"debut": s[0].start * self.PAS_CTC / self.TAUX_CTC, "texte": ligne})
            notes.append(float(sum(x.score * len(x) for x in s) / sum(len(x) for x in s)))
        return cales, sum(notes) / len(notes)


def caler(args) -> int:
    import librosa
    import numpy as np
    import torch

    fiches = json.loads(A_CALER.read_text(encoding="utf-8"))
    dossier = Path(args.audio)
    fichiers = fichiers_par_fiche([p.name for p in dossier.iterdir()])
    caleur, cales = None, []
    for f in fiches:
        libelle = f"{f['id']} {f['artiste']} — {f['titre']}"
        if f["id"] not in fichiers:
            print(f"⏭ {libelle} : aucun fichier « {f['id']}.* » dans {dossier}")
            continue
        y, _ = librosa.load(dossier / fichiers[f["id"]], sr=Caleur.TAUX, mono=False)
        y = np.atleast_2d(y)
        duree = y.shape[1] / Caleur.TAUX
        caleur = caleur or Caleur(args.langue)
        try:
            lignes, score = caleur.caler(torch.tensor(np.resize(y, (2, y.shape[1]))), f["paroles"])
        except RuntimeError as exc:
            # `forced_align` refuse un texte plus long que l'audio : pas les bonnes paroles.
            print(f"❌ {libelle} : {str(exc).splitlines()[0]}")
            continue
        refus = motif_de_refus(score, duree, f["duree"])
        cales.append({**f, "lignes": lignes, "score": score, "duree_audio": duree})
        print(
            f"{'⛔' if refus else '✅'} {libelle} : score {score:.2f}{f' ({refus})' if refus else ''}"
        )
    _ecrire_json(CALES, cales)
    print(f"{len(cales)} calage(s) → {CALES}")
    return 0


# --- 3. venv du projet ------------------------------------------------------


def appliquer(args) -> int:
    from datetime import datetime

    from src.enrichment.observation import Observation
    from src.utils.data_manager import DataManager
    from src.utils.database_backup import get_backup_manager
    from src.utils.lrc_garde import CHAMP_DUREE_AUDIO

    retenus = []
    for f in json.loads(CALES.read_text(encoding="utf-8")):
        lrc = lrc_du_calage(f["lignes"])
        refus = motif_de_refus(f["score"], f["duree_audio"], f["duree"])
        if lrc and not refus:
            retenus.append((f, lrc))
        print(f"{'⛔' if refus else '✅'} {f['id']} {f['artiste']} — {f['titre']} {refus or ''}")
    print(f"\n{len(retenus)} LRC à poser.")
    if not args.apply or not retenus:
        return 0
    dm = DataManager()
    print(f"💾 Backup : {get_backup_manager().create_backup('before_calage_paroles')}")
    now = datetime.now()
    for f, lrc in retenus:
        dm.upsert_observations(
            f["id"],
            [
                # Le score se garde : un seuil revu rejuge les LRC posés (P10).
                Observation(
                    "lyrics_synced", lrc, "calage", confidence=round(f["score"], 3), seen_at=now
                ),
                Observation(CHAMP_DUREE_AUDIO, round(f["duree_audio"]), "calage", seen_at=now),
            ],
        )
    print(f"✅ {len(retenus)} LRC posé(s).")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    etapes = ap.add_subparsers(dest="etape", required=True)
    p = etapes.add_parser("preparer", help="venv du projet : les fiches à caler")
    p.add_argument("--fiches", required=True, help="ID de base séparés par des virgules")
    p.set_defaults(func=preparer)
    p = etapes.add_parser("caler", help="venv-audio : aligne")
    p.add_argument("--audio", required=True, help="dossier des fichiers audio, nommés par ID")
    p.add_argument("--langue", default="fr", help="langue des nombres (fr, en)")
    p.set_defaults(func=caler)
    p = etapes.add_parser("appliquer", help="venv du projet : pose les LRC recevables")
    p.add_argument("--apply", action="store_true", help="écrit (backup d'abord)")
    p.set_defaults(func=appliquer)
    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
