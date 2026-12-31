"""Lignes SŒURS : un enregistrement, plusieurs lignes, une seule vérité.

`UNIQUE(title, artist_id)` fait qu'un même **enregistrement** existe une fois par
artiste crédité — le morceau chez son auteur, la ligne « feat » chez l'invité.
Ces lignes étaient enrichies INDÉPENDAMMENT : le travail se faisait deux fois et
les copies divergeaient. Mesuré le 2026-09-08 : « Grünt #33 » portait 36 crédits,
les paroles et les streams chez Swing, et **0 crédit, 0 parole, 0 observation**
chez Isha ; 854 morceaux sur 300 artistes seraient dupliqués rien qu'en ajoutant
leurs artistes principaux, dont 394 déjà enrichis — 4 713 lignes de crédits à
re-scraper pour rien.

**La clé est `genius_id`**, qui identifie l'ENREGISTREMENT là où `tracks.id`
identifie la ligne d'un artiste. Vérifié : une variante (radio edit, live,
acoustique) porte un `genius_id` DIFFÉRENT — sur 10 familles « socle + variante »
chez un même artiste, une seule le partage, et c'est un vrai doublon.

**La règle tient en une phrase :**

    La propagation ne transporte que ce qui est RENSEIGNÉ.
    Elle ne vide jamais une sœur.

C'est ce qui rend l'ordre d'écriture inoffensif. Deux sœurs sont remplies par des
déclenchements différents (import, enrichissement, run de streams) ; sans cette
règle, la PREMIÈRE qui écrit fixerait la valeur commune et un save pauvre
effacerait ce que les autres savaient. Là où un arbitre existe, c'est lui qui
tranche et non l'ordre : `_aligner_lien_youtube` pour le lien YouTube,
`reconcile_spotify_streams` pour les streams, les observations pour l'audio, les
paroles et — depuis le lot B — la durée, la date et l'ISRC.
"""

import json

from src.utils.logger import get_logger
from src.utils.youtube_utils import extract_video_id

logger = get_logger(__name__)

#: Colonnes qui décrivent l'ENREGISTREMENT : elles valent pour toutes les lignes.
#: Les identifiants externes en font partie — c'est le même enregistrement chez
#: Spotify, Deezer ou Discogs, quel que soit l'artiste sous lequel on le regarde.
COLONNES_PARTAGEES = (
    "genre",
    "spotify_id",
    "spotify_id_checked_at",
    "spotify_page_title",
    "discogs_id",
    "deezer_id",
    "deezer_checked_at",
    "deezer_url",
    "apple_music_id",
    "apple_music_checked_at",
    # Même page Genius (la clé des sœurs est `genius_id`) : même détail lu.
    "genius_detail_checked_at",
    "explicit_lyrics",
    "genius_url",
    "youtube_url",
    "youtube_url_source",
    "yt_thumbnail_path",
    "cover_path",
    "anecdotes",
    "relationships",
    "lyrics",
    "lyrics_scraped_at",
    "lyrics_source",
    "has_lyrics",
    "instrumental",
    # e34 : « pas encore sorti » décrit l'ENREGISTREMENT, pas le contexte d'un
    # artiste — les deux lignes d'un même inédit le sont toutes les deux.
    "unreleased",
    "lyrics_synced",
    "lyrics_synced_source",
    "lyrics_synced_confidence",
    "youtube_video_kind",
    "youtube_video_views",
    "youtube_video_views_updated",
    # `duration`, `release_date` et `isrc` sont propagés par leurs OBSERVATIONS
    # (lot B) : la colonne n'est que la matérialisation du verdict. Les lister
    # ici en plus ne ferait pas de mal, mais ferait deux chemins pour une même
    # donnée — et c'est ainsi qu'on finit avec deux vérités.
)

#: Colonnes de CONTEXTE : elles décrivent la ligne d'UN artiste, pas
#: l'enregistrement. Vérifié empiriquement — elles divergent réellement
#: (`is_featuring` sur 5 familles, `primary_artist_name` sur 6, `track_number`
#: sur 3) : « À la base » est un feat chez Flynt et un morceau principal chez A2H.
#:
#: Les CERTIFICATIONS n'y sont pas par accident : elles ont un écrivain dédié qui
#: les RECALCULE par artiste (`certification_enricher.apply_certifications`, dont
#: `_extra_artists` fait déjà remonter la certif du principal sur la ligne du
#: feat). Les partager entrerait en conflit avec ce recalcul — et l'incident du
#: 2026-09-06 (20 rattachements fautifs) venait d'une attribution trop généreuse.
COLONNES_DE_CONTEXTE = (
    "title",
    "artist_id",
    "album",
    "album_override",
    "track_number",
    "is_featuring",
    "primary_artist_name",
    "secondary_role",
    "last_scraped",
    "certifications",
    "album_certifications",
    # Les streams ne sont pas propagés EN COLONNE : on propage leurs
    # observations, et chaque ligne ré-arbitre. Le verdict est alors identique
    # partout sans qu'on ait eu à désigner un gagnant.
    "spotify_streams",
    "spotify_daily_streams",
    "spotify_streams_updated",
    "ytm_streams",
    "ytm_streams_updated",
)


def _est_vide(valeur) -> bool:
    """« Renseigné » au sens de la règle : ni NULL, ni chaîne vide.

    `0` et `False` sont des VALEURS — « Deezer dit que ce morceau n'est pas
    explicite » n'est pas « on n'a pas regardé ». Les confondre est l'erreur
    qu'e17 a réparée pour l'identifiant Spotify.
    """
    return valeur is None or valeur == ""


def ids_soeurs(conn, track_id: int, genius_id) -> tuple[list[int], list[int]]:
    """Les autres lignes du même enregistrement → `(jumelles, doublons)`.

    Deux situations que le même `genius_id` recouvre, et qui appellent des
    gestes OPPOSÉS :

    · **artistes différents** → lignes JUMELLES, à synchroniser. En fusionner
      deux serait une faute : elles vivent sous deux artistes, en supprimer une
      amputerait la discographie de l'un des deux.
    · **même artiste** → vrai DOUBLON, à fusionner à la main. On le SIGNALE, on
      n'y touche pas.

    Et voici l'effet pervers que ce partage rendrait possible : aujourd'hui les
    deux lignes d'un doublon DIVERGENT, et cette divergence est justement
    l'indice qui le trahit. Après synchronisation elles paraîtraient complètes et
    identiques — **le doublon deviendrait invisible**. D'où la séparation ici, et
    le signalement.

    Sans page Genius (`genius_id` NULL), l'enregistrement se reconnaît à ses
    identifiants : `_jumelles_sans_page`.
    """
    if genius_id is None or genius_id == "":
        return _jumelles_sans_page(conn, track_id), []
    from sqlalchemy import text

    lignes = (
        conn.execute(
            text(
                "SELECT t.id, t.artist_id FROM tracks t WHERE t.genius_id = :gid AND t.id != :tid"
            ),
            {"gid": genius_id, "tid": track_id},
        )
        .mappings()
        .all()
    )
    if not lignes:
        return [], []

    mien = conn.execute(
        text("SELECT artist_id FROM tracks WHERE id = :tid"), {"tid": track_id}
    ).scalar()
    jumelles = [r["id"] for r in lignes if r["artist_id"] != mien]
    doublons = [r["id"] for r in lignes if r["artist_id"] == mien]
    if doublons:
        logger.warning(
            f"🔀 Doublon INTRA-ARTISTE sur genius_id={genius_id} : "
            f"morceaux {[track_id, *doublons]} — à fusionner à la main, "
            f"le partage ne les touche pas (il rendrait le doublon invisible)"
        )
    return jumelles, doublons


