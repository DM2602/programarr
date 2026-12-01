import { DndContext, KeyboardSensor, PointerSensor, closestCenter, useSensor, useSensors, type Announcements, type DragEndEvent, type UniqueIdentifier } from "@dnd-kit/core";
import { SortableContext, arrayMove, sortableKeyboardCoordinates, useSortable, verticalListSortingStrategy } from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { ArrowPathIcon, Bars2Icon, LockClosedIcon, Squares2X2Icon } from "@heroicons/react/24/outline";
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router";
import { api, errorText, unwrap, type Schemas } from "../../api/client";
import { useHomeLibraries, useHomeView } from "../../api/queries";
import { Button } from "../../components/Button";
import { Segmented, Tabs } from "../../components/Controls";
import { useDialogs } from "../../components/Dialogs";
import { useToast } from "../../components/Toasts";
import { Badge, Card, Empty, Loading, Notice, PageHeader } from "../../components/ui";
import { timeAgo } from "../../lib/format";
import { useLeaveGuard } from "../../lib/useLeaveGuard";
import { useTitle } from "../../lib/useTitle";
import { ScheduleField } from "../flows/ScheduleField";
import { scheduleText } from "./schedule";

type HomeView = Schemas["HomeView"];
type HomeRow = Schemas["HomeRow"];
type Featured = Schemas["FeaturedEntry"];
type Place = "recommended" | "home" | "shared";

const PLACES: { key: Place; label: string }[] = [
  { key: "recommended", label: "Recommended" },
  { key: "home", label: "Home" },
  { key: "shared", label: "Friends' Home" },
];

const KINDS: Record<HomeRow["kind"], string | null> = { builtin: "Plex", managed: null, franchise: "Franchise", other: "Other" };

function useRowSensors() {
  return useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 4 } }), useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }));
}

function announcements(name: (id: UniqueIdentifier) => string, place: (id: UniqueIdentifier) => number): Announcements {
  return {
    onDragStart: ({ active }) => `Picked up ${name(active.id)}.`,
    onDragOver: ({ active, over }) => (over ? `${name(active.id)} is at position ${place(over.id)}.` : `${name(active.id)} is outside the list.`),
    onDragEnd: ({ active, over }) => (over ? `${name(active.id)} dropped at position ${place(over.id)}.` : `${name(active.id)} dropped.`),
    onDragCancel: ({ active }) => `Moving ${name(active.id)} cancelled.`,
  };
}

function Handle({ title, listeners, attributes }: { title: string; listeners?: object; attributes?: object }) {
  return (
    <button
      type="button"
      className="flex h-9 w-7 shrink-0 cursor-grab touch-none items-center justify-center rounded text-gray-500 hover:bg-gray-700 hover:text-gray-200 focus-visible:outline-2 focus-visible:outline-indigo-400 active:cursor-grabbing"
      aria-label={`Move ${title}`}
      data-handle
      {...attributes}
      {...listeners}
    >
      <Bars2Icon className="h-4 w-4" aria-hidden="true" />
    </button>
  );
}

function Thumb({ row }: { row: { image?: string | null } }) {
  if (!row.image) {
    return (
      <span className="flex aspect-[2/3] w-8 shrink-0 items-center justify-center rounded bg-gray-700/60 text-gray-400 ring-1 ring-gray-700">
        <Squares2X2Icon className="h-4 w-4" aria-hidden="true" />
      </span>
    );
  }
  return <img src={row.image} alt="" loading="lazy" className="aspect-[2/3] w-8 shrink-0 rounded object-cover ring-1 ring-gray-700" />;
}

function RowTitle({ row }: { row: HomeRow }) {
  const kind = KINDS[row.kind];
  const to = row.collection_id ? `/collections/${row.collection_id}` : row.franchise_id ? `/collections/franchises/${row.franchise_id}` : null;
  return (
    <div className="min-w-0 flex-1">
      <p className="flex flex-wrap items-center gap-x-2 gap-y-1">
        {to ? (
          <Link to={to} className="truncate font-medium text-gray-100 hover:underline">
            {row.title}
          </Link>
        ) : (
          <span className="truncate font-medium text-gray-100">{row.title}</span>
        )}
        {kind && <Badge tone="gray">{kind}</Badge>}
        {row.schedule && (
          <Badge tone={row.active ? "indigo" : "yellow"} title={scheduleText(row.schedule)}>
            {row.active ? "Scheduled" : "Hidden by dates"}
          </Badge>
        )}
      </p>
      {row.fixed && (
        <p className="mt-0.5 flex items-center gap-1 text-xs text-gray-400">
          <LockClosedIcon className="h-3 w-3" aria-hidden="true" /> Stays first
        </p>
      )}
    </div>
  );
}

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
              checked={!pinned && !row.fixed}
              disabled={row.fixed || !onPin}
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

