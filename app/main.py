"""Programarr web application: JSON API, poster images and the web app (single-page app)."""
from __future__ import annotations

import logging
import logging.handlers
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import HTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.middleware.sessions import SessionMiddleware

from . import config, db, db_backup, lifecycle
from .web import auth, collections, flows, franchises, home, hooks, images, lists, overlays, posters, system

DIST_DIR = Path(__file__).resolve().parent / "web" / "dist"

# Paths reachable without signing in (when APP_PASSWORD is set). The web app itself
# loads freely and shows its sign-in page; only data needs a session.
PROTECTED = ("/api/", "/img/")
OPEN_API = ("/api/auth/", "/api/hooks/")
CHANGING = ("POST", "PUT", "PATCH", "DELETE")
RESTORE = "/api/database/restore"
# What works without a database, besides signing in: seeing the backups and restoring one.
RECOVERY = (("GET", "/api/database/backups"), ("POST", RESTORE))

NOT_BUILT = """<!doctype html><html lang="en"><meta charset="utf-8"><title>Programarr</title>
<body style="font-family:system-ui;background:#111827;color:#e5e7eb;padding:40px">
<h1>Programarr</h1><p>The web app is not built. Run <code>npm run build</code> in <code>frontend/</code>
or use the Docker image. The API is at <a style="color:#a5b4fc" href="/api/docs">/api/docs</a>.</p></body></html>"""


SESSION_COOKIE = "programarr_session"
MAX_BODY = 48 * 1024 * 1024  # an upload of 40 MB with room for the form around it
APP_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)
# FastAPI's /api/docs loads Swagger UI assets from jsdelivr and runs an inline bootstrap script.
DOCS_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "img-src 'self' data: https://fastapi.tiangolo.com; "
    "font-src 'self' data: https://cdn.jsdelivr.net; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'"
)
HSTS = "max-age=86400"


def _add_security_headers(request: Request, response) -> None:
    path = request.url.path
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("X-Frame-Options", "DENY")
    csp = DOCS_CSP if path == "/api/docs" or path.startswith("/api/docs/") else APP_CSP
    response.headers.setdefault("Content-Security-Policy", csp)
    if request.url.scheme == "https":
        response.headers.setdefault("Strict-Transport-Security", HSTS)



class CountRequests:
    """Tells lifecycle.requests which API requests are under way. The one that restores the database waits for the
    others, so it does not count itself."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/api/") or scope["path"] == RESTORE:
            await self.app(scope, receive, send)
            return
        async with lifecycle.requests.one():
            await self.app(scope, receive, send)


class SecureSessionCookie:
    """The session cookie only travels over https when the page came over https, directly or through a
    proxy in front (X-Forwarded-Proto from a trusted address). Over plain http in the home network it
    must stay usable, so a fixed https_only does not fit."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or scope.get("scheme") != "https":
            await self.app(scope, receive, send)
            return
        prefix = f"{SESSION_COOKIE}=".encode()

        async def send_secure(message) -> None:
            if message["type"] == "http.response.start":
                message = {**message, "headers": [
                    (name, value + b"; secure")
                    if name.lower() == b"set-cookie" and value.startswith(prefix) and b"secure" not in value.lower()
                    else (name, value)
                    for name, value in message.get("headers", [])
                ]}
            await send(message)

        await self.app(scope, receive, send_secure)