#: Deux lignes SANS page (`a`, `b`) d'un même enregistrement : même ISRC ET même ID
#: Deezer, chez deux artistes. Deux ID Spotify différents : à l'humain d'abord, les unir
#: en choisirait un seul.
SQL_MEME_ENREGISTREMENT_SANS_PAGE = (
    "a.genius_id IS NULL AND b.genius_id IS NULL AND a.artist_id <> b.artist_id "
    "AND a.isrc <> '' AND a.isrc = b.isrc AND a.deezer_id = b.deezer_id "
    "AND COALESCE(NULLIF(a.spotify_id, ''), b.spotify_id, '') "
    "= COALESCE(NULLIF(b.spotify_id, ''), a.spotify_id, '')"
)


#: Ce que deux lignes sans page partagent : identifiants et lien YouTube. Relations,
#: paroles et crédits viennent, sans page, de l'original chez CHAQUE artiste : unis,
#: « Je suis... (Instrumentale) » de Swift Guad visait l'original de Paco (2026-12-26).
COLONNES_SANS_PAGE = (
    "spotify_id",
    "spotify_id_checked_at",
    "spotify_page_title",
    "discogs_id",
    "deezer_checked_at",
    "deezer_url",
    "apple_music_id",
    "apple_music_checked_at",
    "explicit_lyrics",
    "youtube_url",
    "youtube_url_source",
    "youtube_video_kind",
    "youtube_video_views",
    "youtube_video_views_updated",
)


def _propre_a_la_ligne(champ: str) -> bool:
    """PUR. Sans page, une observation qui ne s'unit pas : le LRC (jugé contre les paroles
    de la ligne) et une proposition d'ID, déjà tranchée ou non chez chacun."""
    return champ == "lyrics_synced" or champ.startswith("lrc_") or champ.endswith("_propose")


def _jumelles_sans_page(conn, track_id: int) -> list[int]:
    """Les lignes sans page du même enregistrement (validé par l'utilisateur le
    2026-12-26) : une piste Deezer posée chez chaque artiste crédité, 67 paires dont 40
    aux vues ou aux streams différents, chaque run n'écrivant que chez le sien."""
    from sqlalchemy import text

    return [
        r[0]
        for r in conn.execute(
            text(
                "SELECT b.id FROM tracks a JOIN tracks b ON b.isrc = a.isrc "  # noqa: S608
                f"WHERE a.id = :tid AND {SQL_MEME_ENREGISTREMENT_SANS_PAGE} ORDER BY b.id"
            ),
            {"tid": track_id},
        )
    ]


#: Données lues sur la PAGE Genius (même page pour toutes les sœurs) : la
#: lecture la plus RÉCENTE l'emporte (décision utilisateur 2026-10-12). Le
#: comblement seul figeait la première valeur chez une sœur alors que l'autre
#: avait relu la page — 90 divergences (relations 64, anecdotes 21, paroles 5).
#: Chaque groupe : (colonnes transmises ensemble, horloges de la lecture).
DONNEES_DE_PAGE = (
    (("lyrics", "lyrics_source", "lyrics_scraped_at"), ("lyrics_scraped_at",)),
    (("anecdotes",), ("genius_detail_checked_at", "last_scraped")),
    (("relationships",), ("genius_detail_checked_at", "last_scraped")),
    # L'adresse de la page : Genius renomme ses pages (« Lord (I Am a God
    # Demo) » → « …-i-am-a-god-v5-lyrics », relue chez Travis Scott le
    # 2026-10-31, l'ancienne gardée chez Kanye). Les décisions désignent la
    # page par son `genius_id`, jamais par l'adresse.
    (("genius_url",), ("genius_detail_checked_at", "last_scraped")),
)


#: Marque d'une relation posée À LA MAIN (`appliquer_corrections_fiches`) :
#: elle n'est pas sur la page Genius, la relecture de la page ne la redonne pas.
ORIGINE_MANUELLE = "manuel"


def hors_page(relation: dict) -> bool:
    """PUR. Relation que la page Genius ne donne pas : posée à la main, ou par
    une règle (« regle:… », la relation `contient` des titres joints)."""
    origine = relation.get("origine") or ""
    return origine == ORIGINE_MANUELLE or origine.startswith("regle:")


#: Les types que seule la page Genius GÈRE dans `relationships` : elle seule peut
#: les retirer. Les samples/interpolations N'EN SONT PLUS (flip 2b) : ils vivent
#: dans `track_samples`, `relationships` n'en reçoit que la matérialisation.
#: « remix_of » et « version_of » viennent aussi de nos règles, sans marque
#: d'origine sur les anciennes.
_TYPES_DE_LA_PAGE = frozenset({"cover_of", "translation_fr"})


def relations_de_la_page(actuelles, lues: list | None) -> list | None:
    """PUR. Les relations de la fiche une fois sa page Genius lue (`lues`, None si la
    réponse n'en dit rien) : la dernière lecture fait foi, une relation gardée garde son
    année. Reste ce que la page ne donne pas : posé à la main ou par une règle. Un
    « remix_of » ne cède qu'à celui de la page. None si rien ne change (jusqu'au
    2026-12-29, la première lecture figeait les samples : 123 fiches)."""
    if lues is None:
        return None

    def cle(r):
        return r.get("type"), r.get("url") or r.get("title")

    actuelles = list(actuelles or [])
    siennes = {cle(r): r for r in actuelles}
    donnees = {cle(r): siennes.get(cle(r), r) for r in lues}
    remplacables = _TYPES_DE_LA_PAGE | ({"remix_of"} & {type_ for type_, _ in donnees})
    restent = [
        r
        for r in actuelles
        if cle(r) not in donnees
        and (hors_page(r) or r.get("track_id") or r.get("type") not in remplacables)
    ]
    if donnees.keys() <= siennes.keys() and len(donnees) + len(restent) >= len(siennes):
        return None
    return [*donnees.values(), *restent]


def avec_relations_manuelles(relations_json: str | None, toutes: list) -> str | None:
    """PUR. Les relations de la page qui gagne, PLUS les relations manuelles de
    toute la famille qu'elles n'ont pas déjà (même type, même titre). Sans
    quoi « la lecture la plus récente gagne » effaçait la relation posée à la
    main sur une sœur (2026-10-12 : Kanye « Sky City » version de « SKY CITY »,
    perdue quand la ligne de Kid Cudi a relu la page)."""
    from src.utils.title_matching import normalize_title

    def lire(brut):
        try:
            return json.loads(brut) if brut else []
        except (TypeError, ValueError):
            return []

    def cle(r):
        return (r.get("type"), normalize_title(r.get("title") or ""))

    relations = lire(relations_json)
    vues = {cle(r) for r in relations}
    ajout = False
    for brut in toutes:
        for r in lire(brut):
            if hors_page(r) and cle(r) not in vues:
                relations.append(r)
                vues.add(cle(r))
                ajout = True
    if not ajout:
        return relations_json
    return serialiser_relations(relations)


#: Relations dont le `track_id` ne mène plus à rien. Le lien vit dans un JSON :
#: aucune clé étrangère ne le garde.
SQL_RELATIONS_PENDANTES = """
SELECT t.id, t.title, json_extract(r.value, '$.type'), json_extract(r.value, '$.track_id')
FROM tracks t, json_each(CASE WHEN json_valid(t.relationships) THEN t.relationships END) r
WHERE t.relationships LIKE '%"track_id"%'
  AND json_extract(r.value, '$.track_id') IS NOT NULL
  AND NOT EXISTS (SELECT 1 FROM tracks x WHERE x.id = json_extract(r.value, '$.track_id'))
ORDER BY t.id
"""


def relations_repointees(relations: list, de: int, vers: int | None, porteuse: int) -> list:
    """PUR. Les relations de la fiche `porteuse`, celles qui visaient `de` visant
    `vers` (ou plus aucune fiche si None). Une relation vers elle-même, ou en
    double après le changement, disparaît."""
    sortie, vues = [], set()
    for r in relations:
        if isinstance(r, dict) and r.get("track_id") == de:
            r = {c: v for c, v in r.items() if c != "track_id"}
            if vers is not None:
                r["track_id"] = vers
        cible = r.get("track_id") if isinstance(r, dict) else None
        if cible is not None:
            if cible == porteuse or (r.get("type"), cible) in vues:
                continue
            vues.add((r.get("type"), cible))
        sortie.append(r)
    return sortie


