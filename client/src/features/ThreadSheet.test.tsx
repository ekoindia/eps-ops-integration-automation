import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { renderScreen, stubFetch } from "@/test/harness";

import { ThreadSheet } from "./ThreadSheet";

afterEach(() => vi.unstubAllGlobals());

const SENT = {
  idempotency_key: "k1",
  thread_id: "t1",
  diagnosis_id: "d1",
  status: "SENT",
  provider_message_id: "msg-1",
  decision: "SEND_ALLOWED",
  detail: "",
  attempts: 1,
  needs_a_human: false,
  created_at: "2026-10-07T04:00:00+00:00",
  updated_at: "2026-10-07T04:00:00+00:00",
};

function stubThread(reviews: unknown[] = []) {
  stubFetch([
    { match: "8093/api/v1/threads/t1/reviews", body: { provider_message_id: "msg-1", verdict: "wrong", note: "", reviewer: "", reviewed_at: "2026-10-07T05:00:00+00:00" } },
    {
      match: "8093/api/v1/threads/t1",
      body: { thread_id: "t1", history: [], sends: [SENT], information: null, subject: null, partner_email: null, reviews },
    },
  ]);
}

describe("marking a sent reply", () => {
  it("asks whether the reply was right, and posts the verdict", async () => {
    stubThread();
    renderScreen(<ThreadSheet threadId="t1" onClose={() => {}} />);
    expect(await screen.findByText("Was this reply right?")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Wrong" }));
    await waitFor(() => {
      const calls = (globalThis.fetch as unknown as { mock: { calls: [string, RequestInit?][] } }).mock.calls;
      const post = calls.find(([url, init]) => String(url).includes("/reviews") && init?.method === "POST");
      expect(post).toBeTruthy();
      expect(JSON.parse(String(post?.[1]?.body))).toMatchObject({ provider_message_id: "msg-1", verdict: "wrong" });
    });
  });

  it("shows an earlier verdict", async () => {
    stubThread([{ provider_message_id: "msg-1", verdict: "right", note: "", reviewer: "priya.mehta@eko.co.in", reviewed_at: "2026-10-07T05:00:00+00:00" }]);
    renderScreen(<ThreadSheet threadId="t1" onClose={() => {}} />);
    expect(await screen.findByText("Marked right by priya.mehta@eko.co.in")).toBeInTheDocument();
  });
});
