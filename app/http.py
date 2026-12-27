"""HTTP client factory. Tests replace the transport to talk to simulated services."""
from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urljoin, urlsplit

import httpcore
import httpx

from .config import VERSION

USER_AGENT = f"Programarr/{VERSION}"
BROWSER_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
MAX_IMAGE_BYTES = 40 * 1024 * 1024

_transport: httpx.AsyncBaseTransport | None = None


CHALLENGE_MARKERS = (
    "just a moment",
    "cf-chl",
    "challenge-platform",
    "attention required",
    "verify you are human",
    "checking your browser",
)


def is_challenge(status: int, text: str) -> bool:
    """A Cloudflare check instead of the page (normal pages also load the beacon script)."""
    if status not in (403, 429, 503) and "<title>just a moment" not in text[:2000].lower():
        return False
    lowered = text[:20000].lower()
    return any(marker in lowered for marker in CHALLENGE_MARKERS)


class FetchError(Exception):
    """A download failed; the message is meant for the UI."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def set_transport(transport: httpx.AsyncBaseTransport | None) -> None:
    global _transport
    _transport = transport


class RedirectRefused(Exception):
    """A server holding one of our keys sent the request to another address; the message names it."""


def _origin(url: httpx.URL) -> tuple[str, str, int | None]:
    return url.scheme, url.host, url.port or {"http": 80, "https": 443}.get(url.scheme)


def client(
    timeout: float = 30.0,
    headers: dict | None = None,
    follow_redirects: bool = True,
    cookies: httpx.Cookies | dict | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    origin: str | None = None,
) -> httpx.AsyncClient:
    """With origin (the address of a service whose key travels in the headers), requests and redirects
    stay there: httpx drops only Authorization on the way to another address, not X-Api-Key and the like."""
    base_headers = {"User-Agent": USER_AGENT}
    if headers:
        base_headers.update(headers)
    hooks = None
    if origin:
        allowed = _origin(httpx.URL(origin))

        async def stay(request: httpx.Request) -> None:
            if _origin(request.url) != allowed:
                raise RedirectRefused(f"redirects to {request.url.scheme}://{request.url.netloc.decode()}")

        hooks = {"request": [stay]}
    return httpx.AsyncClient(
        transport=_transport or transport,
        timeout=httpx.Timeout(timeout, connect=min(timeout, 15.0)),
        headers=base_headers,
        follow_redirects=follow_redirects,
        cookies=cookies,
        event_hooks=hooks,
    )


async def download(client: httpx.AsyncClient, url: str, limit: int = MAX_IMAGE_BYTES,
                   **kwargs) -> tuple[int, httpx.Headers, bytes]:
    """GET with at most `limit` bytes of body (FetchError beyond): status, headers and body."""
    async with client.stream("GET", url, **kwargs) as response:
        return response.status_code, response.headers, await read_limited(response, limit)


async def read_limited(response: httpx.Response, limit: int = MAX_IMAGE_BYTES) -> bytes:
    chunks = []
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > limit:
            raise FetchError(f"File larger than {limit // (1024 * 1024)} MB")
        chunks.append(chunk)
    return b"".join(chunks)


def _is_private(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    return (
        not ip.is_global  # also the shared range 100.64.0.0/10 (carrier NAT, Tailscale)
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


PRIVATE_ADDRESS = "The address points into your own network. Allow private addresses under Settings › Sources."


async def _public_address(host: str, port: int) -> str:
    """The address to connect to; every address the name has must be public."""
    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, host, port, 0, socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise FetchError(f"Cannot resolve address: {host}") from exc
    addresses = [info[4][0] for info in infos]
    if not addresses:
        raise FetchError(f"Cannot resolve address: {host}")
    if any(_is_private(address) for address in addresses):
        raise FetchError(PRIVATE_ADDRESS)
    return addresses[0]


class _PublicNetwork(httpcore.AsyncNetworkBackend):
    """Connects only to public addresses. The name is looked up once and the connection goes to the address
    that was checked, so a name answering differently the second time cannot lead into the own network."""

    def __init__(self) -> None:
        self._backend = httpcore.AnyIOBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        address = await _public_address(host, port)
        return await self._backend.connect_tcp(address, port, timeout=timeout, local_address=local_address,
                                               socket_options=socket_options)

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise FetchError("Only http and https addresses are allowed")

    async def sleep(self, seconds: float) -> None:
        await self._backend.sleep(seconds)


def _public_transport() -> httpx.AsyncHTTPTransport:
    transport = httpx.AsyncHTTPTransport()
    # httpx takes no network backend of its own: the pool with the checking one replaces the default.
    transport._pool = httpcore.AsyncConnectionPool(ssl_context=httpx.create_ssl_context(),
                                                   network_backend=_PublicNetwork())
    return transport


async def fetch_public(url: str, allow_private: bool = False, max_redirects: int = 5,
                       headers: dict[str, str] | None = None) -> tuple[bytes, str]:
    """Download an image from an address (pasted, or an agent's poster in Plex): at most 40 MB, every
    redirect checked, private addresses only when allowed."""
    current = url.strip()
    guarded = not allow_private and _transport is None
    request_headers = {"User-Agent": BROWSER_UA, **(headers or {})}
    async with client(timeout=40.0, follow_redirects=False, headers=request_headers,
                      transport=_public_transport() if guarded else None) as http:
        for _ in range(max_redirects + 1):
            parts = urlsplit(current)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                raise FetchError("Only http and https addresses are allowed")
            port = parts.port or (443 if parts.scheme == "https" else 80)
            if guarded and port not in (80, 443):
                raise FetchError("Only the standard ports 80 and 443 are allowed")
            try:
                async with http.stream("GET", current) as response:
                    if response.status_code in (301, 302, 303, 307, 308):
                        location = response.headers.get("location")
                        if not location:
                            raise FetchError("Redirect without a target")
                        current = urljoin(current, location)
                        continue
                    if response.status_code >= 400:
                        raise FetchError(f"Server returned {response.status_code}", status=response.status_code)
                    data = await read_limited(response)
                    return data, response.headers.get("content-type", "")
            except httpx.HTTPError as exc:
                raise FetchError(f"Cannot load image: {exc.__class__.__name__}") from exc
    raise FetchError("Too many redirects")
