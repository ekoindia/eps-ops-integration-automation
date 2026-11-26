import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { CONFIG_STUB, META_STUB, renderScreen, stubFetch } from "@/test/harness";

import { App } from "./App";

afterEach(() => vi.unstubAllGlobals());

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
  corpus_enabled: true,
  corpus_present: true,
  run_in_progress: false,
};

const STATS = {
  generated_at: "2026-08-15T12:01:20.347739+00:00",
  total_requests: 4,
  by_stage: [
    { stage: "COMPLETED", count: 3 },
    { stage: "FAILED", count: 1 },
    { stage: "PARKED", count: 0 },
  ],
  completed_total: 3,
  completed_last_24h: 0,
  completed_last_7d: 0,
  completed_last_30d: 4,
  needs_attention: 0,
  blocked: 0,
  parked: 0,
  quarantined: 0,
  failed: 1,
  intake_by_outcome: { parsed: 1, unparsed: 0, ignored: 0, quarantined: 0 },
  intake_unresolved: 0,
  whitelist_by_outcome: {},
  whitelist_total: 0,
  last_activity_at: "2026-08-15T11:30:00.000000+00:00",
  run_in_progress: false,
  gates: {
    allow_account_creation: false,
    allow_application_accept: false,
    allow_ip_whitelist: false,
    allow_email_send: false,
  },
};

const DETAIL = {
  csp_code: "41930001",
  stage: "COMPLETED",
  attempts: 0,
  created_at: "2026-08-13T09:14:02+00:00",
  updated_at: "2026-08-13T09:22:04+00:00",
  completed_at: "2026-08-13T09:22:04+00:00",
  account_path: "created",
  has_credentials_draft: true,
  has_reply_draft: true,
  credentials_sent: true,
  reply_sent: true,
  last_error: null,
  threescale_account_id: "2445585343028",
  threescale_application_id: "1409627349836",
  gmail_thread_id: "19fd67c4ec1d9d33",
  transitions: [
    { from_stage: null, to_stage: "NEW", at: "2026-08-13T09:14:02+00:00", note: "request created" },
    {
      from_stage: "NEW",
      to_stage: "PARSED",
      at: "2026-08-13T09:14:09+00:00",
      note: "approval parsed",
    },
  ],
};

const emptyPage = { items: [], total: 0, page: 1, page_size: 50, pages: 0, has_next: false };

/** The diagnosis service (:8093) — a third backend with its own shapes. */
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

const REPLY3_META = {
  service: "server_issue_reply3",
  version: "0.1.0",
  docs_version: "4b18a8ba+f130e06f",
  endpoint_count: 148,
  outcomes: [{ code: "sent", family: "sent", meaning: "the reply was sent to the partner" }],
  send_states: ["IN_PROGRESS", "SENT", "FAILED", "AMBIGUOUS"],
};

const REPLY3_STATS = {
  threads_processed: 0,
  outcomes: {},
  families: {},
  sends: {},
  sent: 0,
  send_backlog: 0,
  threads_seen: 0,
  threads_answered: 0,
  threads_asked: 0,
  threads_not_answered: 0,
  information_requests: {},
  information_sent: 0,
  waiting_on_a_human: 0,
  needs_a_human_threads: 0,
  last_processed_at: null,
};

/**
 * Every :8093 route, listed before the unprefixed ones. `stubFetch` answers the first
 * match by substring, so a bare "/health" or "/api/v1/meta" entry would otherwise
 * capture the diagnosis service's calls and hand it a provisioning body.
 */
const REPLY3_ROUTES = [
  { match: "8093/health", body: REPLY3_HEALTH },
  { match: "8093/api/v1/meta", body: REPLY3_META },
  { match: "8093/api/v1/config", body: null, status: 404 },
  { match: "8093/api/v1/stats", body: REPLY3_STATS },
  { match: "8093/api/v1/threads/waiting", body: [] },
  { match: "8093/api/v1/threads", body: { ...emptyPage, page_size: 25 } },
  { match: "8093/api/v1/sends/backlog", body: [] },
  { match: "8093/api/v1/log-checks", body: [] },
  { match: "8093/api/v1/endpoints", body: { ...emptyPage, page_size: 25 } },
  {
    match: "8093/api/v1/runs/status",
    body: { api_run_active: false, run_lock_held: false, trigger_enabled: false, send_armed: false },
  },
];

