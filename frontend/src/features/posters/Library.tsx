import { CheckBadgeIcon, XMarkIcon } from "@heroicons/react/20/solid";
import { useState } from "react";
import { Link, useSearchParams } from "react-router";
import type { Schemas } from "../../api/client";
import { useLibrary } from "../../api/queries";
import { Button, ButtonLink } from "../../components/Button";
import { Badge, Empty, Loading, Notice, PageHeader, Spinner, type Tone } from "../../components/ui";
import { Pager } from "../../components/Pager";
import { Segmented, SelectField } from "../../components/Controls";
import { useTitle } from "../../lib/useTitle";
import { PickerDrawer } from "./Picker";
import { SHOW_STATUS, ShowStatus } from "./ShowStatus";

const FLAGS: Record<string, { label: string; tone: Tone }> = {
  problem: { label: "Plex", tone: "red" },
  review: { label: "Review", tone: "yellow" },
  pending: { label: "Pending", tone: "indigo" },
  new: { label: "New", tone: "green" },
};

/** Among shows only, the badge tells whether the show has ended instead of its type. */
export function TitleCard({ card, showsOnly = false }: { card: Schemas["Card"]; showsOnly?: boolean }) {
  const flag = card.flag ? FLAGS[card.flag] : null;
  const meta = [card.year, card.designer ? `${card.designer} (${card.source_label})` : card.complete ? "complete" : card.files ? "no set" : null]
    .filter(Boolean)
    .join(", ");
  return (
    <Link to={`/item/${card.key}`} className="title-card group block" data-title={card.title}>
      <div className="relative aspect-[2/3] overflow-hidden rounded-xl bg-gray-800 shadow-poster ring-1 ring-gray-700 transition duration-300 group-hover:scale-[1.03] group-hover:ring-gray-500 group-focus-visible:ring-indigo-400">
        <img
          src={card.thumb}
          alt=""
          loading="lazy"
          width={200}
          height={300}
          className={`h-full w-full object-cover ${card.has_file ? "" : "opacity-60 grayscale-[35%]"}`}
        />
        <div className="absolute inset-x-0 top-0 flex items-start justify-between gap-1 p-2">
          {showsOnly ? (
            <ShowStatus status={card.show_status} icon={false} />
          ) : (
            <Badge tone={card.type === "movie" ? "blue" : "purple"}>{card.type === "movie" ? "Movie" : "Show"}</Badge>
          )}
          {flag && <Badge tone={flag.tone}>{flag.label}</Badge>}
        </div>
        {card.complete && (
          <span className="absolute right-2 bottom-2 rounded-full bg-gray-900/80 p-0.5 text-green-400" title="Complete: ended, all posters are files">
            <CheckBadgeIcon className="h-6 w-6" aria-label="Complete" />
          </span>
        )}
      </div>
      <p className="mt-2 truncate text-sm font-semibold text-gray-100" title={card.title}>
        {card.title}
      </p>
      <p className="truncate text-xs text-gray-400">{meta || " "}</p>
    </Link>
  );
}

type Pick = (itemKey: string, slotId: string) => void;

function SeasonRow({ card, onPick }: { card: Schemas["Card"]; onPick: Pick }) {
  const flag = card.flag ? FLAGS[card.flag] : null;
  return (
    <section className="min-w-0 py-4" aria-label={card.title}>
      <div className="mb-3 flex items-center justify-between gap-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <h2 className="max-w-full truncate text-base font-semibold text-gray-100">
              <Link className="hover:underline" to={`/item/${card.key}`}>{card.title}</Link>
            </h2>
            {card.year && <span className="text-sm text-gray-400">{card.year}</span>}
            <ShowStatus status={card.show_status} />
          </div>
          {card.designer && <p className="truncate text-xs text-gray-400">{card.designer} ({card.source_label})</p>}
        </div>
        <Button size="sm" variant="primary" onClick={() => onPick(card.key, `s:${card.key}`)} data-action="pick-set">
          {card.designer ? "Change set" : "Pick a set"}
        </Button>
      </div>
      <div className="flex gap-4 overflow-x-auto p-1 pb-3">
        <Link className="relative w-24 shrink-0 sm:w-28" to={`/item/${card.key}`}>
          <img className="aspect-[2/3] w-full rounded-lg object-cover ring-1 ring-gray-600" loading="lazy" src={card.thumb} alt={card.title} />
          {flag && <span className="absolute top-1 left-1"><Badge tone={flag.tone}>{flag.label}</Badge></span>}
          <span className="mt-2 block text-center text-xs font-medium text-gray-300">Show</span>
        </Link>
        <div className="border-l border-gray-700" />
        {card.seasons?.length ? card.seasons.map((season) => (
          <button
            key={season.id}
            type="button"
            onClick={() => onPick(card.key, season.id)}
            className="group w-24 shrink-0 cursor-pointer sm:w-28"
            aria-label={`Change poster for ${card.title}, ${season.label}`}
          >
            <img
              className={`aspect-[2/3] w-full rounded-lg bg-gray-800 object-cover ring-1 ring-gray-700 group-hover:ring-indigo-400 ${season.has_file ? "" : "opacity-60"}`}
              loading="lazy"
              src={season.thumb}
              alt=""
            />
            <span className="mt-2 block text-xs font-medium text-gray-300">{season.label}</span>
          </button>
        )) : <p className="self-center text-sm text-gray-400">No seasons in Plex</p>}
      </div>
    </section>
  );
}

