"""Les questions des gates, du panneau et des éditions, posées au juge."""

from __future__ import annotations

import re
import unicodedata

from src.utils.title_matching import normalize_title, strip_featuring
from src.utils.titres.cle import CleTitre, _sans_parentheses, cle_titre, titre_de_base
from src.utils.titres.disques import meme_disque
from src.utils.titres.generiques import sous_titres, titre_generique, titre_sans_sous_titre
from src.utils.titres.lecture import Kind, Variant, _tokens, parse_variant, titre_sans_edition
from src.utils.titres.versions import (
    _familles_de_rendition,
    meme_famille,
    meme_prise,
    nature_d_edition,
)
from src.utils.titres.vocabulaire import _GROUPE, MOTS_DE_MEME_MORCEAU

# ── Questions des GATES (chantier D, délégation, 2026-10-29) ───────────────────
#
# Les gates (Spotify, Deezer, Apple, Kworb, SongBPM, YouTube, LRC…) ne lisent
# plus les primitives (`parse_variant`, `meme_famille`, `meme_prise`, `Kind`) :
# ils posent l'une de ces questions, sur des TITRES, et le juge répond par la
# clé (`cle_titre`, en cache). Crible : `tests/test_juge_unique_des_titres.py`.


#: Débuts d'un sous-titre qui DÉCRIT la place du morceau sans en faire une
#: autre version : l'introduction d'un projet, l'extrait d'une bande originale.
_DEBUTS_DESCRIPTIFS = (
    ("intro", "to"),
    ("intro", "de"),
    ("intro", "du"),
    ("outro", "to"),
    ("extrait", "de"),
    ("extrait", "du"),
    ("extrait", "des"),
    ("tire", "de"),
    ("tire", "du"),
    ("from",),
    ("theme", "from"),
)


def sous_titre_descriptif(titre: str | None) -> bool:
    """PUR. L'unique sous-titre du titre DÉCRIT sa place (« 1985 (Intro to "The
    Fall Off") », « Mon poto (Extrait de la BO de "En Passant Pécho") », « Last
    One Standing (From Venom) ») : les organismes certifient le titre seul.
    Jamais un sous-titre libre (« Runaway (Film) », « Solo (Reprise) ») —
    décision utilisateur 2026-12-07, J. Cole « 1985 »."""
    groupes = sous_titres(titre)
    if len(groupes) != 1 or not titre_sans_sous_titre(titre):
        return False
    mots = _tokens(groupes[0])
    return any(
        len(mots) > len(debut) and tuple(mots[: len(debut)]) == debut
        for debut in _DEBUTS_DESCRIPTIFS
    )


def sigle_developpe(titre: str | None) -> bool:
    """PUR. Le titre est un SIGLE que son unique sous-titre développe, lettre
    pour lettre (« B.O.B. (Bombs Over Baghdad) », « U.O.E.N.O. » non : pas de
    sous-titre ; « Runaway (Film) » non : pas un sigle)."""
    groupes = sous_titres(titre)
    sans = titre_sans_sous_titre(titre)
    if len(groupes) != 1 or not sans:
        return False
    lettres = re.sub(r"[^a-z0-9]", "", normalize_title(sans))
    initiales = "".join(m[0] for m in re.findall(r"[a-z0-9]+", normalize_title(groupes[0])))
    return len(lettres) >= 2 and lettres == initiales


def porte_un_remix(titre: str | None) -> bool:
    """PUR. UN des groupes du titre, pas seulement le dernier, est un remix
    (« Poetic Justice [Remix] [Mixed] [Ushuaïa Ibiza 2024] », « DNA. (Mr.
    Carmack Remix) [Mixed] ») : la fiche est un autre enregistrement que son
    original, quels que soient les groupes qui suivent. Le MOT « remix » est
    exigé : « (Mixed) [Global Mix 1] » nomme le DJ mix, pas un remix."""
    if not titre:
        return False
    return any(_MOT_REMIX.search(m[1]) for m in _GROUPE.finditer(strip_featuring(titre)))


_MOT_REMIX = re.compile(r"\bremix(?:es)?\b", re.IGNORECASE)


def est_remix_nu(titre: str | None) -> bool:
    """PUR. « X (Remix) » : un remix dont le titre ne nomme pas le remixeur."""
    return cle_titre(titre).variant.kind == Kind.REMIX_BARE