/** Ordered most-specific first: /api/v1/requests would otherwise shadow the detail route. */
function stubEverything() {
  stubFetch([
    ...REPLY3_ROUTES,
    { match: "/api/v1/requests/41930001/whitelist-requests", body: [] },
    { match: "/api/v1/requests/41930001", body: DETAIL },
    { match: "/api/v1/requests", body: emptyPage },
    { match: "/api/v1/meta", body: META_STUB },
    { match: "/api/v1/config", body: CONFIG_STUB },
    { match: "/api/v1/stats", body: STATS },
    { match: "/api/v1/activity", body: emptyPage },
    { match: "/api/v1/intake", body: emptyPage },
    { match: "/api/v1/runs/status", body: { api_run_active: false, run_in_progress: false, trigger_enabled: false } },
    { match: "/health", body: HEALTH },
  ]);
}

/**
 * A smoke test over every route. It is not a substitute for looking at the screens,
 * but it does catch the class of failure that leaves a blank page with a stack trace
 * in the console — which is otherwise invisible until somebody opens the app.
 */
describe("every route mounts", () => {
  const routes: [string, string | RegExp][] = [
    ["/", /Phase 1 · Live credentials shared/],
    ["/provisioning", /Approvals into credentials/],
    ["/requests", /Narrow the list/],
    ["/requests/41930001", /Every stage change, oldest first/],
    ["/attention", /Nothing needs you/],
    ["/activity", /One partner, or all of them/],
    ["/replies", /Where decisions go/],
    ["/replies/log", /including the ones a later run superseded/],
    ["/replies/waiting", /No send needs a person/],
    ["/queue?tab=replies", /No send needs a person/],
    ["/replies/logs", /Nothing to check/],
    // The split left three screens where there was one; the old path still resolves.
    ["/diagnosis", /Where decisions go/],
    ["/endpoints", /Search the documented endpoints/],
    ["/about", /What this dashboard watches/],
    ["/settings", /Signed in/],
    ["/dev/kitchen-sink", /Every stage from/],
    ["/no-such-screen", /No such screen/],
  ];

  for (const [route, marker] of routes) {
    it(`renders ${route}`, async () => {
      stubEverything();
      renderScreen(<App />, route);
      await waitFor(() => expect(screen.getByText(marker)).toBeInTheDocument());
    });
  }
});

describe("the board's most important signals", () => {
  it("hides the Gmail banner while the token is present", async () => {
    stubEverything();
    renderScreen(<App />, "/provisioning");
    await waitFor(() =>
      expect(screen.getByText(/Approvals into credentials/)).toBeInTheDocument(),
    );
    expect(screen.queryByText(/Gmail token missing/)).not.toBeInTheDocument();
  });

  it("raises the most severe banner in the app when the token is gone", async () => {
    stubFetch([
      { match: "/api/v1/meta", body: META_STUB },
      { match: "/api/v1/config", body: CONFIG_STUB },
      { match: "/api/v1/stats", body: STATS },
      { match: "/api/v1/activity", body: emptyPage },
      { match: "/api/v1/runs/status", body: { api_run_active: false, run_in_progress: false, trigger_enabled: false } },
      { match: "/health", body: { ...HEALTH, status: "degraded", gmail_token_present: false } },
    ]);
    renderScreen(<App />, "/provisioning");
    expect(await screen.findByText("Gmail token missing — nothing can run")).toBeInTheDocument();
  });

  it("renders needs_attention as a result rather than a blank when it is zero", async () => {
    stubEverything();
    renderScreen(<App />, "/provisioning");
    expect(await screen.findByText("Nothing needs you")).toBeInTheDocument();
  });

  it("disables both run buttons with a visible reason when the trigger is off", async () => {
    stubEverything();
    renderScreen(<App />, "/provisioning");

    const dryRun = await screen.findByRole("button", { name: /dry run/i });
    const runOnce = screen.getByRole("button", { name: /run once/i });

    expect(dryRun).toBeDisabled();
    expect(runOnce).toBeDisabled();
    // The reason is visible text, not a tooltip and not a 403 to click into.
    expect(
      screen.getAllByText(/API_ALLOW_RUN_TRIGGER=1/).length,
    ).toBeGreaterThan(0);
  });
});

