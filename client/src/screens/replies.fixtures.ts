import { stubFetch } from "@/test/harness";

/**
 * Shared reply3 response bodies for the three screens that were split out of
 * DiagnosisScreen on 2026-09-18.
 *
 * All four bodies below are the live shapes, taken from the running service on
 * 2026-09-10 rather than invented — including the awkward part: `/stats` reports 62
 * `drafted` rows and `/meta` has no entry for that code at all.
 */
const HEALTH = {
  status: "ok",
  version: "0.1.0",
  send_armed: false,
  run_trigger_enabled: false,
  auth_enabled: false,
  state_store_present: true,
  gmail_token_present: true,
  send_backlog: 0,
  checks: [{ name: "sending", ok: true, detail: "not armed" }],
};

const META = {
  service: "server_issue_reply3",
  version: "0.1.0",
  docs_version: "4b18a8ba+f130e06f",
  endpoint_count: 148,
  outcomes: [
    { code: "sent", family: "sent", meaning: "the reply was sent to the partner" },
    {
      code: "drafted",
      family: "drafted",
      meaning:
        "a reply was written into the mailbox as a draft for a person to send -- the " +
        "historical behaviour, from before sending became direct",
    },
    {
      code: "refused_environment_unknown",
      family: "refused",
      meaning:
        "could not tell staging from production, and nothing in the request is provably wrong independently of it",
    },
    {
      code: "refused_production",
      family: "refused",
      meaning: "the request is against a different environment than the profile it was checked with",
    },
    {
      code: "refused_our_end",
      family: "refused",
      meaning: "the problem or the fix is on our side",
    },
    {
      code: "withheld_ambiguous_diagnosis",
      family: "withheld",
      meaning: "the thread carries more than one value for the field the reply corrects",
    },
    {
      code: "withheld_fact_guard",
      family: "withheld",
      meaning: "the model altered a fact on this ticket",
    },
    {
      code: "withheld_partner_unresolved",
      family: "withheld",
      meaning: "we could not establish whose request it is",
    },
  ],
  send_states: ["IN_PROGRESS", "SENT", "FAILED", "AMBIGUOUS"],
};

const STATS = {
  threads_processed: 109,
  outcomes: {
    drafted: 62,
    refused_environment_unknown: 29,
    refused_production: 9,
    refused_our_end: 3,
    withheld_ambiguous_diagnosis: 2,
    withheld_fact_guard: 1,
    withheld_partner_unresolved: 1,
    sent: 2,
  },
  // Sums to `threads_processed`, as the server guarantees it does.
  families: { drafted: 62, refused: 41, withheld: 4, sent: 2 },
  sends: { SENT: 2 },
  sent: 2,
  send_backlog: 0,
  // 109 decision rows over 60 threads: the grain distinction, in the fixture.
  threads_seen: 60,
  threads_answered: 2,
  threads_asked: 0,
  threads_not_answered: 58,
  information_requests: {},
  information_sent: 0,
  // 22 against a send backlog of 0 -- the gap this whole surface exists to close.
  waiting_on_a_human: 22,
  needs_a_human_threads: 22,
  last_processed_at: "2026-09-10T04:51:13.960459+00:00",
};

const THREADS = {
  items: [
    {
      thread_id: "1a085f8d2c4d59eb",
      diagnosis_id: "ff71161c2d720d3c",
      outcome: "refused_environment_unknown",
      meaning:
        "could not tell staging from production, and nothing in the request is provably wrong independently of it",
      family: "refused",
      detail: "environment_unknown: could not establish which environment",
      sent_message_id: null,
      processed_at: "2026-09-10T04:49:16.018818+00:00",
    },
  ],
  total: 109,
  page: 1,
  page_size: 25,
  pages: 5,
  has_next: true,
};

export function stubReply3(
  overrides: {
    health?: unknown;
    stats?: unknown;
    backlog?: unknown;
    threads?: unknown;
    waiting?: unknown;
    logChecks?: unknown;
  } = {},
) {
  stubFetch([
    { match: "8093/health", body: overrides.health ?? HEALTH },
    { match: "8093/api/v1/meta", body: META },
    { match: "8093/api/v1/stats", body: overrides.stats ?? STATS },
    // Most-specific first: `stubFetch` answers the first route whose `match` is a
    // SUBSTRING of the URL, so /threads/waiting must precede /threads -- otherwise
    // the waiting list is handed a Page<ThreadOut> and `rows.map` throws.
    { match: "8093/api/v1/threads/waiting", body: overrides.waiting ?? [] },
    { match: "8093/api/v1/threads", body: overrides.threads ?? THREADS },
    { match: "8093/api/v1/sends/backlog", body: overrides.backlog ?? [] },
    { match: "8093/api/v1/log-checks", body: overrides.logChecks ?? [] },
    {
      match: "8093/api/v1/runs/status",
      body: {
        api_run_active: false,
        run_lock_held: false,
        trigger_enabled: false,
        send_armed: false,
      },
    },
  ]);
}

export { HEALTH, META, STATS, THREADS };
