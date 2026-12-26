"""Ce que l'audit ne voyait pas (M de la revue du 2026-12-25 : 53 fautes injectées sur
85). Des familles tirées de cas RÉELS, chacune mesurée sur la base avant d'entrer."""

from __future__ import annotations

import collections
import json
from datetime import date, datetime, timedelta

from src.observability.repository import ABSENCE_PAGE_GENIUS
from src.services.familles_audit.modele import ERREUR, Cas, _lib
from src.services.panneau.modele import RUN
from src.utils import numeros_de_piste
from src.utils.numeros_de_piste import pistes_a_numeroter
from src.utils.totaux_ytm import totaux_perimes

#: Un total de disque sous une seule de ses pistes : lus à deux dates, les compteurs
#: s'écartent un peu sans que rien soit faux.
MARGE_DU_TOTAL = 1.1
#: Une page Genius que l'étape Crédits n'a pas encore vue à cet âge ne le sera plus seule :
#: la discographie qui l'a créée s'est arrêtée avant de planifier son run (30 jours
#: jusqu'au 2026-12-25 : 28 pages vues sur 226). La veille lance alors leurs crédits.
PAGE_NON_LUE_JOURS = 7
#: Sous ce nombre, un compteur ou une audience varie du simple au triple sans rien dire.
SEUIL_D_UN_SAUT = 100_000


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


def totaux_ytm_perimes(engine, pistes) -> list[Cas]:
    """Le total YouTube Music d'un disque n'est plus celui de ses fiches : dérivé, il se
    remet à jour à chaque fin de run (`totaux_ytm`). 1 860 l'étaient sans que rien le
    dise (2026-12-26) ; un cas = un écrivain qui ne passe pas par là."""
    noms = {t["artist_id"]: t["artiste"] for t in pistes}
    premiere: dict[tuple[int, str], int] = {}
    for t in pistes:
        premiere.setdefault((t["artist_id"], t["album"]), t["id"])
    with engine.connect() as conn:
        perimes = totaux_perimes(conn, noms)
    return [
        Cas(
            "total_ytm_perime",
            noms[p.artist_id],
            [premiere[(p.artist_id, p.titre)]] if (p.artist_id, p.titre) in premiere else [],
            f"« {p.titre} » : {p.en_base or 0:,} vues en base, {p.total:,} pour ses fiches",
            RUN,
        )
        for p in perimes
    ]


def pistes_sans_numero(engine, pistes) -> list[Cas]:
    """Le disque connaît la place de la piste, la fiche ne l'a pas : posée à chaque fin
    de run (`numeros_de_piste`), 647 manquaient (2026-12-26)."""
    from src.persistence import brut

    par_id = {t["id"]: t for t in pistes}
    try:
        with engine.connect() as conn:
            places = pistes_a_numeroter(conn, brut.chemin_lu(), {t["artist_id"] for t in pistes})
    except brut.DonneesAbsentes:
        return []
    return [
        Cas(
            "piste_sans_numero",
            par_id[p.track_id]["artiste"],
            [p.track_id],
            f"{_lib(par_id[p.track_id])} : piste {p.numero} de « {p.parution} » "
            "selon Deezer, sans numéro en base",
            RUN,
        )
        for p in places
        if p.track_id in par_id
    ]


def pistes_mal_numerotees(engine, pistes) -> list[Cas]:
    """La liste Deezer du disque place la piste ailleurs que son lien."""
    from src.persistence import brut

    par_id = {t["id"]: t for t in pistes}
    try:
        with engine.connect() as conn:
            fausses = numeros_de_piste.pistes_mal_numerotees(
                conn, brut.chemin_lu(), {t["artist_id"] for t in pistes}
            )
    except brut.DonneesAbsentes:
        return []
    return [
        Cas(
            "piste_de_la_page",
            par_id[p.track_id]["artiste"],
            [p.track_id],
            f"{_lib(par_id[p.track_id])} : piste {disque}.{numero} de « {p.parution} », "
            f"{p.disque}.{p.numero} selon Deezer",
        )
        for p, disque, numero in fausses
        if p.track_id in par_id
    ]


