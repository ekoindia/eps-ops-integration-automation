import { Link } from "react-router-dom";

import { useActivity, useConfig, useHealth, useStats } from "@/api/queries";
import type { StageCount } from "@/api/types";
import { Banner } from "@/components/Banner";
import { Card } from "@/components/Card";
import { Figure } from "@/components/Figure";
import { GateChip } from "@/components/GateChip";
import { HelpTip } from "@/components/HelpTip";
import { StackedBar } from "@/components/StackedBar";
import { StatusChip } from "@/components/StatusChip";
import { EmptyState, ErrorState, LoadingState } from "@/components/States";
import { Timestamp } from "@/components/Timestamp";
import { GATE_LABELS } from "@/domain/gates";
import { assessLiveness } from "@/domain/liveness";
import { viewForStage } from "@/domain/stages";
import { formatRelative } from "@/domain/time";
import { useStageIndex } from "@/domain/useStageIndex";
import { RunControls } from "@/features/RunControls";

import styles from "./ProvisioningScreen.module.css";

/**
 * Phase 1's board. Answers two questions: is it working, and is anything waiting on me?
 *
 * It was the landing screen (`/`) until 2026-09-18. `/` is now the operations board,
 * which covers both pipelines; this one is the provisioning half in full.
 *
 * The system is quiet by design — a good day has nothing happening — so the value of
 * this screen is entirely in making "quiet and healthy" look different from "quiet
 * and broken". That is the liveness tile.
 */
export function ProvisioningScreen() {
  const health = useHealth();
  const stats = useStats();
  const config = useConfig();
  const activity = useActivity({ page_size: 10 });

  // Not memoised: the verdict depends on the current time as much as on the last
  // run, and a memo keyed on the run alone kept a dead cron looking fresh for as
  // long as the screen stayed open. The stats poll re-renders often enough.
  const liveness = assessLiveness(stats.data?.last_run_at, undefined, stats.data?.last_run_ok);

  if (stats.isLoading && !stats.data) {
    return (
      <div className={styles.board}>
        <LoadingState label="Loading the status board" />
      </div>
    );
  }

  if (stats.isError && !stats.data) {
    return <ErrorState error={stats.error} />;
  }

  const data = stats.data;
  const gates = data?.gates;

  return (
    <div className={styles.board}>
      {/* The most severe condition in the app: every step starts with reading mail. */}
      {health.data && !health.data.gmail_token_present ? (
        <Banner
          family="bad"
          headline="Gmail token missing — nothing can run"
          detail="Every step of the pipeline starts by reading mail. Until the token is restored, no approval will be seen, parsed or answered."
        />
      ) : null}

      {config.data?.dry_run ? (
        <Banner
          family="info"
          headline="Dry run — resolving everything, creating nothing"
          detail="What you are watching is not what production would do."
        />
      ) : null}

      {config.data?.credential_recipient_override_set ? (
        <Banner
          family="warn"
          headline="Credential mail is being redirected to a test address"
          detail="The partner is not receiving these credentials. The reply-all still goes to the onboarding thread and its real Cc list."
        />
      ) : null}

      {data && data.total_requests === 0 ? (
        <EmptyState
          headline="Nothing provisioned yet"
          detail="This box has never taken an approval through the pipeline. That is not an error — it is what a fresh install looks like."
        />
      ) : null}

      <div className="grid">
        <NeedsAttentionTile
          needsAttention={data?.needs_attention ?? 0}
          parked={data?.parked ?? 0}
          quarantined={data?.quarantined ?? 0}
          intakeUnresolved={data?.intake_unresolved ?? 0}
        />

        <LivenessTile
          lastRunAt={data?.last_run_at ?? null}
          lastActivityAt={data?.last_activity_at ?? null}
          sentence={liveness.sentence}
          warn={liveness.family === "warn"}
        />

        <Card
          kicker="Gates"
          title={
            <span className={styles.titleRow}>
              What this box may do
              <HelpTip label="What is a gate?">
                A gate is an on/off switch for one thing this box could otherwise do
                by itself — create an account, take one live, or send an email. Off
                means it will pause and wait for a person instead of acting.
              </HelpTip>
            </span>
          }
        >
          <div className={styles.gateStrip}>
            {gates
              ? GATE_LABELS.map((gate) => (
                  <GateChip
                    key={gate.key}
                    label={gate.label}
                    on={gates[gate.key]}
                    hint={gate.hint}
                  />
                ))
              : null}
          </div>
          <p className="label">
            {gates?.allow_email_send
              ? "This box can mail a partner"
              : "This box cannot mail a partner"}
          </p>
        </Card>

        <Card kicker="Completed" title="Provisioned">
          <div className={styles.figures}>
            <Figure label="Last 24h" value={data?.completed_last_24h ?? 0} />
            <Figure label="Last 7d" value={data?.completed_last_7d ?? 0} />
            <Figure label="Last 30d" value={data?.completed_last_30d ?? 0} />
          </div>
          <p className="label">
            {data?.completed_total ?? 0} in total · a quiet week is normal
          </p>
        </Card>
      </div>

      <div className={styles.bottomRow}>
        <div className="stack">
          <StageDistribution byStage={data?.by_stage ?? []} />
          <RecentActivity
            entries={activity.data?.items ?? []}
            loading={activity.isLoading && !activity.data}
            error={activity.isError ? activity.error : null}
          />
        </div>

        <RunControls config={config.data} />
      </div>
    </div>
  );
}

/**
 * `needs_attention` comes from the API and deliberately EXCLUDES `BLOCKED`: it is
 * parked + quarantined + unresolved intake. Do not recompute it, and do not add
 * blocked to it — on production every partner needing a new account lands in BLOCKED,
 * and a board that is red most weeks stops being read within a fortnight.
 */
