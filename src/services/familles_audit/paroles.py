"""Paroles et LRC : douteux, identiques, instrumentaux, têtes de section fabriquées."""

from __future__ import annotations

import collections

from src.services.familles_audit.modele import ERREUR, INDECIDABLE, Cas, _lib
from src.services.panneau.modele import INFORMATION, RUN
from src.utils import meme_enregistrement as me
from src.utils.concordance_paroles import jugeable, paroles_de_reference, recouvrement_bigrammes
from src.utils.lyrics_sync import MEME_MINUTAGE_S, decalage, minutage_contredit
from src.utils.seuils_durees import MEME_FICHIER_S
from src.utils.version_descriptors import meme_socle, porte_une_version, titres_equivalents
from src.utils.version_heritage import est_instrumental


def lrc_decales(c, pistes) -> list[Cas]:
    """LRCLIB et YouTube Music minutent les mêmes lignes à plus de 2 s l'un de l'autre, et
    ni Deezer (sauf s'il sert le même LRC que l'un des deux) ni l'audio ne dit lequel est décalé (décision utilisateur
    2026-12-26). Un run lit le LRC de Deezer, par l'ID, s'il ne l'a pas encore demandé."""
    lrcs, audios = collections.defaultdict(dict), collections.defaultdict(dict)
    fournisseurs = collections.defaultdict(dict)
    for r in c.execute(
        "SELECT track_id, field, source, value FROM observations "
        "WHERE field IN ('lyrics_synced', 'lrc_duree_audio', 'lrc_fournisseur')"
    ):
        if r["field"] == "lyrics_synced":
            lrcs[r["track_id"]][r["source"]] = r["value"]
        elif r["field"] == "lrc_fournisseur":
            fournisseurs[r["track_id"]][r["source"]] = r["value"]
        else:
            audios[r["track_id"]][r["source"]] = float(r["value"])
    muet = {
        r[0]
        for r in c.execute(
            "SELECT track_id FROM source_track_absences WHERE source_key = 'deezer_paroles'"
        )
    }
    cas = []
    for t in pistes:
        siens = lrcs.get(t["id"], {})
        if not t["lyrics_synced"] or not {"lrclib", "ytmusic"} <= siens.keys():
            continue
        a, b, deezer = siens["lrclib"], siens["ytmusic"], siens.get("deezer_paroles")
        if not minutage_contredit(
            a, b, t["duration"], deezer, audios[t["id"]], fournisseurs[t["id"]]
        ):
            continue
        ecart, ensemble = decalage(a, b)
        texte = f"{_lib(t)} : LRCLIB et YouTube Music à {abs(ecart):.1f} s l'un de l'autre"
        if abs(ecart) <= MEME_MINUTAGE_S:
            texte = (
                f"{_lib(t)} : LRCLIB et YouTube Music d'accord sur {ensemble:.0%} des lignes "
                "seulement"
            )
        a_lire = t["deezer_id"] and not deezer and t["id"] not in muet
        cas.append(
            Cas("lrc_decale", t["artiste"], [t["id"]], texte, RUN if a_lire else INDECIDABLE)
        )
    return cas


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
                                and abs(int(t["duration"]) - int(o["duration"])) <= MEME_FICHIER_S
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
