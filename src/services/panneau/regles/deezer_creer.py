"""Écarts Deezer : la piste est un AUTRE enregistrement, qui aura sa fiche."""

from __future__ import annotations

import re
from collections.abc import Callable

from src.services.panneau.modele import (
    ECART_FICHIER_S,
    ECART_VERSION_S,
    FAMILLES_JAMAIS_MENTION_DE_SUPPORT,
    Arbitrage,
)
from src.services.panneau.regles.deezer_credits import credits_de_complaisance
from src.services.panneau.regles.deezer_fiches import (
    _deja_sur_le_disque,
    _fiches_au_titre_du_disque,
    _generiques_du_disque,
    _mots_propres,
    _titres_aux_mots_pres,
    generique_du_disque_le_plus_ancien,
)
from src.utils.version_descriptors import titre_d_original, titre_generique


def _disque_tout_entier_de_la_famille(album_id, fam: str, lire_album: Callable | None) -> bool:
    """R2 (décision utilisateur 2026-11-13) : TOUTES les pistes du disque Deezer
    sont de la famille `fam` (« Projet Purrp Beam » d'Ocho : 11 pistes « …
    (Chopped & $crewed) », le titre du disque ne le dit pas). Illisible : non."""
    from src.utils.version_heritage import famille_de

    if lire_album is None or not album_id:
        return False
    pistes = lire_album(int(album_id)) or []
    return bool(pistes) and all(famille_de(p.get("title")) == fam for p in pistes)


def _version_d_un_disque_de_versions(
    cas, ctx, lire_album: Callable | None = None
) -> Arbitrage | None:
    """DA1 (décision utilisateur 2026-10-31) : la piste d'un disque d'un TIERS
    qui est tout entier une version (« LM$ (Chopped & $crewed) » d'Ocho, C&S de
    l'album de Freeze Corleone), sans page Genius, de la même famille que son
    disque et version d'une fiche connue de l'artiste (`socle_id`), devient une
    fiche SECONDAIRE : version de l'original (relation `version_of`, posée par
    `creer_lignes`), ses streams jamais sommés à ceux de l'original — comme les
    15 fiches C&S de Freeze déjà créées. Instrumental et a cappella aussi
    (règle C, décision utilisateur 2026-11-19, qui lève DV1 : une version qui
    peut avoir des streams est une fiche ; l'étape identité lui pose son ID
    Spotify) — sans le garde de la durée du socle : leur libellé n'est jamais
    une mention de support, et leur durée est d'ordinaire celle du socle.

    A1 (décision utilisateur 2026-10-31) : le même geste pour la version
    Deezer (`deezer_version` : live, remix, démo, mix) d'une fiche sur un
    disque de l'artiste, quand aucune fiche ne la porte déjà — ni par son
    ISRC, ni par son titre (même version), ni comme édition d'une fiche
    (`titre_sans_edition`, le « (Remix) (Album Version Explicit) » d'une
    fiche de remix) — et que sa durée n'est pas celle du socle (± 2 s : une
    autre prise a sa durée ; à la même, un libellé de version peut être une
    mention de support)."""
    from src.utils.version_descriptors import titre_sans_edition, titres_equivalents
    from src.utils.version_heritage import famille_de

    if cas.detecteur not in ("deezer_apparition", "deezer_version"):
        return None
    ecart = (cas.preuves or {}).get("ecart") or {}
    if ecart.get("genius") or not ecart.get("socle_id"):
        return None
    socle = next((t for t in ctx.disco if t.id == ecart["socle_id"]), None) if ctx else None
    if socle is None:
        return None
    piste = ecart.get("piste") or {}
    titre = piste.get("title") or cas.morceau
    album = (ecart.get("album") or {}).get("title") or ""
    fam = famille_de(titre)
    if fam in (None, "edition"):
        return None
    if cas.detecteur == "deezer_apparition":
        album_id = (ecart.get("album") or {}).get("id")
        if famille_de(album) != fam and not _disque_tout_entier_de_la_famille(
            album_id, fam, lire_album
        ):
            return None
        sens = "disque de versions d'un tiers"
    else:
        isrc, duree = str(piste.get("isrc") or "").upper(), piste.get("duration")
        if not duree:
            return None
        # Une mention de support (« (Live) [Bonus Track] ») sur une prise qui
        # n'en est jamais une : la version se juge aussi sous le titre sans
        # elle (règle C, 2026-11-19). Sur un remix (« Shake That (Remix) (Album
        # Version Explicit) »), c'est l'édition d'une autre fiche : l'humain.
        sans_mention = titre_sans_edition(titre)
        if sans_mention is not None and fam not in FAMILLES_JAMAIS_MENTION_DE_SUPPORT:
            return None
        titres = {titre, sans_mention or titre}
        if any(
            # Le même MORCEAU dans la même version : `meme_version` ne jugeait que
            # le descripteur — « Crack Music (Live at Abbey Road Studios) »
            # écartait « Dreams (Live from Dublin Version) » (The Game, 2026-11-03).
            (isrc and t.isrc and str(t.isrc).upper() == isrc)
            or any(titres_equivalents(t.title, x) for x in titres)
            for t in ctx.disco
        ):
            return None
        meme_duree = socle.duration and abs(int(socle.duration) - int(duree)) <= ECART_FICHIER_S
        if meme_duree and fam not in FAMILLES_JAMAIS_MENTION_DE_SUPPORT:
            return None
        sens = "aucune fiche ne la porte"
    return Arbitrage(
        f"créer la fiche secondaire (version d'une fiche, {sens})",
        "deezer_appliquer",
        f"« {album} » ({fam}) ; version de « {socle.title} »",
        regle="deezer.version_disque_de_versions",
    )


