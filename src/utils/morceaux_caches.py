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
- PAROLES SYNCHRONISÉES : le LRC du fichier commun se coupe au même endroit
  (`decouper_lrc`), et le caché reçoit sa part, ramenée à zéro. Les observations du
  principal gardent le LRC entier, tel que la source le sert ;
- STREAMS : ceux du fichier commun restent au principal. Le caché n'en a que s'il a sa
  propre piste (« Samedi soir » de MC Solaar) : rien ne se compte deux fois.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from src.utils.title_matching import normalize_title

#: Type de la relation, du principal vers le morceau caché.
TYPE = "morceau_cache"

#: Source de l'observation `lyrics_synced` du caché : sa part du LRC de son principal.
#: Elle cède à tout LRC publié pour lui seul.
SOURCE_LRC = "fichier_commun"
LABEL_LRC = "Fichier commun"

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


# ── Ce qu'en dit Discogs ─────────────────────────────────────────────────────

_CACHE_DISCOGS = re.compile(r"hidden|ghost track|(?:piste|morceau|titre) cach[ée]e?", re.IGNORECASE)
#: « Track 18 contains a hidden track », « Track 13 include a hidden track named "Blessé" ».
#: Pas « Track 21 is a hidden track » : elle a sa propre place, donc sa propre piste.
_NOTE_CONTIENT = re.compile(
    r"track\s+([A-Z]?\d+)\b[^.\n]{0,60}?\b(?:contains?|includes?)\s+(?:a|an)?\s*hidden\s+"
    r"(?:track|song)(?:\s+(?:named|titled|called)?\s*[\"“]([^\"”]+)[\"”])?",
    re.IGNORECASE,
)
#: « 15b is a hidden track », « 10b is a hidden track starting after… ».
_NOTE_BIS = re.compile(r"\b(\d+)\s*b\s+is\s+a\s+hidden\s+(?:track|song)", re.IGNORECASE)
_MOTS_DISCOGS = re.compile(
    r"\(?\s*(?:hidden|ghost|unlisted)\s*(?:bonus\s*)?(?:track|song)?s?\s*\)?", re.IGNORECASE
)


def annonces_discogs(disque: dict) -> list[tuple[str, str | None]]:
    """`[(titre du principal, titre du caché ou None)]` d'une page Discogs : une piste
    « (Hidden Bonus Track) » suit son principal (Sinik, « 13b »), « Voler / Blessé (Hidden
    Track) » les joint, ou les notes du disque le disent (113, « 10b is a hidden track »).
    Une piste cachée qui a sa place et son titre est un morceau comme un autre."""
    pistes = [p for p in disque.get("tracklist") or [] if (p.get("type_") or "track") == "track"]
    par_place = {str(p.get("position") or "").upper(): p for p in pistes}
    trouvees: list[tuple[str, str | None]] = []
    for avant, p in zip([None, *pistes], pistes, strict=False):
        titre = p.get("title") or ""
        if not _CACHE_DISCOGS.search(titre):
            continue
        reste = _MOTS_DISCOGS.sub("", titre).strip(' -–—:"')
        if " / " in reste:
            principal, _, cache = reste.partition(" / ")
            trouvees.append((principal.strip(), cache.strip() or None))
        elif not reste and avant is not None:
            trouvees.append((avant.get("title") or "", None))
    notes = disque.get("notes") or ""
    for m in _NOTE_CONTIENT.finditer(notes):
        if hote := par_place.get(m.group(1).upper()):
            trouvees.append((_MOTS_DISCOGS.sub("", hote.get("title") or "").strip(), m.group(2)))
    for m in _NOTE_BIS.finditer(notes):
        if hote := par_place.get(m.group(1)) or par_place.get(f"{m.group(1)}A"):
            trouvees.append((hote.get("title") or "", None))
    return list(dict.fromkeys((h.partition(" / ")[0].strip(), c) for h, c in trouvees if h))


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


#: Vers du morceau caché cherchés d'affilée dans le LRC du fichier, et leur ressemblance.
_VERS_DE_REPERE = 4
_RESSEMBLANCE_MIN = 0.7


