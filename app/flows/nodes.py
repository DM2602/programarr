"""Node types: sources (the list adapters and a Plex library), filters with their ports, and the outputs
Radarr, Sonarr, MDBList, Plex collections and playlists.

Each type has a form (fields), checks its settings (clean) and describes them in one line (summary).
Filters send every title to exactly one port.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, ClassVar, NamedTuple

from .. import db, languages, services, settings
from ..arr.library import TAG, clean_tag, profile_name
from ..collections import store as collection_store
from ..lists import runs
from ..lists.base import Adapter, Field, SourceError, clean_values
from ..lists.mdblist import list_ref
from ..plex import RESOLUTIONS, MovieState, Version
from ..plex_values import KINDS, studio_id
from .codes import COUNTRIES, GENRE_NAMES, GENRES, LANGUAGES, genre_ids


class ConfigError(Exception):
    """A node's settings are incomplete or wrong; the message is meant for the form."""


@dataclass
class Port:
    key: str
    label: str


class PlexItem(NamedTuple):
    """One copy of a title in Plex."""
    library: str
    key: str


@dataclass
class Title:
    """One title on its way through a flow."""
    media_id: int
    media: dict
    rank: int | None = None
    in_plex: bool | None = None
    copies: tuple[PlexItem, ...] = ()  # where a Plex library source found it
    movie: MovieState | None = None  # only for the filters on a Plex library, which take no title without it
    files: dict[str, tuple[Version, ...]] = field(default_factory=dict)  # the versions of each copy, likewise
    picked: frozenset[str] = frozenset()  # the copies that met the filters so far, where they told copies apart


def by_rank(titles: list[Title]) -> list[Title]:
    """Best list position first, so a limit keeps the top titles; titles without one (a Plex library) by name."""
    return sorted(titles, key=lambda title: (title.rank is None, title.rank or 0, (title.media.get("title") or "").lower()))


@dataclass
class Verdict:
    port: str
    detail: str = ""


MATCH = [Port("match", "Match"), Port("no_match", "No match")]


class NodeType:
    key: ClassVar[str] = ""
    label: ClassVar[str] = ""
    category: ClassVar[str] = ""  # source | filter | output
    inputs: ClassVar[bool] = True
    ports: ClassVar[list[Port]] = []
    fields: ClassVar[list[Field]] = []
    hint: ClassVar[str | None] = None  # a short line above the settings

    def missing(self) -> str | None:
        """What has to be set up first, or None."""
        return None

    def check_sources(self, sources: list[tuple[NodeType, dict | None]]) -> str | None:
        """What is wrong with the sources whose titles reach this node, or None. Each comes with its checked
        settings, None while they have problems of their own."""
        return None

    def clean(self, config: dict) -> dict:
        return clean_values(self.fields, config or {}, ConfigError)

    def summary(self, config: dict) -> str:
        return self.label

    def ports_for(self, config: dict) -> list[Port]:
        """The outputs with checked settings (a filter's outputs can depend on them)."""
        return list(self.ports)

    def raw_ports(self, config: dict | None) -> list[Port]:
        """The outputs for settings that may not pass their checks, so connections stay while editing."""
        return list(self.ports)

    def info(self) -> dict:
        return {
            "type": self.key,
            "label": self.label,
            "category": self.category,
            "inputs": self.inputs,
            "ports": [{"key": port.key, "label": port.label} for port in self.ports],
            "fields": [spec.as_dict() for spec in self.fields],
            "hint": self.hint,
            "missing": self.missing(),
        }


# -- sources ----------------------------------------------------------------------------------------

class SourceNode(NodeType):
    category: ClassVar[str] = "source"
    inputs: ClassVar[bool] = False
    ports: ClassVar[list[Port]] = [Port("out", "Titles")]

    def __init__(self, adapter: Adapter):
        self.adapter = adapter
        self.key = adapter.key  # type: ignore[misc]
        self.label = adapter.label  # type: ignore[misc]
        self.fields = adapter.fields  # type: ignore[misc]

    def missing(self) -> str | None:
        return self.adapter.missing()

    def clean(self, config: dict) -> dict:
        try:
            return self.adapter.clean(config or {})
        except SourceError as exc:
            raise ConfigError(str(exc)) from exc

    def summary(self, config: dict) -> str:
        return self.adapter.describe(config)


def _library(key: str) -> dict | None:
    return db.get().one("SELECT key, title, type, enabled FROM libraries WHERE key=?", (str(key or ""),))


class PlexSource(NodeType):
    """Every title in one Plex library, for collections by genre, decade or rating."""
    key = "plex_library"
    label = "Plex library"
    category: ClassVar[str] = "source"
    inputs: ClassVar[bool] = False
    ports: ClassVar[list[Port]] = [Port("out", "Titles")]
    fields: ClassVar[list[Field]] = [Field("library", "Library", "select", default="", dynamic="plex.libraries")]

    def missing(self) -> str | None:
        if not (settings.get("plex_url") and settings.get("plex_token")):
            return "Set up Plex under Settings › Plex"
        return services.missing("tmdb")

    def clean(self, config: dict) -> dict:
        clean = super().clean(config)
        lib = _library(clean["library"])
        if lib is None or not lib["enabled"]:
            raise ConfigError("Library: select one of the libraries under Settings › Plex")
        clean["library"] = lib["key"]
        return clean

    def summary(self, config: dict) -> str:
        lib = _library(config.get("library"))
        return lib["title"] if lib else "Plex library"


ARR_MONITORED = [("any", "Any"), ("yes", "Monitored"), ("no", "Unmonitored")]
ARR_TAG_MODES = [("any", "Any"), ("has_any", "Has any of"), ("has_all", "Has all of"), ("none", "Has none of")]
RADARR_STATUSES = [
    ("released", "Released"),
    ("inCinemas", "In cinemas"),
    ("announced", "Announced"),
    ("tba", "TBA"),
    ("deleted", "Deleted"),
]
RADARR_FILES = [("any", "Any"), ("has_file", "Downloaded"), ("missing", "Missing")]
SONARR_STATUSES = [
    ("ended", "Ended"),
    ("continuing", "Continuing"),
    ("upcoming", "Upcoming"),
    ("deleted", "Deleted"),
]
SONARR_FILES = [
    ("any", "Any"),
    ("complete", "All episodes"),
    ("has_files", "Has files"),
    ("incomplete", "Missing episodes"),
    ("no_files", "No files"),
]
SONARR_SERIES_TYPES = [("standard", "Standard"), ("daily", "Daily"), ("anime", "Anime")]


def _norm_folder(path: str | None) -> str:
    text = str(path or "").strip()
    return text.rstrip("/\\") or text


