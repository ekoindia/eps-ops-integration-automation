import { FileText, Play, ShieldAlert } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import {
  queryKeys,
  useReply3Health,
  useReply3LaunchRun,
  useReply3RunJob,
  useReply3RunLog,
  useReply3RunStatus,
} from "@/api/queries";
import type { Reply3RunMode } from "@/api/types";
import { Button } from "@/components/Button";
import { Card } from "@/components/Card";
import { GateChip } from "@/components/GateChip";
import { Kicker } from "@/components/Kicker";
import { Elapsed, RunOutput } from "@/components/RunOutput";
import { Checklist, Sheet } from "@/components/Sheet";
import { ErrorState, LoadingState } from "@/components/States";

import styles from "./Reply3RunPanel.module.css";

const ICON = { size: 16, strokeWidth: 1.6, "aria-hidden": true } as const;

/** Enough to cover the last few cycles at observed volume; the API caps at 2000. */
const LOG_LINES = 300;

/** The API rejects more than 20, so the field must not let somebody paste 50 and wait. */
const MAX_THREADS = 20;

/**
 * Starting a reply3 run from the dashboard, and watching it.
 *
 * This looks like the provisioning `RunControls` and is deliberately a separate
 * component, because the guarantee underneath it is different in a way that changes the
 * UI. On provisioning, "Run once" can create a 3scale account and mail live credentials,
 * so it is a danger button behind an unconditional confirmation.
 *
 * Here, **no mode reachable over HTTP can arm a deployment that is not already armed**:
 * `--send` is unreachable, and `dry-run` passes `--no-send`, which forces sending off
 * whatever `.env` says. So the honest confirmation is conditional — on an unarmed box
 * neither button can deliver anything and a scary sheet would be theatre; on an armed
 * one, "Run" starts early the same run cron would have started, which can reply to a
 * partner. The sheet appears for exactly that case and says so.
 */
