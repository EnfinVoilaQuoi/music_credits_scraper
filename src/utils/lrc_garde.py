"""Garde des paroles SYNCHRONISÉES : un LRC appartient à UN fichier audio
(CORRECTIFS 1.5 / 1.7 / 1.8, décisions utilisateur du 2026-10-09).

L'oracle de concordance (`concordance_paroles`) juge un LRC contre les paroles
Genius DE LA FICHE ; sans paroles jugeables il ne dit rien, et LRCLIB / YTM
rendent alors le morceau voisin (« Fin » ← « Histoire sans fin », « Love » ←
« NO LOVE » : 51 fiches mesurées). Cette garde regarde les AUTRES fiches de
l'artiste — ce que le résolveur, qui ne voit qu'un morceau, ne peut pas faire.

Quatre refus, du plus net au plus fin :

- **instrumental** (titre ou constat) : aucun LRC, jamais ;
- **trop long** : un LRC minuté au-delà de la durée CONFIRMÉE de la fiche
  (deux catalogues indépendants) est celui d'un autre audio (2026-10-13) ;
- **version** : le LRC exact d'une autre fiche du MÊME socle n'est gardé que
  pour le même enregistrement (remaster, explicit/clean, album version, bonus,
  version promo) — retiré pour radio edit, live, acoustique, remix, chopped,
  démo, prise alternative, snippet, référence, sped up/slowed, a cappella. La
  durée ne CONFIRME rien (elle peut venir du même faux rapprochement que le LRC) ;
- **autre morceau** : le LRC exact d'une fiche au titre NON équivalent, que les
  paroles de cette fiche-là confirment (≥ 0,6 de paires) et que celles de la
  fiche visée ne confirment pas.

Module PUR : `GardeLrc(tracks)` s'indexe une fois ; `noter(track)` y ajoute un
LRC retenu en cours de run (sans quoi deux fiches du même run se le
partageraient).
"""

from __future__ import annotations

import re

from src.utils.concordance_paroles import jugeable, paroles_de_reference, recouvrement_bigrammes
from src.utils.lyrics_sync import en_ordre
from src.utils.seuils_durees import AUTRE_VERSION_S, MEME_ENREGISTREMENT_S, MEME_FICHIER_S
from src.utils.sources_par_id import TEMOINS_DE_L_AUDIO
from src.utils.version_descriptors import edition_de_diffusion, meme_socle, titres_confondus
from src.utils.version_heritage import est_instrumental, famille_de
from src.utils.vote_durees import FRAGILES, HORS_VOTE, famille

#: Familles d'un MÊME enregistrement : le minutage de l'original y vaut.
MEME_ENREGISTREMENT = frozenset({"edition", "remaster"})

#: Seuil de « ces paroles confirment ce LRC » (paires de mots, cf. revue).
CONFIRME = 0.6

_RADIO_EDIT = re.compile(r"\bradio\s+(?:edit|version|mix)\b", re.IGNORECASE)


def _cle(lrc: str | None) -> str:
    # La colonne porte le LRC remis en ordre, la source le brut : une même clé.
    lignes = en_ordre(lrc or "").strip().splitlines()
    return "\n".join(ligne.strip() for ligne in lignes if ligne.strip())


def _confirme(track, lrc: str) -> bool:
    ref = paroles_de_reference(track.lyrics.text, track.lyrics.source)
    return bool(ref and jugeable(ref) and (recouvrement_bigrammes(ref, lrc) or 0) >= CONFIRME)


def sans_lrc(track) -> bool:
    """Un instrumental (constaté ou au titre) n'a AUCUN LRC."""
    return bool(track.lyrics.instrumental) or est_instrumental(track.title)


def _autre_enregistrement(titre: str) -> bool:
    """La fiche est-elle une AUTRE prise ou un audio transformé ? Le radio edit
    n'est pas une « version » pour `parse_variant` (même fiche que l'original),
    mais il est COUPÉ : le minutage diverge après la première coupe."""
    famille = famille_de(titre)
    if famille is not None:
        return famille not in MEME_ENREGISTREMENT
    edition = edition_de_diffusion(titre) or ""
    return bool(_RADIO_EDIT.search(edition))