/**
 * The shell fronts two services that fail independently, so "is it up?" is two
 * questions. These cover the two consequences: what the rail offers, and what the
 * header claims.
 *
 * There was a third — the corpus API on :8092, which belongs to a repo not checked out
 * here. Its dot was gated on the PROVISIONING `/health` advertising it, a cross-service
 * coupling left over from the 2026-08-17 split; both went on 2026-09-18.
 */
/**
 * The sidebar has three states and only the narrowest costs React. These cover the
 * two things the CSS cannot: that the drawer says whether it is open, and that it
 * gets out of the way once it has been used.
 */
describe("the off-canvas sidebar", () => {
  const toggle = () => screen.getByRole("button", { name: "Sections" });

  it("says whether it is open", async () => {
    stubEverything();
    const user = userEvent.setup();
    renderScreen(<App />, "/");

    await waitFor(() => expect(toggle()).toBeInTheDocument());
    expect(toggle()).toHaveAttribute("aria-expanded", "false");

    await user.click(toggle());
    expect(toggle()).toHaveAttribute("aria-expanded", "true");
  });

  it("closes itself once you have navigated", async () => {
    stubEverything();
    const user = userEvent.setup();
    renderScreen(<App />, "/");

    await waitFor(() => expect(toggle()).toBeInTheDocument());
    await user.click(toggle());
    expect(toggle()).toHaveAttribute("aria-expanded", "true");

    // Leaving the drawer over the screen you just asked for is the classic phone-nav
    // bug: the destination is behind the thing that took you there.
    const rail = within(screen.getByRole("navigation", { name: "Sections" }));
    await user.click(rail.getByRole("link", { name: "Requests" }));
    await waitFor(() => expect(toggle()).toHaveAttribute("aria-expanded", "false"));
  });
});

