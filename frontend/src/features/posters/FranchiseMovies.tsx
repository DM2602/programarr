import { LinkIcon } from "@heroicons/react/20/solid";
import { ArrowTopRightOnSquareIcon } from "@heroicons/react/24/outline";
import { useState } from "react";
import { Link } from "react-router";
import { api, unwrap, type Schemas } from "../../api/client";
import { useRunJob } from "../../api/jobs";
import { useFranchiseMovies, useItemFranchise } from "../../api/queries";
import { Button, ExternalButton } from "../../components/Button";
import { useDialogs } from "../../components/Dialogs";
import { Badge, Card, Empty, Loading, Notice, Section } from "../../components/ui";
import { localDay, longDay, plural } from "../../lib/format";
import { FranchiseSetPicker } from "./FranchiseSetPicker";
import { LinkedSet } from "./LinkedSet";

type Franchise = Schemas["FranchiseMovies"];
type Movie = Schemas["FranchiseMovie"];

/** A movie the library does not have: greyed out, no poster to set. */
function MissingMovie({ movie, library }: { movie: Movie; library: string }) {
  const upcoming = !movie.date || movie.date > localDay();
  const facts = !upcoming ? `${movie.year}, not in ${library}` : movie.date ? `Release ${longDay(movie.date)}` : "No release date";
  return (
    <li data-missing={movie.tmdb_id}>
      <div className="aspect-[2/3] overflow-hidden rounded-lg border border-dashed border-gray-700 bg-gray-800/40">
        {movie.thumb && <img src={movie.thumb} alt="" loading="lazy" className="h-full w-full object-cover opacity-30 grayscale" />}
      </div>
      <p className="mt-2 line-clamp-2 text-sm font-semibold text-gray-400" title={movie.title}>
        {movie.title}
      </p>
      <p className="truncate text-xs text-gray-500" title={facts}>
        {facts}
      </p>
    </li>
  );
}

function MovieCard({ movie, current }: { movie: Movie; current: boolean }) {
  return (
    <li data-movie={movie.tmdb_id} data-linked={movie.linked || undefined}>
      <Link to={`/item/${movie.item_key}`} aria-current={current ? "page" : undefined} className="group block">
        <div
          className={`relative aspect-[2/3] overflow-hidden rounded-lg bg-gray-800 shadow-poster transition duration-300 ${
            current ? "ring-2 ring-indigo-400" : "ring-1 ring-gray-700 group-hover:ring-gray-500"
          }`}
        >
          <img src={movie.thumb ?? undefined} alt="" loading="lazy" className={`h-full w-full object-cover ${movie.has_file ? "" : "opacity-60 grayscale-[35%]"}`} />
          {movie.pending && (
            <div className="absolute top-2 left-2">
              <Badge tone="indigo">Pending</Badge>
            </div>
          )}
        </div>
        <p className="mt-2 line-clamp-2 text-sm font-semibold text-gray-100" title={movie.title}>
          {movie.title}
        </p>
        <p className="text-xs text-gray-400">{movie.year}</p>
        <p className="flex items-center gap-1 text-xs text-gray-500" title={movie.linked ? "Follows the linked set" : undefined}>
          {movie.linked && <LinkIcon className="h-3 w-3 shrink-0" role="img" aria-label="Linked" />}
          <span className="truncate" title={movie.origin ?? undefined}>
            {movie.origin}
          </span>
        </p>
      </Link>
    </li>
  );
}

/** "Movies, 2 of 3 movies": a movie can be in the library more than once. */
function inLibrary({ library, movies }: Franchise): string {
  const count = (list: Movie[]) => new Set(list.map((movie) => movie.tmdb_id)).size;
  return `${library}, ${count(movies.filter((movie) => movie.item_key))} of ${plural(count(movies), "movie", "movies")}`;
}

