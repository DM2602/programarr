import { keepPreviousData, useQueries, useQuery } from "@tanstack/react-query";
import { api, unwrap } from "./client";
import type { paths } from "./schema";

export type LibraryParams = {
  seasons?: boolean;
  show_status?: string;
  type: string;
  status: string;
  q: string;
  library_key: string;
  sort: string;
  page: number;
};

export function useAuthState() {
  return useQuery({
    queryKey: ["auth"],
    queryFn: () => unwrap(api.GET("/api/auth/state")),
    staleTime: Infinity,
    retry: 1,
  });
}

/** Counts for the sidebar and running jobs; polls faster while something runs. */
export function useStatus(enabled = true) {
  return useQuery({
    queryKey: ["status"],
    queryFn: () => unwrap(api.GET("/api/status")),
    enabled,
    refetchInterval: (query) => (query.state.data?.jobs.length ? 2500 : 20000),
  });
}

export function useOverview() {
  return useQuery({
    queryKey: ["overview"],
    queryFn: () => unwrap(api.GET("/api/overview")),
    refetchInterval: (query) => (query.state.data?.jobs.some((job) => job.status === "running" || job.status === "queued") ? 3000 : false),
  });
}

export function useLibrary(params: LibraryParams) {
  return useQuery({
    queryKey: ["library", params],
    queryFn: () => unwrap(api.GET("/api/library", { params: { query: params } })),
    placeholderData: keepPreviousData,
  });
}

export function useItem(key: string) {
  return useQuery({
    queryKey: ["item", key],
    queryFn: () => unwrap(api.GET("/api/items/{key}", { params: { path: { key } } })),
  });
}

export function useItemArr(key: string) {
  return useQuery({
    queryKey: ["item-arr", key],
    queryFn: () => unwrap(api.GET("/api/items/{key}/arr", { params: { path: { key } } })),
    staleTime: 60_000,
  });
}

export function useItemMissing(key: string, enabled: boolean) {
  return useQuery({
    queryKey: ["item-missing", key],
    queryFn: () => unwrap(api.GET("/api/items/{key}/missing", { params: { path: { key } } })),
    enabled,
    staleTime: 5 * 60_000,
  });
}

/** The film series a movie is part of: its movies and the poster set they follow. */
export function useItemFranchise(key: string) {
  return useQuery({
    queryKey: ["item-franchise", key],
    queryFn: () => unwrap(api.GET("/api/items/{key}/franchise", { params: { path: { key } } })),
  });
}

export function useSets(queryKey: readonly ["sets", string, string?, string?]) {
  const [, key] = queryKey;
  return useQuery({
    queryKey,
    queryFn: () => unwrap(api.GET("/api/items/{key}/sets", { params: { path: { key } } })),
    staleTime: 5 * 60_000,
  });
}

export function usePlexImages(key: string, slot: string, enabled: boolean) {
  return useQuery({
    queryKey: ["plex-images", key, slot],
    queryFn: () => unwrap(api.GET("/api/items/{key}/plex", { params: { path: { key }, query: { slot } } })),
    enabled,
    staleTime: 60_000,
  });
}

export function useOnlineImages(key: string, slot: string, enabled: boolean) {
  return useQuery({
    queryKey: ["online-images", key, slot],
    queryFn: () => unwrap(api.GET("/api/items/{key}/online", { params: { path: { key }, query: { slot } } })),
    enabled,
    staleTime: 5 * 60_000,
  });
}

export function useReviews(kind: string) {
  return useQuery({
    queryKey: ["reviews", kind],
    queryFn: () => unwrap(api.GET("/api/reviews", { params: { query: { kind } } })),
  });
}

export function usePending() {
  return useQuery({ queryKey: ["pending"], queryFn: () => unwrap(api.GET("/api/pending")) });
}

export function useMediuxAccount() {
  return useQuery({
    queryKey: ["mediux-account"],
    queryFn: () => unwrap(api.GET("/api/mediux/account")),
    refetchInterval: (query) => (query.state.data?.pending ? 2000 : false),
  });
}

export function useBackup() {
  return useQuery({ queryKey: ["backup"], queryFn: () => unwrap(api.GET("/api/backup")) });
}

export function useDatabaseBackups() {
  return useQuery({ queryKey: ["database-backups"], queryFn: () => unwrap(api.GET("/api/database/backups")) });
}

