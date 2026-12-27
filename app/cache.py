"""Short-lived cache for source answers (database) and preview images (disk)."""
from __future__ import annotations

import hashlib
import time
import uuid
from pathlib import Path
from typing import Any

from . import config, db


def get(key: str) -> Any | None:
    row = db.get().one("SELECT value, expires_at FROM cache WHERE key=?", (key,))
    if not row:
        return None
    if row["expires_at"] and row["expires_at"] < db.now():
        db.get().execute("DELETE FROM cache WHERE key=?", (key,))
        return None
    return db.loads(row["value"])


def get_many(keys: list[str]) -> dict[str, Any]:
    """Those of the keys that are there."""
    rows = db.get().query_in("SELECT key, value FROM cache WHERE expires_at >= ? AND key IN ({marks})", keys, [db.now()])
    return {row["key"]: db.loads(row["value"]) for row in rows}


def put(key: str, value: Any, ttl: int) -> None:
    db.get().upsert(
        "cache", ("key",), {"key": key, "value": db.dumps(value), "expires_at": db.now() + int(ttl)}
    )


def drop(prefix: str) -> None:
    db.get().execute("DELETE FROM cache WHERE key LIKE ?", (prefix.replace("%", "") + "%",))


def prune() -> None:
    db.get().execute("DELETE FROM cache WHERE expires_at < ?", (db.now(),))


def prune_images() -> None:
    """Cached images and thumbnails older than 14 days (thumbnails are made again on demand). Walks
    whole folders, so it runs in a worker thread."""
    limit = time.time() - 14 * 86400
    for name in ("images", "thumbs"):
        folder = config.DATA_DIR / "cache" / name
        if not folder.exists():
            continue
        for path in folder.iterdir():
            try:
                if path.stat().st_mtime < limit:
                    path.unlink()
            except OSError:
                pass


def _image_path(key: str) -> Path:
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()
    return config.DATA_DIR / "cache" / "images" / digest


def image_get(key: str) -> bytes | None:
    path = _image_path(key)
    try:
        return path.read_bytes()
    except OSError:
        return None


def image_put(key: str, data: bytes) -> None:
    path = _image_path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_file(path, data)


def write_file(path: Path, data: bytes) -> None:
    """Whole or not at all: written beside, then renamed over."""
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_bytes(data)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
