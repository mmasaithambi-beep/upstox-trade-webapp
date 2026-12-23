import socket

import pytest

from niftydesk.core.store import Store


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("tests must not touch the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)


@pytest.fixture
def store(tmp_path):
    with Store(":memory:", tmp_path / "raw") as s:
        yield s