def porte_une_version(titre: str | None) -> bool:
    """PUR. Le titre porte un descripteur de VERSION (remix, live, acoustique…) —
    une édition de diffusion (« Radio Edit ») n'en est pas une."""
    return cle_titre(titre).variant.kind != Kind.NONE


def prise_live(titre: str | None) -> bool:
    """PUR. Le titre (d'un morceau ou d'un DISQUE) désigne une prise LIVE :
    rendition de la famille live (« Les temps changent (Live) », « Le tour de
    la question (live) » chez iTunes). Une session ou un « Symphonic » en sont,
    comme dans `_FAMILLES_RENDITION`."""
    v = cle_titre(titre).variant
    return v.kind == Kind.RENDITION and "live" in _familles_de_rendition(v)


def prise_acoustique(titre: str | None) -> bool:
    """PUR. Le titre (d'un morceau ou d'un DISQUE) désigne une prise
    ACOUSTIQUE (« The Life Acoustic », « MTV Unplugged ») : rendition de la
    famille acoustique de `_FAMILLES_RENDITION`."""
    v = cle_titre(titre).variant
    return v.kind == Kind.RENDITION and "acoustique" in _familles_de_rendition(v)


#: Un disque dont le titre COMMENCE par « Live at / au / à… » (« Live At Open
#: Air Gampel (2004) » d'Everlast, que MusicBrainz ne type pas).
_DISQUE_LIVE_EN_TETE = re.compile(r"^live\s+(?:at|in|from|au|aux|à|a|du|de)\b", re.IGNORECASE)


#: Le même, au LIEU seulement : ce qu'un gate peut tenir pour un concert sans
#: autre preuve. « Live in My Bed », *Live From Section 8* et *Live From Compton*
#: (mixtapes) ne sont pas live ; les 8 « Live at / au / à » du brut Deezer le sont
#: (2026-12-23).
_DISQUE_LIVE_AU_LIEU = re.compile(r"^live\s+(?:at|au|aux|à)\s", re.IGNORECASE)


def disque_live(titre: str | None, *, live: bool = False) -> bool:
    """PUR. Le disque est live : MusicBrainz le dit (`live`, e64), son titre
    est une prise live (`prise_live`) ou commence par « Live at… »."""
    return bool(live or prise_live(titre) or _DISQUE_LIVE_EN_TETE.match(titre or ""))


def titre_de_la_prise_du_disque(
    titre: str | None,
    disque: str | None,
    *,
    live: bool = False,
    autre_enregistrement: bool = False,
) -> str | None:
    """PUR. Le titre COMPLÉTÉ de la piste au titre nu d'un disque live (`live` :
    MusicBrainz le dit, e64 ; ou `prise_live` du titre du disque) ou
    acoustique (`prise_acoustique`) : « Come Again » de *Live à Paris* →
    « Come Again (Live) ». Deezer omet le descripteur ; la fiche créée sous le
    titre nu aurait celui de l'original (décision utilisateur 2026-11-26).
    Sur un autre disque, la piste qu'on sait AUTRE ENREGISTREMENT du morceau
    connu (`autre_enregistrement`) prend le nom du disque : « Cash-misère » de
    *Flashback (mixtape retrospective 2006-2017)* → « Cash-misère (Version
    Flashback) », une version (décision utilisateur 2026-12-03, prises de
    mixtape reprises sur les compilations de Swift Guad). None si le titre
    porte déjà une version ou si rien ne la nomme."""
    if not titre or porte_une_version(titre):
        return None
    if disque_live(disque, live=live):
        return f"{titre} (Live)"
    if prise_acoustique(disque):
        return f"{titre} (Acoustic)"
    nom = _nom_court_du_disque(disque)
    if autre_enregistrement and nom:
        return f"{titre} (Version {nom})"
    return None


def _nom_court_du_disque(disque: str | None) -> str:
    """PUR. Le nom du disque sans ses groupes entre parenthèses ou crochets
    (« Flashback (mixtape retrospective 2006-2017) » → « Flashback ») ; le nom
    entier s'il n'en resterait rien."""
    court = re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", disque or "").strip(" -–")
    return court or (disque or "").strip()


