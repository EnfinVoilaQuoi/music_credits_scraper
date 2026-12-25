"""Streams Spotify (Kworb / pages web) et YouTube Music (+ vues vidéos) — sans widget.

Extrait du worker `src/gui/workers/streams.py` (2026-09-14). Le provider
(`StreamsProvider`) possède les clients ; ici la boucle par source, l'épinglage
du canal YTM, le résumé et le hook de confirmation Kworb (GUI : dialog ;
headless : listé, jamais appliqué).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from src.config import settings
from src.enrichment.providers.streams import StreamsProvider
from src.models import Artist
from src.scrapers.spotify_pathfinder_scraper import libelle as libelle_spotify
from src.services.runtime import Bilan, Hooks, Runtime
from src.utils.logger import etape_de_flux, get_logger

logger = get_logger(__name__)


#: Les deux sources du champ `spotify_streams`. L'ordre n'a **aucun effet sur la
#: donnée** : chacune déclare ce qu'elle a vu, et `reconcile_spotify_streams`
#: (appliqué par le repository) désigne la valeur retenue selon
#: `settings.streams_master`. On garde la maître en tête par simple courtoisie
#: d'affichage — sa progression s'affiche en premier.
_STREAM_SOURCES = ("kworb", "spotify_web")


def _stream_sources() -> tuple[str, ...]:
    master = settings.streams_master
    return (master, *(s for s in _STREAM_SOURCES if s != master))


@dataclass(frozen=True)
class OptionsStreams:
    """Les cases du dialogue « Nb Streams ». Trois sources Spotify de coûts TRÈS
    différents : Kworb (une page), la page artiste Spotify (auditeurs mensuels +
    top 10) et le crawl complet (une page par morceau). `track_ids` restreint le
    volet YouTube (streams YTM et vues) ; il ne touche PAS aux sources Spotify —
    Kworb rend une page entière quoi qu'on demande."""

    kworb: bool = True
    spotify_web: bool = True
    # Par défaut (décision utilisateur 2026-10-10) : Kworb ne liste rien sous
    # ~100 000 streams, seules les pages d'album Spotify les donnent.
    spotify_full: bool = True
    ytm: bool = True
    ytm_channel: str = ""
    track_ids: frozenset[int] | None = None
    #: `track_ids` est l'ensemble des morceaux ACTIFS (l'artiste a une page
    #: désactivée), pas une sélection : les totaux de l'artiste restent entiers.
    #: Confondus, plus aucun total d'album YouTube Music ne s'écrivait pour les
    #: 71 artistes concernés (2026-12-22).
    tous_les_actifs: bool = False
    #: Les fiches NOMMÉES (`--fiches`), à part de `track_ids` : celui-ci est
    #: aussi l'ensemble des actifs dès qu'un artiste a une page désactivée, et
    #: ne dit donc pas « ces seules fiches ». Restreint le crawl Spotify à
    #: leurs pages titre (ni file par péremption, ni passe des albums).
    fiches: frozenset[int] | None = None

    @property
    def spotify_web_effectif(self) -> bool:
        # Le crawl complet commence par la page artiste de toute façon.
        return self.spotify_web or self.spotify_full


@dataclass
class BilanStreams(Bilan):
    #: Les dicts rendus par les providers, clés `spotify` / `spotify_web` / `ytm`
    #: / `video_views` — c'est ce que `resume()` lit.
    results: dict = field(default_factory=dict)


def _epingler_canal_ytm(runtime: Runtime, artist: Artist, brut: str) -> None:
    """Canal YTM saisi (@handle, lien ou UC...) → épinglé comme MANUEL."""
    from src.api.ytmusic_api import YTMusicAPI

    resolved = YTMusicAPI().resolve_channel(brut)
    if resolved:
        runtime.data_manager.set_artist_ytm_channel(artist.id, resolved, source="manual")
    else:
        logger.warning(f"Canal YTM non résolu: {brut!r} — recherche automatique utilisée")


