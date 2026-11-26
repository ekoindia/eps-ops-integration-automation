# IMPLEMENTATION PLAN

> **HISTORICAL — read with care.** This document records work as it was planned and
> done at the time. It describes the **Integration Guide layer**, which was deleted on
> 2026-09-21 when `@ekoindia/eps-context-mcp` became the single source of truth:
> `config/guide_endpoints.json`, `scripts/snapshot_guide.py`, `guide_parse.py` and
> `RuleAuthority.GUIDE` no longer exist. What replaced them is `config/business_rules.json`
> (the facts, with provenance) and `config/path_aliases.json` (the retired paths).
> `server_issue_reply3/CLAUDE.md` is the current authority.

**Revision 2** (2026-08-31) — restructured around a **100% deterministic rule engine**.
Companion to `ARCHITECTURE.md`.

Phases are ordered so each is independently testable and leaves the tree green. **One phase at
a time**: implement → run tests → review `git diff` → fix → document → next.

## Global acceptance criteria — enforced by tests in every phase

1. **No send path.** A test greps the tree for send/reply/forward calls on any mail client.
2. **No LLM in diagnosis.** An import-graph test asserts `app/diagnosis/` imports nothing from
   `app/llm/`, `app/ocr/`, `app/emailing/`, or any HTTP client.
3. **Offline.** `pytest tests/unit/diagnosis tests/golden` passes with no network, no Gmail, no
   Groq, no LLM, and no credentials beyond `.env`.
4. **Reproducible.** `diagnose(x) == diagnose(x)`, and golden files match byte-for-byte.
5. **No secret in any committed file**, log line, or LLM prompt.
6. ~~**Staging only.**~~ **Superseded 2026-09-01 by Phase 22.** Production is diagnosed by its
   own rule set and profile. What the environment gate still refuses is an *unknown*
   environment, and a request handed to the wrong profile — and no other environment's
   credential or port may appear in that refusal.
7. **No production secret in a reply.** The Authenticator Key is unreachable through the
   credential catalogue, absent from every rendered draft, and a draft found holding one is
   withheld rather than redacted.

## Status (2026-09-09) — all phases implemented

> **Phases 1–21 below are the original staging plan and are kept as written.** Where they
> describe a Gmail *draft* — Phases 11, 18 and 19 — read Phase 33: `create_draft` is gone and
> the pipeline sends. Everything after Phase 21 is recorded further down, in the order it
> shipped: 22 (production), 23 (real credential sources), 24–31 (the Guide layer and the
> multi-call reply), 32 (OCR accuracy), 33 (the send change), 34 (endpoint field values).


| Phase | State |
|---|---|
| 1 Skeleton, configuration, secrets | **done** |
| 2 Documentation snapshot & endpoint registry | **done** — 101 endpoints, pinned `0.1.22`, now `0.1.24` |
| 3 Domain models & enums | **done** |
| 4 Rule engine core | **done** — including the environment gate |
| 5–9 All 20 validation rules | **done** |
| 10 Golden cases & determinism suite | **done** — 15 cases |
| 11 Email provider & thread normalisation | **done** — Gmail (stdlib REST) + filesystem, MIME, inline images |
| 12 Attachment processing | **done** — magic-byte detection, SHA-256, PDF text |
| 13 OCR provider & cache | **done** — Groq vision, content-addressed cache |
| 14 Evidence extraction & normalisation | **done** — cURL, raw HTTP, nested JSON, prose, quoted-chain stripping |
| 15 cURL reconstruction | **done** — original verbatim, corrected runnable |
| 16 Reply format profile | **done** — structure only, no reply content retained |
| 17 LLM abstraction | **done** — Claude Code CLI + null provider |
| 18 Drafting and the fact guard | **done** — template path, LLM path, guard, secret masking |
| 19 Pipeline orchestration | **done** — batch, idempotency, answered/relevance gates, degradation matrix |
| 20 Test hardening | **done** — 370 tests |
| 21 Reliability, security, observability | **done** — JSON logs, health check, README |
| 22 Production diagnosis | **done** — see below |
| 23 The real credential sources | **done** — MySQL over two SSH hops, the 3scale edge |
| 24–31 Guide layer, sequencing, multi-call reply | **done** — `0d1479d` … `047e6ac` |
| 32 OCR accuracy | **done** — repair, abstention, the ground-truth suite |
| 33 Send, not draft | **done** — `b0e5cb5`, 2026-09-09 |
| 34 Endpoint field values | **done** — `00db0b3`, 2026-09-09 |

**Everything runs offline except two commands that need a network by definition:**
`scripts/snapshot_docs.py` (refresh the documentation) and a real Gmail run.

```
python scripts/run_pipeline.py --health              # readiness, no work done
python scripts/run_pipeline.py --inbox samples       # saved emails, no Gmail
python scripts/diagnose_file.py samples/x.txt        # one email, full detail
python scripts/gmail_authorize.py                    # one-time, needs a browser
python scripts/run_pipeline.py                       # live Gmail; DRY unless SEND_REPLIES=1
python scripts/index_format.py                       # learn reply structure
```

**Outstanding, and not code:** the one-time Gmail authorisation, a `claude login` on whichever
machine runs the CLI, and deployment (rack + cron).

## What changed in revision 2

| Change | Reason |
|---|---|
| Diagnosis is an explicit **rule engine** (`ValidationRule` ABC + registry + context) rather than validator functions | Owner requirement: every technical check is a named, addressable, independently testable rule |
| `ValidationStatus` (5 states) replaces booleans | Must distinguish *invalid* from *not provided* from *cannot determine* |
| Auth rules are **exact-match against fixed constants**; HMAC recomputation and the freshness window are **removed** | Owner: staging credentials are fixed and do not rotate (ARCHITECTURE F2) |
| The signing formula is on a **never-emit** list | Owner: partners cannot act on a base64/HMAC derivation (F3) |
| New **fact guard** between LLM output and the draft | Makes "the LLM cannot change a fact" an enforced property, not an instruction |
| New **golden-case** suite (13 fixed cases) | Regression protection on exact diagnosis output |
| `docs_version` + `rules_version` stamped on every result; `diagnosis_id` is a hash, not a uuid | A reproducibility claim is meaningless without pinning its inputs |
| Docs ingestion moved up to Phase 2 and simplified | F1: docs are structured JSON, and every rule depends on the registry |

