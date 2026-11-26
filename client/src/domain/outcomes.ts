/**
 * Outcome -> visual family, for the issue-diagnosis service. The analogue of
 * `stages.ts`, and the same rule holds: get this right and most of the screen is right.
 *
 * The outcome LIST is never hardcoded. It comes from `GET /api/v1/meta`, which serves
 * every code with its sentence and its family, so a send block added next month renders
 * as a labelled row rather than a blank. What lives here is only the mapping from
 * reply3's families onto a design-kit family, plus the two copy overrides below.
 *
 * ## Why refusals are gold and not red
 *
 * This service refuses far more often than it answers — 41 refusals and withholdings
 * against 2 sends, on the box this was built against. Every one of those was the
 * pipeline working correctly: it could not tell staging from production, or the fix was
 * on our end, so it declined to answer rather than guess. Painting them red would make
 * this screen permanently red, and a screen that is red every week stops being read.
 *
 * Red is therefore reserved for the two families where something is genuinely
 * unfinished: `send` (a delivery that half-happened and may have reached the partner)
 * and `failed`. That is the same judgement `stages.ts` makes when it overrides FAILED
 * from "error" to warn.
 */
import type { OutcomeMeaning } from "@/api/types";

import type { Family } from "./stages";

/** The families `/api/v1/meta` reports, plus `other` for a code it has no entry for. */
export type OutcomeFamily =
  | "sent"
  | "skipped"
  | "refused"
  | "withheld"
  | "information"
  | "send"
  | "failed"
  | "drafted"
  | "closed"
  | "other";

const FAMILY: Record<OutcomeFamily, Family> = {
  sent: "good",
  // Nothing to do, and nothing wrong: already answered by a human, a duplicate, or not
  // an integration ticket at all. Quiet, not warned about.
  skipped: "neutral",
  // Correct restraint. See the note above.
  refused: "warn",
  withheld: "warn",
  // A mail went out and it carried no answer. Not a failure and not a reply, so
  // neither green nor gold: the partner has heard from us and is still waiting.
  information: "info",
  // A send that half-happened: the provider refused it, or neither confirmed nor denied
  // delivery. The partner may or may not have the reply, and only a person can tell.
  send: "bad",
  failed: "bad",
  // The pipeline stopped producing this on 2026-09-09 and nothing is waiting on any
  // of them. Quiet — on the live box it is 62 of 109 rows, and colouring the largest
  // bucket in the store as anything would make the ledger about it.
  drafted: "neutral",
  // Refused or withheld once, then a person answered the partner in Gmail, or the thread
  // turned out not to be an API ticket. Nobody is waiting on this service for it.
  closed: "neutral",
  // Codes the current vocabulary has no entry for at all.
  other: "neutral",
};

export function familyForOutcome(family: string | undefined): Family {
  if (family && family in FAMILY) return FAMILY[family as OutcomeFamily];
  return "neutral";
}

/**
 * Family -> its name. Sentence case, active voice, and short enough to sit inside a
 * table chip — because this is the ONLY name each family gets. A second, longer variant
 * for headings would mean the filter dropdown and the row chip disagreed about what the
 * same group is called, which is how an interface stops being learnable.
 */
const FAMILY_LABEL: Record<OutcomeFamily, string> = {
  sent: "Answered",
  skipped: "Nothing to answer",
  refused: "Refused",
  withheld: "Held back",
  information: "Asked for more",
  send: "Delivery unconfirmed",
  failed: "Could not finish",
  drafted: "Drafted, not sent",
  closed: "Closed, no reply owed",
  other: "Older vocabulary",
};

export function labelForFamily(family: string | undefined): string {
  if (family && family in FAMILY_LABEL) return FAMILY_LABEL[family as OutcomeFamily];
  return FAMILY_LABEL.other;
}

/**
 * Codes whose served sentence is not usable, and what to say instead.
 *
 * **`drafted` used to be here and has been removed.** It was the single largest bucket
 * in the store — 62 of 109 rows — and `/meta` had no entry for it, because the
 * catalogue is built from `runlog.MEANINGS` and the pipeline stopped writing the code
 * when b0e5cb5 replaced draft creation with direct sending on 2026-09-09. The API
 * honestly served "no description recorded for this outcome", which is correct of it
 * and unreadable as the headline reason for more than half a screen. It gained a real
 * `MEANINGS` entry on 2026-09-18, so the override went, exactly as its own instruction
 * said it should: an override that outlives the gap it covers is a second source of
 * truth nobody knows is there.
 *
 * These are overrides on the SENTENCE only. The family still comes from the API.
 */
const SENTENCE_OVERRIDE: Record<string, string> = {
  failed: "The run could not finish this thread — read the detail on the row.",
};

/** The sentence to render for one outcome code. Never returns the API's placeholder. */
export function sentenceForOutcome(code: string, servedMeaning: string | undefined): string {
  const override = SENTENCE_OVERRIDE[code];
  if (override) return override;
  // The exact string `outcomes.meaning()` falls back to. Reaching it means a code with
  // no `/meta` entry and no override here, so say what is true rather than echo it.
  if (!servedMeaning || servedMeaning === "no description recorded for this outcome") {
    return "This service no longer records this outcome, and the current vocabulary has no description for it.";
  }
  return servedMeaning;
}