def _une_fiche_ressemble(titre: str, duree, disque: str, fiches) -> bool:
    """PUR. Une fiche pourrait être cette piste : mêmes mots dans la même version
    (mots du disque compris) ; mêmes mots à la même durée, quand une version a
    d'ordinaire la sienne (« Atmosphère suspecte Rmx », 58 s, et la fiche
    « Atmosphère suspecte », 58 s) ; ou fiche du disque sans page Deezer, à sa
    durée, ou sans durée ni titre qui la nomme. Créer ferait alors peut-être un
    doublon : l'humain."""
    from src.utils.version_descriptors import meme_disque
    from src.utils.version_heritage import famille_de

    duree_du_socle = famille_de(titre) in FAMILLES_JAMAIS_MENTION_DE_SUPPORT
    for t in fiches:
        meme_duree = bool(
            t.duration and duree and abs(int(t.duration) - int(duree)) <= ECART_FICHIER_S
        )
        if _titres_aux_mots_pres(titre, t.title, ""):
            return True
        if meme_duree and not duree_du_socle and _mots_propres(titre) == _mots_propres(t.title):
            return True
        if t.deezer_id or not meme_disque(t.album, disque):
            continue
        if meme_duree or (not t.duration and not _mots_propres(t.title)):
            return True
    return False


