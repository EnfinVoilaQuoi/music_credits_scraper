"""Panneau « À trancher » — les DÉTECTEURS (étape 1, 2026-09-27).

Chaque défaut trouvé le 2026-09-26 l'a été par hasard, en creusant autre chose
(LRC d'un autre morceau, vidéos d'un autre artiste, mesures SongBPM d'une autre
version…). À l'échelle d'une discographie de 2 000 fiches, vérifier ligne par
ligne est impossible : on ne montre que ce qu'un détecteur trouve SUSPECT, trié
par IMPACT (streams, ou vues de la vidéo en cause), pour trancher le haut de la
liste.

Règles :
- un détecteur est une fonction PURE `(fiche, contexte) -> (motif, preuves) |
  None` — le contexte (discographie, observations brutes, liens proposés) est lu
  UNE fois à l'ouverture, sans réseau ; le panneau n'écrit rien ;
- il SIGNALE, il ne corrige rien — décision utilisateur (2026-09-27) : une
  donnée n'est retirée que sur preuve, et c'est l'utilisateur qui tranche ;
  SAUF les détecteurs FORMELS (`formel=True`, 2026-09-27) : leur preuve suffit,
  `services/revue_auto` les corrige seul, avec trace et « ↩ Rétablir » ;
- un cas se recalcule à chaque ouverture : une meilleure donnée arrivée par un
  run (une durée YouTube, une page relue) le fait disparaître d'elle-même ;
- chaque règle a été MESURÉE sur de vraies discographies avant d'être gardée
  (« crédit au nom d'un titre » a été jeté : 171 faux cas chez Booba, les
  morceaux « Kalash » ou « The Game » portant le nom d'une personne).

Ce que seuls les RUNS savent (variantes suspectes de Kworb, écarts Deezer, audit
Spotify — oracles réseau) n'entre ici qu'une fois enregistré : étape 3 (WIP).
"""

from __future__ import annotations

import collections
import json
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from difflib import SequenceMatcher
from types import SimpleNamespace

from src.utils.catalogue_designe import meme_enregistrement_prouve
from src.utils.compteurs_partages import (
    PLANCHER,
    compteurs_separes,
    lectures,
    meme_compteur,
    titres_parents,
    version_proche,
)
from src.utils.concordance_paroles import (
    MOTS_MIN,
    SEUIL_FAUX,
    SEUIL_FAUX_BIGRAMMES,
    SEUIL_JUSTE,
    SEUIL_JUSTE_BIGRAMMES,
    bigrammes,
    lrc_dementi,
    mots,
    paroles_de_reference,
    recouvrement,
    recouvrement_bigrammes,
)
from src.utils.credits_genius_api import SOURCE_API, SOURCE_SCRAPE
from src.utils.duree_youtube import (
    CLIP,
    SOURCE_AUDIO,
    segment_de_dj_mix,
    trop_courte_pour_les_paroles,
)
from src.utils.spotify_identity import (
    CHAMP_ID_PROPOSE,
    remix_d_autres_artistes,
    variante_etrangere,
)
from src.utils.title_matching import (
    cle_album,
    contains_as_words,
    developper_ligatures,
    names_match_as_words,
    normalize_name,
    normalize_title,
)
from src.utils.track_validation import sans_info
from src.utils.version_descriptors import (
    meme_titre_a_la_graphie_pres,
    meme_titre_de_base,
    meme_titre_normalise,
    meme_version,
    meme_version_publiee,
    porte_une_version,
    reeditions_evidentes,
    remixeur_du_titre,
    socle_du_titre,
    socle_normalise,
    titre_de_base,
    titre_generique,
)
from src.utils.version_heritage import IndexSocles, famille_de, socle_parmi
from src.utils.vote_durees import (
    ISOLEE,
    MAJORITAIRE,
    SOUTENUE,
    TOLERANCE_S,
    editions_distinctes,
    voter,
)

#: Écart de durée au-delà duquel deux sources ne décrivent plus le même fichier
#: (2 s = même fichier ; 5 s = tolérance inter-plateformes, comme la revue des
#: liens Deezer).
ECART_DUREE_S = 5

#: Sources de durée lues PAR l'identifiant Spotify de la fiche.
_SOURCES_PAR_ID_SPOTIFY = ("spotify_web", "reccobeats")

#: Sources qui ne mesurent rien (reprise, héritage, saisie) : hors des votes.
_SOURCES_NON_MESUREES = frozenset({"legacy", "heritage", "manual"})

#: Tolérance d'accord entre deux BPM, après correction d'octave. 5 % (2026-11-22,
#: simulé sur la base : 34 des 133 cas BPM partent, tous le même tempo arrondi par
#: deux analyseurs — 71/74, 133/138 — ; un demi-ton de vitesse fait 5,9 %).
TOLERANCE_BPM = 0.05

#: Vues YouTube au-delà desquelles un écart avec Spotify devient suspect, et
#: rapport qui le rend anormal (Booba « Cruella » : 5,5 M contre 316 k).
VUES_YTM_MIN = 500_000
RAPPORT_YTM_SPOTIFY = 10

#: Recouvrement flou minimal entre le titre d'une fiche et celui d'une vidéo.
SIMILARITE_VIDEO = 0.8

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


def cle_du_cas(track, preuves: dict) -> str:
    """Les valeurs VOLATILES (vues, impact) sont hors de l'empreinte — sinon le
    cas reviendrait à chaque run ; un détecteur peut fixer `preuves["empreinte"]`."""
    if track is None:
        ident = "artiste"
    elif track.genius_id:
        ident = f"g{track.genius_id}"
    else:
        ident = f"t{track.id}"
    if "empreinte" in preuves:
        empreinte = str(preuves["empreinte"])
    else:
        stables = {k: v for k, v in preuves.items() if k != "impact"}
        empreinte = json.dumps(stables, sort_keys=True, ensure_ascii=False, default=str)
    return f"{ident}|{empreinte}"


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


def _mots(texte: str | None) -> str:
    t = developper_ligatures(texte or "")
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().casefold()
    return " ".join(re.sub(r"[\W_]+", " ", t).split())


def _mesures(ctx: Contexte, track, champ: str) -> dict[str, str]:
    """`{source: valeur}` des observations RÉELLES d'un champ."""
    return {
        o.source: str(o.value)
        for o in ctx.obs.get(track.id, [])
        if o.field == champ and o.source not in _SOURCES_NON_MESUREES and o.value is not None
    }


# ── Durées ──────────────────────────────────────────────────────────────────


def _editions(track) -> tuple:
    """Durées des AUTRES éditions connues de la fiche (`track_editions`), posées
    par `analyser` : elles expliquent un témoin au lieu de l'accuser."""
    return tuple(getattr(track, "durees_editions", ()) or ())


#: ReccoBeats lu par l'ISRC (`reccobeats_resolution`) a lu la piste Spotify de
#: l'ISRC, pas celle de l'ID : quand la page de l'ID donne sa durée, il n'est
#: pas la voix de Spotify (2026-10-27, 6 cas du panneau). Kid Cudi « Erase
#: Me » : page de l'ID 192 s comme YouTube et Discogs, ReccoBeats 199 s par un
#: ISRC d'une autre parution — c'est l'ID qu'on accusait. Interrupteur simulé
#: par `scripts/simuler_durees_panneau.py`.
RECCOBEATS_ISRC_HORS_VOIX = True


def durees_du_vote(track) -> dict:
    """`{source: secondes}` que lisent les détecteurs et les politiques de
    durée : les durées observées, moins ReccoBeats lu par l'ISRC quand la page
    de l'ID Spotify donne la sienne (`RECCOBEATS_ISRC_HORS_VOIX`)."""
    durees = dict(track.durations_observees or {})
    if (
        RECCOBEATS_ISRC_HORS_VOIX
        and durees.get("spotify_web")
        and track.audio.reccobeats_resolution == "isrc"
    ):
        durees.pop("reccobeats", None)
    return durees


def _duree_youtube(track) -> int | None:
    return (track.durations_observees or {}).get(SOURCE_AUDIO)


def duree_songbpm_dementie(track, _ctx=None):
    """L'audio Topic dément la durée SongBPM : la page SongBPM était sans doute
    celle d'une autre version, son BPM et sa tonalité sont suspects aussi (cas
    « Blues (Live at AK Studios) » → page de « Blues »)."""
    yt, sb = _duree_youtube(track), (track.durations_observees or {}).get("songbpm")
    if yt and sb and abs(yt - sb) > ECART_DUREE_S:
        if voter(durees_du_vote(track), yt, editions=_editions(track)).nature == ISOLEE:
            return None  # c'est l'audio YouTube que les catalogues démentent (`duree_isolee`)
        return (
            f"durée SongBPM {sb} s ≠ audio YouTube {yt} s — page d'une autre version ? "
            "(BPM et tonalité SongBPM suspects)",
            {"youtube": yt, "songbpm": sb},
        )
    return None


def id_spotify_propose(track, ctx):
    """Un ID Spotify PROPOSÉ par une source qui n'a plus le droit d'en poser
    (SongBPM, ② de l'étape Identité — 2026-09-28) et que la fiche ne porte pas.
    Fiche sans ID : l'utilisateur peut le poser. Fiche à un AUTRE ID : peut-être
    une autre édition, peut-être l'ID de la fiche est faux — c'est dit, rien
    n'est tranché. Un ID déjà refusé (`retirer_id_spotify`) n'est plus montré."""
    proposes = {
        str(o.value): o.source
        for o in ctx.obs.get(track.id, [])
        if o.field == CHAMP_ID_PROPOSE and o.value
    }
    connus = set(track.get_all_spotify_ids())
    candidats = sorted(sid for sid in proposes if sid not in connus)
    if not candidats:
        return None
    from src.utils.corrections_fiches import ids_refuses

    refuses = ids_refuses(track)
    candidats = [sid for sid in candidats if sid not in refuses]
    if not candidats:
        return None
    sid = candidats[0]
    source = proposes[sid]
    if track.spotify_id:
        motif = f"{source} désigne l'ID Spotify {sid} — la fiche porte {track.spotify_id}"
    else:
        motif = f"{source} propose l'ID Spotify {sid} (fiche sans ID)"
    return motif, {
        "spotify_id_propose": sid,
        "spotify_id_fiche": track.spotify_id,
        "source": source,
    }


#: Durées INDÉPENDANTES d'un identifiant, et l'écart qui les dément : l'audio
#: Topic et la piste YTM sont le fichier du distributeur (97-99 % à ≤ 2 s) ;
#: Deezer est une autre plateforme, dont les éditions diffèrent de quelques
#: secondes (mesuré 2026-09-29 : un écart de 6 s sur 400 fiches, une édition).
_DUREES_TEMOINS = (
    (SOURCE_AUDIO, ECART_DUREE_S),
    ("ytmusic", ECART_DUREE_S),
    ("apple_music", ECART_DUREE_S),
    ("deezer", 10),
)


def duree_spotify_dementie(track, _ctx=None):
    """Une durée indépendante (audio Topic, piste YTM, Deezer) dément celle de
    l'identifiant Spotify : l'ID désigne peut-être un autre enregistrement (ses
    streams et ses mesures avec) — Kanye « New God Flow.1 » (295 s chez Deezer)
    portait l'ID de *New God Flow* (357 s)."""
    if not track.spotify_id:
        return None
    durees = durees_du_vote(track)
    for temoin, ecart in _DUREES_TEMOINS:
        ref = durees.get(temoin)
        for src in _SOURCES_PAR_ID_SPOTIFY:
            d = durees.get(src)
            if ref and d and abs(ref - d) > ecart:
                vote = voter(durees, d, editions=_editions(track))
                if vote.nature in (SOUTENUE, MAJORITAIRE):
                    return None  # le témoin est l'isolé (`duree_isolee`)
                if vote.nature == ISOLEE:
                    motif = (
                        f"durée de l'ID Spotify ({src}) {d} s démentie par "
                        f"{vote.dementie_par()} — autre enregistrement"
                    )
                else:
                    motif = (
                        f"durée de l'ID Spotify ({src}) {d} s ≠ {temoin} {ref} s — "
                        "autre enregistrement ?"
                    )
                return motif, {temoin: ref, src: d, "spotify_id": track.spotify_id}
    return None


def duree_deezer_dementie(track, _ctx=None):
    """L'audio Topic ou la piste YTM dément la durée de l'identifiant Deezer :
    le hit Deezer est peut-être celui d'une autre version."""
    durees = durees_du_vote(track)
    dz = durees.get("deezer")
    if not track.deezer_id or not dz:
        return None
    for temoin, ecart in _DUREES_TEMOINS:
        ref = durees.get(temoin)
        if temoin != "deezer" and ref and abs(ref - dz) > ecart:
            vote = voter(durees, dz, editions=_editions(track))
            if vote.nature in (SOUTENUE, MAJORITAIRE):
                return None  # le témoin est l'isolé (`duree_isolee`)
            if vote.nature == ISOLEE:
                motif = f"durée Deezer {dz} s démentie par {vote.dementie_par()} — autre version"
            else:
                motif = f"durée Deezer {dz} s ≠ {temoin} {ref} s — autre version ?"
            return motif, {temoin: ref, "deezer": dz, "deezer_id": track.deezer_id}
    return None


#: Témoins de durée qu'aucun autre détecteur n'accuse (Spotify et Deezer ont
#: le leur, qui porte l'action sur leur identifiant).
_TEMOINS_ISOLABLES = (SOURCE_AUDIO, "ytmusic", "youtube_officiel", "youtube_video", "apple_music")


def duree_isolee(track, _ctx=None):
    """Un témoin de durée que les autres catalogues démentent : la vidéo, la
    piste YTM ou la fiche Apple est celle d'une autre version (2026-10-13).
    Diam's « Vice Versa » : Spotify, Deezer et Apple à 240 s, l'audio YouTube
    à 277 s — avant le vote, c'est l'ID Spotify qu'on accusait."""
    durees = durees_du_vote(track)
    for source in _TEMOINS_ISOLABLES:
        d = durees.get(source)
        vote = voter(durees, d, editions=_editions(track))
        # Sans catalogue contre, seule la durée `manual` l'isole : c'est déjà
        # tranché, rien à soumettre (« We Back », coupe notée en édition, 2026-11-04).
        if vote and vote.nature == ISOLEE and vote.contre:
            return (
                f"durée {source} {d} s démentie par {vote.dementie_par()} — "
                "vidéo ou piste d'une autre version ?",
                {source: d, **vote.contre},
            )
    return None


def id_spotify_autre_version(track, _ctx=None):
    """Le titre de la page Spotify porte un descripteur de version que la fiche
    n'a pas, ou l'inverse : « Repose en paix (Remix) » portait l'ID de
    *Repose en paix*, « Waves (OG) » celui de *waves* de Miguel (la signature
    des 73 variantes de 2026-09-21, sur des ID antérieurs au gate). Un remix
    dont le REMIXEUR est crédité sur la page est bien le remix (« Know No
    Better (BROHUG Remix) », titré « Know No Better » chez Spotify)."""
    page = track.spotify_page_title
    if not track.spotify_id or not page:
        return None
    titre, _, credits = page.partition(" • ")
    if not variante_etrangere(track, {"name": titre}):
        # Un remix nu dont la page crédite d'autres artistes que les siens (et
        # pas ses invités) : un autre remix, que le titre seul ne trahit pas.
        autre = remix_d_autres_artistes(track, titre, credits.split(", "))
        if autre is None:
            return None
        inconnus, absents = autre
        return (
            f"l'ID Spotify sert « {titre} », crédité à {', '.join(inconnus)} sans "
            f"{', '.join(absents)} — un autre remix ?",
            {"spotify_id": track.spotify_id, "spotify_sert": titre, "credites": credits},
        )
    remixeur = remixeur_du_titre(track.title)
    if remixeur and names_match_as_words(remixeur, credits):
        return None
    return (
        f"l'ID Spotify sert « {titre} » — une autre version ?",
        {"spotify_id": track.spotify_id, "spotify_sert": titre},
    )


def id_spotify_partage(track, ctx):
    """Deux fiches qui ne sont pas des lignes sœurs (pages Genius différentes)
    portent la même édition Spotify : c'est le MÊME enregistrement, deux pages
    Genius pour un morceau (Kanye « Castro » ×2, « SKY CITY » / « Sky City »).
    UN cas par groupe ; un doublon de titre déjà signalé n'en refait pas un."""

    def fabrique():
        par_id: dict[str, list] = {}
        for t in ctx.disco:
            for sid in set(t.spotify_ids or ([t.spotify_id] if t.spotify_id else [])):
                par_id.setdefault(sid, []).append(t)
        return par_id

    index = ctx.memo("par_spotify_id", fabrique)
    for sid in track.spotify_ids or ([track.spotify_id] if track.spotify_id else []):
        autres = [
            t
            for t in index.get(sid, ())
            if t is not track and not (t.genius_id and t.genius_id == track.genius_id)
        ]
        if not autres or any(
            t.id is not None and track.id is not None and t.id < track.id for t in autres
        ):
            continue
        if sid == track.spotify_id and _porteuses_de_l_id(ctx, "spotify_id", sid):
            continue  # `id_catalogue_partage` le juge
        if all(doublon_de_titre(t, ctx) or doublon_de_titre(track, ctx) for t in autres):
            continue
        return (
            f"même ID Spotify que « {autres[0].title} »"
            + (f" ({autres[0].artist.name})" if autres[0].artist else "")
            + " — même enregistrement, deux pages Genius ?",
            {"autres": [t.id for t in autres], "spotify_id": sid},
        )
    return None


#: Colonnes d'identité qu'un catalogue sert (titre, interprète, album, date).
CHAMPS_DU_CATALOGUE = ("spotify_id", "deezer_id")


def _id_du_catalogue(track, champ: str):
    return track.spotify_id if champ == "spotify_id" else track.deezer_id


def _porteuses_de_l_id(ctx, champ: str, valeur) -> list:
    """Les fiches de l'artiste qui portent `valeur` en `champ` PRINCIPAL, quand
    elles sont au moins deux PAGES Genius différentes (ni lignes sœurs, ni
    fiche sans page) et pas une réédition évidente ; [] sinon."""

    def fabrique():
        groupes: dict = {}
        for t in ctx.disco:
            for c in CHAMPS_DU_CATALOGUE:
                v = _id_du_catalogue(t, c)
                if v:
                    groupes.setdefault((c, str(v)), []).append(t)
        retenus = {}
        for cle, ts in groupes.items():
            pages = {t.genius_id for t in ts}
            if len(pages) < 2 or None in pages:
                continue
            if reeditions_evidentes([(t.title, t.album, t.duration) for t in ts]):
                continue
            retenus[cle] = ts
        return retenus

    return ctx.memo("porteuses_par_id_de_catalogue", fabrique).get((champ, str(valeur)), [])


def id_catalogue_partage(track, ctx):
    """Le même ID Spotify ou Deezer PRINCIPAL sur deux pages Genius : la même
    recherche de titre l'a posé sur les deux (« Forever » de Lil Wayne et celui
    de Drake, 2026-10-27). Ce que sert le catalogue pour l'ID désigne la page
    (`politiques_revue.politique_catalogue_designe`) ; UN cas par fiche
    porteuse, pour que chacune garde ou perde l'ID par sa propre correction."""
    for champ in CHAMPS_DU_CATALOGUE:
        valeur = _id_du_catalogue(track, champ)
        porteuses = _porteuses_de_l_id(ctx, champ, valeur) if valeur else []
        if track not in porteuses:
            continue
        autres = [t for t in porteuses if t is not track]
        catalogue = "Spotify" if champ == "spotify_id" else "Deezer"
        memes = [t for t in autres if meme_enregistrement_prouve(track, t)]
        if memes:
            return (
                f"même enregistrement que « {memes[0].title} » (#{memes[0].id}), deux pages : "
                "à fusionner — même ISRC sur deux pages Deezer, mêmes paroles, même durée",
                {champ: valeur, "autres": [t.id for t in autres], "meme_enregistrement": True},
            )
        return (
            f"même ID {catalogue} que « {autres[0].title} »"
            + (f" et {len(autres) - 1} autre(s)" if len(autres) > 1 else "")
            + " — à quelle page est-il ?",
            {champ: valeur, "autres": [t.id for t in autres]},
        )
    return None


def identite_derivee(track, ctx):
    """L'ISRC ou l'ID Apple d'une AUTRE page, restés après le retrait de l'ID
    de catalogue qui les avait apportés : la fiche REFUSE un ID Spotify ou
    Deezer que l'autre page porte (`id_catalogue_partage`, ou à la main), elle
    n'est donc pas cet enregistrement — ce qui en dérive part avec lui
    (2026-11-02 : « Higher » de The Game & Dr. Dre gardait l'ISRC, l'ID Apple
    et la durée du « Higher » d'Eminem, et l'enrichissement relisait ReccoBeats
    par cet ISRC). Rien sans ce refus : deux pages au même ISRC sans autre
    preuve restent à `id_partage`. Une ÉDITION notée avec l'ID refusé, à
    l'ISRC de l'autre page, est la sienne (2026-11-03 : « Cellphone » de
    The Game gardait l'édition Bonus de « Cellphone ft. Dubb »)."""
    from src.utils.corrections_fiches import deezer_refuses, ids_refuses

    isrc = (track.isrc or "").upper() or None
    apple = str(track.apple_music_id) if track.apple_music_id else None
    editions = ctx.isrc_editions.get(track.id, {})
    if not isrc and not apple and not editions:
        return None
    isrcs_editions = set(editions.values())
    autres = [
        t
        for t in ctx.disco
        if t is not track
        and not (t.genius_id and t.genius_id == track.genius_id)
        and (
            (isrc and (t.isrc or "").upper() == isrc)
            or (apple and t.apple_music_id and str(t.apple_music_id) == apple)
            or (t.isrc and t.isrc.upper() in isrcs_editions)
        )
    ]
    if not autres:
        return None
    refuses_spotify, refuses_deezer = ids_refuses(track), deezer_refuses(track)
    for autre in autres:
        preuve = (
            f"ID Spotify {autre.spotify_id}"
            if autre.spotify_id and autre.spotify_id in refuses_spotify
            else (
                f"ID Deezer {autre.deezer_id}"
                if autre.deezer_id and int(autre.deezer_id) in refuses_deezer
                else None
            )
        )
        if preuve is None:
            continue
        preuves = {"autre": autre.id, "autre_titre": autre.title, "refus": preuve}
        if isrc and (autre.isrc or "").upper() == isrc:
            preuves["isrc"] = isrc
        if apple and autre.apple_music_id and str(autre.apple_music_id) == apple:
            preuves["apple_music_id"] = apple
        a_rendre = sorted(
            label for label, i in editions.items() if autre.isrc and i == autre.isrc.upper()
        )
        if a_rendre:
            preuves["editions"] = a_rendre
        portes = " et ".join(
            [
                f"{nom} {preuves[cle]}"
                for nom, cle in (("ISRC", "isrc"), ("ID Apple", "apple_music_id"))
                if cle in preuves
            ]
            + [f"l'édition « {label} »" for label in a_rendre]
        )
        return (
            f"{portes} de « {autre.title} » (#{autre.id}), dont la fiche refuse l'{preuve}",
            preuves,
        )
    return None


#: Fenêtre de recherche des paires : deux compteurs lus à quelques semaines
#: d'écart restent à 5 % l'un de l'autre ; `meme_compteur` juge ensuite.
_FENETRE_COMPTEUR = 1.05


def _paires_de_compteur(ctx) -> dict:
    """`{track_id: [(autre fiche, recouvrement des paroles)]}` : deux fiches
    (pages Genius et ID Spotify différents, titres parents) dont les compteurs
    Spotify suivent UNE courbe (`compteurs_partages.meme_compteur`)."""
    fiches = sorted(
        (t for t in ctx.disco if t.spotify_id and (t.streams.spotify_streams or 0) >= PLANCHER),
        key=lambda t: t.streams.spotify_streams,
    )
    paires: dict = {}
    for i, a in enumerate(fiches):
        for b in fiches[i + 1 :]:
            if b.streams.spotify_streams > a.streams.spotify_streams * _FENETRE_COMPTEUR:
                break
            if a.spotify_id == b.spotify_id or (a.genius_id and a.genius_id == b.genius_id):
                continue
            if not titres_parents(a.title, b.title):
                continue
            rythme = max(a.streams.spotify_daily_streams or 0, b.streams.spotify_daily_streams or 0)
            if not meme_compteur(
                lectures(ctx.obs.get(a.id)), lectures(ctx.obs.get(b.id)), rythme or None
            ):
                continue
            ra = paroles_de_reference(a.lyrics.text, a.lyrics.source)
            rb = paroles_de_reference(b.lyrics.text, b.lyrics.source)
            rec = recouvrement_bigrammes(ra, rb) if ra and rb else None
            paires.setdefault(a.id, []).append((b, rec))
            paires.setdefault(b.id, []).append((a, rec))
    return paires


def compteur_partage(track, ctx):
    """Deux fiches, deux ID Spotify, UN compteur (règle 2a, 2026-10-27) : il
    entre deux fois dans les totaux. Version proche (même ISRC, instrumental,
    paroles communes) : le compteur ne compte que sur une fiche ; sinon un des
    deux ID est souvent celui de l'autre morceau — ce que sert Spotify le dit
    (`politiques_revue.politique_compteur_partage`). UN cas par fiche."""
    paires = ctx.memo("paires_de_compteur", lambda: _paires_de_compteur(ctx))
    for autre, rec in paires.get(track.id, ()):
        preuve = version_proche(track, autre, rec)
        return (
            f"même compteur Spotify que « {autre.title} » ({autre.streams.spotify_streams:,})"
            + (f" — {preuve}" if preuve else " — paroles différentes : un des ID est-il faux ?"),
            {
                "spotify_id": track.spotify_id,
                "autre": autre.id,
                "autre_titre": autre.title,
                "autre_spotify_id": autre.spotify_id,
                "version_proche": preuve,
                "paroles": None if rec is None else round(rec, 2),
            },
        )
    return None


def _lecture_web(track, ctx):
    """La dernière lecture du compteur par l'ID de la fiche (`spotify_web`)."""
    lues = lectures(o for o in ctx.obs.get(track.id) or () if o.source == "spotify_web")
    return max(lues, key=lambda x: x[1]) if lues else None


def compteur_separe(track, ctx):
    """Le compteur de la fiche est compté sur une autre (règle 2a), mais Spotify
    a SÉPARÉ les deux depuis (« Back Like That », 2026-12-22) : le refus prive la
    fiche de ses propres streams. Jugé sur deux lectures du lecteur web proches
    dans le temps. Si plusieurs fiches ont le titre de la porteuse, une seule au
    même compteur suffit à garder le refus."""
    porteuse = track.streams.compte_sur
    lue = _lecture_web(track, ctx) if porteuse and track.spotify_id else None
    if lue is None:
        return None
    autres = [t for t in ctx.disco if t.id != track.id and t.title == porteuse]
    verdicts = [(compteurs_separes(lue, _lecture_web(t, ctx)), t) for t in autres]
    if not verdicts or any(v is not True for v, _ in verdicts):
        return None
    autre = verdicts[0][1]
    return (
        f"compteur compté sur « {porteuse} », mais Spotify les a séparés : {lue[0]:,} ici, "
        f"{_lecture_web(autre, ctx)[0]:,} là-bas",
        {"spotify_id": track.spotify_id, "autre": autre.id, "autre_titre": porteuse},
    )


def generique_meme_duree(track, ctx):
    """Un titre GÉNÉRIQUE (intro, outro, interlude…) à la même durée qu'un autre
    titre générique de l'artiste : une donnée venue d'un rapprochement par titre
    (les 3 intros d'*Autopsie* à 94 s, toutes celles de SongBPM)."""
    if not titre_generique(track.title) or not track.duration:
        return None
    autres = [
        t
        for t in ctx.disco
        if t is not track and titre_generique(t.title) and t.duration == track.duration
    ]
    if autres:
        return (
            f"même durée ({track.duration} s) que « {autres[0].title} »"
            + (f" (+{len(autres) - 1})" if len(autres) > 1 else ""),
            {"duree": track.duration, "autres": [t.id for t in autres]},
        )
    return None


