"""Table de mapping rôle → CreditRole, partagée par tous les parseurs de crédits.

Extraite de ``GeniusScraperV3._map_genius_role_to_enum`` et élargie aux
libellés YouTube (Topic, clip) et Spotify (« Produit par », « Écrit par »…).
"""

from __future__ import annotations

import re

from src.models.track import CreditRole

#: Libellés de la section crédits d'une page Genius qui ne sont PAS des crédits
#: (métadonnées du morceau). Partagé par le scrape et la voie API : deux
#: copies finiraient par diverger.
LIBELLES_HORS_CREDITS = (
    "album",
    "released on",
    "released in",
    "release date",
    "expected",
    "genre",
    "tags",
)

#: Ce que les contributeurs Genius tapent FAUTE DE SAVOIR, dans un champ en
#: texte libre (« Recorded At » : « N/A » sur deux « references » de Kanye,
#: « ??? » sur un mashup — mesuré 2026-09-26, seuls cas sur toute la base).
#: « na » et « none » n'y sont PAS : ils pourraient nommer quelqu'un.
#: « Deleted Artist » : ce que Genius affiche à la place d'un compte d'artiste
#: supprimé (2026-11-15 : 3 Producer lus sur des pages, 1 Writer par l'API).
_VALEURS_VIDES = frozenset(
    {"n/a", "n.a.", "n.a", "unknown", "inconnu", "tbd", "tba", "deleted artist"}
)


def valeur_vide(nom: str | None) -> bool:
    """Ce « nom » ne désigne personne : « N/A », « ??? », « - », « Deleted Artist »…
    Seul juge, à l'entrée de chaque source (pages et API Genius, descriptions
    YouTube) comme dans l'invariant d'audit `credit_sans_personne`."""
    n = (nom or "").strip().lower()
    return n in _VALEURS_VIDES or not any(ch.isalnum() for ch in n)


#: Les sources dont le NOM d'un crédit est découpé dans un texte par nos
#: lecteurs. Genius (pages, API, héritage) donne des ENTITÉS : « Beat By
#: Jeff », « Space Migration Tour: San Diego », même « Studio Méga (Paris »
#: y sont des noms.
SOURCES_DE_TEXTE = ("youtube_clip", "youtube_topic", "discogs", "deezer", "spotify_web", "kworb")


def nom_tronque(nom: str | None) -> bool:
    """Une parenthèse (ou un crochet) fermée avant d'être ouverte, ou restée
    ouverte : le nom est un morceau de texte mal découpé, pas une personne.
    « Alpha 5.20) / Syndrome de Stockholm (feat. Sefyu) / La Rue En Direct
    (feat. Alonzo & Sinik » (contributeur Deezer de « Le Mal Qu'on Fait »),
    « Bobine) pour La Sucrerie » (description de clip) : 8 / 8 noms de
    sources de texte, mesuré le 2026-12-18."""
    for ouvrante, fermante in (("(", ")"), ("[", "]")):
        profondeur = 0
        for ch in nom or "":
            if ch == ouvrante:
                profondeur += 1
            elif ch == fermante:
                profondeur -= 1
                if profondeur < 0:
                    return True
        if profondeur:
            return True
    return False


def ne_designe_personne(nom: str | None, source: str | None) -> bool:
    """Juge de l'invariant `credit_sans_personne` et de son rattrapage : un nom
    vide (`valeur_vide`), ou découpé de travers dans un texte (`nom_tronque`,
    sources de texte seulement)."""
    return valeur_vide(nom) or (source in SOURCES_DE_TEXTE and nom_tronque(nom))


