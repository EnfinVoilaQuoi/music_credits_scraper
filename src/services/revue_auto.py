"""Panneau « À trancher » — niveau FORMEL : les corrections faites sans attendre.

Trois niveaux de confiance (WIP, idée utilisateur du 2026-09-26) : la preuve
FORMELLE corrige seule, l'ambigu attend l'utilisateur, le reste est sain. Un
détecteur n'est formel (`Detecteur.formel`) qu'après mesure sur les vingt-cinq
artistes de la base (2026-09-27) :

- `lrc_autre_fiche` — le LRC colle à ≥ 60 % des paires de mots d'une AUTRE
  fiche et à < 40 % des siennes (démos et références qui avaient reçu le LRC
  de l'original) ;
- `certif_autre_titre` — une certification d'un autre titre, datée avant la
  sortie (18 sur 21, toutes fausses) ;
- `songbpm_original` — une autre prise sans plateforme (démo, référence, live
  inédit, remix) aux durée ET tempo SongBPM de son original (2026-09-28).

S'y ajoutent les POLITIQUES d'arbitrage validées par l'utilisateur
(`politiques_revue.REGLES_VALIDEES`, 2026-10-20 : durées) : leur cas se
corrige comme un cas formel (retrait SongBPM, retrait de l'ID Spotify d'un
autre enregistrement) ou se marque « ✓ Normal » PAR RÈGLE — note
`regle:<détecteur>`, distincte d'un verdict humain. Interrupteur :
`REGLES_BRANCHEES`, levé le 2026-10-20 après accord sur le passage à blanc.

Chaque correction passe par l'écrivain qui existe déjà (`retirer_lrc`,
`record_certifications`), pose la MÉMOIRE de refus que relisent les
producteurs (sans elle, le run suivant reposerait la donnée) et est consignée
au journal `revue_corrections` avec de quoi la DÉFAIRE. Rétablir une correction
marque le cas « normal » : la passe suivante ne la refait pas.
"""

from __future__ import annotations

import functools
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy.exc import SQLAlchemyError

from src.services.revue import (
    CODES_FORMELS,
    DECISION,
    INFORMATIONS_ARBITRABLES,
    Cas,
    Revue,
    analyser,
    charger_contexte,
    cibles_des_rattachements,
)
from src.utils import photo_fiches
from src.utils.logger import etape_de_flux, get_logger

logger = get_logger(__name__)

#: Une fiche ne montre qu'un cas par détecteur à la fois (deux certifs d'autres
#: titres : la seconde apparaît une fois la première retirée).
_PASSES_MAX = 25


@dataclass
class BilanCorrections:
    appliquees: list[str] = field(default_factory=list)
    echecs: list[str] = field(default_factory=list)

    def resume(self) -> str:
        if not self.appliquees and not self.echecs:
            return ""
        texte = f"⚡ {len(self.appliquees)} correction(s) automatique(s) (preuve formelle)"
        if self.echecs:
            texte += f", {len(self.echecs)} en échec"
        return texte + " — détail et « ↩ Rétablir » dans « À trancher »."


#: Les politiques VALIDÉES (`politiques_revue.REGLES_VALIDEES`) ne
#: s'appliquent qu'interrupteur levé — levé le 2026-10-20, l'utilisateur ayant
#: validé les 36 corrections du passage à blanc (« Je valide pour les 36
#: corrections », `scripts/simuler_regles_validees.py`).
REGLES_BRANCHEES = True

#: Famille « ID Spotify proposé » (`politiques_revue.REGLES_ID_PROPOSE`) :
#: levé le 2026-10-20, l'utilisateur ayant validé les 46 corrections du passage
#: à blanc restreint (« Je valide les 46 »).
REGLES_ID_PROPOSE_BRANCHEES = True

#: Famille « écarts Deezer » (`politiques_revue.REGLES_DEEZER`) : levé le
#: 2026-10-21, l'utilisateur ayant validé les 45 corrections du passage à blanc.
REGLES_DEEZER_BRANCHEES = True

#: Famille « liens Deezer » (délier, `politiques_revue.REGLES_LIENS_DEEZER`) :
#: levé le 2026-10-29, famille validée par l'utilisateur, resimulée sur une
#: copie de toute la base : aucun retrait (4 cas actifs, tous à l'humain :
#: deux catalogues solides contre au plus) ; les 3 « liens à revoir » qu'elle
#: aurait déliés, le run les a depuis remplacés par une page à la durée des
#: catalogues ; elle ne touche à aucun des 2 verdicts « ✓ Normal » humains.
REGLES_LIENS_DEEZER_BRANCHEES = True

#: Famille « ID Spotify porté par deux fiches » (`politiques_revue.REGLES_ID_PARTAGE`) :
#: levé le 2026-10-26 — simulée sur toute la base (2 cas, tranchés comme
#: l'utilisateur), qui ne veut plus vérifier « des trucs qu'on sait déjà ».
REGLES_ID_PARTAGE_BRANCHEES = True

#: Famille « même ID de catalogue, deux pages » (`politiques_revue.REGLES_CATALOGUE`) :
#: levé le 2026-10-27 — règle validée par l'utilisateur (6 / 6 à la main),
#: rejouée par le code sur la base d'avant les retraits : les mêmes 6.
REGLES_CATALOGUE_BRANCHEES = True

#: Famille « même compteur Spotify, deux fiches » (`politiques_revue.REGLES_COMPTEUR`,
#: règle 2a) : levé le 2026-10-27 sur accord de l'utilisateur après simulation.
REGLES_COMPTEUR_BRANCHEES = True

#: Familles BPM, tonalité, LRC, alias et liens Deezer à confirmer
#: (`politiques_revue.REGLES_ETENDUES`) : levé le 2026-10-26, chaque politique
#: simulée sur toute la base et confrontée à un témoin indépendant.
REGLES_ETENDUES_BRANCHEES = True

#: Famille « vidéo ordinaire d'un autre montage » (`politiques_revue.REGLES_VIDEO`,
#: ✓ Normal seulement) : levé le 2026-10-27 — simulée sur toute la base
#: (`scripts/simuler_durees_panneau.py`), chaque cas confronté à la vidéo et
#: aux catalogues.
REGLES_VIDEO_BRANCHEES = True

#: Famille « piste YTM ou audio d'un autre montage » (`politiques_revue.REGLES_TEMOIN`,
#: ✓ Normal seulement) : levé le 2026-11-06, validé par l'utilisateur sur la
#: simulation (6 cas / 7).
REGLES_TEMOIN_BRANCHEES = True

#: Famille « hors du disque », ✓ Normal quand l'édition physique Discogs la
#: liste (`politiques_revue.REGLES_HORS_DISQUE`, R3) : levé le 2026-11-13,
#: validé par l'utilisateur sur la simulation (8 cas, la règle « Deezer + Apple »
#: écartée : 6 erreurs sur 19).
REGLES_HORS_DISQUE_BRANCHEES = True

#: Famille « crédits 🎫 non confirmés » (`politiques_revue.REGLES_CREDITS_API`) :
#: levé le 2026-11-22, décision utilisateur — confirmés au même rôle par une
#: autre source : ✓ Normal ; le reste : indécidable (simulé : 96 cas, tous
#: indécidables, 1 crédit confirmé sur 189).
REGLES_CREDITS_API_BRANCHEES = True

#: Actions qui n'ont pas de fiche à elles : la piste Deezer « absente » n'est
#: encore sur aucune.
_SANS_FICHE = frozenset(
    {
        "deezer_appliquer",
        "deezer_rattacher_isrc",
        "deezer_rattacher_fiche",
        "deezer_rattacher_edition",
        "deezer_rattacher_generique",
        "deezer_rattacher_version",
        "deezer_rattacher_prise",
        "deezer_edition",
        "confirmer_lien",
        "confirmer_formation",
        "confirmer_formation_genius",
        "taire_lien",
        "refuser_lien",
        "kworb_tiers",
        # La ligne Kworb n'est sur aucune fiche ; la fiche visée est dans ses preuves.
        "kworb_sommer",
        "kworb_version",
        # Cas d'ARTISTE : ses fiches sont dans ses preuves.
        "retirer_video_partagee",
    }
)

#: Correcteurs qui reçoivent l'artiste (ils rejouent l'action du panneau).
_AVEC_ARTISTE = _SANS_FICHE | {
    "delier_deezer",
    "retirer_video_recherche",
    "desactiver_non_musique",
    "supprimer_non_musique",
}

#: Préfixe de la note d'un « ✓ Normal » posé par une règle (et de l'origine
#: d'un refus) — un humain n'en pose jamais.
PREFIXE_REGLE = "regle:"


def cas_surs(revue: Revue) -> list[Cas]:
    return [c for c in revue.actifs if c.detecteur in CODES_FORMELS]


def contexte_deezer(dm, artiste) -> tuple[dict, set]:
    """`({ISRC: titre} des fiches de l'artiste, de ses formations et de ses
    membres, ID Deezer de l'artiste et de ses formations)` — ce que la politique
    des écarts Deezer consulte.

    Pas les fiches des AUTRES artistes : une fiche est (artiste, page), chaque
    crédité a la sienne. Lus sur toute la base, ils rendaient « rattacher » une
    piste qu'aucune fiche à portée ne pouvait recevoir : les disques en duo de
    Swift Guad et Paco échouaient chez Paco à chaque run (2026-12-21, 40 cas)."""
    from sqlalchemy import bindparam, text

    portee = {artiste.id} | {t.artist.id for t in artiste.tracks or [] if t.artist}
    portee |= {
        r.related_artist_id
        for r in dm.get_artist_relations(artiste.id)
        if r.kind == "has_member" and r.related_artist_id
    }
    with dm.engine.connect() as conn:
        isrcs = {
            str(i).upper(): t
            for i, t in conn.execute(
                text(
                    "SELECT isrc, title FROM tracks WHERE isrc IS NOT NULL AND artist_id IN :portee"
                ).bindparams(bindparam("portee", expanding=True)),
                {"portee": sorted(p for p in portee if p)},
            ).all()
        }
    ids = {artiste.deezer_id} | {
        t.artist.deezer_id for t in artiste.tracks or [] if t.artist and t.artist.deezer_id
    }
    return isrcs, {int(i) for i in ids if i}


def membres_de(dm, artiste) -> frozenset[str]:
    """Les noms normalisés des membres CONFIRMÉS du groupe `artiste`."""
    from src.utils.title_matching import normalize_name

    return frozenset(
        normalize_name(r.related_name)
        for r in dm.get_artist_relations(artiste.id)
        if r.kind == "has_member" and r.related_name
    )


