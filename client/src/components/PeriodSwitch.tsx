import type { PeriodKey } from "@/api/types";

import styles from "./PeriodSwitch.module.css";

/** The three IST windows, in the order the switch reads them. */
export const PERIOD_COLUMNS: { key: PeriodKey; label: string }[] = [
  { key: "today", label: "Today" },
  { key: "last_7_days", label: "Last 7 days" },
  { key: "month_to_date", label: "Month to date" },
];

/** How a sentence names each window: "came in today", "in the last 7 days". */
export const PERIOD_PHRASE: Record<PeriodKey, string> = {
  today: "today",
  last_7_days: "in the last 7 days",
  month_to_date: "this month",
};

/**
 * Today / Last 7 days / Month to date. Toggle buttons in a labelled group rather
 * than tabs: nothing below is a separate panel, the same view just re-counts.
 */
export function PeriodSwitch({
  value,
  onChange,
}: {
  value: PeriodKey;
  onChange: (next: PeriodKey) => void;
}) {
  return (
    <div className={styles.periods} role="group" aria-label="Period">
      {PERIOD_COLUMNS.map((column) => (
        <button
          key={column.key}
          type="button"
          className={styles.periodButton}
          aria-pressed={value === column.key}
          onClick={() => onChange(column.key)}
        >
          {column.label}
        </button>
      ))}
    </div>
  );
}
