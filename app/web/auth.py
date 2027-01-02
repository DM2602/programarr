"""Password sign-in (APP_PASSWORD). Without a password the app stays locked, unless APP_AUTH=off leaves
access to a proxy in front with its own sign-in (e.g. Pangolin SSO)."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import logging
import math
import time
from collections import deque

from fastapi import APIRouter, HTTPException, Request, Response

from .. import config, db
from .schemas import AuthState, LoginBody

router = APIRouter(prefix="/api/auth", tags=["auth"])
log = logging.getLogger("programarr")

MISSING = "Set APP_PASSWORD, or APP_AUTH=off behind a proxy with its own sign-in"
KNOWN_COOKIE = "programarr_known"
KNOWN_MAX_AGE = 365 * 86400

LOGIN_WINDOW = 60.0  # seconds
LOGIN_IP_LIMIT = 5  # failed attempts per client IP per window
LOGIN_GLOBAL_LIMIT = 30  # failed attempts across all clients per window
LOGIN_MAX_IPS = 4096  # cap tracked IPs so spoofed/distributed floods cannot grow memory unbounded

_failures_by_ip: dict[str, deque[float]] = {}
_failures_global: deque[float] = deque()
_marks: dict[tuple[str, str], str] = {}


def _now() -> float:
    return time.monotonic()


def reset_rate_limit() -> None:
    """Clear recorded failed sign-in attempts (new app instance, tests)."""
    _failures_by_ip.clear()
    _failures_global.clear()


def _client_key(ip: str) -> str:
    """Group IPv6 addresses by /64 prefix so rotating host bits cannot multiply guesses."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip or "unknown"
    if addr.version == 6:
        return str(ipaddress.ip_network(f"{addr}/64", strict=False))
    return str(addr)


def _client_ip(request: Request) -> str:
    # Uvicorn's ProxyHeadersMiddleware rewrites client.host from X-Forwarded-For only for TRUSTED_PROXIES
    # (loopback by default), or for an explicit proxy configured via FORWARDED_ALLOW_IPS.
    raw = request.client.host if request.client and request.client.host else "unknown"
    return _client_key(raw)


def _prune(timestamps: deque[float], cutoff: float) -> None:
    while timestamps and timestamps[0] <= cutoff:
        timestamps.popleft()


def _retry_after(ip: str, now: float, *, skip_global: bool = False) -> int | None:
    """Seconds until the next attempt is allowed if the per-IP or global window is full, else None."""
    cutoff = now - LOGIN_WINDOW
    _prune(_failures_global, cutoff)
    waits: list[float] = []
    if not skip_global and len(_failures_global) >= LOGIN_GLOBAL_LIMIT:
        waits.append(_failures_global[0] + LOGIN_WINDOW - now)
    ip_failures = _failures_by_ip.get(ip)
    if ip_failures is not None:
        _prune(ip_failures, cutoff)
        if not ip_failures:
            del _failures_by_ip[ip]
        elif len(ip_failures) >= LOGIN_IP_LIMIT:
            waits.append(ip_failures[0] + LOGIN_WINDOW - now)
    if not waits:
        return None
    return max(1, math.ceil(max(waits)))


def _record_failure(ip: str, now: float) -> None:
    cutoff = now - LOGIN_WINDOW
    _prune(_failures_global, cutoff)
    _failures_global.append(now)
    if ip not in _failures_by_ip and len(_failures_by_ip) >= LOGIN_MAX_IPS:
        for key in list(_failures_by_ip):
            _prune(_failures_by_ip[key], cutoff)
            if not _failures_by_ip[key]:
                del _failures_by_ip[key]
        while len(_failures_by_ip) >= LOGIN_MAX_IPS:
            _failures_by_ip.pop(next(iter(_failures_by_ip)))
    bucket = _failures_by_ip.setdefault(ip, deque())
    _prune(bucket, cutoff)
    bucket.append(now)
    if len(bucket) == LOGIN_IP_LIMIT:
        log.warning("Sign-in rate limit reached for %s (%d failed attempts in %ds)", ip, LOGIN_IP_LIMIT, int(LOGIN_WINDOW))
    if len(_failures_global) == LOGIN_GLOBAL_LIMIT:
        log.warning("Global sign-in rate limit reached (%d failed attempts in %ds)", LOGIN_GLOBAL_LIMIT, int(LOGIN_WINDOW))


def _password_mark() -> str:
    """What a session remembers of the password: a new password signs every browser out. Keyed with
    the secret key, as the cookie can be read (only not changed) by whoever holds it."""
    key = (str(config.DATA_DIR), config.APP_PASSWORD)
    if key not in _marks:
        _marks[key] = hmac.new(config.secret_key().encode(), key[1].encode(), hashlib.sha256).hexdigest()[:32]
    return _marks[key]


def _known_mark() -> str:
    return hmac.new(config.secret_key().encode(), f"known:{_password_mark()}".encode(), hashlib.sha256).hexdigest()[:32]


def _known_browser(request: Request) -> bool:
    cookie = request.cookies.get(KNOWN_COOKIE)
    return isinstance(cookie, str) and hmac.compare_digest(cookie, _known_mark())


def signed_in(request: Request) -> bool:
    if config.APP_PASSWORD:
        mark = request.session.get("auth")
        return isinstance(mark, str) and hmac.compare_digest(mark, _password_mark())
    return config.auth_off()


def _state(request: Request) -> AuthState:
    return AuthState(password_required=not config.auth_off() or bool(config.APP_PASSWORD),
                     password_missing=config.password_missing(), signed_in=signed_in(request),
                     recovery=db.problem is not None, version=config.VERSION)


@router.get("/state", response_model=AuthState)
async def state(request: Request):
    return _state(request)


@router.post("/login", response_model=AuthState)
async def login(request: Request, response: Response, body: LoginBody):
    if config.password_missing():
        raise HTTPException(403, MISSING)
    if not config.APP_PASSWORD:
        return _state(request)
    ip = _client_ip(request)
    now = _now()
    wait = _retry_after(ip, now, skip_global=_known_browser(request))
    if wait is not None:
        unit = "second" if wait == 1 else "seconds"
        raise HTTPException(
            429,
            f"Too many failed sign-in attempts. Try again in {wait} {unit}.",
            headers={"Retry-After": str(wait)},
        )
    if not hmac.compare_digest(body.password.encode(), config.APP_PASSWORD.encode()):
        # Record synchronously before sleeping so concurrent requests cannot bypass the limit.
        _record_failure(ip, now)
        await asyncio.sleep(0.6)  # slows down guessing
        raise HTTPException(401, "Incorrect password")
    _failures_by_ip.pop(ip, None)
    request.session["auth"] = _password_mark()
    response.set_cookie(
        KNOWN_COOKIE,
        _known_mark(),
        max_age=KNOWN_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
    )
    return _state(request)


@router.post("/logout", response_model=AuthState)
async def logout(request: Request):
    request.session.clear()
    return _state(request)
