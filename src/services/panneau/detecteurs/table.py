"""LA table des détecteurs (`DETECTEURS`, artiste, runs), leurs natures, et `detecter`."""

from __future__ import annotations

from src.services.panneau.detecteurs.certifs import certif_avant_sortie, certif_d_un_autre_titre
from src.services.panneau.detecteurs.credits import credits_api_seuls, nature_credits_api
from src.services.panneau.detecteurs.disques import hors_du_disque, meme_projet
from src.services.panneau.detecteurs.doublons import (
    doublon_de_titre,
    doublon_inedit,
    meme_enregistrement,
    meme_place,
    page_et_fiche_plateforme,
)
from src.services.panneau.detecteurs.durees import (
    duree_deezer_dementie,
    duree_isolee,
    duree_songbpm_dementie,
    duree_spotify_dementie,
    generique_meme_duree,
)
from src.services.panneau.detecteurs.jumelles import donnee_de_la_jumelle
from src.services.panneau.detecteurs.liens import (
    liens_proposes,
    nature_lien_propose,
    nature_profils_genius,
    profils_genius,
)
from src.services.panneau.detecteurs.lrc import (
    doublon_par_lrc,
    lrc_d_une_autre_fiche,
    lrc_de_l_original,
    lrc_douteux,
    lrc_session_live,
)
from src.services.panneau.detecteurs.mesures import bpm_desaccord, tonalite_desaccord
from src.services.panneau.detecteurs.pages import (
    creee_sans_trace,
    morceau_cache_annonce,
    page_annotee_sans_trace,
    page_remplacante,
    page_sans_info,
    page_traduction,
)
from src.services.panneau.detecteurs.paroles import paroles_d_une_autre_fiche
from src.services.panneau.detecteurs.samples import type_de_sample_divergent
from src.services.panneau.detecteurs.songbpm import (
    songbpm_copie_de_l_original,
    songbpm_de_l_original,
    songbpm_titre_contenu,
)
from src.services.panneau.detecteurs.spotify import (
    compteur_partage,
    compteur_separe,
    id_catalogue_partage,
    id_spotify_autre_version,
    id_spotify_partage,
    id_spotify_propose,
    identite_derivee,
    soeurs_identite_divergente,
)
from src.services.panneau.detecteurs.videos import (
    coupe_de_catalogue,
    nature_video_etrangere,
    recherche_dementie,
    recherche_perimee,
    video_d_une_autre_chaine,
    video_etrangere,
    video_morte,
    video_trop_longue,
    vues_youtube_anormales,
)
from src.services.panneau.detecteurs.videos_partagees import nature_video_partagee, video_partagee
from src.services.panneau.modele import (
    DECISION,
    INFORMATION,
    NATURES,
    Cas,
    Contexte,
    Detecteur,
    DetecteurArtiste,
    impact,
)
from src.utils.cles_revue import cle_du_cas

#: Détecteurs dont un cas « pour information » reste ouvert aux règles du
#: correcteur (`revue_auto`) : un alias que MusicBrainz ET Discogs donnent se
#: confirme même sans trace dans la discographie (Q1, 2026-10-31).
#: Les crédits 🎫 aussi : ✓ Normal ou indécidable par règle (2026-11-22).
INFORMATIONS_ARBITRABLES = frozenset({"liens_proposes", "credits_api"})


