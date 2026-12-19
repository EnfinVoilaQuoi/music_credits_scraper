"""Écarts de discographie : ce que Deezer a et que la base n'a pas (2026-09-21).

Genius a des TROUS (mesuré : Freeze Corleone 1 « Chopped & $crewed » en base sur
42 lignes Kworb, Diam's 8 « Live 2006 » sur 28, Lucio Bukowski 19 pistes sur 142
absentes) et on ne les voit qu'en creusant. Deezer est le catalogue des
DISTRIBUTEURS — ce que le label a publié — avec une API libre. Ce module :

  1. lit la discographie Deezer de l'artiste (identifié par l'oracle
     `deezer_identite`, jamais par le rang de recherche) ;
  2. CLASSE chaque piste absente de la base (fonction pure `classer`) :
       · `absent`         — morceau inconnu sur un disque connu (« Coal lla ») ;
       · `album_absent`   — disque entier inconnu dont l'artiste est PRINCIPAL ;
       · `version`        — socle connu + descripteur (Live 2006, Radio Edit,
                            Instrumental — `title_version` de Deezer, sinon
                            le juge des versions) ; un disque inconnu fait surtout de
                            versions est `version` au niveau album ;
       · `apparition`     — disque d'un AUTRE artiste (AD$ (Chopped & $crewed)
                            est un album d'Ocho, Freeze y contribue) ;
  3. CRÉE les lignes validées (`creer_lignes`) — sur validation seulement, GUI
     ou `--creer` : titre Deezer, album, piste, date, durée, ISRC, feats et label
     en crédits (`deezer`), observations, accrochage Genius quand la page existe
     sous une autre graphie, héritage transversal depuis le socle pour une
     version, et la mécanique e29 si la version était déjà une variante Kworb.

`/artist/{id}/albums` liste les disques où l'artiste APPARAÎT : la fiche
`/album/{id}` dit qui en est l'artiste ; `/album/{id}/tracks` ne donne pas les
contributeurs par piste, `/track/{id}` oui — lu seulement pour les pistes
inconnues d'un disque étranger (pour ne garder que celles où l'artiste est).

Deux titres jumeaux d'EP (« … » / « ... ») normalisent à la chaîne VIDE :
`cle_album` s'en garde. Module sans GUI ; `Bilan.complete` est honnête.
"""

from __future__ import annotations

import asyncio
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime

from src.api.genius_api import QuotaGeniusAtteint
from src.enrichment.observation import Observation
from src.models import ReleaseObservation
from src.models.track import Credit, CreditRole, Track
from src.observability.issues import SansReponse
from src.services.deezer_identite import cle_album
from src.services.runtime import Bilan
from src.utils import version_heritage
from src.utils.corrections_fiches import (
    deezer_refuses,
    disques_refuses,
    ids_refuses,
    isrcs_refuses,
    memoriser_deezer_refuse,
)
from src.utils.duree_youtube import segment_de_dj_mix
from src.utils.logger import etape_de_flux, get_logger
from src.utils.seuils_durees import AUTRE_VERSION_S, MEME_ENREGISTREMENT_S, MEME_FICHIER_S
from src.utils.spotify_identity import meme_enregistrement_pour
from src.utils.title_matching import (
    base_album_key,
    clean_stored_title,
    names_match_as_words,
    normalize_name,
    normalize_title,
)
from src.utils.version_descriptors import (
    MOTS_DE_MEME_MORCEAU,
    cle_de_socle,
    edition_de_diffusion,
    est_un_remix,
    graphies_equivalentes,
    meme_disque,
    meme_prise_de_version,
    meme_titre_normalise,
    memes_parties_de_disque,
    mention_editoriale,
    porte_une_version,
    socle_normalise,
    sous_titre_descriptif,
    titre_generique,
    titre_sans_son_disque,
    titre_sans_sous_titre,
)

logger = get_logger(__name__)

NATURES = (
    "absent",
    "album_absent",
    "version",
    "apparition",
    "link",
    "link_candidate",
    "link_review",
)
GLYPHES = {
    "absent": "✚",
    "album_absent": "💿",
    "version": "🎚️",
    "apparition": "👥",
    "link": "🔗",
    "link_candidate": "❓",
    "link_review": "🔓",
}
LIBELLES = {
    "absent": "morceau absent (disque connu)",
    "album_absent": "disque absent",
    "version": "version d'un morceau connu",
    "apparition": "apparition sur le disque d'un autre",
    "link": "parution à rattacher (morceau connu)",
    "link_candidate": "parution à confirmer (durée divergente ou titre générique)",
    "link_review": "lien à revoir (durée Deezer ≠ durée de la fiche) — cocher pour DÉLIER",
}

#: Un lien DÉJÀ écrit n'est remis en cause que par une durée venue d'AILLEURS
#: (songbpm, ytmusic, reccobeats, manual, legacy) qui s'en écarte de plus de
#: 5 s : 2 s est la tolérance « même fichier », 5 s celle de deux plateformes
#: (`spotify_identity`) — une REVUE ne doit pas crier sur un écart d'encodage.
ECART_DUREE_LIEN_A_REVOIR = MEME_ENREGISTREMENT_S

#: Règle 1 (décision utilisateur 2026-11-22) : au-delà, une page Deezer d'un
#: AUTRE ISRC que la fiche n'en est plus une édition, mais une version.
ECART_AUTRE_ENREGISTREMENT_S = AUTRE_VERSION_S

#: Les catalogues de la fiche qui témoignent contre une page Deezer : lus par
#: LEUR identifiant, et indépendants de Spotify — l'ID Spotify peut être
#: celui du réenregistrement (*92.2012* : quatre originaux de Kery James
#: portaient le sien, sa durée « confirmait » la piste).
TEMOINS_AUTRE_ENREGISTREMENT = ("deezer", "apple_music")

#: Le profil Deezer « Various Artists » : l'interprète des compilations et des
#: bandes originales. Un tel disque n'est jamais dans `/artist/{id}/albums`
#: de l'artiste (*8 Mile*, 371899, où Eminem a « Lose Yourself »).
ID_VARIOUS_ARTISTS = 5080

#: Sur une compilation, la seule preuve qu'une piste est la fiche : son
#: identifiant, son ISRC, ou son titre ET sa durée (± 2 s). Le titre seul y
#: désigne trop souvent l'homonyme d'un autre interprète.
PREUVES_SURES_COMPILATION = frozenset({"deezer_id", "isrc", "title_duration"})


def autre_enregistrement(isrc: str | None, duree, deezer_id, fiche) -> str | None:
    """PUR. Règle 1 (décision utilisateur 2026-11-22) : la page Deezer
    (`isrc`, `duree`, `deezer_id`) n'est PAS une édition de `fiche` quand son
    ISRC n'est pas celui de la fiche et que les catalogues de la fiche lus
    par leur identifiant (`TEMOINS_AUTRE_ENREGISTREMENT` ; la page Deezer de
    la fiche seulement si c'en est une AUTRE) l'ont tous à plus de
    `ECART_AUTRE_ENREGISTREMENT_S`, et qu'aucune ÉDITION connue de la fiche
    n'a sa durée à ± 2 s (Kid Cudi « Make Her Say » 216 s, ISRC propre :
    l'« Album Version Edited » déjà notée) : un autre enregistrement, donc une
    version (fiche secondaire, geste DA1 / règle C), jamais une édition
    (*92.2012* de Kery James : deux réenregistrements rangés en édition des
    originaux à 33 et 44 s, 2026-11-14). Une édition de DIFFUSION (radio
    edit, « Clean ») n'est pas son affaire : l'appelant l'écarte (décision
    utilisateur 2026-10-19). Rend le motif, ou None."""
    isrc = str(isrc or "").strip().upper()
    isrc_fiche = str(fiche.isrc or "").strip().upper()
    if not isrc or not duree or not isrc_fiche or isrc == isrc_fiche:
        return None
    observees = fiche.durations_observees or {}
    temoins = {}
    for source in TEMOINS_AUTRE_ENREGISTREMENT:
        d = observees.get(source)
        if source == "deezer" and (
            not fiche.deezer_id or int(fiche.deezer_id) == int(deezer_id or 0)
        ):
            continue
        if d:
            temoins[source] = int(d)
    if not temoins or any(
        abs(d - int(duree)) <= ECART_AUTRE_ENREGISTREMENT_S for d in temoins.values()
    ):
        return None
    if any(d and abs(int(d) - int(duree)) <= MEME_FICHIER_S for d in fiche.durees_editions or ()):
        return None
    lus = ", ".join(f"{s} {d} s" for s, d in sorted(temoins.items()))
    return f"autre enregistrement : ISRC {isrc} ≠ {isrc_fiche}, {duree} s contre {lus}"


#: Preuves qui rattachent SANS confirmation. Mesuré le 2026-09-22 : l'ID Deezer
#: n'est posé que sur 6 % des fiches et l'ISRC sur 14 % — exiger l'un des deux
#: renvoyait 90 % des morceaux CONNUS en « à confirmer » à chaque run (EP,
#: best-of, single 2 titres). Un titre identique sans descripteur de version
#: sur un disque de l'artiste suffit ; la durée ne sert qu'à CONTREDIRE.
PREUVES_SURES = frozenset({"deezer_id", "isrc", "title_duration", "title"})


@dataclass
class PisteDeezer:
    id: int
    title: str
    title_short: str = ""
    title_version: str = ""
    isrc: str | None = None
    duration: int | None = None
    position: int | None = None
    disk: int | None = None
    explicit: bool | None = None
    artist_id: int | None = None
    artist_name: str = ""
    link: str | None = None
    #: Contributeurs `(id, nom)` — remplis par `/track/{id}` quand on les a lus.
    contributors: list[tuple[int, str]] = field(default_factory=list)

    @classmethod
    def depuis(cls, d: dict) -> PisteDeezer:
        art = d.get("artist") or {}
        return cls(
            id=int(d["id"]),
            title=d.get("title") or "",
            title_short=d.get("title_short") or "",
            title_version=(d.get("title_version") or "").strip(),
            isrc=d.get("isrc") or None,
            duration=int(d["duration"]) if d.get("duration") else None,
            position=d.get("track_position"),
            disk=d.get("disk_number"),
            explicit=d.get("explicit_lyrics"),
            artist_id=int(art["id"]) if art.get("id") else None,
            artist_name=art.get("name") or "",
            link=d.get("link"),
            contributors=[
                (int(c["id"]), c.get("name") or "")
                for c in d.get("contributors") or []
                if c.get("id")
            ],
        )


@dataclass
class AlbumDeezer:
    id: int
    title: str
    record_type: str | None = None
    artist_id: int | None = None
    artist_name: str = ""
    contributors: list[tuple[int, str]] = field(default_factory=list)
    nb_tracks: int | None = None
    release_date: str | None = None
    label: str | None = None
    link: str | None = None
    pistes: list[PisteDeezer] = field(default_factory=list)
    #: Code-barres de l'édition (2026-10-14 : renseigné sur 100 % des albums).
    upc: str | None = None
    #: Paroles explicites (`explicit_lyrics` de l'album) : départage une édition
    #: « clean » d'une explicite au même code-barres (`apple_parutions`).
    explicit_lyrics: bool | None = None
    #: Genres de l'album (`genres.data[].name`) : `marquer_disques_etrangers`.
    genres: list[str] = field(default_factory=list)

    @classmethod
    def depuis(cls, fiche: dict, pistes: list[dict]) -> AlbumDeezer:
        art = fiche.get("artist") or {}
        rt = str(fiche.get("record_type") or "").strip().lower() or None
        return cls(
            id=int(fiche["id"]),
            title=fiche.get("title") or "",
            record_type=rt,
            artist_id=int(art["id"]) if art.get("id") else None,
            artist_name=art.get("name") or "",
            contributors=[
                (int(c["id"]), c.get("name") or "")
                for c in fiche.get("contributors") or []
                if c.get("id")
            ],
            nb_tracks=fiche.get("nb_tracks"),
            release_date=fiche.get("release_date") or None,
            label=fiche.get("label") or None,
            link=fiche.get("link"),
            pistes=[PisteDeezer.depuis(p) for p in pistes if p.get("id")],
            upc=str(fiche.get("upc") or "").strip() or None,
            explicit_lyrics=(
                bool(fiche["explicit_lyrics"]) if fiche.get("explicit_lyrics") is not None else None
            ),
            genres=[
                g.get("name")
                for g in (fiche.get("genres") or {}).get("data") or []
                if g.get("name")
            ],
        )


