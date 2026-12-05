import { ArrowPathIcon, BoltIcon, InformationCircleIcon, XMarkIcon } from "@heroicons/react/24/outline";
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router";
import { api, errorText, unwrap, type Schemas } from "../../api/client";
import { useRunJob } from "../../api/jobs";
import { useOverlayLibraries, useOverlayView } from "../../api/queries";
import { Button } from "../../components/Button";
import { SaveBar, Segmented, SelectField, Switch } from "../../components/Controls";
import { useDialogs } from "../../components/Dialogs";
import { Popover } from "../../components/Popover";
import { useToast } from "../../components/Toasts";
import { Badge, Card, Empty, Loading, Notice, PageHeader } from "../../components/ui";
import { timeAgo } from "../../lib/format";
import { useLeaveGuard } from "../../lib/useLeaveGuard";
import { useTitle } from "../../lib/useTitle";

type Config = Schemas["OverlayConfig"];
type View = Schemas["OverlayView"];
type Corner = Config["rating"]["corner"];
type Size = Config["rating"]["size"];
type Status = Required<Schemas["StatusOverlay"]>;

const STATUS: Status = { on: false, new: true, finale: true, countdown: true, new_days: 7, countdown_days: 30, language: "en", dates: "full", size: "m" };
const NEW_DAYS: { value: string; label: string }[] = [3, 7, 14, 30].map((days) => ({ value: String(days), label: `${days} days` }));
const COUNTDOWN_DAYS: { value: string; label: string }[] = [14, 30, 60].map((days) => ({ value: String(days), label: `${days} days` }));
const LANGUAGES = [
  { value: "en", label: "English" },
  { value: "de", label: "Deutsch" },
];
const DATES: Record<Status["language"], { value: Status["dates"]; label: string }[]> = {
  en: [
    { value: "full", label: "December 9" },
    { value: "short", label: "Dec 9" },
    { value: "numeric", label: "12/9" },
  ],
  de: [
    { value: "full", label: "9. Dezember" },
    { value: "short", label: "9. Dez." },
    { value: "numeric", label: "9.12." },
  ],
};

const CORNERS: { value: Corner; label: string; className: string }[] = [
  { value: "tl", label: "Top left", className: "top-1.5 left-1.5" },
  { value: "tr", label: "Top right", className: "top-1.5 right-1.5" },
  { value: "bl", label: "Bottom left", className: "bottom-1.5 left-1.5" },
  { value: "br", label: "Bottom right", className: "right-1.5 bottom-1.5" },
];
const SIZES: { value: Size; label: string }[] = [
  { value: "s", label: "Small" },
  { value: "m", label: "Medium" },
  { value: "l", label: "Large" },
];
const VIDEO: Record<string, string> = { "4k": "4K", hdr: "HDR", dovi: "Dolby Vision" };

/** The four corners of a poster as buttons. */
function CornerPicker({ label, value, onChange }: { label: string; value: Corner; onChange: (value: Corner) => void }) {
  return (
    <div className="flex flex-col">
      <span className="mb-1 text-xs font-semibold text-gray-400">{label}</span>
      <div role="group" aria-label={label} className="relative aspect-[2/3] w-16 rounded-md bg-gray-900 ring-1 ring-gray-600">
        {CORNERS.map((corner) => {
          const active = corner.value === value;
          return (
            <button
              key={corner.value}
              type="button"
              aria-pressed={active}
              aria-label={corner.label}
              title={corner.label}
              onClick={() => onChange(corner.value)}
              className={`absolute h-4 w-6 rounded-sm transition focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-indigo-400 ${corner.className} ${
                active ? "bg-indigo-500" : "bg-gray-700 hover:bg-gray-500"
              }`}
              data-corner={corner.value}
            />
          );
        })}
      </div>
    </div>
  );
}

function SizePicker({ value, onChange }: { value: Size; onChange: (value: Size) => void }) {
  return (
    <div className="flex flex-col">
      <span className="mb-1 text-xs font-semibold text-gray-400">Size</span>
      <Segmented label="Size" value={value} onChange={(next) => onChange(next as Size)} options={SIZES} />
    </div>
  );
}

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex flex-col">
      <span className="mb-1 text-xs font-semibold text-gray-400">{label}</span>
      {children}
    </div>
  );
}

