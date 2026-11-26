/**
 * Signing in and out. The one place that calls the login route.
 *
 * `signIn` talks to the PROVISIONING backend only, and that is not an oversight: both
 * services verify tokens against the same `JWT_SECRET`, so a token minted by either is
 * accepted by both. Logging in to each in turn would mean two round trips, two failure
 * modes and two ways to end up half-signed-in.
 */

import { API_BASE_URL, apiFetch } from "./client";
import { setToken } from "./session";

export interface AuthedUser {
  email: string;
  created_at: string;
  last_login_at: string | null;
}

interface TokenResponse {
  access_token: string;
  token_type: "bearer";
  expires_in: number;
  user: AuthedUser;
}

export async function signIn(email: string, password: string): Promise<AuthedUser> {
  const response = await apiFetch<TokenResponse>("/api/v1/auth/login", {
    method: "POST",
    body: { email, password },
    baseUrl: API_BASE_URL,
  });
  setToken(response.access_token);
  return response.user;
}

/**
 * Local only, and there is nothing to call. A JWT is valid until it expires — the server
 * holds no session to end — so signing out means forgetting the token. Naming that here
 * rather than scattering `setToken(null)` keeps the asymmetry with `signIn` visible.
 */
export function signOut(): void {
  setToken(null);
}
