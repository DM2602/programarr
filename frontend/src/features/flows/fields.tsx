import { XMarkIcon } from "@heroicons/react/20/solid";
import { useEffect, useId, useMemo, useState, type KeyboardEvent } from "react";
import { useArrOptions, useMdblistLists, usePlexLibraries, useTmdbProviders, useTracearrServers } from "../../api/queries";
import type { NodeField } from "./common";
import { ValueSearch } from "./ValueSearch";

type Values = Record<string, unknown>;
type Option = { value: string; label: string };

const regions = safeNames("region");
const languages = safeNames("language");
const MOVIE_ONLY_GENRES = new Set(["history", "horror", "music", "romance", "thriller", "tv-movie"]);
const SHOW_ONLY_GENRES = new Set(["kids", "news", "reality", "soap", "talk"]);

function safeNames(type: "region" | "language"): Intl.DisplayNames | null {
  try {
    return new Intl.DisplayNames(["en"], { type });
  } catch {
    return null;
  }
}

function codeName(kind: string | null | undefined, code: string): string {
  const names = kind === "countries" ? regions : kind === "languages" ? languages : null;
  if (!names) return code;
  try {
    const name = names.of(code);
    return name && name !== code ? name : code;
  } catch {
    return code;
  }
}

export function fieldDefaults(fields: NodeField[]): Values {
  return Object.fromEntries(fields.map((field) => [field.key, field.default ?? (["multi", "tokens", "lookup"].includes(field.type) ? [] : field.type === "bool" ? false : "")]));
}

export type Rule = Values & { id: string; label?: string };
export type PortInfo = { key: string; label: string };

/** A filter's rules; older flat settings are one rule with the id "match". */
export function rulesOf(config: Values): Rule[] {
  if (Array.isArray(config.rules)) {
    return (config.rules as Values[]).filter((rule) => rule && typeof rule === "object").map((rule, index) => ({ ...rule, id: String(rule.id || (index === 0 ? "match" : `r${index + 1}`)) }));
  }
  const flat = Object.fromEntries(Object.entries(config).filter(([key]) => key !== "rules" && key !== "each"));
  return [{ ...flat, id: "match" }];
}

/** Settings for a new node: a filter with rules starts with one rule. */
export function nodeDefaults(type: { fields: NodeField[]; rules?: boolean; each_default?: boolean | null }): Values {
  if (!type.rules) return fieldDefaults(type.fields);
  return { rules: [{ id: "match", label: "", ...fieldDefaults(type.fields) }], each: type.each_default ?? false };
}

/** A node's outputs: fixed ones, or one per rule plus No match (labels from the server when known). */
export function portsOf(type: { ports: PortInfo[]; rules?: boolean }, config: Values, known?: PortInfo[]): PortInfo[] {
  if (!type.rules) return type.ports;
  const labels = new Map((known ?? []).map((port) => [port.key, port.label]));
  const rules = rulesOf(config);
  return [
    ...rules.map((rule, index) => ({
      key: rule.id,
      label: (typeof rule.label === "string" && rule.label.trim()) || labels.get(rule.id) || (rules.length === 1 ? "Match" : `Output ${index + 1}`),
    })),
    { key: "no_match", label: "No match" },
  ];
}

export function visible(field: NodeField, values: Values): boolean {
  if (!field.when) return true;
  return Object.entries(field.when).every(([key, allowed]) => allowed.includes(String(values[key] ?? "")));
}

/** Clear dependent selections that no longer apply after changing media type or region. */
export function sanitizeSourceValues(next: Values, prev?: Values): Values {
  let updated = next;
  const copy = () => {
    if (updated === next) updated = { ...next };
    return updated;
  };
  const region = typeof updated.region === "string" ? updated.region.trim() : "";
  if ("provider" in updated && !region && updated.provider) {
    copy().provider = "";
  }
  if ("monetization" in updated && !region && updated.monetization && updated.monetization !== "flatrate") {
    copy().monetization = "flatrate";
  }
  if (prev && "region" in prev && prev.region !== updated.region && !region) {
    if ("provider" in updated) copy().provider = "";
    if ("monetization" in updated) copy().monetization = "flatrate";
  }
  const genre = typeof updated.genre === "string" ? updated.genre : "";
  if (genre) {
    if (updated.type === "shows" && MOVIE_ONLY_GENRES.has(genre)) copy().genre = "";
    if (updated.type === "movies" && SHOW_ONLY_GENRES.has(genre)) copy().genre = "";
  }
  return updated;
}

