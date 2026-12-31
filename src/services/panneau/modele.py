"""Le modèle du panneau : le cas et ses natures, le détecteur, le contexte lu une
fois à l'ouverture, ce que rend une règle (`Arbitrage`), et les seuils communs.

Ne dépend d'aucune famille : tout le reste du paquet en dépend.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from src.utils.seuils_durees import AUTRE_VERSION_S, MEME_FICHIER_S

#: Sources qui ne mesurent rien (reprise, héritage, saisie) : hors des votes.
_SOURCES_NON_MESUREES = frozenset({"legacy", "heritage", "manual"})


#: Ce qu'un cas DEMANDE (2026-10-19, mesure de la file : 1 464 cas, dont 601
#: crédits 🎫 et 143 vidéos 🎬 déjà sans effet). Seules les DÉCISIONS attendent
#: un humain ; le critère de fin du gel (AUDIT §7) ne compte qu'elles, avec les
#: erreurs de l'audit. Les deux autres natures restent affichées et comptées,
#: à part.
DECISION = "decision"


#: Un run le tranchera (une donnée encore à lire), pas un humain.
RUN = "run"


#: Déjà neutralisé : le cas ne change aucune donnée comptée (des vues exclues
#: des totaux, une ligne Kworb rattachée à rien).
INFORMATION = "information"


NATURES = {DECISION: "à trancher", RUN: "à faire par un run", INFORMATION: "pour information"}


@dataclass(frozen=True)
class Cas:
    detecteur: str
    track_id: int | None
    morceau: str
    motif: str
    impact: int = 0
    preuves: dict = field(default_factory=dict, hash=False, compare=False)
    #: Identité STABLE du cas : la fiche (sa page Genius, sinon son id) + une
    #: EMPREINTE de ses preuves. Un verdict la mémorise ; de nouvelles preuves
    #: (un autre BPM, une autre vidéo) font une autre clé, donc le cas revient.
    cle: str = ""
    #: `DECISION`, `RUN` ou `INFORMATION` — hors de la clé : changer la nature
    #: d'un détecteur ne fait revenir aucun cas déjà tranché.
    nature: str = field(default=DECISION, compare=False)


@dataclass(frozen=True)
class Detecteur:
    code: str
    libelle: str
    icone: str
    #: `(fiche, contexte) -> (motif, preuves) | None` ; `preuves["impact"]`
    #: remplace l'impact de la fiche (ex. les vues de la vidéo en cause).
    juger: Callable
    #: La preuve est FORMELLE : le cas se corrige sans attendre l'utilisateur
    #: (`services/revue_auto`, journalisé et rétablissable).
    formel: bool = False
    #: Nature des cas (`DECISION`, `RUN`, `INFORMATION`) ; `nature_du_cas`,
    #: `(fiche, preuves, contexte) -> nature`, la décide cas par cas.
    nature: str = DECISION
    nature_du_cas: Callable | None = None


@dataclass(frozen=True)
class DetecteurArtiste:
    code: str
    libelle: str
    icone: str
    #: `contexte -> [(libellé, motif, preuves)]`
    juger: Callable
    nature: str = DECISION
    #: `(preuves, contexte) -> nature`
    nature_du_cas: Callable | None = None


@dataclass
class Contexte:
    disco: list
    obs: dict = field(default_factory=dict)  # track_id -> [Observation]
    relations_proposees: list = field(default_factory=list)
    #: Divergences d'IDENTITÉ entre lignes sœurs, lues par `analyser`
    #: (`divergences_identite_soeurs`) — le détecteur reste pur.
    soeurs: list = field(default_factory=list)
    #: `{track_id: {video_id}}` que YouTube a répondu ne pas avoir, lus par
    #: `charger_contexte` quand `VIDEOS_MORTES_BRANCHEES` : le détecteur reste pur.
    videos_mortes: dict = field(default_factory=dict)
    #: Places des fiches sur leurs disques (`get_artist_positions`), lues par
    #: `analyser` : preuve d'appoint des 👯.
    positions: dict = field(default_factory=dict)
    #: ISRC des éditions par fiche (`get_artist_edition_isrcs`), lus par
    #: `analyser` : `identite_derivee` rend celles d'une autre page.
    isrc_editions: dict = field(default_factory=dict)
    #: Paires que les données disent le même enregistrement sous deux pages
    #: (`meme_enregistrement.fusions_a_decider`), lues par `charger_contexte` :
    #: le détecteur reste pur.
    fusions: dict = field(default_factory=dict)
    #: `{track_id: Track}` des fiches à la page Genius SUPPRIMÉE hors du
    #: panneau (désactivées par la règle), autre côté d'une paire « page
    #: recréée ? » de `ctx.fusions` (`pages_supprimees.paires_au_panneau`).
    pages_supprimees: dict = field(default_factory=dict)
    #: `{track_id: {suite de clé}}` : pages Genius qui remplacent peut-être la
    #: page supprimée de la fiche (`pages_supprimees.Candidate`).
    pages_candidates: dict = field(default_factory=dict)
    #: `{track_id: titre du morceau caché, ou None}` que la page Discogs du disque annonce
    #: (`caches_de_discogs`), lus par `charger_contexte` : le détecteur reste pur.
    caches_discogs: dict = field(default_factory=dict)
    #: Fiches rangées sur un disque dont la liste Deezer ne les contient pas,
    #: leur piste Deezer sur un autre disque (`appartenance_disque.a_decider`),
    #: lues par `charger_contexte` : le détecteur reste pur.
    hors_disque: dict = field(default_factory=dict)
    #: `{fiche: [candidate]}` : fiches d'AUTRES artistes dont les paroles
    #: Genius contiennent un fragment de ses textes de repli
    #: (`paroles_entre_artistes.candidates`, règle 4 du 2026-11-22), lues par
    #: `charger_contexte` : le détecteur reste pur.
    paroles_autres_artistes: dict = field(default_factory=dict)
    #: Regroupements d'éditions que les règles des projets ne tranchent pas
    #: (`projets_en_base.cas_de_projets`, e67), lus par `charger_contexte`.
    projets_a_trancher: list = field(default_factory=list)
    #: Pages « Non-Music » sans identifiant que la liste Deezer de leur album
    #: contient (`sortie_officielle.sorties_par_leur_disque`), lues par
    #: `charger_contexte` : le détecteur `annotee` reste pur.
    non_music_sortis: set = field(default_factory=set)
    #: `{nom de formation proposée: formations_genius.Nature}` — la règle de
    #: nature mesurée dans le brut (`formations_genius.mesurer_nature`), lue par
    #: `charger_contexte` : les politiques restent pures.
    natures_formations: dict = field(default_factory=dict)
    #: `{formation proposée: (ID Genius, morceaux du membre, Nature | None)}` :
    #: l'ID lu dans la liste Genius du membre, la nature mesurée avec lui
    #: (`formations_prouvees_par_genius`, R4, 2026-11-13).
    formations_prouvees: dict = field(default_factory=dict)
    #: Les écarts (`preuves["ecart"]`) des pistes Deezer « absentes » de
    #: l'artiste (`deezer_absent`, `deezer_album_absent`), lus par
    #: `charger_contexte` : la règle C des génériques y cherche le disque le
    #: plus ancien qui porte la même plage (2026-11-19).
    pistes_deezer_absentes: list = field(default_factory=list)
    #: Paires de profils Genius sous un même nom affiché que le juge ne tranche
    #: pas (`profils_genius.paires_a_trancher`, 2026-12-18), lues par
    #: `charger_contexte` : le détecteur reste pur.
    profils_a_trancher: list = field(default_factory=list)
    #: Noms sûrs de l'artiste et de ses membres confirmés (base et brut Discogs,
    #: `temoins_des_liens`), lus par `charger_contexte` quand des liens sont
    #: proposés : les règles des liens proposés restent pures (2026-11-22).
    temoins_liens: object = None
    #: `{track_id: {"correction", "detecteur", "le"}}` des fiches qu'une
    #: correction de RÈGLE a créées (`revue_corrections`, non rétablie), lues
    #: par `charger_contexte` (`fiches_creees_par_regle`) : le détecteur
    #: `creee_sans_trace` reste pur.
    creees_par_regle: dict = field(default_factory=dict)
    #: Fiches désactivées, quel qu'en soit le motif : elles ne produisent aucun
    #: cas, mais une règle ne recrée pas ce qu'elles portent (l'« Intro » parlée
    #: de *Cha-O-Ha*, écartée « Non-Music » ; 2026-12-21).
    desactivees: list = field(default_factory=list)
    #: `{ID Spotify: [(compteur, lu le)]}` du lecteur web (`lectures_web_par_id`),
    #: lus par `charger_contexte` : `compteur_partage` y cherche les compteurs
    #: égaux à l'unité (2026-12-24).
    lectures_web: dict = field(default_factory=dict)
    #: `{track_id: [lignes track_samples]}` de l'artiste (`get_artist_samples`),
    #: lus par `charger_contexte` : le détecteur `sample_type` y voit les
    #: conflits de type entre Genius et WhoSampled (e79, 2026-12-31). Le
    #: détecteur reste pur.
    samples: dict = field(default_factory=dict)
    #: Index calculés UNE fois par ouverture (un détecteur qui compare chaque
    #: fiche à toute la discographie coûtait des minutes chez Kanye).
    _memo: dict = field(default_factory=dict, repr=False)

    def memo(self, nom: str, fabrique: Callable):
        if nom not in self._memo:
            self._memo[nom] = fabrique()
        return self._memo[nom]


def contexte(tracks, obs=None, relations_proposees=None) -> Contexte:
    return Contexte(list(tracks), obs or {}, list(relations_proposees or []))


def impact(track) -> int:
    """Ce qu'une erreur sur la fiche fausserait : ses streams, toutes plateformes."""
    return (track.streams.spotify_streams or 0) + (track.streams.ytm_streams or 0)


