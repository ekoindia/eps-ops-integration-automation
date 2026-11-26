import { screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { CONFIG_STUB, META_STUB, renderScreen, stubFetch } from "@/test/harness";

import { RequestsScreen } from "./RequestsScreen";

afterEach(() => vi.unstubAllGlobals());

const EMPTY_PAGE = {
  items: [],
  total: 0,
  page: 1,
  page_size: 50,
  // pages is 0 when nothing matched — NOT 1. Rendering "page 1 of 1" over an empty
  // table tells the reader there is a page of results they somehow cannot see.
  pages: 0,
  has_next: false,
};

const ONE_ROW = {
  items: [
    {
      csp_code: "41930001",
      stage: "FAILED",
      attempts: 6,
      created_at: "2026-08-14T11:47:56.514419+00:00",
      updated_at: "2026-08-14T11:47:56.514419+00:00",
      completed_at: null,
      account_path: "reused",
      has_credentials_draft: true,
      has_reply_draft: true,
      credentials_sent: false,
      reply_sent: false,
      last_error: "illegal transition FAILED -> COMPLETED",
    },
  ],
  total: 1,
  page: 1,
  page_size: 50,
  pages: 1,
  has_next: false,
};

function stub(page: unknown) {
  stubFetch([
    { match: "/api/v1/meta", body: META_STUB },
    { match: "/api/v1/config", body: CONFIG_STUB },
    { match: "/api/v1/requests", body: page },
  ]);
}

describe("pages === 0", () => {
  it("renders an empty state and never a pager reading 'page 1 of 1'", async () => {
    stub(EMPTY_PAGE);
    renderScreen(<RequestsScreen />, "/requests");

    expect(await screen.findByText("No requests at all")).toBeInTheDocument();
    expect(screen.queryByText(/page 1 of/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("distinguishes 'nothing matched this filter' from 'nothing at all'", async () => {
    stub(EMPTY_PAGE);
    renderScreen(<RequestsScreen />, "/requests?stage=PARKED");

    expect(await screen.findByText("No requests match this filter")).toBeInTheDocument();
    // The second case offers a way out; the first has nothing to clear.
    expect(screen.getAllByRole("button", { name: /clear filters/i }).length).toBeGreaterThan(0);
  });
});

describe("a populated table", () => {
  it("shows the attempt count against the cap without exceeding it", async () => {
    stub(ONE_ROW);
    renderScreen(<RequestsScreen />, "/requests");

    // A live row really does carry 6 attempts against a cap of 3.
    expect(await screen.findByText(/6 \/ 3 · at the cap/)).toBeInTheDocument();
  });

  it("drives the delivery tick from credentials_sent, not from the draft flag", async () => {
    stub(ONE_ROW);
    renderScreen(<RequestsScreen />, "/requests");

    // has_credentials_draft is true and credentials_sent is false: only the second
    // is proof of delivery, so this row must not read as sent.
    expect(await screen.findByText("not sent")).toBeInTheDocument();
    expect(screen.queryByText(/^sent$/)).not.toBeInTheDocument();
  });

  it("reads FAILED as self-healing rather than as an alarm", async () => {
    stub(ONE_ROW);
    renderScreen(<RequestsScreen />, "/requests");

    await waitFor(() => expect(screen.getAllByText("Will retry").length).toBeGreaterThan(0));
    expect(screen.queryByText("Failed")).not.toBeInTheDocument();
  });
});
