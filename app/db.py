"""SQLite storage. One connection, guarded by a lock; the app runs in one process."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = 22
IN_CHUNK = 500  # values per IN (...) in query_in; SQLite allows 32766 variables (999 before 3.32)

SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS libraries (
  key TEXT PRIMARY KEY, title TEXT, type TEXT, enabled INTEGER DEFAULT 0,
  locations TEXT DEFAULT '[]', baseline_at INTEGER, synced_at INTEGER
);

CREATE TABLE IF NOT EXISTS items (
  key TEXT PRIMARY KEY, library_key TEXT, type TEXT,
  title TEXT, original_title TEXT, year INTEGER, sort_title TEXT,
  tmdb_id TEXT, tvdb_id TEXT, imdb_id TEXT,
  folder TEXT, files TEXT DEFAULT '[]',
  added_at INTEGER, updated_at INTEGER, thumb TEXT,
  locked TEXT DEFAULT '[]',
  is_new INTEGER DEFAULT 0, first_seen INTEGER, synced_at INTEGER, gone INTEGER DEFAULT 0,
  search_title TEXT, search_year INTEGER, tpdb_url TEXT, tpdb_sure INTEGER DEFAULT 0, details_at INTEGER,
  collection_id TEXT, collection_name TEXT,
  show_status TEXT, status_at INTEGER
);
CREATE INDEX IF NOT EXISTS items_lib ON items(library_key);

CREATE TABLE IF NOT EXISTS seasons (
  key TEXT PRIMARY KEY, show_key TEXT, number INTEGER, title TEXT,
  added_at INTEGER, folder TEXT, locked TEXT DEFAULT '[]', thumb TEXT,
  first_seen INTEGER, synced_at INTEGER, gone INTEGER DEFAULT 0, is_new INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS seasons_show ON seasons(show_key);

CREATE TABLE IF NOT EXISTS slots (
  id TEXT PRIMARY KEY, item_key TEXT NOT NULL, kind TEXT NOT NULL, season INTEGER,
  file TEXT, file_sha1 TEXT, file_size INTEGER, file_mtime REAL,
  source TEXT, set_key TEXT, image_id TEXT, image_modified TEXT, designer TEXT, source_url TEXT,
  mode TEXT, applied_at INTEGER, written_sha1 TEXT,
  plex_state TEXT, plex_checked_at INTEGER,
  waiting INTEGER DEFAULT 0, waiting_since INTEGER, wait_checked_at INTEGER, wait_given_up INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS slots_item ON slots(item_key);

CREATE TABLE IF NOT EXISTS bindings (
  item_key TEXT PRIMARY KEY, source TEXT, set_key TEXT, set_title TEXT, designer TEXT, set_url TEXT,
  bound_at INTEGER, bound_by TEXT, checked_at INTEGER, set_updated TEXT,
  snapshot TEXT DEFAULT '{}', state TEXT DEFAULT 'ok', note TEXT
);

CREATE TABLE IF NOT EXISTS reviews (
  id INTEGER PRIMARY KEY AUTOINCREMENT, item_key TEXT, season INTEGER, kind TEXT, reason TEXT,
  data TEXT DEFAULT '{}', created_at INTEGER, status TEXT DEFAULT 'open', resolved_at INTEGER
);
CREATE INDEX IF NOT EXISTS reviews_status ON reviews(status, kind);

CREATE TABLE IF NOT EXISTS history (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER, item_key TEXT, slot_id TEXT, action TEXT,
  path TEXT, archived TEXT, source TEXT, set_key TEXT, image_id TEXT, designer TEXT,
  origin TEXT, note TEXT
);
CREATE INDEX IF NOT EXISTS history_item ON history(item_key);

CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, title TEXT, status TEXT,
  done INTEGER DEFAULT 0, total INTEGER DEFAULT 0, message TEXT, result TEXT,
  created_at INTEGER, started_at INTEGER, finished_at INTEGER
);

CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER, level TEXT, area TEXT,
  message TEXT, item_key TEXT, data TEXT
);
CREATE INDEX IF NOT EXISTS events_at ON events(at);

CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, value TEXT, expires_at INTEGER);

CREATE TABLE IF NOT EXISTS hashes (key TEXT PRIMARY KEY, p TEXT, d TEXT, g TEXT, at INTEGER);
"""

