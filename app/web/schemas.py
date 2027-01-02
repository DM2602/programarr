"""Response and request models. They define the JSON the web app gets and feed its generated TypeScript types."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt, StrictStr


class Model(BaseModel):
    # In responses every field is present (defaults included), so the generated types mark them required.
    model_config = ConfigDict(extra="ignore", json_schema_serialization_defaults_required=True)


class Body(BaseModel):
    """Request bodies: fields with a default stay optional."""
    model_config = ConfigDict(extra="ignore")


# -- general ---------------------------------------------------------------------
class Ok(Model):
    ok: bool = True
    message: str | None = None


class JobStarted(Model):
    job: int


JobStatus = Literal["queued", "running", "done", "failed", "cancelled"]


class Outcome(Model):
    slot: str
    ok: bool
    message: str
    path: str | None = None


class JobResult(BaseModel):
    """Result fields of the different job kinds; each kind fills a few of them."""
    model_config = ConfigDict(extra="allow", json_schema_serialization_defaults_required=True)

    ok: bool | None = None  # False: done, but not everything worked
    message: str | None = None
    outcomes: list[Outcome] | None = None
    written: int | None = None
    failed: int | None = None
    waiting: list[int] | int | None = None
    items: int | None = None
    new_items: int | None = None
    new_seasons: int | None = None
    skipped: int | None = None
    checked: int | None = None
    found: int | None = None
    high: int | None = None
    errors: int | None = None
    confidence: str | None = None
    applied: int | None = None
    changed: int | None = None
    gave_up: int | None = None
    adopted: int | None = None
    kept: int | None = None
    unlocked: int | None = None
    restored: int | None = None
    saved: int | None = None
    scanned: int | None = None
    outcome: str | None = None
    run: int | None = None
    dry_run: bool | None = None
    added: int | None = None
    tagged: int | None = None
    present: int | None = None
    deleted: int | None = None


class JobBrief(Model):
    id: int
    kind: str
    title: str
    status: JobStatus
    done: int = 0
    total: int = 0
    message: str | None = None


class Job(JobBrief):
    result: JobResult | None = None
    created_at: int | None = None
    started_at: int | None = None
    finished_at: int | None = None


class Counts(Model):
    review: int
    review_kinds: dict[str, int]
    pending: int
    movies: int
    shows: int
    linked: int
    jobs: int
    match_open: int = 0
    queue: int = 0


class Status(Model):
    version: str
    setup_done: bool
    automation: bool
    last_sync: int
    counts: Counts
    jobs: list[JobBrief]


# -- auth --------------------------------------------------------------------------
class AuthState(Model):
    password_required: bool
    password_missing: bool  # sign-in is on, but APP_PASSWORD is not set
    signed_in: bool
    recovery: bool  # the database cannot be used, only a backup can be restored
    version: str


class LoginBody(Body):
    password: str


# -- dashboard -----------------------------------------------------------------------
class SetupSteps(Model):
    plex: bool
    libraries: bool
    sources: bool
    designers: bool


class Todo(Model):
    review: int
    pending: int
    problems: int
    unlinked_with_files: int
    detect_open: int
    match_open: int = 0
    flows_failed: int = 0
    franchises_review: int = 0


class RecentCard(Model):
    item_key: str
    title: str
    what: str | None = None
    type: str
    source_label: str | None = None
    designer: str | None = None
    origin_label: str
    at: int
    thumb: str


class LibraryFacts(Model):
    movies: int
    shows: int
    linked: int
    complete: int
    files: int  # poster files in the folders
    backup_files: int | None = None  # None: backup off
    backup_bytes: int | None = None
    exclusions: int
    collections: int = 0  # kept by flows
    queued: int = 0


class Overview(Model):
    setup_done: bool
    automation: bool
    steps: SetupSteps
    last_sync: int
    last_set_check: int
    todo: Todo
    recent: list[RecentCard]
    facts: LibraryFacts
    jobs: list[Job]
    flows: list[FlowCard]
    flow_adds: list[FlowAdd]
    schedule: list[ScheduleRow]


# -- library ---------------------------------------------------------------------------
class SeasonPoster(Model):
    id: str
    label: str
    thumb: str
    has_file: bool


class Card(Model):
    key: str
    title: str
    year: int | None = None
    type: Literal["movie", "show"]
    library_key: str | None = None
    thumb: str
    has_file: bool
    flag: Literal["problem", "review", "pending", "new"] | None = None
    complete: bool
    designer: str | None = None
    source_label: str | None = None
    files: int
    seasons: list[SeasonPoster] | None = None
    show_status: str | None = None


class FilterOption(Model):
    key: str
    label: str


class LibraryRef(Model):
    key: str
    title: str
    type: str


class LibraryPage(Model):
    cards: list[Card]
    total: int
    page: int
    pages: int
    page_size: int
    filters: list[FilterOption]
    libraries: list[LibraryRef]
    empty_library: bool


# -- one title -------------------------------------------------------------------------
class ItemInfo(Model):
    key: str
    type: Literal["movie", "show"]
    title: str
    year: int | None = None
    original_title: str | None = None
    search_title: str | None = None
    collection_name: str | None = None
    show_status: str | None = None
    folder: str | None = None
    local_folder: str | None = None
    tpdb_url: str | None = None
    library_key: str | None = None
    gone: bool = False


class SlotView(Model):
    id: str
    kind: Literal["movie", "show", "season"]
    season: int | None = None
    label: str
    file: str | None = None
    file_name: str | None = None
    folder_name: str | None = None
    thumb: str
    source: str | None = None
    source_label: str | None = None
    designer: str | None = None
    mode: str | None = None
    mode_label: str
    plex_state: str | None = None
    state: Literal["ok", "warn", "bad", "none"]
    state_text: str
    needs_force: bool
    applied_at: int | None = None
    pending: bool
    pending_since: int | None = None
    dismissed: bool
    gone: bool


class BindingView(Model):
    source: str
    source_label: str
    set_key: str
    set_title: str
    designer: str
    set_url: str | None = None
    bound_at: int | None = None
    checked_at: int | None = None
    state: str
    note: str | None = None


class HistoryRow(Model):
    id: int
    at: int
    item_key: str | None = None
    slot_id: str | None = None
    title: str
    action: str
    action_label: str
    origin: str | None = None
    origin_label: str
    source_label: str | None = None
    designer: str | None = None
    note: str | None = None
    archived: str | None = None


class ReviewBrief(Model):
    id: int
    kind: str
    kind_label: str
    reason: str
    season: int | None = None


class Link(Model):
    label: str
    url: str


class ItemDetail(Model):
    item: ItemInfo
    library: LibraryRef | None = None
    slots: list[SlotView]
    binding: BindingView | None = None
    history: list[HistoryRow]
    reviews: list[ReviewBrief]
    links: list[Link]
    complete: bool
    seasons: int
    specials: bool
    has_files: bool


# -- picker ----------------------------------------------------------------------------
class ImageView(Model):
    token: str
    thumb: str
    large: str | None = None  # 720 px wide, for the enlarged view on hover
    kind: str | None = None
    season: int | None = None
    label: str = ""
    language: str | None = None
    designer: str | None = None
    likes: int | None = None
    width: int | None = None
    height: int | None = None
    source: str
    selected: bool = False
    local: bool = False
    tmdb_id: int | None = None  # the movie a poster in a franchise's set is for


class SetView(Model):
    token: str
    source: str
    source_label: str
    set_key: str
    title: str
    designer: str
    url: str | None = None
    loaded: bool
    images: list[ImageView]
    rank: int | None = None
    covers: list[int] = []
    missing: list[int] = []
    has_main: bool = True
    complete: bool = False
    hidden: bool = False
    bound: bool = False
    more: int = 0


class SetsResponse(Model):
    type: Literal["movie", "show"]
    sets: list[SetView]
    errors: dict[str, str]
    seasons: list[int]
    tpdb_url: str | None = None
    tpdb_sure: bool = False
    missing: dict[str, str] = {}  # how to turn on MediUX or ThePosterDB, while one is off


class Images(Model):
    images: list[ImageView]


class OnlineSource(Model):
    key: str
    label: str
    missing: str | None = None  # what to do before the source can be used
    error: str | None = None
    images: list[ImageView]


class OnlineResponse(Model):
    sources: list[OnlineSource]


class ApplyBody(Body):
    slot: str
    token: str


class BindBody(Body):
    token: str
    image_index: int | None = None
    replace_all: bool = True
    review: int | None = None


class TokenBody(Body):
    token: str


class SlotBody(Body):
    slot: str


class UrlBody(Body):
    url: str


class ImageUrlBody(Body):
    url: str
    kind: str = "movie"
    season: int | None = None


class TpdbSaved(Model):
    message: str
    url: str


# -- review, pending, match -------------------------------------------------------------
class ComparePair(Model):
    slot: str
    label: str
    current: str
    other: str


class SetSummary(Model):
    title: str
    designer: str | None = None
    source_label: str
    url: str | None = None


class CurrentPoster(Model):
    slot: str
    label: str
    thumb: str
    large: str
    file: bool  # the file in the folder; else what Plex shows


class ReviewView(Model):
    id: int
    kind: str
    kind_label: str
    item_key: str
    title: str
    year: int | None = None
    type: str | None = None
    season: int | None = None
    reason: str
    created_at: int | None = None
    thumb: str
    candidates: list[SetView]
    seasons: list[int]
    errors: dict[str, str]
    pairs: list[ComparePair]
    changes: list[ComparePair]
    set: SetSummary | None = None
    confidence: Literal["high", "medium"] | None = None
    via: str | None = None
    slot: str | None = None
    current: list[CurrentPoster] = []  # what the slots show now (new titles and seasons), to keep


class KindCount(Model):
    key: str
    label: str
    count: int


class ReviewsPage(Model):
    reviews: list[ReviewView]
    kinds: list[KindCount]
    total: int


class ConfirmAll(Model):
    ok: bool = True
    message: str
    count: int


class PendingRow(Model):
    slot: str
    item_key: str
    title: str
    year: int | None = None
    season: int | None = None
    thumb: str
    pending: bool
    pending_since: int | None = None
    checked_at: int | None = None
    set_title: str | None = None
    designer: str | None = None
    source_label: str | None = None
    note: str | None = None  # why the last check of the set changed nothing


class PendingPage(Model):
    rows: list[PendingRow]
    max_days: int


class DetectStats(Model):
    shows: int
    movies: int
    complete: int
    job: Job | None = None


class BackupView(Model):
    enabled: bool
    files: int
    bytes: int
    folder: str


# -- history and log --------------------------------------------------------------------
class HistoryPage(Model):
    rows: list[HistoryRow]
    page: int
    pages: int
    total: int


class LogRow(Model):
    id: int
    at: int
    level: Literal["info", "warning", "error"]
    area: str | None = None
    message: str
    item_key: str | None = None
    title: str | None = None


class LogPage(Model):
    rows: list[LogRow]


# -- settings ---------------------------------------------------------------------------
class PathMap(Model):
    plex: str
    local: str


class Designer(Model):
    source: Literal["any", "mediux", "tpdb"] = "any"
    name: str


class SettingsValues(Model):
    """Editable settings; secrets only say whether they are set."""
    setup_done: bool
    plex_url: str
    plex_token: bool
    path_maps: list[PathMap]
    naming_movie: Literal["auto", "poster", "file"]
    naming_show: Literal["auto", "poster", "show", "folder"]
    naming_season: Literal["auto", "root", "root_plain", "folder"]
    keep_png: bool
    conflicts: Literal["archive", "keep"]
    unlock_fields: bool
    verify_plex: bool
    archive_keep: int
    backup_posters: bool
    plex_poster_files: Literal["off", "movies", "all"]
    mediux_enabled: bool
    mediux_quality: Literal["original", "optimized"]
    mediux_api: str
    mediux_site: str
    tpdb_enabled: bool
    tpdb_email: str
    tpdb_password: bool
    tpdb_base: str
    tpdb_delay: float
    tpdb_pages: int
    flaresolverr_enabled: bool
    flaresolverr_url: str
    tmdb_enabled: bool
    tmdb_key: bool
    tmdb_api: str
    tmdb_image: str
    tmdb_languages: str
    fanart_enabled: bool
    fanart_key: bool
    fanart_client_key: bool
    fanart_api: str
    tvmaze_enabled: bool
    tvmaze_api: str
    allow_private_urls: bool
    mdblist_enabled: bool
    mdblist_key: bool
    mdblist_api: str
    trakt_enabled: bool
    trakt_client_id: bool
    trakt_api: str
    flixpatrol_enabled: bool
    flixpatrol_base: str
    flixpatrol_delay: float
    imdb_enabled: bool
    letterboxd_enabled: bool
    letterboxd_delay: float
    ratings_days: int
    runs_keep_days: int
    radarr_enabled: bool
    radarr_url: str
    radarr_external_url: str
    radarr_key: bool
    sonarr_enabled: bool
    sonarr_url: str
    sonarr_external_url: str
    sonarr_key: bool
    tautulli_enabled: bool
    tautulli_url: str
    tautulli_key: bool
    tracearr_enabled: bool
    tracearr_url: str
    tracearr_key: bool
    queue_days: int
    franchise_posters: bool
    franchise_label: str
    automation: bool
    designers: list[Designer]
    use_mediux_follows: bool
    source_order: list[str]
    auto_new: bool
    auto_require_complete: bool
    auto_count_specials: bool
    auto_collection_consistency: bool
    poll_minutes: int
    folder_check_hours: int
    set_check_hours: int
    wait_max_days: int
    set_changes: Literal["notify", "apply"]
    detect_movies: bool
    discord_enabled: bool
    discord_webhook: bool
    discord_events: dict[str, bool]
    base_url: str
    hook_token: str


class LibraryView(Model):
    key: str
    title: str
    type: str
    enabled: bool
    locations: list[str]


class Hooks(Model):
    sonarr: str
    radarr: str
    plex: str


class Follows(Model):
    """Designers followed and hidden on MediUX, as last read (signed in, or with the old MediUX API)."""
    follow: list[str]
    hide: list[str]
    at: int | None = None  # when they were read

class MediuxSignIn(Model):
    """A code waiting to be approved on MediUX."""
    user_code: str
    verification_uri: str
    verification_uri_complete: str | None = None
    expires_at: int


class MediuxAccount(Model):
    connected: bool
    username: str | None = None
    connected_at: int | None = None
    needs_reconnect: bool = False  # MediUX ended the sign-in
    pending: MediuxSignIn | None = None
    error: str | None = None  # why the last sign-in failed


class NamingDetected(Model):
    movie: str | None = None
    show: str | None = None
    season: str | None = None


class EventOption(Model):
    key: str
    label: str


class SettingsView(Model):
    values: SettingsValues
    libraries: list[LibraryView]
    hooks: Hooks
    discord_events: list[EventOption]
    naming_detected: NamingDetected
    follows: Follows
    franchise_label: str  # the word Plex appends to the franchise names
    data_dir: str
    version: str


class Saved(Model):
    ok: bool = True
    saved: list[str]


class Libraries(Model):
    libraries: list[LibraryView]


class EnabledBody(Body):
    enabled: list[str]


class PathExample(Model):
    plex: str
    local: str
    readonly: bool = False


class PathCheck(Model):
    checked: int
    ok: int
    missing: int
    readonly: int
    examples: list[PathExample]


class TestBody(Body):
    value: str | None = None
    extra: str | None = None


class TestResult(Model):
    ok: bool
    message: str


def dump(model: type[Model], data: Any) -> Any:
    """Validate a dict against a model (used where a router returns plain dicts)."""
    return model.model_validate(data)


# -- lists -----------------------------------------------------------------------
RunStatus = Literal["running", "ok", "partial", "error"]
MatchStatus = Literal["matched", "uncertain", "failed", "excluded"]
MediaKind = Literal["movie", "show"]


class FieldOption(Model):
    value: str
    label: str


class SourceField(Model):
    key: str
    label: str
    type: Literal["text", "number", "decimal", "select", "multi", "bool", "tokens", "lookup"]
    options: list[FieldOption]
    default: Any = None
    required: bool
    placeholder: str | None = None
    suggestions: list[str]
    min: float | None = None
    max: float | None = None
    when: dict[str, list[str]] | None = None
    step: float | None = None
    dynamic: str | None = None
    hint: str | None = None


class ListSource(Model):
    key: str
    label: str
    fields: list[SourceField]
    missing: str | None = None


class ListSources(Model):
    sources: list[ListSource]


class PreviewBody(Body):
    source: str
    params: dict[str, Any] = {}


class RunBrief(Model):
    id: int
    source: str
    source_ref: str
    label: str
    started_at: int | None = None
    finished_at: int | None = None
    status: RunStatus
    error: str | None = None
    total: int
    matched: int
    uncertain: int
    failed: int
    excluded: int


class RunsPage(Model):
    runs: list[RunBrief]


class MediaView(Model):
    id: int
    kind: MediaKind
    tmdb_id: int | None = None
    imdb_id: str | None = None
    tvdb_id: int | None = None
    title: str
    original_title: str | None = None
    year: int | None = None
    status: str | None = None
    seasons: int | None = None
    poster: str | None = None
    imdb_rating: float | None = None
    imdb_votes: int | None = None
    rt_critics: int | None = None
    rt_audience: int | None = None
    ratings_at: int | None = None


class Candidate(Model):
    kind: MediaKind
    tmdb_id: int
    title: str
    original_title: str | None = None
    year: int | None = None
    popularity: float = 0
    similarity: float | None = None
    poster: str | None = None


class EntryList(Model):
    run_id: int
    label: str
    position: int | None = None


class EntryView(Model):
    id: int
    run_id: int
    position: int | None = None
    title: str
    year: int | None = None
    kind: MediaKind | None = None
    ids: dict[str, Any]
    url: str | None = None
    extra: dict[str, Any]
    fingerprint: str
    status: MatchStatus
    method: str | None = None
    score: float | None = None
    error: str | None = None
    media: MediaView | None = None
    plex_key: str | None = None
    candidates: list[Candidate]
    source: str | None = None
    label: str | None = None
    lists: list[EntryList] | None = None


class RunDetail(RunBrief):
    params: dict[str, Any]
    notes: list[str]
    previous: int | None = None
    entries: list[EntryView]


class ProblemsPage(Model):
    rows: list[EntryView]
    cleared: int = 0  # unresolved titles that were cleared from this list


class MatchesPage(Model):
    rows: list[EntryView]
    total: int
    page: int
    per_page: int


class FixBody(Body):
    kind: MediaKind
    tmdb_id: int


class Changed(Model):
    ok: bool = True
    changed: int = 0
    message: str | None = None


class OverrideView(Model):
    id: int
    source: str
    fingerprint: str
    title: str
    year: int | None = None
    kind: MediaKind | None = None
    ignore: bool
    media: MediaView | None = None
    created_at: int | None = None


class OverridesPage(Model):
    rows: list[OverrideView]


class ExclusionView(Model):
    id: int | None = None  # Programarr's own exclusion; None: only on Radarr's or Sonarr's list
    scope: str
    reason: str | None = None
    created_at: int | None = None
    media: MediaView | None = None  # None when the title was never read from a list
    plex_key: str | None = None
    title: str
    year: int | None = None
    kind: MediaKind
    service: Literal["radarr", "sonarr"] | None = None  # also on that service's exclusion list
    external_id: int | None = None  # TMDB id (Radarr) or TVDB id (Sonarr)
    pending: bool = False  # waits to be written to Radarr or Sonarr


class ExclusionsPage(Model):
    rows: list[ExclusionView]
    synced_at: int | None = None
    services: list[Literal["radarr", "sonarr"]] = []
    errors: list[str] = []


class ExclusionBody(Body):
    media_id: int | None = None
    kind: MediaKind | None = None
    tmdb_id: int | None = None
    reason: str | None = None


class MediaSearch(Model):
    results: list[Candidate]


class MdblistListView(Model):
    id: int
    name: str
    slug: str
    user: str
    items: int | None = None
    dynamic: bool
    mediatype: str


class MdblistLists(Model):
    lists: list[MdblistListView]


class TracearrServers(Model):
    servers: list[str]


class TmdbProviderOption(Model):
    id: int
    name: str


class TmdbProviders(Model):
    providers: list[TmdbProviderOption]


class ArrLink(Model):
    """Where a title stands in Radarr or Sonarr; service is None when that one is not set up."""

    service: Literal["radarr", "sonarr"] | None = None
    label: str | None = None
    present: bool = False
    monitored: bool | None = None
    downloaded: bool | None = None
    url: str | None = None
    error: str | None = None


class MissingSeason(Model):
    number: int
    episodes: int | None = None
    air_date: str | None = None
    poster: str | None = None
    sonarr: Literal["monitored", "unmonitored", "absent"] | None = None
    files: int | None = None


class MissingSeasons(Model):
    """Seasons Plex does not have yet (from TMDB and Sonarr)."""

    seasons: list[MissingSeason]
    sonarr_url: str | None = None


# -- flows -----------------------------------------------------------------------------
FlowRunStatus = Literal["running", "ok", "partial", "error"]
NodeCategory = Literal["source", "filter", "output"]


class NodeFact(Model):
    """One labelled setting of an output, e.g. Profile: HD-1080p."""
    label: str
    value: str


class NodeTypePort(Model):
    key: str
    label: str


class FlowPosition(Model):
    x: float = 0
    y: float = 0


class FlowNode(Model):
    id: str
    type: str
    config: dict[str, Any] = {}
    position: FlowPosition = FlowPosition()


class FlowEdge(Model):
    source: str
    port: str
    target: str


class FlowGraph(Model):
    nodes: list[FlowNode] = []
    edges: list[FlowEdge] = []


class FlowProblem(Model):
    node: str | None = None
    message: str


class CollectionTotals(Model):
    """What the collection outputs of a run changed."""
    outputs: int
    added: int
    removed: int
    queued: int
    missing: int
    failed: int


class MdblistTotals(Model):
    added: int
    removed: int
    present: int
    failed: int


class PlaylistTotals(MdblistTotals):
    moved: int
    skipped: int


class FlowRunBrief(Model):
    id: int
    flow_id: int
    flow_name: str
    flow_version: int
    trigger: Literal["manual", "schedule"]
    dry_run: bool
    started_at: int | None = None
    finished_at: int | None = None
    status: FlowRunStatus
    error: str | None = None
    titles: int
    added: int
    tagged: int
    present: int
    skipped: int
    failed: int
    collections: CollectionTotals | None = None
    mdblist: MdblistTotals | None = None
    playlists: PlaylistTotals | None = None


class FlowView(Model):
    id: int
    name: str
    version: int
    schedule: str | None = None
    schedule_text: str
    enabled: bool
    dry_run: bool
    next_run_at: int | None = None
    created_at: int | None = None
    updated_at: int | None = None
    problems: list[FlowProblem]
    summaries: dict[str, str]
    facts: dict[str, list[NodeFact]] = {}  # outputs: profile, folder, tags
    ports: dict[str, list[NodeTypePort]]  # outputs per node; a filter's depend on its rules
    outputs: list[str]
    nodes: int
    last_run: FlowRunBrief | None = None
    graph: FlowGraph | None = None


class FlowsPage(Model):
    flows: list[FlowView]


class FlowCreate(Body):
    name: str
    graph: FlowGraph | None = None
    schedule: str | None = None


class FlowTemplate(Model):
    key: str
    name: str
    description: str
    library: Literal["movie", "show"]


class FlowTemplates(Model):
    templates: list[FlowTemplate]


class FlowUpdate(Body):
    """Only the fields sent change. schedule null (or empty) means manual."""
    name: str | None = None
    graph: FlowGraph | None = None
    schedule: str | None = None
    enabled: bool | None = None
    dry_run: bool | None = None


class FlowRunBody(Body):
    dry_run: bool | None = None


class FlowCheckBody(Body):
    graph: FlowGraph


class FlowCheck(Model):
    problems: list[FlowProblem]
    summaries: dict[str, str]  # one line per node, for the editor
    facts: dict[str, list[NodeFact]] = {}  # outputs: profile, folder, tags
    ports: dict[str, list[NodeTypePort]]


class ScheduleCheck(Model):
    ok: bool
    schedule: str | None = None
    text: str
    next_run_at: int | None = None
    message: str | None = None


class PortCount(Model):
    key: str
    label: str
    count: int


class CompareList(Model):
    ref: str
    name: str | None = None  # the list's title on MDBList
    run: int | None = None
    error: str | None = None


class CompareView(Model):
    lists: list[CompareList]
    both: int
    flow_only: list[MediaView]
    list_only: list[MediaView]


class GroupedPreviewItem(Model):
    group_id: str
    name: str
    title: str
    count: int
    capped: int
    examples: list[str]
    status: str
    collection_id: int | None = None
    conflict: str | None = None


class GroupedExcluded(Model):
    group_id: str
    name: str
    count: int
    reason: str


class GroupedConflict(Model):
    group_id: str
    name: str
    title: str
    reason: str


class GroupedRetained(Model):
    collection_id: int
    group_id: str
    name: str
    title: str
    reason: str


class GroupedPreview(Model):
    dimension: str
    frozen: str | None = None
    ungrouped: int = 0
    groups: list[GroupedPreviewItem] = []
    excluded: list[GroupedExcluded] = []
    conflicts: list[GroupedConflict] = []
    retained: list[GroupedRetained] = []


class PlaylistMember(Model):
    title: str
    kind: str


class PlaylistPreview(Model):
    action: str
    item_count: int | None = None
    removed_count: int | None = None
    skipped_count: int | None = None
    items: list[PlaylistMember]
    removed: list[str]
    skipped: list[str]
    frozen: str | None = None


class RunNode(Model):
    id: str
    type: str
    label: str
    category: str
    summary: str
    facts: list[NodeFact] = []  # outputs: profile, folder, tags
    count_in: int
    ports: list[PortCount]
    entries: dict[str, int] | None = None
    run: int | None = None
    error: str | None = None
    compare: CompareView | None = None
    collection_id: int | None = None  # a collection output: its collection
    playlist: PlaylistPreview | None = None
    grouped: GroupedPreview | None = None  # a grouped collections output: its preview and sync result


class FlowRunDetail(FlowRunBrief):
    notes: list[str]
    current: bool
    nodes: list[RunNode]
    sources: list[RunBrief]
    previous: int | None = None
    next: int | None = None


class FlowRunsPage(Model):
    runs: list[FlowRunBrief]
    total: int
    page: int
    pages: int


class TraceStep(Model):
    node: str
    type: str = ""
    label: str
    category: str
    port: str | None = None
    port_label: str
    detail: str


class FlowTitle(Model):
    media: MediaView
    outcomes: list[TraceStep]
    steps: list[TraceStep]


class FlowTitlesPage(Model):
    rows: list[FlowTitle]
    counts: dict[str, int]
    total: int
    page: int
    pages: int


class NodeTypeView(Model):
    type: str
    label: str
    category: NodeCategory
    inputs: bool
    ports: list[NodeTypePort]
    fields: list[SourceField]  # for a filter with rules: the fields of one rule
    hint: str | None = None  # what it needs and whose data it uses, above the fields
    missing: str | None = None
    rules: bool = False  # one output per rule, plus No match
    each_default: bool | None = None  # a title fitting several rules goes to each of them


class NodeTypes(Model):
    types: list[NodeTypeView]


class ArrProfile(Model):
    id: int
    name: str


class ArrRootFolder(Model):
    path: str
    free_space: int | None = None


class ArrTag(Model):
    id: int
    label: str


class ArrOptions(Model):
    service: Literal["radarr", "sonarr"]
    configured: bool
    profiles: list[ArrProfile]
    root_folders: list[ArrRootFolder]
    tags: list[ArrTag]
    error: str | None = None


# -- database backups ---------------------------------------------------------------------------
BackupKind = Literal["nightly", "manual", "before-restore", "before-update"]


class DatabaseBackup(Model):
    name: str
    kind: BackupKind
    made_at: int
    bytes: int
    problem: str | None = None  # why this version cannot restore it


class DatabaseBackups(Model):
    backups: list[DatabaseBackup]  # the newest first
    folder: str
    keep: dict[BackupKind, int]  # how many of each
    next: int | None  # the next nightly one
    problem: str | None  # why the database in use cannot be used


class DatabaseRestore(Body):
    name: str


# -- dashboard ----------------------------------------------------------------------------------
class ScheduleRow(Model):
    key: str
    label: str
    interval: int | None = None  # seconds; None when off
    last: int | None = None
    next: int | None = None  # None: off, paused or unknown
    state: Literal["on", "off", "paused"]


class CompareSummary(Model):
    """A run's MDBList comparisons, added up over its outputs."""
    lists: list[CompareList]
    both: int
    flow_only: int
    list_only: int


