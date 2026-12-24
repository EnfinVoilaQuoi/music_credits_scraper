"""Alias, noms civils et formations proposés par MusicBrainz, Discogs et Genius."""

from __future__ import annotations

from collections.abc import Callable

from src.services.panneau.detecteurs.liens import interpretes
from src.services.panneau.modele import Arbitrage

# ── Alias proposés ──────────────────────────────────────────────────────────


def politique_alias(cas, _track, ctx):
    """Un ALIAS proposé est confirmé quand MusicBrainz ET Discogs le donnent,
    quand MusicBrainz le type « nom d'artiste », ou quand Genius le crédite
    comme auteur sur `FICHES_MIN_LIEN` fiches de l'artiste (L1, 2026-10-31).
    Une page d'alias Discogs sans autre trace reste à l'humain : nom civil mal
    graphié (« Eli Yaffa » ; Genius écrit « Elie Yaffa ») ou nom douteux
    (« Global » chez Médine). Une formation n'est confirmée que si sa nature
    est connue (L2), ou si MusicBrainz ET Discogs la donnent
    (`_formation_mb_et_discogs`) ; sinon elle se tranche dans la fenêtre Groupes.
    Prudence : un alias confirmé devient un nom de RECHERCHE (certifications,
    collectifs) et un profil Spotify connu."""
    preuves = cas.preuves or {}
    kind, nom = preuves.get("kind"), preuves.get("nom")
    rel = next(
        (r for r in ctx.relations_proposees if r.kind == kind and r.related_name == nom),
        None,
    )
    if rel is None:
        return None
    tranche = _lien_par_les_noms_surs(rel, ctx)
    if tranche is not None:
        return tranche
    sources = set((rel.source or "").split("+"))
    if kind == "member_of":
        return (
            _formation_par_ses_morceaux(rel, ctx)
            or _formation_prouvee_par_genius(rel, ctx)
            or _formation_mb_et_discogs(rel, sources, ctx)
        )
    if kind == "has_member":
        return _formation_mb_et_discogs(rel, sources, ctx) or _membre_d_une_formation(
            rel, sources, ctx
        )
    if kind != "alias":
        return None
    if {"discogs", "musicbrainz"} <= sources:
        return Arbitrage(
            "confirmer l'alias",
            "confirmer_lien",
            "MusicBrainz ET Discogs",
            regle="lien.alias_mb_et_discogs",
        )
    if "musicbrainz" in sources and rel.detail == "Artist name":
        return Arbitrage(
            "confirmer l'alias",
            "confirmer_lien",
            "MusicBrainz : nom d'artiste (Artist name)",
            regle="lien.alias_nom_d_artiste",
        )
    creditees = _fiches_ou_il_ecrit(nom, ctx)
    if len(creditees) >= FICHES_MIN_LIEN:
        return Arbitrage(
            "confirmer l'alias",
            "confirmer_lien",
            f"Genius le crédite (auteur, compositeur, producteur) sur {len(creditees)} "
            f"fiches de l'artiste : {', '.join(creditees[:3])}…",
            regle="lien.alias_credite",
        )
    return None


#: Libellé de chaque verdict de `utils.liens_proposes.juger`.
_SENS_DES_LIENS = {
    "taire_lien": "garder pour info, jamais proposé",
    "refuser_lien": "refuser le lien",
    "confirmer_formation": "confirmer le lien de membre",
}


def _lien_par_les_noms_surs(rel, ctx) -> Arbitrage | None:
    """Ce que les noms SÛRS de l'artiste et de ses membres confirmés tranchent
    (`utils.liens_proposes.juger`, 2026-11-22) : nom civil de l'artiste, autre
    nom d'un membre connu, nom d'un membre proposé comme alias d'une formation,
    membre proposé à une personne."""
    from src.utils.liens_proposes import juger

    verdict = juger(rel.kind, rel.related_name, ctx.temoins_liens)
    if verdict is None:
        return None
    return Arbitrage(
        _SENS_DES_LIENS[verdict.action],
        verdict.action,
        verdict.motif,
        regle="lien.noms_surs",
    )