# Phase 2: list sources, the shared media cache and the match log.
SCHEMA_V2 = """
CREATE TABLE IF NOT EXISTS media_cache (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('movie','show')),
  tmdb_id INTEGER, imdb_id TEXT, tvdb_id INTEGER,
  title TEXT NOT NULL, original_title TEXT, year INTEGER, release_date TEXT,
  genres TEXT,
  language TEXT, countries TEXT, seasons INTEGER, status TEXT,
  poster_path TEXT, popularity REAL,
  imdb_rating REAL, imdb_votes INTEGER, rt_critics INTEGER, rt_audience INTEGER,
  meta_at INTEGER, ratings_at INTEGER,
  UNIQUE (kind, tmdb_id)
);
CREATE INDEX IF NOT EXISTS media_cache_imdb ON media_cache (imdb_id);
CREATE INDEX IF NOT EXISTS media_cache_tvdb ON media_cache (tvdb_id);

CREATE TABLE IF NOT EXISTS parser_runs (
  id INTEGER PRIMARY KEY,
  flow_run_id INTEGER,
  source TEXT NOT NULL,
  source_ref TEXT NOT NULL,
  label TEXT,
  started_at INTEGER, finished_at INTEGER,
  status TEXT CHECK (status IN ('running','ok','partial','error')), error TEXT,
  params TEXT, notes TEXT,
  raw_count INTEGER, matched INTEGER, uncertain INTEGER, failed INTEGER, excluded INTEGER
);
CREATE INDEX IF NOT EXISTS parser_runs_ref ON parser_runs (source_ref, id);

CREATE TABLE IF NOT EXISTS parser_entries (
  id INTEGER PRIMARY KEY,
  run_id INTEGER NOT NULL REFERENCES parser_runs(id) ON DELETE CASCADE,
  position INTEGER, raw_title TEXT, raw_year INTEGER, raw_kind TEXT, raw_ids TEXT,
  raw_url TEXT, extra TEXT,
  fingerprint TEXT NOT NULL,
  method TEXT,
  media_id INTEGER REFERENCES media_cache(id),
  status TEXT NOT NULL CHECK (status IN ('matched','uncertain','failed','excluded')),
  score REAL, candidates TEXT,
  error TEXT
);
CREATE INDEX IF NOT EXISTS parser_entries_status ON parser_entries (status, run_id);
CREATE INDEX IF NOT EXISTS parser_entries_run ON parser_entries (run_id, position);
CREATE INDEX IF NOT EXISTS parser_entries_fp ON parser_entries (fingerprint);

CREATE TABLE IF NOT EXISTS parser_overrides (
  id INTEGER PRIMARY KEY,
  source TEXT NOT NULL DEFAULT '',
  fingerprint TEXT NOT NULL,
  media_id INTEGER REFERENCES media_cache(id),
  ignore INTEGER NOT NULL DEFAULT 0,
  note TEXT, created_at INTEGER,
  UNIQUE (source, fingerprint)
);

CREATE TABLE IF NOT EXISTS exclusions (
  id INTEGER PRIMARY KEY,
  media_id INTEGER NOT NULL REFERENCES media_cache(id),
  scope TEXT NOT NULL DEFAULT 'global',
  reason TEXT, created_at INTEGER,
  UNIQUE (media_id, scope)
);
"""


# Phase 3: flows (a JSON graph of nodes) and their history, title by title.
SCHEMA_V3 = """
CREATE TABLE IF NOT EXISTS flows (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  graph TEXT NOT NULL,  -- JSON: nodes [{id, type, config, position}], edges [{source, port, target}]
  version INTEGER NOT NULL DEFAULT 1,
  schedule TEXT,  -- cron (5 fields) or 'every:6h'; NULL = manual only
  enabled INTEGER NOT NULL DEFAULT 1,
  dry_run INTEGER NOT NULL DEFAULT 1,
  next_run_at INTEGER, created_at INTEGER, updated_at INTEGER
);

CREATE TABLE IF NOT EXISTS flow_runs (
  id INTEGER PRIMARY KEY,
  flow_id INTEGER NOT NULL REFERENCES flows(id) ON DELETE CASCADE,
  flow_version INTEGER NOT NULL,
  trigger TEXT,  -- manual | schedule
  dry_run INTEGER NOT NULL,
  started_at INTEGER, finished_at INTEGER,
  status TEXT CHECK (status IN ('running','ok','partial','error')),
  error TEXT, notes TEXT,
  stats TEXT  -- JSON: titles per node and port, outcomes, comparisons
);
CREATE INDEX IF NOT EXISTS flow_runs_flow ON flow_runs (flow_id, id);

CREATE TABLE IF NOT EXISTS flow_trace (
  run_id INTEGER NOT NULL REFERENCES flow_runs(id) ON DELETE CASCADE,
  media_id INTEGER NOT NULL REFERENCES media_cache(id),
  node_id TEXT NOT NULL,
  port TEXT,  -- sources: out; filters: rule ids, match, no_match or a switch port; outputs: added, present, skipped, failed (tagged in older runs)
  detail TEXT,  -- e.g. 'IMDb 7.1 < 7.5' or Radarr's response
  PRIMARY KEY (run_id, media_id, node_id)
);
CREATE INDEX IF NOT EXISTS flow_trace_node ON flow_trace (run_id, node_id, port);
CREATE INDEX IF NOT EXISTS parser_runs_flow ON parser_runs (flow_run_id);
"""


