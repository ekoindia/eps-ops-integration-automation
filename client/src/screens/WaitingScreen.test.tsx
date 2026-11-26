import { screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { renderScreen } from "@/test/harness";

import { HEALTH, STATS, stubReply3 } from "./replies.fixtures";
import { WaitingScreen } from "./WaitingScreen";

afterEach(() => vi.unstubAllGlobals());

const AMBIGUOUS_SEND = {
  idempotency_key: "k1",
  thread_id: "1a07bbc4345e8b23",
  diagnosis_id: "c3fc3edbe48c9208",
  status: "AMBIGUOUS",
  provider_message_id: "",
  decision: "send",
  detail: "provider neither confirmed nor denied",
  attempts: 1,
  needs_a_human: true,
  created_at: "2026-09-10T04:00:00+00:00",
  updated_at: "2026-09-10T04:00:00+00:00",
};

const WITHHELD_THREAD = {
  // The thread this whole surface exists for: blocked on 2026-09-10, then
  // `skipped_duplicate` on every run for four days because the evidence had not
  // changed -- correct and invisible at the same time -- until the partner wrote
  // in again and a person answered by hand.
  thread_id: "1a08124d817a0f4a",
  diagnosis_id: "aa11bb22cc33dd44",
  outcome: "withheld_ambiguous_diagnosis",
  meaning: "the thread holds two values for one field and we could not tell which is live",
  family: "withheld",
  detail: "two candidate values for initiator_id",
  sent_message_id: null,
  processed_at: "2026-09-10T04:00:00+00:00",
};

describe("an empty queue", () => {
  it("reads as an achievement in both sections, not as two empty tables", async () => {
    stubReply3();
    renderScreen(<WaitingScreen />, "/replies/waiting");

    expect(await screen.findByText("No partner is waiting on a person")).toBeInTheDocument();
    expect(screen.getByText("No send needs a person")).toBeInTheDocument();
    // And neither must be announced as something needing attention.
    expect(screen.queryByText(/need a person$/)).not.toBeInTheDocument();
  });
});

describe("a thread nobody ever answered", () => {
  it("lists it with its reason and a copyable thread id", async () => {
    stubReply3({ waiting: [WITHHELD_THREAD] });
    renderScreen(<WaitingScreen />, "/replies/waiting");

    expect(await screen.findByText("1a08124d817a0f4a")).toBeInTheDocument();
    expect(screen.getByText(/two values for one field/)).toBeInTheDocument();
    expect(screen.getByText("withheld_ambiguous_diagnosis")).toBeInTheDocument();
  });

  it("offers no action on the row, because there is no API for one", async () => {
    stubReply3({ waiting: [WITHHELD_THREAD] });
    renderScreen(<WaitingScreen />, "/replies/waiting");

    await screen.findByText("1a08124d817a0f4a");
    // Nothing reachable over HTTP may arm or retry a send, and a dismiss control
    // would let a thread vanish from the queue while the partner is still waiting.
    for (const name of [/retry/i, /resend/i, /release/i, /dismiss/i, /mark as/i, /send now/i]) {
      expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
    }
  });

  it("states the selection rule, because it is subtle enough to distrust", async () => {
    stubReply3({ waiting: [WITHHELD_THREAD] });
    renderScreen(<WaitingScreen />, "/replies/waiting");

    await screen.findByText("1a08124d817a0f4a");
    expect(
      screen.getByRole("button", { name: /How is this list chosen/ }),
    ).toBeInTheDocument();
  });

  it("never sums the two lists on screen", async () => {
    stubReply3({ waiting: [WITHHELD_THREAD], backlog: [AMBIGUOUS_SEND] });
    renderScreen(<WaitingScreen />, "/replies/waiting");

    await screen.findByText("1a08124d817a0f4a");
    // The two queues overlap, so only the server can combine them. This screen
    // shows them apart and points at the report for the union.
    expect(screen.getByText(/they are not added together here/)).toBeInTheDocument();
  });
});

describe("a queue with rows in it", () => {
  it("explains that an ambiguous send is never retried", async () => {
    stubReply3({
      health: { ...HEALTH, send_backlog: 1, status: "degraded" },
      backlog: [AMBIGUOUS_SEND],
    });
    renderScreen(<WaitingScreen />, "/replies/waiting");

    // The reason it is here at all: the partner may already have the reply, so
    // retrying would be the duplicate-mail failure the send table exists to prevent.
    await waitFor(() =>
      expect(screen.getAllByText(/partner may already have it/).length).toBeGreaterThan(0),
    );
  });

  it("offers the thread id and no action on the row", async () => {
    stubReply3({
      health: { ...HEALTH, send_backlog: 1, status: "degraded" },
      backlog: [AMBIGUOUS_SEND],
    });
    renderScreen(<WaitingScreen />, "/replies/waiting");

    // The thread id IS the affordance — it is what you paste into Gmail. There is no
    // retry, release or dismiss control anywhere, because no API exists for one and
    // adding a dead button would be a lie about what this screen can do.
    expect(await screen.findByText("1a07bbc4345e8b23")).toBeInTheDocument();
    for (const name of [/retry/i, /resend/i, /release/i, /dismiss/i, /mark as/i]) {
      expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
    }
  });
});

describe("when the diagnosis service is absent", () => {
  it("says so without blaming provisioning", async () => {
    vi.stubGlobal("fetch", async () =>
      new Response(JSON.stringify({ detail: "nope", code: "not_found", request_id: "t" }), {
        status: 404,
        headers: { "content-type": "application/json" },
      }),
    );
    renderScreen(<WaitingScreen />, "/replies/waiting");

    expect(
      await screen.findByText("The diagnosis service is not answering"),
    ).toBeInTheDocument();
  });
});

describe("threads closed without a reply from us", () => {
  it("says how many left the list, and why, instead of shrinking silently", async () => {
    stubReply3({
      stats: {
        ...STATS,
        closed_threads: { closed_answered_by_person: 4, closed_out_of_scope: 8 },
      },
    });
    renderScreen(<WaitingScreen />, "/replies/waiting");

    expect(
      await screen.findByText(
        "Closed without a reply from us: 4 answered by a person, 8 not an API ticket.",
      ),
    ).toBeInTheDocument();
  });

  it("says nothing when nothing was closed", async () => {
    stubReply3();
    renderScreen(<WaitingScreen />, "/replies/waiting");

    expect(await screen.findByText("No partner is waiting on a person")).toBeInTheDocument();
    expect(screen.queryByText(/Closed without a reply from us/)).not.toBeInTheDocument();
  });
});
