import { useMemo, useState } from "react";
import { Link } from "react-router-dom";

import {
  useReply3Backlog,
  useReply3Health,
  useReply3Stats,
  useReply3Waiting,
} from "@/api/queries";
import { REPLY3_API_BASE_URL } from "@/api/client";
import type { ThreadOut } from "@/api/types";
import { Button } from "@/components/Button";
import { Card } from "@/components/Card";
import { CopyableValue } from "@/components/CopyableValue";
import { HelpTip } from "@/components/HelpTip";
import { Kicker } from "@/components/Kicker";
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
import { formatIstDay, istDayKey, parseApiDate } from "@/domain/time";
import { ThreadSheet } from "@/features/ThreadSheet";

import styles from "@/features/replies.module.css";

/** Waiting threads per page. The list is served whole; it is paged here. */
export const WAITING_PAGE_SIZE = 10;

function newestFirst<T>(rows: readonly T[], at: (row: T) => string): T[] {
  const time = (row: T) => parseApiDate(at(row))?.getTime() ?? 0;
  return [...rows].sort((a, b) => time(b) - time(a));
}

/** Consecutive rows sharing an IST day, in the order given. */
function byDay(rows: readonly ThreadOut[]): { key: string; rows: ThreadOut[] }[] {
  const groups: { key: string; rows: ThreadOut[] }[] = [];
  for (const row of rows) {
    const key = istDayKey(row.processed_at);
    const last = groups[groups.length - 1];
    if (last && last.key === key) last.rows.push(row);
    else groups.push({ key, rows: [row] });
  }
  return groups;
}

/**
 * The reply3 twin of `/attention`: partners who are waiting on a person rather than on
 * the next run.
 *
 * This is the screen that earns the dashboard. A stuck send is invisible in the
 * mailbox, invisible in the run log's per-thread blocks, and resolves itself never —
 * so the only thing standing between it and a partner waiting indefinitely is somebody
 * remembering to look. That is exactly the job a screen can take over.
 *
 * **There is no action on any row, and that is not an omission.** Nothing reachable
 * over HTTP may arm or retry a send; an AMBIGUOUS one is deliberately never retried at
 * all, because the partner may already have the reply. The affordance is the copyable
 * thread id — the thing you paste into Gmail, where a human is authorised to look and
 * to decide — beside the subject line and the partner's address (served since
 * 2026-09-30, owner request), so a row can be found without opening Gmail id by id.
 */
