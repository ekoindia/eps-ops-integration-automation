/**
 * Every read in the app, with its polling interval.
 *
 * The intervals come from the backend contract's own table, not from taste.
 * Nothing here is real-time: the pipeline acts once an hour, so a 30-second lag is
 * invisible. `refetchIntervalInBackground` is false everywhere — a board left open
 * on a second monitor overnight must not poll a thousand times into a hidden tab.
 */
import {
  useMutation,
  useQuery,
  useQueryClient,
  type UseQueryOptions,
} from "@tanstack/react-query";

import type { AuthedUser } from "./auth";
import { apiFetch, reply3ApiFetch, type ApiError } from "./client";
import type {
  ActivityEntry,
  Config,
  Health,
  IntakeOut,
  Meta,
  Page,
  RequestDetail,
  RequestSummary,
  RunJob,
  RunMode,
  RunStatus,
  EndpointOut,
  Reply3Config,
  Reply3Health,
  Reply3Meta,
  Reply3RunJob,
  Reply3RunLog,
  Reply3RunMode,
  Reply3RunStatus,
  Reply3Stats,
  SendOut,
  CategoryThread,
  LogCheck,
  LogCheckIn,
  LogCheckStatus,
  PeriodKey,
  Reply3Categories,
  Stats,
  ReviewIn,
  ReviewOut,
  ThreadDetail,
  ThreadOut,
  WhitelistOut,
} from "./types";

/** Poll intervals, in milliseconds. One place, so a change is one edit. */
export const POLL = {
  health: 60_000,
  stats: 25_000,
  activity: 30_000,
  runsStatus: 30_000,
  runJob: 2_500,
  // reply3 acts on a 3-hourly cron rather than every 15 minutes, so its reads are
  // slower still. The run log is the exception: it is only mounted while somebody is
  // watching a run, and a log that lags 30s reads as a hung run.
  reply3Health: 60_000,
  reply3Stats: 45_000,
  reply3Threads: 45_000,
  reply3RunsStatus: 30_000,
  reply3RunLog: 5_000,
  // A queue that only moves when a run does, and a run is 3-hourly.
  reply3Waiting: 60_000,
  // Categories move only when a run reads new mail, which is hourly.
  reply3Categories: 60_000,
  // Written by the same hourly run; a person's mark refetches it at once.
  reply3LogChecks: 60_000,
} as const;

export const queryKeys = {
  health: ["health"] as const,
  me: ["me"] as const,
  meta: ["meta"] as const,
  config: ["config"] as const,
  stats: ["stats"] as const,
  requests: (params: unknown) => ["requests", params] as const,
  request: (code: string) => ["request", code] as const,
  requestWhitelist: (code: string) => ["request-whitelist", code] as const,
  activity: (params: unknown) => ["activity", params] as const,
  intake: (params: unknown) => ["intake", params] as const,
  runStatus: ["run-status"] as const,
  runJob: (id: string) => ["run-job", id] as const,
  reply3Health: ["reply3-health"] as const,
  reply3Meta: ["reply3-meta"] as const,
  reply3Config: ["reply3-config"] as const,
  reply3Stats: ["reply3-stats"] as const,
  reply3Threads: (params: unknown) => ["reply3-threads", params] as const,
  reply3Thread: (id: string) => ["reply3-thread", id] as const,
  reply3Backlog: ["reply3-backlog"] as const,
  reply3Waiting: ["reply3-waiting"] as const,
  reply3LogChecks: (status: LogCheckStatus) => ["reply3-log-checks", status] as const,
  reply3LogChecksAll: ["reply3-log-checks"] as const,
  reply3Categories: (period: string) => ["reply3-categories", period] as const,
  reply3CategoryThreads: (params: unknown) => ["reply3-category-threads", params] as const,
  reply3Endpoints: (params: unknown) => ["reply3-endpoints", params] as const,
  reply3RunStatus: ["reply3-run-status"] as const,
  reply3RunJob: (id: string) => ["reply3-run-job", id] as const,
  reply3RunLog: (lines: number) => ["reply3-run-log", lines] as const,
};