def _remix_a_confondre(piste: dict, album: dict, fiches) -> bool:
    """PUR. Le remix (C&S, version…) du disque d'un tiers pourrait être une fiche
    connue. Les erreurs passées ne sont pas des créations — aucune des fiches de
    remix nées chez un tiers n'a été défaite — mais l'ID d'un remix posé sur la
    page d'un AUTRE (« In Common », « Alors on danse », « Versace ») : le doute
    est donc sur le remix, pas sur la participation (décision utilisateur
    2026-12-22, qui rouvre celle du 2026-10-31).

    À confondre : une compilation (« Various Artists » : ses apparitions vont à
    l'humain, 2026-12-09) ; un autre remix du même morceau, sauf deux remixeurs
    NOMMÉS différents à plus de 2 s ; l'original à la même durée, sauf un
    remixeur nommé (une mention de support, sinon)."""
    from src.services.ecarts_deezer import ID_VARIOUS_ARTISTS
    from src.utils.version_descriptors import socle_normalise
    from src.utils.version_heritage import famille_de

    if album.get("artist_id") == ID_VARIOUS_ARTISTS:
        return True
    titre, duree = piste.get("title") or "", piste.get("duration")
    if not duree:
        return True
    nomme, socle = famille_de(titre) == "remix_named", socle_normalise(titre)
    for t in fiches:
        if socle_normalise(t.title) != socle:
            continue
        fam = famille_de(t.title)
        meme_duree = not t.duration or abs(int(t.duration) - int(duree)) <= ECART_FICHIER_S
        if fam in (None, "edition", "montage"):
            if t.duration and meme_duree and not nomme:
                return True
        elif fam not in FAMILLES_JAMAIS_MENTION_DE_SUPPORT:
            deux_remixeurs = nomme and fam == "remix_named"
            if not deux_remixeurs or meme_duree:
                return True
    return False


def _piste_nommee_sans_fiche(cas, ctx, ids_artiste: set) -> Arbitrage | None:
    """La piste NOMMÉE qu'aucune fiche ne porte, au titre que la prudence de
    `titre_d_original` écartait (« Papa Doc (Interlude) », « Damiani # Mozart
    Skit », « C ma Flex Tape (Instrumental) ») : la fiche se crée,
      · sur un disque PROPRE : un disque de l'artiste récupère TOUTES ses pistes
        (principe fondateur) ;
      · sur le disque d'un tiers, si Deezer crédite l'artiste par SON
        identifiant, sans crédits de complaisance : une piste sans version, un
        instrumental ou une a cappella (règle C : *Curio : The Instrumentals*
        d'AllttA chez 20Syl), un remix qu'aucune fiche ne fait confondre
        (`_remix_a_confondre`).
    Jamais un titre générique nu, un titre joint (« A / B »), un ISRC de la base,
    ni une édition de diffusion ; une fiche qui ressemble va à l'humain
    (`_une_fiche_ressemble`). 2026-12-21."""
    from src.utils.contenants import parties_du_titre
    from src.utils.version_descriptors import titre_sans_edition
    from src.utils.version_heritage import famille_de

    if ctx is None or cas.detecteur not in (
        "deezer_absent",
        "deezer_album_absent",
        "deezer_apparition",
    ):
        return None
    ecart = (cas.preuves or {}).get("ecart") or {}
    piste, album = ecart.get("piste") or {}, ecart.get("album") or {}
    titre, disque = piste.get("title") or "", album.get("title") or ""
    noms = _mots_propres(titre)
    # « € ( 2017 ) » : une année ne nomme rien ; « … - Commentary » : l'artiste
    # commente son disque, ce n'est pas un morceau (décision à l'utilisateur).
    if all(m.isdigit() for m in noms) or "commentary" in noms or parties_du_titre(titre):
        return None
    if titre_sans_edition(titre) is not None or famille_de(titre) in ("edition", "montage"):
        return None
    if _une_fiche_ressemble(titre, piste.get("duration"), disque, [*ctx.disco, *ctx.desactivees]):
        return None
    if cas.detecteur == "deezer_apparition":
        fam = famille_de(titre)
        if (
            fam is not None
            and fam not in FAMILLES_JAMAIS_MENTION_DE_SUPPORT
            and _remix_a_confondre(piste, album, [*ctx.disco, *ctx.desactivees])
        ):
            return None
        contributeurs = piste.get("contributors") or []
        if not any(cid in ids_artiste for cid, _ in contributeurs) or credits_de_complaisance(
            titre,
            [nom for _, nom in contributeurs],
            piste.get("artist_name") or album.get("artist_name"),
        ):
            return None
        sens = f"créditée à l'artiste sur le disque de {album.get('artist_name')}"
    elif album.get("artist_id") in ids_artiste:
        sens = "d'un disque de l'artiste"
    else:
        return None
    return Arbitrage(
        f"piste nommée {sens}, qu'aucune fiche ne porte : créer la fiche",
        "deezer_appliquer",
        f"« {titre} » {piste.get('duration')} s de « {disque} »",
        regle="deezer.nommee_sans_fiche",
    )


