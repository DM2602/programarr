import { ArrowTopRightOnSquareIcon } from "@heroicons/react/24/outline";
import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, errorText, unwrap, type Schemas } from "../../api/client";
import { useRunJob } from "../../api/jobs";
import { useFranchiseSets } from "../../api/queries";
import { Button, ExternalButton } from "../../components/Button";
import { Drawer, useDrawer } from "../../components/Drawer";
import { useToast } from "../../components/Toasts";
import { Badge, Empty, Loading, Notice } from "../../components/ui";
import { ZoomImage } from "../../components/ZoomImage";
import { plural } from "../../lib/format";

type Franchise = Schemas["FranchiseMovies"];
type Movie = Schemas["FranchiseMovie"];
type SetView = Schemas["SetView"];

/** The movies by TMDB ID, the copy in the library first. */
function byId(franchise: Franchise): Map<number, Movie> {
  const movies = new Map<number, Movie>();
  for (const movie of franchise.movies) if (!movies.get(movie.tmdb_id)?.item_key) movies.set(movie.tmdb_id, movie);
  return movies;
}

function SetBlock({ franchise, set, onApply, onLoaded }: { franchise: Franchise; set: SetView; onApply: (set: SetView) => void; onLoaded: (set: SetView) => void }) {
  const toast = useToast();
  const [loading, setLoading] = useState(false);
  const movies = byId(franchise);
  const order = [...movies.keys()];
  const place = (image: Schemas["ImageView"]) => (image.tmdb_id !== null && movies.has(image.tmdb_id) ? order.indexOf(image.tmdb_id) : order.length);
  const images = [...set.images].sort((a, b) => place(a) - place(b));
  const loaded = set.source !== "tpdb" || set.loaded;
  // Counted over the whole series. Only movies in the library can be missing a poster.
  const covered = order.filter((id) => set.images.some((image) => image.tmdb_id === id)).length;

  const load = async () => {
    setLoading(true);
    try {
      const path = { library_key: franchise.library_key, tmdb_id: franchise.tmdb_id };
      const full = await unwrap(api.POST("/api/libraries/{library_key}/franchises/{tmdb_id}/sets/full", { params: { path }, body: { token: set.token } }));
      onLoaded({ ...full, rank: set.rank, bound: set.bound });
    } catch (error) {
      toast.show(errorText(error), { kind: "error" });
    } finally {
      setLoading(false);
    }
  };

  return (
    <section className="set-block border-b border-gray-700 py-5 first:pt-1 last:border-b-0" data-set={set.set_key} data-bound={set.bound || undefined}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 className="font-semibold text-gray-100">{set.designer || "Unknown designer"}</h3>
          <p className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-gray-400">
            <span>{set.source_label}</span>
            <span className="text-gray-300">{set.title}</span>
            {set.bound && <Badge tone="indigo">Linked</Badge>}
            {set.rank !== null && <Badge tone="green">Preferred</Badge>}
            {set.hidden && <Badge tone="red">Hidden at MediUX</Badge>}
          </p>
          <p className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-gray-400" data-testid="coverage">
            {loaded ? (
              <Badge tone={set.missing.length ? "gray" : "green"}>
                {covered} of {plural(order.length, "movie", "movies")}
              </Badge>
            ) : (
              <Badge tone="gray">Movies not loaded</Badge>
            )}
            {loaded && set.missing.length > 0 && <span>Missing: {set.missing.map((id) => movies.get(id)?.title ?? id).join(", ")}</span>}
          </p>
        </div>
        <div className="flex flex-wrap gap-1.5">
          <Button size="sm" variant="primary" onClick={() => onApply(set)} data-action="apply-set">
            Apply set
          </Button>
          {!loaded && (
            <Button size="sm" onClick={load} disabled={loading}>
              {loading ? "Loading…" : "Load full set"}
            </Button>
          )}
          {set.url && (
            <ExternalButton href={set.url} icon={<ArrowTopRightOnSquareIcon className="h-4 w-4" />}>
              View
            </ExternalButton>
          )}
        </div>
      </div>
      <div className="scroll-x mt-3 flex gap-3 overflow-x-auto pb-2" role="group" aria-label={`Posters by ${set.designer}`} tabIndex={0}>
        {images.map((image) => {
          const movie = image.tmdb_id === null ? undefined : movies.get(image.tmdb_id);
          const caption = movie?.title ?? (image.kind === "collection" ? "Collection" : image.label);
          const absent = !!movie && !movie.item_key;
          return (
            <figure
              key={image.token}
              className={`w-28 shrink-0 ${absent ? "opacity-40" : ""}`}
              title={absent ? `${caption}, not in ${franchise.library}` : caption}
              data-movie={image.tmdb_id ?? undefined}
              data-absent={absent || undefined}
            >
              <span className="block aspect-[2/3] overflow-hidden rounded-md bg-gray-900 ring-1 ring-gray-700">
                <ZoomImage src={image.thumb} large={image.large} className="h-full w-full object-cover" />
              </span>
              <figcaption className="mt-1 line-clamp-2 text-xs text-gray-400">{caption}</figcaption>
            </figure>
          );
        })}
      </div>
    </section>
  );
}

