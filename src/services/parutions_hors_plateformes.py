"""Parutions hors plateformes d'un artiste SANS page Genius : MusicBrainz, Discogs.

Décision utilisateur 2026-12-19. Pour un artiste « archives » (Redbong, Karlit &
Kabok), les plateformes n'ont qu'une partie du travail : mesuré le jour même,
Discogs porte *Coup De Grisou* et son album de remixes (CD seulement, 16
morceaux absents de Deezer et Spotify), MusicBrainz *Karkool Krew* (11 morceaux,
d'avant les plateformes). Cette étape crée ces morceaux, APRÈS la voie Deezer de
la discographie (`discographie._run_par_deezer`).

Identité : jamais par le nom. Les parutions Discogs sont celles de l'ID Discogs
donné à l'ajout ; l'artiste MusicBrainz est celui que MusicBrainz relie à ce
profil Discogs ou au profil Spotify donné (`artiste_par_lien`).

Ce qui ne crée RIEN (mesuré sur Bonobo : MusicBrainz +76 et Discogs +61 morceaux,
surtout du bruit) : les émissions, mixes de DJ, compilations, lives, entretiens
(`motif_d_ecart`) ; les bootlegs ; une piste dont la base a déjà le morceau
(même titre à la graphie près, même ISRC, ou même PLACE sur le même disque —
deux sources écrivent un titre chacune à sa façon) ; une piste supprimée à la
main (par son titre, ces fiches n'ont pas d'ID). MusicBrainz passe avant
Discogs : ses pistes ont l'ISRC et la durée de l'enregistrement.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

from src.enrichment.observation import Observation
from src.models import ReleaseObservation
from src.models.track import Credit, CreditRole, Track
from src.utils.logger import get_logger
from src.utils.title_matching import (
    clean_stored_title,
    names_match_as_words,
    normalize_name,
    normalize_title,
)
from src.utils.version_descriptors import (
    meme_titre_a_la_graphie_pres,
    meme_titre_normalise,
    titre_generique,
)

logger = get_logger(__name__)

MUSICBRAINZ = "musicbrainz"
DISCOGS = "discogs"

#: Types secondaires MusicBrainz et descriptions de format Discogs d'une parution
#: qui n'est pas un disque de l'artiste : morceaux des autres (compilation, mix),
#: prises d'un concert ou d'une émission, paroles sans musique.
QUALIFICATIFS_ECARTES = frozenset(
    {
        "compilation",
        "dj-mix",
        "mixed",
        "live",
        "interview",
        "spokenword",
        "audiobook",
        "audio drama",
        "field recording",
    }
)
#: Types primaires MusicBrainz qui ne sont pas un disque.
TYPES_ECARTES = frozenset({"broadcast", "other"})
#: Statuts MusicBrainz d'une parution qui n'est pas de l'artiste.
STATUTS_ECARTES = frozenset({"bootleg", "pseudo-release"})

_GROUPES = re.compile(r"[\(\[][^\)\]]*[\)\]]")
_LIVE_DANS_LE_TITRE = re.compile(r"\blive\b", re.IGNORECASE)
_SUFFIXE_DISCOGS = re.compile(r"\s\(\d+\)$")


@dataclass(frozen=True)
class PisteExterne:
    titre: str
    duree: int | None = None
    numero: int | None = None
    disque: int | None = None
    place_brute: str | None = None
    isrc: str | None = None
    #: Artistes crédités de la PISTE (vide : ceux du disque).
    artistes: tuple[str, ...] = ()
    id_externe: str | None = None


@dataclass(frozen=True)
class ParutionExterne:
    source: str
    id: str
    titre: str
    #: « AAAA », « AAAA-MM » ou « AAAA-MM-JJ » : la précision de la source.
    date: str | None = None
    #: album, ep, single… (`releases.record_type`).
    type: str | None = None
    #: Types secondaires MusicBrainz, descriptions de format Discogs.
    qualificatifs: tuple[str, ...] = ()
    statut: str | None = None
    artistes: tuple[str, ...] = ()
    upc: str | None = None
    pistes: tuple[PisteExterne, ...] = ()


@dataclass
class Plan:
    a_creer: list[tuple[ParutionExterne, PisteExterne]] = field(default_factory=list)
    parutions_ecartees: list[str] = field(default_factory=list)
    deja_en_base: int = 0
    supprimees: int = 0


# ── Lecture (PUR) ────────────────────────────────────────────────────────────
def _date_mb(valeur: str | None) -> str | None:
    return valeur if valeur and re.fullmatch(r"\d{4}(-\d{2}){0,2}", valeur) else None


def _noms_mb(credit) -> tuple[str, ...]:
    return tuple((c.get("artist") or {}).get("name") or c.get("name") for c in credit or [] if c)


def depuis_musicbrainz(r: dict) -> ParutionExterne:
    """PUR. Une parution `/ws/2/release` (avec `recordings+isrcs+release-groups+
    artist-credits`). La date est la PREMIÈRE sortie du release-group : une
    réédition garde la date du disque."""
    groupe = r.get("release-group") or {}
    medias = r.get("media") or []
    plusieurs = len(medias) > 1
    pistes = []
    for m in medias:
        for t in m.get("tracks") or []:
            enreg = t.get("recording") or {}
            isrcs = enreg.get("isrcs") or []
            longueur = t.get("length") or enreg.get("length")
            numero = t.get("position")
            pistes.append(
                PisteExterne(
                    titre=t.get("title") or enreg.get("title") or "",
                    duree=round(longueur / 1000) if longueur else None,
                    numero=int(numero) if numero else None,
                    disque=m.get("position") if plusieurs else None,
                    place_brute=(
                        f"{m.get('position')}-{t.get('number')}" if plusieurs else t.get("number")
                    ),
                    # Plusieurs ISRC pour un enregistrement : aucun ne le désigne seul.
                    isrc=isrcs[0] if len(isrcs) == 1 else None,
                    artistes=_noms_mb(t.get("artist-credit")),
                    id_externe=enreg.get("id"),
                )
            )
    return ParutionExterne(
        source=MUSICBRAINZ,
        id=r["id"],
        titre=r.get("title") or groupe.get("title") or "",
        date=_date_mb(groupe.get("first-release-date")) or _date_mb(r.get("date")),
        type=(groupe.get("primary-type") or "").lower() or None,
        qualificatifs=tuple(groupe.get("secondary-types") or ()),
        statut=r.get("status"),
        artistes=_noms_mb(r.get("artist-credit")),
        upc=r.get("barcode") or None,
        pistes=tuple(pistes),
    )


def _secondes(duree: str | None) -> int | None:
    """« 3:34 » ou « 1:02:03 » → secondes ; None si illisible."""
    if not duree or not re.fullmatch(r"\d+(:\d{1,2}){1,2}", duree.strip()):
        return None
    total = 0
    for morceau in duree.strip().split(":"):
        total = total * 60 + int(morceau)
    return total or None


def _nom_discogs(nom: str) -> str:
    """« Redbong (2) » → « Redbong » : le numéro d'homonyme de Discogs."""
    return _SUFFIXE_DISCOGS.sub("", nom or "").strip()


