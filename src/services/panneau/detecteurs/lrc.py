"""LRC : douteux, de session live, d'une autre fiche, de l'original."""

from __future__ import annotations

import re

from src.services.panneau.detecteurs.doublons import _titre_sans_feat
from src.services.panneau.detecteurs.songbpm import autre_prise_hors_plateformes
from src.utils.concordance_paroles import (
    MOTS_MIN,
    SEUIL_FAUX,
    SEUIL_JUSTE,
    SEUIL_JUSTE_BIGRAMMES,
    bigrammes,
    lrc_dementi,
    mots,
    paroles_de_reference,
    recouvrement,
)
from src.utils.seuils_durees import MEME_FICHIER_S
from src.utils.version_descriptors import porte_une_version, socle_normalise
from src.utils.video_nommee import session_live

# ── Paroles, pages, crédits ─────────────────────────────────────────────────


#: Sous ce nombre de mots distincts, les paroles Genius sont un EXTRAIT (snippet,
#: fragment — « Good Ass Job » : 12 mots pour un LRC de 190) : le recouvrement ne
#: peut ni confirmer ni douter. Le démenti, lui, reste jugé dès 8 mots.
MOTS_MIN_DOUTE = 40


def _versions_soeurs(a, b) -> bool:
    """Deux VERSIONS d'un même socle dont aucune n'est l'original (« Can't Tell Me
    Nothing (R.O.C. Remix) » / « (Jeezy Remix) ») : peut-être le même morceau
    sous deux pages."""
    if not porte_une_version(a.title) or not porte_une_version(b.title):
        return False
    return socle_normalise(a.title) == socle_normalise(b.title)


def _verdict_lrc(track, ctx):
    """`(code, motif, preuves)` d'un LRC que l'oracle ne tranche pas seul, ou
    None — code `lrc` (douteux), `doublon` (le LRC d'une version sœur). Mémorisé :
    trois détecteurs le consultent."""
    cache = ctx.memo("verdict_lrc", dict) if ctx is not None else {}
    if track.id in cache:
        return cache[track.id]
    cache[track.id] = verdict = _juger_lrc(track, ctx)
    return verdict


def _juger_lrc(track, ctx):
    if not track.lyrics.synced:
        return None
    ref = paroles_de_reference(track.lyrics.text, track.lyrics.source)
    if lrc_dementi(ref, track.lyrics.synced, track.duration) or len(mots(ref)) < MOTS_MIN_DOUTE:
        return None
    source = track.lyrics.synced_source
    trouve = _lrc_autre_candidat(track, ctx) if ctx is not None else None
    if trouve is not None:
        autre, meilleur, propre = trouve
        if _lrc_formel(track, ctx, trouve):
            return None  # formel : `lrc_d_une_autre_fiche`
        preuves = {
            "autre": autre.id,
            "bigrammes": round(propre, 2),
            "bigrammes_autre": round(meilleur, 2),
            "source": source,
        }
        if _versions_soeurs(track, autre):
            return (
                "doublon",
                f"même morceau que « {autre.title} » ? Son LRC ({source or '?'}) y colle à "
                f"{meilleur:.0%}, à {propre:.0%} aux paroles de celle-ci",
                {**preuves, "autres": [autre.id]},
            )
        return (
            "lrc",
            f"LRC ({source or '?'}) peut-être celui de « {autre.title} » "
            f"({meilleur:.0%} de paires communes, {propre:.0%} avec ses propres paroles)",
            preuves,
        )
    score = recouvrement(ref, track.lyrics.synced)
    if score is not None and SEUIL_FAUX <= score < SEUIL_JUSTE:
        return (
            "lrc",
            f"LRC ({source or '?'}) : {score:.0%} de mots communs avec les paroles Genius",
            {"recouvrement": score, "source": source},
        )
    return None


def lrc_douteux(track, ctx=None):
    """LRC ni démenti (écarté d'office) ni confirmé (≥ 0,6) par les paroles
    Genius, ni reconnu comme celui d'une autre fiche : ce que l'oracle ne sait
    pas trancher seul. Les sessions live ont leur propre détecteur."""
    verdict = _verdict_lrc(track, ctx)
    if verdict and verdict[0] == "lrc" and not session_live(track):
        return verdict[1], verdict[2]
    return None


