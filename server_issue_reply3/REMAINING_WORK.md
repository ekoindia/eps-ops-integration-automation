# What is left — against the approved plan

> **HISTORICAL — read with care.** This document records work as it was planned and
> done at the time. It describes the **Integration Guide layer**, which was deleted on
> 2026-09-21 when `@ekoindia/eps-context-mcp` became the single source of truth:
> `config/guide_endpoints.json`, `scripts/snapshot_guide.py`, `guide_parse.py` and
> `RuleAuthority.GUIDE` no longer exist. What replaced them is `config/business_rules.json`
> (the facts, with provenance) and `config/path_aliases.json` (the retired paths).
> `server_issue_reply3/CLAUDE.md` is the current authority.

Plan: `~/.claude/plans/twinkling-squishing-sutherland.md` (approved 2026-09-03).
State at 2026-09-09: **1710 tests**, 48 golden cases, 38 staging / 43 production
rules, 11 samples, docs bundle `0.1.24` (`4b18a8ba`), Guide snapshot `f130e06f`.

**Pruned 2026-09-07.** Everything that had already shipped was removed from this
file: Phases 24–31 (`0d1479d`), the Q2 content-type change (`76f71e0`), the six
code-review fixes (`4c12439`), **D1, E1, E2, E3's gate, E4 and E6** (`d36b347`),
and **E5 with the fix to E6's cap** (`08b3765`). Those commits are the record and
git holds the prose; §0 keeps a one-line summary of each. D2's multi-issue reply
and E5's `RESPONSE.DATA_SHAPE` — the two phase-sized ones — are done, and with E5
in place E3's second half closed too.

**The OCR work landed 2026-09-07.** §3 was the last OCR section holding a defect
that needed code; G1, G2 and G3 are fixed and it now records what shipped, what
it measured, and the two limits that are deliberately still limits. What is left
in this file is a decision worth not re-litigating (§1), something genuinely
open that needs a person rather than a patch (§2), a defect class that is
half fixed and half specified (§4), five defects one live reply exposed (§5),
and how to verify (§6).

The one item that is neither: **nobody has ever recorded whether a draft was
correct.** It is the largest open gap in the project, it is unchanged by any of
the above, and it is the last paragraph of §3.

## 0a. What closed on 2026-09-09 — the UAT `modelname` ticket

One live ticket, five defects, and the reply it produced is the specification in
reverse. A partner wrote

    Subject: UAT Blocked: Getting 461 "Incorrect model name" for
             activate-aeps-fingpay
    We are currently integrating ... in your Sandbox/UAT environment ...
    {"invalid_params": {"modelname": "Incorrect model name"}, "status": 461}
    We have tried "Morpho 1300E3", "Mantra MFS100", "MANTRA_MFS100",
    "Mantra MFS110" ... which value is currently whitelisted?

and the draft answered with their own error message, an empty `Provided:`, and a
question about the environment they had named in the subject line.

| | |
|---|---|
| **J1** | **The endpoint never resolved.** The slug `activate-aeps-fingpay` was in the subject and nowhere else, and `extract_from_thread` read only bodies. So every endpoint-scoped check was silent, including both that hold the answer. `identify` gained the slug as a third signal, matched **as a slug** — separators intact, never on the word stream — and the subject is now passed to `_from_docs_page` and to nothing else |
| **J2** | **`Provided:` with nothing after it.** `str(body_field(f) or "")` on a response-only ticket. `None` now, the renderer checks the value, and the advice says we cannot see it rather than telling them to correct it |
| **J3** | **The answer was in prose, not in a file.** `CLAUDE.md` has recorded `MANTRA` as accepted since the day it was written. `config/endpoint_field_values.json` + `PAYLOAD.KNOWN_VALUE` is where the drafter can read it, and `PAYLOAD.API_REJECTED_FIELD` stands down for a field it answers |
| **J4** | **Our own example is refused, and that is our end.** `PAYLOAD.DOCUMENTED_EXAMPLE_REJECTED`, and `refused_our_end` when no accepted value is on record. **Reviewed rather than derived** — the derived cut fired on `prod_029`, reporting our documentation as broken because a PAN-verification API rejected the documented specimen PAN |
| **J5** | **The environment question they had already answered.** `app/evidence/environment_statement.py` is the ladder's last rung, and `from_statement` is what stops it quoting a profile constant back |

Two things found while doing it, each a real defect on its own:
`PAYLOAD.REQUIRED_PATH_PARAM` reported the *documented template's* `{user_code}`
as a placeholder in the partner's URL whenever the endpoint was identified from
text (latent before J1, common after it); and confirming the environment
unlocked four numbered instructions quoting the UAT `initiator_id`, `user_code`
and a **fixed** `secret-key-timestamp`, which is wrong advice in either
environment.