class FlowCard(FlowView):
    compare: CompareSummary | None = None


class FlowAdd(Model):
    """A title a live run added to Radarr or Sonarr."""
    media: MediaView
    service: Literal["radarr", "sonarr"]
    flow_id: int
    flow_name: str
    run_id: int
    at: int | None = None
    plex_key: str | None = None


Overview.model_rebuild()


# -- collections -------------------------------------------------------------------
CollectionState = Literal["in_plex", "queued", "missing"]
PlayState = Literal["server", "viewer"]  # whose: always the server account's or that of whoever opens a collection


class CollectionCounts(Model):
    in_plex: int
    queued: int
    missing: int


class DateRange(Model):
    start: str  # 'MM-DD'
    end: str  # 'MM-DD', the day included; before start = over the turn of the year


class CollectionSchedule(Model):
    dates: list[DateRange]  # empty = all year
    days: list[int]  # ISO weekdays, 1 = Monday; empty = every day
    active: bool  # within its dates and weekdays today
    next_change: str | None = None  # ISO date it is next shown or hidden


class CollectionBrief(Model):
    id: int
    title: str  # as in Plex, or the name before the first run
    name_template: str
    library_key: str
    library: str
    kind: MediaKind
    flow_id: int | None = None
    flow_name: str | None = None
    in_flow: bool  # False: its output was removed, the collection stays in Plex
    live: bool  # its flow is live: Plex follows the runs
    sync_mode: Literal["mirror", "append"]
    item_order: Literal["list", "release", "alpha"]
    max_items: int
    plex_key: str | None = None
    show_recommended: bool
    show_home: bool
    show_shared: bool
    schedule: CollectionSchedule | None = None  # dates and weekdays it is shown on, None = always
    image: str
    poster_source: str | None = None
    synced_at: int | None = None
    error: str | None = None
    counts: CollectionCounts
    group_dimension: str | None = None
    group_name: str | None = None
    group_note: str | None = None
    smart: bool = False
    smart_rule: SmartRuleBody | None = None
    smart_query: str | None = None
    smart_summary: str | None = None
    play_state: PlayState | None = None  # as saved, of smart collections only
    pending_create: bool = False


