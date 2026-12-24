"""Durées : le vote des catalogues contre une valeur, les vidéos d'un autre montage,
les titres génériques et la page SongBPM jugée sur sa durée.
"""

from __future__ import annotations

from collections.abc import Callable

from src.services.panneau.detecteurs.durees import _TEMOINS_ISOLABLES, durees_du_vote
from src.services.panneau.modele import ECART_FICHIER_S, ECART_VERSION_S, Arbitrage
from src.utils.duree_youtube import SOURCE_AUDIO
from src.utils.seuils_durees import MEME_ENREGISTREMENT_S
from src.utils.sources_par_id import TEMOINS_HORS_VIDEO
from src.utils.version_descriptors import titre_d_original
from src.utils.vote_durees import FRAGILES, ISOLEE, SOUTENUE, famille, voter

#: Un ID Spotify démenti à `ECART_VERSION_S` au plus est une édition : ✓ Normal
#: s'il ne tient pas la colonne (2026-10-27). Interrupteur simulé par
#: `scripts/simuler_durees_panneau.py`.
EDITION_SPOTIFY_NORMALE = True


# ── Durées ──────────────────────────────────────────────────────────────────


#: Source lue par une RECHERCHE de paroles (titre + artiste), sans identifiant ;
#: `_HIT` la renomme hors de la famille `youtube` du vote quand elle est jugée.
_HIT_DE_RECHERCHE = "ytmusic"


_HIT = "ytmusic_recherche"


