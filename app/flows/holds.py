"""Mirrors that would lose most of their titles at once keep them until the user agrees.

A source can answer without an error and still list far too little: a page with a new layout, a service that was set up
again, a library whose disk is missing. An incomplete result takes nothing out of a mirror, and such a result does not
either. The user looks at it and removes the titles on the page of the run, or the next good result settles it.
"""
from __future__ import annotations

from dataclasses import dataclass

SHOWN = 100  # names kept of the titles that would leave


@dataclass(frozen=True)
class Hold:
    key: str  # the collection, playlist or list; the same in every run
    title: str
    before: int
    after: int
    leaving: list[str]  # names of the titles that would leave, the first SHOWN
    count: int  # how many would leave

    @property
    def reason(self) -> str:
        return reason(self.before, self.after)


def reason(before: int, after: int) -> str:
    return f"{after} {'title' if after == 1 else 'titles'} instead of {before}"


def too_few(key: str, before: int, after: int, released: dict[str, int] | None) -> bool:
    """Whether a mirror with `before` titles would keep fewer than half of that number. Only the number counts: a chart
    with new titles throughout loses nothing. `released` has the number the user agreed to, by key."""
    agreed = min(before, (released or {}).get(key, before))
    return after * 2 < agreed


def hold(key: str, title: str, before: int, after: int, leaving: list[str]) -> Hold:
    return Hold(key, title, before, after, leaving[:SHOWN], len(leaving))