DETECTEURS: tuple[Detecteur, ...] = (
    Detecteur(
        "video_etrangere",
        "Vidéo qui ne nomme pas le morceau",
        "🎬",
        video_etrangere,
        nature_du_cas=nature_video_etrangere,
    ),
    Detecteur(
        "recherche_perimee", "Vidéo de la recherche refusée par le score", "🔎", recherche_perimee
    ),
    Detecteur("vues_ytm", "Vues YouTube anormales", "📈", vues_youtube_anormales),
    Detecteur("duree_songbpm", "Durée SongBPM démentie par YouTube", "⏱️", duree_songbpm_dementie),
    Detecteur("duree_spotify", "Durée de l'ID Spotify démentie", "🎧", duree_spotify_dementie),
    Detecteur("duree_deezer", "Durée de l'ID Deezer démentie", "🎧", duree_deezer_dementie),
    Detecteur("duree_isolee", "Durée d'un témoin démentie par les catalogues", "⏱️", duree_isolee),
    Detecteur(
        "id_spotify_version", "ID Spotify d'une autre version", "🔀", id_spotify_autre_version
    ),
    Detecteur("id_spotify_partage", "Même ID Spotify, deux pages", "👯", id_spotify_partage),
    Detecteur(
        "id_catalogue_partage", "Même ID de catalogue, deux pages", "🪪", id_catalogue_partage
    ),
    Detecteur(
        "identite_derivee",
        "ISRC ou ID Apple d'une page dont l'ID est refusé",
        "🪪",
        identite_derivee,
    ),
    Detecteur("compteur_partage", "Même compteur Spotify, deux fiches", "🧮", compteur_partage),
    Detecteur("compteur_separe", "Compteurs Spotify séparés depuis", "🧮", compteur_separe),
    Detecteur(
        "jumelle_annee", "Donnée partagée avec la jumelle à l'année", "📅", donnee_de_la_jumelle
    ),
    Detecteur(
        "songbpm_titre_contenu",
        "Mesures SongBPM d'un titre contenu",
        "🪆",
        songbpm_titre_contenu,
    ),
    Detecteur("id_spotify_propose", "ID Spotify proposé (SongBPM)", "🆔", id_spotify_propose),
    Detecteur(
        "songbpm_original",
        "Version sans plateforme aux mesures SongBPM de l'original",
        "🪞",
        songbpm_de_l_original,
        formel=True,
    ),
    Detecteur(
        "songbpm_copie", "Version aux mesures de l'original", "🪞", songbpm_copie_de_l_original
    ),
    Detecteur("bpm", "BPM en désaccord", "🥁", bpm_desaccord),
    Detecteur("tonalite", "Tonalité en désaccord", "🎹", tonalite_desaccord),
    Detecteur("lrc_autre_fiche", "LRC d'une autre fiche", "📝", lrc_d_une_autre_fiche, formel=True),
    Detecteur(
        "lrc_original", "Version au LRC de son original", "📝", lrc_de_l_original, formel=True
    ),
    Detecteur(
        "paroles_autre_fiche",
        "Paroles ou LRC de repli d'une autre fiche",
        "📝",
        paroles_d_une_autre_fiche,
    ),
    Detecteur("lrc_douteux", "LRC douteux (40-60 %)", "📝", lrc_douteux),
    Detecteur(
        "lrc_live", "LRC douteux — live, Grünt, COLORS, OKLM, Skyrock", "🎤", lrc_session_live
    ),
    Detecteur("generique_duree", "Titre générique, durée partagée", "🔁", generique_meme_duree),
    Detecteur(
        "certif_autre_titre",
        "Certification d'un autre titre",
        "🏆",
        certif_d_un_autre_titre,
        formel=True,
    ),
    Detecteur("certif_date", "Certification avant la sortie", "🏆", certif_avant_sortie),
    Detecteur("doublon", "Doublon de titre", "👯", doublon_de_titre),
    Detecteur("doublon_lrc", "Même morceau ? (LRC d'une version sœur)", "👯", doublon_par_lrc),
    Detecteur("doublon_inedit", "Inédit en double", "👻", doublon_inedit),
    Detecteur("meme_place", "Deux fiches à la même place d'un disque", "📀", meme_place),
    Detecteur(
        "page_et_plateforme",
        "Fiche sans page au titre d'une page Genius",
        "🪞",
        page_et_fiche_plateforme,
    ),
    Detecteur(
        "meme_enregistrement",
        "Mêmes paroles, même durée : une seule fiche ?",
        "♊",
        meme_enregistrement,
    ),
    Detecteur(
        "page_remplacante",
        "Page Genius supprimée : sa remplaçante ?",
        "📄",
        page_remplacante,
    ),
    Detecteur(
        "hors_du_disque",
        "Fiche absente de la liste Deezer de son disque",
        "💿",
        hors_du_disque,
    ),
    Detecteur(
        "credits_api",
        "Crédits 🎫 non confirmés",
        "🎫",
        credits_api_seuls,
        nature_du_cas=nature_credits_api,
    ),
    Detecteur(
        "sample_type",
        "Samples : type en désaccord (Genius/WhoSampled)",
        "🎼",
        type_de_sample_divergent,
    ),
    Detecteur(
        "creee_sans_trace",
        "Fiche créée par règle, ni sur Spotify ni en vidéo",
        "🌱",
        creee_sans_trace,
    ),
    Detecteur(
        "morceau_cache", "Morceau caché annoncé (paroles ou Discogs)", "🤫", morceau_cache_annonce
    ),
    Detecteur(
        "annotee", "Page « Non-Music » sans sortie officielle", "🏷️", page_annotee_sans_trace
    ),
    Detecteur(
        "video_autre_chaine",
        "Vidéo d'un autre artiste (chaîne et durée)",
        "📺",
        video_d_une_autre_chaine,
    ),
    Detecteur(
        "coupe_catalogue",
        "Coupe de catalogue : la vidéo de la page est le morceau entier",
        "✂️",
        coupe_de_catalogue,
        formel=True,
    ),
    Detecteur(
        "video_trop_longue",
        "Vidéo Genius bien plus longue que le morceau",
        "📏",
        video_trop_longue,
    ),
    Detecteur(
        "recherche_dementie",
        "Vidéo de la recherche : ni le titre ni la durée",
        "🔎",
        recherche_dementie,
    ),
    Detecteur(
        "page_traduction",
        "Page de traduction, pas un morceau",
        "🌐",
        page_traduction,
    ),
    Detecteur(
        "video_morte",
        "Lien vers une vidéo que YouTube n'a plus",
        "🪦",
        video_morte,
    ),
    # Pour INFORMATION (décision utilisateur 2026-10-26, « la vérif manuelle,
    # c'est pour les cas que le code ne peut pas trancher ») : une page qui ne
    # porte rien (ni paroles, ni plateforme, ni album, ni vidéo, ni tiers
    # crédité) ne pèse sur aucune donnée ni aucun visuel — trancher « poubelle
    # ou inédit » n'y changerait rien. 75 fiches au 2026-10-26.
    Detecteur("sans_info", "Page Genius sans info", "🕳️", page_sans_info, nature=INFORMATION),
)


