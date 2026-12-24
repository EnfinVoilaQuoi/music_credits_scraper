"""Le verdict LRC d'une fiche, comme le dépôt le rend à l'écriture
(`utils/depot/verdicts.py`) : `reconcile` ne juge aucun LRC."""

from src.enrichment.reconcile import _reconcile_lyrics_synced
from src.utils.lrc_garde import CHAMP_DUREE_AUDIO, audios_des_lrc


def verdict_lrc(observations, track_duration=None, paroles=None, instrumental=False):
    lrc = [o for o in observations if o.field == "lyrics_synced"]
    audios = [o for o in observations if o.field == CHAMP_DUREE_AUDIO]
    return _reconcile_lyrics_synced(
        lrc,
        track_duration,
        paroles,
        instrumental,
        audios=audios_des_lrc(lrc + audios),
        catalogues={o.source: o.value for o in observations if o.field == "duration"},
    )
