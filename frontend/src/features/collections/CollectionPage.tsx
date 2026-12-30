import { ArrowPathIcon, PhotoIcon } from "@heroicons/react/24/outline";
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { api, errorText, unwrap, type Schemas } from "../../api/client";
import { useRunJob } from "../../api/jobs";
import { useCollection, useSmartCollectionPreview } from "../../api/queries";
import { Button, ButtonLink } from "../../components/Button";
import { Segmented, Switch, Tabs } from "../../components/Controls";
import { useDialogs } from "../../components/Dialogs";
import { useToast } from "../../components/Toasts";
import { Badge, Card, Empty, Loading, Notice, PageHeader, Section } from "../../components/ui";
import { dateOnly, plural, timeAgo } from "../../lib/format";
import { useTitle } from "../../lib/useTitle";
import { OutputFacts } from "../flows/common";
import { KindIcon, POSTER_FALLBACK, Ratings } from "../lists/common";
import {
  CollectionState,
  ORDER_LABELS,
  PLAY_STATE_LABEL,
  PLAY_STATES,
  PlayStateNotice,
  PreviewAccount,
  ServiceBadge,
  SYNC_LABELS,
  type CollectionDetail,
} from "./common";
import { CollectionPosterPicker } from "./PosterPicker";
import { MONTH_DAYS, MONTHS, WEEKDAYS, scheduleState, scheduleText } from "./schedule";

type Title = Schemas["CollectionTitle"];
type State = Title["state"];
type Visibility = "show_recommended" | "show_home" | "show_shared";

const STATES: { key: State; label: string; empty: string }[] = [
  { key: "in_plex", label: "In the collection", empty: "No titles in the collection" },
  { key: "queued", label: "Queued", empty: "Nothing queued" },
  { key: "missing", label: "Not in Plex", empty: "All titles are in Plex" },
];

const POSTER_SOURCES: Record<string, string> = { tpdb: "ThePosterDB", url: "Link", upload: "Upload" };

const VISIBILITY: { key: Visibility; label: string }[] = [
  { key: "show_recommended", label: "Library recommended" },
  { key: "show_home", label: "Home" },
  { key: "show_shared", label: "Friends' Home" },
];

function VisibilityCard({ collection }: { collection: CollectionDetail }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const change = async (key: Visibility, value: boolean) => {
    setBusy(true);
    try {
      const updated = await unwrap(api.PUT("/api/collections/{collection_id}", { params: { path: { collection_id: collection.id } }, body: { [key]: value } }));
      queryClient.setQueryData(["collection", collection.id], updated);
      void queryClient.invalidateQueries({ queryKey: ["collections"] });
    } catch (error) {
      toast.show(errorText(error), { kind: "error" });
      void queryClient.invalidateQueries({ queryKey: ["collection", collection.id] });
    } finally {
      setBusy(false);
    }
  };
  return (
    <Card className="visibility px-4 py-2">
      <h2 className="pt-1 text-sm font-semibold text-gray-300">Show in Plex</h2>
      <div className="divide-y divide-gray-700">
        {VISIBILITY.map((entry) => (
          <div key={entry.key} data-visibility={entry.key}>
            <Switch label={entry.label} checked={collection[entry.key]} disabled={busy} onChange={(value) => void change(entry.key, value)} />
          </div>
        ))}
      </div>
    </Card>
  );
}

type Range = { start: string; end: string };

function DayField({ label, value, onChange }: { label: string; value: string; onChange: (value: string) => void }) {
  const [month, day] = value.split("-").map(Number);
  const set = (nextMonth: number, nextDay: number) =>
    onChange(`${String(nextMonth).padStart(2, "0")}-${String(Math.min(nextDay, MONTH_DAYS[nextMonth - 1])).padStart(2, "0")}`);
  return (
    <span className="inline-flex items-center gap-1" role="group" aria-label={label}>
      <select className="field-input w-16 py-1" aria-label={`${label}, day`} value={day} onChange={(event) => set(month, Number(event.target.value))}>
        {Array.from({ length: MONTH_DAYS[month - 1] }, (_, index) => (
          <option key={index + 1} value={index + 1}>
            {index + 1}
          </option>
        ))}
      </select>
      <select className="field-input w-20 py-1" aria-label={`${label}, month`} value={month} onChange={(event) => set(Number(event.target.value), day)}>
        {MONTHS.map((name, index) => (
          <option key={name} value={index + 1}>
            {name}
          </option>
        ))}
      </select>
    </span>
  );
}