@etape_de_flux("Streams")
def run(
    runtime: Runtime,
    artist: Artist,
    options: OptionsStreams,
    hooks: Hooks,
    provider: StreamsProvider | None = None,
) -> BilanStreams:
    """À appeler HORS de la boucle (le crawl Spotify passe par `run_sync`),
    sous `run_scope(Flow.STREAMS)`. Le provider est créé ici et FERMÉ ici."""
    bilan = BilanStreams()
    dm = runtime.data_manager
    provider = provider or StreamsProvider()
    results = bilan.results
    # Un ARRÊT saute la suite ; une source en échec, non.
    arrete = False
    try:
        demandees = {"kworb": options.kworb, "spotify_web": options.spotify_web_effectif}
        if any(demandees.values()):
            for source in _stream_sources():
                if not demandees[source]:
                    continue
                if hooks.should_stop():
                    bilan.interrompu(f"arrêt demandé avant {source}")
                    arrete = True
                    break
                label = "Spotify (Kworb)" if source == "kworb" else libelle_spotify()
                hooks.progress(0, 0, artist.name, label)
                cle = "spotify" if source == "kworb" else "spotify_web"
                try:
                    if source == "kworb":
                        results[cle] = provider.fetch_spotify(artist, dm)
                        _signalements_kworb(dm, artist, results[cle])
                    else:
                        nommees = {} if options.fiches is None else {"fiches": options.fiches}
                        results[cle] = provider.fetch_spotify_web(
                            artist,
                            dm,
                            stop_requested=hooks.should_stop,
                            full_crawl=options.spotify_full,
                            **nommees,
                        )
                except Exception as e:
                    logger.exception(f"Source streams {source} en échec")
                    results[cle] = {"error": str(e) or type(e).__name__}
                _dire_l_echec(bilan, label, results[cle])
            if not arrete and demandees["spotify_web"] and hooks.should_stop():
                bilan.signaler("arrêt demandé pendant les sources Spotify")
                arrete = True

        if options.ytm and not arrete:
            if hooks.should_stop():
                bilan.signaler("arrêt demandé avant YouTube Music")
            else:
                hooks.progress(0, 0, artist.name, "YouTube Music")
                try:
                    if options.ytm_channel:
                        _epingler_canal_ytm(runtime, artist, options.ytm_channel)
                    ids = set(options.track_ids) if options.track_ids is not None else None
                    artiste_entier = ids is None or options.tous_les_actifs
                    results["ytm"] = provider.fetch_ytm(
                        artist,
                        dm,
                        track_ids=ids,
                        totaux_d_album=artiste_entier,
                        stop_requested=hooks.should_stop,
                    )
                    if results["ytm"].get("interrompu"):
                        bilan.signaler("arrêt demandé pendant YouTube Music")
                    elif artiste_entier and (results["ytm"].get("identity") or {}).get(
                        "status"
                    ) not in ("aborted", None):
                        # Tous les totaux de l'artiste viennent du verdict ACTUEL
                        # des vues comptées : un score changé ensuite les fera
                        # recalculer (`regles`, portier « recherche_youtube »).
                        from src.services import regles

                        regles.marquer(dm, artist.name, "recherche_youtube")
                    if results["ytm"].get("canal_introuvable"):
                        # Pas « zéro stream » : aucun canal lisible. Un bilan
                        # propre cachait un artiste resté à 0 run après run.
                        bilan.erreurs.append("YouTube Music : aucun canal lisible")
                    if results["ytm"].get("albums_brides"):
                        # Partiel, pas en échec : relancer plus tard suffit.
                        bilan.erreurs.append(
                            f"YouTube Music bridé : {len(results['ytm']['albums_brides'])} "
                            "album(s) non lu(s) — relancer plus tard"
                        )
                    # Media 5 : vues + nature (clip/show/audio) des vidéos — batch
                    # YT mutualisé avec les streams. SÉPARÉ de ytm_streams.
                    # Défensif : n'interrompt pas la récupération des streams.
                    if not hooks.should_stop():
                        try:
                            fresh = dm.get_artist_tracks(artist.id)
                            results["video_views"] = provider.fetch_video_views(
                                artist, fresh, dm, track_ids=ids
                            )
                        except Exception:
                            logger.exception("Vues clips échouées")
                            bilan.erreurs.append("vues vidéos")
                except Exception as e:
                    logger.exception("YouTube Music en échec")
                    results["ytm"] = {"error": str(e) or type(e).__name__}
                    _dire_l_echec(bilan, "YouTube Music", results["ytm"])

        # Après YouTube Music, que sauterait un bilan déjà incomplet.
        if reste := reste_du_plafond(results.get("spotify_web") or {}):
            bilan.signaler(f"Spotify : plafond de lectures atteint, {reste}")

        # Rapprochements INCERTAINS Kworb (ex. « Matrix » ≈ « Matrix (Intro) ») :
        # à faire confirmer par un humain — le hook décide comment.
        spotify = results.get("spotify") or {}
        suggestions = spotify.get("suggestions") or []
        if suggestions:
            hooks.confirmer_kworb(suggestions, spotify.get("kworb_updated"))
    finally:
        provider.close()
    return bilan


