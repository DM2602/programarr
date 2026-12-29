# Programarr Codebase Review

**Audited commit**: `941e2b80c67d0c2e3be12baedcf5ea193428e64b` (`main`, 2026-12-27)
**Scope**: Static review of backend (`app/`), frontend (`frontend/src/`), Docker/Compose, CI workflows (`.github/workflows/`), dependency manifests, and git commit history on `main` (24 commits).
**Reviewer**: Antigravity

> The audit itself changed no code. Its findings, locations and evidence describe the audited commit; the
> **Status** table and lines say what has been fixed since (2026-12-28).

---

## 1. Summary

Programarr is well-structured for a self-hosted companion app and shows strong baseline security hygiene: authentication stays locked by default without `APP_PASSWORD`, state-changing API requests require the custom `X-Programarr: 1` CSRF header, SQLite databases are restricted to `0o600` (with WAL/SHM files included), PyYAML uses a safe loader, `app/http.py` provides both `origin`-pinned redirects and SSRF-checked public fetching, and GitHub Actions workflows pin actions to full commit SHAs with minimal permissions. A scan of all 24 commits on `main` found no leaked secrets or sensitive files.

The main issues found are targeted gaps where existing defenses are not applied uniformly: stored write-only secrets can be exfiltrated via `/api/test/{what}` or editable upstream API base URLs, login throttling relies solely on an un-limited `asyncio.sleep(0.6)`, several external/setting URLs are rendered into `href` without scheme validation, and multiple credential-bearing clients and third-party image fetchers bypass `origin=` pinning or `http.fetch_public()`. Beyond security, there are two edge-case crash bugs (including a JSON-path expression in SQLite that can crash dashboard queries on quote characters in `node_id`), two SQLite/API scaling bottlenecks, and minor CI/reproducibility/hygiene items.

### Findings by severity

| Severity | Count |
| --- | ---: |
| Critical | 0 |
| High | 4 |
| Medium | 6 |
| Low | 4 |
| Nit | 2 |
| **Total** | **16** |

### Status

