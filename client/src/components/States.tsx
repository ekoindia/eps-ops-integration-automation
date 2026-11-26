import { Check, CircleSlash, TriangleAlert } from "lucide-react";
import type { ReactNode } from "react";

import { ApiError } from "@/api/client";

import styles from "./States.module.css";

const ICON = { size: 28, strokeWidth: 1.6, "aria-hidden": true } as const;

/**
 * Empty states are built first, not last. A fresh box has zero rows on every screen
 * and each one must still read as correct rather than broken.
 */
export function EmptyState({
  headline,
  detail,
  tone = "quiet",
  actions,
}: {
  headline: string;
  detail?: ReactNode;
  /** `result` is for the queue that is genuinely clear — it should feel like a result. */
  tone?: "quiet" | "result";
  actions?: ReactNode;
}) {
  return (
    <div className={`${styles.state} ${tone === "result" ? styles.good : ""}`}>
      <span className={styles.mark}>
        {tone === "result" ? <Check {...ICON} /> : <CircleSlash {...ICON} />}
      </span>
      <p className={styles.headline}>{headline}</p>
      {detail ? <p className={styles.detail}>{detail}</p> : null}
      {actions ? <div className={styles.actions}>{actions}</div> : null}
    </div>
  );
}

export function LoadingState({ label = "Loading" }: { label?: string }) {
  return (
    <div className={styles.loading} role="status" aria-live="polite" aria-label={label}>
      <span className={styles.bar} />
      <span className={styles.bar} />
      <span className={styles.bar} />
    </div>
  );
}

/**
 * One error component for the whole app. It branches on `code`, never on `detail` —
 * prose gets reworded server-side. `not_found` never reaches here; that is an empty
 * state, and a caller that renders a 404 as a red banner has made the wrong choice.
 */
export function ErrorState({
  error,
  actions,
}: {
  error: unknown;
  actions?: ReactNode;
}) {
  const api = error instanceof ApiError ? error : null;
  const headline = api ? headlineFor(api) : "Something went wrong";
  const detail = api ? api.detail : String(error);

  return (
    <div className={`${styles.state} ${styles.error}`} role="alert">
      <span className={styles.mark}>
        <TriangleAlert {...ICON} />
      </span>
      <p className={styles.headline}>{headline}</p>
      <p className={styles.errorDetail}>{detail}</p>

      <div className={styles.meta}>
        {api?.code ? <span>code {api.code}</span> : null}
        {api?.status ? <span>http {api.status}</span> : null}
        {/* The request id is how a support conversation finds the matching log line. */}
        {api?.requestId ? <span>request {api.requestId}</span> : null}
      </div>

      {actions ? <div className={styles.actions}>{actions}</div> : null}
    </div>
  );
}

function headlineFor(error: ApiError): string {
  switch (error.code) {
    case "unauthorized":
      // There has been no API key since the JWT login. The detail says which:
      // a wrong password, or a sign-in that has expired.
      return "Not signed in, or the sign-in was refused";
    case "rate_limited":
      return "Too many attempts — wait a minute and try again";
    case "gate_closed":
      // Not a permissions problem. A config switch refused, and the message names
      // the exact .env variable — so re-prompting for auth would send the reader
      // looking in entirely the wrong place.
      return "A config switch refused this";
    case "conflict":
      return "That cannot be done in this state";
    case "validation_error":
      return "The request was rejected as invalid";
    case "bad_request":
      return "That input was not understood";
    case "not_configured":
      return "A required setting is missing";
    case "transient":
    case "provision_error":
      return "The store or a dependency failed";
    case "network_error":
      return "Could not reach the API";
    case "internal_error":
      return "The server hit an unexpected error";
    default:
      return "Something went wrong";
  }
}