def _dire_l_echec(bilan: Bilan, label: str, resultat: dict | None) -> None:
    """Une source en erreur ou abandonnée rend l'étape INCOMPLÈTE : trois sources
    en échec se disaient « complet » (2026-12-22). Un artiste sans ID Spotify n'est
    pas une panne : dit, l'étape reste complète."""
    motif = (resultat or {}).get("error") or (resultat or {}).get("aborted")
    if not motif and (laisses := (resultat or {}).get("abstentions")):
        motif = f"{len(laisses)} compteur(s) laissé(s), page Spotify muette"
    if not motif:
        return
    if resultat.get("sans_identite"):
        bilan.erreurs.append(f"{label} : {motif}")
    else:
        bilan.signaler(f"{label} : {motif}")


def reste_du_plafond(resultat: dict) -> str:
    """PUR. Ce que le plafond de lectures Spotify a laissé, ou une chaîne vide.
    L'étape se disait complète (2026-12-22 : Future, 359 morceaux lus sur 1 035)."""
    morceaux, albums = resultat.get("non_lus") or 0, resultat.get("albums_reportes") or 0
    parties = []
    if morceaux:
        parties.append(f"{morceaux} morceau(x) non lu(s)")
    if albums:
        parties.append(f"{albums} total(aux) d'album reporté(s)")
    return " et ".join(parties)


def _signalements_kworb(dm, artist: Artist, resultat: dict) -> None:
    """Ce que Kworb a trouvé à trancher devient des signalements du panneau
    « À trancher » — seulement sur un passage RÉUSSI : une erreur réseau ne doit
    pas effacer ce qu'un passage précédent avait trouvé."""
    from src.services import revue

    if not resultat or "error" in resultat or "a_trancher" not in resultat:
        return
    for code in revue.CODES_KWORB:
        cas = [
            revue.cas_de_run(code, d["track"], d["morceau"], d["motif"], d["preuves"], d["impact"])
            for d in resultat["a_trancher"]
            if d["detecteur"] == code
        ]
        if code not in revue.CODES_PROPOSITIONS_KWORB:
            dm.remplacer_signalements(artist.id, code, cas)
    _propositions_kworb(dm, artist, resultat)


def _propositions_kworb(dm, artist: Artist, resultat: dict) -> None:
    """Les propositions EN ATTENTE (rapprochement flou, variante ou remix à
    classer) : jusqu'ici seul le dialogue du run les montrait, et « Plus tard »
    les perdait jusqu'au run suivant. Elles vivent désormais au panneau, avec
    leurs décisions ; une proposition décidée n'est plus reproposée
    (`kworb_links_manager`), donc ne revient pas ici non plus."""
    from src.services import revue

    suggestions = resultat.get("suggestions") or []
    par_id = {t.id: t for t in dm.get_artist_tracks(artist.id)} if suggestions else {}
    date = resultat.get("kworb_updated")
    variantes, floues = [], []
    for s in suggestions:
        preuves = {**s, "kworb_date": str(date) if date else None, "empreinte": s["kworb_title"]}
        if s.get("kind"):
            track = par_id.get(s.get("parent_track_id") or s.get("track_id"))
            motif = f"{s['kind']} Kworb à classer" + (
                f" — socle « {s['parent_title']} »" if s.get("parent_title") else ""
            )
            variantes.append(
                revue.cas_de_run(
                    "kworb_proposition", track, s["kworb_title"], motif, preuves, s["streams"]
                )
            )
        else:
            track = par_id.get(s.get("track_id"))
            motif = f"Kworb « {s['kworb_title']} » ≈ « {s.get('db_title')} » ({s['score']:.0%})"
            floues.append(
                revue.cas_de_run(
                    "kworb_a_confirmer", track, s["kworb_title"], motif, preuves, s["streams"]
                )
            )
    dm.remplacer_signalements(artist.id, "kworb_proposition", variantes)
    dm.remplacer_signalements(artist.id, "kworb_a_confirmer", floues)


