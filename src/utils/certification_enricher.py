"""Enrichissement des données avec les certifications.

Cœur : `apply_certifications(artist, tracks, matcher)` (E7g) — rematche chaque
morceau contre les CSV clean (matcher en mémoire, offline, rapide) et pose
`track.certs.entries` (les certifs d'album : `certifs_projets`, par projet). La MATÉRIALISATION passe par des
objets typés `Certification` (`from_match`) puis se re-sérialise au format
colonne (`to_column_dict`), byte-compatible avec `cert_matcher._format` (contrat
mapper/GUI inchangé). Ne PERSISTE pas : l'appelant (worker retrieval, E7h) save.
"""

import re

from src.models import Artist, Track
from src.models.certification import Certification
from src.models.track import CreditRole
from src.utils.cert_matcher import trier_certs
from src.utils.cert_titres import (
    certif_du_morceau,
    cle,
    equivalents_ou_numerotes,
    remix_d_un_autre,
)
from src.utils.corrections_fiches import certifs_refusees, cle_certif
from src.utils.dates import parse_flexible, sorties_proches
from src.utils.duree_youtube import segment_de_dj_mix
from src.utils.logger import get_logger
from src.utils.participation import Participation, participation
from src.utils.title_matching import names_match_as_words, normalize_name
from src.utils.version_descriptors import (
    meme_version_certifiee,
    porte_un_remix,
    porte_une_version,
    socle_du_titre,
    socle_normalise,
    sous_titres,
    titre_generique,
    titre_sans_son_disque,
    titre_sans_sous_titre,
    titres_equivalents,
)

logger = get_logger(__name__)

# Substitutions Unicode courantes des titres avant le matching (apostrophes
# courbes). Les entrées « œ→œ »/« Œ→Œ » d'origine étaient des no-op (même
# codepoint des deux côtés) — retirées.
_TITLE_SUBS = {"’": "'", "‘": "'"}


def _normalize_title(title: str) -> str:
    for bad, good in _TITLE_SUBS.items():
        title = title.replace(bad, good)
    return title


def _extra_artists(track: Track, artist_name: str) -> list[str]:
    """Artistes candidats supplémentaires : si NOTRE artiste est secondaire/feat,
    la certif peut être déposée sous l'artiste PRINCIPAL → on le passe pour la
    rattacher quand même. Jamais un INVITÉ : la certif du même titre sous son nom est
    celle de son enregistrement (les invités EXIGÉS d'un feat : `_qui_chercher`)."""
    extra: list[str] = []
    pan = getattr(track, "primary_artist_name", None)
    if pan and pan != artist_name:
        extra.append(pan)
    return extra


#: Séparateurs d'un crédit d'artiste multiple (« ¥$, Kanye West & Ty Dolla $ign »).
_SEPARATEURS_CREDIT = re.compile(r"\s*(?:,|&|\bfeat\.?|\bft\.?|\bx\b|\bet\b|\band\b)\s*", re.I)


#: Suffixe de désambiguïsation Genius (« No Limit (FRA) », « UZI (FRA 77) ») :
#: absent des crédits des organismes, il empêchait de reconnaître l'artiste.
_SUFFIXE_GENIUS = re.compile(r"\s*\([^()]*\)\s*$")


def _noms_du_credit(credit: str | None) -> list[str]:
    noms = (_SUFFIXE_GENIUS.sub("", n).strip() for n in _SEPARATEURS_CREDIT.split(credit or ""))
    return [n for n in noms if n]


#: Ce qui sépare l'interprète d'un crédit d'organisme de ses invités.
_INVITES_DU_CREDIT = re.compile(r"\s+(?:feat\.?|ft\.?|featuring)\s+", re.I)


def _tete_du_credit(credit: str | None) -> str:
    """« AYA NAKAMURA FEAT. SDM » → « AYA NAKAMURA » : l'interprète du disque."""
    return _INVITES_DU_CREDIT.split(credit or "", maxsplit=1)[0]


#: La BPI joint les interprètes d'un même disque par « / » (« YOUNG THUG/J
#: COLE/TRAVIS SCOTT »), le SNEP parfois aussi (« NAS / N.T.M. »).
_BARRE = re.compile(r"\s*/\s*")


def interpretes_en_tete(credit: str | None) -> list[str]:
    """PUR. Les interprètes en TÊTE du crédit d'un organisme, un par un :
    « JAY-Z & KANYE WEST FEAT. X » → [« JAY-Z », « KANYE WEST »]. Sert à dire
    qu'une certif EST celle d'un artiste (`audit.certifs_non_reliees`), par
    égalité de nom — jamais par mots contenus : « TAYLOR SWIFT » n'est pas
    « Swift » (alias de Swift Guad), « RANDY TRAVIS » pas « Travis »."""
    return [
        n for morceau in _BARRE.split(_tete_du_credit(credit)) for n in _noms_du_credit(morceau)
    ]