---

## Phase 1 — Skeleton, configuration, secrets

**Goal.** Installable package, typed settings, environment profiles, provable secret masking.
**Components.** `app/config/{settings,environments,masking}.py`, `app/domain/errors.py`.
**Files.** `pyproject.toml`, `.env`, `.env.example`, `.gitignore`, `README.md`.
**Dependencies.** None.

**Steps.**
1. `pyproject.toml` (Python 3.12+; local interpreter 3.14.7), pytest, ruff.
2. `.env` from the reference values; `.env.example` with **names only**.
3. Project `.gitignore` for `data/`, `.secrets/`, `__pycache__`. Root `.gitignore` already
   handles `.env` / `!.env.example` — verified in Phase 0, unchanged.
4. `Secret` wrapper: `__repr__`/`__str__`/`__format__` → `***`; explicit `.reveal()`.
5. Typed `Settings` with validation and clear startup errors.
6. `EnvironmentProfile` ABC + `StagingFoundation` exposing host, port, version prefix, and the
   six fixed credential constants. Credential comparison **strategy** comes from the profile
   (`ExactMatchStrategy` for staging) so production can later supply a different one without
   editing a rule. `ProductionFoundation` is a documented stub raising `NotImplementedError`.
7. Logging filter masking known secret values.

**Tests.** Settings load and reject bad input · `Secret` never renders through
`str`/`repr`/f-string/`%`/`json` · logging filter masks a planted secret · `.env.example`
holds no values · staging profile exposes expected host/port/prefix/constants.

**Acceptance.** Green · no secret committed · `git check-ignore` confirms `.env` ignored and
`.env.example` committable.

**Risks.** Over-building config ahead of consumers → keep to what Phases 2–3 need.

---

## Phase 2 — Documentation snapshot & endpoint registry

**Goal.** Local, cached, offline registry of all 101 endpoints plus the `auth` and `errors`
topics, pinned to a recorded `bundleVersion`.
**Components.** `app/apidocs/{source,snapshot,registry,models}.py`, `scripts/snapshot_docs.py`.
**Dependencies.** Phase 1.

**Steps.**
1. `EndpointSpec`, `HeaderSpec`, `ParamSpec`, `ErrorCodeTable` models.
2. `DocumentationSource` ABC; `EpsNpmBundleSource` downloads the `@ekoindia/eps-context-mcp`
   tarball (**pinned**; `0.1.22` at first, `0.1.24` since 2026-09-04), extracts `package/data/eps.json`, validates shape, records
   `bundleVersion` + fetch time. HTML scraping documented as an unimplemented fallback.
3. `scripts/snapshot_docs.py` writes `data/eps_bundle.json`. This is the **only** networked
   step in the system, and it is never on the diagnosis path.
4. `EndpointRegistry`: load once; `lookup(path_after_prefix, method)`; exact match then
   normalised (trailing slash, case); returns `None` rather than guessing.
5. Expose the error-code table (F4) and the environments table.

**Tests.** Snapshot parses to 101 endpoints · `/tools/kyc/pan-advanced` → `POST`, 4 required
headers, `initiator_id`/`pan`/`name` required · unknown path → `None` · loads offline from
cache · corrupt cache → typed error · error table maps 403/404/405/415 as documented ·
`bundleVersion` is recorded and surfaced.

**Acceptance.** Registry usable with the network off · zero network calls in the diagnosis path.

**Risks.** Upstream bundle shape change → validate on load, fail loudly with the observed
shape. Registry incompleteness → **never** "wrong endpoint", always `UNCONFIRMED`.

---

## Phase 3 — Domain models & enums

**Goal.** The vocabulary every later phase speaks, with invariants that make bad states
unrepresentable.
**Components.** `app/domain/{models,enums}.py`, `app/diagnosis/models.py`.
**Dependencies.** Phase 1.

**Steps.**
1. Evidence side: `Evidence`, `EvidenceRef`, `EvidenceIndex`, `NormalizedRequest`,
   `NormalizedResponse`, `Thread`, `Message`, `Attachment`.
2. Diagnosis side: `Issue`, `DiagnosisResult`.
3. Enums: `ValidationStatus` (VALID/INVALID/MISSING/UNCONFIRMED/NOT_APPLICABLE),
   `Confidence` (CONFIRMED/LIKELY/UNCONFIRMED), `IssueCategory`, `IssueCode`,
   `RuleAuthority` (DOCUMENTATION/BUSINESS_RULE/CONFIGURATION), `EvidenceSource`.
4. All frozen dataclasses. `Issue` **cannot** be constructed without `rule_id`, `status`,
   `confidence`, and an evidence reference.
5. `DiagnosisResult` carries `docs_version`, `rules_version`, and a content-hash
   `diagnosis_id` — **never** `uuid4`, which would break reproducibility.
6. Canonical JSON serialisation with sorted keys, for golden-file comparison.

**Tests.** Round-trip serialisation is byte-stable · `Issue` rejects missing rule id / evidence ·
mutation attempts raise · `diagnosis_id` is identical for identical inputs and differs for
different ones · enum exhaustiveness.

**Acceptance.** No module outside `domain`/`diagnosis.models` defines a competing shape.

**Risks.** Premature freezing → one revision permitted after Phase 8; none after.

---

## Phase 4 — Rule engine core

**Goal.** The engine skeleton: context, rule ABC, registry, isolated execution, aggregation,
deterministic ordering. **No rules yet** — proven with two trivial fakes.
**Components.** `app/diagnosis/{context,registry,engine,aggregation}.py`.
**Dependencies.** Phases 2, 3.

**Steps.**
1. `DiagnosisContext` (frozen): request, response, endpoint, `endpoint_status`, profile,
   registry, evidence index, injected `now`, `docs_version`.
2. Endpoint resolution as a **context-building step**, not a gating rule — resolution failure
   sets `endpoint_status=UNCONFIRMED` instead of suppressing downstream rules.