def cas_par_regle(
    revue: Revue,
    tracks: dict,
    ctx,
    *,
    durees: bool = True,
    id_propose: bool = False,
    deezer: tuple | None = None,
    liens_deezer: bool = False,
    id_partage: bool = False,
    etendues: bool = False,
    catalogue: bool = False,
    compteur: bool = False,
    video: bool = False,
    temoin: bool = False,
    hors_disque: bool = False,
    credits_api: bool = False,
    membres: frozenset = frozenset(),
) -> list[tuple[Cas, object]]:
    """`[(cas, arbitrage)]` que tranche une règle (décisions seules) : les
    durées VALIDÉES, et la famille « ID Spotify proposé » si demandée."""
    from src.services.politiques_revue import (
        A_L_HUMAIN,
        arbitrage_catalogue,
        arbitrage_compteur,
        arbitrage_credits_api,
        arbitrage_deezer,
        arbitrage_etendu,
        arbitrage_hors_disque,
        arbitrage_id_partage,
        arbitrage_id_propose,
        arbitrage_liens_deezer,
        arbitrage_temoin_hors_colonne,
        arbitrage_valide,
        arbitrage_video_hors_colonne,
    )

    sortie = []
    for c in revue.actifs:
        if c.detecteur in CODES_FORMELS:
            continue
        if c.nature != DECISION and c.detecteur not in INFORMATIONS_ARBITRABLES:
            continue
        track = tracks.get(c.track_id)
        arbitrage = None
        if durees:
            arbitrage = arbitrage_valide(c, track, ctx)
        if arbitrage is None and id_propose:
            arbitrage = arbitrage_id_propose(c, track, ctx)
        if arbitrage is None and deezer is not None:
            arbitrage = arbitrage_deezer(c, track, ctx, *deezer, membres=membres)
        if arbitrage is None and liens_deezer:
            arbitrage = arbitrage_liens_deezer(c, track, ctx)
        if arbitrage is None and id_partage:
            arbitrage = arbitrage_id_partage(c, track, ctx)
        if arbitrage is None and etendues:
            arbitrage = arbitrage_etendu(c, track, ctx)
        if arbitrage is None and catalogue:
            arbitrage = arbitrage_catalogue(c, track, ctx)
        if arbitrage is None and compteur:
            arbitrage = arbitrage_compteur(c, track, ctx)
        if arbitrage is None and video:
            arbitrage = arbitrage_video_hors_colonne(c, track, ctx)
        if arbitrage is None and temoin:
            arbitrage = arbitrage_temoin_hors_colonne(c, track, ctx)
        if arbitrage is None and hors_disque:
            arbitrage = arbitrage_hors_disque(c, track, ctx)
        if arbitrage is None and credits_api:
            arbitrage = arbitrage_credits_api(c, track, ctx)
        if arbitrage is not None and arbitrage is not A_L_HUMAIN:
            sortie.append((c, arbitrage))
    return sortie


# ── Les corrections ─────────────────────────────────────────────────────────


def _corriger_lrc(dm, track, cas: Cas) -> tuple[str, dict]:
    from src.utils.corrections_fiches import memoriser_lrc_refuse

    lrc = track.lyrics.synced
    if not lrc:
        raise LookupError("la fiche n'a plus de LRC")
    # Mémorisé d'abord : le résolveur ne le retiendra plus, quelle que soit la
    # source qui le resservirait.
    memoriser_lrc_refuse(track, lrc, origine=f"regle:{cas.detecteur}")
    retirees: list[dict] = []
    dm.retirer_lrc(track.id, lrc, retirees=retirees)
    track.lyrics.synced = None
    track.lyrics.synced_source = None
    return (
        f"LRC retiré de « {track.title} » — {cas.motif}",
        {"type": "lrc", "lrc": lrc, "observations": retirees},
    )


#: Libellé de l'édition que devient la coupe servie par les catalogues.
LABEL_COUPE = "Coupe de catalogue"


def _corriger_coupe(dm, track, cas: Cas) -> tuple[str, dict]:
    """La coupe des catalogues en ÉDITION, la durée de la vidéo en verdict
    (`revue.coupe_de_catalogue`). Les ID restent : ils sont bien ceux de ce
    morceau, et ses streams s'y lisent."""
    from src.enrichment.observation import Observation

    preuves = cas.preuves
    dm.record_track_edition(
        track.id,
        LABEL_COUPE,
        title=track.title,
        source="regle:coupe_catalogue",
        duration=preuves["duree_catalogue"],
        deezer_id=track.deezer_id,
        spotify_id=track.spotify_id,
        isrc=track.isrc,
    )
    dm.upsert_observations(track.id, [Observation("duration", preuves["duree_video"], "manual")])
    return (
        f"« {track.title} » : {preuves['duree_catalogue']} s en édition, "
        f"durée {preuves['duree_video']} s (vidéo de la page)",
        {"type": "coupe", "label": LABEL_COUPE},
    )


def _corriger_certif(dm, track, cas: Cas) -> tuple[str, dict]:
    from src.utils.corrections_fiches import cle_certif, memoriser_certif_refusee

    entree = cas.preuves["certification"]
    # Mémorisée d'abord : `apply_certifications` ne la rattachera plus.
    memoriser_certif_refusee(track, entree, origine=f"regle:{cas.detecteur}")
    cle = cle_certif(entree)
    track.certs.entries = [e for e in track.certs.entries if cle_certif(e) != cle]
    dm.record_certifications(track.id, track.certs.entries, track.certs.album_entries)
    return (
        f"{entree.get('body')} {entree.get('certification')} de « {entree.get('title')} » "
        f"retirée de « {track.title} »",
        {"type": "certif", "entree": entree},
    )


def _corriger_songbpm(dm, track, cas: Cas) -> tuple[str, dict]:
    from src.utils.corrections_fiches import refuser_pages_retirees

    retirees: list[dict] = []
    n = dm.retirer_mesures_songbpm(track.id, retirees=retirees)
    if not n:
        raise LookupError("plus aucune mesure SongBPM sur la fiche")
    # La page d'où venaient les mesures n'est plus reposée au run suivant.
    refuser_pages_retirees(track, retirees, origine=f"regle:{cas.detecteur}")
    return (
        f"{n} mesure(s) SongBPM retirée(s) de « {track.title} » — {cas.motif}",
        {"type": "observations", "observations": retirees},
    )


def _corriger_champs_songbpm(dm, track, cas: Cas) -> tuple[str, dict]:
    """Les champs SongBPM que désigne le cas (`preuves["champs"]` : toute la
    mesure, ou la DURÉE seule d'une coupe du même morceau — décision
    utilisateur 2026-10-30) partent de la fiche (lignes sœurs comprises), et
    leurs VALEURS sont refusées (`mesure_songbpm`) : aucune page n'était gardée
    avant le 2026-10-27, refuser la page ne tenait pas. Toute la mesure
    emporte aussi le refus de sa page, quand elle est connue."""
    from src.utils.corrections_fiches import (
        CHAMPS_MESURE_SONGBPM,
        memoriser_mesure_songbpm_refusee,
        pages_des_observations,
        refuser_pages_retirees,
    )

    champs = tuple(c for c in cas.preuves.get("champs") or () if c in CHAMPS_MESURE_SONGBPM)
    if not champs:
        raise LookupError("aucun champ SongBPM désigné")
    origine = f"{PREFIXE_REGLE}{cas.detecteur}"
    retirees: list[dict] = []
    tout = set(champs) == set(CHAMPS_MESURE_SONGBPM)
    n = dm.retirer_mesures_songbpm(track.id, retirees=retirees, champs=None if tout else champs)
    if not n:
        raise LookupError("plus aucune mesure SongBPM à retirer sur la fiche")
    propres = [o for o in retirees if o["track_id"] == track.id]
    mesure = {o["field"]: o["value"] for o in propres if o["field"] in champs}
    pages = pages_des_observations(propres)
    memoriser_mesure_songbpm_refusee(
        track, mesure, origine=origine, page=pages[0] if pages else None
    )
    if tout:
        refuser_pages_retirees(track, retirees, origine=origine)
    quoi = "mesure(s) SongBPM" if tout else f"{', '.join(champs)} SongBPM"
    return (
        f"{n} {quoi} retirée(s) de « {track.title} » — {cas.motif}",
        {"type": "observations", "observations": retirees, "mesure_songbpm": mesure},
    )


def _corriger_getsongbpm(dm, track, cas: Cas) -> tuple[str, dict]:
    """Les mesures GetSongBPM de la fiche partent (lignes sœurs comprises), et
    la chanson GetSongBPM d'où elles venaient est refusée — quand elle est
    connue (`getsongbpm_page`, observée depuis le 2026-10-29)."""
    from src.utils.corrections_fiches import refuser_pages_retirees

    retirees: list[dict] = []
    n = dm.retirer_mesures_songbpm(track.id, retirees=retirees, source="getsongbpm")
    if not n:
        raise LookupError("plus aucune mesure GetSongBPM sur la fiche")
    refuser_pages_retirees(track, retirees, origine=f"regle:{cas.detecteur}")
    return (
        f"{n} mesure(s) GetSongBPM retirée(s) de « {track.title} » — {cas.motif}",
        {"type": "observations", "observations": retirees},
    )


def _rendus_a_l_humain(dm, artist_id: int) -> set[tuple[str, str]]:
    """Les cas dont une correction PAR RÈGLE a été défaite (« ↩ Rétablir ») :
    l'humain a dit non, la règle ne les reprend plus."""
    return {
        (c["detecteur"], c["cle"])
        for c in dm.corrections_revue(artist_id, retablies=True)
        if c.get("retablie_at") and str(c.get("action") or "").startswith(PREFIXE_REGLE)
    }


def _corriger_spotify(dm, track, cas: Cas) -> tuple[str, dict]:
    from src.utils.corrections_fiches import memoriser_id_refuse
    from src.utils.spotify_audit import rejeter_spotify_id

    sid = cas.preuves.get("spotify_id")
    if not sid or sid not in {track.spotify_id, *(track.spotify_ids or [])}:
        raise LookupError("la fiche ne porte plus cet ID Spotify")
    from src.utils.spotify_identity import est_accepte

    if est_accepte(track, sid):
        # Une règle ne défait pas un geste humain : Kery James « Le Ghetto
        # Français (version acoustique) », ID accepté à la main, retiré par
        # `compteur_partage` à cause d'une observation Kworb périmée sur la page
        # d'Ideal J (2026-11-14).
        raise LookupError("ID accepté à la main : pas de retrait par une règle")
    from src.utils.track_repository import TrackRepository

    # Le rapport du retrait ne garde que (champ, source) : les VALEURS, de quoi
    # rétablir, se lisent avant.
    liees = TrackRepository.SOURCES_LIEES_A_L_ID_SPOTIFY
    retirees = [
        {
            "track_id": track.id,
            "field": o.field,
            "source": o.source,
            "value": o.value,
            "confidence": o.confidence,
            "seen_at": str(o.seen_at) if o.seen_at else None,
        }
        for o in dm.get_artist_observations(track.artist.id).get(track.id, [])
        if o.source in liees
    ]
    # Mémorisé d'abord, avec son origine : le gate ne le reposera plus.
    memoriser_id_refuse(track, sid, origine=f"{PREFIXE_REGLE}{cas.detecteur}")
    rejeter_spotify_id(dm, track, sid)
    return (
        f"ID Spotify {sid} retiré de « {track.title} » — {cas.motif}",
        {"type": "spotify", "spotify_id": sid, "observations": retirees},
    )


