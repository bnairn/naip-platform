"""naip-alerts tests never open a socket. A test that exercises urllib installs its own urlopen."""

import urllib.request

import pytest


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("naip-alerts tests must not open a network connection")

    monkeypatch.setattr(urllib.request, "urlopen", blocked)
