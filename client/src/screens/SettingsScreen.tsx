import { signOut } from "@/api/auth";
import { API_BASE_URL, REPLY3_API_BASE_URL } from "@/api/client";
import {
  useConfig,
  useHealth,
  useMe,
  useReply3Config,
  useReply3Health,
} from "@/api/queries";
import { configApi } from "@/api/types";
import { Button } from "@/components/Button";
import { Card } from "@/components/Card";
import { GateChip } from "@/components/GateChip";
import { Kicker } from "@/components/Kicker";
import { ErrorState } from "@/components/States";
import { GATE_LABELS } from "@/domain/gates";
import { formatIst } from "@/domain/time";
import { useSession } from "@/shell/session";
import { useTheme } from "@/shell/theme";

import styles from "./SettingsScreen.module.css";

/**
 * Connection, account and theme.
 *
 * **There is no "Test connection" button and no API-key field.** Both went with the
 * shared key on 2026-09-21. They existed because saving a key validated nothing, so the
 * only way to find out whether yours worked was to open a screen and watch it fail —
 * signing in *is* that round trip now, and a token that stops working logs you out
 * rather than sitting there looking configured. What the button uniquely told you, that
 * a backend is unreachable rather than refusing you, is on the rows below: each service
 * reports its own status, and the header carries a dot per service.
 */
