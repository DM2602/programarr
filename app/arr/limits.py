"""What holds for all flows together when they add titles to Radarr and Sonarr: room on the disk, and titles a day."""
from __future__ import annotations

from datetime import date

from .. import notify, settings
from . import library
from .client import label

GB = 1024 ** 3  # as Radarr, Sonarr and the web app count


async def no_room(service: str, folder: str) -> str:
    """Why this root folder takes no new titles now, empty when it does. Not knowing the free space is no permission."""
    minimum = settings.get("arr_min_free_gb")
    if not minimum:
        return ""
    free = await library.free_space(service, folder)
    if free is None:
        return f"Free space in {folder} unknown, minimum {minimum} GB"
    return f"{free // GB} GB free in {folder}, minimum {minimum} GB" if free < minimum * GB else ""


async def report(service: str, folder: str, problem: str) -> None:
    """Discord hears once that a root folder takes nothing, and again only after there was room. Until a message has
    arrived there, each run tries again."""
    key, known = f"{service}:{folder}", settings.get("arr_no_room")
    if problem and key not in known:
        if await notify.send("error", f"{label(service)}: no new titles", problem, path="/settings/services"):
            settings.set("arr_no_room", [*known, key])
    elif not problem and key in known:
        settings.set("arr_no_room", [entry for entry in known if entry != key])


class Day:
    """The titles flows may still add today, to Radarr and Sonarr together. A dry run counts its own on top, but only
    for itself. Each title is stored at once, so a run that breaks off afterwards counts as well."""

    def __init__(self, dry_run: bool):
        self.dry_run = dry_run
        self.planned = 0

    def full(self) -> int:
        """The limit when it is reached, else 0."""
        limit = settings.get("arr_daily_limit")
        return limit if limit and self._added() + self.planned >= limit else 0

    def add(self) -> None:
        if self.dry_run:
            self.planned += 1
        else:
            settings.set("arr_added", {"day": date.today().isoformat(), "count": self._added() + 1})

    @staticmethod
    def _added() -> int:
        stored = settings.get("arr_added")
        return int(stored.get("count") or 0) if stored.get("day") == date.today().isoformat() else 0