def studio_sur_disque_live(
    titre: str | None, album: str | None, disque: str | None, *, live: bool = False
) -> bool:
    """PUR. Une piste du disque `disque`, LIVE (`live` : MusicBrainz le dit,
    e64 ; ou son titre, `prise_live`), désignerait-elle une fiche STUDIO —
    titre sans version, disque Genius ni live ni le même ? « Live à Paris » en
    est un aussi (`_DISQUE_LIVE_AU_LIEU`). Alors ce n'est pas
    son enregistrement : MC Solaar « Les temps changent » (*Paradisiaque*,
    197 s) portait les ID Deezer, Apple et Spotify du live de *Le tour de la
    question* (219 s), corrigé à la main le 2026-10-31. La page Genius d'une
    piste du live (« Galaktika », disque *Le tour de la question*) en est une."""
    if not (live or prise_live(disque) or _DISQUE_LIVE_AU_LIEU.match(disque or "")):
        return False
    if porte_une_version(titre) or disque_live(album):
        return False
    return not meme_disque(album, disque)


#: Mots d'un titre AMBIGU (version, prise, titre générique) — en mots entiers.
_MOTS_AMBIGUS = re.compile(
    r"\b(?:intro|outro|interlude|skit|prelude|prélude|remix|rmx|mix|live|edit|version|"
    r"demo|démo|acoustic|acoustique|instrumentale?|chopped|screwed|slowed|sped|reprise|"
    r"freestyle|session|snippet|extended|radio)\b",
    re.IGNORECASE,
)


def titre_d_original(titre: str | None) -> bool:
    """PUR. Le titre est celui d'un ORIGINAL sans ambiguïté — PRUDENT à
    dessein : un groupe entre parenthèses ou crochets, un « - » suffixe, un mot
    de version ou de titre générique suffisent à le rendre à l'humain (« Nuit
    (Interlude) », « … [ChoppedNotSlopped] » que `parse_variant` ne lit pas).
    Les règles du panneau (`politiques_revue`) et le verdict de durée le
    partagent (déplacé ici le 2026-10-31)."""
    if not titre:
        return False
    if re.search(r"[\(\[]| - ", titre) or _MOTS_AMBIGUS.search(titre):
        return False
    return not porte_une_version(titre) and not titre_generique(titre)


def titre_d_original_a_la_mention_pres(titre: str | None) -> bool:
    """PUR. `titre_d_original`, aux MENTIONS près : édition de diffusion
    (« (Bonus Track) », « (2024 Remastered) », « (Album Version Edited) ») et
    sous-titre sans version (« (From "8 Mile" Soundtrack) », « (feat. Oldpee) »,
    « [G-Code] »). Jamais un mot de version, de prise ni de titre générique,
    même en sous-titre (« J'déboule (Intro) », « … (Live) » restent ambigus).
    Règle R5 des écarts Deezer (décision utilisateur 2026-11-13)."""
    if titre_d_original(titre):
        return True
    if not titre:
        return False
    sans_edition = titre_sans_edition(titre) or titre
    if _MOTS_AMBIGUS.search(sans_edition):
        return False
    base = titre_de_base(sans_edition)
    return bool(base) and titre_d_original(base)


def meme_famille_de_version(a: str | None, b: str | None) -> bool:
    """PUR. Les DESCRIPTEURS des deux titres désignent la même version
    (`meme_famille`) ; le reste du titre n'est pas jugé ici."""
    return meme_famille(cle_titre(a).variant, cle_titre(b).variant)


def version_au_qualificatif_pres(a: str | None, b: str | None) -> bool:
    """PUR. Deux descripteurs de la même famille de PRISE qui ne diffèrent que
    par un qualificatif de plus d'un seul côté (« Live 2006; Version EP » /
    « Live 2006 ») : le titre ne départage pas (gate Spotify, 2026-10-15)."""
    va, vb = cle_titre(a).variant, cle_titre(b).variant
    return not meme_famille(va, vb) and meme_famille(va, vb, compter_qualificatifs=False)


def debut_de_titre(tronque: str | None, complet: str | None) -> bool:
    """PUR. `tronque`, un titre COUPÉ en fin par un affichage de longueur
    limitée, est-il le début de `complet`, invités retirés ? Son dernier mot,
    peut-être coupé, n'est que le début du mot correspondant (Kworb « Cudi the
    Kid (feat. …) - Lucky Date VIP Dru » pour « Cudi the Kid (Lucky Date VIP
    Drumstep Edit) », 2026-10-31). Par MOTS entiers, sauf le dernier."""
    a = _tokens(strip_featuring(tronque or ""))
    b = _tokens(strip_featuring(complet or ""))
    if len(a) < 2 or len(a) > len(b):
        return False
    *tete, fin = a
    return b[: len(tete)] == tete and b[len(tete)].startswith(fin)