def _derniers_sauts(lignes, hausse: float, baisse: float) -> dict:
    """PUR. `lignes` : (clé, valeur, date), de la plus ancienne à la plus récente. Les
    clés dont la DERNIÈRE lecture saute par rapport à l'avant-dernière. Zéro n'est pas
    une lecture à comparer : une piste injouable le rend."""
    deux: dict = {}
    for cle, valeur, lu_le in lignes:
        if valeur:
            deux[cle] = (deux.get(cle, (None, None))[1], (int(valeur), str(lu_le)[:10]))
    return {
        cle: (avant, apres)
        for cle, (avant, apres) in deux.items()
        if avant is not None
        and max(avant[0], apres[0]) >= SEUIL_D_UN_SAUT
        and (apres[0] >= hausse * avant[0] or apres[0] <= baisse * avant[0])
    }


def compteurs_qui_sautent(c, pistes) -> list[Cas]:
    """La dernière lecture d'un compteur Spotify vaut neuf fois la précédente, ou moins
    du cinquième : un compteur ne baisse pas, et aucun morceau de la base n'a grandi
    ainsi entre deux lectures. Une lecture fausse, ou l'ID d'un autre morceau."""
    sauts = _derniers_sauts(
        c.execute(
            "SELECT spotify_id, valeur, lu_le FROM lectures_compteurs "
            "WHERE source = 'spotify_web' ORDER BY lu_le, id"
        ),
        hausse=9,
        baisse=0.2,
    )
    return [
        Cas(
            "compteur_saute",
            t["artiste"],
            [t["id"]],
            f"{_lib(t)} : {avant[0]:,} streams le {avant[1]}, {apres[0]:,} le {apres[1]}",
        )
        for t in pistes
        if t["spotify_id"] in sauts
        for avant, apres in [sauts[t["spotify_id"]]]
    ]


def auditeurs_qui_sautent(c, pistes) -> list[Cas]:
    """Les auditeurs mensuels triplent, ou tombent au tiers, d'une lecture à l'autre : la
    chaîne ou le profil d'un autre (House of Pain, KIDS SEE GHOSTS)."""
    noms = {t["artist_id"]: t["artiste"] for t in pistes}
    cas = []
    for colonne, source in (("spotify_listeners", "Spotify"), ("ytm_listeners", "YouTube Music")):
        sauts = _derniers_sauts(
            c.execute(
                f"SELECT artist_id, {colonne}, recorded_at FROM monthly_listeners_history "
                "ORDER BY recorded_at, id"
            ),
            hausse=3,
            baisse=1 / 3,
        )
        cas += [
            Cas(
                "auditeurs_sautent",
                noms[a],
                [],
                f"auditeurs {source} : {avant[0]:,} le {avant[1]}, {apres[0]:,} le {apres[1]}",
            )
            for a, (avant, apres) in sauts.items()
            if a in noms
        ]
    return cas


def pages_jamais_lues(c, pistes, desactivees: set[int] = frozenset()) -> list[Cas]:
    """Une page Genius en base depuis plus de `PAGE_NON_LUE_JOURS` jours, dont ni les
    crédits ni les paroles n'ont jamais été lus : le run s'est arrêté avant elle, et
    rien ne le disait. Une page que Genius a SUPPRIMÉE a été lue : le constat est en base
    (183 des 226 cas du 2026-12-25, dont ceux d'Akhenaton)."""
    lues = {
        r[0] for r in c.execute("SELECT DISTINCT track_id FROM credits WHERE source = 'genius'")
    } | {
        r[0]
        for r in c.execute(
            "SELECT track_id FROM source_track_absences WHERE source_key = ?",
            (ABSENCE_PAGE_GENIUS,),
        )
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