# Phase 3: the import list exclusions of Radarr and Sonarr, kept in step with Programarr's both ways.
SCHEMA_V4 = """
CREATE TABLE IF NOT EXISTS arr_exclusions (
  service TEXT NOT NULL CHECK (service IN ('radarr','sonarr')),
  external_id INTEGER NOT NULL,  -- TMDB id (Radarr) or TVDB id (Sonarr)
  arr_id INTEGER,  -- the entry's id there, NULL until written there
  title TEXT, year INTEGER,
  state TEXT NOT NULL DEFAULT 'synced' CHECK (state IN ('synced','add','remove')),  -- add/remove: to write there
  added_at INTEGER,  -- first seen on that list, or excluded in Programarr
  PRIMARY KEY (service, external_id)
);
"""


# Phase 4: Plex collections built by flow outputs, with their titles. A title Radarr or Sonarr has but Plex
# not yet stays queued until it arrives (or the queue time runs out).
SCHEMA_V5 = """
CREATE TABLE IF NOT EXISTS collections (
  id INTEGER PRIMARY KEY,
  flow_id INTEGER REFERENCES flows(id) ON DELETE SET NULL,
  node_id TEXT,
  in_flow INTEGER NOT NULL DEFAULT 1,  -- 0: its node or flow is gone, the collection stays in Plex
  library_key TEXT NOT NULL,
  name_template TEXT NOT NULL,
  sync_mode TEXT NOT NULL DEFAULT 'mirror' CHECK (sync_mode IN ('mirror','append')),
  item_order TEXT NOT NULL DEFAULT 'list' CHECK (item_order IN ('list','release','alpha')),
  max_items INTEGER NOT NULL DEFAULT 0,  -- 0 = no limit
  plex_key TEXT, plex_library TEXT, title TEXT,  -- the collection as it stands in Plex
  sort_applied TEXT,  -- the collection order last set in Plex
  show_recommended INTEGER NOT NULL DEFAULT 0,
  show_home INTEGER NOT NULL DEFAULT 0,
  show_shared INTEGER NOT NULL DEFAULT 0,
  visibility_applied TEXT,  -- the flags last written, e.g. '1,1,0'
  poster TEXT,  -- file under /data/collections, NULL = the picture Plex makes
  poster_source TEXT,  -- where it came from, for the page
  poster_applied TEXT,  -- the Plex key it was uploaded to
  created_at INTEGER, synced_at INTEGER, error TEXT,
  UNIQUE (flow_id, node_id)
);

CREATE TABLE IF NOT EXISTS collection_items (
  collection_id INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
  media_id INTEGER NOT NULL REFERENCES media_cache(id),
  position INTEGER,
  state TEXT NOT NULL CHECK (state IN ('in_plex','queued','missing')),
  item_key TEXT,  -- Plex rating key while in Plex
  service TEXT,  -- radarr | sonarr while queued
  queued_at INTEGER, expires_at INTEGER,
  first_at INTEGER,  -- first in the flow's result
  PRIMARY KEY (collection_id, media_id)
);
CREATE INDEX IF NOT EXISTS collection_items_state ON collection_items (state, collection_id);
"""