def libelle_de_la_version(libelle: str | None, titre: str | None, *, tronque=False) -> bool:
    """PUR. Le libellé d'un catalogue pour un ID (« La Gamberge - Live 2006 »)
    désigne-t-il la version de `titre` (« La Gamberge (Live 2006; Version EP) ») ?
    Même famille de descripteurs, ou un qualificatif de plus d'un seul côté :
    le libellé ne départage pas, l'ID a été jugé par sa durée (gate Spotify).
    `tronque` : le libellé est coupé en fin (`debut_de_titre`)."""
    return (
        meme_famille_de_version(libelle, titre)
        or version_au_qualificatif_pres(libelle, titre)
        or (tronque and debut_de_titre(libelle, titre))
    )


def meme_version_stricte(a: str | None, b: str | None) -> bool:
    """PUR. Deux titres qu'un rapprochement FLOU peut confondre : même absence
    de descripteur (une coquille), même remix, ou même PRISE (`meme_prise` :
    « Live » ≈ « Acoustic », mais « Live Version » ≠ « Long Version », que la
    famille « édition » réunissait par le seul mot « Version ») — flou Kworb."""
    va, vb = cle_titre(a).variant, cle_titre(b).variant
    if va.kind == Kind.NONE and vb.kind == Kind.NONE:
        return True
    if va.est_remix and vb.est_remix:
        return meme_famille(va, vb)
    return meme_prise(va, vb)


def meme_version_certifiee(titre_certif: str | None, titre_version: str | None) -> bool:
    """PUR. La certif `titre_certif` est-elle celle de la VERSION `titre_version`
    (même nature ; deux remix de la même famille — deux remixeurs nommés
    différents sont deux remix —, ou la même PRISE : `meme_prise`) ? Un titre
    sans descripteur n'est la version de rien (échos des certifs, 2026-09-26).
    2026-11-24 : la certif de « DOLCE CAMARA (SNIGHT B REMIX) » quittait
    l'original pour la fiche « Dolce Camara (Dee Mad x Akalex Remix) », qui ne
    la prenait pas — perdue (audit `certif_non_reliee`)."""
    ec, ev = cle_titre(titre_certif).variant, cle_titre(titre_version).variant
    if ec.kind == Kind.NONE or ec.kind != ev.kind:
        return False
    return meme_famille(ec, ev) if ev.est_remix else meme_prise(ec, ev)


def meme_prise_du_morceau(a: str | None, b: str | None) -> bool:
    """PUR. Deux renditions du MÊME morceau (même socle normalisé) dans la même
    PRISE (`meme_prise`) — une ligne Kworb « Nudes - Acoustic » est à la fiche
    « Nudes (Live at AK Studios) » si elle existe."""
    ka, kb = cle_titre(a), cle_titre(b)
    return normalize_title(ka.variant.socle) == normalize_title(kb.variant.socle) and meme_prise(
        ka.variant, kb.variant
    )


def remix_du_meme_morceau(a: str | None, b: str | None) -> bool:
    """PUR. `a` est un remix (nu ou nommé) du morceau dont `b` a le socle — une
    fiche « X (Remix) » est candidate pour la ligne Kworb « X - Y Remix »."""
    ka, kb = cle_titre(a), cle_titre(b)
    return ka.variant.est_remix and normalize_title(ka.variant.socle) == normalize_title(
        kb.variant.socle
    )


#: Mots qui font d'un titre une COUPE du morceau qu'il nomme : le même morceau,
#: donc le même tempo, une autre durée (« Extrait ULTRA », « Jesus Walks
#: Snippet » — décision utilisateur 2026-10-30).
MOTS_DE_COUPE = frozenset({"extrait", "extraits", "extract", "excerpt", "snippet", "preview"})


#: Relations de deux titres dont l'un contient l'autre (`relation_des_titres`).
COUPE, PARTIE, VERSION, AUTRE_MORCEAU = "coupe", "partie", "version", "autre_morceau"