def _marquer_normal(dm, artist_id: int, cas: Cas) -> tuple[str, dict]:
    dm.trancher_cas(
        artist_id,
        cas.detecteur,
        cas.cle,
        morceau=cas.morceau,
        motif=cas.motif,
        note=f"{PREFIXE_REGLE}{cas.detecteur}",
    )
    return (f"« {cas.morceau} » marqué normal par règle — {cas.motif}", {"type": "verdict"})


def _marquer_indecidable(dm, artist_id: int, cas: Cas) -> tuple[str, dict]:
    """Verdict « indécidable » posé par une règle (aucune donnée ne tranche,
    décision utilisateur) : hors du panneau et du critère, compté parmi les
    indécidables ; « ↩ Rétablir » le rend à l'humain (type `verdict`)."""
    from src.utils.revue_repository import VERDICT_INDECIDABLE

    dm.trancher_cas(
        artist_id,
        cas.detecteur,
        cas.cle,
        verdict=VERDICT_INDECIDABLE,
        morceau=cas.morceau,
        motif=cas.motif,
        note=f"{PREFIXE_REGLE}{cas.detecteur}",
    )
    return (f"« {cas.morceau} » indécidable par règle — {cas.motif}", {"type": "verdict"})


def _poser_id(dm, track, cas: Cas) -> tuple[str, dict]:
    from src.utils.spotify_identity import valider_identite

    sid = cas.preuves["spotify_id_propose"]
    if track.spotify_id:
        raise LookupError("la fiche porte déjà un ID Spotify")
    # Revalidé AU MOMENT D'ÉCRIRE (gate strict) : tout site qui pose un ID passe
    # par le gate (`TestToutProducteurPasseParLeGate`), la politique n'en tient pas lieu.
    if not valider_identite(track, sid, lire_album=lambda _sid: None):
        raise LookupError(f"l'ID {sid} ne passe plus le contrôle d'identité")
    if not dm.update_track_spotify_id(track.id, sid, source=cas.preuves.get("source") or "regle"):
        raise LookupError(f"l'ID {sid} n'a pas pu être posé")
    track.spotify_id = sid
    return (
        f"ID Spotify {sid} posé sur « {track.title} »",
        {"type": "pose_spotify", "spotify_id": sid},
    )


def _refuser_id(dm, track, cas: Cas) -> tuple[str, dict]:
    from src.utils.corrections_fiches import memoriser_id_refuse

    sid = cas.preuves["spotify_id_propose"]
    memoriser_id_refuse(track, sid, origine=f"{PREFIXE_REGLE}{cas.detecteur}")
    return (
        f"ID Spotify {sid} refusé pour « {track.title} »",
        {"type": "refus_spotify", "spotify_id": sid},
    )


def _confirmer_lien(_dm, _track, cas: Cas, *, artiste) -> tuple[str, dict]:
    """Confirme un alias proposé — l'action du panneau ; rétablir le remet
    « proposé »."""
    from src.services import revue_actions

    ctx = _contexte_action(_dm, artiste)
    compte_rendu = revue_actions._statut_lien("confirmed")(ctx, cas)
    return compte_rendu, {
        "type": "lien",
        "nom": cas.preuves["nom"],
        "kind": cas.preuves["kind"],
    }


def _statut_de_regle(statut: str):
    """Tait (`info`, le statut des états civils) ou refuse un lien proposé
    (`utils.liens_proposes.juger`, 2026-11-22) ; rétablir le remet « proposé »."""

    def corriger_lien(dm, _track, cas: Cas, *, artiste) -> tuple[str, dict]:
        nom, kind = cas.preuves["nom"], cas.preuves["kind"]
        if not dm.set_relation_status(artiste.id, nom, kind, statut):
            raise LookupError(f"lien « {nom} » introuvable")
        geste = "gardé pour info" if statut == "info" else "refusé"
        return f"« {nom} » {geste}", {"type": "lien", "nom": nom, "kind": kind}

    return corriger_lien


def _confirmer_formation_genius(dm, track, cas: Cas, *, artiste) -> tuple[str, dict]:
    """R4 : pose l'ID Genius de la formation que les morceaux du membre
    prouvent (`id_prouve_par_le_membre`, relu au moment d'écrire), puis la
    confirme comme `_confirmer_formation` — sa nature mesurée avec cet ID."""
    from src.services.formations_genius import id_prouve_par_le_membre

    nom = cas.preuves["nom"]
    trouve = id_prouve_par_le_membre(artiste.genius_id, nom)
    if trouve is None:
        raise LookupError(f"« {nom} » : plus aucun morceau du membre ne la prouve")
    avant = next(
        (
            r.genius_id
            for r in dm.get_artist_relations(artiste.id, status="proposed")
            if r.kind == "member_of" and r.related_name == nom
        ),
        None,
    )
    if not dm.poser_genius_id_formation(artiste.id, nom, "member_of", trouve.genius_id):
        raise LookupError(f"lien « {nom} » introuvable")
    compte_rendu, annulation = _confirmer_formation(dm, track, cas, artiste=artiste)
    annulation = {**annulation, "genius_id_avant": avant}
    return f"{compte_rendu} — ID Genius {trouve.genius_id}", annulation


def _confirmer_formation(dm, _track, cas: Cas, *, artiste) -> tuple[str, dict]:
    """Confirme une formation que MusicBrainz et Discogs donnent : la nature déjà
    choisie pour elle chez un autre membre, sinon celle que mesure la règle
    (`formations_genius.mesurer_nature`, 2026-11-12), sinon « collectif ». La
    nature est notée posée par règle (`formation_origine`). Un lien
    `has_member` n'a pas de nature (il ne réunit rien). Rétablir rend le lien
    « proposé », sans la nature posée ici."""
    from src.services.formations_genius import mesurer_nature

    nom, kind = cas.preuves["nom"], cas.preuves["kind"]
    nature, origine = None, None
    if kind == "member_of":
        mesure = mesurer_nature(dm, nom)
        nature, origine = dm.nature_connue_pour(nom, humaine=True), f"{PREFIXE_REGLE}nature_connue"
        if nature is None and mesure is not None:
            if mesure.nature is None:
                raise LookupError(f"nature de « {nom} » indécise : {mesure.motif}")
            nature, origine = mesure.nature, f"{PREFIXE_REGLE}nature_genius"
        if nature is None:
            nature, origine = "collectif", f"{PREFIXE_REGLE}formation_mb_et_discogs"
    relation = next(
        (
            r
            for r in dm.get_artist_relations(artiste.id, status="proposed")
            if r.kind == kind and r.related_name == nom
        ),
        None,
    )
    if relation is None:
        raise LookupError(f"lien « {nom} » introuvable")
    if relation.formation:  # nature déjà choisie sur le lien : elle reste
        nature = origine = None
    posee = bool(nature)
    if not dm.set_relation_status(
        artiste.id, nom, kind, "confirmed", formation=nature, origine=origine
    ):
        raise LookupError(f"lien « {nom} » introuvable")
    return (
        f"« {nom} » confirmé" + (f" ({nature})" if nature else ""),
        {"type": "lien", "nom": nom, "kind": kind, "nature_posee": posee},
    )


def _annulation_kworb(dm, artiste, titre: str, track_id, avant: int) -> dict:
    """L'annulation d'une fiche venue de Kworb. `creee` est None quand la décision
    a retrouvé une fiche déjà en base (`kworb_decisions._morceau_existant`) :
    « Rétablir » n'a alors rien à supprimer."""
    nees = {f["id"]: f for f in dm.fiches_nees_apres(artiste.id, avant)}
    creee = nees.get(track_id)
    return {
        "type": "fiche_kworb",
        "kworb_title": titre,
        "creee": track_id if creee else None,
        "genius_id": creee["genius_id"] if creee else None,
    }


def _kworb_tiers(dm, _track, cas: Cas, *, artiste) -> tuple[str, dict]:
    """Crée la fiche d'un remix par un tiers — la décision du panneau, telle
    quelle (`kworb_decisions.appliquer`, page Spotify lue). Rétablir supprime
    la fiche créée et rend la ligne à la proposition."""
    from src.services import revue_actions
    from src.utils.title_matching import normalize_title

    ctx = _contexte_action(dm, artiste)
    avant = dm.dernier_id_de_fiche()
    compte_rendu = revue_actions._kworb_decision("tiers")(ctx, cas)
    titre = cas.preuves["kworb_title"]
    decision = (
        revue_actions._kworb_links().load(artiste.name)["decisions"].get(normalize_title(titre), {})
    )
    return compte_rendu, _annulation_kworb(dm, artiste, titre, decision.get("track_id"), avant)


def _kworb_version(dm, _track, cas: Cas, *, artiste) -> tuple[str, dict]:
    """Crée la fiche à part d'une VERSION Kworb (`kworb_decisions`, voie
    « version », page Spotify lue). Rétablir la supprime, comme `_kworb_tiers`."""
    from src.services import revue_actions
    from src.utils.title_matching import normalize_title

    ctx = _contexte_action(dm, artiste)
    avant = dm.dernier_id_de_fiche()
    compte_rendu = revue_actions._kworb_decision("version")(ctx, cas)
    titre = cas.preuves["kworb_title"]
    decision = (
        revue_actions._kworb_links().load(artiste.name)["decisions"].get(normalize_title(titre), {})
    )
    return compte_rendu, _annulation_kworb(dm, artiste, titre, decision.get("track_id"), avant)


def _kworb_sommer(dm, _track, cas: Cas, *, artiste) -> tuple[str, dict]:
    """Somme la ligne Kworb à la fiche dont l'ID a la durée (`kworb_decisions`,
    voie « existant » vers le morceau existant, « edition » vers le socle).
    Avant, ce que l'écriture remplace est lu — le compteur Kworb de la fiche,
    l'ID qu'elle reçoit si elle n'en avait pas — de quoi rétablir."""
    from src.services import revue_actions

    preuves = cas.preuves
    existants = preuves.get("existants") or []
    if preuves.get("proposition") == "existant" and len(existants) == 1:
        voie, cible_id = "existant", existants[0][0]
    else:
        voie, cible_id = "edition", preuves.get("parent_track_id")
    fiche = next((t for t in artiste.tracks or [] if t.id == cible_id), None)
    if fiche is None:
        raise LookupError("la fiche visée n'est plus dans la discographie")
    avant = {fiche.spotify_id, *(fiche.spotify_ids or ())}
    compteurs = [
        {
            "track_id": fiche.id,
            "field": o.field,
            "source": o.source,
            "value": o.value,
            "confidence": o.confidence,
            "seen_at": str(o.seen_at) if o.seen_at else None,
        }
        for o in dm.get_artist_observations(fiche.artist.id).get(fiche.id, [])
        if o.field == "spotify_streams" and o.source == "kworb"
    ]
    compte_rendu = revue_actions._kworb_decision(voie)(_contexte_action(dm, artiste), cas)
    sid = preuves.get("spotify_id")
    apres = next((t for t in dm.get_artist_tracks(fiche.artist.id) if t.id == fiche.id), None)
    pose = (
        sid
        if apres is not None and sid not in avant and sid in {apres.spotify_id, *apres.spotify_ids}
        else None
    )
    return compte_rendu, {
        "type": "somme_kworb",
        "kworb_title": preuves["kworb_title"],
        "track_id": fiche.id,
        "spotify_id": pose,
        "observations": compteurs,
    }


