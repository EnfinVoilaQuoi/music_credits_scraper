"""Les trois écarts de durée du projet, en secondes, sous un seul nom chacun.

La même valeur vivait sous une quinzaine de noms, et le même nom valait 2 ou 5
selon le module (`TOLERANCE_S`, `ECART_DUREE_S`, `TOLERANCE_DUREE` ; B12 de la revue
du 2026-12-22). Un module qui juge une question à part garde son nom à lui, défini
D'APRÈS l'un des trois : on voit d'où il vient, et il peut en diverger sur mesure.

⚠ Changer une valeur ici change une vingtaine de règles : simuler sur la base entière
d'abord (`PROJET.md`). Le module est dans l'empreinte des portiers (`services/regles.py`).
→ garde : `tests/test_seuils_durees.py`
"""

#: Le même FICHIER audio d'un catalogue à l'autre : 99,4 % à ± 2 s (Deezer / Apple,
#: même place d'un même code-barres, mesuré le 2026-10-14).
MEME_FICHIER_S = 2

#: Le même ENREGISTREMENT d'une plateforme à l'autre : elles ne coupent pas le silence
#: de fin au même endroit, et Genius arrondit.
MEME_ENREGISTREMENT_S = 5

#: Au-delà, une AUTRE VERSION. C'est l'écart exigé pour une action destructive : deux
#: éditions du même enregistrement diffèrent encore de 6 s (mesuré le 2026-09-29).
AUTRE_VERSION_S = 10