@dataclass
class Ecart:
    nature: str
    album: AlbumDeezer
    piste: PisteDeezer
    #: Le morceau SOUCHE en base quand la piste en est une version.
    socle: Track | None = None
    coche: bool = False
    motifs: list[str] = field(default_factory=list)
    #: Page Genius trouvée sous une autre graphie (`{id, title, url}`), sinon None.
    genius: dict | None = None
    #: ID Spotify d'une variante Kworb déjà rattachée au socle (mécanique e29).
    kworb_spotify_id: str | None = None
    #: Fiche existante à laquelle une parution doit être liée, jamais recréée.
    existing_track: Track | None = None
    #: `deezer_id`, `isrc` ou `title_duration` : preuve du rapprochement.
    matched_by: str | None = None
    #: Ce que le lien a apporté à la fiche (« id Deezer », « durée 203 s »…).
    apports: list[str] = field(default_factory=list)
    #: Disque entier inconnu, d'un genre que l'artiste n'a pas (`marquer_disques_etrangers`).
    disque_etranger: bool = False

    @property
    def titre(self) -> str:
        return self.piste.title

    @property
    def generique_d_un_autre_disque(self) -> bool:
        """L'« Intro » de *Moonrock*, que le classement dit « version » de celle
        de *Busta Flex*, seule fiche à ce titre : deux plages, sans lien entre
        elles (2026-12-21)."""
        return (
            self.nature == "version"
            and self.socle is not None
            and titre_generique(self.piste.title)
            and not meme_disque(self.socle.album, self.album.title)
        )

    @property
    def titre_a_creer(self) -> str:
        """Le titre de la fiche que l'écart créerait : celui de la piste, sauf
        pour la VERSION au titre nu d'un disque live ou acoustique, complété
        (« Come Again » → « Come Again (Live) », décision utilisateur
        2026-11-26) — sous le titre nu, elle aurait celui de son original. Le
        générique d'un autre disque porte le nom du sien, comme chez Genius
        (« Intro (Moonrock) »)."""
        from src.utils.deezer_identity import album_live
        from src.utils.version_descriptors import titre_de_la_prise_du_disque

        if self.nature != "version" or self.socle is None:
            return self.piste.title
        if self.generique_d_un_autre_disque and not album_live({"album": {"id": self.album.id}}):
            return titre_au_nom_du_disque(self.piste.title, self.album.title)
        complete = titre_de_la_prise_du_disque(
            self.piste.title,
            self.album.title,
            live=album_live({"album": {"id": self.album.id}}),
            autre_enregistrement=any(
                str(m).startswith("autre enregistrement") for m in self.motifs
            ),
        )
        return complete or self.piste.title


def titre_au_nom_du_disque(titre: str, disque: str | None) -> str:
    """PUR. « Intro (Moonrock) » : le titre suivi du nom du disque, sans ses
    parenthèses, comme Genius nomme les génériques."""
    nom = re.sub(r"\s*[\(\[].*$", "", disque or "").strip()
    return f"{titre} ({nom})" if nom else titre


@dataclass
class BilanEcarts(Bilan):
    deezer_id: int | None = None
    #: Nom de l'artiste lu, pour l'en-tête du résumé (le hook headless ne
    #: reçoit que le bilan : l'en-tête sortait « Deezer —  (id 390) »).
    artiste: str = ""
    albums_lus: int = 0
    pistes_lues: int = 0
    ecarts: list[Ecart] = field(default_factory=list)
    #: Disques Deezer dont TOUTES les pistes sont connues sous un autre titre
    #: de disque (éditions jumelles « … » / « ... ») — information, pas écart.
    editions_jumelles: list[str] = field(default_factory=list)
    ambigu: list = field(default_factory=list)
    #: Liens prouvés écrits sans confirmation pendant cette détection.
    rattachements_auto: int = 0
    #: Le catalogue LU (disques + pistes), pour ce qui s'en sert sans relire
    #: Deezer — la nature des disques (`album_types.fiches_du_catalogue`).
    #: Jamais sérialisé dans les signalements.
    albums: list[AlbumDeezer] = field(default_factory=list)

    def compteurs(self) -> Counter:
        return Counter(e.nature for e in self.ecarts)

    def coches(self) -> list[Ecart]:
        return [e for e in self.ecarts if e.coche]


# ── Classification (pure) ────────────────────────────────────────────────────


def _titre_structure(piste: PisteDeezer) -> str:
    """Le titre que Deezer STRUCTURE (« titre court - version ») quand il sépare
    la version, sinon son titre complet."""
    if piste.title_version:
        return f"{piste.title_short} - {piste.title_version.strip('()[]')}"
    return piste.title


def _variante_de(piste: PisteDeezer):
    """(socle normalisé, est une version ?) — `title_version` de Deezer d'abord
    (structuré), le titre complet en repli."""
    if piste.title_version:
        structure = _titre_structure(piste)
        if porte_une_version(structure):
            socle = (
                normalize_title(piste.title_short)
                if piste.title_short
                else socle_normalise(structure)
            )
            return socle, not mention_editoriale(structure)
    return socle_normalise(piste.title), porte_une_version(piste.title) and not (
        mention_editoriale(piste.title)
    )


_MENTIONS_SANS_ARTISTE = frozenset({"traditional", "traditionnel", "trad"})


def nom_de_contributeur_plausible(nom: str | None) -> bool:
    """PUR. Deezer crée parfois une entité d'artiste à partir d'un titre mal
    découpé : « Soprano) / Ils Disent / Personne n'est Innocent » est
    contributeur de « La Colombe » de Médine (2026-09-24). Une parenthèse
    orpheline trahit la coupure — jamais un nom d'artiste. « Traditional » non
    plus : c'est la mention d'un air du domaine public (« Al-Jilani » de Kery
    James, 2026-11-06), pas un invité. Les parenthèses se jugent dans
    l'ORDRE, pas au seul compte : « Alpha 5.20) / Syndrome de Stockholm (feat.
    Sefyu) / La Rue En Direct (feat. Alonzo & Sinik » en a autant d'ouvrantes
    que de fermantes (« Le Mal Qu'on Fait », 2026-12-15)."""
    from src.utils.credit_roles import nom_tronque

    if not nom or not nom.strip() or normalize_name(nom) in _MENTIONS_SANS_ARTISTE:
        return False
    return not nom_tronque(nom)


def _edition_de_diffusion(piste: PisteDeezer) -> str | None:
    """Le libellé d'édition de diffusion de la piste (« Radio Edit »), ou None."""
    titre = _titre_structure(piste)
    return None if porte_une_version(titre) else edition_de_diffusion(titre)


def _edition_generique_de(piste: PisteDeezer) -> bool:
    """Une mention éditoriale (`mention_editoriale` du juge) : pas une nouvelle
    prise musicale."""
    return mention_editoriale(_titre_structure(piste))


def _cle_edition_generique(piste: PisteDeezer) -> str:
    """Titre du socle quand Deezer sépare seulement une mention éditoriale."""
    if piste.title_version:
        return normalize_title(piste.title_short or piste.title)
    return socle_normalise(piste.title)


#: « Titre [Nom] » : un nom entre crochets en fin de titre Genius.
_INTERPRETE_ENTRE_CROCHETS = re.compile(r"^(.*\S)\s*\[([^\]]+)\]\s*$")


def _match_existing(
    piste: PisteDeezer,
    *,
    by_deezer_id: dict[int, Track],
    by_isrc: dict[str, list[Track]],
    by_title: dict[str, list[Track]],
    title_key: str | None = None,
    by_compact: dict[str, list[Track]] | None = None,
    album: str | None = None,
    notre_id: int | None = None,
) -> tuple[Track | None, str | None]:
    """La fiche que cette piste désigne, et la PREUVE du rapprochement.

    De la plus forte à la plus faible : `deezer_id`, `isrc` (compatible avec le
    titre — une donnée source fautive ne relie jamais deux fiches), puis le
    titre, où la durée ne sert qu'à CONTREDIRE : deux durées connues qui
    concordent (± 2 s) ⇒ `title_duration` ; qui divergent ⇒
    `title_duration_conflict` (à confirmer) ; une durée manquante ⇒ `title`,
    sauf titre générique (Intro/Outro/Interlude…) où deux morceaux distincts
    portent couramment le même mot ⇒ `title_generique` (à confirmer).
    `(None, None)` quand aucune fiche ne porte ce titre.

    Deux gardes au rapprochement par TITRE (CORRECTIFS 2.2, 2026-10-10) :
    une piste du disque de l'artiste (`notre_id`) ne désigne pas d'office sa
    LIGNE D'INVITÉ chez un autre principal — « Par amour » de Diam's posé sur
    le « Par Amour » de Dinos feat. Diam's, « Lunatic » de Booba sur le
    « L.U.N.A.T.I.C. » de Lunatic — sauf si ce principal est crédité sur la
    piste (`title_autre_principal`, à confirmer) ; et un titre GÉNÉRIQUE ne
    se rapproche par la durée que dans le MÊME `album` (« INTRO » de *RIYAD
    SADIO* reliée à l'« Intro » de *Projet Blue Beam*).
    """
    title_key = title_key or normalize_title(piste.title)
    if piste.id in by_deezer_id:
        return by_deezer_id[piste.id], "deezer_id"
    if piste.isrc:
        for track in by_isrc.get(piste.isrc.upper(), []):
            if normalize_title(track.title) == title_key:
                return track, "isrc"
    candidats = by_title.get(title_key, [])
    if album and titre_generique(piste.title):
        # Genius distingue un titre générique par son DISQUE (« Intro (0.9) »,
        # « Intro (Vieilles merdes vol.II) ») là où Deezer écrit « Intro » :
        # Booba, l'Intro de *0.9* proposée absente (2026-10-18). La fiche de CE
        # disque passe avant toute « Intro » d'un autre.
        du_disque = [
            t
            for ts in by_title.values()
            for t in ts
            if t.album and _generique_du_disque(t, title_key, album)
        ]
        candidats = du_disque or candidats
    if not candidats and by_compact:
        # Même titre à l'ESPACE près : « 3 G » / « 3G », « A V L D » / « AVLD »,
        # « POL-AK » / « Polak » — créés en double par les écarts (CORRECTIFS 1.3).
        candidats = by_compact.get(title_key.replace(" ", ""), [])
    if not candidats:
        # Même titre à la GRAPHIE près (« Strass & paillettes » / « Strass et
        # paillettes », « 1 pour la plume » / « Un pour la plume ») : le juge
        # commun des titres, pas une clé de plus (2026-10-19).
        candidats = [
            t for ts in by_title.values() for t in ts if graphies_equivalentes(t.title, piste.title)
        ]
    if not candidats and sous_titre_descriptif(piste.title):
        # Un sous-titre qui DÉCRIT la place du morceau (« Lose Yourself (From
        # "8 Mile" Soundtrack) », « … (Extrait de la BO de …) ») n'en fait pas
        # un autre : la fiche au titre seul, la durée jugeant comme pour un
        # titre égal (2026-12-09, Eminem : l'édition clean de *Curtain Call*
        # proposée absente, cochée). Le juge est celui des certifs
        # (`sous_titre_descriptif`, jamais un sous-titre libre).
        candidats = by_title.get(normalize_title(titre_sans_sous_titre(piste.title)), [])
    if not candidats and piste.contributors:
        # Genius nomme l'INTERPRÈTE d'un skit entre crochets : « Skit - Dream
        # Bank [Sofiane Pamart] » = la piste « Skit - Dream Bank » de Deezer
        # quand Sofiane Pamart y est crédité (Médine, *Storyteller* : fiche
        # créée en double le 2026-09-22). Le nom doit être un crédité de la
        # piste : « [Remix] », « [V2] » restent des versions.
        credites = {normalize_name(nom) for _, nom in piste.contributors}
        candidats = [
            t
            for ts in by_title.values()
            for t in ts
            if (m := _INTERPRETE_ENTRE_CROCHETS.match(t.title or ""))
            and normalize_title(m.group(1)) == title_key
            and normalize_name(m.group(2)) in credites
        ]
    if not candidats:
        return None, None
    # Une piste DÉLIÉE à la main ne revient pas sur cette fiche.
    candidats = [t for t in candidats if piste.id not in deezer_refuses(t)]
    if not candidats:
        return None, None
    siennes = [t for t in candidats if not _invite_d_un_autre(t, piste, notre_id)]
    if not siennes:
        return candidats[0], "title_autre_principal"
    candidats = siennes
    if len(candidats) > 1:
        # Disque d'un AUTRE (KIDS SEE GHOSTS) : sa ligne est celle dont il est le
        # principal, pas l'homonyme d'un troisième (« Reborn » de Dirty Nice).
        du_disque = [
            t
            for t in candidats
            if t.is_featuring
            and t.primary_artist_name
            and piste.artist_name
            and names_match_as_words(t.primary_artist_name, piste.artist_name)
        ]
        candidats = du_disque or candidats
    generique = bool(set(title_key.split()) & MOTS_DE_MEME_MORCEAU)
    if generique and album is not None:
        siens = [
            t
            for t in candidats
            if t.album
            and (
                cle_album(t.album) == cle_album(album) or _generique_du_disque(t, title_key, album)
            )
        ]
        if not siens:
            return candidats[0], "title_generique"
        candidats = siens
    if piste.duration is not None:
        datees = [t for t in candidats if t.duration is not None]
        a_duree = [
            t for t in datees if abs(int(piste.duration) - int(t.duration)) <= MEME_FICHIER_S
        ]
        if len(a_duree) > 1:
            # Deux fiches au même titre et à la même durée : la première venue
            # n'est pas une preuve (CORRECTIFS 2.2).
            return a_duree[0], "title_ambigu"
        if a_duree:
            return a_duree[0], "title_duration"
        if datees and len(datees) == len(candidats):
            return datees[0], "title_duration_conflict"
    if set(title_key.split()) & MOTS_DE_MEME_MORCEAU:
        return candidats[0], "title_generique"
    if len(candidats) > 1:
        # Doublon intra-artiste (Josman « BOSS »/« Boss ») : désigner l'un des
        # deux au hasard renseignerait la mauvaise fiche — à confirmer.
        return candidats[0], "title_ambigu"
    return candidats[0], "title"


