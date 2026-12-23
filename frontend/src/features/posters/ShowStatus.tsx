import { PlayCircleIcon, QuestionMarkCircleIcon, StopCircleIcon } from "@heroicons/react/20/solid";
import { Badge, type Tone } from "../../components/ui";

const STATUS: Record<string, { label: string; tone: Tone; Icon: typeof PlayCircleIcon }> = {
  ended: { label: "Ended", tone: "gray", Icon: StopCircleIcon },
  running: { label: "Running", tone: "blue", Icon: PlayCircleIcon },
  unknown: { label: "Unknown", tone: "dark", Icon: QuestionMarkCircleIcon },
};

export const SHOW_STATUS = [{ value: "", label: "All" }, ...Object.entries(STATUS).map(([value, { label }]) => ({ value, label }))];

/** Whether new seasons can come, as TMDB or TVmaze know it. Without the icon it fits on a small poster next to a flag. */
export function ShowStatus({ status, icon = true }: { status: string | null | undefined; icon?: boolean }) {
  const { label, tone, Icon } = STATUS[status ?? ""] ?? STATUS.unknown;
  return (
    <Badge tone={tone} title="Show status" icon={icon && <Icon className="h-3.5 w-3.5" aria-hidden="true" />}>
      {label}
    </Badge>
  );
}
