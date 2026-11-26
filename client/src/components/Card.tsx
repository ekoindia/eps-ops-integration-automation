import type { ReactNode } from "react";

import type { Family } from "@/domain/stages";

import styles from "./Card.module.css";
import { Kicker } from "./Kicker";

const EDGE: Record<Family, string> = {
  good: styles.edgeGood,
  warn: styles.edgeWarn,
  bad: styles.edgeBad,
  info: styles.edgeInfo,
  neutral: styles.edgeNeutral,
};

/** A filled card. The fill replaces the status family; the two never combine. */
export type CardTone = "plain" | "accent" | "ink";

const TONE: Record<CardTone, string> = {
  plain: "",
  accent: styles.toneAccent,
  ink: styles.toneInk,
};

interface CardProps {
  kicker?: ReactNode;
  title?: ReactNode;
  action?: ReactNode;
  /** Adds the 3px status-family left edge from the kit's agent-run card. */
  edge?: Family;
  /**
   * Fills the card. `accent` is the one brand-filled tile on a board — at most one
   * per view, and it marks a *role*, never a value: a tile that fills when its
   * number is non-zero is deriving tone from data, which is the thing `Figure`'s
   * `family` prop exists to refuse. `ink` is the dark readout card.
   *
   * A toned card takes no `edge`, and nothing inside it takes a `family`: the fill
   * is the tone, and a green chip on an orange tile is neither readable nor
   * meaningful. Everything else inverts for free, because the tone re-points the
   * ink and line tokens its children already read.
   */
  tone?: CardTone;
  footer?: ReactNode;
  children?: ReactNode;
  className?: string;
  as?: "div" | "section" | "article" | "li";
}

export function Card({
  kicker,
  title,
  action,
  edge,
  tone = "plain",
  footer,
  children,
  className,
  as: Tag = "section",
}: CardProps) {
  const classes = [styles.card, TONE[tone], edge ? styles.edged : "", className ?? ""]
    .filter(Boolean)
    .join(" ");

  return (
    // data-tone carries the family into the DOM for the tests, which run with CSS
    // modules disabled and so cannot assert on a generated class name.
    <Tag className={classes} data-tone={edge ?? undefined}>
      {edge ? <span className={`${styles.edge} ${EDGE[edge]}`} aria-hidden="true" /> : null}

      {kicker || title || action ? (
        <div className={styles.head}>
          <div className={styles.headText}>
            {kicker ? <Kicker>{kicker}</Kicker> : null}
            {title ? <h2>{title}</h2> : null}
          </div>
          {action ? <div className={styles.headAction}>{action}</div> : null}
        </div>
      ) : null}

      {children}

      {footer ? <div className={styles.footer}>{footer}</div> : null}
    </Tag>
  );
}
