import { useState } from "react";
import { Link } from "react-router-dom";

import { ApiError } from "@/api/client";
import { useMeta } from "@/api/queries";
import { Banner } from "@/components/Banner";
import { Button } from "@/components/Button";
import { Card } from "@/components/Card";
import { ColumnChart } from "@/components/ColumnChart";
import { CopyableValue } from "@/components/CopyableValue";
import { Figure } from "@/components/Figure";
import { Gauge } from "@/components/Gauge";
import { GateChip } from "@/components/GateChip";
import { Kicker } from "@/components/Kicker";
import { CollapsibleMonoBlock, MonoBlock } from "@/components/MonoBlock";
import { Elapsed, RunOutput } from "@/components/RunOutput";
import { ProgressBar } from "@/components/ProgressBar";
import { StackedBar } from "@/components/StackedBar";
import { Checklist, Sheet } from "@/components/Sheet";
import { FamilyChip, StatusChip } from "@/components/StatusChip";
import { EmptyState, ErrorState, LoadingState } from "@/components/States";
import { Timestamp } from "@/components/Timestamp";
import type { Family } from "@/domain/stages";

const FAMILIES: Family[] = ["good", "warn", "bad", "info", "neutral"];

const NOW = new Date().toISOString();

const SAMPLE_RUN = `[ ok] gmail token present
[   ] 3 thread(s) unchanged since the last run
[ !! ] 1 send needs a human (1 AMBIGUOUS)
[ ok] run finished in 2m 14s`;

const SAMPLE_ERROR = `refusing to create a 3scale account: ALLOW_ACCOUNT_CREATION is not set. This gate exists because creating an account is irreversible and burns a real CSP code. Set ALLOW_ACCOUNT_CREATION=1 in .env only for a deliberate live run.`;

/**
 * Every primitive, in every state, on one page.
 *
 * Kept deliberately: it is how the token discipline gets verified in ten seconds,
 * and how both themes get checked without clicking through seven screens.
 */
