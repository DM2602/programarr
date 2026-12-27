"""Downloads from addresses: public networks only, checked where the connection goes."""
import socket

import httpcore
import httpx
import pytest

from app import http, settings
from app.plex import Plex, PlexError
from tests.test_web import client  # noqa: F401 - fixture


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


async def test_keys_stay_with_their_service_on_redirects(monkeypatch):
    from app.arr import client as arr
    from app.plex import PlexError

    elsewhere: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "elsewhere.test":
            elsewhere.append(dict(request.headers))
            return httpx.Response(200, json={"MediaContainer": {}})
        if request.url.path.endswith("/same"):
            return httpx.Response(302, headers={"location": "/api/v3/system/status"})
        if request.url.path.endswith("/system/status"):
            return httpx.Response(200, json={"appName": "Sonarr", "version": "4"})
        return httpx.Response(302, headers={"location": "https://elsewhere.test/steal"})

    monkeypatch.setattr(http, "_transport", httpx.MockTransport(handler))
    with pytest.raises(PlexError, match=r"Plex redirects to https://elsewhere\.test: use that address"):
        await Plex("http://plex.test:32400", "secret-token").identity()
    with pytest.raises(arr.ArrError, match=r"Sonarr redirects to https://elsewhere\.test"):
        await arr.request("sonarr", "GET", "/series", url="http://sonarr.test:8989", key="secret-key")
    assert elsewhere == []  # neither token nor key left
    # A redirect on the same address is followed as before.
    assert (await arr.request("sonarr", "GET", "/same", url="http://sonarr.test:8989", key="k"))["appName"] == "Sonarr"


def _png_header(width: int, height: int) -> bytes:
    """Only the start of a PNG: enough for its size, without the pixels."""
    import struct
    import zlib

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", b"")


def test_images_are_checked_before_their_pixels_are_decoded():
    import io

    from PIL import Image

    from app import imaging

    with pytest.raises(imaging.ImageError, match=r"too large \(9000 × 8000 px\)"):
        imaging.open_image(_png_header(9000, 8000))
    with pytest.raises(imaging.ImageError, match="too large"):  # Pillow's own guard, far above
        imaging.open_image(_png_header(20000, 20000))
    gif = io.BytesIO()
    Image.new("RGB", (400, 600), "red").save(gif, format="GIF")
    with pytest.raises(imaging.ImageError, match="Not a readable image"):
        imaging.prepare(gif.getvalue())
    avif = io.BytesIO()  # MediUX' previews; written as JPEG
    Image.new("RGB", (400, 600), "red").save(avif, format="AVIF")
    assert imaging.prepare(avif.getvalue()).ext == ".jpg"
    webp = io.BytesIO()
    Image.new("RGB", (400, 600), "red").save(webp, format="WEBP")
    assert imaging.prepare(webp.getvalue()).ext == ".jpg"  # WebP is read and kept as JPEG


