"""LRC et paroles d'une autre fiche, d'une autre prise ou d'un autre audio."""

from __future__ import annotations

from src.services.panneau.modele import ECART_FICHIER_S, ECART_VERSION_S, Arbitrage
from src.services.panneau.regles.durees import _durees
from src.utils.seuils_durees import MEME_ENREGISTREMENT_S
from src.utils.sources_par_id import TEMOINS_DE_L_AUDIO
from src.utils.vote_durees import famille

# ── LRC ─────────────────────────────────────────────────────────────────────

#: Un LRC qui colle à ≥ 90 % des paires de mots d'une AUTRE fiche est le sien.
LRC_AUTRE_MIN = 0.9


#: Un LRC qui s'arrête au moins tant de secondes avant la fin de la fiche est
#: celui d'une prise plus courte (témoin exigé pour le retirer, 2026-10-26).
LRC_COURT_S = 30


#: Part des paires de mots d'un LRC retrouvées dans les paroles Genius sous
#: laquelle il n'est pas un EXTRAIT de la page (2026-10-29) : un couplet
#: synchronisé d'un freestyle collectif y serait presque entier (≥ 0,6, le
#: seuil des LRC justes) ; les LRC YouTube Music des Grünt en retrouvent 0,11
#: à 0,17 — des mots-outils (« c'est », « j'ai »), pas des phrases.
LRC_ETRANGER_MAX = 0.3


def _part_du_lrc_dans_la_page(track) -> float | None:
    """Part des paires de mots du LRC présentes dans les paroles Genius de la
    fiche — dans CE sens seulement : une page qui transcrit une émission
    entière contient tout couplet qui en est extrait. None : non jugeable."""
    from src.utils.concordance_paroles import MOTS_MIN, bigrammes, mots, paroles_de_reference

    ref = paroles_de_reference(track.lyrics.text, track.lyrics.source)
    lrc = track.lyrics.synced
    if len(mots(ref)) < MOTS_MIN or len(mots(lrc)) < MOTS_MIN:
        return None
    paires = bigrammes(lrc)
    return len(paires & bigrammes(ref)) / len(paires) if paires else None


def _lrc_cale_sur_les_catalogues(track, ctx) -> str | None:
    """Le LRC LRCLIB de la colonne est calé sur un audio que deux catalogues
    lus par ID donnent à `ECART_FICHIER_S` près : c'est le LRC de CET
    enregistrement, et l'écart de mots avec la page tient à la transcription
    (2026-10-31, mesuré : « Haaland », « Alors on danse », « If I Ain't Got
    You (Kanye West Remix) »). La raison, sinon None."""
    from src.utils.lrc_garde import audios_des_lrc

    if ctx is None or (track.lyrics.synced_source or "").casefold() != "lrclib":
        return None
    audio = audios_des_lrc(ctx.obs.get(track.id, [])).get("lrclib")
    if not audio:
        return None
    accord = {
        s: d
        for s, d in _durees(track).items()
        if s in TEMOINS_DE_L_AUDIO and d and abs(int(d) - audio) <= ECART_FICHIER_S
    }
    if len({famille(s) for s in accord}) < 2:
        return None
    return f"audio LRCLIB {audio} s = " + ", ".join(f"{s} {d} s" for s, d in sorted(accord.items()))


#: Part maximale (des deux sens) de paires de mots communes sous laquelle un
#: LRC « douteux » n'est pas celui du morceau, et part à partir de laquelle il
#: l'est si son audio est celui de la fiche. Mesuré le 2026-12-21 sur les 53 LRC
#: douteux de la base : les pages de 3 000 mots (freestyles collectifs) et les
#: remix d'un autre morceau tombent entre 2 et 23 %, les LRC de la même prise
#: entre 30 et 60 % (transcriptions différentes) — les mots seuls les
#: confondaient tous entre 40 et 60 %.
LRC_ETRANGER_PAIRES_MAX = 0.25


LRC_MEME_PRISE_MIN = 0.3


#: Écart (s) entre l'audio du LRC et une durée lue par ID au-delà duquel ce
#: n'est pas le même enregistrement.
LRC_AUDIO_ECART_S = MEME_ENREGISTREMENT_S


