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
"""

from __future__ import annotations

import collections
import json
import re
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from src.config import IMAGES_DIR
from src.observability.issues import requalification_du_message
from src.observability.repository import PREFIXE_VIDEO_MORTE
from src.services.revue import (
    DECISION,
    INFORMATION,
    RUN,
    _titre_sans_feat,
)
from src.utils import meme_enregistrement as me
from src.utils import vues_comptees
from src.utils.artist_repository import ALIAS_LETTRES_MIN
from src.utils.cert_titres import certif_du_morceau
from src.utils.compteurs_partages import titres_parents
from src.utils.concordance_paroles import (
    jugeable,
    paroles_de_reference,
    recouvrement_bigrammes,
)
from src.utils.credit_roles import SOURCES_DE_TEXTE  # noqa: F401 (lu par les familles)
from src.utils.duree_youtube import (
    DUREE_MAX_MORCEAU,
    DUREE_MIN_MORCEAU,
    FICHE_EMISSION,
    NON_MORCEAU,
    court_par_nature,
    dementie_par_les_paroles,
    est_un_clip,
    segment_de_dj_mix,
    trop_courte_pour_les_paroles,
)
from src.utils.forme_parution import single_fondu
from src.utils.meme_enregistrement import (
    durees_par_identifiant,
    fusion_par_isrc,
)
from src.utils.participation import (
    SQL_SIGNATURES_DE_DISQUES,
    est_un_homonyme,
    sans_participation,
    signe_son_disque,
)
from src.utils.sources_par_id import CATALOGUES
from src.utils.title_matching import contains_as_words, meme_album, normalize_name, normalize_title
from src.utils.track_mapper import recherche_de_ligne
from src.utils.track_repository import CHAMP_COMPTEURS_YTM, lire_compteurs_ytm, total_ytm
from src.utils.track_soeurs import SQL_RELATIONS_PENDANTES
from src.utils.version_descriptors import (
    meme_socle,
    meme_titre_normalise,
    porte_une_version,
    studio_sur_disque_live,
    titre_generique,
    titre_plus_long,
    titres_equivalents,
)
from src.utils.version_heritage import est_instrumental
from src.utils.video_nommee import session_live, video_nomme
from src.utils.youtube_utils import extract_video_id

#: Nature des cas des familles de l'audit (suspicions et invariants).
ERREUR = "erreur"
#: Une donnée suspecte qu'AUCUNE source ne départage : pas de durée plateforme,
#: seulement des sources faibles en désaccord (décision utilisateur 2026-10-31 :
#: « si on ne peut pas trancher entre deux durées, on ne tranche pas »). Hors du
#: critère, mais gardée à l'affichage pour ne pas la perdre de vue.
INDECIDABLE = "indecidable"
#: Sources d'une durée qui FONT FOI : catalogues lus par leur identifiant, et le
#: choix de l'utilisateur. Sans aucune, une durée n'est qu'un choix entre
#: sources faibles (vidéo, Discogs, legacy, SongBPM).
SOURCES_DUREE_PLATEFORME = frozenset({*CATALOGUES, "manual"})
#: Les natures, dans l'ordre d'affichage, et celles que compte le critère de
#: fin du gel (décision utilisateur 2026-10-19).
NATURES = {
    ERREUR: "erreurs",
    DECISION: "décisions",
    RUN: "à faire par un run",
    INFORMATION: "pour information",
    INDECIDABLE: "indécidables (aucune source ne tranche)",
}
NATURES_DU_CRITERE = (ERREUR, DECISION)


@dataclass
class Cas:
    famille: str
    artiste: str
    pistes: list[int]
    libelle: str
    nature: str = ERREUR


@dataclass
class Audit:
    date: str
    perimetre: str
    cas: list[Cas] = field(default_factory=list)
    #: Les cas du critère ABSENTS de l'audit précédent (`apres_run`) : hors de
    #: `vers_dict`, ils ne servent qu'au compte rendu de fin de run.
    nouveaux: list[Cas] = field(default_factory=list)
    #: Indécidables de l'audit précédent (`apres_run`), None sans référence :
    #: hors de `vers_dict`, pour l'avertissement du compte rendu.
    indecidables_avant: int | None = None
    #: Couverture des durées (`couverture_des_durees`) : une mesure, pas une
    #: famille — hors des cas et du critère.
    couverture_durees: dict[str, int] = field(default_factory=dict)

    def compte(self) -> dict[str, int]:
        return dict(collections.Counter(c.famille for c in self.cas))

    def compte_critere(self) -> dict[str, int]:
        """`compte()` restreint aux cas du critère (erreurs et décisions)."""
        return dict(
            collections.Counter(c.famille for c in self.cas if c.nature in NATURES_DU_CRITERE)
        )

    def par_nature(self) -> dict[str, int]:
        compte = dict.fromkeys(NATURES, 0)
        for c in self.cas:
            compte[c.nature] += 1
        return compte

    def critere(self) -> int:
        """Le chiffre du critère de fin du gel : erreurs + décisions."""
        return sum(n for nature, n in self.par_nature().items() if nature in NATURES_DU_CRITERE)

    def vers_dict(self) -> dict:
        return {
            "date": self.date,
            "perimetre": self.perimetre,
            "compte": self.compte(),
            "compte_critere": self.compte_critere(),
            "par_nature": self.par_nature(),
            "critere": self.critere(),
            "couverture_durees": self.couverture_durees,
            "cas": [asdict(x) for x in self.cas],
        }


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
    "disque_homonyme": "disque d'au moins 3 fiches, ni page Genius ni ID Spotify d'un profil connu (homonyme ?)",
    "hors_du_disque": "fiche absente de la liste Deezer de sa parution, sa piste sur une autre édition du disque",
    # ── Hors critère (natures `RUN` et `INFORMATION`) ──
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
    "soeur_non_reliee",
    "disque_en_bloc",
    "projets_divergents",
    "video_morte_sans_preuve",
)

#: Les familles de l'audit dont AUCUN cas n'est une erreur (« à faire par un
#: run », « pour information ») : hors du bloc des erreurs du tableau, où elles
#: s'affichaient à 0 sans paraître ailleurs (1 319 cas cachés le 2026-11-09).
FAMILLES_HORS_CRITERE = (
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


def _connexion(db_path) -> sqlite3.Connection:
    c = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    return c


def _pistes(c, artistes: list[int] | None):
    sql = "SELECT t.*, a.name AS artiste FROM tracks t JOIN artists a ON a.id = t.artist_id"
    if artistes:
        sql += f" WHERE t.artist_id IN ({','.join('?' * len(artistes))})"
    return c.execute(sql, artistes or []).fetchall()


def _credit_de_la_fiche(t, certs, cles_noms, normalize_text) -> bool:
    """La pose (`certification_enricher._qui_chercher`) ne donne la certif d'un
    morceau dont le principal est un AUTRE (feat, reprise, production) que si
    l'organisme nomme ce principal, ou s'il déclare la sortie de la fiche
    (`meme_sortie_declaree` : « CHOUPETTA » de la compilation *Art de rue*,
    créditée au seul SOFIANE, est le « Choupetta » de HMZ). L'audit ne compte
    en erreur que ce que la pose admet (2026-11-24)."""
    from src.utils.certification_enricher import _noms_du_credit, meme_sortie_declaree
    from src.utils.title_matching import names_match_as_words

    principal = _noms_du_credit(t["primary_artist_name"])
    if not principal or any(normalize_text(n) in cles_noms for n in principal):
        return True
    return any(
        names_match_as_words(n, e["artist_name"] or "")
        or meme_sortie_declaree(e.get("release_date"), t["release_date"])
        for e in certs
        for n in principal
    )


def _par_artiste(pistes) -> dict[int, list]:
    par = collections.defaultdict(list)
    for t in pistes:
        par[t["artist_id"]].append(t)
    return par


def _lib(t) -> str:
    return f"#{t['id']} «{t['title']}»"


# ── Suspicions ──────────────────────────────────────────────────────────────


def doublons_equivalents(par) -> list[Cas]:
    cas = []
    for ts in par.values():
        avec = [t for t in ts if t["genius_id"]]
        for s in (t for t in ts if not t["genius_id"]):
            if titre_generique(s["title"]):
                continue
            for g in avec:
                if titre_generique(g["title"]):
                    continue
                if titres_equivalents(_titre_sans_feat(s["title"]), _titre_sans_feat(g["title"])):
                    cas.append(
                        Cas(
                            "doublon_equivalent",
                            s["artiste"],
                            [s["id"], g["id"]],
                            f"{_lib(s)} (sans page) = {_lib(g)} g{g['genius_id']}",
                        )
                    )
    return cas


def ids_partages(par, durees: dict[int, dict] | None = None) -> list[Cas]:
    """Le même ID sur deux fiches d'un artiste qui ne sont pas lignes sœurs.

    Branche ISRC (règle du 2026-11-09, simulée : 5 cas sur 6) : deux fiches
    dont l'une JOINT au bout de son titre celui de l'autre et dont les durées
    lues par identifiant (`durees`) concordent à ± 2 s sont le MÊME
    enregistrement sous deux pages (« 93 Empire » de Kery James,
    `meme_enregistrement.fusion_par_isrc`) : une décision de fusion, que montre
    le panneau (`revue:meme_enregistrement`, 2026-11-10) — plus de cas ici.
    « Tigini (Remix) » (même ISRC, deux remix différents) reste une erreur."""
    durees = durees or {}
    cas = []
    for ts in par.values():
        for col in ("spotify_id", "deezer_id", "isrc", "apple_music_id"):
            groupes = collections.defaultdict(list)
            for t in ts:
                if t[col]:
                    groupes[t[col]].append(t)
            for valeur, g in groupes.items():
                pages = {t["genius_id"] for t in g}
                if col in ("spotify_id", "deezer_id") and None not in pages:
                    # Entre pages Genius : le panneau le juge (`revue:id_catalogue_partage`).
                    continue
                if len(g) > 1 and (len(pages) > 1 or None in pages):
                    if col == "isrc" and len(g) == 2 and fusion_par_isrc(g[0], g[1], durees):
                        # Le même enregistrement sous deux pages : la décision de
                        # fusion est au panneau (`revue:meme_enregistrement`).
                        continue
                    libelle = f"{col} {valeur} : " + " | ".join(_lib(t) for t in g)
                    cas.append(
                        Cas("id_partage", g[0]["artiste"], [t["id"] for t in g], libelle, ERREUR)
                    )
    return cas


#: Colonnes d'identité comparées entre artistes (`ids_partages_entre_artistes`).
COLONNES_D_ID_PARTAGE = ("spotify_id", "deezer_id", "isrc", "apple_music_id")


def fiches_lues_par_le_panneau(dm, noms: list[str]) -> dict[str, set[int]]:
    """`{nom: ID des fiches}` que la fenêtre « À trancher » ouvre pour chaque
    artiste — sa discographie RÉUNIE (`discographie_reunie` : groupes entiers,
    part dans ses collectifs, périodes datées). Un artiste à la fois, seuls les
    ID gardés (toute la base en objets : ~950 Mo, 2026-11-10). `a_trancher` les
    note au passage ; cette fonction ne sert que sans le panneau."""
    lues = {}
    for nom in noms:
        artiste = dm.get_artist_by_name(nom)
        if artiste is not None:
            lues[nom] = {t.id for t in dm.discographie_reunie(artiste)}
    return lues


def ids_partages_entre_artistes(pistes, lus_ensemble=()) -> list[Cas]:
    """PUR. Le même ID Spotify, Deezer, ISRC ou Apple sur des fiches
    d'artistes DIFFÉRENTS qui ne sont pas des lignes sœurs (2026-11-09) — ce que
    `ids_partages`, qui lit un artiste à la fois, ne voit pas. Base entière
    seulement. Ne recompte ni une paire d'un même artiste (`ids_partages`), ni
    un ID Spotify / Deezer entre deux PAGES que le panneau lit ENSEMBLE
    (`revue:id_catalogue_partage`) : `lus_ensemble` porte, par artiste, les ID
    des fiches de sa discographie réunie — la règle exacte du panneau, pas une
    approximation par les liens de formation (un collectif n'apporte que les
    morceaux où le membre est présent, 2026-11-10).

    Deux natures, selon ce que les fiches sont :
    - deux pages Genius différentes : l'une porte l'ID d'une autre — une ERREUR
      (`id_partage_artistes` ; « Lollipop (French Remix) » de Booba sur l'ID
      Apple du « Lollipop (Remix) » de Kanye West, 2026-11-09) ;
    - une fiche SANS page au même ID qu'une fiche d'un autre artiste : le plus
      souvent la même piste vue par la plateforme chez l'invité, une ligne sœur
      que rien n'a reliée (« Gangsta Shit » d'Isha, sans page, à l'ISRC de la
      page d'Aketo) — une DÉCISION (`soeur_non_reliee`) : relier ou fusionner.
      Sauf la piste d'un autre sur le disque de l'artiste
      (`_pistes_d_un_autre_sur_son_disque`) : juste, rien à relier.
    Deux fiches SANS page de deux artistes au même ID ne sont pas un cas : la
    piste vue chez chaque artiste crédité (18 groupes le 2026-11-09, tous des
    collaborations sans page Genius)."""
    lectures: dict[int, set[int]] = collections.defaultdict(set)
    for i, fiches in enumerate(lus_ensemble):
        for tid in fiches:
            lectures[tid].add(i)
    cas = []
    for col in COLONNES_D_ID_PARTAGE:
        groupes = collections.defaultdict(list)
        for t in pistes:
            valeur = str(t[col] or "").strip().upper()
            if valeur:
                groupes[valeur].append(t)
        for valeur, g in sorted(groupes.items()):
            if len({t["artist_id"] for t in g}) < 2:
                continue
            # L'enregistrement d'une fiche : sa page, sinon elle-même. Un artiste
            # qui porte déjà deux de ces enregistrements le montre à `ids_partages`.
            par_artiste = collections.defaultdict(set)
            for t in g:
                par_artiste[t["artist_id"]].add(t["genius_id"] or f"#{t['id']}")
            impliquees: dict[int, object] = {}
            for i, a in enumerate(g):
                for b in g[i + 1 :]:
                    if a["artist_id"] == b["artist_id"]:
                        continue
                    if a["genius_id"] and a["genius_id"] == b["genius_id"]:
                        continue  # lignes sœurs
                    if not a["genius_id"] and not b["genius_id"]:
                        # Deux fiches sans page : la même piste vue chez chaque
                        # artiste crédité, des lignes sœurs que rien ne peut relier
                        # (pas de page) — 18 cas le 2026-11-09, tous ainsi.
                        continue
                    paire = {a["genius_id"] or f"#{a['id']}", b["genius_id"] or f"#{b['id']}"}
                    if any(paire <= portes for portes in par_artiste.values()):
                        continue  # vu par `ids_partages` chez un artiste
                    if (
                        col in ("spotify_id", "deezer_id")
                        and a["genius_id"]
                        and b["genius_id"]
                        and lectures[a["id"]] & lectures[b["id"]]
                    ):
                        continue  # une même fenêtre du panneau lit les deux fiches
                    impliquees[a["id"]] = a
                    impliquees[b["id"]] = b
            if not impliquees:
                continue
            fiches = sorted(impliquees.values(), key=lambda t: t["id"])
            pages = {t["genius_id"] for t in fiches if t["genius_id"]}
            sans_page = any(not t["genius_id"] for t in fiches)
            famille, nature = (
                ("soeur_non_reliee", DECISION)
                if sans_page and len(pages) <= 1
                else ("id_partage_artistes", ERREUR)
            )
            if famille == "soeur_non_reliee" and _pistes_d_un_autre_sur_son_disque(fiches):
                nature = INFORMATION
            cas.append(
                Cas(
                    famille,
                    fiches[0]["artiste"],
                    [t["id"] for t in fiches],
                    f"{col} {valeur} : "
                    + " | ".join(
                        f"{_lib(t)} {t['artiste']}"
                        + (f" g{t['genius_id']}" if t["genius_id"] else " (sans page)")
                        for t in fiches
                    ),
                    nature,
                )
            )
    return cas


def _pistes_d_un_autre_sur_son_disque(fiches) -> bool:
    """PUR. Chaque fiche sans page du groupe est la piste d'un AUTRE interprète
    posée sur un disque de l'artiste, au titre même de la page (« Echelon Music »
    de Suikon Blaz AD chez Vald) : la page ne crédite pas l'artiste, il n'y a
    rien à relier. Mesuré le 2026-12-21 au détail Genius : 0 page sur 15 ne
    crédite l'artiste. Une fiche sans principal ou au nom de l'artiste, ou un
    autre titre, reste à décider."""
    from src.utils.participation import _est_l_artiste

    pages = [t for t in fiches if t["genius_id"]]
    return all(
        t["primary_artist_name"]
        and not _est_l_artiste(t["primary_artist_name"], (t["artiste"],))
        and any(meme_titre_normalise(t["title"], p["title"]) for p in pages)
        for t in fiches
        if not t["genius_id"]
    )


def lrc(par) -> list[Cas]:
    cas = []
    for ts in par.values():
        groupes = collections.defaultdict(list)
        for t in ts:
            if t["lyrics_synced"] and len(t["lyrics_synced"]) > 100:
                groupes[t["lyrics_synced"].strip()].append(t)
        for g in groupes.values():
            if len(g) < 2:
                continue
            for t in g:
                ref = paroles_de_reference(t["lyrics"], t["lyrics_source"])
                if not (ref and jugeable(ref)):
                    for o in g:
                        if o["id"] == t["id"]:
                            continue
                        oref = paroles_de_reference(o["lyrics"], o["lyrics_source"])
                        if not (oref and jugeable(oref)):
                            continue
                        if (recouvrement_bigrammes(oref, o["lyrics_synced"]) or 0) < 0.6:
                            continue
                        if titres_equivalents(t["title"], o["title"]) or meme_socle(
                            t["title"], o["title"]
                        ):
                            continue
                        cas.append(
                            Cas(
                                "lrc_emprunte",
                                t["artiste"],
                                [t["id"], o["id"]],
                                f"{_lib(t)} ({t['lyrics_synced_source']}) porte le LRC de {_lib(o)}",
                            )
                        )
                        break
                if porte_une_version(t["title"]):
                    for o in g:
                        if (
                            o["id"] != t["id"]
                            and not porte_une_version(o["title"])
                            and meme_socle(t["title"], o["title"])
                        ):
                            # Deux durées à ± 2 s peuvent être le même audio : le
                            # juge de la pose (`revue.lrc_de_l_original`) ne les
                            # juge pas, l'audit ne les compte pas en erreur
                            # (« Just Don't Give A Fuck (EP Version) », 2026-11-02).
                            meme_audio = (
                                t["duration"]
                                and o["duration"]
                                and abs(int(t["duration"]) - int(o["duration"])) <= 2
                            )
                            cas.append(
                                Cas(
                                    "lrc_version",
                                    t["artiste"],
                                    [t["id"], o["id"]],
                                    f"{_lib(t)} {t['duration']}s = LRC de {_lib(o)} {o['duration']}s",
                                    INDECIDABLE if meme_audio else ERREUR,
                                )
                            )
                            break
    return cas


def paroles_identiques(par, durees: dict[int, dict] | None = None) -> list[Cas]:
    """Le même texte sur deux fiches d'un artiste aux titres NON équivalents
    (chantier D, 2026-10-13) : le pendant de `lrc_emprunte` pour les paroles
    — mesuré, 11 paires dont Josman « Fais le vide » / « Tous Les Jours ».
    Les lignes sœurs (même page Genius) et les versions d'un même socle n'en
    sont pas.

    Deux fiches dont les durées lues par identifiant (`durees`) DIFFÈRENT
    sont deux enregistrements : une version que le titre ne nomme pas (« Best
    Day Ever » / « BDE Bonus », 159 / 243 s), pour information (règle du
    2026-11-09, simulée : 3 cas sur 11, conformes à CORRECTIFS). Les mêmes
    durées ne prouvent pas un doublon.

    Règle du 2026-11-10 (les 7 erreurs restantes, étudiées une à une) : une
    relation Genius entre les deux pages explique le texte commun (information) ;
    deux textes servis par leurs propres pages Genius ne sont pas posés par
    notre code — doublon de pages ou version, à l'humain (décision). Reste une
    ERREUR le texte qu'un héritage (`heritage:<id>`) a posé sur une fiche.

    Versé au panneau le 2026-11-11 : deux textes de leurs propres pages sont une
    décision de fusion du ♊ `revue:meme_enregistrement` (action et mémoire) ;
    la famille ne la garde qu'en information. Le juge est commun
    (`meme_enregistrement.juger_textes_identiques`)."""
    durees = durees or {}
    libelles = {
        me.TEXTE_VERSIONS: (INFORMATION, ""),
        me.TEXTE_DUREES: (INFORMATION, " — durées différentes : version non nommée"),
        me.TEXTE_GENIUS: (INFORMATION, " — liées par Genius : version que la page nomme"),
        me.TEXTE_PAGES: (
            INFORMATION,
            " — texte de leurs pages Genius : décision au panneau (♊ meme_enregistrement)",
        ),
        me.TEXTE_ERREUR: (ERREUR, ""),
    }
    cas = []
    for ts in par.values():
        for a, b in me.paires_au_meme_texte(ts):
            nature, suite = libelles[me.juger_textes_identiques(a, b, durees)]
            libelle = f"{_lib(a)} et {_lib(b)} : mêmes paroles{suite}"
            cas.append(Cas("paroles_identiques", a["artiste"], [a["id"], b["id"]], libelle, nature))
    return cas


_champ = me.champ


#: Les familles qui jugent déjà une PAIRE de fiches d'un artiste : une paire
#: qu'elles montrent n'est pas reprise par `meme_enregistrement`.
FAMILLES_DE_PAIRES = ("doublon_equivalent", "id_partage", "paroles_identiques")


def meme_enregistrement(
    c,
    pistes,
    durees: dict[int, dict],
    cas_existants: list[Cas] = (),
    desactivees: set[int] = frozenset(),
) -> list[Cas]:
    """Deux fiches d'un artiste aux titres que le juge ne rapproche pas, aux
    paroles Genius à ≥ 90 % et aux durées par identifiant DIFFÉRENTES : une
    version que le titre ne nomme pas, pour INFORMATION. Aux durées à ± 2 s,
    c'est le même enregistrement sous deux pages, une DÉCISION de fusion : elle
    est au panneau « À trancher » (`revue:meme_enregistrement`, 2026-11-10), qui
    retient le « non » — l'audit la compte par là, plus ici. Sans durée d'un
    côté : indécidable, pas de cas.

    Juge : `utils.meme_enregistrement` (simulé le 2026-11-09 : 12 paires, 10
    justes ; branche identifiant non branchée, `id_partage` la couvre). Une
    paire déjà jugée — par une famille de paires (`FAMILLES_DE_PAIRES`), un
    verdict du panneau posé à la main qui nomme l'autre fiche ou une correction
    humaine — ne ressort pas ; le verdict d'une règle ne la tranche pas, et deux
    parties nommées (« Keep My Spirit Alive » / « pt 2 ») ne sont pas un doublon."""
    deja = me.paires_deja_tranchees(c, pistes)
    for x in cas_existants:
        if x.famille in FAMILLES_DE_PAIRES:
            deja |= {frozenset((a, b)) for a in x.pistes for b in x.pistes if a != b}
    jugees = [t for t in pistes if t["id"] not in desactivees]
    cas = []
    for x in me.juger_paires(_par_artiste(jugees), me.Identifiants(c, jugees), durees):
        if x["communs"] or x["paire"] in deja:
            continue  # branche identifiant : `id_partage`
        if x["verdict"] == me.VERSION:
            quoi = "durées différentes : version non nommée"
        elif x["verdict"] == me.DEUX_ENREGISTREMENTS:
            quoi = "ISRC et compteurs Spotify différents : autre version"
        else:
            continue  # `me.MEME` : la décision de fusion est au panneau
        nature = INFORMATION
        a, b = x["fiches"]
        cas.append(
            Cas(
                "meme_enregistrement",
                a["artiste"],
                [a["id"], b["id"]],
                f"{_lib(a)} et {_lib(b)} : paroles à {x['paroles']:.0%}, durées par "
                f"identifiant à {x['ecart']} s — {quoi}",
                nature,
            )
        )
    return cas


def instrumentaux(pistes) -> list[Cas]:
    """Un instrumental (constaté, ou au titre instrumental) qui porte un LRC
    ou des paroles. Le titre se juge comme au constat
    (`versions.constater_instrumentaux`) : `version_heritage.est_instrumental`."""
    cas = []
    for t in pistes:
        titre_instru = est_instrumental(t["title"])
        a_paroles = bool((t["lyrics"] or "").strip())
        if (t["instrumental"] == 1 and (a_paroles or t["lyrics_synced"])) or (
            titre_instru and t["lyrics_synced"]
        ):
            cas.append(
                Cas(
                    "instrumental_lrc",
                    t["artiste"],
                    [t["id"]],
                    f"{_lib(t)} constat={t['instrumental']} paroles={len(t['lyrics'] or '')} "
                    f"LRC={t['lyrics_synced_source'] or 'non'}",
                )
            )
    return cas


def durees(c, pistes) -> list[Cas]:
    ids = {t["id"]: t for t in pistes}
    cas = []
    videos = collections.defaultdict(list)
    for r in c.execute("SELECT track_id, title, source FROM track_videos"):
        if r["track_id"] in ids and r["title"]:
            videos[r["track_id"]].append(SimpleNamespace(title=r["title"], source=r["source"]))
    for r in c.execute(
        "SELECT track_id, value FROM observations WHERE field='duration' AND source='youtube_video'"
    ):
        t = ids.get(r["track_id"])
        if t is None or str(t["duration"]) != str(r["value"]):
            continue  # seule la durée RETENUE en colonne compte
        # La MÊME règle que le run YTM (`duree_youtube`, CORRECTIFS 1.10).
        fiche = SimpleNamespace(title=t["title"])
        vids = videos.get(t["id"], [])
        if not any(
            not NON_MORCEAU.search(v.title)
            and not est_un_clip(v.title, fiche.title)
            and video_nomme(fiche, v)
            for v in vids
        ):
            cas.append(
                Cas(
                    "duree_video",
                    t["artiste"],
                    [t["id"]],
                    f"{_lib(t)} {t['duration']}s ← «{(vids[0].title if vids else '?')[:70]}»",
                )
            )
    suspectes = {}
    for t in pistes:
        try:
            d = int(t["duration"]) if t["duration"] is not None else None
        except (TypeError, ValueError):
            d = None
        if d is not None and (
            d < DUREE_MIN_MORCEAU and not court_par_nature(t["title"]) or d > DUREE_MAX_MORCEAU
        ):
            suspectes[t["id"]] = (t, d)
    observees = collections.defaultdict(dict)
    if suspectes:
        from src.utils.track_mapper import _clean_duration

        for r in c.execute(
            "SELECT track_id, source, value FROM observations WHERE field='duration'"
        ):
            if r["track_id"] in suspectes:
                observees[r["track_id"]][r["source"]] = _clean_duration(r["value"])
    ouvertures = ouvertures_de_disque(c) if suspectes else set()
    editions = collections.defaultdict(list)
    if suspectes:
        for r in c.execute(
            "SELECT track_id, duration FROM track_editions WHERE duration IS NOT NULL"
        ):
            if r["track_id"] in suspectes:
                editions[r["track_id"]].append(int(r["duration"]))
    for tid, (t, d) in suspectes.items():
        if not duree_aberrante(
            t["title"],
            d,
            observees[tid],
            paroles_de_reference(t["lyrics"], t["lyrics_source"]),
            ouverture=tid in ouvertures,
            editions=editions[tid],
        ):
            continue
        cas.append(
            Cas(
                "duree_aberrante",
                t["artiste"],
                [t["id"]],
                f"{_lib(t)} {d}s",
                _nature_d_une_duree(observees[tid]),
            )
        )
    cas += lrc_trop_longs(c, pistes)
    segments = segments_de_mixtape_de(c)
    rapides = []
    for t in pistes:
        ref = paroles_de_reference(t["lyrics"], t["lyrics_source"])
        if (
            t["duration"]
            and trop_courte_pour_les_paroles(t["duration"], ref)
            and not segment_de_dj_mix(t["title"], t["album"])
            and not est_un_segment(t, segments)
        ):
            rapides.append((t, ref))
    durees_rapides = collections.defaultdict(dict)
    if rapides:
        from src.utils.track_mapper import _clean_duration

        suivies = {t["id"] for t, _ in rapides}
        for r in c.execute(
            "SELECT track_id, source, value FROM observations WHERE field='duration'"
        ):
            if r["track_id"] in suivies:
                durees_rapides[r["track_id"]][r["source"]] = _clean_duration(r["value"])
    for t, ref in rapides:
        if not paroles_heritees_hors_debit(
            t["lyrics_source"], int(t["duration"]), durees_rapides[t["id"]]
        ):
            mots = len(ref.split())
            cas.append(
                Cas(
                    "duree_paroles",
                    t["artiste"],
                    [t["id"]],
                    f"{_lib(t)} {t['duration']}s, {mots} mots",
                )
            )
    return cas


def paroles_heritees_hors_debit(source: str | None, duree: int, observees: dict) -> bool:
    """PUR. Des paroles HÉRITÉES d'une autre fiche (`heritage:<id>`) ne
    démentent pas une durée que deux catalogues donnent à ± 2 s : un extrait de
    live porte le texte entier du studio (« Le monde de demain (Live à
    Paris-Bercy 2008) », 34 s, 540 mots ; décision utilisateur 2026-11-25,
    simulée sur toute la base : les 3 cas, 281 fiches concernées)."""
    if not (source or "").lower().startswith("heritage"):
        return False
    accords = [
        s
        for s in CATALOGUES
        if observees.get(s) is not None and abs(int(observees[s]) - duree) <= 2
    ]
    return len(accords) >= 2


def lrc_trop_longs(c, pistes) -> list[Cas]:
    """Un LRC minuté au-delà de la durée : l'un des deux est faux (2026-10-13).
    Durée CONFIRMÉE, la garde du résolveur le refuse — le voir ici dit qu'il a
    échappé à la garde ; durée isolée, c'est peut-être elle qui ment (« Swagger
    Like Us » à 167 s) : à trancher."""
    from src.utils.lrc_garde import ECART_DUREE_S, duree_confirmee, fin_du_lrc
    from src.utils.track_mapper import _clean_duration

    avec_lrc = {t["id"]: t for t in pistes if t["lyrics_synced"] and t["duration"]}
    durees_vues = collections.defaultdict(dict)
    for r in c.execute("SELECT track_id, source, value FROM observations WHERE field='duration'"):
        if r["track_id"] in avec_lrc:
            durees_vues[r["track_id"]][r["source"]] = _clean_duration(r["value"])
    cas = []
    for tid, t in avec_lrc.items():
        fin = fin_du_lrc(t["lyrics_synced"])
        try:
            d = int(t["duration"])
        except (TypeError, ValueError):
            continue
        if not fin or fin <= d + ECART_DUREE_S:
            continue
        fiche = SimpleNamespace(duration=d, durations_observees=durees_vues[tid])
        etat = "confirmée" if duree_confirmee(fiche) else "non confirmée"
        cas.append(
            Cas(
                "lrc_trop_long",
                t["artiste"],
                [tid],
                f"{_lib(t)} LRC jusqu'à {fin}s, durée {d}s ({etat})",
                _nature_d_une_duree(durees_vues[tid]),
            )
        )
    return cas


def _nature_d_une_duree(observees: dict) -> str:
    """PUR. Une durée suspecte sans AUCUNE source qui fait foi
    (`SOURCES_DUREE_PLATEFORME`) est indécidable : un choix entre sources
    faibles (BULLY V1 : Discogs 2 711 s, une vidéo 1 278 s). Sinon, une erreur."""
    return ERREUR if SOURCES_DUREE_PLATEFORME & set(observees) else INDECIDABLE


#: Une durée écrite dans le titre : « 16'30 », « 16’30'' », « 16 min 30 ».
_DUREE_DU_TITRE = re.compile(r"\b(\d{1,2})\s*(?:['’′]|min\s*)(\d{2})\b")


def duree_annoncee_par_le_titre(titre: str | None) -> int | None:
    """PUR. La durée (s) que le titre annonce, s'il en écrit une."""
    m = _DUREE_DU_TITRE.search(titre or "")
    if not m or int(m.group(2)) >= 60:
        return None
    return int(m.group(1)) * 60 + int(m.group(2))


