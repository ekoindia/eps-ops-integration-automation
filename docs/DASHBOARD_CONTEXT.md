# Dashboard context

Everything needed to design and build the dashboard for this service without reading the backend.
Field names, enum values and sample payloads are taken from the live OpenAPI schema and the live
SQLite stores on 2026-08-14 — not from memory, and not idealised.

> **Scope, as of 2026-09-18.** This document describes **Phase 1 (provisioning) only**, and its
> §4 "two phases" is out of date: Phase 2 here means the support corpus, which left with the
> reply2 repo, and the screen reading it was removed. The live second backend is
> `server_issue_reply3`, whose own `CLAUDE.md` is the authority for it.
>
> What is still current and still worth reading first: §5's stage lifecycle, §6's failure
> catalogue, and above all **§5's six rules a naive dashboard gets wrong** — `BLOCKED` is not an
> error, `FAILED` and `PARKED` need opposite treatment, a draft is not a delivery. Those shaped
> the reply screens too.
>
> Route names in §13 are stale: the status board is `/provisioning` and `/` is now an operations
> board covering both pipelines. `client/README.md` has the current route table.

Base URL in development: `http://127.0.0.1:8080`. Interactive schema at `/docs`.

---

## 1. What this service actually does

It watches one mailbox for **partner onboarding approvals** and turns each one into live API
credentials, unattended.

The business context: Eko sells API access to financial services — AePS (Aadhaar-enabled payments),
BBPS (bill payments), DMT (money transfer). A "partner" is a company that integrates those APIs.
Before a partner can call the production API they need three values, and getting them used to be a
manual job that took an engineer twenty minutes per partner.

The full flow, in order:

```
1. INGEST      poll Gmail for mail from onboarding.teamsupport@eko.co.in
2. PARSE       read the CSP code and the credential address out of the mail
3. DB_LOOKUP   fetch the partner's Initiator ID + Authenticator Key from MySQL
               (through two SSH hops into an internal network)
4. PROVISION   find the partner's 3scale account, or create one
5. ACCEPT      take their API application Live
6. WHITELIST   add their IP as a Referrer Filter, if the mail carried one
7. HARVEST     read the generated Developer Key off the 3scale page
8. COMPOSE     render two emails
9. SEND        credentials to the partner; reply-all on the onboarding thread
10. COMPLETE   record both message ids as proof
```

**Where each value comes from is deliberately mixed, and it is the most counterintuitive thing here:**