def _qui_chercher(
    track: Track, artist_name: str, alias=(), formations=()
) -> tuple[str | None, list[str], list[str], list[str]]:
    """(artiste recherché, artistes supplémentaires, noms EXIGÉS dans le crédit,
    noms dont l'un doit être en TÊTE du crédit).

    La TÊTE (2026-10-11) : le crédit d'un organisme est « <interprète> FEAT.
    <invités> ». Un nom attendu qui n'y figure qu'en invité désigne la ligne
    d'invité du disque de QUELQU'UN D'AUTRE — « AYA NAKAMURA FEAT. SDM » allait
    au « Daddy » de SDM (feat. Booba, 2021) et à la ligne de Booba, qui n'y est
    pas crédité ; Booba « 92i » (Lunatic, 2000) prenait l'Or du « 92I » de SDM
    (2021). Une fiche PRINCIPALE exige notre artiste (alias, formation, ou le
    principal Genius) en tête ; un feat, le principal ou un invité de la fiche,
    ou notre artiste. La production garde sa règle (l'interprète seul).

    Depuis e36 un artiste a des fiches HOMONYMES (2026-09-25) : les reprises où
    il n'est qu'AUTEUR (`secondary_role` — Glee Cast « American Boy ») et des
    feats homonymes (Teairra Marí « Diamonds » ft. Kanye). Chercher par SON nom
    leur donnait les certifs de l'enregistrement certifié : la BPI 4x Platinum
    d'Estelle ft. Kanye sur la reprise de Glee Cast (382 fiches secondaires,
    1 453 entrées mesurées).

    · le morceau d'un autre sur le disque de l'artiste, le sien compris → AUCUNE
      certif : elle est celle de l'autre (2026-11-06) ;
    · rôle secondaire → AUCUNE certif, sauf la PRODUCTION (décision
      utilisateur 2026-09-25 : « si t'as fait la prod, t'as participé
      activement au morceau ») ; alors par l'INTERPRÈTE seul — la certif est
      celle de SON enregistrement, jamais celle d'un homonyme ;
    · feat d'un autre artiste → la certif doit créditer cet artiste principal
      OU l'un des autres invités du morceau : le principal Genius est parfois un
      PROJET ou un groupe (« 13 Organisé », « JACKBOYS », « 93 Empire ») que
      l'organisme ne crédite pas — il nomme Jul, Young Thug, Sofiane. Une certif
      qui ne crédite que NOTRE artiste va à sa propre fiche homonyme.

    La décision vient de `participation` (une fonction pour toute l'app).
    """
    noms = (artist_name, *alias)
    p = participation(track, noms, formations)
    principal = track.primary_artist_name
    if p in (
        Participation.SECONDAIRE,
        Participation.SUR_LE_DISQUE,
        Participation.SUR_SON_DISQUE,
    ):
        return None, [], [], []
    if p == Participation.PROD:
        return (principal or None), [], [], []
    extra = _extra_artists(track, artist_name)
    extra += [a for a in alias if a != artist_name and a not in extra]
    if p == Participation.PRINCIPAL:
        # Y compris l'interprète sous un alias confirmé (« Ye » pour Kanye West).
        en_tete = [*noms, *formations, *_noms_du_credit(principal)]
        # Une FORMATION de l'artiste nommée dans le crédit de la fiche se cherche
        # aussi : la BRMA crédite « ¥$ feat. Rich The Kid & Playboi Carti » le
        # « CARNIVAL » de « ¥$, Kanye West & Ty Dolla $ign » (2026-11-24, audit
        # `certif_non_reliee`) — la tête l'admettait, la recherche ne la voyait pas.
        formations_cles = {f.casefold() for f in formations}
        extra += [
            n
            for n in _noms_du_credit(principal)
            if n.casefold() in formations_cles and n not in extra and n != artist_name
        ]
        return artist_name, extra, [], en_tete
    exiges: list[str] = []
    if principal:
        exiges = _noms_du_credit(principal)
        exiges += [
            n
            for c in track.credits
            if c.role == CreditRole.FEATURED
            for n in _noms_du_credit(c.name)
            if not names_match_as_words(artist_name, n)
        ]
    return artist_name, extra, exiges, [*exiges, *noms]


def _invites_de_la_fiche(track: Track, artist_name: str, alias=()) -> list[str]:
    """Les invités (feat) de la fiche, hors notre artiste."""
    noms = (artist_name, *alias)
    return [
        n
        for c in track.credits
        if c.role == CreditRole.FEATURED
        for n in _noms_du_credit(c.name)
        if not any(names_match_as_words(a, n) for a in noms if a)
    ]


def _cle_de_match(m: dict) -> tuple:
    return tuple(
        m.get(k) for k in ("title", "artist_name", "body", "certification", "certification_date")
    )


def _certifs_au_sous_titre(matcher, cherche, extra, track: Track, invites, deja) -> list[dict]:
    """Les certifs qu'admet `certif_du_morceau` sans être un titre équivalent —
    la fiche porte un SOUS-TITRE que l'organisme omet (« Pursuit of Happiness
    (Nightmare) » / BPI « PURSUIT OF HAPPINESS ») —, quand le crédit de la
    certif nomme un INVITÉ de la fiche (« KID CUDI FT MGMT & RATATAT »). Le
    pré-filtre du matcher ne les voit pas, et `certif_du_morceau` seul y
    prenait des sous-titres faux (« RUNAWAY » sur « Runaway (Film) », simulé le
    2026-11-16). Deux preuves (2026-11-24, audit `certif_non_reliee`) : l'invité,
    et un AUTRE organisme qui certifie la fiche sous son titre COMPLET (RIAA
    « PURSUIT OF HAPPINESS (NIGHTMARE) ») — l'invité seul laissait passer
    « Runaway (Film) », où Pusha T est crédité (simulé : 3 faux sur 16)."""
    if not any(titres_equivalents(track.title, m.get("title")) for m in deja):
        return []
    vus = {_cle_de_match(m) for m in deja}
    # Un même ÉVÉNEMENT que le corpus donne sous deux titres (SNEP « MON POTO
    # (EXTRAIT DE LA BO…) » et « MON POTO », même Diamant du 2021-12-09) ne se
    # pose qu'une fois.
    evenements = {_evenement(m) for m in deja}
    return [
        m
        for m in matcher.get_track_certifications(
            cherche, _normalize_title(track.title), extra_artists=extra, juge=certif_du_morceau
        )
        if _cle_de_match(m) not in vus
        and _evenement(m) not in evenements
        and any(names_match_as_words(i, m.get("artist_name") or "") for i in invites)
    ]