/** Shared shape for a background-polled read that must pause with the tab. */
function polled<T>(
  intervalMs: number,
): Pick<
  UseQueryOptions<T, ApiError>,
  "refetchInterval" | "refetchIntervalInBackground" | "staleTime"
> {
  return {
    refetchInterval: intervalMs,
    refetchIntervalInBackground: false,
    staleTime: intervalMs / 2,
  };
}

// ---------------------------------------------------------------- probe & summary

/** The only unauthenticated route, so it is also the "is the backend there?" probe. */
export function useHealth() {
  return useQuery<Health, ApiError>({
    queryKey: queryKeys.health,
    queryFn: () => apiFetch<Health>("/health"),
    ...polled<Health>(POLL.health),
  });
}

/**
 * Fetched once at startup. Every stage label, filter option and colour is driven
 * from this — a stage added next month must render as a labelled chip, not a blank.
 */
export function useMeta() {
  return useQuery<Meta, ApiError>({
    queryKey: queryKeys.meta,
    queryFn: () => apiFetch<Meta>("/api/v1/meta"),
    staleTime: Infinity,
    gcTime: Infinity,
  });
}

export function useConfig() {
  return useQuery<Config, ApiError>({
    queryKey: queryKeys.config,
    queryFn: () => apiFetch<Config>("/api/v1/config"),
    staleTime: Infinity,
    gcTime: Infinity,
  });
}

/**
 * One call on purpose. A summary assembled from six calls can show six different
 * moments, and the moment where `parked` has cleared but `blocked` has not yet
 * refreshed is exactly the one that sends somebody looking for a problem that is gone.
 */
export function useStats(enabled = true) {
  return useQuery<Stats, ApiError>({
    queryKey: queryKeys.stats,
    queryFn: () => apiFetch<Stats>("/api/v1/stats"),
    enabled,
    ...polled<Stats>(POLL.stats),
  });
}

// ---------------------------------------------------------------------- requests

export interface RequestFilters {
  stage?: string[];
  account_path?: string;
  q?: string;
  created_after?: string;
  created_before?: string;
  has_error?: boolean;
  sort?: string;
  order?: "asc" | "desc";
  page?: number;
  page_size?: number;
}

export function useRequests(filters: RequestFilters) {
  return useQuery<Page<RequestSummary>, ApiError>({
    queryKey: queryKeys.requests(filters),
    queryFn: () =>
      apiFetch<Page<RequestSummary>>("/api/v1/requests", { query: { ...filters } }),
    placeholderData: (previous) => previous,
    staleTime: 10_000,
  });
}

export function useRequest(code: string) {
  return useQuery<RequestDetail, ApiError>({
    queryKey: queryKeys.request(code),
    queryFn: () => apiFetch<RequestDetail>(`/api/v1/requests/${encodeURIComponent(code)}`),
    enabled: code.length > 0,
    retry: false, // a 400 "not a CSP code" and a 404 are both final answers
    staleTime: 10_000,
  });
}

/** A bare list, not a Page: the route is `response_model=list[WhitelistOut]`. */
export function useRequestWhitelist(code: string, enabled = true) {
  return useQuery<WhitelistOut[], ApiError>({
    queryKey: queryKeys.requestWhitelist(code),
    queryFn: () =>
      apiFetch<WhitelistOut[]>(`/api/v1/requests/${encodeURIComponent(code)}/whitelist-requests`),
    enabled: enabled && code.length > 0,
    retry: false,
  });
}

/**
 * The only write on a request. Moves PARKED -> FAILED and resets the attempt count;
 * it does NOT start a run. Any stage other than PARKED returns 409.
 */