# Phase 4: posters drawn here for the collections Plex makes itself from TMDB's movie collections (franchises).
# A franchise is known by its guid, which stays when Plex makes the collection again under a new key.
SCHEMA_V6 = """
CREATE TABLE IF NOT EXISTS franchises (
  id INTEGER PRIMARY KEY,
  guid TEXT NOT NULL,  -- plex://collection/…
  library_key TEXT NOT NULL,
  plex_key TEXT,  -- rating key at the last sync
  title TEXT NOT NULL DEFAULT '',  -- Plex' name, e.g. «Mission: Impossible Filmreihe»
  plex_thumb TEXT,  -- the poster Plex shows
  item_count INTEGER NOT NULL DEFAULT 0,
  in_plex INTEGER NOT NULL DEFAULT 1,  -- 0: gone from Plex at the last sync
  tmdb_id INTEGER,  -- the TMDB collection
  mode TEXT NOT NULL DEFAULT 'auto' CHECK (mode IN ('auto','plex')),  -- plex: keep the poster Plex shows
  poster_title TEXT,  -- the name typed by hand, line breaks kept; NULL = from Plex' name
  poster_size INTEGER,  -- text size set by hand (px); NULL = fitted
  background TEXT,  -- image reference (JSON) of the background, a copy is under /data/franchises/<id>
  background_auto INTEGER NOT NULL DEFAULT 1,  -- 1: proposed here, 0: chosen by hand
  render_key TEXT,  -- what the stored poster was drawn from
  applied_key TEXT,  -- render_key of the poster uploaded to Plex
  applied_to TEXT,  -- the rating key it went to
  applied_poster TEXT,  -- Plex' id for the uploaded image (upload://…): another one selected means a choice in Plex
  applied_thumb TEXT,  -- the collection's thumb after the upload
  applied_at INTEGER,
  error TEXT,
  tried_at INTEGER,  -- last attempt by a sync; after an error the next one waits a day
  created_at INTEGER, seen_at INTEGER,
  UNIQUE (guid, library_key)
);
"""

# A franchise that was there when Programarr first listed its library waits for Apply even with automation on.
SCHEMA_V7 = """
ALTER TABLE franchises ADD COLUMN existing INTEGER NOT NULL DEFAULT 0;
"""


# Phase 4b: the order of the rows on Home and under Recommended (one per library in Plex), the collections
# put first in a library's Collections tab, rotation, and dates and weekdays when a collection is shown.
SCHEMA_V8 = """
CREATE TABLE IF NOT EXISTS hub_order (
  library_key TEXT NOT NULL,
  context TEXT NOT NULL CHECK (context IN ('home','library')),
  entry TEXT NOT NULL,  -- 'collection:<id>' (kept here) or 'hub:<identifier>' (Plex' own rows, other collections)
  position INTEGER NOT NULL,
  pinned INTEGER NOT NULL DEFAULT 0,  -- home: stays in its place when the order rotates
  PRIMARY KEY (library_key, context, entry)
);

CREATE TABLE IF NOT EXISTS hub_libraries (
  library_key TEXT PRIMARY KEY,
  rotation TEXT,  -- like a flow's schedule: 'every:1d' or cron; NULL = off
  next_rotation_at INTEGER, rotated_at INTEGER,
  applied_at INTEGER,  -- the order last written to Plex
  error TEXT
);

ALTER TABLE collections ADD COLUMN active_dates TEXT;  -- JSON [["12-01","12-26"]], NULL = all year
ALTER TABLE collections ADD COLUMN active_days TEXT;  -- ISO weekdays '5,6,7', NULL = every day
ALTER TABLE collections ADD COLUMN active INTEGER NOT NULL DEFAULT 1;  -- the dates and weekdays at the last check
ALTER TABLE collections ADD COLUMN sort_title TEXT;  -- the sort title set in Plex, NULL = Plex' own
"""