def track_ids_actifs(
    runtime: Runtime,
    artist: Artist,
    ids: Iterable[int] | None,
    *,
    inclure_desactives: bool = False,
) -> frozenset[int] | None:
    """Restreint des identifiants aux morceaux NON désactivés. `None` (pas de
    restriction) devient l'ensemble des actifs seulement s'il y a des
    désactivés — sinon reste `None` (aucun filtre côté updaters).
    `inclure_desactives` (option de run, 2026-11-22) : aucun filtre."""
    if inclure_desactives:
        return None if ids is None else frozenset(ids)
    desactives = runtime.disabled.load_disabled_tracks(artist.name)
    if ids is not None:
        return frozenset(i for i in ids if i not in desactives)
    if not desactives:
        return None
    return frozenset(t.id for t in artist.tracks if t.id is not None and t.id not in desactives)


def resume(bilan: BilanStreams, options: OptionsStreams) -> str:
    """Résumé affiché après une passe « Nb Streams ».

    Pure : ne lit que le dict `results` rempli par les providers. Extraite de
    la closure du worker le 2026-09-05 — elle porte une dizaine de décisions
    (échec, abandon du gate d'identité, troncature des listes à 8 entrées,
    verdicts du canal YTM) que rien ne vérifiait.
    """
    texte = build_summary(bilan.results, spotify_full_crawl=options.spotify_full)
    en_attente = len((bilan.results.get("spotify") or {}).get("suggestions") or [])
    if en_attente:
        texte += f"\n\n🎚️ {en_attente} proposition(s) Kworb à classer → bouton « À trancher »"
    if not bilan.complete:
        texte += f"\n\n⚠️ Run INCOMPLET : {bilan.motif}"
    if bilan.erreurs:
        texte += f"\n⚠️ Erreurs : {', '.join(bilan.erreurs)}"
    return texte


