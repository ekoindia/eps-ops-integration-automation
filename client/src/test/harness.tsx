import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, type RenderResult } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { vi } from "vitest";
import type { ReactElement } from "react";

/**
 * Renders a screen with the providers it expects, against a stubbed `fetch`.
 *
 * Retries are off and there is no cache between tests, so a test observes exactly
 * the one response it stubbed.
 */
export function renderScreen(ui: ReactElement, route = "/"): RenderResult {
  const client = new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: 0, staleTime: 0, refetchInterval: false },
      mutations: { retry: false },
    },
  });

  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter
        initialEntries={[route]}
        future={{ v7_startTransition: true, v7_relativeSplatPath: true }}
      >
        {ui}
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

type Route = { match: string; body: unknown; status?: number };

/** Stubs `fetch`, answering the first route whose `match` is a substring of the URL. */
export function stubFetch(routes: Route[]): void {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      const route = routes.find((candidate) => url.includes(candidate.match));
      const status = route?.status ?? (route ? 200 : 404);
      const body = route
        ? route.body
        : { detail: `no stub for ${url}`, code: "not_found", request_id: "test" };

      return {
        ok: status >= 200 && status < 300,
        status,
        headers: new Headers({ "X-Request-ID": "test-request-id" }),
        text: async () => JSON.stringify(body),
      } as unknown as Response;
    }),
  );
}

/** A `/api/v1/meta` payload with the stages the tests reference. */
export const META_STUB = {
  version: "1.0.0",
  stages: [
    { stage: "COMPLETED", rank: 8, terminal: true, severity: "done", description: "" },
    { stage: "FAILED", rank: -1, terminal: false, severity: "error", description: "" },
    { stage: "BLOCKED", rank: -1, terminal: false, severity: "queue", description: "" },
    { stage: "PARKED", rank: -1, terminal: true, severity: "error", description: "" },
  ],
  run_results: [],
  intake_outcomes: [],
  whitelist_outcomes: [],
  corpus_verdicts: [],
  offerable_verdicts: [],
};

export const CONFIG_STUB = {
  version: "1.0.0",
  dry_run: false,
  gates: {
    allow_account_creation: false,
    allow_application_accept: false,
    allow_ip_whitelist: false,
    allow_email_send: false,
  },
  credential_recipient_override_set: false,
  max_attempts: 3,
  max_sends_per_run: 1,
  run_timeout_seconds: 1800,
  gmail_search_window: "7d",
  process_only_after: "2026-08-06",
  approval_sender: "onboarding.teamsupport@eko.co.in",
  gmail_account: "eps.support@eko.co.in",
  api: {
    auth_enabled: false,
    cors_origins: [],
    default_page_size: 50,
    max_page_size: 200,
    run_trigger_enabled: false,
    // Still served by the provisioning API; nothing in the dashboard reads them
    // since the corpus screen was removed. They go when the backend stops sending them.
    corpus_enabled: true,
    docs_enabled: true,
  },
};