def _dementie(durees: dict, source: str, editions, minimum: int):
    """La valeur de `source` est démentie FORMELLEMENT : au moins `minimum`
    catalogues SOLIDES d'autres familles la contredisent, ils s'accordent entre
    eux (à la tolérance du vote), aucun autre catalogue ne la soutient. Rend la
    durée commune des contradicteurs, sinon None."""
    audio = durees.get(SOURCE_AUDIO)
    if (
        source == _HIT_DE_RECHERCHE
        and durees.get(source)
        and audio
        and abs(int(audio) - int(durees[source])) > MEME_ENREGISTREMENT_S
    ):
        # La piste YTM est le HIT d'une recherche de paroles par titre, l'audio
        # Topic une vidéo lue par son ID : en désaccord, ce sont deux fichiers,
        # et l'audio dément le hit malgré leur famille commune (Kanye
        # « Monster » #11401, 2026-10-29 : YTM 150 s, Topic et Apple 379 s —
        # sans lui, Apple restait seul et le cas allait à l'humain).
        durees = {**{s: d for s, d in durees.items() if s != source}, _HIT: durees[source]}
        source = _HIT
    valeur = durees.get(source)
    vote = voter(durees, valeur, editions=editions) if valeur else None
    if vote is None or vote.nature != ISOLEE or "manual" in durees:
        return None
    # Un catalogue en désaccord avec LUI-MÊME (page Spotify 241 s, ReccoBeats
    # 255 s) ne prouve rien, ni pour ni contre (« Guess Who's Back »).
    douteuses = {
        famille(s)
        for s, d in durees.items()
        if d and s not in FRAGILES and abs(int(d) - int(valeur)) <= MEME_ENREGISTREMENT_S
    }
    contre = {f: d for f, d in vote.contre.items() if f != famille(source) and f not in douteuses}
    if len(contre) < minimum or vote.pour - {famille(source)}:
        return None
    if max(contre.values()) - min(contre.values()) > MEME_ENREGISTREMENT_S:
        return None
    return sorted(contre.values())[len(contre) // 2]


def _durees(track) -> dict:
    return durees_du_vote(track)


def _colonne_impactee(track, source: str) -> bool:
    return track.duration_source == source


def politique_durees(minimum: int) -> Callable:
    """Le vote des catalogues désigne la valeur fausse ; il est FORMEL quand
    `minimum` catalogues solides, d'accord entre eux, la démentent."""

    def juger(cas, track, _ctx):
        if track is None:
            return None
        durees, editions = _durees(track), tuple(track.durees_editions or ())
        d = cas.detecteur
        if d == "duree_spotify":
            presents = [s for s in ("spotify_web", "reccobeats") if durees.get(s)]
            dementis = {s: _dementie(durees, s, editions, minimum) for s in presents}
            faux = [s for s, v in dementis.items() if v is not None]
            if not faux:
                return None
            if len(faux) == len(presents):
                ref = dementis[faux[0]]
                if abs(durees[faux[0]] - ref) <= ECART_VERSION_S:
                    # Une ÉDITION du même enregistrement (décision utilisateur
                    # 2026-10-19 : radio edit, fondu retouché = une fiche) : ses
                    # streams comptent, et hors colonne rien de faux n'est
                    # affiché (2026-10-27, « Viens danser avec les Lunatic »
                    # 178 s contre 170 s partout).
                    if not EDITION_SPOTIFY_NORMALE or any(
                        _colonne_impactee(track, s) for s in faux
                    ):
                        return None
                    return Arbitrage(
                        "l'ID Spotify est une édition du même enregistrement : ✓ Normal",
                        "normal",
                        f"{', '.join(f'{s} {durees[s]} s' for s in faux)} contre {ref} s, "
                        f"à {ECART_VERSION_S} s au plus",
                        regle="duree.id_spotify_edition",
                    )
                return Arbitrage(
                    "l'ID Spotify désigne un autre enregistrement : retirer l'ID",
                    "retirer_spotify",
                    f"{', '.join(f'{s} {durees[s]} s' for s in faux)} contre {ref} s partout",
                    regle="duree.id_spotify_autre",
                )
            # ReccoBeats lit d'abord par l'ISRC : son accord avec les
            # catalogues ne prouve pas l'ID, seulement que la page de l'ID dit
            # autre chose. Rien n'est retiré. Il n'est d'ailleurs pas compté
            # au démenti (même famille `spotify` que la page, `_dementie`) :
            # ce sont `minimum` catalogues INDÉPENDANTS qui démentent la page.
            # Décision utilisateur 2026-11-23 : la colonne durée suit alors
            # ces catalogues, pas la page démentie. C'est déjà l'ordre de
            # `DISCOGRAPHY_PRIORITIES` : tout catalogue indépendant qui peut
            # démentir passe devant `spotify_web`, sauf une famille au plus
            # (garde : `test_la_page_spotify_dementie_ne_tient_jamais_la_colonne`).
            # Une colonne qui tiendrait encore la page ne peut être qu'un
            # verdict périmé (rematérialiser) : l'humain le voit.
            juste = next(s for s in presents if s not in faux)
            return Arbitrage(
                f"{faux[0]} {durees[faux[0]]} s démentie ; {juste} {durees[juste]} s = les "
                "catalogues : ID d'une autre édition, ou lecture fausse"
                + (
                    " — elle tient la colonne : verdict périmé, à rematérialiser"
                    if _colonne_impactee(track, faux[0])
                    else ""
                ),
                # Hors colonne, rien de faux n'est affiché ni compté : ✓ Normal.
                "" if _colonne_impactee(track, faux[0]) else "normal",
                f"démentie par {minimum}+ catalogues d'accord entre eux",
                regle="duree.valeur_dementie",
            )
        if d == "duree_deezer":
            ref = _dementie(durees, "deezer", editions, minimum)
            if ref is None or abs(durees["deezer"] - ref) <= ECART_VERSION_S:
                return None
            return Arbitrage(
                "le lien Deezer est une autre version : délier",
                "delier_deezer",
                f"Deezer {durees['deezer']} s contre {ref} s",
                regle="duree.lien_deezer_autre",
            )
        if d == "duree_isolee":
            # Décision utilisateur 2026-10-20 : pour un ORIGINAL, une divergence de
            # durée ne dit pas grand-chose ; une version (remix, live…) ou un
            # titre générique (« Intro », « Outro ») se vérifie à la main.
            from src.utils.version_descriptors import porte_une_version, titre_generique

            if porte_une_version(track.title) or titre_generique(track.title):
                return None
            for source in _TEMOINS_ISOLABLES:
                if not durees.get(source):
                    continue
                ref = _dementie(durees, source, editions, minimum)
                if ref is None:
                    continue
                if _colonne_impactee(track, source):
                    return Arbitrage(
                        f"témoin {source} d'une autre version, et il tient la colonne",
                        "",
                        f"{source} {durees[source]} s contre {ref} s",
                        regle="duree.temoin_tient_colonne",
                    )
                return Arbitrage(
                    f"témoin {source} d'une autre version ; la colonne garde {track.duration} s",
                    "normal",
                    f"{source} {durees[source]} s contre {ref} s",
                    regle="duree.temoin_hors_colonne",
                )
            return None
        if d == "duree_songbpm":
            ref = _dementie(durees, "songbpm", editions, minimum)
            if ref is None or abs(durees["songbpm"] - ref) <= ECART_VERSION_S:
                return None
            return Arbitrage(
                "la page SongBPM est une autre version : retirer SongBPM",
                "retirer_songbpm",
                f"SongBPM {durees['songbpm']} s contre {ref} s",
                regle="duree.songbpm_autre",
            )
        if d == "generique_duree":
            vote = voter(durees, track.duration, editions=editions)
            solides = (vote.pour if vote else set()) - {famille(s) for s in FRAGILES}
            if vote and vote.nature == SOUTENUE and len(solides) >= minimum:
                return Arbitrage(
                    "durée réelle, partagée par coïncidence : ✓ Normal",
                    "normal",
                    f"{track.duration} s confirmée par {', '.join(sorted(solides))}",
                    regle="duree.generique_coincidence",
                )
            if set(durees) <= FRAGILES | {"legacy"} and durees.get("songbpm"):
                return Arbitrage(
                    "durée venue du seul SongBPM (titre générique) : retirer SongBPM",
                    "retirer_songbpm",
                    "aucun catalogue lu par un identifiant",
                    regle="duree.generique_songbpm_seul",
                )
        return None

    return juger


# ── Règles VALIDÉES (décisions utilisateur 2026-10-20) ─────────────────────

#: (détecteur, action) que l'utilisateur a validés sur le passage à blanc du
#: 2026-10-20 — gelé par `tests/test_politiques_revue.py`. Une règle ne s'ajoute
#: ici qu'après SA validation, famille par famille.
REGLES_VALIDEES = frozenset(
    {
        # « dès qu'on est sûr que c'est pas la bonne version, on retire »
        ("duree_songbpm", "retirer_songbpm"),
        # « les données viennent d'un autre morceau ça dégage »
        ("duree_spotify", "retirer_spotify"),
        ("duree_spotify", "normal"),
        # un ORIGINAL seulement (la politique écarte versions et génériques)
        ("duree_isolee", "normal"),
        # PAS `generique_duree` ici : « Intro », « Outro »… ont leur propre preuve
        # (`politique_generique_distincts`, `REGLES_ETENDUES`, 2026-10-29).
    }
)


#: Seuil de la politique des durées par nature d'action : un RETRAIT exige 3
#: catalogues solides d'accord contre la valeur (la variante validée), un
#: « ✓ Normal », qui ne change aucune donnée, 2.
_DUREES_POUR_RETIRER = politique_durees(3)


_DUREES_POUR_NORMAL = politique_durees(2)


def arbitrage_valide(cas, track, ctx) -> Arbitrage | None:
    """L'arbitrage qu'une règle VALIDÉE donne à ce cas, sinon None.

    Décision utilisateur 2026-10-20 : « on garde les cas ambigus ou source
    d'erreur facile pour l'instant à la main, intro outro interlude remix
    live » — toute règle ne vaut que pour un ORIGINAL (titre sans descripteur
    de version) au titre non générique."""
    titre = track.title if track is not None else cas.morceau
    if not titre_d_original(titre):
        return None
    for juger in (_DUREES_POUR_NORMAL, _DUREES_POUR_RETIRER):
        arbitrage = juger(cas, track, ctx)
        if arbitrage is None:
            continue
        if juger is _DUREES_POUR_NORMAL and arbitrage.action != "normal":
            continue  # un retrait ne se décide qu'au seuil de 3
        if (cas.detecteur, arbitrage.action) in REGLES_VALIDEES:
            return arbitrage
    return _retrait_au_seuil_de_deux(cas, track, ctx)


#: Retraits décidés au seuil de DEUX catalogues solides d'accord (décision
#: utilisateur 2026-11-13, après simulation sur la copie du 13/11 : 21 retraits,
#: 18 confirmés par un témoin indépendant ; la garde ci-dessous écarte « In The
#: City » et « She Wanna Have My Baby » ; « Cœur de bombe » de Diam's, douteux,
#: est montré à l'utilisateur).
REGLES_VOTE_DEUX = frozenset(
    {("duree_spotify", "retirer_spotify"), ("duree_deezer", "delier_deezer")}
)


#: La valeur démentie, par détecteur.
_SOURCE_DEMENTIE = {"duree_spotify": "spotify_web", "duree_deezer": "deezer"}


def _retrait_au_seuil_de_deux(cas, track, ctx) -> Arbitrage | None:
    """Un retrait (ID Spotify, lien Deezer) que DEUX catalogues solides
    d'accord démentent, quand rien ne soutient la valeur démentie : ni la
    durée de l'audio d'un LRC (`lrc_duree_audio`, lu avec le LRC), ni Discogs
    (une édition physique peut avoir cette durée), et que la fiche n'a pas
    d'ÉDITION d'une autre durée que sa page Deezer (`durees_editions` : la
    valeur démentie peut être celle de l'autre édition)."""
    if track is None or (cas.detecteur not in _SOURCE_DEMENTIE):
        return None
    arbitrage = _DUREES_POUR_NORMAL(cas, track, ctx)
    if arbitrage is None or (cas.detecteur, arbitrage.action) not in REGLES_VOTE_DEUX:
        return None
    if tuple(track.durees_editions or ()):
        return None
    durees = _durees(track)
    valeur = durees.get(_SOURCE_DEMENTIE[cas.detecteur])
    if not valeur:
        return None
    temoins = [durees.get("discogs")]
    if ctx is not None:
        temoins += [o.value for o in (ctx.obs.get(track.id) or ()) if o.field == "lrc_duree_audio"]
    for t in temoins:
        try:
            if t and abs(int(float(t)) - int(valeur)) <= MEME_ENREGISTREMENT_S:
                return None
        except (TypeError, ValueError):
            continue
    return Arbitrage(
        arbitrage.sens,
        arbitrage.action,
        f"{arbitrage.raison} — deux catalogues d'accord, rien ne soutient {valeur} s",
        regle="duree.retrait_a_deux_catalogues",
    )


# ── Vidéo ordinaire d'un autre montage (2026-10-27) ────────────────────────

#: Simulée sur toute la base (`scripts/simuler_durees_panneau.py`).
REGLES_VIDEO = frozenset({("duree_isolee", "normal")})


def arbitrage_video_hors_colonne(cas, track, _ctx) -> Arbitrage | None:
    """Le témoin isolé est une VIDÉO ORDINAIRE (`youtube_video`,
    `youtube_officiel`) que deux catalogues d'accord démentent, et la colonne
    a leur durée : ✓ Normal. Aucune donnée ne change — une vidéo ordinaire ne
    fait jamais la durée d'une fiche qui a une plateforme
    (`DISCOGRAPHY_PRIORITIES`), un clip a ses intros et ses fins.

    Deux écarts à `arbitrage_valide`, mesurés sur les 9 cas du 2026-10-27 :
    · la piste YTM et l'audio Topic sont un AUTRE fichier que la vidéo : ils
      la démentent, même si le vote les range dans la même famille (Kanye
      « Only One » : vidéo 245 s, Apple et piste YTM 224 s) ;
    · versions et freestyles ne sont pas rendus à l'humain : rien n'étant
      modifié, l'ambiguïté du titre (décision du 2026-10-20) ne coûte rien
      (Booba « Kayna (Remix) », clip 171 s, catalogues 178-179 s)."""
    from src.enrichment.reconcile import _VIDEOS_ORDINAIRES

    if (cas.detecteur, "normal") not in REGLES_VIDEO or track is None or not track.duration:
        return None
    durees, editions = _durees(track), tuple(track.durees_editions or ())
    autres = {s: d for s, d in durees.items() if s not in _VIDEOS_ORDINAIRES}
    for source in sorted(_VIDEOS_ORDINAIRES):
        d = durees.get(source)
        if not d or _colonne_impactee(track, source):
            continue
        ref = _dementie({**autres, "video": d}, "video", editions, 2)
        if ref is None or abs(int(track.duration) - ref) > MEME_ENREGISTREMENT_S:
            continue
        return Arbitrage(
            f"vidéo ordinaire ({source}) d'un autre montage ; la colonne garde "
            f"{track.duration} s",
            "normal",
            f"{source} {d} s contre {ref} s",
            regle="duree.video_autre_montage",
        )
    return None


# ── Piste YTM ou audio de la page d'un autre montage (2026-11-06) ──────────

#: Validée par l'utilisateur sur la simulation (6 cas / 7).
REGLES_TEMOIN = frozenset({("duree_isolee", "normal")})


def _durees_lues_par_id(track, durees: dict, temoin: str) -> dict:
    """`{source: secondes}` des catalogues lus par un IDENTIFIANT, hors `temoin` :
    Deezer, Apple, la page Spotify, l'audio de la vidéo du lien, chacun si la
    fiche porte son identifiant. ReccoBeats est la voix de Spotify (sans page
    Spotify lue : `durees_du_vote`) ; lu par l'ISRC, il ne lit pas l'ID de la
    fiche, et ne compte que contre un simple hit de recherche."""
    lues = {}
    if track.deezer_id and durees.get("deezer"):
        lues["deezer"] = int(durees["deezer"])
    if track.apple_music_id and durees.get("apple_music"):
        lues["apple_music"] = int(durees["apple_music"])
    if temoin != SOURCE_AUDIO and durees.get(SOURCE_AUDIO):
        lues[SOURCE_AUDIO] = int(durees[SOURCE_AUDIO])
    if track.spotify_id and durees.get("spotify_web"):
        lues["spotify_web"] = int(durees["spotify_web"])
    if (
        track.spotify_id
        and durees.get("reccobeats")
        and (track.audio.reccobeats_resolution != "isrc" or temoin == _HIT_DE_RECHERCHE)
    ):
        lues["reccobeats"] = int(durees["reccobeats"])
    return lues


def arbitrage_temoin_hors_colonne(cas, track, _ctx) -> Arbitrage | None:
    """Le témoin isolé est la piste YTM ou l'audio de la vidéo du lien, DEUX
    catalogues (familles) lus par un identifiant le démentent en s'accordant à
    ± 2 s, et la colonne a leur valeur : ✓ Normal. Aucune donnée ne change, et le
    témoin ne tient pas la colonne (`_colonne_impactee`).

    Pendant de `arbitrage_video_hors_colonne`, qui ne couvre que les vidéos
    ordinaires (6 cas du 2026-11-06 : « (Rap) Superstar » : piste YTM 294 s,
    Deezer et Spotify 255 s, audio 256 s). Versions et génériques ne sont pas
    rendus à l'humain pour la même raison : rien n'est modifié.

    La vidéo que la PAGE désigne vaut plus qu'un hit : à plus de
    `ECART_VERSION_S`, sans piste YTM qui rejoigne les catalogues, ce sont
    peut-être eux qui lisent un autre morceau (Yelawolf « Radio », page
    *Radioactive* : audio et piste YTM 333 s ; Deezer et Spotify 267 s, sur
    *Sometimes Y*). L'humain."""
    if (cas.detecteur, "normal") not in REGLES_TEMOIN or track is None or not track.duration:
        return None
    durees = _durees(track)
    if "manual" in durees:
        return None
    piste = durees.get(_HIT_DE_RECHERCHE)
    for source in (SOURCE_AUDIO, _HIT_DE_RECHERCHE):
        d = durees.get(source)
        lues = _durees_lues_par_id(track, durees, source)
        if not d or not lues or len({famille(s) for s in lues}) < 2:
            continue
        if max(lues.values()) - min(lues.values()) > ECART_FICHIER_S:
            continue
        ref = sorted(lues.values())[len(lues) // 2]
        if abs(int(d) - ref) <= MEME_ENREGISTREMENT_S:
            continue
        if abs(int(track.duration) - ref) > ECART_FICHIER_S or _colonne_impactee(track, source):
            return None
        if (
            source == SOURCE_AUDIO
            and abs(int(d) - ref) > ECART_VERSION_S
            and not (piste and abs(int(piste) - ref) <= ECART_FICHIER_S)
        ):
            return None
        return Arbitrage(
            f"témoin {source} d'un autre montage ; la colonne garde {track.duration} s",
            "normal",
            f"{source} {d} s contre {ref} s ({', '.join(sorted(lues))})",
            regle="duree.temoin_autre_montage",
        )
    return None


def _identites(track) -> tuple:
    return (
        str(track.isrc).upper() if track.isrc else None,
        str(track.deezer_id) if track.deezer_id else None,
        track.spotify_id,
    )


def politique_generique_distincts(cas, track, ctx):
    """Deux titres génériques à la même durée (« Interlude » et « Outro » de
    *Premier mandat*, 50 s) : une COÏNCIDENCE quand chaque fiche a ses propres
    ISRC, ID Deezer et ID Spotify, tous distincts, et que sa durée est
    soutenue par au moins trois catalogues solides (2026-10-29). Le moindre
    identifiant manquant ou partagé : l'humain. ✓ Normal, rien ne change."""
    if cas.detecteur != "generique_duree" or track is None:
        return None
    ids_autres = set((cas.preuves or {}).get("autres") or ())
    autres = [t for t in ctx.disco if t.id in ids_autres]
    if not autres or len(autres) != len(ids_autres):
        return None
    fiches = [track, *autres]
    identites = [_identites(t) for t in fiches]
    for rang in range(3):
        valeurs = [i[rang] for i in identites]
        if None in valeurs or len(set(valeurs)) != len(valeurs):
            return None
    for t in fiches:
        vote = voter(_durees(t), t.duration, editions=tuple(t.durees_editions or ()))
        solides = (vote.pour if vote else set()) - {famille(s) for s in FRAGILES}
        if not vote or vote.nature != SOUTENUE or len(solides) < 3:
            return None
    return Arbitrage(
        "durée réelle, partagée par coïncidence : ✓ Normal",
        "normal",
        f"{track.duration} s ; ISRC, ID Deezer et Spotify distincts, durées soutenues "
        "par 3 catalogues ou plus sur chaque fiche",
        regle="duree.generiques_distincts",
    )


_SONGBPM_PAR_LE_VOTE = politique_durees(3)


def politique_songbpm_version(cas, track, ctx):
    """La page SongBPM d'une VERSION ou d'un titre générique, démentie par au
    moins trois catalogues solides d'accord entre eux, à plus de
    `ECART_VERSION_S` (« Hasta La Vista (Intro) » 203 s contre 14-16 s ;
    « Niagara Falls […] [ChoppedNotSlopped] » 207 s, la version normale,
    contre 252 s) : la même preuve que pour un original
    (`REGLES_VALIDEES`), étendue le 2026-10-29. Un original passe par
    `arbitrage_valide`."""
    if cas.detecteur != "duree_songbpm" or track is None or titre_d_original(track.title):
        return None
    return _SONGBPM_PAR_LE_VOTE(cas, track, ctx)


def _audios_de_la_page(track) -> list:
    """Les vidéos AUDIO que la page Genius lie elle-même, publiées par une
    chaîne « X - Topic » (le fichier du distributeur) et de durée connue."""
    return [
        v
        for v in track.videos or []
        if v.source == "genius_media"
        and v.kind == "audio"
        and v.duration
        and (v.channel or "").endswith(" - Topic")
    ]


def politique_songbpm_audio_de_la_page(cas, track, _ctx):
    """SB1 (2026-10-31) : la durée SongBPM est démentie, de plus de
    `ECART_VERSION_S`, par l'audio Topic que la page Genius lie elle-même, et
    aucun catalogue lu par ID ne la soutient à `ECART_FICHIER_S` : la page
    SongBPM est celle d'une autre version, ses mesures partent (« Cash
    Money » 161 s contre l'audio de la page 138 s). Versions et medleys
    compris (Q3, décision utilisateur 2026-10-31) : le témoin est l'audio que
    la page de la VERSION elle-même lie (« Ego (Live) » 115 s contre 236 s,
    « Material Girls Medley » 238 s contre 279 s)."""
    if cas.detecteur != "duree_songbpm" or track is None:
        return None
    durees = _durees(track)
    sb = durees.get("songbpm")
    audios = _audios_de_la_page(track)
    if not sb or not audios or any(abs(v.duration - sb) <= ECART_VERSION_S for v in audios):
        return None
    if any(
        durees.get(s) and abs(int(durees[s]) - int(sb)) <= ECART_FICHIER_S
        for s in TEMOINS_HORS_VIDEO
    ):
        return None
    a = audios[0]
    return Arbitrage(
        "SongBPM d'une autre version : retirer ses mesures",
        "retirer_songbpm",
        f"SongBPM {sb} s ; audio de la page Genius ({a.channel}) {a.duration} s",
        regle="duree.songbpm_audio_de_la_page",
    )


def politique_duree_songbpm(cas, track, ctx):
    """Une version démentie par 3 catalogues, ou un original démenti par
    l'audio de sa page."""
    return politique_songbpm_version(cas, track, ctx) or politique_songbpm_audio_de_la_page(
        cas, track, ctx
    )