SCHEMA_V9 = """
CREATE TABLE IF NOT EXISTS overlay_libraries (
  library_key TEXT PRIMARY KEY,
  mode TEXT NOT NULL DEFAULT 'dry_run' CHECK (mode IN ('dry_run','live')),
  config TEXT NOT NULL,  -- JSON: the overlays drawn, each with corner and size, the rating with its source
  changed_at INTEGER, run_at INTEGER, live_at INTEGER,
  summary TEXT,  -- JSON: counts of the last run
  error TEXT
);

CREATE TABLE IF NOT EXISTS overlay_state (
  slot_id TEXT PRIMARY KEY,  -- poster slot whose file carries overlays (movie and show posters)
  item_key TEXT NOT NULL,
  original TEXT NOT NULL,  -- the clean poster, under /data/originals
  original_sha1 TEXT NOT NULL,
  drawn_sha1 TEXT,  -- the file written to the folder
  inputs TEXT,  -- checksum of the original, the values and the options drawn
  drawn TEXT,  -- JSON: what is on the poster
  drawn_at INTEGER
);
CREATE INDEX IF NOT EXISTS overlay_state_item ON overlay_state (item_key);

ALTER TABLE media_cache ADD COLUMN scores TEXT;  -- JSON: MDBList score and each source's score, 0-100
ALTER TABLE items ADD COLUMN video TEXT;  -- '4k,hdr,dovi' as far as Plex knows, '' none, NULL not asked yet
ALTER TABLE items ADD COLUMN video_at INTEGER;
ALTER TABLE items ADD COLUMN episodes INTEGER;  -- shows: episodes in Plex
"""

SCHEMA_V10 = """
ALTER TABLE items ADD COLUMN dates TEXT;  -- JSON from Sonarr (episodes around today) or Radarr (release)
ALTER TABLE items ADD COLUMN dates_at INTEGER;
"""

SCHEMA_V11 = """
-- New titles and seasons wait here for the automation, so a sync that breaks off does not lose them.
ALTER TABLE items ADD COLUMN auto_pending INTEGER NOT NULL DEFAULT 0;
ALTER TABLE seasons ADD COLUMN auto_pending INTEGER NOT NULL DEFAULT 0;
"""

SCHEMA_V12 = """
-- A push can be retried after a restart. Only a complete mirror snapshot can remove Plex members.
ALTER TABLE collections ADD COLUMN membership_library TEXT;
ALTER TABLE collections ADD COLUMN mirror_complete INTEGER NOT NULL DEFAULT 0;
ALTER TABLE collections ADD COLUMN push_pending INTEGER NOT NULL DEFAULT 0;
UPDATE collections SET membership_library = library_key, push_pending = error IS NOT NULL
WHERE plex_library IS NULL OR plex_library = library_key;
"""

SCHEMA_V13 = """
-- MediUX moved to a public API (api.mediux.io): personal tokens are no longer used, and the old
-- addresses, stored only where someone set them, give way to the new defaults.
DELETE FROM settings WHERE key = 'mediux_token';
DELETE FROM settings WHERE key = 'mediux_api' AND value IN ('"https://images.mediux.io"', '"https://images.mediux.io/"');
DELETE FROM settings WHERE key = 'mediux_site' AND value IN ('"https://mediux.pro"', '"https://mediux.pro/"');
UPDATE bindings SET set_url = replace(set_url, 'https://mediux.pro/', 'https://mediux.io/')
WHERE source = 'mediux' AND set_url LIKE 'https://mediux.pro/%';
"""


SCHEMA_V14 = """
-- The last live run's explicit sort title, separate from the value last applied in Plex.
ALTER TABLE collections ADD COLUMN custom_sort_title TEXT;

-- A new list belongs to one output, even after a rename or restart. Never adopt a list by name.
CREATE TABLE mdblist_outputs (
  flow_id INTEGER NOT NULL REFERENCES flows(id) ON DELETE CASCADE,
  node_id TEXT NOT NULL,
  list_id INTEGER NOT NULL,
  PRIMARY KEY (flow_id, node_id)
);
"""

SCHEMA_V15 = """
-- Unresolved titles cleared from the match log's list. The runs keep them; one shows up in the list again
-- when a later run ends differently for it, for example with candidates for a title that had none.
CREATE TABLE cleared_matches (
  source TEXT NOT NULL,
  fingerprint TEXT NOT NULL,
  outcome TEXT NOT NULL,  -- status and method of the entry
  PRIMARY KEY (source, fingerprint, outcome)
);
"""

# Clear any legacy persisted overrides for fixed upstream service URLs so trusted defaults apply on upgrade.
SCHEMA_V16 = """
DELETE FROM settings WHERE key IN (
  'mediux_api', 'mediux_site', 'tpdb_base', 'tmdb_api', 'tmdb_image',
  'fanart_api', 'tvmaze_api', 'mdblist_api', 'trakt_api', 'flixpatrol_base'
);
"""