| value | source |
|---|---|
| CSP code | the **mail** (an `Eko Code` line, or the subject's trailing token) |
| credential recipient | the **mail** (`Email for Credentials`) |
| 3scale username | the **mail** — first two words of the partner name — falling back to the **DB** |
| organisation name | the **mail**, then the subject, then the **DB** |
| Initiator ID | the **DB** (`ekocsp.CellNumber` — it is a mobile number) |
| Authenticator Key | the **DB**, base64-decoded locally |
| Developer Key | **3scale**, read off the page after the account exists |

The partner receives an email containing the Developer Key, the Initiator ID and the Authenticator
Key. **Those three values are production credentials.** They are never stored by this service — the
Developer Key is read from 3scale and rendered straight into the email, and the state store keeps
only a one-way fingerprint so drift is detectable.

On the production box this runs on **cron, hourly, 09:00–19:00 IST, every day**. Nobody reads
anything before it goes out.

That single fact should shape the whole UI. **This dashboard is a window onto an unattended process
that does irreversible things.** Its job is not to look busy — it is to answer, at a glance:

1. Is it working right now?
2. Did anything get stuck, and does a human need to do something?
3. What went out, to whom, and when?

There is a second, separate half (Phase 2): a **knowledge base of past support replies** that can
suggest a draft answer to a partner's support email. Read-only, experimental, a different screen.

### The three irreversible acts

Two of the ten steps cannot be undone, and one cannot be recalled:

- **Creating a 3scale account** burns the CSP code. The service is forbidden from ever creating a
  second account for the same partner, so an accidental create leaves an account every future run
  must detect and reuse.
- **Accepting an application** takes it live.
- **Sending the credential mail** cannot be recalled, and it carries production keys.

Each sits behind a config switch. See §8.

---

## 2. Who is looking at this

One or two internal engineers at Eko. Not customers, not partners. They already know what a "CSP
code" is. They are looking at this either

- **at a glance** ("is anything on fire?") — a status board, probably left open on a second monitor; or
- **while investigating** ("why did partner 41930001 not get their keys?") — a detail view where the
  history matters more than the summary.

Design for both. The failure mode to avoid is a handsome summary screen that cannot answer the
second question, so everyone goes back to SSH-ing into the box and reading logs. **The dashboard is
competing with `ssh` + `tail -f`, and that incumbent is very good at the investigation case.**

---

## 3. Vocabulary

| Term | What it means |
|---|---|
| **CSP code** / **Eko code** | The partner's id, e.g. `41930001` or `C7728001`. Alphanumeric, ≥4 chars, at least one digit. **The primary key of everything.** |
| **Request** | One partner going through the pipeline. Exactly one per CSP code, forever. |
| **Stage** | Where a request has got to. 15 possible values; see §5. |
| **Transition** | One stage change with a timestamp and a free-text note. The audit trail. |
| **Attempt** | A failed pass. Counted per request; at the cap the request is frozen. |
| **Intake ledger** | A record of *every* candidate email seen, including unreadable ones. Separate store. |
| **Whitelist request** | A partner emailing later to add an IP, after they were already onboarded. |
| **Gate** | A config switch permitting an irreversible action. Four of them. |
| **Run** | One poll cycle: check mail, process whatever is new. |
| **3scale** | The API gateway product. Accounts and applications live there; it is driven by browser automation, not an API. |
| **Initiator ID** | The partner's registered mobile number. One of the three credentials. |
| **Developer Key** / **User Key** | The API key 3scale generates. Never stored. |
| **Pair** (Phase 2) | One question-and-answer extracted from a past support thread. |
| **Verdict** (Phase 2) | Curation's judgement on whether a past reply may be reused. |

### The single biggest UI constraint

**The API exposes no partner name, company name, or email address for a request.** Not an oversight
— identity lives in the approval mail and in MySQL, and the provisioning store deliberately holds
only the code plus opaque ids. A request row can show `41930001` and nothing friendlier.

Consequences:

- Do not design a table with a "Partner" column expecting a company name. The CSP code **is** the
  identity. Make it large, copyable, and the link target.
- The **only** human-readable text about a partner anywhere in the API is the `subject` and `sender`
  on an intake row (§9.4). Use it there; you cannot use it elsewhere.
- Search means "substring of a CSP code". A search box promising more will disappoint. Label it
  `Find by code` rather than `Search`.

---

## 4. The two phases, and why they are separate screens

| | Phase 1 — provisioning | Phase 2 — support corpus |
|---|---|---|
| status | **live, unattended, sends real credentials** | experimental, read-only, suggests drafts |
| data | a few rows a week | 7,218 past Q/A pairs |
| stakes | a wrong action mails a partner their keys | a wrong suggestion wastes a reader's minute |
| freshness | must be current | a snapshot, rebuilt occasionally |
| endpoints | `/api/v1/requests`, `/intake`, `/runs`, … | `/api/v1/corpus/*` |

Do not blend them into one feed. Phase 1 is an operations console; Phase 2 is a search tool. They
share nothing but the API key.

---

## 5. The stage lifecycle — the heart of the UI

Fetch from `GET /api/v1/meta` rather than hardcoding; the table below is exactly what it returns.

| Stage | rank | terminal | severity | meaning |
|---|---:|---|---|---|
| `NEW` | 0 | no | `pending` | the approval mail has a row and nothing has happened to it yet |
| `PARSED` | 1 | no | `progress` | the mail was read into an approval request |
| `DB_RESOLVED` | 2 | no | `progress` | the Initiator ID and Authenticator Key came back from MySQL |
| `ACCOUNT_CREATED` | 3 | no | `progress` | a new 3scale account was created for this partner |
| `ACCOUNT_REUSED` | 3 | no | `progress` | an existing 3scale account was found and used |
| `APP_ACCEPTED` | 4 | no | `progress` | the application was taken Live |
| `WHITELISTED` | 5 | no | `progress` | the IPs from the mail were added as Referrer Filters |
| `KEY_HARVESTED` | 6 | no | `progress` | the Developer Key was read from 3scale; it is never stored |
| `CREDS_SENT` | 7 | no | `progress` | the credential mail is out of our hands |
| `COMPLETED` | 8 | **yes** | `done` | both mails accounted for |
| `IGNORED` | -1 | **yes** | `ignored` | not an approval mail |
| `QUARANTINED` | -1 | **yes** | `error` | ambiguous; refusing to guess; needs a person |
| `FAILED` | -1 | no | `error` | last attempt failed, **still eligible to resume by itself** |
| `BLOCKED` | -1 | no | `queue` | a gate refused. **Routine.** Waiting on a person |
| `PARKED` | -1 | **yes** | `error` | attempts exhausted; frozen until a human revives it |

`rank` is position on the happy path; `-1` means off it. Use `rank` for a progress indicator
(`rank / 8`). `ACCOUNT_CREATED` and `ACCOUNT_REUSED` **share rank 3** — same step, two outcomes.
Distinguish them with `account_path` (`"created"` / `"reused"`), not the stage.

### The legal transitions

The backend refuses any move not in this table. Useful if you draw a state diagram, and essential
if you are tempted to infer "what happens next" — several intuitive edges are deliberately absent.

| from | may go to |
|---|---|
| `NEW` | PARSED, IGNORED, QUARANTINED, FAILED, BLOCKED |
| `PARSED` | DB_RESOLVED, QUARANTINED, FAILED, BLOCKED |
| `DB_RESOLVED` | ACCOUNT_CREATED, ACCOUNT_REUSED, QUARANTINED, FAILED, BLOCKED |
| `ACCOUNT_CREATED` | APP_ACCEPTED, QUARANTINED, FAILED, BLOCKED |
| `ACCOUNT_REUSED` | APP_ACCEPTED, QUARANTINED, FAILED, BLOCKED |
| `APP_ACCEPTED` | WHITELISTED, QUARANTINED, FAILED, BLOCKED |
| `WHITELISTED` | KEY_HARVESTED, QUARANTINED, FAILED, BLOCKED |
| `KEY_HARVESTED` | CREDS_SENT, **KEY_HARVESTED**, QUARANTINED, FAILED, BLOCKED |
| `CREDS_SENT` | COMPLETED, FAILED, BLOCKED |
| `COMPLETED` | — terminal |
| `IGNORED` | — terminal |
| `QUARANTINED` | — terminal |
| `PARKED` | — terminal (except the operator's Revive) |
| `FAILED` | PARSED, DB_RESOLVED, **ACCOUNT_REUSED**, APP_ACCEPTED, WHITELISTED, PARKED, BLOCKED |
| `BLOCKED` | PARSED, DB_RESOLVED, ACCOUNT_REUSED, APP_ACCEPTED, WHITELISTED, KEY_HARVESTED, QUARANTINED, FAILED, BLOCKED, PARKED |

Three entries are non-obvious and each encodes a rule:

- **`KEY_HARVESTED → KEY_HARVESTED` is legal.** The Developer Key is never persisted, so a resume
  must re-read it from 3scale. That is the one stage a resume repeats.
- **`FAILED` goes back to `ACCOUNT_REUSED`, never `ACCOUNT_CREATED`.** Once an account exists, the
  create path is unreachable — that is how "one account per partner, forever" is enforced.
- **Nothing returns to `CREDS_SENT`.** Walking back to the send stage would re-send live credentials.

### Six rules a naive dashboard gets wrong

**1. `BLOCKED` is not an error. Do not paint it red.**
On production, every partner needing a brand-new account lands in `BLOCKED` waiting for a person to
open a gate. It is a **work queue**. Colour it red and the dashboard is red most weeks, and a board
that is always red stops being read within a fortnight. Amber, or a neutral "waiting on you" lane.
That is what `severity: "queue"` is telling you.

**2. `FAILED` and `PARKED` look similar and need opposite treatment.**
`FAILED` clears itself — the next hourly run picks it up and resumes from the furthest stage it
reached. Show it; do not summon anyone. `PARKED` means it gave up after `MAX_ATTEMPTS` and **will
never be tried again** until somebody presses Revive. That one needs a person, a button, and
prominence.

**3. `needs_attention` in `/stats` deliberately excludes `BLOCKED`.**
It is `parked + quarantined + unresolved intake`. Trust it as the headline "somebody do something"
number; do not recompute it by adding `blocked`.

**4. A draft existing is not the same as a mail being sent.**
`has_credentials_draft` / `has_reply_draft` mean "we built it". `credentials_sent` / `reply_sent`
mean "it actually went out". **Only the `_sent` pair is proof of delivery.** One "Emailed ✓" tick
must be driven from `credentials_sent`, never from the draft flag.

**5. Stages are not monotonic.**
A request can go `KEY_HARVESTED → FAILED → KEY_HARVESTED` on a resume, and `BLOCKED → BLOCKED`. A
timeline assuming forward-only progress renders nonsense. The `transitions` array is the truth; it
is ordered oldest-first and includes every step backwards.

**6. `attempts` can exceed `max_attempts`.**
There is a live row with `attempts: 6` against a cap of 3 — it predates the cap being enforced. A
progress meter must clamp, or it will render 200% full. Treat `attempts >= max_attempts` as "at the
cap" rather than testing equality.

---

## 6. The failure catalogue

This is the section a status board is really for. Every column here is something a UI has to render
and, where possible, offer an action for.

| what went wrong | stage | who fixes it | action available in the API |
|---|---|---|---|
| mail is not from the approval sender | — | nobody, expected | none; lands in intake as `ignored` |
| mail has no approval structure | — | nobody, expected | none; intake `ignored` |
| approval-shaped but unreadable | — | **a person** | intake `unparsed` → Resolve |
| subject and body disagree on the CSP code | `QUARANTINED` | **a person** | none — terminal by design |
| DB has no row, or two rows, for the code | `QUARANTINED` | **a person** | none |
| `CellNumber` empty, so no Initiator ID | `QUARANTINED` | **a person** | none |
| a gate is shut | `BLOCKED` | a person edits `.env` | none in API; clears on the next run |
| SSH tunnel or MySQL unreachable | `FAILED` | usually nobody | resumes automatically |
| 3scale login rejected, browser timeout | `FAILED` | usually nobody | resumes automatically |
| the same failure three times | `PARKED` | **a person** | **Revive** |
| a run took longer than the timeout | `FAILED` | usually nobody | resumes automatically |

Two things follow for the UI.

**Most failures are self-healing and must not shout.** `FAILED` is the normal state of a request
between a transient network problem and the next hourly run. Reserve alarm styling for `PARKED`,
`QUARANTINED`, and unresolved intake.

**`QUARANTINED` has no action, and the UI must say so.** It is terminal on purpose: the system hit
an ambiguity and refuses to guess, because guessing means mailing production credentials to the
wrong company. There is no button to add. Show the `last_error`, which names the ambiguity, and let
the engineer go and handle it by hand. A greyed-out "Retry" button would be a lie.

### What `last_error` actually looks like

Real values from the live store, and both are awkward:

```
refusing to create a 3scale account: ALLOW_ACCOUNT_CREATION is not set. This gate exists
because creating an account is irreversible and burns a real CSP code. Set
ALLOW_ACCOUNT_CREATION=1 in .env only for a deliberate live run.
```

```
illegal transition FAILED -> COMPLETED; permitted: ['ACCOUNT_REUSED', 'APP_ACCEPTED',
'DB_RESOLVED', 'DRAFT_CREDS_CREATED', 'KEY_HARVESTED', 'PARSED', 'WHITELISTED']
[stage=FAILED, csp=…]
```

Design implications:

- It is **long** — hundreds of characters, multi-sentence. Not a table cell. Truncate in the list
  with a full monospace block on the detail screen.
- It is **prose aimed at an engineer**, and often names the exact `.env` variable to change. That is
  the most actionable text in the whole API; surface it rather than hiding it behind a tooltip.
- It contains **internal machine detail**, including stage names that no longer exist
  (`DRAFT_CREDS_CREATED` above is from an older schema). **Never parse it.** Render as text.
- It is already scrubbed of secrets server-side, so it is safe to display verbatim.

---

## 7. API conventions

### Authentication

Every route except `GET /health` needs the key, when one is configured:

```
X-API-Key: <value>
```

or `Authorization: Bearer <value>`. If `API_KEY` is empty in config, auth is off and everything
works with no header — the current development default. `GET /health` never needs it, so it is safe
for a "backend reachable?" indicator before any credential is entered.

There is no login endpoint, no session, no refresh, no user accounts. **One shared key, one class of
user.** Do not design a sign-in flow with a username; design a single "API key" field, stored
wherever the dashboard keeps its settings, with a "test connection" button that calls `/health` then
`/api/v1/meta`.

### CORS

Off unless the origin is listed in config. If the dashboard runs on `http://localhost:5173`, that
origin must be added server-side or every call fails in the browser with an opaque CORS error. There
is no wildcard. Worth a troubleshooting note in the dashboard's own README, because the browser's
error message will not mention this API at all.

### Pagination

Every list endpoint takes `?page=` (1-based) and `?page_size=`, and returns:

```json
{ "items": [], "total": 137, "page": 1, "page_size": 50, "pages": 3, "has_next": true }
```

- `total` is rows matching the **filter**, not rows on the page.
- `pages` is `0` when nothing matched — not `1` — so an empty result renders an empty state, not
  "page 1 of 1".
- Asking for a `page_size` above the server maximum (200 by default) is a **422**, not a silent
  trim. A silently-capped page looks exactly like a complete one.

### Errors

Every failure has the same shape:

```json
{
  "detail": "no request for CSP code 99999999",
  "code": "not_found",
  "request_id": "8f2c1a9e4b7d0356"
}
```

Branch on `code`, never on `detail` — prose gets reworded.

| code | status | means | UI response |
|---|---:|---|---|
| `unauthorized` | 401 | missing or wrong API key | prompt for the key |
| `bad_request` | 400 | malformed input, e.g. a non-code-shaped CSP code | inline field error |
| `not_found` | 404 | no such row | empty state, not an error banner |
| `gate_closed` | 403 | **a config switch refused** | show the message; do **not** re-prompt for auth |
| `conflict` | 409 | wrong state for this action, or a run already going | disable the control, explain |
| `validation_error` | 422 | query/body failed validation; carries a `problems[]` array | inline field errors |
| `corpus_unavailable` | 503 | no corpus tree on this box | hide/disable the Phase 2 panel |
| `not_configured` | 503 | a required setting is missing; names the variable | show verbatim |
| `transient` / `provision_error` | 503 | the store or a dependency failed | retry affordance |
| `internal_error` | 500 | unexpected; detail is deliberately generic | show `request_id` |

**`gate_closed` deserves distinct treatment.** It means a config switch refused, not that the user
lacks permission. Do not prompt for re-login; show the message, which names the exact `.env`
variable, and consider linking to §8.

`validation_error` bodies carry `problems: [{ loc, msg, type }]` and **deliberately never echo the
submitted value** — a submitted value on this API can be an API key pasted into the wrong box.

### Everything else

- **Request ids.** Every response carries `X-Request-ID`. Show it on error screens — it is how a
  support conversation finds the matching server log line. You may send your own; it is preserved.
- **Dates.** Every timestamp is an ISO-8601 **UTC** string, e.g. `"2026-08-14T11:47:56.514419+00:00"`.
  The team and the cron both run on **IST (UTC+5:30)** — convert for display and label it, or every
  timestamp reads 5½ hours early. Relative time ("4 min ago") is right for the feed; absolute IST is
  right for the detail view. Show both on hover.
- **Caching.** Responses are `Cache-Control: no-store`. Do not build a client cache that outlives
  the session; poll.
- **Empty is not an error.** A box that has never processed anything returns empty pages with
  `total: 0`, not 404s. Design real empty states for every list.
- **No WebSockets, no SSE, no ETags.** Poll.

---

## 8. The four gates, and the one dangerous button

Config carries four switches, surfaced on `/health`, `/api/v1/config` and `/api/v1/stats`:

| gate | what it permits | production |
|---|---|---|
| `allow_account_creation` | creating a real 3scale account — irreversible, burns the CSP code | on |
| `allow_application_accept` | taking an application live | on |
| `allow_ip_whitelist` | adding an IP from a standalone request mail | **off** |
| `allow_email_send` | sending the two emails — **cannot be recalled** | on |

Render these as a persistent status strip. An engineer glancing at the dashboard should be able to
tell instantly whether this box can mail a partner. A local laptop typically has all four off; the
production box has three on.

There is also `dry_run`, a global "resolve everything, create nothing" switch, and
`credential_recipient_override_set` — when true, credential mail is being **redirected to a test
address** instead of the partner. Both are banner-worthy: they mean what you are watching is not
what production would do.

### `POST /api/v1/runs` — the dangerous button

It starts the same run the cron starts. With the gates on, that **creates an account and emails live
credentials to a partner**, with nobody reading it first.

It is gated behind its own switch (`API_ALLOW_RUN_TRIGGER`, **off by default**). If the switch is
off the endpoint returns `403 gate_closed`.

UI requirements:

- Read `trigger_enabled` from `GET /api/v1/runs/status`. If false, **do not render an enabled
  button** — render it disabled with the reason, rather than letting someone click into a 403.
- The safe mode is `"dry-run"` (resolves everything, creates and sends nothing). Make dry-run the
  default and the easy click; make `"run-once"` deliberate, behind a confirmation that says in words
  that it can email a partner.
- Never auto-trigger, never retry on failure, never bind it to a keyboard shortcut.
- Disable it while `run_in_progress` is true — the backend will refuse with a 409 anyway, but a
  disabled control is a better answer than an error toast.

---

## 9. Endpoint reference

### 9.1 `GET /health` — no auth

```json
{
  "status": "ok",
  "version": "0.1.0",
  "dry_run": false,
  "account_creation_enabled": false,
  "application_accept_enabled": false,
  "ip_whitelist_enabled": false,
  "email_send_enabled": false,
  "state_store_present": true,
  "gmail_token_present": true,
  "blocked_count": 1,
  "parked_count": 0,
  "unparsed_count": 0,
  "auth_enabled": true,
  "run_trigger_enabled": false,
  "corpus_enabled": true,
  "corpus_present": true,
  "run_in_progress": false
}
```

`status` is `"ok"` or `"degraded"`, and goes degraded **only** for: a missing Gmail token, any
`parked_count`, or any `unparsed_count`. `blocked_count` never degrades it — see §5 rule 1.

`gmail_token_present: false` is worth its own alert: it means **nothing can run at all**, because
every step starts with reading mail.

### 9.2 `GET /api/v1/stats` — the whole summary in one call

One endpoint on purpose: a summary assembled from six calls can show six different moments, and the
moment where `parked` has cleared but `blocked` has not yet refreshed is exactly the one that sends
somebody looking for a problem that is gone. Poll every 20–30 s.

```json
{
  "generated_at": "2026-08-14T11:51:46+00:00",
  "total_requests": 4,
  "by_stage": [ { "stage": "NEW", "count": 0 }, { "stage": "COMPLETED", "count": 3 } ],
  "completed_total": 3,
  "completed_last_24h": 0,
  "completed_last_7d": 1,
  "completed_last_30d": 3,
  "needs_attention": 0,
  "blocked": 1, "parked": 0, "quarantined": 0, "failed": 1,
  "intake_by_outcome": { "parsed": 4, "unparsed": 0, "ignored": 12, "quarantined": 0 },
  "intake_unresolved": 0,
  "whitelist_by_outcome": { "added": 1 },
  "whitelist_total": 1,
  "last_activity_at": "2026-08-13T09:22:04+00:00",
  "run_in_progress": false,
  "gates": { "allow_account_creation": false, "allow_application_accept": false,
             "allow_ip_whitelist": false, "allow_email_send": false }
}
```

`by_stage` always contains **all 15 stages, including the zeroes** — a stage chart keeps its shape,
and `PARKED` does not vanish from the display on the day it drops back to none.

`last_activity_at` is the "is this thing alive?" signal. If it is hours old during 09:00–19:00 IST,
the cron is probably not running. **Surface that** — silence and health look identical otherwise,
and this is the single most valuable derived indicator on the whole board.

`completed_last_24h` will very often be `0`, and that is healthy. Do not design a hero number that
looks broken when the business is simply quiet.

### 9.3 Requests

**`GET /api/v1/requests`** → `Page<RequestSummary>`

| param | type | default | notes |
|---|---|---|---|
| `stage` | enum, repeatable | — | `?stage=FAILED&stage=PARKED` |
| `account_path` | `created` \| `reused` | — | |
| `q` | string | — | substring of the CSP code, case-insensitive |
| `created_after` | ISO-8601 | — | inclusive |
| `created_before` | ISO-8601 | — | inclusive |
| `has_error` | bool | — | rows carrying a `last_error` |
| `sort` | enum | `created_at` | `created_at`, `updated_at`, `completed_at`, `csp_code`, `attempts`, `stage` |
| `order` | `asc` \| `desc` | `desc` | |
| `page` / `page_size` | int | 1 / 50 | max 200 |

An unlisted `sort` value is a **400**, not a 500.

```json
{
  "csp_code": "41930001",
  "stage": "COMPLETED",
  "attempts": 0,
  "created_at": "2026-08-13T09:14:02+00:00",
  "updated_at": "2026-08-13T09:22:04+00:00",
  "completed_at": "2026-08-13T09:22:04+00:00",
  "account_path": "created",
  "has_credentials_draft": true,
  "has_reply_draft": true,
  "credentials_sent": true,
  "reply_sent": true,
  "last_error": null
}
```

**`GET /api/v1/requests/{csp_code}`** → `RequestDetail` = the above **plus**:

```json
{
  "threescale_account_id": "<account-id>",
  "threescale_application_id": "<application-id>",
  "gmail_thread_id": "<gmail-thread-id>",
  "transitions": [
    { "from_stage": null, "to_stage": "NEW", "at": "…", "note": "request created" },
    { "from_stage": "NEW", "to_stage": "PARSED", "at": "…", "note": "approval parsed" }
  ]
}
```

The code is normalised, so `/api/v1/requests/c7728001` finds `C7728001`. A code that is not
code-shaped is a **400**, not a 404 — "that is not a CSP code" and "no such partner" are different
answers deserving different messages.

Also: `GET …/{csp_code}/transitions` (just the array) and `GET …/{csp_code}/whitelist-requests`.

**`POST /api/v1/requests/{csp_code}/revive`** → `RequestDetail`

The only write on this resource. Moves `PARKED → FAILED` and resets the attempt counter, so the next
run resumes it. It **does not start a run**.

- Show the button **only** when `stage === "PARKED"`. Any other stage returns **409**.
- There is deliberately no bulk revive. Do not build "select all → revive" — a bulk revive is how
  three broken requests become thirty-three browser launches against the shared 3scale account.
- Word it "Retry on next run", not "Retry now". Nothing happens immediately, and the confirmation
  should say when it will: the next hourly tick inside 09:00–19:00 IST.

### 9.4 Intake — the mail we could not read

This exists because an unreadable approval used to leave **no trace anywhere**, and a real partner
was nearly lost that way. Rows here have no CSP code, so they cannot live with requests.

**`GET /api/v1/intake`** → `Page<IntakeOut>`. Params: `outcome`, `needs_human` (bool), `q`, paging.

```json
{
  "gmail_message_id": "<gmail-message-id>",
  "gmail_thread_id": "<gmail-thread-id>",
  "sender": "onboarding.teamsupport@eko.co.in",
  "subject": "Re: Request to Activate Account_ACME SERVICES_41930001",
  "internal_date": "Thu, 14 Aug 2026 11:02:00 +0530",
  "first_seen_at": "2026-08-14T05:40:11+00:00",
  "last_seen_at":  "2026-08-14T09:40:07+00:00",
  "outcome": "unparsed",
  "reason": "no_credential_email",
  "csp_code": null,
  "resolved_at": null,
  "needs_human": true
}
```

Four outcomes, and the difference between two of them is load-bearing:

| outcome | meaning | needs a human |
|---|---|---|
| `parsed` | became a request | no |
| `ignored` | wrong sender, or not an approval at all — **most mail** | no |
| `unparsed` | looked like an approval and we still could not read it | **yes** |
| `quarantined` | ambiguous at parse time, so no request row is possible | **yes** |

**`reason` is a stable machine-readable slug** and is the most useful thing on the row. The full set:

| reason | what happened | what a person should do |
|---|---|---|
| `sender_mismatch` | not from the approval sender | nothing |
| `structure_mismatch` | none of the expected labels found | nothing, usually |
| `no_csp_code` | no Eko code in subject or body | read the mail; the code may be mistyped |
| `no_credential_email` | no address to send credentials to | ask onboarding to resend with the address |
| `credential_email_unreadable` | an address was there but did not parse | read it; often two addresses or prose |
| `validation_failed` | the parsed fields failed model validation | read the mail |

Map these to plain-English sentences in the UI. `no_credential_email` is by far the most common
actionable one, and its fix is a message to the onboarding team — so the row wants a copyable
subject line more than it wants a button.

**`?needs_human=true` is the work queue.** It returns unparsed/quarantined rows not yet resolved,
ordered **oldest first** — deliberately, because the oldest mail is closest to falling out of the
seven-day search window. Every other list is newest-first. Preserve that; do not "fix" it.

Never lead with the raw `ignored` count. It is the majority of the mailbox and means nothing is wrong.

**`POST /api/v1/intake/{message_id}/resolve`**, optional body `{ "note": "sent by hand" }` (max 500
chars). Marks it handled so it stops holding `/health` degraded. The row **keeps** its `unparsed`
outcome — only `resolved_at` is set, because the mail really was unreadable and rewriting that would
erase the evidence of the parser gap. Say "Mark as handled", not "Fix"; keep showing the outcome.

There is no bulk resolve; a bulk clear turns the ledger back into the silence it replaced.

`internal_date` is display-only. **Never sort by it** — it is an RFC-2822 string that sorts
alphabetically, so August lands before February. Sort by `first_seen_at`.

One thing that looks like a bug and is not: a resolved row **stays a live candidate**. Fixing the
parser clears the backlog by itself with no manual step, so a row can go from resolved to `parsed`
on a later run.

### 9.5 Activity — the cross-request feed

**`GET /api/v1/activity`** → `Page<ActivityEntry>`, newest first. Optional `?csp_code=`.

```json
{ "csp_code": "41930001", "from_stage": "KEY_HARVESTED", "to_stage": "CREDS_SENT",
  "at": "2026-08-13T09:22:01+00:00", "note": null }
```

A clean run writes about 9 rows; a resume or failure adds more.

**`note` is free text and must never be switched on.** These are the distinct values actually
present in the live store today:

```
request created                    approval parsed
db resolved                        created
reused an existing account         application accepted
whitelisted 1 ip(s)                user key read
no IPs in the approval mail        resumed after failure
credential draft created           both drafts created
retryable=False                    credential draft recreated after manual deletion
reply-all draft recreated after thread trashed
```

Several of those are no longer produced by the current code — they are historical rows from earlier
versions of the pipeline. Others are generated (`whitelisted 1 ip(s)`, `retryable=False`,
`blocked by a gate again (attempt 2)`). **Render the note as text; never parse it, never map it to
an icon set, never assume the vocabulary is closed.**

### 9.6 Whitelist requests

**`GET /api/v1/whitelist-requests`** → `Page<WhitelistOut>`; `/{message_id}` for one.
Params: `csp_code`, `outcome`, paging.

```json
{ "gmail_message_id": "<gmail-message-id>", "csp_code": "41930001",
  "application_id": "<application-id>",
  "ips_requested": ["103.50.60.10"], "ips_added": ["103.50.60.10"],
  "outcome": "added", "detail": null, "at": "2026-08-14T06:11:00+00:00" }
```

| outcome | meaning |
|---|---|
| `added` | the filter was created |
| `already_present` | the IP was already on the allowlist — a no-op, not a failure |
| `no_account` | no 3scale account for that CSP code; nothing was touched |
| `blocked` | `ALLOW_IP_WHITELIST` is off |
| `failed` | something went wrong; `detail` explains |

`ips_requested` and `ips_added` can differ — show both, because the gap is the interesting part.

**Read-only, on purpose.** Adding an IP is an access-control change: whoever holds that address can
call the API. It is done from the command line, never a web button. Do not design an "Add IP" form.

### 9.7 Runs

**`GET /api/v1/runs/status`**

```json
{ "api_run_active": false, "run_in_progress": false, "trigger_enabled": false }
```

Two different questions, and the UI should distinguish them: `api_run_active` means *you* started
one; `run_in_progress` means the lock is held by anything — usually the hourly cron. "Wait for your
run" and "the scheduler is working" call for different wording.

**`POST /api/v1/runs`**, body `{ "mode": "dry-run" | "run-once", "message_id": "…" }` (all optional;
no body = dry run). Returns **202** and a job:

```json
{ "id": "a1b2c3d4e5f6", "mode": "dry-run", "message_id": null, "status": "running",
  "started_at": "2026-08-14T11:20:00+00:00", "finished_at": null, "exit_code": null, "output": "" }
```

Poll `GET /api/v1/runs/{id}` every 2–3 s until `status` is `succeeded` or `failed`. A real run can
take **minutes** — it opens a headless browser and logs into 3scale — so design for a long wait with
a visible elapsed timer, not a spinner that implies seconds.

`output` is the tail of what the run printed (~4 KB, secrets scrubbed). Render it in a monospace
block; it is the actual diagnostic. Its per-message lines look like:

```
[ ok] 41930001     COMPLETED          
[   ] 41570001     IGNORED            not an approval mail
[ !! ] 33100001    BLOCKED            refusing to create a 3scale account: ALLOW_ACCOUNT…
```

and a quiet run prints one of:

```
no approval mail to process
nothing new to process (3 candidate(s), all already done)
another run is in progress — nothing to do
```

Conflicts return **409**: one run at a time, and it also refuses while the cron holds the lock.

`GET /api/v1/runs` lists recent jobs. **They live in server memory and vanish on restart** — a
progress spinner, not history. The durable record is the requests table and the activity feed. Do
not build a "run history" screen implying permanence; if the list is empty after a restart that is
correct, and the empty state should say so.

### 9.8 Meta and config

**`GET /api/v1/meta`** — the enums plus their meanings: `stages[]` (with `rank`, `terminal`,
`severity`, `description`), `run_results[]`, `intake_outcomes[]`, `whitelist_outcomes[]`,
`corpus_verdicts[]`, `offerable_verdicts[]`.

Fetch once at startup and drive labels, filter dropdowns and the colour map from it. A UI that
hardcodes the stage list renders a stage added next month as a blank cell.

`run_results` are the nine outcomes one message can have inside a run — they appear in run output,
not on request rows:

| result | meaning |
|---|---|
| `COMPLETED` | provisioned and both mails accounted for |
| `ALREADY_PROCESSED` | this CSP code is already done; nothing to do |
| `IGNORED` | not an approval mail |
| `QUARANTINED` | ambiguous; a person must look |
| `FAILED` | something failed; will resume |
| `BLOCKED` | a gate refused |
| `PARKED` | attempts exhausted |
| `WHITELISTED` | a standalone IP request was handled — **nothing was provisioned** |
| `DRY_RUN` | resolved everything, created nothing |

**`GET /api/v1/config`** — the non-secret runtime configuration: `dry_run`, `gates`,
`credential_recipient_override_set`, `max_attempts`, `max_sends_per_run`, `run_timeout_seconds`,
`gmail_search_window`, `process_only_after`, `approval_sender`, `gmail_account`, plus `api` and
`corpus` sub-objects.

Four worth putting on screen:

- `max_attempts` — so `attempts 2 / 3` reads as progress toward being parked.
- `credential_recipient_override_set` — credential mail is being redirected to a test address. The
  address itself is deliberately not exposed.
- `max_sends_per_run` — usually `1`. It explains why a backlog of five approvals drains over five
  hours rather than all at once, which otherwise looks like a stall.
- `process_only_after` — a hard date floor. Approvals older than this are never processed, which
  explains an approval sitting in the mailbox untouched.

### 9.9 Corpus (Phase 2) — read-only

**`GET /api/v1/corpus/status`** — never triggers a load; use it to decide whether to show the panel.

```json
{ "enabled": true, "present": true, "loaded": false, "loaded_at": null, "load_seconds": null,
  "last_error": null, "retrieval_since": "2025-08-10", "ingest_since": "2024-08-10",
  "doc_services": ["aeps","bbps","dmt"], "threads_loaded": false,
  "counts": { "pairs": 7218, "retrievable_pairs": 2977 }, "watermarks": {} }
```

`counts` is **null until the first search loads the tree** (~1.4 s, once per server lifetime). Show a
loading state on the first corpus interaction only. `threads_loaded` is always `false` — thread
counts are not available on this path, which is why they are absent rather than reported as zero.

**`GET /api/v1/corpus/search`** — params `q` (required, 2–4000 chars), `limit` (1–50, default 10),
`offerable_only` (default true), `mask` (default true) → `CorpusHitOut[]`

Pass the partner's question **in their own words**, not keywords — the backend builds the search
expression, dropping stopwords and ranking the remaining terms by rarity. Passing keywords makes it
worse, not better.

```json
{ "pair_id": 881, "thread_id": "<gmail-thread-id>",
  "question_text": "…", "reply_text": "…",
  "verdict": "correct_wrong_approach", "score": -13.57,
  "csp_code": null, "edited": false, "masked": true }
```

**`score` is BM25: more negative is better.** Do not render it as a 0–100 confidence bar; that
inverts the meaning. Show a rank, or nothing. Observed range is roughly −7 to −21, with exact-token
matches scoring most negative.

`offerable_only=false` is a **diagnostic**. With curation off, the top hit for a callback question is
*"Hi, Your callback URL has been updated."* — a reply claiming work nobody did. If you expose the
toggle at all, label it as a debugging view.

**`POST /api/v1/corpus/draft`** — body `{ question, exclude_thread_id, limit }`, query `?mask=`

```json
{ "body": "Hi team, Please use the following …",
  "kind": "retrieved",
  "source_pair_id": 881, "source_thread_id": "<gmail-thread-id>",
  "verdict": "correct_wrong_approach", "score": -13.6,
  "review_notes": ["assembled from thread <id> (pair 881), not written for this partner",
                   "grounded on 4 shared term(s): api, header, incorrect, secret_key"],
  "doc_notes": [], "alternatives": [], "masked": true }
```

Five things the UI must get right:

1. **The response can be `null`**, and that is a *deliberate, valuable* answer — the system refusing
   rather than guessing. It happens when nothing offerable matched, or when the question shares
   fewer than three terms with the best hit. Render a clean "no suggestion", never an error and
   never an empty editable box, which invites someone to fill it in and send it under the knowledge
   base's name.
2. **`review_notes` is never empty and must always be displayed** beside the body. Measured
   retrieval quality is around **14%** recall. This is a starting point for a human, not an answer.
3. **`kind` separates two very different things.** `retrieved` is a reply a human once wrote and
   sent to somebody; `artefact_request` is a checklist the system assembled asking the partner for a
   missing cURL, timestamp or response. Different authority — label them differently.
4. **`masked: true`** means partner names, emails, domains and IPs have been replaced with `<name>`,
   `<partner-email>`, `<partner-domain>`, `<mobile>`. Those placeholders appear in the text; style
   them as redactions rather than letting them read as broken content. `?mask=false` exists and
   should not be any UI's default.
5. **`doc_notes`** quotes the current reference guide for any error code in the question. It reaches
   about 8% of drafts and is the highest-trust content in the response — a labelled quotation from
   today's documentation, sitting beside a reply written months ago. Give it visual weight.

The review-note strings you can expect:

```
assembled from thread <id> (pair <n>), not written for this partner
grounded on <n> shared term(s): <terms>
placeholders replaced details belonging to the original partner -- fill them in
a signature or quoted history was trimmed off the end of the source reply
this reply was hand-edited in the corpus; placeholdering was skipped
the current guide has an entry for the code(s) in this mail — read the reply against it
the guide names the response field(s) that would identify this code
if this issue is on OUR end, delete this draft: a request for a cURL is the wrong reply
partner did supply: <artefacts> — the draft does not ask for these
```

The last two matter most: the first is a genuine safety warning, the second explains an omission.

**`GET /api/v1/corpus/verdicts`** — the curation funnel. Each row is `{ verdict, count, offerable }`.

| verdict | count | offerable | meaning |
|---|---:|---|---|
| `correct_and_ask` | 23 | yes | names the mistake **and** asks for the right value — the complete reply |
| `ask_missing_info` | 693 | yes | we asked for a cURL, timestamp, Eko code, key, logs |
| `correct_wrong_approach` | 833 | yes | we named their mistake — wrong id, missing param, wrong base URL |
| `partner_action_required` | 211 | yes | nothing missing, nothing wrong — something for **them** to go and do |
| `do_not_reply_out_of_scope` | 3,308 | no | a real answer, but not a shape we reuse |
| `do_not_reply_junk` | — | no | too short once signatures are stripped, or an internal hand-off |
| `do_not_reply_our_end` | — | no | claims **Eko** did work — reusing it would be a false statement |
| `do_not_reply_account_state` | — | no | a fact about *that* account only |
| `do_not_reply_ai_drafted` | — | no | the reply was itself AI-drafted; reusing it launders it |

The four `do_not_reply` classes at the bottom are archived out of the live tree, so their counts come
back as absent rather than zero. **Do not render a missing count as `0`.**

The funnel is worth showing honestly: ~1,568 pairs are reusable but only **~735 are offerable**, once
duplicates, internal questions and the retrieval date floor are applied. A panel that reports the
larger number is wrong by about 2×, in the direction that gets somebody to promise a stakeholder
something that does not exist.

**`GET /api/v1/corpus/pairs/{id}`** returns one pair with its `verdict` **and the `reason` it got
that verdict**. That answers "why wasn't this offered?", which is the question asked every time
somebody disagrees with a suggestion. Make it reachable from every hit.

**`GET /api/v1/corpus/docs`** lists indexed guide sections (text omitted — a section is kilobytes);
`GET /api/v1/corpus/docs/sections/{service}/{section_number}` returns one with its text;
`GET /api/v1/corpus/docs/codes?service=&code=&kind=` is the code lookup.

`kind` is one of `status`, `response_type_id`, `category_id`. **A code means nothing without its
service and kind** — `status 97` is *Invalid Aadhaar encryption* in AePS and *A required field is
missing* in BBPS, and `208` exists as both a `status` and a `response_type_id` with related but
different meanings. If the user does not pick a service you will get several rows for one code; show
the service and kind columns prominently rather than picking one.

**`POST /api/v1/corpus/reload`** re-reads the tree from disk. Explicit because automatic would be
wrong: a backfill rewrites thousands of files over minutes, and reloading mid-write reads a
half-written tree. A small "reload" affordance in a corner is right; an auto-refresh is not.

### 9.10 Deprecated

`GET /requests`, `GET /requests/{code}`, `POST /run` — the pre-dashboard routes. They still work but
are unpaginated and, in the case of `/run`, synchronous and unlocked. **Do not use them.**

---

## 10. What the fields actually contain

Observations from the live stores, as distinct from what the schema permits.

- **`attempts` is 0 for a healthy row**, and non-zero only after a failure. One live row has `6`
  against a cap of `3`; it predates the cap. Clamp any meter.
- **`completed_at` is null for everything except `COMPLETED`.** Sorting by it puts every unfinished
  request in one undifferentiated block.
- **`account_path` is null until the account step runs**, then `"created"` or `"reused"`. On a mature
  system most rows are `reused` — the same partner being re-provisioned is normal.
- **`threescale_account_id` and `threescale_application_id` are long numeric strings**, 13 digits.
  They are the only values an engineer will want to paste into the 3scale admin UI, so make them
  one-click copyable.
- **`gmail_thread_id` is a 16-character hex string.** It is *not* a URL; there is no link to build
  reliably. Copyable text, not an anchor.
- **`last_error` survives a recovery.** A row can be `COMPLETED` and still carry the error from an
  earlier failed attempt. **Do not render `last_error` as "this request is broken"** — pair it with
  the stage, and treat it as history when the stage is terminal-good.
- **Timestamps have microsecond precision** and are ISO-8601 with a `+00:00` offset. Some clients
  parse that poorly; test with a real value.
- **`note` on a transition is free text** — see §9.5.

---

## 11. Volumes, freshness and polling

| thing | size | implication |
|---|---|---|
| requests | a handful per week; tens total | a table, not a virtualised grid |
| transitions | ~9 per clean request | the busiest list, still small |
| intake rows | tens per week, mostly `ignored` | filter by default |
| whitelist requests | a few per month | a small table |
| corpus pairs | 7,218 (2,977 retrievable, ~735 offerable) | search only, never list them all |
| corpus first load | ~1.4 s, once per server lifetime | loading state on first corpus use only |
| every Phase 1 read | single-digit milliseconds (SQLite) | poll freely |

Suggested polling:

| endpoint | interval | when |
|---|---|---|
| `/health` | 60 s | always, cheap, unauthenticated |
| `/api/v1/stats` | 20–30 s | while the status board is visible |
| `/api/v1/activity` | 30 s | while the feed is visible |
| `/api/v1/runs/{id}` | 2–3 s | only while a job is `running` |
| `/api/v1/meta`, `/config` | once at startup | re-fetch on manual refresh |
| corpus | on demand only | never poll |

Back off when the tab is hidden. Nothing here is real-time; a 30-second lag is invisible on a system
that acts once an hour.

**The system is quiet by design.** A good day has nothing happening. The dashboard must make "quiet
and healthy" visually distinct from "quiet and broken" — which is exactly what `last_activity_at`,
`run_in_progress`, `gmail_token_present` and `/health.status` are for. If you build one clever thing,
build that distinction.

---

## 12. What the API deliberately does not give you

Do not design screens needing these; they are absent by intent.

- **Any credential** — Developer Keys, passwords, Authenticator Keys. Never returned, in any form,
  including hashed fingerprints.
- **Draft ids and Gmail message ids** — reduced to booleans, because each is a handle into a real
  mailbox.
- **Partner names, company names, contact addresses** on a request (§3).
- **The email bodies that were sent.** There is no "view the credential mail" endpoint.
- **Editing a request.** No stage override, no manual advance, no delete, no re-send. The only
  writes in the whole API are: revive a parked request, resolve an intake row, start a run, reload
  the corpus.
- **Sending anything.** The API cannot send mail. Phase 2 cannot even name a send verb; it is
  enforced by a build-time check.
- **Historical time-series.** No "requests per day" table. You get 24 h / 7 d / 30 d completion
  counts from `/stats` and the raw activity feed. A trend chart would have to be built client-side
  and, at a few requests a week, would mostly be empty — probably not worth it.
- **User accounts, roles, audit-of-who-did-what.** One shared key. If two engineers both press
  Revive, the API cannot tell them apart, and neither can the dashboard.

---

## 13. Screen specs

A starting point, not a prescription. Every screen needs its four states designed: loading, empty,
error, and populated.

### A. Status board — the default

**Answers:** is it working, and is anything waiting on me?

- health dot + `gmail_token_present` warning if false
- gate strip: four switches, plus `dry_run` and `credential_recipient_override_set` banners
- `needs_attention` as the single large number, with its three components on hover
- stage distribution from `by_stage` — all 15, zeroes included
- completed 24h / 7d / 30d
- **"last activity"** as relative time, with a warning treatment when stale during work hours
- run indicator: idle / cron running / your run running
- recent activity feed, ~10 rows
- dry-run button; real-run button only when `trigger_enabled`

**Empty state:** a box that has never run. `total_requests: 0`, no state store. Say "nothing
provisioned yet" — not an error.

### B. Requests table

Filter by stage (multi-select from `/meta`), find by code, sort. Columns: code · stage chip coloured
by `severity` · progress from `rank` · created · completed · a delivery tick from `credentials_sent`
· `attempts n/max` shown only when non-zero. Row → detail.

**Empty state:** distinguish "no requests at all" from "no requests match this filter", and offer to
clear the filter in the second case.

### C. Request detail

The code as the headline, copyable. A vertical timeline built from `transitions` — **this screen's
reason to exist**, and the thing `tail -f` does badly. Each entry: time (IST), from → to, note as
plain text. 3scale ids as copyable fields. `last_error` in a monospace block, collapsed by default
when the stage is terminal-good. Revive button only when `PARKED`. Whitelist history below, when the
sub-resource returns anything.

### D. Needs attention

One queue combining `?needs_human=true` intake rows with `PARKED` and `QUARANTINED` requests, each
with the one action available — Resolve, Revive, or nothing-with-an-explanation. **This is the screen
that justifies the whole dashboard**: it replaces somebody remembering to check.

**Empty state matters most here.** "Nothing needs you" should feel like a result, not a blank.

### E. Support assistant (Phase 2)

A question box → draft with review notes, doc notes and alternatives; plus a code lookup by service
and kind. Completely separate from A–D in navigation and in tone: this one is exploratory, the
others are operational.

**Hide it entirely** when `corpus_enabled` is false or `corpus_present` is false, rather than showing
a panel that 503s.

---

## 14. Interaction flows

**Revive a parked request**

```
detail screen → Revive → confirm ("this will retry on the next hourly run")
→ POST /api/v1/requests/{code}/revive → 200 RequestDetail
→ stage now FAILED, attempts 0 → re-render timeline (a new transition appears)
→ toast: "Will retry on the next run"        [409 if it was not PARKED]
```

**Trigger a run**

```
check GET /api/v1/runs/status → trigger_enabled?  no → render disabled with reason
→ POST /api/v1/runs {mode} → 202 RunJob {id, status:"running"}
→ poll GET /api/v1/runs/{id} every 2-3s, show elapsed
→ status succeeded|failed → render output in monospace; refresh /stats and /activity
   [403 gate_closed if the switch is off] [409 if a run is already going]
```

**Resolve an intake row**

```
queue → Mark as handled → optional note
→ POST /api/v1/intake/{id}/resolve → 200 IntakeOut
→ row keeps outcome "unparsed", gains resolved_at → drops out of ?needs_human=true
→ refresh /health: status may go ok
```

**Draft a support reply**

```
paste the partner's question → POST /api/v1/corpus/draft
→ null?  render "no suggestion" and stop
→ draft: show body + review_notes + doc_notes + alternatives
→ user edits and copies out. The dashboard cannot send it; there is no such endpoint.
```

---

## 15. Copy guidance

The domain has several terms that are precise internally and misleading if borrowed literally.

| avoid | prefer | why |
|---|---|---|
| "Error: BLOCKED" | "Waiting on a gate" | it is routine work, not a fault |
| "Retry now" | "Retry on next run" | revive does not run anything |
| "Failed" as an alarm | "Will retry" | `FAILED` is self-healing |
| "Fix" (intake) | "Mark as handled" | the outcome stays `unparsed` on purpose |
| "Confidence 87%" | a rank, or nothing | BM25 is not a probability, and lower is better |
| "AI answer" | "Suggested draft" | it is a past human reply, retrieved |
| "Partner" as a name column | the CSP code | there is no name in the API |
| "Sync" / "Refresh data" | "Reload corpus" | only Phase 2 has a reload concept |

For the run confirmation, say what it does in the concrete: *"This will process any new approval
mail. With sending enabled, it will email production credentials to a partner."* Not *"Are you
sure?"*

---

## 16. Quick start for whoever builds this

```bash
cd server
.venv/bin/uvicorn eko_provision.api:app --host 127.0.0.1 --port 8080
```

Open `/docs`, then `/openapi.json` — **generate your client types from that** rather than
hand-writing them, and they stay correct when the backend moves.

For a browser dashboard on another port, the server needs `API_CORS_ORIGINS` set to that origin, and
`API_KEY` set if you want authentication. Both live in `server/.env`; see `README.md`.

To see non-trivial data locally, the state store on a developer machine usually has a handful of
rows in mixed stages. If it is empty, every screen should still render — that is the empty-state
pass, and it is worth doing first rather than last.
