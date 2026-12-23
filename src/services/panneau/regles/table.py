"""LA table des règles branchées (`REGLES`) et l'aiguillage des familles étendues."""

from __future__ import annotations

from collections.abc import Callable

from src.services.panneau.modele import Arbitrage, Politique
from src.services.panneau.regles.credits import REGLES_CREDITS_API
from src.services.panneau.regles.deezer import REGLES_DEEZER
from src.services.panneau.regles.durees import (
    REGLES_TEMOIN,
    REGLES_VALIDEES,
    REGLES_VIDEO,
    REGLES_VOTE_DEUX,
    politique_duree_songbpm,
    politique_durees,
    politique_generique_distincts,
)
from src.services.panneau.regles.hors_disque import REGLES_HORS_DISQUE
from src.services.panneau.regles.kworb import politique_id_au_titre_nu, politique_kworb_proposition
from src.services.panneau.regles.liens import politique_alias
from src.services.panneau.regles.liens_deezer import REGLES_LIENS_DEEZER, politique_liens_deezer
from src.services.panneau.regles.lrc import politique_lrc, politique_paroles_autre_fiche
from src.services.panneau.regles.mesures import (
    politique_bpm,
    politique_songbpm_titre_contenu,
    politique_tonalite,
)
from src.services.panneau.regles.pages import (
    politique_doublon,
    politique_jumelle_annee,
    politique_non_musique,
    politique_page_traduction,
)
from src.services.panneau.regles.spotify import (
    REGLES_CATALOGUE,
    REGLES_COMPTEUR,
    REGLES_ID_PARTAGE,
    REGLES_ID_PROPOSE,
    politique_id_spotify_version,
    politique_spotify_confirme,
)
from src.services.panneau.regles.videos import (
    politique_recherche_dementie,
    politique_recherche_perimee,
    politique_video_autre_chaine,
    politique_video_etrangere,
    politique_video_morte,
    politique_video_partagee,
    politique_video_trop_longue,
)

# ── Familles « audio, LRC, alias, liens Deezer à confirmer » — 2026-10-26 ───

