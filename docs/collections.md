[← Programarr](../README.md)

# Collections and Home screen

Keep Plex collections in step with your lists, and arrange where Plex shows them.

[Collections from a flow](#collections-from-a-flow) · [Smart collections](#smart-collections) · [Queue](#queue) · [One collection](#one-collection) · [Other collections](#other-collections) · [Franchise posters](#franchise-posters) · [Home screen](#home-screen) · [Dates and weekdays](#dates-and-weekdays)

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

**Mirror** also keeps a title that Plex has in the collection but did not list in its library at the last sync. When
Plex really loses a title, it takes it out of its collections itself.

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

## Smart collections

The **Smart rules** tab (`/collections?tab=smart`) lets you preview and save native Plex smart collections on one
enabled movie library.

- Build a single `AND` rule with **genre** (`is` / `is not`), **watch status** (`unwatched` / `watched`), and
  rolling relative **date added** (`in the last` / `not in the last` N days, weeks, months, or years). Months are
  sent to Plex using its `mon` suffix (not `m`, which Plex treats as minutes).
- Library genres are submitted using Plex's filter keys, so labels such as `Action & Adventure` work cleanly.
- Choose a sort order and an optional cap (1–500). **Preview** is strictly read-only and creates nothing in Plex.
  Random sort returns one sample page per preview; run **Preview** again to reshuffle.
- Enter a **Collection name** and click **Save smart collection** to create an owned native smart collection in Plex.
  Plex evaluates its rule continuously, so watch-state and library changes update the collection's matches without
  another Programarr flow run.
- Choose [whose watch status](#whose-watch-status) the rule uses: that of the server account or of each viewer.
- Open a saved smart collection under **Collections › Managed** to **Refresh preview**, edit its rule or name in
  place, set its poster, configure **Home** and **Recommended** visibility (where the Plex server supports it), or
  **Stop managing** while keeping the collection intact in Plex.
- **Safety:** Programarr never sends ordinary membership mutations (`add`, `remove`, `move`, or `collectionSort`) for
  owned smart collections, excludes them from the queue and **Other** bulk cleanup, refuses to overwrite unrelated
  collections with the same name, recovers lost create responses without duplicate writes, and reports unsupported
  servers or mismatched rules instead of silently creating a static collection.
- **Not supported yet:** OR/nested rule groups, show/season/episode smart rules, and additional filter fields.

Optional manual real-Plex check (never run from pytest or the demo):

1. Save a disposable smart collection from **Collections › Smart rules** and confirm Plex shows it as a smart
   collection.
2. Mark one matching movie watched in Plex, click **Refresh preview**, and confirm the list updates without running
   a flow.
3. Edit the rule in place, verify Plex shows the updated filter, then **Stop managing** or delete the disposable
   collection.

### Whose watch status

**Watch status of** decides for whom a rule such as *Unwatched* applies. Plex does the filtering, so it stays one
collection.

| Choice | Who sees what |
| --- | --- |
| **Server account** (default) | Everyone sees the titles that match the watch status of the server's account |
| **Current viewer** | Each viewer sees the titles that match their own watch status |

- It only has an effect in a rule with a **watch status**.
- It does not decide who gets to see the collection. That is **Friends' Home** on the
  [page of the collection](#one-collection), and one does not change the other.
- Previews always show the view of the account set up under **Settings › Plex**. Programarr never asks for the watch
  status or the sign-in of other viewers, so it cannot show what they see.
- Programarr reads the setting back from Plex before it counts as saved. If Plex does not offer or confirm **Current
  viewer**, you get an error: a saved collection stays as it was, a new one is removed again. Plex Media Server 1.25.6
  or newer is required.
- If the setting was changed in Plex, the preview of the collection says so. Save the collection again to correct it.

Optional manual check with two accounts. The automated tests use a simulated Plex with two made-up viewers, so only
this check shows what a real server does. It creates a collection on your server and marks two movies as watched:

1. Take a second account that can open the movie library, a friend's or one of your Plex Home. Programarr needs
   neither its password nor a token.
2. Pick two movies of one genre that neither account has watched. In Plex, mark movie A as watched with the server's
   account and movie B with the second account.
3. Save a smart collection *Unwatched* of this genre without a cap, with **Current viewer**. Open it in Plex with both
   accounts: the server's account sees B but not A, the second account sees A but not B.
4. Rename the collection in Programarr and reload the page. The choice is still **Current viewer**, and Plex has the
   same single collection.
5. Switch to **Server account**. Both accounts now see B but not A. **Friends' Home** is the same as before.
6. Delete the collection and mark A and B as unwatched again.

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
  stay next to their neighbors. Rows that Plex does not list for a while keep their place and their pin.
- **Rotate order** shuffles the visible rows on a schedule. Pinned rows keep their place, and Plex's own rows start
  pinned.

## Dates and weekdays

A collection can appear only on certain dates or weekdays, such as December 1 to January 6. Outside of them it
stays in the library, but its rows are hidden. Programarr checks this every 15 minutes.