function ScheduleCard({ collection }: { collection: CollectionDetail }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const saved = collection.schedule;
  const [scheduled, setScheduled] = useState(!!saved);
  const [dates, setDates] = useState<Range[]>(saved?.dates ?? []);
  const [days, setDays] = useState<number[]>(saved?.days ?? []);
  const [busy, setBusy] = useState(false);
  const reset = (schedule: CollectionDetail["schedule"]) => {
    setScheduled(!!schedule);
    setDates(schedule?.dates ?? []);
    setDays(schedule?.days ?? []);
  };
  const wanted = scheduled ? { dates, days: [...days].sort() } : { dates: [], days: [] };
  const dirty = JSON.stringify(wanted) !== JSON.stringify(saved ? { dates: saved.dates, days: saved.days } : { dates: [], days: [] });
  const month = new Date().getMonth() + 1;
  const addDates = () =>
    setDates((current) => [...current, { start: `${String(month).padStart(2, "0")}-01`, end: `${String(month).padStart(2, "0")}-${MONTH_DAYS[month - 1]}` }]);
  const save = async () => {
    setBusy(true);
    try {
      const updated = await unwrap(api.PUT("/api/collections/{collection_id}", { params: { path: { collection_id: collection.id } }, body: { schedule: wanted } }));
      queryClient.setQueryData(["collection", collection.id], updated);
      void queryClient.invalidateQueries({ queryKey: ["collections"] });
      void queryClient.invalidateQueries({ queryKey: ["home"] });
      reset(updated.schedule);
      toast.show("Schedule saved", { kind: "success", timeout: 3000 });
    } catch (error) {
      toast.show(errorText(error), { kind: "error" });
    } finally {
      setBusy(false);
    }
  };
  return (
    <Card className="collection-schedule px-4 py-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-sm font-semibold text-gray-300">Schedule</h2>
        <Segmented
          label="Schedule"
          value={scheduled ? "dates" : "always"}
          onChange={(value) => {
            setScheduled(value === "dates");
            if (value === "dates" && !dates.length && !days.length) addDates();
          }}
          options={[
            { value: "always", label: "Always" },
            { value: "dates", label: "Dates and weekdays" },
          ]}
        />
      </div>
      {saved && !dirty && (
        <p className="mt-2 text-sm text-gray-400" data-schedule-state>
          {scheduleText(saved)}: {scheduleState(saved)}
        </p>
      )}
      {scheduled && (
        <div className="mt-3 space-y-3">
          {dates.map((range, index) => (
            <div key={index} className="flex flex-wrap items-center gap-2 text-sm text-gray-300" data-range={index}>
              <DayField label="From" value={range.start} onChange={(value) => setDates((current) => current.map((item, at) => (at === index ? { ...item, start: value } : item)))} />
              <span>to</span>
              <DayField label="To" value={range.end} onChange={(value) => setDates((current) => current.map((item, at) => (at === index ? { ...item, end: value } : item)))} />
              <Button size="sm" variant="ghost" onClick={() => setDates((current) => current.filter((_, at) => at !== index))} aria-label="Remove dates">
                Remove
              </Button>
            </div>
          ))}
          <Button size="sm" onClick={addDates} data-action="add-dates">
            Add dates
          </Button>
          <div role="group" aria-label="Weekdays" className="flex flex-wrap gap-1">
            {WEEKDAYS.map((name, index) => {
              const day = index + 1;
              const on = days.includes(day);
              return (
                <button
                  key={name}
                  type="button"
                  aria-pressed={on}
                  onClick={() => setDays((current) => (on ? current.filter((item) => item !== day) : [...current, day]))}
                  className={`rounded-md px-2.5 py-1 text-sm font-medium ring-1 transition ${on ? "bg-indigo-600 text-white ring-indigo-500" : "bg-gray-800 text-gray-300 ring-gray-600 hover:bg-gray-700"}`}
                  data-weekday={day}
                >
                  {name}
                </button>
              );
            })}
          </div>
        </div>
      )}
      {dirty && (
        <div className="mt-3 flex gap-2">
          <Button size="sm" variant="primary" onClick={() => void save()} disabled={busy} data-action="save-schedule">
            Save
          </Button>
          <Button size="sm" variant="ghost" onClick={() => reset(saved)} disabled={busy}>
            Cancel
          </Button>
        </div>
      )}
    </Card>
  );
}

