"""LA table des familles : suspicions, décisions, hors critère, invariants."""

from __future__ import annotations

FAMILLES = {
    "doublon_equivalent": "fiche sans page Genius = page Genius au titre équivalent",
    "id_partage": "même ID Spotify/Deezer/ISRC/Apple sur deux pages Genius",
    "id_partage_artistes": "même ID Spotify/Deezer/ISRC/Apple sur deux pages d'artistes différents",
    "soeur_non_reliee": "fiche sans page au même ID qu'une fiche d'un autre artiste (relier ?)",
    "lrc_emprunte": "LRC d'une autre fiche qui le confirme (titres non équivalents)",
    "lrc_version": "version (remix, live…) au LRC exact de son original",
    "paroles_identiques": "mêmes paroles sur deux fiches aux titres non équivalents",
    "instrumental_lrc": "instrumental (constaté ou titre) avec LRC ou paroles",
    "duree_video": "durée tirée d'une vidéo qui n'est pas le morceau",
    "duree_aberrante": "durée < 25 s ou > 15 min",
    "duree_paroles": "durée trop courte pour les paroles Genius (> 8 mots/s : l'une des deux est fausse)",
    "lrc_trop_long": "LRC minuté au-delà de la durée de la fiche (l'un des deux est faux)",
    "certif_plus_long": "certif dont le titre a des mots EN PLUS",
    "certif_album": "certif de catégorie album sur un morceau",
    "certif_version": "certif de l'original sur une version à descripteur",
    "certif_autre": "certif à titre non équivalent (autre écart)",
    "certif_non_reliee": "certif du corpus qui crédite l'artiste en tête, portée par aucune de "
    "ses fiches (le juge l'admet sur une fiche : erreur ; sans fiche : information)",
    "streams_double": "même compteur Spotify sur deux pages Genius",
    "ytm_incoherent": "ytm_streams ≠ vues de ses vidéos propres + compteurs du run (> 5 %)",
    "echec_mal_classe": "absence ou délai rangé en échec (`crash`)",
    "echec_perpetuel": "source qui échoue sur les mêmes fiches à chaque run (≥ 3 échecs suivis "
    "sans réponse) : un défaut du client, pas une panne",
    "studio_sur_live": "fiche studio rattachée à une parution d'album LIVE (MusicBrainz ou titre)",
    "single_fondu": "parution d'un album fondue avec le single de son titre (type, ID Deezer, code-barres)",
    "disque_en_bloc": "disque solo d'un membre, que Deezer crédite en bloc à son groupe",
    "date_d_album": "parution à la date d'une de ses pistes, que l'album Genius (ou Deezer, "
    "appuyé par la moitié des fiches) dément",
    "projets_divergents": "disque en un projet chez l'artiste dont c'est le disque, en "
    "plusieurs chez un autre (même identifiant Genius, Deezer, Apple ou Spotify)",
    "projet_sans_lien": "projet qui réunit deux éditions sans morceau commun, ni titre ou "
    "interprète qui les rapproche",
    "disque_homonyme": "disque d'au moins 3 fiches, ni page Genius ni ID Spotify d'un profil connu (homonyme ?)",
    "hors_du_disque": "fiche absente de la liste Deezer de sa parution, sa piste sur une autre édition du disque",
    "date_future_dementie": "sortie datée dans le futur d'un morceau déjà écouté sur Spotify",
    "isrc_dementi": "ISRC de la fiche ≠ celui de sa page Deezer",
    "compteur_sur_version": "compteur partagé compté sur une version, refusé à l'original",
    "compteur_saute": "compteur Spotify multiplié par neuf, ou divisé par cinq, d'une lecture à l'autre",
    "auditeurs_sautent": "auditeurs mensuels triplés, ou tombés au tiers, d'une lecture à l'autre",
    "page_d_un_autre": "la page derrière l'ID (piste ou album) est celle d'un autre",
    "profil_d_un_autre": "le profil Spotify de l'artiste est celui d'un autre",
    "artiste_de_la_page": "la page derrière l'ID, au bon titre, est d'un artiste que la fiche ne "
    "nomme pas (homonyme ?)",
    "mesure_dementie": "durée, date, compteur, ISRC, BPM ou tonalité ≠ la dernière page gardée "
    "de la même source",
    "date_de_remise_en_ligne": "date Deezer de la piste, postérieure de plus d'un an à celle de "
    "son album : le jour de sa remise en ligne",
    "piste_de_la_page": "numéro de piste ≠ la liste Deezer gardée du disque",
    "paroles_de_la_page": "paroles d'un autre texte que leur page Genius gardée (tronquées ou "
    "absentes : à relire)",
    "lrc_d_un_autre": "LRC affiché que les paroles Genius démentent",
    "lrc_au_titre_autre": "LRC sans paroles pour le juger, que LRCLIB range sous un autre titre",
    "principal_de_la_page": "Genius fait de l'artiste le principal, la base en nomme un autre",
    "certif_en_double": "même certification deux fois sur une fiche",
    "correction_dementie": "piste Deezer rangée par une règle, que la règle d'aujourd'hui donne à "
    "une autre fiche",
    # ── Hors critère (natures `RUN` et `INFORMATION`) ──
    "total_sous_une_piste": "total Spotify d'un disque sous le compteur d'une seule de ses pistes",
    "total_ytm_perime": "total YouTube Music d'un disque ≠ somme de ses fiches (à refaire en fin "
    "de run)",
    "lrc_decale": "LRC de LRCLIB et de YouTube Music au minutage différent, sans arbitre",
    "credit_de_la_page": "crédit que la page Genius gardée donne, absent de la base",
    "credit_retire_de_la_page": "crédit tenu de Genius seul, que sa page n'a plus (à relire)",
    "lien_de_la_page": "sample, reprise ou remix ≠ ceux de la page Genius gardée (à relire)",
    "piste_sans_numero": "piste sans numéro, que la liste Deezer du disque donne",
    "page_jamais_lue": "page Genius en base depuis plus de 7 jours, jamais lue",
    "meme_enregistrement": "titres non équivalents, paroles à ≥ 90 %, autre durée (version non nommée)",
    "colonne_sans_provenance": "durée, date, ISRC ou LRC en colonne sans aucune observation",
    "id_spotify_sans_compteur": "ID Spotify posé, aucun compteur (plafond de pages du run)",
    "fiche_sans_participation": "morceau d'un autre sur le disque de l'artiste, hors de ses totaux",
    "lien_jamais_mesure": "lien YouTube sans ligne `track_videos` : vues jamais relevées",
    "video_morte_sans_preuve": "vues comptées d'une vidéo disparue de YouTube, dont le titre gardé "
    "manque ou ne nomme pas le morceau",
    "date_ancienne": "date de sortie avant 1950 (juste pour une œuvre ancienne, sinon douteuse)",
    "editions_separees": "deux éditions d'apparition au même nom de disque restées en deux "
    "projets (aucun morceau commun, et l'hôte absent ou qui les sépare aussi)",
    "pochette_photo": "pochette d'un morceau isolé qui serait la photo d'un artiste crédité (Genius)",
    "credit_graphie": "même crédit sous deux graphies sur une fiche (Discogs / Genius…)",
    "heritage_sans_original": "crédits hérités d'une version dont l'original n'est plus unique "
    "ou plus retrouvé",
    # ── Invariants : cible ZÉRO ──
    "colonne_verdict": "INVARIANT — colonne dérivée ≠ verdict de ses observations",
    "soeurs_divergentes": "INVARIANT — lignes sœurs aux valeurs d'enregistrement différentes",
    "orphelin": "INVARIANT — ligne liée à une fiche, un artiste ou une parution disparus",
    "schema": "INVARIANT — colonne de la base ≠ schema.py",
    "refus_vivant": "INVARIANT — valeur refusée à la main encore portée par la fiche ou une sœur",
    "isrc_edition_autre_fiche": "INVARIANT — ISRC d'une édition = celui d'une AUTRE fiche",
    "spotify_principal": "INVARIANT — ID Spotify principal sans sa ligne `track_spotify_ids` principale",
    "credit_doublon": "INVARIANT — même personne au même rôle sur deux lignes, ou nom composé",
    "credit_sans_personne": "INVARIANT — crédit dont le nom ne désigne personne (« Deleted Artist »)",
    "credit_d_un_homonyme": "INVARIANT — fiche que seul le crédit d'un homonyme (autre ID "
    "Genius, même nom) rattache à l'artiste",
    "credit_libelle_dans_le_nom": "crédit lu dans un texte dont le nom garde un libellé (« Recorded "
    "by X », « Make up: Y » : erreur ; autre « X : Y » : information)",
    "tete_fabriquee": "INVARIANT — tête de section des paroles nommée à tort (« [Couplet 1 : <ligne>] »)",
    "photo_par_defaut": "INVARIANT — silhouette Deezer gardée comme photo d'artiste ou de personne",
    "heritage_sans_source": "INVARIANT — crédit hérité que l'héritage d'aujourd'hui ne poserait "
    "plus (rôle non transmis, absent de l'original)",
}


