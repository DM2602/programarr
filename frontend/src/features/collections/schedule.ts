import type { Schemas } from "../../api/client";

export type CollectionSchedule = Schemas["CollectionSchedule"];
export type DateRange = Schemas["DateRange"];

export const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
export const MONTH_DAYS = [31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
export const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

/** 'MM-DD' as '1 Dec'. */
export function dayText(value: string): string {
  const [month, day] = value.split("-").map(Number);
  return `${day} ${MONTHS[month - 1] ?? "?"}`;
}

/** An ISO date as '1 Dec'. */
export function isoDayText(value: string): string {
  return dayText(value.slice(5));
}

function daysText(days: number[]): string {
  if (!days.length) return "";
  // Runs of three or more weekdays read as a span: Fri–Sun.
  const parts: string[] = [];
  let start = 0;
  for (let index = 1; index <= days.length; index++) {
    if (index < days.length && days[index] === days[index - 1] + 1) continue;
    const run = days.slice(start, index);
    parts.push(run.length >= 3 ? `${WEEKDAYS[run[0] - 1]}–${WEEKDAYS[run[run.length - 1] - 1]}` : run.map((day) => WEEKDAYS[day - 1]).join(", "));
    start = index;
  }
  return parts.join(", ");
}

/** '1 Dec – 26 Dec, Fri–Sun' */
export function scheduleText(schedule: Pick<CollectionSchedule, "dates" | "days">): string {
  const dates = schedule.dates.map((range) => `${dayText(range.start)} – ${dayText(range.end)}`).join(", ");
  return [dates, daysText(schedule.days)].filter(Boolean).join(", ") || "Every day";
}

/** Shown now and until when, or hidden and from when. */
export function scheduleState(schedule: CollectionSchedule): string {
  if (schedule.active) return schedule.next_change ? `Shown, hidden from ${isoDayText(schedule.next_change)}` : "Shown";
  return schedule.next_change ? `Hidden, shown from ${isoDayText(schedule.next_change)}` : "Hidden";
}
