"""SongBPM : la page de l'original sur une autre prise, ou posée par un titre CONTENU."""

from __future__ import annotations

import collections

from src.services.panneau.detecteurs.jumelles import TEMOINS_DE_RETRAIT
from src.services.panneau.detecteurs.mesures import _meme_tempo
from src.services.panneau.modele import ECART_VERSION_S, _mesures
from src.utils.concordance_paroles import (
    SEUIL_JUSTE,
    SEUIL_JUSTE_BIGRAMMES,
    lrc_dementi,
    paroles_de_reference,
    recouvrement,
    recouvrement_bigrammes,
)
from src.utils.seuils_durees import MEME_FICHIER_S
from src.utils.version_descriptors import porte_une_version
from src.utils.version_heritage import IndexSocles, famille_de, socle_parmi

#: Familles dont la fiche est une AUTRE PRISE que son original — ni la même
#: édition (radio edit, remaster, « Physical Version » : mêmes mesures, même LRC
#: attendus), ni le même beat ou la même voix (instrumental, a cappella).
FAMILLES_AUTRE_PRISE = frozenset(
    {"demo", "reference", "alternate", "snippet", "performance", "remix_named", "remix_bare"}
)


def autre_prise_hors_plateformes(track, ctx):
    """L'original d'une fiche qui est une AUTRE PRISE et n'a AUCUNE trace de
    plateforme (ni ID Spotify ni ID Deezer) — None sinon.

    Une telle fiche (démo, référence, live inédit, remix non officiel) n'a ni
    page SongBPM (SongBPM ne référence que le catalogue Spotify) ni LRC à elle :
    ce qu'elle porte de SongBPM ou de YouTube Music vient d'une recherche qui a
    servi l'original (mesuré 2026-09-28 : 106 fiches aux mesures SongBPM de leur
    original, 34 au LRC de leur original)."""
    if track.spotify_id or track.deezer_id:
        return None
    if famille_de(track.title) not in FAMILLES_AUTRE_PRISE:
        return None
    return socle_parmi(track.title, ctx.disco, ctx.memo("socles", lambda: IndexSocles(ctx.disco)))


def songbpm_de_l_original(track, ctx):
    """FORMEL. Une autre prise hors plateformes dont la durée SongBPM (à 2 s) ET
    le tempo SongBPM sont ceux de son original : la page SongBPM était celle de
    l'original — BPM, tonalité et durée avec (« All Day (Kendrick Lamar
    Reference) » 311 s / 123 bpm, comme *All Day*)."""
    socle = autre_prise_hors_plateformes(track, ctx)
    if socle is None or not socle.duration or not socle.audio.bpm:
        return None
    duree, bpm = _songbpm(ctx, track, "duration"), _songbpm(ctx, track, "bpm")
    try:
        if not duree or not bpm or abs(int(float(duree)) - int(socle.duration)) > MEME_FICHIER_S:
            return None
        if not _meme_tempo(float(bpm), float(socle.audio.bpm)):
            return None
    except ValueError:
        return None
    mesures = {o.field: str(o.value) for o in ctx.obs.get(track.id, []) if o.source == "songbpm"}
    return (
        f"durée {duree} s et tempo {bpm} SongBPM = ceux de « {socle.title} » — une "
        "version sans plateforme n'a pas de page SongBPM à elle",
        {"original": socle.id, "songbpm": mesures},
    )


def songbpm_copie_de_l_original(track, ctx):
    """Une VERSION (live, remix…) dont BPM ET durée SongBPM sont ceux de son
    original : la page était celle de l'original (Freeze « Louisville (Remix) »,
    196 s pour 193 s). Un INSTRUMENTAL n'est pas visé — même beat, même tempo
    attendus (décision utilisateur)."""
    if not porte_une_version(track.title) or famille_de(track.title) == "instrumental":
        return None
    if songbpm_de_l_original(track, ctx):
        return None  # formel : `songbpm_de_l_original`
    socle = socle_parmi(track.title, ctx.disco, ctx.memo("socles", lambda: IndexSocles(ctx.disco)))
    if socle is None:
        return None
    v = {f: _songbpm(ctx, track, f) for f in ("bpm", "duration")}
    o = {f: _songbpm(ctx, socle, f) for f in ("bpm", "duration")}
    # Une TONALITÉ lue des deux côtés et différente : deux pages SongBPM
    # distinctes, la coïncidence de tempo et de durée n'est pas une copie
    # (« Jamm - Remix » 5 mineur, « Jamm » 6 majeur, 2026-10-29).
    for f in ("key", "mode"):
        lue, originale = _songbpm(ctx, track, f), _songbpm(ctx, socle, f)
        if lue is not None and originale is not None and lue != originale:
            return None
    if v["bpm"] and v["duration"] and v == o:
        return (
            f"BPM {v['bpm']} et durée {v['duration']} s SongBPM identiques à « {socle.title} » "
            "— page de l'original ?",
            {"songbpm": v, "original": socle.id},
        )
    return None


