import { ArrowRight } from "lucide-react";
import { useState, type ReactNode } from "react";
import { Link } from "react-router-dom";

import {
  useActivity,
  useConfig,
  useHealth,
  useReply3Health,
  useReply3Categories,
  useReply3Stats,
  useReply3Threads,
  useStats,
} from "@/api/queries";
import { API_BASE_URL, REPLY3_API_BASE_URL } from "@/api/client";
import { Banner } from "@/components/Banner";
import { Card } from "@/components/Card";
import { ColumnChart, type Column } from "@/components/ColumnChart";
import { GateChip } from "@/components/GateChip";
import { PERIOD_PHRASE, PeriodSwitch } from "@/components/PeriodSwitch";
import { StackedBar } from "@/components/StackedBar";
import { FamilyChip, StatusChip } from "@/components/StatusChip";
import { EmptyState } from "@/components/States";
import { Timestamp } from "@/components/Timestamp";
import type { PeriodKey, StageCount } from "@/api/types";
import { GATE_LABELS } from "@/domain/gates";
import { assessLiveness } from "@/domain/liveness";
import { familyForOutcome, labelForFamily } from "@/domain/outcomes";
import type { Family } from "@/domain/stages";
import { formatIstClock, formatRelative } from "@/domain/time";
import { reachability, STATE_LABEL, type Reachability } from "@/shell/reachability";

import styles from "./OperationsScreen.module.css";

/**
 * The landing screen, read top to bottom as three questions:
 *
 * 1. **Does anything need me?** One sentence naming both queues.
 * 2. **What came in, and what did we do with it?** The inbox for a chosen window.
 * 3. **Is each pipeline healthy?** One panel per service, side by side.
 *
 * The rule that keeps it honest is unchanged from the two-column board it replaced:
 * **no expression on this screen adds a number from one service to a number from the
 * other.** The headline names two queues in one sentence and never totals them — a
 * parked CSP code and a withheld partner reply are answered by different people. The
 * mail section's total is reply3's own: it reads the whole inbox and sorts each
 * conversation once, so its three parts add up by construction. The panels each read
 * only their own service's hooks.
 */
