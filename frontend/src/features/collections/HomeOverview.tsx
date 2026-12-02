import { DndContext, closestCenter, type DragEndEvent, type UniqueIdentifier } from "@dnd-kit/core";
import { SortableContext, arrayMove, useSortable, verticalListSortingStrategy } from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { ArrowPathIcon, PlayIcon, PlusIcon } from "@heroicons/react/24/outline";
import { useEffect, useMemo, useState } from "react";
import { api, unwrap, type Schemas } from "../../api/client";
import { useHomeViews } from "../../api/queries";
import { SaveBar } from "../../components/Controls";
import { Button, buttonClass } from "../../components/Button";
import { Popover } from "../../components/Popover";
import { useToast } from "../../components/Toasts";
import { Badge, Card, Loading, Notice } from "../../components/ui";
import { useLeaveGuard } from "../../lib/useLeaveGuard";
import { Handle, KindBadge, RowTitle, Thumb, announcements, fillSlots, mergeOrder, useHomeActions, useRowSensors, type HomeRow, type HomeView } from "./homeParts";

export type HomePlace = "home" | "shared";
type Library = Schemas["HomeLibrary"];

const WHERE: Record<HomePlace, string> = { home: "Home", shared: "Friends' Home" };

function ContinueWatching() {
  return (
    <Card className="home-continue overflow-hidden">
      <div className="flex items-center gap-3 px-3 py-2">
        <span className="w-7 shrink-0" aria-hidden="true" />
        <Thumb row={{}} icon={<PlayIcon className="h-4 w-4" aria-hidden="true" />} />
        <p className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2 gap-y-1">
          <span className="truncate font-medium text-gray-100">Continue Watching</span>
          <Badge tone="gray">Plex</Badge>
        </p>
      </div>
    </Card>
  );
}

function OverviewRow({ row, place, busy, onRemove }: { row: HomeRow; place: HomePlace; busy: boolean; onRemove: () => void }) {
  const sortable = useSortable({ id: row.entry });
  const style = { transform: CSS.Transform.toString(sortable.transform), transition: sortable.transition };
  return (
    <div
      ref={sortable.setNodeRef}
      style={style}
      className={`home-row flex items-center gap-3 bg-gray-800 px-3 py-2 ${sortable.isDragging ? "relative z-10 shadow-lg ring-1 ring-indigo-500" : ""}`}
      data-entry={row.entry}
      data-title={row.title}
    >
      <Handle title={row.title} listeners={sortable.listeners} attributes={sortable.attributes} />
      <Thumb row={row} />
      <RowTitle row={row} />
      <Button size="sm" variant="ghost" onClick={onRemove} disabled={busy} aria-label={`Remove ${row.title} from ${WHERE[place]}`} data-action="remove-row">
        Remove
      </Button>
    </div>
  );
}

function AddRow({ rows, place, busy, onAdd }: { rows: HomeRow[]; place: HomePlace; busy: boolean; onAdd: (row: HomeRow) => void }) {
  if (!rows.length) {
    return (
      <Button size="sm" icon={<PlusIcon className="h-4 w-4" />} disabled data-action="add-row">
        Add row
      </Button>
    );
  }
  return (
    <Popover
      label={`Add to ${WHERE[place]}`}
      button={
        <>
          <PlusIcon className="h-4 w-4" aria-hidden="true" />
          Add row
        </>
      }
      buttonClass={buttonClass("default", "sm")}
      data={{ "data-action": "add-row" }}
      padding="p-2"
      width={384}
    >
      {(close) => (
        <ul className="add-rows max-h-80 space-y-1 overflow-y-auto">
          {rows.map((row) => (
            <li key={row.entry}>
              <button
                type="button"
                className="flex w-full items-center gap-3 rounded-lg px-2 py-1.5 text-left hover:bg-gray-700 focus-visible:bg-gray-700 disabled:opacity-50"
                disabled={busy}
                onClick={() => {
                  close();
                  onAdd(row);
                }}
                data-entry={row.entry}
                data-title={row.title}
              >
                <Thumb row={row} />
                <span className="min-w-0 flex-1 truncate text-sm font-medium text-gray-100">{row.title}</span>
                <KindBadge row={row} />
              </button>
            </li>
          ))}
        </ul>
      )}
    </Popover>
  );
}

