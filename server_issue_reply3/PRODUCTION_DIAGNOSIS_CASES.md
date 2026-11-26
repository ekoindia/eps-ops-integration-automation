# Production diagnosis cases

Every production case this system can answer, what evidence each needs, and what
it refuses to say. One entry per case, in the order the rules run.

**How to read the `Basis` line.** It says where the expectation comes from, and
it is the difference between a fact and an assumption:

| Basis | Meaning |
|---|---|
| `DOCUMENTED` | Published EPS documentation — a page a partner can be linked to. |
| `GUIDE` | `docs/API_Integration_Guide.txt`, Eko's own Production guide. Authoritative, but not a link we can hand out. |
| `VERIFIED` | Reproduced from `server_creds_share`, which runs in production today. |
| `BUSINESS_RULE` | True in production and written down nowhere public. |
| `UNRESOLVED` | Nothing settles it. Reported as needing a human; **never** turned into a rule. |

Since Phase 24 these are the actual `RuleAuthority` members, not just a vocabulary this
document uses. They used to be three — so a `GUIDE` fact was stamped `BUSINESS_RULE`
("written down nowhere", which the Guide contradicts) and a `VERIFIED` one was stamped
`CONFIGURATION`, as though a live `ekocsp` lookup were a `.env` value.
`tests/unit/test_authority.py` holds the table; a new rule fails until it is in it.

Two constants behind the whole document:

- **Production base URL** — `https://api.eko.in:25002/ekoicici/v3` (`GUIDE`). The
  published bundle omits the port, and the finding now says `GUIDE` rather than
  `BUSINESS_RULE`: the Guide states it in all four title blocks and every sample cURL,
  so it *is* written down, just not on a page we can link a partner to. Staging's
  25004 really is written down nowhere and stays `BUSINESS_RULE`.
- **Signing** — `secret-key = base64(HMAC-SHA256(timestamp, base64(access_key)))`
  (`DOCUMENTED`), verified against the published test vector in
  `tests/unit/test_signing.py` before anything was built on it.

---

## A. Partner identity

Production credentials are per partner, so nothing below section A means
anything until section A succeeds. All four outcomes come from
`app/partners/resolver.py` and are reported by `PARTNER.RESOLUTION`.

### PROD-A1 · Partner identified

| | |
|---|---|
| **Partner reports** | anything |
| **Evidence** | a labelled Eko code in the thread, **or** a `developer_key` whose fingerprint is in the provisioning ledger, **or** an `initiator_id` in the partner store |
| **How obtained** | the whole thread — every inbound message and every attachment's text, never only the latest mail |
| **Validation** | all signals gathered, then intersected. One surviving candidate wins |
| **Result** | `PARTNER_IDENTIFIED` |
| **Basis** | `VERIFIED` — the CSP-code shapes are the ones `server_creds_share`'s parser already handles |
| **Security** | the resolved partner's Authenticator Key never leaves the profile |
| **Tests** | `test_partners.py::TestResolve` |

The sender's email address is deliberately **not** a signal. Nothing in the
verified pipeline maps an address to a CSP code, and inventing that mapping
would be the guess this module exists to avoid.

### PROD-A2 · No identifier at all

| | |
|---|---|
| **Partner reports** | "production is failing, please check" |
| **Missing** | named individually — the Eko code, the `developer_key`, the `initiator_id`, whichever were absent |
| **Result** | `PARTNER_NOT_IDENTIFIED`, `UNCONFIRMED` |
| **Reply** | asks only for what is actually absent |
| **Note** | **does not suppress anything.** URL, port, version, endpoint, method, header, payload and response rules all still run. A nameless partner still gets every provable answer |

### PROD-A3 · A code we cannot look up

| | |
|---|---|
| **Result** | `PARTNER_NOT_FOUND` |
| **Reply** | asks them to confirm the code; **never** says it is invalid |
| **Why** | a partner onboarded before the store existed is legitimately absent from it. A false accusation costs far more than a confirmation request |

### PROD-A4 · Two identifiers, two partners

| | |
|---|---|
| **Result** | `MULTIPLE_PARTNERS_MATCHED` |
| **Reply** | states how many matched; **never names the other partners' codes** — they are not this partner's business |
| **Why it exists** | `ekocsp.CellNumber` is not unique, and a thread can name partner A while carrying partner B's key. First-hit ordering would resolve that silently and wrongly |

