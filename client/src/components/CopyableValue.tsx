import { Check, Copy } from "lucide-react";
import { useEffect, useState } from "react";

import { Kicker } from "./Kicker";
import styles from "./Facts.module.css";

const ICON = { size: 14, strokeWidth: 1.6, "aria-hidden": true } as const;

/**
 * A fact plus a copy button.
 *
 * The 3scale account and application ids are the only values an engineer will want to
 * paste into another system, and `gmail_thread_id` is a 16-character hex string that
 * is NOT a URL — so it is copyable text, deliberately never an anchor.
 */
export function CopyableValue({
  value,
  label,
  size = "default",
  emptyText = "—",
}: {
  value: string | null | undefined;
  label?: string;
  size?: "default" | "large";
  emptyText?: string;
}) {
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (!copied) return;
    const timer = window.setTimeout(() => setCopied(false), 1600);
    return () => window.clearTimeout(timer);
  }, [copied]);

  const body = (
    <span className={styles.copyable}>
      <span className={`${styles.value} ${size === "large" ? styles.valueLarge : ""}`}>
        {value || emptyText}
      </span>
      {value ? (
        <button
          type="button"
          className={`${styles.copyButton} ${copied ? styles.copied : ""}`}
          onClick={() => {
            void navigator.clipboard?.writeText(value).then(() => setCopied(true));
          }}
          aria-label={copied ? "Copied" : `Copy ${label ?? "value"}`}
        >
          {copied ? <Check {...ICON} /> : <Copy {...ICON} />}
        </button>
      ) : null}
    </span>
  );

  if (!label) return body;

  return (
    <span className={styles.field}>
      <Kicker>{label}</Kicker>
      {body}
    </span>
  );
}