class ArrSource(NodeType):
    """Movies from Radarr or shows from Sonarr, filtered before entering a flow."""
    category: ClassVar[str] = "source"
    inputs: ClassVar[bool] = False
    ports: ClassVar[list[Port]] = [Port("out", "Titles")]
    service: ClassVar[str] = ""
    kind: ClassVar[str] = ""
    status_labels: ClassVar[dict[str, str]] = {}
    file_labels: ClassVar[dict[str, str]] = {}
    all_label: ClassVar[str] = ""

    def missing(self) -> str | None:
        return services.missing(self.service) or services.missing("tmdb")

    def source_name(self, config: dict) -> str:
        return "Radarr" if self.service == "radarr" else "Sonarr"

    def clean(self, config: dict) -> dict:
        clean = super().clean(config)
        profile = clean.get("quality_profile")
        if profile in (None, ""):
            clean["quality_profile"] = None
        else:
            try:
                parsed = int(profile)
            except (TypeError, ValueError):
                raise ConfigError("Quality profile: select one") from None
            if parsed <= 0:
                raise ConfigError("Quality profile: select one")
            clean["quality_profile"] = parsed
        clean["root_folder"] = str(clean.get("root_folder") or "").strip()
        if clean["tags_mode"] == "any":
            clean["tags"] = []
        else:
            tags: list[str] = []
            for value in clean["tags"]:
                tag = clean_tag(value)
                if not TAG.match(tag):
                    raise ConfigError("Tags: use a–z, 0–9 and dashes")
                if tag not in tags:
                    tags.append(tag)
            if not tags:
                raise ConfigError("Tag names: add at least one")
            clean["tags"] = tags
        return clean

    def _matches_extra(self, config: dict, row: dict) -> bool:
        return True

    def matches(self, config: dict, row: dict, tag_ids: dict[str, int]) -> bool:
        if config["status"] and row["status"] not in config["status"]:
            return False
        if config["monitored"] == "yes" and not row["monitored"]:
            return False
        if config["monitored"] == "no" and row["monitored"]:
            return False
        if config["quality_profile"] is not None and row["quality_profile"] != config["quality_profile"]:
            return False
        if config["root_folder"] and _norm_folder(row["root_folder"]) != _norm_folder(config["root_folder"]):
            return False
        mode, wanted = config["tags_mode"], config["tags"]
        if mode != "any" and wanted:
            ids = [tag_ids.get(name) for name in wanted]
            if mode == "has_any" and not any(tid is not None and tid in row["tags"] for tid in ids):
                return False
            if mode == "has_all" and not all(tid is not None and tid in row["tags"] for tid in ids):
                return False
            if mode == "none" and not all(tid is None or tid not in row["tags"] for tid in ids):
                return False
        return self._matches_extra(config, row)

    def _summary_extra(self, config: dict) -> list[str]:
        return []

    def summary(self, config: dict) -> str:
        parts: list[str] = []
        statuses = config.get("status") or []
        if statuses:
            parts.append(" or ".join(self.status_labels.get(s, s) for s in statuses))
        files = config.get("files") or "any"
        if files != "any":
            parts.append(self.file_labels.get(files, files))
        monitored = config.get("monitored") or "any"
        if monitored == "yes":
            parts.append("Monitored")
        elif monitored == "no":
            parts.append("Unmonitored")
        parts.extend(self._summary_extra(config))
        profile = config.get("quality_profile")
        if profile not in (None, ""):
            parts.append(profile_name(self.service, profile) or f"Profile #{profile}")
        if config.get("root_folder"):
            parts.append(config["root_folder"])
        tags_mode, tags = config.get("tags_mode") or "any", config.get("tags") or []
        if tags_mode != "any" and tags:
            prefix = {"has_any": "tags", "has_all": "all tags", "none": "without tags"}[tags_mode]
            parts.append(f"{prefix} {', '.join(tags)}")
        return " · ".join(parts) if parts else self.all_label

    def detail(self, row: dict) -> str:
        return ""


class RadarrSource(ArrSource):
    """Movies from Radarr, optionally filtered by status, download state, monitoring, profile, folder or tags."""
    key = "radarr_library"
    label = "Radarr library"
    service = "radarr"
    kind = "movie"
    all_label = "All movies"
    status_labels = dict(RADARR_STATUSES)
    file_labels = dict(RADARR_FILES)
    fields: ClassVar[list[Field]] = [
        Field("status", "Status", "multi", options=RADARR_STATUSES, default=[], required=False,
              hint="Leave empty for any status."),
        Field("files", "Files", "select", options=RADARR_FILES, default="any"),
        Field("monitored", "Monitored", "select", options=ARR_MONITORED, default="any"),
        Field("quality_profile", "Quality profile", "select", default="", required=False, dynamic="radarr.profiles"),
        Field("root_folder", "Root folder", "select", default="", required=False, dynamic="radarr.root_folders"),
        Field("tags_mode", "Tags", "select", options=ARR_TAG_MODES, default="any"),
        Field("tags", "Tag names", "tokens", default=[], required=True,
              when={"tags_mode": ["has_any", "has_all", "none"]}, dynamic="radarr.tags", placeholder="4k"),
    ]

    def _matches_extra(self, config: dict, row: dict) -> bool:
        files = config["files"]
        if files == "has_file":
            return bool(row["has_file"])
        if files == "missing":
            return not row["has_file"]
        return True

    def detail(self, row: dict) -> str:
        status_label = self.status_labels.get(row["status"], row["status"] or "Unknown")
        parts = [status_label, "Downloaded" if row["has_file"] else "Missing"]
        if not row["monitored"]:
            parts.append("Unmonitored")
        return " · ".join(parts)


class SonarrSource(ArrSource):
    """Shows from Sonarr, optionally filtered by status, episodes, monitoring, type, profile, folder or tags."""
    key = "sonarr_library"
    label = "Sonarr library"
    service = "sonarr"
    kind = "show"
    all_label = "All shows"
    status_labels = dict(SONARR_STATUSES)
    file_labels = dict(SONARR_FILES)
    fields: ClassVar[list[Field]] = [
        Field("status", "Status", "multi", options=SONARR_STATUSES, default=[], required=False,
              hint="Leave empty for any status."),
        Field("files", "Episodes", "select", options=SONARR_FILES, default="any",
              hint="Regular seasons only (specials are ignored)."),
        Field("monitored", "Monitored", "select", options=ARR_MONITORED, default="any"),
        Field("series_type", "Series type", "multi", options=SONARR_SERIES_TYPES, default=[], required=False,
              hint="Leave empty for any type."),
        Field("quality_profile", "Quality profile", "select", default="", required=False, dynamic="sonarr.profiles"),
        Field("root_folder", "Root folder", "select", default="", required=False, dynamic="sonarr.root_folders"),
        Field("tags_mode", "Tags", "select", options=ARR_TAG_MODES, default="any"),
        Field("tags", "Tag names", "tokens", default=[], required=True,
              when={"tags_mode": ["has_any", "has_all", "none"]}, dynamic="sonarr.tags", placeholder="anime"),
    ]

    def _matches_extra(self, config: dict, row: dict) -> bool:
        if config["series_type"] and row["series_type"] not in config["series_type"]:
            return False
        files = config["files"]
        if files == "complete":
            return bool(row["complete"])
        if files == "has_files":
            return row["episode_files"] > 0
        if files == "incomplete":
            return row["expected_episodes"] > 0 and row["episode_files"] < row["expected_episodes"]
        if files == "no_files":
            return row["episode_files"] == 0
        return True

    def _summary_extra(self, config: dict) -> list[str]:
        types = config.get("series_type") or []
        if not types:
            return []
        labels = dict(SONARR_SERIES_TYPES)
        return [" or ".join(labels.get(item, item) for item in types)]

    def detail(self, row: dict) -> str:
        status_label = self.status_labels.get(row["status"], row["status"] or "Unknown")
        parts = [status_label, f"{row['episode_files']}/{row['expected_episodes']} episodes"]
        if not row["monitored"]:
            parts.append("Unmonitored")
        return " · ".join(parts)


# -- filters ----------------------------------------------------------------------------------------

MAX_RULES = 12
RULE_ID = re.compile(r"^[a-z0-9_-]{1,24}$")


class Filter(NodeType):
    """Sends each title on to one or more of its ports."""
    category: ClassVar[str] = "filter"
    ports: ClassVar[list[Port]] = MATCH

    def route(self, config: dict, title: Title) -> tuple[list[str], str]:
        """The ports a title goes to, and what the node saw (e.g. 'IMDb 7.4')."""
        raise NotImplementedError

    def met_by(self, config: dict, title: Title, port: str) -> frozenset[str]:
        """The copies of a title that brought it to the port, empty where all or none did."""
        return frozenset()