def _generique_du_disque(track: Track, title_key: str, album: str) -> bool:
    """La fiche au titre générique est celle de CE disque : même clé d'album et
    le nom du disque en suffixe, ou ce nom ABRÉGÉ (« Intro (Speakerboxxx) » sur
    *Speakerboxxx/The Love Below*, « Intro (on est là là volume 2) » sur *On est
    là là, Vol. 2* ; 2026-12-21). Jamais un autre tome."""
    if cle_album(track.album) == cle_album(album):
        return normalize_title(titre_sans_son_disque(track.title, track.album)) == title_key
    if not (meme_disque(track.album, album) and memes_parties_de_disque(track.album, album)):
        return False
    m = _GROUPE_FINAL_DU_TITRE.match(track.title or "")
    if not m or normalize_title(m[1]) != title_key:
        return False
    return meme_disque(m[2], album) and memes_parties_de_disque(m[2], album)


#: « Intro (Got Purp? Vol. 2) » : le titre, puis son dernier groupe.
_GROUPE_FINAL_DU_TITRE = re.compile(r"^(.+?)\s*[\(\[]([^()\[\]]+)[\)\]]\s*$")


def _invite_d_un_autre(track: Track, piste: PisteDeezer, notre_id: int | None) -> bool:
    """La fiche est la ligne d'INVITÉ de l'artiste chez un autre principal, et la
    piste — sur le disque de l'artiste — ne crédite pas ce principal."""
    if notre_id is None or piste.artist_id != notre_id:
        return False
    if not (track.is_featuring and track.primary_artist_name):
        return False
    credites = [piste.artist_name, *(nom for _, nom in piste.contributors)]
    return not any(names_match_as_words(track.primary_artist_name, n) for n in credites if n)


def _motif_preuve(piste: PisteDeezer, track: Track, preuve: str) -> str:
    return {
        "deezer_id": "même identifiant Deezer",
        "isrc": "même ISRC et même titre",
        "title_duration": "même titre, durée compatible",
        "title": "même titre (durée non comparable)",
        "title_generique": "titre générique, durée non comparable — à confirmer",
        "title_ambigu": "plusieurs fiches portent ce titre — à confirmer",
        "title_autre_principal": (
            f"fiche d'invité chez {track.primary_artist_name}, absent de la piste — à confirmer"
        ),
        "title_duration_conflict": (
            f"même titre, durée différente (Deezer {piste.duration} s / base {track.duration} s)"
            " — à confirmer"
        ),
    }[preuve]


#: Une piste d'au moins une demi-heure, aussi longue que la moitié des autres
#: réunies : le mix CONTINU du disque (*Late Night Tales: Bonobo*, 4 497 s).
DUREE_MIX_CONTINU = 30 * 60
#: « Flicker (Mixed) », « If You (Mixed, Club Mix) » ; pas « (Mixed by X) ».
_PISTE_MIXEE = re.compile(r"[\(\[]\s*mixed\s*[\)\],]", re.IGNORECASE)


def piste_du_mix_continu(album: AlbumDeezer) -> PisteDeezer | None:
    """PUR. La piste qui est le mix ENTIER du disque, ou None."""
    if len(album.pistes) < 5:
        return None
    longue = max(album.pistes, key=lambda p: p.duration or 0)
    duree = longue.duration or 0
    reste = sum(p.duration or 0 for p in album.pistes) - duree
    return longue if duree >= DUREE_MIX_CONTINU and duree * 2 >= reste else None


def est_un_mix_de_dj(album: AlbumDeezer) -> bool:
    """PUR. Le disque est le MIX d'un DJ : des morceaux DÉJÀ PARUS, enchaînés ou
    choisis par l'artiste — pas des originaux faits pour son disque, la raison
    pour laquelle un disque garde toutes ses pistes (décision utilisateur
    2026-12-19). Reconnu à ce que Deezer en dit : « (DJ Mix) » au titre, la
    moitié des pistes « (Mixed) », ou la piste du mix continu.

    Ni la part des pistes d'autres artistes (*Echelon* de Vald, *Got Purp?* de
    Big Boi, *Chardons Bleus* : des originaux), ni le type « DJ-mix » de
    MusicBrainz, qui couvre des mixtapes de rap (*L'Esquisse* de Keny Arkana,
    *Flashback* de Swift Guad). Simulé sur les 4 395 disques Deezer de nos
    artistes : aucun n'est touché."""
    if segment_de_dj_mix(None, album.title):
        return True
    mixees = sum(1 for p in album.pistes if _PISTE_MIXEE.search(p.title))
    if album.pistes and mixees * 2 >= len(album.pistes):
        return True
    return piste_du_mix_continu(album) is not None


def classer(
    albums: list[AlbumDeezer],
    base: list[Track],
    albums_base: list[dict],
    notre_id: int,
    liens_connus: set[tuple[int, int]] | frozenset = frozenset(),
    editions_connues: frozenset[int] = frozenset(),
    pages_rattachees: frozenset[int] = frozenset(),
) -> tuple[list[Ecart], list[str]]:
    """Les pistes Deezer absentes de la base, classées. Rend `(ecarts, editions_jumelles)`.

    `base` = la discographie RÉUNIE (groupes/collectifs compris : un album de
    formation n'est pas une apparition). Un disque étranger n'apporte que les
    pistes dont les contributeurs (lus par l'appelant) comptent l'artiste.
    `liens_connus` = `(id d'album Deezer, track_id)` déjà dans le catalogue des
    parutions : une piste déjà rattachée n'est ni reproposée ni recomptée.
    `editions_connues` = ID Deezer déjà notés en ÉDITION d'une fiche
    (`track_editions`) : rangés, jamais reproposés — Kanye « Ni**as In Paris
    (Album Version Edited) » ressortait « absent » à chaque run (2026-10-27).
    `pages_rattachees` = pages déjà rattachées à une parution
    (`dm.pages_deezer_rattachees`) : muettes, sauf quand la piste désigne la
    fiche que CE disque relie déjà (lien à revoir, fiche à compléter).
    """
    titres: dict[str, Track] = {}
    titres_tous: dict[str, list[Track]] = {}
    titres_compacts: dict[str, list[Track]] = {}
    deezer_ids: dict[int, Track] = {}
    isrcs: dict[str, list[Track]] = {}
    socles: dict[str, Track] = {}
    # La même souche à la graphie de la PARTIE près (« pt. 2 » / « Part. 2 »).
    socles_par_partie: dict[str, Track] = {}
    for t in base:
        k = normalize_title(t.title)
        titres.setdefault(k, t)
        titres_tous.setdefault(k, []).append(t)
        titres_compacts.setdefault(k.replace(" ", ""), []).append(t)
        if t.deezer_id:
            deezer_ids[int(t.deezer_id)] = t
        if t.isrc:
            isrcs.setdefault(str(t.isrc).upper(), []).append(t)
        if not porte_une_version(t.title):
            # Entre deux fiches au même socle, celle où l'artiste n'a qu'un
            # rôle SECONDAIRE (producteur, auteur) n'est l'original qu'à défaut
            # d'autre, comme chez `version_heritage.socle_parmi` (2026-11-22 :
            # la démo de « The Return of Chip Douglas » de Kid Cudi visait le
            # morceau de Nuevo (USA) qu'il produit, l'« Fugitif (Instrumental) »
            # de Shurik'n la page d'IAM qu'il écrit).
            if k not in socles or (socles[k].secondary_role and not t.secondary_role):
                socles[k] = t
            cle_partie = cle_de_socle(t.title)
            if cle_partie and (
                cle_partie not in socles_par_partie
                or (socles_par_partie[cle_partie].secondary_role and not t.secondary_role)
            ):
                socles_par_partie[cle_partie] = t
    cles_albums = {cle_album(t.album) for t in base if t.album}
    cles_albums |= {cle_album(a.get("title")) for a in albums_base if a.get("title")}
    # Disques que la base ne connaît QUE par des lignes d'invité : celui d'un
    # autre où l'artiste fait un feat (Freeze Corleone chez Jack Many, *MJ Des
    # flingues et des roses* : 13 pistes proposées « absentes » et cochées,
    # 2026-10-18). Pour un disque crédité à un autre, ce n'est pas le nôtre.
    par_disque: dict[str, list[Track]] = {}
    for t in base:
        if t.album:
            par_disque.setdefault(cle_album(t.album), []).append(t)
    cles_invite_seulement = {
        c for c, fiches in par_disque.items() if all(t.is_featuring for t in fiches)
    }
    ids_albums = {int(a["deezer_album_id"]) for a in albums_base if a.get("deezer_album_id")}
    # Le disque relié par son ID Deezer garde le titre de la BASE, qui peut
    # différer du sien : « Des flingues et des roses » en base, « MJ Des
    # flingues et des roses » chez Deezer (cassette Freeze, 2026-10-19).
    cles_par_id = {
        int(a["deezer_album_id"]): cle_album(a["title"])
        for a in albums_base
        if a.get("deezer_album_id") and a.get("title")
    }
    ecarts: list[Ecart] = []
    jumelles: list[str] = []
    for album in albums:
        est_a_nous = album.artist_id == notre_id
        # Compilation, bande originale (« Various Artists ») : comme sur le
        # disque d'un tiers, seule la participation de l'artiste compte (R1) —
        # jamais « connu » : ses pistes manquantes sont celles des autres.
        compilation = album.artist_id == ID_VARIOUS_ARTISTS
        cle = cle_album(album.title)
        cle_base = base_album_key(normalize_title(album.title), cles_albums)
        cles_du_disque = {cle, cle_base, cles_par_id.get(album.id)} - {None}
        connu = (
            not compilation
            and (album.id in ids_albums or cle in cles_albums or cle_base is not None)
            and not (not est_a_nous and cles_du_disque & cles_invite_seulement)
        )
        inconnues: list[tuple[PisteDeezer, Track | None, bool, str | None]] = []
        mix_de_dj = est_un_mix_de_dj(album)
        mix_continu = piste_du_mix_continu(album) if mix_de_dj else None
        for p in album.pistes:
            if p is mix_continu:
                continue
            if p.id in editions_connues and p.id not in deezer_ids:
                continue
            # « Album Version » est parfois porté hors du titre principal : le
            # socle est alors `title_short`, pas la chaîne décorée Deezer.
            edition_generique = _edition_generique_de(p)
            cle_piste = _cle_edition_generique(p) if edition_generique else None
            existing, match_by = _match_existing(
                p,
                by_deezer_id=deezer_ids,
                by_isrc=isrcs,
                by_title=titres_tous,
                title_key=cle_piste,
                by_compact=titres_compacts,
                album=album.title,
                notre_id=notre_id,
            )
            if (
                p.id in pages_rattachees
                and p.id not in deezer_ids
                and (existing is None or (album.id, existing.id) not in liens_connus)
            ):
                continue

            # Le mix d'un DJ n'apporte que SES morceaux : signé par lui, il ne
            # vaut pas présence (décision utilisateur 2026-12-19).
            present = (
                ((est_a_nous or connu) and not mix_de_dj)
                or ((compilation or mix_de_dj) and p.artist_id == notre_id)
                or notre_id in {cid for cid, _ in p.contributors}
            )
            motif_version = (
                autre_enregistrement(p.isrc, p.duration, p.id, existing)
                if existing is not None
                and match_by not in ("deezer_id", "isrc")
                and (album.id, existing.id) not in liens_connus
                and not _edition_de_diffusion(p)
                and not edition_generique
                else None
            )
            if motif_version is not None and titre_generique(p.title):
                # L'« Intro » d'un AUTRE disque n'est pas l'original dont celle-ci
                # serait une version (Busta Flex, La Smala, Outkast : 21 génériques
                # rangés « version », donc hors des règles des génériques ;
                # 2026-12-21) : une piste absente de la base.
                if present:
                    inconnues.append((p, None, False, None))
                continue
            if motif_version is not None:
                # Règle 1 (2026-11-22) : un autre enregistrement au même titre
                # est une VERSION de la fiche, pas son édition.
                if present:
                    inconnues.append((p, existing, True, motif_version))
                continue
            if existing is not None:
                # Un titre ne prouve rien sur le disque d'un AUTRE où l'artiste
                # n'est pas crédité : homonyme, on passe (comme avant e31).
                if not present and match_by not in ("deezer_id", "isrc"):
                    continue
                if (album.id, existing.id) in liens_connus:
                    revue = _lien_a_revoir(p, existing)
                    if revue is not None:
                        ecarts.append(
                            Ecart(
                                nature="link_review",
                                album=album,
                                piste=p,
                                existing_track=existing,
                                matched_by="known_link",
                                motifs=[revue],
                            )
                        )
                        continue
                    reste = _reste_a_renseigner(p, existing)
                    if not reste:
                        continue
                    # Le lien existe déjà, mais la fiche n'a pas reçu ce que la
                    # piste porte — les 314 liens écrits AVANT que le lien
                    # renseigne la fiche (2026-09-22). Repassé en 🔗 tant qu'il
                    # reste quelque chose à donner, muet ensuite : sans cette
                    # règle, `liens_connus` les aurait sautés pour toujours.
                    ecarts.append(
                        Ecart(
                            nature="link",
                            album=album,
                            piste=p,
                            existing_track=existing,
                            matched_by=match_by,
                            coche=True,
                            motifs=[f"parution déjà connue — fiche à compléter ({reste})"],
                        )
                    )
                    continue
                sures = PREUVES_SURES_COMPILATION if compilation else PREUVES_SURES
                nature = "link" if match_by in sures else "link_candidate"
                ecarts.append(
                    Ecart(
                        nature=nature,
                        album=album,
                        piste=p,
                        existing_track=existing,
                        matched_by=match_by,
                        coche=nature == "link",
                        motifs=[_motif_preuve(p, existing, match_by)],
                    )
                )
                continue
            if not present:
                continue
            socle_key, est_version = _variante_de(p)
            socle = (
                socles.get(socle_key)
                or titres.get(socle_key)
                or socles_par_partie.get(cle_de_socle(p.title_short or p.title))
            )
            inconnues.append((p, socle, est_version and socle is not None, None))
        if not inconnues:
            if album.pistes and not connu:
                jumelles.append(album.title)
            continue
        versions = sum(1 for _, _, v, _ in inconnues if v)
        disque_de_versions = not connu and versions * 2 >= len(inconnues)
        for p, socle, est_version, motif_version in inconnues:
            if not est_a_nous and not connu:
                # Un disque CONNU de la base reste le nôtre même si Deezer le
                # crédite au beatmaker (« Chardons Bleus » — Mani Deiz) : ses
                # pistes manquantes sont des trous, pas des apparitions.
                nature = "apparition"
            elif est_version:
                nature = "version"
            elif connu:
                nature = "absent"
            elif disque_de_versions:
                nature = "version"
            else:
                nature = "album_absent"
            e = Ecart(nature=nature, album=album, piste=p, socle=socle)
            e.coche = nature in ("absent", "album_absent")
            if nature == "apparition":
                e.motifs.append(f"disque de {album.artist_name}")
            if nature == "version" and socle is not None:
                e.motifs.append(f"version de « {socle.title} »")
            if motif_version:
                e.motifs.append(motif_version)
            ecarts.append(e)
    _degrader_liens_divergents(ecarts)
    return ecarts, jumelles


