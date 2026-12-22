"""Une source MUETTE : appelée bien des fois dans une étape, jamais une réponse.

Du 2026-12-08 au 2026-12-15, la recherche d'ID Spotify a échoué sur tous les
morceaux (liens à locale refusés par notre lecteur) et les runs sont restés
« ok » : chaque morceau était bien noté en échec, personne ne regardait le total.

Deux niveaux, jamais deux fois la même panne :

  · la SOURCE entière : aucune réponse, toutes voies réunies ;
  · une VOIE (`observe(..., voie=…)`) d'une source qui répond par ailleurs : la
    recherche d'ID et les pages `/embed/` partagent la clé `spotify_embed`, et
    les pages, qui répondaient, auraient caché la recherche.

Une voie absente de `VOIES_EPROUVEES` est À L'ESSAI : elle se dit au journal, sans
rendre l'étape incomplète — le suivi quotidien ne garde pas les voies, rien ne
permettait de les simuler (2026-12-15). Module PUR.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass

from src.observability.issues import BENIGN, FAILURES, IssueKind

#: Échecs, sans une seule réponse, à partir desquels une source est dite muette.
#: Simulé le 2026-12-15 sur 2 820 étapes du suivi quotidien : 18 cas au seuil 10,
#: de vraies pannes ; 41 au seuil 5, où quelques pages lentes suffisent.
APPELS_MIN = 10

#: Voies dont le silence rend l'étape incomplète même quand la source répond
#: ailleurs. Une voie y entre après avoir été lue sur un lot entier.
#: 2026-12-22 : dix voies ajoutées, sans aucune alerte dans les 29 lots du 15 au
#: 22/12 alors que le brut montre au moins 400 réponses de chacune. Restent à
#: l'essai les voies trop peu appelées pour atteindre `APPELS_MIN` dans une étape,
#: et celles qui ont un REPLI (`spotify_pathfinder`, dont les pages prennent la
#: suite) : leur silence ne perd rien.
VOIES_EPROUVEES: frozenset[tuple[str, str]] = frozenset(
    {
        ("spotify_embed", "recherche d'ID"),
        ("deezer", "recherche d'album"),
        ("deezer", "album"),
        ("deezer", "piste"),
        ("deezer", "recherche de titre"),
        ("deezer", "pistes d'un album"),
        ("deezer", "disques d'un artiste"),
        ("discogs", "recherche de titre"),
        ("discogs", "disque"),
        ("genius_api", "détail d'une page"),
        ("musicbrainz", "code-barres"),
    }
)


@dataclass(frozen=True)
class SourceMuette:
    source_key: str
    #: Vide quand la panne couvre plusieurs voies.
    voie: str
    #: Nature des échecs → nombre, du plus fréquent au plus rare.
    echecs: tuple[tuple[IssueKind, int], ...]
    a_l_essai: bool = False

    @property
    def n(self) -> int:
        return sum(n for _, n in self.echecs)

    def libelle(self, nom_source: str) -> str:
        nom = f"{nom_source}, {self.voie}" if self.voie else nom_source
        natures = ", ".join(f"{issue} ×{n}" for issue, n in self.echecs)
        return f"{nom} — {self.n} appels, aucune réponse ({natures})"


def _echecs(compte: Counter[IssueKind], minimum: int) -> tuple[tuple[IssueKind, int], ...]:
    """Les échecs d'un compte muet ; vide s'il a une réponse ou trop peu d'échecs.
    Un appel évité (`skipped`) ou sans signal (`indeterminate`) n'est ni l'un ni
    l'autre."""
    if any(compte[k] for k in BENIGN):
        return ()
    echecs = tuple((k, n) for k, n in compte.most_common() if k in FAILURES and n)
    return echecs if sum(n for _, n in echecs) >= minimum else ()


def sources_muettes(
    comptes: Mapping[tuple[str, str], Counter[IssueKind]], minimum: int = APPELS_MIN
) -> list[SourceMuette]:
    """Les sources, puis les voies, sans AUCUNE réponse (donnée ou absence) et à
    `minimum` échecs au moins. Une source muette tait ses voies."""
    par_source: dict[str, dict[str, Counter[IssueKind]]] = {}
    for (source, voie), compte in comptes.items():
        par_source.setdefault(source, {})[voie] = compte
    muettes = []
    for source, voies in sorted(par_source.items()):
        if echecs := _echecs(sum(voies.values(), Counter()), minimum):
            fautives = [v for v, c in voies.items() if any(c[k] for k in FAILURES)]
            muettes.append(SourceMuette(source, fautives[0] if len(fautives) == 1 else "", echecs))
            continue
        for voie, compte in sorted(voies.items()):
            # Sans nom, ce sont les appels hors observation : aucun usage à accuser.
            if voie and (echecs := _echecs(compte, minimum)):
                essai = (source, voie) not in VOIES_EPROUVEES
                muettes.append(SourceMuette(source, voie, echecs, a_l_essai=essai))
    return muettes