/**
 * True for a code the current pipeline cannot produce. Rendered as past tense, not work.
 *
 * `drafted` is named explicitly and not lumped under `other`. It stopped being `other`
 * on 2026-09-18 when it gained a family of its own, and this function silently stopped
 * recognising it — which took the "62 of these predate the change" footnote off the
 * screen while the rows stayed. A family is about grouping; this is about whether
 * anybody can act, and the two are not the same question.
 */
const HISTORICAL_FAMILIES = new Set(["drafted", "other"]);

export function isHistoricalOutcome(family: string | undefined): boolean {
  return family !== undefined && HISTORICAL_FAMILIES.has(family);
}

export interface OutcomeRow {
  code: string;
  family: Family;
  /** The API family verbatim, for grouping and for the `has this happened` filter. */
  apiFamily: string;
  sentence: string;
  count: number;
  historical: boolean;
}

/**
 * `/stats.outcomes` is a bare `{code: count}` map, and `/meta.outcomes` is the
 * vocabulary. Joining them here rather than in the screen means the ranked ledger and
 * the filter dropdown cannot disagree about what a code means.
 *
 * Ordered by count, descending — a frequency ranking, not a sequence, so the rows carry
 * no step numbers. A code present in `/stats` but absent from `/meta` is kept, never
 * dropped: that is exactly the `drafted` case, and dropping it would silently hide 57%
 * of the rows.
 */
export function rankOutcomes(
  counts: Record<string, number> | undefined,
  catalogue: OutcomeMeaning[] | undefined,
): OutcomeRow[] {
  const known = new Map((catalogue ?? []).map((entry) => [entry.code, entry]));

  return Object.entries(counts ?? {})
    .filter(([, count]) => count > 0)
    .map(([code, count]) => {
      const entry = known.get(code);
      const apiFamily = entry?.family ?? "other";
      return {
        code,
        apiFamily,
        family: familyForOutcome(apiFamily),
        sentence: sentenceForOutcome(code, entry?.meaning),
        count,
        historical: isHistoricalOutcome(apiFamily),
      };
    })
    .sort((left, right) => right.count - left.count || left.code.localeCompare(right.code));
}

/**
 * The send lifecycle states, which are a different axis from the outcome: an outcome
 * says what the pipeline decided, a send state says what the mail provider did about it.
 */
const SEND_STATE: Record<string, Family> = {
  SENT: "good",
  IN_PROGRESS: "info",
  // Both need a person, and neither resolves itself. AMBIGUOUS is the worse of the two:
  // the partner may already have the reply, so it is deliberately never retried.
  FAILED: "bad",
  AMBIGUOUS: "bad",
};

export function familyForSendState(status: string | undefined): Family {
  if (status && status in SEND_STATE) return SEND_STATE[status];
  return "neutral";
}

const SEND_STATE_HINT: Record<string, string> = {
  SENT: "Delivered, and the provider confirmed it.",
  IN_PROGRESS: "The send claim is held. A row stuck here was left by a process that died.",
  FAILED: "The provider refused it. Nothing was delivered.",
  AMBIGUOUS:
    "The provider neither confirmed nor denied delivery. Never retried automatically — the partner may already have it. Check the mailbox.",
};

export function hintForSendState(status: string | undefined): string {
  return (status && SEND_STATE_HINT[status]) || "";
}

/**
 * The families a `?family=` filter may actually be set to.
 *
 * **`other` is excluded, and this function is why that is a rule rather than luck.**
 * Server-side `family` becomes a code *prefix*, and `other` is not a prefix of
 * anything — `?family=other` comes back as an unfiltered page carrying the full total,
 * which looks exactly like a filtered one. Historical codes are reached through the
 * exact `outcome` filter instead.
 *
 * Until now the dropdown was safe by accident: it derived its options from `/meta`,
 * whose catalogue is built from `runlog.MEANINGS`, and no code in `MEANINGS` maps to
 * `other`. The day a historical code gains a meaning, that accident ends. This is the
 * same guard written down, and it has a test.
 */
export function filterableFamilies(catalogue: OutcomeMeaning[] | undefined): string[] {
  const names = new Set<string>();
  for (const entry of catalogue ?? []) {
    if (entry.family && entry.family !== "other") names.add(entry.family);
  }
  return [...names].sort();
}

/** One family's rows and its total, for a ledger that groups before it ranks. */
export interface FamilyGroup {
  family: string;
  label: string;
  count: number;
  rows: OutcomeRow[];
}

/**
 * Fold ranked outcomes into their families, families ordered by weight.
 *
 * `other` sorts last whatever its count, because it is not a reason — it is the
 * vocabulary this dashboard does not recognise, and on the live box it is the largest
 * bucket in the store. Leading the ledger with it would put "older vocabulary" above
 * every real reason a partner went unanswered.
 */
export function groupOutcomesByFamily(rows: OutcomeRow[]): FamilyGroup[] {
  const groups = new Map<string, FamilyGroup>();
  for (const row of rows) {
    const existing = groups.get(row.apiFamily);
    if (existing) {
      existing.count += row.count;
      existing.rows.push(row);
    } else {
      groups.set(row.apiFamily, {
        family: row.apiFamily,
        label: labelForFamily(row.apiFamily),
        count: row.count,
        rows: [row],
      });
    }
  }
  return [...groups.values()].sort((a, b) => {
    const aOther = a.family === "other";
    const bOther = b.family === "other";
    if (aOther !== bOther) return aOther ? 1 : -1;
    return b.count - a.count || a.family.localeCompare(b.family);
  });
}