export function useRevive() {
  const client = useQueryClient();
  return useMutation<RequestDetail, ApiError, string>({
    mutationFn: (code) =>
      apiFetch<RequestDetail>(`/api/v1/requests/${encodeURIComponent(code)}/revive`, {
        method: "POST",
      }),
    onSuccess: (detail) => {
      client.setQueryData(queryKeys.request(detail.csp_code), detail);
      void client.invalidateQueries({ queryKey: ["requests"] });
      void client.invalidateQueries({ queryKey: queryKeys.stats });
      void client.invalidateQueries({ queryKey: queryKeys.health });
      void client.invalidateQueries({ queryKey: ["activity"] });
    },
  });
}

// ---------------------------------------------------------------------- activity

export interface ActivityFilters {
  csp_code?: string;
  page?: number;
  page_size?: number;
}

export function useActivity(filters: ActivityFilters, enabled = true) {
  return useQuery<Page<ActivityEntry>, ApiError>({
    queryKey: queryKeys.activity(filters),
    queryFn: () => apiFetch<Page<ActivityEntry>>("/api/v1/activity", { query: { ...filters } }),
    enabled,
    placeholderData: (previous) => previous,
    ...polled<Page<ActivityEntry>>(POLL.activity),
  });
}

// ------------------------------------------------------------------------ intake

export interface IntakeFilters {
  outcome?: string;
  needs_human?: boolean;
  q?: string;
  page?: number;
  page_size?: number;
}

export function useIntake(filters: IntakeFilters, enabled = true) {
  return useQuery<Page<IntakeOut>, ApiError>({
    queryKey: queryKeys.intake(filters),
    queryFn: () => apiFetch<Page<IntakeOut>>("/api/v1/intake", { query: { ...filters } }),
    enabled,
    placeholderData: (previous) => previous,
    staleTime: 15_000,
  });
}

/**
 * Marks one unreadable mail as handled. The row keeps its `unparsed` outcome — only
 * `resolved_at` is set, because the mail really was unreadable and rewriting that
 * would erase the evidence of the parser gap. There is deliberately no bulk resolve.
 */
export function useResolveIntake() {
  const client = useQueryClient();
  return useMutation<IntakeOut, ApiError, { messageId: string; note?: string }>({
    mutationFn: ({ messageId, note }) =>
      apiFetch<IntakeOut>(`/api/v1/intake/${encodeURIComponent(messageId)}/resolve`, {
        method: "POST",
        body: note ? { note } : {},
      }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["intake"] });
      void client.invalidateQueries({ queryKey: queryKeys.stats });
      void client.invalidateQueries({ queryKey: queryKeys.health });
    },
  });
}

// -------------------------------------------------------------------------- runs

export function useRunStatus() {
  return useQuery<RunStatus, ApiError>({
    queryKey: queryKeys.runStatus,
    queryFn: () => apiFetch<RunStatus>("/api/v1/runs/status"),
    ...polled<RunStatus>(POLL.runsStatus),
  });
}

/** Polls at 2.5s only while the job is running; a real run takes minutes. */
export function useRunJob(jobId: string | null) {
  return useQuery<RunJob, ApiError>({
    queryKey: queryKeys.runJob(jobId ?? ""),
    queryFn: () => apiFetch<RunJob>(`/api/v1/runs/${encodeURIComponent(jobId ?? "")}`),
    enabled: Boolean(jobId),
    // Not while the job errors: jobs live in the API's memory, so after a restart
    // the id is a 404 forever and the stale "running" data would poll it forever.
    refetchInterval: (query) =>
      query.state.data?.status === "running" && !query.state.error ? POLL.runJob : false,
    refetchIntervalInBackground: true, // the run keeps going whether or not you watch
  });
}

export function useLaunchRun() {
  const client = useQueryClient();
  return useMutation<RunJob, ApiError, { mode: RunMode }>({
    mutationFn: ({ mode }) => apiFetch<RunJob>("/api/v1/runs", { method: "POST", body: { mode } }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: queryKeys.runStatus });
    },
  });
}

