"""Panneau « À trancher » — niveau FORMEL : les corrections faites sans attendre.

Trois niveaux de confiance (WIP, idée utilisateur du 2026-09-26) : la preuve
FORMELLE corrige seule, l'ambigu attend l'utilisateur, le reste est sain. Un
détecteur n'est formel (`Detecteur.formel`) qu'après mesure sur les vingt-cinq
artistes de la base (2026-09-27) :

- `lrc_autre_fiche` — le LRC colle à ≥ 60 % des paires de mots d'une AUTRE
  fiche et à < 40 % des siennes (démos et références qui avaient reçu le LRC
  de l'original) ;
- `certif_autre_titre` — une certification d'un autre titre, datée avant la
  sortie (18 sur 21, toutes fausses) ;
- `songbpm_original` — une autre prise sans plateforme (démo, référence, live
  inédit, remix) aux durée ET tempo SongBPM de son original (2026-09-28).

S'y ajoutent les POLITIQUES d'arbitrage validées par l'utilisateur
(`politiques_revue.REGLES`, une table pour toutes les familles) : leur cas se
corrige comme un cas formel (retrait SongBPM, retrait de l'ID Spotify d'un
autre enregistrement) ou se marque « ✓ Normal » PAR RÈGLE — note
`regle:<détecteur>`, distincte d'un verdict humain. Coupe-circuit :
`FAMILLES_COUPEES`.

Chaque correction passe par l'écrivain qui existe déjà (`retirer_lrc`,
`record_certifications`), pose la MÉMOIRE de refus que relisent les
producteurs (sans elle, le run suivant reposerait la donnée) et est consignée
au journal `revue_corrections` avec de quoi la DÉFAIRE. Rétablir une correction
marque le cas « normal » : la passe suivante ne la refait pas.

FAÇADE depuis le 2026-12-23 (§6 de la revue) : le code vit dans
`services/panneau/correcteurs/`, une famille par fichier. ⚠ Ici, des noms, pas des
réglages : `FAMILLES_COUPEES` se règle dans `correcteurs.moteur`.
"""

from src.services.panneau.correcteurs.annulation import (
    ANNULATIONS,
    Annulation,
    preuves_de_la_correction,
    retablir,
    rouvrir_normal_de_regle,
)
from src.services.panneau.correcteurs.commun import PREFIXE_REGLE, Retablissement, _marquer_normal
from src.services.panneau.correcteurs.deezer import (
    _deezer_appliquer,
    _deezer_rattacher_fiche,
    _delier_deezer,
)
from src.services.panneau.correcteurs.kworb import _annulation_kworb, _kworb_sommer, _kworb_version
from src.services.panneau.correcteurs.liens import _confirmer_formation
from src.services.panneau.correcteurs.mesures import _corriger_getsongbpm
from src.services.panneau.correcteurs.moteur import (
    _CORRECTEURS,
    _CORRECTEURS_DE_REGLE,
    _SANS_FICHE,
    FAMILLES_COUPEES,
    BilanCorrections,
    _avec_photo,
    a_corriger,
    cas_par_regle,
    cas_surs,
    contexte_deezer,
    corriger,
    corriger_apres_run,
    logger,
    membres_de,
)
from src.services.panneau.correcteurs.pages import MOTIF_NON_MUSIQUE
from src.services.panneau.correcteurs.spotify import (
    _corriger_spotify,
    _partager_compteur,
    _retirer_identite_derivee,
)
from src.services.panneau.correcteurs.videos import (
    LABEL_COUPE,
    _corriger_coupe,
    _retirer_video_partagee,
)

__all__ = [
    "ANNULATIONS",
    "Annulation",
    "Retablissement",
    "BilanCorrections",
    "FAMILLES_COUPEES",
    "LABEL_COUPE",
    "MOTIF_NON_MUSIQUE",
    "PREFIXE_REGLE",
    "_CORRECTEURS",
    "_CORRECTEURS_DE_REGLE",
    "_SANS_FICHE",
    "_annulation_kworb",
    "_avec_photo",
    "_confirmer_formation",
    "_corriger_coupe",
    "_corriger_getsongbpm",
    "_corriger_spotify",
    "_deezer_appliquer",
    "_deezer_rattacher_fiche",
    "_delier_deezer",
    "_kworb_sommer",
    "_kworb_version",
    "_marquer_normal",
    "_partager_compteur",
    "_retirer_identite_derivee",
    "_retirer_video_partagee",
    "a_corriger",
    "cas_par_regle",
    "cas_surs",
    "contexte_deezer",
    "corriger",
    "corriger_apres_run",
    "logger",
    "membres_de",
    "preuves_de_la_correction",
    "retablir",
    "rouvrir_normal_de_regle",
]