def ouvertures_de_disque(c) -> set[int]:
    """Les fiches en PREMIÈRE place d'un disque qui n'est pas un single (place
    Deezer ou Apple, `release_tracks.track_number`)."""
    return {
        r[0]
        for r in c.execute(
            "SELECT rt.track_id FROM release_tracks rt JOIN releases r ON r.id = rt.release_id "
            "WHERE rt.track_number = 1 AND COALESCE(rt.disc_number, 1) = 1 "
            "AND COALESCE(r.record_type, '') != 'single'"
        )
    }


#: Mots par seconde sous lesquels des paroles tiennent dans une durée courte.
MOTS_PAR_SECONDE_COURT = 1.0


def paroles_breves(paroles: str | None, duree: int) -> bool:
    """PUR. Des paroles Genius, hors descriptions entre crochets (« [Bruit de
    pas] »), qui tiennent largement dans la durée (≤ 1 mot/s)."""
    if paroles is None:
        return False
    texte = re.sub(r"\[[^\]]*\]", " ", paroles)
    return len(texte.split()) <= MOTS_PAR_SECONDE_COURT * duree


def duree_aberrante(
    titre,
    duree: int,
    observees: dict,
    paroles: str | None,
    *,
    ouverture: bool = False,
    editions=(),
) -> bool:
    """PUR. Une durée hors de 25 s - 15 min qui reste INEXPLIQUÉE.

    Expliquée : deux catalogues indépendants la donnent (« ISABELLA » 9 s,
    « 13 Organisé » 24 min, les interludes d'IAM) — `lrc_garde.duree_confirmee`
    — ou, au-delà de 15 min, la fiche est une émission (Grünt, Rentre dans le
    Cercle, freestyle, live) : la MÊME règle que la pose de la durée
    (`duree_youtube.FICHE_EMISSION`), sauf si ses paroles la démentent
    (`dementie_par_les_paroles`, le juge du verdict).

    Sous 25 s, une durée qu'une plateforme qui fait foi donne est expliquée
    par l'OUVERTURE du disque (première place, hors single : l'intro de
    l'album) ou par des paroles brèves (`paroles_breves`) — « Je vous l'ai
    dit » d'Oxmo Puccino, 22 s, cinq mots, première piste de *L'amour est
    mort* (décision utilisateur 2026-11-25). Une plateforme et une autre
    ÉDITION du même enregistrement à ± 2 s (`track_editions` : l'original et
    son remaster) l'expliquent aussi, à toute durée (même décision)."""
    from src.utils.lrc_garde import duree_confirmee

    fiche = SimpleNamespace(duration=duree, durations_observees=observees)
    if duree_confirmee(fiche):
        return False
    if SOURCES_DUREE_PLATEFORME & set(observees) and any(
        abs(int(e) - duree) <= 2 for e in editions
    ):
        return False
    if (
        duree < DUREE_MIN_MORCEAU
        and SOURCES_DUREE_PLATEFORME & set(observees)
        and (ouverture or paroles_breves(paroles, duree))
    ):
        return False
    if (annoncee := duree_annoncee_par_le_titre(titre)) and abs(annoncee - duree) <= 30:
        # « 16'30 contre la censure » (Akhenaton, 1 012 s) : le titre le dit
        # (constat utilisateur 2026-11-24).
        return False
    if duree > DUREE_MAX_MORCEAU and FICHE_EMISSION.search(titre or ""):
        return dementie_par_les_paroles(duree, paroles)
    return True


def certifs(pistes) -> list[Cas]:
    from src.utils.certification_enricher import certif_du_generique

    cas = []
    for t in pistes:
        if not t["certifications"] or t["certifications"] in ("[]", ""):
            continue
        version = porte_une_version(t["title"])
        for e in json.loads(t["certifications"]):
            if e.get("echo"):
                continue
            ct = e.get("title") or ""
            lib = (
                f"{_lib(t)} ← {e.get('body')} «{ct}» ({e.get('artist_name')}) "
                f"{e.get('certification')} {e.get('certification_date')}"
            )
            if e.get("category") == "album":
                cas.append(Cas("certif_album", t["artiste"], [t["id"]], lib))
                continue
            if meme_titre_normalise(t["title"], ct) or titres_equivalents(t["title"], ct):
                continue
            # « INTRO » sur « Intro (Jefe) » : prouvée par le disque et la sortie.
            if certif_du_generique(t["title"], t["album"], t["release_date"], e):
                continue
            if titre_plus_long(t["title"], ct):
                famille = "certif_plus_long"
            elif version and not porte_une_version(ct) and meme_socle(t["title"], ct):
                famille = "certif_version"
            else:
                famille = "certif_autre"
            # Un verdict, un seul endroit (2026-10-29) : ce que le JUGE de la
            # pose admet (`certif_du_morceau` — titre coupé par la source,
            # sous-titre, featuring, édition, certif d'une version sur
            # l'original sans fiche de version, décisions utilisateur du
            # 2026-10-09) reste montré, pour information ; seul ce qu'il refuse
            # — une certif posée avant une règle et pas rejouée — est une erreur.
            # Les 12 cas `certif_plus_long` / `certif_autre` du 2026-10-29 étaient
            # tous admis par le juge.
            nature = INFORMATION if certif_du_morceau(t["title"], ct) else ERREUR
            cas.append(Cas(famille, t["artiste"], [t["id"]], lib, nature))
    return cas


def magasin_des_certifs():
    """Le magasin des certifs (CSV clean des quatre organismes), chargé une
    fois par processus (`get_cert_matcher`). Point d'injection : la suite de
    tests le remplace (`conftest`), elle ne lit jamais `data/` réel."""
    from src.utils.cert_matcher import get_cert_matcher

    return get_cert_matcher()


def _est_une_video(categorie: str | None) -> bool:
    """Un DVD, un clip, une vidéo longue (« video », « video longform » de la
    RIAA) : aucune fiche n'est un DVD, la certif n'a pas de morceau où aller."""
    return (categorie or "").startswith("video")


def _cles_portees(c) -> list[tuple[str, int | None, set[tuple]]]:
    """(nom de l'artiste, page Genius, clés des certifs portées) de chaque fiche
    de la BASE qui porte une certif, de morceau ou d'album."""
    from src.utils.cert_artist import cle_certification

    sortie = []
    for r in c.execute(
        "SELECT a.name AS artiste, t.genius_id, t.certifications, t.album_certifications "
        "FROM tracks t JOIN artists a ON a.id = t.artist_id "
        "WHERE COALESCE(t.certifications, '') NOT IN ('', '[]') "
        "OR COALESCE(t.album_certifications, '') NOT IN ('', '[]')"
    ):
        cles = set()
        for colonne in (r["certifications"], r["album_certifications"]):
            for e in json.loads(colonne or "[]"):
                if not e.get("echo"):
                    cles.add(cle_certification(e))
        sortie.append((r["artiste"], r["genius_id"], cles))
    return sortie


def certifs_non_reliees(c, pistes, magasin) -> list[Cas]:
    """Les certifs du CORPUS (`magasin`) qui créditent l'artiste et qu'aucune
    de ses fiches ne porte : le signe d'un rapprochement raté (2026-11-16).

    · « créditent l'artiste » : un de ses noms d'audit (`noms_d_audit_de` :
      lui, ses alias de scène ou de graphie confirmés, ses GROUPES — un
      collectif n'apporte que les morceaux où il est présent) est ÉGAL à un
      interprète en tête du crédit (`interpretes_en_tete`). Par mots contenus,
      « TAYLOR SWIFT » répondait à l'alias « Swift » de Swift Guad : 1 690
      certifs mesurées au lieu de 336.
    · « portée » : par une fiche de l'artiste, une de ses lignes sœurs, ou une
      fiche d'un artiste de la base qui porte un de ses noms (pseudonyme, groupe :
      les certifs de Mac Miller portées par Mac Miller ne manquent pas à
      Delusional Thomas — 193 certifs). Une certif retirée à la main (refus
      `certif`) est tranchée ; une vidéo (DVD) n'a pas de fiche où aller.

    Une œuvre (titre, catégorie) = un cas, ses paliers et organismes réunis :
    · le juge de la pose l'admet sur des fiches de l'artiste — `certif_du_morceau`
      sur le titre de la fiche ; pour une certif d'album, `titres_equivalents`
      sur son album, le juge des albums de la pose (`certif_du_morceau`, fait
      pour des titres de morceau, prenait « ASTROWORLD » pour « Astroworld
      Festival 2021 ») :
      ERREUR, le cas les nomme (la pose ne l'a pas posée : pré-filtre du
      matcher, exclusivité, crédit de l'invité…) ;
    · aucune fiche ne l'admet : morceau ou album absent de la base, ou titre
      que le juge ne rapproche pas — pour information, sa nature reste à
      décider (2026-11-16). Le libellé signale l'alias dont AUCUNE certif n'est
      portée (« JEWEL » pour Jewel Usain) : un homonyme probable.
    """
    if magasin is None or magasin.df.empty:
        return []
    from src.utils.cert_artist import cle_certification, noms_d_audit_de
    from src.utils.cert_normalize import normalize_text
    from src.utils.cert_titres import cle
    from src.utils.certification_enricher import certif_du_generique, interpretes_en_tete
    from src.utils.corrections_fiches import cle_certif

    par = _par_artiste(pistes)
    if not par:
        return []
    relations = collections.defaultdict(list)
    for r in c.execute(
        "SELECT artist_id, related_name, kind, source, formation, detail "
        "FROM artist_relations WHERE status = 'confirmed'"
    ):
        relations[r["artist_id"]].append(SimpleNamespace(**dict(r)))
    portees = _cles_portees(c)
    refusees = {
        tuple(json.loads(r["valeur"]))
        for r in c.execute("SELECT valeur FROM refus WHERE nature = 'certif'")
    }
    cas = []
    for aid, ts in par.items():
        nom = ts[0]["artiste"]
        noms, _ = noms_d_audit_de(nom, relations[aid])
        cles_noms = {normalize_text(n) for n in noms}
        pages = {t["genius_id"] for t in ts if t["genius_id"]}
        ici = set().union(
            *(
                cles
                for artiste, page, cles in portees
                if normalize_text(artiste) in cles_noms or (page and page in pages)
            )
        )
        # Un même ÉVÉNEMENT que le corpus donne sous deux titres (SNEP « MON
        # POTO (EXTRAIT DE LA BO…) » et « MON POTO », même Diamant) : porté
        # sous l'un, il l'est sous l'autre — la pose ne le pose qu'une fois
        # (`certification_enricher._evenement`, 2026-12-07).
        evenements_ici: dict[tuple, set[str]] = collections.defaultdict(set)
        for k in ici:
            evenements_ici[k[:2] + k[3:]].add(k[2])
        # De même sous deux CRÉDITS : la RIAA donne « What a Time to Be Alive »
        # (Gold 2016-01-25, Platinum 2016-03-15) à « DRAKE & FUTURE » et à
        # « DRAKE » ; le projet n'en garde qu'une ligne, son unicité ignore le
        # crédit (`projet_certifications`, 2026-12-08).
        sous_un_autre_credit = {k[:1] + k[2:] for k in ici}
        # Par nom crédité en tête : ses certifs, et combien sont portées.
        oeuvres: dict[tuple, list[dict]] = {}
        portees_par_nom: collections.Counter = collections.Counter()
        vues: set[tuple] = set()
        for n in noms:
            for e in magasin.get_artist_certifications(n):
                tete = {normalize_text(x) for x in interpretes_en_tete(e["artist_name"])}
                nommes = cles_noms & tete
                k = cle_certification(e)
                if not nommes or k in vues:
                    continue
                vues.add(k)
                if (
                    k in ici
                    or k[:1] + k[2:] in sous_un_autre_credit
                    or any(
                        certif_du_morceau(titre_porte, k[2])
                        for titre_porte in evenements_ici.get(k[:2] + k[3:], ())
                    )
                ):
                    portees_par_nom.update(nommes)
                    continue
                if _est_une_video(e["category"]) or tuple(cle_certif(e)) in refusees:
                    continue
                cle_oeuvre = (e["category"] == "album", cle(e["title"]))
                oeuvres.setdefault(cle_oeuvre, []).append({**e, "nommes": nommes})
        for (album, _), certs in sorted(oeuvres.items()):
            titre = certs[0]["title"]
            if album:
                fiches = [t for t in ts if t["album"] and titres_equivalents(t["album"], titre)]
            else:
                fiches = [
                    t
                    for t in ts
                    if (
                        certif_du_morceau(t["title"], titre)
                        or any(
                            certif_du_generique(t["title"], t["album"], t["release_date"], e)
                            for e in certs
                        )
                    )
                    and _credit_de_la_fiche(t, certs, cles_noms, normalize_text)
                ]
            paliers = ", ".join(
                f"{e['body']} {e['certification']} {(e['certification_date'] or '')[:10]}"
                for e in sorted(certs, key=lambda e: (e["body"], e["certification_date"] or ""))
            )
            credits = " / ".join(sorted({e["artist_name"] for e in certs}))
            lib = f"«{titre}» ({credits}) [{'album' if album else certs[0]['category']}] {paliers}"
            if fiches:
                cible = ", ".join(_lib(t) for t in fiches[:3])
                if len(fiches) > 3:
                    cible += f" (+{len(fiches) - 3})"
                cas.append(
                    Cas(
                        "certif_non_reliee",
                        nom,
                        sorted(t["id"] for t in fiches),
                        f"{lib} — admise par le juge sur {cible}, non posée",
                    )
                )
                continue
            raison = "album absent de la base" if album else "aucune fiche à ce titre"
            muets = sorted(
                {n for e in certs for n in e["nommes"] if not portees_par_nom[n]}
                - {normalize_text(nom)}
            )
            if muets:
                raison += f" ; aucune certif de « {', '.join(muets)} » portée (homonyme ?)"
            cas.append(Cas("certif_non_reliee", nom, [], f"{lib} — {raison}", INFORMATION))
    return cas