def _lien_a_revoir(piste: PisteDeezer, track: Track) -> str | None:
    """Motif de revue d'un lien connu, ou None.

    Seule une durée INDÉPENDANTE de Deezer peut contredire le lien — une durée
    écrite par ce lien le validerait par sa propre conséquence. Et comme
    `deezer` est en tête de l'arbitrage, après un lien c'est LUI qui gagne la
    colonne : la durée d'une autre source ne survit que dans
    `durations_observees` (mapper), c'est là qu'on regarde ; à défaut, la
    colonne arbitrée quand sa source est indépendante. `legacy` compte —
    origine inconnue, ça vaut un regard.

    Le VOTE des catalogues tranche ensuite (2026-10-13, `vote_durees`) : un
    lien que deux catalogues confirment n'est pas mis en doute par une source
    fragile seule (« 100-8 Zoo » : Discogs 402 s, Deezer, Spotify, Apple et
    YouTube 274 s), ni par UN catalogue contre tous — c'est alors ce témoin
    que le panneau accuse (`revue.duree_isolee`).
    """
    from src.utils.vote_durees import FRAGILES, MAJORITAIRE, SOUTENUE, voter

    if piste.duration is None:
        return None
    independantes = {
        src: v for src, v in (track.durations_observees or {}).items() if src != "deezer" and v
    }
    if not independantes and track.duration and track.duration_source not in (None, "deezer"):
        independantes = {track.duration_source: track.duration}
    contredisent = [
        (source, duree)
        for source, duree in sorted(independantes.items())
        if abs(int(piste.duration) - int(duree)) > ECART_DUREE_LIEN_A_REVOIR
    ]
    if not contredisent:
        return None
    vote = voter(
        {**independantes, "deezer": piste.duration},
        piste.duration,
        editions=getattr(track, "durees_editions", ()) or (),
    )
    if vote and vote.nature in (SOUTENUE, MAJORITAIRE):
        return None
    # Des sources FRAGILES seules (Discogs, SongBPM, legacy) peuvent contredire,
    # jamais prouver : sans aucun catalogue solide contre, le lien tient
    # (décision utilisateur 2026-10-21, Kanye « FOREVER » : Deezer 136 s,
    # Discogs 87 s — Spotify et YouTube à 2:15-2:16).
    if vote and not vote.contre:
        return None
    # Le motif nomme d'abord une source solide, s'il y en a une.
    source, duree = min(contredisent, key=lambda sd: sd[0] in FRAGILES)
    return (
        f"lien existant : Deezer {piste.duration} s / fiche {duree} s "
        f"({source}) — cocher pour délier"
    )


def _reste_a_renseigner(piste: PisteDeezer, track: Track) -> str:
    """Ce que cette piste peut encore apporter à la fiche (« id Deezer, durée »),
    ou "" si elle n'a plus rien à donner. Prédicat PUR, lu sur l'objet : la
    durée `deezer` vit dans `durations_observees` (posé par le mapper)."""
    manques = []
    if piste.id and track.deezer_id is None:
        manques.append("id Deezer")
    if piste.isrc and not track.isrc:
        manques.append("ISRC")
    if piste.duration and not (track.durations_observees or {}).get("deezer"):
        manques.append("durée")
    return ", ".join(manques)


def _degrader_liens_divergents(ecarts: list[Ecart]) -> None:
    """Deux pistes liées au TITRE à la même fiche, à durées Deezer divergentes
    (> 2 s) : l'une des deux n'est pas cet enregistrement, et écrire les deux
    dans le même run ferait écraser la première durée par la seconde en
    silence. Les deux passent en ❓."""
    par_fiche: dict[int, list[Ecart]] = {}
    for e in ecarts:
        if e.nature == "link" and e.matched_by == "title" and e.existing_track is not None:
            par_fiche.setdefault(id(e.existing_track), []).append(e)
    for groupe in par_fiche.values():
        durees = {e.piste.duration for e in groupe if e.piste.duration is not None}
        if len(durees) < 2 or max(durees) - min(durees) <= MEME_FICHIER_S:
            continue
        for e in groupe:
            e.nature, e.coche = "link_candidate", False
            e.motifs.append(
                "durées Deezer divergentes entre parutions "
                f"({' / '.join(f'{d} s' for d in sorted(durees))}) — à confirmer"
            )


def cocher_par_defaut(ecarts: list[Ecart], base: list[Track]) -> None:
    """Une version est cochée d'office si Genius la connaît ou si Kworb lui a
    déjà un ID Spotify (rendition sur le socle) — ReccoBeats suivra."""
    for e in ecarts:
        if e.nature != "version" or e.socle is None:
            continue
        for entree in getattr(e.socle, "spotify_id_entries", None) or []:
            if (
                entree.est_rendition
                and not entree.variant_track_id
                and entree.label
                and (
                    meme_titre_normalise(entree.label, e.titre)
                    or meme_prise_de_version(entree.label, e.titre)
                )
            ):
                e.kworb_spotify_id = entree.spotify_id
                e.motifs.append("Kworb la connaît (ID Spotify, streams)")
                break
        if e.genius:
            e.motifs.append(f"page Genius : {e.genius.get('title')}")
        e.coche = bool(e.genius or e.kworb_spotify_id)


def page_propre_a_la_version(genius: dict | None, socle: Track | None) -> dict | None:
    """PUR. La page Genius accrochée à une VERSION, sauf si c'est celle de son
    original : au titre nu (prise d'un disque live), la recherche par le titre
    retrouve la page du studio (Everlast *The Life Acoustic*, 2026-11-26 :
    22 / 35 « autres enregistrements » portaient la page de leur socle) — la
    fiche créée l'aurait reprise, doublon de l'original."""
    if not genius or socle is None or not socle.genius_id:
        return genius
    return None if str(genius.get("id")) == str(socle.genius_id) else genius


def accrocher_genius(ecarts: list[Ecart], artist, genius_api) -> None:
    """Cherche la page Genius de chaque écart (artiste principal + titre
    normalisé identiques, hit UNIQUE) ; sans hit sûr, rien n'est accroché."""
    if genius_api is None:
        return
    cible = normalize_name(artist.name)
    for e in ecarts:
        if e.nature == "apparition":
            continue
        try:
            hits = genius_api.search_songs(f"{artist.name} {e.piste.title_short or e.titre}")
        except QuotaGeniusAtteint:
            # Chaque écart suivant prendrait le même 429 : on s'arrête et on le DIT.
            logger.warning("Quota Genius atteint : pages Genius non cherchées pour la suite")
            return
        except Exception:  # noqa: BLE001 — une recherche ratée n'accroche rien, c'est tout
            logger.exception("Recherche Genius échouée")
            continue
        voulu = normalize_title(e.titre)
        bons = [
            h
            for h in hits
            if normalize_name((h.get("primary_artist") or {}).get("name") or "") == cible
            and normalize_title(h["title"]) == voulu
        ]
        if len(bons) == 1:
            e.genius = page_propre_a_la_version(bons[0], e.socle)


# ── Détection (async) ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class PreuvesProfil:
    """Ce qui juge le PREMIER passage d'un artiste ajouté sans page Genius, sur
    le profil Deezer donné à la main (`artiste.ajouter_sans_genius`) : aucun de
    ses disques n'est encore connu, la règle « aucun disque connu ⇒ tout à
    l'humain » n'y créerait jamais rien (Redbong, 2026-12-19).

    `titres_spotify` / `titres_discogs` : titres des disques du profil Spotify
    et des parutions Discogs (rôle « Main ») donnés à l'ajout ; None = non lus."""

    profil_deezer_id: int
    titres_spotify: tuple[str, ...] | None = None
    titres_discogs: tuple[str, ...] | None = None