def build_summary(results: dict, *, spotify_full_crawl: bool) -> str:
    lines = ["Récupération terminée !\n"]
    if "spotify" in results:
        r = results["spotify"]
        if "error" in r:
            lines.append(f"Spotify : ❌ {r['error']}")
        else:
            lines.append(
                f"Spotify : {r.get('matched', 0)} matchés, "
                f"{r.get('unmatched', 0)} non matchés, "
                f"{r.get('albums_updated', 0)} albums"
            )
            # Rapprochements FLOUS (coquilles/ponctuation) à vérifier :
            # le stream est écrit mais le match n'est pas exact.
            fuzzy = r.get("fuzzy_matched") or []
            if fuzzy:
                lines.append("\n≈ Rapprochés (vérifie que c'est le bon morceau) :")
                for kw, db, score in fuzzy[:8]:
                    lines.append(f"   • Kworb « {kw} » → base « {db} » ({score:.0%})")
                if len(fuzzy) > 8:
                    lines.append(f"   … et {len(fuzzy) - 8} autre(s) (voir logs)")
            # Renditions (Live, Bonus Track, Unplugged…) rattachées à leur
            # morceau souche — hors total, visibles dans l'onglet Streams.
            renditions = r.get("renditions_rattachees") or []
            if renditions:
                total = sum(st for _, _, st in renditions)
                lines.append(
                    f"\n🎚️ {len(renditions)} version(s) alternative(s) rattachée(s) "
                    f"({total:,} streams, hors totaux) :".replace(",", " ")
                )
                for kw, parent, streams in renditions[:8]:
                    lines.append(f"   • « {kw} » → {parent} — {streams:,}".replace(",", " "))
                if len(renditions) > 8:
                    lines.append(f"   … et {len(renditions) - 8} autre(s) (voir logs)")
            # Un ID Spotify sur DEUX lignes de l'artiste : rien n'est écrit pour
            # lui, c'est à fusionner (ou à départager) à la main.
            partages = r.get("ids_partages") or []
            if partages:
                lines.append(
                    "\n⚠️ ID Spotify porté par plusieurs morceaux (rien écrit, à départager) :"
                )
                for sid, titres in partages[:8]:
                    lines.append(f"   • {sid} : {' | '.join(titres)}")
            retirees = r.get("observations_retirees") or []
            if retirees:
                lines.append(
                    f"🧹 {len(retirees)} ancienne(s) valeur(s) Kworb retirée(s) (ID non "
                    "attribuable) — la page Spotify reprend la main : " + " ; ".join(retirees[:8])
                )
            doublons = r.get("doublons_evidents") or []
            if doublons:
                lines.append(
                    f"🔁 {len(doublons)} doublon(s) évident(s) de fiche (même titre ou même "
                    "prise) : streams écrits sur la première, à fusionner — "
                    + " ; ".join(" | ".join(titres) for _, titres in doublons[:6])
                )
            # L'ID en base désigne une AUTRE version que le titre de la ligne :
            # signature d'un ID mal attribué, à passer par « Vérifier les
            # identifiants Spotify ».
            suspectes = r.get("variantes_suspectes") or []
            if suspectes:
                lines.append("\n🔀 ID dont le titre Spotify est une autre version (à vérifier) :")
                for base, spotify, _sid in suspectes[:8]:
                    lines.append(f"   • base « {base} » ↔ Spotify « {spotify} »")
                if len(suspectes) > 8:
                    lines.append(f"   … et {len(suspectes) - 8} autre(s) (voir logs)")
            mal_places = r.get("ids_mal_places") or []
            if mal_places:
                lines.append(
                    f"\n🔀 {len(mal_places)} ID Spotify posé(s) sur une autre fiche que celle "
                    "du titre — streams donnés à la bonne fiche, ID à déplacer :"
                )
                for _sid, porteur, bonne in mal_places[:8]:
                    lines.append(f"   • « {porteur} » porte l'ID de « {bonne} »")
                if len(mal_places) > 8:
                    lines.append(f"   … et {len(mal_places) - 8} autre(s) (voir logs)")
            ecartees = r.get("lignes_ecartees") or []
            if ecartees:
                lines.append("\n⤫ Lignes écartées (autre enregistrement, même titre) :")
                for kw, streams, base in ecartees[:8]:
                    lines.append(f"   • « {kw} » — {streams:,} ≠ « {base} »".replace(",", " "))
            # Morceaux présents sur Kworb mais introuvables en base : soit un
            # raté de matching, soit un titre absent de la discographie.
            details = r.get("unmatched_details") or []
            if details:
                lines.append("\n⚠️ Sur Kworb mais pas reliés en base :")
                for title, streams in details[:8]:
                    lines.append(f"   • {title} — {streams:,} streams".replace(",", " "))
                if len(details) > 8:
                    lines.append(f"   … et {len(details) - 8} autre(s) (voir logs)")
    if "spotify_web" in results:
        r = results["spotify_web"]
        # Le chemin RÉELLEMENT pris (2026-11-23) : requêtes internes, pages en
        # repli comptées à part, ou pages seules — jamais « pages » pour des requêtes.
        nom = libelle_spotify(r.get("chemin"))
        if "error" in r:
            lines.append(f"{nom} : ❌ {r['error']}")
        elif r.get("aborted"):
            # Gate d'identité : rien n'a été écrit, et c'est voulu.
            lines.append(f"🚨 {nom} : {r['aborted']} — aucune écriture.")
        else:
            # Un run abouti note toujours son chemin ; sans lui, les pages.
            chemin = r.get("chemin", "pages")
            nom = libelle_spotify(chemin)
            if chemin == "requetes":
                lectures = f"{r.get('requetes', 0)} requête(s)"
                if r.get("replis"):
                    lectures += f" + {r['replis']} page(s) ouverte(s) en repli"
            else:
                lectures = f"{r.get('pages', 0)} page(s) ouverte(s)"
            lines.append(
                f"{nom} : {r.get('recorded', 0)} morceau(x) relevé(s), "
                f"{r.get('albums_totalises', 0)} album(s) totalisé(s), {lectures}"
            )
            if r.get("bascule"):
                lines.append(
                    "   ⚠️ requêtes internes en échec de suite : le reste du run est passé "
                    "par les pages du navigateur"
                )
            if reste := reste_du_plafond(r):
                lines.append(f"   ⚠️ plafond de lectures atteint : {reste} — relancer")
            for ligne in r.get("chrono") or []:
                lines.append(f"   ⏱️ {ligne}")
            if r.get("sans_stream"):
                lines.append(
                    f"   • {r['sans_stream']} morceau(x) à ID sans stream visité(s) "
                    "(sous le plancher Kworb)"
                )
            if r.get("ids_remplaces"):
                lines.append(
                    f"   • 🔁 {r['ids_remplaces']} ID(s) Spotify plus servi(s), remplacé(s) par "
                    "la parution d'aujourd'hui (même ISRC)"
                )
            if r.get("ids_resolus"):
                lines.append(
                    f"   • 🆔 {r['ids_resolus']} ID(s) Spotify trouvé(s) sur les pages album "
                    "(fiches qui n'en avaient pas)"
                )
            if not spotify_full_crawl:
                lines.append(
                    "   • page artiste seule — coche « tous les morceaux » "
                    "pour les streams par titre et les totaux d'album"
                )
            if r.get("monthly_listeners") is not None:
                lines.append(
                    f"   • Auditeurs mensuels : {r['monthly_listeners']:,}".replace(",", " ")
                )
            if r.get("harvested_foreign"):
                lines.append(
                    f"   • {r['harvested_foreign']} compteur(s) récolté(s) au passage "
                    "pour d'autres artistes de la base"
                )
    if "ytm" in results:
        r = results["ytm"]
        if "error" in r:
            lines.append(f"YouTube Music : ❌ {r['error']}")
        else:
            lines.append(
                f"YouTube Music : {r.get('matched', 0)} matchés, "
                f"{r.get('unmatched', 0)} non matchés, "
                f"{r.get('albums_processed', 0)} albums"
            )
            introuvable = r.get("canal_introuvable")
            if introuvable:
                lines.append(
                    f"🚨 Aucun album lisible sur le canal YTM {introuvable['channel_id']} "
                    f"({introuvable['channel_source']}), recherche par nom comprise — "
                    "rien n'a été écrit. Renseigne le champ « Canal YTM » (@handle)."
                )
            # Verdict du gate d'identité (canal homonyme / divergent).
            identity = r.get("identity") or {}
            status = identity.get("status")
            matched = identity.get("matched", 0)
            ytm_titles = identity.get("ytm_titles", 0)
            if r.get("sans_chaine_a_lui"):
                lines.append(
                    "📺 Aucune page d'albums YouTube Music à son nom : pas d'auditeurs mensuels "
                    "(les vidéos connues restent comptées). Le champ « Canal YTM » en épingle une."
                )
            elif status == "aborted":
                lines.append(
                    f"🚨 Canal YTM suspect ({matched}/{ytm_titles} titres) — "
                    "rien n'a été écrit. Renseigne le champ « Canal YTM » "
                    "(@handle) dans cette fenêtre et relance."
                )
            elif status == "warning":
                lines.append(
                    f"⚠️ Canal YTM manuel divergent ({matched}/{ytm_titles} titres) "
                    "— écriture maintenue (saisie manuelle prioritaire)."
                )
            # Vidéos rattachées à plusieurs morceaux : écartées de la somme,
            # parce qu'attribuer les mêmes vues à chacun les multiplierait.
            evidents = r.get("partages_evidents") or 0
            if evidents:
                lines.append(
                    f"\n🎬 {evidents} vidéo(s) partagée(s) à l'évidence (clip double nommant "
                    "chaque morceau, ou doublon de fiche) : non comptées, rien à vérifier."
                )
            partagees = r.get("videos_partagees") or []
            if partagees:
                non_attribuees = r.get("vues_non_attribuees") or 0
                lines.append(
                    f"\n🔗 {len(partagees)} vidéo(s) rattachée(s) à plusieurs morceaux — "
                    f"non comptées ({non_attribuees:,} vues laissées de côté) :".replace(",", " ")
                )
                for v in partagees[:8]:
                    nom = v.get("titre_video") or v["url"]
                    lines.append(f"   • « {nom} » → {', '.join(v['morceaux'])}")
                if len(partagees) > 8:
                    lines.append(f"   … et {len(partagees) - 8} autre(s) (voir logs)")
                lines.append(
                    "   Clip double = normal, on le laisse. Sinon, ✖️ Rejeter le "
                    "mauvais lien dans la fiche : la vidéo recomptera pour l'autre."
                )
    if "video_views" in results:
        v = results["video_views"]
        by_kind = v.get("by_kind") or {}
        kinds = ", ".join(f"{k}: {n}" for k, n in sorted(by_kind.items())) or "—"
        # `by_kind` compte des VIDÉOS, `updated` des MORCEAUX : un morceau porte
        # souvent son clip ET son audio, les deux nombres ne coïncident pas.
        lines.append(
            f"Vues vidéos : {v.get('updated', 0)} morceau(x), "
            f"{v.get('videos', 0)} vidéo(s) ({kinds})"
        )
    return "\n".join(lines)