export function Library() {
  useTitle("Library");
  const [params, setParams] = useSearchParams();
  const [picking, setPicking] = useState<{ itemKey: string; slotId: string } | null>(null);
  const showsOnly = params.get("type") === "show";
  const seasons = showsOnly && params.get("view") === "seasons";
  const query = {
    seasons,
    show_status: showsOnly ? params.get("show_status") ?? "" : "",
    type: params.get("type") ?? "",
    status: params.get("status") ?? "all",
    q: params.get("q") ?? "",
    library_key: params.get("library") ?? "",
    sort: params.get("sort") ?? "title",
    page: Number(params.get("page") ?? "1") || 1,
  };
  const { data, isPending, isFetching, error } = useLibrary(query);

  const update = (changes: Record<string, string>) => {
    const next = new URLSearchParams(params);
    for (const [key, value] of Object.entries(changes)) {
      const isDefault = !value || (key === "status" && value === "all") || (key === "sort" && value === "title") || (key === "page" && value === "1");
      if (isDefault) next.delete(key);
      else next.set(key, value);
    }
    if (!("page" in changes)) next.delete("page");
    setParams(next);
  };

  const filterLabel = data?.filters.find((filter) => filter.key === query.status)?.label;
  const subtitle = data
    ? [
        `${data.total} ${data.total === 1 ? "title" : "titles"}`,
        query.status !== "all" && filterLabel ? `filter ${filterLabel}` : null,
      ]
        .filter(Boolean)
        .join(", ")
    : " ";

  return (
    <>
      <PageHeader
        title="Library"
        subtitle={
          <span className="inline-flex items-center gap-2">
            {subtitle}
            {isFetching && !isPending && <Spinner className="h-4 w-4" />}
          </span>
        }
      />
      <div className="mb-6 flex flex-wrap items-end gap-x-2 gap-y-3">
        <Segmented
          label="Type"
          value={query.type}
          onChange={(type) => update({ type, view: "", show_status: "" })}
          options={[
            { value: "", label: "All" },
            { value: "movie", label: "Movies" },
            { value: "show", label: "Shows" },
          ]}
        />
        {showsOnly && (
          <Segmented
            label="View"
            value={seasons ? "seasons" : "shows"}
            onChange={(view) => update({ view: view === "seasons" ? view : "" })}
            options={[
              { value: "shows", label: "Shows" },
              { value: "seasons", label: "Seasons" },
            ]}
          />
        )}
        {showsOnly && (
          <SelectField
            label="Show status"
            id="show-status"
            value={query.show_status}
            onChange={(show_status) => update({ show_status })}
            options={SHOW_STATUS}
          />
        )}
        <SelectField
          label="Filter"
          id="filter-status"
          value={query.status}
          onChange={(status) => update({ status })}
          options={(data?.filters ?? [{ key: "all", label: "All" }]).map((filter) => ({ value: filter.key, label: filter.label }))}
        />
        {data && data.libraries.length > 1 && (
          <SelectField
            label="Plex library"
            id="filter-library"
            value={query.library_key}
            onChange={(library) => update({ library })}
            options={[{ value: "", label: "All libraries" }, ...data.libraries.map((lib) => ({ value: lib.key, label: lib.title }))]}
          />
        )}
        <SelectField
          label="Sort"
          id="filter-sort"
          value={query.sort}
          onChange={(sort) => update({ sort })}
          options={[
            { value: "title", label: "Title" },
            { value: "added", label: "Recently added" },
          ]}
        />
        {query.q && (
          <button
            type="button"
            onClick={() => update({ q: "" })}
            className="inline-flex items-center gap-1 rounded-full bg-gray-700 py-1 pr-2 pl-3 text-sm text-gray-100 hover:bg-gray-600"
            aria-label={`Clear search ${query.q}`}
          >
            Search: {query.q}
            <XMarkIcon className="h-4 w-4" />
          </button>
        )}
      </div>

      {isPending || (isFetching && seasons && data?.cards.some((card) => !card.seasons)) ? (
        <Loading />
      ) : error || !data ? (
        <Notice tone="red">{error?.message ?? "Cannot load the library"}</Notice>
      ) : data.cards.length ? (
        <>
          {seasons ? (
            <div className="min-w-0 divide-y divide-gray-700" data-testid="season-rows">
              {data.cards.map((card) => (
                <SeasonRow key={card.key} card={card} onPick={(itemKey, slotId) => setPicking({ itemKey, slotId })} />
              ))}
            </div>
          ) : (
            <div className="grid grid-cols-[repeat(auto-fill,minmax(9.5rem,1fr))] gap-x-4 gap-y-6" data-testid="library-grid">
              {data.cards.map((card) => (
                <TitleCard key={card.key} card={card} showsOnly={showsOnly} />
              ))}
            </div>
          )}
          <Pager page={data.page} pages={data.pages} onPage={(page) => update({ page: String(page) })} />
        </>
      ) : data.empty_library ? (
        <Empty title="No titles yet" action={<ButtonLink to="/settings/plex">Plex settings</ButtonLink>}>
          Pick libraries under Settings › Plex, then sync.
        </Empty>
      ) : (
        <Empty title="No titles match" action={<ButtonLink to="/library">Clear filters</ButtonLink>}>
          Change the filter or the search.
        </Empty>
      )}
      {picking && <PickerDrawer {...picking} onClose={() => setPicking(null)} />}
    </>
  );
}
