"""Contrat avec le dépôt privé `therapie_studio` (visuels, extraits le 2026-09-20).

Le studio CONSOMME des briques publiques ; renommer, déplacer ou changer la
signature de l'une d'elles le casse sans que la CI publique ne le voie. Ce test
fige la surface qu'il importe, relevée dans ses sources le 2026-09-28 :

- chaque nom doit exister dans son module ;
- chaque fonction garde ses paramètres (ajouter un paramètre FACULTATIF est
  libre, en retirer ou en renommer un, ou en ajouter un OBLIGATOIRE, ne l'est pas).

Un échec ici n'interdit rien : il oblige à mettre le studio à jour dans la même
foulée (puis à ajuster ce contrat). Le contrôle profond — champs des modèles,
comportements — est celui de la CI du studio, qui rejoue ses tests contre le
`main` public.
"""

import importlib
import inspect

import pytest

# module -> {nom: paramètres attendus (None = existence seule : classe, constante, module)}
CONTRAT: dict[str, dict[str, list[str] | None]] = {
    "src.config": {"IMAGES_DIR": None},
    "src.api.deezer_api": {"DeezerAPI": None},
    "src.concurrency.lifecycle": {
        "start_worker": ["target", "name"],
        "stop_requested": [],
    },
    "src.enrichment.album_types": {"libelle_record_type": ["record_type"]},
    "src.gui.dialogs": {"report": None},
    "src.gui.windows.export_window": {"ExportWindow": None},
    "src.models.artist": {"Artist": None},
    "src.models.track": {
        "Credit": None,
        "CreditRole": None,
        "Track": None,
        "TrackSpotifyId": None,
    },
    "src.utils.backpackerz_photos": {
        "BACKPACKERZ_IMAGES_DIR": None,
        "dossier_artiste": ["artiste"],
        "lire_credits": ["artiste"],
    },
    "src.utils.cert_normalize": {
        "ORGANISMES": None,
        "RANG_PALIERS": None,
        "decouper_multiplicateur": ["niveau"],
    },
    "src.utils.credit_normalize": {
        "SEPARATEUR_D_ID": None,
        "cle_de_doublon": ["name", "role", "source", "artiste"],
        "cle_du_credit": ["credit", "homonymes"],
        "cles_des_homonymes": ["tracks"],
        "cles_fondues": ["tracks"],
        "display_name": ["name"],
        "identity_key": ["name"],
    },
    "src.utils.data_manager": {"DataManager": None},
    "src.utils.dates": {"parse_flexible": ["value"]},
    "src.utils.disabled_tracks_manager": {"DisabledTracksManager": None},
    "src.utils.image_downloader": {
        "cover_image_path": ["artist_name", "album_or_title"],  # pochettes des samples
        "find_artist_image": ["name", "genius_id", "sure"],
    },
    "src.utils.logger": {"get_logger": ["name"]},
    "src.utils.lyrics_sync": {
        "extract_sections": ["structured", "lrc"],
        "parse_lrc": ["lrc"],
    },
    "src.utils.media_enricher": {
        "apply_images": ["artist", "tracks", "deezer", "genius", "force", "should_stop", "progress"]
    },
    "src.utils.morceaux_caches": {
        "principaux_par_cache": ["tracks"],
    },
    "src.utils.participation": {
        "compte_comme_sien": ["p", "prods"],
        "est_inedit": ["track"],  # heatmap de l'Analyse : discographie sans inédits
        "participation": ["track", "noms", "formations"],
        "Participation": None,
        "signe_son_disque": ["signatures", "noms", "formations"],  # Timeline : son album ?
    },
    "src.utils.streams_calculator": {
        "SPOTIFY_SHARE": None,
        "calculate_total_streams": ["spotify_streams", "ytm_streams", "rapport"],
        "rapport_youtube": ["tracks"],
        "streams_estimes": ["track", "rapport"],
        "calculate_total_monthly_listeners": ["spotify_listeners", "ytm_listeners"],
        "streams_variantes": ["track"],
        "total_discographie": ["tracks", "noms", "formations", "rapport"],  # cumul de la Timeline
    },
    "src.utils.title_matching": {
        "clean_display_title": ["title"],
        "contains_as_words": ["needle", "haystack"],  # Analyse : album commun
        "normalize_name": ["s"],
        "normalize_title": ["s"],
        "split_title_paren": ["title"],
    },
    # Synchro de la liste de publications (studio, `publications/`, 2026-11-16).
    "src.utils.cert_runs": {"derniers_runs": []},
    # Heatmap de l'Analyse : ni live ni version instrumentale d'un morceau en base.
    "src.utils.titres_studio": {"titres_hors_studio": ["tracks"]},
    "src.utils.version_descriptors": {
        "cle_titre": ["titre"],
        "meme_disque": ["a", "b"],
        "meme_enregistrement": ["a", "b"],
        "meme_titre_normalise": ["a", "b"],
    },
    "src.utils.version_heritage": {"est_instrumental": ["titre"]},
}

# Méthodes de DataManager appelées par le studio.
METHODES_DATA_MANAGER: dict[str, list[str]] = {
    "credits_album": ["release_id"],  # crédits de la page album Genius (Analyse, page 4)
    "get_albums_for_artist": ["artist_id"],
    # Analyse, page 3 : « membre de GROUPE » / « Duo X » (formations de l'artiste).
    "get_artist_relations": ["artist_id", "status"],
    # Timeline : la discographie du bandeau, groupes et alias compris.
    "discographie_reunie": ["artist"],
    "get_artist_tracks": ["artist_id"],
    "noms_de_lartiste": ["artist_id", "nom"],
    "noms_des_formations": ["artist_id"],
    "membres_de_formation": ["related_name"],
    "get_projets_for_artist": ["artist_id"],
    "get_track_releases": ["track_id"],
    "save_track": ["track"],
    "set_artist_image_path": ["artist_id", "path"],
}


def _verifier_signature(fonction, attendus: list[str], libelle: str) -> None:
    params = {
        nom: p
        for nom, p in inspect.signature(fonction).parameters.items()
        if nom != "self" and p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD)
    }
    manquants = [n for n in attendus if n not in params]
    assert not manquants, f"{libelle} : paramètres retirés ou renommés {manquants}"
    nouveaux_obligatoires = [
        n for n, p in params.items() if n not in attendus and p.default is p.empty
    ]
    assert not nouveaux_obligatoires, (
        f"{libelle} : nouveaux paramètres OBLIGATOIRES {nouveaux_obligatoires} "
        "— le studio ne les passe pas"
    )


@pytest.mark.parametrize(
    ("module", "nom", "attendus"),
    [(m, n, a) for m, noms in CONTRAT.items() for n, a in noms.items()],
    ids=lambda v: v if isinstance(v, str) else "",
)
def test_surface_importee_par_le_studio(module, nom, attendus):
    mod = importlib.import_module(module)
    assert hasattr(mod, nom), f"{module}.{nom} a disparu : le studio l'importe"
    if attendus is not None:
        _verifier_signature(getattr(mod, nom), attendus, f"{module}.{nom}")


@pytest.mark.parametrize(("methode", "attendus"), METHODES_DATA_MANAGER.items())
def test_methodes_data_manager_appelees_par_le_studio(methode, attendus):
    from src.utils.data_manager import DataManager

    assert hasattr(DataManager, methode), f"DataManager.{methode} a disparu"
    _verifier_signature(getattr(DataManager, methode), attendus, f"DataManager.{methode}")
