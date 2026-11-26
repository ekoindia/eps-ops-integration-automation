# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Read the package file, not this one

This is a **map only**. Three deliverables live here, and two of them carry their own `CLAUDE.md`
holding the hard-won detail — schema corrections, DOM facts, redaction incidents, gate semantics:

- `server_creds_share/CLAUDE.md` (1225 lines) — the authority for Phase 1
- `server_issue_reply3/CLAUDE.md` (461 lines) — the authority for reply3

When you work inside a package, that file governs. Where it disagrees with this one, it wins.

**The root `README.md` is pre-split and stale**: it documents `src/eko_provision/` and a `.venv` at
the repo root (neither exists), and reports the 3scale browser layer as unfinished when it has been
live on the rack since 2026-08-06. Use `server_creds_share/README.md` instead.

## The three packages

One git repo, one remote (`sourya-07/redhat-api-automation`), work lands on `main`.

| Path | What it is | Sends mail? |
|---|---|---|
| `server_creds_share` | Phase 1. Onboarding approval → live Eko API credentials mailed to the partner. Package `eko_provision`, FastAPI on `:8080` local / `:8091` rack. | **Yes**, gated on `ALLOW_EMAIL_SEND` |
| `server_issue_reply3` | Diagnoses partner EPS API tickets and replies. Deterministic rule engine; FastAPI operator API on `:8093` since 2026-09-10, an optional extra the pipeline never imports. | **Yes**, gated on `SEND_REPLIES` |
| `client` | React/Vite dashboard, `eko-provisioning-dashboard`. One frontend for both phases, and the only place a frontend is ever built. | — |

`docs/` at the root holds `DASHBOARD_CONTEXT.md`, which specifies the dashboard against the live
schema as of 2026-08-14.

**It used to hold the EPS Integration Guides, and that is what reply3 parsed.** The `.txt` was
deleted on 2026-09-21 when `@ekoindia/eps-context-mcp` became the single source of EPS knowledge,
along with its parser, its reviewed snapshot and the `GUIDE` authority. The facts it uniquely
carried live in `server_issue_reply3/config/business_rules.json` with their provenance, and the
retired paths it knew in `config/path_aliases.json`. `git log` has the document if it is ever
needed.

## Commands

Each Python package has its **own** `.venv` — there is none at the root, and no root-level test,
lint or build command. Both are **Python 3.14.7** despite the package files saying 3.13. Always
call `.venv/bin/python` explicitly.

```bash
# server_creds_share  (976 tests, all offline)
.venv/bin/python -m pytest
.venv/bin/python -m pytest tests/unit/test_pipeline.py
.venv/bin/python -m pytest -k "redact and sentinel"
.venv/bin/python -m pytest tests/unit/test_cli.py::test_keyboard_interrupt_exits_cleanly
.venv/bin/python -m mypy src bin scripts        # strict; bin/ and scripts/ are real entry points
.venv/bin/python -m ruff check .                # --fix to autofix
.venv/bin/python -m eko_provision.cli dry-run --latest    # resolve everything, create nothing
.venv/bin/uvicorn eko_provision.api:app --host 127.0.0.1 --port 8080   # /docs for the schema

# server_issue_reply3  (1710 tests, all offline)
.venv/bin/python -m pytest -q
.venv/bin/python -m pytest tests/ocr_truth -q -s          # decision accuracy + the CER table
.venv/bin/ruff check app tests scripts
.venv/bin/python scripts/run_pipeline.py --health         # incl. arming + send backlog
.venv/bin/python scripts/run_pipeline.py                  # DRY unless SEND_REPLIES=1
.venv/bin/python scripts/run_pipeline.py --inbox samples --no-state   # saved mail, never Gmail
.venv/bin/python scripts/diagnose_file.py samples/x.txt
GOLDEN_REGENERATE=1 .venv/bin/python -m pytest tests/golden -q

# client   (Node 20+, npm — there is no pnpm on this machine)
npm run dev        # Vite on :5173
npm run verify     # check:tokens, then build (tsc --noEmit + vite build), then vitest
npm run test
```

`server_issue_reply3` installs its deterministic core with **nothing but the standard library**
(`dependencies = []`); `paramiko`/`PyMySQL` are the optional `partner-db` extra, imported inside
functions so an install without it degrades to "could not verify" rather than failing to start.

## Architecture facts that span files

**The two Python packages share no code, by enforced design.** They were one repo until the split
on 2026-08-17. Nothing in `server_creds_share` imports the other side, and
`server_creds_share/tests/unit/test_independence.py` fails the build if that changes — five guards:
no `eko_corpus` import at any depth (an AST check, so a *lazy* import inside a function body is
caught too), `eko_corpus` not importable in the venv, no corpus-only dependency, no module naming
the other deployment, and no `/api/v1/corpus/*` route on the built app. The AST guard is shaped by
the one real violation: `from ..corpus.ingest import HistoryExpired`, hidden inside
`GmailApi.list_history`, invisible at import time.

