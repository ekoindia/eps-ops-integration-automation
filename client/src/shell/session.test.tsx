import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { App } from "@/App";
import { apiFetch } from "@/api/client";
import { getToken, setToken } from "@/api/session";
import { renderScreen, stubFetch } from "@/test/harness";

/** The only field of `/health` this suite cares about. */
function health(authEnabled: boolean) {
  return {
    match: "/health",
    body: {
      status: "ok",
      version: "0.1.0",
      dry_run: false,
      account_creation_enabled: false,
      email_send_enabled: false,
      state_store_present: true,
      gmail_token_present: true,
      blocked_count: 0,
      parked_count: 0,
      unparsed_count: 0,
      auth_enabled: authEnabled,
      run_trigger_enabled: false,
      corpus_enabled: false,
      corpus_present: false,
      run_in_progress: false,
    },
  };
}

afterEach(() => {
  // The token lives in a module-level cache as well as localStorage, so clearing the
  // store is not enough to isolate the next test.
  setToken(null);
  vi.unstubAllGlobals();
});

describe("who has to sign in", () => {
  it("asks for a password when the backend has authentication on", async () => {
    stubFetch([health(true)]);
    renderScreen(<App />);

    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Sign in" })).toBeInTheDocument(),
    );
    // The rail belongs to the shell, and the shell is not mounted behind the form.
    expect(screen.queryByRole("navigation")).not.toBeInTheDocument();
  });

  it("shows the dashboard with no login when the backend has it off", async () => {
    // A box with an empty JWT_SECRET answers every route without a token. Demanding a
    // password there would be demanding credentials that cannot exist.
    stubFetch([health(false)]);
    renderScreen(<App />);

    await waitFor(() => expect(screen.queryByRole("button", { name: "Sign in" })).toBeNull());
  });

  it("goes straight in when a token is already held", async () => {
    setToken("a.b.c");
    stubFetch([health(true)]);
    renderScreen(<App />);

    await waitFor(() => expect(screen.queryByRole("button", { name: "Sign in" })).toBeNull());
  });
});

describe("signing in", () => {
  it("keeps the token and leaves the form on success", async () => {
    stubFetch([
      {
        match: "/api/v1/auth/login",
        body: {
          access_token: "header.payload.signature",
          token_type: "bearer",
          expires_in: 43200,
          user: { email: "someone@example.invalid", created_at: "2026-09-21", last_login_at: null },
        },
      },
      health(true),
    ]);
    renderScreen(<App />);

    await screen.findByRole("button", { name: "Sign in" });
    await userEvent.type(screen.getByLabelText(/email/i), "someone@example.invalid");
    await userEvent.type(screen.getByLabelText(/password/i), "not-a-real-password");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));

    await waitFor(() => expect(getToken()).toBe("header.payload.signature"));
  });

  it("shows the server's own words for a bad password, and keeps no token", async () => {
    stubFetch([
      {
        match: "/api/v1/auth/login",
        status: 401,
        body: {
          code: "unauthorized",
          detail: "email or password is wrong.",
          request_id: "test",
        },
      },
      health(true),
    ]);
    renderScreen(<App />);

    await screen.findByRole("button", { name: "Sign in" });
    await userEvent.type(screen.getByLabelText(/email/i), "someone@example.invalid");
    await userEvent.type(screen.getByLabelText(/password/i), "a-wrong-password");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByText(/email or password is wrong/i)).toBeInTheDocument();
    expect(getToken()).toBeNull();
  });
});

describe("a token that has stopped working", () => {
  it("is dropped when a protected route answers 401", async () => {
    setToken("expired.token.here");
    stubFetch([
      { match: "/api/v1/meta", status: 401, body: { code: "unauthorized", detail: "nope" } },
    ]);

    await expect(apiFetch("/api/v1/meta")).rejects.toThrow();
    // Cleared inside the fetch, which is what makes every screen fall back to the form
    // at once rather than each having to notice for itself.
    expect(getToken()).toBeNull();
  });

  it("survives a failure that is not a 401", async () => {
    // The guard is on the status, not on "the request failed". A 500 or a dropped
    // connection is the backend's problem and says nothing about the session; signing
    // somebody out over a transient error would be its own bug.
    setToken("still.good.token");
    stubFetch([
      { match: "/api/v1/meta", status: 500, body: { code: "internal_error", detail: "boom" } },
    ]);

    await expect(apiFetch("/api/v1/meta")).rejects.toThrow();
    expect(getToken()).toBe("still.good.token");
  });
});