export function useDetectStats() {
  return useQuery({
    queryKey: ["detect-stats"],
    queryFn: () => unwrap(api.GET("/api/detect/stats")),
    refetchInterval: (query) => {
      const status = query.state.data?.job?.status;
      return status === "running" || status === "queued" ? 2000 : false;
    },
  });
}

export function useHistory(page: number) {
  return useQuery({
    queryKey: ["history", page],
    queryFn: () => unwrap(api.GET("/api/history", { params: { query: { page } } })),
    placeholderData: keepPreviousData,
  });
}

export function useLog(level: string) {
  return useQuery({
    queryKey: ["log", level],
    queryFn: () => unwrap(api.GET("/api/log", { params: { query: { level } } })),
  });
}

export function useSettings() {
  return useQuery({ queryKey: ["settings"], queryFn: () => unwrap(api.GET("/api/settings")), staleTime: Infinity });
}

// -- lists -------------------------------------------------------------------------------
export function useListSources() {
  return useQuery({ queryKey: ["list-sources"], queryFn: () => unwrap(api.GET("/api/lists/sources")) });
}

export function useRuns() {
  return useQuery({
    queryKey: ["runs"],
    queryFn: () => unwrap(api.GET("/api/lists/runs", { params: { query: { limit: 60, previews: true } } })),
    refetchInterval: (query) => (query.state.data?.runs.some((run) => run.status === "running") ? 2500 : false),
  });
}

export function useRun(id: number) {
  return useQuery({
    queryKey: ["run", id],
    queryFn: () => unwrap(api.GET("/api/lists/runs/{run_id}", { params: { path: { run_id: id } } })),
    refetchInterval: (query) => (query.state.data?.status === "running" ? 2000 : false),
  });
}

export function useProblems() {
  return useQuery({ queryKey: ["problems"], queryFn: () => unwrap(api.GET("/api/lists/problems")) });
}

export function useMatches(params: { status: string; q: string; page: number }) {
  return useQuery({
    queryKey: ["matches", params],
    queryFn: () => unwrap(api.GET("/api/lists/matches", { params: { query: params } })),
    placeholderData: keepPreviousData,
  });
}

export function useOverrides() {
  return useQuery({ queryKey: ["overrides"], queryFn: () => unwrap(api.GET("/api/lists/overrides")) });
}

export function useExclusions() {
  return useQuery({ queryKey: ["exclusions"], queryFn: () => unwrap(api.GET("/api/exclusions")) });
}

export function useMediaSearch(params: { q: string; kind: string; year?: number }, enabled: boolean) {
  return useQuery({
    queryKey: ["media-search", params],
    queryFn: () => unwrap(api.GET("/api/media/search", { params: { query: params } })),
    enabled: enabled && params.q.trim().length > 0,
    staleTime: 5 * 60_000,
  });
}

export function useMdblistLists(enabled: boolean) {
  return useQuery({
    queryKey: ["mdblist-mine"],
    queryFn: () => unwrap(api.GET("/api/lists/mdblist/mine")),
    enabled,
    staleTime: 5 * 60_000,
    retry: false,
  });
}

export function useTracearrServers(enabled: boolean) {
  return useQuery({
    queryKey: ["tracearr-servers"],
    queryFn: () => unwrap(api.GET("/api/lists/tracearr/servers")),
    enabled,
    staleTime: 60_000,
    retry: false,
  });
}

export function useTmdbProviders(kind: "movie" | "show", region: string, enabled: boolean) {
  return useQuery({
    queryKey: ["tmdb-providers", kind, region],
    queryFn: () => unwrap(api.GET("/api/lists/tmdb/providers", { params: { query: { kind, region } } })),
    enabled: enabled && region.length === 2,
    staleTime: 10 * 60_000,
    retry: false,
  });
}

// -- flows -------------------------------------------------------------------------------
const running = (status: string | null | undefined) => status === "running";

export function useFlows() {
  return useQuery({
    queryKey: ["flows"],
    queryFn: () => unwrap(api.GET("/api/flows")),
    refetchInterval: (query) => (query.state.data?.flows.some((flow) => running(flow.last_run?.status)) ? 2500 : false),
  });
}

export function useFlow(id: number) {
  return useQuery({
    queryKey: ["flow", id],
    queryFn: () => unwrap(api.GET("/api/flows/{flow_id}", { params: { path: { flow_id: id } } })),
    refetchInterval: (query) => (running(query.state.data?.last_run?.status) ? 2500 : false),
  });
}

export function useNodeTypes() {
  return useQuery({ queryKey: ["flow-nodes"], queryFn: () => unwrap(api.GET("/api/flows/nodes")), staleTime: 60_000 });
}