def _evenement(m: dict) -> tuple:
    return tuple(m.get(k) for k in ("body", "certification", "certification_date"))


def _preuves_du_credit(track: Track, artist_name: str, alias=()) -> list[str]:
    """Les noms dont la présence dans le crédit d'une certif prouve la fiche,
    pour `_certifs_au_sous_titre` : ses invités ; et, quand notre artiste n'est
    qu'INVITÉ, l'interprète principal — Ninho sur « Mon poto (Extrait de la BO
    de "En Passant Pécho") » de Kore, BRMA « Mon poto » (Kore & Ninho),
    2026-12-07. Le principal ne prouve que si le crédit nomme AUSSI notre
    artiste (filtre `_nomme_l_artiste`) : sinon la certif de « CHAMPION » de
    Kanye seul allait sur « Champions » de Travis Scott (simulé sur toute la
    base : 1 juste, 1 faux)."""
    invites = _invites_de_la_fiche(track, artist_name, alias)
    noms = (artist_name, *alias)
    if track.is_featuring and track.primary_artist_name:
        invites += [
            n
            for n in _noms_du_credit(track.primary_artist_name)
            if n not in invites and not any(names_match_as_words(a, n) for a in noms if a)
        ]
    return invites


def _nomme_l_artiste(m: dict, track: Track, artist_name: str, alias=()) -> bool:
    """Le crédit de la certif nomme notre artiste — exigé quand la seule preuve
    est le principal de la fiche (`_preuves_du_credit`)."""
    credit = m.get("artist_name") or ""
    if any(
        names_match_as_words(i, credit) for i in _invites_de_la_fiche(track, artist_name, alias)
    ):
        return True
    return any(names_match_as_words(a, credit) for a in (artist_name, *alias) if a)


#: Écart admis entre la sortie que déclare l'organisme et celle de la fiche.
SORTIE_DECLAREE_JOURS = 7


def meme_sortie_declaree(sortie_certif, sortie_fiche) -> bool:
    """PUR. L'organisme déclare la sortie de la fiche (± 7 j). La preuve qui
    rend à un FEAT la certif créditée à notre seul artiste : la compilation
    *Art de rue* sort « CHOUPETTA » sous le nom de SOFIANE (SNEP, sortie
    26/06/2020), Genius la donne à HMZ avec Sofiane en invité — même jour, même
    morceau (constat utilisateur 2026-11-24). Sans elle, la certif d'un
    homonyme (« Diamonds » de Teairra Marí ft. Kanye) irait au feat."""
    return sorties_proches(sortie_certif, sortie_fiche, SORTIE_DECLAREE_JOURS)


def certif_du_generique(titre, album, sortie, certif: dict) -> bool:
    """PUR. La fiche « Intro (Jefe) » de *Jefe* est l'« INTRO » que l'organisme
    certifie : Genius ajoute le nom du disque à un titre générique, la SNEP non.
    Chaque disque a son intro : la sortie déclarée doit être celle de la fiche.
    Simulé sur toute la base le 2026-12-17 : 110 fiches de cette forme, 3 reçoivent
    une certif (Ninho « Intro » et « Outro » de *Jefe*, J. Cole « Intro » de
    *2014 Forest Hills Drive*), les 5 autres candidates tombent à la date."""
    nu = titre_sans_son_disque(titre, album)
    return (
        nu != (titre or "")
        and certif.get("category") != "album"
        and cle(nu) == cle(certif.get("title"))
        and meme_sortie_declaree(certif.get("release_date"), sortie)
    )


def certif_au_titre_nu(track: Track, nom: str, certif: dict, tracks) -> bool:
    """PUR. L'organisme certifie le titre NU d'une fiche à sous-titre libre
    (SNEP « TA MEUF » / « Ta meuf (la caille) » de Faf Larage, décision
    utilisateur 2026-12-21), sans invité à nommer. Quatre preuves ensemble :
    l'artiste seul interprète et seul crédité, la sortie déclarée à ± 7 j, un
    titre qui n'est pas une version, et aucune AUTRE fiche au titre nu. Simulé
    sur toute la base : 21 fiches à la bonne date, celle-ci seule passe (« Solo
    (Reprise) », les mixes d'« Elevators » et les remix tombent)."""
    nu = titre_sans_sous_titre(track.title)
    if not nu or len(sous_titres(track.title)) != 1 or porte_une_version(track.title):
        return False
    if track.is_featuring or cle(track.primary_artist_name or nom) != cle(nom):
        return False
    return (
        certif.get("category") != "album"
        and cle(certif.get("artist_name")) == cle(nom)
        and cle(certif.get("title")) == cle(nu)
        and meme_sortie_declaree(certif.get("release_date"), track.release_date)
        and not any(t is not track and titres_equivalents(t.title, nu) for t in tracks)
    )


def _certifs_au_titre_nu(matcher, cherche, track: Track, nom: str, tracks, deja) -> list[dict]:
    """Les certifs qu'admet `certif_au_titre_nu`, que le pré-filtre du matcher
    ne voit pas."""
    if len(sous_titres(track.title)) != 1:
        return []
    vus = {_cle_de_match(m) for m in deja}
    return [
        m
        for m in matcher.get_track_certifications(
            cherche, _normalize_title(track.title), juge=certif_du_morceau
        )
        if _cle_de_match(m) not in vus and certif_au_titre_nu(track, nom, m, tracks)
    ]


def _certifs_du_generique(matcher, cherche, extra, track: Track, deja) -> list[dict]:
    """Les certifs au titre générique NU de la fiche (`certif_du_generique`), que
    le pré-filtre du matcher, qui cherche « Intro (Jefe) », ne voit pas."""
    nu = titre_sans_son_disque(track.title, track.album)
    if nu == (track.title or ""):
        return []
    vus = {_cle_de_match(m) for m in deja}
    return [
        m
        for m in matcher.get_track_certifications(
            cherche, _normalize_title(nu), extra_artists=extra
        )
        if _cle_de_match(m) not in vus
        and certif_du_generique(track.title, track.album, track.release_date, m)
    ]


