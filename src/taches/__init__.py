"""Le gestionnaire de tâches : file, planification et historique des runs.

Plan : `notes/scraper/gestionnaire_taches_2026-12-18.md` du studio (architecture A,
validée le 2026-12-18). Un SUPERVISEUR unique lance chaque tâche en sous-processus
(`python -m src.cli …`, comme `scripts/lot_runs.py`) ; la CLI et la GUI Qt ne sont
que des clients de la file, gardée dans `data/taches.db` (base à part de
`music_credits.db` : le writer de la base musicale ne bloque jamais la file).

Ce paquet est découpé pour être testé hors ligne :
- `modele` : la tâche, ses états, une exécution passée (PUR) ;
- `ressources` : ce qu'une commande CLI tient pendant qu'elle tourne (PUR) ;
- `ordonnanceur` : quelles tâches de la file lancer maintenant (PUR) ;
- `stockage` : `taches.db` (file, historique) ;
- `historique_lots` : l'historique tiré des `lot.log` de `scripts/lot_runs.py`.
"""
