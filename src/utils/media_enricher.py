"""Enrichissement « Media » : télécharge photos d'artistes, covers et vignettes.

Cœur du chantier « Media ». Suit le **pattern « dual certifs »** (`apply_certifications`) :
`apply_images` MUTE les objets en mémoire (pose `artist.image_path`,
`track.media.cover_path`, `track.media.yt_thumbnail_path`, écrit `cover_path` dans les dicts
de `track.relationships`) mais **ne sauve pas** — l'appelant (worker Discographie
auto / fenêtre Export studio) sauve ensuite.

Idempotence : une catégorie est sautée si le champ est déjà rempli ET le fichier
présent sur disque ; `force=True` re-télécharge tout. Une recherche Deezer restée
sans résultat ne se refait pas avant le délai des constats (`Introuvables`). Pause
de politesse après un appel Genius seulement : `DeezerAPI` a son propre limiteur
(50 requêtes / 5 s), les downloads CDN n'en ont pas besoin. `should_stop()` est
testé entre chaque unité pour laisser `_on_closing` interrompre proprement.

Frontières réseau (couche ③) : les clients Deezer/Genius et `download_image`
avalent leurs exceptions et renvoient None/False — `apply_images` ne lève pas.
"""

import re
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from src.config import DELAY_BETWEEN_REQUESTS, IMAGES_DIR
from src.models.track import CreditRole
from src.persistence.brut import DonneesAbsentes
from src.utils.credit_normalize import cle_de_doublon, display_name, identity_key
from src.utils.fichiers_json import ecrire_atomique, lire_cache
from src.utils.image_downloader import (
    artist_image_path,
    cover_image_path,
    download_image,
    existing_image,
    vignette_image_path,
)
from src.utils.logger import get_logger
from src.utils.pages_gardees import PagesGardees
from src.utils.photos_personnes import (
    DEEZER,
    GENIUS,
    NOM_DU_REGISTRE,
    Refus,
    Registre,
    ou_ecrire,
    photo_de,
    photo_utilisable,
)
from src.utils.profils_genius import canonique
from src.utils.youtube_utils import extract_video_id, thumbnail_urls
from src.youtube.track_classifier import TrackClassifier, TrackType

logger = get_logger(__name__)

# Catégories du rapport (compteurs par catégorie).
CAT_ARTIST = "artist"
CAT_FEAT = "feat"
CAT_PRODUCER = "producteur"
CAT_COVER = "cover"  # covers d'albums + singles
CAT_SAMPLE = "sample"
CAT_VIGNETTE = "vignette"
_CATEGORIES = (CAT_ARTIST, CAT_FEAT, CAT_PRODUCER, CAT_COVER, CAT_SAMPLE, CAT_VIGNETTE)

# Rôles dont on récupère une photo de producteur : le filtre STRICT de
# `dataviz.collab_graph.STRICT_PRODUCER_ROLES`, celui que dessine Bubble Prod.
# Constante locale plutôt qu'un import : `utils` ne dépend pas de `dataviz`.
_PRODUCER_ROLE_VALUES = {"Producer"}

# Relations amont dont on cherche une pochette (mêmes types que genius_api).
_SAMPLE_REL_TYPES = {"samples", "interpolates", "cover_of", "remix_of"}

# Fiches `/track/<id>` NOUVELLES lues au plus pour une personne : Deezer crédite
# rarement un beatmaker, et une personne sans fichier repasse à chaque run (les
# fiches déjà lues pendant le passage ne comptent pas).
_MAX_PISTES_PAR_PERSONNE = 3

# Photo de profil Deezer = la POCHETTE d'un de ses disques quand la personne n'a
# pas de photo (l'empreinte de l'image est la même). Pochette d'une COLLABORATION
# (Bawbaw 31 : « Irmão », la pochette de Django) : elle prête à confusion, on prend
# celle d'un projet à lui seul, le plus récent ; sinon aucune photo, cercle plein
# (décision utilisateur 2026-12-14). Fiches `/album` lues au plus pour la trouver.
_MAX_DISQUES_LUS = 5
_EMPREINTE_DE_L_IMAGE = re.compile(r"/images/(?:artist|cover)/([0-9a-f]{32})/")


def empreinte_de_l_image(url: str | None) -> str | None:
    """L'empreinte (md5) d'une image Deezer, lue dans son adresse."""
    m = _EMPREINTE_DE_L_IMAGE.search(url or "")
    return m.group(1) if m else None


