"""Process-wide configuration from environment variables."""
from __future__ import annotations

import os
import secrets
import tempfile
from pathlib import Path

VERSION = "0.1.3"
APP_NAME = "Programarr"

DATA_DIR = Path(os.environ.get("PROGRAMARR_DATA_DIR", "/data")).resolve()
APP_PASSWORD = os.environ.get("APP_PASSWORD", "")
# APP_AUTH=off: no sign-in at all, only for a proxy in front with its own sign-in (e.g. Pangolin SSO).
APP_AUTH = os.environ.get("APP_AUTH", "")
LOG_LEVEL = os.environ.get("PROGRAMARR_LOG_LEVEL", "INFO").upper()
# TZ (e.g. Europe/Zurich) is read by the system itself: schedules and dates follow the container's time.
# The scheduler can be switched off for tests and the demo.
SCHEDULER = os.environ.get("PROGRAMARR_SCHEDULER", "1") not in ("0", "false", "no")


def auth_off() -> bool:
    return APP_AUTH.strip().lower() in ("off", "false", "no", "0", "none")


def password_missing() -> bool:
    """Sign-in is on, but no password is set: the app stays locked until there is one."""
    return not APP_PASSWORD and not auth_off()


def _int_env(name: str, default: int | None) -> int | None:
    value = os.environ.get(name, "").strip()
    if not value:
        return default
    try:
        return int(value, 0) if value.startswith("0") and len(value) > 1 else int(value)
    except ValueError:
        return default


# Owner of written poster files. The container normally runs as PUID/PGID
# already; these are applied explicitly when the process runs as root.
PUID = _int_env("PUID", None)
PGID = _int_env("PGID", None)
UMASK = os.environ.get("UMASK", "002")


def file_mode() -> int:
    try:
        mask = int(UMASK, 8)
    except ValueError:
        mask = 0o002
    return 0o666 & ~mask


def ensure_dirs() -> None:
    for sub in ("", "archive", "cache", "cache/thumbs", "cache/images", "logs", "uploads"):
        (DATA_DIR / sub).mkdir(parents=True, exist_ok=True)


def secret_key() -> str:
    """Session signing key, created once per data directory."""
    ensure_dirs()
    path = DATA_DIR / "secret.key"
    if path.exists():
        value = path.read_text().strip()
        if value:
            return value
    value = secrets.token_urlsafe(48)
    # mkstemp creates a file that only its owner can read, so the key is at no moment open to others.
    handle, temporary = tempfile.mkstemp(dir=DATA_DIR, prefix="secret.key.")
    try:
        with os.fdopen(handle, "w") as file:
            file.write(value)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return value


def set_data_dir(path: str | Path) -> None:
    """Used by tests and the demo to point the app at a temporary folder."""
    global DATA_DIR
    DATA_DIR = Path(path).resolve()
