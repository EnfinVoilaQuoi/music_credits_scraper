"""Les sources de durée lues par l'IDENTIFIANT de la fiche, jamais par un titre.

Elles seules peuvent en démentir une autre : une durée trouvée au titre est
peut-être celle d'un homonyme. Dix listes le disaient, chacune dans son module,
en trois contenus (E16 de la revue du 2026-12-22) ; l'écart entre les trois est
voulu, il se lit ici. → garde : `tests/test_sources_par_id.py`.
"""

from __future__ import annotations

#: Les catalogues de disques : la durée de l'enregistrement que l'ID désigne.
CATALOGUES = ("deezer", "spotify_web", "apple_music")

#: Témoins de l'AUDIO d'un LRC : les catalogues et `youtube`, l'audio officiel de
#: la chaîne Topic, lu par le lien de la fiche. Ni YTM (le hit d'une recherche
#: de paroles), ni les sources lues au titre.
TEMOINS_DE_L_AUDIO = (*CATALOGUES, "youtube")

#: Témoins contre une VIDÉO ou contre SongBPM : les catalogues et ReccoBeats, lu
#: par l'ID Spotify. Jamais `youtube`, qui peut être la durée de la vidéo jugée.
#: ⚠️ ReccoBeats relaie Spotify : pour COMPTER des voix, `vote_durees.famille`.
TEMOINS_HORS_VIDEO = (*CATALOGUES, "reccobeats")