def _ids_spotify(c, ids) -> dict[int, set[str]]:
    """Les ID Spotify de chaque fiche : le principal et `track_spotify_ids`."""
    out = collections.defaultdict(set)
    for r in c.execute(
        f"SELECT track_id, spotify_id FROM track_spotify_ids "
        f"WHERE track_id IN ({','.join('?' * len(ids))})",
        list(ids),
    ):
        out[r["track_id"]].add(r["spotify_id"])
    return out


def _seconds_signaux(c, g) -> list[str]:
    """Ce qui, outre le compteur égal, relie des fiches : même disque, titres
    parents, un ID Spotify partagé."""
    ids = _ids_spotify(c, [t["id"] for t in g])
    for t in g:
        if t["spotify_id"]:
            ids[t["id"]].add(t["spotify_id"])
    paires = [(a, b) for i, a in enumerate(g) for b in g[i + 1 :]]
    signaux = []
    if all(meme_album(a["album"], b["album"]) for a, b in paires):
        signaux.append("même disque")
    if any(titres_parents(a["title"], b["title"]) for a, b in paires):
        signaux.append("titres parents")
    if set.intersection(*(ids[t["id"]] for t in g)):
        signaux.append("ID Spotify partagé")
    return signaux


def _verdict_du_compteur(c, g) -> tuple[str, str]:
    """Deux fiches d'un disque au même compteur, sans ID Spotify commun
    (`meme_enregistrement.juger_meme_compteur`, 2026-11-11) : deux places du
    disque (« Calypso I / II ») ou deux durées → deux morceaux, information ;
    sinon la décision de fusion est au panneau (♊ `meme_enregistrement`)."""
    a, b = sorted(g, key=lambda t: t["id"])
    ids = {a["id"], b["id"]}
    v = me.juger_meme_compteur(a, b, me.places_par_fiche(c, ids), durees_par_identifiant(c, ids))
    if v == me.COMPTEUR_DEUX_PLACES:
        return INFORMATION, " — deux places du disque : deux morceaux"
    if v == me.COMPTEUR_DUREES:
        return INFORMATION, " — durées par identifiant différentes : deux enregistrements"
    return INFORMATION, " : décision au panneau (♊ meme_enregistrement)"


def streams(c, par) -> list[Cas]:
    """`streams_double` (règle du 2026-11-09, simulée sur 4 cas) : un compteur
    Spotify égal sur deux pages n'est une erreur qu'avec un ID Spotify PARTAGÉ ;
    avec un autre second signal (même disque, titres parents) c'est une
    décision (2026-11-10) — Spotify montre parfois le même
    compteur pour deux enregistrements (« Calypso I / II »). Sans second
    signal, « pour information » : une égalité au niveau du hasard (« Vrai » /
    « Demolition man », « Animaniax » / « Longueur d'avance »). Un compteur
    récolté dans la ligne d'une AUTRE page (6 852 fiches sur 13 348 sans page à
    elles dans le brut) n'est pas une lecture fausse : la récolte concorde avec
    la page du morceau (session compteurs-temoin, 2026-11-09).

    `ytm_incoherent` : le total YTM de la colonne contre ses vidéos propres."""
    cas = []
    for ts in par.values():
        groupes = collections.defaultdict(list)
        for t in ts:
            if (t["spotify_streams"] or 0) > 1000:
                groupes[t["spotify_streams"]].append(t)
        for n, g in groupes.items():
            if all(titres_parents(a["title"], b["title"]) for a in g for b in g if a is not b):
                # Titres parents : le panneau le juge (`revue:compteur_partage`).
                continue
            if len(g) > 1 and len({t["genius_id"] for t in g}) > 1:
                libelle = f"{n:,} : " + " | ".join(_lib(t) for t in g)
                nature = ERREUR
                signaux = _seconds_signaux(c, g)
                if signaux:
                    libelle += f" — {', '.join(signaux)}"
                    if "ID Spotify partagé" not in signaux:
                        # Même disque ou titres parents : Spotify affiche
                        # lui-même un compteur commun (« Calypso I » / « II »,
                        # chaque page lue à part), ou c'est un doublon à
                        # fusionner (« À la vibe et mektoub ») — à l'humain
                        # (2026-11-10). Seul l'ID partagé est une donnée fausse.
                        nature = DECISION
                        suite = " : doublon ou compteur que Spotify partage ?"
                        if len(g) == 2 and "même disque" in signaux:
                            # Versé au panneau le 2026-11-11 : le juge commun
                            # (`meme_enregistrement.juger_meme_compteur`).
                            nature, suite = _verdict_du_compteur(c, g)
                        libelle += suite
                else:
                    nature = INFORMATION
                    libelle += " — aucun autre signal : égalité de hasard"
                cas.append(
                    Cas("streams_double", g[0]["artiste"], [t["id"] for t in g], libelle, nature)
                )
    ids = {t["id"]: t for ts in par.values() for t in ts}
    vids = collections.defaultdict(list)
    exclues = collections.defaultdict(set)
    # Règle des vues comptées (`utils.vues_comptees`) : un lien Genius qui
    # ne nomme pas le morceau ne compte pas, sauf « ✓ Normal ».
    valides = collections.defaultdict(set)
    for r in c.execute(
        "SELECT artist_id, cle FROM revue_verdicts WHERE detecteur = ?", (vues_comptees.DETECTEUR,)
    ):
        valides[r["artist_id"]].add(r["cle"])
    # Une vidéo de la recherche ne compte que si ce que la recherche a vu passe
    # le score COURANT (e60, 2026-10-20) — base d'avant e60 : on ne conclut pas.
    colonnes_videos = {x[1] for x in c.execute("PRAGMA table_info(track_videos)")}
    a_recherche = "recherche" in colonnes_videos
    # Règle A (2026-11-19) : la durée de la vidéo contre les catalogues de la fiche.
    durees_obs: dict[int, dict] = collections.defaultdict(dict)
    for r in c.execute("SELECT track_id, source, value FROM observations WHERE field = 'duration'"):
        try:
            durees_obs[r["track_id"]][r["source"]] = int(float(r["value"]))
        except (TypeError, ValueError):
            continue
    invites = collections.defaultdict(list)
    for r in c.execute("SELECT track_id, name FROM credits WHERE role = 'Featured Artist'"):
        invites[r["track_id"]].append(r["name"])
    groupes = collections.defaultdict(list)
    for r in c.execute(vues_comptees.SQL_GROUPES):
        groupes[r["artist_id"]].append(r["related_name"])
    for r in c.execute(
        "SELECT track_id, video_id, views, title, source, "
        f"{'recherche' if a_recherche else 'NULL AS recherche'}, "
        f"{'duration' if 'duration' in colonnes_videos else 'NULL AS duration'} "
        "FROM track_videos"
    ):
        if r["track_id"] in ids:
            t = ids[r["track_id"]]
            fiche = SimpleNamespace(
                id=t["id"],
                title=t["title"],
                genius_id=t["genius_id"],
                album=t["album"],
                primary_artist_name=t["primary_artist_name"],
                featured_artists_list=invites.get(t["id"], []),
                artist=SimpleNamespace(name=t["artiste"]),
                groupes_artiste=tuple(groupes.get(t["artist_id"], ())),
                durations_observees=durees_obs.get(t["id"], {}),
            )
            recherche = recherche_de_ligne(r["recherche"])
            # Une vidéo de la recherche refusée se tranche au panneau
            # (`revue:recherche_perimee`) ; l'audit n'en garde que l'exclusion.
            if not vues_comptees.vue_comptee(
                fiche,
                r["video_id"],
                r["title"],
                r["source"],
                valides[t["artist_id"]],
                recherche,
                r["duration"],
            ):
                exclues[r["track_id"]].add(r["video_id"])
            # Par ARTISTE : les lignes sœurs (même enregistrement chez l'invité)
            # partagent leurs vidéos par construction, ce n'est pas un double compte.
            vids[(ids[r["track_id"]]["artist_id"], r["video_id"])].append(
                (r["track_id"], r["views"])
            )
    # Le total attendu : LE calcul de la colonne (`track_repository.total_ytm`),
    # sur les vidéos PROPRES (une vidéo portée par plusieurs fiches d'un artiste
    # n'est comptée par aucune) et les compteurs sans mesure exacte du run YTM.
    propres = collections.defaultdict(dict)
    for (_, vid), liste in vids.items():
        if len(liste) == 1:
            propres[liste[0][0]][vid] = liste[0][1]
    compteurs = {
        r["track_id"]: lire_compteurs_ytm(r["value"], r["track_id"])
        for r in c.execute(
            "SELECT track_id, value FROM observations WHERE field = ?", (CHAMP_COMPTEURS_YTM,)
        )
        if r["track_id"] in ids
    }
    sommes = {
        tid: total_ytm(propres.get(tid, {}), compteurs.get(tid, {}), exclues.get(tid, set()))
        for tid in set(propres) | set(compteurs)
    }
    # Une vidéo portée par plusieurs fiches se juge au panneau, son seul juge
    # (`revue:video_partagee`, `revue.partage_a_juger`) : l'audit en comptait
    # 33 en erreurs que le panneau tenait pour information (2026-10-29).
    for tid, t in ids.items():
        col = t["ytm_streams"] or 0
        s = sommes.get(tid)
        if col > 0 and s and abs(s - col) > 0.05 * col:
            cas.append(
                Cas(
                    "ytm_incoherent",
                    t["artiste"],
                    [tid],
                    f"{_lib(t)} colonne {col:,} / vidéos et compteurs {s:,}",
                )
            )
    return cas


def echecs(c, pistes, desactivees: set[int] = frozenset()) -> list[Cas]:
    # Une page désactivée n'est relue par aucun run : son échec suivi ne se
    # solderait jamais, et `echec_perpetuel` la montrerait à vie (2026-11-26 : 22
    # échecs LRCLIB de pages désactivées d'Eminem, restés après leur run ciblé).
    ids = {t["id"]: t for t in pistes if t["id"] not in desactivees}
    cas, vus = [], set()
    for r in c.execute(
        "SELECT DISTINCT track_id, source_key, issue, status_code, message "
        "FROM source_track_failures WHERE issue = 'crash'"
    ):
        t = ids.get(r["track_id"])
        msg = r["message"] or ""
        if (r["track_id"], r["source_key"]) in vus:
            continue
        # Le référentiel de la requalification (`requalifier_anciens_echecs`) :
        # est mal classé ce qu'elle requalifierait, rien d'autre.
        if t is not None and requalification_du_message(
            msg, source=r["source_key"], statut=r["status_code"], issue=r["issue"]
        ):
            vus.add((r["track_id"], r["source_key"]))
            cas.append(
                Cas(
                    "echec_mal_classe",
                    t["artiste"],
                    [t["id"]],
                    f"{_lib(t)} {r['source_key']} crash : {msg[:60] or '(vide)'}",
                )
            )
    # Un échec suivi qui revient à CHAQUE run n'est plus une panne : c'est le
    # client qui ne sait pas lire la réponse. Un cas par (source, nature) —
    # 2026-11-26 : 270 recherches Spotify en « timeout » depuis le 15/10 (le
    # « / » des titres coupait l'adresse) et 8 détails Genius refusés comptés
    # « injoignables », que rien ne montrait.
    par: dict[tuple, list] = collections.defaultdict(list)
    for r in c.execute(
        "SELECT track_id, source_key, flow, issue, n_echecs, message "
        "FROM source_track_failures WHERE n_echecs >= :n ORDER BY track_id",
        {"n": ECHECS_PERPETUELS},
    ):
        if r["track_id"] in ids:
            par[(r["source_key"], r["flow"], r["issue"])].append(r)
    for (source, flux, issue), lignes in sorted(par.items()):
        pire = max(lignes, key=lambda r: r["n_echecs"])
        t = ids[pire["track_id"]]
        cas.append(
            Cas(
                "echec_perpetuel",
                t["artiste"],
                sorted(r["track_id"] for r in lignes),
                f"{source} ({flux}) {issue} : {len(lignes)} fiche(s) à ≥ {ECHECS_PERPETUELS} "
                f"échecs, jusqu'à {pire['n_echecs']} ({_lib(t)} "
                f"{(pire['message'] or '(vide)')[:50]})",
            )
        )
    return cas


#: Nombre d'échecs suivis sans réponse à partir duquel une source est tenue
#: pour défaillante sur la fiche (`echec_perpetuel`).
ECHECS_PERPETUELS = 3


def _credits_par_fiche(c, ids, where: str = "") -> dict[int, list]:
    par = collections.defaultdict(list)
    for r in c.execute(f"SELECT * FROM credits {where}"):
        if r["track_id"] in ids:
            par[r["track_id"]].append(r)
    return par


def heritages_perimes(c, pistes) -> list[tuple]:
    """Les fiches de `pistes` à crédits HÉRITÉS (`source = 'heritage'`), avec
    l'original que l'héritage d'aujourd'hui leur trouve et ce qu'il ne
    poserait plus : `(fiche, socle | None, crédits hérités, périmés)`, où
    `périmés` = `(nom, rôle, motif)` (`version_heritage.heritage_sans_source`).
    `socle` None (original absent ou ambigu) : seul un rôle que la famille de
    la fiche ne transmet pas est jugé — la production héritée d'une REPRISE
    (Kid Cudi, huit « Heartless », 2026-11-10) ; le reste, rien ne dit d'où il
    vient. Partagé par l'audit et le rattrapage (`scripts/recalculer_heritage.py`)."""
    from src.utils.version_heritage import ROLE_NON_TRANSMIS, IndexSocles, socle_de_version
    from src.utils.version_heritage import heritage_sans_source as juger

    ids = {t["id"]: t for t in pistes}
    herites = _credits_par_fiche(c, ids, "WHERE source = 'heritage'")
    if not herites:
        return []
    fiches = collections.defaultdict(list)
    for t in pistes:
        fiches[t["artist_id"]].append(
            SimpleNamespace(
                id=t["id"],
                title=t["title"],
                secondary_role=t["secondary_role"],
                genius_url=t["genius_url"],
                relationships=t["relationships"],
            )
        )
    index = {a: IndexSocles(f) for a, f in fiches.items()}
    par_id = {f.id: f for liste in fiches.values() for f in liste}
    socles = {}
    for tid in herites:
        t = ids[tid]
        version = par_id[tid]
        socles[tid] = socle_de_version(version, fiches[t["artist_id"]], index[t["artist_id"]])
    du_socle = _credits_par_fiche(c, {s.id for s in socles.values() if s is not None})
    rendus = []
    for tid, credits in herites.items():
        t, socle = ids[tid], socles[tid]
        relations = _champ(t, "relationships")
        herites_de = [(x["name"], x["role"]) for x in credits]
        if socle is None:
            perimes = [
                p
                for p in juger(t["title"], herites_de, [], relations=relations)
                if p[2] == ROLE_NON_TRANSMIS
            ]
        else:
            perimes = juger(
                t["title"],
                herites_de,
                [(x["name"], x["role"], x["source"]) for x in du_socle.get(socle.id, [])],
                relations=relations,
            )
        rendus.append((t, socle, credits, perimes))
    return rendus


def heritage_sans_source(c, pistes) -> list[Cas]:
    """Des crédits HÉRITÉS (`source = 'heritage'`) que l'héritage d'aujourd'hui
    ne poserait plus (`version_heritage.heritage_sans_source`) : INVARIANT
    depuis le 2026-11-10 — l'héritage se recalcule à chaque passage
    (`versions.heriter_versions`), ce qui reste est un défaut d'écriture
    (« Stand United (Acapella) » et sa production, « Fugitif (Instrumental) »
    et le « IAM » producteur que l'original ne porte plus ; 37 crédits avant
    le recalcul). Une REPRISE (relation `cover_of`) n'hérite jamais de la
    production : jugée même sans original unique. Le reste d'une version dont
    l'original n'est plus UNIQUE (huit « Heartless » chez Kid Cudi) ou plus
    retrouvé : rien ne dit d'où viennent ses crédits, rien ne part — famille
    `heritage_sans_original`, pour information (35 crédits le 2026-11-10)."""
    cas = []
    for t, socle, credits, perimes in heritages_perimes(c, pistes):
        tid = t["id"]
        if socle is None:
            if perimes:
                detail = ", ".join(f"{n} {r}" for n, r, _m in perimes[:4])
                cas.append(
                    Cas(
                        "heritage_sans_source",
                        t["artiste"],
                        [tid],
                        f"{_lib(t)} : {len(perimes)} crédit(s) hérité(s) que sa "
                        f"famille ne transmet pas — {detail}",
                    )
                )
            else:
                cas.append(
                    Cas(
                        "heritage_sans_original",
                        t["artiste"],
                        [tid],
                        f"{_lib(t)} : {len(credits)} crédit(s) hérité(s), original "
                        "introuvable ou ambigu",
                        INFORMATION,
                    )
                )
            continue
        if perimes:
            detail = ", ".join(f"{n} {r} ({m})" for n, r, m in perimes[:4])
            cas.append(
                Cas(
                    "heritage_sans_source",
                    t["artiste"],
                    [tid, socle.id],
                    f"{_lib(t)} hérité de #{socle.id} : {len(perimes)} crédit(s) sans "
                    f"source — {detail}",
                )
            )
    return cas


def credit_graphie(c, pistes) -> list[Cas]:
    """Le même crédit sous deux graphies sur une fiche, toutes sources hors
    YouTube (`credit_normalize.credits_sous_deux_graphies`), que l'écrivain ne
    fond pas (`graphies_a_fondre` : une source y donne deux noms, ou tout est
    hérité) ; le reste est à l'invariant `credit_doublon`. Pour INFORMATION :
    le studio en fond déjà les trois quarts par `identity_key` (2026-11-10 : 735 fiches, 10 exemples justes sur 10,
    « M.A.T (FRA) » / « M.A.T. (USA) » écartés)."""
    from src.utils.credit_normalize import (
        SOURCES_YOUTUBE,
        credits_sous_deux_graphies,
        graphies_a_fondre,
    )
    from src.utils.credit_sources import lignes_de_credit

    ids = {t["id"]: t for t in pistes}
    cas = []
    for tid, credits in _credits_par_fiche(c, ids).items():
        lus = [x for _i, x in lignes_de_credit(credits)]
        fondus = {
            id(g)
            for g, perdants in graphies_a_fondre(lus, ids[tid]["artiste"])
            if any(p.source not in SOURCES_YOUTUBE for p in perdants)
        }
        groupes = [
            g
            for g in credits_sous_deux_graphies(lus, ids[tid]["artiste"])
            if not any(id(x) in fondus for x in g)
        ]
        if groupes:
            detail = " ; ".join(
                " = ".join(f"{x.name} ({x.source})" for x in g) + f" [{g[0].role}]"
                for g in groupes[:3]
            )
            cas.append(
                Cas(
                    "credit_graphie",
                    ids[tid]["artiste"],
                    [tid],
                    f"{_lib(ids[tid])} {detail}",
                    INFORMATION,
                )
            )
    return cas


