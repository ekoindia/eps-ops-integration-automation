import type { ReactNode } from "react";

import styles from "./Kicker.module.css";

export function Kicker({ children, id }: { children: ReactNode; id?: string }) {
  return (
    <span className={styles.kicker} id={id}>
      {children}
    </span>
  );
}
