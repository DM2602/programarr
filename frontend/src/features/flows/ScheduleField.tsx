import { useState } from "react";
import { useScheduleCheck } from "../../api/queries";
import { timeUntil } from "../../lib/format";

type Mode = "manual" | "interval" | "cron";

function scheduleMode(value: string | null): Mode {
  if (!value) return "manual";
  return value.startsWith("every:") ? "interval" : "cron";
}

const MIN_MINUTES = 15; // the shortest interval the server takes

/** A flow's schedule or a library's rotation: never, an interval or cron, with the next time. */
export function ScheduleField({ id = "flow-schedule", label = "Schedule", never = "Manual", value, onChange }: {
  id?: string;
  label?: string;
  never?: string;
  value: string | null;
  onChange: (value: string | null) => void;
}) {
  // The mode is kept apart from the value: an emptied cron line stays a cron line while typing.
  const [mode, setMode] = useState<Mode>(() => scheduleMode(value));
  const [shown, setShown] = useState(value);
  if (value !== shown) {
    setShown(value);
    if (value === null || value) setMode(scheduleMode(value));
  }
  const match = value ? /^every:(\d+)([mhd])$/.exec(value) : null;
  const [amount, unit] = match ? [match[1], match[2]] : ["6", "h"];
  const check = useScheduleCheck(value ?? "", !!value);
  const choose = (next: Mode) => {
    setMode(next);
    onChange(next === "manual" ? null : next === "interval" ? "every:6h" : "0 6 * * *");
  };
  return (
    <div className="space-y-2">
      <label htmlFor={id} className="block text-xs font-semibold text-gray-400">
        {label}
      </label>
      <select
        id={id}
        className="field-input"
        value={mode}
        onChange={(event) => choose(event.target.value as Mode)}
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
            min={unit === "m" ? MIN_MINUTES : 1}
            className="field-input max-w-20"
            value={amount}
            aria-label="Interval"
            onChange={(event) => onChange(`every:${event.target.value || "1"}${unit}`)}
          />
          <select
            className="field-input max-w-28"
            value={unit}
            aria-label="Unit"
            onChange={(event) => {
              const next = event.target.value;
              onChange(`every:${next === "m" ? Math.max(Number(amount), MIN_MINUTES) : amount}${next}`);
            }}
          >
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