def _a_lui_seul(fiche: dict, personne_id) -> bool:
    """Le disque ne crédite que cette personne (contributeurs, sinon l'artiste)."""
    credites = fiche.get("contributors") or [fiche.get("artist") or {}]
    return {c.get("id") for c in credites if c} == {personne_id}


def photo_d_un_projet_a_lui(personne_id, photo: str | None, disques: list[dict], lire_disque):
    """La photo à poser pour une personne, ou None (cercle plein).

    `photo` : `picture_xl` de son profil ; `disques` : `/artist/{id}/albums` ;
    `lire_disque(id)` : la fiche `/album/{id}` (contributeurs, `cover_xl`), ou
    None sans réponse. Une photo qui n'est la pochette d'aucun de ses disques
    est une vraie photo : gardée. La pochette d'un disque à lui seul aussi. La
    pochette d'une collaboration cède la place à celle de son projet à lui le
    plus récent ; sans réponse sur le disque, rien ne se prouve : gardée.
    """
    empreinte = empreinte_de_l_image(photo)
    disque = next((d for d in disques if empreinte and d.get("md5_image") == empreinte), None)
    if disque is None:
        return photo
    fiche = lire_disque(disque.get("id"))
    if fiche is None or _a_lui_seul(fiche, personne_id):
        return photo
    autres = sorted(
        (d for d in disques if d is not disque),
        key=lambda d: d.get("release_date") or "",
        reverse=True,
    )
    for d in autres[:_MAX_DISQUES_LUS]:
        fiche = lire_disque(d.get("id"))
        if fiche and _a_lui_seul(fiche, personne_id) and fiche.get("cover_xl"):
            return fiche["cover_xl"]
    return None


@dataclass
class _Personne:
    """Une personne créditée : son nom affiché, son ID Genius, les fiches qui la créditent."""

    nom: str
    genius_id: int | None
    tracks: list = field(default_factory=list)


def _personnes(credits_par_fiche) -> list[_Personne]:
    """Une entrée par personne de `[(fiche, crédit)]`, triées. Deux ID Genius sous un même
    nom sont deux personnes ; un crédit sans ID va à la seule qui porte ce nom."""
    par_cle: dict[tuple[str, int | None], _Personne] = {}
    for track, credit in credits_par_fiche:
        cle = identity_key(credit.name)
        if not cle:
            continue
        gid = canonique(credit.genius_artist_id)
        nom = display_name(credit.name)
        par_cle.setdefault((cle, gid), _Personne(nom, gid)).tracks.append(track)
    for cle, gid in [c for c in par_cle if c[1] is None]:
        avec_id = [p for (c, i), p in par_cle.items() if c == cle and i]
        if len(avec_id) == 1:
            avec_id[0].tracks += par_cle.pop((cle, gid)).tracks
    return sorted(par_cle.values(), key=lambda p: (p.nom, p.genius_id or 0))


def _index_des_ids(ids: Mapping[str, int] | None) -> dict[str, int]:
    """`{identity_key(nom): id Deezer}` ; deux ID sous une même clé ne prouvent rien."""
    index: dict[str, int] = {}
    ambigues: set[str] = set()
    for nom, deezer_id in (ids or {}).items():
        cle = identity_key(nom)
        if not cle or not deezer_id:
            continue
        if index.setdefault(cle, deezer_id) != deezer_id:
            ambigues.add(cle)
    return {cle: i for cle, i in index.items() if cle not in ambigues}


class Introuvables:
    """Les questions auxquelles Deezer a répondu « rien », datées, à côté des images
    (`introuvables.json`) : `{question: date}`.

    Le FICHIER est l'état d'une image trouvée ; une image introuvable n'en laisse
    pas, et se recherchait donc à chaque run et à chaque lot (Kanye West : 2 299
    recherches vaines, 55 min, 2026-12-22). La clé est la question POSÉE : un autre
    titre ou une autre piste est une autre question. Seule une RÉPONSE se note, un
    échec réseau jamais. C'est un cache : perdu, il se refait."""

    def __init__(self, chemin: Path):
        self._chemin = chemin
        self._dates: dict[str, str] = lire_cache(chemin)
        self._change = False

    def connu(self, question: str, sortie=None) -> bool:
        """« Rien » répondu dans le délai (`peremption.constat_perime`)."""
        from src.utils.peremption import constat_perime

        le = self._dates.get(question)
        return le is not None and not constat_perime(le, sortie)

    def noter(self, question: str) -> None:
        self._dates[question] = datetime.now().isoformat(timespec="seconds")
        self._change = True

    def ecrire(self) -> None:
        """Garde ce qui a été appris, sans les constats que plus aucun délai ne couvre."""
        from src.utils.peremption import constat_perime

        if not self._change:
            return
        self._dates = {q: le for q, le in self._dates.items() if not constat_perime(le, None)}
        ecrire_atomique(self._chemin, self._dates, indent=0)
        self._change = False