def etrangers_du_premier_passage(
    albums: list[AlbumDeezer], inconnus: set[int], preuves: PreuvesProfil
) -> dict[int, str]:
    """PUR. Les disques du premier passage qui vont à l'humain, avec leur motif
    (décision utilisateur 2026-12-19). Passe d'office un disque CRÉDITÉ au
    profil donné, au genre majoritaire des disques du profil OU présent sur le
    profil Spotify ou dans les parutions Discogs donnés (`meme_disque`).

    Le genre seul est trop bruyant (simulé : 6 vrais disques de Bonobo classés
    « Dans » au lieu d'« Electro ») ; avec Spotify, 0 faux sur Redbong, Karlit &
    Kabok et Bonobo, et les disques d'autres artistes du profil (*City Lounge*
    de Gush, singles de Chris Lake) vont à l'humain. Reste invisible : un
    homonyme au même genre sur les DEUX profils."""
    from src.utils.version_descriptors import meme_disque

    du_profil = [a for a in albums if a.pistes and a.artist_id == preuves.profil_deezer_id]
    comptes = Counter(g for a in du_profil for g in set(a.genres))
    plus = max(comptes.values(), default=0)
    majoritaires = {g for g, n in comptes.items() if n == plus}
    ailleurs = (preuves.titres_spotify or ()) + (preuves.titres_discogs or ())
    etrangers: dict[int, str] = {}
    for a in albums:
        if a.id not in inconnus:
            continue
        if a.artist_id != preuves.profil_deezer_id:
            etrangers[a.id] = f"premier passage, disque crédité à {a.artist_name or 'un autre'}"
        elif not (majoritaires & set(a.genres)) and not any(
            meme_disque(a.title, t) for t in ailleurs
        ):
            genre = ", ".join(a.genres) or "sans genre"
            etrangers[a.id] = (
                f"premier passage, genre {genre} hors du profil, ni sur Spotify ni sur Discogs"
            )
    return etrangers


def _pistes_a_lui(album: AlbumDeezer) -> list[PisteDeezer]:
    """PUR. Les pistes qui disent si le disque est connu : toutes, sauf sur le
    mix d'un DJ, où celles des autres ne sont pas proposées — comptées, elles
    feraient passer pour « connu » un mix dont la base n'a rien."""
    if not est_un_mix_de_dj(album):
        return album.pistes
    continu = piste_du_mix_continu(album)
    return [p for p in album.pistes if p is not continu and p.artist_id == album.artist_id]


def marquer_disques_etrangers(
    albums: list[AlbumDeezer], ecarts: list[Ecart], preuves: PreuvesProfil | None = None
) -> None:
    """Un profil Deezer peut mêler deux homonymes (Anton Serra, 1666208 : le
    rappeur et le flûtiste, 22 fiches créées d'office le 2026-11-04). Un disque
    dont AUCUNE piste n'est connue, d'un genre qu'aucun disque connu de l'artiste
    n'a, ne crée rien seul : il va à l'humain, décoché.

    Les genres « connus » ne viennent que des disques dont une piste au moins
    est en base : un single d'homonyme entièrement inconnu n'en apporte pas
    (WZRD, CFR, 2026-11-13). Un profil dont AUCUN disque n'est connu n'a pas
    de genre de référence : tous ses disques entièrement inconnus vont à
    l'humain, singles compris (The Graduates : tout le profil était un groupe
    pop-rock, 47 fiches créées d'office le 2026-11-13).

    Un SINGLE inconnu d'un genre étranger va aussi à l'humain (décision
    utilisateur 2026-11-14, remplace « un single d'un autre genre n'est pas un
    homonyme » du 2026-11-04) : simulée sur les 74 profils de la base, 46
    singles hors base au genre étranger, dont 41 d'homonymes (WZRD 30, CFR 10,
    KSG « Lil Demon ») et 5 vrais, laissés à l'humain."""
    absentes = {(e.album.id, e.piste.id) for e in ecarts if e.nature in ("absent", "album_absent")}
    inconnus = {
        a.id
        for a in albums
        if (siennes := _pistes_a_lui(a)) and all((a.id, p.id) in absentes for p in siennes)
    }
    # Le genre d'une compilation (bande originale : « Films/Jeux vidéo ») ne
    # dit rien de l'artiste.
    connus = {
        g
        for a in albums
        if a.pistes and a.id not in inconnus and a.artist_id != ID_VARIOUS_ARTISTS
        for g in a.genres
    }
    if not any(a.pistes and a.id not in inconnus for a in albums) and preuves is not None:
        etrangers = etrangers_du_premier_passage(albums, inconnus, preuves)
    elif not any(a.pistes and a.id not in inconnus for a in albums):
        etrangers = {
            a.id: "aucun disque de ce profil n'est connu" for a in albums if a.id in inconnus
        }
    elif not connus:
        return  # disques connus sans genre : rien à comparer
    else:
        etrangers = {
            a.id: f"genre {', '.join(a.genres)}"
            for a in albums
            if a.id in inconnus and a.genres and not connus & set(a.genres)
        }
    for e in ecarts:
        if e.album.id in etrangers and (e.album.id, e.piste.id) in absentes:
            e.disque_etranger = True
            e.coche = False
            e.motifs.append(
                f"disque entier inconnu, {etrangers[e.album.id]} : un homonyme sur le même profil ?"
            )


def discographie_de_classement(dm, artist) -> list[Track]:
    """Les fiches que le classement lit : la discographie réunie, et les durées
    de leurs ÉDITIONS (`track_editions`). Sans elles, un lien vers la radio
    edit d'une fiche ressortait « à revoir » à chaque run (Booba « Avant De
    Partir (Radio Edit) » 250 s face à l'album 325 s, 2026-10-19) — le vote
    les attendait (`_lien_a_revoir`), personne ne les chargeait."""
    from src.utils.vote_durees import editions_distinctes

    base = dm.discographie_reunie(artist, une_par_enregistrement=False)
    durees = dm.get_artist_edition_durations(artist.id)
    for t in base:
        t.durees_editions = editions_distinctes(
            durees.get(t.id, ()), (t.durations_observees or {}).get("deezer")
        )
    return base


async def _lire_contributeurs(
    client, http, bilan: BilanEcarts, album: AlbumDeezer, titres_connus: set[str]
) -> None:
    """Disque d'un autre : les contributeurs par piste disent si l'artiste y
    est — lus seulement pour les pistes au titre inconnu de la base."""
    non_lues = 0
    for p in album.pistes:
        if normalize_title(p.title) in titres_connus:
            continue
        try:
            detail = await client.get_track_async(http, p.id, exiger=True)
        except SansReponse:
            non_lues += 1
            continue
        if detail:
            p.contributors = [
                (int(c["id"]), c.get("name") or "")
                for c in detail.get("contributors") or []
                if c.get("id")
            ]
    if non_lues:
        bilan.signaler(f"« {album.title} » : {non_lues} piste(s) sans réponse")


#: Disques de suite sans réponse avant d'arrêter la lecture : la source est tombée.
_DISQUES_MUETS_DE_SUITE = 3


class _Lecture:
    """Lit les disques un à un. Un disque sans réponse rend le bilan INCOMPLET
    (ses signalements ne remplacent alors rien) sans arrêter les suivants ;
    plusieurs de suite arrêtent la lecture."""

    def __init__(self, client, http, bilan: BilanEcarts) -> None:
        self.client, self.http, self.bilan = client, http, bilan
        self.non_lus = self.de_suite = 0

    async def fiche(self, album_id: int) -> dict | None:
        return await self._lire(self.client.get_album_async(self.http, album_id))

    async def pistes(self, album_id: int) -> list[dict] | None:
        return await self._lire(self.client.get_album_tracks_async(self.http, album_id))

    async def _lire(self, requete):
        try:
            rendu = await requete
        except SansReponse:
            self.non_lus += 1
            self.de_suite += 1
            return None
        self.de_suite = 0
        return rendu

    @property
    def tombee(self) -> bool:
        return self.de_suite >= _DISQUES_MUETS_DE_SUITE

    def conclure(self) -> None:
        if self.non_lus:
            suite = ", lecture arrêtée" if self.tombee else ""
            self.bilan.signaler(f"Deezer : {self.non_lus} disque(s) sans réponse{suite}")


async def _lire_compilations_connues(
    lecture: _Lecture, ids: list[int], titres_connus: set[str], should_stop
) -> list[AlbumDeezer]:
    """Les COMPILATIONS (« Various Artists ») que la base relie déjà à une
    fiche de l'artiste, absentes de son profil Deezer : la bande originale
    *8 Mile* (371899) n'est pas dans `/artist/13/albums`, et « Lose Yourself »
    n'y était jamais rattachée (2026-12-09). Seule la fiche du disque est lue
    pour un disque d'un autre interprète, qui ne sert pas : le profil de
    l'artiste les donne s'il y est crédité."""
    albums: list[AlbumDeezer] = []
    bilan = lecture.bilan
    for album_id in ids:
        if should_stop():
            bilan.interrompu("arrêt demandé")
            break
        if lecture.tombee:
            break
        fiche = await lecture.fiche(album_id)
        if not fiche or int((fiche.get("artist") or {}).get("id") or 0) != ID_VARIOUS_ARTISTS:
            continue
        pistes = await lecture.pistes(album_id)
        if pistes is None:
            continue
        album = AlbumDeezer.depuis(fiche, pistes)
        bilan.albums_lus += 1
        bilan.pistes_lues += len(album.pistes)
        await _lire_contributeurs(lecture.client, lecture.http, bilan, album, titres_connus)
        albums.append(album)
    return albums


async def detecter_async(
    client,
    http,
    dm,
    artist,
    *,
    deezer_id: int,
    should_stop=None,
    genius_api=None,
    preuves: PreuvesProfil | None = None,
) -> BilanEcarts:
    """Lit la discographie Deezer et classe les écarts. `client` = `DeezerAPI`.
    `preuves` : premier passage d'un artiste sans page Genius (`PreuvesProfil`)."""
    bilan = BilanEcarts(deezer_id=deezer_id, artiste=artist.name or "")
    should_stop = should_stop or (lambda: False)
    base = discographie_de_classement(dm, artist)
    albums_base = dm.get_albums_for_artist(artist.id)
    albums: list[AlbumDeezer] = []
    refuses = disques_refuses(artist.name)
    liens_connus = dm.get_deezer_release_links(artist.id)
    titres_connus = {normalize_title(t.title) for t in base}
    lus: set[int] = set()
    lecture = _Lecture(client, http, bilan)
    try:
        for brut in await client.get_artist_albums_async(http, deezer_id):
            if should_stop():
                bilan.interrompu("arrêt demandé")
                break
            lus.add(int(brut["id"]))
            if int(brut["id"]) in refuses:
                continue
            if lecture.tombee:
                break
            muets = lecture.non_lus
            fiche = await lecture.fiche(int(brut["id"]))
            if lecture.non_lus > muets:
                continue
            if not fiche:
                bilan.erreurs.append(f"fiche album {brut.get('title')} illisible")
                continue
            pistes = await lecture.pistes(int(brut["id"]))
            if pistes is None:
                continue
            album = AlbumDeezer.depuis(fiche, pistes)
            bilan.albums_lus += 1
            bilan.pistes_lues += len(album.pistes)
            if album.artist_id != deezer_id or est_un_mix_de_dj(album):
                await _lire_contributeurs(client, http, bilan, album, titres_connus)
            albums.append(album)
        if not should_stop() and not lecture.tombee:
            albums += await _lire_compilations_connues(
                lecture,
                sorted({a for a, _ in liens_connus} - lus - refuses),
                titres_connus,
                should_stop,
            )
        lecture.conclure()
    except Exception as e:  # noqa: BLE001 — le bilan porte l'échec, il ne le cache pas
        logger.exception("Lecture Deezer interrompue")
        bilan.signaler(f"Deezer : {e}")
    ecarts, jumelles = classer(
        albums,
        base,
        albums_base,
        deezer_id,
        liens_connus=liens_connus,
        editions_connues=dm.get_artist_edition_deezer_ids(artist.id),
        pages_rattachees=dm.pages_deezer_rattachees(artist.id),
    )
    # Une recherche Genius par écart, synchrone : hors de la boucle, que tous les
    # autres travaux partagent (D17 de la revue du 2026-12-22).
    await asyncio.to_thread(accrocher_genius, ecarts, artist, genius_api)
    cocher_par_defaut(ecarts, base)
    marquer_disques_etrangers(albums, ecarts, preuves)
    bilan.ecarts = ecarts
    bilan.editions_jumelles = jumelles
    bilan.albums = albums
    return bilan