Those guards name **reply2** (`eko_corpus`, `server_issue_reply`), which is the repo they were
written against. One of them still catches reply3 by accident:
`test_nothing_names_the_other_deployment` greps the literal `server_issue_reply`, so writing the
path `server_issue_reply3` into `server_creds_share/{src,bin,scripts}` fails it. `tests/` is
excluded deliberately, and comments are stripped before the match, so the escape hatch is a comment
or a fixture — not weakening the pattern.

**The integration between phases is a file path, not an import.** reply3 opens Phase 1's
`server_creds_share/state/provisioning.sqlite3` **read-only** via `PROVISIONING_DB_PATH` in its own
`.env` (`app/partners/provisioning_store.py`) — note the name, since reply2 called the same edge
`PHASE1_STATE_DB_PATH`. It reads one row per CSP code, chiefly to validate a partner's User Key as
`sha256(key)[:16]` against `requests.user_key_fingerprint`. A *redacted* key (`443a5****8622`) can
only be judged against the key's visible ends, harvested from 3scale and cached, because a hash
cannot be compared against a prefix. The edge is one-way: Phase 1 reads nothing of reply3's.

**Three files were duplicated verbatim across the split and must not diverge**: `redact.py`,
`logging_setup.py`, and `models.normalise_csp_code`. The last is the sharpest — both sides classify
a CSP code by the *same* shape rule, so if one widens and the other does not, the same code is
accepted by one half of the system and quarantined by the other.

**The dashboard targets two backends, and both are in this repo.** `client/src/api/client.ts`
resolves `VITE_API_BASE_URL` (provisioning, `:8080`) and `VITE_REPLY3_API_BASE_URL` (`:8093`).
`server_issue_reply3/app/api/` serves the reply3 pipeline's own state on `:8093` — health,
decisions, sends, the documented endpoints and a gated run trigger.

It targeted a third until 2026-09-18: `VITE_CORPUS_API_BASE_URL` (`:8092`, package `eko_corpus`),
which belongs to `server_issue_reply` — the **reply2** repo, not checked out here. `SupportScreen`,
`schema.corpus.d.ts` and eleven hooks pointed at a service nothing in this working tree could
start, so the screen was permanently dark and its rail icon permanently hidden. All of it was
removed; `git log` has it if reply2 comes back. **reply3 was never that service and did not replace
it** — on 2026-09-10 the owner asked for an operator API and got one, which is a different thing.

reply3 is wired into `client/` as five screens — `/replies` (the report), `/replies/topics`
(issue categories, 2026-10-07), `/replies/log` (the decision table), `/replies/waiting` (the
queue) and `/replies/logs` (threads whose server logs our team should read, 2026-10-08) — plus
`/endpoints`. The report, the log and the queue were one 700-line `DiagnosisScreen` until
2026-09-18; `/diagnosis` redirects. `domain/outcomes.ts` holds
the outcome→colour mapping and `features/Reply3RunPanel.tsx` the gated run trigger.

**The rail is banded by group**, not split into nav/foot: overview, provisioning, replies,
reference. Each pipeline gets a board, a list and a waiting queue in that order, so the shape of
the rail says which backend a screen reads before anything is clicked. `/` is an operations board
covering both pipelines in two columns that share no hook — which is what structurally guarantees
nothing on it adds a number from one service to a number from the other.

Three things there are decisions, not accidents:

- **`refused` and `withheld` are gold, never red.** The box this was built against had 41 refusals
  against 2 sends; every one was the pipeline correctly declining to guess. Red would make the
  screen permanently red. Red is kept for `send` (a delivery that half-happened) and `failed` —
  the same judgement `stages.ts` makes when it overrides `FAILED` from "error" to warn.
- **`drafted` had a hand-written sentence, and no longer needs one.** It is the largest bucket in
  the store (62 of 109), left by `b0e5cb5` when draft creation became direct sending on
  2026-09-09, and `/meta` served "no description recorded for this outcome" because
  `runlog.MEANINGS` had no entry for a code the pipeline no longer writes. It gained one on
  2026-09-18 and the `SENTENCE_OVERRIDE` went, exactly as its own comment said it should.
  `isHistoricalOutcome` names `drafted` explicitly now: it tested `family === "other"`, and when
  `drafted` got a family of its own the "62 of these predate the change" footnote silently
  vanished while the rows stayed.
- **`?family=other` used to return the whole table**, and was fixed server-side on 2026-09-18 —
  it is a real complement filter now, an unknown family is a 422, and `outcome` + `family`
  together is a 422 rather than one silently winning. The client still never offers `other` in a
  dropdown (`filterableFamilies`), which was accidental safety until it became a tested function.

