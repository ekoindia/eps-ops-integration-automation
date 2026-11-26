# KT / Handover — `redhat-api-automation`

> Knowledge-transfer document for the engineer taking over this project.
> Written 2026-11-24 against `main` @ `8422a2e`.
>
> **Read sections 1 and 2 before you run anything.** Both services send real email to
> real partners, and on the rack they do it unattended.

---

## Contents

1. [What this project is](#1-what-this-project-is)
2. [Safety first: things that reach the outside world](#2-safety-first-things-that-reach-the-outside-world)
3. [Repository map](#3-repository-map)
4. [How the pieces fit together](#4-how-the-pieces-fit-together)
5. [Phase 1: `server_creds_share` (credential provisioning)](#5-phase-1--server_creds_share-credential-provisioning)
6. [reply3: `server_issue_reply3` (ticket diagnosis and auto-reply)](#6-reply3--server_issue_reply3-ticket-diagnosis--auto-reply)
7. [The dashboard: `client/`](#7-the-dashboard--client)
8. [Infrastructure: the rack, ports, cron](#8-infrastructure--the-rack-ports-cron)
9. [Accounts and secrets you need](#9-accounts--secrets-you-need-access-to)
10. [Local setup and everyday commands](#10-local-setup--everyday-commands)
11. [Runbook: common operational tasks](#11-runbook--common-operational-tasks)
12. [Owner decisions you must not undo](#12-owner-decisions-you-must-not-undo)
13. [Known issues and open work](#13-known-issues--open-work)
14. [Where to read more](#14-where-to-read-more)
15. [Handover checklist](#15-handover-checklist)

---

## 1. What this project is

Eko Platform Services (EPS) partners integrate against Eko's APIs. This repo automates two
pieces of support work, both driven by the shared support mailbox **`eps.support@eko.co.in`**:

| | Phase 1: **`server_creds_share`** | **`server_issue_reply3`** ("reply3") |
|---|---|---|
| **Trigger** | An onboarding-approval email from `onboarding.teamsupport@eko.co.in` | A partner's support email about an EPS API call that isn't working |
| **What it does** | Creates or reuses the partner's 3scale account, takes the application Live, whitelists IPs, harvests the Developer Key, reads the Initiator ID and Authenticator Key from MySQL | Extracts the request the partner made (cURL, raw HTTP, JSON, prose, OCR'd screenshots), runs a **deterministic** rule engine over it, and builds a reply listing every problem plus a corrected cURL |
| **Output** | **Sends** the live credentials to the partner, plus a reply-all on the onboarding thread | **Sends** the diagnosis reply (reply-all) to the partner, or holds it back and tells staff |
| **Runs** | Rack cron, every 15 min, 09:00–19:00 IST | Rack (see §8: verify the schedule there) |
| **Python package** | `eko_provision` | `app` |
| **API port** | `:8080` local / `:8091` rack | `:8093` |

The third deliverable is **`client/`**, a React/Vite dashboard that reads both services' APIs.

**Brief history.** The repo started 2026-08-04 as Phase 1 alone. A "Phase 2" support-reply
*corpus* (`server_issue_reply`, aka **reply2**, package `eko_corpus`, port 8092) was split out
on 2026-08-17 and **is not in this checkout**. reply3 is a separate, newer system: a
deterministic diagnoser, **not** a replacement for reply2. You will still see reply2 named in
tests and old docs.

---

## 2. Safety first: things that reach the outside world

### 2.1 The gates

Every irreversible action sits behind a switch in that package's `.env`. **In code they all
default to off, and on the rack the important ones are on.**

**Phase 1 (`server_creds_share/.env`)**

| Gate | Effect when `1` | Local | Rack |
|---|---|---|---|
| `ALLOW_ACCOUNT_CREATION` | Creates a real partner account in 3scale | `0` | **`1`** |
| `ALLOW_APPLICATION_ACCEPT` | Clicks Accept, taking the application Live | `0` | **`1`** |
| `ALLOW_EMAIL_SEND` | Sends the credential mail and the reply-all | `0` | **`1`** |
| `ALLOW_IP_WHITELIST` | Standalone "please whitelist our IP" path | `0` | `0` |
| `API_ALLOW_RUN_TRIGGER` | Allows `POST /api/v1/runs` from the dashboard | `0` | `0` |
| `CREDENTIAL_RECIPIENT_OVERRIDE` | Redirects **only** the credential mail (not the reply-all) | empty | empty (real partner) |

**reply3 (`server_issue_reply3/.env`)**

| Gate | Effect |
|---|---|
| `SEND_REPLIES` | Master switch. Nothing goes to a partner unless it is `1` (or `--send` is passed for one run) |
| `SEND_INFORMATION_REQUESTS` | "Please send us X" asks. Only effective **with** `SEND_REPLIES` |
| `SEND_DOC_ANSWERS` | Template answers to documentation questions. Only with `SEND_REPLIES` |
| `SEND_HOLDING_REPLIES` | "We've received your email" after 24h of silence. Only with `SEND_REPLIES` |
| `COMPOSE_ANSWERS` / `SEND_COMPOSED_ANSWERS` | The MCP-quoting composer (see §6.6). Send needs `SEND_REPLIES` too |
| `SEND_ESCALATIONS` | Internal notices to staff (`ESCALATION_RECIPIENTS`), never to partners |
| `EXECUTE_FREE_APIS` / `EXECUTE_FREE_APIS_PRODUCTION` | reply3 calls a reviewed, free, read-only EPS API itself to show the real response |
| `DEVELOPER_KEY_SYNC` | `off`/`check`/`write`: fixes a partner's ekodb `developer_key` from 3scale on a production 401 |
| `API_ALLOW_RUN_TRIGGER` | Allows `POST /api/v1/runs`. Even then, HTTP can **never** arm sending: it always passes `--no-send` |

### 2.2 Rules to follow

1. **Never sync the local `.env` to match the rack.** Local gates stay `0` on purpose.
2. **`scripts/deploy_rack.py --deploy --with-secrets` overwrites the rack `.env` wholesale.**
   That has already happened once (2026-08-18). All gates silently became `0` for a day, and
   ten partners' credentials sat as unsent drafts while every log said `COMPLETED`. Deploy
   **code-only** (`--deploy` without `--with-secrets`) unless `.env` or the token really
   changed. If you do ship secrets, re-apply the rack-only values by hand right away:
   the three gates, `HEADED=0`, `BROWSER_SLOW_MO_MS=0`, `API_PORT=8091`.
3. **Assume every script is read-only when run bare.** Write actions need a flag:
   `deploy_rack.py --deploy`, `send_test_mail.py --send`, `reconcile_sent.py --write`,
   `sync_developer_key.py --write`, `derive_field_expectations.py --write`. Check before adding one.
4. **Before arming reply3, read a dry run.** Run with `SEND_REPLIES=0` over the real mailbox,
   then read `data/logs/runs.log`. `decision SEND_ALLOWED` beside `WITHHELD NOT ARMED` marks
   the mails that *would* have gone out.
5. **Never put a secret in a committed file, log line, test fixture, or LLM prompt.** Real
   values live only in `.env` and `.secrets/`.
6. **Don't write 3scale selectors by guesswork.** They come from captured DOM
   (`bin/capture_dom.py`). The portal has decoys, such as a fake "Accept" link.
7. **Commit to `main`** on remote `sourya-07/redhat-api-automation`. There is no branch or PR
   process today.

---

## 3. Repository map

```
redhat-api-automation/
├── CLAUDE.md                ← map of the repo (short); package CLAUDE.md files win on conflict
├── README.md                ← STALE (pre-split). Use the package READMEs instead
├── BUGS.md                  ← review findings from 2026-09-22, fix status at top
├── KT_HANDOVER.md           ← this file
├── docs/
│   ├── DASHBOARD_CONTEXT.md ← dashboard spec vs the live schema (2026-08-14)
│   └── *.pdf / *.docx       ← EPS partner integration guides (reference only)
├── server_creds_share/      ← Phase 1  (own .venv, own .env, own CLAUDE.md – 1.3k lines)
├── server_issue_reply3/     ← reply3   (own .venv, own .env, own CLAUDE.md – 800+ lines)
└── client/                  ← React dashboard (npm, Node 20+)
```

**There is no root venv and no root test command.** Each Python package has its own `.venv`.
Always call `.venv/bin/python` explicitly from inside the package directory.

**The two Python packages share no code, by design.** `server_creds_share/tests/unit/test_independence.py`
fails the build if Phase 1 imports anything from the other side. Four files are **duplicated
verbatim** and must stay in sync by hand:

- `redact.py` (secret redaction; reply3 has its own masking and no `redact.py`, so in practice this applies to Phase 1 and reply2)
- `logging_setup.py`
- `models.normalise_csp_code` (the CSP-code shape rule; if the copies drift, one side accepts a code that the other quarantines)
- `auth.py` (password hashing and the JWT codec, shared with reply3's API)

---

## 4. How the pieces fit together

```
                    eps.support@eko.co.in  (Gmail)
                 ┌──────────────┴──────────────────┐
     approval mail from onboarding           partner support mail
                 │                                  │
   ┌─────────────▼──────────────┐    ┌──────────────▼───────────────┐
   │ server_creds_share (Ph. 1) │    │ server_issue_reply3          │
   │ cron 15 min, rack          │    │ rule engine + gated send     │
   │                            │    │                              │
   │ 3scale admin (Playwright)  │    │ OCR (Groq), Claude CLI       │
   │ MySQL ekodb_icici via 2 SSH│    │ (wording only), eps MCP      │
   │ hops (bastion → internal)  │    │ MySQL (read-only, same hops) │
   │                            │    │                              │
   │ state/provisioning.sqlite3 ├────► read-only via                │
   │ state/intake.sqlite3       │    │ PROVISIONING_DB_PATH         │
   │ state/auth.sqlite3         │    │ (+ subprocess calls to       │
   │                            │    │  bin/developer_key_edges.py, │
   │ FastAPI :8091 (rack)       │    │  bin/sync_developer_key.py)  │
   └─────────────┬──────────────┘    │ FastAPI :8093                │
                 │                   └──────────────┬───────────────┘
                 │         one JWT_SECRET           │
                 └────────────► client/ ◄───────────┘
                         React dashboard
```

**The integration is a file path plus subprocesses, never an import.** reply3 opens Phase 1's
`provisioning.sqlite3` read-only, mostly to check a partner's Developer Key against the
stored fingerprint (`sha256(key)[:16]`) and its visible ends (`user_key_edges`, e.g.
`443a5…8622`). The dependency runs one way: Phase 1 reads nothing from reply3.

**Both APIs verify tokens with the same `JWT_SECRET`**, so one dashboard login covers both
services. Rotating the secret signs everyone out of both.

---

## 5. Phase 1: `server_creds_share` (credential provisioning)

**Authority:** `server_creds_share/CLAUDE.md` and `server_creds_share/README.md`.

### 5.1 The pipeline

```
INGEST → PARSE → DB_LOOKUP → PROVISION (3scale) → WHITELIST → HARVEST
       → COMPOSE → CREDS_SENT → COMPLETED
```

Side stages: `FAILED` (retryable), `BLOCKED` (a gate refused), `PARKED` (gave up after
`MAX_ATTEMPTS` and needs a human), `QUARANTINED` (ambiguous data, never auto-retried).

| Stage | What happens |
|---|---|
| INGEST | Polls Gmail for approval mail from `APPROVAL_SENDER`. Every candidate is written to the **intake ledger** (`state/intake.sqlite3`) whether or not it parses |
| PARSE | Hand-typed fields: `Eko Code`, `Email for Credentials`, optionally `Indian IP`. Both `:` and `-` separators are accepted. Zoho one-line plain-text mails fall back to the HTML part |
| DB_LOOKUP | Two SSH hops, then MySQL `ekodb_icici`: `ekocsp.CellNumber` → Initiator ID; `serviceproviderauthenticator.password` (tinyblob, base64) → Authenticator Key (UUID) |
| PROVISION | Playwright drives the 3scale admin portal. A server-side search (`/buyers/accounts?search[query]=…`) finds an existing account before anything is created |
| WHITELIST | The 3scale "Referrer Filters" form, for each IP in the mail. The new mail template usually carries no IP, which is normal |
| HARVEST | Reads the User Key (= Developer Key) from `span#cinstance-user-key`. The key is **never stored**; only a fingerprint and its 9 visible edge characters are |
| COMPOSE / CREDS_SENT | Builds the credential mail (sent from **`do.not.reply@eko.co.in`** with its own token) and the reply-all on the onboarding thread (sent from eps.support) |

### 5.2 Where each value comes from (people get this wrong)

| Value | Source |
|---|---|
| CSP code | The mail (`Eko Code`, or the trailing `_<code>` of the subject) |
| Credential recipient | The mail (`Email for Credentials`). **If two are given, the first wins**: owner decision, settled twice |
| 3scale username | The first two words of the partner name in the subject, falling back to DB `DisplayName` |
| Organisation name | The mail label, then the subject's partner name, then DB `DisplayName` |
| Initiator ID | DB: `ekocsp.CellNumber` |
| Authenticator Key | DB: `serviceproviderauthenticator.password` (decoded locally) |
| Developer Key | 3scale: the application's User Key |

The spec named three DB columns wrongly. The real ones are `CSPCode`, `CellNumber` and
`password` (tinyblob, so it returns **bytes**). **Don't "correct" the code back to the spec.**

### 5.3 The invariants (enforced by tests, many on the AST)

| | |
|---|---|
| INV-1 | Mail is sent only behind `ALLOW_EMAIL_SEND`, checked right before the send. Only `gmail/{api,ports,drafts}.py` may name `send`. Sending always *promotes a draft* (`drafts.send`); `messages().send()` is forbidden |
| INV-2 | Exactly one account per CSP code. `csp_code` is the SQLite primary key, and the 3scale search is the authoritative duplicate check |
| INV-3 | No secret is logged or written: the redactor, `SecretStr`, and no Playwright traces |
| INV-4 | Fail closed. Any ambiguity raises `QuarantineError`, which can never be retried |
| INV-5 | `COMPLETED` is reachable only from `CREDS_SENT` |
| INV-6 | Only `config.py` reads the environment |
| INV-7 | No mail is sent twice. A stored Gmail **message id** is the only proof of sending. Before sending a stored draft, the pipeline asks Gmail whether it still exists: a missing (404) or trashed draft means it was already sent or discarded, so it is not sent again |

The state machine lives in `state.LEGAL`. Two transitions look wrong but are intended:
`KEY_HARVESTED → KEY_HARVESTED` is legal because a resume has to re-read the key, and
`FAILED` never goes back to the account-creation stages.

### 5.4 Three things it handles beyond the main flow

- **IP whitelist requests after onboarding** ("Regarding IP whitelisting" mails): a separate
  table, `whitelist_requests`. It can **never** create an account (`WhitelistPort` exposes only
  `find_account` and `whitelist_on_request`). It is gated by `ALLOW_IP_WHITELIST`, which is
  `0` on the rack.
- **Developer Key sync** (`bin/sync_developer_key.py`): makes ekodb's `developer_key` match
  3scale. reply3 calls it on a production 401. Dry-run by default.
- **Developer Key edges** (`bin/developer_key_edges.py`): read-only. Prints only the key's
  ends for reply3. It takes the cron lock non-blocking and exits 3 if provisioning is running.

### 5.5 Phase 1 API (`eko_provision.api`)

Start it **from `server_creds_share/`**, because it reads `.env` and `state/` relative to the
working directory. Started anywhere else, it shows an empty dashboard and no error.

- `GET /health`: the only unauthenticated route. Reports the token, gates, and unparsed-intake count.
- `POST /api/v1/auth/login`: email + password → JWT. Accounts are created **only** with
  `bin/manage_users.py add <email>`.
- `/api/v1/stats`, `/config`, `/meta`, `/requests[/{code}]`, `/activity`, `/intake`,
  `/whitelist-requests`, `/runs`, `POST /requests/{code}/revive`, `POST /intake/{id}/resolve`.
- No response ever carries a secret, a fingerprint, a draft id or a message id.
- Binding to a non-loopback host with an empty `JWT_SECRET` is refused at startup.

---

## 6. reply3: `server_issue_reply3` (ticket diagnosis and auto-reply)

**Authority:** `server_issue_reply3/CLAUDE.md` (read the "Hard rules" and "Gates" sections),
then `README.md` and `ARCHITECTURE.md`. `REMAINING_WORK.md` is marked **historical**.

### 6.1 The pipeline

```
Partner thread (Gmail)
  → attachments → OCR (Groq vision, content-hash cache, images ≥ 320×160 only)
  → evidence extraction (cURL / HTTP / JSON / console dumps / prose), each value tagged with its source
  ══════ determinism boundary ══════
  → skip gates: internal notice · already answered · not an API ticket · no request · duplicate
  → environment: staging vs production, worked out from the request itself
  → partner resolution (production): CSP code → MySQL / provisioning ledger / 3scale edges
  → rules: URL · endpoint · method · credentials · headers · payload · response · sequence
     (every rule runs; no rule suppresses another; output is byte-identical for the same input)
  → original + corrected cURL, built in Python
  → LLM: wording only, then a fact guard, then the outbound validator
  ══════ send sequence ══════
  → recipient (envelope headers only, reply-all, never Reply-To/Bcc)
  → sendgate.should_send → ONE deterministic decision with a named reason
  → claim committed in SQLite BEFORE the Gmail call (no duplicates, even after a crash)
  → send_reply → record the provider's message id
```

Environments: **staging/UAT** `https://staging.eko.in:25004/ekoapi/v3` (fixed shared
credentials, compared exactly) and **production** `https://api.eko.in:25002/ekoicici/v3`
(per-partner credentials, checked by fingerprint or edges; reply3 never holds the actual key).

### 6.2 The hard rules (owner standing orders)

1. **Sending is confined.** There is one provider method (`send_reply`) with four named call
   sites, plus `send_internal` for staff notices. `tests/unit/test_send_boundary.py` reads the
   AST and fails if a fifth call site appears. `gmail.compose` and drafts are forbidden.
2. **The LLM never decides whether to send.** It only words findings that are already
   verified. Its output is checked by the fact guard and by `app/drafting/outbound.py`.
3. **Never reply when the problem or the fix is ours** (`refused_our_end`). Only a human can
   override this, with `--allow-our-end`.
4. **Diagnosis is deterministic.** `app/diagnosis/` cannot import an LLM, OCR, email, HTTP,
   sqlite or a clock (`test_import_boundary.py`).
5. **The documentation (the pinned eps bundle) is the only source of truth** for what partners
   are told. The reviewed exceptions in `config/endpoint_field_values.json` are stamped
   `BUSINESS_RULE`.
6. **Never show partners the HMAC formula**; give them literal values.
7. **No secret** in committed files, logs or prompts.
8. **Calling EPS ourselves** happens only for endpoints in `config/execution_policy.json` with
   FREE + side-effect NONE + `reviewed: true`, and only when the run is armed.

### 6.3 The four send paths plus internal notices

| Call site | What it sends | Extra switch (always **and** `SEND_REPLIES`) |
|---|---|---|
| `_send_authorised` | The diagnosis reply; also the "key fixed, please retry" mail and composed answers | — / `SEND_COMPOSED_ANSWERS` |
| `_ask_for_information` | Asks for missing information (states no findings) | `SEND_INFORMATION_REQUESTS` |
| `_answer_documented_question` | Template documentation answer, no model on the path | `SEND_DOC_ANSWERS` |
| `_send_holding_reply` | A fixed "we've received your email" text after 24h, threads under 72h old | `SEND_HOLDING_REPLIES` |
| `send_internal` (staff only) | "A partner got no reply": problem, findings, whether to check our logs, the partner's own values | `SEND_ESCALATIONS` |

### 6.4 Outcomes (what you'll see in `runs.log` and on the dashboard)

- **`skipped_*`**: nothing to do (already answered, not an API ticket, duplicate, our own notice).
- **`refused_*`**: the drafter declined (environment unknown, our end, foreign credential,
  multiple calls, unexplained response, production profile mismatch).
- **`withheld_*`**: a reply exists but the send gate stopped it. There are about 25 reasons
  (not armed, partner unresolved, nothing to correct, endpoint unplaced, repeat reply, fact
  guard, …). They are generated from the `SendDecision` enum, and each has a plain-English
  sentence in `app/observability/runlog.py::MEANINGS`.
- **`sent`**, **`send_failed`** (safe to retry once) and **`send_result_unknown`** (**never**
  retried; a human must check).

`refused` and `withheld` are **normal and frequent**: they mean the system declined to guess.
The dashboard shows them in gold, not red, on purpose.

### 6.5 Logs

| File | Audience |
|---|---|
| `data/logs/runs.log` | Operators. One readable block per ticket: outcome, why, rules fired, send decision, message id. Rotates itself |
| `data/logs/pipeline.log` | JSON events plus tracebacks. Needs logrotate |
| `data/logs/cron.log` | stdout summary and exit code (0 ok, 2 not configured, 3 dependency down) |

### 6.6 The composer (Claude + eps MCP)

For threads the rule engine can't prove anything about (environment unknown, endpoint
unplaced, no request, and similar), Claude reads the **masked** mail and returns pointers
into the pinned eps MCP docs. It never writes free text the partner sees. `grounding.check`
verifies every quote word for word, and one bad quote holds back the whole answer.
`render` writes all the prose itself. The model can only make the bot *quieter*.

Requirements: `claude login` (a subscription seat) on the machine that runs it, and the MCP
package version must match `knowledge/eps_bundle.json`. `--health` checks both.
Config: `CLAUDE_COMMAND`, `CLAUDE_CONFIG_DIR`, `CLAUDE_MODEL`. The rule is Sonnet at medium effort.

### 6.7 Config files that change verdicts (`server_issue_reply3/config/`)

| File | Notes |
|---|---|
| `execution_policy.json` | Which EPS endpoints reply3 may call itself. Inert until `reviewed: true` |
| `endpoint_field_values.json` | Hand-written known accepted/refused values (e.g. `modelname: MANTRA` is accepted) |
| `field_expectations.json` | Derived by script, then reviewed **entry by entry** |
| `path_aliases.json` | Retired paths → documented ones. Consulted last |
| `business_rules.json` | EPS facts whose only citation was the deleted Integration Guide (ports 25002/25004, wadh, …) |
| `service_advisories.json` | Short-lived, hand-edited "known outage" entries (can set `our_end`) |
| `production_status_codes.json` | Fallback meanings for production status codes |

The docs bundle is **eps 0.1.33**. Upgrading it means reading the diff, and it re-diagnoses
every thread once.

### 6.8 reply3 operator API (`:8093`)

An optional `api` extra (`pip install -e '.[api]'`) that the pipeline never imports. Routes:
`/health`, `/api/v1/{meta,config,stats,threads,threads/waiting,threads/{id},sends,sends/backlog,endpoints,runs,runs/status,runs/log,log-checks}`,
`POST /threads/{id}/reviews` (mark a sent reply right or wrong), `POST /log-checks/{id}`.

Two numbers people misread:
- `/stats.threads_processed` counts **decision rows**, not threads. Use `threads_seen` and
  `threads_answered/asked/not_answered`.
- "Needs a human" is **one number**, `needs_a_human_threads` (a de-duplicated union). Never add
  `send_backlog` to `waiting_on_a_human`, because they overlap.

---

## 7. The dashboard: `client/`

React 18 + Vite + TanStack Query + react-router. Node 20+, **npm** (there is no pnpm on this machine).

| Route | Backend | Screen |
|---|---|---|
| `/` | both | Operations board: two columns that share no hook, so numbers from the two services are never added together |
| `/queue` | both | "Needs a person", one tab per service |
| `/provisioning`, `/requests`, `/activity` | Phase 1 | Board, request list (+ detail), transitions feed |
| `/replies`, `/replies/topics`, `/replies/log`, `/replies/logs` | reply3 | Report, issue topics, decision log, threads whose server logs we should read |
| `/endpoints` | reply3 | The documented EPS endpoints |
| `/about`, `/settings` | — | |

- Backend URLs: `VITE_API_BASE_URL` (Phase 1) and `VITE_REPLY3_API_BASE_URL` (reply3). Each
  service is probed separately, and if one is down only its rail icons disappear.
- `src/api/schema.provision.d.ts` and `schema.reply3.d.ts` are **generated**. Regenerate them
  with `npm run gen:api` against running backends; never hand-edit them.
  `schema.provision.d.ts` is stale: it still lists dead `/corpus` paths.
- `npm run check:tokens` fails on a literal colour outside `design/`.
- `domain/outcomes.ts` maps outcomes to colours; `features/Reply3RunPanel.tsx` is the gated run trigger.
- Deploy: `node scripts/deploy_rack.mjs` (plan) / `--deploy`. It needs **key-based SSH**
  (rsync), and it writes only `client/dist` on the rack.

---

## 8. Infrastructure: the rack, ports, cron

**The rack** is a shared Linux box. Host, port, user and password are in `RACK_*` keys in
`server_creds_share/.env`. `scripts/rack_connect.py` checks the connection read-only.
Other teams' automations live on the same box (Fino DMT, SBI/Axis statements under
`/home/deploy/login_automation/`). **They are off limits.**

| What | Where on the rack |
|---|---|
| Phase 1 code | `/home/sourya/redhat_api_automation/server_creds_share` (check `RACK_DIR` in `.env`) |
| reply3 code | `/home/sourya/redhat_api_automation/server_issue_reply3` |
| Dashboard static files | `/home/sourya/redhat_api_automation/client/dist` (`RACK_DASHBOARD_DIR`) |

| Port (rack) | Service |
|---|---|
| 8080 | nginx (not ours). Proxies `/redhat-dashboard/` → 4173, `/redhat-api/` → 8091 |
| 8091 | Phase 1 API (`nohup uvicorn …`) |
| 8093 | reply3 API. **As of 2026-09-18 it was not wired** (no `api` extra in the venv, no nginx location, not in the watchdog). Check the current state |
| 4173 | `python3 -m http.server` serving `client/dist`, started `@reboot` and kept alive by `redhat_watchdog.sh` |
| 8092 | Dead reply2 corpus. The watchdog entry and nginx location can be removed |

**Phase 1 cron** (IST, `flock` prevents overlapping runs):
```cron
CRON_TZ=Asia/Kolkata
0,15,30,45 9-18 * * * cd /home/sourya/redhat_api_automation/server_creds_share && flock -n .cron.lock .venv/bin/python -m eko_provision.cli run-once >> logs/cron.log 2>&1
0 19 * * * cd /home/sourya/redhat_api_automation/server_creds_share && flock -n .cron.lock .venv/bin/python -m eko_provision.cli run-once >> logs/cron.log 2>&1
```
Use `run-once`, **never `watch`**: `watch` loops forever and keeps retrying a rejected 3scale login.

**reply3 schedule:** the entry point is `scripts/cron_run.sh` (suggested: `*/30 9-19 * * *`).
`deploy/local.crontab` and the launchd plist are **not installed** on the Mac. Git history
shows reply3 running on the rack (Claude CLI path fixes, rack replays). **On handover, run
`crontab -l` on the rack and `run_pipeline.py --health` there** to confirm the schedule and
which send switches are armed.

The rack runs Python 3.12; local venvs are 3.14. `HEADED` must be `0` on the rack because it has no display.

Both crons share **one Gmail mailbox and one API quota**.

---

## 9. Accounts and secrets you need access to

None of these values are in the repo, and they must never be committed. Get them from the
current owner. `.env.example` in each package lists every key without values
(`test_config_consistency.py` keeps it complete).

| Credential | Used by | Notes |
|---|---|---|
| Gmail OAuth client + token for **eps.support@** | both | Phase 1: `bin/build_gmail_token.py`; reply3: `scripts/gmail_authorize.py`. Needs a browser; mint on a Mac and SFTP the token to the rack |
| Gmail token for **do.not.reply@** | Phase 1 | `bin/build_gmail_token.py --credentials-sender`, Cloud project `eko-cred-share` |
| 3scale admin login | Phase 1 (and the reply3 subprocess) | Shared production admin account |
| SSH bastion + internal host passwords | both | Two hops to MySQL |
| MySQL user/password for `ekodb_icici` | both | Read-only (`MYSQL_READ_ONLY=1`). Quote the value in `.env` if it contains `#` |
| QueryGate (`ALLOW_DEVELOPER_KEY_WRITE`) | Phase 1 key sync | The only DB write path |
| Groq API key | reply3 OCR | |
| Claude subscription seat (`claude login`) | reply3 rewrite + composer | API-key env vars are deliberately stripped |
| `JWT_SECRET` | both APIs | The same value on both |
| Dashboard user accounts | both APIs | `bin/manage_users.py add <email>` (Phase 1), `scripts/manage_users.py` (reply3) |
| Rack SSH | deploys | `RACK_*` in `.env` |

**OAuth gotchas (they have taken production down before):**
- Never pass `scopes=` to `Credentials.from_authorized_user_file`. That breaks every refresh with `invalid_scope`.
- **A refresh token cannot gain a scope it wasn't minted with.** A token without `gmail.send`
  reads mail fine and then fails at the send, so you have to re-run consent.
- Phase 1 scopes: `readonly` + `compose` + `send`. reply3: `readonly` + `send` only (no `compose`, no `modify`).

---

## 10. Local setup and everyday commands

```bash
# ── server_creds_share ───────────────────────────────────────────────
cd server_creds_share
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python -r requirements.txt -e .
uv pip install --python .venv/bin/python types-paramiko types-PyMySQL
.venv/bin/playwright install chromium
cp .env.example .env            # fill in; keep all gates at 0 locally

.venv/bin/python -m pytest                       # ~1,290 tests, all offline
.venv/bin/python -m mypy src bin scripts         # strict
.venv/bin/python -m ruff check .
.venv/bin/python -m eko_provision.cli dry-run --latest     # resolve everything, create nothing
.venv/bin/python -m eko_provision.cli status [--csp-code <code>]
.venv/bin/python bin/preflight.py --csp-code <code>        # read-only DB path check
.venv/bin/uvicorn eko_provision.api:app --host 127.0.0.1 --port 8080

# ── server_issue_reply3 ──────────────────────────────────────────────
cd server_issue_reply3
python3 -m venv .venv && .venv/bin/pip install -e '.[dev,api,partner-db]'
cp .env.example .env            # SEND_REPLIES=0 locally

.venv/bin/python -m pytest -q                    # ~3,240 tests, all offline
.venv/bin/ruff check app tests scripts
.venv/bin/python scripts/diagnose_file.py samples/example_thread.txt   # no network at all
.venv/bin/python scripts/run_pipeline.py --inbox samples --no-state    # saved mail, never Gmail
.venv/bin/python scripts/run_pipeline.py --health                      # arming + send backlog
.venv/bin/python scripts/run_pipeline.py                               # dry unless SEND_REPLIES=1
.venv/bin/python scripts/run_pipeline.py --thread <id>                 # one ticket
.venv/bin/python scripts/serve_api.py                                  # :8093
GOLDEN_REGENERATE=1 .venv/bin/python -m pytest tests/golden -q         # after a deliberate rule change

# ── client ───────────────────────────────────────────────────────────
cd client && npm install
npm run dev          # :5173
npm run verify       # tokens check → tsc + build → vitest
```

All Python tests run offline. Every external system is behind a port or protocol and is
faked in tests. If you add a network call, put it behind a protocol first.

To point the dashboard at real reply3 data without editing `.env`:
```bash
cd server_issue_reply3 && API_CORS_ORIGINS=http://localhost:5200 API_PORT=8095 \
  .venv/bin/python -m uvicorn --factory app.api.factory:create_app --port 8095
cd client && VITE_REPLY3_API_BASE_URL=http://127.0.0.1:8095 npx vite --port 5200
```

---

## 11. Runbook: common operational tasks

| Situation | What to do |
|---|---|
| **Is Phase 1 healthy?** | `curl :8091/health` on the rack; `tail logs/cron.log`; `cli status` (exits 1 while any intake row needs a human) |
| **An approval mail wasn't processed** | `cli status` → look for `unparsed`/`quarantined` intake rows. Fix the parser, or handle it by hand and then run `cli intake-resolve <message-id> --note "…"` (one at a time; there is deliberately no `--all`) |
| **A request is QUARANTINED** | `cli status --csp-code <code>` shows the reason and full history. Quarantine is final by design; fix the data and decide manually |
| **A request is PARKED** | It ran out of attempts. Fix the cause, then `cli revive --csp-code <code>` (or `POST /requests/{code}/revive`), which moves `PARKED → FAILED` for the next run |
| **A gate was off and drafts piled up / someone sent by hand** | `scripts/reconcile_sent.py --csp-code <code>` (report), then `--write` to record the real Gmail message ids. That stops a resume from sending twice |
| **Test that sending works** | `scripts/send_test_mail.py --to <you>@eko.co.in --send` (refuses non-eko recipients); `--check-sender` checks the do.not.reply mailbox |
| **A partner asks to whitelist an IP later** | `bin/whitelist_ip.py --message <id>` (dry run) or `--csp-code <code>` to view the current filters |
| **A production 401 that looks like a key mismatch** | `bin/sync_developer_key.py` (dry run, then `--write`). It refuses unless exactly one 3scale account matches |
| **Gmail token errors** | See §9. Re-mint on a Mac with a browser and SFTP to the rack |
| **MySQL `Access denied`** | Check quoting of `#` in `.env`. "Bastion refused to forward" → `DB_TRANSPORT=shell` (Phase 1 only) |
| **reply3: why didn't partner X get a reply?** | `grep <thread-id> data/logs/runs.log`: the outcome code and its sentence explain it. On the dashboard: `/replies/log` or `/queue` |
| **reply3 send backlog** | `run_pipeline.py --health`. Each AMBIGUOUS/IN_PROGRESS row is a partner who may or may not have received mail, so check Gmail Sent before doing anything |
| **Deploy Phase 1** | `scripts/deploy_rack.py` (plan) → `--deploy` (code only). Then run `preflight.py` on the rack, since the network path differs from a laptop |
| **Deploy dashboard** | `cd client && node scripts/deploy_rack.mjs --deploy` (runs verify first) |

---

## 12. Owner decisions you must not undo

Each of these looks like a bug or an oversight and isn't. All are recorded in the package
CLAUDE.md files with dates and reasons.

- **Direct sending** (reversed from draft-only): Phase 1 on 2026-08-05, reply3 on 2026-09-09.
  An older note saying "never send" is out of date.
- **All three Phase 1 gates are `1` on the rack, permanently** (2026-08-18).
- **First credential address wins** when the mail lists two (settled 2026-08-09; changing it needs the owner to say so directly).
- **The subject-parse rule stays strict.** A two-token subject never yields a partner name;
  relaxing it once created the username `Re.Request`.
- **`refused`/`withheld` are gold, not red**, on the dashboard.
- **Port 25004 / 25002 are business rules**, not documentation. A staging URL with *no* port is not a fault (the cert on 25004 expired).
- **v1/v2 are still live in production.** The API-version finding is `LIKELY` there and `CONFIRMED` on staging.
- **`modelname: "MANTRA"` is accepted.** Don't "fix" it.
- **`user_key_edges` stays at 9 characters**; a test fails if you widen it.
- **The Integration-Guide layer in reply3 was deleted on purpose** (2026-09-21). The eps MCP
  bundle is the only docs source. Don't re-add it, and don't give the composer a non-MCP source.
- **Escalation notices carry the partner's credentials in full**, on purpose (staff search logs
  with them; delivery is internal only and the body is never stored).
- **No frontend in a backend package.** The dashboard is built only in `client/`.

---

## 13. Known issues and open work

**Security items to raise first:**
- **BUGS.md C4: a real operator's live password was committed to the repo.** Rotation (and
  history cleanup) is an open owner decision. Do this early.
- BUGS.md H5/H6, M11, M13: shared `JWT_SECRET` with no revocation; `--with-secrets` still
  overwrites the rack `.env`; empty `JWT_SECRET` is the default; `/docs` is unauthenticated
  and on by default.

**Other open items in `BUGS.md`** (the status block at the top is the index): C1(c) fact-guard
negation (pinned as a strict xfail), M5 transient retry counter, M7 ask-path routing, M8
long-thread topic bleed, M11, M13, the import-boundary evasions, and the §Cleanup list.
Note that BUGS.md's "local commits, not pushed" line is from 2026-09-23. `main` is now in
sync with `origin/main`.

**Functional gaps:**
- reply3's operator API on the rack (`:8093`) was not wired as of 2026-09-18 (see §8), so the
  dashboard's reply screens show "not answering" there unless that has since been done.
- Two Phase 1 gaps that were left open on purpose: the provisioning-path IP whitelist is
  ungated, and two sent messages share one `cspid:` for CSPs 38430001, 43880001, 42290001
  and 42470001 (left NULL by reconcile).
- reply3: the corrected command is built from the rules that fired, not the full endpoint
  contract (partly closed by H3). A reply-review loop exists (`POST /threads/{id}/reviews`),
  but most sent replies haven't been reviewed yet, so measuring reply accuracy is the
  biggest gap.
- Two `execution_policy.json` entries (`bbps/bill`, `mobile/otp/validate-token`) are still `UNKNOWN` and await review.
- The PPI endpoints were removed from the docs bundle (0.1.33), so PPI tickets now go to staff.

**Stale docs to know about:** the root `README.md` (pre-split), `server_issue_reply3/REMAINING_WORK.md`
(historical), test counts in the CLAUDE.md files (actual today: ~1,286 Phase 1, ~3,236
reply3), and `schema.provision.d.ts`'s corpus paths.

---

## 14. Where to read more

| Question | Read |
|---|---|
| Anything about Phase 1 behaviour, incidents, the 3scale DOM, redaction | `server_creds_share/CLAUDE.md` (the authority) |
| Phase 1 setup, API, troubleshooting | `server_creds_share/README.md` |
| reply3 rules, gates, why each design choice was made | `server_issue_reply3/CLAUDE.md` (the authority, especially "Things that cost real time — do not undo") |
| reply3 design | `server_issue_reply3/ARCHITECTURE.md`, `PRODUCTION_DIAGNOSIS_CASES.md` |
| Dashboard | `client/README.md`, `docs/DASHBOARD_CONTEXT.md` |
| Known bugs, with repro steps | `BUGS.md` |
| Why a specific line exists | `git log --follow -p <file>`. Commit messages carry the reasoning and deploy notes |
| Pre-split history | `git show 3f3eeea:CLAUDE.md`; Phase 1 plan: `git show 4bb1390:docs/PLAN.md` |
| EPS API facts | The `eps` MCP (`@ekoindia/eps-context-mcp`), pinned version in `server_issue_reply3/knowledge/eps_bundle.json` |

---

## 15. Handover checklist

**Access**
- [ ] Push access to `sourya-07/redhat-api-automation`
- [ ] Rack SSH (and ideally an SSH key, so `client` deploys can use rsync)
- [ ] Copies of both packages' `.env` (local versions with gates at `0`) and `.secrets/` tokens, handed over through a secure channel
- [ ] 3scale admin, MySQL/bastion, Groq, Google Cloud OAuth projects (eps.support and `eko-cred-share`)
- [ ] A Claude subscription seat for the rack's CLI (reply3 composer and rewrite)
- [ ] A dashboard login on both APIs (`manage_users.py add`)

**Configuration to update for the new owner**
- [ ] `ESCALATION_RECIPIENTS` in reply3's `.env` (staff notices currently go to the previous owners)
- [ ] Any cron `MAILTO`, watchdog or alert that points at the outgoing owner

**Walk-through together**
- [ ] Run both test suites and `npm run verify` locally
- [ ] `cli dry-run --latest` (Phase 1) and `diagnose_file.py samples/…` (reply3)
- [ ] On the rack: `crontab -l`, `/health` on 8091, `run_pipeline.py --health`, tail all three reply3 logs and `logs/cron.log`
- [ ] Confirm which reply3 send switches are armed on the rack, and write it down
- [ ] Do one code-only deploy together
- [ ] Go through the open security items in §13, starting with C4
