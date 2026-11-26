import type { Family } from "@/domain/stages";

import styles from "./Facts.module.css";

const SEGMENT: Record<Family, string> = {
  good: styles.barSegGood,
  warn: styles.barSegWarn,
  bad: styles.barSegBad,
  info: styles.barSegInfo,
  neutral: styles.barSegNeutral,
};

export interface BarSegment {
  /** Stable key, and what the segment's tooltip names. */
  key: string;
  family: Family;
  value: number;
  /** Human label for the tooltip — the stage name or the outcome group. */
  label: string;
}

/**
 * The shape of a distribution in one line, above the list that enumerates it.
 *
 * Two things are handled here rather than at every call site, because both were
 * got wrong in one of the two hand-rolled copies this replaces:
 *
 * - **An empty total renders nothing at all**, not an empty track. A bar of no
 *   segments says "zero of everything" in a shape that looks like a loading
 *   skeleton.
 * - **Zero-value segments are dropped.** A zero-width `<span>` is invisible on
 *   screen and still present in the accessibility tree, so a screen reader walked
 *   fifteen stages to describe four.
 *
 * `aria-label` is a SUMMARY, never an enumeration. The list beneath is the
 * accessible enumeration, and repeating it here makes a screen reader read every
 * count twice.
 */
export function StackedBar({
  segments,
  ariaLabel,
}: {
  segments: BarSegment[];
  ariaLabel: string;
}) {
  const shown = segments.filter((segment) => segment.value > 0);
  const total = shown.reduce((sum, segment) => sum + segment.value, 0);
  if (total <= 0) return null;

  return (
    <div className={styles.bar} role="img" aria-label={ariaLabel}>
      {shown.map((segment) => (
        <span
          key={segment.key}
          className={`${styles.barSeg} ${SEGMENT[segment.family]}`}
          style={{ width: `${(segment.value / total) * 100}%` }}
          title={`${segment.label} · ${segment.value}`}
        />
      ))}
    </div>
  );
}