class RuleFilter(Filter):
    """One output per rule, plus No match. With a single rule the ports are Match and No match.

    Settings: {"rules": [{"id", "label", ...rule fields}], "each": bool}. Older flat settings count as
    one rule with the id "match". "each": a title that fits several rules goes to each of them,
    otherwise only to the first.
    """
    fields: ClassVar[list[Field]] = []
    rule_fields: ClassVar[list[Field]] = []
    each_default: ClassVar[bool] = False

    def info(self) -> dict:
        info = super().info()
        info.update(fields=[spec.as_dict() for spec in self.rule_fields], rules=True, each_default=self.each_default)
        return info

    @staticmethod
    def raw_rules(config: dict | None) -> list[dict]:
        config = config or {}
        if isinstance(config.get("rules"), list):
            return [rule for rule in config["rules"] if isinstance(rule, dict)]
        return [{"id": "match", **{key: value for key, value in config.items() if key not in ("rules", "each")}}]

    @staticmethod
    def rule_id(rule: dict, index: int) -> str:
        return str(rule.get("id") or ("match" if index == 0 else f"r{index + 1}")).strip()

    def raw_ports(self, config: dict | None) -> list[Port]:
        rules = self.raw_rules(config)
        ports = [Port(self.rule_id(rule, index), str(rule.get("label") or "").strip()
                      or ("Match" if len(rules) == 1 else f"Output {index + 1}")) for index, rule in enumerate(rules)]
        return [*ports, Port("no_match", "No match")]

    def clean_rule(self, rule: dict) -> dict:
        return clean_values(self.rule_fields, rule, ConfigError)

    def clean(self, config: dict) -> dict:
        raw = self.raw_rules(config)
        if not raw:
            raise ConfigError("Add an output")
        if len(raw) > MAX_RULES:
            raise ConfigError(f"At most {MAX_RULES} outputs")
        rules: list[dict] = []
        for index, rule in enumerate(raw):
            rule_id = self.rule_id(rule, index)
            if not RULE_ID.match(rule_id) or rule_id == "no_match" or any(other["id"] == rule_id for other in rules):
                raise ConfigError("Two outputs have the same id")
            try:
                values = self.clean_rule(rule)
            except ConfigError as exc:
                raise ConfigError(f"Output {index + 1}: {exc}" if len(raw) > 1 else str(exc)) from exc
            label = " ".join(str(rule.get("label") or "").split())[:40]
            rules.append({"id": rule_id, "label": label, **values})
        each = (config or {}).get("each")
        return {"rules": rules, "each": self.each_default if each is None else bool(each)}

    def rule_summary(self, rule: dict) -> str:
        """The rule in words, for the node's line."""
        raise NotImplementedError

    def rule_label(self, rule: dict) -> str:
        """The rule in a few words, for its output."""
        return self.rule_summary(rule)

    def rule_test(self, rule: dict, title: Title) -> tuple[bool | None, str]:
        """Whether the title fits, None if that could not be found out, and what the rule saw."""
        raise NotImplementedError

    def ports_for(self, config: dict) -> list[Port]:
        rules = config["rules"]
        if len(rules) == 1:
            ports = [Port(rules[0]["id"], rules[0]["label"] or "Match")]
        else:
            ports = [Port(rule["id"], rule["label"] or self.rule_label(rule)) for rule in rules]
        return [*ports, Port("no_match", "No match")]

    def summary(self, config: dict) -> str:
        rules = config["rules"]
        if len(rules) == 1:
            return self.rule_summary(rules[0])
        return f"{len(rules)} outputs, {'each' if config['each'] else 'first'} that fits"

    def route(self, config: dict, title: Title) -> tuple[list[str], str]:
        matched: list[str] = []
        details: list[str] = []
        undecided = False
        for rule in config["rules"]:
            hit, detail = self.rule_test(rule, title)
            if detail and detail not in details:
                details.append(detail)
            if hit:
                matched.append(rule["id"])
            undecided = undecided or hit is None
            if hit is not False and not config["each"]:
                break
        # Whether a title fits none or belongs to an earlier output is open as long as a rule is: it goes nowhere.
        return matched or ([] if undecided else ["no_match"]), ", ".join(details)

    def met_by(self, config: dict, title: Title, port: str) -> frozenset[str]:
        rule = next((rule for rule in config["rules"] if rule["id"] == port), None)
        met = self.rule_copies(rule, title) if rule and len(title.copies) > 1 else frozenset()
        return met if len(met) < len(title.copies) else frozenset()

    def rule_copies(self, rule: dict, title: Title) -> frozenset[str]:
        """The copies that meet a rule, of a filter that looks at each of them."""
        return frozenset()


RATINGS = {
    "imdb": ("IMDb rating", "imdb_rating", 0, 10),
    "imdb_votes": ("IMDb votes", "imdb_votes", 0, 100_000_000),
    "rt_critics": ("Rotten Tomatoes critics", "rt_critics", 0, 100),
    "rt_audience": ("Rotten Tomatoes audience", "rt_audience", 0, 100),
}
RATING_SHORT = {"imdb": "IMDb", "imdb_votes": "IMDb votes", "rt_critics": "RT critics", "rt_audience": "RT audience"}


def _number(value: float | None) -> str:
    if value is None:
        return "–"
    if isinstance(value, float) and not value.is_integer():
        return f"{value:.1f}"
    return f"{int(value):,}".replace(",", "'")


def _json_list(value: Any) -> list:
    if isinstance(value, list):
        return value
    loaded = db.loads(value, [])
    return loaded if isinstance(loaded, list) else []


class RatingFilter(RuleFilter):
    key = "rating"
    label = "Rating"
    rule_fields: ClassVar[list[Field]] = [
        Field("metric", "Rating", "select", options=[(key, value[0]) for key, value in RATINGS.items()], default="imdb"),
        Field("min", "Minimum", "decimal", default=7.0, step=0.1, min=0),
        Field("missing", "Without rating", "select", options=[("no_match", "No match"), ("match", "Match")],
              default="no_match"),
    ]

    def missing(self) -> str | None:
        return services.missing("mdblist")

    def clean_rule(self, rule: dict) -> dict:
        clean = super().clean_rule(rule)
        label, _, low, high = RATINGS[clean["metric"]]
        if not low <= clean["min"] <= high:
            raise ConfigError(f"{label}: {low}–{_number(high)}")
        if clean["metric"] in ("imdb_votes", "rt_critics", "rt_audience"):
            clean["min"] = int(clean["min"])
        return clean

    def rule_summary(self, rule: dict) -> str:
        unit = "%" if rule["metric"].startswith("rt_") else ""
        return f"{RATING_SHORT[rule['metric']]} ≥ {_number(rule['min'])}{unit}"

    def rule_test(self, rule: dict, title: Title) -> tuple[bool, str]:
        _, column, _, _ = RATINGS[rule["metric"]]
        value = title.media.get(column)
        name = RATING_SHORT[rule["metric"]]
        if value is None:
            return rule["missing"] == "match", "No IMDb votes" if rule["metric"] == "imdb_votes" else f"No {name} rating"
        unit = "%" if rule["metric"].startswith("rt_") else ""
        return value >= rule["min"], f"{name} {_number(value)}{unit}"