class CollectionsPage(Model):
    collections: list[CollectionBrief]


class CollectionTitle(Model):
    media: MediaView
    state: CollectionState
    position: int | None = None
    service: Literal["radarr", "sonarr"] | None = None
    item_key: str | None = None
    queued_at: int | None = None
    expires_at: int | None = None


class CollectionDetail(CollectionBrief):
    titles: list[CollectionTitle]


class DateRangeBody(Body):
    start: str
    end: str


class ScheduleBody(Body):
    dates: list[DateRangeBody] = []
    days: list[int] = []


class CollectionUpdate(Body):
    show_recommended: bool | None = None
    show_home: bool | None = None
    show_shared: bool | None = None
    schedule: ScheduleBody | None = None  # both lists empty: always


# -- Home and Recommended (phase 4b) ---------------------------------------------------------------------
HubKind = Literal["builtin", "managed", "franchise", "other"]


class HomeRow(Model):
    entry: str  # 'collection:<id>' or 'hub:<identifier>'
    identifier: str  # Plex' row, e.g. movie.recentlyadded or custom.collection.1.1234
    title: str
    kind: HubKind  # Plex' own row, a collection kept here, a franchise or another collection
    collection_id: int | None = None
    franchise_id: int | None = None
    image: str | None = None
    pinned: bool  # keeps its place when the order rotates
    listed: bool  # in Manage Recommendations; False: shown nowhere yet
    recommended: bool
    home: bool
    shared: bool
    active: bool  # False: out of its dates or weekdays, so Plex shows it nowhere
    schedule: CollectionSchedule | None = None


