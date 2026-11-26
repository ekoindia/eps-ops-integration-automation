import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { CONFIG_STUB, renderScreen, stubFetch } from "@/test/harness";

import { OperationsScreen } from "./OperationsScreen";
import { STATS as REPLY3_STATS } from "./replies.fixtures";

afterEach(() => vi.unstubAllGlobals());

/** Live 2026-08-15 shapes for the provisioning side. */
const HEALTH = {
  status: "ok",
  version: "0.1.0",
  dry_run: false,
  account_creation_enabled: false,
  application_accept_enabled: false,
  ip_whitelist_enabled: false,
  email_send_enabled: false,
  state_store_present: true,
  gmail_token_present: true,
  blocked_count: 0,
  parked_count: 0,
  unparsed_count: 0,
  auth_enabled: false,
  run_trigger_enabled: false,
  run_in_progress: false,
};

const STATS = {
  generated_at: "2026-08-15T12:01:20.347739+00:00",
  total_requests: 4,
  by_stage: [{ stage: "COMPLETED", count: 3 }],
  completed_total: 3,
  completed_last_24h: 0,
  completed_last_7d: 0,
  completed_last_30d: 4,
  needs_attention: 0,
  blocked: 0,
  parked: 0,
  quarantined: 0,
  failed: 1,
  intake_by_outcome: {},
  intake_unresolved: 0,
  whitelist_by_outcome: {},
  whitelist_total: 0,
  last_activity_at: "2026-08-15T11:30:00.000000+00:00",
  run_in_progress: false,
  gates: CONFIG_STUB.gates,
};

const REPLY3_HEALTH = {
  status: "ok",
  version: "0.1.0",
  send_armed: false,
  run_trigger_enabled: false,
  auth_enabled: false,
  state_store_present: true,
  gmail_token_present: true,
  send_backlog: 0,
  checks: [],
};

const emptyPage = { items: [], total: 0, page: 1, page_size: 50, pages: 0, has_next: false };

function stub(
  overrides: {
    provisioning?: boolean;
    reply3?: boolean;
    stats?: unknown;
    provisioningStats?: unknown;
    categories?: unknown;
  } = {},
) {
  const routes: { match: string; body: unknown; status?: number }[] = [];
  // :8093 first — `stubFetch` matches by substring, so a bare "/health" would
  // otherwise capture the diagnosis service and hand it a provisioning body.
  if (overrides.reply3 === false) {
    routes.push({ match: "8093", body: null, status: 503 });
  } else {
    routes.push(
      { match: "8093/health", body: REPLY3_HEALTH },
      { match: "8093/api/v1/stats", body: overrides.stats ?? REPLY3_STATS },
      ...(overrides.categories ? [{ match: "8093/api/v1/categories", body: overrides.categories }] : []),
      { match: "8093/api/v1/threads", body: emptyPage },
    );
  }
  if (overrides.provisioning === false) {
    routes.push({ match: "/api/v1", body: null, status: 503 }, { match: "/health", body: null, status: 503 });
  } else {
    routes.push(
      { match: "/api/v1/stats", body: overrides.provisioningStats ?? STATS },
      { match: "/api/v1/config", body: CONFIG_STUB },
      { match: "/api/v1/activity", body: emptyPage },
      { match: "/health", body: HEALTH },
    );
  }
  stubFetch(routes);
}

