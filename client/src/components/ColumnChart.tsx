import type { CSSProperties } from "react";

import type { Family } from "@/domain/stages";

import styles from "./Facts.module.css";

const COLUMN: Record<Family, string> = {
  good: styles.colGood,
  warn: styles.colWarn,
  bad: styles.colBad,
  info: styles.colInfo,
  neutral: styles.colNeutral,
};

export interface Column {
  /** Stable key. */
  key: string;
  /** Full name, for the tooltip and for the caller's enumerated list. */
  label: string;
  /** The two or three characters under the bar. */
  short: string;
  value: number;
  family: Family;
  /**
   * Stripes the bar. Used for "off the happy path" — a stage with `rank === -1`
   * is not a step towards anything, and the texture says so without spending a
   * second colour on it.
   */
  hatched?: boolean;
}

/**
 * A categorical distribution as vertical bars, above the list that enumerates it.
 *
 * Sibling of `StackedBar`, and it keeps that component's accessibility contract
 * exactly: `role="img"` with a SUMMARY `aria-label`, bars hidden from the
 * accessibility tree, and the caller rendering the enumeration beneath. Repeating
 * the counts in the label makes a screen reader read every one of them twice.
 *
 * It diverges from `StackedBar` in two places, and both follow from the axis being
 * categorical rather than a total:
 *
 * - **Zero columns are kept.** `StackedBar` drops them because a zero-width segment
 *   is invisible and still walks the accessibility tree. Here a missing column is a
 *   lie about the axis: if BLOCKED is 0 this week, the reader needs to see that
 *   BLOCKED is a thing that exists and is empty, not that it is absent.
 * - **A zero total still renders.** An all-zero board is a real answer on a
 *   categorical axis. Only an empty column *list* renders nothing.
 */
export function ColumnChart({
  columns,
  ariaLabel,
  max,
}: {
  columns: Column[];
  ariaLabel: string;
  /**
   * Locks the vertical scale. Defaults to the tallest column; pass it when two
   * charts on one screen must be read against each other.
   */
  max?: number;
}) {
  if (columns.length === 0) return null;

  const ceiling = Math.max(max ?? 0, ...columns.map((column) => column.value), 1);

  return (
    <div className={styles.columns} role="img" aria-label={ariaLabel}>
      {columns.map((column) => {
        const empty = column.value <= 0;
        return (
          <div key={column.key} className={styles.column} aria-hidden="true">
            {/* The bar's height goes on the track as a custom property so the value
                can sit directly above its own bar. The reference puts that number in
                a hover tooltip; these are single and double digits, and the kit's
                rule is that a tooltip is never the only carrier of a fact. */}
            <span
              className={styles.columnTrack}
              style={{ "--col-h": `${(column.value / ceiling) * 100}%` } as CSSProperties}
            >
              <span className={styles.columnValue}>{column.value}</span>
              <span
                className={[
                  styles.columnBar,
                  // A zero takes the track's own grey, never its family colour. A 0
                  // against "Needs you" is the good answer, and a red stub under it
                  // is an alarm about nothing.
                  empty ? styles.columnBarEmpty : COLUMN[column.family],
                  column.hatched && !empty ? styles.columnBarHatched : "",
                ]
                  .filter(Boolean)
                  .join(" ")}
                title={`${column.label} · ${column.value}`}
              />
            </span>
            <span className={styles.columnLabel}>{column.short}</span>
          </div>
        );
      })}
    </div>
  );
}