#: Part maximale de paires communes d'un LRC dont AUCUNE durée de la fiche n'a
#: celle de son audio (à plus de `ECART_VERSION_S`) : la moitié au plus du texte
#: ET un autre fichier, c'est la version que la recherche au titre a rendue.
LRC_PARTAGE_MAX = 0.5


def _durees_sans_recherche(track) -> dict[str, int]:
    """Les durées de la fiche, hors celles que donne une recherche PAR LE TITRE
    (`ytmusic` : c'est l'audio du LRC lui-même) et les valeurs reprises."""
    return {
        s: int(d)
        for s, d in _durees(track).items()
        if d and s not in ("ytmusic", "legacy", "heritage", "songbpm")
    }


def _audio_du_lrc(track, ctx) -> int | None:
    """La durée de l'audio sur lequel la source du LRC de la colonne l'a calé."""
    from src.utils.lrc_garde import audios_des_lrc

    source = {
        "lrclib": "lrclib",
        "youtube music": "ytmusic",
        "deezer": "deezer_paroles",
        "calage audio": "calage",
    }.get((track.lyrics.synced_source or "").casefold())
    if ctx is None or source is None:
        return None
    return audios_des_lrc(ctx.obs.get(track.id, [])).get(source)


def _lrc_par_ses_paires(track, ctx) -> Arbitrage | None:
    """Un LRC douteux jugé sur ses PAIRES de mots et sur son audio
    (2026-12-21) :
      · moins de `LRC_ETRANGER_PAIRES_MAX` des deux côtés, et aucun catalogue lu
        par ID n'a la durée de son audio : le LRC d'un autre morceau, retiré
        (« Hip Hop » d'Eminem 12 %, « Monde Libre Cypher » 12 %) ;
      · `LRC_MEME_PRISE_MIN` au moins, et deux catalogues lus par ID ont la durée
        de son audio à `ECART_FICHIER_S` près : le bon, gardé (Fababy
        « Laissez-les », Logic « Caterpillar (Remix) »).
    Entre les deux, ou sans audio connu : l'humain."""
    from src.utils.concordance_paroles import paroles_de_reference, recouvrement_bigrammes

    ref = paroles_de_reference(track.lyrics.text, track.lyrics.source)
    part, audio = recouvrement_bigrammes(ref, track.lyrics.synced), _audio_du_lrc(track, ctx)
    if part is None or not audio:
        return None
    lues = {s: int(d) for s, d in _durees(track).items() if s in TEMOINS_DE_L_AUDIO and d}
    if part <= LRC_ETRANGER_PAIRES_MAX and not any(
        abs(d - audio) <= LRC_AUDIO_ECART_S for d in lues.values()
    ):
        return Arbitrage(
            "LRC d'un autre morceau : le retirer",
            "retirer_lrc",
            f"{part:.0%} de paires de mots communes avec les paroles Genius ; audio du LRC "
            f"{audio} s, fiche {track.duration or '?'} s",
            regle="lrc.autre_morceau",
        )
    siennes = _durees_sans_recherche(track)
    if (
        siennes
        and part < LRC_PARTAGE_MAX
        and all(abs(d - audio) > ECART_VERSION_S for d in siennes.values())
    ):
        return Arbitrage(
            "LRC calé sur un autre enregistrement : le retirer",
            "retirer_lrc",
            f"{part:.0%} de paires communes ; audio du LRC {audio} s contre "
            + ", ".join(f"{s} {d} s" for s, d in sorted(siennes.items())),
            regle="lrc.autre_enregistrement",
        )
    accord = {s: d for s, d in lues.items() if abs(d - audio) <= ECART_FICHIER_S}
    if part >= LRC_MEME_PRISE_MIN and len({famille(s) for s in accord}) >= 2:
        return Arbitrage(
            "LRC calé sur l'audio de la fiche : ✓ Normal",
            "normal",
            f"{part:.0%} de paires communes ; audio {audio} s = "
            + ", ".join(f"{s} {d} s" for s, d in sorted(accord.items())),
            regle="lrc.paires_et_audio",
        )
    return None


