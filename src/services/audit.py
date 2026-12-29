"""Audit des DONNÉES — lecture seule, zéro réseau : la définition de « fini ».

Un chiffre par famille d'erreur, pour la base entière ou quelques artistes.
C'est l'étalon du nettoyage (CORRECTIFS, phase 0), devenu le filet du chantier
B (AUDIT du 2026-10-11) : relevé en fin de chaque run CLI et comparé au
précédent du même artiste, une famille qui MONTE est un run qui a dégradé la
base.

Deux natures de familles, à ne pas confondre :

- les SUSPICIONS (`doublon_equivalent` … `echec_mal_classe`, ex-
  `scripts/audit_donnees.py`) : certaines comptent aussi des cas légitimes
  (une certif au titre tronqué par la source, une longue session filmée) ; le
  détail sert à les trier ;
- les INVARIANTS de persistance (`colonne_verdict`, `soeurs_divergentes`,
  `orphelin`, `schema`) : leur cible est ZÉRO. Une colonne dérivée qui ne suit
  pas ses observations, une fiche sœur restée sur une autre valeur, une ligne
  liée à une fiche disparue, une colonne physique hors de `schema.py` sont des
  défauts de code, pas des cas à trier.

Le panneau « À trancher » (`services.revue`) reste distinct : il produit des cas
pour un HUMAIN, avec mémoire des verdicts ; l'audit, lui, compte.

Chaque cas porte une NATURE (2026-10-19) : `erreur` pour les familles de
l'audit, celle du panneau pour ses cas (décision, à faire par un run, pour
information). Le CRITÈRE de fin du gel (AUDIT §7) ne compte que les erreurs et
les décisions ; c'est aussi lui qu'une fin de run compare (`en_hausse`).

FAÇADE depuis le 2026-12-23 (§6 de la revue) : le code vit dans
`services/familles_audit/`. ⚠ Ici, des noms, pas des réglages : le dossier des
images se lit et se règle dans `familles_audit.images` seulement.
"""