# ── Invariants de persistance (cible : zéro) ──────────────────────────────────


def colonnes_verdict(dm, pistes) -> list[Cas]:
    """Colonne dérivée ≠ ce que ses observations donnent : le passage à blanc
    de `rematerialiser` (le point UNIQUE de ce calcul) rend ce qui changerait."""
    ids = {t["id"]: t for t in pistes}
    cas = []
    for tid, diff in dm.rematerialiser(list(ids)).items():
        t = ids[tid]
        for col, (avant, apres) in diff.items():
            cas.append(
                Cas("colonne_verdict", t["artiste"], [tid], f"{_lib(t)} {col} {avant} → {apres}")
            )
    return cas


def _volatile(colonne: str) -> bool:
    """Ce qui diverge par NATURE entre deux lignes d'un même enregistrement :
    l'instant d'une lecture, un compteur relevé à des dates différentes, la
    pochette de l'album de CHAQUE artiste."""
    return (
        colonne.endswith(("_at", "_updated", "_views"))
        or colonne == "cover_path"
        or "checked" in colonne
    )


#: Verdicts DÉRIVÉS des observations de l'enregistrement : hors de
#: `COLONNES_PARTAGEES` (ils voyagent par leurs observations), ils doivent
#: pourtant être les mêmes sur chaque ligne — « Outro », 167 s chez Josman et
#: 421 s chez Népal, ne se voyait pas (2026-10-29). Pas `ytm_streams` : total
#: propre à chaque ligne.
VERDICTS_D_ENREGISTREMENT = ("duration", "release_date", "isrc", "spotify_streams")

#: Colonnes où « vide chez l'une, plein chez l'autre » est AUSSI une divergence :
#: un verdict calculé sur les mêmes observations ne peut pas être vide d'un côté
#: seulement (« G.O.O.D. Friday » : 296 s chez Kid Cudi, rien chez Kanye,
#: 2026-11-06). Les autres colonnes partagées se comblent à la synchronisation.
VERDICTS_PLEIN_CONTRE_VIDE = (*VERDICTS_D_ENREGISTREMENT, "lyrics_synced")
#: Les identifiants de catalogue se COMBLENT entre sœurs : une sœur vide à côté
#: d'une sœur renseignée est une synchronisation manquée (2026-12-08 : 9 familles
#: sans ID Spotify d'un côté, invisibles à l'invariant).
IDENTITES_PLEIN_CONTRE_VIDE = ("spotify_id", "deezer_id", "discogs_id", "apple_music_id")


def soeurs_divergentes(c, pistes) -> list[Cas]:
    """Deux lignes sœurs (même `genius_id`, artistes différents) aux valeurs
    différentes d'une colonne d'ENREGISTREMENT. La synchronisation ne fait que
    combler (jamais remplacer) : une fois divergées, elles le restent — le
    symptôme que le chantier A doit faire tomber à zéro. Pour un verdict dérivé,
    le vide compte comme une valeur (`VERDICTS_PLEIN_CONTRE_VIDE`)."""
    from src.utils.track_soeurs import COLONNES_PARTAGEES

    colonnes = [
        col for col in (*COLONNES_PARTAGEES, *VERDICTS_D_ENREGISTREMENT) if not _volatile(col)
    ]
    gids = {t["genius_id"] for t in pistes if t["genius_id"]}
    if not gids:
        return []
    familles = collections.defaultdict(list)
    for r in c.execute(
        "SELECT t.id, t.title, t.genius_id, a.name AS artiste, "
        + ", ".join(f"t.{col}" for col in colonnes)
        + " FROM tracks t JOIN artists a ON a.id = t.artist_id WHERE t.genius_id IN ("
        "SELECT genius_id FROM tracks WHERE genius_id IS NOT NULL "
        "GROUP BY genius_id HAVING COUNT(DISTINCT artist_id) > 1)"
    ):
        if r["genius_id"] in gids:
            familles[r["genius_id"]].append(r)
    editions = _editions_par_ligne(c, [r["id"] for lignes in familles.values() for r in lignes])
    cas = []
    for lignes in familles.values():
        for col in colonnes:
            valeurs = {str(r[col]) for r in lignes if r[col] not in (None, "")}
            if col in (*VERDICTS_PLEIN_CONTRE_VIDE, *IDENTITES_PLEIN_CONTRE_VIDE) and any(
                r[col] in (None, "") for r in lignes
            ):
                valeurs.add("vide")
            if len(valeurs) > 1:
                t = lignes[0]
                cas.append(
                    Cas(
                        "soeurs_divergentes",
                        t["artiste"],
                        [r["id"] for r in lignes],
                        f"{_lib(t)} {col} : {len(valeurs)} valeurs sur {len(lignes)} lignes",
                    )
                )
        # Les ÉDITIONS décrivent l'enregistrement (`unir_editions`, 2026-10-29) :
        # même jeu chez chaque sœur, libellés et identifiants compris.
        jeux = {editions.get(r["id"], frozenset()) for r in lignes}
        if len(jeux) > 1:
            t = lignes[0]
            cas.append(
                Cas(
                    "soeurs_divergentes",
                    t["artiste"],
                    [r["id"] for r in lignes],
                    f"{_lib(t)} éditions : {len(jeux)} jeux sur {len(lignes)} lignes",
                )
            )
    return cas


def _editions_par_ligne(c, ids) -> dict[int, frozenset]:
    """`{track_id: jeu de ses éditions}` (libellé + colonnes renseignées)."""
    from src.utils.track_soeurs import COLONNES_D_EDITION

    if (
        not ids
        or not c.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'track_editions'"
        ).fetchone()
    ):
        return {}
    voulus = set(ids)
    jeux: dict[int, set] = collections.defaultdict(set)
    for r in c.execute(
        "SELECT track_id, label, " + ", ".join(COLONNES_D_EDITION) + " FROM track_editions"
    ):
        if r[0] in voulus:
            jeux[r[0]].add(tuple(str(v) if v not in (None, "") else None for v in tuple(r)[1:]))
    return {tid: frozenset(jeu) for tid, jeu in jeux.items()}


#: Les colonnes qui DÉSIGNENT une ligne d'une autre table, et cette table.
#: Toute table de la base qui en porte une est vérifiée (2026-11-09 : la liste
#: fermée d'avant oubliait `revue_signalements`, `kworb_decisions` et tout
#: `artist_id` / `release_id`). Vérifié table par table le 2026-11-09 : chaque
#: `artist_id` désigne `artists.id` (pour `releases`, l'artiste dont on lit le
#: catalogue, qui existe toujours). `release_tracks.source_track_id` et les
#: `external_track_id` sont des ID de SOURCE, pas des clés de la base.
CIBLES_DES_LIENS = {
    "track_id": "tracks",
    "artist_id": "artists",
    "release_id": "releases",
    "variant_track_id": "tracks",
    "related_artist_id": "artists",
    "release_track_id": "release_tracks",
    "projet_id": "projets",
    "edition_reference_id": "releases",
}

#: Lignes qui ne désignent légitimement plus rien : `(table, colonne)` → clause
#: SQL qui les écarte, ou None pour toute la colonne. Aucune cascade en base
#: (`PRAGMA foreign_keys` est éteint) : chaque exclusion dit pourquoi la ligne
#: survit.
EXCLUSIONS_D_ORPHELINS: dict[tuple[str, str], str | None] = {
    # Le journal d'une page `annotee` supprimée, écrit APRÈS la suppression ;
    # « Rétablir » n'y relit que `annulation` (page Genius et titre,
    # `revue_auto`), jamais `track_id` (8 lignes le 2026-11-06, 9 le 2026-11-09).
    ("revue_corrections", "track_id"): (
        "AND COALESCE(x.annulation, '') NOT LIKE '%page_supprimee%'"
    ),
    # L'historique de santé des sources survit à l'artiste : `delete_artist` ne
    # le purge pas (usage par jour, fenêtre des 50 derniers échecs par source).
    # Son `track_id`, lui, est remis à NULL à la suppression : il reste vérifié.
    ("source_usage_daily", "artist_id"): None,
    ("source_usage_failures", "artist_id"): None,
}


def colonnes_liees(c) -> list[tuple[str, str, str]]:
    """`(table, colonne, table visée)` pour chaque colonne de lien de la base
    (`CIBLES_DES_LIENS`), exclusions entières retirées — dérivé de la base
    elle-même, pour qu'une table neuve soit vérifiée sans qu'on y pense."""
    liees = []
    for (table,) in c.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
        "ORDER BY name"
    ):
        for col in c.execute(f"PRAGMA table_info({table})"):  # noqa: S608 — nom lu de la base
            nom = col[1]
            cible = CIBLES_DES_LIENS.get(nom)
            if cible is None:
                continue
            if (table, nom) in EXCLUSIONS_D_ORPHELINS and not EXCLUSIONS_D_ORPHELINS[table, nom]:
                continue
            liees.append((table, nom, cible))
    return liees


def orphelins(c) -> list[Cas]:
    """Lignes liées à une fiche, un artiste ou une parution disparus — une
    suppression ou une fusion qui a oublié une table (aucune cascade en base)."""
    cas = []
    for table, col, cible in colonnes_liees(c):
        n = c.execute(
            f"SELECT COUNT(*) FROM {table} x "  # noqa: S608 — noms lus de la base
            f"WHERE x.{col} IS NOT NULL "
            f"AND NOT EXISTS (SELECT 1 FROM {cible} t WHERE t.id = x.{col}) "
            + (EXCLUSIONS_D_ORPHELINS.get((table, col)) or "")
        ).fetchone()[0]
        if n:
            quoi = {
                "tracks": "fiche",
                "artists": "artiste",
                "releases": "parution",
                "release_tracks": "piste de parution",
                "projets": "projet",
            }[cible]
            libelle = f"{table} : {n} ligne(s) sans {quoi}"
            if col != "track_id":
                libelle = f"{table}.{col} : {n} ligne(s) sans {quoi}"
            cas.append(Cas("orphelin", "—", [], libelle))
    cas += _credits_album_orphelins(c)
    if pendantes := c.execute(SQL_RELATIONS_PENDANTES).fetchall():
        fiches = sorted({ligne[0] for ligne in pendantes})
        libelle = f"relations : {len(pendantes)} ligne(s) sans fiche"
        cas.append(Cas("orphelin", "—", fiches, libelle))
    return cas


def _credits_album_orphelins(c) -> list[Cas]:
    """Crédits d'album Genius (e66) dont plus aucune parution ne porte l'ID
    d'album : leur clé est un ID de SOURCE, que `colonnes_liees` ne voit pas.
    `delete_artist` les purge (`_purger_credits_album_sans_parution`)."""
    cas = []
    for table in ("genius_album_credits", "genius_album_lectures"):
        existe = c.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()
        if not existe:
            continue
        n = c.execute(
            # IN non corrélé : l'ensemble des ID Genius n'est lu qu'une fois.
            f"SELECT COUNT(*) FROM {table} WHERE genius_album_id NOT IN ("  # noqa: S608 — liste fermée
            "SELECT CAST(external_id AS INTEGER) FROM release_identifiers "
            "WHERE source = 'genius')"
        ).fetchone()[0]
        if n:
            cas.append(Cas("orphelin", "—", [], f"{table} : {n} ligne(s) sans parution"))
    return cas


def refus_vivants(c, pistes) -> list[Cas]:
    """Une valeur REFUSÉE à la main (table `refus`, e48) encore portée : ID
    Spotify, Deezer, Apple ou disque Discogs, vidéo, LRC, page SongBPM — sur la fiche désignée ou, pour ce que les
    sœurs partagent, sur toute ligne de la même page Genius. Un écrivain de
    retrait qui oublie une ligne, ou un producteur qui ne relit pas le refus,
    se voit ici (CORRECTIFS : « valeur refusée encore vivante chez une sœur »)."""
    from src.utils.corrections_fiches import (
        CHAMP_PAGE_GETSONGBPM,
        CHAMP_PAGE_SONGBPM,
        champs_songbpm_refuses,
        cle_parution,
        designe,
        empreinte_lrc,
        mesure_de_cle,
    )

    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "refus" not in tables:
        return []
    par_genius = collections.defaultdict(list)
    par_artiste = collections.defaultdict(list)
    for t in pistes:
        if t["genius_id"]:
            par_genius[int(t["genius_id"])].append(t)
        par_artiste[t["artiste"]].append(t)
    spotify = collections.defaultdict(set)
    for r in c.execute("SELECT track_id, spotify_id FROM track_spotify_ids"):
        spotify[r["track_id"]].add(r["spotify_id"])
    videos = collections.defaultdict(set)
    for r in c.execute("SELECT track_id, video_id FROM track_videos"):
        videos[r["track_id"]].add(r["video_id"])
    pages_songbpm = collections.defaultdict(set)
    for r in c.execute(
        "SELECT track_id, value FROM observations WHERE field = ? AND source = 'songbpm'",
        (CHAMP_PAGE_SONGBPM,),
    ):
        pages_songbpm[r["track_id"]].add(r["value"])
    mesures_songbpm = collections.defaultdict(dict)
    for r in c.execute(
        "SELECT track_id, field, value FROM observations WHERE source = 'songbpm' "
        "AND field IN ('bpm', 'key', 'mode', 'duration')"
    ):
        mesures_songbpm[r["track_id"]][r["field"]] = r["value"]
    pages_getsongbpm = collections.defaultdict(set)
    for r in c.execute(
        "SELECT track_id, value FROM observations WHERE field = ? AND source = 'getsongbpm'",
        (CHAMP_PAGE_GETSONGBPM,),
    ):
        pages_getsongbpm[r["track_id"]].add(str(r["value"]))
    disques = collections.defaultdict(set)
    if c.execute("SELECT 1 FROM refus WHERE nature = 'parution' LIMIT 1").fetchone():
        for r in c.execute(
            "SELECT rt.track_id, r.title FROM release_tracks rt "
            "JOIN releases r ON r.id = rt.release_id"
        ):
            disques[r["track_id"]].add(cle_parution(r["title"]))

    def porte(t, nature, valeur) -> bool:
        if nature == "id_spotify":
            return t["spotify_id"] == valeur or valeur in spotify[t["id"]]
        if nature == "id_deezer":
            return str(t["deezer_id"] or "") == valeur
        if nature == "id_apple":
            return str(t["apple_music_id"] or "") == valeur
        if nature == "id_discogs":
            return str(t["discogs_id"] or "") == valeur
        if nature == "isrc":
            return str(t["isrc"] or "").upper() == valeur.upper()
        if nature == "video":
            return valeur in videos[t["id"]]
        if nature == "lrc":
            return bool(t["lyrics_synced"]) and empreinte_lrc(t["lyrics_synced"]) == valeur
        if nature == "paroles":
            return bool(t["lyrics"]) and empreinte_lrc(t["lyrics"]) == valeur
        if nature == "page_songbpm":
            return valeur in pages_songbpm[t["id"]]
        if nature == "page_getsongbpm":
            return valeur in pages_getsongbpm[t["id"]]
        if nature == "mesure_songbpm":
            return bool(champs_songbpm_refuses([mesure_de_cle(valeur)], mesures_songbpm[t["id"]]))
        if nature == "parution":
            return valeur in disques[t["id"]]
        if nature == "constat_instrumental":
            return t["instrumental"] == 1
        if nature == "date":
            return str(t["release_date"] or "")[: len(valeur)] == valeur
        return False

    cas = []
    for r in c.execute(
        "SELECT genius_id, artiste, titre, album, nature, valeur FROM refus "
        "WHERE nature IN ('id_spotify', 'id_deezer', 'id_apple', 'id_discogs','isrc', 'video', 'lrc', 'paroles', "
        "'page_songbpm', "
        "'page_getsongbpm', 'mesure_songbpm', 'parution', 'constat_instrumental', 'date')"
    ):
        if r["genius_id"] is not None:
            visees = par_genius.get(int(r["genius_id"]), [])
        else:
            visees = [
                t
                for t in par_artiste.get(r["artiste"], [])
                if designe(
                    {"titre": r["titre"], "album": r["album"]},
                    genius_id=t["genius_id"],
                    titre=t["title"],
                    album=t["album"],
                )
            ]
        for t in visees:
            if porte(t, r["nature"], r["valeur"]):
                cas.append(
                    Cas(
                        "refus_vivant",
                        t["artiste"],
                        [t["id"]],
                        f"{_lib(t)} porte encore {r['nature']} {r['valeur'][:24]} refusé",
                    )
                )
    return cas


def isrc_d_une_autre_fiche(c, pistes) -> list[Cas]:
    """Une ÉDITION (`track_editions`) dont l'ISRC est celui d'une AUTRE fiche
    (ni elle, ni une sœur de la même page Genius) : l'édition est la page d'un
    autre enregistrement, posée sur la mauvaise fiche — les deux pages Deezer
    de « La Gamberge (Live 2006; Version EP) » (#12092) notées sur « La
    Gamberge - Live 2006 » (#8199), 2026-10-27.

    Une édition à l'ISRC de SA fiche ne désigne pas un autre enregistrement :
    qu'une autre ligne porte aussi cet ISRC (la ligne d'un invité, sans page
    Genius, donc sans sœur reconnue) relève de `id_partage` (2026-11-27 :
    « ICE CUBE & MACK 10 » d'Aketo et sa ligne chez Akhenaton).

    La même page Deezer, au même titre, chez un AUTRE artiste est le même
    enregistrement vu de deux artistes, pas une page mal placée (« Mélomane »
    et « En fin de compte » de Swift Guad et Paco, 2026-12-21)."""
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "track_editions" not in tables:
        return []
    par_isrc = collections.defaultdict(list)
    isrc_de = {}
    for r in c.execute(
        "SELECT id, title, genius_id, isrc, artist_id, deezer_id FROM tracks "
        "WHERE isrc IS NOT NULL AND isrc != ''"
    ):
        par_isrc[r["isrc"].strip().upper()].append(r)
        isrc_de[r["id"]] = r["isrc"].strip().upper()
    artiste_de = dict(c.execute("SELECT id, artist_id FROM tracks").fetchall())
    fiches = {t["id"]: t for t in pistes}
    cas = []
    for e in c.execute(
        "SELECT track_id, label, isrc, deezer_id FROM track_editions "
        "WHERE isrc IS NOT NULL AND isrc != '' ORDER BY track_id, label"
    ):
        f = fiches.get(e["track_id"])
        if f is None or isrc_de.get(f["id"]) == e["isrc"].strip().upper():
            continue
        autres = [
            t
            for t in par_isrc.get(e["isrc"].strip().upper(), [])
            if t["id"] != f["id"]
            and not (f["genius_id"] and t["genius_id"] and f["genius_id"] == t["genius_id"])
            and not (
                e["deezer_id"]
                and str(t["deezer_id"]) == str(e["deezer_id"])
                and t["artist_id"] != artiste_de.get(f["id"])
                and meme_titre_normalise(t["title"], f["title"])
            )
        ]
        if autres:
            cas.append(
                Cas(
                    "isrc_edition_autre_fiche",
                    f["artiste"],
                    [f["id"], *(t["id"] for t in autres)],
                    f"{_lib(f)} édition « {e['label']} » (Deezer {e['deezer_id'] or '—'}) : "
                    f"ISRC {e['isrc']} de " + " | ".join(_lib(t) for t in autres),
                )
            )
    return cas


#: Nombre de fiches à partir duquel un disque sans aucun lien fait soupçonner
#: un homonyme (2026-11-04 : 2 disques sur toute la base, ceux du flûtiste Anton
#: Serra ; à 2 fiches, un single de Kid Cudi).
FICHES_MIN_DISQUE_HOMONYME = 3


def _disque_de_sessions(album: str, fiches) -> bool:
    """Chaque fiche se dit session du disque (« Racailles (Deezer Session) » sur
    *Deezer Session*) : une exclusivité d'une plateforme n'a par nature pas d'ID
    sur une autre (Kery James, 2026-11-06). Le juge est `video_nommee.session_live` ; le
    nom du disque DANS le titre écarte un disque d'homonyme qui ne serait que live."""
    nom = normalize_title(album)
    return all(
        session_live(SimpleNamespace(title=f["title"]))
        and contains_as_words(nom, normalize_title(f["title"]))
        for f in fiches
    )


def profils_spotify_connus(c) -> dict[int, set[str]]:
    """`{artiste: profils Spotify}` connus : le sien (`artists.spotify_id`),
    ceux que lie MusicBrainz (`artist_spotify_ids`, e53) et celui de ses ALIAS
    confirmés — ce que le gate d'identité attend
    (`ArtistRepository.ids_spotify_connus`, alias résolu par son nom normalisé
    quand le lien n'a pas d'ID)."""
    connus = collections.defaultdict(set)
    par_nom = {}
    for r in c.execute("SELECT id, name, spotify_id FROM artists"):
        par_nom.setdefault(normalize_name(r["name"]), r["id"])
        if r["spotify_id"]:
            connus[r["id"]].add(r["spotify_id"])
    for r in c.execute("SELECT artist_id, spotify_id FROM artist_spotify_ids"):
        connus[r["artist_id"]].add(r["spotify_id"])
    propres = {a: set(ids) for a, ids in connus.items()}
    for r in c.execute(
        "SELECT artist_id, related_artist_id, related_name FROM artist_relations "
        "WHERE kind = 'alias' AND status = 'confirmed'"
    ):
        alias = r["related_artist_id"] or par_nom.get(normalize_name(r["related_name"]))
        connus[r["artist_id"]] |= propres.get(alias, set())
    return connus


