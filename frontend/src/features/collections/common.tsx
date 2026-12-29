import { siRadarr, siSonarr } from "simple-icons";
import type { Schemas } from "../../api/client";
import { BrandIcon } from "../../components/BrandIcon";
import { Badge, Notice } from "../../components/ui";

export type Collection = Schemas["CollectionBrief"];
export type CollectionDetail = Schemas["CollectionDetail"];
export type PlayState = NonNullable<Collection["play_state"]>;
type SmartPreview = Schemas["SmartPreviewResponse"];

export const SYNC_LABELS: Record<Collection["sync_mode"], string> = { mirror: "Mirror", append: "Append" };
export const ORDER_LABELS: Record<Collection["item_order"], string> = { list: "List order", release: "Release date", alpha: "Title" };
export const SERVICE_LABELS = { radarr: "Radarr", sonarr: "Sonarr" } as const;

/** Whose watch status the rule of a smart collection uses. */
export const PLAY_STATE_LABEL = "Watch status of";
export const PLAY_STATES: Record<PlayState, { label: string; hint: string }> = {
  server: { label: "Server account", hint: "Everyone sees the same titles." },
  viewer: { label: "Current viewer", hint: "Each viewer sees titles by their own watch status." },
};

/** Previews are always read with the configured account, also where Plex filters for each viewer. */
export function PreviewAccount({ preview }: { preview: SmartPreview }) {
  return (
    <span className="text-gray-400" data-testid="smart-preview-account">
      View of the configured account{preview.account ? ` (${preview.account})` : ""} on {preview.server ?? "Plex"}
      {preview.play_state === "viewer" ? ". Other viewers can see other titles." : ""}
    </span>
  );
}

/** Says so when Plex uses something else than what was saved, or does not tell. Not for a preview from before a save. */
export function PlayStateNotice({ preview, collection }: { preview: SmartPreview; collection: Collection | null }) {
  if (!collection?.play_state || preview.play_state === collection.play_state) return null;
  const name = (value: PlayState) => PLAY_STATES[value].label.toLowerCase();
  return (
    <Notice tone="yellow">
      {preview.play_state
        ? `Plex uses the watch status of the ${name(preview.play_state)}, not of the ${name(collection.play_state)} as saved. Edit and save the collection to correct this.`
        : "Plex did not say whose watch status it uses."}
    </Notice>
  );
}

/** Where the collection stands: smart, kept by a live flow, a dry run, or no flow any more. */
export function CollectionState({ collection }: { collection: Collection }) {
  if (collection.smart) {
    if (!collection.plex_key) {
      return (
        <Badge tone="yellow" title="Creation in Plex is pending retry">
          Pending
        </Badge>
      );
    }
    return (
      <Badge tone="indigo" title="Managed directly by Plex smart rules">
        Smart
      </Badge>
    );
  }
  if (!collection.in_flow) {
    return (
      <Badge tone="yellow" title="Output removed from its flow, still in Plex">
        No flow
      </Badge>
    );
  }
  if (!collection.live) {
    return (
      <Badge tone="gray" title="Dry run: Plex stays as it is">
        Dry run
      </Badge>
    );
  }
  if (!collection.plex_key) return <Badge tone="gray">Not in Plex yet</Badge>;
  return null;
}

export function ServiceBadge({ service }: { service: "radarr" | "sonarr" | null | undefined }) {
  if (!service) return null;
  return (
    <Badge tone="gray" icon={<BrandIcon icon={service === "radarr" ? siRadarr : siSonarr} className="h-3.5 w-3.5" />}>
      {SERVICE_LABELS[service]}
    </Badge>
  );
}