---

## B. Credentials

### PROD-B1 · Wrong `developer_key`

| | |
|---|---|
| **Partner reports** | `403`, or "authentication failed" |
| **Evidence** | the `developer_key` header; an identified partner |
| **Validation** | `sha256(key)[:16]` against `requests.user_key_fingerprint` in `server_creds_share/state/provisioning.sqlite3`, opened read-only. A *redacted* key (`443a5****8622`) is judged instead against the key's visible ends, harvested from 3scale and cached — a hash cannot be compared against a prefix |
| **Result** | `WRONG_DEVELOPER_KEY`, `INVALID`, `CONFIRMED` |
| **Reply** | names the field and echoes **their** value masked (`ffff…fffff`) so they know which key went out; points at their onboarding mail |
| **Basis** | `VERIFIED` — the fingerprint algorithm is `server_creds_share/state.py:287`, and the finding is stamped `VERIFIED` (it was `CONFIGURATION`) |
| **Security** | the correct key is never held, so it cannot be disclosed. Fingerprints are used only for the 32-hex Developer Key, never for an `initiator_id` — the repo's own `CLAUDE.md` records that an unsalted fingerprint of a 10-digit mobile is brute-forceable |
| **No fingerprint stored** | `UNCONFIRMED`, never `INVALID` |

### PROD-B2 · Wrong `initiator_id`

| | |
|---|---|
| **Source of truth** | `ekocsp.CellNumber`, read live over the SSH tunnel (`VERIFIED`, and the finding says so — it was `CONFIGURATION`) |
| **Result** | `WRONG_INITIATOR_ID`, `CONFIRMED` |
| **Reply** | **states the correct value in full.** It is the partner's own mobile number, which they send in every request — not a secret |
| **Matching** | formatting-insensitive: `+91 98765 43210` and `9876543210` are one value |

### PROD-B3 · `user_code` — not a credential here

| | |
|---|---|
| **Basis** | `GUIDE` — "the response returns a `user_code` that must be used in all subsequent APIs for that network" |
| **Result** | `NOT_APPLICABLE`, recorded and never reported |
| **Why** | it is issued per network by the Onboard User API, so there is no per-partner constant to compare. Any comparison would be invented |
| **Still checked** | whether it is *present* when an endpoint documents it as required — that is `PAYLOAD.REQUIRED_FIELD`, answered from the documentation |

### PROD-B4 · Masked credential

| | |
|---|---|
| **Evidence** | `becb****40567`, `d2fe....7dcf`, `abcdXXXX1234` |
| **Result** | `UNCONFIRMED`, never `INVALID` |
| **Why** | they redacted it on purpose. Reporting a redaction as a wrong credential is confidently wrong about a deliberate act |

### PROD-B5 · Authenticator Key sent in the request

| | |
|---|---|
| **Evidence** | the key we hold for this partner appearing in any header, body field or raw body — **except** `secret-key`, which PROD-C1 owns |
| **Result** | `AUTH_KEY_EXPOSED`, `CONFIRMED` |
| **Reply** | tells them to remove it; **never quotes it back** |
| **Matching** | exact only. A "looks like a UUID" heuristic would fire on ordinary requests and teach people to ignore the finding |

---

### PROD-B7 · Sandbox credentials on a production call

The most common way a partner's first production call fails, and until 2026-09-07
nothing could say so. Every other credential rule asks *does this match what we
expect?* — and for an unidentified production partner the answer is "we hold
nothing to compare against", so a request built entirely from UAT keys produced a
reply full of "could not be checked" and a corrected command reprinting those same
sandbox keys.

| | |
|---|---|
| **Validation** | `AUTH.SANDBOX_CREDENTIAL` — a production request whose credential is an exact match for a staging constant |
| **Answerable without identifying the partner** | staging credentials are fixed constants shared by every UAT partner, so an exact match is proof of *provenance*. The same property rung 4 of the environment ladder already relies on |
| **Result** | `CONFIRMED`. The value is ours, we know which environment we issued it for, and the request went to the other one — nothing about the partner's identity can change that |
| **Corroborated in the wild** | the partner's own screenshot carried the API's 403 body, *"Kindly use your production key"* |
| **Tests** | `tests/unit/test_sandbox_credentials.py`, golden `prod_030_sandbox_credentials_on_production` |

