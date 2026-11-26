import { useState } from "react";
import { useSearchParams } from "react-router-dom";

import { REPLY3_API_BASE_URL } from "@/api/client";
import { useReply3Categories, useReply3CategoryThreads } from "@/api/queries";
import type { CategoryGroup, CategoryThread, PeriodKey } from "@/api/types";
import { Button } from "@/components/Button";
import { Card } from "@/components/Card";
import { PERIOD_PHRASE, PeriodSwitch } from "@/components/PeriodSwitch";
import { FamilyChip } from "@/components/StatusChip";
import { EmptyState, LoadingState } from "@/components/States";
import { Timestamp } from "@/components/Timestamp";
import type { Family } from "@/domain/stages";
import { ThreadSheet } from "@/features/ThreadSheet";

import styles from "./TopicsScreen.module.css";

const PERIODS: PeriodKey[] = ["today", "last_7_days", "month_to_date"];
const THREADS_PAGE_SIZE = 15;

/** What happened to a conversation, in the words a person acts on. */
const STATUS: Record<string, { label: string; family: Family }> = {
  // Onboarding approvals, read from Phase 1's own ledger (2026-10-12).
  creds_shared: { label: "Creds shared", family: "good" },
  creds_not_shared: { label: "Creds not shared", family: "bad" },
  answered: { label: "Answered", family: "good" },
  asked: { label: "Asked for more", family: "info" },
  waiting: { label: "Waiting on a person", family: "bad" },
  with_staff: { label: "Sent to staff", family: "warn" },
  open: { label: "No reply yet", family: "neutral" },
};

/** Why a conversation was counted where it was, for the hover hint. */
const BASIS: Record<string, string> = {
  url: "from the API URL in their mail",
  text: "from the API they named",
  ops: "an account request (whitelisting, keys, login…)",
  keyword: "from words in the subject or mail",
  approval: "an onboarding approval mail",
  none: "nothing in the mail matched a topic",
};

/**
 * What partners write in about, per period. The owner asked for one place showing
 * the kinds of issue partners raise (2026-10-07).
 *
 * Master and detail: the ranked groups on the left, the chosen group's topics and
 * conversations on the right. The period, group and topic live in the URL, so a
 * view can be linked. Counts come from the inbox, not from decisions, so account
 * mail -- which reply3 hands to staff without a decision row -- is counted too.
 */
export function TopicsScreen() {
  const [params, setParams] = useSearchParams();
  const periodParam = params.get("period") as PeriodKey | null;
  const period: PeriodKey = periodParam && PERIODS.includes(periodParam) ? periodParam : "today";
  const categories = useReply3Categories(period);
  const groups = categories.data?.groups ?? [];
  const chosen = groups.find((group) => group.key === params.get("group")) ?? groups[0];
  const topic = params.get("topic") ?? undefined;

  const update = (next: Record<string, string | undefined>) => {
    const merged = new URLSearchParams(params);
    for (const [key, value] of Object.entries(next)) {
      if (value) merged.set(key, value);
      else merged.delete(key);
    }
    setParams(merged, { replace: true });
  };

  if (categories.isError && !categories.data) {
    return (
      <Card edge="neutral">
        <EmptyState
          headline="The diagnosis service is not answering"
          detail={
            <>
              Nothing reached <code>{REPLY3_API_BASE_URL}</code>. Topics are counted by that
              service, so this screen has nothing to show until it answers.
            </>
          }
        />
      </Card>
    );
  }

  const total = categories.data?.total ?? 0;
  const top = groups[0]?.count ?? 0;

  return (
    <div className={styles.screen}>
      <div className={styles.head}>
        <h2 className={styles.title}>
          <span className={styles.titleCount}>{total}</span>{" "}
          {total === 1 ? "conversation" : "conversations"} {PERIOD_PHRASE[period]}
        </h2>
        <PeriodSwitch
          value={period}
          onChange={(next) => update({ period: next, group: undefined, topic: undefined })}
        />
      </div>

      {categories.isLoading && !categories.data ? (
        <LoadingState label="Counting topics" />
      ) : total === 0 ? (
        <Card>
          <EmptyState
            headline={`Nothing has come in ${PERIOD_PHRASE[period]}`}
            detail="Conversations are counted by the day their first message arrived (IST), from when inbox tracking was switched on."
            tone="quiet"
          />
        </Card>
      ) : (
        <div className={styles.layout}>
          <Card as="section" className={styles.ranking}>
            <h3 className={styles.sectionTitle}>By topic</h3>
            <ol className={styles.groups}>
              {groups.map((group) => (
                <li key={group.key}>
                  <button
                    type="button"
                    className={styles.groupRow}
                    aria-pressed={group.key === chosen?.key}
                    onClick={() => update({ group: group.key, topic: undefined })}
                  >
                    <span className={styles.groupName}>{group.label}</span>
                    <span className={styles.groupCount}>{group.count}</span>
                    <span className={styles.groupTrack} aria-hidden="true">
                      <span
                        className={styles.groupBar}
                        style={{ width: `${top ? Math.max((group.count / top) * 100, 4) : 0}%` }}
                      />
                    </span>
                    <span className={styles.groupStatus}>{statusLine(group)}</span>
                  </button>
                </li>
              ))}
            </ol>
          </Card>

          {chosen ? (
            <GroupDetail
              key={`${chosen.key}-${period}`}
              group={chosen}
              period={period}
              topic={topic}
              onTopic={(next) => update({ group: chosen.key, topic: next })}
            />
          ) : null}
        </div>
      )}
    </div>
  );
}

