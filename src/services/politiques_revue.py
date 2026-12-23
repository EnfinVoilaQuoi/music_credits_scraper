"""Politiques d'arbitrage AUTOMATIQUE des décisions « À trancher » : la FAÇADE.

Demande utilisateur (2026-10-19) : « 200 points ou plus n'est ni traitable à
la main ni viable » — arbitrer seul le plus possible, ne garder à la main que
l'essentiel. Une politique par famille de décision : elle dit, pour un cas,
dans quel SENS elle le trancherait, et par quelle action (celle du panneau,
`revue_actions`, quand elle existe).

Le code vit dans `src/services/panneau/regles/`, une famille par fichier (§6 de la
revue du 2026-12-22). `REGLES` (`regles/table.py`) est la SEULE table des règles
branchées : famille → (détecteur, action), dans l'ordre où elles jugent.
`revue_auto.cas_par_regle` y contrôle chaque arbitrage à la sortie : hors table,
rien n'est fait. Une règle n'y entre qu'après simulation sur toute la base copiée
(`scripts/simuler_politiques_revue.py`) et accord de l'utilisateur ; son
correcteur est dans `revue_auto`, journal `revue_corrections` réversible.

Chaque politique est PURE : `(cas, fiche, contexte) -> Arbitrage | None`
(None = elle ne tranche pas, le cas reste à l'humain).

⚠ Ici, des noms, pas des réglages : écrire `politiques_revue.X = …` ne change que
la façade. Un interrupteur se règle dans son module (`regles.durees`…).
"""