class FeaturedEntry(Model):
    collection_id: int
    title: str
    image: str
    sort_title: str | None = None  # as set in Plex


class HomeLibrary(Model):
    key: str
    title: str
    type: Literal["movie", "show"]
    saved: bool  # an order is kept here
    rotation: str | None = None  # like a flow's schedule; None = no rotation
    rotation_label: str | None = None
    next_rotation_at: int | None = None
    rotated_at: int | None = None
    applied_at: int | None = None
    error: str | None = None


class HomeLibraries(Model):
    libraries: list[HomeLibrary]


class HomeView(HomeLibrary):
    rows: list[HomeRow]
    hidden: list[HomeRow]  # collections in the library that Plex shows nowhere yet
    featured: list[FeaturedEntry]  # collections kept here that come first in the Collections tab
    others: list[FeaturedEntry]  # the other collections kept here, A–Z


class HomeSave(Body):
    order: list[str]
    pinned: list[str] = []
    rotation: str | None = None


class HomeReorder(Body):
    order: list[str]  # some of the library's rows in their new order; the others keep their places


class HubVisibility(Body):
    entry: str
    recommended: bool
    home: bool
    shared: bool


class FeaturedSave(Body):
    featured: list[int]


class OtherCollection(Model):
    key: str
    title: str
    library_key: str
    library: str
    count: int
    smart: bool
    automatic: bool  # made by Plex from TMDB's movie collections (franchises)
    image: str
    updated_at: int | None = None
    labels: list[str]


