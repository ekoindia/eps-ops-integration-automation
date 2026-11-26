import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { renderScreen } from "@/test/harness";

import { HEALTH, STATS, stubReply3 } from "./replies.fixtures";
import { RepliesScreen } from "./RepliesScreen";

afterEach(() => vi.unstubAllGlobals());

describe("the three answers", () => {
  it("reports what was answered against what was decided, and names the grain", async () => {
    stubReply3();
    renderScreen(<RepliesScreen />, "/replies");

    expect(await screen.findByText(/Of 60 threads this box has seen/)).toBeInTheDocument();
    // The grain distinction in one assertion: 60 threads against 109 decision rows,
    // because a thread is decided again whenever its evidence changes. A reader who
    // has seen the decision log will otherwise distrust the numbers.
    expect(screen.getByText(/One count per thread, not per decision/)).toBeInTheDocument();
    expect(screen.getByText(/109 rows/)).toBeInTheDocument();
  });

  it("shows replies sent beside threads answered, because they are different counts", async () => {
    // Five replies across two threads: a thread answered twice is the whole reason
    // this number is on the tile. If the two are ever rendered from one field, this
    // is the test that notices.
    stubReply3({ stats: { ...STATS, sent: 5, sends: { SENT: 5 }, threads_answered: 2 } });
    renderScreen(<RepliesScreen />, "/replies");

    expect(await screen.findByText("5 replies sent")).toBeInTheDocument();
  });

  it("says one reply, not one replies", async () => {
    stubReply3({ stats: { ...STATS, sent: 1, sends: { SENT: 1 }, threads_answered: 1 } });
    renderScreen(<RepliesScreen />, "/replies");

    expect(await screen.findByText("1 reply sent")).toBeInTheDocument();
  });

  it("names the outcomes that are not counted at all rather than hiding them", async () => {
    // `withheld_not_armed` and the three `skipped_*` codes are never written to the
    // store, so this screen structurally cannot see them. Saying so is the difference
    // between a limit and a lie.
    stubReply3();
    renderScreen(<RepliesScreen />, "/replies");

    expect(
      await screen.findByText(/are never written to the store/),
    ).toBeInTheDocument();
  });

  it("renders a zero Answered as a result rather than an alarm", async () => {
    stubReply3({ stats: { ...STATS, sent: 0, sends: {}, threads_answered: 0 } });
    renderScreen(<RepliesScreen />, "/replies");

    // "Answered" is also the ledger's family label, so anchor on the figure's own hint.
    expect(
      await screen.findByText(/A reply was delivered and the provider confirmed/),
    ).toBeInTheDocument();
    // On a box with sending unarmed, zero is the expected reading. Nothing on this
    // screen may announce it as a fault.
    for (const alert of screen.queryAllByRole("alert")) {
      expect(alert).not.toHaveTextContent(/Answered/);
    }
  });

  it("explains a zero Answered with the not-armed banner above the figures", async () => {
    stubReply3();
    const { container } = renderScreen(<RepliesScreen />, "/replies");

    const banner = await screen.findByText(
      "Sending is not armed — every gate runs, nothing is delivered",
    );
    const figure = screen.getByText(/A reply was delivered and the provider confirmed/);
    // Order matters: the explanation has to be read before the zero, or the zero reads
    // as the fault it is not.
    expect(
      banner.compareDocumentPosition(figure) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(container).toBeTruthy();
  });

  it("counts the union of both queues, never their sum", async () => {
    // The two backlogs overlap: a thread whose send went AMBIGUOUS and whose latest
    // outcome is `withheld_prior_send_ambiguous` is in both. 2 stuck sends and 22
    // withheld threads is 23 partners, not 24 -- and the server is what knows that.
    stubReply3({
      health: { ...HEALTH, send_backlog: 2, status: "degraded" },
      stats: { ...STATS, send_backlog: 2, waiting_on_a_human: 22, needs_a_human_threads: 23 },
    });
    renderScreen(<RepliesScreen />, "/replies");

    expect(await screen.findByText("23 threads need a person")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "See the queue" })).toBeInTheDocument();
    expect(screen.queryByText("24 threads need a person")).not.toBeInTheDocument();
  });

  it("reports an ask apart from an answer", async () => {
    // An ask is outbound mail carrying no answer. Folding it into Answered would
    // report a partner as answered who is still waiting to hear anything.
    stubReply3({
      stats: {
        ...STATS,
        threads_asked: 6,
        threads_not_answered: 52,
        information_requests: { SENT: 6 },
        information_sent: 6,
      },
    });
    renderScreen(<RepliesScreen />, "/replies");

    expect(
      await screen.findByText(/no findings were sent/),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/the partner was asked for what we need/i),
    ).toBeInTheDocument();
  });
});