def _songbpm(ctx, track, champ):
    for o in ctx.obs.get(track.id, []):
        if o.field == champ and o.source == "songbpm":
            return str(o.value)
    return None


# ── SongBPM posé par un titre CONTENU (avant la garde `cccebc7`) ────────────


_CHAMPS_SONGBPM = ("bpm", "key", "mode", "duration")


#: Ce que la fiche perd selon sa relation à la propriétaire de la page
#: (décision utilisateur 2026-10-30) : un AUTRE morceau, toute la mesure ; une
#: COUPE du même morceau (extrait, snippet, partie d'un tout, contenu), sa
#: durée seule — le tempo est le même. Une version (démo, remix) : l'humain.
_CHAMPS_RETIRES = {"autre_morceau": _CHAMPS_SONGBPM, "coupe": ("duration",)}


_LIBELLES_RELATION = {
    "autre_morceau": "un autre morceau",
    "coupe": "une coupe du même morceau",
    "version": "une autre version",
    "partie": "partie ou suite",
    None: "relation indécise",
}


def _signatures_songbpm(ctx) -> dict:
    """`{mesures SongBPM: [fiches]}` de la discographie (BPM ou tonalité lus)."""

    def fabrique():
        groupes = collections.defaultdict(list)
        for t in ctx.disco:
            m = tuple(_mesures(ctx, t, c).get("songbpm") for c in _CHAMPS_SONGBPM)
            if m[0] or m[1]:
                groupes[m].append(t)
        return groupes

    return ctx.memo("signatures_songbpm", fabrique)


def _juge_songbpm():
    """Le juge de la pose SongBPM, PUR (`titre_contenu_non_corrobore` n'ouvre
    aucun navigateur) : construit sans son `__init__`, qui journalise."""
    from src.scrapers.songbpm_scraper_v2 import SongBPMScraper

    return SongBPMScraper.__new__(SongBPMScraper)


def _tient_la_page(track, autre, duree_page) -> str | None:
    """« confirme », « contraire » ou None : ce que les CATALOGUES de la fiche
    (`TEMOINS_DE_RETRAIT`) disent de la durée de la page SongBPM. Une valeur que
    l'autre fiche porte aussi de la même source (copiée, ou lue sur la même
    page) n'est pas un témoin. « confirme » : toutes à ± 2 s ; « contraire » :
    toutes au-delà de `ECART_VERSION_S` (deux éditions d'un même enregistrement
    diffèrent encore en deçà) et aucune durée indépendante — vidéo comprise — à
    ± 2 s. Entre les deux, ou sans catalogue : None."""
    from src.utils.titre_annee import EXCLUES_SONGBPM, ORDRE_DES_TEMOINS, _duree

    obs, chez_l_autre = track.durations_observees or {}, autre.durations_observees or {}

    def propres(sources):
        for s in sources:
            d = _duree(obs.get(s))
            if d is not None and d != _duree(chez_l_autre.get(s)):
                yield abs(d - duree_page)

    ecarts = [e for s in ORDRE_DES_TEMOINS if s in TEMOINS_DE_RETRAIT for e in propres([s])]
    if not ecarts:
        return None
    if all(e <= MEME_FICHIER_S for e in ecarts):
        return "confirme"
    independants = propres(s for s in ORDRE_DES_TEMOINS if s not in EXCLUES_SONGBPM)
    if all(e > ECART_VERSION_S for e in ecarts) and all(e > MEME_FICHIER_S for e in independants):
        return "contraire"
    return None


def _durees_propres(track, autre) -> list[int]:
    """Les durées de la fiche que l'autre ne porte pas de la même source
    (copiées, ou lues sur la même page), SongBPM exclu — catalogues et vidéos."""
    from src.utils.titre_annee import EXCLUES_SONGBPM, ORDRE_DES_TEMOINS, _duree

    obs, chez_l_autre = track.durations_observees or {}, autre.durations_observees or {}
    return [
        d
        for s in ORDRE_DES_TEMOINS
        if s not in EXCLUES_SONGBPM
        and (d := _duree(obs.get(s))) is not None
        and d != _duree(chez_l_autre.get(s))
    ]


def _sans_catalogue(track, autre) -> bool:
    """Aucun catalogue (`TEMOINS_DE_RETRAIT`) de la fiche ne dit sa durée."""
    from src.utils.titre_annee import _duree

    obs, chez_l_autre = track.durations_observees or {}, autre.durations_observees or {}
    return not any(
        (d := _duree(obs.get(s))) is not None and d != _duree(chez_l_autre.get(s))
        for s in TEMOINS_DE_RETRAIT
    )