#: Décision utilisateur 2026-10-26 : « trancher tout ce qu'on peut, la vérif
#: manuelle c'est pour les cas que le code ne peut pas trancher ». Chaque
#: politique a été simulée sur toute la base PUIS confrontée à un témoin
#: indépendant de ce qu'elle change ; deux ont été affinées pour cela (BPM :
#: une page SongBPM à la durée des catalogues est le même morceau ; LRC : un
#: retrait exige un LRC qui s'arrête bien avant la fin de la fiche).
REGLES_ETENDUES = frozenset(
    {
        ("bpm", "normal"),
        ("bpm", "retirer_songbpm"),
        ("tonalite", "normal"),
        ("lrc_douteux", "retirer_lrc"),
        ("lrc_live", "retirer_lrc"),
        ("doublon_lrc", "retirer_lrc"),
        # 2026-12-22 : LRC calé sur l'audio de la fiche ; vidéo jugée sur ses
        # durées et sa chaîne ; ID Kworb au titre nu d'un disque live.
        ("doublon_lrc", "normal"),
        ("video_etrangere", "normal"),
        ("video_etrangere", "retirer_video_recherche"),
        ("kworb_variante", "normal"),
        ("liens_proposes", "confirmer_lien"),
        # 2026-11-06 : formation MusicBrainz + Discogs, « collectif » par défaut.
        ("liens_proposes", "confirmer_formation"),
        # 2026-11-13 (R4) : formation prouvée par les morceaux Genius du membre.
        ("liens_proposes", "confirmer_formation_genius"),
        # 2026-11-22 : noms SÛRS de l'artiste et de ses membres confirmés
        # (`utils.liens_proposes`) — nom civil, autre nom d'un membre, nom d'un
        # membre pris pour un alias de la formation, membre d'une personne.
        ("liens_proposes", "taire_lien"),
        ("liens_proposes", "refuser_lien"),
        ("deezer_link_candidate", "deezer_appliquer"),
        ("deezer_link_candidate", "normal"),
        ("kworb_proposition", "kworb_tiers"),
        # 2026-11-23, décision utilisateur : la variante d'une fiche, sommée à
        # ± 2 s de sa durée indépendante, sinon fiche à part
        # (`juger_variante_kworb`) ; simulée sur les 17 propositions du panneau :
        # 6 sommées, 2 fiches, 9 à l'humain.
        ("kworb_proposition", "kworb_sommer"),
        ("kworb_proposition", "kworb_version"),
        # 2026-10-27 : simulée sur toute la base (41 vidéos partagées sur 90),
        # témoins d'accord (album vu par la recherche, durées de catalogue).
        ("video_partagee", "retirer_video_partagee"),
        # 2026-10-29 : 7 liens sur 11, artiste étranger ou autre remix montrés.
        ("recherche_perimee", "retirer_video_recherche"),
        # 2026-10-29 : « titre + année nue », règle décidée par l'utilisateur
        # (rapport `titre_annee_2026-10-27.md` du studio), simulée sur la copie.
        ("jumelle_annee", "retirer_songbpm"),
        ("jumelle_annee", "retirer_getsongbpm"),
        ("jumelle_annee", "retirer_lrc"),
        ("jumelle_annee", "retirer_video_recherche"),
        # 2026-10-29 : 3 cas sur 6 ; témoins la fiche de la version que Spotify
        # nomme (son propre ID, sa durée) et Deezer / Apple de la fiche.
        ("id_spotify_version", "normal"),
        # 2026-11-02 : pages « Non-Music » (décision utilisateur 2026-11-01),
        # témoin les 10 pages tranchées à la main ; Eminem, 16 / 16.
        ("annotee", "normal"),
        ("annotee", "desactiver_non_musique"),
        ("annotee", "supprimer_non_musique"),
        # 2026-10-29, décision utilisateur (« si on est sûr avec les data […]
        # au moindre doute, on tranche pas ») : versions et titres génériques
        # entrent quand les catalogues suffisent à la preuve.
        ("generique_duree", "normal"),
        ("duree_songbpm", "retirer_songbpm"),
        # 2026-10-29, décision utilisateur : la chaîne d'un autre artiste ET une
        # durée que toutes celles de la fiche démentent (e62, e63).
        ("video_autre_chaine", "retirer_video_recherche"),
        # 2026-10-29 : mesures SongBPM posées par un titre CONTENU avant la
        # garde de pose `cccebc7`, retirées de la fiche que ses catalogues
        # démentent quand ceux de l'autre les confirment (simulée sur la copie).
        # 2026-10-30, décision utilisateur : selon la relation des deux titres,
        # toute la mesure (autre morceau) ou la durée seule (coupe), refusée
        # champ par champ (`mesure_songbpm`) ; simulée sur une copie, chaque
        # décision confrontée aux paroles Genius et aux catalogues.
        ("songbpm_titre_contenu", "retirer_champs_songbpm"),
        # 2026-10-30 : vidéo Genius muette plus de 3 fois plus longue que le
        # morceau (concert, émission, compilation) ; simulée sur la copie,
        # 4 liens, chacun confronté à son titre (aucun n'est le morceau).
        ("video_trop_longue", "retirer_video_recherche"),
        # 2026-11-01 : vidéo de la recherche au titre non équivalent, démentie
        # de plus de 10 s par 2 catalogues lus par ID ; simulée sur la base,
        # 6 vidéos, chacune un autre morceau ou une autre partie.
        ("recherche_dementie", "retirer_video_recherche"),
        # 2026-11-06, décision utilisateur : page de traduction ; 9 fiches, toutes
        # des traductions, ni « Lost in Translation », ni les « (english version) ».
        ("page_traduction", "supprimer_non_musique"),
        # 2026-11-06, décision utilisateur (`revue.VIDEOS_MORTES_BRANCHEES`) : lien
        # d'une vidéo que YouTube a répondu ne pas avoir ; refus de règle.
        ("video_morte", "retirer_video_recherche"),
        # 2026-10-31 (LD1, rapport panneau-familles) : LRC LRCLIB calé sur un
        # audio que 2 catalogues lus par ID confirment ; 3 / 22 sur la copie.
        ("lrc_douteux", "normal"),
        ("lrc_live", "normal"),
        # 2026-10-31 (SP1) : ID Spotify confirmé par Apple ou Deezer lus par
        # leur ID ; 2 / 8 sur la copie (Take 'Em High, Ghetto).
        ("duree_spotify", "normal"),
        # 2026-10-31 (D1) : deux pages au même titre, artistes crédités
        # différents (adresse Genius) et paroles communes < 0,9 ; 6 / 13.
        ("doublon", "normal"),
        # 2026-10-31 : LRC de l'autre fiche sur une fiche que rien ne publie ;
        # simulée sur la base, 5 / 5 cas du panneau (Gyrophare / Garcimore…),
        # témoin la fin du LRC de l'autre fiche à 2-16 s près.
        ("paroles_autre_fiche", "retirer_lrc"),
    }
)