from src.services.panneau.detecteurs.videos_partagees import (
    FAMILLES_SANS_LE_CLIP,
    versions_de_la_page_principale,
)
from src.services.panneau.modele import (
    A_L_HUMAIN,
    ECART_FICHIER_S,
    ECART_VERSION_S,
    FAMILLES_JAMAIS_MENTION_DE_SUPPORT,
    Arbitrage,
    Politique,
)
from src.services.panneau.regles.credits import (
    REGLES_CREDITS_API,
    SOURCES_TEMOINS_CREDITS,
    SOURCES_TEMOINS_VOISINS,
    arbitrage_credits_api,
)
from src.services.panneau.regles.deezer import REGLES_DEEZER, arbitrage_deezer
from src.services.panneau.regles.deezer_credits import (
    ARTISTES_D_UN_CREDIT_EN_BLOC,
    CONTRIBUTEURS_DE_COMPLAISANCE,
    PISTES_D_UN_CREDIT_EN_BLOC,
    _piste_d_un_autre_artiste,
    credit_en_bloc,
    credits_de_complaisance,
)
from src.services.panneau.regles.deezer_creer import (
    _generique_d_un_disque_propre,
    _live_sans_original,
    _piste_nommee_sans_fiche,
    _version_d_un_disque_propre,
)
from src.services.panneau.regles.deezer_fiches import (
    TYPES_DU_DISQUE_D_ORIGINE,
    edition_du_meme_disque,
    fiche_de_l_edition_de_support,
    fiche_de_la_place_restante,
    fiche_de_la_prise,
    fiche_de_la_version,
    fiche_du_disque_aux_mots_pres,
    fiche_du_disque_d_un_autre_principal,
    fiche_du_meme_disque,
    fiche_generique_du_disque,
    fiche_sans_duree_du_disque,
    fiches_de_l_isrc,
    generique_du_disque_le_plus_ancien,
)
from src.services.panneau.regles.deezer_rattacher import (
    _edition_a_dix_secondes,
    _edition_du_disque,
    _generique_de_son_disque,
    _rattacher_a_la_fiche_du_disque,
    _version_portee_par_une_fiche,
    politique_ecarts_deezer,
)
from src.services.panneau.regles.durees import (
    EDITION_SPOTIFY_NORMALE,
    REGLES_TEMOIN,
    REGLES_VALIDEES,
    REGLES_VIDEO,
    REGLES_VOTE_DEUX,
    _dementie,
    arbitrage_temoin_hors_colonne,
    arbitrage_valide,
    arbitrage_video_hors_colonne,
    politique_duree_songbpm,
    politique_durees,
    politique_generique_distincts,
    politique_songbpm_audio_de_la_page,
    politique_songbpm_version,
)
from src.services.panneau.regles.hors_disque import (
    REGLES_HORS_DISQUE,
    arbitrage_hors_disque,
    parution_discogs_du_brut,
)
from src.services.panneau.regles.kworb import (
    juger_variante_kworb,
    politique_id_au_titre_nu,
    politique_kworb,
    politique_kworb_proposition,
    politique_kworb_tiers,
    politique_kworb_variante,
)
from src.services.panneau.regles.liens import (
    FICHES_MIN_LIEN,
    FORMATIONS_MB_ET_DISCOGS,
    _membre_d_une_formation,
    politique_alias,
)
from src.services.panneau.regles.liens_deezer import (
    REGLES_LIENS_DEEZER,
    arbitrage_liens_deezer,
    politique_liens_deezer,
)
from src.services.panneau.regles.lrc import (
    LRC_AUDIO_ECART_S,
    LRC_AUTRE_MIN,
    LRC_COURT_S,
    LRC_ETRANGER_MAX,
    LRC_ETRANGER_PAIRES_MAX,
    LRC_MEME_FIN_S,
    LRC_MEME_PRISE_MIN,
    LRC_PARTAGE_MAX,
    politique_lrc,
    politique_paroles_autre_fiche,
)
from src.services.panneau.regles.mesures import (
    politique_bpm,
    politique_songbpm_titre_contenu,
    politique_tonalite,
)
from src.services.panneau.regles.pages import (
    PAROLES_DEUX_ENREGISTREMENTS_MAX,
    artistes_de_la_page,
    nature_non_musique,
    politique_doublon,
    politique_jumelle_annee,
    politique_non_musique,
    politique_page_traduction,
)
from src.services.panneau.regles.spotify import (
    REGLES_CATALOGUE,
    REGLES_COMPTEUR,
    REGLES_ID_PARTAGE,
    REGLES_ID_PROPOSE,
    _meme_original_a_la_mention_pres,
    arbitrage_catalogue,
    arbitrage_compteur,
    arbitrage_id_partage,
    arbitrage_id_propose,
    politique_catalogue_designe,
    politique_compteur_partage,
    politique_id_partage,
    politique_id_propose,
    politique_id_spotify_version,
    politique_spotify_confirme,
    refus_id_propose,
)
from src.services.panneau.regles.table import POLITIQUES, REGLES, REGLES_ETENDUES, arbitrage_etendu
from src.services.panneau.regles.videos import (
    ECART_VIDEO_ETRANGERE_S,
    politique_recherche_dementie,
    politique_recherche_perimee,
    politique_video_autre_chaine,
    politique_video_etrangere,
    politique_video_morte,
    politique_video_partagee,
    politique_video_trop_longue,
)
from src.utils.version_descriptors import titre_d_original

