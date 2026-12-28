"""Discord messages (webhook), with the poster attached as image."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
from pathlib import Path

import httpx

from . import http, imaging, services, settings
from .config import APP_NAME
from .util import safe_http_url

AVATAR = Path(__file__).parent / "assets" / "avatar.png"
WEBHOOK_PATH = re.compile(r"^/api(/v\d+)?/webhooks/\d+/[\w-]+$")
DISCORD_HOSTS = frozenset({"discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com"})


def is_discord_webhook(url: str | None) -> bool:
    """True only for an HTTPS Discord webhook URL (plus discord.test when using a test transport)."""
    cleaned = safe_http_url(url)
    if not cleaned:
        return False
    parsed = httpx.URL(cleaned)
    if parsed.scheme != "https":
        return False
    allowed = DISCORD_HOSTS | ({"discord.test"} if http._transport is not None else set())
    if parsed.host not in allowed or parsed.port not in (None, 443):
        return False
    return bool(WEBHOOK_PATH.match(parsed.path))

COLORS = {
    "auto": 0x3FA36B,
    "season": 0x3FA36B,
    "waiting": 0xE0A43A,
    "review": 0xE0A43A,
    "set_changed": 0x4F8FD6,
    "detect": 0x4F8FD6,
    "error": 0xD0533F,
    "flow": 0x6366F1,
    "flow_dry": 0x8A8F98,
    "collection": 0x3FA36B,
    "franchise": 0x3FA36B,
    "test": 0x8A8F98,
}


async def set_avatar(url: str) -> bool:
    """Gives the webhook Programarr's mark as picture. A message can only name a picture by a public
    address, which Programarr does not have, so the webhook itself gets it (once per webhook URL)."""
    if not is_discord_webhook(url):
        return False
    parsed = httpx.URL(url.strip())
    data = "data:image/png;base64," + base64.b64encode(AVATAR.read_bytes()).decode()
    try:
        async with http.client(timeout=15.0, origin=url.strip(), follow_redirects=False) as client:
            response = await client.patch(str(parsed.copy_with(query=None)), json={"avatar": data})
    except (httpx.HTTPError, http.RedirectRefused):
        return False
    return response.status_code < 300


async def _ensure_avatar(url: str) -> None:
    mark = hashlib.sha1(url.encode()).hexdigest()[:16]
    if settings.get("discord_avatar_for") != mark and await set_avatar(url):
        settings.set("discord_avatar_for", mark)


async def send(kind: str, title: str, description: str = "", image: bytes | None = None,
               item_key: str | None = None, fields: list[tuple[str, str]] | None = None,
               webhook: str | None = None, path: str | None = None) -> bool:
    url = webhook or (settings.get("discord_webhook") if services.ready("discord") else None)
    if not url or not is_discord_webhook(url):
        return False
    url = url.strip()
    if kind != "test" and not settings.get("discord_events").get(kind, True):
        return False
    await _ensure_avatar(url)
    embed: dict = {
        "title": title[:250],
        "description": description[:3500],
        "color": COLORS.get(kind, 0x8A8F98),
        "footer": {"text": APP_NAME},
    }
    base = (settings.get("base_url") or "").rstrip("/")
    if base and item_key:
        embed["url"] = f"{base}/item/{item_key}"
    elif base and path:
        embed["url"] = f"{base}{path}"
    if fields:
        embed["fields"] = [{"name": name[:250], "value": value[:1000] or "–", "inline": True} for name, value in fields]
    files = None
    if image:
        try:
            thumb = await asyncio.to_thread(imaging.thumbnail, image, 300)  # posters can be large
            files = {"files[0]": ("poster.jpg", thumb, "image/jpeg")}
            embed["thumbnail"] = {"url": "attachment://poster.jpg"}
        except imaging.ImageError:
            files = None
    payload = {"username": APP_NAME, "embeds": [embed]}
    async with http.client(timeout=20.0, origin=url, follow_redirects=False) as client:
        for attempt in range(2):
            try:
                if files:
                    response = await client.post(url, data={"payload_json": json.dumps(payload)}, files=files)
                else:
                    response = await client.post(url, json=payload)
            except (httpx.HTTPError, http.RedirectRefused):
                return False
            if response.status_code == 429 and attempt == 0:
                try:
                    answer = response.json()
                except ValueError:
                    answer = None
                asked = answer.get("retry_after") if isinstance(answer, dict) else None
                await asyncio.sleep(http.retry_after(asked, default=2.0))
                continue
            return response.status_code < 300
    return False