# ── Mesures audio ───────────────────────────────────────────────────────────


def _meme_tempo(a: float, b: float) -> bool:
    return any(abs(a * k - b) <= TOLERANCE_BPM * b for k in (0.5, 1, 2))


#: Source isolée dans 61 des 64 désaccords à trois sources (2026-09-28) : un
#: désaccord À DEUX où elle est seule contre une source fiable s'explique.
SOURCE_PEU_FIABLE = "getsongbpm"


def _desaccord_explique(valeurs: dict, retenue, meme) -> bool:
    """Le désaccord ne demande rien à l'utilisateur (2026-09-28, panneau le
    moins rempli possible) : la valeur RETENUE est celle d'un CONSENSUS de
    voix indépendantes (ReccoBeats et SongBPM n'en font qu'une, `voix_de`) —
    au moins deux voix la mesurent, octaves confondues pour le BPM, plus que
    les voix dont aucune source ne la rejoint (décision utilisateur 2026-12-22 :
    « King's Dead », Deezer 164 et GetSongBPM 82 contre 137) —, ou celle de la source fiable face à GetSongBPM seul contre
    elle. Booba « Futur » : Deezer et GetSongBPM 133 contre ReccoBeats et
    SongBPM 89, deux voix contre une (2026-10-31).

    La majorité stricte de SOURCES (2026-09-28) explique toujours : la paire
    ReccoBeats + SongBPM d'accord contre Deezer seul n'est qu'une voix contre
    une, mais c'est Deezer qui est isolé (sur les 88 désaccords à trois voix
    de la base, la voix isolée est Deezer 49 fois, GetSongBPM 28,
    ReccoBeats + SongBPM 8 — mesure du 2026-10-31) ; la retirer rendait 50
    cas à l'humain."""
    from src.utils.bpm_vote import voix_de

    if retenue is None:
        return False
    d_accord = [s for s, v in valeurs.items() if meme(retenue, v)]
    if len(d_accord) * 2 > len(valeurs):
        return True
    voix = {voix_de(s) for s in valeurs}
    pour = {voix_de(s) for s in d_accord}
    if len(pour) >= 2 and len(pour) > len(voix - pour):
        return True
    return (
        len(valeurs) == 2
        and SOURCE_PEU_FIABLE in valeurs
        and d_accord == [s for s in valeurs if s != SOURCE_PEU_FIABLE]
    )


def bpm_desaccord(track, ctx):
    """Les sources de BPM se contredisent (hors octave) et le vote a tranché
    SANS le dire (Booba « Lunatic » : GetSongBPM 83, ReccoBeats et SongBPM 130).
    Un désaccord que la majorité, le consensus des voix ou la fiabilité
    explique n'est pas montré."""
    bpms = {s: float(v) for s, v in _mesures(ctx, track, "bpm").items()}
    vals = list(bpms.values())
    retenu = float(track.audio.bpm) if track.audio.bpm is not None else None
    if _desaccord_explique(bpms, retenu, _meme_tempo):
        return None
    if len(vals) > 1 and not all(_meme_tempo(vals[0], v) for v in vals[1:]):
        detail = ", ".join(f"{s} {v:g}" for s, v in sorted(bpms.items()))
        return (f"BPM en désaccord : {detail}", {"bpm": bpms})
    return None


def _meme_tonalite(a: tuple[int, int], b: tuple[int, int]) -> bool:
    """Identiques, ou RELATIVES (do majeur / la mineur : même armure, la
    confusion classique des analyseurs — mesuré, elle faisait l'essentiel du
    bruit)."""
    if a == b:
        return True
    (ka, ma), (kb, mb) = a, b
    if ma == mb:
        return False
    majeur, mineur = (ka, kb) if ma == 1 else (kb, ka)
    return (mineur + 3) % 12 == majeur


def tonalite_desaccord(track, ctx):
    """Les sources de tonalité se contredisent (paires COMPLÈTES seulement : une
    tonalité sans mode — SongBPM en omet — n'est pas un désaccord)."""
    cles, modes = _mesures(ctx, track, "key"), _mesures(ctx, track, "mode")
    paires = {}
    for s, k in cles.items():
        try:
            paires[s] = (int(float(k)), int(float(modes[s])))
        except (KeyError, ValueError):
            continue
    vals = list(paires.values())
    retenue = (
        (int(track.audio.key), int(track.audio.mode))
        if track.audio.key is not None and track.audio.mode is not None
        else None
    )
    if _desaccord_explique(paires, retenue, _meme_tonalite):
        return None
    if len(vals) > 1 and not all(_meme_tonalite(vals[0], v) for v in vals[1:]):
        noms = ("do", "do♯", "ré", "mi♭", "mi", "fa", "fa♯", "sol", "la♭", "la", "si♭", "si")
        detail = ", ".join(
            f"{s} {noms[k % 12]} {'majeur' if m else 'mineur'}"
            for s, (k, m) in sorted(paires.items())
        )
        return (f"tonalité en désaccord : {detail}", {"tonalites": paires})
    return None


#: Familles dont la fiche est une AUTRE PRISE que son original — ni la même
#: édition (radio edit, remaster, « Physical Version » : mêmes mesures, même LRC
#: attendus), ni le même beat ou la même voix (instrumental, a cappella).
FAMILLES_AUTRE_PRISE = frozenset(
    {"demo", "reference", "alternate", "snippet", "performance", "remix_named", "remix_bare"}
)


def autre_prise_hors_plateformes(track, ctx):
    """L'original d'une fiche qui est une AUTRE PRISE et n'a AUCUNE trace de
    plateforme (ni ID Spotify ni ID Deezer) — None sinon.

    Une telle fiche (démo, référence, live inédit, remix non officiel) n'a ni
    page SongBPM (SongBPM ne référence que le catalogue Spotify) ni LRC à elle :
    ce qu'elle porte de SongBPM ou de YouTube Music vient d'une recherche qui a
    servi l'original (mesuré 2026-09-28 : 106 fiches aux mesures SongBPM de leur
    original, 34 au LRC de leur original)."""
    if track.spotify_id or track.deezer_id:
        return None
    if famille_de(track.title) not in FAMILLES_AUTRE_PRISE:
        return None
    return socle_parmi(track.title, ctx.disco, ctx.memo("socles", lambda: IndexSocles(ctx.disco)))


def songbpm_de_l_original(track, ctx):
    """FORMEL. Une autre prise hors plateformes dont la durée SongBPM (à 2 s) ET
    le tempo SongBPM sont ceux de son original : la page SongBPM était celle de
    l'original — BPM, tonalité et durée avec (« All Day (Kendrick Lamar
    Reference) » 311 s / 123 bpm, comme *All Day*)."""
    socle = autre_prise_hors_plateformes(track, ctx)
    if socle is None or not socle.duration or not socle.audio.bpm:
        return None
    duree, bpm = _songbpm(ctx, track, "duration"), _songbpm(ctx, track, "bpm")
    try:
        if not duree or not bpm or abs(int(float(duree)) - int(socle.duration)) > 2:
            return None
        if not _meme_tempo(float(bpm), float(socle.audio.bpm)):
            return None
    except ValueError:
        return None
    mesures = {o.field: str(o.value) for o in ctx.obs.get(track.id, []) if o.source == "songbpm"}
    return (
        f"durée {duree} s et tempo {bpm} SongBPM = ceux de « {socle.title} » — une "
        "version sans plateforme n'a pas de page SongBPM à elle",
        {"original": socle.id, "songbpm": mesures},
    )


def songbpm_copie_de_l_original(track, ctx):
    """Une VERSION (live, remix…) dont BPM ET durée SongBPM sont ceux de son
    original : la page était celle de l'original (Freeze « Louisville (Remix) »,
    196 s pour 193 s). Un INSTRUMENTAL n'est pas visé — même beat, même tempo
    attendus (décision utilisateur)."""
    if not porte_une_version(track.title) or famille_de(track.title) == "instrumental":
        return None
    if songbpm_de_l_original(track, ctx):
        return None  # formel : `songbpm_de_l_original`
    socle = socle_parmi(track.title, ctx.disco, ctx.memo("socles", lambda: IndexSocles(ctx.disco)))
    if socle is None:
        return None
    v = {f: _songbpm(ctx, track, f) for f in ("bpm", "duration")}
    o = {f: _songbpm(ctx, socle, f) for f in ("bpm", "duration")}
    # Une TONALITÉ lue des deux côtés et différente : deux pages SongBPM
    # distinctes, la coïncidence de tempo et de durée n'est pas une copie
    # (« Jamm - Remix » 5 mineur, « Jamm » 6 majeur, 2026-10-29).
    for f in ("key", "mode"):
        lue, originale = _songbpm(ctx, track, f), _songbpm(ctx, socle, f)
        if lue is not None and originale is not None and lue != originale:
            return None
    if v["bpm"] and v["duration"] and v == o:
        return (
            f"BPM {v['bpm']} et durée {v['duration']} s SongBPM identiques à « {socle.title} » "
            "— page de l'original ?",
            {"songbpm": v, "original": socle.id},
        )
    return None


def _songbpm(ctx, track, champ):
    for o in ctx.obs.get(track.id, []):
        if o.field == champ and o.source == "songbpm":
            return str(o.value)
    return None


# ── Paroles, pages, crédits ─────────────────────────────────────────────────


#: Sous ce nombre de mots distincts, les paroles Genius sont un EXTRAIT (snippet,
#: fragment — « Good Ass Job » : 12 mots pour un LRC de 190) : le recouvrement ne
#: peut ni confirmer ni douter. Le démenti, lui, reste jugé dès 8 mots.
MOTS_MIN_DOUTE = 40

#: Sessions et émissions (décision utilisateur 2026-09-28 : une catégorie « live »
#: qui regroupe versions live, Grünt, COLORS, OKLM, Skyrock). COLORS est lu par le
#: vocabulaire des versions (famille live) ; « OKLM » ou « Planète rap » seuls
#: sont aussi des TITRES (Booba), d'où le contexte exigé.
_SESSION_RE = re.compile(r"gr[uü]nt|#\s*plan[eè]te\s*rap", re.IGNORECASE)
_EMISSION_RE = re.compile(r"plan[eè]te\s*rap|skyrock|oklm", re.IGNORECASE)
_CONTEXTE_RE = re.compile(r"freestyle|session|live|radio|couvre[\s-]*feu", re.IGNORECASE)


def session_live(track) -> bool:
    """Version live, session (COLORS) ou freestyle d'émission (Grünt, Planète Rap,
    Skyrock, OKLM) : leurs LRC se jugent à part — un freestyle collectif de vingt
    minutes n'a au mieux qu'un couplet synchronisé quelque part."""
    titre = track.title or ""
    if famille_de(titre) == "performance" or _SESSION_RE.search(titre):
        return True
    return bool(_EMISSION_RE.search(titre) and _CONTEXTE_RE.search(titre))


def _versions_soeurs(a, b) -> bool:
    """Deux VERSIONS d'un même socle dont aucune n'est l'original (« Can't Tell Me
    Nothing (R.O.C. Remix) » / « (Jeezy Remix) ») : peut-être le même morceau
    sous deux pages."""
    if not porte_une_version(a.title) or not porte_une_version(b.title):
        return False
    return socle_normalise(a.title) == socle_normalise(b.title)


def _verdict_lrc(track, ctx):
    """`(code, motif, preuves)` d'un LRC que l'oracle ne tranche pas seul, ou
    None — code `lrc` (douteux), `doublon` (le LRC d'une version sœur). Mémorisé :
    trois détecteurs le consultent."""
    cache = ctx.memo("verdict_lrc", dict) if ctx is not None else {}
    if track.id in cache:
        return cache[track.id]
    cache[track.id] = verdict = _juger_lrc(track, ctx)
    return verdict


def _juger_lrc(track, ctx):
    if not track.lyrics.synced:
        return None
    ref = paroles_de_reference(track.lyrics.text, track.lyrics.source)
    if lrc_dementi(ref, track.lyrics.synced) or len(mots(ref)) < MOTS_MIN_DOUTE:
        return None
    source = track.lyrics.synced_source
    trouve = _lrc_autre_candidat(track, ctx) if ctx is not None else None
    if trouve is not None:
        autre, meilleur, propre = trouve
        if _lrc_formel(track, ctx, trouve):
            return None  # formel : `lrc_d_une_autre_fiche`
        preuves = {
            "autre": autre.id,
            "bigrammes": round(propre, 2),
            "bigrammes_autre": round(meilleur, 2),
            "source": source,
        }
        if _versions_soeurs(track, autre):
            return (
                "doublon",
                f"même morceau que « {autre.title} » ? Son LRC ({source or '?'}) y colle à "
                f"{meilleur:.0%}, à {propre:.0%} aux paroles de celle-ci",
                {**preuves, "autres": [autre.id]},
            )
        return (
            "lrc",
            f"LRC ({source or '?'}) peut-être celui de « {autre.title} » "
            f"({meilleur:.0%} de paires communes, {propre:.0%} avec ses propres paroles)",
            preuves,
        )
    score = recouvrement(ref, track.lyrics.synced)
    if score is not None and SEUIL_FAUX <= score < SEUIL_JUSTE:
        return (
            "lrc",
            f"LRC ({source or '?'}) : {score:.0%} de mots communs avec les paroles Genius",
            {"recouvrement": score, "source": source},
        )
    return None


def lrc_douteux(track, ctx=None):
    """LRC ni démenti (écarté d'office) ni confirmé (≥ 0,6) par les paroles
    Genius, ni reconnu comme celui d'une autre fiche : ce que l'oracle ne sait
    pas trancher seul. Les sessions live ont leur propre détecteur."""
    verdict = _verdict_lrc(track, ctx)
    if verdict and verdict[0] == "lrc" and not session_live(track):
        return verdict[1], verdict[2]
    return None


def lrc_session_live(track, ctx=None):
    """Les LRC douteux des versions live et des freestyles d'émission (Grünt,
    COLORS, OKLM, Skyrock, Planète Rap), rangés à part."""
    verdict = _verdict_lrc(track, ctx)
    if verdict and verdict[0] == "lrc" and session_live(track):
        return verdict[1], verdict[2]
    return None


def doublon_par_lrc(track, ctx):
    """Deux versions sœurs dont l'une porte le LRC qui colle aux paroles de
    l'autre : peut-être le même morceau sous deux pages — envoyé au traitement
    des doublons (fusion), le LRC pouvant aussi être retiré."""
    verdict = _verdict_lrc(track, ctx)
    if verdict and verdict[0] == "doublon":
        return verdict[1], verdict[2]
    return None


#: Écart minimal de paires communes entre l'autre fiche et la fiche elle-même
#: pour attribuer un LRC à l'autre (mesuré 2026-09-27 : 91 cas sur 230, démos et
#: références qui avaient reçu le LRC de l'original).
ECART_AUTRE_FICHE = 0.3
#: Au-delà, la fiche partage trop de son propre texte avec ce LRC pour que la
#: preuve soit formelle — lives, remix, démos qui reprennent le refrain, doublons
#: de casse (83 cas mesurés entre 0,4 et 0,6) : à trancher.
PROPRE_MAX_FORMEL = 0.4
#: … sauf quand le LRC colle NETTEMENT mieux à l'autre fiche (2026-09-28) :
#: au moins 70 % de ses paires, 25 points au-dessus des siennes, et moins de
#: 60 % avec les siennes. Relu sur la base entière : les 22 cas ainsi rendus
#: formels étaient TOUS une autre prise portant le LRC de son original (démo,
#: remix, « Version 1 », live, remaster, medley — le plus bas : 71 % contre 41 %).
AUTRE_MIN_NET, ECART_MIN_NET, PROPRE_MAX_NET = 0.70, 0.25, 0.60
#: Une paire de mots présente dans plus de fiches que cela (« i m », « you
#: know ») ne sert pas à désigner des candidates : l'index ne garde que les
#: paires rares, et seules les meilleures candidates sont comparées en entier.
_DF_MAX = 40
_CANDIDATES = 10


def _part_commune(a: set, b: set) -> float:
    return max(len(a & b) / len(a), len(a & b) / len(b)) if a and b else 0.0


def _references_bigrammes(ctx) -> dict:
    """`{track_id: (texte, bigrammes)}` des paroles Genius JUGEABLES de la
    discographie, calculé une fois par ouverture."""

    def fabrique():
        index = {}
        for t in ctx.disco:
            ref = paroles_de_reference(t.lyrics.text, t.lyrics.source)
            if ref and len(mots(ref)) >= MOTS_MIN:
                index[t.id] = (ref.strip(), bigrammes(ref))
        return index

    return ctx.memo("bigrammes", fabrique)


def _index_bigrammes(ctx) -> dict:
    """`{paire rare: [track_id]}` — sans lui, comparer chaque LRC à toutes les
    paroles de Kanye West coûtait 15 s à l'ouverture."""

    def fabrique():
        index: dict = {}
        for tid, (_texte, paires) in _references_bigrammes(ctx).items():
            for b in paires:
                index.setdefault(b, []).append(tid)
        return {b: tids for b, tids in index.items() if len(tids) <= _DF_MAX}

    return ctx.memo("index_bigrammes", fabrique)


def _titre_sans_feat(titre: str | None) -> str:
    """« Cavaliero (Feat. Koba LaD) » et « CAVALIERO » : la même fiche en double,
    pas une autre fiche."""
    return cle_doublon(re.sub(r"[\(\[]\s*(?:feat|ft)\b[^\)\]]*[\)\]]", "", titre or "", flags=re.I))


def _lrc_autre_candidat(track, ctx):
    """`(autre fiche, part commune avec elle, part commune avec la sienne)` quand
    le LRC colle nettement mieux aux paroles d'une autre fiche ; None sinon.
    Mémorisé : deux détecteurs le consultent."""
    cache = ctx.memo("lrc_autre", dict)
    if track.id not in cache:
        cache[track.id] = _chercher_lrc_autre(track, ctx)
    return cache[track.id]


def _chercher_lrc_autre(track, ctx):
    lrc = track.lyrics.synced
    refs = _references_bigrammes(ctx)
    if not lrc or track.id not in refs or len(mots(lrc)) < MOTS_MIN:
        return None
    texte, siens = refs[track.id]
    paires = bigrammes(lrc)
    propre = _part_commune(siens, paires)
    if propre >= SEUIL_JUSTE_BIGRAMMES:
        return None
    par_id = ctx.memo("par_id", lambda: {t.id: t for t in ctx.disco})
    index = _index_bigrammes(ctx)
    votes: dict[int, int] = {}
    for b in paires:
        for tid in index.get(b, ()):
            votes[tid] = votes.get(tid, 0) + 1
    moi = _titre_sans_feat(track.title)
    meilleur, autre = 0.0, None
    for tid in sorted(votes, key=votes.get, reverse=True)[: _CANDIDATES + 2]:
        t = par_id[tid]
        if t is track or (track.genius_id and t.genius_id == track.genius_id):
            continue
        texte_autre, les_siens = refs[tid]
        if texte_autre == texte or _titre_sans_feat(t.title) == moi:
            continue
        part = _part_commune(les_siens, paires)
        if part > meilleur:
            meilleur, autre = part, t
    if autre is None or meilleur < SEUIL_JUSTE_BIGRAMMES or meilleur - propre < ECART_AUTRE_FICHE:
        return None
    return autre, meilleur, propre


def _part_du_lrc(autre, track, ctx) -> float:
    """Part des paires du LRC que les paroles de l'autre fiche EXPLIQUENT. La
    part commune retient le meilleur des deux sens : un EXTRAIT (« Manque de
    sommeil » de barely afk, huit lignes du refrain de *way back* samplées)
    y fait 100 % contre le LRC entier du morceau (2026-09-29 : six corrections
    fautives sur 25, toutes sous 45 %)."""
    paires = bigrammes(track.lyrics.synced)
    les_siens = _references_bigrammes(ctx)[autre.id][1]
    return len(les_siens & paires) / len(paires) if paires else 0.0


def _lrc_formel(track, ctx, trouve) -> bool:
    """Le LRC est-il FORMELLEMENT celui de l'autre fiche ? Oui sous 40 % de
    paires avec ses propres paroles ; oui aussi, au-delà, quand la fiche est une
    AUTRE PRISE hors plateformes et que l'autre fiche est SON original (une démo,
    un live inédit n'ont aucun LRC à eux — le refrain commun fait monter le
    recouvrement sans rien prouver)."""
    autre, meilleur, propre = trouve
    if propre < PROPRE_MAX_FORMEL or autre is autre_prise_hors_plateformes(track, ctx):
        return True
    # Deux versions SŒURS (aucune n'est l'original) posent une question de
    # fusion : elles restent au détecteur `doublon_lrc`.
    return (
        meilleur >= AUTRE_MIN_NET
        and _part_du_lrc(autre, track, ctx) >= AUTRE_MIN_NET
        and meilleur - propre >= ECART_MIN_NET
        and propre < PROPRE_MAX_NET
        and not _versions_soeurs(track, autre)
    )


def lrc_d_une_autre_fiche(track, ctx):
    """FORMEL. Le LRC colle aux paroles d'une AUTRE fiche de l'artiste (≥ 60 %
    de paires de mots communes), et à moins de 40 % aux siennes : c'est le LRC
    de l'autre (Kanye « Ghost Town (Demo) » portait celui de *Ghost Town*,
    « Get Off Me » celui de *Can't Tell Me Nothing*). Une fiche aux MÊMES
    paroles (version héritée, page sœur) ou au même titre n'est pas une autre
    fiche."""
    trouve = _lrc_autre_candidat(track, ctx)
    if trouve is None or not _lrc_formel(track, ctx, trouve):
        return None
    autre, meilleur, propre = trouve
    from src.utils.corrections_fiches import empreinte_lrc

    return (
        f"LRC de « {autre.title} » ({meilleur:.0%} de paires de mots communes, "
        f"{propre:.0%} avec ses propres paroles)",
        {
            "autre": autre.id,
            "bigrammes": round(propre, 2),
            "bigrammes_autre": round(meilleur, 2),
            "source": track.lyrics.synced_source,
            "empreinte": empreinte_lrc(track.lyrics.synced),
        },
    )


#: Part des paires du LRC que les paroles de l'ORIGINAL expliquent, et avance
#: minimale sur celles de la version, pour `lrc_de_l_original` (2026-10-31).
LRC_ORIGINAL_MIN, LRC_ORIGINAL_ECART = 0.8, 0.2
#: Au-delà, la version partage presque tout le texte : rien ne la distingue.
LRC_ORIGINAL_PROPRE_MAX = 0.8
#: Écart toléré entre la fin du LRC de la version et celle du LRC de l'original.
LRC_ORIGINAL_FIN_S = 5
#: Part des lignes communes aux deux LRC horodatées à `LIGNE_CALEE_S` près, sur
#: au moins `LIGNES_COMMUNES_MIN` lignes : le LRC suit l'audio de l'original
#: (mesuré le 2026-10-31 : 40 cas sur 45 au-dessus de 0,85, « Monster [Demo] »
#: 123 / 123 ; en dessous, « FML (Original Demo) » 31 / 52, laissé).
LRC_ORIGINAL_CALEES, LIGNE_CALEE_S, LIGNES_COMMUNES_MIN = 0.85, 1.0, 10
_LIGNE_LRC = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]\s*(.*)")


def _lignes_calees(lrc: str, lrc_autre: str) -> tuple[int, int]:
    """`(calées, communes)` : les lignes de `lrc` dont le texte est aussi dans
    `lrc_autre`, et parmi elles celles qu'une occurrence de `lrc_autre`
    horodate à `LIGNE_CALEE_S` près (un refrain revient : toute occurrence vaut)."""

    def lignes(texte):
        for m, s, t in _LIGNE_LRC.findall(texte or ""):
            cle = re.sub(r"\W+", " ", t).strip().casefold()
            if cle:
                yield int(m) * 60 + float(s), cle

    autres: dict[str, list[float]] = {}
    for ts, cle in lignes(lrc_autre):
        autres.setdefault(cle, []).append(ts)
    communes = [(ts, autres[cle]) for ts, cle in lignes(lrc) if cle in autres]
    calees = sum(any(abs(ts - x) <= LIGNE_CALEE_S for x in xs) for ts, xs in communes)
    return calees, len(communes)


def _lrc_copie_de_l_original(track, ctx):
    """Le LRC de la version est OCTET POUR OCTET celui d'une fiche sans
    descripteur du même socle (« Jump Around (Jason Nevins 2000 club mix) » =
    LRC de « Jump Around (Radio Edit) », « Nouvelle école (version longue) » =
    celui de « Nouvelle école ») : la recherche de paroles PAR LE TITRE a rendu
    celui de l'original. Un autre audio aurait d'autres horodatages ; les deux
    durées à ± 2 s (peut-être le même audio) ne sont pas jugées. Pas besoin de
    paroles Genius (un segment de DJ mix n'en a pas) : décision utilisateur
    2026-11-24, « supprime les erreurs » de l'audit `lrc_version`."""
    from src.utils.corrections_fiches import empreinte_lrc
    from src.utils.version_descriptors import meme_socle

    lrc = track.lyrics.synced.strip()
    if len(lrc) <= 100:
        return None

    def _par_texte():
        index: dict[str, list] = {}
        for t in ctx.disco:
            if t.lyrics.synced:
                index.setdefault(t.lyrics.synced.strip(), []).append(t)
        return index

    for autre in ctx.memo("lrc_par_texte", _par_texte).get(lrc, ()):
        if (
            autre.id == track.id
            or (track.genius_id and autre.genius_id == track.genius_id)
            or porte_une_version(autre.title)
            or not meme_socle(track.title, autre.title)
        ):
            continue
        if (
            track.duration
            and autre.duration
            and abs(int(track.duration) - int(autre.duration)) <= 2
        ):
            return None
        return (
            f"LRC identique à celui de l'original « {autre.title} » (#{autre.id}) : "
            "trouvé par le titre, pas synchronisé sur l'audio de la version",
            {
                "autre": autre.id,
                "source": track.lyrics.synced_source,
                "empreinte": empreinte_lrc(track.lyrics.synced),
            },
        )
    return None