def uris_de_l_embed(spotify_id: str, chemin: Path | None = None) -> set[str]:
    """Les URI d'artistes que l'embed de l'ID crédite, d'après ses lectures
    gardées dans le brut (`spotify_embed`, lecture seule) ; vide sans lecture."""
    from src.persistence import brut
    from src.scrapers.spotify_id_scraper_v2 import SpotifyIDScraper

    uris = set()
    url = f"https://open.spotify.com/embed/track/{spotify_id}"
    for corps in brut.corps_gardes("spotify_embed", url, chemin):
        identite = SpotifyIDScraper._identite_depuis_embed(corps.decode("utf-8", "replace"))
        uris |= {u for u in (identite or {}).get("artist_ids") or () if u}
    return uris


def juge_des_ids_spotify(c, chemin: Path | None = None):
    """`((artiste, ID Spotify) → bool, ID Spotify → bool)` : l'embed de l'ID
    crédite-t-il un profil
    CONNU de l'artiste ? Un artiste sans profil connu ne se juge pas à l'URI
    (comme le gate, `ids_artiste_attendus` vide) : l'ID suffit. Un embed jamais
    lu ne prouve rien."""
    connus = profils_spotify_connus(c)
    cache: dict[str, set[str]] = {}

    def credite_un_profil_connu(artist_id: int, spotify_id: str) -> bool:
        profils = connus.get(artist_id)
        if not profils:
            return True
        if spotify_id not in cache:
            cache[spotify_id] = uris_de_l_embed(spotify_id, chemin)
        return bool(cache[spotify_id] & profils)

    def embed_lu(spotify_id: str) -> bool:
        """L'embed de l'ID a-t-il été lu (un crédit, quel qu'il soit) ?"""
        if spotify_id not in cache:
            cache[spotify_id] = uris_de_l_embed(spotify_id, chemin)
        return bool(cache[spotify_id])

    return credite_un_profil_connu, embed_lu


def parutions_deezer_des_fiches(c) -> dict[int, list[tuple[str | None, int]]]:
    """`{fiche: [(artiste crédité de la parution, album Deezer)]}` (lecture seule)."""
    sortie: dict[int, list[tuple[str | None, int]]] = collections.defaultdict(list)
    for tid, credite, did in c.execute(
        "SELECT rt.track_id, r.credited_artist_name, r.deezer_album_id FROM release_tracks rt "
        "JOIN releases r ON r.id = rt.release_id WHERE r.deezer_album_id IS NOT NULL"
    ):
        sortie[tid].append((credite, int(did)))
    return sortie


def segments_de_mixtape_de(c) -> tuple[set[int], set[tuple[str, str, str]]]:
    """Fiches décidées SEGMENT de mixtape (`memoriser_segment_de_mixtape`) :
    `(pages Genius, {(artiste, titre, album)} des fiches sans page)`."""
    pages, sans_page = set(), set()
    for gid, artiste, titre, album in c.execute(
        "SELECT genius_id, artiste, titre, album FROM acceptations "
        "WHERE nature = 'segment_mixtape'"
    ):
        if gid is not None:
            pages.add(int(gid))
        else:
            sans_page.add((artiste, titre, album or ""))
    return pages, sans_page


def est_un_segment(t, segments) -> bool:
    """PUR. La ligne `t` (genius_id, artiste, title, album) est-elle un segment décidé ?"""
    pages, sans_page = segments
    if t["genius_id"] is not None:
        return int(t["genius_id"]) in pages
    return (t["artiste"], t["title"], t["album"] or "") in sans_page


def cas_indecidables_de(c) -> set[tuple]:
    """Les cas d'audit tranchés « indécidable » à la main
    (`memoriser_cas_d_audit_indecidable`) : `{(désignation, empreinte)}`, la
    désignation étant `("g", page)` ou `("t", artiste, titre, album)`."""
    return {
        (
            ("g", int(gid)) if gid is not None else ("t", artiste, titre, album or ""),
            valeur,
        )
        for gid, artiste, titre, album, valeur in c.execute(
            "SELECT genius_id, artiste, titre, album, valeur FROM acceptations "
            "WHERE nature = 'cas_audit_indecidable'"
        )
    }


def tranches_indecidables(cas: list[Cas], pistes, decides: set[tuple]) -> list[Cas]:
    """PUR. Un cas d'une seule fiche, du critère, que l'humain a tranché
    « indécidable » sur les mêmes preuves (même libellé) passe parmi les
    indécidables : hors critère, mais compté (décision utilisateur 2026-12-07)."""
    from src.utils.corrections_fiches import empreinte_cas_d_audit

    if not decides:
        return cas
    par_id = {t["id"]: t for t in pistes}
    sortie = []
    for k in cas:
        t = par_id.get(k.pistes[0]) if len(k.pistes) == 1 else None
        if t is not None and k.nature in NATURES_DU_CRITERE:
            designation = (
                ("g", int(t["genius_id"]))
                if t["genius_id"] is not None
                else ("t", t["artiste"], t["title"], t["album"] or "")
            )
            if (designation, empreinte_cas_d_audit(k.famille, k.libelle)) in decides:
                k = Cas(k.famille, k.artiste, k.pistes, k.libelle, INDECIDABLE)
        sortie.append(k)
    return sortie


def disques_acceptes_de(c) -> set[tuple[str, int]]:
    """`{(artiste, album Deezer)}` acceptés à la main (`memoriser_disque_accepte`)."""
    return {
        (a, int(v))
        for a, v in c.execute(
            "SELECT artiste, valeur FROM acceptations WHERE nature = 'disque_deezer'"
        )
    }


def _disque_de_versions(fiches, titres_des_pages) -> bool:
    """Au moins la moitié des fiches du disque sont des VERSIONS (instrumental,
    live, « Street Version ») de morceaux dont l'artiste a la page Genius : son
    disque, pas celui d'un homonyme (Kool Shen *L'avenir est à nous*, le maxi
    single de Bad Meets Evil — constat utilisateur 2026-11-24)."""
    from src.utils.version_descriptors import meme_socle

    versions = sum(
        1
        for f in fiches
        if porte_une_version(f["title"])
        and any(meme_socle(f["title"], p) for p in titres_des_pages)
    )
    return versions * 2 >= len(fiches)


def _lire_deezer_au_brut(chemin: str, brut_lu: Path | None = None) -> dict:
    """La dernière fiche Deezer gardée au brut (`album/<id>`, `track/<id>`), sinon {}."""
    from src.persistence import brut

    lues = brut.corps_gardes("deezer", f"https://api.deezer.com/{chemin}", brut_lu)
    try:
        lu = json.loads(lues[-1]) if lues else {}
    except ValueError:
        return {}
    return lu if isinstance(lu, dict) else {}


def disques_en_bloc(c, pistes, lire=_lire_deezer_au_brut) -> list[Cas]:
    """Le disque SOLO d'un membre du groupe, que Deezer crédite en bloc au groupe
    (`politiques_revue.credit_en_bloc`), où au moins `FICHES_MIN_DISQUE_HOMONYME`
    fiches sans page Genius sont nées de ce seul crédit : UN cas par disque.
    *BILLY* d'Ill Bill avait donné 19 fiches à La Coka Nostra sans que rien ne le
    montre (2026-12-22). Sans le lien de membre, la même forme est celle d'un
    vrai disque commun (*Balafrés*) : rien. Lecture du brut seulement ; un disque
    reconnu à la main (`memoriser_disque_accepte`) n'est pas montré."""
    from src.services.panneau.regles.deezer_credits import credit_en_bloc

    membres = {
        (aid, normalize_name(nom))
        for aid, nom in c.execute(
            "SELECT artist_id, related_name FROM artist_relations "
            "WHERE kind = 'has_member' AND status = 'confirmed'"
        )
    }
    groupes = {aid for aid, _ in membres}
    ids = {
        aid: {int(did)}
        for aid, did in c.execute("SELECT id, deezer_id FROM artists WHERE deezer_id IS NOT NULL")
    }
    par_id = {t["id"]: t for t in pistes if t["artist_id"] in groupes and not t["genius_id"]}
    disques: dict = collections.defaultdict(dict)
    for tid, liens in parutions_deezer_des_fiches(c).items():
        if t := par_id.get(tid):
            for credite, did in liens:
                if (t["artist_id"], normalize_name(credite or "")) in membres:
                    disques[t["artist_id"], did][tid] = t
    acceptes, cas = disques_acceptes_de(c), []
    for (aid, did), fiches in sorted(disques.items()):
        artiste = next(iter(fiches.values()))["artiste"]
        if len(fiches) < FICHES_MIN_DISQUE_HOMONYME or (artiste, did) in acceptes:
            continue
        lu = lire(f"album/{did}")
        solo = lu.get("artist") or {}
        album = {**lu, "artist_id": solo.get("id")}
        en_bloc = [
            tid
            for tid, t in fiches.items()
            if credit_en_bloc(
                album,
                {x.get("id") for x in lire(f"track/{t['deezer_id']}").get("contributors") or ()},
                ids.get(aid, set()),
            )
        ]
        if len(en_bloc) >= FICHES_MIN_DISQUE_HOMONYME:
            cas.append(
                Cas(
                    "disque_en_bloc",
                    artiste,
                    en_bloc,
                    f"« {lu.get('title')} », disque solo de {solo.get('name')} (album Deezer "
                    f"{did}) : {len(en_bloc)} fiches, chaque piste créditée au groupe",
                    DECISION,
                )
            )
    return cas


def dates_d_album(c, pistes, brut_lu: Path | None = None) -> list[Cas]:
    """Une parution datée d'une de ses PISTES (décision utilisateur 2026-12-22) :
    1 197 le jour où la règle est née, *INSANO (NITRO MEGA)* de Kid Cudi en 2012
    pour un disque de 2024. Lecture du brut seulement. Se répare par
    `scripts/corriger_dates_parutions.py`."""
    from src.services.dates_d_album import dates_dementies

    noms = {t["artist_id"]: t["artiste"] for t in pistes}
    return [
        Cas(
            "date_d_album",
            noms[d.artist_id],
            [],
            f"« {d.titre} » (parution {d.release_id}) : {d.date}, date d'une piste ; "
            f"album du {d.juste} (Genius {d.genius or '—'}, Deezer {d.deezer or '—'})",
        )
        for d in dates_dementies(c, brut_lu, set(noms))
    ]


def projets_divergents(c, pistes) -> list[Cas]:
    """Le `soeurs_divergentes` des disques (décision utilisateur 2026-12-22) :
    les éditions d'un même disque réunies chez l'artiste dont c'est le disque,
    séparées chez un autre. La règle (`projets_en_base.reunies_par_identifiant`)
    les réunit au regroupement suivant : un cas qui reste dit un regroupement
    en retard, ou un hôte aux projets faux — signalé, jamais recopié d'ici.
    *FUTURE* 2013 / 2017 : l'album Apple de l'un rangé sur l'autre."""
    from src.utils.projets_en_base import SQL_DISQUES_PARTAGES, disques_divergents

    vus = {t["artist_id"] for t in pistes}
    noms = dict(c.execute("SELECT id, name FROM artists").fetchall())
    return [
        Cas(
            "projets_divergents",
            noms.get(artiste),
            [],
            " / ".join(f"« {titre} » (parution {e})" for e, titre in editions.items())
            + f" — un seul projet chez {noms.get(hote)}",
            DECISION,
        )
        for artiste, hote, editions in disques_divergents(
            tuple(r) for r in c.execute(SQL_DISQUES_PARTAGES.format(filtre="1 = 1"))
        )
        if artiste in vus
    ]


def disques_homonymes(
    pistes, credite_un_profil_connu=None, parutions=None, acceptes=frozenset(), embed_lu=None
) -> list[Cas]:
    """Un disque dont aucune fiche n'a de page Genius ni d'ID Spotify qui prouve
    l'artiste : posé par le seul Deezer, dont un profil peut mêler deux
    homonymes. Les données d'un autre artiste, que rien d'autre ne signalait (le
    flûtiste Anton Serra n'est apparu que par des désaccords de BPM, 22 fiches).

    Un ID Spotify ne prouve l'artiste que si son embed crédite un profil connu
    de l'artiste (`credite_un_profil_connu`, `juge_des_ids_spotify` ; règle du
    2026-11-09 : un profil Spotify mêle aussi des homonymes). Sans ce juge
    (appel pur), un ID suffit, comme avant.

    `parutions` (`parutions_deezer_des_fiches`) : un disque dont la parution
    Deezer est créditée à un AUTRE artiste est le disque de cet autre, où
    l'artiste n'est qu'invité (Aketo chez L'Homme de L'Ombre, Furax chez Reda La
    pire des races, 2026-11-14 : la règle R1 ne les crée que si Deezer crédite
    l'artiste par SON identifiant) : ce n'est pas un homonyme sur son profil,
    il n'est pas montré, même pour information (décision utilisateur
    2026-11-14 : pas de fourre-tout de cas justes). `acceptes` : les disques
    reconnus à la main (`memoriser_disque_accepte`, Médine *Enfants du Destin
    (Acoustic)*) ne sont plus montrés.

    Règles du 2026-12-07 (simulées sur les 11 cas de l'audit du 2026-12-06) :
    un disque dont TOUTES les fiches ont pour principal un AUTRE artiste nommé
    est une compilation de l'artiste (*Echelon* de Vald, *Got Purp? Vol. 2* de
    Big Boi, BO d'Akhenaton : 5 cas) — un homonyme se confond par le NOM, il ne
    signe pas les pistes d'autres artistes ; il n'est pas montré. Un disque dont
    les ID Spotify n'ont aucun embed lu (`embed_lu`, `juge_des_ids_spotify`) n'est
    pas jugé : la lecture des embeds le dira, cas « à faire par un run »
    (Nessbeal, La Smala, Senamo : 3 cas)."""
    from src.utils.title_matching import contains_as_words, names_match_as_words

    parutions = parutions or {}
    disques = collections.defaultdict(list)
    pages_par_artiste = collections.defaultdict(list)
    for t in pistes:
        if t["album"]:
            disques[t["artist_id"], t["album"]].append(t)
        if t["genius_id"]:
            pages_par_artiste[t["artist_id"]].append(t["title"])
    cas = []
    for (_, album), fiches in sorted(disques.items(), key=lambda x: str(x[0])):
        if len(fiches) < FICHES_MIN_DISQUE_HOMONYME:
            continue
        if any(f["genius_id"] for f in fiches):
            continue
        if any(
            f["spotify_id"]
            and (
                credite_un_profil_connu is None
                or credite_un_profil_connu(f["artist_id"], f["spotify_id"])
            )
            for f in fiches
        ):
            continue
        artiste = fiches[0]["artiste"]
        if all(
            f["primary_artist_name"] and not names_match_as_words(artiste, f["primary_artist_name"])
            for f in fiches
        ):
            continue  # compilation de l'artiste : les pistes d'autres artistes
        sans_embed = (
            embed_lu is not None
            and any(f["spotify_id"] for f in fiches)
            and not any(embed_lu(f["spotify_id"]) for f in fiches if f["spotify_id"])
        )
        if _disque_de_sessions(album, fiches):
            continue
        if _disque_de_versions(fiches, pages_par_artiste.get(fiches[0]["artist_id"], ())):
            continue
        lues = [p for f in fiches for p in parutions.get(f["id"], ())]
        if lues and all((artiste, did) in acceptes for _, did in lues):
            continue
        libelle = (
            f"« {album} » : {len(fiches)} fiches, aucune avec page Genius ni ID Spotify "
            "d'un profil connu"
        )
        autres = {
            credite for credite, _ in lues if credite and not contains_as_words(artiste, credite)
        }
        if lues and len(autres) == len({c for c, _ in lues}):
            continue  # le disque d'un autre : une participation, rien à montrer
        if sans_embed:
            libelle += " — embeds Spotify jamais lus"
        cas.append(
            Cas(
                "disque_homonyme",
                artiste,
                [f["id"] for f in fiches],
                libelle,
                RUN if sans_embed else ERREUR,
            )
        )
    return cas


def studio_sur_live(c, pistes) -> list[Cas]:
    """Une fiche STUDIO rattachée à une parution d'album LIVE — type « Live »
    du release-group MusicBrainz (`releases.mb_live`, e64) ou titre de la
    parution (« Le tour de la question (live) » chez iTunes) : ses ID de
    plateforme sont ceux du live (MC Solaar « Les temps changent », réparé à
    la main le 2026-10-31). Le juge est celui de la pose
    (`studio_sur_disque_live`) ; les liens `legacy` et Genius n'en sont pas
    (Genius range la page sur SON disque). Montré, jamais réparé seul."""
    fiches = {t["id"]: t for t in pistes}
    if not fiches:
        return []
    cas = []
    for r in c.execute(
        "SELECT rt.track_id, rt.source, rt.external_track_id, r.title, r.mb_live "
        "FROM release_tracks rt "
        "JOIN releases r ON r.id = rt.release_id "
        "WHERE rt.source NOT IN ('legacy', 'genius', 'genius_scrape') "
        "ORDER BY rt.track_id, r.title"
    ):
        f = fiches.get(r["track_id"])
        if f is None or not studio_sur_disque_live(
            f["title"], f["album"], r["title"], live=bool(r["mb_live"])
        ):
            continue
        preuve = "MusicBrainz : live" if r["mb_live"] else "titre de la parution"
        porte = r["external_track_id"] and str(r["external_track_id"]) == str(f["deezer_id"])
        cas.append(
            Cas(
                "studio_sur_live",
                f["artiste"],
                [f["id"]],
                f"{_lib(f)} (disque « {f['album'] or '—'} ») sur la parution {r['source']} "
                f"« {r['title']} » ({preuve})"
                + (" ; son ID Deezer principal est la piste du live" if porte else "")
                + f" — Deezer {f['deezer_id'] or '—'}, "
                f"Apple {f['apple_music_id'] or '—'}, Spotify {f['spotify_id'] or '—'}",
            )
        )
    return cas


def singles_fondus(c, pistes) -> list[Cas]:
    """Une parution déclarée SINGLE qui porte plus de `PISTES_SINGLE_MAX`
    pistes : le single Deezer a adopté, au seul titre, la parution de l'album
    du même nom (Logic *Vinyl Days* : 28 pistes, type, ID Deezer et
    code-barres du single ; 9 parutions le 2026-11-13). Juge partagé avec la
    pose (`forme_parution`) ; réparation `scripts/separer_singles_fondus.py`."""
    fiches = {t["id"]: t for t in pistes}
    if not fiches:
        return []
    liens: dict[int, list] = {}
    for r in c.execute(
        "SELECT r.id, r.title, r.record_type, r.deezer_album_id, rt.track_id, "
        "rt.position_source, rt.source, EXISTS (SELECT 1 FROM release_track_sources rts "
        "WHERE rts.release_track_id = rt.id AND rts.source = 'deezer') AS listee_deezer "
        "FROM releases r JOIN release_tracks rt ON rt.release_id = r.id "
        "WHERE r.record_type = 'single' ORDER BY r.id, rt.track_id"
    ):
        liens.setdefault(int(r["id"]), []).append(r)
    cas = []
    for release_id, lignes in liens.items():
        # Une ligne que la liste Deezer du single donne, quelle que soit la source
        # qui l'a créée (Gorillaz « Song Machine Episode 6 », 4 pistes posées par
        # Genius puis placées par Deezer : faux fondu le 2026-11-30).
        par_deezer = sum(1 for x in lignes if x["source"] == "deezer" or x["listee_deezer"])
        if not single_fondu(lignes[0]["record_type"], len(lignes), par_deezer):
            continue
        a_nous = [int(x["track_id"]) for x in lignes if int(x["track_id"]) in fiches]
        if not a_nous:
            continue
        tete = [int(x["track_id"]) for x in lignes if x["position_source"] == "deezer"]
        ordre = sorted(a_nous, key=lambda t: (t not in tete, t))
        cas.append(
            Cas(
                "single_fondu",
                fiches[ordre[0]]["artiste"],
                ordre,
                f"parution #{release_id} « {lignes[0]['title']} » : type single, "
                f"Deezer {lignes[0]['deezer_album_id'] or '—'}, {len(lignes)} pistes liées",
            )
        )
    return cas


def ids_spotify_principaux_desalignes(c, pistes) -> list[Cas]:
    """`tracks.spotify_id` et sa ligne de `track_spotify_ids` en désaccord :
    la colonne sans sa ligne, ou `is_primary` levé sur un autre ID (ou baissé
    sur le sien). `is_primary` MATÉRIALISE la colonne (PROJET, « Colonnes
    d'identité ») ; 88 fiches d'A2H avaient l'ID sans la ligne (2026-10-30).
    Rattrapage : `scripts/aligner_ids_spotify_principaux.py`."""
    fiches = {t["id"]: t for t in pistes}
    lignes = collections.defaultdict(dict)
    for r in c.execute("SELECT track_id, spotify_id, is_primary FROM track_spotify_ids"):
        if r["track_id"] in fiches:
            lignes[r["track_id"]][r["spotify_id"]] = bool(r["is_primary"])
    from src.utils.track_repository import ecart_spotify_principal

    cas = []
    for tid, f in fiches.items():
        motif = ecart_spotify_principal(f["spotify_id"] or None, lignes.get(tid, {}))
        if motif:
            cas.append(Cas("spotify_principal", f["artiste"], [tid], f"{_lib(f)} {motif}"))
    return cas