_TYPES_DISCOGS = {
    "album": "album",
    "lp": "album",
    "ep": "ep",
    "mini-album": "ep",
    "single": "single",
}


def depuis_discogs(d: dict) -> ParutionExterne:
    """PUR. Une parution `/releases/{id}` de l'API Discogs."""
    descriptions = [x for f in d.get("formats") or [] for x in f.get("descriptions") or []]
    type_ = next(
        (_TYPES_DISCOGS[x.lower()] for x in descriptions if x.lower() in _TYPES_DISCOGS), None
    )
    sortie = (d.get("released") or "").replace("-00", "")
    date = _date_mb(sortie) or (str(d["year"]) if d.get("year") else None)
    pistes = []
    rang = 0
    for t in d.get("tracklist") or []:
        if (t.get("type_") or "track") != "track" or not t.get("title"):
            continue
        rang += 1
        position = (t.get("position") or "").strip() or None
        pistes.append(
            PisteExterne(
                titre=t["title"],
                duree=_secondes(t.get("duration")),
                numero=rang,
                place_brute=position,
                artistes=tuple(_nom_discogs(a.get("name")) for a in t.get("artists") or []),
            )
        )
    return ParutionExterne(
        source=DISCOGS,
        id=str(d["id"]),
        titre=d.get("title") or "",
        date=date if date and date != "0" else None,
        type=type_,
        qualificatifs=tuple(descriptions),
        artistes=tuple(_nom_discogs(a.get("name")) for a in d.get("artists") or []),
        pistes=tuple(pistes),
    )


