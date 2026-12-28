"""Les morceaux CACHÉS : un second morceau au bout du fichier d'un autre. Module PUR.

« Des astres » finit la piste « Risibles amours » de Nekfeu (525 s, le morceau seul en
fait 282). Décision utilisateur 2026-12-28 : le morceau caché a SA fiche, le principal
garde la sienne, et rien ne représente le fichier commun qu'une édition du principal.

Relation `morceau_cache` du principal vers le caché (colonne `relationships`). La cible
se dit par sa page et son titre, jamais par un `track_id` : les lignes sœurs partagent la
même relation (comme `utils.extraits`). Ce qui en découle au recalcul de la fiche :

- PAROLES : la page Genius du principal porte souvent les deux textes. `coupure`, le
  début exact du second, les sépare ; relire la page ne les recolle pas ;
- DURÉE : une source qui mesure le fichier commun ne donne pas la durée du principal
  quand une autre le mesure seul (`durees_du_morceau_seul`) ;
- STREAMS : ceux du fichier commun restent au principal. Le caché n'en a que s'il a sa
  propre piste (« Samedi soir » de MC Solaar) : rien ne se compte deux fois.
"""

from __future__ import annotations

import re

from src.utils.title_matching import normalize_title

#: Type de la relation, du principal vers le morceau caché.
TYPE = "morceau_cache"

#: Écart (s) au-delà duquel deux durées ne mesurent pas le même contenu : le plus court
#: morceau caché connu ajoute une minute ; deux masterings diffèrent de quelques secondes.
ECART_FICHIER_COMMUN_S = 30

#: La ligne d'une page Genius qui annonce un morceau caché, dans toutes les graphies de
#: la base : « [Morceau caché - "Nichon"] », « MORCEAU CACHÉ: "Un Endroit" (Prod: Kings) »,
#: « A Mi-Chemin (morceau caché) », « [Croissant céleste: son caché (Prod Seeks) ] »,
#: « [Ghost Track] ». Une ligne COURTE : « Laisse-moi être un ghost track, j'étais déjà
#: un gosse las » est un vers (Anton Serra).
_ANNONCE = re.compile(
    r"^[ \t]*(?:"
    r"\[[^\]\n]*(?:morceau|chanson|piste|titre|son)[ ]cach[ée]e?\b[^\]\n]*\]"
    r"|\[[^\]\n]*(?:hidden|ghost|secret)[ ](?:track|song)\b[^\]\n]*\]"
    r"|(?:morceau|chanson|piste|titre)[ ]cach[ée]e?\b[^\n]{0,80}"
    r"|[^\n\[(]{1,60}\((?:morceau|chanson|piste|titre)[ ]cach[ée]e?\)"
    r"|(?:hidden|ghost|secret)[ ](?:track|song)\b[ ]*[:(\-–][^\n]{0,80}"
    r")[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)

_MOTS_D_ANNONCE = re.compile(
    r"(?:morceau|chanson|piste|titre|son)[ ]cach[ée]e?|(?:hidden|ghost|secret)[ ](?:track|song)",
    re.IGNORECASE,
)
#: « (Prod: Kings) », « (Produit par Hologram Lo') », « (5:09) ».
_PRECISIONS = re.compile(r"\([^()]*\)")


def annonce(paroles: str | None) -> str | None:
    """La ligne qui annonce le morceau caché, telle qu'elle est écrite, ou None."""
    m = _ANNONCE.search(paroles or "")
    return m.group(0).strip() if m else None


def titre_annonce(ligne: str) -> str | None:
    """Le titre que l'annonce donne au morceau caché : « Nichon », « Un Endroit »,
    « Croissant céleste ». None s'il n'en a pas (« [Ghost Track] »)."""
    texte = _PRECISIONS.sub("", ligne.strip().strip("[]"))
    texte = _MOTS_D_ANNONCE.sub("", texte)
    return texte.strip(" \t:-–—\"'“”«»") or None


def titre_par_defaut(principal: str) -> str:
    return f"Morceau caché ({principal})"


def relations_cache(track) -> list[dict]:
    return [
        r
        for r in (track.relationships or [])
        if isinstance(r, dict) and r.get("type") == TYPE and r.get("title")
    ]


def relation_vers(cache, artiste: str, origine: str, coupure: str | None = None) -> dict:
    """La relation vers la fiche `cache`, sous LA forme stockée."""
    relation = {
        "type": TYPE,
        "title": cache.title,
        "artist": cache.primary_artist_name or artiste,
        "url": cache.genius_url,
        "origine": origine,
    }
    if coupure:
        relation["coupure"] = coupure
    return relation


def separer_paroles(paroles: str | None, coupures) -> tuple[str | None, str | None]:
    """`(texte du principal, texte caché)` : coupé à la première des `coupures` trouvée
    ailleurs qu'en tête. Aucune : le texte entier et None."""
    if not paroles:
        return paroles, None
    places = [p for c in coupures if c and (p := paroles.find(c)) > 0]
    if not places:
        return paroles, None
    place = min(places)
    return paroles[:place].rstrip(), paroles[place:].strip()


def coupures(relations) -> list[str]:
    return [
        r["coupure"]
        for r in relations or []
        if isinstance(r, dict) and r.get("type") == TYPE and r.get("coupure")
    ]


def durees_du_morceau_seul(observations: list) -> list:
    """Les observations `duration` du principal SEUL : celles qui dépassent la plus
    courte de plus de `ECART_FICHIER_COMMUN_S` mesurent le fichier commun. Toutes
    d'accord : rien ne dit laquelle est laquelle, rien n'est écarté. Une saisie à la
    main n'est jamais écartée. Sur une fiche SANS morceau caché, ne pas appeler."""
    from src.utils.track_mapper import _clean_duration

    durees = [d for o in observations if (d := _clean_duration(o.value))]
    if not durees:
        return observations
    seuil = min(durees) + ECART_FICHIER_COMMUN_S
    return [
        o for o in observations if o.source == "manual" or (_clean_duration(o.value) or 0) <= seuil
    ]


def principaux_par_cache(tracks) -> dict[int, list]:
    """`{id du morceau caché: [fiches où il est caché]}` parmi `tracks` : le lien dans
    l'autre sens, calculé et jamais stocké. La page d'abord, le titre sinon."""
    tracks = list(tracks)
    liens = [(t, r) for t in tracks for r in relations_cache(t)]
    if not liens:
        return {}
    par_page = {t.genius_url: t for t in tracks if t.genius_url}
    par_titre: dict[str, list] = {}
    for t in tracks:
        par_titre.setdefault(normalize_title(t.title or ""), []).append(t)
    index: dict[int, list] = {}
    for principal, r in liens:
        cache = par_page.get(r.get("url")) if r.get("url") else None
        if cache is None:
            memes = [
                t for t in par_titre.get(normalize_title(r["title"]), []) if t is not principal
            ]
            cache = memes[0] if len(memes) == 1 else None
        if cache is not None and cache.id is not None:
            index.setdefault(cache.id, []).append(principal)
    return index
