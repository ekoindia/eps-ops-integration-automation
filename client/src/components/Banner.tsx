import { CircleAlert, Info, OctagonAlert, TriangleAlert } from "lucide-react";
import type { ReactNode } from "react";

import type { Family } from "@/domain/stages";

import styles from "./Banner.module.css";

const ICON = { size: 20, strokeWidth: 1.6, "aria-hidden": true } as const;

const CLASS: Record<Family, string> = {
  good: styles.good,
  warn: styles.warn,
  bad: styles.bad,
  info: styles.info,
  neutral: styles.neutral,
};

const MARK: Record<Family, ReactNode> = {
  good: <Info {...ICON} />,
  warn: <TriangleAlert {...ICON} />,
  bad: <OctagonAlert {...ICON} />,
  info: <Info {...ICON} />,
  neutral: <CircleAlert {...ICON} />,
};

/**
 * A full-width statement about the box as a whole.
 *
 * Reserved for the conditions that change what everything else on screen means:
 * a missing Gmail token (nothing can run), a dry run (nothing is being created),
 * a credential override (the mail is not going to the partner).
 */
export function Banner({
  family,
  headline,
  detail,
  action,
}: {
  family: Family;
  headline: string;
  detail?: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className={`${styles.banner} ${CLASS[family]}`} role={family === "bad" ? "alert" : "status"}>
      <span className={styles.mark}>{MARK[family]}</span>
      <span className={styles.text}>
        <span className={styles.headline}>{headline}</span>
        {detail ? <span className={styles.detail}>{detail}</span> : null}
      </span>
      {action ? <span className={styles.action}>{action}</span> : null}
    </div>
  );
}