describe("two backends, two verdicts", () => {
  it("reports each service separately in the header", async () => {
    stubEverything();
    renderScreen(<App />, "/");

    // Scoped to the header, because the service names also appear as sidebar labels and band
    // names now that the rail carries text. The claim being tested is unchanged: the
    // HEADER names each service, rather than collapsing two into one verdict.
    const header = () => within(screen.getByRole("banner"));
    await waitFor(() => expect(header().getByText("Live credentials shared")).toBeInTheDocument());
    expect(header().getByText("Diagnosis")).toBeInTheDocument();
    expect(screen.queryByText("Corpus")).not.toBeInTheDocument();
  });

  it("sends a bookmark to the removed support screen somewhere honest", async () => {
    stubEverything();
    renderScreen(<App />, "/support");

    // A redirect to the board, not a 404: the screen was removed, the dashboard was not.
    await waitFor(() =>
      expect(screen.getByText(/Phase 1 · Live credentials shared/)).toBeInTheDocument(),
    );
    expect(screen.queryByText(/No such screen/)).not.toBeInTheDocument();
  });

  it("offers the whole replies band while reply3 answers", async () => {
    stubEverything();
    renderScreen(<App />, "/");

    const rail = () => within(screen.getByRole("navigation", { name: "Sections" }));
    await waitFor(() =>
      expect(rail().getByRole("link", { name: "Replies" })).toBeInTheDocument(),
    );
    for (const name of ["Decision log", "Check our logs", "Endpoints"]) {
      expect(rail().getByRole("link", { name })).toBeInTheDocument();
    }
    // The band is its own group, so the rail's shape says which backend these read.
    expect(screen.getByRole("group", { name: "Replies" })).toBeInTheDocument();
  });

  it("withdraws only the reply3 rail icons when reply3 is unreachable", async () => {
    // Everything except :8093 is stubbed, so its health probe fails while provisioning
    // stays healthy. The dashboard must lose two icons, not a screen.
    stubFetch([
      { match: "8093", body: null, status: 503 },
      { match: "/api/v1/meta", body: META_STUB },
      { match: "/api/v1/config", body: CONFIG_STUB },
      { match: "/api/v1/stats", body: STATS },
      { match: "/api/v1/activity", body: emptyPage },
      {
        match: "/api/v1/runs/status",
        body: { api_run_active: false, run_in_progress: false, trigger_enabled: false },
      },
      { match: "/health", body: HEALTH },
    ]);
    renderScreen(<App />, "/");

    await waitFor(() =>
      expect(screen.getAllByText("unreachable").length).toBeGreaterThan(0),
    );
    // The whole replies band goes, plus Endpoints — four icons, not two.
    const rail = within(screen.getByRole("navigation", { name: "Sections" }));
    for (const name of [
      "Replies",
      "Topics",
      "Decision log",
      "Check our logs",
      "Endpoints",
    ]) {
      expect(rail.queryByRole("link", { name })).not.toBeInTheDocument();
    }
    // And the empty band leaves no orphan separator behind.
    expect(screen.queryByRole("group", { name: "Replies" })).not.toBeInTheDocument();
    // The board is untouched: a dead backend is not an outage of the dashboard, and the
    // provisioning column still renders its own numbers beside the explanation.
    expect(screen.getByText(/Phase 1 · Live credentials shared/)).toBeInTheDocument();
    expect(rail.getByRole("link", { name: "Operations" })).toBeInTheDocument();
    expect(rail.getByRole("link", { name: "Live credentials" })).toBeInTheDocument();
  });

  it("shows a waiting thread's subject and partner email so it can be found", async () => {
    stubFetch([
      {
        match: "8093/api/v1/threads/waiting",
        body: [
          {
            thread_id: "1a0a4693cc07f61a",
            diagnosis_id: "d1",
            outcome: "withheld_partner_unresolved",
            meaning: "partner could not be established",
            family: "withheld",
            detail: null,
            sent_message_id: null,
            processed_at: "2026-09-18T00:31:00+00:00",
            knowledge_version: null,
            subject: "AePS activation failing for 41930001",
            partner_email: "ravi@partner.example",
          },
        ],
      },
      ...REPLY3_ROUTES.filter((route) => route.match !== "8093/api/v1/threads/waiting"),
      { match: "/api/v1/meta", body: META_STUB },
      { match: "/api/v1/config", body: CONFIG_STUB },
      { match: "/api/v1/stats", body: STATS },
      { match: "/health", body: HEALTH },
    ]);
    renderScreen(<App />, "/replies/waiting");

    await waitFor(() =>
      expect(screen.getByText("AePS activation failing for 41930001")).toBeInTheDocument(),
    );
    expect(screen.getByText("ravi@partner.example")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Copy Partner email" })).toBeInTheDocument();
  });

  it("lists waiting threads newest first, under day headings, ten to a page", async () => {
    // Twelve threads on twelve days, served oldest first as the API serves them.
    const waitingRows = Array.from({ length: 12 }, (_, i) => ({
      thread_id: `thread-${String(i + 1).padStart(2, "0")}`,
      diagnosis_id: `d${i}`,
      outcome: "refused_environment_unknown",
      meaning: "could not tell staging from production",
      family: "refused",
      detail: null,
      sent_message_id: null,
      processed_at: `2026-09-${String(10 + i).padStart(2, "0")}T06:00:00+00:00`,
      knowledge_version: null,
      subject: `Ticket ${i + 1}`,
      partner_email: null,
    }));
    stubFetch([
      { match: "8093/api/v1/threads/waiting", body: waitingRows },
      ...REPLY3_ROUTES.filter((route) => route.match !== "8093/api/v1/threads/waiting"),
      { match: "/api/v1/meta", body: META_STUB },
      { match: "/api/v1/config", body: CONFIG_STUB },
      { match: "/api/v1/stats", body: STATS },
      { match: "/health", body: HEALTH },
    ]);
    const user = userEvent.setup();
    renderScreen(<App />, "/replies/waiting");

    await waitFor(() => expect(screen.getByText("Ticket 12")).toBeInTheDocument());
    const subjects = () =>
      screen.getAllByText(/^Ticket \d+$/).map((node) => node.textContent);
    // Newest (the 21st) on top; the two oldest are on page 2.
    expect(subjects()).toEqual([12, 11, 10, 9, 8, 7, 6, 5, 4, 3].map((n) => `Ticket ${n}`));
    expect(screen.getByText(/^21 Sept? 2026$/)).toBeInTheDocument();
    expect(screen.getByText(/page 1 of 2 · 12 threads/i)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(subjects()).toEqual(["Ticket 2", "Ticket 1"]);
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
  });

  it("badges the waiting rail icon when somebody is waiting", async () => {
    stubFetch([
      ...REPLY3_ROUTES.filter(
        (route) => route.match !== "8093/health" && route.match !== "8093/api/v1/stats",
      ),
      { match: "8093/health", body: { ...REPLY3_HEALTH, send_backlog: 3, status: "degraded" } },
      // Driven by /stats, not /health: `health.send_backlog` sees only stuck SENDS,
      // and on the live store that is 0 while 22 threads sit withheld with nobody
      // told -- a badge reading it is dark exactly when it matters.
      {
        match: "8093/api/v1/stats",
        body: { ...REPLY3_STATS, send_backlog: 3, waiting_on_a_human: 22, needs_a_human_threads: 24 },
      },
      { match: "/api/v1/meta", body: META_STUB },
      { match: "/api/v1/config", body: CONFIG_STUB },
      { match: "/api/v1/stats", body: STATS },
      { match: "/api/v1/activity", body: emptyPage },
      {
        match: "/api/v1/runs/status",
        body: { api_run_active: false, run_in_progress: false, trigger_enabled: false },
      },
      { match: "/health", body: HEALTH },
    ]);
    renderScreen(<App />, "/");

    // The badge is never the only signal — the label says what it means.
    await waitFor(() =>
      expect(
        within(screen.getByRole("navigation", { name: "Sections" })).getByRole("link", {
          // One rail item for both queues since 2026-10-11.
          name: "Needs a person — work is waiting",
        }),
      ).toBeInTheDocument(),
    );
    // A service reporting its own trouble is degraded, not unreachable. Different facts.
    // The word appears twice on purpose — the header dot and the board column both say
    // it, and they say it from the SAME `reachability()` so they cannot disagree.
    expect(screen.getAllByText("degraded").length).toBe(2);
    expect(screen.queryByText("unreachable")).not.toBeInTheDocument();
  });
  it("badges the log-check rail icon only while a thread needs our logs read", async () => {
    stubFetch([
      ...REPLY3_ROUTES.filter((route) => route.match !== "8093/api/v1/stats"),
      { match: "8093/api/v1/stats", body: { ...REPLY3_STATS, log_checks_open: 2 } },
      { match: "/api/v1/meta", body: META_STUB },
      { match: "/api/v1/config", body: CONFIG_STUB },
      { match: "/api/v1/stats", body: STATS },
      { match: "/api/v1/activity", body: emptyPage },
      {
        match: "/api/v1/runs/status",
        body: { api_run_active: false, run_in_progress: false, trigger_enabled: false },
      },
      { match: "/health", body: HEALTH },
    ]);
    renderScreen(<App />, "/");

    const rail = () => within(screen.getByRole("navigation", { name: "Sections" }));
    await waitFor(() =>
      expect(
        rail().getByRole("link", { name: "Check our logs — work is waiting" }),
      ).toBeInTheDocument(),
    );
    // The combined queue item is still there, lit or not by its own numbers.
    expect(rail().getByRole("link", { name: /^Needs a person/ })).toBeInTheDocument();
  });
});