_EXACT: dict[str, CreditRole] = {
    # Chaque rôle est atteint par SON libellé : 21 ne l'étaient pas, et 31 961
    # crédits « Copyright © », « Mixed At », « Drum Programmer »… dormaient en
    # Other (2026-12-23).
    **{r.value: r for r in CreditRole if r is not CreditRole.OTHER},
    # --- Genius / anglais standard ---
    "Producer": CreditRole.PRODUCER,
    "Producers": CreditRole.PRODUCER,
    "Co-Producer": CreditRole.CO_PRODUCER,
    "Executive Producer": CreditRole.EXECUTIVE_PRODUCER,
    "Vocal Producer": CreditRole.VOCAL_PRODUCER,
    "Additional Production": CreditRole.ADDITIONAL_PRODUCTION,
    "Writer": CreditRole.WRITER,
    "Writers": CreditRole.WRITER,
    "Songwriter": CreditRole.WRITER,
    "Songwriters": CreditRole.WRITER,
    "Composer": CreditRole.COMPOSER,
    "Composers": CreditRole.COMPOSER,
    "Lyricist": CreditRole.LYRICIST,
    "Lyricists": CreditRole.LYRICIST,
    "Arranger": CreditRole.ARRANGER,
    "Arrangers": CreditRole.ARRANGER,
    "Programmer": CreditRole.PROGRAMMER,
    "Mixing Engineer": CreditRole.MIXING_ENGINEER,
    "Mix Engineer": CreditRole.MIXING_ENGINEER,
    "Mastering Engineer": CreditRole.MASTERING_ENGINEER,
    "Recording Engineer": CreditRole.RECORDING_ENGINEER,
    "Engineer": CreditRole.ENGINEER,
    "Vocals": CreditRole.VOCALS,
    "Lead Vocals": CreditRole.LEAD_VOCALS,
    "Background Vocals": CreditRole.BACKGROUND_VOCALS,
    "Additional Vocals": CreditRole.ADDITIONAL_VOCALS,
    "Choir": CreditRole.CHOIR,
    "Label": CreditRole.LABEL,
    "Publisher": CreditRole.PUBLISHER,
    "Distributor": CreditRole.DISTRIBUTOR,
    "Guitar": CreditRole.GUITAR,
    "Bass Guitar": CreditRole.BASS_GUITAR,
    "Acoustic Guitar": CreditRole.ACOUSTIC_GUITAR,
    "Electric Guitar": CreditRole.ELECTRIC_GUITAR,
    "Drums": CreditRole.DRUMS,
    "Piano": CreditRole.PIANO,
    "Keyboard": CreditRole.KEYBOARD,
    "Keyboards": CreditRole.KEYBOARD,
    "Synthesizer": CreditRole.SYNTHESIZER,
    "Bass": CreditRole.BASS,
    "Percussion": CreditRole.PERCUSSION,
    "Violin": CreditRole.VIOLIN,
    "Cello": CreditRole.CELLO,
    "Strings": CreditRole.STRINGS,
    "Trumpet": CreditRole.TRUMPET,
    "Saxophone": CreditRole.SAXOPHONE,
    "Trombone": CreditRole.TROMBONE,
    "Scratches": CreditRole.SCRATCHES,
    "Art Direction": CreditRole.ART_DIRECTION,
    "Artwork": CreditRole.ARTWORK,
    "Graphic Design": CreditRole.GRAPHIC_DESIGN,
    "Photography": CreditRole.PHOTOGRAPHY,
    "Illustration": CreditRole.ILLUSTRATION,
    "Video Director": CreditRole.VIDEO_DIRECTOR,
    "Video Producer": CreditRole.VIDEO_PRODUCER,
    "Video Director of Photography": CreditRole.VIDEO_DIRECTOR_OF_PHOTOGRAPHY,
    "Video Cinematographer": CreditRole.VIDEO_CINEMATOGRAPHER,
    "Video Digital Imaging Technician": CreditRole.VIDEO_DIGITAL_IMAGING_TECHNICIAN,
    "Video Camera Operator": CreditRole.VIDEO_CAMERA_OPERATOR,
    "Video Drone Operator": CreditRole.VIDEO_DRONE_OPERATOR,
    "Video Set Decorator": CreditRole.VIDEO_SET_DECORATOR,
    "Video Editor": CreditRole.VIDEO_EDITOR,
    "Video Colorist": CreditRole.VIDEO_COLORIST,
    "Featuring": CreditRole.FEATURED,
    "Remixer": CreditRole.REMIXER,
    "Remixed By": CreditRole.REMIXER,
    "Remix": CreditRole.REMIXER,
    "Sample": CreditRole.SAMPLE,
    "A&R": CreditRole.A_AND_R,
    # --- YouTube Topic (libellés distributeurs, EN) ---
    "Vocalist": CreditRole.VOCALS,
    "Music By": CreditRole.PRODUCER,
    # --- Spotify / YouTube (FR) ---
    "Produit par": CreditRole.PRODUCER,
    "Écrit par": CreditRole.WRITER,
    "Interprété par": CreditRole.VOCALS,
    "Paroles": CreditRole.LYRICIST,
    "Composition": CreditRole.COMPOSER,
    "Source": CreditRole.LABEL,
    # --- Spotify / YouTube (EN, variantes) ---
    "Written By": CreditRole.WRITER,
    "Performed By": CreditRole.VOCALS,
    "Produced By": CreditRole.PRODUCER,
    "Mixed By": CreditRole.MIXING_ENGINEER,
    "Mastered By": CreditRole.MASTERING_ENGINEER,
    "Recorded By": CreditRole.RECORDING_ENGINEER,
}