#: Fiches de l'artiste où Genius nomme un alias ou une formation proposés,
#: au-dessous desquelles le lien reste à l'humain (L1 / L2, 2026-10-31).
FICHES_MIN_LIEN = 3


_ROLES_D_AUTEUR = frozenset({"Writer", "Composer", "Lyricist", "Producer"})


def _fiches_ou_il_ecrit(nom: str, ctx) -> list[str]:
    """Titres des fiches dont les crédits Genius nomment `nom` (nom normalisé
    égal, jamais une sous-chaîne) dans un rôle d'auteur : le témoin d'un nom
    civil ou d'un nom de producteur (« Claude M'Barali », 22 fiches de MC
    Solaar)."""
    from src.utils.title_matching import normalize_name

    cle = normalize_name(nom)
    return [
        t.title
        for t in ctx.disco
        if any(
            c.role.value in _ROLES_D_AUTEUR and normalize_name(c.name) == cle
            for c in t.credits or []
        )
    ]


#: Interrupteur de `_formation_mb_et_discogs` : levé le 2026-11-06, validé par
#: l'utilisateur sur la simulation (12 liens / 13, N.H. tranché à part).
FORMATIONS_MB_ET_DISCOGS = True


def _formation_mb_et_discogs(rel, sources: set, ctx=None) -> Arbitrage | None:
    """Une formation que MusicBrainz ET Discogs donnent se confirme. Sa nature
    suit la règle validée le 2026-11-12 (`formations_genius.nature_par_les_parts`,
    mesurée hors ligne dans le brut, `ctx.natures_formations`) : la part de nos
    membres dans les morceaux Genius de la formation ; mesure indécise ou part
    nulle (homonyme, faux lien) ⇒ l'humain. Sans mesure (pas d'ID Genius, liste
    jamais lue) : « collectif » par défaut — prendre un groupe pour un collectif
    ne coûte presque rien, l'inverse apporte des morceaux en trop (décision
    utilisateur du 2026-11-06). Le lien de membre n'a pas de nature
    (`has_member`, navigation seulement). Une nature déjà proposée autre que
    « collectif » reste à l'humain (N.H. : groupe)."""
    if not FORMATIONS_MB_ET_DISCOGS or not {"discogs", "musicbrainz"} <= sources:
        return None
    if rel.formation and rel.formation != "collectif":
        return None
    if rel.kind != "member_of":
        return Arbitrage(
            "confirmer la formation (lien de membre)",
            "confirmer_formation",
            "MusicBrainz ET Discogs",
            regle="formation.membre_mb_et_discogs",
        )
    natures = ctx.natures_formations if ctx is not None else {}
    verdict = None if rel.formation else natures.get(rel.related_name)
    if verdict is None:
        return Arbitrage(
            "confirmer la formation (collectif)",
            "confirmer_formation",
            "MusicBrainz ET Discogs",
            regle="formation.collectif_par_defaut",
        )
    if verdict.nature is None:
        return None
    return Arbitrage(
        f"confirmer la formation ({verdict.nature})",
        "confirmer_formation",
        f"MusicBrainz ET Discogs ; Genius : {verdict.motif}",
        regle="formation.nature_mesuree",
    )


def _bonne_formation(ctx, creditees: Callable) -> bool:
    """La page MusicBrainz lue est bien celle de NOTRE formation, pas d'un
    homonyme (Swing : « Eric Kwok », le duo hongkongais) : un membre est déjà
    confirmé, ou un membre proposé par MusicBrainz est crédité par Genius sur
    `FICHES_MIN_LIEN` fiches."""
    t = ctx.temoins_liens
    if t is not None and (t.membres or t.a_des_membres):
        return True
    return any(
        len(creditees(r.related_name)) >= FICHES_MIN_LIEN
        for r in ctx.relations_proposees
        if r.kind == "has_member" and "musicbrainz" in (r.source or "")
    )


