# Partner API Issue Diagnosis & Automated Reply

Reads a partner's support email thread, works out **everything** wrong with the API request
they described, and **sends** the reply.

> **This system sends mail to partners.** It stopped creating drafts on 2026-09-09, by owner
> decision. A reply is delivered only when every deterministic gate passes, and only when
> sending is armed (`SEND_REPLIES=1`, or `--send` for one run). With it unarmed the whole
> pipeline runs and delivers nothing.
> **The technical diagnosis is 100% deterministic — no LLM decides whether a request is
> correct, and no LLM decides whether a mail may go.**

Covers **staging / UAT** (`https://staging.eko.in:25004/ekoapi/v3`) and **production**
(`https://api.eko.in:25002/ekoicici/v3`).

---

## Three guarantees, and how they are enforced

**1. There is exactly one way to send, and it cannot be reached unauthorised.** The old
guarantee was *absence* — `EmailProvider` had no outbound method at all. That is gone, and
what replaced it is a stronger claim, because it answers the question that actually matters:
not *can this code send?* but *can this code send without being authorised?*

- one provider method (`send_reply`), one Gmail request (`messages/send`), one call site
  (`orchestrator._send_authorised`), reached only through `sendgate.should_send`;
- `tests/unit/test_send_boundary.py` reads the AST and fails the build if any of those stops
  holding — including the statement ordering that puts the gate before the send;
- the recipient comes from envelope metadata alone; `app/pipeline/recipient.py` never names
  `body`, `attachments` or `text`, which is asserted on its AST, and `Reply-To` is
  deliberately not honoured;
- the reply is a **reply-all**: the sender in `To`, the other people on that same message in
  `Cc`, both built by that module from headers the provider parsed. The boundary test also
  asserts that `to=` and `cc=` at the one call site are read off the recipient decision, so a
  copy cannot be assembled anywhere that is allowed to read a message. Still no `Bcc`, no
  `Reply-To` and no `Resent-*`;
- `create_draft`, `drafts.*` and `smtplib` are forbidden outright;
- the send is claimed in a committed transaction **before** the provider is called, so a
  crash, a retry, a restart or a second worker cannot produce a duplicate mail.

Note on OAuth: the scopes are `gmail.readonly` plus `gmail.send`, never `gmail.compose`,
`gmail.modify` or `mail.google.com`. **A refresh token cannot acquire a scope it was not
minted with** — a token issued before this change reads the mailbox happily and fails only at
the send, so `scripts/gmail_authorize.py` has to be run again.

**2. Diagnosis is deterministic.** Given the same evidence, configuration, documentation
version, and rule version, the engine produces a byte-identical result. `app/diagnosis/`
cannot import an LLM, an OCR provider, an email client, or an HTTP client; rules never read
the clock or use randomness; output is totally ordered; and `diagnosis_id` is a content hash.
All of that is asserted by tests, not left to discipline
(`tests/unit/test_import_boundary.py`, `tests/golden/`).

**3. The environment is established, never assumed.** The support mailbox receives both
staging and production tickets, so the environment is worked out from the request itself. A
request judged against the wrong profile is **refused before any rule runs** — staging rules
applied to a production request would confidently tell that partner to switch to staging
credentials. If the environment cannot be determined at all, the diagnosis still runs, every
environment-dependent verdict is withheld, and the reply asks — and that reply is **not
sent**, because a partial answer to a partner who may be live is not a call this system makes
unattended.

An LLM is used for one thing only: turning a finished diagnosis into readable prose. It cannot
add, remove, or alter a finding — a fact guard re-checks the rewrite against the diagnosis and
falls back to a deterministic template if anything was changed. Its output is then treated as
untrusted text: `app/drafting/outbound.py` refuses a reply carrying a secret, an internal rule
id, an internal path, debug output or model scaffolding.

## How it works

