"""Crédits lus dans la fiche `GET /songs/{id}` de l'API Genius — PROVISOIRES.

L'import appelle déjà cette fiche (prefill album/media, vérification des rôles
secondaires, feats à l'enrichissement) : ses crédits sont donc GRATUITS. Mesuré
le 2026-09-26 sur 20 morceaux : elle rend 96 % des crédits du scrape — il lui
manque les contributeurs sans page Genius (lieux « Recorded At », ingénieurs).

D'où leur statut : une source DISTINCTE (`genius_api`), qui renseigne la fiche
en attendant le scrape mais n'en dispense jamais. Le statut « crédits
incomplets » n'est pas stocké, il se DÉDUIT (`sont_provisoires`) :
`est_manquant(CREDITS_GENIUS)` ne regarde que la source `genius`, un morceau
aux seuls crédits API reste donc « à scraper ».

Une seule règle de coexistence, PAR (personne, rôle), appliquée partout où des
crédits se rencontrent (fiche, `save_track`, lignes sœurs, fusion) : un crédit
`genius_api` s'efface quand la page crédite la MÊME personne au MÊME rôle
(`sans_provisoires_couverts`, `purger_provisoires_couverts`) — le garder à côté
doublerait les comptes. Ce que la page ne montre pas RESTE, en 🎫 : décision
utilisateur du 2026-09-26, sur un cas réel (Kid Cudi « Programmer » sur
« Unfuckwittable », que seule l'API donne alors que la page le crédite à cinq
autres rôles — une règle « par personne » l'aurait jeté). Le scrape COMPARE
(`comparer`) : ce que l'API donne seule est signalé, c'est aussi le signal de
santé du parseur de la page.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from src.models.track import Credit, CreditRole
from src.utils.credit_normalize import cle_de_doublon, role_et_libelle
from src.utils.credit_roles import LIBELLES_HORS_CREDITS, map_role, valeur_vide
from src.utils.title_matching import meme_personne, normalize_name

SOURCE_API = "genius_api"
SOURCE_SCRAPE = "genius"

#: Champs de la fiche qui listent des artistes, avec le libellé que la PAGE
#: affiche pour eux — traduits par la même table que le scrape.
_CHAMPS = (
    ("producer_artists", "Producer"),
    ("writer_artists", "Writer"),
    ("featured_artists", "Featuring"),
)


def _credit(nom: str, libelle: str, genius_artist_id: int | None = None) -> Credit:
    role = map_role(libelle)
    return Credit(
        name=nom,
        role=role,
        # Même convention que le scrape : le libellé brut n'est gardé que pour
        # un `Other`, sans quoi rien ne permettrait de le reclasser plus tard.
        role_detail=libelle if role == CreditRole.OTHER else None,
        source=SOURCE_API,
        genius_artist_id=genius_artist_id,
    )


def _id_genius(art: dict) -> int | None:
    """L'ID Genius d'un artiste de la réponse (e74), None s'il n'en a pas."""
    try:
        return int(art["id"]) if art.get("id") else None
    except (TypeError, ValueError):
        return None


def personnes_du_detail(song: dict) -> list[tuple[str, str, int | None]]:
    """`[(nom, libellé de la page, ID Genius)]` des personnes que la réponse
    `GET /songs/{id}` crédite, dans l'ordre de la page (producteurs, auteurs,
    invités, puis les autres rôles). Lu aussi par le rattrapage hors ligne
    `scripts/poser_ids_genius_credits.py`."""
    bruts: list[tuple[str, str, int | None]] = []
    for champ, libelle in _CHAMPS:
        for art in song.get(champ) or []:
            if isinstance(art, dict):
                bruts.append((art.get("name") or "", libelle, _id_genius(art)))
    for perf in song.get("custom_performances") or []:
        if not isinstance(perf, dict):
            continue
        libelle = (perf.get("label") or "").strip()
        if not libelle or libelle.lower() in LIBELLES_HORS_CREDITS:
            continue
        for art in perf.get("artists") or []:
            if isinstance(art, dict):
                bruts.append((art.get("name") or "", libelle, _id_genius(art)))
    return bruts


def credits_du_detail(song: dict) -> list[Credit]:
    """Les crédits d'une réponse `GET /songs/{id}` (clé `song`), dédoublonnés
    par (nom, rôle et libellé) comme ceux du scrape, chacun avec l'ID Genius de la
    personne (e74)."""
    vus: set[tuple[str, str]] = set()
    credits = []
    for nom, libelle, gid in personnes_du_detail(song):
        nom = nom.strip()
        if len(nom) < 2 or valeur_vide(nom):
            continue
        c = _credit(nom, libelle, gid)
        cle = (nom.lower(), role_et_libelle(c))
        if cle not in vus:
            vus.add(cle)
            credits.append(c)
    return credits


def a_des_credits_scrapes(credits) -> bool:
    return any(c.source == SOURCE_SCRAPE for c in credits)


def sont_provisoires(credits) -> bool:
    """Crédits « incomplets » : l'API a parlé, le scrape pas encore."""
    return any(c.source == SOURCE_API for c in credits) and not a_des_credits_scrapes(credits)


