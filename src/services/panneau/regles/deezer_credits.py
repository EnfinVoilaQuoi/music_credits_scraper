"""Écarts Deezer : à QUI est la piste ? Crédits de complaisance, crédit en bloc,
piste d'un autre artiste.
"""

from __future__ import annotations

from collections.abc import Callable

from src.services.panneau.modele import Arbitrage
from src.utils.version_descriptors import titre_d_original_a_la_mention_pres, titre_generique


def _credits_de_la_piste(cas, lire_deezer: Callable) -> list[dict]:
    """Les contributeurs Deezer de la piste du cas (`GET /track/{id}`) ; vide
    si illisibles."""
    piste = ((cas.preuves or {}).get("ecart") or {}).get("piste") or {}
    if not piste.get("id"):
        return []
    lue = lire_deezer(int(piste["id"])) or {}
    return [c for c in lue.get("contributors") or [] if isinstance(c, dict)]


#: Contributeurs (hors principal) à partir desquels une liste de crédits
#: muette dans le titre est suspecte : `credits_de_complaisance`.
CONTRIBUTEURS_DE_COMPLAISANCE = 5


def credits_de_complaisance(titre: str, contributeurs: list[str], principal: str | None) -> bool:
    """PUR. Une piste qui crédite au moins `CONTRIBUTEURS_DE_COMPLAISANCE`
    contributeurs en plus de son principal, dont moins de la moitié sont nommés
    dans son titre : des crédits de complaisance (Felisberto Araujo, *TESTE DE
    FÉ* : KIDS SEE GHOSTS, Juice WRLD, Pop Smoke, Only The Family… sur un rap
    brésilien ; 16 fiches créées chez KSG et Kanye le 2026-11-13). Un vrai
    featuring à crédit de piste reste en deçà (simulé le 2026-11-13 sur les 229
    fiches sans page ni ID Spotify : aucun ; « J'entre dans le rap », 13
    contributeurs, est sur le disque de Swift Guad lui-même). La création de
    fiche va alors à l'humain."""
    from src.utils.title_matching import contains_as_words, names_match_as_words

    autres = [
        n for n in contributeurs if n and not (principal and names_match_as_words(principal, n))
    ]
    if len(autres) < CONTRIBUTEURS_DE_COMPLAISANCE:
        return False
    nommes = sum(1 for n in autres if contains_as_words(n, titre or ""))
    return nommes * 2 < len(autres)


#: Un disque d'au moins tant de pistes, crédité à au moins tant d'artistes.
PISTES_D_UN_CREDIT_EN_BLOC = 4


ARTISTES_D_UN_CREDIT_EN_BLOC = 3


def credit_en_bloc(album: dict, credites: set[int], ids_artiste: set) -> bool:
    """PUR. Le distributeur crédite-t-il les MÊMES artistes sur le disque entier
    d'un tiers, celui-ci compris ? Le crédit de la piste ne dit alors rien de sa
    présence. La forme seule ne prouve rien : un vrai disque commun a la même
    (*Balafrés* de Swift Guad, Paco et Itam ; *Fixpen Singe*). `credites` : les ID
    des contributeurs de la PISTE."""
    du_disque = {
        c.get("id") if isinstance(c, dict) else c[0] for c in album.get("contributors") or ()
    }
    return (
        len(du_disque) >= ARTISTES_D_UN_CREDIT_EN_BLOC
        and (album.get("nb_tracks") or 0) >= PISTES_D_UN_CREDIT_EN_BLOC
        and album.get("artist_id") not in ids_artiste
        and bool(du_disque & set(ids_artiste))
        and du_disque <= credites
    )


def _solo_d_un_membre(
    cas, ids_artiste: set, membres: frozenset, lire_deezer: Callable
) -> tuple[bool, Arbitrage | None]:
    """`(le disque est le solo d'un membre, arbitrage)`. Le disque d'un MEMBRE
    confirmé du groupe (`has_member`), que Deezer crédite en bloc au groupe
    (`credit_en_bloc`) : un groupe apporte ses morceaux à son membre, jamais
    l'inverse. Trois disques d'Ill Bill (*BILLY*, *Black Metal*, *Ill Bill Is the
    Future Vol. 2*) avaient fait 36 fiches chez La Coka Nostra (2026-12-22). Pas
    de fiche ; une piste où un AUTRE membre est crédité (« Scars » : Slaine et
    Everlast) ou qui a une page Genius va à l'humain."""
    from src.utils.title_matching import normalize_name

    ecart = (cas.preuves or {}).get("ecart") or {}
    piste, album = ecart.get("piste") or {}, ecart.get("album") or {}
    if normalize_name(album.get("artist_name") or "") not in membres:
        return False, None
    credits = [tuple(c) for c in piste.get("contributors") or ()] or [
        (c.get("id"), c.get("name")) for c in _credits_de_la_piste(cas, lire_deezer)
    ]
    if not credit_en_bloc(album, {cid for cid, _ in credits}, ids_artiste):
        return False, None
    presents = {normalize_name(nom or "") for _, nom in credits} & membres
    if len(presents) > 1 or ecart.get("genius"):
        return True, None
    return True, Arbitrage(
        "disque solo d'un membre, crédité en bloc à son groupe : pas de fiche",
        "normal",
        f"« {piste.get('title')} » de « {album.get('title')} » ({album.get('artist_name')})",
        regle="deezer.solo_d_un_membre",
    )