class OtherCollections(Model):
    collections: list[OtherCollection]
    error: str | None = None


class KeysBody(Body):
    keys: list[str]


class TpdbResult(Model):
    id: str
    title: str
    year: int | None = None
    url: str


class TpdbResults(Model):
    results: list[TpdbResult]
    error: str | None = None


class CollectionImages(Model):
    images: list[ImageView]
    error: str | None = None


class QueueEntry(Model):
    collection_id: int
    collection: str
    media: MediaView
    service: Literal["radarr", "sonarr"] | None = None
    queued_at: int | None = None
    expires_at: int | None = None


class QueuePage(Model):
    entries: list[QueueEntry]
    days: int


class PlexLibrary(Model):
    key: str
    title: str
    type: str


class PlexLibraries(Model):
    libraries: list[PlexLibrary]


class PlexValue(Model):
    id: str
    name: str
    note: str | None = None  # some of their movies, where others have the same name


class PlexValues(Model):
    values: list[PlexValue]  # the first matches
    total: int


# -- smart rule preview (T06) ----------------------------------------------------------------------
SmartRuleField = Literal["genre", "unplayed", "added_at"]
SmartRuleOperator = Literal["is", "is_not", "in_last", "not_in_last"]
SmartTimeUnit = Literal["d", "w", "m", "y"]
SmartSortKey = Literal[
    "added_desc",
    "added_asc",
    "release_desc",
    "release_asc",
    "title_asc",
    "title_desc",
    "rating_desc",
    "random",
]