#: « BULLY V1 » : une prise numérotée hors parenthèses (« [V2] » est déjà un
#: descripteur de `parse_variant`).
_NUMERO_DE_VERSION_NU = re.compile(r"(?:^|\s)v\d{1,2}(?:\s|$)")


def titre_numerote(titre: str | None) -> bool:
    """PUR. Le titre porte un numéro de PARTIE (« Civilisé, partie 1 »,
    « HIGHS AND LOWS 2 ») — le côté numéroté d'une relation `PARTIE`."""
    return bool(cle_titre(titre).parties)


def _socle_sans_numero(k: CleTitre) -> str:
    """Le socle sans le nombre FINAL qui en fait une partie (« highs and lows2 »
    — la normalisation colle le chiffre au mot)."""
    return re.sub(r"\s*\d{1,3}$", "", k.socle).strip() if k.parties else k.socle


def _reste_hors_coupe(k: CleTitre) -> str | None:
    """Le titre normalisé sans ses mots de COUPE, s'il en porte ; sinon None."""
    mots = k.norme.split()
    if not any(m in MOTS_DE_COUPE for m in mots):
        return None
    return " ".join(m for m in mots if m not in MOTS_DE_COUPE)


def relation_des_titres(a: str | None, b: str | None) -> str | None:
    """PUR. Ce que les TITRES disent de deux fiches d'un artiste dont l'un
    contient l'autre (mesures SongBPM partagées, décision utilisateur
    2026-10-30) :

    - `COUPE` — l'un est une coupe de l'autre, qu'il nomme : « Extrait ULTRA » /
      « Ultra », « Jesus Walks Snippet » / « Jesus Walks (Intro) » (un mot de
      même morceau entre parenthèses ne compte pas) ;
    - `VERSION` — l'un porte une version (« Bad Mood (Demo) », « [Mixed] »,
      « BULLY V1 »), ou une édition de diffusion : le tempo peut différer ;
    - `PARTIE` — même socle, un seul des deux numéroté (« Civilisé, partie 1 » /
      « Civilisé », « Argent noir » / « Argent noir part. 3 ») : partie d'un
      tout ou suite, le titre ne le dit pas — les paroles et les durées, si ;
    - `AUTRE_MORCEAU` — deux socles différents sans marqueur (« Tree » / « That
      Tree », « Night » / « through the late night »), ou deux parties
      différentes ;
    - None — titres vides ou égaux."""
    ka, kb = cle_titre(a), cle_titre(b)
    if not ka.norme or not kb.norme or ka.norme == kb.norme:
        return None
    for x, y in ((ka, kb), (kb, ka)):
        reste = _reste_hors_coupe(x)
        if reste and _reste_hors_coupe(y) is None:
            entier = {y.norme, y.socle, normalize_title(_sans_parentheses(y.titre))}
            if reste in entier or normalize_title(x.variant.socle) in entier:
                return COUPE
    for k in (ka, kb):
        if (
            k.variant.kind != Kind.NONE
            or k.variant.edition
            or _NUMERO_DE_VERSION_NU.search(k.norme)
        ):
            return VERSION
    if ka.parties != kb.parties and _socle_sans_numero(ka) == _socle_sans_numero(kb):
        return PARTIE if not (ka.parties and kb.parties) else AUTRE_MORCEAU
    return AUTRE_MORCEAU


def edition_de_diffusion(titre: str | None) -> str | None:
    """PUR. Le libellé de l'ÉDITION de diffusion que porte le titre (« Radio
    Edit », « 2011 Remaster » : même fiche que l'original), ou None."""
    return cle_titre(titre).variant.edition


# ── Questions du panneau, des éditions et du catalogue Deezer (2026-10-30) ─────
# Second passage de la délégation : ces modules lisaient `parse_variant` et
# `Kind` pour une seule réponse à la fois (le socle, le remixeur, « est-ce un
# remix ? ») ; ils posent désormais la question. Chacune rend exactement ce
# que la lecture directe rendait (`cle_titre(t).variant` = `parse_variant(t)`).


def meme_titre_normalise(a: str | None, b: str | None) -> bool:
    """PUR. Les deux titres sont ÉGAUX une fois normalisés (casse, accents,
    ponctuation, featurings — `normalize_title`) : la question la plus étroite,
    sans version ni graphie équivalente (`titres_equivalents` est plus large).
    Un nom de disque se compare de même. Deux vides sont égaux."""
    return normalize_title(a or "") == normalize_title(b or "")