def _nomme_dans_un_credit(credits: list[dict], nom: str) -> bool:
    """Un contributeur dont le nom CONTIENT celui de l'artiste (mots entiers) :
    un duo, une formation (« Caballero & JeanJass »)."""
    from src.utils.title_matching import contains_as_words

    return bool(nom) and any(contains_as_words(nom, c.get("name") or "") for c in credits)


def _nom_de_l_artiste(ctx) -> str:
    """Le nom de l'artiste de la discographie du contexte (le plus fréquent)."""
    from collections import Counter

    noms = Counter(t.artist.name for t in (ctx.disco if ctx is not None else ()) if t.artist)
    return noms.most_common(1)[0][0] if noms else ""


def _credite_l_artiste(credits: list[dict], ids_artiste: set, nom: str) -> bool:
    from src.utils.title_matching import names_match_as_words

    return any(
        c.get("id") in ids_artiste or (nom and names_match_as_words(nom, c.get("name") or ""))
        for c in credits
    )


def _piste_d_un_autre_artiste(
    cas, ids_artiste: set, lire_deezer: Callable, nom_artiste: str = ""
) -> Arbitrage | None:
    """La piste « absente » que Deezer ne crédite pas à l'artiste — ni par
    l'ID de l'artiste ou de ses formations, ni par son nom sous un autre profil —
    sur le disque d'un TIERS où l'artiste n'a qu'une piste (R1, décision
    utilisateur 2026-11-13 : Kaaris sur *Classico* de Galactik beat, JID sur la
    BO de *Madden NFL 22* — 27 pistes d'autres artistes). Pas de fiche.

    JAMAIS sur un disque de l'artiste (`propre`) : son album récupère TOUTES ses
    pistes, intro d'un autre, skit, artistes de son label compris, même non
    créditées — c'est son choix (règle fondatrice des rattrapages Deezer,
    2026-09-21 ; rappelée le 2026-12-03, Aketo « ARABE DÉPASSÉ » de
    GrandBazaar sur *CHEVALIER BLESSÉ*). Le 2026-11-03, cette règle l'écartait
    aussi sur un disque propre (*G-Code* de The Game, les pistes de Garry) : à
    tort. Les crédits se lisent à la piste (`GET /track/{id}`,
    `contributors`) ; illisibles ou vides, rien n'est prouvé : l'humain."""
    if cas.detecteur not in ("deezer_absent", "deezer_album_absent"):
        return None
    ecart = (cas.preuves or {}).get("ecart") or {}
    piste, album = ecart.get("piste") or {}, ecart.get("album") or {}
    if album.get("artist_id") in ids_artiste:
        return None  # son disque : toutes ses pistes sont les siennes
    credits = _credits_de_la_piste(cas, lire_deezer)
    if not credits:
        return None
    # Sur le disque d'un tiers, l'ID seul prouve l'artiste (homonymes).
    if _credite_l_artiste(credits, ids_artiste, ""):
        return None
    if _nomme_dans_un_credit(credits, nom_artiste):
        # « Caballero & JeanJass » sur *Double Hélice 2* : sa formation, peut-être
        # pas encore liée — ni « pas de fiche » ni création : l'humain.
        return None
    return Arbitrage(
        "piste d'un autre artiste (crédits Deezer) : pas de fiche",
        "normal",
        f"« {piste.get('title')} » de « {album.get('title')} » créditée à "
        + ", ".join(c.get("name") or "?" for c in credits),
        regle="deezer.piste_d_un_autre",
    )


def _piste_creditee_sur_le_disque_d_un_autre(
    cas, ids_artiste: set, lire_deezer: Callable, nom_artiste: str
) -> Arbitrage | None:
    """R1, variante « créer » (décision utilisateur 2026-11-13) : la piste
    « absente » du disque d'un TIERS que Deezer crédite à l'artiste (invité :
    Furax sur *Jour De Deuil* de Reda La pire des races, Aketo chez L'Homme de
    L'Ombre) est une participation : la fiche se crée, comme une apparition.
    Titre d'original aux mentions près ; un titre générique reste à l'humain."""
    if cas.detecteur not in ("deezer_absent", "deezer_album_absent"):
        return None
    ecart = (cas.preuves or {}).get("ecart") or {}
    piste, album = ecart.get("piste") or {}, ecart.get("album") or {}
    if album.get("artist_id") in ids_artiste:
        return None
    titre = piste.get("title") or cas.morceau
    if titre_generique(titre) or not titre_d_original_a_la_mention_pres(titre):
        return None
    credits = _credits_de_la_piste(cas, lire_deezer)
    # L'ID seul (homonymes) ; un nom composé qui le contient (sa formation) : l'humain.
    if not credits or not _credite_l_artiste(credits, ids_artiste, ""):
        return None
    if credits_de_complaisance(
        titre, [c.get("name") or "" for c in credits], album.get("artist_name")
    ):
        return None
    if any(c.get("id") not in ids_artiste for c in credits) and _nomme_dans_un_credit(
        [c for c in credits if c.get("id") not in ids_artiste], nom_artiste
    ):
        return None
    return Arbitrage(
        f"piste créditée à l'artiste sur le disque de {album.get('artist_name') or 'un autre'} : "
        "créer la fiche",
        "deezer_appliquer",
        f"« {titre} » de « {album.get('title')} » — "
        + ", ".join(c.get("name") or "?" for c in credits),
        regle="deezer.creditee_chez_un_autre",
    )