def _credite(match: dict, exiges: list[str], en_tete=()) -> bool:
    credit = match.get("artist_name", "") or ""
    if exiges and not any(names_match_as_words(n, credit) for n in exiges):
        return False
    tete = _tete_du_credit(credit)
    # Un nom fait de symboles (« ¥$ ») se normalise en rien : l'égalité exacte
    # de la tête le reconnaît (2026-11-24, « CARNIVAL » de ¥$).
    return not en_tete or any(
        n and (names_match_as_words(n, tete) or n.strip().casefold() == tete.strip().casefold())
        for n in en_tete
    )


#: Relations Genius qui font d'une page une VERSION d'une autre.
_RELATIONS_DE_VERSION = ("remix_of", "version_of", "cover_of")


def _interpretes_de_l_original(track: Track, noms=()) -> list[str]:
    """Les interprètes de l'ORIGINAL quand la fiche en est une version que seul
    Genius nomme : relation `remix_of` / `version_of` / `cover_of` vers une page
    au MÊME titre (`cle`), d'un artiste qui n'est pas le nôtre. Kanye « Alors on
    danse » (remix_of Stromae « Alors on danse ») : le titre ne porte aucun
    descripteur, `parse_variant` n'y voit pas la version (2026-10-29)."""
    propre = cle(track.title)
    for rel in track.relationships or []:
        if rel.get("type") not in _RELATIONS_DE_VERSION or cle(rel.get("title")) != propre:
            continue
        interpretes = _noms_du_credit(rel.get("artist"))
        if interpretes and not any(
            names_match_as_words(n, i) for n in noms if n for i in interpretes
        ):
            return interpretes
    return []


def _credite_l_original_seul(match: dict, interpretes: list[str]) -> bool:
    """Le crédit de la certif ne nomme QUE les interprètes de l'original : c'est
    la certif de l'original, pas celle de la version (« STROMAE » ; une certif
    « STROMAE FEAT. KANYE WEST » serait celle du remix)."""
    noms = _noms_du_credit(match.get("artist_name"))
    return bool(noms) and all(any(names_match_as_words(i, n) for i in interpretes) for n in noms)


#: Écart de sortie (jours) au-delà duquel un interprète inconnu désigne un autre
#: enregistrement : le remix de HVME (2020) sur « goosebumps » (2016).
_AUTRE_ENREGISTREMENT_JOURS = 365


def d_un_autre_enregistrement(match: dict, track: Track, noms) -> bool:
    """PUR. Le crédit nomme en tête un interprète que la fiche ne connaît pas ET
    l'organisme déclare une sortie à plus d'un an de la sienne : la certif du remix
    « TRAVIS SCOTT & HVME » allait à l'original (Q7, 2026-12-25, 6 certifs sur 2
    fiches). Les deux preuves : 32 crédits posés à raison nomment quelqu'un que la
    fiche ne connaît pas."""
    declaree = parse_flexible(match.get("release_date"))
    sortie = parse_flexible(track.release_date)
    if declaree is None or sortie is None:
        return False
    if abs((declaree.date() - sortie.date()).days) <= _AUTRE_ENREGISTREMENT_JOURS:
        return False
    connus = [n for n in (*noms, track.primary_artist_name, *(c.name for c in track.credits)) if n]
    return any(
        not any(names_match_as_words(n, tete) or names_match_as_words(tete, n) for n in connus)
        for tete in interpretes_en_tete(match.get("artist_name"))
    )


def titre_nu_du_remix_de_l_invite(track: Track, tracks) -> str | None:
    """PUR. Le titre de l'original, quand la fiche est le seul enregistrement où notre
    artiste figure sous ce titre : un remix où il est INVITÉ (décision utilisateur
    2026-12-25, « Bad Blood (Remix) » de Taylor Swift avec Kendrick Lamar). None si sa
    discographie a l'original du même principal, ou un autre remix qui y prétendrait :
    « (Remix) » tout court passe devant ses dérivés (« (Remix Sped Up) », « (Remix)
    (Taylor's Version) »). Un extrait de DJ mix n'y prétend jamais."""
    principal = track.primary_artist_name
    if not (track.is_featuring and principal and porte_un_remix(track.title)):
        return None
    if segment_de_dj_mix(track.title, track.album):
        return None
    nu = socle_du_titre(track.title)
    if not cle(nu):
        return None
    rivales = [
        t
        for t in tracks
        if t is not track
        and t.primary_artist_name
        and names_match_as_words(principal, t.primary_artist_name)
        and not segment_de_dj_mix(t.title, t.album)
        and cle(socle_du_titre(t.title) or t.title) == cle(nu)
    ]
    le_remix = cle(f"{nu} (Remix)")
    if any(not porte_une_version(t.title) or cle(t.title) == le_remix for t in rivales):
        return None
    return nu if cle(track.title) == le_remix or not rivales else None


def credite_l_invite(credit: str | None, principal: str | None, noms) -> bool:
    """PUR. Le crédit met `principal` en tête et nomme l'un de `noms`."""
    return any(
        names_match_as_words(principal or "", tete) for tete in interpretes_en_tete(credit)
    ) and any(names_match_as_words(n, credit or "") for n in noms if n)


