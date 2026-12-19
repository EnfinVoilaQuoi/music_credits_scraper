"""Client MusicBrainz — appartenance à un GROUPE (lot 3).

Doc de référence : `../therapie_studio/notes/scraper/api/musicbrainz-api.md`.

Rôle : **source 1** de « qui compose quelle formation ». Genius ne l'expose pas ;
MusicBrainz la modélise explicitement, avec des dates. Discogs confirme.

Trois décisions, toutes MESURÉES sur l'API réelle le 2026-09-07 — ce module ne
serait pas le même sans ces mesures :

1. **Le User-Agent n'est pas une politesse, c'est le contrat.** Sans UA
   identifiable, MusicBrainz rend `503`. Le même appel avec l'UA ci-dessous rend
   `200`. Une panne d'en-tête se lit donc comme une panne réseau.

2. **Le rapprochement de noms se fait par égalité EXACTE du nom normalisé**, et
   surtout PAS par `names_match_as_words`. Le prédicat par mots entiers est le
   bon outil ailleurs (il sauve « Jul » face à « Jul & SCH »), mais ici son
   relâchement est fatal : sur la requête « Swing », il accepte 17 candidats
   étrangers — *Swing Out Sister*, *Diablo Swing Orchestra*, *Dutch Swing
   College Band*. Un mauvais MBID rend ensuite des relations parfaitement
   formées vers le mauvais artiste, ce qui est la pire forme d'erreur : elle a
   l'air d'une donnée.

3. **Le `score` de MusicBrainz ne départage RIEN.** C'est une pertinence Lucene.
   Sur « Swing », il classe premier un duo de Hong Kong (90) et dixième le
   rappeur belge que nous cherchons (85). Les homonymes exacts sont donc
   départagés par **recouvrement d'albums avec notre base** — le mécanisme déjà
   éprouvé sur les canaux YTMusic (`_pick_best_candidate`), avec la même exigence
   de **pluralité nette** et le même refus de conclure en cas d'égalité.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any

import requests

from src.observability import source_usage
from src.observability.issues import IssueKind, SansReponse
from src.persistence import brut as magasin_brut
from src.utils.codes_barres import cle_upc
from src.utils.logger import get_logger
from src.utils.title_matching import normalize_name, normalize_title

logger = get_logger(__name__)

#: Clé de `source_health.SOURCES` sous laquelle cet usage est compté.
_SOURCE = "musicbrainz"

_BASE_URL = "https://musicbrainz.org/ws/2"

#: Format imposé : `Nom/version ( contact )`. Sans lui, 503 (mesuré).
_USER_AGENT = "MusicCreditsScraper/1.0 ( https://github.com/EnfinVoilaQuoi/music_credits_scraper )"

#: 1 requête/seconde et par IP. Au-delà, MusicBrainz refuse SEC (503) — il ne
#: sert donc à rien d'aller plus vite, on se ferait juste jeter.
_INTERVALLE_MIN_S = 1.1

#: Le 503 n'est PAS que de cadence (mesuré le 2026-09-15) : à 1,1 s d'intervalle,
#: **3 lookups sur 6** rendaient « The MusicBrainz web server is currently busy »
#: avec `Retry-After: 0` — le serveur est SATURÉ et demande de réessayer tout de
#: suite. Sans réessai, un lookup sur deux échouait et `resoudre_artiste` rendait
#: `None` : la GUI annonçait « ambiguïté » là où c'était un aléa de transport.
#: Attentes croissantes entre deux essais sur 503 (secondes). Quatre essais à la
#: cadence (~5 s en tout) abandonnaient sur la moindre saturation passagère : le
#: 2026-12-01, 3 identités sur 11 (Django, BEN plg, Sadek) incomplètes pour un
#: 503 levé en 5 s, les 8 autres passées dans la même heure. ~2 min en tout.
_ATTENTES_503 = (2.0, 5.0, 15.0, 30.0, 60.0)
_TENTATIVES = len(_ATTENTES_503) + 1

#: Le serveur ferme parfois la connexion sans répondre (`RemoteDisconnected`) ou
#: dépasse le délai : un aléa de transport, comme le 503. Sans réessai, une seule
#: coupure rendait l'identité incomplète (27 runs de lot, dont Future, Josman et
#: Logic les 15 et 16/12/2026). Moins d'essais que le 503 : une vraie panne de
#: réseau ne doit pas retenir chaque appel deux minutes.
_ATTENTES_COUPURE = (2.0, 10.0)

#: Erreurs passagères du serveur, réessayées comme une coupure (500 reçu pendant le
#: cycle de Fababy, 2026-12-17). Le 503 a ses propres essais.
_ERREURS_PASSAGERES = frozenset({500, 502, 504})


class MusicBrainzSature(SansReponse, RuntimeError):
    """503 persistant après `_TENTATIVES` essais : la source parle, mais pas à nous.

    Levée (jamais avalée en `[]`/`None`) pour qu'un appelant ne confonde pas
    « pas de réponse » avec « pas de résultat ». `SansReponse` porte le verdict
    `throttled` jusqu'au classifieur : l'ancien `obs.fail(THROTTLED)` suivi d'un
    `raise` était écrasé par la classification de l'exception, rangée `crash`.
    """

    def __init__(self, detail: str) -> None:
        super().__init__(_SOURCE, IssueKind.THROTTLED, detail)


#: UUID du type de relation « member of band ». On s'appuie sur l'identifiant et
#: non sur le libellé `type` : le libellé est du texte d'interface, l'UUID est le
#: contrat.
MEMBRE_DE_GROUPE = "5be4c609-9afa-4ea0-910b-12ffb71e3821"


@dataclass(frozen=True)
class RelationGroupe:
    """Un lien d'appartenance vu par MusicBrainz, du point de vue de l'artiste interrogé."""

    kind: str  # 'member_of' (je suis membre de) | 'has_member' (a pour membre)
    nom: str  # nom de l'artiste à l'autre bout
    mbid: str
    type_cible: str | None = None  # 'Person' / 'Group'
    begin: str | None = None
    end: str | None = None
    ended: bool = False


@dataclass(frozen=True)
class AliasArtiste:
    """Un alias vu par MusicBrainz, avec son TYPE — c'est lui qui décide de l'usage.

    « Artist name » = un vrai nom de scène (Psmaker pour Isha) → proposable.
    « Legal name » (état civil), « Search hint » (faute de frappe courante) et
    les autres → gardés pour information, jamais utilisés en recherche : c'est
    là que naissent les faux positifs (décision utilisateur 2026-09-16).
    """

    nom: str
    type: str | None = None
    locale: str | None = None
    primary: bool = False
    begin: str | None = None
    end: str | None = None

    @property
    def proposable(self) -> bool:
        """Délègue à `formations.nature_alias` — UNE règle, plus de verdict
        double (import local : `src.utils` tire le pipeline d'enrichissement,
        qui importe ce module)."""
        from src.utils.formations import nature_alias

        return nature_alias(self.type, "musicbrainz") == "scene"


#: Le seul type d'alias MusicBrainz qui vaut proposition.
ALIAS_NOM_DE_SCENE = "Artist name"


@dataclass
class CandidatArtiste:
    """Un artiste MusicBrainz au nom exactement égal au nôtre, et son oracle."""

    mbid: str
    nom: str
    type: str | None = None
    pays: str | None = None
    desambiguation: str | None = None
    albums_communs: int = 0
    relations: list[RelationGroupe] = field(default_factory=list)
    aliases: list[AliasArtiste] = field(default_factory=list)
    #: Pages Discogs que la fiche MusicBrainz lie (relations d'URL, posées à
    #: la main par ses contributeurs) — identité Discogs, 2026-09-29.
    discogs_ids: list[int] = field(default_factory=list)
    #: Profils Spotify que la fiche MusicBrainz lie (`url-rels`, MÊME requête) :
    #: souvent plusieurs quand Spotify a dédoublé l'artiste — référence du
    #: garde des homonymes (`spotify_identity.ids_artiste_attendus`), 2026-10-14.
    spotify_ids: list[str] = field(default_factory=list)
    #: Preuves hors albums (`autres_preuves`) : ne servent qu'au candidat SEUL.
    preuves: list[str] = field(default_factory=list)


# ── Logique PURE (testable sans réseau) ──────────────────────────────────────


def candidats_exacts(nom_recherche: str, artistes: list[dict]) -> list[dict]:
    """Candidats dont le nom normalisé est EXACTEMENT le nôtre.

    Fonction pure. Volontairement plus stricte que `names_match_as_words` : cf.
    la décision 2 de l'en-tête de module — mesuré, l'inclusion par mots entiers
    laisse passer 17 artistes étrangers sur la seule requête « Swing ».

    L'égalité porte sur `normalize_name`, donc casse, accents et apostrophes sont
    déjà neutralisés : « Shurik'N » retrouve bien « Shurik’n ».

    Un alias de type « Artist name » vaut le nom (décision utilisateur
    2026-09-28) : MusicBrainz a renommé Kanye West « Ye », et l'égalité sur le
    seul nom le rendait introuvable. Seul ce type : un « Search hint » ou un
    « Legal name » ne désigne pas le nom d'artiste. Le départage par albums
    communs reste la preuve.
    """
    cible = normalize_name(nom_recherche)
    if not cible:
        return []

    def nomme(a: dict) -> bool:
        if a.get("name") and normalize_name(a["name"]) == cible:
            return True
        return any(
            x.get("type") == "Artist name" and normalize_name(x.get("name") or "") == cible
            for x in a.get("aliases") or []
        )

    return [a for a in artistes if nomme(a)]


def relations_membre(detail: dict) -> list[RelationGroupe]:
    """Relations « member of band » d'une réponse de lookup, sens résolu.

    Fonction pure. **La direction est relative à l'entité interrogée** — c'est le
    piège de cette API, et le confondre inverserait membre et groupe, donc la
    discographie qu'on réunit :

        interroger IAM (Group)        → direction=backward, artist=Akhenaton → has_member
        interroger Akhenaton (Person) → direction=forward,  artist=IAM       → member_of
    """
    liens = []
    for rel in detail.get("relations") or []:
        if rel.get("type-id") != MEMBRE_DE_GROUPE:
            continue
        cible = rel.get("artist") or {}
        if not cible.get("id") or not cible.get("name"):
            continue
        liens.append(
            RelationGroupe(
                kind="member_of" if rel.get("direction") == "forward" else "has_member",
                nom=cible["name"],
                mbid=cible["id"],
                type_cible=cible.get("type"),
                begin=rel.get("begin"),
                end=rel.get("end"),
                ended=bool(rel.get("ended")),
            )
        )
    return liens


def aliases_de(detail: dict) -> list[AliasArtiste]:
    """Alias d'une réponse de lookup (`inc=aliases`), TOUS types, dédoublonnés
    sur le nom normalisé (le premier vu gagne — un « Artist name » et un
    « Search hint » de même graphie ne font qu'une ligne). Fonction pure."""
    vus: set[str] = set()
    out: list[AliasArtiste] = []
    for brut in detail.get("aliases") or []:
        nom = str(brut.get("name") or "").strip()
        cle = normalize_name(nom)
        if not cle or cle in vus:
            continue
        vus.add(cle)
        out.append(
            AliasArtiste(
                nom=nom,
                type=brut.get("type") or None,
                locale=brut.get("locale") or None,
                primary=bool(brut.get("primary")),
                begin=brut.get("begin-date") or brut.get("begin") or None,
                end=brut.get("end-date") or brut.get("end") or None,
            )
        )
    return out


_DISCOGS_ARTISTE_RE = re.compile(r"discogs\.com/artist/(\d+)")


def discogs_ids_de(detail: dict) -> list[int]:
    """Les ids des pages d'artiste Discogs liées (`inc=url-rels`). Plusieurs
    pages sont courantes : Discogs découpe une personne par nom de scène.
    Fonction pure."""
    ids = set()
    for rel in detail.get("relations") or []:
        m = _DISCOGS_ARTISTE_RE.search(str((rel.get("url") or {}).get("resource") or ""))
        if m:
            ids.add(int(m.group(1)))
    return sorted(ids)


_SPOTIFY_ARTISTE_RE = re.compile(r"open\.spotify\.com/(?:intl-[a-z]+/)?artist/([A-Za-z0-9]{22})")


def spotify_ids_de(detail: dict) -> list[str]:
    """Les IDs des profils d'artiste Spotify liés (`inc=url-rels`), triés.
    Fonction pure."""
    ids = set()
    for rel in detail.get("relations") or []:
        m = _SPOTIFY_ARTISTE_RE.search(str((rel.get("url") or {}).get("resource") or ""))
        if m:
            ids.add(m.group(1))
    return sorted(ids)


#: Les albums de plateforme qu'une parution MusicBrainz lie (`inc=url-rels`).
#: Mesuré le 2026-10-14 : la page d'une parution lie souvent Spotify, Deezer et
#: Apple pour CETTE édition — sans aucun rapprochement de titre.
_ALBUMS_LIES_RE: dict[str, re.Pattern] = {
    "spotify": re.compile(r"open\.spotify\.com/(?:intl-[a-z]+/)?album/([A-Za-z0-9]{22})"),
    "deezer": re.compile(r"deezer\.com/(?:[a-z]{2}/)?album/(\d+)"),
    "apple_music": re.compile(r"apple\.com/[^?#]*?album/(?:[^/?#]+/)?(?:id)?(\d+)"),
}


def est_live(parution: dict) -> bool:
    """PUR. Le release-group de la parution (résultat de recherche) porte le
    type secondaire « Live » — la source fiable d'un album live (e64) : le
    titre Deezer de *Le tour de la question* (MC Solaar) n'en dit rien."""
    types = (parution.get("release-group") or {}).get("secondary-types") or []
    return "Live" in types


def albums_lies(detail: dict) -> dict[str, list[str]]:
    """`{plateforme: [ID d'album]}` des liens d'une parution, triés. Pure."""
    out: dict[str, set[str]] = {}
    for rel in detail.get("relations") or []:
        url = str((rel.get("url") or {}).get("resource") or "")
        for plateforme, motif in _ALBUMS_LIES_RE.items():
            m = motif.search(url)
            if m:
                out.setdefault(plateforme, set()).add(m.group(1))
    return {k: sorted(v) for k, v in sorted(out.items())}


def compter_albums_communs(detail: dict, nos_albums: set[str]) -> int:
    """Nb de release-groups du candidat dont le titre normalisé est dans notre base."""
    if not nos_albums:
        return 0
    titres = {
        normalize_title(rg["title"])
        for rg in (detail.get("release-groups") or [])
        if rg.get("title")
    }
    return len(titres & nos_albums)


def autres_preuves(
    detail: dict,
    *,
    nos_titres: set[str] = frozenset(),
    profils_spotify: set[str] = frozenset(),
    profils_discogs: set[int] = frozenset(),
) -> list[str]:
    """Ce qui, hors des albums, rattache le candidat à NOTRE artiste. Pure.

    - un SINGLE du candidat (release-group de type « Single ») au titre
      normalisé d'un de nos morceaux (Child Rebel Soldier, THE SCOTTS : aucun
      album, des singles) ;
    - un profil Spotify ou Discogs que la fiche lie et que la base tient déjà
      pour celui de l'artiste (`artists.spotify_id`, `artists.discogs_id` :
      jamais un profil venu de MusicBrainz lui-même). Karlit & Kabok : l'album
      s'écrit « eskalier » chez MusicBrainz, « escalier » chez nous.

    Mesuré le 2026-11-22 sur le brut (182 lectures, 107 artistes).
    """
    preuves = []
    for rg in detail.get("release-groups") or []:
        titre = rg.get("title")
        if rg.get("primary-type") == "Single" and titre and normalize_title(titre) in nos_titres:
            preuves.append(f"single:{titre}")
    preuves += [f"spotify:{s}" for s in spotify_ids_de(detail) if s in profils_spotify]
    preuves += [f"discogs:{d}" for d in discogs_ids_de(detail) if d in profils_discogs]
    return preuves


def departager(
    candidats: list[CandidatArtiste], *, a_comparer: bool = False
) -> CandidatArtiste | None:
    """Le bon artiste parmi des homonymes EXACTS, ou None si on ne peut pas conclure.

    Fonction pure. Même règle que le départage des canaux YTMusic : il faut un
    recouvrement non nul ET une **pluralité nette** (strictement devant le
    deuxième). Une égalité en tête n'est pas tranchée — l'ordre y serait
    arbitraire, et se tromper d'artiste ici produit des relations crédibles vers
    quelqu'un d'autre.

    Le cas à UN seul candidat n'est accepté sans preuve que si la base n'a
    rien à lui opposer (`a_comparer` faux : ni album ni morceau en base). Dès
    que la base a de quoi comparer, seul au nom exact ne prouve rien : il faut
    un album commun ou une autre preuve (`autres_preuves`). Swing (rap FR) a été
    relié ainsi à un duo de Hong Kong, profil Spotify, membres et alias compris
    (2026-11-22 ; modèle : l'oracle Deezer, The Graduates).
    """
    if not candidats:
        return None
    if len(candidats) == 1:
        seul = candidats[0]
        if a_comparer and seul.albums_communs == 0 and not seul.preuves:
            return None
        return seul
    classes = sorted(candidats, key=lambda c: -c.albums_communs)
    if classes[0].albums_communs == 0:
        return None
    if classes[0].albums_communs == classes[1].albums_communs:
        return None
    return classes[0]


def _retry_after(valeur: str | None, essai: int) -> float:
    """Délai avant l'essai suivant : `Retry-After` s'il est plus long que
    l'attente croissante de cet essai (`_ATTENTES_503`), jamais sous la cadence."""
    try:
        demande = float(valeur) if valeur is not None else 0.0
    except ValueError:
        demande = 0.0
    palier = _ATTENTES_503[min(essai, len(_ATTENTES_503)) - 1]
    return max(demande, palier, _INTERVALLE_MIN_S)


# ── Client ───────────────────────────────────────────────────────────────────


class MusicBrainzAPI:
    """Lecture seule sur `musicbrainz.org/ws/2` (aucune clé, UA obligatoire)."""

    def __init__(self, timeout: int = 15):
        self.timeout = timeout
        self.session = requests.Session()
        # Le brut (chantier E) : gardé, rejouable hors ligne.
        magasin_brut.garder_session(self.session, _SOURCE)
        self.session.headers.update({"User-Agent": _USER_AGENT})
        self._dernier_appel = 0.0

    def _attendre_son_tour(self) -> None:
        """Cadence 1 req/s. Aller plus vite ne rapporte rien : on récolterait des 503."""
        reste = _INTERVALLE_MIN_S - (time.monotonic() - self._dernier_appel)
        if reste > 0:
            time.sleep(reste)
        self._dernier_appel = time.monotonic()

    def _get(self, chemin: str, params: dict[str, Any]) -> dict:
        """GET JSON, réessayé sur 503 (serveur saturé — cf. `_TENTATIVES`) et sur
        une connexion coupée ou une erreur passagère du serveur
        (cf. `_ATTENTES_COUPURE`, `_ERREURS_PASSAGERES`).

        `Retry-After` est honoré mais jamais en dessous de la cadence : le site
        rend `0`, et repartir aussitôt ne ferait que redemander au même serveur
        saturé. Lève `MusicBrainzSature` quand les essais sont épuisés.
        """
        coupures = 0
        essai = 1
        while essai <= _TENTATIVES:
            self._attendre_son_tour()
            try:
                reponse = self.session.get(
                    f"{_BASE_URL}{chemin}", params={**params, "fmt": "json"}, timeout=self.timeout
                )
            except requests.RequestException as e:
                source_usage.note_failure(_SOURCE, e)
                # Hors ligne, « brut absent » est aussi une ConnectionError : définitive.
                passager = (
                    isinstance(e, requests.ConnectionError | requests.Timeout)
                    and not magasin_brut.rejeu_actif()
                )
                if passager and coupures < len(_ATTENTES_COUPURE):
                    logger.info(f"MusicBrainz : connexion coupée sur {chemin}, nouvel essai ({e})")
                    time.sleep(_ATTENTES_COUPURE[coupures])
                    coupures += 1
                    continue
                logger.warning(f"MusicBrainz injoignable ({chemin}): {e}")
                raise
            # Chaque aller-retour est une TENTATIVE : sans elles, un succès
            # (jamais déclaré avant le 2026-09-29) sortait en `indeterminate`.
            # Le 503 est un bridage, pas une panne (`classify_status` y lirait
            # `unreachable`).
            if reponse.status_code == 503:
                source_usage.record_attempt(_SOURCE, IssueKind.THROTTLED, status_code=503)
            else:
                source_usage.record_response(
                    f"{_BASE_URL}{chemin}",
                    reponse.status_code,
                    headers=reponse.headers,
                    source_key=_SOURCE,
                )
            if (
                reponse.status_code in _ERREURS_PASSAGERES
                and coupures < len(_ATTENTES_COUPURE)
                and not magasin_brut.rejeu_actif()
            ):
                logger.info(
                    f"MusicBrainz : erreur {reponse.status_code} sur {chemin}, nouvel essai"
                )
                time.sleep(_ATTENTES_COUPURE[coupures])
                coupures += 1
                continue
            if reponse.status_code != 503:
                reponse.raise_for_status()
                return reponse.json()
            # Throttling ou saturation, PAS une panne : la source parle et
            # demande de réessayer.
            logger.info(f"MusicBrainz : 503 sur {chemin} (essai {essai}/{_TENTATIVES})")
            if essai < _TENTATIVES:
                time.sleep(_retry_after(reponse.headers.get("Retry-After"), essai))
            essai += 1
        raise MusicBrainzSature(
            f"503 persistant sur {chemin} après {_TENTATIVES} essais (serveur saturé)"
        )

    def rechercher_artiste(self, nom: str, limite: int = 25) -> list[dict]:
        """Candidats bruts pour un nom. Le filtrage est l'affaire de l'appelant."""
        with source_usage.observe(
            _SOURCE, label=f"recherche {nom}", voie="recherche d'artiste", hors_morceau=True
        ) as obs:
            # `alias:` aussi : un artiste RENOMMÉ (Kanye West → « Ye ») ne sort
            # pas d'une recherche sur le seul nom. Une saturation REMONTE
            # (`throttled`, jamais `[]` qui se lirait « aucun artiste de ce nom »).
            data = self._get(
                "/artist/", {"query": f'artist:"{nom}" OR alias:"{nom}"', "limit": limite}
            )
            artistes = data.get("artists") or []
            if artistes:
                obs.ok()
            else:
                obs.absent()
            return artistes

    def details_artiste(self, mbid: str, inc: str = "artist-rels") -> dict:
        """Lookup d'un artiste. `inc` cumulable : `artist-rels+release-groups`.

        Lève `MusicBrainzSature` sur 503 persistant (jamais `None` : un lookup
        muet ferait disparaître un homonyme du départage, en silence).
        """
        with source_usage.observe(
            _SOURCE, label=f"lookup {mbid}", voie="artiste", hors_morceau=True
        ) as obs:
            details = self._get(f"/artist/{mbid}", {"inc": inc})
            obs.ok()
            return details

    def resoudre_artiste(
        self,
        nom: str,
        nos_albums: set[str],
        *,
        nos_titres: set[str] = frozenset(),
        profils_spotify: set[str] = frozenset(),
        profils_discogs: set[int] = frozenset(),
    ) -> CandidatArtiste | None:
        """Nom → l'artiste MusicBrainz correspondant, relations comprises.

        Enchaîne les trois décisions mesurées : nom EXACT, départage par
        recouvrement d'albums, refus de conclure en cas d'égalité. Rend `None`
        plutôt que de désigner un artiste au hasard — un mauvais MBID donnerait
        des relations parfaitement formées vers quelqu'un d'autre.

        Une requête pour la recherche, puis UNE par homonyme exact — les
        relations ET les albums sont demandés ensemble, donc le gagnant n'a pas
        besoin d'un appel de plus.

        `None` ne signifie QUE « nom inconnu » ou « homonymes indépartageables » :
        une panne de transport lève `MusicBrainzSature`. Avant le 2026-09-15 un
        lookup en 503 était sauté (`continue`), et un artiste unique dont le
        seul lookup échouait ressortait comme « ambigu » — Kid Cudi, un seul
        homonyme exact, l'était une fois sur deux.

        `nos_titres` (titres normalisés des morceaux) et les profils Spotify /
        Discogs que la base tient pour l'artiste ne servent qu'à prouver un
        candidat SEUL (`autres_preuves`) : depuis le 2026-11-22, il n'est plus
        retenu sans preuve quand la base a de quoi comparer.
        """
        exacts = candidats_exacts(nom, self.rechercher_artiste(nom))
        if not exacts:
            logger.info(f"MusicBrainz : aucun artiste nommé exactement « {nom} »")
            return None

        candidats = []
        for brut in exacts:
            # Les alias voyagent dans la MÊME requête : aucun appel de plus.
            detail = self.details_artiste(
                brut["id"], inc="artist-rels+url-rels+release-groups+aliases"
            )
            candidats.append(
                CandidatArtiste(
                    mbid=brut["id"],
                    nom=brut["name"],
                    type=brut.get("type"),
                    pays=brut.get("country"),
                    desambiguation=brut.get("disambiguation"),
                    albums_communs=compter_albums_communs(detail, nos_albums),
                    relations=relations_membre(detail),
                    aliases=aliases_de(detail),
                    discogs_ids=discogs_ids_de(detail),
                    spotify_ids=spotify_ids_de(detail),
                    preuves=autres_preuves(
                        detail,
                        nos_titres=nos_titres,
                        profils_spotify=profils_spotify,
                        profils_discogs=profils_discogs,
                    ),
                )
            )

        retenu = departager(candidats, a_comparer=bool(nos_albums or nos_titres))
        if retenu is None:
            logger.warning(
                f"MusicBrainz : {len(candidats)} homonyme(s) exact(s) pour « {nom} », "
                "aucun n'a d'album commun qui le détache — rien n'est retenu."
            )
            return None
        logger.info(
            f"MusicBrainz : « {nom} » → {retenu.mbid} "
            f"({retenu.desambiguation or retenu.type or '?'}), "
            f"{retenu.albums_communs} album(s) commun(s), "
            f"{len(retenu.preuves)} autre(s) preuve(s), {len(retenu.relations)} relation(s)"
        )
        return retenu

    def parutions_par_code_barres(self, upc: str, *, limite: int = 3) -> list[dict]:
        """Les parutions MusicBrainz de ce code-barres, avec les albums de
        plateforme qu'elles lient : `[{mbid, titre, barcode, albums, live}]` —
        `live` : le release-group porte le type secondaire « Live » (e64).

        Une recherche, puis un lookup `url-rels` par parution retenue. Le
        code-barres est cherché sous ses deux écritures (UPC-A / EAN-13) et
        vérifié par clé : la recherche Lucene rend aussi des voisins. `[]` =
        inconnu de MusicBrainz (le rap français y est moins couvert : mesuré le
        2026-10-14, ~4 UPC Deezer sur 10)."""
        cle = cle_upc(upc)
        if not cle:
            return []
        variantes = sorted({cle, cle.zfill(12), cle.zfill(13)})
        with source_usage.observe(
            _SOURCE, label=f"code-barres {upc}", voie="code-barres", hors_morceau=True
        ) as obs:
            data = self._get(
                "/release/",
                {"query": " OR ".join(f"barcode:{v}" for v in variantes), "limit": 10},
            )
            trouvees = [r for r in data.get("releases") or [] if cle_upc(r.get("barcode")) == cle]
            out = []
            for r in trouvees[:limite]:
                detail = self._get(f"/release/{r['id']}", {"inc": "url-rels"})
                out.append(
                    {
                        "mbid": r["id"],
                        "titre": r.get("title"),
                        "barcode": r.get("barcode"),
                        "albums": albums_lies(detail),
                        "live": est_live(r),
                    }
                )
            if out:
                obs.ok()
            else:
                obs.absent("code-barres inconnu")
            return out

    def artiste_par_lien(self, url: str) -> str | None:
        """Le MBID de l'artiste que MusicBrainz relie à cette adresse (profil
        Discogs ou Spotify donné à la main) ; None si aucun ou plusieurs. La
        preuve d'identité d'un artiste sans page Genius, jamais par son nom
        (Redbong : la recherche ne le sortait pas, son lien Discogs si)."""
        with source_usage.observe(
            _SOURCE, label=f"lien {url}", voie="artiste par lien", hors_morceau=True
        ) as obs:
            try:
                data = self._get("/url", {"resource": url, "inc": "artist-rels"})
            except requests.HTTPError as e:
                if e.response is not None and e.response.status_code == 404:
                    obs.absent("adresse inconnue de MusicBrainz", repondu=True)
                    return None
                raise
            ids = {
                (rel.get("artist") or {}).get("id")
                for rel in data.get("relations") or []
                if (rel.get("artist") or {}).get("id")
            }
            if len(ids) != 1:
                obs.absent(f"{len(ids)} artiste(s) lié(s)", repondu=True)
                return None
            obs.ok()
            return ids.pop()

    def parutions_de_l_artiste(self, mbid: str, *, pages_max: int = 20) -> list[dict]:
        """Les parutions (JSON brut) où l'artiste est crédité, pistes, ISRC et
        release-group compris, par pages de 25 (la limite d'un `browse` avec
        les enregistrements)."""
        out: list[dict] = []
        with source_usage.observe(
            _SOURCE, label=f"parutions {mbid}", voie="parutions d'artiste", hors_morceau=True
        ) as obs:
            for page in range(pages_max):
                data = self._get(
                    "/release",
                    {
                        "artist": mbid,
                        "inc": "recordings+isrcs+release-groups+artist-credits",
                        "limit": 25,
                        "offset": page * 25,
                    },
                )
                lot = data.get("releases") or []
                out.extend(lot)
                if not lot or len(out) >= int(data.get("release-count") or 0):
                    break
            obs.ok()
        return out

    def close(self) -> None:
        self.session.close()