def _membre_d_une_formation(rel, sources: set, ctx) -> Arbitrage | None:
    """Un MEMBRE proposé à une formation (2026-12-21). Le lien `has_member` ne
    réunit rien : il nomme (navigation, noms sûrs des règles de liens) ; aucun
    morceau, crédit ni compteur n'en dépend.
      · MusicBrainz le donne (il y nomme l'artiste, « Ademo »), ou les crédits
        Genius le nomment sur `FICHES_MIN_LIEN` fiches (« Damon Albarn ») :
        confirmé ;
      · Discogs seul, et la formation a d'autres membres : le nom civil d'un
        membre déjà là (« Tarik Andrieu ») ou un musicien de scène : gardé pour
        info. Seul nom de la formation : l'humain."""
    from src.utils.title_matching import normalize_name

    def creditees(nom: str) -> list[str]:
        cle = normalize_name(nom)
        return [
            t.title
            for t in ctx.disco
            if any(normalize_name(c.name) == cle for c in t.credits or [])
        ]

    fiches = creditees(rel.related_name)
    if "musicbrainz" in sources and _bonne_formation(ctx, creditees):
        return Arbitrage(
            "confirmer le lien de membre",
            "confirmer_formation",
            "MusicBrainz",
            regle="formation.membre_musicbrainz",
        )
    if len(fiches) >= FICHES_MIN_LIEN:
        return Arbitrage(
            "confirmer le lien de membre",
            "confirmer_formation",
            f"crédité sur {len(fiches)} fiches : {', '.join(fiches[:3])}…",
            regle="formation.membre_credite",
        )
    if _bonne_formation(ctx, creditees):
        return Arbitrage(
            "garder pour info, jamais proposé",
            "taire_lien",
            "Discogs seul ; les membres de la formation sont déjà nommés",
            regle="formation.membre_pour_info",
        )
    return None


def _formation_prouvee_par_genius(rel, ctx) -> Arbitrage | None:
    """R4 (décision utilisateur 2026-11-13) : une formation proposée est
    confirmée quand la liste Genius du membre la donne pour artiste principal
    d'au moins `FICHES_MIN_LIEN` morceaux, sous un seul ID, ET que la nature
    mesurée avec cet ID est tranchée (groupe / collectif). Nature indécise,
    part nulle : l'humain. Simulé sur la copie du 13/11 : 21 liens prouvés sur
    40, aucune erreur vue (Bad Meets Evil, D12, Ideal J, Mafia K'1 Fry…)."""
    # `formations_prouvees` ne retient que les liens sans nature, à l'ID concordant.
    if rel.formation or ctx is None:
        return None
    entree = ctx.formations_prouvees.get(rel.related_name)
    if entree is None:
        return None
    genius_id, pages, verdict = entree
    if pages < FICHES_MIN_LIEN or verdict is None or verdict.nature is None:
        return None
    return Arbitrage(
        f"confirmer la formation ({verdict.nature}) — prouvée par Genius",
        "confirmer_formation_genius",
        f"Genius {genius_id} principal de {pages} morceaux du membre ; {verdict.motif}",
        regle="formation.prouvee_par_genius",
    )


def _formation_par_ses_morceaux(rel, ctx) -> Arbitrage | None:
    """Une formation proposée dont la NATURE (groupe / collectif) est déjà
    connue, et que Genius donne pour interprète d'au moins `FICHES_MIN_LIEN`
    fiches de l'artiste (L2, 2026-10-31 : « Hustle Gang », collectif, 4
    fiches de Travis Scott). Sans nature, la fenêtre « Groupes » décide."""
    from src.utils.title_matching import normalize_name

    if not rel.formation:
        return None
    cle = normalize_name(rel.related_name)
    fiches = [t.title for t in ctx.disco if cle in interpretes(t)]
    if len(fiches) < FICHES_MIN_LIEN:
        return None
    return Arbitrage(
        f"confirmer la formation ({rel.formation})",
        "confirmer_lien",
        f"interprète de {len(fiches)} fiches de l'artiste : {', '.join(fiches[:3])}…",
        regle="formation.interprete",
    )