DETECTEURS_ARTISTE: tuple[DetecteurArtiste, ...] = (
    DetecteurArtiste(
        "liens_proposes",
        "Alias / formations proposés",
        "👥",
        liens_proposes,
        nature_du_cas=nature_lien_propose,
    ),
    DetecteurArtiste(
        "video_partagee",
        "Vidéo portée par plusieurs fiches",
        "🎞️",
        video_partagee,
        nature_du_cas=nature_video_partagee,
    ),
    DetecteurArtiste(
        "soeurs_identite", "Lignes sœurs : identité divergente", "🧬", soeurs_identite_divergente
    ),
    DetecteurArtiste("meme_projet", "Éditions : un même projet ?", "💽", meme_projet),
    DetecteurArtiste(
        "profils_genius",
        "Deux profils Genius : une même personne ?",
        "👤",
        profils_genius,
        nature_du_cas=nature_profils_genius,
    ),
)


def _appoint_des_places(track, preuves: dict, ctx: Contexte) -> str:
    """La place des deux fiches sur un même disque, ajoutée au MOTIF d'un 👯
    (2026-10-14) — preuve d'appoint, jamais un cas à elle seule, et hors de la
    clé du cas : un 👯 déjà tranché le reste. Seuls deux numéros d'une même
    source comparable (Deezer, jamais Genius) parlent (`positions_disque`)."""
    from src.utils.positions_disque import appoint_emplacement

    a = ctx.positions.get(track.id) or []
    for autre in preuves.get("autres") or []:
        dit = appoint_emplacement(a, ctx.positions.get(autre) or []) if a else None
        if dit:
            return f" — 📀 {dit}"
    return ""