def _lrc_a_l_audio_de_l_autre(track, autre, part, ctx) -> Arbitrage | None:
    """Le LRC d'une version colle à ≥ 90 % à une AUTRE prise du morceau, et son
    audio a la durée de cette autre fiche (± `ECART_FICHIER_S`), jamais celle de
    la sienne (plus de `ECART_VERSION_S`, ou aucune) : c'est le LRC de l'autre
    (Drake « Versace (TXL Remix) » : audio 247 s, vidéo 272 s, « Versace
    (Remix) » 246 s ; 2026-12-22)."""
    audio = _audio_du_lrc(track, ctx)
    if autre is None or not audio or not autre.duration or (part or 0) < LRC_AUTRE_MIN:
        return None
    if abs(int(autre.duration) - audio) > ECART_FICHIER_S:
        return None
    siennes = _durees_sans_recherche(track)
    if any(abs(d - audio) <= ECART_VERSION_S for d in siennes.values()):
        return None
    return Arbitrage(
        "LRC d'une autre prise, à la durée de l'autre : le retirer",
        "retirer_lrc",
        f"{part:.0%} des paires de « {autre.title} » ({autre.duration} s) ; audio du LRC "
        f"{audio} s, fiche {', '.join(f'{s} {d} s' for s, d in sorted(siennes.items())) or '?'}",
        regle="lrc.audio_de_l_autre_prise",
    )


def politique_lrc(cas, track, ctx):
    """LRC douteux : celui d'une AUTRE fiche (≥ 90 % de ses paires de mots,
    quelle que soit la part des siennes) se retire ; un LRC minuté au-delà de
    la durée de la fiche (+ 5 s) aussi. 👯 LRC d'une version sœur : deux PRISES
    différentes selon la taxonomie (« R.O.C. Remix » / « Jeezy Remix ») ne
    sont pas le même morceau — le LRC est celui de l'autre, il se retire ; même
    prise : une fusion, l'humain.

    TÉMOIN exigé (2026-10-26) : des paroles proches ne prouvent pas que le LRC
    est celui de l'autre (« Love Galore (Version 1) » : 96 % des mots de
    l'original, mais son LRC finit à 250 s, celui de l'original à 271 s). Le
    LRC se retire s'il s'arrête au moins `LRC_COURT_S` avant la fin de la
    fiche (celui d'une prise plus courte : « Can't Tell Me Nothing (Remix) »,
    316 s, LRC jusqu'à 247 s, la durée du « Jeezy Remix ») ; sans durée,
    rien ne dit lequel des deux LRC est à sa place."""
    from src.utils.lrc_garde import duree_confirmee, fin_du_lrc
    from src.utils.version_descriptors import meme_prise_de_version

    if track is None or not track.lyrics.synced:
        return None
    preuves = cas.preuves or {}
    autre = preuves.get("bigrammes_autre")
    fin = fin_du_lrc(track.lyrics.synced)
    trop_court = bool(fin and track.duration and int(track.duration) - fin >= LRC_COURT_S)
    temoin = f"LRC jusqu'à {fin} s, fiche {track.duration} s"
    if cas.detecteur in ("doublon_lrc", "lrc_live"):
        cale = _lrc_cale_sur_les_catalogues(track, ctx)
        if cale:
            # Même doctrine que `lrc_douteux` : deux catalogues lus par ID ont
            # la durée de son audio, c'est le LRC de CET enregistrement (Little
            # Simz « Venom (Remix) », IAM « Pause (Live) » ; 2026-12-22).
            return Arbitrage(
                "LRC calé sur l'audio de la fiche : ✓ Normal",
                "normal",
                cale,
                regle="lrc.cale_doublon_ou_live",
            )
    if cas.detecteur == "doublon_lrc":
        autre_fiche = next((t for t in ctx.disco if t.id == preuves.get("autre")), None)
        d_autrui = _lrc_a_l_audio_de_l_autre(track, autre_fiche, autre, ctx)
        if d_autrui is not None:
            return d_autrui
        titre_autre = next((t.title for t in ctx.disco if t.id == preuves.get("autre")), None)
        if titre_autre and not meme_prise_de_version(track.title, titre_autre) and trop_court:
            return Arbitrage(
                "deux prises différentes : le LRC est celui de l'autre, le retirer",
                "retirer_lrc",
                f"« {track.title} » ≠ « {titre_autre} » (taxonomie), LRC à "
                f"{(autre or 0):.0%} de l'autre ; {temoin}",
                regle="lrc.autre_prise_trop_courte",
            )
        return None
    part = _part_du_lrc_dans_la_page(track) if cas.detecteur == "lrc_live" else None
    if trop_court and part is not None and part < LRC_ETRANGER_MAX:
        # Une session : ni l'autre fiche ni la durée ne servent de témoin, le
        # texte de la page, si (2026-10-29, Grünt et VH1 Storytellers).
        return Arbitrage(
            "LRC d'un autre enregistrement que la session : le retirer",
            "retirer_lrc",
            f"{part:.0%} de ses paires de mots dans les paroles de la page ; {temoin}",
            regle="lrc.autre_que_la_session",
        )
    if autre is not None and autre >= LRC_AUTRE_MIN and trop_court:
        return Arbitrage(
            "LRC d'une autre fiche : le retirer",
            "retirer_lrc",
            f"{autre:.0%} des paires de mots de l'autre fiche ; {temoin}",
            regle="lrc.autre_fiche",
        )
    # Au-delà de la durée : seulement une durée CONFIRMÉE par deux catalogues
    # (la garde LRC du projet) — une durée isolée peut être la fausse.
    confirmee = duree_confirmee(track)
    if fin and confirmee and fin > confirmee + MEME_ENREGISTREMENT_S:
        return Arbitrage(
            "LRC minuté au-delà de la durée : le retirer",
            "retirer_lrc",
            f"LRC jusqu'à {fin} s, fiche {track.duration} s",
            regle="lrc.au_dela_de_la_duree",
        )
    if cas.detecteur == "lrc_douteux":
        cale = _lrc_cale_sur_les_catalogues(track, ctx)
        if cale:
            return Arbitrage(
                "LRC calé sur l'audio de la fiche : ✓ Normal",
                "normal",
                cale,
                regle="lrc.cale_sur_les_catalogues",
            )
    # Un LRC qui colle à une AUTRE fiche garde ses propres témoins (ci-dessus).
    return None if autre is not None else _lrc_par_ses_paires(track, ctx)


