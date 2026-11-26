# ARCHITECTURE — Partner API Issue Diagnosis & Automated Reply

**Project root:** `server_issue_reply3/`
**Revision 3** (2026-09-09) — **the system sends its own replies.** The owner reversed the
draft-only architecture; a reply every deterministic gate approves is delivered directly.
Revision 2 (2026-08-31) specified diagnosis as a 100% deterministic rule engine with fixed
staging credential constants, both unchanged.
**Scope:** STAGING / UAT **and** PRODUCTION.

> **The system SENDS mail to partners**, and only when every deterministic gate passes and
> sending is armed (`SEND_REPLIES=1`, or `--send` for one run). Unarmed, the whole pipeline
> runs and delivers nothing.
> **The LLM never decides whether a request is correct, and never decides whether a mail may
> go. It only writes prose, and that prose is then validated by deterministic code.**

## Revision 3 — what the send change replaced, and what it did not
                                                                                        
The only intentional behaviour change is that "create a draft" became "send an approved
reply". Nothing in the diagnosis moved: not a rule, not a verdict, not an authority, not the
evidence provenance, not the OCR path, not the endpoint registry, not the fact guard, not the
LLM boundary. `tests/golden/` is byte-identical across the change and no golden file was
regenerated.

What is new is a send sequence with its own module per concern, because the human who read
each draft was doing four separable jobs and each one had to be replaced by code:

| was the reviewer's job | now |
|---|---|
| "who is this addressed to?" | `app/pipeline/recipient.py` — envelope metadata only |
| "is anything in here that should not go out?" | `app/drafting/outbound.py` — refuses, never redacts |
| "should this go at all?" | `app/pipeline/sendgate.py` — one deterministic decision, named reason |
| "did I already answer this?" | `app/storage/state.py` — `send_attempt`, claimed before the send |

And a fifth job nobody had, because a draft could always be deleted: deciding what a
**timeout** means. `AmbiguousSend` exists for that and is the single most important type in
the change.

---

## Revision 4 — the ask: what we send when we could not work out the answer

Revision 3 gave every blocked reply a named reason and left it there. In production that read
as silence: a thread the gate refused was diagnosed, recorded, logged — and the partner heard
nothing, so a ticket we could not answer looked exactly like a ticket nobody had opened. Three
real tickets, all still unanswered days later, are the case for this:
`refused_environment_unknown` on a thread with no URL in it,
`withheld_partner_unresolved` on a production ticket carrying no CSP code, and
`skipped_no_request_evidence` on a thread that named our API and pasted nothing.

`app/drafting/information.py` answers those with a short mail that says what we need and
**states no finding at all**. That sentence is the whole safety argument, and it is what makes
this admissible on a thread the send gate refused. The gates being bypassed —
`SEND_BLOCKED_PARTNER_UNRESOLVED`, `SEND_BLOCKED_UNKNOWN_ENV` — block a *diagnosis* whose
credential half or environment half was never checked. Those unchecked halves are the entire
risk. A message that asserts nothing about the request, quotes nothing back, names no host,
port, credential or field verdict, and carries only a list of things we are asking for, has no
unchecked half to be wrong about.

| concern | where |
|---|---|
| which blocks earn an ask | `information.trigger_for` — a pure function of the decision string |
| what to ask for | `information._WANTED`, minus anything the thread already carries |
| what it may say | `information._render` — a fixed template, no context values |
| one ask per thread, ever | `state.claim_information_request` — `thread_id` primary key |
| may it go out at all | `SEND_REPLIES=1` **and** `SEND_INFORMATION_REQUESTS=1` |

Three properties are worth stating because getting any of them wrong turns the feature into a
nuisance:

- **The exclusions carry more weight than the inclusions.** `our_end`, `foreign_credential`,
  `secret_containment`, the fact guard and every recipient failure earn nothing, each for its
  own recorded reason. `tests/unit/test_information_request.py` lists all of them and fails if
  a new `SEND_BLOCKED_*` member is neither included nor explicitly excluded.
- **One ask per thread, for the life of the thread** — keyed on `thread_id`, not on a
  diagnosis fingerprint. Keying on the fingerprint would send a fresh "please tell us X" every
  time a partner replied with a screenshot.
- **The diagnosis ledger is untouched.** The blocked outcome is still written to
  `processed_thread` exactly as before; the ask is an addition to that path, never a
  replacement. Duplicate suppression depends on it.

This is the second and only other place in the codebase that calls `send_reply`.
`tests/unit/test_send_boundary.py` was extended rather than relaxed: the new site must build
its body from `build_information_request` and never from a `Draft`, must pass
`validate_outbound` and take its claim *before* the provider call, and must address the mail
from `recipient` like the first site does.

---

## 1. Problem Statement

Partners integrating the Eko Platform Services (EPS) API email `eps.support@eko.co.in` when a
call fails. A support engineer must read the whole thread, squint at screenshots of cURL
commands and Postman windows, work out which of ~6 independently-wrong things is wrong, and
write a reply. This is slow, and it is inconsistent: a reply that names the first problem
found ("wrong user code") sends the partner back for another round trip when the port, the
HTTP method and a missing body field were *also* wrong.

We want a system that reads the whole thread and every attachment, extracts the partner's
actual HTTP request as structured evidence, decides what is wrong using **deterministic Python
rules only**, reports **every** independently detectable issue with provenance, reconstructs
the original and corrected cURL in code, and drafts a reply in our support team's voice — then
stops and waits for a human.

## 2. Goals

- Analyse the **complete thread**, not the latest message.
- Extract evidence from **body text and attachments** (screenshots via OCR, PDFs, JSON).
- Decide correctness **deterministically**: same evidence + same config + same docs version +
  same rule version ⇒ byte-identical diagnosis, every time.
- Report **all** issues, each with provided value, expected value, rule id, evidence pointer,
  validation status, and confidence.
- Build **original** and **corrected** cURL in Python, never via the LLM.
- Use the LLM for **wording only**, downstream of a finished diagnosis.
- **Authorise the send deterministically, then send it once.** Fail closed on every doubt.
- Run the entire diagnosis **offline, with no LLM and no network**.
- Be extendable to Production without touching the rule engine.

## 3. Non-Goals (this version)

- **Forwarding** email, or sending to any address not derived from the thread's own envelope
  metadata. The reply is a **reply-all** as of 2026-09-15 — the sender in `To`, the rest of
  that message's `To`/`Cc` in `Cc` — so "one recipient" is no longer the guarantee; "every
  address came from a header on the message we are answering" is, and it is the one that was
  ever load-bearing. There is still no `Bcc`, no `Reply-To` and no `Resent-*` anywhere on the
  outbound path: copying the people on the thread is not reaching somebody who was not on it.
- Sending on any judgement an LLM made.
- Automatically retrying a send whose outcome could not be established.
- Any LLM involvement in technical judgement.
- Production environment diagnosis (the seam is built; the profile is not enabled).
- Live calls against the EPS API to "reproduce" a partner's failure.
- Fine-tuning, vector databases, queues, or any distributed infrastructure.

---

## 4. Phase 0 Findings — What Discovery Established

`server_issue_reply3/` was **empty**. This is a greenfield build. Per the boundary rule, the
only file read from `server_issue_reply2/` was its `.env`, used purely as a configuration
reference. No source, tests, or docs from that project were inspected, copied, or relied on.

### F1 — The documentation is available as structured JSON, not HTML

The official docs ship as a **baked bundle** inside the npm package
`@ekoindia/eps-context-mcp` at `package/data/eps.json` (816 KB). Discovery read v0.1.22;
the pin is now **0.1.24**, whose content hash is `4b18a8ba` (CLAUDE.md records the diff):

```
{ meta, topics: {auth, errors, pricing, environments, getting-started}, apis: [101], recipes: [4] }
```

Each of the 101 API entries already carries exactly the `EndpointSpec` shape we need:
`slug, method, path, headers[{name,required,description}], requestParams[{name,type,required,
description,example}], sampleRequest, responseFields, sampleSuccessResponse, errorScenarios,
docsUrl`.

**Consequence:** there is no HTML fetch/parse/normalise pipeline, and — critically for
determinism — no network call anywhere in the diagnosis path. Documentation ingestion is a
*snapshot* step: download the tarball, extract one JSON file, normalise it into an endpoint
registry, pin its `bundleVersion`, cache it on disk. The pinned version is part of the
determinism contract: a diagnosis is reproducible *for a given documentation version*, and
that version is stamped into every result.

### F2 — Staging credentials are FIXED CONSTANTS (owner-confirmed)

All six staging credential values are fixed and do not rotate:

```
STAGING_INITIATOR_ID · STAGING_USER_CODE (20810200) · STAGING_DEVELOPER_KEY
STAGING_SECRET_KEY   · STAGING_SECRET_KEY_TIMESTAMP · STAGING_AUTH_KEY
```

Every partner on UAT uses the same set. Therefore **all six are validated by exact string
equality against configuration** — the simplest possible deterministic rule:

```python
provided_user_code == profile.expected_user_code   # → VALID / INVALID / MISSING
```

In particular `STAGING_SECRET_KEY_TIMESTAMP` is a **constant, not a clock reading**. There is
no freshness window, no skew tolerance, and no recomputation for staging. A pleasant
consequence: **the staging rule set needs no access to the current time**, which removes the
last source of non-determinism from the engine. (`DiagnosisContext` still carries an injected
`now` for the future production profile, so no rule ever reads the clock itself.)

*This supersedes an earlier reading of mine.* On first inspection I noted that the stored
timestamp decodes to 2026-06-17 and that `topics.auth` says the timestamp is "current time in
milliseconds… must match server time", and concluded the pair was a stale sample. That is the
documentation's description of the **general** (production) signing mechanism; staging does not
enforce freshness and accepts the fixed pair indefinitely. The owner is the authority on this
and has confirmed it. The rules below implement the fixed-constant behaviour.

### F3 — The signing formula is deliberately not used, and never shared with partners

`topics.auth` documents `secret-key = base64(HMAC_SHA256(base64(access_key), timestamp_ms))`
and ships a test vector (which we verified reproduces exactly, and which also confirms that
`STAGING_AUTH_KEY` is the `access_key`).

Two decisions follow, both deliberate:

1. **No staging rule uses it.** Validation is exact-match against the fixed constants (F2).
   The formula and its test vector are retained in the docs snapshot purely as reference for
   the future `ProductionFoundation`.
2. **No reply ever contains it.** Owner instruction: many partners are not strong developers
   and a base64/HMAC formula is not actionable for them. Drafts state the **literal correct
   value** to use instead. `ALLOW_STAGING_SECRET_SHARING=true` permits this: staging
   credentials are shared UAT values, not per-partner secrets.

The formula is therefore explicitly on a **never-emit** list, checked by a test (§17).

### F4 — HTTP status codes map to causes in the docs

`topics.errors` is authoritative:

| HTTP | Documented meaning |
|-----:|--------------------|
| 403 | Incorrect **secret-key or timestamp** |
| 404 | Wrong request **URL** |
| 405 | Incorrect **HTTP method** |
| 415 | Wrong **Content-Type** header |
| 500 | Connectivity or URL misconfiguration |

