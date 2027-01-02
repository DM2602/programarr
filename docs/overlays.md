[← Programarr](../README.md)

# Overlays

**Posters › Overlays** draws information on the posters of movies and shows. Season posters stay as they are.

[Layers](#layers) · [Status band](#status-band) · [Position and size](#position-and-size) · [Go live and back](#go-live-and-back)

## Layers

Each layer is off until you turn it on.

| Layer | What it shows | What it needs |
| --- | --- | --- |
| **Rating** | One score out of 10 with a decimal, from MDBList, IMDb, TMDB, Trakt, Letterboxd, or Rotten Tomatoes. Green from 7.0, amber from 5.0, red below. | MDBList |
| **Video quality** | 4K, HDR, and Dolby Vision. A show counts when most of its episodes do. **Dolby Vision as DV** decides between a DV and an HDR badge. | Plex Media Server 1.41.6 or later for Dolby Vision |
| **Status band** | What is new, and what comes next. | Sonarr for shows, Radarr for movies |

Ratings are read again after the number of days set under **Settings › Lists**. A rating that MDBList leaves out of
its answer stays as it was, and a title that it leaves out is asked for again after a day.

## Status band

| Color | Meaning |
| --- | --- |
| Red | New show, season, episode, or movie |
| Violet | Finale |
| Dark | Next episode, or the date a season returns |

- Texts are in English or German, with full, short, or numeric dates.
- Something counts as new for 3, 7, 14, or 30 days. Countdowns start 14, 30, or 60 days before.
- New episodes are those Sonarr has files for. Countdowns use the upcoming episodes it monitors. Movies use the
  digital or physical release date from Radarr.
- Live libraries are drawn again once a day. If a service is unavailable, the last known dates stay.

## Position and size

Choose a corner and a size for each badge. Badges in the same corner stack, above the status band. All of them stay
within the middle 2:3 area that Plex shows.

## Go live and back

1. Choose the layers. Every change shows in the preview, nothing is written.
2. Choose **Go live**. Programarr draws the overlays on the poster files of the library. From then on, each sync
   includes new titles and changed ratings or video details, and a new poster gets its overlays when it is written.
3. **Remove overlays** brings back the clean originals. They are kept in `/data/originals`.

Good to know:

- For a title without a poster file, Programarr saves the poster Plex shows and uses it as the original.
- When you replace a poster, the new one becomes the original. One you removed stays removed.
- Before redrawing or removing overlays, Programarr checks the file in the folder. If it has changed or
  disappeared since the last scan, Programarr skips the write and reads the folder again.
- Each edition keeps its own clean artwork. Identical originals stay available until the last edition releases
  them. If an original is missing, check the log, recover the file in `/data/originals` and retry **Remove overlays**.
- Backups, the archive, and matching use the clean posters.
