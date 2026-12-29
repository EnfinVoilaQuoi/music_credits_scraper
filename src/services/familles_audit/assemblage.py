"""`auditer` : dérouler les familles ; comparer deux audits ; les afficher."""

from __future__ import annotations

import collections
from contextlib import closing
from datetime import datetime
from pathlib import Path

from src.services.familles_audit.angles_morts import (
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
from src.services.familles_audit.durees import _ligne_de_couverture, couverture_des_durees, durees
from src.services.familles_audit.heritages import echecs, heritage_sans_source
from src.services.familles_audit.identite import (
    doublons_equivalents,
    fiches_lues_par_le_panneau,
    ids_partages,
    ids_partages_entre_artistes,
    ids_spotify_principaux_desalignes,
    isrc_d_une_autre_fiche,
    juge_des_ids_spotify,
    meme_enregistrement,
)
from src.services.familles_audit.images import photos_par_defaut, pochettes_photo
from src.services.familles_audit.invariants import (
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
    Audit,
    Cas,
    _connexion,
    _par_artiste,
    _pistes,
)
from src.services.familles_audit.pages_gardees import (
    albums_d_un_autre,
    ecarts_avec_les_pages,
    mesures_reccobeats,
    parutions_remises_en_ligne,
    profils_d_un_autre,
)
from src.services.familles_audit.pages_paroles import lrc_d_un_autre, paroles_de_leur_page
from src.services.familles_audit.panneau import (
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
from src.utils.meme_enregistrement import durees_par_identifiant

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
            audit.cas += etape(
                "certifs",
                lambda: certifs(
                    pistes, lambda t: dm.noms_de_lartiste(t["artist_id"], t["artiste"])
                ),
            )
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
            audit.cas += etape("projet_sans_lien", lambda: projets_sans_lien(dm.engine, c, pistes))
            audit.cas += etape("date_d_album", lambda: dates_d_album(c, pistes))
            audit.cas += etape(
                "colonne_sans_provenance", lambda: colonnes_sans_provenance(c, pistes)
            )
            audit.cas += etape(
                "id_spotify_sans_compteur",
                lambda: ids_spotify_sans_compteur(c, pistes, pages_desactivees(pistes)),
            )
            audit.cas += etape(
                "fiche_sans_participation", lambda: fiches_sans_participation(c, pistes)
            )
            audit.cas += etape("lien_jamais_mesure", lambda: liens_jamais_mesures(c, pistes))
            audit.cas += etape(
                "video_morte_sans_preuve", lambda: videos_mortes_sans_preuve(c, pistes)
            )
            audit.cas += etape("date_ancienne", lambda: dates_anciennes(c, pistes))
            audit.cas += etape("total_sous_une_piste", lambda: totaux_sous_une_piste(c, pistes))
            audit.cas += etape("total_ytm_perime", lambda: totaux_ytm_perimes(dm.engine, pistes))
            audit.cas += etape("piste_sans_numero", lambda: pistes_sans_numero(dm.engine, pistes))
            audit.cas += etape(
                "pages_gardees",
                lambda: ecarts_avec_les_pages(c, pistes, pages_desactivees(pistes)),
            )
            audit.cas += etape(
                "date_de_remise_en_ligne", lambda: parutions_remises_en_ligne(c, pistes)
            )
            audit.cas += etape("mesures_reccobeats", lambda: mesures_reccobeats(c, pistes))
            audit.cas += etape("paroles_de_la_page", lambda: paroles_de_leur_page(pistes))
            audit.cas += etape("lrc_decale", lambda: lrc_decales(c, pistes))
            audit.cas += etape("lrc_d_un_autre", lambda: lrc_d_un_autre(pistes))
            audit.cas += etape("piste_de_la_page", lambda: pistes_mal_numerotees(dm.engine, pistes))
            audit.cas += etape("page_d_un_autre", lambda: albums_d_un_autre(c, pistes))
            audit.cas += etape("profil_d_un_autre", lambda: profils_d_un_autre(c, pistes))
            audit.cas += etape("compteur_saute", lambda: compteurs_qui_sautent(c, pistes))
            audit.cas += etape("auditeurs_sautent", lambda: auditeurs_qui_sautent(c, pistes))
            audit.cas += etape(
                "page_jamais_lue", lambda: pages_jamais_lues(c, pistes, pages_desactivees(pistes))
            )
            audit.cas += etape("date_future_dementie", lambda: dates_futures_dementies(pistes))
            audit.cas += etape("isrc_dementi", lambda: isrc_dementis(c, pistes))
            audit.cas += etape(
                "compteur_sur_version", lambda: compteurs_chez_une_version(c, pistes)
            )
            audit.cas += etape("editions_separees", lambda: editions_separees(c, pistes))
            if not noms:
                # Tout le brut Genius (~6 s) : base entière seulement.
                audit.cas += etape("pochette_photo", lambda: pochettes_photo(c, pistes))
                if revue:
                    audit.cas += etape("correction_dementie", lambda: corrections_dementies(dm, c))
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