def cle_credit(c) -> tuple[str, str]:
    """(personne, rôle) — la clé de la règle de coexistence et de `comparer`."""
    return normalize_name(c.name), c.role.value


def sans_provisoires_couverts(credits: list) -> list:
    """Les crédits sans les `genius_api` que la page confirme (même personne,
    même rôle) : ceux-là sont remplacés par le crédit scrapé, qui reçoit les
    AUTRES sources qui les confirmaient (`Credit.confirmations`)."""
    scrapes = {cle_credit(c): c for c in credits if c.source == SOURCE_SCRAPE}
    if not scrapes:
        return list(credits)
    out = []
    for c in credits:
        cle = cle_credit(c)
        if c.source == SOURCE_API and cle in scrapes:
            transmettre_confirmations(c, scrapes[cle])
            continue
        out.append(c)
    return out


def transmettre_confirmations(remplace, remplacant) -> None:
    """Le crédit qui en REMPLACE un autre (scrape contre provisoire ou héritage)
    garde les sources tierces qui confirmaient le remplacé — sans la source
    remplacée elle-même ni un héritage."""
    from src.utils.version_heritage import est_herite

    tierces = frozenset(
        s for s in remplace.confirmations if s != SOURCE_API and not est_herite(s)
    ) - {remplacant.source}
    for s in tierces - remplacant.confirmations:
        if remplace.nom_selon(s) != remplacant.name:
            remplacant.graphies = {**remplacant.graphies, s: remplace.nom_selon(s)}
    if tierces - remplacant.confirmations:
        remplacant.confirmations = remplacant.confirmations | tierces


def est_credite(credits: list[Credit], nom: str, role: str, genius_id: int | None) -> bool:
    """PUR. La réponse (`credits_du_detail`) crédite-t-elle cette personne à ce rôle ?
    Par son ID Genius, sinon par son nom (graphies décidées comprises)."""
    cle = cle_de_doublon(nom, role)
    return any(
        x.role.value == role
        and (
            (genius_id and genius_id == x.genius_artist_id)
            or meme_personne(x.name, nom)
            or cle_de_doublon(x.name, role) == cle
        )
        for x in credits
    )


def sans_voix_perimee(credits: list, song: dict) -> list:
    """Les crédits sans la voix de l'API que sa dernière réponse ne donne plus : elle ne
    confirme plus rien, et un crédit qu'elle portait seule part. Sans quoi un producteur
    ôté par Genius restait après la relecture de la page (141 crédits, 2026-12-29)."""
    from src.utils.credit_sources import retirer_source

    frais = credits_du_detail(song)
    if not frais:
        return list(credits)
    out = []
    for c in credits:
        perimee = SOURCE_API in c.sources and not est_credite(
            frais, c.name, c.role.value, c.genius_artist_id
        )
        out += retirer_source([c], SOURCE_API) if perimee else [c]
    return out


def poser(track, song: dict) -> bool:
    """Pose sur la fiche les crédits de la réponse détail, s'ils sont utiles.

    Une fiche déjà scrapée n'en reçoit aucun, elle perd seulement la voix périmée de
    l'API (`sans_voix_perimee`) ; sinon les `genius_api` précédents cèdent la place aux
    frais — une réponse plus récente de la même source. Rend True si la fiche change."""
    if a_des_credits_scrapes(track.credits):
        avant = [(c.name, c.source, c.confirmations) for c in track.credits]
        track.credits = sans_voix_perimee(track.credits, song)
        change = avant != [(c.name, c.source, c.confirmations) for c in track.credits]
        track._credits_api_frais = track._credits_api_frais or change
        return change
    frais = credits_du_detail(song)
    if not frais:
        return False
    avant = {
        (c.name, c.role, c.role_detail, c.genius_artist_id)
        for c in track.credits
        if c.source == SOURCE_API
    }
    if avant == {(c.name, c.role, c.role_detail, c.genius_artist_id) for c in frais}:
        return False
    from src.utils.credit_sources import retirer_source

    # La réponse plus récente REMPLACE l'ancienne : l'API se retire des
    # crédits (un crédit 🎫 qu'une autre source confirme reste, porté par elle).
    track.credits = retirer_source(track.credits, SOURCE_API)
    for c in frais:
        track.add_credit(c)
    return True


