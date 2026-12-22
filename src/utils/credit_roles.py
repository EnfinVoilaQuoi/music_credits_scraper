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

    if "video" in mots:
        if "director" in mots and "photography" in mots:
            return CreditRole.VIDEO_DIRECTOR_OF_PHOTOGRAPHY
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
# À PART de `_EXACT` : Genius et Discogs gardent leurs lignes « Other / libellé »,
# qu'un rôle nouveau dédoublerait. Clé : `_compact`, les distributeurs écrivent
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
