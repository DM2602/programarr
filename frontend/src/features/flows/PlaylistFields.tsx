import { ChevronDownIcon, ChevronUpIcon, XMarkIcon } from "@heroicons/react/20/solid";
import { usePlexLibraries } from "../../api/queries";
import type { NodeField } from "./common";
import { ConfigField, visible } from "./fields";

type Values = Record<string, unknown>;

/** Library order breaks ties between copies. The upstream flow determines playback order. */
export function PlaylistFields({ fields, config, onChange }: {
  fields: NodeField[];
  config: Values;
  onChange: (config: Values) => void;
}) {
  const libraries = usePlexLibraries(true);
  const options = (libraries.data?.libraries ?? []).filter((row) => row.type === "movie" || row.type === "show");
  const selected = Array.isArray(config.library_keys) ? config.library_keys.map(String) : [];
  const remaining = options.filter((row) => !selected.includes(row.key));
  const shows = options.some((row) => row.type === "show" && selected.includes(row.key));
  const set = (key: string, value: unknown) => {
    const next = { ...config, [key]: value };
    if (key === "show_mode" && value === "pilot") next.include_specials = false;
    onChange(next);
  };
  const move = (index: number, step: number) => {
    const next = [...selected];
    [next[index], next[index + step]] = [next[index + step], next[index]];
    set("library_keys", next);
  };
  const label = (key: string) => {
    const row = options.find((option) => option.key === key);
    if (!row) return libraries.isPending ? "Loading…" : `Library ${key} (unavailable)`;
    const duplicate = options.some((other) => other.key !== key && other.title === row.title && other.type === row.type);
    return `${row.title}${duplicate ? ` (#${key})` : ""} · ${row.type === "movie" ? "Movies" : "Shows"}`;
  };
  const button = "rounded p-1.5 text-gray-300 hover:bg-gray-700 hover:text-white disabled:opacity-30";
  return (
    <div className="mt-4 space-y-4">
      {fields.filter((field) => visible(field, config)).map((field) => {
        if (field.key === "show_mode" && !shows) return null;
        if (field.key === "include_specials" && (!shows || config.show_mode !== "all")) return null;
        if (field.key !== "library_keys") {
          return <ConfigField key={field.key} field={field} value={config[field.key]} onChange={(v) => set(field.key, v)} />;
        }
        return (
          <fieldset key={field.key} className="min-w-0">
            <legend className="mb-1 text-xs font-semibold text-gray-400">{field.label}</legend>
            <ol aria-label="Library priority" className="space-y-1">
              {selected.map((key, index) => (
                <li key={key} data-library={key} className="flex items-center gap-1 rounded-md bg-gray-900/50 px-1 py-1">
                  <span className="w-5 shrink-0 text-center text-xs text-indigo-300 tabular-nums">{index + 1}</span>
                  <span className="min-w-0 flex-1 text-sm text-gray-100 [overflow-wrap:anywhere]">{label(key)}</span>
                  <button type="button" className={button} aria-label={`Move ${label(key)} up`}
                    disabled={index === 0} onClick={() => move(index, -1)}>
                    <ChevronUpIcon className="h-4 w-4" />
                  </button>
                  <button type="button" className={button} aria-label={`Move ${label(key)} down`}
                    disabled={index === selected.length - 1} onClick={() => move(index, 1)}>
                    <ChevronDownIcon className="h-4 w-4" />
                  </button>
                  <button type="button" className={button} aria-label={`Remove ${label(key)}`}
                    onClick={() => set(field.key, selected.filter((id) => id !== key))}>
                    <XMarkIcon className="h-4 w-4" />
                  </button>
                </li>
              ))}
            </ol>
            {remaining.length > 0 && (
              <select aria-label="Add library" data-field={field.key} className="field-input mt-1" value=""
                onChange={(event) => set(field.key, [...selected, event.target.value])}>
                <option value="" disabled>Add library…</option>
                {remaining.map(({ key }) => <option key={key} value={key}>{label(key)}</option>)}
              </select>
            )}
            {libraries.isPending && <p className="text-xs text-gray-400">Loading libraries…</p>}
            {libraries.error ? (
              <p className="text-xs text-yellow-200">{libraries.error.message}</p>
            ) : libraries.data && !options.length && (
              <p className="text-xs text-yellow-200">No libraries selected (Settings › Plex)</p>
            )}
            <p className="mt-1 text-xs text-gray-400">{field.hint || "For duplicate copies, the first library wins."}</p>
          </fieldset>
        );
      })}
    </div>
  );
}
