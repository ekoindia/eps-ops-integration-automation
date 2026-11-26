import { CircleHelp } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";

import styles from "./HelpTip.module.css";

/**
 * A small "what does this mean?" affordance for the jargon this dashboard cannot
 * avoid — CSP code, gate, stage names. The audience used to be only engineers who
 * already knew the vocabulary; it no longer is, so the plain-English explanation is
 * now offered inline rather than assumed.
 *
 * Click/tap rather than hover-only, so it works the same on a phone as on the second
 * monitor this board is usually left open on. Closes on Escape and on an outside
 * click; only one is ever open at a time is not enforced, because two short
 * explanations open together do no harm.
 */
export function HelpTip({ children, label = "What does this mean?" }: { children: React.ReactNode; label?: string }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const wrapRef = useRef<HTMLSpanElement>(null);

  useEffect(() => {
    if (!open) return;

    function onPointerDown(event: PointerEvent) {
      if (wrapRef.current && !wrapRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    }
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") setOpen(false);
    }

    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  return (
    <span className={styles.wrap} ref={wrapRef}>
      <button
        type="button"
        className={styles.trigger}
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        aria-label={label}
        onClick={() => setOpen((value) => !value)}
      >
        <CircleHelp size={15} strokeWidth={1.6} aria-hidden="true" />
      </button>
      {open ? (
        <span className={styles.panel} id={id} role="note">
          {children}
        </span>
      ) : null}
    </span>
  );
}