_EXACT_LOWER: dict[str, CreditRole] = {k.lower(): v for k, v in _EXACT.items()}


def _mots(lower: str) -> list[str]:
    """Les MOTS d'un libellé : « Co-Producer » → ["co", "producer"]."""
    return re.findall(r"[a-z0-9&]+", lower)


def _commence(mots: list[str], *prefixes: str) -> bool:
    """Un mot commence par l'un des préfixes (« mix » couvre mix/mixing/mixed,
    jamais « remix », qui n'est pas un travail d'ingénieur de mixage)."""
    return any(m.startswith(p) for m in mots for p in prefixes)


def map_role(label: str) -> CreditRole:
    """Convertit un libellé de rôle en ``CreditRole``.

    Trois niveaux : correspondance exacte, insensible à la casse, puis
    heuristiques par MOTS (vidéo → production → ingénierie → voix → guitare).
    Jamais par sous-chaîne nue : « co » ⊂ « Record Producer » en faisait un
    co-producteur (2026-09-24).
    """
    if label in _EXACT:
        return _EXACT[label]

    lower = label.lower()
    if lower in _EXACT_LOWER:
        return _EXACT_LOWER[lower]

    mots = _mots(lower)

    # « Engineered At », « Produced At » : un LIEU, pas un ingénieur ni un
    # producteur (128 studios rangés en Engineer, 2026-12-23).
    if mots[-1:] == ["at"]:
        return CreditRole.OTHER

    if "video" in mots:
        if "director" in mots and "photography" in mots:
            return CreditRole.VIDEO_DIRECTOR_OF_PHOTOGRAPHY
        # « Casting Director », « 1st Assistant Director », « Art Director » : un
        # autre métier que le réalisateur ; « Sound Editor », que le monteur
        # (2026-12-23).
        if "director" in mots and _commence(
            mots, "casting", "art", "assistant", "production", "crew"
        ):
            return CreditRole.OTHER
        if "editor" in mots and "sound" in mots:
            return CreditRole.OTHER
        if "director" in mots:
            return CreditRole.VIDEO_DIRECTOR
        if _commence(mots, "producer"):
            return CreditRole.VIDEO_PRODUCER
        if "cinematographer" in mots:
            return CreditRole.VIDEO_CINEMATOGRAPHER
        if "camera" in mots:
            return CreditRole.VIDEO_CAMERA_OPERATOR
        if "drone" in mots:
            return CreditRole.VIDEO_DRONE_OPERATOR
        if "editor" in mots:
            return CreditRole.VIDEO_EDITOR
        if "colorist" in mots:
            return CreditRole.VIDEO_COLORIST
        if "decorator" in mots:
            return CreditRole.VIDEO_SET_DECORATOR
        return CreditRole.OTHER

    if _commence(mots, "producer", "coproducer"):
        # La postproduction et l'assistant ne produisent pas le morceau ;
        # « Associate Producer », si (décision utilisateur 2026-12-23).
        if "post" in mots or _commence(mots, "assistant", "asst"):
            return CreditRole.OTHER
        if "co" in mots or "coproducer" in mots:
            return CreditRole.CO_PRODUCER
        if "executive" in mots:
            return CreditRole.EXECUTIVE_PRODUCER
        if _commence(mots, "vocal"):
            return CreditRole.VOCAL_PRODUCER
        return CreditRole.PRODUCER

    if _commence(mots, "engineer"):
        assistant = _commence(mots, "assistant", "asst")
        if _commence(mots, "mix"):
            return CreditRole.ASSISTANT_MIXING_ENGINEER if assistant else CreditRole.MIXING_ENGINEER
        if _commence(mots, "master"):
            return (
                CreditRole.ASSISTANT_MASTERING_ENGINEER
                if assistant
                else CreditRole.MASTERING_ENGINEER
            )
        if _commence(mots, "record"):
            return (
                CreditRole.ASSISTANT_RECORDING_ENGINEER
                if assistant
                else CreditRole.RECORDING_ENGINEER
            )
        return CreditRole.ASSISTANT_ENGINEER if assistant else CreditRole.ENGINEER

    # « Vocal Samples », « Voice Samples », « Sampling » : un SAMPLE, pas une
    # voix — sans ce test « Vocal Samples » tombait en VOCALS, et
    # `participation` en faisait un feat (10 fiches, 2026-09-26).
    # Mais un libellé qui commence par « sampl » ne nomme pas toujours ce qui est
    # samplé (2026-11-20, 19 crédits sur 294) : « Sample Clearance » est la
    # société qui négocie les droits (Kanye, *Graduation* : « Eric Weissman Music
    # Licensing, Inc »), « Sampler » qui en JOUE (Frank Ocean, *White Ferrari*),
    # « Sample Programmer » / « Sample Arranger » un métier de production.
    if _commence(mots, "sampl"):
        if "sampler" in mots or _commence(mots, "clearance", "licens"):
            return CreditRole.OTHER
        if _commence(mots, "programm"):
            return CreditRole.PROGRAMMER
        if _commence(mots, "arrang"):
            return CreditRole.ARRANGER
        return CreditRole.SAMPLE

    if _commence(mots, "vocal"):
        # Un métier SUR la voix n'est pas un chanteur (« Vocal Editor » 72,
        # « Vocal Arranger » 39, « Additional Vocal Production », 2026-12-23).
        if _commence(mots, "production"):
            return CreditRole.VOCAL_PRODUCER
        if _commence(mots, "arrang"):
            return CreditRole.ARRANGER
        if _commence(mots, "programm"):
            return CreditRole.PROGRAMMER
        if _commence(mots, "edit", "effect", "direct", "coach"):
            return CreditRole.OTHER
        if "lead" in mots:
            return CreditRole.LEAD_VOCALS
        if "background" in mots or "backing" in mots:
            return CreditRole.BACKGROUND_VOCALS
        if "additional" in mots:
            return CreditRole.ADDITIONAL_VOCALS
        return CreditRole.VOCALS

    if _commence(mots, "guitar"):
        if "bass" in mots:
            return CreditRole.BASS_GUITAR
        if "acoustic" in mots:
            return CreditRole.ACOUSTIC_GUITAR
        if "electric" in mots:
            return CreditRole.ELECTRIC_GUITAR
        if "rhythm" in mots:
            return CreditRole.RHYTHM_GUITAR
        return CreditRole.GUITAR

    return CreditRole.OTHER


