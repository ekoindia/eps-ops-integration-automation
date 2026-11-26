import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { renderScreen } from "@/test/harness";

import { stubReply3 } from "./replies.fixtures";
import { DecisionLogScreen } from "./DecisionLogScreen";

afterEach(() => vi.unstubAllGlobals());

const EMPTY_PAGE = { items: [], total: 0, page: 1, page_size: 25, pages: 0, has_next: false };

describe("the decision log", () => {
  it("leads each row with the reason and keeps the code underneath", async () => {
    stubReply3();
    renderScreen(<DecisionLogScreen />, "/replies/log");

    expect(
      await screen.findByText(/could not tell staging from production/),
    ).toBeInTheDocument();
    expect(screen.getAllByText("refused_environment_unknown").length).toBeGreaterThan(0);
  });

  it("says it counts decisions, not threads", async () => {
    stubReply3();
    renderScreen(<DecisionLogScreen />, "/replies/log");

    expect(
      await screen.findByText(/including the ones a later run superseded/),
    ).toBeInTheDocument();
  });

  it("never offers `other` as a group filter", async () => {
    // Server-side `family` becomes a code PREFIX and `other` prefixes nothing, so
    // ?family=other returns an unfiltered page wearing a filtered page's total. The
    // dropdown used to be safe only because no code in /meta maps to `other`.
    stubReply3();
    renderScreen(<DecisionLogScreen />, "/replies/log");

    // The options come from /meta, so wait for a row before reading the dropdown.
    await screen.findByText(/could not tell staging from production/);
    const group = screen.getByRole("combobox", { name: /group/i });
    const options = Array.from(group.querySelectorAll("option")).map((o) => o.value);
    expect(options).not.toContain("other");
    expect(options).toContain("refused");
  });

  it("reads its filter from the URL so a filtered view can be linked", async () => {
    stubReply3();
    renderScreen(<DecisionLogScreen />, "/replies/log?outcome=refused_environment_unknown");

    // A <select> only reports a value it has an option for, and the options come from
    // /stats — so wait for the data before reading it.
    await screen.findByText(/could not tell staging from production/);
    const outcome = screen.getByRole("combobox", { name: /outcome/i });
    expect(outcome).toHaveValue("refused_environment_unknown");
    expect(screen.getByRole("button", { name: "Clear filter" })).toBeInTheDocument();
  });

  it("distinguishes an empty filter result from an empty box", async () => {
    stubReply3({ threads: EMPTY_PAGE });
    renderScreen(<DecisionLogScreen />, "/replies/log?outcome=sent");

    expect(await screen.findByText("Nothing matches this filter")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Clear the filter" })).toBeInTheDocument();
  });

  it("renders no pager when nothing matched", async () => {
    // `pages` is 0 for an empty result, never 1 — "page 1 of 1" would read as a
    // complete answer.
    stubReply3({ threads: EMPTY_PAGE });
    renderScreen(<DecisionLogScreen />, "/replies/log");

    expect(await screen.findByText(/Nothing has been decided yet/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Next" })).not.toBeInTheDocument();
  });
});