---

## C. Signature and timestamp

The strongest verdicts in the system: recomputed, clock-free, no stored value.

### PROD-C1 · Authenticator Key pasted as the signature

| | |
|---|---|
| **Partner reports** | `403` |
| **Evidence** | `secret-key` equals the Authenticator Key, or its base64 |
| **Result** | `SECRET_KEY_IS_AUTH_KEY`, `CONFIRMED` |
| **Reply** | "that value is the input used to generate the secret-key; it is never sent as a header" |
| **Basis** | `VERIFIED` — a real observed failure (Cetas Tech, 27–31 Aug), recorded in `server_issue_reply2/diagnosis/staging_foundation.py` |
| **Why its own code** | this partner has not implemented signing at all. A mismatch means their implementation has a bug. Completely different next actions |
| **Checked first**, before the derivation rule |

### PROD-C2 · Signature does not match

| | |
|---|---|
| **Validation** | recompute from the Authenticator Key and **their own** `secret-key-timestamp`, compare in constant time |
| **Result** | `SECRET_KEY_NOT_DERIVED`, `CONFIRMED` |
| **Basis** | `DOCUMENTED` |
| **Reply** | names the timestamp used, and links the auth guide. **Never contains a working signature** |

### PROD-C3 · Signed with a different timestamp than the one sent

Same code as PROD-C2 — the derivation is against the header they sent, so a
signature generated from any other clock reading fails it. Called out separately
because it is the commonest signing bug and its fix is "generate both together".

### PROD-C4 · `secret-key` not base64

| | |
|---|---|
| **Result** | `SECRET_KEY_MALFORMED`, `CONFIRMED` |
| **Why separate** | a hex string or a UUID cannot be a signature of anything; saying so beats reporting a mismatch against a value we computed |

### PROD-C5 · Malformed timestamp

| | |
|---|---|
| **Validation** | 10–16 digits |
| **Result** | `TIMESTAMP_MALFORMED`, `CONFIRMED` |
| **Note** | this **stops** the signature check — there is no message to sign, and inventing one would compute a signature for a request nobody sent. Reported as "could not verify", not as a mismatch |

### PROD-C6 · Stale or future timestamp

| | |
|---|---|
| **Anchor** | the **carrying email's** timestamp, never the wall clock |
| **Tolerance** | 24 hours (`TIMESTAMP_TOLERANCE_MS`) |
| **Result** | `TIMESTAMP_STALE`, `LIKELY` — never `CONFIRMED` |
| **Basis** | `BUSINESS_RULE` |
| **Why soft** | a ticket arrives hours or days after the request. Measured against *our* clock, every production ticket would read as stale — wrong on every ticket, and therefore ignored within a week. Even against the email, a partner pasting yesterday's failure is ordinary |
| **Independence** | the signature is still checked against a stale timestamp. "Your signature maths is wrong" and "your clock is off" are separately actionable |
| **No message time** | reported as `TIMESTAMP_FRESHNESS_UNMEASURED`, `UNCONFIRMED`. An absent anchor is not evidence of a stale value — **and not evidence of a fresh one either.** This used to be total silence: nothing in the findings, `VALID` on the check record, nothing in `missing_information`, so a reviewer could not tell "fresh" from "never looked". It renders in the "could not verify" list, never as a fault |

---

## D. URL, endpoint and method

Shared with staging; only the differences are listed.

### PROD-D1 · Missing or wrong port

| | |
|---|---|
| **Expected** | `25002` |
| **Basis** | `GUIDE` — the Guide states it in all four title blocks and every sample cURL in it carries it; the published bundle omits it. Staging's `25004` is written down nowhere and stays `BUSINESS_RULE` |
| **Result** | `WRONG_PORT`, `CONFIRMED` |

### PROD-D2 · v1 or v2 rather than v3