**Closed 2026-10-07 — formerly "still open on this ticket, and not J-numbered because it is older and wider":**
a response-only mail reports all six credentials and the body as separate
numbered items, so the answer to the partner's actual question shares a list
with seven "you did not send us this". `RequiredFieldRule` already collapses the
body case into one finding; the credential rules have no equivalent. Nothing is
*false* there now — that was the point of withholding the constants — but the
reply is still a list of eight where the ticket asked one question.

Fixed: on a response-only mail (`context.no_request_was_shared`) the credential,
signature and method rules stand down, as the body and query rules already did, and a
missing *secret* is never answered with "please share it" in any shape. The reply on
this ticket went from eight numbered items to two, with the answer first.

---

## 0. What closed on 2026-09-06, and what to read

| | |
|---|---|
| **E3** | The gate shipped in `d36b347` and **narrowed** when E5 landed. `get-all-services` documents `data.service_list`, so a 204 there is explained and drafts; `activate-user-service` documents `"data": {}`, so a 204 there is explained by nothing and `refused_unexplained_response` still owns it |
| **E4** | Response blocks captioned as documentation are dropped rather than ranked (`_is_documented_block`) |
| **E5** | `RESPONSE.DATA_SHAPE`, 35th staging rule. Four arms, each a fact about the response; it never reports a documented field *missing*, because the bundle ships one worked example per endpoint and not a schema |
| **E6** | Verdicts computed against an unproven profile record `UNCONFIRMED`. **The first cut was wrong** and broke golden `prod_023` — it inverted `ENVIRONMENT_INDEPENDENT`, which answers a different question. `PROFILE_DERIVED_VERDICT` answers this one |
| **D2** | The multi-issue reply. `normalize_calls` fuses one request *per call*; `build_multi_draft` writes one section each. The refusal is still `build_draft`'s answer and still correct there — the pipeline simply no longer reaches it |

---

## 1. Decisions not to re-litigate

**R-23 is deliberately absent.** `RESPONSE.TRANSACTION_STATUS` already reports
BBPS 208 with `bbps-pay-bill`'s own documented meaning, which says to re-fetch
the bill and pay the exact amount. A second rule would put one symptom under two
owners and `_dedupe` keys on `(rule_id, field)`, so it would not have collapsed
them. `test_bbps_208_is_answered_without_a_rule_of_its_own` fails if that answer
stops arriving — which is the only thing that would make R-23 worth adding.

**The two ISSUES-section advisories ship `reviewed: false`.** Not an oversight;
the reason is in `config/guide_endpoints.json` on each entry. CLAUDE.md records
a real successful activation through `aeps-fingpay/activate`, so a blanket
our-end advisory there contradicts observed evidence — and it would remove the
project's highest-value drafting path on the strength of one undated bullet.

**The ten availability advisories ship `reviewed: true`**, on the asymmetry: a
stale "not working" costs one manual reply on an endpoint that resolved to
*nothing* before this layer existed, while the other direction tells a partner
their correct request is wrong during our own outage — the failure the standing
owner rule forbids.

**Conflicts C5, C6 and C7 are closed.** C6 by R-27 above; C5's remaining
consequence was the `MULTIPART_JSON_PART` stamp, and the bundle now names
`form-data` itself, so it reads `DOCUMENTATION`; C7 closed in Phase 27.

---

## 2. Genuinely still open

| # | What | Who decides |
|---|---|---|
| **Q3** | Is the Guide's Working / Not-working table still current? It says "at the time of writing". Every derived advisory carries `since` and `--health` prints the count, so staleness is visible. **A staging probe cannot answer this — measured, see below.** | the Guide's author |
| **ISSUES ×1** | `aeps-fingpay/activate` only. No script can settle it: it is under `/admin/`, which the probe refuses because calling it activates a real agent | owner |
| **Cron** | `deploy/local.crontab` and `deploy/com.eko.issuereply3.plist` are written and **installed nowhere**, deliberately. Since 2026-09-09 the pipeline *sends*, so installing one starts mailing partners unattended — an owner decision, and not a tidy-up | owner |

Q5 is closed: the corrected cURL preserves the Content-Type the partner sent,
per the standing rule that it never changes a value we did not call wrong.

### Q3: the staging probe answers nothing, and this is why

Worth recording so nobody runs it again expecting a result. All ten *Not
working* endpoints return `404 Endpoint not found` on staging — which looks like
confirmation until the control is run:

| Guide says | 404 on staging |
|---|---|
| **working** (17) | **14** |
| **not working** (10) | **10** |

Fourteen of the seventeen endpoints the Guide says *work* are equally absent.
A staging 404 means "not deployed to UAT" and carries no information about
production, which is what the Guide's table describes. Only
`bank-acc-verify-pennyless`, `fetch-pan` and `gst-basic` are reachable there at
all. The question needs the Guide's author, or a production probe — and a
production probe is live partner traffic, not a tidy-up.

