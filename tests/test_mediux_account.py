"""Signing in to MediUX (device flow) for the designers the account follows and hides."""
import asyncio
import time

import pytest
from fastapi.testclient import TestClient

from app import settings
from app.posters import catalog
from app.posters.sources import mediux_account


async def _until(check, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("timed out")


async def test_sign_in_reads_follows_and_hides(world):
    world.mediux.relationships = [("follow", f"designer{n}") for n in range(150)] + [("hide", "noisy")]
    started = await mediux_account.start()
    assert started["pending"]["user_code"].startswith("ABCD-")
    assert started["pending"]["verification_uri"] == "https://mediux.io/link"
    assert not started["connected"]
    await asyncio.sleep(0.05)
    assert mediux_account.status()["pending"]  # waits while the code is not approved
    world.mediux.approve()
    await _until(lambda: mediux_account.status()["connected"])
    state = mediux_account.status()
    assert state["username"] == "moviefan" and state["pending"] is None and state["error"] is None
    follows = settings.get("mediux_follows")
    assert len(follows["follow"]) == 150 and follows["hide"] == ["noisy"] and follows["at"]  # two pages
    form = world.mediux.auth_forms[0]
    assert form["scope"] == "relationships:read offline_access" and form["resource"] == "https://mediux.test"
    # The ranking uses what was read
    settings.set("use_mediux_follows", True)
    assert catalog.designer_rank("mediux", "designer0") < catalog.designer_rank("mediux", "designer9")
    assert catalog.hidden("mediux", "noisy")
    # Tokens never reach the web app
    assert "mediux_account" not in settings.public_view()


async def test_refresh_token_rotates_and_a_dead_one_asks_to_sign_in_again(world):
    world.mediux.access_ttl = 30  # shorter than REFRESH_EARLY: every read refreshes first
    await mediux_account.start()
    world.mediux.approve()
    await _until(lambda: mediux_account.status()["connected"])
    first = settings.get("mediux_account")["refresh_token"]
    world.mediux.relationships = [("follow", "new-designer")]
    assert await mediux_account.refresh_follows() == 1
    second = settings.get("mediux_account")["refresh_token"]
    assert second != first and second in world.mediux.refresh_tokens
    # MediUX forgets the refresh token: the follows stay, the sign-in asks to be done again
    world.mediux.refresh_tokens.clear()
    assert await mediux_account.refresh_follows() is None
    state = mediux_account.status()
    assert state["needs_reconnect"] and not state["connected"]
    assert settings.get("mediux_follows")["follow"] == ["new-designer"]


async def test_denied_code_and_sign_out(world):
    await mediux_account.start()
    world.mediux.approve(denied=True)
    await _until(lambda: mediux_account.status()["pending"] is None)
    assert mediux_account.status()["error"] == "Not approved on MediUX"
    await mediux_account.start()
    world.mediux.approve()
    await _until(lambda: mediux_account.status()["connected"])
    refresh = settings.get("mediux_account")["refresh_token"]
    await mediux_account.sign_out()
    assert world.mediux.revoked == [refresh]
    assert settings.get("mediux_account") == {} and not mediux_account.status()["connected"]
    assert await mediux_account.refresh_follows() is None  # not signed in: nothing read


@pytest.fixture
def client(world):
    from app import config
    from app.main import create_app

    config.SCHEDULER = False

    with TestClient(create_app(), headers={"X-Programarr": "1"}) as test_client:
        yield test_client


def test_account_routes(client, world):
    assert client.get("/api/mediux/account").json()["connected"] is False
    started = client.post("/api/mediux/account/sign-in").json()
    assert started["pending"]["user_code"]
    world.mediux.approve()
    end = time.time() + 5
    while time.time() < end and not client.get("/api/mediux/account").json()["connected"]:
        time.sleep(0.02)
    account = client.get("/api/mediux/account").json()
    assert account["connected"] and account["username"] == "moviefan"
    assert client.get("/api/settings").json()["follows"]["at"]
    world.mediux.relationships = [("follow", "later")]
    assert client.post("/api/mediux/follows/refresh").json()["follow"] == ["later"]
    assert client.delete("/api/mediux/account").json()["connected"] is False
    assert client.post("/api/mediux/follows/refresh").status_code == 409


async def test_start_rejects_untrusted_verification_urls(world, monkeypatch):
    async def fake_post_auth(path, form):
        return 200, {
            "device_code": "dev-1",
            "user_code": "ABCD-1234",
            "verification_uri": "javascript:alert(1)",
            "verification_uri_complete": "https://evil.test/link?code=ABCD-1234",
            "expires_in": 300,
        }

    monkeypatch.setattr(mediux_account, "_post_auth", fake_post_auth)
    try:
        started = await mediux_account.start()
        assert started["pending"]["verification_uri"] == f"{settings.get('mediux_site')}/link"
        assert started["pending"]["verification_uri_complete"] is None
    finally:
        mediux_account.reset()


async def test_start_uses_canonical_https_fallback_for_legacy_http_site(world, monkeypatch):
    settings.set("mediux_site", "http://legacy.test")

    async def fake_post_auth(path, form):
        return 200, {
            "device_code": "dev-2",
            "user_code": "EFGH-5678",
            "expires_in": 300,
        }

    monkeypatch.setattr(mediux_account, "_post_auth", fake_post_auth)
    try:
        started = await mediux_account.start()
        assert started["pending"]["verification_uri"] == "https://mediux.io/link"
        assert started["pending"]["verification_uri_complete"] is None
    finally:
        mediux_account.reset()