export function OperationsScreen() {
  const health = useHealth();
  const reply3Health = useReply3Health();

  const provisionState = reachability(health.isError, health.isLoading, health.data?.status);
  const replyState = reachability(
    reply3Health.isError,
    reply3Health.isLoading,
    reply3Health.data?.status,
  );

  const provisionDown = health.isError && !health.data;
  const replyDown = reply3Health.isError && !reply3Health.data;

  return (
    <div className={styles.screen}>
      {provisionDown && replyDown ? (
        <Banner
          family="bad"
          headline="Neither backend is answering"
          detail={
            <>
              Two services on two ports failing at once is usually the browser, not the
              boxes. Check that this address is in <code>API_CORS_ORIGINS</code> on both,
              and that you are signed in.
            </>
          }
        />
      ) : null}

      <NeedsYou provisionDown={provisionDown} replyDown={replyDown} />

      <EmailsReceived />

      <MailByPeriod />

      <div className={styles.columns}>
        <section className={styles.column} aria-labelledby="ops-provisioning">
          <div className={styles.columnHead}>
            <h3 className={styles.columnName} id="ops-provisioning">
              Phase 1 · Live credentials shared
            </h3>
            <ServiceState
              state={provisionState}
              url={API_BASE_URL}
              version={health.data?.version}
            />
          </div>
          {provisionDown ? (
            <ServiceDown
              name="The provisioning service is not answering"
              envVar="VITE_API_BASE_URL"
              other="Replies"
            />
          ) : (
            <ProvisioningPanel />
          )}
        </section>

        <section className={styles.column} aria-labelledby="ops-replies">
          <div className={styles.columnHead}>
            <h3 className={styles.columnName} id="ops-replies">
              Phase 2 · Replies
            </h3>
            <ServiceState
              state={replyState}
              url={REPLY3_API_BASE_URL}
              version={reply3Health.data?.version}
            />
          </div>
          {replyDown ? (
            <ServiceDown
              name="The diagnosis service is not answering"
              envVar="VITE_REPLY3_API_BASE_URL"
              other="Provisioning"
            />
          ) : (
            <RepliesPanel />
          )}
        </section>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ the headline */

/**
 * The one loud thing on the board: who is waiting, as a sentence.
 *
 * Two counts in one line, each a link to its own queue, and deliberately no total.
 * When both are zero the sentence says so plainly rather than showing two zeros. A
 * third link appears only while a thread needs our logs read; it overlaps the ticket
 * count, so it is never summed with it.
 */
function NeedsYou({ provisionDown, replyDown }: { provisionDown: boolean; replyDown: boolean }) {
  const stats = useStats(!provisionDown);
  const replies = useReply3Stats(!replyDown);

  const creds = stats.data?.needs_attention;
  const tickets = replies.data?.needs_a_human_threads;
  // Overlaps `tickets` -- most of these threads are also waiting on a reply -- so it
  // gets its own link and is never added to it.
  const logChecks = replies.data?.log_checks_open ?? 0;
  const loading = (!provisionDown && creds === undefined) || (!replyDown && tickets === undefined);
  const clear = !loading && (creds ?? 0) === 0 && (tickets ?? 0) === 0 && logChecks === 0;

  return (
    <section className={styles.hero} aria-labelledby="ops-needs-you">
      <h2 className={styles.heroTitle} id="ops-needs-you">
        {loading
          ? "Checking both queues…"
          : clear
            ? "Nothing needs a person right now."
            : "Waiting on a person"}
      </h2>

      {loading || clear ? null : (
        <div className={styles.heroQueues}>
          <QueueLink
            to="/queue?tab=credentials"
            count={provisionDown ? null : (creds ?? 0)}
            noun={["credential request", "credential requests"]}
            detail={
              provisionDown
                ? "The provisioning service is not answering."
                : (creds ?? 0) === 0
                  ? "Nothing parked or unreadable."
                  : `${stats.data?.parked ?? 0} parked, ${stats.data?.quarantined ?? 0} ambiguous, ${stats.data?.intake_unresolved ?? 0} unreadable approval mails`
            }
          />
          <QueueLink
            to="/queue?tab=replies"
            count={replyDown ? null : (tickets ?? 0)}
            noun={["partner ticket", "partner tickets"]}
            detail={
              replyDown
                ? "The diagnosis service is not answering."
                : (tickets ?? 0) === 0
                  ? "Every partner has an answer or a question back."
                  : `${replies.data?.waiting_on_a_human ?? 0} threads got no reply, ${replies.data?.send_backlog ?? 0} sends are stuck`
            }
          />
          {!replyDown && logChecks > 0 ? (
            <QueueLink
              to="/replies/logs"
              count={logChecks}
              noun={["thread needs a log check", "threads need a log check"]}
              detail="The fault may be on our side. Read our server logs before anyone replies."
            />
          ) : null}
        </div>
      )}
    </section>
  );
}

function QueueLink({
  to,
  count,
  noun,
  detail,
}: {
  to: string;
  count: number | null;
  noun: [string, string];
  detail: string;
}) {
  const quiet = count === null || count === 0;
  return (
    <Link to={to} className={quiet ? `${styles.queue} ${styles.queueQuiet}` : styles.queue}>
      <span className={styles.queueCount}>{count ?? "—"}</span>
      <span className={styles.queueText}>
        <span className={styles.queueNoun}>
          {count === 1 ? noun[0] : noun[1]}
          <ArrowRight size={16} strokeWidth={1.8} aria-hidden="true" />
        </span>
        <span className={styles.queueDetail}>{detail}</span>
      </span>
    </Link>
  );
}

/* --------------------------------------------------------------- emails received */

/**
 * Every email that arrived, follow-ups included. Today is the headline; the week
 * and the month sit beside it for scale. A different unit from the section below
 * (conversations), so the two are labelled apart and never compared.
 */
function EmailsReceived() {
  const replies = useReply3Stats();
  const periods = replies.data?.periods;
  const count = (key: PeriodKey) => periods?.[key]?.messages_received ?? 0;
  const conversations = periods?.today?.emails_received ?? 0;

  return (
    <section className={styles.emails} aria-labelledby="ops-emails">
      <h2 className={styles.emailsTitle} id="ops-emails">
        Emails received
      </h2>
      <dl className={styles.emailsFigures}>
        <div className={styles.emailsToday}>
          <dt>Today</dt>
          <dd className={styles.emailsCount}>{count("today")}</dd>
          <dd className={styles.emailsNote}>
            in {conversations} {conversations === 1 ? "conversation" : "conversations"}
          </dd>
        </div>
        <div className={styles.emailsOther}>
          <dt>Last 7 days</dt>
          <dd className={styles.emailsCountSmall}>{count("last_7_days")}</dd>
        </div>
        <div className={styles.emailsOther}>
          <dt>Month to date</dt>
          <dd className={styles.emailsCountSmall}>{count("month_to_date")}</dd>
        </div>
      </dl>
    </section>
  );
}

/* ---------------------------------------------------------------- mail by period */

/**
 * How much mail came in, and what each phase did with it, for one window at a time.
 *
 * The inbox split comes from reply3 alone (it reads the whole inbox), so "came in" and
 * its three parts are one service's numbers. What Phase 1 did comes from Phase 1.
 */
function MailByPeriod() {
  const [period, setPeriod] = useState<PeriodKey>("today");
  const provisioning = useStats();
  const replies = useReply3Stats();
  const inbox = replies.data?.periods?.[period];
  const creds = provisioning.data?.periods?.[period];
  // The split comes from the topic categories when the backend serves them, so
  // this card and the topic list under it can never disagree. The older split
  // counted only threads the bot decided on as partner tickets, which put every
  // account request (whitelisting, keys) under "Other mail".
  const categories = useReply3Categories(period).data;
  const groupCount = (key: string) =>
    categories?.groups.find((group) => group.key === key)?.count ?? 0;
  const split = categories
    ? {
        received: categories.total,
        creds: groupCount("onboarding"),
        other: groupCount("other"),
        partner: categories.total - groupCount("onboarding") - groupCount("other"),
      }
    : {
        received: inbox?.emails_received ?? 0,
        creds: inbox?.creds_share ?? 0,
        other: inbox?.other ?? 0,
        partner: inbox?.partner_tickets ?? 0,
      };

  const received = split.received;
  const parts = [
    {
      key: "creds",
      label: "Credentials share",
      count: split.creds,
      outcome: `${creds?.credentials_shared ?? 0} live credentials shared`,
      swatch: styles.swatchCreds,
    },
    {
      key: "partner",
      label: "Partner tickets",
      count: split.partner,
      outcome: `${inbox?.replies_sent ?? 0} replies sent, ${inbox?.asks_sent ?? 0} asked for more`,
      swatch: styles.swatchPartner,
    },
    {
      key: "other",
      label: "Other mail",
      count: split.other,
      outcome: "Newsletters and mail that matched no topic",
      swatch: styles.swatchOther,
    },
  ];

  return (
    <Card as="section" className={styles.mail}>
      <div className={styles.mailHead}>
        <h2 className={styles.mailTitle}>
          <span className={styles.mailCount}>{received}</span>{" "}
          {received === 1 ? "conversation" : "conversations"} arrived {PERIOD_PHRASE[period]}
        </h2>
        <PeriodSwitch value={period} onChange={setPeriod} />
      </div>

      {received > 0 ? (
        <div
          className={styles.mailBar}
          role="img"
          aria-label={`${received} conversations: ${parts.map((part) => `${part.count} ${part.label.toLowerCase()}`).join(", ")}`}
        >
          {parts
            .filter((part) => part.count > 0)
            .map((part) => (
              <span
                key={part.key}
                className={`${styles.mailSeg} ${part.swatch}`}
                style={{ flexGrow: part.count }}
              />
            ))}
        </div>
      ) : (
        <div className={styles.mailBarEmpty} aria-hidden="true" />
      )}

      <dl className={styles.mailParts}>
        {parts.map((part) => (
          <div key={part.key} className={styles.mailPart}>
            <dt className={styles.mailPartLabel}>
              <span className={`${styles.swatch} ${part.swatch}`} aria-hidden="true" />
              {part.label}
            </dt>
            <dd className={styles.mailPartCount}>{part.count}</dd>
            <dd className={styles.mailPartOutcome}>{part.outcome}</dd>
          </div>
        ))}
      </dl>

      <TopTopics period={period} />

      <p className={styles.footnote}>
        One conversation counts once, on the day its first message arrived (IST). Counting
        starts from when inbox tracking was switched on.
      </p>
    </Card>
  );
}

/** The five biggest topics for the chosen window, from reply3's own sorting. */
function TopTopics({ period }: { period: PeriodKey }) {
  const categories = useReply3Categories(period);
  const groups = (categories.data?.groups ?? []).slice(0, 5);
  if (!groups.length) return null;
  const top = groups[0].count;
  return (
    <div className={styles.topics}>
      <div className={styles.partHead}>
        <h3 className={styles.partTitle}>What partners wrote about</h3>
        <Link to={`/replies/topics?period=${period}`}>All topics</Link>
      </div>
      <ol className={styles.topicList}>
        {groups.map((group) => (
          <li key={group.key}>
            <Link
              to={`/replies/topics?period=${period}&group=${group.key}`}
              className={styles.topicRow}
            >
              <span className={styles.topicName}>{group.label}</span>
              <span className={styles.topicTrack} aria-hidden="true">
                <span
                  className={styles.topicBar}
                  style={{ width: `${top ? Math.max((group.count / top) * 100, 4) : 0}%` }}
                />
              </span>
              <span className={styles.topicCount}>{group.count}</span>
            </Link>
          </li>
        ))}
      </ol>
    </div>
  );
}

/* --------------------------------------------------------------------- shared */

/** The dot and the state word. Same verdict the header shows, same module. */
function ServiceState({
  state,
  url,
  version,
}: {
  state: Reachability;
  url: string;
  version?: string;
}) {
  return (
    <span
      className={styles.columnState}
      title={version ? `${url}, version ${version}` : url}
    >
      <span className={`${styles.dot} ${DOT_CLASS[state]}`} />
      <span>{STATE_LABEL[state]}</span>
    </span>
  );
}

const DOT_CLASS: Record<Reachability, string> = {
  up: styles.dotGood,
  degraded: styles.dotWarn,
  down: styles.dotBad,
  checking: styles.dotNeutral,
};

/**
 * One column's worth of "this service is missing", naming the two settings that
 * actually cause it and saying plainly that the other column is unaffected.
 */
function ServiceDown({
  name,
  envVar,
  other,
}: {
  name: string;
  envVar: string;
  other: string;
}) {
  return (
    <Card edge="neutral">
      <EmptyState
        headline={name}
        detail={
          <>
            Nothing answered on <code>{envVar}</code>. Either the service is not running
            on this box, or this address is not in its <code>API_CORS_ORIGINS</code>. The{" "}
            {other} column is a different service on a different port and is unaffected.
          </>
        }
      />
    </Card>
  );
}

/** A titled part of a panel, divided from the next by a hairline rather than a box. */
function Part({
  title,
  action,
  children,
}: {
  title: string;
  action?: ReactNode;
  children: ReactNode;
}) {
  return (
    <div className={styles.part}>
      <div className={styles.partHead}>
        <h4 className={styles.partTitle}>{title}</h4>
        {action}
      </div>
      {children}
    </div>
  );
}

/* --------------------------------------------------------------- provisioning */

/**
 * The seven buckets the stage chart groups into.
 *
 * Deliberately a fixed table rather than `/meta` + `familyForStage`. Everywhere the
 * stage LIST is enumerated — chips, filters, the distribution on `/provisioning` —
 * it still comes from the server, so a stage added next month appears. This is a
 * summary, and a summary is an editorial choice about which distinctions are worth a
 * column on a half-width card: the eight progress stages are one bar here because
 * "somewhere in the middle of the pipeline" is the useful fact, and the four states
 * off the happy path get a bar each because each is answered by a different person.
 * Keeping it local also means the board renders before `/meta` has been asked for.
 *
 * Families match `stages.ts`, including its one override: FAILED is warn, not bad,
 * because the next run resumes it by itself. BLOCKED is warn for the same kind of
 * reason — on the rack it is where every partner needing a new account waits, and a
 * board that is red most weeks stops being read.
 */
const STAGE_BUCKETS: {
  key: string;
  short: string;
  label: string;
  family: Family;
  hatched?: boolean;
  stages: string[];
}[] = [
  { key: "new", short: "New", label: "Queued", family: "neutral", stages: ["NEW"] },
  {
    key: "working",
    short: "Work",
    label: "Working",
    family: "info",
    stages: [
      "PARSED",
      "DB_RESOLVED",
      "ACCOUNT_CREATED",
      "ACCOUNT_REUSED",
      "APP_ACCEPTED",
      "WHITELISTED",
      "KEY_HARVESTED",
      "CREDS_SENT",
    ],
  },
  { key: "done", short: "Done", label: "Verified", family: "good", stages: ["COMPLETED"] },
  {
    key: "gate",
    short: "Gate",
    label: "Waiting on a gate",
    family: "warn",
    hatched: true,
    stages: ["BLOCKED"],
  },
  {
    key: "retry",
    short: "Retry",
    label: "Will retry",
    family: "warn",
    hatched: true,
    stages: ["FAILED"],
  },
  {
    key: "parked",
    short: "You",
    label: "Needs you",
    family: "bad",
    hatched: true,
    stages: ["PARKED"],
  },
  {
    key: "amb",
    short: "Amb",
    label: "Ambiguous",
    family: "bad",
    hatched: true,
    stages: ["QUARANTINED"],
  },
  {
    key: "ignored",
    short: "Not",
    label: "Not an approval",
    family: "neutral",
    hatched: true,
    stages: ["IGNORED"],
  },
];

function bucketStages(byStage: StageCount[] | undefined): Column[] {
  // Keyed by string, not Stage: a stage the server adds next month should count
  // towards nothing here rather than fail to compile.
  const counts = new Map<string, number>((byStage ?? []).map((row) => [row.stage, row.count]));
  return STAGE_BUCKETS.map((bucket) => ({
    key: bucket.key,
    short: bucket.short,
    label: bucket.label,
    family: bucket.family,
    hatched: bucket.hatched,
    value: bucket.stages.reduce((sum, stage) => sum + (counts.get(stage) ?? 0), 0),
  }));
}

function ProvisioningPanel() {
  const stats = useStats();
  const config = useConfig();
  const activity = useActivity({ page_size: 5 }, true);

  const data = stats.data;
  // The cron's own heartbeat, not the last stage change: a run that finds no work moves
  // nothing, and read off transitions the card said "17:30, 1 hour ago" through six of
  // them. See `liveness.ts`.
  const lastRunAt = data?.last_run_at ?? null;
  const liveness = assessLiveness(lastRunAt, undefined, data?.last_run_ok);
  const gates = config.data?.gates;
  const columns = bucketStages(data?.by_stage);

  return (
    <Card className={styles.panel}>
      <Part title="Last run">
        <p className={styles.lead}>
          <span className={styles.leadValue}>{lastRunAt ? formatIstClock(lastRunAt) : "never"}</span>
          {lastRunAt ? <span className={styles.leadAside}>{formatRelative(lastRunAt)}</span> : null}
        </p>
        <p className={styles.sentence}>
          {/[.!?]$/.test(liveness.sentence) ? liveness.sentence : `${liveness.sentence}.`}{" "}
          {data?.last_activity_at
            ? `Last stage change ${formatIstClock(data.last_activity_at)}.`
            : "Nothing has moved yet."}
        </p>
      </Part>

      <Part
        title="Credentials shared"
        action={<Link to="/requests">Every request</Link>}
      >
        <p className={styles.lead}>
          <span className={styles.leadValue}>{data?.completed_total ?? 0}</span>
          <span className={styles.leadAside}>partners have live credentials</span>
        </p>
        <p className={styles.sentence}>
          {data?.completed_last_7d ?? 0} in the last 7 days, {data?.completed_last_30d ?? 0}{" "}
          in 30 days. A quiet week is normal.
        </p>
      </Part>

      <Part title={`Where all ${data?.total_requests ?? 0} requests stand`}>
        <ColumnChart ariaLabel="Requests by where they have got to" columns={columns} />
        {/* The chart is role="img" with a summary label; this list is the accessible
            enumeration, and the only place the counts are readable. */}
        <ul className={styles.legend}>
          {columns.map((column) => (
            <li key={column.key} className={styles.legendRow}>
              <span className={styles.legendCount}>{column.value}</span>
              <span className={styles.legendLabel}>{column.label}</span>
            </li>
          ))}
        </ul>
      </Part>

      <Part title="Latest changes" action={<Link to="/activity">All activity</Link>}>
        {activity.data?.items.length ? (
          <ul className={styles.feed}>
            {activity.data.items.slice(0, 5).map((entry) => (
              <li className={styles.feedRow} key={`${entry.csp_code}-${entry.at}`}>
                <Link to={`/requests/${entry.csp_code}`} className={styles.feedCode}>
                  {entry.csp_code}
                </Link>
                <StatusChip stage={entry.to_stage} />
                <span className={styles.feedWhen}>
                  <Timestamp value={entry.at} mode="relative" muted />
                </span>
              </li>
            ))}
          </ul>
        ) : (
          <EmptyState headline="Nothing has moved yet" tone="quiet" />
        )}
      </Part>

      <Part title="What this box may do">
        <div className={styles.gateStrip}>
          {gates
            ? GATE_LABELS.map((gate) => (
                <GateChip key={gate.key} label={gate.label} on={gates[gate.key]} hint={gate.hint} />
              ))
            : null}
        </div>
      </Part>
    </Card>
  );
}

/* -------------------------------------------------------------------- replies */

function RepliesPanel() {
  const stats = useReply3Stats();
  const health = useReply3Health();
  const threads = useReply3Threads({ page: 1, page_size: 5 }, true);

  const data = stats.data;
  const answered = data?.threads_answered ?? 0;
  const asked = data?.threads_asked ?? 0;
  const notAnswered = data?.threads_not_answered ?? 0;
  // A person answered the partner in Gmail, or it was never an API ticket. Counted
  // against the service these made the share read 57% on a box that had answered 29 of
  // the 39 threads it owed a reply -- so they come out of the denominator, and are
  // named under the bar rather than silently dropped.
  const closed = data?.threads_closed ?? 0;
  const owed = (data?.threads_seen ?? 0) - closed;
  const rows = data?.threads_processed ?? 0;
  // Threads answered is coverage; this is volume. 13 partners answered with 18 replies
  // is a fact about follow-ups that neither number tells on its own.
  const repliesSent = data?.sent ?? 0;
  const share = owed > 0 ? Math.round((answered / owed) * 100) : 0;

  return (
    <Card className={styles.panel}>
      <Part title="Last decision">
        <p className={styles.lead}>
          <span className={styles.leadValue}>
            {data?.last_processed_at ? formatRelative(data.last_processed_at) : "never"}
          </span>
          <span className={styles.leadAside}>
            <Timestamp value={data?.last_processed_at ?? null} mode="absolute" muted />
          </span>
        </p>
        {/* No staleness judgement here, unlike the provisioning panel. That service's
            cron is known (every 15 min, 09:00-19:00 IST) and `liveness.ts` encodes it;
            this one's schedule is not served by its API, and inventing a threshold
            would mean warning on a healthy box. */}
        <p className={styles.sentence}>
          Runs are scheduled outside this dashboard, so quiet is not read as broken here.
        </p>
      </Part>

      {/* Per thread, like the report — the two screens must not disagree about how
          many partners this box has answered. */}
      <Part title={`${share}% answered`} action={<Link to="/replies">Full report</Link>}>
        <p className={styles.lead}>
          <span className={styles.leadValue}>{answered}</span>
          <span className={styles.leadAside}>{`Of ${owed} thread${owed === 1 ? "" : "s"} owed a reply`}</span>
        </p>
        <StackedBar
          ariaLabel={`${share}% of ${owed} threads owed a reply answered`}
          segments={[
            { key: "answered", family: "good", value: answered, label: "Answered" },
            { key: "asked", family: "info", value: asked, label: "Asked for more" },
            { key: "not", family: "warn", value: notAnswered, label: "Not answered" },
          ]}
        />
        <ul className={styles.legend}>
          <li className={styles.legendRow}>
            <span className={styles.legendCount}>{answered}</span>
            <span className={styles.legendLabel}>Answered</span>
          </li>
          <li className={styles.legendRow}>
            <span className={styles.legendCount}>{asked}</span>
            <span className={styles.legendLabel}>Asked for more</span>
          </li>
          <li className={styles.legendRow}>
            <span className={styles.legendCount}>{notAnswered}</span>
            <span className={styles.legendLabel}>Not answered</span>
          </li>
          {closed > 0 ? (
            <li className={styles.legendRow}>
              <span className={styles.legendCount}>{closed}</span>
              <span className={styles.legendLabel}>Closed, no reply owed</span>
            </li>
          ) : null}
        </ul>
        <p className={styles.sentence}>
          {`${repliesSent} repl${repliesSent === 1 ? "y" : "ies"} sent`} in all. The report
          breaks the {rows} decisions behind these threads down by reason.
        </p>
      </Part>

      <Part title="Latest decisions" action={<Link to="/replies/log">Decision log</Link>}>
        {threads.data?.items.length ? (
          <ul className={styles.feed}>
            {threads.data.items.slice(0, 5).map((row) => (
              <li className={styles.feedRow} key={`${row.thread_id}-${row.diagnosis_id}`}>
                <FamilyChip family={familyForOutcome(row.family)}>
                  {labelForFamily(row.family)}
                </FamilyChip>
                <span className={styles.feedText} title={row.outcome}>
                  {row.subject || row.meaning}
                </span>
                <span className={styles.feedWhen}>
                  <Timestamp value={row.processed_at} mode="relative" muted />
                </span>
              </li>
            ))}
          </ul>
        ) : (
          <EmptyState headline="No ticket has been diagnosed yet" tone="quiet" />
        )}
      </Part>

      <Part title="What this box may do">
        <div className={styles.gateStrip}>
          <GateChip
            label="Send replies"
            on={Boolean(health.data?.send_armed)}
            hint="Armed means an authorised reply is delivered to the partner unattended."
          />
          <GateChip
            label="Run from here"
            on={Boolean(health.data?.run_trigger_enabled)}
            hint="Whether this dashboard may start a run. It can never arm sending."
          />
        </div>
      </Part>
    </Card>
  );
}