### `/user/account/services` was probed, and the decision stands

Checked 2026-09-06; the dated finding is in that entry's `note` in
`config/guide_endpoints.json`. It answers HTTP 200 on every shape tried, so it
is **not down**. `service_code` is still accepted and still changes the answer,
so that bullet reads as current. The `user_code` bullet is untestable from here:
the reply is identical with the parameter present and absent, which is
consistent with the complaint and also the degenerate `No key for Response`
both times, so it proves nothing either way. Neither bullet states an outage, so
refusing the whole endpoint remains heavier than the evidence supports and
`reviewed: false` stays right.

**Staging's TLS certificate has expired.** Every probe run needs `--insecure`;
`curl` fails rc=60 and the server is otherwise alive (405 on the base path).
Not this project's bug, and worth telling whoever owns that box — a partner
testing against UAT hits the same wall and it reads as an outage.

---

## 3. OCR defects — G1, G2 and G3 are FIXED

**Fixed 2026-09-07.** Design at `~/.claude/plans/enchanted-sparking-duckling.md`;
all eight build steps landed. Measured against the 41 real transcriptions in
`data/ocr_cache/`, which is what every number below comes from and what
`scripts/ocr_calibrate.py` re-measures on demand.

The target was never 100% transcription — it is unreachable, because the errors
are lookalike glyphs (`I`/`l`, `O`/`0`, `S`/`5`) and the information is not in
the pixels: two screenshots of the *same* request gave signing secrets differing
in five characters, so at most one can be right and nothing in the image says
which. The target is **100% decision accuracy**: repair what comes from a closed
set, abstain on what cannot be verified, never accuse a partner on a misread.

| | what shipped |
|---|---|
| **G1** | The prompt asked for "an empty string" and the model complied *literally*, with the two quote characters — truthy, so `has_text` passed, `put()` cached it and the run log said `ok: true` on all 2,256 events. Now: a `NO_TEXT_FOUND` sentinel mapped to `failed_reason`; `looks_textless` in `app/evidence/text.py` shared by `OcrResult.has_text` and `ExtractionResult.has_text`; `put()` gated on `ok and has_text`; `"v": 2` in the payload, so the three poisoned files self-invalidate as misses with no manual eviction; the orchestrator degrades on ok-but-textless and logs `chars=`; and the non-OCR path returns a recorded skip instead of an empty success |
| **G2** | `ekoicici` was read as `ekoicilc`, `ekoicil`, `ekolicic`, `ekoicid` — 6 wrong of 17 sightings — which fired `URL.API_VERSION` **against the partner** for a URL they wrote correctly *and* reprinted the mangled prefix in the corrected cURL. Now: `app/evidence/repair.py` snaps the first path segment onto a known API name, called from `_fuse`, plus a second guard in `builder.py` for callers that supply no vocabulary |
| **G3** | A 31-character read of a 32-hex Developer Key failed the fingerprint check exactly as a wrong key does, so `_invalid` stamped **CONFIRMED** on "The developer key being used is incorrect." Now: `Evidence.ocr_only` (the only evidence is a screenshot), shape predicates on `CredentialSpec`, and an abstention where **both** hold. `ForeignCredentialRule` — which refuses the whole draft — abstains on an OCR-only pair, and `signature.py`'s `_malformed` routes through the existing `_unverifiable` |

### The measured effect

`scripts/ocr_calibrate.py`, read-only and offline, against the 41 cached entries:

| | |
|---|---|
| blank reads found | **3** of 41, all three now uncacheable |
| URLs snapped | **4** — every distinct misread in the cache |
| URLs abstained | **0** — the threshold is nowhere near a boundary on real input |
| URLs left alone | 9 already a known prefix, 25 carry no URL |
| credentials that now abstain | **5** — two 31-char Developer Keys, a 6-char one, two malformed signatures |

### Decisions worth not re-litigating

**The threshold is `d <= max(1, len(target)//4)` with a three-character shared
lead.** Two for `ekoicici`, one for `ekoapi`. All four real misreads are `d=2`
from `ekoicici` and `d>=3` from `ekoapi`, so no real input has ever had two
candidates. Bounded Levenshtein, **not `difflib`** — `SequenceMatcher.ratio()`
is not a metric and has drifted across CPython releases.

**The version is never snapped.** `v1`/`v3` is edit distance 1 and v1 and v2 are
live in production, so snapping it would destroy the exact advisory
`UrlApiVersionRule` exists to give.

**A near-tie always abstains, and that is how "never break a tie toward
production" is enforced.** `repair.py` is not told which prefix is the
production one, so it cannot prefer it. Breaking a tie that way would flip
`classify_environment` and hand a staging partner production's credentials.

**`known_prefixes` defaults to `()`, which means no repair.** Only the
orchestrator and `diagnose_file.py` supply the vocabulary, from the settings the
profiles already hold — so nothing in `app/evidence/` holds a second hardcoded
copy of the prefixes, which `scope.PRODUCTION_PATH_MARKERS` already is. Every
existing caller, the golden suite included, is unaffected.

