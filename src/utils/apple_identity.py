"""Identité d'un `apple_music_id` — le contrôle, PUR (lot B6, 2026-09-29).

Genius porte un `apple_music_id` sur ses fiches, et il n'est pas plus sûr que
ses liens Spotify : mesuré sur 40 fiches, « Heartless » de Kid Cudi désignait
la reprise de Kris Allen, « Gold Digger » de Kanye un titre de Beau Monga.
Genius le DÉCLARE (observation `apple_music_id_propose`, champ déclaré jamais
arbitré), l'étape Identité le fait passer ici avec la fiche iTunes, et seul un
identifiant qui concorde rejoint `tracks.apple_music_id`.

Mêmes règles que le gate Deezer (`deezer_identity.hit_concorde`) :
1. **artiste** — un des noms de la fiche (artiste, interprète principal d'un
   feat, invités) par MOTS ENTIERS dans l'artiste iTunes OU dans son titre
   (« Première Catégorie (Featuring Calbo Et Booba) » est crédité à Lino) ;
2. **titre** — obligatoire, `titres_equivalents` après retrait des mentions
   d'invités (iTunes les met dans le titre) ;
3. **durée** — ne sert qu'à CONTREDIRE, quand la fiche en a une ;
4. **disque** — un titre générique (« Intro ») n'est la fiche que sur SON
   disque, ou à ± 2 s d'une durée qui ne vient pas d'Apple.
"""

from __future__ import annotations

import re

from src.utils.duree_youtube import segment_de_dj_mix
from src.utils.spotify_identity import remixeur_etranger_a_la_fiche
from src.utils.title_matching import contains_as_words, names_match_as_words, normalize_name
from src.utils.version_descriptors import (
    meme_disque,
    meme_disque_a_la_graphie_pres,
    titre_generique,
    titres_equivalents,
)

#: Champ d'observation de l'identifiant PROPOSÉ par Genius (déclaré, jamais arbitré).
CHAMP_APPLE_PROPOSE = "apple_music_id_propose"
#: Source de durée d'un identifiant vérifié.
SOURCE_APPLE = "apple_music"
#: Écart de durée au-delà duquel ce n'est pas le même enregistrement.
TOLERANCE_DUREE = 5
#: Écart de durée qui prouve un titre générique servi sur un autre disque.
TOLERANCE_GENERIQUE = 2

_INVITES_RE = re.compile(r"\s*[\(\[]\s*(?:feat\.?|ft\.?|featuring|with)\b[^\)\]]*[\)\]]", re.I)


def titre_sans_invites(titre: str | None) -> str:
    return _INVITES_RE.sub("", titre or "").strip()


def noms_de_la_fiche(track) -> list[str]:
    noms = [track.artist.name if track.artist else "", track.primary_artist_name or ""]
    noms += [n.strip() for n in re.split(r",|&", track.featured_artists or "")]
    return [n for n in noms if n]


def _generique_d_un_autre_disque(track, fiche: dict) -> bool:
    """PUR. Chaque disque a son « Intro » : l'ID que la page Genius déclare menait
    à celle d'un autre (« Intro » d'*I.S.P.A.C 2* de Ninho ← celle de *M.I.L.S 3*,
    qui a entraîné Deezer, l'ISRC et les certifs, 2026-12-17). Simulé sur les 115
    génériques à ID Apple : 4 refusés, tous sur le disque d'un autre artiste.
    Sans album d'un côté, rien à comparer."""
    album, collection = track.album, fiche.get("collectionName")
    if not titre_generique(track.title) or not album or not collection:
        return False
    if meme_disque(album, collection) or meme_disque_a_la_graphie_pres(album, collection):
        return False
    duree = duree_de(fiche)
    return not any(
        duree and valeur and abs(int(valeur) - duree) <= TOLERANCE_GENERIQUE
        for source, valeur in (track.durations_observees or {}).items()
        if source not in (SOURCE_APPLE, "legacy")
    )


def fiche_concorde(track, fiche: dict | None) -> tuple[bool, str]:
    """La fiche iTunes est-elle ce morceau ? → `(verdict, motif)`."""
    if not fiche:
        return False, "aucune fiche"
    artiste, titre = fiche.get("artistName") or "", fiche.get("trackName") or ""
    if not any(
        names_match_as_words(nom, artiste)
        # Un invité n'est crédité que dans le TITRE : sens unique, le nom dans le titre.
        or contains_as_words(normalize_name(nom), normalize_name(titre))
        for nom in noms_de_la_fiche(track)
    ):
        return False, f"artiste : iTunes crédite « {artiste} »"
    if not titres_equivalents(track.title, titre_sans_invites(titre)):
        return False, f"titre : iTunes sert « {titre} »"
    # Le remix d'un remixeur qui n'est aucun des artistes de la fiche (2026-10-25 :
    # le lien Apple de la page Genius « Stand Up (Remix) », le remix de mixtape
    # avec Kanye, servait « Stand Up (feat. Shawnna) [Fatboy Slim Remix] »).
    remixeur = remixeur_etranger_a_la_fiche(track, titre_sans_invites(titre))
    if remixeur:
        return False, f"remix : iTunes sert « {titre} », remixé par {remixeur}"
    # Le segment d'un DJ mix (« Lose Yourself (Remix) [Mixed] », disque « … (DJ
    # Mix) », 92 s) n'est pas la page d'un remix (2026-11-04, deux « Drum & Bass
    # Remix » d'Eminem à 93 s pour 800 mots).
    if segment_de_dj_mix(titre, fiche.get("collectionName")) and not segment_de_dj_mix(
        track.title, track.album
    ):
        return False, f"DJ mix : iTunes sert « {titre} » de « {fiche.get('collectionName')} »"
    if _generique_d_un_autre_disque(track, fiche):
        return False, (
            f"titre générique : piste de « {fiche.get('collectionName')} », "
            f"attendu « {track.album} »"
        )
    duree = duree_de(fiche)
    if track.duration and duree and abs(int(track.duration) - duree) > TOLERANCE_DUREE:
        return False, f"durée : {track.duration} s attendus, {duree} s chez iTunes"
    return True, ""


def parution_de(track, fiche: dict | None):
    """PUR. La parution iTunes d'un identifiant VÉRIFIÉ, avec la PLACE de la
    piste (`trackNumber`, `discNumber`) — numérotation fiable, comparable à
    elle-même seulement (`positions_disque`, 2026-10-14). None sans album.

    Sans date : la `releaseDate` d'une piste est la sienne (celle du single paru
    avant l'album), et une parution garde la plus ancienne vue. *Trop tôt pour
    mourir* de Dosseh datait de « RS-28 » (2026-12-22)."""
    from src.models import ReleaseObservation

    fiche = fiche or {}
    if not fiche.get("collectionId") or not fiche.get("collectionName"):
        return None

    def entier(cle):
        v = fiche.get(cle)
        return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None

    return ReleaseObservation(
        title=fiche["collectionName"],
        source=SOURCE_APPLE,
        credited_artist_name=fiche.get("collectionArtistName") or fiche.get("artistName"),
        scope="appearance" if track.is_featuring else "own",
        external_release_id=fiche["collectionId"],
        external_track_id=fiche.get("trackId"),
        disc_number=entier("discNumber"),
        track_number=entier("trackNumber"),
        confidence="identified",
    )


def duree_de(fiche: dict) -> int | None:
    ms = fiche.get("trackTimeMillis")
    return round(ms / 1000) if ms else None
