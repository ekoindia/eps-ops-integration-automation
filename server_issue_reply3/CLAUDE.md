# CLAUDE.md — server_issue_reply3

Diagnoses partner API tickets from email and **sends the reply itself**. Covers **staging and
production**; production credentials are per partner, so a production ticket resolves a partner
before it compares anything. See `PRODUCTION_DIAGNOSIS_CASES.md`.

## Hard rules

1. **Sending is direct, confined, and armed by configuration.** Reversed by the owner on
   2026-09-09; this file said "never send email" until then, and an earlier instance reading
   that would revert the new direction as a mistake — which is why the reversal is recorded
   rather than overwritten. What replaced the old guarantee of *absence*:
   - **one** provider method (`send_reply`), **one** Gmail request (`messages/send`), and
     **three** call sites, each with its own argument for existing:
     `orchestrator._send_authorised` (a diagnosis, reached **only** through
     `sendgate.should_send`), `_ask_for_information` (writes precisely *because* a gate
     refused, and is defensible because it states no findings), and
     `_answer_documented_question` (states things, so its argument is narrower: every
     sentence is a projection of the hash-pinned bundle, assembled by template, with **no
     model anywhere on the path**, and it is reachable only where `diagnosable_evidence`
     found nothing — so it can never answer a thread carrying a request).
     `tests/unit/test_send_boundary.py` reads the AST, declares all three by name and fails
     the build on a fourth. It replaces `test_no_send.py` and asserts the inverse.

     **It was one call site until 2026-09-21 and this file said so.** Widening the tightest
     invariant in the project is not a thing to discover from a diff, so it is recorded
     here rather than quietly amended.
   - **A second provider method, `send_internal`, since 2026-10-01 (owner request).** It
     never writes to a partner: it tells our own staff (`ESCALATION_RECIPIENTS`, default
     sourya.kumar.intern@ and priya.mehta@eko.co.in) that a partner got **no** reply. Until
     then a withheld thread was visible on the dashboard and in `runs.log` and nobody was
     told — 44 threads on the day it landed. Its argument for existing is that silence; its
     guards, each pinned by `test_send_boundary.py`:
     one caller (`orchestrator._send_staff_notice`), which re-checks
     `send_replies and send_escalations` itself before the call; addresses only from
     configuration, and `check_internal_recipients` refuses anything off that list **or**
     off `@eko.co.in`; no `thread_id` parameter and no `threadId` in the Gmail request, so a
     notice can never land on a partner's conversation; a `[reply3]` subject tag the
     orchestrator skips first (`skipped_internal_notice`), so a colleague replying to a
     notice is never diagnosed. One notice per thread × partner message × issue
     (`escalation_notice`), plus one digest per IST day from `ESCALATION_DIGEST_HOUR`
     (`escalation_digest`). What to say lives in `app/pipeline/escalation.py`, pure: an
     issue map that `test_escalation.py` checks covers every `MEANINGS` code, a relevance
     filter on the not-understood group only (everything else already passed the
     pipeline's own gates), and a scrubber for what partners paste — `masking.redact` only
     knows secrets *we* registered. `SEND_ESCALATIONS` defaults to 0.
     **Since 2026-10-06 (owner request) a notice also carries the partner's own case**
     (`app/pipeline/escalation_facts.py`): the exact problem (API, environment, what came
     back), the bot's findings, whether our server logs are worth reading and by what, and
     **every credential the partner wrote in the thread, in full**. That is deliberate, not a
     leak to fix: the staff reading it search the logs with those values, the notice reaches
     only `@eko.co.in`, and its body is never stored or logged. The excerpt is still scrubbed
     (customer Aadhaar/PID). Easy words throughout; codes only under "For the tech team".
     A bounce or no-reply sender (`recipient.is_unreplyable`) gets no notice.
     **And one staff email chain per partner thread (owner, 2026-10-06):** the first notice
     starts a mail; every later one, same issue or not, is a reply in that chain
     (`Re: <first subject>`, In-Reply-To the chain's latest message). This loosened the old
     "`send_internal` takes no thread" guard on purpose: it now takes `chain_thread_id`, which
     comes only from `escalation_chain`, written only from Gmail's receipt for our own notice,
     and the provider reads the chain first and refuses it (`ChainUnavailable`, before any
     send) unless every message is a `[reply3]` notice from `@eko.co.in`. A refused or deleted
     chain starts a new one rather than losing the notice. `test_send_boundary.py` pins both.
   - **A fourth `send_reply` call site, `_send_holding_reply`, since 2026-10-07 (owner
     request).** A partner whose latest email has had no answer -- from the bot or a person --
     for `HOLDING_REPLY_AFTER_HOURS` (24) and is younger than `HOLDING_REPLY_MAX_AGE_HOURS`
     (72, owner's choice so the old backlog is not told "soon" weeks late) gets one
     acknowledgement: "we have received your email ... we will get back to you". Its argument
     for existing is the strongest of the four: **the body is a constant**
     (`app/drafting/holding.py`, wording approved by the owner), so it states nothing about
     their problem and cannot be wrong about it. Candidates come only from threads the
     pipeline treated as a partner request (a decision row, or `thread_category.basis='ops'`)
     -- never a newsletter -- and each is **re-read from Gmail** first, because the store
     cannot see a colleague replying there (`_answered_after`: any outbound, non-draft
     message after the partner's latest). Once per thread, ever (`holding_reply`, claimed
     before the call, no retry). `SEND_HOLDING_REPLIES` with `SEND_REPLIES`; unarmed, each run
     prints "would send holding reply". `test_send_boundary.py` names it and pins the
     constant body, the arming re-check and the claim-before-send.
   - **`SEND_REPLIES` gates all three and arms only the first.** The other two read
     `send_replies and <their own flag>` at the call site, so `SEND_INFORMATION_REQUESTS=1`
     or `SEND_DOC_ANSWERS=1` on a box with `SEND_REPLIES=0` delivers nothing. `--health`,
     `/health` and `/api/v1/config` therefore report the **conjunction** for each, never the
     flag, and name which switch is holding it shut — "not armed" has two causes and they
     need two different actions. `tests/unit/test_doc_answer_arming.py` pins the conjunction
     on the AST *as a guard standing before the send*, not merely as text present in the
     module: the first cut of that test looked for the expression anywhere, and the
     orchestrator carries it twice, so weakening the real gate left the audit line
     satisfying it.
   - **`SEND_REPLIES` defaults to 0.** With it off the run diagnoses, gates and logs, and
     delivers nothing — `runs.log` still prints `decision SEND_ALLOWED` for the mails that
     would have gone, which is what a dry run is for. `--send` arms one run; it never disarms,
     so an absent flag means "whatever is configured".
   - `drafts.create`/`drafts.send` are forbidden outright, and so is `gmail.compose`. One call
     has one outcome; two leave a window in which a draft exists unsent, and `drafts.get`
     resolves a *trashed* draft, so its status proves nothing.
   - **A refresh token cannot acquire a scope it was not minted with.** A token predating
     `gmail.send` reads the mailbox happily and fails only at the send. Re-run
     `scripts/gmail_authorize.py`, which now also refuses a token Google granted without it.
2. **The LLM never decides whether to send.** It converts verified findings into partner-facing
   wording, and that output is treated as untrusted text: `app/drafting/outbound.py` validates
   it deterministically and `sendgate` reads only already-computed facts. `sendgate` imports no
   model, no mailbox, no database and no clock, asserted by test.

   **The composer (owner instruction 2026-10-06: "it should answer from the MCP").** Where the
   rule engine refuses for lack of proof (`orchestrator.COMPOSABLE_OUTCOMES`: environment unknown,
   nothing to correct, unplaced endpoint, partner unresolved, no new evidence, and threads with no
   request), Claude reads the partner's **masked** mail (`escalation.scrub`) and looks things up in
   a **pinned eps MCP** — same version as `knowledge/eps_bundle.json`, which `--health` checks.
   `app/llm/compose_runner.py` holds the lockdown, asserted on the argv: Sonnet at medium effort
   (owner rule), subscription only (API-key env vars stripped, never `--bare`), `--tools ""`,
   `--strict-mcp-config`, and only `search`/`list_apis`/`get_api`/`get_topic`/`get_faqs`/`get_recipe`
   (never `get_signing_snippet` or `debug_auth`).

   **Since 2026-10-11 the composer answers ONLY from the MCP, by quoting it (owner decision).**
   Claude writes no sentence a partner reads. It returns `{ref, quote}` pointers into the docs
   (`app/drafting/doc_units.py`: api summary/description/bestFor/param/error/response, faq, topic,
   recipe step) and asks chosen from the fixed menu (`information.ASK_KEYS`). `grounding.check`
   (pure) proves every quote is in its unit **word for word** (case/space/markup folded, 20–400
   chars), that api/recipe units belong to the chosen endpoint, and that no quote is the signing
   formula (`secretKeyGeneration` and `testVector` are never quotable); **one bad point holds the
   whole answer** (owner choice). `render` writes every line itself: a fixed lead-in per unit kind
   around the verified quote, the cURL from the endpoint contract, the doc links. `compose` refuses
   unless the MCP package's `data/eps.json` carries the same `meta.bundleVersion` as the pinned
   bundle, and an answer about a different API than the mail's is held
   (`withheld_composed_off_topic`, decided from the thread by `issue_category`). The eight
   hand-written **house facts are gone** (`config/compose_house_facts.json` deleted): five were
   already rules, and the other three (`pan_number`, the UAT 2137 test number, the Fino DMT wadh)
   are now `BUSINESS_RULE`s in the engine — `PAYLOAD.FIELD_NAME`, `RESPONSE.UAT_PATTERN_NUMBER`,
   `PAYLOAD.FINO_DMT_WADH` — registered in `config/business_rules.json`. Do not re-add a non-MCP
   source to the composer; a correction to the docs belongs in deterministic code.
   **Our own notes on the partner's request (2026-10-12, `app/drafting/request_notes.py`).** The
   first live composed answers were true and thin: a production URL labelled "Staging Endpoint"
   and an old `/v2/billpayments/paybill` path both went unmentioned. `render` now adds, from the
   partner's URL and words only: a production address called staging/UAT (or the reverse, label on
   the same or previous line), with **both** cURLs since the intended environment is open; and an
   old version or retired path of the answered endpoint, stated as "the current documented path
   is", never "wrong" (v1/v2 still serve production). Silent when the URL is any documented
   endpoint's, including a sibling API's. A FAQ/topic quote is dropped unless the mail is about it
   (`relevant`: per-topic signals for auth/security/errors, shared domain terms otherwise); an
   answer left with nothing is held.
   This rule still holds because only `answer`/`ask` can be sent, so the model can make the bot
   **quieter** (`our_end`, `not_api`) and never louder, and it goes out through
   `sendgate.should_send_composed` and the **existing** `_send_authorised`. Off by
   default: `COMPOSE_ANSWERS` composes, `SEND_COMPOSED_ANSWERS` (with `SEND_REPLIES`) sends. Audit:
   `composed_answer` table and `thread.composed` events; the prompt and answer text are never stored.
   With it on, the keyword relevance gate also lets through a thread that names a documented API
   or Eko — the composer can still answer `not_api`.
3. **Never reply when the problem or fix is ours.** Standing owner rule. Advisories with
   `our_end` refuse by default; `--allow-our-end` is a deliberate human override.
4. **Diagnosis is deterministic.** `app/diagnosis/` must not import `llm`, `ocr`, `emailing`,
   `pipeline`, `sqlite3`, or any HTTP client; no clock, no randomness. From `app/partners/` it
   may import only `models` and `fingerprints` — plain data and a hash, never the repository,
   the resolver or the provisioning store. A rule receives an already-resolved partner, so no
   verdict depends on a database being reachable. Asserted by
   `tests/unit/test_import_boundary.py`.
5. **Documentation is the only source of truth** for what we tell partners — with one
   reviewed exception, `config/endpoint_field_values.json`, whose entries exist precisely
   because the published page is silent or wrong on that field. Those findings carry
   `BUSINESS_RULE`, never `DOCUMENTED`: citing the documentation for a value it contradicts
   would be a false citation. Sent mail teaches *format only* — no reply content is ever
   stored or shown to a model.
6. **Production is diagnosed, not refused** (since 2026-09-01). What is still refused: an
   environment we could not establish, and a request judged against the wrong profile.
   `ProductionFoundation.allow_secret_sharing` is a class attribute, not a setting.
7. **No secret in any committed file**, log line, or LLM prompt. Real values live only in `.env`.
8. **Calling the EPS API ourselves is confined, gated and off by default** (added 2026-09-23).
   `app/execution/` makes the one outbound EPS call there is, so a reply can carry the response
   the request actually got -- the Postman step an operator did by hand. What may be called is
   decided by **one file**, `config/execution_policy.json`, and **one pure function**,
   `gate.decide`; never by a model, never by the partner's cURL, never inferred from the method:
   - callable means `billing == "FREE"` **and** `side_effect == "NONE"` **and** `reviewed: true`
     **and** the environment listed -- exact strings, anything else is UNKNOWN and never runs.
     A FREE refund, OTP send or onboarding call is FREE and still `STATE_CHANGE` /
     `EXTERNAL_MESSAGE` / `MONEY`: billing alone is not safety. Every entry shipped
     `reviewed: false`; on 2026-09-23 the owner approved the 28 FREE read-only GETs
     (`reviewed: true`), and **nothing else runs until a person reviews it**. The two
     `UNKNOWN` entries (`bbps/bill`, `mobile/otp/validate-token`) still await a decision;
   - `EXECUTE_FREE_APIS` arms staging, `EXECUTE_FREE_APIS_PRODUCTION` production **and only with
     the first**. `--no-probe` disarms a run; nothing on the command line or over HTTP arms one.
     `--no-state` never calls (no idempotency). Production signs with the partner's own key and
     is usually `CREDENTIALS_UNAVAILABLE`: we hold a Developer Key *fingerprint*, not the key;
   - `runner.run_probe` is the only caller of `transport.send`, behind `if not decision.allowed:
     return` -- `tests/unit/test_execution_boundary.py` reads the AST. The transport is pinned to
     the two configured bases, follows no redirect, always verifies TLS, retries at most once and
     only before any byte reached the server;
   - the result is `DiagnosisContext.probe` (`EvidenceSource.AUTOMATED_TEST`), **never merged
     into the partner's `response`**. `app/diagnosis/probe.py` judges it against the endpoint's
     own table: success is `status 0` **and** the documented success `response_type_id`, never
     HTTP 200. Undocumented or failed-on-our-side calls make no claim at all;
   - `templates.PROBE_SENT*` are the only sentences that say we called the API and
     `NOT_EXECUTED_NOTE` the only one that says we did not; the guard holds a rewrite to them
     and rejects one that claims a call more often than the baseline. Only the envelope keys
     are kept (`data` loses its values) -- always in production, and on staging unless the
     entry has `show_data: true`, which only pure reference lookups carry: every UAT partner
     shares one account. `api_probe` claims before calling and is keyed on thread + request
     (never the policy hash, or each review re-called the inbox), so a thread processed twice
     calls once; only a usable `RESPONDED` result is kept, and a failed call (TLS, DNS,
     timeout, 5xx) releases its claim so a later run can retry;
   - also refused: an unknown or non-documented HTTP method (`lookup` falls back to a sibling
     spec), an endpoint identified from prose, and a live `our_end` advisory. The probe runs
     after the credentials-not-issued and bulk-audit exits, then the diagnosis is re-taken;
   - disarmed, `run_probe` returns `None` and every reply and `diagnosis_id` is byte-identical
     to a build without the package (`test_probe_pipeline.py`).
   - `scripts/probe_staging.py` (the owner-run UAT survey) reads the same policy and touches
     `side_effect: NONE` only -- which is why CHARGED entries carry a real side effect too: a
     paid read-only verification is `NONE`, an OTP sender `EXTERNAL_MESSAGE`, a penny drop
     `MONEY`. The gate still never calls any CHARGED entry, whatever its side effect says.

## The production-401 Developer Key sync (owner, 2026-10-07)

On a production 401 whose partner is exactly one identified CSP code, `our_end` still fires, and
then `Orchestrator._sync_developer_key` runs `server_creds_share/bin/sync_developer_key.py` as a
subprocess (`app/partners/developer_key_sync.py`). That tool reads the key from 3scale and makes
`serviceproviderauthenticator.developer_key` match it through QueryGate — save if empty, replace
if different. **This project still writes nothing to ekodb**; `partners/mysql.py` stays read-only.

- `DEVELOPER_KEY_SYNC=off|check|write`, default `off`. `write` writes only on a run that may send
  and has a store, so a key is never changed without the partner being told.
- When the tool reports `SAVED`/`UPDATED`, the partner gets `app/drafting/key_fixed.py` ("fixed
  from our backend, please retry" + the reference cURL) through **`_deliver` → `_send_authorised`**,
  authorised by the pure `sendgate.should_send_key_fixed` instead of `should_send`. Still four
  `send_reply` sites. Its idempotency key is `key-fixed:<diagnosis_id>`.
- The `sent` outcome's detail starts with `escalation.KEY_FIXED_MARK`, which raises a
  `KEY_CHANGED` staff notice ("Key fixed") with the before/after edges. Every other result
  (`UNCHANGED`, `REFUSED`, `FAILED`, `WOULD_*`) leaves the thread `refused_our_end` with the result
  in its detail, so the usual notice carries it.
- Table `developer_key_sync`: every run, edges only. A message whose sync changed the key reuses
  that row (a failed send retries without a second sync); a CSP is checked once a day.
- Remember why `our_end` exists: a production 401 is often *not* the key. `UNCHANGED` is the
  expected answer for most of them.

## Layout

```
app/config      settings, environment profiles, Secret masking
app/partners    identity, resolver, fingerprints           ← all data access lives here
                repository.py    ABC + local JSON store
                mysql.py         ekocsp + serviceproviderauthenticator, live
                transport.py     the two SSH hops (tunnel only, no shell fallback)
                developer_keys.py 3scale User Key edges, cache-first
                mysql.py + transport.py: the live credential lookup, two SSH hops
                developer_keys.py: the 3scale edge lookup, cached and budgeted
app/signing     the EPS secret-key derivation, pinned to its test vector
app/execution   our own calls to EPS: policy, gate (`decide`), canonical request,
                transport (the one network call), outcome, runner. Hard rule 8
app/apidocs     pinned docs snapshot → offline endpoint registry
                guide.py loads the REVIEWED Guide layer; guide_parse.py builds it
                and is never imported on the diagnosis path
app/diagnosis   context, engine, 40 staging / 45 production rules   ← the authority
                rules/commands.py: one prerequisite-cURL builder, shared by the
                three rules that hand a partner a call to make
app/evidence    cURL/HTTP/JSON/prose extraction, quoting, text normalisation
                repair.py: snaps an OCR-mangled API path segment onto a known
                one. Holds NO vocabulary -- `known_prefixes` defaults to `()`,
                so it is inert unless a caller supplies the profiles' own
app/emailing    EmailProvider ABC, Gmail (stdlib REST), filesystem
                base.py: `send_reply` is the ONLY outbound method in the system
app/drafting    template, LLM rewrite, fact guard
                outbound.py: the last read of a reply before it becomes mail.
                Refuses; never redacts
app/attachments detection, hashing, PDF text, dimension filter
app/ocr         Groq vision + content-addressed cache, versioned (`CACHE_VERSION`)
app/llm         Claude Code CLI provider, null provider
app/pipeline    orchestrator, gates, locking, factory
                sendgate.py: `should_send` — the ONE send authorisation. Pure,
                deterministic, no I/O. `SendDecision` is the audit reason
                recipient.py: the recipient, from envelope metadata ONLY. Never
                names `body`, `attachments` or `text` — asserted on its AST
app/storage     state.py: `processed_thread` (the cheap gate) and `send_attempt`
                (the send lifecycle, claimed BEFORE the provider call)
                `thread_contact`: subject + partner address, for the dashboard only
app/api         the operator API the dashboard reads. OPTIONAL — the `api`
                extra, imported by nothing else in `app/`, and asserted both
                ways by `test_import_boundary.py`. Read-mostly: the one route
                that acts is POST /runs, gated on API_ALLOW_RUN_TRIGGER, and
                nothing reachable over HTTP can arm a deployment
config/         execution_policy.json            ← which endpoints we may CALL. Billing
                                                    from EPS_API_Billing_Map.html via
                                                    scripts/import_billing_map.py; side
                                                    effects REVIEWED BY HAND; inert until
                                                    reviewed:true. Not in config_digest
                path_aliases.json                ← retired paths -> documented ones,
                                                    so a partner on an old URL is still
                                                    diagnosed. REVIEWED BY HAND, entry
                                                    by entry; inert until reviewed:true.
                                                    Consulted by resolve_path LAST, so it
                                                    can never shadow a documented path
                business_rules.json              ← the register of EPS facts whose only
                                                    citation was the deleted Integration
                                                    Guide. Holds no value the engine
                                                    reads; a test binds each entry to the
                                                    constant it describes
                service_advisories.json          ← hand-edited, short-lived
                production_status_codes.json     ← 8 transcribed codes, and the FALLBACK
                                                    for endpoints the bundle does not
                                                    scope them on. Seven are now also
                                                    documented per endpoint, where the
                                                    endpoint's meaning wins
                field_expectations.json          ← derived, then REVIEWED BY HAND. An entry
                                                    is inert until reviewed:true
                endpoint_field_values.json       ← HAND-WRITTEN, then reviewed. What a field
                                                    is known to ACCEPT, what our own example
                                                    is known to be REFUSED, and other known
                                                    causes of one status on one endpoint.
                                                    Nothing here is derivable: the whole
                                                    premise is that the documented example
                                                    is not the answer
```

## Commands

```bash
.venv/bin/python -m pytest -q                              # 2662 tests, all offline
.venv/bin/python -m pytest tests/ocr_truth -q -s            # decision accuracy + the CER table
.venv/bin/python scripts/ocr_calibrate.py                   # read-only: replay the OCR cache
.venv/bin/python scripts/ocr_truth.py shot.png --name <x>   # needs an image and Groq
.venv/bin/ruff check app tests scripts
.venv/bin/python scripts/run_pipeline.py --health           # incl. arming + send backlog
.venv/bin/python scripts/run_pipeline.py                    # DRY unless SEND_REPLIES=1
.venv/bin/python scripts/run_pipeline.py --send             # arm THIS run — mails partners
.venv/bin/python scripts/run_pipeline.py --inbox samples   # saved mail, never Gmail
.venv/bin/python scripts/run_pipeline.py --thread <id>     # one ticket (repeatable)
.venv/bin/python scripts/run_pipeline.py --no-state        # ignore idempotency; also non-sending
.venv/bin/python scripts/run_pipeline.py --allow-our-end   # reply under an our-end advisory
.venv/bin/python scripts/run_pipeline.py --no-llm          # deterministic template only
.venv/bin/python scripts/run_pipeline.py --no-probe        # make no EPS API call this run
.venv/bin/python scripts/import_billing_map.py map.html    # propose; --write to merge billing
.venv/bin/python scripts/diagnose_file.py samples/x.txt    # full detail
.venv/bin/pip install -e '.[api]'                            # the optional web stack
.venv/bin/python scripts/serve_api.py                       # :8093, /docs for the schema
.venv/bin/python scripts/derive_field_expectations.py       # propose; --write to save
GOLDEN_REGENERATE=1 .venv/bin/python -m pytest tests/golden -q
```

## Logs — three files, three audiences

```
data/logs/runs.log      the operator log. One readable block per ticket: outcome,
                        why in plain English, the rules that fired, the checks
                        that passed, the send decision, the idempotency
                        fingerprint, and the sent message id. Rotates itself
                        (5 MB x 5).
data/logs/pipeline.log  the JSON event stream, plus anything that reached stderr.
                        The only place a traceback lands. Needs logrotate.
data/logs/cron.log      the stdout summary and the exit code.
```

`runs.log` exists because the question an operator asks is *twenty mails came in,
one got a reply, why not the other nineteen?* — and since sending became direct there is a
second, sharper one: *which partners did this thing actually mail, and on whose authority?*
Every block carries `decision` and `fingerprint` for exactly that. A log of bare outcome codes
cannot answer it without a second document. Every line carries both the code
(what you grep and alert on) and a sentence (what you read). `MEANINGS` in
`app/observability/runlog.py` is the single place those sentences live, and
`tests/unit/test_runlog.py` fails if the pipeline gains an outcome it cannot
explain, or if a "meaning" is just its own code with the underscores taken out.

| | |
|---|---|
| **A skipped run still writes a block** | `ABORTED` for a held lock, a bad config, an unreachable dependency. A run that writes nothing looks exactly like a quiet mailbox, which is how a wedged cron goes unnoticed for a week |
| **The whole run is buffered, then appended once** | Two overlapping runs must not interleave line by line — unreadable exactly when it matters |
| **The header states the source actually read** | `--inbox` prints the directory, not the configured Gmail query. A header naming the wrong mailbox is a log that lies about which mailbox a reply answered. The header also states whether the run was **armed**, because a log that does not say whether a run could send cannot be used to work out whether a partner was mailed |
| **No reply body, no credential, no partner address** | The sent message is in Gmail under the id this log records, and the thread id resolves to the person. A log is read by more people and kept longer than the mailbox is searched — which matters *more* now, not less, because the log is the record of a mail that went |
| **A logging failure never fails a run** | Every write is guarded. Losing the record is bad; losing the replies over it is worse |
| **`runs.log` rotates in Python, `pipeline.log` does not rotate here** | A shell wrapper rotating a file it is simultaneously appending to loses lines |

## Gates — when it will not send

Three layers, and they are **not** interchangeable.

**Pipeline skips**, before anything is diagnosed:
`skipped_internal_notice` · `skipped_already_answered` · `skipped_not_actionable` ·
`skipped_no_request_evidence` · `skipped_duplicate`

**`skipped_duplicate` means "nothing new from the partner" since 2026-10-01**, not "same
evidence". `processed_thread.last_inbound_message_id` stores the partner's latest message
when a decision is recorded, and `_duplicate` lets a thread through when that has changed:
a reminder then reaches `withheld_no_new_evidence` and a re-pasted cURL `withheld_repeat_reply`
— never a second identical reply — and both are escalated. Before it, a partner chasing an
unanswered fault matched the old row forever. **Rows from before the column carry `NULL` and
are compared by time since 2026-10-06** (owner plan `enumerated-skipping-sifakis`): a partner
message dated after the row was written re-opens the thread. This file said they "keep
suppressing, so a deploy replays nothing" until then — but a duplicate is never recorded, so
nothing ever stamped them, and 222 of 235 rack rows suppressed their partner for good. Do not
revert it. `withheld_credential_lookup_unavailable` is also re-decided on every run for 7 days
(`_TRANSIENT_OUTCOMES`): its `diagnosis_id` does not change when the database comes back, and
one IP-whitelisting thread was a duplicate 115 times after it did.

**Each run also reads threads active in the last two days** (`RECENT_THREADS_CAP`, default
100), appended after the newest `MAX_EMAILS_PER_RUN`. Gmail lists threads by when they
*started*: 14 of the 35 threads active on 2026-10-01 were outside the newest 40 and were
never read. Both batch paths go through `Orchestrator.start_run` — the cron path in
`run_pipeline.py` had its own copy of the listing, so anything added to `run` alone missed
production. A read refused for Gmail quota waits 5/20/40 s and retries; a send never does.

**Drafter refusals**, unchanged by the send change and still spelled `refused_*` so the
existing alerting and `test_runlog.py` keep working:
`refused_environment_unknown` · `refused_our_end` · `refused_secret_containment` ·
`refused_production` · `refused_foreign_credential` · `refused_multiple_calls` ·
`refused_unexplained_response`

**Send blocks**, new, one per `SendDecision`, spelled `withheld_*`:
`withheld_not_armed` · `withheld_no_idempotency_store` · `withheld_unknown_env` ·
`withheld_partner_unresolved` · `withheld_multiple_partners` ·
`withheld_credential_lookup_unavailable` · `withheld_ambiguous_diagnosis` ·
`withheld_recipient_unresolved` · `withheld_ambiguous_recipient` ·
`withheld_ambiguous_thread` · `withheld_secret_containment` · `withheld_reply_validation` ·
`withheld_fact_guard` · `withheld_internal_error` · `withheld_already_sent` ·
`withheld_send_in_progress` · `withheld_prior_send_ambiguous` ·
`withheld_send_attempts_exhausted` · `withheld_endpoint_unplaced` ·
`withheld_nothing_to_correct` · `withheld_repeat_reply` · `withheld_no_new_evidence`, plus the
two results: `send_failed`, `send_result_unknown`.

**The last four came from reading every reply the gate had allowed** (2026-09-24): 29 automatic
replies on 21 threads since arming, 20 threads with at least one wrong or useless reply, eleven
partners writing back to say so. Replayed through the fixed code, 28 of the 29 are now held for a
person; the one that still goes corrects a method the partner's own mail got wrong. What each one
means, and what it cost before it existed:

| | |
|---|---|
| `withheld_endpoint_unplaced` | The partner's path matches no documented endpoint, or the reply is about an endpoint identified from the text instead of the one in their URL. Every endpoint-scoped check is silent there, and the replies that went said only "we could not confirm this endpoint" — payout, `v2/billpayments`, `get-MccCategory` |
| `withheld_nothing_to_correct` | No finding is a proven fault the partner can change: `CONFIRMED`, about the request (not a response code, not a sequence step — both were wrong on live replies), and either `INVALID` or a documented required field missing from a request shown **with a host and headers**. `PAYLOAD.TYPE` alone does not count. A probe response we can show does |
| `withheld_repeat_reply` | Most of the reply (8-word shingles, 85% contained) is already in a message we sent on the thread, or the same `diagnosis_id` was `SENT` on another thread (`StateStore.sent_on_another_thread`). The SSL thread got one reply twice; a partner who mailed twice got two copies |
| `withheld_no_new_evidence` | We already replied (an outbound message *after* the partner first wrote), and their latest message — read alone, **without the subject**, whose slug is the thread's and not new — carries nothing `diagnosable_evidence` accepts. "PLEASE PROVIDE ME THE USER CODE?", "send the docs as a PDF", "pls update" |

None of the four changes a verdict or a draft; each only decides whether the draft goes
unattended. `trigger_for` gives none of them an ask.

**`refused_our_end` is also reached from the evidence now**, not only from an advisory:
`app/pipeline/our_end.py`, called by the orchestrator after the credentials-not-issued exit. A
5xx; an empty 204 **on production**; a 401 **on production** (probed 2026-09-24: the production
gateway answers a missing key with 402 and an unknown one with 200 — a 401 is not the partner's
header); status 1320 or "not activated"; "is down"; an unrendered `{2} {3}` in the API's own
message or `invalid_params`; "No Mapping Rule matched"; an expired certificate named in the mail.
`--allow-our-end` overrides it exactly as it overrides an advisory. Staging 204 and 401 are left to
the rules.

**An expired certificate we were only told about, on a thread with no environment, is asked
about** (owner, 2026-10-14; Web Horizon `1a12f6ad995c466b`). "certificate has expired", an API
name and an initiator id, no URL: `refused_our_end`, a holding reply, and nobody ever asked which
host. Each host has its own certificate (UAT `:25004` lapsed 2026-08-11 for good; production was
renewed 2026-10-12, half an hour after that mail), so nothing is checkable until the partner says.
`our_end.unconfirmed_partner_claim` → `Trigger.UNCONFIRMED_SERVER_FAULT`, asking environment, URL
and time through the existing `_ask_for_information` (no new send site, same
`SEND_INFORMATION_REQUESTS` switch, one ask per thread). `refused_our_end` is still recorded first.
Only the certificate claim qualifies — every other signal is read from a pasted response — and a
certificate report on an established environment stays ours.

**A proven signing fault lifts the production-401 signal, and only that one** (owner, 2026-10-08).
`our_end.signing_fault_proven(result)`: a `CONFIRMED` + `INVALID` `SECRET_KEY_NOT_DERIVED` or
`TIMESTAMP_EXPIRED`. Zenvora's 401 that day was a secret-key keyed by the raw Authenticator Key,
and the bot had refused it as ours. A 5xx, 204, 1320, "No Mapping Rule" or an expired certificate
still refuses whatever the signature says, and a `LIKELY` staleness never counts.

**The two-minute signature window is judged against the server's own `Date`** (owner, 2026-10-08;
`eps.SIGNATURE_VALIDITY_MS`, registered as `secret_key_validity_window`). The extractor reads a
pasted response `Date:` header in HTTP form only (`… GMT`, never a mail's `+0530`, never inside a
mail header block) into `NormalizedResponse.server_date_ms`; two different dates in one message
keep neither. Past 120 s (+1 s for the header's rounding) is `TIMESTAMP_EXPIRED`, `CONFIRMED`,
`BUSINESS_RULE`, with both times written out in IST and GMT (`eps.describe_epoch_ms`) so nobody
needs an epoch converter; ahead of the server is only `LIKELY`. With no `Date` pasted the old
email-anchored 24-hour check runs unchanged -- the email is never a two-minute anchor.

**More than seven days before the mail is proven, `Date` or not** (owner, 2026-10-13;
`signature.PROVEN_STALE_AFTER_MS`). Topaz's production PAN Lite 401 carried a timestamp from
April in an October mail and was refused as ours five times, because the email-anchored check only
ever says `LIKELY`. Past seven days it is `TIMESTAMP_EXPIRED`, `CONFIRMED`, and lifts the 401
exactly as the server-`Date` expiry does; one to seven days stays `LIKELY`, and a timestamp ahead
of the mail never qualifies. A **masked** timestamp is judged on its visible lead padded with nines
to 13 digits (the latest it could be), so `1775****5166` settles it and `17****66` does not. That
case only arose because the extractor now reads an **OCR'd grid row whited out in the middle**
(`secret-key-timestamp 1775e 15166`, `_REDACTED_HEADER_ROW`): the timestamp keeps its visible
digits, while the keys become `<masked>` -- declared, never a masked value, because OCR garbles
their visible runs and a masked key is judged character by character.

The `withheld_*` names are **derived** from `SendDecision`, not listed —
`test_runlog.py` walks the enum, so a new block reason fails the build until it has a
sentence in `MEANINGS`. That is the same lesson `refused_production` taught by shipping
unexplained for months.

**Two send blocks are behaviour changes, not new safety theatre**, and both cost real reply
volume. Record them before "fixing" either:

| | |
|---|---|
| `withheld_unknown_env` | `build_draft` deliberately still **drafts** on an unconfirmed environment when a finding stands independently of it — refusing outright made `refused_environment_unknown` the largest outcome in the log, 43 against 11 drafts ever created. That reasoning holds for a draft a person reads. It does not hold for a mail: the reply carries an honest "which environment are you on?" and says nothing about host, port or credential, and sending a partial answer to a partner who may be live on production is not a call this system makes unattended |
| `withheld_partner_unresolved` | A production ticket with an unidentified partner still drafts, and must keep doing so — it reports every provable request fault and asks for the missing identifier. **Since 2026-10-06 it blocks only a reply that corrects a credential that is the partner's own** (`sendgate._needs_the_partner`: a confirmed `AUTH.*`/`PARTNER.*` correction other than `AUTH.SANDBOX_CREDENTIAL`). A wrong method, a missing field or a UAT key on production is true whoever sent it, and holding those left 9 partners waiting. A reply with no proven correction is still held, by `withheld_nothing_to_correct`. `withheld_multiple_partners` and `withheld_credential_lookup_unavailable` are unchanged |
| Per-call fields are never "ambiguous" | `sendgate._PER_CALL_FIELDS` (since 2026-10-06): `secret_key`, `secret_key_timestamp`, `client_ref_id`, `request_id` are meant to differ on every attempt, so two of them is a retry. Identity fields and `amount` stay strict |
| `withheld_fact_guard` | Blocks a reply whose body is the **correct deterministic template**. `_rewrite` falls back to the baseline when the guard rejects a rewrite, so a reviewer would have sent that text and been fine. Withheld anyway, by owner rule: a guard rejection says the model altered a fact on this ticket. `--no-llm` removes the whole class, because there is then no rewrite to reject |

`refused_multiple_calls` is **`build_draft`'s** answer to a bulk audit, and the
pipeline no longer reaches it. It is still right for what it guards: `build_draft`
diagnoses one request, so a thread describing ten calls on ten endpoints had no
honest single-call reply — on a real thread that reply reported a balance-API error
against the activate endpoint and asked the partner to remove four fields that are
correct on their own endpoints, and which call won `primary_key` was not even stable
between runs. `scripts/diagnose_file.py` and every direct caller still get that
guarantee.

**Above it, the orchestrator now answers each call.** At three or more distinct
endpoints `normalize_calls` fuses one request *per call* and `build_multi_draft`
writes one section each, so the outcome an operator sees is a reply. Three is the
floor in both directions: at one or two calls the primary/set-aside path is not a
limitation but the correct answer — a thread pasting the call that works beside the
call that fails is a ticket about **one** call with a contrast next to it, and
splitting it would produce a section correcting a request the partner had just told
us was fine. `NormalizedRequest.distinct_calls` counts **endpoints**, so two calls to
one endpoint stay one, and the method is ignored so a `postman` transcription beside
a curl of the same call is not counted twice.

`refused_foreign_credential` is the narrowest of them: more than one Developer Key
value in one thread, so at least one was not issued to this partner. No automated reply can
be right — if the second key is theirs from another environment they need one answer, and if
it is somebody else's they need the opposite — and confirming a foreign key as valid, or
quoting it, is a disclosure that cannot be taken back. It is checked **first** in
`build_draft`, before the advisory and the environment gates, so a refusal for some other
reason cannot hide it.

A production ticket no longer refuses for *being* production, and one whose partner could not
be identified still **drafts** — it reports every provable request fault and asks for the missing
identifier. It does not compare credentials against an arbitrary partner. That reply is now
`withheld_partner_unresolved` rather than sent, and the distinction matters: the diagnosis is
still produced, recorded and readable, and only the delivery is left to a human.

**`refused_production` is not gone, though — this file said it was for a while.** It is what
`ENGINE.ENVIRONMENT_SCOPE` produces when the detected environment and the loaded profile
disagree (golden `015_production_request_refused`), and because the outcome was believed dead it
had no `MEANINGS` entry: the operator log printed "no description recorded for this outcome" for
a live refusal path. `test_runlog.py` now reads the refusal codes out of `drafter.py` instead of
listing the three somebody remembered.

"Already answered" requires the **partner's address** in To/Cc — and since the reply is a
reply-all, our own sent replies now carry a Cc too, which is why `_is_ours` matching the whole
domain is what keeps a copied colleague from reading as a partner. Internal chatter — internal chatter
("who is handling this?") does not count. Anyone on `eko.co.in` counts as us.

## The operator API (added 2026-09-10, on request)

`app/api/`, FastAPI, `127.0.0.1:8093`. Serves the RedHat dashboard in `client/` — 8080 is
nginx's on the rack, 8091 the provisioning API's, 8092 the corpus API's.

**The root `CLAUDE.md` said not to add one without asking.** The owner asked, so this exists;
the standing half of that rule still holds — **no frontend is ever built here**, the dashboard
is built once in `client/`.

```
POST /api/v1/auth/login          unauthenticated. email + password -> a bearer token
GET  /health                     unauthenticated. The same checks --health prints
GET  /api/v1/meta                outcome codes + their sentences, from runlog.MEANINGS
GET  /api/v1/config              switch positions and paths. No secret, not even masked
GET  /api/v1/stats               counts by outcome, by family, by send state, the
                                 four thread buckets, both backlogs, last run
GET  /api/v1/threads             paged decisions; ?outcome= XOR ?family=refused
GET  /api/v1/threads/waiting     threads waiting on a PERSON; ?older_than_hours=6
GET  /api/v1/threads/{id}        one thread: every decision, send attempt and the ask
GET  /api/v1/sends               paged send attempts; ?status=AMBIGUOUS
GET  /api/v1/sends/backlog       sends a person must look at (incl. a FAILED one awaiting its retry)
GET  /api/v1/endpoints           the documented EPS endpoints, ?q= and ?category=
GET  /api/v1/runs/status         two questions: your run, and the lock
GET  /api/v1/runs/log            the tail of runs.log, redacted
POST /api/v1/runs                start a run. 403 unless API_ALLOW_RUN_TRIGGER=1
POST /api/v1/threads/{id}/reviews  mark one SENT reply right/wrong (reply_review only)
GET  /api/v1/log-checks          threads whose logs we should read; ?status=open|checked|all
POST /api/v1/log-checks/{id}     a person read the logs: checked_at/by + note (log_check only)
```

| | |
|---|---|
| **Nothing over HTTP can arm a deployment** | `--send` is never passed, in either mode; `dry-run` passes `--no-send`, which forces sending off whatever `.env` says. So the worst a wrongly-clicked button does on an armed box is start, early, the run cron would have started anyway — and on an unarmed box it delivers nothing at all. Arming stays an act performed on the box, by a person, in a file. `test_api.py` asserts it on the argv, in both modes |
| A triggered run is a **subprocess**, not an in-process call | `scripts/run_pipeline.py` already takes the `flock`, so a dashboard run and the cron run contend for exactly one lock. A second implementation of a mutual-exclusion primitive is two processes each believing they exclude the other. It also means a crash in Groq, an SSH hop or the Claude CLI costs one run rather than the dashboard |
| The web stack is the **`api` extra**, and nothing else may import it | `dependencies` stays empty, so a box that only runs cron installs nothing new. `test_import_boundary.py` checks both directions — no `fastapi`/`pydantic` outside `app/api/`, and no `app.api` import from anywhere in the pipeline. The second is the silent one: it would fail in cron, hours later, on the one machine that answers partners |
| **A read never creates the state store** | `StateStore.__init__` creates the file, so the listing routes check for it first and answer with an empty page. A dashboard opening on a fresh box must not be the thing that created its database |
| Binding anything but loopback with `JWT_SECRET` empty is a **startup** error | Not a per-request 401: a service that boots happily and then refuses everything reads as broken rather than deliberate. The rack shape is loopback behind nginx, which is why an empty key switches auth off rather than locking everyone out |
| No reply body, no credential — asserted on the **field set** | The same exclusions `runlog.py` makes, on a surface with more readers. Asserted structurally rather than by grepping a sample row: `detail` is operator text and really is served, so a grep test would either fail on honest content or pass on a fixture nobody kept realistic |
| **The subject line and partner address ARE served** (2026-09-30, owner request) | This row said "no partner address" until then, and an instance reading an older copy would revert it. A waiting thread showed only its Gmail id, so finding the partner meant opening Gmail id by id. `thread_contact` (one row per thread, latest read wins) is written by `orchestrator._remember_contact` on **every** read — guarded, so a failure never costs a reply — from `pipeline/contact.py`, which reads the envelope only: the latest inbound, non-draft `From`. `ThreadOut`/`ThreadDetail` carry `subject` (through `redact`, since partners paste keys into subjects) and `partner_email`. `runs.log` still carries no address. Threads older than the inbox window never get re-read, so `scripts/backfill_contacts.py` fills them (dry by default, `--write` reads Gmail; sends nothing) |
| `family` is a **prefix**, not a list of codes | The `withheld_*` names are derived from `SendDecision` — `test_runlog` walks the enum — so a hand-kept list in the API or the UI goes stale the day a send block is added, silently, and the new code renders as "other". `sent`, `failed` and `drafted` carry no underscore and route to the exact filter |
| **`?family=other` returned the whole table** — fixed 2026-09-18 | It fell through both branches in `list_threads`, leaving the exact filter and the prefix unset, so the page came back unfiltered **carrying the full total**: a filtered view that is not one, which is worse than a refusal because nothing says so. `other` is a real complement filter now (`NOT LIKE` every prefix, `<>` every exact code), an unknown family is a 422 naming the valid set, and `outcome` + `family` together is a 422 rather than one silently winning. Two codes also stopped being `other` at all: `drafted` (62 of 109 rows — the largest bucket in the store) and the four `information_*` codes, which are an ask, not an absence of one |
| The three counts of "needs a human" are **not** addable | `send_backlog` counts stuck *sends*; `waiting_on_a_human` counts threads refused or withheld that no run will revisit. They **overlap** — a thread whose send went AMBIGUOUS and whose latest outcome is `withheld_prior_send_ambiguous` is in both — so `/stats` serves the de-duplicated union as `needs_a_human_threads`, and that is the number a screen shows. On the live store today: backlog 0, waiting 22, union 22. The dashboard reported **0** until this landed |
| `threads_processed` is rows; `threads_seen` is threads | 109 against 60 on the live box, because a thread is re-decided whenever its evidence changes. `threads_processed` keeps its original meaning for the clients already reading it. The four per-thread buckets — `answered` / `asked` / `not_answered` and the union above — **partition** `threads_seen`, and are anchored on `processed_thread` so a run that died between `record_sent` and `record` counts its thread as *not answered* rather than answered. Over-reporting answered partners is the error nobody notices |
| An **ask** is not a reply | `information_requested` is outbound mail carrying no answer. `threads_asked` counts it separately from `threads_answered`, because folding the two would report a partner as answered who is still waiting to hear anything about their problem |
| Every error body carries `code` and `request_id`, and every message is **redacted** | Exception text here routinely quotes the value that caused the failure. An unhandled exception returns a fixed sentence and nothing else — its `str()` is the least predictable text in the process |

## Things that cost real time — do not undo

| | |
|---|---|
| A value the partner **sent us**, quoted back, is not a disclosure | The first cut of `outbound.validate` swept every *registered* secret whenever `allow_secret_sharing` was false — the stricter-sounding rule, and wrong twice. A real-sample run blocked `bbps_path_only`, a production ticket, on the fixed UAT `initiator_id`, printed as `Provided:` because the partner had pasted a staging cURL at production. That is `AUTH.SANDBOX_CREDENTIAL`, the most valuable finding on the ticket. And an `initiator_id` is the partner's own mobile out of `ekocsp.CellNumber` — registered so *logs* mask it, not because a reply may not say it. What may never be disclosed is a value they do not already have: our infrastructure and the production Authenticator Key, which `never_disclose` covers. Keeping a production reply from stating a **correct** secret is `allow_secret_sharing` acting on the templates one layer up, and that is the owner-approved policy; a second, stricter copy in the validator was neither |
| The idempotency claim is committed **before** the provider call | `processed_thread` is written *after* the act, so a process that died mid-send left no trace: under drafting that cost a duplicate draft somebody deleted, and under direct sending it costs a partner two copies of the same reply. `send_attempt` moves to `IN_PROGRESS` in its own committed transaction and *then* the provider is called. A crash leaves that row forever, deliberately — a row that reset itself would resend a mail that may already have been delivered, so the residue points at a human and `--health` is what points them at it |
| `claim_send` needs `BEGIN IMMEDIATE` and `isolation_level=None` | It is a read followed by a write, and sqlite3's implicit deferred transaction takes the write lock too late to serialise two processes racing for one claim. `pipeline.locking` cannot cover this: `flock` only excludes processes on the same machine, and two cron hosts are exactly the case. Eight real threads on eight connections are asserted to produce **one** grant |
| A `SENT` or `AMBIGUOUS` row is never re-attempted; a `FAILED` one may be, twice | Only a *confirmed* failure is safe to retry — the provider stated the message did not go. A timeout, a 5xx or a dropped connection may all have been accepted behind the front end, so `AmbiguousSend` is raised rather than returned: a failure is safe to retry and this is not, and the two must not share a code path |
| A 200 with no message id, or a message on another thread, is **ambiguous** | Not success. Reporting success on anything but an explicit `SENT` plus a message id is how a system claims to have answered a partner it never wrote to; and a message accepted onto a *different* thread exists, so it is not a failure either — filing it as sent would record it under a conversation that does not hold it |
| The recipient comes from the envelope, and the module cannot read content | `recipient.py` never names `body`, `attachments` or `text`, asserted on its AST. A support mail routinely carries other people's addresses — a forwarded chain, a signature, an `invalid_params` payload with a customer's email — and any of them read as a recipient sends one partner's diagnosis to somebody unrelated. **`Reply-To` is deliberately not honoured**: it looks like the correct header and is attacker-controlled in exactly the way the body is |
| **The reply is a reply-all** (2026-09-15, owner instruction) | Sender in `To`, everyone else on *that message's* `To`/`Cc` in `Cc`. `RecipientDecision.cc`, built in the same module from `Message.recipients` — the headers the provider parsed, never text — and `test_send_boundary.py` now also asserts on the AST that both `to=` and `cc=` at the one call site read off the recipient decision, so the copies cannot be assembled anywhere allowed to read a body. Still no `Bcc`, no `Reply-To`, no `Resent-*` |
| The Cc fails closed **on itself**, never on the reply | It is an addition to a reply that was already correct, so a malformed address, a `noreply`, or a list longer than `MAX_CC` (20) removes copies and sends anyway — it never withholds the answer. Past `MAX_CC` the list is dropped **whole** rather than truncated: the mail reached a distribution list or a forwarded chain accumulated everyone it touched, and copying an arbitrary twenty of a hundred people is a worse answer than copying none |
| Our own domains are dropped from the Cc, and that is not cosmetic | The support mailbox is on every one of these threads by definition. Copying it on our own reply puts the answer back into the inbox this pipeline reads its work from — and `_is_ours` already counts any `eko.co.in` colleague as us, so a thread's internal participants stay internal |
| The copies come from the **message being answered**, not the thread | Somebody dropped from the conversation three messages ago stays dropped. Accumulating every address the thread ever carried is the opposite of what dropping them meant, and it is how one partner's diagnosis reaches a person who was deliberately removed |
| "Authenticator Key" is a **sayable** phrase; its value is not | The first cut of `outbound.py` put the phrase on the internal-infrastructure list and rejected **seven golden production replies**, including every signature verdict — `rules/signature.py` has to be able to write *"the secret-key header contains your Authenticator Key itself, rather than the signature derived from it"*. Naming a credential and disclosing it are different acts; the value is held by `never_disclose`, which puts `profile.access_key` at the top of its list |
| The outbound validator reads `allow_secret_sharing`, never a second policy | Staging credentials are fixed published constants a confirmed-staging reply exists to state **in full**, and they are registered secrets — so a validator sweeping every registered value in both environments would refuse the reply this system is for. Production shares no secret under any configuration, which that class attribute already encodes |
| `{user_code}` is **not** an unrendered placeholder | 43 of the 101 documented paths carry a `{param}`, the registry matches by template, and a reply legitimately quotes the documented path back. Only `${VAR}`, `%(name)s` and `{{jinja}}` are refused — shapes the EPS documentation never uses. Third appearance of the family that decided `IDFB` and `MANTRA` were placeholders |
| The rule-id pattern is built from the **registries**, not from a shape | A generic `[A-Z_]+\.[A-Z_]+` would match a partner's own value. Reading the eleven prefixes out of `default_registry()` and `production_registry()` means a rule added tomorrow is covered and a look-alike is not. `ENGINE` is added by hand because it is not a rule — it is what `engine._mismatched` stamps |
| A `.txt` sample's header block is **stripped from the body** | `quoting.py` reads a body line beginning `From:` as the start of a quoted chain and discards everything after it — correct for a real mail body, where the envelope is not in the text. Adding a `From:` header to a fixture turned a thread with a perfectly good cURL into `skipped_no_request_evidence`. `_split_headers` consumes only the *leading run* of recognised header lines, so a quoted chain further down cannot supply a sender and a chunk starting with prose keeps every character |
| `--no-state` is now a **dry run**, not an unprotected send | Without the claim a re-run mails the partner again, and there is no acceptable version of that for an irreversible act |
| An unarmed run does **not** write `processed_thread` | Recording a withheld reply would make the thread a duplicate on the next run, so a dry run would silently consume its own backlog and the reply would never go once the switch went on |
| A withheld send still logs its `decision` | `SEND_ALLOWED` beside `WITHHELD NOT ARMED` is the single most useful line in a dry run: it names the mails that would have gone. Arming is decided in the orchestrator, **not** in `should_send`, so an unarmed run reports the substantive verdict rather than `SEND_BLOCKED_NOT_ARMED` for everything |
| Staging credentials are **fixed constants** | Exact match; no HMAC recompute, no freshness window, no clock |
| Never show partners the HMAC formula | Owner rule; give literal values. Guard rejects it |
| **A UAT URL with no port is not a fault** (2026-09-24) | `staging.eko.in:25004`'s certificate expired on 2026-08-11 and the host serves the same API on 443; two replies told partners to "use 25004" and the one who tried got `SEC_E_CERT_EXPIRED`. `UrlPortRule` stands down on a *missing* staging port only — an explicitly wrong one is still reported, `STAGING_BASE_PORT` and every constant built from it are unchanged, and production's 25002 is untouched. Tests that used a port-less URL as their "wrong port" example now use `:443` |
| Both ports are a **business rule** | 25004 and 25002 are omitted by the published bundle. Production's was in all four of the Integration Guide's title blocks and every sample cURL — but that document was deleted on 2026-09-21, so the distinction that made 25002 `GUIDE` no longer exists and both are `BUSINESS_RULE`. Registered as `production_base_port` / `staging_base_port` in `config/business_rules.json`, both marked as MCP asks. `UrlPortRule` reads `profile.port_authority` |
| `RuleAuthority` has **six** members | `DOCUMENTATION` · `GUIDE` · `VERIFIED` · `BUSINESS_RULE` · `CONFIGURATION` · `UNRESOLVED`. It had three, so `PRODUCTION_DIAGNOSIS_CASES.md`'s vocabulary was not expressible: a Guide fact was stamped "written down nowhere", and `initiator_id` — read live from `ekocsp.CellNumber` — was stamped as a config value. `tests/unit/test_authority.py` is the table; a new rule fails until it is in it. **No rule stamps `UNRESOLVED`**, by design. `version_authority()` stays `BUSINESS_RULE` on purpose: `UrlApiVersionRule` keys its *softness* on that value, so relabelling it alone would turn the v1/v2 advice back into a confident fault |
| `--data-urlencode` was **not** a recognised body flag | It is the flag every form-encoded sample in the Guide uses — all of AePS eKYC, the three AePS transactions, every DMT endpoint, BBPS Pay Bill. It fell through to the valueless-flag branch, so each field was skipped and its `key=value` token was then read as a bare positional. A partner copying Eko's own production guide sent a command whose **entire body was invisible**: every documented field reported missing, and `initiator_id`/`user_code` reported as absent credentials while sitting in the command we were answering. Repeated data flags now accumulate as curl concatenates them, rather than overwriting |
| Evidence is fused **per call**, not per field | The per-field order (latest message → body over OCR → cURL over prose) decides between candidates *for one field*; it cannot decide whether two candidates describe the same call. On a live thread a `postman request POST … --body` paste did not parse, so OCR of screenshots of a **different**, successful `fetch-pan` call supplied the method, the endpoint and a stranger's `pan_number`. `_one_call_only` groups candidates into units — one body, one attachment's text, one attachment's OCR — picks a primary, and sets aside any unit that *states* a different method or endpoint. Absence is never disagreement, so the ordinary case (URL in the body, headers in a screenshot) still merges. What is set aside is recorded in `NormalizedRequest.set_aside_calls` → `DiagnosisResult.degradations`, because the fix must not be silent. The asymmetry that decides it: a wrong exclusion costs an ask for something they sent; a wrong merge costs a confident answer about a request nobody made |
| A 3-digit number after `=` or `&` is **not** the HTTP status | Third instance of one misread. `phone_operator_code=164` at end of line hit `_STATUS_ANYWHERE`'s `\s*$` lookahead, so a real BBPS reply discussed "the HTTP 164 you received" on a call that returned 200 — after the same bug with a quoted key (`"status": 461`) and an unquoted one (`response_type_id: 461`). The guard tests the character before `match.start()`, not before the digits, which is what keeps `status=403` working: the pattern's own `status\s*[:=]?` prefix consumes that `=`. Matches inside a URL span are dropped too |
| Freshness that could not be measured is **reported**, not silence | No parseable message date meant `_staleness_ms` returned `None` and `evaluate` returned `[]` — nothing in `issues`, `checks`, `missing_information` or `degradations`, so a reviewer could not tell "fresh" from "never looked". Now `TIMESTAMP_FRESHNESS_UNMEASURED`, `UNCONFIRMED`, so it renders in the "could not verify" list rather than as a fault. `_status` also stops at freshness now: it stopped at the shape, so a **stale** timestamp recorded `VALID` and the "these are correct" line listed it as verified in the same reply that called it suspect |
| `registry_for` fails **closed** on an unknown profile name | It fell through to the staging rule set — the exact mistake `engine._mismatched` exists to prevent, one layer earlier |
| A documented **success** id is state, never a fault | `responseTypes` mixes success and failure ids with **no flag between them**, so deriving `informational` from a `status: 0` error scenario alone caught one subset and missed 27 success types: a partner pasting `status: 1259` — *AePS Registration Successful* — was told their activation had failed, against `expected: 0`. And it **shadowed** `production_status_codes.json`, which had 1259 right, because the endpoint is asked first. `sampleSuccessResponse.response_type_id` names the success id on 100 of the 101 endpoints — which is why skipping that field as "unread" was wrong: it is load-bearing |
| One documented cause, or none | The error-scenario fallback returned the **first** match, and 31 endpoints document two or more causes for one code — `dmt-initiate-transfer` has four for `status: 55`, so a transfer that failed on wallet balance was told its OTP was consumed. `status: 1` is excluded outright: it is the generic failure marker on 81 of the 136 scenarios and names nothing |
| `partner_note` is the outcome, not the guidance | Setting it equal to `meaning` defeated the split the field exists for and sent the documentation's own integrator instruction into a reply — 2434's reads *"…so branch on this id rather than on `status`"*. Every meaning has one shape: outcome, then an em dash or full stop, then guidance. A **fault** keeps its full meaning (there the tail is the fix); a **state** keeps only the outcome. Backticks are stripped from anything partner-facing — nothing downstream renders markdown |
| An all-caps value is **not** a placeholder | `[A-Z][A-Z_]{3,}` matched `IDFB`, the documented example for `bank_code` — so a correct request was told "the URL still contains the placeholder", at CONFIRMED, as fix #1. It matched `MANTRA` too, which this file already records as accepted and not to be "fixed". Third time: absence of a documented counterpart is not evidence of a wrong value |
| Clearing `body` is not enough — clear `raw_body` too | `_render_body` falls through to `request.raw_body` when `body` is empty, so moving the parameters into the URL and clearing only the dict re-printed the partner's **uncorrected** body underneath the corrected query. One command carrying `?initiator_id=<right>` and `--data '{"initiator_id": "<wrong>"}'` |
| A parameter the partner sent is never dropped | `_rebuild_query` kept only the keys that appeared in `body`, so the "corrected" command sent **fewer** parameters than the original wherever fusion produced no candidate for one. A repeated key now collapses to its last value instead of being emitted twice |
| A credential may travel in the **query string** | `find_credential` searched headers then body, so every BBPS and DMT GET reported `initiator_id` MISSING — on a URL reading `?initiator_id=…`. Asking a partner for a value printed in the request we are answering is the specific annoyance this extractor exists to prevent |
| A path placeholder is marked in the corrected command | The reply said "substitute the real user_code into the path" and printed `{user_code}` unchanged underneath it |
| A state is said **once** | `_partition` renders every `TRANSACTION_STATE` explanation after the greeting; `_response_meanings` then emitted the identical string under "What the API reported" |
| The **endpoint** is asked about a response code first | 41 documented response types across 25 endpoints and 136 error scenarios across 59, and none of it was read — every verdict came from a global sixteen-code table plus nine hand-transcribed Guide codes. A global table cannot say what the documentation says: `status: 97` is "invalid Aadhaar encryption" on the AePS eKYC calls and "a required field is missing" on BBPS, so one table has to pick one and be wrong about the other. The order is endpoint → published global table → the environment's own extras. **No rule changed to gain this** — the endpoint returns the same `StatusCode` shape, so it is simply asked first |
| Deliberately **not** a second rule beside the response rules | The plan called for `RESPONSE.ENDPOINT_HTTP_STATUS` and `RESPONSE.ENDPOINT_TRANSACTION_STATUS`. Two rules reporting the same code is one symptom with two owners, which this file already records as the way a partner gets sent in two directions at once — and `_dedupe` keys on `(rule_id, field)`, so it would not have collapsed them |
| `response_status_id` is **not** the outcome | The Guide is explicit: it "may be 0, -1, or 1 across these APIs (lookups and bill fetch often return -1 on success); rely on status and the documented response_type_id to branch". Reading it called a **successful lookup** a failure. `response_type_id` is the documented alternative, usable only where the endpoint's own table says what the id means — `-1` appears in every documented failure and names nothing. Only `response_status_id == 1` still counts as a failure, and it reports one that *names nothing*, at UNCONFIRMED with no `expected_value`: a `!= 0` test reproduced the very fault the change was removing |
| `status: 0` is not always the end of it | `bbps-district-discome` documents 2434 as *"Districts could not be fetched. The envelope still carries `status: 0`, so branch on this id rather than on `status`"*, and 15 of the 136 error scenarios are that shape. Returning on the success code read the envelope and ignored the documentation's own instruction about it. Derived from the example's `status: 0`, not from the prose — a fact about the documentation rather than a reading of it |
| The reply prints **what the API reported** | `response_notes` fed only the opening clause and the explanation behind it was computed then thrown away. Harmless while every 461 meant "a generic failure, try after some time"; expensive now, because on the biometric eKYC call the endpoint's own docs say *"OTP steps skipped — Send OTP and Verify OTP must both succeed first"*, the most actionable sentence on the ticket. An undocumented code is left out: "not documented" under that heading is noise wearing the clothes of an answer |
| 31 response types carry a documented **`next`** | Loaded as `ResponseType.next_slug` and read by nothing yet: together they are a documented sequencing graph, which is what will make a prerequisite finding `DOCUMENTATION` rather than invented |
| The registry keeps **every** documented parameter | Filtering `in == "body"` discarded **98 required parameters across 59 of the 101 endpoints** — all 45 path parameters and all 88 query ones. Every one of the 30 GET endpoints was unvalidatable on the payload side, and `bbps-fetch-bill` documents eight required parameters of which *all eight* are query parameters: a partner who sent three was told about none of the other five. `ParamSpec.location` carries where each belongs, and a test asserts **0** endpoints lose a required parameter at load |
| `PAYLOAD.REQUIRED_FIELD` is **body-only** | Its every sentence says "request body", so with query parameters loaded it would have told a partner a query parameter was missing from a body they never sent one in. `PAYLOAD.REQUIRED_QUERY_PARAM` and `PAYLOAD.REQUIRED_PATH_PARAM` own those and say where they belong. The body rule also stays silent on a query-only endpoint: "the request body was not visible" is a question the documentation already answers |
| A required parameter is looked for **anywhere** | `request.field_anywhere` reads the body *and* the URL's query string. The extractor puts query values into the body, but a rule must not depend on that having happened — a request handed straight to the engine (a golden case, `diagnose_file.py`) has a URL and no extraction behind it. `query_params()` lives on `NormalizedRequest` because `app/diagnosis/` may not import `urllib` at all |
| `PAYLOAD.UNDOCUMENTED_FIELD` is `LIKELY`, never `CONFIRMED` | Owner decision, and not caution for its own sake: the published bundle is demonstrably incomplete — the Guide's own ISSUES section lists corrections to it — so "not a documented parameter" is a statement about our snapshot, not about the request. Silent where the documentation says the set is **open**: BBPS bill-fetch and pay both say the fields "vary by operator" and name `Get Operator Parameters` as the source of truth. `parameters_vary` reads that from the docs rather than from a hand-maintained list, because a list is a second place to forget |
| A corrected **GET** puts its parameters in the URL | Two faults in one command on the live BBPS ticket: the URL was a bare path so it could not run at all, and every parameter was *also* written into `--data` — so the corrected `initiator_id` went into a body the API does not read while the wrong one stayed in the query it does. **A corrected command that sends the value we just called wrong is worse than no command.** A host-less URL is completed from the profile base URL only where the environment is confirmed; a guessed host in a command presented as runnable is the same wrong advice the drafter withholds everywhere else |
| A placeholder is **declared, not valued** (2026-09-24) | `[production initiator ID configured]`, `<masked>`, `<epoch ms>`, `{CUSTOMER_MOBILE}`, `[GENERATED_HMAC_SHA256_SIGNATURE]` — partners who redact, or write with AI tools, put a description where the value goes, and each was judged as a value ("Provided: [production"). `normalizer.is_placeholder` drops them in `_fuse` and records the name as declared; a body field also goes into `NormalizedRequest.withheld_body`, which excuses it from `PAYLOAD.REQUIRED_FIELD` — `declared_body` deliberately does not, since a list typed elsewhere must not excuse a field the visible body lacks. `<` is narrow on purpose (PID blocks are XML). Label lines — `Headers:`, `Body:`, `Response:` — are never headers |
| A labelled credential followed by a **sentence** is not a value | `initiator_id - Merchant does not exist in system.` is the API's `invalid_params`, and "Merchant" went to a partner as their initiator ID. `_SENTENCE_CONTINUES` skips it — only when the value does not itself look like a credential, so "Developer Key: ad81… is being used" still reads |
| A partner's **own** path placeholder is not a finding | `{CUSTOMER_MOBILE}` where the docs say `{customer_id}` is a redaction; the docs' own name pasted unfilled is still reported. And a `status: 0` response beside the path means the call succeeded, which a literal placeholder cannot do. The corrected command marks any `{…}` as `<the real …>` either way |
| The corrected command must **name an endpoint** | `_names_an_endpoint`: four replies carried `curl 'https://api.eko.in:25002/ekoicici'`. An endpoint identified from the text now completes the URL from its documented path (confirmed environment only); anything still pathless gets no "Corrected request" at all. And on production the partner's `secret-key`/timestamp are **always** replaced with the generation instructions — a verified signature was being reprinted with its old timestamp |
| A secret is never asked for by email | The "please send them" list excluded nothing, so every partner who kept their keys out of the mail was asked for them. `templates._unshown_secrets_line` now says the request must carry them and that there is no need to email their values |
| A wrapped URL and a logged envelope are read | `…/cash-withdrawl/` + newline + `<customer number>` is rejoined (`_WRAPPED_URL`, one path-like token only). `{"request": {"url", "headers", "payload"}, "http_code": …}` is read field by field (`_from_envelope`) — its headers had been "not present" |
| A body shown **without headers** is an excerpt | `PAYLOAD.REQUIRED_FIELD` is `LIKELY` there, not `CONFIRMED`: a JSON block under "the payload being sent is" was three fields of a call that worked below the OTP threshold |
| A path placeholder left in the URL is a finding | 43 of the 101 documented paths carry a `{param}`, and the registry matches by **template** — so a path pasted straight from the docs *resolves*, and nothing noticed the value was `{user_code}` rather than an agent code |
| The test fixture carries **one endpoint per shape** | It held three PAN endpoints, which is why a GET-with-query-parameters and a templated path had never been exercised by a golden case at all. `bbps-fetch-bill` and `activate-aeps-fingpay` are now copied **verbatim** from the pinned bundle, so the fixture cannot drift from the shape it stands in for |
| An unknown field name is quoted **verbatim** | `_label_for` title-cased anything without an underscore, so `devicenumber` became "Devicenumber" beside `service_code` left alone — two different kinds of thing, one of them misspelled. A field name is a literal and it is the partner's, not ours to restyle |
| A **response-only** ticket must never be skipped | The skip gate first used the relevance helper, which reads only the request and the HTTP status — so a mail pasting *only* the API's response carried no url, method, header or body and was dropped undiagnosed. That is the most valuable shape there is: `invalid_params` is the platform naming its own broken field, `CONFIRMED` and environment-independent, so it is exactly what the scoped refusal was built to let through. The gate cancelled its own sibling. `diagnosable_evidence` is the wider predicate; and the relevance markers now include `response_status_id`, `response_type_id` and `invalid_params`, which appear in no newsletter |
| Only `developer_key`, `secret_key`, `auth_key` **prove** an environment | Rung 4 accepted any of the six, and `user_code` is published (this file says it is *not* a production credential) while `initiator_id` is the partner's own mobile. A foreign production key plus the UAT `user_code` classified STAGING, reason *"the fixed staging user_code, which only UAT uses"* — false. And a wrong STAGING verdict is the expensive direction: sharing is on, so it hands them UAT credentials as the correct ones |
| `HEADER.CONTENT_TYPE` is **not** environment-independent | It judges against `accepted_content_types`, which differs by environment on purpose. Listing the `HEADER.` prefix in the independent set told a partner who might be live on production that the form-encoded body Eko's own Guide teaches them is wrong. Only `HEADER.REQUIRED` is listed |
| A `prerequisite_command` is environment-**dependent** | `PAYLOAD.LOOKUP_ID` is a fair finding everywhere — a state name where an id belongs is wrong in both environments — so it unlocked the draft *and* printed its command, which is built from `profile.base_url()`. With the environment unknown the loaded profile is staging, so the reply carried `curl 'https://staging.eko.in:25004/ekoapi/v3/…get-states'` twice: verbatim the failure the block's own comment claims to prevent. The view strips the command per issue |
| The named-endpoint fallback is tried when the URL **fails to resolve**, not only when it is absent | Returning a raw path instead of `None` silently disabled it (`endpoint_path in (None, "/")`), so a proxy URL beat the endpoint a screenshot had named and the method and payload checks went silent again — the exact suppression the change was lifting |
| An **unterminated** `<html` must be bounded | The open-ended alternatives ran under DOTALL to the end of the message, so on a mail whose fragment was followed by the partner's cURL, `response.raw_body` held that command *and its developer_key*. Two harms: a request-side credential on the response object, and `_GATEWAY_REFUSAL` matching `<html` inside the blob so any 403 ticket with a stray tag was told its IP was not allowlisted. Bounded at a blank line |
| The `&`/`?` terminator belongs on the **credential** branch only | Put in the shared label pattern it also truncated a labelled URL at its `?` — and all of BBPS is GET with query parameters, so the corrected command dropped every field the partner sent. Worse, the bare-URL scan then emitted the full URL at the same precision, so `_is_ambiguous` flagged `url` and downgraded every URL finding |
| Rung 3 reads `profile.base_port`, never a constant pair | A hardcoded `{25004: STAGING, 25002: PRODUCTION}` goes stale the moment `STAGING_BASE_PORT` is overridden — the same divergence already recorded for `UrlPortRule`. The cost is that a production port behind an unknown host stays UNKNOWN rather than being guessed at |
| A reported code is **never silently dropped** | `HttpStatusRule` stands down on any documented transaction code, but the transaction rule only claimed `http_status` when the body had no `status` — so a body reporting *success* beside a reported failure made both silent. A success body cannot explain the failure they wrote in. `_asks` needed the same fallback, or `cause_in_response` never fired for a prose-reported 461 |
| `refused_environment_unknown` is **scoped**, not blanket | It was the largest outcome in the log — 43, against 11 drafts ever created, with `URL.NO_URL` on 36 — and refusing whenever the environment was unknown threw away every finding that did not depend on it: a wrong method, a required field, a `wadh`, a field the API's own `invalid_params` rejected. The refusal now needs *nothing* environment-independent and CONFIRMED to be present. **Withholding the credential values is not enough on its own** — the URL rules state concrete constants, so a first cut drafted "please use staging.eko.in" and "port 25004" to a partner who might be live on production, and a credential compared against UAT constants is not merely unquotable but unjudgeable. `_environment_independent_view` drops every dependent verdict from the *reply* and appends one question; the stored result keeps them all, because the audit record must say what was compared |
| A fixed staging credential **settles the environment on its own** | The new rung 4 of the ladder, and the one that answers a ticket with no URL. The UAT credentials are fixed constants shared by every partner, so an exact match really does say UAT — and it is not a new kind of trust: rung 1 already treats the same evidence as strong enough to *override* a production host marker. `EnvironmentVerdict.signals` records every rung considered, so "could not establish it" is auditable rather than a shrug |
| The staging path prefix is deliberately **not** a rung | `/ekoapi/` is as much a staging marker as `/ekoicici/` is a production one, and the symmetry is tempting — but the costs are not symmetric. Classifying a production ticket as staging hands the partner UAT credentials as the "correct" values, because staging sharing is on. Where the prefix is corroborated by a matching fixed credential, rung 4 has already decided |
| `_enrich` returns a **`Thread`**, not a list of messages | It handed back `list[Message]` and the caller kept the original thread, so everything reading `thread.inbound_text()` — the relevance gate and the partner resolver — saw attachments whose `text` is `None` until enrichment runs. A CSP code present only in an OCR'd screenshot was invisible to both while the extractor read it fine: the resolver reported "no identifier in the thread" about a thread that named its partner. `replace()` rather than a hand-built `Message`, which had been dropping `is_draft` and `recipients` |
| A thread with no request gets **its own outcome** | `skipped_no_request_evidence`. A ledger request or a cyber complaint that names the Eko wallet passes the marker clause and then has nothing to diagnose; it used to fall through and be counted as an environment failure. A metric that cannot tell "we failed" from "there was nothing here" is one nobody acts on |
| `NormalizedResponse.raw_body` is **populated** now | `ACCESS.IP_WHITELIST` reads it to tell a network refusal from a credential one, and nothing ever set it on the live path — so the rule was reachable only from a hand-built golden case, dead for exactly the tickets it was written for (the eighth largest cluster in the corpus). `_from_gateway_page` captures a pasted HTML error page or a bare `Forbidden` line; the rule still requires a 403 *and* no parsed API body before it says anything |
| Endpoint resolution works on a **host-less or prefix-less** path | `parsed_url()` returns `None` without a hostname, so `Request: GET /ekoicici/v1/customer/payment/bbps/bill?…` produced no endpoint — while the environment gate had already read that same path and classified the ticket production. `METHOD.MATCH` reads `MISSING` as "no URL at all" and stays silent, and every payload rule needs the spec. One `bare_path_of` now serves both, because two spellings of "get the path out of a possibly host-less URL" is two answers to one question — and they had already diverged |
| Every body field has **provenance** | A rule asking `context.ref("piddata")` got `EvidenceRef.absent()` — "not present in any message or attachment" — as the stated basis for a finding about a value in the request we were reading. And `_emit` overwrote the attachment filename with the matched text, destroying the only recognisable pointer to which screenshot a value came from. Both now carried |
| A labelled value stops at `&` and `?` | A labelled credential *inside a query string* swallowed the rest of it: `?initiator_id=9962981729&phone_operator_code=164&…` produced `initiator_id` = the whole tail. The structured extraction still won the field, so the value was right — but two values in one message is what `_is_ambiguous` flags, so a CONFIRMED wrong initiator ID was downgraded to LIKELY and rendered under "we could not verify" while stating the correct value in the same breath |
| A documented **transaction** code is not an HTTP status | Fourth appearance of one family, after a quoted JSON key, an unquoted one and a query value. A live BBPS ticket wrote `Response: 461` with no body, so it arrived as `http_status` and the reply opened "including the HTTP 461 you reported" on a call that returned no HTTP error. `461`, `463`, `342`, `347`, `319`, `346` are all documented transaction outcomes in the range an HTTP status occupies, and none is a real HTTP code. `HttpStatusRule` stands down and `TransactionStatusRule` picks it up — silence would have been the other wrong answer |
| A command announces itself in its **first** word | The `postman` opener's strictness gate used `any(t.startswith("-") for t in tokens)`, which a **bare hyphen** satisfies — so "Postman collection - attached for reference" parsed with `url='collection'`, at `P_STRUCTURED`, which outranks everything. A prose line above a real cURL in the same body won the URL outright. Test the first token only |
| The data flag travels **with** its value | `-d`/`--data` and `--data-urlencode` share one bucket, and `&` separates fields for the first and is data for the second. Splitting every chunk on its first `=` alone turned `-d 'initiator_id=99&user_code=123'` into `{"initiator_id": "99&user_code=123"}` — `user_code` reported as an absent credential, `initiator_id` reported INVALID with a value nobody sent |
| The `=` in the status guard must be **glued to an identifier** | `[=&?]\s*$` matched a spaced prose `=` too, so the guard written to stop `phone_operator_code=164` also silenced `Response = 403 Forbidden` — the most commonly reported failure in the mailbox. A query assignment has no space before its value; a sentence almost always does |
| Only **structured** evidence identifies a call | `_from_prose` emits any URL containing "eko", so "the docs are at https://developers.eko.in/docs/pan-advanced" gave the body a `url` — and `_one_call_only` then read the screenshot holding the *actual* request as "a different call" and discarded its method, headers and every body field, asking for a request the partner had attached. A call signature is built only from `P_STRUCTURED` candidates, and a documentation host (`developers.eko.in`, `eps.eko.in`) is never a request URL. **The known limit below it is now closed** — see the next row |
| A unit is one pasted **command**, not one piece of text | The limit the row above used to record, and a live production ticket walked straight into it: BBPS Fetch Bill worked for one Bangalore biller and failed for another, and the partner pasted both commands in one mail — the working one first as the contrast, the failing one second. Both were one unit, so no conflict was detectable and per-field fusion took the first of everything: **every finding in the reply described the call the partner had just told us was fine**, down to a corrected command carrying the working biller's operator code. `Candidate.call_id` splits a text carrying **two or more** parseable commands, and `_signature` gained a **query fingerprint** so two calls to one endpoint are distinguishable at all (`GET /…/bbps/bill` is both of them). `client_ref_id` is excluded from that fingerprint — the documentation says to use a fresh one per attempt, so a difference there is a retry, not another call |
| The **caption** above a command decides which one is answered | Splitting alone answers the wrong call: neither command is better *evidence*, so every rank ties and the choice falls to document order — which is the order a partner naturally writes them in, contrast first. `_call_outcome` reads the last two non-empty lines above each command for "this one works" / "this one always fails". Two non-empty lines and no more, because the paragraph above named *both* billers in one sentence. A caption saying both, or neither, ranks between the two and leaves document order exactly as it was |
| A single command is still **one unit with its prose** | The split is conditional for this reason. Give a lone command an id and it separates from the sentence above it, and a `user_code` typed in prose stops merging into the call underneath. Worse, the *other* scanners re-read the same text: in the DMT/fetch-pan case `_from_json` parsed the screenshot's `--data` block independently, so the fields of the call we had just set aside walked straight back in one grouping later. With two commands present their spans are **blanked** (to spaces, keeping every offset and line) before the looser scanners run; with one, nothing changes |
| `curl` with no `-X` and no body is a **GET** | The parser knew a body implies POST and left the other half `None`, and all of BBPS is a GET written exactly that way. Two faults in one production reply: `METHOD.MATCH` reported "the HTTP method used was not visible in what was shared" about a command that states it perfectly well, and the corrected cURL — which defaulted an absent method to POST — was written `--request POST` directly under our own numbered instruction to use GET. `postman request` is deliberately left saying nothing: it is a transcription of a UI, not a command with a documented default |
| The original command prints **only what they sent** | `render_curl` defaulted an absent method to POST, so "as the partner sent it" carried a verb they never wrote. And `body` is *reconstructed* evidence — the extractor copies every query parameter into it so the credential rules can find an `initiator_id` living in a URL — so a BBPS GET had all eight query parameters printed back a second time as a `--data` JSON block it never carried. Only a value the URL already holds is dropped; a field described in prose has no other home in the command and is still shown |
| A **URL carries no types** | `PAYLOAD.TYPE` iterates `request.body`, which holds those same query values, and does not look at `ParamSpec.location`. `category` is documented `number`, every query value is text on the wire, and a live reply told a partner that `category=8` in their own URL "is documented as number, but a str was sent" — the only correction available was the one they had already made. Narrowed, not dropped: a query value is skipped only when the string *reads as* the documented type, so `category=eight` is still reported |
| `PAYLOAD.PREREQUISITE_LOOKUP` — the parameter set another call decides | `parameters_vary` is read off the bundle's own "**Parameters vary by operator**" on `bbps-fetch-bill` and `bbps-pay-bill`, and it was read by exactly one thing: a guard stopping `PAYLOAD.UNDOCUMENTED_FIELD` firing on a field the operator legitimately requires. Nothing ever said the positive half, so the most common BBPS ticket there is — *works for this biller, fails for that one, same code and same credentials* — got a list of findings about the eight parameters the bundle *can* enumerate, none of which differ between two billers. The rule names `Get Operator Parameters` and hands back a runnable call for that operator. Three limits, each costing a false finding if dropped: it needs a failure **the endpoint documents** (otherwise it fires on every successful fetch), it **never names a parameter** (we do not hold the table), and it reports `operator_parameters` rather than the response code, which `RESPONSE.TRANSACTION_STATUS` already owns. **Its own limit:** endpoint-scoped, so a bill fetch answered with the global bucket code `461` does not reach it |
| A prerequisite command's headers are **`--header` flags** | `call_command` joined `_AUTH_HEADERS` as bare `developer_key: <your developer_key>` lines. The shell reads those as further positional arguments and curl takes the first as a second URL — a command presented as runnable that cannot run, which is the one thing that module exists to prevent |
| `VERIFIED` means something was **actually looked up** | Returning it unconditionally for `initiator_id`/`developer_key` reproduced the exact fault the enum was widened to remove: on an unidentified partner, findings reading *"could not be checked"* were stamped `VERIFIED`. A label is only worth having if it can be false |
| Accepting form-encoded means **rendering** it too | Removing the false `WRONG_CONTENT_TYPE` left the corrected command carrying the partner's form-encoded Content-Type above a `--data '{…}'` JSON body — unrunnable, with nothing saying why. Same failure the multipart branch exists to prevent: the media type and the body are reconstructed together or not at all. Now `--data-urlencode` per field, the Guide's own shape |
| One ticket's failure costs **one ticket** | `run()` was a bare list comprehension over `process`, so an unexpected exception aborted the whole run and every later ticket got no `runs.log` block — the "a run that writes nothing looks like a quiet mailbox" case. `_process_isolated` catches `Exception`, never `BaseException`, so Ctrl-C still stops |
| `record()` runs even when `evaluate()` raised | They shared one `try`, so a credential rule that threw while comparing also erased the proof it had compared — and `test_credential_coverage` asserts all six leave a record |
| `threads.get` rejects `format=raw` | List minimal, fetch each message raw |
| Bare `urllib` User-Agent → Cloudflare `403 error 1010` | All requests go through `app/net.py` |
| `LogRecord` reserves `filename`, `module`, … | `event()` nests fields under `event_fields` |
| HTML mail double-spaces a cURL | A command ends on no-backslash + balanced quotes, not a blank line |
| NBSP and smart quotes break JSON/shlex | `app/evidence/text.py` normalises before parsing |
| Masked credentials (`becb****40567`) | Judged on the characters left **visible**. A visible character that disagrees is `INVALID` and `CONFIRMED` — they showed us that character themselves. All of them agreeing is still `UNCONFIRMED`: the hidden run is where a wrong key hides. Superseded the old "`UNCONFIRMED`, never `INVALID`" rule on 2026-09-01, by owner instruction |
| A masked `secret-key` is checked **before** the base64 test | A redaction is not base64, so the other order told every partner who masked their signature it was malformed |
| `secret-key-timestamp` must be **13 digits** | `eps.timestamp_unit`. A 10-digit seconds epoch read as milliseconds lands in 1970, so freshness fired and reported a stale clock — the symptom, not the cause. `TIMESTAMP_WRONG_UNIT` is reported *instead of* staleness, never beside it |
| The corrected cURL never reprints a value we just called wrong | A masked credential we cannot substitute becomes `<please supply>`; a wrong-unit timestamp becomes `STAMP_HERE`. Echoing their own redaction back is a "corrected" command that cannot run |
| `PartnerCredentials.developer_key` exists and is normally **empty** | A fingerprint answers "is this whole value right?" and a partner who redacted their key has not sent a whole value to hash. Only a held key can judge `443a5**************8622`. An operator populates it per partner or not at all |
| A logged **header map** is a JSON object, not a cURL | `[Eko Request Headers]: {"developer_key": …}` is how a partner's own server prints the call it made. `_from_json` classified an object as a request body or a response body and dropped everything else, so all three auth headers read as `NOT_PROVIDED` and the reply asked for what was in the message we were answering. The header branch is **last**, after both marker sets, so a body carrying a credential stays a body; only a *credential* header makes an object a header map, and only recognised names are taken |
| The CSP-code label must **start a word**, and the code must **end one** | An AePS ticket pastes the base64 PID block, and one contains `…VsicSp2v42FfO6tfUALQq+…`. The unanchored label matched `cSp` inside the ciphertext and took the next 15 base64 characters as a code — a second candidate beside the real one, so the resolver refused `MULTIPLE_PARTNERS_MATCHED` and every credential went unverified on a thread that named its partner twice. Same family as `server_creds_share`'s `\b` incidents: guard on *not another alphanumeric*, both ends |
| The "these are correct" line is gated on `fixes or checks`, not on `fixes` | A ticket where nothing is provably wrong still has a body — the "could not verify" list — and suppressing the line there tells a partner we confirmed nothing about a request whose signature we had just recomputed and matched |
| A documented path with a `{param}` is matched by **template** | 43 of the 101 endpoints carry one. String equality can never join `/agent/36855003/…` to `/agent/{user_code}/…`, so every DMT sender call, every PPI call and every AePS customer call resolved to nothing — reported as "we cannot confirm this endpoint", which then suppressed the method check *and* the body check, because both are answered from the spec. A literal path is tried first and always wins; a parameter never spans a `/`, or `/refund/{tid}` would claim `/refund/123/otp` |
| A console object dump is read, and it is **not JSON** | Node's `util.inspect` writes unquoted keys, single-quoted strings and trailing commas; PM2 puts `4|Rajesh  | ` in front of every line. Both are stripped/parsed in `app/evidence/extractor.py`. Only blocks `json` itself could not read are considered, so a real parse is never displaced. Nested objects are read **recursively** — an emptied `{}` handed back a corrected command that dropped a field the partner had filled in — and unquoted scalars are typed as `json.loads` would type them |
| A number inside a **balanced object literal** is a field, never the HTTP status | The old guard required a *quoted* key. Node prints `response_type_id: 461,` unquoted, so 461 — Eko's transaction code — was reported to the partner as "the HTTP 461 you reported" on a call that returned 200. Prose is what sits outside the braces, which is why `Response: 403` still reads |
| The HTTP method is read from `[Eko HTTP PUT]` | The verb must follow the word HTTP. A bare `PUT` in a sentence is a word ("we put the value in the header"), and a guessed method tells a partner to change the one thing that was right |
| The Content-Type is judged against an **accepted set**, per environment | It was hardcoded to `application/json`, and 100 of the 101 endpoints are JSON — which is why it went unnoticed. The one that is not is `PUT /admin/network/agent/{user_code}/aeps-fingpay/activate`: three of its required fields (`pan_card`, `aadhar_front`, `aadhar_back`) are **file** uploads, so it takes `multipart/form-data`. A partner calling it as JSON gets 461 with an empty reason, and the reply was telling them to keep sending JSON. A rule whose authority is `DOCUMENTATION` must read the documentation. **And one documented value was still not the whole answer:** the bundle declares `application/json`, `required: true`, on 100 of 101 endpoints, while the Guide says production takes `x-www-form-urlencoded` **or** JSON — "can use any of the both" — and every form-bearing sample cURL in it is form-encoded. So `profile.accepted_content_types()` returns a set: form-encoded on production reports **nothing**, and on staging it is `LIKELY` rather than `CONFIRMED`, because nothing documents UAT either way. `expected_value` stays a single media type — the corrected cURL writes it into the command — and the alternative goes in the prose |
| **Closed:** the multipart cURL, in both directions | This row said the corrected command was still `--data '{…}'`; it has been `--form` parts with no Content-Type since the row two above it landed, and the row contradicted its own neighbour. The **original** was the half still broken, and differently: `--form` was discarded at parse time, so the command captioned "as the partner sent it" showed no body at all — and once the parts *were* read it printed them as a `--data` JSON document, local file paths included. `NormalizedRequest.body_is_multipart` is what the renderer reads, and it is deliberately not the endpoint's documented media type: a JSON body sent to the multipart endpoint is a real ticket — it is what `HEADER.CONTENT_TYPE` reports there — and rendering *that* as `--form` would misquote the request. Their own part values are quoted back in the original; the corrected one uses placeholders, because we do not know the paths on their machine |
| `state_id` is an **id from Get States**, not the state's name | `PAYLOAD.LOOKUP_ID`. The confirmed root cause of a real activation failure: the partner sent `state_id: "Madhya Pradesh"` where `14` was wanted, and the API answered 461 *"Failed! Please try after some time"* — which names nothing. Six days. Same for `shop_type` (Get Shop Types). The rule reports only that the value is not an id, **never what the right id is** — we do not hold the lookup tables, and it only judges a field the matched endpoint actually documents, so the table cannot leak onto an API using the name for something else |
| `invalid_params` in a pasted response is the **API naming its own broken field** | `RESPONSE.INVALID_PARAMS`, `CONFIRMED`, quoting the platform verbatim. `production_status_codes.json` had said since day one that 461's real cause lives there, and nothing read it. Worse: the partner's own HTTP client maps responses into a fixed schema, so it **dropped the key before logging** — and rewrote `response_type_id` from `status` (every documented failure in the Guide has `-1`; every response they pasted had `response_type_id == status`). Neither they nor we ever saw the answer the API was giving on every attempt |
| The accepted value now lives somewhere the drafter can read | `config/endpoint_field_values.json` and `PAYLOAD.KNOWN_VALUE`. The row below has said `MANTRA` is accepted since the day it was written, and a UAT partner asking *"the exact mock string for modelname that is currently whitelisted"* still got **"Please correct modelname and retry"** — their own error message returned to them. `PAYLOAD.API_REJECTED_FIELD` names the field the API named and can say nothing more; where somebody has established what the API takes, that belongs in a file rather than in prose. It **stands down** for a field the table answers: one symptom, two owners, and `_dedupe` keys on `(rule_id, field)` so it would not have collapsed the pair |
| `PAYLOAD.DOCUMENTED_EXAMPLE_REJECTED` is **reviewed, not derived**, and the golden suite is why | The first cut compared the rejected value against the endpoint spec's own `example` for any field on any endpoint — no config, fires everywhere. It fired on `prod_029`: a partner sent `pan: ABCDE1234F` to the PAN-verification API and got *"The pan format is invalid."*, and the rule reported **our documentation** as broken. That example is a specimen of the *shape*; it is nobody's PAN and was never meant to verify, and the same holds for every field carrying the partner's own data. Which fields are the other kind — a device model, a bank code, an enum — cannot be read off the bundle, so a person decides in the file |
| The our-end refusal is read **narrowly** where we can still answer | `DOCUMENTED_EXAMPLE_REJECTED and not KNOWN_VALUE` → `refused_our_end`. With an accepted value on record the reply is "send this instead; our page is wrong and we are correcting it", which implies no work nobody did and will not fail on retry — so neither half of the standing rule's own justification holds. The same argument the Guide layer already makes about this endpoint, where a blanket our-end advisory is reviewed **false** because it "would remove the project's highest-value drafting path" |
| `PAYLOAD.ALSO_CHECK` never claims the cause | `production_status_codes.json` says 461 corroborates nothing, and that stands. An `also_check` entry says only *this is a known cause of exactly this status on exactly this endpoint, and nothing in the thread let us check it* — `UNCONFIRMED`, so it renders under "we could not verify" rather than as a numbered correction, and it is kept out of `missing_information`, where it read "form-data: could not be confirmed from available evidence" and named no artefact anybody could send. `owned_when` names the request fields whose presence means `PAYLOAD.LOOKUP_ID` or `HEADER.CONTENT_TYPE` can judge it properly, and it stays silent then |
| A blank `provided_value` printed a **bare `Provided:`** | `ApiRejectedFieldRule` read `str(body_field(field) or "")`, so a ticket pasting a response and no request — the most valuable shape there is — produced `""`, and `_render_fix` prints the label whenever the value is not `None`. A real reply carried `Provided:` with nothing after it, telling a partner what they sent and then not saying. `None` now, the renderer checks the value rather than only whether it is set, and the *advice* changes with it: "please correct it" is their own error message handed back when we cannot see the value, so it says we cannot see it instead |
| The partner's **own words** are the last rung of the environment ladder | `app/evidence/environment_statement.py`, read once over the thread's typed text in `_fuse`. A ticket subject-lined `UAT Blocked: …` and opening "we are integrating in your Sandbox/UAT environment" was answered with a draft *asking* whether the request was against staging or production. Two rules keep it honest: an environment named inside a **plan** is not a statement about this request ("so we can unblock this and move towards production" — judged per mention in a 4-word window, because "we tested in UAT before going to production" is one sentence whose UAT half is a plain fact), and **two environments surviving that filter means UNKNOWN**, not "production wins" |
| A **stated** environment confirms, and quotes nothing | `EnvironmentVerdict.from_statement`. Every other rung reads the request; this one reads prose, and the costs are not symmetric — classifying a production ticket as staging hands the partner UAT credentials as the correct values, which is the same asymmetry that keeps the staging path prefix off the ladder entirely. So `may_share_secrets()` is false, **and** `_expected_display` returns `WITHHELD` for the non-sensitive credentials too: believing the statement first printed four numbered instructions quoting the UAT `initiator_id`, `user_code` and a **fixed** `secret-key-timestamp`, and a fixed timestamp is bad advice in either environment |
| The endpoint **slug** identifies an endpoint, matched *as a slug* | `activate-aeps-fingpay` in a subject line, where the body named no path at all — so the endpoint went unresolved and every endpoint-scoped check stayed silent, including the two holding the answer. All 101 slugs are distinct. **Matched on the raw text with its separators intact, never on the normalised word stream**: read off the word stream `voter-id` matched "the Voter ID Verification call" and `send-otp` would match "we send OTP to the sender" — ordinary prose, scoring the full margin over the *name* of the endpoint the mail is about. The boundaries reject an adjacent alphanumeric or `-`/`_`, which is also what stops `bank-account-verification` matching inside `bulk-bank-account-verification` |
| The **subject line** is evidence, for endpoint identification only | Not put through `_extract`: a subject is a summary, not a transcript, and letting the loose scanners read it would have a paraphrased status code or a truncated URL contribute to the request itself. `_from_docs_page` is the one scanner whose signal a summary genuinely carries |
| An endpoint identified **from text** has no path parameters to be missing | `PAYLOAD.REQUIRED_PATH_PARAM` read `context.endpoint_path`, which under `endpoint_from_text` is the *documented template* — so its `{user_code}` is ours, not theirs, and the rule told a partner who had pasted no URL at all that their URL still carried a placeholder, `CONFIRMED`, as a numbered fix. `build_pair` already guarded the same way at line 839; the rule did not. Latent for name and summary identification, common the moment slugs resolved |
| `modelname: "MANTRA"` is **accepted** — do not "fix" it | Neither document has a Mantra example (every one is a Morpho; the sole Mantra string is `Mantra MFS100`, in a parenthetical, for a different model than the MFS110 in the ticket). That absence reads as *"their value must be wrong"* and it is not: a successful activation went through with bare `MANTRA`. There is no lookup API for device models either, unlike `shop_type` and `state_id`. Missing documentation is not evidence of a wrong value |
| An **informational** status code is state, not a fault | `1295 "This service already exist for the user code"` was reported as `expected='0'`, so the reply told a partner their already-working activation had failed. `informational: true` in `production_status_codes.json`; the drafter states it after the greeting and before any correction. `partner_note` is what the partner reads — `meaning` carries operator detail ("read data.service_status_desc") that went into a draft once |
| The corrected cURL is **multipart** where the docs say so | `--form 'form-data={…};type=application/json'` plus one `--form name=@file` per documented `file` param, and **no** `Content-Type` header — curl owns the boundary, and the docs say not to hardcode it. The part name `form-data` is `BUSINESS_RULE`: only `API_Integration_Guide.txt` names it, the bundle says merely "one JSON object in a single form-data part" |
| A finding may carry a **prerequisite command** | "Call the Get States API" left the partner to work out the host, path and three headers — most of the ticket. `Issue.prerequisite_command` is rendered under the finding, deduplicated (both `state_id` fields come from one call), guarded against LLM rewrite, and never carries a real credential |
| A generic code asks for the **raw** response body | `cause_in_response: true` on 461. The partner's client mapped responses into a fixed schema, dropped `invalid_params` and rewrote `response_type_id` from `status` — every documented failure in the Guide has `-1`, every response they pasted had `response_type_id == status`. We asked for "the full response" and they believed they had sent it. It fires **even beside confirmed findings**: gating on "no other finding" suppressed it on the very ticket it was written for |
| `config/field_expectations.json` is **derived, then reviewed** | 377 params, every one with a worked example, and the engine read none of them. `scripts/derive_field_expectations.py` proposes; an entry fires only at `reviewed: true`. Not caution — the first derivation proposed 266 and four of the first ten were wrong: `client_ref_id` as digits (its example is digits by coincidence; real ones are `ACT1788…`), `client_ref_id` as exactly 20 ("max 20" is `PAYLOAD.CONSTRAINT`'s), the eKYC `aadhar` as 12 digits (base64 RSA ciphertext), and an exact length of **zero** for `business_name` from the `0` inside "max 100 characters" — the third mid-run anchoring bug in this codebase. Also kept out: `bank_code` (example `HDFC`), `user_code` (CSPCode is textual), `fssai` ("typically 14 digits"). `/health` prints the reviewed count, because an unreviewed table silently disables the whole feature |
| `RESPONSE.DATA_SHAPE` reads the documented example, and never what it omits | E5. A `status: 0` success whose content is wrong or empty had no rule, so every rule that could speak judged the *request* — and on this shape the request is correct. The drafter fell through to what it always has to say: a partner asking why `entries` came back empty was told to use GET, add a `Content-Type` and send their Developer Key, on a call that had returned `status: 0`, and `entries` was never mentioned. What bounds the rule is what the bundle is — **one worked example per endpoint, not a schema** — so a key's presence is evidence and its absence is not. Four arms, each a fact about the response: a 204 where a payload is documented, a `data` pasted empty, a documented list that came back with no rows, and an object sharing **no** field with the documented one (`LIKELY`, never `CONFIRMED`, for the reason `PAYLOAD.UNDOCUMENTED_FIELD` never is). It never reports a documented field *missing*, which is the finding this shape most invites. `DocumentedData.populated` keeps it silent on `activate-user-service`, which documents `"data": {}` — comparing against the documentation rather than assuming emptiness is wrong is the whole point |
| The E3 gate did not become dead code, it became narrow | `RESPONSE.DATA_SHAPE` closed E3's second half. `get-all-services` documents `data.service_list`, so a 204 there is now *explained* and the ticket drafts naming the 204; `activate-user-service` documents an empty payload, so a 204 there is explained by nothing and `refused_unexplained_response` still owns it. Both cases are pinned. **On production a 204 is now `refused_our_end` before either is reached** (2026-09-24): Vehicle RC, e-Challan, DL and PAN Fetch all answered 204 for accounts not set up for them, and the replies about their requests were wrong. The staging behaviour above is unchanged |
| `PROFILE_DERIVED_VERDICT` is **not** `ENVIRONMENT_INDEPENDENT` inverted | E6's first cut inverted it, on the reasonable-sounding ground that one list beats two, and broke golden `prod_023`. The two lists answer different questions: one is *may this finding appear in a reply we cannot pin to an environment?* (so it excludes anything that **states** a profile constant), the other is *was this verdict decided by one?* `URL.MALFORMED` is where they part — it fires because the string will not parse, true in both environments, and merely quotes `base_url()` in its advice, so inverting recorded "we could not confirm this URL is malformed" about a string that cannot be a URL anywhere |
| A pasted block belongs to the **command it sits under** | D2. Blanking the command spans stopped the looser scanners re-reading the commands and did nothing about everything *between* them — and a bulk audit is written as heading, request, response, repeated. One real attachment carried 15 bare JSON blocks naming no URL, so every one merged into whichever call won `primary_key`: that is why a reply reported an EMD-balance error (`status 97`, `invalid_params: initiator_id`) against the Activate-Service endpoint. `_extract` now runs the loose scanners once per section with everything outside blanked, so offsets and line structure are untouched |
| A section starts at its command's **caption**, not at the command | Cutting at the command puts every heading in the *previous* call's section — and the endpoint a heading names is what resolves a call whose URL does not. First run of the split produced a balance call headed "Get All Services" with a corrected cURL for a path the partner had never called. `_caption_start` walks back the same two lines `_call_outcome` reads, so "which command does this line describe?" has one answer. `_from_docs_page` is sectioned for the same reason |
| Findings true of **every** call are stated once | A bulk audit pastes the same credential headers under each call, so the first working multi-call reply repeated an identical seven-item correction list under all three sections — 180 lines to say five things. `_shared_issues` hoists what fires identically everywhere; the per-call diagnoses keep every finding, only the *rendering* is deduplicated. Requires **every** section, not most: a correction stated once at the top has to be true of every call underneath it. And `_asks` reads the **unfiltered** diagnosis, or each section asks again for the values the block above it just supplied |
| There is no LLM rewrite on the multi-call path | `guard.check` compares a candidate against one `DiagnosisResult`. Across several it cannot tell a fact *moved between sections* from one left alone, which is the single thing it exists to catch. A template reply that is correct beats a rewritten one nothing can check |
| The bulk-audit thread keeps the **fused** `diagnosis_id` | It is a fingerprint of the *thread's* evidence, so idempotency stays stable whichever path renders the reply and a thread does not re-draft merely because the floor moved. The per-call results are never merged — no `aggregate()`, no second `_dedupe`, whose `(rule_id, field)` key would have collapsed one rule firing on two different calls |
| An OCR read that found nothing is a **failure**, not an empty success | The prompt said "if the image contains no text, reply with an empty string" and the model complied *literally* — with the two quote characters, as text. `'""'.strip()` is truthy, so `has_text` passed, `cache.put` wrote it and the blank became a permanent hit; `app/pipeline/orchestrator.py` branched only on `read.ok`, set `text=""` and recorded no degradation. Three of 39 images were in that state while all 2,256 `attachment.ocr` events said `ok: true`. The provider now asks for `NO_TEXT_FOUND` and maps it to `failed_reason`; `looks_textless` (`app/evidence/text.py`) is shared by `OcrResult.has_text` and `ExtractionResult.has_text`, so both halves of the attachment path answer "is there anything here?" the same way. **`has_text` was defined and referenced only in tests** — never called from `app/` — which is how the whole thing stayed invisible |
| The OCR cache payload carries `"v"`, and an entry without it is a **miss** | The key is `sha256` of the image bytes alone (`app/attachments/hashing.py`) with no prompt or model component, so a prompt fix is otherwise inert on every image already transcribed. `CACHE_VERSION` is what makes the three poisoned files self-invalidate with no manual eviction — and what re-baselines after any future prompt change. **The cost is real and one-off:** a bump invalidates *all* 41 entries, so the next live runs re-transcribe from scratch against `OcrBudget(12)` and an 8000 TPM quota. Bump it only for a change that makes an existing transcription untrustworthy |
| A misread API path segment is repaired, and the **version never is** | `ekoicici` was read as `ekoicilc`, `ekoicil`, `ekolicic`, `ekoicid` — 6 wrong of 17 sightings. That cost two things at once: `UrlApiVersionRule` compares the prefix literally so it fired **against the partner** for a URL they wrote correctly, while `context._endpoint_path` stripped the same mangled prefix without complaint and resolved the endpoint — and that disagreement between two layers reading one string *is* the detection signal. The corrected cURL reprinted the prefix on top of it, so the command 404'd. `v1`/`v3` is edit distance 1 and both are live in production, so snapping the version would destroy the exact advisory `UrlApiVersionRule` exists to give |
| `app/evidence/repair.py` holds **no vocabulary of its own** | `known_prefixes` defaults to `()`, which means no repair. The orchestrator and `diagnose_file.py` derive the pair from the settings the profiles already carry, so there is no second hardcoded copy of the prefixes — which `scope.PRODUCTION_PATH_MARKERS` already is, and which this codebase has been bitten by. It also means every existing caller, the golden suite included, is unaffected. Bounded Levenshtein, **not `difflib`**: `SequenceMatcher.ratio()` is not a metric and has drifted across CPython releases, which is not something to pin a golden suite to |
| A near-tie **always** abstains, and that is how "never break a tie toward production" is enforced | Structurally, not by remembering: the module is never told which prefix is the production one, so it cannot prefer it. Breaking a tie that way would flip `classify_environment` and hand a staging partner production's expected credentials. On the real vocabulary the branch is unreachable — `ekoapi` and `ekoicici` are 4 apart with thresholds of 1 and 2 — so it is tested against a synthetic pair, where it can actually fire |
| Ambiguity is computed on the **canonical projection**, and only where OCR is involved | A partner who typed *and* screenshotted one wrong URL agreed with themselves; repairing only the OCR copy makes them disagree where they had not, which fires `_is_ambiguous`, caps the genuine fault to LIKELY through R-04 and emits a spurious ask. Both sides are snapped for the *comparison*, only the OCR copy for what flows on. **Scoped to OCR-involved groups deliberately:** a one-glyph difference between two values a partner *typed* is a real typo made twice, and R-04's cap on it is correct. It also removed a pre-existing cap — a correct typed URL beside a misread one is no longer "two values" |
| `Evidence.ocr_only` does **not** overload `ambiguous` | That flag's consumer copy says "two values", and the two need near-opposite conditions: `ambiguous` needs a *competing* candidate, `ocr_only` needs the absence of any. It is a property of the candidate **group**, not of the winner — a winning OCR value with a typed one behind it is corroborated, and fusion preferred it only because it was later |
| A credential abstains on OCR **and** shape-fail, never on either alone | On provenance alone this would abstain on every screenshot ticket, which is most of the mailbox; on shape alone it would excuse a partner who really did paste a truncated key as text. Shapes are declared on `CredentialSpec` for `developer_key`, `secret_key` and `secret_key_timestamp` **only** — `user_code` is textual (`C7728001` is real) and `initiator_id` is a mobile number, so a shape test on either would abstain on correct values. `well_formed` is three-valued for that reason: "no shape declared" must not read as "malformed". Declared on the spec rather than importing `partner._DEVELOPER_KEY_SHAPE`, which is a non-`\b` **search** pattern never written for `.fullmatch()` |
| An OCR abstention is **not** routed through `_masked` | Its copy says "was masked in your email", which is false about a misread and tells a partner they redacted something they did not. `_ocr_unverifiable` uses `_unconfigured`'s shape (MISSING_CREDENTIAL / UNCONFIRMED / UNCONFIRMED) with honest copy: read from a screenshot, not well-formed, please paste it as text. A misread key can never be *repaired* — production holds `sha256[:16]` fingerprints and 9-character edges, so the real key never enters this process, and abstention is the only move available |
| `PARTNER.FOREIGN_CREDENTIAL` abstains on an **OCR-only** pair | It refuses the whole draft (`refused_foreign_credential`), so firing on a misread throws away every provable fault on the ticket to report a second partner who was never there — and a shape gate cannot save it, because `1`↔`7` and `0`↔`8` misreads stay 32-hex. Where a *typed* copy exists the flag is off and the rule fires exactly as before |
| `NormalizedRequest.repairs` is a sibling of `set_aside_calls`, not a reuse | Its consumers mean "evidence about a **different** call"; this means "evidence about *this* call we did not take at face value". Merged into `degradations` in `aggregation.py`, operator-facing only, and **abstentions are recorded there too** — the norm is that a repair is never silent, which includes the decision not to make one |
| `tests/ocr_truth/` measures **decision** accuracy, and the CER is printed not gated | 100% transcription is unreachable — two screenshots of one request gave signing secrets five characters apart, so at most one can be right and nothing in the image says which. Each case holds a hand-typed `truth` and the OCR `read`; the property is that both produce the same findings, permitting only a declared credential abstention. `scripts/ocr_truth.py` writes the `read` half and leaves `truth` **empty for a person to type**, because a ground truth generated from the read it checks is not a ground truth |
| Two OCR limits are declared as cases and asserted to **still** fire | A `known_limits` entry is not an ignore-list: `test_each_declared_limit_is_still_a_limit` fails the day one is fixed and says to delete the declaration. (1) A **base64-shaped** misread of a `secret-key` is still reported as a mismatch at CONFIRMED — `I`/`l`, `O`/`0`, `S`/`5` are all legal base64 characters, so it never reaches the malformed branch, shape cannot separate it from a genuinely wrong signature, and provenance alone must not (that would abstain on every screenshot ticket whose signature really is wrong). Bounded: a misread signature *is* a mismatch on the wire, so "regenerate it" is not bad advice, unlike the Developer Key where the accusation sends a partner to re-check a correct value. (2) A **misread PAN** is undetectable: no PAN validator exists anywhere here and one built from shape would pass both spellings. A PAN comes from no closed set we hold, so there is nothing to snap it to |
| The golden suite was **blind** to all of this, which is why two cases build through `normalize_messages` | `tests/golden/test_golden.py` builds contexts from `case.request` and never through `normalize`, and `tests/conftest.py` stamps `EvidenceSource.EMAIL_BODY` on every fixture ref — so anything keyed on provenance was unreachable from a fixture. The action item was the inverse of the usual one: churn was ~nil *because coverage was ~nil*. `prod_030` (a repaired prefix, asserting **zero** issues) and `prod_031` (an abstained Developer Key) are built from a synthetic thread carrying an `ATTACHMENT_OCR` attachment |
| **Naming trap:** nothing under `app/diagnosis/` may contain the text `resolve(` | `test_diagnosis_cannot_reach_a_credential_store` does a raw *text* search for it. Do not name a helper `resolve_prefix(`, `_resolve(` or similar |
| The request line admits **one** trailing word, because Postman puts a button there | `_HTTP_REQUEST_LINE` anchored the target to end-of-line, and Postman renders its URL bar as `POST  <url>  Send` — so the **method was unreadable on every Postman screenshot**, and `METHOD.MATCH` told partners "the HTTP method used was not visible in what was shared" about a picture showing `POST` in the largest text on it. Exactly one short word is the bound, and it is the whole safety argument: `Send`/`Save`/`Cookies` are admitted while a sentence continuing past the URL (`POST <url> and it failed badly`) still matches nothing, so a documentation link inside prose cannot become a request line |
| The headers **grid** is read in three shapes, not one | `_HEADER_ROW` wanted `name<space>value` on one line, and 2 of the 10 real screenshots showing a `KEY VALUE` grid yielded no header at all. Each shape breaks a different part of that rule: Postman's row **checkbox** is transcribed as `[x]` so the line no longer starts with a letter; a narrow column loses the **gap** entirely (`developer_keybecb1c…`); and a 44-character signature **wraps** onto the next line. All three produced *zero* credentials from a grid perfectly legible to a person — and the reply then asked for three headers the screenshot was showing |
| A line's readings are a **list**, tried until one works — never `A.match() or B.match()` | The bug in the first cut of the grid fix, and it is the reason `_header_row_readings` returns a list. The no-gap pattern **backtracked into a shorter known name**: `secret-key-timestamp` matched as `secret-key` with the value `-timestamp`, which failed `_HEADER_VALUE` *and* consumed the line, so the wrapped-value reading behind it never ran and the row produced nothing. A bad reading must not be able to hide a good one. The value class `[^\s_-]` is what stops that backtrack at the source: a credential is hex or base64 and never opens with a hyphen or underscore |
| A wrapped value is read from the **next** line only, never further | One line of lookahead. A value two lines down belongs to a different row, and reaching for it would attribute one field's value to another — the failure `_from_value_lines` already records for a console screenshot. And the next line must be a **single token**: two tokens is the following row, or prose about this one |
| Quoted replies are excluded from evidence | Else we read our own answer back and report "all correct" |
| Tests must never touch the live mailbox | `sandbox_env` fixture + a structural guard |
| OCR only on images ≥ 320×160 | Otherwise every signature logo goes to Groq |
| Production base URL is `https://api.eko.in:25002/ekoicici/v3` | From `docs/API_Integration_Guide.txt`. The bundle omits the port, so 25002 is `BUSINESS_RULE` |
| **v1 and v2 are still live in production** | The corpus has real traffic on them. `WRONG_API_VERSION` is `LIKELY` advice there, `CONFIRMED` on staging. Do not "fix" that asymmetry |
| `user_code` is **not** a production credential | The Guide: it comes back from Onboard User, per network. `NOT_APPLICABLE`, never compared |
| `developer_key` lives in **3scale**, not MySQL | Verified by `sha256[:16]` fingerprint against `server_creds_share`'s ledger. We never hold the key |
| The Developer Key's **edges** come from 3scale, via a subprocess | `app/partners/developer_keys.py` shells out to `server_creds_share/bin/developer_key_edges.py`, which prints `443a5…8622` and nothing else. Read-only there, and the key never enters this process. Reimplementing the Page Objects here would be a second set of selectors to fix every time the portal moves |
| It is a **cache** with a fetcher behind it | A harvest is a browser login against a shared production admin account — tens of seconds. `MAX_DEVELOPER_KEY_LOOKUPS_PER_RUN` is 2, one failure stops the rest of the run, and the tool exits 3 rather than opening a session beside the provisioning cron. Every giving-up path yields `""`, never a verdict |
| The lookup order is cheap-first | held key → partner file → provisioning ledger → 3scale. The expensive one is asked last and only when nothing else answered |
| A fingerprint cannot judge a **redacted** key | There is no whole value to hash. That is why the ledger also stores `user_key_edges` (`443a5…8622`), written at harvest — the only thing that can answer `443a5**************8622`. Needs `server_creds_share` at schema version 3; an older ledger degrades to "could not check it" |
| The **Authenticator Key** comes from MySQL, not from any file here | `ekocsp(CSPCode)` → `service_provider` → `serviceproviderauthenticator.password` (tinyblob) → base64-decode → UUID. `app/partners/mysql.py`. It is what makes a `secret-key` verdict possible at all, because the signature is derived rather than stored |
| `ekocsp.CellNumber` is **not unique** | Unlike `service_provider` (38,826/38,826). One person may hold several CSP accounts on one mobile, so an `initiator_id` lookup returns every match and the resolver refuses. CSP code is the safe key |
| An unreachable database is **not** "partner not found" | `LOOKUP_UNAVAILABLE`, its own outcome and its own sentence. Telling a partner their Eko code is unknown because an SSH tunnel timed out is a false accusation |
| The SQL is **copied** from `server_creds_share`, not imported | Importing it would make this project undeployable without that one on the path, and let a change there break a live drafting service. The cost is that a schema change is applied twice |
| No shell transport, deliberately | The sibling project has one for bastions that forbid TCP forwarding. It cannot use bind parameters, and this service builds queries from text partners wrote in email. Degrading to "cannot verify" is the safe answer |
| `paramiko`/`PyMySQL` are the `partner-db` **extra** | `dependencies` stays empty so the deterministic core installs and runs on the stdlib alone. Both are imported inside the function |
| Fingerprints only for the 32-hex Developer Key | Unsalted, so brute-forceable for a 10-digit `initiator_id`. Never fingerprint one |
| `expected_credential("auth_key")` returns nothing in production | Deliberate. Generic consumers walk that catalogue; the Authenticator Key must be unreachable by that route. Use `profile.access_key` |
| The corrected production cURL carries a *generation instruction*, not a signature | We can compute one; emailing it is a disclosure and stale on arrival |
| `paramiko`/`PyMySQL` are the `partner-db` **extra**, not dependencies | Imported inside the function. `dependencies = []` stays true so the whole offline suite runs on the stdlib |
| `ekocsp.CellNumber` is **not** unique | Unlike `service_provider`. Several rows for one mobile is ordinary — that is what `MULTIPLE_PARTNERS_MATCHED` is for |
| A DB outage is `LookupUnavailable`, and gets its **own** reply | It asks the partner for nothing. Reusing "your Eko code does not match a record" sends them to re-read their onboarding mail over *our* tunnel timeout |
| The shell transport is deliberately **not** copied from `server_creds_share` | No bind parameters. Fine for a human-triggered provisioning run, wrong for a service parsing support mail every 15 min |
| 3scale is a cache with a fetcher behind it, not the reverse | A harvest is a headless Chromium login against a shared prod admin account; per-ticket would outlive the cron interval |
| The eKYC `wadh` is a fixed published constant | `E0jzJ/P8UopUHAieZn8CKqS4WPMi5ZSYXgfnlfkWjrc=`, from the Guide. Exact-match rule, and the value **is** the answer — state it in full |
| Timestamp freshness is anchored to the **email**, not the clock | Against our clock every production ticket reads as stale |
| The signature is checked even against a stale timestamp | Two independent, separately-actionable facts |
| `_uses_staging_credentials` returns early unless the profile is staging | Handed a production profile it matched the partner's own values and read every valid production request as a misdirected staging one |
| Retired paths are aliased, and an alias is consulted **last** | `config/path_aliases.json`. The bundle has no previous-path, alias or deprecation concept — zero hits for `deprecat`, `alias`, `legacy`, `old_path` — so the Guide's 27 `previous_path` entries had nowhere to go when it was deleted. Eleven are reviewed, two ship deliberately inert (`fetch-passport` and `pan-comprehensive` are guesses), fourteen Guide paths have no counterpart at all and are recorded as absent. An alias makes a contract available for diagnosis; it asserts **nothing** about whether the old path still routes, so no rule tells a partner their path is wrong on the strength of it |
| The **Guide layer is gone** — do not re-add it | `guide.py`, `guide_parse.py`, `config/guide_endpoints.json`, `scripts/snapshot_guide.py`, `RuleAuthority.GUIDE`, `EndpointSpec.source`, `enumerates_parameters` and `ServiceAvailabilityRule` were removed on 2026-09-21 when the MCP bundle became the single source of truth. The facts that layer carried are in `config/business_rules.json` with their provenance, and the paths it knew are in `config/path_aliases.json`. Regenerating the goldens over that removal changed **four lines in four files**, every one `authority: GUIDE → BUSINESS_RULE` — no verdict moved |
| A path-less ISSUES bullet continues the one above it **only** if it says `BUG:` | The two that matter read "BUG: ...". The bullets between them ("New Guide: How to Scan Fingerprint?") belong to nobody, and attaching them to the last path seen is a guess. The `✅` mark is carried through as `marked_done` and **acted on by nothing** — what it means is written down nowhere, and deciding on the strength of a tick mark whether an endpoint is broken is what the review gate exists to catch |
| **R-23 was not added**, and the pinning test is why | The plan called for `RESPONSE.AMOUNT_MISMATCH` on BBPS 208. `RESPONSE.TRANSACTION_STATUS` already reports 208 with `bbps-pay-bill`'s own documented meaning — *"Amount does not match the bill. Re-fetch the bill and retry with a fresh client_ref_id"* — so a second rule would put one symptom under two owners, and `_dedupe` keys on `(rule_id, field)` so it would not have collapsed them. `test_rules_sequence.py::test_bbps_208_is_answered_without_a_rule_of_its_own` fails if that answer stops arriving, which is the only thing that would make R-23 worth adding |
| `SEQUENCE.PREREQUISITE_NOT_MET` states the **step**, never the code | 31 documented `next` slugs, loaded and read by nothing. It requires a pasted response (F4 is not detectable from a request alone), never fires on the endpoint's documented success (`dmt-get-sender`'s `309 "Sender found"` carries a `next` too and is the happy path), and carries no `provided_value` — the code and its meaning belong to the response rule. Its numbered heading is **"Required Previous Step"**: the field name is `sequence`, and it rendered as `1. sequence`, which is our vocabulary in a partner's reply |
| `PAYLOAD.AADHAAR_ENCRYPTION` reads the **endpoint's own description** | Conflict C6. `aadhar` is a plain twelve-digit number on `activate-aeps-fingpay` and the DMT/PPI OTP calls and RSA ciphertext on the six AePS eKYC and transaction calls. The plan wanted a reviewed list of slugs; the bundle already says it per endpoint, which is what makes *never fire on activate* true by construction. Masked ⇒ `UNCONFIRMED`, never a fault (the order `secret-key` already learned). Base64-shaped ⇒ nothing: "that does not look encrypted to me" about a ciphertext blob is the invented finding this file refuses to produce |
| The corrected cURL **replaced** the plaintext Aadhaar, and that was found by reading the body | The rule was green, the golden file was written, and the corrected command reprinted the twelve digits it had just called wrong — which is both the unrunnable-command fault *and* a customer's national identity number travelling into a reply, a draft store and an LLM prompt. `ENCRYPT_HERE`. The sibling project found 175 Aadhaar numbers in its corpus because nothing had ever looked |
| `PAYLOAD.CONDITIONAL_FIELD` reads the condition out of the documentation | `district_discome` is `required: false` **and** *"Required for **operator 190 (UPPCL) only**"*. Both are true, so `PAYLOAD.REQUIRED_QUERY_PARAM` correctly says nothing and a UPPCL bill fetch missing the one field UPPCL needs got a diagnosis listing everything that was already right. The operator number comes from the description and the resolving endpoint is joined **structurally** — the documented path carrying that number whose last segment is the field name hyphenated. Matching the prose ("resolve it via the District Discome endpoint") against the spec name ("Get District Discome (UPPCL)") is a guess wearing the clothes of a lookup |
| The corrected command carries the conditional field it asked for | The reply said to send `district_discome` and the command underneath it did not. Same family as the GET-parameters-in-`--data` fault: a corrected command missing the one field the finding is about is the unrunnable-corrected-command failure in its purest form |
| `PARTNER.FOREIGN_CREDENTIAL` needs **two** keys, not a wrong one | A single Developer Key that does not match is `AUTH.DEVELOPER_KEY`'s finding and always was — a partner who mistypes their own key has one problem and it is not this one. The first cut lacked that clause and duplicated the credential rule on every wrong-key ticket in the golden suite: one symptom, two owners, for the third time. The second value comes from the evidence index's `ambiguous` flag, because fusion keeps one winner per field and the loser is deliberately not carried — so it cannot reach a reply. Refuses the draft (`refused_foreign_credential`): confirming or quoting a foreign key is a disclosure that cannot be taken back |
| **R-04 lives in `aggregation.py`, not in a rule** | A rule cannot change another rule's verdict, and the guarantee needed is that *no* finding about a field with two values in the thread reaches `CONFIRMED`. Several rules already downgrade themselves on `is_ambiguous`; the cap makes it universal, so a rule written tomorrow cannot miss it. Scoped to fields a finding is actually about — a question nobody can act on is how an ask stops being read — and it names the field and **no value**, because quoting either would print a credential *and* assert which of the two we believe, which is the thing we could not establish |
| The fact guard had **five** gaps, and each one accepted a wrong rewrite | An empty rewrite returned before the containment check, so the violation list a reviewer reads was short by one. The numbered items were compared by **count**, so reordering passed — and the order is the diagnosis's own priority order. The URL check ran one direction, so a *deleted* documentation link or corrected endpoint was clean. `explanation`/`solution` were not compared at all, so "operator 190" could become operator 90. And `FORBIDDEN` was a lowercase substring list, so `base64 (` and `SHA-256` passed. The terms are patterns now — tolerant of separators *between* their parts and deliberately **not** enough to match `Base64-encoded`, which is how the documentation describes the AePS `aadhar` field and has to stay sayable |
| Prose facts are compared **fact by fact, never verbatim** | Rewording is the model's job and forbidding it would reject every rewrite. What may not change is a number or an identifier that actually reached the baseline draft. `_NOT_A_FACT` keeps `base64`, `utf-8` and `sha256` out of that set — they are descriptions, not values |
| The advisory `fallback_url` had **no port** | So the same reply that tells a partner their production URL needs `:25002` handed them one without it. `tests/unit/test_config_consistency.py` runs every committed `fallback_url` through this project's own URL rules for the environment it names, and fails if any of them would be corrected. The Guide's own BBPS Fetch Bill sample omits the port too — an internal Guide inconsistency (C3), not a licence to omit it in a reply |
| Our own missing configuration is an **operator** fact (I5) | "No expected developer key is configured for production, so it could not be checked" went out on a live production reply, under a heading asking the partner to confirm it. It is `CREDENTIAL_NOT_CONFIGURED` now — its own code, not filtered by authority, because `CONFIGURATION` also labels the URL rules. `DiagnosisResult.partner_facing()` drops every `OPERATOR_ONLY` code and is applied **inside** `templates.render`, by both drafter paths and by the composer; the stored result, run log and staff notice keep it. `guard.OPERATOR_PHRASES` rejects a rewrite that rebuilds the sentence — its own list, because `FORBIDDEN` is the signing formula and its test plugs each label into a sentence |
| An RD capture cannot prove the `wadh` is missing (I1) | `wadh` is an **input** to the capture — set in `<PidOptions>`/`<Opts>`, or on a hand-built `<Pid>` — and the RD service's output (`<PidData>` with `Resp`, `DeviceInfo`, `Skey`, `Hmac`, `Data`) does not echo it. Every real capture took the `_absent` arm and was told at CONFIRMED its wadh was missing. Absence is proof only where one of those elements is in the paste; otherwise UNCONFIRMED, value offered not demanded. The suite's only PID shape was synthetic and carried `wadh` inline |
| Undocumented fields: owned ones dropped, many collapsed (I2, I3) | A field another finding speaks for is not also "undocumented" — one reply demanded `wadh` as fix #1 and called it undocumented eleven lines later. Past `UNDOCUMENTED_INDIVIDUALLY` (3) the rest collapse into one `undocumented_fields` finding, still `LIKELY`. Both in `aggregation.py`, because both need the whole issue set. The fields stay in the corrected command (I4): a LIKELY statement about our snapshot is not calling them wrong |
| Production `user_code` has an owner (H2) | The AUTH rule returns nothing on `NOT_APPLICABLE` and the payload rules skipped every credential name, each deferring to the other — so nothing reported `user_code` absent on the endpoints requiring it. `auth_rule_owns()` reuses the AUTH rule's own `_status`: the payload rules skip only where it actually speaks, and a non-partner-facing credential stays skipped |
| The corrected command is checked against the **contract** (H3) | The builder wrote a field only because a rule fired, so 12/12 measured production commands omitted a documented required field. `_complete_from_contract` adds a placeholder for every required header and parameter still absent — add-only, no `content-type` on multipart, no path/file params, no `auth-key`, never on an unresolved endpoint. `tests/unit/test_command_contract.py` holds every golden case to it |
| A response-only mail does not list **what nobody pasted** | Pasting only the API's response produced eight numbered items — six credentials, the method and the body "not present in the request you shared" — with the partner's actual answer as item 1, and four of them said "please share the secret key you are sending". On `context.no_request_was_shared` the credential, signature and method rules now stand down, as the body and query rules already did; the ask for the request covers them. And `_missing` on a **sensitive** credential says the request must carry it, never asks for its value |
| Loose evidence follows the call stated **before** it, across messages | The extractor's sectioning attributes a pasted block to the command above it within one piece of text only. A long thread that discussed an eKYC call and weeks later an activation answered the activation with the eKYC call's response (`97`, "Invalid Aadhaar encryption") and a command carrying its `bank_code`/`otp_ref_id`: a response or a JSON body names no URL, so it merged into whichever call won. `normalizer._carried_with` sends a unit that asserts no call wherever the nearest earlier stated call goes. Acts only when some call was set aside; a unit before every call (typed credentials, an opening paragraph) still merges |
| An object sent as **separate fields** is not missing | A PHP wrapper sent `office_address` as `office_address_line`, `office_address_city`, … and the reply called both address objects missing — on a call that had got past validation to a bank-name error. `payload._flattened_parts` recognises the documented example's own keys under `<name>_<key>` or `<name>.<key>` (at least half of them), and the rule then reports `WRONG_FIELD_SHAPE` at `LIKELY`: the docs describe one nested object, and whether the flat form is accepted we cannot confirm. The parts are owned, so I3's undocumented list skips them, and the H3 completion pass does not add a placeholder for the object |
| A colleague's **relay** is the partner's question, answered reply-all (owner, 2026-10-07) | Every Eko sender was "us", so a ticket that reached us only through a colleague — Priya writing in with Trivex on Cc, or forwarding Payvio's mail — had "no partner message" and was skipped every run with nothing saying a partner waited. `app/pipeline/relay.mark_relays` (called first in `process`) flips such a message to inbound with `Message.relayed`: an Eko sender that is **not** the support mailbox, not a draft, not a `[reply3]` notice, that either forwards a mail signed outside Eko or opens the partner's side of the thread with an outside address on To/Cc. A colleague answering *after* the partner wrote is still an answer. The recipient then allows the colleague in `To` only for a relay; the Cc is filtered as always (outside addresses only), so the partner is copied when they were on it. **And when the forward did not include the partner** (owner, same day), `Message.relayed_for` — the forwarded block's own `From:` address, read in `relay.py` — is added to the Cc through the same filters, one address at most; a relay that is not a forward adds nobody from the body. No support address known ⇒ nothing is marked. `recipient.py` still reads no body: the body only decides *whether* a message is a relay, in `relay.py` |
| A subject naming an account topic does **not** swallow an API failure (2026-10-13) | zway Point `1a134ae9743f75e2`: *"UAT BBPS Fetch Bill failing (1468) – Request for Production Credentials"*. The subject matched `OpsTopic.CREDENTIALS`, so every run returned `skipped_ops_request`, staff heard only "keys", and the 1468 half was never read. `ops_topic.classify` now marks a subject topic `also_api_failure` when the partner's words report an API call failing (`ask_relevance`, the body route's own test). The orchestrator sends that thread down the normal path and keeps the topic in `_ops_also`, and `escalate` raises a separate `OPS_REQUEST` notice for it (its own claim key), so neither half is lost. On the real thread the composer then answers `our_end` (Eko's own console test values fail too), so no reply and no ask go out; staff are told both halves |
| Every reply links the **exact page** for each finding (owner, 2026-10-07) | The endpoint's own page was the only link, even when the problem lived elsewhere. `aggregation._attach_docs` gives each finding the page that explains it — a credential or signature finding the authentication page, a call-this-first finding that API's own page (resolved from the command's path), a response code the endpoint does not document the error-code page — and `templates._related_docs` lists them once each under "Also relevant to the points above". The composer's reply now links its endpoint page and the authentication page too. `Issue.docs_url`/`docs_title` are not in `to_json_obj`: derived from the registry, not a verdict, so no golden moved |
| "Check our logs" is **kept**, without a credential (owner, 2026-10-08) | Every staff notice says whether our server logs are worth reading and what to search them by (`escalation_facts._log_decision`), and that answer died with the notice body. `escalation_facts.LogLookup` carries it out on `Notice.log_lookup`; `orchestrator._remember_log_check` writes `log_check` (one row per thread × partner message) on **every** run that composes a notice, armed or not, guarded so it can never cost the notice. It keeps the call time, `client_ref_id` and API path, and only the **names** of `initiator_id`/`user_code`/`developer_key` the partner sent — the values stay in the notice, which still prints them in full and is byte-identical to before. `/api/v1/log-checks` serves the latest row per thread; `open` also drops a thread we have SENT a reply on since. "Logs checked" (`POST`, signed-in user, redacted note) is **not** the dismiss flag `/threads/waiting` forbids: it touches no decision, so the partner stays on the waiting queue. `/stats.log_checks_open` **overlaps** `needs_a_human_threads` and is never added to it. `--inbox` runs never escalate, so they record nothing either |
| Replies are **reviewed** right or wrong (owner, 2026-10-07) | Nobody had ever recorded whether a sent reply was correct. `reply_review` holds one verdict per sent message (latest wins), written only by `POST /api/v1/threads/{id}/reviews`, which refuses a message `send_attempt` does not record as SENT on that thread and can do nothing else — no send, no arming, no decision change. The reviewer is the signed-in user. `/stats.reviews` serves `right`/`wrong`/`unreviewed`; `ThreadDetail.reviews` the verdicts |
| The docs bundle is **0.1.33** (`cffd6236`, 2026-10-06), and the diff was read | Owner decision, so the bot and the composer's MCP read the **same** version. `0.1.24 → 0.1.33`: **all 26 PPI endpoints removed** (DigiKhata + Levin) — PPI tickets now land as `withheld_endpoint_unplaced` and go to staff, by owner choice; `aeps-fingpay-cash-withdrawal-otp` added (policy entry `billing: UNKNOWN`, never called); `client_ref_id` documented as 10–20 characters on most endpoints; `bulk-bank-account-verification` and `aeps-fingpay-cash-withdrawal` each changed one parameter; a `security` topic and 31 FAQs arrived. The six reviewed PPI GETs left `execution_policy.json` with their endpoints, so 22 reviewed FREE GETs remain, not 28 |
| The docs bundle was **0.1.24** before that, and the diff was read | `0.1.22 → 0.1.24` changed two endpoints and nothing else: `vehicle-rc`'s example values, and `voter-id` losing its **optional** `name` parameter. No endpoint added or removed, no requiredness changed, no error code changed. The one behavioural consequence is that `PAYLOAD.UNDOCUMENTED_FIELD` now questions `name` on a voter-id call — at `LIKELY`, which is exactly what that rule's confidence is for. `docs_version` moved `e6084a34+f130e06f → 4b18a8ba+f130e06f`, which re-diagnoses every thread in the idempotency store once |

## Working style here

- Assert every string replacement when patching — two silent no-op `.replace()` calls each
  shipped a bug (a half-applied withholding rule; a missing `environment_confirmed`).
- Prefer a test that reproduces the real failure over one that describes the fix.
- **Read a dry run before arming anything.** `SEND_REPLIES=0` plus a real run over the live
  mailbox produces a full `runs.log` of send decisions with nothing delivered, and
  `decision SEND_ALLOWED` names the mails that would have gone. That is the only review step
  left in the system.
- `--health` reports two things the old draft-only build had no need for: whether sending is
  armed, and the **send backlog** — ambiguous results, rows a crash left `IN_PROGRESS`, and
  every send the provider refused, marked "FAILED (retry pending)" until the next run's one
  retry (since 2026-09-24; before that a first refusal retired the thread silently). Asks and
  documentation answers that are ambiguous, stuck or failed are listed too, by `kind`. That
  check is the only one here that can fail, and it is the cost of claiming a send before making
  it: each row is one partner not being answered.
- `data/` and `.secrets/` are gitignored; `.env.example` is committed and holds no values.
  `data/partners.json` lives there too — it is the only file in this project that holds a real
  production Authenticator Key.
- There is deliberately **no** `PRODUCTION_DEVELOPER_KEY` or `PRODUCTION_AUTH_KEY` in `.env`.
  A single global pair would be compared against every partner and be wrong for all but one.
  (`server_issue_reply2`'s `.env` has them; that is the model this project rejects.)