#: Les durées tirées des vidéos, qui partent avec elles (`forget_track_video`).
_SOURCES_DUREE_VIDEO = ("youtube", "youtube_video", "youtube_officiel")


def _retirer_video_partagee(dm, _track, cas: Cas, *, artiste) -> tuple[str, dict]:
    """Retire la vidéo des fiches qui ne sont pas la sienne (`garder` est
    celle de son interprète principal), avec un refus de RÈGLE. Avant, ce
    que le retrait emporte est lu — liens de la vidéo, durées tirées des
    vidéos, lignes sœurs comprises, lien principal de la fiche — de quoi
    rétablir."""
    from sqlalchemy import text

    from src.utils.corrections_fiches import memoriser_video_refusee
    from src.utils.youtube_utils import extract_video_id

    vid = cas.preuves["video_id"]
    fiches = {t.id: t for t in artiste.tracks or []}
    # Un cas d'une seule fiche (`video_etrangere`) ne liste pas ses porteuses.
    ids = cas.preuves.get("track_ids") or [cas.track_id]
    cibles = [fiches[tid] for tid in ids if tid in fiches]
    if not cibles:
        raise LookupError("aucune fiche à qui retirer la vidéo")
    # Entiers seuls dans les listes IN (ID de base, pages Genius).
    pages = ",".join(str(int(t.genius_id)) for t in cibles if t.genius_id) or "NULL"
    fiches_cibles = ",".join(str(int(t.id)) for t in cibles)
    sources = ",".join(f"'{s}'" for s in _SOURCES_DUREE_VIDEO)
    with dm.engine.connect() as conn:
        liens = [
            dict(r)
            for r in conn.execute(
                text(
                    "SELECT track_id, video_id, url, kind, source, views, title, recherche, "
                    "duration, channel, channel_id "
                    "FROM track_videos WHERE video_id = :v AND track_id IN "
                    f"(SELECT id FROM tracks WHERE id IN ({fiches_cibles}) "
                    f"OR genius_id IN ({pages}))"
                ),
                {"v": vid},
            ).mappings()
        ]
        porteuses = ",".join(str(int(r["track_id"])) for r in liens) or "NULL"
        durees = [
            dict(r)
            for r in conn.execute(
                text(
                    "SELECT track_id, field, value, source, confidence, seen_at FROM observations "
                    f"WHERE track_id IN ({porteuses}) AND field = 'duration' "
                    f"AND source IN ({sources})"
                )
            ).mappings()
        ]
    principaux = []
    for t in cibles:
        if extract_video_id(t.youtube_url) == vid:
            principaux.append(
                {"track_id": t.id, "url": t.youtube_url, "source": t.youtube_url_source}
            )
            dm.clear_track_youtube_link(t.id)
            t.youtube_url = t.youtube_url_source = None
        memoriser_video_refusee(t, vid, origine=f"{PREFIXE_REGLE}{cas.detecteur}")
        dm.forget_track_video(t.id, vid)
        t.videos = [v for v in t.videos or [] if v.video_id != vid]
    gardee = fiches.get(cas.preuves.get("garder"))
    retiree = f"vidéo {vid} retirée de {', '.join(f'« {t.title} »' for t in cibles)}"
    return (
        f"{retiree}, gardée par « {gardee.title} »" if gardee else f"{retiree} — {cas.motif}"
    ), {
        "type": "videos",
        "video_id": vid,
        "track_ids": [t.id for t in cibles],
        "liens": liens,
        "observations": [
            {**o, "seen_at": str(o["seen_at"]) if o["seen_at"] else None} for o in durees
        ],
        "principaux": principaux,
    }


def _contexte_action(dm, artiste):
    from src.services import revue_actions
    from src.utils.deezer_identity import lire_piste_http

    tracks = {t.id: t for t in artiste.tracks or []}
    # Sans lecteur, une fiche créée n'a pas les contributeurs de SA piste (la liste
    # d'un album ne les donne pas) : même lecture que la fenêtre « À trancher ».
    return revue_actions.ContexteAction(
        dm, artiste, tracks, renvois={"lire_piste_deezer": lire_piste_http}
    )


def _deezer_appliquer(dm, _track, cas: Cas, *, artiste) -> tuple[str, dict]:
    """Crée la fiche d'une piste « absente », ou rattache une parution à
    confirmer — l'action du panneau, telle quelle (`creer_lignes`)."""
    from src.services import ecarts_deezer, revue_actions

    ctx = _contexte_action(dm, artiste)
    piste = cas.preuves["ecart"]["piste"]
    avant = dm.dernier_id_de_fiche()
    compte_rendu = revue_actions._deezer_appliquer(ctx, cas)
    if compte_rendu.endswith(ecarts_deezer.SANS_EFFET):
        # Rien n'a changé : journalisé comme une correction, le cas revenait à
        # chaque run (« Bad Boys de Marseille, Pt. 2 », 8 fois, 2026-12-22).
        _marquer_normal(dm, artiste.id, cas)
        return compte_rendu, {"type": "verdict"}
    if cas.detecteur == "deezer_link_candidate":
        return compte_rendu, {
            "type": "lien_deezer",
            "track_id": cas.track_id,
            "ecart": cas.preuves["ecart"],
        }
    # La fiche CRÉÉE, ou None : la piste pouvait être déjà en base. « Rétablir »
    # ne supprime que celle-là (`_fiche_a_supprimer`).
    creee = next(
        (
            f
            for f in dm.fiches_nees_apres(artiste.id, avant)
            if str(f["deezer_id"] or "") == str(piste.get("id"))
        ),
        None,
    )
    return compte_rendu, {
        "type": "fiche_deezer",
        "deezer_id": piste.get("id"),
        "creee": creee["id"] if creee else None,
        "genius_id": creee["genius_id"] if creee else None,
    }


def _deezer_rattacher_isrc(dm, _track, cas: Cas, *, artiste) -> tuple[str, dict]:
    from src.services import revue_actions

    ctx = _contexte_action(dm, artiste)
    isrc = str(cas.preuves["ecart"]["piste"].get("isrc") or "").upper()
    fiche = next((t for t in ctx.tracks.values() if t.isrc and str(t.isrc).upper() == isrc), None)
    compte_rendu = revue_actions._deezer_rattacher_isrc(ctx, cas)
    annulation = {
        "type": "lien_deezer",
        "track_id": fiche.id if fiche else None,
        "ecart": cas.preuves["ecart"],
    }
    if fiche is None:
        # Rattachée aux fiches des MEMBRES (réédition de leurs albums solo
        # créditée à la formation) : chaque lien se défait chez son membre.
        annulation["membres"] = [
            {"artist_id": membre.id, "track_id": t.id}
            for membre, t in revue_actions.fiches_des_membres_a_l_isrc(dm, artiste, isrc)
        ]
    return compte_rendu, annulation


def _fiche_designee(dm, artiste, cible_id: int | None):
    """La fiche que la règle a désignée (`Arbitrage.cible_id`), ou None sans
    désignation. Absente : `LookupError` — jamais une autre à sa place."""
    if cible_id is None:
        return None
    for t in artiste.tracks or []:
        if t.id == cible_id:
            return t
    for t in cibles_des_rattachements(charger_contexte(dm, artiste)):
        if t.id == cible_id:
            return t
    raise LookupError(f"la fiche #{cible_id} n'est plus dans la discographie")


def _deezer_rattacher_fiche(
    dm, _track, cas: Cas, *, artiste, cible_id: int | None = None
) -> tuple[str, dict]:
    """Rattache la piste « absente » à la fiche de son disque
    (`politiques_revue.fiche_du_meme_disque`) — le geste de
    `_deezer_rattacher_isrc`, la fiche désignée par le disque."""
    from src.services.politiques_revue import (
        fiche_de_la_place_restante,
        fiche_du_disque_aux_mots_pres,
        fiche_du_disque_d_un_autre_principal,
        fiche_du_meme_disque,
        fiche_generique_du_disque,
        fiche_sans_duree_du_disque,
        fiches_de_l_isrc,
    )

    preuve = cas.preuves["ecart"]
    if (designee := _fiche_designee(dm, artiste, cible_id)) is not None:
        return _rattacher_a(dm, artiste, preuve, designee, "meme_disque")
    piste, album = preuve.get("piste") or {}, preuve.get("album") or {}
    disque = album.get("title")
    ctx = charger_contexte(dm, artiste)
    disco = ctx.disco
    fiche = (
        fiche_du_disque_d_un_autre_principal(piste, disque, disco)
        if preuve.get("matched_by") == "title_autre_principal"
        else None
    ) or (
        fiche_du_meme_disque(piste, disque, disco)
        or fiche_sans_duree_du_disque(piste, disque, cibles_des_rattachements(ctx))
        or fiche_de_la_place_restante(piste, album, ctx)
        or fiche_du_disque_aux_mots_pres(piste, disque, disco)
        or fiche_generique_du_disque(piste, disque, disco)
    )
    if fiche is None:
        # L'autre édition du disque vient de donner sa page à la fiche, dans la
        # même passe (La Fouine, *Aller Retour* et sa Digital Deluxe) : l'ISRC
        # qu'elle lui a apporté la désigne.
        memes = fiches_de_l_isrc(str(piste.get("isrc") or "").upper(), disco)
        fiche = memes[0] if len(memes) == 1 else None
    if fiche is None:
        raise LookupError("la fiche du disque n'est plus identifiable")
    return _rattacher_a(dm, artiste, preuve, fiche, "meme_disque")


def _deezer_rattacher_edition(
    dm, _track, cas: Cas, *, artiste, cible_id: int | None = None
) -> tuple[str, dict]:
    """A1 : rattache l'édition de support à sa fiche
    (`politiques_revue.fiche_de_l_edition_de_support`) — seconde page ou
    édition de diffusion notées en ÉDITION par `_renseigner_fiche`."""
    from src.services.politiques_revue import fiche_de_l_edition_de_support

    preuve = cas.preuves["ecart"]
    if (designee := _fiche_designee(dm, artiste, cible_id)) is not None:
        return _rattacher_a(dm, artiste, preuve, designee, "edition_de_support")
    disco = charger_contexte(dm, artiste).disco
    if cas.track_id is not None:
        # Parution à confirmer : le cas désigne sa fiche
        # (`_edition_a_la_duree_de_l_id_spotify`).
        fiche = next((t for t in disco if t.id == cas.track_id), None)
    else:
        trouvee = fiche_de_l_edition_de_support(preuve.get("piste") or {}, disco)
        fiche = trouvee[0] if trouvee else None
    if fiche is None:
        raise LookupError("la fiche de l'édition n'est plus identifiable")
    return _rattacher_a(dm, artiste, preuve, fiche, "edition_de_support")


