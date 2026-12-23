"""Le panneau « À trancher » : ce qui est suspect, ce qu'on en fait, comment.

Trois étages, et une famille porte le même nom dans chacun :

- `detecteurs/` : fonctions PURES qui signalent un cas ; `table` les réunit,
  `analyse` lit le contexte et rend la liste ;
- `regles/` : politiques PURES qui tranchent un cas ; `table.REGLES` est la SEULE
  table des règles branchées ;
- `correcteurs/` : l'écriture, journalisée ; `moteur` déroule, `annulation` défait.

Chaque étage ne lit que les précédents et `modele`
(`tests/test_panneau_structure.py`). `services.revue`, `politiques_revue` et
`revue_auto` en sont les façades. Ce fichier reste VIDE.
"""
