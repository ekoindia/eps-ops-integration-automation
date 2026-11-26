import { useState } from "react";
import { Link } from "react-router-dom";

import { useIntake, useRequests, useResolveIntake, useRevive } from "@/api/queries";
import type { IntakeOut, RequestSummary } from "@/api/types";
import { Button } from "@/components/Button";
import { Card } from "@/components/Card";
import { CopyableValue } from "@/components/CopyableValue";
import { Kicker } from "@/components/Kicker";
import { StatusChip } from "@/components/StatusChip";
import { ReviveSheet } from "@/features/ReviveSheet";
import { EmptyState, ErrorState, LoadingState } from "@/components/States";
import { Timestamp } from "@/components/Timestamp";
import { fixIsAMessageToOnboarding, reasonCopy } from "@/domain/intake";

import styles from "./AttentionScreen.module.css";

/**
 * Screen D — the screen that justifies the dashboard. It replaces somebody
 * remembering to check.
 *
 * One queue, three sources, each row carrying the one action that exists. There is
 * deliberately no bulk resolve and no bulk revive: a bulk revive is how three broken
 * requests become thirty-three browser launches against the shared 3scale account,
 * and a bulk clear turns the intake ledger back into the silence it replaced.
 */
export function AttentionScreen() {
  // ?needs_human=true is the work queue, returned OLDEST FIRST — deliberately,
  // because the oldest mail is closest to falling out of the seven-day search
  // window. Every other list in the app is newest-first. Do not "fix" it.
  const intake = useIntake({ needs_human: true, page_size: 100 });
  const parked = useRequests({ stage: ["PARKED"], page_size: 100 });
  const quarantined = useRequests({ stage: ["QUARANTINED"], page_size: 100 });

  const loading =
    (intake.isLoading && !intake.data) ||
    (parked.isLoading && !parked.data) ||
    (quarantined.isLoading && !quarantined.data);

  const error = intake.error ?? parked.error ?? quarantined.error;

  const intakeRows = intake.data?.items ?? [];
  const parkedRows = parked.data?.items ?? [];
  const quarantinedRows = quarantined.data?.items ?? [];
  const total = intakeRows.length + parkedRows.length + quarantinedRows.length;

  if (loading) return <LoadingState label="Loading the queue" />;
  if (error && !intake.data && !parked.data && !quarantined.data) {
    return <ErrorState error={error} />;
  }

  if (total === 0) {
    return (
      <EmptyState
        tone="result"
        headline="Nothing needs you"
        detail="No unreadable mail, no parked request, nothing quarantined. Blocked requests are not counted here — those are a work queue waiting on a config switch, not a fault."
        actions={<Link to="/requests">Browse all requests</Link>}
      />
    );
  }

  return (
    <div className={styles.screen}>
      {intakeRows.length > 0 ? (
        <Card
          kicker="Unreadable mail"
          title={`${intakeRows.length} to read by hand`}
        >
          <p className={styles.sectionNote}>
            Oldest first — the oldest mail is closest to falling out of the seven-day
            Gmail search window.
          </p>
          <ul className={styles.queue}>
            {intakeRows.map((row) => (
              <IntakeRow key={row.gmail_message_id} row={row} />
            ))}
          </ul>
        </Card>
      ) : null}

      {parkedRows.length > 0 ? (
        <Card kicker="Parked" title={`${parkedRows.length} frozen until somebody presses Retry`}>
          <p className={styles.sectionNote}>
            These gave up after the maximum attempts. They will never be tried again on
            their own.
          </p>
          <ul className={styles.queue}>
            {parkedRows.map((row) => (
              <ParkedRow key={row.csp_code} row={row} />
            ))}
          </ul>
        </Card>
      ) : null}

      {quarantinedRows.length > 0 ? (
        <Card kicker="Quarantined" title={`${quarantinedRows.length} ambiguous`}>
          <p className={styles.sectionNote}>
            The system found an ambiguity and refused to guess. There is no action in
            the API for these — read the error and handle them outside the dashboard.
          </p>
          <ul className={styles.queue}>
            {quarantinedRows.map((row) => (
              <QuarantinedRow key={row.csp_code} row={row} />
            ))}
          </ul>
        </Card>
      ) : null}
    </div>
  );
}

