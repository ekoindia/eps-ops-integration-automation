import type { ReactNode } from "react";

import { Kicker } from "./Kicker";
import type { Family } from "@/domain/stages";

import styles from "./Facts.module.css";

const FAMILY: Record<Family, string> = {
  good: styles.figureGood,
  warn: styles.figureWarn,
  bad: styles.figureBad,
  info: styles.figureInfo,
  neutral: styles.figureNeutral,
};

/**
 * A count with a label. The kit's one number primitive.
 *
 * **Pass `family` only when the colour of the number carries meaning, and pass
 * `muted` for a zero.** Neither is derived here, and that is the point: zero is
 * the good answer on a backlog tile and merely a quiet week on
 * `completed_last_24h`, so only the caller knows which it is. A primitive that
 * guessed would paint one of them wrong.
 *
 * `size="display"` is the hero size and belongs to a number somebody is meant to
 * act on — on this dashboard, the two "waiting on a person" counts. Everything
 * else is `"figure"`.
 */
export function Figure({
  label,
  value,
  family,
  muted = false,
  size = "figure",
  breakdown,
  hint,
}: {
  label?: ReactNode;
  /** A number, a dash, or a `<Timestamp>` — anything that reads as the value. */
  value: ReactNode;
  family?: Family;
  muted?: boolean;
  size?: "figure" | "display";
  /** The small uppercase line beneath, for the components of a total. */
  breakdown?: ReactNode;
  /** A sentence explaining what the number means, in prose rather than mono. */
  hint?: ReactNode;
}) {
  const tone = muted ? styles.figureMuted : family ? FAMILY[family] : "";
  const className = [
    styles.figureValue,
    size === "display" ? styles.figureDisplay : "",
    tone,
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <div className={styles.figure}>
      {label ? <Kicker>{label}</Kicker> : null}
      <span className={className}>{value}</span>
      {breakdown ? <div className={styles.breakdown}>{breakdown}</div> : null}
      {hint ? <p className={styles.figureHint}>{hint}</p> : null}
    </div>
  );
}