# ── Libellés des distributeurs (descriptions YouTube « Topic ») ───────────────
#
# Un tiers des crédits Topic tombait en OTHER (2026-12-22 : 4 370 en base). Table
# À PART de `_EXACT` : elle perd le détail (« Tenor Saxophone » → Saxophone) que
# Genius garde en « Other / libellé ». Un libellé ajouté à `_EXACT` ou `_DISCOGS`
# se rejoue sur la base (`scripts/reclass_credit_roles.py`). Clé : `_compact`, les distributeurs écrivent
# « Additionalproducer », « A& R », « Re- Mixer ».

_TOPIC: dict[str, tuple[CreditRole, ...]] = {
    "composerlyricist": (CreditRole.COMPOSER, CreditRole.LYRICIST),
    "author": (CreditRole.LYRICIST,),
    "featuredartist": (CreditRole.FEATURED,),
    "beatmaker": (CreditRole.PRODUCER,),
    "musicproduction": (CreditRole.PRODUCER,),
    "production": (CreditRole.PRODUCER,),
    "additionalproducer": (CreditRole.ADDITIONAL_PRODUCTION,),
    "programming": (CreditRole.PROGRAMMER,),
    "keyboardsprogramming": (CreditRole.PROGRAMMER,),
    "keyboardsprogrammer": (CreditRole.PROGRAMMER,),
    "synthesizerprogramming": (CreditRole.PROGRAMMER,),
    "drumprogrammer": (CreditRole.DRUM_PROGRAMMER,),
    "rhythmprogrammer": (CreditRole.DRUM_PROGRAMMER,),
    "recordingarranger": (CreditRole.ARRANGER,),
    "workarranger": (CreditRole.ARRANGER,),
    "stringarranger": (CreditRole.ARRANGER,),
    "rhythmarranger": (CreditRole.ARRANGER,),
    "coarranger": (CreditRole.ARRANGER,),
    "mixer": (CreditRole.MIXING_ENGINEER,),
    "assistantmixer": (CreditRole.ASSISTANT_MIXING_ENGINEER,),
    "additionalmixer": (CreditRole.ADDITIONAL_MIXING,),
    "masterer": (CreditRole.MASTERING_ENGINEER,),
    "recordingassistant": (CreditRole.ASSISTANT_RECORDING_ENGINEER,),
    "studiopersonnel": (CreditRole.STUDIO_PERSONNEL,),
    "remixer": (CreditRole.REMIXER,),
    "rap": (CreditRole.VOCALS,),
    "rapvocalist": (CreditRole.VOCALS,),
    "bassvocalist": (CreditRole.VOCALS,),
    "spokenword": (CreditRole.VOCALS,),
    "spokenvoice": (CreditRole.VOCALS,),
    "additionalvocalist": (CreditRole.ADDITIONAL_VOCALS,),
    "choirmember": (CreditRole.CHOIR,),
    "keyboards": (CreditRole.KEYBOARD,),
    "additionalkeyboards": (CreditRole.KEYBOARD,),
    "additionalsynthesizer": (CreditRole.SYNTHESIZER,),
    "viola": (CreditRole.VIOLA,),
    "organ": (CreditRole.ORGAN,),
    "doublebass": (CreditRole.BASS,),
    "electricbass": (CreditRole.BASS,),
    "tenorsaxophone": (CreditRole.SAXOPHONE,),
    "musicpublisher": (CreditRole.PUBLISHER,),
    "a&r": (CreditRole.A_AND_R,),
    "aandr": (CreditRole.A_AND_R,),
    "a&rdirection": (CreditRole.A_AND_R,),
    "a&rdirector": (CreditRole.A_AND_R,),
    "a&rmanager": (CreditRole.A_AND_R,),
    "coverdesign": (CreditRole.ARTWORK,),
    "artdirector": (CreditRole.ART_DIRECTION,),
    "graphicartist": (CreditRole.GRAPHIC_DESIGN,),
}

