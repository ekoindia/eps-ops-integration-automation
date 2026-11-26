import { describe, expect, it } from "vitest";

import type { StageInfo } from "@/api/types";

import {
  atAttemptCap,
  familyForStage,
  indexStages,
  progressRatio,
  viewForStage,
} from "./stages";

/** The stage table exactly as `GET /api/v1/meta` returns it. */
const STAGES: StageInfo[] = [
  { stage: "NEW", rank: 0, terminal: false, severity: "pending", description: "" },
  { stage: "PARSED", rank: 1, terminal: false, severity: "progress", description: "" },
  { stage: "APP_ACCEPTED", rank: 4, terminal: false, severity: "progress", description: "" },
  { stage: "COMPLETED", rank: 8, terminal: true, severity: "done", description: "" },
  { stage: "IGNORED", rank: -1, terminal: true, severity: "ignored", description: "" },
  { stage: "QUARANTINED", rank: -1, terminal: true, severity: "error", description: "" },
  { stage: "FAILED", rank: -1, terminal: false, severity: "error", description: "" },
  { stage: "BLOCKED", rank: -1, terminal: false, severity: "queue", description: "" },
  { stage: "PARKED", rank: -1, terminal: true, severity: "error", description: "" },
];

const INDEX = indexStages(STAGES);

describe("severity -> family", () => {
  it("maps each severity onto its design-kit family", () => {
    expect(familyForStage("COMPLETED", "done")).toBe("good");
    expect(familyForStage("PARSED", "progress")).toBe("info");
    expect(familyForStage("NEW", "pending")).toBe("neutral");
    expect(familyForStage("IGNORED", "ignored")).toBe("neutral");
    expect(familyForStage("QUARANTINED", "error")).toBe("bad");
    expect(familyForStage("PARKED", "error")).toBe("bad");
  });

  it("paints BLOCKED amber, because it is a work queue and not an error", () => {
    // On production every partner needing a new account lands here. Red would make
    // the board red most weeks, and a board that is always red stops being read.
    expect(familyForStage("BLOCKED", "queue")).toBe("warn");
  });

  it("overrides FAILED to warn even though /meta reports severity error", () => {
    // FAILED is self-healing: the next hourly run resumes it. Red is reserved for
    // the two states that genuinely need a person.
    expect(familyForStage("FAILED", "error")).toBe("warn");
    expect(familyForStage("FAILED", "error")).not.toBe("bad");
  });

  it("keeps PARKED and QUARANTINED red, so the override cannot spread", () => {
    expect(familyForStage("PARKED", "error")).toBe("bad");
    expect(familyForStage("QUARANTINED", "error")).toBe("bad");
  });

  it("falls back to neutral for a stage /meta has never mentioned", () => {
    expect(familyForStage("A_STAGE_ADDED_NEXT_MONTH", undefined)).toBe("neutral");
  });
});

describe("stage copy", () => {
  it("reads BLOCKED as a queue and FAILED as self-healing", () => {
    expect(viewForStage("BLOCKED", INDEX).label).toBe("Waiting on a gate");
    expect(viewForStage("FAILED", INDEX).label).toBe("Will retry");
    expect(viewForStage("PARKED", INDEX).label).toBe("Needs you");
  });

  it("labels a mid-pipeline stage with its step number", () => {
    expect(viewForStage("APP_ACCEPTED", INDEX).label).toBe("Working · step 4/8");
  });

  it("renders an unknown stage as a labelled chip rather than a blank cell", () => {
    const view = viewForStage("SOME_NEW_STAGE", INDEX);
    expect(view.label).toBe("Some new stage");
    expect(view.label).not.toBe("");
  });
});

describe("progress", () => {
  it("returns null for a request off the happy path, so no bar is drawn", () => {
    expect(progressRatio(-1)).toBeNull();
  });

  it("reports rank as a fraction of the eight happy-path steps", () => {
    expect(progressRatio(0)).toBe(0);
    expect(progressRatio(4)).toBe(0.5);
    expect(progressRatio(8)).toBe(1);
  });
});

describe("attempts", () => {
  it("treats at-or-above the cap as at the cap, never testing equality alone", () => {
    // There really is a live row with attempts: 6 against a cap of 3 — it predates the
    // cap being enforced, so this must not be an equality check.
    expect(atAttemptCap(3, 3)).toBe(true);
    expect(atAttemptCap(6, 3)).toBe(true);
    expect(atAttemptCap(2, 3)).toBe(false);
  });

  it("does not treat a zero cap as reached", () => {
    expect(atAttemptCap(4, 0)).toBe(false);
  });
});
