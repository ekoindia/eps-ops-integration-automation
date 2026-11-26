# Eko API Credential Provisioning Agent

Turns an onboarding-approval email into **live Eko API credentials emailed to the partner**, plus a
reply-all on the onboarding thread.

```
INGEST → PARSE → DB_LOOKUP → PROVISION (3scale) → WHITELIST → HARVEST
       → COMPOSE → CREDS_SENT → COMPLETED
```

**Sending is gated on `ALLOW_EMAIL_SEND`, which defaults to `0`.** With it off both outputs are Gmail
*drafts* and a human presses Send — the original design. The owner reversed that on 2026-08-05; the
gate is what keeps a bad parse from reaching a partner while somebody is debugging. **It is `1` on
the rack since 2026-08-18, so the cron sends: no drafts, no human step.**

---

## Status

| Stage | State |
|---|---|
| Config, errors, redaction, logging, models, state store | ✅ |
| Password generator, authenticator decoder, email templates | ✅ |
| Approval-mail parser, reply-all builder | ✅ |
| DB layer (double-hop SSH → MySQL) | ✅ verified against production |
| Gmail adapter (auth, reader, drafts) | ✅ |
| Pipeline, CLI, FastAPI | ✅ |
| **3scale browser layer** | 🟡 `LoginPage` only — needs a DOM capture session |

So `dry-run` works end to end today. A full `run-once` fails with a clear message until the
browser layer lands.

---

## Setup

Requires Python 3.11+ (3.13 recommended — 3.14 still has patchy wheel coverage for pandas and
Playwright).

```bash
cd redhat-api-automation
uv venv --python 3.13 .venv          # or: python3.13 -m venv .venv
uv pip install --python .venv/bin/python -r requirements.txt
uv pip install --python .venv/bin/python -e .
.venv/bin/playwright install chromium
cp .env.example .env                 # then fill it in
```

### Configuration

Every setting lives in `.env`; nothing is hardcoded (INV-6). `.env.example` documents all 51 keys.
The ones you must supply:

| Key | Where it comes from |
|---|---|
| `GMAIL_CLIENT_ID` / `GMAIL_CLIENT_SECRET` | A **Desktop app** OAuth client in Google Cloud Console, with the Gmail API enabled. The ID ends `.apps.googleusercontent.com`; the secret starts `GOCSPX-`. |
| `SSH_BASTION_PASSWORD` | The password for `ssh deploy@<bastion> -p 22022`. |
| `SSH_INTERNAL_PASSWORD` | The password for the second hop to the MySQL host. |
| `MYSQL_PASSWORD` | The value after `-p` in `mysql -u deploy -p'…' ekodb_icici`. **Quote it in `.env`** if it contains `#`. |
| `THREESCALE_USERNAME` / `THREESCALE_PASSWORD` | Your 3scale admin portal login. |

Two gates default to **off**, and they are the only irreversible actions in the whole system:

```dotenv
ALLOW_ACCOUNT_CREATION=0     # submits "Add an account" — creates a real partner account
ALLOW_APPLICATION_ACCEPT=0   # clicks Accept, taking an application live
```

Leave both at `0` for development, dry runs, and DOM capture. The portal can be read freely with
them off. Set to `1` only for a deliberate, watched live run.

### Gmail consent (once)

```bash
.venv/bin/python bin/build_gmail_token.py            # opens a browser
.venv/bin/python bin/build_gmail_token.py --console  # headless box: paste a code back
```

Scopes requested are `gmail.readonly` and `gmail.compose` — **never `gmail.send`**. Because a
refresh token is bound to the scopes it was minted with, the resulting credential *physically
cannot* send mail. That is what makes "no email is ever sent" enforced by Google rather than by our
own restraint. The script refuses to save a token if Google grants `gmail.send` anyway.

Production only ever *refreshes* this token, so a cron run can never hang on a consent screen.

---

## Running

```bash
# resolve everything against real data, render both drafts, create nothing
.venv/bin/python -m eko_provision.cli dry-run --latest
.venv/bin/python -m eko_provision.cli dry-run --message-id <gmail-message-id>

# one poll cycle
.venv/bin/python -m eko_provision.cli run-once

# poll forever
.venv/bin/python -m eko_provision.cli watch --interval 300

# re-process one message
.venv/bin/python -m eko_provision.cli replay --message-id <id>

# inspect the state store
.venv/bin/python -m eko_provision.cli status
.venv/bin/python -m eko_provision.cli status --csp-code 37728001
```

