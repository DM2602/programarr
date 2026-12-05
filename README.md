# Programarr

Self-hosted companion for Plex: posters, content flows, collections and the home screen.
Plex stays the source of truth. Posters of titles are written as files next to the media ("Use local
assets"), nothing is uploaded to or locked in Plex; collections have no folder, their posters are uploaded.

Status: phase 5b. Posters (formerly Litfass), list sources (FlixPatrol, MDBList, TMDB, Trakt, awards) matched
to TMDB with a match log, corrections and exclusions, flows that hand list titles to Radarr and Sonarr,
collections kept by flows (replacing Kometa's list, genre, decade and award collections), the order of
the rows on Home, with rotation and dates for collections, and poster overlays (a rating badge, 4K, HDR
and Dolby Vision, a status band with new episodes, finales and countdowns from Sonarr and new releases
from Radarr).

## Run with Docker

```sh
cp .env.example .env      # set MEDIA_PATH, PUID/PGID and APP_PASSWORD (or APP_AUTH=off, see Access)
docker compose up -d --build
```

Open `http://<host>:8796` and follow the setup on the dashboard:

1. Settings › Plex: address, token, libraries, path mapping if Plex sees the media under another path
2. Settings › Sources: MediUX token, ThePosterDB account, optionally TMDB and fanart.tv
3. Settings › Automation: preferred designers
4. Dashboard: Finish and sync
5. Optional, for lists: Settings › Lists (MDBList API key for ratings, Trakt client ID), TMDB key under Sources
6. Optional, for flows: Settings › Services (Radarr and Sonarr address and API key)
7. Optional, for collections: a TMDB key (Sources) for genre, decade and rating filters

In Plex, turn on "Use local assets" for each library (Advanced).

### Automation

Off by default. While it is off, Programarr syncs the library but writes posters only when you click;
scheduled set checks are skipped. Turn it on under Settings › Automation.

With automation on, Programarr also keeps the folders and Plex in sync:

- A poster selected or uploaded in Plex (Plex locks it) is saved as the file in the folder, then unlocked.
- A poster file added or replaced in the folder is read by Plex.
- Titles without a file get the poster Plex shows as file, an hour after they appear (Settings › Files:
  off, movies, or movies and shows). Titles under Review are left alone.
- Every poster file has a copy in `/data/backup`, kept by TMDB, TVDB or IMDb ID. A deleted poster is
  restored from it, also when a title is deleted and downloaded again; a linked set is linked again.
  "Remove file" on a title removes the copy too.

Match existing › Import from Plex does this for the whole library at once.

What reads the disks: the sync with Plex (Settings › Automation › Schedule, default every 15 minutes)
asks Plex and reads only the folders of titles that are new or that Plex changed. All folders are read
once a day ("Check all folders every", 0 turns it off). With the Sonarr and Radarr webhooks
(Settings › Webhooks; On File Import, On File Upgrade, On Rename) a title's folder is read right after
an import, so a poster Radarr deleted with the old release is restored within two minutes; with them,
a sync every few hours is enough.

### Access

- `APP_PASSWORD` set: the web app asks for it. The session cookie is only sent over https when the page
  came over https.
- Not set: the web app stays locked and asks for `APP_PASSWORD`.
- `APP_AUTH=off`: no sign-in at all. Only behind a proxy with its own sign-in (e.g. Pangolin SSO), as
  anyone who reaches the port can then add titles to Radarr and Sonarr or delete collections. Then let
  only the proxy reach it: publish the port on `127.0.0.1` (`"127.0.0.1:8796:8000"` in
  `docker-compose.yml`) when the proxy runs on the same machine, or publish no port and put the proxy
  in the same Docker network.
- Webhooks (`/api/hooks/…`) are protected by their token and need an exception in the proxy.
- `X-Forwarded-Proto` and `X-Forwarded-For` count from the own machine and private networks (a proxy at
  home, Docker, Pangolin's Newt). `FORWARDED_ALLOW_IPS` sets other addresses or networks.
- Images from addresses (pasted, or an agent's poster in Plex) are at most 40 MB and come from public
  addresses only, every redirect included, unless Settings › Sources allows private addresses.

### Lists

Lists › Lists reads a source once and shows how every entry was matched. FlixPatrol titles are
matched like the FlixPatrol script did: exact title and year, then year ±1, then the title without a
year; TMDB's alternative titles count too. Anything else lands in Lists › Match log with candidates.
A fix or a skip holds for future runs; excluded titles never appear in a list. MDBList lists keep
their own order, movies and shows mixed; List position counts among the movies or the shows.
Ratings come from MDBList in batches of 100; when MDBList answers one title per request (1000 requests
a day for free accounts), at most 150 titles are asked per run and the rest in later runs.

The source Awards reads the winners or nominees of the Oscars, Golden Globes and Emmys from Kometa's
daily copy of IMDb's award pages ([IMDb-Awards](https://github.com/Kometa-Team/IMDb-Awards), MIT): the
latest ceremony, one before it, a year or all of them; all categories, Kometa's best picture, best
director or best series categories, or categories containing a word. The data is read once a day.

Lists › Exclusions is kept in sync with the import list exclusions of Radarr (movies) and Sonarr
(shows) in both directions: a title excluded there is excluded here, an exclusion here is written
there, and removing it on either side removes it on the other. The sync runs before every flow run,
every 6 hours and with Sync on the page. If Radarr or Sonarr cannot be reached, the change stays
pending until the next sync.

### Flows

Flows › Flows connects sources (lists, a Plex library), filters (rating, release, genre, country,
language, list position, seasons, movie or show, in Plex) and outputs (Radarr, Sonarr, Plex collections)
in an editor. A filter sends a title to Match or
No match; rating, release, genre, country, language, list position and season filters can have
several outputs (e.g. one per genre or rating tier), each with its own rule. A title matching several
outputs goes to the first or to all of them (Use first, Use all on the filter). Radarr and Sonarr add new titles with the
profile, root folder and tags of their node, at most the set number per run. Titles already in Plex,
Radarr or Sonarr are left as they are, tags included: tags only go on with a new title. Excluded titles
never get through. Sonarr needs Sonarr v4 and a TVDB ID: from TMDB, or where TMDB has none, from the
list itself, from MDBList or from Sonarr's own lookup by TMDB or IMDb ID.

New flows run as a dry run: each run shows what would be added, title by title, without writing
anything to Radarr or Sonarr. "Go live" switches a flow to real runs. An output can compare its titles with MDBList lists,
e.g. the import lists in Radarr and Sonarr, until the flow gives the same result. Flows run manually,
on an interval (`every:6h`, 15 minutes to 30 days) or by cron (`0 6 * * *`, container time zone). Runs are kept 60 days
(Settings › Lists), the last run of every flow stays. Leaving the editor with unsaved changes asks first.
Clone copies a flow as a dry run. A flow does not go live while another live flow keeps a collection
with the same name in the same library.

From template makes a flow with Kometa's award collections, one source and one collection per chain:
for the Oscars and Golden Globes the best picture and best director winners, for the Emmys the best
series winners, and for each the winners of the last five ceremonies («Oscars Winners 2026»). A new
ceremony moves the names along; the flow runs daily and starts as a dry run like every new flow.

### Collections

A flow output «Plex collection» keeps a collection in one library with the titles that reach it. Its name
can carry the list's name, the month and the year (`Top 10 {list}`, `Trending {month}`); with the source
Awards, `{year}` is the year of the ceremony. Mirror takes out
what dropped out of the result, Append only adds. Order: list order (the list's positions, kept with
as few moves as possible), release date or title; optionally at most N titles. The source «Plex
library» reads every title of a library, so filters build genre, decade or rating collections; award
collections come from the source Awards (Flows › From template). Dry runs show what would change and
write nothing to Plex.

Titles Radarr or Sonarr has but Plex not yet wait in Collections › Queue, by default 30 days (Settings ›
Services). After each sync with Plex (on schedule or after a webhook), titles that arrived go into their
collection, in their place, and Discord says so; so do missing titles that came another way. A title Plex
keeps in another library of the same kind is skipped («In Filme 4K») and does not count towards the
maximum. Collection
outputs run after Radarr and Sonarr, so titles a flow just added are queued right away.

Collections › Collections shows the managed collections with their titles. There each one can be shown
in the library's Recommended, on the own Home and on friends' Home (Plex' Manage Recommendations) and
get a poster from ThePosterDB's collection section, an upload or a link. Removing the output from its
flow leaves the collection in Plex; it can then be deleted or kept. The tab Other lists the collections
Programarr did not make (Kometa, made by hand) with preview, labels and title count, to delete them in
bulk once a flow replaces them.

### Home screen

Collections › Home screen has three tabs:

- Home: Continue Watching on top (Plex always puts it first), then each library with its rows on Home,
  for your Home or friends' Home. Rows are dragged into place within their library (or moved with the
  keyboard: Space, arrow keys, Space), added from the library's other rows and collections, or removed.
  Plex groups Home by library, in the order the libraries are pinned in the app (in the new apps: Favorite
  Libraries, the same in every app of the account); the server cannot set it.
- Recommended: a library's rows as Plex lists them in Manage Recommendations (Plex' own rows such as
  Recently Added, the collections kept here, franchises and other collections), each shown under
  Recommended, on your Home and on friends' Home. Plex keeps one order per library for Home and
  Recommended, so a row moved on Home moves here too; rows that are not on Home keep their places.
- Collections tab: featured collections first in the library's Collections tab, with a sort title like
  `!01 Trending`; the others keep Plex' own.

Once saved, Programarr keeps the order: after a flow run or a rotation it moves what is out of place, with
as few moves as possible. Rows Plex adds later stay behind the row they follow. Any row can come first,
but rows only move behind another row, never to the front (reportedly that can put a row above Continue
Watching): for a new first row, the rows before it move behind it. Rotate order (like a flow's schedule,
e.g. every day) shuffles the rows that are shown somewhere and not pinned; Plex' own rows are pinned until
changed.

A collection kept here can be shown on dates (e.g. 1 Dec to 6 Jan, over the turn of the year too) and
weekdays only: outside them Plex shows it nowhere, it stays in the library. Programarr checks every 15
minutes.

### Franchise posters

The tab Franchises lists the collections Plex makes itself from TMDB's movie collections (Harry Potter,
Dune; library setting Minimum automatic collection size). Programarr does not delete them, since Plex
would make them again, but draws their posters: a textless poster from TMDB as background (the
collection's or one of its movies'), darkened from below, the series' name in up to three lines (Hanken
Grotesk Bold, 125 pt at 1000 × 1500 px, smaller when a name does not fit), a red line and a label
(the word Plex appends to the names, «Filmreihe» in German libraries, or the one set under Settings ›
Services). A sync drawing a new franchise puts the poster into Plex right away when automation is on,
otherwise it waits under Review there (Apply, or Apply all). Franchises that already exist when
Programarr first lists a library always wait under Review, so a new install does not replace every
franchise poster at once. On a franchise's page the name (with line breaks), the size and the background
(another TMDB poster, a backdrop, a link or a file) can be changed with a live preview; leaving the page
before Apply asks first. A franchise whose poster was chosen or uploaded in Plex keeps it, and so does one
whose poster is changed in Plex later; Apply sets the poster from here again.

### Overlays

Posters › Overlays draws on the movie and show posters of a library, as files in the folder like every
other poster (season posters stay as they are):

- Rating: one value in the top left corner, as mdblistarr does it, from MDBList: the MDBList score, IMDb,
  TMDB, Trakt, Letterboxd or Rotten Tomatoes. It shows on a scale of 10 with one decimal (MDBList's 0-100
  scores divided by 10, IMDb as IMDb shows it), green from 7.0, amber from 5.0, red below. Needs an
  MDBList API key; ratings are asked again after the days set under Settings › Lists.
- 4K, HDR and Dolby Vision (DV), as Plex knows them from its own filters; a show counts when most of its
  episodes do. Plex Media Server before 1.41.6 has no Dolby Vision filter: then DV is left out. With
  "Dolby Vision as DV" off, Dolby Vision titles show HDR.
- Status band, across the bottom, in English or German. Shows, from Sonarr's calendar: NEW SEASON or
  NEW SHOW when a season's first episode aired within the days set (3, 7, 14 or 30), SEASON FINALE or
  SERIES FINALE for a finale, NEW EPISODE (NEW EPISODES for more than one) for other episodes in those
  days (only episodes Sonarr has a file for), else the next monitored episode within the countdown (14,
  30 or 60 days): NEXT EPISODE or RETURNS with TODAY, TOMORROW, the weekday or the date, in full, short
  or as numbers (December 9, Dec 9, 12/9; 9. Dezember, 9. Dez., 9.12.). Movies: NEW RELEASE for the days
  after Radarr's digital or physical release. Red for new, violet for a finale, dark for a countdown.
  Each run asks Sonarr and Radarr again; the dates stay with the titles when they are down. The text
  follows the day, and live libraries are drawn again once a day.

All three are off until switched on. Saving the options starts a run (a dry run until the library is
live), which loads the values the badges need and counts again; Run and Go live wait for saved options.

Badges sit in a corner, small, medium or large; two in the same corner stack, above the band. Plex shows
posters at 2:3 and crops other shapes to the middle, so size and distance to the edges follow that middle
part: a wider or taller poster shows its badges like every other. A library starts in dry run:
the previews on real posters and the counts show what would change, nothing is written. Go live writes
the overlays; the clean posters are kept under `/data/originals` (by TMDB, TVDB or IMDb ID, like the
backup) and come back with Remove overlays. A title without a poster file first gets the poster Plex
shows as file, so it can carry overlays. Live, every sync draws new titles and posters whose values
changed; a poster Programarr writes (a set, a choice in Plex, a restore) gets its overlays right away, a
file replaced by hand becomes the new original, and a poster removed on purpose stays removed. The
backup, the archive and Match existing work with the clean posters.

### Dashboard

To do (Review, pending seasons, posters Plex does not show, unresolved matches, failed flows, franchise
posters to review), recently
set posters, every flow with its last run and MDBList comparison, titles added by live runs, library
facts (collections and queue included), the schedule of the regular jobs (Home rotations included) and
recent jobs.

### Data

Database, archive, poster backup, the clean originals of posters with overlays and logs live in `/data`
(`./data` in the compose file). Back up that folder.

## Development

Backend (Python 3.13):

```sh
pip install -r requirements-dev.txt
python -m tests.demo            # simulated Plex and sources on :8796
pytest
```

Web app (Node 22):

```sh
cd frontend
npm ci
npm run dev                     # :5173, API calls go to :8796
npm run build                   # into app/web/dist, served by FastAPI
```

After API changes, refresh the types:

```sh
python -m app.openapi > frontend/openapi.json
cd frontend && npm run types
```

Browser test (needs a build and Chrome or Playwright's Chromium):

```sh
python tests/e2e/run_e2e.py
```

## License

GPL-3.0. Hanken Grotesk (`app/assets/fonts`) is under the SIL Open Font License 1.1 (`OFL.txt` there).
