import { describe, expect, it } from "vitest";

import type { OutcomeMeaning } from "@/api/types";

import {
  familyForOutcome,
  familyForSendState,
  isHistoricalOutcome,
  labelForFamily,
  rankOutcomes,
  sentenceForOutcome,
} from "./outcomes";

/** A slice of the real `/api/v1/meta` catalogue, verbatim. */
const CATALOGUE: OutcomeMeaning[] = [
  { code: "sent", family: "sent", meaning: "the reply was sent to the partner" },
  {
    code: "refused_environment_unknown",
    family: "refused",
    meaning:
      "could not tell staging from production, and nothing in the request is provably wrong independently of it",
  },
  {
    code: "withheld_fact_guard",
    family: "withheld",
    meaning: "the model altered a fact on this ticket",
  },
  {
    code: "send_result_unknown",
    family: "send",
    meaning: "the provider neither confirmed nor denied delivery",
  },
  { code: "skipped_duplicate", family: "skipped", meaning: "an identical diagnosis was handled" },
  { code: "failed", family: "failed", meaning: "the run could not complete this thread" },
];

describe("outcome families", () => {
  it("keeps a refusal out of red, because a refusal is the pipeline working", () => {
    // The live box shows 41 refusals against 2 sends. Red here would mean a screen that
    // is red every week, and a screen that is red every week stops being read.
    expect(familyForOutcome("refused")).toBe("warn");
    expect(familyForOutcome("withheld")).toBe("warn");
  });

  it("reserves red for the two families where something is genuinely unfinished", () => {
    expect(familyForOutcome("send")).toBe("bad");
    expect(familyForOutcome("failed")).toBe("bad");
  });

  it("treats a delivered reply as the good outcome and a skip as quiet", () => {
    expect(familyForOutcome("sent")).toBe("good");
    expect(familyForOutcome("skipped")).toBe("neutral");
  });

  it("falls back to neutral for a family it has never seen", () => {
    // A send block added next month arrives as a family string this build predates.
    // It must render as a labelled neutral row, never crash and never borrow red.
    expect(familyForOutcome("something_new")).toBe("neutral");
    expect(familyForOutcome(undefined)).toBe("neutral");
    expect(labelForFamily("something_new")).toBe(labelForFamily("other"));
  });
});

describe("outcome sentences", () => {
  it("never renders the API's own placeholder to a reader", () => {
    // `outcomes.meaning()` returns this exact string for a code with no MEANINGS entry.
    // It is honest of the API and useless on screen.
    const sentence = sentenceForOutcome("some_retired_code", "no description recorded for this outcome");
    expect(sentence).not.toContain("no description recorded");
    expect(sentence).toContain("no longer records this outcome");
  });

  it("uses the API's own sentence for drafted now that there is one", () => {
    // 62 of 109 rows on the live box -- the largest single bucket. `/meta` had no entry
    // for it until 2026-09-18, because the pipeline stopped writing the code when
    // b0e5cb5 replaced draft creation with direct sending, so the client carried a
    // hand-written override. `runlog.MEANINGS` names it now, and the override went: one
    // that outlives the gap it covers is a second source of truth nobody knows is there.
    const served =
      "a reply was written into the mailbox as a draft for a person to send -- the " +
      "historical behaviour, from before sending became direct";
    expect(sentenceForOutcome("drafted", served)).toBe(served);
  });

  it("still explains drafted if it is ever served without a sentence again", () => {
    // Deleting the override must not mean a regression on the old box, whose /meta
    // predates the MEANINGS entry.
    const sentence = sentenceForOutcome("drafted", "no description recorded for this outcome");
    expect(sentence).not.toContain("no description recorded");
    expect(sentence).toContain("no longer records this outcome");
  });

  it("treats drafted as historical even though it has a family of its own", () => {
    // It stopped being `other` when it gained a family, and `isHistoricalOutcome`
    // silently stopped recognising it -- which took the "62 of these predate the
    // change" footnote off the screen while the rows stayed.
    expect(isHistoricalOutcome("drafted")).toBe(true);
    expect(isHistoricalOutcome("other")).toBe(true);
    expect(isHistoricalOutcome("refused")).toBe(false);
  });

  it("names the two families the API gained in 2026-09", () => {
    expect(labelForFamily("drafted")).toBe("Drafted, not sent");
    expect(labelForFamily("information")).toBe("Asked for more");
    // An ask is neither a reply nor a refusal: the partner has heard from us and is
    // still waiting, so it is info rather than good or warn.
    expect(familyForOutcome("information")).toBe("info");
  });

  it("passes a real served sentence straight through", () => {
    expect(sentenceForOutcome("sent", "the reply was sent to the partner")).toBe(
      "the reply was sent to the partner",
    );
  });

  it("supplies a sentence when the API sends none at all", () => {
    expect(sentenceForOutcome("sent", undefined)).toBeTruthy();
  });
});

describe("rankOutcomes", () => {
  const COUNTS = {
    drafted: 62,
    refused_environment_unknown: 29,
    refused_production: 9,
    sent: 2,
    withheld_fact_guard: 1,
    skipped_duplicate: 0,
  };

  it("keeps a code that /stats reports but /meta does not describe", () => {
    // Dropping the unjoinable row would silently hide 57% of this box's decisions.
    const rows = rankOutcomes(COUNTS, CATALOGUE);
    const drafted = rows.find((row) => row.code === "drafted");
    expect(drafted).toBeDefined();
    expect(drafted?.count).toBe(62);
    expect(drafted?.historical).toBe(true);
    expect(drafted?.family).toBe("neutral");
  });

  it("orders by count, descending — a frequency ranking, not a sequence", () => {
    const rows = rankOutcomes(COUNTS, CATALOGUE);
    expect(rows.map((row) => row.count)).toEqual([62, 29, 9, 2, 1]);
  });

  it("drops zero counts so the ledger lists only what has happened", () => {
    const rows = rankOutcomes(COUNTS, CATALOGUE);
    expect(rows.some((row) => row.code === "skipped_duplicate")).toBe(false);
  });

  it("carries the API family through for grouping, not just the kit family", () => {
    const rows = rankOutcomes(COUNTS, CATALOGUE);
    const refusal = rows.find((row) => row.code === "refused_environment_unknown");
    expect(refusal?.apiFamily).toBe("refused");
    expect(refusal?.family).toBe("warn");
  });

  it("does not treat an unmatched code as an error condition", () => {
    // refused_production is in the counts but not in this CATALOGUE slice.
    const row = rankOutcomes(COUNTS, CATALOGUE).find((r) => r.code === "refused_production");
    expect(row?.apiFamily).toBe("other");
    expect(row?.sentence).toBeTruthy();
  });

  it("returns an empty ledger rather than throwing on a fresh box", () => {
    expect(rankOutcomes(undefined, undefined)).toEqual([]);
    expect(rankOutcomes({}, CATALOGUE)).toEqual([]);
  });

  it("marks only the undescribed family as historical", () => {
    expect(isHistoricalOutcome("other")).toBe(true);
    expect(isHistoricalOutcome("refused")).toBe(false);
  });
});

describe("send states", () => {
  it("puts both states that need a person in red, and progress in blue", () => {
    expect(familyForSendState("AMBIGUOUS")).toBe("bad");
    expect(familyForSendState("FAILED")).toBe("bad");
    expect(familyForSendState("IN_PROGRESS")).toBe("info");
    expect(familyForSendState("SENT")).toBe("good");
  });

  it("falls back to neutral for a state it does not know", () => {
    expect(familyForSendState("QUEUED")).toBe("neutral");
    expect(familyForSendState(undefined)).toBe("neutral");
  });
});