function StatusOptions({ view, status, onChange }: { view: View; status: Status; onChange: (status: Status) => void }) {
  const shows = view.type === "show";
  const set = (change: Partial<Status>) => onChange({ ...status, ...change });
  return (
    <>
      <div className="w-full" data-status-states>
        {shows ? (
          <>
            <Switch label="New episode, season or show" checked={status.new} onChange={(value) => set({ new: value })} />
            <Switch label="Season or series finale" checked={status.finale} onChange={(value) => set({ finale: value })} />
            <Switch label="Next episode or season" checked={status.countdown} onChange={(value) => set({ countdown: value })} />
          </>
        ) : (
          <Switch label="New release" checked={status.new} onChange={(value) => set({ new: value })} />
        )}
      </div>
      <Field label="New for">
        <Segmented label="New for" value={String(status.new_days)} onChange={(value) => set({ new_days: Number(value) as Status["new_days"] })} options={NEW_DAYS} />
      </Field>
      {shows && (
        <Field label="Countdown from">
          <Segmented
            label="Countdown from"
            value={String(status.countdown_days)}
            onChange={(value) => set({ countdown_days: Number(value) as Status["countdown_days"] })}
            options={COUNTDOWN_DAYS}
          />
        </Field>
      )}
      <Field label="Language">
        <Segmented label="Language" value={status.language} onChange={(value) => set({ language: value as Status["language"] })} options={LANGUAGES} />
      </Field>
      {shows && (
        <Field label="Dates">
          <Segmented label="Dates" value={status.dates} onChange={(value) => set({ dates: value as Status["dates"] })} options={DATES[status.language]} />
        </Field>
      )}
      <SizePicker value={status.size} onChange={(size) => set({ size })} />
      {!view.arr && (
        <div className="w-full">
          <Notice>
            Needs {shows ? "Sonarr" : "Radarr"}:{" "}
            <Link to="/settings/services" className="text-indigo-300 hover:underline">
              Settings › Services
            </Link>
          </Notice>
        </div>
      )}
      {view.arr && view.arr_error && (
        <div className="w-full">
          <Notice tone="red">{view.arr_error}</Notice>
        </div>
      )}
    </>
  );
}

function OptionCard({ title, on, onToggle, children, id }: { title: string; on: boolean; onToggle: (value: boolean) => void; children: ReactNode; id: string }) {
  return (
    <Card className="p-4">
      <div data-overlay={id}>
        <Switch label={title} checked={on} onChange={onToggle} />
        {on && <div className="mt-3 flex flex-wrap items-end gap-x-6 gap-y-4 border-t border-gray-700 pt-4">{children}</div>}
      </div>
    </Card>
  );
}

function previewUrl(itemKey: string, config: Config, version: string): string {
  const params = new URLSearchParams({ o: JSON.stringify(config), w: "400", v: version });
  return `/img/overlay/${itemKey}?${params}`;
}

function same(a: Config, b: Config): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

function Stat({ label, value, info }: { label: string; value: number; info?: string }) {
  return (
    <div>
      <dt className="flex items-center gap-1 text-xs font-semibold text-gray-400">
        {label}
        {info && (
          <Popover
            label={label}
            title="Info"
            button={
              <>
                <InformationCircleIcon className="h-4 w-4" aria-hidden="true" />
                <span className="sr-only">About {label.toLowerCase()}</span>
              </>
            }
            buttonClass="rounded text-gray-500 transition hover:text-gray-200 focus-visible:text-gray-200 focus-visible:outline-2 focus-visible:outline-indigo-400"
            data={{ "data-info": label }}
            width={288}
            align="start"
            padding="p-3"
          >
            {() => <p className="font-normal text-gray-300">{info}</p>}
          </Popover>
        )}
      </dt>
      <dd className="mt-0.5 text-lg font-semibold text-gray-100 tabular-nums">{value.toLocaleString("en-US")}</dd>
    </div>
  );
}