def serialiser_relations(relations) -> str:
    """PUR. LA forme stockée des relations : JSON échappé (`ensure_ascii`, celle
    de 1 084 lignes sur 1 087 à caractères non ASCII). Deux sœurs se comparent
    comme des chaînes : « ¥$ » d'un côté et « \\u00a5$ » de l'autre suffisaient
    à les faire diverger (« Pressure (Original) », 2026-10-26)."""
    return json.dumps(relations)


#: Clés d'une relation propres à la MACHINE (un chemin d'image sur disque) :
#: dérivables (`cover_image_path(artiste, titre)`), jamais stockées. Posées
#: sur une seule ligne, elles faisaient diverger les sœurs (2026-10-19).
CLES_LOCALES_DES_RELATIONS = ("cover_path",)


def relations_a_stocker(relations) -> list:
    """PUR. Les relations sans leurs clés locales (`CLES_LOCALES_DES_RELATIONS`)."""
    return [
        (
            {k: v for k, v in r.items() if k not in CLES_LOCALES_DES_RELATIONS}
            if isinstance(r, dict)
            else r
        )
        for r in relations or []
    ]


def _aligner_sur_la_lecture_la_plus_recente(conn, famille: list[int]) -> int:
    """Pour chaque groupe de `DONNEES_DE_PAGE`, la ligne renseignée dont la
    lecture est la plus récente transmet sa valeur aux autres. Un REMPLACEMENT,
    jamais un vidage : une valeur vide ne se transmet pas, et une ligne sans
    horloge ne gagne que si aucune autre n'en a. Idempotent. Rend le nombre de
    lignes réécrites."""
    from sqlalchemy import text

    marques = ", ".join(f":f{n}" for n in range(len(famille)))
    params = {f"f{n}": tid for n, tid in enumerate(famille)}
    reecrites = 0
    for colonnes, horloges in DONNEES_DE_PAGE:
        lignes = (
            conn.execute(
                text(
                    f"SELECT id, {', '.join(dict.fromkeys(colonnes + horloges))} "  # noqa: S608
                    f"FROM tracks WHERE id IN ({marques})"
                ),
                params,
            )
            .mappings()
            .all()
        )
        # Une liste VIDE (« [] » : recalculée sans rien) n'est pas une valeur à
        # transmettre — la laisser gagner viderait la sœur qui en a une.
        candidates = [r for r in lignes if not _est_vide(r[colonnes[0]]) and r[colonnes[0]] != "[]"]
        if not candidates:
            continue

        def horloge(r, horloges=horloges):
            return max((str(r[h]) for h in horloges if not _est_vide(r[h])), default="")

        gagnante = max(candidates, key=lambda r: (horloge(r), -r["id"]))
        valeurs = {c: gagnante[c] for c in colonnes}
        if colonnes[0] == "relationships":
            valeurs["relationships"] = avec_relations_manuelles(
                gagnante["relationships"], [r["relationships"] for r in lignes]
            )
        for r in lignes:
            # Même valeur (seule l'horloge ou la provenance diffère) : rien à
            # transmettre — ce serait du bruit, pas une divergence.
            if r[colonnes[0]] == valeurs[colonnes[0]]:
                continue
            if r["id"] == gagnante["id"] and colonnes[0] != "relationships":
                continue
            conn.execute(
                text(
                    f"UPDATE tracks SET {', '.join(f'{c} = :{c}' for c in colonnes)} "  # noqa: S608
                    "WHERE id = :tid"
                ),
                {**valeurs, "tid": r["id"]},
            )
            reecrites += 1
    return reecrites


#: Le lien YouTube PRINCIPAL et ce qui le décrit : ils voyagent ensemble.
COLONNES_LIEN_YOUTUBE = (
    "youtube_url",
    "youtube_url_source",
    "youtube_video_kind",
    "youtube_video_views",
    "youtube_video_views_updated",
)

#: Rang d'une provenance de lien — l'ordre de `update_track_youtube_url` :
#: le choix de l'utilisateur, puis le lien de la page Genius, puis le reste.
_RANG_LIEN = {"manual": 2, "genius_media": 1}


def _rang_lien(source) -> int:
    return _RANG_LIEN.get(source or "", 0)


def _nature_connue(nature) -> bool:
    return not _est_vide(nature) and nature != "unknown"


#: Horloges de la lecture du DÉTAIL de la page Genius (média compris).
_HORLOGES_DE_PAGE = ("genius_detail_checked_at", "last_scraped")


def _media_de_la_lecture_la_plus_recente(avec) -> dict | None:
    """Liens tous `genius_media`, vidéos différentes : celui de la ligne dont
    la lecture de page est STRICTEMENT la plus récente — c'est le média que la
    page sert aujourd'hui. L'étape discographie pose le média par `save_track`,
    sans `page_relue` (Travis Scott, 2026-10-31 : « CAN U BE », « PABLO »,
    « Piss On Your Grave » gardaient chez Kanye le média d'avant). Ex æquo ou
    sans horloge : None, le panneau 🧬."""
    if any(r["youtube_url_source"] != "genius_media" for r in avec):
        return None

    def horloge(r):
        return max((str(r[h]) for h in _HORLOGES_DE_PAGE if not _est_vide(r[h])), default="")

    rangees = sorted(avec, key=horloge, reverse=True)
    if not horloge(rangees[0]) or horloge(rangees[0]) == horloge(rangees[1]):
        return None
    return rangees[0]


