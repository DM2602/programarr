"""Signing in to MediUX, for the designers the account follows and hides (read the way AURA 1.0 does).

MediUX shows follows and hides only to apps signed in to the account. Programarr is registered at MediUX
as an app with the device flow: Programarr asks for a code, the user approves it at mediux.io/link, and
Programarr gets an access token with a refresh token. Both are kept in the settings (never sent to the
web app). The refresh token changes with each use, so only one refresh runs at a time.

What the sign-in reads ends up in the setting mediux_follows, the same list the designer ranking uses.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from ... import http, settings
from ...util import event, safe_http_url
from . import mediux
from .base import SourceError

CLIENT_ID = "iMTiIKRXJjOSxVjrZuGdLfOiwqbnntkD"  # Programarr's app at MediUX: public, a device-flow client has no secret
CANONICAL_LINK = "https://mediux.io/link"
SCOPES = "relationships:read offline_access"
REFRESH_EARLY = 60  # seconds before it runs out, the access token is refreshed
PER_PAGE = 100  # relationships in one page, MediUX' maximum
MIN_POLL = 5.0  # the soonest Programarr asks again whether the code was approved (tests set it lower)

_pending: dict | None = None  # the code waiting for approval
_waiter: asyncio.Task | None = None
_last_error = ""
_token_lock: asyncio.Lock | None = None


def reset() -> None:
    """Forget a sign-in that waits (another database, tests)."""
    global _pending, _waiter, _last_error, _token_lock
    if _waiter and not _waiter.done():
        _waiter.cancel()
    _pending, _waiter, _last_error, _token_lock = None, None, "", None


def _lock() -> asyncio.Lock:
    global _token_lock
    if _token_lock is None:
        _token_lock = asyncio.Lock()
    return _token_lock


def _account() -> dict:
    return settings.get("mediux_account") or {}


def signed_in() -> bool:
    account = _account()
    return bool(account.get("refresh_token") or account.get("access_token")) and not account.get("needs_reconnect")


def status() -> dict:
    """The account Programarr is signed in to, and a sign-in waiting for approval."""
    account = _account()
    pending = dict(_pending) if _pending else None
    if pending and pending["expires_at"] <= time.time():
        pending = None
    return {
        "connected": bool(account) and not account.get("needs_reconnect"),
        "username": account.get("username") or None,
        "connected_at": account.get("connected_at") or None,
        "needs_reconnect": bool(account.get("needs_reconnect")),
        "pending": pending,
        "error": _last_error or None,
    }


# -- requests ------------------------------------------------------------------------------
async def _post_auth(path: str, form: dict[str, str]) -> tuple[int, dict]:
    """A form to MediUX' sign-in routes; the reply also when it is an OAuth error."""
    await mediux._wait_for_pause()
    api_base = mediux._api()
    try:
        async with http.client(timeout=30.0, origin=api_base) as client:
            response = await client.post(f"{api_base}{path}", data=form, headers={"Accept": "application/json"})
    except httpx.HTTPError as exc:
        raise SourceError(f"Cannot reach MediUX: {exc.__class__.__name__}") from exc
    except http.RedirectRefused as exc:
        raise SourceError(f"MediUX {exc}") from exc
    if response.status_code in (429, 503):
        raise mediux._paused(mediux._slow_down(response))
    try:
        body = response.json()
    except ValueError:
        body = {}
    if isinstance(body, dict) and isinstance(body.get("data"), dict):  # the reply may come in the API's envelope
        body = body["data"]
    return response.status_code, body if isinstance(body, dict) else {}


def _oauth_error(status_code: int, body: dict) -> SourceError:
    if body.get("error_description"):
        return SourceError(f"MediUX: {body['error_description']}")
    if isinstance(body.get("error"), str):
        return SourceError(f"MediUX: {body['error']}")
    if isinstance(body.get("error"), dict) and body["error"].get("message"):
        return SourceError(f"MediUX: {body['error']['message']}")
    return SourceError(f"MediUX returned {status_code}")