3. `ValidationRule` ABC: `rule_id`, `category`, `authority`, `evaluate(context) -> list[Issue]`.
4. `RuleRegistry` with a fixed declared order; duplicate rule ids rejected at import time.
5. `engine.diagnose(context)`: run **every** rule, isolate exceptions into `RULE.ERROR` issues,
   collect all results.
6. `aggregation.aggregate()`: de-duplicate by `(rule_id, field)`, sort by the total order
   `(confidence, category rank, rule_id, field)`, assemble the result.

**Tests.** Both fakes run even when the first raises · a raising rule yields `RULE.ERROR` and
loses nothing · output order is stable across 100 runs and across `PYTHONHASHSEED` values ·
duplicate rule id fails fast · `diagnose(x) == diagnose(x)` · **import-graph test**:
`app/diagnosis/` imports no llm/ocr/email/http module.

**Acceptance.** The engine is provably order-stable and isolation-safe *before* any real rule
exists.

**Risks.** Set/dict iteration leaking into output order — the reason for the explicit sort and
the `PYTHONHASHSEED` test.

---

## Phase 5 — URL and endpoint rules

**Goal.** `URL.*` per ARCHITECTURE §11.5.
**Components.** `app/diagnosis/rules/{url,endpoint}.py`.
**Dependencies.** Phase 4.

