"""Lignes Kworb sans fiche : variante à sommer, version à part, crédit d'un tiers."""

from __future__ import annotations

from src.services.panneau.detecteurs.analyse import cibles_des_rattachements
from src.services.panneau.modele import (
    ECART_FICHIER_S,
    ECART_VERSION_S,
    FAMILLES_JAMAIS_MENTION_DE_SUPPORT,
    Arbitrage,
)
from src.services.panneau.regles.durees import _durees
from src.utils.sources_par_id import TEMOINS_DE_L_AUDIO

#: Les signalements Kworb qui désignent une LIGNE par son titre.
_TITRE_KWORB = ("kworb_title", "titre_kworb")


def politique_kworb(cas, _track, _ctx, rejoues: dict | None = None):
    """Un signalement Kworb PÉRIMÉ : `rejoues` = `{titre Kworb: verdict}` du
    rapprochement d'AUJOURD'HUI, rejoué hors ligne depuis le brut
    (`update_kworb.rapprochements`) — une ligne désormais rattachée sans
    suggestion rend le signalement périmé. Les propositions ★ elles-mêmes se
    jugent par `politique_kworb_proposition` (tiers, variante d'une fiche)."""
    preuves = cas.preuves or {}
    titre = next((preuves[k] for k in _TITRE_KWORB if preuves.get(k)), None)
    verdict = (rejoues or {}).get(titre) if titre else None
    if verdict and verdict.get("fiche") and not verdict.get("suggestion"):
        return Arbitrage(
            "le rapprochement d'aujourd'hui rattache la ligne : un run Kworb le retire",
            "run",
            f"« {titre} » → « {verdict['fiche']['titre']} » ({verdict.get('via')})",
            regle="kworb.perime",
        )
    return None


def _lire_embed_muet(_sid):
    """Aucun réseau : `update_kworb._identite_embed` lit le BRUT d'abord."""
    return None