function LibrarySection({ library, view, order, place, busy, onOrder, onPlace }: {
  library: Library;
  view: HomeView;
  order: string[];
  place: HomePlace;
  busy: boolean;
  onOrder: (order: string[]) => void;
  onPlace: (row: HomeRow, value: boolean) => void;
}) {
  const sensors = useRowSensors();
  const rows = useMemo(() => new Map(view.rows.map((row) => [row.entry, row])), [view]);
  const shown = order.filter((entry) => rows.get(entry)?.[place]);
  const others = [
    ...order.flatMap((entry) => {
      const row = rows.get(entry);
      return row && !row[place] ? [row] : [];
    }),
    // A collection that waits for its dates is set for Home already, though Plex lists it nowhere yet.
    ...view.hidden.filter((row) => !row[place]),
  ];
  const nameOf = (id: UniqueIdentifier) => rows.get(String(id))?.title ?? "row";
  const placeOf = (id: UniqueIdentifier) => shown.indexOf(String(id)) + 1;
  const onDragEnd = ({ active, over }: DragEndEvent) => {
    if (!over || active.id === over.id) return;
    onOrder(fillSlots(order, arrayMove(shown, shown.indexOf(String(active.id)), shown.indexOf(String(over.id)))));
  };
  return (
    <section aria-labelledby={`home-library-${library.key}`} className="home-library" data-library={library.key}>
      <div className="mb-3 flex flex-wrap items-center gap-x-3 gap-y-2">
        <h2 id={`home-library-${library.key}`} className="text-lg font-semibold text-gray-300">
          {library.title}
        </h2>
        {view.rotation_label && (
          <Badge tone="gray" icon={<ArrowPathIcon className="h-3 w-3" aria-hidden="true" />} title="Order rotates">
            {view.rotation_label}
          </Badge>
        )}
        <div className="ml-auto">
          <AddRow rows={others} place={place} busy={busy} onAdd={(row) => onPlace(row, true)} />
        </div>
      </div>
      {view.error ? (
        <Notice tone="red">{view.error}</Notice>
      ) : (
        <Card className="overflow-hidden">
          {shown.length ? (
            <DndContext sensors={sensors} collisionDetection={closestCenter} onDragEnd={onDragEnd} accessibility={{ announcements: announcements(nameOf, placeOf) }}>
              <SortableContext items={shown} strategy={verticalListSortingStrategy}>
                <div className="divide-y divide-gray-700">
                  {shown.map((entry) => (
                    <OverviewRow key={entry} row={rows.get(entry)!} place={place} busy={busy} onRemove={() => onPlace(rows.get(entry)!, false)} />
                  ))}
                </div>
              </SortableContext>
            </DndContext>
          ) : (
            <p className="px-3 py-3 text-sm text-gray-400">No rows</p>
          )}
        </Card>
      )}
    </section>
  );
}

/** Plex' Home as one list: Continue Watching, then each library's rows on Home (or on friends' Home). Rows
 *  move within their library; saving writes the library's order, which its Recommended tab shares. */
export function HomeOverview({ libraries, place }: { libraries: Library[]; place: HomePlace }) {
  const queries = useHomeViews(libraries.map((library) => library.key));
  const { busy, apply, setPlace } = useHomeActions();
  const toast = useToast();
  const [saving, setSaving] = useState(false);
  const [drafts, setDrafts] = useState<Record<string, string[]>>({});
  const items = libraries.map((library, index) => {
    const view = queries[index]?.data;
    const saved = view ? view.rows.map((row) => row.entry) : [];
    const draft = drafts[library.key];
    const order = draft ? mergeOrder(draft, saved) : saved;
    return { library, query: queries[index], view, order, dirty: !!draft && order.join("\n") !== saved.join("\n") };
  });
  const dirty = items.filter((item) => item.dirty);
  const working = busy || saving;
  useLeaveGuard(dirty.length > 0 && !working, "Leave without saving?", true);

  // An edit that matches Plex' order again is dropped, so the order follows the server from then on.
  const unchanged = items.filter((item) => drafts[item.library.key] && !item.dirty).map((item) => item.library.key);
  const unchangedKey = unchanged.join(",");
  useEffect(() => {
    if (!unchangedKey) return;
    const keys = new Set(unchangedKey.split(","));
    setDrafts((current) => Object.fromEntries(Object.entries(current).filter(([key]) => !keys.has(key))));
  }, [unchangedKey]);

  const save = async () => {
    setSaving(true);
    let done = 0;
    try {
      for (const item of dirty) {
        const key = item.library.key;
        const next = await apply(key, () => unwrap(api.PUT("/api/home/{library_key}/order", { params: { path: { library_key: key } }, body: { order: item.order } })));
        if (!next) continue;
        done += 1;
        setDrafts((current) => Object.fromEntries(Object.entries(current).filter(([other]) => other !== key)));
      }
    } finally {
      setSaving(false);
    }
    if (done) toast.show("Order saved", { kind: "success", timeout: 3000 });
  };

  return (
    <div className="home-overview space-y-8">
      <ContinueWatching />
      {items.map(({ library, query, view, order }) => (
        <div key={library.key}>
          {query?.isPending ? (
            <section aria-label={library.title}>
              <h2 className="mb-3 text-lg font-semibold text-gray-300">{library.title}</h2>
              <Loading />
            </section>
          ) : query?.error || !view ? (
            <section aria-label={library.title}>
              <h2 className="mb-3 text-lg font-semibold text-gray-300">{library.title}</h2>
              <Notice tone="red">{query?.error?.message ?? "Cannot load the rows"}</Notice>
            </section>
          ) : (
            <LibrarySection
              library={library}
              view={view}
              order={order}
              place={place}
              busy={working}
              onOrder={(next) => setDrafts((current) => ({ ...current, [library.key]: next }))}
              onPlace={(row, value) => void setPlace(library.key, row, place, value)}
            />
          )}
        </div>
      ))}
      {dirty.length > 0 && <SaveBar busy={working} onSave={() => void save()} onDiscard={() => setDrafts({})} label="Save order" />}
    </div>
  );
}