#: Observation `(fiche, CHAMP_DUREE_AUDIO, source du LRC)` : la durée (s) de
#: l'audio sur lequel le LRC de cette source est calé — `duration` de LRCLIB,
#: la piste YTM dont viennent les paroles (2026-10-27). Un FAIT sur le LRC,
#: pas une durée de la fiche : il n'entre pas au vote des durées. Il décrit
#: le LRC de cette source tant qu'il n'a pas changé : un LRC RELU différent sans
#: durée le retire (`TrackRepository._oublier_audio_d_un_autre_lrc`).
CHAMP_DUREE_AUDIO = "lrc_duree_audio"
#: Observation `(fiche, CHAMP_FOURNISSEUR, "ytmusic")` : qui a fait le LRC que YouTube
#: Music sert (« Source: LyricFind », « Source: Musixmatch »). Deezer sert celui de
#: LyricFind : 64 identiques sur 64 (2026-12-26, question de l'utilisateur).
CHAMP_FOURNISSEUR = "lrc_fournisseur"
#: Ce qui décrit le LRC d'UNE source, et part avec lui.
CHAMPS_DU_LRC = (CHAMP_DUREE_AUDIO, CHAMP_FOURNISSEUR)


_HORODATAGE = re.compile(r"\[(\d+):(\d{1,2})(?:[.:]\d+)?\]")


def duree_confirmee(track) -> int | None:
    """PUR. La durée de la fiche si DEUX catalogues indépendants la donnent
    (±3 s), sinon None : une durée isolée peut être celle du faux rapprochement
    que le LRC trahit (« Swagger Like Us » à 167 s)."""
    try:
        duree = int(track.duration)
    except (TypeError, ValueError):
        return None
    familles = set()
    for source, valeur in (getattr(track, "durations_observees", None) or {}).items():
        if source in FRAGILES or source in HORS_VOTE or not valeur:
            continue
        if abs(int(valeur) - duree) <= 3:
            familles.add(famille(source))
    return duree if len(familles) >= 2 else None


def fin_du_lrc(lrc: str | None) -> int | None:
    """PUR. Le dernier horodatage d'un LRC, en secondes."""
    fins = [int(m) * 60 + int(s) for m, s in _HORODATAGE.findall(lrc or "")]
    return max(fins) if fins else None


def limite_du_lrc(titre: str | None, duree, confirmee: int | None) -> int | None:
    """PUR. La durée au-delà de laquelle (+ `MEME_ENREGISTREMENT_S`) un LRC minute un
    autre audio, ou None si rien ne permet de le dire.

    · durée CONFIRMÉE par deux catalogues (2026-10-13) ;
    · sinon, pour une VERSION d'un autre enregistrement (remix, live, mixed,
      acoustique… — `_autre_enregistrement`), sa durée même isolée (décision
      utilisateur 2026-10-20) : un LRC plus long que la version est celui de
      l'original ou d'une autre prise — 53 fiches. Pour un original, une durée
      isolée peut mentir (« Swagger Like Us » à 167 s) : elle ne tranche pas.
    """
    if confirmee:
        return confirmee
    try:
        d = int(duree)
    except (TypeError, ValueError):
        return None
    return d if d > 0 and titre and _autre_enregistrement(titre) else None


def audios_des_lrc(observations) -> dict[str, int]:
    """PUR. `{source: durée de l'audio de SON LRC}`, pour les sources qui ont un
    LRC. Aucune horloge ici (2026-11-06) : `unir_observations` ne recopie pas le
    `seen_at` d'une valeur identique, si bien que la même paire portait deux
    horodatages selon la ligne sœur, et que le verdict différait entre sœurs
    (« The Storm », « G.O.O.D. Friday », 106 observations). Que l'audio soit
    celui de CE LRC, c'est l'écrivain qui le tient
    (`TrackRepository._oublier_audio_d_un_autre_lrc`)."""
    avec_lrc = {o.source for o in observations if o.field == "lyrics_synced"}
    audios = {}
    for o in observations:
        if o.field != CHAMP_DUREE_AUDIO or o.source not in avec_lrc:
            continue
        try:
            audios[o.source] = int(float(o.value))
        except (TypeError, ValueError):
            continue
    return audios


def fournisseur_du_lrc(libelle: str | None) -> str | None:
    """PUR. « Source: LyricFind » → « lyricfind » ; None si YouTube Music n'en nomme pas."""
    _, separateur, nom = str(libelle or "").partition(":")
    return nom.strip().lower() or None if separateur else None


