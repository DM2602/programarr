import { ArrowPathIcon, ArrowTopRightOnSquareIcon, PhotoIcon } from "@heroicons/react/24/outline";
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useMemo, useState } from "react";
import { Link, useParams } from "react-router";
import { api, errorText, unwrap, type Schemas } from "../../api/client";
import { useRunJob } from "../../api/jobs";
import { useFranchise, useFranchiseBackgrounds, useFranchiseLayout } from "../../api/queries";
import { Button } from "../../components/Button";
import { Tabs } from "../../components/Controls";
import { Drawer, useDrawer } from "../../components/Drawer";
import { useToast } from "../../components/Toasts";
import { Card, Empty, Loading, Notice, PageHeader, Spinner } from "../../components/ui";
import { plural, safeHttpUrl, timeAgo } from "../../lib/format";
import { useDebounced } from "../../lib/useDebounced";
import { useLeaveGuard } from "../../lib/useLeaveGuard";
import { useTitle } from "../../lib/useTitle";
import { FranchiseMoviesSection } from "../posters/FranchiseMovies";
import { ChosenFooter, FileTab, ImageChoice, LinkTab, type Chosen } from "../posters/Picker";
import { FranchiseBadge } from "./Franchises";

type Detail = Schemas["FranchiseDetail"];
type Backgrounds = Schemas["FranchiseBackgrounds"];
type Image = Schemas["ImageView"];
type Tab = "tmdb" | "link" | "file";

const TABS: { key: Tab; label: string }[] = [
  { key: "tmdb", label: "TMDB" },
  { key: "link", label: "Link" },
  { key: "file", label: "File" },
];

const PLACEHOLDER = "/img/plex";

function findImage(data: Backgrounds | undefined, token: string | null | undefined): Image | null {
  if (!data || !token) return null;
  for (const group of data.groups) {
    const found = group.images.find((image) => image.token === token);
    if (found) return found;
  }
  return null;
}

/** The newest poster once it has loaded; the one before stays until then. */
function LivePoster({ src }: { src: string }) {
  const [shown, setShown] = useState(src);
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    if (src === shown) return;
    let current = true;
    setLoading(true);
    const image = new window.Image();
    image.onload = image.onerror = () => {
      if (!current) return;
      setShown(src);
      setLoading(false);
    };
    image.src = src;
    return () => {
      current = false;
    };
  }, [src, shown]);
  return (
    <div className="relative aspect-[2/3] overflow-hidden rounded-xl bg-gray-800 shadow-poster ring-1 ring-gray-700">
      <img src={shown} alt="Poster preview" className="franchise-preview h-full w-full object-cover" data-src={shown} />
      {loading && (
        <span className="absolute top-3 right-3 rounded-full bg-gray-900/85 p-1.5 text-gray-200" role="status" aria-label="Drawing">
          <Spinner className="h-4 w-4" />
        </span>
      )}
    </div>
  );
}

function TmdbBackgrounds({ franchiseId, chosen, onChoose }: { franchiseId: number; chosen: Chosen | null; onChoose: (choice: Chosen) => void }) {
  const { data, isPending, error } = useFranchiseBackgrounds(franchiseId);
  if (isPending) return <Loading text="Loading TMDB…" />;
  if (error || !data) return <Notice tone="red">{error?.message ?? "Cannot load TMDB"}</Notice>;
  if (data.error) return <Notice tone="red">{data.error}</Notice>;
  if (!data.groups.length) return <Empty title="No textless posters" />;
  return (
    <div className="space-y-6">
      {data.groups.map((group) => {
        const heading = `${group.title}${group.year ? ` (${group.year})` : ""}`;
        return (
          <section key={group.key} data-group={group.key} aria-label={heading}>
            <h3 className="mb-2 text-sm font-semibold text-gray-300">{heading}</h3>
            <div className="flex flex-wrap gap-3">
              {group.images.map((image) => {
                const proposed = image.token === data.proposal;
                const size = image.width && image.height ? `${image.width} × ${image.height}` : "";
                return (
                  <ImageChoice
                    key={image.token}
                    image={image}
                    caption={proposed ? "Proposed" : size}
                    context={`${heading}${size ? `, ${size}` : ""}`}
                    chosen={chosen}
                    onChoose={onChoose}
                    match={proposed}
                  />
                );
              })}
            </div>
          </section>
        );
      })}
    </div>
  );
}

