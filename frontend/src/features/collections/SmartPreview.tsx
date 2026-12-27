import { PlusIcon, TrashIcon } from "@heroicons/react/24/outline";
import { useEffect, useState } from "react";
import { Link } from "react-router";
import { api, unwrap, type Schemas } from "../../api/client";
import { useSmartRuleOptions } from "../../api/queries";
import { Button } from "../../components/Button";
import { SelectField } from "../../components/Controls";
import { Badge, Card, Empty, Loading, Notice } from "../../components/ui";
import { plural, timeAgo } from "../../lib/format";

type Condition = Schemas["SmartRuleCondition"];
type Field = Condition["field"];
type SortKey = NonNullable<Schemas["SmartRuleBody"]["sort"]>;
type TimeUnit = NonNullable<Condition["unit"]>;
type Preview = Schemas["SmartPreviewResponse"];

const FIELD_OPTIONS: { value: Field; label: string }[] = [
  { value: "unplayed", label: "Watch status" },
  { value: "genre", label: "Genre" },
  { value: "added_at", label: "Date added" },
];

const DEFAULT_CONDITIONS: Condition[] = [
  { field: "unplayed", op: "is", value: true, amount: null, unit: null },
  { field: "genre", op: "is", value: "Thriller", amount: null, unit: null },
  { field: "added_at", op: "in_last", value: null, amount: 30, unit: "d" },
];

function defaultCondition(field: Field, firstGenre: string): Condition {
  if (field === "genre") return { field, op: "is", value: firstGenre || "Thriller", amount: null, unit: null };
  if (field === "added_at") return { field, op: "in_last", value: null, amount: 30, unit: "d" };
  return { field, op: "is", value: true, amount: null, unit: null };
}

