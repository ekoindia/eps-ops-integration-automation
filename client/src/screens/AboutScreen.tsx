import { Card } from "@/components/Card";
import { FamilyChip, StatusChip } from "@/components/StatusChip";
import { Kicker } from "@/components/Kicker";
import { HAPPY_PATH_LENGTH } from "@/domain/stages";
import { useStageIndex } from "@/domain/useStageIndex";

import styles from "./AboutScreen.module.css";

/**
 * Screen G. Not operational — nobody needs this to answer "is it working?". It exists
 * so a person new to this box (or back after a month away) can read one page instead
 * of `ssh`-ing in and reading source. Content mirrors docs/DASHBOARD_CONTEXT.md §1-4;
 * keep the two in step if the pipeline's shape changes.
 */

/** The happy path in order. Both account outcomes are shown — they share rank 3, one step, two doors. */
const HAPPY_PATH = [
  "NEW",
  "PARSED",
  "DB_RESOLVED",
  "ACCOUNT_CREATED",
  "ACCOUNT_REUSED",
  "APP_ACCEPTED",
  "WHITELISTED",
  "KEY_HARVESTED",
  "CREDS_SENT",
  "COMPLETED",
] as const;

const OFF_PATH = ["BLOCKED", "FAILED", "PARKED", "QUARANTINED", "IGNORED"] as const;

const IRREVERSIBLE = [
  {
    service: "Provisioning",
    title: "Create a 3scale account",
    detail:
      "Burns the CSP code. This service is forbidden from ever creating a second account for the same partner, so every future run must find and reuse this one.",
  },
  {
    service: "Provisioning",
    title: "Accept the application",
    detail: "Takes it Live. There is no un-accept step in 3scale or in this pipeline.",
  },
  {
    service: "Provisioning",
    title: "Send the credential mail",
    detail:
      "Cannot be recalled, and it carries production keys — the Developer Key, the Initiator ID and the Authenticator Key.",
  },
  {
    service: "Issue diagnosis",
    title: "Mail a partner",
    detail:
      "A diagnosed reply, an ask for missing details, an answer from the docs, or a short “we have your email” note. None can be recalled, and the partner acts on what it says.",
  },
  {
    service: "Issue diagnosis",
    title: "Change a partner’s Developer Key",
    detail:
      "On a production 401, an empty or different developer_key in ekodb is set to the one in 3scale, then the partner is told to retry. The old value is not restored by anything here.",
  },
] as const;

const VOCABULARY = [
  { term: "CSP code", meaning: "The partner's id, e.g. 41930001. The primary key of everything." },
  { term: "Request", meaning: "One partner going through the pipeline. Exactly one per CSP code, forever." },
  { term: "Stage", meaning: "Where a request has got to — the position on the track below, or off it." },
  { term: "Transition", meaning: "One stage change, with a timestamp and a note. The audit trail." },
  { term: "Attempt", meaning: "A failed pass. Counted per request; at the cap the request is parked." },
  {
    term: "Intake ledger",
    meaning: "A record of every candidate mail seen, including ones nobody could read.",
  },
  { term: "Gate", meaning: "A config switch permitting one of the three irreversible acts." },
  { term: "Run", meaning: "One poll cycle: check mail, process whatever is new." },
] as const;

const NOT_SHOWN = [
  "Any credential — Developer Keys, passwords, Authenticator Keys. Never returned, in any form.",
  "A partner's name, company or email address. On a request the CSP code is the identity; on a diagnosed ticket it is the Gmail thread id.",
  "The email bodies that were sent — neither the credential mail nor a reply to a partner. A sent message's id is served as proof it went; its text stays in Gmail.",
  "A way to edit anything. The only writes anywhere are: revive a parked request, resolve an intake row, start a run on either pipeline, mark a sent reply right or wrong, and mark a thread's logs as checked.",
] as const;

const REPLY_VOCABULARY = [
  {
    term: "Answered",
    family: "good" as const,
    meaning:
      "A reply carrying findings was delivered, and the provider confirmed it with a message id. That id is the only proof of delivery there is.",
  },
  {
    term: "Asked for more",
    family: "info" as const,
    meaning:
      "We could not diagnose it, so we wrote to the partner for the details we need. Mail went out; it carried no answer. Counted apart from Answered, because a partner who was asked is still waiting.",
  },
  {
    term: "Not answered",
    family: "warn" as const,
    meaning:
      "The partner got nothing from us. Almost always the pipeline declining to guess rather than anything going wrong — which is why these are gold and never red.",
  },
  {
    term: "Closed, no reply owed",
    family: "neutral" as const,
    meaning:
      "No reply from us, and none due: a person already answered the partner in Gmail, or the thread was never an API ticket. Kept apart so an invoice request or a newsletter is not read as a partner we failed.",
  },
  {
    term: "Waiting on a person",
    family: "bad" as const,
    meaning:
      "Refused or withheld on the latest run, more than six hours ago, with no reply and no ask ever sent. Nothing automatic will revisit any of them. A thread that is later answered drops out on its own.",
  },
] as const;