```
Partner email thread
  → attachments (screenshots, PDFs) → OCR, cached by content hash
  → evidence extraction, every datum tagged with where it came from
  ══════════════ determinism boundary ══════════════
  → answered gate  — a person already replied? stop
  → relevance gate — not an Eko API ticket at all? stop
  → environment gate — judged against the wrong profile? refuse, stop
  → independent rules: URL · endpoint · method · credentials · headers · payload · response
  → every rule runs; no rule suppresses another
  → structured diagnosis: all issues, each with rule id, expected value, evidence, confidence
  → original + corrected cURL, built in Python
  → LLM: wording only, then a fact guard
  ══════════════ the send sequence ══════════════
  → recipient      — sender + the copies, from envelope metadata only, never from content
  → validation     — secrets, internal detail, debug output, model scaffolding
  → should_send    — ONE deterministic decision, with a named reason
  → claim          — committed before the provider call; one reply per partner message
  → send_reply     — the only outbound call in the system
  → persist        — the provider's own word, never an inference
```

Five things wrong means five findings. A wrong host never hides a wrong method.

## Try it now

```bash
python scripts/diagnose_file.py samples/example_thread.txt
```

That takes a saved partner email, extracts the request, finds every problem, rebuilds the
original and corrected cURL, and prints the reply draft. No Gmail, no LLM, no OCR, no network.

It reads a cURL command, a pasted raw HTTP request, a JSON response, or plain prose
(`user_code: 12345678` mid-sentence), fuses evidence across every message in a thread, and
ignores both our own previous replies and any text the partner quoted back at us. `samples/prose_thread.txt` is a three-message thread with no
cURL in it at all.

## Setup

```bash
python3 -m venv .venv
./.venv/bin/pip install -e '.[dev]'

cp .env.example .env      # then fill in the values (see below)
./.venv/bin/python scripts/snapshot_docs.py    # one-time: cache the API documentation
./.venv/bin/python -m pytest -q
```

Requires Python 3.12+ (developed on 3.14).

## Configuration

All configuration lives in `.env`, which is git-ignored and must never be committed.
`.env.example` lists every variable with no values.