class SmartRuleCondition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field: SmartRuleField
    op: SmartRuleOperator
    value: StrictStr | StrictBool | None = None
    amount: StrictInt | None = None
    unit: SmartTimeUnit | None = None


class SmartRuleBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    conditions: list[SmartRuleCondition]
    sort: SmartSortKey = "added_desc"
    limit: StrictInt | None = 25


class SmartPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    library_key: StrictStr
    rule: SmartRuleBody
    page: StrictInt = 1
    page_size: StrictInt = 20


class SmartOption(Model):
    value: str
    label: str


class SmartRuleOptions(Model):
    libraries: list[PlexLibrary]
    selected_library: str | None = None
    genres: list[SmartOption]
    sorts: list[SmartOption]
    units: list[SmartOption]
    server: str | None = None
    account: str | None = None
    smart_supported: bool = True
    support_note: str | None = None
    viewer_supported: bool = True  # False: this Plex is too old for the play state of the viewer
    viewer_note: str | None = None
    unsupported: list[str]
    error: str | None = None


class SmartSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    library_key: StrictStr
    title: StrictStr
    rule: SmartRuleBody
    play_state: PlayState | None = None  # None: as saved before, the server account's for a new collection


class SmartSaveResponse(Model):
    collection: CollectionBrief
    changed: bool
    recovered: bool = False
    message: str