def _piste_nue_d_un_disque_live(cas) -> bool:
    """La piste d'un disque LIVE (MusicBrainz, e64, ou le titre du disque)
    au titre sans version : Deezer omet « (Live) » (*Le tour de la question*
    de MC Solaar, 2026-11-02 : 7 pistes `deezer_absent` qu'une règle aurait
    créées ou rattachées au titre des fiches studio). Ni fiche, ni lien par
    règle : l'humain (`studio_sur_disque_live`)."""
    from src.utils.deezer_identity import album_live
    from src.utils.version_descriptors import disque_live, porte_une_version

    ecart = (cas.preuves or {}).get("ecart") or {}
    album = ecart.get("album") or {}
    if not disque_live(album.get("title"), live=album_live({"album": album})):
        return False
    return not porte_une_version((ecart.get("piste") or {}).get("title") or cas.morceau)


def _autre_enregistrement_d_un_disque_live(
    cas, ctx, isrcs_connus: dict, ids_artiste: set = frozenset()
) -> Arbitrage | None:
    """La piste au titre NU d'un disque live (MusicBrainz, e64, ou le titre du
    disque) ou acoustique, que le classement dit AUTRE ENREGISTREMENT de la
    fiche au même titre (`ecarts_deezer.autre_enregistrement` : autre ISRC,
    plus de 10 s d'écart) : la prise du disque, fiche secondaire au titre
    COMPLÉTÉ « X (Live) » / « X (Acoustic) » (`Ecart.titre_a_creer`), version
    de l'original (décision utilisateur 2026-11-26 : Everlast *Gampel 2004* et
    *The Life Acoustic*, Oxmo *Black Tour Desperado*, NTM « Come Again »).
    Sur un disque de l'ARTISTE (`ids_artiste`) ni live ni acoustique, la
    prise devient « X (Version <disque>) » (décision utilisateur 2026-12-03 :
    25 prises de mixtape reprises sur les compilations de Swift Guad) ; sur
    celui d'un tiers, l'humain.
    Une fiche qui porte déjà ce titre, ou l'ISRC connu de la base : l'humain."""
    from src.services.ecarts_deezer import page_propre_a_la_version
    from src.utils.deezer_identity import album_live
    from src.utils.version_descriptors import titre_de_la_prise_du_disque, titres_equivalents

    if cas.detecteur != "deezer_version" or ctx is None:
        return None
    ecart = (cas.preuves or {}).get("ecart") or {}
    piste, album = ecart.get("piste") or {}, ecart.get("album") or {}
    if not any(str(m).startswith("autre enregistrement") for m in ecart.get("motifs") or ()):
        return None
    socle = next((t for t in ctx.disco if t.id == ecart.get("socle_id")), None)
    # Une page Genius à elle (pas celle de l'original) : l'humain.
    if socle is None or page_propre_a_la_version(ecart.get("genius"), socle) is not None:
        return None
    titre = piste.get("title") or cas.morceau
    complet = titre_de_la_prise_du_disque(
        titre,
        album.get("title"),
        live=album_live({"album": album}),
        autre_enregistrement=album.get("artist_id") in ids_artiste
        and _prise_d_une_compilation(titre, album.get("title"), socle),
    )
    isrc = str(piste.get("isrc") or "").upper()
    if complet is None or not isrc or isrc in isrcs_connus:
        return None
    if any(titres_equivalents(t.title, complet) for t in ctx.disco) or _deja_sur_le_disque(
        piste, album.get("title"), ctx.disco
    ):
        return None
    return Arbitrage(
        f"prise du disque « {album.get('title')} », autre enregistrement de "
        f"« {socle.title} » : créer « {complet} »",
        "deezer_appliquer",
        f"« {titre} » {piste.get('duration')} s ({isrc}) ; #{socle.id} {socle.duration} s",
        regle="deezer.prise_disque_live",
    )