function IntakeRow({ row }: { row: IntakeOut }) {
  const copy = reasonCopy(row.reason);
  const resolve = useResolveIntake();
  const [note, setNote] = useState("");
  const messageToOnboarding = fixIsAMessageToOnboarding(row.reason);

  return (
    <Card as="li" edge="bad" kicker={row.outcome} title={copy.sentence}>
      <div className={styles.rowHead}>
        <div className={styles.rowTitle}>
          <span className={styles.subject}>{row.subject ?? "(no subject)"}</span>
          <span className={styles.sender}>{row.sender ?? "(no sender)"}</span>
        </div>
      </div>

      <p className={styles.whatToDo}>{copy.whatToDo}</p>

      {/* The fix for this one is a message to the onboarding team, not a button here,
          so the row hands over the subject line to paste into that message. */}
      {messageToOnboarding && row.subject ? (
        <CopyableValue value={row.subject} label="Subject to quote to onboarding" />
      ) : null}

      <div className={styles.noteField}>
        <label className={styles.rowTitle} style={{ flex: "1 1 240px" }}>
          <Kicker>Note (optional)</Kicker>
          <input
            className={styles.noteInput}
            type="text"
            maxLength={500}
            value={note}
            placeholder="sent by hand"
            onChange={(event) => setNote(event.target.value)}
          />
        </label>
        {/* "Mark as handled", never "Fix" — the outcome stays `unparsed` on purpose,
            because the mail really was unreadable and rewriting that would erase the
            evidence of the parser gap. */}
        <Button
          variant="primary"
          onClick={() =>
            resolve.mutate({ messageId: row.gmail_message_id, note: note || undefined })
          }
          disabled={resolve.isPending}
        >
          {resolve.isPending ? "Marking…" : "Mark as handled"}
        </Button>
      </div>

      {resolve.isError ? <ErrorState error={resolve.error} /> : null}

      <div className={styles.meta}>
        {/* first_seen_at, never internal_date: that is an RFC-2822 string and sorts
            alphabetically, so August would land before February. */}
        <span>
          first seen <Timestamp value={row.first_seen_at} mode="short" />
        </span>
        <span>message {row.gmail_message_id}</span>
        {row.csp_code ? <span>code {row.csp_code}</span> : null}
      </div>
    </Card>
  );
}

function ParkedRow({ row }: { row: RequestSummary }) {
  const revive = useRevive();
  const [confirming, setConfirming] = useState(false);

  return (
    <Card as="li" edge="bad">
      <div className={styles.rowHead}>
        <div className={styles.rowTitle}>
          <Link to={`/requests/${row.csp_code}`} className={styles.code}>
            {row.csp_code}
          </Link>
          <StatusChip stage={row.stage} />
        </div>
        <div className={styles.rowActions}>
          <Button
            variant="primary"
            onClick={() => setConfirming(true)}
            disabled={revive.isPending || revive.isSuccess}
          >
            {revive.isSuccess ? "Will retry" : "Retry on next run"}
          </Button>
        </div>
      </div>

      {row.last_error ? <p className={styles.errorText}>{row.last_error}</p> : null}

      {revive.isError ? <ErrorState error={revive.error} /> : null}

      <div className={styles.meta}>
        <span>
          attempts {row.attempts} · created <Timestamp value={row.created_at} mode="short" />
        </span>
      </div>

      <ReviveSheet
        open={confirming}
        cspCode={row.csp_code}
        onClose={() => setConfirming(false)}
        onConfirm={() => revive.mutate(row.csp_code)}
      />
    </Card>
  );
}

function QuarantinedRow({ row }: { row: RequestSummary }) {
  return (
    <Card as="li" edge="bad">
      <div className={styles.rowHead}>
        <div className={styles.rowTitle}>
          <Link to={`/requests/${row.csp_code}`} className={styles.code}>
            {row.csp_code}
          </Link>
          <StatusChip stage={row.stage} />
        </div>
      </div>

      {/* No button at all. A greyed-out Retry here would be a lie: quarantine is
          terminal by design, because the alternative is guessing at a credential. */}
      <p className={styles.whatToDo}>
        This needs to be handled by hand. There is no action in the API for it.
      </p>

      {row.last_error ? <p className={styles.errorText}>{row.last_error}</p> : null}

      <div className={styles.meta}>
        <span>
          created <Timestamp value={row.created_at} mode="short" />
        </span>
      </div>
    </Card>
  );
}