export function useFlowRuns(flow: number, page: number) {
  return useQuery({
    queryKey: ["flow-runs", flow, page],
    queryFn: () => unwrap(api.GET("/api/flows/runs", { params: { query: { flow, page } } })),
    placeholderData: keepPreviousData,
    refetchInterval: (query) => (query.state.data?.runs.some((run) => running(run.status)) ? 2500 : false),
  });
}

export function useFlowRun(id: number, enabled = true) {
  return useQuery({
    queryKey: ["flow-run", id],
    queryFn: () => unwrap(api.GET("/api/flows/runs/{run_id}", { params: { path: { run_id: id } } })),
    enabled: enabled && id > 0,
    refetchInterval: (query) => (running(query.state.data?.status) ? 2000 : false),
  });
}

export function useFlowRunTitles(id: number, params: { show: string; q: string; page: number }, enabled = true) {
  return useQuery({
    queryKey: ["flow-run-titles", id, params],
    queryFn: () => unwrap(api.GET("/api/flows/runs/{run_id}/titles", { params: { path: { run_id: id }, query: params } })),
    enabled,
    placeholderData: keepPreviousData,
  });
}

export function useArrOptions(service: "radarr" | "sonarr", enabled: boolean) {
  return useQuery({
    queryKey: ["arr-options", service],
    queryFn: () => unwrap(api.GET("/api/arr/{service}/options", { params: { path: { service } } })),
    enabled,
    staleTime: 60_000,
  });
}

export function useScheduleCheck(value: string, enabled: boolean) {
  return useQuery({
    queryKey: ["flow-schedule", value],
    queryFn: () => unwrap(api.GET("/api/flows/schedule", { params: { query: { value } } })),
    enabled,
    staleTime: 30_000,
  });
}

// -- collections -------------------------------------------------------------------------
export function useCollections() {
  return useQuery({ queryKey: ["collections"], queryFn: () => unwrap(api.GET("/api/collections")) });
}

export function useCollection(id: number) {
  return useQuery({
    queryKey: ["collection", id],
    queryFn: () => unwrap(api.GET("/api/collections/{collection_id}", { params: { path: { collection_id: id } } })),
    enabled: id > 0,
  });
}

/** Collections in Plex that Programarr did not make: Plex' franchises and the others. */
export function useOtherCollections(enabled: boolean) {
  return useQuery({ queryKey: ["collections-other"], queryFn: () => unwrap(api.GET("/api/collections/other")), enabled, staleTime: 60_000 });
}

export function useSmartRuleOptions(library: string, enabled: boolean) {
  return useQuery({
    queryKey: ["smart-rule-options", library],
    queryFn: () => unwrap(api.GET("/api/collections/smart/options", { params: { query: library ? { library } : undefined } })),
    enabled,
    staleTime: 60_000,
  });
}

export function useSmartCollections(enabled = true) {
  return useQuery({
    queryKey: ["smart-collections"],
    queryFn: () => unwrap(api.GET("/api/collections/smart")),
    enabled,
  });
}

export function useSmartCollectionPreview(id: number, page: number, enabled = true) {
  return useQuery({
    queryKey: ["smart-preview", id, page],
    queryFn: () =>
      unwrap(
        api.GET("/api/collections/smart/{collection_id}/preview", {
          params: { path: { collection_id: id }, query: { page, page_size: 20 } },
        }),
      ),
    enabled: enabled && id > 0,
  });
}

/** Plex' franchises with posters drawn here; refreshed while proposals are being made. */
export function useFranchises() {
  return useQuery({
    queryKey: ["franchises"],
    queryFn: () => unwrap(api.GET("/api/franchises")),
    refetchInterval: (query) => (query.state.data?.preparing ? 3000 : false),
  });
}

export function useFranchise(id: number) {
  return useQuery({
    queryKey: ["franchise", id],
    queryFn: () => unwrap(api.GET("/api/franchises/{franchise_id}", { params: { path: { franchise_id: id } } })),
    enabled: id > 0,
  });
}

export function useFranchiseMovies(id: number) {
  return useQuery({
    queryKey: ["franchise-movies", id],
    queryFn: () => unwrap(api.GET("/api/franchises/{franchise_id}/movies", { params: { path: { franchise_id: id } } })),
    enabled: id > 0,
  });
}