class YearFilter(RuleFilter):
    key = "year"
    label = "Release"
    rule_fields: ClassVar[list[Field]] = [
        Field("mode", "Release", "select", options=[("range", "Year"), ("recent", "Within the last")], default="recent"),
        Field("from", "From", "number", default=None, required=False, min=1880, max=2100, when={"mode": ["range"]}),
        Field("to", "To", "number", default=None, required=False, min=1880, max=2100, when={"mode": ["range"]}),
        Field("months", "Months", "number", default=24, min=1, max=1200, when={"mode": ["recent"]}),
    ]

    def clean_rule(self, rule: dict) -> dict:
        clean = super().clean_rule(rule)
        if clean["mode"] == "range":
            if clean["from"] is None and clean["to"] is None:
                raise ConfigError("Set a start or end year")
            if clean["from"] is not None and clean["to"] is not None and clean["from"] > clean["to"]:
                raise ConfigError("Start year is after end year")
        return clean

    @staticmethod
    def _span(months: int) -> str:
        if months % 12 == 0:
            years = months // 12
            return "year" if years == 1 else f"{years} years"
        return f"{months} months"

    def rule_summary(self, rule: dict) -> str:
        if rule["mode"] == "recent":
            return f"Released in the last {self._span(rule['months'])}"
        return f"Released {self.rule_label(rule)}" if rule.get("from") and rule.get("to") else \
            f"Released {rule['from']} or later" if rule.get("from") else f"Released {rule['to']} or earlier"

    def rule_label(self, rule: dict) -> str:
        if rule["mode"] == "recent":
            return f"Last {self._span(rule['months'])}"
        low, high = rule.get("from"), rule.get("to")
        if low and high:
            return f"{low}–{high}" if low != high else str(low)
        return f"{low} or later" if low else f"{high} or earlier"

    def rule_test(self, rule: dict, title: Title) -> tuple[bool, str]:
        if rule["mode"] == "range":
            year = title.media.get("year")
            if not year:
                return False, "No release date"
            low, high = rule.get("from"), rule.get("to")
            return (low is None or year >= low) and (high is None or year <= high), str(year)
        try:
            day = date.fromisoformat(str(title.media.get("release_date"))[:10])
        except ValueError:
            return False, "No release date"
        today = date.today()
        months = (today.year - day.year) * 12 + today.month - day.month - (1 if today.day < day.day else 0)
        return months < rule["months"], f"Released {day.isoformat()}"


GENRE_MODES = {"any": "Has any of", "all": "Has all of", "only": "Has only", "none": "Has none of"}


class GenreFilter(RuleFilter):
    key = "genre"
    label = "Genre"
    each_default = True
    rule_fields: ClassVar[list[Field]] = [
        Field("mode", "Genres", "select", options=list(GENRE_MODES.items()), default="any"),
        Field("genres", "Genres", "multi", options=[(key, value[0]) for key, value in GENRES.items()], default=[]),
    ]

    def rule_summary(self, rule: dict) -> str:
        names = ", ".join(GENRES[key][0] for key in rule["genres"])
        return f"{GENRE_MODES[rule['mode']]} {names}"

    def rule_label(self, rule: dict) -> str:
        names = [GENRES[key][0] for key in rule["genres"]]
        if rule["mode"] == "all":
            return " and ".join(names)
        if rule["mode"] == "only":
            return f"Only {', '.join(names)}"
        if rule["mode"] == "none":
            return f"Not {', '.join(names)}"
        return ", ".join(names)

    def rule_test(self, rule: dict, title: Title) -> tuple[bool, str]:
        kind = title.media["kind"]
        have = set(_json_list(title.media.get("genres")))
        wanted = [set(genre_ids(key, kind)) for key in rule["genres"]]
        wanted_ids = set().union(*wanted) if wanted else set()
        names = ", ".join(sorted(GENRE_NAMES.get(genre, str(genre)) for genre in have)) or "No genres"
        mode = rule["mode"]
        if mode == "any":
            hit = bool(have & wanted_ids)
        elif mode == "all":
            hit = all(have & ids for ids in wanted)
        elif mode == "only":
            hit = bool(have) and have <= wanted_ids
        else:
            hit = not have & wanted_ids
        return hit, names


class CodeFilter(RuleFilter):
    """Countries or the original language: any of the codes, or none of them."""
    each_default = True
    upper: ClassVar[bool] = True
    codes: ClassVar[list[str]] = []
    word: ClassVar[str] = ""

    def clean_rule(self, rule: dict) -> dict:
        clean = super().clean_rule(rule)
        values = []
        for value in clean["codes"]:
            code = value.strip().upper() if self.upper else value.strip().lower()
            if not re.fullmatch(r"[A-Za-z]{2}", code):
                raise ConfigError(f"{self.rule_fields[1].label}: use two-letter codes, e.g. {self.codes[0]}")
            if code not in values:
                values.append(code)
        clean["codes"] = values
        return clean

    def rule_summary(self, rule: dict) -> str:
        codes = ", ".join(rule["codes"])
        return f"{self.word} {codes}" if rule["mode"] == "any" else f"Not {self.word.lower()} {codes}"

    def rule_label(self, rule: dict) -> str:
        codes = ", ".join(rule["codes"])
        return codes if rule["mode"] == "any" else f"Not {codes}"

    def values(self, title: Title) -> list[str]:
        raise NotImplementedError

    def rule_test(self, rule: dict, title: Title) -> tuple[bool, str]:
        have = self.values(title)
        hit = bool(set(have) & set(rule["codes"]))
        detail = ", ".join(have) if have else "Unknown"
        return (hit if rule["mode"] == "any" else not hit), detail


class CountryFilter(CodeFilter):
    key = "country"
    label = "Country"
    word = "From"
    codes = COUNTRIES
    rule_fields: ClassVar[list[Field]] = [
        Field("mode", "Countries", "select", options=[("any", "Any of"), ("none", "None of")], default="any"),
        Field("codes", "Countries", "tokens", default=[], suggestions=COUNTRIES, dynamic="countries",
              placeholder="US"),
    ]

    def values(self, title: Title) -> list[str]:
        return [str(code).upper() for code in _json_list(title.media.get("countries"))]


class LanguageFilter(CodeFilter):
    key = "language"
    label = "Original language"
    word = "In"
    upper = False
    codes = LANGUAGES
    rule_fields: ClassVar[list[Field]] = [
        Field("mode", "Languages", "select", options=[("any", "Any of"), ("none", "None of")], default="any"),
        Field("codes", "Languages", "tokens", default=[], suggestions=LANGUAGES, dynamic="languages",
              placeholder="en"),
    ]

    def values(self, title: Title) -> list[str]:
        language = title.media.get("language")
        return [str(language).lower()] if language else []


class RankFilter(RuleFilter):
    key = "rank"
    label = "List position"
    rule_fields: ClassVar[list[Field]] = [Field("max", "Top", "number", default=10, min=1, max=1000)]

    def rule_summary(self, rule: dict) -> str:
        return f"Top {rule['max']}"

    def rule_test(self, rule: dict, title: Title) -> tuple[bool, str]:
        if title.rank is None:
            return False, "No position"
        return title.rank <= rule["max"], f"#{title.rank}"


class SeasonsFilter(RuleFilter):
    key = "seasons"
    label = "Seasons"
    rule_fields: ClassVar[list[Field]] = [
        Field("min", "Minimum", "number", default=None, required=False, min=0, max=200),
        Field("max", "Maximum", "number", default=None, required=False, min=0, max=200),
    ]

    def clean_rule(self, rule: dict) -> dict:
        clean = super().clean_rule(rule)
        if clean["min"] is None and clean["max"] is None:
            raise ConfigError("Set a minimum or maximum number of seasons")
        if clean["min"] is not None and clean["max"] is not None and clean["min"] > clean["max"]:
            raise ConfigError("Minimum is above maximum")
        return clean

    def rule_summary(self, rule: dict) -> str:
        low, high = rule.get("min"), rule.get("max")
        if low is not None and high is not None:
            return f"{low}–{high} seasons" if low != high else f"{low} seasons"
        return f"At least {low} seasons" if low is not None else f"At most {high} seasons"

    def rule_test(self, rule: dict, title: Title) -> tuple[bool, str]:
        if title.media["kind"] != "show":
            return False, "Movie"
        count = title.media.get("seasons")
        if count is None:
            return False, "Seasons unknown"
        low, high = rule.get("min"), rule.get("max")
        inside = (low is None or count >= low) and (high is None or count <= high)
        return inside, f"{count} season{'s' if count != 1 else ''}"


