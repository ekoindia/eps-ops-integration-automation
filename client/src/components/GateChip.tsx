import styles from "./Facts.module.css";

/**
 * One of the four gates. On = a good fill, off = a neutral outline.
 *
 * These are not warnings in either direction — a laptop with all four off is
 * correct, and the production box with three on is also correct. The chip states
 * the fact; the banners above it say when what you are watching is not what
 * production would do.
 */
export function GateChip({
  label,
  on,
  hint,
}: {
  label: string;
  on: boolean;
  hint?: string;
}) {
  return (
    <span className={`${styles.gate} ${on ? styles.gateOn : ""}`} title={hint}>
      <span className={styles.gateDot} aria-hidden="true" />
      {label}
      <span aria-hidden="true">·</span>
      {on ? "on" : "off"}
      <span className="sr-only">{on ? " (enabled)" : " (disabled)"}</span>
    </span>
  );
}