| | |
|---|---|
| **Result** | `WRONG_API_VERSION`, **`LIKELY`**, authority `BUSINESS_RULE` |
| **Reply** | "earlier versions remain available, so this is not necessarily the cause" |
| **Why soft** | the support corpus carries live production traffic on `/ekoicici/v1/aeps/…` and `/ekoicici/v2/aeps/dailyKyc`. Calling those wrong would be confidently incorrect about a request that works |
| **Contrast** | on staging the same finding is `CONFIRMED` — one version is served there |

### PROD-D3 · Wrong host · PROD-D4 · Unknown endpoint · PROD-D5 · Wrong method

Unchanged from staging. An unknown endpoint is `UNCONFIRMED`, never wrong: the
registry is a snapshot of published documentation and may be incomplete.

---

## E. Headers and payload

`PROD-E1` missing required header · `PROD-E2` wrong `Content-Type` ·
`PROD-E3` missing required **body** field · `PROD-E4` documented constraint
violated · `PROD-E6` missing required **query** parameter · `PROD-E7` a path
placeholder left unsubstituted · `PROD-E8` an undocumented field, as a question ·
`PROD-E10` a field the documentation requires for **one operator only** ·
`PROD-E11` a parameter set another call decides ·
`PROD-E12` a documented *shape* that does not match · `PROD-E13` a lookup id
carrying the label it stands for.

Two more sit below with their own sections, because each closes a conflict this
document had left open: `PROD-E5` the PID block's `wadh`, and `PROD-E9` a
plaintext Aadhaar where the endpoint documents ciphertext. Section **I** holds
the four cases where the answer is not in the documentation at all.

### PROD-E12 · A documented shape that does not match

| | |
|---|---|
| **Validation** | `PAYLOAD.FIELD_SHAPE`, reading **reviewed** entries only from `config/field_expectations.json`. Three shapes: `digits` (exactly N, where the docs state N *and* the example is all digits), `length` (exactly N, where the docs say exactly), `latlong` |
| **Basis** | `DOCUMENTED` — and never a shape the documentation did not state |
| **Not this rule** | a stated *maximum* is `PROD-E4` / `PAYLOAD.CONSTRAINT`; a field the partner never sent is `PROD-E3`, reported once; a lookup id is `PROD-E13`, because that rule can also hand over the call that supplies the value |
| **Tests** | `tests/unit/test_field_expectations.py`, golden `prod_025`, `prod_026` |

### PROD-E13 · A lookup id carrying a name

A partner sends `state_id: "Karnataka"` where the endpoint documents an id.

| | |
|---|---|
| **Result** | `PAYLOAD.LOOKUP_ID`, `DOCUMENTED` |
| **Says only that it is not an id** | never what the right id is. We do not hold the lookup tables, and a guessed state code in a support reply is worse than telling the partner where to fetch it |
| **Tests** | golden `prod_027`; `prod_028` is the neighbouring case, a path template still carrying `{user_code}` |

### PROD-E10 · A conditional field — `district_discome` on operator 190

`district_discome` is `required: false` **and** the documentation says
*"Required for **operator 190 (UPPCL) only** — resolve it via the District
Discome endpoint."* Both statements are true, so `PROD-E6` correctly says
nothing, and a UPPCL bill fetch missing the one field UPPCL needs got a
diagnosis listing everything that was already right.

| | |
|---|---|
| **Validation** | the request names an operator, and a documented parameter says it is required for exactly that operator, and it is absent |
| **Result** | `MISSING_CONDITIONAL_FIELD`, `MISSING`, `CONFIRMED`, plus the District Discome call as a `prerequisite_command` |
| **Basis** | `DOCUMENTATION`. The operator number is read out of the description; the endpoint that resolves the value is joined **structurally** — the documented path carrying that number whose last segment is the field name with underscores as hyphens |
| **Not a table** | a hand-kept list of conditional fields is a second place to forget, the same reason `parameters_vary` is derived. If the wording changes this finds nothing and falls silent, which is the right way to be wrong |
| **Tests** | `tests/unit/test_rules_sequence.py::TestTheOperatorConditional`, golden `prod_018` |

### PROD-E11 · The parameter set another call decides

