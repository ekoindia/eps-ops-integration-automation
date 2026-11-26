import { ChevronDown, ChevronRight } from "lucide-react";
import { useState, type ReactNode } from "react";

import styles from "./Facts.module.css";

const ICON = { size: 14, strokeWidth: 1.6, "aria-hidden": true } as const;

/**
 * A monospace block for text written for an engineer — `last_error`, run output.
 *
 * It is rendered verbatim. `last_error` is scrubbed of secrets server-side, contains
 * internal machine detail including stage names that no longer exist, and must never
 * be parsed. The same goes for a transition note.
 */
export function MonoBlock({
  children,
  tight = false,
  ariaLabel,
}: {
  children: ReactNode;
  tight?: boolean;
  ariaLabel?: string;
}) {
  return (
    <pre
      className={`${styles.monoBlock} ${tight ? styles.monoBlockTight : ""}`}
      aria-label={ariaLabel}
    >
      {children}
    </pre>
  );
}

/**
 * The same block behind a disclosure. Used for `last_error` when the stage is
 * terminal-good: a COMPLETED row can still carry an error from an earlier attempt,
 * and showing it open would read as "this request is broken".
 */
export function CollapsibleMonoBlock({
  summary,
  children,
  defaultOpen = false,
}: {
  summary: string;
  children: ReactNode;
  defaultOpen?: boolean;
}) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <div>
      <button
        type="button"
        className={styles.disclosure}
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
      >
        {open ? <ChevronDown {...ICON} /> : <ChevronRight {...ICON} />}
        {summary}
      </button>
      {open ? <MonoBlock>{children}</MonoBlock> : null}
    </div>
  );
}