def unir(existants: list, entrants: list) -> list:
    """Union de deux jeux de crédits (clé de la table : nom, rôle, détail),
    puis la règle de coexistence. Sert quand une fiche NEUVE, venue de l'API,
    rejoint une fiche en base : prendre l'une OU l'autre perdrait soit les
    crédits scrapés (`save_track` réécrit la table depuis l'objet), soit les
    frais. Des provisoires ENTRANTS remplacent les provisoires existants
    (réponse plus récente de la même source), comme dans `poser`."""
    from src.utils.credit_sources import retirer_source

    if any(c.source == SOURCE_API for c in entrants):
        existants = retirer_source(list(existants), SOURCE_API)
    out = list(existants)
    par_cle = {(c.name, c.role, c.role_detail): c for c in out}
    for c in entrants:
        cle = (c.name, c.role, c.role_detail)
        if cle not in par_cle:
            par_cle[cle] = c
            out.append(c)
        else:
            # Le même crédit : sa source est GARDÉE en confirmation.
            par_cle[cle].confirmer_par(c)
    return sans_provisoires_couverts(out)


@dataclass
class EcartsApi:
    """Ce que le scrape dit de différent de l'API sur un même morceau.

    `scrape_seuls` est NORMAL (lieux, contributeurs sans page) : compté, pas
    signalé. Les deux autres sont des crédits que seule l'API donne — GARDÉS
    (🎫) et signalés : une personne absente de la page, ou un rôle de plus pour
    une personne qu'elle cite. En nombre, ils diraient que le parseur de la
    page perd des lignes."""

    api_seuls: list[str] = field(default_factory=list)
    roles_divergents: list[str] = field(default_factory=list)
    scrape_seuls: int = 0

    @property
    def signale(self) -> bool:
        return bool(self.api_seuls or self.roles_divergents)


def comparer(api: list, scrape: list) -> EcartsApi:
    """Compare les crédits API d'un morceau à ceux que le scrape vient de lire."""

    def cles(credits):
        return {cle_credit(c) for c in credits}

    ka, ks = cles(api), cles(scrape)
    roles_scrape: dict[str, set[str]] = {}
    for n, r in ks:
        roles_scrape.setdefault(n, set()).add(r)
    ecarts = EcartsApi(scrape_seuls=len(ks - ka))
    for n, r in sorted(ka - ks):
        if n in roles_scrape:
            ecarts.roles_divergents.append(
                f"{n} : API {r} / scrape {', '.join(sorted(roles_scrape[n]))}"
            )
        else:
            ecarts.api_seuls.append(f"{n} ({r})")
    return ecarts


def purger_provisoires_couverts(conn, track_ids) -> int:
    """Côté base, pour des lignes d'un même enregistrement (sœurs, fusion) :
    retire de TOUTES les `genius_api` que le scrape de L'UNE d'elles confirme
    (même personne, même rôle — la clé passe par `normalize_name`, comme côté
    objet, d'où le calcul en Python). À appeler AVANT toute union, sans quoi un
    provisoire bloquerait la copie du crédit scrapé identique (la clé d'union
    ignore la source) puis survivrait à côté de lui."""
    from sqlalchemy import bindparam, text

    ids = list(track_ids)
    if not ids:
        return 0
    from src.utils.credit_sources import ecrire, lire

    lignes = conn.execute(
        text(
            "SELECT id, name, role, source, confirme_par, track_id FROM credits "
            "WHERE source IN (:api, :scrape) AND track_id IN :ids"
        ).bindparams(bindparam("ids", expanding=True)),
        {"api": SOURCE_API, "scrape": SOURCE_SCRAPE, "ids": ids},
    ).all()
    scrapes = {(normalize_name(n), r) for _i, n, r, s, _c, _t in lignes if s == SOURCE_SCRAPE}
    a_retirer = [
        i for i, n, r, s, _c, _t in lignes if s == SOURCE_API and (normalize_name(n), r) in scrapes
    ]
    if not a_retirer:
        return 0
    # Les sources tierces qui confirmaient un provisoire retiré passent au
    # crédit scrapé de la même ligne (même personne, même rôle).
    tierces: dict[tuple, set] = {}
    for _i, n, r, s, c, t in lignes:
        if s == SOURCE_API and (normalize_name(n), r) in scrapes:
            autres = lire(c) - {SOURCE_API, SOURCE_SCRAPE}
            if autres:
                tierces.setdefault((t, normalize_name(n), r), set()).update(autres)
    for i, n, r, s, c, t in lignes:
        venues = tierces.get((t, normalize_name(n), r))
        if s == SOURCE_SCRAPE and venues and not venues <= lire(c):
            conn.execute(
                text("UPDATE credits SET confirme_par = :c WHERE id = :i"),
                {"c": ecrire(lire(c) | venues, s), "i": i},
            )
    return conn.execute(
        text("DELETE FROM credits WHERE id IN :ids").bindparams(bindparam("ids", expanding=True)),
        {"ids": a_retirer},
    ).rowcount