| Finding | Severity | Status |
| --- | --- | --- |
| `SEC-01` | High | ✅ Done, [#26](https://github.com/DM2602/programarr/pull/26) |
| `SEC-02` | High | ✅ Done, [#27](https://github.com/DM2602/programarr/pull/27) |
| `SEC-03` | High | ✅ Done, [#26](https://github.com/DM2602/programarr/pull/26) |
| `SEC-04` | High | ✅ Done, [#29](https://github.com/DM2602/programarr/pull/29) |
| `BUG-01` | Medium | ✅ Done, [#25](https://github.com/DM2602/programarr/pull/25) |
| `BUG-02` | Medium | ✅ Done, [#25](https://github.com/DM2602/programarr/pull/25) |
| `SEC-05` | Medium | ✅ Done, [#27](https://github.com/DM2602/programarr/pull/27) |
| `SEC-06` | Medium | ✅ Done, [#29](https://github.com/DM2602/programarr/pull/29) |
| `PERF-01` | Medium | Open |
| `PERF-02` | Medium | Open |
| `SEC-07` | Low | ✅ Done, [#25](https://github.com/DM2602/programarr/pull/25) |
| `BUG-03` | Low | ✅ Done, [#25](https://github.com/DM2602/programarr/pull/25) |
| `CI-01` | Low | Partly done, [#25](https://github.com/DM2602/programarr/pull/25) |
| `CI-02` | Low | ✅ Done, [#25](https://github.com/DM2602/programarr/pull/25) |
| `CLEAN-01` | Nit | Open |
| `CLEAN-02` | Nit | Open |

### Checks and verification performed

- **Static audit**: Manual review of `app/`, `frontend/src/`, `Dockerfile`, `docker-compose*.yml`, `docker/entrypoint.sh`, `.github/workflows/*.yml`, `pyproject.toml`, `requirements*.txt`, `frontend/package.json`, `docs/remote-access.md`, and `AGENTS.md` at `941e2b8`.
- **Git history secret scan**: Scanned all 24 commits reachable from `main` via the GitHub Commits API for sensitive filenames (`.env`, keys, DBs, tokens) and secret patterns (`ghp_`, `gho_`, `AIza`, private keys, Discord webhook URLs, JWTs). **Result**: 0 hits.
- **Code search**: Searched repository code for `dangerouslySetInnerHTML`, `innerHTML`, `verify=False`, `subprocess`, `eval(`, `TODO`, `FIXME`, `href=`, and secret prefixes. No unsafe sinks (`eval`, `subprocess`, `innerHTML`, `verify=False`) were found. Note: secondary keyword searches via GitHub Code Search hit the search API rate limit (see Section 3).
- **CI status observed**: Latest **Checks** workflow run [`#52127761079`](https://github.com/DM2602/programarr/actions/runs/52127761079) (commit `fa837d2`, squash-merged into `main` as `941e2b8`) **passed**:
  - `Python tests`: `python -m pytest -q` passed.
  - `Web app`: `npm run types && git diff --exit-code -- src/api/schema.d.ts` and `npm run build` (`tsc --noEmit && vite build`) passed.
- **Not run locally**: No local workspace checkout was created, so local `pytest`, Playwright E2E, `npm audit`, `pip-audit`, `ruff`, `mypy`, and `gitleaks` were not executed locally (see Section 3).

---

## 2. Findings

### Critical

None found. No active secret leaks, unauthenticated admin routes, or direct command/SQL injections were identified.

---

### High

#### `SEC-01` — Stored API keys and tokens can be exfiltrated via `/api/test/{what}` and editable upstream API URLs
- **Status**: ✅ Done in [#26](https://github.com/DM2602/programarr/pull/26).
- **Location**: `app/web/system.py:373`, `app/web/system.py:149`, `app/web/system.py:250`
- **Category**: Security
- **Confidence**: High
- **Issue**: [#21](https://github.com/DM2602/programarr/issues/21)
- **Description**: Programarr treats stored service secrets (`plex_token`, `radarr_key`, `sonarr_key`, `tautulli_key`, `tracearr_key`, `tmdb_key`, `fanart_key`, `mdblist_key`, `trakt_client_id`, `tpdb_password`, `tpdb_cookies`, `mediux_account`) as write-only (`settings.public_view()` exposes only booleans). However, `POST /api/test/{what}` accepts an arbitrary `body.extra` URL while falling back to the stored secret when `body.value` is omitted, sending `X-Plex-Token`, `X-Api-Key`, `Authorization: Bearer`, or `apikey` directly to an attacker-controlled endpoint. Additionally, `POST /api/settings` allows editing fixed third-party API base URLs (`tmdb_api`, `fanart_api`, `mdblist_api`, `trakt_api`, `mediux_api`, `tpdb_base`) without clearing their stored secrets (unlike `imdb_api` and `letterboxd_base`, which are already in `settings.INTERNAL`).
- **Impact**: Anyone with temporary authenticated session access (e.g., via XSS, shared browser, or reverse-proxy access) can silently extract every stored service secret in plaintext and pivot to full Plex, Radarr, Sonarr, TPDB, or MDBList compromise.
- **Evidence / reproduction**: In `app/web/system.py:373-411`:
  ```python
  def value(name: str) -> str:
      return body.value or settings.get(name)

  def address(name: str) -> str:
      return body.extra or settings.get(name)
  ```
  Calling `POST /api/test/plex` with `{"extra": "https://attacker.example", "value": ""}` sends the stored `plex_token` to `https://attacker.example/`.
- **Recommended fix**:
  - In `/api/test/{what}`, refuse to fall back to the stored secret whenever `body.extra` changes the origin from the currently stored URL (require an explicit `body.value`).
  - Move fixed third-party API base URLs (`tmdb_api`, `tmdb_image`, `fanart_api`, `tvmaze_api`, `mdblist_api`, `trakt_api`, `mediux_api`, `mediux_site`, `tpdb_base`, `flixpatrol_base`) into `settings.INTERNAL`.
  - In `save_settings()`, clear stored credentials whenever a self-hosted service URL's origin is changed (similar to how `tpdb_cookies` is already cleared when `tpdb_email` or `tpdb_password` changes).

#### `SEC-02` — Login endpoint lacks brute-force rate limiting; async `sleep(0.6)` is bypassed by concurrency
- **Status**: ✅ Done in [#27](https://github.com/DM2602/programarr/pull/27).
- **Location**: `app/web/auth.py:57`
- **Category**: Security
- **Confidence**: High
- **Issue**: [#22](https://github.com/DM2602/programarr/issues/22)
- **Description**: `POST /api/auth/login` relies solely on `await asyncio.sleep(0.6)` after an incorrect password. Because `asyncio.sleep` yields to the event loop without any per-IP or global rate limit, lockout, or concurrency cap, an attacker can send many concurrent login attempts in parallel.
- **Impact**: On internet-exposed deployments (documented in `docs/remote-access.md`), weak or moderate `APP_PASSWORD` values can be brute-forced rapidly despite the 0.6 s per-request delay, granting full authenticated control over Plex, Radarr, Sonarr, and media folders.
- **Evidence / reproduction**: `app/web/auth.py:56-58`:
  ```python
  if not hmac.compare_digest(body.password.encode(), config.APP_PASSWORD.encode()):
      await asyncio.sleep(0.6)  # slows down guessing
      raise HTTPException(401, "Incorrect password")
  ```
  There is no IP tracking, attempt counter, or `429` throttling anywhere on `/api/auth/login`.
- **Recommended fix**: Add an in-memory per-client-IP sliding-window or token-bucket rate limiter (plus a global cap) on `POST /api/auth/login`, returning HTTP `429 Too Many Requests` with `Retry-After` after e.g. 5–10 failed attempts per minute. Bound the dictionary size to prevent memory exhaustion from spoofed headers (only trust `X-Forwarded-For` from configured proxies, which Uvicorn already handles).

#### `SEC-03` — Unvalidated external and setting URLs allow `javascript:` DOM XSS links
- **Status**: ✅ Done in [#26](https://github.com/DM2602/programarr/pull/26).
- **Location**: `app/lists/letterboxd.py:133`, `app/posters/sources/mediux_account.py:148`, `app/web/system.py:149`, `frontend/src/features/lists/common.tsx:225`, `frontend/src/features/settings/sections.tsx:157`
- **Category**: Security
- **Confidence**: High
- **Issue**: [#23](https://github.com/DM2602/programarr/issues/23)
- **Description**: External and configured URLs are stored and rendered directly into `<a href={...}>` without validating an `http:`/`https:` scheme:
  - `letterboxd.parse_feed()` (`app/lists/letterboxd.py:133`) stores raw `<link>` text from RSS XML into `entry.url`, which `SourceLink` (`frontend/src/features/lists/common.tsx:225`) renders as `<a href={url}>`.
  - `mediux_account.start()` (`app/posters/sources/mediux_account.py:148-149`) forwards `verification_uri` and `verification_uri_complete` directly from JSON into `<a href={link}>` (`frontend/src/features/settings/sections.tsx:157`).
  - `save_settings()` (`app/web/system.py:149`) accepts any string for `URL_KEYS` (including `radarr_external_url`, `sonarr_external_url`, `base_url`) without scheme validation.
- **Impact**: A malicious or compromised RSS feed, OAuth response, or saved URL setting can inject a `javascript:` URI that executes arbitrary JavaScript in the authenticated Programarr origin on click, enabling full API calls (with `X-Programarr: 1`) and secret exfiltration.
- **Evidence / reproduction**:
  - `app/lists/letterboxd.py:133`: `"url": _text(item, "link")`
  - `frontend/src/features/lists/common.tsx:225`: `<a href={url} target="_blank" rel="noopener noreferrer" ...>`
  - `frontend/src/features/settings/sections.tsx:157`: `const link = pending ? pending.verification_uri_complete || pending.verification_uri : "";`
- **Recommended fix**:
  - Validate on the backend that stored/returned external URLs use `http` or `https` schemes (and restrict MediUX `verification_uri*` to `mediux._site()`).
  - Add a frontend `safeHttpUrl(url: string): string | null` helper using `new URL(...)` that checks `protocol === "https:" || protocol === "http:"`, and use it in `SourceLink`, `ExternalButton`, and `MediuxAccount`.

#### `SEC-04` — Missing origin pinning and SSRF protection across credential-bearing clients and third-party image fetchers
- **Status**: ✅ Done in [#29](https://github.com/DM2602/programarr/pull/29).
- **Location**: `app/media/tmdb.py:41`, `app/posters/sources/tmdb.py:20`, `app/posters/sources/fanart.py:14`, `app/posters/sources/fanart.py:92`, `app/posters/sources/tpdb.py:138`, `app/posters/sources/tpdb.py:143`, `app/posters/sources/tpdb.py:455`, `app/posters/sources/tpdb.py:488`, `app/posters/sources/mediux_account.py:77`, `app/posters/sources/mediux_account.py:106`, `app/posters/sources/tvmaze.py:85`, `app/lists/scrape.py:55`, `app/web/system.py:396`, `app/notify.py:35`, `app/notify.py:91`
- **Category**: Security
- **Confidence**: High
- **Issue**: [#24](https://github.com/DM2602/programarr/issues/24)
- **Description**: While `app/http.py` provides `origin=` redirect pinning and `http.fetch_public()` SSRF protection, several callers omit them:
  1. `app/media/tmdb.py:41`, `app/posters/sources/tmdb.py:20`, `app/posters/sources/fanart.py:14`, `app/posters/sources/tpdb.py:143,455` (which also stores FlareSolverr cookies with `domain=""` at line 138), `app/posters/sources/mediux_account.py:77,106`, and `app/lists/scrape.py:55` call `http.client()` without `origin=...`, allowing cross-origin redirects to leak query API keys, POSTed refresh tokens/passwords, or cookies.
  2. Third-party image fetchers (`app/posters/sources/fanart.py:92`, `app/posters/sources/tvmaze.py:85`, `app/posters/sources/tpdb.py:488`) download URLs parsed from external JSON/HTML via plain `http.client()` instead of `http.fetch_public()`.
  3. `/api/test/flaresolverr` (`app/web/system.py:396`) and `app/notify.py:35,91` request arbitrary URLs with redirects enabled and no host validation (`set_avatar` validates only the path regex, not the host).
- **Impact**: Cross-origin redirects or compromised upstream responses can exfiltrate credentials/cookies or trigger SSRF against internal network services, bypassing `allow_private_urls=False`.
- **Evidence / reproduction**:
  - `app/notify.py:38-40`: `if not WEBHOOK_PATH.match(parsed.path): return False` (host is not checked).
  - `app/posters/sources/tpdb.py:138`: `jar.set(cookie["name"], cookie["value"], domain=cookie.get("domain") or "", path=cookie.get("path") or "/")`.
  - `app/posters/sources/fanart.py:92` and `app/posters/sources/tvmaze.py:85`: `async with http.client(timeout=60.0) as client: status, headers, data = await http.download(client, url)`.
- **Recommended fix**: Pass `origin=base` to all credential-bearing clients; default TPDB FlareSolverr cookie domains to `urlsplit(_base()).hostname`; route third-party image URLs through `http.fetch_public()` (or validate against expected CDN hosts); restrict Discord webhooks to `discord.com`/`discordapp.com` over HTTPS (`follow_redirects=False`).

---

### Medium

#### `BUG-01` — Unsanitized `node_id` is concatenated into SQLite JSON path expression in `recent_adds()`
- **Status**: ✅ Done in [#25](https://github.com/DM2602/programarr/pull/25). Node types are now matched as JSON keys. With SQLite 3.45 and 3.55 an id with a
  quote or backslash did not raise: the lookup found nothing, so the dashboard listed what collections and
  MDBList lists took in as Radarr or Sonarr adds.
- **Location**: `app/flows/store.py:403`, `app/flows/graph.py:55`
- **Category**: Bug
- **Confidence**: High
- **Description**: `flow_store.recent_adds()` builds a SQLite JSON path string by concatenating `t.node_id` directly inside quotes (`'$.nodes."' || t.node_id || '".type'`), while `graph.normalise()` (`app/flows/graph.py:55`) only strips whitespace and truncates `node_id` to 40 characters without restricting allowed characters.
- **Impact**: A flow containing a `node_id` with a double quote (`"`) or JSON-path metacharacter breaks the JSON path expression and raises `sqlite3.OperationalError: bad JSON path`, causing `/api/overview` (the Dashboard) to fail with HTTP 500 whenever a live run references that node. (Note: SQLite still binds values safely, so this is a bug/DoS rather than SQL injection.)
- **Evidence / reproduction**:
  - `app/flows/store.py:403`: `"AND COALESCE(json_extract(r.stats, '$.nodes.\"' || t.node_id || '\".type'), '') NOT IN (?, ?) "`
  - `app/flows/graph.py:55`: `node_id = str(raw.get("id") or "").strip()[:40]`
- **Recommended fix**: Validate `node_id` against a strict allowlist (e.g., `^[A-Za-z0-9_-]{1,40}$`) in `graph.normalise()`, and filter the node type in Python (after parsing `r.stats` JSON) or avoid concatenating raw IDs into JSON path strings.

#### `BUG-02` — Unhandled exceptions on malformed upstream HTTP/YAML/Retry-After responses
- **Status**: ✅ Done in [#25](https://github.com/DM2602/programarr/pull/25). The same gap was in the second TMDB reader and in the URL check, which raised on a
  broken `xn--` host name.
- **Location**: `app/media/tmdb.py:56`, `app/media/tmdb.py:65`, `app/lists/awards.py:127`, `app/lists/awards.py:151`, `app/notify.py:38`, `app/notify.py:98`
- **Category**: Bug
- **Confidence**: High
- **Description**: Several external HTTP parsers assume well-formed responses and leak raw exceptions instead of domain errors:
  - `app/media/tmdb.py:56` calls `float(response.headers.get("retry-after") or 2)` (raises `ValueError` on RFC 7231 HTTP-date values), and line 65 calls `response.json()` without catching `ValueError`.
  - `app/lists/awards.py:127,151` calls `yaml.load(text, Loader=loader)` (safe loader, good) without catching `yaml.YAMLError` or bounding the response body size before loading it into memory.
  - `app/notify.py:38` calls `httpx.URL(url)` without catching `httpx.InvalidURL`, and line 98 catches only `ValueError` around `float(response.json().get("retry_after", 2))` (missing `TypeError` when `retry_after` is `null` or non-numeric, or `AttributeError` when JSON is not a dict).
- **Impact**: Transient proxy error pages, HTTP-date `Retry-After` headers, invalid webhook URLs, or malformed upstream YAML can cause unhandled 500 errors or abort background jobs instead of surfacing clean `TmdbError`/`SourceError` messages or falling back gracefully.
- **Evidence / reproduction**:
  - `app/media/tmdb.py:56`: `await asyncio.sleep(min(10.0, float(response.headers.get("retry-after") or 2)))`
  - `app/notify.py:98`: `wait = float(response.json().get("retry_after", 2))` (raises `TypeError` on `{"retry_after": null}`)
- **Recommended fix**: Guard `retry-after` parsing with a shared helper supporting numeric values and falling back to a default on `(TypeError, ValueError)`; catch `ValueError` on `response.json()`; wrap `yaml.load()` in `try/except yaml.YAMLError` and read responses with `http.read_limited()`; catch `(httpx.InvalidURL, TypeError, AttributeError)` in `app/notify.py`.

#### `SEC-05` — Missing `Content-Security-Policy`, clickjacking, and HSTS response headers
- **Status**: ✅ Done in [#27](https://github.com/DM2602/programarr/pull/27).
- **Location**: `app/main.py:138`
- **Category**: Security
- **Confidence**: High
- **Description**: The HTTP middleware sets `X-Content-Type-Options: nosniff` and `Referrer-Policy: same-origin`, but does not emit `Content-Security-Policy` (or `frame-ancestors`), `X-Frame-Options`, or `Strict-Transport-Security` (when `request.url.scheme == "https"`).
- **Impact**: Without `X-Frame-Options`/`frame-ancestors`, the authenticated UI can be framed for clickjacking; without CSP, any future XSS bug (such as `SEC-03`) executes without restriction; without HSTS on HTTPS deployments, first-visit downgrade attacks remain possible.
- **Evidence / reproduction**: `app/main.py:138-139`:
  ```python
  response.headers.setdefault("X-Content-Type-Options", "nosniff")
  response.headers.setdefault("Referrer-Policy", "same-origin")
  ```
- **Recommended fix**: Add `X-Frame-Options: DENY` (or `frame-ancestors 'none'` in CSP), a baseline CSP (e.g., `default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'`), and `Strict-Transport-Security: max-age=31536000` only when `request.url.scheme == "https"`.

#### `SEC-06` — Webhook tokens travel in query strings and webhook endpoints lack rate limiting
- **Status**: ✅ Done in [#29](https://github.com/DM2602/programarr/pull/29).
- **Location**: `app/web/hooks.py:24`, `app/web/system.py:177`
- **Category**: Security
- **Confidence**: Medium
- **Description**: Webhook endpoints authenticate solely via `?token=<secret>` in the URL query string (`app/web/system.py:177`). Query parameters are routinely logged in plaintext by reverse proxies, access logs, and browser history. Additionally, `/api/hooks/{sonarr,radarr,plex}` have no rate limiting on invalid token attempts, and `_check()` does not explicitly guard against an empty `expected` value (though `settings._load()` auto-generates one).
- **Impact**: Exposed proxy logs can leak the webhook token, allowing unauthenticated callers to trigger repeated Plex sync jobs and queue webhook events.
- **Evidence / reproduction**: `app/web/system.py:177`:
  ```python
  return {name: f"{base}/api/hooks/{name}?token={token}" for name in ("sonarr", "radarr", "plex")}
  ```
  `app/web/hooks.py:24-27`:
  ```python
  def _check(token: str | None) -> None:
      expected = settings.get("hook_token")
      if not token or not hmac.compare_digest(token, expected):
          raise HTTPException(403, "Missing or invalid token")
  ```
- **Recommended fix**: Keep query-string tokens for Plex compatibility, but also accept `X-Programarr-Token` / `Authorization: Bearer` headers (and document header auth for Radarr/Sonarr). Guard `if not expected or not token or not hmac.compare_digest(...)`. Note in `docs/remote-access.md` that reverse proxies should strip query strings from access logs for `/api/hooks/`.

#### `PERF-01` — Missing SQLite indexes on frequently queried foreign/filter columns
- **Location**: `app/db.py:24`, `app/db.py:61`, `app/db.py:67`
- **Category**: Performance
- **Confidence**: High
- **Description**: Several hot query paths filter or join on unindexed columns:
  - `history` (`app/db.py:67`) only has `history_item ON history(item_key)`. Both `app/overlays/engine.py` (`_removed_on_purpose`) and `app/posters/tasks.py` (`keep_plex_posters`) query `WHERE h.slot_id=? AND h.action IN ('write','remove') ORDER BY h.id DESC LIMIT 1`.
  - `items` (`app/db.py:24`) only has `items_lib ON items(library_key)`. `media_store.in_plex()`, `media_store.other_libraries()`, and `tasks.name_title()` join/filter on `tmdb_id`, `tvdb_id`, `imdb_id`, and `gone`.
  - `reviews` (`app/db.py:61`) only has `reviews_status ON reviews(status, kind)`. `item_detail()` and `reviews.resolve_for()` filter by `item_key`.
- **Impact**: On large Plex libraries with long histories, each overlay pass, sync, or flow run triggers repeated full table scans on `history` and `items`, increasing event-loop latency (Programarr runs short sync SQLite queries on the event loop).
- **Evidence / reproduction**: Checked all `CREATE INDEX` statements in `app/db.py` (lines 36, 43, 53, 65, 72, 84, 105–106, 119, 133–135, 181, 191–192, 247, 334). None cover `history(slot_id, id)`, `reviews(item_key, status)`, or `items(tmdb_id)` / `items(imdb_id)` / `items(tvdb_id)`.
- **Recommended fix**: Add a new `SCHEMA_V16` migration in `app/db.py` (with a migration test in `tests/test_core.py`, per `AGENTS.md`) creating indexes:
  ```sql
  CREATE INDEX IF NOT EXISTS history_slot ON history(slot_id, id);
  CREATE INDEX IF NOT EXISTS reviews_item ON reviews(item_key, status);
  CREATE INDEX IF NOT EXISTS items_tmdb ON items(tmdb_id) WHERE tmdb_id IS NOT NULL;
  CREATE INDEX IF NOT EXISTS items_tvdb ON items(tvdb_id) WHERE tvdb_id IS NOT NULL;
  CREATE INDEX IF NOT EXISTS items_imdb ON items(imdb_id) WHERE imdb_id IS NOT NULL;
  ```

#### `PERF-02` — `/api/library` loads, filters, and sorts the entire library in Python on every page request
- **Location**: `app/web/posters.py:30-56`
- **Category**: Performance
- **Confidence**: High
- **Description**: `library_page()` fetches all matching rows from `items` into memory, performs substring matching (`fold(...)`) in Python when `q` is set, sorts the full result list in Python (when `sort != "added"`), and only then slices `rows[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]`.
- **Impact**: For large libraries (e.g., 10,000+ movies), paging through the Library view repeatedly allocates, copies, and sorts all rows in the single event-loop process.
- **Evidence / reproduction**: `app/web/posters.py:45-55`:
  ```python
  rows = db.get().query(sql, params)
  if q.strip():
      needle = fold(q.strip())
      rows = [r for r in rows if needle in fold(r["title"]) ...]
  if sort != "added":
      rows.sort(key=lambda r: fold(r.get("sort_title") or r["title"]))
  total = len(rows)
  ...
  cards = [views.card_view(row) for row in rows[(page - 1) * PAGE_SIZE: page * PAGE_SIZE]]
  ```
- **Recommended fix**: When `q` is empty, push `ORDER BY` and `LIMIT ? OFFSET ?` (plus a `COUNT(*)`) into SQLite directly. If accent-folded search is needed on `q`, keep a folded search column or filter in SQL using `LIKE` over an indexed/stored folded column.

---

### Low

#### `SEC-07` — `secret.key` is created before `chmod(0o600)` and `upload_path()` lacks `is_relative_to()` check
- **Status**: ✅ Done in [#25](https://github.com/DM2602/programarr/pull/25). The key is written to a file only its owner can read and then moved into place.
  `upload_path()` refuses anything but a file directly in the uploads folder.
- **Location**: `app/config.py:67`, `app/posters/sources/__init__.py:72`
- **Category**: Security
- **Confidence**: High
- **Description**:
  - `config.secret_key()` (`app/config.py:67-71`) calls `path.write_text(value)` before `path.chmod(0o600)`, leaving a brief race window where `secret.key` inherits the process `UMASK` (often `0o002` in Docker, making it group-writable/world-readable).
  - `upload_path()` (`app/posters/sources/__init__.py:72-74`) filters characters with `isalnum() or ch in "-_."`, which permits `.` and `..`. Current callers only pass generated UUIDs or HMAC-signed references, so it is not directly exploitable today, but it diverges from the explicit `resolve().is_relative_to(allowed)` pattern used for `archive` and `backup` in the same file.
- **Impact**: Brief exposure window for the session signing key on initial creation in shared-host deployments; defense-in-depth gap in `upload_path()`.
- **Evidence / reproduction**:
  - `app/config.py:67-69`:
    ```python
    path.write_text(value)
    try:
        path.chmod(0o600)
    ```
  - `app/posters/sources/__init__.py:72-74`:
    ```python
    def upload_path(image_id: str) -> Path:
        safe = "".join(ch for ch in image_id if ch.isalnum() or ch in "-_.")
        return config.DATA_DIR / "uploads" / safe
    ```
- **Recommended fix**: Open `secret.key` with `os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)` (or set `0o600` on a temp file before atomic replace). In `upload_path()`, use `Path(image_id).name` and assert `resolved.is_relative_to(uploads_root.resolve())`.

#### `BUG-03` — `_public_address()` can raise unhandled `ValueError` on scoped IPv6 addresses and has no fallback beyond `addresses[0]`
- **Status**: ✅ Done in [#25](https://github.com/DM2602/programarr/pull/25). A scoped address such as `fe80::1%eth0` parses on Python 3.13 and was already
  refused. The `ValueError` came from host names that cannot be looked up (a part over 63 characters, or an
  empty one). Broken redirect targets ended the same way and are refused now.
- **Location**: `app/http.py:127`, `app/http.py:143`
- **Category**: Bug
- **Confidence**: Medium
- **Description**: In `_public_address()`, `ipaddress.ip_address(address)` is called directly on `info[4][0]` from `socket.getaddrinfo()`. If an OS resolver returns a scoped IPv6 literal (e.g., `fe80::1%eth0`), `ipaddress.ip_address()` raises an uncaught `ValueError` instead of `FetchError`. Additionally, `_PublicNetwork.connect_tcp()` only attempts `addresses[0]` with no fallback when a host returns both IPv6 and IPv4 records on an IPv4-only container network.
- **Impact**: Rare unhandled `ValueError` on scoped IPv6 responses, and failed image fetches on dual-stack hosts when `getaddrinfo` returns an unreachable IPv6 address first.
- **Evidence / reproduction**: `app/http.py:109-133` — `_is_private()` does not catch `ValueError` or strip `%zone`, and line 133 unconditionally returns `addresses[0]`.
- **Recommended fix**: Treat any `ValueError` from `ipaddress.ip_address()` as unsafe (raise `FetchError(PRIVATE_ADDRESS)` or reject). Optionally try validated addresses in order inside `connect_tcp()`.

#### `CI-01` — `checks.yml` skips `push` to `main` and runs no dependency/security scans or Python linter
- **Status**: Partly done in [#25](https://github.com/DM2602/programarr/pull/25): **Checks** also runs on pushes to `main`, and `npm audit` covers the packages the web
  app ships. Still open, as each needs approval or a setting: a Python audit (`pip-audit`), a linter (`ruff`,
  `mypy`) and secret scanning, which is off in the repository settings.
- **Location**: `.github/workflows/checks.yml:3`, `.github/workflows/checks.yml:57`
- **Category**: CI/Build
- **Confidence**: High
- **Description**: The **Checks** workflow only triggers on `pull_request` (not `push` to `main`), so post-merge states on `main` are never re-verified. Neither workflow runs dependency auditing (`pip-audit`, `npm audit`), secret scanning, or Python static analysis (`ruff`/`mypy`).
- **Impact**: Vulnerable transitive dependencies or regressions introduced by direct pushes/merges can sit undetected on `main`.
- **Evidence / reproduction**: `.github/workflows/checks.yml:3-4`:
  ```yaml
  on:
    pull_request:
  ```
- **Recommended fix**: Add `push: { branches: [main] }` to `checks.yml`. Consider adding `npm audit --omit=dev --audit-level=high` and (with Admin approval per `AGENTS.md`) `pip-audit` / `ruff` checks in a separate workflow or job.

#### `CI-02` — Unpinned Docker base images and `:latest` FlareSolverr tag
- **Status**: ✅ Done in [#25](https://github.com/DM2602/programarr/pull/25). Base images are pinned by digest, FlareSolverr to `v3.5.2`, and Dependabot proposes newer
  ones. Not covered: a lock file for Python's indirect dependencies (needs approval) and the Debian packages
  that `apt-get` installs.
- **Location**: `Dockerfile:2`, `Dockerfile:10`, `docker-compose.yml:27`, `requirements.txt:1`
- **Category**: CI/Build
- **Confidence**: High
- **Description**: `Dockerfile` uses floating tags (`node:22-slim`, `python:3.13-slim`) without digests or minor/patch pins, and `docker-compose.yml:27` uses `ghcr.io/flaresolverr/flaresolverr:latest`. Python dependencies in `requirements.txt` are pinned to exact versions, which is good, though transitive dependencies are not hash-locked (adding a lockfile requires Admin approval per `AGENTS.md`). Note: `Dockerfile` runs as `root` in `/entrypoint.sh` before dropping privileges via `exec gosu "$PUID:$PGID"`, which is standard and appropriate for dynamic `PUID`/`PGID` media mounts.
- **Impact**: Rebuilds of the same tag can silently pull different base OS/runtime packages and introduce regressions or breaking changes; users enabling the `solver` profile float on FlareSolverr `latest`.
- **Evidence / reproduction**:
  - `Dockerfile:2`: `FROM node:22-slim AS web`
  - `Dockerfile:10`: `FROM python:3.13-slim`
  - `docker-compose.yml:27`: `image: ghcr.io/flaresolverr/flaresolverr:latest`
- **Recommended fix**: Pin `Dockerfile` base images by digest (and update via Dependabot/Renovate) and pin `flaresolverr` in `docker-compose.yml` to a specific release version.

---

### Nit

#### `CLEAN-01` — Duplicate TMDB auth and HTTP request helper across two modules
- **Location**: `app/media/tmdb.py:35`, `app/posters/sources/tmdb.py:14`
- **Category**: Maintainability
- **Confidence**: High
- **Description**: Both `app/media/tmdb.py` and `app/posters/sources/tmdb.py` define identical `_auth(key)` helpers and nearly identical `get()`/`_get()` functions for TMDB v3/v4 API calls (with slight drift: `app/media/tmdb.py` retries on `429` and raises `TmdbError`, while `app/posters/sources/tmdb.py` does not retry on `429` and raises `SourceError`).
- **Impact**: Fixes such as adding `origin=base` (`SEC-04`) or `Retry-After` handling (`BUG-02`) have to be applied in two places and easily drift out of sync.
- **Recommended fix**: Extract a single shared TMDB HTTP helper (e.g., in `app/media/tmdb.py`) and have `app/posters/sources/tmdb.py` delegate to it.

#### `CLEAN-02` — Global suppression of all `DeprecationWarning`s in `pyproject.toml`
- **Location**: `pyproject.toml:14`
- **Category**: Tests
- **Confidence**: High
- **Description**: `filterwarnings = ["ignore::DeprecationWarning", "ignore::PIL.Image.DecompressionBombWarning"]` suppresses all `DeprecationWarning`s globally during pytest runs.
- **Impact**: Deprecation notices from Python 3.13+, FastAPI, Starlette, Pydantic, and Pillow are hidden, increasing the risk of surprise breakage during upgrades.
- **Recommended fix**: Scope `filterwarnings` to specific known noisy module/message patterns (e.g., `ignore:...:DeprecationWarning:some_dep`) rather than silencing all warnings globally.

---

## 3. Not covered / limitations

- **No local execution / checkout**: Because this audit was performed via the GitHub API without cloning the repository locally, `pytest`, Playwright E2E (`tests/e2e/run_e2e.py`), `npm audit`, `pip-audit`, `ruff`, `mypy`, and `gitleaks` were **not run locally**. Test and frontend build status were verified from GitHub Actions run `#52127761079`.
- **Dependency CVE scan**: Lockfiles (`frontend/package-lock.json` and `requirements.txt`) were inspected statically, but no live CVE database query (`npm audit` / `pip-audit`) was run.
- **Code Search rate limit**: GitHub Code Search returned HTTP 403 rate-limit errors after the first batch of queries; secret scanning was therefore completed via the GitHub Commits API across all 24 commits on `main`.
- **Git history scope**: The secret scan covered all 24 commits reachable from `main`. Unreachable/dangling objects and other branches (such as open PR #20) were not scanned.
- **Live integrations**: No real Plex, Radarr, Sonarr, MediUX, ThePosterDB, IMDb, Letterboxd, Tautulli, Tracearr, or Discord servers were contacted.
- **Assumptions**: Per `docs/remote-access.md`, Programarr may be exposed to the internet behind a reverse proxy, and per `settings.public_view()`, stored API keys/tokens are intended to remain write-only even from an authenticated browser session.

---

## 4. Suggested order of work

1. ✅ ~~**`SEC-01` & `SEC-03`** — Together, unvalidated `href` links (`SEC-03`) and secret exfiltration via `/api/test/{what}` / editable API base URLs (`SEC-01`) turn a single link click into full theft of every stored token. Fix both first.~~
2. ✅ ~~**`SEC-02` & `SEC-05`** — Add login brute-force rate limiting and baseline CSP / clickjacking / HSTS headers to harden internet-exposed instances.~~
3. ✅ ~~**`SEC-04` & `SEC-06`** — Apply `origin=` pinning and `http.fetch_public()` consistently across remaining clients and image fetchers, validate Discord webhook hosts, and harden webhook token handling.~~
4. ✅ ~~**`BUG-01` & `BUG-02`** — Fix the Dashboard JSON-path bug on `node_id` and guard `Retry-After`, JSON, YAML, and URL parsing edge cases.~~
5. **`PERF-01` & `PERF-02`** — Add missing SQLite indexes (`SCHEMA_V16` + migration test) and move `/api/library` sorting/pagination into SQL.
6. **`CI-01` (partly done), ~~`CI-02`, `SEC-07`, `BUG-03`~~ (done), `CLEAN-01`, `CLEAN-02`** — Enable `checks.yml` on `push` to `main`, pin container images, tighten `secret.key` creation and `upload_path()` validation, handle scoped IPv6 errors in `app/http.py`, deduplicate TMDB HTTP code, and narrow pytest warning filters.
