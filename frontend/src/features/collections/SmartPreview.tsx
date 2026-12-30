import { ArrowPathIcon, PencilSquareIcon, PlusIcon, TrashIcon } from "@heroicons/react/24/outline";
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router";
import { api, errorText, unwrap, type Schemas } from "../../api/client";
import { useSmartCollections, useSmartRuleOptions } from "../../api/queries";
import { Button, ButtonLink } from "../../components/Button";
import { Segmented, SelectField } from "../../components/Controls";
import { useDialogs } from "../../components/Dialogs";
import { useToast } from "../../components/Toasts";
import { Badge, Card, Empty, Loading, Notice } from "../../components/ui";
import { plural, timeAgo } from "../../lib/format";
import { PLAY_STATE_LABEL, PLAY_STATES, PlayStateNotice, PreviewAccount, type Collection, type PlayState } from "./common";

type Condition = Schemas["SmartRuleCondition"];
type Field = Condition["field"];
type SortKey = NonNullable<Schemas["SmartRuleBody"]["sort"]>;
type TimeUnit = NonNullable<Condition["unit"]>;
type Preview = Schemas["SmartPreviewResponse"];
type SubmittedRule = { library_key: string; rule: Schemas["SmartRuleBody"] };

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

function preferredGenreValue(genres: Schemas["SmartOption"][]): string {
  return genres.find((g) => g.label.toLowerCase() === "thriller")?.value ?? genres[0]?.value ?? "Thriller";
}

function defaultConditions(genres: Schemas["SmartOption"][]): Condition[] {
  return [
    { field: "unplayed", op: "is", value: true, amount: null, unit: null },
    { field: "genre", op: "is", value: preferredGenreValue(genres), amount: null, unit: null },
    { field: "added_at", op: "in_last", value: null, amount: 30, unit: "d" },
  ];
}

function cloneConditions(conditions: Condition[]): Condition[] {
  return conditions.map((cond) => ({
    field: cond.field,
    op: cond.op,
    value: cond.value ?? null,
    amount: cond.amount ?? null,
    unit: cond.unit ?? null,
  }));
}

