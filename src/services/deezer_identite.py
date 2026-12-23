"""Quel artiste Deezer est le nôtre ? — l'oracle d'identité (2026-09-21).

`GET /search/artist?q=Isha` rend d'abord un homonyme à 5 fans (259696952) ;
le nôtre, « ISHA » (1236609, 44 albums, 84 k fans), vient après. « A2H » rend
un artiste UK. Prendre le premier hit — ce que fait `DeezerAPI.search_artist`,
et donc la photo de profil de `media_enricher` — désigne quelqu'un d'autre, et
un mauvais identifiant ne se voit pas : il rend un catalogue parfaitement formé.

Même règle que MusicBrainz et les canaux YTMusic (CLAUDE.md, 2026-09-08) :
candidats au nom EXACT normalisé, départage par recouvrement avec la base,
pluralité NETTE, refus de conclure sur une égalité. Trois votes, du plus sûr au
plus faible :

  ① les `albums.deezer_album_id` déjà en base (posés par le typage d'album)
    que le candidat a dans sa discographie ;
  ② les titres d'albums normalisés en commun ;
  ③ les morceaux qui ont un `tracks.deezer_id` et dont la fiche Deezer
    crédite le candidat, en artiste principal ou parmi ses CONTRIBUTEURS
    (2026-12-19 : Suikon Blaz AD, invité sur la plupart de ses fiches, n'en
    était le principal sur aucune). Un candidat SEUL qui n'a que ce vote doit
    être crédité par la majorité des pistes lues : un homonyme peut l'être sur
    une piste (deux autres « Paco » contributeurs de nos fiches).

Le verdict est mémorisé dans `artists.deezer_id` (e30) ; une ambiguïté n'écrit
rien et remonte `ArtisteDeezerAmbigu` avec les candidats, pour que la CLI
(`--deezer-id`) ou la fenêtre laisse l'humain trancher. Module sans GUI.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from src.utils.logger import get_logger
from src.utils.title_matching import cle_album, normalize_name

logger = get_logger(__name__)

#: Nombre maximal de fiches `/track/{id}` lues pour le vote ③.
_MAX_PISTES_VOTE = 10


@dataclass
class CandidatDeezer:
    id: int
    name: str
    nb_album: int = 0
    nb_fan: int = 0
    #: Titres d'albums (normalisés) de la discographie Deezer du candidat.
    albums: set[str] = field(default_factory=set)
    album_ids: set[int] = field(default_factory=set)
    #: Votes : ids d'albums communs ×3 (le signal le plus sûr), titres communs,
    #: morceaux dont la fiche Deezer le crédite.
    recouvrement: int = 0
    #: Le vote ③ seul : pistes qui le créditent, sur combien de lues.
    pistes: int = 0
    pistes_lues: int = 0
    detail: str = ""


class ArtisteDeezerAmbigu(Exception):
    """Aucun candidat sûr : `candidats` = les homonymes exacts, avec leur score."""

    def __init__(self, nom: str, candidats: list[CandidatDeezer]):
        super().__init__(f"Artiste Deezer ambigu : {nom!r}")
        self.nom = nom
        self.candidats = candidats


class ArtistePasSurDeezer(ArtisteDeezerAmbigu):
    """Tous les profils au nom exact ont été refusés à la main (refus
    `profil_deezer`) : l'artiste n'est pas sur Deezer, ce n'est plus une
    ambiguïté à trancher. Sous-classe d'`ArtisteDeezerAmbigu` (sans candidat)
    pour qui ne connaît que celle-ci (fenêtre des écarts Deezer)."""

    def __init__(self, nom: str, refuses: set[int]):
        super().__init__(nom, [])
        self.refuses = set(refuses)


def sans_profils_refuses(
    nom: str, candidats: list[CandidatDeezer], refuses: set[int]
) -> list[CandidatDeezer]:
    """PUR. Les candidats moins les profils refusés ; lève `ArtistePasSurDeezer`
    quand il n'en reste aucun ET qu'un refus en a écarté (sans refus, une liste
    vide reste une ambiguïté : rien ne dit que l'artiste n'y est pas)."""
    restants = [c for c in candidats if c.id not in refuses]
    if not restants and refuses:
        raise ArtistePasSurDeezer(nom, refuses)
    return restants


def candidats_exacts(nom: str, hits: list[dict]) -> list[CandidatDeezer]:
    """Les hits dont le nom normalisé est EXACTEMENT le nôtre — jamais par mots
    entiers (« Swing » ⊂ « Swing Out Sister »)."""
    cible = normalize_name(nom)
    out = []
    for h in hits or []:
        if h.get("id") and h.get("name") and normalize_name(h["name"]) == cible:
            out.append(
                CandidatDeezer(
                    id=int(h["id"]),
                    name=h["name"],
                    nb_album=int(h.get("nb_album") or 0),
                    nb_fan=int(h.get("nb_fan") or 0),
                )
            )
    return out


def compter_recouvrement(
    candidat: CandidatDeezer,
    albums_base: set[str],
    album_ids_base: set[int],
    artistes_des_pistes: list[set[int]],
) -> CandidatDeezer:
    """Pose `recouvrement` et `detail` sur le candidat (fonction pure sur ses champs).

    `artistes_des_pistes` : pour chaque piste lue, les ID qu'elle crédite
    (principal et contributeurs)."""
    ids = len(candidat.album_ids & album_ids_base)
    titres = len(candidat.albums & albums_base)
    pistes = sum(1 for a in artistes_des_pistes if candidat.id in a)
    candidat.recouvrement = 3 * ids + titres + pistes
    candidat.pistes, candidat.pistes_lues = pistes, len(artistes_des_pistes)
    candidat.detail = (
        f"{ids} id(s) d'album, {titres} titre(s) d'album, "
        f"{pistes} piste(s) sur {len(artistes_des_pistes)}"
    )
    return candidat


def preuve_suffisante_seul(candidat: CandidatDeezer) -> bool:
    """Un candidat SEUL au nom exact, la base ayant de quoi comparer : il lui
    faut un disque en commun, ou être crédité par la MAJORITÉ des pistes lues
    (une seule piste d'un homonyme ne prouve rien)."""
    if candidat.recouvrement > candidat.pistes:
        return True
    return candidat.pistes > 0 and 2 * candidat.pistes > candidat.pistes_lues


def departager(candidats: list[CandidatDeezer]) -> CandidatDeezer | None:
    """Un seul candidat exact ⇒ accepté ; sinon recouvrement non nul ET pluralité
    NETTE ; une égalité en tête ne se tranche pas (l'ordre y serait arbitraire)."""
    if not candidats:
        return None
    if len(candidats) == 1:
        return candidats[0]
    classes = sorted(candidats, key=lambda c: -c.recouvrement)
    if classes[0].recouvrement == 0 or classes[0].recouvrement == classes[1].recouvrement:
        return None
    return classes[0]


async def resoudre_async(client, http, dm, artist, *, force_id: int | None = None) -> int:
    """L'identifiant Deezer de l'artiste — mémorisé, forcé, ou tranché par l'oracle.

    N'écrit JAMAIS sur une ambiguïté : `ArtisteDeezerAmbigu` remonte les
    candidats. Une PANNE lève `SansReponse` : elle passait pour « pas sur
    Deezer » ou pour une ambiguïté (2026-12-22). `client` = `DeezerAPI`, `http` = la session async partagée
    (`runtime.data_enricher.http`, propriétaire = l'enricher).
    """
    if force_id:
        fiche = await client.get_artist_async(http, int(force_id))
        if not fiche:
            raise ArtisteDeezerAmbigu(artist.name, [])
        dm.update_artist_deezer_id(artist.id, int(force_id))
        artist.deezer_id = int(force_id)
        return int(force_id)
    from src.utils.corrections_fiches import profils_deezer_refuses

    refuses = profils_deezer_refuses(artist.name)
    if artist.deezer_id and int(artist.deezer_id) in refuses:
        # Profil mémorisé puis refusé (profil vide de Delusional Thomas) : il
        # s'efface, l'oracle rejuge les AUTRES candidats.
        dm.update_artist_deezer_id(artist.id, None)
        artist.deezer_id = None
    if artist.deezer_id:
        return int(artist.deezer_id)

    hits = await client.search_artists_async(http, artist.name)
    candidats = sans_profils_refuses(artist.name, candidats_exacts(artist.name, hits), refuses)
    if not candidats:
        raise ArtisteDeezerAmbigu(artist.name, [])

    albums_base = {
        cle_album(a.get("title")) for a in dm.get_albums_for_artist(artist.id) if a.get("title")
    }
    album_ids_base = {
        int(a["deezer_album_id"])
        for a in dm.get_albums_for_artist(artist.id)
        if a.get("deezer_album_id")
    }
    tracks = dm.get_artist_tracks(artist.id)
    for t in tracks:
        if t.album:
            albums_base.add(cle_album(t.album))
    artistes_des_pistes: list[set[int]] = []
    # Un candidat SEUL se juge aussi dès que la base a de quoi comparer : seul
    # au nom exact ne prouve rien (The Graduates, 392414 : un groupe pop-rock,
    # 47 fiches d'homonyme créées le 2026-11-13). Une base sans album ni
    # morceau n'a rien à opposer : le seul candidat reste accepté.
    a_comparer = bool(albums_base or album_ids_base or any(t.deezer_id for t in tracks))
    if len(candidats) > 1 or a_comparer:
        for t in [t for t in tracks if t.deezer_id][:_MAX_PISTES_VOTE]:
            fiche = await client.get_track_async(http, int(t.deezer_id), exiger=True)
            if not fiche:
                continue
            credites = {int(c["id"]) for c in fiche.get("contributors") or [] if c.get("id")}
            aid = (fiche.get("artist") or {}).get("id")
            if aid:
                credites.add(int(aid))
            artistes_des_pistes.append(credites)
        for c in candidats:
            for al in await client.get_artist_albums_async(http, c.id):
                if al.get("id"):
                    c.album_ids.add(int(al["id"]))
                if al.get("title"):
                    c.albums.add(cle_album(al["title"]))
            compter_recouvrement(c, albums_base, album_ids_base, artistes_des_pistes)

    elu = departager(candidats)
    if elu is not None and a_comparer and len(candidats) == 1 and not preuve_suffisante_seul(elu):
        elu = None  # seul au nom, sans preuve suffisante dans la base : l'humain
    if elu is None:
        logger.warning(
            f"Deezer : « {artist.name} » ambigu — "
            + " | ".join(f"{c.id} {c.name} ({c.detail})" for c in candidats)
        )
        raise ArtisteDeezerAmbigu(artist.name, candidats)
    dm.update_artist_deezer_id(artist.id, elu.id)
    artist.deezer_id = elu.id
    logger.info(f"Deezer : « {artist.name} » = {elu.id} ({elu.name}, {elu.detail or 'seul'})")
    return elu.id
