"""Éditions de diffusion : une fiche, plusieurs éditions (étape 4, 2026-09-24).

Décision utilisateur : original, radio edit, clean, explicit, album/single
version et remaster sont UN morceau. La ligne de la fiche garde les données de
l'ORIGINAL (durée, paroles) ; chaque édition est détaillée dans
`track_editions`, avec ses identifiants, et ses streams S'ADDITIONNENT au total.

Trois gestes, partagés par l'import Genius, les écarts Deezer, Kworb et le
script de fusion des fiches existantes :
  · `socle_de` — la fiche de l'original d'une édition ;
  · `absorber` — une fiche d'édition existante rejoint l'original ;
  · `rattacher` — une édition vue par une source est notée sur l'original.
"""

from __future__ import annotations

import re

from src.utils.corrections_fiches import designation_de, memoriser_fusion
from src.utils.credit_normalize import identity_key
from src.utils.logger import get_logger
from src.utils.seuils_durees import AUTRE_VERSION_S
from src.utils.title_matching import normalize_title
from src.utils.version_descriptors import (
    edition_de_diffusion,
    est_un_remix,
    meme_titre_normalise,
    porte_une_version,
    socle_normalise,
    titre_sans_edition,
    titre_sans_sous_titre,
)

logger = get_logger(__name__)

#: Observations qui décrivent l'ÉDITION et non l'enregistrement : la durée d'un
#: radio edit, son ISRC, sa date, le minutage de ses paroles. Gardées dans la
#: ligne d'édition, JAMAIS versées sur l'original (elles y gagneraient
#: l'arbitrage quand l'original n'a pas la même source).
CHAMPS_D_EDITION = ("duration", "isrc", "release_date", "lyrics_synced")


def socle_de(titre: str | None, fiches, *, principal: str | None = None) -> object | None:
    """PUR. La fiche UNIQUE, parmi `fiches`, dont `titre` est une édition de
    diffusion. None si `titre` n'est pas une édition, ou si l'original est
    absent ou ambigu (homonymes : jamais de choix). `principal` : l'interprète
    principal de l'édition, quand ce n'est pas l'artiste."""
    cible = titre_sans_edition(titre)
    if cible is None:
        return None
    cle = normalize_title(cible)
    candidats = [
        t for t in fiches if normalize_title(t.title) == cle and not edition_de_diffusion(t.title)
    ]
    if len(candidats) > 1:
        # Homonymes séparés depuis e36 : « Runaway » de Kanye et trois covers.
        # L'édition appartient au morceau de l'artiste, pas à la version d'un
        # tiers (rôle secondaire Cover / Remix / Writer…).
        propres = [t for t in candidats if not t.secondary_role]
        if len(propres) == 1 or not principal:
            return propres[0] if len(propres) == 1 else None
        # Chez le MEMBRE d'un groupe, l'original du groupe porte aussi un rôle
        # (« Lead Vocals ») : son interprète principal, celui de l'édition, le
        # désigne (André 3000 « Ms. Jackson (Radio Mix) », 2026-12-02).
        cle_principal = identity_key(principal)
        candidats = [t for t in candidats if identity_key(t.primary_artist_name) == cle_principal]
    return candidats[0] if len(candidats) == 1 else None


#: Écart au-delà duquel une page n'est plus une édition de la fiche : celui
#: des actions destructives (`politiques_revue.ECART_VERSION_S`).
ECART_EDITION_S = AUTRE_VERSION_S