#: Liens Genius qui font de deux pages deux VERSIONS d'un même morceau.
_LIENS_DE_VERSION = frozenset({"remix_of", "version_of", "cover_of", "translation_of"})


def _paroles_comparees(track, autre) -> str | None:
    """« démenties » (paroles Genius d'un autre morceau : mots < 0,4 ou
    bigrammes < 0,1), « communes » (mots et bigrammes ≥ 0,6), sinon None —
    paroles absentes, trop courtes, ou entre les deux."""

    pa = paroles_de_reference(track.lyrics.text, track.lyrics.source)
    pb = paroles_de_reference(autre.lyrics.text, autre.lyrics.source)
    mots = recouvrement(pa, pb)
    if mots is None:
        return None
    if lrc_dementi(pa, pb):
        return "démenties"
    paires = recouvrement_bigrammes(pa, pb)
    if mots >= SEUIL_JUSTE and paires is not None and paires >= SEUIL_JUSTE_BIGRAMMES:
        return "communes"
    return None


def _partie_d_un_tout(track, autre, duree_page) -> bool:
    """La fiche NUMÉROTÉE est plus courte que la fiche nue (au-delà d'un écart
    d'édition) : une partie du tout, pas une suite. La page est à l'autre."""
    from src.utils.version_descriptors import titre_numerote

    propres = _durees_propres(track, autre)
    if not propres:
        return False
    if titre_numerote(track.title):
        return all(d < duree_page - ECART_VERSION_S for d in propres)
    return all(d > duree_page + ECART_VERSION_S for d in propres)


def relation_des_fiches(track, autre, duree_page) -> str | None:
    """Ce que sont deux fiches aux mesures SongBPM partagées, l'un des titres
    contenant l'autre (décision utilisateur 2026-10-30) : le juge des titres
    (`version_descriptors.relation_des_titres`), précisé par ce que Genius et
    les fiches en disent.

    - une relation `contient` entre elles : `COUPE` (« BULLY V1 », page du
      disque entier) ;
    - un autre lien Genius entre les deux pages : `VERSION` (remix_of…), ou
      None (un sample, une interpolation : le titre ne suffit plus) ;
    - un titre JOINT dont une partie est l'autre (« Bad Mood / Shit on You ») :
      None ;
    - `PARTIE` (« Civilisé, partie 1 » / « Civilisé ») : des paroles Genius
      démenties font une suite, `AUTRE_MORCEAU` (« Argent noir » / « Argent
      noir part. 3 ») ; des paroles communes et une partie plus courte que le
      tout, une `COUPE` ; sinon None ;
    - `AUTRE_MORCEAU` aux paroles communes : None (le titre trompe)."""
    from src.utils.contenants import ids_contenus, parties_du_titre
    from src.utils.version_descriptors import (
        AUTRE_MORCEAU,
        COUPE,
        PARTIE,
        VERSION,
        relation_des_titres,
        titres_equivalents,
    )

    if autre.id in ids_contenus(track) or track.id in ids_contenus(autre):
        return COUPE
    liens = {
        r.get("type")
        for x, y in ((track, autre), (autre, track))
        for r in (x.relationships or [])
        if isinstance(r, dict) and y.genius_url and r.get("url") == y.genius_url
    }
    if liens:
        return VERSION if liens & _LIENS_DE_VERSION else None
    for x, y in ((track, autre), (autre, track)):
        if any(titres_equivalents(p, y.title) for p in parties_du_titre(x.title)):
            return None
    relation = relation_des_titres(track.title, autre.title)
    paroles = _paroles_comparees(track, autre)
    if relation == PARTIE:
        if paroles == "démenties":
            return AUTRE_MORCEAU
        if paroles == "communes" and _partie_d_un_tout(track, autre, duree_page):
            return COUPE
        return None
    if relation == AUTRE_MORCEAU and paroles == "communes":
        return None
    return relation


