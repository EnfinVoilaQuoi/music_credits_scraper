"""Streams et vidéos : compteurs suspects, manquants, liens jamais mesurés."""

from __future__ import annotations

import collections
from types import SimpleNamespace

from src.observability.repository import PREFIXE_VIDEO_MORTE
from src.services.familles_audit.modele import ERREUR, Cas, _lib
from src.services.panneau.modele import DECISION, INFORMATION, RUN
from src.utils import meme_enregistrement as me
from src.utils import vues_comptees
from src.utils.compteurs_partages import titres_parents
from src.utils.meme_enregistrement import durees_par_identifiant
from src.utils.title_matching import meme_album
from src.utils.track_mapper import recherche_de_ligne
from src.utils.track_repository import CHAMP_COMPTEURS_YTM, lire_compteurs_ytm, total_ytm
from src.utils.video_nommee import video_nomme
from src.utils.youtube_utils import extract_video_id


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
    vids: dict[int, dict] = collections.defaultdict(dict)
    exclues = collections.defaultdict(set)
    # Règle des vues comptées (`utils.vues_comptees`) : un lien Genius qui
    # ne nomme pas le morceau ne compte pas, sauf « ✓ Normal ». Le verdict d'une
    # ligne sœur vaut aussi (clé « g<page>|… », comme `verdicts_revue`), et
    # « indécidable » ne fait rien compter (`vues_comptees.cles_validees`).
    valides = collections.defaultdict(set)
    valides_soeurs = set()
    for r in c.execute(
        "SELECT artist_id, cle FROM revue_verdicts WHERE detecteur = ? AND verdict = 'normal'",
        (vues_comptees.DETECTEUR,),
    ):
        valides[r["artist_id"]].add(r["cle"])
        if r["cle"].startswith("g"):
            valides_soeurs.add(r["cle"])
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
                valides[t["artist_id"]] | valides_soeurs,
                recherche,
                r["duration"],
            ):
                exclues[r["track_id"]].add(r["video_id"])
            vids[r["track_id"]][r["video_id"]] = r["views"]
    # Le total attendu : LE calcul de la colonne (`track_repository.total_ytm`),
    # sur les vidéos PROPRES (`vues_comptees.videos_d_un_autre_morceau`, juge de la
    # colonne) et les compteurs sans mesure exacte du run YTM.
    porteuses = collections.defaultdict(list)
    for r in c.execute(vues_comptees.SQL_PORTEUSES.format(filtre="")):
        if r["track_id"] in ids:
            porteuses[r["track_id"]].append(r)
    partagees = {tid: vues_comptees.videos_d_un_autre_morceau(p) for tid, p in porteuses.items()}
    propres = {
        tid: {vid: vues for vid, vues in siennes.items() if vid not in partagees.get(tid, ())}
        for tid, siennes in vids.items()
    }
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


def ids_spotify_sans_compteur(c, pistes, desactivees: set[int] = frozenset()) -> list[Cas]:
    """ID Spotify posé, compteur nul. Une fiche jamais lue attend une page :
    chaque run s'arrête à `spotify_web_max_pages_per_run` (120 pages sur Sheldon,
    Eminem, The Game, Mac Miller…). Une page lue sans compteur existe aussi
    (*VULTURES*). Un compteur compté sur une autre fiche (refus `compteur_spotify`)
    n'en est pas un manque. Une page lue SANS compteur, constat encore valable
    (`CLE_SANS_COMPTEUR`, `peremption.sans_compteur_perime`), n'est pas à faire
    par un run : Spotify n'affiche pas un petit compteur, la page se rouvre à
    l'expiration (décision utilisateur 2026-11-15) — tu, comme un cas juste. Une fiche
    DÉSACTIVÉE non plus : aucun run ne la lit, elle revenait sans fin (2026-12-26)."""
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
        if t["id"] in desactivees:
            continue
        vu = constats.get(t["id"])
        if vu is not None and not sans_compteur_perime(vu, t["release_date"]):
            continue
        etat = "page lue, sans compteur" if t["id"] in lues else "jamais lue (plafond de pages)"
        cas.append(
            Cas("id_spotify_sans_compteur", t["artiste"], [t["id"]], f"{_lib(t)} {etat}", RUN)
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
