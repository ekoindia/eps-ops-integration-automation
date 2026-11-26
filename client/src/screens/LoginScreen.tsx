import { useState } from "react";

import { signIn } from "@/api/auth";
import { API_BASE_URL } from "@/api/client";
import { Button } from "@/components/Button";
import { Kicker } from "@/components/Kicker";
import { ErrorState } from "@/components/States";

import styles from "./LoginScreen.module.css";

/**
 * The whole dashboard behind one form.
 *
 * **Rendered outside `AppShell`.** Every screen the rail links to 401s until this
 * succeeds, so showing the navigation would be offering a dozen dead ends.
 *
 * **The error is whatever the API said**, rendered through the same `ErrorState` every
 * other screen uses. A wrong password is a 401 reading "email or password is wrong" —
 * the server will not say which, on purpose — and an unreachable backend is a
 * `network_error` naming the API's address, which is the more common failure in
 * development and the one a hand-written "Login failed" would hide.
 */
export function LoginScreen() {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      // On success `signIn` writes the token, every subscriber re-renders, and this
      // screen unmounts — so there is nothing to do here afterwards.
      await signIn(email.trim(), password);
    } catch (cause) {
      setError(cause);
      setBusy(false);
    }
  };

  return (
    <main className={styles.screen}>
      <div className={styles.card}>
        <div>
          <div className={styles.brand}>
            <span className={styles.rule} aria-hidden="true" />
            Eko
          </div>
          <p className={styles.lede}>Sign in to the provisioning and replies dashboard.</p>
        </div>

        <form className={styles.form} onSubmit={submit}>
          <label className={styles.field}>
            <Kicker>Email</Kicker>
            <input
              className={styles.input}
              type="email"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              autoComplete="username"
              autoFocus
              required
            />
          </label>

          <label className={styles.field}>
            <Kicker>Password</Kicker>
            <input
              className={styles.input}
              type="password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              autoComplete="current-password"
              required
            />
          </label>

          <Button type="submit" variant="primary" disabled={busy}>
            {busy ? "Signing in…" : "Sign in"}
          </Button>
        </form>

        {error ? <ErrorState error={error} /> : null}

        <p className={styles.foot}>{API_BASE_URL}</p>
      </div>
    </main>
  );
}