@etape_de_flux("Écarts Deezer")
def detecter(
    runtime,
    artist,
    *,
    deezer_id: int,
    should_stop=None,
    genius_api=None,
    preuves: PreuvesProfil | None = None,
) -> BilanEcarts:
    """Pont sync (CLI, worker GUI) : la session async vit sur la boucle unique."""
    from src.concurrency import async_loop

    client = runtime.data_enricher.deezer_client
    http = runtime.data_enricher.http
    return async_loop.run_sync(
        detecter_async(
            client,
            http,
            runtime.data_manager,
            artist,
            deezer_id=deezer_id,
            should_stop=should_stop,
            genius_api=genius_api,
            preuves=preuves,
        )
    )


# ── Création (sur validation) ────────────────────────────────────────────────


#: Fin du compte rendu d'un geste qui n'a RIEN changé (relu par `revue_auto`).
SANS_EFFET = "— rien"


def _deja_en_base(e: Ecart, base: list[Track]) -> tuple[Track | None, str | None]:
    """La piste est-elle CONNUE de la base telle qu'elle est AU MOMENT de créer ?

    Un écart peut dater : signalé par un run, appliqué des jours plus tard depuis
    « À trancher » — entre-temps la fiche a pu être fusionnée, liée, renseignée.
    A2H « Home Sweet Home (Episode 2) », fusionné à la main le 29/09, recréé le
    30/09 depuis un signalement périmé alors que la fiche gardée portait déjà
    l'ISRC de la piste (CORRECTIFS 1.2, 2026-10-09). `(fiche, preuve)` :
    `deezer_id` et `isrc` à titre compatible ⇒ on RATTACHE ; `isrc_autre_titre`
    ⇒ on ne crée pas, sans rien affirmer (l'ISRC d'une fiche peut être faux) ;
    `title` (même titre à la graphie près) ⇒ rien.
    """
    p, titre = e.piste, e.titre_a_creer
    for t in base:
        if t.deezer_id and int(t.deezer_id) == p.id:
            return t, "deezer_id"
    if p.isrc:
        memes = [t for t in base if t.isrc and str(t.isrc).upper() == p.isrc.upper()]
        for t in memes:
            if meme_enregistrement_pour(t, titre, graphie=True):
                return t, "isrc"
        if memes:
            return memes[0], "isrc_autre_titre"
    # Le remix d'un autre remixeur n'est pas la fiche « (Remix) » nue de
    # l'artiste (`meme_enregistrement_pour`, 2026-10-26).
    for t in base:
        if meme_enregistrement_pour(t, titre, graphie=True) and not _autre_prise(t, p):
            return t, "title"
    return None, None


def _autre_prise(t: Track, p: PisteDeezer) -> bool:
    """PUR. Deux prises au même titre — deux concerts : « (Live au Zénith 1995) »
    et « (Live au Bataclan 1995) » de NTM, que le juge des titres tient pour la
    même version — sont deux enregistrements quand leurs ISRC diffèrent ET que
    leurs durées s'écartent de plus de 2 s (convention des prises au même titre,
    2026-10-15). Sans ce départage, la création se croyait déjà faite (2026-11-26 :
    NTM ×2, Oxmo « Alias Jon Smoke (Live) », 107 s contre 228 s)."""
    return bool(
        t.isrc
        and p.isrc
        and str(t.isrc).upper() != p.isrc.upper()
        and t.duration
        and p.duration
        and abs(int(t.duration) - int(p.duration)) > MEME_FICHIER_S
    )


def _date(texte: str | None) -> datetime | None:
    if not texte or texte.startswith("0000"):
        return None
    try:
        return datetime.strptime(texte[:10], "%Y-%m-%d")
    except ValueError:
        return None


def artiste_de_l_original(socle: Track, artist) -> str:
    """PUR. L'interprète principal de l'original d'une version créée : celui
    que sa page nomme, sinon l'artiste dont c'est la fiche — pas l'artiste qui
    crée la version (NTM « Un ange dans le ciel (Live …) », original de Kool
    Shen #31136, disait « Suprême NTM »).

    Le principal ne fait foi que lu sur une page GENIUS (c'est celui que Genius
    écrit dans ses propres relations) : une fiche sans page, créée depuis
    Deezer, porte en principal l'artiste du DISQUE où elle apparaît, qui peut
    n'être que son hôte (2026-11-22)."""
    if socle.primary_artist_name and (socle.genius_id or socle.genius_url):
        return socle.primary_artist_name
    proprietaire = socle.artist.name if socle.artist is not None else None
    return proprietaire or artist.name


def _est_l_artiste(artist, deezer_id: int | None, nom: str) -> bool:
    """L'interprète Deezer `(deezer_id, nom)` est-il l'artiste du run ? Par l'ID
    ou par le nom en mots entiers (un second profil Deezer du même nom)."""
    meme_id = (
        artist.deezer_id is not None
        and deezer_id is not None
        and int(artist.deezer_id) == int(deezer_id)
    )
    return meme_id or names_match_as_words(nom, artist.name)


def relation_d_une_apparition(artist, album: AlbumDeezer, piste: PisteDeezer):
    """PUR. `(is_featuring, primary_artist_name)` d'une piste hors des disques de
    l'artiste : invité de celui qui signe le disque. « Various Artists » n'est
    l'interprète de rien : sur une compilation, celui de la PISTE, et l'artiste
    lui-même quand c'est lui (« Booba Le Duc », 24 fiches le 2026-12-21, dont 20
    morceaux à lui rangés en featuring, hors de ses totaux)."""
    if album.artist_id != ID_VARIOUS_ARTISTS:
        return True, album.artist_name or None
    if piste.artist_name and _est_l_artiste(artist, piste.artist_id, piste.artist_name):
        return False, None
    return True, piste.artist_name or None


def _ligne(artist, e: Ecart, contributeurs: list[tuple[int, str]]) -> Track:
    """La ligne de morceau d'un écart, renseignée par Deezer."""
    a, p = e.album, e.piste
    track = Track(title=clean_stored_title(e.titre_a_creer), artist=artist)
    est_apparition = e.nature == "apparition"
    track.album = None if est_apparition else a.title
    track.track_number = p.position
    track.release_date = _date(a.release_date)
    track.duration = p.duration
    track.isrc = p.isrc
    track.deezer_id = p.id
    track.deezer_url = p.link
    track.lyrics.explicit = p.explicit
    track._deezer_album_id = a.id
    scope = (
        "own" if artist.deezer_id is not None and a.artist_id == artist.deezer_id else "appearance"
    )
    if artist.deezer_id is None and names_match_as_words(a.artist_name, artist.name):
        scope = "own"
    track.release_observations.append(
        ReleaseObservation(
            title=a.title,
            credited_artist_name=a.artist_name or None,
            release_date=track.release_date,
            record_type=a.record_type,
            scope=scope,
            source="deezer",
            external_release_id=a.id,
            external_track_id=p.id,
            disc_number=p.disk,
            track_number=p.position,
            confidence=e.matched_by or "identified",
            upc=a.upc,
            nb_pistes=a.nb_tracks,
        )
    )
    if est_apparition:
        track.is_featuring, track.primary_artist_name = relation_d_une_apparition(artist, a, p)
    elif p.artist_name and not _est_l_artiste(artist, p.artist_id, p.artist_name):
        # La piste d'un AUTRE sur un disque de l'artiste (règle fondatrice : il
        # garde toutes ses pistes) : cet autre en est le principal, comme une
        # page Genius d'un autre (`spotify_identity.noms_attendus`). Sans lui,
        # le gate Spotify n'attendait que l'artiste et refusait l'ID juste que
        # l'ISRC désignait (17 / 17 pistes d'*Echelon* de Vald, 2026-12-03).
        track.primary_artist_name = p.artist_name
    credits: list[Credit] = []
    vus: set[str] = set()
    # Les contributeurs de l'ALBUM ne disent rien d'une piste, sauf sur un single :
    # ceux d'un disque sont les invités de TOUT le disque (2026-11-06, Diam's et
    # neuf autres posés sur « 28 décembre 1977 » du live de Kery James).
    for _cid, nom in contributeurs or (a.contributors if a.nb_tracks == 1 else []):
        # Deezer liste parfois la même personne deux fois (deux rôles) : un
        # seul crédit (doublons Akalex, Dee Mad, Snight B — e47).
        if nom in vus:
            continue
        vus.add(nom)
        if not nom_de_contributeur_plausible(nom):
            logger.info(f"Contributeur Deezer écarté (nom malformé) : « {nom} »")
            continue
        if not names_match_as_words(nom, artist.name):
            if est_apparition and names_match_as_words(nom, a.artist_name):
                continue
            if track.primary_artist_name and names_match_as_words(nom, track.primary_artist_name):
                continue
            credits.append(Credit(name=nom, role=CreditRole.FEATURED, source="deezer"))
    if a.label:
        credits.append(Credit(name=a.label, role=CreditRole.LABEL, source="deezer"))
    track.credits = credits
    if e.socle is not None and not e.generique_d_un_autre_disque:
        track.relationships = [
            {
                "type": "remix_of" if est_un_remix(p.title) else "version_of",
                "title": e.socle.title,
                "artist": artiste_de_l_original(e.socle, artist),
                "url": e.socle.genius_url,
                "track_id": e.socle.id,
            }
        ]
        track._relationships_pending = True
    genius = page_propre_a_la_version(e.genius, e.socle)
    if genius:
        track.genius_id = genius.get("id")
        track.genius_url = genius.get("url")
    obs = []
    if p.duration:
        obs.append(Observation("duration", p.duration, "deezer"))
    if track.release_date:
        obs.append(Observation("release_date", track.release_date.strftime("%Y-%m-%d"), "deezer"))
    if p.isrc:
        obs.append(Observation("isrc", p.isrc, "deezer"))
    track.observations = obs
    return track


