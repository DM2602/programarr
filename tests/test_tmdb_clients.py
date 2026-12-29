"""Shared TMDB auth, transport, error contracts, and 429 retry behavior (CLEAN-01)."""
from __future__ import annotations

import asyncio

import httpx
import pytest

from app import http, settings
from app.media import tmdb as media_tmdb
from app.posters.sources import tmdb as poster_tmdb
from app.posters.sources.base import SourceError

CLIENTS = [
    pytest.param(media_tmdb.get, media_tmdb.TmdbError, id="media"),
    pytest.param(poster_tmdb._get, SourceError, id="poster"),
]


def _transport(handler):
    return httpx.MockTransport(handler)


@pytest.mark.parametrize(("call", "error_type"), CLIENTS)
async def test_tmdb_auth_v3_and_v4(world, monkeypatch, call, error_type):
    seen: list[tuple[str | None, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.headers.get("authorization"), request.url.params.get("api_key")))
        return httpx.Response(200, json={"ok": True})

    http.set_transport(_transport(handler))
    try:
        settings.set("tmdb_enabled", True)
        settings.set("tmdb_key", "v3-secret-key")
        assert await call("/configuration") == {"ok": True}

        settings.set("tmdb_key", "eyJ-v4-token")
        assert await call("/configuration") == {"ok": True}

        assert seen == [
            (None, "v3-secret-key"),
            ("Bearer eyJ-v4-token", None),
        ]
    finally:
        http.set_transport(world.router)


@pytest.mark.parametrize(("call", "error_type"), CLIENTS)
async def test_tmdb_status_and_payload_errors(world, call, error_type):
    responses = [
        httpx.Response(404, json={"status_message": "Not found"}),
        httpx.Response(401, json={"status_message": "Invalid API key"}),
        httpx.Response(500, json={"status_message": "Server error"}),
        httpx.Response(200, text="not-json"),
        httpx.Response(200, json=["not", "a", "dict"]),
    ]

    def handler(_request: httpx.Request) -> httpx.Response:
        return responses.pop(0)

    http.set_transport(_transport(handler))
    try:
        settings.set("tmdb_enabled", True)
        settings.set("tmdb_key", "v3-key")

        assert await call("/movie/1") is None
        with pytest.raises(error_type, match="TMDB rejects the key"):
            await call("/movie/1")
        with pytest.raises(error_type, match="TMDB returned 500"):
            await call("/movie/1")
        with pytest.raises(error_type, match="TMDB sent no JSON"):
            await call("/movie/1")
        with pytest.raises(error_type, match="TMDB sent unexpected data"):
            await call("/movie/1")
    finally:
        http.set_transport(world.router)


@pytest.mark.parametrize(("call", "error_type"), CLIENTS)
async def test_tmdb_retries_429_twice_then_succeeds_or_fails(world, monkeypatch, call, error_type):
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    settings.set("tmdb_enabled", True)
    settings.set("tmdb_key", "v3-key")

    attempts = [
        httpx.Response(429, headers={"Retry-After": "1"}),
        httpx.Response(429, headers={"Retry-After": "3"}),
        httpx.Response(200, json={"recovered": True}),
    ]

    def handler(_request: httpx.Request) -> httpx.Response:
        return attempts.pop(0)

    http.set_transport(_transport(handler))
    try:
        assert await call("/movie/1") == {"recovered": True}
        assert sleeps == [1.0, 3.0]

        sleeps.clear()
        attempts.extend([
            httpx.Response(429),
            httpx.Response(429),
            httpx.Response(429),
        ])
        with pytest.raises(error_type, match="TMDB returned 429"):
            await call("/movie/1")
        assert sleeps == [2.0, 2.0]
    finally:
        http.set_transport(world.router)


async def test_poster_tmdb_test_allows_explicit_key_when_disabled(world):
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.params.get("api_key"))
        return httpx.Response(200, json={"images": {}})

    http.set_transport(_transport(handler))
    try:
        settings.set("tmdb_enabled", False)
        settings.set("tmdb_key", "")
        assert await poster_tmdb.test(key="explicit-key") == "Key is valid"
        assert seen == ["explicit-key"]

        with pytest.raises(SourceError, match="TMDB"):
            await poster_tmdb._get("/configuration")
    finally:
        http.set_transport(world.router)
