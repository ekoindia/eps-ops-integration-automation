import { describe, expect, it } from "vitest";

import { assessLiveness, STALE_AFTER_MINUTES } from "./liveness";

/**
 * The one distinction the whole board exists to draw: quiet and healthy versus
 * quiet and broken. Getting this wrong in either direction is expensive — a warning
 * that fires every evening is one people learn to ignore within a fortnight.
 */
describe("liveness", () => {
  const middayIst = new Date("2026-08-14T07:00:00.000Z"); // 12:30 IST
  const nightIst = new Date("2026-08-14T20:00:00.000Z"); // 01:30 IST

  it("says nothing has been recorded when there is no timestamp", () => {
    const result = assessLiveness(null, middayIst);
    expect(result.state).toBe("unknown");
    expect(result.family).toBe("neutral");
  });

  it("stays neutral while activity is recent", () => {
    const result = assessLiveness("2026-08-14T06:30:00.000000+00:00", middayIst);
    expect(result.state).toBe("fresh");
    expect(result.family).toBe("neutral");
  });

  it("warns when activity is stale DURING working hours", () => {
    // 05:50 UTC is 11:20 IST; at 12:30 IST that is 70 minutes... so push it past
    // the threshold: 04:00 UTC is 09:30 IST, three hours before "now".
    const result = assessLiveness("2026-08-14T04:00:00.000000+00:00", middayIst);
    expect(result.state).toBe("stale");
    expect(result.family).toBe("warn");
    expect(result.sentence).toContain("09:30 IST");
    expect(result.sentence).toContain("may not be firing");
    expect(result.sentence).toContain("15-minute");
  });

  it("says a run that did not finish, whatever the hour", () => {
    // The next scheduled run is the earliest anything retries it, so quiet hours are
    // no reason to keep quiet about it.
    const result = assessLiveness("2026-08-14T19:30:00.000000+00:00", nightIst, false);
    expect(result.state).toBe("failed");
    expect(result.family).toBe("warn");
    expect(result.sentence).toContain("01:00 IST");
    expect(result.sentence).toContain("did not finish");
  });

  it("stays neutral when equally stale OUTSIDE working hours", () => {
    // Same silence, and outside 09:00-19:00 IST it is exactly what a healthy box
    // looks like. Warning here would train people to ignore the warning.
    const result = assessLiveness("2026-08-14T04:00:00.000000+00:00", nightIst);
    expect(result.state).toBe("quiet");
    expect(result.family).toBe("neutral");
  });

  it("holds the threshold at a timed-out run plus a 15-minute tick, with slack", () => {
    // A chosen heuristic, not an API-supplied value. If this changes, the comment
    // in liveness.ts explaining why must change with it.
    expect(STALE_AFTER_MINUTES).toBe(60);

    const justInside = new Date(middayIst.getTime() - (STALE_AFTER_MINUTES - 1) * 60_000);
    const justOutside = new Date(middayIst.getTime() - (STALE_AFTER_MINUTES + 1) * 60_000);

    expect(assessLiveness(justInside.toISOString(), middayIst).state).toBe("fresh");
    expect(assessLiveness(justOutside.toISOString(), middayIst).state).toBe("stale");
  });

  it("does not warn in the first hour of the day, before the first run ends", () => {
    // 19:00 IST the evening before is 13:30 UTC; 09:20 IST is 03:50 UTC.
    const morningIst = new Date("2026-08-14T03:50:00.000Z");
    const result = assessLiveness("2026-08-13T13:30:00.000000+00:00", morningIst);
    expect(result.state).toBe("quiet");
    expect(result.family).toBe("neutral");

    // Once the grace hour is over, the same silence is a warning again.
    const laterIst = new Date("2026-08-14T04:40:00.000Z"); // 10:10 IST
    expect(assessLiveness("2026-08-13T13:30:00.000000+00:00", laterIst).state).toBe("stale");
  });
});