export function SettingsScreen() {
  const { theme, setTheme } = useTheme();
  const config = useConfig();
  const health = useHealth();
  const reply3Config = useReply3Config();
  const reply3Health = useReply3Health();
  const session = useSession();
  // Skipped when auth is off: /auth/me answers 503 there, and asking who is signed in on a
  // box with no accounts is a question with no answer rather than an error worth showing.
  const me = useMe(session.status === "signed-in");

  const api = configApi(config.data);
  const authEnabled = health.data?.auth_enabled ?? api?.auth_enabled ?? false;

  return (
    <div className={styles.screen}>
      <Card kicker="Account" title="Signed in">
        {session.status === "open" ? (
          <p className={styles.hint}>
            Authentication is off on this box &mdash; <code>JWT_SECRET</code> is empty, so
            every route answers without a token and there is nobody to sign in as. That is
            the correct setup for a loopback bind behind a proxy that authenticates.
          </p>
        ) : (
          <>
            <div className={styles.configGrid}>
              <ConfigRow label="Email" value={me.data?.email ?? "\u2014"} />
              <ConfigRow label="Signed in at" value={formatIst(me.data?.last_login_at)} />
              <ConfigRow label="Account created" value={formatIst(me.data?.created_at)} />
            </div>
            <div className={styles.actions}>
              <Button variant="secondary" onClick={signOut}>
                Sign out
              </Button>
            </div>
            <p className={styles.hint}>
              One token covers both backends &mdash; they verify it with the same{" "}
              <code>JWT_SECRET</code>. Signing out forgets it in this browser; nothing is
              revoked server-side, because a token carries its own expiry and the server
              keeps no session to end.
            </p>
            {me.isError ? <ErrorState error={me.error} /> : null}
          </>
        )}
      </Card>

      <Card kicker="Connection" title="Provisioning API">
        <div className={styles.configGrid}>
          <ConfigRow label="Base URL" value={API_BASE_URL} />
          <ConfigRow label="Auth" value={authEnabled ? "on" : "off"} />
          <ConfigRow
            label="Service"
            value={
              health.isError ? "unreachable" : health.data ? health.data.status : "checking\u2026"
            }
          />
          <ConfigRow
            label="CORS origins"
            value={api?.cors_origins.length ? api.cors_origins.join(", ") : "none configured"}
          />
        </div>

        {api && api.cors_origins.length === 0 ? (
          <p className={styles.hint}>
            No origin is allowlisted server-side. A browser calling from another origin
            will fail with an opaque CORS error that never mentions this API &mdash; set
            <code> API_CORS_ORIGINS</code> in <code>server/.env</code> to this page&rsquo;s
            origin.
          </p>
        ) : null}
      </Card>

      <Card kicker="Connection" title="Issue diagnosis API">
        <p className={styles.hint}>
          The other backend (<code>server_issue_reply3</code>) &mdash; it diagnoses partner
          EPS tickets and replies to them. Its own process, its own store and its own
          gates; it shares nothing with the one above but the signing secret, which is what
          lets one login cover both. The Issue diagnosis and Endpoints screens read it.
        </p>

        {/* Two gates, both read-only here. `Send replies` is the one that can reach a
            partner, and the API cannot arm it: no mode reachable over HTTP passes
            --send. Arming is a change to .env, made on the box by a person. */}
        <div className={styles.gateStrip}>
          <GateChip
            label="Send replies"
            on={reply3Health.data?.send_armed ?? false}
            hint="SEND_REPLIES \u2014 with this off every gate still runs and nothing is delivered."
          />
          {/* Three paths call `send_reply`, and `Send replies` gates all three but
              arms only the first. These two are the conjunction the server computes
              \u2014 a chip reading its own flag would show green on a box where
              SEND_REPLIES=0 holds every send shut. */}
          <GateChip
            label="Information requests"
            on={reply3Health.data?.information_requests_armed ?? false}
            hint="SEND_INFORMATION_REQUESTS \u2014 a short 'here is what we need' mail on a thread we could not diagnose. Needs SEND_REPLIES too."
          />
          <GateChip
            label="Documentation answers"
            on={reply3Health.data?.doc_answers_armed ?? false}
            hint="SEND_DOC_ANSWERS \u2014 an answer built from the pinned documentation, on a thread carrying a question rather than a broken call. Needs SEND_REPLIES too."
          />
          {/* Whether this box calls the EPS API itself to put a real response in a
              reply. Read-only like every chip here. Production is the conjunction
              the server computes: EXECUTE_FREE_APIS_PRODUCTION alone calls nothing. */}
          <GateChip
            label="API testing"
            on={reply3Health.data?.api_testing_armed ?? false}
            hint={`EXECUTE_FREE_APIS \u2014 calls FREE, read-only EPS endpoints on staging and shows the real response. ${reply3Health.data?.api_testing_callable ?? 0} endpoint(s) currently allowed by the reviewed policy.`}
          />
          <GateChip
            label="API testing (production)"
            on={reply3Health.data?.api_testing_production_armed ?? false}
            hint="EXECUTE_FREE_APIS_PRODUCTION \u2014 the same on production, signed with the partner's own key. Needs EXECUTE_FREE_APIS too."
          />
          <GateChip
            label="Run trigger"
            on={reply3Health.data?.run_trigger_enabled ?? false}
            hint="API_ALLOW_RUN_TRIGGER \u2014 whether the dashboard may start a run at all."
          />
        </div>

        <div className={styles.configGrid}>
          <ConfigRow label="Base URL" value={REPLY3_API_BASE_URL} />
          <ConfigRow
            label="Service"
            value={
              reply3Health.isError
                ? "unreachable"
                : reply3Health.data
                  ? reply3Health.data.status
                  : "checking\u2026"
            }
          />
          {reply3Config.data ? (
            <>
              <ConfigRow label="Environment" value={reply3Config.data.environment} />
              <ConfigRow label="Mailbox" value={reply3Config.data.gmail_account} />
              {/* The search that decides which tickets a run even sees. A ticket nobody
                  can explain the absence of is usually outside this query. */}
              <ConfigRow label="Gmail query" value={reply3Config.data.gmail_query} />
              <ConfigRow
                label="Max mails per run"
                value={String(reply3Config.data.max_emails_per_run)}
              />
              <ConfigRow
                label="Reply model"
                value={`${reply3Config.data.llm_provider} \u00b7 ${reply3Config.data.claude_model}`}
              />
              <ConfigRow
                label="Screenshot OCR"
                value={
                  reply3Config.data.ocr_enabled
                    ? reply3Config.data.ocr_model
                    : `off (${reply3Config.data.ocr_model || "no model set"})`
                }
              />
              <ConfigRow label="Partner lookup" value={reply3Config.data.partner_source} />
              <ConfigRow
                label="Docs bundle"
                value={`${reply3Config.data.bundle_package} @ ${reply3Config.data.bundle_version}`}
              />
              <ConfigRow label="Production base" value={reply3Config.data.production_base_url} />
              <ConfigRow label="Staging base" value={reply3Config.data.staging_base_url} />
              <ConfigRow
                label="Auth"
                value={reply3Config.data.auth_enabled ? "on" : "off"}
              />
              <ConfigRow
                label="CORS origins"
                value={
                  reply3Config.data.cors_origins.length
                    ? reply3Config.data.cors_origins.join(", ")
                    : "none configured"
                }
              />
            </>
          ) : null}
        </div>

        {reply3Config.isError ? <ErrorState error={reply3Config.error} /> : null}

        {/* The same checks `run_pipeline.py --health` prints, so the dashboard and the
            command line cannot disagree about whether this box is ready. */}
        {reply3Health.data ? (
          <div className="stack-tight">
            <Kicker>Readiness checks</Kicker>
            <div className={styles.configGrid}>
              {reply3Health.data.checks.map((check) => (
                <ConfigRow
                  key={check.name}
                  label={check.name}
                  value={check.ok ? check.detail : `not ready \u2014 ${check.detail}`}
                />
              ))}
            </div>
          </div>
        ) : null}
      </Card>

      <Card kicker="Appearance" title="Theme">
        <div className={styles.themeRow}>
          <Button
            variant={theme === "light" ? "primary" : "secondary"}
            onClick={() => setTheme("light")}
          >
            Light
          </Button>
          <Button
            variant={theme === "dark" ? "primary" : "secondary"}
            onClick={() => setTheme("dark")}
          >
            Dark
          </Button>
        </div>
      </Card>

      <Card kicker="Gates" title="What this box may do">
        <div className={styles.gateStrip}>
          {config.data
            ? GATE_LABELS.map((gate) => (
                <GateChip
                  key={gate.key}
                  label={gate.label}
                  on={config.data.gates[gate.key]}
                  hint={gate.hint}
                />
              ))
            : null}
        </div>
        <p className={styles.hint}>
          Read-only. These are <code>.env</code> switches on the server; the dashboard
          cannot change them, and that is deliberate — each one permits an irreversible
          act.
        </p>
      </Card>

      <Card kicker="Runtime" title="Configuration on this box">
        {config.data ? (
          <div className={styles.configGrid}>
            <ConfigRow label="Dry run" value={config.data.dry_run ? "on" : "off"} />
            {/* max_attempts is what makes "attempts 2 / 3" read as progress toward
                being parked. */}
            <ConfigRow label="Max attempts" value={String(config.data.max_attempts)} />
            {/* Usually 1. It explains why a backlog of five approvals drains over five
                hours rather than at once, which otherwise looks like a stall. */}
            <ConfigRow
              label="Max sends per run"
              value={String(config.data.max_sends_per_run)}
            />
            {/* A hard date floor. Approvals older than this are never processed, which
                explains an approval sitting in the mailbox untouched. */}
            <ConfigRow label="Process only after" value={config.data.process_only_after ?? "—"} />
            <ConfigRow
              label="Credential override"
              value={
                config.data.credential_recipient_override_set
                  ? "set — mail is redirected"
                  : "not set — mail goes to the partner"
              }
            />
            <ConfigRow label="Run timeout" value={`${config.data.run_timeout_seconds}s`} />
            <ConfigRow label="Gmail window" value={config.data.gmail_search_window} />
            <ConfigRow label="Approval sender" value={config.data.approval_sender} />
            <ConfigRow label="Gmail account" value={config.data.gmail_account} />
            <ConfigRow
              label="Run trigger"
              value={api?.run_trigger_enabled ? "enabled" : "off"}
            />
          </div>
        ) : null}
        {config.isError ? <ErrorState error={config.error} /> : null}
      </Card>
    </div>
  );
}

function ConfigRow({ label, value }: { label: string; value: string }) {
  return (
    <div className={styles.configRow}>
      <Kicker>{label}</Kicker>
      <span className={styles.configValue}>{value}</span>
    </div>
  );
}
