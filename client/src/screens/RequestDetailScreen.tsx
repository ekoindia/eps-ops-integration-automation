import { useState } from "react";
import { Link, useParams } from "react-router-dom";

import { ApiError } from "@/api/client";
import { useConfig, useRequest, useRequestWhitelist, useRevive } from "@/api/queries";
import type { RequestDetail, TransitionEntry } from "@/api/types";
import { Banner } from "@/components/Banner";
import { Button } from "@/components/Button";
import { Card } from "@/components/Card";
import { CopyableValue } from "@/components/CopyableValue";
import { Kicker } from "@/components/Kicker";
import { CollapsibleMonoBlock, MonoBlock } from "@/components/MonoBlock";
import { ProgressBar } from "@/components/ProgressBar";
import { StatusChip } from "@/components/StatusChip";
import { ReviveSheet } from "@/features/ReviveSheet";
import { EmptyState, ErrorState, LoadingState } from "@/components/States";
import { Timestamp } from "@/components/Timestamp";
import { accountPathLabel, atAttemptCap, progressRatio, viewForStage, type Family } from "@/domain/stages";
import { useStageIndex } from "@/domain/useStageIndex";

import styles from "./RequestDetailScreen.module.css";

const DOT: Record<Family, string> = {
  good: styles.eventDotGood,
  warn: styles.eventDotWarn,
  bad: styles.eventDotBad,
  info: styles.eventDotInfo,
  neutral: styles.eventDotNeutral,
};

/**
 * Screen C — the screen that has to beat `ssh` + `tail -f`.
 *
 * It answers one question: why did this partner not get their keys? The transitions
 * timeline and the `last_error` block are the whole answer; everything else is
 * supporting detail.
 */
