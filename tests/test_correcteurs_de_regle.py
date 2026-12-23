"""Inventaire des correcteurs du panneau (CORRECTIFS, « File À trancher »,
2026-10-19/20, refait le 2026-11-22) : une règle VALIDÉE (la table `REGLES` de
`politiques_revue`) n'a de sens que si `revue_auto` sait l'appliquer — et
une action jamais validée n'y entre pas en douce."""

import logging
from types import SimpleNamespace

import pytest

from src.services import politiques_revue, revue, revue_auto

#: Actions que le correcteur applique sans geste propre : `normal` pose le
#: verdict « ✓ Normal », `indecidable` le verdict « indécidable » (`corriger`).
_SANS_CORRECTEUR = {"normal", "indecidable"}

#: Écrites dans une politique, mais qui attendent la décision de l'utilisateur.
#: Vide depuis le 2026-11-23 : `kworb_rendition` / `kworb_existant` (inventaire
#: du 2026-11-22) ont laissé la place à la règle décidée, `kworb_sommer` /
#: `kworb_version` (`politiques_revue.juger_variante_kworb`).
_EN_ATTENTE_DE_DECISION: set[str] = set()


def _regles_validees() -> set[tuple[str, str]]:
    return set().union(*politiques_revue.REGLES.values())


def test_toute_table_de_famille_est_dans_la_table():
    """Une table `REGLES_*` oubliée de `REGLES` ne serait jamais appliquée."""
    tables = {n: v for n, v in vars(politiques_revue).items() if n.startswith("REGLES_")}
    assert tables
    assert {n for n, v in tables.items() if not v <= _regles_validees()} == set()


def _juger(monkeypatch, detecteur, action):
    """Ce que `cas_par_regle` applique quand la famille Deezer rend `action`."""
    arbitrage = politiques_revue.Arbitrage("sens", action, "raison")
    monkeypatch.setattr(politiques_revue, "arbitrage_deezer", lambda *a, **k: arbitrage)
    cas = revue.Cas(detecteur, None, "X", "", 0, {}, "k", nature=revue.DECISION)
    rendu = revue_auto.cas_par_regle(SimpleNamespace(actifs=[cas]), {}, None, deezer=({}, set()))
    return [a.action for _, a in rendu]


def test_un_arbitrage_hors_table_n_est_pas_applique(monkeypatch, caplog):
    """B6 (revue du 2026-12-22) : la table n'était lue qu'à la dernière ligne de
    `arbitrage_deezer`, quinze `return` la contournaient."""
    monkeypatch.setattr(revue_auto.logger, "propagate", True)
    with caplog.at_level(logging.WARNING):
        assert _juger(monkeypatch, "deezer_absent", "delier_deezer") == []
    assert "hors table" in caplog.text


@pytest.mark.parametrize(
    "regle",
    [
        ("deezer_absent", "deezer_rattacher_edition"),
        ("deezer_apparition", "deezer_rattacher_edition"),
        ("deezer_version", "deezer_rattacher_isrc"),
        ("deezer_version", "deezer_edition"),
        ("deezer_version", "normal"),
    ],
)
def test_les_regles_qui_tournaient_hors_table_y_sont(monkeypatch, regle):
    """Leurs branches s'appliquaient déjà (72 corrections au journal)."""
    assert _juger(monkeypatch, *regle) == [regle[1]]


def test_toute_action_validee_a_son_correcteur():
    regles = _regles_validees()
    assert regles
    sans = sorted(
        (d, a)
        for d, a in regles
        if a not in _SANS_CORRECTEUR and a not in revue_auto._CORRECTEURS_DE_REGLE
    )
    assert sans == []


def test_une_action_en_attente_n_est_dans_aucune_regle():
    actions = {a for _, a in _regles_validees()}
    assert not actions & _EN_ATTENTE_DE_DECISION
    assert not set(revue_auto._CORRECTEURS_DE_REGLE) & _EN_ATTENTE_DE_DECISION