from src.services.familles_audit.angles_morts import (
    MARGE_DU_TOTAL,
    PAGE_NON_LUE_JOURS,
    SEUIL_D_UN_SAUT,
    auditeurs_qui_sautent,
    compteurs_chez_une_version,
    compteurs_qui_sautent,
    dates_futures_dementies,
    isrc_dementis,
    pages_jamais_lues,
    pistes_mal_numerotees,
    pistes_sans_numero,
    totaux_sous_une_piste,
    totaux_ytm_perimes,
)
from src.services.familles_audit.assemblage import (
    auditer,
    cas_nouveaux,
    detail,
    en_hausse,
    identite_du_cas,
    tableau,
)
from src.services.familles_audit.certifs import certifs, certifs_non_reliees, magasin_des_certifs
from src.services.familles_audit.corrections import corrections_dementies
from src.services.familles_audit.credits import (
    credit_graphie,
    credits_d_un_homonyme,
    credits_en_double,
    credits_libelle_dans_le_nom,
    credits_sans_personne,
    fiches_sans_participation,
)
from src.services.familles_audit.disques import (
    ANNEE_ANCIENNE,
    FICHES_MIN_DISQUE_HOMONYME,
    _disque_de_sessions,
    _disque_de_versions,
    dates_anciennes,
    dates_d_album,
    disques_acceptes_de,
    disques_en_bloc,
    disques_homonymes,
    editions_separees,
    hors_du_disque,
    parutions_deezer_des_fiches,
    projets_divergents,
    projets_sans_lien,
    singles_fondus,
    studio_sur_live,
)
from src.services.familles_audit.durees import (
    MOTS_PAR_SECONDE_COURT,
    _nature_d_une_duree,
    couverture_des_durees,
    duree_aberrante,
    duree_annoncee_par_le_titre,
    durees,
    est_un_segment,
    lrc_trop_longs,
    ouvertures_de_disque,
    paroles_breves,
    paroles_heritees_hors_debit,
    segments_de_mixtape_de,
)
from src.services.familles_audit.heritages import (
    ECHECS_PERPETUELS,
    echecs,
    heritage_sans_source,
    heritages_perimes,
)
from src.services.familles_audit.identite import (
    COLONNES_D_ID_PARTAGE,
    FAMILLES_DE_PAIRES,
    doublons_equivalents,
    fiches_lues_par_le_panneau,
    ids_partages,
    ids_partages_entre_artistes,
    ids_spotify_principaux_desalignes,
    isrc_d_une_autre_fiche,
    juge_des_ids_spotify,
    meme_enregistrement,
    profils_spotify_connus,
    uris_de_l_embed,
)
from src.services.familles_audit.images import photos_par_defaut, pochettes_photo
from src.services.familles_audit.invariants import (
    CIBLES_DES_LIENS,
    COLONNES_A_PROVENANCE,
    EXCLUSIONS_D_ORPHELINS,
    IDENTITES_PLEIN_CONTRE_VIDE,
    IDS_DE_CATALOGUE,
    VERDICTS_D_ENREGISTREMENT,
    VERDICTS_PLEIN_CONTRE_VIDE,
    _volatile,
    colonnes_liees,
    colonnes_sans_provenance,
    colonnes_verdict,
    ecarts_de_schema,
    orphelins,
    refus_vivants,
    soeurs_divergentes,
)
from src.services.familles_audit.modele import (
    ERREUR,
    INDECIDABLE,
    NATURES,
    NATURES_DU_CRITERE,
    SOURCES_DUREE_PLATEFORME,
    Audit,
    Cas,
    _connexion,
    _par_artiste,
    _pistes,
)
from src.services.familles_audit.pages_gardees import (
    ECART_BPM,
    ECART_DUREE_EMBED_S,
    ECART_DUREE_PAGE_S,
    MARGE_PAGE_WEB_J,
    SOURCES_GENIUS,
    TOLERANCE_COMPTEUR,
    albums_d_un_autre,
    dates_a_corriger,
    ecarts_avec_les_pages,
    mesures_reccobeats,
    parutions_a_corriger,
    parutions_remises_en_ligne,
    profils_d_un_autre,
)
from src.services.familles_audit.pages_paroles import lrc_d_un_autre, paroles_de_leur_page
from src.services.familles_audit.panneau import (
    FAMILLES_PAR_LIGNE,
    INFORMATIONS_JUSTES,
    MEMES_SUJETS,
    a_trancher,
    cas_indecidables_de,
    familles_revue,
    montres_par_le_panneau,
    pages_desactivees,
    sans_informations_justes,
    toutes_les_familles,
    tranches_indecidables,
    un_cas_par_enregistrement,
)
from src.services.familles_audit.paroles import (
    instrumentaux,
    lrc,
    lrc_decales,
    paroles_identiques,
    tetes_fabriquees,
)
from src.services.familles_audit.reference import (
    apres_run,
    chemin_reference,
    ecrire_reference,
    indecidables_de,
    lire_reference,
    resume_fin_de_run,
)
from src.services.familles_audit.streams import (
    ids_spotify_sans_compteur,
    liens_jamais_mesures,
    streams,
    videos_mortes_sans_preuve,
)
from src.services.familles_audit.table import (
    FAMILLES,
    FAMILLES_DECISION,
    FAMILLES_HORS_CRITERE,
    INVARIANTS,
)
from src.services.panneau.modele import DECISION, INFORMATION, RUN
from src.utils.credit_roles import SOURCES_DE_TEXTE
from src.utils.duree_youtube import court_par_nature
from src.utils.meme_enregistrement import durees_par_identifiant

