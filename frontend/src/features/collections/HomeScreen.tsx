import { DndContext, closestCenter, type DragEndEvent, type UniqueIdentifier } from "@dnd-kit/core";
import { SortableContext, arrayMove, useSortable, verticalListSortingStrategy } from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { ArrowPathIcon } from "@heroicons/react/24/outline";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router";
import { api, unwrap, type Schemas } from "../../api/client";
import { useHomeLibraries, useHomeView } from "../../api/queries";
import { Button } from "../../components/Button";
import { Segmented, Tabs } from "../../components/Controls";
import { useDialogs } from "../../components/Dialogs";
import { Card, Empty, Loading, Notice, PageHeader } from "../../components/ui";
import { timeAgo } from "../../lib/format";
import { useLeaveGuard } from "../../lib/useLeaveGuard";
import { useTitle } from "../../lib/useTitle";
import { ScheduleField } from "../flows/ScheduleField";
import { HomeOverview, type HomePlace } from "./HomeOverview";
import { Handle, PLACES, RowTitle, SaveBar, Thumb, announcements, mergeOrder, useHomeActions, useRowSensors, type HomeRow, type HomeView, type Place } from "./homeParts";

type Featured = Schemas["FeaturedEntry"];

function PlaceToggles({ row, busy, onChange }: { row: HomeRow; busy: boolean; onChange: (place: Place, value: boolean) => void }) {
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2 sm:shrink-0 sm:flex-nowrap sm:gap-0">
      {PLACES.map((place) => (
        <label key={place.key} className="flex items-center gap-2 text-xs text-gray-400 sm:w-28 sm:justify-center" data-place={place.key}>
          <input
            type="checkbox"
            className="h-4 w-4 rounded border-gray-500 bg-gray-800 accent-indigo-500"
            checked={row[place.key]}
            disabled={busy}
            onChange={(event) => onChange(place.key, event.target.checked)}
            aria-label={`${place.label}: ${row.title}`}
          />
          <span className="sm:sr-only">{place.label}</span>
        </label>
      ))}
    </div>
  );
}

function HubRow({ row, sortable, rotation, pinned, busy, onPin, onPlace }: {
  row: HomeRow;
  sortable?: ReturnType<typeof useSortable>;
  rotation: boolean;
  pinned: boolean;
  busy: boolean;
  onPin?: (value: boolean) => void;
  onPlace: (place: Place, value: boolean) => void;
}) {
  const style = sortable ? { transform: CSS.Transform.toString(sortable.transform), transition: sortable.transition } : undefined;
  return (
    <div
      ref={sortable?.setNodeRef}
      style={style}
      className={`home-row flex flex-col gap-2 bg-gray-800 px-3 py-2 sm:flex-row sm:items-center ${sortable?.isDragging ? "relative z-10 shadow-lg ring-1 ring-indigo-500" : ""}`}
      data-entry={row.entry}
      data-title={row.title}
    >
      <div className="flex min-w-0 flex-1 items-center gap-3">
        {sortable ? <Handle title={row.title} listeners={sortable.listeners} attributes={sortable.attributes} /> : <span className="w-7 shrink-0" aria-hidden="true" />}
        <Thumb row={row} />
        <RowTitle row={row} />
      </div>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 pl-10 sm:flex-nowrap sm:pl-0">
        {rotation && (
          <label className="flex items-center gap-2 text-xs text-gray-400 sm:w-20 sm:justify-center" data-place="rotates">
            <input
              type="checkbox"
              className="h-4 w-4 rounded border-gray-500 bg-gray-800 accent-indigo-500 disabled:opacity-40"
              checked={!pinned}
              disabled={!onPin}
              onChange={(event) => onPin?.(!event.target.checked)}
              aria-label={`Rotates: ${row.title}`}
            />
            <span className="sm:sr-only">Rotates</span>
          </label>
        )}
        <PlaceToggles row={row} busy={busy} onChange={onPlace} />
      </div>
    </div>
  );
}

function SortableHubRow(props: Omit<Parameters<typeof HubRow>[0], "sortable">) {
  const sortable = useSortable({ id: props.row.entry });
  return <HubRow {...props} sortable={sortable} />;
}

function ColumnHeads({ rotation, first }: { rotation: boolean; first: string }) {
  return (
    <div className="hidden items-center border-b border-gray-700 px-3 py-2 text-xs font-semibold text-gray-400 sm:flex" aria-hidden="true">
      <span className="flex-1 pl-10">{first}</span>
      {rotation && <span className="w-20 text-center">Rotates</span>}
      {PLACES.map((place) => (
        <span key={place.key} className="w-28 text-center">
          {place.label}
        </span>
      ))}
    </div>
  );
}

type OrderState = { order: string[]; pinned: string[]; rotation: string | null };