def _certifs_du_remix_de_l_invite(matcher, cherche, extra, track, noms, tracks) -> list[dict]:
    """Les certifs au titre NU dont le crédit met le principal en tête et nomme notre
    artiste derrière : elles sont celles du remix. Une version ne prend sinon jamais
    la certif de l'original."""
    nu = titre_nu_du_remix_de_l_invite(track, tracks)
    if nu is None:
        return []
    trouvees = matcher.get_track_certifications(
        cherche, nu, extra_artists=extra, juge=equivalents_ou_numerotes
    )
    return [
        m
        for m in trouvees
        if cle(m.get("title")) == cle(nu)
        and credite_l_invite(m.get("artist_name"), track.primary_artist_name, noms)
    ]


def _certifs_du_remix_au_meme_credit(matcher, trouvees, track) -> list[dict]:
    """Les certifs au titre NU d'un remix qu'un organisme certifie déjà SOUS SON TITRE,
    au même crédit exact : « GOOSEBUMPS (REMIX) » (SNEP) et « GOOSEBUMPS » (BPI), toutes
    deux de TRAVIS SCOTT & HVME. Le crédit réunit deux interprètes au moins : celui d'un
    seul est aussi celui de l'original. `trouvees` : les certifs déjà au titre du remix."""
    if not porte_un_remix(track.title) or segment_de_dj_mix(track.title, track.album):
        return []
    nu = socle_du_titre(track.title)
    rendu = []
    for noms, credit in credits_du_remix(track.title, trouvees).items():
        for m in matcher.get_track_certifications(credit, nu, juge=equivalents_ou_numerotes):
            meme = cle(m.get("title")) == cle(nu) and cle_du_credit(m.get("artist_name")) == noms
            if meme and m not in rendu:
                rendu.append(m)
    return rendu


def credits_du_remix(titre: str | None, certifs) -> dict[frozenset[str], str]:
    """PUR. Les crédits, à deux interprètes au moins, sous lesquels un organisme certifie
    le remix `titre` SOUS SON TITRE. Une certif au titre nu, à l'un de ces crédits, est du
    remix : la pose et l'audit lisent la même règle."""
    nu = cle(socle_du_titre(titre))
    return {
        cle_du_credit(m.get("artist_name")): m.get("artist_name")
        for m in certifs
        if porte_un_remix(m.get("title"))
        and cle(socle_du_titre(m.get("title"))) == nu
        and len(cle_du_credit(m.get("artist_name"))) > 1
    }


def cle_du_credit(credit: str | None) -> frozenset[str]:
    """PUR. Les interprètes en tête du crédit, sans leur ordre."""
    return frozenset(normalize_name(n) for n in interpretes_en_tete(credit))


def _poser_plus_haute(track: Track) -> None:
    """Champs dérivés de la plus haute certification RÉELLE (jamais un écho)."""
    reelles = track.certs.reelles
    if reelles:
        highest = reelles[0]  # déjà trié par priorité
        track.certs.has = True
        track.certs.level = highest.get("certification", "")
        track.certs.date = highest.get("certification_date", "")
        # Durée d'obtention (écart sortie→certif) de la plus haute certif.
        track.calculate_certification_duration()
    else:
        track.certs.has = False
        track.certs.level = None
        track.certs.date = None
        track.certs.duration_days = None


def _socle_de(version: Track, socles: dict[str, Track], par_id: dict[int, Track]) -> Track | None:
    """Le morceau SOUCHE d'une fiche de version : relation `version_of`/`remix_of`
    (posée à la création), sinon le titre nu de même socle, s'il est unique."""
    for rel in version.relationships or []:
        if rel.get("type") in ("version_of", "remix_of") and rel.get("track_id"):
            socle = par_id.get(rel["track_id"])
            if socle is not None:
                return socle
    socle = socles.get(socle_normalise(version.title))
    if socle is not None and _autre_interprete(version, socle):
        # Le titre seul désigne une REPRISE : le « Bad Blood » des KIDZ BOP recevait
        # l'écho de celui de Taylor Swift (2026-12-25).
        return None
    return socle


def _autre_interprete(a: Track, b: Track) -> bool:
    """Deux fiches dont les principaux n'ont aucun nom en commun."""
    noms_a, noms_b = (
        t.primary_artist_name or (t.artist.name if t.artist else None) for t in (a, b)
    )
    if not noms_a or not noms_b:
        return False
    return not (names_match_as_words(noms_a, noms_b) or names_match_as_words(noms_b, noms_a))


def _rang_de_socle(track: Track) -> int:
    role = (track.secondary_role or "").strip().lower()
    if not role:
        return 0
    return 2 if role in ("cover", "remix", "remixer") else 1


def echos_de_versions(tracks: list[Track]) -> int:
    """Une certification d'une VERSION reste la sienne ; le socle en porte l'ÉCHO.

    Décision utilisateur (2026-09-21) : un live ou un Colors certifié se voit
    sur la fiche de l'original, dans l'Analyse d'album et en pictogramme
    Timeline — sans être compté deux fois. Deux gestes, sur la discographie
    d'un artiste après le rapprochement :

      · le socle NE GARDE PAS une certification dont le titre porte le
        descripteur d'une version qui a SA fiche (le matcher, par mots entiers,
        la lui rattachait aussi — c'est le double compte) ;
      · pour chaque certification RÉELLE d'une fiche de version, le socle reçoit
        une entrée `echo` (`echo_de`, `echo_titre`), écartée de tout compte
        (`Certs.reelles`) et rendue distinctement par les écrans.

    Rend le nombre d'échos posés. Fonction pure sur les objets.
    """
    par_id = {t.id: t for t in tracks if t.id is not None}
    # À titre égal, l'original est la fiche qui porte l'enregistrement de
    # l'artiste, pas un homonyme (e36) : la reprise de Coone « All Of The
    # Lights » passait avant le vrai morceau et recevait les échos du Remix
    # (2026-09-26). Rang : sans rôle secondaire < rôle secondaire < version d'un
    # tiers (reprise, remix) ; l'ordre de la liste départage le reste.
    socles: dict[str, Track] = {}
    for t in sorted(tracks, key=_rang_de_socle):
        if not porte_une_version(t.title):
            socles.setdefault(socle_normalise(t.title), t)
    versions = [t for t in tracks if porte_une_version(t.title)]
    # Repartir de zéro : les échos se recalculent à chaque application.
    for t in tracks:
        if t.certs.echos:
            t.certs.entries = t.certs.reelles
    n = 0
    for version in versions:
        socle = _socle_de(version, socles, par_id)
        if socle is None or socle is version:
            continue
        # Ce que le matcher a posé sur le socle et qui est de CETTE version.
        propres = []
        for e in socle.certs.reelles:
            if meme_version_certifiee(e.get("title"), version.title):
                continue
            propres.append(e)
        socle.certs.entries = propres + socle.certs.echos
        for e in version.certs.reelles:
            echo = dict(e)
            echo["echo"] = True
            echo["echo_de"] = version.id
            echo["echo_titre"] = version.title
            socle.certs.entries.append(echo)
            n += 1
        socle.certs.needs_write = True
        _poser_plus_haute(socle)
    return n