function TitleRow({ collection, row, place }: { collection: CollectionDetail; row: Title; place: number }) {
  const run = useRunJob();
  const media = row.media;
  const unqueue = () =>
    run(() => unwrap(api.DELETE("/api/queue/{collection_id}/{media_id}", { params: { path: { collection_id: collection.id, media_id: media.id } } })), "Removing…");
  return (
    <div className="collection-title flex items-center gap-4 px-4 py-3" data-title={media.title} data-state={row.state}>
      {row.state === "in_plex" && collection.item_order === "list" && <span className="w-6 shrink-0 text-right text-sm tabular-nums text-gray-500">{place}</span>}
      <img src={media.poster ?? POSTER_FALLBACK} alt="" loading="lazy" className="aspect-[2/3] w-10 shrink-0 rounded object-cover ring-1 ring-gray-700" />
      <div className="min-w-0 flex-1">
        <p className="flex flex-wrap items-center gap-x-2">
          <KindIcon kind={media.kind} />
          {row.item_key ? (
            <Link to={`/item/${row.item_key}`} className="font-semibold text-gray-100 hover:underline">
              {media.title}
            </Link>
          ) : (
            <span className="font-semibold text-gray-100">{media.title}</span>
          )}
          {media.year && <span className="text-sm text-gray-400">{media.year}</span>}
        </p>
        {row.state === "queued" ? (
          <p className="text-sm text-gray-400">
            Queued {timeAgo(row.queued_at)}
            {row.expires_at ? `, until ${dateOnly(row.expires_at)}` : ""}
          </p>
        ) : (
          <Ratings media={media} />
        )}
      </div>
      {row.state === "queued" && (
        <div className="flex items-center gap-3">
          <ServiceBadge service={row.service} />
          <Button size="sm" variant="ghost" onClick={() => void unqueue()} data-action="unqueue">
            Remove
          </Button>
        </div>
      )}
    </div>
  );
}

function Titles({ collection }: { collection: CollectionDetail }) {
  const [state, setState] = useState<State>("in_plex");
  const rows = collection.titles.filter((row) => row.state === state);
  const entry = STATES.find((item) => item.key === state)!;
  return (
    <>
      <Tabs
        label="Titles"
        items={STATES.filter((item) => item.key === "in_plex" || item.key === state || collection.counts[item.key]).map((item) => ({
          key: item.key,
          label: item.label,
          active: item.key === state,
          count: collection.counts[item.key],
          onClick: () => setState(item.key),
        }))}
      />
      <div className="mt-4">
        {rows.length ? (
          <Card className="divide-y divide-gray-700">
            {rows.map((row, index) => (
              <TitleRow key={row.media.id} collection={collection} row={row} place={index + 1} />
            ))}
          </Card>
        ) : (
          <Empty title={entry.empty} />
        )}
      </div>
    </>
  );
}

