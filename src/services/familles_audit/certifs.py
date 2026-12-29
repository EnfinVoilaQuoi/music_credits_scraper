"""Certifications : posées à tort, ou reliées à aucune fiche."""

from __future__ import annotations

import collections
import json
from types import SimpleNamespace

from src.services.familles_audit.modele import ERREUR, Cas, _credit_de_la_fiche, _lib, _par_artiste
from src.services.panneau.modele import INFORMATION
from src.utils.cert_titres import certif_du_morceau, remix_d_un_autre
from src.utils.duree_youtube import segment_de_dj_mix
from src.utils.version_descriptors import (
    meme_socle,
    meme_titre_normalise,
    porte_une_version,
    titre_plus_long,
    titres_equivalents,
)


def certifs(pistes, noms_de=None) -> list[Cas]:
    """`noms_de(piste)` : les noms de l'artiste, alias compris, comme à la pose ; son
    seul nom sinon (« NAS / N.T.M. » ne nommait pas « Suprême NTM », 2026-12-29)."""
    from src.utils.cert_titres import cle
    from src.utils.certification_enricher import (
        certif_du_generique,
        cle_du_credit,
        credite_l_invite,
        credits_du_remix,
        titre_nu_du_remix_de_l_invite,
    )

    noms_de = noms_de or (lambda t: (t["artiste"],))

    def du_remix_de_l_invite(t, titre, credit) -> bool:
        """La pose donne au remix la certif au titre nu qui nomme son invité (décision
        utilisateur 2026-12-25) : le même juge, sur la discographie de l'artiste."""
        if not credite_l_invite(credit, t["primary_artist_name"], noms_de(t)):
            return False
        siennes = {u["id"]: _forme(u) for u in pistes if u["artist_id"] == t["artist_id"]}
        nu = titre_nu_du_remix_de_l_invite(siennes[t["id"]], siennes.values())
        return nu is not None and cle(nu) == cle(titre)

    cas = []
    for t in pistes:
        if not t["certifications"] or t["certifications"] in ("[]", ""):
            continue
        version = porte_une_version(t["title"])
        portees = json.loads(t["certifications"])
        cas += _en_double(t, portees)
        for e in portees:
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
                if du_remix_de_l_invite(t, ct, e.get("artist_name")):
                    continue
                # « GOOSEBUMPS » au crédit exact de « GOOSEBUMPS (REMIX) » (2026-12-25).
                if cle_du_credit(e.get("artist_name")) in credits_du_remix(t["title"], portees):
                    continue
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


def _en_double(t, portees) -> list[Cas]:
    """Le même événement deux fois : même organisme, titre, crédit, palier et date."""
    champs = ("body", "title", "artist_name", "certification", "certification_date")
    vus = collections.Counter(tuple(e.get(k) for k in champs) for e in portees if not e.get("echo"))
    return [
        Cas("certif_en_double", t["artiste"], [t["id"]], f"{_lib(t)} ← {cle[0]} «{cle[1]}» ×{n}")
        for cle, n in vus.items()
        if n > 1
    ]


def _forme(t) -> SimpleNamespace:
    """Ce que les juges de la pose lisent d'une fiche."""
    return SimpleNamespace(
        title=t["title"],
        album=t["album"],
        is_featuring=t["is_featuring"],
        primary_artist_name=t["primary_artist_name"],
    )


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
    from src.utils.certification_enricher import (
        certif_du_generique,
        d_un_autre_enregistrement,
        interpretes_en_tete,
    )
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

    def credite(t) -> SimpleNamespace:
        noms = c.execute("SELECT name FROM credits WHERE track_id = ?", (t["id"],))
        return SimpleNamespace(
            release_date=t["release_date"],
            primary_artist_name=t["primary_artist_name"],
            credits=[SimpleNamespace(name=r["name"]) for r in noms],
        )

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
                    # Un extrait de DJ mix n'est jamais le morceau certifié.
                    and not segment_de_dj_mix(t["title"], t["album"])
                    and _credit_de_la_fiche(t, certs, cles_noms, normalize_text)
                    and not all(
                        remix_d_un_autre(t["title"], e["title"], e["artist_name"]) for e in certs
                    )
                ]
            # La pose les refuse à un autre enregistrement (« TRAVIS SCOTT & HVME »,
            # 2020, sur le « goosebumps » de 2016) : même juge ici.
            fiches = [
                t
                for t in fiches
                if album or not all(d_un_autre_enregistrement(e, credite(t), noms) for e in certs)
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