def lrc_session_live(track, ctx=None):
    """Les LRC douteux des versions live et des freestyles d'émission (Grünt,
    COLORS, OKLM, Skyrock, Planète Rap), rangés à part."""
    verdict = _verdict_lrc(track, ctx)
    if verdict and verdict[0] == "lrc" and session_live(track):
        return verdict[1], verdict[2]
    return None


def doublon_par_lrc(track, ctx):
    """Deux versions sœurs dont l'une porte le LRC qui colle aux paroles de
    l'autre : peut-être le même morceau sous deux pages — envoyé au traitement
    des doublons (fusion), le LRC pouvant aussi être retiré."""
    verdict = _verdict_lrc(track, ctx)
    if verdict and verdict[0] == "doublon":
        return verdict[1], verdict[2]
    return None


#: Écart minimal de paires communes entre l'autre fiche et la fiche elle-même
#: pour attribuer un LRC à l'autre (mesuré 2026-09-27 : 91 cas sur 230, démos et
#: références qui avaient reçu le LRC de l'original).
ECART_AUTRE_FICHE = 0.3


#: Au-delà, la fiche partage trop de son propre texte avec ce LRC pour que la
#: preuve soit formelle — lives, remix, démos qui reprennent le refrain, doublons
#: de casse (83 cas mesurés entre 0,4 et 0,6) : à trancher.
PROPRE_MAX_FORMEL = 0.4


#: … sauf quand le LRC colle NETTEMENT mieux à l'autre fiche (2026-09-28) :
#: au moins 70 % de ses paires, 25 points au-dessus des siennes, et moins de
#: 60 % avec les siennes. Relu sur la base entière : les 22 cas ainsi rendus
#: formels étaient TOUS une autre prise portant le LRC de son original (démo,
#: remix, « Version 1 », live, remaster, medley — le plus bas : 71 % contre 41 %).
AUTRE_MIN_NET, ECART_MIN_NET, PROPRE_MAX_NET = 0.70, 0.25, 0.60


#: Une paire de mots présente dans plus de fiches que cela (« i m », « you
#: know ») ne sert pas à désigner des candidates : l'index ne garde que les
#: paires rares, et seules les meilleures candidates sont comparées en entier.
_DF_MAX = 40


_CANDIDATES = 10


def _part_commune(a: set, b: set) -> float:
    return max(len(a & b) / len(a), len(a & b) / len(b)) if a and b else 0.0


def _references_bigrammes(ctx) -> dict:
    """`{track_id: (texte, bigrammes)}` des paroles Genius JUGEABLES de la
    discographie, calculé une fois par ouverture."""

    def fabrique():
        index = {}
        for t in ctx.disco:
            ref = paroles_de_reference(t.lyrics.text, t.lyrics.source)
            if ref and len(mots(ref)) >= MOTS_MIN:
                index[t.id] = (ref.strip(), bigrammes(ref))
        return index

    return ctx.memo("bigrammes", fabrique)


def _index_bigrammes(ctx) -> dict:
    """`{paire rare: [track_id]}` — sans lui, comparer chaque LRC à toutes les
    paroles de Kanye West coûtait 15 s à l'ouverture."""

    def fabrique():
        index: dict = {}
        for tid, (_texte, paires) in _references_bigrammes(ctx).items():
            for b in paires:
                index.setdefault(b, []).append(tid)
        return {b: tids for b, tids in index.items() if len(tids) <= _DF_MAX}

    return ctx.memo("index_bigrammes", fabrique)


def _lrc_autre_candidat(track, ctx):
    """`(autre fiche, part commune avec elle, part commune avec la sienne)` quand
    le LRC colle nettement mieux aux paroles d'une autre fiche ; None sinon.
    Mémorisé : deux détecteurs le consultent."""
    cache = ctx.memo("lrc_autre", dict)
    if track.id not in cache:
        cache[track.id] = _chercher_lrc_autre(track, ctx)
    return cache[track.id]