def _deezer_rattacher_generique(
    dm, _track, cas: Cas, *, artiste, cible_id: int | None = None
) -> tuple[str, dict]:
    """Règle C (2) : rattache le générique d'une compilation (ou d'une
    réédition) à la fiche du disque le plus ancien
    (`politiques_revue.generique_du_disque_le_plus_ancien`)."""
    from src.services.politiques_revue import generique_du_disque_le_plus_ancien

    preuve = cas.preuves["ecart"]
    if (designee := _fiche_designee(dm, artiste, cible_id)) is not None:
        return _rattacher_a(dm, artiste, preuve, designee, "generique_plus_ancien")
    ctx = charger_contexte(dm, artiste)
    geste, fiche = generique_du_disque_le_plus_ancien(
        preuve.get("piste") or {},
        preuve.get("album") or {},
        ctx.disco,
        ctx.pistes_deezer_absentes,
    )
    if geste != "rattacher":
        raise LookupError("la fiche du générique n'est plus identifiable")
    return _rattacher_a(dm, artiste, preuve, fiche, "generique_plus_ancien")


def _deezer_rattacher_version(
    dm, _track, cas: Cas, *, artiste, cible_id: int | None = None
) -> tuple[str, dict]:
    """Règle C : rattache la version Deezer à la fiche qui la porte sous un
    autre libellé (`politiques_revue.fiche_de_la_version`)."""
    from src.services.politiques_revue import fiche_de_la_version

    preuve = cas.preuves["ecart"]
    if (designee := _fiche_designee(dm, artiste, cible_id)) is not None:
        return _rattacher_a(dm, artiste, preuve, designee, "version_portee")
    fiche = fiche_de_la_version(preuve.get("piste") or {}, charger_contexte(dm, artiste).disco)
    if fiche is None:
        raise LookupError("la fiche de la version n'est plus identifiable")
    return _rattacher_a(dm, artiste, preuve, fiche, "version_portee")


def _deezer_rattacher_prise(
    dm, _track, cas: Cas, *, artiste, cible_id: int | None = None
) -> tuple[str, dict]:
    """Rattache une seconde page Deezer à la fiche que son disque porte déjà
    (`politiques_revue.fiche_de_la_prise`)."""
    from src.services.politiques_revue import fiche_de_la_prise

    preuve = cas.preuves["ecart"]
    if (designee := _fiche_designee(dm, artiste, cible_id)) is not None:
        return _rattacher_a(dm, artiste, preuve, designee, "prise_portee")
    fiche = fiche_de_la_prise(
        preuve.get("piste") or {},
        (preuve.get("album") or {}).get("title"),
        charger_contexte(dm, artiste).disco,
    )
    if fiche is None:
        raise LookupError("la fiche de la prise n'est plus identifiable")
    return _rattacher_a(dm, artiste, preuve, fiche, "prise_portee")


def _rattacher_a(dm, artiste, preuve: dict, fiche, matched_by: str) -> tuple[str, dict]:
    """Le lien de la piste Deezer à `fiche` (`creer_lignes`), défait par
    `retablir` (type `lien_deezer`)."""
    from src.services import ecarts_deezer

    ctx = _contexte_action(dm, artiste)
    ecart = ecarts_deezer.ecart_depuis(preuve, ctx.tracks)
    ecart.nature, ecart.existing_track, ecart.matched_by = "link", fiche, matched_by
    compte_rendu = ecarts_deezer.creer_une_ligne(dm, artiste, ecart)
    return compte_rendu, {"type": "lien_deezer", "track_id": fiche.id, "ecart": preuve}


def _deezer_edition(
    dm, _track, cas: Cas, *, artiste, cible_id: int | None = None
) -> tuple[str, dict]:
    """Note la piste « absente » en ÉDITION de sa fiche (`_edition_d_une_fiche`)."""
    from src.services import editions
    from src.services.politiques_revue import edition_du_meme_disque

    piste = cas.preuves["ecart"]["piste"]
    titre = piste.get("title") or cas.morceau
    socle = _fiche_designee(dm, artiste, cible_id)
    if socle is None:
        disco = charger_contexte(dm, artiste).disco
        socle = editions.socle_au_sous_titre_pres(
            titre, piste.get("duration"), disco
        ) or edition_du_meme_disque(
            piste, (cas.preuves["ecart"].get("album") or {}).get("title"), disco
        )
    if socle is None:
        raise LookupError("le morceau d'origine n'est plus identifiable")
    editions.rattacher(
        dm,
        socle,
        titre,
        "deezer",
        duration=piste.get("duration"),
        deezer_id=piste.get("id"),
        isrc=piste.get("isrc"),
    )
    return f"« {titre} » noté en édition de « {socle.title} »", {
        "type": "edition_deezer",
        "track_id": socle.id,
        "label": editions.libelle(titre),
    }


def _delier_deezer(dm, track, cas: Cas, *, artiste) -> tuple[str, dict]:
    """Délie l'ID Deezer (`duree_deezer`) ou la parution à revoir
    (`deezer_link_review`) — l'action du panneau ; les observations Deezer de
    la fiche sont lues AVANT, de quoi rétablir."""
    from src.services import revue_actions

    did = cas.preuves.get("deezer_id") or cas.preuves.get("piste_deezer")
    if not did:
        raise LookupError("aucun ID Deezer à délier")
    retirees = [
        {
            "track_id": track.id,
            "field": o.field,
            "source": o.source,
            "value": o.value,
            "confidence": o.confidence,
            "seen_at": str(o.seen_at) if o.seen_at else None,
        }
        for o in dm.get_artist_observations(track.artist.id).get(track.id, [])
        if o.source == "deezer"
    ]
    ctx = _contexte_action(dm, artiste)
    if cas.detecteur in ("duree_deezer", "id_catalogue_partage"):
        compte_rendu = revue_actions._delier_deezer(ctx, cas)
    else:
        compte_rendu = revue_actions._deezer_appliquer(ctx, cas)
    # Le geste du panneau mémorise le refus sans origine : on le réinscrit
    # comme refus d'une RÈGLE, distinct d'un refus humain.
    from src.utils.corrections_fiches import memoriser_deezer_refuse, oublier_deezer_refuse

    oublier_deezer_refuse(track, int(did))
    memoriser_deezer_refuse(track, int(did), origine=f"{PREFIXE_REGLE}{cas.detecteur}")
    return compte_rendu, {
        "type": "delie_deezer",
        "deezer_id": int(did),
        "avait_l_id": track.deezer_id is not None and int(track.deezer_id) == int(did),
        "observations": retirees,
        "ecart": cas.preuves.get("ecart"),
    }


def _partager_compteur(dm, track, cas: Cas) -> tuple[str, dict]:
    """Le compteur Spotify de la fiche compte sur une autre (règle 2a) : son
    refus, lu par le verdict des streams ; l'ID et les observations restent."""
    from src.utils.corrections_fiches import memoriser_compteur_refuse

    sid = cas.preuves.get("spotify_id")
    if not sid or track.spotify_id != sid:
        raise LookupError("la fiche ne porte plus cet ID Spotify")
    avant = track.streams.spotify_streams
    memoriser_compteur_refuse(
        track,
        sid,
        origine=f"{PREFIXE_REGLE}{cas.detecteur}",
        porteuse=cas.preuves.get("autre_titre"),
    )
    if not dm.recalculer_streams(track.id):
        raise LookupError("recalcul des streams impossible")
    track.streams.spotify_streams = None
    return (
        f"compteur Spotify de « {track.title} » ({avant or 0:,}) compté sur l'autre fiche",
        {"type": "compteur_spotify", "spotify_id": sid},
    )


def _recompter(dm, track, cas: Cas) -> tuple[str, dict]:
    """Spotify a séparé deux compteurs (`compteur_separe`) : le refus de la règle
    2a tombe ; rétablir le repose."""
    from src.utils.corrections_fiches import oublier_compteur_refuse

    sid = cas.preuves.get("spotify_id")
    if not sid or track.spotify_id != sid:
        raise LookupError("la fiche ne porte plus cet ID Spotify")
    if not oublier_compteur_refuse(track, sid):
        raise LookupError("le compteur n'est plus compté ailleurs")
    if not dm.recalculer_streams(track.id):
        raise LookupError("recalcul des streams impossible")
    return (
        f"« {track.title} » compte de nouveau son compteur Spotify (séparé de l'autre fiche)",
        {
            "type": "compteur_separe",
            "spotify_id": sid,
            "porteuse": cas.preuves.get("autre_titre"),
        },
    )


def _retirer_identite_derivee(dm, track, cas: Cas) -> tuple[str, dict]:
    """L'ISRC et / ou l'ID Apple de l'autre page partent (`identite_derivee`),
    avec ce qui a été lu par eux (mesures ReccoBeats par l'ISRC, durée Apple) ;
    les observations sont lues AVANT, de quoi rétablir. Les deux se REFUSENT :
    l'ISRC seulement retiré revenait au run suivant (« Same Damn Time (Jeezy
    Remix) », 6 fois en décembre)."""
    from src.utils.corrections_fiches import memoriser_apple_refuse, memoriser_isrc_refuse

    isrc, apple = cas.preuves.get("isrc"), cas.preuves.get("apple_music_id")
    if isrc and (track.isrc or "").upper() != isrc:
        isrc = None
    if apple and str(track.apple_music_id or "") != apple:
        apple = None
    # Les éditions à l'ISRC de l'autre page lui sont RENDUES (`deplacer_edition`).
    autre = cas.preuves.get("autre")
    labels = {e["label"] for e in dm.get_track_editions(track.id)}
    editions = [lab for lab in cas.preuves.get("editions") or () if lab in labels]
    if not isrc and not apple and not editions:
        raise LookupError("la fiche ne porte plus cet ISRC, cet ID Apple ni ces éditions")
    # `clear_track_isrc` emporte les observations `isrc` et les mesures
    # ReccoBeats lues par l'ISRC ; `clear_track_apple_music_id` la durée Apple.
    sources = ({"apple_music"} if apple else set()) | ({"reccobeats"} if isrc else set())
    retirees = [
        {
            "track_id": track.id,
            "field": o.field,
            "source": o.source,
            "value": o.value,
            "confidence": o.confidence,
            "seen_at": str(o.seen_at) if o.seen_at else None,
        }
        for o in dm.get_artist_observations(track.artist.id).get(track.id, [])
        if o.source in sources or (isrc and o.field == "isrc")
    ]
    retraits = []
    if isrc:
        dm.clear_track_isrc(track.id)
        memoriser_isrc_refuse(track, isrc, origine=f"{PREFIXE_REGLE}{cas.detecteur}")
        retraits.append(f"ISRC {isrc}")
    if apple:
        dm.clear_track_apple_music_id(track.id)
        memoriser_apple_refuse(track, apple, origine=f"{PREFIXE_REGLE}{cas.detecteur}")
        retraits.append(f"ID Apple {apple}")
    deplacees = [lab for lab in editions if dm.deplacer_edition(track.id, lab, autre)]
    retraits += [f"édition « {lab} »" for lab in deplacees]
    if not retraits:
        raise LookupError("édition déjà notée sur l'autre fiche : rien ne bouge")
    return (
        f"{' et '.join(retraits)} retiré(s) de « {track.title} » — {cas.motif}",
        {
            "type": "identite_derivee",
            "isrc": isrc,
            "apple_music_id": apple,
            "observations": retirees,
            "editions": deplacees,
            "autre": autre,
        },
    )