def _exclusivite(tracks: list[Track], sans_certif: frozenset[int] = frozenset()) -> int:
    """Une certif dont le titre est EXACTEMENT celui d'une autre fiche de
    l'artiste n'appartient qu'à elle (CORRECTIFS 1.9) : c'est ce qui départage
    l'original et sa version au descripteur inconnu (« Mr. Rager (Prime Day Show
    x Kid Cudi) » ← « MR RAGER », « Au bout des rêves (Freestyle) »). Rend le
    nombre de fiches qui n'ont plus aucune certification réelle.

    Une fiche qui ne PEUT recevoir aucune certif (`sans_certif` : reprise où
    l'artiste n'est qu'auteur, morceau d'un autre sur son disque — `_qui_chercher`
    rend None) ne prend rien en exclusivité : la reprise de Lissie « Pursuit of
    Happiness » ôtait aux fiches de Kid Cudi les certifs BPI et BRMA du titre,
    que personne ne recevait (2026-11-16, famille d'audit `certif_non_reliee`)."""
    # Le titre exact ne prend que ce que sa fiche PORTE (2026-12-02) : le
    # « Elevators » de Chaos, produit par Outkast, ôtait au « Elevators (Me &
    # You) » d'Outkast la certif qu'il ne recevait pas lui-même (elle crédite
    # Outkast en tête) ; la reprise « Marvin's Room » de Gillio, de même. Une
    # fiche non recalculée (`needs_write` faux) garde sa part : on ne sait pas
    # ce qu'elle porterait.
    portees: dict[str, set | None] = {}
    for t in tracks:
        if not t.title or id(t) in sans_certif:
            continue
        c = cle(t.title)
        if not t.certs.needs_write:
            portees[c] = None
        elif (deja := portees.setdefault(c, set())) is not None:
            deja.update(cle_certif(e) for e in t.certs.entries)

    def prise(e) -> bool:
        if (c := cle(e.get("title"))) not in portees:
            return False
        return portees[c] is None or cle_certif(e) in portees[c]

    perdues = 0
    for track in tracks:
        if not track.certs.needs_write or not track.certs.entries:
            continue
        propre = cle(track.title)
        avant = bool(track.certs.reelles)
        track.certs.entries = [
            e for e in track.certs.entries if cle(e.get("title")) == propre or not prise(e)
        ]
        _poser_plus_haute(track)
        if avant and not track.certs.reelles:
            perdues += 1
    return perdues + _au_titre_equivalent(tracks)


def _generiques_a_la_sortie(tracks: list[Track]) -> int:
    """Une certif au titre GÉNÉRIQUE va à la fiche dont la sortie est celle que
    l'organisme déclare, et les autres la perdent : l'« Outro » de *Destin*
    portait le Diamant de celle de *Jefe* (Ninho, 2026-12-17). Avant
    `_exclusivite`, qui la donnerait au titre nu. Si aucune fiche n'a cette
    sortie, rien ne bouge : la SNEP date de 2023 l'« Interlude » de *Rooftop*
    (SCH), sorti le même jour de 2019. Rend le nombre de fiches qui n'ont plus
    aucune certification réelle."""
    porteurs: dict[tuple, list[tuple[Track, dict]]] = {}
    for t in tracks:
        if not t.certs.needs_write:
            continue
        for e in t.certs.entries:
            if titre_generique(e.get("title")):
                porteurs.setdefault(cle_certif(e), []).append((t, e))
    perdues = 0
    for paires in porteurs.values():
        a_la_date = {
            id(t) for t, e in paires if meme_sortie_declaree(e.get("release_date"), t.release_date)
        }
        if not a_la_date:
            continue
        for t, e in paires:
            if id(t) in a_la_date:
                continue
            t.certs.entries = [x for x in t.certs.entries if x is not e]
            _poser_plus_haute(t)
            perdues += not t.certs.reelles
    return perdues