def credits_en_double(c, pistes) -> list[Cas]:
    """Un crédit YouTube qui redit, sous une autre graphie, un crédit que la
    fiche porte déjà au même rôle (« Lucci » à côté de « Lucci’ (FRA) »), ou un
    crédit de clip qui colle plusieurs personnes (« Chilea's / Lucci »).
    L'écrivain (`services.credits._phase_youtube`) et le lecteur de description
    les refusent depuis le 2026-11-03 (55 doublons, 3 noms composés) ;
    rattrapage : `scripts/retirer_credits_youtube_doublons.py`. Depuis le
    2026-11-25, toutes les sources : ce que l'écrivain fond en une ligne
    (`graphies_a_fondre`) ; rattrapage : `scripts/fondre_graphies_credits.py`."""
    from src.utils.credit_normalize import (
        SOURCES_YOUTUBE,
        credits_youtube_en_double,
        graphies_a_fondre,
    )
    from src.utils.credit_sources import lignes_de_credit
    from src.utils.credits_description import noms_d_un_credit_de_clip

    fiches = {t["id"]: t for t in pistes}
    par_fiche = collections.defaultdict(list)
    for r in c.execute("SELECT * FROM credits ORDER BY id"):
        if r["track_id"] in fiches:
            par_fiche[r["track_id"]].append(lignes_de_credit([r])[0][1])
    cas = []
    for tid, credits in par_fiche.items():
        f = fiches[tid]
        for x in credits_youtube_en_double(credits, f["artiste"]):
            cas.append(
                Cas(
                    "credit_doublon",
                    f["artiste"],
                    [tid],
                    f"{_lib(f)} {x.role} « {x.name} » en double",
                )
            )
        for gagnant, perdants in graphies_a_fondre(credits, f["artiste"]):
            # Les lignes YouTube en double sont déjà comptées ci-dessus.
            perdants = [x for x in perdants if x.source not in SOURCES_YOUTUBE]
            if not perdants:
                continue
            autres = " / ".join(f"{x.name} ({x.source})" for x in perdants)
            cas.append(
                Cas(
                    "credit_doublon",
                    f["artiste"],
                    [tid],
                    f"{_lib(f)} {gagnant.role} « {gagnant.name} » ({gagnant.source}) = {autres}",
                )
            )
        for x in credits:
            if x.source in SOURCES_YOUTUBE and noms_d_un_credit_de_clip(
                x.name, x.source, x.role
            ) != [x.name]:
                cas.append(
                    Cas(
                        "credit_doublon",
                        f["artiste"],
                        [tid],
                        f"{_lib(f)} {x.role} « {x.name} » composé",
                    )
                )
    return cas


def credits_sans_personne(c, pistes) -> list[Cas]:
    """Un crédit dont le « nom » ne désigne personne (`credit_roles.valeur_vide` :
    « Deleted Artist », « Unknown », « N/A »…). Les lecteurs le refusent à
    l'entrée depuis le 2026-11-15 (4 « Deleted Artist » Genius, 1 « Unknown »
    d'une description Topic) ; rattrapage : `scripts/retirer_credits_sans_personne.py`.
    Depuis le 2026-12-18, aussi un nom de source de texte aux parenthèses
    mal formées (`credit_roles.nom_tronque` : débris de titres Deezer)."""
    from src.utils.credit_roles import ne_designe_personne

    fiches = {t["id"]: t for t in pistes}
    cas = []
    for r in c.execute("SELECT track_id, name, role, source FROM credits ORDER BY id"):
        f = fiches.get(r["track_id"])
        if f and ne_designe_personne(r["name"], r["source"]):
            cas.append(
                Cas(
                    "credit_sans_personne",
                    f["artiste"],
                    [r["track_id"]],
                    f"{_lib(f)} {r['role']} « {r['name']} » ne désigne personne",
                )
            )
    return cas


def credits_libelle_dans_le_nom(c, pistes) -> list[Cas]:
    """Un crédit dont le nom garde un libellé de rôle (`credits_description.
    libelle_dans_le_nom`) : « coordinator: Lucas Courtin » en producteur de
    « Panorama » (2026-12-14), « Lindis. Make up: Emy Lee », « Recorded by
    JA7 » (2026-12-15). Un poste ou un introducteur → erreur (les lecteurs le
    refusent désormais) ; un autre « X : Y » → information (« MENTALITY :
    A.a », le titre puis le producteur). Rattrapage :
    `scripts/retirer_credits_libelle_dans_le_nom.py`."""
    from src.utils.credits_description import POSTE_DANS_LE_NOM, libelle_dans_le_nom

    fiches = {t["id"]: t for t in pistes}
    cas = []
    sources = ",".join("?" * len(SOURCES_DE_TEXTE))
    for r in c.execute(
        f"SELECT track_id, name, role, source FROM credits WHERE source IN ({sources}) "
        "ORDER BY id",
        SOURCES_DE_TEXTE,
    ):
        f = fiches.get(r["track_id"])
        verdict = libelle_dans_le_nom(r["name"]) if f else None
        if not verdict:
            continue
        erreur = verdict == POSTE_DANS_LE_NOM
        cas.append(
            Cas(
                "credit_libelle_dans_le_nom",
                f["artiste"],
                [r["track_id"]],
                f"{_lib(f)} {r['role']} « {r['name']} » ({r['source']}) : "
                + ("libellé de poste dans le nom" if erreur else "« X : Y », nom à vérifier"),
                ERREUR if erreur else INFORMATION,
            )
        )
    return cas


def tetes_fabriquees(c, pistes) -> list[Cas]:
    """Une tête de section des paroles à laquelle le scraper a ajouté à tort
    « : <artiste de la ligne> » (« [Couplet 1 : Booba] » sur « Fenwick » de
    Niro ; 379 noms faux réparés le 2026-11-07). Le juge est celui du
    rattrapage (`utils.tetes_de_paroles`, `scripts/corriger_tetes_de_paroles.py`),
    appelé SANS le brut : seul le témoin `pas_interprete` (la ligne n'est pas
    un feat, le principal est un autre, la page ne nomme que la ligne), juste
    50 fois sur 50 là où le brut départageait. Le témoin du brut (~1 min de
    BeautifulSoup sur toute la base) reste au script.

    Le juge lit la FAMILLE (lignes sœurs) pour connaître l'interprète : on lit
    donc toutes les lignes des pages de `pistes`, mais on ne compte que les
    leurs."""
    from src.utils.tetes_de_paroles import (
        COLONNES_DES_FICHES,
        FICHES_A_TETES,
        fiche_depuis,
        planifier,
    )

    fiches = {t["id"]: t for t in pistes}
    pages = {t["genius_id"] for t in pistes if t["genius_id"]}
    # Lire les paroles de toute la base coûte ~11 s : un audit par artiste ne
    # lit que ses lignes et leurs sœurs (table temporaire : pas de limite au
    # nombre de paramètres).
    c.execute("CREATE TEMP TABLE IF NOT EXISTS _audit_ids (id INTEGER, page INTEGER)")
    c.execute("DELETE FROM _audit_ids")
    c.executemany("INSERT INTO _audit_ids (id) VALUES (?)", [(i,) for i in fiches])
    c.executemany("INSERT INTO _audit_ids (page) VALUES (?)", [(p,) for p in pages])
    lues = [
        fiche_depuis(r)
        for r in c.execute(
            f"SELECT {COLONNES_DES_FICHES} FROM tracks t JOIN artists a ON a.id = t.artist_id "
            f"WHERE {FICHES_A_TETES} AND (t.id IN (SELECT id FROM _audit_ids) "
            "OR t.genius_id IN (SELECT page FROM _audit_ids))"
        )
    ]
    cas = []
    for fiche, _, changements in planifier(lues, {}).plans:
        if fiche.id not in fiches:
            continue
        premier = changements[0]
        de_plus = f" (+{len(changements) - 1})" if len(changements) > 1 else ""
        cas.append(
            Cas(
                "tete_fabriquee",
                fiches[fiche.id]["artiste"],
                [fiche.id],
                f"{_lib(fiches[fiche.id])} {premier.ancienne} → {premier.nouvelle}{de_plus}",
            )
        )
    return cas


#: Le dossier des images (`config.IMAGES_DIR`) ; les tests l'isolent.
DOSSIER_IMAGES = IMAGES_DIR


def photos_par_defaut(
    c, artistes: list[int] | None, *, images: Path | None = None, dossier_entier: bool = False
) -> list[Cas]:
    """Une silhouette grise de Deezer gardée comme photo (545 fichiers sur
    6 228 le 2026-11-03). Le juge est celui du téléchargement, qui la refuse
    depuis (`image_downloader.est_image_par_defaut` : empreinte, sinon l'image
    en 8 × 8 — silhouettes à 1 au plus, la photo la plus proche à 13).

    Toujours : la photo de profil des `artistes` (`artists.image_path`, None =
    tous), une fraction de seconde. `dossier_entier` : aussi les photos des
    invités et producteurs, qui n'ont pas de ligne (le FICHIER fait l'état) —
    ~1 min pour ~5 700 fichiers, donc sur la base entière seulement."""
    from src.utils.image_downloader import est_image_par_defaut, images_par_defaut

    images = Path(images or DOSSIER_IMAGES)
    sql = "SELECT id, name, image_path FROM artists WHERE image_path IS NOT NULL"
    if artistes is not None:
        sql += f" AND id IN ({','.join('?' * len(artistes))})"
    cas, vus = [], set()
    for r in c.execute(sql, artistes or []):
        fichier = images / r["image_path"]
        vus.add(fichier.resolve())
        if est_image_par_defaut(fichier):
            cas.append(Cas("photo_par_defaut", r["name"], [], f"photo de profil {r['image_path']}"))
    if dossier_entier and (images / "artistes").is_dir():
        cas += [
            Cas("photo_par_defaut", "—", [], f"photo de personne {f.name}")
            for f in images_par_defaut(images / "artistes")
            if f.resolve() not in vus
        ]
    return cas


# ── Ce qu'aucune autre famille ne voit (hors critère) ─────────────────────────

#: Colonnes dérivées dont le champ d'observation porte le même nom.
COLONNES_A_PROVENANCE = ("duration", "release_date", "isrc", "lyrics_synced")
#: Un de ces identifiants soutient une colonne sans observation.
IDS_DE_CATALOGUE = ("spotify_id", "deezer_id", "apple_music_id", "discogs_id")


def colonnes_sans_provenance(c, pistes) -> list[Cas]:
    """Une colonne dérivée remplie sans AUCUNE observation : `_rearbitrer_*` ne
    touche pas ces colonnes, `colonne_verdict` ne peut donc pas les voir, et
    aucun juge ne peut les démentir. Nature `RUN`, pas invariant : ces valeurs
    datent d'avant leurs observations, et une relecture forcée ou le rattrapage
    (`scripts/rattraper_colonnes_sans_provenance.py`) les règle ; à zéro, la
    famille pourra devenir un invariant."""
    observees = collections.defaultdict(set)
    for r in c.execute(
        "SELECT DISTINCT track_id, field FROM observations WHERE field IN "
        f"({','.join('?' * len(COLONNES_A_PROVENANCE))})",
        COLONNES_A_PROVENANCE,
    ):
        observees[r["field"]].add(r["track_id"])
    cas = []
    for t in pistes:
        for col in COLONNES_A_PROVENANCE:
            if t[col] in (None, "") or t["id"] in observees[col]:
                continue
            soutien = "un ID de catalogue" if any(t[i] for i in IDS_DE_CATALOGUE) else "aucun ID"
            cas.append(
                Cas(
                    "colonne_sans_provenance",
                    t["artiste"],
                    [t["id"]],
                    f"{_lib(t)} {col} sans observation ({soutien})",
                    RUN,
                )
            )
    return cas


def ids_spotify_sans_compteur(c, pistes) -> list[Cas]:
    """ID Spotify posé, compteur nul. Une fiche jamais lue attend une page :
    chaque run s'arrête à `spotify_web_max_pages_per_run` (120 pages sur Sheldon,
    Eminem, The Game, Mac Miller…). Une page lue sans compteur existe aussi
    (*VULTURES*). Un compteur compté sur une autre fiche (refus `compteur_spotify`)
    n'en est pas un manque. Une page lue SANS compteur, constat encore valable
    (`CLE_SANS_COMPTEUR`, `peremption.sans_compteur_perime`), n'est pas à faire
    par un run : Spotify n'affiche pas un petit compteur, la page se rouvre à
    l'expiration (décision utilisateur 2026-11-15) — tu, comme un cas juste."""
    from src.observability.repository import CLE_SANS_COMPTEUR
    from src.utils.peremption import sans_compteur_perime

    refuses = {
        r["valeur"] for r in c.execute("SELECT valeur FROM refus WHERE nature = 'compteur_spotify'")
    }
    constats = {
        r["track_id"]: r["derniere_absence"]
        for r in c.execute(
            "SELECT track_id, derniere_absence FROM source_track_absences WHERE source_key = ?",
            (CLE_SANS_COMPTEUR,),
        )
    }
    lues = {
        r["track_id"]
        for r in c.execute(
            "SELECT DISTINCT track_id FROM observations WHERE source = 'spotify_web'"
        )
    }
    cas = []
    for t in pistes:
        if not t["spotify_id"] or t["spotify_streams"] is not None or t["spotify_id"] in refuses:
            continue
        vu = constats.get(t["id"])
        if vu is not None and not sans_compteur_perime(vu, t["release_date"]):
            continue
        etat = "page lue, sans compteur" if t["id"] in lues else "jamais lue (plafond de pages)"
        cas.append(
            Cas("id_spotify_sans_compteur", t["artiste"], [t["id"]], f"{_lib(t)} {etat}", RUN)
        )
    return cas


@dataclass(frozen=True)
class _CreditLu:
    """Le nom et l'ID Genius de personne d'une ligne `credits` (juge
    `participation.est_un_homonyme`)."""

    name: str
    genius_artist_id: int | None


def _ids_genius_des_artistes(c) -> dict[int, int]:
    """`{artist_id: ID Genius}` des artistes de la base qui en ont un."""
    return {
        r["id"]: int(r["genius_id"])
        for r in c.execute("SELECT id, genius_id FROM artists WHERE genius_id IS NOT NULL")
    }


def _alias_confirmes(c) -> dict[int, set[str]]:
    alias = collections.defaultdict(set)
    for r in c.execute(
        "SELECT artist_id, related_name FROM artist_relations "
        "WHERE kind = 'alias' AND status = 'confirmed' AND related_name IS NOT NULL"
    ):
        if sum(x.isalnum() for x in r["related_name"]) >= ALIAS_LETTRES_MIN:
            alias[r["artist_id"]].add(r["related_name"])
    return alias


def credits_d_un_homonyme(c, pistes) -> list[Cas]:
    """INVARIANT (e74, 2026-12-18) : une fiche de l'artiste que seul le crédit
    d'un HOMONYME lui rattache. Le crédit porte le nom de l'artiste, aux lettres
    près (pas un alias : il a souvent sa propre page Genius), mais un AUTRE ID
    Genius de personne que le sien (`participation.est_un_homonyme`), et rien
    d'autre ne le met sur la fiche : ni interprète principal, ni invité, ni
    crédit à son ID ou sans ID. Cas
    d'origine : « Lucci’ (FRA) » (producteur 1839505) et « Lucci (LTF) »
    (rappeur 316221), un seul « Lucci » pour `display_name`. Cible zéro : le
    juge de participation (`credits_de_la_fiche`) n'en tient pas compte, une
    fiche ainsi rattachée n'est pas la sienne."""
    from src.utils.credit_normalize import cle_de_lettres
    from src.utils.participation import _est_l_artiste
    from src.utils.profils_genius import canonique

    gid_de = _ids_genius_des_artistes(c)
    alias = _alias_confirmes(c)
    fiches = {
        t["id"]: t
        for t in pistes
        if gid_de.get(t["artist_id"])
        and not t["is_featuring"]
        and not _est_l_artiste(t["primary_artist_name"], (t["artiste"], *alias[t["artist_id"]]))
    }
    if not fiches:
        return []
    nommants: dict[int, list] = collections.defaultdict(list)
    for r in c.execute(
        "SELECT track_id, name, role, genius_artist_id FROM credits WHERE name IS NOT NULL"
    ):
        t = fiches.get(r["track_id"])
        cle = cle_de_lettres(r["name"])
        if t and cle and cle == cle_de_lettres(t["artiste"]):
            nommants[r["track_id"]].append(r)
    cas = []
    for tid, lignes in nommants.items():
        t, gid = fiches[tid], gid_de[fiches[tid]["artist_id"]]
        if any(
            not r["genius_artist_id"] or canonique(r["genius_artist_id"]) == canonique(gid)
            for r in lignes
        ):
            continue
        autres = sorted({f"{r['name']} [{r['role']}] = {r['genius_artist_id']}" for r in lignes})
        cas.append(
            Cas(
                "credit_d_un_homonyme",
                t["artiste"],
                [tid],
                f"{_lib(t)} : crédité seulement sous un autre ID Genius que {gid} "
                f"({' ; '.join(autres)})",
            )
        )
    return cas


def fiches_sans_participation(c, pistes) -> list[Cas]:
    """Le morceau d'un autre sur le disque de l'artiste (« Still D.R.E. » chez
    Eminem, *JACKBOYS 2* chez Travis Scott) : gardé, hors de ses totaux (décision
    utilisateur 2026-11-06). Le juge est celui des totaux,
    `participation.sans_participation` ; rien à faire (`INFORMATION`), la famille
    montre ce qu'il écarte : pas un disque que l'artiste signe, qui compte
    (`signe_son_disque`, 2026-11-07). Mêmes alias que `noms_de_lartiste`."""
    alias, formations = collections.defaultdict(set), collections.defaultdict(set)
    for r in c.execute(
        "SELECT artist_id, related_name, kind FROM artist_relations "
        "WHERE kind IN ('alias', 'member_of') AND status = 'confirmed' "
        "AND related_name IS NOT NULL"
    ):
        if r["kind"] == "member_of":
            formations[r["artist_id"]].add(r["related_name"])
        elif sum(x.isalnum() for x in r["related_name"]) >= ALIAS_LETTRES_MIN:
            alias[r["artist_id"]].add(r["related_name"])
    candidates = [
        t
        for t in pistes
        if not t["is_featuring"] and not t["secondary_role"] and t["primary_artist_name"]
    ]
    if not candidates:
        return []
    voulues = {t["id"] for t in candidates}
    # Le crédit d'un HOMONYME (autre ID Genius que l'artiste de la fiche, e74)
    # ne compte pas : même juge que `participation.credits_de_la_fiche`.
    gid_de = _ids_genius_des_artistes(c)
    gid_fiche = {t["id"]: gid_de.get(t["artist_id"]) for t in candidates}
    par_id = {t["id"]: t for t in candidates}
    credites = collections.defaultdict(set)
    for r in c.execute(
        "SELECT track_id, name, genius_artist_id FROM credits WHERE name IS NOT NULL"
    ):
        if r["track_id"] in voulues:
            g = gid_fiche[r["track_id"]]
            t = par_id[r["track_id"]]
            if est_un_homonyme(_CreditLu(r["name"], r["genius_artist_id"]), t["artiste"], g):
                continue
            credites[r["track_id"]].add(r["name"])
    signatures = collections.defaultdict(list)
    for r in c.execute(SQL_SIGNATURES_DE_DISQUES, {"artiste": None}):
        if r["track_id"] in voulues:
            signatures[r["track_id"]].append((r["titre"], r["credit"]))
    cas = []
    for t in candidates:
        noms = (t["artiste"], *alias[t["artist_id"]])
        if not sans_participation(
            t["primary_artist_name"], credites[t["id"]], noms, formations[t["artist_id"]]
        ) or signe_son_disque(signatures[t["id"]], noms, formations[t["artist_id"]]):
            continue
        cas.append(
            Cas(
                "fiche_sans_participation",
                t["artiste"],
                [t["id"]],
                f"{_lib(t)} de {t['primary_artist_name']} (disque « {t['album'] or '—'} », "
                f"{t['spotify_streams'] or 0} streams)",
                INFORMATION,
            )
        )
    return cas


def liens_jamais_mesures(c, pistes) -> list[Cas]:
    """`youtube_url` sans ligne `track_videos` de cette vidéo : ses vues n'ont
    jamais été relevées, et rien ne compte pour elle au total YTM. Le sort de ces
    liens se décide ailleurs (`INFORMATION`)."""
    mesurees = {
        (r["track_id"], r["video_id"])
        for r in c.execute("SELECT track_id, video_id FROM track_videos")
    }
    cas = []
    for t in pistes:
        video = extract_video_id(t["youtube_url"])
        if video and (t["id"], video) not in mesurees:
            cas.append(
                Cas(
                    "lien_jamais_mesure", t["artiste"], [t["id"]], f"{_lib(t)} {video}", INFORMATION
                )
            )
    return cas