describe("two services, side by side", () => {
  it("links the log-check queue beside the tickets and never adds it in", async () => {
    // 4 threads need our logs read, and most of them are also among the 22 waiting:
    // a total of 26 would count the same partners twice.
    stub({ stats: { ...REPLY3_STATS, log_checks_open: 4 } });
    renderScreen(<OperationsScreen />, "/");

    const logs = await screen.findByRole("link", { name: /threads need a log check/ });
    expect(logs).toHaveTextContent("4");
    expect(logs).toHaveAttribute("href", "/replies/logs");
    expect(screen.getByRole("link", { name: /partner tickets/ })).toHaveTextContent("22");
    expect(screen.queryByText("26")).not.toBeInTheDocument();
  });

  it("shows no log-check link while nothing needs one", async () => {
    stub();
    renderScreen(<OperationsScreen />, "/");

    await screen.findByRole("link", { name: /partner tickets/ });
    expect(screen.queryByRole("link", { name: /log check/ })).not.toBeInTheDocument();
  });

  it("names both and never adds their queues together", async () => {
    stub();
    renderScreen(<OperationsScreen />, "/");

    await waitFor(() => expect(screen.getByText(/Phase 1 · Live credentials shared/)).toBeInTheDocument());
    expect(screen.getByText(/Phase 2 · Replies/)).toBeInTheDocument();
  });

  it("names both queues in the headline and never totals them", async () => {
    // 5 parked CSP codes and 22 waiting partners are answered by different people; a
    // headline reading 27 would send both of them looking at the wrong list.
    stub({ provisioningStats: { ...STATS, needs_attention: 5, parked: 5 } });
    renderScreen(<OperationsScreen />, "/");

    const creds = await screen.findByRole("link", { name: /credential requests/ });
    expect(creds).toHaveTextContent("5");
    await waitFor(() =>
      expect(screen.getByRole("link", { name: /partner tickets/ })).toHaveTextContent("22"),
    );
    expect(screen.queryByText("27")).not.toBeInTheDocument();
  });

  it("counts partners answered and replies sent as two numbers on one tile", async () => {
    // Two threads, five replies: the Answered tile's big number is partners, the line
    // under it is what went out. A thread answered twice makes them disagree, and the
    // tile has to be honest about which is which.
    stub({ stats: { ...REPLY3_STATS, sent: 5, sends: { SENT: 5 }, threads_answered: 2 } });
    renderScreen(<OperationsScreen />, "/");

    await waitFor(() => expect(screen.getByText("Of 60 threads owed a reply")).toBeInTheDocument());
    expect(screen.getByText(/5 replies sent/)).toBeInTheDocument();
  });

  it("shows the union of both reply queues, not the send backlog alone", async () => {
    // The bug this test exists for: the card read `health.send_backlog`, which is 0
    // on the live store while 22 threads sit withheld with nobody told — so the board
    // said "nobody is waiting" on the same box whose report said 22.
    stub();
    renderScreen(<OperationsScreen />, "/");

    const queue = await screen.findByRole("link", { name: /partner tickets/ });
    await waitFor(() => expect(queue).toHaveTextContent("22"));
    expect(queue).toHaveTextContent(/22 threads got no reply/);
    expect(queue).toHaveAttribute("href", "/queue?tab=replies");
  });

  it("counts reply threads the way the report does, not decision rows", async () => {
    // Two screens of one dashboard disagreeing about how many partners were answered
    // is worse than either number alone.
    stub();
    renderScreen(<OperationsScreen />, "/");

    await waitFor(() => expect(screen.getByText("Of 60 threads owed a reply")).toBeInTheDocument());
    expect(screen.getByText(/109 decisions behind these threads/)).toBeInTheDocument();
  });
});

describe("when one backend is missing", () => {
  it("keeps the provisioning column and explains the replies one", async () => {
    stub({ reply3: false });
    renderScreen(<OperationsScreen />, "/");

    expect(
      await screen.findByText("The diagnosis service is not answering"),
    ).toBeInTheDocument();
    // The other column is untouched — a dead backend is not an outage of the board.
    expect(screen.getByText(/Phase 1 · Live credentials shared/)).toBeInTheDocument();
    expect(screen.getByText(/Provisioning column is a different service/)).toBeInTheDocument();
  });

  it("does the mirror case for provisioning", async () => {
    stub({ provisioning: false });
    renderScreen(<OperationsScreen />, "/");

    expect(
      await screen.findByText("The provisioning service is not answering"),
    ).toBeInTheDocument();
    expect(screen.getByText(/Phase 2 · Replies/)).toBeInTheDocument();
  });
});

describe("a quiet box is not a broken box", () => {
  it("reports zero completions in 24h without any alarm", async () => {
    // `completed_last_24h` is very often 0 on a healthy box, and so is Answered.
    stub();
    renderScreen(<OperationsScreen />, "/");

    await waitFor(() => expect(screen.getByText(/A quiet week is normal/)).toBeInTheDocument());
    expect(screen.queryAllByRole("alert")).toHaveLength(0);

    // The empty credentials queue is drawn quiet, not in the call-to-act colour.
    const quiet = await screen.findByRole("link", { name: /credential requests/ });
    expect(quiet.className).toMatch(/queueQuiet/);
  });

  it("gives reply3 no staleness verdict, however old its last decision", async () => {
    // Provisioning's cron is known and `liveness.ts` encodes it. reply3's schedule is
    // not served by its API, so inventing a threshold would warn on a healthy box.
    stub();
    renderScreen(<OperationsScreen />, "/");

    await waitFor(() =>
      expect(screen.getByText(/quiet is not read as broken here/)).toBeInTheDocument(),
    );
  });
});