def juger_variante_kworb(preuves: dict, fiches: dict, lire_identite=_lire_embed_muet):
    """Une ligne Kworb qui ressemble à une VERSION d'une fiche (proposition ★
    « rendition » au socle, ou « existant » au seul morceau qui serait déjà ce
    remix), décision utilisateur du 2026-11-23 :

      · SOMMÉE à la fiche (`kworb_sommer`) quand la durée de l'ID de la ligne,
        lue à son embed (brut), est à ± `ECART_FICHIER_S` de la durée
        INDÉPENDANTE de la fiche (`duree_temoin`, jamais une durée lue par ce
        même ID), dans la même version — le juge des « même morceau ? »
        Kworb, `update_kworb.duree_de_la_ligne` == « meme » (ID refusé exclu) ;
      · sinon une FICHE À PART (`kworb_version`, version secondaire, comme la
        règle C des écarts Deezer), quand rien ne la dit déjà en base : aucune
        fiche au titre de la ligne ni à son ID, et chaque fiche de la même
        version (la cible, le socle) à plus de `ECART_VERSION_S` de sa durée.

    Restent à l'humain : une ligne de featuring (`tiers` a sa règle), sauf
    l'instrumental d'un original en base (fiche à part, 2026-11-23), une
    édition de diffusion ou de support (même enregistrement sous un autre
    libellé), une même version entre 2 et 10 s ou sans durée lisible (une
    autre édition du même remix ?), un remix ou un edit à la durée du socle
    (règle C) et un socle qui est lui-même une version (« La Fin De Leur
    Monde - Live » proposée au socle « (Instrumentale) », inventaire du
    2026-11-22). `fiches` : `{id: Track}` de la discographie réunie.

    Garde-fou ajouté à la règle de l'utilisateur, simulé sur les 17 cas : une
    autre VERSION (« Seine Saint-Denis Style - IV My People Remix
    (Instrumental) », 200 s comme le remix vocal) n'est jamais sommée, même à
    la même durée — une variante ne se somme pas à son original (Kworb)."""
    from src.utils.spotify_identity import duree_temoin
    from src.utils.title_matching import names_match_as_words
    from src.utils.update_kworb import (
        _SUFFIXE_UPLOAD,
        _identite_embed,
        duree_de_la_ligne,
        socle_du_titre,
    )
    from src.utils.version_descriptors import (
        edition_de_diffusion,
        meme_version_stricte,
        porte_une_version,
        titres_equivalents,
    )
    from src.utils.version_heritage import famille_de

    titre, sid = preuves.get("kworb_title"), preuves.get("spotify_id")
    if not titre or not sid:
        return None
    propose = preuves.get("proposition")
    existants = preuves.get("existants") or []
    parent = fiches.get(preuves.get("parent_track_id"))
    if propose == "existant" and len(existants) == 1:
        cible, voie = fiches.get(existants[0][0]), "existant"
    elif propose == "rendition" and parent is not None:
        cible, voie = parent, "edition"
    else:
        return None
    if cible is None:
        return None
    entree = {"title": titre, "spotify_id": sid}
    identite = _identite_embed(sid, lire_identite) or {}
    duree = identite.get("duration")
    if duree_de_la_ligne(entree, cible, lire_identite) == "meme":
        return Arbitrage(
            f"sommer la ligne à « {cible.title} » (même enregistrement)",
            "kworb_sommer",
            f"ID {duree} s, fiche {duree_temoin(cible)} s ({voie})",
            regle="kworb.somme_meme_enregistrement",
        )
    nu = _SUFFIXE_UPLOAD.sub("", titre)
    fam = famille_de(nu)
    if fam in (None, "edition") or edition_de_diffusion(nu):
        return None
    if preuves.get("is_feature") and not (fam == "instrumental" and parent is not None):
        # Une ligne de featuring reste à l'humain, sauf l'INSTRUMENTAL d'un
        # original en base : fiche à part, au même rôle que l'original (Eminem
        # « Forgot About Dre - Instrumental », décision utilisateur 2026-11-23).
        return None
    if parent is not None and (
        porte_une_version(parent.title) or not titres_equivalents(socle_du_titre(nu), parent.title)
    ):
        # Le socle proposé n'est pas l'original de la ligne : la fiche créée
        # en hériterait (« La Fin De Leur Monde - Live » proposée au socle
        # « La fin de leur monde (Instrumentale) »).
        return None
    jugees = {id(f): f for f in (cible, parent) if f is not None}
    for t in fiches.values():
        if sid == t.spotify_id or sid in (t.spotify_ids or ()):
            # La ligne est déjà une fiche : un run Kworb la rattache par son ID.
            return None
        if id(t) not in jugees and titres_equivalents(nu, t.title):
            return None
    remixeur = preuves.get("remixer")
    for t in jugees.values():
        if meme_version_stricte(nu, t.title):
            temoin = duree_temoin(t)
            proche = not temoin or abs(int(duree or 0) - int(temoin)) <= ECART_VERSION_S
            if duree and proche and _meme_remix_nomme(nu, t, remixeur, identite):
                return Arbitrage(
                    f"sommer la ligne à « {t.title} » (le même remix, nommé)",
                    "kworb_sommer",
                    f"remix de {remixeur} ; ID {duree} s, fiche {temoin or '?'} s ({voie})",
                    regle="kworb.somme_remix_nomme",
                )
            if not duree or not temoin or abs(int(duree) - int(temoin)) <= ECART_VERSION_S:
                return None
            if (
                remixeur
                and names_match_as_words(remixeur, t.title)
                and not _remix_au_libelle_augmente(nu, remixeur)
            ):
                # Le même remixeur, sous le même libellé : une autre durée y
                # est peut-être une autre ÉDITION du même remix — l'humain.
                # Un libellé AUGMENTÉ (« B.O.S.S. 2000 Remix », 220 s, sorti en
                # 2001, contre « Ma benz (Remix de B.O.S.S) », 232 s, 1998) est
                # un autre remix : fiche à part (décision utilisateur
                # 2026-11-24).
                return None
    socle = parent if parent is not None else None
    if socle is not None and fam not in FAMILLES_JAMAIS_MENTION_DE_SUPPORT:
        temoin = duree_temoin(socle)
        if duree and temoin and abs(int(duree) - int(temoin)) <= ECART_FICHIER_S:
            return None
    return Arbitrage(
        "fiche à part (version secondaire)",
        "kworb_version",
        f"{fam} ; ID {duree or '?'} s, « {cible.title} » {duree_temoin(cible)} s",
        regle="kworb.fiche_a_part",
    )


def _remix_au_libelle_augmente(ligne: str, remixeur: str) -> bool:
    """PUR. La ligne nomme le remixeur avec un mot de plus (« B.O.S.S. 2000
    Remix » pour le remixeur « B.O.S.S. ») : n'est pas « Titre - X Remix »."""
    from src.utils.update_kworb import socle_du_titre
    from src.utils.version_descriptors import meme_titre_normalise

    return not meme_titre_normalise(ligne, f"{socle_du_titre(ligne)} - {remixeur} Remix")


