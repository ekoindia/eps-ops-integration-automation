import { useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";

import { useReply3Health, useReply3Meta, useReply3Stats, useReply3Threads } from "@/api/queries";
import { REPLY3_API_BASE_URL } from "@/api/client";
import type { ThreadOut } from "@/api/types";
import { Button } from "@/components/Button";
import { Card } from "@/components/Card";
import { Kicker } from "@/components/Kicker";
import { FamilyChip } from "@/components/StatusChip";
import { EmptyState, ErrorState, LoadingState } from "@/components/States";
import { Timestamp } from "@/components/Timestamp";
import {
  familyForOutcome,
  filterableFamilies,
  labelForFamily,
  rankOutcomes,
  sentenceForOutcome,
} from "@/domain/outcomes";
import { ThreadSheet } from "@/features/ThreadSheet";

import styles from "@/features/replies.module.css";

const PAGE_SIZE = 25;

/**
 * Every decision, filterable, newest first.
 *
 * **Filter state lives in the URL**, like `/requests` and `/activity` and unlike the
 * screen this was split out of. That is what makes the reason ledger's codes linkable
 * and a filtered view pasteable into a message: the API has no saved views, so the URL
 * is the only way to hand somebody "the 29 environment-unknown refusals".
 *
 * The counts in the outcome dropdown come from `/stats.outcomes`, which is row grain —
 * the same grain as this table, and deliberately not the same question the report
 * answers.
 */
export function DecisionLogScreen() {
  const [params, setParams] = useSearchParams();
  const [openThread, setOpenThread] = useState<string | null>(null);

  const outcome = params.get("outcome") ?? "";
  const family = params.get("family") ?? "";
  const page = Number(params.get("page") ?? "1") || 1;

  const health = useReply3Health();
  const meta = useReply3Meta();
  const stats = useReply3Stats();

  const threads = useReply3Threads({
    outcome: outcome || undefined,
    family: family || undefined,
    page,
    page_size: PAGE_SIZE,
  });

  const ranked = useMemo(
    () => rankOutcomes(stats.data?.outcomes, meta.data?.outcomes),
    [stats.data?.outcomes, meta.data?.outcomes],
  );

  // `other` is never offered — see `filterableFamilies`. Server-side the family becomes
  // a code prefix, and `other` prefixes nothing, so it would return an unfiltered page
  // wearing a filtered page's total.
  const families = useMemo(() => filterableFamilies(meta.data?.outcomes), [meta.data?.outcomes]);

  /** Outcome and family are mutually exclusive on the server; setting one clears the other. */
  const apply = (next: { outcome?: string; family?: string; page?: number }) => {
    const updated = new URLSearchParams();
    const nextOutcome = next.outcome ?? (next.family !== undefined ? "" : outcome);
    const nextFamily = next.family ?? (next.outcome !== undefined ? "" : family);
    if (nextOutcome) updated.set("outcome", nextOutcome);
    if (nextFamily) updated.set("family", nextFamily);
    if (next.page && next.page > 1) updated.set("page", String(next.page));
    setParams(updated, { replace: false });
  };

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

  const filtered = Boolean(outcome || family);

  return (
    <div className={styles.screen}>
      <Card
        kicker="Decision log"
        title="One row per ticket and diagnosis, newest first"
        action={
          filtered ? (
            <Button variant="quiet" size="small" onClick={() => setParams(new URLSearchParams())}>
              Clear filter
            </Button>
          ) : null
        }
        footer={
          <span>
            Every decision, including the ones a later run superseded. The report counts
            the same rows and groups them by reason.
          </span>
        }
      >
        <div className={styles.filters}>
          <label className={styles.field}>
            <Kicker>Outcome</Kicker>
            <select
              className={styles.select}
              value={outcome}
              onChange={(event) => apply({ outcome: event.target.value, page: 1 })}
            >
              <option value="">Every outcome</option>
              {ranked.map((row) => (
                <option value={row.code} key={row.code}>
                  {row.code} ({row.count})
                </option>
              ))}
            </select>
          </label>

          <label className={styles.field}>
            <Kicker>Group</Kicker>
            <select
              className={styles.select}
              value={family}
              onChange={(event) => apply({ family: event.target.value, page: 1 })}
            >
              <option value="">Every group</option>
              {families.map((name) => (
                <option value={name} key={name}>
                  {labelForFamily(name)}
                </option>
              ))}
            </select>
          </label>
        </div>

        {threads.isLoading && !threads.data ? <LoadingState label="Loading decisions" /> : null}
        {threads.isError ? <ErrorState error={threads.error} /> : null}

        {threads.data && threads.data.items.length === 0 ? (
          <EmptyState
            headline={filtered ? "Nothing matches this filter" : "Nothing has been decided yet"}
            detail={
              filtered
                ? "Either this outcome has not been recorded on this box, or the filter excludes everything so far."
                : "That is not an error — it is what a fresh install looks like."
            }
            actions={
              filtered ? (
                <Button variant="secondary" onClick={() => setParams(new URLSearchParams())}>
                  Clear the filter
                </Button>
              ) : undefined
            }
          />
        ) : null}

        {threads.data && threads.data.items.length > 0 ? (
          <>
            <div className="scroll-x">
              <table className={`${styles.table} stacks`}>
                {/* Explicit proportions: left to itself the browser gives `detail`
                    three characters and the outcome chip half the row. */}
                <colgroup>
                  <col />
                  <col />
                  <col />
                  <col />
                  <col />
                </colgroup>
                <thead>
                  <tr>
                    <th scope="col">Decided</th>
                    <th scope="col">Thread</th>
                    <th scope="col">Outcome</th>
                    <th scope="col">Why</th>
                    <th scope="col">Detail</th>
                  </tr>
                </thead>
                <tbody>
                  {threads.data.items.map((row) => (
                    <DecisionRow
                      key={`${row.thread_id}-${row.diagnosis_id}`}
                      row={row}
                      onOpen={() => setOpenThread(row.thread_id)}
                    />
                  ))}
                </tbody>
              </table>
            </div>

            <div className={styles.pager}>
              <Button
                variant="quiet"
                size="small"
                onClick={() => apply({ page: Math.max(1, page - 1) })}
                disabled={page <= 1}
              >
                Previous
              </Button>
              {/* `pages` is 0 when nothing matched, never 1 — so this reads "page 1 of 0"
                  only in a state the empty state above has already taken over. */}
              <span className={styles.pagerText}>
                page {threads.data.page} of {threads.data.pages} ·{" "}
                {threads.data.total.toLocaleString()} row
                {threads.data.total === 1 ? "" : "s"}
              </span>
              <Button
                variant="quiet"
                size="small"
                onClick={() => apply({ page: page + 1 })}
                disabled={page >= threads.data.pages}
              >
                Next
              </Button>
            </div>
          </>
        ) : null}
      </Card>

      <ThreadSheet threadId={openThread} onClose={() => setOpenThread(null)} />
    </div>
  );
}

function DecisionRow({ row, onOpen }: { row: ThreadOut; onOpen: () => void }) {
  return (
    <tr>
      <td data-label="Decided" className={styles.idCell}>
        <Timestamp value={row.processed_at} mode="short" />
      </td>
      <td data-label="Thread" className={styles.idCell}>
        <button type="button" className={styles.rowButton} onClick={onOpen}>
          {row.thread_id}
        </button>
      </td>
      <td data-label="Outcome">
        <FamilyChip family={familyForOutcome(row.family)} title={row.outcome}>
          {labelForFamily(row.family)}
        </FamilyChip>
      </td>
      <td data-label="Why" className={styles.reasonCell}>
        <p className={styles.reasonSentence}>
          {sentenceForOutcome(row.outcome, row.meaning ?? undefined)}
        </p>
        <span className={styles.ledgerCode}>{row.outcome}</span>
      </td>
      {/* `detail` is written for an engineer and is scrubbed server-side. Render it
          verbatim; never parse it, and never map it to an icon set. Clamped here and
          shown in full in the thread sheet — some values run to several hundred
          characters and one of them would otherwise bury the next twenty rows. */}
      <td data-label="Detail" className={styles.detailCell}>
        <span className={styles.detailClamp}>{row.detail || "—"}</span>
      </td>
    </tr>
  );
}