def fournisseurs_des_lrc(observations) -> dict[str, str]:
    """PUR. `{source: fournisseur de SON LRC}`, pour les sources qui ont un LRC."""
    avec_lrc = {o.source for o in observations if o.field == "lyrics_synced"}
    return {
        o.source: str(o.value)
        for o in observations
        if o.field == CHAMP_FOURNISSEUR and o.source in avec_lrc and o.value
    }


def deborde_son_audio(lrc: str | None, duree_audio: int | None) -> bool:
    """PUR. Le LRC court au-delà de l'audio sur lequel SA source l'a calé
    (2026-10-27) : la dernière ligne ne peut pas venir après la fin de cet
    audio — le minutage est celui d'un autre (« The Storm » : LRCLIB donne un
    audio de 199 s, la fiche dure 200 s, le LRC court jusqu'à 235 s)."""
    fin = fin_du_lrc(lrc) if duree_audio else None
    return bool(fin and fin > duree_audio + MEME_ENREGISTREMENT_S)


#: LD2 (2026-10-31) : écart au-delà duquel deux catalogues concordants
#: démentent l'audio d'un LRC LRCLIB, et accord de ces deux catalogues.
ECART_AUDIO_DEMENTI_S = AUTRE_VERSION_S
ACCORD_CATALOGUES_S = MEME_FICHIER_S

#: Sources dont LD2 juge l'audio du LRC : LRCLIB (2026-10-31), YouTube Music
#: (décision utilisateur 2026-11-11, simulée sur la base : 13 colonnes).
SOURCES_LRC_AUDIO_JUGE = ("lrclib", "ytmusic")
_LIBELLES_SOURCE = {"lrclib": "LRCLIB", "ytmusic": "YouTube Music"}


def extrait_sans_lrc(titre: str | None, album: str | None = None) -> bool:
    """PUR. La fiche est le segment d'un DJ mix : un EXTRAIT du morceau, à un autre
    minutage. Son LRC est celui du morceau entier, et va au morceau (décision
    utilisateur 2026-12-25 ; 94 segments en portaient un, tous de l'original ;
    les seuls remixés depuis le 2026-12-03)."""
    from src.utils.duree_youtube import segment_de_dj_mix

    return segment_de_dj_mix(titre, album)


def sans_timestamps(track) -> bool:
    """Aucun LRC à chercher : instrumental, ou extrait d'un DJ mix (dont le TEXTE,
    lui, se cherche encore)."""
    return sans_lrc(track) or extrait_sans_lrc(track.title, track.album)


def audio_dementi_par_les_catalogues(
    duree_audio: int | None, durees: dict, source: str = "lrclib"
) -> str | None:
    """PUR. LD2 (décision utilisateur 2026-10-31) : l'audio sur lequel `source`
    (LRCLIB, ou YouTube Music depuis le 2026-11-11) a calé son LRC est contredit de plus de `ECART_AUDIO_DEMENTI_S` par au moins
    deux catalogues INDÉPENDANTS (`vote_durees.famille`) lus par ID et
    concordants entre eux à `ACCORD_CATALOGUES_S` près : ce LRC minute un autre
    audio (« On My Vibe » : audio 234 s, Deezer 252, Spotify 251, YouTube 252).
    `durees` : `{source: secondes}` des durées observées. Le motif, sinon None."""
    if not duree_audio:
        return None
    lues = {}
    for s, d in (durees or {}).items():
        try:
            if s in TEMOINS_DE_L_AUDIO and d:
                lues[s] = int(float(d))
        except (TypeError, ValueError):
            continue
    for v in sorted(set(lues.values())):
        accord = {s: d for s, d in lues.items() if abs(d - v) <= ACCORD_CATALOGUES_S}
        if len({famille(s) for s in accord}) < 2:
            continue
        if all(abs(d - int(duree_audio)) > ECART_AUDIO_DEMENTI_S for d in accord.values()):
            libelle = _LIBELLES_SOURCE.get(source, source)
            return f"audio {libelle} {duree_audio} s ≠ " + ", ".join(
                f"{s} {d} s" for s, d in sorted(accord.items())
            )
    return None