def _prise_d_une_compilation(titre: str, disque: str | None, socle) -> bool:
    """PUR. L'autre enregistrement d'un disque de l'artiste ni live ni
    acoustique se nomme par son disque (« X (Version <disque>) ») seulement
    s'il est sûr que c'est une AUTRE prise du morceau — simulé le 2026-12-03
    sur les 131 cas `deezer_version` : un titre générique (« Intro », « Outro »)
    n'est pas le morceau de la fiche ; le single au nom du morceau (Kendrick
    « Alright », Logic « Under Pressure ») et une autre édition du disque de la
    fiche (*Donda (Deluxe)*) en sont souvent l'édition ; un titre à groupe
    (« (feat. …) ») ou sans lettres (« .. ») reste douteux. Tous ceux-là :
    l'humain. Un titre aux lettres MASQUÉES (« Just Don't Give a F** » sur
    l'édition censurée de *The Slim Shady LP*) est l'édition de support du
    morceau, pas une autre prise (2026-12-03) : l'humain aussi."""
    from src.utils.version_descriptors import graphie_censuree, meme_disque

    return (
        titre_d_original(titre)
        and any(c.isalnum() for c in titre)
        and not titre_generique(titre)
        and not graphie_censuree(titre, socle.title)
        and not meme_disque(disque, titre)
        and not meme_disque(disque, socle.album)
    )


#: « Medley 1 (A / B) (Live) », « Medley: A / B (Live…) » : le titre S'ANNONCE medley.
_MEDLEY_ANNONCE = re.compile(r"^medley\b", re.IGNORECASE)


def _version_d_un_disque_propre(cas, ctx, isrcs_connus: dict, ids_artiste: set) -> Arbitrage | None:
    """La version d'un disque de l'ARTISTE qu'aucune fiche ne porte, et que les
    règles d'avant laissaient (2026-12-22) — un disque de l'artiste récupère
    TOUTES ses pistes :
      · une prise LIVE sans original en base (« Itinéraire (Live) » de
        Youssoupha, « Medley guitare (Live au Stade de France, 2023) ») ;
      · la même chanson sur un AUTRE concert : « X (Live) » nu des deux côtés,
        deux disques, autre ISRC, plus de `ECART_VERSION_S` (Oxmo *Black Tour
        Desperado* / *Minutes magiques*).
    Deux prises au même titre d'un même concert : l'humain."""
    from src.utils.version_descriptors import meme_disque, prise_live, titres_equivalents

    ecart = (cas.preuves or {}).get("ecart") or {}
    piste, album = ecart.get("piste") or {}, ecart.get("album") or {}
    titre, duree = piste.get("title") or "", piste.get("duration")
    isrc = str(piste.get("isrc") or "").upper()
    if (
        ctx is None
        or album.get("artist_id") not in ids_artiste
        or ecart.get("genius")
        or not duree
        or not isrc
        or isrc in isrcs_connus
    ):
        return None
    fiches = [*ctx.disco, *ctx.desactivees]
    memes = [t for t in fiches if titres_equivalents(t.title, titre)]
    if prise_live(titre):
        if not memes and not ecart.get("socle_id"):
            sens = "prise live d'un disque de l'artiste, qu'aucune fiche ne porte"
        elif (
            memes
            and re.search(r"\(live\)\s*$", titre, re.IGNORECASE)
            and all(
                t.isrc
                and t.duration
                and t.album
                and str(t.isrc).upper() != isrc
                and not meme_disque(t.album, album.get("title"))
                and abs(int(t.duration) - int(duree)) > ECART_VERSION_S
                for t in memes
            )
        ):
            sens = f"un autre concert que « {memes[0].album} »"
        else:
            return None
    else:
        return None
    return Arbitrage(
        f"créer la fiche secondaire ({sens})",
        "deezer_appliquer",
        f"« {titre} » {duree} s de « {album.get('title')} » ({isrc})",
        regle="deezer.version_disque_propre",
    )