def lrc_de_l_original(track, ctx):
    """FORMEL. Une VERSION (démo, live, `[V…]`, référence, medley) porte le LRC
    de son ORIGINAL : ses paires de mots sont dans les paroles Genius de
    l'original (≥ 80 %, 20 points de plus que dans les siennes), et ses lignes
    sont horodatées comme celles du LRC de l'original, lu à part (≥ 85 % à 1 s
    près, fin à ± 5 s) — synchronisé sur l'audio de l'original, pas sur celui
    de la version. `lrc_autre_fiche` ne
    les voyait pas : leur texte commun dépasse 60 % (mesuré sur la base le
    2026-10-31 : 64 cas, « FML (Original Demo) », « Monster [Demo] »…).
    Deux versions de même durée (± 2 s) peuvent être le même audio : pas jugé."""
    from src.utils.lrc_garde import fin_du_lrc

    lrc = track.lyrics.synced
    if lrc and porte_une_version(track.title) and (copie := _lrc_copie_de_l_original(track, ctx)):
        return copie
    refs = _references_bigrammes(ctx)
    if not lrc or track.id not in refs or not porte_une_version(track.title):
        return None
    if len(mots(lrc)) < MOTS_MIN or lrc_d_une_autre_fiche(track, ctx) is not None:
        return None
    paires = bigrammes(lrc)
    propre = _part_commune(refs[track.id][1], paires)
    if not paires or propre >= LRC_ORIGINAL_PROPRE_MAX:
        return None
    par_id = ctx.memo("par_id", lambda: {t.id: t for t in ctx.disco})
    index = _index_bigrammes(ctx)
    votes: dict[int, int] = {}
    for b in paires:
        for tid in index.get(b, ()):
            votes[tid] = votes.get(tid, 0) + 1
    meilleur, autre = 0.0, None
    for tid in sorted(votes, key=votes.get, reverse=True)[: _CANDIDATES + 2]:
        t = par_id[tid]
        if t.id == track.id or (track.genius_id and t.genius_id == track.genius_id):
            continue
        part = len(refs[tid][1] & paires) / len(paires)
        if part > meilleur:
            meilleur, autre = part, t
    if (
        autre is None
        or porte_une_version(autre.title)
        or meilleur < LRC_ORIGINAL_MIN
        or meilleur - propre < LRC_ORIGINAL_ECART
        or not autre.lyrics.synced
    ):
        return None
    if track.duration and autre.duration and abs(int(track.duration) - int(autre.duration)) <= 2:
        return None
    fin, fin_autre = fin_du_lrc(lrc), fin_du_lrc(autre.lyrics.synced)
    if not fin or not fin_autre or abs(fin - fin_autre) > LRC_ORIGINAL_FIN_S:
        return None
    calees, communes = _lignes_calees(lrc, autre.lyrics.synced)
    if communes < LIGNES_COMMUNES_MIN or calees < LRC_ORIGINAL_CALEES * communes:
        return None
    from src.utils.corrections_fiches import empreinte_lrc

    return (
        f"LRC de l'original « {autre.title} » ({meilleur:.0%} de ses paires de mots, "
        f"{propre:.0%} avec les siennes ; {calees} / {communes} lignes horodatées comme "
        f"le LRC de l'original, fin {fin} s / {fin_autre} s)",
        {
            "autre": autre.id,
            "bigrammes": round(propre, 2),
            "bigrammes_autre": round(meilleur, 2),
            "source": track.lyrics.synced_source,
            "empreinte": empreinte_lrc(lrc),
        },
    )


#: Part des paires de mots d'un texte de REPLI (paroles hors Genius, ou LRC
#: d'une fiche sans paroles Genius) qu'expliquent les paroles Genius d'une
#: autre fiche, à partir de laquelle ce texte est peut-être le sien (WIP du
#: 2026-10-12 : A2H « Pardonne moi » portait les paroles Musixmatch et le LRC
#: YTM de « Pardonnez-moi », 100 %).
PAROLES_AUTRE_MIN = 0.8
#: … et ce texte doit couvrir au moins cette part des paires de l'autre : une
#: page qui contient TOUT un concert (« Free Larry Hoover Benefit Concert »)
#: explique n'importe quel morceau joué, sans en être un (mesuré le 2026-10-30).
PAROLES_AUTRE_COUVERTES_MIN = 0.5
#: Ressemblance des titres (hors groupes entre parenthèses) au-delà de laquelle
#: deux fiches sont deux graphies (« Coal lla » / « Caol Ila », « Heaven At
#: Night » / « Heaven at Nite », « La 5ème saison » / « La Cinquième Saison » :
#: 0,75 ; les titres étrangers signalés le 2026-10-30 restent sous 0,56).
GRAPHIE_TITRE_MIN = 0.75


def _titres_parents(a: str | None, b: str | None) -> bool:
    """Même titre une fois les groupes entre parenthèses retirés, l'un contenu
    dans l'autre (mots entiers : « Fais les backs (Live) » / « 22h31 - Fais
    les backs » ; parenthèses comprises : « DCR (Dolce Camara Remix) » /
    « Dolce Camara (Solo) »), ou deux graphies proches."""
    from src.utils.version_descriptors import meme_socle, titres_confondus

    if meme_socle(a, b) or titres_confondus(a, b) or _titre_sans_feat(a) == _titre_sans_feat(b):
        return True
    na = normalize_title(re.sub(r"\s*[\(\[][^)\]]*[\)\]]", "", a or "")) or normalize_title(a)
    nb = normalize_title(re.sub(r"\s*[\(\[][^)\]]*[\)\]]", "", b or "")) or normalize_title(b)
    if not na or not nb:
        return False
    if na == nb or contains_as_words(na, nb) or contains_as_words(nb, na):
        return True
    if contains_as_words(na, normalize_title(b)) or contains_as_words(nb, normalize_title(a)):
        return True
    return SequenceMatcher(None, na, nb).ratio() >= GRAPHIE_TITRE_MIN


def _relation_legitime(track, autre) -> bool:
    """Deux fiches dont le texte PEUT être commun : ligne sœur, version ou
    graphie du même morceau, relation Genius dans un sens ou l'autre (remix,
    reprise, interpolation, sample…), contenant et contenu."""
    from src.utils.contenants import ids_contenus

    if track.genius_id and autre.genius_id == track.genius_id:
        return True
    if _titres_parents(track.title, autre.title):
        return True
    if autre.id in ids_contenus(track) or track.id in ids_contenus(autre):
        return True
    for a, b in ((track, autre), (autre, track)):
        for rel in a.relationships or []:
            if rel.get("track_id") is not None and rel.get("track_id") == b.id:
                return True
            if b.genius_url and rel.get("url") == b.genius_url:
                return True
            if rel.get("title") and meme_titre_normalise(rel["title"], b.title):
                return True
    return False


def _textes_de_repli(track, refs) -> list[tuple[str, str]]:
    """`[(libellé, texte)]` que rien ne juge : les paroles d'une source autre
    que Genius, et le LRC d'une fiche sans paroles Genius jugeables (avec
    elles, `lrc_d_une_autre_fiche` le juge déjà)."""
    textes = []
    if track.id in refs:
        return textes
    if track.lyrics.text and paroles_de_reference(track.lyrics.text, track.lyrics.source) is None:
        textes.append((f"paroles {track.lyrics.source or '?'}", track.lyrics.text))
    if track.lyrics.synced:
        textes.append((f"LRC {track.lyrics.synced_source or '?'}", track.lyrics.synced))
    return [(lib, t) for lib, t in textes if len(mots(t)) >= MOTS_MIN]


def _texte_de_son_original(track, paires, votes, refs, par_id) -> bool:
    """Le texte de repli est celui de l'ORIGINAL de cette version (ou d'une autre
    version du même morceau) : la page sans lien qui le porte aussi — parodie,
    mashup, reprise au titre changé — n'y change rien (Kendrick « Money Trees
    [Remix] [Mixed] » et « Money Waterfalls », « Humble (Demo) » et « SPELL » ;
    2026-12-22)."""
    return any(
        tid != track.id
        and len(refs[tid][1] & paires) / len(paires) >= PAROLES_AUTRE_MIN
        and _relation_legitime(track, par_id[tid])
        for tid in votes
    )


def paroles_d_une_autre_fiche(track, ctx):
    """Une fiche SANS paroles Genius jugeables porte des paroles de repli
    (Musixmatch, LyricFind, YTM) ou un LRC dont au moins 80 % des paires de
    mots sont dans les paroles Genius d'une AUTRE fiche de l'artiste — sans
    relation qui l'explique (`_relation_legitime`). Rien ne juge ce texte : un
    DÉTECTEUR, pas une règle (des vols probables : « Pardonne moi » ←
    « Pardonnez-moi », Shurik'n « Interlude » ← « Samuraï »). Le refus existe
    (`refuser_paroles_ytm`, retrait du LRC)."""
    refs = _references_bigrammes(ctx)
    textes = _textes_de_repli(track, refs)
    if not textes:
        return None
    par_id = ctx.memo("par_id", lambda: {t.id: t for t in ctx.disco})
    index = _index_bigrammes(ctx)
    meilleur, autre, quels = 0.0, None, []
    for libelle, texte in textes:
        paires = bigrammes(texte)
        if not paires:
            continue
        votes: dict[int, int] = {}
        for b in paires:
            for tid in index.get(b, ()):
                votes[tid] = votes.get(tid, 0) + 1
        for tid in sorted(votes, key=votes.get, reverse=True)[:_CANDIDATES]:
            t = par_id[tid]
            if t is track or t.id == track.id:
                continue
            les_siens = refs[tid][1]
            commun = len(les_siens & paires)
            part = commun / len(paires)
            if (
                part < PAROLES_AUTRE_MIN
                or commun / len(les_siens) < PAROLES_AUTRE_COUVERTES_MIN
                or _relation_legitime(track, t)
            ):
                continue
            if _texte_de_son_original(track, paires, votes, refs, par_id):
                break
            if autre is not None and t.id == autre.id:
                meilleur = max(meilleur, part)
                quels.append(libelle)
            elif part > meilleur:
                meilleur, autre, quels = part, t, [libelle]
    if autre is None:
        return _paroles_d_un_autre_artiste(track, ctx)
    return (
        f"{' et '.join(sorted(set(quels)))} : ceux de « {autre.title} » ? "
        f"({meilleur:.0%} de leurs paires de mots dans ses paroles Genius)",
        {
            "autre": autre.id,
            "part": round(meilleur, 2),
            "textes": sorted(set(quels)),
            "empreinte": f"autre:{autre.genius_id or autre.id}",
        },
    )


def _fiche_d_un_autre_artiste(x: dict) -> object:
    """La candidate de `paroles_entre_artistes.candidates`, en fiche que
    `_relation_legitime` sait lire."""
    from src.models import Track

    t = Track(title=x["title"] or "")
    t.id, t.genius_id, t.genius_url = x["autre"], x["genius_id"], x["genius_url"]
    try:
        relations = json.loads(x["relationships"] or "[]")
    except (TypeError, ValueError):
        relations = []
    t.relationships = relations if isinstance(relations, list) else []
    return t


def _paroles_d_un_autre_artiste(track, ctx):
    """Règle 4 (décision utilisateur 2026-11-22) : le même juge, contre les
    paroles Genius des fiches des AUTRES artistes (lignes sœurs exclues),
    trouvées par la base (`ctx.paroles_autres_artistes`). Un même titre de
    base excuse comme chez l'artiste : simulé sur toute la base, sans cette
    excuse 7 cas sur 8 étaient le même morceau sous deux pages (Rim'K / Sefyu
    « On va te douiller »), un remix et son solo (« Dolce Camara »)."""
    for x in ctx.paroles_autres_artistes.get(track.id, ()):
        if x["part"] < PAROLES_AUTRE_MIN or x["couvert"] < PAROLES_AUTRE_COUVERTES_MIN:
            continue
        if track.genius_id and x["genius_id"] == track.genius_id:
            continue
        if _relation_legitime(track, _fiche_d_un_autre_artiste(x)):
            continue
        return (
            f"{x['texte']} : ceux de « {x['title']} » de {x['artiste']} ? "
            f"({x['part']:.0%} de leurs paires de mots dans ses paroles Genius)",
            {
                "autre": x["autre"],
                "artiste_autre": x["artiste"],
                "part": round(x["part"], 2),
                "textes": [x["texte"]],
                "empreinte": f"autre:{x['genius_id'] or x['autre']}",
            },
        )
    return None


def page_sans_info(track, _ctx=None):
    """Page Genius lue qui ne dit rien (🕳️) : morceau poubelle ou vrai inédit."""
    if sans_info(track):
        return ("page Genius lue sans aucune information (🕳️)", {})
    return None


def page_annotee_sans_trace(track, ctx=None):
    """URL Genius `-annotated` (le tag « Non-Music ») SANS SORTIE OFFICIELLE :
    ni identifiant Spotify, Deezer ou Apple, ni place dans la liste Deezer de
    son album (`sortie_officielle`, décision utilisateur 2026-11-10 : on ne
    garde que ce qui est sorti — skit d'album, vrai morceau mal tagué, piste
    parlée). Une vidéo ne protège plus la page : les skits des « Snippet
    Tape » d'Eminem en ont une. C'est ainsi qu'on a trouvé les pages poubelles
    du 2026-09-26 (29 supprimées sur 47). Une page qui ne dit rien
    (`sans_info`) est déjà montrée pour information (🕳️, décision utilisateur
    2026-10-26) : elle n'est pas une décision de plus (« NICE THAT », « Real
    shit », 2026-10-29)."""
    from src.utils.sortie_officielle import a_un_identifiant, page_non_music

    sortis = ctx.non_music_sortis if ctx is not None else set()
    if (
        page_non_music(track)
        and not a_un_identifiant(track)
        and track.id not in sortis
        and not sans_info(track)
    ):
        return ("page Genius « Non-Music » sans sortie officielle", {})
    return None


def credits_api_seuls(track, _ctx=None):
    """Page lue, et des crédits que SEULE l'API Genius donne (🎫) : la page ne
    les porte pas. Souvent légitimes (Kid Cudi « Programmer »), mais un grand
    nombre trahirait un parseur qui perd des lignes."""
    if not track.last_scraped:
        return None
    api = [c for c in track.credits if c.source == SOURCE_API]
    if api:
        noms = ", ".join(f"{c.name} ({c.role.value})" for c in api[:3])
        return (
            f"{len(api)} crédit(s) 🎫 que la page ne confirme pas : {noms}"
            + ("…" if len(api) > 3 else ""),
            {"credits": [(c.name, c.role.value) for c in api]},
        )
    return None


def _horodatage(valeur):
    """Une date de la fiche (objet ou chaîne ISO) en `datetime` naïf, ou None."""
    from datetime import datetime

    if isinstance(valeur, str):
        try:
            valeur = datetime.fromisoformat(valeur)
        except ValueError:
            return None
    if not isinstance(valeur, datetime):
        return None
    return valeur.replace(tzinfo=None)


def page_relue_apres_l_api(track) -> bool:
    """La page Genius a-t-elle été lue APRÈS la dernière pose possible des
    crédits 🎫 ? Ils viennent du détail `GET /songs/{id}`, daté par
    `genius_detail_checked_at` (e45) : une lecture de la page postérieure les a
    eus sous les yeux et ne les a pas confirmés. Sans date du détail, on ne
    sait pas : non."""
    lu = _horodatage(track.last_scraped)
    detail = _horodatage(track.genius_detail_checked_at)
    return lu is not None and detail is not None and lu >= detail


def nature_credits_api(track, _preuves, _ctx) -> str:
    """Sans AUCUN crédit scrapé, la section crédits n'a rien donné : l'étape
    Crédits la relira (`est_manquant(CREDITS_GENIUS)` ne regarde que la source
    `genius`) — un run, pas une décision. Sauf si la page a été lue APRÈS la
    pose des crédits 🎫 (`page_relue_apres_l_api`) : la lecture les a vus et ne
    les confirme pas, un nouveau run lirait la même page (Kanye « Arguing »,
    « Liberian (Kanye West Mix) », « You Ain't No Model », relues en
    `--force-credits` le 2026-11-15) — une décision (CORRECTIFS 2026-11-14).
    À côté de crédits scrapés, ce sont les compléments que la page ne montre
    pas, GARDÉS en 🎫 par décision utilisateur (2026-09-26) : une information."""
    if any(c.source == SOURCE_SCRAPE for c in track.credits):
        return INFORMATION
    if page_relue_apres_l_api(track):
        return DECISION
    return RUN


#: Les corrections de règle qui CRÉENT une fiche (`revue_auto`, type de
#: l'annulation) : une piste Deezer « absente » (règle C, DA1, A1, R1…) ou un
#: remix d'un tiers venu de Kworb.
_ANNULATIONS_CREATRICES = ("fiche_deezer", "fiche_kworb")


def fiches_creees_par_regle(corrections, tracks) -> dict[int, dict]:
    """PUR. `{track_id: {"correction", "detecteur", "le"}}` des fiches de
    `tracks` créées par une correction de règle encore en vigueur
    (`corrections` : `corrections_revue`, annulation décodée), retrouvées par l'ID
    noté à la création ; par leur `deezer_id` pour les corrections Deezer d'avant
    le 2026-12-22, qui ne le notaient pas."""
    par_deezer = {}
    for t in tracks:
        if t.id and t.deezer_id:
            par_deezer.setdefault(str(t.deezer_id), t.id)
    ids = {t.id for t in tracks if t.id}
    creees: dict[int, dict] = {}
    for c in corrections:
        if c.get("retablie_at"):
            continue
        annulation = c.get("annulation") or {}
        genre = annulation.get("type")
        if genre not in _ANNULATIONS_CREATRICES:
            continue
        if genre == "fiche_deezer" and "creee" not in annulation:
            tid = par_deezer.get(str(annulation.get("deezer_id")))
        else:
            tid = annulation.get("creee") if annulation.get("creee") in ids else None
        if tid is None:
            continue
        creees.setdefault(
            tid,
            {"correction": c.get("id"), "detecteur": c.get("detecteur"), "le": c.get("applied_at")},
        )
    return creees


#: Autres fiches d'un disque, à page Genius ET ID Spotify, qui le prouvent.
FICHES_QUI_PROUVENT_UN_DISQUE = 2


def _sur_un_disque_prouve(track, ctx) -> bool:
    """La fiche créée a une place sur une parution dont au moins
    `FICHES_QUI_PROUVENT_UN_DISQUE` autres fiches de l'artiste ont une page Genius
    et un ID Spotify : le disque est bien le sien, la piste aussi — son absence
    de Spotify n'est que l'échec de la recherche (la fiche s'appelle « X (Version
    <disque>) », Spotify sert « X ») : rien à décider (2026-12-21). Un disque
    dont AUCUNE piste n'a de trace ailleurs (Outkast *Live at Lollapalooza*,
    20 fiches) reste au panneau."""
    positions = ctx.positions or {}
    disques = {p["release_id"] for p in positions.get(track.id, ())}
    if not disques:
        return False
    prouvees: dict = {}
    for t in ctx.disco:
        if t.id == track.id or not (t.genius_id and t.spotify_id):
            continue
        for rid in {p["release_id"] for p in positions.get(t.id, ())} & disques:
            prouvees[rid] = prouvees.get(rid, 0) + 1
    return any(n >= FICHES_QUI_PROUVENT_UN_DISQUE for n in prouvees.values())


def creee_sans_trace(track, ctx=None):
    """Fiche CRÉÉE par une règle (règle C, DA1, A1, Kworb…) qui, une fois son
    étape identité passée, n'a ni ID Spotify ni vidéo : rien d'autre que la
    piste qui l'a fait naître ne la confirme — l'humain (CORRECTIFS, règle C,
    décision du 2026-11-19). « Passée » = Spotify a répondu « pas là » APRÈS
    la création (`spotify_id_checked_at`) ; avant, c'est un run qui manque,
    pas une décision."""
    if ctx is None or track.id not in ctx.creees_par_regle:
        return None
    if track.spotify_id or track.youtube_url or track.videos:
        return None
    origine = ctx.creees_par_regle[track.id]
    cree, verifie = _horodatage(origine.get("le")), _horodatage(track.spotify_id_checked_at)
    if cree is None or verifie is None or verifie < cree:
        return None
    if _sur_un_disque_prouve(track, ctx):
        return None
    return (
        f"fiche créée par règle ({origine.get('detecteur')}) le {cree:%Y-%m-%d}, "
        "sans ID Spotify ni vidéo après l'étape identité",
        {"correction": origine.get("correction"), "empreinte": f"cree:{origine.get('correction')}"},
    )


def cle_doublon(titre: str | None) -> str:
    """Le titre à la casse, aux accents et à la ponctuation près — mais AVEC ses
    descripteurs : « Heartless » et « Heartless (Live) » sont deux fiches
    légitimes (`normalize_title` les confondait : 465 faux doublons chez Kanye)."""
    return _mots(titre).replace(" ", "")


def _interprete(track) -> str:
    """L'interprète de la fiche : depuis e36 le titre n'est plus une identité,
    deux « Heartless » (l'original, une reprise d'un tiers) sont légitimes."""
    return cle_doublon(track.primary_artist_name) if track.is_featuring else ""


def _index_doublons(disco) -> dict[tuple, list]:
    index: dict[tuple, list] = {}
    for t in disco:
        if not t.secondary_role:
            index.setdefault((cle_doublon(t.title), _interprete(t)), []).append(t)
    return index


def _disques_distincts(a, b) -> bool:
    """Deux fiches rangées sur deux disques DIFFÉRENTS (ni sans album, ni
    éditions d'un même disque — « BULLY » / « BULLY - DELUXE ») : deux morceaux
    au même titre, pas un doublon (« Intro » de College Dropout et de
    Graduation, « OUTSIDE » de 2016 et de JACKBOYS 2 — relevé le 2026-09-28)."""
    ca, cb = cle_album(a.album), cle_album(b.album)
    return bool(ca and cb) and not (ca.startswith(cb) or cb.startswith(ca))


def _paroles_distinctes(a, b) -> bool:
    """Les paroles Genius des deux pages DÉMENTENT le doublon : moins de
    `SEUIL_FAUX_BIGRAMMES` de paires de mots communes (l'oracle des LRC : deux
    morceaux différents y tombent à 99 %). Deux morceaux au même titre, pas un
    doublon (« Famous » de *The Life of Pablo* et celui avec Playboi Carti et
    Future, 3 % ; 2026-10-29). Sans paroles jugeables, rien n'est dit."""
    ra = paroles_de_reference(a.lyrics.text, a.lyrics.source)
    rb = paroles_de_reference(b.lyrics.text, b.lyrics.source)
    paires = recouvrement_bigrammes(ra, rb) if ra and rb else None
    return paires is not None and paires < SEUIL_FAUX_BIGRAMMES


def doublon_de_titre(track, ctx):
    """Deux fiches de l'artiste au même titre, à la casse et à la ponctuation
    près (Booba « 3G » / « 3 G ») : doublon à fusionner, ou deux morceaux
    distincts à renommer. UN cas par groupe, porté par la fiche d'identifiant le
    plus bas (une paire en faisait deux, 2026-09-28)."""
    if track.secondary_role:
        return None
    cle = (cle_doublon(track.title), _interprete(track))
    autres = [
        t
        for t in ctx.memo("doublons", lambda: _index_doublons(ctx.disco)).get(cle, [])
        if t is not track
        and not (t.genius_id and track.genius_id and t.genius_id == track.genius_id)
        and not _disques_distincts(t, track)
        and not _paroles_distinctes(t, track)
    ]
    if autres and any(
        t.id is not None and track.id is not None and t.id < track.id for t in autres
    ):
        return None
    if cle[0] and autres:
        return (
            f"même titre que « {autres[0].title} »"
            + (f" ({autres[0].album})" if autres[0].album else " (sans album)")
            + (f" (+{len(autres) - 1})" if len(autres) > 1 else "")
            + (f" — celle-ci : {track.album}" if track.album else ""),
            {"autres": [t.id for t in autres]},
        )
    return None


def doublon_inedit(track, ctx):
    """« X (Unreleased) » à côté de « X » : normalement fusionnés en fin de run
    discographie (`inedits.doublons_inedits`) — un reste ici est un run
    interrompu."""
    from src.utils.inedits import doublons_inedits

    paires = ctx.memo("inedits", lambda: {id(a): g for a, g in doublons_inedits(ctx.disco)})
    gardee = paires.get(id(track))
    if gardee is not None:
        return (f"inédit en double de « {gardee.title} »", {"garde": gardee.id})
    return None


def _index_des_places(ctx) -> dict[tuple, list]:
    """`{emplacement: [fiche]}` des places COMPARABLES de la discographie."""
    from src.utils.positions_disque import cle_d_emplacement

    par_id = {t.id: t for t in ctx.disco if t.id is not None}
    index: dict[tuple, list] = {}
    for tid, places in ctx.positions.items():
        if tid not in par_id:
            continue
        for p in places:
            cle = cle_d_emplacement(p)
            if cle is not None and par_id[tid] not in index.setdefault(cle, []):
                index[cle].append(par_id[tid])
    return index


#: Deux durées d'une même prise (± 2 s, comme le départage des prises du gate
#: Spotify et la garde `titre_annee`).
MEME_PRISE_S = 2


def _meme_cle_doublon(a, b) -> bool:
    return (cle_doublon(a.title), _interprete(a)) == (cle_doublon(b.title), _interprete(b))


def verdict_de_place(a, b) -> str:
    """Ce que disent deux fiches à la même place : la place seule ne prouve rien
    (mesuré le 2026-10-30 sur toute la base : 6 paires, 3 doublons, 2 liens de
    parution faux — « Par Amour » de Dinos rangé sur *Dans ma bulle* de Diam's,
    « Loup noir (A COLORS SHOW) » sur le single « Loup noir » —, 1 à juger par
    Genius), d'où un cas à l'humain, la durée et la version en appui."""
    if a.duration and b.duration and abs(a.duration - b.duration) > TOLERANCE_S:
        return (
            f"durées {a.duration} s / {b.duration} s : deux morceaux, un lien de parution est faux"
        )
    if not meme_version(a.title, b.title):
        return "deux versions : un lien de parution est faux"
    if not (a.duration and b.duration):
        return "même version, durée inconnue"
    if abs(a.duration - b.duration) > MEME_PRISE_S:
        return f"même version, durées voisines ({a.duration} s / {b.duration} s)"
    deux_pages = bool(a.genius_id and b.genius_id)
    return f"même durée ({a.duration} s), même version : un seul morceau ?" + (
        " — deux pages Genius, à juger d'abord par ce qu'en dit Genius" if deux_pages else ""
    )


def meme_place(track, ctx):
    """Deux fiches de l'artiste au MÊME emplacement d'un même disque (même
    parution, même disque, même numéro, numérotation comparable : Deezer ou
    Apple — 2026-10-30, WIP « le numéro de piste comme preuve »). Un seul
    morceau, ou un lien de parution faux : jamais deux morceaux à la même
    place. Les paires au même titre sont aux 👯, qui affichent déjà la place
    (`_appoint_des_places`). Une ligne de rôle secondaire en est (« Par Amour »
    de Dinos, choeurs de Diam's : son lien de parution peut être faux aussi).
    UN cas par paire, porté par la fiche d'identifiant le plus bas."""
    from src.utils.positions_disque import cle_d_emplacement

    if track.id is None:
        return None
    index = ctx.memo("places", lambda: _index_des_places(ctx))
    for p in ctx.positions.get(track.id) or []:
        cle = cle_d_emplacement(p)
        for autre in index.get(cle, []) if cle else []:
            if (
                autre is track
                or autre.id < track.id
                or (autre.genius_id and autre.genius_id == track.genius_id)
                or _meme_cle_doublon(autre, track)
            ):
                continue
            piste = f"{cle[1]}-{cle[2]}" if cle[1] != 1 else str(cle[2])
            return (
                f"même place que « {autre.title} » sur « {p['title']} » (piste {piste}) — "
                + verdict_de_place(track, autre),
                {
                    "autres": [autre.id],
                    "parution": cle[0],
                    "piste": piste,
                    "empreinte": f"{autre.genius_id or f't{autre.id}'}|{cle[0]}|{piste}",
                },
            )
    return None


def _a_la_meme_place(a, b, ctx) -> bool:
    """Les deux fiches partagent un emplacement : c'est un 📀 `meme_place`."""
    from src.utils.positions_disque import cle_d_emplacement

    cles = {cle_d_emplacement(p) for p in ctx.positions.get(a.id) or []} - {None}
    return any(cle_d_emplacement(p) in cles for p in ctx.positions.get(b.id) or [])


def _ids_de_catalogue(t) -> set:
    return {x for x in (t.spotify_id, t.deezer_id, t.isrc) if x}


def _premier_mot(titre: str) -> str:
    mots = normalize_title(titre).split()
    return mots[0] if mots else ""


def _index_pages_genius(ctx) -> dict[str, list]:
    """`{premier mot du titre de base: [page]}` : un tri
    grossier, `meme_titre_de_base` juge ensuite."""
    index: dict[str, list] = {}
    for t in ctx.disco:
        base = titre_de_base(t.title) if t.genius_id else None
        if base:
            index.setdefault(_premier_mot(base), []).append(t)
    return index