def titre_plus_long(titre: str | None, autre: str | None) -> bool:
    """PUR. `autre` porte tous les mots normalisés de `titre` (featurings
    retirés, `normalize_title`) et d'autres en plus : « Bande organisée » /
    « Bande organisée (Remix) », un titre que la source a complété. Mots pris
    comme ensembles, ordre ignoré."""
    mots, mots_autre = set(normalize_title(titre or "").split()), set(
        normalize_title(autre or "").split()
    )
    return bool(mots_autre - mots) and mots <= mots_autre


def est_un_remix(titre: str | None) -> bool:
    """PUR. Le titre porte un descripteur de REMIX, nommé ou nu."""
    return cle_titre(titre).variant.est_remix


def est_une_rendition(titre: str | None) -> bool:
    """PUR. Le titre porte un descripteur de RENDITION (live, acoustique,
    instrumental, « Version X »…) — ni remix ni édition de diffusion."""
    return cle_titre(titre).variant.kind == Kind.RENDITION


def est_remix_nomme(titre: str | None) -> bool:
    """PUR. Le titre porte un descripteur de REMIX qui NOMME son remixeur
    (« Dolce Camara - Snight B Remix »), à la différence du remix nu."""
    return cle_titre(titre).variant.kind == Kind.REMIX_NAMED


def nature_de_version(titre: str | None) -> str:
    """PUR. La nature de la version que porte le titre, en clair : ``none``
    (le morceau), ``rendition``, ``remix_named`` ou ``remix_bare``. Pour AFFICHER
    ou stocker la nature ; pour décider, poser la question qui la tranche
    (`porte_une_version`, `est_une_rendition`, `est_remix_nomme`…)."""
    return cle_titre(titre).variant.kind.value


def remixeur_du_titre(titre: str | None) -> str | None:
    """PUR. Le remixeur que le titre NOMME (« Snight B » de « Dolce Camara -
    Snight B Remix »), ou None."""
    return cle_titre(titre).variant.remixer


def socle_du_titre(titre: str | None) -> str:
    """PUR. Le titre sans son descripteur de version ni ses featurings, en
    graphie d'origine (« Dolce Camara » ; la clé normalisée est
    `socle_normalise`)."""
    return cle_titre(titre).variant.socle


def descripteur_du_titre(titre: str | None) -> str | None:
    """PUR. Le descripteur de version tel qu'écrit (« Snight B Remix »), None
    sans version."""
    return cle_titre(titre).variant.descriptor


def _dit_instrumental(v: Variant) -> bool:
    return any(t.startswith("instrumental") for t in _tokens(v.descriptor or ""))


def rendition_instrumentale(titre: str | None) -> bool:
    """PUR. Une RENDITION dont le descripteur dit « instrumental »
    (« Boulbi (Instrumental) »)."""
    v = cle_titre(titre).variant
    return v.kind == Kind.RENDITION and _dit_instrumental(v)


def version_instrumentale(titre: str | None) -> bool:
    """PUR. Le descripteur de version dit « instrumental », remix compris
    (« X (Remix) [Instrumental] », que `rendition_instrumentale` range en remix)."""
    return _dit_instrumental(cle_titre(titre).variant)


_MOT_CONCERT = re.compile(r"\bconcerts?\b", re.IGNORECASE)


_LIVE_FINAL_NU = re.compile(r"^(.*\S)\s+live$", re.IGNORECASE)


def prise_de_concert(titre: str | None) -> bool:
    """PUR. `prise_live`, ou un groupe entre parenthèses ou crochets qui dit
    « concert » (« Rap God (Concert Version) ») — jamais le mot nu (« Imagine ce
    son en concert »). Pour COMPTER les titres studio : les juges d'identité
    gardent `prise_live` (décision utilisateur 2026-12-19)."""
    return prise_live(titre) or any(
        _MOT_CONCERT.search(m[1]) for m in _GROUPE.finditer(titre or "")
    )


def titre_sans_live_final(titre: str | None) -> str | None:
    """PUR. Le titre sans son « LIVE » final NU (« YOUVOI LIVE » → « YOUVOI »),
    None s'il n'en a pas. Le mot seul ne prouve rien (« Better Way to Live ») :
    l'appelant exige que ce qui reste soit un morceau connu."""
    m = _LIVE_FINAL_NU.match((titre or "").strip())
    return m[1] if m else None