**Steps.** `URL.NO_URL` → `URL.MALFORMED` → `URL.HOST` → `URL.PORT` (missing port counts as
wrong; authority `BUSINESS_RULE`, since the docs omit it) → `URL.API_VERSION` (case-insensitive
prefix) → `URL.ENDPOINT` (registry lookup; not found → `UNCONFIRMED`, worded *"Unable to confirm
this endpoint from the available staging documentation"*, **never** "wrong endpoint"). All
expected values come from the profile; no literals in the rule bodies.

**Tests (the brief's list, complete).** correct URL · wrong host · wrong port · missing port ·
wrong API version · **uppercase `/EKOAPI/V3` accepted** · malformed URL · missing URL · valid
endpoint · unknown endpoint. Plus: a URL failure does **not** suppress auth/method findings ·
`URL.PORT` reports authority `BUSINESS_RULE`.

**Acceptance.** All ten cases pass · no environment literal inside any rule.

**Risks.** Over-claiming on an unknown endpoint is the most damaging failure here — it tells a
partner their correct URL is wrong. Tested explicitly.

---

## Phase 6 — HTTP method rule

**Goal.** `METHOD.MATCH`, fully independent of URL correctness.
**Components.** `app/diagnosis/rules/method.py`.
**Dependencies.** Phase 5.

**Steps.** `provided.upper() != endpoint.method.upper()` → `WRONG_HTTP_METHOD`. Unresolved
endpoint → one `UNCONFIRMED` issue, never a silent skip and never a false accusation.

**Tests.** Correct method · wrong method · **wrong URL *and* wrong method both reported** ·
unresolved endpoint → `UNCONFIRMED` · lowercase `post` accepted.

**Acceptance.** A URL error never hides a method error.

---

## Phase 7 — Authentication rules

**Goal.** Name the *specific* wrong credential, by exact match against fixed constants.
**Components.** `app/diagnosis/rules/authentication.py`.
**Dependencies.** Phases 1, 4.

**Steps.**
1. Six independent rules — `AUTH.USER_CODE`, `AUTH.INITIATOR_ID`, `AUTH.DEVELOPER_KEY`,
   `AUTH.SECRET_KEY`, `AUTH.SECRET_KEY_TIMESTAMP`, `AUTH.AUTH_KEY` — each comparing the
   provided value to the profile constant via the profile's comparison strategy.
2. `AUTH.SECRET_KEY_TIMESTAMP` is an **exact match**: no freshness window, no skew, no clock
   read (F2). The rule must not import `datetime.now`.
3. Absent value → `MISSING`, **not** `VALID`. Absent required auth header →
   `HEADER.REQUIRED` in Phase 8.
4. `expected_value` on secret-bearing issues is set per §17 of ARCHITECTURE: the literal value
   under `ALLOW_STAGING_SECRET_SHARING=true`, otherwise a withheld marker.
5. Never emit the HMAC formula. Ever.

**Tests.** Correct/wrong user code · wrong initiator id · wrong developer key · wrong secret key ·
wrong timestamp · wrong auth key · **all six wrong → six issues** · missing value → `MISSING`
not `VALID` · wrong user code produces expected value `20810200` · no rule reads the clock
(asserted) · **never-emit test: the string `HMAC` appears in no issue field** · under
`ALLOW_STAGING_SECRET_SHARING=false`, no secret value appears in any issue.

**Acceptance.** A wrong user code yields *"Please use the staging user code 20810200."* — never
a bare "Authentication failed."

**Risks.** None significant now that comparison is exact match — this phase got substantially
simpler under the owner's fixed-credential rule.

---

## Phase 8 — Header and payload rules

**Goal.** `HEADER.*` and `PAYLOAD.*`, strictly within what the docs state.
**Components.** `app/diagnosis/rules/{headers,payload}.py`.
**Dependencies.** Phases 2, 4.

**Steps.** Required headers from the endpoint spec; `HEADER.CONTENT_TYPE` must be
`application/json`; header **names** case-insensitive, **values** exact. Payload:
`PAYLOAD.REQUIRED_FIELD`, `PAYLOAD.TYPE`, `PAYLOAD.CONSTRAINT` — documented constraints only
(`client_ref_id` ≤ 20 chars; the stated PAN format). Unknown fields are advisory, not errors.
Where the docs are silent: *"Unable to validate — the documentation does not specify this
constraint."* Unresolved endpoint → `NOT_APPLICABLE`/`UNCONFIRMED`, never a guess.

**Tests.** Missing required field · wrong type · unknown field advisory only · `Content-Type`
accepted in any casing · documented constraint enforced · **undocumented constraint not
invented** · no endpoint → `UNCONFIRMED`.

**Acceptance.** No fabricated constraint appears in any finding.

**Risks.** Temptation to encode "known" undocumented rules → if one is truly needed it goes in
the rule catalogue tagged `BUSINESS_RULE`, exactly like the port.

---

## Phase 9 — Response rules

**Goal.** Two-level response interpretation (F4).
**Components.** `app/diagnosis/rules/response.py`.
**Dependencies.** Phases 2, 4.

**Steps.** `RESPONSE.HTTP_STATUS` decodes transport codes from the documented table;
`RESPONSE.TRANSACTION_STATUS` decodes `status`/`response_status_id` inside an HTTP 200. Codes
**corroborate** — they raise the confidence of an independently proven finding — and never
originate a cause.

**Tests.** 403 alone → `LIKELY` "secret-key or timestamp", **never** `CONFIRMED` "wrong
credentials", and never implicating `user_code` · 403 **plus** an independently proven wrong
timestamp → that finding promoted to `CONFIRMED` · 404 corroborates a URL finding · 405
corroborates a method finding · HTTP 200 with `status != 0` decoded as a transaction failure,
not a success.

**Acceptance.** No response code alone produces a `CONFIRMED` credential accusation.

**Risks.** The most tempting place to over-claim; the tests above are the guard.

---

## Phase 10 — Golden cases & determinism suite

**Goal.** Lock the engine's exact output before anything else consumes it.
**Components.** `tests/golden/`, `tests/fixtures/`.
**Dependencies.** Phases 4–9.

**Steps.** Build the 13 cases (`001_correct_request` … `013_missing_payload`), each an input
evidence fixture plus a committed expected `DiagnosisResult` JSON. Add a `--regenerate` flag
guarded so it cannot run in CI. Add determinism property tests.

**Tests.** All 13 match byte-for-byte · **`010_multiple_issues`: wrong host + wrong port +
wrong user code + wrong method + missing header → exactly 5 issues**, each with its own rule id ·
`001_correct_request` → zero issues · repeated runs identical · identical under a different
`PYTHONHASHSEED` · whole suite passes with no network and no LLM installed.

**Acceptance.** `pytest tests/golden` is the regression gate for every later change.

**Risks.** Golden files rotting into rubber-stamps → any golden diff must be justified in its
commit message; regeneration is never automatic.

---

## Phase 11 — Email provider & thread normalisation

**Goal.** Fetch a complete Gmail thread as a normalised `Thread`; create drafts.
**Components.** `app/emailing/{base,models,gmail,threading}.py`.
**Dependencies.** Phase 3.

**Steps.** `EmailProvider` ABC with **exactly four methods**, no send/reply/forward · OAuth
scopes `gmail.readonly` + `gmail.compose`, never `gmail.modify` (no scope grants drafting
without send, so the guarantee lives in code — see the no-send tests) · threads fetched raw, MIME
decoded, attachments collected · strip quoted chains, order oldest-first ·
`create_draft(thread_id, subject, body)` via `users.drafts.create` with `threadId` so the draft
threads correctly for the reviewer.

**Staging scoping.** The mailbox carries production tickets too. Narrow `GMAIL_QUERY` with a
label (e.g. `label:eps-uat in:inbox`) so production threads are mostly not fetched at all —
but treat that as noise reduction, not a guarantee. The guarantee is the environment gate in
`diagnose()`, which no query change can weaken. A thread the gate refuses is marked processed
and skipped, never drafted.

**Tests.** Fixture MIME → correct `Thread` · multipart, **inline images**, base64, quoted chains ·
attachment metadata extracted · draft payload carries `threadId` · **static check: no
`users.messages.send` anywhere in the tree** · granted scopes exclude send · a production
thread is skipped with a recorded reason and **no draft is created**.

**Acceptance.** A real thread normalises correctly; a draft appears in Gmail.

**Risks.** OAuth setup is interactive and needs a human once · inline screenshots are easy to
drop — covered explicitly in fixtures.

---

## Phase 12 — Attachment processing

**Goal.** Attachment bytes → text, or an honest "couldn't".
**Components.** `app/attachments/{detect,extract,hashing}.py`.
**Dependencies.** Phases 3, 11.

**Steps.** SHA-256 over bytes (`attachment_hash`) · **magic-byte** type detection, ignoring the
declared MIME and extension · direct extraction for PDF/text/JSON · images routed to OCR ·
`MAX_ATTACHMENT_SIZE_MB` enforced · skips recorded with reasons.

**Tests.** PNG/JPG/PDF/JSON/text detected from bytes · mislabelled extension detected correctly ·
identical bytes → identical hash · oversized skipped not raised · corrupt PDF degrades ·
duplicate attachment processed once.

**Acceptance.** No attachment type crashes the pipeline.

---

## Phase 13 — OCR provider & cache

**Goal.** Screenshot → text, once ever per unique image.
**Components.** `app/ocr/{base,groq,cache}.py`.
**Dependencies.** Phases 1, 12.

**Steps.** `OCRProvider` ABC · `GroqOCRProvider` using `GROQ_MODEL`, prompted for **verbatim
transcription only** (headers, URLs, JSON — exact characters, no summarising, no judgement) ·
content-hash cache checked **before** any API call · bounded retry with backoff · typed failure
that degrades to body-text-only.

**Tests.** Cache hit performs **zero** API calls (mock asserts not-called) · miss → call → store →
hit · failure returns a degraded result, never raises · provider swappable behind the ABC ·
model name from config, never hardcoded · OCR output is never treated as a finding.

**Acceptance.** Re-running the same thread makes no second OCR call.

**Known traps — all three cost real time before; none is hypothetical.**

1. **A text-only model fails silently.** It returns prose rather than erroring, the result is
   swallowed into an empty extraction, and OCR is dead on every ticket with no alert.
   *Already mitigated:* `Settings` rejects known text-only Groq models at startup with a clear
   error (`TEXT_ONLY_GROQ_MODELS`), and the resolved model name is logged.
2. **Reasoning breaks JSON mode.** `qwen/qwen3.6-27b` emits `<think>…</think>` before its
   answer, which makes the completion invalid under `response_format: json_object`; Groq
   rejects it server-side, so there is no text to strip client-side. Send
   `reasoning_effort: "none"` whenever JSON output is requested, and cover it with a
   regression test.
3. **A screenshot of a documentation page is not a screenshot of a request.** Given a docs
   page, the model has been observed blending two visible endpoints into one fabricated URL.
   The OCR prompt must be able to answer "this is not an API call" instead of being forced
   into a request/response shape.
   *Structural mitigation already in place:* OCR is the lowest-trust evidence source, so the
   normaliser prefers body text and attachment text over it, and any conflict marks the value
   ambiguous — which caps every issue derived from it at `LIKELY` rather than `CONFIRMED`.
   A fabricated endpoint can therefore never become a confident finding. Add a fixture for
   exactly this case.

---

## Phase 14 — Evidence extraction & normalisation

**Goal.** Text from all sources → `Evidence[]` with provenance → `NormalizedRequest`.
**Components.** `app/evidence/{curl_parser,http_parser,extractor,normalizer}.py`.
**Dependencies.** Phases 3, 12, 13.

**Steps.** cURL parser via `shlex` — `--location`, `-H`/`--header`, `--data`/`--data-raw`/`-d`,
`-X`, line continuations, quoting (**not a regex**) · raw HTTP request/response parser · JSON
parser · loose key/value scanner for OCR text · fuse across all messages by a **total order**
(latest message, then source rank) so fusion is itself deterministic · conflicts recorded in
`missing_information` and marked `ambiguous`.

**Tests.** Multi-line cURL with quoted JSON parses exactly · headers preserved · noisy OCR text
still yields URL/method/user_code · evidence from messages 2 and 5 fuses into one request ·
conflicting values → recorded conflict, not a silent pick · every `Evidence` carries a
`message_id` · same inputs → same `NormalizedRequest`.

**Acceptance.** A realistic thread (body + two screenshots) yields a complete
`NormalizedRequest` with full provenance, feeding the Phase 4–9 engine unchanged.

**Risks.** OCR noise is the hardest input in the project → build a fixture corpus of **real**
screenshot text; this phase deserves the most test data.

---

## Phase 15 — cURL reconstruction

**Goal.** Original and corrected cURL, deterministically, in Python.
**Components.** `app/curlgen/{builder,sanitizer}.py`.
**Dependencies.** Phases 10, 14.

**Steps.** Render **original** from evidence only, wrong values intact, never repaired. Render
**corrected** by applying **only `CONFIRMED`** fixes — `LIKELY`/`UNCONFIRMED` findings are
explained in prose, not silently applied. Unknown values → explicit `<placeholder>` plus a
`missing_information` entry. Apply the secret policy (§17). Correct shell quoting and JSON
escaping.

**Tests.** Original preserves partner values exactly, including wrong ones · corrected applies
only confirmed fixes · `LIKELY` finding does **not** rewrite a value · unknown → placeholder,
never invention · JSON with quotes/newlines escapes correctly · **round-trip: generated cURL
re-parses to the same request** · policy `false` masks secrets · the HMAC formula never appears.

**Acceptance.** No silent value substitution anywhere; the LLM is not involved.

---

## Phase 16 — Reply format profile

**Goal.** Learn the *shape* of our replies from sent mail. Nothing else.
**Components.** `app/historical/format_profile.py`, `scripts/index_format.py`.
**Dependencies.** Phase 11.

**Steps.** Batch job over `HISTORY_LOOKBACK_DAYS` of **sent** support mail · skip any thread
the environment gate does not classify as staging · strip quoted chains and signatures ·
derive greeting, sign-off, issue style (numbered / bulleted / prose), whether a corrected
request is included, opening and closing sentence shapes, and typical item length · store
**one small profile record** and discard the bodies.

**Explicitly not built:** an index of past replies, retrieval of "similar" examples, or any
path by which the words of an old reply reach a draft or a prompt. Past content can be stale,
and as an LLM "example" it is the likeliest way a dead fact re-enters a live reply. The
documentation decides what we say; sent mail only decides how we say it.

**Tests.** Greeting and sign-off derived from fixtures · issue style detected · **no reply
body is persisted** (asserted over the stored record) · production threads excluded · inbound
partner mail excluded · re-running is idempotent · **drafting works unchanged when no profile
exists** · a profile never changes a technical value in a draft.

**Acceptance.** The stored artefact contains structure and no partner or reply text.

**Risks.** Style drift across engineers → derive from the most frequent shape, not the most
recent, and keep the deterministic template as the fallback.

## Phase 17 — LLM abstraction

**Goal.** A swappable provider, with a null implementation the tests use.
**Components.** `app/llm/{base,claude_code,null}.py`, `app/llm/prompts/`.
**Dependencies.** Phase 1.

**Steps.** `LLMProvider` ABC (`complete(request) -> LLMResponse`) · `ClaudeCodeProvider`
invoking the Claude Code CLI headlessly with `CLAUDE_MODEL`/`CLAUDE_EFFORT`, timeout, bounded
retry, **no API key**, account `ops.engineer@eko.co.in` · `NullLLMProvider` returning
canned output · prompt templates accepting **only** the §14.1 payload · secret
**placeholders** (`{{SECRET:…}}`) substituted after generation, never before.

**Tests.** Provider selected from config · Null provider satisfies the whole pipeline · timeout
and non-zero exit degrade, never crash · **no secret appears in a built prompt** (asserted) ·
prompt never contains the full registry or bundle · **at most one LLM call per thread**
(asserted) · the prompt contains no instruction the guard does not also enforce.

**Acceptance.** The pipeline runs end-to-end with the LLM disabled.

**Risks.** No cross-invocation prompt caching in the CLI → N calls cost N full prompts, hence
the one-call rule and its test.

---

## Phase 18 — Drafting and the fact guard

**Goal.** `DiagnosisResult` → professional reply, with technical facts provably intact.
**Components.** `app/drafting/{drafter,templates,guard}.py`.
**Dependencies.** Phases 10, 15, 16, 17.

**Steps.**
1. Deterministic template path first: greeting → acknowledgement → numbered issues
   (provided / expected / fix) → corrected cURL → retry instruction → missing-information
   request → sign-off.
2. LLM path rewrites that draft in the team's voice using retrieved examples.
3. **`guard.py`** re-checks the result against the diagnosis: every technical value quoted must
   appear in the findings; issue count must match; no expected value may differ by a character;
   the never-emit list (HMAC formula, production credentials) must not appear. Violation → log
   the diff → fall back to the template.
4. Substitute `{{SECRET:…}}` placeholders per policy, **after** the guard.

**Tests.** Four findings → four numbered items · **guard rejects `20810201` where the diagnosis
said `20810200`** · guard rejects an invented endpoint, port, or extra issue · guard rejects the
HMAC formula · LLM unavailable → complete template draft · missing information requested
explicitly · secrets rendered per policy · no invented remedy.

**Acceptance.** A draft is produced for every diagnosis, LLM or not, and no draft can contain a
technical fact absent from the diagnosis.

**Risks.** The guard is the load-bearing anti-hallucination control — it needs adversarial
tests, not happy-path ones.

---

## Phase 19 — Pipeline orchestration

**Goal.** One command: thread in, Gmail draft out, stop.
**Components.** `app/pipeline/orchestrator.py`, `app/storage/state.py`,
`scripts/run_pipeline.py`.
**Dependencies.** Phases 11–18.

**Steps.** Select threads by `GMAIL_QUERY`, capped at `MAX_EMAILS_PER_RUN` · run the stages ·
persist state on `thread_id`/`attachment_hash`/`diagnosis_id` for idempotency · apply the
degradation matrix · **terminate at draft creation**.

**Tests.** End-to-end on fixtures with mocked providers · re-running a processed thread creates
**no** duplicate draft · each simulated dependency failure degrades per the matrix · **an
explicit test asserts no send call occurs in a full run** · a full run with the LLM disabled
still produces a draft.

**Acceptance.** A full run on a real thread produces one reviewable draft and nothing else.

**Risks.** Duplicate drafts on retry → idempotency key checked **before** creation.

---

## Phase 20 — Test hardening

**Goal.** The brief's full matrix green, plus the invariants that must never regress.

**Steps.** Complete every case in the brief (URL ×10, method, all six credentials, multi-issue,
attachments PNG/JPG/PDF/OCR-failure/duplicate, thread coverage, cURL, LLM mocked, draft) · add
property tests for the cURL round-trip, secret masking, and `diagnose(x) == diagnose(x)` ·
build a fixture corpus of realistic noisy OCR text · coverage gate on `diagnosis/` and
`evidence/`.

**Acceptance.** Whole suite green with **no** network, Gmail, Groq, or LLM · the five global
criteria all have a passing test.

---

## Phase 21 — Reliability, security, observability, README

**Goal.** Production-ready operation for a human-in-the-loop workflow.

**Steps.** Structured JSON logging correlated by `thread_id`/`diagnosis_id`, recording **which
rules fired and which stayed silent** · secret-masking filter asserted by test · retry/backoff
on every external call · health check · `README.md` covering setup, `.env`, Gmail OAuth, Groq,
LLM, running the pipeline and the tests — stating prominently that **the system creates drafts
only and never sends email**, and that **diagnosis is deterministic and LLM-free**.

**Acceptance.** A log sample contains no secret · README lets a new engineer run it from
scratch · both guarantees are documented and tested.

---

## Sequencing

```
1 config ─┬─ 2 docs registry ─┐
          └─ 3 domain ────────┴─ 4 ENGINE CORE ─┬─ 5 url/endpoint ─┐
                                                 ├─ 6 method       │
                                                 ├─ 7 auth         ├─ 10 GOLDEN CASES
                                                 ├─ 8 hdr/payload  │
                                                 └─ 9 response ────┘
                                                                    ↓
   11 email ─ 12 attach ─ 13 ocr ─ 14 evidence ──────────────→ 15 curl
   16 format ──┐                                                    ↓
   17 llm ─────┴──────────────────────────────→ 18 draft+guard ─ 19 pipeline ─ 20 tests ─ 21 hardening
```

Phases 5–9 are parallelisable once Phase 4 lands. **Phases 1–10 are the deterministic core and
have no dependency on Gmail, Groq, or any LLM** — they can be built and fully tested offline,
which is the point of the architecture.

---

## Phase 22 — Production diagnosis (2026-09-01)

Delivered in one pass, per the owner's decision. Case catalogue:
`PRODUCTION_DIAGNOSIS_CASES.md`. Architecture: `ARCHITECTURE.md` §21.

### Order built, and why this order

| # | Step | Why here |
|---|---|---|
| 1 | `app/signing/eps.py` + published test vector | Nothing depends on being right more than this. Every authentication verdict is derived from it, so it was written and pinned before anything used it |
| 2 | `app/partners/` — models, fingerprints, provisioning store, repository, resolver | Per-partner credentials mean identity precedes every comparison |
| 3 | `ProductionFoundation`, `FingerprintMatchStrategy`, `NotApplicableStrategy`, `Secret.masked_hint()` | The profile is where the environment's truth lives; the rules read it |
| 4 | Context (`partner`, message-time anchor), `production_registry()`, engine routing, `PARTNER.RESOLUTION` | Wires the above into the engine without touching a rule body |
| 5 | Signature, timestamp, auth-key-exposure and IP-allowlist rules | The findings that only exist in production |
| 6 | URL/version nuance, the Guide's status-code table | Where a shared rule must behave differently |
| 7 | cURL and drafting under production policy; containment in the guard | The output side, and the third containment barrier |
| 8 | 12 golden cases, ~60 unit tests, import-boundary extension | |
| 9 | These three documents | |

### What each phase left green

`pytest -q` and `ruff check app tests scripts` after every step. **613 tests, all offline.**
The staging golden baseline is byte-identical throughout except one file — case
`015_production_request_refused`, whose wording changed because production is no longer "out
of scope" but a profile mismatch. The intent assertion for that case is unchanged and passes.

### Four things that went wrong while building it, kept because they will recur

- **The masked hint leaked into staging.** Implemented on `may_share_secrets()` alone, it
  silently overrode an operator's deliberate `ALLOW_STAGING_SECRET_SHARING=false`. Gated on
  `profile.allow_masked_hint`, production only.
- **Refusing an unknown environment threw away good findings.** Folding `UNKNOWN` into the
  mismatch check suppressed the URL and method rules, which are valid whatever environment the
  partner meant. `UNKNOWN` is diagnosed, its *values* withheld, and the draft refused.
- **The classifier misfired on its own new profile.** `_uses_staging_credentials` compares the
  request against the profile's constants; handed a production profile it matched that
  partner's own values and read every valid production request as a misdirected staging one.
  It now returns early unless the profile is staging.
- **A confirmed signature failure was filed under "we could not verify".** The draft template
  required an `expected_value` to treat a finding as actionable, and we deliberately never
  state a signature. A partner reading "could not verify" does not go and fix their code.

### ~~Deferred~~ — landed in Phase 23

The MySQL adapter and the 3scale Developer Key read were both deferred here and are now
built. See `ARCHITECTURE.md` §21.8. The three concerns this section raised were each answered
rather than waved away:

| Concern raised | How it was answered |
|---|---|
| The reverse `CellNumber → CSPCode` query does not exist | Written in `app/partners/mysql.py`, querying three spellings of a mobile number at once |
| `CellNumber` is not unique | Already a first-class outcome — `MULTIPLE_PARTNERS_MATCHED` — so several rows is an ordinary result, not an error |
| It would add `paramiko` + `pymysql` to a zero-dependency project | A `partner-db` **extra**, imported inside the function that needs it. `dependencies = []` is still true and the whole offline suite still runs on the stdlib |

## Phase 23 — The real credential sources

Delivered by a concurrent session while Phase 22 was being documented. What it added:
`app/partners/mysql.py`, `app/partners/transport.py`, `app/partners/developer_keys.py`, their
tests, the `partner-db` extra, and a `LookupUnavailable` outcome the resolver turns into a
reply that asks the partner for nothing — because an SSH tunnel timing out on our side is not
something they can act on.

**Nothing above it changed.** The rules, the golden cases and the drafting layer were written
against `PartnerCredentialRepository` and did not move, which is what the abstraction was for.

## Phase 32 — OCR accuracy: stop the silent failures, repair the closed set, abstain on the rest (2026-09-07)

Design at `~/.claude/plans/enchanted-sparking-duckling.md`. Three defects, all found by
**measuring the artefact** rather than by reading the code — 41 real transcriptions in
`data/ocr_cache/`, counting only tokens whose correct value is verifiable without the original
image. **82.0%: 11 wrong of 61 checkable tokens**, and 3 of 39 images returned nothing usable
while every one of 2,256 `attachment.ocr` events reported `ok: true`.

The framing that decided every choice below: **100% transcription is not reachable and is not
the target.** The errors are lookalike glyphs — `I`/`l`, `O`/`0`, `S`/`5` — and the information
is not in the pixels: two screenshots of the *same* request gave signing secrets differing in
five characters, so at most one can be right and nothing in the image says which. The reachable
target is 100% **decision** accuracy.

### Order built, and why this order

| Step | What | Why here |
|---|---|---|
| 0 | `scripts/ocr_calibrate.py`, read-only | A threshold must not be chosen before the distribution is known. It printed 4 snaps, **0 abstentions** and 5 malformed credentials, which is what said the threshold is nowhere near a boundary on real input |
| 1 | G1 — the prompt, `has_text`, the write gate, `CACHE_VERSION` | The cache key is the image bytes alone, so without a version the prompt fix would have been inert on every image already transcribed. Nothing later can be measured through a poisoned cache |
| 2 | G1 — the orchestrator, and the non-OCR path | The write gate stops new blanks; this is what makes an existing one *visible*. Both halves of the attachment path, because `ExtractionResult.has_text` had the identical bug |
| 2.5 | G2's worst symptom, in `builder.py` | ~10 lines, no evidence-layer risk. Stops the most embarrassing output before committing to the snap — and it is **kept** afterwards, because a caller that supplies no vocabulary still must not be handed a command that 404s |
| 3 | G3 — `Evidence.ocr_only`, `CredentialSpec.shape`, the abstentions | Zero golden churn, and independent of the repair |
| 4 | `app/evidence/repair.py`, default-off | Testable standalone against the six real misreads before anything depends on it |
| 5 | R3 — ambiguity on the canonical projection | Highest behavioural risk, so last. Step 0 re-run afterwards: unchanged |
| 6 | `NormalizedRequest.repairs`, merged in `aggregation` | The rewrite must not be silent |
| 7 | `tests/ocr_truth/` and `scripts/ocr_truth.py` | New work — neither `diagnose_file.py` (never reaches OCR) nor `build_test_fixture.py` supports it |

### What it cost, and what it bought

| | |
|---|---|
| tests | 1366 → **1466** |
| golden cases | 45 → **47**, and the two new ones are the first built through `normalize_messages` |
| new modules | `app/evidence/repair.py`, `tests/ocr_truth/`, `scripts/ocr_calibrate.py`, `scripts/ocr_truth.py` |
| golden churn | **zero** — no existing case changed, which is the point below |

### Three things worth keeping

**The golden suite could not see any of this, and the action item was the inverse of the usual
one.** `test_golden.py` builds contexts from `case.request` and never through `normalize`, and
`conftest.py` stamps `EvidenceSource.EMAIL_BODY` on every fixture ref — so churn was ~nil
*because coverage was ~nil*. Reporting "no golden diff" as reassurance would have been reporting
the absence of a test as the presence of a pass. `prod_030` and `prod_031` exist for that reason.

**The ground-truth harness found a real gap on its first run**, which is the strongest argument
for having built it: a **base64-shaped** misread of a `secret-key` is still accused at
CONFIRMED, because `I`/`l`, `O`/`0` and `S`/`5` are all legal base64 characters so it never
reaches the malformed branch G3 guards. It is recorded as a `known_limits` case and *asserted to
still fire*, so a fix cannot pass unnoticed — a declared limit, not an ignore-list. Not fixed
here because neither shape nor provenance can separate it from a genuinely wrong signature, and
gating on provenance alone would abstain on every screenshot ticket whose signature really is
wrong.

**`CACHE_VERSION` has a real one-off cost, stated rather than discovered later.** The bump
invalidates all 41 entries, not only the three poisoned ones, so the next live runs
re-transcribe from scratch against `OcrBudget(12)` and an 8000 TPM quota. That is the design —
the alternative was a manual eviction nobody would repeat after the next prompt change — but it
means the first run after deploying this is slower and drafts less, and that is not a fault.

---

## Phases 24–31 — the Guide layer, sequencing, and the reply that is not one reply (2026-09-05 → 09-06)

Shipped across `0d1479d` (the phase-numbered commit), `76f71e0`, `4c12439`, `800cd0e`,
`d36b347`, `08b3765` and `047e6ac`. `REMAINING_WORK.md` §0 keeps the one-line record of each
and git holds the prose; what belongs here is the shape.

| | What landed | Why it is a phase and not a fix |
|---|---|---|
| 24 | `RuleAuthority` became five real members — `DOCUMENTED`, `GUIDE`, `VERIFIED`, `BUSINESS_RULE`, `CONFIGURATION` | They had been three, so a Guide fact was stamped "written down nowhere", which the Guide contradicts. `tests/unit/test_authority.py` now holds the table and a new rule fails until it is in it |
| 25–27 | The **reviewed Guide layer**: `scripts/snapshot_guide.py` derives `config/guide_endpoints.json`, a person reviews it entry by entry, and an entry is inert until `reviewed: true` | A second document with a different authority cannot be merged into the bundle. `guide_parse.py` is never imported on the diagnosis path |
| 28–29 | `SEQUENCE.PREREQUISITE_NOT_MET`, `PAYLOAD.PREREQUISITE_LOOKUP`, `PAYLOAD.CONDITIONAL_FIELD`, and one shared prerequisite-cURL builder in `rules/commands.py` | Three rules hand a partner a call to make. One builder, or three drift |
| 30 | Content-Type judged against an **accepted set** on production (`76f71e0`) | The Guide teaches form-encoded; we were calling it wrong |
| 31 | `RESPONSE.DATA_SHAPE` and the unexplained-204 refusal (`08b3765`, `d36b347`) | A documented collection coming back empty is a fact about the response, not a fault in the request |
| — | **D2: one reply, one section per call** (`047e6ac`) | `normalize_calls` fuses evidence *per call*; `build_multi_draft` writes a section each. A bulk audit of three requests used to merge into whichever call won `primary_key` |

Golden cases went to 48 and the rule sets to 38 staging / 43 production.

---

## Phase 33 — Send, not draft (2026-09-09, `b0e5cb5`)

Owner decision, reversing the draft-only design of Phase 18–19. The old guarantee was
*absence*: `EmailProvider` had no outbound method at all, and `tests/unit/test_no_send.py`
asserted it. That file is deleted, and what replaced it answers the question that actually
matters — not *can this code send?* but *can it send without being authorised?*

| What | Where |
|---|---|
| One provider method, one Gmail request, one call site | `send_reply` → `messages/send` → `orchestrator._send_authorised` |
| One deterministic authorisation, pure and I/O-free | `app/pipeline/sendgate.py`; `SendDecision` is the audit reason |
| The recipient, from envelope metadata only | `app/pipeline/recipient.py` — never names `body`, `attachments` or `text`, asserted on its AST; `Reply-To` deliberately not honoured |
| The reply-all copies, from the same place (2026-09-15) | `RecipientDecision.cc`, built from `Message.recipients` — the answered message's own `To`/`Cc`. Filtered exactly as the recipient is, plus our own domains, and dropped whole past `MAX_CC`. Never fails the reply |
| The last read before it becomes mail | `app/drafting/outbound.py` — refuses a reply carrying a secret, a rule id, an internal path, debug output or model scaffolding. **Refuses; never redacts** |
| The send claimed in a committed transaction **before** the provider call | `app/storage/state.py` — a crash, retry, restart or second worker cannot duplicate a mail |
| Five properties, each a build failure | `tests/unit/test_send_boundary.py`, which reads the AST — including the statement ordering that puts the gate before the send |

`create_draft`, `drafts.*` and `smtplib` are forbidden outright. Arming is
`SEND_REPLIES=1`, or `--send` for one run; unarmed, every gate still runs and nothing is
delivered, which is how a run's decisions are reviewed. **The OAuth scope changed**: `gmail.send`
replaces `gmail.compose`, and a refresh token cannot acquire a scope it was not minted with —
a token issued before this reads the mailbox happily and fails at the send, so
`scripts/gmail_authorize.py` has to be run again.

---

## Phase 34 — What a field actually accepts (2026-09-09, `00db0b3`)

Specified in reverse by one live UAT ticket: a partner blocked on
`461 {"invalid_params": {"modelname": "Incorrect model name"}}` who had tried our documented
example and three spellings around it, and asked which value is whitelisted. The reply that
went out quoted their own error message back at them, with an empty `Provided:` and a
question about the environment they had named in the subject line.

| | What landed |
|---|---|
| **The endpoint never resolved** | the slug was in the subject and nowhere else, and extraction read only bodies. `identify` gained the subject as a third signal, matched **as a slug** — separators intact, never on the word stream |
| **`config/endpoint_field_values.json`** | **hand-written and reviewed**, never derived: the whole premise of an entry is that the published page does not say this. It records what a field is known to ACCEPT, what our own example is known to be REFUSED, and other known causes of one status on one endpoint |
| **Five rules read it** | `PAYLOAD.KNOWN_VALUE` (`BUSINESS_RULE`, `CONFIRMED` — the API named the field and somebody observed the value working; silent when the value they sent is already accepted), `PAYLOAD.DOCUMENTED_EXAMPLE_REJECTED` (`NOT_APPLICABLE` — the finding is about *us*), `PAYLOAD.ALSO_CHECK` (`UNCONFIRMED`, and stands down where a rule that can actually check the field owns it), `PAYLOAD.FIELD_SHAPE`, `PAYLOAD.CONSTRAINT` |
| **`app/evidence/environment_statement.py`** | the environment ladder's last rung: the partner's own statement of which environment they are on, which is what stops the reply quoting a profile constant back at them |
| **`Provided:` with nothing after it** | `None` now, and the advice says we cannot see the value rather than telling them to correct it |

**Reviewed rather than derived, and the golden suite is why.** The first cut compared the
rejected value against the endpoint spec's own `example` for any field on any endpoint —
no config needed — and it fired on `prod_029`, reporting our own documentation as broken
because a PAN-verification API rejected the documented specimen PAN. That example is a
specimen of the *shape*. Which fields are the other kind — a device model, a bank code, an
enum — cannot be read off the bundle, so a person decides, in the file.