def verdict_page_et_plateforme(page, fiche) -> str:
    """Ce que les durées disent d'une fiche Genius et d'une fiche sans page au
    même titre de base (`page_et_fiche_plateforme`)."""
    if not _ids_de_catalogue(page):
        if page.duration and fiche.duration and abs(page.duration - fiche.duration) <= MEME_PRISE_S:
            return (
                f"même durée ({fiche.duration} s), la page n'a aucun identifiant : la fiche "
                "sans page porte sans doute les siens — doublon, à fusionner vers la page"
            )
        return "la page n'a aucun identifiant de catalogue : doublon ou autre prise ?"
    if not (page.duration and fiche.duration):
        return "deux identifiants de catalogue, durée inconnue"
    if abs(page.duration - fiche.duration) <= MEME_PRISE_S:
        return (
            f"même durée ({fiche.duration} s), deux identifiants : deux parutions du même "
            "enregistrement (édition) ou un doublon"
        )
    return (
        f"durées {page.duration} s (page) / {fiche.duration} s (sans page) : une édition — "
        "laquelle est l'original, celle de la page ou l'autre (forme « Make Her Say ») ?"
    )


def skits_de_deux_disques(page, fiche) -> bool:
    """Un skit RÉCURRENT : la page se dit skit, les deux fiches sont rangées
    sur des disques différents et leurs durées (verdicts des catalogues) diffèrent
    au-delà d'une même prise (`MEME_PRISE_S`) — deux enregistrements, pas une édition (« Paul »
    de *The Marshall Mathers LP*, 11 s, et « Paul (Skit) » de *The Slim Shady
    LP*, 15 s ; décision utilisateur 2026-11-13). Un disque inconnu ne dit rien."""
    from src.utils.version_descriptors import est_skit, meme_disque

    if not (est_skit(page.title) or est_skit(fiche.title)):
        return False
    if not (page.album and fiche.album) or meme_disque(page.album, fiche.album):
        return False
    if not (page.duration and fiche.duration):
        return False
    return abs(page.duration - fiche.duration) > MEME_PRISE_S


def page_et_fiche_plateforme(track, ctx):
    """Forme « Make Her Say » (WIP, demande utilisateur 2026-10-26) : une fiche
    SANS page Genius (créée depuis une plateforme) et une fiche Genius de
    l'artiste au même titre de base — même version, aux sous-titres et
    éditions de diffusion près, mêmes parties, même interprète principal —,
    sans identifiant de catalogue commun (`id_catalogue_partage` les juge).
    La fiche sans page peut porter l'ORIGINAL pendant que la page porte une
    édition (« Make Her Say », 2026-10-25), ou être un simple doublon de la
    page. Un titre générique n'est rapproché que sur le même disque ; une paire
    à la même place d'un disque est au 📀. Mesuré le 2026-10-30 : 5 cas (4
    doublons dont la page n'a aucun identifiant, 1 session Deezer « Mr. Ocho
    (Enregistré à Paris) »), plus 3 au 📀 ; tous à l'humain : la fusion n'est
    pas réversible."""
    if track.genius_id or track.genius_url or not _ids_de_catalogue(track):
        return None
    base = titre_de_base(track.title)
    if not base:
        return None
    index = ctx.memo("pages_par_titre_de_base", lambda: _index_pages_genius(ctx))
    for page in index.get(_premier_mot(base), []):
        if (
            page is track
            or not meme_titre_de_base(page.title, track.title)
            or _interprete(page) != _interprete(track)
            or _ids_de_catalogue(page) & _ids_de_catalogue(track)
            or (titre_generique(base) and cle_album(page.album) != cle_album(track.album))
            or _a_la_meme_place(page, track, ctx)
            or skits_de_deux_disques(page, track)
        ):
            continue
        return (
            f"fiche sans page Genius, même titre que la page « {page.title} »"
            + (f" ({page.album})" if page.album else "")
            + " — "
            + verdict_page_et_plateforme(page, track),
            {"autres": [page.id], "empreinte": f"g{page.genius_id}"},
        )
    return _ressortie_a_la_graphie_pres(track, ctx)


def _index_pages_par_disque(ctx) -> dict[str, list]:
    index: dict[str, list] = {}
    for t in ctx.disco:
        if t.genius_id and (cle := cle_album(t.album)):
            index.setdefault(cle, []).append(t)
    return index


def _ressortie_a_la_graphie_pres(track, ctx):
    """La forme des RESSORTIES (2026-11-26) : une mixtape lue par Genius,
    ressortie des années plus tard sur les plateformes, où Deezer a créé une
    seconde fiche sous une autre GRAPHIE du titre (« Hémophile » / « Hémophiles »
    de Kaaris sur Z.E.R.O, « Épouventail » / « Épouvantail » d'Aketo) — que
    `meme_titre_de_base` ne rapproche pas. Seulement sur le MÊME disque (la
    graphie seule ne prouve rien d'un disque à l'autre), mêmes gardes que le
    titre de base. Mesuré le 2026-11-26 : 50 paires sur 73 rapprochées sur un
    même disque, toutes des graphies d'un même morceau. À l'humain : la fusion
    n'est pas réversible."""
    cle = cle_album(track.album)
    if not cle:
        return None
    index = ctx.memo("pages_par_disque", lambda: _index_pages_par_disque(ctx))
    for page in index.get(cle, []):
        if (
            page is track
            or not meme_titre_a_la_graphie_pres(page.title, track.title)
            or _interprete(page) != _interprete(track)
            or _ids_de_catalogue(page) & _ids_de_catalogue(track)
            or _a_la_meme_place(page, track, ctx)
        ):
            continue
        return (
            f"fiche sans page Genius sur « {track.album} », même titre à la graphie près "
            f"que la page « {page.title} » (ressortie sur les plateformes ?) — "
            + verdict_page_et_plateforme(page, track),
            {"autres": [page.id], "empreinte": f"g{page.genius_id}"},
        )
    return None


def meme_enregistrement(track, ctx):
    """Deux fiches de l'artiste aux titres que le juge ne rapproche pas, aux
    paroles Genius à ≥ 90 % et aux durées à ± 2 s, lues par des identifiants
    qu'elles ne partagent pas (`utils.meme_enregistrement`, `ctx.fusions`) : le
    même enregistrement sous deux pages (« Promise Land » / « Promised Land »),
    ou une réédition que le titre nomme mal (« INTERLUDE RELOADED » de Vald) ;
    ou deux fiches au même ISRC dont un titre est joint à l'autre (« 93 Empire »
    de Kery James, `fusion_par_isrc`, versé de `id_partage` le 2026-11-10) ;
    ou deux pages au même texte Genius, ou deux fiches d'un disque au même
    compteur Spotify (versés de `paroles_identiques` et `streams_double` le
    2026-11-11).
    Versé de l'audit le 2026-11-10 : une suspicion d'audit n'avait ni action ni
    mémoire, le « non » de l'utilisateur ne se retenait nulle part. À l'humain :
    la fusion n'est pas réversible ; « ✓ Normal » retient que ce sont deux
    fiches ; « 📎 Noter en édition » garde l'une, l'autre devient son édition
    (`titre_autre` : le sens que les titres désignent). UN cas par paire, porté
    par la fiche d'identifiant le plus bas."""
    paire = ctx.fusions.get(track.id)
    if paire is None:
        return None
    autre = ctx.memo("par_id", lambda: {t.id: t for t in ctx.disco}).get(paire["autre"])
    autre = autre or ctx.pages_supprimees.get(paire["autre"])
    if autre is None:
        return None
    empreinte = f"g{autre.genius_id}" if autre.genius_id else f"t{autre.id}"
    if paire.get("page_recreee"):
        # Pages Genius supprimées (2026-11-23) : la page recréée sous un autre
        # ID que la discographie n'a pas osé rattacher.
        return (
            f"même titre que « {autre.title} »"
            + (f" ({autre.album})" if autre.album else "")
            + f", dont la page Genius #{autre.genius_id}, plus ancienne, est supprimée : "
            "la page recréée par Genius ? — fusionner (garder l'historique de "
            "l'ancienne fiche), ou « ✓ Normal » si ce sont deux morceaux",
            {
                "autres": [autre.id],
                "titre_autre": autre.title,
                "page_recreee": True,
                "empreinte": empreinte,
            },
        )
    if paire.get("isrc"):
        # Versé de `id_partage` (audit) : même ISRC, titre joint à l'autre.
        return (
            f"même ISRC {paire['isrc']} que « {autre.title} », dont le titre est joint à "
            "celui-ci, durées par identifiant à ± 2 s : le même enregistrement sous deux "
            "pages — fusionner ?",
            {
                "autres": [autre.id],
                "titre_autre": autre.title,
                "isrc": paire["isrc"],
                "empreinte": empreinte,
            },
        )
    if paire.get("texte"):
        # Versé de `paroles_identiques` (audit) le 2026-11-11.
        return (
            f"même texte Genius que « {autre.title} »"
            + (f" ({autre.album})" if autre.album else "")
            + ", servi par les deux pages, sans durée par identifiant pour les départager : "
            "doublon de pages Genius ou version que le titre ne nomme pas — fusionner ?",
            {
                "autres": [autre.id],
                "titre_autre": autre.title,
                "texte": True,
                "empreinte": empreinte,
            },
        )
    if paire.get("deux_pages"):
        # Règle 3 (décision utilisateur 2026-11-22).
        return (
            f"même enregistrement que « {autre.title} »"
            + (f" ({autre.album})" if autre.album else "")
            + f" ? {paire['deux_pages']} — fusionner, ou noter l'une en édition de l'autre ?",
            {
                "autres": [autre.id],
                "titre_autre": autre.title,
                "deux_pages": paire["deux_pages"],
                "empreinte": empreinte,
            },
        )
    if paire.get("compteur"):
        # Versé de `streams_double` (audit) le 2026-11-11.
        return (
            f"même compteur Spotify ({paire['compteur']:,}) que « {autre.title} », sur le même "
            "disque, sans ID Spotify commun ni durées contraires : le même enregistrement "
            "sous deux fiches — fusionner ?",
            {
                "autres": [autre.id],
                "titre_autre": autre.title,
                "compteur": paire["compteur"],
                "empreinte": empreinte,
            },
        )
    return (
        f"mêmes paroles Genius que « {autre.title} »"
        + (f" ({autre.album})" if autre.album else "")
        + f" à {paire['paroles']:.0%}, durées par identifiant à {paire['ecart']} s : "
        "le même enregistrement sous deux pages — fusionner ?",
        {
            "autres": [autre.id],
            "titre_autre": autre.title,
            "paroles": paire["paroles"],
            "empreinte": empreinte,
        },
    )


def page_remplacante(track, ctx):
    """La page Genius de la fiche est supprimée et la recherche a trouvé une ou
    plusieurs pages au même titre, sans pouvoir trancher : plusieurs candidates,
    aucun second indice (disque, durée), ou l'artiste n'y est pas crédité
    (`pages_supprimees.chercher_remplacantes`, 2026-12-19)."""
    suites = ctx.pages_candidates.get(track.id)
    if not suites:
        return None
    from src.services.pages_supprimees import Candidate

    prises = ctx.memo("pages_genius", lambda: {t.genius_id for t in ctx.disco if t.genius_id})
    pages = sorted((Candidate.de_cle(s) for s in suites), key=lambda p: p.genius_id)
    pages = [p for p in pages if p.genius_id not in prises]
    if not pages:
        return None
    return (
        f"sa page Genius #{track.genius_id} est supprimée ; la remplaçante ? "
        + " ; ".join(
            f"« {p.titre} » de {p.artiste}"
            + (f" ({p.album})" if p.album else "")
            + f" {p.adresse}"
            + ("" if p.credite else " — l'artiste n'y est pas crédité")
            for p in pages
        ),
        {
            # Les seules que l'action peut rattacher.
            "pages": [[p.genius_id, p.artiste] for p in pages if p.credite],
            "empreinte": "p" + ",".join(str(p.genius_id) for p in pages),
        },
    )


def hors_du_disque(track, ctx):
    """Une fiche rangée sur un disque dont la liste Deezer ne la contient ni
    par identifiant, ni par ISRC, ni par titre, et dont la piste Deezer, lue par
    son ID, est sur un AUTRE disque (`utils.appartenance_disque`,
    `ctx.hors_disque`) : « Tulum, México » rangé par sa page Genius dans M.A.N
    (2026-11-03). Versé de l'audit le 2026-11-11 : la suspicion n'avait ni
    action ni mémoire. À l'humain — une édition physique peut la contenir, ce
    que dit souvent la page Genius : « 💿 Sortir du disque » délie et retient le
    retrait (refus `parution`), « ✓ Normal » retient qu'elle y est. Le témoin
    Apple (liste iTunes du code-barres) est indépendant de Deezer."""
    x = ctx.hors_disque.get(track.id)
    if x is None:
        return None
    from src.utils.corrections_fiches import cle_parution

    return (
        f"rangée sur « {x['parution']} », absente de sa liste Deezer "
        f"({x['pistes_deezer']} pistes) ; sa piste Deezer est sur « {x['album_deezer']} » "
        f"— {x['apple']} : la sortir du disque ?",
        {
            "release_id": x["release_id"],
            "parution": x["parution"],
            "album_deezer": x["album_deezer"],
            "remplacement": x["remplacement"],
            "apple": x["apple"],
            "empreinte": f"r{cle_parution(x['parution'])}",
        },
    )


# ── Vidéos, streams, dates ──────────────────────────────────────────────────


def _video_couvre(socle: str, titre_video: str) -> bool:
    if not socle:
        return True
    if set(socle.split()) <= set(titre_video.split()):
        return True
    if socle.replace(" ", "") in titre_video.replace(" ", ""):
        return True  # « N°10 » / « N° 10 »
    mots_socle = socle.split()
    if len(mots_socle) >= 4 and "".join(m[0] for m in mots_socle) in titre_video.split():
        # Le SIGLE du titre (« LMLVSB » pour « La mort leur va si bien »),
        # mot entier, à partir de quatre mots (2026-09-28 : faux positifs relevés
        # en échantillon ; en deçà, deux ou trois lettres se trouvent partout).
        return True
    n = len(socle)
    fenetres = (titre_video[i : i + n] for i in range(max(1, len(titre_video) - n + 1)))
    return max((SequenceMatcher(None, socle, f).ratio() for f in fenetres), default=0) >= (
        SIMILARITE_VIDEO
    )


def _une_lettre_pres(a: str, b: str) -> bool:
    """Distance d'édition ≤ 1 (« vu » / « vue »), même initiale."""
    if a == b:
        return True
    if not a or not b or a[0] != b[0] or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b, strict=True)) == 1
    court, long_ = (a, b) if len(a) < len(b) else (b, a)
    return any(long_[:i] + long_[i + 1 :] == court for i in range(len(long_)))


def _mots_a_une_lettre(socle: str, titre_video: str) -> bool:
    """Chaque mot du titre (≥ 3 mots) se retrouve dans la vidéo à une lettre
    près : « Vu D'Ici » / « Vue d'ici » (2026-09-28, faux positifs relevés)."""
    mots_socle, mots_video = socle.split(), titre_video.split()
    return len(mots_socle) >= 3 and all(
        any(_une_lettre_pres(m, v) for v in mots_video) for m in mots_socle
    )


_FREESTYLE_RE = re.compile(r"\bfreestyles?\b", re.IGNORECASE)


def _freestyle_d_emission(track, titre_video: str) -> bool:
    """Un freestyle (ou une session d'émission) n'a pas de « titre » que la
    vidéo reprendrait : « Gros freestyle de L'Entourage en live dans Planète
    Rap ! » est publié « L'Entourage - Freestyle [Part. 1] #PlanèteRap ». Une
    vidéo de freestyle ou de l'émission le couvre (2026-09-28)."""
    titre = track.title or ""
    if not (_FREESTYLE_RE.search(titre) or session_live(track)):
        return False
    return bool(_FREESTYLE_RE.search(titre_video) or _EMISSION_RE.search(titre_video))


_SESSION_NOMMEE_RE = re.compile(
    r"tiny\s*desk|colors|concert|show|tour|unplugged|storytellers|sessions?", re.IGNORECASE
)


def _titres_alternatifs(track) -> list[str]:
    """Le contenu d'une parenthèse qui n'est PAS un descripteur de version est
    un titre alternatif : « Bigger Than You (Do It Alone) », « Intro (Table
    d'écoute) ». Deux mots au moins (un mot seul se trouve partout)."""
    alternatifs = []
    for contenu in re.findall(r"[\(\[]([^)\]]+)[\)\]]", track.title or ""):
        mots_p = _mots(contenu)
        if (
            len(mots_p.split()) >= 2
            and not porte_une_version(f"x ({contenu})")
            # Un nom de SESSION n'est pas un titre : « Temptations (Tiny Desk
            # Home) » était couvert par le Tiny Desk de Ty Dolla $ign.
            and not _CONTEXTE_RE.search(contenu)
            and not _SESSION_NOMMEE_RE.search(contenu)
        ):
            alternatifs.append(mots_p)
    return alternatifs


#: Apostrophes typographiques : `_mots` les PERD (non ASCII) quand l'apostrophe
#: droite fait une coupure — « Qu’est-ce » donnait « quest », « Qu'est » « qu
#: est » (Shurik'n, 2026-10-31).
_APOSTROPHES = str.maketrans({"’": "'", "‘": "'", "ʼ": "'", "´": "'", "`": "'"})
_MOIS = {
    "janvier": "jan",
    "january": "jan",
    "fevrier": "feb",
    "february": "feb",
    "fev": "feb",
    "mars": "mar",
    "march": "mar",
    "avril": "apr",
    "april": "apr",
    "avr": "apr",
    "mai": "may",
    "juin": "jun",
    "june": "jun",
    "juillet": "jul",
    "july": "jul",
    "juil": "jul",
    "aout": "aug",
    "august": "aug",
    "septembre": "sep",
    "september": "sep",
    "sept": "sep",
    "octobre": "oct",
    "october": "oct",
    "novembre": "nov",
    "november": "nov",
    "decembre": "dec",
    "december": "dec",
}
#: Un MOIS ne s'abrège qu'après un jour (« 17 Octobre » / « 17-Oct ») : seul,
#: « Mars » ou « Mai » est un titre.
_DATE_RE = re.compile(r"\b(\d{1,2}) (" + "|".join(_MOIS) + r")\b")
_ORDINAUX = {
    "premier": "1e",
    "premiere": "1e",
    "deuxieme": "2e",
    "troisieme": "3e",
    "quatrieme": "4e",
    "cinquieme": "5e",
    "sixieme": "6e",
    "septieme": "7e",
    "huitieme": "8e",
    "neuvieme": "9e",
    "dixieme": "10e",
    "onzieme": "11e",
    "douzieme": "12e",
    "treizieme": "13e",
    "quatorzieme": "14e",
    "quinzieme": "15e",
    "seizieme": "16e",
    "dix septieme": "17e",
    "dix huitieme": "18e",
    "dix neuvieme": "19e",
    "vingtieme": "20e",
}
_ORDINAL_CHIFFRE_RE = re.compile(r"\b(\d{1,2})(?:e|eme|ieme|er|ere)\b")
_ORDINAL_MOT_RE = re.compile(r"\b(" + "|".join(_ORDINAUX) + r")\b")


def _mots_d_un_titre(texte: str | None) -> str:
    """`_mots` d'un titre comparé à une vidéo, sous une forme commune aux deux
    graphies : apostrophes typographiques, dates abrégées (« 11 Septembre » /
    « 11-Sep »), ordinaux en chiffres (« La Cinquième Saison » / « La 5ème
    saison ») — Médine, MC Solaar, Shurik'n (2026-10-31)."""
    t = _mots((texte or "").translate(_APOSTROPHES))
    t = _DATE_RE.sub(lambda m: f"{m.group(1)} {_MOIS[m.group(2)]}", t)
    t = _ORDINAL_CHIFFRE_RE.sub(r"\1e", t)
    return _ORDINAL_MOT_RE.sub(lambda m: _ORDINAUX[m.group(1)], t)


#: « Entre les lignes : prière » : chaque côté peut être le titre publié.
_DEUX_POINTS_RE = re.compile(r"\s*:\s+")


def _parties_deux_points(track) -> list[str]:
    """Les côtés d'un titre « A : B », sauf un descripteur de version."""
    morceaux = _DEUX_POINTS_RE.split(track.title or "")
    if len(morceaux) < 2:
        return []
    return [
        _mots(m)
        for m in morceaux
        if _mots(m) and not porte_une_version(f"x ({m})") and not _CONTEXTE_RE.search(m)
    ]


def _video_prouvee(track, v) -> bool:
    """Durée de la vidéo à 2 s d'une durée INDÉPENDANTE d'elle (ni tirée d'une
    vidéo, ni legacy : `duree_temoin` retomberait sur la colonne, qui peut venir
    d'elle), ET chaîne « X - Topic » d'un interprète de la fiche ou page d'album
    YTM. Les appelants sans durée ni chaîne n'ont pas cette preuve : rien."""
    duree = getattr(v, "duration", None)
    if not duree:
        return False
    independantes = []
    for source, d in (track.durations_observees or {}).items():
        if d and source not in _DUREES_HORS_JUGE:
            try:
                independantes.append(int(float(d)))
            except (TypeError, ValueError):
                continue
    if not any(abs(d - duree) <= 2 for d in independantes):
        return False
    if v.source == "ytm_album":
        return True
    chaine = getattr(v, "channel", None) or ""
    if not chaine.endswith(" - Topic"):
        return False
    return _place_de_l_artiste(track, chaine.removesuffix(" - Topic")) != "étranger"


def video_nomme(track, v) -> bool:
    """Le titre de la vidéo `v` nomme-t-il le morceau `track` ?"""
    socle = _mots_d_un_titre(socle_du_titre(track.title))
    # Une parenthèse qui n'est pas un descripteur fait partie du titre Genius
    # (« Pursuit of Happiness (Nightmare) » : le clip officiel ne la porte pas) —
    # sauf sur un titre générique, qu'elle seule distingue (« Intro (A2) »).
    # Le nom de SON disque que Genius ajoute à un générique (« Intro - Savoir
    # et Vivre Ensemble » sur *Savoir & vivre ensemble*, 2026-11-15) part aussi :
    # la vidéo Topic s'appelle « Intro », et le générique exige alors la preuve.
    # Des appelants passent une fiche réduite à son titre (audit `duree_youtube`,
    # désignation YTM) : sans disque, rien à retirer.
    from src.utils.version_descriptors import titre_sans_son_disque

    sans_disque = titre_sans_son_disque(track.title, getattr(track, "album", None))
    nu = _mots_d_un_titre(re.sub(r"\s*[\(\[][^)\]]*[\)\]]", "", sans_disque))
    titre = _mots_d_un_titre(v.title)
    if titre_generique(nu):
        # … mais la vidéo que la page Genius du morceau désigne elle-même, et
        # qui porte le mot générique (« Intro (0.9) » → « Intro », « Outro
        # (A2) » → « Booba - Outro (Son Officiel) »), est bien la sienne.
        if v.source == "genius_media" and set(nu.split()) <= set(titre.split()):
            return True
        # Ou que son disque désigne : chaîne Topic d'un interprète, ou page
        # d'album YTM, ET durée à 2 s d'un catalogue (« Intro (LAX) »).
        if set(nu.split()) <= set(titre.split()) and _video_prouvee(track, v):
            return True
        nu = socle
    variantes = [socle, *_parties_de_medley(track)]
    if _FREESTYLE_RE.search(track.title or ""):
        # « Rap contenders freestyle » est publié « Rap Contenders » : le mot
        # « freestyle » manque souvent à la vidéo, le reste la nomme.
        sans = _mots(_FREESTYLE_RE.sub(" ", socle_du_titre(track.title)))
        if sans:
            variantes.append(sans)
    # « A : B » : A nomme souvent la série (« 8 Mile: … », « DAYS BEFORE RODEO: … ») :
    # mesuré le 2026-11-06, le juge souple sur les deux côtés faisait compter 40 M
    # de vues de scènes de film et un concert de 54 min. Seul le DERNIER côté, de
    # deux mots au moins et en mots exacts, suffit ; un autre exige la preuve.
    nommes = [p for p in _parties_deux_points(track) if set(p.split()) <= set(titre.split())]
    if nommes:
        dernier = _mots(_DEUX_POINTS_RE.split(track.title or "")[-1])
        if (dernier in nommes and len(dernier.split()) >= 2) or _video_prouvee(track, v):
            return True
    return (
        any(_video_couvre(x, titre) or _mots_a_une_lettre(x, titre) for x in variantes)
        or _video_couvre(nu, titre)
        or any(_video_couvre(alt, titre) for alt in _titres_alternatifs(track))
        or _freestyle_d_emission(track, v.title)
    )


def _parties_de_medley(track) -> list[str]:
    """« Solitaire / Leçon de vie » : la vidéo d'un medley en nomme une partie."""
    parties = [_mots(p) for p in (track.title or "").split("/")]
    return [p for p in parties if p] if len(parties) > 1 else []


def _proprietaires_des_videos(ctx) -> dict[str, list]:
    """`{video_id: [fiches qui la portent]}` — mémorisé par ouverture."""

    def fabrique():
        par_video: dict[str, list] = {}
        for t in ctx.disco:
            for v in t.videos or []:
                if v.video_id:
                    par_video.setdefault(v.video_id, []).append(t)
        return par_video

    return ctx.memo("proprietaires_videos", fabrique)


def _nombre_de_pages(proprietaires: dict, video_id: str) -> int:
    """Combien d'ENREGISTREMENTS portent la vidéo : les lignes sœurs (même
    page Genius, chez un groupe et chez son membre, réunis par la
    discographie) n'en font qu'un — compter les lignes en faisait un partage."""
    return len({_page(t) for t in proprietaires.get(video_id, ())})


def raison_du_refus_de_recherche(track, recherche: dict) -> str:
    """Pourquoi le score refuse ce que la recherche a vu : « artiste » (aucun
    artiste du résultat n'est un artiste de la fiche — « Outro » de Dimeh
    Todo sur celui de Di-Meh), « version » (un remixeur étranger à la fiche —
    « In Common (Kaskade Remix) » sur le remix avec Travis), sinon « titre »
    (ressemblance, titre générique sans disque, partie) : l'humain."""
    from src.utils.title_matching import noms_de_meme_graphie
    from src.utils.version_heritage import remixeur_etranger
    from src.youtube.youtube_searcher import formes_publiees, invites_nommes

    titre = recherche.get("titre") or ""
    connus = [
        n
        for n in (
            track.artist.name if track.artist else None,
            track.primary_artist_name,
            *(track.featured_artists or "").split(","),
        )
        if n and n.strip()
    ]
    vus = [*(recherche.get("artistes") or []), *invites_nommes(titre)]
    if vus and not any(noms_de_meme_graphie(v, c) for v in vus for c in connus):
        return "artiste"
    if any(remixeur_etranger(track.title, forme, connus) for forme in formes_publiees(titre)):
        return "version"
    return "titre"


#: Les refus que les données MONTRENT : une règle retire le lien.
RAISONS_MONTREES = ("artiste", "version")


def recherche_perimee(track, _ctx=None):
    """Une vidéo posée par la RECHERCHE que le score courant refuse : ses vues
    ne comptent déjà plus (`vues_comptees`, décision 2026-10-20) ; reste à
    retirer le lien, ou à le valider (✔️ : il passe en `manual`). Ce qui était
    une famille de l'audit (2026-10-29) : le panneau le tranche. UN cas par
    fiche, une raison montrée d'abord."""
    from src.services.vues_comptees import recherche_valide

    refusees = [
        (raison_du_refus_de_recherche(track, v.recherche), v)
        for v in track.videos or []
        if v.source == "search_auto"
        and v.recherche
        and not recherche_valide(track, v.recherche, v.duration)
    ]
    if not refusees:
        return None
    raison, v = min(refusees, key=lambda rv: (rv[0] not in RAISONS_MONTREES, -(rv[1].views or 0)))
    vus = ", ".join(v.recherche.get("artistes") or []) or "?"
    return (
        f"la recherche a vu « {v.recherche.get('titre')} » ({vus}) : le score le refuse "
        f"({raison}), ses vues ne comptent pas",
        {
            "video_id": v.video_id,
            "track_ids": [track.id],
            "raison": raison,
            "impact": v.views or 0,
        },
    )