class TypeSwitch(Filter):
    key = "type"
    label = "Movie or show"
    ports: ClassVar[list[Port]] = [Port("movie", "Movies"), Port("show", "Shows")]
    fields: ClassVar[list[Field]] = []

    def summary(self, config: dict) -> str:
        return "Split movies and shows"

    def route(self, config: dict, title: Title) -> tuple[list[str], str]:
        return [title.media["kind"]], ""


class PlexFilter(Filter):
    key = "plex"
    label = "In Plex"
    ports: ClassVar[list[Port]] = [Port("match", "In Plex"), Port("no_match", "Not in Plex")]
    fields: ClassVar[list[Field]] = []

    def summary(self, config: dict) -> str:
        return "Already in a Plex library"

    def route(self, config: dict, title: Title) -> tuple[list[str], str]:
        return (["match"], "In Plex") if title.in_plex else (["no_match"], "Not in Plex")


DAY = 86400


def one_movie(copies: list[MovieState]) -> MovieState:
    """Several copies in a library count as one movie, with the most plays, the latest play, the earliest date
    added, the longest runtime, and the studios and versions of any copy. A copy without a value leaves it to the
    others."""
    plays = [copy.plays for copy in copies]
    return MovieState(
        runtime=max((copy.runtime for copy in copies if copy.runtime), default=None),
        added_at=min((copy.added_at for copy in copies if copy.added_at), default=None),
        plays=max((count for count in plays if count), default=None if None in plays else 0),
        played_at=max((copy.played_at for copy in copies if copy.played_at), default=None),
        studios=frozenset().union(*(copy.studios for copy in copies)),
        credits=frozenset().union(*(copy.credits for copy in copies)),
        versions=tuple(version for copy in copies for version in copy.versions),
    )


def _when(seconds: int) -> str:
    return datetime.fromtimestamp(seconds).strftime("%Y-%m-%d %H:%M")


def _check_movie_library_sources(sources: list[tuple[NodeType, dict | None]]) -> str | None:
    connected: dict[str, str] = {}
    fits = True
    for node_type, config in sources:
        if not isinstance(node_type, PlexSource):
            connected[node_type.key], fits = node_type.label, False
        elif config is not None and (lib := _library(config["library"])):
            movies = lib["type"] == "movie"
            connected[f"{node_type.key}:{lib['key']}"] = lib["title"] if movies else f"{lib['title']} (shows)"
            fits = fits and movies
    if fits and len(connected) <= 1:
        return None
    return f"Needs exactly one Plex movie library as source, connected: {', '.join(connected.values())}"


class PlexLibraryFilter(RuleFilter):
    """Looks at the movies of one Plex library. The engine reads them from Plex while the flow runs; a movie it
    could not read never gets here."""
    hint = "Source: one Plex movie library."

    def missing(self) -> str | None:
        if not (settings.get("plex_url") and settings.get("plex_token")):
            return "Set up Plex under Settings › Plex"
        return None

    def check_sources(self, sources: list[tuple[NodeType, dict | None]]) -> str | None:
        return _check_movie_library_sources(sources)


