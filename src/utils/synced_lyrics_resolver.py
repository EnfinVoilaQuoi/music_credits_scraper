"""Résolution des paroles synchronisées d'UN morceau (extraction Phase F5-step1).

Une fonction par source, dans l'ordre où `resolve_track_synced_lyrics` les appelle :
YouTube Music (lu d'abord : sa durée sert à LRCLIB, son texte de secours), LRCLIB, le
croisement des deux (`lyrics_sync.compare_synced`), puis, si aucun n'a rien, Deezer et
Musixmatch. Chacune passe ses LRC à `_Juge` et émet ses observations PAR SOURCE.

`resolve_track_synced_lyrics` est GUI-FREE et sans effet de bord sur le morceau :
elle renvoie un `SyncedLyricsOutcome` que l'appelant applique (colonnes + compteurs
+ observations). Les clients LRCLIB/YTM/Musixmatch sont injectés (None si la source
n'est pas demandée) → testable offline avec des stubs. Son appelant est
`enrichment.providers.lyrics`.
"""

from dataclasses import dataclass, field
from datetime import datetime

from src.enrichment.observation import Observation
from src.utils.concordance_paroles import jugeable, lrc_dementi, paroles_de_reference
from src.utils.corrections_fiches import (
    empreinte_lrc,
    lrc_refuses,
    paroles_refusees,
    pistes_ytm_refusees,
)
from src.utils.logger import get_logger
from src.utils.lrc_garde import (
    CHAMP_DUREE_AUDIO,
    CHAMP_FOURNISSEUR,
    fournisseur_du_lrc,
    sans_lrc,
)
from src.utils.lyrics_sync import compare_synced, meme_minutage
from src.utils.titre_annee import EXCLUES_LRC, garde_pour
from src.utils.version_descriptors import meme_socle

logger = get_logger(__name__)


@dataclass
class SyncedLyricsOutcome:
    """Résultat de la résolution synchro/texte d'un morceau (sans mutation du track).

    L'appelant applique : `track.observations.extend(observations)`, les champs
    `lyrics_synced*` si non None, le fallback `text` si non None, et met à jour ses
    compteurs à partir de `synced_kind` / `synced_is_cross`.
    """

    observations: list = field(default_factory=list)
    # Synchro retenue (None si aucune source n'a donné de LRC exploitable).
    lyrics_synced: str | None = None
    lyrics_synced_source: str | None = None
    lyrics_synced_confidence: int | None = None
    # Origine du verdict pour les compteurs GUI : "lrclib" | "ytm" | "deezer" |
    # "musixmatch" | None.
    synced_kind: str | None = None
    synced_is_cross: bool = False  # confidence >= 2 (croisé/validé)
    # Sources qui ont RENDU un LRC à cette lecture, retenu ou écarté (2026-10-27).
    # Seule leur ancienne observation peut être purgée par une synchro forcée :
    # une source qui n'a pas répondu ne prouve pas qu'elle n'a plus son LRC.
    sources_repondues: set = field(default_factory=set)
    # Fallback TEXTE (paroles brutes YTM) — appliqué seulement si Genius n'a rien donné.
    text: str | None = None
    text_source: str | None = None


#: Provenances des vidéos d'une fiche, par ordre de CONFIANCE : un lien choisi
#: à la main, puis le morceau relevé dans les albums YTM de l'artiste, puis le
#: lien Genius, puis le lien retenu par une recherche.
_ORDRE_VIDEOS = ("manual", "ytm_album", "genius_media", "search_auto")


def videos_connues(track) -> list[str]:
    """Les vidéos DÉJÀ rattachées au morceau, les plus sûres d'abord.

    YTM en tire les paroles SANS recherche : mesuré le 2026-09-26, 70 paroles
    lues ainsi, 70 justes (la recherche texte en donnait 50 % de fausses)."""
    rang = {s: i for i, s in enumerate(_ORDRE_VIDEOS)}
    vues = sorted(
        (v for v in track.videos if v.video_id),
        key=lambda v: rang.get(v.source, len(rang)),
    )
    return list(dict.fromkeys(v.video_id for v in vues))