function stateOf(view: HomeView): OrderState {
  return {
    order: view.rows.map((row) => row.entry),
    pinned: view.rows.filter((row) => row.pinned).map((row) => row.entry),
    rotation: view.rotation ?? null,
  };
}

function same(a: OrderState, b: OrderState): boolean {
  return a.rotation === b.rotation && a.order.join("\n") === b.order.join("\n") && [...a.pinned].sort().join("\n") === [...b.pinned].sort().join("\n");
}

/** The library's rows as Plex lists them in Manage Recommendations: order, rotation, and where each is shown. */
function HomeOrder({ view: loaded }: { view: HomeView }) {
  // Read here, not handed down: a checkbox ticked shows the change in the same render (the cache is newer
  // than the page's copy until the page renders again).
  const view = useHomeView(loaded.key).data ?? loaded;
  const dialogs = useDialogs();
  const { busy, apply, setPlace } = useHomeActions();
  const saved = stateOf(view);
  // Edits are kept until saved or discarded; rows Plex lists since (a collection just shown) go to the end.
  const [draft, setDraft] = useState<OrderState | null>(null);
  const state = draft ? { ...draft, order: mergeOrder(draft.order, saved.order) } : saved;
  const dirty = !!draft && !same(state, saved);
  useLeaveGuard(dirty && !busy, "Leave without saving?", true);
  const rows = useMemo(() => new Map(view.rows.map((row) => [row.entry, row])), [view]);
  const order = state.order;
  const pinned = new Set(state.pinned);
  const rotation = !!state.rotation;
  const sensors = useRowSensors();

  useEffect(() => {
    if (draft && !dirty) setDraft(null);
  }, [draft, dirty]);

  const edit = (change: (current: OrderState) => OrderState) => setDraft(change(state));
  const placeOf = (id: UniqueIdentifier) => order.indexOf(String(id)) + 1;
  const nameOf = (id: UniqueIdentifier) => rows.get(String(id))?.title ?? "row";
  const onDragEnd = ({ active, over }: DragEndEvent) => {
    if (!over || active.id === over.id) return;
    edit((current) => ({ ...current, order: arrayMove(current.order, current.order.indexOf(String(active.id)), current.order.indexOf(String(over.id))) }));
  };
  const setPin = (entry: string, value: boolean) =>
    edit((current) => ({ ...current, pinned: value ? [...current.pinned.filter((item) => item !== entry), entry] : current.pinned.filter((item) => item !== entry) }));
  const save = async () => {
    const next = await apply(
      view.key,
      () =>
        unwrap(
          api.PUT("/api/home/{library_key}", {
            params: { path: { library_key: view.key } },
            body: { order: state.order, pinned: state.pinned, rotation: state.rotation },
          }),
        ),
      "Order saved",
    );
    if (next) setDraft(null);
  };
  const rotate = async () => {
    const next = await apply(view.key, () => unwrap(api.POST("/api/home/{library_key}/rotate", { params: { path: { library_key: view.key } } })), "Order rotated");
    if (next) setDraft(null);
  };
  const forget = async () => {
    const ok = await dialogs.confirm({ title: "Forget the saved order?", body: "Plex keeps its current order.", confirm: "Forget", danger: true });
    if (!ok) return;
    const next = await apply(view.key, () => unwrap(api.DELETE("/api/home/{library_key}", { params: { path: { library_key: view.key } } })), "Order forgotten");
    if (next) setDraft(null);
  };

  return (
    <div className="space-y-6">
      {view.error && <Notice tone="red">{view.error}</Notice>}
      <Card className="flex flex-col gap-4 p-4 md:flex-row md:items-end md:justify-between">
        <div className="max-w-md flex-1">
          <ScheduleField id="home-rotation" label="Rotate order" never="Off" value={state.rotation} onChange={(value) => edit((current) => ({ ...current, rotation: value }))} />
        </div>
        <div className="flex flex-wrap items-center gap-3 text-sm text-gray-400">
          <span data-order-state>
            {view.saved ? `Order kept${view.applied_at ? `, written ${timeAgo(view.applied_at)}` : ""}` : "Plex' order"}
            {view.rotated_at ? `, rotated ${timeAgo(view.rotated_at)}` : ""}
          </span>
          {view.rotation && (
            <Button size="sm" icon={<ArrowPathIcon className="h-4 w-4" />} onClick={() => void rotate()} disabled={busy || dirty} data-action="rotate">
              Rotate now
            </Button>
          )}
          {view.saved && (
            <Button size="sm" variant="ghost" onClick={() => void forget()} disabled={busy} data-action="forget-order">
              Forget order
            </Button>
          )}
        </div>
      </Card>

      {order.length ? (
        <Card className="home-order overflow-hidden">
          <ColumnHeads rotation={rotation} first="Row" />
          <DndContext sensors={sensors} collisionDetection={closestCenter} onDragEnd={onDragEnd} accessibility={{ announcements: announcements(nameOf, placeOf) }}>
            <SortableContext items={order} strategy={verticalListSortingStrategy}>
              <div className="divide-y divide-gray-700">
                {order.map((entry) => {
                  const row = rows.get(entry)!;
                  return (
                    <SortableHubRow
                      key={entry}
                      row={row}
                      rotation={rotation}
                      pinned={pinned.has(entry)}
                      busy={busy}
                      onPin={(value) => setPin(entry, value)}
                      onPlace={(place, value) => void setPlace(view.key, row, place, value)}
                    />
                  );
                })}
              </div>
            </SortableContext>
          </DndContext>
        </Card>
      ) : (
        !view.error && <Empty title="No rows in Manage Recommendations" />
      )}

      {view.hidden.length > 0 && (
        <section aria-labelledby="home-hidden">
          <h2 id="home-hidden" className="mb-3 text-lg font-semibold text-gray-300">
            Shown nowhere
          </h2>
          <Card className="home-hidden overflow-hidden">
            <ColumnHeads rotation={false} first="Collection" />
            <div className="divide-y divide-gray-700">
              {view.hidden.map((row) => (
                <HubRow key={row.entry} row={row} rotation={false} pinned busy={busy} onPlace={(place, value) => void setPlace(view.key, row, place, value)} />
              ))}
            </div>
          </Card>
        </section>
      )}

      {dirty && <SaveBar busy={busy} onSave={() => void save()} onDiscard={() => setDraft(null)} label="Save order" />}
    </div>
  );
}

