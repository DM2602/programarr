import { useScheduleCheck } from "../../api/queries";
import { timeUntil } from "../../lib/format";

function scheduleMode(value: string | null): "manual" | "interval" | "cron" {
  if (!value) return "manual";
  return value.startsWith("every:") ? "interval" : "cron";
}

/** A flow's schedule or a library's rotation: never, an interval or cron, with the next time. */
export function ScheduleField({ id = "flow-schedule", label = "Schedule", never = "Manual", value, onChange }: {
  id?: string;
  label?: string;
  never?: string;
  value: string | null;
  onChange: (value: string | null) => void;
}) {
  const mode = scheduleMode(value);
  const match = value ? /^every:(\d+)([mhd])$/.exec(value) : null;
  const [amount, unit] = match ? [match[1], match[2]] : ["6", "h"];
  const check = useScheduleCheck(value ?? "", !!value);
  return (
    <div className="space-y-2">
      <label htmlFor={id} className="block text-xs font-semibold text-gray-400">
        {label}
      </label>
      <select
        id={id}
        className="field-input"
        value={mode}
        onChange={(event) => onChange(event.target.value === "manual" ? null : event.target.value === "interval" ? "every:6h" : "0 6 * * *")}
      >
        <option value="manual">{never}</option>
        <option value="interval">Interval</option>
        <option value="cron">Cron</option>
      </select>
      {mode === "interval" && (
        <div className="flex items-center gap-2">
          <span className="text-sm text-gray-300">Every</span>
          <input
            type="number"
            min={1}
            className="field-input max-w-20"
            value={amount}
            aria-label="Interval"
            onChange={(event) => onChange(`every:${event.target.value || "1"}${unit}`)}
          />
          <select className="field-input max-w-28" value={unit} aria-label="Unit" onChange={(event) => onChange(`every:${amount}${event.target.value}`)}>
            <option value="m">minutes</option>
            <option value="h">hours</option>
            <option value="d">days</option>
          </select>
        </div>
      )}
      {mode === "cron" && (
        <input
          className="field-input font-mono"
          value={value ?? ""}
          aria-label="Cron"
          placeholder="0 6 * * *"
          onChange={(event) => onChange(event.target.value)}
          spellCheck={false}
        />
      )}
      {value && check.data && (
        <p className={`text-xs ${check.data.ok ? "text-gray-400" : "text-red-300"}`} data-schedule-check>
          {check.data.ok ? `${check.data.text}, next ${timeUntil(check.data.next_run_at)}` : check.data.message}
        </p>
      )}
    </div>
  );
}