**Ambiguity is computed on the canonical projection (R3).** A partner who typed
*and* screenshotted the same wrong URL previously agreed with themselves;
repairing only the OCR copy would make them disagree, cap the genuine fault to
LIKELY through R-04 and emit a spurious ask. Both sides are snapped for the
*comparison*; only the OCR copy is snapped for what flows on. It also removed a
pre-existing cap: a correct typed URL beside a misread one is no longer
ambiguous.

**`repairs` is a sibling of `set_aside_calls`, not a reuse.** One means
"evidence about a **different** call", the other "evidence about *this* call we
did not take at face value". Merged into `degradations` in `aggregation.py`, so
a repair is never silent — and abstentions are recorded there too, not just
snaps.

**`Evidence.ocr_only` does not overload `ambiguous`.** Its consumer copy says
"two values", and the two flags need near-opposite conditions: `ambiguous`
needs a competing candidate, `ocr_only` needs the absence of any.

**A shape gate is required beside the OCR flag.** On provenance alone this
would abstain on every screenshot ticket, which is most of the mailbox. Shapes
are declared for `developer_key`, `secret_key` and `secret_key_timestamp` only
— `user_code` is textual (`C7728001` is real) and `initiator_id` is a mobile
number, so a shape test on either would abstain on correct values.
`well_formed` is three-valued for that reason: "no shape declared" must not
read as "malformed".

**A misread key is never repaired, only abstained on.** Production holds
`sha256[:16]` fingerprints and 9-character edges; the real key never enters this
process.

### What the ground-truth harness is, and what it found

`tests/ocr_truth/` — file per case, intent asserted independently, modelled on
`tests/golden/`. Each case carries the hand-typed `truth` and the OCR `read`,
and the property is that **diagnosing the read produces the same findings as
diagnosing the truth**, permitting only a declared credential abstention.
Character error rate is printed (`pytest tests/ocr_truth -q -s`) and
deliberately not gated.

`scripts/ocr_truth.py` writes the `read` half from a real screenshot and leaves
`truth` empty for a person to type — a ground truth generated from the read it
checks is not a ground truth. It refuses to overwrite a case and refuses to run
in CI.

**It found a real gap on its first run**, recorded as a `known_limits`
declaration rather than papered over — and asserted to *still* fire, so a fix
cannot pass unnoticed:

**A base64-shaped misread of a `secret-key` is still accused at CONFIRMED.**
`I`/`l`, `O`/`0` and `S`/`5` are all legal base64 characters, so a misread
signature is still base64: it never reaches the malformed branch G3 guards, and
`SECRET_KEY_NOT_DERIVED` reports a mismatch. Shape cannot separate the two and
provenance alone must not — that would abstain on every screenshot ticket whose
signature is genuinely wrong, a real and common fault. The cost is bounded: a
misread signature *is* a mismatch on the wire, so "regenerate it" is not bad
advice, unlike the Developer Key case where the accusation sends a partner to
re-check a correct value. Fixing it needs something neither shape nor
provenance provides.

**A misread PAN is undetectable**, and is a case for the same reason. `S`/`5` in
`B5WPN9346P` passes everything because no PAN validator exists anywhere here,
and one built from shape alone would pass both spellings. The decisions match,
which is the good half — no false accusation either way — while the misread
itself is invisible. A PAN comes from no closed set we hold, so there is nothing
to snap it to.

### The operational cost of the cache version bump

`CACHE_VERSION = 2` invalidates **all 41** cached entries, not only the three
poisoned ones, and that is the design: the cache key is the image bytes alone,
so without a version a prompt change is inert on every image already
transcribed. The consequence is that the next live runs re-transcribe from
scratch against `OcrBudget(12)` and an 8000 TPM quota, so it takes several runs
to refill. One-off, and the alternative was a manual eviction nobody would
repeat after the next prompt change.

### Deliberately not doing

Image upscaling before OCR — the largest single win on raw fidelity, since
Postman URL bars render around 11px, but it needs Pillow and `pyproject.toml`
keeps `dependencies = []` on purpose. Consensus double-reads on credential
fields — 2× calls against an 8000 TPM budget and the 12-per-run `OcrBudget`.
Fuzzy-matching a misread developer key back to the real one — architecturally
impossible, see G3.

### Still not measured: whether the drafts were right

Unchanged by any of this, and the largest open gap in the project. 25 drafts
were created against the live mailbox between 1 and 6 September 2026, over 21
distinct threads, out of 60 threads processed — the other 35 were refused by
design (23 environment unknown, 9 production, 3 our end). **Nothing records
whether any of them was correct.** There is no `approved`, `reviewed` or
`was_correct` field anywhere; a human reads the draft in Gmail and that
judgement is never written back. The known-wrong ones were found by hand, which
is what §6 means by reading the drafted body. A real baseline needs those 21
threads replayed with `--no-state` and each body read against its ticket.

