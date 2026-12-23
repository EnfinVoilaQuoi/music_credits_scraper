"""Constats de recherche audio en mémoire (`update_ytmusic.RECHERCHE_FAITE`)."""

import pytest


class FauxConstats:
    """Le peu de `SourceUsageRepository` que lit la passe YouTube Music."""

    def __init__(self):
        self.poses: dict[int, set[str]] = {}

    def __call__(self, _engine):
        return self

    def absences_recentes(self, cles, _depuis):
        return {t: c & set(cles) for t, c in self.poses.items() if c & set(cles)}

    def constater_absences(self, cle, poser, retirer=()):
        for tid, _date in poser:
            self.poses.setdefault(tid, set()).add(cle)


@pytest.fixture(autouse=True)
def constats(monkeypatch):
    import src.utils.update_ytmusic as mod

    faux = FauxConstats()
    monkeypatch.setattr(mod, "SourceUsageRepository", faux)
    return faux