#: « X interprète » : ne dit rien de plus que la ligne « Titre · Artiste ».
_INTERPRETE = frozenset({"associatedperformer", "mainartist", "artist", "performer", "performance"})


def _compact(label: str) -> str:
    return re.sub(r"[^a-z0-9&]", "", label.lower())


def est_libelle_d_interprete(label: str) -> bool:
    """« Associated Performer », « Main Artist »… : une présence, pas un travail."""
    return _compact(label) in _INTERPRETE


def roles_topic(label: str) -> list[tuple[CreditRole, str | None]]:
    """PUR. Les `(rôle, détail)` d'un libellé Topic. Un rôle inconnu garde son
    libellé en détail, comme chez Genius et Discogs."""
    label = " ".join(label.split())
    role = map_role(label)
    if role is not CreditRole.OTHER:
        return [(role, None)]
    connus = _TOPIC.get(_compact(label))
    return [(r, None) for r in connus] if connus else [(CreditRole.OTHER, label)]


# ── Libellés de Discogs ───────────────────────────────────────────────────────
#
# « Producer [Additional], Mixed By » : plusieurs rôles séparés par des virgules,
# chacun suivi d'un qualificatif entre crochets. La table d'avant cherchait par
# sous-chaîne dans le libellé ENTIER et ne gardait qu'un rôle (mesuré sur les
# 5 859 disques du brut, 2026-12-23) : 9 498 crédits en perdaient au moins un
# (parolier 2 421, producteur 1 505), 2 524 « Engineer [Assistant] » passaient
# pour l'ingénieur, « Sound Designer » pour un graphiste, « Editor [Digital
# Editing] » pour un monteur vidéo. Ici : par mots entiers, un crédit par rôle.