def _aligner_lien_youtube(conn, famille: list[int], *, page_relue: bool = False) -> int:
    """Le lien YouTube principal, aligné entre sœurs là où un arbitre existe.

    · MÊME vidéo partout : seule l'étiquette diffère — la provenance au plus
      haut rang (`manual` > `genius_media` > le reste) et la nature connue
      (« audio » plutôt que « unknown ») gagnent.
    · Vidéos DIFFÉRENTES : seul un choix `manual` UNIQUE se transmet — c'est
      déjà la décision de l'utilisateur, pour tout l'enregistrement. Sans choix
      `manual`, une lecture FRAÎCHE de la page (`page_relue`, la ligne
      `famille[0]` vient de recevoir le média Genius) se transmet. Sinon rien :
      l'une des deux est fausse, le panneau 🧬 le montre (décision 2026-10-12).

    Le comblement ne remplissait que les trous : un ✔️ posé sur une ligne ne
    gagnait jamais chez sa sœur, qui gardait son lien Genius (Kanye / Kid Cudi
    « Sky City », « Champions », « Reborn », « Ghost Town », 2026-10-26).
    Un remplacement, jamais un vidage. Idempotent. Rend le nombre de lignes
    réécrites."""
    from sqlalchemy import text

    marques = ", ".join(f":f{n}" for n in range(len(famille)))
    lignes = (
        conn.execute(
            text(
                f"SELECT id, {', '.join(COLONNES_LIEN_YOUTUBE + _HORLOGES_DE_PAGE)} "  # noqa: S608
                f"FROM tracks WHERE id IN ({marques})"
            ),
            {f"f{n}": tid for n, tid in enumerate(famille)},
        )
        .mappings()
        .all()
    )
    avec = [r for r in lignes if not _est_vide(r["youtube_url"])]

    def video(r):
        return extract_video_id(r["youtube_url"]) or r["youtube_url"]

    if len({video(r) for r in avec}) > 1:
        manuelles = [r for r in avec if r["youtube_url_source"] == "manual"]
        fraiche = next((r for r in avec if r["id"] == famille[0]), None)
        if len({video(r) for r in manuelles}) == 1:
            reference = manuelles[0]
        elif page_relue and not manuelles and fraiche is not None:
            # Le média de la PAGE Genius, que les sœurs partagent : la lecture
            # la plus récente l'emporte, comme pour les autres données de page
            # (propriété hypothesis rouge du 2026-10-31 : deux liens
            # `genius_media` différents restaient chez deux sœurs).
            reference = fraiche
        elif (reference := _media_de_la_lecture_la_plus_recente(avec)) is None:
            return 0
        valeurs = {c: reference[c] for c in COLONNES_LIEN_YOUTUBE}
        a_reecrire = [r for r in avec if video(r) != video(reference)]
    elif avec:
        gagnante = max(avec, key=lambda r: (_rang_lien(r["youtube_url_source"]), -r["id"]))
        # La nature est celle de la VIDÉO, relevée par le run des vues : la
        # nature connue du relevé le plus RÉCENT gagne (pas celle de la ligne
        # au meilleur lien, qui rendrait l'ancienne à la sœur qui vient d'être
        # relevée) ; « unknown » ne gagne que seul. À relevé de même seconde,
        # la ligne qu'un écrivain vient de toucher (`famille[0]`) l'emporte.
        connues = [r for r in avec if _nature_connue(r["youtube_video_kind"])]
        nature = (
            max(
                connues,
                key=lambda r: (str(r["youtube_video_views_updated"] or ""), r["id"] == famille[0]),
            )["youtube_video_kind"]
            if connues
            else gagnante["youtube_video_kind"]
        )
        valeurs = {
            "youtube_url_source": gagnante["youtube_url_source"],
            "youtube_video_kind": nature,
        }
        # Les vues aussi : c'est le compteur de la MÊME vidéo, le relevé le plus
        # récent vaut pour toutes (relevées à des dates différentes selon la
        # ligne, 2026-11-06). Sans relevé nulle part, rien à transmettre.
        mesurees = [r for r in avec if r["youtube_video_views"] is not None]
        if mesurees:
            releve = max(
                mesurees,
                key=lambda r: (str(r["youtube_video_views_updated"] or ""), r["id"] == famille[0]),
            )
            valeurs["youtube_video_views"] = releve["youtube_video_views"]
            valeurs["youtube_video_views_updated"] = releve["youtube_video_views_updated"]
        a_reecrire = avec
    else:
        return 0
    reecrites = 0
    for r in a_reecrire:
        if all(r[c] == v for c, v in valeurs.items()):
            continue
        conn.execute(
            text(
                f"UPDATE tracks SET {', '.join(f'{c} = :{c}' for c in valeurs)} "  # noqa: S608
                "WHERE id = :tid"
            ),
            {**valeurs, "tid": r["id"]},
        )
        reecrites += 1
    return reecrites


def aligner_lien_youtube_des_soeurs(conn, track_id: int, *, page_relue: bool = False) -> int:
    """`_aligner_lien_youtube` sur la famille de `track_id` — pour l'écrivain
    qui pose le lien sur UNE ligne (`update_track_youtube_url`) sans passer par
    `synchroniser_soeurs`."""
    from sqlalchemy import text

    gid = conn.execute(
        text("SELECT genius_id FROM tracks WHERE id = :tid"), {"tid": track_id}
    ).scalar()
    jumelles, _ = ids_soeurs(conn, track_id, gid)
    return (
        _aligner_lien_youtube(conn, [track_id, *jumelles], page_relue=page_relue) if jumelles else 0
    )


def _colonnes_a_combler(
    conn, ids: list[int], partagees: tuple = COLONNES_PARTAGEES
) -> dict[int, dict]:
    """Pour chaque ligne de la famille, les colonnes partagées à REMPLIR.

    Le principe de la règle : on calcule la valeur la plus RENSEIGNÉE de la
    famille, colonne par colonne, puis on ne remplit que les trous. Aucune ligne
    ne perd jamais rien — c'est ce qui rend l'ordre d'écriture indifférent.

    En cas de valeurs concurrentes (deux sœurs renseignées, différemment), la
    PREMIÈRE trouvée l'emporte pour combler les autres, et les deux renseignées
    gardent la leur. Ce n'est pas un arbitrage : les champs qui en méritent un
    (streams, audio, paroles, durée, date, ISRC) passent par les observations et
    ne sont pas dans `COLONNES_PARTAGEES`.
    """
    from sqlalchemy import text

    colonnes = ", ".join(partagees)
    marques = ", ".join(f":i{n}" for n in range(len(ids)))
    lignes = (
        conn.execute(
            text(f"SELECT id, {colonnes} FROM tracks WHERE id IN ({marques})"),  # noqa: S608
            {f"i{n}": tid for n, tid in enumerate(ids)},
        )
        .mappings()
        .all()
    )
    reference = {}
    for colonne in partagees:
        for ligne in lignes:
            if not _est_vide(ligne[colonne]):
                reference[colonne] = ligne[colonne]
                break

    a_combler: dict[int, dict] = {}
    for ligne in lignes:
        trous = {
            colonne: valeur for colonne, valeur in reference.items() if _est_vide(ligne[colonne])
        }
        if trous:
            a_combler[ligne["id"]] = trous
    return a_combler


def _unir_credits(conn, source_id: int, cible_id: int, refuses=frozenset()) -> int:
    """Recopie sur la cible les crédits qu'elle n'a pas. UNION, jamais remplacement.

    ⚠️ Le piège de tout le lot : `save_track` fait `DELETE FROM credits WHERE
    track_id` PUIS réinsertion. Un save venu d'un flux qui ne porte pas les
    crédits les EFFACE — donc une propagation qui remplacerait au lieu d'unir
    viderait la sœur au premier save pauvre.

    La clé de dédup est celle de la table : `(name, role, role_detail)`.

    `refuses` (`credits_refuses_des_lignes` de la cible) : un crédit retiré à la
    main ne revient pas par la sœur — `save_track` le filtrait, puis l'union le
    rendait (A1 de la revue du 2026-12-22).
    """
    from sqlalchemy import text

    ecartes = _credits_a_ecarter(conn, source_id, cible_id, refuses)
    sauf = f" AND c.id NOT IN ({', '.join(str(i) for i in ecartes)})" if ecartes else ""
    return conn.execute(
        text(
            "INSERT INTO credits (track_id, name, role, role_detail, tracks, source, "
            "confirme_par, graphies, genius_artist_id) "
            "SELECT :cible, c.name, c.role, c.role_detail, c.tracks, c.source, "
            "c.confirme_par, c.graphies, c.genius_artist_id "
            "FROM credits c WHERE c.track_id = :source AND NOT EXISTS ("
            "  SELECT 1 FROM credits d WHERE d.track_id = :cible AND d.name = c.name "
            "    AND d.role = c.role "
            "    AND IFNULL(d.role_detail, '') = IFNULL(c.role_detail, ''))" + sauf
        ),
        {"source": source_id, "cible": cible_id},
    ).rowcount


def _credits_a_ecarter(conn, source_id: int, cible_id: int, refuses) -> list[int]:
    """Les ID des crédits de la source que la cible refuse, jugés comme
    `save_track` (`cle_de_doublon`, avec et sans la source et l'artiste)."""
    if not refuses:
        return []
    from sqlalchemy import text

    from src.utils.credit_normalize import cle_de_doublon

    artiste = conn.execute(
        text("SELECT a.name FROM tracks t JOIN artists a ON a.id = t.artist_id WHERE t.id = :t"),
        {"t": cible_id},
    ).scalar()
    lignes = conn.execute(
        text("SELECT id, name, role, source FROM credits WHERE track_id = :t"), {"t": source_id}
    ).fetchall()
    return [
        int(i)
        for i, nom, role, source in lignes
        if (cle_de_doublon(nom, role), role) in refuses
        or (cle_de_doublon(nom, role, source, artiste), role) in refuses
    ]


