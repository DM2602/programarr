import { CheckIcon, XMarkIcon } from "@heroicons/react/20/solid";
import { createContext, useContext, useEffect, useRef, useState, type KeyboardEvent } from "react";
import type { Schemas } from "../../api/client";
import { usePlexLibraries, usePlexValues, type PlexValueKind } from "../../api/queries";
import { Spinner } from "../../components/ui";
import { useDebounced } from "../../lib/useDebounced";
import type { NodeField } from "./common";

type Value = Schemas["PlexValue"];

/** The Plex library the open node gets its titles from, null unless it is the only source. */
export const LibraryContext = createContext<string | null>(null);

const nameOf = (value: Value) => (value.note ? `${value.name} (${value.note})` : value.name);

/** Search the actors, directors, studios or labels of the connected Plex library and choose some. */
export function ValueSearch({ id, field, value, onChange }: { id: string; field: NodeField; value: unknown; onChange: (value: unknown) => void }) {
  const connected = useContext(LibraryContext);
  const libraries = usePlexLibraries(!!connected);
  const shows = libraries.data?.libraries.some((row) => row.key === connected && row.type !== "movie");
  const library = shows ? null : connected;
  const chosen = Array.isArray(value) ? (value as Value[]) : [];
  const [text, setText] = useState("");
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const list = useRef<HTMLDivElement>(null);
  const query = useDebounced(text.trim(), 250);
  const search = usePlexValues({ library: library ?? "", kind: (field.dynamic ?? "").replace("plex.", "") as PlexValueKind, q: query }, open && !!library);
  const found = search.data?.values ?? [];
  const settled = !!search.data && !search.isPlaceholderData && query === text.trim(); // the list fits the text
  const option = (index: number) => `${id}-option-${index}`;
  const shown = open && !!library;

  useEffect(() => {
    if (shown) list.current?.scrollIntoView({ block: "nearest" }); // the panel scrolls, and the field can be at its end
  }, [shown, search.data, search.error]);
  useEffect(() => {
    if (shown) document.getElementById(`${id}-option-${active}`)?.scrollIntoView({ block: "nearest" });
  }, [shown, active, id]);

  const toggle = (picked: Value) => {
    onChange(chosen.some((other) => other.id === picked.id) ? chosen.filter((other) => other.id !== picked.id) : [...chosen, picked]);
    setText("");
    setActive(0);
    setOpen(false);
  };
  const onKey = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (!open) setOpen(true);
      else setActive(Math.max(0, Math.min(found.length - 1, active + (event.key === "ArrowDown" ? 1 : -1))));
    } else if (event.key === "Enter") {
      event.preventDefault();
      if (shown && settled && found[active]) toggle(found[active]);
    } else if (event.key === "Escape" && open) {
      event.stopPropagation();
      setOpen(false);
    } else if (event.key === "Backspace" && !text && chosen.length) {
      onChange(chosen.slice(0, -1));
    }
  };

  return (
    <div>
      <div className="flex min-h-10 flex-wrap items-center gap-1.5 rounded-md border border-gray-600 bg-gray-700 px-2 py-1.5 focus-within:border-indigo-500 focus-within:ring-1 focus-within:ring-indigo-500">
        {chosen.map((item) => (
          <span key={item.id} className="token inline-flex max-w-full items-center gap-1 rounded bg-gray-600 py-0.5 pr-1 pl-2 text-xs text-gray-100" data-token={item.name}>
            <span className="truncate" title={nameOf(item)}>
              {item.name}
              {item.note && <span className="text-gray-300"> ({item.note})</span>}
            </span>
            <button
              type="button"
              className="shrink-0 rounded text-gray-300 hover:text-white"
              onClick={() => onChange(chosen.filter((other) => other.id !== item.id))}
              aria-label={`Remove ${nameOf(item)}`}
            >
              <XMarkIcon className="h-3.5 w-3.5" />
            </button>
          </span>
        ))}
        <input
          id={id}
          role="combobox"
          aria-autocomplete="list"
          aria-expanded={shown}
          aria-controls={shown && found.length ? `${id}-list` : undefined}
          aria-activedescendant={shown && found[active] ? option(active) : undefined}
          value={text}
          disabled={!library}
          placeholder={chosen.length ? "" : "Search"}
          autoComplete="off"
          data-field={field.key}
          className="min-w-24 flex-1 bg-transparent py-0.5 text-sm text-white placeholder:text-gray-400 focus:outline-none"
          onChange={(event) => {
            setText(event.target.value);
            setActive(0);
            setOpen(true);
          }}
          onClick={() => setOpen(true)}
          onBlur={() => setOpen(false)}
          onKeyDown={onKey}
        />
      </div>
      {!library && <p className="mt-1 text-xs text-yellow-200">Connect one Plex movie library</p>}
      {shown && (
        <div
          ref={list}
          className="mt-1 rounded-md border border-gray-600 bg-gray-900/70 text-sm"
          onMouseDown={(event) => event.preventDefault()} // the field keeps the focus, also while the list is scrolled
          data-values={settled ? search.data?.total : "loading"}
        >
          {search.error ? (
            <p className="px-2.5 py-2 text-xs text-yellow-200" role="alert">{search.error.message}</p>
          ) : !search.data ? (
            <p className="flex items-center gap-2 px-2.5 py-2 text-xs text-gray-400" role="status">
              <Spinner className="h-3.5 w-3.5" /> Searching…
            </p>
          ) : !found.length ? (
            <p className="px-2.5 py-2 text-xs text-gray-400" role="status">{query ? "No matches" : "None in this library"}</p>
          ) : (
            <ul id={`${id}-list`} role="listbox" aria-label={field.label} aria-multiselectable="true" aria-busy={!settled} className="max-h-60 overflow-y-auto py-1">
              {found.map((item, index) => {
                const on = chosen.some((other) => other.id === item.id);
                return (
                  <li
                    key={item.id}
                    id={option(index)}
                    role="option"
                    aria-selected={on}
                    className={`flex cursor-pointer items-center gap-2 px-2.5 py-1.5 ${index === active ? "bg-gray-700 text-white" : "text-gray-200 hover:bg-gray-700/60"}`}
                    onClick={() => toggle(item)}
                  >
                    <span className="min-w-0 flex-1">
                      <span className="block truncate">{item.name}</span>
                      {item.note && <span className="block truncate text-xs text-gray-400">{item.note}</span>}
                    </span>
                    {on && <CheckIcon className="h-4 w-4 shrink-0 text-indigo-300" aria-hidden="true" />}
                  </li>
                );
              })}
            </ul>
          )}
          {!search.error && !!search.data && search.data.total > found.length && (
            <p className="border-t border-gray-700 px-2.5 py-1.5 text-xs text-gray-400">
              {found.length} of {search.data.total}
            </p>
          )}
        </div>
      )}
    </div>
  );
}
