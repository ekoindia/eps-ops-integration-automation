/**
 * The signed-in session: one token, in `localStorage`, shared by both backends.
 *
 * Three things here are deliberate.
 *
 *   1. **It is a module-level store with subscribers, not React state.** `apiFetch` is a
 *      plain function called from outside any component, and it has to be able to clear
 *      the token when a request comes back 401 — a hook could not reach it. Components
 *      read the same value through `useSyncExternalStore`, so a token cleared deep inside
 *      a fetch re-renders the app straight back to the login screen with no effect
 *      plumbing.
 *   2. **Every `localStorage` touch is wrapped.** Safari in private mode throws on write,
 *      and a dashboard that cannot remember a login is much better than one that will not
 *      start.
 *   3. **`localStorage`, not `sessionStorage`.** The token already expires on its own —
 *      twelve hours by default, enforced server-side — so surviving a tab close costs
 *      nothing that the expiry does not already bound, and it is the difference between
 *      signing in once a day and signing in per tab. The cost is real and worth naming: a
 *      token in `localStorage` is readable by any script that gets onto the page. This app
 *      loads no third-party scripts, which is the assumption that makes it acceptable.
 */

const TOKEN_KEY = "eko.token";

type Listener = () => void;

const listeners = new Set<Listener>();
let cached: string | null = read();

function read(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function getToken(): string | null {
  return cached;
}

export function setToken(token: string | null): void {
  cached = token;
  try {
    if (token) localStorage.setItem(TOKEN_KEY, token);
    else localStorage.removeItem(TOKEN_KEY);
  } catch {
    /* private browsing — the session simply does not survive a reload */
  }
  for (const listener of listeners) listener();
}

export function clearToken(): void {
  setToken(null);
}

/** For `useSyncExternalStore`. */
export function subscribe(listener: Listener): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