def unir_observations(conn, ids: list[int], *, sans_page: bool = False) -> int:
    """Chaque ligne reçoit, par `(field, source)`, l'observation la plus FRAÎCHE.

    Les observations sont la provenance : les partager, c'est partager ce que
    chaque source a mesuré de cet ENREGISTREMENT — ce qui ne dépend pas de
    l'artiste sous lequel on le regarde. Chaque ligne ré-arbitre ensuite pour son
    propre compte, si bien que le verdict est identique partout sans qu'on ait eu
    à désigner un gagnant.

    À fraîcheur ÉGALE (`seen_at` est à la seconde), la ligne `ids[0]` l'emporte :
    c'est celle qu'un écrivain vient de toucher (`_recalculer_touchees`), deux
    lectures dans la même seconde ne doivent pas lui rendre l'ancienne valeur
    de sa sœur.

    Exception : une date d'ÉDITION (`dates.SOURCES_DATEES_PAR_EDITION`), où la
    plus ANCIENNE fait foi, comme sur une ligne seule. La première lecture d'une
    sœur ramenait les deux à sa date d'album (A8 de la revue du 2026-12-22).
    """
    from sqlalchemy import text

    marques = ", ".join(f":i{n}" for n in range(len(ids)))
    params = {f"i{n}": tid for n, tid in enumerate(ids)}
    # `ytm_streams` n'est pas une mesure de l'ENREGISTREMENT : c'est le total
    # propre à CHAQUE ligne, qui dépend des vidéos partagées chez SON artiste et
    # que la ligne réécrit à chaque recalcul. L'unir ne faisait que tourner en
    # rond (176 « conflits » mesurés le 2026-10-12 après réalignement). Ses
    # compteurs sans mesure exacte (`ytm_compteurs`) aussi : le run de SON artiste.
    lignes = (
        conn.execute(
            text(
                "SELECT track_id, field, source, value, confidence, seen_at "
                f"FROM observations WHERE track_id IN ({marques}) "  # noqa: S608
                "AND field NOT IN ('ytm_streams', 'ytm_compteurs')"
            ),
            params,
        )
        .mappings()
        .all()
    )
    if sans_page:
        lignes = [o for o in lignes if not _propre_a_la_ligne(o["field"])]
    par_cle: dict = {}
    for obs in lignes:
        rang = (str(obs["seen_at"] or ""), obs["track_id"] == ids[0])
        cle = (obs["field"], obs["source"])
        if cle not in par_cle or rang > par_cle[cle][0]:
            par_cle[cle] = (rang, obs)
    meilleures = [{**obs, "value": _date_d_edition(lignes, obs)} for _, obs in par_cle.values()]
    # Ce que chaque ligne porte déjà : une valeur identique n'a rien à écrire
    # (deux requêtes par observation ET par ligne, pour rien : A12, 2026-12-24).
    portees = {(o["track_id"], o["field"], o["source"]): o["value"] for o in lignes}
    ecrites = 0
    for obs in meilleures:
        for track_id in ids:
            cle = (track_id, obs["field"], obs["source"])
            if cle in portees and portees[cle] == obs["value"]:
                continue
            params_obs = {
                "tid": track_id,
                "field": obs["field"],
                "value": obs["value"],
                "source": obs["source"],
                "conf": obs["confidence"],
                "seen": obs["seen_at"],
            }
            if cle not in portees:
                ecrites += conn.execute(
                    text(
                        "INSERT INTO observations "
                        "(track_id, field, value, source, confidence, seen_at) "
                        "VALUES (:tid, :field, :value, :source, :conf, :seen)"
                    ),
                    params_obs,
                ).rowcount
                continue
            # Une sœur qui a DÉJÀ une observation de cette source, plus ancienne
            # et différente, reçoit la plus fraîche : la même source a remesuré
            # le même enregistrement. Sans ce geste, les deux lignes gardaient
            # chacune la sienne et leurs verdicts divergeaient pour toujours
            # (290 conflits mesurés le 2026-10-11 ; LRC `ytmusic` trouvé par le
            # test property-based le 2026-10-12).
            ecrites += conn.execute(
                text(
                    "UPDATE observations SET value = :value, confidence = :conf, seen_at = :seen "
                    "WHERE track_id = :tid AND field = :field AND source = :source "
                    "AND value IS NOT :value AND (seen_at IS NULL OR seen_at <= :seen)"
                ),
                params_obs,
            ).rowcount
    return ecrites + aligner_dates_des_streams(conn, ids)


def aligner_dates_des_streams(conn, ids: list[int]) -> int:
    """La même lecture Kworb ou Spotify porte la même DATE chez toutes les sœurs, la
    plus récente. L'union ne partageait que les VALEURS différentes ; or l'arbitrage
    compare les dates (`reconcile.spotify_devance_kworb`, 2026-12-23) : 14 familles
    auraient eu deux verdicts (« Crois-moi » chez DA Uzi et chez Ninho)."""
    from sqlalchemy import text

    marques = ", ".join(f":i{n}" for n in range(len(ids)))
    derniere = (
        "(SELECT MAX(o.seen_at) FROM observations o WHERE o.field = 'spotify_streams' "
        "AND o.source = observations.source AND o.value = observations.value "
        f"AND o.track_id IN ({marques}))"
    )
    return conn.execute(
        text(
            f"UPDATE observations SET seen_at = {derniere} "  # noqa: S608
            f"WHERE field = 'spotify_streams' AND track_id IN ({marques}) "
            f"AND seen_at < {derniere}"
        ),
        {f"i{n}": tid for n, tid in enumerate(ids)},
    ).rowcount


def _date_d_edition(lignes, obs) -> str | None:
    """PUR. La valeur à partager pour `obs` : la sienne, sauf une date d'édition,
    où c'est la plus ancienne des lignes de la famille."""
    from src.utils.dates import SOURCES_DATEES_PAR_EDITION, la_plus_ancienne

    if obs["field"] != "release_date" or obs["source"] not in SOURCES_DATEES_PAR_EDITION:
        return obs["value"]
    valeur = obs["value"]
    for autre in lignes:
        if (
            autre["field"] == "release_date"
            and autre["source"] == obs["source"]
            and autre["value"] != valeur
        ):
            valeur = la_plus_ancienne(valeur, autre["value"])
    return valeur


def _unir_table_additive(conn, ids: list[int], table: str, cle: str) -> int:
    """Réunit une table ADDITIVE (`track_spotify_ids`).

    Aucun producteur n'en connaît la liste complète, donc chaque ligne sœur en
    connaît un morceau. `is_primary` n'est PAS recopié — il matérialise
    `tracks.spotify_id`, qui est propre à chaque ligne.
    """
    from sqlalchemy import text

    marques = ", ".join(f":i{n}" for n in range(len(ids)))
    params = {f"i{n}": tid for n, tid in enumerate(ids)}
    colonnes = [
        r[1]
        for r in conn.execute(text(f"PRAGMA table_info({table})"))  # noqa: S608
        if r[1] not in ("id", "track_id", "is_primary")
    ]
    liste = ", ".join(colonnes)
    connues = (
        conn.execute(
            text(
                f"SELECT {cle}, {liste} FROM {table} WHERE track_id IN ({marques}) GROUP BY {cle}"
            ),  # noqa: S608
            params,
        )
        .mappings()
        .all()
    )
    ecrites = 0
    for ligne in connues:
        for track_id in ids:
            valeurs = {"tid": track_id, **{c: ligne[c] for c in colonnes}}
            ecrites += conn.execute(
                text(
                    f"INSERT INTO {table} (track_id, {liste}) "  # noqa: S608
                    f"SELECT :tid, {', '.join(':' + c for c in colonnes)} "
                    f"WHERE NOT EXISTS (SELECT 1 FROM {table} x "
                    f"  WHERE x.track_id = :tid AND x.{cle} = :{cle})"
                ),
                valeurs,
            ).rowcount
    return ecrites


#: Colonnes qui décrivent la VIDÉO, relevées au même appel que ses vues : la
#: lecture la plus fraîche vaut pour toutes les lignes (une valeur vide ne
#: remplace rien).
COLONNES_DE_LA_VIDEO = ("url", "kind", "title", "duration", "channel", "channel_id")