# ── Jugement (PUR) ───────────────────────────────────────────────────────────
def motif_d_ecart(p: ParutionExterne) -> str | None:
    """PUR. Pourquoi cette parution ne crée rien, ou None si c'est un disque de
    l'artiste."""
    if (p.statut or "").lower() in STATUTS_ECARTES:
        return f"statut {p.statut}"
    if (p.type or "") in TYPES_ECARTES:
        return f"type {p.type}"
    ecartes = [q for q in p.qualificatifs if q.lower() in QUALIFICATIFS_ECARTES]
    if ecartes:
        return ", ".join(ecartes)
    if _LIVE_DANS_LE_TITRE.search(p.titre):
        return "live (titre)"
    if not p.pistes:
        return "aucune piste"
    return None


def titre_sans_l_artiste(titre: str, nom_artiste: str) -> str:
    """PUR. « Redbong - Fatcap » → « Fatcap » : la tracklist d'une compilation
    écrit « Artiste - Titre » (Discogs, *La Crise Sur Le Gateau*)."""
    if " - " in titre:
        tete, reste = titre.split(" - ", 1)
        if normalize_name(tete) == normalize_name(nom_artiste) and reste.strip():
            return reste.strip()
    return titre


def _rang_du_disque(p: ParutionExterne) -> tuple:
    rang = {"album": 0, "ep": 1, "single": 3}.get(p.type or "", 2)
    return (0 if p.source == MUSICBRAINZ else 1, rang, p.date or "9999")


def meme_edition(a: str | None, b: str | None) -> bool:
    """PUR. Deux noms d'un même disque, sous-titres entre parenthèses ou
    crochets retirés, à la graphie près : « La France qui se leve tard .... »
    / « La France Qui Se Lève Tard (Et Qui T'Emmerde...) », « Divisés (Pour
    mieux régner) » / « Divisés [Pour Mieux Régner] ». Jamais un nom qui en
    CONTIENT un autre (`meme_disque` l'accepte pour les éditions) : *Coup De
    Grisou Remix* n'est pas *Coup De Grisou*."""
    if not a or not b:
        return False
    a, b = _GROUPES.sub(" ", a), _GROUPES.sub(" ", b)
    return bool(normalize_title(a)) and (
        meme_titre_normalise(a, b) or meme_titre_a_la_graphie_pres(a, b)
    )


@dataclass
class _Connue:
    titre: str
    album: str | None
    numero: int | None
    isrc: str | None


