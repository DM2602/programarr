"""The services Programarr can use besides Plex. Each has a switch under Settings: switched off, its details
stay saved and nothing asks it (only an image chosen before still loads)."""
from __future__ import annotations

from typing import NamedTuple

from . import settings


class Service(NamedTuple):
    label: str
    page: str  # where it is under Settings
    needs: tuple[str, ...] = ()  # the settings it does not work without


SERVICES = {
    "mediux": Service("MediUX", "Sources"),
    "tpdb": Service("ThePosterDB", "Sources"),  # sets show without an account, downloads need one
    "tmdb": Service("TMDB", "Sources", ("tmdb_key",)),
    "fanart": Service("fanart.tv", "Sources", ("fanart_key",)),
    "tvmaze": Service("TVmaze", "Sources"),
    "flaresolverr": Service("FlareSolverr", "Sources", ("flaresolverr_url",)),
    "mdblist": Service("MDBList", "Lists", ("mdblist_key",)),
    "trakt": Service("Trakt", "Lists", ("trakt_client_id",)),
    "flixpatrol": Service("FlixPatrol", "Lists"),
    "imdb": Service("IMDb", "Lists"),
    "letterboxd": Service("Letterboxd", "Lists"),
    "radarr": Service("Radarr", "Services", ("radarr_url", "radarr_key")),
    "sonarr": Service("Sonarr", "Services", ("sonarr_url", "sonarr_key")),
    "tautulli": Service("Tautulli", "Services", ("tautulli_url", "tautulli_key")),
    "tracearr": Service("Tracearr", "Services", ("tracearr_url", "tracearr_key")),
    "discord": Service("Discord", "Notifications", ("discord_webhook",)),
}
SWITCHES = {f"{name}_enabled": name for name in SERVICES}  # the settings behind the switches


def enabled(name: str) -> bool:
    """The switch. Nobody used it yet (None): on once something is filled in, as before there were switches."""
    chosen = settings.get(f"{name}_enabled")
    return any(settings.get(key) for key in SERVICES[name].needs) if chosen is None else chosen


def _filled_in(name: str) -> bool:
    return all(settings.get(key) for key in SERVICES[name].needs)


def ready(name: str) -> bool:
    """Switched on, with everything the service needs."""
    return enabled(name) and _filled_in(name)


def missing(name: str) -> str | None:
    """What to do before the service can be used; None once it is ready."""
    if ready(name):
        return None
    service = SERVICES[name]
    return f"{'Turn on' if _filled_in(name) else 'Set up'} {service.label} under Settings › {service.page}"