export function SmartPreview({ editId = null }: { editId?: number | null }) {
  const queryClient = useQueryClient();
  const dialogs = useDialogs();
  const toast = useToast();
  const navigate = useNavigate();

  const savedQuery = useSmartCollections(true);
  const savedCollections = savedQuery.data?.collections ?? [];

  const [editingId, setEditingId] = useState<number | null>(editId);
  const [title, setTitle] = useState("");
  const [library, setLibrary] = useState("");
  const { data: opts, isPending, error: optsError } = useSmartRuleOptions(library, true);
  const [conditions, setConditions] = useState<Condition[]>(DEFAULT_CONDITIONS);
  const [sort, setSort] = useState<SortKey>("added_desc");
  const [limitText, setLimitText] = useState("25");
  const [playState, setPlayState] = useState<PlayState>("server");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [previewLabel, setPreviewLabel] = useState<string | null>(null);
  const [previewCollectionId, setPreviewCollectionId] = useState<number | null>(null);
  const [submitted, setSubmitted] = useState<SubmittedRule | null>(null);
  const [busy, setBusy] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saveNotice, setSaveNotice] = useState<{ id: number; text: string } | null>(null);
  const loadedEditRef = useRef<number | null>(null);

  const requestSeqRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);

  const selectedLibrary = library || opts?.selected_library || "";
  const genresMatchLibrary = Boolean(opts && opts.selected_library === selectedLibrary);
  const activeGenres = genresMatchLibrary ? (opts?.genres ?? null) : null;
  const genres = activeGenres ?? [];
  const units = opts?.units ?? [
    { value: "d", label: "days" },
    { value: "w", label: "weeks" },
    { value: "m", label: "months" },
    { value: "y", label: "years" },
  ];

  useEffect(() => {
    setEditingId(editId);
  }, [editId]);

  useEffect(() => {
    return () => {
      requestSeqRef.current += 1;
      abortRef.current?.abort();
    };
  }, []);

  // Load saved smart collection into the editor when editingId changes.
  useEffect(() => {
    if (!editingId) {
      loadedEditRef.current = null;
      return;
    }
    if (loadedEditRef.current === editingId) return;
    const found = savedCollections.find((row) => row.id === editingId);
    if (!found) return;
    loadedEditRef.current = editingId;
    setTitle(found.title);
    setLibrary(found.library_key);
    if (found.smart_rule) {
      setConditions(cloneConditions(found.smart_rule.conditions));
      setSort(found.smart_rule.sort ?? "added_desc");
      setLimitText(found.smart_rule.limit !== null && found.smart_rule.limit !== undefined ? String(found.smart_rule.limit) : "");
    }
    setPlayState(found.play_state ?? "server");
    setPreview(null);
    setPreviewLabel(null);
    setPreviewCollectionId(null);
    setSubmitted(null);
    setError(null);
  }, [editingId, savedCollections]);

  // Resolve genre conditions to the active library's Plex filter keys (preferring Thriller on initial load).
  // Keep saved genres intact when editing even if they are not listed in the current library's options.
  useEffect(() => {
    if (!activeGenres?.length) return;
    setConditions((prev) => {
      let changed = false;
      const next = prev.map((cond) => {
        if (cond.field !== "genre" || typeof cond.value !== "string") return cond;
        if (activeGenres.some((g) => g.value === cond.value)) return cond;
        const byLabel = activeGenres.find((g) => g.label.toLowerCase() === String(cond.value).toLowerCase());
        if (byLabel) {
          if (byLabel.value === cond.value) return cond;
          changed = true;
          return { ...cond, value: byLabel.value };
        }
        if (editingId !== null) return cond;
        const target = preferredGenreValue(activeGenres);
        if (target === cond.value) return cond;
        changed = true;
        return { ...cond, value: target };
      });
      return changed ? next : prev;
    });
  }, [activeGenres, editingId]);

  const invalidatePreview = () => {
    requestSeqRef.current += 1;
    abortRef.current?.abort();
    abortRef.current = null;
    setBusy(false);
    setPreview(null);
    setPreviewLabel(null);
    setPreviewCollectionId(null);
    setSubmitted(null);
    setError(null);
    setSaveNotice(null);
  };

  if (isPending && !opts) return <Loading text="Loading Plex options…" />;
  if (optsError || !opts) return <Notice tone="red">{optsError?.message ?? "Cannot load smart rule options"}</Notice>;
  if (!opts.libraries.length) {
    return <Empty title="No movie libraries enabled">Enable a Plex movie library under Settings › Plex.</Empty>;
  }

  const editingItem = editingId ? savedCollections.find((row) => row.id === editingId) ?? null : null;

  const parseRule = (): Schemas["SmartRuleBody"] | null => {
    const trimmedLimit = limitText.trim();
    let limit: number | null = null;
    if (trimmedLimit !== "") {
      const parsed = Number(trimmedLimit);
      if (!Number.isInteger(parsed) || parsed < 1 || parsed > 500) {
        setError("Cap must be a whole number between 1 and 500");
        return null;
      }
      limit = parsed;
    }
    return { conditions, sort, limit };
  };

  const updateCondition = (index: number, next: Condition) => {
    invalidatePreview();
    setConditions((prev) => prev.map((row, idx) => (idx === index ? next : row)));
  };

  const removeCondition = (index: number) => {
    if (conditions.length <= 1) return;
    invalidatePreview();
    setConditions((prev) => prev.filter((_, idx) => idx !== index));
  };

  const addCondition = () => {
    if (conditions.length >= 12) return;
    invalidatePreview();
    setConditions((prev) => [...prev, defaultCondition("genre", preferredGenreValue(genres))]);
  };

  const resetEditor = () => {
    loadedEditRef.current = null;
    setEditingId(null);
    setTitle("");
    setConditions(defaultConditions(genres));
    setSort("added_desc");
    setLimitText("25");
    setPlayState("server");
    invalidatePreview();
    navigate("/collections?tab=smart", { replace: true });
  };

  const runPreview = async (page = 1, target?: SubmittedRule) => {
    const libraryKey = target?.library_key ?? selectedLibrary;
    if (!libraryKey) return;

    const rule = target ? target.rule : parseRule();
    if (!rule) return;

    const seq = ++requestSeqRef.current;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setBusy(true);
    setError(null);
    try {
      const result = await unwrap(
        api.POST("/api/collections/smart/preview", {
          body: {
            library_key: libraryKey,
            rule,
            page,
            page_size: 20,
          },
          signal: controller.signal,
        }),
      );
      if (seq !== requestSeqRef.current) return;
      setSubmitted({ library_key: libraryKey, rule });
      setPreviewLabel(null);
      setPreviewCollectionId(null);
      setPreview(result);
    } catch (err) {
      if (seq !== requestSeqRef.current) return;
      setPreview(null);
      setSubmitted(null);
      setError(err instanceof Error ? err.message : "Preview failed");
    } finally {
      if (seq === requestSeqRef.current) {
        abortRef.current = null;
        setBusy(false);
      }
    }
  };

  const refreshSavedPreview = async (collection: Collection, page = 1) => {
    const seq = ++requestSeqRef.current;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setBusy(true);
    setError(null);
    try {
      const result = await unwrap(
        api.GET("/api/collections/smart/{collection_id}/preview", {
          params: { path: { collection_id: collection.id }, query: { page, page_size: 20 } },
          signal: controller.signal,
        }),
      );
      if (seq !== requestSeqRef.current) return;
      setSubmitted(null);
      setPreviewCollectionId(collection.id);
      setPreviewLabel(collection.title);
      setPreview(result);
    } catch (err) {
      if (seq !== requestSeqRef.current) return;
      setPreview(null);
      setError(errorText(err));
    } finally {
      if (seq === requestSeqRef.current) {
        abortRef.current = null;
        setBusy(false);
      }
    }
  };

  const saveCollection = async () => {
    const trimmedTitle = title.trim();
    if (!trimmedTitle) {
      setError("Name the smart collection");
      return;
    }
    const rule = parseRule();
    if (!rule || !selectedLibrary) return;

    setSaving(true);
    setError(null);
    setSaveNotice(null);
    try {
      const result = editingId
        ? await unwrap(
          api.PUT("/api/collections/smart/{collection_id}", {
            params: { path: { collection_id: editingId } },
            body: { library_key: selectedLibrary, title: trimmedTitle, rule, play_state: playState },
          }),
        )
        : await unwrap(
          api.POST("/api/collections/smart", {
            body: { library_key: selectedLibrary, title: trimmedTitle, rule, play_state: playState },
          }),
        );
      void queryClient.invalidateQueries({ queryKey: ["smart-collections"] });
      void queryClient.invalidateQueries({ queryKey: ["collections"] });
      void queryClient.invalidateQueries({ queryKey: ["collections-other"] });
      void queryClient.invalidateQueries({ queryKey: ["collection", result.collection.id] });
      void queryClient.invalidateQueries({ queryKey: ["smart-preview", result.collection.id] });
      setSaveNotice({
        id: result.collection.id,
        text: result.message,
      });
      toast.show(result.message, { kind: result.changed ? "success" : "info", timeout: 3500 });
      if (previewCollectionId === result.collection.id) void refreshSavedPreview(result.collection);
      if (!editingId) {
        loadedEditRef.current = result.collection.id;
        setEditingId(result.collection.id);
        navigate(`/collections?tab=smart&edit=${result.collection.id}`, { replace: true });
      }
    } catch (err) {
      setError(errorText(err));
      // It can leave a pending entry, or have saved the part that Plex confirmed.
      void queryClient.invalidateQueries({ queryKey: ["smart-collections"] });
      void queryClient.invalidateQueries({ queryKey: ["collections"] });
      if (editingId) void queryClient.invalidateQueries({ queryKey: ["collection", editingId] });
    } finally {
      setSaving(false);
    }
  };

  const stopManaging = async (collection: Collection) => {
    const ok = await dialogs.confirm({
      title: `Stop managing ${collection.title}?`,
      body: "The smart collection stays intact in Plex.",
      confirm: "Stop managing",
    });
    if (!ok) return;
    try {
      await unwrap(
        api.DELETE("/api/collections/smart/{collection_id}", {
          params: { path: { collection_id: collection.id } },
        }),
      );
      toast.show("Stopped managing; collection kept in Plex", { kind: "success", timeout: 3500 });
      void queryClient.invalidateQueries({ queryKey: ["smart-collections"] });
      void queryClient.invalidateQueries({ queryKey: ["collections"] });
      void queryClient.invalidateQueries({ queryKey: ["collections-other"] });
      if (editingId === collection.id) resetEditor();
      if (previewCollectionId === collection.id) {
        setPreview(null);
        setPreviewLabel(null);
        setPreviewCollectionId(null);
      }
    } catch (err) {
      toast.show(errorText(err), { kind: "error" });
    }
  };

  const libraryOptions = opts.libraries.map((lib) => ({ value: lib.key, label: lib.title }));
  const sortOptions = opts.sorts;
  const smartSupported = opts.smart_supported !== false;
  const viewerSupported = opts.viewer_supported !== false;
  const activePreviewCollection = previewCollectionId
    ? savedCollections.find((row) => row.id === previewCollectionId) ?? null
    : null;

  return (
    <div className="space-y-6" data-testid="smart-rule-preview">
      {opts.error && <Notice tone="red">{opts.error}</Notice>}
      {!smartSupported && opts.support_note && (
        <Notice tone="yellow">{opts.support_note}</Notice>
      )}

      {savedCollections.length > 0 && (
        <div className="space-y-3" data-testid="saved-smart-collections">
          <h2 className="text-sm font-semibold tracking-wide text-gray-300 uppercase">Saved smart collections</h2>
          <Card className="divide-y divide-gray-700">
            {savedCollections.map((item) => (
              <div
                key={item.id}
                className="flex flex-col gap-3 px-4 py-3 sm:flex-row sm:items-center sm:justify-between"
                data-saved-smart={item.title}
              >
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <Link
                      to={`/collections/${item.id}`}
                      className="font-semibold text-indigo-300 hover:text-indigo-200 hover:underline"
                    >
                      {item.title}
                    </Link>
                    <Badge tone={item.plex_key ? "indigo" : "yellow"}>{item.plex_key ? "Smart" : "Pending"}</Badge>
                    {item.plex_key && item.play_state === "viewer" && <Badge tone="blue">{PLAY_STATES.viewer.label}</Badge>}
                    <span className="text-xs text-gray-400">{item.library}</span>
                  </div>
                  {item.smart_summary && (
                    <p className="mt-0.5 truncate text-xs text-gray-400">{item.smart_summary}</p>
                  )}
                  {item.error && <p className="mt-0.5 text-xs text-red-400">{item.error}</p>}
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={busy}
                    onClick={() => void refreshSavedPreview(item, 1)}
                    icon={<ArrowPathIcon className="h-4 w-4" />}
                    data-action="smart-saved-refresh"
                  >
                    Refresh
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => {
                      loadedEditRef.current = null;
                      setEditingId(item.id);
                      navigate(`/collections?tab=smart&edit=${item.id}`, { replace: true });
                    }}
                    icon={<PencilSquareIcon className="h-4 w-4" />}
                    data-action="smart-saved-edit"
                  >
                    Edit
                  </Button>
                  <ButtonLink size="sm" to={`/collections/${item.id}`}>
                    Open
                  </ButtonLink>
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => void stopManaging(item)}
                    data-action="smart-stop-managing"
                  >
                    Stop managing
                  </Button>
                </div>
              </div>
            ))}
          </Card>
        </div>
      )}

      <Card className="p-4 sm:p-6">
        {editingItem && (
          <div className="mb-4 flex flex-wrap items-center justify-between gap-2 rounded-md border border-indigo-500/40 bg-indigo-500/10 px-3 py-2 text-sm text-indigo-100">
            <span>
              Editing <strong>{editingItem.title}</strong> ({editingItem.library})
            </span>
            <Button size="sm" variant="ghost" onClick={resetEditor} data-action="smart-cancel-edit">
              Cancel edit
            </Button>
          </div>
        )}

        <div className="flex flex-col gap-4 md:flex-row md:items-end md:justify-between">
          <div className="flex flex-wrap items-end gap-3">
            <div className="flex min-w-0 flex-col">
              <label htmlFor="smart-title" className="mb-1 text-xs font-semibold text-gray-400">
                Collection name
              </label>
              <input
                id="smart-title"
                type="text"
                maxLength={120}
                value={title}
                onChange={(event) => {
                  setTitle(event.target.value);
                  setError(null);
                  setSaveNotice(null);
                }}
                placeholder="e.g. Recent Unwatched Thrillers"
                className="w-60 max-w-full rounded-md border border-gray-600 bg-gray-800 px-3 py-2 text-sm text-gray-100 focus:border-indigo-500 focus:ring-1 focus:ring-indigo-500 focus:outline-none"
              />
            </div>
            <div className="flex flex-col">
              <label htmlFor="smart-library" className="mb-1 text-xs font-semibold text-gray-400">
                Plex movie library
              </label>
              <select
                id="smart-library"
                value={selectedLibrary}
                disabled={editingId !== null}
                onChange={(event) => {
                  invalidatePreview();
                  setLibrary(event.target.value);
                }}
                className="field-input disabled:cursor-not-allowed disabled:opacity-60"
              >
                {libraryOptions.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>
            <SelectField
              label="Sort order"
              id="smart-sort"
              value={sort}
              onChange={(value) => {
                invalidatePreview();
                setSort(value as SortKey);
              }}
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
                onChange={(event) => {
                  invalidatePreview();
                  setLimitText(event.target.value);
                }}
                placeholder="No cap"
                className="w-28 rounded-md border border-gray-600 bg-gray-800 px-3 py-2 text-sm text-gray-100 focus:border-indigo-500 focus:ring-1 focus:ring-indigo-500 focus:outline-none"
              />
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Badge tone="indigo">{editingId ? "Editing smart collection" : "Plex smart collection"}</Badge>
            {(opts.server || opts.account) && (
              <span className="text-xs text-gray-400">
                {opts.server ?? "Plex"}
                {opts.account ? ` · ${opts.account}` : ""}
              </span>
            )}
          </div>
        </div>

        <div className="mt-4 flex flex-col gap-1" data-testid="smart-play-state">
          <p className="text-xs font-semibold text-gray-400">{PLAY_STATE_LABEL}</p>
          <Segmented
            label={PLAY_STATE_LABEL}
            value={playState}
            onChange={(value) => {
              setPlayState(value as PlayState);
              setError(null);
              setSaveNotice(null);
            }}
            options={[
              { value: "server", label: PLAY_STATES.server.label },
              { value: "viewer", label: PLAY_STATES.viewer.label, disabled: !viewerSupported },
            ]}
          />
          <p className="text-xs text-gray-400">
            {PLAY_STATES[playState].hint}
            {!conditions.some((cond) => cond.field === "unplayed") && " No effect without a Watch status rule."}
          </p>
          {!viewerSupported && opts.viewer_note && <p className="text-xs text-yellow-200">{opts.viewer_note}</p>}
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
                  updateCondition(index, defaultCondition(event.target.value as Field, preferredGenreValue(genres)))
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
                  {genres.length > 0 ? (() => {
                    const currentGenre = typeof cond.value === "string" ? cond.value : "";
                    const hasCurrentGenre = genres.some((g) => g.value === currentGenre);
                    const selectGenres =
                      currentGenre && !hasCurrentGenre
                        ? [{ value: currentGenre, label: currentGenre }, ...genres]
                        : genres;
                    return (
                      <select
                        aria-label={`Rule ${index + 1} genre`}
                        value={currentGenre || preferredGenreValue(genres)}
                        onChange={(event) => updateCondition(index, { ...cond, value: event.target.value })}
                        className="min-w-0 flex-1 rounded-md border border-gray-600 bg-gray-800 px-3 py-2 text-sm text-gray-100 focus:border-indigo-500 focus:outline-none"
                      >
                        {selectGenres.map((genre) => (
                          <option key={genre.value} value={genre.value}>
                            {genre.label}
                          </option>
                        ))}
                      </select>
                    );
                  })() : (
                    <input
                      type="text"
                      aria-label={`Rule ${index + 1} genre`}
                      value={typeof cond.value === "string" ? cond.value : ""}
                      onChange={(event) => updateCondition(index, { ...cond, value: event.target.value })}
                      placeholder="Genre (e.g. Thriller)"
                      className="min-w-0 flex-1 rounded-md border border-gray-600 bg-gray-800 px-3 py-2 text-sm text-gray-100 focus:border-indigo-500 focus:outline-none"
                    />
                  )}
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
          <div className="flex flex-wrap items-center gap-2">
            <Button
              disabled={busy || !selectedLibrary}
              onClick={() => void runPreview(1)}
              data-action="smart-preview"
            >
              {busy && !previewCollectionId ? "Previewing…" : "Preview"}
            </Button>
            <Button
              variant="primary"
              disabled={saving || !selectedLibrary || !smartSupported}
              onClick={() => void saveCollection()}
              data-action="smart-save"
            >
              {saving
                ? "Saving…"
                : editingId
                  ? "Save changes"
                  : "Save smart collection"}
            </Button>
          </div>
        </div>
      </Card>

      {error && <Notice tone="red">{error}</Notice>}

      {saveNotice && (
        <Notice tone="indigo">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span>{saveNotice.text}</span>
            <Link
              to={`/collections/${saveNotice.id}`}
              className="font-semibold underline hover:no-underline"
              data-action="smart-open-saved"
            >
              Open collection settings
            </Link>
          </div>
        </Notice>
      )}

      {preview && (
        <div className="space-y-4" data-testid="smart-preview-results">
          <div className="flex flex-wrap items-center gap-2 text-sm text-gray-300">
            {previewLabel && (
              <Badge tone="indigo">Live: {previewLabel}</Badge>
            )}
            <span className="font-semibold text-gray-100">{plural(preview.total, "match", "matches")}</span>
            {preview.limit !== null && preview.total > preview.capped_total && (
              <Badge tone="yellow">Capped to {preview.capped_total}</Badge>
            )}
            {preview.rolling_dates && <Badge tone="blue">Rolling dates</Badge>}
            <PreviewAccount preview={preview} />
          </div>
          {!busy && <PlayStateNotice preview={preview} collection={activePreviewCollection} />}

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

          {submitted?.rule.sort === "random" && preview.capped_total > preview.items.length && (
            <p className="text-xs text-gray-400">
              Random sort shows one sample page — click Preview again to reshuffle.
            </p>
          )}

          {preview.pages > 1 && (submitted || activePreviewCollection) && (
            <div className="flex items-center justify-between gap-3">
              <Button
                size="sm"
                disabled={busy || preview.page <= 1}
                onClick={() =>
                  activePreviewCollection
                    ? void refreshSavedPreview(activePreviewCollection, preview.page - 1)
                    : submitted && void runPreview(preview.page - 1, submitted)
                }
                data-action="smart-prev"
              >
                Previous
              </Button>
              <span className="text-sm text-gray-400">
                Page {preview.page} of {preview.pages}
              </span>
              <Button
                size="sm"
                disabled={busy || preview.page >= preview.pages}
                onClick={() =>
                  activePreviewCollection
                    ? void refreshSavedPreview(activePreviewCollection, preview.page + 1)
                    : submitted && void runPreview(preview.page + 1, submitted)
                }
                data-action="smart-next"
              >
                Next
              </Button>
            </div>
          )}
        </div>
      )}

      <Notice tone="indigo">
        <p className="font-semibold">Not supported yet</p>
        <ul className="mt-1 list-disc space-y-0.5 pl-5 text-xs text-indigo-100/90">
          {opts.unsupported.map((item) => (
            <li key={item}>{item}</li>
          ))}
        </ul>
      </Notice>
    </div>
  );
}
