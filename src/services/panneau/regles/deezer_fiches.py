"""Écarts Deezer : QUELLE fiche porte déjà cette piste ? Recherches pures sur la
discographie, partagées par les règles et par les correcteurs (`revue_auto`).
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from src.services.panneau.modele import ECART_FICHIER_S, ECART_VERSION_S
from src.services.panneau.regles.durees import _durees
from src.utils.seuils_durees import MEME_FICHIER_S
from src.utils.sources_par_id import CATALOGUES
from src.utils.version_descriptors import titre_generique


def fiches_de_l_isrc(isrc: str, disco) -> list:
    """PUR. Les fiches qui portent cet ISRC ; entre des COPIES du même titre
    (discographie réunie : la ligne de l'artiste et celles de ses formations ou
    de leurs membres), celle où l'interprète est l'artiste de la ligne, si elle
    est seule (Tunisiano « Ensemble (Version Avis de tempête) » : la sienne, pas
    celles d'Aketo et de Sniper ; 2026-12-21)."""
    from src.utils.version_descriptors import meme_titre_normalise

    fiches = [t for t in disco if t.isrc and str(t.isrc).upper() == isrc]
    if len(fiches) > 1 and all(meme_titre_normalise(t.title, fiches[0].title) for t in fiches):
        siennes = [t for t in fiches if not t.is_featuring and not t.secondary_role]
        if len(siennes) == 1:
            return siennes
    return fiches


def _famille_de_remix(fam: str | None) -> str | None:
    """« (Remix de B.O.S.S) » est un remix NU pour `famille_de`, « (B.O.S.S.
    Remix) » un remix NOMMÉ : une même famille pour `fiche_de_la_version`, la
    durée départage."""
    return "remix" if fam in ("remix_bare", "remix_named") else fam


def fiche_de_la_version(piste: dict, fiches) -> object | None:
    """PUR. Règle C, décision utilisateur 2026-11-19 : la fiche UNIQUE qui porte
    déjà la version Deezer sous un autre libellé (« J'appuie sur la gâchette
    (B.O.S.S. Remix) » 182 s → « (Remix de B.O.S.S) » 183 s ; « My Medicine
    (Demo) » → « (Demo Version) ») : même titre au descripteur près
    (`titres_equivalents`), même famille, sans page Deezer, sa durée à ± 2 s.
    Une performance exige le même titre normalisé : « Où va la vie? (Live) »
    du *Live au Dôme de Marseille* n'est pas « (Live en Egypt) », à 1 s près."""
    from src.utils.version_descriptors import meme_titre_normalise, titres_equivalents
    from src.utils.version_heritage import famille_de

    titre, duree = piste.get("title"), piste.get("duration")
    fam = famille_de(titre)
    if not duree or fam in (None, "edition"):
        return None
    candidates = [
        t
        for t in fiches
        if titres_equivalents(t.title, titre)
        and _famille_de_remix(famille_de(t.title)) == _famille_de_remix(fam)
        and (fam != "performance" or meme_titre_normalise(t.title, titre))
    ]
    if len(candidates) != 1:
        return None
    t = candidates[0]
    # Le même remixeur NOMMÉ des deux côtés (« (B.O.S.S. Remix) » / « (Remix de
    # B.O.S.S) ») : le même remix, à ± `ECART_VERSION_S` — la seule durée de ces
    # fiches Genius est souvent la recherche YTM par titre, à 3-6 s (5 doublons
    # créés chez NTM le 2026-11-24).
    ecart_max = ECART_VERSION_S if _meme_remixeur_nomme(titre, t.title) else ECART_FICHIER_S
    if t.deezer_id or not t.duration or abs(int(t.duration) - int(duree)) > ecart_max:
        return None
    return t


def _meme_remixeur_nomme(titre_deezer: str, titre_fiche: str) -> bool:
    """PUR. Le remixeur que nomme le titre Deezer est nommé, en mots entiers,
    dans le titre de la fiche."""
    from src.utils.title_matching import names_match_as_words
    from src.utils.version_descriptors import remixeur_du_titre

    remixeur = remixeur_du_titre(titre_deezer)
    return bool(remixeur) and names_match_as_words(remixeur, titre_fiche)


def _duree_lue_par_id(fiche, duree, deezer_id) -> str | None:
    """Le catalogue de la fiche, lu par SON identifiant, qui a `duree` à
    `ECART_FICHIER_S` près — la durée Deezer de la fiche ne compte que si elle
    a une AUTRE page Deezer que la piste jugée (sinon, une durée trouvée au
    titre)."""
    durees = _durees(fiche)
    for s in CATALOGUES:
        if s == "deezer" and (not fiche.deezer_id or int(fiche.deezer_id) == int(deezer_id or 0)):
            continue
        if durees.get(s) and abs(int(durees[s]) - int(duree)) <= ECART_FICHIER_S:
            return s
    return None


def fiche_de_l_edition_de_support(piste: dict, fiches) -> tuple[object, str] | None:
    """PUR. A1 (décision utilisateur 2026-10-31) : la fiche UNIQUE dont la
    piste Deezer est une édition de SUPPORT — même enregistrement sur un autre
    disque (best-of, bande originale, single « Clean »). Deux témoins :
      · l'identité : le même ISRC, sinon le même titre de base
        (`titre_de_base` : ni sous-titre, ni édition de diffusion, ni mention
        de bande originale ; une version n'en a pas) ;
      · la durée : un catalogue de la fiche lu par son identifiant
        (`_duree_lue_par_id`) l'a à ± 2 s.
    Rend `(fiche, preuve)`, ou None (aucune, ou plusieurs : l'humain)."""
    from src.utils.version_descriptors import meme_titre_normalise, titre_de_base

    duree, isrc = piste.get("duration"), str(piste.get("isrc") or "").upper()
    if not duree:
        return None
    par_isrc = [t for t in fiches if isrc and t.isrc and str(t.isrc).upper() == isrc]
    if len(par_isrc) > 1:
        return None
    if par_isrc:
        candidates, preuve = par_isrc, f"ISRC {isrc}"
    else:
        base = titre_de_base(piste.get("title"))
        if not base:
            return None
        # Homonymes au titre de base : la durée lue par ID les départage.
        candidates = [
            t
            for t in fiches
            if not t.secondary_role and meme_titre_normalise(titre_de_base(t.title), base)
        ]
        preuve = f"titre de base « {base} »"
    temoins = [(t, s) for t in candidates if (s := _duree_lue_par_id(t, duree, piste.get("id")))]
    if len(temoins) != 1:
        return None
    fiche, source = temoins[0]
    return fiche, f"{preuve} ; {source} {_durees(fiche)[source]} s pour {duree} s"


def fiche_du_disque_d_un_autre_principal(piste: dict, disque: str | None, disco) -> object | None:
    """PUR. La fiche UNIQUE du disque de la piste au même titre de base, quand
    la base la crédite à un autre principal que Deezer : *Project E.T.*, que
    Genius donne à DJ ESCO et Deezer à Future (6 pistes, 2026-12-21). Le disque
    prouve ce que l'interprète contredit ; une durée connue doit être à
    `ECART_VERSION_S` au plus. Jamais un titre générique."""
    if titre_generique(piste.get("title")):
        return None
    memes = _fiches_au_titre_du_disque(piste, disque, disco)
    duree = piste.get("duration")
    if len(memes) != 1 or not duree:
        return None
    t = memes[0]
    if t.duration and abs(int(t.duration) - int(duree)) > ECART_VERSION_S:
        return None
    return t


def _generique_au_nom_du_disque(titre: str | None, disque: str | None, fiche) -> bool:
    """PUR. « No Pressure Intro » sur *No Pressure* est la fiche « No Pressure »
    de ce disque quand elle n'a pas de page Deezer : Genius nomme cette plage du
    nom du disque (Logic #19125, 175 s des deux côtés, paroles « [Intro: Thalia] »,
    2026-11-06). La durée reste exigée par l'appelant."""
    from src.utils.version_descriptors import meme_titre_normalise

    if fiche.deezer_id or not disque or not meme_titre_normalise(fiche.title, disque):
        return False
    return any(meme_titre_normalise(titre, f"{disque} {mot}") for mot in ("Intro", "Outro"))


def _generique_de_ce_disque(titre_fiche: str | None, piste: dict, disque: str) -> bool:
    """PUR. La fiche porte le titre de la piste — générique ou skit — suivi du
    nom ABRÉGÉ de ce disque, que l'égalité de `titre_sans_son_disque` ne lit pas :
    « Intro (Speakerboxxx) » sur *Speakerboxxx/The Love Below*, « Intro (Got
    Purp? Vol. 2) » sur *Big Boi Presents... Got Purp, Volume 2*, « Intro (on est
    là là volume 2) » sur *On est là là, Vol. 2* (2026-12-21). Jamais un autre
    tome ; la durée et le disque restent exigés par l'appelant."""
    from src.utils.version_descriptors import (
        meme_disque,
        meme_titre_normalise,
        memes_parties_de_disque,
    )

    titre = piste.get("title")
    m = re.match(r"^(.+?)\s*[\(\[]([^()\[\]]+)[\)\]]\s*$", titre_fiche or "")
    if not m or not titre_generique(titre) or not meme_titre_normalise(m[1], titre):
        return False
    return meme_disque(m[2], disque) and memes_parties_de_disque(m[2], disque)


def fiche_du_meme_disque(piste: dict, disque: str | None, fiches) -> object | None:
    """PUR. La fiche UNIQUE de l'artiste qu'est la piste Deezer « absente » :
    du même disque (`meme_disque`), au même titre de base (`titre_de_base` :
    ni sous-titre, ni édition de diffusion — « (From "8 Mile" Soundtrack) »,
    « (Album Version Explicit) » / « (Bonus Track) », l'année que Genius ajoute
    à un skit récurrent, « Em Calls Paul (Skit) [2004] ») et à sa durée
    (± 2 s, la colonne de la fiche). Une version (live, remix…) n'a pas de
    titre de base : jamais (2026-11-02, Eminem : 9 / 16 `deezer_absent`).
    Le titre de base se lit aux lettres masquées près (`meme_titre_de_base` :
    « Da S*** (Album Version) » = « Da Shit ») et sans le nom du disque que
    Genius ajoute à un générique (« Intro (LAX) », `titre_sans_son_disque`) —
    The Game, 2026-11-03. Le générique au nom du disque est la plage-titre sans
    page Deezer (`_generique_au_nom_du_disque`, 2026-11-06)."""
    from src.utils.version_descriptors import (
        meme_disque,
        meme_titre_de_base,
        titre_de_base,
        titre_sans_son_disque,
    )

    base, duree = titre_de_base(piste.get("title")), piste.get("duration")
    if not base or not duree or not disque:
        return None
    candidates = [
        t
        for t in fiches
        if meme_disque(t.album, disque)
        and (
            meme_titre_de_base(
                titre_sans_son_disque(
                    t.title, t.album, str(t.release_date)[:4] if t.release_date else None
                ),
                piste.get("title"),
            )
            or _generique_au_nom_du_disque(piste.get("title"), disque, t)
            or _generique_de_ce_disque(t.title, piste, disque)
        )
        and t.duration
        and abs(int(t.duration) - int(duree)) <= ECART_FICHIER_S
    ]
    return candidates[0] if len(candidates) == 1 else None


def _fiches_au_titre_du_disque(piste: dict, disque: str | None, fiches) -> list:
    """PUR. Les fiches de `disque` au titre de base de la piste."""
    from src.utils.version_descriptors import (
        meme_disque,
        meme_titre_de_base,
        titre_de_base,
        titre_sans_son_disque,
    )

    if not disque or not titre_de_base(piste.get("title")):
        return []
    return [
        t
        for t in fiches
        if meme_disque(t.album, disque)
        and (
            meme_titre_de_base(
                titre_sans_son_disque(
                    t.title, t.album, str(t.release_date)[:4] if t.release_date else None
                ),
                piste.get("title"),
            )
            or _generique_de_ce_disque(t.title, piste, disque)
        )
    ]


def _racine_generique(titre: str | None) -> str:
    """PUR. Le mot générique d'un titre, sans son numéro ni le nom du disque
    (« Interlude 2 (HLM Rezidants) » → « interlude »), vide si le titre n'est
    pas générique."""
    from src.utils.title_matching import normalize_title
    from src.utils.version_descriptors import titre_generique

    if not titre or not titre_generique(re.sub(r"\s*[\(\[].*$", "", titre)):
        return ""
    sans = normalize_title(re.sub(r"\s*[\(\[].*$", "", titre))
    return re.sub(r"[\s\d]+$", "", sans).strip()


def fiche_de_la_place_restante(piste: dict, album: dict, ctx) -> object | None:
    """La fiche UNIQUE sans place d'un disque dont toutes les autres places
    sont tenues, pour la piste générique de la place restante (2026-12-09,
    Dicidens : « Interlude » piste 12, 48 s, que Deezer écrit sans le « 2 » de
    « Interlude 2 (HLM Rezidants) », 49 s). Exige : un disque à un seul CD,
    chaque autre place tenue par une fiche de l'artiste sur ce disque, une
    seule fiche du disque sans place, au même mot générique, à ± 2 s."""
    from src.utils.version_descriptors import meme_disque

    if ctx is None:
        return None
    disque, place = album.get("title"), piste.get("position")
    total, duree = album.get("nb_tracks"), piste.get("duration")
    racine = _racine_generique(piste.get("title"))
    if not (disque and place and total and duree and racine) or (piste.get("disk") or 1) != 1:
        return None
    positions = ctx.positions or {}
    tenues, sans_place = set(), []
    for t in ctx.disco:
        # Une place se lit sur la PARUTION : l'album affiché d'une fiche peut
        # être un autre support (maxi vinyle des pistes de *HLM Rezidants*).
        places = {
            p["track_number"]
            for p in positions.get(t.id, ())
            if meme_disque(p.get("title"), disque) and (p.get("disc_number") or 1) == 1
        }
        if places:
            tenues |= places
        elif meme_disque(t.album, disque):
            sans_place.append(t)
    if place in tenues or tenues != set(range(1, int(total) + 1)) - {int(place)}:
        return None
    candidates = [t for t in sans_place if _racine_generique(t.title) == racine]
    if len(candidates) != 1:
        return None
    t = candidates[0]
    if not t.duration or abs(int(t.duration) - int(duree)) > ECART_FICHIER_S:
        return None
    return t


def fiche_sans_duree_du_disque(piste: dict, disque: str | None, fiches) -> object | None:
    """PUR. La fiche UNIQUE de son disque à ce titre de base, qui n'a ni durée
    ni ID Deezer : rien ne s'oppose à la piste, qui les lui apporte (Souffrance,
    *Noctambus*, 2026-11-04 : 11 / 21 `deezer_absent`). Sauf si les paroles
    Genius ne tiennent pas dans la piste : c'en est une coupe
    (`edition_du_meme_disque`)."""
    from src.utils.duree_youtube import trop_courte_pour_les_paroles

    memes = _fiches_au_titre_du_disque(piste, disque, fiches)
    duree = piste.get("duration")
    if len(memes) != 1 or not duree:
        return None
    t = memes[0]
    if t.duration or t.deezer_id or trop_courte_pour_les_paroles(duree, t.lyrics.text):
        return None
    return t


def edition_du_meme_disque(piste: dict, disque: str | None, fiches) -> object | None:
    """PUR. La fiche UNIQUE de son disque à ce titre de base, que la piste ne
    peut pas renseigner : une AUTRE durée (Souffrance, *Noctambus* : « Pangolin
    ( 2020 ) » 122 s, fiche 149 s, le single), ou trop courte pour ses paroles.
    Une ÉDITION, avec SA durée (décision 2026-10-19), pas une fiche. Jamais un
    titre générique."""
    from src.utils.duree_youtube import trop_courte_pour_les_paroles
    from src.utils.version_descriptors import titre_generique

    memes = _fiches_au_titre_du_disque(piste, disque, fiches)
    duree = piste.get("duration")
    if len(memes) != 1 or not duree or titre_generique(piste.get("title")):
        return None
    t = memes[0]
    if t.duration:
        return t if abs(int(t.duration) - int(duree)) > ECART_FICHIER_S else None
    return t if t.deezer_id or trop_courte_pour_les_paroles(duree, t.lyrics.text) else None


#: Mots d'un titre de piste qui ne nomment pas le morceau : la place dans le
#: disque, la mention de support, l'invité, la version (jugée par sa famille).
_MOTS_DE_PLACE = frozenset(
    [
        "intro",
        "outro",
        "interlude",
        "interude",
        "skit",
        "medley",
        "bonus",
        "track",
        "prelude",
        "freestyle",
        "feat",
        "ft",
        "with",
        "the",
        "and",
        "et",
        "de",
        "la",
        "le",
        "les",
        "version",
        "live",
        "remix",
        "rmx",
        "edit",
        "mix",
        "instrumental",
        "instrumentale",
        "remaster",
        "remastered",
        "remasterise",
        "acoustic",
        "acoustique",
        "cappella",
        "acapella",
        "accapella",
        "chopped",
        "screwed",
        "crewed",
        "slowed",
        "sped",
    ]
)


def _mots_du_titre(titre: str | None) -> set[str]:
    """PUR. Les mots d'un titre, sans casse, accents ni élision d'une lettre."""
    from src.utils.title_matching import normalize_title

    texte = (titre or "").replace("×", "x")
    texte = re.sub(r"\((?:feat|ft|with)\b[^()]*\)", " ", texte, flags=re.IGNORECASE)
    # Mot par mot : `normalize_title` colle un numéro à ce qui le précède.
    mots = {re.sub(r"[^\w$]+", "", normalize_title(m)) for m in re.split(r"[\s'’/(),-]+", texte)}
    return {m for m in mots if len(m) > 1}


def _mots_propres(titre: str | None) -> set[str]:
    """PUR. Les mots qui NOMMENT le morceau, sans la place ni la version."""
    return _mots_du_titre(titre) - _MOTS_DE_PLACE


def _titres_aux_mots_pres(titre: str, autre: str, disque: str) -> bool:
    """PUR. Deux titres d'un même disque se disent la même plage : les mots qui
    nomment le morceau — sans la place (« Intro ») ni le nom du disque — sont
    tous dans l'autre titre (« Bois d'Arcy - Adaptation du titre San Francisco »
    / « Bois d'Arcy », « The Warm Up - "Ladies" » / « Ladies »), ou s'écrivent à
    une coquille près (« Amhrán » / « Ahmrán »). Rien d'autre que le nom du
    disque et la place : les mots entiers doivent être les mêmes (« Aller retour
    (Intro) » / « Intro (Aller-Retour) »). Même version des deux côtés."""
    from src.utils.version_heritage import famille_de

    if famille_de(titre) != famille_de(autre):
        return False
    a, b = _mots_propres(titre), _mots_propres(autre)
    if a and a == b:
        return True
    pa, pb = a - _mots_du_titre(disque), b - _mots_du_titre(disque)
    if not pa or not pb:
        return False
    if pa <= pb or pb <= pa:
        return True
    ta, tb = " ".join(sorted(pa)), " ".join(sorted(pb))
    return min(len(ta), len(tb)) >= 6 and SequenceMatcher(None, ta, tb).ratio() >= 0.85


def fiche_du_disque_aux_mots_pres(piste: dict, disque: str | None, fiches) -> object | None:
    """PUR. La fiche UNIQUE du même disque, SANS page Deezer, à la durée de la
    piste (± 2 s), dont le titre a les mêmes mots (`_titres_aux_mots_pres`) :
    Deezer y ajoute une mention que le titre de base ne lit pas (2026-12-21 :
    J. Cole « The Warm Up - "Knock Knock" », Little Simz « Morning w/ Swooping
    Duck », Sefyu « Qui Suis-Je + Interlude »). Deux fiches possibles, ou une
    fiche qui a déjà sa page Deezer : l'humain."""
    from src.utils.version_descriptors import meme_disque

    titre, duree = piste.get("title"), piste.get("duration")
    if not titre or not duree or not disque:
        return None
    candidates = [
        t
        for t in fiches
        if not t.deezer_id
        and t.duration
        and abs(int(t.duration) - int(duree)) <= ECART_FICHIER_S
        and meme_disque(t.album, disque)
        and _titres_aux_mots_pres(titre, t.title, disque)
    ]
    return candidates[0] if len(candidates) == 1 else None


#: Les mots qui disent la PLACE d'un générique, lui-même sans nom.
_PLACES = frozenset({"intro", "introduction", "outro", "interlude", "prelude", "skit"})


def _generiques_du_disque(piste: dict, disque: str | None, fiches) -> list:
    """PUR. Les fiches SANS page Deezer du même disque (même tome) à la place de
    la piste générique nue : « Intro Moonrock », « Outro + Bonus » pour
    « Intro », « Outro »."""
    from src.utils.version_descriptors import meme_disque, memes_parties_de_disque

    places = _mots_du_titre(piste.get("title")) & _PLACES
    if not places or _mots_propres(piste.get("title")) or not disque:
        return []
    return [
        t
        for t in fiches
        if not t.deezer_id
        and meme_disque(t.album, disque)
        and memes_parties_de_disque(t.album, disque)
        and places <= _mots_du_titre(t.title)
    ]


def fiche_generique_du_disque(piste: dict, disque: str | None, fiches) -> object | None:
    """PUR. La page Genius qu'est le générique d'un disque quand elle y ajoute le
    nom du disque sans parenthèses (« Intro Moonrock », « Outro Sexe, Violence,
    Rap & Flooze » de Busta Flex, 2026-12-21) : seule à cette place, sans page
    Deezer, à la durée de la piste ou sans durée. Rien d'autre dans son titre que
    l'année de sa sortie (« Intro (2020) »)."""
    from src.utils.duree_youtube import trop_courte_pour_les_paroles

    duree = piste.get("duration")
    candidates = _generiques_du_disque(piste, disque, fiches)
    if len(candidates) != 1 or not duree:
        return None
    t = candidates[0]
    reste = _mots_propres(t.title) - _mots_du_titre(disque) - _mots_du_titre(t.album)
    if reste - {str(t.release_date)[:4]} or "bonus" in _mots_du_titre(t.title):
        return None
    if t.duration:
        return t if abs(int(t.duration) - int(duree)) <= ECART_FICHIER_S else None
    return None if trop_courte_pour_les_paroles(duree, t.lyrics.text) else t


def fiche_de_la_prise(piste: dict, disque: str | None, disco) -> object | None:
    """PUR. La fiche UNIQUE que porte déjà ce disque pour cette prise, à ± 2 s :
    « X (Version <disque>) » créée depuis une autre page du même disque, ou le
    morceau sous une autre graphie (`_deja_sur_le_disque`). La seconde page Deezer
    est la même plage (Outkast « Aquemini » de *Big Boi & Dre Present…*, 282 s,
    deux ISRC : #52260 ; Swift Guad « Maman pleure pas » = « … (Version 2011) ») :
    à rattacher, au lieu de rester à l'humain (2026-12-21)."""
    from src.utils.version_descriptors import (
        meme_disque,
        titre_de_la_prise_du_disque,
        titres_equivalents,
    )

    titre, duree = piste.get("title"), piste.get("duration")
    if not titre or not duree or not disque or titre_generique(titre):
        return None
    complet = titre_de_la_prise_du_disque(titre, disque, autre_enregistrement=True)
    candidates = [
        t
        for t in disco
        if t.duration
        and abs(int(t.duration) - int(duree)) <= ECART_FICHIER_S
        and meme_disque(t.album, disque)
        and (
            (
                complet
                and titres_equivalents(t.title, complet)
                and not titres_equivalents(t.title, titre)
            )
            or _deja_sur_le_disque(piste, disque, [t])
        )
    ]
    return candidates[0] if len(candidates) == 1 else None


def _deja_sur_le_disque(piste: dict, disque: str | None, disco) -> bool:
    """PUR. Une fiche de l'artiste est déjà sur ce disque, à ± 2 s de la piste,
    au même morceau sous une autre graphie : la prise y est déjà — rien ne se
    crée, l'humain. Constaté le 2026-12-03 sur les créations du premier passage :
    Swift Guad « Hip Hop Fat » = « Hip Hop Fat 2.0 » (*Hécatombe 2.0*), « Maman
    pleure pas » = « … (Version 2011) », Kendrick « IAM » = « I Am (Interlude) »,
    MC Solaar « Carpe Diem » = « Carpe Diem (2024) ». La durée seule ne suffit
    pas : sur un disque de vingt pistes, d'autres morceaux tombent à ± 2 s."""
    from src.utils.title_matching import normalize_title
    from src.utils.version_descriptors import meme_disque, socle_normalise, titre_de_base

    duree, titre = piste.get("duration"), piste.get("title")
    if not duree or not disque or not titre:
        return False
    cle = re.sub(r"\W", "", normalize_title(titre))
    if not cle:
        return False
    motif = re.compile(re.escape(cle) + r"\d*")

    def meme_morceau(autre: str) -> bool:
        formes = (normalize_title(titre_de_base(autre) or ""), socle_normalise(autre))
        return any(f and motif.fullmatch(re.sub(r"\W", "", f)) for f in formes)

    return any(
        t.duration
        and abs(int(t.duration) - int(duree)) <= MEME_FICHIER_S
        and t.album
        and meme_disque(t.album, disque)
        and meme_morceau(t.title)
        for t in disco
    )


#: Disques Deezer où un générique propre se CRÉE (règle C (2)) : un album ou
#: un EP ; un single ou une compilation ne fait que s'y rattacher.
TYPES_DU_DISQUE_D_ORIGINE = ("album", "ep")


def _meme_plage(titre: str, duree, autre_titre: str | None, autre_duree, disque=None) -> bool:
    """PUR. Le même titre générique (au nom du disque près, `titre_sans_son_disque`)
    à ± 2 s."""
    from src.utils.version_descriptors import meme_titre_de_base, titre_sans_son_disque

    return bool(
        duree
        and autre_duree
        and abs(int(duree) - int(autre_duree)) <= ECART_FICHIER_S
        and meme_titre_de_base(titre_sans_son_disque(autre_titre, disque), titre)
    )


def _plage_titre_sans_page_deezer(fiche, disque: str | None) -> bool:
    """PUR. La fiche du disque qui porte son nom, sans page Deezer : Genius
    nomme parfois ainsi l'intro du disque (`_generique_au_nom_du_disque`)."""
    from src.utils.version_descriptors import meme_disque, meme_titre_normalise

    return bool(
        disque
        and not fiche.deezer_id
        and meme_disque(fiche.album, disque)
        and meme_titre_normalise(fiche.title, disque)
    )


def _date_du_disque(album: dict) -> str:
    return str(album.get("release_date") or "")


def generique_du_disque_le_plus_ancien(piste: dict, album: dict, fiches, absentes) -> tuple:
    """PUR. Règle C (2), décision utilisateur 2026-11-19 : le générique
    (« Intro », « Outro », « Interlude ») « absent » d'un disque propre.
      · une fiche UNIQUE de l'artiste a cette plage (même titre, ± 2 s) et une
        date de sortie qui n'est pas après celle du disque : la compilation
        (ou la réédition) s'y rattache → `("rattacher", fiche)` ;
      · aucune fiche, et le disque est l'album ou l'EP le plus ANCIEN parmi
        ceux qui portent la plage « absente » (`absentes` : les écarts de
        l'artiste) : la fiche se crée sur lui → `("creer", None)` ;
      · sinon (plusieurs fiches, dates égales ou inconnues, disque plus
        récent en attente de la création) → `(None, None)`.
    La base ne marque pas les compilations : l'ordre des dates en tient lieu."""
    titre, duree, date = piste.get("title"), piste.get("duration"), _date_du_disque(album)
    if not duree or not date:
        return None, None
    memes = [t for t in fiches if _meme_plage(titre, duree, t.title, t.duration, t.album)]
    if memes:
        if len(memes) != 1 or memes[0].release_date is None:
            return None, None
        fiche = memes[0]
        # Chaîne ou datetime selon le chemin de chargement : l'ISO se compare.
        if str(fiche.release_date)[:10] > date[:10]:
            return None, None
        return "rattacher", fiche
    if album.get("record_type") not in TYPES_DU_DISQUE_D_ORIGINE:
        return None, None
    if any(_plage_titre_sans_page_deezer(t, album.get("title")) for t in fiches):
        # Keny Arkana, *État d'urgence* : la fiche « État d'urgence » (clip de
        # 60 s) est peut-être cette « Intro » de 88 s — l'humain.
        return None, None
    soeurs = [
        e
        for e in absentes
        if (e.get("album") or {}).get("id") != album.get("id")
        and _meme_plage(
            titre,
            duree,
            (e.get("piste") or {}).get("title"),
            (e.get("piste") or {}).get("duration"),
        )
    ]
    autres_dates = [_date_du_disque(e.get("album") or {}) for e in soeurs]
    if any(not d or d <= date for d in autres_dates):
        return None, None
    return "creer", None
