import { Dot } from "lucide-react";
import { useEffect, useRef, type ReactNode } from "react";
import { createPortal } from "react-dom";

import { Kicker } from "./Kicker";
import styles from "./Sheet.module.css";

/**
 * The kit's decision sheet, reused for every confirmation.
 *
 * A mono kicker, a plain-language title, a checklist of what will concretely happen,
 * and a sticky action bar. The run confirmation is the reason this exists: it has to
 * say in words that it can email production credentials to a partner.
 */
export function Sheet({
  open,
  kicker,
  title,
  onClose,
  children,
  actions,
}: {
  open: boolean;
  kicker: ReactNode;
  title: string;
  onClose: () => void;
  children: ReactNode;
  actions: ReactNode;
}) {
  const sheetRef = useRef<HTMLDivElement>(null);
  // Callers pass `onClose` as a fresh arrow on every render. Held in a ref so a
  // parent re-render (every poll) neither re-binds the handler nor, worse, pulls
  // keyboard focus back to the sheet from a button inside it.
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onCloseRef.current();
    };
    document.addEventListener("keydown", onKeyDown);
    // Focus lands inside the sheet, not on the page behind it -- once, on open.
    sheetRef.current?.focus();
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [open]);

  if (!open) return null;

  return createPortal(
    <div
      className={styles.backdrop}
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        className={styles.sheet}
        role="dialog"
        aria-modal="true"
        aria-label={title}
        tabIndex={-1}
        ref={sheetRef}
      >
        <div className={styles.head}>
          <Kicker>{kicker}</Kicker>
          <h2>{title}</h2>
        </div>
        <div className={styles.body}>{children}</div>
        <div className={styles.actions}>{actions}</div>
      </div>
    </div>,
    document.body,
  );
}

export function Checklist({ items }: { items: ReactNode[] }) {
  return (
    <ul className={styles.checklist}>
      {items.map((item, index) => (
        <li className={styles.checkItem} key={index}>
          <span className={styles.checkMark}>
            <Dot size={16} strokeWidth={1.6} aria-hidden="true" />
          </span>
          <span>{item}</span>
        </li>
      ))}
    </ul>
  );
}