def songbpm_titre_contenu(track, ctx):
    """Les mesures SongBPM posées par un titre CONTENU dans l'autre, avant la
    garde de pose `cccebc7` (2026-10-29) : deux fiches de l'artiste aux mesures
    SongBPM IDENTIQUES dont l'un des titres contient l'autre avec un mot en plus
    (« Maybe » / « Maybe So », « Tree » / « That Tree ») — le juge de la pose
    (`titre_contenu_non_corrobore`) les refuserait aujourd'hui sans durée
    indépendante à ± 2 s.

    La page est à l'autre quand ses catalogues la CONFIRMENT et que ceux de la
    fiche la CONTREDISENT — ou que la fiche n'a aucun catalogue et aucune durée
    (vidéo comprise) à celle de la page. La fiche perd alors, selon la relation
    des deux (`relation_des_fiches`, décision utilisateur 2026-10-30), toute la
    mesure (un autre morceau : « Tree » / « That Tree ») ou sa durée seule (une
    coupe du même morceau : « Extrait ULTRA », « Jesus Walks Snippet »,
    « Civilisé, partie 1 ») — `retirer` et `champs` posés, une règle tranche.
    Une version (démo, remix) ou une relation indécise va à l'humain ; avec des
    catalogues qui démentent, une relation indécise garde la règle du
    2026-10-29 (toute la mesure). Deux fiches que leurs catalogues confirment
    sont un même enregistrement : aucun cas. Le reste (rien ne confirme, un
    écart d'édition) va à l'humain, une fois par paire : sur la fiche que rien
    ne confirme, sinon au plus petit id. Sans durée SongBPM, rien ne dit à qui
    la page revient : aucun cas (7 paires « Jail » / « Jail, Pt. 2 » au BPM
    égal, 2026-10-29). Les jumelles « titre + année » sont du ressort de
    `jumelle_annee`."""
    from src.utils.titre_annee import _duree, jumelles

    mesures = tuple(_mesures(ctx, track, c).get("songbpm") for c in _CHAMPS_SONGBPM)
    duree_page = _duree(mesures[3])
    autres = [t for t in _signatures_songbpm(ctx).get(mesures, ()) if t.id != track.id]
    if duree_page is None or not autres:
        return None
    titres = ctx.memo("titres_disco", lambda: [(t.id, t.title) for t in ctx.disco])
    des_jumelles = {jid for jid, _ in jumelles(track.id, track.title, titres)}
    juge = ctx.memo("juge_songbpm", _juge_songbpm)
    lues = dict(zip(_CHAMPS_SONGBPM, mesures, strict=True))
    indecis = []
    for autre in autres:
        if autre.id in des_jumelles:
            continue
        page = {"title": autre.title, "duration": duree_page}
        if not juge.titre_contenu_non_corrobore(page, track.title, None, None):
            continue  # titres égaux, annotation, ou aucun ne contient l'autre
        fiche = _tient_la_page(track, autre, duree_page)
        cote = _tient_la_page(autre, track, duree_page)
        preuves = {
            "songbpm": lues,
            "autre": autre.id,
            "fiche": fiche or "aucune",
            "l_autre": cote or "aucune",
        }
        if "confirme" == fiche == cote or (fiche == "confirme" and cote == "contraire"):
            continue
        if cote == "confirme":
            relation = relation_des_fiches(track, autre, duree_page)
            preuves["relation"] = relation or "indécise"
            champs = _CHAMPS_RETIRES.get(relation)
            # La page est à l'autre : ses catalogues la confirment, ceux de la
            # fiche la démentent — ou la fiche n'en a aucun, et aucune de ses
            # durées (vidéo comprise) n'est celle de la page.
            a_l_autre = fiche == "contraire" or (
                _sans_catalogue(track, autre)
                and all(abs(d - duree_page) > MEME_FICHIER_S for d in _durees_propres(track, autre))
            )
            if fiche == "contraire" and relation is None:
                champs = _CHAMPS_SONGBPM  # la règle du 2026-10-29 : le titre ne dit rien
            if a_l_autre and champs:
                quoi = "la durée SongBPM" if champs == ("duration",) else "les mesures SongBPM"
                return (
                    f"{quoi} de « {autre.title} » (#{autre.id}, {duree_page} s, que ses "
                    f"catalogues confirment) : « {track.title} » "
                    + (
                        "la dément"
                        if fiche == "contraire"
                        else "n'a aucun catalogue qui la soutienne"
                    )
                    + f" ({_LIBELLES_RELATION[relation]})",
                    {
                        **preuves,
                        "retirer": True,
                        "champs": list(champs),
                        "track_ids": [track.id],
                        "garder": autre.id,
                    },
                )
        if (cote == "confirme") or (fiche != "confirme" and track.id < autre.id):
            indecis.append((autre, preuves))
    if indecis:
        autre, preuves = indecis[0]
        return (
            f"mesures SongBPM partagées avec « {autre.title} » (#{autre.id}), un titre contenu "
            f"dans l'autre — les catalogues ne disent pas à qui elles reviennent, ou "
            f"le tempo peut différer (ici : {preuves['fiche']}, là : {preuves['l_autre']}"
            + (
                f", {_LIBELLES_RELATION.get(preuves['relation'], preuves['relation'])})"
                if "relation" in preuves
                else ")"
            ),
            preuves,
        )
    return None