def unir_videos(conn, ids: list[int]) -> int:
    """Chaque ligne reçoit les VIDÉOS (`track_videos`) de ses sœurs, au relevé le
    plus frais.

    Une vidéo est un fait de l'ENREGISTREMENT : « 160 Rimes » et « Mr No » chez
    Caballero, pas chez JeanJass (45 familles, 2026-11-06), et la même vidéo à
    des vues différentes selon la ligne, relevée à des dates différentes (1 261
    vidéos). `save_track` seul les unissait, sans le relevé ni les refus.

    Par `video_id` : une vidéo absente est copiée, sauf chez la ligne qui la
    refuse (un refus désigne l'enregistrement, `videos_refusees_des_lignes`). Une
    présente reçoit les vues du relevé le plus récent (à relevé de même seconde,
    `ids[0]`, la ligne qu'un écrivain vient de toucher), `COLONNES_DE_LA_VIDEO`
    de la lecture la plus fraîche qui en a une, la provenance la plus forte
    (`manual` > `genius_media` > le reste, comme `_aligner_lien_youtube`) et ce
    que la recherche a vu si elle ne l'a pas.

    Ce qui reste PAR LIGNE, et c'est voulu : le jugement des vues
    (`vues_comptees`). Le partage d'un clip double (« Bethléem / Goût du beurre »)
    se juge chez les artistes de toutes les sœurs (`videos_d_un_autre_morceau`).

    Les RETRAITS passent par `effacer_chez_les_soeurs` (`forget_track_video`) ;
    garde : crible `test_retraits_d_observations`. Idempotent. Rend le nombre de
    lignes `track_videos` écrites."""
    from sqlalchemy import text

    from src.utils.corrections_fiches import videos_refusees_des_lignes

    marques = ", ".join(f":i{n}" for n in range(len(ids)))
    lignes = (
        conn.execute(
            text(
                "SELECT id, track_id, video_id, url, kind, source, views, views_updated, "  # noqa: S608
                "created_at, title, recherche, duration, channel, channel_id "
                f"FROM track_videos WHERE track_id IN ({marques})"
            ),
            {f"i{n}": tid for n, tid in enumerate(ids)},
        )
        .mappings()
        .all()
    )
    if not lignes:
        return 0
    refusees = videos_refusees_des_lignes(conn, ids)
    par_video: dict[str, list] = {}
    for ligne in lignes:
        par_video.setdefault(ligne["video_id"], []).append(ligne)

    def fraicheur(r):
        return (str(r["views_updated"] or ""), r["track_id"] == ids[0], -r["id"])

    ecrites = 0
    for video_id, portees in par_video.items():
        portees = sorted(portees, key=fraicheur, reverse=True)
        valeurs: dict = {}
        mesurees = [r for r in portees if r["views"] is not None]
        if mesurees:
            valeurs["views"] = mesurees[0]["views"]
            valeurs["views_updated"] = mesurees[0]["views_updated"]
        for colonne in (*COLONNES_DE_LA_VIDEO, "recherche"):
            connue = next((r[colonne] for r in portees if not _est_vide(r[colonne])), None)
            if connue is not None:
                valeurs[colonne] = connue
        forte = max(portees, key=lambda r: _rang_lien(r["source"]))
        if not _est_vide(forte["source"]):
            valeurs["source"] = forte["source"]

        presentes = {r["track_id"]: r for r in portees}
        for track_id in ids:
            ligne = presentes.get(track_id)
            if ligne is not None:
                changees = {c: v for c, v in valeurs.items() if ligne[c] != v}
                if changees:
                    conn.execute(
                        text(
                            "UPDATE track_videos SET "  # noqa: S608
                            + ", ".join(f"{c} = :{c}" for c in changees)
                            + " WHERE id = :id"
                        ),
                        {"id": ligne["id"], **changees},
                    )
                    ecrites += 1
            elif video_id not in refusees.get(track_id, ()):
                cols = ["track_id", "video_id", "created_at", *valeurs]
                conn.execute(
                    text(
                        f"INSERT INTO track_videos ({', '.join(cols)}) "  # noqa: S608
                        f"VALUES ({', '.join(':' + c for c in cols)})"
                    ),
                    {
                        "track_id": track_id,
                        "video_id": video_id,
                        "created_at": portees[0]["created_at"],
                        **valeurs,
                    },
                )
                ecrites += 1
    return ecrites


#: Colonnes d'une ÉDITION (`track_editions`) comblées d'une sœur à l'autre ; la
#: clé est le libellé (`UNIQUE(track_id, label)`).
COLONNES_D_EDITION = ("title", "source", "duration", "spotify_id", "deezer_id", "isrc", "genius_id")


def unir_editions(conn, ids: list[int]) -> int:
    """Chaque ligne reçoit les ÉDITIONS (`track_editions`) de ses sœurs.

    Une édition (radio edit, autre page Deezer, page Genius absorbée) décrit
    l'ENREGISTREMENT, pas la ligne d'un artiste : « Make Her Say » notée chez
    Kid Cudi et pas chez Kanye, « Mon pote » chez Flynt et pas chez OrelSan
    (2026-10-29, 25 familles sur 302). Sa durée entre dans le verdict de la
    durée : sans elle, deux sœurs pouvaient juger différemment.

    Comme `record_track_edition` : ADDITIF par libellé — un libellé absent est
    copié, une colonne vide d'un libellé présent est comblée (première valeur
    renseignée, `ids[0]` d'abord), une valeur renseignée n'est jamais
    remplacée. Deux sœurs en désaccord sur une même édition le restent :
    l'invariant `soeurs_divergentes` le montre. Les RETRAITS passent par
    `effacer_chez_les_soeurs` (`retirer_edition`, `deplacer_edition`), sans
    quoi cette union les rendrait.
    """
    from sqlalchemy import text

    marques = ", ".join(f":i{n}" for n in range(len(ids)))
    params = {f"i{n}": tid for n, tid in enumerate(ids)}
    colonnes = ", ".join(COLONNES_D_EDITION)
    lignes = (
        conn.execute(
            text(
                f"SELECT id, track_id, label, created_at, {colonnes} FROM track_editions "  # noqa: S608
                f"WHERE track_id IN ({marques}) ORDER BY id"
            ),
            params,
        )
        .mappings()
        .all()
    )
    if not lignes:
        return 0
    rang = {tid: n for n, tid in enumerate(ids)}
    lignes = sorted(lignes, key=lambda r: (rang[r["track_id"]], r["id"]))
    reference: dict[str, dict] = {}
    for ligne in lignes:
        ref = reference.setdefault(ligne["label"], {"created_at": ligne["created_at"]})
        for colonne in COLONNES_D_EDITION:
            if colonne not in ref and not _est_vide(ligne[colonne]):
                ref[colonne] = ligne[colonne]
    existantes = {(ligne["track_id"], ligne["label"]): ligne for ligne in lignes}
    ecrites = 0
    for label, ref in reference.items():
        for track_id in ids:
            ligne = existantes.get((track_id, label))
            if ligne is None:
                cols = ["track_id", "label", *ref]
                conn.execute(
                    text(
                        f"INSERT INTO track_editions ({', '.join(cols)}) "  # noqa: S608
                        f"VALUES ({', '.join(':' + c for c in cols)})"
                    ),
                    {"track_id": track_id, "label": label, **ref},
                )
                ecrites += 1
                continue
            trous = {
                c: v for c, v in ref.items() if c in COLONNES_D_EDITION and _est_vide(ligne[c])
            }
            if trous:
                conn.execute(
                    text(
                        "UPDATE track_editions SET "  # noqa: S608
                        + ", ".join(f"{c} = :{c}" for c in trous)
                        + " WHERE id = :id"
                    ),
                    {"id": ligne["id"], **trous},
                )
                ecrites += 1
    return ecrites


#: Colonnes d'une ligne `track_samples` copiées d'une sœur à l'autre (hors id).
_COLONNES_SAMPLE = (
    "source",
    "type",
    "element",
    "sampled_track_id",
    "sampled_title",
    "sampled_artist",
    "sampled_year",
    "sampled_url",
    "minutage_morceau",
    "minutage_original",
    "created_at",
    "updated_at",
)