__all__ = [
    "ANNEE_ANCIENNE",
    "Audit",
    "CIBLES_DES_LIENS",
    "COLONNES_A_PROVENANCE",
    "COLONNES_D_ID_PARTAGE",
    "Cas",
    "DECISION",
    "ECHECS_PERPETUELS",
    "ERREUR",
    "EXCLUSIONS_D_ORPHELINS",
    "FAMILLES",
    "FAMILLES_DECISION",
    "FAMILLES_DE_PAIRES",
    "FAMILLES_HORS_CRITERE",
    "FAMILLES_PAR_LIGNE",
    "FICHES_MIN_DISQUE_HOMONYME",
    "IDENTITES_PLEIN_CONTRE_VIDE",
    "IDS_DE_CATALOGUE",
    "INDECIDABLE",
    "INFORMATION",
    "INFORMATIONS_JUSTES",
    "INVARIANTS",
    "MARGE_DU_TOTAL",
    "MEMES_SUJETS",
    "MOTS_PAR_SECONDE_COURT",
    "NATURES",
    "NATURES_DU_CRITERE",
    "PAGE_NON_LUE_JOURS",
    "SEUIL_D_UN_SAUT",
    "TOLERANCE_COMPTEUR",
    "ECART_DUREE_EMBED_S",
    "ECART_DUREE_PAGE_S",
    "albums_d_un_autre",
    "ecarts_avec_les_pages",
    "lrc_d_un_autre",
    "lrc_decales",
    "ECART_BPM",
    "MARGE_PAGE_WEB_J",
    "SOURCES_GENIUS",
    "dates_a_corriger",
    "mesures_reccobeats",
    "parutions_a_corriger",
    "parutions_remises_en_ligne",
    "paroles_de_leur_page",
    "pistes_mal_numerotees",
    "profils_d_un_autre",
    "RUN",
    "SOURCES_DE_TEXTE",
    "SOURCES_DUREE_PLATEFORME",
    "VERDICTS_D_ENREGISTREMENT",
    "VERDICTS_PLEIN_CONTRE_VIDE",
    "_connexion",
    "_disque_de_sessions",
    "_disque_de_versions",
    "_nature_d_une_duree",
    "_par_artiste",
    "_pistes",
    "_volatile",
    "a_trancher",
    "apres_run",
    "auditer",
    "cas_indecidables_de",
    "cas_nouveaux",
    "certifs",
    "certifs_non_reliees",
    "chemin_reference",
    "colonnes_liees",
    "colonnes_sans_provenance",
    "colonnes_verdict",
    "compteurs_chez_une_version",
    "court_par_nature",
    "couverture_des_durees",
    "corrections_dementies",
    "credit_graphie",
    "credits_d_un_homonyme",
    "credits_en_double",
    "credits_libelle_dans_le_nom",
    "credits_sans_personne",
    "dates_anciennes",
    "dates_d_album",
    "dates_futures_dementies",
    "detail",
    "disques_acceptes_de",
    "disques_en_bloc",
    "disques_homonymes",
    "doublons_equivalents",
    "duree_aberrante",
    "duree_annoncee_par_le_titre",
    "durees",
    "durees_par_identifiant",
    "ecarts_de_schema",
    "echecs",
    "ecrire_reference",
    "editions_separees",
    "en_hausse",
    "est_un_segment",
    "familles_revue",
    "fiches_lues_par_le_panneau",
    "fiches_sans_participation",
    "heritage_sans_source",
    "heritages_perimes",
    "hors_du_disque",
    "identite_du_cas",
    "ids_partages",
    "ids_partages_entre_artistes",
    "ids_spotify_principaux_desalignes",
    "ids_spotify_sans_compteur",
    "indecidables_de",
    "instrumentaux",
    "isrc_d_une_autre_fiche",
    "isrc_dementis",
    "juge_des_ids_spotify",
    "liens_jamais_mesures",
    "lire_reference",
    "lrc",
    "lrc_trop_longs",
    "magasin_des_certifs",
    "meme_enregistrement",
    "montres_par_le_panneau",
    "orphelins",
    "ouvertures_de_disque",
    "pages_desactivees",
    "pages_jamais_lues",
    "paroles_breves",
    "paroles_heritees_hors_debit",
    "paroles_identiques",
    "parutions_deezer_des_fiches",
    "photos_par_defaut",
    "pochettes_photo",
    "profils_spotify_connus",
    "projets_divergents",
    "projets_sans_lien",
    "refus_vivants",
    "resume_fin_de_run",
    "sans_informations_justes",
    "segments_de_mixtape_de",
    "singles_fondus",
    "soeurs_divergentes",
    "streams",
    "studio_sur_live",
    "tableau",
    "tetes_fabriquees",
    "totaux_sous_une_piste",
    "totaux_ytm_perimes",
    "pistes_sans_numero",
    "compteurs_qui_sautent",
    "auditeurs_qui_sautent",
    "toutes_les_familles",
    "tranches_indecidables",
    "un_cas_par_enregistrement",
    "uris_de_l_embed",
    "videos_mortes_sans_preuve",
]
