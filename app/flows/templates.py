"""Editable flows for Kometa's default award collections, one chain per collection."""
from __future__ import annotations

from ..lists.awards import EVENTS, HIGHLIGHTS

CEREMONIES = 5  # Kometa keeps the last five ceremonies

# key: (flow name, library type, short description, presets for the all-time collections)
TEMPLATES: dict[str, tuple[str, str, str, list[str]]] = {
    "oscars": ("Oscars", "movie", "Best picture and best director winners, winners of the last five ceremonies",
               ["picture", "director"]),
    "golden": ("Golden Globes", "movie", "Best picture and best director winners, winners of the last five ceremonies",
               ["picture", "director"]),
    "emmys": ("Emmys", "show", "Best series winners, winners of the last five ceremonies", ["series"]),
}


for event in ("bafta", "cesar", "choice", "spirit"):
    TEMPLATES[event] = (EVENTS[event][0], "movie", "Best film winners, winners of the last five ceremonies",
                        ["picture"])
for event, (title, _, _) in HIGHLIGHTS.items():
    TEMPLATES[event] = (EVENTS[event][0], "movie", f"{title}, winners of the last five ceremonies", ["highlight"])


class TemplateError(ValueError):
    """The template cannot be used yet; the message is for the UI."""


def infos() -> list[dict]:
    return [{"key": key, "name": name, "description": description, "library": kind}
            for key, (name, kind, description, _) in TEMPLATES.items()]


def _source(event: str, **values) -> dict:
    return {"event": event, "editions": "all", "back": None, "year": None, "categories": "all", "words": [],
            "result": "winners", **values}


def build(key: str) -> tuple[str, dict, str]:
    """Name, graph and schedule of the flow; raises TemplateError without a library of the right type."""
    from ..posters import library as poster_library

    if key not in TEMPLATES:
        raise TemplateError("Unknown template")
    name, kind, _, presets = TEMPLATES[key]
    lib = next((lib for lib in poster_library.libraries(enabled_only=True) if lib["type"] == kind), None)
    if lib is None:
        raise TemplateError(f"Select a {'movie' if kind == 'movie' else 'TV'} library under Settings › Plex")
    sources = [_source(key, categories=preset) for preset in presets]
    sources += [_source(key, editions="latest")]
    sources += [_source(key, editions="before", back=back) for back in range(1, CEREMONIES)]
    nodes: list[dict] = []
    edges: list[dict] = []
    for index, config in enumerate(sources, start=1):
        y = (index - 1) * 170
        nodes.append({"id": f"awards-{index}", "type": "awards", "config": config, "position": {"x": 0, "y": y}})
        nodes.append({"id": f"collection-{index}", "type": "collection", "position": {"x": 360, "y": y},
                      "config": {"library": lib["key"], "name": "{list}", "sync": "mirror", "order": "release",
                                 "limit": None}})
        edges.append({"source": f"awards-{index}", "port": "out", "target": f"collection-{index}"})
    return name, {"nodes": nodes, "edges": edges}, "every:1d"