const ALL: Option = { value: "all", label: "All" };

/** Options or suggestions a field loads from Radarr, Sonarr, MDBList, Tracearr or the Plex libraries. Where a source
 *  counts what was watched, all of them is a choice too. */
function useDynamic(
  dynamic: string | null | undefined,
  values?: Values,
): { options: Option[]; loading: boolean; settled: boolean; error: string | null } {
  const [service, what] = (dynamic ?? "").split(".");
  const arr = service === "radarr" || service === "sonarr" ? service : null;
  const options = useArrOptions(arr ?? "radarr", !!arr);
  const lists = useMdblistLists(service === "mdblist");
  const libraries = usePlexLibraries(what === "libraries");
  const servers = useTracearrServers(dynamic === "tracearr.servers");
  const isTmdbProviders = dynamic === "tmdb.providers";
  const tmdbRegion = isTmdbProviders && typeof values?.region === "string" ? values.region.trim().toUpperCase() : "";
  const tmdbKind: "movie" | "show" = values?.type === "shows" ? "show" : "movie";
  const tmdbProviders = useTmdbProviders(tmdbKind, tmdbRegion, isTmdbProviders && tmdbRegion.length === 2);
  return useMemo(() => {
    if (isTmdbProviders) {
      if (tmdbRegion.length !== 2) return { options: [], loading: false, settled: false, error: null };
      const list = (tmdbProviders.data?.providers ?? []).map((row) => ({ value: String(row.id), label: row.name }));
      return {
        options: list,
        loading: tmdbProviders.isPending,
        settled: Boolean(tmdbProviders.data) && !tmdbProviders.isFetching,
        error: tmdbProviders.error?.message ?? null,
      };
    }
    if (what === "libraries") {
      const list = (libraries.data?.libraries ?? []).map((row) => ({ value: row.key, label: row.title }));
      if (service !== "plex") return { options: [ALL, ...list], loading: libraries.isPending, settled: !libraries.isPending, error: libraries.error?.message ?? null };
      const error = libraries.error?.message ?? (libraries.data && !list.length ? "No libraries selected (Settings › Plex)" : null);
      return { options: list, loading: libraries.isPending, settled: !libraries.isPending, error };
    }
    if (arr) {
      const data = options.data;
      const error = options.error?.message ?? data?.error ?? (data && !data.configured ? "Not set up" : null);
      let list: Option[] = [];
      if (data && what === "profiles") list = data.profiles.map((row) => ({ value: String(row.id), label: row.name }));
      if (data && what === "root_folders") list = data.root_folders.map((row) => ({ value: row.path, label: row.path }));
      if (data && what === "tags") list = data.tags.map((row) => ({ value: row.label, label: row.label }));
      return { options: list, loading: options.isPending, settled: !options.isPending, error };
    }
    if (dynamic === "mdblist.static") {
      const owned = (lists.data?.lists ?? []).filter((row) => !row.dynamic).map((row) => ({ value: String(row.id), label: row.name }));
      return {
        options: [{ value: "managed", label: "Create once, then update" }, ...owned],
        loading: lists.isPending,
        settled: !lists.isPending,
        error: lists.error?.message ?? null,
      };
    }
    if (dynamic === "mdblist.lists") {
      const list = (lists.data?.lists ?? []).map((row) => ({ value: `${row.user}/${row.slug}`, label: `${row.name} (${row.user}/${row.slug})` }));
      const loading = lists.isPending && lists.fetchStatus !== "idle";
      return { options: list, loading, settled: !loading, error: null };
    }
    if (dynamic === "tracearr.servers") {
      const list = (servers.data?.servers ?? []).map((name) => ({ value: name, label: name }));
      return { options: [ALL, ...list], loading: servers.isPending, settled: !servers.isPending, error: servers.error?.message ?? null };
    }
    return { options: [], loading: false, settled: true, error: null };
  }, [
    arr,
    service,
    what,
    dynamic,
    isTmdbProviders,
    tmdbRegion,
    tmdbProviders.data,
    tmdbProviders.error,
    tmdbProviders.isFetching,
    tmdbProviders.isPending,
    options.data,
    options.error,
    options.isPending,
    lists.data,
    lists.isPending,
    lists.fetchStatus,
    libraries.data,
    libraries.error,
    libraries.isPending,
    servers.data,
    servers.error,
    servers.isPending,
  ]);
}