def videos_mortes_sans_preuve(c, pistes) -> list[Cas]:
    """Les vues d'une vidéo DISPARUE restent au total (`revue.video_morte`) : la page
    ne se rouvre plus, seul ce qu'on en avait lu prouve qu'elle était celle du
    morceau. Son titre est la preuve (chaîne et durée quand on les a) ; absent, ou
    s'il ne nomme pas le morceau, à l'humain. Une fiche sans total n'est pas jugée :
    la vidéo n'y compte pas (demande utilisateur 2026-12-22 ; 52 prouvées, 0 cas)."""
    par_id = {t["id"]: t for t in pistes}
    cas = []
    for r in c.execute(
        "SELECT v.track_id, v.video_id, v.title, v.source, v.channel, v.duration, v.views "
        "FROM track_videos v JOIN source_track_absences a ON a.track_id = v.track_id "
        "AND a.source_key = ? || v.video_id WHERE v.views > 0",
        (PREFIXE_VIDEO_MORTE,),
    ):
        t = par_id.get(r["track_id"])
        if t is None or not t["ytm_streams"]:
            continue
        fiche = SimpleNamespace(title=t["title"], album=t["album"], durations_observees={})
        video = SimpleNamespace(**dict(r))
        if r["title"] and video_nomme(fiche, video):
            continue
        cas.append(
            Cas(
                "video_morte_sans_preuve",
                t["artiste"],
                [t["id"]],
                f"{_lib(t)} {r['video_id']} ({r['views']} vues) — « {r['title'] or 'sans titre'} »",
                DECISION,
            )
        )
    return cas


def couverture_des_durees(c, pistes) -> dict[str, int]:
    """Combien de durées en colonne n'ont AUCUNE source qui fait foi
    (`SOURCES_DUREE_PLATEFORME`) — une mesure de couverture, pas une famille :
    une durée lue sur une vidéo ou Discogs n'est pas fausse pour autant, elle
    n'est juste démentie par personne (2026-11-09 : 5 565 / 22 067, dont 4 009
    sur la seule vidéo). Rend `{durees, sans_source_qui_fait_foi,
    seule_youtube_video}`."""
    sources = collections.defaultdict(set)
    for r in c.execute("SELECT track_id, source FROM observations WHERE field = 'duration'"):
        sources[r["track_id"]].add(r["source"])
    avec = [t for t in pistes if t["duration"] not in (None, "")]
    sans = [t for t in avec if not SOURCES_DUREE_PLATEFORME & sources[t["id"]]]
    return {
        "durees": len(avec),
        "sans_source_qui_fait_foi": len(sans),
        "seule_youtube_video": sum(1 for t in sans if sources[t["id"]] == {"youtube_video"}),
    }


def _ligne_de_couverture(couverture: dict) -> str | None:
    if not couverture.get("durees"):
        return None
    n, total = couverture["sans_source_qui_fait_foi"], couverture["durees"]

    def nombre(x: int) -> str:
        return f"{x:,}".replace(",", " ")

    return (
        f"Couverture des durées : {nombre(n)} / {nombre(total)} ({n / total:.0%}) sans source "
        f"qui fait foi (Deezer, Spotify, Apple, manuel), dont "
        f"{nombre(couverture['seule_youtube_video'])} sur la seule vidéo — hors critère"
    )


#: Une date de sortie avant cette année se montre (`dates_anciennes`).
ANNEE_ANCIENNE = 1950
_ANNEE = re.compile(r"^(\d{4})")


def pochettes_photo(c, pistes, chemin_brut: Path | None = None) -> list[Cas]:
    """La pochette d'un morceau isolé que Genius servait comme photo d'un
    artiste crédité (`media_enricher` la gardait jusqu'au 2026-11-03 ;
    `_extract_song_art` l'écarte depuis). Le juge est celui du rattrapage
    (`utils.pochettes_photo`, `scripts/retirer_pochettes_photo_artiste.py`).

    `INFORMATION`, pas un invariant : le juge n'est pas sûr. Ses 5 cas du
    2026-11-10 (Mac Miller, Swift Guad) sont des fichiers téléchargés APRÈS le
    correctif, où la photo de l'artiste est la pochette d'un de ses disques ;
    les 3 PNG de Mac Miller ont trois tailles pour UNE adresse de photo.
    Lit tout le brut Genius (~6 s) : base entière seulement."""
    from src.persistence import brut
    from src.utils.pochettes_photo import pages_a_photo, pochettes_a_photo

    pages = pages_a_photo(brut.chemin_lu(chemin_brut))
    isoles = [
        (t["artiste"], t["title"], t["genius_id"], t)
        for t in pistes
        if t["genius_id"] in pages and t["album"] is None
    ]
    prouves, _ = pochettes_a_photo(isoles, DOSSIER_IMAGES / "covers")
    return [
        Cas(
            "pochette_photo",
            ligne[0],
            [ligne[3]["id"]],
            f"{_lib(ligne[3])} {fichier.name}",
            INFORMATION,
        )
        for fichier, lignes in prouves.items()
        for ligne in lignes
    ]


def pages_desactivees(pistes) -> set[int]:
    """Les fiches désactivées des artistes de `pistes` (`DisabledTracksManager`,
    comme `revue.fiches_actives`) : les familles qui n'en jugent aucune."""
    from src.utils.disabled_tracks_manager import DisabledTracksManager

    gestionnaire = DisabledTracksManager()
    return {
        tid
        for nom in {t["artiste"] for t in pistes}
        for tid in gestionnaire.load_disabled_tracks(nom)
    }


def hors_du_disque(
    c, pistes, desactivees: set[int] = frozenset(), chemin_brut: Path | None = None
) -> list[Cas]:
    """Une fiche liée à une parution dont la liste Deezer (brut) ne la contient
    ni par ID, ni par ISRC, ni par titre, et dont la piste Deezer, lue par son
    ID, est sur une autre ÉDITION du disque : INFORMATION. Sur un AUTRE disque,
    c'est une DÉCISION (la sortir du disque ? une édition physique peut la
    contenir) : elle est au panneau « À trancher » (`revue:hors_du_disque`,
    2026-11-11), qui a l'action et retient le « non » — l'audit la compte par
    là, plus ici. Une fiche sans piste Deezer lue, ou une liste plus courte que
    la parution : indécidable, pas de cas.

    Juge : `utils.appartenance_disque` (simulé le 2026-11-09 : 29 décisions,
    19 / 19 confirmées par la liste iTunes de la parution ; cas d'origine
    « Tulum, México » sur M.A.N, 2026-11-03). Lit le brut Deezer et iTunes
    (~2 s) : base entière seulement."""
    from src.persistence import brut
    from src.utils import appartenance_disque as ad

    cat = ad.CatalogueDuBrut(brut.chemin_lu(chemin_brut))
    jugees = [t for t in pistes if t["id"] not in desactivees]
    cas = []
    for x in ad.liens_hors_liste(c, cat, jugees):
        if x["verdict"] != ad.AUTRE_EDITION:
            continue  # `ad.HORS_DU_DISQUE` : la décision est au panneau
        nature, quoi = INFORMATION, "elle est sur une autre édition du disque"
        f = x["fiche"]
        cas.append(
            Cas(
                "hors_du_disque",
                f["artiste"],
                [f["id"]],
                f"{_lib(f)} sur r{x['release_id']} « {x['parution']} » : absente de sa liste "
                f"Deezer ({x['pistes_deezer']} pistes), {quoi}",
                nature,
            )
        )
    return cas


def dates_anciennes(c, pistes) -> list[Cas]:
    """Une date de sortie avant 1950 (2026-11-09) : juste pour une œuvre
    ancienne reprise (« Lacrimosa », 1792), douteuse ailleurs (« Suicide (dont
    wanna die anymore) », 1861, chez Kanye West). Le verdict rend irrecevable
    une année < 1000 (`reconcile`) ; cette famille montre ce qui reste, avec les
    sources qui la donnent. Rien à trancher par l'audit : `INFORMATION`."""
    anciennes = {}
    for t in pistes:
        m = _ANNEE.match(str(t["release_date"] or ""))
        if m and int(m.group(1)) < ANNEE_ANCIENNE:
            anciennes[t["id"]] = t
    if not anciennes:
        return []
    sources = collections.defaultdict(list)
    for r in c.execute(
        "SELECT track_id, source, value FROM observations WHERE field = 'release_date' "
        "ORDER BY track_id, source"
    ):
        if r["track_id"] in anciennes:
            sources[r["track_id"]].append(f"{r['source']} {r['value']}")
    return [
        Cas(
            "date_ancienne",
            t["artiste"],
            [tid],
            f"{_lib(t)} {t['release_date']} ({', '.join(sources[tid]) or 'sans observation'})",
            INFORMATION,
        )
        for tid, t in sorted(anciennes.items())
    ]


def editions_separees(c, pistes) -> list[Cas]:
    """Deux éditions d'APPARITION d'un artiste au même nom de disque
    (`meme_disque_edition`), restées en deux projets (décision utilisateur
    2026-12-08). La page d'un membre ne voit que ses fiches de chaque édition :
    sans morceau commun, rien ne prouve le même disque, et quand le groupe est en
    base son regroupement fait foi (`projets_en_base.reunies_par_l_hote`). Sans
    hôte, la règle tranche autant en acceptation qu'en refus
    (`projets_disques.verdict_d_apparitions`, décision utilisateur 2026-12-08) :
    ne restent ici que les INDÉCIDABLES (année inconnue, ou années différentes
    avec un marqueur d'édition), chacun compté pour deux (certif d'album,
    Timeline). Ni single (titre « - Single », « (feat. »). Pour information :
    la réunion est au panneau « même projet ? »."""
    import re

    from src.utils.cert_normalize import normalize_text
    from src.utils.projets_disques import Edition, _titre_nu, verdict_d_apparitions

    artistes = {t["artist_id"]: t["artiste"] for t in pistes}
    if not artistes:
        return []
    single = re.compile(r"(- Single\s*$|\(feat\.|\[feat\.)", re.IGNORECASE)
    editions: dict[int, dict] = {}
    for r in c.execute(
        "SELECT r.id, r.artist_id, r.title, r.record_type, r.mb_live, r.projet_id, "
        "r.credited_artist_name, r.release_date, rt.track_id FROM releases r "
        "JOIN release_tracks rt ON rt.release_id = r.id "
        "WHERE r.scope = 'appearance' AND r.status = 'confirmed' AND r.projet_id IS NOT NULL"
    ):
        if r["artist_id"] not in artistes or single.search(r["title"] or ""):
            continue
        e = editions.setdefault(
            r["id"],
            {
                "aid": r["artist_id"],
                "titre": r["title"] or "",
                "rt": r["record_type"],
                "live": None if r["mb_live"] is None else bool(r["mb_live"]),
                "projet": r["projet_id"],
                "credit": r["credited_artist_name"],
                "date": str(r["release_date"])[:10] if r["release_date"] else None,
                "pistes": set(),
            },
        )
        e["pistes"].add(r["track_id"])
    # Par artiste et par premier mot du nom sans parenthèse (« Stankonia (25th
    # Anniversary) » se normalise en « stankonia25th … ») : on ne compare que des voisins.
    paquets: dict[tuple, list[int]] = collections.defaultdict(list)
    for rid, e in editions.items():
        mots = _titre_nu(e["titre"]).split()
        if mots:
            paquets[(e["aid"], mots[0])].append(rid)

    def edition(rid):
        e = editions[rid]
        return Edition(rid, e["titre"], e["rt"], None, e["live"], e["date"], frozenset(e["pistes"]))

    # L'hôte en base : le crédit de l'édition, à défaut l'artiste de l'album
    # Genius le plus fréquent de ses fiches (`projets_en_base._hotes_des_apparitions`).
    noms = {normalize_text(n): aid for aid, n in c.execute("SELECT id, name FROM artists") if n}
    album_artist: dict[int, collections.Counter] = collections.defaultdict(collections.Counter)
    for r in c.execute(
        "SELECT rt.release_id, o.value FROM release_tracks rt "
        "JOIN releases r ON r.id = rt.release_id "
        "JOIN observations o ON o.track_id = rt.track_id AND o.field = 'album_artist' "
        "WHERE r.scope = 'appearance' AND r.projet_id IS NOT NULL"
    ):
        if r[0] in editions and r[1]:
            album_artist[r[0]][r[1]] += 1

    def hote_en_base(rid) -> bool:
        e = editions[rid]
        for nom in (e["credit"], *(n for n, _ in album_artist[rid].most_common(1))):
            if nom and noms.get(normalize_text(nom)) not in (None, e["aid"]):
                return True
        return False

    cas = []
    for (aid, _), rids in sorted(paquets.items()):
        vus = set()
        for i, a in enumerate(sorted(rids)):
            for b in sorted(rids)[i + 1 :]:
                ea, eb = editions[a], editions[b]
                cle = frozenset((ea["projet"], eb["projet"]))
                if ea["projet"] == eb["projet"] or cle in vus:
                    continue
                verdict = verdict_d_apparitions(
                    edition(a),
                    edition(b),
                    ea["credit"],
                    eb["credit"],
                    hote_en_base=hote_en_base(a) or hote_en_base(b),
                )
                if verdict is not None:
                    continue
                vus.add(cle)
                credit = ea["credit"] or eb["credit"] or "crédit inconnu"
                cas.append(
                    Cas(
                        "editions_separees",
                        artistes[aid],
                        sorted(ea["pistes"] | eb["pistes"])[:10],
                        f"« {ea['titre']} » (#{a}) et « {eb['titre']} » (#{b}), disque de "
                        f"{credit} : deux projets",
                        INFORMATION,
                    )
                )
    return cas


def ecarts_de_schema(db_path) -> list[Cas]:
    from src.persistence.bootstrap import ecarts_au_schema

    return [Cas("schema", "—", [], e) for e in ecarts_au_schema(str(db_path))]


# ── Le panneau « À trancher » (chantier B, lot 3) ──────────────────────────────


def familles_revue() -> dict[str, str]:
    """Une famille par détecteur du panneau : l'audit compte ce que le panneau
    MONTRE (hors « ✓ Normal »). En fin de run, une hausse veut dire « ce run a
    créé des cas à trancher »."""
    from src.services import revue

    return {f"revue:{d.code}": f"panneau — {d.libelle}" for d in revue.tous_les_detecteurs()}


def toutes_les_familles() -> dict[str, str]:
    return {**FAMILLES, **familles_revue()}


def a_trancher(
    dm, noms: list[str], lues: dict[str, set[int]] | None = None, *, fil=None
) -> list[Cas]:
    """Les cas ACTIFS du panneau pour chaque artiste — sa discographie RÉUNIE
    (la sienne + groupes + part dans ses collectifs), exactement ce que la
    fenêtre ouvre. Zéro réseau, zéro écriture (`revue.analyser`). Un cas tranché
    « indécidable » (`VERDICT_INDECIDABLE`) reste compté, parmi les indécidables :
    hors critère, mais visible (décision utilisateur 2026-10-31).

    Un cas que le correcteur trancherait à son prochain passage — détecteur
    formel ou règle VALIDÉE et branchée (`revue_auto.a_corriger`) — n'est pas
    une décision humaine : « à faire par un run » (`RUN`), hors critère
    (2026-11-10 : traductions laissées par des lots au code figé d'avant leur
    règle). Les règles se jugent sur la MÊME analyse, en rejeu du brut (les
    lecteurs d'embed n'atteignent jamais le réseau)."""
    from src.persistence import brut
    from src.services import revue, revue_auto
    from src.utils.revue_repository import VERDICT_INDECIDABLE

    def _cas(artiste, c, nature):
        return Cas(
            f"revue:{c.detecteur}",
            artiste.name,
            [c.track_id] if c.track_id else [],
            f"{c.morceau} — {c.motif}",
            nature,
        )

    cas = []
    vus: set[tuple[str, str]] = set()

    def _deja_compte(c) -> bool:
        """Le même cas d'une FICHE, déjà compté chez un autre artiste : la
        discographie réunie le montre chez l'artiste, son groupe et ses lignes
        sœurs, et un verdict y vaut partout (même clé). Un cas d'artiste et une
        certif (jugée par ligne) restent comptés chez chacun."""
        if not c.cle or c.cle.startswith("artiste|") or c.detecteur.startswith("certif"):
            return False
        if (c.detecteur, c.cle) in vus:
            return True
        vus.add((c.detecteur, c.cle))
        return False

    def _panneau(artiste) -> list[Cas]:
        """Les cas du panneau d'UN artiste (ceux qu'un autre a déjà comptés exclus)."""
        artiste.tracks = dm.discographie_reunie(artiste)
        ctx = revue.charger_contexte(dm, artiste)
        analyse = revue.analyser(dm, artiste, ctx)
        with brut.rejeu():
            par_le_correcteur = {
                (c.detecteur, c.cle)
                for c, _ in revue_auto.a_corriger(
                    dm, artiste, analyse, ctx, {t.id: t for t in artiste.tracks}
                )
            }
        sortie = [
            _cas(
                artiste,
                c,
                (
                    RUN
                    if c.nature in NATURES_DU_CRITERE and (c.detecteur, c.cle) in par_le_correcteur
                    else c.nature
                ),
            )
            for c in analyse.actifs
            if not _deja_compte(c)
        ]
        verdicts = dm.verdicts_revue(artiste.id)
        sortie += [
            _cas(artiste, c, INDECIDABLE)
            for c in analyse.masques
            if verdicts.get((c.detecteur, c.cle), {}).get("verdict") == VERDICT_INDECIDABLE
            and not _deja_compte(c)
        ]
        return sortie

    def _etape(nom) -> dict:
        """Une étape de `fil` : les cas de l'artiste, les fiches que sa fenêtre
        lit, et les cas de fiche qu'il a comptés le premier (`vus`)."""
        artiste = dm.get_artist_by_name(nom)
        if artiste is None:
            return {"cas": [], "lues": None, "vus": []}
        avant = set(vus)
        sortie = _panneau(artiste)
        return {
            "cas": [asdict(c) for c in sortie],
            "lues": sorted(t.id for t in artiste.tracks),
            "vus": sorted(vus - avant),
        }

    def _depuis(donnees) -> dict:
        vus.update(tuple(v) for v in donnees["vus"])
        return donnees

    for i, nom in enumerate(noms, 1):
        if fil is None:
            donnees = _etape(nom)
        else:
            donnees = fil.etape(
                f"panneau {i}/{len(noms)} : {nom}",
                lambda nom=nom: _etape(nom),
                vers=lambda d: d,
                depuis=_depuis,
            )
        if donnees["lues"] is None:
            continue
        if lues is not None:  # ce que cette fenêtre lit (`ids_partages_entre_artistes`)
            lues[nom] = set(donnees["lues"])
        cas += [Cas(**d) for d in donnees["cas"]]
    return cas


#: Les familles jugées PAR LIGNE (artiste, page) : une certif vaut par ligne
#: (`verdicts_revue`), la participation dépend de l'artiste, un invariant dit
#: un défaut d'écriture de CETTE ligne. Les autres jugent l'enregistrement.
FAMILLES_PAR_LIGNE = ("fiche_sans_participation",)


def _par_ligne(famille: str) -> bool:
    return famille.startswith("certif") or famille in FAMILLES_PAR_LIGNE or famille in INVARIANTS


def un_cas_par_enregistrement(cas: list[Cas], pistes) -> list[Cas]:
    """Le même cas d'une famille de l'audit chez deux LIGNES SŒURS (même page
    Genius, une ligne par artiste crédité) ne compte qu'une fois, comme les cas
    du panneau (`a_trancher`) : « Le vent souffle sur le temps » chez Furax
    Barbarossa et chez Scylla, « 93 Empire » chez Kalash Criminel et chez
    Sofiane (2026-11-10). Clé : la famille, la nature et l'ensemble des pages
    (l'ID de la fiche pour une fiche sans page). Le premier cas reste ; deux
    cas des MÊMES fiches (deux sources en échec sur une fiche) en sont deux."""
    page = {t["id"]: t["genius_id"] for t in pistes}
    premier: dict[tuple, frozenset] = {}
    gardes = []
    for x in cas:
        if not _par_ligne(x.famille) and x.pistes:
            cle = (
                x.famille,
                x.nature,
                frozenset(f"g{page[p]}" if page.get(p) else f"t{p}" for p in x.pistes),
            )
            fiches = frozenset(x.pistes)
            if premier.setdefault(cle, fiches) != fiches:
                continue
        gardes.append(x)
    return gardes


#: Les détecteurs du panneau qui jugent le MÊME problème qu'une famille de
#: l'audit : un doublon de pages, un ID ou un texte partagés.
_DOUBLONS = frozenset({"doublon", "page_et_plateforme", "meme_place", "meme_enregistrement"})
MEMES_SUJETS: dict[str, frozenset[str]] = {
    "id_partage": _DOUBLONS
    | {"id_catalogue_partage", "id_spotify_partage", "kworb_doublon", "compteur_partage"},
    "lrc_version": frozenset({"lrc_autre_fiche", "lrc_original", "paroles_autre_fiche"}),
    "lrc_emprunte": _DOUBLONS | {"lrc_autre_fiche", "lrc_original", "paroles_autre_fiche"},
    "paroles_identiques": _DOUBLONS | {"paroles_autre_fiche"},
    "streams_double": _DOUBLONS
    | {"compteur_partage", "kworb_doublon", "id_spotify_partage", "id_catalogue_partage"},
}


#: Les cas « pour information » qu'une règle a déjà jugés JUSTES : l'audit ne
#: les montre plus (décision utilisateur 2026-11-14 : la section information
#: devenait un fourre-tout illisible, 1 541 cas pour 10 erreurs). Leurs erreurs
#: et décisions restent ; les fonctions des familles gardent leur verdict
#: (tests, `--detail`), seul l'assemblage les écarte.
INFORMATIONS_JUSTES = {
    "soeur_non_reliee": "piste d'un autre sur son disque ; sa page ne crédite pas l'artiste",
    "fiche_sans_participation": "morceau d'un autre, déjà hors des totaux",
    "revue:sans_info": "page vide avec un signe de vie (la fin de cycle désactive les autres)",
    "meme_enregistrement": "version non nommée ; la fusion est au panneau ♊",
    "hors_du_disque": "autre édition du même disque ; la sortie est au panneau 💿",
    "certif_plus_long": "certif admise par le juge de la pose",
    "certif_autre": "certif admise par le juge de la pose",
    "lien_jamais_mesure": "vidéo hors catalogue (interview, message)",
    "paroles_identiques": "version nommée, ou déjà au panneau",
    "streams_double": "égalité de hasard, deux morceaux, ou déjà au panneau",
    "id_partage": "déjà montré par le panneau",
    "credit_graphie": "graphies fondues par le studio au même juge (`cles_fondues`)",
}