describe("threads closed without a reply from us", () => {
  it("leaves them out of the percentage and names them under the gauge", async () => {
    // 60 seen, 2 answered, 20 closed: 2 of the 40 owed a reply is 5%, where counting
    // the closed ones against the service would have read 3%. The rack read 57% for
    // 29 of 39 owed on 2026-09-23 -- that is the bug this pins.
    stub({
      stats: { ...REPLY3_STATS, threads_closed: 20, threads_not_answered: 38 },
    });
    renderScreen(<OperationsScreen />, "/");

    expect(await screen.findByText("5% answered")).toBeInTheDocument();
    expect(screen.getByText("Of 40 threads owed a reply")).toBeInTheDocument();
    expect(screen.getByText("Closed, no reply owed")).toBeInTheDocument();
  });

  it("does not add a closed row to the legend when nothing was closed", async () => {
    stub();
    renderScreen(<OperationsScreen />, "/");

    expect(await screen.findByText("Of 60 threads owed a reply")).toBeInTheDocument();
    expect(screen.queryByText("Closed, no reply owed")).not.toBeInTheDocument();
  });
});

describe("the provisioning cron's last run", () => {
  it("is read from the run heartbeat, not from the last stage change", async () => {
    // 2026-09-23: the card read the 17:30 stage change for 90 minutes while the cron ran
    // every 15, because a run that finds no work moves no stage.
    stub({
      provisioningStats: {
        ...STATS,
        last_activity_at: "2026-09-23T12:00:00.000000+00:00", // 17:30 IST
        last_run_at: "2026-09-23T13:30:11.000000+00:00", // 19:00 IST
        last_run_ok: true,
      },
    });
    renderScreen(<OperationsScreen />, "/");

    expect(await screen.findByText("19:00 IST")).toBeInTheDocument();
    expect(screen.getByText("Last run")).toBeInTheDocument();
    expect(screen.getByText(/Last stage change 17:30 IST/)).toBeInTheDocument();
  });

  it("says never when no run has stamped a heartbeat yet", async () => {
    stub({ provisioningStats: { ...STATS, last_run_at: null, last_run_ok: null } });
    renderScreen(<OperationsScreen />, "/");

    expect(await screen.findByText(/No run recorded yet/)).toBeInTheDocument();
  });
});

