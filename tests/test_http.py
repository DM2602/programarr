"""Downloads from addresses: public networks only, checked where the connection goes."""
import socket

import httpcore
import pytest

from app import http, settings
from app.plex import Plex, PlexError


def _resolves_to(monkeypatch, address: str) -> list[str]:
    looked_up: list[str] = []

    def getaddrinfo(host, port, *args, **kwargs):
        looked_up.append(host)
        family = socket.AF_INET6 if ":" in address else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (address, port))]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    return looked_up


async def test_download_connects_to_the_address_it_checked(monkeypatch):
    looked_up = _resolves_to(monkeypatch, "93.184.215.14")
    connected: list[str] = []

    async def connect_tcp(self, host, port, **kwargs):
        connected.append(host)
        raise httpcore.ConnectError("no network in tests")

    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", connect_tcp)
    with pytest.raises(http.FetchError, match="Cannot load image"):
        await http.fetch_public("https://images.example/poster.jpg")
    # One lookup, and the connection goes to the very address that was checked: a name answering
    # differently the second time (DNS rebinding) cannot lead into the own network.
    assert looked_up == ["images.example"] and connected == ["93.184.215.14"]


@pytest.mark.parametrize("address", ["127.0.0.1", "192.168.1.10", "100.64.0.7", "169.254.169.254", "fd00::1"])
async def test_download_refuses_the_own_network(monkeypatch, address):
    _resolves_to(monkeypatch, address)

    async def connect_tcp(self, host, port, **kwargs):
        raise AssertionError("connected although the address is private")

    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", connect_tcp)
    with pytest.raises(http.FetchError, match="own network"):
        await http.fetch_public("http://rebind.example/poster.jpg")


async def test_agent_posters_from_plex_load_like_pasted_addresses(world, monkeypatch):
    calls = []

    async def fetch_public(url, allow_private=False, max_redirects=5):
        calls.append((url, allow_private))
        if "broken" in url:
            raise http.FetchError("File larger than 40 MB")
        return b"image", "image/jpeg"

    monkeypatch.setattr(http, "fetch_public", fetch_public)
    plex = Plex.from_settings()
    assert await plex.image("https://metadata-static.plex.tv/poster.jpg") == (b"image", "image/jpeg")
    settings.set("allow_private_urls", True)
    await plex.image("http://agent.lan/poster.jpg")
    assert calls == [("https://metadata-static.plex.tv/poster.jpg", False), ("http://agent.lan/poster.jpg", True)]
    with pytest.raises(PlexError, match="40 MB"):
        await plex.image("https://broken.example/poster.jpg")
