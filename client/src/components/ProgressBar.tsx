import type { Family } from "@/domain/stages";

import styles from "./Facts.module.css";

const FILL: Record<Family, string> = {
  good: styles.fillGood,
  warn: styles.fillWarn,
  bad: styles.fillBad,
  info: styles.fillInfo,
  neutral: styles.fillNeutral,
};

/**
 * A clamped meter.
 *
 * `ratio` is always already clamped by the caller (`progressRatio`) — one live row
 * carries `attempts: 6` against a cap of 3, and an unclamped meter renders 200% full.
 */
export function ProgressBar({
  ratio,
  family = "info",
  text,
  ariaLabel,
}: {
  ratio: number;
  family?: Family;
  text?: string;
  ariaLabel?: string;
}) {
  const clamped = Math.min(1, Math.max(0, ratio));
  return (
    <span className={styles.progress}>
      <span
        className={styles.track}
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(clamped * 100)}
        aria-label={ariaLabel ?? text ?? "Progress"}
      >
        <span
          className={`${styles.fill} ${FILL[family]}`}
          style={{ width: `${clamped * 100}%` }}
        />
      </span>
      {text ? <span className={styles.progressText}>{text}</span> : null}
    </span>
  );
}