function SmartMatches({ collection }: { collection: CollectionDetail }) {
  const [page, setPage] = useState(1);
  const { data, isPending, isFetching, error, refetch } = useSmartCollectionPreview(collection.id, page, !!collection.plex_key);
  useEffect(() => {
    if (data && page > data.pages) {
      setPage(data.pages);
    }
  }, [data, page]);
  if (!collection.plex_key) {
    return <Empty title="Not created in Plex yet">Open Edit rule to retry creating this smart collection in Plex.</Empty>;
  }
  return (
    <div className="space-y-4" data-testid="smart-collection-matches">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2 text-sm text-gray-300">
          {data && (
            <>
              <span className="font-semibold text-gray-100">{plural(data.total, "match", "matches")}</span>
              {data.rolling_dates && <Badge tone="blue">Rolling dates</Badge>}
              <PreviewAccount preview={data} />
            </>
          )}
        </div>
        <Button
          size="sm"
          disabled={isFetching}
          onClick={() => void refetch()}
          icon={<ArrowPathIcon className="h-4 w-4" />}
          data-action="smart-refresh-preview"
        >
          {isFetching ? "Refreshing…" : "Refresh preview"}
        </Button>
      </div>
      {error && <Notice tone="red">{errorText(error)}</Notice>}
      {data && !isFetching && <PlayStateNotice preview={data} collection={collection} />}
      {isPending ? (
        <Loading text="Reading Plex…" />
      ) : data?.items.length ? (
        <Card className="divide-y divide-gray-700">
          {data.items.map((item) => (
            <div key={item.key} className="flex flex-wrap items-center justify-between gap-2 px-4 py-3">
              <div className="min-w-0">
                {item.in_programarr ? (
                  <Link
                    to={`/item/${item.key}`}
                    className="font-semibold text-indigo-300 hover:text-indigo-200 hover:underline"
                  >
                    {item.title}
                  </Link>
                ) : (
                  <span className="font-semibold text-gray-100">{item.title}</span>
                )}
                {item.year && <span className="ml-1.5 text-sm text-gray-400">({item.year})</span>}
                {item.genres.length > 0 && <p className="text-xs text-gray-400">{item.genres.join(", ")}</p>}
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <Badge tone={item.watched ? "gray" : "green"}>{item.watched ? "Watched" : "Unwatched"}</Badge>
                {item.added_at && <span className="text-xs text-gray-400">added {timeAgo(item.added_at)}</span>}
              </div>
            </div>
          ))}
        </Card>
      ) : data ? (
        <Empty title="No matching titles">Plex returned no movies for this rule right now.</Empty>
      ) : null}
      {data && data.pages > 1 && (
        <div className="flex items-center justify-between gap-3">
          <Button size="sm" disabled={isFetching || page <= 1} onClick={() => setPage((p) => p - 1)}>
            Previous
          </Button>
          <span className="text-sm text-gray-400">
            Page {data.page} of {data.pages}
          </span>
          <Button size="sm" disabled={isFetching || page >= data.pages} onClick={() => setPage((p) => p + 1)}>
            Next
          </Button>
        </div>
      )}
    </div>
  );
}