function statusLine(group: CategoryGroup): string {
  // Phase 1's approval mail: the credentials service acts on it, never the bot.
  if (group.key === "onboarding") {
    return group.creds_shared
      ? `${group.creds_shared} creds shared by the live-credentials service`
      : "Handled by the live-credentials service";
  }
  const parts: string[] = [];
  if (group.answered) parts.push(`${group.answered} answered`);
  if (group.waiting) parts.push(`${group.waiting} waiting`);
  if (group.with_staff) parts.push(`${group.with_staff} with staff`);
  if (group.asked) parts.push(`${group.asked} asked for more`);
  return parts.length ? parts.join(", ") : "No reply from the bot";
}

function GroupDetail({
  group,
  period,
  topic,
  onTopic,
}: {
  group: CategoryGroup;
  period: PeriodKey;
  topic: string | undefined;
  onTopic: (topic: string | undefined) => void;
}) {
  const [page, setPage] = useState(1);
  const [openThread, setOpenThread] = useState<string | null>(null);
  const threads = useReply3CategoryThreads({
    period,
    group: group.key,
    topic,
    page,
    page_size: THREADS_PAGE_SIZE,
  });
  const topTopic = group.topics[0]?.count ?? 0;

  return (
    <Card as="section" className={styles.detail}>
      <div className={styles.detailHead}>
        <h3 className={styles.detailTitle}>{group.label}</h3>
        <span className={styles.detailCount}>
          {group.count} {group.count === 1 ? "conversation" : "conversations"}
        </span>
      </div>

      <div className={styles.topics} role="group" aria-label="Topics">
        <button
          type="button"
          className={styles.topicChip}
          aria-pressed={!topic}
          onClick={() => {
            setPage(1);
            onTopic(undefined);
          }}
        >
          All
        </button>
        {group.topics.map((item) => (
          <button
            key={item.label}
            type="button"
            className={styles.topicChip}
            aria-pressed={topic === item.label}
            onClick={() => {
              setPage(1);
              onTopic(item.label);
            }}
            title={item.endpoint_slug ? `Documented API: ${item.endpoint_slug}` : undefined}
          >
            <span>{item.label}</span>
            <span className={styles.topicCount}>{item.count}</span>
            <span className={styles.topicTrack} aria-hidden="true">
              <span
                className={styles.topicBar}
                style={{ width: `${topTopic ? (item.count / topTopic) * 100 : 0}%` }}
              />
            </span>
          </button>
        ))}
      </div>

      <h4 className={styles.sectionTitle}>Conversations</h4>
      {threads.isLoading && !threads.data ? (
        <LoadingState label="Loading conversations" />
      ) : threads.data?.items.length ? (
        <>
          <ul className={styles.threads}>
            {threads.data.items.map((thread) => (
              <ThreadRow key={thread.thread_id} thread={thread} onOpen={setOpenThread} />
            ))}
          </ul>
          {threads.data.pages > 1 ? (
            <div className={styles.pager}>
              <Button variant="quiet" disabled={page <= 1} onClick={() => setPage(page - 1)}>
                Newer
              </Button>
              <span className={styles.pageInfo}>
                Page {page} of {threads.data.pages}
              </span>
              <Button
                variant="quiet"
                disabled={!threads.data.has_next}
                onClick={() => setPage(page + 1)}
              >
                Older
              </Button>
            </div>
          ) : null}
        </>
      ) : (
        <EmptyState headline="No conversations in this topic" tone="quiet" />
      )}

      <ThreadSheet threadId={openThread} onClose={() => setOpenThread(null)} />
    </Card>
  );
}

function ThreadRow({
  thread,
  onOpen,
}: {
  thread: CategoryThread;
  onOpen: (id: string) => void;
}) {
  const status =
    thread.group === "onboarding" && thread.status === "open"
      ? { label: "Phase 1", family: "info" as Family }
      : (STATUS[thread.status] ?? STATUS.open);
  return (
    <li>
      <button
        type="button"
        className={styles.threadRow}
        onClick={() => onOpen(thread.thread_id)}
        title={`Counted as ${thread.topic}: ${BASIS[thread.basis] ?? thread.basis}`}
      >
        <span className={styles.threadSubject}>{thread.subject || "(no subject stored)"}</span>
        <span className={styles.threadMeta}>
          <span>{thread.topic}</span>
          {thread.partner_email ? <span>{thread.partner_email}</span> : null}
        </span>
        <span className={styles.threadSide}>
          <FamilyChip family={status.family}>{status.label}</FamilyChip>
          <Timestamp value={thread.first_message_at} mode="relative" muted />
        </span>
      </button>
    </li>
  );
}