def cale_sur_un_autre_audio(source: str, audios: dict, duree) -> bool:
    """PUR. Deux sources ont un LRC : celui de `source` est calé sur un audio à
    plus de `ECART_AUDIO_DEMENTI_S` de la durée de la fiche, celui d'une AUTRE
    source à `ACCORD_CATALOGUES_S` près : le premier minute un autre
    enregistrement (2026-11-04, « Bruuuh » : 135 s, LRCLIB 134, YTM 207 — le
    LRC du remix ; « (Rap) Superstar » : 255 s, LRCLIB 256, YTM 294). Seul,
    l'écart ne prouve rien : la durée de la fiche peut être la fausse.
    `audios` : `{source: secondes}` (`audios_des_lrc`)."""
    audio = (audios or {}).get(source)
    if not audio or not duree:
        return False
    duree = int(float(duree))
    if abs(int(audio) - duree) <= ECART_AUDIO_DEMENTI_S:
        return False
    return any(
        s != source and a and abs(int(a) - duree) <= ACCORD_CATALOGUES_S for s, a in audios.items()
    )


def depasse(lrc: str | None, limite: int | None) -> int | None:
    """PUR. La fin du LRC si elle dépasse `limite` de plus de `MEME_ENREGISTREMENT_S`."""
    fin = fin_du_lrc(lrc) if limite else None
    return fin if fin and fin > limite + MEME_ENREGISTREMENT_S else None


def _durees_dementent(track, autre) -> bool:
    try:
        a, b = int(track.duration), int(autre.duration)
    except (TypeError, ValueError):
        return False
    return abs(a - b) > MEME_ENREGISTREMENT_S


class GardeLrc:
    def __init__(self, tracks=()):
        self._par_lrc: dict[str, list] = {}
        for t in tracks:
            self.noter(t)

    def noter(self, track) -> None:
        cle = _cle(track.lyrics.synced)
        if not cle:
            return
        porteurs = self._par_lrc.setdefault(cle, [])
        if not any(t is track for t in porteurs):  # identité, pas l'égalité de dataclass
            porteurs.append(track)

    def motif(self, track, lrc: str | None) -> str | None:
        """Pourquoi ce LRC n'est pas celui de `track`, ou None s'il peut l'être."""
        if not lrc:
            return None
        if sans_lrc(track):
            return "instrumental : aucun LRC"
        # Un LRC ne court pas après la fin du morceau : au-delà de la durée
        # CONFIRMÉE, il minute un autre audio (30 fiches mesurées le 2026-10-13 :
        # « Pharaon revient » 66 s portait un LRC de 8 min 34) ; pour une
        # version, sa durée même isolée suffit (`limite_du_lrc`).
        confirmee = duree_confirmee(track)
        limite = limite_du_lrc(track.title, track.duration, confirmee)
        fin = depasse(lrc, limite)
        if fin:
            nature = "durée confirmée" if confirmee else "durée de la version"
            return f"LRC minuté jusqu'à {fin} s, fiche de {limite} s ({nature})"
        for autre in self._par_lrc.get(_cle(lrc), []):
            if autre is track or (track.id is not None and autre.id == track.id):
                continue
            if track.genius_id and autre.genius_id == track.genius_id:
                continue  # ligne sœur : le même enregistrement chez un autre artiste
            if meme_socle(track.title, autre.title):
                if _autre_enregistrement(track.title) and not _autre_enregistrement(autre.title):
                    return f"LRC de l'original « {autre.title} » (autre enregistrement)"
                if (
                    famille_de(track.title) is not None
                    and famille_de(autre.title) is None
                    and _durees_dementent(track, autre)
                ):
                    # « X Version » range en « édition » (*Version* l'emporte) :
                    # « PABLO (Stem Player Version) » 372 s, « Cold (Yeezus Tour
                    # Version) »… La durée ne CONFIRME jamais, elle DÉMENT ici
                    # (décision utilisateur 2026-10-09).
                    return (
                        f"LRC de « {autre.title} » ({autre.duration} s), "
                        f"fiche de {track.duration} s"
                    )
                continue
            if titres_confondus(track.title, autre.title):
                continue  # doublon de fiche : affaire de fusion, pas de LRC
            if _confirme(autre, lrc) and not _confirme(track, lrc):
                return f"LRC de « {autre.title} », que ses paroles confirment"
        return None