class PlexMovieFilter(PlexLibraryFilter):
    """Plays, runtime and date added."""
    key = "plex_movie"
    label = "Plex movie"
    hint = "Source: one Plex movie library. Watch history: account of the Plex token under Settings › Plex."
    rule_fields: ClassVar[list[Field]] = [
        Field("mode", "Condition", "select", options=[
            ("unwatched", "Unwatched"), ("watched", "Watched"), ("runtime", "Runtime"),
            ("added", "Added within the last"), ("played", "Last played more than")], default="unwatched"),
        Field("min", "At least (minutes)", "number", default=None, required=False, min=1, max=1440,
              when={"mode": ["runtime"]}),
        Field("under", "Under (minutes)", "number", default=None, required=False, min=1, max=1440,
              when={"mode": ["runtime"]}),
        Field("days", "Days", "number", default=30, min=1, max=36500, when={"mode": ["added", "played"]}),
        Field("never", "Never played", "select", options=[("no_match", "No match"), ("match", "Match")],
              default="no_match", when={"mode": ["played"]}),
    ]

    def clean_rule(self, rule: dict) -> dict:
        clean = super().clean_rule(rule)
        if clean["mode"] == "runtime":
            if clean["min"] is None and clean["under"] is None:
                raise ConfigError("Set a minimum or maximum runtime")
            if clean["min"] is not None and clean["under"] is not None and clean["min"] >= clean["under"]:
                raise ConfigError("Minimum runtime is not below the maximum")
        return clean

    def at(self, config: dict, now: int) -> dict:
        """The settings with days as a moment, counted back once per run: all titles and filters share it."""
        return {**config, "rules": [
            {**rule, "since": now - rule["days"] * DAY} if rule["mode"] in ("added", "played") else rule
            for rule in config["rules"]]}

    def rule_label(self, rule: dict) -> str:
        mode, days = rule["mode"], rule["days"]
        if mode == "runtime":
            low, under = rule["min"], rule["under"]
            if under is None:
                return f"Runtime {low} min or longer"
            return f"Runtime under {under} min" if low is None else f"Runtime {low} to under {under} min"
        if mode == "added":
            return "Added in the last day" if days == 1 else f"Added in the last {days} days"
        if mode == "played":
            text = f"Last played over {days} day{'s' if days != 1 else ''} ago"
            return f"{text} or never" if rule["never"] == "match" else text
        return "Watched" if mode == "watched" else "Unwatched"

    def rule_summary(self, rule: dict) -> str:
        account = " (Plex account)" if rule["mode"] in ("unwatched", "watched", "played") else ""
        return self.rule_label(rule) + account

    def rule_test(self, rule: dict, title: Title) -> tuple[bool, str]:
        movie, mode = title.movie, rule["mode"]
        never = movie.plays == 0 and movie.played_at is None
        if mode == "runtime":
            if movie.runtime is None:
                return False, "Runtime unknown"
            minutes, rest = divmod(movie.runtime // 1000, 60)
            low, under = rule["min"], rule["under"]
            fits = (low is None or movie.runtime >= low * 60_000) and (under is None or movie.runtime < under * 60_000)
            return fits, f"Runtime {minutes} min{f' {rest} s' if rest else ''}"
        if mode == "added":
            if movie.added_at is None:
                return False, "Date added unknown"
            return movie.added_at >= rule["since"], f"Added {_when(movie.added_at)}"
        if mode == "played":
            if never:
                return rule["never"] == "match", "Never played"
            if movie.played_at is None:
                return False, "Last played unknown"
            return movie.played_at < rule["since"], f"Last played {_when(movie.played_at)}"
        if movie.plays is None:
            return False, "Plays unknown"
        if movie.plays:
            return mode == "watched", "Watched once" if movie.plays == 1 else f"Watched {movie.plays} times"
        return mode == "unwatched", "Never played" if never else f"Unwatched, last played {_when(movie.played_at)}"


VALUE_MODES = {"any": "Any of", "all": "All of", "none": "None of"}
MAX_VALUES = 25
CAST_HINT = "Plex offers mostly leading cast. Chosen actors count in any credited role."


def value_name(value: dict) -> str:
    """A chosen value as shown, with what tells it from others of the same name."""
    return f"{value['name']} ({value['note']})" if value.get("note") else value["name"]


def _some(names: list[str], word: str) -> str:
    """'A, B or C', and from the fourth on how many more."""
    if len(names) > 3:
        names = [*names[:2], f"{len(names) - 2} more"]
    return f" {word} ".join(filter(None, [", ".join(names[:-1]), names[-1]]))


class PlexMetadataFilter(PlexLibraryFilter):
    """Actors, directors, studio and labels, see app/plex_values.py. Before titles get here, the engine adds the
    movies behind each chosen value to its rule: "found" has pairs of value and plex_values.Holders."""
    key = "plex_metadata"
    label = "Plex metadata"
    rule_fields: ClassVar[list[Field]] = [
        Field("kind", "Filter by", "select", options=[(key, kind.label) for key, kind in KINDS.items()], default="actor"),
        Field("mode", "Match", "select", options=list(VALUE_MODES.items()), default="any"),
        *(Field(f"{key}s", f"{kind.label}s", "lookup", default=[], max=MAX_VALUES, dynamic=f"plex.{key}",
                when={"kind": [key]}, hint=CAST_HINT if key == "actor" else None) for key, kind in KINDS.items()),
    ]

    def clean_rule(self, rule: dict) -> dict:
        clean = super().clean_rule(rule)
        studios: dict[str, dict] = {}  # each once, by the ID that counts
        for value in clean["studios"]:
            studios.setdefault(studio_id(value["name"]), {**value, "id": studio_id(value["name"])})
        clean["studios"] = list(studios.values())
        if clean["kind"] == "studio" and clean["mode"] == "all" and len(clean["studios"]) > 1:
            raise ConfigError("Studios: a movie has only one, choose Any of")
        return clean

    @staticmethod
    def chosen(rule: dict) -> list[dict]:
        """The values of the field the rule looks at. The others keep theirs for when it is changed back."""
        return rule[f"{rule['kind']}s"]

    def rule_summary(self, rule: dict) -> str:
        label, mode = KINDS[rule["kind"]].label, rule["mode"]
        names = _some([value_name(value) for value in self.chosen(rule)], "and" if mode == "all" else "or")
        return f"Not {label.lower()} {names}" if mode == "none" else f"{label} {names}"

    def rule_copies(self, rule: dict, title: Title) -> frozenset[str]:
        """The copies with the most of the chosen values. For "none of", no copy of a title that fits has any."""
        held = Counter(copy.key for _, holders in rule["found"] for copy in title.copies if copy.key in holders.keys)
        most = max(held.values(), default=0)
        return frozenset(key for key, count in held.items() if count == most)

    def rule_test(self, rule: dict, title: Title) -> tuple[bool | None, str]:
        kind, mode, movie = rule["kind"], rule["mode"], title.movie
        label, _, unknown = KINDS[kind]
        copies = {copy.key for copy in title.copies}
        has, lacks, unread = [], [], []
        for value, holders in rule["found"]:
            name = value_name(value)
            if holders.problem:
                unread.append(f"{name} {holders.problem}")
            else:
                (has if copies & holders.keys else lacks).append(name)
        if unknown and not has and not (movie.studios if kind == "studio" else kind in movie.credits):
            return False, unknown  # in no way a movie without the chosen ones
        if mode == "all":
            hit = False if lacks else None if unread else True
        else:
            some = True if has else None if unread else False
            hit = some if mode == "any" else None if some is None else not some
        if hit is None:
            return None, ", ".join(unread[:3])
        if kind == "studio":
            return hit, f"{label} {', '.join(sorted(movie.studios))}"
        if not has:
            return hit, f"Not {label.lower()} {_some(lacks, 'or')}"
        missing = f", not {_some(lacks, 'or')}" if mode == "all" and lacks else ""
        return hit, f"{label} {', '.join(has)}{missing}"


class PlexFileFilter(PlexLibraryFilter):
    """Resolution, audio and subtitles, see app/plex_versions.py: one version of a movie has to meet all criteria. The
    engine adds the languages of the movies that need them."""
    key = "plex_file"
    label = "Plex file"
    hint = "Source: one Plex movie library. One version of a movie has to meet all criteria."
    rule_fields: ClassVar[list[Field]] = [
        Field("resolution", "Resolution", "multi", options=list(RESOLUTIONS.items()), default=[], required=False),
        Field("audio", "Audio language", "tokens", default=[], required=False, suggestions=list(languages.NAMES),
              dynamic="languages", placeholder="de"),
        Field("subtitles", "Subtitle language", "tokens", default=[], required=False,
              suggestions=list(languages.NAMES), dynamic="languages", placeholder="en"),
    ]

    def clean_rule(self, rule: dict) -> dict:
        clean = super().clean_rule(rule)
        for spec in self.rule_fields:
            if spec.type != "tokens":
                continue
            codes = {value: languages.code_of(value) for value in clean[spec.key]}
            for value, code in codes.items():
                if code is None:
                    raise ConfigError(f"{spec.label}: unknown language {value[:40]}, use a code such as {spec.placeholder}")
            clean[spec.key] = list(dict.fromkeys(codes.values()))
        if not (clean["resolution"] or clean["audio"] or clean["subtitles"]):
            raise ConfigError("Set a resolution or a language")
        return clean

    def rule_summary(self, rule: dict) -> str:
        resolutions = [RESOLUTIONS[key] for key in rule["resolution"]]
        return ", ".join([*([_some(resolutions, "or")] if resolutions else []),
                          *(f"{self._names(rule[key], 'or')} {key}" for key in ("audio", "subtitles") if rule[key])])

    @staticmethod
    def _names(codes: list[str], word: str) -> str:
        return _some([languages.name_of(code) for code in codes], word)

    def needs_languages(self, config: dict, title: Title) -> bool:
        """Whether an output depends on the languages of a title whose files have not been read."""
        for rule in config["rules"]:
            hit, _ = self.rule_test(rule, title)
            if hit is None:
                return True
            if hit and not config["each"]:
                break
        return False

    def _version_test(self, rule: dict, version: Version) -> tuple[bool | None, str]:
        """Whether one version meets all criteria, None if its languages were not read, and what it has or lacks."""
        fits = [not rule["resolution"] or version.resolution in rule["resolution"]]
        said = [RESOLUTIONS.get(version.resolution, "resolution unknown")]
        for key, tracks in (("audio", version.audio), ("subtitles", version.subtitles)):
            wanted = rule[key]
            if wanted and tracks is None:
                fits.append(None)
            elif wanted:
                found = [code for code in wanted if code in tracks.languages]
                fits.append(bool(found))
                if found:
                    said.append(f"{self._names(found, 'and')} {key}")
                elif tracks.unknown:
                    said.append(f"{key.removesuffix('s')} language unknown")
                else:
                    said.append(f"no {self._names(wanted, 'or')} {key}")
        return False if False in fits else None if None in fits else True, " · ".join(said)

    def rule_copies(self, rule: dict, title: Title) -> frozenset[str]:
        return frozenset(key for key, versions in title.files.items()
                         if any(self._version_test(rule, version)[0] for version in versions))

    def rule_test(self, rule: dict, title: Title) -> tuple[bool | None, str]:
        versions = [self._version_test(rule, version) for version in title.movie.versions]
        for index, (hit, said) in enumerate(versions, 1):
            if hit:
                return True, f"Version {index} of {len(versions)}: {said}" if len(versions) > 1 else said
        if any(hit is None for hit, _ in versions):
            return None, "Audio and subtitles not read from Plex"
        if len(versions) == 1:
            return False, versions[0][1]
        return False, ", ".join(f"Version {index}: {said}" for index, (_, said) in enumerate(versions, 1)) or "No file"


# -- outputs ----------------------------------------------------------------------------------------

OUTCOMES = {
    "added": "Added",
    "tagged": "Tags added",  # runs from before 26 Nov 2026 only
    "present": "Already exists",
    "skipped": "Skipped",
    "failed": "Failed",
}


def _compare_field() -> Field:
    return Field("compare", "Compare with MDBList", "tokens", default=[], required=False, dynamic="mdblist.lists",
                 placeholder="user/list-name")


class ArrOutput(NodeType):
    category: ClassVar[str] = "output"
    ports: ClassVar[list[Port]] = []
    service: ClassVar[str] = ""

    def missing(self) -> str | None:
        return services.missing(self.service)

    def clean(self, config: dict) -> dict:
        clean = super().clean(config)
        try:
            clean["quality_profile"] = int(clean["quality_profile"])
        except (TypeError, ValueError):
            raise ConfigError("Quality profile: select one") from None
        tags = []
        for value in clean["tags"]:
            tag = clean_tag(value)
            if not TAG.match(tag):
                raise ConfigError("Tags: use a–z, 0–9 and dashes")
            if tag not in tags:
                tags.append(tag)
        clean["tags"] = tags
        refs = []
        for value in clean["compare"]:
            try:
                ref = list_ref(value)
            except SourceError as exc:
                raise ConfigError(f"Compare with MDBList: {exc}") from exc
            if ref not in refs:
                refs.append(ref)
        clean["compare"] = refs
        return clean

    def facts(self, config: dict) -> list[dict]:
        """Profile, folder and tags, labelled, for the output cards of a run."""
        profile = config.get("quality_profile")
        if profile in (None, ""):
            profile_text = "None"
        else:
            profile_text = profile_name(self.service, profile) or f"ID {profile}"
        facts = [{"label": "Profile", "value": profile_text},
                 {"label": "Folder", "value": config.get("root_folder") or "None"}]
        if config.get("tags"):
            facts.append({"label": "Tags", "value": ", ".join(config["tags"])})
        return facts

    def summary(self, config: dict) -> str:
        facts = {fact["label"]: fact["value"] for fact in self.facts(config)}
        parts = [facts["Profile"], facts["Folder"]]
        if "Tags" in facts:
            parts.append("tags " + facts["Tags"])
        return ", ".join(parts)


class RadarrOutput(ArrOutput):
    key = "radarr"
    label = "Radarr"
    service = "radarr"
    fields: ClassVar[list[Field]] = [
        Field("quality_profile", "Quality profile", "select", default="", dynamic="radarr.profiles"),
        Field("root_folder", "Root folder", "select", default="", dynamic="radarr.root_folders"),
        Field("tags", "Tags", "tokens", default=[], required=False, dynamic="radarr.tags", placeholder="programarr"),
        Field("monitored", "Monitor", "bool", default=True),
        Field("minimum_availability", "Minimum availability", "select",
              options=[("announced", "Announced"), ("inCinemas", "In cinemas"), ("released", "Released")],
              default="released"),
        Field("search", "Search on add", "bool", default=True),
        Field("limit", "Max new titles per run", "number", default=20, min=1, max=500),
        _compare_field(),
    ]


SONARR_MONITOR = [
    ("all", "All episodes"),
    ("future", "Future episodes"),
    ("missing", "Missing episodes"),
    ("existing", "Existing episodes"),
    ("recent", "Recent episodes"),
    ("pilot", "Pilot episode"),
    ("firstSeason", "First season"),
    ("lastSeason", "Last season"),
    ("none", "None"),
]


class SonarrOutput(ArrOutput):
    key = "sonarr"
    label = "Sonarr"
    service = "sonarr"
    fields: ClassVar[list[Field]] = [
        Field("quality_profile", "Quality profile", "select", default="", dynamic="sonarr.profiles"),
        Field("root_folder", "Root folder", "select", default="", dynamic="sonarr.root_folders"),
        Field("tags", "Tags", "tokens", default=[], required=False, dynamic="sonarr.tags", placeholder="programarr"),
        Field("monitor", "Monitor", "select", options=SONARR_MONITOR, default="all"),
        Field("series_type", "Series type", "select",
              options=[("standard", "Standard"), ("daily", "Daily"), ("anime", "Anime")], default="standard"),
        Field("season_folder", "Season folders", "bool", default=True),
        Field("search", "Search for missing episodes", "bool", default=True),
        Field("limit", "Max new titles per run", "number", default=20, min=1, max=500),
        _compare_field(),
    ]


class PlaylistOutput(NodeType):
    key = "playlist"
    label = "Plex playlist"
    category: ClassVar[str] = "output"
    hint = "Server owner only. Plays local movies and episodes in flow order."
    fields: ClassVar[list[Field]] = [
        Field("name", "Name", "text", default="", placeholder="Movie night"),
        Field("library_keys", "Libraries", "multi", dynamic="plex.libraries", default=[]),
        Field("mode", "Sync", "select", default="mirror", options=[("mirror", "Mirror"), ("append", "Append")],
              hint="Mirror removes other entries. Append keeps existing entries and their order, even above the limit."),
        Field("max_items", "Max items", "number", min=0, max=10000, default=0, required=False,
              hint="0 means no limit. Each episode counts as one item."),
        Field("show_mode", "Shows", "select", default="pilot",
              options=[("pilot", "Pilot only"), ("all", "All available episodes")],
              hint="Pilot only skips shows without S01E01."),
        Field("include_specials", "Include specials", "bool", default=False, when={"show_mode": ["all"]}),
    ]

    def missing(self) -> str | None:
        if not (settings.get("plex_url") and settings.get("plex_token")):
            return "Set up Plex under Settings › Plex"
        return None

    def clean(self, config: dict) -> dict:
        if config.get("recipients") or config.get("recipient_ids"):
            raise ConfigError("Plex playlists are available to the server owner only")
        limit = config.get("max_items")
        if isinstance(limit, bool) or (isinstance(limit, float) and not limit.is_integer()):
            raise ConfigError("Max items must be a whole number")
        # A static multi field sorts by option order. Here the user's order decides which copy wins.
        keys = config.get("library_keys", [])
        if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k for k in keys):
            raise ConfigError("Select at least one Plex library")
        if len(set(keys)) != len(keys):
            raise ConfigError("Select each library once")
        libraries = db.get().query_in(
            "SELECT key FROM libraries WHERE enabled=1 AND type IN ('movie', 'show') AND key IN ({marks})", keys)
        if len(libraries) != len(keys):
            raise ConfigError("Select enabled movie or TV libraries under Settings › Plex")
        clean = clean_values([f for f in self.fields if f.key != "library_keys"], config, ConfigError)
        clean["library_keys"] = keys
        clean["max_items"] = clean["max_items"] or 0
        if not isinstance(config.get("name"), str) or len(clean["name"]) > 200 or not clean["name"].isprintable():
            raise ConfigError("Playlist name must be 1 to 200 printable characters")
        if clean["show_mode"] != "all":
            clean["include_specials"] = False
        return clean

    def summary(self, config: dict) -> str:
        return f"{config['name']}, {config['mode'].title()}"

    def facts(self, config: dict) -> list[dict]:
        libs = [_library(key) for key in config["library_keys"]]
        facts = [{"label": "Playlist", "value": config["name"]},
                 {"label": "Libraries", "value": " → ".join(lib["title"] for lib in libs if lib)},
                 {"label": "Sync", "value": config["mode"].title()}]
        if any(lib and lib["type"] == "show" for lib in libs):
            mode = "Pilot only" if config["show_mode"] == "pilot" else "All available episodes"
            facts.append({"label": "Shows", "value": mode + (" with specials" if config["include_specials"] else "")})
        if config["max_items"]:
            facts.append({"label": "Max items", "value": str(config["max_items"])})
        return facts


