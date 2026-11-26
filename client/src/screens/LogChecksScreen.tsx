import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { REPLY3_API_BASE_URL } from "@/api/client";
import { useReply3Health, useReply3LogChecks, useReply3MarkLogsChecked } from "@/api/queries";
import type { LogCheck, LogCheckStatus } from "@/api/types";
import { Button } from "@/components/Button";
import { Card } from "@/components/Card";
import { CopyableValue } from "@/components/CopyableValue";
import { HelpTip } from "@/components/HelpTip";
import { Kicker } from "@/components/Kicker";
import { FamilyChip } from "@/components/StatusChip";
import { EmptyState, ErrorState, LoadingState } from "@/components/States";
import { Timestamp } from "@/components/Timestamp";
import { familyForOutcome } from "@/domain/outcomes";
import { formatIstDay, istDayKey, parseApiDate } from "@/domain/time";
import { ThreadSheet } from "@/features/ThreadSheet";

import shared from "@/features/replies.module.css";
import styles from "./LogChecksScreen.module.css";

const STATUSES: { key: LogCheckStatus; label: string }[] = [
  { key: "open", label: "To check" },
  { key: "checked", label: "Checked" },
  { key: "all", label: "All" },
];

const TITLES: Record<LogCheckStatus, string> = {
  open: "Read our logs for these threads",
  checked: "Threads somebody has already checked",
  all: "Every thread that pointed at our side",
};

function statusFrom(raw: string | null): LogCheckStatus {
  return raw === "checked" || raw === "all" ? raw : "open";
}

function newestFirst(rows: readonly LogCheck[]): LogCheck[] {
  const time = (row: LogCheck) => parseApiDate(row.created_at)?.getTime() ?? 0;
  return [...rows].sort((a, b) => time(b) - time(a));
}

/** Consecutive rows sharing an IST day, in the order given. */
function byDay(rows: readonly LogCheck[]): { key: string; rows: LogCheck[] }[] {
  const groups: { key: string; rows: LogCheck[] }[] = [];
  for (const row of rows) {
    const key = istDayKey(row.created_at);
    const last = groups[groups.length - 1];
    if (last && last.key === key) last.rows.push(row);
    else groups.push({ key, rows: [row] });
  }
  return groups;
}

/**
 * Threads where the fault may be ours, so our server logs are worth reading
 * (owner, 2026-10-08).
 *
 * The bot already decides this for every staff notice ("Check our server logs: YES")
 * and says what to search by. Until now that answer reached the notice list and
 * nobody else; this screen is the same answer, kept.
 *
 * **No credential value is shown, by design.** The API serves the call time, the
 * `client_ref_id` and the API path; for `initiator_id`, `user_code` and
 * `developer_key` it says only that the partner sent one, and the staff notice email
 * carries the values.
 *
 * "Logs checked" records that a person looked, and nothing else. It does not answer
 * the partner, so the thread stays on the waiting queue until somebody replies.
 */
export function LogChecksScreen() {
  const health = useReply3Health();
  const [params, setParams] = useSearchParams();
  const status = statusFrom(params.get("status"));
  const checks = useReply3LogChecks(status);
  const [openThread, setOpenThread] = useState<string | null>(null);
  const rows = useMemo(() => newestFirst(checks.data ?? []), [checks.data]);

  if (health.isError && !health.data) {
    return (
      <EmptyState
        headline="The diagnosis service is not answering"
        detail={
          <>
            Nothing reached <code>{REPLY3_API_BASE_URL}</code>. Provisioning is a separate
            service and is unaffected.
          </>
        }
      />
    );
  }

  const setStatus = (next: LogCheckStatus) => {
    const updated = new URLSearchParams(params);
    if (next === "open") updated.delete("status");
    else updated.set("status", next);
    setParams(updated, { replace: true });
  };

  return (
    <div className={shared.screen}>
      <Card
        kicker={
          <span className={shared.kickerRow}>
            Where the fault may be ours
            <HelpTip label="Why is a thread here?">
              The bot lists a thread when the partner&rsquo;s latest mail points at our side:
              the fault looks like ours, our server answered 5xx, live answered 401 or 403,
              their request looks right but still fails, or the API sent an error the bot
              could not explain from their request. It is the same answer the staff notice
              gives. A new mail from the partner puts the thread back on the list.
            </HelpTip>
          </span>
        }
        title={TITLES[status]}
        action={<StatusSwitch value={status} onChange={setStatus} />}
        edge={status === "open" && rows.length > 0 ? "warn" : "neutral"}
      >
        {checks.isLoading && !checks.data ? <LoadingState label="Loading the list" /> : null}
        {checks.isError ? <ErrorState error={checks.error} /> : null}

        {!checks.isLoading && !checks.isError && rows.length === 0 ? (
          <EmptyState
            tone="result"
            headline={
              status === "checked" ? "Nobody has marked a thread checked yet" : "Nothing to check"
            }
            detail={
              status === "checked"
                ? "When somebody reads our logs for a thread and marks it, it shows here with their note."
                : "The bot will list a thread here when the fault looks like ours."
            }
          />
        ) : null}

        {rows.length > 0 ? (
          <div className={shared.threadSection}>
            {byDay(rows).map((group) => (
              <div className={shared.threadSection} key={group.key}>
                <Kicker>{formatIstDay(group.rows[0].created_at)}</Kicker>
                {group.rows.map((row) => (
                  <LogCheckRow
                    key={row.thread_id}
                    row={row}
                    onOpen={() => setOpenThread(row.thread_id)}
                  />
                ))}
              </div>
            ))}
          </div>
        ) : null}
      </Card>

      <p className={shared.sentence}>
        Marking a thread checked does not answer the partner. It stays on{" "}
        <Link to="/queue?tab=replies">Waiting on a person</Link> until somebody replies.
      </p>

      <ThreadSheet threadId={openThread} onClose={() => setOpenThread(null)} />
    </div>
  );
}