| Group | Variables |
|---|---|
| Staging endpoint | `STAGING_BASE_HOST`, `STAGING_BASE_PORT`, `STAGING_VERSION_PREFIX` |
| Staging credentials | `STAGING_USER_CODE`, `STAGING_INITIATOR_ID`, `STAGING_DEVELOPER_KEY`, `STAGING_SECRET_KEY`, `STAGING_SECRET_KEY_TIMESTAMP`, `STAGING_AUTH_KEY` |
| Credential policy | `ALLOW_STAGING_SECRET_SHARING` |
| Documentation | `EPS_BUNDLE_PACKAGE`, `EPS_BUNDLE_VERSION`, `EPS_BUNDLE_PATH` |
| OCR | `GROQ_API_KEY`, `GROQ_MODEL`, `OCR_CACHE_DIR` |
| LLM (drafting only) | `LLM_PROVIDER`, `CLAUDE_MODEL`, `CLAUDE_EFFORT`, `CLAUDE_EXPECTED_ACCOUNT` |
| Email | `GMAIL_ACCOUNT`, `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `GMAIL_TOKEN_PATH`, `GMAIL_QUERY`, **`SEND_REPLIES`** |
| Reply format | `HISTORY_LOOKBACK_DAYS` |
| Production endpoint | `PRODUCTION_BASE_HOST`, `PRODUCTION_BASE_PORT`, `PRODUCTION_VERSION_PREFIX` |
| Partner lookup (MySQL, read-only) | `MYSQL_HOST`, `MYSQL_PORT`, `MYSQL_USER`, `MYSQL_PASSWORD`, `MYSQL_DATABASE`, `MYSQL_READ_ONLY`, `MYSQL_CONNECT_TIMEOUT_SECONDS` |
| The two SSH hops to reach it | `SSH_BASTION_*`, `SSH_INTERNAL_*`, `SSH_CONNECT_TIMEOUT_SECONDS` |
| Developer Key edge (3scale) | `DEVELOPER_KEY_TOOL`, `DEVELOPER_KEY_CACHE`, `MAX_DEVELOPER_KEY_LOOKUPS_PER_RUN` |
| Stores | `DB_PATH`, `PARTNER_STORE_PATH`, `PROVISIONING_DB_PATH` |
| Per-run budgets | `MAX_EMAILS_PER_RUN`, `MAX_OCR_CALLS_PER_RUN`, `MAX_ATTACHMENT_SIZE_MB`, `CLAUDE_TIMEOUT_SECONDS`, `CLAUDE_MAX_RETRIES` |
| Signature freshness | `TIMESTAMP_TOLERANCE_MS` |
| Operator API (optional) | `API_HOST`, `API_PORT`, `API_KEY`, `API_CORS_ORIGINS`, `API_DEFAULT_PAGE_SIZE`, `API_MAX_PAGE_SIZE`, **`API_ALLOW_RUN_TRIGGER`**, `API_DOCS_ENABLED` |
| Runtime | `ENVIRONMENT`, `EMAIL_PROVIDER`, `LOG_LEVEL`, `DEBUG` |

`tests/unit/test_config_consistency.py` fails the build when `.env.example` and
`app/config/settings.py` stop agreeing, so the file above is the whole set and not a
subset somebody remembered to update.

### Two things worth knowing about staging credentials

**They are fixed constants.** Every UAT partner uses the same set, and they do not rotate. So
each is validated by exact string equality — including `STAGING_SECRET_KEY_TIMESTAMP`, which
is a constant rather than a clock reading. There is no freshness window and no signature
recomputation for staging, which is also why the rule engine needs no access to the current
time.

**Drafts state literal values, never formulas.** The documentation describes an HMAC
derivation for the secret key. It is deliberately never put in a partner reply — a
base64/HMAC formula is not something most partners can act on. The reply gives the value to
use. `ALLOW_STAGING_SECRET_SHARING=true` permits that; set it to `false` and drafts say only
that the value does not match.

### All six credentials are checked on every request

Every staging credential — user code, initiator ID, developer key, secret key, secret key
timestamp, auth key — is verified on every request, and the result of each check is recorded
whether it passed or failed. The reply tells the partner which values are already correct as
well as which are wrong: someone facing four corrections otherwise regenerates all six and
introduces a new error.

### The documentation is the only source of truth

Every expected value comes from the pinned documentation snapshot or from configuration, and
replies link to the endpoint's own documentation page. Nothing is inferred from a previous
support reply.

Our sent mail is read for exactly one thing: the *shape* of an email — greeting, sign-off,
whether issues are numbered, whether a corrected request is included. A small format profile
is stored and the reply bodies are discarded. Past reply content is never retained, never
shown to a model, and can never influence a technical claim.

> The documentation decides **what** we say. Our sent mail decides only **how** we say it.

### Port 25004 is a business rule, not documentation

The published documentation gives the sandbox base URL without a port, but real partner
traffic requires `:25004`. Findings about the port are tagged `authority=BUSINESS_RULE` so
the diagnosis is honest about where the expectation comes from. It is configurable via
`STAGING_BASE_PORT`.

## Running

```bash
# Refresh the cached API documentation (the only command that uses the network)
./.venv/bin/python scripts/snapshot_docs.py

# Full test suite: no network, no Gmail, no Groq, no LLM required
./.venv/bin/python -m pytest -q

# Just the deterministic core
./.venv/bin/python -m pytest tests/unit tests/golden -q

# Lint
./.venv/bin/ruff check app tests scripts
```

### Updating the golden files

`tests/golden/` pins the engine's exact output for 48 fixed cases. After a deliberate rule
change:

```bash
GOLDEN_REGENERATE=1 ./.venv/bin/python -m pytest tests/golden -q
```

Then explain the diff in the commit message. Regeneration refuses to run in CI, and each
case's intent is asserted separately so a wrongly regenerated file cannot quietly redefine
what the case is testing.

## Layout

```
app/config/      settings, environment profiles, secret masking
app/domain/      evidence models, enums, typed errors
app/apidocs/     documentation snapshot + endpoint registry (offline), the
                 reviewed Guide layer, field expectations and field values
app/partners/    production identity: resolver, fingerprints, the MySQL lookup
                 over two SSH hops, the 3scale Developer Key edge
app/signing/     the EPS secret-key derivation, pinned to its published vector
app/diagnosis/   context, rule engine, aggregation, and the rules themselves
app/evidence/    extraction, fusion, and `repair.py` — the OCR path-segment snap
app/ocr/         Groq vision + a content-addressed, versioned cache
app/attachments/ magic-byte detection, hashing, PDF text, the dimension filter
app/curlgen/     original and corrected cURL, built in Python
app/historical/  the reply *format* profile — structure only, never content
app/llm/         Claude Code CLI provider, and a null provider
app/drafting/    template, LLM rewrite, fact guard, and `outbound.py` — the last
                 read of a reply before it becomes mail
