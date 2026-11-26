import type { Family } from "@/domain/stages";
import { useStageView } from "@/domain/useStageIndex";

import styles from "./StatusChip.module.css";

const FAMILY_CLASS: Record<Family, string> = {
  good: styles.good,
  warn: styles.warn,
  bad: styles.bad,
  info: styles.info,
  neutral: styles.neutral,
};

/**
 * The most-used component in the app.
 *
 * It deliberately takes NO colour prop. The stage determines the family, always, so
 * the same stage cannot render two ways on two screens. If you find yourself wanting
 * to override the colour here, the mapping in `domain/stages.ts` is the thing to change.
 */
export function StatusChip({ stage }: { stage: string }) {
  const view = useStageView(stage);
  return (
    <span className={`${styles.chip} ${FAMILY_CLASS[view.family]}`} title={view.hint}>
      <span className={styles.dot} aria-hidden="true" />
      {view.label}
    </span>
  );
}

/** The same visual, driven by a family directly — for things that are not stages. */
export function FamilyChip({
  family,
  children,
  title,
}: {
  family: Family;
  children: React.ReactNode;
  title?: string;
}) {
  return (
    <span className={`${styles.chip} ${FAMILY_CLASS[family]}`} title={title}>
      <span className={styles.dot} aria-hidden="true" />
      {children}
    </span>
  );
}
