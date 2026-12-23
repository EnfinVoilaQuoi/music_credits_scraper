"""Descripteurs de version : rendition, remix nommé, remix nu, ou rien.

La table est faite des titres RÉELS rencontrés sur les pages Kworb et en base le
2026-09-20 (tour du run streams) : chaque ligne a coûté une décision.
"""

import pytest

import src.utils.version_descriptors as vd
from src.utils.title_matching import normalize_title, strip_featuring
from src.utils.version_descriptors import (
    Kind,
    doublons_evidents,
    indice_meme_morceau,
    meme_famille,
    meme_prise,
    meme_socle,
    meme_version_publiee,
    parse_variant,
    parties_du_morceau,
    reeditions_evidentes,
    relation_des_titres,
    socle_normalise,
    titre_sans_edition,
    titres_equivalents,
    version_instrumentale,
)
from src.utils.version_heritage import famille_de


@pytest.mark.parametrize(
    "titre, attendu",
    [
        ("Make Her Say (I Poke Her Face)", "Make Her Say"),
        ("Man on the Moon (The Anthem)", "Man on the Moon"),
        ("La Tess (Sambterlude)", "La Tess"),
        ("Pursuit of Happiness (Nightmare)", "Pursuit of Happiness"),
        # Un descripteur reste ; un titre générique garde sa parenthèse.
        ("Blues (Live at AK Studios)", None),
        ("Black Skinhead (Remix) [V1]", None),
        ("Intro (A2)", None),
        ("Interlude (NIRVANA)", None),
        ("Sky City", None),
    ],
)
def test_titre_sans_sous_titre(titre, attendu):
    from src.utils.version_descriptors import titre_sans_sous_titre

    assert titre_sans_sous_titre(titre) == attendu


CAS = [
    # titre, kind, socle, remixeur
    ("Le cœur des filles - Unplugged", Kind.RENDITION, "Le cœur des filles", None),
    ("DKR - Bonus Track", Kind.NONE, "DKR", None),  # édition de diffusion (2026-10-15)
    ("Dolce Camara - Snight B Remix", Kind.REMIX_NAMED, "Dolce Camara", "Snight B"),
    ("Dolce Camara - Dee Mad x Akalex Remix", Kind.REMIX_NAMED, "Dolce Camara", "Dee Mad x Akalex"),
    ("Dolce Camara - Solo", Kind.RENDITION, "Dolce Camara", None),
    # Versions INÉDITES des pages Genius (2026-09-28) — passaient pour l'original.
    ("All Day (Kendrick Lamar Reference)", Kind.RENDITION, "All Day", None),
    ("SICKO MODE (ref. CyHi)", Kind.RENDITION, "SICKO MODE", None),
    ("Call My ’migo [Snippet]", Kind.RENDITION, "Call My ’migo", None),
    ("Wow (Alternate)", Kind.RENDITION, "Wow", None),
    ("ALL THE LOVE (Alt Ver.)", Kind.RENDITION, "ALL THE LOVE", None),
    ("Jail [V16]", Kind.RENDITION, "Jail", None),
    ("XTCY (OG)", Kind.RENDITION, "XTCY", None),
    ("Gold Digger (AOL Sessions)", Kind.RENDITION, "Gold Digger", None),
    ("Yikes (Orchestral)", Kind.RENDITION, "Yikes", None),
    ("Black Skinhead (Remix) [V1]", Kind.REMIX_BARE, "Black Skinhead", None),
    # … sans toucher aux vrais titres.
    ("BULLY (First Pressing Edition)", Kind.RENDITION, "BULLY", None),
    ("FE!N (First Edition Version)", Kind.RENDITION, "FE!N", None),
    # « Sped Up » sous toutes ses graphies (2026-10-25) — « Speed » seul est un titre.
    ("SAY MY GRACE (Sped Up)", Kind.RENDITION, "SAY MY GRACE", None),
    ("Catalina (Speed up)", Kind.RENDITION, "Catalina", None),
    ("Jesus (Speed Up)", Kind.RENDITION, "Jesus", None),
    ("Catalina (Speedup)", Kind.RENDITION, "Catalina", None),
    ("Catalina (Spedup)", Kind.RENDITION, "Catalina", None),
    ("Catalina - Speed Up Version", Kind.RENDITION, "Catalina", None),
    ("Pick Up Your Speed", Kind.NONE, "Pick Up Your Speed", None),
    (
        "Return of the Moon Man (Original Score)",
        Kind.NONE,
        "Return of the Moon Man (Original Score)",
        None,
    ),
    ("First Time", Kind.NONE, "First Time", None),
    ("V", Kind.NONE, "V", None),
    ("Original Sin", Kind.NONE, "Original Sin", None),
    ("5G Remix", Kind.REMIX_BARE, "5G", None),
    (
        "Petite fille - Live Symphonic - Paris La Défense Aréna",
        Kind.RENDITION,
        "Petite fille",
        None,
    ),
    # Éditions de DIFFUSION (décision 2026-09-24) : le titre EST le morceau.
    ("Evasion (feat. China) - Version Radio", Kind.NONE, "Evasion", None),
    ("Freeze Raël - Chopped & $crewed", Kind.RENDITION, "Freeze Raël", None),
    ("Day 'N' Nite - Crooker's 'At Night' Dub", Kind.REMIX_NAMED, "Day 'N' Nite", "Crooker's"),
    ("Day 'N' Nite - Club Mix", Kind.REMIX_BARE, "Day 'N' Nite", None),
    ("Memories (feat. Kid Cudi) - 2021 Remix Extended", Kind.REMIX_BARE, "Memories", None),
    ("XNX (feat. SCH) - RMX", Kind.REMIX_BARE, "XNX", None),
    ("Émotif (Booska 1H) - Club Remix", Kind.REMIX_BARE, "Émotif (Booska 1H)", None),
    ("Heartless (Remix)", Kind.REMIX_BARE, "Heartless", None),
    ("Heartless - Remix", Kind.REMIX_BARE, "Heartless", None),
    (
        "Flashing Lights (HL:DR & Todd Helder Remix)",
        Kind.REMIX_NAMED,
        "Flashing Lights",
        "HL:DR & Todd Helder",
    ),
    (
        "Fade (Dimitri Vegas & Like Mike Remix)",
        Kind.REMIX_NAMED,
        "Fade",
        "Dimitri Vegas & Like Mike",
    ),
    ("Can’t Tell Me Nothing (Jeezy Remix)", Kind.REMIX_NAMED, "Can’t Tell Me Nothing", "Jeezy"),
    ("I Wonder (Terry Urban Mix)", Kind.REMIX_NAMED, "I Wonder", "Terry Urban"),
    ("Praise God (DANNE Remix) [Mixed]", Kind.REMIX_NAMED, "Praise God", "DANNE"),
    ("Facts (Charlie Heat Version)", Kind.RENDITION, "Facts", None),
    ("Put On - Album Version (Edited)", Kind.NONE, "Put On", None),
    ("Marine - Version 2006", Kind.RENDITION, "Marine", None),
    ("Pursuit Of Happiness - Radio Edit", Kind.NONE, "Pursuit Of Happiness", None),
    ("Garcimore (Instrumental)", Kind.RENDITION, "Garcimore", None),
    ("Décadent instrumental", Kind.RENDITION, "Décadent", None),
    ("Long Live", Kind.NONE, "Long Live", None),
    # Le titre EST le morceau.
    ("Matrix (Intro)", Kind.NONE, "Matrix (Intro)", None),
    ("Outro (Labrador bleu)", Kind.NONE, "Outro (Labrador bleu)", None),
    ("Interlude *", Kind.NONE, "Interlude *", None),
    ("Rentre dans le Cercle - Belgique #1", Kind.NONE, "Rentre dans le Cercle - Belgique #1", None),
    ("L'augmentation - Pt. 2", Kind.NONE, "L'augmentation - Pt. 2", None),
    ("Kunta Kinte - Enfant du Destin", Kind.NONE, "Kunta Kinte - Enfant du Destin", None),
    (
        "Skit #1 (Kanye West/Late Registration)",
        Kind.NONE,
        "Skit #1 (Kanye West/Late Registration)",
        None,
    ),
    ("Tell The Vision (feat. Kanye West & Pusha T)", Kind.NONE, "Tell The Vision", None),
    # « livret » est hors vocabulaire : candidat à ajouter si la mesure le justifie.
    ("A7 [Livret]", Kind.NONE, "A7 [Livret]", None),
    ("Heartless", Kind.NONE, "Heartless", None),
    ("", Kind.NONE, "", None),
]