function StatusCard({
  view,
  busy,
  dirty,
  onRun,
  onLive,
  onRemove,
}: {
  view: View;
  busy: boolean;
  dirty: boolean;
  onRun: () => void;
  onLive: () => void;
  onRemove: () => void;
}) {
  const summary = view.summary;
  const live = view.mode === "live";
  const saveFirst = dirty ? "Save the options first" : undefined;
  return (
    <Card className="p-4">
      <div className="flex flex-wrap items-center gap-3" data-overlay-mode={view.mode}>
        {live ? <Badge tone="green">Live</Badge> : <Badge tone="yellow">Dry run</Badge>}
        <span className="text-sm text-gray-400">
          {live && view.live_at ? `Live since ${timeAgo(view.live_at)}` : "Nothing is written"}
          {view.run_at ? `, last run ${timeAgo(view.run_at)}` : ""}
        </span>
        <div className="ml-auto flex flex-wrap gap-2">
          <Button size="sm" icon={<ArrowPathIcon className="h-4 w-4" />} onClick={onRun} disabled={busy || dirty} title={saveFirst} data-action="run-overlays">
            {live ? "Run now" : "Run dry run"}
          </Button>
          {live ? (
            <Button size="sm" variant="danger" icon={<XMarkIcon className="h-4 w-4" />} onClick={onRemove} disabled={busy} data-action="remove-overlays">
              Remove overlays
            </Button>
          ) : (
            <Button size="sm" variant="primary" icon={<BoltIcon className="h-4 w-4" />} onClick={onLive} disabled={busy || dirty} title={saveFirst} data-action="go-live">
              Go live
            </Button>
          )}
        </div>
      </div>
      {summary && (
        <dl className="mt-4 grid grid-cols-2 gap-4 border-t border-gray-700 pt-4 sm:grid-cols-4" data-overlay-summary>
          <Stat label="Titles" value={summary.titles} />
          <Stat label="With overlays" value={summary.with_overlays} info="Titles with at least one badge or a status band. The others keep their poster." />
          {live ? (
            <Stat label="Posters drawn" value={summary.drawn} info="Poster files in the media folders that carry overlays." />
          ) : (
            <Stat label="Would change" value={summary.pending} info="Poster files that Go live would write." />
          )}
          {live ? (
            <Stat label="Plex posters saved" value={summary.plex_posters} info="Titles without a poster file in the last run. The poster shown in Plex was saved to the folder first, then drawn on." />
          ) : (
            <Stat label="Plex posters to save" value={summary.plex_posters} info="Titles without a poster file in the folder. Go live saves the poster shown in Plex to the folder first, then draws on it." />
          )}
        </dl>
      )}
      {view.error && (
        <div className="mt-4">
          <Notice tone="red">{view.error}</Notice>
        </div>
      )}
    </Card>
  );
}

function Previews({ view, config, dirty, onShuffle }: { view: View; config: Config; dirty: boolean; onShuffle: () => void }) {
  const version = `${view.run_at ?? 0}`;
  // Switched on, but the library has never had these values: they come with the run after saving.
  const waiting = dirty && ((config.rating.on && view.mdblist && !view.loaded.rating) || (config.quality.on && !view.loaded.quality));
  return (
    <section aria-labelledby="overlay-previews">
      <div className="mb-3 flex items-center gap-3">
        <h2 id="overlay-previews" className="text-lg font-semibold text-gray-300">
          Preview
        </h2>
        <Button size="sm" variant="ghost" className="ml-auto" onClick={onShuffle} data-action="shuffle">
          Other titles
        </Button>
      </div>
      {waiting && (
        <div className="mb-3" data-overlay-waiting>
          <Notice>Badges show after saving</Notice>
        </div>
      )}
      {view.samples.length ? (
        <ul className="grid grid-cols-2 gap-4 sm:grid-cols-3 xl:grid-cols-4" data-overlay-previews>
          {view.samples.map((sample) => (
            <li key={sample.item_key} data-item={sample.item_key} data-title={sample.title}>
              <div className="relative aspect-[2/3] overflow-hidden rounded-lg bg-gray-800 shadow-poster ring-1 ring-gray-700">
                <img src={previewUrl(sample.item_key, config, version)} alt={`${sample.title} with overlays`} loading="lazy" className="h-full w-full object-cover" />
              </div>
              <p className="mt-2 flex items-center gap-2 text-sm">
                <Link to={`/item/${sample.item_key}`} className="truncate font-medium text-gray-100 hover:underline">
                  {sample.title}
                </Link>
                {sample.year && <span className="shrink-0 text-gray-400">{sample.year}</span>}
              </p>
              {!sample.has_file && <p className="text-xs text-gray-400">Plex poster</p>}
            </li>
          ))}
        </ul>
      ) : (
        <Empty title="No titles in this library" />
      )}
    </section>
  );
}