// --------------------------------------------------------------- issue diagnosis
//
// Everything below calls `reply3ApiFetch`: the issue-diagnosis service
// (`server_issue_reply3`, port 8093) is a separate process with its own store, its own
// `/health` and its own gates. It shares nothing with provisioning but the API key, so
// its absence must not blank a screen that reads the other one — every hook here is
// `retry: false` and every caller renders its own unreachable state.

/**
 * The signed-in account, for the Settings screen to name.
 *
 * `retry: false` because the one interesting failure here is a 401, and `apiFetch`
 * has already cleared the token by the time this sees it — retrying would fire two
 * more requests at a session that is over.
 */
export function useMe(enabled = true) {
  return useQuery<AuthedUser, ApiError>({
    queryKey: queryKeys.me,
    queryFn: () => apiFetch<AuthedUser>("/api/v1/auth/me"),
    enabled,
    retry: false,
    staleTime: 60_000,
  });
}

/** Unauthenticated, so it doubles as the "is reply3 on this box?" probe. */
export function useReply3Health(enabled = true) {
  return useQuery<Reply3Health, ApiError>({
    queryKey: queryKeys.reply3Health,
    queryFn: () => reply3ApiFetch<Reply3Health>("/health"),
    enabled,
    retry: false,
    ...polled<Reply3Health>(POLL.reply3Health),
  });
}

/**
 * The outcome vocabulary. Fetched once and held, because every row on the diagnosis
 * screen reads it: the API serves each outcome code with its sentence and family
 * precisely so the dashboard does not ship its own copy of the list and render
 * `withheld_fact_guard` raw the day that block is added.
 */
export function useReply3Meta(enabled = true) {
  return useQuery<Reply3Meta, ApiError>({
    queryKey: queryKeys.reply3Meta,
    queryFn: () => reply3ApiFetch<Reply3Meta>("/api/v1/meta"),
    enabled,
    retry: false,
    staleTime: Infinity,
    gcTime: Infinity,
  });
}

export function useReply3Config(enabled = true) {
  return useQuery<Reply3Config, ApiError>({
    queryKey: queryKeys.reply3Config,
    queryFn: () => reply3ApiFetch<Reply3Config>("/api/v1/config"),
    enabled,
    retry: false,
    staleTime: Infinity,
    gcTime: Infinity,
  });
}

/** One call, so the ledger and the headline count cannot describe two different moments. */
export function useReply3Stats(enabled = true) {
  return useQuery<Reply3Stats, ApiError>({
    queryKey: queryKeys.reply3Stats,
    queryFn: () => reply3ApiFetch<Reply3Stats>("/api/v1/stats"),
    enabled,
    retry: false,
    ...polled<Reply3Stats>(POLL.reply3Stats),
  });
}

export interface ThreadFilters {
  outcome?: string;
  /** A prefix filter server-side: `refused` matches every `refused_*` code. */
  family?: string;
  page?: number;
  page_size?: number;
}

export function useReply3Threads(filters: ThreadFilters, enabled = true) {
  return useQuery<Page<ThreadOut>, ApiError>({
    queryKey: queryKeys.reply3Threads(filters),
    queryFn: () =>
      reply3ApiFetch<Page<ThreadOut>>("/api/v1/threads", { query: { ...filters } }),
    enabled,
    retry: false,
    placeholderData: (previous) => previous,
    ...polled<Page<ThreadOut>>(POLL.reply3Threads),
  });
}

/** What partners wrote in about, for one IST window. */
export function useReply3Categories(period: PeriodKey, enabled = true) {
  return useQuery<Reply3Categories, ApiError>({
    queryKey: queryKeys.reply3Categories(period),
    queryFn: () =>
      reply3ApiFetch<Reply3Categories>("/api/v1/categories", { query: { period } }),
    enabled,
    retry: false,
    placeholderData: (previous) => previous,
    ...polled<Reply3Categories>(POLL.reply3Categories),
  });
}

export interface CategoryThreadFilters {
  period: PeriodKey;
  group?: string;
  topic?: string;
  page?: number;
  page_size?: number;
}

