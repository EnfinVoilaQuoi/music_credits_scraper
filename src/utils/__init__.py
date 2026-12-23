"""Utilitaires et helpers.

VIDE exprès : ce fichier s'exécute au premier import de n'importe quel module du
paquet. Il chargeait `DataManager` et `DataEnricher`, et mettait 132 modules dans
un même cycle d'imports (2026-12-23) → garde : `tests/test_cycle_d_imports.py`.
"""
