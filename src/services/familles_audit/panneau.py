"""Les cas du panneau « À trancher » dans l'audit, et un cas par enregistrement."""

from __future__ import annotations

import collections
from dataclasses import asdict

from src.services.familles_audit.modele import ERREUR, INDECIDABLE, NATURES_DU_CRITERE, Cas
from src.services.familles_audit.table import FAMILLES, INVARIANTS
from src.services.panneau.modele import INFORMATION, RUN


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