---

## 4. The corrected cURL is patched, not completed — H1, H2 and H3 FIXED

Found 2026-09-07 from a live ticket ("Error in payout api", Harish Sharma,
aadviktech, production `/user/payment/fund-transfer`). The draft named the
Developer Key as missing in its prose and the corrected command underneath it
carried no `developer_key` header at all. The owner's words were "most of the
time you generate wrong curl", and that turned out to understate it.

**Measured, on 12 documented production POST endpoints** — each fed a
ticket-shaped request (URL plus a partial body, no headers) and its corrected
command compared against what the bundle marks `required`:

| | corrected commands omitting a required field |
|---|---|
| before H1 | **12 / 12** |
| after H1 | 3 / 12 (all three are H2) |

Against the operator log the reach is the same: `AUTH.DEVELOPER_KEY` is the
most-fired rule in the project — **296 firings** — and it fired in **all 123
production drafts** ever created. Staging is unaffected, which is exactly why
nothing caught it; see "why the suite stayed green" below.

### The shared cause, which is neither H1 nor H2

`_apply_corrections` starts from the partner's parsed request and edits only
what a rule complained about. In 876 lines `builder.py` reads `context.endpoint`
twice — `is_multipart()` at the multipart branch and `params_in("query")` at the
query rebuild. It never calls `required_headers()` or `required_body_params()`.

**The command is only ever as complete as the diagnosis.** Nothing compares the
finished command against the contract the bundle already holds, so every gap in
the rule layer becomes a line that silently vanishes from a block headed
"Corrected request:" — and a partner runs that block. H1 and H2 are two
different ways of opening such a gap; H3 is the reason a third one would not be
noticed either.

### H1 — the builder's per-field ladder. FIXED

The absent-credential branch (production, where `expected_credential` holds the
Developer Key as a fingerprint and cannot reach the Authenticator Key at all)
answered with a hand-written `if` per field:

```python
if issue.field_name == "secret_key":            ... continue
if issue.field_name == "secret_key_timestamp":  ... continue
if issue.provided_value and looks_masked(...):  ...
continue          # developer_key, user_code, initiator_id fell out here
```

The two signature headers had been added one at a time as earlier tickets
surfaced them; anything without a case fell through the bare `continue`.

Replaced by `_marker_for_absent(field_name, key)`, which answers for **every**
entry in `_CREDENTIAL_LOCATIONS` and is written unconditionally, so a credential
added to that table later cannot be dropped. `secret_key` and
`secret_key_timestamp` keep instructions rather than placeholders (a signature
is derived per request, a timestamp is a clock reading); `user_code` keeps
`PRODUCTION_USER_CODE`, because Onboard User is where it comes from.

Pinned by `TestEveryAbsentCredentialReachesTheCorrectedCommand` in
`tests/unit/test_curl_and_draft.py`. Its middle test asserts the **whole set**
of AUTH findings reaches the command rather than naming `developer_key`: a test
naming only the reported field would have gone green on the old code exactly as
the existing suite did. All three fail against `cb05c17`.

### H2 — `user_code` is owned by nobody on production. FIXED 2026-10-07 (`815cd35`)

`auth_rule_owns()` reuses the AUTH rule's own `_status`; the body and query rules
skip a credential only where that rule will actually speak. One deviation from
the sketch below: a credential that is not partner-facing stays skipped, so no
payload rule can ask a partner for the key their signature is made from.

The remaining 3/12. Two rules each defer to the other, in comments, and neither
fires:

* `rules/authentication.py` returns `[]` on `NOT_APPLICABLE` — *"production's
  `user_code` comes back from the Onboard User API … Whether the field is
  present when an endpoint requires it is the payload rules' question."*
* `rules/payload.py` skips every name in `_CREDENTIAL_BODY_FIELDS` at all three
  sites — *"handled by the AUTH rules, so they are skipped here to avoid
  duplicate findings."*

So on production nothing reports `user_code` absent, and the builder has no
finding to place. It is documented `required` on 15 of the 101 endpoints;
`aeps-initiate-settlement`, `aeps-add-settlement-account` and
`aeps-fingpay-send-otp-kyc` are the three that show up in the table above.

**The fix**, in `payload.py`: skip a credential body field only when the AUTH
rule will actually speak for it, rather than whenever the name appears in
`_CREDENTIAL_BODY_FIELDS`.

```python
def _auth_rule_reports_it(context, name: str) -> bool:
    """Whether the AUTH rule for this credential will report its absence.

    The skip exists to avoid duplicate findings, not to create a hole: where the
    AUTH rule returns NOT_APPLICABLE the field has no owner at all.
    """
    spec = next((s for s in CREDENTIALS if name in s.body_names), None)
    if spec is None or not spec.partner_facing:
        return False
    provided, _location = context.credential(spec)
    expected = context.profile.expected_credential(spec.canonical)
    status = context.profile.strategy_for(spec.canonical).compare(provided, expected)
    return status is not ValidationStatus.NOT_APPLICABLE
```

