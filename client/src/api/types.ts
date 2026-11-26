/**
 * Names for the generated schema types.
 *
 * Two backends, two schemas, each generated from that backend's live
 * `/openapi.json` (`npm run gen:api`) and committed. Nothing in this file may
 * re-declare a field — if a shape is wrong, regenerate rather than patching here, or
 * the types go stale silently.
 */
import type { components as ProvisionComponents } from "./schema.provision";
import type { components as Reply3Components } from "./schema.reply3";

type S = ProvisionComponents["schemas"];
type R = Reply3Components["schemas"];

export type Stage = S["Stage"];
export type Severity = S["StageInfo"]["severity"];
export type StageInfo = S["StageInfo"];
export type StageCount = S["StageCount"];

export type Health = S["HealthResponse"];
export type Stats = S["StatsOut"];
export type Meta = S["MetaOut"];
export type Config = S["ConfigOut"];
export type Gates = S["GatesOut"];

export type RequestSummary = S["RequestSummary"];
export type RequestDetail = S["RequestDetail"];
export type TransitionEntry = S["TransitionEntry"];
export type ActivityEntry = S["ActivityEntry"];
export type IntakeOut = S["IntakeOut"];
export type WhitelistOut = S["WhitelistOut"];

export type RunJob = S["RunJob"];
export type RunStatus = S["RunStatusOut"];
export type RunMode = NonNullable<S["RunRequest"]["mode"]>;

/**
 * `ConfigOut.api` is a free-form object in the provisioning OpenAPI schema, so the
 * generator has nothing to narrow and emits `unknown`. This interface is the
 * documented exception to "never hand-write API types": there is no generated shape
 * to use, and the alternative is `unknown` casts at every call site. If the server
 * ever gives it a real model, delete this.
 *
 * `corpus_enabled` and `docs_enabled` are still served by the provisioning API and are
 * still declared here, because this interface describes what that endpoint returns —
 * not what this dashboard reads. Nothing consumes them since the corpus screen was
 * removed on 2026-09-18; they go when the backend stops sending them.
 */
export interface ConfigApi {
  auth_enabled: boolean;
  cors_origins: string[];
  default_page_size: number;
  max_page_size: number;
  run_trigger_enabled: boolean;
  corpus_enabled: boolean;
  docs_enabled: boolean;
}

export function configApi(config: Config | undefined): ConfigApi | undefined {
  return config?.api as ConfigApi | undefined;
}

/**
 * Issue-diagnosis types (`server_issue_reply3`, port 8093) — the third backend, whose
 * grain is a *thread* (one partner ticket) rather than a CSP code. Nothing here joins to
 * a provisioning `Request`: the two services share no key and no store.
 *
 * Deliberately absent, because the API refuses to serve them: the reply body, the
 * partner's email address, and every credential value. A screen must not imply they exist.
 */
export type Reply3Health = R["HealthResponse"];
export type Reply3Meta = R["MetaResponse"];
export type Reply3Config = R["ConfigResponse"];
export type Reply3Stats = R["StatsResponse"];
export type OutcomeMeaning = R["OutcomeMeaning"];
export type ThreadOut = R["ThreadOut"];
export type InformationOut = R["InformationOut"];
export type ThreadDetail = R["ThreadDetail"];
export type SendOut = R["SendOut"];
export type ReviewOut = R["ReviewOut"];
export type ReviewIn = R["ReviewIn"];
export type EndpointOut = R["EndpointOut"];
export type Reply3RunJob = R["RunJob"];
export type Reply3RunStatus = R["RunStatusOut"];
export type Reply3RunLog = R["RunLogOut"];
export type Reply3RunMode = R["RunRequest"]["mode"];
export type Reply3Categories = R["CategoriesResponse"];
export type CategoryGroup = R["CategoryGroup"];
export type CategoryThread = R["CategoryThreadOut"];
/** A thread whose logs our team should read (owner, 2026-10-08). No credential value. */
export type LogCheck = R["LogCheckOut"];
export type LogCheckIn = R["LogCheckIn"];
/** Which log checks to list: nobody has looked, somebody has, or both. */
export type LogCheckStatus = "open" | "checked" | "all";
/** The three IST windows every period view reads, in display order. */
export type PeriodKey = "today" | "last_7_days" | "month_to_date";

/** Every list endpoint returns this envelope. `pages` is 0 when nothing matched — never 1. */
export interface Page<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
  pages: number;
  has_next: boolean;
}
