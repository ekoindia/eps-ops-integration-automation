# What `@ekoindia/eps-context-mcp` does not carry

**For the maintainers of the bundle.** Written 2026-09-22 against
`bundleVersion 4b18a8ba` (package 0.1.24), pinned at `knowledge/eps_bundle.json`.
Live at the time of writing was 0.1.26 / `c109bedc`.

`server_issue_reply3` diagnoses partner EPS tickets and replies to them. Since
2026-09-21 this bundle is its **only** source of EPS knowledge — the second
source, Eko's own `API_Integration_Guide`, was deleted. Everything below is a
fact the diagnosis needs that the bundle does not state, and each one is
currently held locally in `config/business_rules.json` or
`config/path_aliases.json` with its provenance, waiting to be deleted the day
the bundle carries it.

Nothing here is urgent. None of it blocks. It is the list of things that would
let a consumer stop keeping a private copy.

---

## 1. The environments carry no port

`meta.environments` and `topics.environments` give:

```
sandbox     https://staging.eko.in/ekoapi/v3
production  https://api.eko.in/ekoicici/v3
```

The real bases are `https://staging.eko.in:25004/ekoapi/v3` and
`https://api.eko.in:25002/ekoicici/v3`. Every corrected cURL this service hands a
partner has to add the port from a local constant, and a partner whose URL is
missing it gets told so on our authority rather than the documentation's.

**Ask:** a `port` on each environment, or the port in `baseUrl`.

## 2. There is no retired-path concept

Searched the whole bundle for `deprecat`, `alias`, `legacy`, `old_path`: zero
hits. The one `renamed` hit is a *parameter* rename inside a description.

Partners are still calling paths that moved. Three generations exist —
`/tools/kyc/touras/rc-verification`, `/tools/kyc/rc-verification`, and the
bundle's `/tools/kyc/vehicle-rc` — and a request on either of the first two
resolves to no endpoint at all, which silently disables the method check and
every payload check for that ticket.

We hold 11 reviewed mappings in `config/path_aliases.json`. They are guesses
made from endpoint names; two more are unreviewed because we could not tell
(`Fetch Passport` against `Passport Application Validation`, and which of
`fetch-pan`/`pan-lite`/`pan-advanced` `PAN Comprehensive` became).

**Ask:** a `previousPaths: []` on each endpoint. You know the answer; we are
inferring it.

## 3. Seven capabilities have no endpoint at all

CKYC download · passbook · electricity-bill fetch · TAN fetch · Udyam Aadhaar ·
Udyog Aadhaar · Doctor verification.

Several of these the Integration Guide itself marked *"integrated but the
upstream provider currently returns an error"*, so the omission may well be
deliberate — in which case **that** is the thing worth stating (see §4).

**Ask:** confirm whether these are retired, or missing.

## 4. Nothing says an endpoint is currently broken

Searched for `not working`, `outage`, `degraded`, `known issue`: zero hits. The
only near-miss is hypothetical error-scenario prose ("VAHAN source temporarily
unavailable").

This matters more than it looks. There is a standing rule in this project —
**never reply when the fault is ours** — and without an availability signal a
partner reporting a broken endpoint gets a list of corrections to a request that
was fine. We hold a hand-edited `config/service_advisories.json` for this, which
is live operational state and probably belongs with us rather than in a
published bundle.

**Ask:** nothing, unless you want it. Recorded so the gap is not mistaken for an
oversight on our side.

## 5. About half the response types are undocumented

`apis[].responseTypes` declares **35** distinct `response_type_id`s. **71**
distinct ids appear inside the bundle's own `sampleSuccessResponse` and
`errorScenarios` payloads. So a partner can paste a real id that the bundle
shows but does not explain.

Concretely: `1367` and `2137` appear nowhere in the bundle or in our local table,
and `1367` alone reached us on live tickets.

**Ask:** a `meaning` for the ids the samples already contain.

## 6. The global code table is 16 entries

`topics.errors.codes` carries 6 http-scope and 10 transaction-scope codes. It
does not include `97`, `319`, `346`, `461`, `1259`, `1295`, `1297` or `1714`,
all of which arrive on real tickets. We transcribed those eight by hand into
`config/production_status_codes.json` from the Integration Guide, and that
document no longer exists.

Note that `461` is the most common failure code we see and its documented
meaning — *"Failed! Please try after some time"* — names nothing; the real cause
is in `data.invalid_params`. That is worth saying in the table itself.

**Ask:** the eight codes, and a note on 461.

---

## What the bundle does carry that a consumer might miss

Recorded because we missed two of them for months.

* **`recipes`** encodes multi-step flows with branch conditions
  (`onResponseTypeId` / `onStatus` → `goto`) and `frequency: once|daily` for
  one-time prerequisites. It also states business rules in prose that are hard to
  find elsewhere — UPPCL operator 190 needing `district_discome`, the
  `operator_id` → `phone_operator_code` rename between calls, and `208` requiring
  a **fresh** `client_ref_id`.
* **`topics.auth`** carries the signing algorithm as an ordered list **and a test
  vector**. Any implementation can pin itself to it.
* **`sdks[].members` / `errorTypes`** are API-surface metadata, not just samples.
