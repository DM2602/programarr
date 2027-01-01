/** Formatting for times, seasons and counts. Times are Unix seconds from the API. */

const timeFormat = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit" });
const dateFormat = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric" });

function sameDay(a: Date, b: Date): boolean {
  return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
}

/** The browser's date as YYYY-MM-DD, as air dates are written. */
export function localDay(date: Date = new Date()): string {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

/** A day such as an air date (YYYY-MM-DD): "3 Jan 2027". */
export function longDay(date: string): string {
  return dateFormat.format(new Date(`${date}T00:00:00`));
}

export function timeAgo(seconds: number | null | undefined): string {
  if (!seconds) return "never";
  const then = new Date(seconds * 1000);
  const now = new Date();
  const diff = (now.getTime() - then.getTime()) / 1000;
  if (diff < 60) return "just now";
  if (diff < 3600) return `${Math.floor(diff / 60)} min ago`;
  if (sameDay(then, now)) return `today ${timeFormat.format(then)}`;
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  if (sameDay(then, yesterday)) return `yesterday ${timeFormat.format(then)}`;
  return `${dateFormat.format(then)} ${timeFormat.format(then)}`;
}

/** A time to come: "in 25 min", "today 18:00", "tomorrow 06:00", "28 Nov 2026 06:00". */
export function timeUntil(seconds: number | null | undefined): string {
  if (!seconds) return "";
  const then = new Date(seconds * 1000);
  const now = new Date();
  const diff = (then.getTime() - now.getTime()) / 1000;
  if (diff < 60) return "now";
  if (diff < 3600) return `in ${Math.round(diff / 60)} min`;
  if (sameDay(then, now)) return `today ${timeFormat.format(then)}`;
  const tomorrow = new Date(now);
  tomorrow.setDate(now.getDate() + 1);
  if (sameDay(then, tomorrow)) return `tomorrow ${timeFormat.format(then)}`;
  return `${dateFormat.format(then)} ${timeFormat.format(then)}`;
}

/** A point in time to tell apart from others: "28 Nov 2026 03:00". */
export function dateTime(seconds: number): string {
  const date = new Date(seconds * 1000);
  return `${dateFormat.format(date)} ${timeFormat.format(date)}`;
}

export function dateOnly(seconds: number | null | undefined): string {
  return seconds ? dateFormat.format(new Date(seconds * 1000)) : "";
}

export function seasonLabel(n: number | null | undefined): string {
  if (n === null || n === undefined) return "Show";
  return n === 0 ? "Specials" : `Season ${n}`;
}

export function seasonShort(n: number): string {
  return n === 0 ? "Sp" : String(n);
}

export function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** "A", "A and B", "A, B and C". */
export function joinAnd(items: string[]): string {
  if (items.length < 2) return items.join("");
  return `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

export function fileSize(bytes: number): string {
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(bytes < 10 * 1024 ** 2 ? 1 : 0)} MB`;
  return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
}

/** Caption under a set image: "Show", "Movie", "S2", "Specials". */
export function imageCaption(image: { kind: string | null; season: number | null }): string {
  if (image.kind === "season" && image.season === null) return "Season ?"; // MediUX no longer knows its number
  if (image.kind === "season") return image.season === 0 ? "Specials" : `S${image.season}`;
  if (image.kind === "show") return "Show";
  if (image.kind === "movie") return "Movie";
  return "";
}

export function hostOf(url: string): string {
  try {
    return new URL(url).hostname;
  } catch {
    return url;
  }
}

/** Returns the trimmed URL only when it parses as http: or https:, else null. */
export function safeHttpUrl(url: string | null | undefined): string | null {
  const text = (url ?? "").trim();
  if (!text) return null;
  try {
    const parsed = new URL(text);
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? text : null;
  } catch {
    return null;
  }
}

/** True when both are valid http(s) URLs with the same origin (scheme, host, port). */
export function sameOrigin(first: string | null | undefined, second: string | null | undefined): boolean {
  const a = safeHttpUrl(first);
  const b = safeHttpUrl(second);
  if (!a || !b) return false;
  try {
    return new URL(a).origin === new URL(b).origin;
  } catch {
    return false;
  }
}