def unir_samples(conn, ids: list[int]) -> int:
    """Chaque ligne sœur de page reçoit les `track_samples` de ses sœurs.

    Un sample décrit l'ENREGISTREMENT (même page Genius) : `record_samples` écrit
    déjà pour toute la famille, cette union ne sert qu'à une sœur NOUVELLE (créée
    entre deux écritures de samples), sans quoi son `relationships` matérialisé
    divergerait (invariant `soeurs_divergentes`). Additive (clé unique par
    source) ; les RETRAITS passent par `record_samples`, family-wide. Idempotent.
    Rend le nombre de lignes écrites."""
    from sqlalchemy import text

    marques = ", ".join(f":i{n}" for n in range(len(ids)))
    lignes = (
        conn.execute(
            text(
                f"SELECT track_id, {', '.join(_COLONNES_SAMPLE)} "  # noqa: S608
                f"FROM track_samples WHERE track_id IN ({marques})"
            ),
            {f"i{n}": tid for n, tid in enumerate(ids)},
        )
        .mappings()
        .all()
    )
    if not lignes:
        return 0
    liste = ", ".join(_COLONNES_SAMPLE)
    valeurs = ", ".join(":" + c for c in _COLONNES_SAMPLE)
    ecrites = 0
    for tid in ids:
        for r in lignes:
            if r["track_id"] == tid:
                continue
            ecrites += conn.execute(
                text(
                    f"INSERT OR IGNORE INTO track_samples (track_id, {liste}) "  # noqa: S608
                    f"VALUES (:track_id, {valeurs})"
                ),
                {"track_id": tid, **{c: r[c] for c in _COLONNES_SAMPLE}},
            ).rowcount
    return ecrites


def _synchroniser_sans_page(conn, famille: list[int]) -> dict:
    """Vues, streams et identifiants d'une famille sans page (`COLONNES_SANS_PAGE`)."""
    from sqlalchemy import text

    rapport = {"colonnes": 0}
    for cible, trous in _colonnes_a_combler(conn, famille, COLONNES_SANS_PAGE).items():
        conn.execute(
            text(
                f"UPDATE tracks SET {', '.join(f'{c} = :{c}' for c in trous)} "  # noqa: S608
                "WHERE id = :tid"
            ),
            {**trous, "tid": cible},
        )
        rapport["colonnes"] += len(trous)
    rapport["lien_youtube"] = _aligner_lien_youtube(conn, famille)
    rapport["observations"] = unir_observations(conn, famille, sans_page=True)
    rapport["videos"] = unir_videos(conn, famille)
    rapport["spotify_ids"] = _unir_table_additive(conn, famille, "track_spotify_ids", "spotify_id")
    rapport["principal_spotify"] = aligner_principal_spotify(conn, famille)
    marques = ", ".join(f":f{n}" for n in range(len(famille)))
    conn.execute(
        text(
            "UPDATE track_spotify_ids SET is_primary = "
            "(spotify_id = (SELECT t.spotify_id FROM tracks t WHERE t.id = track_id)) "
            f"WHERE track_id IN ({marques})"  # noqa: S608
        ),
        {f"f{n}": tid for n, tid in enumerate(famille)},
    )
    return rapport


def synchroniser_soeurs(conn, track_id: int, genius_id=None) -> dict:
    """Aligne toutes les lignes d'un même enregistrement. IDEMPOTENT.

    Une seule fonction, appelée après chaque écriture de donnée
    d'enregistrement, plutôt qu'une propagation par écrivain : la règle est la
    même pour tous (« ne transporter que ce qui est renseigné »), et douze
    variantes de cette règle finiraient par diverger — c'est le défaut qui a
    coûté le plus cher à ce projet.

    Elle ne fait que des UNIONS et des comblements — plus UN remplacement, pour
    les données lues sur la page Genius (`DONNEES_DE_PAGE`) : la lecture la plus
    récente l'emporte (décision utilisateur 2026-10-12). Rien n'est jamais vidé ;
    l'appeler deux fois, ou dans n'importe quel ordre, donne le même résultat.

    Les RETRAITS ne passent pas par ici — effacer une donnée chez une sœur est un
    geste explicite, porté par l'écrivain qui l'efface (`clear_track_spotify_id`,
    `forget_track_video`). Une synchronisation qui saurait vider ne serait plus
    inoffensive.
    """
    from sqlalchemy import text

    if genius_id is None:
        genius_id = conn.execute(
            text("SELECT genius_id FROM tracks WHERE id = :tid"), {"tid": track_id}
        ).scalar()
    jumelles, doublons = ids_soeurs(conn, track_id, genius_id)
    rapport = {
        "jumelles": jumelles,
        "doublons": doublons,
        "colonnes": 0,
        "credits": 0,
        "confirmations": 0,
        "observations": 0,
        "videos": 0,
        "spotify_ids": 0,
        "editions": 0,
    }
    if not jumelles:
        return rapport

    famille = [track_id, *jumelles]
    if not genius_id:
        return {**rapport, **_synchroniser_sans_page(conn, famille)}

    # Données de PAGE : la lecture la plus récente l'emporte (remplacement,
    # jamais vidage) — décision utilisateur 2026-10-12. AVANT le comblement :
    # il recopierait l'horloge de la ligne relue chez la sœur qui n'en avait
    # pas, et les deux lectures deviendraient ex æquo (Travis Scott / Kanye
    # « PABLO », « Piss On Your Grave », 2026-10-31).
    rapport["donnees_de_page"] = _aligner_sur_la_lecture_la_plus_recente(conn, famille)
    rapport["lien_youtube"] = _aligner_lien_youtube(conn, famille)
    for cible, trous in _colonnes_a_combler(conn, famille).items():
        assignations = ", ".join(f"{c} = :{c}" for c in trous)
        conn.execute(
            text(f"UPDATE tracks SET {assignations} WHERE id = :tid"),  # noqa: S608
            {**trous, "tid": cible},
        )
        rapport["colonnes"] += len(trous)
    # Une seconde passe : le comblement a pu apporter la première valeur
    # d'un lien (même vidéo, étiquettes à unir). Idempotent.
    rapport["donnees_de_page"] += _aligner_sur_la_lecture_la_plus_recente(conn, famille)
    rapport["lien_youtube"] += _aligner_lien_youtube(conn, famille)
    # `has_lyrics` n'est que le reflet de `lyrics` : `0` étant une VALEUR pour
    # le comblement, une ligne qui recevait les paroles gardait son `0`
    # (2026-10-11 : 72 fiches à paroles marquées « sans paroles »). Un texte
    # factice retombe à 0 au recalcul de `_ecrire`, seul à le juger.
    marques = ", ".join(f":f{n}" for n in range(len(famille)))
    conn.execute(
        text(
            f"UPDATE tracks SET has_lyrics = 1 WHERE id IN ({marques}) "  # noqa: S608
            "AND lyrics IS NOT NULL AND lyrics <> '' AND COALESCE(has_lyrics, 0) = 0"
        ),
        {f"f{n}": tid for n, tid in enumerate(famille)},
    )

    # Un scrape chez une sœur vaut pour tout l'enregistrement : les crédits
    # PROVISOIRES de l'API partent AVANT l'union. Ce n'est pas un retrait de
    # donnée (le scrape en est le remplacement) et c'est idempotent ; après
    # l'union, ils bloqueraient la copie du crédit scrapé identique (la clé
    # d'union ignore la source) et survivraient à côté du scrape.
    from src.utils.credits_genius_api import purger_provisoires_couverts

    rapport["provisoires"] = purger_provisoires_couverts(conn, famille)
    from src.utils.corrections_fiches import credits_refuses_des_lignes
    from src.utils.credit_sources import fondre_graphies_en_base, unir_confirmations_en_base

    refuses = credits_refuses_des_lignes(conn, famille)
    for source in famille:
        for cible in famille:
            if source != cible:
                # Les sources d'un crédit que les deux portent s'unissent
                # (`credit_sources`, 2026-11-23) : la clé d'union ignorait la
                # source, la confirmation d'une sœur restait chez elle.
                rapport["confirmations"] += unir_confirmations_en_base(conn, source, cible)
                rapport["credits"] += _unir_credits(
                    conn, source, cible, refuses.get(cible, frozenset())
                )
    # L'union, par nom exact, peut rendre à une ligne la graphie qu'elle a fondue.
    for tid in famille:
        fondre_graphies_en_base(conn, tid)

    rapport["observations"] = unir_observations(conn, famille)
    rapport["videos"] = unir_videos(conn, famille)
    rapport["spotify_ids"] = _unir_table_additive(conn, famille, "track_spotify_ids", "spotify_id")
    # APRÈS l'union : chaque ligne connaît alors tous les ID de la famille.
    rapport["principal_spotify"] = aligner_principal_spotify(conn, famille)
    rapport["editions"] = unir_editions(conn, famille)
    rapport["samples"] = unir_samples(conn, famille)
    # `is_primary` RECOPIE `tracks.spotify_id` : une colonne comblée par une
    # sœur et un ID reçu par l'union n'étaient jamais marqués principaux
    # (2026-10-11 : 82 lignes sœurs sans ID principal dans la table).
    conn.execute(
        text(
            "UPDATE track_spotify_ids SET is_primary = "
            "(spotify_id = (SELECT t.spotify_id FROM tracks t WHERE t.id = track_id)) "
            f"WHERE track_id IN ({marques})"  # noqa: S608
        ),
        {f"f{n}": tid for n, tid in enumerate(famille)},
    )
    return rapport