function LibraryOverlays({ libraryKey, sources }: { libraryKey: string; sources: Schemas["OverlaySourceOption"][] }) {
  const [seed, setSeed] = useState(0);
  const { data: view, isPending, error } = useOverlayView(libraryKey, seed);
  const [draft, setDraft] = useState<Config | null>(null);
  const [busy, setBusy] = useState(false);
  const dialogs = useDialogs();
  const toast = useToast();
  const queryClient = useQueryClient();
  const runJob = useRunJob();
  const saved = view?.config;
  const config = draft ?? saved;
  const dirty = !!draft && !!saved && !same(draft, saved);
  useLeaveGuard(dirty && !busy, "Leave without saving?", true);

  useEffect(() => {
    if (draft && saved && same(draft, saved)) setDraft(null);
  }, [draft, saved]);

  if (isPending && !view) return <Loading />;
  if (error || !view || !config) return <Notice tone="red">{error?.message ?? "Cannot load the overlays"}</Notice>;

  const edit = (change: (current: Config) => Config) => setDraft(change(config));
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["overlays"] });
  const run = (start: () => Promise<{ job: number }>, label: string) => {
    setBusy(true);
    void runJob(start, label, { onDone: () => setBusy(false) }).finally(() => setBusy(false));
  };
  const path = { params: { path: { library_key: libraryKey } } };
  const save = async () => {
    setBusy(true);
    try {
      const next = await unwrap(api.PUT("/api/overlays/{library_key}", { ...path, body: config }));
      queryClient.setQueryData(["overlays", libraryKey, seed], next);
      setDraft(null);
      void refresh();
      toast.show(next.mode === "live" ? "Saved, drawing the posters again" : "Saved, dry run started", { kind: "success", timeout: 3000 });
    } catch (problem) {
      toast.show(errorText(problem), { kind: "error", timeout: 8000 });
    } finally {
      setBusy(false);
    }
  };
  const goLive = async () => {
    const ok = await dialogs.confirm({
      title: `Go live with ${view.title}?`,
      body: "Overlays are written onto the movie and show posters in the folders. The clean posters are kept and come back with Remove overlays.",
      confirm: "Go live",
    });
    if (ok) run(() => unwrap(api.POST("/api/overlays/{library_key}/live", path)), "Drawing overlays…");
  };
  const remove = async () => {
    const ok = await dialogs.confirm({
      title: "Remove overlays?",
      body: `Every poster of ${view.title} gets its clean original back.`,
      confirm: "Remove",
      danger: true,
    });
    if (ok) run(() => unwrap(api.POST("/api/overlays/{library_key}/remove", path)), "Removing overlays…");
  };
  const working = busy || view.running;
  const status: Status = { ...STATUS, ...config.status };
  const unsupported = view.unsupported.filter((flag) => flag !== "dovi" || config.quality.dovi !== false).map((flag) => VIDEO[flag] ?? flag);

  return (
    <div className="space-y-6">
      <StatusCard
        view={view}
        busy={working}
        dirty={dirty}
        onRun={() => run(() => unwrap(api.POST("/api/overlays/{library_key}/run", path)), view.mode === "live" ? "Drawing overlays…" : "Dry run…")}
        onLive={() => void goLive()}
        onRemove={() => void remove()}
      />
      <div className="grid gap-6 lg:grid-cols-[minmax(0,22rem)_minmax(0,1fr)]">
        <div className="space-y-4">
          <OptionCard id="rating" title="Rating" on={config.rating.on} onToggle={(on) => edit((current) => ({ ...current, rating: { ...current.rating, on } }))}>
            <div className="w-full">
              <SelectField
                id="overlay-source"
                label="Source"
                value={config.rating.source}
                onChange={(source) => edit((current) => ({ ...current, rating: { ...current.rating, source: source as Config["rating"]["source"] } }))}
                options={sources}
              />
            </div>
            <CornerPicker label="Corner" value={config.rating.corner} onChange={(corner) => edit((current) => ({ ...current, rating: { ...current.rating, corner } }))} />
            <SizePicker value={config.rating.size} onChange={(size) => edit((current) => ({ ...current, rating: { ...current.rating, size } }))} />
            {!view.mdblist && (
              <div className="w-full">
                <Notice>
                  Ratings need an MDBList API key:{" "}
                  <Link to="/settings/lists" className="text-indigo-300 hover:underline">
                    Settings › Lists
                  </Link>
                </Notice>
              </div>
            )}
          </OptionCard>
          <OptionCard id="quality" title="4K, HDR and Dolby Vision" on={config.quality.on} onToggle={(on) => edit((current) => ({ ...current, quality: { ...current.quality, on } }))}>
            <div className="w-full" data-overlay-dovi>
              <Switch label="Dolby Vision as DV" checked={config.quality.dovi ?? true} onChange={(dovi) => edit((current) => ({ ...current, quality: { ...current.quality, dovi } }))} />
              {config.quality.dovi === false && <p className="text-xs text-gray-400">Dolby Vision shows as HDR</p>}
            </div>
            <CornerPicker label="Corner" value={config.quality.corner} onChange={(corner) => edit((current) => ({ ...current, quality: { ...current.quality, corner } }))} />
            <SizePicker value={config.quality.size} onChange={(size) => edit((current) => ({ ...current, quality: { ...current.quality, size } }))} />
            {unsupported.length > 0 && (
              <div className="w-full">
                <Notice>Plex cannot filter by {unsupported.join(" or ")}</Notice>
              </div>
            )}
          </OptionCard>
          <OptionCard id="status" title="Status band" on={status.on} onToggle={(on) => edit((current) => ({ ...current, status: { ...status, on } }))}>
            <StatusOptions view={view} status={status} onChange={(next) => edit((current) => ({ ...current, status: next }))} />
          </OptionCard>
        </div>
        <Previews view={view} config={config} dirty={dirty} onShuffle={() => setSeed((current) => current + 1)} />
      </div>
      {dirty && <SaveBar busy={working} onSave={() => void save()} onDiscard={() => setDraft(null)} label="Save" />}
    </div>
  );
}

