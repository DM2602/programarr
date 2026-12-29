import { ArrowTopRightOnSquareIcon } from "@heroicons/react/24/outline";
import type { Schemas } from "../../api/client";
import { Button, ExternalButton } from "../../components/Button";
import { timeAgo } from "../../lib/format";

/** The set a title or a franchise is linked to, and what can be done with it. */
export function LinkedSet({ binding, done, onPick, onCheck, onUnlink, testId = "linked-set", heading: Heading = "h2" }: {
  binding: Schemas["BindingView"];
  done?: string; // why the set is no longer checked
  onPick: () => void;
  onCheck: () => void;
  onUnlink: () => void;
  testId?: string;
  heading?: "h2" | "h3";
}) {
  const gone = binding.state === "gone";
  return (
    <>
      <p className="text-xs font-semibold text-gray-400">Linked set</p>
      <Heading className="mt-1 font-bold text-gray-100" data-testid={testId}>
        {binding.set_title}
      </Heading>
      <p className="mt-1 text-sm text-gray-300">
        {binding.designer}, {binding.source_label}
      </p>
      <p className="mt-1 text-sm text-gray-400">
        {gone ? <span className="font-semibold text-red-300">The set is no longer available.</span> : (done ?? `Checked ${timeAgo(binding.checked_at)}.`)}
      </p>
      {binding.note && !gone && <p className="mt-1 text-sm text-amber-300">{binding.note}</p>}
      <div className="mt-4 flex flex-wrap gap-2">
        <Button size="sm" variant="primary" onClick={onPick}>
          Change set
        </Button>
        <Button size="sm" onClick={onCheck}>
          Check set
        </Button>
        {binding.set_url && (
          <ExternalButton href={binding.set_url} icon={<ArrowTopRightOnSquareIcon className="h-4 w-4" />}>
            {binding.source_label}
          </ExternalButton>
        )}
        <Button size="sm" variant="ghost" onClick={onUnlink}>
          Unlink
        </Button>
      </div>
    </>
  );
}