`dry-run` prints a fully-resolved plan with every credential masked — derived username,
organisation name, Initiator ID, and a preview of both drafts. Nothing is created.

### Preflight

Before trusting a live run — and again after every deploy, because the rack reaches the bastion
over a different network path than a laptop does:

```bash
.venv/bin/python bin/preflight.py                      # transport + schema
.venv/bin/python bin/preflight.py --csp-code 37728001  # resolve one real partner too
```

Read-only. Reports shapes and lengths, never values, so its output is safe to paste into a ticket.

### API

**Start it from the repo root** — the app reads `.env` and `state/` relative to the working
directory, so starting it from anywhere else gives you an empty dashboard and no error. (`server/`
was flattened away when this became its own repo; an older command with `cd server` in it is from
before the split.)

```bash
.venv/bin/uvicorn eko_provision.api:app --host 127.0.0.1 --port 8080   # 8091 on the rack
```

Then open <http://127.0.0.1:8080/docs> for the interactive schema, or check it is alive with:

```bash
curl -s http://127.0.0.1:8080/health | python -m json.tool
```

While building the dashboard, `--reload` restarts on every code change:

```bash
.venv/bin/uvicorn eko_provision.api:app --host 127.0.0.1 --port 8080 --reload
```

On the rack use **8091** — nginx owns 8080 there, and uvicorn otherwise dies with
`[Errno 98] address already in use`:

```bash
cd /home/sourya/redhat_api_automation
nohup .venv/bin/uvicorn eko_provision.api:app --host 127.0.0.1 --port 8091 \
      >> logs/api.log 2>&1 &
```

**Before a dashboard on another port can call it**, put these two in `.env` and restart:

