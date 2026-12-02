import { KeyboardSensor, PointerSensor, useSensor, useSensors, type Announcements, type UniqueIdentifier } from "@dnd-kit/core";
import { sortableKeyboardCoordinates } from "@dnd-kit/sortable";
import { Bars2Icon, Squares2X2Icon } from "@heroicons/react/24/outline";
import { useQueryClient } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { Link } from "react-router";
import { api, errorText, unwrap, type Schemas } from "../../api/client";
import { Button } from "../../components/Button";
import { useToast } from "../../components/Toasts";
import { Badge } from "../../components/ui";
import { scheduleText } from "./schedule";

export type HomeView = Schemas["HomeView"];
export type HomeRow = Schemas["HomeRow"];
export type Place = "recommended" | "home" | "shared";

export const PLACES: { key: Place; label: string }[] = [
  { key: "recommended", label: "Recommended" },
  { key: "home", label: "Home" },
  { key: "shared", label: "Friends' Home" },
];

const KINDS: Record<HomeRow["kind"], string | null> = { builtin: "Plex", managed: null, franchise: "Franchise", other: "Other" };

export function useRowSensors() {
  return useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 4 } }), useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }));
}

export function announcements(name: (id: UniqueIdentifier) => string, place: (id: UniqueIdentifier) => number): Announcements {
  return {
    onDragStart: ({ active }) => `Picked up ${name(active.id)}.`,
    onDragOver: ({ active, over }) => (over ? `${name(active.id)} is at position ${place(over.id)}.` : `${name(active.id)} is outside the list.`),
    onDragEnd: ({ active, over }) => (over ? `${name(active.id)} dropped at position ${place(over.id)}.` : `${name(active.id)} dropped.`),
    onDragCancel: ({ active }) => `Moving ${name(active.id)} cancelled.`,
  };
}

export function Handle({ title, listeners, attributes }: { title: string; listeners?: object; attributes?: object }) {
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

export function Thumb({ row, icon }: { row: { image?: string | null }; icon?: ReactNode }) {
  if (!row.image) {
    return (
      <span className="flex aspect-[2/3] w-8 shrink-0 items-center justify-center rounded bg-gray-700/60 text-gray-400 ring-1 ring-gray-700">
        {icon ?? <Squares2X2Icon className="h-4 w-4" aria-hidden="true" />}
      </span>
    );
  }
  return <img src={row.image} alt="" loading="lazy" className="aspect-[2/3] w-8 shrink-0 rounded object-cover ring-1 ring-gray-700" />;
}

export function KindBadge({ row }: { row: HomeRow }) {
  const kind = KINDS[row.kind];
  return kind ? <Badge tone="gray">{kind}</Badge> : null;
}

export function RowTitle({ row }: { row: HomeRow }) {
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
        <KindBadge row={row} />
        {row.schedule && (
          <Badge tone={row.active ? "indigo" : "yellow"} title={scheduleText(row.schedule)}>
            {row.active ? "Scheduled" : "Hidden by dates"}
          </Badge>
        )}
      </p>
    </div>
  );
}

export function SaveBar({ busy, onSave, onDiscard, label }: { busy: boolean; onSave: () => void; onDiscard: () => void; label: string }) {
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

/** The rows of an edited order that are still in the library, then rows that came since (a collection just
 *  shown, say). */
export function mergeOrder(edited: string[], saved: string[]): string[] {
  const known = new Set(saved);
  const kept = edited.filter((entry) => known.has(entry));
  const taken = new Set(kept);
  return [...kept, ...saved.filter((entry) => !taken.has(entry))];
}

/** Some rows in a new order among themselves: they take the places they had between them, the other rows
 *  keep theirs. */
export function fillSlots(order: string[], entries: string[]): string[] {
  const chosen = new Set(entries);
  const queue = [...entries];
  return order.map((entry) => (chosen.has(entry) ? queue.shift() ?? entry : entry));
}

/** A row shown in one more place or one fewer. A collection Plex showed nowhere joins the end of the list,
 *  as Plex adds it there. */
export function withPlace(view: HomeView, row: HomeRow, place: Place, value: boolean): HomeView {
  const changed = (item: HomeRow) => (item.entry === row.entry ? { ...item, [place]: value } : item);
  if (value && view.hidden.some((item) => item.entry === row.entry)) {
    return { ...view, rows: [...view.rows, { ...row, [place]: value, listed: true }], hidden: view.hidden.filter((item) => item.entry !== row.entry) };
  }
  return { ...view, rows: view.rows.map(changed), hidden: view.hidden.map(changed) };
}

/** Calls that answer with a library's new view: it replaces the one on screen; an error brings back what
 *  the server has. */
export function useHomeActions() {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const apply = async (libraryKey: string, call: () => Promise<HomeView>, done?: string): Promise<HomeView | null> => {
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
  const setPlace = (libraryKey: string, row: HomeRow, place: Place, value: boolean) => {
    // Shown at once; the answer from Plex replaces it, an error brings the old state back.
    queryClient.setQueryData<HomeView>(["home", libraryKey], (old) => old && withPlace(old, row, place, value));
    return apply(libraryKey, () =>
      unwrap(
        api.PUT("/api/home/{library_key}/visibility", {
          params: { path: { library_key: libraryKey } },
          body: { entry: row.entry, recommended: row.recommended, home: row.home, shared: row.shared, [place]: value },
        }),
      ),
    );
  };
  return { busy, apply, setPlace };
}