#: Sources de durée de la fiche tirées d'une VIDÉO : elles ne jugent pas une
#: vidéo (l'une d'elles peut venir de celle-ci).
_DUREES_DE_VIDEO = frozenset({"youtube_video", "youtube_officiel"})
#: Écart au-delà duquel une durée dément la vidéo : celui des actions
#: DESTRUCTIVES (`politiques_revue.ECART_VERSION_S`) — « Banlieue » de 113 et
#: la vidéo de Rim'K (membre du groupe), 9 s d'écart, restent à l'humain.
_ECART_LIEN_ETRANGER_S = 10


def video_d_une_autre_chaine(track, ctx=None):
    """Une vidéo que la fiche porte SEULE, dont la chaîne (e63, « X - Topic » ou
    officielle déclarée) nomme un artiste ÉTRANGER à la fiche (ni son
    principal, ni un invité, ni l'artiste de la ligne) ET dont la durée (e62)
    contredit, de plus de `_ECART_LIEN_ETRANGER_S`, TOUTES les durées de la fiche
    — au moins un catalogue lu par ID parmi elles, aucune source hors vidéo
    d'accord : le morceau d'un autre (« Viser la victoire » d'Admiral T portait
    « Promis à la victoire » de Kery James). La chaîne seule ne prouve rien :
    groupe, label, artiste en tête de la parution (320 vidéos sur 409 à la
    durée des catalogues, mesuré le 2026-10-29) ; sans durée à comparer, ou
    une durée d'accord (« Welcome To The World », Discogs 185 s = la vidéo
    de Kevin Rudolf 184 s, l'ID Spotify à 254 s peut être le faux), rien."""
    if not track.videos:
        return None
    proprietaires = _proprietaires_des_videos(ctx) if ctx is not None else {}
    observees = track.durations_observees or {}
    catalogues = [int(d) for s in _DUREES_PAR_ID if (d := observees.get(s))]
    hors_video = [
        int(d) for s, d in observees.items() if d and s not in _DUREES_DE_VIDEO and s != "legacy"
    ]
    if not catalogues:
        return None
    for v in track.videos:
        if not v.duration or not v.channel:
            continue
        if len({_page(t) for t in proprietaires.get(v.video_id, [track])}) > 1:
            continue  # partagée : `video_partagee` la juge
        chaine = _chaine_de([track], v.video_id)
        if chaine is None or _place_de_l_artiste(track, chaine[1]) != "étranger":
            continue
        if any(abs(d - v.duration) <= _ECART_LIEN_ETRANGER_S for d in hors_video):
            continue
        return (
            f"vidéo de « {chaine[0]} » ({v.duration} s) : ni l'artiste ni la durée de la "
            f"fiche ({', '.join(f'{d} s' for d in sorted(set(catalogues)))})",
            {
                "video_id": v.video_id,
                "track_ids": [track.id],
                "chaine": chaine[0],
                "duree_video": v.duration,
                "impact": v.views or 0,
            },
        )
    return None


def recherche_dementie(track, ctx=None):
    """Une vidéo posée par la RECHERCHE, que la fiche porte seule, dont le titre
    VU n'est pas celui de la fiche (titre contenu, mot en plus : « Final
    Disconnect » de Seven sur « Disconnect ») ET dont la durée (e62) est
    démentie de plus de `_ECART_LIEN_ETRANGER_S` par au moins deux catalogues
    lus par ID, d'accord entre eux à `TOLERANCE_S` : un autre morceau, dont la
    durée prenait la colonne et les vues comptaient (2026-11-01 : simulé sur la
    base, 6 vidéos sur 59 titres non équivalents, toutes un autre morceau ou
    une autre partie — « I Want Your Love » sur « I Want You », l'« Article 2 »
    sur l'« Article 3 »). Le gate Spotify et SongBPM exigent déjà une durée
    pour un titre contenu (2026-10-15, `cccebc7`) ; la recherche YouTube non."""
    from src.utils.version_descriptors import titres_equivalents

    if not track.videos:
        return None
    observees = track.durations_observees or {}
    catalogues = sorted(int(d) for s in _DUREES_PAR_ID if (d := observees.get(s)))
    if len(catalogues) < 2 or catalogues[-1] - catalogues[0] > TOLERANCE_S:
        return None
    proprietaires = _proprietaires_des_videos(ctx) if ctx is not None else {}
    for v in sorted(track.videos, key=lambda x: -(x.views or 0)):
        if v.source != "search_auto" or not v.recherche or not v.duration:
            continue
        vu = v.recherche.get("titre") or ""
        if titres_equivalents(track.title, vu):
            continue
        if len({_page(t) for t in proprietaires.get(v.video_id, [track])}) > 1:
            continue  # partagée : `video_partagee` la juge
        if any(abs(d - v.duration) <= _ECART_LIEN_ETRANGER_S for d in catalogues):
            continue
        return (
            f"la recherche a posé « {vu} » ({v.duration} s) : ni le titre ni la durée "
            f"des catalogues ({', '.join(f'{d} s' for d in sorted(set(catalogues)))})",
            {
                "video_id": v.video_id,
                "track_ids": [track.id],
                "titre_vu": vu,
                "duree_video": v.duration,
                "impact": v.views or 0,
            },
        )
    return None


#: Une vidéo Genius qui ne NOMME pas le morceau et dure plus de 3 fois sa
#: durée n'est pas le morceau : concert, émission, compilation. Mesuré sur la
#: copie du 2026-10-30 (7 877 vidéos `genius_media` à durée connue) : les
#: vidéos muettes d'une seule page au-delà de 3,8 × sont toutes de cette sorte
#: (Tiny Desk entier 6,1 ×, « 1 son en 1H » de Booska-P 4,3 ×, « Freshmen
#: Adjustment Mixtape Tracks 1-5 » 3,9 ×, set de Rolling Loud 3,8 ×), puis
#: rien jusqu'à 1,8 × (« I Luv The Hood », le morceau lui-même, que le titre
#: nomme mal) : 3 est au milieu de l'écart.
RATIO_VIDEO_MUETTE = 3
#: Une vidéo qui NOMME le morceau peut être un clip long : court métrage, film
#: (« WTP » de Teyana Taylor 3,1 ×, « Runaway (Full-length Film) » 3,8 ×,
#: « Neverland (Short Film) » 2,4 ×). Au-delà de 4 ×, titre et durée se
#: contredisent (version longue, original samplé — « Sinnerman » de Nina
#: Simone sur le morceau d'une soul mix) : l'humain.
RATIO_VIDEO_NOMMEE = 4
#: Durées de la fiche qui ne jugent pas une vidéo : celles tirées des vidéos
#: (l'une peut venir d'elle) et `legacy` (contredit, ne soutient pas).
_DUREES_HORS_JUGE = _DUREES_DE_VIDEO | {"youtube", "legacy"}


#: Garde-fous de `coupe_de_catalogue` : le débit des paroles sur la vidéo doit
#: être celui d'un morceau (We Back, So Wrong, Poison Bananas : 2,9 à 3 mots/s),
#: pas d'un film ni d'une émission ; la vidéo ne dépasse pas 15 min.
DEBIT_VIDEO_COMPLETE = (1.5, 5.0)
VIDEO_COMPLETE_MAX_S = 900
MOTS_MIN_COUPE = 100


def coupe_de_catalogue(track, ctx=None):
    """Tous les catalogues servent une COUPE : les paroles Genius ne tiennent
    pas dans la durée (plus de 8 mots/s), et la vidéo de la page, elle, est le
    morceau entier (D12 « We Back » : Deezer et YTM 48 s pour 727 mots, vidéo de
    251 s ; Young Buck « So Wrong » : 72 s, vidéo de 261 s). Décision utilisateur
    2026-11-04 : le catalogue passe en édition, la durée est celle de la vidéo.

    Exception à « un clip ne donne jamais sa durée » : elle ne joue qu'au-delà
    de 8 mots/s, et seulement si TOUS les garde-fous passent — une seule vidéo
    de la page, qui nomme le morceau, dans sa version, aucune mention de clip,
    portée par cette seule page, interprète principal nommé au titre ou à la
    chaîne, débit de morceau, moins de 15 min. Simulée sur toute la base : 3 cas
    (dont « Poison Bananas », un ID d'un autre retiré à part) ; entre 5 et 8
    mots/s, elle n'agit pas, même quand les garde-fous passeraient."""
    paroles = track.lyrics.text
    mots = len((paroles or "").split())
    if not track.duration or mots < MOTS_MIN_COUPE:
        return None
    if not trop_courte_pour_les_paroles(track.duration, paroles):
        return None
    if segment_de_dj_mix(track.title, track.album):
        return None
    from src.utils.corrections_fiches import segment_de_mixtape

    if segment_de_mixtape(track):
        return None
    media = [v for v in track.videos or [] if v.source == "genius_media" and v.duration]
    if len(media) != 1:
        return None
    v = media[0]
    if v.duration > VIDEO_COMPLETE_MAX_S:
        return None
    if not DEBIT_VIDEO_COMPLETE[0] <= mots / v.duration <= DEBIT_VIDEO_COMPLETE[1]:
        return None
    if CLIP.search(v.title or "") or not video_nomme(track, v):
        return None
    if not meme_version_publiee(track.title, v.title):
        return None
    if porte_une_version(v.title) and not porte_une_version(track.title):
        return None
    proprietaires = _proprietaires_des_videos(ctx) if ctx is not None else {}
    if _nombre_de_pages(proprietaires, v.video_id) > 1:
        return None
    principal = track.primary_artist_name or (track.artist.name if track.artist else None)
    if not principal or not (
        contains_as_words(principal, v.title) or contains_as_words(principal, v.channel or "")
    ):
        return None
    return (
        f"coupe de catalogue : {track.duration} s pour {mots} mots, "
        f"vidéo de la page « {v.title} » {v.duration} s",
        {
            "video_id": v.video_id,
            "duree_video": v.duration,
            "duree_catalogue": track.duration,
            "empreinte": v.video_id,
        },
    )


def video_trop_longue(track, ctx=None):
    """Une vidéo posée par la page Genius (`genius_media`), qu'aucune autre
    page ne porte, BIEN plus longue que le morceau : plus de
    `RATIO_VIDEO_MUETTE` fois la plus longue de ses durées indépendantes
    (catalogues, SongBPM, Discogs, hit YTM — ni vidéo, ni legacy) quand son
    titre ne nomme pas le morceau — le concert, l'émission, la compilation où
    il passe (« BlackBird » de Planète Rap, 58 min, sur « LEGO » de B.B.
    Jacques) : `retirer`, une règle retire le lien. Plus de
    `RATIO_VIDEO_NOMMEE` fois quand le titre le nomme : titre et durée se
    contredisent, l'humain. La vidéo d'un disque ENTIER (comptée à l'album,
    `contenants.video_de_disque`), une page qui en CONTIENT d'autres (medley,
    album entier), une vidéo portée par plusieurs pages (`video_partagee`) ou
    une fiche sans durée indépendante : rien. Un CLIP qui nomme le morceau
    (court métrage, film) non plus : il ne donne jamais sa durée, ses vues
    comptent (BEN plg « Quitter la fête (Court métrage) », 2026-10-31)."""
    from src.utils.contenants import est_contenant, video_de_disque

    if not track.videos or est_contenant(track):
        return None
    durees = []
    for source, d in (track.durations_observees or {}).items():
        if d and source not in _DUREES_HORS_JUGE:
            try:
                durees.append(int(float(d)))
            except (TypeError, ValueError):
                continue
    reference = max(durees, default=0)
    if reference <= 0:
        return None
    proprietaires = _proprietaires_des_videos(ctx) if ctx is not None else {}
    for v in sorted(track.videos, key=lambda x: -(x.views or 0)):
        if v.source != "genius_media" or not v.duration:
            continue
        if len({_page(t) for t in proprietaires.get(v.video_id, [track])}) > 1:
            continue  # partagée : `video_partagee` la juge
        if video_de_disque(v.title, track.album):
            continue
        nommee = video_nomme(track, v)
        if nommee and CLIP.search(v.title or ""):
            continue  # un clip qui le nomme ne donne pas sa durée : rien à juger
        ratio = v.duration / reference
        if ratio <= (RATIO_VIDEO_NOMMEE if nommee else RATIO_VIDEO_MUETTE):
            continue
        fois = f"{ratio:.1f}".replace(".", ",")
        if nommee:
            motif = (
                f"vidéo « {v.title} » ({v.duration} s) : {fois} fois la durée du morceau "
                f"({reference} s), mais elle le nomme — version longue, film, autre enregistrement ?"
            )
        else:
            motif = (
                f"vidéo « {v.title} » ({v.duration} s) : {fois} fois la durée du morceau "
                f"({reference} s), et elle ne le nomme pas — concert, émission ou compilation"
            )
        return (
            motif,
            {
                "video_id": v.video_id,
                "track_ids": [track.id],
                "duree_video": v.duration,
                "duree_fiche": reference,
                "retirer": not nommee,
                "impact": v.views or 0,
            },
        )
    return None


_LANGUES_DE_TRADUCTION = (
    "english|french|fran[cç]ais|anglais|spanish|german|italian|portuguese|russian|turkish|"
    "hindi|arabic|polish|dutch|japanese|korean|chinese"
)
_TRADUIT = r"translat(?:e|ed|ions?)"
#: « Seum (english translate) », « [English Translation] », « Racailles English
#: translation », « traduction anglaise ». La langue est exigée : « Lost in
#: Translation » de Logic est un morceau.
_TRADUCTION_DANS_LE_TITRE_RE = re.compile(
    rf"\b(?:{_LANGUES_DE_TRADUCTION})\s+{_TRADUIT}\b|\btraduction\s+(?:anglaise|fran[cç]aise)\b",
    re.IGNORECASE,
)
#: Les pages des comptes de traduction de Genius (« Genius-hindi-translations-… »,
#: « Genius-traductions-francaises-… ») et le même descripteur dans l'adresse.
_TRADUCTION_DANS_L_ADRESSE_RE = re.compile(
    rf"genius\.com/genius-[a-z0-9-]*(?:translations?|traductions?|traducoes|traducciones)-"
    rf"|-(?:{_LANGUES_DE_TRADUCTION})-{_TRADUIT}-lyrics",
    re.IGNORECASE,
)


def est_page_de_traduction(titre: str | None, adresse: str | None) -> bool:
    """PUR. La page Genius d'une TRADUCTION (la relation `translation_of` n'est
    sur aucune fiche, mesuré le 2026-11-06) : ni « Lost in Translation », ni une
    version chantée (« (english version) » de MC Solaar, « (French Version) »)."""
    from src.utils.pages_genius import titre_de_traduction

    return bool(
        titre_de_traduction(titre)
        or _TRADUCTION_DANS_LE_TITRE_RE.search(titre or "")
        or _TRADUCTION_DANS_L_ADRESSE_RE.search(adresse or "")
    )


def page_traduction(track, _ctx=None):
    """Une page de traduction n'est pas un morceau, et elle prend le média de
    l'original : la vidéo devient « partagée » chez l'artiste et sort de son total
    (« Seum » 5 538 vues chez Vald, 2 265 391 chez Tunisiano, 5,2 M écartés sur 3
    fiches, 2026-11-06). Une page DÉSACTIVÉE reste une ligne de `tracks` et
    continuerait à partager la vidéo (`_recalculer_vues_ytm`) : la règle la
    supprime et la note supprimée, comme les pages de prose."""
    if not track.genius_id or not est_page_de_traduction(track.title, track.genius_url):
        return None
    return (
        f"page de traduction ({track.genius_url}) : ce n'est pas un morceau",
        {"impact": 0},
    )


#: Interrupteur de la règle des liens morts, décidée par l'utilisateur le
#: 2026-11-06. Baissé, aucun cas n'en sort ; le relevé des vues pose quand même
#: ses constats, qui ne sont que des faits.
VIDEOS_MORTES_BRANCHEES = True


def video_morte(track, ctx=None):
    """Le lien `youtube_url` d'une vidéo que YouTube a RÉPONDU ne pas avoir
    (`videos_mortes`, constat daté du relevé des vues) : supprimée ou privée.
    Mesuré le 2026-11-06 : 1 126 vidéos sur 1 232 liens sans ligne `track_videos`,
    aucun lot sans réponse. Une vidéo aux VUES relevées autrefois reste, comptée au
    total : elle part pour mille raisons (droits, label), aucune n'annule ses vues
    (décision utilisateur 2026-12-22). Une ligne sans vue ne compte rien : son lien
    part (74 épargnés jusque-là par leur seule ligne)."""
    from src.utils.youtube_utils import extract_video_id

    if ctx is None:
        return None
    vid = extract_video_id(track.youtube_url)
    if not vid or vid not in ctx.videos_mortes.get(track.id, ()):
        return None
    if any(v.video_id == vid and v.views for v in track.videos or []):
        return None
    return (
        f"lien {vid} : YouTube répond qu'il n'a plus cette vidéo",
        {"video_id": vid, "track_ids": [track.id], "impact": 0},
    )


def video_etrangere(track, ctx=None):
    """Une vidéo rattachée dont le titre ne nomme pas le morceau : peut-être
    celle d'un autre (Kanye « Heartless - Recorded At RAK Studios » → vidéo de
    Dermot Kennedy, 918 k vues, comptées dans les streams YouTube). Une vidéo
    PORTÉE PAR PLUSIEURS FICHES se juge une fois, au niveau de l'artiste
    (`video_partagee`) — un « album entier » faisait un cas par titre. La vidéo
    du disque ENTIER (« FULL EP ») n'en est pas un : reconnue, comptée à
    l'album (`contenants.video_de_disque`, 2026-10-29)."""
    from src.utils.contenants import video_de_disque

    proprietaires = _proprietaires_des_videos(ctx) if ctx is not None else {}
    suspectes = [
        v
        for v in track.videos or []
        if v.title
        and _nombre_de_pages(proprietaires, v.video_id) < 2
        and not video_nomme(track, v)
        and not video_de_disque(v.title, track.album)
    ]
    if not suspectes:
        return None
    v = max(suspectes, key=lambda x: x.views or 0)
    return (
        f"vidéo « {v.title} » ({v.video_id}) ne nomme pas le morceau",
        {"video_id": v.video_id, "titre": v.title, "impact": v.views or 0},
    )


def nature_video_etrangere(track, preuves, _ctx) -> str:
    """Un lien posé par la page Genius qui ne nomme pas le morceau ne compte
    déjà pas ses vues (`vues_comptees`, décision utilisateur 2026-10-10) : le
    cas n'est qu'une information. Venue d'une autre provenance (notre
    recherche, la page d'album YTM), la vidéo COMPTE : à trancher."""
    v = next((x for x in track.videos or [] if x.video_id == preuves.get("video_id")), None)
    return INFORMATION if v is not None and v.source == "genius_media" else DECISION


#: « Artiste - Titre » : la tête d'un titre de vidéo, avant le premier tiret.
_TETE_DE_VIDEO_RE = re.compile(r"^(.+?)\s+[-–—]\s+")
#: Les invités de la tête (« Kid Cudi feat Arie Dixon & … ») ne sont pas
#: l'interprète principal.
_INVITES_DE_TETE_RE = re.compile(r"\s+(?:feat\.?|ft\.?|featuring|avec|w/)\s.*$", re.IGNORECASE)


def interprete_principal_de_la_video(v) -> str | None:
    """L'interprète PRINCIPAL d'une vidéo : le premier artiste que la recherche
    a vu (e60) ; sinon la tête « Artiste - Titre » de son titre, invités
    coupés. None si le titre n'a pas cette forme (« KING », « Moon - Kanye
    West » donne « Moon », qui ne nomme personne)."""
    if v.recherche and v.recherche.get("artistes"):
        return v.recherche["artistes"][0]
    m = _TETE_DE_VIDEO_RE.match(v.title or "")
    return _INVITES_DE_TETE_RE.sub("", m.group(1)) if m else None


def _page(track):
    """L'enregistrement d'une fiche : sa page Genius (les lignes sœurs n'en
    font qu'un), sinon la fiche elle-même."""
    return track.genius_id or f"fiche:{track.id}"


#: Plusieurs interprètes dans la queue d'un titre (« Moon - Kanye West, Sunday
#: Service ») : elle ne désigne personne.
_PLUSIEURS_INTERPRETES_RE = re.compile(r",|&|\s+x\s+|/", re.IGNORECASE)
#: Mots d'édition d'un titre d'album (« Cruis'n USA (Deluxe) », « The
#: Graduates EP ») : la vidéo nomme le disque sans eux.
_EDITION_D_ALBUM_RE = re.compile(r"\s*[\(\[][^)\]]*[\)\]]|\s+(?:ep|deluxe)\s*$", re.IGNORECASE)


def _elue(fiches, predicat):
    """La page que `predicat` désigne SEULE parmi `fiches`, sinon None."""
    elues = {_page(t) for t in fiches if predicat(t)}
    return elues.pop() if len(elues) == 1 else None


def _principal_de_la_fiche(t) -> str:
    return normalize_name(t.primary_artist_name or (t.artist.name if t.artist else ""))


def _par_interprete(fiches, v):
    """L'interprète principal de la vidéo (`interprete_principal_de_la_video`)
    désigne sa fiche. Sinon, pour un titre « Titre - Artiste » (« ON MY OWN -
    CONSEQUENCE ft. KID CUDI », « Sky High - KiD CuDi », 2026-10-29), la
    QUEUE, invités coupés — si elle ne nomme qu'un interprète."""
    principal = interprete_principal_de_la_video(v)
    if principal:
        cible = normalize_name(principal)
        elues = {_page(t) for t in fiches if contains_as_words(_principal_de_la_fiche(t), cible)}
        if elues or (v.recherche and v.recherche.get("artistes")):
            return (elues.pop(), principal) if len(elues) == 1 else None
    m = _TETE_DE_VIDEO_RE.match(v.title or "")
    if not m:
        return None
    queue = _INVITES_DE_TETE_RE.sub("", re.sub(r"[\(\[][^)\]]*[\)\]]", "", v.title[m.end() :]))
    if not queue.strip() or _PLUSIEURS_INTERPRETES_RE.search(queue):
        return None
    cible = normalize_name(queue)
    page = _elue(fiches, lambda t: contains_as_words(_principal_de_la_fiche(t), cible))
    return (page, queue.strip()) if page else None


def _lien_de(t, video_id):
    return next((x for x in t.videos or [] if x.video_id == video_id), None)


def _album_nu(album: str | None) -> str:
    return normalize_title(_EDITION_D_ALBUM_RE.sub("", album or "")) if album else ""


def _temoins_du_proprietaire(fiches, v) -> list[tuple[str, str]]:
    """`[(page désignée, témoin)]` : ce qui, dans la base, désigne la page à qui
    revient la vidéo (tri des 47 `video_partagee` du 2026-10-29)."""
    temoins = []
    if (par := _par_interprete(fiches, v)) is not None:
        temoins.append((par[0], f"interprète principal de la vidéo : {par[1]}"))
    # Un lien posé À LA MAIN sur une seule page (« Reborn » sur *KIDS SEE
    # GHOSTS*, et non le remix de Dirty Nice que la page d'album YTM porte).
    manuelle = _elue(
        fiches, lambda t: (lien := _lien_de(t, v.video_id)) is not None and lien.source == "manual"
    )
    if manuelle:
        temoins.append((manuelle, "lien posé à la main"))
    # L'album nommé par le titre de la vidéo (« Low (Cruis'n Usa) »), s'il n'est
    # pas le titre du morceau lui-même (un single éponyme se nommerait partout).
    titre_video = normalize_title(v.title or "")
    nomme = _elue(
        fiches,
        lambda t: len(a := _album_nu(t.album)) >= 4
        and a != normalize_title(t.title or "")
        and contains_as_words(a, titre_video),
    )
    if nomme:
        temoins.append((nomme, "album nommé par la vidéo"))
    # Ce que la recherche a vu, sur l'une quelconque des lignes qui portent la
    # vidéo (« Double Discours - Live » : sur la ligne de *Jihad* seulement).
    vus = {
        (lien.recherche or {}).get("album")
        for t in fiches
        if (lien := _lien_de(t, v.video_id)) is not None and (lien.recherche or {}).get("album")
    }
    if len({_album_nu(a) for a in vus}) == 1:
        vu = vus.pop()
        recherche = _elue(fiches, lambda t: _album_nu(t.album) == _album_nu(vu))
        if recherche:
            temoins.append((recherche, f"album vu par la recherche : {vu}"))
    seule = _elue(fiches, lambda t: video_nomme(t, v))
    if seule:
        temoins.append((seule, "seule page que la vidéo nomme"))
    if (par_duree := _par_la_duree(fiches, v.video_id)) is not None:
        temoins.append(par_duree)
    if (par_chaine := _par_la_chaine(fiches, v.video_id)) is not None:
        temoins.append(par_chaine)
    if (par_album := _par_l_album_ytm(fiches, v.video_id)) is not None:
        temoins.append(par_album)
    return temoins


def _chaine_de(fiches, video_id) -> tuple[str, str] | None:
    """`(nom de la chaîne, artiste qu'elle nomme)` de la vidéo (e63), lue sur
    l'une quelconque des lignes qui la portent, ou None."""
    from src.utils.chaines_youtube import artiste_de_la_chaine

    for t in fiches:
        lien = _lien_de(t, video_id)
        if lien is not None and lien.channel:
            artiste = artiste_de_la_chaine(lien.channel, lien.channel_id)
            return (lien.channel, artiste) if artiste else None
    return None


def _place_de_l_artiste(t, artiste: str) -> str:
    """Où `artiste` (celui d'une chaîne) se tient sur la fiche `t` :
    « principal », « lié » (invité, ou artiste de la ligne), ou « étranger »."""
    cible = normalize_name(artiste)
    if not cible:
        return "lié"  # un nom qui ne se compare pas ne prouve rien

    def nomme(nom: str | None) -> bool:
        n = normalize_name(nom or "")
        return bool(n) and (contains_as_words(n, cible) or contains_as_words(cible, n))

    if nomme(t.primary_artist_name or (t.artist.name if t.artist else "")):
        return "principal"
    # Sur la REPRISE d'un tiers (`secondary_role` « Cover »), l'artiste de la
    # ligne est l'auteur de l'original, pas un interprète : sa chaîne ne lie
    # pas la vidéo à la reprise (« Ghost Town » de Justice Der, ligne de
    # Kanye, portait l'audio « Kanye West - Topic » de l'original).
    ligne = t.artist.name if t.artist and t.secondary_role != "Cover" else ""
    if nomme(ligne) or any(nomme(a) for a in t.featured_artists_list):
        return "lié"
    return "étranger"


def _par_la_chaine(fiches, video_id):
    """`(page, témoin)` : la chaîne de la vidéo (e63, « X - Topic » ou chaîne
    officielle déclarée) nomme l'interprète principal d'UNE page, et aucun
    artiste — principal, invité, artiste de la ligne — des autres (2026-10-29 :
    « Castro » de « Yo Gotti - Topic » → Yo Gotti, pas CyHi ; « Hiver » de
    « aladin 135 - Topic » → Aladin 135, pas PLK)."""
    chaine = _chaine_de(fiches, video_id)
    if chaine is None:
        return None
    nom, artiste = chaine
    places: dict = {}
    for t in fiches:
        places.setdefault(_page(t), set()).add(_place_de_l_artiste(t, artiste))
    principales = [p for p, s in places.items() if "principal" in s]
    if len(principales) != 1:
        return None
    if any(s != {"étranger"} for p, s in places.items() if p != principales[0]):
        return None
    return principales[0], f"chaîne de l'interprète : {nom}"