# Grouped collections: multiple owned child rows per (flow_id, node_id), distinguished by
# (library_key, group_dimension, group_id), plus pending_create for lost create response recovery.
SCHEMA_V17 = """
CREATE TABLE collections_v17 (
  id INTEGER PRIMARY KEY,
  flow_id INTEGER REFERENCES flows(id) ON DELETE SET NULL,
  node_id TEXT,
  in_flow INTEGER NOT NULL DEFAULT 1,
  library_key TEXT NOT NULL,
  name_template TEXT NOT NULL,
  sync_mode TEXT NOT NULL DEFAULT 'mirror' CHECK (sync_mode IN ('mirror','append')),
  item_order TEXT NOT NULL DEFAULT 'list' CHECK (item_order IN ('list','release','alpha')),
  max_items INTEGER NOT NULL DEFAULT 0,
  plex_key TEXT, plex_library TEXT, title TEXT,
  sort_applied TEXT,
  show_recommended INTEGER NOT NULL DEFAULT 0,
  show_home INTEGER NOT NULL DEFAULT 0,
  show_shared INTEGER NOT NULL DEFAULT 0,
  visibility_applied TEXT,
  poster TEXT,
  poster_source TEXT,
  poster_applied TEXT,
  created_at INTEGER, synced_at INTEGER, error TEXT,
  active_dates TEXT,
  active_days TEXT,
  active INTEGER NOT NULL DEFAULT 1,
  sort_title TEXT,
  membership_library TEXT,
  mirror_complete INTEGER NOT NULL DEFAULT 0,
  push_pending INTEGER NOT NULL DEFAULT 0,
  custom_sort_title TEXT,
  group_dimension TEXT,
  group_id TEXT,
  group_name TEXT,
  group_note TEXT,
  pending_create TEXT
);

INSERT INTO collections_v17 (
  id, flow_id, node_id, in_flow, library_key, name_template, sync_mode, item_order, max_items,
  plex_key, plex_library, title, sort_applied, show_recommended, show_home, show_shared,
  visibility_applied, poster, poster_source, poster_applied, created_at, synced_at, error,
  active_dates, active_days, active, sort_title, membership_library, mirror_complete, push_pending,
  custom_sort_title
)
SELECT
  id, flow_id, node_id, in_flow, library_key, name_template, sync_mode, item_order, max_items,
  plex_key, plex_library, title, sort_applied, show_recommended, show_home, show_shared,
  visibility_applied, poster, poster_source, poster_applied, created_at, synced_at, error,
  active_dates, active_days, active, sort_title, membership_library, mirror_complete, push_pending,
  custom_sort_title
FROM collections;

DROP TABLE collections;
ALTER TABLE collections_v17 RENAME TO collections;

CREATE UNIQUE INDEX IF NOT EXISTS collections_ordinary_owner
  ON collections (flow_id, node_id)
  WHERE flow_id IS NOT NULL AND group_dimension IS NULL;

CREATE UNIQUE INDEX IF NOT EXISTS collections_grouped_owner
  ON collections (flow_id, node_id, library_key, group_dimension, group_id)
  WHERE flow_id IS NOT NULL AND group_dimension IS NOT NULL;
"""

SCHEMA_V18 = """
-- The poster set a franchise is linked to, for its movies in one library. The franchise is TMDB's movie collection,
-- so the link also holds while Plex has too few of its movies to make a collection.
CREATE TABLE franchise_sets (
  library_key TEXT NOT NULL,
  tmdb_id INTEGER NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL, set_key TEXT NOT NULL, set_title TEXT, designer TEXT, set_url TEXT,
  linked_at INTEGER, checked_at INTEGER,
  movies TEXT NOT NULL DEFAULT '[]',  -- JSON: TMDB ids of the series' movies
  items TEXT NOT NULL DEFAULT '[]',  -- JSON: keys of the movies the link has reached; what became of each is the user's
  state TEXT NOT NULL DEFAULT 'ok', note TEXT,
  PRIMARY KEY (library_key, tmdb_id)
);
"""

SCHEMA_V19 = """
-- Composite indexes for hot lookups: last history action per slot, open reviews per item,
-- and active-item external ID lookups (including MULTI-INDEX OR for webhook and Plex copy matching).
CREATE INDEX IF NOT EXISTS history_slot_id ON history(slot_id, id);
CREATE INDEX IF NOT EXISTS reviews_item_status ON reviews(item_key, status);
CREATE INDEX IF NOT EXISTS items_tmdb ON items(gone, type, tmdb_id);
CREATE INDEX IF NOT EXISTS items_tvdb ON items(gone, type, tvdb_id);
CREATE INDEX IF NOT EXISTS items_imdb ON items(gone, type, imdb_id);
"""

