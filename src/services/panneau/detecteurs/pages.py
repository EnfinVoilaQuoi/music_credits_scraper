"""Pages Genius : sans info, annotée sans trace, traduction, remplaçante ; fiche
créée par une règle et restée sans trace.
"""

from __future__ import annotations

import re

from src.services.panneau.detecteurs.credits import _horodatage
from src.utils.track_validation import sans_info


def page_sans_info(track, _ctx=None):
    """Page Genius lue qui ne dit rien (🕳️) : morceau poubelle ou vrai inédit."""
    if sans_info(track):
        return ("page Genius lue sans aucune information (🕳️)", {})
    return None


def page_annotee_sans_trace(track, ctx=None):
    """URL Genius `-annotated` (le tag « Non-Music ») SANS SORTIE OFFICIELLE :
    ni identifiant Spotify, Deezer ou Apple, ni place dans la liste Deezer de
    son album (`sortie_officielle`, décision utilisateur 2026-11-10 : on ne
    garde que ce qui est sorti — skit d'album, vrai morceau mal tagué, piste
    parlée). Une vidéo ne protège plus la page : les skits des « Snippet
    Tape » d'Eminem en ont une. C'est ainsi qu'on a trouvé les pages poubelles
    du 2026-09-26 (29 supprimées sur 47). Une page qui ne dit rien
    (`sans_info`) est déjà montrée pour information (🕳️, décision utilisateur
    2026-10-26) : elle n'est pas une décision de plus (« NICE THAT », « Real
    shit », 2026-10-29)."""
    from src.utils.sortie_officielle import a_un_identifiant, page_non_music

    sortis = ctx.non_music_sortis if ctx is not None else set()
    if (
        page_non_music(track)
        and not a_un_identifiant(track)
        and track.id not in sortis
        and not sans_info(track)
    ):
        return ("page Genius « Non-Music » sans sortie officielle", {})
    return None


#: Les corrections de règle qui CRÉENT une fiche (`revue_auto`, type de
#: l'annulation) : une piste Deezer « absente » (règle C, DA1, A1, R1…) ou un
#: remix d'un tiers venu de Kworb.
_ANNULATIONS_CREATRICES = ("fiche_deezer", "fiche_kworb")


def fiches_creees_par_regle(corrections, tracks) -> dict[int, dict]:
    """PUR. `{track_id: {"correction", "detecteur", "le"}}` des fiches de
    `tracks` créées par une correction de règle encore en vigueur
    (`corrections` : `corrections_revue`, annulation décodée), retrouvées par l'ID
    noté à la création ; par leur `deezer_id` pour les corrections Deezer d'avant
    le 2026-12-22, qui ne le notaient pas."""
    par_deezer = {}
    for t in tracks:
        if t.id and t.deezer_id:
            par_deezer.setdefault(str(t.deezer_id), t.id)
    ids = {t.id for t in tracks if t.id}
    creees: dict[int, dict] = {}
    for c in corrections:
        if c.get("retablie_at"):
            continue
        annulation = c.get("annulation") or {}
        genre = annulation.get("type")
        if genre not in _ANNULATIONS_CREATRICES:
            continue
        if genre == "fiche_deezer" and "creee" not in annulation:
            tid = par_deezer.get(str(annulation.get("deezer_id")))
        else:
            tid = annulation.get("creee") if annulation.get("creee") in ids else None
        if tid is None:
            continue
        creees.setdefault(
            tid,
            {"correction": c.get("id"), "detecteur": c.get("detecteur"), "le": c.get("applied_at")},
        )
    return creees


#: Autres fiches d'un disque, à page Genius ET ID Spotify, qui le prouvent.
FICHES_QUI_PROUVENT_UN_DISQUE = 2


def _sur_un_disque_prouve(track, ctx) -> bool:
    """La fiche créée a une place sur une parution dont au moins
    `FICHES_QUI_PROUVENT_UN_DISQUE` autres fiches de l'artiste ont une page Genius
    et un ID Spotify : le disque est bien le sien, la piste aussi — son absence
    de Spotify n'est que l'échec de la recherche (la fiche s'appelle « X (Version
    <disque>) », Spotify sert « X ») : rien à décider (2026-12-21). Un disque
    dont AUCUNE piste n'a de trace ailleurs (Outkast *Live at Lollapalooza*,
    20 fiches) reste au panneau."""
    positions = ctx.positions or {}
    disques = {p["release_id"] for p in positions.get(track.id, ())}
    if not disques:
        return False
    prouvees: dict = {}
    for t in ctx.disco:
        if t.id == track.id or not (t.genius_id and t.spotify_id):
            continue
        for rid in {p["release_id"] for p in positions.get(t.id, ())} & disques:
            prouvees[rid] = prouvees.get(rid, 0) + 1
    return any(n >= FICHES_QUI_PROUVENT_UN_DISQUE for n in prouvees.values())


def creee_sans_trace(track, ctx=None):
    """Fiche CRÉÉE par une règle (règle C, DA1, A1, Kworb…) qui, une fois son
    étape identité passée, n'a ni ID Spotify ni vidéo : rien d'autre que la
    piste qui l'a fait naître ne la confirme — l'humain (CORRECTIFS, règle C,
    décision du 2026-11-19). « Passée » = Spotify a répondu « pas là » APRÈS
    la création (`spotify_id_checked_at`) ; avant, c'est un run qui manque,
    pas une décision."""
    if ctx is None or track.id not in ctx.creees_par_regle:
        return None
    if track.spotify_id or track.youtube_url or track.videos:
        return None
    origine = ctx.creees_par_regle[track.id]
    cree, verifie = _horodatage(origine.get("le")), _horodatage(track.spotify_id_checked_at)
    if cree is None or verifie is None or verifie < cree:
        return None
    if _sur_un_disque_prouve(track, ctx):
        return None
    return (
        f"fiche créée par règle ({origine.get('detecteur')}) le {cree:%Y-%m-%d}, "
        "sans ID Spotify ni vidéo après l'étape identité",
        {"correction": origine.get("correction"), "empreinte": f"cree:{origine.get('correction')}"},
    )