#: Ce que `map_role` ne sait pas des mots de Discogs. `OTHER` y est une DÉCISION :
#: l'oracle Genius est partagé sur « Music By » et « Realization » (2026-09-03) ;
#: produire une compilation ou une réédition n'est pas produire le morceau.
_DISCOGS: dict[str, CreditRole] = {
    "music by": CreditRole.OTHER,
    "realization": CreditRole.OTHER,
    "compilation producer": CreditRole.OTHER,
    "reissue producer": CreditRole.OTHER,
    "samples": CreditRole.OTHER,
    "programmed by": CreditRole.PROGRAMMER,
    "drum programming": CreditRole.DRUM_PROGRAMMER,
    "arranged by": CreditRole.ARRANGER,
    "composed by": CreditRole.COMPOSER,
    "lyrics by": CreditRole.LYRICIST,
    "words by": CreditRole.LYRICIST,
    "remastered by": CreditRole.MASTERING_ENGINEER,
    # Gravure : oracle 6/6 « Mastering Engineer » (2026-09-03), 20/20 (2026-12-23).
    "lacquer cut by": CreditRole.MASTERING_ENGINEER,
    "direct metal mastering by": CreditRole.MASTERING_ENGINEER,
    "instrumentation by": CreditRole.INSTRUMENTATION,
    "double bass": CreditRole.BASS,
    "contrabass": CreditRole.BASS,
    "acoustic bass": CreditRole.BASS,
    "electric bass": CreditRole.BASS,
    "electric upright bass": CreditRole.BASS,
    "fretless bass": CreditRole.BASS,
    "electric piano": CreditRole.PIANO,
    "grand piano": CreditRole.PIANO,
    "electric organ": CreditRole.ORGAN,
    "synth": CreditRole.SYNTHESIZER,
    "violoncello": CreditRole.CELLO,
    "bass trombone": CreditRole.TROMBONE,
    "valve trombone": CreditRole.TROMBONE,
    "piccolo trumpet": CreditRole.TRUMPET,
    "alto saxophone": CreditRole.SAXOPHONE,
    "tenor saxophone": CreditRole.SAXOPHONE,
    "baritone saxophone": CreditRole.SAXOPHONE,
    "soprano saxophone": CreditRole.SAXOPHONE,
    "bass saxophone": CreditRole.SAXOPHONE,
    "steel drums": CreditRole.DRUMS,
    "artwork by": CreditRole.ARTWORK,
    "cover": CreditRole.ARTWORK,
    "design": CreditRole.GRAPHIC_DESIGN,
    "design concept": CreditRole.GRAPHIC_DESIGN,
    "graphics": CreditRole.GRAPHIC_DESIGN,
    "logo": CreditRole.GRAPHIC_DESIGN,
    "photography by": CreditRole.PHOTOGRAPHY,
    "director of photography": CreditRole.VIDEO_DIRECTOR_OF_PHOTOGRAPHY,
    "film director": CreditRole.VIDEO_DIRECTOR,
    "film producer": CreditRole.VIDEO_PRODUCER,
    "film editor": CreditRole.VIDEO_EDITOR,
}