SCHEMA_V20 = """
-- Owned native Plex smart collections (Task 07): stored in collections alongside flow collections
-- so Home/Recommended placement, schedules, posters and bulk-cleanup protection work uniformly.
ALTER TABLE collections ADD COLUMN smart INTEGER NOT NULL DEFAULT 0;
ALTER TABLE collections ADD COLUMN smart_rule TEXT;
ALTER TABLE collections ADD COLUMN smart_query TEXT;
"""

SCHEMA_V21 = """
-- Whose play state the rule of a smart collection uses in Plex: 'server' (the server account, as before)
-- or 'viewer' (whoever opens it). Separate from where the collection is shown.
ALTER TABLE collections ADD COLUMN play_state TEXT NOT NULL DEFAULT 'server';
"""

SCHEMA_V22 = """
-- Local ownership only. A pending, unique working title lets a retry recover a lost POST response.
CREATE TABLE playlist_outputs (
  flow_id INTEGER NOT NULL REFERENCES flows(id) ON DELETE CASCADE,
  node_id TEXT NOT NULL,
  machine TEXT NOT NULL,
  account TEXT NOT NULL,
  playlist_id TEXT,
  pending_title TEXT,
  CHECK ((playlist_id IS NULL) != (pending_title IS NULL)),
  PRIMARY KEY (flow_id, node_id),
  UNIQUE (machine, account, playlist_id)
);
"""


class Unusable(RuntimeError):
    """The database does not fit this version of the app. The message is for the user."""


def version(path: Path) -> int | None:
    """The schema of a database, also when it is only in the log beside it. This changes neither of them. None when the
    database is missing or damaged."""
    try:
        with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)) as conn:
            return conn.execute("PRAGMA user_version").fetchone()[0]
    except sqlite3.Error:
        return None