def morceau_cache_annonce(track, ctx=None):
    """Les paroles Genius, ou la page Discogs du disque, annoncent un MORCEAU CACHÉ au bout de celui-ci (« [Morceau
    caché - "Poisson"] », Vald « Taga ») : il a droit à sa fiche (décision utilisateur
    2026-12-28). L'humain la crée ou la relie ; le texte coupé, l'annonce disparaît."""
    from src.utils.morceaux_caches import annonce, relations_cache, titre_annonce

    genius = track.lyrics.source in (None, "genius")
    ligne = annonce(track.lyrics.text) if genius else None
    if ligne is None:
        if ctx is None or track.id not in ctx.caches_discogs or relations_cache(track):
            return None
        titre = ctx.caches_discogs[track.id]
        return (
            "Discogs annonce un morceau caché au bout de cette piste"
            + (f" : « {titre} »" if titre else ", sans titre"),
            {"annonce": None, "titre": titre, "empreinte": f"cache:discogs:{titre or ''}"},
        )
    titre = titre_annonce(ligne)
    return (
        f"les paroles annoncent un morceau caché : {ligne}",
        {"annonce": ligne, "titre": titre, "empreinte": f"cache:{ligne}"},
    )


def page_remplacante(track, ctx):
    """La page Genius de la fiche est supprimée et la recherche a trouvé une ou
    plusieurs pages au même titre, sans pouvoir trancher : plusieurs candidates,
    aucun second indice (disque, durée), ou l'artiste n'y est pas crédité
    (`pages_supprimees.chercher_remplacantes`, 2026-12-19)."""
    suites = ctx.pages_candidates.get(track.id)
    if not suites:
        return None
    from src.services.pages_supprimees import Candidate

    prises = ctx.memo("pages_genius", lambda: {t.genius_id for t in ctx.disco if t.genius_id})
    pages = sorted((Candidate.de_cle(s) for s in suites), key=lambda p: p.genius_id)
    pages = [p for p in pages if p.genius_id not in prises]
    if not pages:
        return None
    return (
        f"sa page Genius #{track.genius_id} est supprimée ; la remplaçante ? "
        + " ; ".join(
            f"« {p.titre} » de {p.artiste}"
            + (f" ({p.album})" if p.album else "")
            + f" {p.adresse}"
            + ("" if p.credite else " — l'artiste n'y est pas crédité")
            for p in pages
        ),
        {
            # Les seules que l'action peut rattacher.
            "pages": [[p.genius_id, p.artiste] for p in pages if p.credite],
            "empreinte": "p" + ",".join(str(p.genius_id) for p in pages),
        },
    )


_LANGUES_DE_TRADUCTION = (
    "english|french|fran[cç]ais|anglais|spanish|german|italian|portuguese|russian|turkish|"
    "hindi|arabic|polish|dutch|japanese|korean|chinese"
)


_TRADUIT = r"translat(?:e|ed|ions?)"


#: « Seum (english translate) », « [English Translation] », « Racailles English
#: translation », « traduction anglaise ». La langue est exigée : « Lost in
#: Translation » de Logic est un morceau.
_TRADUCTION_DANS_LE_TITRE_RE = re.compile(
    rf"\b(?:{_LANGUES_DE_TRADUCTION})\s+{_TRADUIT}\b|\btraduction\s+(?:anglaise|fran[cç]aise)\b",
    re.IGNORECASE,
)


#: Les pages des comptes de traduction de Genius (« Genius-hindi-translations-… »,
#: « Genius-traductions-francaises-… ») et le même descripteur dans l'adresse.
_TRADUCTION_DANS_L_ADRESSE_RE = re.compile(
    rf"genius\.com/genius-[a-z0-9-]*(?:translations?|traductions?|traducoes|traducciones)-"
    rf"|-(?:{_LANGUES_DE_TRADUCTION})-{_TRADUIT}-lyrics",
    re.IGNORECASE,
)


def est_page_de_traduction(titre: str | None, adresse: str | None) -> bool:
    """PUR. La page Genius d'une TRADUCTION (la relation `translation_of` n'est
    sur aucune fiche, mesuré le 2026-11-06) : ni « Lost in Translation », ni une
    version chantée (« (english version) » de MC Solaar, « (French Version) »)."""
    from src.utils.pages_genius import titre_de_traduction

    return bool(
        titre_de_traduction(titre)
        or _TRADUCTION_DANS_LE_TITRE_RE.search(titre or "")
        or _TRADUCTION_DANS_L_ADRESSE_RE.search(adresse or "")
    )


def page_traduction(track, _ctx=None):
    """Une page de traduction n'est pas un morceau, et elle prend le média de
    l'original : la vidéo devient « partagée » chez l'artiste et sort de son total
    (« Seum » 5 538 vues chez Vald, 2 265 391 chez Tunisiano, 5,2 M écartés sur 3
    fiches, 2026-11-06). Une page DÉSACTIVÉE reste une ligne de `tracks` et
    continuerait à partager la vidéo (`_recalculer_vues_ytm`) : la règle la
    supprime et la note supprimée, comme les pages de prose."""
    if not track.genius_id or not est_page_de_traduction(track.title, track.genius_url):
        return None
    return (
        f"page de traduction ({track.genius_url}) : ce n'est pas un morceau",
        {"impact": 0},
    )