function Sets({ franchise, onApply }: { franchise: Franchise; onApply: (set: SetView) => void }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const { library_key, tmdb_id, binding } = franchise;
  const queryKey = ["franchise-sets", library_key, tmdb_id, binding?.source, binding?.set_key] as const;
  const { data, isPending, error, isFetching } = useFranchiseSets(queryKey);
  const [searching, setSearching] = useState(false);
  if (isPending) return <Loading text="Searching sets…" />;
  if (error || !data) return <Notice tone="red">{error?.message ?? "Cannot load sets"}</Notice>;

  const searchAgain = async () => {
    setSearching(true);
    try {
      const fresh = await unwrap(api.GET("/api/libraries/{library_key}/franchises/{tmdb_id}/sets", { params: { path: { library_key, tmdb_id }, query: { fresh: true } } }));
      queryClient.setQueryData(queryKey, fresh);
    } catch (failure) {
      toast.show(errorText(failure), { kind: "error" });
    } finally {
      setSearching(false);
    }
  };
  const replace = (index: number, set: SetView) => {
    queryClient.setQueryData<Schemas["FranchiseSets"]>(queryKey, (old) => (old ? { ...old, sets: old.sets.map((s, i) => (i === index ? set : s)) } : old));
  };

  return (
    <>
      {Object.entries(data.errors).map(([source, message]) => (
        <div key={source} className="mb-3">
          <Notice>
            {source}: {message}
          </Notice>
        </div>
      ))}
      {data.sets.length === 0 ? (
        <Empty title="No sets found">{Object.keys(data.missing).length > 0 && `${Object.values(data.missing).join(". ")}.`}</Empty>
      ) : (
        data.sets.map((set, index) => <SetBlock key={`${set.source}-${set.set_key}`} franchise={franchise} set={set} onApply={onApply} onLoaded={(full) => replace(index, full)} />)
      )}
      <div className="mt-4 flex flex-wrap gap-2">
        <Button size="sm" variant="ghost" onClick={searchAgain} disabled={searching || isFetching}>
          {searching ? "Searching…" : "Search again"}
        </Button>
        {data.tpdb_url && (
          <ExternalButton href={data.tpdb_url} icon={<ArrowTopRightOnSquareIcon className="h-4 w-4" />}>
            ThePosterDB
          </ExternalButton>
        )}
      </div>
    </>
  );
}

/** The sets for a film series on MediUX and ThePosterDB. The one applied is for all its movies in the library. */
export function FranchiseSetPicker({ franchise, onClose }: { franchise: Franchise; onClose: () => void }) {
  const run = useRunJob();
  const drawer = useDrawer(onClose);
  const apply = (set: SetView) => {
    drawer.close();
    const path = { library_key: franchise.library_key, tmdb_id: franchise.tmdb_id };
    void run(
      () => unwrap(api.POST("/api/libraries/{library_key}/franchises/{tmdb_id}/bind", { params: { path }, body: { token: set.token } })),
      `Applying set ${set.title}…`,
    );
  };
  return (
    <Drawer drawer={drawer} className="picker" heading={franchise.title} subtitle="Poster set for all movies">
      <Sets franchise={franchise} onApply={apply} />
    </Drawer>
  );
}