class _Juge:
    """Ce qui écarte un LRC, quelle que soit sa source."""

    def __init__(self, track, garde) -> None:
        self.track = track
        self.garde = garde
        # Paroles Genius du morceau : l'oracle qui DÉMENT un LRC d'un autre morceau
        # (2026-09-26 : 50 % des LRC YTM, 1,8 % des LRCLIB). Sans elles, YTM exige
        # le même socle de titre — sinon il prend le 1ᵉʳ résultat du bon artiste.
        self.paroles = paroles_de_reference(track.lyrics.text, track.lyrics.source)
        self.refuses = lrc_refuses(track)
        # « Suzy » / « Suzy 2003 » : le LRC d'un morceau à l'année de la JUMELLE
        # n'est pas le sien (2026-10-29, `titre_annee` — « Muzik (2003) », 56 s,
        # portait le LRC YTM de 170 s de « Muzik »).
        self.garde_annee = garde_pour(track, EXCLUES_LRC)

    def sans_paroles(self) -> bool:
        """Rien pour démentir un LRC : le titre est la seule garde."""
        return not jugeable(self.paroles)

    def ecarter(self, source: str, motif: str) -> None:
        logger.info(f"⏭ {self.track.title}: LRC {source} écarté — {motif}")

    def annee_de_la_jumelle(self, titre, duree, source: str) -> bool:
        if self.garde_annee is None or not titre:
            return False
        motif = self.garde_annee.motif(titre, duree)
        if motif:
            self.ecarter(source, motif)
        return motif is not None

    def retenu(self, lrc: str | None, source: str) -> str | None:
        """Le LRC s'il peut être celui de la fiche, sinon None (et pourquoi, au journal)."""
        if not lrc:
            return lrc
        if lrc_dementi(self.paroles, lrc, self.track.duration):
            motif = "démenti par les paroles Genius"
        elif self.refuses and empreinte_lrc(lrc) in self.refuses:
            motif = "refusé à la main"
        else:
            motif = self.garde.motif(self.track, lrc) if self.garde is not None else None
        if motif:
            self.ecarter(source, motif)
            return None
        return lrc


@dataclass
class _Resolution:
    """Un morceau en cours de résolution : ce que les sources partagent."""

    track: object
    artist_name: str
    juge: _Juge
    out: SyncedLyricsOutcome
    now: datetime
    #: Celle de la fiche, ou à défaut celle que YTM déclare.
    duree: int | None

    def observer(self, champ: str, valeur, source: str) -> None:
        self.out.observations.append(Observation(champ, valeur, source, seen_at=self.now))

    def observer_lrc(self, lrc: str, source: str, duree_audio) -> None:
        """Le LRC BRUT de la source (re-vote inter-runs à la lecture, E7d) et la durée
        de l'audio sur lequel il est calé, lue au même moment : le témoin d'un LRC qui
        court au-delà de la durée de la fiche (`lrc_garde`, 2026-10-27)."""
        self.observer("lyrics_synced", lrc, source)
        if duree_audio:
            self.observer(CHAMP_DUREE_AUDIO, duree_audio, source)

    def retenir(self, lrc: str, source: str, confiance: int, kind: str, note: str) -> None:
        self.out.lyrics_synced = lrc
        self.out.lyrics_synced_source = source
        self.out.lyrics_synced_confidence = confiance
        self.out.synced_kind = kind
        logger.info(f"⏱ {self.track.title}: {source} (conf {confiance}) — {note}")


# ── YouTube Music ────────────────────────────────────────────────────────────
def _lire_ytm(r: _Resolution, ytm) -> dict | None:
    """La réponse de YTM : LRC, texte de secours, et la durée qu'il déclare."""
    track = r.track
    if ytm is None:
        return None
    try:
        res = ytm.get_lyrics(
            r.artist_name,
            track.title,
            exiger_titre=r.juge.sans_paroles(),
            video_ids=videos_connues(track),
            album=track.album,
        )
    except (AttributeError, TypeError) as e:
        # Le client YTM gère déjà son réseau (YTMusicError/requests) → ici on ne
        # couvre plus qu'un retour inattendu ; les autres sources continuent.
        logger.debug(f"YTM get_lyrics échec '{r.artist_name} - {track.title}': {e}")
        return None
    if res and res.get("video_id") in pistes_ytm_refusees(track):
        # Une piste YTM refusée à la main n'est pas le morceau : ni sa durée,
        # ni son LRC, ni son texte (2026-11-24).
        logger.info(f"⏭ {track.title}: piste YTM {res['video_id']} écartée — refusée")
        return None
    if res and res.get("duration"):
        # Lot 3 (2026-09-22) : YTM DÉCLARE sa durée — jamais écrite avant
        # (l'ordre la classait 2ᵉ, la base en comptait 0). Déclarée même si la
        # fiche en a une : `deezer` reste au-dessus, déclarer ne déplace pas
        # une meilleure source ; la colonne suit par `save_track` (lot 0).
        r.observer("duration", int(res["duration"]), "ytmusic")
        if not r.duree:
            r.duree = res["duration"]  # secours du match LRCLIB ± 2 s
    return res