def meme_prise_de_version(a: str | None, b: str | None) -> bool:
    """PUR. Les descripteurs des deux titres désignent la même PRISE
    (`meme_prise` : « Live » ≈ « Acoustic », « Live Version » ≠ « Long
    Version ») ; le socle n'est pas jugé ici (`meme_prise_du_morceau`)."""
    return meme_prise(cle_titre(a).variant, cle_titre(b).variant)


#: Mentions éditoriales qui ne nomment aucune prise (« Album Version »).
_MENTIONS_EDITORIALES = frozenset(
    {"version", "original version", "version originale", "album version", "version album"}
)


def mention_editoriale(titre: str | None) -> bool:
    """PUR. Le titre ne porte qu'une mention éditoriale, pas une nouvelle prise
    musicale : une édition de DIFFUSION (radio edit, clean, explicit,
    remaster : même enregistrement, même fiche, décision utilisateur
    2026-09-24), ou une rendition « (Version) », « (Album Version) »… —
    classement du catalogue Deezer."""
    v = cle_titre(titre).variant
    if v.kind == Kind.NONE and v.edition:
        return True
    if v.kind != Kind.RENDITION:
        return False
    return normalize_title(v.descriptor or "") in _MENTIONS_EDITORIALES


def nature_de_l_edition(titre: str | None) -> str:
    """PUR. Ce que désigne le titre quand `version_heritage.famille_de` le range
    dans la famille « édition » : ``diffusion`` sans version (« Radio Edit »,
    « Explicit »), sinon `nature_d_edition` (``edition``, ``montage``,
    ``remix_named``, ``performance``, ``vitesse``, ``alternate``)."""
    v = cle_titre(titre).variant
    return "diffusion" if v.kind == Kind.NONE else nature_d_edition(v)


def doublons_evidents(fiches) -> bool:
    """Ces fiches d'un même artiste sont-elles À L'ÉVIDENCE le même enregistrement ?

    `fiches` = `[(titre, album)]`. Même titre normalisé SUR LE MÊME DISQUE
    (ou sans disque connu) — « Pour de Vrai » / « Pour de vrai » chez A2H,
    `UNIQUE(title, artist_id)` étant sensible à la casse ; mais PAS « OUTSIDE »
    (Jackboys 2) / « outside » (Birds in the Trap) chez Travis Scott, deux
    morceaux distincts au même titre — c'est l'album qui les sépare. Ou même
    PRISE (« Le cœur des filles (Acoustic) » / « (Unplugged) », « (Acoustic) » /
    « (Live at AK Studios) » — mesuré sur A2H, le live EST unplugged).
    Décision utilisateur 2026-09-22 : un ID Spotify ou une vidéo portés par de
    telles fiches ne sont pas « à départager », ce sont des doublons à
    FUSIONNER — les compteurs s'écrivent sur chacune, le rapport le dit en une
    ligne. Au-delà de deux fiches, toutes les paires doivent l'être.
    """
    from src.utils.title_matching import cle_album

    fiches = [(t, a) for t, a in (fiches or []) if t]
    if len(fiches) < 2:
        return False
    for i, (a, alb_a) in enumerate(fiches):
        ka = cle_titre(a)
        for b, alb_b in fiches[i + 1 :]:
            kb = cle_titre(b)
            if ka.norme == kb.norme:
                if not alb_a or not alb_b or cle_album(alb_a) == cle_album(alb_b):
                    continue
                return False
            if ka.parties != kb.parties:
                return False
            if ka.socle == kb.socle and meme_prise(ka.variant, kb.variant):
                continue
            return False
    return True


#: Écart de durée entre deux fiches d'une RÉÉDITION : deux catalogues d'un même
#: fichier (`vote_durees.TOLERANCE_S`).
ECART_REEDITION_S = 2