def socle_au_sous_titre_pres(titre: str | None, duree, fiches) -> object | None:
    """PUR. `socle_de`, puis, à défaut, la fiche UNIQUE dont le titre SANS SES
    SOUS-TITRES (`titre_sans_sous_titre`) est l'original de l'édition `titre`,
    à `ECART_EDITION_S` de sa durée ou d'une de ses éditions : Deezer omet le
    sous-titre Genius (Kid Cudi « Make Her Say (Album Version Edited) », 216 s,
    pour « Make Her Say (I Poke Her Face) », édition déjà notée à 216 s ;
    « Man On The Moon (Album Version Explicit) », 211 s, pour « Man on the Moon
    (The Anthem) », 207 s ; 2026-10-31). Sans durée, rien."""
    socle = socle_de(titre, fiches)
    if socle is not None:
        return socle
    cible = titre_sans_edition(titre)
    if cible is None or not duree:
        return None
    candidats = [
        t
        for t in fiches
        if not t.secondary_role
        and not edition_de_diffusion(t.title)
        and meme_titre_normalise(titre_sans_sous_titre(t.title), cible)
    ]
    if len(candidats) != 1:
        return None
    t = candidats[0]
    # `durees_editions` : posées par `revue.charger_contexte` (fiches du panneau).
    durees = [d for d in (t.duration, *(t.durees_editions or ())) if d]
    if not any(abs(int(d) - int(duree)) <= ECART_EDITION_S for d in durees):
        return None
    return t


def libelle(titre: str) -> str:
    return edition_de_diffusion(titre) or titre


def _mots_du_titre(titre: str | None) -> frozenset[str]:
    """PUR. Les mots d'un titre tel quel (invités et descripteurs compris :
    `normalize_title` retirerait le « ft. » qui distingue un remix)."""
    return frozenset(re.findall(r"\w+", (titre or "").casefold()))


def gardee_par_le_titre(titre_a: str | None, titre_b: str | None) -> int | None:
    """PUR. Entre deux fiches d'un MÊME enregistrement, laquelle garder quand
    l'autre devient son édition : 0 pour `titre_a`, 1 pour `titre_b`, None si
    les titres ne le disent pas (l'humain choisit le sens).

    Une édition de DIFFUSION (« (Clean) », « (Radio Edit) ») va toujours sur
    l'original (« une fusion d'édition garde l'ORIGINAL ») ; sinon la gardée est
    celle dont le titre porte l'INDICE qui la distingue — tous les mots de
    l'autre, et d'autres en plus : l'invité d'un remix, l'année d'un live
    (décision utilisateur 2026-11-19, « W.T.P. (ft. Yelawolf) (Remix) »)."""
    diff_a, diff_b = bool(edition_de_diffusion(titre_a)), bool(edition_de_diffusion(titre_b))
    if diff_a != diff_b:
        return 1 if diff_a else 0
    mots_a, mots_b = _mots_du_titre(titre_a), _mots_du_titre(titre_b)
    if mots_a > mots_b:
        return 0
    if mots_b > mots_a:
        return 1
    return None


def absorber(dm, socle, fiche) -> bool:
    """La fiche d'édition rejoint l'original : ligne d'édition (identifiants,
    durée, page Genius — qui ne sera donc pas recréée), observations propres à
    l'édition retirées, puis fusion (crédits, vidéos, IDs, parutions)."""
    dm.record_track_edition(
        socle.id,
        libelle(fiche.title),
        title=fiche.title,
        source="fusion",
        duration=fiche.duration,
        spotify_id=fiche.spotify_id,
        deezer_id=fiche.deezer_id,
        isrc=fiche.isrc,
        genius_id=fiche.genius_id,
    )
    for champ in CHAMPS_D_EDITION:
        dm.delete_observations(fiche.id, champ)
    absorbee, gardee = designation_de(fiche), designation_de(socle)
    if not dm.merge_tracks(socle.id, fiche.id):
        return False
    # Une fusion se CONSIGNE (`fusionner_dans`) : sans elle, ni l'export des
    # décisions ni les juges des fusions (`genius_ids_absorbes`,
    # `titres_absorbes`) ne la connaissent — 130 fusions d'édition sans ligne
    # le 2026-11-22 (fin d'étape discographie, `fusions_20261110`).
    if socle.artist is not None and socle.artist.name and absorbee != gardee:
        memoriser_fusion(socle.artist.name, absorbee, gardee)
    return True