def _au_titre_equivalent(tracks: list[Track]) -> int:
    """Une MÊME certif sur plusieurs fiches de titres différents : celles dont
    le titre est ÉQUIVALENT au sien (`titres_equivalents`, une autre graphie)
    la gardent seules — « Marvins Room » garde le « MARVIN'S ROOM » de la BPI,
    « Marvin's Room (Third-person narrative) » le perd (2026-12-02). Aucune
    équivalente : toutes la gardent (rien ne départage). Rend le nombre de
    fiches qui n'ont plus aucune certification réelle."""
    porteurs: dict[tuple, list[Track]] = {}
    titres: dict[tuple, str] = {}
    for t in tracks:
        if not t.certs.needs_write or not t.title:
            continue
        for e in t.certs.entries:
            k = cle_certif(e)
            porteurs.setdefault(k, []).append(t)
            titres[k] = e.get("title") or ""
    a_retirer: dict[int, set] = {}
    for k, ps in porteurs.items():
        if len({id(t) for t in ps}) < 2:
            continue
        equivalents = {id(t) for t in ps if titres_equivalents(t.title, titres[k])}
        if equivalents and len(equivalents) < len({id(t) for t in ps}):
            for t in ps:
                if id(t) not in equivalents:
                    a_retirer.setdefault(id(t), set()).add(k)
    perdues = 0
    for t in tracks:
        retirees = a_retirer.get(id(t))
        if not retirees:
            continue
        avant = bool(t.certs.reelles)
        t.certs.entries = [e for e in t.certs.entries if cle_certif(e) not in retirees]
        _poser_plus_haute(t)
        if avant and not t.certs.reelles:
            perdues += 1
    return perdues


def _rang_de_porteur(track: Track, entree: dict) -> tuple:
    """Plus petit = meilleure fiche pour cette certification : certif non
    antérieure à la sortie de la fiche, fiche datée, puis sortie la plus proche
    de celle que l'organisme déclare."""
    sortie = parse_flexible(track.release_date)
    if sortie is None:
        return (1, 2, 0)
    certifiee = parse_flexible(entree.get("certification_date"))
    avant_sortie = 1 if certifiee is not None and certifiee.date() < sortie.date() else 0
    declaree = parse_flexible(entree.get("release_date"))
    if declaree is None:
        return (avant_sortie, 1, 0)
    return (avant_sortie, 0, abs((declaree.date() - sortie.date()).days))


def _homonymes(tracks: list[Track]) -> int:
    """Une MÊME certification sur plusieurs fiches de même titre (`cle`) n'en
    garde qu'une (2026-10-11) : depuis e36 un artiste peut avoir deux pages
    Genius homonymes, et `_exclusivite`, qui raisonne par titre, les laissait
    toutes deux certifiées — Travis « OUTSIDE » (2025) portait le Gold 2024 du
    « outside » de 2016, Kanye « Famous » et « Ghost Town » sans date leurs
    certifs en double. Rang : `_rang_de_porteur` ; à égalité, toutes gardées
    (une fusion à faire, pas un choix à deviner). Pas de refus global d'une
    certif antérieure à la sortie : la date d'une fiche est parfois celle d'une
    compilation (Kid Cudi « Day 'N' Nite », 2020). Rend le nombre de fiches qui
    n'ont plus aucune certification réelle."""
    groupes: dict[tuple, list[tuple[Track, dict]]] = {}
    for t in tracks:
        if not t.certs.needs_write or not t.title:
            continue
        for e in t.certs.reelles:
            k = (cle(t.title), *cle_certif(e), (e.get("artist_name") or "").strip().upper())
            groupes.setdefault(k, []).append((t, e))
    a_retirer: dict[int, list[dict]] = {}
    for porteurs in groupes.values():
        if len({id(t) for t, _ in porteurs}) < 2:
            continue
        meilleur = min(_rang_de_porteur(t, e) for t, e in porteurs)
        for t, e in porteurs:
            if _rang_de_porteur(t, e) != meilleur:
                a_retirer.setdefault(id(t), []).append(e)
    perdues = 0
    for t in tracks:
        retirees = a_retirer.get(id(t))
        if not retirees:
            continue
        avant = bool(t.certs.reelles)
        t.certs.entries = [e for e in t.certs.entries if not any(e is r for r in retirees)]
        _poser_plus_haute(t)
        if avant and not t.certs.reelles:
            perdues += 1
    return perdues