def _chercher_lrc_autre(track, ctx):
    lrc = track.lyrics.synced
    refs = _references_bigrammes(ctx)
    if not lrc or track.id not in refs or len(mots(lrc)) < MOTS_MIN:
        return None
    texte, siens = refs[track.id]
    paires = bigrammes(lrc)
    propre = _part_commune(siens, paires)
    if propre >= SEUIL_JUSTE_BIGRAMMES:
        return None
    par_id = ctx.memo("par_id", lambda: {t.id: t for t in ctx.disco})
    index = _index_bigrammes(ctx)
    votes: dict[int, int] = {}
    for b in paires:
        for tid in index.get(b, ()):
            votes[tid] = votes.get(tid, 0) + 1
    moi = _titre_sans_feat(track.title)
    meilleur, autre = 0.0, None
    for tid in sorted(votes, key=votes.get, reverse=True)[: _CANDIDATES + 2]:
        t = par_id[tid]
        if t is track or (track.genius_id and t.genius_id == track.genius_id):
            continue
        texte_autre, les_siens = refs[tid]
        if texte_autre == texte or _titre_sans_feat(t.title) == moi:
            continue
        part = _part_commune(les_siens, paires)
        if part > meilleur:
            meilleur, autre = part, t
    if autre is None or meilleur < SEUIL_JUSTE_BIGRAMMES or meilleur - propre < ECART_AUTRE_FICHE:
        return None
    return autre, meilleur, propre


def _part_du_lrc(autre, track, ctx) -> float:
    """Part des paires du LRC que les paroles de l'autre fiche EXPLIQUENT. La
    part commune retient le meilleur des deux sens : un EXTRAIT (« Manque de
    sommeil » de barely afk, huit lignes du refrain de *way back* samplées)
    y fait 100 % contre le LRC entier du morceau (2026-09-29 : six corrections
    fautives sur 25, toutes sous 45 %)."""
    paires = bigrammes(track.lyrics.synced)
    les_siens = _references_bigrammes(ctx)[autre.id][1]
    return len(les_siens & paires) / len(paires) if paires else 0.0


def _lrc_formel(track, ctx, trouve) -> bool:
    """Le LRC est-il FORMELLEMENT celui de l'autre fiche ? Oui sous 40 % de
    paires avec ses propres paroles ; oui aussi, au-delà, quand la fiche est une
    AUTRE PRISE hors plateformes et que l'autre fiche est SON original (une démo,
    un live inédit n'ont aucun LRC à eux — le refrain commun fait monter le
    recouvrement sans rien prouver)."""
    autre, meilleur, propre = trouve
    if propre < PROPRE_MAX_FORMEL or autre is autre_prise_hors_plateformes(track, ctx):
        return True
    # Deux versions SŒURS (aucune n'est l'original) posent une question de
    # fusion : elles restent au détecteur `doublon_lrc`.
    return (
        meilleur >= AUTRE_MIN_NET
        and _part_du_lrc(autre, track, ctx) >= AUTRE_MIN_NET
        and meilleur - propre >= ECART_MIN_NET
        and propre < PROPRE_MAX_NET
        and not _versions_soeurs(track, autre)
    )


def lrc_d_une_autre_fiche(track, ctx):
    """FORMEL. Le LRC colle aux paroles d'une AUTRE fiche de l'artiste (≥ 60 %
    de paires de mots communes), et à moins de 40 % aux siennes : c'est le LRC
    de l'autre (Kanye « Ghost Town (Demo) » portait celui de *Ghost Town*,
    « Get Off Me » celui de *Can't Tell Me Nothing*). Une fiche aux MÊMES
    paroles (version héritée, page sœur) ou au même titre n'est pas une autre
    fiche."""
    trouve = _lrc_autre_candidat(track, ctx)
    if trouve is None or not _lrc_formel(track, ctx, trouve):
        return None
    autre, meilleur, propre = trouve
    from src.utils.corrections_fiches import empreinte_lrc

    return (
        f"LRC de « {autre.title} » ({meilleur:.0%} de paires de mots communes, "
        f"{propre:.0%} avec ses propres paroles)",
        {
            "autre": autre.id,
            "bigrammes": round(propre, 2),
            "bigrammes_autre": round(meilleur, 2),
            "source": track.lyrics.synced_source,
            "empreinte": empreinte_lrc(track.lyrics.synced),
        },
    )