def _lrc_ytm(r: _Resolution, res: dict | None, *, need_sync: bool) -> str | None:
    lrc = res.get("lyrics_synced") if res else None
    if not lrc:
        return None
    if need_sync:
        r.out.sources_repondues.add("ytmusic")
    if r.juge.annee_de_la_jumelle(res.get("title"), res.get("duree_audio"), "YTM"):
        return None
    return r.juge.retenu(lrc, "YTM")


def _texte_ytm(r: _Resolution, res: dict | None) -> None:
    """Fallback TEXTE — seulement si Genius n'a rien donné."""
    txt = res.get("lyrics") if res else None
    if not txt:
        return
    if empreinte_lrc(txt) in paroles_refusees(r.track):
        logger.info(f"⏭ {r.track.title}: paroles YTM écartées — refusées à la main")
        return
    r.out.text = txt
    r.out.text_source = res.get("source") or "YouTube Music"


# ── LRCLIB ───────────────────────────────────────────────────────────────────
def _lrc_lrclib(r: _Resolution, lrclib) -> tuple[str | None, float | None]:
    """(LRC, durée de son audio) : match sur la durée ±2 s."""
    track = r.track
    if lrclib is None:
        return None, None
    try:
        res = lrclib.get_synced(
            track.title,
            r.artist_name,
            album_name=getattr(track, "album", None),
            duration=r.duree,
        )
        if not res:
            return None, None
        if res.get("lyrics_synced"):
            r.out.sources_repondues.add("lrclib")
        titre = res.get("title")
        if titre and r.juge.sans_paroles() and not meme_socle(track.title, titre):
            # Sans paroles pour démentir, le titre est la seule garde : la
            # recherche LRCLIB rapproche par mots CONTENUS (« Fin » ←
            # « Histoire sans fin », CORRECTIFS 1.6) — même règle que YTM.
            r.juge.ecarter(
                "LRCLIB", f"titre « {titre} » d'un autre morceau, et aucune parole pour juger"
            )
            return None, None
        if r.juge.annee_de_la_jumelle(titre, res.get("duration"), "LRCLIB"):
            return None, None
        return r.juge.retenu(res.get("lyrics_synced"), "LRCLIB"), res.get("duration")
    except (AttributeError, TypeError, KeyError) as e:
        # LRCLIBAPI gère déjà son réseau → accès inattendu seul ; on continue.
        logger.debug(f"LRCLIB échec '{r.artist_name} - {track.title}': {e}")
        return None, None


def _croiser(
    r: _Resolution,
    lrclib_lrc,
    lrclib_duree,
    ytm_lrc,
    ytm_duree,
    deezer=None,
    fournisseur: str | None = None,
) -> bool:
    """LRCLIB et YTM : chacun s'observe, puis l'un des deux l'emporte. Vrai si oui. Leurs
    minutages se contredisent : Deezer, lu par l'ID, les départage (2026-12-26)."""
    for lrc, source, duree_audio in (
        (lrclib_lrc, "lrclib", lrclib_duree),
        (ytm_lrc, "ytmusic", ytm_duree),
    ):
        if lrc:
            connue = isinstance(duree_audio, int | float) and duree_audio > 0
            r.observer_lrc(lrc, source, round(duree_audio) if connue else None)
    if ytm_lrc and fournisseur:
        r.observer(CHAMP_FOURNISSEUR, fournisseur, "ytmusic")
    temoin = None
    if lrclib_lrc and ytm_lrc and meme_minutage(lrclib_lrc, ytm_lrc) is False:
        temoin = _lire_deezer(r, deezer)
    audios = {"lrclib": lrclib_duree, "ytmusic": ytm_duree}
    verdict = compare_synced(
        lrclib_lrc,
        ytm_lrc,
        r.duree,
        deezer_lrc=temoin,
        audios=audios,
        fournisseurs={"ytmusic": fournisseur},
    )
    if not verdict:
        return False
    r.retenir(
        verdict["lrc"],
        verdict["source"],
        verdict["confidence"],
        {"LRCLIB": "lrclib", "Deezer": "deezer"}.get(verdict["source"], "ytm"),
        verdict["note"],
    )
    r.out.synced_is_cross = verdict["confidence"] >= 2
    return True