Note what 403 does **not** mean: it is not evidence of a wrong `user_code`, `initiator_id`, or
`developer_key`. A separate `status` field carries *transaction-scope* codes (0 = success,
347 = insufficient balance, 463 = user not found, …) and arrives **inside an HTTP 200**.

**Consequence:** response analysis is two-level (transport vs. transaction), and a status code
*corroborates* an independently-found issue — raising its confidence — but never originates a
cause on its own.

### F5 — The port is a business rule, and the path prefix is per-environment

The docs give the sandbox base URL as `https://staging.eko.in/ekoapi/v3` — **no port**. Real
partner traffic requires `:25004`. Production's base is `https://api.eko.in/ekoicici/v3` — a
**different path prefix**.

**Consequence:** the port requirement is an explicit, configurable *business rule* tagged
`source=business_rule` rather than `source=documentation`, so a finding can honestly say where
its authority comes from. The version prefix is a per-environment profile value, never the
hardcoded constant `/ekoapi/v3`.

---

## 5. System Architecture

```
              ┌──────────────────────────────┐
              │        EVIDENCE LAYER        │   what the partner actually sent
              │  thread + attachments + OCR  │   (OCR/AI allowed HERE only)
              └──────────────┬───────────────┘
                             ↓
              ┌──────────────────────────────┐
              │   DETERMINISTIC RULE ENGINE  │   ← THE ONLY AUTHORITY
              │   docs registry + rules[]    │   pure Python. no LLM. no network.
              └──────────────┬───────────────┘
                             ↓
              ┌──────────────────────────────┐
              │     STRUCTURED DIAGNOSIS     │   all issues, rule ids, provenance
              └──────────────┬───────────────┘
                             ↓
              ┌──────────────────────────────┐
              │       LLM — DRAFTING ONLY    │   wording. cannot alter a fact.
              └──────────────┬───────────────┘
                             ↓
              ┌──────────────────────────────┐
              │  RECIPIENT · VALIDATE · GATE │   deterministic; the LLM is
              └──────────────┬───────────────┘   not consulted here
                             ↓
              ┌──────────────────────────────┐
              │  CLAIM → SEND → PERSIST      │   one reply, once, or a named
              └──────────────────────────────┘   reason why not
```

Two load-bearing properties:

1. **Every arrow points down, and the LLM sits strictly below the diagnosis.** The LLM consumes
   findings; it cannot produce, delete, or modify one.
2. **The boundary is enforced, not merely intended.** `app/diagnosis/` imports nothing from
   `app/llm/`, `app/ocr/`, `app/emailing/`, or any HTTP client — and a test asserts that
   import graph. Deleting the entire LLM layer leaves a complete, correct diagnosis.

## 6. Component Architecture

```
server_issue_reply3/
├── app/
│   ├── net.py          the one HTTP helper; nothing under diagnosis/ may import it
│   ├── config/         settings.py · environments.py · masking.py
│   ├── domain/         models.py · enums.py · errors.py
│   ├── emailing/       base.py · gmail.py · filesystem.py · mime.py
│   ├── attachments/    detect.py · extract.py · hashing.py · dimensions.py
│   ├── ocr/            base.py · groq.py · cache.py · budget.py · pipeline.py
│   ├── apidocs/        source.py · snapshot.py · registry.py · models.py
│   │                   guide.py · guide_parse.py · field_expectations.py
│   │                   field_values.py · identify.py · status_codes.py
│   ├── partners/       models.py · resolver.py · repository.py · fingerprints.py
│   │                   mysql.py · transport.py · developer_keys.py
│   │                   provisioning_store.py
│   ├── signing/        eps.py   (pinned to the published test vector)
│   ├── evidence/       extractor.py · curl_parser.py · normalizer.py · quoting.py
│   │                   text.py · repair.py · environment_statement.py
│   ├── diagnosis/      engine.py · context.py · models.py · registry.py · aggregation.py
│   │   ├── advisories.py · scope.py
│   │   └── rules/      url.py · method.py · authentication.py · signature.py
│   │                   headers.py · payload.py · response.py · sequence.py
│   │                   biometric.py · partner.py · access.py · service.py
│   │                   commands.py  (shared prerequisite-cURL builder)
│   ├── curlgen/        builder.py
│   ├── historical/     format_profile.py
│   ├── llm/            base.py  (ABC + NullLLMProvider) · claude_code.py · prompts/
│   ├── drafting/       drafter.py · templates.py · guard.py · outbound.py
│   ├── storage/        state.py
│   ├── observability/  logging.py · runlog.py · health.py
│   └── pipeline/       orchestrator.py · factory.py · sendgate.py · recipient.py
│                       answered.py · relevance.py · environment.py · locking.py
├── tests/              unit/ · golden/ · ocr_truth/
├── config/             service_advisories.json · production_status_codes.json
│                       field_expectations.json · endpoint_field_values.json
│                       guide_endpoints.json
├── scripts/            snapshot_docs.py · snapshot_guide.py · run_pipeline.py
│                       diagnose_file.py · derive_field_expectations.py
│                       ocr_calibrate.py · ocr_truth.py · gmail_authorize.py
│                       index_format.py · probe_staging.py · build_test_fixture.py
│                       cron_run.sh
├── deploy/             local.crontab · com.eko.issuereply3.plist   (installed nowhere)
├── data/               eps_bundle.json · ocr_cache/ · app.sqlite3 · logs/  (gitignored)
```