@dataclass
class MediaReport:
    """Compteurs (téléchargées / sautées / échouées) par catégorie + erreurs."""

    downloaded: dict[str, int] = field(default_factory=lambda: {c: 0 for c in _CATEGORIES})
    skipped: dict[str, int] = field(default_factory=lambda: {c: 0 for c in _CATEGORIES})
    failed: dict[str, int] = field(default_factory=lambda: {c: 0 for c in _CATEGORIES})
    errors: list[str] = field(default_factory=list)

    def total_downloaded(self) -> int:
        return sum(self.downloaded.values())

    def summary(self) -> str:
        lines = [
            f"{cat}: {self.downloaded[cat]} téléchargée(s), "
            f"{self.skipped[cat]} sautée(s), {self.failed[cat]} échec(s)"
            for cat in _CATEGORIES
        ]
        text = "\n".join(lines)
        if self.errors:
            text += "\n\nErreurs :\n" + "\n".join(f"  • {e}" for e in self.errors[:20])
        return text


class _MediaRun:
    """Un passage d'enrichissement (porte l'état : clients, rapport, drapeaux)."""

    def __init__(
        self,
        artist,
        tracks,
        *,
        deezer,
        genius,
        force,
        should_stop,
        progress,
        deezer_ids_connus,
        pistes_des_fiches,
    ):
        self.artist = artist
        self.tracks = tracks
        self.deezer = deezer
        self.genius = genius
        self.force = force
        self.should_stop = should_stop or (lambda: False)
        self.progress = progress or (lambda _msg: None)
        self.report = MediaReport()
        self.classifier = TrackClassifier()
        self.deezer_ids_connus = _index_des_ids(deezer_ids_connus)
        self.pistes_des_fiches = pistes_des_fiches or {}
        self._contributeurs_lus: dict[int, list[dict]] = {}
        self.introuvables = Introuvables(IMAGES_DIR / "introuvables.json")
        self.registre = Registre(IMAGES_DIR / NOM_DU_REGISTRE)
        self.refus = Refus()
        self._pages: PagesGardees | None = None
        self._photos_genius: dict[int, str] = {}
        self._pages_lues: set[int] = set()

    # ── Utilitaires ──────────────────────────────────────────────────────────
    def _rel(self, path: Path) -> str:
        """Chemin RELATIF à IMAGES_DIR (séparateurs POSIX pour la base)."""
        return path.relative_to(IMAGES_DIR).as_posix()

    def _sleep(self) -> None:
        """Politesse après un appel Genius (`DeezerAPI` a son propre limiteur)."""
        time.sleep(DELAY_BETWEEN_REQUESTS)

    def _interprete(self, track) -> str:
        """Chez qui chercher la pochette : l'interprète principal d'un featuring,
        pas l'artiste du run (Deezer range le morceau chez lui)."""
        return (track.is_featuring and track.primary_artist_name) or self.artist.name

    def _deezer_track_cover(self, artist_name: str, title: str, sortie=None) -> str | None:
        """Cover XL d'un morceau via une recherche Deezer (compte comme API).
        `sortie` : la date du morceau, pour le délai d'une recherche vaine."""
        if not self.deezer or not artist_name or not title:
            return None
        question = f"pochette:{artist_name}|{title}"
        if not self.force and self.introuvables.connu(question, sortie):
            return None
        echecs = self.deezer.echecs
        try:
            result = self.deezer.search_track(artist_name, title)
        # `DeezerAPI._make_request` avale deja reseau et JSON et rend None :
        # ce qui peut encore remonter est une FORME de hit inattendue.
        except (AttributeError, KeyError, TypeError) as e:
            self.report.errors.append(f"Deezer search_track '{artist_name} - {title}': {e}")
            return None
        if not result:
            if self.deezer.echecs == echecs:
                self.introuvables.noter(question)
            return None
        data = self.deezer.extract_enrichment_data(result)
        return data.get("deezer_cover_xl") or data.get("deezer_picture")

    # ── Orchestration ────────────────────────────────────────────────────────
    def run(self) -> MediaReport:
        try:
            for step in (
                self._artist_photo,
                self._feat_photos,
                self._producer_photos,
                self._album_and_single_covers,
                self._sample_covers,
                self._vignettes,
            ):
                if self.should_stop():
                    logger.info("⏹️ apply_images interrompu (should_stop)")
                    break
                step()
        finally:
            self.introuvables.ecrire()
            self.registre.ecrire()
            if self._pages:
                self._pages.close()
        return self.report

    # ── 1. Photo de l'artiste principal ──────────────────────────────────────
    def _artist_photo(self) -> None:
        artist = self.artist
        base = artist_image_path(artist.name)
        if not self.force and artist.image_path and (IMAGES_DIR / artist.image_path).exists():
            self.report.skipped[CAT_ARTIST] += 1
            return
        if not self.force:
            existing = existing_image(base)
            if existing:
                artist.image_path = self._rel(existing)
                self.report.skipped[CAT_ARTIST] += 1
                return

        self.progress(f"Photo artiste : {artist.name}")
        url = None
        if self.deezer and artist.deezer_id:
            try:
                # e30 : l'id tranché par l'oracle d'identité, jamais une recherche
                # par nom (Isha : l'homonyme 259696952, 5 fans ; sans ID, « Lucci’ (FRA) »
                # montrait Fran Lucci et « Ärsenik (FRA) » des supporters d'Arsenal,
                # 2026-12-31) : sans ID, la photo Genius.
                found = self.deezer.get_artist(artist.deezer_id)
            except (AttributeError, KeyError, TypeError) as e:
                self.report.errors.append(f"Deezer artist '{artist.name}': {e}")
                found = None
            if found:
                url = found.get("picture_xl")
        result = download_image(url, base) if url else None
        # Fallback Genius (nécessite le genius_id de l'artiste principal) : aussi
        # quand Deezer n'a servi que sa silhouette par défaut, refusée au
        # téléchargement (Freeze Corleone, Népal, Sadek, 2026-11-03).
        if not result and self.genius and artist.genius_id:
            url = self.genius.get_artist_image(artist.genius_id)
            self._sleep()
            result = download_image(url, base)
        if result:
            artist.image_path = self._rel(result)
            self.report.downloaded[CAT_ARTIST] += 1
        else:
            self.report.failed[CAT_ARTIST] += 1

    # ── 2. Photos des personnes créditées (pas de ligne DB : fichier = état) ──
    def _contributeurs(self, track_id: int, label: str) -> list[dict]:
        """Les `contributors` de la piste Deezer, lus une fois par passage."""
        if track_id in self._contributeurs_lus:
            return self._contributeurs_lus[track_id]
        contributeurs: list[dict] = []
        try:
            fiche = self.deezer.get_track_by_id(track_id)
            contributeurs = [c for c in (fiche or {}).get("contributors") or [] if c.get("name")]
        # `DeezerAPI._make_request` avale deja reseau et JSON et rend None :
        # ce qui peut encore remonter est une FORME de reponse inattendue.
        except (AttributeError, KeyError, TypeError) as e:
            self.report.errors.append(f"Deezer track ({label}) {track_id}: {e}")
        self._contributeurs_lus[track_id] = contributeurs
        return contributeurs

    def _profils_prouves(self, name: str, tracks: list, label: str) -> Iterator[dict]:
        """Les profils Deezer dont une PREUVE dit qu'ils sont cette personne.

        D'abord le contributeur de la piste Deezer d'une fiche qui la crédite,
        au même nom sur ce morceau (`cle_de_doublon`) ; puis l'ID déjà tranché
        pour ce nom (`artists.deezer_id`). Jamais une recherche par nom : son
        premier résultat est souvent un homonyme (« Laylow » 12755051, 22 fans,
        à la place de 4510044, crédité sur « Brûle », 2026-11-03). Paresseux :
        la seconde preuve n'est lue que si la photo de la première manque.
        """
        cle = cle_de_doublon(name)
        pistes = (t.deezer_id or self.pistes_des_fiches.get(t.id) for t in tracks)
        ids = list(dict.fromkeys(p for p in pistes if p))
        deja_lues = [i for i in ids if i in self._contributeurs_lus]
        # Une piste qui ne crédite pas cette personne ne se relit pas pour elle : le
        # plafond passe aux suivantes.
        a_lire = [
            i
            for i in ids
            if i not in self._contributeurs_lus
            and (self.force or not self.introuvables.connu(f"contributeur:{i}|{cle}"))
        ]
        for track_id in deja_lues + a_lire[:_MAX_PISTES_PAR_PERSONNE]:
            echecs = self.deezer.echecs
            contributeur = next(
                (
                    c
                    for c in self._contributeurs(track_id, label)
                    if cle and cle_de_doublon(c["name"]) == cle
                ),
                None,
            )
            if contributeur:
                yield contributeur
                break
            if track_id not in deja_lues and self.deezer.echecs == echecs:
                self.introuvables.noter(f"contributeur:{track_id}|{cle}")
        connu = self.deezer_ids_connus.get(identity_key(name))
        if connu:
            try:
                profil = self.deezer.get_artist(connu)
            except (AttributeError, KeyError, TypeError) as e:
                self.report.errors.append(f"Deezer artist ({label}) {connu}: {e}")
                profil = None
            if profil:
                yield profil

    def _photo_genius(self, personne: _Personne) -> str | None:
        """La photo de sa page Genius, prise par son ID dans la page GARDÉE d'un morceau
        qui la crédite : aucune requête. C'est la première source (décision utilisateur
        2026-12-31) : l'ID prouve la personne, et Genius montre un visage là où Deezer
        sert souvent une pochette."""
        gid = personne.genius_id
        for track in personne.tracks if gid else ():
            if gid in self._photos_genius:
                break
            if not track.genius_id or track.genius_id in self._pages_lues:
                continue
            self._pages_lues.add(track.genius_id)
            try:
                self._pages = self._pages or PagesGardees()
            except DonneesAbsentes:
                return None
            for i, url in self._pages.photos_genius(track.genius_id).items():
                self._photos_genius.setdefault(canonique(i), url)
        return self._photos_genius.get(gid) if gid else None

    def _photos_candidates(self, personne: _Personne, label: str) -> Iterator[tuple[str, str]]:
        """`(source, adresse)` des photos prouvées de la personne, la plus sûre d'abord,
        sans celles qu'un humain a refusées pour ce nom."""
        nom = personne.nom
        if (url := self._photo_genius(personne)) and not self.refus.refuse(nom, url=url):
            yield GENIUS, url
        if self.deezer:
            for profil in self._profils_prouves(nom, personne.tracks, label):
                if self.refus.refuse(nom, deezer_id=profil.get("id")):
                    continue
                url = self.photo_du_profil(profil, label)
                if url and not self.refus.refuse(nom, url=url):
                    yield DEEZER, url

    def photo_du_profil(self, profil: dict, label: str) -> str | None:
        """`picture_xl` du profil, sauf pochette d'une collaboration
        (`photo_d_un_projet_a_lui`)."""
        photo, personne_id = profil.get("picture_xl"), profil.get("id")
        if not photo or not personne_id or not empreinte_de_l_image(photo):
            return photo
        try:
            disques = self.deezer.get_artist_albums(personne_id)
        except (AttributeError, KeyError, TypeError) as e:
            self.report.errors.append(f"Deezer albums ({label}) {personne_id}: {e}")
            return photo

        def lire(disque_id):
            try:
                return self.deezer.get_album(disque_id)
            except (AttributeError, KeyError, TypeError) as e:
                self.report.errors.append(f"Deezer album ({label}) {disque_id}: {e}")
                return None

        return photo_d_un_projet_a_lui(personne_id, photo, disques or [], lire)

    def _person_photos(self, personnes: list[_Personne], category: str, label: str) -> None:
        """Télécharge la photo PROUVÉE de chaque personne sans fichier.

        Aucune ligne en base pour ces personnes : c'est l'EXISTENCE DU FICHIER qui
        fait état. Conséquence utile — une photo déposée à la main sous
        `data/images/artistes/` est reprise telle quelle et jamais réécrasée
        (hors `force`), ce qui rattrape les noms sans photo. Sans preuve, aucune
        photo : le visuel retombe sur un cercle plein, ce qui vaut mieux que le
        visage d'un homonyme.
        """
        for personne in personnes:
            if self.should_stop():
                return
            if not self.force and photo_de(personne.nom, personne.genius_id, self.registre):
                self.report.skipped[category] += 1
                continue
            base = ou_ecrire(personne.nom, personne.genius_id, self.registre)
            for source, url in self._photos_candidates(personne, label):
                # Une image par défaut ou un aplat ne se garde pas : la preuve
                # suivante a sa chance.
                ecrit = download_image(url, base)
                if ecrit and (ecrit := photo_utilisable(ecrit)):
                    self.registre.noter(ecrit, source, personne.genius_id, url)
                    self.report.downloaded[category] += 1
                    break
            else:
                self.report.failed[category] += 1

    def _feat_photos(self) -> None:
        invites = (
            (track, credit)
            for track in self.tracks
            for credit in track.get_credits_by_role(CreditRole.FEATURED)
        )
        self._person_photos(_personnes(invites), CAT_FEAT, "feat")

    def _producer_photos(self) -> None:
        """Photos des producteurs — elles peuplent les cercles de « Bubble Prod ».

        Beaucoup de beatmakers n'ont de photo ni sur Genius ni sur Deezer : ces
        échecs sont NORMAUX, le visuel retombe alors sur un cercle plein.
        """
        producteurs = (
            (track, credit)
            for track in self.tracks
            for credit in track.credits
            if credit.role.value in _PRODUCER_ROLE_VALUES
        )
        self._person_photos(_personnes(producteurs), CAT_PRODUCER, "prod")

    # ── 3 & 4. Covers d'albums (groupées) + singles/morceaux isolés ───────────
    def _album_and_single_covers(self) -> None:
        albums: dict[str, list] = {}
        singles: list = []
        for track in self.tracks:
            if track.album:
                albums.setdefault(track.album, []).append(track)
            else:
                singles.append(track)

        # 3. Un cover par album, posé sur TOUS les morceaux du groupe.
        for album, album_tracks in albums.items():
            if self.should_stop():
                return
            base = cover_image_path(self.artist.name, album)
            existing = existing_image(base)
            if existing and not self.force:
                rel = self._rel(existing)
                for track in album_tracks:
                    track.media.cover_path = rel
                self.report.skipped[CAT_COVER] += 1
                continue
            self.progress(f"Cover album : {album}")
            # Deezer (recherche d'un morceau de l'album → cover_xl), puis fallback
            # Genius (album_cover_url transitoire posé par genius_api).
            premier = album_tracks[0]
            url = self._deezer_track_cover(
                self._interprete(premier), premier.title, premier.release_date
            )
            if not url:
                url = next(
                    (
                        getattr(t, "album_cover_url", None)
                        for t in album_tracks
                        if getattr(t, "album_cover_url", None)
                    ),
                    None,
                )
            result = download_image(url, base)
            if result:
                rel = self._rel(result)
                for track in album_tracks:
                    track.media.cover_path = rel
                self.report.downloaded[CAT_COVER] += 1
            else:
                self.report.failed[CAT_COVER] += 1

        # 4. Singles / morceaux isolés : artwork Genius d'abord, cover Deezer sinon.
        for track in singles:
            if self.should_stop():
                return
            base = cover_image_path(self.artist.name, track.title)
            existing = existing_image(base)
            if existing and not self.force:
                track.media.cover_path = self._rel(existing)
                self.report.skipped[CAT_COVER] += 1
                continue
            self.progress(f"Cover single : {track.title}")
            # Une pochette Genius peut être une adresse YouTube collée par un
            # contributeur (« 2025 », « Lost In Time ») : Deezer prend le relais
            # quand elle ne se télécharge pas (D14, 2026-12-22).
            result = None
            if track.media.artwork_url:
                result = download_image(track.media.artwork_url, base)
            if not result:
                url = self._deezer_track_cover(
                    self._interprete(track), track.title, track.release_date
                )
                result = download_image(url, base)
            if result:
                track.media.cover_path = self._rel(result)
                self.report.downloaded[CAT_COVER] += 1
            else:
                self.report.failed[CAT_COVER] += 1

    # ── 5. Covers des samples / interpolations (sur disque seulement) ─────────
    def _sample_covers(self) -> None:
        """Le chemin n'est PAS écrit dans la relation : il se déduit de
        `cover_image_path(artiste, titre)`. Posé sur la relation d'UNE ligne,
        il faisait diverger les lignes sœurs (2026-10-19 : 39 familles chez
        Kanye West, « GOOD Morning » chez lui et chez Travis Scott)."""
        for track in self.tracks:
            for rel in track.relationships or []:
                if self.should_stop():
                    return
                if rel.get("type") not in _SAMPLE_REL_TYPES:
                    continue
                rel_artist = rel.get("artist")
                rel_title = rel.get("title")
                if not rel_title:
                    continue
                base = cover_image_path(rel_artist or "Inconnu", rel_title)
                if existing_image(base) and not self.force:
                    self.report.skipped[CAT_SAMPLE] += 1
                    continue
                url = self._deezer_track_cover(rel_artist, rel_title)
                if download_image(url, base):
                    self.report.downloaded[CAT_SAMPLE] += 1
                else:
                    self.report.failed[CAT_SAMPLE] += 1

    # ── 6. Vignettes YouTube (morceaux EXOTIC/LIVE, download CDN pur) ─────────
    def _vignettes(self) -> None:
        for track in self.tracks:
            if self.should_stop():
                return
            if not track.youtube_url:
                continue
            track_type = self.classifier.classify_track(track.title, track.album)
            if track_type not in (TrackType.EXOTIC, TrackType.LIVE):
                continue
            vid = extract_video_id(track.youtube_url)
            if not vid:
                continue
            base = vignette_image_path(vid)
            if (
                not self.force
                and track.media.yt_thumbnail_path
                and (IMAGES_DIR / track.media.yt_thumbnail_path).exists()
            ):
                self.report.skipped[CAT_VIGNETTE] += 1
                continue
            existing = existing_image(base)
            if existing and not self.force:
                track.media.yt_thumbnail_path = self._rel(existing)
                self.report.skipped[CAT_VIGNETTE] += 1
                continue
            self.progress(f"Vignette : {track.title}")
            # maxresdefault (souvent 404) puis hqdefault — pur CDN, pas de sleep.
            result = None
            for url in thumbnail_urls(vid):
                result = download_image(url, base)
                if result:
                    break
            if result:
                track.media.yt_thumbnail_path = self._rel(result)
                self.report.downloaded[CAT_VIGNETTE] += 1
            else:
                self.report.failed[CAT_VIGNETTE] += 1


