# Programarr

Programarr is a self-hosted companion for Plex. Manage movie, show, and season posters, turn watchlists
and charts into Radarr and Sonarr requests, and organize Plex collections and Home rows from one web app.

Programarr writes title posters alongside your media so Plex can display them through **Use local
assets**. It uploads collection artwork directly to Plex. Poster automation is off by default, and new
flows and overlay libraries start in dry run.

[Quick start](#quick-start) · [Posters](#posters) · [Lists and flows](#lists-and-flows) · [Plex collections](#plex-collections) · [Home screen](#home-screen) · [Overlays](#overlays) · [Development](#development)

## Quick start

You need Docker with Compose, a reachable Plex Media Server and Plex token, and a media directory that
Programarr can write to. Radarr, Sonarr, Discord, and external poster and list providers are optional.

Download the Compose and environment files into a new directory. The example uses the Programarr
0.1.3 image from GitHub Container Registry for Linux on AMD64 and ARM64.

```sh
mkdir programarr
cd programarr
curl -fsSLO https://raw.githubusercontent.com/DM2602/programarr/main/docker-compose.yml
curl -fsSL https://raw.githubusercontent.com/DM2602/programarr/main/.env.example -o .env
```

Edit `.env` before starting the service.

| Setting | What to enter |
| --- | --- |
| `MEDIA_PATH` | The host directory containing your media. Compose mounts it at `/media` with write access. |
| `PUID` and `PGID` | The user and group IDs that should own written posters. Choose IDs compatible with Plex, Radarr, and Sonarr and give them write access to the mount. The example uses `1000` for both and `UMASK=002`. |
| `APP_PASSWORD` | A password for the web app. The app stays locked until a password is set or you explicitly configure proxy authentication. |
| `PROGRAMARR_PORT` | The host port for the web app. The default is `8796`. |
| `PROGRAMARR_IMAGE_TAG` | The image tag. The example pins `0.1.3`. Use `latest` to follow the newest stable release when you pull. |
| `TZ` | The time zone for schedules, visibility dates, and status labels. The example uses `Europe/Zurich`. |

See the complete settings in [`.env.example`](.env.example) and
[`docker-compose.yml`](docker-compose.yml).

```sh
docker compose up -d
```

1. Open `http://<host>:8796` or your configured port and sign in. Under **Settings › Plex**, enter the
   address Programarr can reach from its container and your Plex token. In Plex Web, the token is in the
   URL opened by **Get Info › View XML** for a title. Save the settings, choose **Load from Plex**, and
   save your library selection.
2. If Plex reports paths differently from Programarr, add a mapping in **Settings › Plex**. For example,
   map Plex's `/data/media` to Programarr's `/media` when both paths point to the same files. In Plex,
   turn on **Use local assets** in the advanced settings of each selected library.
3. Add the providers you want to use. For automatic set selection, order your preferred designers under
   **Settings › Automation**.
4. On the **Dashboard**, choose **Finish and sync**. The first sync establishes a baseline for existing
   titles. After it finishes, use **Settings › Plex › Check paths** to verify that Programarr can reach
   and write to the folders.

### Optional integrations

Each service has a switch in the settings. While it is off, only its title shows there, its details stay
saved, and Programarr does not use it.

| Integration | What it enables | Where to configure it |
| --- | --- | --- |
| MediUX and ThePosterDB | Poster sets and designer preferences. MediUX sets are public and need no account; signed in to MediUX with a code, the designers you follow and hide there count too. ThePosterDB downloads need an account. Shows that Plex knows only by TVDB ID need a TMDB key to find their MediUX sets. | **Settings › Sources** |
| TMDB, fanart.tv, and TVmaze | Individual online posters and show metadata. TMDB also provides title matching, charts, and franchise backgrounds. TMDB and fanart.tv take API keys. TVmaze requires no key. | **Settings › Sources** |
| FlareSolverr | Loads the pages of ThePosterDB, FlixPatrol, and Letterboxd when they show a Cloudflare check. Enter its address. | **Settings › Sources** |
| MDBList and Trakt | Read and maintain MDBList lists, fetch ratings, and compare flow outputs. Trakt charts and lists use a Trakt client ID. | **Settings › Lists** |
| FlixPatrol, IMDb, and Letterboxd | Streaming top 10s, charts, public lists and watchlists, IMDb searches and keywords, and what a Letterboxd member watched or liked. No account or key. | **Settings › Lists** |
| Radarr and Sonarr | Flow outputs, import-list exclusions, collection queues, and release or episode status. Enter the service addresses and API keys. Flow outputs require Sonarr v4 for TV. | **Settings › Services** |
| Tautulli or Tracearr | Lists of what most people watched on your server and what was watched most. Enter the address and API key. Tracearr has to be version 3.1.4 or newer. | **Settings › Services** |
| Discord | Notifications for selected events, including poster changes, review items, flow results, and collection arrivals. | **Settings › Notifications** |

### Remote access and webhooks

Use HTTPS for remote access. Programarr sets the **Secure** flag on its session cookie when it sees an
HTTPS request. The server accepts forwarded scheme and client IP headers from loopback and private
networks by default. Set `FORWARDED_ALLOW_IPS` to the addresses or networks of your proxies when
configuring a reverse proxy.

Use `APP_AUTH=off` only behind a reverse proxy that authenticates every user, such as Pangolin with SSO.
With this setting and an empty `APP_PASSWORD`, anyone who can reach Programarr directly has access to the
app, including its write actions. For a proxy on the Docker host, change the port mapping to
`"127.0.0.1:8796:8000"`. For a proxy on the same Docker network, remove the published port and connect the
proxy to the container.

Copy the webhook URLs from **Settings › Webhooks**. In Radarr or Sonarr, add a webhook under **Settings ›
Connect** for file imports, upgrades, and renames. Sonarr can also send series-add events. Plex webhooks
require Plex Pass. Allow these services to reach `/api/hooks/…` past any proxy sign-in and keep the URL
tokens private. If you rotate the token in Programarr, update all configured webhook URLs.

## Posters

Use **Posters › Library** to select a set, pick individual artwork, upload an image, or paste a link.
Under **Shows**, switch to **Seasons** for one row per show. Scroll sideways to compare its posters,
click a season to change its artwork, or use the button on the right to pick a whole set. Switching
back to **Shows** from **All** or **Movies** opens the show grid. Both views mark each show as **Ended**,
**Running**, or **Unknown**, and the **Show status** filter combines with the usual library filters.

The picker shows the linked set first and loads its full ThePosterDB page, including alternative
posters for the show and each season. Pick an image and use **Apply to** to change one poster.
Later checks keep that variant while it remains available.

In **Review**, applying a movie set replaces the current poster. If an earlier version linked a
movie without writing its poster, open the movie and click **Check set** to repair the link.
Scheduled checks leave existing files alone in this case. If the poster changed after linking,
use **Change set** to explicitly replace it.

**Match existing** can identify artwork already on disk and link it to its set. **Review** collects titles
that need a decision, and **Pending** shows seasons waiting for artwork from a linked set. **History**
shows changes and can restore archived posters.

**Settings › Files** controls poster naming, conflict handling, the archive, and Plex verification.
Programarr reads JPEG, PNG, and WebP, with a 40 MiB upload limit and a 60-megapixel image limit. Pasted
images and Plex agent image URLs use public addresses by default, including after redirects. Enable
**Allow local image links** under **Settings › Sources** to use private-network image URLs.

### Poster automation

Enable **Write posters automatically** under **Settings › Automation** when you're ready. New titles can
get a set from a preferred designer, and uncertain matches go to Review. Programarr can wait for complete
show sets, fill in seasons when linked sets gain artwork, and notify you about changes to linked sets or
apply them automatically. Scheduled linked-set checks pause while automation is off.

- A poster selected or uploaded in Plex can be saved beside the media. Programarr can unlock the Plex
  poster so Plex uses the local file. It can also refresh Plex when it detects a poster added or replaced
  on disk.
- **Keep Plex poster as file** under **Settings › Files** can save the artwork Plex displays for titles
  without a local file. It defaults to movies and supports movies and shows or Off. Eligible titles get at
  least an hour for Plex to fetch artwork, and titles awaiting a decision in Review are skipped.
- With poster backup enabled, Programarr keeps a copy in `/data/backup`, keyed by library and a TMDB,
  TVDB, or IMDb ID. It can restore missing artwork after an upgrade or re-download and reconnect it to a
  matching set. **Remove file** also removes the backup copy for that poster.
- Use **Match existing › Import from Plex** to adopt Plex-selected artwork and fill missing local poster
  files across the library. The normal Plex sync runs every 15 minutes by default and checks folders for
  new or changed titles. A full folder check defaults to once a day and can be disabled. Import, upgrade,
  and rename webhooks schedule a sync after a short delay so Plex has time to scan first.

## Lists and flows

### Preview lists and correct matches

Open **Lists › Lists** to preview FlixPatrol, IMDb, Letterboxd, MDBList, Tautulli, TMDB, Tracearr, Trakt,
or Awards. All of them are also sources for flows. Programarr resolves entries against TMDB and records the
results. Where a source has no IDs, it tries an exact title and year, then allows a one-year difference,
then searches by title alone. TMDB alternative titles count. Use **Match log** to review candidates and fix
or skip entries. Those decisions carry forward to future runs.

**IMDb** reads the Top 250 and most popular charts, public lists and watchlists by their address, advanced
searches, and titles by keyword. For a search, set the filters on
[imdb.com](https://www.imdb.com/search/title/) and paste the address of the results. Programarr names any
filter it cannot use instead of ignoring it. Episodes, games, and podcasts are left out, and watchlists
start with the newest title.

**Letterboxd** reads popular and highest rated films, public lists by their address, and a member's
watchlist, recently watched, watched, and liked films. A list address can include a sort order or filter,
and short `boxd.it` addresses work too. Letterboxd's pages give a title and year. When these leave a match
open, Programarr opens the film's page once to get its TMDB ID.

**Tautulli** and **Tracearr** rank titles by viewers (**Most popular**) or by plays or watch time (**Most
watched**) over the days you choose, in all libraries or in one. Live TV is left out. Tracearr counts over
all the servers it watches, or over one of them, and goes back up to a year.

IMDb and Letterboxd offer no open API. Programarr reads what their websites load, so a change there can
interrupt these lists until an update.

MDBList order is preserved, and the list-position filter ranks movies and shows separately in mixed lists.
Programarr requests ratings in batches of up to 100. When MDBList requires individual requests, Programarr
limits each refresh to 150 titles and picks up the rest in later runs, within your account quota.

**Awards** reads all 32 events tracked by Kometa's IMDb-Awards project, including BAFTA, Cannes,
Berlinale, the National Film Registry and the Filmfare Awards. Choose a year, all years or a recent
ceremony, then filter by category or keyword. **Latest** follows the most recent published results
for the selected side, so announced nominees can appear before winners. The source data is cached for a day. [Kometa IMDb-Awards data
(MIT)](https://github.com/Kometa-Team/IMDb-Awards)

**Lists › Exclusions** syncs with Radarr's movie and Sonarr's show import-list exclusions in both
directions, including removals. It runs before flows, during six-hour housekeeping, or when you choose
**Sync** on the page. Changes remain pending while a service is unavailable. Excluded titles are omitted
from flow outputs.

### Build and run a flow

In **Flows**, connect a list source or Plex library to one or more outputs. A typical flow sends a
trending movie list through a genre filter, adds eligible movies to Radarr, and maintains a Plex
collection as they become available.

- **Filter** by rating, release, genre, country, language, list position, season count, title type, or
  Plex availability. Rule-based filters can route matches to the first matching branch or to all matching
  branches, with a **No match** branch for everything else.
- **Send** eligible titles to Radarr or Sonarr with the node's quality profile, root folder, tags, and
  per-run limit. Existing titles keep their settings and tags. Sonarr needs a TVDB ID, which Programarr
  can get from TMDB, the source list, MDBList, or Sonarr's lookup by TMDB or IMDb ID. If a service
  is unreachable during a flow, Programarr retries the request after one and three seconds. After
  three unsuccessful attempts the flow ends with an error. Earlier steps are never replayed.
- **MDBList** creates a private static list by default and reuses its ID across runs and renames.
  You can also choose an existing static list you own. **Append** keeps other titles. **Mirror**
  removes titles outside the result, so check the dry run first. An incomplete source leaves the list
  unchanged. The optional description stays in the flow. Programarr sends it to MDBList and warns if
  it cannot confirm the change. The [public API](https://api.mdblist.com/docs/) only documents name
  and privacy as editable metadata.
- **Preview** each title's outcome before choosing **Go live**. Dry runs show planned changes without
  writing to Plex, MDBList, Radarr, or Sonarr. Compare an Arr output against an MDBList list when replacing import
  lists. Cloned flows start in dry run, and the editor prompts before leaving with unsaved changes.
- **Schedule** a manual run, an interval such as `every:6h` between 15 minutes and 30 days, or five-field
  cron such as `0 6 * * *` in the container's time zone. Run history defaults to 60 days, with each flow's
  latest run retained.

## Plex collections

Add a **Plex collection** output to keep a collection in one Plex library. Use **Mirror** to remove titles
that drop out of a complete result, or **Append** to keep existing Plex members while adding new ones.
Incomplete source results preserve mirror membership. A collection can follow list order, release date, or
title and have a maximum size. Name templates support tokens such as `{list}`, `{month}`, and `{year}`.
Awards uses the ceremony year. The optional **Sort title** accepts the same tokens. For example,
`01 - {list}` puts a collection near the top when sorting alphabetically without changing its display
name. An explicit sort title takes precedence over featured order. Clear it and run the flow live to
restore the featured order or Plex's default.

The **Plex library** source lets you build genre, decade, or rating collections from titles you already
have. **Flows › From template** builds editable flows for all 16 of Kometa's default award collections.
Each template includes all-time highlights and winners from the last five ceremonies. Templates start in dry run and run daily once
scheduled. Live flows check for collection name conflicts in the same library.

**Collections › Queue** tracks titles that Radarr or Sonarr already has, including requests added earlier
in the same flow. They wait up to 30 days by default and join the collection in order once a Plex sync
detects them. Live flows need no second run. Plex sync runs every 15 minutes by default.
Set the queue lifetime under **Settings › Services**. A title already in another Plex library of the
same kind is skipped and does not count toward the limit. Programarr also picks up missing titles that
arrive through another route.

Open a managed collection to choose whether it appears in **Recommended**, on your **Home**, or on
friends' **Home**. Set its poster from ThePosterDB's collection section, a link, or an upload. Removing a
collection output from a flow leaves the collection in Plex so you can keep or delete it separately. The
**Other** tab shows manually created and third-party collections with labels, previews, and title counts.
You can delete them in bulk after a flow replaces them.

### Franchise posters

The **Franchises** tab shows Plex's automatic TMDB movie collections, such as Dune or Harry Potter. Enable
these in Plex with **Minimum automatic collection size**. Programarr can draw a 1000 × 1500 poster using a
textless TMDB image, a dark gradient, the franchise name in up to three lines of Hanken Grotesk Bold, and
a red line dividing the title from a label, for example *Collection*.

Preview changes to the name, line breaks, type size, and background. Set the label under **Settings ›
Services**. The default follows the suffix Plex uses for the library. Choose a different TMDB image, a
backdrop, an upload, or a link. Existing franchises wait for review on the first scan. New ones can
receive artwork automatically when poster automation is on. Posters selected or changed directly in Plex
are kept until you explicitly apply Programarr's version.

## Home screen

Open **Collections › Home screen** to arrange what Plex shows. Drag rows within a library or press
**Space**, move with the arrow keys, and press **Space** again.

| Tab | What you can change |
| --- | --- |
| **Home** | Add, remove, and reorder rows for your Home or friends' Home. Plex keeps Continue Watching at the top and orders the library groups by the account's pinned or favorite libraries. |
| **Recommended** | Set where each row appears, including built-in Plex rows, franchises, and collections. Plex shares one row order per library between Home and Recommended. |
| **Collections tab** | Feature selected collections first in the library using sort titles such as `!01 Trending`. Other collections keep their Plex order. |

Programarr reapplies saved order after flow runs and rotations, moving as few rows as possible. When a row
becomes the first in its library, Programarr moves the preceding rows behind it to preserve Plex’s
Continue Watching placement. New Plex rows are kept near their current neighbors. **Rotate order**
shuffles visible, unpinned rows on a schedule. Plex's built-in rows start pinned.

Managed collections can appear only on matching dates and weekdays. Date ranges can cross New Year, such
as December 1 through January 6. Outside the schedule the collection stays in the library while its
promoted rows are hidden. Programarr checks these rules every 15 minutes.

## Overlays

Open **Posters › Overlays** to preview and apply overlays to movie and show poster files. Season posters
stay as they are. Each layer is disabled until you turn it on.

| Overlay | What it shows |
| --- | --- |
| **Rating** | One score from MDBList, IMDb, TMDB, Trakt, Letterboxd, or Rotten Tomatoes, displayed out of 10 with one decimal. Scores are green at 7.0 and above, amber from 5.0, and red below 5.0. This layer requires an MDBList API key and uses the rating refresh period in **Settings › Lists**. |
| **Video quality** | 4K, HDR, and Dolby Vision from Plex. A show qualifies when most of its episodes qualify. Plex Media Server 1.41.6 or later is needed for its Dolby Vision filter. **Dolby Vision as DV** controls whether those titles show a DV or HDR badge. |
| **Status band** | Red for new shows, seasons, episodes, or movies, violet for finales, and dark for upcoming episodes or season returns. TV status uses Sonarr's calendar. Movie status uses Radarr's digital or physical release date. |

Choose English or German for the status band, with full, shortened, or numeric dates. Labels include **New
season**, **Series finale**, **Next episode**, **Returns**, and **New release**. Recent windows are 3, 7,
14, or 30 days, and countdown windows are 14, 30, or 60 days. Recent episode labels use episodes Sonarr
has files for, and countdowns use monitored upcoming episodes. Programarr retains the last known dates if
a service is unavailable and refreshes live status bands daily.

Choose badge corners and sizes. Badges in the same corner stack above the status band and are positioned
within Plex's center 2:3 crop. Saving options runs a preview before the library is live. Choose **Go
live** to write overlays, or **Remove overlays** to restore the clean originals from `/data/originals`.

If a title has no poster file, Programarr can save the poster Plex shows and use it as the original. Live
libraries pick up new titles and changed ratings or video details during sync. Programarr applies overlays
immediately when it writes a poster, and a manual replacement becomes the new original. A deliberately
removed poster stays removed. Backups, archives, and matching use the clean artwork.

## Dashboard, data, and upgrades

The **Dashboard** shows recent poster changes, review and pending items, Plex verification problems,
unresolved list matches, failed flows, franchise reviews, and recent jobs. It also shows flow results and
comparisons, titles added by live runs, library and queue counts, and upcoming jobs including Home
rotations.

Back up `./data`, mounted as `/data`. It contains SQLite, integration credentials, logs, poster archives,
backups, and clean overlay originals. Keep the backup private and back up the media folders too if you
want to preserve the poster files Plex reads.

To upgrade a Compose install, back up your data and set `PROGRAMARR_IMAGE_TAG` in `.env` to the new
version or to `latest`. Run `docker compose pull programarr` followed by `docker compose up -d`.
Programarr applies SQLite migrations at startup and keeps a pre-upgrade copy when it upgrades an
existing database schema.

## Development

The Docker build uses Python 3.13 and Node.js 22. From the repository root, install the Python development
dependencies and run the test suite.

```sh
python -m pip install -r requirements-dev.txt
python -m pytest
```

To run a container built from your checkout, use the Compose build override with your local `.env`.

```sh
docker compose -f docker-compose.yml -f docker-compose.build.yml up -d --build
```

Use the local demo for a simulated Plex library and providers on `http://127.0.0.1:8796`. It recreates the
`demo-data/` directory each time it starts.

```sh
python -m tests.demo
```

In another terminal, run the Vite development server on port 5173, which proxies the API and images to the
demo on port 8796.

```sh
cd frontend
npm ci
npm run dev
```

From the repository root, build the frontend into `app/web/dist`, which FastAPI serves. The browser test
launches its own demo and needs Chrome or Playwright Chromium.

```sh
npm --prefix frontend run build
python tests/e2e/run_e2e.py
```

After changing the API, regenerate the OpenAPI document and TypeScript declarations.

```sh
python -m app.openapi > frontend/openapi.json
npm --prefix frontend run types
```

GitHub Actions publishes a versioned image when a stable Git tag such as `v0.2.0` is pushed. It then
points `latest` at the highest stable version published to GHCR. Use **Publish container** in the
repository's Actions tab to build an existing stable Git tag or select **Refresh the latest container
tag from published images** to update the alias without rebuilding.

## License

Programarr is licensed under GPL-3.0-only. The bundled Hanken Grotesk fonts are licensed under the SIL
Open Font License 1.1. [Programarr license](LICENSE) · [Font license](app/assets/fonts/OFL.txt)
