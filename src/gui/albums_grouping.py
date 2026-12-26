"""Regroupement et tri des albums — fonctions pures, sans widget.

Extraites d'`albums_view.py` le 2026-09-05 : elles étaient imbriquées dans une
méthode de widget alors qu'elles décident de l'ORDRE dans lequel la
discographie s'affiche. C'est de la logique, et elle se teste.

Le module vit sous `src/gui/` et non dans `src/utils/` : `src/utils/__init__`
importe `DataEnricher`, donc tout `from src.utils import …` tirerait le pipeline
d'enrichissement complet (même raison que le package `src/observability`).
"""

from datetime import datetime

from src.utils.dates import parse_flexible

#: Sections de fin de liste, reconnues à leur préfixe (cf. `albums_view`).
FEAT_PREFIX = "🎤"
SINGLES_PREFIX = "—"


def earliest_date(tracks) -> datetime | None:
    """Date de sortie la plus ANCIENNE d'un groupe, ou None si aucune n'est lisible.

    C'est cette date qui situe l'album dans la chronologie : un morceau ajouté
    plus tard (édition deluxe, bonus) ne doit pas faire remonter le projet.

    Le parsing délègue à `dates.parse_flexible` — les dates arrivent en
    `datetime` ou en chaîne, ISO avec ou sans heure, avec ou sans `Z`.
    """
    dates = [d for d in (parse_flexible(t.release_date) for t in tracks) if d]
    if not dates:
        return None
    # `parse_flexible` rend parfois un datetime AWARE (suffixe `Z`) : les
    # comparer à un naïf lèverait TypeError, on ramène tout au naïf.
    return min(d.replace(tzinfo=None) for d in dates)


def group_rank(name: str) -> int:
    """Rang d'une section : les albums d'abord, puis les featurings, puis les singles.

    Ces deux sections sont des fourre-tout (apparitions isolées, morceaux sans
    album) : les laisser au milieu de la chronologie n'aurait pas de sens.
    """
    if name.startswith(SINGLES_PREFIX):
        return 2
    if name.startswith(FEAT_PREFIX):
        return 1
    return 0


def sort_groups(groups: dict) -> list[tuple]:
    """Ordonne les sections : rang, puis date de sortie DÉCROISSANTE.

    Le tri passe par un `timedelta` et non par `-date.timestamp()`. La version
    d'origine repliait sur `datetime.min` quand aucune date n'était lisible — or
    **`datetime.min.timestamp()` lève `OSError` sous Windows** (l'an 1 ne se
    convertit pas en horodatage). Un groupe entièrement sans date faisait donc
    échouer le remplissage de toute la vue Albums : mesuré, 13 groupes sur 438
    dans la base réelle sont dans ce cas. `datetime.max - date` est de
    l'arithmétique pure — une date récente donne un petit écart, donc la tête de
    liste, et l'absence de date se retrouve naturellement en dernier.
    """
    return sorted(
        groups.items(),
        key=lambda kv: (group_rank(kv[0]), datetime.max - (earliest_date(kv[1]) or datetime.min)),
    )


#: Libellés de provenance du total de streams d'un album.
#: Les deux sources ne comptent PAS la même chose — Kworb somme les morceaux de
#: NOTRE artiste, Spotify toutes les pistes du disque. Sur un projet commun, le
#: total Kworb n'est donc qu'une part. Afficher le nombre sans dire d'où il vient
#: le rend ininterprétable, et incomparable d'une ligne à l'autre.
_LIBELLES_SOURCE = {"kworb": "Kworb", "spotify_web": "Spotify", "fiches": "Σ morceaux"}

#: Aucun total d'album en base : la vue somme les streams des MORCEAUX du groupe.
#: Troisième nature de chiffre, à ne pas confondre avec les deux autres.
SOMME_MORCEAUX = "Σ morceaux"


def streams_source_label(source: str | None, *, somme_de_morceaux: bool) -> str:
    """Libellé de provenance du total Spotify affiché sur une ligne d'album."""
    if somme_de_morceaux:
        return SOMME_MORCEAUX
    return _LIBELLES_SOURCE.get(source, "")


def format_streams(value) -> str:
    """Nombre de streams avec une espace comme séparateur de milliers.

    Chaîne vide pour 0 ou None : une colonne à « 0 » se lit comme une donnée
    mesurée, alors qu'elle signifie « pas encore collecté ».
    """
    return f"{value:,}".replace(",", " ") if value else ""


def _normaliser_titre_album(titre: str) -> str:
    """Le normaliseur de la vue Albums, importé paresseusement (module léger)."""
    from src.gui.helpers import normalize_album_title

    return normalize_album_title(titre)


def classer_visuellement(groups: dict, prefs: dict, normaliser=None) -> tuple[dict, list, list]:
    """Applique le classement VISUEL (clic droit → 👁) aux groupes de la vue Albums.

    `groups` : {clé: [libellé, morceaux]} ; `prefs` : {titre normalisé: {target, label}}.
    Rend `(groupes restants, morceaux vers Featurings, morceaux vers Singles)`,
    sans modifier les arguments.

    La préférence est trouvée par la clé du groupe OU par le titre normalisé de
    son libellé. Les groupes de secours (`tracks.album`) ont le titre pour clé,
    mais une parution a pour clé `release:<id>` : sans le repli sur le libellé,
    la préférence enregistrée au clic droit (sous le titre) ne s'appliquait
    jamais à un album regroupé par parution (bug mesuré le 2026-11-20 : 4
    préférences sur 6 ignorées). La clé de préférence reste le TITRE et non
    `release:<id>` : une fusion de parutions par UPC change l'ID et perdrait la
    préférence sans bruit. Une préférence vaut donc pour toutes les éditions
    homonymes — c'est voulu.
    """
    normaliser = normaliser or _normaliser_titre_album
    restants, feats, singles = {}, [], []
    for key, (display, tracks) in groups.items():
        pref = prefs.get(key) or prefs.get(normaliser(display))
        target = (pref or {}).get("target")
        if target == "feat":
            feats.extend(tracks)
        elif target == "single":
            singles.extend(tracks)
        else:
            restants[key] = [display, tracks]
    return restants, feats, singles