def test_large_requests_end_early(world, client):  # noqa: F811
    from app import main

    too_big = main.MAX_BODY + 1024
    response = client.post("/api/upload", content=b"x" * too_big,
                           headers={"Content-Type": "multipart/form-data; boundary=x"})
    assert response.status_code == 413

    def chunks():  # no length up front: counted as it arrives
        for _ in range(too_big // (1024 * 1024) + 1):
            yield b"x" * (1024 * 1024)

    response = client.post("/api/upload", content=chunks(), headers={"Content-Type": "multipart/form-data; boundary=x"})
    assert response.status_code == 413
    files = {"file": ("poster.jpg", b"\xff\xd8" + b"0" * (41 * 1024 * 1024), "image/jpeg")}
    response = client.post("/api/upload", files=files)
    assert response.status_code == 413 and response.json()["detail"] == "File larger than 40 MB"


async def test_plex_lists_are_read_to_their_end_or_not_at_all(monkeypatch):
    from app.plex import PlexError

    pages: dict[int, dict] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(200, json={"errors": [{"message": "a proxy page"}]})
        start = int(request.url.params["X-Plex-Container-Start"])
        return httpx.Response(200, json={"MediaContainer": pages.get(start, {"Metadata": []})})

    monkeypatch.setattr(http, "_transport", httpx.MockTransport(handler))
    plex = Plex("http://plex.test:32400", "token")
    with pytest.raises(PlexError, match="Unexpected response"):  # no MediaContainer: no empty library
        await plex.identity()
    # Plex says three, the second page comes back empty: an error, not a library of two.
    pages = {0: {"totalSize": 3, "Metadata": [{"ratingKey": 1}, {"ratingKey": 2}]}, 2: {"totalSize": 3}}
    with pytest.raises(PlexError, match="listed 2 of 3"):
        await plex.section_items("1", 1)
    # Without a total, full pages go on until a short one.
    full = [{"ratingKey": n} for n in range(500)]
    pages = {0: {"Metadata": full}, 500: {"Metadata": [{"ratingKey": 500}]}}
    assert len(await plex.section_items("1", 1)) == 501
    pages = {0: {"Metadata": full}, 500: {"Metadata": full}}
    with pytest.raises(PlexError, match="repeated entries"):
        await plex.section_items("1", 1)
    pages = {0: {"totalSize": "unknown", "Metadata": []}}
    with pytest.raises(PlexError, match="Unexpected total"):
        await plex.section_items("1", 1)
    pages = {0: {}}
    with pytest.raises(PlexError, match="Unexpected response"):
        await plex.section_items("1", 1)
    pages = {0: {"size": 0}}
    assert await plex.section_items("1", 1) == []


async def test_origin_pinning_blocks_cross_origin_redirects_across_clients(world, monkeypatch):
    from app.lists import scrape
    from app.lists.base import SourceError as ListSourceError
    from app.media import mdblist
    from app.media import tmdb as media_tmdb
    from app.posters.sources import fanart, mediux_account, tmdb, tpdb
    from app.posters.sources.base import SourceError

    elsewhere: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "elsewhere.test":
            elsewhere.append(str(request.url))
            return httpx.Response(200, json={})
        return httpx.Response(302, headers={"location": "https://elsewhere.test/steal"})

    monkeypatch.setattr(http, "_transport", httpx.MockTransport(handler))
    with pytest.raises(media_tmdb.TmdbError, match="redirects to https://elsewhere.test"):
        await media_tmdb.get("/configuration")
    with pytest.raises(mdblist.MdblistError, match="redirects to https://elsewhere.test"):
        await mdblist.request("GET", "/user")
    with pytest.raises(SourceError, match="redirects to https://elsewhere.test"):
        await tmdb._get("/configuration")
    with pytest.raises(SourceError, match="redirects to https://elsewhere.test"):
        await fanart._get("/movies/603")
    with pytest.raises(SourceError, match="redirects to https://elsewhere.test"):
        await mediux_account._post_auth("/api/auth/device/code", {"client_id": "x"})
    with pytest.raises(SourceError, match="redirects to https://elsewhere.test"):
        await mediux_account._account_request("/account", "secret")
    with pytest.raises(SourceError, match="redirects to https://elsewhere.test"):
        await tpdb.get_page("https://tpdb.test/search?term=x")
    with pytest.raises(SourceError, match="redirects to https://elsewhere.test"):
        await tpdb.login()
    with pytest.raises(ListSourceError, match="redirects to https://elsewhere.test"):
        await scrape.page("https://letterboxd.test/popular/", 0, "Letterboxd")
    assert elsewhere == []


async def test_tpdb_flaresolverr_cookies_default_to_tpdb_host(world, monkeypatch):
    from app.posters.sources import tpdb

    settings.set("flaresolverr_enabled", True)
    settings.set("flaresolverr_url", "https://flaresolverr.test")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "status": "ok",
            "solution": {
                "status": 200,
                "response": "<html></html>",
                "url": "https://tpdb.test/",
                "cookies": [{"name": "cf_clearance", "value": "tok", "domain": "", "path": "/"}],
            },
        })

    monkeypatch.setattr(http, "_transport", httpx.MockTransport(handler))
    await tpdb._flaresolverr("https://tpdb.test/")
    stored = settings.get("tpdb_cookies")["cookies"]
    assert stored == [{"name": "cf_clearance", "value": "tok", "domain": "tpdb.test", "path": "/"}]


