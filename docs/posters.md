[← Programarr](../README.md)

# Posters

Programarr saves posters as files next to your media. Plex shows them once **Use local assets** is on in the
advanced settings of the library.

[Pages](#pages) · [Choose a poster](#choose-a-poster) · [Linked sets](#linked-sets) · [Automation](#automation) · [Files and backup](#files-and-backup) · [When folders are read](#when-folders-are-read)

## Pages

| Page | What it is for |
| --- | --- |
| **Library** | Browse your titles and choose posters. |
| **Review** | Titles that need a decision from you. |
| **Pending** | Seasons and movies waiting for a poster from their linked set. |
| **Match existing** | Find the sets that the files already on disk come from, and link them. |
| **Overlays** | Ratings, video quality, and status on posters. See [Overlays](overlays.md). |
| **History** | Every change, with earlier posters to restore. |

## Choose a poster

### Library

Under **Shows** there are two views:

- **Shows** is the grid. It also opens whenever you come from **All** or **Movies**.
- **Seasons** has one row per show. Scroll sideways to compare its posters, click a season to change its
  poster, or use the button on the right to pick a whole set.

Both mark each show as **Ended**, **Running**, or **Unknown**. **Show status** filters by it, together with
the other filters.

### Picker

- **Sets** lists the sets of MediUX and ThePosterDB, the linked one first and with its full ThePosterDB page.
  **Apply set** writes all its posters and links the title to it.
- To change a single poster, select an image and use **Apply to …** at the bottom.
- **Plex**, **Online**, **Link**, and **File** offer the posters Plex knows, single images from TMDB,
  fanart.tv, and TVmaze, the address of an image, and your own files.

Shows that Plex knows only by TVDB ID need a TMDB key to find their MediUX sets.

### Images and links

- JPEG, PNG, and WebP, up to 40 MiB and 60 megapixels.
- Links have to point to a public address, also after redirects. The same goes for images from Plex agents.
  For addresses in your own network, turn on **Allow local image links** under **Settings › Sources**.

## Linked sets

A title you apply a set to stays linked to it. Programarr looks at linked sets once a day by default, or when
you choose **Check set** or **Check all sets now**.

- A poster you picked from the set stays while the set still has it.
- New posters in the set fill the seasons and movies that are waiting for one.
- When the designer replaces a poster, the change goes to **Review** or is applied right away, as set under
  **Settings › Automation › Changes in linked sets**.

Regular checks pause while [automation](#automation) is off.

### Sets for a franchise

The movies of a series such as *Dune* can follow one set together. **Pick a set** is under **Franchise** on the page
of each of its movies, and under **Movies** on the page of the franchise in **Collections › Franchises**.

- **Apply set** writes the set's posters for all movies of the series in the library. Files that were there go to
  the archive.
- A movie the set has no poster for waits under **Pending** and keeps its file until then. A poster you chose
  yourself stays for good.
- A movie that arrives in Plex later gets its poster from the set, or waits under **Pending** as well.
- The set is for the movies only. The franchise's own poster in Plex stays the one
  [drawn by Programarr](collections.md#franchise-posters).
- You can still choose another poster or set for a single movie. The set of the franchise then leaves it alone.
- For a set on ThePosterDB, **Load full set** shows the posters of the movies.

Which movies belong together comes from TMDB, or from MediUX without a TMDB key. One movie is enough, Plex does not
need to have a collection of the series yet. Each library has its own link.

### Pending

A new season or movie that the linked set has no poster for yet waits under **Pending**, for 180 days by default. You
can select a poster yourself or dismiss it.

MediUX takes its seasons from TMDB. When TMDB drops one, such as season 3 of *The Terror*, MediUX still has
the posters, but no longer knows which season they belong to. Programarr gives such a poster to the season in
Plex that MediUX does not list either. If more than one season or poster comes into question, **Pending** asks
you to select it: it is marked **Season ?** in the picker.

### Movies linked without a poster

Applying a set in **Review** replaces the movie's current poster. Early versions could link the movie without
doing so. In that case, open the movie and choose **Check set** to write the poster. If it changed since then,
Programarr keeps the newer one. Use **Change set** to replace it.

## Automation

Turn on **Write posters automatically** under **Settings › Automation** when you are ready. Then Programarr

- applies a set of your preferred designers to new titles, and sends the others to **Review**
- waits for sets that cover the show and all its seasons, if you want complete ones only
- gives new seasons, and new movies of a franchise, their poster from the linked set
- keeps the movies of a collection in the same set.

Your list of preferred designers decides which set wins. Signed in to MediUX, the designers you follow there
count after your own list, and those you hide are left out.

## Files and backup

**Settings › Files** covers file names, conflicting files, the archive, and the check that Plex shows the file.

- **Posters chosen in Plex**: a poster you select or upload in Plex can be saved next to the media. Programarr
  can unlock the poster in Plex, so that Plex uses the file.
- **Keep Plex poster as file** saves the poster Plex shows for titles without a file, for movies by default,
  or for movies and shows. New titles get at least an hour for Plex to find a poster, and titles in **Review**
  are left alone. A pending season or movie still gets the poster of its set later.
- **Import from Plex** under **Match existing** adopts the posters selected in Plex and fills in missing files,
  once for the whole library.
- **Back up all posters** keeps a copy of each poster in `/data/backup`, by library and TMDB, TVDB, or IMDb ID.
  Files that go missing in an upgrade or a new download come back, linked to their set. **Remove file** also
  removes the copy for that edition. Two editions in Plex keep separate backups, even with the same TMDB ID.
  When Plex assigns a new key, Programarr can recognise the previous edition by its folder. If an older backup
  could belong to more than one edition, it stays in the backup folder. Check the warning in the log and choose
  the poster on the title's page.

## When folders are read

- Every 15 minutes, a sync with Plex reads the folders of new and changed titles.
- Once a day, all folders are read. You can change the interval or turn this off.
- [Webhooks](remote-access.md#webhooks) from Radarr, Sonarr, and Plex start a sync right after an import, with a
  short delay so that Plex can scan first.
- When a poster is added or replaced on disk, Plex is asked to read it again.