/**
 * The conversations behind one category count. Built from the inbox, not from
 * decisions, so account mail -- which writes no decision row -- is listed too.
 */
export function useReply3CategoryThreads(filters: CategoryThreadFilters, enabled = true) {
  return useQuery<Page<CategoryThread>, ApiError>({
    queryKey: queryKeys.reply3CategoryThreads(filters),
    queryFn: () =>
      reply3ApiFetch<Page<CategoryThread>>("/api/v1/categories/threads", {
        query: { ...filters },
      }),
    enabled,
    retry: false,
    placeholderData: (previous) => previous,
    ...polled<Page<CategoryThread>>(POLL.reply3Categories),
  });
}

/**
 * Every decision and every send attempt on one thread. An unknown id is a 200 with
 * empty lists, never a 404 — a thread id is something a person pastes in from a mail,
 * and "this box has never seen that thread" is a true answer worth rendering as such.
 */
export function useReply3Thread(threadId: string | null) {
  return useQuery<ThreadDetail, ApiError>({
    queryKey: queryKeys.reply3Thread(threadId ?? ""),
    queryFn: () =>
      reply3ApiFetch<ThreadDetail>(`/api/v1/threads/${encodeURIComponent(threadId ?? "")}`),
    enabled: Boolean(threadId),
    retry: false,
  });
}

/**
 * Mark one sent reply right or wrong (owner, 2026-10-07). Writes one review row and
 * nothing else: the API refuses a message this box did not send on the thread, and
 * the route can neither send nor arm anything.
 */
export function useReply3ReviewReply(threadId: string) {
  const client = useQueryClient();
  return useMutation<ReviewOut, ApiError, ReviewIn>({
    mutationFn: (review) =>
      reply3ApiFetch<ReviewOut>(`/api/v1/threads/${encodeURIComponent(threadId)}/reviews`, {
        method: "POST",
        body: review,
      }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: queryKeys.reply3Thread(threadId) });
      void client.invalidateQueries({ queryKey: queryKeys.reply3Stats });
    },
  });
}

/**
 * Sends nothing automatic will touch again: ambiguous, stuck, or refused up to the
 * attempt limit. Unpaged by design — a backlog long enough to need a pager is an
 * incident, and the answer to an incident is not a second page.
 */
export function useReply3Backlog(enabled = true) {
  return useQuery<SendOut[], ApiError>({
    queryKey: queryKeys.reply3Backlog,
    queryFn: () => reply3ApiFetch<SendOut[]>("/api/v1/sends/backlog"),
    enabled,
    retry: false,
    staleTime: 30_000,
  });
}

export interface EndpointFilters {
  q?: string;
  category?: string;
  page?: number;
  page_size?: number;
}

/** The pinned documentation snapshot — what this service thinks it knows. */
/**
 * Threads the partner got nothing on, and that no later run will revisit.
 *
 * Unpaged because the API serves it unpaged, for the reason the send backlog is:
 * a queue long enough to need a pager is an incident. This is the larger half of
 * "needs a human" -- on the live store, 22 threads against a send backlog of 0.
 */
export function useReply3Waiting(enabled = true) {
  return useQuery<ThreadOut[], ApiError>({
    queryKey: queryKeys.reply3Waiting,
    queryFn: () => reply3ApiFetch<ThreadOut[]>("/api/v1/threads/waiting"),
    enabled,
    retry: false,
    ...polled<ThreadOut[]>(POLL.reply3Waiting),
  });
}

/**
 * Threads whose latest partner message points at our side, so our server logs are
 * worth reading (owner, 2026-10-08). The same answer the staff notice gives, kept.
 * Unpaged, for the reason the waiting queue is.
 */
export function useReply3LogChecks(status: LogCheckStatus, enabled = true) {
  return useQuery<LogCheck[], ApiError>({
    queryKey: queryKeys.reply3LogChecks(status),
    queryFn: () => reply3ApiFetch<LogCheck[]>("/api/v1/log-checks", { query: { status } }),
    enabled,
    retry: false,
    placeholderData: (previous) => previous,
    ...polled<LogCheck[]>(POLL.reply3LogChecks),
  });
}