@pytest.mark.parametrize("titre, kind, socle, remixeur", CAS, ids=[c[0] or "vide" for c in CAS])
def test_parse_variant(titre, kind, socle, remixeur):
    v = parse_variant(titre)
    assert v.kind == kind
    assert v.socle == socle
    assert v.remixer == remixeur


@pytest.mark.timeout(5)
def test_un_titre_fait_du_seul_groupe_ne_boucle_pas():
    # Boucle sans fin jusqu'au 2026-10-27 (segment d'un titre de vidéo Kanye).
    assert parse_variant("(Live)").socle == "(Live)"
    assert meme_version_publiee(
        "530 (Reference)",
        "Kanye West - Dear Summer / 530 [V3] - Featuring Shenseea - "
        "(Fivio Foreign Reference Track)",
    ) in (True, False)


def test_une_fermante_en_trop_ne_cache_pas_la_version():
    # KNEECAP (2026-12-06) : la page Genius saisit « )) » ; le titre entier
    # devenait le socle, le juge n'y voyait aucune version.
    v = parse_variant("H.O.O.D (Sam Interface Remix Instrumental))")
    assert (v.socle, v.kind, v.remixer) == ("H.O.O.D", Kind.REMIX_NAMED, "Sam Interface")
    assert parse_variant("Durag (Live)").socle == "Durag"


@pytest.mark.parametrize(
    "titre",
    [
        "Shake That (Album Version Edited - SUPERCLEAN)",
        "Godzilla (Super Clean)",
        "Beautiful (Super Clean Radio Edit)",
        "Beautiful (Extra Clean)",
    ],
)
def test_une_version_super_censuree_est_une_edition(titre):
    v = parse_variant(titre)
    assert v.kind == Kind.NONE and v.edition


@pytest.mark.parametrize(
    "titre",
    [
        "Guilty Conscience (Radio Extra Clean W/New Hook)",  # un autre refrain
        "X (Super Version)",  # sans « clean », « super » nomme une version
        "Any Man (Radio Clean Acapella)",
    ],
)
def test_le_degre_de_censure_ne_vaut_qu_avec_clean_seul(titre):
    assert parse_variant(titre).kind != Kind.NONE


@pytest.mark.parametrize("mot", ["Remasterisé", "Remasterisée", "Version remasterisée"])
def test_le_remaster_en_francais_est_une_edition(mot):
    # Oxmo « Le tango des belles dames - Remasterisé » (1,16 M, 2026-12-22).
    v = parse_variant(f"Le tango des belles dames - {mot}")
    assert (v.socle, v.kind, v.edition) == ("Le tango des belles dames", Kind.NONE, mot)


@pytest.mark.parametrize(
    "mention", ["Acappella", "Accapella", "Acapella", "A cappella", "Version accapella"]
)
def test_les_graphies_d_a_cappella_sont_une_version(mention):
    # Youssoupha « Menace de mort (Accapella) », Outkast « Ms. Jackson
    # (Acappella) » passaient pour l'original (2026-12-23).
    v = parse_variant(f"Ms. Jackson ({mention})")
    assert (v.socle, v.kind) == ("Ms. Jackson", Kind.RENDITION)


def test_instru_en_fin_de_mention_seulement():
    assert version_instrumentale("Menace de mort (Instru)")
    # Le beatmaker d'un clip chanté (1995) n'en fait pas un instrumental.
    assert parse_variant("Comme un grand (instru : Fonky Flav')").kind == Kind.NONE
    assert parse_variant("L’instru à la fin du son").kind == Kind.NONE