/** The set a film series follows, and its movies. On the page of one of them (current) also the series itself. */
function FranchiseMovies({ franchise, current }: { franchise: Franchise; current?: string }) {
  const run = useRunJob();
  const { confirm } = useDialogs();
  const [picking, setPicking] = useState(false);
  const { binding, library, movies } = franchise;
  const path = { library_key: franchise.library_key, tmdb_id: franchise.tmdb_id };

  const unlink = async () => {
    const ok = await confirm({ title: "Unlink the set?", body: "Files are kept. New movies are no longer set automatically.", confirm: "Unlink", danger: true });
    if (ok) await run(() => unwrap(api.POST("/api/libraries/{library_key}/franchises/{tmdb_id}/unbind", { params: { path } })), "Unlinking…");
  };

  return (
    <div data-franchise={franchise.tmdb_id}>
      <Card className={`flex flex-col gap-5 p-4 sm:flex-row sm:gap-8 ${current ? "" : "max-w-xl"} ${binding?.state === "gone" ? "border-red-500/60" : ""}`}>
        {current && (
          <div className="flex min-w-0 gap-4 sm:w-2/5">
            {franchise.image && (
              <img src={franchise.image} alt="" loading="lazy" className="aspect-[2/3] w-16 shrink-0 self-start rounded object-cover ring-1 ring-gray-700" />
            )}
            <div className="min-w-0">
              <h3 className="font-bold text-gray-100">
                {franchise.franchise_id ? (
                  <Link to={`/collections/franchises/${franchise.franchise_id}`} className="hover:underline">
                    {franchise.title}
                  </Link>
                ) : (
                  franchise.title
                )}
              </h3>
              <p className="mt-1 text-sm text-gray-400">{inLibrary(franchise)}</p>
              <div className="mt-3 flex flex-wrap gap-2">
                {franchise.links.map((link) => (
                  <ExternalButton key={link.label} href={link.url} icon={<ArrowTopRightOnSquareIcon className="h-4 w-4" />}>
                    {link.label}
                  </ExternalButton>
                ))}
              </div>
            </div>
          </div>
        )}
        <div className="min-w-0 flex-1">
          {binding ? (
            <LinkedSet
              binding={binding}
              heading="h3"
              testId="franchise-set"
              onPick={() => setPicking(true)}
              onCheck={() => run(() => unwrap(api.POST("/api/libraries/{library_key}/franchises/{tmdb_id}/check", { params: { path } })), "Checking set…")}
              onUnlink={unlink}
            />
          ) : (
            <>
              <p className="text-xs font-semibold text-gray-400">Set</p>
              <h3 className="mt-1 font-bold text-gray-100">No set linked</h3>
              <p className="mt-1 text-sm text-gray-400">Pick a set for all movies, also new ones.</p>
              <Button size="sm" variant="primary" className="mt-4" onClick={() => setPicking(true)} data-action="pick-franchise-set">
                Pick a set
              </Button>
            </>
          )}
        </div>
      </Card>
      <ul className="mt-6 grid grid-cols-[repeat(auto-fill,minmax(8rem,1fr))] gap-x-4 gap-y-6" aria-label="Movies">
        {movies.map((movie) =>
          movie.item_key ? (
            <MovieCard key={movie.item_key} movie={movie} current={movie.item_key === current} />
          ) : (
            <MissingMovie key={`missing-${movie.tmdb_id}`} movie={movie} library={library} />
          ),
        )}
      </ul>
      {picking && <FranchiseSetPicker franchise={franchise} onClose={() => setPicking(false)} />}
    </div>
  );
}

/** On a movie's page: the film series it is part of. Nothing for a movie that stands alone. */
export function ItemFranchise({ itemKey, collection }: { itemKey: string; collection: string | null }) {
  const { data, isPending, error } = useItemFranchise(itemKey);
  const problem = error?.message ?? data?.error;
  // Plex says that the movie is in a collection: worth waiting for, and worth an error.
  if (!data?.franchise && !(collection && (isPending || problem))) return null;
  return (
    <Section title="Franchise" id="franchise">
      {data?.franchise ? <FranchiseMovies franchise={data.franchise} current={itemKey} /> : isPending ? <Loading /> : <Notice>{problem}</Notice>}
    </Section>
  );
}

/** On a franchise's page, below its own poster. */
export function FranchiseMoviesSection({ franchiseId }: { franchiseId: number }) {
  const { data, isPending, error } = useFranchiseMovies(franchiseId);
  const problem = error?.message ?? data?.error;
  return (
    <Section title="Movies" id="franchise-movies" aside={data?.franchise && <span className="text-gray-400">{inLibrary(data.franchise)}</span>}>
      {data?.franchise ? (
        <FranchiseMovies franchise={data.franchise} />
      ) : isPending ? (
        <Loading />
      ) : problem ? (
        <Notice tone="red">{problem}</Notice>
      ) : (
        <Empty title="Not a collection on TMDB" />
      )}
    </Section>
  );
}
