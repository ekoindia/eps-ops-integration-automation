/**
 * The typed fetch client.
 *
 * Three things here are load-bearing and easy to undo by accident:
 *
 *   1. `ApiError` carries `code` as well as `detail`. Every branch in the UI reads
 *      `code`; `detail` is prose and gets reworded server-side without warning.
 *   2. Authentication is a bearer token from `POST /api/v1/auth/login`, held in
 *      `session.ts` and sent to BOTH backends — they verify with one shared
 *      `JWT_SECRET`, so a single login covers the dashboard. There is no refresh: the
 *      token expires and the next 401 sends you back to the login screen. When a server
 *      has no `JWT_SECRET` configured auth is off, every route answers without a header,
 *      and no token is an error — that is what `auth_enabled` on `/health` reports.
 *   3. There are TWO backends behind this one client, each its own process on its
 *      own port, and each is a package in this repo. `API_BASE_URL` is the provisioning
 *      API (`eko_provision`, `server_creds_share`, :8080/:8091); `REPLY3_API_BASE_URL`
 *      is the issue-diagnosis API (`server_issue_reply3`, :8093). `apiFetch` takes an
 *      optional `baseUrl` so one function serves both.
 *
 *      There was a third — the corpus/LLM API on :8092, package `eko_corpus`, which
 *      belongs to `server_issue_reply`, the reply2 repo. That repo is not checked out
 *      here, so nothing in this working tree could ever start it and the screen reading
 *      it was permanently dark. It was removed on 2026-09-18; `git log` has it if reply2
 *      comes back.
 *
 *      They are not tiers of one service and they do not share a store. Either can be
 *      absent while the other is healthy, so every screen reads its own backend's
 *      `/health` rather than assuming one status covers the page.
 */

import { clearToken, getToken } from "./session";

export const API_BASE_URL: string = (
  import.meta.env.VITE_API_BASE_URL ?? (import.meta.env.DEV ? "http://127.0.0.1:8080" : "/redhat-api")
).replace(/\/$/, "");

export const REPLY3_API_BASE_URL: string = (
  import.meta.env.VITE_REPLY3_API_BASE_URL ?? (import.meta.env.DEV ? "http://127.0.0.1:8093" : "/redhat-reply3-api")
).replace(/\/$/, "");

/** The `code` values the API documents. `unknown_error` is ours, for a body we could not read. */
export type ApiErrorCode =
  | "unauthorized"
  | "bad_request"
  | "not_found"
  | "gate_closed"
  | "conflict"
  | "validation_error"
  | "not_configured"
  | "transient"
  | "provision_error"
  | "internal_error"
  | "rate_limited"
  | "network_error"
  | "unknown_error";

export interface ValidationProblem {
  loc: (string | number)[];
  msg: string;
  type: string;
}

export class ApiError extends Error {
  readonly code: ApiErrorCode;
  readonly detail: string;
  readonly requestId: string | null;
  readonly status: number;
  readonly problems: ValidationProblem[];

  constructor(init: {
    code: ApiErrorCode;
    detail: string;
    requestId?: string | null;
    status: number;
    problems?: ValidationProblem[];
  }) {
    super(init.detail);
    this.name = "ApiError";
    this.code = init.code;
    this.detail = init.detail;
    this.requestId = init.requestId ?? null;
    this.status = init.status;
    this.problems = init.problems ?? [];
  }
}

interface RequestOptions {
  method?: "GET" | "POST";
  body?: unknown;
  query?: Record<string, string | number | boolean | string[] | undefined | null>;
  signal?: AbortSignal;
  /** Which backend to call. Defaults to the provisioning API. */
  baseUrl?: string;
}