class TestInstrumentalDuRemixeur:
    """KNEECAP « H.O.O.D » (2026-12-07) : l'ID Spotify juste était refusé."""

    REMIX = "H.O.O.D (Sam Interface Remix Instrumental)"

    def test_la_plateforme_omet_le_mot_remix(self):
        spotify = "H.O.O.D - Sam Interface Instrumental"
        assert titres_equivalents(self.REMIX, spotify)
        assert titres_equivalents(spotify, self.REMIX)

    @pytest.mark.parametrize(
        "autre",
        [
            "H.O.O.D (Instrumental)",
            "H.O.O.D (Piano Instrumental)",
            "H.O.O.D (Original Instrumental)",
            "H.O.O.D (Sam Interface Live Instrumental)",
        ],
    )
    def test_un_autre_instrumental_reste_refuse(self, autre):
        assert not titres_equivalents(self.REMIX, autre)

    def test_le_remix_chante_n_est_pas_son_instrumental(self):
        assert not titres_equivalents(
            "H.O.O.D (Sam Interface Remix)", "H.O.O.D - Sam Interface Instrumental"
        )


def test_socle_normalise_rapproche_les_formes():
    assert (
        socle_normalise("Heartless (Remix)") == socle_normalise("Heartless - Remix") == "heartless"
    )
    assert socle_normalise("Evasion (feat. China) - Version Radio") == "evasion"


class TestMemeFamille:
    def test_genius_et_spotify_ecrivent_le_meme_remix(self):
        assert meme_famille(parse_variant("Heartless (Remix)"), parse_variant("Heartless - Remix"))

    def test_le_nu_n_est_pas_le_remix(self):
        assert not meme_famille(parse_variant("Heartless"), parse_variant("Heartless - Remix"))
        assert not meme_famille(
            parse_variant("Facts (Charlie Heat Version)"), parse_variant("Facts")
        )

    def test_deux_remixeurs_differents(self):
        a = parse_variant("Dolce Camara - Snight B Remix")
        b = parse_variant("Dolce Camara - Dee Mad x Akalex Remix")
        assert not meme_famille(a, b)
        assert meme_famille(a, parse_variant("Dolce Camara (Snight B Remix)"))

    def test_remix_nu_et_remix_nomme_sont_le_meme_remix(self):
        """Genius « In Common (Remix) », Spotify « In Common - Black Coffee Remix »
        (mesuré à l'audit du 2026-09-21 : 4 faux écarts sur 325)."""
        assert meme_famille(
            parse_variant("In Common (Remix)"), parse_variant("In Common - Black Coffee Remix")
        )

    def test_renditions_par_mot_commun(self):
        assert meme_famille(parse_variant("X - Physical Version"), parse_variant("X (Edit)"))
        assert meme_famille(
            parse_variant("Suzy - Live 2006"), parse_variant("Suzy (Live au Zénith)")
        )
        assert meme_famille(parse_variant("X (Unplugged)"), parse_variant("X - Acoustic"))
        # Live et acoustique sont deux familles (2026-09-24) : la session
        # « Live at AK Studios » d'A2H (2020) n'est pas l'album acoustique
        # REWORKS (2025) que Spotify sert en « - Acoustic ».
        assert not meme_famille(
            parse_variant("X (Live at AK Studios)"), parse_variant("X - Acoustic")
        )
        assert not meme_famille(parse_variant("X - Live"), parse_variant("X - Instrumental"))
        assert not meme_famille(parse_variant("X (Demo)"), parse_variant("X - Live"))


class TestIndice:
    def test_version_differente(self):
        assert indice_meme_morceau("Le cœur des filles - Unplugged", "Le cœur des filles") == (
            "⚠️ version différente probable",
            False,
        )

    def test_meme_morceau(self):
        assert indice_meme_morceau("Matrix", "Matrix (Intro)") == ("✓ même morceau probable", True)

    def test_a_verifier(self):
        assert indice_meme_morceau("Yatch Music", "Yacht Music") == ("à vérifier", False)


def test_strip_featuring_garde_la_graphie():
    assert strip_featuring("Evasion (feat. China) - Version Radio") == "Evasion - Version Radio"
    assert strip_featuring("Ronaldinho qui jongle ft. ISHA") == "Ronaldinho qui jongle"


class TestMemePrise:
    def test_strict_par_mot_specifique(self):
        assert meme_prise(
            parse_variant("Jesus Walks - Live Version"), parse_variant("Jesus Walks (Live)")
        )
        assert meme_prise(parse_variant("Nudes - Acoustic"), parse_variant("Nudes (Acoustic)"))
        assert not meme_prise(
            parse_variant("Nudes - Acoustic"), parse_variant("Nudes (Live at AK Studios)")
        )
        assert not meme_prise(
            parse_variant("Jesus Walks - Live Version"), parse_variant("Jesus Walks (Demo)")
        )
        # « Version » seul ne nomme pas une prise (mesuré : Put On, 336 M).
        assert not meme_prise(
            parse_variant("Put On - Album Version (Edited)"),
            parse_variant("Put On (Video Version)"),
        )

    def test_familles_fines(self):
        assert not meme_famille(parse_variant("X - Live Version"), parse_variant("X (Demo)"))
        assert not meme_famille(
            parse_variant("X - Chopped & $crewed"), parse_variant("X (Video Edit)")
        )
        assert meme_famille(parse_variant("X - Physical Version"), parse_variant("X (Version)"))

    def test_versions_nommees(self):
        """Règle revue le 2026-10-13 : deux versions NOMMÉES autrement sont deux
        enregistrements ; support et montage restent une fiche, le mix d'un DJ non."""
        v = parse_variant
        assert not meme_famille(v("Hurricane (Big Sean Version)"), v("Hurricane (Rihanna Version)"))
        assert not meme_famille(v("Heads Off (Version 2)"), v("Heads Off (Version 3)"))
        assert not meme_famille(v("Famous (Original Version)"), v("Famous (Video Version)"))
        assert not meme_famille(v("KICK OUT (Mixed)"), v("KICK OUT (Physical Version)"))
        assert meme_famille(v("X (Big Sean Version)"), v("X - Big Sean Version"))
        assert meme_famille(v("X (Physical Version)"), v("X (Video Edit)"))


