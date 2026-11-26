/**
 * Time. Every timestamp the API returns is ISO-8601 UTC with microsecond precision
 * and a `+00:00` offset — `"2026-08-14T11:47:56.514419+00:00"`. The team and the
 * cron both run on IST (UTC+5:30), so an unconverted timestamp reads 5½ hours early
 * and looks like the pipeline is running before anybody arrives.
 *
 * Everything that renders a time goes through here.
 */

export const IST_TIME_ZONE = "Asia/Kolkata";

/**
 * Six fractional digits are legal ISO-8601 and every current engine truncates them
 * correctly — but older Safari and some polyfills return Invalid Date, and the whole
 * board would then read "—". Trimming to milliseconds before parsing costs nothing
 * and removes the class of bug.
 */
export function parseApiDate(value: string | null | undefined): Date | null {
  if (!value) return null;
  const trimmed = value.replace(/(\.\d{3})\d+/, "$1");
  const date = new Date(trimmed);
  return Number.isNaN(date.getTime()) ? null : date;
}

const IST_FULL = new Intl.DateTimeFormat("en-GB", {
  timeZone: IST_TIME_ZONE,
  day: "2-digit",
  month: "short",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

const IST_SHORT = new Intl.DateTimeFormat("en-GB", {
  timeZone: IST_TIME_ZONE,
  day: "2-digit",
  month: "short",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

const IST_CLOCK = new Intl.DateTimeFormat("en-GB", {
  timeZone: IST_TIME_ZONE,
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

/** `14 Aug 2026, 17:17:56 IST` — the labelled absolute form for detail views. */
export function formatIst(value: string | Date | null | undefined): string {
  const date = value instanceof Date ? value : parseApiDate(value);
  if (!date) return "—";
  return `${IST_FULL.format(date).replace(",", "")} IST`;
}

/** `14 Aug, 17:17 IST` — for table cells, where the year is noise. */
export function formatIstShort(value: string | Date | null | undefined): string {
  const date = value instanceof Date ? value : parseApiDate(value);
  if (!date) return "—";
  return `${IST_SHORT.format(date).replace(",", "")} IST`;
}

/** `11:20 IST` — just the clock, for the stale-activity sentence. */
export function formatIstClock(value: string | Date | null | undefined): string {
  const date = value instanceof Date ? value : parseApiDate(value);
  if (!date) return "—";
  return `${IST_CLOCK.format(date)} IST`;
}

const IST_DAY = new Intl.DateTimeFormat("en-GB", {
  timeZone: IST_TIME_ZONE,
  day: "numeric",
  month: "short",
  year: "numeric",
});

const IST_DAY_KEY = new Intl.DateTimeFormat("en-CA", {
  timeZone: IST_TIME_ZONE,
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});

/** `2026-09-30` — the IST calendar day, for grouping. Empty when unparseable. */
export function istDayKey(value: string | Date | null | undefined): string {
  const date = value instanceof Date ? value : parseApiDate(value);
  return date ? IST_DAY_KEY.format(date) : "";
}

/**
 * `Today · 30 Sept 2026`, `Yesterday · 29 Sept 2026`, else `28 Sept 2026` — a day
 * heading in IST, so a thread decided at 01:00 IST sits under the day the team saw.
 */
export function formatIstDay(
  value: string | Date | null | undefined,
  now: Date = new Date(),
): string {
  const date = value instanceof Date ? value : parseApiDate(value);
  if (!date) return "—";
  const day = IST_DAY.format(date);
  const key = IST_DAY_KEY.format(date);
  if (key === IST_DAY_KEY.format(now)) return `Today · ${day}`;
  if (key === IST_DAY_KEY.format(new Date(now.getTime() - 24 * 60 * 60 * 1000))) {
    return `Yesterday · ${day}`;
  }
  return day;
}

/** The UTC value verbatim, shown alongside IST so nobody has to trust the conversion. */
export function formatUtc(value: string | Date | null | undefined): string {
  const date = value instanceof Date ? value : parseApiDate(value);
  if (!date) return "—";
  return `${date.toISOString().replace("T", " ").replace(/\.\d+Z$/, "")} UTC`;
}

const MINUTE = 60_000;
/** IST is UTC+05:30 all year; India keeps no daylight saving. */
const IST_OFFSET_MS = 330 * MINUTE;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

/** `4 min ago` — for feeds. Never the only form on screen; the absolute is on hover. */
export function formatRelative(
  value: string | Date | null | undefined,
  now: Date = new Date(),
): string {
  const date = value instanceof Date ? value : parseApiDate(value);
  if (!date) return "—";

  const delta = now.getTime() - date.getTime();
  if (delta < 0) return "just now";
  if (delta < MINUTE) return "just now";
  if (delta < HOUR) return `${Math.floor(delta / MINUTE)} min ago`;
  if (delta < DAY) {
    const hours = Math.floor(delta / HOUR);
    return hours === 1 ? "1 hour ago" : `${hours} hours ago`;
  }
  const days = Math.floor(delta / DAY);
  return days === 1 ? "1 day ago" : `${days} days ago`;
}

/** Minutes elapsed since a timestamp; null when there is no timestamp to measure from. */
export function minutesSince(
  value: string | Date | null | undefined,
  now: Date = new Date(),
): number | null {
  const date = value instanceof Date ? value : parseApiDate(value);
  if (!date) return null;
  return (now.getTime() - date.getTime()) / MINUTE;
}

/**
 * The IST hour, as a fractional number — 09:30 IST is 9.5. Derived from the UTC
 * clock rather than the browser's own zone, because an engineer on a laptop set to
 * another zone must still see the same working-hours judgement the cron makes.
 */
export function istHour(now: Date = new Date()): number {
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: IST_TIME_ZONE,
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).formatToParts(now);

  const hour = Number(parts.find((part) => part.type === "hour")?.value ?? "0");
  const minute = Number(parts.find((part) => part.type === "minute")?.value ?? "0");
  return hour + minute / 60;
}

/** The cron window: hourly, 09:00–19:00 IST, every day. */
export const WORK_HOURS_START_IST = 9;
export const WORK_HOURS_END_IST = 19;

export function insideWorkingHours(now: Date = new Date()): boolean {
  const hour = istHour(now);
  return hour >= WORK_HOURS_START_IST && hour < WORK_HOURS_END_IST;
}

const ISO_DAY = /^(\d{4})-(\d{2})-(\d{2})$/;

function utcIso(ms: number, fraction: string): string {
  return `${new Date(ms).toISOString().slice(0, 19)}${fraction}+00:00`;
}

/**
 * An IST calendar day picked in a date input, as the inclusive UTC bounds the
 * API compares against.
 *
 * The API compares `created_at` as a **string** against whatever it is given, and
 * stores `isoformat()` with `+00:00`. A bare `2026-09-23` sorts before every
 * timestamp on that day, so "created before the 23rd" dropped the whole 23rd, a
 * one-day range always came back empty, and the day was a UTC day rather than the
 * IST day the table shows. The bounds are written in the stored format, so the
 * string comparison is also the time comparison. Anything that is not a bare day
 * passes through untouched.
 */
export function istDayBounds(day: string): { start: string; end: string } | null {
  const match = ISO_DAY.exec(day);
  if (!match) return null;
  const [, y, m, d] = match;
  const startMs = Date.UTC(Number(y), Number(m) - 1, Number(d)) - IST_OFFSET_MS;
  return {
    start: utcIso(startMs, ""),
    end: utcIso(startMs + 24 * 60 * MINUTE - 1000, ".999999"),
  };
}