#: Sources de durée lues par l'IDENTIFIANT d'un catalogue : jamais par la
#: vidéo elle-même (ni `youtube`, l'audio Topic, ni la recherche YTM).
_DUREES_PAR_ID = ("deezer", "apple_music", "spotify_web", "reccobeats")
#: Écart au-delà duquel une page n'est pas l'enregistrement de la vidéo (la
#: tolérance du vote, `vote_durees.TOLERANCE_S`).
_ECART_AUTRE_PAGE_S = TOLERANCE_S


def _par_la_duree(fiches, video_id):
    """`(page, témoin)` : la durée de la VIDÉO (`track_videos.duration`, e62)
    est celle des catalogues d'UNE page, à 2 s, et toutes les autres pages
    ont des catalogues à plus de `_ECART_AUTRE_PAGE_S` (2026-10-29 : « KING »
    157 s, VULTURES 1 157 s, BULLY 126 s ; « I CAN'T WAIT » 128 s, BULLY
    127 s, DELUXE 137 s). Une page sans durée de catalogue ne se juge pas :
    rien."""
    duree = next(
        (
            lien.duration
            for t in fiches
            if (lien := _lien_de(t, video_id)) is not None and lien.duration
        ),
        None,
    )
    if not duree:
        return None
    proches = set()
    for t in fiches:
        catalogues = [
            int(d)
            for s in _DUREES_PAR_ID
            if (d := (t.durations_observees or {}).get(s)) is not None
        ]
        if not catalogues:
            return None
        if all(abs(d - duree) <= 2 for d in catalogues):
            proches.add(_page(t))
        elif not all(abs(d - duree) > _ECART_AUTRE_PAGE_S for d in catalogues):
            return None  # ni elle, ni nettement une autre : rien ne se dit
    if len(proches) != 1:
        return None
    return next(iter(proches)), f"durée de la vidéo ({duree} s) = ses catalogues seuls"


def _par_l_album_ytm(fiches, video_id):
    """`(page, témoin)` : la vidéo est, pour UNE page seulement, la piste de sa
    page d'album YouTube Music (`ytm_album`), et sa durée (e62) est celle des
    catalogues de cette page, à 2 s — les autres n'ont aucun catalogue à moins
    de `_ECART_AUTRE_PAGE_S` (une page SANS catalogue ne dément rien : c'est
    ce qui distingue ce témoin de `_par_la_duree`). « 530 » : l'audio
    « ¥$ - Topic » (288 s) de *VULTURES 2* (288 s), posée aussi par Genius sur
    « 530 (Haikou LP) », sans catalogue (2026-10-30). Un titre fait de signes
    seuls (« * (Part. 1) ») ne se rapproche pas sûrement d'une piste d'album
    (« * * * * * » posée sur la Part. 1, 39 s, au lieu de la Part. 3) : rien."""
    album = {
        _page(t)
        for t in fiches
        if (lien := _lien_de(t, video_id)) is not None and lien.source == "ytm_album"
    }
    if len(album) != 1:
        return None
    page = album.pop()
    duree = next(
        (
            lien.duration
            for t in fiches
            if (lien := _lien_de(t, video_id)) is not None and lien.duration
        ),
        None,
    )
    if not duree:
        return None
    for t in fiches:
        catalogues = [
            int(d)
            for s in _DUREES_PAR_ID
            if (d := (t.durations_observees or {}).get(s)) is not None
        ]
        if _page(t) == page:
            if not _titre_sans_parentheses(t) or not catalogues:
                return None
            if not all(abs(d - duree) <= 2 for d in catalogues):
                return None
        elif any(abs(d - duree) <= _ECART_AUTRE_PAGE_S for d in catalogues):
            return None
    return page, f"piste de l'album YouTube Music, durée ({duree} s) = ses catalogues"


def partage_a_juger(fiches) -> bool:
    """Une vidéo portée par `fiches` est-elle un partage à juger ? Il faut
    deux PAGES (les lignes sœurs n'en font qu'une), pas toutes sur le même
    disque (clip double compté au niveau de l'album, décision utilisateur
    2026-10-10). Le seul juge : le panneau et l'audit l'appellent tous deux."""
    pages = {_page(t) for t in fiches}
    albums = {cle_album(t.album) for t in fiches if t.album}
    return len(pages) >= 2 and not (all(t.album for t in fiches) and len(albums) == 1)


def _titre_sans_parentheses(track) -> str:
    return _mots(re.sub(r"\s*[\(\[][^)\]]*[\)\]]", "", track.title or ""))


def pages_homonymes(fiches) -> bool:
    """Deux des fiches portent-elles le même titre, l'un CONTENU dans l'autre
    (parenthèses ôtées) : « KING » / « KING », « 530 » / « 530 (Haikou LP) »,
    « Jeunes entrepreneurs » / « Booska Jeunes entrepreneurs » ? Une vidéo qui
    les nomme toutes ne départage rien. Un titre fait de signes seuls (« * »,
    « *** » de *Chambre 140*) n'a pas de mots : il vaut tous les autres."""
    titres = [_titre_sans_parentheses(t) for t in fiches]
    return any(
        not a or not b or contains_as_words(a, b) or contains_as_words(b, a)
        for i, a in enumerate(titres)
        for b in titres[i + 1 :]
    )


def proprietaire_et_temoin(fiches, v):
    """`(fiche, témoin)` à qui revient une vidéo que plusieurs PAGES portent,
    sinon `(None, None)`. Le motif dominant des vidéos partagées est
    l'HOMONYME : « Selfish » de Slum Village (feat. Kanye) posé aussi sur le
    « Selfish » de *DONDA 2*. Les témoins (`_temoins_du_proprietaire`) doivent
    tous désigner la MÊME page, et la vidéo nommer la fiche gardée. Rien ne
    départage (deux pages du même interprète, titre sans tête), des témoins
    en désaccord, ou toutes les fiches sur le même disque (clip double, compté
    au niveau de l'album) : None. Simulé sur toute la base le 2026-10-27
    (interprète seul : 41 des 90 vidéos partagées tranchées, aucune démentie
    par les témoins) ; les quatre autres témoins le 2026-10-29."""
    if not partage_a_juger(fiches):
        return None, None
    temoins = _temoins_du_proprietaire(fiches, v)
    if not temoins or len({page for page, _ in temoins}) != 1:
        return None, None
    gagnante = next(t for t in fiches if _page(t) == temoins[0][0])
    if not video_nomme(gagnante, v):
        return None, None
    return gagnante, " ; ".join(temoin for _, temoin in temoins)


def proprietaire_de_la_video(fiches, v):
    """La fiche à qui revient la vidéo (`proprietaire_et_temoin`), sinon None."""
    return proprietaire_et_temoin(fiches, v)[0]


def _profils_a_trancher(data_manager, artiste) -> list:
    """`profils_genius.paires_a_trancher` sur la base du `DataManager` ; rien
    sans brut lisible (un worktree sans données, une base de test)."""
    from src.utils.donnees_lues import DonneesAbsentes
    from src.utils.profils_genius import paires_a_trancher

    # Une fenêtre de test passe un faux gestionnaire, sans base sur disque.
    db_path = getattr(data_manager, "db_path", None)
    if artiste.id is None or db_path is None:
        return []
    try:
        return paires_a_trancher(db_path, artiste.id)
    except DonneesAbsentes:
        return []


def profils_genius(ctx):
    """Deux profils Genius sous le même nom affiché (« Leoh » / « Leoh (FRA) »)
    que le juge (`profils_genius.juger_paire`) ne tranche pas : une personne ou
    deux ? Décision utilisateur 2026-12-18 : au panneau, avec le contexte (rôles
    et artistes principaux communs, formation, profils vides). « 👤 Même
    personne » les réunit (décision humaine dans `data/corrections/profils_genius.json`),
    « ≠ Deux personnes » les garde à part. Un profil que le brut n'a pas encore
    lu fait un cas « à faire par un run » (`scripts/reunir_profils_genius.py
    --relire`)."""
    cas = []
    for p in ctx.profils_a_trancher:
        (a, b), (na, nb) = p["ids"], p["noms"]
        cas.append(
            (
                f"{na} ({a}) / {nb} ({b})",
                p["motif"],
                {
                    "ids": [a, b],
                    "noms": [na, nb],
                    "kind": f"{a}|{b}",
                    "profil_non_lu": p["profil_non_lu"],
                },
            )
        )
    return cas


def nature_profils_genius(preuves, ctx) -> str:
    return RUN if preuves.get("profil_non_lu") else DECISION


def meme_projet(ctx):
    """Deux éditions (ou plus) que les règles des projets (`utils/projets_disques`,
    e67) ne réunissent ni ne séparent avec assurance : une édition qui en
    cumule d'autres (« Abysses & Ivresse des profondeurs »), un même nom de
    disque à moins de 80 % de fiches communes, deux noms différents à 80 % et
    plus (doublons d'édition, « HHHH » / « HHHH² »). Décision utilisateur
    2026-11-20 : au panneau. « 💽 Même projet » réunit et retient la décision
    (`acceptations`, nature `projet`) ; « ✓ Normal » les laisse séparées. Une
    SUITE qui reprend les précédentes est un autre projet et n'arrive pas ici."""
    cas = []
    for c in ctx.projets_a_trancher:
        eds = c["editions"]
        noms = " / ".join(
            f"« {e['titre']} » ({e['fiches']} fiches, {e['date'] or '?'})" for e in eds
        )
        cas.append(
            (
                " / ".join(e["titre"] for e in eds),
                f"{noms} — {c['motif']}",
                {
                    "release_ids": [e["release_id"] for e in eds],
                    "titres": [e["titre"] for e in eds],
                    "empreinte": "p" + "|".join(sorted(e["cle"] for e in eds)),
                },
            )
        )
    return cas


def video_partagee(ctx):
    """Une vidéo portée par PLUSIEURS fiches qui n'en nomme pas au moins une
    (album entier, EP complet, film, freestyle collectif mal rattaché) : UN
    cas, avec les fiches concernées — ses vues sont comptées sur chacune.
    Quand les témoins désignent SA fiche (`proprietaire_et_temoin`), le cas porte la fiche à garder (`garder`)
    et les autres (`track_ids`) : une règle le tranche. Une vidéo qui nomme
    toutes ses fiches n'est un cas que si elles sont HOMONYMES
    (`pages_homonymes`) : rien ne dit laquelle elle est (`homonymes`) ; un
    clip double qui nomme deux titres distincts n'en est pas un.

    C'est le SEUL juge des vidéos partagées : l'audit compte ses cas
    (`revue:video_partagee`), il n'a plus sa famille (2026-10-29 : 33 erreurs
    à l'audit, 11 informations au panneau pour les mêmes vidéos)."""
    cas = []
    for video_id, fiches in _proprietaires_des_videos(ctx).items():
        if len(fiches) < 2 or not partage_a_juger(fiches):
            continue
        v = next(x for x in fiches[0].videos if x.video_id == video_id)
        if not v.title:
            continue
        # Ce que la recherche a vu est sur la ligne qu'elle a posée.
        vue = next(
            (x for t in fiches for x in t.videos or [] if x.video_id == video_id and x.recherche),
            v,
        )
        # Le clip d'une page principale que ses autres porteuses déclinent
        # (démo, freestyle, édition) lui revient, quels que soient les autres
        # témoins (décision utilisateur 2026-11-22 : jamais à la démo).
        from src.services.politiques_revue import versions_de_la_page_principale

        principale = versions_de_la_page_principale(fiches, vue)
        if principale is not None:
            gagnante, autres = principale
            temoin = "page principale, les autres porteuses en sont des versions"
        else:
            gagnante, temoin = proprietaire_et_temoin(fiches, vue)
            autres = [t for t in fiches if gagnante is not None and _page(t) != _page(gagnante)]
        if gagnante is not None:
            noms = ", ".join(f"« {t.title} » (#{t.id})" for t in autres)
            cas.append(
                (
                    v.title,
                    f"{temoin} : elle revient à « {gagnante.title} » "
                    f"(#{gagnante.id}), pas à {noms}",
                    {
                        "video_id": video_id,
                        "kind": video_id,
                        "track_ids": [t.id for t in autres],
                        "garder": gagnante.id,
                        "temoin": temoin,
                        "impact": v.views or 0,
                    },
                )
            )
            continue
        muettes = [t for t in fiches if not video_nomme(t, v)]
        if not muettes:
            if pages_homonymes(fiches):
                noms = ", ".join(f"« {t.title} » (#{t.id})" for t in fiches[:4])
                cas.append(
                    (
                        v.title,
                        f"vidéo portée par {len(fiches)} pages au même titre ({noms}) : "
                        "rien dans la base ne dit laquelle elle est",
                        {
                            "video_id": video_id,
                            "kind": video_id,
                            "track_ids": [t.id for t in fiches],
                            "homonymes": True,
                            "impact": v.views or 0,
                        },
                    )
                )
            continue
        noms = ", ".join(f"« {t.title} »" for t in muettes[:4])
        if len(muettes) > 4:
            noms += f" et {len(muettes) - 4} autre(s)"
        cas.append(
            (
                v.title,
                f"vidéo portée par {len(fiches)} fiches, ne nomme pas {noms}",
                {
                    "video_id": video_id,
                    "kind": video_id,
                    "track_ids": [t.id for t in muettes],
                    "impact": v.views or 0,
                },
            )
        )
    return cas


def nature_video_partagee(preuves, ctx) -> str:
    """Une vidéo que deux fiches d'un MÊME artiste portent n'est comptée chez
    aucune des deux (`_recalculer_vues_ytm`) : information. Portée par une
    seule fiche d'un artiste (l'autre ligne est d'un groupe, d'un invité), ses
    vues comptent chez lui : à trancher. Une vidéo dont le propriétaire est
    désigné est une DÉCISION, qu'une règle prend (`politiques_revue`)."""
    if preuves.get("garder"):
        return DECISION
    fiches = _proprietaires_des_videos(ctx).get(preuves.get("video_id"), [])
    artistes = [t.artist.id if t.artist else None for t in fiches]
    if fiches and all(a is not None and artistes.count(a) > 1 for a in artistes):
        return INFORMATION
    return DECISION


def soeurs_identite_divergente(ctx):
    """Deux lignes du MÊME enregistrement (même page Genius, artistes
    différents) portent deux identités différentes — deux ID Spotify, deux
    liens YouTube, un « inédit » d'un côté seulement. Aucune n'est « la plus
    récente » : l'une des deux est fausse, l'utilisateur tranche (décision
    2026-10-12). La synchronisation ne fait que combler, elle ne verra jamais
    ce cas."""
    cas = []
    for d in ctx.soeurs:
        detail = " · ".join(f"{a} : {v}" for a, v in sorted(d["valeurs"].items()))
        cas.append(
            (
                d["titre"],
                f"{d['colonne']} différent selon la ligne — {detail}",
                {
                    "kind": f"{d['colonne']}:{'|'.join(sorted(map(str, d['valeurs'].values())))}",
                    "track_ids": [d["track_id"]],
                },
            )
        )
    return cas


def _publication_du_principal(track, v) -> bool:
    """La vidéo que la page désigne (`genius_media`) est celle de l'interprète
    principal de la page, et l'ID Spotify ne dit pas le contraire (décision
    utilisateur 2026-11-04 : on vérifie le titre d'où viennent les vues). Avec
    un descripteur de version, l'interprète est nommé DANS le descripteur
    (« Eminem - Ass Like That (Termik Remix) », page de Termik) ; sans, dans le
    titre ou la chaîne (« Intro », 50 Cent - Topic : 7 s, que Spotify ne compte
    pas sous 30 s)."""
    principal = track.primary_artist_name or (track.artist.name if track.artist else None)
    if v.source != "genius_media" or not principal:
        return False
    if track.spotify_page_title and not video_nomme(
        track, SimpleNamespace(title=track.spotify_page_title.split(" • ")[0], source=v.source)
    ):
        return False
    if porte_une_version(v.title):
        return any(contains_as_words(principal, p) for p in _PARENTHESE.findall(v.title))
    return contains_as_words(principal, v.title) or contains_as_words(principal, v.channel or "")


def _vues_expliquees(track, ctx) -> bool:
    """Chaque vidéo qui compte des vues est-elle LA publication du morceau ?
    Elle le nomme, aucune autre fiche ne la porte, et elle est dans sa version
    — ou c'est la reprise que la page décrit (« FourfiveSeconds » de Nicole
    Cross : Kanye y est l'auteur, la vidéo « … (Nicole Cross Official Cover
    Video) » est bien la sienne). Le rapport YouTube / Spotify seul ne prouve
    rien : un clip d'un autre où l'artiste est invité, un titre d'avant le
    streaming font ×10 à juste titre (22 des 24 cas du 2026-10-27, contrôlés
    vidéo par vidéo). Sans vidéo, les vues viennent des compteurs du run : rien
    ne les explique."""
    proprietaires = _proprietaires_des_videos(ctx) if ctx is not None else {}
    avec_vues = [v for v in track.videos or [] if v.views]
    if not avec_vues:
        return False
    for v in avec_vues:
        if not v.title or _nombre_de_pages(proprietaires, v.video_id) > 1:
            return False
        if not video_nomme(track, v):
            return False
        if meme_version_publiee(track.title, v.title) or _publication_du_principal(track, v):
            continue
        interprete = track.primary_artist_name
        reprise = re.search(r"(?i)\bcover\b", v.title) and not re.search(
            r"(?i)\bcover\b", track.title or ""
        )
        if not (reprise and interprete and contains_as_words(interprete, v.title)):
            return False
    return True


def vues_youtube_anormales(track, ctx=None):
    """Vues YouTube dix fois au-dessus des streams Spotify : une vidéo d'un
    autre morceau, ou d'un autre artiste, gonfle peut-être le total."""
    sp, yt = track.streams.spotify_streams or 0, track.streams.ytm_streams or 0
    if sp and yt > VUES_YTM_MIN and yt > RAPPORT_YTM_SPOTIFY * sp:
        if _vues_expliquees(track, ctx):
            return None
        return (
            f"{yt:,} vues YouTube pour {sp:,} streams Spotify (×{yt // sp})".replace(",", " "),
            {"ytm": yt, "spotify": sp, "empreinte": ""},
        )
    return None


def _jour(valeur) -> date | None:
    try:
        return date.fromisoformat(str(valeur)[:10])
    except ValueError:
        return None


def _certifs_avant_sortie(track):
    sortie = _jour(track.release_date) if track.release_date else None
    if sortie is None:
        return
    for e in track.certs.reelles:
        certif = _jour(e.get("certification_date") or "")
        if certif and certif < sortie:
            yield e, certif, sortie


_PARENTHESE = re.compile(r"[\(\[]([^\)\]]*)[\)\]]")


def _socle_et_parentheses(titre: str | None) -> tuple[str, frozenset]:
    """« Pursuit Of Happiness (Nightmare) (Prime Day Show) » → (« pursuitofhappiness »,
    {« nightmare », « primedayshow »})."""
    titre = titre or ""
    entre = frozenset(cle_doublon(m) for m in _PARENTHESE.findall(titre) if cle_doublon(m))
    return cle_doublon(_PARENTHESE.sub(" ", titre)), entre


def certif_d_une_autre_oeuvre(track, entree) -> bool:
    """PUR. La certification désigne-t-elle PREUVE À L'APPUI une autre œuvre ?

    - titres différents hors parenthèses : oui (« FATHER » ← « FATHER STRETCH MY
      HANDS PT. 1 », « Nemesis » ← « NERO NEMESIS ») ;
    - même titre, et la FICHE porte une parenthèse que la certif n'a pas : oui,
      c'est la certif de l'original sur une version (« Jesus Walks (Orchestral) »
      ← « JESUS WALKS ») ;
    - même titre, et la CERTIF porte une parenthèse de plus : NON — un sous-titre
      (Kid Cudi « Day 'N' Nite » ← « DAY 'N' NITE (NIGHTMARE) », le bon morceau :
      c'est sa date de sortie qui est fausse). Mesuré 2026-09-27, 4 certifs
      retirées à tort avant cette règle."""
    socle_f, entre_f = _socle_et_parentheses(track.title)
    socle_c, entre_c = _socle_et_parentheses(entree.get("title"))
    if socle_f != socle_c:
        return True
    return entre_c < entre_f


def certif_avant_sortie(track, _ctx=None):
    """Une certification datée AVANT la sortie du morceau, au MÊME titre : la
    date de sortie est peut-être fausse (Kid Cudi « Day 'N' Nite », sortie
    lue en 2020 pour un Or de 2009). À trancher. Un AUTRE titre relève de
    `certif_d_un_autre_titre`, formel."""
    for e, certif, sortie in _certifs_avant_sortie(track):
        if not certif_d_une_autre_oeuvre(track, e):
            return (
                f"{e.get('body', '?')} {e.get('certification', '?')} du {certif:%d/%m/%Y} "
                f"avant la sortie ({sortie:%d/%m/%Y}) — « {e.get('title', '?')} »",
                {"certification": e, "sortie": str(sortie)},
            )
    return None


def certif_d_un_autre_titre(track, _ctx=None):
    """FORMEL. Une certification datée AVANT la sortie, et d'un AUTRE titre :
    le rattachement par mots l'a prise pour ce morceau (« FATHER » ← « FATHER
    STRETCH MY HANDS PT. 1 », « KING » ← l'album « JESUS IS KING », une version
    ← son original). Mesuré 2026-09-27 : 18 cas sur 21, tous faux."""
    for e, certif, sortie in _certifs_avant_sortie(track):
        if certif_d_une_autre_oeuvre(track, e):
            return (
                f"{e.get('body', '?')} {e.get('certification', '?')} de « {e.get('title', '?')} » "
                f"du {certif:%d/%m/%Y}, avant la sortie ({sortie:%d/%m/%Y}) — un autre titre",
                {"certification": e, "sortie": str(sortie)},
            )
    return None


# ── Titre + année nue : la donnée de la jumelle ─────────────────────────────


#: Sources de durée assez SOLIDES pour qu'une règle RETIRE une donnée sur leur
#: foi : les catalogues. Une vidéo (« Tout ira bien (2017) » de Booba, vidéo de
#: 195 s face à 186 s) ou SongBPM ne suffisent pas — « on ne retire que ce
#: qu'on peut montrer » ; leur cas va à l'humain.
TEMOINS_DE_RETRAIT = frozenset(
    {"manual", "deezer", "apple_music", "spotify_web", "ytmusic", "discogs"}
)


def _durees_jumelles(track, jumelle, ctx, exclues):
    """(durée indépendante de la fiche, de la jumelle) — `titre_annee`, les
    valeurs que l'une copie de l'autre écartées, les catalogues seuls."""
    from src.utils.titre_annee import ORDRE_DES_TEMOINS, garde_parmi

    fragiles = {s for s in ORDRE_DES_TEMOINS if s not in TEMOINS_DE_RETRAIT}
    garde = garde_parmi(track, [jumelle], set(exclues) | fragiles)
    if garde is None:
        return None, None
    return garde.duree, garde.jumelles[0][2]


def _a_qui(duree_donnee, d_fiche, d_jumelle):
    """« fiche », « jumelle », « meme » (un seul enregistrement : rien à
    trancher) ou None (indécidable) — par la durée que la donnée porte."""
    from src.utils.titre_annee import TOLERANCE

    if d_fiche is not None and d_jumelle is not None and abs(d_fiche - d_jumelle) <= TOLERANCE:
        return "meme"
    if duree_donnee is None or d_fiche is None or d_jumelle is None:
        return None
    a_la_fiche = abs(duree_donnee - d_fiche) <= TOLERANCE
    a_la_jumelle = abs(duree_donnee - d_jumelle) <= TOLERANCE
    if a_la_jumelle and not a_la_fiche:
        return "jumelle"
    if a_la_fiche and not a_la_jumelle:
        return "fiche"
    return None


def _partages_avec(track, jumelle, ctx):
    """`[(donnée, preuves, à qui)]` que la fiche et sa jumelle portent toutes
    deux. « à qui » : « jumelle » (la donnée revient à la jumelle : la fiche la
    perd), « fiche », « meme », ou None (indécidable)."""
    from src.utils.corrections_fiches import empreinte_lrc
    from src.utils.lrc_garde import CHAMP_DUREE_AUDIO, fin_du_lrc
    from src.utils.titre_annee import (
        EXCLUES_LRC,
        EXCLUES_SONGBPM,
        EXCLUES_YOUTUBE,
        garde_parmi,
    )

    sortie = []
    for source, champs in (
        ("songbpm", ("bpm", "key", "mode", "duration")),
        ("getsongbpm", ("bpm", "key", "mode")),
    ):
        a = {c: _mesures(ctx, track, c).get(source) for c in champs}
        b = {c: _mesures(ctx, jumelle, c).get(source) for c in champs}
        if (a.get("bpm") or a.get("key")) and a == b:
            d_fiche, d_jumelle = _durees_jumelles(track, jumelle, ctx, EXCLUES_SONGBPM)
            duree = int(float(a["duration"])) if a.get("duration") else None
            sortie.append((source, {"mesures": a}, _a_qui(duree, d_fiche, d_jumelle)))
    lrc = track.lyrics.synced
    # Le LRC de la jumelle : sa colonne, ou un LRC qu'une de ses sources lui a
    # servi (#11846 « Used To Love U (2003) » porte le LRC YTM de « Used to
    # Love U », dont la colonne garde celui de LRCLIB).
    lrc_jumelle = {
        empreinte_lrc(str(o.value))
        for o in ctx.obs.get(jumelle.id, [])
        if o.field == "lyrics_synced" and o.value
    } | ({empreinte_lrc(jumelle.lyrics.synced)} if jumelle.lyrics.synced else set())
    if lrc and empreinte_lrc(lrc) in lrc_jumelle:
        empreinte = empreinte_lrc(lrc)
        sources = {
            o.source
            for o in ctx.obs.get(track.id, [])
            if o.field == "lyrics_synced" and empreinte_lrc(str(o.value)) == empreinte
        }
        audios = _mesures(ctx, track, CHAMP_DUREE_AUDIO)
        audio = next((int(float(audios[s])) for s in sorted(sources) if audios.get(s)), None)
        d_fiche, d_jumelle = _durees_jumelles(track, jumelle, ctx, EXCLUES_LRC)
        a_qui = _a_qui(audio, d_fiche, d_jumelle)
        fin = fin_du_lrc(lrc)
        # Un LRC qui court au-delà d'une fiche ne peut pas être le sien.
        if a_qui is None and fin and d_fiche is not None and d_jumelle is not None:
            if d_fiche + 2 < fin <= d_jumelle + 2:
                a_qui = "jumelle"
            elif d_jumelle + 2 < fin <= d_fiche + 2:
                a_qui = "fiche"
        sortie.append(("lrc", {"empreinte": empreinte, "audio": audio, "fin": fin}, a_qui))
    garde_f = garde_parmi(track, [jumelle], EXCLUES_YOUTUBE)
    garde_j = garde_parmi(jumelle, [track], EXCLUES_YOUTUBE)
    des_jumelles = {v.video_id for v in jumelle.videos or [] if v.video_id}
    for v in track.videos or []:
        if not v.video_id or v.video_id not in des_jumelles:
            continue
        a_qui = None
        if garde_f is not None and garde_j is not None and v.title:
            refus_f, refus_j = garde_f.motif_video(v.title), garde_j.motif_video(v.title)
            if refus_f and not refus_j:
                a_qui = "jumelle"
            elif refus_j and not refus_f:
                a_qui = "fiche"
        sortie.append(
            ("video", {"video_id": v.video_id, "titre": v.title, "impact": v.views or 0}, a_qui)
        )
    for champ in ("spotify_id", "deezer_id", "isrc"):
        valeur = getattr(track, champ)
        if valeur and str(valeur) == str(getattr(jumelle, champ) or ""):
            sortie.append((champ, {champ: valeur}, None))
    return sortie


