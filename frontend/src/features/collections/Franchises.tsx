import { useMemo, useState } from "react";
import { Link } from "react-router";
import { api, unwrap, type Schemas } from "../../api/client";
import { useRunJob } from "../../api/jobs";
import { useFranchises } from "../../api/queries";
import { Button, ButtonLink } from "../../components/Button";
import { SelectField } from "../../components/Controls";
import { useDialogs } from "../../components/Dialogs";
import { Badge, Empty, Loading, Notice } from "../../components/ui";
import { plural } from "../../lib/format";

export type Franchise = Schemas["FranchiseBrief"];
export type FranchiseState = Franchise["state"];

/** Applied posters need no badge; the others say why Plex shows something else. */
export function FranchiseBadge({ state, error }: { state: FranchiseState; error?: string | null }) {
  if (state === "review") return <Badge tone="yellow">Review</Badge>;
  if (state === "plex") return <Badge tone="dark">Plex poster</Badge>;
  if (state === "failed") {
    return (
      <Badge tone="red" title={error ?? undefined}>
        Failed
      </Badge>
    );
  }
  return null;
}

function FranchiseCard({ row, showLibrary }: { row: Franchise; showLibrary: boolean }) {
  return (
    <Link to={`/collections/franchises/${row.id}`} className="franchise-card group block" data-franchise={row.title} data-state={row.state}>
      <div className="relative aspect-[2/3] overflow-hidden rounded-xl bg-gray-800 shadow-poster ring-1 ring-gray-700 transition duration-300 group-hover:scale-[1.03] group-hover:ring-gray-500 group-focus-visible:ring-indigo-400">
        <img src={row.image} alt="" loading="lazy" width={200} height={300} className="h-full w-full object-cover" />
        <div className="absolute inset-x-0 top-0 flex justify-end p-2">
          <FranchiseBadge state={row.state} error={row.error} />
        </div>
      </div>
      <p className="mt-2 truncate text-sm font-semibold text-gray-100" title={row.title}>
        {row.title}
      </p>
      <p className="truncate text-xs text-gray-400">
        {plural(row.count, "movie", "movies")}
        {showLibrary ? `, ${row.library}` : ""}
      </p>
      {row.designer && (
        <p className="truncate text-xs text-gray-500" title={`Set for the movies: ${row.designer}, ${row.source_label}`} data-testid="movie-set">
          Set by {row.designer}
        </p>
      )}
    </Link>
  );
}

/** Button for the page header: every franchise waiting for Apply goes to Plex. */
export function ApplyAllFranchises({ count }: { count: number }) {
  const run = useRunJob();
  const dialogs = useDialogs();
  const apply = async () => {
    const ok = await dialogs.confirm({ title: `Set ${plural(count, "poster", "posters")} in Plex?`, confirm: "Apply" });
    if (!ok) return;
    await run(() => unwrap(api.POST("/api/franchises/apply")), "Setting posters…");
  };
  return (
    <Button variant="primary" onClick={() => void apply()} data-action="apply-franchises">
      Apply {count}
    </Button>
  );
}

/** Plex' franchises with the posters drawn here. */
export function FranchiseGrid() {
  const { data, isPending, error } = useFranchises();
  const [library, setLibrary] = useState("");
  const [query, setQuery] = useState("");
  const all = useMemo(() => data?.franchises ?? [], [data]);
  const libraries = useMemo(() => {
    const seen = new Map<string, string>();
    for (const row of all) seen.set(row.library_key, row.library);
    return [...seen.entries()].map(([value, label]) => ({ value, label }));
  }, [all]);
  const rows = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return all.filter((row) => (!library || row.library_key === library) && (!needle || row.title.toLowerCase().includes(needle)));
  }, [all, library, query]);

  if (isPending) return <Loading text="Reading Plex…" />;
  if (error || !data) return <Notice tone="red">{error?.message ?? "Cannot load the franchises"}</Notice>;
  if (!data.enabled) {
    return (
      <Empty title="Franchise posters are off" action={<ButtonLink to="/settings/services">Settings</ButtonLink>}>
        Settings › Services › Collections
      </Empty>
    );
  }
  return (
    <>
      {data.error && (
        <div className="mb-4">
          <Notice tone="red">{data.error}</Notice>
        </div>
      )}
      {!all.length ? (
        <Empty title="No franchises">Plex makes them in movie libraries with Minimum automatic collection size set (Advanced).</Empty>
      ) : (
        <>
          <div className="mb-4 flex flex-col gap-3 md:flex-row md:items-end md:justify-between">
            <div className="flex flex-wrap items-end gap-3">
              {libraries.length > 1 && (
                <SelectField label="Plex library" id="franchise-library" value={library} onChange={setLibrary} options={[{ value: "", label: "All libraries" }, ...libraries]} />
              )}
              {data.preparing && <Loading text="Preparing posters…" />}
            </div>
            <input className="field-input md:w-64" type="search" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Title" aria-label="Filter by title" />
          </div>
          {rows.length ? (
            <div className="grid grid-cols-[repeat(auto-fill,minmax(9.5rem,1fr))] gap-x-4 gap-y-6" data-testid="franchise-grid">
              {rows.map((row) => (
                <FranchiseCard key={row.id} row={row} showLibrary={libraries.length > 1} />
              ))}
            </div>
          ) : (
            <Empty title="No matches" />
          )}
        </>
      )}
    </>
  );
}