def _meme_remix_nomme(ligne: str, fiche, remixeur, identite: dict) -> bool:
    """La ligne Kworb « Titre - X Remix » (invités compris) et la fiche
    « Titre (Remix de X) » sont le même remix NOMMÉ : même remixeur, rien de
    plus dans la ligne (« B.O.S.S. 2000 Remix » ajoute « 2000 » : une autre
    édition, à l'humain), et chaque invité que Spotify crédite sur la ligne est
    crédité sur la fiche ou nommé dans son titre (décision utilisateur
    2026-11-23 : « J'appuie sur la gâchette - B.O.S.S. Remix », « la réponse est
    dans la question »). Les 3 à 6 s d'écart entre l'ID et la fiche n'y font
    rien : la durée de la fiche est souvent celle d'une recherche YTM par titre."""
    from src.utils.title_matching import names_match_as_words
    from src.utils.update_kworb import socle_du_titre
    from src.utils.version_descriptors import meme_titre_normalise

    if not remixeur or not names_match_as_words(remixeur, fiche.title):
        return False
    if not meme_titre_normalise(ligne, f"{socle_du_titre(ligne)} - {remixeur} Remix"):
        return False
    credites = [c.name for c in fiche.credits or []]
    # Le premier artiste est l'interprète principal de la ligne ; le remixeur
    # est nommé par la ligne même.
    for nom in (identite.get("artists") or [])[1:]:
        if names_match_as_words(nom, remixeur):
            continue
        if not (
            names_match_as_words(nom, fiche.title)
            or any(names_match_as_words(nom, c) for c in credites)
        ):
            return False
    return True


def politique_kworb_variante(cas, _track, ctx, lire_identite=_lire_embed_muet):
    """`juger_variante_kworb` sur un cas `kworb_proposition` du panneau."""
    if cas.detecteur != "kworb_proposition" or ctx is None:
        return None
    fiches = {t.id: t for t in cibles_des_rattachements(ctx)}
    return juger_variante_kworb(cas.preuves or {}, fiches, lire_identite=lire_identite)


def politique_kworb_proposition(cas, track, ctx):
    """Les propositions ★ Kworb : remix par un tiers, ou variante d'une fiche."""
    return politique_kworb_tiers(cas, track, ctx) or politique_kworb_variante(cas, track, ctx)


def politique_kworb_tiers(cas, _track, ctx):
    """Une ligne Kworb « remix par un tiers » (★ du rapprochement) que l'en-tête
    Spotify confirme : remix NOMMÉ (le remixeur est dans le titre) ET l'artiste
    crédité par Spotify. La fiche créée tient l'artiste en rôle SECONDAIRE
    (`participation` : ni Timeline ni totaux). Un remix sans remixeur nommé
    (« 2021 Remix Extended », souvent une édition d'un remix déjà en base) ou
    une collaboration restent à l'humain."""
    from src.utils.title_matching import names_match_as_words

    preuves = cas.preuves or {}
    if cas.detecteur != "kworb_proposition" or preuves.get("proposition") != "tiers":
        return None
    if preuves.get("kind") != "remix_named" or not preuves.get("remixer"):
        return None
    artiste = next((t.artist.name for t in ctx.disco if t.artist is not None), None)
    credites = preuves.get("credited") or []
    if not artiste or not any(names_match_as_words(artiste, nom) for nom in credites):
        return None
    return Arbitrage(
        "remix par un tiers : fiche en rôle secondaire",
        "kworb_tiers",
        f"remixeur « {preuves['remixer']} » ; Spotify crédite {', '.join(credites)}",
        regle="kworb.remix_d_un_tiers",
    )


def politique_id_au_titre_nu(cas, track, _ctx):
    """Kworb : l'ID désigne le titre NU quand la fiche est une version. Un disque
    live omet « (Live) » (MC Solaar, *Le tour de la question*) : l'ID est le bon
    si sa durée est celle d'un autre catalogue lu par SON identifiant, à
    ± `ECART_FICHIER_S`, au même morceau (2026-12-22, 7 cas sur 8)."""
    from src.utils.version_descriptors import meme_socle

    if cas.detecteur != "kworb_variante" or track is None:
        return None
    preuves = cas.preuves or {}
    if preuves.get("spotify_id") != track.spotify_id:
        return None
    if not meme_socle(track.title, preuves.get("titre_spotify") or ""):
        return None
    lues = {s: int(d) for s, d in _durees(track).items() if s in TEMOINS_DE_L_AUDIO and d}
    ref = lues.pop("spotify_web", None)
    temoins = {s: d for s, d in lues.items() if ref and abs(d - ref) <= ECART_FICHIER_S}
    if not temoins or len(temoins) != len(lues):
        return None
    return Arbitrage(
        "l'ID a la durée de la fiche, lue ailleurs par son identifiant : ✓ Normal",
        "normal",
        f"Spotify {ref} s ; " + ", ".join(f"{s} {d} s" for s, d in sorted(temoins.items())),
        regle="kworb.id_au_titre_nu",
    )