function BackgroundDrawer({ franchise, onUse, onClose }: { franchise: Detail; onUse: (choice: Chosen) => void; onClose: () => void }) {
  const drawer = useDrawer(onClose);
  const [tab, setTab] = useState<Tab>("tmdb");
  const [chosen, setChosen] = useState<Chosen | null>(null);
  const body = {
    tmdb: <TmdbBackgrounds franchiseId={franchise.id} chosen={chosen} onChoose={setChosen} />,
    link: <LinkTab kind="collection" chosen={chosen} onChoose={setChosen} />,
    file: <FileTab kind="collection" chosen={chosen} onChoose={setChosen} />,
  }[tab];
  const use = () => {
    if (!chosen) return;
    onUse(chosen);
    drawer.close();
  };
  return (
    <Drawer
      drawer={drawer}
      className="picker"
      heading={franchise.title}
      subtitle="Background"
      header={
        <div role="tablist">
          <Tabs label="Image sources" items={TABS.map((item) => ({ key: item.key, label: item.label, active: tab === item.key, onClick: () => setTab(item.key) }))} />
        </div>
      }
      footer={<ChosenFooter chosen={chosen} label="Use" onApply={use} />}
    >
      {body}
    </Drawer>
  );
}

function Editor({ franchise }: { franchise: Detail }) {
  const initialTitle = franchise.poster_title ?? franchise.auto_title;
  const initialSize = franchise.poster_size ?? null;
  const [title, setTitle] = useState(initialTitle);
  const [size, setSize] = useState<number | null>(initialSize);
  const [chosen, setChosen] = useState<Chosen | null>(null);
  const [proposed, setProposed] = useState(false);
  const [picking, setPicking] = useState(false);
  const backgrounds = useFranchiseBackgrounds(franchise.id);
  const run = useRunJob();
  const toast = useToast();
  const queryClient = useQueryClient();
  const titleId = useId();
  const sizeId = useId();

  const typedTitle = useDebounced(title, 350);
  const typedSize = useDebounced(size, 200);
  const layout = useFranchiseLayout(franchise.id, typedTitle, typedSize);
  const fitted = layout.data ?? franchise.layout;
  const shownSize = size ?? fitted.size;

  const proposal = useMemo(() => findImage(backgrounds.data, backgrounds.data?.proposal), [backgrounds.data]);
  const background = chosen?.image ?? (proposed ? proposal : null);
  const changed = title !== initialTitle || size !== initialSize || !!chosen || proposed;
  const [applying, setApplying] = useState(false);
  useLeaveGuard(changed && !applying, "Leave without applying?");
  const atDefaults = title === franchise.auto_title && size === null && !chosen && (franchise.background_auto || proposed);

  const query = new URLSearchParams({ title: typedTitle });
  if (typedSize) query.set("size", String(typedSize));
  if (background) query.set("bg", background.token);
  const preview = changed || !franchise.poster ? `/img/franchise/${franchise.id}/preview?${query}` : franchise.poster;

  const reset = () => {
    setTitle(franchise.auto_title);
    setSize(null);
    setChosen(null);
    setProposed(!franchise.background_auto);
  };

  const apply = async () => {
    setApplying(true);
    try {
      await run(
        () =>
          unwrap(
            api.POST("/api/franchises/{franchise_id}/apply", {
              params: { path: { franchise_id: franchise.id } },
              body: { title: title.trim() ? title : null, size, background: chosen?.image.token ?? null, proposal: proposed && !chosen },
            }),
          ),
        "Setting poster…",
      );
    } finally {
      setApplying(false);
    }
  };

  const keep = async () => {
    try {
      const updated = await unwrap(api.POST("/api/franchises/{franchise_id}/keep", { params: { path: { franchise_id: franchise.id } } }));
      queryClient.setQueryData(["franchise", franchise.id], updated);
      void queryClient.invalidateQueries({ queryKey: ["franchises"] });
      toast.show("Plex poster kept", { kind: "success", timeout: 3000 });
    } catch (error) {
      toast.show(errorText(error), { kind: "error" });
    }
  };

  const backgroundThumb = chosen?.image.thumb ?? (proposed && proposal ? proposal.thumb : franchise.background ?? PLACEHOLDER);
  const backgroundLabel = chosen ? chosen.context : proposed && proposal ? proposal.label : (franchise.background_label ?? "No background yet");
  const backgroundNote = chosen ? "Chosen" : proposed ? "TMDB, proposed" : franchise.background_source ? `${franchise.background_source}${franchise.background_auto ? ", proposed" : ""}` : "";
  const tmdbLink = safeHttpUrl(franchise.tmdb_url);

  return (
    <>
      <PageHeader
        title={franchise.title}
        subtitle={
          <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <FranchiseBadge state={franchise.state} error={franchise.error} />
            <Link to="/collections?tab=franchises" className="text-indigo-300 hover:underline">
              Franchises
            </Link>
            <span>
              {franchise.library}, {plural(franchise.count, "movie", "movies")}
            </span>
            {tmdbLink && (
              <a href={tmdbLink} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-indigo-300 hover:underline">
                TMDB
                <ArrowTopRightOnSquareIcon className="h-3.5 w-3.5" aria-hidden="true" />
              </a>
            )}
          </span>
        }
        actions={
          <>
            {franchise.state !== "plex" && (
              <Button variant="ghost" onClick={() => void keep()} data-action="keep-plex-poster">
                Keep Plex poster
              </Button>
            )}
            <Button variant="primary" disabled={!franchise.in_plex || (!changed && franchise.state === "applied")} onClick={() => void apply()} data-action="apply-franchise">
              Apply
            </Button>
          </>
        }
      />
      {(franchise.error || !franchise.in_plex) && (
        <div className="mb-4">
          <Notice tone={franchise.error ? "red" : "yellow"}>{franchise.error ?? "Not in Plex"}</Notice>
        </div>
      )}
      <div className="grid gap-8 md:grid-cols-[minmax(0,22rem)_minmax(0,1fr)]">
        <div className="mx-auto w-full max-w-xs md:max-w-none">
          <LivePoster src={preview} />
          <div className="mt-3 flex items-center gap-3 text-sm text-gray-400" data-testid="in-plex">
            <img src={franchise.plex_image} alt="" className="aspect-[2/3] w-10 shrink-0 rounded object-cover ring-1 ring-gray-700" />
            <span>
              In Plex
              {franchise.state === "applied" && franchise.applied_at ? `, set ${timeAgo(franchise.applied_at)}` : ""}
            </span>
          </div>
        </div>
        <div className="min-w-0 max-w-xl space-y-4">
          <Card className="p-4">
            <label htmlFor={titleId} className="text-sm font-semibold text-gray-300">
              Name
            </label>
            <textarea
              id={titleId}
              rows={3}
              spellCheck={false}
              className="field-input mt-2 resize-none font-semibold tracking-wide uppercase"
              value={title}
              placeholder={franchise.auto_title}
              onChange={(event) => setTitle(event.target.value)}
              data-field="franchise-title"
            />
            {title !== franchise.auto_title && (
              <button type="button" className="mt-2 text-sm text-indigo-300 hover:underline" onClick={() => setTitle(franchise.auto_title)}>
                Name from Plex
              </button>
            )}
          </Card>
          <Card className="p-4">
            <div className="flex items-center justify-between">
              <label htmlFor={sizeId} className="text-sm font-semibold text-gray-300">
                Size
              </label>
              <span className="text-sm text-gray-200 tabular-nums" data-testid="franchise-size">
                {shownSize} pt
              </span>
            </div>
            <input
              id={sizeId}
              type="range"
              min={franchise.min_size}
              max={franchise.max_size}
              step={1}
              value={shownSize}
              onChange={(event) => setSize(Number(event.target.value))}
              className="mt-3 w-full accent-indigo-500"
            />
            <label className="mt-2 inline-flex cursor-pointer items-center gap-2 text-sm text-gray-300">
              <input
                type="checkbox"
                checked={size === null}
                onChange={(event) => setSize(event.target.checked ? null : shownSize)}
                className="h-4 w-4 rounded border-gray-500 bg-gray-700 accent-indigo-500"
                data-field="franchise-fit"
              />
              Fit automatically
            </label>
            {fitted.overflow && <p className="mt-2 text-sm text-red-300">Too wide for the poster</p>}
          </Card>
          <Card className="p-4">
            <h2 className="text-sm font-semibold text-gray-300">Background</h2>
            <div className="mt-3 flex items-center gap-4">
              <img src={backgroundThumb} alt="" className="aspect-[2/3] w-16 shrink-0 rounded object-cover ring-1 ring-gray-700" />
              <div className="min-w-0 flex-1">
                <p className="truncate text-sm text-gray-100" title={backgroundLabel}>
                  {backgroundLabel}
                </p>
                {backgroundNote && <p className="text-xs text-gray-400">{backgroundNote}</p>}
              </div>
              <Button size="sm" icon={<PhotoIcon className="h-4 w-4" />} onClick={() => setPicking(true)} data-action="change-background">
                Change
              </Button>
            </div>
          </Card>
          <Button variant="ghost" icon={<ArrowPathIcon className="h-4 w-4" />} disabled={atDefaults} onClick={reset} data-action="reset-franchise">
            Reset
          </Button>
        </div>
      </div>
      {picking && (
        <BackgroundDrawer
          franchise={franchise}
          onUse={(choice) => {
            setChosen(choice);
            setProposed(false);
          }}
          onClose={() => setPicking(false)}
        />
      )}
    </>
  );
}

export function FranchisePage() {
  const { id = "" } = useParams();
  const franchiseId = Number(id);
  const { data, isPending, error } = useFranchise(franchiseId);
  useTitle(data?.title ?? "Franchise");
  if (isPending) return <Loading />;
  if (error || !data) return <Notice tone="red">{error?.message ?? "Franchise not found"}</Notice>;
  // A new poster or state starts the editor afresh; other refreshes keep what is being edited.
  return (
    <>
      <Editor key={`${data.id}:${data.poster ?? ""}:${data.state}`} franchise={data} />
      <FranchiseMoviesSection franchiseId={data.id} />
    </>
  );
}
