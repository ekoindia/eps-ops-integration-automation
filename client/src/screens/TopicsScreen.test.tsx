import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { renderScreen, stubFetch } from "@/test/harness";

import { TopicsScreen } from "./TopicsScreen";

afterEach(() => vi.unstubAllGlobals());

const group = (key: string, label: string, count: number, topics: [string, number][]) => ({
  key,
  label,
  count,
  answered: key === "bbps" ? 2 : 0,
  asked: 0,
  waiting: key === "bbps" ? 1 : 0,
  with_staff: key === "access" ? 3 : 0,
  creds_shared: 0,
  topics: topics.map(([topicLabel, topicCount]) => ({
    label: topicLabel,
    count: topicCount,
    endpoint_slug: "",
  })),
});

const CATEGORIES = {
  period: "today",
  since: "2026-10-06T18:30:00+00:00",
  total: 9,
  groups: [
    group("bbps", "BBPS & recharge", 5, [
      ["Fetch BBPS Bill", 3],
      ["Pay BBPS Bill", 2],
    ]),
    group("access", "Access & keys", 3, [["IP whitelisting", 3]]),
    group("other", "Other", 1, [["Not matched", 1]]),
  ],
};

const thread = (id: string, subject: string, status: string) => ({
  thread_id: id,
  first_message_at: "2026-10-07T05:00:00+00:00",
  group: "bbps",
  group_label: "BBPS & recharge",
  topic: "Fetch BBPS Bill",
  basis: "url",
  endpoint_slug: "bbps-fetch-bill",
  status,
  subject,
  partner_email: "dev@partner.example",
});

const DEFAULT_ITEMS = [
  thread("t1", "Fetch bill fails for BESCOM", "answered"),
  thread("t2", "Bill fetch 461", "waiting"),
];

function stub(categories: unknown = CATEGORIES, items: unknown[] = DEFAULT_ITEMS) {
  const calls: string[] = [];
  stubFetch([
    // Before the shorter path: stubFetch matches by substring, first hit wins.
    {
      match: "8093/api/v1/categories/threads",
      body: {
        items,
        total: items.length,
        page: 1,
        page_size: 15,
        pages: 1,
        has_next: false,
      },
    },
    { match: "8093/api/v1/categories", body: categories },
    { match: "8093/api/v1/threads/", body: { thread_id: "t1", history: [], sends: [] } },
  ]);
  const original = globalThis.fetch;
  vi.stubGlobal("fetch", (input: RequestInfo | URL, init?: RequestInit) => {
    calls.push(String(input));
    return original(input, init);
  });
  return calls;
}

describe("what partners write about", () => {
  it("ranks the groups and opens the biggest one", async () => {
    stub();
    renderScreen(<TopicsScreen />, "/replies/topics");

    expect(await screen.findByRole("heading", { name: /9 conversations today/ })).toBeInTheDocument();
    const rows = screen.getAllByRole("button", { pressed: true });
    expect(rows[0]).toHaveTextContent("Today");
    expect(rows.some((row) => row.textContent?.includes("BBPS & recharge"))).toBe(true);
    expect(screen.getByRole("button", { name: /BBPS & recharge/ })).toHaveTextContent(
      /2 answered, 1 waiting/,
    );
    // The detail shows the chosen group's topics and its conversations.
    expect(screen.getByRole("heading", { name: "BBPS & recharge" })).toBeInTheDocument();
    const topics = screen.getByRole("group", { name: "Topics" });
    expect(within(topics).getByRole("button", { name: /Fetch BBPS Bill/ })).toHaveTextContent("3");
    await waitFor(() => expect(screen.getByText("Fetch bill fails for BESCOM")).toBeInTheDocument());
    expect(screen.getByText("Waiting on a person")).toBeInTheDocument();
  });

  it("asks the API for the chosen group, topic and period", async () => {
    const calls = stub();
    renderScreen(<TopicsScreen />, "/replies/topics");
    await screen.findByRole("heading", { name: /9 conversations today/ });

    fireEvent.click(screen.getByRole("button", { name: /Access & keys/ }));
    await waitFor(() =>
      expect(calls.some((url) => url.includes("categories/threads") && url.includes("group=access"))).toBe(true),
    );

    fireEvent.click(screen.getByRole("button", { name: "Last 7 days" }));
    await waitFor(() =>
      expect(calls.some((url) => url.includes("/categories?") && url.includes("period=last_7_days"))).toBe(true),
    );
  });

  it("shows an approval whose creds Phase 1 mailed as Creds shared", async () => {
    stub(CATEGORIES, [thread("a1", "TRADELINKS PRIVATE LIMITED_57520001", "creds_shared")]);
    renderScreen(<TopicsScreen />, "/replies/topics");
    await waitFor(() =>
      expect(screen.getByText("TRADELINKS PRIVATE LIMITED_57520001")).toBeInTheDocument(),
    );
    expect(screen.getByText("Creds shared")).toBeInTheDocument();
    expect(screen.queryByText("Sent to staff")).not.toBeInTheDocument();
  });

  it("says plainly when nothing has come in", async () => {
    stub({ ...CATEGORIES, total: 0, groups: [] });
    renderScreen(<TopicsScreen />, "/replies/topics");
    expect(await screen.findByText("Nothing has come in today")).toBeInTheDocument();
  });

  it("explains a backend that is not answering", async () => {
    stubFetch([{ match: "8093", body: null, status: 503 }]);
    renderScreen(<TopicsScreen />, "/replies/topics");
    expect(await screen.findByText("The diagnosis service is not answering")).toBeInTheDocument();
  });
});