def _vu_de_l_autre_cote(jumelle, track, donnee, ctx) -> bool:
    """La jumelle voit-elle aussi ce partage ? Un LRC qu'une source de la
    jumelle lui a servi sans qu'il tienne sa colonne ne se voit que de la
    fiche qui le porte : le cas y reste."""
    return any(d == donnee for d, _, _ in _partages_avec(jumelle, track, ctx))


#: Ce que la fiche perd, par donnée, quand la source la donne à la jumelle :
#: l'action de la politique (`politiques_revue.politique_jumelle_annee`).
ACTIONS_JUMELLE = {
    "songbpm": "retirer_songbpm",
    "getsongbpm": "retirer_getsongbpm",
    "lrc": "retirer_lrc",
    "video": "retirer_video_recherche",
}


def donnee_de_la_jumelle(track, ctx):
    """« Suzy » / « Suzy 2003 » (2026-10-29, `titre_annee`) : la fiche et sa
    JUMELLE (même artiste, titre qui ne diffère que par une année finale nue)
    portent la MÊME donnée — mesures SongBPM ou GetSongBPM, LRC, vidéo, ID
    Spotify / Deezer, ISRC. C'est le rattrapage des données posées avant la
    règle, ou avant que la jumelle existe.

    Un cas par fiche, celle qui PERD la donnée quand la source dit à qui elle
    revient (durée de la donnée compatible avec la seule jumelle, LRC qui court
    au-delà de la fiche, titre de vidéo à l'année de la jumelle) : `retirer` est
    posé, une règle tranche. Deux fiches d'un même enregistrement (durées
    indépendantes à ± 2 s) ne font aucun cas : partager est juste. Sinon le
    cas va à l'humain, une fois par paire (sur la fiche au plus petit id, ou
    sur la seule qui voie le partage) ;
    une homonymie exacte (« Suzy (Version radio) ») n'est pas de son ressort."""
    from src.utils.titre_annee import jumelles

    titres = ctx.memo("titres_disco", lambda: [(t.id, t.title) for t in ctx.disco])
    par_id = ctx.memo("fiches_par_id", lambda: {t.id: t for t in ctx.disco})
    indecis = []
    for jid, _ in jumelles(track.id, track.title, titres):
        jumelle = par_id.get(jid)
        if jumelle is None:
            continue
        for donnee, preuves, a_qui in _partages_avec(track, jumelle, ctx):
            preuves = {**preuves, "donnee": donnee, "jumelle": jumelle.id}
            if a_qui == "jumelle":
                quoi = "la vidéo" if donnee == "video" else donnee
                return (
                    f"{quoi} de « {jumelle.title} » (#{jumelle.id}) : la source la lui "
                    f"donne, pas à « {track.title} »",
                    {**preuves, "retirer": True, "track_ids": [track.id], "garder": jumelle.id},
                )
            if a_qui is None and (
                track.id < jumelle.id or not _vu_de_l_autre_cote(jumelle, track, donnee, ctx)
            ):
                indecis.append((donnee, preuves, jumelle))
    if indecis:
        donnee, preuves, jumelle = indecis[0]
        return (
            f"{donnee} partagé(e) avec « {jumelle.title} » (#{jumelle.id}) — les sources "
            "ne disent pas à qui il revient",
            preuves,
        )
    return None


# ── SongBPM posé par un titre CONTENU (avant la garde `cccebc7`) ────────────


_CHAMPS_SONGBPM = ("bpm", "key", "mode", "duration")

#: Ce que la fiche perd selon sa relation à la propriétaire de la page
#: (décision utilisateur 2026-10-30) : un AUTRE morceau, toute la mesure ; une
#: COUPE du même morceau (extrait, snippet, partie d'un tout, contenu), sa
#: durée seule — le tempo est le même. Une version (démo, remix) : l'humain.
_CHAMPS_RETIRES = {"autre_morceau": _CHAMPS_SONGBPM, "coupe": ("duration",)}

_LIBELLES_RELATION = {
    "autre_morceau": "un autre morceau",
    "coupe": "une coupe du même morceau",
    "version": "une autre version",
    "partie": "partie ou suite",
    None: "relation indécise",
}


def _signatures_songbpm(ctx) -> dict:
    """`{mesures SongBPM: [fiches]}` de la discographie (BPM ou tonalité lus)."""

    def fabrique():
        groupes = collections.defaultdict(list)
        for t in ctx.disco:
            m = tuple(_mesures(ctx, t, c).get("songbpm") for c in _CHAMPS_SONGBPM)
            if m[0] or m[1]:
                groupes[m].append(t)
        return groupes

    return ctx.memo("signatures_songbpm", fabrique)


def _juge_songbpm():
    """Le juge de la pose SongBPM, PUR (`titre_contenu_non_corrobore` n'ouvre
    aucun navigateur) : construit sans son `__init__`, qui journalise."""
    from src.scrapers.songbpm_scraper_v2 import SongBPMScraper

    return SongBPMScraper.__new__(SongBPMScraper)


def _tient_la_page(track, autre, duree_page) -> str | None:
    """« confirme », « contraire » ou None : ce que les CATALOGUES de la fiche
    (`TEMOINS_DE_RETRAIT`) disent de la durée de la page SongBPM. Une valeur que
    l'autre fiche porte aussi de la même source (copiée, ou lue sur la même
    page) n'est pas un témoin. « confirme » : toutes à ± 2 s ; « contraire » :
    toutes au-delà de `ECART_VERSION_S` (deux éditions d'un même enregistrement
    diffèrent encore en deçà) et aucune durée indépendante — vidéo comprise — à
    ± 2 s. Entre les deux, ou sans catalogue : None."""
    from src.services.politiques_revue import ECART_VERSION_S
    from src.utils.titre_annee import EXCLUES_SONGBPM, ORDRE_DES_TEMOINS, TOLERANCE, _duree

    obs, chez_l_autre = track.durations_observees or {}, autre.durations_observees or {}

    def propres(sources):
        for s in sources:
            d = _duree(obs.get(s))
            if d is not None and d != _duree(chez_l_autre.get(s)):
                yield abs(d - duree_page)

    ecarts = [e for s in ORDRE_DES_TEMOINS if s in TEMOINS_DE_RETRAIT for e in propres([s])]
    if not ecarts:
        return None
    if all(e <= TOLERANCE for e in ecarts):
        return "confirme"
    independants = propres(s for s in ORDRE_DES_TEMOINS if s not in EXCLUES_SONGBPM)
    if all(e > ECART_VERSION_S for e in ecarts) and all(e > TOLERANCE for e in independants):
        return "contraire"
    return None


def _durees_propres(track, autre) -> list[int]:
    """Les durées de la fiche que l'autre ne porte pas de la même source
    (copiées, ou lues sur la même page), SongBPM exclu — catalogues et vidéos."""
    from src.utils.titre_annee import EXCLUES_SONGBPM, ORDRE_DES_TEMOINS, _duree

    obs, chez_l_autre = track.durations_observees or {}, autre.durations_observees or {}
    return [
        d
        for s in ORDRE_DES_TEMOINS
        if s not in EXCLUES_SONGBPM
        and (d := _duree(obs.get(s))) is not None
        and d != _duree(chez_l_autre.get(s))
    ]


def _sans_catalogue(track, autre) -> bool:
    """Aucun catalogue (`TEMOINS_DE_RETRAIT`) de la fiche ne dit sa durée."""
    from src.utils.titre_annee import _duree

    obs, chez_l_autre = track.durations_observees or {}, autre.durations_observees or {}
    return not any(
        (d := _duree(obs.get(s))) is not None and d != _duree(chez_l_autre.get(s))
        for s in TEMOINS_DE_RETRAIT
    )


#: Liens Genius qui font de deux pages deux VERSIONS d'un même morceau.
_LIENS_DE_VERSION = frozenset({"remix_of", "version_of", "cover_of", "translation_of"})


def _paroles_comparees(track, autre) -> str | None:
    """« démenties » (paroles Genius d'un autre morceau : mots < 0,4 ou
    bigrammes < 0,1), « communes » (mots et bigrammes ≥ 0,6), sinon None —
    paroles absentes, trop courtes, ou entre les deux."""
    from src.utils.concordance_paroles import (
        SEUIL_JUSTE,
        SEUIL_JUSTE_BIGRAMMES,
        lrc_dementi,
        paroles_de_reference,
        recouvrement,
        recouvrement_bigrammes,
    )

    pa = paroles_de_reference(track.lyrics.text, track.lyrics.source)
    pb = paroles_de_reference(autre.lyrics.text, autre.lyrics.source)
    mots = recouvrement(pa, pb)
    if mots is None:
        return None
    if lrc_dementi(pa, pb):
        return "démenties"
    paires = recouvrement_bigrammes(pa, pb)
    if mots >= SEUIL_JUSTE and paires is not None and paires >= SEUIL_JUSTE_BIGRAMMES:
        return "communes"
    return None


def _partie_d_un_tout(track, autre, duree_page) -> bool:
    """La fiche NUMÉROTÉE est plus courte que la fiche nue (au-delà d'un écart
    d'édition) : une partie du tout, pas une suite. La page est à l'autre."""
    from src.services.politiques_revue import ECART_VERSION_S
    from src.utils.version_descriptors import titre_numerote

    propres = _durees_propres(track, autre)
    if not propres:
        return False
    if titre_numerote(track.title):
        return all(d < duree_page - ECART_VERSION_S for d in propres)
    return all(d > duree_page + ECART_VERSION_S for d in propres)


def relation_des_fiches(track, autre, duree_page) -> str | None:
    """Ce que sont deux fiches aux mesures SongBPM partagées, l'un des titres
    contenant l'autre (décision utilisateur 2026-10-30) : le juge des titres
    (`version_descriptors.relation_des_titres`), précisé par ce que Genius et
    les fiches en disent.

    - une relation `contient` entre elles : `COUPE` (« BULLY V1 », page du
      disque entier) ;
    - un autre lien Genius entre les deux pages : `VERSION` (remix_of…), ou
      None (un sample, une interpolation : le titre ne suffit plus) ;
    - un titre JOINT dont une partie est l'autre (« Bad Mood / Shit on You ») :
      None ;
    - `PARTIE` (« Civilisé, partie 1 » / « Civilisé ») : des paroles Genius
      démenties font une suite, `AUTRE_MORCEAU` (« Argent noir » / « Argent
      noir part. 3 ») ; des paroles communes et une partie plus courte que le
      tout, une `COUPE` ; sinon None ;
    - `AUTRE_MORCEAU` aux paroles communes : None (le titre trompe)."""
    from src.utils.contenants import ids_contenus, parties_du_titre
    from src.utils.version_descriptors import (
        AUTRE_MORCEAU,
        COUPE,
        PARTIE,
        VERSION,
        relation_des_titres,
        titres_equivalents,
    )

    if autre.id in ids_contenus(track) or track.id in ids_contenus(autre):
        return COUPE
    liens = {
        r.get("type")
        for x, y in ((track, autre), (autre, track))
        for r in (x.relationships or [])
        if isinstance(r, dict) and y.genius_url and r.get("url") == y.genius_url
    }
    if liens:
        return VERSION if liens & _LIENS_DE_VERSION else None
    for x, y in ((track, autre), (autre, track)):
        if any(titres_equivalents(p, y.title) for p in parties_du_titre(x.title)):
            return None
    relation = relation_des_titres(track.title, autre.title)
    paroles = _paroles_comparees(track, autre)
    if relation == PARTIE:
        if paroles == "démenties":
            return AUTRE_MORCEAU
        if paroles == "communes" and _partie_d_un_tout(track, autre, duree_page):
            return COUPE
        return None
    if relation == AUTRE_MORCEAU and paroles == "communes":
        return None
    return relation


def songbpm_titre_contenu(track, ctx):
    """Les mesures SongBPM posées par un titre CONTENU dans l'autre, avant la
    garde de pose `cccebc7` (2026-10-29) : deux fiches de l'artiste aux mesures
    SongBPM IDENTIQUES dont l'un des titres contient l'autre avec un mot en plus
    (« Maybe » / « Maybe So », « Tree » / « That Tree ») — le juge de la pose
    (`titre_contenu_non_corrobore`) les refuserait aujourd'hui sans durée
    indépendante à ± 2 s.

    La page est à l'autre quand ses catalogues la CONFIRMENT et que ceux de la
    fiche la CONTREDISENT — ou que la fiche n'a aucun catalogue et aucune durée
    (vidéo comprise) à celle de la page. La fiche perd alors, selon la relation
    des deux (`relation_des_fiches`, décision utilisateur 2026-10-30), toute la
    mesure (un autre morceau : « Tree » / « That Tree ») ou sa durée seule (une
    coupe du même morceau : « Extrait ULTRA », « Jesus Walks Snippet »,
    « Civilisé, partie 1 ») — `retirer` et `champs` posés, une règle tranche.
    Une version (démo, remix) ou une relation indécise va à l'humain ; avec des
    catalogues qui démentent, une relation indécise garde la règle du
    2026-10-29 (toute la mesure). Deux fiches que leurs catalogues confirment
    sont un même enregistrement : aucun cas. Le reste (rien ne confirme, un
    écart d'édition) va à l'humain, une fois par paire : sur la fiche que rien
    ne confirme, sinon au plus petit id. Sans durée SongBPM, rien ne dit à qui
    la page revient : aucun cas (7 paires « Jail » / « Jail, Pt. 2 » au BPM
    égal, 2026-10-29). Les jumelles « titre + année » sont du ressort de
    `jumelle_annee`."""
    from src.utils.titre_annee import TOLERANCE, _duree, jumelles

    mesures = tuple(_mesures(ctx, track, c).get("songbpm") for c in _CHAMPS_SONGBPM)
    duree_page = _duree(mesures[3])
    autres = [t for t in _signatures_songbpm(ctx).get(mesures, ()) if t.id != track.id]
    if duree_page is None or not autres:
        return None
    titres = ctx.memo("titres_disco", lambda: [(t.id, t.title) for t in ctx.disco])
    des_jumelles = {jid for jid, _ in jumelles(track.id, track.title, titres)}
    juge = ctx.memo("juge_songbpm", _juge_songbpm)
    lues = dict(zip(_CHAMPS_SONGBPM, mesures, strict=True))
    indecis = []
    for autre in autres:
        if autre.id in des_jumelles:
            continue
        page = {"title": autre.title, "duration": duree_page}
        if not juge.titre_contenu_non_corrobore(page, track.title, None, None):
            continue  # titres égaux, annotation, ou aucun ne contient l'autre
        fiche = _tient_la_page(track, autre, duree_page)
        cote = _tient_la_page(autre, track, duree_page)
        preuves = {
            "songbpm": lues,
            "autre": autre.id,
            "fiche": fiche or "aucune",
            "l_autre": cote or "aucune",
        }
        if "confirme" == fiche == cote or (fiche == "confirme" and cote == "contraire"):
            continue
        if cote == "confirme":
            relation = relation_des_fiches(track, autre, duree_page)
            preuves["relation"] = relation or "indécise"
            champs = _CHAMPS_RETIRES.get(relation)
            # La page est à l'autre : ses catalogues la confirment, ceux de la
            # fiche la démentent — ou la fiche n'en a aucun, et aucune de ses
            # durées (vidéo comprise) n'est celle de la page.
            a_l_autre = fiche == "contraire" or (
                _sans_catalogue(track, autre)
                and all(abs(d - duree_page) > TOLERANCE for d in _durees_propres(track, autre))
            )
            if fiche == "contraire" and relation is None:
                champs = _CHAMPS_SONGBPM  # la règle du 2026-10-29 : le titre ne dit rien
            if a_l_autre and champs:
                quoi = "la durée SongBPM" if champs == ("duration",) else "les mesures SongBPM"
                return (
                    f"{quoi} de « {autre.title} » (#{autre.id}, {duree_page} s, que ses "
                    f"catalogues confirment) : « {track.title} » "
                    + (
                        "la dément"
                        if fiche == "contraire"
                        else "n'a aucun catalogue qui la soutienne"
                    )
                    + f" ({_LIBELLES_RELATION[relation]})",
                    {
                        **preuves,
                        "retirer": True,
                        "champs": list(champs),
                        "track_ids": [track.id],
                        "garder": autre.id,
                    },
                )
        if (cote == "confirme") or (fiche != "confirme" and track.id < autre.id):
            indecis.append((autre, preuves))
    if indecis:
        autre, preuves = indecis[0]
        return (
            f"mesures SongBPM partagées avec « {autre.title} » (#{autre.id}), un titre contenu "
            f"dans l'autre — les catalogues ne disent pas à qui elles reviennent, ou "
            f"le tempo peut différer (ici : {preuves['fiche']}, là : {preuves['l_autre']}"
            + (
                f", {_LIBELLES_RELATION.get(preuves['relation'], preuves['relation'])})"
                if "relation" in preuves
                else ")"
            ),
            preuves,
        )
    return None


# ── Détecteurs d'ARTISTE ────────────────────────────────────────────────────


def interpretes(track) -> set[str]:
    """Noms normalisés des interprètes de la fiche : principal et invités."""
    noms = f"{track.primary_artist_name or ''},{track.featured_artists or ''}"
    return {
        normalize_name(n)
        for n in re.split(r",|&|\band\b|\bx\b|\bfeat\.?", noms, flags=re.IGNORECASE)
        if n.strip()
    }


def _noms_de_la_disco(ctx) -> frozenset[str]:
    """Tous les noms normalisés que la discographie porte : interprètes,
    invités et personnes créditées, quel que soit le rôle."""

    def fabriquer():
        noms = set()
        for t in ctx.disco:
            noms |= interpretes(t)
            noms.update(normalize_name(c.name) for c in t.credits or [] if c.name)
        return frozenset(noms)

    return ctx.memo("noms_de_la_disco", fabriquer)


#: Détecteurs dont un cas « pour information » reste ouvert aux règles du
#: correcteur (`revue_auto`) : un alias que MusicBrainz ET Discogs donnent se
#: confirme même sans trace dans la discographie (Q1, 2026-10-31).
#: Les crédits 🎫 aussi : ✓ Normal ou indécidable par règle (2026-11-22).
INFORMATIONS_ARBITRABLES = frozenset({"liens_proposes", "credits_api"})


def nature_lien_propose(preuves, ctx) -> str:
    """Q1 (décision utilisateur 2026-10-31) : un alias ou une formation proposé
    dont le nom n'apparaît sur AUCUNE fiche de l'artiste (ni crédit, ni
    interprète, ni invité ; nom normalisé égal) ne change aucune donnée tant
    qu'il n'est pas confirmé : pour information. Recalculé à chaque analyse —
    le nom apparu, le lien redevient une décision."""
    nom = normalize_name(preuves.get("nom") or "")
    return DECISION if nom and nom in _noms_de_la_disco(ctx) else INFORMATION


def liens_proposes(ctx):
    """Alias et formations PROPOSÉS par MusicBrainz / Discogs, pas encore
    arbitrés dans la fenêtre « Groupes »."""
    return [
        (
            r.related_name,
            f"{'formation' if r.kind != 'alias' else 'alias'} proposé"
            + (f" ({r.detail})" if r.detail else "")
            + " — à arbitrer dans « Groupes »",
            {"nom": r.related_name, "kind": r.kind},
        )
        for r in ctx.relations_proposees
    ]


DETECTEURS: tuple[Detecteur, ...] = (
    Detecteur(
        "video_etrangere",
        "Vidéo qui ne nomme pas le morceau",
        "🎬",
        video_etrangere,
        nature_du_cas=nature_video_etrangere,
    ),
    Detecteur(
        "recherche_perimee", "Vidéo de la recherche refusée par le score", "🔎", recherche_perimee
    ),
    Detecteur("vues_ytm", "Vues YouTube anormales", "📈", vues_youtube_anormales),
    Detecteur("duree_songbpm", "Durée SongBPM démentie par YouTube", "⏱️", duree_songbpm_dementie),
    Detecteur("duree_spotify", "Durée de l'ID Spotify démentie", "🎧", duree_spotify_dementie),
    Detecteur("duree_deezer", "Durée de l'ID Deezer démentie", "🎧", duree_deezer_dementie),
    Detecteur("duree_isolee", "Durée d'un témoin démentie par les catalogues", "⏱️", duree_isolee),
    Detecteur(
        "id_spotify_version", "ID Spotify d'une autre version", "🔀", id_spotify_autre_version
    ),
    Detecteur("id_spotify_partage", "Même ID Spotify, deux pages", "👯", id_spotify_partage),
    Detecteur(
        "id_catalogue_partage", "Même ID de catalogue, deux pages", "🪪", id_catalogue_partage
    ),
    Detecteur(
        "identite_derivee",
        "ISRC ou ID Apple d'une page dont l'ID est refusé",
        "🪪",
        identite_derivee,
    ),
    Detecteur("compteur_partage", "Même compteur Spotify, deux fiches", "🧮", compteur_partage),
    Detecteur("compteur_separe", "Compteurs Spotify séparés depuis", "🧮", compteur_separe),
    Detecteur(
        "jumelle_annee", "Donnée partagée avec la jumelle à l'année", "📅", donnee_de_la_jumelle
    ),
    Detecteur(
        "songbpm_titre_contenu",
        "Mesures SongBPM d'un titre contenu",
        "🪆",
        songbpm_titre_contenu,
    ),
    Detecteur("id_spotify_propose", "ID Spotify proposé (SongBPM)", "🆔", id_spotify_propose),
    Detecteur(
        "songbpm_original",
        "Version sans plateforme aux mesures SongBPM de l'original",
        "🪞",
        songbpm_de_l_original,
        formel=True,
    ),
    Detecteur(
        "songbpm_copie", "Version aux mesures de l'original", "🪞", songbpm_copie_de_l_original
    ),
    Detecteur("bpm", "BPM en désaccord", "🥁", bpm_desaccord),
    Detecteur("tonalite", "Tonalité en désaccord", "🎹", tonalite_desaccord),
    Detecteur("lrc_autre_fiche", "LRC d'une autre fiche", "📝", lrc_d_une_autre_fiche, formel=True),
    Detecteur(
        "lrc_original", "Version au LRC de son original", "📝", lrc_de_l_original, formel=True
    ),
    Detecteur(
        "paroles_autre_fiche",
        "Paroles ou LRC de repli d'une autre fiche",
        "📝",
        paroles_d_une_autre_fiche,
    ),
    Detecteur("lrc_douteux", "LRC douteux (40-60 %)", "📝", lrc_douteux),
    Detecteur(
        "lrc_live", "LRC douteux — live, Grünt, COLORS, OKLM, Skyrock", "🎤", lrc_session_live
    ),
    Detecteur("generique_duree", "Titre générique, durée partagée", "🔁", generique_meme_duree),
    Detecteur(
        "certif_autre_titre",
        "Certification d'un autre titre",
        "🏆",
        certif_d_un_autre_titre,
        formel=True,
    ),
    Detecteur("certif_date", "Certification avant la sortie", "🏆", certif_avant_sortie),
    Detecteur("doublon", "Doublon de titre", "👯", doublon_de_titre),
    Detecteur("doublon_lrc", "Même morceau ? (LRC d'une version sœur)", "👯", doublon_par_lrc),
    Detecteur("doublon_inedit", "Inédit en double", "👻", doublon_inedit),
    Detecteur("meme_place", "Deux fiches à la même place d'un disque", "📀", meme_place),
    Detecteur(
        "page_et_plateforme",
        "Fiche sans page au titre d'une page Genius",
        "🪞",
        page_et_fiche_plateforme,
    ),
    Detecteur(
        "meme_enregistrement",
        "Mêmes paroles, même durée : une seule fiche ?",
        "♊",
        meme_enregistrement,
    ),
    Detecteur(
        "page_remplacante",
        "Page Genius supprimée : sa remplaçante ?",
        "📄",
        page_remplacante,
    ),
    Detecteur(
        "hors_du_disque",
        "Fiche absente de la liste Deezer de son disque",
        "💿",
        hors_du_disque,
    ),
    Detecteur(
        "credits_api",
        "Crédits 🎫 non confirmés",
        "🎫",
        credits_api_seuls,
        nature_du_cas=nature_credits_api,
    ),
    Detecteur(
        "creee_sans_trace",
        "Fiche créée par règle, ni sur Spotify ni en vidéo",
        "🌱",
        creee_sans_trace,
    ),
    Detecteur(
        "annotee", "Page « Non-Music » sans sortie officielle", "🏷️", page_annotee_sans_trace
    ),
    Detecteur(
        "video_autre_chaine",
        "Vidéo d'un autre artiste (chaîne et durée)",
        "📺",
        video_d_une_autre_chaine,
    ),
    Detecteur(
        "coupe_catalogue",
        "Coupe de catalogue : la vidéo de la page est le morceau entier",
        "✂️",
        coupe_de_catalogue,
        formel=True,
    ),
    Detecteur(
        "video_trop_longue",
        "Vidéo Genius bien plus longue que le morceau",
        "📏",
        video_trop_longue,
    ),
    Detecteur(
        "recherche_dementie",
        "Vidéo de la recherche : ni le titre ni la durée",
        "🔎",
        recherche_dementie,
    ),
    Detecteur(
        "page_traduction",
        "Page de traduction, pas un morceau",
        "🌐",
        page_traduction,
    ),
    Detecteur(
        "video_morte",
        "Lien vers une vidéo que YouTube n'a plus",
        "🪦",
        video_morte,
    ),
    # Pour INFORMATION (décision utilisateur 2026-10-26, « la vérif manuelle,
    # c'est pour les cas que le code ne peut pas trancher ») : une page qui ne
    # porte rien (ni paroles, ni plateforme, ni album, ni vidéo, ni tiers
    # crédité) ne pèse sur aucune donnée ni aucun visuel — trancher « poubelle
    # ou inédit » n'y changerait rien. 75 fiches au 2026-10-26.
    Detecteur("sans_info", "Page Genius sans info", "🕳️", page_sans_info, nature=INFORMATION),
)

DETECTEURS_ARTISTE: tuple[DetecteurArtiste, ...] = (
    DetecteurArtiste(
        "liens_proposes",
        "Alias / formations proposés",
        "👥",
        liens_proposes,
        nature_du_cas=nature_lien_propose,
    ),
    DetecteurArtiste(
        "video_partagee",
        "Vidéo portée par plusieurs fiches",
        "🎞️",
        video_partagee,
        nature_du_cas=nature_video_partagee,
    ),
    DetecteurArtiste(
        "soeurs_identite", "Lignes sœurs : identité divergente", "🧬", soeurs_identite_divergente
    ),
    DetecteurArtiste("meme_projet", "Éditions : un même projet ?", "💽", meme_projet),
    DetecteurArtiste(
        "profils_genius",
        "Deux profils Genius : une même personne ?",
        "👤",
        profils_genius,
        nature_du_cas=nature_profils_genius,
    ),
)


def _appoint_des_places(track, preuves: dict, ctx: Contexte) -> str:
    """La place des deux fiches sur un même disque, ajoutée au MOTIF d'un 👯
    (2026-10-14) — preuve d'appoint, jamais un cas à elle seule, et hors de la
    clé du cas : un 👯 déjà tranché le reste. Seuls deux numéros d'une même
    source comparable (Deezer, jamais Genius) parlent (`positions_disque`)."""
    from src.utils.positions_disque import appoint_emplacement

    a = ctx.positions.get(track.id) or []
    for autre in preuves.get("autres") or []:
        dit = appoint_emplacement(a, ctx.positions.get(autre) or []) if a else None
        if dit:
            return f" — 📀 {dit}"
    return ""