def _mesures(ctx: Contexte, track, champ: str) -> dict[str, str]:
    """`{source: valeur}` des observations RÉELLES d'un champ."""
    return {
        o.source: str(o.value)
        for o in ctx.obs.get(track.id, [])
        if o.field == champ and o.source not in _SOURCES_NON_MESUREES and o.value is not None
    }


#: Écart au-delà duquel deux durées ne sont plus celles du même FICHIER. Plus
#: serré que le vote, où deux catalogues s'accordent à `MEME_ENREGISTREMENT_S`.
ECART_FICHIER_S = MEME_FICHIER_S


#: Écart minimal pour une action DESTRUCTIVE (retirer un ID, délier, retirer
#: SongBPM) : au-dessous, deux éditions du même enregistrement diffèrent encore
#: (6 s mesurés le 2026-09-29) — le vote dit « autre fichier », pas « autre
#: enregistrement ».
ECART_VERSION_S = AUTRE_VERSION_S


@dataclass(frozen=True)
class Arbitrage:
    #: Ce qui est tranché, en clair (« la durée Deezer est fausse : délier »).
    sens: str
    #: Le code d'action qui l'appliquerait (`revue_actions`), « normal » pour
    #: un « ✓ Normal » (aucune donnée ne change), "" si aucune n'existe encore.
    action: str
    raison: str
    #: La fiche que la règle DÉSIGNE, pour un rattachement : le correcteur la
    #: prend telle quelle au lieu de la rechercher dans un autre ordre
    #: (« Interlude 2 » rattachée à « Interlude », 2026-12-22).
    cible_id: int | None = None
    #: Le code STABLE de la sous-règle qui a tranché, écrit au journal des corrections
    #: (`annulation.regle`, B13 de la revue du 2026-12-22) : sans lui, on ne pouvait
    #: ni la compter ni la retirer sur preuve. Il survit à un renommage de fonction ;
    #: comptes : `scripts/usages_des_regles.py`. → garde : `tests/test_codes_des_regles.py`
    regle: str = ""


#: Une règle a jugé que le cas reste à l'HUMAIN, et arrête la chaîne. None veut
#: dire « pas ma règle » : la suivante juge alors sans la garde (2026-12-22).
A_L_HUMAIN = Arbitrage("laissé à l'humain", "", "")


@dataclass(frozen=True)
class Politique:
    code: str
    detecteurs: tuple[str, ...]
    libelle: str
    juger: Callable


#: Familles de version dont le libellé n'est jamais une mention de support :
#: à la durée du socle, c'est quand même une autre prise (règle C, décision
#: utilisateur 2026-11-19 — un live, une session « A COLORS SHOW » ou
#: « Deezer Sessions », un acoustique, un instrumental, un a cappella). Un
#: « (Remix) », un « (Edit Version) », une « Version Longue » à la durée du
#: socle restent à l'humain : souvent l'original mal étiqueté.
FAMILLES_JAMAIS_MENTION_DE_SUPPORT = frozenset({"instrumental", "a_cappella", "performance"})