class TestEditionsDeDiffusion:
    """Décision utilisateur 2026-09-24 : original, radio edit, clean, explicit,
    album/single version, remaster = UNE fiche."""

    @pytest.mark.parametrize(
        "titre, socle, edition",
        [
            ("Forever (Explicit Version)", "Forever", "Explicit Version"),
            ("CARNIVAL (Clean)", "CARNIVAL", "Clean"),
            ("Heartless - 2011 Remaster", "Heartless", "2011 Remaster"),
            ("Gotta Have It (Album Version Edited)", "Gotta Have It", "Album Version Edited"),
        ],
    )
    def test_le_titre_est_le_morceau(self, titre, socle, edition):
        v = parse_variant(titre)
        assert (v.kind, v.socle, v.edition) == (Kind.NONE, socle, edition)

    @pytest.mark.parametrize(
        "titre", ["Marine - Version 2006", "X (Edit)", "Day N Nite (Martin Jensen Edit)"]
    )
    def test_un_mot_fort_est_exige(self, titre):
        """« Version 2006 » est une autre prise ; « Edit » seul, souvent un remix léger."""
        assert parse_variant(titre).edition is None

    def test_l_edition_d_une_version_appartient_a_la_version(self):
        v = parse_variant("Boulbi (Jaykill & SubLife Remix) (Radio Edit)")
        assert (v.kind, v.remixer, v.edition) == (
            Kind.REMIX_NAMED,
            "Jaykill & SubLife",
            "Radio Edit",
        )
        assert titre_sans_edition("Boulbi (Jaykill & SubLife Remix) (Radio Edit)") == (
            "Boulbi (Jaykill & SubLife Remix)"
        )

    def test_equivalence_avec_l_original(self):
        """Le gate Spotify ne doit plus refuser l'ID explicit pour la fiche nue."""
        assert titres_equivalents("Forever", "Forever (Explicit Version)")
        assert not titres_equivalents("X", "X (Remix)")


class TestPartiesDuMorceau:
    """Chantier D (2026-10-12) : `parse_variant` avale le numéro de partie dans
    le descripteur — « La Boulette - Pt. 1- Live 2006 » et « Pt. 2 » avaient
    le même socle et passaient pour le même morceau. Mesuré sur la base : 3
    paires, toutes fausses ; les numéros de VERSION (« Radio Edit #2 »,
    « Vol. 2 Remix ») ne sont pas des parties."""

    @pytest.mark.parametrize(
        "titre, parties",
        [
            ("La Boulette - Pt. 1- Live 2006", {1}),
            ("Father Stretch My Hands, Pt. 1", {1}),
            ("Chapitre II", {2}),
            ("Episode 3 (Remix)", {3}),
            ("La boulette", set()),
            ("You Don't Know My Name (Radio Edit #2)", set()),
            ("X (Vol. 2 Remix)", set()),
        ],
    )
    def test_numeros(self, titre, parties):
        assert parties_du_morceau(titre) == frozenset(parties)

    @pytest.mark.parametrize(
        "titres, attendu",
        [
            (["A Week Ago, Part 2", "A Week Ago (Part 1)"], 1),
            (["Father Stretch My Hands, Pt. 1", "Pt. 2"], None),
            (["A Week Ago, Part 2", "Another Week, Part 1"], None),
            (["Keep My Spirit Alive", "Keep My Spirit Alive pt 2"], None),
            (["La Boulette - Pt. 2", "La Boulette - Pt. 2"], None),
        ],
    )
    def test_premiere_partie(self, titres, attendu):
        from src.utils.version_descriptors import premiere_partie

        assert premiere_partie(titres) == attendu

    def test_deux_parties_ne_sont_pas_le_meme_morceau(self):
        a, b = "La Boulette - Pt. 1- Live 2006", "La Boulette - Pt. 2 - Live 2006"
        assert not titres_equivalents(a, b)
        assert not meme_socle(a, b)
        assert not doublons_evidents([(a, "Live"), (b, "Live")])
        assert not titres_equivalents("La boulette", a)

    def test_un_numero_de_version_ne_separe_pas(self):
        assert meme_socle("You Don't Know My Name", "You Don't Know My Name (Radio Edit #2)")


class TestQualificatifsIncompatibles:
    """Décisions utilisateur du 2026-10-12 (chantier D), mesurées sur toutes
    les paires réelles : 46 paires séparées, toutes vérifiées."""

    @pytest.mark.parametrize(
        "a, b",
        [
            ("Nougat (Grace Kim Remix Extended)", "Nougat (Grace Kim Remix)"),
            ("Paranoid (NEW Mix)", "Paranoid (Remix)"),
            ("Through The Wire (Rough Mix)", "Through the Wire (Remix)"),
            ("Ma France à moi (Version Yann Tiersen; Live 2006)", "Ma France à moi - Live 2006"),
            ("DJ (Live)", "DJ - Live 2006"),
            ("Runaway (Live at Coachella 2011)", "Runaway (Live at Sydney 2014)"),
            ("Praise God (July 2020 Demo)", "Praise God (July 2021 Demo)"),
        ],
    )
    def test_deux_enregistrements(self, a, b):
        assert not titres_equivalents(a, b)
        assert not meme_prise(parse_variant(a), parse_variant(b))

    @pytest.mark.parametrize(
        "a, b",
        [
            ("Suzy - Live 2006", "Suzy (Live au Zénith)"),
            (
                "All of Me (Tiësto’s Birthday Treatment Mix)",
                "All of Me (Tiësto’s Birthday Treatment Remix) [Radio Edit]",
            ),
            ("Heartless (Remix)", "Heartless - Remix"),
            ("In Common (Remix)", "In Common - Black Coffee Remix"),
        ],
    )
    def test_le_meme_enregistrement(self, a, b):
        assert titres_equivalents(a, b)