#: Part des paires du LRC que les paroles de l'ORIGINAL expliquent, et avance
#: minimale sur celles de la version, pour `lrc_de_l_original` (2026-10-31).
LRC_ORIGINAL_MIN, LRC_ORIGINAL_ECART = 0.8, 0.2


#: Au-delà, la version partage presque tout le texte : rien ne la distingue.
LRC_ORIGINAL_PROPRE_MAX = 0.8


#: Écart toléré entre la fin du LRC de la version et celle du LRC de l'original.
LRC_ORIGINAL_FIN_S = 5


#: Part des lignes communes aux deux LRC horodatées à `LIGNE_CALEE_S` près, sur
#: au moins `LIGNES_COMMUNES_MIN` lignes : le LRC suit l'audio de l'original
#: (mesuré le 2026-10-31 : 40 cas sur 45 au-dessus de 0,85, « Monster [Demo] »
#: 123 / 123 ; en dessous, « FML (Original Demo) » 31 / 52, laissé).
LRC_ORIGINAL_CALEES, LIGNE_CALEE_S, LIGNES_COMMUNES_MIN = 0.85, 1.0, 10


_LIGNE_LRC = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]\s*(.*)")


def _lignes_calees(lrc: str, lrc_autre: str) -> tuple[int, int]:
    """`(calées, communes)` : les lignes de `lrc` dont le texte est aussi dans
    `lrc_autre`, et parmi elles celles qu'une occurrence de `lrc_autre`
    horodate à `LIGNE_CALEE_S` près (un refrain revient : toute occurrence vaut)."""

    def lignes(texte):
        for m, s, t in _LIGNE_LRC.findall(texte or ""):
            cle = re.sub(r"\W+", " ", t).strip().casefold()
            if cle:
                yield int(m) * 60 + float(s), cle

    autres: dict[str, list[float]] = {}
    for ts, cle in lignes(lrc_autre):
        autres.setdefault(cle, []).append(ts)
    communes = [(ts, autres[cle]) for ts, cle in lignes(lrc) if cle in autres]
    calees = sum(any(abs(ts - x) <= LIGNE_CALEE_S for x in xs) for ts, xs in communes)
    return calees, len(communes)


def _lrc_copie_de_l_original(track, ctx):
    """Le LRC de la version est OCTET POUR OCTET celui d'une fiche sans
    descripteur du même socle (« Jump Around (Jason Nevins 2000 club mix) » =
    LRC de « Jump Around (Radio Edit) », « Nouvelle école (version longue) » =
    celui de « Nouvelle école ») : la recherche de paroles PAR LE TITRE a rendu
    celui de l'original. Un autre audio aurait d'autres horodatages ; les deux
    durées à ± 2 s (peut-être le même audio) ne sont pas jugées. Pas besoin de
    paroles Genius (un segment de DJ mix n'en a pas) : décision utilisateur
    2026-11-24, « supprime les erreurs » de l'audit `lrc_version`."""
    from src.utils.corrections_fiches import empreinte_lrc
    from src.utils.version_descriptors import meme_socle

    lrc = track.lyrics.synced.strip()
    if len(lrc) <= 100:
        return None

    def _par_texte():
        index: dict[str, list] = {}
        for t in ctx.disco:
            if t.lyrics.synced:
                index.setdefault(t.lyrics.synced.strip(), []).append(t)
        return index

    for autre in ctx.memo("lrc_par_texte", _par_texte).get(lrc, ()):
        if (
            autre.id == track.id
            or (track.genius_id and autre.genius_id == track.genius_id)
            or porte_une_version(autre.title)
            or not meme_socle(track.title, autre.title)
        ):
            continue
        if (
            track.duration
            and autre.duration
            and abs(int(track.duration) - int(autre.duration)) <= MEME_FICHIER_S
        ):
            return None
        return (
            f"LRC identique à celui de l'original « {autre.title} » (#{autre.id}) : "
            "trouvé par le titre, pas synchronisé sur l'audio de la version",
            {
                "autre": autre.id,
                "source": track.lyrics.synced_source,
                "empreinte": empreinte_lrc(track.lyrics.synced),
            },
        )
    return None


