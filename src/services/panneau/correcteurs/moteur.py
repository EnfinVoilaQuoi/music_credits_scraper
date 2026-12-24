"""Le correcteur : quels cas une règle tranche, et la boucle qui les corrige."""

from __future__ import annotations

import functools
from dataclasses import dataclass, field

from sqlalchemy.exc import SQLAlchemyError

from src.services.panneau.correcteurs.certifs import _corriger_certif
from src.services.panneau.correcteurs.commun import (
    PREFIXE_REGLE,
    _marquer_indecidable,
    _marquer_normal,
    _rendus_a_l_humain,
)
from src.services.panneau.correcteurs.deezer import (
    _deezer_appliquer,
    _deezer_edition,
    _deezer_rattacher_edition,
    _deezer_rattacher_fiche,
    _deezer_rattacher_generique,
    _deezer_rattacher_isrc,
    _deezer_rattacher_prise,
    _deezer_rattacher_version,
    _delier_deezer,
)
from src.services.panneau.correcteurs.kworb import _kworb_sommer, _kworb_tiers, _kworb_version
from src.services.panneau.correcteurs.liens import (
    _confirmer_formation,
    _confirmer_formation_genius,
    _confirmer_lien,
    _statut_de_regle,
)
from src.services.panneau.correcteurs.lrc import _corriger_lrc
from src.services.panneau.correcteurs.mesures import (
    _corriger_champs_songbpm,
    _corriger_getsongbpm,
    _corriger_songbpm,
)
from src.services.panneau.correcteurs.pages import _desactiver_non_musique, _supprimer_non_musique
from src.services.panneau.correcteurs.spotify import (
    _corriger_spotify,
    _partager_compteur,
    _poser_id,
    _recompter,
    _refuser_id,
    _retirer_identite_derivee,
)
from src.services.panneau.correcteurs.videos import _corriger_coupe, _retirer_video_partagee
from src.services.panneau.detecteurs.analyse import Revue, analyser, charger_contexte
from src.services.panneau.detecteurs.table import CODES_FORMELS, INFORMATIONS_ARBITRABLES
from src.services.panneau.modele import DECISION, Cas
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


#: Coupe-circuit : les familles de `politiques_revue.REGLES` qui ne jugent plus
#: (leurs cas reviennent à l'humain). Aucune : chacune a été simulée puis validée.
FAMILLES_COUPEES: frozenset[str] = frozenset()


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
    deezer: tuple | None = None,
    membres: frozenset = frozenset(),
) -> list[tuple[Cas, object]]:
    """`[(cas, arbitrage)]` que tranche une règle (décisions seules), famille par
    famille dans l'ordre de `politiques_revue.REGLES` : la première qui se
    prononce l'emporte. `deezer` (`contexte_deezer`) : sans lui, la famille des
    écarts Deezer ne juge pas.

    Contrôlé à la SORTIE : un arbitrage absent de la table de sa famille n'est
    pas appliqué. Quinze `return` de `arbitrage_deezer` la contournaient, et
    quatre règles tournaient sans y être (B6, revue du 2026-12-22)."""
    from src.services import politiques_revue as pol

    juges = {
        "durees": pol.arbitrage_valide,
        "id_propose": pol.arbitrage_id_propose,
        "liens_deezer": pol.arbitrage_liens_deezer,
        "id_partage": pol.arbitrage_id_partage,
        "etendues": pol.arbitrage_etendu,
        "catalogue": pol.arbitrage_catalogue,
        "compteur": pol.arbitrage_compteur,
        "video": pol.arbitrage_video_hors_colonne,
        "temoin": pol.arbitrage_temoin_hors_colonne,
        "hors_disque": pol.arbitrage_hors_disque,
        "credits_api": pol.arbitrage_credits_api,
    }
    if deezer is not None:
        juges["deezer"] = lambda c, t, x: pol.arbitrage_deezer(c, t, x, *deezer, membres=membres)
    familles = [
        (nom, juges[nom], regles)
        for nom, regles in pol.REGLES.items()
        if nom not in FAMILLES_COUPEES and (nom != "deezer" or deezer is not None)
    ]
    sortie = []
    for c in revue.actifs:
        if c.detecteur in CODES_FORMELS:
            continue
        if c.nature != DECISION and c.detecteur not in INFORMATIONS_ARBITRABLES:
            continue
        for nom, juger, regles in familles:
            arbitrage = juger(c, tracks.get(c.track_id), ctx)
            if arbitrage is None:
                continue
            if arbitrage is pol.A_L_HUMAIN:
                break
            if (c.detecteur, arbitrage.action) in regles:
                sortie.append((c, arbitrage))
            else:
                logger.warning(
                    f"À trancher — règle hors table, non appliquée : {nom}, "
                    f"{c.detecteur} → {arbitrage.action} (« {c.morceau} »)"
                )
            break
    return sortie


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
    rendus = _rendus_a_l_humain(dm, artiste.id)
    avec_deezer = "deezer" not in FAMILLES_COUPEES
    return [(c, None) for c in cas_surs(revue)] + [
        (c, a)
        for c, a in cas_par_regle(
            revue,
            tracks,
            ctx,
            deezer=contexte_deezer(dm, artiste) if avec_deezer else None,
            membres=membres_de(dm, artiste) if avec_deezer else frozenset(),
        )
        if (c.detecteur, c.cle) not in rendus
    ]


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
            if arbitrage is not None and arbitrage.regle:
                annulation = {**annulation, "regle": arbitrage.regle}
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
