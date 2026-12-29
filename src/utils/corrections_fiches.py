"""Corrections de fiches décidées à la main — et leur MÉMOIRE (étape 3, 2026-09-24).

Une entrée désigne UNE fiche (`{"genius_id": N}`, sinon `{"titre": …, "album":
…}` pour une fiche Deezer / Kworb) et porte ses actions ;
`scripts/appliquer_corrections_fiches.py` les applique. Depuis le chantier C
(2026-10-12) elles vivent EN BASE : les refus dans la table `refus` (lot 2), le
reste dans `corrections` (lot 3). `data/corrections/fiches.json` ne sert plus
qu'à la SAISIE à la main — versé en base par le script, puis retiré du fichier.

Corriger en base ne tient qu'un tour : le run suivant réécrit ce que sa source
dit. Le fichier est donc relu par les PRODUCTEURS, à trois endroits :

  · `ids_refuses` — le gate d'identité Spotify refuse un ID retiré à la main
    (sinon Kworb ou le scraper le reposent au prochain run) ;
  · `deezer_refuses` — même chose pour une piste Deezer DÉLIÉE (écarts Deezer,
    provider par morceau) : sans elle, « L.U.N.A.T.I.C. » et « Par Amour »
    reprenaient au run suivant l'ID qu'on venait de leur retirer (2026-10-10) ;
  · `discogs_refuses` — la recherche Discogs saute un disque retiré de la fiche
    (piste d'une autre version ou d'un homonyme, 2026-11-02) ;
  · `credits_refuses` — `save_track` n'écrit pas un crédit retiré (Genius
    ressert « Matthieu Cabaret — Composer », qui est le compositing du clip) ;
  · `genius_ids_absorbes` — une page Genius FUSIONNÉE dans une autre fiche n'est
    pas recréée par le run discographie.

Aucune de ces lectures ne lève : un fichier illisible vaut « aucune correction »,
et c'est dit une fois au log.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from src.config import DATA_DIR
from src.utils.fichiers_json import MemoireIllisible, ecrire_atomique, lire_memoire
from src.utils.logger import get_logger
from src.utils.title_matching import normalize_name, normalize_title
from src.utils.version_descriptors import meme_titre_normalise

logger = get_logger(__name__)

FICHIER = Path(DATA_DIR) / "corrections" / "fiches.json"

_cache: dict = {"chemin": None, "mtime": None, "donnees": {}}


def charger() -> dict:
    """Toutes les corrections, `{artiste: [entrée, …]}` : celles de la BASE
    (table `corrections`, chantier C lot 3), puis celles encore saisies à la
    main dans le fichier et pas encore versées."""
    donnees: dict[str, list] = {}
    for artiste, entrees in corrections_en_base().items():
        donnees.setdefault(artiste, []).extend(entrees)
    for artiste, entrees in _charger_fichier().items():
        donnees.setdefault(artiste, []).extend(entrees)
    return donnees


def _charger_fichier() -> dict:
    """Le fichier, relu seulement s'il a changé."""
    try:
        mtime = FICHIER.stat().st_mtime
    except OSError:
        return {}
    if _cache["chemin"] == FICHIER and _cache["mtime"] == mtime:
        return _cache["donnees"]
    try:
        donnees = json.loads(FICHIER.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        logger.error(f"Corrections de fiches illisibles ({FICHIER}) : {e} — ignorées")
        donnees = {}
    _cache.update(chemin=FICHIER, mtime=mtime, donnees=donnees)
    return donnees


def _relire_pour_ecrire() -> dict | None:
    """Le fichier, pour le MODIFIER. `None` s'il est illisible : on refuse alors
    d'écrire — réécrire par-dessus effacerait toutes les décisions qu'il garde
    (avant le 2026-10-11, un fichier illisible était remplacé par la seule
    entrée qu'on ajoutait)."""
    try:
        return lire_memoire(FICHIER)
    except MemoireIllisible as e:
        logger.error(f"Corrections de fiches illisibles, rien n'y est écrit : {e}")
        return None


def designe(designation: dict, *, genius_id, titre: str | None, album: str | None) -> bool:
    """PUR. La désignation d'une entrée vise-t-elle cette fiche ?"""
    if designation.get("genius_id") is not None:
        return genius_id is not None and int(genius_id) == int(designation["genius_id"])
    # Titre EXACT : normalisé, « Boss » désignait aussi « BOSS » — et une fois
    # « Boss » fusionnée, sa désignation retombait sur la fiche GARDÉE.
    if (designation.get("titre") or "").strip() != (titre or "").strip():
        return False
    if "album" in designation:
        return meme_titre_normalise(designation["album"], album)
    return True


# ── Les REFUS, en base (table `refus`, e48 — chantier C lot 2, 2026-10-12) ─────

#: Moteur de la base, posé par `DataManager` à sa construction (même motif que
#: `spotify_identity.fournisseur_titres`). Sans lui (aucune base ouverte), les
#: lectures valent « aucun refus » et les écritures ne font rien.
moteur = None

#: Clé historique de `fiches.json` → nature en base.
NATURES = {
    "retirer_id_spotify": "id_spotify",
    "retirer_id_deezer": "id_deezer",
    "retirer_videos": "video",
    "retirer_lrc": "lrc",
    "retirer_credits": "credit",
    "retirer_certifs": "certif",
    "retirer_lien_youtube": "lien_youtube",
    "retirer_paroles": "paroles",
}

#: Ce que les lignes sœurs PARTAGENT : le refus vaut pour tout l'enregistrement
#: (même page Genius, tout artiste) — un refus décidé sur la ligne de Kanye
#: protège celle de Kid Cudi (chantier C lot 1). Les certifications, recalculées
#: PAR ARTISTE, gardent leur refus à la ligne.
#: Le compteur partagé (règle 2a) vit dans le verdict des streams, que les sœurs
#: ré-arbitrent chacune : son refus vaut pour toutes, sinon elles divergeraient.
#: La page SongBPM (nature `page_songbpm`) en est aussi : ses mesures sont des
#: observations que les sœurs partagent, et c'est le même enregistrement. De
#: même la mesure SongBPM refusée champ par champ (`mesure_songbpm`).
#: Le disque dont la fiche est SORTIE à la main (`parution`) aussi : le geste
#: délie les sœurs (2026-11-26), et une ligne sœur née APRÈS le refus y était
#: remise par la page Genius (Future « SOUTH OF FRANCE (REMIX) », 2026-12-06).
PAR_ENREGISTREMENT = frozenset(
    set(NATURES.values()) - {"certif"}
    | {
        "parution",
        "compteur_spotify",
        "page_songbpm",
        "mesure_songbpm",
        "contenu",
        "id_discogs",
        "id_apple",
        "isrc",
        "constat_instrumental",
        "segment_mixtape",
        "cas_audit_indecidable",
        "date",
        "piste_ytm",
    }
)

#: Champ d'observation (source `songbpm`, DÉCLARÉ, jamais arbitré) qui garde la
#: page lue : sans lui, un retrait des mesures ne saurait pas QUELLE page refuser.
CHAMP_PAGE_SONGBPM = "songbpm_page"


def cle_page_songbpm(lien: str | None) -> str:
    """PUR. La désignation d'une page SongBPM : son chemin (« /@artiste/titre »),
    sans hôte, requête, fragment ni barre finale, en minuscules. Vide si le lien
    n'en porte pas."""
    chemin = (lien or "").strip()
    if "songbpm.com" in chemin:
        chemin = chemin.split("songbpm.com", 1)[1]
    chemin = chemin.split("#", 1)[0].split("?", 1)[0].rstrip("/").lower()
    return chemin if chemin.startswith("/@") else ""


def _cle_fiche(designation: dict) -> str:
    if designation.get("genius_id") is not None:
        return f"g{int(designation['genius_id'])}"
    return f"t{(designation.get('titre') or '').strip()}|{normalize_title(designation.get('album') or '')}"


def _cle(nature: str, valeur) -> str:
    """La CLÉ normalisée d'un refus (unicité en base) ; l'entrée d'origine va
    dans `detail`."""
    if nature == "certif":
        return json.dumps(list(cle_certif(valeur)), ensure_ascii=False)
    if nature == "credit":
        return json.dumps([normalize_name(valeur["nom"]), valeur["role"]], ensure_ascii=False)
    if nature in ("id_deezer", "id_discogs"):
        return str(int(valeur))
    return str(valeur)


def _lignes(track, nature: str, table: str = "refus") -> list[dict]:
    """Les refus (ou les `acceptations`) de `nature` qui visent la fiche — et,
    pour une donnée que les sœurs partagent, la même page Genius chez tout
    artiste."""
    artiste = track.artist.name if track.artist else None
    if moteur is None or not artiste:
        return []
    from sqlalchemy.exc import SQLAlchemyError

    try:
        with moteur.connect() as conn:
            return _lignes_de(
                conn, nature, table, artiste, track.genius_id, track.title, track.album
            )
    except SQLAlchemyError as e:
        logger.warning(f"{table.capitalize()} illisibles ({nature}) : {e} — rien d'appliqué")
        return []


def _lignes_de(conn, nature: str, table: str, artiste, genius_id, titre, album) -> list[dict]:
    """`_lignes` dans la transaction de l'appelant, la fiche donnée par ses
    champs (une fusion lit les refus de la fiche gardée sans seconde connexion)."""
    from sqlalchemy import text

    lignes = (
        conn.execute(
            text(
                "SELECT genius_id, artiste, titre, album, valeur, detail, decide_le"
                f"{', origine' if table == 'refus' else ''} FROM {table} "
                "WHERE nature = :n AND (artiste = :a OR genius_id = :g)"
            ),
            {"n": nature, "a": artiste, "g": genius_id},
        )
        .mappings()
        .all()
    )
    gardees = []
    for r in lignes:
        if r["genius_id"] is not None:
            if genius_id is None or int(r["genius_id"]) != int(genius_id):
                continue
            if r["artiste"] != artiste and nature not in PAR_ENREGISTREMENT:
                continue
        elif r["artiste"] != artiste or not designe(
            {"titre": r["titre"], "album": r["album"]},
            genius_id=genius_id,
            titre=titre,
            album=album,
        ):
            continue
        gardees.append(dict(r))
    return gardees


#: Colonne d'identité → nature de son refus (`merge_tracks` ne recopie pas sur
#: la fiche gardée un identifiant qu'elle refuse).
NATURE_DU_REFUS_D_IDENTITE = {
    "spotify_id": "id_spotify",
    "deezer_id": "id_deezer",
    "apple_music_id": "id_apple",
    "discogs_id": "id_discogs",
    "isrc": "isrc",
}


def refus_de_la_fiche(conn, track_id: int, nature: str) -> set[str]:
    """Les CLÉS des refus de `nature` qui visent la fiche `track_id`, lues dans
    la transaction de l'appelant. Vide si la fiche ou son artiste manquent."""
    from sqlalchemy import text

    fiche = conn.execute(
        text(
            "SELECT t.genius_id, t.title, t.album, a.name FROM tracks t "
            "LEFT JOIN artists a ON a.id = t.artist_id WHERE t.id = :k"
        ),
        {"k": track_id},
    ).first()
    if fiche is None or not fiche[3]:
        return set()
    genius_id, titre, album, artiste = fiche
    return {
        str(r["valeur"])
        for r in _lignes_de(conn, nature, "refus", artiste, genius_id, titre, album)
    }


def cle_de_refus(nature: str, valeur) -> str:
    """La clé sous laquelle `valeur` serait refusée (comparaison à
    `refus_de_la_fiche`)."""
    return _cle(nature, valeur)


def _memoriser(
    track,
    nature: str,
    valeur,
    table: str = "refus",
    origine: str | None = None,
    detail: dict | None = None,
) -> bool:
    """Consigne un refus (ou une acceptation) pour la fiche. Rend False s'il y
    était déjà. `detail` : ce que le refus doit garder en plus de sa valeur."""
    artiste = track.artist.name if track.artist else None
    if moteur is None or not artiste or valeur in (None, ""):
        return False
    from datetime import datetime

    designation = designation_de(track)
    return _inserer(
        designation,
        artiste,
        track.title,
        track.album,
        nature,
        valeur,
        datetime.now().isoformat(timespec="seconds"),
        table=table,
        origine=origine,
        detail=detail,
    )


def _inserer(
    designation,
    artiste,
    titre,
    album,
    nature,
    valeur,
    le,
    conn=None,
    table: str = "refus",
    origine: str | None = None,
    detail: dict | None = None,
) -> bool:
    from sqlalchemy import text

    if isinstance(valeur, dict):
        detail = valeur
    params = {
        "cle_fiche": _cle_fiche(designation),
        "gid": designation.get("genius_id"),
        "artiste": artiste,
        "titre": titre,
        "album": album,
        "nature": nature,
        "valeur": _cle(nature, valeur),
        "detail": json.dumps(detail, ensure_ascii=False) if detail else None,
        "le": le,
    }
    # `origine` n'existe que dans `refus` (e59) : les acceptations sont toujours
    # à la main.
    avec_origine = table == "refus" and origine is not None
    if avec_origine:
        params["origine"] = origine
    sql = text(
        f"INSERT OR IGNORE INTO {table} (cle_fiche, genius_id, artiste, titre, album, nature, "
        f"valeur, detail, decide_le{', origine' if avec_origine else ''}) VALUES (:cle_fiche, "
        ":gid, :artiste, :titre, :album, :nature, :valeur, :detail, "
        f":le{', :origine' if avec_origine else ''})"
    )
    if conn is not None:
        return bool(conn.execute(sql, params).rowcount)
    with moteur.begin() as c:
        return bool(c.execute(sql, params).rowcount)


def refus_de(track, nature: str) -> list[dict]:
    """Les refus de `nature` qui visent la fiche, tels qu'en base (`valeur`,
    `detail`, `origine` : `None` = posé à la main). Lecture, pour les montrer."""
    return _lignes(track, nature)


def lever_refus(track, nature: str, cle: str) -> bool:
    """Lève un refus désigné par sa CLÉ en base (`refus_de`) : on ne connaît plus
    toujours la donnée d'origine (un LRC n'y est qu'une empreinte)."""
    return _oublier(track, nature, None, cle=cle)


def _oublier(track, nature: str, valeur, table: str = "refus", *, cle: str | None = None) -> bool:
    """Pendant de `_memoriser` : retire le refus de la fiche (une correction
    automatique qu'on RÉTABLIT). Rend False s'il n'y était pas."""
    artiste = track.artist.name if track.artist else None
    if moteur is None or not artiste:
        return False
    from sqlalchemy import text

    # Un refus que les sœurs partagent (même page Genius) se lève depuis
    # n'importe laquelle d'entre elles : « Rétablir » sur la ligne de Kid Cudi
    # lève celui posé sur la ligne de Kanye. Les certifications, par ligne,
    # restent à l'artiste qui les a refusées.
    designation = designation_de(track)
    portee = (
        ""
        if designation.get("genius_id") is not None and nature in PAR_ENREGISTREMENT
        else " AND artiste = :a"
    )
    with moteur.begin() as conn:
        return bool(
            conn.execute(
                text(
                    f"DELETE FROM {table} WHERE cle_fiche = :c{portee} "
                    "AND nature = :n AND valeur = :v"
                ),
                {
                    "c": _cle_fiche(designation),
                    "a": artiste,
                    "n": nature,
                    "v": cle if cle is not None else _cle(nature, valeur),
                },
            ).rowcount
        )


def ids_refuses(track) -> set[str]:
    return {r["valeur"] for r in _lignes(track, "id_spotify")}


def origine_du_refus(track, nature: str, valeur) -> str | None:
    """« regle:<code> » quand une RÈGLE a posé ce refus, None quand c'est une
    décision à la main (ou un refus d'avant e59, 2026-10-19). Le gate s'en sert
    pour ne plus dire « retiré à la main » d'un refus automatique."""
    cle = _cle(nature, valeur)
    return next((r.get("origine") for r in _lignes(track, nature) if r["valeur"] == cle), None)


def leguer_refus(conn, keep_id: int, delete_id: int) -> int:
    """À une fusion, les refus d'identifiant et de vidéo faits À LA MAIN sur la
    fiche absorbée passent à la gardée : sous la désignation de l'absorbée, plus
    aucune fiche ne les lisait (Everlast « Put Your Lights On », 2026-12-24 : trois
    ID du live refusés, perdus ; J2 de la revue du 2026-12-25). Sauf la valeur que
    la gardée porte : « cet ID est à l'autre fiche » n'a plus d'objet. Le refus
    d'une RÈGLE se rejuge seul. Rend le nombre légué."""
    from sqlalchemy import text

    def fiche(track_id):
        return (
            conn.execute(
                text(
                    "SELECT t.*, a.name AS artiste FROM tracks t "
                    "JOIN artists a ON a.id = t.artist_id WHERE t.id = :t"
                ),
                {"t": track_id},
            )
            .mappings()
            .first()
        )

    gardee, absorbee = fiche(keep_id), fiche(delete_id)
    if gardee is None or absorbee is None:
        return 0
    portees = {
        (nature, _cle(nature, gardee[colonne]))
        for colonne, nature in NATURE_DU_REFUS_D_IDENTITE.items()
        if gardee[colonne] not in (None, "")
    }
    for nature, colonne, table in (
        ("id_spotify", "spotify_id", "track_spotify_ids"),
        ("video", "video_id", "track_videos"),
    ):
        portees |= {
            (nature, _cle(nature, r[0]))
            for r in conn.execute(
                text(f"SELECT {colonne} FROM {table} WHERE track_id = :t"),  # noqa: S608
                {"t": keep_id},
            )
        }
    designation = (
        {"genius_id": gardee["genius_id"]}
        if gardee["genius_id"]
        else {"titre": gardee["title"], "album": gardee["album"]}
    )
    legues = 0
    for nature in (*NATURE_DU_REFUS_D_IDENTITE.values(), "video"):
        for r in _lignes_de(
            conn,
            nature,
            "refus",
            absorbee["artiste"],
            absorbee["genius_id"],
            absorbee["title"],
            absorbee["album"],
        ):
            if (r.get("origine") or "").startswith("regle:") or (nature, r["valeur"]) in portees:
                continue
            legues += _inserer(
                designation,
                gardee["artiste"],
                gardee["title"],
                gardee["album"],
                nature,
                r["valeur"],
                r["decide_le"],
                conn=conn,
                origine=r.get("origine"),
                detail=json.loads(r["detail"]) if r["detail"] else None,
            )
    return legues


def refus_videos_a_la_fusion(conn, keep_id: int, delete_id: int) -> set[str]:
    """Une fusion dans `keep_id` (2026-10-19) : les vidéos de `delete_id` que
    `keep_id` a refusées. Le refus d'une RÈGLE tombe — son motif, « elle est à
    l'autre fiche », disparaît avec la fusion (Médine « 17-Oct » fusionnée dans
    « 17 Octobre » le 2026-10-13 : le refus restait, la vidéo revenait). Celui
    fait À LA MAIN tient : ces vidéos sont rendues pour ne PAS être transférées.
    `conn` : la transaction de la fusion (une seconde connexion se bloquerait)."""
    from sqlalchemy import text

    fiche = conn.execute(
        text(
            "SELECT t.genius_id, t.title, t.album, a.name FROM tracks t "
            "LEFT JOIN artists a ON a.id = t.artist_id WHERE t.id = :k"
        ),
        {"k": keep_id},
    ).first()
    videos = [
        r[0]
        for r in conn.execute(
            text("SELECT video_id FROM track_videos WHERE track_id = :d"), {"d": delete_id}
        )
    ]
    if fiche is None or not fiche[3] or not videos:
        return set()
    genius_id, titre, album, artiste = fiche
    designation = {"genius_id": genius_id} if genius_id else {"titre": titre, "album": album}
    marques = ", ".join(f":v{n}" for n in range(len(videos)))
    params = {
        "c": _cle_fiche(designation),
        "a": artiste,
        **{f"v{n}": v for n, v in enumerate(videos)},
    }
    # Clé par page Genius : vaut pour tout artiste (PAR_ENREGISTREMENT) ; par
    # titre + album : pour l'artiste de la fiche seulement.
    portee = "cle_fiche = :c" + ("" if genius_id else " AND artiste = :a")
    conn.execute(
        text(
            f"DELETE FROM refus WHERE {portee} AND nature = 'video' "
            f"AND origine LIKE 'regle:%' AND valeur IN ({marques})"
        ),
        params,
    )
    return {
        r[0]
        for r in conn.execute(
            text(
                f"SELECT valeur FROM refus WHERE {portee} AND nature = 'video' "
                f"AND valeur IN ({marques})"
            ),
            params,
        )
    }


def memoriser_date_refusee(track, date: str, origine: str | None = None) -> bool:
    """Une date de sortie fausse, telle que la source l'observe (« 1861-01-01 ») :
    le verdict de la colonne l'écarte (`TrackRepository._dates_refusees`), sœurs
    comprises. La colonne se recalcule à la prochaine écriture de la fiche."""
    return _memoriser(track, "date", str(date), origine=origine)


def oublier_date_refusee(track, date: str) -> bool:
    return _oublier(track, "date", str(date))


#: Valeur unique de l'acceptation `segment_mixtape`.
SEGMENT = "1"


def segment_de_mixtape(track) -> bool:
    """La fiche est le SEGMENT d'une mixtape, décidé à la main : sa durée est
    celle du passage, pas du morceau que Genius transcrit — le débit des
    paroles n'en dit rien (The Game « I'm From The Ghetto », 73 s sur *BWS
    Radio 2*, avec DJ Infamous Haze ; décision utilisateur 2026-11-14). Le
    pendant manuel de `duree_youtube.segment_de_dj_mix`."""
    return bool(_lignes(track, "segment_mixtape", "acceptations"))


def memoriser_segment_de_mixtape(track) -> bool:
    return _memoriser(track, "segment_mixtape", SEGMENT, table="acceptations")


def oublier_segment_de_mixtape(track) -> bool:
    return _oublier(track, "segment_mixtape", SEGMENT, table="acceptations")


def empreinte_cas_d_audit(famille: str, libelle: str) -> str:
    """PUR. La valeur d'un cas d'audit tranché à la main : sa famille et son
    libellé, sans le « #<fiche> » de tête (une ligne sœur a un autre numéro).
    Les preuves changent, le libellé aussi : le cas revient."""
    return f"{famille}|{re.sub(r'^#[0-9]+ ', '', libelle)}"


def memoriser_cas_d_audit_indecidable(track, famille: str, libelle: str) -> bool:
    """Un cas d'une famille d'AUDIT (hors panneau : `duree_aberrante`,
    `lrc_trop_long`…) qu'aucune donnée ne tranche, jugé tel par l'humain :
    compté parmi les indécidables, hors critère, comme le verdict
    `indecidable` d'un cas du panneau (décision utilisateur 2026-12-07 : Future
    « Like I Never Left », 1 549 s sur Spotify seul ; « 85 » des Youngbloodz,
    LRC de l'album avec son interlude, aucun LRC du morceau seul)."""
    return _memoriser(
        track,
        "cas_audit_indecidable",
        empreinte_cas_d_audit(famille, libelle),
        table="acceptations",
    )


def oublier_cas_d_audit_indecidable(track, famille: str, libelle: str) -> bool:
    return _oublier(
        track,
        "cas_audit_indecidable",
        empreinte_cas_d_audit(famille, libelle),
        table="acceptations",
    )


def ids_acceptes(track) -> set[str]:
    """IDs Spotify ACCEPTÉS à la main (table `acceptations`, e58) : le gate ne
    leur oppose plus ni l'artiste, ni l'homonyme, ni le titre — la durée garde.
    Spotify ne crédite que 113 sur le « Température - Live 2006 » de Diam's ;
    SDM « Dans la ride » est rangé sous le profil d'un autre SDM."""
    return {r["valeur"] for r in _lignes(track, "id_spotify", "acceptations")}


def memoriser_id_accepte(track, spotify_id: str) -> bool:
    return _memoriser(track, "id_spotify", spotify_id, "acceptations")


def oublier_id_accepte(track, spotify_id: str) -> bool:
    return _oublier(track, "id_spotify", spotify_id, "acceptations")


def titre_accepte(track) -> bool:
    """Le titre de la fiche a-t-il été SAISI à la main ? La page Genius ne le change
    plus (`services.titres_genius`)."""
    return any(r["valeur"] == track.title for r in _lignes(track, "titre", "acceptations"))


def memoriser_titre_accepte(track) -> bool:
    return _memoriser(track, "titre", track.title, "acceptations")


def deezer_refuses(track) -> set[int]:
    return {int(r["valeur"]) for r in _lignes(track, "id_deezer")}


def fiches_refusant_deezer(piste_id, fiches) -> set[int]:
    """Les ID des `fiches` qui refusent la piste Deezer `piste_id`. Une lecture pour
    toute la discographie : presque aucune piste n'est refusée quelque part."""
    if moteur is None or not str(piste_id or "").isdigit():
        return set()
    from sqlalchemy import text
    from sqlalchemy.exc import SQLAlchemyError

    try:
        with moteur.connect() as conn:
            refusee = conn.execute(
                text("SELECT 1 FROM refus WHERE nature = 'id_deezer' AND valeur = :v LIMIT 1"),
                {"v": str(int(piste_id))},
            ).first()
    except SQLAlchemyError as e:
        logger.warning(f"Refus illisibles (id_deezer) : {e} — rien d'appliqué")
        return set()
    if refusee is None:
        return set()
    return {t.id for t in fiches if int(piste_id) in deezer_refuses(t)}


def discogs_refuses(track) -> set[int]:
    """Les disques Discogs (`tracks.discogs_id`) refusés pour la fiche : la
    recherche Discogs les saute (`DiscogsAPI._search_track_body`)."""
    return {int(r["valeur"]) for r in _lignes(track, "id_discogs")}


def apple_refuses(track) -> set[str]:
    """Les ID Apple Music refusés pour la fiche : la vérification Apple de
    l'étape identité (`identite.verifier_apple_music`) ne les repose pas."""
    return {str(r["valeur"]) for r in _lignes(track, "id_apple")}


def pistes_ytm_refusees(track) -> set[str]:
    """Les pistes YouTube Music (videoId) refusées pour la fiche : la recherche
    de paroles YTM (`synced_lyrics_resolver`) n'en prend ni la durée, ni le
    LRC, ni le texte (« Enfants terribles » : 248 s d'une autre piste, 2026-11-24)."""
    return {str(r["valeur"]) for r in _lignes(track, "piste_ytm")}


def credits_refuses(track) -> set[tuple[str, str]]:
    """{(nom normalisé, rôle)} — le rôle est la valeur de `CreditRole`."""
    return {tuple(json.loads(r["valeur"])) for r in _lignes(track, "credit")}


def _cles_de_credits_refuses(lignes) -> set[tuple[str, str]]:
    """PUR. {(clé « même personne », rôle)} de lignes de refus : la clé est
    `credit_normalize.cle_de_doublon` du nom d'ORIGINE (`detail`), le juge des
    graphies d'une même personne sur un morceau. Comparer des noms normalisés
    laissait une autre source reposer la personne sous une autre graphie
    (« Lucci » refusé, « Lucci’ (FRA) » écrit ; CORRECTIFS 2026-11-25).
    Une graphie que `graphies.json` fond dans une autre ne refuse qu'elle-même
    (`graphies_personnes.cle_de_refus`)."""
    from src.utils.graphies_personnes import cle_de_refus

    cles = set()
    for r in lignes:
        nom_cle, role = json.loads(r["valeur"])
        detail = json.loads(r["detail"]) if r["detail"] else {}
        cle = cle_de_refus(detail.get("nom") or nom_cle, role)
        if cle:
            cles.add((cle, role))
    return cles


def genius_ids_absorbes(artiste: str) -> set[int]:
    """Pages Genius fusionnées dans une autre fiche de `artiste` (relu par
    l'import discographie : une page absorbée n'est pas recréée)."""
    return {
        int(e["fiche"]["genius_id"])
        for e in charger().get(artiste, [])
        if e.get("fusionner_dans") and (e.get("fiche") or {}).get("genius_id") is not None
    }


def est_cible_de_fusion(track) -> bool:
    """Une autre fiche a été fusionnée dans `track` (décision consignée)."""
    artiste = track.artist.name if track.artist else None
    return any(
        designe(
            e["fusionner_dans"], genius_id=track.genius_id, titre=track.title, album=track.album
        )
        for e in charger().get(artiste, [])
        if e.get("fusionner_dans")
    )


def titres_absorbes(track) -> set[str]:
    """Titres des fiches (désignées par leur titre) fusionnées dans `track` :
    la fusion a prouvé le même enregistrement, ce que la recherche a trouvé
    sous ces titres reste de la fiche (« Je vous passe le salam » dans
    « Salam », règle A, 2026-11-19)."""
    artiste = track.artist.name if track.artist else None
    if not artiste:
        return set()
    return {
        str(e["fiche"]["titre"])
        for e in charger().get(artiste, [])
        if e.get("fusionner_dans")
        and (e.get("fiche") or {}).get("titre")
        and designe(
            e["fusionner_dans"], genius_id=track.genius_id, titre=track.title, album=track.album
        )
    }


def fiches_par_id(track_ids) -> dict:
    """`{track_id: Track}` réduits à leur DÉSIGNATION (artiste, titre, album,
    page Genius) et à ce que le gate Spotify regarde (durée, durées observées,
    featuring) — de quoi lire leurs refus et acceptations hors de l'app
    (scripts de réparation et d'acceptation)."""
    ids = sorted({int(t) for t in track_ids or []})
    if moteur is None or not ids:
        return {}
    from sqlalchemy import text

    from src.models import Artist, Track

    marques = ", ".join(f":t{n}" for n in range(len(ids)))
    with moteur.connect() as conn:
        lignes = conn.execute(
            text(
                "SELECT t.id, t.title, t.album, t.genius_id, a.name, t.duration, "
                "t.is_featuring, t.primary_artist_name FROM tracks t "
                f"JOIN artists a ON a.id = t.artist_id WHERE t.id IN ({marques})"
            ),
            {f"t{n}": tid for n, tid in enumerate(ids)},
        ).all()
        durees = conn.execute(
            text(
                "SELECT track_id, source, value FROM observations "
                f"WHERE field = 'duration' AND track_id IN ({marques})"
            ),
            {f"t{n}": tid for n, tid in enumerate(ids)},
        ).all()
    fiches = {}
    for tid, titre, album, genius_id, artiste, duree, feat, principal in lignes:
        fiche = Track(title=titre, artist=Artist(name=artiste), album=album)
        fiche.id, fiche.genius_id, fiche.duration = tid, genius_id, duree
        fiche.is_featuring, fiche.primary_artist_name = bool(feat), principal
        fiche.durations_observees = {}
        fiches[tid] = fiche
    for tid, source, valeur in durees:
        try:
            fiches[tid].durations_observees[source] = int(float(valeur))
        except (TypeError, ValueError):
            continue
    return fiches


def designation_de(track) -> dict:
    """La désignation d'une fiche dans le fichier : sa page Genius, sinon titre
    + album (fiche Deezer)."""
    if track.genius_id:
        return {"genius_id": int(track.genius_id)}
    return {"titre": track.title, "album": track.album}


def memoriser_fusion(artiste: str, absorbee: dict, gardee: dict) -> None:
    """Consigne une fusion (règle, ou dialogue de fusion de la GUI) : sans elle, le
    prochain import recréerait la page absorbée (`genius_ids_absorbes`). En
    base quand elle est ouverte ; sinon dans le fichier, d'où la prochaine
    migration la versera."""
    if moteur is not None:
        with moteur.begin() as conn:
            consigner_fusion(conn, artiste, absorbee, gardee)
        return
    donnees = _relire_pour_ecrire()
    if donnees is None:
        return
    entrees = donnees.setdefault(artiste, [])
    if any(e.get("fiche") == absorbee and e.get("fusionner_dans") for e in entrees):
        return
    entrees.append({"fiche": absorbee, "fusionner_dans": gardee})
    ecrire_atomique(FICHIER, donnees, fin="\n")


def consigner_fusion(conn, artiste: str, absorbee: dict, gardee: dict) -> None:
    """La consigne d'une fusion, dans la transaction de l'appelant."""
    from datetime import datetime

    _inserer_correction(
        conn,
        artiste,
        absorbee,
        "fusionner_dans",
        gardee,
        datetime.now().isoformat(timespec="seconds"),
    )


def fusionner_et_consigner(dm, gardee, absorbee, *, edition: dict | None = None) -> bool:
    """`merge_tracks` et la consigne de la fusion, en une transaction : la porte
    des scripts de réparation et de `editions.absorber`
    (`tests/test_fusions_consignees.py`). Rend False si la fusion est refusée ou
    en échec. `edition` : voir `merge_tracks`.

    La consigne porte l'artiste de la fiche GARDÉE, où `titres_absorbes` et
    `est_cible_de_fusion` la cherchent (une copie du membre rejoint la fiche de
    son groupe). Deux fiches désignées de la même façon (même page Genius, même
    titre et même album) ne laissent pas de consigne : elle se désignerait
    elle-même."""
    de, vers = designation_de(absorbee), designation_de(gardee)
    consigne = None
    if gardee.artist is not None and gardee.artist.name and de != vers:
        consigne = (gardee.artist.name, de, vers)
    return dm.merge_tracks(gardee.id, absorbee.id, edition=edition, consigne=consigne)


def oublier_fusion(conn, genius_id, titre: str | None, album: str | None) -> int:
    """Retire la consigne d'une fusion DÉFAITE, dans la transaction de l'appelant :
    sinon le prochain import refondrait la fiche rendue. Rend le nombre retiré."""
    from sqlalchemy import text

    cles = {_cle_fiche({"titre": titre, "album": album})}
    if genius_id is not None:
        cles.add(_cle_fiche({"genius_id": genius_id}))
    return sum(
        conn.execute(
            text("DELETE FROM corrections WHERE action = 'fusionner_dans' AND cle_fiche = :c"),
            {"c": cle},
        ).rowcount
        for cle in cles
    )


def memoriser_contenus(artiste: str, contenant: dict, contenus: list[dict]) -> list[dict]:
    """Consigne À LA MAIN les fiches que `contenant` contient (action
    `contient` de la table `corrections`, exportée avec les décisions) :
    l'union avec ce qui était déjà décidé, dans l'ordre. Rend la liste
    consignée. Une fiche contenue encore absente y reste désignée, en attente :
    elle sera liée quand elle existera, jamais créée."""
    if moteur is None:
        raise RuntimeError("aucune base ouverte (construire un DataManager d'abord)")
    from datetime import datetime

    from sqlalchemy import text

    with moteur.begin() as conn:
        brut = conn.execute(
            text(
                "SELECT valeur FROM corrections WHERE cle_fiche = :cle AND artiste = :artiste "
                "AND action = 'contient'"
            ),
            {"cle": _cle_fiche(contenant), "artiste": artiste},
        ).scalar()
        deja = json.loads(brut) if brut else []
        liste = deja + [d for d in contenus if d not in deja]
        if liste == deja:
            return liste
        if brut is not None:
            conn.execute(
                text(
                    "UPDATE corrections SET valeur = :valeur WHERE cle_fiche = :cle "
                    "AND artiste = :artiste AND action = 'contient'"
                ),
                {
                    "valeur": json.dumps(liste, ensure_ascii=False, sort_keys=True),
                    "cle": _cle_fiche(contenant),
                    "artiste": artiste,
                },
            )
        else:
            _inserer_correction(
                conn,
                artiste,
                contenant,
                "contient",
                liste,
                datetime.now().isoformat(timespec="seconds"),
            )
    return liste


def remplacer_correction(artiste: str, fiche: dict, action: str, valeur) -> bool:
    """Remplace la VALEUR d'une correction déjà consignée (`fiche` : sa
    désignation) — une décision humaine qui change d'avis. La migration du
    fichier est additive (`INSERT OR IGNORE`) : sans ce geste, l'original
    désigné du live « Come Again (feat. Big Red) » ne pouvait pas passer de la
    version studio au remix avec Big Red (2026-11-19). Rend False si aucune
    correction de cette action n'est consignée pour la fiche."""
    if moteur is None:
        raise RuntimeError("aucune base ouverte (construire un DataManager d'abord)")
    if action not in ACTIONS:
        raise ValueError(f"Action de correction inconnue : {action!r}")
    from datetime import datetime

    from sqlalchemy import text

    with moteur.begin() as conn:
        n = conn.execute(
            text(
                "UPDATE corrections SET valeur = :valeur, decide_le = :le "
                "WHERE cle_fiche = :cle AND artiste = :artiste AND action = :action"
            ),
            {
                "valeur": json.dumps(valeur, ensure_ascii=False, sort_keys=True),
                "le": datetime.now().isoformat(timespec="seconds"),
                "cle": _cle_fiche(fiche),
                "artiste": artiste,
                "action": action,
            },
        ).rowcount
    return n == 1


def cle_contenu(contenu) -> str:
    """La valeur d'un refus `contenu` : la fiche contenue, désignée sans clé
    locale (page Genius, sinon titre + album)."""
    return _cle_fiche(designation_de(contenu))


def contenus_refuses(track) -> set[str]:
    """Fiches (`cle_contenu`) que le medley `track` ne contient PAS, décidé à la
    main : la règle des titres joints ne repose plus le lien retiré."""
    return {r["valeur"] for r in _lignes(track, "contenu")}


def memoriser_contenu_refuse(track, contenu, origine: str | None = None) -> bool:
    return _memoriser(track, "contenu", cle_contenu(contenu), origine=origine)


def oublier_contenu_refuse(track, contenu) -> bool:
    return _oublier(track, "contenu", cle_contenu(contenu))


def memoriser_id_refuse(track, spotify_id: str, origine: str | None = None) -> None:
    """Consigne un ID Spotify retiré (panneau « À trancher » à la main, ou une
    règle — `origine` « regle:<code> ») : relu par le gate d'identité
    (`ids_refuses`), sans quoi Kworb ou le scraper le reposeraient au prochain run."""
    _memoriser(track, "id_spotify", spotify_id, origine=origine)


def oublier_id_refuse(track, spotify_id: str) -> bool:
    """Pendant : une correction automatique de l'ID qu'on RÉTABLIT."""
    return _oublier(track, "id_spotify", spotify_id)


def oublier_deezer_refuse(track, deezer_id: int) -> bool:
    """Pendant : un lien Deezer délié par une règle, qu'on RÉTABLIT."""
    return _oublier(track, "id_deezer", int(deezer_id))


def memoriser_deezer_refuse(track, deezer_id: int, origine: str | None = None) -> None:
    """Consigne une piste Deezer DÉLIÉE : relue par les écarts Deezer et le
    provider par morceau (`deezer_refuses`)."""
    _memoriser(track, "id_deezer", int(deezer_id), origine=origine)


def isrcs_refuses(track) -> set[str]:
    """Les ISRC qu'un catalogue sert pour cette fiche à tort : un distributeur le
    réemploie (Vald, Deezer sert à « Compas » celui de « Taga », 2026-11-04)."""
    return {r["valeur"].upper() for r in _lignes(track, "isrc")}


def memoriser_isrc_refuse(track, isrc: str, origine: str | None = None) -> None:
    _memoriser(track, "isrc", str(isrc).strip().upper(), origine=origine)


def oublier_isrc_refuse(track, isrc: str) -> bool:
    return _oublier(track, "isrc", str(isrc).strip().upper())


#: Valeur unique du refus `constat_instrumental` : c'est la PAGE Genius qui se
#: dit instrumentale (« This song is an instrumental »), pas le titre.
CONSTAT_GENIUS = "genius"


def constat_instrumental_refuse(track) -> bool:
    """La page Genius se dit instrumentale à tort : un humain l'a démentie.
    Diam's « Confessions nocturnes - Live 2006 » (avec Vitaa), chantée, que
    Genius marque instrumentale (décision utilisateur 2026-11-12)."""
    return any(r["valeur"] == CONSTAT_GENIUS for r in _lignes(track, "constat_instrumental"))


def memoriser_constat_instrumental_refuse(track, origine: str | None = None) -> None:
    _memoriser(track, "constat_instrumental", CONSTAT_GENIUS, origine=origine)


def oublier_constat_instrumental_refuse(track) -> bool:
    return _oublier(track, "constat_instrumental", CONSTAT_GENIUS)


def memoriser_disque_refuse(
    artiste: str, album_deezer: int, titre: str, origine: str | None = None
) -> bool:
    """Consigne un disque Deezer entier qui n'est pas celui de l'artiste (un
    homonyme sur le même profil : Anton Serra le flûtiste, 2026-11-04). La
    désignation est le disque, pas une fiche : ses fiches n'existent plus, et
    le refus empêche les écarts Deezer de les recréer (`disques_refuses`)."""
    from datetime import datetime

    if moteur is None or not artiste:
        return False
    return _inserer(
        {"titre": titre, "album": None},
        artiste,
        titre,
        None,
        "disque_deezer",
        int(album_deezer),
        datetime.now().isoformat(timespec="seconds"),
        origine=origine,
    )


def disques_refuses(artiste: str | None) -> set[int]:
    """Les disques Deezer refusés pour cet artiste."""
    if moteur is None or not artiste:
        return set()
    from sqlalchemy import text
    from sqlalchemy.exc import SQLAlchemyError

    try:
        with moteur.connect() as conn:
            lignes = conn.execute(
                text("SELECT valeur FROM refus WHERE nature = 'disque_deezer' AND artiste = :a"),
                {"a": artiste},
            ).all()
    except SQLAlchemyError as e:
        logger.warning(f"Refus de disques illisibles : {e} — rien d'appliqué")
        return set()
    return {int(v) for (v,) in lignes}


def oublier_disque_refuse(artiste: str, album_deezer: int) -> bool:
    """Pendant : le disque redevient proposable au prochain run Deezer."""
    if moteur is None:
        return False
    from sqlalchemy import text

    with moteur.begin() as conn:
        return bool(
            conn.execute(
                text(
                    "DELETE FROM refus WHERE nature = 'disque_deezer' AND artiste = :a "
                    "AND valeur = :v"
                ),
                {"a": artiste, "v": str(int(album_deezer))},
            ).rowcount
        )


def cle_album_apple(album_deezer, collection) -> str:
    """La valeur d'un refus `album_apple` : le disque Deezer et l'album Apple."""
    return f"{int(album_deezer)}:{collection}"


def memoriser_album_apple_refuse(
    artiste: str, album_deezer, collection, titre: str, origine: str | None = None
) -> bool:
    """Consigne un album Apple qui n'est PAS celui d'un disque Deezer, bien que
    iTunes le rende pour son code-barres (SCH : l'UPC du single « Loup noir »
    rend « Loup noir (A COLORS SHOW) - Single », 2026-11-14 ; défait le 30/10,
    revenu). Désigné par le disque, comme `disque_deezer` :
    `rattacher_parutions_apple` ne le note plus (`albums_apple_refuses`)."""
    from datetime import datetime

    if moteur is None or not artiste or album_deezer is None:
        return False
    return _inserer(
        {"titre": titre, "album": None},
        artiste,
        titre,
        None,
        "album_apple",
        cle_album_apple(album_deezer, collection),
        datetime.now().isoformat(timespec="seconds"),
        origine=origine,
    )


def albums_apple_refuses(artiste: str | None) -> set[str]:
    """Les `cle_album_apple` refusées pour cet artiste."""
    if moteur is None or not artiste:
        return set()
    from sqlalchemy import text
    from sqlalchemy.exc import SQLAlchemyError

    try:
        with moteur.connect() as conn:
            lignes = conn.execute(
                text("SELECT valeur FROM refus WHERE nature = 'album_apple' AND artiste = :a"),
                {"a": artiste},
            ).all()
    except SQLAlchemyError as e:
        logger.warning(f"Refus d'albums Apple illisibles : {e} — rien d'appliqué")
        return set()
    return {v for (v,) in lignes}


def oublier_album_apple_refuse(artiste: str, album_deezer, collection) -> bool:
    """Pendant : l'album Apple pourra de nouveau être noté sur ce disque."""
    if moteur is None:
        return False
    from sqlalchemy import text

    with moteur.begin() as conn:
        return bool(
            conn.execute(
                text(
                    "DELETE FROM refus WHERE nature = 'album_apple' AND artiste = :a "
                    "AND valeur = :v"
                ),
                {"a": artiste, "v": cle_album_apple(album_deezer, collection)},
            ).rowcount
        )


def memoriser_disque_accepte(artiste: str, album_deezer: int, titre: str) -> bool:
    """Le pendant OUI du refus de disque : un disque Deezer que l'humain a
    reconnu comme celui de l'artiste, bien qu'aucune fiche n'ait de page Genius
    ni d'ID Spotify (Médine, *Enfants du Destin (Acoustic)*, 2026-11-14). La
    famille d'audit `disque_homonyme` ne le montre plus (`disques_acceptes`)."""
    from datetime import datetime

    if moteur is None or not artiste:
        return False
    return _inserer(
        {"titre": titre, "album": None},
        artiste,
        titre,
        None,
        "disque_deezer",
        int(album_deezer),
        datetime.now().isoformat(timespec="seconds"),
        table="acceptations",
    )


def disques_acceptes() -> set[tuple[str, int]]:
    """`{(artiste, album Deezer)}` des disques acceptés à la main (l'audit, qui
    lit la base en sqlite3, a sa propre requête : `audit.disques_acceptes_de`)."""
    from sqlalchemy import text
    from sqlalchemy.exc import SQLAlchemyError

    if moteur is None:
        return set()
    sql = text("SELECT artiste, valeur FROM acceptations WHERE nature = 'disque_deezer'")
    try:
        with moteur.connect() as c:
            lignes = c.execute(sql).all()
    except SQLAlchemyError as e:
        logger.warning(f"Disques acceptés illisibles : {e}")
        return set()
    return {(a, int(v)) for a, v in lignes}


def oublier_disque_accepte(artiste: str, album_deezer: int) -> bool:
    if moteur is None:
        return False
    from sqlalchemy import text

    with moteur.begin() as conn:
        return bool(
            conn.execute(
                text(
                    "DELETE FROM acceptations WHERE nature = 'disque_deezer' AND artiste = :a "
                    "AND valeur = :v"
                ),
                {"a": artiste, "v": str(int(album_deezer))},
            ).rowcount
        )


def memoriser_profil_deezer_refuse(
    artiste: str, profil_deezer: int, nom: str, origine: str | None = None
) -> bool:
    """Consigne un PROFIL Deezer qui n'est pas celui de l'artiste : un homonyme
    (The Graduates 392414, La Confrérie 1706806) ou un profil vide (Delusional
    Thomas 166097197). L'oracle `deezer_identite` l'écarte ; sans autre
    candidat, l'artiste est « pas sur Deezer » et l'étape identité continue sans
    Deezer. Un AUTRE profil apparu plus tard reste candidat (2026-11-14)."""
    from datetime import datetime

    if moteur is None or not artiste:
        return False
    return _inserer(
        {"titre": nom, "album": None},
        artiste,
        nom,
        None,
        "profil_deezer",
        int(profil_deezer),
        datetime.now().isoformat(timespec="seconds"),
        origine=origine,
    )


def profils_deezer_refuses(artiste: str | None) -> set[int]:
    """Les profils Deezer refusés pour cet artiste."""
    if moteur is None or not artiste:
        return set()
    from sqlalchemy import text
    from sqlalchemy.exc import SQLAlchemyError

    try:
        with moteur.connect() as conn:
            lignes = conn.execute(
                text("SELECT valeur FROM refus WHERE nature = 'profil_deezer' AND artiste = :a"),
                {"a": artiste},
            ).all()
    except SQLAlchemyError as e:
        logger.warning(f"Refus de profils Deezer illisibles : {e} — rien d'appliqué")
        return set()
    return {int(v) for (v,) in lignes}


def oublier_profil_deezer_refuse(artiste: str, profil_deezer: int) -> bool:
    """Pendant : le profil redevient candidat au prochain run identité."""
    if moteur is None:
        return False
    from sqlalchemy import text

    with moteur.begin() as conn:
        return bool(
            conn.execute(
                text(
                    "DELETE FROM refus WHERE nature = 'profil_deezer' AND artiste = :a "
                    "AND valeur = :v"
                ),
                {"a": artiste, "v": str(int(profil_deezer))},
            ).rowcount
        )


def memoriser_profil_spotify_refuse(
    artiste: str, profil_spotify: str, nom: str, origine: str | None = None
) -> bool:
    """Consigne un PROFIL Spotify d'artiste qui n'est pas le sien : un homonyme
    (The Classmates 5156YRN7cvcszG3asLPcTF, reprises rock, quand le duo de
    Travis Scott n'est pas sur Spotify, 2026-11-16). Le vote de l'étape
    identité (`update_kworb._vote_artist_spotify_id`) ne le rend plus, ni par
    les voix ni par la recherche par nom ; un AUTRE profil reste candidat."""
    from datetime import datetime

    if moteur is None or not artiste or not profil_spotify:
        return False
    return _inserer(
        {"titre": nom, "album": None},
        artiste,
        nom,
        None,
        "profil_spotify",
        str(profil_spotify).strip(),
        datetime.now().isoformat(timespec="seconds"),
        origine=origine,
    )


def profils_spotify_refuses(artiste: str | None) -> set[str]:
    """Les profils Spotify refusés pour cet artiste."""
    if moteur is None or not artiste:
        return set()
    from sqlalchemy import text
    from sqlalchemy.exc import SQLAlchemyError

    try:
        with moteur.connect() as conn:
            lignes = conn.execute(
                text("SELECT valeur FROM refus WHERE nature = 'profil_spotify' AND artiste = :a"),
                {"a": artiste},
            ).all()
    except SQLAlchemyError as e:
        logger.warning(f"Refus de profils Spotify illisibles : {e} — rien d'appliqué")
        return set()
    return {str(v) for (v,) in lignes}


def oublier_profil_spotify_refuse(artiste: str, profil_spotify: str) -> bool:
    """Pendant : le profil redevient candidat au prochain vote."""
    if moteur is None:
        return False
    from sqlalchemy import text

    with moteur.begin() as conn:
        return bool(
            conn.execute(
                text(
                    "DELETE FROM refus WHERE nature = 'profil_spotify' AND artiste = :a "
                    "AND valeur = :v"
                ),
                {"a": artiste, "v": str(profil_spotify).strip()},
            ).rowcount
        )


def cle_parution(titre: str | None) -> str:
    """La valeur d'un refus `parution` : le titre normalisé du disque (une
    autre édition — « M.A.N (Deluxe) » — est un autre disque)."""
    return normalize_title(titre or "")


def parutions_refusees_de(artiste: str | None, genius_id, titre, album) -> set[str]:
    """Les disques (`cle_parution`) dont la fiche a été SORTIE à la main : aucun
    producteur de parutions ne l'y remet (`_persist_release_observations`).
    Par ENREGISTREMENT (`PAR_ENREGISTREMENT`, 2026-12-06) : le refus posé sur
    une ligne vaut chez ses sœurs, comme le geste qui les délie."""
    from types import SimpleNamespace

    fiche = SimpleNamespace(
        artist=SimpleNamespace(name=artiste), genius_id=genius_id, title=titre, album=album
    )
    return {r["valeur"] for r in _lignes(fiche, "parution")}


def parutions_refusees(track) -> set[str]:
    return {r["valeur"] for r in _lignes(track, "parution")}


def memoriser_parution_refusee(track, titre: str, origine: str | None = None) -> bool:
    """Consigne une fiche sortie d'un disque (panneau « À trancher », 💿
    `hors_du_disque`, 2026-11-11) : sa page Genius l'y range toujours, et sans
    refus la discographie suivante reposerait le lien (« Tulum, México » sur
    M.A.N). À appeler APRÈS le retrait : une fiche sans page se désigne par son
    album, que le retrait peut changer."""
    return _memoriser(
        track, "parution", cle_parution(titre), origine=origine, detail={"titre": titre}
    )


def oublier_parution_refusee(track, titre: str) -> bool:
    """Pendant : la fiche pourra être rangée de nouveau sur ce disque."""
    return _oublier(track, "parution", cle_parution(titre))


def memoriser_apple_refuse(track, apple_music_id, origine: str | None = None) -> None:
    """Consigne un ID Apple Music retiré de la fiche (`clear_track_apple_music_id`).
    Sans refus, seule la date de vérification le retenait, et elle EXPIRE
    (`constat_perime`) : Genius le propose toujours (`apple_music_id_propose`) et
    la fiche iTunes concorde — « Lollipop (French Remix) » de Booba portait la
    piste de « Tha Carter III » (2026-11-09)."""
    _memoriser(track, "id_apple", str(apple_music_id), origine=origine)


def oublier_apple_refuse(track, apple_music_id) -> bool:
    """Pendant : un ID Apple retiré par une règle, qu'on RÉTABLIT."""
    return _oublier(track, "id_apple", str(apple_music_id))


def memoriser_piste_ytm_refusee(track, video_id: str, origine: str | None = None) -> None:
    """Consigne une piste YouTube Music (videoId) qui n'est pas le morceau
    (`scripts/refuser_piste_ytm.py`) : la recherche de paroles ne la reprend
    plus (`pistes_ytm_refusees`)."""
    _memoriser(track, "piste_ytm", str(video_id), origine=origine)


def oublier_piste_ytm_refusee(track, video_id: str) -> bool:
    """Pendant : la piste YTM refusée qu'on RÉTABLIT."""
    return _oublier(track, "piste_ytm", str(video_id))


def memoriser_discogs_refuse(track, discogs_id: int, origine: str | None = None) -> None:
    """Consigne un disque Discogs retiré de la fiche (`clear_track_discogs_release`) :
    relu par la recherche Discogs (`discogs_refuses`), qui sinon reprendrait la
    même piste au prochain run."""
    _memoriser(track, "id_discogs", int(discogs_id), origine=origine)


def oublier_discogs_refuse(track, discogs_id: int) -> bool:
    """Pendant : le disque peut de nouveau être rapproché (le run suivant le relit)."""
    return _oublier(track, "id_discogs", int(discogs_id))


def memoriser_credit_refuse(track, nom: str, role: str) -> None:
    """Consigne un crédit retiré : `save_track` ne l'écrit plus (`credits_refuses`)."""
    _memoriser(track, "credit", {"nom": nom, "role": role})


def cle_certif(entree: dict) -> tuple:
    """PUR. L'identité d'une certification rattachée : organisme, titre certifié,
    palier, date — ce qui la distingue d'une autre certif du même titre."""
    return (
        (entree.get("body") or "").strip().upper(),
        normalize_title(entree.get("title") or ""),
        (entree.get("certification") or "").strip().casefold(),
        str(entree.get("certification_date") or "")[:10],
    )


def _sous_entree_certif(entree: dict) -> dict:
    return {k: entree.get(k) for k in ("body", "title", "certification", "certification_date")}


def certifs_refusees(track) -> set[tuple]:
    """Certifications retirées À LA MAIN de cette fiche (panneau « À trancher ») :
    `apply_certifications` ne les rattache plus, sans quoi le matcher les
    reposerait au prochain « Appliquer les certifs ». PAR ARTISTE."""
    return {tuple(json.loads(r["valeur"])) for r in _lignes(track, "certif")}


def memoriser_certif_refusee(track, entree: dict, origine: str | None = None) -> None:
    _memoriser(track, "certif", _sous_entree_certif(entree), origine=origine)


def oublier_certif_refusee(track, entree: dict) -> bool:
    return _oublier(track, "certif", _sous_entree_certif(entree))


def videos_refusees(track) -> set[str]:
    """Vidéos rejetées À LA MAIN (✖️ de la fiche ou du panneau) : ni Genius, ni la
    recherche, ni le canal YTM ne les rattachent plus à cette fiche (2026-09-27 —
    avant, le run discographie reposait le lien Genius rejeté)."""
    return {r["valeur"] for r in _lignes(track, "video")}


#: Origine du refus que pose la règle « lien mort » du panneau.
ORIGINE_VIDEO_MORTE = "regle:video_morte"


def videos_mortes_retirees(track) -> set[str]:
    """Liens retirés parce que YouTube n'a plus la vidéo (`regle:video_morte`)."""
    return {r["valeur"] for r in _lignes(track, "video") if r["origine"] == ORIGINE_VIDEO_MORTE}


def videos_refusees_des_lignes(conn, track_ids: list[int]) -> dict[int, set[str]]:
    """`{track_id: vidéos refusées}` lus DANS la transaction de l'appelant
    (`track_soeurs.unir_videos`)."""
    refus = _refus_des_lignes(conn, track_ids, "video")
    return {tid: {r["valeur"] for r in lignes} for tid, lignes in refus.items()}


def credits_refuses_des_lignes(conn, track_ids: list[int]) -> dict[int, set[tuple[str, str]]]:
    """`{track_id: clés de `_cles_de_credits_refuses`}` lus DANS la transaction
    de l'appelant (`track_soeurs._unir_credits`)."""
    refus = _refus_des_lignes(conn, track_ids, "credit")
    return {tid: _cles_de_credits_refuses(lignes) for tid, lignes in refus.items()}


def _refus_des_lignes(conn, track_ids: list[int], nature: str) -> dict[int, list]:
    """`{track_id: lignes de refus de cette nature}` : même désignation que
    `_lignes`, un refus par page Genius vaut chez tout artiste, un refus par
    titre + album pour la fiche de cet artiste seulement."""
    from sqlalchemy import text

    if not track_ids:
        return {}
    marques = ", ".join(f":i{n}" for n in range(len(track_ids)))
    fiches = (
        conn.execute(
            text(
                "SELECT t.id, t.title, t.album, t.genius_id, a.name AS artiste FROM tracks t "  # noqa: S608
                f"LEFT JOIN artists a ON a.id = t.artist_id WHERE t.id IN ({marques})"
            ),
            {f"i{n}": tid for n, tid in enumerate(track_ids)},
        )
        .mappings()
        .all()
    )
    resultat: dict[int, list] = {f["id"]: [] for f in fiches}
    gids = {f["genius_id"] for f in fiches if f["genius_id"] is not None}
    noms = {f["artiste"] for f in fiches if f["artiste"]}
    if not gids and not noms:
        return resultat
    params = {f"g{n}": int(g) for n, g in enumerate(sorted(gids))}
    params.update({f"a{n}": a for n, a in enumerate(sorted(noms))})
    portee = " OR ".join(
        [
            *(
                ["genius_id IN (" + ", ".join(f":g{n}" for n in range(len(gids))) + ")"]
                if gids
                else []
            ),
            *(
                [
                    "(genius_id IS NULL AND artiste IN ("
                    + ", ".join(f":a{n}" for n in range(len(noms)))
                    + "))"
                ]
                if noms
                else []
            ),
        ]
    )
    lignes = (
        conn.execute(
            text(
                "SELECT genius_id, artiste, titre, album, valeur, detail FROM refus "  # noqa: S608
                f"WHERE nature = :nature AND ({portee})"
            ),
            {**params, "nature": nature},
        )
        .mappings()
        .all()
    )
    for r in lignes:
        for f in fiches:
            if r["genius_id"] is not None:
                vise = f["genius_id"] is not None and int(r["genius_id"]) == int(f["genius_id"])
            else:
                vise = r["artiste"] == f["artiste"] and designe(
                    {"titre": r["titre"], "album": r["album"]},
                    genius_id=f["genius_id"],
                    titre=f["title"],
                    album=f["album"],
                )
            if vise:
                resultat[f["id"]].append(r)
    return resultat


def memoriser_video_refusee(track, video_id: str, origine: str | None = None) -> None:
    _memoriser(track, "video", video_id, origine=origine)


def oublier_video_refusee(track, video_id: str) -> bool:
    """Pendant : une vidéo retirée par une règle, qu'on RÉTABLIT."""
    return _oublier(track, "video", video_id)


def memoriser_compteur_refuse(
    track, spotify_id: str, origine: str | None = None, porteuse: str | None = None
) -> None:
    """`porteuse` : le titre de la fiche qui compte le compteur, montré par la
    fiche (« Compté sur … ») et qui la tient pour complète."""
    _memoriser(
        track,
        "compteur_spotify",
        spotify_id,
        origine=origine,
        detail={"porteuse": porteuse} if porteuse else None,
    )


def comptes_ailleurs(tracks) -> dict[int, str]:
    """`{track_id: titre de la fiche porteuse}` des fiches dont l'ID Spotify
    PRINCIPAL a son compteur compté ailleurs (règle 2a) — une requête pour
    toute la discographie. Sans titre gardé : « une autre fiche »."""
    if moteur is None:
        return {}
    from sqlalchemy import text
    from sqlalchemy.exc import SQLAlchemyError

    try:
        with moteur.connect() as conn:
            lignes = (
                conn.execute(
                    text(
                        "SELECT genius_id, artiste, titre, album, valeur, detail FROM refus "
                        "WHERE nature = 'compteur_spotify'"
                    )
                )
                .mappings()
                .all()
            )
    except SQLAlchemyError as e:
        logger.warning(f"Refus de compteur illisibles : {e} — rien d'appliqué")
        return {}
    sortie = {}
    for t in tracks:
        if not t.spotify_id:
            continue
        for r in lignes:
            if r["valeur"] != _cle("compteur_spotify", t.spotify_id):
                continue
            if r["genius_id"] is not None:
                vise = t.genius_id is not None and int(r["genius_id"]) == int(t.genius_id)
            else:
                vise = r["artiste"] == (t.artist.name if t.artist else None) and designe(
                    {"titre": r["titre"], "album": r["album"]},
                    genius_id=t.genius_id,
                    titre=t.title,
                    album=t.album,
                )
            if vise:
                detail = json.loads(r["detail"]) if r["detail"] else {}
                sortie[t.id] = detail.get("porteuse") or "une autre fiche"
                break
    return sortie


def oublier_compteur_refuse(track, spotify_id: str) -> bool:
    return _oublier(track, "compteur_spotify", spotify_id)


def pages_songbpm_refusees(track) -> set[str]:
    """Pages SongBPM (chemins, `cle_page_songbpm`) dont les mesures ont été
    retirées de la fiche : le scraper ne les reprend plus (Kid Cudi
    « Dangerous », Diam's « Suzy » lue sur « Suzy 2003 », 2026-10-27)."""
    return {r["valeur"] for r in _lignes(track, "page_songbpm")}


def memoriser_page_songbpm_refusee(track, page: str, origine: str | None = None) -> bool:
    return _memoriser(track, "page_songbpm", cle_page_songbpm(page), origine=origine)


def oublier_page_songbpm_refusee(track, page: str) -> bool:
    return _oublier(track, "page_songbpm", cle_page_songbpm(page))


# ── La MESURE SongBPM refusée champ par champ (nature `mesure_songbpm`) ─────
#
# Refuser la page ne suffit pas : aucune page SongBPM n'était gardée avant le
# 2026-10-27 (`CHAMP_PAGE_SONGBPM`), et une COUPE du morceau (« Extrait ULTRA »,
# « Jesus Walks Snippet ») a le tempo de la page mais pas sa durée — décision
# utilisateur 2026-10-30. Le refus désigne donc les VALEURS : `{champ: valeur}`
# (« duration=167 », ou toute la mesure « bpm=84;duration=155;key=10;mode=0 »).
# Une page qui sert TOUTES ces valeurs les perd ; une autre page, ou une autre
# mesure, passe. Lu par le fournisseur SongBPM (`SongBpmProvider`), seul
# producteur de la source.

#: Champs de mesure SongBPM qu'un refus peut viser.
CHAMPS_MESURE_SONGBPM = ("bpm", "key", "mode", "duration")


def _valeur_de_mesure(valeur) -> str:
    """PUR. Une valeur de mesure comparable, d'où qu'elle vienne (« 84 », 84,
    84.0 → « 84 » ; 84.5 → « 84.5 »)."""
    texte = str(valeur).strip()
    try:
        nombre = float(texte)
    except ValueError:
        return texte
    return str(int(nombre)) if nombre.is_integer() else str(round(nombre, 2))


def cle_mesure_songbpm(mesures: dict) -> str:
    """PUR. La clé d'un refus de mesure : « champ=valeur » triés, joints par
    « ; », les champs vides omis. Vide si rien n'est refusable."""
    return ";".join(
        f"{c}={_valeur_de_mesure(mesures[c])}"
        for c in sorted(mesures)
        if c in CHAMPS_MESURE_SONGBPM and mesures[c] not in (None, "")
    )


def mesure_de_cle(cle: str) -> dict[str, str]:
    paires = (p.split("=", 1) for p in (cle or "").split(";") if "=" in p)
    return {c: v for c, v in paires}


def mesures_songbpm_refusees(track) -> list[dict[str, str]]:
    """Les mesures SongBPM refusées pour la fiche (et ses sœurs), chacune
    `{champ: valeur}`."""
    return [m for r in _lignes(track, "mesure_songbpm") if (m := mesure_de_cle(r["valeur"]))]


def champs_songbpm_refuses(refusees, mesures: dict) -> set[str]:
    """PUR. Les champs de `mesures` (ce que sert une page) qu'un refus écarte :
    ceux d'un refus dont la page sert TOUTES les valeurs."""
    lues = {c: _valeur_de_mesure(v) for c, v in mesures.items() if v not in (None, "")}
    ecartes: set[str] = set()
    for refus in refusees or ():
        if refus and all(lues.get(c) == v for c, v in refus.items()):
            ecartes |= set(refus)
    return ecartes


def memoriser_mesure_songbpm_refusee(
    track, mesures: dict, origine: str | None = None, page: str | None = None
) -> bool:
    detail = {"page": cle_page_songbpm(page)} if page and cle_page_songbpm(page) else None
    return _memoriser(
        track, "mesure_songbpm", cle_mesure_songbpm(mesures), origine=origine, detail=detail
    )


def oublier_mesure_songbpm_refusee(track, mesures: dict) -> bool:
    return _oublier(track, "mesure_songbpm", cle_mesure_songbpm(mesures))


#: Champ d'observation (source `getsongbpm`, DÉCLARÉ, jamais arbitré) : l'ID de
#: la chanson GetSongBPM d'où viennent les mesures — le pendant de
#: `CHAMP_PAGE_SONGBPM` (2026-10-29, Diam's « Suzy » aux mesures de « Suzy 2003 »).
CHAMP_PAGE_GETSONGBPM = "getsongbpm_page"


def pages_getsongbpm_refusees(track) -> set[str]:
    """IDs de chansons GetSongBPM dont les mesures ont été retirées de la fiche :
    le client ne les reprend plus (`GetSongBPMFetcher._select_hit`)."""
    return {r["valeur"] for r in _lignes(track, "page_getsongbpm")}


def memoriser_page_getsongbpm_refusee(track, song_id, origine: str | None = None) -> bool:
    return _memoriser(track, "page_getsongbpm", str(song_id or "").strip(), origine=origine)


def oublier_page_getsongbpm_refusee(track, song_id) -> bool:
    return _oublier(track, "page_getsongbpm", str(song_id or "").strip())


def pages_getsongbpm_des_observations(observations) -> list[str]:
    """PUR. Les chansons GetSongBPM que portent ces observations, sans doublon."""
    vues: list[str] = []
    for o in observations or ():
        champ, valeur = (
            (o.get("field"), o.get("value")) if isinstance(o, dict) else (o.field, o.value)
        )
        if champ == CHAMP_PAGE_GETSONGBPM and valeur and str(valeur) not in vues:
            vues.append(str(valeur))
    return vues


def pages_des_observations(observations) -> list[str]:
    """PUR. Les pages SongBPM que portent ces observations (dicts retirés ou
    objets), sans doublon, dans l'ordre."""
    vues: list[str] = []
    for o in observations or ():
        champ, valeur = (
            (o.get("field"), o.get("value")) if isinstance(o, dict) else (o.field, o.value)
        )
        if champ == CHAMP_PAGE_SONGBPM and valeur and valeur not in vues:
            vues.append(valeur)
    return vues


def refuser_pages_retirees(track, observations, origine: str | None = None) -> int:
    """Consigne le refus de chaque page SongBPM — ou chanson GetSongBPM — qu'un
    retrait de mesures vient d'emporter. Rend le nombre de refus posés."""
    return sum(
        bool(memoriser_page_songbpm_refusee(track, p, origine=origine))
        for p in pages_des_observations(observations)
    ) + sum(
        bool(memoriser_page_getsongbpm_refusee(track, p, origine=origine))
        for p in pages_getsongbpm_des_observations(observations)
    )


def empreinte_lrc(lrc: str | None) -> str:
    """PUR. L'identité d'un LRC : son TEXTE (espaces normalisés), pas sa source —
    la même source peut servir plus tard un autre LRC, qui ne doit pas être
    bloqué par le refus du premier."""
    import hashlib
    import re

    return hashlib.sha1(re.sub(r"\s+", " ", (lrc or "").strip()).encode("utf-8")).hexdigest()[:16]


def lrc_refuses(track) -> set[str]:
    """Empreintes des LRC retirés À LA MAIN : le résolveur ne les retient plus."""
    return {r["valeur"] for r in _lignes(track, "lrc")}


def memoriser_lrc_refuse(track, lrc: str, origine: str | None = None) -> None:
    _memoriser(track, "lrc", empreinte_lrc(lrc), origine=origine)


def oublier_lrc_refuse(track, lrc: str) -> bool:
    return _oublier(track, "lrc", empreinte_lrc(lrc))


def paroles_refusees(track) -> set[str]:
    """Empreintes (même calcul que les LRC : le TEXTE, espaces normalisés) des
    paroles de SECOURS retirées à la main : le résolveur ne les reprend plus —
    A2H « Pardonne moi » portait celles de « Pardonnez-moi » (2026-10-12)."""
    return {r["valeur"] for r in _lignes(track, "paroles")}


def memoriser_paroles_refusees(track, texte: str) -> None:
    _memoriser(track, "paroles", empreinte_lrc(texte))


# ── Verser les refus de `fiches.json` dans la base ────────────────────────────


def _valeurs_de(cle: str, brut) -> list:
    """Les valeurs d'une clé `retirer_*` du fichier (une liste, ou un seul
    élément pour `retirer_lien_youtube`)."""
    if brut in (None, "", []):
        return []
    valeurs = brut if isinstance(brut, list) else [brut]
    if cle == "retirer_certifs":
        return [_sous_entree_certif(v) for v in valeurs]
    return valeurs


def migrer_refus_vers_la_base() -> dict[str, int]:
    """Verse dans la table `refus` les clés `retirer_*` de `fiches.json`, puis
    les RETIRE du fichier (décision utilisateur 2026-10-12 : une seule source de
    vérité) — une copie horodatée du fichier est gardée à côté. Une entrée qui
    ne garde que sa désignation disparaît. IDEMPOTENT : sans clé `retirer_*`,
    rien n'est écrit. Sert la migration initiale ET le script de saisie à la
    main (`appliquer_corrections_fiches`), où l'on peut encore écrire un refus
    dans le fichier. Rend `{nature: refus versés}`."""
    if moteur is None:
        raise RuntimeError("aucune base ouverte (construire un DataManager d'abord)")
    donnees = _relire_pour_ecrire()
    if not donnees:
        return {}
    a_verser = [
        (artiste, entree, cle)
        for artiste, entrees in donnees.items()
        for entree in entrees
        for cle in NATURES
        if entree.get(cle)
    ]
    if not a_verser:
        return {}
    import shutil
    from datetime import datetime

    maintenant = datetime.now()
    copie = FICHIER.with_name(f"{FICHIER.stem}.avant_refus_{maintenant:%Y%m%d_%H%M%S}.json")
    shutil.copy2(FICHIER, copie)
    comptes: dict[str, int] = {}
    with moteur.begin() as conn:
        for artiste, entree, cle in a_verser:
            designation = entree.get("fiche") or {}
            for valeur in _valeurs_de(cle, entree[cle]):
                nature = NATURES[cle]
                if _inserer(
                    designation,
                    artiste,
                    designation.get("titre"),
                    designation.get("album"),
                    nature,
                    valeur,
                    maintenant.isoformat(timespec="seconds"),
                    conn=conn,
                ):
                    comptes[nature] = comptes.get(nature, 0) + 1
    for _artiste, entree, cle in a_verser:
        entree.pop(cle, None)
    for artiste in list(donnees):
        donnees[artiste] = [e for e in donnees[artiste] if set(e) - {"fiche"}]
        if not donnees[artiste]:
            del donnees[artiste]
    ecrire_atomique(FICHIER, donnees, fin="\n")
    logger.info(f"🗂️ Refus versés en base : {comptes} (copie du fichier : {copie.name})")
    return comptes


# ── Les CORRECTIONS, en base (table `corrections`, e49 — chantier C lot 3) ─────

#: Les actions d'une entrée que la table garde (les `retirer_*` sont des refus,
#: table `refus`).
ACTIONS = (
    "supprimer",
    "fusionner_dans",
    "departager_id_avec",
    "lien_youtube",
    "inedit",
    "version_de",
    "cover_de",
    "remix_de",
    "sample_de",
    "contient",
    "tiers",
)


def corrections_en_base() -> dict[str, list[dict]]:
    """`{artiste: [entrée, …]}` reconstruit depuis la table, une entrée par fiche
    désignée (ses actions réunies), dans l'ordre où elles ont été décidées.
    Sans base ouverte, ou illisible : rien (c'est dit au log)."""
    if moteur is None:
        return {}
    from sqlalchemy import text
    from sqlalchemy.exc import SQLAlchemyError

    try:
        with moteur.connect() as conn:
            lignes = conn.execute(
                text("SELECT artiste, fiche, action, valeur FROM corrections ORDER BY id")
            ).all()
    except SQLAlchemyError as e:
        logger.warning(f"Corrections illisibles en base : {e} — aucune appliquée")
        return {}
    donnees: dict[str, list[dict]] = {}
    index: dict[tuple[str, str], dict] = {}
    for artiste, fiche, action, valeur in lignes:
        cle = (artiste, fiche)
        if cle not in index:
            index[cle] = {"fiche": json.loads(fiche)}
            donnees.setdefault(artiste, []).append(index[cle])
        index[cle][action] = json.loads(valeur)
    return donnees


def oublier_correction(artiste: str, fiche: dict, action: str) -> bool:
    """Retire une correction consignée devenue FAUSSE (une décision humaine
    inversée). Sans ce geste, le rejeu l'applique de nouveau : « New God Flow »
    → « New God Flow.1 » (2026-10-12, inversée le 31/10) a absorbé le 2026-11-24
    la fiche créée à la main le 22/11. Rend False si elle n'était pas là."""
    if moteur is None:
        raise RuntimeError("aucune base ouverte (construire un DataManager d'abord)")
    from sqlalchemy import text

    with moteur.begin() as conn:
        return bool(
            conn.execute(
                text(
                    "DELETE FROM corrections "
                    "WHERE cle_fiche = :cle AND artiste = :artiste AND action = :action"
                ),
                {"cle": _cle_fiche(fiche), "artiste": artiste, "action": action},
            ).rowcount
        )


def date_de_correction(artiste: str, fiche: dict, action: str):
    """Quand la correction a été consignée (texte ISO), ou None : encore dans le
    fichier de saisie, elle vient d'être décidée."""
    if moteur is None:
        return None
    from sqlalchemy import text

    with moteur.connect() as conn:
        return conn.execute(
            text(
                "SELECT decide_le FROM corrections "
                "WHERE cle_fiche = :cle AND artiste = :artiste AND action = :action"
            ),
            {"cle": _cle_fiche(fiche), "artiste": artiste, "action": action},
        ).scalar()


def _inserer_correction(conn, artiste: str, designation: dict, action: str, valeur, le) -> bool:
    from sqlalchemy import text

    return bool(
        conn.execute(
            text(
                "INSERT OR IGNORE INTO corrections (cle_fiche, genius_id, artiste, fiche, "
                "action, valeur, decide_le) VALUES (:cle, :gid, :artiste, :fiche, :action, "
                ":valeur, :le)"
            ),
            {
                "cle": _cle_fiche(designation),
                "gid": designation.get("genius_id"),
                "artiste": artiste,
                "fiche": json.dumps(designation, ensure_ascii=False, sort_keys=True),
                "action": action,
                "valeur": json.dumps(valeur, ensure_ascii=False, sort_keys=True),
                "le": le,
            },
        ).rowcount
    )


def migrer_corrections_vers_la_base() -> dict[str, int]:
    """Verse dans la table `corrections` les actions de `fiches.json` (hors
    refus), puis les RETIRE du fichier — même règle que les refus (décision
    utilisateur 2026-10-12) : copie horodatée gardée à côté, une entrée réduite
    à sa désignation disparaît. IDEMPOTENT. Rend `{action: lignes versées}`.

    Une clé inconnue reste dans le fichier (rien ne se perd en silence)."""
    if moteur is None:
        raise RuntimeError("aucune base ouverte (construire un DataManager d'abord)")
    donnees = _relire_pour_ecrire()
    if not donnees:
        return {}
    a_verser = [
        (artiste, entree, action)
        for artiste, entrees in donnees.items()
        for entree in entrees
        for action in ACTIONS
        if action in entree
    ]
    if not a_verser:
        return {}
    import shutil
    from datetime import datetime

    maintenant = datetime.now()
    copie = FICHIER.with_name(f"{FICHIER.stem}.avant_corrections_{maintenant:%Y%m%d_%H%M%S}.json")
    shutil.copy2(FICHIER, copie)
    comptes: dict[str, int] = {}
    with moteur.begin() as conn:
        for artiste, entree, action in a_verser:
            if _inserer_correction(
                conn,
                artiste,
                entree.get("fiche") or {},
                action,
                entree[action],
                maintenant.isoformat(timespec="seconds"),
            ):
                comptes[action] = comptes.get(action, 0) + 1
    for _artiste, entree, action in a_verser:
        entree.pop(action, None)
    for artiste in list(donnees):
        donnees[artiste] = [e for e in donnees[artiste] if set(e) - {"fiche"}]
        if not donnees[artiste]:
            del donnees[artiste]
    ecrire_atomique(FICHIER, donnees, fin="\n")
    logger.info(f"🗂️ Corrections versées en base : {comptes} (copie du fichier : {copie.name})")
    return comptes