function Label({ htmlFor, children }: { htmlFor?: string; children: string }) {
  return (
    <label htmlFor={htmlFor} className="mb-1 block text-xs font-semibold text-gray-400">
      {children}
    </label>
  );
}

function Hint({ field }: { field: NodeField }) {
  return field.hint ? <p className="mt-1 text-xs text-gray-400">{field.hint}</p> : null;
}

function Toggle({ field, value, onChange }: { field: NodeField; value: unknown; onChange: (value: unknown) => void }) {
  const id = useId();
  return (
    <label htmlFor={id} className="flex cursor-pointer items-center justify-between gap-3 py-1 text-sm text-gray-200">
      {field.label}
      <input id={id} type="checkbox" className="peer sr-only" checked={!!value} onChange={(event) => onChange(event.target.checked)} data-field={field.key} />
      <span
        aria-hidden="true"
        className="relative h-5 w-9 shrink-0 rounded-full bg-gray-600 transition peer-checked:bg-indigo-600 peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2 peer-focus-visible:outline-indigo-400 after:absolute after:top-0.5 after:left-0.5 after:h-4 after:w-4 after:rounded-full after:bg-white after:transition peer-checked:after:translate-x-4"
      />
    </label>
  );
}

function Tokens({ field, value, onChange }: { field: NodeField; value: unknown; onChange: (value: unknown) => void }) {
  const id = useId();
  const [text, setText] = useState("");
  const dynamic = useDynamic(field.dynamic);
  const items = Array.isArray(value) ? (value as string[]) : [];
  const suggestions: Option[] = field.dynamic && field.dynamic.includes(".")
    ? dynamic.options
    : field.suggestions.map((code) => ({ value: code, label: codeName(field.dynamic, code) }));
  const add = (raw: string) => {
    const typed = raw.trim();
    // A name from the list stands for its code.
    const entry = suggestions.find((option) => option.label.toLowerCase() === typed.toLowerCase())?.value ?? typed;
    if (!entry || items.includes(entry)) return setText("");
    onChange([...items, entry]);
    setText("");
  };
  const onKey = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "Enter" || event.key === ",") {
      event.preventDefault();
      add(text);
    } else if (event.key === "Backspace" && !text && items.length) {
      onChange(items.slice(0, -1));
    }
  };
  return (
    <div>
      <Label htmlFor={id}>{field.label}</Label>
      <div className="flex min-h-10 flex-wrap items-center gap-1.5 rounded-md border border-gray-600 bg-gray-700 px-2 py-1.5 focus-within:border-indigo-500 focus-within:ring-1 focus-within:ring-indigo-500">
        {items.map((item) => (
          <span key={item} className="token inline-flex items-center gap-1 rounded bg-gray-600 py-0.5 pr-1 pl-2 text-xs text-gray-100" data-token={item}>
            {codeName(field.dynamic, item) !== item ? `${codeName(field.dynamic, item)} (${item})` : item}
            <button type="button" className="rounded text-gray-300 hover:text-white" onClick={() => onChange(items.filter((other) => other !== item))} aria-label={`Remove ${item}`}>
              <XMarkIcon className="h-3.5 w-3.5" />
            </button>
          </span>
        ))}
        <input
          id={id}
          value={text}
          list={`${id}-list`}
          placeholder={items.length ? "" : field.placeholder ?? ""}
          autoComplete="off"
          data-field={field.key}
          className="min-w-24 flex-1 bg-transparent py-0.5 text-sm text-white placeholder:text-gray-400 focus:outline-none"
          onChange={(event) => {
            const next = event.target.value;
            // A pick from the list arrives without "insertText": take it right away.
            const kind = (event.nativeEvent as InputEvent).inputType;
            if ((!kind || kind === "insertReplacementText") && suggestions.some((option) => option.value === next)) add(next);
            else setText(next);
          }}
          onKeyDown={onKey}
          onBlur={() => add(text)}
        />
        <datalist id={`${id}-list`}>
          {suggestions
            .filter((option) => !items.includes(option.value))
            .map((option) => (
              <option key={option.value} value={option.value}>
                {option.label !== option.value ? option.label : undefined}
              </option>
            ))}
        </datalist>
      </div>
      {dynamic.error && field.dynamic?.includes(".") && <p className="mt-1 text-xs text-yellow-200">{dynamic.error}</p>}
      <Hint field={field} />
    </div>
  );
}