class MdblistOutput(NodeType):
    key = "mdblist_output"  # "mdblist" is the source
    label = "MDBList"
    category: ClassVar[str] = "output"
    fields: ClassVar[list[Field]] = [
        Field("target", "Static list", "select", default="managed", dynamic="mdblist.static"),
        Field("name", "Name", "text", default="", required=False, placeholder="Top picks",
              hint="Required for a new list. Leave blank to keep an existing name."),
        Field("description", "Description", "text", default="", required=False,
              hint="Leave blank to keep the description. Some MDBList servers ignore this field."),
        Field("private", "Create as private", "bool", default=True, when={"target": ["managed"]}),
        Field("sync", "Sync", "select", options=[("mirror", "Mirror"), ("append", "Append")], default="mirror"),
    ]

    def missing(self) -> str | None:
        return services.missing("mdblist")

    def clean(self, config: dict) -> dict:
        clean = super().clean(config)
        target = clean["target"]
        if target == "managed":
            if not clean["name"]:
                raise ConfigError("Name the new list")
        elif not re.fullmatch("[1-9][0-9]{0,17}", target):
            raise ConfigError("Choose a static list")
        return clean

    def summary(self, config: dict) -> str:
        return config["name"] or f"MDBList #{config['target']}"

    def facts(self, config: dict) -> list[dict]:
        facts = [{"label": "List", "value": self.summary(config)},
                 {"label": "Sync", "value": config["sync"].title()}]
        if config["description"]:
            facts.append({"label": "Description", "value": config["description"]})
        return facts