Then at each of the three sites, `continue` only when that returns `True`. The
predicate cannot produce a duplicate finding, because it skips exactly when the
AUTH rule reports.

**Why it is not already done.** It changes what 15 endpoints say to a partner,
and `initiator_id` travels through the same set — on production that one *is*
read live from `ekocsp.CellNumber`, so its status is not `NOT_APPLICABLE` and it
must keep its existing owner. Wanted before merging: the golden suite re-run,
and one production replay per affected product read by eye.

### H3 — nothing checks the command against the contract. FIXED 2026-10-07 (`f7a2d5f`)

`_complete_from_contract` in `builder.py`, with all three hazards below closed in
the function itself, and the golden invariant in `tests/unit/test_command_contract.py`
(with the pass disabled it fails on `013_missing_payload`).

The durable fix, and the one that stops this being whack-a-mole. After
`_apply_corrections`, walk the endpoint's documented requirements and give a
visible placeholder to anything still absent:

```python
for header in endpoint.required_headers():
    if _header_value(headers, header.name) is None:
        _replace_header(headers, header.name, f"<your {header.name}>")
for param in endpoint.required_body_params():
    body.setdefault(param.name, PLACEHOLDER)
```

A missed rule then degrades to "a placeholder the partner fills in" instead of
"a line that silently disappears", and the bundle — not the set of rules that
happened to fire — becomes what the command is measured against.

**Three hazards, none of them optional.** `endpoint is None` must skip the pass
entirely: the live ticket that started this is exactly that case
(`/user/payment/fund-transfer` is in no bundle entry and no MCP listing), and
guessing a header set for an unknown endpoint is how a wrong "correction"
reaches a partner. Multipart endpoints must skip the `content-type` half —
`ContentTypeRule` already refuses to ask for it there because curl writes its
own boundary, and this pass must not undo that. And the pass may only **add**:
the standing rule that a corrected command never changes a value we did not call
wrong is what Q5 closed on, and a completion pass that overwrites is a
regression of it.

Worth doing in the same change: assert the invariant in the golden suite, so
every golden case with a resolved endpoint fails if its corrected command omits
a documented `required` field. That is the check whose absence let 12/12 pass.

### Why the suite stayed green

`samples/` is staging-heavy, and on staging `expected_credential` returns the
fixed UAT constants — so the fill-in path finds a value, writes it, and all nine
samples that produce a command produce the full four-header set. The broken path
is production, where we hold nothing printable. **123 of the 168 drafts ever
created are production**, against 43 staging.

1359 tests were green while every production command was wrong. When adding a
sample or a golden case for anything in this file, put it on the production
profile unless there is a reason not to.

### Re-running the measurement

The audit is not committed — it is twenty lines and it belongs in whatever
change closes H3, as a test rather than a script. To rebuild it: load
`EndpointRegistry` and the raw bundle, take the POST entries with no `{` in
their path, and for each one build a production context from
`make_prod_request(url=BASE+path, method="POST", body={"initiator_id": ...},
headers={})`, run `production_registry()` through `build_pair`, and compare the
rendered command against `required` headers and `in: body` `required` params.
Comparing against `HEAD` is what turns it from a list into a number.


---

## 5. Fixes the live daily-KYC reply asked for — I1 to I5, all FIXED 2026-10-07

Found on 2026-09-07 by reading one drafted body: thread `1a042690ec260cd0`
(Techglow Solutions, `user_code` 36855003, initiator 8000007607), draft
`r1180707417758835097`, run `9e87c9`. The endpoint is
`PUT /user/collection/aeps-fingpay/kyc/biometric/daily` on production, the
response is transaction status **1714**, and the partner's capture is a Mantra
MFS110 L1 with `errCode="0"` and `qScore="92"`. 18 issues, `source=llm`,
`guard=clean` — the log said `DRAFTED` and the body is wrong in five places.

None of these are OCR: the evidence arrived as pasted text, extraction was
clean, and every defect below is downstream of it. They are also all
**production**, which is §4's lesson repeating.