def sans_informations_justes(cas: list[Cas]) -> list[Cas]:
    """PUR. Retire les cas `INFORMATION` des familles de `INFORMATIONS_JUSTES`."""
    return [c for c in cas if not (c.nature == INFORMATION and c.famille in INFORMATIONS_JUSTES)]


def montres_par_le_panneau(cas: list[Cas]) -> list[Cas]:
    """Une ERREUR de l'audit dont une fiche porte déjà un cas du panneau (au
    critère) sur le même sujet (`MEMES_SUJETS`) n'est pas comptée deux fois :
    elle passe en information, le panneau la montre (« Tigini (Remix) » :
    `id_partage` et `revue:id_catalogue_partage` ; « LOUIE BAGS (The Game
    Reference) » : `lrc_version` et `revue:lrc_autre_fiche` — 2026-11-10,
    3 erreurs sur 16). Même principe que `ids_partages`, qui laisse au panneau
    les ID partagés entre pages Genius."""
    panneau: dict[int, set[str]] = collections.defaultdict(set)
    for x in cas:
        if x.famille.startswith("revue:") and x.nature in NATURES_DU_CRITERE:
            for p in x.pistes:
                panneau[p].add(x.famille.removeprefix("revue:"))
    for x in cas:
        sujets = MEMES_SUJETS.get(x.famille)
        if x.nature != ERREUR or not sujets:
            continue
        vus = sorted({d for p in x.pistes for d in panneau.get(p, ()) if d in sujets})
        if vus:
            x.nature = INFORMATION
            x.libelle += " — montré par le panneau (" + ", ".join(vus) + ")"
    return cas


# ── Orchestration ───────────────────────────────────────────────────────────


def auditer(
    dm,
    noms: list[str] | None = None,
    *,
    persistance: bool = True,
    revue: bool = True,
    masquer_justes: bool = True,
    partiel: Path | None = None,
) -> Audit:
    """L'audit de `noms` (toute la base si None). `persistance` ajoute les
    invariants (le passage à blanc de `rematerialiser` coûte ~36 s sur toute
    la base, une fraction de seconde par artiste) ; `revue`, les cas du panneau
    « À trancher ». Orphelins et schéma ne portent sur aucun artiste :
    seulement sur un audit de toute la base.

    Chaque étape dit sa durée ; avec `partiel` (un fichier), elle y garde son
    résultat, et une relance au même périmètre reprend où l'audit s'était
    arrêté (`audit_au_fil`, 2026-12-08)."""
    from src.services.audit_au_fil import FilDAudit

    fil = FilDAudit(
        partiel,
        dm.db_path,
        {
            "noms": sorted(noms) if noms else None,
            "persistance": persistance,
            "revue": revue,
            "masquer_justes": masquer_justes,
        },
    )
    etape = fil.etape
    try:
        with closing(_connexion(dm.db_path)) as c:
            artistes = None
            if noms:
                lignes = c.execute(
                    f"SELECT id, name FROM artists WHERE name IN ({','.join('?' * len(noms))})",
                    noms,
                ).fetchall()
                inconnus = set(noms) - {r["name"] for r in lignes}
                if inconnus:
                    raise ValueError(
                        f"Artiste(s) absent(s) de la base : {', '.join(sorted(inconnus))}"
                    )
                artistes = [r["id"] for r in lignes]
            pistes = _pistes(c, artistes)
            par = _par_artiste(pistes)
            audit = Audit(
                date=datetime.now().isoformat(timespec="seconds"),
                perimetre=", ".join(noms) if noms else "base entière",
            )
            durees_id = durees_par_identifiant(c, {t["id"] for t in pistes} if artistes else None)
            audit.cas += etape("doublon_equivalent", lambda: doublons_equivalents(par))
            audit.cas += etape("id_partage", lambda: ids_partages(par, durees_id))
            audit.cas += etape("lrc", lambda: lrc(par))
            audit.cas += etape("paroles_identiques", lambda: paroles_identiques(par, durees_id))
            audit.cas += etape(
                "meme_enregistrement",
                lambda: meme_enregistrement(
                    c, pistes, durees_id, audit.cas, pages_desactivees(pistes)
                ),
            )
            audit.cas += etape("instrumentaux", lambda: instrumentaux(pistes))
            audit.cas += etape("durees", lambda: durees(c, pistes))
            audit.cas += etape("certifs", lambda: certifs(pistes))
            audit.cas += etape(
                "certif_non_reliee",
                lambda: certifs_non_reliees(c, pistes, magasin_des_certifs()),
            )
            audit.cas += etape("streams", lambda: streams(c, par))
            audit.cas += etape("echecs", lambda: echecs(c, pistes, pages_desactivees(pistes)))
            audit.cas += etape("heritage_sans_source", lambda: heritage_sans_source(c, pistes))
            if not masquer_justes:
                # Que de l'information, écartée par `sans_informations_justes` :
                # 50 s de calcul jetées à chaque audit (B7, 2026-12-22).
                audit.cas += etape("credit_graphie", lambda: credit_graphie(c, pistes))
            audit.cas += etape("credit_d_un_homonyme", lambda: credits_d_un_homonyme(c, pistes))
            audit.cas += etape("studio_sur_live", lambda: studio_sur_live(c, pistes))
            audit.cas += etape("singles_fondus", lambda: singles_fondus(c, pistes))

            def _disques_homonymes():
                credite_un_profil_connu, embed_lu = juge_des_ids_spotify(c)
                return disques_homonymes(
                    pistes,
                    credite_un_profil_connu,
                    parutions_deezer_des_fiches(c),
                    disques_acceptes_de(c),
                    embed_lu,
                )

            audit.cas += etape("disque_homonyme", _disques_homonymes)
            audit.cas += etape("disque_en_bloc", lambda: disques_en_bloc(c, pistes))
            audit.cas += etape("projets_divergents", lambda: projets_divergents(c, pistes))
            audit.cas += etape("date_d_album", lambda: dates_d_album(c, pistes))
            audit.cas += etape(
                "colonne_sans_provenance", lambda: colonnes_sans_provenance(c, pistes)
            )
            audit.cas += etape(
                "id_spotify_sans_compteur", lambda: ids_spotify_sans_compteur(c, pistes)
            )
            audit.cas += etape(
                "fiche_sans_participation", lambda: fiches_sans_participation(c, pistes)
            )
            audit.cas += etape("lien_jamais_mesure", lambda: liens_jamais_mesures(c, pistes))
            audit.cas += etape(
                "video_morte_sans_preuve", lambda: videos_mortes_sans_preuve(c, pistes)
            )
            audit.cas += etape("date_ancienne", lambda: dates_anciennes(c, pistes))
            audit.cas += etape("editions_separees", lambda: editions_separees(c, pistes))
            if not noms:
                # Tout le brut Genius (~6 s) : base entière seulement.
                audit.cas += etape("pochette_photo", lambda: pochettes_photo(c, pistes))
            # Le brut Deezer et iTunes (~2 s) : ~10 s sur la base, ~2,5 s par artiste.
            audit.cas += etape(
                "hors_du_disque", lambda: hors_du_disque(c, pistes, pages_desactivees(pistes))
            )
            audit.couverture_durees = etape(
                "couverture_des_durees",
                lambda: couverture_des_durees(c, pistes),
                vers=dict,
                depuis=dict,
            )
            if persistance:
                audit.cas += etape("soeurs_divergentes", lambda: soeurs_divergentes(c, pistes))
                audit.cas += etape("refus_vivant", lambda: refus_vivants(c, pistes))
                audit.cas += etape(
                    "isrc_d_une_autre_fiche", lambda: isrc_d_une_autre_fiche(c, pistes)
                )
                audit.cas += etape(
                    "spotify_principal", lambda: ids_spotify_principaux_desalignes(c, pistes)
                )
                audit.cas += etape("credit_doublon", lambda: credits_en_double(c, pistes))
                audit.cas += etape("credit_sans_personne", lambda: credits_sans_personne(c, pistes))
                audit.cas += etape(
                    "credit_libelle_dans_le_nom", lambda: credits_libelle_dans_le_nom(c, pistes)
                )
                audit.cas += etape("tete_fabriquee", lambda: tetes_fabriquees(c, pistes))
                # Le dossier des photos de personnes (~1 min) : base entière seule.
                audit.cas += etape(
                    "photo_par_defaut",
                    lambda: photos_par_defaut(c, artistes, dossier_entier=not noms),
                )
                if not noms:
                    audit.cas += etape("orphelin", lambda: orphelins(c))
            audit.cas = un_cas_par_enregistrement(audit.cas, pistes)
            audit.cas = tranches_indecidables(audit.cas, pistes, cas_indecidables_de(c))
        if persistance:
            audit.cas += etape("colonne_verdict", lambda: colonnes_verdict(dm, pistes))
            if not noms:
                audit.cas += etape("schema", lambda: ecarts_de_schema(dm.db_path))
        # Entre artistes : seulement sur la base entière (un audit par artiste ne
        # lit pas les fiches des autres). Les paires qu'une même fenêtre du panneau
        # lit sont les siennes : `a_trancher` note ce que chaque fenêtre lit.
        lues: dict[str, set[int]] | None = None if noms else {}
        if revue:
            audit.cas += a_trancher(dm, noms or dm.get_artist_names(), lues, fil=fil)
        if not noms:
            if not revue:
                lues = fiches_lues_par_le_panneau(dm, dm.get_artist_names())
            audit.cas += un_cas_par_enregistrement(
                ids_partages_entre_artistes(pistes, list(lues.values())), pistes
            )
        if revue:
            audit.cas = montres_par_le_panneau(audit.cas)
        if masquer_justes:
            audit.cas = sans_informations_justes(audit.cas)
    finally:
        fil.fermer()
    fil.terminer()
    return audit


def en_hausse(audit: Audit, reference: dict | None) -> dict[str, tuple[int, int]]:
    """Les familles qui MONTENT par rapport à `reference` (un `vers_dict`) :
    `{famille: (avant, après)}`. Sans référence, rien ne monte — un premier
    audit n'a rien à quoi se comparer, sauf les INVARIANTS dont la cible est
    zéro : non nuls, ils « montent » toujours.

    Seuls comptent les cas du CRITÈRE (erreurs et décisions) : un run qui
    ajoute des crédits 🎫 à relire ou des vidéos déjà exclues des totaux n'a
    rien dégradé. Une référence d'avant les natures n'a que `compte` (tous les
    cas) : la comparaison ne peut qu'y être plus indulgente, une fois."""
    compte = audit.compte_critere()
    if reference is None:
        return {f: (0, compte[f]) for f in INVARIANTS if compte.get(f)}
    avant = reference.get("compte_critere", reference.get("compte", {}))
    # Une famille monte aussi quand elle porte un cas NOUVEAU à compte égal : un
    # cas réparé et un cas créé dans le même run ne se compensent pas (2026-11-09).
    avec_nouveau = {c.famille for c in cas_nouveaux(audit, reference)}
    return {
        f: (avant.get(f, 0), compte.get(f, 0))
        for f in toutes_les_familles()
        if compte.get(f, 0) > avant.get(f, 0) or f in avec_nouveau
    }


def identite_du_cas(cas) -> tuple:
    """Ce qui désigne un cas d'un audit à l'autre (objet, ou dict d'un
    `vers_dict`) : sa famille et ses fiches ; sans fiche, son libellé. Le libellé
    d'un cas de fiche porte des valeurs qui bougent (durées, compteurs) : hors de
    l'identité. Limite : un cas remplacé par un autre de la même famille sur la
    MÊME fiche ne se voit qu'au compte."""
    if isinstance(cas, dict):
        famille, pistes, libelle = cas["famille"], cas.get("pistes"), cas.get("libelle")
    else:
        famille, pistes, libelle = cas.famille, cas.pistes, cas.libelle
    return (famille, tuple(sorted(pistes))) if pistes else (famille, libelle or "")


def cas_nouveaux(audit: Audit, reference: dict | None) -> list[Cas]:
    """Les cas du CRITÈRE de `audit` que `reference` ne portait pas. Une
    référence sans sa liste de cas ne permet pas de le dire : aucun."""
    anciens = (reference or {}).get("cas")
    if anciens is None:
        return []
    connus = {identite_du_cas(c) for c in anciens if c.get("nature") in (None, *NATURES_DU_CRITERE)}
    return [
        c for c in audit.cas if c.nature in NATURES_DU_CRITERE and identite_du_cas(c) not in connus
    ]


def _par_nature_et_famille(cas) -> dict[str, collections.Counter]:
    """`{nature: Counter(famille)}` d'une liste de cas (objets, ou dicts d'un
    `vers_dict`). Un cas d'une référence d'avant les natures n'en a pas : une
    famille de l'audit est une erreur, un cas du panneau une décision."""
    sortie = {nature: collections.Counter() for nature in NATURES}
    for c in cas:
        famille = c["famille"] if isinstance(c, dict) else c.famille
        nature = c.get("nature") if isinstance(c, dict) else c.nature
        if nature is None:
            nature = DECISION if famille.startswith("revue:") else ERREUR
        sortie[nature][famille] += 1
    return sortie


def tableau(audit: Audit, reference: dict | None = None) -> str:
    """Les erreurs de l'audit, puis les cas du panneau en trois blocs —
    décisions, à faire par un run, pour information — et le CRITÈRE de fin du
    gel (erreurs + décisions)."""
    par = _par_nature_et_famille(audit.cas)
    ref_par = _par_nature_et_famille((reference or {}).get("cas", []))
    lignes = [f"Audit des données — {audit.perimetre} — {audit.date}"]
    if reference:
        lignes.append(f"comparé à : {reference.get('perimetre')} — {reference.get('date')}")
    revue = familles_revue()

    def ligne(n: int, avant: int, code: str, libelle: str) -> str:
        delta = ""
        if reference:
            d = n - avant
            delta = f"  ({'+' if d > 0 else ''}{d})" if d else "  (=)"
        return f"{n:6}{delta:10}  {code:28} {libelle}"

    lignes.append(f"\n── erreurs : suspicions et invariants ({sum(par[ERREUR].values())}) ──")
    for code, libelle in FAMILLES.items():
        if code not in FAMILLES_DECISION and code not in FAMILLES_HORS_CRITERE:
            lignes.append(ligne(par[ERREUR][code], ref_par[ERREUR][code], code, libelle))
    indecis = par[INDECIDABLE]
    lignes.append(f"\n── {NATURES[INDECIDABLE]} ({sum(indecis.values())}) ──")
    for code in sorted(set(indecis) | set(ref_par[INDECIDABLE])):
        libelle = FAMILLES.get(code) or revue.get(code, code)  # cas du panneau tranchés
        lignes.append(ligne(indecis[code], ref_par[INDECIDABLE][code], code, libelle))
    for nature in (DECISION, RUN, INFORMATION):
        lignes.append(f"\n── panneau : {NATURES[nature]} ({sum(par[nature].values())}) ──")
        # Une famille de l'audit a aussi des cas hors des erreurs : les familles
        # hors critère, une certif que le juge admet (pour information).
        for code, libelle in {**FAMILLES, **revue}.items():
            n, avant = par[nature][code], ref_par[nature][code]
            if n or avant:  # ~45 détecteurs : seuls ceux qui ont des cas s'affichent
                lignes.append(ligne(n, avant, code, libelle))
    detail_natures = " · ".join(
        f"{NATURES[nature]} {n}" for nature, n in audit.par_nature().items()
    )
    lignes.append(f"\n{len(audit.cas)} cas au total — {detail_natures}")
    critere = f"CRITÈRE de fin du gel (erreurs + décisions) : {audit.critere()}"
    if reference and "critere" in reference:
        critere += f" (avant : {reference['critere']})"
    lignes.append(critere)
    couverture = _ligne_de_couverture(audit.couverture_durees)
    if couverture:
        lignes.append(couverture)
    return "\n".join(lignes)


def detail(audit: Audit, familles) -> str:
    """Les cas des `familles` (« all » = toutes), triés par artiste."""
    familles = set(familles or ())
    toutes = toutes_les_familles()
    sortie = []
    for code in toutes:
        if "all" not in familles and code not in familles:
            continue
        liste = [cas for cas in audit.cas if cas.famille == code]
        if liste:
            sortie.append(f"\n── {code} ({len(liste)}) — {toutes[code]}")
            for cas in sorted(liste, key=lambda x: (x.artiste, x.libelle)):
                sortie.append(f"  [{cas.artiste}] {cas.libelle}")
    return "\n".join(sortie)


# ── Référence par artiste (fin de run CLI) ────────────────────────────────────


def _dossier_references() -> Path:
    from src.config import DATA_PATH

    return Path(DATA_PATH) / "diagnostics" / "audit_par_artiste"


def chemin_reference(artist_id: int, dossier: Path | None = None) -> Path:
    return (dossier or _dossier_references()) / f"artiste_{artist_id}.json"


def lire_reference(artist_id: int, dossier: Path | None = None) -> dict | None:
    chemin = chemin_reference(artist_id, dossier)
    try:
        return json.loads(chemin.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def ecrire_reference(audit: Audit, artist_id: int, dossier: Path | None = None) -> Path:
    from src.utils.fichiers_json import ecrire_atomique

    chemin = chemin_reference(artist_id, dossier)
    chemin.parent.mkdir(parents=True, exist_ok=True)
    ecrire_atomique(chemin, audit.vers_dict(), indent=1)
    return chemin


def apres_run(dm, artiste, dossier: Path | None = None) -> tuple[Audit, dict, bool]:
    """L'audit de fin de run d'un artiste : comparé au précédent du même
    artiste, puis il le REMPLACE (la référence suit la base, un même défaut ne
    crie qu'une fois). Rend (audit, familles en hausse, une référence
    existait) — sans référence, la « hausse » n'est que la liste des
    invariants non nuls, pas la preuve que CE run a dégradé la base."""
    reference = lire_reference(artiste.id, dossier)
    audit = auditer(dm, [artiste.name])
    hausse = en_hausse(audit, reference)
    audit.nouveaux = cas_nouveaux(audit, reference)
    audit.indecidables_avant = indecidables_de(reference)
    if hausse and reference is not None:
        _noter_hausse(audit, hausse, dossier)
    ecrire_reference(audit, artiste.id, dossier)
    return audit, hausse, reference is not None


def _noter_hausse(audit: Audit, hausse: dict, dossier: Path | None = None) -> None:
    """Une ligne par hausse dans `hausses.jsonl`, à côté des références : la
    référence est remplacée à chaque run et un lot ne garde qu'un « code 4 » —
    sans cette trace, une dégradation de nuit ne se lisait qu'une fois."""
    chemin = (dossier or _dossier_references()) / "hausses.jsonl"
    chemin.parent.mkdir(parents=True, exist_ok=True)
    ligne = {
        "date": audit.date,
        "artiste": audit.perimetre,
        "hausse": {f: list(v) for f, v in hausse.items()},
        "nouveaux": [asdict(c) for c in audit.nouveaux],
    }
    with chemin.open("a", encoding="utf-8") as f:
        f.write(json.dumps(ligne, ensure_ascii=False) + "\n")


def resume_fin_de_run(audit: Audit, hausse: dict, avait_reference: bool) -> str:
    """Le texte unique du bilan d'audit (CLI ; la GUI pourra le reprendre)."""
    compte = audit.compte()
    lignes = [
        f"{len(audit.cas)} cas ({audit.perimetre}), dont {audit.critere()} au critère "
        "(erreurs + décisions)"
    ]
    invariants = {f: compte[f] for f in INVARIANTS if compte.get(f)}
    if invariants:
        lignes.append(
            "Invariants non nuls (cible 0) : "
            + ", ".join(f"{f} {n}" for f, n in invariants.items())
        )
    if not avait_reference:
        lignes.append("Premier audit de cet artiste : il sert de référence au prochain run.")
    elif not hausse:
        lignes.append("✔ Aucune famille en hausse depuis le run précédent.")
    else:
        lignes.append("⚠ EN HAUSSE depuis le run précédent :")
        for famille, (avant, apres) in hausse.items():
            nouveaux = [c for c in audit.nouveaux if c.famille == famille]
            suffixe = f" ({len(nouveaux)} nouveau(x))" if nouveaux and apres <= avant else ""
            lignes.append(f"   {famille} : {avant} → {apres}{suffixe}")
            for cas in (nouveaux or [c for c in audit.cas if c.famille == famille])[:5]:
                lignes.append(f"      • {cas.libelle}")
    indecidables = audit.par_nature()[INDECIDABLE]
    avant = audit.indecidables_avant
    if avait_reference and avant is not None and indecidables > avant:
        # Hors critère : ni `en_hausse`, ni le code de sortie — mais rien ne
        # les plafonnait (31 le 2026-10-31, 55 le 2026-11-09).
        lignes.append(
            f"⚠ Indécidables en hausse : {avant} → {indecidables} (hors critère, à regarder)"
        )
    return "\n".join(lignes)


def indecidables_de(reference: dict | None) -> int | None:
    """Le nombre d'indécidables d'un audit enregistré (`vers_dict`), None sans
    référence ; une référence d'avant les natures n'en a aucun."""
    if reference is None:
        return None
    par_nature = reference.get("par_nature")
    if par_nature is not None:
        return par_nature.get(INDECIDABLE, 0)
    return sum(1 for c in reference.get("cas", []) if c.get("nature") == INDECIDABLE)