class SmartCollectionsPage(Model):
    collections: list[CollectionBrief]


class SmartPreviewItem(Model):
    key: str
    title: str
    year: int | None = None
    added_at: int | None = None
    watched: bool
    genres: list[str]
    in_programarr: bool


class SmartPreviewResponse(Model):
    library_key: str
    library: str
    server: str | None = None
    account: str | None = None
    query: str
    summary: str
    rolling_dates: bool
    total: int
    capped_total: int
    limit: int | None = None
    page: int
    pages: int
    page_size: int
    items: list[SmartPreviewItem]
    play_state: PlayState | None = None  # what Plex uses for a saved collection now; None = not known or not saved
    unsupported: list[str]


# -- franchises ------------------------------------------------------------------
FranchiseState = Literal["review", "applied", "plex", "failed"]


class FranchiseBrief(Model):
    id: int
    title: str  # Plex' name, e.g. «Mission: Impossible Filmreihe»
    name: str  # the name on the poster, in one line
    library_key: str
    library: str
    count: int
    state: FranchiseState
    error: str | None = None
    image: str  # the poster from here, or the one Plex shows (state plex)
    applied_at: int | None = None
    designer: str | None = None  # of the set linked for its movies
    source_label: str | None = None


class FranchiseCounts(Model):
    review: int = 0
    applied: int = 0
    plex: int = 0
    failed: int = 0


class FranchisesPage(Model):
    franchises: list[FranchiseBrief]
    counts: FranchiseCounts
    enabled: bool
    automation: bool
    preparing: bool  # proposals are being made
    error: str | None = None