def setup_logging() -> None:
    root = logging.getLogger()
    if any(getattr(h, "_programarr", False) for h in root.handlers):
        return
    root.setLevel(config.LOG_LEVEL)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    stream = logging.StreamHandler()
    stream.setFormatter(formatter)
    stream._programarr = True  # type: ignore[attr-defined]
    root.addHandler(stream)
    try:
        file_handler = logging.handlers.RotatingFileHandler(
            config.DATA_DIR / "logs" / "programarr.log", maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
        file_handler.setFormatter(formatter)
        file_handler._programarr = True  # type: ignore[attr-defined]
        root.addHandler(file_handler)
    except OSError:
        pass
    logging.getLogger("httpx").setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(app: FastAPI):
    config.ensure_dirs()
    setup_logging()
    db_backup.reset()
    lifecycle.requests = lifecycle.Requests()
    await lifecycle.begin()
    logging.getLogger("programarr").info("Programarr %s started, data in %s", config.VERSION, config.DATA_DIR)
    if config.password_missing():
        logging.getLogger("programarr").warning("No APP_PASSWORD: the web app stays locked. %s.", auth.MISSING)
    yield
    await lifecycle.stop()


def _dist_file(path: str) -> Path | None:
    """A file of the built web app, never outside its folder."""
    if not path or not DIST_DIR.is_dir():
        return None
    target = (DIST_DIR / path).resolve()
    if target.is_file() and target.is_relative_to(DIST_DIR.resolve()):
        return target
    return None


def create_app() -> FastAPI:
    # Bodies above MAX_BODY end with 413 before they fill memory or disk (also when sent in chunks).
    app = FastAPI(title=config.APP_NAME, version=config.VERSION, docs_url="/api/docs", redoc_url=None,
                  openapi_url="/api/openapi.json", lifespan=lifespan, max_body_size=MAX_BODY)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        is_api = path.startswith("/api/")
        # Changes need a header a foreign web page cannot set without CORS (CSRF protection).
        if request.method in CHANGING and is_api and not path.startswith("/api/hooks/") \
                and request.headers.get("x-programarr") != "1":
            response = JSONResponse({"detail": "Missing header X-Programarr: 1"}, status_code=403)
            _add_security_headers(request, response)
            return response
        if path.startswith(PROTECTED) and not path.startswith(OPEN_API) and not auth.signed_in(request):
            detail = auth.MISSING if config.password_missing() else "Sign in required"
            response = JSONResponse({"detail": detail}, status_code=401)
            _add_security_headers(request, response)
            return response
        if db.problem and path.startswith(PROTECTED) and not path.startswith("/api/auth/") \
                and (request.method, path) not in RECOVERY:
            response = JSONResponse({"detail": "Programarr has no database it can use. Restore a backup."}, status_code=503)
            _add_security_headers(request, response)
            return response
        response = await call_next(request)
        _add_security_headers(request, response)
        if path.startswith("/assets/"):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response

    # Added after the guard, so the session is available inside it.
    app.add_middleware(SessionMiddleware, secret_key=config.secret_key(), session_cookie=SESSION_COOKIE,
                       max_age=30 * 86400, same_site="lax")
    app.add_middleware(SecureSessionCookie)  # outside the session middleware, to see its cookie
    app.add_middleware(CountRequests)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)

    @app.get("/health", include_in_schema=False)
    async def health():
        if db.problem:  # still 200: a proxy may not lead to a container that is not healthy, and the backups wait there
            return {"ok": False, "version": config.VERSION}
        db.get().scalar("SELECT 1")
        return {"ok": True, "version": config.VERSION}

    app.include_router(auth.router)
    app.include_router(system.router)
    app.include_router(posters.router)
    app.include_router(lists.router)
    app.include_router(flows.router)
    app.include_router(collections.router)
    app.include_router(franchises.router)
    app.include_router(home.router)
    app.include_router(overlays.router)
    app.include_router(hooks.router)
    app.include_router(images.router)

    @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def web_app(path: str):
        if path.startswith(("api/", "img/")) or path in ("api", "img"):
            raise HTTPException(404, "Not found")
        found = _dist_file(path)
        if found:
            return FileResponse(found)
        if path.startswith("assets/"):
            raise HTTPException(404, "Not found")
        index = _dist_file("index.html")
        if not index:
            return HTMLResponse(NOT_BUILT)
        # Every app route (/library, /item/123, …) gets the same page; the app routes in the browser.
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return app


app = create_app()
