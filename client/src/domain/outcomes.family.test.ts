import { describe, expect, it } from "vitest";

import type { OutcomeMeaning } from "@/api/types";

import { filterableFamilies, groupOutcomesByFamily, rankOutcomes } from "./outcomes";

/** A slice of the real /meta catalogue, plus the case the guard exists for. */
const CATALOGUE: OutcomeMeaning[] = [
  { code: "sent", family: "sent", meaning: "the reply was sent to the partner" },
  { code: "refused_our_end", family: "refused", meaning: "the problem or the fix is ours" },
  { code: "refused_production", family: "refused", meaning: "environments disagree" },
  { code: "withheld_fact_guard", family: "withheld", meaning: "the model altered a fact" },
];

describe("filterableFamilies", () => {
  it("offers every family the catalogue names", () => {
    expect(filterableFamilies(CATALOGUE)).toEqual(["refused", "sent", "withheld"]);
  });

  it("never offers `other`, even when the catalogue contains it", () => {
    // This is the whole point. Server-side `family` becomes a code prefix and `other`
    // prefixes nothing, so ?family=other returns an unfiltered page carrying the full
    // total — a filtered view that is not filtered. Until now the dropdown was safe
    // only because no code in MEANINGS happened to map to `other`.
    const withOther: OutcomeMeaning[] = [
      ...CATALOGUE,
      { code: "drafted", family: "other", meaning: "the historical bucket" },
    ];
    expect(filterableFamilies(withOther)).not.toContain("other");
    expect(filterableFamilies(withOther)).toEqual(["refused", "sent", "withheld"]);
  });

  it("answers with an empty list rather than throwing before /meta arrives", () => {
    expect(filterableFamilies(undefined)).toEqual([]);
  });
});

describe("groupOutcomesByFamily", () => {
  const rows = rankOutcomes(
    { sent: 2, refused_our_end: 3, refused_production: 9, drafted: 62 },
    CATALOGUE,
  );

  it("folds the codes into their families and totals each one", () => {
    const groups = groupOutcomesByFamily(rows);
    const refused = groups.find((group) => group.family === "refused");
    expect(refused?.count).toBe(12);
    expect(refused?.rows.map((row) => row.code).sort()).toEqual([
      "refused_our_end",
      "refused_production",
    ]);
  });

  it("orders families by weight", () => {
    const groups = groupOutcomesByFamily(rows).filter((group) => group.family !== "other");
    expect(groups.map((group) => group.family)).toEqual(["refused", "sent"]);
  });

  it("sorts `other` last however large it is", () => {
    // On the live box `drafted` is 62 of 109 rows — the largest bucket in the store and
    // not a reason for anything. Leading the ledger with "older vocabulary" would put
    // it above every real reason a partner went unanswered.
    const groups = groupOutcomesByFamily(rows);
    expect(groups[groups.length - 1]?.family).toBe("other");
    expect(groups[groups.length - 1]?.count).toBe(62);
  });
});