```dotenv
JWT_SECRET=<paste the output of the command below>
API_CORS_ORIGINS=http://localhost:5173
```

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"   # generate the secret
```

Then add an account — this is the only thing that creates the accounts database, and it
prompts rather than taking the password as an argument:

```bash
bin/manage_users.py add someone@eko.co.in
bin/manage_users.py list
```

Every call then carries a token from the login route:

```bash
TOKEN=$(curl -s -X POST http://127.0.0.1:8080/api/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"someone@eko.co.in","password":"..."}' | python -c 'import json,sys; print(json.load(sys.stdin)["access_token"])')
curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8080/api/v1/stats | python -m json.tool
```

Open `/docs` for the full schema. The surface, in groups:

| | |
|---|---|
| `GET /health` | token present, gates open or shut, dry-run mode. **Needs no authentication**, along with `POST /api/v1/auth/login`. |
| `GET /api/v1/stats` · `/config` · `/meta` | the dashboard summary, the non-secret configuration, and what every stage means |
| `GET /api/v1/requests` | paginated and filtered — `?stage=` (repeatable), `?q=`, `?has_error=`, `?sort=`, `?page=`, `?page_size=` |
| `GET /api/v1/requests/{code}` | detail with the transitions log; `/transitions` and `/whitelist-requests` alongside |
| `POST /api/v1/requests/{code}/revive` | the `cli revive` action: `PARKED` → `FAILED`. Runs nothing. |
| `GET /api/v1/activity` | the transitions feed across every request |
| `GET /api/v1/intake` | the ledger; `?needs_human=true` is the work queue, oldest first |
| `POST /api/v1/intake/{id}/resolve` | clear one unreadable mail by hand |
| `GET /api/v1/whitelist-requests` | IPs that arrived after onboarding. Read-only — adding a filter is an access-control change and lives in `bin/whitelist_ip.py` |
| `POST /api/v1/runs` | start a run in the background. **Gated on `API_ALLOW_RUN_TRIGGER`, default `0`** |
| `GET /api/v1/runs` · `/status` · `/{id}` | what has been triggered, and whether the run lock is held |
| `POST /api/v1/auth/login` | email + password → a bearer token. The one route that cannot require the thing it issues |
| `GET /api/v1/auth/me` | which account the presented token belongs to |
| `GET /requests` · `POST /run` | the pre-dashboard routes. Deprecated, still working, now behind authentication |

**Authentication is a bearer token, since 2026-09-21.** `POST /api/v1/auth/login` takes an email
and password, checks them against the `users` table in `AUTH_DB_PATH`, and returns a JWT signed
with `JWT_SECRET`; every other route wants it back as `Authorization: Bearer <token>`. The old
shared `X-API-Key` header is **no longer read at all** — a caller still sending one gets the same
401 as a caller sending nothing.

The diagnosis service verifies tokens with the **same** `JWT_SECRET`, so one login covers the whole
dashboard and rotating the secret signs everybody out of both at once.

Leaving `JWT_SECRET` empty disables authentication, which is correct for a loopback bind behind a
reverse proxy — but a **non-loopback `API_HOST` with no secret is refused at startup**, because
that combination serves every partner's provisioning state to whoever can reach the port. Set
`API_CORS_ORIGINS` (comma-separated, no `*`) if the dashboard is served from another origin.

Passwords are PBKDF2-HMAC-SHA256 at 600k iterations with a per-row salt, and the iteration count
travels with each hash so raising it later does not invalidate anybody. No JWT or password library
is installed: `hmac`, `hashlib` and `base64` are all a signed token needs, and the sibling
deployment has to run the identical code with `dependencies = []`.

**One switch worth knowing before you wire a button to it.** `POST /api/v1/runs` starts the same
run cron starts — on the rack that creates a 3scale account and mails a live partner — so it needs
`API_ALLOW_RUN_TRIGGER=1`.

No response body carries a secret, a fingerprint, a draft id or a Gmail message id. The
`/api/v1/corpus/*` tree moved to `server_issue_reply` at the 2026-08-17 split and answers on `:8092`
there; nothing on this API serves it.

---

## How it works

### Where each value comes from

This is the part most worth understanding, because the specification and reality disagree.

| Value | Source |
|---|---|
| CSP code | the mail (`EKO id` / `Eko Code`, or the subject's trailing `_` token) |
| Credential recipient | the mail (`Mail ID for Credential`) |
| 3scale username | the mail — first two words of the subject's partner name → `SHARVIN.GAURAV` |
| Organisation name | the mail (`Organization Name`) |
| **Initiator ID** | the **DB** — `ekocsp.CellNumber` |
| **Authenticator Key** | the **DB** — `serviceproviderauthenticator.password`, base64-decoded locally to a UUID |
| **Developer Key** | **3scale** — the application's User Key |

Identity comes from the mail because the two sources genuinely disagree in production: for CSPCode
`41520001` the subject names `RAMANA SURESH BABU` (the proprietor) while `DisplayName` says
`CORVEL SERVICES` (the trading name). A difference is logged at WARNING and never blocks.

### Confirmed schema

Three of the specification's column names were wrong. Verified against the live database:

| Spec said | Actually is | Note |
|---|---|---|
| `cspcode` | `CSPCode` `char(16)` | textual, so lettered ids are storable |
| `cell` | **`CellNumber`** `char(13)` | the spec's name does not exist |
| `password` | `password` **`tinyblob`** | PyMySQL returns **bytes**, not `str` |

`serviceproviderauthenticator.service_provider` is unique (38,826 / 38,826), so query 2 expects
exactly one row. About 1.6% of `ekocsp` rows have an empty `CellNumber`, and some `DisplayName`
values are bare phone numbers — both quarantine cleanly.

### The invariants

| | |
|---|---|
| **INV-1** | *Reversed 2026-08-05.* Email is sent, but only behind `ALLOW_EMAIL_SEND`, checked one line before the call. AST scans keep `send_draft` confined to three files, require the gate check to lexically precede every send, and forbid `messages().send()` outright — sending only ever promotes an existing draft. |
| **INV-2** | Exactly once per CSP code. `csp_code` is the SQLite PRIMARY KEY; the transition table makes the account-creation stages unreachable on retry; and the 3scale listing search is the authoritative gate, since a lost state file must not permit a duplicate. |
| **INV-3** | No secret is logged, printed, or written to an artifact. Central redactor with literal registration plus shape patterns; `SecretStr` on every credential; Playwright traces are deleted rather than shipped unscrubbed. |
| **INV-4** | Fail closed. Any ambiguity raises `QuarantineError`, which is permanently non-retryable and parks the request for a human. Nothing is ever defaulted or guessed. |
| **INV-5** | Atomic completion. `COMPLETED` is reachable only from `CREDS_SENT`, so a request cannot be marked done before both mails exist. |
| **INV-6** | All config from `.env`. Only `config.py` reads the environment, asserted by test. |
| **INV-7** | No mail is sent twice. `CREDS_SENT → CREDS_SENT` is absent from the transition table, `FAILED` cannot fan back to it, and a recorded message id — not a draft id — is the only proof of send. Since 2026-08-18 the *absence* of a message id is no longer read as "safe to send" either: `drafts.send` consumes a draft, so before sending an already-recorded draft the pipeline asks Gmail whether it is still there. A draft that has vanished, or been trashed, is a mail that already left — it is stamped `*_draft_gone_at` and never sent. |

---

## Development

```bash
.venv/bin/python -m pytest          # 438 tests, no network needed
.venv/bin/python -m mypy src bin    # strict
.venv/bin/python -m ruff check .
```

The whole suite runs offline because every external system is faked at a port boundary —
`GmailPort`, `ProvisioningPort`, and an injected DB factory. Only `bin/preflight.py` and the
capture scripts touch production.

### Layout

```
src/eko_provision/
  config.py         the ONE place that reads os.environ; staged require_*() validation
  errors.py         ProvisionError / ConfigError / QuarantineError / TransientError
  redact.py         the module INV-3 rests on
  logging_setup.py  structured JSON, correlation id = CSP code
  models.py         frozen pydantic models; Stage enum
  state.py          SQLite; PRIMARY KEY and LEGAL transition table
  compose.py        template rendering + the pre-flight assertion
  pipeline.py       stage orchestration, resume, dry-run plan
  cli.py  api.py
  crypto/           password generator, authenticator decoder
  db/               transport (double-hop), mysql_client, vertical_parser
  gmail/            ports, auth, api, reader, parser, reply, drafts
  threescale/       ports, browser, pages/
  templates/        credentials.{txt,html}.j2, reply_all.txt.j2
bin/
  build_gmail_token.py   one-time OAuth consent
  preflight.py           read-only DB path check
  capture_dom.py         guided 3scale DOM capture
  record_3scale.py       playwright codegen wrapper
```

---

## Troubleshooting

**`no Gmail OAuth token at .secrets/gmail_token.json`** — run `bin/build_gmail_token.py`. On the
rack, mint it on your Mac and SFTP the file across; the rack has no browser.

**`access_denied` during consent** — the Cloud project's OAuth consent screen is in Testing mode
and `eps.support@eko.co.in` is not a listed test user. `invalid_scope` means the two Gmail
scopes are not enabled on that project.

**`ALLOW_EMAIL_SEND is on but the stored Gmail token does not carry …/gmail.send`** — the token
predates the direct-send change. A refresh token is permanently bound to the scopes it was minted
with, so no amount of refreshing fixes it: re-run `bin/build_gmail_token.py` interactively and click
Allow. This is checked at startup, before any 3scale work, so the run stops before it half-completes.

**`the Gmail token carries ['…/gmail.modify']`** — a token minted for another project. Mint a fresh
one; this pipeline never modifies or deletes mail and must not hold the capability.

**MySQL `Access denied` with a password you know is right** — check quoting in `.env`. An unquoted
`#` gets read as an inline comment by many parsers and silently truncates the value. Quote it:
`MYSQL_PASSWORD='W6P2v…#…'`.

**`the bastion refused to forward`** — TCP forwarding is disabled. Set `DB_TRANSPORT=shell` to fall
back to `mysql --vertical` over the SSH channel.

**`no ekocsp row for CSPCode 'C7728001'`** — the id in the mail does not exist. Usually a
mistranscribed character; the real code for that partner was `37728001`.

**`refusing to create a 3scale account: ALLOW_ACCOUNT_CREATION is not set`** — working as intended.
That gate is off by default and should stay off until a deliberate live run.

**A quarantined request** — `status --csp-code <code>` shows the reason and the full transition
history. Quarantine is terminal by design: it never auto-retries, because retrying an ambiguity
means guessing at a credential.