class TestTitreDeVideo:
    """2026-10-13 : un titre de VIDÉO est jugé nettoyé (`titre_de_video_pour`)."""

    @pytest.mark.parametrize(
        "fiche, video, attendu",
        [
            ("Mes frères", "A2H Ft. 3010 - Mes frères (prod KobéBeats)", "Mes frères"),
            (
                "FRANCHISE (REMIX)",
                "Travis Scott feat. Future, Young Thug & M.I.A. - FRANCHISE (REMIX - Official Audio)",
                "FRANCHISE (REMIX - Official Audio)",
            ),
            (
                "Weird Little Flute",
                "Weird Little Flute ft. Kid Cudi - SNL",
                "Weird Little Flute - SNL",
            ),
            (
                "Hot Shit (Instrumental)",
                "Cardi B - Hot Shit feat. Kanye West [Instrumental]",
                "Hot Shit [Instrumental]",
            ),
            (
                "Last Call (Instrumental)",
                "Kanye West - Last Call (Official Instrumental)",
                "Last Call (Official Instrumental)",
            ),
            (
                "Talk About Our Love",
                "Brandy ft. Kanye West - Talk About Our Love (Official Video) [4K Remastered]",
                "Talk About Our Love",
            ),
            ("Brûle", 'A2H - Brûle (audio officiel) (Réédition album "L\'AMOUR")', "Brûle"),
            (
                "Can’t Tell Me Nothing (Remix)",
                "Can't Tell Me Nothing (Remix feat. Young Jeezy)",
                "Can't Tell Me Nothing (Remix)",
            ),
        ],
    )
    def test_nettoyage(self, fiche, video, attendu):
        from src.utils.version_descriptors import titre_de_video_pour

        assert titre_de_video_pour(fiche, video) == attendu

    def test_la_version_se_lit_dans_le_titre_nettoye(self):
        from src.utils.version_descriptors import meme_version_publiee

        assert meme_version_publiee(
            "FRANCHISE (REMIX)", "Travis Scott feat. Future - FRANCHISE (REMIX - Official Audio)"
        )
        assert meme_version_publiee("Mes frères", "A2H Ft. 3010 - Mes frères (prod KobéBeats)")
        assert not meme_version_publiee("ZOOM", "ZOOM - TRAVIS SCOTT FT. GUNNA (OG)")


def test_un_numero_de_partie_n_est_pas_un_qualificatif_de_plus():
    """Diam's (2026-10-13) : Spotify écrit « La Boulette - Pt. 1; Live 2006 »,
    Genius « La Boulette - Pt. 1- Live 2006 » — seule la ponctuation change."""
    from src.utils.version_descriptors import qualificatifs_incompatibles

    v = parse_variant
    assert not qualificatifs_incompatibles(
        v("La Boulette - Pt. 1- Live 2006"), v("La Boulette - Pt. 1; Live 2006")
    )
    # Un vrai qualificatif de plus sépare toujours (« Version Yann Tiersen; Live 2006 »).
    assert qualificatifs_incompatibles(
        v("Ma France à Moi (Version Yann Tiersen; Live 2006)"), v("Ma France à Moi - Live 2006")
    )


class TestVocabulaireDu20261014:
    """Trois trous trouvés en rejouant les faux probables du gate Spotify
    (CORRECTIFS, relecture du 2026-10-11), mesurés sur le corpus de paires
    réelles : 12 paires basculent (toutes une démo, un snippet, un live, un
    instrumental ou une prise numérotée d'un remix) + les reprises."""

    def test_freemix_est_un_remix_nomme(self):
        v = parse_variant("Know no Better (Afrojack Freemix)")
        assert (v.kind, v.remixer) == (Kind.REMIX_NAMED, "Afrojack")
        assert not meme_famille(v, parse_variant("Know No Better"))

    @pytest.mark.parametrize(
        ("version", "remix"),
        [
            ("Tiimmy Turner (Remix) (Demo)", "Tiimmy Turner - Remix"),
            ("Because of You (Remix) [Snippet]", "Because of You (Remix)"),
            ("Hold On (Remix Instrumental)", "Hold On (Remix)"),
            ("Black Skinhead (Remix) [V1]", "Black Skinhead (Remix)"),
            ("Apprentissage (Remix Légendaire Live)", "Apprentissage (Remix)"),
        ],
    )
    def test_la_prise_d_un_remix_n_est_pas_le_remix(self, version, remix):
        assert not meme_famille(parse_variant(version), parse_variant(remix))

    def test_original_remix_reste_le_remix(self):
        assert meme_famille(
            parse_variant("In Common (Original Remix)"), parse_variant("In Common (Remix)")
        )

    def test_edition_d_un_remix_reste_le_remix(self):
        assert meme_famille(
            parse_variant("Big Shot (Remix) [Mixed]"), parse_variant("Big Shot (Remix)")
        )

    def test_une_reprise_est_une_autre_prise_du_meme_morceau(self):
        cover = "Paradise (Jeremih Cover)"
        assert not titres_equivalents(cover, "Paradise")
        assert meme_socle(cover, "Paradise")
        assert famille_de(cover) == "performance"

    def test_freestyle_reste_un_titre(self):
        """Écarté après mesure : « Freestyle » NOMME le morceau bien plus
        souvent qu'il ne décrit une version (« Freestyle CKO », « Bonnie &
        Clyde Freestyle ») — 170 appariements de vidéos auraient sauté."""
        assert parse_variant("Hurricane (Car Freestyle)").kind == Kind.NONE


class TestGraphiesDesPlateformes:
    """2026-10-14 : Deezer et Apple, même place d'un même code-barres, 2 520
    pistes — 99,9 % le même morceau. Parmi les 28 titres écrits autrement,
    trois écarts que `titres_equivalents` refusait à tort, dont « (Bonus
    Track) » face au titre nu (même place ; décision utilisateur 2026-10-15)."""

    @pytest.mark.parametrize(
        ("a", "b"),
        [
            ("Enfant du hall (Bonus Track)", "Enfant du hall"),
            ("convaincu (Bonus)", "convaincu"),
            ("DKR", "DKR - Bonus Track"),
            ("Bouge de là (Part. 1)", "Bouge de là, Pt. 1"),
            ("Solo Dolo Part II (Explicit Version)", "Solo Dolo, Pt. II (feat. Kendrick Lamar)"),
            ("Fucked Up 3", "F****d Up 3"),
            ("New Hares (Same Sh!t)", "New Hares (Same Shit)"),
            ("Illest Motherf***** Alive", "Illest Motherfucker Alive"),
            ("Put On Your S**t Kickers", "Put on Your Shit Kickers"),
            ("FE!N (feat. Playboi Carti)", "Fein"),
            ("Just Don't Give a F**", "Just Don’t Give a Fuck"),  # Kworb
        ],
    )
    def test_meme_morceau(self, a, b):
        assert titres_equivalents(a, b)

    @pytest.mark.parametrize(
        ("a", "b"),
        [
            ("Bouge de là (Part. 1)", "Bouge de là, Pt. 2"),
            ("Fucked Up 3", "F****d Up 4"),
            ("Drugs 2*", "Drugs"),  # l'astérisque d'inédit n'est pas un masque
            # Un signe masque UNE lettre (C16, revue du 2026-12-22).
            ("Sh!t", "Shoutout"),
            ("Sh!t", "Shut"),
            ("F*CK", "Feedback"),
            ("F**", "Fenwick"),
        ],
    )
    def test_toujours_distincts(self, a, b):
        assert not titres_equivalents(a, b)


