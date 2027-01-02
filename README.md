# <img src="frontend/public/favicon.svg" width="30" alt=""> Programarr

A self-hosted companion for Plex: posters, lists, collections, Home rows, and overlays in one web app.

<!-- Screenshot: dashboard, e.g. ![Dashboard](docs/images/dashboard.png) -->

[Features](#features) · [Quick start](#quick-start) · [Optional services](#optional-services) · [Guides](#guides) · [Updates and backups](#updates-and-backups)

> [!NOTE]
> Automatic posters are off at first, and new flows and overlay libraries start in dry run. You decide when
> each of them goes live.

## Features

### Posters

Choose artwork for movies, shows, and seasons. Programarr saves it next to your media, where Plex reads it.

<!-- Screenshot: a title with the picker open, e.g. ![Poster picker](docs/images/posters.png) -->

- **Pick** a whole set from MediUX or ThePosterDB for a title or a franchise, a single image from TMDB,
  fanart.tv, or TVmaze, a link, or your own file.
- **Compare** all seasons of a show in one row and change any of them with a click.
- **Automate** new titles, new seasons, and changed sets by your favorite designers. Anything unclear waits
  in Review.
- **Go back** to an earlier poster from the history, or restore missing files from the backup.

[Read more about posters](docs/posters.md)

### Lists and flows

Turn lists and charts into requests and collections.

<!-- Screenshot: the flow editor, e.g. ![Flow editor](docs/images/flows.png) -->

- **Read** FlixPatrol, IMDb, Letterboxd, MDBList, TMDB, and Trakt, award winners, and what was watched most
  on your server from Tautulli or Tracearr.
- **Filter** by rating, release, genre, country, language, and more.
- **Send** the rest to Radarr, Sonarr, an MDBList list, a Plex collection, or an ordered Plex playlist.
- **Check** what a run would do for each title, then go live and put it on a schedule.

[Read more about lists and flows](docs/lists-and-flows.md)

### Collections and Home screen

Decide what Plex shows, where, and when.

<!-- Screenshot: the Home screen page, e.g. ![Home screen](docs/images/home.png) -->

- **Keep collections in step** with a list. Missing titles join once they are in Plex.
- **Show them in season**, only on the dates and weekdays you choose.
- **Arrange the rows** of Home and Recommended by drag and drop, or rotate them on a schedule.
- **Give franchises a poster**, drawn from a TMDB image, for the movie series Plex collects itself.

[Read more about collections and the Home screen](docs/collections.md)

### Overlays

Put the facts on the poster.

<!-- Screenshot: overlays with the preview, e.g. ![Overlays](docs/images/overlays.png) -->

- **Rating**, **video quality** (4K, HDR, Dolby Vision), and a **status band** for new and upcoming releases.
- **Preview** first. Nothing is written before a library goes live.
- **Remove** them at any time. Programarr keeps the clean originals.

[Read more about overlays](docs/overlays.md)

## Quick start

You need Docker with Compose, a Plex Media Server with its token, and a media folder that Programarr can
write to. The image runs on AMD64 and ARM64.

### 1. Download the files

```sh
mkdir programarr
cd programarr
curl -fsSLO https://raw.githubusercontent.com/DM2602/programarr/main/docker-compose.yml
curl -fsSL https://raw.githubusercontent.com/DM2602/programarr/main/.env.example -o .env
```

### 2. Edit `.env`

| Setting | What to enter |
| --- | --- |
| `MEDIA_PATH` | The folder with your media on the host. The container sees it as `/media`. |
| `PUID`, `PGID` | The user and group that own new posters, the same as for Plex, Radarr, and Sonarr. They need write access to the media folder. |
| `APP_PASSWORD` | Your password for the web app. It stays locked without one. |
| `PROGRAMARR_PORT` | The port of the web app, `8796` by default. |
| `PROGRAMARR_IMAGE_TAG` | The version to run. `latest` follows new releases. |
| `TZ` | Your time zone, for schedules and dates. |

Every setting is explained in [`.env.example`](.env.example) and [`docker-compose.yml`](docker-compose.yml).

### 3. Start Programarr

```sh
docker compose up -d
```

### 4. Connect Plex

Open `http://<host>:8796` and sign in.

1. Under **Settings › Plex**, enter the address at which Programarr reaches Plex and your token. To find the
   token, open **Get Info › View XML** for any title in Plex Web: it is in the address of that page.
2. Save, choose **Load from Plex**, select your libraries, and save again.
3. In Plex, turn on **Use local assets** in the advanced settings of these libraries.
4. If Plex sees your media under another path, add a mapping, for example from `/data/media` to `/media`.
5. Turn on the [services](#optional-services) you want to use.
6. On the **Dashboard**, choose **Finish and sync**. Titles you already have stay as they are.
7. Back under **Settings › Plex**, **Check paths** tells you whether Programarr can write to the folders.

Do you want to reach Programarr from outside, or have Radarr, Sonarr, and Plex report new files right away?
See [Remote access and webhooks](docs/remote-access.md).

## Optional services

Each service has a switch in the settings. While it is off, only its title shows there, its details stay
saved, and Programarr does not use it.

| Service | What it adds | What it needs | Settings page |
| --- | --- | --- | --- |
| MediUX | Poster sets, and the designers you follow and hide | Nothing, or a sign-in for the designers | Sources |
| ThePosterDB | Poster sets and collection posters | An account for downloads | Sources |
| TMDB | Matching for lists and flows, charts, single posters, show status, franchise images | API key | Sources |
| fanart.tv | Single posters | API key | Sources |
| TVmaze | Single show posters and show status | Nothing | Sources |
| FlareSolverr | Loads pages of ThePosterDB, FlixPatrol, and Letterboxd that show a Cloudflare check | Address | Sources |
| MDBList | Lists to read and maintain, and ratings | API key | Lists |
| Trakt | Charts and lists | Client ID | Lists |
| FlixPatrol | Streaming top 10s | Nothing | Lists |
| IMDb | Charts, lists, watchlists, searches, and keywords | Nothing | Lists |
| Letterboxd | Popular and top rated films, lists, and what a member watched or liked | Nothing | Lists |
| Radarr | Flow output, exclusions, collection queue, and release dates | Address and API key | Services |
| Sonarr | Flow output, exclusions, collection queue, and episode dates | Address and API key, version 4 for flows | Services |
| Tautulli or Tracearr | Lists of what was watched most on your server | Address and API key, Tracearr 3.1.4 or newer | Services |
| Discord | Messages about posters, reviews, flows, and collections | Webhook URL | Notifications |

## Guides

| Guide | What it covers |
| --- | --- |
| [Posters](docs/posters.md) | Library and picker, linked sets, pending posters, automation, backup |
| [Lists and flows](docs/lists-and-flows.md) | List sources, match log, exclusions, filters, outputs, schedules |
| [Collections and Home screen](docs/collections.md) | Collections, queue, franchise posters, row order, dates and weekdays |
| [Overlays](docs/overlays.md) | The three layers, badge positions, going live, removing overlays |
| [Remote access and webhooks](docs/remote-access.md) | HTTPS, reverse proxies, sign-in, webhooks from Radarr, Sonarr, and Plex |
| [Database backups](docs/backups.md) | Nightly backups, restoring one, a copy on another disk |
| [Development](docs/development.md) | Running a checkout, tests, demo, API types, releases |

## Updates and backups

To update, set `PROGRAMARR_IMAGE_TAG` in `.env` to the new version, or keep `latest`. Then run:

```sh
docker compose pull programarr
docker compose up -d
```

Programarr updates its database when it starts and keeps a copy of the old one. It also [backs up the
database](docs/backups.md) every night. You can restore one of these backups under **Settings › Database**.

Back up the `data` folder before you update. It holds the database, the keys of your services, logs,
archived posters, the poster backup, and the clean originals of overlays, so keep the copy private. The
poster files Plex reads are in your media folders.

## License

Programarr is licensed under [GPL-3.0-only](LICENSE). The bundled Hanken Grotesk fonts are licensed under the
[SIL Open Font License 1.1](app/assets/fonts/OFL.txt).