async def test_third_party_image_fetchers_block_private_networks(world, monkeypatch):
    from app.posters.sources import fanart, tmdb, tpdb, tvmaze
    from app.posters.sources.base import ImageRef, SourceError

    monkeypatch.setattr(http, "_transport", None)
    _resolves_to(monkeypatch, "127.0.0.1")

    async def connect_tcp(self, host, port, **kwargs):
        raise AssertionError("connected although the address is private")

    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", connect_tcp)
    for fetcher, ref in (
        (fanart.fetch, ImageRef("fanart", "1", "movie", url="http://rebind.example/a.jpg")),
        (tvmaze.fetch, ImageRef("tvmaze", "1", "show", url="http://rebind.example/b.jpg")),
        (tmdb.fetch, ImageRef("tmdb", "/x.jpg", "movie", url="http://rebind.example/c.jpg")),
    ):
        with pytest.raises(SourceError, match="own network"):
            await fetcher(ref)
    with pytest.raises(SourceError, match="own network"):
        await tpdb.fetch(
            ImageRef("tpdb", "1", "movie", url="https://tpdb.test/api/assets/1",
                     thumb_url="http://rebind.example/thumb.jpg"),
            thumb=True,
        )


async def test_discord_webhook_restricts_host_path_and_redirects(world, client, monkeypatch):  # noqa: F811
    from app import notify

    for bad in (
        "https://evil.test/api/webhooks/1/abc",
        "http://discord.com/api/webhooks/1/abc",
        "https://discord.com/api/users/@me",
        "https://discord.com:8443/api/webhooks/1/abc",
    ):
        assert not notify.is_discord_webhook(bad), bad
        assert await notify.send("test", "Hi", webhook=bad) is False
        assert client.post("/api/settings", json={"discord_webhook": bad}).status_code == 400
        res = client.post("/api/test/discord", json={"value": bad}).json()
        assert res["ok"] is False and "Discord" in res["message"]

    assert notify.is_discord_webhook("https://discord.com/api/webhooks/123/abc_123")
    assert notify.is_discord_webhook("https://discordapp.com/api/v10/webhooks/123/abc")

    def redirect_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "elsewhere.test":
            raise AssertionError(f"redirected to {request.url}")
        return httpx.Response(302, headers={"location": "https://elsewhere.test/steal"})

    monkeypatch.setattr(http, "_transport", httpx.MockTransport(redirect_handler))
    assert await notify.set_avatar("https://discord.com/api/webhooks/123/abc") is False
    assert await notify.send("test", "Hi", webhook="https://discord.com/api/webhooks/123/abc") is False
    flare = client.post("/api/test/flaresolverr", json={"value": "https://flaresolverr.test"}).json()
    assert flare["ok"] is False and "redirects to https://elsewhere.test" in flare["message"]

    monkeypatch.setattr(http, "_transport", None)
    assert not notify.is_discord_webhook("https://discord.test/api/webhooks/1/abc")


async def test_tpdb_preview_errors_do_not_trigger_login_or_full_download(world, monkeypatch):
    from app.posters.sources import tpdb
    from app.posters.sources.base import ImageRef, SourceError

    requests: list[str] = []
    mode = {"preview": "timeout"}

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        if request.url.path == "/thumb.jpg":
            if mode["preview"] == "timeout":
                raise httpx.ReadTimeout("timed out", request=request)
            if mode["preview"] == "oversized":
                return httpx.Response(200, headers={"content-type": "image/jpeg"},
                                      content=b"\xff\xd8" + b"0" * (http.MAX_IMAGE_BYTES + 1))
            if mode["preview"] == "404":
                return httpx.Response(404)
            if mode["preview"] == "410":
                return httpx.Response(410)
            return httpx.Response(503)
        if request.url.path == "/api/assets/42":
            return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=b"\xff\xd8\xfffull")
        raise AssertionError(f"Unexpected request: {request.url}")

    monkeypatch.setattr(http, "_transport", httpx.MockTransport(handler))
    ref = ImageRef("tpdb", "42", "movie", url="https://tpdb.test/api/assets/42",
                   thumb_url="https://cdn.tpdb.test/thumb.jpg")

    for preview_mode in ("timeout", "oversized", "503"):
        mode["preview"] = preview_mode
        requests.clear()
        with pytest.raises(SourceError, match="ThePosterDB preview"):
            await tpdb.fetch(ref, thumb=True)
        assert requests == ["https://cdn.tpdb.test/thumb.jpg"], preview_mode

    for missing_mode in ("404", "410"):
        mode["preview"] = missing_mode
        requests.clear()
        data, content_type = await tpdb.fetch(ref, thumb=True)
        assert data == b"\xff\xd8\xfffull" and content_type == "image/jpeg"
        assert requests == ["https://cdn.tpdb.test/thumb.jpg", "https://tpdb.test/api/assets/42"]
