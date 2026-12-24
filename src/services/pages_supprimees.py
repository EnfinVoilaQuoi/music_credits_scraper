"""Pages Genius SUPPRIMÉES : constat, désactivation, retour (2026-11-23).

Genius supprime des pages : le détail d'API répond 403 (`genius_api`,
constat daté) et la page web sert « Oops! Page not found »
(`genius_scraper_v3.page_introuvable`). Le crawl est une RÉPONSE : l'étape
crédits pose un constat daté (`runtime.ABSENCE_PAGE_GENIUS`, par donnée :
il ne fait pas taire les paroles d'ailleurs), sans rien effacer, et la page
n'est plus relue avant qu'il expire (`settings.delai_absence_jours`).

Trois règles, sur le modèle des pages vides (`services.pages_vides`) :

  · en fin de CYCLE, une page constatée supprimée qui n'a AUCUN identifiant
    de plateforme (ni Deezer, ni Spotify, ni Apple) est désactivée, motif
    `page_supprimee`, origine `regle:page_supprimee` ; réactivée à la main,
    elle ne l'est plus (`load_reactivees_a_la_main`) ;
  · en fin d'étape DISCOGRAPHIE, une fiche désactivée à ce motif dont le
    détail Genius répond de nouveau (200, un morceau) est réactivée et son
    constat levé — l'étape crédits relira la page, et le constat reviendra si
    elle est toujours introuvable ; une désactivation faite à la main (sans
    motif) n'est jamais levée ;
  · pendant la DISCOGRAPHIE, une page NOUVELLE (ID inconnu) au même titre
    qu'UNE seule fiche dont la page est supprimée (désactivée à ce motif, ou
    constat récent) est la page recréée par Genius : elle se rattache à cette
    fiche (`rattacher_page_genius`, qui garde l'historique, les refus, les
    éditions et les identifiants de plateforme ; ce qui venait de l'ancienne
    page — crédits Genius, paroles Genius, anecdote — est à relire) et la fiche
    est réactivée. Plusieurs fiches, ou un titre seulement proche : on ne
    devine pas, la page crée sa fiche comme avant et la paire est journalisée ;
  · dès qu'une page est CONSTATÉE supprimée (étape crédits, ou discographie :
    fiche absente de la liste Genius dont le détail ne répond plus), sa
    REMPLAÇANTE se cherche par l'API, chez l'artiste, ses formations et les
    artistes de la fiche (`chercher_remplacantes`, 2026-12-19 : IAM « La fin de
    leur monde », page d'Akhenaton refaite au nom du groupe). Une seule page au
    même titre, plus un second indice (disque, ou durée à ± 2 s) : rattachée.
    Sinon, le panneau 📄.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime

from src.utils.logger import get_logger
from src.utils.seuils_durees import MEME_FICHIER_S

logger = get_logger(__name__)

MOTIF_PAGE_SUPPRIMEE = "page_supprimee"
ORIGINE_REGLE = f"regle:{MOTIF_PAGE_SUPPRIMEE}"


# ── Le constat ───────────────────────────────────────────────────────────────


def pages_constatees(runtime) -> set[int]:
    """Les fiches dont la page Genius a été constatée supprimée dans le délai
    des absences (`runtime.absences_recentes`)."""
    from src.services import runtime as module_runtime

    return set(module_runtime.absences_recentes(runtime, [module_runtime.ABSENCE_PAGE_GENIUS]))


def constater(
    runtime, introuvables: Iterable[int], lues: Iterable[int], maintenant: datetime | None = None
) -> int:
    """Pose le constat des pages servies « Page not found » par ce run et lève
    celui des pages LUES (la page est revenue). Rend le nombre de constats."""
    from src.services import runtime as module_runtime

    le = maintenant or datetime.now()
    poser = [(tid, le) for tid in dict.fromkeys(introuvables) if tid]
    retirer = [tid for tid in dict.fromkeys(lues) if tid]
    module_runtime.constater_absences(runtime, module_runtime.ABSENCE_PAGE_GENIUS, poser, retirer)
    if poser:
        logger.info(f"🚫 Genius : {len(poser)} page(s) introuvable(s), constat daté")
    return len(poser)


# ── La DÉSACTIVATION (fin de cycle) ──────────────────────────────────────────


def identifiants_de_plateforme(track) -> list[str]:
    """Les identifiants de plateforme de la fiche : une seule suffit à la garder."""
    ids = (("Deezer", track.deezer_id), ("Spotify", track.spotify_id))
    ids += (("Apple", track.apple_music_id),)
    return [nom for nom, valeur in ids if valeur]


def a_desactiver(tracks, desactives, supprimees, a_la_main=(), candidates=()) -> list:
    """PUR. Les pages constatées supprimées, sans identifiant de plateforme, ni
    déjà désactivées, ni réactivées à la main, ni en attente d'une page
    remplaçante au panneau (`candidates` : désactivée, elle n'y serait plus)."""
    return [
        t
        for t in tracks
        if t.id is not None
        and t.id in supprimees
        and t.id not in desactives
        and t.id not in a_la_main
        and t.id not in candidates
        and not identifiants_de_plateforme(t)
    ]


def a_reactiver_par_identifiant(tracks, motifs: dict[int, dict]) -> list:
    """PUR. Les fiches désactivées au motif `page_supprimee` qui ont DEPUIS un
    identifiant de plateforme : la raison de la désactivation est tombée (un
    rattachement Deezer, une fusion, une ligne Kworb sommée — NTM, remixes
    du *Clash*, 2026-11-24)."""
    ids = desactivees_au_motif(motifs)
    return [t for t in tracks if t.id in ids and identifiants_de_plateforme(t)]


def reactiver_avec_identifiant(disabled, artist_name: str, tracks) -> int:
    """Réactive ce qu'`a_reactiver_par_identifiant` désigne (fin de cycle,
    fin du correcteur du panneau). Le constat de page supprimée reste."""
    if disabled is None:
        return 0
    revenues = a_reactiver_par_identifiant(tracks, disabled.load_motifs(artist_name))
    if not revenues:
        return 0
    for t in revenues:
        logger.info(
            f"♻️ Page réactivée « {t.title} » (#{t.id}) : page Genius supprimée, mais "
            f"identifiant {', '.join(identifiants_de_plateforme(t))} désormais"
        )
    disabled.reactiver(artist_name, [t.id for t in revenues])
    return len(revenues)


def desactiver_pages_supprimees(runtime, artist, tracks) -> int:
    """Désactive (réversible, motif `page_supprimee`, origine
    `regle:page_supprimee`) ce qu'`a_desactiver` désigne, et le journalise.
    Appelée en fin de CYCLE, après identité et streams, qui ont pu donner un
    identifiant à la fiche — qui est alors réactivée si elle l'était à ce
    motif (`reactiver_avec_identifiant`). Jamais de suppression."""
    disabled = runtime.disabled
    reactiver_avec_identifiant(disabled, artist.name, tracks)
    pages = a_desactiver(
        tracks,
        disabled.load_disabled_tracks(artist.name),
        pages_constatees(runtime),
        disabled.load_reactivees_a_la_main(artist.name),
        set(runtime.data_manager.pages_candidates()),
    )
    if not pages:
        return 0
    for t in pages:
        logger.info(
            f"🚫 Page désactivée « {t.title} » (#{t.id}) : supprimée de Genius, "
            "sans identifiant de plateforme"
        )
    disabled.desactiver(artist.name, [t.id for t in pages], MOTIF_PAGE_SUPPRIMEE, ORIGINE_REGLE)
    return len(pages)


# ── Le RETOUR de la même page (fin de discographie) ──────────────────────────


def desactivees_au_motif(motifs: dict[int, dict]) -> set[int]:
    """PUR. Les fiches désactivées par la règle des pages supprimées."""
    return {tid for tid, m in motifs.items() if m.get("motif") == MOTIF_PAGE_SUPPRIMEE}


def a_reactiver(tracks, motifs: dict[int, dict], repond: Callable) -> list:
    """Les fiches désactivées au motif `page_supprimee` dont la page répond de
    nouveau (`repond(track)` vrai : détail Genius en 200, un morceau). Une
    fiche disparue (fusion, suppression) n'est plus dans `tracks`."""
    ids = desactivees_au_motif(motifs)
    return [t for t in tracks if t.id in ids and t.genius_id and repond(t) is True]


def reactiver_pages_revenues(runtime, artist, tracks) -> int:
    """Réactive ce qu'`a_reactiver` désigne et lève le constat (l'étape crédits
    relira la page ; toujours introuvable, le constat revient). Une requête de
    détail par fiche désactivée à ce motif : peu nombreuses."""
    disabled, api = runtime.disabled, runtime.genius_api
    if disabled is None or api is None:
        return 0
    motifs = disabled.load_motifs(artist.name)
    if not desactivees_au_motif(motifs):
        return 0
    revenues = a_reactiver(tracks, motifs, lambda t: api.page_repond(t.genius_id, t.id))
    if not revenues:
        return 0
    for t in revenues:
        logger.info(f"♻️ Page réactivée « {t.title} » (#{t.id}) : la page Genius répond de nouveau")
    disabled.reactiver(artist.name, [t.id for t in revenues])
    constater(runtime, (), [t.id for t in revenues])
    return len(revenues)


# ── La page RECRÉÉE sous un autre ID (discographie) ──────────────────────────


def meme_titre(a: str | None, b: str | None) -> bool:
    """PUR. Le même morceau pour le juge des titres : titres égaux une fois
    normalisés, ou même titre de base (sous-titres et éditions de diffusion
    près), sans autre descripteur de version et aux mêmes parties."""
    from src.utils.version_descriptors import autre_partie, meme_titre_normalise, titre_de_base

    if meme_titre_normalise(a, b):
        return True
    ba, bb = titre_de_base(a), titre_de_base(b)
    return bool(ba and bb) and meme_titre_normalise(ba, bb) and not autre_partie(a, b)


def titre_proche(a: str | None, b: str | None) -> bool:
    """PUR. Un titre seulement PROCHE (autre graphie, version voisine) : la paire
    se montre, on ne la rattache pas."""
    from src.utils.version_descriptors import meme_socle, titres_confondus

    return titres_confondus(a, b) or meme_socle(a, b)


def _candidates(page, fiches, juge) -> list:
    from src.utils.version_descriptors import meme_disque, titre_generique

    return [
        f
        for f in fiches
        if juge(page.title, f.title)
        # Un titre générique (« Intro ») n'est le même que sur le même disque.
        and (not titre_generique(page.title) or meme_disque(page.album, f.album))
    ]


@dataclass
class Recreations:
    """`rattacher` : (page neuve, fiche) sûres ; `a_trancher` : (page, [fiches])."""

    rattacher: list = field(default_factory=list)
    a_trancher: list = field(default_factory=list)


def pages_recreees(nouveaux, existants, supprimees: set[int]) -> Recreations:
    """PUR. Les pages NOUVELLES (ID qu'aucune fiche ne porte) qui reprennent une
    fiche dont la page est supprimée (`supprimees`). Un rattachement exige UNE
    fiche au même titre (`meme_titre`), réciproquement une seule page pour
    elle ; le reste — plusieurs fiches, titre seulement proche — est à
    trancher par l'humain."""
    connus = {t.genius_id for t in existants if t.genius_id}
    fiches = [t for t in existants if t.id in supprimees and t.genius_id]
    sortie = Recreations()
    if not fiches:
        return sortie
    pages = [t for t in nouveaux if t.genius_id and t.genius_id not in connus]
    sures: dict[int, list] = {}
    for page in pages:
        exactes = _candidates(page, fiches, meme_titre)
        if len(exactes) == 1:
            sures.setdefault(exactes[0].id, []).append((page, exactes[0]))
            continue
        proches = exactes or _candidates(page, fiches, titre_proche)
        if proches:
            sortie.a_trancher.append((page, proches))
    for paires in sures.values():
        if len(paires) == 1:
            sortie.rattacher.append(paires[0])
        else:
            for page, fiche in paires:
                sortie.a_trancher.append((page, [fiche]))
    return sortie


def paires_au_panneau(fiches, supprimees: set[int], desactives: set[int]) -> dict[int, dict]:
    """PUR. Les paires « page recréée ? » que `rattacher_pages_recreees` ne
    tranche pas, pour le panneau ♊ (`revue.meme_enregistrement`, décision
    utilisateur 2026-11-23) : `{fiche vivante: {"autre": fiche à la page
    supprimée, "page_recreee": True}}`. La fiche VIVANTE (page ni supprimée ni
    désactivée) porte le cas : une page désactivée n'en produit aucun, mais la
    fiche à la page supprimée — désactivée par la règle comprise — en est
    l'autre côté. Exigé : une page PLUS RÉCENTE que la page supprimée (Genius
    numérote ses pages dans l'ordre), le même titre NORMALISÉ (le titre de
    base seul rapprochait des remixes, freestyles et versions différents :
    37 paires simulées le 2026-11-23, presque toutes deux morceaux) et le même
    disque, ou un disque inconnu d'un côté. Une fiche vivante n'a qu'une paire :
    la fiche supprimée d'identifiant le plus bas."""
    from src.utils.version_descriptors import meme_disque, meme_titre_normalise

    mortes = sorted((t for t in fiches if t.id in supprimees and t.genius_id), key=lambda t: t.id)
    if not mortes:
        return {}
    out: dict[int, dict] = {}
    for page in sorted(fiches, key=lambda t: t.id or 0):
        if not page.id or not page.genius_id or page.id in supprimees or page.id in desactives:
            continue
        for m in mortes:
            if (
                int(m.genius_id) < int(page.genius_id)
                and meme_titre_normalise(page.title, m.title)
                and (not page.album or not m.album or meme_disque(page.album, m.album))
            ):
                out[page.id] = {"autre": m.id, "page_recreee": True}
                break
    return out


def supprimees_de(data_manager, artist_name: str, disabled=None) -> tuple[set[int], set[int]]:
    """Les fiches à la page supprimée de l'artiste (constat récent, ou
    désactivées par la règle ; une désactivation À LA MAIN reste hors jeu) et
    toutes ses fiches désactivées. Lectures seules."""
    from src.utils.disabled_tracks_manager import DisabledTracksManager

    disabled = disabled or DisabledTracksManager()
    constatees = data_manager.pages_genius_supprimees()
    desactives = set(disabled.load_disabled_tracks(artist_name))
    par_regle = desactivees_au_motif(disabled.load_motifs(artist_name))
    return (constatees - desactives) | par_regle, desactives


def _date(track) -> str | None:
    d = track.release_date
    if d is None:
        return None
    return d.strftime("%Y-%m-%d") if isinstance(d, date) else str(d)


def rattacher_pages_recreees(runtime, artist, nouveaux, existants) -> list[str]:
    """Rattache chaque page recréée sûre à sa fiche (`rattacher_page_genius`),
    réactive la fiche et lève son constat. Rend « page → fiche » par
    rattachement ; journalise les paires à trancher. Les fiches rattachées
    portent ensuite le nouvel ID : l'appelant RECHARGE la discographie avant de
    fusionner."""
    disabled, dm = runtime.disabled, runtime.data_manager
    # Rien à rapprocher sans page neuve ni fiche au même titre (aucune lecture
    # des constats pour un run sans page nouvelle).
    connus = {t.genius_id for t in existants if t.genius_id}
    neuves = [t for t in nouveaux if t.genius_id and t.genius_id not in connus]
    if not any(
        meme_titre(p.title, f.title) or titre_proche(p.title, f.title)
        for p in neuves
        for f in existants
        if f.genius_id
    ):
        return []
    # Les fiches à la page supprimée : désactivées par la règle, ou constatées
    # et actives (une identité les garde). Une fiche désactivée À LA MAIN
    # reste hors jeu : la décision de l'utilisateur ne se lève pas seule.
    supprimees = pages_constatees(runtime)
    if disabled is not None:
        a_la_main = disabled.load_disabled_tracks(artist.name)
        par_regle = desactivees_au_motif(disabled.load_motifs(artist.name))
        supprimees = (supprimees - a_la_main) | par_regle
    if not supprimees:
        return []
    trouve = pages_recreees(nouveaux, existants, supprimees)
    for page, fiches in trouve.a_trancher:
        logger.warning(
            f"⚠️ « {page.title} » (page Genius #{page.genius_id}) : page recréée ? "
            f"{len(fiches)} fiche(s) à la page supprimée au titre proche "
            f"({', '.join(f'« {f.title} » #{f.id}' for f in fiches)}) — aucune rattachée, "
            "à trancher au panneau ♊"
        )
    faits, reactivees = [], []
    for page, fiche in trouve.rattacher:
        ok = dm.rattacher_page_genius(
            fiche.id,
            genius_id=page.genius_id,
            genius_url=page.genius_url,
            album=page.album or fiche.album,
            date_observee=_date(page),
            is_featuring=page.is_featuring,
            primary_artist_name=page.primary_artist_name,
            secondary_role=page.secondary_role,
        )
        if not ok:
            continue
        logger.info(
            f"🔗 Page Genius recréée « {page.title} » (#{page.genius_id}) rattachée à "
            f"« {fiche.title} » (#{fiche.id}), dont la page #{fiche.genius_id} est supprimée"
        )
        faits.append(f"{page.title} → {fiche.title}")
        reactivees.append(fiche.id)
    if reactivees:
        if disabled is not None:
            disabled.reactiver(artist.name, set(reactivees) & par_regle)
        constater(runtime, (), reactivees)
    return faits


# ── La REMPLAÇANTE cherchée par l'API (2026-12-19) ───────────────────────────


@dataclass(frozen=True)
class Candidate:
    """Une page Genius qui remplace peut-être la page supprimée d'une fiche."""

    genius_id: int
    artiste: str
    titre: str
    album: str = ""
    #: L'artiste de la fiche est-il sur la page (`relation_a_la_page`) ? Sinon elle
    #: ne peut pas lui être rattachée.
    credite: bool = True

    def en_cle(self) -> str:
        libelles = (x.replace("|", "/") for x in (self.artiste, self.titre, self.album))
        return "|".join((str(self.genius_id), *libelles, "oui" if self.credite else "non"))

    @classmethod
    def de_cle(cls, suite: str) -> Candidate:
        gid, artiste, titre, album, credite = suite.split("|")
        return cls(int(gid), artiste, titre, album, credite == "oui")

    @property
    def adresse(self) -> str:
        return f"https://genius.com/songs/{self.genius_id}"


@dataclass
class Remplacements:
    rattachees: list[str] = field(default_factory=list)
    a_trancher: int = 0


def noms_a_chercher(artist, track) -> list[str]:
    """PUR. Chez qui Genius a pu refaire la page : l'artiste, l'interprète
    principal et les invités de la fiche, les formations de l'artiste."""
    from src.utils.title_matching import normalize_name

    noms = [artist.name, track.primary_artist_name or "", *track.featured_artists_list]
    uniques: dict[str, str] = {}
    for nom in (*noms, *track.formations_artiste):
        if cle := normalize_name(nom):
            uniques.setdefault(cle, nom)
    return list(uniques.values())


def second_indice(page: Candidate, track, disques, durees_de_la_page) -> str | None:
    """PUR. Ce qui confirme, en plus du titre, que la page est la même chanson :
    un disque de la fiche, ou la durée d'une autre fiche de cette page à ± 2 s
    (Genius ne donne pas de durée). Un titre générique exige le disque."""
    from src.utils.version_descriptors import meme_disque, titre_generique

    if page.album and any(d and meme_disque(page.album, d) for d in disques):
        return f"même disque « {page.album} »"
    if titre_generique(page.titre) or not track.duration:
        return None
    if any(abs(d - track.duration) <= MEME_FICHIER_S for d in durees_de_la_page):
        return f"même durée ({track.duration} s)"
    return None


def _pages_trouvees(api, noms: list[str], track, exclues: set[int]) -> dict[int, dict]:
    """Les pages au même titre, cherchées au titre seul puis avec chaque nom."""
    trouvees: dict[int, dict] = {}
    for requete in (track.title, *(f"{track.title} {nom}" for nom in noms)):
        for hit in api.search_songs(requete):
            if int(hit["id"]) not in exclues and meme_titre(hit["title"], track.title):
                trouvees[int(hit["id"])] = hit
    return trouvees


def _jumelle_en_base(track, tracks) -> bool:
    """Une autre fiche de l'artiste a déjà ce titre avec sa propre page : la
    remplaçante est peut-être celle-là (panneau ♊), on n'en rattache pas une autre."""
    return any(
        t.id != track.id
        and t.genius_id
        and t.genius_id != track.genius_id
        and meme_titre(t.title, track.title)
        for t in tracks
    )


def _desactivees_a_la_main(disabled, artist_name: str) -> set[int]:
    if disabled is None:
        return set()
    par_regle = desactivees_au_motif(disabled.load_motifs(artist_name))
    return set(disabled.load_disabled_tracks(artist_name)) - par_regle


def relation_a_la_page(dm, api, artist, genius_id: int, detail: dict):
    """Le lien de l'artiste à la page, dont `detail` reçoit la fiche : son crédit,
    sinon la page de son GROUPE — un groupe EST ses membres, crédités un par un ou
    non (décision utilisateur 2026-12-20 : Shurik'n sur « La fin de leur monde »
    d'IAM). Un collectif exige toujours le crédit."""
    from src.utils.title_matching import normalize_name

    relation = api._verify_artist_credit(genius_id, artist.genius_id, detail)
    if relation or not detail.get("song"):
        return relation
    principal = detail["song"].get("primary_artist") or {}
    for groupe in dm.get_artist_relations(artist.id):
        if groupe.kind != "member_of" or groupe.formation != "groupe":
            continue
        if groupe.genius_id and principal.get("id"):
            meme = int(groupe.genius_id) == int(principal["id"])
        else:
            meme = normalize_name(groupe.related_name) == normalize_name(
                principal.get("name") or ""
            )
        if meme:
            return ("feat", None)
    return None


def rattacher_remplacante(dm, api, disabled, artist, track, genius_id: int) -> bool:
    """Pose la page sur la fiche (refusé si l'artiste n'y est pas,
    `relation_a_la_page`), lève le constat et réactive la fiche que la règle avait désactivée."""
    from types import SimpleNamespace

    from src.services.chimeres_genius import reposer_page

    detail: dict = {}
    relation = relation_a_la_page(dm, api, artist, genius_id, detail)
    chanson = detail.get("song")
    if not chanson or not relation:
        return False
    statut = reposer_page(dm, api, track.id, artist.genius_id, chanson, relation=relation)
    if not statut.startswith("corrigé"):
        return False
    # La fiche en mémoire suit : sauvée avec l'ancienne page, elle en recréerait une.
    track.genius_id, track.genius_url = chanson["id"], chanson.get("url")
    if disabled is not None and track.id in desactivees_au_motif(disabled.load_motifs(artist.name)):
        disabled.reactiver(artist.name, {track.id})
    constater(SimpleNamespace(data_manager=dm), (), [track.id])
    return True


def chercher_remplacantes(runtime, artist, ids, should_stop=lambda: False) -> Remplacements:
    """Cherche la page remplaçante des fiches `ids`, dont la page vient d'être
    constatée supprimée. L'appelant RECHARGE la discographie si une page a été
    rattachée."""
    from src.api.genius_api import QuotaGeniusAtteint
    from src.utils.corrections_fiches import genius_ids_absorbes
    from src.utils.title_matching import normalize_name

    bilan, ids = Remplacements(), set(ids)
    dm, api = runtime.data_manager, runtime.genius_api
    if not ids or api is None or not artist.genius_id:
        return bilan
    # Les fiches de l'artiste seul (la discographie réunie porte aussi celles de
    # ses groupes, traitées chez eux). Désactivée à la main : hors jeu.
    tracks = dm.get_artist_tracks(artist.id)
    a_la_main = _desactivees_a_la_main(runtime.disabled, artist.name)
    exclues = {int(t.genius_id) for t in tracks if t.genius_id}
    exclues |= genius_ids_absorbes(artist.name) | set(runtime.deleted.load_deleted_ids(artist.name))
    for track in tracks:
        if track.id not in ids or track.id in a_la_main or not track.genius_id:
            continue
        if should_stop():
            break
        try:
            noms = noms_a_chercher(artist, track)
            trouvees = _pages_trouvees(api, noms, track, exclues)
        except QuotaGeniusAtteint:
            logger.warning("Pages remplaçantes : quota Genius atteint, recherche arrêtée")
            break
        pages, admis = [], {normalize_name(n) for n in noms}
        for gid, hit in trouvees.items():
            detail: dict = {}
            relation = relation_a_la_page(dm, api, artist, gid, detail)
            nom = hit["primary_artist"].get("name") or ""
            # Sans détail, la page trouvée est morte elle aussi. Le crédit se lit
            # par ID : Genius range « UNCLE [V11] » de Kanye West sous « Ye ».
            if detail.get("song") and (relation or normalize_name(nom) in admis):
                album = (detail["song"].get("album") or {}).get("name") or ""
                pages.append(Candidate(gid, nom, hit["title"], album, bool(relation)))
        if not pages:
            continue
        if len(pages) == 1 and pages[0].credite and not _jumelle_en_base(track, tracks):
            page, ancienne = pages[0], track.genius_id
            disques = [track.album, *(r["title"] for r in dm.get_track_releases(track.id))]
            indice = second_indice(page, track, disques, dm.durees_de_la_page(page.genius_id))
            if indice and rattacher_remplacante(
                dm, api, runtime.disabled, artist, track, page.genius_id
            ):
                exclues.add(page.genius_id)
                bilan.rattachees.append(f"{page.titre} → {track.title}")
                logger.info(
                    f"🔗 Page Genius remplaçante « {page.titre} » de {page.artiste} "
                    f"(#{page.genius_id}) rattachée à « {track.title} » (#{track.id}), "
                    f"page #{ancienne} supprimée : {indice}"
                )
                continue
        _proposer(runtime, track, pages)
        bilan.a_trancher += 1
    return bilan


def _proposer(runtime, track, pages: list[Candidate]) -> None:
    """Garde les pages candidates pour le panneau 📄 (`revue.page_remplacante`)."""
    from src.observability.repository import PREFIXE_PAGE_CANDIDATE
    from src.services import runtime as module_runtime

    for page in pages:
        module_runtime.constater_absences(
            runtime, PREFIXE_PAGE_CANDIDATE + page.en_cle(), [(track.id, datetime.now())]
        )
    logger.info(
        f"📄 « {track.title} » (#{track.id}), page Genius supprimée : "
        f"{len(pages)} page(s) remplaçante(s) possible(s), au panneau"
    )


def constater_les_absentes(runtime, artist, tracks, listees: set[int], should_stop) -> list[int]:
    """Fin de discographie : les fiches de l'artiste dont la page n'est plus dans
    sa liste Genius, sans constat récent. Le DÉTAIL tranche (`page_repond`) : une
    page hors liste est souvent vivante (tracklist d'un album, rôle secondaire) :
    constatée telle (`ABSENCE_LISTE_GENIUS`), elle n'est plus relue avant
    l'expiration. Constate et rend celles qui ne répondent plus."""
    from src.observability.repository import ABSENCE_LISTE_GENIUS as cle
    from src.services import runtime as module_runtime

    siennes = [
        t
        for t in tracks
        if t.genius_id and not (t.artist and t.artist.id and t.artist.id != artist.id)
    ]
    hors_liste = [t for t in siennes if int(t.genius_id) not in listees]
    if runtime.genius_api is None or not listees or not siennes:
        return []
    deja = pages_constatees(runtime)
    desactives: set[int] = set()
    if runtime.disabled is not None:
        desactives = set(runtime.disabled.load_disabled_tracks(artist.name))
    vues_vivantes = set(module_runtime.absences_recentes(runtime, [cle]))
    mortes, vivantes = [], []
    for t in hors_liste:
        if t.id in deja or t.id in desactives or t.id in vues_vivantes:
            continue
        if should_stop():
            break
        reponse = runtime.genius_api.page_repond(t.genius_id, t.id)
        if reponse is False:
            mortes.append(t.id)
        elif reponse:
            vivantes.append((t.id, datetime.now()))
    # Revenue dans la liste : si elle la quitte de nouveau, elle sera testée.
    revenues = [t.id for t in siennes if t.id in vues_vivantes and int(t.genius_id) in listees]
    module_runtime.constater_absences(runtime, cle, vivantes, revenues)
    if mortes:
        constater(runtime, mortes, ())
    return mortes