export function Reply3RunPanel() {
  const status = useReply3RunStatus();
  const health = useReply3Health();
  const launch = useReply3LaunchRun();
  const client = useQueryClient();

  const [jobId, setJobId] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [threadsText, setThreadsText] = useState("");
  const [logOpen, setLogOpen] = useState(false);

  const job = useReply3RunJob(jobId);
  const log = useReply3RunLog(LOG_LINES, logOpen);

  const triggerEnabled = status.data?.trigger_enabled ?? false;
  const apiRunActive = status.data?.api_run_active ?? false;
  const lockHeld = status.data?.run_lock_held ?? false;
  const sendArmed = status.data?.send_armed ?? health.data?.send_armed ?? false;
  // An erroring job (the API restarted and forgot it) is not a running one.
  const jobRunning = job.data?.status === "running" && !job.isError;

  // A finished run has changed every count on the screen at once.
  useEffect(() => {
    if (!job.data || job.data.status === "running") return;
    void client.invalidateQueries({ queryKey: queryKeys.reply3Stats });
    void client.invalidateQueries({ queryKey: queryKeys.reply3Health });
    void client.invalidateQueries({ queryKey: queryKeys.reply3Backlog });
    void client.invalidateQueries({ queryKey: queryKeys.reply3Waiting });
    void client.invalidateQueries({ queryKey: ["reply3-threads"] });
    void client.invalidateQueries({ queryKey: ["reply3-sends"] });
    void client.invalidateQueries({ queryKey: queryKeys.reply3RunStatus });
  }, [job.data, client]);

  const threads = useMemo(
    () =>
      threadsText
        .split(/[\s,]+/)
        .map((value) => value.trim())
        .filter(Boolean)
        .slice(0, MAX_THREADS),
    [threadsText],
  );

  // Two different waits, two different sentences: "wait for your own run" and "the
  // scheduler is working" call for different patience, so they never share a message.
  const disabledReason = !triggerEnabled
    ? "Run trigger is off — set API_ALLOW_RUN_TRIGGER=1 in .env to allow it."
    : apiRunActive || jobRunning
      ? "Your run is still going."
      : lockHeld
        ? "A scheduled run holds the lock. Try again once it finishes."
        : undefined;

  const start = (mode: Reply3RunMode) => {
    setConfirming(false);
    launch.mutate(
      { mode, threads },
      { onSuccess: (created) => setJobId(created.id) },
    );
  };

  return (
    <Card
      kicker="Run controls"
      title="Start a diagnosis run by hand"
      className={styles.panel}
      edge={triggerEnabled && sendArmed ? "warn" : "neutral"}
    >
      <div className={styles.buttons}>
        <Button
          variant="primary"
          icon={<Play {...ICON} />}
          onClick={() => start("dry-run")}
          disabled={Boolean(disabledReason)}
        >
          Dry run
        </Button>

        <Button
          // Only a danger button when it can actually deliver something. On an unarmed
          // box this run cannot send, and dressing it in red would teach the reader to
          // ignore red on the day it matters.
          variant={sendArmed ? "danger" : "secondary"}
          icon={sendArmed ? <ShieldAlert {...ICON} /> : <Play {...ICON} />}
          onClick={() => (sendArmed ? setConfirming(true) : start("run"))}
          disabled={Boolean(disabledReason)}
        >
          Run
        </Button>
      </div>

      {/* One reason, not one per button. Both controls are refused for the same cause
          every time, and the kit's rule is that the reason must be visible text rather
          than a tooltip -- it does not ask for it twice. */}
      {disabledReason ? <p className={styles.reason}>{disabledReason}</p> : null}

      <label className={styles.field}>
        <Kicker>Only these threads (optional)</Kicker>
        <input
          className={styles.input}
          type="text"
          value={threadsText}
          placeholder="1a075f4af66c8d6e 1a080e5d0c47a4b9"
          aria-describedby="reply3-threads-hint"
          onChange={(event) => setThreadsText(event.target.value)}
        />
      </label>

      <p className={styles.hint} id="reply3-threads-hint">
        {threads.length > 0
          ? `${threads.length} thread${threads.length === 1 ? "" : "s"} will be processed instead of the configured mailbox search.`
          : "Leave empty to process whatever the configured Gmail search returns. Paste thread ids to re-run just those."}
        {threadsText.trim() && threads.length === MAX_THREADS
          ? ` Only the first ${MAX_THREADS} are sent — the API rejects more.`
          : ""}
      </p>

      <p className={styles.status} aria-live="polite">
        <span>
          {apiRunActive || jobRunning
            ? "Your run is going"
            : lockHeld
              ? "Scheduler is running"
              : "Idle"}
        </span>
        <span>· sending {sendArmed ? "armed" : "not armed"}</span>
        {job.data ? (
          <>
            <span>· job {job.data.id}</span>
            <span>· {job.data.mode}</span>
            <span className={styles.elapsed}>
              · <Elapsed startedAt={job.data.started_at} finishedAt={job.data.finished_at} />
            </span>
            {job.data.status !== "running" ? <span>· {job.data.status}</span> : null}
            {typeof job.data.exit_code === "number" ? (
              <span>· exit {job.data.exit_code}</span>
            ) : null}
          </>
        ) : null}
      </p>

      {launch.isError ? <ErrorState error={launch.error} /> : null}

      {job.data?.output ? <RunOutput output={job.data.output} /> : null}

      {job.data && job.data.status !== "running" && !job.data.output ? (
        <p className={styles.status}>The run printed nothing.</p>
      ) : null}

      <p className={styles.hint}>
        Jobs live in this API&rsquo;s memory and vanish when it restarts. The durable
        record is the decision log above and the operator log below.
      </p>

      <div className={styles.logHead}>
        <Button
          variant="quiet"
          size="small"
          icon={<FileText {...ICON} />}
          onClick={() => setLogOpen((open) => !open)}
          aria-expanded={logOpen}
        >
          {logOpen ? "Hide the operator log" : "Show the operator log"}
        </Button>
        {logOpen && log.data?.present ? (
          <span className={styles.sheetMeta}>
            last {log.data.lines} lines of {log.data.path}
          </span>
        ) : null}
      </div>

      {logOpen ? <OperatorLog query={log} /> : null}

      <Sheet
        open={confirming}
        kicker="Run · sending armed"
        title="This run can reply to a partner"
        onClose={() => setConfirming(false)}
        actions={
          <>
            <Button variant="quiet" onClick={() => setConfirming(false)}>
              Cancel
            </Button>
            <Button variant="danger" onClick={() => start("run")}>
              Run now
            </Button>
          </>
        }
      >
        <Checklist
          items={[
            "It reads the configured Gmail search for tickets nothing has answered yet.",
            "It OCRs attachments and calls an LLM once per ticket, so it takes minutes rather than seconds.",
            "SEND_REPLIES is set on this box, so a reply that passes every gate is delivered to the partner. A sent mail cannot be recalled.",
            "It is the same run the scheduler starts, and it takes the same lock — so the worst this does is start that run early.",
            "It cannot arm anything. Arming is a change to .env, made on the box by a person.",
          ]}
        />

        <div>
          <Kicker>What this box may do right now</Kicker>
          <div className={styles.gateList}>
            <GateChip
              label="Send replies"
              on={sendArmed}
              hint="SEND_REPLIES — a delivered reply cannot be recalled."
            />
            <GateChip
              label="Run trigger"
              on={triggerEnabled}
              hint="API_ALLOW_RUN_TRIGGER — whether this dashboard may start a run at all."
            />
          </div>
        </div>

        <p className={styles.sheetMeta}>
          {threads.length > 0
            ? `${threads.length} named thread(s) only`
            : "the configured mailbox search"}
        </p>
      </Sheet>
    </Card>
  );
}

/**
 * `data/logs/runs.log` — the file written to be read, one block per ticket with the
 * reason in words. It carries no reply body, credential or partner address by
 * construction, and the API runs it through `redact` again anyway.
 */
function OperatorLog({ query }: { query: ReturnType<typeof useReply3RunLog> }) {
  if (query.isLoading && !query.data) return <LoadingState label="Loading the operator log" />;
  if (query.isError) return <ErrorState error={query.error} />;

  if (query.data && !query.data.present) {
    return (
      <p className={styles.hint}>
        No operator log at <code>{query.data.path}</code> yet. It is written on the first
        run.
      </p>
    );
  }

  return query.data ? <RunOutput output={query.data.text} /> : null;
}