export function CollectionPage() {
  const { id = "" } = useParams();
  const collectionId = Number(id);
  const queryClient = useQueryClient();
  const toast = useToast();
  const { data: collection, isPending, error } = useCollection(collectionId);
  const [picking, setPicking] = useState(false);
  const run = useRunJob();
  const dialogs = useDialogs();
  const navigate = useNavigate();
  useTitle(collection?.title ?? "Collection");

  if (isPending) return <Loading />;
  if (error || !collection) return <Notice tone="red">{error?.message ?? "Collection not found"}</Notice>;

  const facts = collection.smart
    ? [
      { label: "Library", value: collection.library },
      { label: "Type", value: "Native smart" },
      ...(collection.smart_summary ? [{ label: "Rule", value: collection.smart_summary }] : []),
      ...(collection.plex_key && collection.play_state
        ? [{ label: PLAY_STATE_LABEL, value: PLAY_STATES[collection.play_state].label }]
        : []),
      ...(collection.max_items ? [{ label: "Cap", value: String(collection.max_items) }] : []),
      ...(collection.synced_at ? [{ label: "Synced", value: timeAgo(collection.synced_at) }] : []),
    ]
    : [
      { label: "Library", value: collection.library },
      { label: "Sync", value: SYNC_LABELS[collection.sync_mode] },
      { label: "Order", value: ORDER_LABELS[collection.item_order] },
      ...(collection.max_items ? [{ label: "Max", value: String(collection.max_items) }] : []),
      ...(collection.synced_at ? [{ label: "Synced", value: timeAgo(collection.synced_at) }] : []),
    ];

  const remove = async (keep: boolean) => {
    const ok = await dialogs.confirm(
      keep
        ? {
          title: `Stop managing ${collection.title}?`,
          body: collection.smart ? "The smart collection stays in Plex." : "The collection stays in Plex.",
          confirm: "Stop managing",
        }
        : { title: `Delete ${collection.title} in Plex?`, body: "The titles stay in the library.", confirm: "Delete", danger: true },
    );
    if (!ok) return;
    if (collection.smart && keep) {
      try {
        await unwrap(api.DELETE("/api/collections/smart/{collection_id}", { params: { path: { collection_id: collection.id } } }));
        toast.show("Stopped managing; collection kept in Plex", { kind: "success", timeout: 3500 });
        void queryClient.invalidateQueries({ queryKey: ["collections"] });
        void queryClient.invalidateQueries({ queryKey: ["smart-collections"] });
        void queryClient.invalidateQueries({ queryKey: ["collections-other"] });
        navigate("/collections");
      } catch (err) {
        toast.show(errorText(err), { kind: "error" });
      }
      return;
    }
    await run(
      () => unwrap(api.DELETE("/api/collections/{collection_id}", { params: { path: { collection_id: collection.id }, query: { keep } } })),
      keep ? "Removing…" : "Deleting…",
      { onDone: () => navigate("/collections") },
    );
  };

  return (
    <>
      <PageHeader
        title={collection.title}
        subtitle={
          <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <CollectionState collection={collection} />
            {collection.smart ? (
              <span>Plex smart collection</span>
            ) : collection.flow_id ? (
              <Link to={`/flows/${collection.flow_id}`} className="text-indigo-300 hover:underline">
                Flow {collection.flow_name}
              </Link>
            ) : (
              <span>No flow</span>
            )}
          </span>
        }
        actions={
          collection.smart ? (
            <>
              <ButtonLink to={`/collections?tab=smart&edit=${collection.id}`} data-action="edit-smart-rule">
                Edit rule
              </ButtonLink>
              <Button variant="ghost" onClick={() => void remove(true)} data-action="keep-collection">
                Stop managing
              </Button>
              <Button variant="danger" onClick={() => void remove(false)} data-action="delete-collection">
                Delete in Plex
              </Button>
            </>
          ) : !collection.in_flow ? (
            <>
              <Button variant="ghost" onClick={() => void remove(true)} data-action="keep-collection">
                Stop managing
              </Button>
              <Button variant="danger" onClick={() => void remove(false)} data-action="delete-collection">
                Delete in Plex
              </Button>
            </>
          ) : collection.flow_id ? (
            <ButtonLink to={`/flows/${collection.flow_id}`}>Edit flow</ButtonLink>
          ) : undefined
        }
      />
      {collection.error && (
        <div className="mb-4">
          <Notice tone="red">{collection.error}</Notice>
        </div>
      )}
      {collection.group_note && (
        <div className="mb-4">
          <Notice tone="yellow">{collection.group_note}</Notice>
        </div>
      )}
      <div className="grid gap-6 md:grid-cols-[12rem_1fr]">
        <div>
          <button type="button" onClick={() => setPicking(true)} className="group block w-full max-w-48" aria-label="Change poster">
            <span className="block aspect-[2/3] overflow-hidden rounded-xl bg-gray-800 shadow-poster ring-1 ring-gray-700 transition group-hover:ring-gray-500 group-focus-visible:ring-indigo-400">
              <img src={collection.image} alt="" className="h-full w-full object-cover" />
            </span>
          </button>
          <div className="mt-3 flex max-w-48 flex-wrap items-center justify-between gap-2">
            <Button size="sm" icon={<PhotoIcon className="h-4 w-4" />} onClick={() => setPicking(true)} data-action="change-poster">
              Change poster
            </Button>
            {collection.poster_source && <span className="text-xs text-gray-400">{POSTER_SOURCES[collection.poster_source] ?? collection.poster_source}</span>}
          </div>
        </div>
        <div className="min-w-0 space-y-6">
          <OutputFacts facts={facts} />
          <div className="max-w-md space-y-4">
            <VisibilityCard collection={collection} />
            <ScheduleCard key={`${collection.id}:${JSON.stringify(collection.schedule)}`} collection={collection} />
          </div>
        </div>
      </div>
      <Section title={collection.smart ? "Matches in Plex" : "Titles"} id="collection-titles">
        {collection.smart ? <SmartMatches collection={collection} /> : <Titles collection={collection} />}
      </Section>
      {picking && <CollectionPosterPicker collection={collection} onClose={() => setPicking(false)} />}
    </>
  );
}