/**
 * A person says they have read our logs for a thread. Writes three columns of one row
 * and nothing else: it cannot send, arm, or take the thread off the waiting queue.
 */
export function useReply3MarkLogsChecked() {
  const client = useQueryClient();
  return useMutation<LogCheck, ApiError, { threadId: string } & LogCheckIn>({
    mutationFn: ({ threadId, note }) =>
      reply3ApiFetch<LogCheck>(`/api/v1/log-checks/${encodeURIComponent(threadId)}`, {
        method: "POST",
        body: { note },
      }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: queryKeys.reply3LogChecksAll });
      void client.invalidateQueries({ queryKey: queryKeys.reply3Stats });
    },
  });
}

export function useReply3Endpoints(filters: EndpointFilters, enabled = true) {
  return useQuery<Page<EndpointOut>, ApiError>({
    queryKey: queryKeys.reply3Endpoints(filters),
    queryFn: () =>
      reply3ApiFetch<Page<EndpointOut>>("/api/v1/endpoints", { query: { ...filters } }),
    enabled,
    retry: false,
    placeholderData: (previous) => previous,
    staleTime: 5 * 60_000,
  });
}

export function useReply3RunStatus(enabled = true) {
  return useQuery<Reply3RunStatus, ApiError>({
    queryKey: queryKeys.reply3RunStatus,
    queryFn: () => reply3ApiFetch<Reply3RunStatus>("/api/v1/runs/status"),
    enabled,
    retry: false,
    ...polled<Reply3RunStatus>(POLL.reply3RunsStatus),
  });
}

/** Polls at 2.5s only while the job runs; a real run OCRs attachments and calls an LLM per ticket. */
export function useReply3RunJob(jobId: string | null) {
  return useQuery<Reply3RunJob, ApiError>({
    queryKey: queryKeys.reply3RunJob(jobId ?? ""),
    queryFn: () =>
      reply3ApiFetch<Reply3RunJob>(`/api/v1/runs/${encodeURIComponent(jobId ?? "")}`),
    enabled: Boolean(jobId),
    retry: false,
    refetchInterval: (query) =>
      query.state.data?.status === "running" && !query.state.error ? POLL.runJob : false,
    refetchIntervalInBackground: true, // the run keeps going whether or not you watch
  });
}

/**
 * The operator log tail. Only mounted while somebody has it open — it is up to 2000
 * lines of text, and nothing on a status board should stream a log file it is not showing.
 */
export function useReply3RunLog(lines: number, enabled: boolean) {
  return useQuery<Reply3RunLog, ApiError>({
    queryKey: queryKeys.reply3RunLog(lines),
    queryFn: () => reply3ApiFetch<Reply3RunLog>("/api/v1/runs/log", { query: { lines } }),
    enabled,
    retry: false,
    refetchInterval: POLL.reply3RunLog,
    refetchIntervalInBackground: false,
  });
}

/**
 * The only write on this API, and it is gated off by default.
 *
 * Neither mode can arm a deployment that is not already armed: `--send` is unreachable
 * over HTTP, and `dry-run` passes `--no-send`, which forces sending off whatever `.env`
 * says. So the worst this can do on an armed box is start, early, the run cron would
 * have started anyway. Arming stays an act performed on the box, by a person, in a file.
 */
export function useReply3LaunchRun() {
  const client = useQueryClient();
  return useMutation<Reply3RunJob, ApiError, { mode: Reply3RunMode; threads?: string[] }>({
    mutationFn: ({ mode, threads }) =>
      reply3ApiFetch<Reply3RunJob>("/api/v1/runs", {
        method: "POST",
        body: { mode, threads: threads ?? [] },
      }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: queryKeys.reply3RunStatus });
    },
  });
}