#: Motif d'une page « Non-Music » désactivée (celui des désactivations à la main).
MOTIF_NON_MUSIQUE = "non_musique"


def _desactiver_non_musique(dm, track, cas: Cas, *, artiste) -> tuple[str, dict]:
    """Page « Non-Music » jamais sortie (sketch, page sans texte) : désactivée,
    motif `non_musique`, origine de règle — réversible."""
    from src.utils.disabled_tracks_manager import DisabledTracksManager

    DisabledTracksManager().desactiver(
        artiste.name, [track.id], MOTIF_NON_MUSIQUE, f"{PREFIXE_REGLE}{cas.detecteur}"
    )
    return f"« {track.title} » désactivée", {"type": "page_desactivee", "track_id": track.id}


def _supprimer_non_musique(dm, track, cas: Cas, *, artiste) -> tuple[str, dict]:
    """Page « Non-Music » qui est un TEXTE (entretien, article, liste, sample) :
    supprimée et notée supprimée, comme dans l'IHM — la discographie ne la
    recrée pas. Rétablir l'ôte de la liste : la discographie suivante la
    recrée depuis Genius."""
    from src.utils.deleted_tracks_manager import DeletedTracksManager

    if not track.genius_id:
        raise LookupError("page sans ID Genius : rien ne la ferait revenir")
    DeletedTracksManager().add_deleted(artiste.name, track.genius_id, track.title)
    dm.delete_track(track.id)
    return f"« {track.title} » supprimée (texte, pas un morceau)", {
        "type": "page_supprimee",
        "genius_id": track.genius_id,
        "titre": track.title,
    }


#: Correcteurs des RÈGLES, par action de la politique.
_CORRECTEURS_DE_REGLE = {
    "desactiver_non_musique": _desactiver_non_musique,
    "supprimer_non_musique": _supprimer_non_musique,
    "retirer_identite_derivee": _retirer_identite_derivee,
    "retirer_lrc": _corriger_lrc,
    "confirmer_lien": _confirmer_lien,
    "confirmer_formation": _confirmer_formation,
    "confirmer_formation_genius": _confirmer_formation_genius,
    "taire_lien": _statut_de_regle("info"),
    "refuser_lien": _statut_de_regle("refused"),
    "kworb_tiers": _kworb_tiers,
    "kworb_version": _kworb_version,
    "kworb_sommer": _kworb_sommer,
    "retirer_video_partagee": _retirer_video_partagee,
    # Même geste pour UNE fiche : `track_ids` = [la fiche], refus de règle.
    "retirer_video_recherche": _retirer_video_partagee,
    "delier_deezer": _delier_deezer,
    "deezer_appliquer": _deezer_appliquer,
    "deezer_rattacher_isrc": _deezer_rattacher_isrc,
    "deezer_rattacher_fiche": _deezer_rattacher_fiche,
    "deezer_rattacher_edition": _deezer_rattacher_edition,
    "deezer_rattacher_generique": _deezer_rattacher_generique,
    "deezer_rattacher_version": _deezer_rattacher_version,
    "deezer_rattacher_prise": _deezer_rattacher_prise,
    "deezer_edition": _deezer_edition,
    "retirer_songbpm": _corriger_songbpm,
    "retirer_champs_songbpm": _corriger_champs_songbpm,
    "retirer_getsongbpm": _corriger_getsongbpm,
    "retirer_spotify": _corriger_spotify,
    "partager_compteur": _partager_compteur,
    "recompter": _recompter,
    "poser_id": _poser_id,
    "refuser_id": _refuser_id,
}

_CORRECTEURS = {
    "lrc_autre_fiche": ("retirer_lrc", _corriger_lrc),
    "lrc_original": ("retirer_lrc", _corriger_lrc),
    "coupe_catalogue": ("noter_coupe", _corriger_coupe),
    "certif_autre_titre": ("retirer_certif", _corriger_certif),
    "songbpm_original": ("retirer_songbpm", _corriger_songbpm),
}


def a_corriger(dm, artiste, revue, ctx, tracks) -> list[tuple]:
    """Ce que le correcteur ferait des cas de `revue` (l'analyse de `artiste`
    sous `ctx`) : `(cas, None)` pour un détecteur formel (`cas_surs`), `(cas,
    arbitrage)` pour une règle branchée, hors cas rendus à l'humain. Le point
    unique lu par `corriger` et par l'audit (`audit.a_trancher`), qui range ces
    cas « à faire par un run » : ce n'est pas une décision humaine
    (2026-11-10)."""
    a_faire = [(c, None) for c in cas_surs(revue)]
    if (
        REGLES_BRANCHEES
        or REGLES_ID_PROPOSE_BRANCHEES
        or REGLES_DEEZER_BRANCHEES
        or REGLES_LIENS_DEEZER_BRANCHEES
        or REGLES_ID_PARTAGE_BRANCHEES
        or REGLES_ETENDUES_BRANCHEES
        or REGLES_CATALOGUE_BRANCHEES
        or REGLES_COMPTEUR_BRANCHEES
        or REGLES_VIDEO_BRANCHEES
        or REGLES_TEMOIN_BRANCHEES
        or REGLES_HORS_DISQUE_BRANCHEES
        or REGLES_CREDITS_API_BRANCHEES
    ):
        rendus = _rendus_a_l_humain(dm, artiste.id)
        a_faire += [
            (c, a)
            for c, a in cas_par_regle(
                revue,
                tracks,
                ctx,
                durees=REGLES_BRANCHEES,
                id_propose=REGLES_ID_PROPOSE_BRANCHEES,
                deezer=contexte_deezer(dm, artiste) if REGLES_DEEZER_BRANCHEES else None,
                membres=membres_de(dm, artiste) if REGLES_DEEZER_BRANCHEES else frozenset(),
                liens_deezer=REGLES_LIENS_DEEZER_BRANCHEES,
                id_partage=REGLES_ID_PARTAGE_BRANCHEES,
                etendues=REGLES_ETENDUES_BRANCHEES,
                catalogue=REGLES_CATALOGUE_BRANCHEES,
                compteur=REGLES_COMPTEUR_BRANCHEES,
                video=REGLES_VIDEO_BRANCHEES,
                temoin=REGLES_TEMOIN_BRANCHEES,
                hors_disque=REGLES_HORS_DISQUE_BRANCHEES,
                credits_api=REGLES_CREDITS_API_BRANCHEES,
            )
            if (c.detecteur, c.cle) not in rendus
        ]
    return a_faire


def _titre_cree(cas: Cas, arbitrage) -> str | None:
    """Le titre normalisé de la fiche qu'une correction CRÉE (piste Deezer
    « absente » ou version), sinon None."""
    from src.utils.title_matching import normalize_title

    if arbitrage is None or arbitrage.action != "deezer_appliquer":
        return None
    if cas.detecteur == "deezer_link_candidate":
        return None  # un rattachement, pas une création
    piste = ((cas.preuves or {}).get("ecart") or {}).get("piste") or {}
    return normalize_title(piste.get("title") or cas.morceau) or None


#: Les gestes dont l'annulation se fait par la photo (`photo_fiches`) : rejouer
#: chaque écrivain à l'envers en oubliait (B5, 2026-12-22). Les autres sont exacts.
_PAR_PHOTO = frozenset(
    {
        "spotify",
        "videos",
        "delie_deezer",
        "identite_derivee",
        "compteur_spotify",
        "compteur_separe",
    }
)


def _avec_photo(dm, track, cas: Cas, geste) -> tuple[str, dict]:
    """Fait `geste` et joint à son annulation la différence qu'il a laissée sur
    la fiche, celles que le cas nomme et leurs sœurs."""
    preuves = cas.preuves or {}
    nommees = [preuves.get("autre"), preuves.get("garder"), *(preuves.get("track_ids") or ())]
    vises = {cas.track_id, *(t for t in nommees if isinstance(t, int))} - {None}
    ids, avant = dm.photographier_fiches(vises) if vises else ([], {})
    compte_rendu, annulation = geste(dm, track, cas)
    if ids and annulation.get("type") in _PAR_PHOTO:
        _, apres = dm.photographier_fiches(vises, ids)
        annulation = {**annulation, "photo": photo_fiches.difference(avant, apres)}
    return compte_rendu, annulation


@etape_de_flux(
    "Corrections automatiques",
    verdict=lambda r: (not r.echecs, f"{len(r.echecs)} échec(s)"),
)
def corriger(dm, artiste, seulement: frozenset[str] | None = None) -> BilanCorrections:
    """Applique toutes les corrections à preuve formelle de l'artiste (sa
    discographie chargée) et les consigne. Idempotent : une correction faite
    ne se représente plus (la donnée est partie, la mémoire la garde partie).
    `seulement` : ces détecteurs et eux seuls (rattrapage d'une règle)."""
    bilan = BilanCorrections()
    tracks = {t.id: t for t in artiste.tracks or []}
    deja: set[tuple[str, str]] = set()
    for _ in range(_PASSES_MAX):
        ctx = charger_contexte(dm, artiste)
        revue = analyser(dm, artiste, ctx)
        a_faire = a_corriger(dm, artiste, revue, ctx, tracks)
        nouveaux = [
            (c, a)
            for c, a in a_faire
            if (c.detecteur, c.cle) not in deja and (seulement is None or c.detecteur in seulement)
        ]
        if not nouveaux:
            break
        cree = False
        crees: set[str] = set()
        for cas, arbitrage in nouveaux:
            cle_creation = _titre_cree(cas, arbitrage)
            if cle_creation is not None:
                if cle_creation in crees:
                    # La même version sur un autre disque (« Police (Live au
                    # Zénith de Paris 1998) » sur *Live* et *L'intégrale*) :
                    # jugée à la passe suivante, qui voit la fiche créée.
                    continue
                crees.add(cle_creation)
            deja.add((cas.detecteur, cas.cle))
            track = tracks.get(cas.track_id)
            if arbitrage is None:
                action, corriger_cas = _CORRECTEURS[cas.detecteur]
            elif arbitrage.action == "normal":
                action = f"{PREFIXE_REGLE}normal"

                def corriger_cas(_dm, _track, c):
                    return _marquer_normal(_dm, artiste.id, c)

            elif arbitrage.action == "indecidable":
                action = f"{PREFIXE_REGLE}indecidable"

                def corriger_cas(_dm, _track, c):
                    return _marquer_indecidable(_dm, artiste.id, c)

            else:
                action = f"{PREFIXE_REGLE}{arbitrage.action}"
                correcteur = _CORRECTEURS_DE_REGLE[arbitrage.action]
                if arbitrage.action in _AVEC_ARTISTE:
                    correcteur = functools.partial(correcteur, artiste=artiste)
                if arbitrage.cible_id is not None:
                    correcteur = functools.partial(correcteur, cible_id=arbitrage.cible_id)

                def corriger_cas(_dm, _track, c, f=correcteur, arb=arbitrage):
                    compte_rendu, annulation = f(_dm, _track, c)
                    return f"{compte_rendu} [{arb.raison}]", annulation

            # Un « ✓ Normal » ne touche aucune fiche : celui d'un cas qui n'en a
            # pas (version Deezer sans page, DV1) se pose aussi.
            sans_fiche = arbitrage is not None and (
                arbitrage.action in _SANS_FICHE
                or (arbitrage.action == "normal" and cas.track_id is None)
            )
            if track is None and not sans_fiche:
                bilan.echecs.append(f"{cas.morceau} : fiche introuvable")
                continue
            try:
                compte_rendu, annulation = _avec_photo(dm, track, cas, corriger_cas)
            except (LookupError, ValueError, TypeError, SQLAlchemyError) as e:
                # Un cas en échec n'arrête pas les suivants, et se lit au journal :
                # « 30 échec(s) » ne disait ni lesquels ni pourquoi (B9, 2026-12-22).
                bilan.echecs.append(f"{cas.morceau} : {e}")
                logger.warning(
                    f"À trancher — correction en échec ({cas.detecteur}, fiche {cas.track_id}, "
                    f"{action}) « {cas.morceau} » : {type(e).__name__} {e}"
                )
                continue
            dm.journaliser_correction(artiste.id, cas, action, compte_rendu, annulation)
            dm.retirer_signalement(artiste.id, cas.detecteur, cas.cle)
            bilan.appliquees.append(compte_rendu)
            logger.info(f"À trancher — correction automatique : {compte_rendu}")
            if annulation.get("type") == "fiche_deezer":
                cree = True
        if cree:
            # Une fiche créée n'est pas dans la discographie chargée : la passe
            # suivante la voit (règle C : la compilation se rattache au
            # générique que la passe vient de créer).
            artiste.tracks = dm.discographie_reunie(artiste)
            tracks = {t.id: t for t in artiste.tracks or []}
    if bilan.appliquees and artiste.id is not None:
        # Une fiche désactivée parce que sa page Genius est supprimée a pu
        # recevoir un identifiant (rattachement Deezer, ligne Kworb) : revenue.
        from src.services.pages_supprimees import reactiver_avec_identifiant
        from src.utils.disabled_tracks_manager import DisabledTracksManager

        reactiver_avec_identifiant(
            DisabledTracksManager(), artiste.name, dm.get_artist_tracks(artiste.id)
        )
    return bilan