export function AboutScreen() {
  const stageIndex = useStageIndex();

  return (
    <div className={styles.screen}>
      <p className={styles.lead}>
        This dashboard watches two unattended pipelines. One turns partner onboarding
        approvals into live API credentials; the other reads partners&rsquo; API tickets
        and replies to them. On production both run every 15 minutes &mdash;
        provisioning 09:00&ndash;19:00 IST, issue diagnosis around the clock &mdash; and
        nobody reads a mail before it goes out. The page below is what they do and do
        not do &mdash; not how to operate them.
      </p>

      <Card
        kicker="The pipeline"
        title="How one partner moves through this"
        footer={
          <span>
            Pulled live from <code>/api/v1/meta</code> &mdash; a stage added next month
            appears here on its own.
          </span>
        }
      >
        <div className={styles.track} role="list" aria-label="Happy-path stages, in order">
          {HAPPY_PATH.map((stage, index) => (
            <span className={styles.trackStep} role="listitem" key={stage}>
              <StatusChip stage={stage} />
              {index < HAPPY_PATH.length - 1 ? (
                <span className={styles.trackArrow} aria-hidden="true">
                  &rarr;
                </span>
              ) : null}
            </span>
          ))}
        </div>
        <p className={styles.trackCaption}>
          {HAPPY_PATH_LENGTH} steps on the happy path. <code>ACCOUNT_CREATED</code> and{" "}
          <code>ACCOUNT_REUSED</code> are the same step with two outcomes &mdash; a
          reused account is the common case, not a fallback.
        </p>

        <div className={styles.offPath}>
          <Kicker>Off the happy path &mdash; can happen at almost any step</Kicker>
          <div className={styles.offPathChips}>
            {OFF_PATH.map((stage) => (
              <StatusChip stage={stage} key={stage} />
            ))}
          </div>
          <p className={styles.trackCaption}>
            {stageIndex.size > 0 ? (
              <>
                Most of these clear themselves. <code>FAILED</code> resumes on the next
                run and <code>BLOCKED</code> is a work queue, not a fault &mdash;
                only <code>PARKED</code> and <code>QUARANTINED</code> wait on a person.
              </>
            ) : (
              "Loading the stage table…"
            )}
          </p>
        </div>
      </Card>

      <Card kicker="Irreversible" title="Five things this box cannot undo">
        <ul className={styles.irreversibleList}>
          {IRREVERSIBLE.map((item) => (
            <li className={styles.irreversibleRow} key={item.title}>
              <FamilyChip family="bad">{item.title}</FamilyChip>
              <p>
                <Kicker>{item.service}</Kicker> {item.detail}
              </p>
            </li>
          ))}
        </ul>
        <p className={styles.hint}>
          Each sits behind its own gate, and the two services&rsquo; gates are separate
          &mdash; see Settings for whether this box may do them today.
        </p>
      </Card>

      <div className={styles.pairRow}>
        <Card kicker="Vocabulary" title="Words this dashboard uses precisely">
          <dl className={styles.glossary}>
            {VOCABULARY.map((entry) => (
              <div className={styles.glossaryRow} key={entry.term}>
                <dt>
                  <Kicker>{entry.term}</Kicker>
                </dt>
                <dd>{entry.meaning}</dd>
              </div>
            ))}
          </dl>
        </Card>

        <Card kicker="By design" title="What you will not find here">
          <ul className={styles.plainList}>
            {NOT_SHOWN.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        </Card>
      </div>

      <Card
        kicker="Two services"
        title="One dashboard, two backends that share nothing"
        footer={
          <span>
            Each runs as its own process on its own port, with its own store and its own
            gates. Either can be down while the other is healthy &mdash; which is why the
            header carries a status dot per service rather than a single verdict, and why a
            rail icon disappears when its backend is absent.
          </span>
        }
      >
        <div className={styles.phaseGrid}>
          <div className={styles.phaseCol}>
            <FamilyChip family="info">Provisioning</FamilyChip>
            <p>Live and unattended. Turns an onboarding approval into real API credentials and mails them. A few rows a week.</p>
            <p className={styles.hint}>A wrong action mails a partner their keys.</p>
          </div>
          <div className={styles.phaseCol}>
            <FamilyChip family="warn">Issue diagnosis</FamilyChip>
            <p>
              Diagnoses a partner&rsquo;s API ticket against the documented endpoints and
              replies with a corrected cURL and a link to the docs page. When it cannot
              diagnose, it asks for what it needs or answers the question from the docs;
              when a partner gets nothing from it, staff get a notice by mail. Each refusal
              is recorded with the reason in words.
            </p>
            <p className={styles.hint}>
              A wrong reply tells a partner their working code is broken. It never replies
              when the fault is ours, and it never lets the model decide whether to send.
            </p>
          </div>
        </div>
      </Card>

      <Card
        kicker="Replies vocabulary"
        title="The five things that can happen to a ticket"
        footer={
          <span>
            The first four <strong>partition</strong> every thread this box has seen.
            The fifth is a subset of &ldquo;not answered&rdquo; — it is the part of it
            that no later run will revisit, so it is the only one of the five that is
            asking you for something.
          </span>
        }
      >
        <dl className={styles.glossary}>
          {REPLY_VOCABULARY.map((entry) => (
            <div className={styles.glossaryRow} key={entry.term}>
              <dt>
                <FamilyChip family={entry.family}>{entry.term}</FamilyChip>
              </dt>
              <dd>{entry.meaning}</dd>
            </div>
          ))}
        </dl>
      </Card>

      <Card kicker="What the reply counts leave out" title="Two grains, and one blind spot">
        <p>
          <strong>Threads, not decisions.</strong> The report counts one per thread; the
          decision log counts one row per thread <em>and diagnosis</em>, because a thread
          is decided again whenever its evidence changes, so the log is always the
          larger number. Each screen says which it is counting, and they are not
          interchangeable.
        </p>
        <p>
          <strong>Some outcomes are counted nowhere.</strong> A reply held only because
          sending is not armed, and a thread the pipeline skipped before diagnosing it,
          are never written to the store — deliberately, because recording the first
          would make the thread a duplicate on the next run and the reply would never go
          once the switch was turned on. They exist only in the operator log.
        </p>
      </Card>
    </div>
  );
}