def _renseigner_fiche(dm, e: Ecart, track: Track) -> list[str]:
    """Ce que la piste Deezer apporte à la fiche qu'elle désigne (lot 2).

    Le lien dit « même enregistrement » ; refuser sa durée ou son id serait
    deux vérités pour un même fait. Les identités se REMPLISSENT sans jamais
    remplacer (`fill_track_identities`) ; la durée est DÉCLARÉE en observation
    `deezer` et la colonne arbitrée (`record_discography_observations`) — la
    voie des 40 % de fiches sans durée, que la recherche par morceau ne sert
    plus. L'ISRC n'est observé que s'il ne CONTREDIT pas la fiche : une
    observation divergente remplacerait la colonne d'identité à l'arbitrage.
    Pas de `release_date` : la date d'une parution est celle de l'ÉDITION (un
    best-of 2020 pour un titre de 2005). Rend ce qui a été écrit (compte rendu)
    et met l'objet en phase.
    """
    p = e.piste
    apports: list[str] = []
    edition = _edition_de_diffusion(p)
    if edition:
        # Une édition de diffusion (radio edit…) apporte SES données, pas celles
        # de l'original : durée coupée, ISRC propre. Notées sur l'édition,
        # jamais versées sur la fiche (elles y gagneraient l'arbitrage).
        from src.utils.editions import rattacher

        rattacher(
            dm,
            track,
            p.title,
            "deezer",
            deezer_id=p.id,
            isrc=p.isrc or None,
            duration=p.duration or None,
        )
        return [f"édition « {edition} »"]
    deja = (track.durations_observees or {}).get("deezer")
    if track.deezer_id and int(track.deezer_id) != int(p.id) and deja:
        # Une AUTRE page Deezer du même enregistrement (single et album d'A2H
        # « Pourquoi » : même ISRC, 232 s et 226 s). Les deux sont gardées : la
        # seconde est notée en édition avec SA durée — versée en `deezer`, elle
        # remplaçait celle de la piste liée (la dernière lue gagnait), et sa
        # durée explique un témoin qui la porte (`vote_durees`, 2026-10-14).
        from src.utils.editions import rattacher

        disque = getattr(getattr(e, "album", None), "title", None)
        rattacher(
            dm,
            track,
            p.title,
            "deezer",
            label=disque,
            deezer_id=p.id,
            isrc=p.isrc or None,
            duration=p.duration or None,
        )
        return [f"autre édition Deezer « {disque or p.title} »"]
    isrc_compatible = (
        bool(p.isrc)
        and (not track.isrc or str(track.isrc).strip().upper() == p.isrc.strip().upper())
        and p.isrc.strip().upper() not in isrcs_refuses(track)
    )
    ecrites = dm.fill_track_identities(
        track.id,
        deezer_id=p.id,
        deezer_url=p.link,
        isrc=p.isrc if isrc_compatible else None,
        explicit_lyrics=p.explicit,
    )
    if ecrites.get("explicit_lyrics"):
        # La piste liée le porte ; seul le provider le posait, et seulement sur
        # son propre hit — parfois une autre édition (2026-09-28).
        track.lyrics.explicit = bool(p.explicit)
    if ecrites.get("deezer_id"):
        track.deezer_id = p.id
        apports.append("id Deezer")
    if ecrites.get("deezer_url"):
        track.deezer_url = p.link
    if ecrites.get("isrc"):
        track.isrc = p.isrc
        apports.append("ISRC")
    observations = []
    if p.duration:
        observations.append(Observation("duration", p.duration, "deezer"))
    if isrc_compatible:
        observations.append(Observation("isrc", p.isrc, "deezer"))
    if observations:
        valeurs = dm.record_discography_observations(track.id, observations)
        if "duration" in valeurs:
            if track.duration != valeurs["duration"]:
                apports.append(f"durée {valeurs['duration']} s")
            track.duration = valeurs["duration"]
            track.duration_source = "deezer" if valeurs["duration"] == p.duration else None
        if "isrc" in valeurs:
            track.isrc = valeurs["isrc"]
    return apports


def _lier_parution(dm, artist, e: Ecart, track: Track) -> bool:
    """Enregistre l'apparition Deezer sans modifier `tracks.album`, puis
    renseigne la fiche (`_renseigner_fiche`).

    La création d'une fiche neuve pose encore son album de référence dans
    `_ligne`; rattacher une fiche existante ne le fait jamais. C'est le garde
    qui empêche une compilation de voler l'album original au prochain run.

    R3 (2026-10-27) : une page Deezer déjà portée par une AUTRE fiche de
    l'artiste (ID principal ou édition) n'est jamais rattachée — la règle du
    panneau (2026-10-26) avait donné à « La Gamberge - Live 2006 » (#8199) les
    deux pages de « La Gamberge (Live 2006; Version EP) » (#12092). Rend False.
    Une fiche qui porte DÉJÀ la page se relie toujours : une page posée à tort
    sur une seconde fiche ne bloque pas sa vraie propriétaire (l'audit
    `isrc_edition_autre_fiche` montre la seconde).
    """
    porteuses = dm.fiches_portant_page_deezer(artist.id, e.piste.id)
    autres = porteuses - {track.id}
    if autres and track.id not in porteuses:
        logger.info(
            "« %s » : page Deezer %s déjà portée par la fiche #%s — pas rattachée",
            track.title,
            e.piste.id,
            ", #".join(str(t) for t in sorted(autres)),
        )
        return False
    scope = (
        "own"
        if artist.deezer_id is not None and e.album.artist_id == artist.deezer_id
        else "appearance"
    )
    if artist.deezer_id is None and names_match_as_words(e.album.artist_name, artist.name):
        scope = "own"
    dm.record_release_observations(
        track.id,
        [
            ReleaseObservation(
                title=e.album.title,
                credited_artist_name=e.album.artist_name or None,
                release_date=_date(e.album.release_date),
                record_type=e.album.record_type,
                scope=scope,
                source="deezer",
                external_release_id=e.album.id,
                external_track_id=e.piste.id,
                disc_number=e.piste.disk,
                track_number=e.piste.position,
                confidence=e.matched_by or "identified",
                upc=e.album.upc,
                nb_pistes=e.album.nb_tracks,
            )
        ],
    )
    e.apports = _renseigner_fiche(dm, e, track)
    return True


def _rang_de_liaison(e: Ecart, artist) -> tuple:
    """Ordre d'écriture des liens d'une même fiche : la parution qui EST son
    album repère d'abord, puis les siennes, puis les apparitions — c'est le
    premier lien qui renseigne `deezer_id`, il doit être celui du disque que la
    fiche revendique déjà."""
    track = e.existing_track
    repere = bool(track and track.album and cle_album(e.album.title) == cle_album(track.album))
    a_nous = artist.deezer_id is not None and e.album.artist_id == artist.deezer_id
    return (0 if repere else 1, 0 if a_nous else 1, e.album.id)


def rattacher_liens_confirmes(dm, artist, bilan: BilanEcarts, *, should_stop=lambda: False) -> int:
    """Écrit les rattachements d'identité forte, sans passer par une case GUI.

    Ces lignes ne sont pas des créations de morceaux : Deezer a seulement vu
    le même enregistrement sur une autre parution. Après succès elles sortent
    du bilan utilisateur ; un échec reste visible afin de ne jamais disparaître
    silencieusement.
    """
    restants: list[Ecart] = []
    rattaches = 0
    liens = [e for e in bilan.ecarts if e.nature == "link" and e.existing_track is not None]
    ordre = {
        id(e): i for i, e in enumerate(sorted(liens, key=lambda e: _rang_de_liaison(e, artist)))
    }
    for ecart in sorted(bilan.ecarts, key=lambda e: ordre.get(id(e), -1)):
        if should_stop():
            restants.append(ecart)
            continue
        if ecart.nature != "link" or ecart.existing_track is None:
            restants.append(ecart)
            continue
        try:
            if _lier_parution(dm, artist, ecart, ecart.existing_track):
                rattaches += 1
                continue
        except Exception:  # noqa: BLE001
            logger.exception("Rattachement Deezer automatique échoué : %s", ecart.titre)
        restants.append(ecart)
    bilan.ecarts = restants
    bilan.rattachements_auto += rattaches
    return rattaches


def delier(dm, artist, e: Ecart, *, oublier_la_duree: bool = True) -> str:
    """Défait un lien de parution jugé faux (❓ `link_review` coché).

    Le lien part ; si l'id Deezer de la fiche est celui de cette piste, il
    part avec tout ce qu'il a écrit (`clear_track_deezer_id` : observations
    deezer, colonnes ré-arbitrées). L'album REPÈRE n'est jamais réécrit ici
    (`needs_replacement`) : c'est un geste humain, dans la vue Albums.
    """
    track = e.existing_track
    release_id = dm.get_release_id_for_deezer_album(artist.id, e.album.id)
    if release_id is None:
        return f"« {e.titre} » : parution « {e.album.title} » introuvable — rien"
    statut = dm.unlink_track_from_release(release_id, track.id)
    if statut == "needs_replacement":
        return (
            f"« {e.titre} » : « {e.album.title} » est son album repère — "
            "à traiter dans la vue Albums (choisir un autre repère)"
        )
    if statut != "removed":
        return f"« {e.titre} » : lien avec « {e.album.title} » déjà absent"
    memoriser_deezer_refuse(track, e.piste.id)
    compte = f"« {e.titre} » délié de « {e.album.title} »"
    if track.deezer_id is not None and int(track.deezer_id) == int(e.piste.id):
        rapport = dm.clear_track_deezer_id(track.id, e.piste.id)
        track.deezer_id = None
        compte += (
            f" — id Deezer {e.piste.id} retiré, "
            f"{len(rapport['observations_retirees'])} observation(s) deezer purgée(s)"
        )
    elif (
        oublier_la_duree
        and e.piste.duration
        and dm.forget_discography_observation(track.id, "duration", "deezer", e.piste.duration)
    ):
        # La fiche garde SON id Deezer, mais la durée écrite par ce lien (au
        # titre seul, `_renseigner_fiche`) gagnait l'arbitrage — c'est elle que
        # la revue contestait. Elle part avec le lien. Un lien noté en ÉDITION
        # n'a écrit aucune durée : `oublier_la_duree=False`, sinon celle de la
        # page de la fiche partirait à sa place (même valeur, King and I).
        compte += f" — durée Deezer {e.piste.duration} s retirée"
    return compte


def retirer_editions_de_la_page(dm, track_id: int, deezer_id: int) -> list[str]:
    """Retire les éditions de la fiche notées pour cette page Deezer — quand
    son rattachement est défait, la page n'est pas plus une édition de la
    fiche que sa parution. Rend les libellés retirés."""
    return [
        e["label"]
        for e in dm.get_track_editions(track_id)
        if e.get("deezer_id") is not None
        and int(e["deezer_id"]) == int(deezer_id)
        and dm.retirer_edition(track_id, e["label"])
    ]


#: Drapeau « contributeurs à relire » (`source_track_failures`) : fiche créée sans
#: réponse de `/track/{id}`, ses invités restent à lire (décision utilisateur 2026-11-06).
SOURCE_CONTRIBUTEURS = "deezer_contributeurs"


@etape_de_flux("Création des écarts Deezer")
def creer_lignes(
    dm, artist, ecarts: list[Ecart], *, lire_piste=None, heriter=None, should_stop=lambda: False
) -> list[str]:
    """Crée les lignes des écarts fournis (déjà VALIDÉS). Rend une ligne de
    compte rendu par écart, plus une par interprète en base qui reçoit sa ligne
    (`creer_une_ligne` pour un seul écart). `lire_piste(id) -> dict|None` (fiche `/track/{id}`,
    pour les contributeurs) est injectable ; `heriter(version, socle)` l'est
    aussi (défaut : `version_heritage.heriter` — paroles/écriture/production
    du socle selon la famille de la version).
    """
    comptes: list[str] = []
    albums_poses: set[int] = set()
    base: list[Track] | None = None
    for e in ecarts:
        # Le stop est testé ENTRE deux unités seulement : une fiche déjà en
        # écriture reste atomique, la suivante ne démarre pas à la fermeture.
        if should_stop():
            logger.info("⏹️ Création Deezer interrompue à la demande")
            break
        if e.nature == "link_review":
            comptes.append(delier(dm, artist, e))
            continue
        if e.existing_track is not None:
            if _lier_parution(dm, artist, e, e.existing_track):
                comptes.append(
                    f"« {e.titre} » rattaché à « {e.album.title} » ({e.matched_by})"
                    + (f" — {', '.join(e.apports)}" if e.apports else "")
                )
            else:
                comptes.append(f"« {e.titre} » : rattachement impossible")
            continue
        if base is None:
            base = dm.get_artist_tracks(artist.id)
        connue, preuve = _deja_en_base(e, base)
        if preuve in ("deezer_id", "isrc"):
            e.existing_track, e.matched_by = connue, preuve
            if _lier_parution(dm, artist, e, connue):
                comptes.append(
                    f"« {e.titre} » déjà en base (« {connue.title} », {preuve}) — "
                    f"rattaché à « {e.album.title} », rien créé"
                )
            else:
                comptes.append(f"« {e.titre} » déjà en base (« {connue.title} ») — rien créé")
            logger.info(comptes[-1])
            continue
        if preuve == "isrc_autre_titre":
            comptes.append(
                f"« {e.titre} » : son ISRC est déjà porté par « {connue.title} » — rien créé, "
                "à vérifier"
            )
            logger.warning(comptes[-1])
            continue
        if preuve == "title":
            comptes.append(f"« {e.titre} » existe déjà (« {connue.title} ») {SANS_EFFET}")
            continue
        contributeurs = e.piste.contributors
        a_relire = False
        if not contributeurs:
            detail = lire_piste(e.piste.id) if lire_piste is not None else None
            a_relire = detail is None and e.album.nb_tracks != 1
            contributeurs = [
                (int(c["id"]), c.get("name") or "")
                for c in (detail or {}).get("contributors") or []
                if c.get("id")
            ]
        if e.socle is None and porte_une_version(e.titre):
            # Le classement n'a pas vu l'original (autre titre : « 06h16 - … ») ;
            # le juge de l'héritage le trouve, la fiche naît reliée (2026-11-25).
            e.socle = version_heritage.socle_parmi(e.titre, base)
        track = _ligne(artist, e, contributeurs)
        if not track.genius_id and any(t.title == track.title for t in base):
            # Sans page Genius, la clé d'une fiche est (artiste, titre) : sous le
            # même titre, `save_track` écrirait SUR l'autre enregistrement
            # (l'« Outro » de *Pacman* sur celle de *Balafrés*, Paco, 2026-12-21).
            titre = titre_au_nom_du_disque(track.title, e.album.title)
            if any(t.title == titre for t in base):
                comptes.append(
                    f"« {track.title} » : une autre fiche du disque a ce titre — rien créé"
                )
                continue
            track.title = titre
        if e.socle is not None:
            # Le modèle se choisit par le juge de l'héritage et de son audit
            # (`socle_de_version`) : l'instrumental d'un remix hérite du REMIX,
            # pas de l'original que l'écart désigne (règle C, 2026-11-19 : 5
            # instrumentaux de NTM et IAM recevaient les crédits d'une autre fiche).
            modele = version_heritage.socle_de_version(track, base) or e.socle
            (heriter or version_heritage.heriter)(track, modele)
        dm.save_track(track)
        dm.record_pending(track)
        if a_relire:
            noter_relecture(dm, [(track.id, artist.id)], "contributeurs de la piste non lus")
        base.append(track)  # deux écarts de la même piste ne la créent pas deux fois
        if track.observations:
            dm.upsert_observations(track.id, track.observations)
        if e.nature != "apparition" and e.album.id not in albums_poses:
            dm.set_album_record_type(
                artist.id, e.album.title, e.album.record_type, deezer_album_id=e.album.id
            )
            albums_poses.add(e.album.id)
        # La version était une variante Kworb du socle : la fiche reprend ses
        # streams, le socle garde l'indication pointée vers elle (e29).
        if e.kworb_spotify_id and e.socle is not None:
            entree = next(
                (
                    x
                    for x in (e.socle.spotify_id_entries or [])
                    if x.spotify_id == e.kworb_spotify_id
                ),
                None,
            )
            if entree is not None:
                dm.record_variant_streams(
                    e.socle.id,
                    entree.spotify_id,
                    entree.streams or 0,
                    entree.daily_streams,
                    entree.streams_at,
                    label=entree.label,
                    variant_track_id=track.id,
                )
                if entree.streams:
                    dm.record_spotify_streams(
                        track.id,
                        entree.streams,
                        "kworb",
                        updated_at=entree.streams_at,
                        daily_streams=entree.daily_streams,
                    )
                # Une fiche recréée garde les refus de sa désignation.
                if entree.spotify_id not in ids_refuses(track):
                    dm.update_track_spotify_id(track.id, entree.spotify_id)
        comptes.append(
            f"« {track.title} » créé ({LIBELLES[e.nature]}"
            + (", page Genius accrochée" if e.genius else "")
            + ")"
        )
        logger.info(comptes[-1])
        # Un autre artiste de la base y chante : il reçoit sa ligne (CORRECTIFS 1.17).
        from src.services.lignes_tiers import donner_aux_interpretes

        comptes += donner_aux_interpretes(dm, track, artist)
    return comptes