def planifier(
    parutions: list[ParutionExterne],
    base: list,
    nom_artiste: str,
    *,
    titres_supprimes: set[str] = frozenset(),
) -> Plan:
    """PUR. Les pistes à créer, dans l'ordre : MusicBrainz avant Discogs, album
    avant EP et single, puis par date ; chaque piste planifiée compte ensuite
    comme connue (deux sources du même disque ne créent pas deux fiches).
    `base` : les fiches de l'artiste (`title`, `album`, `track_number`, `isrc`)."""
    plan = Plan()
    connues = [_Connue(t.title or "", t.album, t.track_number, t.isrc) for t in base]

    def connue(p: ParutionExterne, piste: PisteExterne, titre: str) -> bool:
        for c in connues:
            if piste.isrc and c.isrc and piste.isrc == c.isrc:
                return True
            meme_titre = meme_titre_normalise(c.titre, titre) or meme_titre_a_la_graphie_pres(
                c.titre, titre
            )
            # Un titre générique (Intro, Interlude…) n'est le même morceau que
            # sur le même disque (`TestTitreGenerique`).
            if meme_titre and (not titre_generique(titre) or meme_edition(c.album, p.titre)):
                return True
            # Même place sur le même disque (graphies propres à chaque source :
            # « Intro Pr Daniel » / « Intro pour Daniel ») ; jamais sur un disque
            # en plusieurs volets, où la place ne dit pas le volet.
            if (
                piste.numero
                and piste.disque in (None, 1)
                and c.numero == piste.numero
                and meme_edition(c.album, p.titre)
            ):
                return True
        return False

    for p in sorted(parutions, key=_rang_du_disque):
        motif = motif_d_ecart(p)
        if motif:
            plan.parutions_ecartees.append(f"{p.titre} ({p.source}) : {motif}")
            continue
        for piste in p.pistes:
            titre = titre_sans_l_artiste(piste.titre, nom_artiste)
            if not normalize_title(titre):
                continue
            if normalize_title(titre) in titres_supprimes:
                plan.supprimees += 1
                continue
            if connue(p, piste, titre):
                plan.deja_en_base += 1
                continue
            plan.a_creer.append((p, piste))
            connues.append(_Connue(titre, p.titre, piste.numero, piste.isrc))
    return plan


# ── Fiche (PUR) ──────────────────────────────────────────────────────────────
def _datetime(date: str | None) -> datetime | None:
    if not date:
        return None
    morceaux = [int(x) for x in date.split("-")] + [1, 1]
    return datetime(morceaux[0], morceaux[1] or 1, morceaux[2] or 1)


def fiche(artist, p: ParutionExterne, piste: PisteExterne) -> Track:
    """PUR. La fiche d'une piste hors plateformes, avec ses observations (une
    source à la fois : durée, date à la précision de la source, ISRC)."""
    titre = titre_sans_l_artiste(piste.titre, artist.name)
    track = Track(title=clean_stored_title(titre), artist=artist)
    track.album = p.titre
    track.track_number = piste.numero
    track.release_date = _datetime(p.date)
    track.duration = piste.duree
    track.isrc = piste.isrc
    # Un disque de l'artiste garde TOUTES ses pistes (principe fondateur) : la
    # piste d'un autre naît avec lui en principal, sans featuring.
    autres = [a for a in piste.artistes if a and not names_match_as_words(a, artist.name)]
    lui = any(names_match_as_words(a, artist.name) for a in piste.artistes)
    if piste.artistes and not lui:
        track.primary_artist_name = autres[0]
    elif lui:
        track.credits = [Credit(name=a, role=CreditRole.FEATURED, source=p.source) for a in autres]
    track.release_observations.append(
        ReleaseObservation(
            title=p.titre,
            source=p.source,
            credited_artist_name=", ".join(p.artistes) or None,
            release_date=p.date,
            record_type=p.type,
            scope="own",
            external_release_id=p.id,
            external_track_id=piste.id_externe,
            disc_number=piste.disque,
            track_number=piste.numero,
            position_brute=piste.place_brute,
            upc=p.upc,
            nb_pistes=len(p.pistes),
        )
    )
    obs = []
    if piste.duree:
        obs.append(Observation("duration", piste.duree, p.source))
    if p.date:
        obs.append(Observation("release_date", p.date, p.source))
    if piste.isrc:
        obs.append(Observation("isrc", piste.isrc, p.source))
    track.observations = obs
    return track


def _relier_a_son_original(track: Track, base: list, artist) -> None:
    """Une version (« La Moustafette (remix) », « Striptease (Rmx By DJ
    O'Legg) ») naît reliée à son original et en hérite, comme une version créée
    par la voie Deezer (`ecarts_deezer.creer_lignes`)."""
    from src.services.ecarts_deezer import artiste_de_l_original
    from src.utils import version_heritage
    from src.utils.version_descriptors import est_un_remix, porte_une_version

    if not porte_une_version(track.title):
        return
    socle = version_heritage.socle_parmi(track.title, base)
    if socle is None:
        return
    track.relationships = [
        {
            "type": "remix_of" if est_un_remix(track.title) else "version_of",
            "title": socle.title,
            "artist": artiste_de_l_original(socle, artist),
            "url": socle.genius_url,
            "track_id": socle.id,
        }
    ]
    track._relationships_pending = True
    modele = version_heritage.socle_de_version(track, base) or socle
    version_heritage.heriter(track, modele)


