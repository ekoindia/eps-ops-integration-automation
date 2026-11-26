import { useReply3ReviewReply, useReply3Thread } from "@/api/queries";
import type { ReviewOut } from "@/api/types";
import { Button } from "@/components/Button";
import { CopyableValue } from "@/components/CopyableValue";
import { Kicker } from "@/components/Kicker";
import { Sheet } from "@/components/Sheet";
import { FamilyChip } from "@/components/StatusChip";
import { EmptyState, ErrorState, LoadingState } from "@/components/States";
import { Timestamp } from "@/components/Timestamp";
import {
  familyForOutcome,
  familyForSendState,
  hintForSendState,
  labelForFamily,
  sentenceForOutcome,
} from "@/domain/outcomes";

import styles from "./replies.module.css";

/**
 * One thread, in full: every decision and every send attempt on it.
 *
 * An unknown id is a 200 with empty lists rather than a 404, because a thread id is
 * something a person pastes in from a mail — so "this box has never seen that thread"
 * is a true answer and is rendered as an empty state, never as an error.
 *
 * **There is no reply body here and there must never be one.** The API serves a sent
 * message's id as proof it went out and nothing of its text, on purpose; an affordance
 * to "view the reply" would promise a thing that was deliberately withheld. The same
 * goes for the partner's address — the thread id is what resolves to the person, in
 * Gmail, where a human is already authorised to look.
 */
export function ThreadSheet({
  threadId,
  onClose,
}: {
  threadId: string | null;
  onClose: () => void;
}) {
  const thread = useReply3Thread(threadId);

  if (!threadId) return null;

  const empty =
    thread.data && thread.data.history.length === 0 && thread.data.sends.length === 0;

  return (
    <Sheet
      open
      kicker="Thread"
      title="One ticket, every decision on it"
      onClose={onClose}
      actions={
        <Button variant="secondary" onClick={onClose}>
          Close
        </Button>
      }
    >
      {thread.data?.subject ? (
        <p className={styles.threadSubject}>{thread.data.subject}</p>
      ) : null}
      <div className={styles.factRow}>
        <CopyableValue value={threadId} label="Gmail thread id" />
        {thread.data?.partner_email ? (
          <CopyableValue value={thread.data.partner_email} label="Partner email" />
        ) : null}
      </div>

      {thread.isLoading ? <LoadingState label="Loading the thread" /> : null}
      {thread.isError ? <ErrorState error={thread.error} /> : null}

      {empty ? (
        <EmptyState
          headline="This box has never seen that thread"
          detail="A true answer, not a failure — the id is valid but nothing here has decided anything about it."
        />
      ) : null}

      {thread.data && thread.data.history.length > 0 ? (
        <div className={styles.threadSection}>
          <Kicker>Decisions, newest first</Kicker>
          {/* The API serves history oldest first (ORDER BY processed_at). */}
          {[...thread.data.history].reverse().map((entry) => (
            <div className={styles.threadRow} key={entry.diagnosis_id}>
              <div className={styles.threadRowHead}>
                <FamilyChip family={familyForOutcome(entry.family)} title={entry.outcome}>
                  {labelForFamily(entry.family)}
                </FamilyChip>
                <span className={styles.ledgerCode}>{entry.outcome}</span>
                <Timestamp value={entry.processed_at} mode="absolute" muted />
              </div>
              <p className={styles.hint}>
                {sentenceForOutcome(entry.outcome, entry.meaning ?? undefined)}
              </p>
              {entry.detail ? <p className={styles.detailCell}>{entry.detail}</p> : null}
              {/* The id of the message that was sent, when one was. Its presence is the
                  proof of delivery — the reply text itself lives in Gmail and this API
                  will not serve it. */}
              {entry.sent_message_id ? (
                <CopyableValue value={entry.sent_message_id} label="Sent message id" />
              ) : null}
            </div>
          ))}
        </div>
      ) : null}

      {thread.data && thread.data.sends.length > 0 ? (
        <div className={styles.threadSection}>
          <Kicker>Send attempts</Kicker>
          {thread.data.sends.map((send) => (
            <div className={styles.threadRow} key={send.idempotency_key}>
              <div className={styles.threadRowHead}>
                <FamilyChip
                  family={familyForSendState(send.status)}
                  title={hintForSendState(send.status)}
                >
                  {send.status}
                </FamilyChip>
                <span className={styles.ledgerCode}>
                  attempt {send.attempts} · {send.decision}
                </span>
                <Timestamp value={send.updated_at} mode="absolute" muted />
              </div>
              {send.detail ? <p className={styles.detailCell}>{send.detail}</p> : null}
              {send.status === "SENT" && send.provider_message_id ? (
                <ReplyReview
                  threadId={threadId}
                  messageId={send.provider_message_id}
                  review={thread.data?.reviews?.find(
                    (r) => r.provider_message_id === send.provider_message_id,
                  )}
                />
              ) : null}
              {send.needs_a_human ? (
                <p className={styles.hint}>{hintForSendState(send.status)}</p>
              ) : null}
            </div>
          ))}
        </div>
      ) : null}
    </Sheet>
  );
}

/**
 * "Was this reply right?" on one sent reply (owner, 2026-10-07). The verdict is the
 * only record of whether the bot's answers are correct; the latest click wins.
 */
function ReplyReview({
  threadId,
  messageId,
  review,
}: {
  threadId: string;
  messageId: string;
  review: ReviewOut | undefined;
}) {
  const mark = useReply3ReviewReply(threadId);
  const send = (verdict: "right" | "wrong") =>
    mark.mutate({ provider_message_id: messageId, verdict, note: "" });
  return (
    <div className={styles.reviewRow}>
      <span className={styles.hint}>
        {review
          ? `Marked ${review.verdict}${review.reviewer ? ` by ${review.reviewer}` : ""}`
          : "Was this reply right?"}
      </span>
      <Button
        size="small"
        variant={review?.verdict === "right" ? "primary" : "secondary"}
        disabled={mark.isPending}
        onClick={() => send("right")}
      >
        Right
      </Button>
      <Button
        size="small"
        variant={review?.verdict === "wrong" ? "danger" : "secondary"}
        disabled={mark.isPending}
        onClick={() => send("wrong")}
      >
        Wrong
      </Button>
      {mark.isError ? <span className={styles.hint}>Could not save: {mark.error.message}</span> : null}
    </div>
  );
}