function FeaturedRow({ entry, sortable, action }: { entry: Featured; sortable?: ReturnType<typeof useSortable>; action: ReactNode }) {
  const style = sortable ? { transform: CSS.Transform.toString(sortable.transform), transition: sortable.transition } : undefined;
  return (
    <div
      ref={sortable?.setNodeRef}
      style={style}
      className={`featured-row flex items-center gap-3 bg-gray-800 px-3 py-2 ${sortable?.isDragging ? "relative z-10 shadow-lg ring-1 ring-indigo-500" : ""}`}
      data-collection={entry.collection_id}
      data-title={entry.title}
    >
      {sortable ? <Handle title={entry.title} listeners={sortable.listeners} attributes={sortable.attributes} /> : <span className="w-7 shrink-0" aria-hidden="true" />}
      <Thumb row={entry} />
      <Link to={`/collections/${entry.collection_id}`} className="min-w-0 flex-1 truncate font-medium text-gray-100 hover:underline">
        {entry.title}
      </Link>
      {action}
    </div>
  );
}

function SortableFeaturedRow({ entry, action }: { entry: Featured; action: ReactNode }) {
  const sortable = useSortable({ id: String(entry.collection_id) });
  return <FeaturedRow entry={entry} sortable={sortable} action={action} />;
}

