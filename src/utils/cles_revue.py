"""La clé STABLE d'un cas du panneau « À trancher » (`services.revue`), lue aussi
par les vues comptées (`utils.vues_comptees`)."""

from __future__ import annotations

import json

#: Preuves hors de l'empreinte : volatiles (`impact`), ou venues après des
#: verdicts déjà rendus sur le même cas (`compteur_partage`, 2026-12-24).
_HORS_EMPREINTE = frozenset({"impact", "compteur_exact", "titres_sans_rapport"})


def cle_du_cas(track, preuves: dict) -> str:
    """Les valeurs VOLATILES (vues, impact) sont hors de l'empreinte — sinon le
    cas reviendrait à chaque run ; un détecteur peut fixer `preuves["empreinte"]`."""
    if track is None:
        ident = "artiste"
    elif track.genius_id:
        ident = f"g{track.genius_id}"
    else:
        ident = f"t{track.id}"
    if "empreinte" in preuves:
        empreinte = str(preuves["empreinte"])
    else:
        stables = {k: v for k, v in preuves.items() if k not in _HORS_EMPREINTE}
        empreinte = json.dumps(stables, sort_keys=True, ensure_ascii=False, default=str)
    return f"{ident}|{empreinte}"