describe("the reason ledger", () => {
  it("explains the historical drafted bucket rather than showing a placeholder", async () => {
    // The single largest bucket -- 57% of this box's decisions -- and until 2026-09-18
    // `/meta` had no sentence for it, so the client carried an override. It has a real
    // MEANINGS entry now and the override is gone; what must never appear either way is
    // the API's honest "no description recorded for this outcome".
    stubReply3();
    renderScreen(<RepliesScreen />, "/replies");

    expect(await screen.findByText(/from before sending became direct/)).toBeInTheDocument();
    expect(screen.queryByText(/no description recorded/)).not.toBeInTheDocument();
  });

  it("still counts the drafted rows as things nobody can act on", async () => {
    // The footnote vanished once `drafted` gained a family of its own, because
    // `isHistoricalOutcome` tested for `other`. The rows stayed; the explanation went.
    stubReply3();
    renderScreen(<RepliesScreen />, "/replies");

    expect(
      await screen.findByText(/62 of these predate the change to direct sending/),
    ).toBeInTheDocument();
  });

  it("leads with the reason as a sentence and keeps the code as provenance", async () => {
    stubReply3();
    renderScreen(<RepliesScreen />, "/replies");

    expect(
      await screen.findByText(/could not tell staging from production/),
    ).toBeInTheDocument();
    // The code is a link to the decisions behind it, not the headline.
    expect(
      screen.getByRole("link", { name: "refused_environment_unknown" }),
    ).toHaveAttribute("href", "/replies/log?outcome=refused_environment_unknown");
  });

  it("says how many rows can no longer recur", async () => {
    stubReply3();
    renderScreen(<RepliesScreen />, "/replies");

    expect(
      await screen.findByText(/62 of these predate the change to direct sending/),
    ).toBeInTheDocument();
  });
});

describe("when the diagnosis service is absent", () => {
  it("says which backend is missing and that provisioning is unaffected", async () => {
    stubFetchNothing();
    renderScreen(<RepliesScreen />, "/replies");

    expect(
      await screen.findByText("The diagnosis service is not answering"),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Provisioning is a separate service and is unaffected/),
    ).toBeInTheDocument();
  });
});

/** Nothing stubbed for :8093, so the harness answers 404 and the health probe fails. */
function stubFetchNothing() {
  vi.stubGlobal("fetch", async () =>
    new Response(JSON.stringify({ detail: "nope", code: "not_found", request_id: "t" }), {
      status: 404,
      headers: { "content-type": "application/json" },
    }),
  );
}

describe("closed threads", () => {
  it("are their own figure, not part of not answered", async () => {
    stubReply3({ stats: { ...STATS, threads_closed: 12, threads_not_answered: 46 } });
    renderScreen(<RepliesScreen />, "/replies");

    expect(await screen.findByText("Closed, no reply owed")).toBeInTheDocument();
    expect(screen.getByText("12")).toBeInTheDocument();
    expect(screen.getByText("46")).toBeInTheDocument();
  });
});