describe("mail by period", () => {
  const window = (received: number, creds: number, partner: number, other: number, replies: number) => ({
    since: "x",
    messages_received: received * 2,
    emails_received: received,
    creds_share: creds,
    partner_tickets: partner,
    other,
    threads_handled: partner,
    replies_sent: replies,
    asks_sent: 0,
  });

  function stubPeriods() {
    stub({
      provisioningStats: {
        ...STATS,
        periods: {
          today: { since: "x", received: 1, credentials_shared: 1, ips_whitelisted: 0 },
          last_7_days: { since: "x", received: 3, credentials_shared: 2, ips_whitelisted: 0 },
          month_to_date: { since: "x", received: 6, credentials_shared: 5, ips_whitelisted: 0 },
        },
      },
      stats: {
        ...REPLY3_STATS,
        periods: {
          today: window(10, 1, 6, 3, 4),
          last_7_days: window(50, 3, 30, 17, 20),
          month_to_date: window(90, 6, 55, 29, 40),
        },
      },
    });
  }

  const part = (label: string) =>
    screen.getByText(label, { selector: "dt" }).parentElement as HTMLElement;

  it("shows today's inbox split and what each phase did with it", async () => {
    stubPeriods();
    renderScreen(<OperationsScreen />);

    const heading = await screen.findByRole("heading", { name: /arrived today/ });
    await waitFor(() => expect(heading).toHaveTextContent("10 conversations arrived today"));
    expect(part("Credentials share")).toHaveTextContent("1");
    expect(part("Partner tickets")).toHaveTextContent("6");
    expect(part("Partner tickets")).toHaveTextContent("4 replies sent");
    expect(part("Other mail")).toHaveTextContent("3");
    await waitFor(() => expect(part("Credentials share")).toHaveTextContent("1 live credentials shared"));
  });

  it("switches the whole section to the chosen window", async () => {
    stubPeriods();
    renderScreen(<OperationsScreen />);
    await screen.findByRole("heading", { name: /10 conversations arrived today/ });

    fireEvent.click(screen.getByRole("button", { name: "Last 7 days" }));
    expect(screen.getByRole("button", { name: "Last 7 days" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("heading", { name: /50 conversations arrived in the last 7 days/ })).toBeInTheDocument();
    expect(part("Partner tickets")).toHaveTextContent("30");
    expect(part("Credentials share")).toHaveTextContent("2 live credentials shared");
  });

  it("reads zero rather than breaking when a backend predates the field", async () => {
    stub();
    renderScreen(<OperationsScreen />);
    expect(await screen.findByRole("heading", { name: /0 conversations arrived today/ })).toBeInTheDocument();
  });

  it("shows every email that came in, apart from the conversation count", async () => {
    stubPeriods();
    renderScreen(<OperationsScreen />);
    const section = await screen.findByRole("region", { name: "Emails received" });
    // 20 emails across 10 conversations today: follow-ups count, and both are named.
    await waitFor(() => expect(section).toHaveTextContent(/Today\s*20\s*in 10 conversations/));
    expect(section).toHaveTextContent(/Last 7 days\s*100/);
    expect(section).toHaveTextContent(/Month to date\s*180/);
  });
});

describe("top topics on the board", () => {
  it("lists the biggest topics for the chosen period and links to them", async () => {
    stub({
      categories: {
        period: "today",
        since: "x",
        total: 6,
        groups: [
          { key: "bbps", label: "BBPS & recharge", count: 4, answered: 0, asked: 0, waiting: 0, with_staff: 0, creds_shared: 0, topics: [] },
          { key: "access", label: "Access & keys", count: 2, answered: 0, asked: 0, waiting: 0, with_staff: 0, creds_shared: 0, topics: [] },
        ],
      },
    });
    renderScreen(<OperationsScreen />);
    const link = await screen.findByRole("link", { name: /BBPS & recharge/ });
    expect(link).toHaveAttribute("href", "/replies/topics?period=today&group=bbps");
    expect(link).toHaveTextContent("4");
    expect(screen.getByRole("link", { name: "All topics" })).toHaveAttribute(
      "href",
      "/replies/topics?period=today",
    );
  });

  it("shows nothing when no topic has been counted", async () => {
    stub();
    renderScreen(<OperationsScreen />);
    await screen.findByRole("heading", { name: /arrived today/ });
    expect(screen.queryByText("What partners wrote about")).not.toBeInTheDocument();
  });
});

describe("the mail split follows the topic categories", () => {
  it("counts account mail as partner mail, so the card and its topic list agree", async () => {
    stub({
      categories: {
        period: "today",
        since: "x",
        total: 7,
        groups: [
          { key: "onboarding", label: "Onboarding (Phase 1)", count: 2, answered: 0, asked: 0, waiting: 0, with_staff: 0, creds_shared: 0, topics: [] },
          { key: "access", label: "Access & keys", count: 3, answered: 0, asked: 0, waiting: 0, with_staff: 0, creds_shared: 0, topics: [] },
          { key: "other", label: "Other", count: 2, answered: 0, asked: 0, waiting: 0, with_staff: 0, creds_shared: 0, topics: [] },
        ],
      },
    });
    renderScreen(<OperationsScreen />);
    const heading = await screen.findByRole("heading", { name: /arrived today/ });
    await waitFor(() => expect(heading).toHaveTextContent("7 conversations arrived today"));
    const part = (label: string) =>
      screen.getByText(label, { selector: "dt" }).parentElement as HTMLElement;
    expect(part("Credentials share")).toHaveTextContent("2");
    // The three access requests are partner mail, not "other".
    expect(part("Partner tickets")).toHaveTextContent("3");
    expect(part("Other mail")).toHaveTextContent("2");
  });
});
