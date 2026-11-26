/**
 * "Quiet and healthy" versus "quiet and broken".
 *
 * The system is quiet by design — a good day has nothing happening — so silence and
 * a dead cron look identical on every other indicator. This is the one derived
 * signal that separates them, and it is the reason the board exists.
 */
import type { Family } from "./stages";
import {
  formatIstClock,
  insideWorkingHours,
  istHour,
  minutesSince,
  WORK_HOURS_START_IST,
} from "./time";

/**
 * A CHOSEN HEURISTIC, not a value the API supplies. The cron fires every 15 minutes,
 * 09:00–19:00 IST, and stamps its heartbeat when a run ENDS — so a run held open by the
 * 30-minute run timeout plus the tick after it is 45 minutes, and 60 leaves slack on
 * top. It was 90, "one missed hourly tick", from when the cron was hourly. Tune it here;
 * nothing else reads a staleness threshold.
 */
export const STALE_AFTER_MINUTES = 60;

export type LivenessState = "unknown" | "fresh" | "quiet" | "stale" | "failed";

export interface Liveness {
  state: LivenessState;
  family: Family;
  /** The sentence to render. Already carries the IST clock time where relevant. */
  sentence: string;
  minutesSinceActivity: number | null;
}

/**
 * Judged on when the cron last RAN (`last_run_at`, the heartbeat every run leaves),
 * never on when a request last moved (`last_activity_at`). Those were one input until
 * 2026-09-23, when the board read "17:30 IST, 1 hour ago" through six runs that found no
 * work: an empty poll moves no stage, and it is exactly the run this has to see.
 *
 * `lastRunOk === false` is a run that started and did not reach its end — timed out, or
 * stopped on an error. It is said out loud whatever the hour, because the next scheduled
 * run is the earliest anything will retry it.
 */
export function assessLiveness(
  lastRunAt: string | null | undefined,
  now: Date = new Date(),
  lastRunOk: boolean | null | undefined = true,
): Liveness {
  const elapsed = minutesSince(lastRunAt, now);

  if (elapsed === null) {
    return {
      state: "unknown",
      family: "neutral",
      sentence: "No run recorded yet",
      minutesSinceActivity: null,
    };
  }

  if (lastRunOk === false) {
    return {
      state: "failed",
      family: "warn",
      sentence: `The run at ${formatIstClock(lastRunAt)} did not finish — it timed out or stopped on an error`,
      minutesSinceActivity: elapsed,
    };
  }

  if (elapsed < STALE_AFTER_MINUTES) {
    return {
      state: "fresh",
      family: "neutral",
      sentence: "The cron ran recently",
      minutesSinceActivity: elapsed,
    };
  }

  // Outside 09:00-19:00 IST the cron is not running, so stale is exactly what a
  // healthy box looks like. Warning here would train people to ignore the warning.
  if (!insideWorkingHours(now)) {
    return {
      state: "quiet",
      family: "neutral",
      sentence: "Quiet outside working hours — the cron runs 09:00–19:00 IST",
      minutesSinceActivity: elapsed,
    };
  }

  // The first hour of the window. The last run was the evening before, so the
  // board warned "may not be firing" every morning from 09:00 until the first run
  // of the day ended -- a run drives a headless browser and takes minutes.
  if ((istHour(now) - WORK_HOURS_START_IST) * 60 < STALE_AFTER_MINUTES) {
    return {
      state: "quiet",
      family: "neutral",
      sentence: `The first run of the day is due — the cron starts at ${String(WORK_HOURS_START_IST).padStart(2, "0")}:00 IST`,
      minutesSinceActivity: elapsed,
    };
  }

  return {
    state: "stale",
    family: "warn",
    sentence: `No run since ${formatIstClock(lastRunAt)} — the 15-minute cron may not be firing`,
    minutesSinceActivity: elapsed,
  };
}