# ── Lecture des sources et écriture ──────────────────────────────────────────
@dataclass
class BilanHorsPlateformes:
    crees: list[str] = field(default_factory=list)
    parutions_ecartees: list[str] = field(default_factory=list)
    deja_en_base: int = 0
    supprimees: int = 0
    erreurs: list[str] = field(default_factory=list)


def lire_parutions(
    artist, *, musicbrainz=None, discogs=None
) -> tuple[list[ParutionExterne], list[str]]:
    """Les parutions des profils DONNÉS de l'artiste ; une source illisible est
    nommée dans les erreurs (le reste se crée quand même : chaque piste est
    jugée contre la base, une source muette ne crée rien à tort)."""
    parutions: list[ParutionExterne] = []
    erreurs: list[str] = []
    if musicbrainz is not None:
        liens = []
        if artist.discogs_id:
            liens.append(f"https://www.discogs.com/artist/{int(artist.discogs_id)}")
        if artist.spotify_id:
            liens.append(f"https://open.spotify.com/artist/{artist.spotify_id}")
        mbid = None
        try:
            for lien in liens:
                mbid = musicbrainz.artiste_par_lien(lien)
                if mbid:
                    break
            if mbid:
                parutions += [
                    depuis_musicbrainz(r) for r in musicbrainz.parutions_de_l_artiste(mbid)
                ]
            elif liens:
                logger.info(f"MusicBrainz ne relie aucun artiste aux profils de {artist.name}")
        except Exception as e:  # noqa: BLE001 — source nommée au bilan, l'étape continue
            logger.warning(f"MusicBrainz illisible pour {artist.name} : {e}")
            erreurs.append(f"MusicBrainz : {e}")
    if discogs is not None and artist.discogs_id:
        lues = discogs.parutions_principales(int(artist.discogs_id))
        if lues is None:
            erreurs.append("Discogs : parutions illisibles")
        else:
            parutions += [depuis_discogs(d) for d in lues]
    return parutions, erreurs


def completer(
    dm,
    artist,
    *,
    musicbrainz=None,
    discogs=None,
    titres_supprimes: set[str] = frozenset(),
    should_stop=lambda: False,
) -> BilanHorsPlateformes:
    """Crée les pistes hors plateformes de l'artiste (après la voie Deezer)."""
    bilan = BilanHorsPlateformes()
    parutions, bilan.erreurs = lire_parutions(artist, musicbrainz=musicbrainz, discogs=discogs)
    plan = planifier(
        parutions, dm.get_artist_tracks(artist.id), artist.name, titres_supprimes=titres_supprimes
    )
    bilan.parutions_ecartees = plan.parutions_ecartees
    bilan.deja_en_base, bilan.supprimees = plan.deja_en_base, plan.supprimees
    types_poses: set[str] = set()
    base = dm.get_artist_tracks(artist.id)
    for p, piste in plan.a_creer:
        if should_stop():
            logger.info("⏹️ Parutions hors plateformes : arrêt demandé")
            break
        track = fiche(artist, p, piste)
        _relier_a_son_original(track, base, artist)
        dm.save_track(track)
        dm.record_pending(track)
        base.append(track)
        if track.observations:
            dm.upsert_observations(track.id, track.observations)
        if p.type and p.titre not in types_poses:
            dm.set_album_record_type(artist.id, p.titre, p.type)
            types_poses.add(p.titre)
        bilan.crees.append(f"{track.title} [{p.titre}, {p.source}]")
    for ligne in bilan.parutions_ecartees:
        logger.info(f"   écartée : {ligne}")
    logger.info(
        f"💿 Hors plateformes : {len(bilan.crees)} fiche(s) créée(s), "
        f"{bilan.deja_en_base} piste(s) déjà en base, {len(bilan.parutions_ecartees)} "
        f"parution(s) écartée(s)"
    )
    return bilan