class FranchiseLayout(Model):
    lines: list[str]
    size: int
    fitted: bool
    overflow: bool  # a line runs past the right margin


class FranchiseDetail(FranchiseBrief):
    label: str
    auto_title: str  # the name from Plex' name
    poster_title: str | None = None  # typed by hand, line breaks kept
    poster_size: int | None = None  # set by hand
    min_size: int
    max_size: int
    layout: FranchiseLayout
    background: str | None = None  # the stored background
    background_label: str | None = None
    background_source: str | None = None
    background_auto: bool
    poster: str | None = None  # the poster from here, full size
    plex_image: str  # what Plex shows
    tmdb_url: str | None = None
    in_plex: bool


class FranchiseBackgroundGroup(Model):
    key: str
    title: str
    year: int | None = None
    images: list[ImageView]


class FranchiseBackgrounds(Model):
    groups: list[FranchiseBackgroundGroup]
    proposal: str | None = None  # token of the proposed background
    error: str | None = None


class FranchiseMovie(Model):
    """A movie of the series, in the library or not."""
    tmdb_id: int
    title: str
    year: int | None = None
    date: str | None = None  # release
    item_key: str | None = None  # None: not in the library
    thumb: str | None = None
    has_file: bool = False
    origin: str | None = None  # where the poster comes from
    linked: bool = False  # follows the franchise's set
    pending: bool = False


class FranchiseMovies(Model):
    """A film series in one library: its movies and the poster set they follow."""
    library_key: str
    library: str
    tmdb_id: int
    title: str
    count: int  # movies in the library
    franchise_id: int | None = None  # the collection Plex made of it
    image: str | None = None
    movies: list[FranchiseMovie]
    binding: BindingView | None = None
    links: list[Link] = []


class FranchiseLookup(Model):
    franchise: FranchiseMovies | None = None
    error: str | None = None


class FranchiseSets(Model):
    """Sets for a franchise. covers and missing of a set are TMDB ids of movies in the library."""
    sets: list[SetView]
    errors: dict[str, str]
    tpdb_url: str | None = None
    missing: dict[str, str] = {}  # how to turn on MediUX or ThePosterDB, while one is off


class FranchiseApply(Body):
    title: str | None = None  # None: from Plex' name
    size: int | None = None  # None: fitted
    background: str | None = None  # image token; None keeps the background
    proposal: bool = False  # back to the proposed background



# -- overlays ---------------------------------------------------------------------------------------
OverlayCorner = Literal["tl", "tr", "bl", "br"]
OverlaySize = Literal["s", "m", "l"]
RatingSource = Literal["mdblist", "imdb", "tmdb", "trakt", "letterboxd", "tomatoes"]


class RatingOverlay(Body):
    on: bool
    source: RatingSource
    corner: OverlayCorner
    size: OverlaySize


class QualityOverlay(Body):
    on: bool
    dovi: bool = True  # off: Dolby Vision shows as HDR
    corner: OverlayCorner
    size: OverlaySize


class StatusOverlay(Body):
    on: bool = False
    new: bool = True  # shows: new episode, season, show; movies: new release
    finale: bool = True  # shows: season and series finale
    countdown: bool = True  # shows: next episode, a season's return
    new_days: Literal[3, 7, 14, 30] = 7
    countdown_days: Literal[14, 30, 60] = 30
    language: Literal["en", "de"] = "en"
    dates: Literal["full", "short", "numeric"] = "full"  # December 9, Dec 9, 12/9; 9. Dezember, 9. Dez., 9.12.
    size: OverlaySize = "m"


class OverlayLoaded(Model):
    rating: bool
    quality: bool
    status: bool


class OverlayConfig(Body):
    rating: RatingOverlay
    quality: QualityOverlay
    status: StatusOverlay = StatusOverlay()


class OverlaySummary(Model):
    titles: int = 0
    with_overlays: int = 0  # titles with a value to show
    drawn: int = 0  # posters carrying overlays now
    pending: int = 0  # dry run: posters a live run would change
    plex_posters: int = 0  # titles without a file: Plex' poster is kept as file first
    no_values: int = 0
    removed: int = 0  # posters removed on purpose: left alone
    lost: int = 0  # original gone, overlays not drawn again
    failed: int = 0
    live: bool = False


class OverlaySample(Model):
    item_key: str
    title: str
    year: int | None = None
    type: str
    rating: float | None = None
    quality: str | None = None
    status: str | None = None  # the band's text as of today
    has_file: bool
    drawn: str | None = None  # what the file in the folder carries, live


class OverlaySourceOption(Model):
    value: RatingSource
    label: str


class OverlayLibrary(Model):
    key: str
    title: str
    type: str
    mode: Literal["dry_run", "live"]
    drawn: int


class OverlayLibraries(Model):
    libraries: list[OverlayLibrary]
    sources: list[OverlaySourceOption]
    mdblist: bool  # an MDBList key is set (ratings)


class OverlayView(Model):
    key: str
    title: str
    type: str
    mode: Literal["dry_run", "live"]
    config: OverlayConfig
    saved: bool
    summary: OverlaySummary | None = None
    run_at: int | None = None
    live_at: int | None = None
    error: str | None = None
    running: bool  # a run for this library is queued or running
    samples: list[OverlaySample]
    unsupported: list[str]  # video details Plex cannot filter by (4k, hdr, dovi)
    mdblist: bool
    arr: bool  # Sonarr (shows) or Radarr (movies) is set up: dates for the status band
    arr_error: str | None = None  # the last request for those dates failed
    loaded: OverlayLoaded  # which values the library has had at least once