#: Métier du son → (assistant, additionnel). L'oracle : « Recorded By [Assisted
#: By] » est un assistant 115 fois sur 127, « Engineer [Assistant] » 65 sur 85.
_SON: dict[CreditRole, tuple[CreditRole, CreditRole]] = {
    CreditRole.ENGINEER: (CreditRole.ASSISTANT_ENGINEER, CreditRole.ADDITIONAL_ENGINEERING),
    CreditRole.MIXING_ENGINEER: (
        CreditRole.ASSISTANT_MIXING_ENGINEER,
        CreditRole.ADDITIONAL_MIXING,
    ),
    CreditRole.RECORDING_ENGINEER: (
        CreditRole.ASSISTANT_RECORDING_ENGINEER,
        CreditRole.ADDITIONAL_RECORDING,
    ),
    CreditRole.MASTERING_ENGINEER: (
        CreditRole.ASSISTANT_MASTERING_ENGINEER,
        CreditRole.ADDITIONAL_MASTERING,
    ),
}


def _qualifie(role: CreditRole, qualificatif: str) -> CreditRole:
    """Le rôle précisé par ce que Discogs met entre crochets."""
    # « Assisted By, At Conway Recording Studios » : le studio n'est pas un métier.
    q = _mots(re.split(r"@|\bat\b|\brecording studios?\b", qualificatif.lower())[0])
    if q in (["featuring"], ["feat"], ["ft"]):
        return CreditRole.FEATURED
    if role is CreditRole.OTHER:
        return CreditRole.A_AND_R if "a&r" in q else role
    additionnel = _commence(q, "addition")
    if role is CreditRole.ENGINEER:
        # « Recording » (59 / 65 à l'oracle), « Mix Engineer » ; les deux à la
        # fois (« Recording And Mix ») : ingénieur, sans choisir.
        metiers = [
            metier
            for metier, prefixes in (
                (CreditRole.MIXING_ENGINEER, ("mix",)),
                (CreditRole.RECORDING_ENGINEER, ("recording", "recorded")),
                (CreditRole.MASTERING_ENGINEER, ("mastering", "mastered")),
            )
            if _commence(q, *prefixes)
        ]
        if len(metiers) == 1:
            role = metiers[0]
    if role in _SON:
        assistant, en_plus = _SON[role]
        if _commence(q, "assist", "asst"):
            return assistant
        return en_plus if additionnel else role
    if role is CreditRole.PRODUCER:
        if _commence(q, "assist", "asst"):
            return CreditRole.OTHER
        if _commence(q, "executive"):
            return CreditRole.EXECUTIVE_PRODUCER
        if "co" in q or _commence(q, "coproduc"):
            return CreditRole.CO_PRODUCER
        if _commence(q, "vocal"):
            return CreditRole.VOCAL_PRODUCER
        return CreditRole.ADDITIONAL_PRODUCTION if additionnel else role
    if role is CreditRole.VOCALS:
        if "background" in q or "backing" in q:
            return CreditRole.BACKGROUND_VOCALS
        return CreditRole.ADDITIONAL_VOCALS if additionnel else role
    return role


def _role_discogs(base: str, qualificatif: str) -> CreditRole:
    mots = _mots(base.lower())  # Discogs panache « Written-By » et « Mixed By »
    if mots == ["other"]:
        # « Other [Mixed By Assistant] » : le métier est entre les crochets.
        mots_q = _mots(qualificatif.lower())
        for n in range(len(mots_q), 0, -1):
            debut = " ".join(mots_q[:n])
            role = _DISCOGS.get(debut) or _EXACT_LOWER.get(debut)
            if role:
                return _qualifie(role, " ".join(mots_q[n:]))
    cle = " ".join(mots)
    return _qualifie(_DISCOGS.get(cle) or map_role(cle), qualificatif)


def roles_discogs(label: str) -> list[tuple[CreditRole, str | None]]:
    """PUR. Les `(rôle, détail)` d'un libellé Discogs, un par rôle reconnu. Aucun
    rôle reconnu : `Other`, avec le libellé entier en détail."""
    roles: list[CreditRole] = []
    for morceau in re.split(r",(?![^\[]*\])", label or ""):
        base, _, qualificatif = morceau.partition("[")
        role = _role_discogs(base, qualificatif)
        if role is not CreditRole.OTHER and role not in roles:
            roles.append(role)
    return [(r, None) for r in roles] or [(CreditRole.OTHER, label)]