COLLECTION_OUTCOMES = {
    "added": "Added",
    "present": "In the collection",
    "queued": "Queued",
    "missing": "Not in Plex",
    "removed": "Removed",
    "skipped": "Skipped",
    "failed": "Failed",
}


class CollectionOutput(NodeType):
    """A Plex collection with the titles that reach it; titles Radarr or Sonarr has wait in the queue."""
    key = "collection"
    label = "Plex collection"
    category: ClassVar[str] = "output"
    ports: ClassVar[list[Port]] = []
    fields: ClassVar[list[Field]] = [
        Field("library", "Library", "select", default="", dynamic="plex.libraries"),
        Field("name", "Name", "text", default="", placeholder="Top 10 {list}",
              hint="Placeholders: {list}, {month}, {year} (with Awards: the ceremony's year)"),
        Field("sync", "Sync", "select", options=[("mirror", "Mirror"), ("append", "Append")], default="mirror"),
        Field("order", "Order", "select", options=[("list", "List order"), ("release", "Release date"),
                                                   ("alpha", "Title")], default="list"),
        Field("limit", "Max titles", "number", default=None, required=False, min=1, max=1000, placeholder="No limit"),
        Field("sort_title", "Sort title", "text", default="", required=False, placeholder="01 - {list}",
              hint="Overrides featured order in Plex. Supports {list}, {month} and {year}."),
    ]

    def missing(self) -> str | None:
        if not (settings.get("plex_url") and settings.get("plex_token")):
            return "Set up Plex under Settings › Plex"
        return None

    def clean(self, config: dict) -> dict:
        clean = super().clean(config)
        lib = _library(clean["library"])
        if lib is None or not lib["enabled"]:
            raise ConfigError("Library: select one of the libraries under Settings › Plex")
        clean["library"] = lib["key"]
        try:
            clean["name"] = collection_store.check_template(clean["name"])
        except collection_store.TemplateError as exc:
            raise ConfigError(f"Name: {exc}") from exc
        if clean["sort_title"]:
            try:
                clean["sort_title"] = collection_store.check_template(clean["sort_title"])
            except collection_store.TemplateError as exc:
                raise ConfigError(f"Sort title: {exc}") from exc
        return clean

    def facts(self, config: dict) -> list[dict]:
        lib = _library(config.get("library"))
        sync = dict(self.fields[2].options).get(config.get("sync"), "Mirror")
        order = dict(self.fields[3].options).get(config.get("order"), "List order")
        facts = [{"label": "Name", "value": config.get("name") or ""},
                 {"label": "Library", "value": lib["title"] if lib else "None"},
                 {"label": "Sync", "value": sync}, {"label": "Order", "value": order}]
        if config.get("sort_title"):
            facts.append({"label": "Sort title", "value": config["sort_title"]})
        if config.get("limit"):
            facts.append({"label": "Max", "value": str(config["limit"])})
        return facts

    def summary(self, config: dict) -> str:
        facts = {fact["label"]: fact["value"] for fact in self.facts(config)}
        return f"{config.get('name') or 'Collection'}, {facts['Library']}, {facts['Sync']}"


GROUP_DIMENSION_LABELS = (("director", "Director"), ("studio", "Studio"), ("decade", "Decade"))


class GroupedCollectionsOutput(NodeType):
    """One terminal node maintaining multiple ordinary Plex collections grouped by director, studio or decade."""
    key = "grouped_collections"
    label = "Grouped collections"
    category: ClassVar[str] = "output"
    ports: ClassVar[list[Port]] = []
    hint = "Source: one Plex movie library. Builds one Plex collection per director, studio or decade."
    fields: ClassVar[list[Field]] = [
        Field("dimension", "Group by", "select", options=list(GROUP_DIMENSION_LABELS), default="director"),
        Field("name", "Name pattern", "text", default="{group}", placeholder="Directed by {group}",
              hint="Must include {group}. Also supports {list}, {month} and {year}."),
        Field("min_titles", "Minimum titles", "number", default=5, min=1, max=500),
        Field("max_groups", "Max groups", "number", default=20, required=False, min=1, max=200,
              placeholder="No limit"),
        Field("max_items", "Max titles per group", "number", default=None, required=False, min=1, max=1000,
              placeholder="No limit"),
        Field("sync", "Sync", "select", options=[("mirror", "Mirror"), ("append", "Append")], default="mirror"),
        Field("order", "Order", "select", options=[("list", "List order"), ("release", "Release date"),
                                                   ("alpha", "Title")], default="release"),
        Field("sort_title", "Sort title", "text", default="", required=False, placeholder="! {group}",
              hint="Optional sort title pattern. Supports {group}, {list}, {month} and {year}."),
    ]

    def missing(self) -> str | None:
        if not (settings.get("plex_url") and settings.get("plex_token")):
            return "Set up Plex under Settings › Plex"
        return None

    def check_sources(self, sources: list[tuple[NodeType, dict | None]]) -> str | None:
        return _check_movie_library_sources(sources)

    def clean(self, config: dict) -> dict:
        clean = super().clean(config)
        try:
            clean["name"] = collection_store.check_group_template(clean["name"], require_group=True)
        except collection_store.TemplateError as exc:
            raise ConfigError(f"Name pattern: {exc}") from exc
        if clean["sort_title"]:
            try:
                clean["sort_title"] = collection_store.check_group_template(clean["sort_title"], require_group=False)
            except collection_store.TemplateError as exc:
                raise ConfigError(f"Sort title: {exc}") from exc
        return clean

    def facts(self, config: dict) -> list[dict]:
        dim = dict(GROUP_DIMENSION_LABELS).get(config.get("dimension"), str(config.get("dimension") or ""))
        facts = [{"label": "Group by", "value": dim},
                 {"label": "Min titles", "value": str(config.get("min_titles") or 1)}]
        if config.get("max_groups"):
            facts.append({"label": "Max groups", "value": str(config["max_groups"])})
        if config.get("max_items"):
            facts.append({"label": "Cap", "value": str(config["max_items"])})
        return facts

    def summary(self, config: dict) -> str:
        dim = dict(GROUP_DIMENSION_LABELS).get(config.get("dimension"), "Group")
        return f"By {dim.lower()}, {config.get('name') or '{group}'}, min {config.get('min_titles') or 1}"


@dataclass
class Registry:
    types: dict[str, NodeType] = field(default_factory=dict)

    def get(self, key: str) -> NodeType | None:
        return self.types.get(key)

    def infos(self) -> list[dict]:
        return [node.info() for node in self.types.values()]


def _build() -> Registry:
    registry = Registry()
    for adapter in runs.ADAPTERS.values():
        registry.types[adapter.key] = SourceNode(adapter)
    for node in (PlexSource(), RadarrSource(), SonarrSource(), TypeSwitch(), RatingFilter(), YearFilter(), GenreFilter(),
                 CountryFilter(), LanguageFilter(), RankFilter(), SeasonsFilter(), PlexFilter(), PlexMovieFilter(),
                 PlexMetadataFilter(), PlexFileFilter(), RadarrOutput(), SonarrOutput(), CollectionOutput(),
                 GroupedCollectionsOutput(), MdblistOutput(), PlaylistOutput()):
        assert node.key not in registry.types, node.key
        registry.types[node.key] = node
    return registry


TYPES = _build()