**Deviations from the proposed layout**, to avoid stdlib collisions and reader confusion:
`app/email/` → **`app/emailing/`** (Gmail MIME handling imports the stdlib `email` package
throughout; a sibling of that name is a trap waiting for the first mistaken import),
`app/documentation/` → **`app/apidocs/`** (distinct from the repo's prose docs), `app/curl/` →
`app/curlgen/`, and `app/response/` → **`app/drafting/`** (`response` collides conceptually
with the API *response* being analysed — a genuine source of confusion in a codebase that
models both).

### Responsibilities

| Component | Owns | Must not |
|---|---|---|
| `config` | Settings, env profiles, secret masking | Contain any literal secret |
| `domain` | Models, enums, typed errors | Import any adapter |
| `emailing` | `EmailProvider` ABC + Gmail adapter; thread normalisation; `send_reply`, the one outbound method | Hold a second outbound path, or decide *whether* to send |
| `attachments` | Type detection, text extraction, SHA-256 hashing | Call OCR directly |
| `ocr` | `OCRProvider` ABC + Groq adapter + content-hash cache | Know about email |
| `apidocs` | Bundle snapshot, endpoint registry, lookup, the reviewed Guide layer | Touch the network at diagnosis time; parse the Guide at diagnosis time (§11.10) |
| `evidence` | Parsing → `Evidence` with provenance | Judge correctness |
| `diagnosis` | Rules, engine, aggregation | Import llm/ocr/email/http — **asserted by test** |
| `curlgen` | Original + corrected cURL, masking | Invent missing values |
| `historical` | Derive a format profile from sent mail | Retain or surface reply *content* |
| `llm` | `LLMProvider` ABC + Claude Code adapter | Decide, add, or alter a finding |
| `drafting` | Findings → reply text, + fact guard | Send anything |
| `partners` | Production identity and the live credential lookup | Be reached from a rule — a rule receives an already-resolved partner |
| `signing` | The EPS secret-key derivation | Put the formula in anything a partner reads |
| `storage` | The idempotency store; the send claimed before the provider call | Infer a send outcome the provider did not report |
| `observability` | JSON logs, the operator run log, the health check | Log an unmasked secret |
| `pipeline` | Orchestration, the gates, the one send authorisation, idempotency, degradation | Hold business rules |

---

## 7. Data Flow

```
Gmail thread
   └→ Thread{messages[Message{body, attachments[]}]}
        ├→ body text ─────────────────────────────┐
        └→ Attachment → sha256 → cache? → OCR ────┤     (OCR/AI permitted here)
                                                   ↓
                                        Evidence[] (field, value, source, provenance)
                                                   ↓
                                        NormalizedRequest + NormalizedResponse
                                                   ↓
                            ════════ DETERMINISM BOUNDARY ════════
                                                   ↓
                          DiagnosisContext (request, endpoint, profile, docs version)
                                                   ↓
                     environment gate: staging? production? unknown?
                       production → refuse, hand to a human, stop
                                                   ↓
        ┌──────── rule registry: every rule runs, none suppresses another ────────┐
        │  url · endpoint · method · authentication · headers · payload · response │
        └───────────────────────────┬─────────────────────────────────────────────┘
                                    ↓
                     Aggregator → DiagnosisResult{issues[], missing_information[],
                                  docs_version, rules_version, diagnosis_id}
                                    ↓
                     curlgen (pure Python): original cURL + corrected cURL
                                    ↓
                     format profile (structure only, from our sent mail)
                                    ↓
                     LLM (ONE call, prose only) → fact guard → secret substitution
                                    ↓
                 recipient (envelope only) → outbound validation → should_send
                                    ↓
                 idempotency claim (committed) → messages.send → persist result
```

Everything above the determinism boundary may be fuzzy (OCR misreads happen). Everything below
it is pure, total, and reproducible.

## 8. Email Processing Flow

`EmailProvider` is an ABC with **five** methods: `list_thread_ids`, `get_thread`,
`get_messages`, `get_attachment`, and `send_reply`. Exactly one of them is outbound, and its
shape is part of the guarantee: it takes a `thread_id` and an `in_reply_to`, so it cannot be
used to start a conversation, and there is no `send`, `send_message`, `forward` or generic
`send_email` beside it that could address an arbitrary recipient.

`create_draft` is **gone**, not deprecated. Leaving it would leave two outbound paths, one of
them unguarded, which is what the single-path rule exists to prevent.

The Gmail adapter requests `gmail.readonly` plus `gmail.send`, and nothing wider — no
`gmail.compose`, no `gmail.modify`, no `mail.google.com`. `gmail.compose` was dropped when
drafting was: a scope granting a capability the code no longer has is a capability waiting
for somebody to re-add.

### 8.1 One call, not two

The send is `users.messages.send`, **not** `drafts.create` followed by `drafts.send`. The
two-call shape is tempting — it leaves an artefact a resume or a human could finish — and it
is wrong here. Two calls leave a window in which a draft exists and has not been sent, and a
crash in that window leaves something whose status cannot be read back: `drafts.get` resolves
a *trashed* draft perfectly well, so "the fetch succeeded" proves nothing about whether
anything went out. One call has one outcome, and that outcome is what the state store records.

### 8.2 Threading needs `threadId` **and** the headers

A sent reply attaches to its conversation via `threadId` plus RFC-822 `In-Reply-To` and
`References`, taken from the latest *inbound* message — answering our own last message would
thread the reply under our own text instead of the partner's question. Both halves are
required and they serve different readers: `threadId` files it in the conversation on our
side, and the headers are the only thing the partner's client understands, since it has never
heard of a Gmail thread id. Gmail also rejects `threadId` outright when the subject does not
match the thread, which is why the subject is passed through rather than regenerated in the
adapter.

### 8.3 Where the guarantee lives now

An earlier revision claimed sending was "impossible at the Google authorisation layer", and a
later one corrected that: Google publishes no scope permitting drafts without send either, so
the guarantee never came from consent. It still does not. It comes from confinement, and the
claim is now the stronger one — not *can this code send?* but *can this code send without
being authorised?*

Five properties, each a build failure in `tests/unit/test_send_boundary.py`:

1. `messages/send` appears in exactly one file, `app/emailing/gmail.py`. No `smtplib`, no
   `SMTP`, no `sendmail`, no `/drafts` endpoint, no mailbox-mutating call, anywhere.
2. `send_reply` is called from exactly one function in the tree, found on the AST rather than
   by grep so the *attribute* name is what is trusted rather than the variable it hangs off.
3. That function, `orchestrator._send_authorised`, is itself called from exactly one place,
   and the AST is checked to confirm `should_send` is consulted **before** it on statement
   order — a comment claiming "gated" is worth nothing.
4. No `create_draft` survives, and the interface declares exactly one outbound method.
5. `app/pipeline/recipient.py` never names `body`, `attachments` or `text`, so it cannot read
   message content, and `sendgate` imports no model, mailbox, database or clock.

That fifth property is the one that stops a partner — or anyone who can get a mail onto the
thread — choosing where our answer goes by writing an address into the text. `Reply-To` is
deliberately **not** honoured for the same reason: it looks like the correct header and is
attacker-controlled in exactly the way the body is.

### 8.4 The send sequence

```
diagnose (unchanged)
  → build the reply (unchanged: template, or a guarded rewrite)
  → recipient.for_thread(thread, thread_id)     envelope metadata ONLY
  → outbound.validate(body, profile, …)         refuses; never redacts
  → sendgate.should_send(…)                     ONE decision, ONE named reason
  → [armed?]                                    orchestrator, NOT the gate
  → state.claim_send(key)                       COMMITTED before the provider call
  → provider.send_reply(…)                      the only outbound call
  → state.record_sent / _failed / _ambiguous    the provider's own word
```

**Arming is decided outside the gate, deliberately.** Folding it in would make an unarmed run
report `SEND_BLOCKED_NOT_ARMED` for every thread and tell an operator nothing about which
ones would have gone. The gate answers "is this reply fit to send?"; the orchestrator then
answers "and are we sending today?" — which is what makes a dry run the review step that
replaced the human reading each draft.

### 8.5 Idempotency: the claim comes first

`processed_thread` was written *after* the act, so a process that died mid-send left no trace
at all. Under drafting that cost a duplicate draft somebody deleted. Under direct sending it
costs a partner two copies of the same reply, and there is no deleting that.

So `send_attempt` is keyed on a durable `idempotency_key = sha256(thread_id, in_reply_to,
diagnosis_id)[:32]`, and the row moves to `IN_PROGRESS` in its own committed transaction
*before* the provider is called. All three key components are needed: the thread identifies
the conversation, the `Message-ID` being answered means a partner who writes again is answered
again rather than silenced by our first reply, and the diagnosis fingerprint makes a re-run
over identical evidence a no-op. It is a hash rather than a joined string because a
`Message-ID` is partner-supplied text of unbounded length, and a primary key built from it
verbatim would be one malformed header away from a storage error on the path that prevents
duplicate mail.

`claim_send` uses `BEGIN IMMEDIATE` on a connection opened with `isolation_level=None`,
because it is a read followed by a write and sqlite3's implicit deferred transaction takes the
write lock too late to serialise two processes. The file lock in `pipeline.locking` cannot
cover this: `flock` only excludes processes on the same machine, and two cron hosts are
exactly the case it must survive.

| state | may another run send? | why |
|---|---|---|
| (no row) | yes | first attempt |
| `IN_PROGRESS` | **no** | a concurrent worker, or one that died holding the claim — and the pipeline cannot tell which, so it does not try |
| `SENT` | **no** | ever |
| `AMBIGUOUS` | **no** | the message may be in the partner's inbox already |
| `FAILED`, attempts < 2 | yes | the provider *stated* it did not send, so a retry cannot duplicate anything |
| `FAILED`, attempts ≥ 2 | **no** | a second confirmed failure is a condition with a cause |

A crash therefore leaves a row nothing automatic will clear. That is the cost of claiming
before sending and it is the correct direction — a row that reset itself would resend a mail
that may already have been delivered. `--health` reports the residue as the **send backlog**,
which is the only check in this system that can fail, because each row it names is one partner
not being answered and none of them resolves itself.

### 8.6 What the validator refuses, and the widening that was reverted

`app/drafting/outbound.py` runs on **every** reply, whatever produced it — the template path
is the fallback when the fact guard rejects a rewrite, so a check that only inspected
rewritten text would leave the text that actually gets sent unexamined. It refuses; it never
redacts, because a reply holding a value it must not hold has a bug behind it and stripping
the value would ship whatever else that code path got wrong.

It refuses on: a never-disclosable secret; an internal rule id; a path from inside this
system; a name of our own infrastructure; Python repr or traceback output; model or prompt
scaffolding; an unrendered template hole; and an empty body.

Three of those were narrowed after a false positive, and each narrowing is load-bearing:

| tried | why it was wrong |
|---|---|
| forbid the phrase **"Authenticator Key"** | Rejected seven golden production replies, every signature verdict among them. The partner *holds* their Authenticator Key and it is the documented input to the signature they generate; `rules/signature.py` has to be able to say "the secret-key header contains your Authenticator Key itself, rather than the signature derived from it". Naming a credential and disclosing it are different acts. The **value** is held by `never_disclose` |
| forbid `{param}`-shaped placeholders | 43 of the 101 documented paths carry one, the registry matches by template, and a reply legitimately quotes the documented path back. Only `${VAR}`, `%(name)s` and `{{jinja}}` are refused — shapes the EPS documentation never uses |
| sweep **every registered secret** when `allow_secret_sharing` is false | Blocked `samples/bbps_path_only`, a production ticket, on the fixed UAT `initiator_id` — quoted back as `Provided:` because the partner had pasted a staging cURL at production. That is `AUTH.SANDBOX_CREDENTIAL`, the most valuable finding on the ticket, and an `initiator_id` is the partner's own mobile number, registered so that *logs* mask it. A value the partner sent us, quoted back, is the diagnosis doing its job |

The rule that survived all three: **what may never be disclosed is a value the partner does
not already have** — our infrastructure, and the production Authenticator Key. Both are
`never_disclose`'s job, and the validator's secret sweep is therefore exactly
`drafter._contained`'s scope rather than a second, stricter policy. Keeping a production reply
from stating a *correct* secret is `allow_secret_sharing` acting on the templates one layer
up, and that is the owner-approved policy.

The general lesson, which this codebase has now recorded four times: **the absence of a
documented counterpart is not evidence that a value is wrong**, and a pattern written to catch
our own leak will catch a partner's legitimate value unless it is checked against real
replies. Every narrowing above came from running the golden suite and the real samples through
the validator, not from reading the regex.

### 8.7 `AmbiguousSend`

The most important type in Revision 3. A timeout, a dropped connection, a 429, a 5xx, an
unreadable response body, a 200 naming no message, or a message accepted onto a *different*
thread all leave the same question: did Gmail take it? Each of them raises `AmbiguousSend`
rather than returning a failure, so a caller that only checks `SentMessage.ok` cannot mistake
one for the other — a failure is safe to retry and this is not, and the two must not share a
code path.

Success is likewise the provider's own word and never an inference: nothing reports a send
without an explicit `SENT` **and** a message id. Reporting it on anything less is how a system
comes to claim it answered a partner it never wrote to.

Threads are fetched whole (`users.threads.get`), normalised to `Thread{thread_id,
messages[Message{message_id, sender, timestamp, subject, body, attachments[]}]}`, with quoted
reply-chains stripped so the same text is not re-extracted from six nested quotations.
Messages are ordered oldest-first, and **all** are fed to evidence extraction: a screenshot in
message 2 and a URL in message 5 must fuse into one request picture.

## 9. Attachment & OCR Flow

```
Attachment bytes
   → sha256 (attachment_hash — cache key and idempotency key)
   → magic-byte type detection (never trust declared MIME or extension)
   → PDF/text/JSON  → direct text extraction (no OCR, no tokens)
   → PNG/JPG/WEBP   → OCR cache lookup
                         hit  → reuse stored text, zero cost
                         miss → GroqOCRProvider → store → text
   → normalised text → evidence extraction
```

`OCRProvider` is an ABC; `GroqOCRProvider` is the first implementation. The cache is keyed on
content hash alone, so the same screenshot re-sent later, or in another thread, is never OCR'd
twice. Size is capped by `MAX_ATTACHMENT_SIZE_MB`; oversized or unsupported attachments are
recorded as skipped, with a reason, and processing continues.

OCR is **transcription, not judgement**. The Groq prompt asks for verbatim text only. It is
never asked "is this request correct?", and its output is never a finding — it is evidence that
the rule engine then judges.

### 9a. What a misread costs, and the three places that answer for it

Measured 2026-09-07 against the 41 real transcriptions in `data/ocr_cache/`, counting only
tokens whose correct value is verifiable without the original image: **82.0% — 11 wrong of 61
checkable tokens.** `ekoicici` 60% (6 wrong of 15), `developer_key` 50% (2 of 4), PAN 92%,
hostnames 24/24. Separately, 3 of 39 images returned nothing usable while the run log reported
**100% success** — every one of 2,256 `attachment.ocr` events said `ok: true`.

**100% transcription is not reachable and is not the target.** The errors are lookalike glyphs
— `I`/`l`, `O`/`0`, `S`/`5` — and the information is not in the pixels: two screenshots of the
*same* request gave signing secrets differing in five characters, so at most one can be right
and nothing in the image says which. The reachable target is 100% **decision** accuracy:
repair what comes from a closed set, abstain on what cannot be verified, and never accuse a
partner on the strength of a misread.

Three defects, all fixed:

| | |
|---|---|
| **G1** — a blank read reported as a success | The prompt said "if the image contains no text, reply with an empty string" and the model complied *literally*, with the two quote characters. `'""'.strip()` is truthy, so every emptiness check passed, `cache.put` wrote it, and the blank became a permanent hit. Fixed at four points: a `NO_TEXT_FOUND` sentinel mapped to `failed_reason`; one `looks_textless` predicate in `app/evidence/text.py` shared by `OcrResult.has_text` and `ExtractionResult.has_text`; `put()` gated on `ok and has_text`; and `"v": 2` in the cache payload, so version-1 entries read as misses and the three poisoned files self-invalidate. The orchestrator now degrades on ok-but-textless and logs `chars=` |
| **G2** — a one-glyph typo becomes a false accusation | `UrlApiVersionRule` compares the path prefix literally, while `context._endpoint_path` strips *any* `/<api>/v<n>` prefix without complaint — so a mangled prefix resolved the endpoint **and** fired `URL.API_VERSION` against the partner, and the corrected cURL reprinted the prefix so the command 404'd. `app/evidence/repair.py` snaps the first path segment onto a known API name; `builder.py` repairs it a second time for callers that supply no vocabulary |
| **G3** — a misread credential accused at CONFIRMED | A 31-character read of a 32-hex Developer Key fails the fingerprint comparison exactly as a wrong key does. `Evidence.ocr_only` plus a shape predicate on `CredentialSpec` produce an abstention where both hold |

**The repair's constraints are the design.** It lives in `app/evidence/repair.py`, is called from
`_fuse`, and holds **no vocabulary of its own** — `known_prefixes` defaults to `()`, and only
the orchestrator and `diagnose_file.py` supply the pair from the settings the profiles already
carry, so there is no second hardcoded copy of the prefixes (which `scope.PRODUCTION_PATH_MARKERS`
already is). It snaps the **first path segment only, never the version**: `v1`/`v3` is edit
distance 1 and both are live in production. The distance is a bounded Levenshtein rather than
`difflib`, because `SequenceMatcher.ratio()` is not a metric and has drifted across CPython
releases. A near-tie always abstains, which is how "never break a tie toward production" is
enforced structurally — the module is never told which prefix is production, so it cannot prefer
one.

**Ambiguity is computed on the canonical projection.** A partner who typed *and* screenshotted
one wrong URL agreed with themselves; repairing only the OCR copy would make them disagree,
cap the genuine fault to LIKELY through R-04 and emit a spurious ask. Both sides are snapped for
the *comparison* while only the OCR copy is snapped for what flows on — and only where the
disagreement involves OCR at all, since a one-glyph difference between two values a partner
**typed** is a real typo they made twice.

**Every rewrite is recorded.** `NormalizedRequest.repairs` is a sibling of `set_aside_calls`,
not a reuse — one means "evidence about a *different* call", the other "evidence about *this*
call we did not take at face value" — and `aggregate` merges it into `degradations`. Abstentions
are recorded there too, not only snaps.

**`tests/ocr_truth/` measures the property rather than the transcription.** Each case carries a
hand-typed `truth` and the OCR `read`, and the assertion is that diagnosing the read produces
the same findings as diagnosing the truth, permitting only a declared credential abstention.
Character error rate is printed and deliberately not gated. Two limits are declared as cases
and asserted to *still* fire, so a fix cannot pass unnoticed: a base64-shaped misread of a
`secret-key` is still reported as a mismatch (`I`/`l`, `O`/`0`, `S`/`5` are all legal base64
characters, so shape cannot separate it from a genuinely wrong signature), and a misread PAN is
undetectable because no PAN comes from a closed set we hold.

### 9b. Reading Postman's own chrome

Measured over the 15 cache entries showing Postman UI: **10 had a real `KEY VALUE` headers grid on
screen, and 2 of those 10 yielded no header at all.** Both defects were in the *parsers*, not in the
transcription — the OCR had read the rows correctly.

| what Postman renders | what OCR emits | what broke |
|---|---|---|
| the URL bar, with its **Send** button | `POST  <url>  Send` | `_HTTP_REQUEST_LINE` anchored the target to end-of-line, so the method was unreadable on **every** Postman screenshot |
| a row's **enable checkbox** | `[x] developer_key  <value>` | `_HEADER_ROW` required the line to begin with a letter |
| a **narrow value column** | `developer_keybecb1c…` | the gap between the columns is gone, so there is nothing for `[ \t]+` to match |
| a **44-character signature** in that column | `secret-key`⏎`YpmG6X…` | the value is on the next line, and every same-line pattern misses it |

The fixes widen each pattern by exactly one shape, and the **guards are the load-bearing half**: a
header called `secret-key` whose value is the word `is` would be worse than reading nothing, because
it puts a garbage credential into the evidence index and every verdict downstream is then about a
value nobody sent. So the trailing word after a URL is bounded at one; the no-gap split is allowed
only for names the header catalogue already knows and only with a value of 8+ characters; and a
wrapped value must be a single token on the immediately following line.

One trap worth keeping, because the first cut of the grid fix had it:
`_header_row_readings` returns a **list** of hypotheses rather than a first match. Keyed on
`A.match(line) or B.match(line)`, the no-gap pattern backtracked into a *shorter* known name —
`secret-key-timestamp` read as `secret-key` plus the value `-timestamp` — which then failed
`_HEADER_VALUE` and, having consumed the line, hid the wrapped-value reading behind it. A bad
reading must never be able to hide a good one.

## 10. Evidence Extraction Flow

Every extracted datum is an `Evidence` record carrying **where it came from**:

```python
Evidence(field="user_code", value="12345678", source=EvidenceSource.ATTACHMENT_OCR,
         message_id="18f…", attachment_id="ANGjdJ…", raw_excerpt="user_code: 12345678")
```

**Quoted text is excluded before anything is extracted.** This is not tidying. A partner
replying "we applied your changes but it still fails" quotes our previous reply, corrected cURL
and all; reading that back reports the request as correct, while the one wrong value they typed
themselves goes unnoticed. That failure is silent and confidently wrong, which is worse than
finding nothing — a missing value at least produces an honest "please share it". The trade is
accepted: a partner who pastes their request *inside* a quote block loses it and is asked again.

Extractors, in descending trust order: cURL parser (a real shell-word tokeniser, not a regex —
`--data-raw`, `-H`, line continuations, quoting), raw HTTP request/response parser, JSON body
parser (a brace-counting scanner, because a regex cannot match the nesting in a real response),
then loose key/value scanning, which reads a label anywhere in a line — `Correction — user_code:
12345678` is completely ordinary, and line-anchored matching would miss it.

Conflicts are expected — OCR misreads `0`/`O`, and a partner may show two attempts across
messages. The normaliser does not pick silently: it prefers the **latest message** then the
**highest-trust source**, records the conflict in `missing_information`, and marks the value
`ambiguous=True`. Any issue derived from an ambiguous value is capped at `LIKELY` confidence.
This is deterministic: the tie-break is a total order over (message index, source rank), not a
judgement call.

### 10.0a Reading the answer to our own question

The reply we send when auth headers are missing ends with "please send them so we can validate
the request", and partners answer it. Until 2026-09-09 almost none of those answers were read.

The label scanner accepted `:` and `=` and nothing else, so `Developer Key — ad81a1…` — an em
dash, which is simply what Outlook produces — extracted nothing. The consequence was not a
worse reply; it was **no reply at all**. With no new evidence the follow-up normalised to the
request we had already seen, produced the same `diagnosis_id`, and was skipped as a duplicate on
every run thereafter. A partner who did exactly what we asked got silence, and the run log said
`an identical diagnosis was already handled`.

The duplicate gate was not changed. Keying on the evidence is right; the bug was that the
evidence never moved. What changed is the set of shapes an answer may arrive in:

| | separator | value taken |
|---|---|---|
| **Strong** | `:` `=` `->` `=>` `→` `⇒` `—` `–` ` - ` `\|` | as written |
| **Weak** | ` is ` , a tab or two-plus spaces | only if it looks like a credential |
| **Bare** | label alone on its line, value on the next | only if it looks like a credential |

The strong/weak split is the whole design. A colon is evidence that a value follows; two spaces
are not, and `is` is ordinary English — "the developer key is not configured" has the same shape
as "the developer key is ad81a1…". So anything reached through a weak separator, or through a
bare label line, must first look like a value we actually issue: eight characters or more,
carrying a digit or a base64 marker. Every credential we hand out satisfies that; no English
word does.

Four guards earned their place by failing first, and each has a test that fails the build:

* **A dash may not cross a newline.** Our own ask is a bulleted list of labels. Let the dash
  reach the next line and `Developer Key` captures the next bullet as `Secret` — inventing a
  credential out of the mail that asked for one.
* **Arrows are matched before `[:=]`.** `Developer Key => …` matched the `=` branch and emitted
  `>` as the developer key. A miss is recoverable; a confidently wrong value reaches the partner
  as a fact about a value nobody sent.
* **A bare label line reaches exactly one line down, never past a blank.** Same rule the Postman
  grid reader holds, for the same reason: past a blank line is the next row, and reaching there
  attributes one field's value to another field.
* **Two label lines running together yield nothing.** `Developer Key` / `Secret Key` / one value
  is ambiguous, and pairing the value with the nearer label is a guess.

One-word non-answers (`_NON_ANSWERS`) are dropped everywhere. The value group captures a single
token, so `API Endpoint — shared by eko team` arrives as `shared`; emitted, it becomes the
request URL and the corrected cURL we hand back points at a host called `shared`.

### 10.1 Evidence is grouped per **call** before any field is compared

That total order decides between two candidates *for one field*. It cannot decide whether two
candidates describe the same call, and running it per field across every source at once is how
a screenshot of an unrelated request contributed the method, the endpoint and a stranger's body
fields to a request nobody sent. So candidates are grouped into **units** first — one pasted
command plus the text written under it — and a unit that *states* a different call is set aside
and recorded, never silently dropped.

Two properties make that grouping trustworthy, and each was a live defect first:

* **A pasted block belongs to the command it sits under.** A bulk audit is written as heading,
  request, response, repeated, and a pasted response names no URL — so before sectioning, every
  loose block merged into whichever call was chosen. One attachment carried 15 of them, which is
  why a reply reported an EMD-balance error against the activate endpoint. The loose scanners
  run once per section with everything outside blanked to spaces, so every offset and line break
  survives and the patterns behave exactly as they do on the whole text.
* **A section starts at its command's caption**, the same two lines `_call_outcome` reads. Cut at
  the command instead and every heading lands in the previous call's section — and the endpoint a
  heading *names* is what resolves a call whose URL does not.

Above three distinct endpoints the thread is a bulk audit rather than a ticket with a contrast in
it, and `normalize_calls` fuses one request **per call** so the reply can answer each (§14.3, and
`build_multi_draft`). Below that, one call is answered and the rest are set aside — deliberately:
a thread pasting the call that works beside the call that fails is a ticket about *one* call, and
splitting it would produce a section correcting a request the partner just called fine.

---

## 11. The Deterministic Rule Engine

This is the heart of the system, and the part with the strictest contract.

### 11.1 The environment gate — runs before any rule

One support mailbox receives **both staging and production** tickets, so the environment is
established from the request itself, never assumed from where the mail arrived.

This is the highest-stakes check in the system. The staging rules know exactly one correct
user code, one correct port, and one correct credential set. Applied to a production request
they would produce a confident, specific, and completely wrong instruction: *switch to the
staging credentials*. A wrong answer delivered with authority is worse than no answer.

Classification is a deterministic **ladder**, and every rung considered is recorded in
`EnvironmentVerdict.signals`, so "we could not establish it" is auditable rather than a shrug:

| Rung | Signal | Verdict |
|---|---|---|
| 1 | A production marker (host `api.eko.in`, or `/ekoicici/` in the path), **but** the request carries a fixed staging credential | `STAGING` — a staging request sent to the wrong host |
| 2 | A production marker and no staging credential matches | `PRODUCTION` |
| 3 | The URL's port equals `profile.base_port` for one environment | that environment |
| 4 | An exact match on a **fixed staging** `developer_key`, `secret_key` or `auth_key`, with no URL at all | `STAGING` |
| 5 | Host is the staging host | `STAGING` |
| 6 | The partner **says** which environment they are on, unambiguously | that environment, `from_statement` |
| — | Anything else | `UNKNOWN` |

Rung 4 answers a ticket with no URL — the largest cluster in the log — and it is not a new
kind of trust: rung 1 already treats the same evidence as strong enough to *override* a
production host marker. Only those three credentials count. `user_code` is published and
`initiator_id` is the partner's own mobile, so accepting either classified a foreign
production key plus the UAT `user_code` as `STAGING` — and a wrong `STAGING` verdict is the
expensive direction, because sharing is on and the reply then hands them UAT credentials as
the correct ones.

Rung 6 is the only one that reads **prose rather than the request**, which is why it is last
and why it carries a flag the others do not. The ticket it exists for was subject-lined
*"UAT Blocked: …"* and opened *"we are currently integrating … in your Sandbox/UAT
environment"*, and the reply asked whether the request was against staging or production.

Two rules keep it honest, and between them they are the whole of
`app/evidence/environment_statement.py`. **An environment named inside a plan is not a
statement about this request** — "so we can unblock this and move towards production" names
production, and a reader taking it at face value classifies a UAT ticket as production. Each
mention is judged in a four-word window and one sitting beside a word of intent is
discarded; judging by *sentence* was tried first and is worse, because "we tested in UAT
before going to production" is one sentence whose UAT half is a plain fact. And **two
environments surviving that filter means `UNKNOWN`** — not "production wins", not "the first
one wins".

`EnvironmentVerdict.from_statement` is what bounds the trust. A verdict reached this way is
good enough to *judge* the request and to stop asking a question the partner already
answered; it is not good enough to state a value. `may_share_secrets()` is false, and
`_expected_display` returns `WITHHELD` for the non-sensitive credentials too — believing the
statement first produced four numbered instructions quoting the UAT `initiator_id`,
`user_code` and a **fixed** `secret-key-timestamp`, and a fixed timestamp is bad advice in
either environment because it is computed per request. This is the same asymmetry that keeps
the staging *path prefix* off the ladder entirely; a statement earns a rung the prefix does
not only because the partner is telling us directly rather than copying a string out of the
docs.

Rung 3 reads `profile.base_port` rather than a constant pair. A hardcoded
`{25004: STAGING, 25002: PRODUCTION}` goes stale the moment `STAGING_BASE_PORT` is
overridden, which is the divergence `UrlPortRule` already records.

The staging path prefix is deliberately **not** a rung. `/ekoapi/` is as much a staging
marker as `/ekoicici/` is a production one and the symmetry is tempting, but the costs are
not symmetric — and where the prefix is corroborated by a matching fixed credential, rung 4
has already decided.

Rung 1 is the one that needs care. A production marker is not by itself proof of a
production ticket: the commonest way a staging partner reaches that state is by sending their
staging request to the production host by mistake — and refusing *that* ticket would mean
refusing precisely the error the system exists to catch. Their credentials settle it. Fixed
staging credentials in the request mean a staging partner who used the wrong host, and the URL
rules go on to tell them so. Absent that evidence, we do not guess.

The gate then acts:

* **`PRODUCTION`** → **diagnosed**, by the production rule set, against the partner the
  thread names. Refusing it was the behaviour until 2026-09-01 and is not it any more; see
  §21. What is still refused is a *mismatch* — a request whose detected environment is not
  the loaded profile's — which is what `ENGINE.ENVIRONMENT_SCOPE` produces, and it emits the
  `refused_production` outcome. A golden test asserts no staging credential and no staging
  port appears anywhere in that output.
* **`UNKNOWN`** → diagnose normally, and refuse to draft **only** when nothing
  environment-independent and `CONFIRMED` survives. Refusing whenever the environment was
  unknown was the largest outcome in the log — 43 against 11 drafts ever created — and it
  threw away every finding that did not depend on the environment: a wrong method, a
  required field, a `wadh`, a field the API's own `invalid_params` rejected. Where something
  does survive, `_environment_independent_view` drops every *dependent* verdict from the
  reply and appends one question. Withholding the credential *values* is not enough on its
  own: the URL rules state concrete constants, so a first cut drafted "please use
  staging.eko.in" and "port 25004" to a partner who might be live on production.
* **`STAGING`** → full diagnosis, values stated per §17.
* **No request at all** → `skipped_no_request_evidence`, its own outcome. A ledger request or
  a cyber complaint that names the Eko wallet passes the relevance marker and then has
  nothing to diagnose; it used to be counted as an environment failure, and a metric that
  cannot tell "we failed" from "there was nothing here" is one nobody acts on.

Because the gate lives inside `diagnose()` rather than in the pipeline, no caller can skip
it — including a future one that fetches threads from somewhere other than Gmail.

### 11.2 Definition of determinism

> Given the same normalised evidence, the same staging configuration, the same documentation
> version, and the same rule version, the engine always produces the same `DiagnosisResult`.

Enforced by construction:

| Requirement | How |
|---|---|
| No LLM | `app/diagnosis/` cannot import `app/llm/`; asserted by an import-graph test |
| No network | No HTTP client imported; registry reads a local cached file |
| No clock | Rules receive `context.now`; the staging rule set never reads it (F2) |
| No randomness | No `random`/`uuid4` in rules; `diagnosis_id` is a hash of the inputs |
| No mutation | Frozen dataclasses throughout; rules return new issues, mutate nothing |
| No dict-order leakage | Output sorted by a total order (§11.6) |
| Stamped inputs | Every result records `docs_version` and `rules_version` |

The property test is direct: `diagnose(x) == diagnose(x)`, plus a golden-file suite (§11.8).

### 11.3 `DiagnosisContext`

An immutable bundle assembled *before* any rule runs:

```python
@dataclass(frozen=True)
class DiagnosisContext:
    request:  NormalizedRequest            # what the partner sent
    response: NormalizedResponse | None
    endpoint: EndpointSpec | None          # resolved, or None
    endpoint_status: ValidationStatus      # VALID | UNCONFIRMED | MISSING
    profile:  EnvironmentProfile           # staging constants
    registry: EndpointRegistry             # local, offline
    evidence: EvidenceIndex                # field → Evidence, for provenance
    now:      datetime                     # injected; unused by staging rules
    docs_version: str
```

Endpoint resolution is a **context-building step, not a gating rule**. This matters: if it were
a rule that other rules depended on, a resolution failure would suppress the method and payload
findings. Instead resolution failure sets `endpoint_status=UNCONFIRMED`, and dependent rules
each emit an honest `UNCONFIRMED` issue of their own.

### 11.4 `ValidationRule`

```python
class ValidationRule(ABC):
    rule_id: str                  # stable, e.g. "AUTH.USER_CODE"
    category: IssueCategory
    authority: RuleAuthority      # DOCUMENTATION | BUSINESS_RULE | CONFIGURATION

    @abstractmethod
    def evaluate(self, context: DiagnosisContext) -> list[Issue]: ...
```

Rules are **pure**: no I/O, no shared mutable state, no side effects. Each returns zero or more
issues. A rule that finds nothing wrong returns `[]` — it does not return "OK", and it never
reports on a field the partner did not provide (§11.5).

`authority` is why a finding can be honest about its own basis: `METHOD.MATCH` is
`DOCUMENTATION`, while `URL.PORT` is `BUSINESS_RULE` on staging and `GUIDE` in production —
the profile answers, because the two environments learned the requirement from different
places (F5, and §3's C3).

The enum has **six** members: `DOCUMENTATION` · `GUIDE` · `VERIFIED` · `BUSINESS_RULE` ·
`CONFIGURATION` · `UNRESOLVED`. It had three, which is why `PRODUCTION_DIAGNOSIS_CASES.md`
documented a vocabulary the code could not express. No rule stamps `UNRESOLVED`, by design.
`tests/unit/test_authority.py` pins every rule's authority in a table.

### 11.5 Rule catalogue

**40 staging / 45 production**, pinned by `tests/unit/test_engine_core.py`. The
authoritative list is `app/diagnosis/registry.py` and the authoritative authorities are
`tests/unit/test_authority.py`, which fails until a new rule is added to its table — the
table below is generated from both and is here so the *shape* of the engine is readable in
one place.

| Rule id | Registries | Authority |
|---|---|---|
| `PARTNER.RESOLUTION` | production | CONFIGURATION |
| `PARTNER.FOREIGN_CREDENTIAL` | production | VERIFIED |
| `URL.NO_URL` | both | CONFIGURATION |
| `URL.MALFORMED` | both | CONFIGURATION |
| `URL.NO_HOST` | both | CONFIGURATION |
| `URL.HOST` | both | CONFIGURATION |
| `URL.PORT` | both | BUSINESS_RULE (staging) / GUIDE (production) |
| `URL.API_VERSION` | both | CONFIGURATION |
| `URL.ENDPOINT` | both | DOCUMENTATION |
| `METHOD.MATCH` | both | DOCUMENTATION |
| `AUTH.USER_CODE` | both | CONFIGURATION |
| `AUTH.INITIATOR_ID` | both | CONFIGURATION (staging) / VERIFIED (identified partner) |
| `AUTH.DEVELOPER_KEY` | both | CONFIGURATION (staging) / VERIFIED (identified partner) |
| `AUTH.AUTH_KEY` | both | CONFIGURATION |
| `AUTH.SECRET_KEY` | both | CONFIGURATION (staging) / DOCUMENTATION (production) |
| `AUTH.SECRET_KEY_TIMESTAMP` | both | CONFIGURATION (staging) / DOCUMENTATION (production) |
| `AUTH.AUTH_KEY_EXPOSED` | production | BUSINESS_RULE |
| `HEADER.REQUIRED` | both | DOCUMENTATION |
| `HEADER.CONTENT_TYPE` | both | DOCUMENTATION |
| `PAYLOAD.REQUIRED_FIELD` | both | DOCUMENTATION |
| `PAYLOAD.REQUIRED_QUERY_PARAM` | both | DOCUMENTATION |
| `PAYLOAD.REQUIRED_PATH_PARAM` | both | DOCUMENTATION |
| `PAYLOAD.UNDOCUMENTED_FIELD` | both | DOCUMENTATION |
| `PAYLOAD.TYPE` | both | DOCUMENTATION |
| `PAYLOAD.PREREQUISITE_LOOKUP` | both | DOCUMENTATION |
| `PAYLOAD.LOOKUP_ID` | both | DOCUMENTATION |
| `PAYLOAD.CONDITIONAL_FIELD` | both | DOCUMENTATION |
| `PAYLOAD.AADHAAR_ENCRYPTION` | both | DOCUMENTATION |
| `PAYLOAD.FIELD_SHAPE` | both | DOCUMENTATION |
| `PAYLOAD.API_REJECTED_FIELD` | both | BUSINESS_RULE |
| `PAYLOAD.CONSTRAINT` | both | DOCUMENTATION |
| `PAYLOAD.WADH` | both | GUIDE |
| `RESPONSE.HTTP_STATUS` | both | DOCUMENTATION |
| `RESPONSE.TRANSACTION_STATUS` | both | DOCUMENTATION |
| `RESPONSE.DATA_SHAPE` | both | DOCUMENTATION |
| `SEQUENCE.PREREQUISITE_NOT_MET` | both | DOCUMENTATION |
| `ACCESS.IP_WHITELIST` | production | BUSINESS_RULE |
| `SERVICE.ADVISORY` | both | BUSINESS_RULE |
| `SERVICE.AVAILABILITY` | both | GUIDE |

Eight of these read a source that was on disk, pinned and unread until 2026-09: the
per-endpoint `responseTypes` and `errorScenarios` behind the two response rules; the 31
documented `next` slugs behind `SEQUENCE.PREREQUISITE_NOT_MET`; the query and path parameters
behind `PAYLOAD.REQUIRED_QUERY_PARAM` / `_PATH_PARAM`, of which **98 required parameters
across 59 endpoints** had been discarded at load; the published descriptions behind
`PAYLOAD.CONDITIONAL_FIELD` and `PAYLOAD.AADHAAR_ENCRYPTION`; `parameters_vary` behind
`PAYLOAD.PREREQUISITE_LOOKUP`; and the Integration Guide's availability table behind
`SERVICE.AVAILABILITY`.

Six decisions in that table are load-bearing and each is recorded where it is enforced:

* **`URL.ENDPOINT` never says a path is *wrong*** — only that it could not be confirmed.
  Two Eko documents give different paths for the same 27 Touras APIs (§3's C2, decision D2),
  and telling a partner to change the one that works is the most expensive mistake available.
* **`PAYLOAD.UNDOCUMENTED_FIELD` is `LIKELY`, never `CONFIRMED`**, and is silent both where
  the documentation says the parameter set is open and where the endpoint came from the
  Guide layer. It is a statement about our snapshot, not about the request.
* **`PAYLOAD.REQUIRED_FIELD` is body-only.** Every sentence it writes says "request body",
  so with query parameters loaded it would have reported one missing from a body the partner
  never sent.
* **`SEQUENCE.PREREQUISITE_NOT_MET` requires a pasted response** and never fires on the
  endpoint's documented success. Sequencing is not detectable from a request alone.
* **`PAYLOAD.AADHAAR_ENCRYPTION` is endpoint-scoped, from the endpoint's own description.**
  `aadhar` is a plain twelve-digit number on `activate-aeps-fingpay` and the DMT/PPI OTP
  calls and RSA ciphertext on the six AePS eKYC and transaction calls; reading the
  description is what makes "never fire on activate" true by construction rather than by
  somebody maintaining a list.
* **`PARTNER.FOREIGN_CREDENTIAL` produces no draft.** Two Developer Keys in one thread means
  at least one is not this partner's, and confirming or quoting a foreign key is a disclosure
  that cannot be taken back. It refuses with `refused_foreign_credential` and a person
  decides.

Header **names** compare case-insensitively (HTTP semantics); credential **values** compare
exactly. Undocumented constraints are never invented: where the spec is silent the payload
rules emit *"Unable to validate — the documentation does not specify this constraint."*

### 11.6 Five states, not a boolean

```python
class ValidationStatus(Enum):
    VALID          # checked and correct
    INVALID        # checked and wrong
    MISSING        # partner did not provide it — NOT "correct"
    UNCONFIRMED    # cannot determine (e.g. endpoint unresolved)
    NOT_APPLICABLE # rule does not apply to this endpoint
```

The distinction is the whole point. Absent evidence must never render as "correct": if no
`user_code` appears anywhere, the result is `MISSING` and the draft *asks* for it. Being
deterministic is not the same as pretending to know — `UNCONFIRMED` is a first-class, fully
deterministic outcome.

### 11.7 Aggregation — no rule suppresses another

```python
issues = []
for rule in registry.ordered_rules():          # fixed, declared order
    try:
        issues.extend(rule.evaluate(context))  # isolated
    except Exception as exc:
        issues.append(rule_error_issue(rule, exc))   # recorded, never swallowed
return aggregate(issues)
```

**Every rule runs, always.** Execution order is fixed for reproducibility but does **not**
determine what is reported: a wrong host does not stop the method, auth, header, payload, or
response rules. The canonical case — wrong host + wrong port + wrong user code + wrong method +
missing header — must yield **five** independent issues, and a golden test pins exactly that.

A rule raising is itself recorded as a `RULE.ERROR` issue rather than aborting the run, so one
bug cannot cost the other findings.

Output order is a total sort over `(confidence, category rank, rule_id, field)` — never
dictionary or set iteration order, which would break byte-identical reproducibility.

### 11.8 Confidence, and its relationship to status

`CONFIRMED` — a direct comparison against configuration or documentation succeeded.
`LIKELY` — derived from ambiguous evidence (OCR conflict), or corroborated only by a status code.
`UNCONFIRMED` — insufficient evidence to decide.

`ValidationStatus` says *what the check concluded*; `Confidence` says *how much we trust the
evidence it ran on*. Both are recorded, because "INVALID / LIKELY" (probably wrong, from a
blurry screenshot) and "INVALID / CONFIRMED" (definitely wrong, from pasted text) deserve
different wording in a reply.

### 11.9 Golden test cases

Fixed cases with committed expected results, serving as the regression suite. The authoritative
list is `ALL_CASES` in `tests/golden/cases.py` — **deliberately not a count in this
paragraph**, because the one that used to be here said "thirteen" against a real twenty-seven
for long enough that the number stopped being read. There are 43 today.

Each stores its input evidence plus the exact serialised `DiagnosisResult`. Any diff is either
a deliberate rule change (regenerate in the same commit and explain it) or a regression.
`GOLDEN_REGENERATE=1` is refused under CI.

Two guards make the suite mean something beyond byte equality:

* `test_golden_case_intent` re-asserts each case's declared `expect_rules` **independently of
  the snapshot**, so a wrongly regenerated file cannot quietly redefine what the case is for;
* `test_every_rule_that_can_fire_has_a_golden_case`
  (`tests/unit/test_config_consistency.py`) fails when a registered rule appears in no golden
  file at all. Rules are exempt only with a reason that is a fact about the harness:
  `PAYLOAD.FIELD_SHAPE` and the three `endpoint_field_values.json` readers
  (`PAYLOAD.KNOWN_VALUE`, `PAYLOAD.DOCUMENTED_EXAMPLE_REJECTED`, `PAYLOAD.ALSO_CHECK`) need
  reviewed tables `from_bundle` does not load, and the two `SERVICE.*` rules need an advisory
  registry it deliberately does not pass — a golden file must not change when somebody edits a
  short-lived outage list. `HEADER.REQUIRED` is exempt because **zero** of the 101 documented
  endpoints require a header it would report on, and a test measures that rather than assuming
  it. Each exempt rule is covered end to end by a unit file instead
  (`test_field_expectations.py`, `test_field_values.py`, `test_advisories.py`,
  `test_guide_layer.py`).

A production case is not fully described by its request: production credentials are
per-partner, so each carries the `PartnerResolution` it is judged against, and a fixed
`PROD_NOW` so a timestamp verdict never changes with the calendar.

### 11.9a `endpoint_field_values.json` — what a field actually accepts

Sibling of `field_expectations.json`, and the two answer different questions. That one asks
*what shape does the documentation say this value has?* and is **derived** from the bundle.
This one asks *what does the API actually take?*, and it cannot be derived from anything: the
whole reason an entry exists is that the documented example is not the answer.

Three rules read it, and they are deliberately of three different strengths:

| Rule | Fires when | Confidence |
|---|---|---|
| `PAYLOAD.KNOWN_VALUE` | the API named a field in `invalid_params` and the table records what it accepts | `CONFIRMED` — the API named the field itself, and the value is one somebody observed working |
| `PAYLOAD.DOCUMENTED_EXAMPLE_REJECTED` | the value it rejected is the one **our own page** prescribes | `CONFIRMED`, `NOT_APPLICABLE` — nothing in their request is wrong |
| `PAYLOAD.ALSO_CHECK` | the partner reported a status this endpoint has other known causes for, and we could not check them | `UNCONFIRMED` — never a claim about the cause |

`PAYLOAD.API_REJECTED_FIELD` **stands down** for a field `KNOWN_VALUE` answers. It reports the
same symptom and can say nothing more about it, and `_dedupe` keys on `(rule_id, field)` so it
would not have collapsed the pair — one symptom with two owners is how a partner gets two
headings saying different things about one field.

**An entry is inert until `reviewed: true`, and the second rule is reviewed rather than derived
because the golden suite said so.** The first cut compared the rejected value against the
endpoint spec's own `example` for every field on every endpoint, needing no config at all — and
it fired on `prod_029`, where a partner sent `pan: ABCDE1234F` to the PAN-verification API and
got *"The pan format is invalid."*. That example is a specimen of the **shape**: it is nobody's
PAN and was never meant to verify, so its rejection says nothing about our documentation. The
same holds for every field carrying the partner's own data — a PAN, an Aadhaar, a mobile, an
account number — and which fields are the other kind (a device model, a bank code, an enum)
cannot be read off the bundle.

The two halves of an entry are independent, and the third state is the interesting one: a
`documented_example_rejected` **without** `accepted` means we know our page is wrong and cannot
say what works, which is what makes `build_draft`'s `refused_our_end` reachable. Where an
accepted value *is* on record the drafter answers instead — "send this instead; our page is
wrong and we are correcting it" implies no work nobody did and will not fail on retry, so
neither half of the standing rule's justification holds. The Guide layer already argues the
same way about this endpoint, where a blanket our-end advisory is reviewed **false**.

`also_check` is the weakest thing in the file by design. `production_status_codes.json` says
461 corroborates nothing and that stands: an entry says only *this is a known cause of exactly
this status on exactly this endpoint, and nothing in the thread let us check it*. `owned_when`
names the request fields whose presence means `PAYLOAD.LOOKUP_ID` or `HEADER.CONTENT_TYPE` can
judge it properly, and it stays silent then.

### 11.10 The Guide registry layer — two documents, one registry

The endpoint registry is built from the published EPS bundle. It is not the only document Eko
has: `docs/API_Integration_Guide.txt` describes 27 Touras verification APIs, and **25 of them
exist in neither their new nor their previous form in the bundle**. Before this layer they
resolved to nothing, so `URL.ENDPOINT` reported "we cannot confirm this endpoint" — which then
suppressed the method check *and* every payload check, because both are answered from the spec.

Three properties, and each is a decision rather than a mechanism:

**No runtime parse.** `scripts/snapshot_guide.py` reads the Guide once and writes
`config/guide_endpoints.json`; `app/apidocs/guide.py` loads that. `guide_parse.py` is never
imported on the diagnosis path. The Guide lives in the parent repository, so parsing it at
diagnosis time would couple a deployed service to a file it does not ship and make a verdict
depend on which copy of a Word export happened to be on the box (decision D3).

**An entry is inert until `reviewed: true`,** exactly as in `field_expectations.json` and for
the same reason: a parser mining a hand-written document is how an invented fact reaches a
partner. The reviewed count is printed by `--health`, because an unreviewed table silently
disables a whole feature and nothing else would say so. Two entries ship *unreviewed* on
purpose — the ISSUES section's two platform defects — with the reason written into the file.

**A documented entry always wins.** Where both documents describe an API the bundle states its
whole parameter set with types, requiredness and descriptions while the Guide states one
input, so the merge is not a judgement call. A Guide-only entry carries
`EndpointSpec.source = GUIDE`, and every rule that reads a *parameter set* asks
`enumerates_parameters` before speaking: `PAYLOAD.UNDOCUMENTED_FIELD` stays silent (decision
D4), only the API Summary's primary input is `required`, and no `docs_url` is offered because
`GUIDE` means authoritative and **not** linkable.

`docs_version` becomes `<bundleVersion>+<guide_sha256[:8]>`. A diagnosis states the
documentation version it was produced against, and the bundle version alone stopped being that
statement the moment a Guide entry could resolve an endpoint.

The same snapshot feeds `SERVICE.AVAILABILITY`: the Guide marks 10 of the 27 APIs *Not
working* — "integrated but the upstream currently returns an error" — which is our end, so
those route to `refused_our_end` rather than into a list of corrections. Each derived advisory
carries `since`, because the Guide dates its own table only as "at the time of writing" and a
stale entry suppresses drafts for a healthy endpoint. The asymmetry that settles it: a stale
"not working" costs one manual reply on an endpoint that resolved to *nothing* before this
layer existed, while the other direction tells a partner their correct request is wrong during
our own outage.

52 of the Guide's 54 method/path declarations resolve. The two that do not are its
self-contradicting AePS section headings, whose own sample cURLs use different paths — §3's C4,
recorded so nobody "fixes" the registry to match a heading.

## 12. `DiagnosisResult` and `Issue`

```python
DiagnosisResult(
    environment="staging", diagnosis_id="…",       # hash of inputs, not a uuid
    docs_version="e6084a34", rules_version="1",
    original_request=…, corrected_request=…,        # original never overwritten
    issues=[…], missing_information=[…], degradations=[…],
)

Issue(
    issue_code="WRONG_USER_CODE", category=IssueCategory.AUTH, field="user_code",
    status=ValidationStatus.INVALID, provided_value="12345678", expected_value="20810200",
    rule_id="AUTH.USER_CODE", authority=RuleAuthority.CONFIGURATION,
    confidence=Confidence.CONFIRMED, evidence_reference=EvidenceRef(message_id=…, attachment_id=…),
    explanation=…, solution=…,
)
```

Every issue carries all ten fields; `Issue` cannot be constructed without `rule_id`,
`status`, `confidence`, and an evidence reference. That constraint is what makes the system
able to answer *"why did you report this?"* without any LLM reasoning.

`expected_value` for secret-bearing fields is governed by §16.

## 13. cURL Reconstruction — Deterministic

Built entirely in Python; the LLM is not involved in producing it.

```
Evidence → NormalizedRequest → correction rules (CONFIRMED issues only) → cURL text
```

- **Original**: exactly what the partner appears to have sent, wrong values intact. The body is
  reproduced **verbatim** rather than re-serialised from the parsed fields — re-serialising
  sorts the keys and reformats the JSON, so a partner reading "this is what you sent" would see
  something they did not send. (Header *names* are normalised; their order carries no meaning
  in HTTP.) Never repaired, never overwritten.

## 14. LLM Flow — Drafting Only

`LLMProvider` ABC. `ClaudeCodeProvider` shells out to the Claude Code CLI in headless mode
(subscription, no API key). `NullLLMProvider` returns deterministic canned output and is what
the whole test suite uses.

### 14.1 The contract

The LLM receives a finished diagnosis and returns prose:

```json
{
  "task": "Convert this verified diagnosis into a professional partner-facing email draft.",
  "diagnosis": { "issues": [ { "code": "WRONG_USER_CODE", "field": "user_code",
                               "provided": "12345678", "expected": "20810200",
                               "status": "INVALID", "confidence": "CONFIRMED" } ] },
  "relevant_evidence": {},
  "relevant_endpoint_documentation": {},
  "format_profile": {"greeting": "…", "sign_off": "…", "issue_style": "numbered"},
  "corrected_curl": "…built in Python…"
}
```

It may improve wording, clarity, structure, and explanation. It may **not** add, remove, or
alter an issue code, field, provided value, expected value, status, confidence, or the cURL.

### 14.2 The guard makes that enforceable

A prompt instruction is not a control. After generation, `drafting/guard.py` re-checks the
draft against the diagnosis: every technical value quoted in the prose must appear in the
findings, the issue count must match, and no expected value may differ by a character. A
violation — `20810201` where the diagnosis said `20810200` — **fails the guard**, is logged
with the diff, and the draft falls back to the deterministic template. The LLM cannot corrupt
a fact, because a corrupted fact never reaches the reviewer.

### 14.3 One call per thread

A hard constraint: the Claude Code CLI has **no cross-invocation prompt caching**, so N small
calls cost N full prompt re-sends. Drafting is therefore a single consolidated call. What goes
in: the findings, **one** endpoint spec (never the 101-entry registry), the small
`FormatProfile` (§15 — never the text of a past reply), and secret **placeholders** (§17).
Nothing else.

If the LLM is unavailable, the template path produces a complete, correct — if plainer — draft.
Diagnosis quality is entirely unaffected.

**A bulk-audit reply makes no LLM call at all.** `build_multi_draft` renders one section per
call from the template, and deliberately does not offer the result for rewrite: the fact guard
(§14.2) compares a candidate against **one** `DiagnosisResult`, and across several it cannot
tell a fact *moved between sections* from one left alone — which is the single thing it exists
to catch. A template reply that is correct beats a rewritten one nothing can check.

## 15. Reply Format, Learned From Our Sent Mail

We read our own sent replies for exactly one thing: **the shape of the email.** Not the
content, not the technical claims, not example answers.

A scheduled pass (`scripts/index_format.py`, **not** per email) over sent support mail in the
last `HISTORY_LOOKBACK_DAYS` extracts a single small `FormatProfile`:

```python
FormatProfile(
    greeting="Dear Partner,",           # vs "Hi <name>," — whichever we actually use
    sign_off="Regards,\nEko Support Team",
    issue_style="numbered",             # numbered | bulleted | prose
    includes_corrected_request=True,
    opening_sentence=…, closing_sentence=…,
    typical_issue_lines=3,              # how terse each item usually is
)
```

That is the whole artefact — a few fields describing structure. **No reply body is retained**,
and none is ever shown to the LLM.

**Why the narrowing.** Past reply *content* is a liability, not an asset. It may be out of
date; it may quote a value that has since changed; and fed to a model as an "example", it is
the single most likely route by which a stale fact re-enters a fresh reply. Retrieval of
example replies also grows the prompt and the blast radius for no gain, since the facts are
already settled by the time drafting begins.

So the division is absolute:

> **The documentation is the only source of truth for *what* we say.
> Our sent mail is the only source of truth for *how* we say it.**

A consequence worth stating: the deterministic template already encodes a format, so the
profile only *adjusts* it. If format indexing has never run, drafting works unchanged.

The drafter renders: greeting → acknowledgement → numbered issues (provided / expected / fix)
→ which credentials were already correct → corrected cURL → retry instruction → a link to the
endpoint's documentation → sign-off.

## 16. Secrets in Findings and Drafts

Three distinct questions, three distinct answers.

**May the engine compare secrets internally?** Yes. Exact-match against configuration.

**May a secret reach the LLM?** No. Prompts carry opaque tokens such as
`{{SECRET:STAGING_SECRET_KEY}}`. The real value is substituted **after** generation, by
deterministic code. So the draft can contain the value the partner needs while the value never
leaves the process into a subprocess prompt — and this holds regardless of the sharing policy.

**May a secret appear in the final draft?** Two independent gates, and conflating them was a
real bug:

* **the environment must be confirmed** (§11.1). If we cannot tell which environment a partner
  is on, *every* staging value is withheld — not merely the secret ones. Telling someone who
  might be on production to use the staging initiator ID is bad advice regardless of how
  sensitive that value is; the reply asks them to confirm the environment instead.
* **the policy must allow it.** `ALLOW_STAGING_SECRET_SHARING` (currently `true`,
  owner-confirmed) governs only the *sensitive* subset, once the environment is confirmed.
  Because staging credentials are fixed, shared UAT values (F2), a confirmed-staging draft may
  state the literal correct value — precisely what an unblocked partner needs. Under `false`,
  the draft says *"the secret-key provided does not match the configured staging credential"*
  and the value is withheld.

Two hard rules regardless of policy:
- **The HMAC signing formula is never emitted** (F3, owner instruction) — it is on a
  never-emit list checked by a test. Drafts give literal values, not derivations.
- **Production credentials are never emitted**, under any policy.

## 17. Security Architecture

- Secrets live only in `.env` (already covered by the repo's root `.gitignore`: `.env` and
  `.env.*` ignored, `!.env.example` the one exception — verified, no change needed).
- `Secret` wrapper whose `__repr__`/`__str__`/`__format__` return `***`, so a secret cannot
  leak through an f-string, a log line, or a traceback frame. Unwrapping is explicit
  (`.reveal()`), which makes every intentional use greppable and reviewable.
- A logging filter masks known secret values anywhere in a record, as defence in depth.
- **Byte-scan redaction with `latin-1`, not `errors="ignore"`**, and secret patterns are
  **never anchored with `\b`** — `_` is a word character, so a `\b`-anchored pattern silently
  skips a key abutting an underscore. Redaction must fail *closed*.
- Partner-supplied credential values are masked in logs (they may appear in findings, since
  telling a partner what they sent is the point).
- Attachment processing is hardened: size caps, magic-byte detection, no archive expansion, no
  execution, no following of URLs found inside attachments.

## 18. Error Handling

Every external dependency degrades rather than aborting. The rule: **partial evidence produces
a partial diagnosis; it never produces a wrong one.** Degradations are recorded in the result.

| Failure | Behaviour |
|---|---|
| Gmail unavailable | Abort run, exit non-zero, nothing partially written |
| Attachment download fails | Skip it, record in `missing_information`, continue |
| OCR / Groq fails or rate-limits | Bounded retry, then body-text-only diagnosis |
| Docs bundle missing/corrupt | Last good cache; if none, doc-dependent rules → `UNCONFIRMED` |
| LLM unavailable/timeout | Deterministic template draft |
| Fact guard fails | Template draft, violation logged |
| Malformed URL / cURL / JSON | Becomes a *finding*, not a crash |
| A rule raises | `RULE.ERROR` issue; other rules unaffected |
| The send gate blocks | `withheld_*`, with the reason; the diagnosis is persisted and readable |
| Provider refuses the send | `send_failed`; persisted as `FAILED`; re-attempted at most twice |
| **Send result unconfirmed** | `send_result_unknown`; persisted as `AMBIGUOUS`; **never retried**, because the partner may already have it. `--health` reports it as backlog |
| A crash between the claim and the send | The row stays `IN_PROGRESS` forever, deliberately. One thread stops being answered; no partner gets two copies |
| No idempotency store (`--no-state`) | `withheld_no_idempotency_store` — the run becomes a dry run rather than an unprotected send |

Typed exceptions in `domain/errors.py`; no bare `except` outside the two isolation points above.

## 19. Observability

Structured JSON logs, one event per stage, correlated by `thread_id` + `diagnosis_id`,
recording: messages read, attachments processed (hash, cache hit/miss), endpoint resolved,
**which rules fired and which stayed silent**, issues found, whether the LLM was invoked and
why, guard outcome, per-stage duration, and every degradation. Secrets never appear —
guaranteed by the `Secret` type and the masking filter, and asserted by a test.

Because rule ids are stable, "which rules fired" is a queryable audit trail: a finding can
always be traced to a named rule and a named evidence source.

## 20. Scalability

A modular monolith with clean seams. Ingestion → evidence → diagnosis → drafting communicate
through typed models and could be split across a queue without touching a rule. Growth is
absorbed by design: OCR cached by content hash, docs cached on disk, historical prompt size
fixed at `k`, processing idempotent on `thread_id` and `attachment_hash`. The rule engine is
pure CPU and embarrassingly parallel. At 10k/day the LLM call is the bottleneck and the fix is
a worker pool over the same orchestrator — no domain change.

## 21. Production Support

**Built.** Production tickets are diagnosed, not refused. The case catalogue is
`PRODUCTION_DIAGNOSIS_CASES.md`; this section is the architecture behind it.

The seams held. Evidence model, rule engine, aggregator, cURL builder, historical retrieval,
drafting and pipeline are structurally unchanged, and no existing rule body was rewritten —
the profile supplies what differs, exactly as §16 intended.

### 21.1 What actually differs

Three things, and none of them is "staging with different constants":

1. **Credentials are per partner.** A partner must be identified before any credential
   comparison means anything, and resolving to the wrong partner produces a specific,
   confident, wrong instruction. Hence a whole new stage.
2. **The signature is derived, not stored.** `base64(HMAC-SHA256(timestamp, base64(access_key)))`,
   verified against the published test vector in `tests/unit/test_signing.py` before anything
   was built on it. So it is checkable by *recomputation* — no clock, no stored value, and the
   strongest verdict in the system.
3. **Failure modes that do not exist in UAT.** IP allowlisting, Aadhaar RSA encryption, agent
   onboarding and eKYC state, and live `v1`/`v2` endpoints.

### 21.2 Where each credential really comes from

This is the part that shaped the design, and it is not what the specification assumed.

| Credential | Source | Consequence |
|---|---|---|
| `initiator_id` | MySQL `ekocsp.CellNumber` | Behind two SSH hops. Repository abstraction; local store today |
| Authenticator Key | MySQL `serviceproviderauthenticator.password`, base64→UUID | Same. Absent ⇒ signature verdicts are `UNCONFIRMED`, never a guess |
| `developer_key` | **3scale** application User Key — *not* MySQL | Verified by `sha256[:16]` **fingerprint**; the key itself is never held |
| `user_code` | Returned by the Onboard User API, per network | **Not a static credential.** `NOT_APPLICABLE`, never compared |

### 21.3 The shape

```
classify_environment()            ← staging profile: only it holds the UAT constants
        │                            that distinguish "production ticket" from
        │                            "staging partner who used the wrong host"
   PRODUCTION
        │
resolve(thread, request, …)       ← app/partners/resolver.py, whole-thread
        │
ProductionFoundation(credentials) ← per ticket, built from the resolved partner
        │
diagnose(context, production_registry())
```

Both passes live in `app/pipeline/environment.py`, shared by the orchestrator and
`scripts/diagnose_file.py` so the debugging tool cannot disagree with the pipeline.

### 21.4 The strategies, and the one that is not a strategy

`ExactMatchStrategy` (staging, and production's `initiator_id`),
`FingerprintMatchStrategy` (`developer_key`), `NotApplicableStrategy`
(`user_code`, `auth_key`).

Signature derivation is deliberately **not** a `ComparisonStrategy`: it needs the request's
own timestamp, which a strategy never sees. It lives in `app/diagnosis/rules/signature.py`,
which also owns those two credentials' check records — so between the generic rule and the
signature rules all six are covered exactly once, asserted by test.

### 21.5 Two documentation conflicts, and how they were resolved

- **Port and version.** The bundle gives production as `api.eko.in/ekoicici/v3` (no port);
  `server_creds_share`'s `PRODUCTION_BASE_URL` is `api.eko.in:25002/ekoicici` (port, no `/v3`,
  and a `/v1` worked example). `docs/API_Integration_Guide.txt` — the primary source — says
  `https://api.eko.in:25002/ekoicici/v3`. **The Guide wins.** Port 25002 is `BUSINESS_RULE`,
  exactly as staging's 25004 already was.
- **v1 and v2 are still live.** The corpus has real production traffic on them, so
  `WRONG_API_VERSION` is `LIKELY` advice in production and stays `CONFIRMED` on staging.
  Telling a working integration it is wrong is the most expensive mistake available here.

### 21.6 Containment: three independent barriers

The Authenticator Key must never reach a partner, so it is guarded three times rather than once:

1. **Unreachable by construction.** `ProductionFoundation.expected_credential("auth_key")`
   returns nothing. Every generic consumer — credential rules, the corrected-cURL builder —
   walks that catalogue, so none of them can reach it. Only `profile.access_key` exposes it.
2. **Never rendered.** The corrected cURL carries
   `<generate from your Authenticator Key and this timestamp>` rather than a computed
   signature. We *can* compute one; putting it in an email would be a disclosure and stale
   on arrival.
3. **Checked on the way out.** `drafter._contained` inspects the final body — template and
   LLM-rewritten alike — and **refuses** rather than redacting. A draft that got there has a
   bug behind it, and stripping the value would ship whatever else went wrong.

`allow_secret_sharing = False` is a class attribute, not a constructor argument: there is no
configuration under which a production reply states a secret.

### 21.7 Determinism

`app/diagnosis/` may import `app.partners.models` and `app.partners.fingerprints` — plain data
and a hash — and **not** the repository, the resolver, the provisioning store or `sqlite3`.
Enforced in `tests/unit/test_import_boundary.py`. A rule receives an already-resolved partner,
so no verdict depends on a database being reachable.

`context.now` is the **carrying email's** timestamp, never the wall clock. A ticket arrives
hours after the request it describes; judged against our clock, every production ticket would
read as stale.

### 21.8 The real credential sources — landed

Both sources behind `PartnerCredentialRepository` are now implemented. The ABC did its job:
the rules, the golden cases and every test were written against it and did not change.

**MySQL** (`app/partners/mysql.py`, `app/partners/transport.py`). `ekocsp` and
`serviceproviderauthenticator`, reached over the same bastion→internal SSH hops
`server_creds_share` uses, with `decode_authenticator` reproduced for the base64→UUID column.
Three things worth knowing:

- the reverse `CellNumber → CSPCode` lookup that did not exist before is written here, and it
  queries **three** spellings of a mobile number at once because partners write the same one
  three ways;
- `CellNumber` is **not** unique, unlike `service_provider`. Several rows for one number is
  an ordinary outcome, not an error — which is why `MULTIPLE_PARTNERS_MATCHED` was a
  first-class outcome from the start rather than something bolted on now;
- a transport failure raises `LookupUnavailable`, which the resolver turns into a *distinct*
  reply. It asks the partner for nothing, because an SSH tunnel timing out on our side is not
  something they can act on — and reusing "your Eko code does not match a partner record"
  would send them to re-read their onboarding mail over our outage.

`server_creds_share`'s **shell transport is deliberately not reproduced.** It cannot use bind
parameters, so it validates against an allowlist and quotes by hand — a fair trade for a
provisioning run a human triggers, and the wrong one for a service that reads partner-supplied
text out of support mail every fifteen minutes.

**3scale** (`app/partners/developer_keys.py`). The Developer Key is a 3scale User Key and is
in no MySQL table, so a partner writing in with `443a5**************8622` cannot be answered
from anything else this project holds. Built as a **cache with a fetcher behind it**, not the
reverse: a harvest is a headless Chromium login against a shared production admin account, and
doing that per ticket would outlive the cron interval.

**The core stays dependency-free.** `paramiko` and `PyMySQL` are a `partner-db` extra, imported
inside the function that needs them, so an install without it degrades to "could not verify"
rather than failing to start. `dependencies = []` is still true.

---

## 22. Decisions

**Resolved (owner, 2026-08-31)**

| # | Decision |
|---|---|
| 1 | Claude subscription account: **`ops.engineer@eko.co.in`** |
| 2 | Staging credentials are **fixed constants** → exact-match rules, no freshness window (F2) |
| 3 | `ALLOW_STAGING_SECRET_SHARING=true` → drafts may state literal staging values (§16) |
| 4 | **Never** share the HMAC signing formula with partners; give literal values (F3) |
| 5 | ~~**Staging tickets only.**~~ **SUPERSEDED 2026-09-01** — production is diagnosed; see §21. What is still refused is an *unknown* environment, and a request handed to the wrong profile |

**Resolved (owner, 2026-09-01) — production**

| # | Decision |
|---|---|
| 6 | Credential source: `PartnerCredentialRepository` ABC, **local store first**. *Superseded 2026-09-01: MySQL and 3scale both landed behind the same ABC (§21.8). The no-new-runtime-dependencies half still holds — they are the `partner-db` extra.* |
| 7 | `developer_key` verified by **fingerprint** against `server_creds_share`'s provisioning ledger. reply3 never holds the key |
| 8 | A wrong credential is named **by field, plus a masked hint** (`becb…40567`) where we hold the value. The Authenticator Key is never shown, in any form |
| 9 | Full production rule set in one pass, not staged |

**Defaulted by me — change in `.env`, no code change needed**

| # | Default | Why |
|---|---|---|
| 5 | `HISTORY_LOOKBACK_DAYS=15` | The brief specifies 15 days; the reference `.env`'s `7d` was that project's setting |
| 6 | `GMAIL_QUERY=in:inbox` | Read **and** unread. `is:unread` was the original default and lost tickets: nothing here clears the unread flag, so a mail a human opened before the cron ran left the selection permanently and was never fetched again — no draft, and no `SKIPPED` line either. `answered_check` and the state store, not the unread flag, are what prevent repeat work. A dedicated label would be more robust if you later want one |
| 7 | Docs bundle **pinned** — `0.1.22` at first, **`0.1.24`** since 2026-09-04 — and refreshed only by running `scripts/snapshot_docs.py` | Reproducibility: an auto-refresh could silently change a diagnosis between two runs of the same input |