def detecter(ctx: Contexte, detecteurs=DETECTEURS, detecteurs_artiste=DETECTEURS_ARTISTE):
    """Tous les cas, triés par impact décroissant."""
    cas = []
    for d in detecteurs:
        for t in ctx.disco:
            verdict = d.juger(t, ctx)
            if verdict:
                motif, preuves = verdict
                if d.icone == "👯":
                    motif += _appoint_des_places(t, preuves, ctx)
                poids = preuves.get("impact", impact(t))
                nature = d.nature_du_cas(t, preuves, ctx) if d.nature_du_cas else d.nature
                cle = cle_du_cas(t, preuves)
                cas.append(Cas(d.code, t.id, t.title, motif, poids, preuves, cle, nature))
    for d in detecteurs_artiste:
        for libelle, motif, preuves in d.juger(ctx):
            cle = f"artiste|{libelle}|{preuves.get('kind', '')}"
            nature = d.nature_du_cas(preuves, ctx) if d.nature_du_cas else d.nature
            poids = preuves.get("impact", 0)
            cas.append(Cas(d.code, None, libelle, motif, poids, preuves, cle, nature))
    return sorted(cas, key=lambda c: (-c.impact, c.detecteur, c.morceau))


#: Détecteurs dont les cas viennent des RUNS (oracles réseau), enregistrés dans
#: `revue_signalements` : ils n'ont pas de fonction ici, seulement un libellé.
DETECTEURS_DE_RUN: tuple[DetecteurArtiste, ...] = (
    DetecteurArtiste("kworb_variante", "Kworb : ID d'une autre version", "🔀", None),
    DetecteurArtiste("kworb_id_mal_place", "Kworb : ID sur une autre fiche", "🔀", None),
    DetecteurArtiste("kworb_id_partage", "Kworb : ID porté par deux fiches", "⚠️", None),
    DetecteurArtiste("kworb_doublon", "Kworb : doublon évident", "🔁", None),
    DetecteurArtiste("kworb_ecartee", "Kworb : ligne écartée", "⤫", None),
    DetecteurArtiste("kworb_flou", "Kworb : rapprochement flou", "≈", None),
    # Ses streams ne sont rattachés à rien : rien de faux n'est compté.
    DetecteurArtiste(
        "kworb_non_relie", "Kworb : introuvable en base", "❔", None, nature=INFORMATION
    ),
    DetecteurArtiste("kworb_a_confirmer", "Kworb : même morceau ?", "≟", None),
    DetecteurArtiste("kworb_proposition", "Kworb : variante / remix à classer", "🎚️", None),
    DetecteurArtiste("deezer_absent", "Deezer : morceau absent", "✚", None),
    DetecteurArtiste("deezer_album_absent", "Deezer : disque absent", "💿", None),
    DetecteurArtiste("deezer_version", "Deezer : version absente", "🎚️", None),
    DetecteurArtiste("deezer_apparition", "Deezer : apparition chez un autre", "👥", None),
    DetecteurArtiste("deezer_link_candidate", "Deezer : parution à confirmer", "❓", None),
    DetecteurArtiste("deezer_link_review", "Deezer : lien à revoir", "🔓", None),
    DetecteurArtiste("spotify_audit", "Spotify : identifiant démenti", "🔍", None),
    DetecteurArtiste("spotify_homonymes", "Spotify : homonymes de l'artiste", "👤", None),
    DetecteurArtiste("discogs_contredit", "Discogs : MusicBrainz contredit", "💽", None),
)
CODES_KWORB = tuple(d.code for d in DETECTEURS_DE_RUN if d.code.startswith("kworb_"))
#: Les propositions EN ATTENTE, tirées des `suggestions` du run (pas d'`a_trancher`).
CODES_PROPOSITIONS_KWORB = ("kworb_a_confirmer", "kworb_proposition")


def enregistrer_audit_spotify(data_manager, artiste, ecarts, *, retires=()) -> int:
    """Les écarts d'un audit Spotify COMPLET deviennent des signalements
    (« 🔍 Vérifier les identifiants »), moins ceux qui viennent d'être retirés."""
    par_id = {t.id: t for t in artiste.tracks or []}
    enleves = {(e["track_id"], e["spotify_id"]) for e in retires}
    cas = []
    for e in ecarts:
        if (e["track_id"], e["spotify_id"]) in enleves:
            continue
        marque = (
            "🚨 "
            if e["artiste_etranger"] or e.get("artiste_homonyme")
            else ("🔀 " if e.get("variante_etrangere") else "")
        )
        track = par_id.get(e["track_id"])
        preuves = {"spotify_id": e["spotify_id"], "spotify_sert": e["spotify"]["name"]}
        motif = f"{marque}{e['motif']} — Spotify sert « {e['spotify']['name']} »"
        if track is None:
            cas.append(
                Cas(
                    "spotify_audit",
                    e["track_id"],
                    e["titre"],
                    motif,
                    0,
                    preuves,
                    f"t{e['track_id']}|{e['spotify_id']}",
                )
            )
        else:
            cas.append(
                cas_de_run("spotify_audit", track, e["titre"], motif, preuves, impact(track))
            )
    return data_manager.remplacer_signalements(artiste.id, "spotify_audit", cas)


def enregistrer_homonymes_spotify(data_manager, artiste, homonymes) -> int:
    """Les profils Spotify HOMONYMES vus par un audit complet (`profils_homonymes`)
    : l'ID Spotify de l'artiste n'est pas connu, Spotify crédite son nom sous
    plusieurs URI. À trancher : poser le bon ID de l'artiste — le garde
    d'identité refusera alors les morceaux de l'autre (`artiste_homonyme`)."""
    cas = []
    for h in homonymes:
        if h["artiste"] != artiste.name:
            continue
        detail = " ; ".join(
            f"spotify:artist:{uri} ({len(titres)} : {', '.join(titres[:3])}"
            + ("…" if len(titres) > 3 else "")
            + ")"
            for uri, titres in h["uris"].items()
        )
        cas.append(
            cas_de_run(
                "spotify_homonymes",
                None,
                h["artiste"],
                f"{len(h['uris'])} profils Spotify au nom « {h['artiste']} » — {detail}",
                {"uris": sorted(h["uris"])},
            )
        )
    return data_manager.remplacer_signalements(artiste.id, "spotify_homonymes", cas)


def cas_de_run(detecteur: str, track, morceau: str, motif: str, preuves, impact=0) -> Cas:
    """Un cas trouvé par un RUN, avec la même clé stable que les autres.

    L'empreinte prime aussi SANS fiche (2026-12-22) : toute la réponse de Deezer
    était dans la clé, et « Schoolboy Q » devenu « ScHoolboy Q » chez elle
    suffisait à perdre un « ne pas créer » (19 décisions reprises deux fois).
    Les clés d'avant : migration e75."""
    if track is None and "empreinte" not in preuves:
        cle = f"artiste|{morceau}|" + json.dumps(preuves, sort_keys=True, default=str)
    else:
        cle = cle_du_cas(track, preuves)
    return Cas(
        detecteur, track.id if track is not None else None, morceau, motif, impact, preuves, cle
    )


@dataclass
class Revue:
    #: Cas à trancher, triés par impact.
    actifs: list[Cas]
    #: Cas que l'utilisateur a marqués normaux (consultables, rétablissables).
    masques: list[Cas]


#: Signalements Kworb qui disent « cet ID Spotify est porté par plusieurs
#: fiches » : ils ne valent que tant que c'est vrai.
_CODES_ID_PARTAGE = ("kworb_id_partage", "kworb_doublon")


def ids_spotify_encore_partages(tracks) -> set[str]:
    """Les ID Spotify que plusieurs fiches portent AUJOURD'HUI — même index que
    le run Kworb. Une fusion faite depuis (A2H « J'observe et je retiens »,
    « L'histoire est simple », « Pornostar », runs du 2026-10-01) laissait le
    signalement de la fiche gardée au panneau jusqu'au run suivant."""
    from src.utils.update_kworb import construire_index

    index = construire_index(tracks)
    return set(index.ids_partages) | set(index.doublons)


#: Écarts Deezer qui disent « cette piste n'est sur aucune fiche ».
_CODES_DEEZER_PISTE_ORPHELINE = (
    "deezer_absent",
    "deezer_album_absent",
    "deezer_version",
    "deezer_apparition",
    "deezer_link_candidate",
)


def _signalement_deezer_resolu(
    s, par_id: dict, ids_deezer: set, editions_deezer: frozenset = frozenset()
) -> bool:
    """Un écart Deezer que l'état PRÉSENT dément (2026-10-12, A2H) : la piste
    « absente » est aujourd'hui l'ID Deezer d'une fiche (« Yatch Music » —
    l'ID de « Yacht Music », perdu par une fusion puis rétabli) ; le « lien à
    revoir » n'a plus de durée indépendante qui le contredise (« Pardonne
    moi » : la durée SongBPM, d'un autre morceau, a été retirée).

    Une page notée en ÉDITION d'une fiche ou rattachée à une parution
    (`editions_deezer`) n'est plus orpheline non plus ; et un rattachement PROPOSÉ à une fiche tombe quand
    la page est déjà à une AUTRE (R3, 2026-10-27 : les pages de #12092,
    rattachées à #8199 par la règle du panneau le 2026-10-26)."""
    preuves = s["preuves"] or {}
    if s["detecteur"] in _CODES_DEEZER_PISTE_ORPHELINE:
        piste = preuves.get("piste_deezer")
        if piste is not None and piste in editions_deezer:
            return True
        if s["track_id"] is not None:
            # Un rattachement PROPOSÉ à une fiche : résolu si c'est elle qui
            # porte la piste — et sans objet si c'est une autre.
            track = par_id.get(s["track_id"])
            return track is not None and piste is not None and piste in ids_deezer
        return piste in ids_deezer
    if s["detecteur"] == "deezer_link_review":
        from types import SimpleNamespace

        from src.services.ecarts_deezer import _lien_a_revoir

        track = par_id.get(s["track_id"])
        duree = ((preuves.get("ecart") or {}).get("piste") or {}).get("duration")
        if track is None or duree is None:
            return False
        piste = preuves.get("piste_deezer")
        if piste is not None and track.deezer_id != piste:
            return True  # le lien a été délié ou remplacé depuis (A2H « Blues »)
        return _lien_a_revoir(SimpleNamespace(duration=duree), track) is None
    return False


def _cas_des_signalements(
    signalements,
    ids_disco: set,
    tracks=None,
    editions_deezer: frozenset = frozenset(),
    decisions_kworb: dict | None = None,
    disques_deezer_refuses: frozenset = frozenset(),
) -> list[Cas]:
    """Un signalement dont la fiche a disparu depuis le run (fusion,
    suppression) n'a plus d'objet ; avec `tracks`, ceux que l'état présent
    dément non plus (`_signalement_resolu`). `editions_deezer` = pages Deezer
    notées en édition d'une fiche (`track_editions`) ; `decisions_kworb` =
    décisions Kworb de l'artiste (`KworbLinksManager.load`), qui règlent les
    signalements Kworb décidés depuis le run (`update_kworb.signalement_resolu`) ;
    `disques_deezer_refuses` = les disques refusés à la main, dont plus aucune
    piste n'est proposée (*DS2 - Track by Track Commentary*, refusé le
    2026-12-21, tenait encore 30 cas au panneau jusqu'au prochain run)."""
    from src.utils.update_kworb import CODES_DECIDABLES, signalement_resolu

    partages = None
    if tracks is not None and any(s["detecteur"] in _CODES_ID_PARTAGE for s in signalements):
        partages = ids_spotify_encore_partages(tracks)
    par_id = {t.id: t for t in tracks or []}
    ids_deezer = {t.deezer_id for t in tracks or [] if t.deezer_id}

    def vivant(s) -> bool:
        if s["track_id"] is not None and s["track_id"] not in ids_disco:
            return False
        if (
            s["detecteur"].startswith("deezer_")
            and (s["preuves"] or {}).get("album_deezer") in disques_deezer_refuses
        ):
            return False
        if partages is not None and s["detecteur"] in _CODES_ID_PARTAGE:
            return (s["preuves"] or {}).get("spotify_id") in partages
        if decisions_kworb is not None and s["detecteur"] in CODES_DECIDABLES:
            track = par_id.get(s["track_id"])
            if signalement_resolu(s["detecteur"], s["preuves"] or {}, track, decisions_kworb):
                return False
        if tracks is not None:
            return not _signalement_deezer_resolu(s, par_id, ids_deezer, editions_deezer)
        return True

    return [
        Cas(
            s["detecteur"],
            s["track_id"],
            s["morceau"] or "",
            (s["motif"] or "") + _vote_de_parution(s, par_id),
            s["impact"] or 0,
            s["preuves"] or {},
            s["cle"],
            nature_de(s["detecteur"]),
        )
        for s in signalements
        if vivant(s)
    ]


def _vote_de_parution(s, par_id: dict) -> str:
    """Le vote des catalogues sur une PARUTION Deezer à confirmer, ajouté au
    motif (2026-10-13) : confirmée par deux catalogues, le rattachement est
    sûr ; démentie par deux, c'est une autre version."""
    if s["detecteur"] != "deezer_link_candidate":
        return ""
    track = par_id.get(s["track_id"])
    preuves = s["preuves"] or {}
    duree = ((preuves.get("ecart") or {}).get("piste") or {}).get("duration")
    if track is None or not duree:
        return ""
    vote = voter({**durees_du_vote(track), "deezer": duree}, duree, editions=_editions(track))
    if vote.nature == SOUTENUE and len(vote.pour) >= 2:
        return f" — durée confirmée par {', '.join(sorted(vote.pour))} : rattachement sûr"
    if vote.nature == ISOLEE:
        return f" — durée Deezer démentie par {vote.dementie_par()} : autre version probable"
    return ""


def fiches_actives(artiste) -> list:
    """Les fiches que le panneau juge : la discographie MOINS les pages
    désactivées (`DisabledTracksManager`), comme les runs
    (`runtime.restriction`). Une page désactivée à la main ne produit plus
    de cas — six pages de Kanye et Travis, désactivées, soumises encore à
    `annotee` le 2026-10-31."""
    from src.utils.disabled_tracks_manager import DisabledTracksManager

    tracks = artiste.tracks or []
    desactives = DisabledTracksManager().load_disabled_tracks(artiste.name)
    return [t for t in tracks if t.id not in desactives] if desactives else list(tracks)


def natures_des_formations(data_manager, relations) -> dict:
    """La nature de chaque formation proposée sans nature : celle déjà choisie
    chez un autre membre, sinon la règle mesurée hors ligne
    (`formations_genius.mesurer_nature`) ; absente si rien à mesurer."""
    from src.services.formations_genius import mesurer_nature
    from src.utils.formations_genius import Nature

    natures, index = {}, None
    for rel in relations:
        if rel.kind != "member_of" or rel.formation:
            continue
        connue = data_manager.nature_connue_pour(rel.related_name, humaine=True)
        if connue:
            verdict = Nature(connue, "nature déjà choisie chez un autre membre")
        else:
            if index is None:
                from src.utils.formations_membres import index_du_brut

                index = index_du_brut()
            verdict = mesurer_nature(data_manager, rel.related_name, index_membres=index)
        if verdict is not None:
            natures[rel.related_name] = verdict
    return natures


def _page_discogs(discogs_id) -> dict | None:
    """La page d'artiste Discogs `discogs_id` lue dans le brut (lecture seule)."""
    import json

    from src.persistence import brut

    if not discogs_id:
        return None
    adresse = f"https://api.discogs.com/artists/{int(discogs_id)}"
    for requete, corps in brut.dernieres_lectures("discogs", adresse).items():
        if requete.split("?")[0] != adresse:
            continue
        try:
            page = json.loads(corps)
        except ValueError:
            return None
        return page if isinstance(page, dict) else None
    return None


def temoins_des_liens(data_manager, artiste):
    """Les noms sûrs de l'artiste et de ses membres CONFIRMÉS (alias confirmés
    ou gardés pour info, page Discogs du brut) — les témoins des règles des
    liens proposés (`utils.liens_proposes`). Lectures seules."""
    from src.utils.liens_proposes import TemoinsLiens, cle, personne

    def de_la_base(nom: str):
        membre = data_manager.get_artist_by_name(nom)
        if membre is None or not membre.id:
            return personne(nom)
        return personne(
            membre.name,
            data_manager.get_artist_relations(membre.id, status=None),
            _page_discogs(membre.discogs_id),
        )

    relations = data_manager.get_artist_relations(artiste.id, status=None)
    t = TemoinsLiens(personne(artiste.name, relations, _page_discogs(artiste.discogs_id)))
    vus = set()
    for r in relations:
        if r.kind == "has_member" and r.status == "confirmed" and cle(r.related_name) not in vus:
            vus.add(cle(r.related_name))
            t.a_des_membres = True
            t.membres.append(de_la_base(r.related_name))
    noms_par_id = {a.id: a.name for a in data_manager.artistes_de_la_base()}
    for lien in data_manager.liens_de_formation(artiste.name):
        nom = noms_par_id.get(lien["artist_id"])
        if not nom:
            continue
        t.membres_par_leur_lien.add(cle(nom))
        if cle(nom) not in vus:
            vus.add(cle(nom))
            t.membres.append(de_la_base(nom))
    t.membres_proposes = [
        r.related_name for r in relations if r.kind == "has_member" and r.status == "proposed"
    ]
    if len(t.membres_proposes) >= 2:
        t.personnes_de_la_base = [
            personne(a.name, data_manager.get_artist_relations(a.id, status=None))
            for a in data_manager.artistes_de_la_base()
            if a.id != artiste.id
        ]
        # Le plus riche en noms d'abord : Mac Miller plutôt que son alias
        # Delusional Thomas, qui porte les mêmes noms.
        t.personnes_de_la_base.sort(key=lambda p: (-len(p.forts), p.nom))
    return t


def formations_prouvees_par_genius(data_manager, artiste, relations) -> dict:
    """R4 (décision utilisateur 2026-11-13) : pour chaque formation PROPOSÉE
    sans nature, l'ID que la liste Genius du membre (brut) donne en artiste
    principal — le même que celui déjà posé sur le lien, s'il en a un (sinon
    rien : deux ID, l'humain) —, et la nature que la règle mesure avec lui
    (nature déjà choisie chez un autre membre d'abord). Lectures seules."""
    from src.services.formations_genius import id_prouve_par_le_membre, mesurer_nature
    from src.utils.formations_genius import Nature

    prouvees, index = {}, None
    for rel in relations:
        if rel.kind != "member_of" or rel.formation:
            continue
        trouve = id_prouve_par_le_membre(artiste.genius_id, rel.related_name)
        if trouve is None or (rel.genius_id and int(rel.genius_id) != trouve.genius_id):
            continue
        connue = data_manager.nature_connue_pour(rel.related_name, humaine=True)
        if connue:
            verdict = Nature(connue, "nature déjà choisie chez un autre membre")
        else:
            if index is None:
                from src.utils.formations_membres import index_du_brut

                index = index_du_brut()
            verdict = mesurer_nature(
                data_manager, rel.related_name, index_membres=index, formation_id=trouve.genius_id
            )
        prouvees[rel.related_name] = (trouve.genius_id, trouve.pages, verdict)
    return prouvees


def _paires_pages_recreees(ctx: Contexte, data_manager, artiste) -> None:
    """Verse dans `ctx.fusions` les paires « page recréée ? »
    (`pages_supprimees.paires_au_panneau`), sans remplacer une paire déjà
    trouvée. `ctx.pages_supprimees` reçoit TOUTES les fiches désactivées parce
    que leur page Genius est supprimée : elles ne produisent aucun cas, mais
    restent des enregistrements que les règles de rattachement visent (règle C,
    variantes Kworb) au lieu d'en créer un doublon (NTM, remixes du *Clash*,
    2026-11-24)."""
    from src.services import pages_supprimees

    tracks = artiste.tracks or []
    supprimees, desactives = pages_supprimees.supprimees_de(data_manager, artiste.name)
    if not supprimees:
        return
    ctx.pages_supprimees = {t.id: t for t in tracks if t.id in supprimees and t.id in desactives}
    for fiche, paire in pages_supprimees.paires_au_panneau(tracks, supprimees, desactives).items():
        ctx.fusions.setdefault(fiche, paire)


def cibles_des_rattachements(ctx: Contexte) -> list:
    """Les fiches qu'un rattachement peut viser : celles du panneau, plus les
    fiches désactivées à page Genius supprimée (`ctx.pages_supprimees`)."""
    return [*ctx.disco, *ctx.pages_supprimees.values()]


def charger_contexte(data_manager, artiste) -> Contexte:
    """Le contexte des détecteurs, lu UNE fois (lectures seules) — celui
    qu'`analyser` juge, et que les politiques d'arbitrage relisent. Sans les
    pages désactivées (`fiches_actives`)."""
    tracks = fiches_actives(artiste)
    durees_editions = data_manager.get_artist_edition_durations(artiste.id)
    for t in tracks:
        t.durees_editions = editions_distinctes(
            durees_editions.get(t.id, ()), (t.durations_observees or {}).get("deezer")
        )
    ctx = contexte(
        tracks,
        data_manager.get_artist_observations(artiste.id),
        data_manager.get_artist_relations(artiste.id, status="proposed"),
    )
    actives = {t.id for t in tracks}
    ctx.desactivees = [t for t in artiste.tracks or [] if t.id not in actives]
    ctx.soeurs = data_manager.divergences_identite_soeurs(artiste.id)
    ctx.positions = data_manager.get_artist_positions(artiste.id)
    ctx.isrc_editions = data_manager.get_artist_edition_isrcs(artiste.id)
    ctx.fusions = data_manager.fusions_a_decider([t.id for t in tracks if t.id])
    _paires_pages_recreees(ctx, data_manager, artiste)
    ctx.pages_candidates = data_manager.pages_candidates()
    ctx.hors_disque = data_manager.hors_du_disque_a_decider([t.id for t in tracks if t.id])
    refs = _references_bigrammes(ctx)
    textes = {
        t.id: [(lib, texte, t.genius_id) for lib, texte in liste]
        for t in tracks
        if t.id and (liste := _textes_de_repli(t, refs))
    }
    ctx.paroles_autres_artistes = data_manager.paroles_d_autres_artistes(artiste.id, textes)
    ctx.projets_a_trancher = data_manager.cas_de_projets(artiste.id)
    ctx.profils_a_trancher = _profils_a_trancher(data_manager, artiste)
    ctx.non_music_sortis = data_manager.non_music_sortis(tracks)
    ctx.natures_formations = natures_des_formations(data_manager, ctx.relations_proposees)
    ctx.formations_prouvees = formations_prouvees_par_genius(
        data_manager, artiste, ctx.relations_proposees
    )
    if ctx.relations_proposees:
        ctx.temoins_liens = temoins_des_liens(data_manager, artiste)
    ctx.pistes_deezer_absentes = [
        (s["preuves"] or {}).get("ecart") or {}
        for s in data_manager.signalements_revue(artiste.id)
        if s["detecteur"] in ("deezer_absent", "deezer_album_absent")
    ]
    ctx.creees_par_regle = fiches_creees_par_regle(
        data_manager.corrections_revue(artiste.id), tracks
    )
    if VIDEOS_MORTES_BRANCHEES:
        ctx.videos_mortes = data_manager.videos_mortes_constatees()
    return ctx


def analyser(data_manager, artiste, ctx: Contexte | None = None) -> Revue:
    """Détecteurs hors ligne + signalements des runs, moins ce que
    l'utilisateur a déjà tranché, et sans les pages désactivées. Lectures
    seules, aucune écriture."""
    from src.utils.corrections_fiches import disques_refuses

    tracks = fiches_actives(artiste)
    ctx = ctx or charger_contexte(data_manager, artiste)
    cas = detecter(ctx)
    cas += _cas_des_signalements(
        data_manager.signalements_revue(artiste.id),
        {t.id for t in tracks},
        tracks,
        data_manager.get_artist_edition_deezer_ids(artiste.id)
        | data_manager.pages_deezer_rattachees(artiste.id),
        _decisions_kworb(artiste),
        frozenset(disques_refuses(artiste.name)),
    )
    cas = _marquer_les_fiches_decidees(data_manager, artiste, cas)
    cas.sort(key=lambda c: (-c.impact, c.detecteur, c.morceau))
    tranches = data_manager.verdicts_revue(artiste.id)
    lrc_juges = _lrc_rendus_normaux(tranches)
    par_id = {t.id: t for t in tracks}

    def tranche(c: Cas) -> bool:
        return (c.detecteur, c.cle) in tranches or _lrc_deja_juge(c, par_id, lrc_juges)

    return Revue(
        actifs=[c for c in cas if not tranche(c)],
        masques=[c for c in cas if tranche(c)],
    )


#: Détecteurs qui mettent en doute le LRC LUI-MÊME (pas une fusion de fiches).
_DETECTEURS_DU_LRC = frozenset({"lrc_autre_fiche", "lrc_original", "lrc_douteux", "lrc_live"})


def _lrc_rendus_normaux(tranches: dict) -> set[str]:
    """Les clés « fiche|empreinte du LRC » qu'un humain a dites normales : un
    LRC rétabli après sa correction automatique, ou marqué ✓ Normal, par un
    détecteur qui le désigne par son empreinte (`lrc_autre_fiche`,
    `lrc_original`). Les verdicts posés par une règle n'en sont pas."""
    return {
        cle
        for (detecteur, cle), v in tranches.items()
        if detecteur in _DETECTEURS_DU_LRC
        and v.get("verdict") == "normal"
        and not str(v.get("note") or "").startswith("regle:")
    }


def _lrc_deja_juge(c: Cas, par_id: dict, lrc_juges: set[str]) -> bool:
    """Un LRC qu'un humain a rétabli ne se re-soumet pas sous un AUTRE
    détecteur (Travis « Love Galore (Version 1) » et « (Version 2) » : LRC
    rétabli le 2026-09-29 contre `lrc_autre_fiche`, revenu au panneau en
    `lrc_douteux` ; 2026-10-31). Le même LRC seulement : un autre texte
    (autre empreinte) se juge à nouveau."""
    if c.detecteur not in _DETECTEURS_DU_LRC or not lrc_juges:
        return False
    track = par_id.get(c.track_id)
    if track is None or not track.lyrics.synced:
        return False
    from src.utils.corrections_fiches import empreinte_lrc

    return cle_du_cas(track, {"empreinte": empreinte_lrc(track.lyrics.synced)}) in lrc_juges


def _decisions_kworb(artiste) -> dict | None:
    """Les décisions Kworb de l'artiste, en base ; None si illisibles."""
    from src.utils.kworb_links_manager import KworbLinksManager

    try:
        return KworbLinksManager().load(artiste.name)
    except (OSError, ValueError):
        return None


def _marquer_les_fiches_decidees(data_manager, artiste, cas: list[Cas]) -> list[Cas]:
    """Le motif d'un cas dont la fiche (ou une ligne sœur) a une décision
    HUMAINE porte « ⚖️ décidé le … » : on ne retraite pas ce qui a été tranché
    (« Écorchée Vive », 2026-10-31). Le motif seulement — la clé du cas, qui
    porte les verdicts, n'en dépend pas."""
    from dataclasses import replace

    from src.services.historique import marque

    if not cas or artiste.id is None:
        return cas
    decidees = data_manager.decisions_humaines_par_fiche(artiste.id)
    return [
        replace(c, motif=c.motif + marque(decidees[c.track_id])) if c.track_id in decidees else c
        for c in cas
    ]


CODES_FORMELS = frozenset(d.code for d in DETECTEURS if d.formel)


def tous_les_detecteurs() -> list:
    return [*DETECTEURS, *DETECTEURS_ARTISTE, *DETECTEURS_DE_RUN]


def par_detecteur(cas: list[Cas]) -> dict[str, int]:
    compte: dict[str, int] = {}
    for c in cas:
        compte[c.detecteur] = compte.get(c.detecteur, 0) + 1
    return compte


def nature_de(code: str) -> str:
    """La nature PAR DÉFAUT des cas d'un détecteur (un détecteur à
    `nature_du_cas` peut en donner une autre cas par cas)."""
    d = next((d for d in tous_les_detecteurs() if d.code == code), None)
    return d.nature if d is not None else DECISION


def par_nature(cas: list[Cas]) -> dict[str, int]:
    """`{nature: nombre}`, les trois natures toujours présentes."""
    compte = dict.fromkeys(NATURES, 0)
    for c in cas:
        compte[c.nature] += 1
    return compte
