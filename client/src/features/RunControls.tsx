import { Play, ShieldAlert } from "lucide-react";
import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { queryKeys, useLaunchRun, useRunJob, useRunStatus } from "@/api/queries";
import type { Config, RunMode } from "@/api/types";
import { Button } from "@/components/Button";
import { Card } from "@/components/Card";
import { GateChip } from "@/components/GateChip";
import { Kicker } from "@/components/Kicker";
import { Elapsed, RunOutput } from "@/components/RunOutput";
import { Checklist, Sheet } from "@/components/Sheet";
import { ErrorState } from "@/components/States";
import { GATE_LABELS } from "@/domain/gates";

import styles from "./RunControls.module.css";

const ICON = { size: 16, strokeWidth: 1.6, "aria-hidden": true } as const;

/**
 * The one dangerous control in the app.
 *
 * `POST /api/v1/runs` starts the same run the cron starts. With the gates on that
 * creates a 3scale account and emails live production credentials to a partner, with
 * nobody reading it first. So:
 *
 *   - dry-run is the PRIMARY button and the default;
 *   - run-once is the DANGER variant, behind a sheet that says what it will do in
 *     concrete words and lists the four current gate states;
 *   - a control that would 403 or 409 is rendered disabled with the reason visible.
 *
 * Never auto-triggered, never retried on failure, never bound to a keyboard shortcut.
 */
export function RunControls({ config }: { config: Config | undefined }) {
  const runStatus = useRunStatus();
  const launch = useLaunchRun();
  const client = useQueryClient();

  const [jobId, setJobId] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const job = useRunJob(jobId);

  const triggerEnabled = runStatus.data?.trigger_enabled ?? false;
  const runInProgress = runStatus.data?.run_in_progress ?? false;
  const apiRunActive = runStatus.data?.api_run_active ?? false;
  // An erroring job (the API restarted and forgot it) is not a running one.
  const jobRunning = job.data?.status === "running" && !job.isError;

  // When a run finishes, everything derived from the store is stale at once.
  useEffect(() => {
    if (!job.data || job.data.status === "running") return;
    void client.invalidateQueries({ queryKey: queryKeys.stats });
    void client.invalidateQueries({ queryKey: queryKeys.health });
    void client.invalidateQueries({ queryKey: ["activity"] });
    void client.invalidateQueries({ queryKey: ["requests"] });
    void client.invalidateQueries({ queryKey: queryKeys.runStatus });
  }, [job.data, client]);

  const disabledReason = triggerEnabled
    ? runInProgress || jobRunning
      ? apiRunActive || jobRunning
        ? "Your run is still going."
        : "The scheduler is holding the run lock."
      : undefined
    : "Run trigger is off — set API_ALLOW_RUN_TRIGGER=1 in .env to enable it.";

  const start = (mode: RunMode) => {
    setConfirming(false);
    launch.mutate(
      { mode },
      { onSuccess: (created) => setJobId(created.id) },
    );
  };

  const gates = config?.gates;

  return (
    <Card
      kicker="Run controls"
      title="Start a run by hand"
      className={styles.controls}
      edge={triggerEnabled ? "warn" : "neutral"}
    >
      <div className={styles.buttons}>
        {/* The one primary-orange button on this screen, and it is the safe path. */}
        <Button
          variant="primary"
          icon={<Play {...ICON} />}
          onClick={() => start("dry-run")}
          disabledReason={disabledReason}
        >
          Dry run
        </Button>

        <Button
          variant="danger"
          icon={<ShieldAlert {...ICON} />}
          onClick={() => setConfirming(true)}
          disabledReason={disabledReason}
        >
          Run once
        </Button>
      </div>

      <p className={styles.status} aria-live="polite">
        <RunSentence
          apiRunActive={apiRunActive}
          runInProgress={runInProgress}
          jobRunning={jobRunning}
        />
        {job.data ? (
          <>
            <span>· job {job.data.id}</span>
            <span>· {job.data.mode}</span>
            <span className={styles.elapsed}>
              · <Elapsed startedAt={job.data.started_at} finishedAt={job.data.finished_at} />
            </span>
            {job.data.status !== "running" ? <span>· {job.data.status}</span> : null}
          </>
        ) : null}
      </p>

      {launch.isError ? <ErrorState error={launch.error} /> : null}

      {job.data?.output ? <RunOutput output={job.data.output} /> : null}

      {job.data && job.data.status !== "running" && !job.data.output ? (
        <p className={styles.status}>The run printed nothing.</p>
      ) : null}

      <p className={styles.status}>
        Jobs live in server memory and vanish on restart. The durable record is the
        requests table and the activity feed.
      </p>

      <Sheet
        open={confirming}
        kicker={`Run · ${gates?.allow_email_send ? "live" : "sending off"}`}
        title="This will process any new approval mail"
        onClose={() => setConfirming(false)}
        actions={
          <>
            <Button variant="quiet" onClick={() => setConfirming(false)}>
              Cancel
            </Button>
            <Button variant="danger" onClick={() => start("run-once")}>
              Run once
            </Button>
          </>
        }
      >
        <Checklist
          items={[
            "It polls the mailbox for approval mail that has not been processed.",
            "With account creation enabled, it creates a real 3scale account — irreversible, and it burns the CSP code.",
            "With sending enabled, it will email production credentials to a partner. A sent mail cannot be recalled.",
            "It is the same run the hourly cron starts, and it can take minutes: it drives a headless browser into 3scale.",
          ]}
        />

        <div>
          <Kicker>The four gates on this box right now</Kicker>
          <div className={styles.gateList}>
            {gates
              ? GATE_LABELS.map((gate) => (
                  <GateChip key={gate.key} label={gate.label} on={gates[gate.key]} hint={gate.hint} />
                ))
              : null}
          </div>
        </div>

        <p className={styles.sheetMeta}>
          {config?.credential_recipient_override_set
            ? "Credential mail is redirected to a test address"
            : "Credential mail goes to the address parsed from the approval mail"}
          {config ? ` · max ${config.max_sends_per_run} send(s) per run` : ""}
        </p>
      </Sheet>
    </Card>
  );
}

/**
 * Three distinct states, three different sentences. "Wait for your run" and "the
 * scheduler is working" call for different wording — one is yours to wait on, the
 * other is the box doing its job.
 */
function RunSentence({
  apiRunActive,
  runInProgress,
  jobRunning,
}: {
  apiRunActive: boolean;
  runInProgress: boolean;
  jobRunning: boolean;
}) {
  if (apiRunActive || jobRunning) return <span>Your run is going</span>;
  if (runInProgress) return <span>Scheduler is running</span>;
  return <span>Idle</span>;
}