async def _account_request(path: str, token: str) -> tuple[int, Any, dict]:
    """GET with the access token: status, data and meta. Answers for the account are not cached."""
    await mediux._wait_for_pause()
    api_base = mediux._api()
    try:
        async with http.client(timeout=60.0, origin=api_base) as client:
            response = await client.get(f"{api_base}{path}", headers={
                "Accept": "application/json", "Authorization": f"Bearer {token}"})
    except httpx.HTTPError as exc:
        raise SourceError(f"Cannot reach MediUX: {exc.__class__.__name__}") from exc
    except http.RedirectRefused as exc:
        raise SourceError(f"MediUX {exc}") from exc
    if response.status_code in (429, 503):
        raise mediux._paused(mediux._slow_down(response))
    if response.status_code == 401:
        return 401, None, {}
    if response.status_code >= 400:
        raise mediux._error(response)
    try:
        payload = response.json()
    except ValueError as exc:
        raise SourceError("Unexpected response from MediUX") from exc
    if not isinstance(payload, dict) or "data" not in payload:
        raise SourceError("Unexpected response from MediUX")
    return response.status_code, payload["data"], payload.get("meta") or {}


def _expires(token: dict) -> float:
    seconds = token.get("expires_in")
    return time.time() + (float(seconds) if isinstance(seconds, (int, float)) and seconds > 0 else 3600.0)


def _mediux_link(value: Any) -> str | None:
    """Accept only https links on MediUX's own host for device-flow approval."""
    url = safe_http_url(str(value) if value else None)
    if not url:
        return None
    parts = urlsplit(url)
    site_host = (urlsplit(mediux._site()).hostname or "").lower()
    allowed = {host for host in (site_host, "mediux.io", "www.mediux.io") if host}
    if parts.scheme.lower() != "https" or (parts.hostname or "").lower() not in allowed:
        return None
    return url


# -- sign in ---------------------------------------------------------------------------------
async def start() -> dict:
    """Ask MediUX for a code to approve at mediux.io/link and wait for the approval in the background."""
    global _pending, _waiter, _last_error
    code_status, code = await _post_auth("/api/auth/device/code", {
        "client_id": CLIENT_ID, "scope": SCOPES, "resource": mediux._api()})
    if code_status >= 400:
        raise _oauth_error(code_status, code)
    if not code.get("device_code") or not code.get("user_code"):
        raise SourceError("MediUX sent no sign-in code")
    expires_in = code.get("expires_in") if isinstance(code.get("expires_in"), (int, float)) else 900
    fallback = _mediux_link(f"{mediux._site()}/link") or CANONICAL_LINK
    pending = {
        "user_code": str(code["user_code"]),
        "verification_uri": _mediux_link(code.get("verification_uri")) or fallback,
        "verification_uri_complete": _mediux_link(code.get("verification_uri_complete")),
        "expires_at": int(time.time() + expires_in),
    }
    if _waiter and not _waiter.done():
        _waiter.cancel()
    _pending, _last_error = pending, ""
    interval = code.get("interval") if isinstance(code.get("interval"), (int, float)) else 5
    _waiter = asyncio.get_running_loop().create_task(_wait_for_approval(str(code["device_code"]), float(interval), pending))
    return status()


def _finish(pending: dict, failure: str = "") -> None:
    """End the sign-in, unless a newer one started."""
    global _pending, _last_error
    if _pending is pending:
        _pending, _last_error = None, failure


async def _wait_for_approval(device_code: str, interval: float, pending: dict) -> None:
    interval = max(interval, MIN_POLL)
    try:
        while True:
            await asyncio.sleep(interval)
            if time.time() >= pending["expires_at"]:
                _finish(pending, "The code ran out before it was approved")
                return
            try:
                code_status, token = await _post_auth("/api/auth/oauth2/token", {
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code", "device_code": device_code,
                    "client_id": CLIENT_ID, "resource": mediux._api()})
            except SourceError:
                continue  # MediUX not reached or busy: ask again
            error = token.get("error") if isinstance(token.get("error"), str) else ""
            if error == "authorization_pending":
                continue
            if error == "slow_down":
                interval += 5
                continue
            if error == "access_denied":
                _finish(pending, "Not approved on MediUX")
                return
            if error == "expired_token":
                _finish(pending, "The code ran out before it was approved")
                return
            if code_status >= 400 or not token.get("access_token"):
                _finish(pending, str(_oauth_error(code_status, token)))
                return
            try:
                await _connect(token)
            except SourceError as exc:
                _finish(pending, str(exc))
                return
            _finish(pending)
            return
    except Exception as exc:  # noqa: BLE001 - the sign-in ends with a message instead of a dead task
        _finish(pending, f"Sign-in failed: {exc}")