__all__ = [
    "ARTISTES_D_UN_CREDIT_EN_BLOC",
    "A_L_HUMAIN",
    "Arbitrage",
    "CONTRIBUTEURS_DE_COMPLAISANCE",
    "ECART_FICHIER_S",
    "ECART_VERSION_S",
    "ECART_VIDEO_ETRANGERE_S",
    "EDITION_SPOTIFY_NORMALE",
    "FAMILLES_JAMAIS_MENTION_DE_SUPPORT",
    "FAMILLES_SANS_LE_CLIP",
    "FICHES_MIN_LIEN",
    "FORMATIONS_MB_ET_DISCOGS",
    "LRC_AUDIO_ECART_S",
    "LRC_AUTRE_MIN",
    "LRC_COURT_S",
    "LRC_ETRANGER_MAX",
    "LRC_ETRANGER_PAIRES_MAX",
    "LRC_MEME_FIN_S",
    "LRC_MEME_PRISE_MIN",
    "LRC_PARTAGE_MAX",
    "PAROLES_DEUX_ENREGISTREMENTS_MAX",
    "PISTES_D_UN_CREDIT_EN_BLOC",
    "POLITIQUES",
    "Politique",
    "REGLES",
    "REGLES_CATALOGUE",
    "REGLES_COMPTEUR",
    "REGLES_CREDITS_API",
    "REGLES_DEEZER",
    "REGLES_ETENDUES",
    "REGLES_HORS_DISQUE",
    "REGLES_ID_PARTAGE",
    "REGLES_ID_PROPOSE",
    "REGLES_LIENS_DEEZER",
    "REGLES_TEMOIN",
    "REGLES_VALIDEES",
    "REGLES_VIDEO",
    "REGLES_VOTE_DEUX",
    "SOURCES_TEMOINS_CREDITS",
    "SOURCES_TEMOINS_VOISINS",
    "TYPES_DU_DISQUE_D_ORIGINE",
    "_dementie",
    "_edition_a_dix_secondes",
    "_edition_du_disque",
    "_generique_d_un_disque_propre",
    "_generique_de_son_disque",
    "_live_sans_original",
    "_membre_d_une_formation",
    "_meme_original_a_la_mention_pres",
    "_piste_d_un_autre_artiste",
    "_piste_nommee_sans_fiche",
    "_rattacher_a_la_fiche_du_disque",
    "_version_d_un_disque_propre",
    "_version_portee_par_une_fiche",
    "arbitrage_catalogue",
    "arbitrage_compteur",
    "arbitrage_credits_api",
    "arbitrage_deezer",
    "arbitrage_etendu",
    "arbitrage_hors_disque",
    "arbitrage_id_partage",
    "arbitrage_id_propose",
    "arbitrage_liens_deezer",
    "arbitrage_temoin_hors_colonne",
    "arbitrage_valide",
    "arbitrage_video_hors_colonne",
    "artistes_de_la_page",
    "credit_en_bloc",
    "credits_de_complaisance",
    "edition_du_meme_disque",
    "fiche_de_l_edition_de_support",
    "fiche_de_la_place_restante",
    "fiche_de_la_prise",
    "fiche_de_la_version",
    "fiche_du_disque_aux_mots_pres",
    "fiche_du_disque_d_un_autre_principal",
    "fiche_du_meme_disque",
    "fiche_generique_du_disque",
    "fiche_sans_duree_du_disque",
    "fiches_de_l_isrc",
    "generique_du_disque_le_plus_ancien",
    "juger_variante_kworb",
    "nature_non_musique",
    "parution_discogs_du_brut",
    "politique_alias",
    "politique_bpm",
    "politique_catalogue_designe",
    "politique_compteur_partage",
    "politique_doublon",
    "politique_duree_songbpm",
    "politique_durees",
    "politique_ecarts_deezer",
    "politique_generique_distincts",
    "politique_id_au_titre_nu",
    "politique_id_partage",
    "politique_id_propose",
    "politique_id_spotify_version",
    "politique_jumelle_annee",
    "politique_kworb",
    "politique_kworb_proposition",
    "politique_kworb_tiers",
    "politique_kworb_variante",
    "politique_liens_deezer",
    "politique_lrc",
    "politique_non_musique",
    "politique_page_traduction",
    "politique_paroles_autre_fiche",
    "politique_recherche_dementie",
    "politique_recherche_perimee",
    "politique_songbpm_audio_de_la_page",
    "politique_songbpm_titre_contenu",
    "politique_songbpm_version",
    "politique_spotify_confirme",
    "politique_tonalite",
    "politique_video_autre_chaine",
    "politique_video_etrangere",
    "politique_video_morte",
    "politique_video_partagee",
    "politique_video_trop_longue",
    "refus_id_propose",
    "titre_d_original",
    "versions_de_la_page_principale",
]
