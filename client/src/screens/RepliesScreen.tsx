import { useMemo } from "react";
import { Link } from "react-router-dom";

import { useReply3Health, useReply3Meta, useReply3Stats } from "@/api/queries";
import { REPLY3_API_BASE_URL } from "@/api/client";
import { Banner } from "@/components/Banner";
import { Card } from "@/components/Card";
import { Figure } from "@/components/Figure";
import { StackedBar } from "@/components/StackedBar";
import { EmptyState, ErrorState, LoadingState } from "@/components/States";
import { rankOutcomes } from "@/domain/outcomes";
import { ReasonLedger } from "@/features/ReasonLedger";
import { Reply3RunPanel } from "@/features/Reply3RunPanel";

import styles from "@/features/replies.module.css";

/**
 * The report: how many replies went out, how many did not, and why.
 *
 * This is the question reply3's API was shaped around and the reason this screen
 * exists — *tickets came in, almost none were answered, why not?* The provisioning
 * board asks something different ("is it working, is anything waiting on me?"), which
 * is why the two are separate screens rather than two halves of one feed.
 *
 * Two things this screen must never do: paint a refusal red (a refusal is the pipeline
 * working correctly — see `domain/outcomes.ts`), or imply that a reply body or a
 * partner address exists here. The API serves neither, on purpose.
 *
 * The counts are at **decision-row** grain and say so in the footer. `threads_processed`
 * counts rows in `processed_thread`, one per thread × diagnosis, so a thread decided
 * three times is three rows. A per-thread report needs backend aggregates that do not
 * exist yet; claiming thread grain before then would be the more comfortable lie.
 */
