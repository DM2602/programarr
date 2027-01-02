[← Programarr](../README.md)

# Lists and flows

A list brings titles into Programarr. A flow sends them through filters to Radarr, Sonarr, MDBList, a Plex
collection, or a [Plex playlist](#plex-playlist).

[List sources](#list-sources) · [Match log](#match-log) · [Exclusions](#exclusions) · [Flows](#flows) · [Outputs](#outputs) · [Dry run, live, and schedule](#dry-run-live-and-schedule)

## List sources

Preview any of them under **Lists › Lists**. All of them are also sources for flows, together with your **Plex
library**, **Radarr library**, and **Sonarr library**.

| Source | What it reads |
| --- | --- |
| **FlixPatrol** | Top 10s by streaming service and country |
| **IMDb** | Top 250, most popular, public lists and watchlists, advanced searches, keywords |
| **Letterboxd** | Popular and highest rated films, public lists, and a member's watchlist, recently watched, watched, and liked films |
| **MDBList** | Your lists and public ones |
| **Plex Watchlist** | The movies and shows on the Watchlist of your Plex account |
| **Tautulli**, **Tracearr** | What most people watched on your server, and what was watched most |
| **TMDB** | Charts and public lists |
| **TMDB Discover** | Filtered movies or TV shows by year, genre, score, votes, region, and streaming or rental provider |
| **Trakt** | Charts and lists |
| **Awards** | Winners and nominees of 32 events |

<details>
<summary><b>IMDb</b></summary>

- Paste the address of a public list or watchlist. Watchlists start with the newest title.
- For a search, set the filters on [imdb.com](https://www.imdb.com/search/title/) and paste the address of the
  results. Programarr names any filter it cannot use.
- Episodes, games, and podcasts are left out.

</details>

<details>
<summary><b>Letterboxd</b></summary>

- The address of a list can include a sort order or a filter. Short `boxd.it` addresses work too.
- Letterboxd's pages give a title and a year. If that is not enough, Programarr opens the film's page once to
  get its TMDB ID.

</details>

<details>
<summary><b>Tautulli and Tracearr</b></summary>

- **Most popular** ranks by viewers, **Most watched** by plays or watch time, over the days you choose, in all
  libraries or in one. Live TV is left out.
- Tracearr counts over all servers it watches, or over one of them, up to a year back.

</details>

<details>
<summary><b>MDBList</b></summary>

- The order of the list is kept. The list position filter ranks movies and shows separately in mixed lists.
- Ratings come in batches of up to 100 titles. Where MDBList wants single requests, each refresh stops at 150
  titles and the next one goes on, within the quota of your account.

</details>

<details>
<summary><b>Plex Watchlist</b></summary>

- It is the Watchlist of the account whose token is under **Settings › Plex**, newest title first. Those of friends
  or other users cannot be read.
- Plex keeps it online at `discover.provider.plex.tv`. Titles that are not in your library are included, and your
  server does not have to run. Programarr sends the token only there and to your server, and never changes the
  Watchlist.
- To send movies to Radarr and shows to Sonarr, connect it to the filter **Movie or show**. Other entries are left
  out.
- If Plex denies access, the token may have expired. Enter a new one of the server's owner.
- If the list ends early, changes while it is read, or has entries without a type or title, the result counts as
  incomplete, and **Mirror** removes nothing. An empty Watchlist is a complete one. **Mirror** then removes
  everything once [you agree](#when-most-titles-would-leave).
- Where title and year are not enough, Programarr asks Plex once for the IDs of the title.

</details>

<details>
<summary><b>TMDB Discover</b></summary>

- Uses your TMDB key and enable switch under **Settings › Sources** (shared with **TMDB** charts and public lists).
- Filter **Movies** or **Shows** by release or first-air year range, genre, minimum TMDB user score (0–10), minimum
  votes, sort order, and title cap (up to 200).
- Choose a two-letter **Region** (for example `Switzerland (CH)`) to unlock regional **Watch provider** choices and
  explicit **Availability** scope: **Subscription (flatrate)** by default, **Subscription or free**, **Rental only**,
  **Purchase only**, **Rent or buy**, or **All**. Provider lists are cached per media type and region, and changing
  the region or media type clears selections that do not apply.
- Multi-page results keep TMDB's ranked order and remove duplicates across page boundaries. Discover validates page
  numbers, item IDs, reported totals, and repeated pages, and marks failed or inconsistent reads incomplete so
  **Mirror** outputs keep existing entries. Valid zero-result responses remain complete.

</details>

<details>
<summary><b>Awards</b></summary>

- All 32 events of [Kometa's IMDb-Awards data](https://github.com/Kometa-Team/IMDb-Awards) (MIT), including
  BAFTA, Cannes, Berlinale, the National Film Registry, and the Filmfare Awards.
- Choose a year, all years, or a recent ceremony, and filter by category or keyword.
- **Latest** follows the newest published results of the side you chose, so nominees can appear before the
  winners. The data is read once a day.

</details>

IMDb and Letterboxd offer no open API. Programarr reads what their websites load, so a change there can
interrupt these lists until an update.

## Match log

Programarr finds each entry on TMDB: by its ID if the source has one, otherwise by the exact title and year, then
with a year more or less, then by the title alone. Alternative titles on TMDB count.

- **Unresolved** has the titles without a clear match. **Use** one of the candidates, **Search** for the right
  title, or **Skip** it. Programarr remembers this for the next runs.
- **Clear list** empties **Unresolved**. The titles stay under **All matches**. One comes back only when a later
  run finds something else for it.
- **Corrections** lists your decisions, to take them back.

## Exclusions

**Lists › Exclusions** keeps the import list exclusions of Radarr and Sonarr in sync, in both directions and
including removals. This happens before flows, every six hours, and when you choose **Sync**. While a service is
unavailable, changes stay pending. Flow outputs leave excluded titles out.

## Flows

Connect a source to one or more outputs, with filters in between. For example: a list of trending movies, only
certain genres, to Radarr and into a Plex collection.

### Radarr library and Sonarr library

Use **Radarr library** or **Sonarr library** as a flow source to build collections or lists directly from what is in
Radarr or Sonarr.

- **Radarr library** filters movies by **Status**, **Files** (**Downloaded** / **Missing**), **Monitored**,
  **Quality profile**, **Root folder**, and **Tags** (**Has any of**, **Has all of**, **Has none of**).
- **Sonarr library** filters shows by **Status** (**Ended**, **Continuing**, **Upcoming**, **Deleted**), **Episodes**
  (**All episodes**, **Has files**, **Missing episodes**, **No files**), **Monitored**, **Series type** (**Standard**,
  **Daily**, **Anime**), **Quality profile**, **Root folder**, and **Tags**.
- **Complete TV Shows** example: connect **Sonarr library** with **Status** set to **Ended** and **Episodes** set to
  **All episodes** to a **Plex collection** named `Complete TV Shows`.
- **Episodes** completeness counts regular seasons only (specials in Season 0 are ignored) when Sonarr includes
  per-season statistics, and compares downloaded files against all regular episodes even if some seasons are
  unmonitored.
- Excluded titles (from **Lists › Exclusions** or Radarr/Sonarr import list exclusions) are skipped. If Radarr,
  Sonarr, or TMDB fails while reading, or if any matching title cannot be matched on TMDB, the source counts as
  incomplete and **Mirror** outputs keep existing entries.

**Filters** look at rating, release, genre, country, language, list position, number of seasons, movie or show,
and whether a title is in Plex. Three more look at what Plex knows about the movies in a library, see below. Filters
with rules send a title to the first branch that fits, or to all of them. **No match** takes the rest.

If a **Plex library** title cannot be identified on TMDB, the run reports an incomplete source.
MDBList stays unchanged and mirrored collections keep their members. A successfully synced empty library
is complete, so a mirror can remove its last member once [you agree](#when-most-titles-would-leave).
Multiple editions of a matched title count as one output.

### Plex movie filter

Sorts the movies of one Plex library by plays, runtime, and date added. Put several in a row to combine
conditions. For unwatched movies under 90 minutes that you added in the past 30 days, connect a **Plex library**
to **Unwatched**, then to **Runtime** under 90, then to **Added within the last** 30 days.

| Condition | Matches |
| --- | --- |
| **Unwatched**, **Watched** | No finished play, or at least one. A movie that was only started is unwatched. |
| **Runtime** | From **At least** to just below **Under**: 89:59 is under 90 minutes, 90:00 is not. |
| **Added within the last** | The date added in Plex is at most that many days ago. |
| **Last played more than** | The last play, finished or not, is more than that many days ago. **Never played** decides about movies without one. |

- **One movie library**: the titles must come from exactly one **Plex library** with movies, directly or through
  other filters. Otherwise the editor says what is connected, and the flow does not run.
- **Plex account**: plays are those of the account whose token is under **Settings › Plex**, not of other users.
  Every run reads them again. Apart from the values in its history, Programarr does not store them.
- **Days** are 24 hours each, counted back from the start of the run.
- **Several copies** of a movie in the library count as one, with the most plays, the latest play, the earliest
  date added, and the longest runtime of any copy. So it is watched if one copy is. Copies in other libraries are
  not read.

The page of a run shows the value of each movie, such as `Runtime 89 min 59 s` or `Never played`. If Plex has no
value, it says so, for example `Runtime unknown`, and the movie goes to **No match**. A movie that could not be
read, because Plex failed or no longer has it, goes to no branch at all, and the result counts as incomplete.

### Plex metadata filter

Sorts the movies of one Plex library by actor, director, studio, or label. Put several in a row to narrow the
result: first a director, then a studio, then a label to leave out.

| Match | Takes movies with |
| --- | --- |
| **Any of** | at least one of the chosen values |
| **All of** | every chosen value. A movie has only one studio in Plex, so for studios choose **Any of**. |
| **None of** | none of the chosen values, as long as Plex knows the field |

- **Search**: the values come from the connected library, see **One movie library** above. Type part of a name, with
  or without accents. People of the same name are listed with some of their movies. If Plex has the same person
  twice, choose both.
- **Cast**: Plex offers mostly the leading cast of each movie. Someone who only has smaller roles can be missing in
  the list. Everyone you can choose counts in all movies that credit them, also in smaller roles.
- **Unknown**: a movie without any cast, director, or studio in Plex goes to **No match**, also with **None of**.
  A movie without labels has none of them.
- **Labels** need a Plex token that may see them, usually the owner's.
- **Several copies** of a movie in the library count as one: it has every value that one of the copies has. A
  collection in this library gets a copy with the most of the chosen ones.

The page of a run shows what matched, such as `Director Jan Novák` or `Not label Kids`. If Plex does not answer for a
chosen value, no longer has it, or does not apply its filter and lists every movie, movies that depend on it go to no
branch at all, and the result counts as incomplete. A label that you removed from every movie simply matches none, as
long as other labels are left.

### Plex file filter

Sorts the movies of one Plex library by the resolution and languages of their files, for example movies with German
audio and English subtitles on the same version.

| Field | Takes movies with a version |
| --- | --- |
| **Resolution** | in one of the chosen resolutions, as Plex names them. SD is everything below 720p. |
| **Audio language** | with audio in one of the chosen languages |
| **Subtitle language** | with subtitles in one of the chosen languages |

- **One version** has to meet every field you set. German audio on one version and English subtitles on another do
  not count. If any version will do, put two filters in a row.
- **Languages** are those of the tracks in the file. The language a movie was made in is another filter,
  **Original language**. Choose a language from the list, or type its code or English name. A variant such as `pt-BR`
  counts as its language. Commentary tracks and forced subtitles count as well.
- **Unknown**: a track without a language never matches. If no other track does either, the movie goes to **No match**.
- **Several copies** of a movie in the library count as versions of one movie. Versions that Plex optimized count too.
  A collection in this library gets the copy with the version that matched.
- **Requests**: the resolution comes with the list of movies. Only for languages, Programarr asks Plex for the details
  of the movies, 50 at a time. It keeps them until the files change, for up to 20 hours. Subtitles that you add next
  to a file can take that long to show up. If an answer has no audio or subtitles at all, Programarr asks again
  along with a movie that has some, to tell files without them from an answer that leaves them out.

The library works as described under **One movie library** above. The page of a run shows the version that matched,
such as `Version 2 of 3: 1080p · German audio · English subtitles`, or what each version lacks. If Plex does not
answer for movies whose languages matter, they go to no branch at all, and the result counts as incomplete.

## Outputs

### Radarr and Sonarr

- Each output has its own quality profile, root folder, tags, and limit per run. Titles that are already there
  keep their settings and tags.
- Sonarr needs a TVDB ID. Programarr gets it from TMDB, the list, MDBList, or Sonarr's own search.
- If the service is unreachable, Programarr tries again after one minute, and once more after another two. Then
  the flow ends with an error. What the flow did before is not repeated. Other flows and previews wait until it
  is done, or until you cancel it on the page of the run.

### MDBList

- By default, the output creates a private static list and keeps using it, also after you rename it. You can
  choose a static list of your own instead.
- **Append** keeps other titles in the list. **Mirror** removes them, so look at the dry run first. If a source
  or filter was incomplete, or [most titles would leave](#when-most-titles-would-leave), the list stays as it is.
- The description is sent to MDBList, and you get a warning if MDBList does not confirm it. Its
  [public API](https://api.mdblist.com/docs/) names only the title and privacy as editable.

### Plex playlist

Connect a ranked source to **Plex playlist**, give it a unique name and select one or more synced movie or
TV libraries on the connected server. The output creates a static video playlist for the server owner.

- The best upstream rank plays first. Ties and unranked titles sort by title. Use the arrows to put preferred
  libraries first. For each movie or numbered episode, the first playable copy wins. A lower library can fill
  a gap in a season. When two titles match the same Plex item, the higher-ranked title gets it. Excluded
  titles and files that Plex reports missing or inaccessible stay out. This output never requests downloads.
- **Pilot only** skips a show if S01E01 is missing. **All available episodes** expands each show at its rank
  in season and episode number order. Episodes without a season or episode number appear under **Skipped**.
  **Include specials** puts season zero first. A movie, a show with two
  episodes and another movie therefore play as A, B S01E01, B S01E02, C.
- **Max items** counts individual movies and episodes. A limit of two in that example stops after B S01E01.
  Zero means unlimited.
- **Mirror** matches the planned order and removes extra entries, including manual additions and duplicates.
  A complete, empty result clears the managed playlist once [you agree](#when-most-titles-would-leave).
  Programarr never deletes the playlist or creates an empty one. **Append** keeps existing entries in place,
  including duplicates, and adds missing items only while there is room under the limit.

Choose a different name for each playlist output in the flow. Start with a **dry run**. Check playback order,
skipped titles and proposed removals on the run page. Run history shows the first 250 entries of each list
and its total. This display limit does not affect playback or sync.

Incomplete source or episode reads stop the update. If Plex reports every matched file inaccessible, the update
also stops as incomplete so existing playlist entries stay in place, while individual unavailable files,
deliberate exclusions, and genuine zero matches behave normally. After a write failure, Programarr reads the
playlist again to report confirmed changes. If it cannot verify the result, check Plex and run again to reconcile.
During creation a temporary name beginning with `Programarr pending` lets Programarr recover an interrupted
request. Leave that name in place until the next run.

Rename a managed playlist in the output to keep its Plex ID. Programarr checks the server and owner on every
run and never adopts an existing playlist by its requested name. Give a cloned flow a different playlist name.
Removing the output and saving, or deleting the flow, ends sync and leaves the playlist in Plex.

### Plex collection

See [Collections and Home screen](collections.md).

### When most titles would leave

A source can answer without an error and still list far too little, for example after a website has changed its layout.
**Mirror** therefore removes nothing when the result has fewer than half of the titles that the collection, the playlist,
or the MDBList list had. The run ends with a warning, the dashboard shows it under **To do**, and Discord gets one
message.

- The page of the run names the titles that would leave. **Remove these titles** runs the flow again and removes them.
- When the next result has enough titles again, **Mirror** goes on without you.
- Only the number of titles counts, so a chart with ten new titles every week loses nothing. In a playlist, a show is
  one title.
- In a collection, titles that are not in Plex yet count as well. Programarr does not ask while at least half of the
  titles that are in Plex stay.
- A collection still gets new titles meanwhile. A playlist or an MDBList list stays as it is.
- It makes no difference why the result got smaller. Programarr also asks after you change the flow, and before the last
  title leaves a small collection.

### Grouped collections

Builds multiple ordinary Plex collections from one **Plex library** (movies) by **director**, **studio**, or
**decade**.

- **Name pattern** must contain `{group}` (also supports `{list}`, `{month}`, and `{year}`). Optional **Sort title**
  uses the same placeholders.
- **Minimum titles** runs before **Max groups** and **Max titles per group**. Eligible groups are ordered by size
  (largest first), name, and stable ID.
- Co-directed movies appear in each of their directors' collections. Two directors with identical names stay distinct
  by ID and are reported as a naming conflict instead of overwriting each other.
- Dry runs reuse the same planner and write nothing to Plex or the database. Live runs keep stable ownership per flow,
  node, library, dimension, and group ID — renaming the pattern preserves each collection's Plex key, poster, visibility,
  sort title, Home placement, and queue entries.
- Groups that drop below the minimum or outside **Max groups** stay in Plex with a note explaining why. Incomplete
  upstream or Plex reads freeze all grouped writes. Naming conflicts never adopt or delete unrelated Plex collections.

## Dry run, live, and schedule

- New and copied flows start in dry run. It shows what would happen to each title and writes nothing to Plex,
  MDBList, Radarr, or Sonarr. Choose **Go live** when the result is right.
- To replace an import list, compare the output with an MDBList list first.
- Run a flow by hand, at an interval such as `every:6h` (15 minutes to 30 days), or by cron such as
  `0 6 * * *`, in the time zone of the container.
- Runs are kept for 60 days by default, the last one of each flow for good.