def corriger_apres_run(dm, artiste) -> BilanCorrections:
    """Point d'accroche des runs : ne lève JAMAIS — une correction qui échoue ne
    rend pas incomplet le run qui l'a précédée.

    D'abord les portiers dont la RÈGLE a changé depuis leur passage sur
    l'artiste sont rejoués (`regles`, 2026-10-12) : une règle changée dans le
    code n'écrit rien, rien d'autre ne la ferait repartir."""
    try:
        from src.services import regles

        for compte_rendu in regles.rejouer_perimes(dm, artiste):
            logger.info(f"🔁 {compte_rendu} ({artiste.name})")
    except Exception:  # noqa: BLE001 - dernier ressort, trace complète
        logger.exception(f"Rejeu des règles changées en échec pour {artiste.name}")
    try:
        return corriger(dm, artiste)
    except Exception:  # noqa: BLE001 - dernier ressort, trace complète
        logger.exception(f"Corrections automatiques en échec pour {artiste.name}")
        return BilanCorrections(echecs=["exception (voir le log)"])


# ── Rétablir ────────────────────────────────────────────────────────────────


def preuves_de_la_correction(correction: dict) -> dict:
    """Les preuves d'un cas SANS fiche, rangées au journal (`{}` sans elles)."""
    return (correction.get("annulation") or {}).get("preuves") or {}


def rouvrir_normal_de_regle(dm, correction: dict) -> str:
    """Rouvre un « ✓ Normal » posé par une RÈGLE qui ne vaut plus (DV1 levée
    par la règle C, 2026-11-19) : le verdict part, la correction est marquée
    défaite, le signalement revient (ses preuves sont au journal) — le cas
    retourne au correcteur, qui l'arbitre selon les règles d'aujourd'hui.
    Contrairement à `retablir`, il n'est PAS rendu à l'humain."""
    if correction["action"] != f"{PREFIXE_REGLE}normal":
        raise ValueError(f"pas un « ✓ Normal » de règle : {correction['action']}")
    cle = correction["cle"]
    preuves = preuves_de_la_correction(correction)
    if not preuves:
        raise ValueError(f"preuves absentes du journal : {cle[:80]}")
    dm.annuler_verdict(correction["artist_id"], correction["detecteur"], cle)
    dm.ajouter_signalement(
        correction["artist_id"],
        correction["detecteur"],
        cle,
        track_id=correction["track_id"],
        morceau=correction["morceau"],
        motif=correction["motif"],
        preuves=preuves,
    )
    dm.marquer_correction_rouverte(correction["id"])
    return f"« {correction['morceau']} » rouvert"


def _delier_lien_deezer(dm, artiste, fiche, preuve: dict) -> str:
    """Défait le lien de la piste Deezer à `fiche` (`delier`), chez `artiste`,
    l'artiste de la fiche."""
    from src.services import ecarts_deezer

    e = ecarts_deezer.ecart_depuis(preuve, {fiche.id: fiche})
    e.nature, e.existing_track = "link_review", fiche
    notee = any(
        ed.get("deezer_id") is not None and int(ed["deezer_id"]) == int(e.piste.id)
        for ed in dm.get_track_editions(fiche.id)
    )
    compte_rendu = ecarts_deezer.delier(dm, artiste, e, oublier_la_duree=not notee)
    # Le rattachement a pu noter la page en « autre édition Deezer »
    # (`_renseigner_fiche`) : elle n'est pas plus une édition de la fiche
    # que sa parution — #8199, 2026-10-27, l'édition restait.
    retirees = ecarts_deezer.retirer_editions_de_la_page(dm, fiche.id, e.piste.id)
    if retirees:
        compte_rendu += f" — édition(s) retirée(s) : {', '.join(retirees)}"
    return compte_rendu


def _fiche_du_membre(dm, lien: dict) -> tuple[object, object]:
    """`(membre, fiche)` d'un lien posé chez un membre de la formation."""
    membre = next((a for a in dm.artistes_de_la_base() if a.id == lien["artist_id"]), None)
    fiche = next(
        (t for t in dm.get_artist_tracks(lien["artist_id"]) if t.id == lien["track_id"]), None
    )
    if membre is None or fiche is None:
        raise LookupError(f"la fiche #{lien['track_id']} du membre n'est plus en base")
    return membre, fiche


#: Entre la naissance d'une fiche et la ligne de journal de la règle qui la crée
#: (page Spotify lue, lignes des invités écrites). Plus tôt, elle existait déjà.
_DELAI_DE_CREATION = timedelta(minutes=5)


def _fiche_a_supprimer(correction: dict, tracks):
    """La fiche que CETTE correction a créée, ou None si elle n'en a créé aucune.

    Lève quand la fiche retrouvée n'est plus, ou n'a jamais été, la sienne : avant
    le 2026-12-22, l'annulation Deezer ne gardait que l'ID Deezer, et une fiche
    créée puis FUSIONNÉE dans la page Genius lui avait donné cet ID — « Rétablir »
    supprimait la page Genius (126 corrections exposées ; Kid Cudi « Make Her
    Say », 73 crédits). Dans le doute, rien n'est supprimé."""
    from src.utils.corrections_fiches import est_cible_de_fusion

    annulation = correction["annulation"]
    # Les annulations d'avant ne disent ni la page Genius de la fiche créée, ni —
    # pour Deezer — si une fiche a été créée.
    ancienne = "genius_id" not in annulation
    if "creee" in annulation:
        if not annulation["creee"]:
            return None
        fiche = next((t for t in tracks if t.id == annulation["creee"]), None)
    else:
        did = str(annulation.get("deezer_id") or "")
        fiche = next((t for t in tracks if did and str(t.deezer_id or "") == did), None)
    if fiche is None:
        raise LookupError("la fiche créée n'est plus là")
    refus = None
    if ancienne:
        ne_avec_sa_page = "page Genius accrochée" in (correction.get("compte_rendu") or "")
        page_gagnee = bool(fiche.genius_id) and not ne_avec_sa_page
        applique = correction.get("applied_at")
        if not isinstance(applique, datetime):
            applique = datetime.fromisoformat(str(applique)) if applique else None
        if (
            fiche.created_at is None
            or applique is None
            or fiche.created_at < applique - _DELAI_DE_CREATION
        ):
            refus = "elle existait avant la correction"
    else:
        page_gagnee = bool(fiche.genius_id) and fiche.genius_id != annulation["genius_id"]
    if page_gagnee:
        refus = "elle porte une page Genius que la création n'avait pas"
    elif refus is None and est_cible_de_fusion(fiche):
        refus = "une autre fiche y a été fusionnée depuis"
    if refus:
        raise LookupError(f"« {fiche.title} » (#{fiche.id}) n'est pas supprimée : {refus}")
    return fiche


