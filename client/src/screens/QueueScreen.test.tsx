import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { CONFIG_STUB, renderScreen, stubFetch } from "@/test/harness";

import { QueueScreen } from "./QueueScreen";

afterEach(() => vi.unstubAllGlobals());

const page = { items: [], total: 0, page: 1, page_size: 50, pages: 0, has_next: false };

function stub(credentials: number, replies: number) {
  stubFetch([
    { match: "8093/api/v1/stats", body: { needs_a_human_threads: replies, waiting_on_a_human: replies, send_backlog: 0 } },
    { match: "8093/api/v1/threads/waiting", body: [] },
    { match: "8093/api/v1/sends/backlog", body: [] },
    { match: "8093/health", body: { status: "ok", checks: [] } },
    { match: "/api/v1/stats", body: { needs_attention: credentials, parked: credentials, quarantined: 0, intake_unresolved: 0, by_stage: [] } },
    { match: "/api/v1/config", body: CONFIG_STUB },
    { match: "/api/v1", body: page },
  ]);
}

describe("one queue page, one tab per service", () => {
  it("shows both counts side by side and never adds them", async () => {
    stub(3, 22);
    renderScreen(<QueueScreen />, "/queue");
    const tabs = within(screen.getByRole("tablist", { name: "Queue" }));
    await waitFor(() => expect(tabs.getByRole("tab", { name: /Partner replies/ })).toHaveTextContent("22"));
    expect(tabs.getByRole("tab", { name: /Live credentials/ })).toHaveTextContent("3");
    expect(screen.queryByText("25")).not.toBeInTheDocument();
  });

  it("opens the tab the link asked for and switches on click", async () => {
    stub(3, 22);
    renderScreen(<QueueScreen />, "/queue?tab=replies");
    const tabs = within(screen.getByRole("tablist", { name: "Queue" }));
    expect(tabs.getByRole("tab", { name: /Partner replies/ })).toHaveAttribute("aria-selected", "true");
    fireEvent.click(tabs.getByRole("tab", { name: /Live credentials/ }));
    expect(tabs.getByRole("tab", { name: /Live credentials/ })).toHaveAttribute("aria-selected", "true");
  });
});