export function RequestDetailScreen() {
  const { cspCode = "" } = useParams();
  const request = useRequest(cspCode);
  const config = useConfig();
  const stageIndex = useStageIndex();
  const [confirming, setConfirming] = useState(false);
  const revive = useRevive();

  const detail = request.data;
  const whitelist = useRequestWhitelist(cspCode, Boolean(detail));

  if (request.isLoading && !detail) return <LoadingState label="Loading the request" />;

  if (request.isError && !detail) {
    const error = request.error;
    // "That is not a CSP code" (400) and "no such partner" (404) are different
    // answers and deserve different messages.
    if (error instanceof ApiError && error.code === "not_found") {
      return (
        <EmptyState
          headline={`No request for ${cspCode}`}
          detail="This box has never taken that partner through the pipeline."
          actions={<Link to="/requests">Back to requests</Link>}
        />
      );
    }
    if (error instanceof ApiError && error.code === "bad_request") {
      return (
        <EmptyState
          headline={`"${cspCode}" is not a CSP code`}
          detail="A CSP code is at least four alphanumeric characters with at least one digit — for example 41930001 or C7728001."
          actions={<Link to="/requests">Back to requests</Link>}
        />
      );
    }
    return <ErrorState error={error} />;
  }

  if (!detail) return null;

  const view = viewForStage(detail.stage, stageIndex);
  const ratio = progressRatio(view.rank);
  const maxAttempts = config.data?.max_attempts ?? 3;
  const terminalGood = detail.stage === "COMPLETED";
  const whitelistRows = whitelist.data ?? [];

  return (
    <div className={styles.screen}>
      <div className={styles.headline}>
        <CopyableValue value={detail.csp_code} label="CSP code" size="large" />
        <StatusChip stage={detail.stage} />
        {ratio !== null ? (
          <ProgressBar
            ratio={ratio}
            family={view.family}
            text={`step ${view.rank}/8`}
            ariaLabel={`Step ${view.rank} of 8`}
          />
        ) : null}

        <div className={styles.headlineActions}>
          {/* Only PARKED. Any other stage returns 409, and a greyed-out button on a
              QUARANTINED row would be a lie — see the no-action panel below. */}
          {detail.stage === "PARKED" ? (
            <Button variant="primary" onClick={() => setConfirming(true)}>
              Retry on next run
            </Button>
          ) : null}
        </div>
      </div>

      {revive.isSuccess ? (
        <Banner
          family="good"
          headline="Will retry on the next run"
          detail="The stage is now FAILED and the attempt counter is back to zero. Nothing happens immediately — it resumes on the next hourly tick inside 09:00–19:00 IST."
        />
      ) : null}

      {revive.isError ? <ErrorState error={revive.error} /> : null}

      {/* QUARANTINED gets an explicit no-action panel. There is no button to add. */}
      {detail.stage === "QUARANTINED" ? (
        <div className={styles.noAction}>
          <strong>This needs to be handled by hand.</strong>
          <span>
            The system found an ambiguity and refused to guess, because guessing means
            mailing production credentials to the wrong company. There is no action in
            the API for this — read the error below and handle it outside the dashboard.
          </span>
        </div>
      ) : null}

      <div className={styles.columns}>
        <Card kicker="Timeline" title="Every stage change, oldest first">
          <Timeline transitions={detail.transitions ?? []} />
        </Card>

        <div className="stack">
          <Card kicker="Facts" title="What the store holds">
            <div className={styles.fields}>
              <Fact label="Created">
                <Timestamp value={detail.created_at} mode="absolute" />
              </Fact>
              <Fact label="Updated">
                <Timestamp value={detail.updated_at} mode="absolute" />
              </Fact>
              <Fact label="Completed">
                <Timestamp value={detail.completed_at} mode="absolute" muted />
              </Fact>
              <Fact label="Account path">
                <span className={styles.factValue}>
                  {accountPathLabel(detail.account_path) ?? "—"}
                </span>
              </Fact>
              <Fact label="Attempts">
                <span className={styles.factValue}>
                  {detail.attempts} / {maxAttempts}
                  {atAttemptCap(detail.attempts, maxAttempts) ? " · at the cap" : ""}
                </span>
              </Fact>
              <Fact label="Credentials">
                <span className={styles.factValue}>
                  {/* Only the _sent pair is proof of delivery. */}
                  {detail.credentials_sent ? "sent" : "not sent"}
                  {detail.has_credentials_draft ? " · draft built" : ""}
                </span>
              </Fact>
              <Fact label="Reply-all">
                <span className={styles.factValue}>
                  {detail.reply_sent ? "sent" : "not sent"}
                  {detail.has_reply_draft ? " · draft built" : ""}
                </span>
              </Fact>
            </div>
          </Card>

          <Card kicker="Identifiers" title="Paste these into 3scale">
            <div className={styles.fields}>
              <CopyableValue
                value={detail.threescale_account_id}
                label="3scale account"
              />
              <CopyableValue
                value={detail.threescale_application_id}
                label="3scale application"
              />
              {/* Not a URL, and there is no link to build reliably. Copyable text. */}
              <CopyableValue value={detail.gmail_thread_id} label="Gmail thread" />
            </div>
          </Card>
        </div>
      </div>

      {detail.last_error ? (
        <Card
          kicker={terminalGood ? "Last error (from an earlier attempt)" : "Last error"}
          title={terminalGood ? "This request completed despite it" : "What the pipeline said"}
          edge={terminalGood ? "neutral" : "warn"}
        >
          {/* A COMPLETED row can still carry an error from an earlier attempt, so it
              is collapsed there rather than reading as "this request is broken". */}
          {terminalGood ? (
            <CollapsibleMonoBlock summary="Show the error text">
              {detail.last_error}
            </CollapsibleMonoBlock>
          ) : (
            <MonoBlock ariaLabel="Last error">{detail.last_error}</MonoBlock>
          )}
          <p className={styles.muted}>
            Written for an engineer, and it usually names the exact .env variable to
            change. Scrubbed of secrets server-side, so it is shown verbatim.
          </p>
        </Card>
      ) : null}

      {whitelistRows.length > 0 ? (
        <Card kicker="Whitelist history" title="IPs this partner asked for">
          <table className={styles.whitelistTable}>
            <thead>
              <tr>
                <th scope="col">When</th>
                <th scope="col">Outcome</th>
                <th scope="col">Requested</th>
                <th scope="col">Added</th>
                <th scope="col">Detail</th>
              </tr>
            </thead>
            <tbody>
              {whitelistRows.map((row) => (
                <tr key={row.gmail_message_id}>
                  <td>
                    <Timestamp value={row.at} mode="short" />
                  </td>
                  <td>{row.outcome}</td>
                  {/* Requested and added can differ — the gap is the interesting part. */}
                  <td>
                    <span className={styles.ipList}>
                      {row.ips_requested.map((ip) => (
                        <span key={ip}>{ip}</span>
                      ))}
                    </span>
                  </td>
                  <td>
                    <span className={styles.ipList}>
                      {row.ips_added.length ? (
                        row.ips_added.map((ip) => <span key={ip}>{ip}</span>)
                      ) : (
                        <span className={styles.muted}>none</span>
                      )}
                    </span>
                  </td>
                  <td>{row.detail ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      ) : null}

      <ReviveSheet
        open={confirming}
        cspCode={detail.csp_code}
        onClose={() => setConfirming(false)}
        onConfirm={() => revive.mutate(detail.csp_code)}
      />
    </div>
  );
}

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <span className={styles.factRow}>
      <Kicker>{label}</Kicker>
      {children}
    </span>
  );
}

function Timeline({ transitions }: { transitions: TransitionEntry[] }) {
  const stageIndex = useStageIndex();

  if (transitions.length === 0) {
    return (
      <EmptyState
        headline="No transitions recorded"
        detail="The row exists but nothing has moved it yet."
      />
    );
  }

  return (
    <ol className={styles.timeline}>
      {transitions.map((entry, index) => {
        const view = viewForStage(entry.to_stage, stageIndex);
        return (
          <li className={styles.event} key={`${entry.at}-${index}`}>
            <span className={`${styles.eventDot} ${DOT[view.family]}`} aria-hidden="true" />
            <div className={styles.eventHead}>
              <Timestamp value={entry.at} mode="absolute" />
              {entry.from_stage ? (
                <>
                  <StatusChip stage={entry.from_stage} />
                  <span className={styles.arrow} aria-label="to">
                    &rarr;
                  </span>
                </>
              ) : null}
              <StatusChip stage={entry.to_stage} />
            </div>
            {entry.note ? <p className={styles.eventNote}>{entry.note}</p> : null}
          </li>
        );
      })}
    </ol>
  );
}

/** Re-exported for the kitchen sink, which renders a timeline against fixed data. */
export type { RequestDetail };
