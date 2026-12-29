[← Programarr](../README.md)

# Collections and Home screen

Keep Plex collections in step with your lists, and arrange where Plex shows them.

[Collections from a flow](#collections-from-a-flow) · [Smart rule preview](#smart-rule-preview) · [Queue](#queue) · [One collection](#one-collection) · [Other collections](#other-collections) · [Franchise posters](#franchise-posters) · [Home screen](#home-screen) · [Dates and weekdays](#dates-and-weekdays)

## Collections from a flow

Add a **Plex collection** output to a [flow](lists-and-flows.md#flows). It keeps one collection in one Plex
library.

| Option | What it does |
| --- | --- |
| **Mirror** | Removes titles that are no longer in the result. If a source or filter was incomplete, all members stay. |
| **Append** | Adds new titles and keeps the others. |
| Order | By list, release date, or title. |
| Maximum size | Keeps the collection short. |
| Name | Can contain `{list}`, `{month}`, and `{year}`. For awards, the year is that of the ceremony. |
| **Sort title** | Places the collection in the library without changing its name, for example `01 - {list}`. It goes before the order under **Collections tab**. To get that order or Plex's own back, clear it and run the flow live. |

If the library has a movie twice and a **Plex file** or **Plex metadata** filter tells the copies apart, the
collection gets the copy that met the filter. **Append** keeps the copy it already has.

Two shortcuts:

- The **Plex library** source builds collections from what you already have, such as a genre, a decade, or the
  best rated titles.
- **Flows › From template** has the 16 award collections of Kometa, with all-time highlights and the winners of the
  last five ceremonies. They start in dry run, and once scheduled they run every day.

Two live flows cannot keep a collection of the same name in the same library.

For dynamic sets of ordinary collections (one per **director**, **studio**, or **decade**), use the **Grouped
collections** output described in [Flows](lists-and-flows.md#grouped-collections). Each child keeps its own Plex key,
poster, visibility, and Home placement, and groups that lose eligibility stay in Plex with a note explaining why.

## Smart rule preview

The **Smart rules** tab (`/collections?tab=smart`) lets you preview native Plex smart-collection filters on one
enabled movie library without creating a collection or writing membership.

- Build a single `AND` rule with **genre** (`is` / `is not`), **watch status** (`unwatched` / `watched`), and
  rolling relative **date added** (`in the last` / `not in the last` N days, weeks, months, or years). Months are
  sent to Plex using its `mon` suffix (not `m`, which Plex treats as minutes).
- Library genres are submitted using Plex's filter keys, so labels such as `Action & Adventure` work cleanly.
- Choose a sort order and an optional cap (1–500). Changing the library, rules, sort, or cap clears the current
  preview until you run **Preview** again. Random sort returns one sample page per preview; run **Preview** again to
  reshuffle.
- Plex evaluates the query directly for the connected account (for example
  `type=1&unwatched=1&genre=Thriller&addedAt>>=-30d&sort=addedAt:desc`).
- Programarr shows the connected server and account, the total and capped counts, rolling-date status, matching
  titles with paging, and the list of features not supported yet (OR/nested groups, saving smart collections,
  per-viewer personalization, and show/season/episode rules).

## Queue

Titles that Radarr or Sonarr has, but Plex does not yet, wait under **Collections › Queue**. This includes titles
that the same flow just requested.

- They join in their place once a sync finds them in Plex. The flow does not have to run again.
- They wait for up to 30 days. Change this under **Settings › Services**.
- A title in another Plex library of the same kind is skipped and does not count toward the maximum size.
- Missing titles that arrive some other way are picked up too.

## One collection

Open a collection to

- show it in **Recommended**, on your **Home**, or on the **Home** of friends
- choose its poster, from the collections on ThePosterDB, a link, or a file
- limit it to [dates and weekdays](#dates-and-weekdays).

If you remove the output from the flow, the collection stays in Plex. You can keep or delete it.

## Other collections

The **Other** tab shows collections made by hand or by other tools, with their labels, a preview, and the number of
titles. Once a flow replaces them, you can delete them together.

## Franchise posters

Plex can collect movie series such as *Dune* or *Harry Potter* on its own. Turn this on in Plex with **Minimum
automatic collection size**. The **Franchises** tab gives these collections a poster: a textless image from TMDB, a
dark gradient, the name in up to three lines, and a red line above a label such as *Collection*.

- Change the name, line breaks, type size, and background in the preview, or use a backdrop, a link, or your own
  file instead.
- Set the label under **Settings › Services**. By default it is the word Plex adds to the names.
- Existing franchises wait for your OK. New ones get their poster right away when
  [automation](posters.md#automation) is on.
- A poster you change in Plex stays until you apply Programarr's.

The movies of a franchise can follow a poster set from MediUX or ThePosterDB, which you pick under **Movies** on the
page of the franchise. See [Sets for a franchise](posters.md#sets-for-a-franchise).

## Home screen

**Collections › Home screen** arranges what Plex shows. Drag a row within its library, or press **Space**, move it
with the arrow keys, and press **Space** again.

| Tab | What you change |
| --- | --- |
| **Home** | The rows on your Home and on that of friends |
| **Recommended** | Where each row appears, including Plex's own rows and franchises |
| **Collections tab** | Which collections come first in the library. This uses sort titles such as `!01 Trending`. |

Good to know:

- Plex keeps one order per library, for Home and Recommended together. **Continue Watching** stays at the top, and
  the libraries follow the order in which your account has pinned them.
- Programarr applies your order again after flows and rotations and moves as few rows as possible. New rows in Plex
  stay next to their neighbors.
- **Rotate order** shuffles the visible rows on a schedule. Pinned rows keep their place, and Plex's own rows start
  pinned.

## Dates and weekdays

A collection can appear only on certain dates or weekdays, such as December 1 to January 6. Outside of them it
stays in the library, but its rows are hidden. Programarr checks this every 15 minutes.