function StatusSwitch({
  value,
  onChange,
}: {
  value: LogCheckStatus;
  onChange: (next: LogCheckStatus) => void;
}) {
  return (
    <div className={styles.switch} role="group" aria-label="Show">
      {STATUSES.map((item) => (
        <button
          key={item.key}
          type="button"
          className={styles.switchButton}
          aria-pressed={value === item.key}
          onClick={() => onChange(item.key)}
        >
          {item.label}
        </button>
      ))}
    </div>
  );
}

function LogCheckRow({ row, onOpen }: { row: LogCheck; onOpen: () => void }) {
  const [marking, setMarking] = useState(false);
  return (
    <article className={shared.threadRow} aria-label={row.subject ?? row.thread_id}>
      <div className={shared.threadRowHead}>
        <FamilyChip family={familyForOutcome(row.family)} title={row.issue}>
          {row.issue_title}
        </FamilyChip>
        <span className={shared.ledgerCode}>{row.outcome}</span>
        <Timestamp value={row.created_at} mode="short" muted />
      </div>
      {row.subject ? <p className={shared.threadSubject}>{row.subject}</p> : null}
      <p className={shared.hint}>{sentence(row.reason)}</p>

      <SearchKeys search={row.search} />

      <div className={shared.factRow}>
        <CopyableValue value={row.thread_id} label="Gmail thread id" />
        <CopyableValue value={row.partner_email} label="Partner email" emptyText="not stored yet" />
      </div>

      {row.checked_at ? (
        <p className={styles.checked}>
          Logs checked{row.checked_by ? ` by ${row.checked_by}` : ""},{" "}
          <Timestamp value={row.checked_at} mode="relative" />
          {row.note ? <span className={styles.note}>{row.note}</span> : null}
        </p>
      ) : null}

      {marking ? (
        <MarkForm
          threadId={row.thread_id}
          initialNote={row.note ?? ""}
          onDone={() => setMarking(false)}
        />
      ) : (
        <div className={styles.actions}>
          <Button size="small" onClick={() => setMarking(true)}>
            {row.checked_at ? "Change note" : "Mark logs checked"}
          </Button>
          <button type="button" className={shared.rowButton} onClick={onOpen}>
            Every decision on it
          </button>
        </div>
      )}
    </article>
  );
}

/** The reason as the notice words it, made into a sentence on its own. */
function sentence(reason: string): string {
  const text = reason.trim();
  return text ? text.charAt(0).toUpperCase() + text.slice(1) : "";
}

/**
 * What to search our logs by. The one dense block on the screen, because it is the
 * reason the screen exists: each value is copyable, in the order worth trying.
 */
function SearchKeys({ search }: { search: LogCheck["search"] }) {
  const rows: { label: string; value: string }[] = [];
  if (search.call_time) {
    rows.push({
      label: search.call_time_exact ? "Time of the call" : "Around (when they wrote)",
      value: search.call_time,
    });
  }
  if (search.client_ref_id) rows.push({ label: "client_ref_id", value: search.client_ref_id });
  if (search.api_path) rows.push({ label: "API path", value: search.api_path });
  const named = search.credentials_in_notice;

  if (rows.length === 0 && named.length === 0) {
    return (
      <p className={styles.searchEmpty}>
        Their mail carries nothing to search by. Open the thread in Gmail for the time they
        wrote.
      </p>
    );
  }

  return (
    <div className={styles.search}>
      <Kicker>Search our logs by</Kicker>
      {rows.length > 0 ? (
        <dl className={styles.keys}>
          {rows.map((item) => (
            <div className={styles.key} key={item.label}>
              <dt className={styles.keyLabel}>{item.label}</dt>
              <dd className={styles.keyValue}>
                <CopyableValue value={item.value} />
              </dd>
            </div>
          ))}
        </dl>
      ) : null}
      {/* A sentence, not a row: three names in the label column pushed every value right. */}
      {named.length > 0 ? (
        <p className={styles.keyNote}>
          Their <span className={styles.keyNames}>{named.join(", ")}</span>{" "}
          {named.length === 1 ? "is" : "are"} in the staff notice email.
        </p>
      ) : null}
    </div>
  );
}

function MarkForm({
  threadId,
  initialNote,
  onDone,
}: {
  threadId: string;
  initialNote: string;
  onDone: () => void;
}) {
  const [note, setNote] = useState(initialNote);
  const mark = useReply3MarkLogsChecked();
  const inputId = `log-note-${threadId}`;
  return (
    <form
      className={styles.form}
      onSubmit={(event) => {
        event.preventDefault();
        mark.mutate({ threadId, note: note.trim() }, { onSuccess: onDone });
      }}
    >
      <label className={styles.formField} htmlFor={inputId}>
        <span className={styles.formLabel}>What did you find? (optional)</span>
        <input
          id={inputId}
          className={styles.input}
          type="text"
          maxLength={500}
          value={note}
          placeholder="e.g. bank timed out at 11:42, retried fine"
          onChange={(event) => setNote(event.target.value)}
          autoFocus
        />
      </label>
      <div className={styles.actions}>
        <Button type="submit" variant="primary" size="small" disabled={mark.isPending}>
          {mark.isPending ? "Saving…" : "Save as checked"}
        </Button>
        <Button variant="quiet" size="small" onClick={onDone} disabled={mark.isPending}>
          Cancel
        </Button>
        {mark.isError ? (
          <span className={shared.hint} role="alert">
            Could not save: {mark.error.message}
          </span>
        ) : null}
      </div>
    </form>
  );
}
