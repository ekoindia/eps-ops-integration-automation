import type { ReactNode } from "react";

import type { Family } from "@/domain/stages";

import styles from "./Facts.module.css";
import type { BarSegment } from "./StackedBar";

const ARC: Record<Family, string> = {
  good: styles.arcGood,
  warn: styles.arcWarn,
  bad: styles.arcBad,
  info: styles.arcInfo,
  neutral: styles.arcNeutral,
};

/* Geometry. The viewBox is square and the radius is fixed, so the circumference is a
   constant rather than a measurement — nothing here reads the DOM. The arc is open at
   the bottom: three quarters of the circle, rotated so the gap sits under the centre
   readout where the legend will go. */
const RADIUS = 54;
const CENTRE = 64;
const CIRCUMFERENCE = 2 * Math.PI * RADIUS;
const SWEEP = 0.75;
const ARC_LENGTH = CIRCUMFERENCE * SWEEP;
const START_ANGLE = 135;

/**
 * The same distribution as `StackedBar`, drawn as an arc with a number in the middle.
 *
 * It takes `BarSegment` deliberately: a call site can swap `<StackedBar>` for
 * `<Gauge>` and back without touching the data, and the two cannot drift about what a
 * segment is. The contract is `StackedBar`'s too — `role="img"` with a SUMMARY
 * `aria-label`, and a zero total renders nothing rather than an empty track, which
 * would read as a loading skeleton.
 *
 * The centre readout is `aria-hidden`. It is a restatement of the summary label, and
 * the caller's legend below is the accessible enumeration; announcing all three would
 * read the same figures out three times.
 *
 * Drawn with `stroke-dasharray` rather than a `conic-gradient` because a gradient
 * gives no track, no per-segment tooltip and no way to round the ends, and puts every
 * colour stop inside one unreadable `background` string.
 */
export function Gauge({
  segments,
  ariaLabel,
  centreValue,
  centreLabel,
}: {
  segments: BarSegment[];
  ariaLabel: string;
  centreValue: ReactNode;
  centreLabel?: ReactNode;
}) {
  const shown = segments.filter((segment) => segment.value > 0);
  const total = shown.reduce((sum, segment) => sum + segment.value, 0);
  if (total <= 0) return null;

  let consumed = 0;

  return (
    <div className={styles.gauge} role="img" aria-label={ariaLabel}>
      <svg className={styles.gaugeSvg} viewBox="0 0 128 128" aria-hidden="true" focusable="false">
        <g transform={`rotate(${START_ANGLE} ${CENTRE} ${CENTRE})`}>
          <circle
            className={styles.gaugeTrack}
            cx={CENTRE}
            cy={CENTRE}
            r={RADIUS}
            fill="none"
            strokeDasharray={`${ARC_LENGTH} ${CIRCUMFERENCE}`}
          />
          {shown.map((segment) => {
            const length = (segment.value / total) * ARC_LENGTH;
            const offset = -consumed;
            consumed += length;
            return (
              <circle
                key={segment.key}
                className={`${styles.gaugeArc} ${ARC[segment.family]}`}
                cx={CENTRE}
                cy={CENTRE}
                r={RADIUS}
                fill="none"
                strokeDasharray={`${length} ${CIRCUMFERENCE}`}
                strokeDashoffset={offset}
              >
                <title>{`${segment.label} · ${segment.value}`}</title>
              </circle>
            );
          })}
        </g>
      </svg>

      <div className={styles.gaugeCentre} aria-hidden="true">
        <span className={styles.gaugeValue}>{centreValue}</span>
        {centreLabel ? <span className={styles.gaugeLabel}>{centreLabel}</span> : null}
      </div>
    </div>
  );
}