def retablir(dm, artiste, correction: dict) -> str:
    """Défait une correction du journal et marque son cas « normal » (sinon la
    passe suivante la referait). Lève si la fiche n'est plus là."""
    from src.utils.corrections_fiches import (
        oublier_certif_refusee,
        oublier_id_refuse,
        oublier_lrc_refuse,
    )

    annulation = correction["annulation"]
    photo = annulation.get("photo")  # absente des corrections d'avant le 2026-12-23
    track = next((t for t in artiste.tracks or [] if t.id == correction["track_id"]), None)
    # Une piste Deezer « absente » n'avait pas de fiche : l'annulation la retrouve.
    if track is None and annulation.get("type") not in (
        "fiche_deezer",
        "lien_deezer",
        "edition_deezer",
        "lien",
        "fiche_kworb",
        "somme_kworb",
        "videos",
        # Un « ✓ Normal » ne touche aucune fiche (DV1 : version Deezer sans page).
        "verdict",
        # Désactivée, la page n'est plus chargée ; supprimée, elle n'est plus là.
        "page_desactivee",
        "page_supprimee",
    ):
        raise LookupError("la fiche n'est plus dans la discographie chargée")
    if annulation.get("type") == "lrc":
        lrc = annulation["lrc"]
        oublier_lrc_refuse(track, lrc)
        dm.restaurer_observations(annulation.get("observations") or [])
        # Même arbitrage que partout : la colonne suit les observations.
        for tid in {o["track_id"] for o in annulation.get("observations") or []} | {track.id}:
            dm.reverifier_lrc(tid)
        track.lyrics.synced = lrc
        compte_rendu = f"LRC rétabli sur « {track.title} »"
    elif annulation.get("type") == "coupe":
        dm.retirer_duree_manuelle(track.id)
        dm.retirer_edition(track.id, annulation["label"])
        compte_rendu = f"Coupe de catalogue rétablie sur « {track.title} »"
    elif annulation.get("type") == "certif":
        entree = annulation["entree"]
        oublier_certif_refusee(track, entree)
        track.certs.entries = [*track.certs.entries, entree]
        dm.record_certifications(track.id, track.certs.entries, track.certs.album_entries)
        compte_rendu = (
            f"{entree.get('body')} {entree.get('certification')} rétablie sur « {track.title} »"
        )
    elif annulation.get("type") == "observations":
        from src.utils.corrections_fiches import (
            oublier_page_getsongbpm_refusee,
            oublier_page_songbpm_refusee,
            pages_des_observations,
            pages_getsongbpm_des_observations,
        )

        # Mesures SongBPM rétablies : leur page n'est plus refusée.
        for page in pages_des_observations(annulation.get("observations")):
            oublier_page_songbpm_refusee(track, page)
        for page in pages_getsongbpm_des_observations(annulation.get("observations")):
            oublier_page_getsongbpm_refusee(track, page)
        if annulation.get("mesure_songbpm"):
            from src.utils.corrections_fiches import oublier_mesure_songbpm_refusee

            oublier_mesure_songbpm_refusee(track, annulation["mesure_songbpm"])
        n = dm.restaurer_observations(annulation.get("observations") or [])
        compte_rendu = f"{n} mesure(s) rétablie(s) sur « {track.title} »"
    elif annulation.get("type") == "spotify":
        sid = annulation["spotify_id"]
        oublier_id_refuse(track, sid)
        if photo is not None:
            dm.reposer_photo(photo)
        else:
            dm.update_track_spotify_id(track.id, sid, source="retabli")
            dm.restaurer_observations(annulation.get("observations") or [])
        compte_rendu = f"ID Spotify {sid} rétabli sur « {track.title} »"
    elif annulation.get("type") == "identite_derivee":
        if annulation.get("isrc"):
            from src.utils.corrections_fiches import oublier_isrc_refuse

            oublier_isrc_refuse(track, annulation["isrc"])
            if photo is None:
                dm.fill_track_identities(track.id, isrc=annulation["isrc"])
        if annulation.get("apple_music_id"):
            from src.utils.corrections_fiches import oublier_apple_refuse

            oublier_apple_refuse(track, annulation["apple_music_id"])
            if photo is None:
                dm.record_apple_music(track.id, annulation["apple_music_id"])
        if photo is not None:
            dm.reposer_photo(photo)
        else:
            dm.restaurer_observations(annulation.get("observations") or [])
            for label in annulation.get("editions") or ():
                dm.deplacer_edition(annulation["autre"], label, track.id)
        compte_rendu = f"ISRC / ID Apple / éditions rétablis sur « {track.title} »"
    elif annulation.get("type") == "pose_spotify":
        from src.utils.spotify_audit import rejeter_spotify_id

        rejeter_spotify_id(dm, track, annulation["spotify_id"])
        compte_rendu = f"ID Spotify {annulation['spotify_id']} retiré de « {track.title} »"
    elif annulation.get("type") == "compteur_spotify":
        from src.utils.corrections_fiches import oublier_compteur_refuse

        oublier_compteur_refuse(track, annulation["spotify_id"])
        if photo is not None:
            dm.reposer_photo(photo)
        dm.recalculer_streams(track.id)
        compte_rendu = f"compteur Spotify de nouveau compté sur « {track.title} »"
    elif annulation.get("type") == "compteur_separe":
        from src.utils.corrections_fiches import memoriser_compteur_refuse

        memoriser_compteur_refuse(
            track,
            annulation["spotify_id"],
            origine=f"{PREFIXE_REGLE}compteur_partage",
            porteuse=annulation.get("porteuse"),
        )
        if photo is not None:
            dm.reposer_photo(photo)
        dm.recalculer_streams(track.id)
        compte_rendu = f"compteur Spotify de « {track.title} » compté de nouveau sur l'autre fiche"
    elif annulation.get("type") == "refus_spotify":
        oublier_id_refuse(track, annulation["spotify_id"])
        compte_rendu = f"refus de l'ID {annulation['spotify_id']} levé pour « {track.title} »"
    elif annulation.get("type") == "fiche_deezer":
        creee = _fiche_a_supprimer(correction, dm.get_artist_tracks(artiste.id))
        if creee is None:
            compte_rendu = (
                f"« {correction['morceau']} » : la règle n'avait créé aucune fiche, "
                "rien n'est supprimé"
            )
        else:
            from src.services.lignes_tiers import retirer_lignes_donnees

            retirer_lignes_donnees(dm, creee, artiste)
            dm.delete_track(creee.id)
            compte_rendu = f"fiche « {creee.title} » (créée par règle) supprimée"
    elif annulation.get("type") == "lien_deezer" and annulation.get("membres"):
        compte_rendu = " ; ".join(
            _delier_lien_deezer(dm, *_fiche_du_membre(dm, m), annulation["ecart"])
            for m in annulation["membres"]
        )
    elif annulation.get("type") == "lien_deezer":
        fiche = next((t for t in artiste.tracks or [] if t.id == annulation.get("track_id")), None)
        if fiche is None:
            raise LookupError("la fiche rattachée n'est plus dans la discographie")
        compte_rendu = _delier_lien_deezer(dm, artiste, fiche, annulation["ecart"])
    elif annulation.get("type") == "edition_deezer":
        if not dm.retirer_edition(annulation["track_id"], annulation["label"]):
            raise LookupError(f"édition « {annulation['label']} » introuvable")
        compte_rendu = f"édition « {annulation['label']} » retirée"
    elif annulation.get("type") == "delie_deezer":
        from src.utils.corrections_fiches import oublier_deezer_refuse

        did = annulation["deezer_id"]
        oublier_deezer_refuse(track, did)
        if photo is not None:
            dm.reposer_photo(photo)
        elif annulation.get("ecart"):
            # La parution revient (`creer_lignes`, nature « link ») : elle
            # renseigne aussi la fiche (ID, ISRC, durée) comme au premier lien.
            from src.services import ecarts_deezer

            e = ecarts_deezer.ecart_depuis(annulation["ecart"], {track.id: track})
            e.nature, e.existing_track, e.matched_by = "link", track, "retabli"
            ecarts_deezer.creer_lignes(dm, artiste, [e])
        elif annulation.get("avait_l_id"):
            dm.fill_track_identities(track.id, deezer_id=did)
        if photo is None:
            dm.restaurer_observations(annulation.get("observations") or [])
        compte_rendu = f"lien Deezer {did} rétabli sur « {track.title} »"
    elif annulation.get("type") == "fiche_kworb":
        from src.services import revue_actions

        creee = _fiche_a_supprimer(correction, dm.get_artist_tracks(artiste.id))
        if creee is not None:
            dm.delete_track(creee.id)
        revue_actions._kworb_links().oublier_decision(artiste.name, annulation["kworb_title"])
        compte_rendu = (
            f"« {annulation['kworb_title']} » : "
            + ("fiche retirée" if creee is not None else "aucune fiche n'avait été créée")
            + ", proposition rendue"
        )
    elif annulation.get("type") == "somme_kworb":
        from src.services import revue_actions
        from src.utils.spotify_audit import rejeter_spotify_id

        fiche = next(
            (t for t in dm.discographie_reunie(artiste) if t.id == annulation["track_id"]),
            None,
        )
        if fiche is None:
            raise LookupError("la fiche sommée n'est plus là")
        if annulation.get("spotify_id"):
            rejeter_spotify_id(dm, fiche, annulation["spotify_id"])
        dm.forget_spotify_streams_observation(fiche.id, "kworb")
        dm.restaurer_observations(annulation.get("observations") or [])
        revue_actions._kworb_links().oublier_decision(artiste.name, annulation["kworb_title"])
        compte_rendu = f"« {annulation['kworb_title']} » : ligne retirée de « {fiche.title} »"
    elif annulation.get("type") == "lien":
        if not dm.set_relation_status(
            artiste.id,
            annulation["nom"],
            annulation["kind"],
            "proposed",
            effacer_nature=bool(annulation.get("nature_posee")),
            # Écriture de règle : une nature choisie à la main entre-temps reste.
            origine=f"{PREFIXE_REGLE}retablir",
        ):
            raise LookupError(f"lien « {annulation['nom']} » introuvable")
        if "genius_id_avant" in annulation:
            dm.poser_genius_id_formation(
                artiste.id, annulation["nom"], annulation["kind"], annulation["genius_id_avant"]
            )
        compte_rendu = f"« {annulation['nom']} » rendu « proposé »"
    elif annulation.get("type") == "videos":
        from src.models.track import TrackVideo
        from src.utils.corrections_fiches import oublier_video_refusee
        from src.utils.track_mapper import recherche_de_ligne

        vid = annulation["video_id"]
        fiches = {t.id: t for t in artiste.tracks or []}
        for tid in annulation["track_ids"]:
            if tid in fiches:
                oublier_video_refusee(fiches[tid], vid)
        if photo is not None:
            dm.reposer_photo(photo)
            # Le reste rejoue les annulations d'avant la photo (2026-12-23).
            annulation = {**annulation, "liens": [], "observations": [], "principaux": []}
        for lien in annulation.get("liens") or []:
            dm.record_track_videos(
                lien["track_id"],
                [
                    TrackVideo(
                        video_id=lien["video_id"],
                        url=lien["url"],
                        kind=lien["kind"],
                        source=lien["source"],
                        views=lien["views"],
                        title=lien["title"],
                        recherche=recherche_de_ligne(lien["recherche"]),
                        # Absente des annulations d'avant e62.
                        duration=lien.get("duration"),
                        # Absentes des annulations d'avant e63.
                        channel=lien.get("channel"),
                        channel_id=lien.get("channel_id"),
                    )
                ],
            )
        dm.restaurer_observations(annulation.get("observations") or [])
        for p in annulation.get("principaux") or []:
            dm.update_track_youtube_url(p["track_id"], p["url"], p["source"])
        compte_rendu = f"vidéo {vid} rétablie sur {len(annulation['track_ids'])} fiche(s)"
    elif annulation.get("type") == "verdict":
        # Défaire le « ✓ Normal » d'une règle, c'est RENDRE le cas à l'humain :
        # le verdict part, rien ne le remplace, et la règle ne le reprend plus
        # (`_rendus_a_l_humain` lit le journal des corrections rétablies).
        dm.annuler_verdict(artiste.id, correction["detecteur"], correction["cle"])
        dm.marquer_correction_retablie(correction["id"])
        compte_rendu = f"« {correction['morceau']} » rendu à l'humain (règle défaite)"
        logger.info(f"À trancher — {compte_rendu}")
        return compte_rendu
    elif annulation.get("type") == "page_desactivee":
        from src.utils.disabled_tracks_manager import DisabledTracksManager

        DisabledTracksManager().reactiver(artiste.name, [annulation["track_id"]])
        compte_rendu = f"« {correction['morceau']} » réactivée"
    elif annulation.get("type") == "page_supprimee":
        from src.utils.deleted_tracks_manager import DeletedTracksManager

        DeletedTracksManager().remove_deleted(artiste.name, annulation["genius_id"])
        compte_rendu = (
            f"« {annulation['titre']} » n'est plus notée supprimée : "
            "la prochaine discographie la recrée"
        )
    else:
        raise ValueError(f"correction de type inconnu : {annulation.get('type')!r}")
    dm.marquer_correction_retablie(correction["id"])
    dm.trancher_cas(
        artiste.id,
        correction["detecteur"],
        correction["cle"],
        morceau=correction["morceau"],
        motif=correction["motif"],
        note="correction automatique rétablie",
    )
    logger.info(f"À trancher — {compte_rendu}")
    return compte_rendu