class TestAuxEspacesPres:
    """2026-11-06 : `normalize_title` retire l'apostrophe sans espace, « J’te
    parle » et « J' te parle » ne se valaient pas. Le juge compare le socle aux
    espaces près ; la clé `normalize_title`, utilisée partout, ne change pas."""

    @pytest.mark.parametrize(
        ("a", "b"),
        [
            ("J’te parle", "J' te parle"),
            ("Y’a pas de mérite", "Y a pas de mérite"),
            ("I Ain’t Fukin Wit Cha", "I Ain't Fukin Witcha"),
            ("Gold Digger", "Golddigger"),
            ("Mr. Rager", "Mr.Rager"),
            ("3G", "3 G"),
            ("One Blood (West Coast Remix)", "One Blood (Westcoast Remix)"),
            ("Down Town (Live)", "Downtown - Live at Bercy"),
        ],
    )
    def test_meme_morceau(self, a, b):
        assert titres_equivalents(a, b)

    @pytest.mark.parametrize(
        ("a", "b"),
        [
            ("Down Town (Live)", "Downtown"),  # la version reste jugée
            ("Love (Live)", "Lovelive"),
            ("Down Town Pt. 2", "Downtown Pt. 1"),  # la partie aussi
            ("One Blood (West Coast Remix)", "One Blood (East Coast Remix)"),
            ("Get Em High (J. Period Remix 2)", "Get Em High (J.Period Remix)"),
            ("Digital Girl (Remix 2)", "Digital Girl (Remix)"),
        ],
    )
    def test_toujours_distincts(self, a, b):
        assert not titres_equivalents(a, b)

    def test_la_cle_d_index_ne_change_pas(self):
        assert normalize_title("J' te parle") != normalize_title("J’te parle")


class TestGraphiesEtFeat:
    """2026-10-15 : « & » / « et » / « and », et l'invité entre parenthèses
    sans « feat. » (Deezer / Apple à la même place d'un même UPC)."""

    @pytest.mark.parametrize(
        ("a", "b"),
        [
            ("Argent, Drogue et Sexe", "Argent, Drogue & Sexe (feat. Seth Gueko)"),
            ("HOTEL LOBBY (Unc & Phew)", "HOTEL LOBBY (UNC AND PHEW)"),
            ("Le poète et le vandale", "Le Poète & Le Vandale"),
            ("Today Is a Good Day (Darina)", "Today Is a Good Day (feat. Darina)"),
        ],
    )
    def test_meme_morceau(self, a, b):
        assert titres_equivalents(a, b)

    def test_sans_esperluette_et_reste_un_mot(self):
        assert not titres_equivalents("Pierre et Paul", "Pierre Paul")

    def test_parenthese_qui_n_est_pas_l_invite(self):
        assert not titres_equivalents(
            "Today Is a Good Day (Remix)", "Today Is a Good Day (feat. Darina)"
        )


class TestReeditions:
    """Décision utilisateur 2026-10-26 : un album et sa réédition portent le
    même enregistrement — ni ID « partagé », ni doublon à fusionner."""

    def test_album_et_sa_deluxe_meme_duree(self):
        assert reeditions_evidentes(
            [
                ("DON'T KILL THE PARTY", "TYCOON (Deluxe)", 133),
                ("DON’T KILL THE PARTY", "TYCOON", 132),
            ]
        )

    def test_une_autre_prise_sur_la_deluxe(self):
        """« I CAN'T WAIT » : 127 s sur BULLY, 137 s avec Lauryn Hill sur la Deluxe."""
        assert not reeditions_evidentes(
            [("I CAN'T WAIT", "BULLY", 127), ("I CAN'T WAIT", "BULLY - DELUXE", 137)]
        )

    def test_titre_album_ou_duree_manquants(self):
        assert not reeditions_evidentes([("Wait", None, 137), ("I CAN'T WAIT", "BULLY", 137)])
        assert not reeditions_evidentes([("KING", "BULLY", 126), ("KING", "VULTURES 1", 126)])
        assert not reeditions_evidentes([("KING", "BULLY", None), ("KING", "BULLY (Deluxe)", 126)])
        assert not reeditions_evidentes([("KING", "BULLY", 126)])


def test_titre_de_base_et_meme_titre_de_base():
    """Forme « Make Her Say » du panneau (2026-10-30) : sous-titres et éditions
    de diffusion retirés ; une version, une autre partie ou un titre sans mot
    ne sont pas le même titre de base."""
    from src.utils.version_descriptors import meme_titre_de_base, titre_de_base

    assert titre_de_base("Make Her Say (I Poke Her Face)") == "Make Her Say"
    assert titre_de_base("Dans la tête (Bonus Track)") == "Dans la tête"
    assert titre_de_base("Blues (Acoustic)") is None
    assert titre_de_base("* * *") is None
    assert meme_titre_de_base("Illest Motherfucker Alive", "Illest Motherf**ker Alive (Clean)")
    assert not meme_titre_de_base("Bouge de là (Part. 2)", "Bouge de là (Part. 1)")
    assert not meme_titre_de_base("Blues", "Blues (Live)")