def apply_certifications(
    artist: Artist, tracks: list[Track], matcher, *, alias=(), formations=(), groupes=()
) -> int:
    """Pose `track.certs.entries` depuis le matcher unifié. Les certifs d'ALBUM
    ne se posent plus ici : elles sont portées par le PROJET
    (`certifs_projets.poser`, e72), que l'appelant lance ensuite.

    Matérialise chaque correspondance en `Certification` (frontière typée) puis la
    re-sérialise au format colonne. Renvoie le nombre de morceaux portant au moins
    une certification. Offline (matcher en mémoire), NE PERSISTE PAS.

    `groupes` : accepté pour garder une seule signature d'options avec
    `certifs_projets.poser` (`certifs.options_de_pose`) ; les certifs d'album
    des groupes se cherchent là.
    """
    if not tracks or not artist:
        return 0

    enriched = 0
    echecs = 0
    sans_certif: set[int] = set()  # fiches qui ne cherchent rien (`_exclusivite`)

    for track in tracks:
        if track.via_group:
            # La fiche d'une FORMATION, lue dans la fenêtre d'un membre
            # (`discographie_reunie`) : ses certifs se cherchent au nom de la
            # formation, chez elle. Au nom du membre, rien ne se trouvait, et la
            # liste vide s'écrivait : un run de Big Boi ôtait son Diamant au
            # « Hey Ya! » d'Outkast (2026-12-23). Non recalculée, elle garde sa
            # part dans `_exclusivite`.
            continue
        try:
            title = _normalize_title(track.title)
            cherche, extra, exiges, en_tete = _qui_chercher(track, artist.name, alias, formations)
            if not cherche:
                sans_certif.add(id(track))

            matches = (
                matcher.get_track_certifications(
                    cherche, title, extra_artists=extra, juge=equivalents_ou_numerotes
                )
                if cherche
                else []
            )
            n_du_matcher = len(matches)
            if cherche and (invites := _preuves_du_credit(track, artist.name, alias)):
                matches += [
                    m
                    for m in _certifs_au_sous_titre(
                        matcher, cherche, extra, track, invites, matches
                    )
                    if _nomme_l_artiste(m, track, artist.name, alias)
                ]
            if cherche:
                matches += _certifs_du_generique(matcher, cherche, extra, track, matches)
                matches += _certifs_au_titre_nu(
                    matcher, cherche, track, artist.name, tracks, matches
                )
            du_remix = (
                _certifs_du_remix_de_l_invite(
                    matcher, cherche, extra, track, (artist.name, *alias), tracks
                )
                if cherche
                else []
            )
            du_remix += _certifs_du_remix_au_meme_credit(matcher, matches, track)
            matches += [m for m in du_remix if m not in matches]
            ajoutees = len(matches) > n_du_matcher
            matches = [
                m
                for m in matches
                if _credite(m, exiges, en_tete)
                or (
                    exiges
                    and _credite(m, [], en_tete)
                    and meme_sortie_declaree(m.get("release_date"), track.release_date)
                )
            ]
            # CORRECTIFS 1.9 (2026-10-09) : une certif d'ALBUM ne va jamais sur
            # un morceau (« Trône » prenait le Diamant de l'album), et le titre
            # doit être celui du morceau — le matcher, par mots contenus, n'est
            # qu'un pré-filtre (« Life » ← « TUBA LIFE »).
            matches = [
                m
                for m in matches
                if m.get("category") != "album"
                and (
                    m in du_remix
                    or certif_du_morceau(track.title, m.get("title"))
                    or certif_du_generique(track.title, track.album, track.release_date, m)
                )
                and not remix_d_un_autre(track.title, m.get("title"), m.get("artist_name"))
                and not d_un_autre_enregistrement(m, track, (artist.name, *alias, *formations))
            ]
            if segment_de_dj_mix(track.title, track.album):
                # Le passage d'un DJ mix n'est pas le morceau certifié (« How Many
                # Drinks? [Mixed] », 2023, prenait la certif de 2012 ; Q7).
                matches = [m for m in matches if segment_de_dj_mix(m.get("title"), None)]
            if porte_une_version(track.title):
                # Une VERSION ne prend pas les certifs de l'original : le
                # rapprochement par titre tronqué donnait « DOUBLE PONEY » à
                # « Double Poney (Instrumental) » (315 fiches, 1 023 entrées,
                # 2026-09-26) — puis l'écho les renvoyait sur l'original.
                matches = [m for m in matches if m in du_remix or porte_une_version(m.get("title"))]
            elif interpretes := _interpretes_de_l_original(track, (artist.name, *alias)):
                # Même règle quand seul Genius dit la version : les 9 certifs
                # de Stromae allaient au remix « Alors on danse » de Kanye, dont
                # trois datées avant sa sortie (panneau `certif_date`).
                matches = [m for m in matches if not _credite_l_original_seul(m, interpretes)]
            # Les certifs trouvées par le sous-titre, le générique ou le titre nu
            # s'ajoutent en queue : la première doit rester la première selon LE
            # tri (*Money in the Grave* : RIAA devant SNEP ; F13, 2026-12-22).
            if ajoutees:
                matches = trier_certs(matches)
            entries = [Certification.from_match(m).to_column_dict() for m in matches]
            # Une certification retirée À LA MAIN (panneau « À trancher ») n'est
            # plus rattachée : sans cette mémoire, le matcher la reposerait.
            refusees = certifs_refusees(track)
            track.certs.entries = [e for e in entries if cle_certif(e) not in refusees]
            # Recalculé : `save_track` n'écrit plus ces colonnes, c'est
            # `DataManager.record_pending` qui le fera après le save.
            track.certs.needs_write = True

            _poser_plus_haute(track)
            if track.certs.reelles:
                enriched += 1
        # Les objets de match viennent du matcher : une forme inattendue ne doit
        # pas faire perdre le reste de la discographie.
        except (AttributeError, KeyError, TypeError, ValueError) as e:
            logger.error(f"Erreur enrichissement {track.title}: {e}")
            echecs += 1
            # **On n'écrit RIEN.** Le repli posait deux listes vides avec
            # `needs_write = True`, or `record_certifications` est délibérément
            # AUTORITATIF : il peut retirer. « Recalculé, et vide » était donc
            # indiscernable d'un vrai retrait, et une seule ligne du magasin à
            # la date illisible suffisait à effacer en base les certifications
            # d'un morceau — sans qu'aucun garde-fou ne bronche, puisque
            # l'écriture, elle, réussissait.
            #
            # Une exception est un REFUS DE CONCLURE, jamais un résultat vide :
            # c'est la même règle qu'`indeterminate` côté observabilité. On garde
            # ce qui est en base et on le fait savoir en fin de flux.
            track.certs.needs_write = False

    enriched -= _generiques_a_la_sortie(tracks)
    enriched -= _exclusivite(tracks, frozenset(sans_certif))
    enriched -= _homonymes(tracks)
    if enriched:
        logger.info(f"🏆 {enriched}/{len(tracks)} morceaux enrichis avec certifications")
    if echecs:
        # En ERROR, et en fin de flux : le compte doit être visible même quand
        # le run par ailleurs réussit. Ces morceaux gardent ce qu'ils avaient en
        # base — ils n'ont pas été recalculés, c'est tout, et c'est ce qu'il faut
        # savoir avant de conclure que la discographie est à jour.
        logger.error(
            f"⚠️ {echecs}/{len(tracks)} morceau(x) NON recalculé(s) (forme inattendue "
            "côté matcher) — leurs certifications en base sont conservées telles quelles"
        )
    echos = echos_de_versions(tracks)
    if echos:
        logger.info(f"↩ {echos} écho(s) de certification de version posé(s) sur les socles")
    return enriched