def lrc_de_l_original(track, ctx):
    """FORMEL. Une VERSION (démo, live, `[V…]`, référence, medley) porte le LRC
    de son ORIGINAL : ses paires de mots sont dans les paroles Genius de
    l'original (≥ 80 %, 20 points de plus que dans les siennes), et ses lignes
    sont horodatées comme celles du LRC de l'original, lu à part (≥ 85 % à 1 s
    près, fin à ± 5 s) — synchronisé sur l'audio de l'original, pas sur celui
    de la version. `lrc_autre_fiche` ne
    les voyait pas : leur texte commun dépasse 60 % (mesuré sur la base le
    2026-10-31 : 64 cas, « FML (Original Demo) », « Monster [Demo] »…).
    Deux versions de même durée (± 2 s) peuvent être le même audio : pas jugé."""
    from src.utils.lrc_garde import fin_du_lrc

    lrc = track.lyrics.synced
    if lrc and porte_une_version(track.title) and (copie := _lrc_copie_de_l_original(track, ctx)):
        return copie
    refs = _references_bigrammes(ctx)
    if not lrc or track.id not in refs or not porte_une_version(track.title):
        return None
    if len(mots(lrc)) < MOTS_MIN or lrc_d_une_autre_fiche(track, ctx) is not None:
        return None
    paires = bigrammes(lrc)
    propre = _part_commune(refs[track.id][1], paires)
    if not paires or propre >= LRC_ORIGINAL_PROPRE_MAX:
        return None
    par_id = ctx.memo("par_id", lambda: {t.id: t for t in ctx.disco})
    index = _index_bigrammes(ctx)
    votes: dict[int, int] = {}
    for b in paires:
        for tid in index.get(b, ()):
            votes[tid] = votes.get(tid, 0) + 1
    meilleur, autre = 0.0, None
    for tid in sorted(votes, key=votes.get, reverse=True)[: _CANDIDATES + 2]:
        t = par_id[tid]
        if t.id == track.id or (track.genius_id and t.genius_id == track.genius_id):
            continue
        part = len(refs[tid][1] & paires) / len(paires)
        if part > meilleur:
            meilleur, autre = part, t
    if (
        autre is None
        or porte_une_version(autre.title)
        or meilleur < LRC_ORIGINAL_MIN
        or meilleur - propre < LRC_ORIGINAL_ECART
        or not autre.lyrics.synced
    ):
        return None
    if (
        track.duration
        and autre.duration
        and abs(int(track.duration) - int(autre.duration)) <= MEME_FICHIER_S
    ):
        return None
    fin, fin_autre = fin_du_lrc(lrc), fin_du_lrc(autre.lyrics.synced)
    if not fin or not fin_autre or abs(fin - fin_autre) > LRC_ORIGINAL_FIN_S:
        return None
    calees, communes = _lignes_calees(lrc, autre.lyrics.synced)
    if communes < LIGNES_COMMUNES_MIN or calees < LRC_ORIGINAL_CALEES * communes:
        return None
    from src.utils.corrections_fiches import empreinte_lrc

    return (
        f"LRC de l'original « {autre.title} » ({meilleur:.0%} de ses paires de mots, "
        f"{propre:.0%} avec les siennes ; {calees} / {communes} lignes horodatées comme "
        f"le LRC de l'original, fin {fin} s / {fin_autre} s)",
        {
            "autre": autre.id,
            "bigrammes": round(propre, 2),
            "bigrammes_autre": round(meilleur, 2),
            "source": track.lyrics.synced_source,
            "empreinte": empreinte_lrc(lrc),
        },
    )