class TestGroupeFinalImbrique:
    """« X [A (B)] » se lit « X (A) (B) » (2026-10-30) : 10 titres de la base
    (et 29 titres de vidéo « (Album Version (Explicit)) ») restaient l'original."""

    @pytest.mark.parametrize(
        "titre, kind, socle, remixeur, edition",
        [
            (
                "Whole Lotta Lovin’ [Grandtheft Remix (Clean)]",
                Kind.REMIX_NAMED,
                "Whole Lotta Lovin’",
                "Grandtheft",
                "Clean",
            ),
            (
                "WTP (Junior Sanchez (Deep In The Sheets Remix))",
                Kind.REMIX_NAMED,
                "WTP",
                "Deep In The Sheets",
                None,
            ),
            (
                "Walkin’ On the Moon [Seamus Haji & Paul Emanuel Radio Edit (Bonus Track)]",
                Kind.RENDITION,
                "Walkin’ On the Moon",
                None,
                "Bonus Track",
            ),
            ("POWER (Album Version (Edited))", Kind.NONE, "POWER", None, "Album Version Edited"),
            (
                "Stronger (Andrew Dawson Remix (Explicit))",
                Kind.REMIX_NAMED,
                "Stronger",
                "Andrew Dawson",
                "Explicit",
            ),
        ],
    )
    def test_lu_comme_deux_groupes(self, titre, kind, socle, remixeur, edition):
        v = parse_variant(titre)
        assert (v.kind, v.socle, v.remixer, v.edition) == (kind, socle, remixeur, edition)

    @pytest.mark.parametrize(
        "titre",
        [
            # Pas de vocabulaire de version : un sous-titre, le titre reste entier.
            "Intro (Akademiks (Jeanius Level Musik Vol. 2))",
            # Le groupe intérieur au MILIEU : illisible, le titre reste entier.
            "So Good (GOOD (DON’T DIE) Original)",
            # Deux niveaux d'imbrication.
            "X (A (B (Remix)))",
        ],
    )
    def test_reste_le_titre(self, titre):
        v = parse_variant(titre)
        assert v.kind == Kind.NONE and v.socle == titre and v.edition is None

    def test_deux_remix_du_meme_remixeur_restent_deux_versions(self):
        assert not meme_famille(
            parse_variant("WTP (Junior Sanchez (Deep In The Sheets Remix))"),
            parse_variant("WTP (Junior Sanchez (Ballroom Banji Remix))"),
        )

    def test_l_edition_rejoint_son_morceau(self):
        assert titre_sans_edition("Runaway (Album Version (Edited))") == "Runaway"
        assert (
            titre_sans_edition("Whole Lotta Lovin’ [Grandtheft Remix (Clean)]")
            == "Whole Lotta Lovin’ (Grandtheft Remix)"
        )


# ── Relation de deux titres dont l'un contient l'autre (2026-10-30) ──────────


@pytest.mark.parametrize(
    "a, b, attendu",
    [
        # Décision utilisateur : deux morceaux, toute la mesure SongBPM part.
        ("Tree", "That Tree", "autre_morceau"),
        ("Love", "NO LOVE", "autre_morceau"),
        ("Brothers", "SISTERS AND BROTHERS", "autre_morceau"),
        ("Night", "through the late night", "autre_morceau"),
        ("Maybe", "Maybe So", "autre_morceau"),
        # Une coupe du même morceau : la durée seule.
        ("Extrait ULTRA", "Ultra", "coupe"),
        ("Jesus Walks Snippet", "Jesus Walks (Intro)", "coupe"),
        ("Jesus Walks (Snippet)", "Jesus Walks", "coupe"),
        # Partie d'un tout ou suite : le titre ne le dit pas.
        ("Civilisé, partie 1", "Civilisé", "partie"),
        ("Argent noir", "Argent noir part. 3", "partie"),
        ("HIGHS AND LOWS 2", "HIGHS AND LOWS", "partie"),
        ("X pt. 1", "X pt. 2", "autre_morceau"),
        # Une version : le tempo peut différer.
        ("Bad Mood (Demo)", "Bad Mood / Shit on You", "version"),
        ("My Way Home [Mixed]", "Home (Windy)", "version"),
        ("BULLY V1", "BULLY", "version"),
        ("Ultra", "Ultra", None),
        ("", "Ultra", None),
    ],
)
def test_relation_des_titres(a, b, attendu):
    assert relation_des_titres(a, b) == attendu
    assert relation_des_titres(b, a) == attendu


class TestChiffreRomainFinal:
    """« Solaar Pleure II » = « Solaar pleure (part. 2) » (MC Solaar,
    2026-10-31), jamais « part. 1 ». Une année finale n'est pas une partie
    (« Suzy 2003 »), ni un « X » seul (« Malcolm X »), ni un chiffre romain
    au-delà de IX (« Louis XIV »)."""

    def test_meme_partie(self):
        from src.utils.version_descriptors import (
            cle_de_socle,
            parties_du_morceau,
            titres_equivalents,
        )

        assert parties_du_morceau("Solaar Pleure II") == frozenset({2})
        assert cle_de_socle("Solaar Pleure II") == cle_de_socle("Solaar pleure, part. 2")
        assert titres_equivalents("Solaar Pleure II", "Solaar pleure (part. 2)")
        assert not titres_equivalents("Solaar Pleure II", "Solaar pleure (part. 1)")
        assert not titres_equivalents("Solaar Pleure II", "Solaar pleure")

    @pytest.mark.parametrize("titre", ["Suzy 2003", "Malcolm X", "Louis XIV", "Pour la vie"])
    def test_pas_une_partie(self, titre):
        from src.utils.version_descriptors import parties_du_morceau

        assert parties_du_morceau(titre) == frozenset()


class TestSymbolesMonetaires:
    """Un titre fait d'un symbole monétaire seul (« € ») se normalisait en
    chaîne vide et ne ressemblait à rien : 404Billy « € » et « € (Euro Sign) »,
    même enregistrement de *Supernova*, faisaient un cas « paroles d'une autre
    fiche » (2026-12-02)."""

    @pytest.mark.parametrize(
        "a, b",
        [("€", "€ (Euro Sign)"), ("$", "$ (Dollar Sign)"), ("¥", "¥ (Yen Sign)"), ("¥$", "¥$")],
    )
    def test_le_symbole_et_sa_glose_sont_un_meme_titre(self, a, b):
        assert titres_equivalents(a, b)
        assert meme_socle(a, b)

    @pytest.mark.parametrize(
        "a, b", [("€", "$"), ("€", "Euro"), ("€ (Remix)", "€ (Euro Sign)"), ("LM$", "LMS")]
    )
    def test_ni_un_autre_symbole_ni_une_version(self, a, b):
        assert not titres_equivalents(a, b)

    @pytest.mark.parametrize(
        "titre", ["LM$", "$tay", "50k€", "Cra$h", "A part les € (Instrumental)"]
    )
    def test_un_symbole_parmi_des_lettres_ne_change_rien(self, titre):
        from src.utils.version_descriptors import symboles_en_toutes_lettres

        assert symboles_en_toutes_lettres(titre) == titre