`bbps-fetch-bill` and `bbps-pay-bill` both state *"Parameters vary by
operator"*, and the bundle records it as `parameters_vary`. It was read by
exactly one thing — a guard stopping `PROD-E8` firing on a field the operator
legitimately requires — so nothing ever said the positive half out loud, and the
single most common BBPS ticket there is (*"it works for this biller and fails
for that one, same code, same credentials"*) was answered with findings about
the eight parameters the bundle **can** enumerate, none of which differ between
the two billers.

| | |
|---|---|
| **Requires a documented failure** | otherwise it fires on every successful bill fetch, telling partners to look up parameters for a call that worked |
| **Names no parameter** | we do not hold the per-operator table. The finding is that the set is *unestablished* for this operator; the fix is the call that establishes it |
| **Reports the operator, not the code** | `RESPONSE.TRANSACTION_STATUS` owns the code |
| **Tests** | golden `prod_017` |

`PROD-E6` and `PROD-E7` exist because the endpoint registry used to discard
every parameter that was not `in: body`, which cost **98 required parameters
across 59 of the 101 endpoints**: all 45 path parameters and all 88 query
parameters. Every one of the 30 GET endpoints was therefore unvalidatable on
the payload side. `bbps-fetch-bill` documents eight required parameters and
*all eight* are query parameters, so the live APEX TRADING ticket — three sent,
five missing — was told about none of them.

`PROD-E8` is `LIKELY` and never `CONFIRMED`. The published bundle is
demonstrably incomplete, so "not a documented parameter" is a statement about
our snapshot rather than about the request; and it is silent entirely where the
documentation says the set is open, which BBPS bill-fetch and pay both do.

All `DOCUMENTED`, all unchanged from staging, all read from the endpoint
registry — with one exception, now implemented rather than merely noted.

`PROD-E2` judges Content-Type against an **accepted set**, not one value. The
bundle declares `application/json`, `required: true`, on 100 of its 101
endpoints; the Guide says production takes `application/x-www-form-urlencoded`
**or** `application/json` — "can use any of the both" — and every form-bearing
sample cURL in it is form-encoded. So a production form-encoded request reports
**nothing**, where it used to report `INVALID`/`CONFIRMED` and tell a partner
the notation Eko's own guide teaches them was wrong. `multipart/form-data`
stays alone on the one endpoint that documents it: a JSON body cannot carry a
file part. On staging the same request is `LIKELY`, not `CONFIRMED` — nothing
documents UAT either way, and one cURL would settle it.

---

## F. Response corroboration

A status code **corroborates**; it never originates a cause. Confidence is
raised only where an independent rule already proved a matching field.

| Code | Meaning | Corroborates | Basis |
|---|---|---|---|
| `403` | incorrect secret-key or timestamp | `secret_key`, `secret_key_timestamp` | `DOCUMENTED` |
| `404` | wrong request URL | `host`, `port`, `api_version`, `endpoint`, `url` | `DOCUMENTED` |
| `405` | incorrect HTTP method | `http_method` | `DOCUMENTED` |
| `415` | wrong Content-Type | `content-type` | `DOCUMENTED` |
| `500` | connectivity or URL misconfiguration | `host`, `port`, `url` | `DOCUMENTED` |
| `319` | Invalid Sender/Initiator | `initiator_id` | `GUIDE` |
| `1297` | This user does not exist | `user_code` | `GUIDE` |
| `97` | Please provide the value of the field | `initiator_id`, `user_code` | `GUIDE` |
| `346` | Agent not allowed to this transaction | *nothing* | `GUIDE` |
| `461` | Failed! Please try after some time | *nothing* | `GUIDE` |

The last two corroborate nothing deliberately. `461` appears in the Guide with
half a dozen different causes — the real one is in `invalid_params` — and
connecting it to any single field would dress a guess up as a confirmed finding.

The bottom five are in `config/production_status_codes.json` because the
published bundle carries only ten transaction codes and none of these. That file
is short-lived: when a code reaches the bundle, delete it from there.

---

## G. Access

### PROD-G1 · IP not on the allowlist

| | |
|---|---|
| **Partner reports** | `403 Forbidden`, often with a JBossWeb error page pasted in |
| **Evidence** | HTTP 403 **and** a gateway-shaped body — HTML, "Error report", "Forbidden" — **and no parsed API body** |
| **Result** | `IP_NOT_WHITELISTED`, `LIKELY` |
| **Basis** | `BUSINESS_RULE` — production accounts carry 3scale Referrer Filters, set from the `Indian IP` line of the onboarding mail |
| **Reply** | names the candidate cause and asks for their calling IP |
| **Why never confirmed** | we cannot read the account's Referrer Filters — that needs 3scale, which this project does not reach. Staying silent instead would send the partner to re-check credentials that are provably fine |
| **Frequency** | the eighth largest cluster in the support corpus, 39 Q&A pairs |
| **Not this rule** | a 403 with a parsed API body is a credential answer, owned by the response rules. One symptom, one owner |

---

## H. Refusals and unresolved

### PROD-H1 · Environment could not be established

Neither a known staging nor a known production host. Every finding that does not
depend on the environment is still reported; no credential **value** is quoted;
no reply is sent.

### PROD-H2 · Environment / profile mismatch

Refused outright with `OUT_OF_SCOPE_ENVIRONMENT`. Judging a live request by UAT
constants would tell a production partner to switch to staging credentials.

### PROD-H3 · A problem on our side

`refused_our_end`, standing owner rule. Beats every other finding in the same
reply. `--allow-our-end` is a deliberate human override.

### PROD-E9 · Aadhaar RSA encryption — **no longer `UNRESOLVED`**

**Was filed as `UNRESOLVED`, and half of it should not have been.** The
unresolvable half is verifying a partner's *ciphertext*, and that is still
untouched. The resolvable half is the opposite case, and the published bundle
states it per endpoint: a field whose description reads *"RSA-encrypted,
Base64-encoded"* carrying twelve plain digits is provably not encrypted.

| | |
|---|---|
| **Partner reports** | `status: 97`, "invalid Aadhaar encryption", or a 461 that names nothing |
| **Evidence** | the `aadhar` value, and the **endpoint's own** description of that field |
| **Validation** | fires only where the description says RSA/Base64, and only on exactly twelve digits |
| **Result** | `AADHAAR_NOT_ENCRYPTED`, `INVALID`, `CONFIRMED` |
| **Basis** | `DOCUMENTATION` — the bundle's own per-endpoint description |
| **Masked** | `UNCONFIRMED`. A redaction is neither twelve digits nor ciphertext, so the honest answer is that we could not tell — the same answer a masked `secret-key` gets, and for the same reason |
| **Ciphertext** | **nothing.** "That does not look encrypted to me" about a base64 blob is an invented finding, and no rule here produces one |
| **Never quoted** | the value is a customer's national identity number. `provided_value` and `expected_value` are empty, the corrected cURL substitutes `<the RSA-encrypted, Base64-encoded Aadhaar>`, and a test asserts the digits appear nowhere in the serialised result or the drafted body |
| **Tests** | `tests/unit/test_rules_sequence.py::TestAadhaarEncryption`, golden `prod_019` |

**The endpoint decides, and it decides from its own description — this is
conflict C6 and the reason it is now closed.** `activate-aeps-fingpay` and the
DMT and PPI OTP calls document `aadhar` as *"12-digit Aadhaar number"*, and a
plain number there is **correct**: the Guide's own worked sample sends one. Six
AePS eKYC and transaction calls document ciphertext. Reading the description is
what makes "never fire on activate" true by construction, rather than true
because somebody is maintaining a list of slugs correctly.

### PROD-E5 · Wrong or missing `wadh` in the PID block

**Was filed as `UNRESOLVED` and that was wrong.** The Guide states a fixed value
and then names it as the fix for the exact failure reason partners report, which
makes it an exact string comparison rather than a judgement.

| | |
|---|---|
| **Partner reports** | `"Authentication Failed. Invalid Biometric data."`, status `461` or `1714` |
| **Evidence** | the `wadh` attribute of the `piddata` PID block |
| **Validation** | exact match against `E0jzJ/P8UopUHAieZn8CKqS4WPMi5ZSYXgfnlfkWjrc=` |
| **Result** | `WRONG_WADH`, `CONFIRMED` — or `MISSING` when the PID block has no `wadh` at all |
| **Basis** | `GUIDE` — stated twice, §3.1's note and the DMT guide's eKYC section, with §5.4 naming it as the cause of that failure reason |
| **Reply** | **states the value in full.** It is published — the bundle states it in the description of `aeps-fingpay-biometric-ekyc`, and the Integration Guide stated it too before that document was deleted — so quoting it back is the answer, not a disclosure |
| **Redacted PID** | `UNCONFIRMED`. A partner who abbreviated their capture has not made a mistake, and reporting a missing `wadh` against a redaction is the masked-credential trap in a new place |
| **Tests** | `tests/unit/test_biometric.py` |

Deliberately not parsed as XML: a regex for one attribute is honest about what
it knows, while an XML parse would imply we validate the capture, which we
cannot. Applies on staging too — the PID requirement is about the capture, not
the environment.

### PROD-F2 · A documented next step — the sequencing graph

31 of the bundle's response types carry a documented `next` slug, and all of it
was loaded and read by nothing.

| | |
|---|---|
| **Partner reports** | a response code, pasted. `1297` on activate; `308` on Get Sender; `208` on Pay Bill |
| **Evidence** | the code, and the endpoint's own `responseTypes[].next` |
| **Validation** | the code is documented, is **not** the endpoint's success id or an informational state, and its `next` names a different endpoint that resolves |
| **Result** | `PREREQUISITE_NOT_MET`, `INVALID`, `CONFIRMED`, plus a runnable `prerequisite_command` |
| **Basis** | `DOCUMENTATION`. We are not inferring a workflow from what the partner sent; we are quoting the endpoint's own answer to the code it returned |
| **Requires a response** | always. "The partner skipped a step" is not detectable from a request alone, and a rule that guessed would tell partners to re-run calls that had already succeeded |
| **Never the code** | `RESPONSE.TRANSACTION_STATUS` owns the number and its meaning. This finding states the *call to make*, which that rule cannot |
| **Tests** | `tests/unit/test_rules_sequence.py::TestSequencing`, golden `prod_020` |

### PROD-B6 · A second partner's Developer Key in the thread

| | |
|---|---|
| **Evidence** | the evidence index's `ambiguous` flag on `developer_key` — two values in one thread |
| **Result** | `FOREIGN_CREDENTIAL_PRESENT`, `UNCONFIRMED`, `LIKELY`, and **no draft** (`refused_foreign_credential`) |
| **Basis** | `VERIFIED` — the fingerprint from `server_creds_share`'s ledger is what establishes that a value is not this partner's |
| **Not** a wrong key | one key that does not match is `AUTH.DEVELOPER_KEY`'s finding. A partner who mistypes their own key has one problem and it is not this one |
| **Never quoted, never attributed** | one of the two may be another partner's live production key. The count is not even stated; the finding says "more than one" |
| **Why no draft** | if the second key is theirs from another environment they need one answer, and if it is somebody else's they need the opposite. An automated reply cannot tell those apart, and confirming a foreign key as valid cannot be taken back |

### PROD-H5 · The rest of the device / RD service failures — `UNRESOLVED`

`461` with a `data.reason` naming a Mantra or Morpho RD version, or an L0 device
where L1 is required. The fourth largest cluster in the corpus, and the part of
it that is **not** the `wadh` value is not diagnosable from a request: the
evidence is in the device, not the payload. Reported as the documented code with
the response's own `invalid_params`, and left to a human.

---

## I. When the documentation is not the answer

Everything above is validated against a published page or against Eko's own
Guide. These four are the cases where neither says it, and
`config/endpoint_field_values.json` — **hand-written, then reviewed** — is where
somebody wrote the answer down. Nothing in that file is derivable: the whole
premise of an entry is that the published page does not say this, or says
something the API refuses.

### PROD-I1 · The API named a field, and we know what it accepts

The specifying ticket: a UAT partner blocked on
`461 {"invalid_params": {"modelname": "Incorrect model name"}}`, who had tried our
documented example and three spellings around it and asked which value is
whitelisted. The reply that went out said *"Please correct modelname and retry"* —
their own error message, returned to them.

| | |
|---|---|
| **Validation** | `PAYLOAD.KNOWN_VALUE` — the response's `invalid_params` names a field, and the file records what that field accepts on that endpoint |
| **Basis** | `BUSINESS_RULE`, never `DOCUMENTED`. Citing the documentation for a value it contradicts would be a false citation |
| **Confidence** | `CONFIRMED` — the API named the field itself, and the accepted value is one somebody observed working |
| **Silent when the value they sent is already accepted** | the table then says the field is fine and the 461 is about something else. Reporting it would tell a partner to change a value that works |
| **Tests** | `tests/unit/test_field_values.py`, sample `samples/aeps_fingpay_modelname.txt` |

### PROD-I2 · Our own documented example is what the API refused

| | |
|---|---|
| **Validation** | `PAYLOAD.DOCUMENTED_EXAMPLE_REJECTED` — the rejected value is the one our page prescribes, for a field the file marks as that kind |
| **Status** | `NOT_APPLICABLE`. **The finding is about us.** The partner sent what the page told them to; listing that among the things they must correct is false |
| **Reviewed, not derived** | the first cut compared against the bundle's own `example` for any field, and fired on `prod_029` — a PAN-verification API rejecting the documented specimen PAN, which is a specimen of the *shape* and was never meant to verify. Which fields are the other kind cannot be read off the bundle |
| **Refusal** | it does not refuse the draft on its own. With an accepted value in hand (`PROD-I1`) the reply is "send this instead, our page is wrong". Without one there is nothing to tell them, and the standing our-end rule applies |

### PROD-I3 · A known cause of this status we could not check ourselves

| | |
|---|---|
| **Validation** | `PAYLOAD.ALSO_CHECK`, `BUSINESS_RULE`, reported **`UNCONFIRMED`** so it renders under *things to verify* rather than as a numbered correction |
| **Never claims the cause** | `config/production_status_codes.json` says 461 corroborates nothing, and this does not change that |
| **Three gates** | the partner reported *this* status on *this* endpoint; `owned_when` is not satisfied, so where the request shows us the field `PAYLOAD.LOOKUP_ID` and `HEADER.CONTENT_TYPE` judge it properly and this stays silent; and the entry is reviewed |

### PROD-I4 · The API named a field and we know nothing more

| | |
|---|---|
| **Validation** | `PAYLOAD.API_REJECTED_FIELD`, `BUSINESS_RULE` — the floor beneath `PROD-I1`. The response named the field; no entry answers it |
| **Stands down** | for any field `PROD-I1` answers. One symptom with two owners is how a reply says two different things about one field |

---

## What this system will never do

- Execute a production API call. Diagnosis is evidence-only.
- Send an email without being authorised to. Since 2026-09-09 the pipeline
  *does* send — one provider method, one Gmail request, one call site, reached
  only through `sendgate.should_send`, and `tests/unit/test_send_boundary.py`
  reads the AST and fails the build if any of that stops holding.
- State a partner's Authenticator Key, in any form, under any configuration.
- Put a working signature in a reply — the corrected cURL carries a generation
  instruction instead.
- Guess a partner. An unresolved identity produces a request for information,
  never a comparison against somebody else's credentials.
- Turn an assumption into a rule. `UNRESOLVED` stays `UNRESOLVED` — **except
  where a document turns out to settle it after all.** Two entries here were
  filed `UNRESOLVED` and both were half wrong: the `wadh` (`PROD-E5`), which the
  Guide states as a fixed value and then names as the fix for the exact failure
  reason partners report, and Aadhaar encryption (`PROD-E9`), where verifying a
  partner's ciphertext really is unresolvable but a plain twelve-digit number in
  a field the endpoint documents as ciphertext is not. Re-reading a document is
  the only thing that may move a case off this list; a rule arriving with no new
  source behind it is the assumption this line forbids.
- Quote a value it just called wrong. A masked credential becomes
  `<please supply>`, a wrong-unit timestamp becomes `STAMP_HERE`, a broken PID
  block becomes a re-capture instruction, and a plaintext Aadhaar becomes
  `<the RSA-encrypted, Base64-encoded Aadhaar>` — that last one both because the
  command must run and because the value is a customer's national identity
  number.
- Tell a partner a Touras path is wrong. Two Eko documents give different paths
  for the same 27 APIs; both resolve, and neither is corrected (decision D2).
- Answer a thread carrying more than one Developer Key. `PROD-B6` — a person
  decides which account it belongs to first.