#: Écart toléré entre la fin du LRC d'une fiche que rien ne publie et celle du
#: LRC de l'autre fiche dont il porte les paroles (2026-10-31 : 2 à 16 s sur
#: les 5 cas du panneau — Gyrophare / Garcimore, Ripaille / Mémoire…).
LRC_MEME_FIN_S = 20


def politique_paroles_autre_fiche(cas, track, ctx):
    """LRC de repli d'une fiche que RIEN ne publie (ni durée, ni ID Spotify ou
    Deezer : un inédit, un extrait, une page « à retranscrire ») dont les
    paroles sont celles d'une autre fiche : YouTube Music ne sert de LRC que
    pour un enregistrement publié, c'est celui de l'autre (Booba « Gyrophare* »,
    extrait sans paroles, portait le LRC de « Garcimore », 2026-10-31).
    TÉMOIN : le LRC de l'autre fiche, lu à part, finit au même moment
    (± `LRC_MEME_FIN_S`) — le LRC couvre tout l'autre morceau, pas un couplet
    cité. Des paroles de repli (hors LRC) restent à l'humain."""
    from src.utils.lrc_garde import fin_du_lrc

    if track is None or not track.lyrics.synced:
        return None
    if track.duration or track.spotify_id or track.deezer_id:
        return None
    preuves = cas.preuves or {}
    textes = preuves.get("textes") or []
    if not textes or not all(t.startswith("LRC") for t in textes):
        return None
    autre = next((t for t in ctx.disco if t.id == preuves.get("autre")), None)
    if autre is None or not autre.lyrics.synced or autre.lyrics.synced == track.lyrics.synced:
        return None
    fin, fin_autre = fin_du_lrc(track.lyrics.synced), fin_du_lrc(autre.lyrics.synced)
    if not fin or not fin_autre or abs(fin - fin_autre) > LRC_MEME_FIN_S:
        return None
    return Arbitrage(
        "LRC de l'autre fiche sur une fiche que rien ne publie : le retirer",
        "retirer_lrc",
        f"paroles de « {autre.title} » ({preuves.get('part', 0):.0%}) ; LRC jusqu'à "
        f"{fin} s, celui de « {autre.title} » jusqu'à {fin_autre} s",
        regle="lrc.fiche_non_publiee",
    )