function SaveBar({ busy, onSave, onDiscard, label }: { busy: boolean; onSave: () => void; onDiscard: () => void; label: string }) {
  return (
    <div className="sticky bottom-0 z-20 -mx-4 mt-4 flex items-center justify-end gap-2 border-t border-gray-700 bg-gray-900/95 px-4 py-3 backdrop-blur sm:mx-0 sm:rounded-lg sm:border">
      <span className="mr-auto text-sm text-gray-300">Unsaved changes</span>
      <Button onClick={onDiscard} disabled={busy} data-action="discard">
        Discard
      </Button>
      <Button variant="primary" onClick={onSave} disabled={busy} data-action="save-order">
        {label}
      </Button>
    </div>
  );
}

type OrderState = { order: string[]; pinned: string[]; rotation: string | null };

function stateOf(view: HomeView): OrderState {
  return {
    order: view.rows.filter((row) => !row.fixed).map((row) => row.entry),
    pinned: view.rows.filter((row) => row.pinned).map((row) => row.entry),
    rotation: view.rotation ?? null,
  };
}

function same(a: OrderState, b: OrderState): boolean {
  return a.rotation === b.rotation && a.order.join("\n") === b.order.join("\n") && [...a.pinned].sort().join("\n") === [...b.pinned].sort().join("\n");
}

function useApply(libraryKey: string) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const apply = async (call: () => Promise<HomeView>, done?: string): Promise<HomeView | null> => {
    setBusy(true);
    try {
      const view = await call();
      queryClient.setQueryData(["home", libraryKey], view);
      void queryClient.invalidateQueries({ queryKey: ["home"], exact: true });
      void queryClient.invalidateQueries({ queryKey: ["collections"] });
      void queryClient.invalidateQueries({ queryKey: ["collection"] });
      if (done) toast.show(done, { kind: "success", timeout: 3000 });
      return view;
    } catch (error) {
      toast.show(errorText(error), { kind: "error", timeout: 8000 });
      void queryClient.invalidateQueries({ queryKey: ["home", libraryKey] });
      return null;
    } finally {
      setBusy(false);
    }
  };
  return { busy, apply };
}

function HomeOrder({ view }: { view: HomeView }) {
  const queryClient = useQueryClient();
  const dialogs = useDialogs();
  const { busy, apply } = useApply(view.key);
  const saved = stateOf(view);
  const [state, setState] = useState<OrderState>(saved);
  const dirty = !same(state, saved);
  const allowLeave = useLeaveGuard(dirty && !busy, "Leave without saving?");
  const rows = useMemo(() => new Map(view.rows.map((row) => [row.entry, row])), [view]);
  const fixed = view.rows.find((row) => row.fixed);
  // Rows Plex lists now but the form does not know yet (a collection just shown) go to the end.
  const order = [...state.order.filter((entry) => rows.has(entry) && !rows.get(entry)!.fixed), ...saved.order.filter((entry) => !state.order.includes(entry))];
  const pinned = new Set(state.pinned);
  const rotation = !!state.rotation;
  const sensors = useRowSensors();

  useEffect(() => {
    if (!dirty) setState(stateOf(view));
    // Only when the page gets a new view: a form with changes keeps them.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [view]);

  const placeOf = (id: UniqueIdentifier) => order.indexOf(String(id)) + 2;
  const nameOf = (id: UniqueIdentifier) => rows.get(String(id))?.title ?? "row";
  const onDragEnd = ({ active, over }: DragEndEvent) => {
    if (!over || active.id === over.id) return;
    setState((current) => ({ ...current, order: arrayMove(order, order.indexOf(String(active.id)), order.indexOf(String(over.id))) }));
  };
  const setPin = (entry: string, value: boolean) =>
    setState((current) => ({ ...current, pinned: value ? [...current.pinned.filter((item) => item !== entry), entry] : current.pinned.filter((item) => item !== entry) }));
  const setPlace = (row: HomeRow, place: Place, value: boolean) => {
    // Shown at once; the answer from Plex replaces it, an error brings the old state back.
    const flip = (rows: HomeRow[]) => rows.map((item) => (item.entry === row.entry ? { ...item, [place]: value } : item));
    queryClient.setQueryData<HomeView>(["home", view.key], (old) => old && { ...old, rows: flip(old.rows), hidden: flip(old.hidden) });
    void apply(() =>
      unwrap(
        api.PUT("/api/home/{library_key}/visibility", {
          params: { path: { library_key: view.key } },
          body: { entry: row.entry, recommended: row.recommended, home: row.home, shared: row.shared, [place]: value },
        }),
      ),
    );
  };
  const save = async () => {
    const next = await apply(
      () =>
        unwrap(
          api.PUT("/api/home/{library_key}", {
            params: { path: { library_key: view.key } },
            body: { order: [...(fixed ? [fixed.entry] : []), ...order], pinned: state.pinned, rotation: state.rotation },
          }),
        ),
      "Order saved",
    );
    if (next) setState(stateOf(next));
  };
  const rotate = async () => {
    const next = await apply(() => unwrap(api.POST("/api/home/{library_key}/rotate", { params: { path: { library_key: view.key } } })), "Order rotated");
    if (next) setState(stateOf(next));
  };
  const forget = async () => {
    const ok = await dialogs.confirm({ title: "Forget the saved order?", body: "Plex keeps its current order.", confirm: "Forget", danger: true });
    if (!ok) return;
    allowLeave();
    const next = await apply(() => unwrap(api.DELETE("/api/home/{library_key}", { params: { path: { library_key: view.key } } })), "Order forgotten");
    if (next) setState(stateOf(next));
  };

  return (
    <div className="space-y-6">
      {view.error && <Notice tone="red">{view.error}</Notice>}
      <Card className="flex flex-col gap-4 p-4 md:flex-row md:items-end md:justify-between">
        <div className="max-w-md flex-1">
          <ScheduleField id="home-rotation" label="Rotate order" never="Off" value={state.rotation} onChange={(value) => setState((current) => ({ ...current, rotation: value }))} />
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

      {fixed || order.length ? (
        <Card className="home-order overflow-hidden">
          <ColumnHeads rotation={rotation} first="Row" />
          <div className="divide-y divide-gray-700">
            {fixed && <HubRow row={fixed} rotation={rotation} pinned busy={busy} onPlace={(place, value) => setPlace(fixed, place, value)} />}
            <DndContext sensors={sensors} collisionDetection={closestCenter} onDragEnd={onDragEnd} accessibility={{ announcements: announcements(nameOf, placeOf) }}>
              <SortableContext items={order} strategy={verticalListSortingStrategy}>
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
                      onPlace={(place, value) => setPlace(row, place, value)}
                    />
                  );
                })}
              </SortableContext>
            </DndContext>
          </div>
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
                <HubRow key={row.entry} row={row} rotation={false} pinned busy={busy} onPlace={(place, value) => setPlace(row, place, value)} />
              ))}
            </div>
          </Card>
        </section>
      )}

      {dirty && <SaveBar busy={busy} onSave={() => void save()} onDiscard={() => setState(saved)} label="Save order" />}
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