function DynamicSelect({
  field,
  value,
  values,
  onChange,
}: {
  field: NodeField;
  value: unknown;
  values?: Values;
  onChange: (value: unknown) => void;
}) {
  const id = useId();
  const isTmdbProviders = field.dynamic === "tmdb.providers";
  const hasRegion = !isTmdbProviders || Boolean(typeof values?.region === "string" && values.region.trim());
  const { options, loading, settled, error } = useDynamic(field.dynamic, values);
  const current = value === null || value === undefined ? "" : String(value);
  const emptyLabel = isTmdbProviders ? "Any provider" : "Any";
  const allOptions = field.required ? options : [{ value: "", label: emptyLabel }, ...options];
  const parse = (raw: string) => (!raw ? "" : field.dynamic?.endsWith("profiles") ? Number(raw) : raw);
  // A required new node takes the first profile or folder, like Radarr's add dialog.
  useEffect(() => {
    if (field.required && !current && options.length) onChange(parse(options[0].value));
  }, [field.required, current, options, onChange, field.dynamic]);
  // Clear stale watch provider selection when region is cleared or new region/type no longer offers it.
  useEffect(() => {
    if (!isTmdbProviders || !current) return;
    if (!hasRegion) {
      onChange("");
      return;
    }
    if (settled && !error && !options.some((option) => option.value === current)) {
      onChange("");
    }
  }, [isTmdbProviders, hasRegion, current, settled, error, options, onChange]);
  if (isTmdbProviders && !hasRegion) {
    return (
      <div>
        <Label htmlFor={id}>{field.label}</Label>
        <select id={id} name={field.key} className="field-input" value="" data-field={field.key} disabled>
          <option value="">Choose a region first</option>
        </select>
        <Hint field={field} />
      </div>
    );
  }
  const known = allOptions.some((option) => option.value === current);
  return (
    <div>
      <Label htmlFor={id}>{field.label}</Label>
      <select
        id={id}
        name={field.key}
        className="field-input"
        value={current}
        data-field={field.key}
        disabled={(field.required && loading && !options.length) || (isTmdbProviders && loading && !options.length)}
        onChange={(event) => onChange(parse(event.target.value))}
      >
        {!known && <option value={current}>{current ? (loading || error ? current : `${current} (not found)`) : loading ? "Loading…" : "Choose"}</option>}
        {allOptions.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
      {error && <p className="mt-1 text-xs text-yellow-200">{error}</p>}
      <Hint field={field} />
    </div>
  );
}

function selectOptions(field: NodeField, values?: Values): Option[] {
  if (field.key === "region" && field.options.some((opt) => /^[A-Z]{2}$/.test(opt.value))) {
    const empty = field.options.filter((opt) => !opt.value);
    const countries = field.options
      .filter((opt) => Boolean(opt.value))
      .map((opt) => {
        const name = codeName("countries", opt.value);
        return { value: opt.value, label: name !== opt.value ? `${name} (${opt.value})` : opt.label };
      })
      .sort((a, b) => a.label.localeCompare(b.label, "en"));
    return [...empty, ...countries];
  }
  if (field.key === "genre" && values?.type === "shows") {
    return field.options.filter((opt) => !MOVIE_ONLY_GENRES.has(opt.value));
  }
  if (field.key === "genre" && values?.type === "movies") {
    return field.options.filter((opt) => !SHOW_ONLY_GENRES.has(opt.value));
  }
  return field.options;
}

export function ConfigField({
  field,
  value,
  values,
  onChange,
}: {
  field: NodeField;
  value: unknown;
  values?: Values;
  onChange: (value: unknown) => void;
}) {
  const id = useId();
  if (field.type === "bool") return <Toggle field={field} value={value} onChange={onChange} />;
  if (field.type === "tokens") return <Tokens field={field} value={value} onChange={onChange} />;
  if (field.type === "select" && field.dynamic) return <DynamicSelect field={field} value={value} values={values} onChange={onChange} />;
  if (field.type === "lookup") {
    return (
      <div>
        <Label htmlFor={id}>{field.label}</Label>
        <ValueSearch id={id} field={field} value={value} onChange={onChange} />
        <Hint field={field} />
      </div>
    );
  }
  if (field.type === "multi") {
    const chosen = Array.isArray(value) ? (value as string[]) : [];
    return (
      <fieldset>
        <legend className="mb-1 block text-xs font-semibold text-gray-400">{field.label}</legend>
        <div className="flex flex-wrap gap-1.5">
          {field.options.map((option) => {
            const on = chosen.includes(option.value);
            return (
              <button
                key={option.value}
                type="button"
                aria-pressed={on}
                data-option={option.value}
                onClick={() => onChange(on ? chosen.filter((v) => v !== option.value) : [...chosen, option.value])}
                className={`rounded-full border px-2.5 py-0.5 text-xs transition ${
                  on ? "border-indigo-500 bg-indigo-600/80 text-white" : "border-gray-600 bg-gray-800 text-gray-300 hover:border-gray-400 hover:text-white"
                }`}
              >
                {option.label}
              </button>
            );
          })}
        </div>
        <Hint field={field} />
      </fieldset>
    );
  }
  if (field.type === "select") {
    const opts = selectOptions(field, values);
    const disabled =
      field.key === "monetization" && values !== undefined && "region" in values && !(typeof values.region === "string" && values.region.trim());
    return (
      <div>
        <Label htmlFor={id}>{field.label}</Label>
        <select
          id={id}
          name={field.key}
          className="field-input"
          value={String(value ?? "")}
          disabled={disabled}
          data-field={field.key}
          onChange={(event) => onChange(event.target.value)}
        >
          {opts.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
        <Hint field={field} />
      </div>
    );
  }
  if (field.type === "number" || field.type === "decimal") {
    return (
      <div>
        <Label htmlFor={id}>{field.label}</Label>
        <input
          id={id}
          name={field.key}
          type="number"
          className="field-input max-w-36"
          min={field.min ?? undefined}
          max={field.max ?? undefined}
          placeholder={field.placeholder ?? undefined}
          step={field.step ?? (field.type === "decimal" ? 0.1 : 1)}
          value={value === null || value === undefined ? "" : String(value)}
          data-field={field.key}
          onChange={(event) => onChange(event.target.value === "" ? null : Number(event.target.value))}
        />
        <Hint field={field} />
      </div>
    );
  }
  if (field.key === "description") {
    return (
      <div>
        <Label htmlFor={id}>{field.label}</Label>
        <textarea
          id={id}
          className="field-input"
          rows={3}
          value={String(value ?? "")}
          data-field={field.key}
          onChange={(event) => onChange(event.target.value)}
        />
        <Hint field={field} />
      </div>
    );
  }
  const listId = field.suggestions.length ? `${id}-suggestions` : undefined;
  return (
    <div>
      <Label htmlFor={id}>{field.label}</Label>
      <input
        id={id}
        name={field.key}
        className="field-input"
        value={String(value ?? "")}
        placeholder={field.placeholder ?? undefined}
        list={listId}
        autoComplete="off"
        data-field={field.key}
        onChange={(event) => onChange(event.target.value)}
      />
      {listId && (
        <datalist id={listId}>
          {field.suggestions.map((suggestion) => (
            <option key={suggestion} value={suggestion} />
          ))}
        </datalist>
      )}
      <Hint field={field} />
    </div>
  );
}