def _live_sans_original(cas, ctx, isrcs_connus: dict, ids_artiste: set) -> Arbitrage | None:
    """La PRISE LIVE (`prise_live` du titre de la piste) d'un disque PROPRE que
    le classement dit « absente » faute d'original au même titre (inédit de
    scène, original sous un autre titre : IAM *Live au Dôme de Marseille*,
    Casseurs Flowters *Live Tour 2016* ; demande utilisateur 2026-11-25) : la
    fiche se crée. Ni page Genius, ni ISRC connu de la base, ni fiche du même
    morceau dans la même version. Un titre joint (« A / B ») qui ne s'annonce
    pas medley, ou un titre générique, reste aux règles qui suivent."""
    from src.utils.contenants import parties_du_titre
    from src.utils.version_descriptors import (
        cle_titre,
        meme_disque,
        prise_live,
        titre_sans_edition,
        titres_equivalents,
    )

    if cas.detecteur not in ("deezer_absent", "deezer_album_absent") or ctx is None:
        return None
    ecart = (cas.preuves or {}).get("ecart") or {}
    piste, album = ecart.get("piste") or {}, ecart.get("album") or {}
    titre = piste.get("title") or cas.morceau
    isrc = str(piste.get("isrc") or "").upper()
    if album.get("artist_id") not in ids_artiste or ecart.get("genius"):
        return None
    if not prise_live(titre) or cle_titre(titre).generique or not isrc or isrc in isrcs_connus:
        return None
    if parties_du_titre(titre) and not _MEDLEY_ANNONCE.match(titre):
        return None
    titres = {titre, titre_sans_edition(titre) or titre}
    if any(titres_equivalents(t.title, x) for t in ctx.disco for x in titres):
        return None
    # La même prise sous un autre titre : « BDE (Best Day Ever) (Live) » 322 s et
    # la page « Best Day Ever (Live) » 323 s, sur *Live From Space* (Mac Miller).
    duree = piste.get("duration")
    if not duree or any(
        not t.deezer_id
        and t.duration
        and abs(int(t.duration) - int(duree)) <= ECART_FICHIER_S
        and meme_disque(t.album, album.get("title"))
        for t in ctx.disco
    ):
        return None
    return Arbitrage(
        "prise live d'un disque propre, qu'aucune fiche ne porte : créer la fiche",
        "deezer_appliquer",
        f"« {titre} » de « {album.get('title')} » ({isrc})",
        regle="deezer.live_sans_original",
    )