/** Poster sets for the movies of a franchise in one library. */
export function useFranchiseSets(queryKey: readonly ["franchise-sets", string, number, string?, string?]) {
  const [, library_key, tmdb_id] = queryKey;
  return useQuery({
    queryKey,
    queryFn: () => unwrap(api.GET("/api/libraries/{library_key}/franchises/{tmdb_id}/sets", { params: { path: { library_key, tmdb_id } } })),
    staleTime: 5 * 60_000,
  });
}

/** Textless posters on TMDB for a franchise (slow the first time: one request per movie). */
export function useFranchiseBackgrounds(id: number) {
  return useQuery({
    queryKey: ["franchise-backgrounds", id],
    queryFn: () => unwrap(api.GET("/api/franchises/{franchise_id}/backgrounds", { params: { path: { franchise_id: id } } })),
    enabled: id > 0,
    staleTime: 10 * 60_000,
  });
}

export function useFranchiseLayout(id: number, title: string, size: number | null) {
  return useQuery({
    queryKey: ["franchise-layout", id, title, size],
    queryFn: () =>
      unwrap(api.GET("/api/franchises/{franchise_id}/layout", { params: { path: { franchise_id: id }, query: { title, size: size ?? undefined } } })),
    enabled: id > 0,
    placeholderData: (previous) => previous,
    staleTime: 60_000,
  });
}

// -- Home screen ---------------------------------------------------------------------------

export function useHomeLibraries() {
  return useQuery({ queryKey: ["home"], queryFn: () => unwrap(api.GET("/api/home")) });
}

function homeView(libraryKey: string) {
  return {
    queryKey: ["home", libraryKey],
    queryFn: () => unwrap(api.GET("/api/home/{library_key}", { params: { path: { library_key: libraryKey } } })),
  };
}

export function useHomeView(libraryKey: string) {
  return useQuery({ ...homeView(libraryKey), enabled: !!libraryKey });
}

export function useHomeViews(libraryKeys: string[]) {
  return useQueries({ queries: libraryKeys.map(homeView) });
}

export function useFlowTemplates() {
  return useQuery({ queryKey: ["flow-templates"], queryFn: () => unwrap(api.GET("/api/flows/templates")), staleTime: Infinity });
}

export function useQueue() {
  return useQuery({ queryKey: ["queue"], queryFn: () => unwrap(api.GET("/api/queue")) });
}

export function usePlexLibraries(enabled: boolean) {
  return useQuery({ queryKey: ["plex-libraries"], queryFn: () => unwrap(api.GET("/api/plex/libraries")), enabled, staleTime: 60_000 });
}

type PlexValueParams = Required<paths["/api/plex/values"]["get"]["parameters"]["query"]>;
export type PlexValueKind = PlexValueParams["kind"];

/** Actors, directors, studios or labels of a movie library whose name fits. */
export function usePlexValues(params: PlexValueParams, enabled: boolean) {
  return useQuery({
    queryKey: ["plex-values", params],
    queryFn: () => unwrap(api.GET("/api/plex/values", { params: { query: params } })),
    enabled,
    staleTime: 60_000,
    retry: false,
    placeholderData: keepPreviousData,
  });
}

export function useCollectionTpdb(id: number, q: string, enabled: boolean) {
  return useQuery({
    queryKey: ["collection-tpdb", id, q],
    queryFn: () => unwrap(api.GET("/api/collections/{collection_id}/tpdb", { params: { path: { collection_id: id }, query: { q } } })),
    enabled,
    staleTime: 5 * 60_000,
  });
}

export function useCollectionTpdbPosters(id: number, url: string | null) {
  return useQuery({
    queryKey: ["collection-tpdb-posters", url],
    queryFn: () => unwrap(api.GET("/api/collections/{collection_id}/tpdb/posters", { params: { path: { collection_id: id }, query: { url: url ?? "" } } })),
    enabled: !!url,
    staleTime: 5 * 60_000,
  });
}

export function useOverlayLibraries() {
  return useQuery({ queryKey: ["overlays"], queryFn: () => unwrap(api.GET("/api/overlays")) });
}

export function useOverlayView(libraryKey: string, seed: number) {
  return useQuery({
    queryKey: ["overlays", libraryKey, seed],
    queryFn: () => unwrap(api.GET("/api/overlays/{library_key}", { params: { path: { library_key: libraryKey }, query: { seed } } })),
    enabled: !!libraryKey,
    placeholderData: keepPreviousData,
    refetchInterval: (query) => (query.state.data?.running ? 2500 : false), // a run after saving: counts and previews follow
  });
}