async def _connect(token: dict) -> None:
    status_code, account, _ = await _account_request("/account", token["access_token"])
    if status_code == 401 or not isinstance(account, dict):
        raise SourceError("MediUX did not accept the sign-in")
    avatar = account.get("avatar")
    async with _lock():
        settings.set("mediux_account", {
            "user_id": account.get("id"),
            "username": account.get("username"),
            "avatar": avatar.get("id") if isinstance(avatar, dict) else None,
            "scopes": account.get("scopes") or [],
            "access_token": token["access_token"],
            "access_expires": _expires(token),
            "refresh_token": token.get("refresh_token") or "",
            "connected_at": int(time.time()),
            "needs_reconnect": False,
        })
    event("info", "mediux", f"Signed in to MediUX as {account.get('username')}")
    try:
        await refresh_follows()
    except SourceError as exc:
        event("warning", "mediux", f"Cannot read followed designers: {exc}")


async def sign_out() -> None:
    """Stop a sign-in that waits and sign out; MediUX forgets the sign-in when it can be reached.
    The designers read last stay (as of when they were read)."""
    global _pending, _waiter, _last_error
    if _waiter and not _waiter.done():
        _waiter.cancel()
    _pending, _waiter, _last_error = None, None, ""
    async with _lock():
        account = _account()
        if not account:
            return
        if account.get("refresh_token"):
            try:
                await _post_auth("/api/auth/oauth2/revoke", {
                    "token": account["refresh_token"], "token_type_hint": "refresh_token", "client_id": CLIENT_ID})
            except SourceError:
                pass
        settings.set("mediux_account", {})
    event("info", "mediux", "Signed out of MediUX")


# -- tokens and reading ---------------------------------------------------------------------
async def _access_token(force: bool = False) -> str | None:
    """A working access token, refreshed when it runs out; None when not signed in."""
    async with _lock():
        account = _account()
        if not account or account.get("needs_reconnect"):
            return None
        if not force and account.get("access_token") and account.get("access_expires", 0) - time.time() > REFRESH_EARLY:
            return account["access_token"]
        code_status, token = await _post_auth("/api/auth/oauth2/token", {
            "grant_type": "refresh_token", "refresh_token": account.get("refresh_token") or "",
            "client_id": CLIENT_ID, "resource": mediux._api()})
        if code_status >= 400 or not token.get("access_token"):
            if token.get("error") in ("invalid_grant", "invalid_client") or code_status in (400, 401) \
                    or not account.get("refresh_token"):
                # MediUX no longer takes the refresh token: sign in again, not tried again
                account["needs_reconnect"] = True
                settings.set("mediux_account", account)
                event("warning", "mediux", "MediUX ended the sign-in. Sign in again under Settings › Sources.")
                return None
            raise _oauth_error(code_status, token)
        account["access_token"], account["access_expires"] = token["access_token"], _expires(token)
        if token.get("refresh_token"):  # changes with each use
            account["refresh_token"] = token["refresh_token"]
        settings.set("mediux_account", account)
        return account["access_token"]


async def _get_signed_in(path: str) -> tuple[Any, dict] | None:
    """Data and meta of a path that needs the account; None when not signed in."""
    token = await _access_token()
    if token is None:
        return None
    status_code, data, meta = await _account_request(path, token)
    if status_code == 401:  # MediUX may end a token early
        token = await _access_token(force=True)
        if token is None:
            return None
        status_code, data, meta = await _account_request(path, token)
        if status_code == 401:
            raise SourceError("MediUX did not accept the sign-in")
    return data, meta


async def refresh_follows() -> int | None:
    """Read the designers the account follows and hides into mediux_follows; None when not signed in."""
    follow: list[str] = []
    hide: list[str] = []
    after = ""
    for _ in range(100):  # 10 000 relationships at most
        query = f"/relationships?limit={PER_PAGE}" + (f"&after={quote(after, safe='')}" if after else "")
        read = await _get_signed_in(query)
        if read is None:
            return None
        page, meta = read
        if not isinstance(page, list):
            raise SourceError("Unexpected response from MediUX")
        for relationship in page:
            target = relationship.get("target") if isinstance(relationship, dict) else None
            name = target.get("username") if isinstance(target, dict) else None
            if not name:
                continue
            if relationship.get("kind") == "follow":
                follow.append(str(name))
            elif relationship.get("kind") == "hide":
                hide.append(str(name))
        after = str(meta.get("nextCursor") or "")
        if not after or not page:
            break
    settings.set("mediux_follows", {"follow": follow, "hide": hide, "at": int(time.time())})
    return len(follow) + len(hide)