def apply_images(
    artist,
    tracks,
    *,
    deezer,
    genius,
    force: bool = False,
    should_stop=None,
    progress=None,
    deezer_ids_connus: Mapping[str, int] | None = None,
    pistes_des_fiches: Mapping[int, int] | None = None,
) -> MediaReport:
    """Télécharge les images de `artist`/`tracks` et MUTE les objets (pas de save).

    Args:
        artist: l'``Artist`` courant (reçoit ``image_path``).
        tracks: ses ``Track`` (reçoivent ``cover_path`` / ``yt_thumbnail_path`` ;
            la pochette d'un sample va sur disque seulement, à
            ``cover_image_path(artiste, titre)`` — jamais dans la relation).
        deezer: client ``DeezerAPI`` (ou None → source Deezer inactive).
        genius: client ``GeniusAPI`` (ou None → fallback Genius inactif).
        force: re-télécharge même si le champ est rempli et le fichier présent.
        should_stop: callable ``() -> bool`` testé entre chaque unité.
        progress: callable ``(str) -> None`` pour remonter l'avancement.
        deezer_ids_connus: nom → ID Deezer tranché (``artists.deezer_id``), seconde
            preuve d'identité d'une personne créditée, après les contributeurs.
        pistes_des_fiches: ``track.id`` → piste Deezer en base, pour une fiche dont
            l'objet ne la porte pas (fraîchement relue par Genius).

    Returns:
        Un :class:`MediaReport` (compteurs par catégorie + erreurs).
    """
    return _MediaRun(
        artist,
        tracks,
        deezer=deezer,
        genius=genius,
        force=force,
        should_stop=should_stop,
        progress=progress,
        deezer_ids_connus=deezer_ids_connus,
        pistes_des_fiches=pistes_des_fiches,
    ).run()
