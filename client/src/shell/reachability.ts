/**
 * One verdict on whether a backend is answering, shared by the header's status dots
 * and the operations board's per-service columns.
 *
 * It lives in its own module rather than inside `AppShell` because the two places
 * that render it must not be able to disagree: a header dot reading "ok" above a
 * column saying the service is missing is worse than either message alone.
 */
export type Reachability = "up" | "degraded" | "down" | "checking";

export const STATE_LABEL: Record<Reachability, string> = {
  up: "ok",
  degraded: "degraded",
  down: "unreachable",
  checking: "checking",
};

/**
 * "Unreachable" and "degraded" are different facts and must not share a colour.
 * Unreachable means nothing answered — the service is stopped, or this origin is not in
 * its CORS allowlist. Degraded means it answered and told us something is wrong with it,
 * which is a working service reporting honestly.
 */
export function reachability(
  isError: boolean,
  isLoading: boolean,
  status: string | undefined,
): Reachability {
  if (isError) return "down";
  if (isLoading && !status) return "checking";
  if (status === "degraded") return "degraded";
  if (status === "ok") return "up";
  return "checking";
}