def _medley_aux_parties_connues(cas, ctx, ids_artiste: set) -> Arbitrage | None:
    """Règle C (3), décision utilisateur 2026-11-19 : la piste « absente » d'un
    disque PROPRE dont le titre joint plusieurs titres (« A + B », « A / B »)
    qui sont TOUS des fiches de l'artiste (`contenants.proposer_contenus` :
    une fiche par partie, un générique sur le même disque) est un medley : la
    fiche se crée, la règle des titres joints (fin d'étape discographie) la
    relie à ses parties par `contient`. Une partie inconnue : l'humain —
    rendu comme un arbitrage SANS action, que l'appelant change en None (sinon
    le titre joint passait pour un original et la fiche se créait)."""
    from types import SimpleNamespace

    from src.utils.contenants import parties_du_titre, proposer_contenus

    if cas.detecteur not in ("deezer_absent", "deezer_album_absent") or ctx is None:
        return None
    ecart = (cas.preuves or {}).get("ecart") or {}
    piste, album = ecart.get("piste") or {}, ecart.get("album") or {}
    if album.get("artist_id") not in ids_artiste:
        return None
    titre = piste.get("title") or cas.morceau
    if not parties_du_titre(titre):
        return None
    medley = SimpleNamespace(id=None, title=titre, album=album.get("title"))
    contenus = proposer_contenus(medley, ctx.disco)
    if not contenus:
        return Arbitrage(
            "medley dont une partie n'est pas une fiche : l'humain",
            "",
            titre,
            regle="deezer.medley_partie_inconnue",
        )
    return Arbitrage(
        "medley dont toutes les parties sont des fiches : créer la fiche",
        "deezer_appliquer",
        f"« {titre} » de « {album.get('title')} » contient "
        + ", ".join(f"#{f.id} « {f.title} »" for f in contenus),
        regle="deezer.medley_parties_connues",
    )


def _generique_d_un_disque_propre(cas, ctx, ids_artiste: set) -> Arbitrage | None:
    """Règle C (2) : `generique_du_disque_le_plus_ancien`, pour une piste
    « absente » d'un disque propre au titre générique.

    Dite « version » aussi (2026-12-21) : le classement compare l'« Intro » de
    *Flex Ta Tape* à celle de *Busta Flex*, seule fiche à ce titre — ce sont
    deux plages, chacune à son disque."""
    if ctx is None or cas.detecteur not in (
        "deezer_absent",
        "deezer_album_absent",
        "deezer_version",
    ):
        return None
    ecart = (cas.preuves or {}).get("ecart") or {}
    piste, album = ecart.get("piste") or {}, ecart.get("album") or {}
    if album.get("artist_id") not in ids_artiste or not titre_generique(piste.get("title")):
        return None
    geste, fiche = generique_du_disque_le_plus_ancien(
        piste, album, ctx.disco, ctx.pistes_deezer_absentes
    )
    if geste == "creer" and any(
        meme_place(piste, album.get("title"), [*ctx.disco, *ctx.desactivees])
        for meme_place in (_fiches_au_titre_du_disque, _generiques_du_disque)
    ):
        # Le disque a déjà son « Intro », à une autre durée (*Stankonia* : 70 s et,
        # sur l'édition « clean », 54 s) ou sur une page désactivée : l'humain
        # (2026-12-21).
        return None
    if geste == "creer":
        return Arbitrage(
            "générique du disque le plus ancien qui le porte : créer la fiche",
            "deezer_appliquer",
            f"« {piste.get('title')} » {piste.get('duration')} s de « {album.get('title')} » "
            f"({album.get('record_type')}, {album.get('release_date')})",
            regle="deezer.generique_disque_ancien",
        )
    if geste == "rattacher":
        return Arbitrage(
            f"générique de « {fiche.album} » repris sur un disque plus récent : rattacher",
            "deezer_rattacher_generique",
            f"« {piste.get('title')} » {piste.get('duration')} s de « {album.get('title')} » "
            f"({album.get('release_date')}) ; #{fiche.id} {fiche.duration} s",
            cible_id=fiche.id,
            regle="deezer.generique_repris",
        )
    return None


def _une_fiche_porte_deja(piste: dict, titre: str, ctx) -> bool:
    """Une fiche de l'artiste a le même titre de base que la piste (« The King
    and I » pour « The King and I (From … Soundtrack ELVIS) ») ou son ISRC."""
    from src.utils.version_descriptors import meme_titre_de_base

    isrc = str(piste.get("isrc") or "").upper()
    return any(
        meme_titre_de_base(t.title, titre) or (isrc and str(t.isrc or "").upper() == isrc)
        for t in (ctx.disco if ctx is not None else ())
    )
