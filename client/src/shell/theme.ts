/**
 * Theme. Both themes ship — the board lives on a second monitor and dark is not
 * decoration. The choice is one of the two things worth persisting client-side
 * (the other is the API key); everything else is server state held by TanStack Query.
 *
 * The initial value is applied by an inline script in index.html so the board does
 * not flash the wrong theme on load.
 */
import { useCallback, useSyncExternalStore } from "react";

export type Theme = "light" | "dark";

const STORAGE_KEY = "eko.theme";

function readStored(): Theme | null {
  try {
    const value = localStorage.getItem(STORAGE_KEY);
    return value === "dark" || value === "light" ? value : null;
  } catch {
    return null;
  }
}

function currentTheme(): Theme {
  const attribute = document.documentElement.getAttribute("data-theme");
  if (attribute === "dark" || attribute === "light") return attribute;
  return readStored() ?? "light";
}

/**
 * One store for the whole page. Each caller used to hold its own `useState`, so
 * the header toggle and the Settings buttons -- both mounted on /settings --
 * disagreed after either was pressed, and the header took two presses to flip.
 */
const listeners = new Set<() => void>();

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function applyTheme(next: Theme): void {
  document.documentElement.setAttribute("data-theme", next);
  try {
    localStorage.setItem(STORAGE_KEY, next);
  } catch {
    /* private browsing — the choice lasts for this session only */
  }
  listeners.forEach((listener) => listener());
}

export function useTheme(): { theme: Theme; setTheme: (next: Theme) => void; toggle: () => void } {
  const theme = useSyncExternalStore(subscribe, currentTheme);

  const setTheme = useCallback((next: Theme) => applyTheme(next), []);
  const toggle = useCallback(
    () => applyTheme(currentTheme() === "dark" ? "light" : "dark"),
    [],
  );

  return { theme, setTheme, toggle };
}