export function Overlays() {
  useTitle("Overlays");
  const [params, setParams] = useSearchParams();
  const { data, isPending, error } = useOverlayLibraries();
  const list = data?.libraries ?? [];
  const library = list.find((item) => item.key === params.get("library")) ?? list[0];
  return (
    <>
      <PageHeader
        title="Overlays"
        actions={
          list.length > 1 && library ? (
            <Segmented
              label="Library"
              value={library.key}
              onChange={(next) => setParams({ library: next })}
              options={list.map((item) => ({
                value: item.key,
                label: (
                  <span className="flex items-center gap-2">
                    {item.title}
                    {item.mode === "live" && <span className="h-2 w-2 rounded-full bg-green-400" title="Live" aria-label="Live" />}
                  </span>
                ),
              }))}
            />
          ) : undefined
        }
      />
      {isPending ? (
        <Loading />
      ) : error ? (
        <Notice tone="red">{error.message}</Notice>
      ) : !library ? (
        <Empty title="No libraries selected">
          <Link to="/settings/plex" className="text-indigo-300 hover:underline">
            Settings › Plex
          </Link>
        </Empty>
      ) : (
        <LibraryOverlays key={library.key} libraryKey={library.key} sources={data?.sources ?? []} />
      )}
    </>
  );
}