#: Les familles de l'audit dont les cas sont des DÉCISIONS (pas des erreurs).
#: `recherche_perimee` l'était jusqu'au 2026-10-29 : c'est désormais un
#: détecteur du panneau (`revue:recherche_perimee`), qu'une règle tranche.
#: `soeur_non_reliee` (2026-11-09) : relier une ligne sœur ou fusionner est une
#: décision humaine (la fusion n'est pas réversible).
#: `meme_enregistrement` n'en est plus : sa décision de fusion est un détecteur
#: du panneau (`revue:meme_enregistrement`), la famille ne garde que l'information.
#: `hors_du_disque` non plus (2026-11-11) : sortir une fiche de son disque se
#: décide au panneau (`revue:hors_du_disque`), qui a l'action et la mémoire.
FAMILLES_DECISION: tuple[str, ...] = (
    "correction_dementie",
    "soeur_non_reliee",
    "disque_en_bloc",
    "projets_divergents",
    "video_morte_sans_preuve",
    "artiste_de_la_page",
    "lrc_au_titre_autre",
)


#: Les familles de l'audit dont AUCUN cas n'est une erreur (« à faire par un
#: run », « pour information ») : hors du bloc des erreurs du tableau, où elles
#: s'affichaient à 0 sans paraître ailleurs (1 319 cas cachés le 2026-11-09).
FAMILLES_HORS_CRITERE = (
    "total_sous_une_piste",
    "total_ytm_perime",
    "piste_sans_numero",
    "credit_de_la_page",
    "credit_retire_de_la_page",
    "lien_de_la_page",
    "lrc_decale",
    "page_jamais_lue",
    "meme_enregistrement",
    "hors_du_disque",
    "colonne_sans_provenance",
    "id_spotify_sans_compteur",
    "fiche_sans_participation",
    "lien_jamais_mesure",
    "date_ancienne",
    "editions_separees",
    "pochette_photo",
    "credit_graphie",
    "heritage_sans_original",
)


#: Les familles dont la cible est zéro (une seule ligne = un défaut de code).
INVARIANTS = (
    "colonne_verdict",
    "soeurs_divergentes",
    "orphelin",
    "schema",
    "refus_vivant",
    "isrc_edition_autre_fiche",
    "spotify_principal",
    "credit_doublon",
    "credit_sans_personne",
    "credit_d_un_homonyme",
    "tete_fabriquee",
    "photo_par_defaut",
    "heritage_sans_source",
)