export function RepliesScreen() {
  const health = useReply3Health();
  const meta = useReply3Meta();
  const stats = useReply3Stats();

  const ranked = useMemo(
    () => rankOutcomes(stats.data?.outcomes, meta.data?.outcomes),
    [stats.data?.outcomes, meta.data?.outcomes],
  );

  if (health.isLoading && !health.data) {
    return <LoadingState label="Checking the diagnosis service" />;
  }

  // Its own backend, so its own absence. Provisioning is unaffected and the rest of the
  // dashboard keeps working — say so, rather than showing a broken screen.
  if (health.isError && !health.data) {
    return (
      <EmptyState
        headline="The diagnosis service is not answering"
        detail={
          <>
            Nothing reached <code>{REPLY3_API_BASE_URL}</code>. It may not be running on
            this box, or this origin may not be listed in its{" "}
            <code>API_CORS_ORIGINS</code>. Provisioning is a separate service and is
            unaffected.
          </>
        }
      />
    );
  }

  const rows = stats.data?.threads_processed ?? 0;
  const seen = stats.data?.threads_seen ?? 0;
  const answered = stats.data?.threads_answered ?? 0;
  const asked = stats.data?.threads_asked ?? 0;
  const notAnswered = stats.data?.threads_not_answered ?? 0;
  // Its own figure and its own segment: a person answered the partner in Gmail, or it
  // was never an API ticket. Folded into "not answered" it read as partners this
  // service had failed -- 12 of 22 on the rack on 2026-09-23.
  const closed = stats.data?.threads_closed ?? 0;
  // The de-duplicated union of both queues, computed server-side: the withheld
  // backlog and the send backlog OVERLAP, so adding them here would over-count
  // exactly the thread that is hardest to notice.
  const waiting = stats.data?.needs_a_human_threads ?? 0;
  const asks = stats.data?.information_requests ?? {};
  const askedSent = stats.data?.information_sent ?? 0;
  // Replies, not threads. `answered` counts partners; this counts what actually went
  // out, and the two part company the moment one thread gets a second reply. It is
  // deliberately not one of the four figures above: those partition `seen`, and a
  // reply count does not belong in a set that has to add up to a thread count.
  const repliesSent = stats.data?.sent ?? 0;

  return (
    <div className={styles.screen}>
      {health.data && !health.data.gmail_token_present ? (
        <Banner
          family="bad"
          headline="Gmail token missing — nothing can be read or answered"
          detail="Every run starts by reading the mailbox. Until the token is restored no ticket will be diagnosed, and no reply can be delivered."
        />
      ) : null}

      {/* This banner is load-bearing and must stay ABOVE the figures. With sending
          unarmed, Answered is structurally zero, and the banner is the only thing that
          stops a correct zero being read as a fault. */}
      {health.data && !health.data.send_armed ? (
        <Banner
          family="info"
          headline="Sending is not armed — every gate runs, nothing is delivered"
          detail="Diagnosis, drafting and all the send gates execute exactly as they would in production; the delivery itself is skipped. Arming is SEND_REPLIES=1 in .env, set on the box by a person."
        />
      ) : null}

      {waiting > 0 ? (
        <Banner
          family="bad"
          headline={`${waiting} thread${waiting === 1 ? "" : "s"} need a person`}
          detail="Each one is a partner who has not been answered, and no later run will revisit any of them."
          action={<Link to="/queue?tab=replies">See the queue</Link>}
        />
      ) : null}

      <Card
        kicker="The answer"
        title={
          seen > 0
            ? `Of ${seen} thread${seen === 1 ? "" : "s"} this box has seen`
            : "Nothing decided yet"
        }
        footer={
          <>
            <span>
              One count per thread, not per decision. The{" "}
              <Link to="/replies/log">decision log</Link> holds {rows} row
              {rows === 1 ? "" : "s"}, because a thread is decided again whenever its
              evidence changes.
            </span>{" "}
            <span>
              Threads the pipeline skipped, and replies held only because sending is not
              armed, are <strong>not counted here at all</strong>: those outcomes are
              never written to the store. They are in the run log, at the bottom of this
              screen.
            </span>
          </>
        }
      >
        {stats.isLoading && !stats.data ? <LoadingState label="Loading the report" /> : null}
        {stats.isError ? <ErrorState error={stats.error} /> : null}

        {stats.data && seen === 0 ? (
          <EmptyState
            headline="No ticket has been diagnosed on this box"
            detail="That is not an error — it is what a fresh install looks like. The counts fill in on the first run."
          />
        ) : null}

        {stats.data && seen > 0 ? (
          <>
            <div className="grid">
              <Figure
                size="display"
                label="Answered"
                value={answered}
                family="good"
                muted={answered === 0}
                breakdown={
                  <span>{`${repliesSent} repl${repliesSent === 1 ? "y" : "ies"} sent`}</span>
                }
                hint="A reply was delivered and the provider confirmed the message id."
              />
              <Figure
                size="display"
                label="Asked for more"
                value={asked}
                family="info"
                muted={asked === 0}
                hint="We wrote to the partner for the details we need — no findings were sent."
              />
              <Figure
                size="display"
                label="Not answered"
                value={notAnswered}
                family="warn"
                hint="The partner got nothing from us. The reasons are below."
              />
              <Figure
                size="display"
                label="Closed, no reply owed"
                value={closed}
                muted={closed === 0}
                hint="A person answered the partner in Gmail, or the thread was not an API ticket."
              />
              <Figure
                size="display"
                label="Waiting on a person"
                value={waiting}
                family="bad"
                muted={waiting === 0}
                hint={
                  waiting === 0
                    ? "Nothing is half-sent, and no thread is silently waiting."
                    : "No later run will revisit any of these."
                }
              />
            </div>

            {/* The first four partition `seen`; "waiting on a person" is a SUBSET of
                "not answered", so it is not a segment here — a bar whose parts sum to
                more than its whole is a bar that lies. */}
            <StackedBar
              ariaLabel="Threads by what happened to them"
              segments={[
                { key: "answered", family: "good", value: answered, label: "Answered" },
                { key: "asked", family: "info", value: asked, label: "Asked for more" },
                { key: "not", family: "warn", value: notAnswered, label: "Not answered" },
                {
                  key: "closed",
                  family: "neutral",
                  value: closed,
                  label: "Closed, no reply owed",
                },
              ]}
            />
          </>
        ) : null}
      </Card>

      <ReasonLedger
        rows={ranked}
        decided={rows}
        loading={stats.isLoading && !stats.data}
        error={stats.isError ? stats.error : null}
      />

      <Card
        kicker="Information requests"
        title="When we could not diagnose it, we asked"
        footer={
          <span>
            The ask path is armed separately from replying — see{" "}
            <Link to="/settings">Settings</Link>.
          </span>
        }
      >
        {askedSent === 0 && Object.keys(asks).length === 0 ? (
          <EmptyState
            tone="quiet"
            headline="No partner has been asked for more detail"
            detail="Neither good news nor bad — this path has simply not been used on this box."
          />
        ) : (
          <div className="grid">
            <Figure
              label="Asked"
              value={askedSent}
              family="info"
              muted={askedSent === 0}
              hint="The partner was asked for what we need, and the ask was delivered."
            />
            <Figure
              label="Composed, not sent"
              value={asks.IN_PROGRESS ?? 0}
              hint="Written and held — SEND_INFORMATION_REQUESTS=0, or sending is not armed."
            />
            <Figure
              label="Delivery unconfirmed"
              value={asks.AMBIGUOUS ?? 0}
              family="bad"
              muted={(asks.AMBIGUOUS ?? 0) === 0}
              hint="The provider neither confirmed nor denied it. Never retried — check the mailbox."
            />
            <Figure
              label="Refused"
              value={asks.FAILED ?? 0}
              family="warn"
              muted={(asks.FAILED ?? 0) === 0}
              hint="The provider refused it. An ask is never re-attempted after a failure."
            />
          </div>
        )}
      </Card>

      <Reply3RunPanel />
    </div>
  );
}