def debut_dans_le_lrc(lrc: str | None, paroles_cache: str | None) -> float | None:
    """La seconde où commence le morceau caché dans le LRC du fichier commun : là où ses
    premiers vers se suivent. None s'ils n'y sont pas (LRC du seul principal)."""
    from src.utils.lyrics_sync import parse_lrc

    lignes = [(t, n) for t, texte in parse_lrc(lrc or "") if (n := normalize_title(texte))]
    vers = [
        n
        for v in (paroles_cache or "").splitlines()
        # « [Refrain] », et « Refrain/intro: » des vieilles pages, ne sont pas des vers.
        if not v.lstrip().startswith("[")
        and not v.rstrip().endswith(":")
        and (n := normalize_title(v))
    ][:_VERS_DE_REPERE]
    if len(vers) < _VERS_DE_REPERE:
        return _debut_apres_un_silence(lrc, paroles_cache)
    repere, meilleur, place = " ".join(vers), _RESSEMBLANCE_MIN, None
    # La première ligne du LRC serait le début du principal : jamais le caché.
    for i in range(1, len(lignes) - _VERS_DE_REPERE + 1):
        fenetre = " ".join(n for _, n in lignes[i : i + _VERS_DE_REPERE])
        note = SequenceMatcher(None, repere, fenetre).ratio()
        if note > meilleur:
            meilleur, place = note, i
    if place is None:
        return _debut_apres_un_silence(lrc, paroles_cache)
    # La fenêtre peut prendre un dernier vers du principal (« Taga ») : le premier vers
    # du caché, s'il s'y reconnaît, dit la ligne exacte.
    for t, n in lignes[place : place + _VERS_DE_REPERE]:
        if SequenceMatcher(None, vers[0], n).ratio() >= _RESSEMBLANCE_MIN:
            return t
    return lignes[place][0]


#: Le silence (s) qui sépare deux morceaux d'un fichier, au moins.
_SILENCE_MIN_S = 10
#: Part des paires de mots de la fin du LRC qui sont dans les paroles du caché, au moins ;
#: et de son début, au plus.
_PART_DU_CACHE_MIN = 0.6
_PART_DU_PRINCIPAL_MAX = 0.3


def _debut_apres_un_silence(lrc: str | None, paroles_cache: str | None) -> float | None:
    """Repli quand les premiers vers ne se retrouvent pas (« Règlement de compte » de
    Sinik : l'intro parlée est écrite autrement sur Genius) : le silence après lequel le
    LRC porte les paroles du caché, et avant lequel il ne les porte pas."""
    from src.utils.concordance_paroles import part_des_paires
    from src.utils.lyrics_sync import parse_lrc

    lignes = [(t, texte) for t, texte in parse_lrc(lrc or "") if texte.strip()]
    meilleur, debut = 0.0, None
    for i in range(1, len(lignes)):
        if lignes[i][0] - lignes[i - 1][0] < _SILENCE_MIN_S:
            continue
        avant = part_des_paires(paroles_cache, "\n".join(x for _, x in lignes[:i]))
        apres = part_des_paires(paroles_cache, "\n".join(x for _, x in lignes[i:]))
        if apres < _PART_DU_CACHE_MIN or avant > _PART_DU_PRINCIPAL_MAX:
            continue
        if apres - avant > meilleur:
            meilleur, debut = apres - avant, lignes[i][0]
    return debut


def decouper_lrc(
    lrc: str | None, paroles_cache: str | None, durees, duree_cache=None
) -> tuple[str, str] | None:
    """`(LRC du principal, LRC du caché)`, ou None si le LRC ne porte pas le caché.
    `durees` : celles connues du fichier et du principal seul ; le fichier est la plus
    courte qui contient le LRC. Le caché commence où sa durée le place, musique d'avant
    le chant comprise, sinon à son premier vers. Sa part finit par un horodatage vide :
    la fin du fichier, donc sa durée."""
    from src.utils.lyrics_sync import parse_lrc

    debut = debut_dans_le_lrc(lrc, paroles_cache)
    if debut is None:
        return None
    lignes = parse_lrc(lrc)
    fin = lignes[-1][0]
    fichier = min((float(d) for d in durees if d and float(d) >= fin), default=fin)
    dernier = max((t for t, texte in lignes if t < debut and texte.strip()), default=0.0)
    origine = debut
    if duree_cache and dernier <= fichier - float(duree_cache) <= debut:
        origine = fichier - float(duree_cache)
    principal, _ = separer_lrc(lrc, debut)
    du_cache = [(t - origine, texte) for t, texte in lignes if t >= debut]
    if fichier > fin:
        du_cache.append((fichier - origine, ""))
    return principal, _ecrire_lrc(du_cache)


def _ecrire_lrc(lignes) -> str:
    centiemes = [(round(t * 100), texte) for t, texte in lignes]
    return "\n".join(
        f"[{c // 6000:02d}:{c % 6000 // 100:02d}.{c % 100:02d}] {texte}".rstrip()
        for c, texte in centiemes
    )


def separer_lrc(lrc: str, debut: float) -> tuple[str, str]:
    """`(LRC du principal, LRC du caché)`, le second ramené à zéro."""
    from src.utils.lyrics_sync import parse_lrc

    lignes = parse_lrc(lrc)
    return (
        _ecrire_lrc([x for x in lignes if x[0] < debut]),
        _ecrire_lrc([(t - debut, texte) for t, texte in lignes if t >= debut]),
    )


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