# ── Deezer, Musixmatch : LRCLIB et YTM vides ─────────────────────────────────
def _lire_deezer(r: _Resolution, deezer) -> str | None:
    """Le LRC de Deezer pour l'ID de la fiche, observé. Aucune garde de titre : l'ID désigne
    l'enregistrement, il n'y a pas eu de recherche."""
    track = r.track
    if deezer is None or not track.deezer_id:
        return None
    res = deezer.get_synced_par_id(track.deezer_id, f"{r.artist_name} — {track.title}")
    if not res or not res.get("lyrics_synced"):
        return None
    r.out.sources_repondues.add("deezer_paroles")
    lrc = r.juge.retenu(res["lyrics_synced"], "Deezer")
    if lrc:
        duree = int(res["duration"]) if res.get("duration") else None
        r.observer_lrc(lrc, "deezer_paroles", duree)
    return lrc or None


def _essayer_deezer(r: _Resolution, deezer) -> bool:
    """LRCLIB et YTM n'ont rien : le LRC de Deezer."""
    lrc = _lire_deezer(r, deezer)
    if not lrc:
        return False
    r.retenir(lrc, "Deezer", 1, "deezer", "source unique (lu par ID)")
    return True


def _essayer_musixmatch(r: _Resolution, mxm) -> bool:
    """Dernier recours."""
    track = r.track
    if mxm is None:
        return False
    try:
        res = mxm.get_synced_as_source3(track.title, r.artist_name, duration=r.duree)
    except (AttributeError, TypeError, KeyError) as e:
        # Musixmatch renvoie None sur toute erreur (garde-fou #4) → ici on
        # ne couvre plus qu'un retour inattendu ; dernier recours, non bloquant.
        logger.debug(f"Musixmatch échec '{r.artist_name} - {track.title}': {e}")
        return False
    if not res:
        return False
    if res.get("lrc"):
        r.out.sources_repondues.add("musixmatch")
    if r.juge.annee_de_la_jumelle(res.get("title"), res.get("duree_piste"), "Musixmatch"):
        return False
    if not r.juge.retenu(res["lrc"], "Musixmatch"):
        return False
    r.observer("lyrics_synced", res["lrc"], "musixmatch")
    r.retenir(res["lrc"], res["source"], res["confidence"], "musixmatch", res["note"])
    return True


def resolve_track_synced_lyrics(
    track,
    artist_name: str,
    *,
    lrclib=None,
    ytm=None,
    deezer=None,
    mxm=None,
    need_sync: bool,
    need_text: bool,
    sync_ytm: bool,
    now: datetime | None = None,
    garde=None,
) -> SyncedLyricsOutcome:
    """Résout timestamps (LRCLIB/YTM/Musixmatch) + fallback TEXTE (YTM) d'un morceau.

    AUCUN effet de bord sur `track` : renvoie un `SyncedLyricsOutcome`. Les clients
    absents (None) sont ignorés. `need_sync`/`need_text` (calculés par l'appelant :
    déjà présent / forcé) gouvernent respectivement la passe timestamps et la passe
    texte ; `sync_ytm` autorise le LRC YTM comme source 2 (le client YTM peut exister
    pour le seul fallback texte).

    `garde` (`lrc_garde.GardeLrc`, construite par l'appelant sur la discographie)
    refuse un LRC qui appartient à une AUTRE fiche de l'artiste — ce que les
    paroles de la fiche seule ne peuvent pas dire quand elle n'en a pas.
    """
    out = SyncedLyricsOutcome()
    if sans_lrc(track):
        # Instrumental (titre ou constat) : ni LRC ni texte à chercher
        # (décision utilisateur 2026-10-09 — la page Genius d'un instrumental
        # recopie souvent les paroles de l'original, que la synchro « confirmait »).
        return out
    r = _Resolution(
        track, artist_name, _Juge(track, garde), out, now or datetime.now(), track.duration
    )
    ytm_res = _lire_ytm(r, ytm)
    ytm_lrc = _lrc_ytm(r, ytm_res, need_sync=need_sync) if sync_ytm else None
    if need_sync:
        lrclib_lrc, lrclib_duree = _lrc_lrclib(r, lrclib)
        ytm_duree = ytm_res.get("duree_audio") if ytm_res else None
        fournisseur = fournisseur_du_lrc(ytm_res.get("source")) if ytm_res else None
        trouve = _croiser(r, lrclib_lrc, lrclib_duree, ytm_lrc, ytm_duree, deezer, fournisseur)
        trouve = trouve or _essayer_deezer(r, deezer)
        if not trouve:
            _essayer_musixmatch(r, mxm)
    if need_text and track.lyrics.a_chercher():
        _texte_ytm(r, ytm_res)
    return out