export function SmartPreview() {
  const [library, setLibrary] = useState("");
  const { data: opts, isPending, error: optsError } = useSmartRuleOptions(library, true);
  const [conditions, setConditions] = useState<Condition[]>(DEFAULT_CONDITIONS);
  const [sort, setSort] = useState<SortKey>("added_desc");
  const [limitText, setLimitText] = useState("25");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const selectedLibrary = library || opts?.selected_library || "";
  const genres = opts?.genres ?? [];
  const units = opts?.units ?? [
    { value: "d", label: "days" },
    { value: "w", label: "weeks" },
    { value: "m", label: "months" },
    { value: "y", label: "years" },
  ];

  // Preselect Thriller if available when genres load for the first time.
  useEffect(() => {
    if (!genres.length) return;
    setConditions((prev) =>
      prev.map((cond) => {
        if (cond.field !== "genre" || typeof cond.value !== "string") return cond;
        if (genres.some((g) => g.value.toLowerCase() === String(cond.value).toLowerCase())) return cond;
        const thriller = genres.find((g) => g.value.toLowerCase() === "thriller");
        return thriller ? { ...cond, value: thriller.value } : cond;
      }),
    );
  }, [genres]);

  if (isPending && !opts) return <Loading text="Loading Plex options…" />;
  if (optsError || !opts) return <Notice tone="red">{optsError?.message ?? "Cannot load smart rule options"}</Notice>;
  if (!opts.libraries.length) {
    return <Empty title="No movie libraries enabled">Enable a Plex movie library under Settings › Plex.</Empty>;
  }

  const updateCondition = (index: number, next: Condition) => {
    setConditions((prev) => prev.map((row, idx) => (idx === index ? next : row)));
  };

  const removeCondition = (index: number) => {
    setConditions((prev) => (prev.length > 1 ? prev.filter((_, idx) => idx !== index) : prev));
  };

  const addCondition = () => {
    if (conditions.length >= 12) return;
    const firstGenre = genres.find((g) => g.value.toLowerCase() === "thriller")?.value ?? genres[0]?.value ?? "Thriller";
    setConditions((prev) => [...prev, defaultCondition("genre", firstGenre)]);
  };

  const runPreview = async (page = 1) => {
    if (!selectedLibrary) return;
    setBusy(true);
    setError(null);
    const trimmedLimit = limitText.trim();
    const limit = trimmedLimit === "" ? null : Number(trimmedLimit);
    try {
      const result = await unwrap(
        api.POST("/api/collections/smart/preview", {
          body: {
            library_key: selectedLibrary,
            rule: { conditions, sort, limit },
            page,
            page_size: 20,
          },
        }),
      );
      setPreview(result);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Preview failed");
    } finally {
      setBusy(false);
    }
  };

  const libraryOptions = opts.libraries.map((lib) => ({ value: lib.key, label: lib.title }));
  const sortOptions = opts.sorts;

  return (
    <div className="space-y-6" data-testid="smart-rule-preview">
      {opts.error && <Notice tone="red">{opts.error}</Notice>}

      <Card className="p-4 sm:p-6">
        <div className="flex flex-col gap-4 md:flex-row md:items-end md:justify-between">
          <div className="flex flex-wrap items-end gap-3">
            <SelectField
              label="Plex movie library"
              id="smart-library"
              value={selectedLibrary}
              onChange={(value) => {
                setLibrary(value);
                setPreview(null);
              }}
              options={libraryOptions}
            />
            <SelectField
              label="Sort order"
              id="smart-sort"
              value={sort}
              onChange={(value) => setSort(value as SortKey)}
              options={sortOptions}
            />
            <div className="flex flex-col">
              <label htmlFor="smart-limit" className="mb-1 text-xs font-semibold text-gray-400">
                Cap
              </label>
              <input
                id="smart-limit"
                type="number"
                min={1}
                max={500}
                value={limitText}
                onChange={(event) => setLimitText(event.target.value)}
                placeholder="No cap"
                className="w-28 rounded-md border border-gray-600 bg-gray-800 px-3 py-2 text-sm text-gray-100 focus:border-indigo-500 focus:ring-1 focus:ring-indigo-500 focus:outline-none"
              />
            </div>
          </div>

          <div className="flex items-center gap-2">
            <Badge tone="indigo">Read-only preview</Badge>
            {(opts.server || opts.account) && (
              <span className="text-xs text-gray-400">
                {opts.server ?? "Plex"}
                {opts.account ? ` · ${opts.account}` : ""}
              </span>
            )}
          </div>
        </div>

        <div className="mt-5 space-y-3">
          <p className="text-xs font-semibold tracking-wide text-gray-400 uppercase">Match all rules (AND)</p>
          {conditions.map((cond, index) => (
            <div
              key={index}
              className="flex flex-col gap-2 rounded-md border border-gray-700 bg-gray-900/50 p-3 sm:flex-row sm:items-center"
              data-testid={`smart-rule-row-${index}`}
            >
              <select
                aria-label={`Rule ${index + 1} field`}
                value={cond.field}
                onChange={(event) =>
                  updateCondition(index, defaultCondition(event.target.value as Field, genres[0]?.value ?? "Thriller"))
                }
                className="rounded-md border border-gray-600 bg-gray-800 px-3 py-2 text-sm text-gray-100 focus:border-indigo-500 focus:outline-none"
              >
                {FIELD_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>

              {cond.field === "unplayed" && (
                <>
                  <span className="px-1 text-sm text-gray-400">is</span>
                  <select
                    aria-label={`Rule ${index + 1} watch status`}
                    value={cond.value ? "unwatched" : "watched"}
                    onChange={(event) =>
                      updateCondition(index, { ...cond, op: "is", value: event.target.value === "unwatched" })
                    }
                    className="rounded-md border border-gray-600 bg-gray-800 px-3 py-2 text-sm text-gray-100 focus:border-indigo-500 focus:outline-none"
                  >
                    <option value="unwatched">Unwatched</option>
                    <option value="watched">Watched</option>
                  </select>
                </>
              )}

              {cond.field === "genre" && (
                <>
                  <select
                    aria-label={`Rule ${index + 1} operator`}
                    value={cond.op}
                    onChange={(event) => updateCondition(index, { ...cond, op: event.target.value as Condition["op"] })}
                    className="rounded-md border border-gray-600 bg-gray-800 px-3 py-2 text-sm text-gray-100 focus:border-indigo-500 focus:outline-none"
                  >
                    <option value="is">is</option>
                    <option value="is_not">is not</option>
                  </select>
                  <input
                    type="text"
                    list="smart-genre-options"
                    aria-label={`Rule ${index + 1} genre`}
                    value={typeof cond.value === "string" ? cond.value : ""}
                    onChange={(event) => updateCondition(index, { ...cond, value: event.target.value })}
                    placeholder="Genre (e.g. Thriller)"
                    className="min-w-0 flex-1 rounded-md border border-gray-600 bg-gray-800 px-3 py-2 text-sm text-gray-100 focus:border-indigo-500 focus:outline-none"
                  />
                </>
              )}

              {cond.field === "added_at" && (
                <>
                  <select
                    aria-label={`Rule ${index + 1} date operator`}
                    value={cond.op}
                    onChange={(event) => updateCondition(index, { ...cond, op: event.target.value as Condition["op"] })}
                    className="rounded-md border border-gray-600 bg-gray-800 px-3 py-2 text-sm text-gray-100 focus:border-indigo-500 focus:outline-none"
                  >
                    <option value="in_last">in the last</option>
                    <option value="not_in_last">not in the last</option>
                  </select>
                  <input
                    type="number"
                    min={1}
                    max={3650}
                    aria-label={`Rule ${index + 1} amount`}
                    value={cond.amount ?? 30}
                    onChange={(event) =>
                      updateCondition(index, { ...cond, amount: Math.max(1, Number(event.target.value) || 1) })
                    }
                    className="w-24 rounded-md border border-gray-600 bg-gray-800 px-3 py-2 text-sm text-gray-100 focus:border-indigo-500 focus:outline-none"
                  />
                  <select
                    aria-label={`Rule ${index + 1} unit`}
                    value={cond.unit ?? "d"}
                    onChange={(event) => updateCondition(index, { ...cond, unit: event.target.value as TimeUnit })}
                    className="rounded-md border border-gray-600 bg-gray-800 px-3 py-2 text-sm text-gray-100 focus:border-indigo-500 focus:outline-none"
                  >
                    {units.map((unit) => (
                      <option key={unit.value} value={unit.value}>
                        {unit.label}
                      </option>
                    ))}
                  </select>
                </>
              )}

              <Button
                size="sm"
                variant="ghost"
                disabled={conditions.length <= 1}
                onClick={() => removeCondition(index)}
                aria-label={`Remove rule ${index + 1}`}
                icon={<TrashIcon className="h-4 w-4" />}
              >
                <span className="sr-only sm:not-sr-only">Remove</span>
              </Button>
            </div>
          ))}

          <datalist id="smart-genre-options">
            {genres.map((genre) => (
              <option key={genre.value} value={genre.value} />
            ))}
          </datalist>
        </div>

        <div className="mt-4 flex flex-wrap items-center justify-between gap-3">
          <Button
            size="sm"
            variant="ghost"
            disabled={conditions.length >= 12}
            onClick={addCondition}
            icon={<PlusIcon className="h-4 w-4" />}
            data-action="smart-add-rule"
          >
            Add rule
          </Button>
          <Button
            variant="primary"
            disabled={busy || !selectedLibrary}
            onClick={() => void runPreview(1)}
            data-action="smart-preview"
          >
            {busy ? "Previewing…" : "Preview"}
          </Button>
        </div>
      </Card>

      {error && <Notice tone="red">{error}</Notice>}

      {preview && (
        <div className="space-y-4" data-testid="smart-preview-results">
          <div className="flex flex-wrap items-center gap-2 text-sm text-gray-300">
            <span className="font-semibold text-gray-100">{plural(preview.total, "match", "matches")}</span>
            {preview.limit !== null && preview.total > preview.capped_total && (
              <Badge tone="yellow">Capped to {preview.capped_total}</Badge>
            )}
            {preview.rolling_dates && <Badge tone="blue">Rolling dates</Badge>}
            <span className="text-gray-400">
              Evaluated by {preview.server ?? "Plex"}
              {preview.account ? ` for account ${preview.account}` : ""}
            </span>
          </div>

          <p className="text-xs text-gray-400">
            Query:{" "}
            <code className="rounded bg-gray-900 px-1.5 py-0.5 break-all text-indigo-300">{preview.query}</code>
          </p>

          {preview.items.length ? (
            <Card className="divide-y divide-gray-700">
              {preview.items.map((item) => (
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
                    {item.genres.length > 0 && (
                      <p className="text-xs text-gray-400">{item.genres.join(", ")}</p>
                    )}
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge tone={item.watched ? "gray" : "green"}>{item.watched ? "Watched" : "Unwatched"}</Badge>
                    {item.added_at && (
                      <span className="text-xs text-gray-400">added {timeAgo(item.added_at)}</span>
                    )}
                  </div>
                </div>
              ))}
            </Card>
          ) : (
            <Empty title="No matching titles">Plex returned no movies for this rule.</Empty>
          )}

          {preview.pages > 1 && (
            <div className="flex items-center justify-between gap-3">
              <Button
                size="sm"
                disabled={busy || preview.page <= 1}
                onClick={() => void runPreview(preview.page - 1)}
              >
                Previous
              </Button>
              <span className="text-sm text-gray-400">
                Page {preview.page} of {preview.pages}
              </span>
              <Button
                size="sm"
                disabled={busy || preview.page >= preview.pages}
                onClick={() => void runPreview(preview.page + 1)}
              >
                Next
              </Button>
            </div>
          )}
        </div>
      )}

      <Notice tone="indigo">
        <p className="font-semibold">Not supported in this preview</p>
        <ul className="mt-1 list-disc space-y-0.5 pl-5 text-xs text-indigo-100/90">
          {opts.unsupported.map((item) => (
            <li key={item}>{item}</li>
          ))}
        </ul>
      </Notice>
    </div>
  );
}