| | | |
|---|---|---|
| **I1** | `PAYLOAD.WADH`'s `_absent` arm is `CONFIRMED` on a capture that cannot carry the attribute | FIXED `21ed1e8` — absence is proof only where a `<Pid>`/`<Opts>`/`<PidOptions>` element is present; RD output is UNCONFIRMED. (C2 had already taken the daily-KYC endpoint out of the rule.) The AePS-team question below is still worth asking; the new wording is right under either answer |
| **I2** | The same reply demands `wadh` and calls `wadh` undocumented | FIXED `9a5429a` — `aggregation._drop_owned_undocumented` |
| **I3** | Twelve `PAYLOAD.UNDOCUMENTED_FIELD` findings on one call, at the weight of the real cause | FIXED `9a5429a` — more than three collapse into one `undocumented_fields` finding |
| **I4** | The corrected command contains the twelve fields the reply says are not documented | CLOSED by I2+I3, deliberately **not** by deleting the fields — they are now a LIKELY "confirm whether you need them", and removing them would change values we never called wrong |
| **I5** | A `CONFIGURATION`-authority finding about *our* missing config went out asking the partner to confirm it | FIXED `05578a6` — `CREDENTIAL_NOT_CONFIGURED`, `DiagnosisResult.partner_facing()`, guard `OPERATOR_PHRASES` |

### I1 — the Wadh rule is confidently wrong about real RD output

The reply's numbered fix #1 is *"The PID block does not contain a wadh
attribute"*, at `CONFIRMED`, with `MISSING` status. It is the `_absent` arm of
`WadhRule`, and on this ticket the regex is right that no `wadh=` appears in the
`piddata` — but the conclusion drawn from that is not supported.

**The two sources disagree, and the rule only knows one of them.**
`docs/API_Integration_Guide.txt` says to ensure the Wadh value *"is correctly
included in the piddata"*, which is where this rule came from. The capture
pasted on this thread is a real UIDAI RD response, and its shape is
`<PidData>` wrapping `<Resp>`, `<DeviceInfo>`, `<Skey>`, `<Hmac>` and `<Data>`
— no `wadh` anywhere. In the RD protocol `wadh` is an **input** to the capture
call, not a field of the response, so a PID block that omits it is the normal
case and not evidence of anything.

Why it was not caught: `samples/biometric_ekyc.eml` carries
`<Pid ts="…" ver="2.0" wadh="…" env="P">`, and that is the only PID shape the
suite has ever seen. It is synthetic. Every real capture that reaches this rule
takes the `_absent` branch, so a partner whose wadh is perfectly correct is told
at `CONFIRMED` that it is missing, as fix #1 — and on this endpoint that is the
one finding they will act on.