def reeditions_evidentes(fiches) -> bool:
    """Ces fiches sont-elles le MÊME enregistrement paru sur un album et sa
    réédition ? `fiches` = `[(titre, album, durée)]`.

    Même titre normalisé, chaque album une édition de l'autre (`meme_album` :
    « TYCOON » / « TYCOON (Deluxe) ») ET la même durée à 2 s : le titre et
    l'album ne suffisent pas, une Deluxe porte parfois une AUTRE prise sous le
    même titre (Kanye « I CAN'T WAIT » : 127 s sur *BULLY*, 137 s avec Lauryn
    Hill sur *BULLY - DELUXE*). Décision utilisateur 2026-10-26 : « Tycoon et
    Tycoon Deluxe, c'est une réédition d'album, ya rien de bizarre » — ni ID
    « partagé », ni doublon à fusionner."""
    from src.utils.title_matching import meme_album

    fiches = list(fiches or [])
    if len(fiches) < 2:
        return False
    for i, (titre_a, album_a, duree_a) in enumerate(fiches):
        for titre_b, album_b, duree_b in fiches[i + 1 :]:
            if not titre_a or cle_titre(titre_a).norme != cle_titre(titre_b or "").norme:
                return False
            if not meme_album(album_a, album_b):
                return False
            if not duree_a or not duree_b or abs(duree_a - duree_b) > ECART_REEDITION_S:
                return False
    return True


def medley_evident(titre_video: str | None, titres) -> bool:
    """Un clip DOUBLE : chaque morceau rattaché est nommé dans le titre de la
    vidéo (« Avec une rose / Masterclass (Clip Officiel) », « Prélude avant
    l'amour / A4 / Seulement L'Amour »). Comparaison par MOTS ENTIERS sur les
    socles normalisés, jamais par sous-chaîne."""
    from src.utils.title_matching import contains_as_words, developper_ligatures

    titres = [t for t in (titres or []) if t]
    if not titre_video or len(titres) < 2:
        return False

    # Pas `normalize_title` : elle colle l'espace devant un chiffre (« Donjon &
    # 2h22 » → « donjon2h22 ») et « 2h22 » cesserait d'être un mot.
    def _mots(texte: str) -> str:
        texte = developper_ligatures(texte)
        texte = unicodedata.normalize("NFKD", texte).encode("ascii", "ignore").decode("ascii")
        texte = re.sub(r"['’]", "", texte)
        return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", texte)).strip().lower()

    video = _mots(titre_video)
    return all(contains_as_words(_mots(parse_variant(t).socle), video) for t in titres)


def indice_meme_morceau(titre_kworb: str, titre_base: str) -> tuple[str, bool]:
    """Indice du dialogue Kworb pour une suggestion FLOUE : (libellé, coché ?).

    Un descripteur de version d'un côté ou de l'autre ⇒ « version différente
    probable » (décoché) ; un mot de même morceau (« Matrix (Intro) ») ⇒ « même
    morceau probable » (coché) ; sinon « à vérifier ». C'est l'ancien
    `_SAME_HINTS/_DIFF_HINTS` du dialogue, ramené au vocabulaire unique.
    """
    if parse_variant(titre_kworb).kind != Kind.NONE or parse_variant(titre_base).kind != Kind.NONE:
        return "⚠️ version différente probable", False
    mots = set(_tokens(titre_kworb)) | set(_tokens(titre_base))
    if mots & MOTS_DE_MEME_MORCEAU:
        return "✓ même morceau probable", True
    return "à vérifier", False


def mots_de_titre(titre: str | None) -> list[str]:
    """PUR. Les mots du titre, sans les invités (règle 3)."""
    return _tokens(strip_featuring(titre or ""))


def titre_contenu_ou_sigle(a: str | None, b: str | None) -> bool:
    """PUR. L'un des titres est-il l'autre en plus court — ses mots, deux au
    moins, à la suite dans l'autre (« Out The Game » / « Getting Out the Game »)
    — ou son SIGLE (« JW » / « James Worthy », « DCR » / « Dolce Camara
    Remix ») ? Jamais un titre générique (« Intro » se trouve partout). La
    question des règle 3 (2026-11-22) : deux pages, un même enregistrement ;
    le titre seul ne prouve rien, d'autres témoins sont exigés."""
    if titre_generique(a) or titre_generique(b):
        return False
    ma, mb = mots_de_titre(a), mots_de_titre(b)
    if not ma or not mb or ma == mb:
        return False
    for court, long_ in ((ma, mb), (mb, ma)):
        n = len(court)
        if (
            n >= 2
            and n < len(long_)
            and any(long_[i : i + n] == court for i in range(len(long_) - n + 1))
        ):
            return True
        if (
            n == 1
            and len(court[0]) >= 2
            and len(long_) == len(court[0])
            and "".join(m[0] for m in long_) == court[0]
        ):
            return True
    return False