**The counts are per thread, and both grains are served.** `/stats.threads_processed` counts
decision rows — one per thread × diagnosis, 109 against 60 threads on the live store — and
`threads_seen`/`_answered`/`_asked`/`_not_answered` count threads and partition. A screen mixing
them reports "2 of 109 answered" about a box that answered 2 of 60 partners.

**"Needs a human" is one server-computed number, never a sum.** `send_backlog` (stuck sends) and
`waiting_on_a_human` (threads refused or withheld that no run will revisit) **overlap**, so
`/stats.needs_a_human_threads` is the de-duplicated union and is what every surface renders. Until
2026-09-18 the dashboard read `send_backlog` alone and reported **0** on a box with 22 partners
waiting.

Each service is probed separately and the header carries one status dot per service, because either
can be down while the other is healthy. A route declares its `service` in `shell/navigation.tsx`
and the shell hides that rail icon when the backend does not answer — so a dead reply3 costs its
icons, not a broken dashboard. The corpus was discovered differently and that was a bug of the
split: its dot and rail icon were gated on the **provisioning** `/health` advertising
`corpus_enabled`/`corpus_present`. That coupling went with the screen.

The standing half of the old rule still holds: **no frontend is ever built in a backend package** —
the dashboard is built once, here in `client/`. What was lifted was only "do not add an HTTP API to
reply3 *without asking*", by asking.

`client/src/api/schema.provision.d.ts` and `schema.reply3.d.ts` are **generated and committed**.
Regenerate with `npm run gen:api` against running backends (or one at a time:
`gen:api:provision`, `gen:api:reply3`); hand-editing makes them go stale silently.
`schema.provision.d.ts` is itself stale — it still declares nine `/api/v1/corpus/*` paths from
before the split, which `test_independence.py` guarantees the built app does not serve. `npm run check:tokens` fails if a literal colour appears outside `design/`.

To see the dashboard against real reply3 data, the API needs the dev origin in its CORS allowlist,
and `API_`-prefixed environment variables override `.env` — so a second read-only instance can be
started without editing anything:

```bash
cd server_issue_reply3 && API_CORS_ORIGINS=http://localhost:5200 API_PORT=8095 \
  .venv/bin/python -m uvicorn --factory app.api.factory:create_app --port 8095
cd client && VITE_REPLY3_API_BASE_URL=http://127.0.0.1:8095 npx vite --port 5200
```

## Both services can mail partners; the gates are separate

Each package has its own independent gate, and each defaults to off in code while being **on** on
the rack. Read the package file before touching either.

- Phase 1: `ALLOW_EMAIL_SEND`. Off ends the run at two unsent drafts. The owner reversed the
  draft-only design on 2026-08-05.
- reply3: `SEND_REPLIES`, plus `sendgate.should_send` as the single authorisation. `--send` arms one
  run and never disarms; `--no-send` disarms one run. The operator API cannot arm anything —
  `--send` is unreachable over HTTP and its dry-run mode passes `--no-send`. Draft creation and `gmail.compose` are forbidden outright — one call, one
  outcome. `tests/unit/test_send_boundary.py` reads the AST to hold that shape. Draft-only was
  reversed on 2026-09-09, so an instance reading an older note may try to revert a live decision.

Two reply3 rules that are owner standing orders, not implementation details: **never reply when the
problem or the fix is ours** (`our_end` advisories refuse unless a human passes `--allow-our-end`),
and **the LLM never decides whether to send** — it only words already-verified findings, and its
output is validated deterministically.

A refresh token cannot acquire a scope it was not minted with. A token predating `gmail.send` reads
the mailbox happily and fails only at the send.

## Conventions

Phase 1 runs unattended on the rack on a 15-minute cron, 09:00–19:00 IST. Deploy with
`server_creds_share/scripts/deploy_rack.py`, which plans by default and needs `--deploy` to
transfer. Several scripts follow that shape — `send_test_mail.py` needs `--send`,
`reconcile_sent.py` needs `--write`, and `derive_field_expectations.py` proposes
until `--write`. Assume a bare invocation is read-only and check before adding a flag.

Derived config in `server_issue_reply3/config/` is **inert until `reviewed: true`**, entry by entry.
`endpoint_field_values.json` is the one hand-written exception to "documentation is the only source
of truth", so its findings carry `BUSINESS_RULE`, never `DOCUMENTED` — citing the docs for a value
they contradict would be a false citation.

The pre-split root CLAUDE.md — 1990 lines, including Phase 2 corpus notes for the reply2 repo that
is not checked out here — is recoverable with `git show 3f3eeea:CLAUDE.md`.