def noter_relecture(dm, fiches, detail: str, *, issue=None) -> None:
    """Pose (ou solde, `issue=IssueKind.OK`) le drapeau « contributeurs à relire »
    sur `fiches` = `[(track_id, artist_id)]` : un échec suivi, que `cli echecs` montre
    et que `relire_contributeurs` retente au prochain passage de l'étape identité."""
    from src.observability.issues import IssueKind
    from src.observability.repository import SourceUsageRepository
    from src.observability.source_usage import Verdict

    SourceUsageRepository(dm.engine).suivre_morceaux(
        [
            Verdict(
                source_key=SOURCE_CONTRIBUTEURS,
                issue=issue or IssueKind.UNREACHABLE,
                flow="identite",
                artist_id=artist_id,
                track_id=track_id,
                detail=detail,
            )
            for track_id, artist_id in fiches
        ]
    )


def feats_manquants(track: Track, artist, detail: dict) -> list[Credit]:
    """PUR. Les contributeurs de la piste (`/track/{id}`) qui ne sont ni l'artiste, ni
    l'interprète principal, ni un feat déjà porté par la fiche."""
    connus = {normalize_name(c.name) for c in track.credits if c.role == CreditRole.FEATURED}
    nouveaux: list[Credit] = []
    for c in detail.get("contributors") or []:
        nom = c.get("name") or ""
        cle = normalize_name(nom)
        if (
            cle in connus
            or not nom_de_contributeur_plausible(nom)
            or names_match_as_words(nom, artist.name)
            or (track.primary_artist_name and names_match_as_words(nom, track.primary_artist_name))
        ):
            continue
        connus.add(cle)
        nouveaux.append(Credit(name=nom, role=CreditRole.FEATURED, source="deezer"))
    return nouveaux


def relire_contributeurs(dm, artist, lire_piste=None) -> list[str]:
    """Relit `/track/{id}` des fiches de l'artiste au drapeau levé : les invités de la
    piste rejoignent la fiche, et ceux qui sont en base reçoivent leur ligne. Toujours
    sans réponse, le drapeau reste. Rend un compte rendu par fiche complétée."""
    from src.observability.issues import IssueKind
    from src.observability.repository import SourceUsageRepository
    from src.services.lignes_tiers import donner_aux_interpretes
    from src.utils.deezer_identity import lire_piste_http

    a_relire = {
        r["track_id"]
        for r in SourceUsageRepository(dm.engine).echecs_suivis(sources=[SOURCE_CONTRIBUTEURS])
    }
    if not a_relire:
        return []
    lire = lire_piste or lire_piste_http
    comptes: list[str] = []
    for track in dm.get_artist_tracks(artist.id):
        if track.id not in a_relire:
            continue
        detail = lire(int(track.deezer_id)) if track.deezer_id else {}
        if detail is None:
            noter_relecture(dm, [(track.id, artist.id)], "contributeurs de la piste non lus")
            continue
        nouveaux = feats_manquants(track, artist, detail)
        if nouveaux:
            track.credits = [*track.credits, *nouveaux]
            dm.save_track(track)
            comptes.append(
                f"« {track.title} » : invités relus — {', '.join(c.name for c in nouveaux)}"
            )
            logger.info(comptes[-1])
            comptes += donner_aux_interpretes(dm, track, artist)
        noter_relecture(dm, [(track.id, artist.id)], "", issue=IssueKind.OK)
    return comptes


def creer_une_ligne(dm, artist, ecart: Ecart, *, lire_piste=None) -> str:
    """`creer_lignes` pour UN écart, son compte rendu en une chaîne : un écart
    peut en rendre plusieurs, quand un interprète en base reçoit sa ligne
    (2026-11-06 : `(compte,) = creer_lignes(…)` faisait tomber le correcteur)."""
    return " ; ".join(creer_lignes(dm, artist, [ecart], lire_piste=lire_piste)) or "rien"


# ── Rendu ─────────────────────────────────────────────────────────────────────


def resume(bilan: BilanEcarts, artist_name: str = "") -> str:
    c = bilan.compteurs()
    lignes = [
        f"Deezer — {artist_name or bilan.artiste} (id {bilan.deezer_id}) : "
        f"{bilan.albums_lus} disques lus, "
        f"{bilan.pistes_lues} pistes, {len(bilan.ecarts)} écart(s) dont {len(bilan.coches())} coché(s)"
    ]
    if not bilan.complete:
        lignes.append(f"⚠️ INCOMPLET : {bilan.motif}")
    if bilan.rattachements_auto:
        lignes.append(
            f"   🔗 {bilan.rattachements_auto} rattachement(s) automatique(s) à une parution"
        )
    for nature in NATURES:
        if c.get(nature):
            lignes.append(f"   {GLYPHES[nature]} {c[nature]} {LIBELLES[nature]}")
    par_album: dict[int, list[Ecart]] = {}
    for e in bilan.ecarts:
        par_album.setdefault(e.album.id, []).append(e)
    for ecarts in par_album.values():
        a = ecarts[0].album
        lignes.append(
            f"\n{a.record_type or '?':7} « {a.title} » — {a.artist_name}"
            + (f" ({a.release_date})" if a.release_date else "")
        )
        for e in ecarts:
            lignes.append(
                f"   [{'x' if e.coche else ' '}] {GLYPHES[e.nature]} {e.titre}"
                + (f"  · {' · '.join(e.motifs)}" if e.motifs else "")
            )
    if bilan.editions_jumelles:
        lignes.append(
            "\nÉditions jumelles (toutes les pistes connues) : "
            + ", ".join(bilan.editions_jumelles)
        )
    if bilan.erreurs:
        lignes.append("\nErreurs : " + " ; ".join(bilan.erreurs))
    return "\n".join(lignes)


def ecart_vers_dict(e: Ecart) -> dict:
    """Un écart SÉRIALISABLE (signalement du panneau) — les fiches par leur id,
    le disque sans sa liste de pistes (inutile pour agir sur UNE piste)."""
    from dataclasses import asdict

    album = asdict(e.album)
    album.pop("pistes", None)
    return {
        "nature": e.nature,
        "album": album,
        "piste": asdict(e.piste),
        "socle_id": e.socle.id if e.socle is not None else None,
        "existing_track_id": e.existing_track.id if e.existing_track is not None else None,
        "motifs": list(e.motifs),
        "genius": e.genius,
        "kworb_spotify_id": e.kworb_spotify_id,
        "matched_by": e.matched_by,
        "apports": list(e.apports),
        "disque_etranger": e.disque_etranger,
    }


def ecart_depuis(d: dict, tracks: dict) -> Ecart:
    """L'écart reconstruit (`tracks` : `{id: Track}` de la discographie)."""

    def _paires(x):
        return [tuple(c) for c in x or []]

    album = AlbumDeezer(**{**d["album"], "contributors": _paires(d["album"].get("contributors"))})
    piste = PisteDeezer(**{**d["piste"], "contributors": _paires(d["piste"].get("contributors"))})
    return Ecart(
        nature=d["nature"],
        album=album,
        piste=piste,
        socle=tracks.get(d.get("socle_id")),
        coche=True,
        motifs=list(d.get("motifs") or []),
        genius=d.get("genius"),
        kworb_spotify_id=d.get("kworb_spotify_id"),
        existing_track=tracks.get(d.get("existing_track_id")),
        matched_by=d.get("matched_by"),
        apports=list(d.get("apports") or []),
        disque_etranger=bool(d.get("disque_etranger")),
    )


#: Natures qui attendent une décision (les 🔗 prouvés sont écrits sans elle).
NATURES_A_TRANCHER = tuple(n for n in NATURES if n != "link")


def enregistrer_signalements(data_manager, artist, bilan, *, traites=()) -> int:
    """Les écarts d'une détection RÉUSSIE deviennent des signalements du panneau
    « À trancher » (2026-09-27), un détecteur par nature. `traites` : les écarts
    que l'utilisateur vient d'appliquer, retirés. Rend le nombre écrit."""
    from src.services.panneau.detecteurs.signalements import cas_de_run

    if bilan is None or bilan.ambigu or not bilan.complete:
        return 0
    deja = {id(e) for e in traites}
    total = 0
    for nature in NATURES_A_TRANCHER:
        cas = []
        for e in bilan.ecarts:
            if e.nature != nature or id(e) in deja:
                continue
            # « disque » : le titre de l'ALBUM se lisait comme celui d'un autre
            # morceau (A2H « Pourquoi » — « Les hommes pleurent en hiver
            # (Winter Tape) », 2026-10-12).
            motif = f"{LIBELLES[nature]} — disque « {e.album.title} »"
            if e.motifs:
                motif += " (" + ", ".join(e.motifs) + ")"
            cas.append(
                cas_de_run(
                    f"deezer_{nature}",
                    e.existing_track,
                    e.titre,
                    motif,
                    {
                        "piste_deezer": e.piste.id,
                        "album_deezer": e.album.id,
                        # De quoi RECONSTRUIRE l'écart au moment d'agir, depuis
                        # le panneau (`ecart_depuis`) — clé stable : la piste.
                        "ecart": ecart_vers_dict(e),
                        "empreinte": f"{nature}:{e.piste.id}",
                    },
                )
            )
        total += data_manager.remplacer_signalements(artist.id, f"deezer_{nature}", cas)
    return total