function buildUrl(baseUrl: string, path: string, query: RequestOptions["query"]): string {
  // `baseUrl` is relative in production (`/redhat-api`, proxied by nginx at whatever domain
  // serves the page) and absolute in dev (`http://127.0.0.1:8091`). `URL` throws on a relative
  // string with no base; passing `location.origin` resolves a relative one correctly and is
  // ignored by the spec when the first argument is already absolute, so both cases work.
  const url = new URL(baseUrl + path, window.location.origin);
  if (query) {
    for (const [key, value] of Object.entries(query)) {
      if (value === undefined || value === null || value === "") continue;
      if (Array.isArray(value)) {
        // Repeatable params: ?stage=FAILED&stage=PARKED
        for (const item of value) url.searchParams.append(key, item);
      } else {
        url.searchParams.set(key, String(value));
      }
    }
  }
  return url.toString();
}

export async function apiFetch<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { method = "GET", body, query, signal, baseUrl = API_BASE_URL } = options;
  const headers: Record<string, string> = { Accept: "application/json" };

  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  if (body !== undefined) headers["Content-Type"] = "application/json";

  let response: Response;
  try {
    response = await fetch(buildUrl(baseUrl, path, query), {
      method,
      headers,
      signal,
      ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
    });
  } catch (cause) {
    // A CORS rejection lands here, and the browser deliberately tells us nothing
    // about it. Naming the likely cause saves the next person an hour — see the
    // README's troubleshooting note about API_CORS_ORIGINS.
    if (signal?.aborted) throw cause;
    throw new ApiError({
      code: "network_error",
      detail: `Could not reach the API at ${baseUrl}. It may be stopped, or this origin may not be listed in API_CORS_ORIGINS.`,
      status: 0,
    });
  }

  const requestId = response.headers.get("X-Request-ID");

  if (response.status === 204) return undefined as T;

  let payload: unknown = null;
  const text = await response.text();
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch {
      payload = null;
    }
  }

  if (!response.ok) {
    // A 401 against a token we actually sent means that token is finished — expired, or
    // signed with a secret that has since been rotated. Dropping it here rather than in a
    // component is what makes every screen bounce to the login form at once, including the
    // background refetches nobody is looking at. A 401 with no token is just an
    // unauthenticated read; there is nothing to clear and clearing would loop.
    //
    // Only the provisioning API issues the token, so only its 401 ends it. reply3
    // verifies the same token with its own JWT_SECRET: when the two drift, a reply3
    // 401 used to clear a token provisioning had just accepted, and every login
    // bounced straight back to the form with nothing saying why.
    const issuer = baseUrl === API_BASE_URL;
    if (response.status === 401 && token && issuer) clearToken();

    const record = (payload ?? {}) as Record<string, unknown>;
    throw new ApiError({
      code: (record.code as ApiErrorCode) ?? codeFromStatus(response.status),
      detail:
        response.status === 401 && token && !issuer
          ? `The API at ${baseUrl} refused the sign-in token. Its JWT_SECRET may not match the provisioning API's.`
          : typeof record.detail === "string"
            ? record.detail
            : `The request failed with status ${response.status}.`,
      requestId: (record.request_id as string) ?? requestId,
      status: response.status,
      problems: Array.isArray(record.problems) ? (record.problems as ValidationProblem[]) : [],
    });
  }

  return payload as T;
}

/** Only reached when a proxy or a framework error produced a body with no `code`. */
function codeFromStatus(status: number): ApiErrorCode {
  switch (status) {
    case 400:
      return "bad_request";
    case 401:
      return "unauthorized";
    case 403:
      return "gate_closed";
    case 404:
      return "not_found";
    case 409:
      return "conflict";
    case 422:
      return "validation_error";
    case 503:
      return "transient";
    case 500:
      return "internal_error";
    default:
      return "unknown_error";
  }
}

/** `apiFetch` against the issue-diagnosis backend (`server_issue_reply3`, port 8093). */
export function reply3ApiFetch<T>(
  path: string,
  options: Omit<RequestOptions, "baseUrl"> = {},
): Promise<T> {
  return apiFetch<T>(path, { ...options, baseUrl: REPLY3_API_BASE_URL });
}