def choisir_principal_spotify(
    principaux: dict[int, str],
    *,
    acceptes: set[str] = frozenset(),
    de_la_page: set[str] = frozenset(),
    lignes_du_principal: set[int] = frozenset(),
) -> str | None:
    """PUR. L'ID principal commun d'une famille de sœurs dont les lignes en ont
    choisi des différents (`principaux` : `{track_id: spotify_id}`), ou None
    s'il n'y a rien à aligner. Par ordre :

    1. l'ID ACCEPTÉ à la main ;
    2. l'ID que la page Genius désigne (`genius_media`), commun à la famille ;
    3. celui des lignes de l'INTERPRÈTE PRINCIPAL de la page ;
    4. celui de la plus ancienne ligne (le premier posé).

    Chaque critère ne tranche que s'il désigne UN seul des principaux.
    """
    valeurs = set(principaux.values())
    if len(valeurs) < 2:
        return None
    for preferes in (
        acceptes & valeurs,
        de_la_page & valeurs,
        {principaux[t] for t in lignes_du_principal if t in principaux},
    ):
        if len(preferes) == 1:
            return next(iter(preferes))
    return principaux[min(principaux)]


def aligner_principal_spotify(conn, famille: list[int]) -> int:
    """Un seul ID Spotify PRINCIPAL par enregistrement (décision utilisateur
    2026-11-19). Chaque artiste trouve l'ID par SON catalogue, donc par une
    autre parution du même enregistrement : Brav et Médine (*Table d'écoute
    2*), Diam's et Sinik (« Marine ») gardaient chacun le leur, et l'audit
    comptait une divergence entre sœurs. Après l'union (`track_spotify_ids`),
    toutes les lignes portent tous les ID ; seul le choix du principal
    diffère — `choisir_principal_spotify` le fait. Aucun ID ne part. Rend le
    nombre de lignes changées."""
    from sqlalchemy import text

    from src.utils.title_matching import normalize_name

    marques = ", ".join(f":f{n}" for n in range(len(famille)))
    params = {f"f{n}": tid for n, tid in enumerate(famille)}
    lignes = (
        conn.execute(
            text(
                "SELECT t.id, t.spotify_id, t.genius_id, t.primary_artist_name, a.name AS artiste "
                f"FROM tracks t JOIN artists a ON a.id = t.artist_id WHERE t.id IN ({marques})"
            ),  # noqa: S608
            params,
        )
        .mappings()
        .all()
    )
    principaux = {r["id"]: r["spotify_id"] for r in lignes if r["spotify_id"]}
    if len(set(principaux.values())) < 2:
        return 0
    pages = {r["genius_id"] for r in lignes if r["genius_id"]}
    acceptes = {
        r[0]
        for r in conn.execute(
            text(
                "SELECT valeur FROM acceptations WHERE nature = 'id_spotify' "
                f"AND genius_id IN ({', '.join(str(int(p)) for p in pages) or 'NULL'})"
            )  # noqa: S608
        )
    }
    de_la_page = {
        r[0]
        for r in conn.execute(
            text(
                "SELECT spotify_id FROM track_spotify_ids WHERE source = 'genius_media' "
                f"AND track_id IN ({marques})"
            ),  # noqa: S608
            params,
        )
    }
    lignes_du_principal = {
        r["id"]
        for r in lignes
        if not r["primary_artist_name"]
        or normalize_name(r["primary_artist_name"]) == normalize_name(r["artiste"])
    }
    choisi = choisir_principal_spotify(
        principaux,
        acceptes=acceptes,
        de_la_page=de_la_page,
        lignes_du_principal=lignes_du_principal,
    )
    if choisi is None:
        return 0
    changees = 0
    for tid, sid in principaux.items():
        if sid != choisi:
            changees += conn.execute(
                text(
                    "UPDATE tracks SET spotify_id = :s, spotify_page_title = NULL WHERE id = :tid"
                ),
                {"s": choisi, "tid": tid},
            ).rowcount
    return changees


def effacer_chez_les_soeurs(conn, track_id: int, effacement) -> int:
    """Applique un RETRAIT à toutes les lignes jumelles.

    Pendant explicite de `synchroniser_soeurs`, qui ne sait que remplir. Un ID
    Spotify fautif ou une vidéo rejetée doivent partir de TOUTES les lignes de
    l'enregistrement : les laisser chez une sœur, c'est les voir revenir à la
    première synchronisation — le rejet donnerait l'impression de n'avoir servi
    à rien, exactement comme un rejet de lien YouTube sans purge du cache.

    `effacement` est appelé avec chaque `track_id` jumeau.
    """
    from sqlalchemy import text

    genius_id = conn.execute(
        text("SELECT genius_id FROM tracks WHERE id = :tid"), {"tid": track_id}
    ).scalar()
    jumelles, _ = ids_soeurs(conn, track_id, genius_id)
    for jumelle in jumelles:
        effacement(jumelle)
    return len(jumelles)


def fusionner_constat_instrumental(
    garde: bool | None, supprime: bool | None, paroles_conservees: bool
) -> bool | None:
    """Le constat `instrumental` de la ligne SURVIVANTE d'une fusion.

    Contrairement à `unreleased`, où un simple `MIN` suffit (0 = « sorti,
    prouvé » l'emporte toujours), ce constat n'est PAS symétrique : il doit
    rester cohérent avec les paroles que la ligne conserve. Mesuré sur la base
    entière le 2026-09-23 — **0 ligne à `instrumental=1` porte des paroles, 0
    ligne à `0` en est dépourvue** : cette cohérence est un invariant de fait,
    et une fusion ne doit pas être ce qui le casse.

    D'où la règle, dans cet ordre :

      · des paroles survivent ⇒ **0**, ce qui est littéralement ce que 0 veut
        dire (« des paroles ont été trouvées ») ;
      · sinon un constat d'instrumental d'un côté ou de l'autre ⇒ **1** : la
        page Genius l'a dit, et rien ici ne le contredit ;
      · sinon la valeur de la ligne gardée, à défaut celle de l'autre — un
        constat ne se perd pas parce qu'il vivait sur la ligne supprimée.
    """
    if paroles_conservees:
        return False
    if garde is True or supprime is True:
        return True
    return garde if garde is not None else supprime