function NeedsAttentionTile({
  needsAttention,
  parked,
  quarantined,
  intakeUnresolved,
}: {
  needsAttention: number;
  parked: number;
  quarantined: number;
  intakeUnresolved: number;
}) {
  const clear = needsAttention === 0;
  return (
    <Link
      to="/queue?tab=credentials"
      className={styles.attentionLink}
      aria-label="Needs attention — partners stuck and waiting on a person. See the queue."
    >
      <Card kicker="Needs attention" edge={clear ? "neutral" : "bad"}>
        <Figure
          size="display"
          value={needsAttention}
          muted={clear}
          breakdown={
            clear ? (
              <span>Nothing needs you</span>
            ) : (
              <>
                <span>{parked} parked</span>
                <span>{quarantined} quarantined</span>
                <span>{intakeUnresolved} unresolved intake</span>
              </>
            )
          }
        />
      </Card>
    </Link>
  );
}

/**
 * The most valuable tile on the board.
 *
 * Stale during working hours means the hourly cron probably is not firing. Stale
 * outside them is exactly what a healthy box looks like, so it stays neutral —
 * warning there would train people to ignore the warning.
 */
function LivenessTile({
  lastRunAt,
  lastActivityAt,
  sentence,
  warn,
}: {
  lastRunAt: string | null;
  lastActivityAt: string | null;
  sentence: string;
  warn: boolean;
}) {
  return (
    <Card
      kicker={
        <span className={styles.kickerRow}>
          Last run
          <HelpTip label="Why does this matter?">
            The last time the automatic run finished, whether or not it found any
            work. It runs every 15 minutes during the working day, so if this has
            not moved in an hour it has probably stopped — that is worth telling
            someone about.
          </HelpTip>
        </span>
      }
      edge={warn ? "warn" : "neutral"}
    >
      <div className={styles.liveness}>
        <span className={styles.livenessValue} title={lastRunAt ?? undefined}>
          {lastRunAt ? formatRelative(lastRunAt) : "never"}
        </span>
        <p className={`${styles.livenessSentence} ${warn ? styles.livenessWarn : ""}`}>
          {sentence}
        </p>
        <Timestamp value={lastRunAt} mode="absolute" muted />
        <p className={styles.livenessSentence}>
          {lastActivityAt
            ? `Last stage change ${formatRelative(lastActivityAt)}`
            : "No request has moved yet"}
        </p>
      </div>
    </Card>
  );
}

/** All fifteen stages, zeroes included, so the chart keeps its shape. Not a pie. */
function StageDistribution({ byStage }: { byStage: StageCount[] }) {
  const stageIndex = useStageIndex();
  const total = byStage.reduce((sum, entry) => sum + entry.count, 0);

  return (
    <Card
      kicker={
        <span className={styles.kickerRow}>
          Stage distribution
          <HelpTip label="What is a stage?">
            Where each partner currently sits in the sign-up process — from a fresh
            approval mail through to fully set up. Hover any stage name below for
            what it means in plain terms.
          </HelpTip>
        </span>
      }
      title={`${total} request${total === 1 ? "" : "s"}`}
    >
      <StackedBar
        ariaLabel="Requests by stage"
        segments={byStage.map((entry) => {
          const view = viewForStage(entry.stage, stageIndex);
          return {
            key: entry.stage,
            family: view.family,
            value: entry.count,
            label: view.label,
          };
        })}
      />

      <div className={styles.stageGrid}>
        {byStage.map((entry) => {
          const view = viewForStage(entry.stage, stageIndex);
          return (
            <div className={styles.stageRow} key={entry.stage}>
              <span
                className={styles.stageName}
                title={view.hint ? `${entry.stage} — ${view.hint}` : entry.stage}
              >
                {view.label}
              </span>
              <span
                className={`${styles.stageCount} ${entry.count === 0 ? styles.stageCountZero : ""}`}
              >
                {entry.count}
              </span>
            </div>
          );
        })}
      </div>
    </Card>
  );
}

function RecentActivity({
  entries,
  loading,
  error,
}: {
  entries: { csp_code: string; from_stage: string | null; to_stage: string; at: string; note: string | null }[];
  loading: boolean;
  error: unknown;
}) {
  return (
    <Card
      kicker="Recent activity"
      title="Latest stage changes"
      action={<Link to="/activity">Full feed</Link>}
    >
      {loading ? <LoadingState label="Loading activity" /> : null}
      {error ? <ErrorState error={error} /> : null}

      {!loading && !error && entries.length === 0 ? (
        <EmptyState
          headline="No activity recorded"
          detail="Nothing has moved through the pipeline on this box yet."
        />
      ) : null}

      <ul className={styles.feed}>
        {entries.map((entry, index) => (
          <li className={styles.feedRow} key={`${entry.csp_code}-${entry.at}-${index}`}>
            <Link to={`/requests/${entry.csp_code}`} className={styles.feedCode}>
              {entry.csp_code}
            </Link>
            {entry.from_stage ? (
              <>
                <StatusChip stage={entry.from_stage} />
                <span className={styles.arrow} aria-label="to">
                  &rarr;
                </span>
              </>
            ) : null}
            <StatusChip stage={entry.to_stage} />
            {/* The note vocabulary is open and includes strings from older pipeline
                versions. Render it; never parse it, never map it to an icon set. */}
            {entry.note ? <span className={styles.feedNote}>{entry.note}</span> : null}
            <span className={styles.feedTime}>
              <Timestamp value={entry.at} mode="relative" muted />
            </span>
          </li>
        ))}
      </ul>
    </Card>
  );
}