def absorber_les_editions(dm, fiches, *, appliquer: bool = True) -> tuple[list, list]:
    """Les fiches d'ÉDITION de diffusion (« Stan (Clean) », « POWER (Album
    Version (Edited)) », « Like Toy Soldiers (Single Version) ») absorbées par
    leur original (décision utilisateur 2026-09-24 : un morceau). Rend
    `(absorbées, sans_original)` : `[(fiche, socle)]` et `[fiche]` — un
    original absent ou ambigu n'est jamais deviné. `appliquer=False` : à blanc.
    Branché en fin d'étape discographie le 2026-11-02 (40 pages d'édition chez
    Eminem, qui partageaient l'ISRC de l'original) ; `scripts/fusionner_editions.py`
    rattrape une base entière."""
    absorbees, sans_original = [], []
    for fiche in fiches:
        if not edition_de_diffusion(fiche.title):
            continue
        socle = socle_de(fiche.title, fiches, principal=fiche.primary_artist_name)
        if socle is None:
            sans_original.append(fiche)
            continue
        if appliquer and not absorber(dm, socle, fiche):
            continue
        absorbees.append((fiche, socle))
        if appliquer:
            logger.info(f"🎚️ Édition absorbée : « {fiche.title} » → « {socle.title} »")
    return absorbees, sans_original


def rattacher(dm, socle, titre: str, source: str, label: str | None = None, **identifiants) -> bool:
    """Une source a vu une édition de l'original : notée sur sa fiche. `label`
    distingue une édition au MÊME titre (le disque Deezer d'une autre page du
    même enregistrement), que `libelle(titre)` confondrait avec la fiche."""
    return dm.record_track_edition(
        socle.id, label or libelle(titre), title=titre, source=source, **identifiants
    )


_NATURES = {"version_of": "version", "remix_of": "remix", "cover_of": "cover"}


def _cle_page(url) -> str | None:
    """PUR. Clé de comparaison d'une page Genius : sans espaces, sans barre
    finale, en minuscules (None si vide)."""
    cle = (url or "").strip().rstrip("/").lower()
    return cle or None


def versions_liees(track, fiches) -> list[tuple[object, str]]:
    """PUR. Les autres fiches qui sont des VERSIONS de `track` — (fiche, nature).

    Par la relation (`version_of` / `remix_of` / `cover_of` pointant sur la
    fiche, posée par Genius, Deezer, Kworb ou les corrections à la main), sinon
    par le même morceau souche (« Suzy (Live 2006) » pour « Suzy »). Sert
    l'onglet « Versions » de la fiche.

    Une relation lue chez Genius ne porte pas de `track_id` : elle vise la fiche
    par sa PAGE (`url` = `genius_url`), ce que le socle ne voit pas quand les
    titres diffèrent (« Day N Night » → « Day ‘N’ Nite », 493 liens de plus en
    base, 2026-10-26). AFFICHAGE seulement : chez Genius, `remix_of` couvre
    aussi un freestyle sur la prod d'un autre (« Grünt #33 » → « Petit
    frère ») — jamais une source d'héritage (BPM, durée, tonalité). Genius dit
    aussi l'original « reprise » de son propre instrumental (« Boulbi » →
    « Boulbi (Instrumental) », 21 cas) : ce sens-là ne s'affiche pas, le socle
    lie déjà l'instrumental depuis l'original."""
    version = porte_une_version(track.title)
    souche = socle_normalise(track.title)
    page = _cle_page(track.genius_url)

    def vise(r, f) -> bool:
        if r.get("track_id") is not None and r.get("track_id") == track.id:
            return True
        if page is None or _cle_page(r.get("url")) != page:
            return False
        inverse = version and not porte_une_version(f.title) and socle_normalise(f.title) == souche
        return not inverse

    vues, liees = {track.id}, []
    for f in fiches:
        if f.id in vues:
            continue
        rel = next(
            (r for r in f.relationships or [] if r.get("type") in _NATURES and vise(r, f)),
            None,
        )
        if rel is not None:
            liees.append((f, _NATURES[rel["type"]]))
            vues.add(f.id)
            continue
        if porte_une_version(f.title) and socle_normalise(f.title) == souche:
            nature = "remix" if est_un_remix(f.title) else "version"
            if f.secondary_role == "Cover":
                nature = "cover"
            liees.append((f, nature))
            vues.add(f.id)
    return liees