export function KitchenSinkScreen() {
  const meta = useMeta();
  const [sheetOpen, setSheetOpen] = useState(false);

  return (
    <div className="stack">
      <Card kicker="Type scale" title="Display, H1, H2, Body, Label">
        <span className="display">40 · Display</span>
        <h1>32 · H1 — the CSP code on a request detail</h1>
        <h2>24 · H2 — a card heading</h2>
        <p>15 · Body — everything readable. Prose is sans; facts are mono.</p>
        <Kicker>11 · Label — the kit&rsquo;s signature kicker</Kicker>
        <p className="mono">1234567890 · mono with tabular numerals</p>
      </Card>

      <Card kicker="Status chips" title="Every stage from /meta">
        <div className="row">
          {(meta.data?.stages ?? []).map((info) => (
            <StatusChip key={info.stage} stage={info.stage} />
          ))}
        </div>
        <p>
          An unknown stage still renders as a labelled chip, never a blank cell:
        </p>
        <div className="row">
          <StatusChip stage="A_STAGE_ADDED_NEXT_MONTH" />
        </div>
      </Card>

      <Card kicker="Families" title="Chips by family">
        <div className="row">
          {FAMILIES.map((family) => (
            <FamilyChip key={family} family={family}>
              {family}
            </FamilyChip>
          ))}
        </div>
      </Card>

      <Card kicker="Buttons" title="Five variants">
        <div className="row">
          <Button variant="primary">Primary</Button>
          <Button variant="secondary">Secondary</Button>
          <Button variant="quiet">Quiet</Button>
          <Button variant="danger">Danger</Button>
          <Button variant="secondary" disabled>
            Disabled
          </Button>
        </div>
        <div className="row">
          <Button
            variant="primary"
            disabledReason="Run trigger is off — set API_ALLOW_RUN_TRIGGER=1 in .env to enable it."
          >
            Dry run
          </Button>
        </div>
        <div className="row">
          <Button variant="secondary" size="small">
            Small
          </Button>
          <Button variant="primary" onClick={() => setSheetOpen(true)}>
            Open a decision sheet
          </Button>
        </div>
      </Card>

      <Card kicker="Gates" title="On and off">
        <div className="row">
          <GateChip label="Create account" on={false} hint="Irreversible." />
          <GateChip label="Accept application" on={false} hint="Takes it live." />
          <GateChip label="Whitelist IP" on={false} hint="Access control." />
          <GateChip label="Send email" on hint="Cannot be recalled." />
        </div>
      </Card>

      <Card kicker="Banners" title="One per condition">
        <div className="stack">
          <Banner
            family="bad"
            headline="Gmail token missing — nothing can run"
            detail="Every step of the pipeline starts by reading mail."
          />
          <Banner
            family="info"
            headline="Dry run — resolving everything, creating nothing"
          />
          <Banner
            family="warn"
            headline="Credential mail is being redirected to a test address"
          />
          <Banner family="good" headline="Will retry on the next run" />
          <Banner family="neutral" headline="Nothing to report" />
        </div>
      </Card>

      <Card kicker="Facts" title="Copyable values and timestamps">
        <div className="row">
          <CopyableValue value="41930001" label="CSP code" size="large" />
          <CopyableValue value="2445585343028" label="3scale account" />
          <CopyableValue value="19fd67c4ec1d9d33" label="Gmail thread" />
          <CopyableValue value={null} label="Absent value" />
        </div>
        <div className="row">
          <Timestamp value="2026-08-14T11:47:56.514419+00:00" mode="relative" />
          <Timestamp value="2026-08-14T11:47:56.514419+00:00" mode="short" />
          <Timestamp value="2026-08-14T11:47:56.514419+00:00" mode="absolute" />
          <Timestamp value={null} />
        </div>
      </Card>

      <Card kicker="Progress" title="Clamped meters">
        <div className="stack-tight">
          <ProgressBar ratio={0} family="neutral" text="0/8" />
          <ProgressBar ratio={4 / 8} family="info" text="4/8" />
          <ProgressBar ratio={1} family="good" text="8/8" />
          {/* attempts 6 against a cap of 3 — a live row really looks like this. */}
          <ProgressBar ratio={6 / 3} family="bad" text="6 / 3 · at the cap" />
        </div>
      </Card>

      <Card kicker="Figures" title="Counts, both sizes">
        <div className="grid">
          <Figure
            size="display"
            label="Needs a person"
            value={4}
            family="bad"
            breakdown={
              <>
                <span>2 parked</span>
                <span>1 quarantined</span>
                <span>1 unresolved intake</span>
              </>
            }
          />
          {/* Zero on a backlog is the GOOD answer, which is why muting is the
              caller's call and not derived from the value. */}
          <Figure
            size="display"
            label="Needs a person"
            value={0}
            family="bad"
            muted
            breakdown={<span>Nothing needs you</span>}
          />
          <Figure
            label="Answered"
            value={2}
            family="good"
            hint="A reply was delivered and the provider confirmed the message id."
          />
          <Figure label="Last decision" value={<Timestamp value={NOW} mode="relative" />} />
        </div>
        <div className="row">
          {FAMILIES.map((family) => (
            <Figure key={family} label={family} value={12} family={family} />
          ))}
        </div>
      </Card>

      <Card kicker="Stacked bars" title="A distribution in one line">
        <div className="stack">
          <StackedBar
            ariaLabel="Threads by what happened to them"
            segments={[
              { key: "answered", family: "good", value: 2, label: "Answered" },
              { key: "asked", family: "info", value: 6, label: "Asked for more" },
              { key: "not", family: "warn", value: 41, label: "Not answered" },
              { key: "waiting", family: "bad", value: 3, label: "Waiting on a person" },
              { key: "other", family: "neutral", value: 62, label: "Older vocabulary" },
            ]}
          />
          {/* A zero segment is dropped, not rendered at zero width. */}
          <StackedBar
            ariaLabel="One family only"
            segments={[
              { key: "good", family: "good", value: 5, label: "Answered" },
              { key: "bad", family: "bad", value: 0, label: "Could not finish" },
            ]}
          />
          {/* Renders nothing at all — there is no empty track below this line. */}
          <StackedBar ariaLabel="Nothing yet" segments={[]} />
        </div>
      </Card>

      <Card kicker="Run output" title="Verbatim, prefix-coloured, scrollable">
        <RunOutput output={SAMPLE_RUN} />
        <p className="label">
          elapsed <Elapsed startedAt={NOW} finishedAt={NOW} />
        </p>
      </Card>

      <Card kicker="Mono blocks" title="last_error and run output">
        <MonoBlock>{SAMPLE_ERROR}</MonoBlock>
        <CollapsibleMonoBlock summary="Show the error text">{SAMPLE_ERROR}</CollapsibleMonoBlock>
      </Card>

      <Card kicker="Cards" title="With a status edge">
        <div className="grid">
          {FAMILIES.map((family) => (
            <Card
              key={family}
              edge={family}
              kicker={family}
              title="Edged card"
              footer={<span>mono footer · facts only</span>}
            >
              <p>The 3px edge is how a scanning eye finds the one bad row.</p>
            </Card>
          ))}
        </div>
      </Card>

      <Card kicker="Column chart" title="A categorical distribution">
        <ColumnChart
          ariaLabel="Where every request stands"
          columns={[
            { key: "NEW", label: "Queued", short: "New", value: 2, family: "neutral" },
            { key: "WORKING", label: "Working", short: "Wrk", value: 4, family: "info" },
            { key: "COMPLETED", label: "Verified", short: "Cmp", value: 9, family: "good" },
            {
              key: "BLOCKED",
              label: "Waiting on a gate",
              short: "Blk",
              value: 12,
              family: "warn",
              hatched: true,
            },
            {
              key: "PARKED",
              label: "Needs you",
              short: "Prk",
              value: 0,
              family: "bad",
              hatched: true,
            },
          ]}
        />
        <p>
          The hatched columns are off the happy path. The zero one keeps its slot — the axis is
          the set of stages, not the set of stages that happen to be occupied.
        </p>
      </Card>

      <Card kicker="Gauge" title="The same segments as a stacked bar">
        <Gauge
          ariaLabel="3% of threads answered"
          segments={[
            { key: "answered", family: "good", value: 2, label: "Answered" },
            { key: "asked", family: "info", value: 1, label: "Asked for more" },
            { key: "silent", family: "neutral", value: 57, label: "Not answered" },
          ]}
          centreValue="3%"
          centreLabel="answered"
        />
        <p>A zero total renders nothing here, exactly as the bar does.</p>
      </Card>

      <Card kicker="Cards" title="Filled tones">
        <div className="grid">
          <Card
            tone="accent"
            kicker="Waiting on a person"
            title="Filled, always"
            footer={<span>one per view · marks a role, not a value</span>}
          >
            <Figure label="Needs a person" value="3" size="display" />
            <p>
              The kicker, the figure and this sentence all inverted without asking. Tab to{" "}
              <Link to="/dev/kitchen-sink">this link</Link> — the focus ring has to stay visible
              against the fill.
            </p>
          </Card>
          <Card
            tone="ink"
            kicker="Last run"
            title="Dark in both themes"
            footer={<span>--inverse-surface · not --ink</span>}
          >
            <Figure label="Last stage change" value="16:42 IST" size="display" />
            <p>Quiet outside working hours — the cron runs 09:00–19:00 IST.</p>
          </Card>
        </div>
      </Card>

      <Card kicker="States" title="Loading, empty, result, error">
        <LoadingState />
        <EmptyState headline="No requests at all" detail="Nothing has been through the pipeline." />
        <EmptyState
          tone="result"
          headline="Nothing needs you"
          detail="No unreadable mail, no parked request, nothing quarantined."
        />
        <ErrorState
          error={
            new ApiError({
              code: "gate_closed",
              detail:
                "the run trigger is disabled: set API_ALLOW_RUN_TRIGGER=1 in .env to enable POST /api/v1/runs",
              requestId: "8f2c1a9e4b7d0356",
              status: 403,
            })
          }
        />
      </Card>

      <Sheet
        open={sheetOpen}
        kicker="Run · live"
        title="This will process any new approval mail"
        onClose={() => setSheetOpen(false)}
        actions={
          <>
            <Button variant="quiet" onClick={() => setSheetOpen(false)}>
              Cancel
            </Button>
            <Button variant="danger" onClick={() => setSheetOpen(false)}>
              Run once
            </Button>
          </>
        }
      >
        <Checklist
          items={[
            "It polls the mailbox for approval mail that has not been processed.",
            "With sending enabled, it will email production credentials to a partner. A sent mail cannot be recalled.",
          ]}
        />
      </Sheet>
    </div>
  );
}