/** The collections kept here that come first in the library's Collections tab. */
function LibraryOrder({ view: loaded }: { view: HomeView }) {
  const view = useHomeView(loaded.key).data ?? loaded;
  const { busy, apply } = useHomeActions();
  const entries = useMemo(() => new Map([...view.featured, ...view.others].map((entry) => [entry.collection_id, entry])), [view]);
  const saved = view.featured.map((entry) => entry.collection_id);
  const [draft, setDraft] = useState<number[] | null>(null);
  const featured = (draft ?? saved).filter((id) => entries.has(id));
  const dirty = !!draft && featured.join(",") !== saved.join(",");
  useLeaveGuard(dirty && !busy, "Leave without saving?", true);
  const others = [...entries.values()].filter((entry) => !featured.includes(entry.collection_id)).sort((a, b) => a.title.localeCompare(b.title));
  const sensors = useRowSensors();
  const setFeatured = (change: (current: number[]) => number[]) => setDraft(change(featured));

  useEffect(() => {
    if (draft && !dirty) setDraft(null);
  }, [draft, dirty]);

  const ids = featured.map(String);
  const nameOf = (id: UniqueIdentifier) => entries.get(Number(id))?.title ?? "collection";
  const placeOf = (id: UniqueIdentifier) => ids.indexOf(String(id)) + 1;
  const onDragEnd = ({ active, over }: DragEndEvent) => {
    if (!over || active.id === over.id) return;
    setFeatured((current) => arrayMove(current, ids.indexOf(String(active.id)), ids.indexOf(String(over.id))));
  };
  const save = async () => {
    const next = await apply(
      view.key,
      () => unwrap(api.PUT("/api/home/{library_key}/library", { params: { path: { library_key: view.key } }, body: { featured } })),
      "Order saved",
    );
    if (next) setDraft(null);
  };

  if (!entries.size) return <Empty title="No collections in this library yet" />;
  return (
    <div className="space-y-6">
      {view.error && <Notice tone="red">{view.error}</Notice>}
      <section aria-labelledby="library-featured">
        <h2 id="library-featured" className="mb-3 text-lg font-semibold text-gray-300">
          Featured
        </h2>
        {featured.length ? (
          <Card className="library-featured divide-y divide-gray-700 overflow-hidden">
            <DndContext sensors={sensors} collisionDetection={closestCenter} onDragEnd={onDragEnd} accessibility={{ announcements: announcements(nameOf, placeOf) }}>
              <SortableContext items={ids} strategy={verticalListSortingStrategy}>
                {featured.map((id) => {
                  const entry = entries.get(id);
                  if (!entry) return null;
                  return (
                    <SortableFeaturedRow
                      key={id}
                      entry={entry}
                      action={
                        <Button size="sm" variant="ghost" onClick={() => setFeatured((current) => current.filter((item) => item !== id))} data-action="unfeature">
                          Remove
                        </Button>
                      }
                    />
                  );
                })}
              </SortableContext>
            </DndContext>
          </Card>
        ) : (
          <Empty title="No featured collections" />
        )}
      </section>
      {others.length > 0 && (
        <section aria-labelledby="library-others">
          <h2 id="library-others" className="mb-3 text-lg font-semibold text-gray-300">
            A–Z
          </h2>
          <Card className="library-others divide-y divide-gray-700 overflow-hidden">
            {others.map((entry) => (
              <FeaturedRow
                key={entry.collection_id}
                entry={entry}
                action={
                  <Button size="sm" onClick={() => setFeatured((current) => [...current, entry.collection_id])} data-action="feature">
                    Feature
                  </Button>
                }
              />
            ))}
          </Card>
        </section>
      )}
      {dirty && <SaveBar busy={busy} onSave={() => void save()} onDiscard={() => setDraft(null)} label="Save order" />}
    </div>
  );
}

type Tab = "home" | "recommended" | "library";

export function HomeScreen() {
  useTitle("Home screen");
  const [params, setParams] = useSearchParams();
  const [place, setPlace] = useState<HomePlace>("home");
  const libraries = useHomeLibraries();
  const list = libraries.data?.libraries ?? [];
  const wanted = params.get("library");
  const library = list.find((item) => item.key === wanted) ?? list[0];
  const value = params.get("tab");
  const tab: Tab = value === "recommended" || value === "library" ? value : "home";
  const view = useHomeView(tab === "home" ? "" : library?.key ?? "");
  const link = (to: Tab) => {
    const next = new URLSearchParams();
    if (to !== "home") next.set("tab", to);
    if (wanted) next.set("library", wanted);
    const query = next.toString();
    return `/collections/home${query ? `?${query}` : ""}`;
  };
  const actions =
    tab === "home" ? (
      <Segmented
        label="Home"
        value={place}
        onChange={(next) => setPlace(next as HomePlace)}
        options={[
          { value: "home", label: "Your Home" },
          { value: "shared", label: "Friends' Home" },
        ]}
      />
    ) : list.length > 1 && library ? (
      <Segmented label="Library" value={library.key} onChange={(next) => setParams({ tab, library: next })} options={list.map((item) => ({ value: item.key, label: item.title }))} />
    ) : undefined;
  return (
    <>
      <PageHeader title="Home screen" actions={libraries.data && list.length ? actions : undefined} />
      {libraries.isPending ? (
        <Loading />
      ) : libraries.error ? (
        <Notice tone="red">{libraries.error.message}</Notice>
      ) : !library ? (
        <Empty title="No libraries selected">
          <Link to="/settings/plex" className="text-indigo-300 hover:underline">
            Settings › Plex
          </Link>
        </Empty>
      ) : (
        <>
          <Tabs
            label="Order"
            items={[
              { key: "home", label: "Home", to: link("home"), active: tab === "home" },
              { key: "recommended", label: "Recommended", to: link("recommended"), active: tab === "recommended" },
              { key: "library", label: "Collections tab", to: link("library"), active: tab === "library" },
            ]}
          />
          <div className="mt-6">
            {tab === "home" ? (
              <HomeOverview libraries={list} place={place} />
            ) : view.isPending ? (
              <Loading />
            ) : view.error || !view.data ? (
              <Notice tone="red">{view.error?.message ?? "Cannot load the order"}</Notice>
            ) : tab === "recommended" ? (
              <HomeOrder key={library.key} view={view.data} />
            ) : (
              <LibraryOrder key={library.key} view={view.data} />
            )}
          </div>
        </>
      )}
    </>
  );
}
