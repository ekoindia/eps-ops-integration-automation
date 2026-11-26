import { formatIst, formatIstShort, formatRelative, formatUtc } from "@/domain/time";

import styles from "./Facts.module.css";

/**
 * One timestamp component, used everywhere, no exceptions.
 *
 * Every value from the API is UTC; the team and the cron are on IST. The `title`
 * always carries both, so nobody has to trust the conversion silently.
 */
export function Timestamp({
  value,
  mode = "relative",
  muted = false,
}: {
  value: string | null | undefined;
  /** `relative` for feeds, `absolute` for detail views, `short` for table cells. */
  mode?: "relative" | "absolute" | "short";
  muted?: boolean;
}) {
  if (!value) {
    return <span className={`${styles.timestamp} ${styles.timestampMuted}`}>—</span>;
  }

  const text =
    mode === "relative"
      ? formatRelative(value)
      : mode === "short"
        ? formatIstShort(value)
        : formatIst(value);

  return (
    <time
      className={`${styles.timestamp} ${muted ? styles.timestampMuted : ""}`}
      dateTime={value}
      title={`${formatIst(value)}\n${formatUtc(value)}`}
    >
      {text}
    </time>
  );
}