function LibraryOrder({ view }: { view: HomeView }) {
  const { busy, apply } = useApply(view.key);
  const saved = view.featured.map((entry) => entry.collection_id);
  const [featured, setFeatured] = useState<number[]>(saved);
  const dirty = featured.join(",") !== saved.join(",");
  useLeaveGuard(dirty && !busy, "Leave without saving?");
  const entries = useMemo(() => new Map([...view.featured, ...view.others].map((entry) => [entry.collection_id, entry])), [view]);
  const others = [...entries.values()].filter((entry) => !featured.includes(entry.collection_id)).sort((a, b) => a.title.localeCompare(b.title));
  const sensors = useRowSensors();

  useEffect(() => {
    if (!dirty) setFeatured(view.featured.map((entry) => entry.collection_id));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [view]);

  const ids = featured.map(String);
  const nameOf = (id: UniqueIdentifier) => entries.get(Number(id))?.title ?? "collection";
  const placeOf = (id: UniqueIdentifier) => ids.indexOf(String(id)) + 1;
  const onDragEnd = ({ active, over }: DragEndEvent) => {
    if (!over || active.id === over.id) return;
    setFeatured((current) => arrayMove(current, ids.indexOf(String(active.id)), ids.indexOf(String(over.id))));
  };
  const save = async () => {
    const next = await apply(
      () => unwrap(api.PUT("/api/home/{library_key}/library", { params: { path: { library_key: view.key } }, body: { featured } })),
      "Order saved",
    );
    if (next) setFeatured(next.featured.map((entry) => entry.collection_id));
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
      {dirty && <SaveBar busy={busy} onSave={() => void save()} onDiscard={() => setFeatured(saved)} label="Save order" />}
    </div>
  );
}

export function HomeScreen() {
  useTitle("Home screen");
  const [params, setParams] = useSearchParams();
  const libraries = useHomeLibraries();
  const list = libraries.data?.libraries ?? [];
  const wanted = params.get("library");
  const library = list.find((item) => item.key === wanted) ?? list[0];
  const tab = params.get("tab") === "library" ? "library" : "home";
  const view = useHomeView(library?.key ?? "");
  const base = `/collections/home?library=${library?.key ?? ""}`;
  return (
    <>
      <PageHeader
        title="Home screen"
        actions={
          list.length > 1 && library ? (
            <Segmented label="Library" value={library.key} onChange={(value) => setParams({ library: value, ...(tab === "library" ? { tab } : {}) })} options={list.map((item) => ({ value: item.key, label: item.title }))} />
          ) : undefined
        }
      />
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
              { key: "home", label: "Home and Recommended", to: base, active: tab === "home" },
              { key: "library", label: "Collections tab", to: `${base}&tab=library`, active: tab === "library" },
            ]}
          />
          <div className="mt-6">
            {view.isPending ? (
              <Loading />
            ) : view.error || !view.data ? (
              <Notice tone="red">{view.error?.message ?? "Cannot load the order"}</Notice>
            ) : tab === "home" ? (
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
