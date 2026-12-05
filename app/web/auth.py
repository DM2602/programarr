"""Password sign-in (APP_PASSWORD). Without a password the app stays locked, unless APP_AUTH=off leaves
access to a proxy in front with its own sign-in (e.g. Pangolin SSO)."""
from __future__ import annotations

import asyncio
import hmac

from fastapi import APIRouter, HTTPException, Request

from .. import config
from .schemas import AuthState, LoginBody

router = APIRouter(prefix="/api/auth", tags=["auth"])


MISSING = "Set APP_PASSWORD, or APP_AUTH=off behind a proxy with its own sign-in"


def signed_in(request: Request) -> bool:
    if config.APP_PASSWORD:
        return request.session.get("auth") == "ok"
    return config.auth_off()


def _state(request: Request) -> AuthState:
    return AuthState(password_required=not config.auth_off() or bool(config.APP_PASSWORD),
                     password_missing=config.password_missing(), signed_in=signed_in(request),
                     version=config.VERSION)


@router.get("/state", response_model=AuthState)
async def state(request: Request):
    return _state(request)


@router.post("/login", response_model=AuthState)
async def login(request: Request, body: LoginBody):
    if config.password_missing():
        raise HTTPException(403, MISSING)
    if not config.APP_PASSWORD:
        return _state(request)
    if not hmac.compare_digest(body.password.encode(), config.APP_PASSWORD.encode()):
        await asyncio.sleep(0.6)  # slows down guessing
        raise HTTPException(401, "Incorrect password")
    request.session["auth"] = "ok"
    return _state(request)


@router.post("/logout", response_model=AuthState)
async def logout(request: Request):
    request.session.clear()
    return _state(request)
