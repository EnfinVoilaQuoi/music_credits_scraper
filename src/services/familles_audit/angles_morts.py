"""Ce que l'audit ne voyait pas (M de la revue du 2026-12-25 : 53 fautes injectées sur
85). Des familles tirées de cas RÉELS, chacune mesurée sur la base avant d'entrer."""

from __future__ import annotations

import collections
import json
from datetime import date, datetime, timedelta

from src.services.familles_audit.modele import ERREUR, Cas, _lib
from src.services.panneau.modele import RUN

#: Un total de disque sous une seule de ses pistes : lus à deux dates, les compteurs
#: s'écartent un peu sans que rien soit faux.
MARGE_DU_TOTAL = 1.1
#: Une page Genius que l'étape Crédits n'a pas encore vue à cet âge ne le sera plus seule :
#: la discographie qui l'a créée s'est arrêtée avant de planifier son run (30 jours
#: jusqu'au 2026-12-25 : 28 pages vues sur 226). La veille lance alors leurs crédits.
PAGE_NON_LUE_JOURS = 7


def totaux_sous_une_piste(c, pistes) -> list[Cas]:
    """Le total Spotify d'un disque est SOUS le compteur d'une seule de ses pistes :
    impossible (Outkast « Ms. Jackson / Sole Sunday », 41 M contre 1,77 milliard).
    Kworb ne compte que les parutions qu'il suit ; le total du lecteur web, la somme
    des pistes, le remplace : à refaire par un run de streams complet."""
    par_id = {t["id"]: t for t in pistes}
    pires: dict[int, tuple[int, int, str, int]] = {}
    for r in c.execute(
        "SELECT p.id, p.titre, p.spotify_streams AS total, rt.track_id FROM projets p "
        "JOIN releases r ON r.projet_id = p.id AND r.scope = 'own' "
        "JOIN release_tracks rt ON rt.release_id = r.id WHERE p.spotify_streams > 0"
    ):
        t = par_id.get(r["track_id"])
        lu = (t["spotify_streams"] or 0) if t is not None else 0
        if lu > MARGE_DU_TOTAL * r["total"] and lu > pires.get(r["id"], (0,))[0]:
            pires[r["id"]] = (lu, t["id"], r["titre"], r["total"])
    return [
        Cas(
            "total_sous_une_piste",
            par_id[tid]["artiste"],
            [tid],
            f"« {titre} » : {total:,} streams pour le disque, {lu:,} pour {_lib(par_id[tid])}",
            RUN,
        )
        for lu, tid, titre, total in sorted(pires.values(), reverse=True)
    ]


def pages_jamais_lues(c, pistes, desactivees: set[int] = frozenset()) -> list[Cas]:
    """Une page Genius en base depuis plus de `PAGE_NON_LUE_JOURS` jours, dont ni les
    crédits ni les paroles n'ont jamais été lus : le run s'est arrêté avant elle, et
    rien ne le disait (Akhenaton, 31 pages)."""
    lues = {
        r[0] for r in c.execute("SELECT DISTINCT track_id FROM credits WHERE source = 'genius'")
    }
    limite = (datetime.now() - timedelta(days=PAGE_NON_LUE_JOURS)).isoformat(sep=" ")
    return [
        Cas(
            "page_jamais_lue",
            t["artiste"],
            [t["id"]],
            f"{_lib(t)} : page {t['genius_id']} en base depuis le {str(t['created_at'])[:10]}, "
            "ni crédits ni paroles lus",
            RUN,
        )
        for t in pistes
        if t["genius_id"]
        and t["id"] not in lues
        and t["id"] not in desactivees
        and not (t["last_scraped"] or t["lyrics_scraped_at"])
        and str(t["created_at"] or "9") < limite
    ]


def dates_futures_dementies(pistes, aujourd_hui: date | None = None) -> list[Cas]:
    """Une sortie datée dans le futur et des écoutes sur Spotify : le morceau est
    sorti (« Intro 1/2 » de Caballero & JeanJass, 675 000 streams, datée d'août 2027
    par Deezer). Les vues YouTube d'une fuite ne prouvent rien."""
    demain = ((aujourd_hui or date.today()) + timedelta(days=1)).isoformat()
    return [
        Cas(
            "date_future_dementie",
            t["artiste"],
            [t["id"]],
            f"{_lib(t)} : sortie le {str(t['release_date'])[:10]}, "
            f"déjà {t['spotify_streams']:,} streams",
        )
        for t in pistes
        if str(t["release_date"] or "")[:10] > demain and t["spotify_streams"]
    ]


def isrc_dementis(c, pistes) -> list[Cas]:
    """La colonne ISRC (« se remplit, ne se remplace jamais ») n'est pas celui que la
    page Deezer de la fiche donne : l'un des deux est d'un autre morceau (K1 : la
    page d'un autre rendait son ISRC à la fiche). `legacy` ne prouve rien."""
    par_id = {t["id"]: t for t in pistes if t["isrc"]}
    cas = []
    for r in c.execute(
        "SELECT track_id, value FROM observations WHERE field = 'isrc' AND source = 'deezer'"
    ):
        t = par_id.get(r["track_id"])
        if t is not None and r["value"] and str(r["value"]).upper() != str(t["isrc"]).upper():
            texte = f"{_lib(t)} : ISRC {t['isrc']}, sa page Deezer donne {r['value']}"
            cas.append(Cas("isrc_dementi", t["artiste"], [t["id"]], texte, ERREUR))
    return cas


def compteurs_chez_une_version(c, pistes) -> list[Cas]:
    """Un compteur partagé que l'original s'est vu refuser au profit d'une VERSION
    (« HUMBLE. », 3 milliards comptés sur sa « (Skrillex Remix) ») : il revient à
    l'original (décision utilisateur 2026-12-25). Un refus posé par l'HUMAIN (geste du
    panneau, sans origine, ou décision consignée) n'en est pas un : le compteur de
    « Neva End » est à son remix, cent fois plus vu."""
    from src.utils.version_descriptors import porte_une_version

    porteuses = collections.defaultdict(dict)
    for r in c.execute(
        "SELECT genius_id, valeur, detail FROM refus "
        "WHERE nature = 'compteur_spotify' AND genius_id IS NOT NULL "
        "AND COALESCE(origine, 'utilisateur') NOT LIKE 'utilisateur%'"
    ):
        nom = json.loads(r["detail"] or "{}").get("porteuse")
        if nom and porte_une_version(nom):
            porteuses[int(r["genius_id"])][r["valeur"]] = nom
    return [
        Cas(
            "compteur_sur_version",
            t["artiste"],
            [t["id"]],
            f"{_lib(t)} : son compteur est compté sur « {nom} »",
        )
        for t in pistes
        if t["genius_id"]
        and (nom := porteuses.get(int(t["genius_id"]), {}).get(t["spotify_id"]))
        and not porte_une_version(t["title"])
    ]