def detecter(ctx: Contexte, detecteurs=DETECTEURS, detecteurs_artiste=DETECTEURS_ARTISTE):
    """Tous les cas, triés par impact décroissant."""
    cas = []
    for d in detecteurs:
        for t in ctx.disco:
            verdict = d.juger(t, ctx)
            if verdict:
                motif, preuves = verdict
                if d.icone == "👯":
                    motif += _appoint_des_places(t, preuves, ctx)
                poids = preuves.get("impact", impact(t))
                nature = d.nature_du_cas(t, preuves, ctx) if d.nature_du_cas else d.nature
                cle = cle_du_cas(t, preuves)
                cas.append(Cas(d.code, t.id, t.title, motif, poids, preuves, cle, nature))
    for d in detecteurs_artiste:
        for libelle, motif, preuves in d.juger(ctx):
            cle = f"artiste|{libelle}|{preuves.get('kind', '')}"
            nature = d.nature_du_cas(preuves, ctx) if d.nature_du_cas else d.nature
            poids = preuves.get("impact", 0)
            cas.append(Cas(d.code, None, libelle, motif, poids, preuves, cle, nature))
    return sorted(cas, key=lambda c: (-c.impact, c.detecteur, c.morceau))


#: Détecteurs dont les cas viennent des RUNS (oracles réseau), enregistrés dans
#: `revue_signalements` : ils n'ont pas de fonction ici, seulement un libellé.
DETECTEURS_DE_RUN: tuple[DetecteurArtiste, ...] = (
    DetecteurArtiste("kworb_variante", "Kworb : ID d'une autre version", "🔀", None),
    DetecteurArtiste("kworb_id_mal_place", "Kworb : ID sur une autre fiche", "🔀", None),
    DetecteurArtiste("kworb_id_partage", "Kworb : ID porté par deux fiches", "⚠️", None),
    DetecteurArtiste("kworb_doublon", "Kworb : doublon évident", "🔁", None),
    DetecteurArtiste("kworb_ecartee", "Kworb : ligne écartée", "⤫", None),
    DetecteurArtiste("kworb_flou", "Kworb : rapprochement flou", "≈", None),
    # Ses streams ne sont rattachés à rien : rien de faux n'est compté.
    DetecteurArtiste(
        "kworb_non_relie", "Kworb : introuvable en base", "❔", None, nature=INFORMATION
    ),
    DetecteurArtiste("kworb_a_confirmer", "Kworb : même morceau ?", "≟", None),
    DetecteurArtiste("kworb_proposition", "Kworb : variante / remix à classer", "🎚️", None),
    DetecteurArtiste("deezer_absent", "Deezer : morceau absent", "✚", None),
    DetecteurArtiste("deezer_album_absent", "Deezer : disque absent", "💿", None),
    DetecteurArtiste("deezer_version", "Deezer : version absente", "🎚️", None),
    DetecteurArtiste("deezer_apparition", "Deezer : apparition chez un autre", "👥", None),
    DetecteurArtiste("deezer_link_candidate", "Deezer : parution à confirmer", "❓", None),
    DetecteurArtiste("deezer_link_review", "Deezer : lien à revoir", "🔓", None),
    DetecteurArtiste("spotify_audit", "Spotify : identifiant démenti", "🔍", None),
    DetecteurArtiste("spotify_homonymes", "Spotify : homonymes de l'artiste", "👤", None),
    DetecteurArtiste("discogs_contredit", "Discogs : MusicBrainz contredit", "💽", None),
)


CODES_KWORB = tuple(d.code for d in DETECTEURS_DE_RUN if d.code.startswith("kworb_"))


#: Les propositions EN ATTENTE, tirées des `suggestions` du run (pas d'`a_trancher`).
CODES_PROPOSITIONS_KWORB = ("kworb_a_confirmer", "kworb_proposition")


CODES_FORMELS = frozenset(d.code for d in DETECTEURS if d.formel)


def tous_les_detecteurs() -> list:
    return [*DETECTEURS, *DETECTEURS_ARTISTE, *DETECTEURS_DE_RUN]


def par_detecteur(cas: list[Cas]) -> dict[str, int]:
    compte: dict[str, int] = {}
    for c in cas:
        compte[c.detecteur] = compte.get(c.detecteur, 0) + 1
    return compte


def nature_de(code: str) -> str:
    """La nature PAR DÉFAUT des cas d'un détecteur (un détecteur à
    `nature_du_cas` peut en donner une autre cas par cas)."""
    d = next((d for d in tous_les_detecteurs() if d.code == code), None)
    return d.nature if d is not None else DECISION


def par_nature(cas: list[Cas]) -> dict[str, int]:
    """`{nature: nombre}`, les trois natures toujours présentes."""
    compte = dict.fromkeys(NATURES, 0)
    for c in cas:
        compte[c.nature] += 1
    return compte
