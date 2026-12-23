"""Règles du panneau « À trancher », une famille par fichier.

`modele` (l'arbitrage et ses seuils) ne dépend d'aucune famille ; `table` les
réunit toutes : `REGLES` y est la SEULE table des règles branchées. Entre les
deux, un module par famille de décision. Aucun cycle entre eux
(`tests/test_panneau_structure.py`).

Ce fichier reste VIDE : y importer une famille tirerait tout le panneau.
"""
