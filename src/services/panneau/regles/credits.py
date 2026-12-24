"""🎫 Crédits de l'API Genius que la page ne confirme pas."""

from __future__ import annotations

from src.services.panneau.modele import RUN, Arbitrage
from src.utils.credits_genius_api import SOURCE_API

# ── Crédits 🎫 que la page ne confirme pas (2026-11-22) ────────────────────

#: Décision utilisateur du 2026-11-22 : « on valide tout ce qu'on peut, mais
#: le reste va en indécidable, car sans autre info je ne peux pas trancher,
#: rien n'indique qu'ils sont faux ».
REGLES_CREDITS_API = frozenset({("credits_api", "normal"), ("credits_api", "indecidable")})


#: Sources de crédits INDÉPENDANTES de Genius qui confirment un crédit 🎫 :
#: Discogs, les contributeurs Deezer, les descriptions YouTube (Topic, clip).
#: Ni l'héritage, ni un crédit déduit d'un titre, ni Kworb.
SOURCES_TEMOINS_CREDITS = frozenset({"discogs", "deezer", "youtube_topic", "youtube_clip"})


#: Pour un rôle VOISIN seulement : la page Genius (même personne, autre rôle de
#: la même famille). Au même rôle, la page et l'API partageraient la clé.
SOURCES_TEMOINS_VOISINS = frozenset({"genius"})


def _familles_de_roles():
    from src.models.track import CreditRole as R

    familles = {
        "production": (R.PRODUCER, R.CO_PRODUCER, R.ADDITIONAL_PRODUCTION),
        "ecriture": (R.WRITER, R.COMPOSER, R.LYRICIST),
    }
    return {role: nom for nom, roles in familles.items() for role in roles}


#: Rôle → famille de rôles voisins (décision utilisateur 2026-11-23).
_FAMILLE_DE_ROLE = _familles_de_roles()


def arbitrage_credits_api(cas, track, _ctx) -> Arbitrage | None:
    """Chaque crédit 🎫 confirmé AU MÊME RÔLE (même personne au nom normalisé)
    par une source indépendante : ✓ Normal ; sinon « indécidable » — hors du
    panneau et du critère, le cas revient si ses crédits changent (la clé du
    cas porte la liste des crédits). Un cas « à faire par un run » (page pas
    relue depuis le détail API) n'est pas tranché : le run peut le régler.

    Mesuré le 2026-11-22 sur une copie : 189 crédits 🎫 sur 96 cas, 1 seul
    confirmé au même rôle, aucune fiche couverte entière — tout va en
    indécidable : la table ne gardait qu'une source par crédit. Depuis e70
    (2026-11-23), un crédit 🎫 que Discogs, Deezer ou YouTube redonne À LA MÊME
    CLÉ porte cette source en confirmation, et elle compte ici.

    Rôles VOISINS (décision utilisateur 2026-11-23) : la même personne dans la
    même FAMILLE de rôles confirme aussi, et la page Genius y est un témoin —
    production (Producer, Co-Producer, Additional Production) et écriture
    (Writer, Composer, Lyricist). Une confirmation seulement, jamais une fusion
    de rôles ; chanter n'est pas écrire, un ingénieur n'est pas un producteur
    (Vocals, Engineer : hors familles)."""
    from src.utils.title_matching import normalize_name

    if cas.detecteur != "credits_api" or track is None or cas.nature == RUN:
        return None
    api = [c for c in track.credits if c.source == SOURCE_API]
    if not api:
        return None
    # Toutes les sources d'un crédit comptent, pas seulement celle de sa ligne
    # (`Credit.confirmations`, 2026-11-23) : la table n'a qu'une ligne par clé,
    # la seconde source qui donnait le même crédit était perdue.
    temoins = {
        (normalize_name(c.name), c.role)
        for c in track.credits
        if c.sources & SOURCES_TEMOINS_CREDITS and c.name
    }
    voisins = {
        (normalize_name(c.name), _FAMILLE_DE_ROLE[c.role])
        for c in track.credits
        if c.role in _FAMILLE_DE_ROLE
        and c.sources & (SOURCES_TEMOINS_CREDITS | SOURCES_TEMOINS_VOISINS)
        and c.name
    }

    def confirme(c) -> bool:
        cle = normalize_name(c.name)
        if (cle, c.role) in temoins:
            return True
        famille = _FAMILLE_DE_ROLE.get(c.role)
        return famille is not None and (cle, famille) in voisins

    confirmes = [c for c in api if confirme(c)]
    if len(confirmes) == len(api):
        return Arbitrage(
            "chaque crédit 🎫 est confirmé (même rôle ou rôle voisin) par une autre source : ✓ Normal",
            "normal",
            ", ".join(f"{c.name} ({c.role.value})" for c in confirmes),
            regle="credits.api_confirmes",
        )
    return Arbitrage(
        "crédits 🎫 qu'aucune autre source ne confirme : indécidable",
        "indecidable",
        f"{len(confirmes)} / {len(api)} confirmé(s), même rôle ou rôle voisin",
        regle="credits.api_indecidable",
    )