class TestTiretDuDescripteur:
    """Le tiret qui coupe est celui de la VERSION, pas le premier (2026-12-22) : les
    sept « Enfant du destin - … - Acoustic » de Médine n'étaient qu'un morceau."""

    @pytest.mark.parametrize(
        ("titre", "socle", "descripteur"),
        [
            ("Enfant du destin - David - Acoustic", "Enfant du destin - David", "Acoustic"),
            ("Enfant du destin - Daoud (Acoustic)", "Enfant du destin - Daoud", "Acoustic"),
            ("La Boulette - Pt. 2 - Live 2006", "La Boulette - Pt. 2", "Live 2006"),
            # Inchangés : le premier tiret ouvre bien le descripteur…
            ("Hier - Live - Paris La Défense", "Hier", "Live - Paris La Défense"),
            ("On est encore là - Bercy 2008 (Live)", "On est encore là", "Bercy 2008 (Live)"),
            # … ou la version n'est ni dans un segment, ni dans le groupe final.
            ("A - B (Hydro Remix) FREE DL", "A", "B (Hydro Remix) FREE DL"),
        ],
    )
    def test_coupe(self, titre, socle, descripteur):
        v = parse_variant(titre)
        assert (v.socle, v.descriptor) == (socle, descripteur)

    def test_deux_morceaux_de_la_serie_ne_sont_pas_le_meme(self):
        david, jihad = (f"Enfant du destin - {n} - Acoustic" for n in ("David", "Jihad"))
        assert not titres_equivalents(david, jihad)
        assert titres_equivalents(david, "Enfant du destin - David (Acoustic)")


class TestRevueDu20261222:
    @pytest.mark.parametrize(
        ("a", "b"),
        [
            ("née-nah (sped up)", "née-nah (slowed down)"),  # C2
            ("Dark Fantasy [V5]", "Dark Fantasy [V6]"),
            ("Vent [V14] (Crown Demo)", "Vent [V7]"),
            ("愛", "死"),  # C6 : deux souches vides
            ("Обновить", "Ярик и Лёня"),
            ("愛 (Remix)", "死 (Remix)"),
            ("???", "!!!"),
            ("Chapitre 1", "Part. 1"),
        ],
    )
    def test_deux_enregistrements(self, a, b):
        assert not vd.titres_equivalents(a, b)

    @pytest.mark.parametrize(
        ("a", "b"),
        [
            ("née-nah (sped up)", "née-nah - Sped Up"),
            ("Dark Fantasy [V5]", "Dark Fantasy (V5)"),
            ("SMUCKERS [V3]", "SMUCKERS (Alternate)"),
            ("Обновить", "обновить"),
            ("愛 (Remix)", "愛 - Remix"),
            ("Chapitre XII", "Chapitre 12"),  # C5
        ],
    )
    def test_le_meme(self, a, b):
        assert vd.titres_equivalents(a, b)

    @pytest.mark.parametrize(
        ("titre", "parties"),
        [
            ("Chapitre XII", {12}),
            ("Part XI", {11}),
            ("Episode XV", {15}),
            ("Pt. XXXIX", {39}),
            ("Pt. IV", {4}),
            ("Part VIX", set()),  # mal formé : pas un numéro
        ],
    )
    def test_les_parties_en_romains(self, titre, parties):
        assert vd.parties_du_morceau(titre) == parties
        vd.cle_titre(titre)  # levait ValueError au-delà de X


class TestPrisesNommeesAutrement:
    """Démos, « references » et lives aux noms différents : deux enregistrements
    (décision utilisateur 2026-12-22). Simulé sur la base : 281 paires séparées,
    dont 45 des 74 aux durées connues à plus de 10 s."""

    @pytest.mark.parametrize(
        ("a", "b"),
        [
            ("Highlights (Madonna Demo)", "Highlights (Young Thug Demo)"),
            ("Nightcrawler (Demo 1)", "Nightcrawler (Demo 2)"),
            ("Praise God (KayCyy Reference)", "Praise God (Pusha T Reference)"),
            ("Bad People [Malik Yusef Reference 1]", "Bad People [Malik Yusef Reference 2]"),
            ("New Angels (1st KIRBY Reference)", "New Angels (2nd KIRBY Reference)"),
            ("YUKON (LIVE FROM COACHELLA - Weekend I)", "YUKON (LIVE FROM COACHELLA - Weekend II)"),
            (
                "Pour un nouveau massacre (Live au Bataclan 1995)",
                "Pour un nouveau massacre (Live au Zénith de Paris 1995)",
            ),
            (
                "Unbreakable (Live from Movistar Arena Bogota, Colombia)",
                "Unbreakable (Live from Movistar Arena Santiago, Chile)",
            ),
        ],
    )
    def test_deux_enregistrements(self, a, b):
        assert not vd.titres_equivalents(a, b) and not vd.titres_equivalents(b, a)

    @pytest.mark.parametrize(
        ("a", "b"),
        [
            # Un seul côté nommé, ou un nom de plus d'un seul côté.
            ("LIFESTYLE (Demo)", "LIFESTYLE (Kanye Demo)"),
            ("Waves (Demo)", "Waves (Original Demo)"),
            ("Freeee (Demo)", "Freeee (Demo 2)"),
            ("DJ (Live au Zénith)", "DJ (Live au Zénith de Paris)"),
            # L'année d'un côté, le lieu de l'autre (décision du 2026-10-12).
            ("DJ - Live 2006", "DJ (Live au Zénith)"),
            # Des graphies.
            ("Feel Good Inc. (Noodle’s Demo)", "Feel Good Inc. (Noodle's Demo)"),
            (
                "Plentiful (Live from Allianz Park Sao Paulo Brazil)",
                "Plentiful (Live From Allianz Parque Sao Paulo Brazil)",
            ),
            ("Power (Saturday Night Live Version)", "Power (Live on SNL)"),
            ("Cosmo (Live; Version public)", "Cosmo - L'Everest à l'Orange Vélodrome; Live"),
            # Le même concert, sous la salle et sous le quartier.
            ("Feel Good Inc. (Live from the Apollo Theater)", "Feel Good Inc. - Live in Harlem"),
        ],
    )
    def test_le_meme(self, a, b):
        assert vd.titres_equivalents(a, b) and vd.titres_equivalents(b, a)

    def test_pour_qui_est_la_maquette_ne_dit_pas_qui_la_chante(self):
        a, b = "Tell Me (Drake Reference)", "Tell Me (Detox Reference Track)"
        assert vd.titres_equivalents(a, b)