export function WaitingScreen() {
  const health = useReply3Health();
  const backlog = useReply3Backlog();
  const waiting = useReply3Waiting();
  const stats = useReply3Stats();
  const [openThread, setOpenThread] = useState<string | null>(null);
  const [page, setPage] = useState(1);
  // Newest first, owner request 2026-09-30: today's threads on top, then yesterday's.
  // The API serves both lists oldest first, which `--health` relies on for "oldest".
  // Above the early return below, as every hook must be.
  const rows = useMemo(() => newestFirst(backlog.data ?? [], (r) => r.updated_at), [backlog.data]);
  const waitingRows = useMemo(
    () => newestFirst(waiting.data ?? [], (r) => r.processed_at),
    [waiting.data],
  );

  if (health.isError && !health.data) {
    return (
      <EmptyState
        headline="The diagnosis service is not answering"
        detail={
          <>
            Nothing reached <code>{REPLY3_API_BASE_URL}</code>. Provisioning is a
            separate service and is unaffected.
          </>
        }
      />
    );
  }

  const pages = Math.max(1, Math.ceil(waitingRows.length / WAITING_PAGE_SIZE));
  // Clamped rather than reset: a thread answered between refetches shrinks the list,
  // and the page a person is reading must not jump back to the first.
  const current = Math.min(page, pages);
  const pageRows = waitingRows.slice((current - 1) * WAITING_PAGE_SIZE, current * WAITING_PAGE_SIZE);
  const loading = backlog.isLoading && !backlog.data;
  // Threads that left this list without a reply from us. Said out loud rather than
  // just dropped: a number that shrinks for no visible reason reads as data lost.
  const closed = stats.data?.closed_threads ?? {};
  const byPerson = closed.closed_answered_by_person ?? 0;
  const outOfScope = closed.closed_out_of_scope ?? 0;

  return (
    <div className={styles.screen}>
      <Card
        kicker={
          <span className={styles.kickerRow}>
            Threads the partner got nothing on
            <HelpTip label="How is this list chosen?">
              Refused or withheld on the latest run, no reply ever sent, no ask ever
              sent, and more than six hours old. A thread that is later answered — by a
              run or by a person — drops out on its own, and so does one the next run
              sees is not an API ticket. The ones a run cannot judge are closed by hand
              with <code>scripts/close_thread.py</code>.
            </HelpTip>
          </span>
        }
        title="Waiting on a person, not on a run"
        edge={waitingRows.length > 0 ? "bad" : "neutral"}
      >
        {waiting.isLoading && !waiting.data ? (
          <LoadingState label="Loading the queue" />
        ) : null}
        {waiting.isError ? <ErrorState error={waiting.error} /> : null}

        {!waiting.isLoading && !waiting.isError && waitingRows.length === 0 ? (
          <EmptyState
            tone="result"
            headline="No partner is waiting on a person"
            detail="Every thread this box has refused or withheld has since been answered, asked about, or is too recent to chase."
          />
        ) : null}

        {byPerson + outOfScope > 0 ? (
          <p className={styles.hint}>
            {`Closed without a reply from us: ${byPerson} answered by a person, ${outOfScope} not an API ticket.`}
          </p>
        ) : null}

        {waitingRows.length > 0 ? (
          <div className={styles.threadSection}>
            {byDay(pageRows).map((group) => (
              <div className={styles.threadSection} key={group.key}>
                <Kicker>{formatIstDay(group.rows[0].processed_at)}</Kicker>
                {group.rows.map((row) => (
                  <div className={styles.threadRow} key={`${row.thread_id}-${row.diagnosis_id}`}>
                    <div className={styles.threadRowHead}>
                      <FamilyChip family={familyForOutcome(row.family)} title={row.outcome}>
                        {labelForFamily(row.family)}
                      </FamilyChip>
                      <span className={styles.ledgerCode}>{row.outcome}</span>
                      <Timestamp value={row.processed_at} mode="short" muted />
                    </div>
                    {row.subject ? <p className={styles.threadSubject}>{row.subject}</p> : null}
                    <p className={styles.hint}>
                      {sentenceForOutcome(row.outcome, row.meaning ?? undefined)}
                    </p>
                    {row.detail ? <p className={styles.detailCell}>{row.detail}</p> : null}
                    <div className={styles.factRow}>
                      {/* The thread id IS the action — it is what you paste into Gmail. */}
                      <CopyableValue value={row.thread_id} label="Gmail thread id" />
                      <CopyableValue
                        value={row.partner_email}
                        label="Partner email"
                        emptyText="not stored yet"
                      />
                      <button
                        type="button"
                        className={styles.rowButton}
                        onClick={() => setOpenThread(row.thread_id)}
                      >
                        Every decision on it
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            ))}
            {pages > 1 ? (
              <div className={styles.pager}>
                <Button
                  variant="quiet"
                  size="small"
                  onClick={() => setPage(Math.max(1, current - 1))}
                  disabled={current <= 1}
                >
                  Previous
                </Button>
                <span className={styles.pagerText}>
                  page {current} of {pages} · {waitingRows.length} thread
                  {waitingRows.length === 1 ? "" : "s"}
                </span>
                <Button
                  variant="quiet"
                  size="small"
                  onClick={() => setPage(Math.min(pages, current + 1))}
                  disabled={current >= pages}
                >
                  Next
                </Button>
              </div>
            ) : null}
          </div>
        ) : null}
      </Card>

      <Card
        kicker={
          <span className={styles.kickerRow}>
            Sends nothing will touch again
            <HelpTip label="What lands here?">
              A send that was claimed but never confirmed: the provider refused it
              twice, or it neither confirmed nor denied delivery, or a run died holding
              the claim. Nothing automatic retries these — an ambiguous one is never
              retried on purpose, because the partner may already have the reply.
            </HelpTip>
          </span>
        }
        title="Claimed, then never confirmed"
        edge={rows.length > 0 ? "bad" : "neutral"}
      >
        {loading ? <LoadingState label="Loading the queue" /> : null}
        {backlog.isError ? <ErrorState error={backlog.error} /> : null}

        {!loading && !backlog.isError && rows.length === 0 ? (
          <EmptyState
            tone="result"
            headline="No send needs a person"
            detail="Every reply this box has claimed was either confirmed delivered or cleanly refused. Nothing is half-sent."
          />
        ) : null}

        {rows.length > 0 ? (
          <div className={styles.threadSection}>
            {rows.map((row) => (
              <div className={styles.threadRow} key={row.idempotency_key}>
                <div className={styles.threadRowHead}>
                  <FamilyChip
                    family={familyForSendState(row.status)}
                    title={hintForSendState(row.status)}
                  >
                    {row.status}
                  </FamilyChip>
                  <button
                    type="button"
                    className={styles.rowButton}
                    onClick={() => setOpenThread(row.thread_id)}
                  >
                    <span className={styles.idCell}>{row.thread_id}</span>
                  </button>
                  <span className={styles.ledgerCode}>
                    attempt {row.attempts} · {row.decision}
                  </span>
                  <Timestamp value={row.updated_at} mode="short" muted />
                </div>
                <p className={styles.hint}>{hintForSendState(row.status)}</p>
                {row.detail ? <p className={styles.detailCell}>{row.detail}</p> : null}
              </div>
            ))}
          </div>
        ) : null}
      </Card>

      <p className={styles.sentence}>
        Two lists, and they are not added together here — a thread the pipeline declined
        to answer and a send that half-happened need different things done about them.
        The combined figure, with the overlap removed, is on{" "}
        <Link to="/replies">the report</Link>.
      </p>

      <ThreadSheet threadId={openThread} onClose={() => setOpenThread(null)} />
    </div>
  );
}
