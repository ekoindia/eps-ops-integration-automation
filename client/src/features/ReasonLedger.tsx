import { Link } from "react-router-dom";

import { Card } from "@/components/Card";
import { HelpTip } from "@/components/HelpTip";
import { StackedBar } from "@/components/StackedBar";
import { FamilyChip } from "@/components/StatusChip";
import { EmptyState, ErrorState, LoadingState } from "@/components/States";
import { labelForFamily, type OutcomeRow } from "@/domain/outcomes";

import styles from "./replies.module.css";

/**
 * Where every decision went, ranked by how often — the answer to "why was almost
 * nothing answered?", which is the question this whole half of the dashboard exists
 * to put on a screen.
 *
 * The count is a figure and the reason is a **sentence**, because the reason is the
 * content. The API serves `meaning` on every row precisely so the sentence can lead
 * and the code can sit underneath as provenance; a screen that led with the code would
 * be making every reader learn a 38-word vocabulary to read a number.
 *
 * Refusals are gold, never red. A refusal is this system working correctly — it
 * declined to answer rather than guess — and on the live box refusals outnumber sends
 * twenty to one, so red here would mean a permanently red screen that nobody reads.
 *
 * The code links to the decision log filtered to it rather than filtering in place:
 * the log is its own route now, and a filtered view that cannot be linked to or pasted
 * into a message is a view somebody has to rebuild by hand every time.
 */
export function ReasonLedger({
  rows,
  decided,
  loading,
  error,
}: {
  rows: OutcomeRow[];
  decided: number;
  loading: boolean;
  error: unknown;
}) {
  const historical = rows.filter((row) => row.historical).reduce((sum, row) => sum + row.count, 0);

  return (
    <Card
      kicker={
        <span className={styles.kickerRow}>
          Why the rest was not answered
          <HelpTip label="How do I read this?">
            Every ticket this box has decided, grouped by what it decided and why.
            Refusals are gold rather than red because a refusal is this system working
            correctly — it declined to answer rather than guess. Select a code to see
            the decisions behind it.
          </HelpTip>
        </span>
      }
      title={
        decided > 0
          ? `Where ${decided} decision${decided === 1 ? "" : "s"} went`
          : "Where decisions go"
      }
    >
      {loading ? <LoadingState label="Loading the ledger" /> : null}
      {error ? <ErrorState error={error} /> : null}

      {!loading && !error && rows.length === 0 && decided > 0 ? (
        <EmptyState
          tone="result"
          headline="Every thread was answered"
          detail="Nothing was refused, withheld or skipped. That has not happened on a real box yet — worth a second look at the counts."
        />
      ) : null}

      <StackedBar
        ariaLabel="Decisions by outcome group"
        segments={rows.map((row) => ({
          key: row.code,
          family: row.family,
          value: row.count,
          label: row.code,
        }))}
      />

      <ul className={styles.ledger}>
        {rows.map((row) => (
          <li className={styles.ledgerRow} key={row.code}>
            <span
              className={`${styles.ledgerCount} ${row.historical ? styles.ledgerCountPast : ""}`}
            >
              {row.count}
            </span>
            <div className={styles.ledgerBody}>
              <p
                className={`${styles.ledgerSentence} ${
                  row.historical ? styles.ledgerSentencePast : ""
                }`}
              >
                {row.sentence}
              </p>
              <span className={styles.ledgerMeta}>
                <FamilyChip family={row.family} title={labelForFamily(row.apiFamily)}>
                  {labelForFamily(row.apiFamily)}
                </FamilyChip>
                <Link
                  to={`/replies/log?outcome=${encodeURIComponent(row.code)}`}
                  className={styles.ledgerCode}
                >
                  {row.code}
                </Link>
              </span>
            </div>
          </li>
        ))}
      </ul>

      {historical > 0 ? (
        <p className={styles.sentence}>
          {historical} of these predate the change to direct sending and cannot recur.
          They are counted because they happened, and greyed because there is nothing to
          do about them.
        </p>
      ) : null}
    </Card>
  );
}