app/emailing/    `EmailProvider` ABC, Gmail (stdlib REST), filesystem. `send_reply`
                 is the only outbound method in the system
app/pipeline/    orchestrator, gates, locking, `sendgate.py`, `recipient.py`
app/storage/     the idempotency store and the send lifecycle
app/observability/ JSON logs, the operator run log, the health check
config/          reviewed JSON: guide endpoints, service advisories, production
                 status codes, field expectations, endpoint field values
tests/unit/      per-rule and per-component tests
tests/golden/    committed expected diagnoses — 48 cases, staging and production
tests/ocr_truth/ a transcription beside what it should have said — decision accuracy
scripts/         snapshot_docs.py, run_pipeline.py,
                 diagnose_file.py, ocr_calibrate.py, ocr_truth.py
```

`tests/ocr_truth/` answers a question the golden suite cannot: **does a misread
change what we tell a partner?** OCR is 82% accurate on the tokens that can be
checked, and 100% transcription is not reachable — the errors are lookalike
glyphs and the information is not in the pixels. So each case holds a hand-typed
truth beside what OCR actually returned, and both must produce the same
findings, permitting only a credential abstention. Run
`python scripts/ocr_calibrate.py` to replay the real cache read-only and see what
would be repaired and what would be abstained on.

See `ARCHITECTURE.md` for the design and `IMPLEMENTATION_PLAN.md` for the phase roadmap and
what is built so far.

## When it will not send

Three layers of gate, and every one is recorded in `data/logs/runs.log` with a code to grep
and a sentence to read. `app/observability/runlog.py` holds the sentences, and a new gate
fails the build until it has one.

**Skipped** — before anything is diagnosed:

| Outcome | Meaning |
|---|---|
| `skipped_already_answered` | A person replied to the partner last |
| `skipped_not_actionable` | Nothing identifying the Eko API — a newsletter, an invoice, internal mail |
| `skipped_no_request_evidence` | The thread names the Eko API and carries no request and no response |
| `skipped_duplicate` | Already handled, and the evidence has not changed |

**Refused** — the drafter's own gates, unchanged by the send change:
`refused_environment_unknown` · `refused_our_end` · `refused_production` ·
`refused_secret_containment` · `refused_foreign_credential` · `refused_multiple_calls` ·
`refused_unexplained_response`

**Withheld** — the reply exists and the send gate stopped it:

| Outcome | Meaning |
|---|---|
| `withheld_not_armed` | Passed every gate; sending is not armed on this run |
| `withheld_unknown_env` | Could not tell staging from production, so the reply is partial |
| `withheld_partner_unresolved` | A production ticket whose partner we could not establish |
| `withheld_multiple_partners` | More than one partner record matched |
| `withheld_credential_lookup_unavailable` | The partner database was unreachable |
| `withheld_ambiguous_diagnosis` | The reply corrects a field the thread gives two values for |
| `withheld_recipient_unresolved` | No address to answer, or no `Message-ID` to answer under |
| `withheld_ambiguous_recipient` | Two addresses, a malformed one, or a `noreply@` |
| `withheld_ambiguous_thread` | The thread read is not the thread asked for |
| `withheld_secret_containment` | The reply would have carried a value that must not leave |
| `withheld_reply_validation` | Internal detail, debug output or model scaffolding in the text |
| `withheld_fact_guard` | The model altered a fact on this ticket |
| `withheld_already_sent` | This exact reply to this exact message has already gone |
| `withheld_send_in_progress` | Another run holds the claim, or one died holding it |
| `withheld_prior_send_ambiguous` | An earlier attempt could not be confirmed — a human must check |
| `withheld_send_attempts_exhausted` | The provider refused it more than once |
| `withheld_no_idempotency_store` | `--no-state`: nothing would stop a second delivery |

And two results rather than gates: `send_failed` (the provider refused; safe to re-attempt)
and `send_result_unknown` (**never** retried — the partner may already have it).

"A person replied" means anyone on our own domain, not just the shared support mailbox —
a colleague answering from their own address counts. Their reply is also excluded from
evidence.

The moment a partner writes again, their message becomes the newest and the thread reopens —
and the idempotency key includes the `Message-ID` being answered, so a partner who writes
again is answered again rather than silenced by our first reply.

## First armed run — a short checklist

Everything below the diagnosis is covered by tests. What cannot be is the mailbox, and the
first mail this system sends is irreversible, so the order below matters.

1. **Re-authorise.** `python scripts/gmail_authorize.py` (needs a browser). A refresh token
   cannot acquire a scope it was not minted with, so a token predating this change reads the
   mailbox happily and fails only at the send — which looks like a Gmail outage rather than a
   missing consent. The script now refuses a token Google granted without `gmail.send`.
   Confirm the reported scopes are `gmail.readonly` and `gmail.send` and nothing else.
2. **Run it unarmed, over the real mailbox, and read the log.** This is the review step that
   replaced the human reading each draft, and it is the only one there is.

   ```bash
   python scripts/run_pipeline.py --limit 20        # SEND_REPLIES=0: delivers nothing
   less data/logs/runs.log
   ```

   Every block carries a `decision` line. `SEND_ALLOWED` beside `WITHHELD NOT ARMED` names a
   mail that would have gone; read those replies before arming anything.
3. **Arm one thread, by hand, and check the mailbox.**

   ```bash
   python scripts/run_pipeline.py --thread <id> --send
   ```

   Then confirm three things in Gmail: the message is **inside** the partner's conversation
   (Gmail needs `threadId` *and* `In-Reply-To`/`References` *and* a matching subject — we send
   `Re: <original subject>`); the `To` address is the partner and not a list; and no draft was
   left behind.
4. **Only then set `SEND_REPLIES=1`.** And check `--health` afterwards: it reports whether
   sending is armed, and the **send backlog** — ambiguous results and rows a crash left
   claimed. That check is the only one that can fail, and each row it names is one partner
   not being answered.

## The operator API

Optional, and off unless you start it. The pipeline neither imports it nor needs it — the
deterministic core still installs and runs on the standard library alone.

```bash
.venv/bin/pip install -e '.[api]'
.venv/bin/python scripts/serve_api.py          # 127.0.0.1:8093, per .env
open http://127.0.0.1:8093/docs                # the schema, and a way to try each route
```

It answers the questions an operator asks about this box, so the RedHat dashboard can ask them
without an SSH session:

| Route | |
|---|---|
| `GET /health` | Readiness — the same checks `--health` prints, plus whether sending is armed and how many sends need a human. The one unauthenticated route: a probe that needs a credential reports the credential's health rather than the service's |
| `GET /api/v1/meta` | The outcome codes and their sentences, so a dashboard never ships its own copy of this project's vocabulary |
| `GET /api/v1/config` | Switch positions and paths. No credential, not even a masked hint |
| `GET /api/v1/stats` | Counts by outcome and by send state, the backlog, and when this box last decided anything |
| `GET /api/v1/threads` | Paged decisions, newest first. `?outcome=refused_our_end` or `?family=withheld` |
| `GET /api/v1/threads/{id}` | One thread: every decision and every send attempt on it |
| `GET /api/v1/sends` | Paged send attempts. `GET /api/v1/sends/backlog` is the list nothing automatic will touch again |
| `GET /api/v1/endpoints` | The documented EPS endpoints, from the same registry every rule reads |
| `GET /api/v1/runs/status` | Whether a run is going, and whether it is yours or the scheduler's |
| `GET /api/v1/runs/log` | The tail of `runs.log`, redacted |
| `POST /api/v1/runs` | Start a run. **403 unless `API_ALLOW_RUN_TRIGGER=1`** |

**Nothing reachable over HTTP can arm this deployment.** `--send` is never passed; the default
`dry-run` mode passes `--no-send`, which forces sending off whatever `.env` says. So the worst a
wrongly-clicked button can do on an armed box is start, early, the run that cron would have
started anyway — and on an unarmed box it delivers nothing at all. Arming stays an act performed
on the box, by a person, in a file.

A triggered run is spawned as `scripts/run_pipeline.py` in a subprocess, so it takes the same
lock cron takes and cannot land on top of the scheduled run.

`API_KEY` empty switches authentication off, which is the correct setting for a loopback bind
behind nginx. Binding anything else with it empty is refused at startup rather than 401'd per
request: every decision this box has made would otherwise be readable by anyone who can reach the
port.

## Scheduling

`scripts/cron_run.sh` is the entry point. It sets the working directory and interpreter and
delegates; locking, logging and error handling live in Python where they are portable and
tested.

```cron
# Every 30 minutes during working hours. SENDS replies when SEND_REPLIES=1.
*/30 9-19 * * * /home/<user>/server_issue_reply3/scripts/cron_run.sh
```

**Exit codes**, which is how cron decides whether to mail you:

| Code | Meaning |
|---|---|
| 0 | Ran, or skipped because another run held the lock |
| 2 | Not configured — usually the Gmail token is missing |
| 3 | A dependency is unreachable (mailbox, documentation snapshot) |

Overlapping runs are refused rather than queued: two runs would re-read the same threads while
the first was still deciding whether it had already drafted them. The lock uses `fcntl.flock`
from the standard library, so it behaves the same on macOS and on the server.

Logs go to `data/logs/pipeline.log` as one JSON object per event.

## Status

**Every phase implemented, through the send change of 2026-09-09 and the endpoint
field-value layer that followed it. 1710 tests, ruff clean, everything offline except the
documentation refresh and a live Gmail run.**

| | |
|---|---|
| Rules | **40 staging / 45 production**, pinned by `tests/unit/test_engine_core.py` and by an authority table in `tests/unit/test_authority.py` |
| Golden cases | **48** — 18 staging, 28 production, 2 built through `normalize_messages` |
| Documentation | EPS bundle `0.1.33` (`cffd6236`), 75 endpoints (PPI removed 2026-10-06); Guide snapshot `f130e06f`, 27 endpoints, all reviewed by hand |
| Samples | 11 saved threads under `samples/`, replayable with no Gmail |

| Layer | What it does |
|---|---|
| `app/config` | Typed settings, environment profiles, secret masking |
| `app/apidocs` | Pinned documentation snapshot, offline endpoint registry, the reviewed Guide layer, field expectations and field values |
| `app/partners` | Production identity: resolver, fingerprints, the live `ekocsp` lookup over two SSH hops, the 3scale Developer Key edge |
| `app/signing` | The EPS secret-key derivation, pinned to its published test vector |
| `app/diagnosis` | The rule engine, the environment gate, and the 43 validation rules |
| `app/emailing` | Gmail (stdlib REST) and filesystem providers, MIME, and `send_reply` — the one outbound method |
| `app/attachments` | Magic-byte detection, hashing, PDF and text extraction, the dimension filter |
| `app/ocr` | Groq vision provider with a content-addressed, versioned cache |
| `app/evidence` | cURL, raw HTTP, JSON and prose extraction; quoted-chain stripping; OCR path repair |
| `app/curlgen` | Original and corrected cURL, in Python |
| `app/historical` | Reply format profile — structure only |
| `app/llm` | Claude Code CLI provider, and a null provider |
| `app/drafting` | Template drafting, LLM rewrite, the fact guard, and the outbound validator |
| `app/pipeline` | Orchestration, the gates, the send authorisation, idempotency, degradation |
| `app/storage` | The idempotency store, and the send claimed before the provider call |
| `app/observability` | JSON logging, the operator run log, and a readiness check |

**Not code, and still needed before a live armed run:** a Gmail authorisation carrying
`gmail.send` (`scripts/gmail_authorize.py`, needs a browser — a token minted before
2026-09-09 reads the mailbox and fails at the send), a `claude login` on whichever machine
runs the CLI, and deployment. `deploy/local.crontab` and
`deploy/com.eko.issuereply3.plist` are written and installed nowhere, deliberately:
installing one starts mailing partners unattended, which is an owner decision.

**Open, and tracked in `REMAINING_WORK.md`:** the corrected command is built from the rules
that fired rather than from the endpoint contract (§4, H2 and H3), five defects one live
production reply exposed (§5, I1–I5), and the largest gap of all — nobody has yet recorded
whether a sent reply was *right*.
