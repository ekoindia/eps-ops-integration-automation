import { describe, expect, it } from "vitest";

import {
  formatIst,
  formatIstClock,
  formatIstDay,
  formatRelative,
  formatUtc,
  insideWorkingHours,
  istDayBounds,
  istDayKey,
  istHour,
  minutesSince,
  parseApiDate,
} from "./time";

/** A real value from the live store: UTC, microsecond precision, +00:00 offset. */
const LIVE = "2026-08-14T11:47:56.514419+00:00";

describe("parsing", () => {
  it("parses six fractional digits without returning Invalid Date", () => {
    const parsed = parseApiDate(LIVE);
    expect(parsed).not.toBeNull();
    expect(Number.isNaN(parsed!.getTime())).toBe(false);
  });

  it("keeps millisecond precision after trimming the extra digits", () => {
    expect(parseApiDate(LIVE)!.getTime()).toBe(Date.parse("2026-08-14T11:47:56.514Z"));
  });

  it("returns null rather than Invalid Date for absent or unparseable values", () => {
    expect(parseApiDate(null)).toBeNull();
    expect(parseApiDate(undefined)).toBeNull();
    expect(parseApiDate("")).toBeNull();
    expect(parseApiDate("not a date")).toBeNull();
  });
});

describe("UTC -> IST", () => {
  it("adds five and a half hours and labels the result", () => {
    // 11:47:56 UTC is 17:17:56 IST. Unconverted it reads 5.5 hours early, which
    // makes the pipeline look like it runs before anybody arrives.
    const formatted = formatIst(LIVE);
    expect(formatted).toContain("17:17:56");
    expect(formatted).toContain("IST");
    expect(formatted).toContain("14 Aug 2026");
  });

  it("crosses the date boundary correctly", () => {
    // 20:00 UTC on the 14th is 01:30 IST on the 15th.
    const formatted = formatIst("2026-08-14T20:00:00.000000+00:00");
    expect(formatted).toContain("15 Aug 2026");
    expect(formatted).toContain("01:30");
  });

  it("renders the clock form used in the stale-activity sentence", () => {
    expect(formatIstClock("2026-08-14T05:50:00.000000+00:00")).toBe("11:20 IST");
  });

  it("shows the UTC value verbatim alongside, so nobody has to trust the conversion", () => {
    expect(formatUtc(LIVE)).toBe("2026-08-14 11:47:56 UTC");
  });

  it("renders an absent timestamp as an em dash, not as the epoch", () => {
    expect(formatIst(null)).toBe("—");
    expect(formatUtc(undefined)).toBe("—");
  });
});

describe("relative time", () => {
  const now = new Date("2026-08-14T12:00:00.000Z");

  it("reads minutes, hours and days", () => {
    expect(formatRelative("2026-08-14T11:56:00.000000+00:00", now)).toBe("4 min ago");
    expect(formatRelative("2026-08-14T11:00:00.000000+00:00", now)).toBe("1 hour ago");
    expect(formatRelative("2026-08-14T09:00:00.000000+00:00", now)).toBe("3 hours ago");
    expect(formatRelative("2026-08-12T12:00:00.000000+00:00", now)).toBe("2 days ago");
  });

  it("does not render a negative age when clocks disagree slightly", () => {
    expect(formatRelative("2026-08-14T12:00:30.000000+00:00", now)).toBe("just now");
  });
});

describe("the IST working-hours window", () => {
  it("reads the IST hour regardless of the browser's own zone", () => {
    // 03:30 UTC is exactly 09:00 IST — the first cron tick of the day.
    expect(istHour(new Date("2026-08-14T03:30:00.000Z"))).toBeCloseTo(9);
    expect(istHour(new Date("2026-08-14T05:50:00.000Z"))).toBeCloseTo(11.333, 2);
  });

  it("covers 09:00 up to but not including 19:00 IST", () => {
    expect(insideWorkingHours(new Date("2026-08-14T03:30:00.000Z"))).toBe(true); // 09:00
    expect(insideWorkingHours(new Date("2026-08-14T13:00:00.000Z"))).toBe(true); // 18:30
    expect(insideWorkingHours(new Date("2026-08-14T13:30:00.000Z"))).toBe(false); // 19:00
    expect(insideWorkingHours(new Date("2026-08-14T03:00:00.000Z"))).toBe(false); // 08:30
    expect(insideWorkingHours(new Date("2026-08-14T20:00:00.000Z"))).toBe(false); // 01:30
  });
});

describe("minutesSince", () => {
  it("measures elapsed minutes", () => {
    expect(
      minutesSince("2026-08-14T11:00:00.000000+00:00", new Date("2026-08-14T12:30:00.000Z")),
    ).toBe(90);
  });

  it("returns null when there is nothing to measure from", () => {
    expect(minutesSince(null)).toBeNull();
  });
});

describe("istDayBounds", () => {
  it("turns an IST day into inclusive UTC bounds in the stored format", () => {
    expect(istDayBounds("2026-09-23")).toEqual({
      start: "2026-09-22T18:30:00+00:00",
      end: "2026-09-23T18:29:59.999999+00:00",
    });
  });

  it("keeps a same-day range non-empty under the API's string comparison", () => {
    const bounds = istDayBounds("2026-09-23");
    const stored = "2026-09-23T04:10:00+00:00"; // 09:40 IST on the 23rd
    expect(bounds && stored >= bounds.start && stored <= bounds.end).toBe(true);
    const withFraction = "2026-09-23T18:29:59.5+00:00";
    expect(bounds && withFraction <= bounds.end).toBe(true);
  });

  it("passes anything that is not a bare day through", () => {
    expect(istDayBounds("2026-09-23T10:00:00Z")).toBeNull();
  });
});

describe("IST day headings", () => {
  const now = new Date("2026-09-30T06:00:00Z"); // 11:30 IST on the 30th

  it("names today and yesterday, and dates anything older", () => {
    expect(formatIstDay("2026-09-30T01:00:00+00:00", now)).toMatch(/^Today · 30 Sept? 2026$/);
    expect(formatIstDay("2026-09-29T10:00:00+00:00", now)).toMatch(/^Yesterday · 29 Sept? 2026$/);
    expect(formatIstDay("2026-09-18T00:31:00+00:00", now)).toMatch(/^18 Sept? 2026$/);
  });

  it("groups by the IST day, not the UTC one", () => {
    // 19:00 UTC on the 29th is 00:30 IST on the 30th.
    expect(istDayKey("2026-09-29T19:00:00+00:00")).toBe("2026-09-30");
    expect(istDayKey("")).toBe("");
  });
});