_POLITIQUE_PAR_DETECTEUR: dict[str, Callable] = {
    "annotee": politique_non_musique,
    "recherche_dementie": politique_recherche_dementie,
    "video_morte": politique_video_morte,
    "page_traduction": politique_page_traduction,
    "doublon": politique_doublon,
    "duree_spotify": politique_spotify_confirme,
    "video_trop_longue": politique_video_trop_longue,
    "video_autre_chaine": politique_video_autre_chaine,
    "generique_duree": politique_generique_distincts,
    "duree_songbpm": politique_duree_songbpm,
    "id_spotify_version": politique_id_spotify_version,
    "bpm": politique_bpm,
    "tonalite": politique_tonalite,
    "lrc_douteux": politique_lrc,
    "lrc_live": politique_lrc,
    "doublon_lrc": politique_lrc,
    "liens_proposes": politique_alias,
    "deezer_link_candidate": politique_liens_deezer,
    "kworb_proposition": politique_kworb_proposition,
    "video_partagee": politique_video_partagee,
    "recherche_perimee": politique_recherche_perimee,
    "jumelle_annee": politique_jumelle_annee,
    "songbpm_titre_contenu": politique_songbpm_titre_contenu,
    "paroles_autre_fiche": politique_paroles_autre_fiche,
    "video_etrangere": politique_video_etrangere,
    "kworb_variante": politique_id_au_titre_nu,
}


def arbitrage_etendu(cas, track, ctx) -> Arbitrage | None:
    """L'arbitrage des familles étendues du 2026-10-26, si sa (détecteur,
    action) est validée."""
    juger = _POLITIQUE_PAR_DETECTEUR.get(cas.detecteur)
    if juger is None:
        return None
    arbitrage = juger(cas, track, ctx)
    if arbitrage is not None and (cas.detecteur, arbitrage.action) in REGLES_ETENDUES:
        return arbitrage
    return None


#: LA table des règles branchées : famille → (détecteur, action), dans l'ordre où
#: elles jugent (la première qui se prononce l'emporte, `revue_auto.cas_par_regle`).
REGLES: dict[str, frozenset[tuple[str, str]]] = {
    "durees": REGLES_VALIDEES | REGLES_VOTE_DEUX,
    "id_propose": REGLES_ID_PROPOSE,
    "deezer": REGLES_DEEZER,
    "liens_deezer": REGLES_LIENS_DEEZER,
    "id_partage": REGLES_ID_PARTAGE,
    "etendues": REGLES_ETENDUES,
    "catalogue": REGLES_CATALOGUE,
    "compteur": REGLES_COMPTEUR,
    "video": REGLES_VIDEO,
    "temoin": REGLES_TEMOIN,
    "hors_disque": REGLES_HORS_DISQUE,
    "credits_api": REGLES_CREDITS_API,
}


POLITIQUES: tuple[Politique, ...] = (
    Politique(
        "durees_vote_3",
        ("duree_spotify", "duree_deezer", "duree_isolee", "duree_songbpm", "generique_duree"),
        "Durées : vote des catalogues, 3 catalogues solides d'accord contre la valeur",
        politique_durees(3),
    ),
    Politique(
        "durees_vote_2",
        ("duree_spotify", "duree_deezer", "duree_isolee", "duree_songbpm", "generique_duree"),
        "Durées : vote des catalogues, 2 catalogues solides d'accord contre la valeur",
        politique_durees(2),
    ),
    Politique(
        "liens_deezer",
        ("deezer_link_candidate", "deezer_link_review"),
        "Liens Deezer : ISRC, ou durée indépendante à 2 s + même titre ; vote contre",
        politique_liens_deezer,
    ),
    Politique(
        "bpm_une_voix",
        ("bpm",),
        "BPM : ReccoBeats et SongBPM sont une seule voix ; une seule voix contre",
        politique_bpm,
    ),
    Politique(
        "tonalite_une_voix",
        ("tonalite",),
        "Tonalité : ReccoBeats et SongBPM sont une seule voix ; une seule voix contre",
        politique_tonalite,
    ),
    Politique(
        "lrc",
        ("lrc_douteux", "lrc_live", "doublon_lrc"),
        "LRC : celui d'une autre fiche (≥ 90 %), minuté au-delà de la durée, "
        "ou d'une autre prise",
        politique_lrc,
    ),
    Politique(
        "alias",
        ("liens_proposes",),
        "Alias proposés : MusicBrainz ET Discogs, ou MusicBrainz « nom d'artiste »",
        politique_alias,
    ),
)