The fix is not to delete the rule; the wrong-value arm (`_wrong`) is still an
exact comparison and still worth having. It is to make **absence stop being
proof**. `_absent` should only keep `CONFIRMED` where the paste contains a place
the attribute could have been — a `<Pid …>` element, or an `<Opts …>` block from
the capture request — and otherwise degrade to the `_redacted` treatment the
module already writes for a withheld block: `UNCONFIRMED`, phrased as *could not
be checked*, with the literal value offered rather than demanded. The module's
own docstring already argues exactly this for redactions ("reporting a missing
Wadh against a redaction would be confidently wrong about a deliberate act");
the same argument covers a capture that structurally cannot echo it.

Two things this needs that no patch supplies: a **real** RD capture pinned as a
fixture beside the synthetic one, and confirmation from the AePS team on which
of the two sources is right — because if the Guide is right and the RD service
is expected to echo it, the honest finding is still `UNCONFIRMED` and the
sentence still has to change.

### I2 — `wadh` is demanded and dismissed in the same reply

Fix #1 says *"Please use: E0jzJ/P8UopUHAieZn8CKqS4WPMi5ZSYXgfnlfkWjrc="*. Eleven
lines later, under *"could not be verified — could you please confirm them on
your end?"*, the same reply says *"wadh — wadh is not one of the parameters
documented for this endpoint."* The partner sent `wadh` as a top-level body
field, with **exactly** the value fix #1 asks for.

`PAYLOAD.UNDOCUMENTED_FIELD` walks `context.request.body` against
`endpoint.params` and knows nothing about what other rules claim. It already
carries one exclusion list, `_CREDENTIAL_BODY_FIELDS`, for the same reason. The
fix is the general form of that list: a field named by any other fired issue is
owned, and must not also be reported as undocumented. Computing it needs the
issue set, so this is an engine-level filter rather than a change inside the
rule — which is the right place for it, because the rule cannot see its
siblings.

### I3 — twelve findings, all the same weight as the cause

The reply lists `account`, `address_as_per_proof`, `devicenumber`, `email`,
`ifsc`, `mobile`, `modelname`, `office_address`, `pan_number`, `service_code`,
`shop_type`, `user_id` and `wadh` — one bullet each, one `LIKELY` issue each.
The partner is reusing their onboarding payload for a KYC call, which is worth
one sentence, and instead it is thirteen bullets that bury a two-line diagnosis.

It is also re-opening settled ground. `modelname: MANTRA` is on that list, and
`payload.py`'s own comment records `MANTRA` as a value this repository already
decided not to "fix"; `address_as_per_proof` is on it, and the recorded fault in
that object was `state_id` carrying a name rather than an id — a real finding
this list does not make and drowns.

The fix is a collapse: past a small threshold, one issue naming the fields,
phrased as *these are not in the documented parameter set for this endpoint;
confirm whether your integration needs them*. One `field_name` for the group
means `_dedupe`'s `(rule_id, field)` key holds, and the count stops driving the
reply's shape.

### I4 — the corrected command contradicts the reply above it

The command under *"Corrected request"* contains all twelve of those fields,
verbatim, including the `wadh` the reply calls undocumented. Either they belong
in a corrected command or they do not, and the reply takes both positions on one
screen.

This is H3's invariant from the other side. H3 asks whether the command contains
everything the contract **requires**; this asks whether it contains anything the
same diagnosis has just called wrong. Both are checks of the command against
what the reply says, and both belong in the completion pass §4 specifies —
subject to the standing rule it closes on, that the pass may only add and may
never change a value we did not call wrong. Dropping a field the reply itself
flags is not changing a value; leaving it in is asserting it.

Worth noting while the command is being looked at: it echoed the agent's PAN,
IFSC, bank account number, mobile, email address and residential address back
out, because the builder copies through body fields it did not flag. It goes to
the partner who sent it, so it is not a disclosure — but nothing in the redaction
guard ever looks at a body value it did not itself flag, and that is worth
knowing before an endpoint appears whose body carries something we should not
repeat.

### I5 — our own missing configuration, sent to the partner to confirm

Last bullet of the partner-facing unverified list:

> Developer Key — No expected developer key is configured for production, so it
> could not be checked.

That sentence is about this deployment, it is quoted verbatim in
`app/config/environments.py`'s `credential_authority` docstring as the example
of a finding that must not be stamped `VERIFIED`, and it left the building under
a heading that asks the partner to confirm it. `credential_authority` was
widened so the label could be false; nothing downstream then acts on the false
label.

`CONFIGURATION` authority means *we hold no expectation to compare against*.
That is an operator fact. It belongs in the run log, next to the `verified` line
that already reports what was checked, and it must never reach a partner-facing
section — not as a fault, and least of all as a request. The filter is one
predicate and the drafter is the only place that needs it.

One wrinkle in fixing it: the *"could not be verified from the details shared"*
heading is not in `templates.py`. It is the model's own prose over the findings
handed to it, so dropping the finding from the drafter's input is the fix, and a
`guard.py` assertion is what keeps it out — filtering the input alone leaves the
next model free to reconstruct it from anything similar that remains.

### Why the suite is green on all five

No sample exercises this shape. `samples/biometric_ekyc.eml` is the nearest and
it differs in the three ways that matter: its PID block carries `wadh` inline
(so I1 never fires), its body has three undocumented fields rather than twelve
(so I3 stays invisible), and it resolves the non-daily `kyc/biometric` endpoint
rather than `kyc/biometric/daily`. The first sample to add for this section is a
production one built from this thread's payload, with the real capture shape —
and per §4, on the production profile.

---

## 6. Verification

```bash
.venv/bin/python -m pytest -q                              # 1710, all offline
.venv/bin/ruff check app tests scripts
.venv/bin/python scripts/run_pipeline.py --health          # both reviewed counts, docs version
.venv/bin/python scripts/run_pipeline.py --inbox samples --no-state   # 11 threads, no Gmail
.venv/bin/python scripts/diagnose_file.py samples/<x>      # full detail
for s in 0 1 12345; do PYTHONHASHSEED=$s .venv/bin/python -m pytest tests/golden -q; done
```

`--no-state` matters when re-running a replay: the idempotency fingerprint
covers the request, the docs version and `RULES_VERSION`, and none of those
moves when a *rule* changes — so an unchanged docs version makes a second run
report `skipped_duplicate` for every thread and look like a regression.

**Read the drafted body, not the run log.** Every phase has produced at least
one fault the log reported as `DRAFTED` and the body showed to be wrong. Phase
29 produced three.

`samples/bulk_audit_three_calls.txt` is the one to read for D2. It is the only
sample that exercises the multi-call path, and it is deliberately the *whole*
shape rather than three tidy commands: call 1 is a `postman request '<url>'`
paste with no method (D1), call 2 answers `RESPONSE : 204 - NO CONTENT` on an
endpoint whose documentation promises a body (E3/E5), and each response is a
bare JSON block pasted under its own heading — which is the evidence that used
to merge into whichever call won `primary_key`.

**What to look for when reading it.** Three sections, each with its own
corrected command; the credential findings stated **once** above them rather
than repeated three times; and `status 97` / `invalid_params: initiator_id`
under call 1 and nowhere else. If that response ever appears under call 3, the
sectioning has regressed to the live failure this phase was built for.

The behaviour is pinned offline in `tests/unit/test_multi_call.py`, including at
the pipeline level. What the sample adds is a *readable* one, on the production
profile, that a person replays and reads rather than asserts on.
