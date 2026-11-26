/**
 * Stage -> visual family. Get this right and most of the UI is right.
 *
 * The stage LIST is never hardcoded — it comes from `GET /api/v1/meta`, so a stage
 * added next month renders as a labelled chip rather than a blank cell. What lives
 * here is the mapping from the severity `/meta` reports onto a design-kit family,
 * plus the copy for the stages we know about today.
 */
import type { Severity, Stage, StageInfo } from "@/api/types";

export type Family = "good" | "warn" | "bad" | "info" | "neutral";

/** The last rank on the happy path. `rank / HAPPY_PATH_LENGTH` is the progress figure. */
export const HAPPY_PATH_LENGTH = 8;

// severity from /meta -> design-kit family
const FAMILY: Record<Severity, Family> = {
  done: "good", // COMPLETED
  progress: "info", // PARSED … CREDS_SENT
  pending: "neutral", // NEW
  queue: "warn", // BLOCKED
  ignored: "neutral", // IGNORED
  error: "bad", // PARKED, QUARANTINED, FAILED
};

// The one deliberate override. FAILED reports severity "error" but is self-healing:
// the next hourly run resumes it. Painting it red trains people to ignore red.
// Red is reserved for the two states that genuinely need a person.
const OVERRIDE: Partial<Record<Stage, Family>> = { FAILED: "warn" };

export function familyForStage(stage: string, severity: Severity | undefined): Family {
  const override = OVERRIDE[stage as Stage];
  if (override) return override;
  if (severity && severity in FAMILY) return FAMILY[severity];
  return "neutral";
}

/**
 * Chip copy. `BLOCKED` reads as a queue and `FAILED` as self-healing on purpose —
 * see the copy table in the build prompt. An unknown stage falls back to its own
 * name rather than rendering blank.
 */
const CHIP_LABEL: Partial<Record<Stage, string>> = {
  NEW: "Queued",
  COMPLETED: "Verified",
  IGNORED: "Not an approval",
  BLOCKED: "Waiting on a gate",
  FAILED: "Will retry",
  PARKED: "Needs you",
  QUARANTINED: "Ambiguous — handle by hand",
};

/** Short one-line meanings for the stages whose `/meta` description is too long for a tooltip. */
const CHIP_HINT: Partial<Record<Stage, string>> = {
  NEW: "Approval mail seen; nothing done yet",
  COMPLETED: "Provisioned; both mails accounted for",
  IGNORED: "Nothing to do",
  BLOCKED: "A config switch must be opened",
  FAILED: "Resumes on the next hourly run",
  PARKED: "Gave up after the maximum attempts — press Retry on next run",
  QUARANTINED: "No action exists; read the error",
};

export interface StageView {
  stage: string;
  family: Family;
  label: string;
  hint: string;
  rank: number;
  terminal: boolean;
  /** True when the stage sits on the happy path and a progress bar is meaningful. */
  onHappyPath: boolean;
}

export type StageIndex = Map<string, StageInfo>;

export function indexStages(stages: StageInfo[] | undefined): StageIndex {
  return new Map((stages ?? []).map((info) => [info.stage, info]));
}

export function viewForStage(stage: string, index: StageIndex): StageView {
  const info = index.get(stage);
  const rank = info?.rank ?? -1;
  const family = familyForStage(stage, info?.severity);
  const known = CHIP_LABEL[stage as Stage];

  // Progress stages carry their step number, which is the whole value of the chip
  // mid-pipeline: "Working · step 4/8" says more than "APP_ACCEPTED" ever could.
  const label =
    known ?? (rank >= 0 ? `Working · step ${rank}/${HAPPY_PATH_LENGTH}` : humanise(stage));

  return {
    stage,
    family,
    label,
    hint: CHIP_HINT[stage as Stage] ?? info?.description ?? "",
    rank,
    terminal: info?.terminal ?? false,
    onHappyPath: rank >= 0,
  };
}

function humanise(stage: string): string {
  const lower = stage.replace(/_/g, " ").toLowerCase();
  return lower.charAt(0).toUpperCase() + lower.slice(1);
}

export function atAttemptCap(attempts: number, maxAttempts: number): boolean {
  return maxAttempts > 0 && attempts >= maxAttempts;
}

/** `rank / 8`, clamped. `rank === -1` means off the happy path — render no bar. */
export function progressRatio(rank: number): number | null {
  if (rank < 0) return null;
  return Math.min(1, Math.max(0, rank / HAPPY_PATH_LENGTH));
}

/**
 * ACCOUNT_CREATED and ACCOUNT_REUSED share rank 3 — same step, two outcomes.
 * Distinguish them with `account_path`, never with the stage.
 */
export function accountPathLabel(path: string | null | undefined): string | null {
  if (path === "created") return "Account created";
  if (path === "reused") return "Account reused";
  return null;
}
