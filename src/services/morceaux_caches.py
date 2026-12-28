"""Donner sa fiche à un morceau caché, ou relier celle qu'il a (`utils.morceaux_caches`)."""

from __future__ import annotations

from src.models import Track
from src.models.track import Credit, CreditRole
from src.utils import morceaux_caches as mc
from src.utils.logger import get_logger
from src.utils.observation import Observation
from src.utils.track_soeurs import ORIGINE_MANUELLE

logger = get_logger(__name__)


def relier(dm, principal, cache, artiste: str, *, coupure: str | None = None) -> bool:
    """Relie `principal` à la fiche `cache`. Le texte caché passe à cette fiche si elle
    n'a pas de paroles, AVANT que le recalcul du principal ne le retire du sien. Une
    `coupure` absente du texte lève : elle ne couperait jamais rien."""
    if principal.id == cache.id:
        raise ValueError("un morceau ne se cache pas dans lui-même")
    texte = None
    if coupure:
        _, texte = mc.separer_paroles(principal.lyrics.text, [coupure])
        if texte is None:
            raise ValueError(f"« {coupure} » introuvable dans les paroles de « {principal.title} »")
    relations = [
        dict(r)
        for r in principal.relationships or []
        if not (r.get("type") == mc.TYPE and r.get("title") == cache.title)
    ]
    texte = _sans_son_annonce(texte)
    if texte and not cache.lyrics.text:
        cache.lyrics.text, cache.lyrics.source = texte, principal.lyrics.source
        dm.save_track(cache)
    relations.append(mc.relation_vers(cache, artiste, ORIGINE_MANUELLE, coupure))
    if not dm.record_relationships(principal.id, relations):
        return False
    principal.relationships = relations
    logger.info(f"« {cache.title} » relié : morceau caché de « {principal.title} »")
    return True


def _sans_son_annonce(texte: str | None) -> str | None:
    """Le texte sans la ligne qui l'annonce : sur sa propre fiche, il n'est plus caché.
    « [Chanson cachée : Colgate] » seule n'est pas un texte."""
    ligne, _, reste = (texte or "").partition("\n")
    return (reste.strip() if mc.annonce(ligne) else (texte or "").strip()) or None


def creer(
    dm,
    artist,
    principal,
    titre: str | None = None,
    *,
    coupure: str | None = None,
    duree: tuple[int, str] | None = None,
    producteurs=(),
    invites=(),
) -> Track:
    """Crée la fiche du morceau caché de `principal`, sur son disque et au nom de son
    interprète, puis la relie. `duree` = (secondes, source). Une fiche de l'artiste au
    même titre lève : sans page Genius, `save_track` écrirait DESSUS."""
    titre = titre or mc.titre_par_defaut(principal.title)
    if any((t.title or "").casefold() == titre.casefold() for t in dm.get_artist_tracks(artist.id)):
        raise ValueError(f"« {titre} » existe déjà chez {artist.name} : la relier")
    if coupure and mc.separer_paroles(principal.lyrics.text, [coupure])[1] is None:
        raise ValueError(f"« {coupure} » introuvable dans les paroles de « {principal.title} »")
    cache = Track(title=titre, artist=artist, album=principal.album)
    cache.release_date = principal.release_date
    cache.primary_artist_name = principal.primary_artist_name
    cache.is_featuring = principal.is_featuring
    cache.credits = [
        Credit(name=n, role=role, source="genius")
        for noms, role in ((producteurs, CreditRole.PRODUCER), (invites, CreditRole.FEATURED))
        for n in noms
    ]
    if duree:
        cache.duration = duree[0]
        cache.observations = [Observation("duration", duree[0], duree[1])]
    cache.id = dm.save_track(cache)
    dm.record_pending(cache)
    relier(dm, principal, cache, artist.name, coupure=coupure)
    return cache
