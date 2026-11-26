/**
 * Who is signed in, and whether anyone needs to be.
 *
 * **`/health` decides whether a login is required at all.** It is the one unauthenticated
 * route on both backends, and it reports `auth_enabled` — false when the box runs with an
 * empty `JWT_SECRET`, which is the correct configuration for a loopback bind behind a
 * reverse proxy that authenticates. So the dashboard asks before it demands: a box with
 * authentication off shows the board immediately and never renders a login form for
 * credentials that do not exist.
 *
 * While `/health` is still in flight the answer is "don't know yet", which renders as
 * nothing rather than as a login screen. Flashing a password prompt at somebody who is
 * already signed in, for the 80ms a health check takes, is the sort of thing that gets a
 * dashboard described as broken.
 */

import { useSyncExternalStore } from "react";

import { useHealth } from "@/api/queries";
import { getToken, subscribe } from "@/api/session";

export type SessionState =
  /** `/health` has not answered yet. */
  | { status: "unknown" }
  /** The backend has no `JWT_SECRET`; there is nothing to sign in to. */
  | { status: "open" }
  /** Authentication is on and we hold no token. */
  | { status: "anonymous" }
  /** Authentication is on and we hold one. */
  | { status: "signed-in"; token: string };

export function useToken(): string | null {
  return useSyncExternalStore(subscribe, getToken, () => null);
}

export function useSession(): SessionState {
  const token = useToken();
  const health = useHealth();

  // Holding a token is enough to proceed, whatever /health says: the screens report
  // their own backend's absence better than a login form would.
  if (token) return { status: "signed-in", token };
  if (health.isLoading) return { status: "unknown" };
  if (health.data && !health.data.auth_enabled) return { status: "open" };
  // An unreachable backend falls through to the login form rather than to "open" or to a
  // blank page. Open would render the whole dashboard against a service that 401s every
  // request, which reads as empty data rather than as a dead API; blank would leave
  // somebody staring at nothing with no way to act. The form at least fails out loud when
  // they press it, and names the unreachable API while doing so.
  return { status: "anonymous" };
}
