import { ArrowPathIcon, ChevronRightIcon } from "@heroicons/react/20/solid";
import { useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { api, unwrap, type Schemas } from "../../api/client";
import { useRunJob } from "../../api/jobs";
import { useFlowRun, useFlowRunTitles, useStatus } from "../../api/queries";
import { Button, ButtonLink } from "../../components/Button";
import { Tabs } from "../../components/Controls";
import { useDialogs } from "../../components/Dialogs";
import { Pager } from "../../components/Pager";
import { Badge, Card, Empty, Loading, Notice, PageHeader, Section } from "../../components/ui";
import { joinAnd, plural, timeAgo } from "../../lib/format";
import { useTitle } from "../../lib/useTitle";
import { KindIcon, POSTER_FALLBACK, Ratings, type Media } from "../lists/common";
import { ModeBadge, NodeIcon, OUTCOME_TONES, OutputFacts, outcomeCount, outcomeLabel, RunStatus, triggerLabel, type FlowRunDetail, type RunNode } from "./common";

type Step = Schemas["TraceStep"];
type Row = Schemas["FlowTitle"];

function stepText(step: Step): string {
  if (!step.port) return `${step.label}: ${step.detail}`; // the title went no further
  if (step.category === "source") return `${step.label} ${step.detail}`.trim();
  return `${step.label}: ${step.port_label}${step.detail ? ` (${step.detail})` : ""}`;
}

function MediaPills({ media }: { media: Media[] }) {
  return (
    <ul className="mt-1.5 flex flex-wrap gap-1.5">
      {media.map((item) => (
        <li key={item.id} className="rounded-md bg-gray-700/60 px-2 py-0.5 text-xs text-gray-200" data-media={item.id}>
          {item.title}
          {item.year ? ` (${item.year})` : ""}
        </li>
      ))}
    </ul>
  );
}

function GroupedSummary({ nodeId, grouped }: { nodeId: string; grouped: NonNullable<RunNode["grouped"]> }) {
  const statusTone = (status: string) =>
    status === "created" || status === "synced" ? "green" : status === "conflict" || status === "failed" ? "red" : status === "frozen" ? "yellow" : "gray";
  return (
    <div className="grouped-summary mt-4 space-y-3 border-t border-gray-700 pt-3 text-sm text-gray-300" data-grouped={nodeId}>
      {grouped.frozen && <Notice tone="yellow">Writes frozen: {grouped.frozen}</Notice>}
      <p className="text-xs text-gray-400">
        {plural(grouped.groups.length, "eligible group", "eligible groups")}
        {grouped.excluded.length > 0 && `, ${grouped.excluded.length} excluded`}
        {grouped.conflicts.length > 0 && `, ${plural(grouped.conflicts.length, "conflict", "conflicts")}`}
        {grouped.retained.length > 0 && `, ${grouped.retained.length} retained`}
        {grouped.ungrouped > 0 && `, ${grouped.ungrouped} ungrouped`}
      </p>
      {grouped.groups.length > 0 && (
        <ul className="space-y-2" data-grouped-eligible>
          {grouped.groups.map((group) => (
            <li key={group.group_id} className="rounded-md border border-gray-700 bg-gray-900/40 px-3 py-2" data-group-id={group.group_id}>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="min-w-0 font-medium text-gray-100">
                  {group.collection_id ? (
                    <Link to={`/collections/${group.collection_id}`} className="text-indigo-300 hover:underline">
                      {group.title}
                    </Link>
                  ) : (
                    <span>{group.title}</span>
                  )}
                  <span className="ml-2 text-xs font-normal text-gray-400">
                    {plural(group.count, "title", "titles")}
                    {group.capped < group.count ? ` (capped to ${group.capped})` : ""}
                  </span>
                </div>
                <Badge tone={statusTone(group.status)}>{group.status}</Badge>
              </div>
              {group.examples.length > 0 && (
                <p className="mt-1 truncate text-xs text-gray-400">{group.examples.join(", ")}</p>
              )}
              {group.conflict && <p className="mt-1 text-xs text-red-300">{group.conflict}</p>}
            </li>
          ))}
        </ul>
      )}
      {grouped.conflicts.length > 0 && (
        <div className="space-y-1" data-grouped-conflicts>
          <p className="text-xs font-semibold text-red-300">Conflicts ({grouped.conflicts.length})</p>
          <ul className="list-disc space-y-0.5 pl-5 text-xs text-red-200/90">
            {grouped.conflicts.map((item) => (
              <li key={item.group_id}>{item.title}: {item.reason}</li>
            ))}
          </ul>
        </div>
      )}
      {grouped.retained.length > 0 && (
        <div className="space-y-1" data-grouped-retained>
          <p className="text-xs font-semibold text-yellow-200">Retained ({grouped.retained.length})</p>
          <ul className="list-disc space-y-0.5 pl-5 text-xs text-yellow-100/90">
            {grouped.retained.map((item) => (
              <li key={item.group_id}>
                <Link to={`/collections/${item.collection_id}`} className="hover:underline">
                  {item.title}
                </Link>
                : {item.reason}
              </li>
            ))}
          </ul>
        </div>
      )}
      {grouped.excluded.length > 0 && (
        <div className="space-y-1" data-grouped-excluded>
          <p className="text-xs font-semibold text-gray-400">Excluded ({grouped.excluded.length})</p>
          <ul className="list-disc space-y-0.5 pl-5 text-xs text-gray-400">
            {grouped.excluded.map((item) => (
              <li key={item.group_id}>
                {item.name} ({item.count}): {item.reason}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

function PlaylistSummary({ nodeId, playlist, dry }: {
  nodeId: string;
  playlist: NonNullable<RunNode["playlist"]>;
  dry: boolean;
}) {
  const { action, items, removed, skipped, frozen } = playlist;
  const count = (shown: number, total?: number | null) =>
    total && total > shown ? `first ${shown} of ${total}` : String(shown);
  return (
    <div data-playlist={nodeId} className="mt-4 space-y-3 border-t border-gray-700 pt-3 text-sm [overflow-wrap:anywhere]">
      {frozen && <Notice>{frozen}</Notice>}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="font-medium text-gray-200">
          {dry || frozen ? "Planned order" : "Playlist order"} · {playlist.item_count && playlist.item_count > items.length
            ? `${count(items.length, playlist.item_count)} entries` : plural(items.length, "entry", "entries")}
        </span>
        <Badge tone={frozen ? "yellow" : "gray"}>{action}</Badge>
      </div>
      {items.length > 0 && (
        <ol aria-label="Playback order" className="max-h-72 divide-y divide-gray-700/60 overflow-y-auto">
          {items.map((item, index) => (
            <li key={index} className="flex items-baseline gap-3 py-1.5">
              <span className="min-w-5 text-right text-xs text-indigo-300 tabular-nums">{index + 1}</span>
              <span data-playlist-title className="min-w-0 flex-1 text-gray-100">{item.title}</span>
              <span className="text-xs text-gray-400 capitalize">{item.kind}</span>
            </li>
          ))}
        </ol>
      )}
      {removed.length > 0 && (
        <details className="text-purple-200">
          <summary className="cursor-pointer">
            {dry || frozen ? "Would remove" : "Removed"} ({count(removed.length, playlist.removed_count)})
          </summary>
          <ul className="mt-1 max-h-48 list-disc space-y-1 overflow-y-auto pl-5">
            {removed.map((title, index) => <li key={index}>{title}</li>)}
          </ul>
        </details>
      )}
      {skipped.length > 0 && (
        <details className="text-yellow-200">
          <summary className="cursor-pointer">Skipped ({count(skipped.length, playlist.skipped_count)})</summary>
          <ul className="mt-1 max-h-48 list-disc space-y-1 overflow-y-auto pl-5">
            {skipped.map((reason, index) => <li key={index}>{reason}</li>)}
          </ul>
        </details>
      )}
    </div>
  );
}

function OutputCard({ node, dry, onShow }: { node: RunNode; dry: boolean; onShow: (outcome: string) => void }) {
  const compare = node.compare;
  return (
    <Card className="output-card min-w-0 p-4">
      <div className="flex min-w-0 items-center gap-2" data-output={node.id}>
        <NodeIcon type={node.type} category="output" className="h-5 w-5" />
        {node.collection_id ? (
          <h3 className="min-w-0 truncate font-semibold text-gray-100">
            <Link to={`/collections/${node.collection_id}`} className="hover:underline">
              {node.summary}
            </Link>
          </h3>
        ) : (
          <h3 className="font-semibold text-gray-100">{node.label}</h3>
        )}
        {!node.facts.length && !node.collection_id && <span className="truncate text-xs text-gray-400">{node.summary}</span>}
      </div>
      {node.facts.length > 0 && <OutputFacts facts={node.facts} />}
      {node.error && node.error !== node.playlist?.frozen && <p className="mt-2 text-sm text-red-300">{node.error}</p>}
      <ul className="mt-3 flex flex-wrap gap-2">
        {node.ports.length ? (
          node.ports.map((port) => {
            const count = (
              <Badge tone={OUTCOME_TONES[port.key] ?? "gray"}>
                {port.count} {outcomeCount(port.key, dry, node.type)}
              </Badge>
            );
            // Playlist counts include individual episodes and removals without a source title.
            return (
              <li key={port.key}>
                {node.type === "playlist" ? <span data-outcome={port.key}>{count}</span> : (
                  <button type="button" onClick={() => onShow(port.key)} className="rounded-full" data-outcome={port.key}>
                    {count}
                  </button>
                )}
              </li>
            );
          })
        ) : !node.playlist && (
          <li className="text-sm text-gray-400">No titles reached it</li>
        )}
      </ul>
      {node.grouped && <GroupedSummary nodeId={node.id} grouped={node.grouped} />}
      {node.playlist && <PlaylistSummary nodeId={node.id} playlist={node.playlist} dry={dry} />}
      {compare && (
        <div className="compare mt-4 border-t border-gray-700 pt-3 text-sm text-gray-300" data-compare={node.id}>
          <p>
            Compared with MDBList{" "}
            {compare.lists.map((list, index) => (
              <span key={list.ref}>
                {index > 0 && ", "}
                {list.run ? (
                  <Link to={`/lists/runs/${list.run}`} title={list.ref} className="text-indigo-300 hover:underline">
                    {list.name ?? list.ref}
                  </Link>
                ) : (
                  <span title={list.ref}>{list.name ?? list.ref}</span>
                )}
                {list.error && <span className="text-red-300"> ({list.error})</span>}
              </span>
            ))}
            : <span className="font-semibold text-gray-100" data-both={compare.both}>{compare.both}</span> in both
          </p>
          {compare.flow_only.length > 0 && (
            <div className="mt-2" data-flow-only={compare.flow_only.length}>
              <p className="text-xs font-semibold text-gray-400">Only in the flow ({compare.flow_only.length})</p>
              <MediaPills media={compare.flow_only} />
            </div>
          )}
          {compare.list_only.length > 0 && (
            <div className="mt-2" data-list-only={compare.list_only.length}>
              <p className="text-xs font-semibold text-gray-400">Only in the list ({compare.list_only.length})</p>
              <MediaPills media={compare.list_only} />
            </div>
          )}
          {!compare.flow_only.length && !compare.list_only.length && <p className="mt-1 text-xs text-green-300">Same titles</p>}
        </div>
      )}
    </Card>
  );
}

function NodeList({ nodes, dry }: { nodes: RunNode[]; dry: boolean }) {
  return (
    <Card className="divide-y divide-gray-700">
      {nodes.map((node) => (
        <div key={node.id} className="run-node flex flex-col gap-1 px-4 py-3 sm:flex-row sm:items-center sm:gap-4" data-node={node.id}>
          <div className="flex min-w-0 flex-1 items-center gap-2">
            <NodeIcon type={node.type} category={node.category} />
            <span className="font-medium text-gray-100">{node.label}</span>
            <span className="truncate text-sm text-gray-400">{node.summary}</span>
          </div>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-gray-400 sm:justify-end">
            {node.category === "source" ? (
              <>
                {node.error ? (
                  <span className="text-red-300">{node.error}</span>
                ) : (
                  node.entries && (
                    <span>
                      <span className="font-semibold text-gray-100">{node.entries.matched ?? 0}</span> of {node.count_in} matched
                      {(node.entries.uncertain ?? 0) + (node.entries.failed ?? 0) > 0 && `, ${(node.entries.uncertain ?? 0) + (node.entries.failed ?? 0)} unresolved`}
                      {(node.entries.excluded ?? 0) > 0 && `, ${node.entries.excluded} excluded`}
                    </span>
                  )
                )}
                {node.run && (
                  <Link to={`/lists/runs/${node.run}`} className="text-indigo-300 hover:underline">
                    Match log
                  </Link>
                )}
              </>
            ) : (
              <>
                <span>
                  <span className="font-semibold text-gray-100">{node.count_in}</span> in
                </span>
                {node.ports.map((port) => (
                  <span key={port.key}>
                    {node.category === "output" ? outcomeLabel(port.key, dry, node.type) : port.label}{" "}
                    <span className="font-semibold text-gray-100">{port.count}</span>
                  </span>
                ))}
                {(node.entries?.failed ?? 0) > 0 && (
                  <span className="text-yellow-200" data-unread={node.entries?.failed}>
                    Not read <span className="font-semibold">{node.entries?.failed}</span>
                  </span>
                )}
              </>
            )}
          </div>
        </div>
      ))}
    </Card>
  );
}

/** Where the title comes from: its lists side by side, each filter after the one before. */
function Path({ steps }: { steps: Step[] }) {
  return (
    <p className="mt-1 flex flex-wrap items-center gap-x-1 gap-y-0.5 text-xs text-gray-400">
      {steps.map((step, index) => (
        <span key={step.node} className={`inline-flex items-center gap-1 ${steps[index + 1]?.category === "source" ? "mr-2" : ""}`}>
          {step.category === "source" ? (
            <NodeIcon type={step.type} category="source" className="h-3.5 w-3.5" />
          ) : (
            index > 0 && <ChevronRightIcon className="h-3.5 w-3.5 text-gray-600" aria-hidden="true" />
          )}
          <span className={step.port === "no_match" || step.port === null ? "text-gray-500" : ""}>{stepText(step)}</span>
        </span>
      ))}
    </p>
  );
}

/** What happens to the title: each state once, then the outputs it holds for (named if the flow has several) and why. */
function Outcomes({ steps, dry, named }: { steps: Step[]; dry: boolean; named: boolean }) {
  const states = new Map<string, Step[]>();
  for (const step of steps) {
    const label = outcomeLabel(step.port ?? "", dry, step.type);
    states.set(label, [...(states.get(label) ?? []), step]);
  }
  return (
    <ul className="mt-2 space-y-1 xl:mt-0 xl:w-[38%] xl:shrink-0">
      {[...states].map(([label, outputs]) => {
        const port = outputs[0].port ?? "";
        return (
          <li key={label} className="flex items-start gap-2 text-xs leading-[22px]" data-outcome={port}>
            <span className="shrink-0 sm:w-[7.25rem]">
              <Badge tone={OUTCOME_TONES[port] ?? "gray"} title={port === "missing" && !dry ? "Goes in once it is in Plex" : undefined}>
                {label}
              </Badge>
            </span>
            <div className="min-w-0">
              {outputs.map((step) => (
                <p key={step.node} className="flex flex-wrap items-center gap-x-2">
                  {named && (
                    <span className="inline-flex min-w-0 items-start gap-1.5 text-gray-200">
                      <NodeIcon type={step.type} category="output" className="mt-1 h-3.5 w-3.5" />
                      {step.label}
                    </span>
                  )}
                  {step.detail && <span className="text-gray-400">{step.detail}</span>}
                </p>
              ))}
            </div>
          </li>
        );
      })}
    </ul>
  );
}

const LEFT_OUT = ["missing", "skipped"];

function TitleRow({ row, dry, named }: { row: Row; dry: boolean; named: boolean }) {
  const media = row.media;
  const leftOut = row.outcomes.every((step) => LEFT_OUT.includes(step.port ?? ""));
  return (
    <div className="flow-title flex gap-3 px-4 py-3" data-title={media.title}>
      <img
        src={media.poster ?? POSTER_FALLBACK}
        alt=""
        loading="lazy"
        className={`h-[60px] w-10 shrink-0 rounded bg-gray-700 object-cover ${leftOut ? "opacity-50 grayscale" : ""}`}
      />
      <div className="min-w-0 flex-1 xl:flex xl:items-center xl:gap-6">
        <div className="min-w-0 xl:flex-1">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <KindIcon kind={media.kind} />
            <span className="font-semibold text-gray-100">{media.title}</span>
            {media.year && <span className="text-sm text-gray-400">{media.year}</span>}
            <Ratings media={media} />
          </div>
          <Path steps={row.steps.filter((step) => step.category !== "output")} />
        </div>
        {row.outcomes.length > 0 && <Outcomes steps={row.outcomes} dry={dry} named={named} />}
      </div>
    </div>
  );
}

const SHOW: { key: string; label: (dry: boolean, outputType?: string) => string }[] = [
  { key: "all", label: () => "All" },
  { key: "added", label: (dry) => outcomeLabel("added", dry) },
  { key: "tagged", label: (dry) => outcomeLabel("tagged", dry) },
  { key: "queued", label: (dry) => outcomeLabel("queued", dry) },
  { key: "removed", label: (dry) => outcomeLabel("removed", dry) },
  { key: "moved", label: (dry) => outcomeLabel("moved", dry) },
  { key: "present", label: (dry, outputType) => outcomeLabel("present", dry, outputType) },
  { key: "missing", label: (dry) => outcomeLabel("missing", dry) },
  { key: "skipped", label: () => "Skipped" },
  { key: "failed", label: () => "Failed" },
  { key: "filtered", label: () => "Filtered out" },
];

function Titles({ run, show, setShow }: { run: FlowRunDetail; show: string; setShow: (show: string) => void }) {
  const [q, setQ] = useState("");
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(1);
  const titles = useFlowRunTitles(run.id, { show, q: query, page }, run.status !== "running");
  useEffect(() => setPage(1), [show]);
  const counts = titles.data?.counts ?? {};
  const outputs = run.nodes.filter((node) => node.category === "output");
  const outputType = outputs.every((node) => node.type === outputs[0].type) ? outputs[0]?.type : undefined;
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setQuery(q);
    setPage(1);
  };
  return (
    <>
      <div className="flex flex-col gap-3 lg:flex-row lg:items-end lg:justify-between">
        <Tabs
          label="Titles"
          items={SHOW.filter((entry) => entry.key === "all" || entry.key === show || counts[entry.key]).map((entry) => ({
            key: entry.key,
            label: entry.label(run.dry_run, outputType),
            active: entry.key === show,
            count: counts[entry.key],
            onClick: () => {
              setShow(entry.key);
              setPage(1);
            },
          }))}
        />
        <form role="search" onSubmit={submit} className="lg:w-64">
          <input type="search" className="field-input" placeholder="Title" aria-label="Filter by title" value={q} onChange={(event) => setQ(event.target.value)} />
        </form>
      </div>
      <div className="mt-4">
        {titles.isPending ? (
          <Loading />
        ) : titles.error || !titles.data ? (
          <Notice tone="red">{titles.error?.message ?? "Cannot load the titles"}</Notice>
        ) : titles.data.rows.length ? (
          <Card className="divide-y divide-gray-700">
            {titles.data.rows.map((row) => (
              <TitleRow key={row.media.id} row={row} dry={run.dry_run} named={outputs.length > 1} />
            ))}
          </Card>
        ) : (
          <Empty title="No titles" />
        )}
        {titles.data && <Pager page={titles.data.page} pages={titles.data.pages} onPage={setPage} />}
      </div>
    </>
  );
}

/** Mirrors that kept everything, because the result had fewer than half of their titles. */
function HeldMirrors({ run, onRemove }: { run: FlowRunDetail; onRemove: () => void }) {
  if (!run.held.length) return null;
  return (
    <div className="mt-3 space-y-2 border-t border-yellow-500/30 pt-3">
      {run.held.map((mirror) => (
        <details key={mirror.key} data-held={mirror.title}>
          <summary className="cursor-pointer">
            {mirror.title}: {plural(mirror.count, "title", "titles")} would leave
          </summary>
          <p className="mt-1 max-h-48 overflow-y-auto pl-4 text-xs text-yellow-100/80 [overflow-wrap:anywhere]">
            {mirror.leaving.join(", ")}
            {mirror.count > mirror.leaving.length && ` and ${mirror.count - mirror.leaving.length} more`}
          </p>
        </details>
      ))}
      {run.can_release && (
        <Button size="sm" onClick={onRemove} data-action="remove-held">
          Remove these titles
        </Button>
      )}
    </div>
  );
}

export function FlowRun() {
  const { id = "" } = useParams();
  const runId = Number(id);
  const { data: run, isPending, error } = useFlowRun(runId);
  const { data: status } = useStatus();
  const [show, setShow] = useState("all");
  const runJob = useRunJob();
  const { confirm } = useDialogs();
  const navigate = useNavigate();
  useTitle(run ? `${run.flow_name}: run` : "Run");

  if (isPending) return <Loading />;
  if (error || !run) return <Notice tone="red">{error?.message ?? "Run not found"}</Notice>;

  const start = async (body: Schemas["FlowRunBody"], label: string) => {
    const job = await runJob(() => unwrap(api.POST("/api/flows/{flow_id}/run", { params: { path: { flow_id: run.flow_id } }, body })), label);
    const next = job?.result?.run;
    if (next) navigate(`/flows/runs/${next}`);
  };
  const again = () => start({ dry_run: run.dry_run }, run.dry_run ? "Dry run…" : "Running…");
  const removeHeld = async () => {
    const ok = await confirm({
      title: "Remove these titles?",
      body: `The flow runs again and removes what is no longer in its result from ${joinAnd(run.held.map((mirror) => mirror.title))}.`,
      confirm: "Remove",
      danger: true,
    });
    if (ok) await start({ release: run.id }, "Running…");
  };
  const outputs = run.nodes.filter((node) => node.category === "output");
  const job = status?.jobs.find((entry) => entry.kind === "flow" && entry.status === "running"); // flows run one by one
  const cancel = () => runJob(() => unwrap(api.POST("/api/jobs/{job_id}/cancel", { params: { path: { job_id: job!.id } } })), "Cancelling…");

  return (
    <>
      <PageHeader
        title={run.flow_name}
        subtitle={
          <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <ModeBadge dryRun={run.dry_run} />
            <RunStatus run={run} />
            <span>
              {triggerLabel(run.trigger)}, {timeAgo(run.started_at)}
            </span>
            {!run.current && <span className="text-yellow-200">The flow has changed since</span>}
          </span>
        }
        actions={
          <>
            {run.previous && (
              <ButtonLink to={`/flows/runs/${run.previous}`} variant="ghost">
                Previous run
              </ButtonLink>
            )}
            {run.next && (
              <ButtonLink to={`/flows/runs/${run.next}`} variant="ghost">
                Next run
              </ButtonLink>
            )}
            <ButtonLink to={`/flows/${run.flow_id}`}>Edit flow</ButtonLink>
            {run.status === "running" ? (
              <Button onClick={() => void cancel()} disabled={!job} data-action="cancel">
                Cancel
              </Button>
            ) : (
              <Button icon={<ArrowPathIcon className="h-4 w-4" />} onClick={() => void again()} data-action="again">
                {run.dry_run ? "Dry run again" : "Run again"}
              </Button>
            )}
          </>
        }
      />
      {run.status === "running" && <Loading text={job?.message || "Running…"} />}
      {run.error && <Notice tone="red">{run.error}</Notice>}
      {run.notes.length > 0 && (
        <Notice>
          <ul className="run-notes space-y-1">
            {run.notes.map((note) => (
              <li key={note}>{note}</li>
            ))}
          </ul>
          <HeldMirrors run={run} onRemove={() => void removeHeld()} />
        </Notice>
      )}
      {outputs.length > 0 && run.status !== "running" && (
        <div className="mt-6 grid gap-4 xl:grid-cols-2">
          {outputs.map((node) => (
            <OutputCard
              key={node.id}
              node={node}
              dry={run.dry_run}
              onShow={(outcome) => {
                setShow(outcome);
                document.getElementById("run-titles")?.scrollIntoView({ behavior: "smooth", block: "start" });
              }}
            />
          ))}
        </div>
      )}
      {run.status !== "running" && run.titles > 0 && (
        <Section title={plural(run.titles, "title", "titles")} id="run-titles">
          <Titles run={run} show={show} setShow={setShow} />
        </Section>
      )}
      {run.nodes.length > 0 && run.status !== "running" && (
        <Section title="Nodes" id="run-nodes">
          <NodeList nodes={run.nodes} dry={run.dry_run} />
        </Section>
      )}
    </>
  );
}
