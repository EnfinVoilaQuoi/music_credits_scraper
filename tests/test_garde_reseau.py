"""La garde « aucun test ne parle au réseau » (`conftest._aucun_reseau`)."""

import socket

import pytest

from tests.conftest import adresse_locale


def test_une_connexion_exterieure_leve_et_se_note(_aucun_reseau):
    with pytest.raises(OSError, match="réseau interdit"):
        socket.create_connection(("api.genius.com", 443), timeout=1)
    with socket.socket() as s, pytest.raises(OSError, match="réseau interdit"):
        s.connect(("93.184.216.34", 80))
    assert _aucun_reseau == ["api.genius.com", "93.184.216.34"]
    _aucun_reseau.clear()


def test_requests_est_pris(_aucun_reseau):
    import requests

    with pytest.raises(requests.ConnectionError):
        requests.get("https://api.deezer.com/track/1", timeout=1)
    assert _aucun_reseau
    _aucun_reseau.clear()


def test_la_machine_reste_joignable(_aucun_reseau):
    with (
        socket.create_server(("127.0.0.1", 0)) as serveur,
        socket.create_connection(serveur.getsockname(), timeout=1),
    ):
        pass
    assert _aucun_reseau == []


@pytest.mark.parametrize(
    "hote, locale",
    [("localhost", True), ("127.0.0.1", True), ("::1", True), (None, True), ("10.0.0.1", False)],
)
def test_adresse_locale(hote, locale):
    assert adresse_locale(hote) is locale