def _usable(schema: int) -> None:
    if schema > SCHEMA_VERSION:
        raise Unusable("The database comes from a newer version of Programarr "
                       f"(schema {schema}, this version knows {SCHEMA_VERSION}).")


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        _usable(version(self.path) or 0)  # before it is opened for writing, which already changes its files
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
        try:
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.execute("PRAGMA busy_timeout=5000")
            self._private()
            self._migrate()
        except BaseException:
            self.conn.close()
            raise

    def _private(self) -> None:
        """The database holds the keys of Plex, Radarr, Sonarr and the sources: for its owner only,
        whatever UMASK the media files need (SQLite gives -wal and -shm the same rights)."""
        for path in (self.path, self.path.with_name(self.path.name + "-wal"),
                     self.path.with_name(self.path.name + "-shm")):
            try:
                if path.exists():
                    path.chmod(0o600)
            except OSError:
                pass

    # -- schema ---------------------------------------------------------
    def _migrate(self) -> None:
        """Brings the tables up to this version, all at once or not at all. At the start of the app, db_backup keeps a
        copy before."""
        current = self.conn.execute("PRAGMA user_version").fetchone()[0]
        if current == SCHEMA_VERSION:
            return
        _usable(current)
        with self.lock:
            script = ""
            if current < 1:
                script += SCHEMA_V1
            if current < 2:
                script += SCHEMA_V2
            if current < 3:
                script += SCHEMA_V3
            if current < 4:
                script += SCHEMA_V4
            if current < 5:
                script += SCHEMA_V5
            if current < 6:
                script += SCHEMA_V6
            if current < 7:
                script += SCHEMA_V7
            if current < 8:
                script += SCHEMA_V8
            if current < 9:
                script += SCHEMA_V9
            if current < 10:
                script += SCHEMA_V10
            if current < 11:
                script += SCHEMA_V11
            if current < 12:
                script += SCHEMA_V12
            if current < 13:
                script += SCHEMA_V13
            if current < 14:
                script += SCHEMA_V14
            if current < 15:
                script += SCHEMA_V15
            if current < 16:
                script += SCHEMA_V16
            if current < 17:
                script += SCHEMA_V17
            if current < 18:
                script += SCHEMA_V18
            if current < 19:
                script += SCHEMA_V19
            if current < 20:
                script += SCHEMA_V20
            if current < 21:
                script += SCHEMA_V21
            if current < 22:
                script += SCHEMA_V22
            # executescript commits on its own, so the whole migration is one script.
            # PRAGMA foreign_keys=OFF must run outside the transaction so DROP TABLE collections
            # during SCHEMA_V17 does not cascade-delete collection_items.
            toggle_fk = current < 17
            if toggle_fk:
                self.conn.execute("PRAGMA foreign_keys=OFF")
            try:
                self.conn.executescript(f"BEGIN;\n{script}\nPRAGMA user_version={SCHEMA_VERSION};\nCOMMIT;")
            except sqlite3.Error as exc:
                raise Unusable(f"The database could not be updated from schema {current} to {SCHEMA_VERSION}: {exc}.") from exc
            finally:
                if toggle_fk:
                    self.conn.execute("PRAGMA foreign_keys=ON")
            if toggle_fk:
                issues = self.conn.execute("PRAGMA foreign_key_check").fetchall()
                if issues:
                    raise RuntimeError(f"Database foreign key check failed after migration: {issues}")

    # -- helpers --------------------------------------------------------
    @contextmanager
    def transaction(self):
        with self.lock:
            self.conn.execute("BEGIN")
            try:
                yield self.conn
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            else:
                self.conn.execute("COMMIT")

    def execute(self, sql: str, params: Iterable[Any] | dict = ()) -> sqlite3.Cursor:
        with self.lock:
            return self.conn.execute(sql, params)

    def executemany(self, sql: str, rows: Iterable[Iterable[Any]]) -> None:
        with self.lock:
            self.conn.executemany(sql, rows)

    def query(self, sql: str, params: Iterable[Any] | dict = ()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def one(self, sql: str, params: Iterable[Any] | dict = ()) -> dict | None:
        with self.lock:
            row = self.conn.execute(sql, params).fetchone()
            return dict(row) if row else None

    def query_in(self, sql: str, values: Iterable[Any], before: Iterable[Any] = (),
                 after: Iterable[Any] = ()) -> list[dict]:
        """A query with "IN ({marks})" for many values, run in chunks: SQLite caps the variables of a
        statement. The rows come chunk by chunk, so an ORDER BY holds only within a chunk."""
        values = list(values)
        rows: list[dict] = []
        for start in range(0, len(values), IN_CHUNK):
            chunk = values[start:start + IN_CHUNK]
            marks = ",".join("?" for _ in chunk)
            rows += self.query(sql.replace("{marks}", marks), [*before, *chunk, *after])
        return rows

    def scalar(self, sql: str, params: Iterable[Any] | dict = (), default: Any = None) -> Any:
        with self.lock:
            row = self.conn.execute(sql, params).fetchone()
            return row[0] if row and row[0] is not None else default

    def upsert(self, table: str, key_cols: tuple[str, ...], values: dict) -> None:
        cols = list(values.keys())
        placeholders = ",".join("?" for _ in cols)
        updates = ",".join(f"{c}=excluded.{c}" for c in cols if c not in key_cols)
        sql = (
            f"INSERT INTO {table} ({','.join(cols)}) VALUES ({placeholders}) "
            f"ON CONFLICT({','.join(key_cols)}) DO "
            + (f"UPDATE SET {updates}" if updates else "NOTHING")
        )
        self.execute(sql, [values[c] for c in cols])

    def update(self, table: str, key_col: str, key: Any, values: dict) -> None:
        if not values:
            return
        sets = ",".join(f"{c}=?" for c in values)
        self.execute(f"UPDATE {table} SET {sets} WHERE {key_col}=?", [*values.values(), key])

    def update_where(self, table: str, where: dict, values: dict) -> None:
        """UPDATE for a row with a key of several columns."""
        if not values:
            return
        sets = ",".join(f"{c}=?" for c in values)
        conditions = " AND ".join(f"{c}=?" for c in where)
        self.execute(f"UPDATE {table} SET {sets} WHERE {conditions}", [*values.values(), *where.values()])

    def close(self) -> None:
        with self.lock:
            self.conn.close()


_db: Database | None = None
problem: str | None = None  # why the app runs without a database, until a backup is restored


def init(path: Path) -> Database:
    global _db
    close()
    _db = Database(path)
    return _db


def close() -> None:
    """The one in use, if there is one."""
    global _db
    if _db is not None:
        _db.close()
    _db = None


def get() -> Database:
    if _db is None:
        raise RuntimeError("Database not initialised")
    return _db


def now() -> int:
    return int(time.time())


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def loads(value: str | None, default: Any = None) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default
