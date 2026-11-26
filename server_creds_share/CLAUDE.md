# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this service does

Watches `eps.support@eko.co.in` for approval mail from `onboarding.teamsupport@eko.co.in`, then
**sends two mails**: LIVE Eko API credentials to the partner, and a reply-all on the onboarding
thread.

Sending is gated on `ALLOW_EMAIL_SEND`. The code default is `0` — which keeps the offline suite and
`dry-run` non-sending — but **it is `1` on the rack, so production sends.** With it off the run ends
at two unsent drafts, which is what this service did until the owner reversed INV-1 on 2026-08-05.

**This runs unattended on the rack.** Cron every 15 min, every day 09:00–19:00 IST, all three gates on —
re-confirmed by the owner on 2026-08-18 after the repo split silently reverted them. See "Fully
automatic on the rack" and "The three gates were `0` on the rack for a day" below.

```
INGEST → PARSE → DB_LOOKUP → PROVISION (3scale) → WHITELIST → HARVEST
       → COMPOSE → CREDS_SENT → COMPLETED
```

`docs/` was deleted in commit `db45582`, so `PLAN.md` (decisions D1–D9, the confirmed live schema),
`AUDIT.md` (findings A1–A30) and `PHASE_SEND_PROMPT.md` are only in git history now. Several of their
decisions overrule the original specification because production data forced them, and this file is
what survives of them — recover the originals with `git show 4bb1390:docs/PLAN.md` if you need detail.

## This repo is one half of a split — 2026-08-17

`redhat-api-automation` was one repo holding two phases that shared a package, a config, a venv and
a FastAPI app. It is now two, and **each stands alone**: no shared library, no submodule, no
monorepo, no symlinks, and nothing here imports anything there.

| | |
|---|---|
| **`server_creds_share`** (this repo) | Phase 1. Provisioning. Package `eko_provision`, API on `:8091`. **Sends.** |
| **`server_issue_reply`** | Phase 2. The support-reply corpus. Package `eko_corpus`, API on `:8092`. **Cannot send** — its Gmail token carries no send scope. |

Both keep the full 62-commit history (`git filter-repo`, not a fresh `initial commit`), so
`git log --follow` still reaches the reasoning behind any line here.

**The integration is one-way and it is a path, not an import.** Phase 2 opens *this* repo's
`state/provisioning.sqlite3` read-only, through `PHASE1_STATE_DB_PATH` in its own `.env`, to join a
support thread to a CSP code. Nothing here reads anything of Phase 2's, and
`tests/unit/test_independence.py` fails the build if that changes — five guards: no import of
`eko_corpus` at any depth (AST, so a lazy one inside a function is caught too), `eko_corpus` not
importable in this venv, no corpus-only dependency in `requirements.txt`, no module naming the other
deployment, and no `/api/v1/corpus/*` route on the built app.

That lazy-import guard exists because the single Phase 1 → Phase 2 edge before the split was exactly
that shape: `from ..corpus.ingest import HistoryExpired`, written inside `GmailApi.list_history` so
nothing at import time revealed it. `list_history`, `list_threads` and `get_thread` had no caller on
this side and went with the corpus.

**Three files are duplicated verbatim in both repos and must not diverge:** `redact.py`,
`logging_setup.py`, and `models.normalise_csp_code`. The last one is the sharpest — Phase 2
classifies a code found in support mail by the *same* shape rule this repo parses approval mail
with, so if one side widens and the other does not, the same code is accepted by one half of the
system and quarantined by the other. `server_issue_reply/tests/unit/test_models.py` pins the shape
cases as a contract; if this copy changes, one of those fails, and that is the intended way to find
out.

The cost, recorded because it is not obvious: **the redaction lessons were all learned in the
corpus**, and this repo keeps the mail that leaks while that one keeps the tooling that finds the
next leak. See "The corpus's own redaction incidents, kept here" below.

---

## Commands

Use `.venv/bin/python` explicitly; the venv is CPython 3.13.

```bash
.venv/bin/python -m pytest                              # 941 tests, no network required
.venv/bin/python -m pytest tests/unit/test_pipeline.py   # one file
.venv/bin/python -m pytest -k "redact and sentinel"      # one pattern
.venv/bin/python -m pytest tests/unit/test_cli.py::test_keyboard_interrupt_exits_cleanly
.venv/bin/python -m mypy src bin scripts                 # strict
.venv/bin/python -m ruff check .                         # add --fix to autofix
```

All three must be green. `mypy` covers `bin/` and `scripts/` too — they are real entry points, not
throwaway scripts.

```bash
.venv/bin/python -m eko_provision.cli dry-run --latest   # resolve everything, create nothing
.venv/bin/python -m eko_provision.cli status --csp-code <code>
.venv/bin/python bin/preflight.py --csp-code <code>      # read-only DB path check
.venv/bin/uvicorn eko_provision.api:app --host 127.0.0.1 --port 8080   # /docs for the schema
.venv/bin/python scripts/rack_connect.py                 # check the rack connection, read-only
.venv/bin/python scripts/deploy_rack.py                  # plan only; --deploy to transfer
.venv/bin/python scripts/send_test_mail.py --to x@eko.co.in   # plan only; --send to really send
.venv/bin/python scripts/reconcile_sent.py --csp-code <code>  # report only; --write to record
```

Setup, if the venv is missing:

```bash
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python -r requirements.txt
uv pip install --python .venv/bin/python -e .
uv pip install --python .venv/bin/python types-paramiko types-PyMySQL   # mypy --strict needs these
.venv/bin/playwright install chromium
```

## Direct send is LIVE on the rack, verified 2026-08-06

`ALLOW_EMAIL_SEND=1` there, and the token carries `gmail.readonly` + `gmail.compose` + `gmail.send`
after the owner re-consented. Two test sends proved the path end to end — one from the Mac
(`19fd67c4ec1d9d33`) and one **from the rack** (`19fd67e84f795a9a`), both landing with `labelIds:
['SENT']`, the 🔗 🔑 🧪 📧 intact through a real MIME round trip, and **no draft left behind**. That
last part is the answer to "is it still saving to draft": `drafts.send` deletes the draft it sends, so
a gated-on run leaves a sent message and nothing in Drafts.

The next valid approval mail will therefore **mail a real partner**, unattended, with no human reading
it first. `CREDENTIAL_RECIPIENT_OVERRIDE` is empty, which is correct for production — fill it in only
to exercise the full pipeline without a partner receiving anything, and note it redirects *only* the
credential mail. The reply-all is addressed from the approval thread, so it still goes to onboarding
and its real Cc list; the override is not a "send nothing outward" switch.

Reproduce the send check any time, from either machine:

```bash
.venv/bin/python scripts/send_test_mail.py --to <you>@eko.co.in --send
```

It refuses any non-`eko.co.in` recipient, and there is deliberately no override flag.

**Three traps in this area. The first one took production down; the second hid it.**

- **Never pass `scopes=` to `Credentials.from_authorized_user_file`.** It makes a refresh request the
  scopes we *want*, and Google rejects the whole refresh with `invalid_scope: Bad Request`. Adding
  `gmail.send` to `SCOPES` while the stored token still held two scopes took down **every** Gmail call
  in production — ingest included, not just sending — the moment the cached access token expired. A
  `dry-run` looked fine right up to that point, because it was still riding a valid access token. Omit
  the argument: the library then reads the granted scopes from the file and a refresh asks for exactly
  what the token holds. `SCOPES` is what is requested at *consent* time only, in
  `bin/build_gmail_token.py`. `tests/unit/test_gmail_adapter.py` pins this by monkeypatching the
  loader and asserting `scopes is None`.
- **`credentials.scopes` is not evidence of anything.** With `scopes=` passed it echoes our own list,
  so both scope guards were vacuous — including the pre-reversal `_assert_no_send_scope`, which could
  never have caught a foreign token carrying `gmail.send`. That guard was decoration; Google's refusal
  was the only real enforcement. Read the token file: `granted_scopes()`.
- **A refresh token cannot acquire a scope it was not minted with.** `assert_send_scope` turns that
  into an actionable error *before* any network call, so a sending run cannot create an account, accept
  an application, build a draft, and only then die on a 403.
- **`pip install --dry-run` is not evidence either — same lesson, different tool.** Phase 2 needed
  `talon` for quote stripping. `--dry-run` resolved it cleanly and printed
  `Would install cchardet-2.1.7 … talon-1.4.4`, so it looked supported. A real install fails on
  **both** machines: `cchardet` `#include`s `longintrepr.h`, removed from the public CPython headers
  in 3.11, and the package has been unmaintained since 2021. Verified failing on the rack's 3.12.3
  and the Mac's 3.13, in throwaway `/tmp` venvs. A dry run reports what the *resolver* would choose;
  it never compiles anything, so for any package with a C extension it answers a different question
  from the one you asked. The pattern both bullets share: **a check that echoes your own intent back
  at you is not evidence.** `credentials.scopes` echoed our `SCOPES`; `--dry-run` echoed the
  dependency graph we asked it to solve. Fallback in use: `email-reply-parser` + `beautifulsoup4` +
  `html2text`, all installing and importing on 3.12 and 3.13.

- **Never pass `scopes=` to `Credentials.from_authorized_user_file`.** It makes a refresh request the
  scopes we *want*, and Google rejects the whole refresh with `invalid_scope: Bad Request`. Adding
  `gmail.send` to `SCOPES` while the stored token held two scopes took down **every** Gmail call in
  production — ingest included — the moment the cached access token expired. Omit the argument: the
  library then reads the granted scopes from the file and a refresh asks for exactly what the token
  holds. `SCOPES` is what is requested at *consent* time only.
- **`credentials.scopes` is not evidence of anything.** With `scopes=` passed it echoes our own list,
  so both scope guards were vacuous — including the pre-reversal `_assert_no_send_scope`, which could
  never have caught a foreign token carrying `gmail.send`. Read the token file: `granted_scopes()`.

### Two mailboxes: the credential mail goes out from `do.not.reply@eko.co.in` — 2026-10-12

| | mailbox | token |
|---|---|---|
| approval inbox (INGEST) | `GMAIL_ACCOUNT` = eps.support — unchanged | `GMAIL_TOKEN_PATH` |
| Email A, credentials → partner | `CREDENTIALS_SENDER` = do.not.reply | `CREDENTIALS_GMAIL_TOKEN_PATH` |
| Email B, reply-all on the onboarding thread | `GMAIL_ACCOUNT` — unchanged | `GMAIL_TOKEN_PATH` |

**Why its own mailbox and not a "Send mail as" alias.** The alias was built first and could not be
finished: Gmail verifies an alias by mailing it a link, and do.not.reply receives no mail at all
(tested 2026-10-12 — Workspace drops it). So Email A is created and sent *inside* do.not.reply with
its own token, minted by `bin/build_gmail_token.py --credentials-sender` against the OAuth client in
`CREDENTIALS_GMAIL_CLIENT_ID`/`_SECRET` (Cloud project `eko-cred-share`; empty falls back to
`GMAIL_CLIENT_*`). The script saves the token only after `getProfile` confirms it opens that address.

**`CREDENTIALS_SENDER` defaults to `GMAIL_ACCOUNT`** — one mailbox, the old behaviour — so a deploy
that forgets the keys changes nothing. `Config.credentials_gmail()` returns the second mailbox's
`GmailConfig`, refusing when the token path is unset rather than falling back to eps.support's token.

**The trap two mailboxes create, and the column that closes it.** A draft id resolves only in the
mailbox that made it; asking the other answers 404, and `_unsent_draft` reads 404 as *already sent*
— a partner would silently never get their credentials. So `requests.credentials_mailbox` (schema
v5, NULL = `GMAIL_ACCOUNT`, nothing backfilled) records where the draft lives, and `_deliver`
refuses (`ConfigError` → `BLOCKED`, nothing sent, no Gmail read) a draft in a different mailbox from
the current credential builder. Every credential draft built before this change is in eps.support:
a person sends or discards it, then `scripts/reconcile_sent.py`, which now searches the Sent folder
of the mailbox the row names.

**Fails closed, per request, before 3scale.** `cli` opens the second mailbox but does not die when it
cannot (missing/revoked token): ingest and every other partner keep working, and each new credential
mail is `BLOCKED` quoting why. The mailbox is checked against `CREDENTIALS_SENDER` with
`getProfile` in `_process_parsed` before provisioning, and again lexically before `create_draft`
(`require_credentials_mailbox`, AST-tested). Once Email A has gone out the second mailbox is not
opened at all, so a broken token can never hold up a reply-all.

Check it read-only: `scripts/send_test_mail.py --check-sender`. The secret-key and timestamp are *not*
in the mail and must not be: per the EPS auth docs they are computed per request by the partner from
the Authenticator Key, which the mail already carries with the guide link.

### Fully automatic on the rack, since 2026-08-07

The owner's instruction was "whenever it comes it should perform all of them". All three gates are
`1` on the rack and cron runs `run-once` every 15 minutes, all seven days:

```cron
CRON_TZ=Asia/Kolkata
# Phase 1: API Provisioning Automation (09:00 - 19:00 IST, every 15 min)
0,15,30,45 9-18 * * * cd /home/sourya/redhat_api_automation/server_creds_share && flock -n .cron.lock .venv/bin/python -m eko_provision.cli run-once >> logs/cron.log 2>&1
0 19 * * * cd /home/sourya/redhat_api_automation/server_creds_share && flock -n .cron.lock .venv/bin/python -m eko_provision.cli run-once >> logs/cron.log 2>&1
```

The corpus's own hourly entry moved to `server_issue_reply` with its `.cron_phase2.lock` and its own
deploy directory. **Both crons still share one Gmail mailbox and one 250 units/sec quota**, which is
the last coupling the split did not remove — Phase 2 refuses to backfill inside this window for
exactly that reason, and that refusal is now enforced by a repo this one cannot see.

`run-once`, **not** `watch`: `watch` is its own unbounded loop that retries even a rejected 3scale
login forever. `flock -n` means an overrunning browser cannot stack a second run on top of the first.

**A new approval mail now creates a real 3scale account, takes the application Live, and sends live
credentials to the address parsed out of that mail — unattended, with nobody reading it first.** The
only remaining brake is the parser: anything that fails validation is skipped, not guessed at.

Audit A14 is **fixed** — `fail()` compares `attempts` against `MAX_ATTEMPTS` and writes `PARKED`, so a
poison-pill mail can no longer be retried hourly forever. Earlier revisions of this file called it an
open bug blocking cron; it is not.

### BLOCKED was a one-way trap, and its own remedy did not work

`Stage.BLOCKED` was terminal, on the reasoning that a gate refusal is a decision only an operator
should undo by editing `.env` and re-running. But `process()` returned early on `BLOCKED` **before
reading any gate**, so re-running did nothing — and `revive()` refused `BLOCKED` precisely because
"the normal path already handles it". Nothing handled it. A blocked row was unreachable by every code
path, gate open or shut, forever. CSP `33100001` sat in it from 2026-08-07 09:30 UTC until the fix.

`BLOCKED` now fans back exactly as `FAILED` does and resumes through `_resume_from_failed`, so opening
a gate genuinely clears it. The asymmetry in `block()` is what keeps that safe:

- **the first refusal costs no attempt** — it is a work-queue entry, and counting it would park every
  queued partner after three runs;
- **a re-block against the same still-shut gate does count**, so a permanently-gated request
  converges on `PARKED` instead of launching Chromium against the *shared* 3scale account every hour
  forever. That is the A14 lock-out this design exists to prevent.

`tests/unit/test_pipeline.py::test_opening_the_gate_lets_a_blocked_row_complete` pins the whole loop.
Note the test that used to assert the opposite was **vacuous**: `_GateRefusingProvisioner.provision`
raises instead of running `FakeProvisioner`'s body, so the inherited `provision_calls` counter was
never incremented and the assertion could not fail. It counts its own `refusals` now.

### The three gates were `0` on the rack for a day, and nobody could see it — 2026-08-18

The 2026-08-17 split moved the deploy directory from `/home/sourya/redhat_api_automation` to
`.../server_creds_share`, and the rack `.env` was seeded by `deploy_rack.py --with-secrets` — which
ships the **local** file wholesale. Locally all three gates are `0`, deliberately, so a laptop run
cannot mail a partner. That is exactly what landed on the rack.

**Nothing failed.** The cron ran every fifteen minutes and completed ten partners: accounts reused,
User Keys harvested, both mails built — and left as unsent drafts, because `ALLOW_EMAIL_SEND` was
`0`. A gated-off run is a *successful* run by design; `logs/cron.log` says `COMPLETED` and
`/health` stays green. The owner sent all ten by hand before noticing.

The lesson is the one already written above about `HEADED`, and it needs to be read as covering the
gates too: **a value in the right-hand column of that table is not restored by a deploy, it is
destroyed by one.** The gates are the entries where the failure is silent.

Owner's instruction on 2026-08-18: all three back to `1`, permanently, and the cron sends directly —
no drafts, no human step.

### A null message id is not proof a mail is unsent — 2026-08-18

Turning `ALLOW_EMAIL_SEND` back on met a store that was lying. All ten rows above read
`credentials_draft_id` set, `credentials_message_id` NULL — and a null message id is precisely what
the no-double-send design reads as *"built, not sent — safe to send"*. The partners had their
credentials already; the store could not know, because a human pressing Send in Gmail writes nothing
here. Exactly the CSP 42200001 shape, ten times over instead of once.

**Nothing would have fired on the normal path** — all ten are `COMPLETED`, so `process()`
early-returns `ALREADY_PROCESSED`. The route that does reach it is a resume: `_resume_from_failed`
walks `COMPLETED` back to `KEY_HARVESTED`, and `_deliver` then sees a draft id, no message id, and
sends a partner their live production credentials a second time.

Two things closed it, and both were needed:

- **The ten rows were reconciled**, `scripts/reconcile_sent.py --write` per CSP, recording the real
  ids from Sent. Four halves stayed NULL because the sweep found **two** matching sent messages and
  the script refuses to guess — 38430001 and 43880001 for the reply-all, 42290001 and 42470001 for
  the credential mail. Two sent messages carrying one `cspid:` is worth a look in its own right.
- **`_deliver` now asks Gmail before it sends.** `drafts.send` *consumes* the draft, so a recorded
  draft id that no longer resolves is a mail that already went out. `GmailPort.get_draft` returns
  `None` for that, and the row is stamped `credentials_draft_gone_at` / `reply_draft_gone_at`
  instead of being sent. A **trashed** draft counts the same way and for a different reason —
  `drafts.get` resolves a trashed draft, so the fetch succeeding proves nothing, and somebody
  discarding a draft is a decision that re-sending would overrule. That trap was already recorded
  from the 22930001 recovery; this is the first code path to honour it.

**Only 404 is read as "gone".** Any other Gmail failure propagates and fails the request. A 503 read
as gone would silently retire a mail nobody received; read as present, it would send a duplicate.
Neither is an acceptable way to resolve a question about live credentials — the next run retries.

Nothing is backfilled by the migration (`SCHEMA_VERSION` 2, two nullable `*_draft_gone_at` columns).
Inventing a stamp for those ten rows would be the same false record the guard exists to remove; the
reconcile supplies the truth, and the Gmail check covers whatever the reconcile could not.

### CSP 42200001 was sent by hand, and the row is reconciled

The owner pressed Send in Gmail on 2026-08-06 because it was urgent, while the gate was still off.
`scripts/reconcile_sent.py` recorded the real ids — credentials `19fd5d2f2be3abc4`, reply-all
`19fd5d2fe807a210`. Both draft ids in that row are now **dead handles**: `drafts.send` deletes the
draft it sends, so `r-7845709757285730494` and `r-5025633570796172064` 404 today. They stay in the row
as the record of what was built; the message ids are what record delivery.

Reconciling mattered because a null `*_message_id` is precisely what the no-double-send design reads
as "built, not sent — safe to send".

One search trap worth keeping: **`subject:42200001` does not find the reply-all.** The subject ends
`..._ROHIT KUMAR MEHTA_42200001` and Gmail does not tokenise across the underscore, so the CSP code is
not a searchable term. There is no `thread:` operator in the API query syntax either, which is why the
script sweeps recent Sent mail and filters on `threadId`.

## Deployed on the rack, verified 2026-08-06

`deploy@122.10.20.30:2222`, in `/home/sourya/server_creds_share` — **the only path a deploy may
write to.** It was `/home/sourya/redhat_api_automation` until the 2026-08-17 split; `RACK_DIR` in
`.env.example` carries the new value and `deploy_rack.py` reads it, so nothing is hardcoded. Several unrelated automations share that box (Fino DMT, SBI statement, Axis statement,
all under `/home/deploy/login_automation/`) and are off limits.

Verified from the rack: 536 tests pass (1 skip), both SSH hops + MySQL 5.7.26 reach `ekodb_icici`,
CSP `37728001` resolves through the real client, the Gmail token refreshes, headless Chromium logs
into 3scale and the listing search returns 1 root for a real partner and 0 for a nonsense term,
`/health` answers 200. All three gates are `1` there as of 2026-08-07 and an hourly daily cron
processes mail unattended.

Three things differ from a laptop, each found by deploying:

- **`HEADED` must be `0`.** The rack has no display. Its `.env` is edited in place after a deploy,
  because `deploy_rack.py --with-secrets` overwrites `.env` wholesale.
- **`API_PORT` is `8091` there, not `8080`.** nginx already owns 8080 on that box; uvicorn exits with
  `[Errno 98] address already in use`. Check `ss -ltn` before claiming a port — 40-odd are in use.
- **The rack has Python 3.12, not 3.13.** Fine (`requires-python >=3.11`), but `starlette`/`httpx`
  are now pinned in `requirements.txt`: a float to starlette 1.4 made `tests/unit/test_api.py`
  uncollectable there while the same suite was green locally.

`test_no_real_env_value_appears_in_a_tracked_file` skips outside a git work tree. A deploy ships no
`.git`, and `git check-ignore` returns non-zero for "no repository here" exactly as it does for "not
ignored" — so on the rack it read every path as committable and reported the real `.env` leaking its
own values. A fresh prod install looked like a credential leak; it was not.

## Current state: complete, and proven twice end to end — including Accept

All five Page Objects exist, `ThreescaleProvisioner` implements `ProvisioningPort`, and the CLI
wires it in. Two production runs have reached `COMPLETED`:

- **24450001** (2026-08-04) — account *reused*, IP whitelisted, User Key harvested, both drafts
  created, and a second run reported `ALREADY_PROCESSED`. Its `accept_application` no-opped, because
  the application was already `Live`. This row now sits at `FAILED` with `attempts=6` despite having
  completed — see audit finding A14 (`attempts` incremented, never compared against `MAX_ATTEMPTS`).
- **22930001** (2026-08-05, Paysmith LLP) — account **created** (`account_path=created`, account
  `2445585343028`, application `1409627349836`), and **the Accept click executed for real**.

**The Accept path is now verified.** `logs/provisioning.log` records
`event=accept_click` → `event=accepted` with `state="Live"` at 06:14:31–06:14:33 UTC on 2026-08-05,
against a genuinely Pending application. The real control
(`form[action$='/accept'] input[name='commit']`) works and the decoy was not hit. Earlier revisions
of this file called it unverified; it no longer is.

### 22930001's drafts were lost by hand and rebuilt

Both drafts were deleted on 2026-08-05 — the credential draft outright (`drafts.get` → 404) and the
reply-all along with its entire onboarding thread, which was moved to Trash. **No pipeline path can
rebuild either** (audit A19): creation is gated on the stored draft id, and the row is `COMPLETED` so
`process()` early-returns `ALREADY_PROCESSED`. Recovery needed a bespoke script that re-walked the
read-only steps and re-harvested the User Key from 3scale, because the key is deliberately never
persisted (INV-3). Current ids are `r2979456597830613306` (credentials) and
`r-1532786221986111993` (reply-all); the ids in any older note are dead.

Two traps that recovery exposed (they were recorded in `docs/AUDIT.md §4a`, now deleted):

- **`messages().list` excludes `TRASH` by default.** A trashed approval mail returns *zero*
  candidates from `find_candidates`, with no error. 22930001's thread is still in Trash, so its
  approval mail is invisible to the poll query today.
- **`drafts().get` *does* resolve a trashed draft by id.** So "the fetch succeeded" is not evidence a
  draft is healthy — reconciliation must inspect `labelIds` for `TRASH`.

**Do not write Page Object selectors from guesswork.** Spec §7 requires them to come from captured
DOM in `tests/fixtures/threescale_html/`, and every fixture so far has justified that: the login
submit starts `disabled` while the add-account submit does not; the application page carries a decoy
"Accept" link; each listing row carries two account links. `bin/capture_dom.py` is the guided
capture tool and needs a human to navigate — it verifies the URL before writing, because an earlier
session pressed Enter on the wrong page and silently overwrote a good fixture with the dashboard.

### The two `.env` files differ, on purpose

There are two live configurations and they are not the same file. As of 2026-08-18:

| | local Mac | rack |
|---|---|---|
| `ALLOW_EMAIL_SEND` | `0` | **`1`** — production sends |
| `ALLOW_ACCOUNT_CREATION` | `0` | **`1`** — cron creates accounts |
| `ALLOW_APPLICATION_ACCEPT` | `0` | **`1`** — cron takes them Live |
| `CREDENTIAL_RECIPIENT_OVERRIDE` | empty | empty — real partner |
| `HEADED` | `1` (watchable) | `0` — no display on the rack |
| `BROWSER_SLOW_MO_MS` | `700` | `0` |
| `API_PORT` | `8080` | `8091` — nginx owns 8080 there |
| `MYSQL_READ_ONLY` | `1` | `1` |

**`deploy_rack.py --deploy --with-secrets` overwrites the rack `.env` wholesale**, so *every* value
in the right-hand column — `HEADED`, `BROWSER_SLOW_MO_MS`, `API_PORT` **and all three gates** — must
be re-applied by hand immediately afterwards. Forgetting `HEADED=0` means a headless box trying to
open a browser window. Forgetting the gates is quieter and worse: see the next section.

**Deploy code-only unless the token or `.env` genuinely changed.** Plain `--deploy` ships no `.env`
at all, which is why the 2026-08-18 fix used it and edited the rack `.env` in place afterwards.

**The override being empty is the one to notice.** It is no longer a test redirect, and it is no longer
harmless: with `ALLOW_EMAIL_SEND=1` a credential mail is *sent* to the address parsed from the mail's
`Mail ID for Credential`. There is no human Send step left to catch a bad parse.

On the rack all three are now `1` permanently, by the owner's instruction — that is the whole point of
the cron. **Locally they stay `0`**, so a laptop run cannot create an account or mail a partner by
accident. Do not "sync" the local `.env` to match the rack.

## The dashboard API — 2026-08-14

`src/eko_provision/api.py` was one module with four routes and no authentication; it is now a
package serving the operational surface a dashboard needs. `uvicorn eko_provision.api:app` is
unchanged, `/docs` carries the schema, and `tests/unit/test_api_v1.py` covers it.

| group | routes |
|---|---|
| probe | `GET /health` — **the only unauthenticated route** |
| summary | `GET /api/v1/stats`, `/config`, `/meta` |
| requests | `GET /api/v1/requests`, `/{code}`, `/{code}/transitions`, `/{code}/whitelist-requests`, `POST /{code}/revive` |
| feed | `GET /api/v1/activity` |
| intake | `GET /api/v1/intake`, `/{id}`, `POST /{id}/resolve` |
| whitelist | `GET /api/v1/whitelist-requests`, `/{id}` |
| runs | `POST /api/v1/runs`, `GET /api/v1/runs`, `/status`, `/{id}` |
| legacy | `GET /requests`, `/requests/{code}`, `POST /run` — deprecated, now behind the key; a non-dry `/run` also needs `API_ALLOW_RUN_TRIGGER` and takes the run lock (2026-09-24) |

`JWT_SECRET`, `API_CORS_ORIGINS`, `API_DOCS_ENABLED`, `API_ALLOW_RUN_TRIGGER` and the two page-size
keys are new in `.env.example`. (`API_CORPUS_ENABLED` went with the corpus — the routes it mounted
are in the other repo, and a switch for a subtree that cannot exist here answers nothing.) **The rack's `.env` has none of them**, and
every one defaults to the behaviour it already had — so a deploy that forgets them changes nothing.

Five decisions worth not re-litigating:

- **`API_ALLOW_RUN_TRIGGER` is a fourth gate, default `0`.** `POST /api/v1/runs` starts the *same*
  run cron starts; with `ALLOW_EMAIL_SEND=1` and an empty `CREDENTIAL_RECIPIENT_OVERRIDE` that
  creates a 3scale account and mails a live partner. A dashboard button that can do that is
  switched on deliberately or not at all.
- **A triggered run is `cli run-once` in a subprocess, not an in-process call.** Three reasons and
  each is a real failure: `cli` already takes the `flock`, so the button and the cron contend for
  one lock rather than two implementations that each think they exclude the other; `RUN_TIMEOUT_SECONDS`
  is enforced with `SIGALRM` and **signals only reach the main thread**, so an in-thread run could
  not be time-boxed at all; and a Playwright crash costs one run instead of the dashboard. `watch`
  is unreachable over HTTP by construction — it is an unbounded loop that retries a rejected 3scale
  login forever.
- **Authentication became a JWT on 2026-09-21, and `X-API-Key` is no longer read.** `POST
  /api/v1/auth/login` checks an email and password against a `users` table and returns a token
  signed with `JWT_SECRET`; the accounts live in **their own** SQLite file (`AUTH_DB_PATH`,
  default `state/auth.sqlite3`), never in `provisioning.sqlite3`. Two reasons the shared store was
  wrong: the provisioning store is *absent* on a box that has never processed an approval and the
  API treats that absence as an answer rather than creating one, so a login would have been a
  write performed by a read — and an operator's password has no business beside partner records.
  `bin/manage_users.py` is the only thing that creates the file; no request does, and a box with
  no accounts answers 401. **reply3 verifies with the same `JWT_SECRET`**, which is what makes one
  login cover both halves of the dashboard, and what makes rotating it a sign-out for everybody.
  Password hashing and the token codec are `auth.py` — stdlib only, duplicated verbatim on both
  sides, and now the **fourth** file that must not diverge across the split.
- **Auth is off when `JWT_SECRET` is empty, and that is not an oversight.** It is what the rack runs
  today behind nginx. What `Config.require_api_auth()` refuses, at startup, is the *pair* — a
  non-loopback `API_HOST` **and** no key. `0.0.0.0` is the shape it exists for: it reads as "the
  default" to anyone who has met Docker, and it is one edit away from serving every partner's CSP
  code, stage and error text to the office network. A per-request refusal instead would be a service
  that boots happily and 401s everything, which reads as broken rather than as deliberate.
- **The legacy routes went behind the key too.** Leaving `/requests` open would have made
  turning authentication on pure theatre — a second, unauthenticated door onto the same rows.
- **No response model is built from a store row.** `RequestRow` carries `password_fingerprint` and
  `user_key_fingerprint`; a truncated SHA-256 is not reversible, but publishing one lets a caller
  confirm a guess. Every field in `api/schemas.py` is listed by hand, so a column added to the table
  cannot leak by default. Draft ids and Gmail message ids are demoted to booleans for the same
  reason — each is a handle into a real mailbox, and "does it exist"/"did it go out" is the whole
  operational question. `test_api.py::test_response_models_do_not_leak_new_state_columns` pins the
  detail model, and `test_api_v1.py` re-asserts it across **every** v1 read route.
One trap found while building it:

- **`RUN_LOCK_NAME` moved to `src/eko_provision/runlock.py`** and `cli` re-exports it. Two spellings
  of a lock file name is two processes that believe they are excluding each other and are not.

Note the guard that shaped the code more than any other: `test_send_capability_is_confined_to_three_files`
fails the build on any `send`/`send_message` **name or attribute** outside `gmail/{api,ports,drafts}.py`.
That is why nothing in the API layer is called `send`, and why the run path spells everything `launch`.

## Architecture: why it is testable offline

Every external system sits behind a protocol, and all 941 tests mock at those boundaries. Nothing in
the suite opens a socket.

| Protocol | File | Real implementation |
|---|---|---|
| `GmailPort` | `gmail/ports.py` | `gmail/api.py` — the only networked Gmail file |
| `ProvisioningPort` | `threescale/ports.py` | `threescale/provision.py` |
| `DbFactory` (a callable) | `pipeline.py` | `pipeline.db_factory` → `db/transport.open_executor` |
| `QueryExecutor` | `db/mysql_client.py` | `PyMySQLExecutor` / `ShellExecutor` in `db/transport.py` |

Production paths are exercised only by `bin/preflight.py` and the capture scripts. If you add a
network call, put it behind a protocol first.

## Where each value comes from (decision D9)

This is the most counterintuitive part of the system and the easiest thing to "fix" wrongly.

### `user_key_edges`: nine characters, so a redacted key can be judged — 2026-09-01

Schema version **3** adds `requests.user_key_edges`, written beside
`user_key_fingerprint` at HARVEST and nowhere else, because that is the one moment the User Key is
in memory. It holds `443a5…8622` — `KEY_EDGE_LEAD` leading and `KEY_EDGE_TAIL` trailing characters,
with the ellipsis stored so the column can never be mistaken for a key.

**Why a hash was not enough.** A sibling diagnosis service reads this ledger to answer partner
tickets, and partners routinely paste a redacted key into support mail:

```
--header 'developer_key: 443a5**************8622'
```

A fingerprint answers exactly one question — *is this whole value the right one?* — and there is no
whole value there to hash. So the credential most likely to be the cause was the one that always
came back "we could not check it". Nine characters answers them.

**This does not weaken INV-3.** The invariant is that no *usable* credential is written. 9 of 32 hex
characters leaves 23 unknown, which is 92 bits and not a credential. It is also exactly the masked
hint that project already prints to partners by the owner's decision, so it discloses nothing new to
anyone reading a reply. `test_it_reveals_less_than_a_third_of_the_key` fails the build if the width
grows — widening the edges is the one change here that turns a hint into a disclosure, and it should
fail a test rather than pass a review.

Three things to know:

- **Nothing is backfilled, and nothing can be.** The key was never persisted, so the edges for an
  existing row are not recoverable from this file. They fill in the next time that partner's key is
  harvested. Until then the diagnosis project keeps saying "could not check it", which is honest.
- **It is not in `api/schemas.py`, on purpose.** Every field there is listed by hand precisely so a
  new column cannot leak by default, and this one is a partial credential.
- **`test_no_real_credentials_are_committed` flags any 32-hex run in a tracked source file.** The
  `key_edges` docstring therefore carries no full example — the real literal lives in
  `tests/unit/test_state.py`, which the guard does not scan. That guard is right and must not be
  relaxed: nothing can tell an illustrative key from a live one by looking.

**`bin/sync_developer_key.py` brings ekodb's `developer_key` in line with 3scale — and may
overwrite (owner, 2026-10-07).** reply3 runs it on a production 401 with a known partner; a person
can run it by hand. Dry run by default, `--write` to act: empty column → save the 3scale key,
different → **replace it**, equal → nothing. This reverses `bin/store_developer_key.py`'s "never
overwrite" for this path only, by owner decision, and every refusal below is what makes it safe:
the CSP code must find **exactly one** 3scale account (`find_sole_account`, not `find_account`'s
first hit); the value must be 32 hex; where this pipeline provisioned the partner, the 3scale key
must match the ledger fingerprint of what was mailed; `--expect-service-provider` must match
`ekocsp`. The write is QueryGate's (`ALLOW_DEVELOPER_KEY_WRITE`), then read back. Prints one JSON
line of edges, never a key. Logic in `src/eko_provision/developer_key_sync.py`, tests in
`tests/unit/test_developer_key_sync.py`; the QueryGate audit log holds the old value if a
replacement has to be undone.

**`bin/developer_key_edges.py` reads the ends of a key 3scale holds and prints only those.** For a
partner with no ledger row — anyone this pipeline never provisioned — the harvest is the only source
there is. Read-only: it reaches the portal through `find_account`, which returns `None` rather than
creating, and `harvest_user_key`; `provision` and `accept_application` are not named in the file, and
it refuses to start while either write gate is on. `--record` updates an **existing** row and never
inserts one, because `requests.csp_code` *is* INV-2 and a row invented for a support ticket could
make a later genuine approval read as already handled. It takes `.cron.lock` non-blocking and exits
3 rather than opening a second browser session beside a live provisioning run — Phase 1 wins the
shared 3scale account, as it wins every shared resource.

| Value | Source |
|---|---|
| CSP code | the **mail** (`EKO id` / `Eko Code`, or the subject's trailing `_` token) |
| Credential recipient | the **mail** (`Mail ID for Credential`) |
| 3scale username | the **mail** — first two words of the subject's partner name, falling back to the **DB**'s `DisplayName` |
| Organisation name | the **mail** (`Organization Name`), then the **subject's** partner name, then the **DB**'s `DisplayName` |
| Initiator ID | the **DB** — `ekocsp.CellNumber` |
| Authenticator Key | the **DB** — `serviceproviderauthenticator.password`, base64-decoded locally |
| Developer Key | **3scale** — the application's User Key |

Identity comes from the mail, not from `ekocsp.DisplayName`, because the two genuinely disagree in
production: for CSPCode `41520001` the subject names the proprietor (`RAMANA SURESH BABU`) while
`DisplayName` holds the trading name (`CORVEL SERVICES`). `DerivedIdentity.from_sources` logs the
difference at WARNING and never blocks — a hard gate would quarantine healthy requests.

**"The mail wins" only ever applied to a mail that said something.** Since 2026-08-14 the sender's
template carries no `Organization Name` at all, so both name fields can arrive empty; where they do,
`DisplayName` supplies them. That widens no trust boundary — it is the same `ekocsp` row the
Initiator ID already comes from — and the precedence above is unchanged wherever the mail speaks.

### The name the mail stopped carrying, and why the DB is the answer (2026-08-14)

The template change dropped `Organization Name`. The subject was the obvious fallback and it works
for the three-token shape (`… Account_<PARTNER>_<CODE>`), but not for the two-token one:

```
Re: MERIDIAN CERTIFICATION SERVICES PRIVATE LIMITED_41930001
```

`parse_subject` refuses to read the token before the code as a partner name unless there are three
tokens. That rule is load-bearing and must not be relaxed: `Re: Request to activate account_24190001`
is also two tokens, and without the rule the boilerplate becomes the 3scale username `Re.Request` —
created for real against a live tenant and unrepeatable under INV-2 once the code is burnt.

It *was* relaxed, by `e80405d` (2026-08-25, a reply2 scaffold commit recording no owner decision),
into "unless the leading token contains `request to activate account`" — so `…Acount_24190001`,
`Re: Activation Request_24190001` and `Fwd: Request for credentials_24190001` all became partner
names again. Restored to the token count on 2026-09-24; boilerplate cannot be caught by listing
its spellings.

So the fix is not a cleverer subject rule. `ekocsp.DisplayName` for `41930001` reads
`MERIDIAN CERTIFICATION SERVICES PRIVATE LIMITED` exactly, and `mysql_client` already refuses a row
whose `DisplayName` is empty — the value is guaranteed present by the time DB_LOOKUP returns.
Distinguishing a company name from boilerplate by *shape* would have been the guess; reading the
row keyed by the CSP code is not.

Two consequences worth knowing:

- **PARSE no longer refuses on a missing name.** `no_org_name` is gone as a skip reason; the parser
  logs `org_name_deferred_to_db` and carries an empty string forward, because `DisplayName` lives
  behind DB_LOOKUP and PARSE cannot reach it. The quarantine still exists in
  `DerivedIdentity.from_sources`, but only when *both* sources are silent.
- **The adopted name is stripped of a trailing `(CSPCODE)`** (`_strip_code_suffix`). `DisplayName`
  follows the same `NAME (41750001)` convention `account_org_name` reproduces, and `org_name` is
  documented to hold the plain name because `find_existing` uses it as a duplicate-search term —
  searching the bracketed string would miss an account a human created under the plain name. Only
  the exact code is stripped, so `ACME (INDIA)` keeps its suffix.

### The intake ledger: unreadable mail used to leave no trace at all (2026-08-09)

Until this, a mail that could not be parsed wrote **nothing anywhere**. `parse_approval` returns
`None` *before* `store.begin()` is ever reached, and `processed_messages.csp_code` is `NOT NULL`, so
there was no `requests` row and no `processed_messages` row — only a log line. Combined with a poll
query of `newer_than:7d`, an approval then became indistinguishable from a quiet week, and after
seven days it left the search window and the evidence was gone. CSP 40790001 sat in exactly that
state and was found by accident.

`src/eko_provision/intake.py` records **every candidate message the moment it is seen**, keyed on
Gmail message id, with the parse outcome as a *field* rather than a precondition.

**It is a separate SQLite file** (`INTAKE_DB_PATH`, default `state/intake.sqlite3`), not a table in
`provisioning.sqlite3` — the owner's instruction on 2026-08-08, and right on its own merits:
`requests` is keyed on CSP code and that key **is** INV-2, so a mail with no readable code could
only be recorded there by inventing one, permanently burning a slot in the keyspace whose whole job
is "never provision this partner twice". The two stores answer different questions — *what am I
provisioning?* versus *what have I seen?* — and share no connection and no schema version. The
ledger can be deleted and rebuilt from Gmail without risking a single provisioning row.

The message id is the load-bearing part: `messages().get` resolves by id regardless of the search
query, so a ledger row keeps an unparsed mail **reachable after it has left the 7-day window**. That
is the real value; visibility is only half.

Four outcomes. `ignored` and `unparsed` are deliberately different — most mail from the approval
sender is not an approval, and counting that noise would put `/health` permanently red, which is how
a signal stops being read within a fortnight.

| Outcome | Meaning | Needs a human |
|---|---|---|
| `parsed` | became an `ApprovalRequest` | no |
| `ignored` | wrong sender, or no approval structure | no |
| `unparsed` | looked like an approval, could not be read | **yes** |
| `quarantined` | ambiguous at parse time, so no state row is possible (audit A4) | **yes** |

- `cli status` prints unresolved rows first, oldest first, and exits 1 while any remain.
- `/health` reports `unparsed_count` and goes **degraded** when it is non-zero.
- Each one logs `event=intake_needs_human, needs_human=true`.
- `cli intake-resolve <message-id> --note "..."` clears one after it is handled by hand. Per-message
  and deliberately no `--all`: a bulk clear turns the ledger back into the silence it replaced. The
  outcome stays `unparsed` — the mail really was unreadable, and rewriting that would erase the
  evidence of the parser gap.

Two things that look like bugs and are not. An unparsed row **stays a live candidate** —
`unprocessed()` still filters on `processed_messages` alone — so fixing the parser clears the
backlog by itself with no manual step. And a ledger write failure is caught and logged, never
raised: a store whose job is preventing silent loss must not become a new way to lose everything.

Ordering is by `first_seen_at`, never by the mail's own `Date:` header — RFC 2822 sorts
alphabetically, so "Fri, 8 Aug" would land before "Mon, 2 Feb" and the work queue would show the
*least* urgent mail first.

**The premise that `is_message_processed` was dead code is stale.** Commit `b6db305` wired it into
`Pipeline.unprocessed` as poll-side dedupe, so a browser is not opened for mail already finished. It
still cannot help with unparsed mail (`csp_code` is `NOT NULL`, and only completion writes it),
which is what the ledger is for. Both are needed; neither replaces the other.

### Hand-typed fields carry prose, and it has killed four real requests

Every field in the approval mail is typed by a human, and model validation is all-or-nothing — so
one stray word has repeatedly taken down a *complete, approved* request, which then read as
`IGNORED: not an approval mail` with no state row and no alert. Four instances so far, each with its
own sanitiser and regression test:

| CSP | Field | What arrived | Handling |
|---|---|---|---|
| 41730001 | `Indian IP` | `*(Whats this ??)*` | `_parse_ips` discards prose, keeps typo'd addresses |
| 42200001 | `Developer Mail ID` | two addresses, comma-separated | `_parse_developer_email` keeps the first |
| 40790001 | `Eko Code` | `user code  40790001` | `_parse_csp_code` recovers the id |
| 40790001 | `Mail ID for Credential` | `a@gmail.com or b@gmail.com` | `_parse_credential_email` keeps the first — see below |

The shared principle: **discard prose, but never guess between two real values.** `_parse_csp_code`
returns the raw string untouched when two different code-shaped tokens appear, so validation still
refuses it — provisioning the wrong CSP code burns it irreversibly and INV-2 forbids a second try.

`Mail ID for Credential` was the one multi-value field that stayed fatal, by the owner's decision on
2026-08-07. **The owner reversed that on 2026-08-08** — *"if or condition comes, then it can select
any one of them, and can process future steps"* — and commit `8c58634` implements it: first wins,
the rest are logged as `event=credential_email_multiple`. The same address written twice is *not*
ambiguity and is collapsed silently — refusing that would drop a healthy mail over typography.

What the reversal costs, recorded because it is no longer visible as a refusal: with
`ALLOW_EMAIL_SEND=1` the pipeline mails a partner's live production credentials to an address chosen
by position, unattended, with nobody reading it first. If onboarding ever writes the *backup*
address first, the keys go to the wrong person and cannot be recalled. Grep
`event=credential_email_multiple` to audit who was not written to.

> **Settled 2026-08-09. Do not change this.** A later prompt asked for a revert to refusing; the
> owner was shown the trade-off — unattended delivery to an address chosen by word order, versus a
> partner blocked until somebody answers — and chose to keep first-wins. That prompt's reasoning
> rested on the stale text this section replaced, not on new information. The behaviour has now been
> reversed once and re-confirmed once; treat a third change as needing the owner to say so directly,
> not as a tidy-up.

CSP 40790001 (Tavora Technologies) was sent by hand and its row is seeded `COMPLETED` with the real
message ids, so it is **not** waiting on this — an earlier version of this file said otherwise.

### The template changed on 2026-08-14, and it was not only the labels

Onboarding now sends this, and every earlier approval in this file looks nothing like it:

```
Subject: Request to Activate Account_BRIGHTPATH ADVISORY SERVICES_24480001

Hi @sales engineer

I have approved this account for the credentials

Email for Credentials - rakesh@brightpath.in
Eko Code- 24480001
```

**Three changes at once, and each one alone was fatal.** All the prior drift in this file was one
field's *spelling*; two of these are neither.

- **The separator is `-`, not `:`.** `find_label` skipped any line without a colon, so *every*
  field read as absent. This is the one that was invisible from the alias list — the aliases were
  where anyone would have looked, and they were not the problem.
- **`Mail ID for Credential` → `Email for Credentials`.** Ordinary drift, ordinary fix.
- **`Organization Name` is not sent at all.** Not drift: the field is gone. It was a *required*
  field and a third of `_APPROVAL_FORM_LABELS`, so the new mail failed the structural check **and**
  would have been refused as `no_org_name` — and `DerivedIdentity.from_sources` still quarantines an
  empty org name, because 3scale's Organization/Group Name box has to be filled.

So `org_name` now falls back to the **subject's** partner name (`…Account_<PARTNER NAME>_<CODE>`),
which is what onboarding types as the partner anyway. The label still wins where it is present —
subject and label genuinely disagree (CSP 41520001: proprietor versus trading name) and the label is
the deliberate answer.

**That fallback rests entirely on a guard written for a different bug.** `parse_subject` returns
`None` rather than reading the subject's own boilerplate as a name when the partner token is missing
— the CSP 24190001 incident, which would otherwise have created a real account under the username
`Re.Request`. Before this change that guard only lost us a *username*; now it is the only thing
between a missing token and an account named `Re: Request to Activate Account`. Do not relax it.

Three implementation notes, each of which is why admitting `-` is safe rather than reckless:

- **Every separator in the line is tried, left to right, and the first split whose left-hand side
  matches a known alias wins** — not the first separator. The mail's own opening line is
  `Hi @sales engineer - kindly…`, so "first dash wins" would read `Hi @sales engineer` as a label.
  Requiring the label to match first is what keeps a dash punctuation until proven otherwise.
- **`-` and `_` in a label fold to a space** before the alias lookup, so `Eko-Code` reaches
  `eko code`. They used to be deleted, which produced `ekocode` and matched nothing — a dead
  `eko-code` alias sat in `LABEL_ALIASES` doing exactly that. **Write every alias with spaces.**
- En and em dashes are separators too. A mail client autocorrects `-` into one and nobody notices.

**What the new template silently stops carrying: `Indian IP`.** No IPs in the mail means no Referrer
Filter, and the pipeline records `no IPs in the approval mail` and completes — a deliberate
pre-existing path, not a failure, and now the *normal* one. If a partner needs whitelisting under
this template, nothing in the mail says so. `Developer Name`/`Mail ID`/`Number`, `Services` and
`Programming Language` are gone too; all were already optional and read by nothing downstream.

The parsed result for the mail above, verified end to end: username `BRIGHTPATH.ADVISORY` (two
tokens), 3scale org name `BRIGHTPATH ADVISORY SERVICES (24480001)`, credentials to
`rakesh@brightpath.in`.

**Zoho CRM copies arrive with a one-line plain-text part — 2026-10-26.** Onboarding's Zoho mail
flattens the whole form into one `text/plain` line (`…for the credentials Email for Credentials
-pranav@lumen.com Eko Code-60150001Thanks &amp; Regards,…`), while its HTML keeps each field in a
`<p>`. Every one was refused as `no_credential_email`. Usually a second, Gmail-composed copy of the
same approval parsed and the partner was served anyway, which hid the gap; CSP 60150001 came only as
the Zoho copy and waited. `message_text` now reads the HTML whenever the text part has no line break.
A text part that kept its lines is read exactly as before.

**The old template still parses.** Every alias, both separators and the `Organization Name` label
are additive — `tests/unit/test_parser.py` keeps the 41570001 and C7728001 mails as fixtures
alongside `BRIGHTPATH_BODY`, so a revert by onboarding costs nothing.

## The 3scale DOM facts that cost the most to learn

Each is load-bearing, and each was discovered the hard way.

- **The duplicate check is one URL.** `/buyers/accounts?search[query]=<term>` filters server-side.
  Without it, INV-2 would mean scraping ~1,910 paginated accounts, where a missed page reads as "no
  account exists" — the single wrong answer that causes a duplicate. `search()` verifies the search
  box is present *on the loaded listing* before trusting an empty result. An earlier version checked
  before navigating, tested the dashboard, and refused to provision at all.
- **"No accounts found" is itself a `<tr>`.** A naive row count returns 1 for zero matches, which
  reads as "an account exists" and wrongly suppresses creation.
- **Each listing row carries two account links** — `/buyers/accounts/<id>` and
  `/<id>/applications` — so a prefix match reports "2 found" for one account. Only roots count.
- **The application page has TWO controls reading "Accept".** One is
  `<a onclick="toggle_accept_reject()" href="#">Accept</a>`, a decoy that only toggles the reject
  panel. Clicking it reports success while the application stays Pending. The real one is
  `form[action$='/accept'] input[name='commit']`.
- **Decision D7: the Indian IP whitelist is 3scale's Referrer Filters** —
  `form[action$='/referrer_filters']` with `input#referrer_filter`. That form is
  `data-remote="true"`, an AJAX post with no navigation, so waiting for a page load hangs;
  `add_referrer_filter` waits for the value to appear in the list.
- **The User Key is `span#cinstance-user-key`**, and it is present even while Pending.

## Live schema — three of the spec's column names are wrong

Confirmed against `ekodb_icici` (MySQL 5.7.26). Do not "correct" the code back to the spec.

| Spec said | Actually is | Consequence |
|---|---|---|
| `cspcode` | `CSPCode` `char(16)` | textual, so lettered ids like `C7728001` are storable |
| `cell` | **`CellNumber`** `char(13)` | the spec's name does not exist |
| `password` | `password` **`tinyblob`** | PyMySQL returns **bytes**; `decode_authenticator` accepts both |

`serviceproviderauthenticator.service_provider` is unique (38,826/38,826), so query 2 expecting one
row is correct. ~1.6% of `ekocsp` rows have an empty `CellNumber` and some `DisplayName` values are
bare phone numbers — both quarantine cleanly, and tests cover them.

## The invariants, and where each is actually enforced

Violating one is a bug. Each is structural rather than conventional, so weakening the mechanism
silently weakens the guarantee.

- **INV-1 was REVERSED on 2026-08-05 and is now a gate, not a prohibition.** The owner's decision:
  send directly, no drafts. `gmail/auth.py:SCOPES` requests `readonly` + `compose` + `send`, and
  `Config.require_email_send()` is called one line before every send call. What replaced the old
  "sending cannot exist" guarantees, all in `tests/unit/test_invariants.py` and all still AST-based
  rather than regex (the codebase discusses sending constantly in prose):
  - `send_draft` may be named only in `gmail/api.py`, `ports.py`, `drafts.py`. A send appearing in
    `pipeline.py` or a new module fails the build.
  - every `send_draft` call in `drafts.py` is lexically preceded by `require_email_send()` in the
    same function body — checked on the AST, because a comment claiming "gated" is worth nothing.
  - `messages().send()` stays forbidden outright. Sending only ever *promotes an existing draft*
    (`drafts.send`), so the crash window between "built it" and "sent it" leaves a real artifact in
    the mailbox that a resume or a human can finish.
  - `gmail.modify` is still refused by `_assert_no_modify_scope`. It grants trashing and relabelling
    the whole mailbox, including the approval mail this pipeline reads from.

  **The gate is the only thing left between a parsing bug and a partner's inbox.** The human who
  read the draft before pressing Send is gone.
- **INV-2, exactly once per CSP code.** `csp_code` is the SQLite PRIMARY KEY; `state.LEGAL` makes
  `FAILED → ACCOUNT_CREATED` illegal so a retry cannot re-create; and the 3scale listing search is
  meant to be the *authoritative* gate, because a lost state file must not permit a duplicate.
- **INV-3, no secret is logged or written.** `redact.py` (literal registration plus shape patterns),
  `SecretStr` on every credential model field, unscrubbable Playwright traces deleted rather than
  shipped, and a test comparing every git-trackable file against the real `.env`.
- **INV-4, fail closed.** `QuarantineError` forces `retryable=False` in `__init__` — a caller cannot
  construct a retryable one, because retrying an ambiguity means guessing at a credential.
- **INV-5, atomic completion.** `state.LEGAL` makes `COMPLETED` reachable only from `CREDS_SENT`.
- **INV-6, all config from `.env`.** Only `config.py` reads the environment, asserted by test.
- **INV-7, no mail is ever sent twice.** `CREDS_SENT → CREDS_SENT` is absent from `LEGAL` — the
  deliberate opposite of the `KEY_HARVESTED` self-loop beside it — and `FAILED` cannot fan back to
  `CREDS_SENT` either. A non-null `credentials_message_id` / `reply_message_id` is the *only* proof
  of send; the draft id is not, because a draft exists whether or not it was sent.
  **And since 2026-08-18 a null message id is not proof of the opposite.** A mail sent by hand while
  the gate was off leaves the same NULL a crash leaves, so `_deliver` asks Gmail whether the draft
  still exists before promoting it: gone means sent, trashed means discarded, and both mean do not
  send. See "A null message id is not proof a mail is unsent" above.

## State machine

`state.LEGAL` is the authority; `advance()` rejects anything absent from it. Two entries look wrong
and are not:

- **`KEY_HARVESTED → KEY_HARVESTED` is legal.** The User Key is never persisted (INV-3), so a resume
  cannot recover it from state and must re-read it from 3scale — read-only and idempotent. This is
  the one stage a resume repeats.
- **`FAILED` fans back to mid-pipeline stages but never to `NEW`** and never to the account-creation
  stages. Once an account exists, the create path is unreachable.

`state.StateStore._connect` translates `sqlite3.OperationalError` to `TransientError` and every other
`sqlite3.Error` to `ProvisionError`. Keep that: it is what lets each failure be *classified*.

**Since 2026-09-24 `process()` also ends in a last-resort `except Exception` that calls `fail()`,
and `run_once` has a second net around each message.** A Playwright `TimeoutError` (not
`builtins.TimeoutError`, not ours) used to escape `process()`, `run_once()` and `main()` with no
attempt spent, so the rest of the queue never ran and the row re-logged into the shared 3scale
account every tick forever. `threescale/provision.py` now maps Playwright errors to `TransientError`
at the boundary, and the handlers catch whatever that misses. They re-raise exactly one thing:
`errors.RunTimeLimitExceeded`, which `cli`'s `SIGALRM` raises — caught as a request failure it would
spend an attempt and let the run overrun its budget holding the lock. `KeyboardInterrupt` and
`SystemExit` are `BaseException` and still propagate.

### Resume rules, all of which were bugs first

- **Gate on `rank()` over `HAPPY_PATH`, never on stage identity.** Identity checks meant a row
  sitting in `FAILED` matched none of them, so a re-run silently skipped Accept, the whitelist AND
  the credential draft while still creating the reply-all draft, then died on `FAILED → COMPLETED`.
- **`_resume_from_failed` reads the transitions log**, because `FAILED` erases the current stage but
  not the history. `ACCOUNT_CREATED` maps to `ACCOUNT_REUSED` (the account exists by then, and the
  create path must stay unreachable); `COMPLETED` and `CREDS_SENT` both map to `KEY_HARVESTED`,
  since neither is reachable from `FAILED` and re-reading the User Key is idempotent. Landing on
  `CREDS_SENT` would let a failed row re-send a mail that already went out.
- **Draft creation is gated on the stored draft id, not on the stage.** A stage can be walked back
  by a resume; a recorded draft id cannot. Gating on stage left a duplicate reply-all on a real
  thread — which under direct send would be a second mail, not just clutter.
- **Intent, then act.** Each mail's draft id is persisted *before* the send, unconditionally. The old
  shape recorded the reply id only inside the `COMPLETED` advance and only when `rank < COMPLETED`,
  so a row already at `COMPLETED` created a reply and never stored its id at all. `state.record()`
  exists for this: it writes a column without moving the stage, because "the mail went out" is a
  fact about a mail, not a step on the happy path.
- **A dry run must never write state.** `process()`'s failure handlers originally wrote regardless
  of `dry_run`, so a dry run against a broken config knocked a `COMPLETED` request back to `FAILED`
  and incremented its attempt count. Found only by running the acceptance criteria end to end.

## Three irreversible actions — gated off in code, ON in production

The code default is `0` for all three, which is what keeps the test suite and a laptop run harmless.
**On the rack all three are `1`.**

```dotenv
ALLOW_ACCOUNT_CREATION=1     # submits "Add an account" — creates a real partner account
ALLOW_APPLICATION_ACCEPT=1   # clicks Accept, taking an application live
ALLOW_EMAIL_SEND=1           # sends the two mails — a sent mail cannot be recalled
```

`Config.require_account_creation()`, `require_application_accept()` and `require_email_send()` are
called **immediately before the act**, not at startup, so no code path can drift into them. All three
raise `ConfigError`, which is permanently non-retryable, so a retry loop cannot grind past them.
Reading the portal is free with the gates off — capture DOM, browse the listing, harvest a User Key.

`ALLOW_EMAIL_SEND` has a companion that is easy to miss: `CREDENTIAL_RECIPIENT_OVERRIDE` is empty in
production, so the credential mail goes to the address parsed from the approval mail. With the gate on
and the override empty, the first run mails a live partner with nobody in the loop. Set the override
to an internal address before testing the send path.

The user's standing instruction is that Create and Accept must not be clicked until the whole
pipeline is finished and a real run is deliberately green-lit.

**A fourth gate landed 2026-08-14: `ALLOW_IP_WHITELIST`, `0` everywhere including the rack.** It
covers the standalone whitelist path below and nothing else. See that section for why it is a gate
rather than a prohibition, and for the pre-existing gap beside it.

## Whitelisting an IP that arrived after onboarding — 2026-08-14

Partners often have no IP ready when they onboard, so the approval mail carries no `Indian IP` line
and the account goes live with no Referrer Filters. Weeks later they write in — subject
*"Regarding IP whitelisting"* — and until now that mail reached nothing:

1. `parse_approval` refuses it (`no_credential_email`) — correct, it is not an approval;
2. even if it parsed, the CSP row is `COMPLETED`, so `_process_parsed` returns `ALREADY_PROCESSED`.

**Owner's decisions:** the mails come from the same internal approver (`APPROVAL_SENDER`), so the
trust is exactly what we already extend to approval mail; it runs behind an off switch; and there is
**no geolocation check** — "Indian IP" is the name of the field and a valid IPv4 is the bar.

### Why it is not a stage in the provisioning state machine

`requests` is keyed `csp_code PRIMARY KEY` because **INV-2** says one account per partner, forever,
and `state.LEGAL` is what enforces that and **INV-7**. **Whitelisting has a different unit of
work**: once per *request mail*, and the same partner may legitimately send three over a year. Using
`requests` would force INV-2's rule onto a guarantee that is not INV-2, and would need `COMPLETED`
rows re-opened against INV-5. So: `whitelist_requests`, keyed on `gmail_message_id`, and a fallback
branch in `run_once` where the mail was previously dropped. No `user_version` bump — `executescript`
runs on every open, and a bump with no migration attached would suggest work that does not happen.

### Creating an account is unsayable, not merely avoided

`ThreescaleProvisioner.provision()` **creates** when it finds nothing, and reaching it from a
whitelist request would burn a real CSP code for a mail that never asked for an account. So the path
goes through `WhitelistPort`, which declares `find_account` and `whitelist_on_request` and nothing
else — the device INV-9 uses for sending. `find_account` returns `None` rather than creating, and
searches the **CSP code alone** where `provision` searches three terms: breadth there prevents a
duplicate, while here a loose match would write to *somebody else's* allowlist.

Two AST tests in `test_invariants.py` hold it: `WhitelistPort` declares exactly those two methods,
and `_process_whitelist` never names `provision`/`accept_application`/`send_draft`.

### The gate, and the gap next to it

`require_ip_whitelist()` sits in `whitelist_on_request`, **one call above the click** rather than
immediately before it — the click is in `add_referrer_filter`, shared with the provisioning path.
`test_no_whitelist_write_is_reachable_without_the_gate` asserts the lexical ordering inside that one
function instead.

**The provisioning whitelist is still ungated, and always has been.** `pages.application.accept`
already records that a reuse run whitelists with both switches at 0. Putting `require_ip_whitelist`
on the shared click would stop the rack cron the next time a partner onboards with an IP. Real gap,
deliberately not closed here.

### What the parser learned from the real mail shape

The first version read the approval form's layout — a label at the start of a line, then a
separator — and **missed the shape these actually arrive in.** Three fixes, each from a real case:

- **The intent word is often only in the subject.** *"Regarding IP whitelisting"* with nothing but
  an address in the body. Subject and body are searched as one string.
- **The code is written inside a sentence**: *"kindly whitelist 103.50.60.10 for Eko Code
  41930001"*. `find_label` cannot see that, so `_INLINE_CSP_CODE` is a fallback — and it still
  **requires the label words**, for the reason `docs.find_codes_in` does: a bare 8-digit run in a
  support mail is far more often an amount or a transaction id.
- **`\b` matched `1.2.3.4` inside `1.2.3.4.5`.** A word boundary sits between a digit and a dot, so
  the guards are `(?<![\d.])` / `(?![\d.])`. This feeds a live allowlist, so the failure was not a
  dropped request but a filter granting access to an address nobody asked for. *Never bound an
  address pattern with `\b`* — the same shape as the `redact.py` lesson about `_`.

*The tidy notation was described and real mail is not tidy*, for the fourth time in this codebase.

### The two parsers must never both claim a mail

The disambiguator is the **credential address**: carrying one *is* the approval form, so
`parse_whitelist_request` refuses outright. Checked on the topmost block, so a follow-up quoting the
original approval underneath is still read as a whitelist request — which is how they arrive.
Tested in both directions; that pair is the most important test in the feature, because a mail
claimed by the wrong parser runs one partner down a path that creates 3scale accounts.

### Refusals, all four required

Sender · an intent marker · a CSP code · an address that parses.

**No subject is fixed and none is assumed** — the marker is matched anywhere in subject or body,
in three widening tiers:

1. `whitelist` in every spelling seen: *"Regarding IP whitelisting"*, *"Regarding whitelisting of
   IP address at Eko"*, *"Re: IP White listing"*, *"Request for IP white-listing"*;
2. `allowlist` — a synonym, so free;
3. a verb **adjacent to the word IP**: *"Please add our IP"*, *"IP registration request"*,
   *"Kindly register the IP"*. Adjacency is doing the work — an unanchored `add` would match
   *"please add the following details"* in any mail, and that near miss is a test.

Notably `"Our server 103.50.60.10 gets 403 from your API"` is refused: an IP in a support mail is
not a request to allow it. A mail matching no tier is refused and lands in the intake ledger for a
human — **silence costs one manual whitelist, a wrong fire grants API access to an unvetted
address**, so the asymmetry is deliberate.

`bin/whitelist_ip.py --message <id>` is dry-run by default and prints what is already filtered
against what would be added; `--csp-code <code>` just reads the current filters.

## Redaction gotchas

`redact.py` has caused **five** real incidents; all are regression-tested. Three of them were found
on one afternoon (2026-08-10) by building the Phase 2 corpus, and they share one root cause worth
stating before the list: **every pattern described the shape a credential arrives in when *we* issue
it, not the shape it takes in mail somebody else typed.** The unit tests passed throughout all
three, because each test case happened to use the tidy form.

**The tooling named below — `bin/corpus_audit.py`, `bin/corpus_rescrub.py` — is in
`server_issue_reply` now.** The *rules* it found are in this repo's `redact.py`, unchanged and
duplicated verbatim on both sides. That asymmetry is worth saying out loud: this repo holds the mail
that leaks, and the other one holds the scanner that finds the next leak. If you widen a pattern
here, the artefact-level check that would catch you getting it wrong is a `git clone` away.

**Scan the artefact, not the code path.** `bin/corpus_audit.py` exists for this: the INV-8 sentinel
proves `write_message` *calls* the scrubber, which is a different claim from "the patterns match
real text". Every one of the three was found by reading the bytes of a real database, and none by
reading the regex. Run it after every backfill — the backfill now runs it itself and adopts its
exit code.

- The `-p` flag pattern must keep its `(?<![\w-])` lookbehind. Without it, `-p` matched inside
  `pf-m-primary` and silently rewrote captured 3scale DOM — corrupting the fixtures Page Objects are
  built from.
- **32-hex is genuinely ambiguous**: a 3scale User Key and a CloudFront asset digest are
  indistinguishable by shape. The redactor over-redacts asset URLs on purpose. So the fixture
  integrity test checks only *selector-bearing* attributes (`class`, `id`, `name`, …) for redaction
  markers, and a separate test asserts no bare 32-hex survives in element **text**, which is where a
  real User Key would land.

- **Never anchor a secret pattern with `\b`.** `_` is a word character, so `<32-hex>_` has no word
  boundary and `\b[0-9a-f]{32,}\b` never fired. A live Developer Key was written into the corpus as
  `__developer_key:c4f1a2…9d0b__initiator_id:…` — the shape html2text produces from an HTML
  credential mail. Delimit on "not another hex digit" instead. The same `\b` bug was in the UUID
  (Authenticator Key) pattern.
- **The content class and the delimiter are independent rules.** Widening the class to
  case-insensitive hex while *also* widening the lookarounds to `[0-9a-zA-Z]` silently undid the fix
  above: `key=<hex>X` stopped matching, because a trailing letter then blocks it. Caught only
  because the adjacency cases were parametrised.
- **Case matters and lowercase-only is not enough.** `[0-9a-f]{32,}` missed 465 uppercase
  `JSESSIONID=DC3158…9CD1` values pasted inside curl commands. A session id is a bearer credential
  in capitals too.
- **The threat model was wrong, not just the patterns.** The three values this pipeline *issues*
  (User Key, Authenticator Key, Initiator ID) are not the only secrets in the mailbox. Developers
  paste whole curl commands and source files into support mail. A survey of one real corpus found
  **2,950** `secret-key:` request signatures (base64, so no hex rule reaches them), 26 JWTs, 4
  `api_key=` values, 2 AWS session tokens, and **2 PEM private key blocks** — somebody emailed a
  private key. Nothing about our own credentials would have prompted a PEM rule.
- **Label these; do not match base64 by shape.** A bare base64 rule matched 16,233 innocent strings
  in that corpus — image data, encoded URL parameters, tracking pixels. Redacting the corpus into
  uselessness protects nothing. The labelled rules retain **99.6%** of the text while taking every
  measured shape to zero.
- **A sixth incident, same family: the label may carry its own closing quote.** In a JSON body the
  real text is `"initiator_id": "9000041965"` — the character after the label is `"`, not the
  separator. The label group allowed only `\s*(?:[=:]\s*)?`, so matching stopped at the key's quote,
  `(?P<quote>)` ate it, and the value group met `:` instead of a digit. **73 live Initiator IDs
  reached the corpus this way.** Every unit test used the unquoted prose form (`initiator id =
  6000005341`) and stayed green throughout. `["']?` before the separator is the whole fix. Partners
  paste Python dicts (`'initiator_id': '…'`) as often as JSON, and one wrote `"initiatorid"` with no
  separator at all — all three forms are now parametrised in `test_redact.py`.
- **Those 73 values were in the file, and are not any more — CLEARED 2026-08-10.** Redaction runs at
  write time, so fixing the pattern stopped new leaks but did nothing about old ones. The clean-up
  was three steps and the middle one is the lesson: re-scrub 523 rows, watch 64 distinct values drop
  only to **32** because an UPDATE leaves the old bytes in freelist pages, then `VACUUM` to take it
  to **0**. `PRAGMA secure_delete=ON` now runs in `_connect()` so a future re-scrub does not need
  the VACUUM — it is per-connection, unlike `journal_mode`, which is why it belongs there and
  `journal_mode` does not. `bin/corpus_audit.py` **exits 0 on the current corpus**, genuinely.
  `bin/corpus_rescrub.py` is the tool; its backup file is a plaintext copy of exactly what was
  removed, so delete it afterwards.

  The reason it read PASS *before* the clean-up is the part still worth keeping: the audit's own
  `LABELLED_INITIATOR` rule was written independently and made the **identical** assumption —
  `initiator[\s_]*id\s*[:=]?\s*\d{10}` also stops at the JSON key's quote. Two authors, two
  patterns, same blind spot. The audit is a second opinion only about shapes somebody already
  thought of. **A green audit is still not proof of a clean file** — and now that the corpus really
  is clean, a green audit and a vacuous one look identical, so the audit must fail rather than pass
  when it finds nothing to scan.
- **Incident eight, and the first one whose cause was structural rather than a missing character.**
  9 live Developer Keys (22–31 hex) and ~20 `secret-key` values sat in the corpus. Two causes:
  there was **no labelled `developer_key` rule at all** — the assumption was that a key we *issue*
  is always 32 hex and caught by shape, and a partner pasting a hand-typed curl breaks that — and,
  worse, the labelled rule ended with a **`(?P=quote)` backreference**.

  **That backreference made the redactor fail OPEN.** Any value the allow-list class could not span
  meant the closing quote was never reached, so the match was *abandoned* and the key was not
  partially redacted — it was not redacted at all. Each widening revealed the next unpredicted
  character, all found only by re-scrubbing and re-auditing the live corpus:

  | shape | what broke |
  |---|---|
  | `developer_key: 7a21c9e0…51b3d` (27 chars) | under the 32-hex floor, no labelled rule |
  | `"secretkey":\n"XcsUlfG…YlQ%3d"` | `%` — URL-encoded `=` |
  | `"secret_key":"msrnz…\/XnuWfx…"` | `\` — JSON-escaped forward slash |
  | `"secret-key":"tKtUS…zP/ 6Tanbw…"` | a space — base64 line-wrapped |
  | `'secret-key': 'g6QQ7ff…XXX’` | `’` — a curly apostrophe closing the string |

  The fix is deleting the backreference and defining the value by **what terminates it** (a negated
  class) rather than what it may contain. `_keep_label` only ever read `label` and `quote`, so the
  backreference bought nothing. A digit requirement on 8–11 char values keeps
  `secret-key: 6b9S3r4CfQ` caught while `"secret-key": secret_key` in pasted code stays readable.

  **`bin/corpus_audit.py` reported PASS the whole time**, because its rule was also 32-hex — the
  third time two authors wrote the same blind spot independently, after `LABELLED_INITIATOR`'s quote
  and its hyphen. Its new `LABELLED_KEY` rule is deliberately *not* a copy, and the residue is
  explained by `EXPLAINED_KEY_VALUES` — a hand-reviewed **literal list**, not a rule, precisely so
  it cannot share a blind spot. Anything not on the list fails.

  **Two of the nine reconstruct a whole key between them**: a 26-char fragment and a 31-char
  fragment of the same value, in different threads. **Length is not a safety property.**

- **Labelled base64 still escapes inside a JSON array.** A live `secret-key` survives as
  `["developer_key: ...","secret-key: F8+BIDvtn/gL...","content-type: ..."]` — the rule expects a
  header line, not an array element. Same lesson a seventh time: the pattern described the shape we
  write, not the shape a partner pastes.

When byte-scanning a database, decode with **latin-1, never `errors="ignore"`**. Dropping non-UTF8
bytes splices neighbouring fragments and manufactures matches: the first audit reported 2,704
suspicious 32-hex strings, of which 2,913 of 2,914 were two adjacent 16-hex Gmail ids joined by the
decoder. Exactly one was real, and one was enough.

Before committing captured fixtures, read them. `tests/unit/test_invariants.py` catches the known
shapes, but a real accounts listing contains real partner names.

## The corpus's own redaction incidents, kept here

These four were found while building the Phase 2 corpus and every one of them is a `redact.py`
rule that ships in **this** repo. The clean-up ran over the corpus tree, which lives in
`server_issue_reply` now — but the rules are shared code, so the reasons for them have to be
readable from here or the next person widens a pattern without knowing what it is holding back.

### Customer PII: 221 mobiles and 175 Aadhaar numbers — CLOSED 2026-08-14

Found 2026-08-13 while checking what redaction does to the reference guides, and the Aadhaar half
found the next day inside the diff that confirmed the first fix. Both rules shipped, both cleanups
run, **0 remaining across the whole tree** including `excluded/` and `docs/`. Four things went
wrong in a row and each is worth keeping.

`redact.py` scrubs a mobile under `initiator_id`, `mobile_number` and `initiator_number`. It does
not scrub one under the bare label **`mobile`** or **`customer_id`**, and those are the labels the
DMT and AePS APIs actually use for the end customer:

```
"mobile": "9155927131"          -> unchanged
customer_id=8000068275          -> unchanged
"customer_id": "9000070584"     -> unchanged
"customermobilenumber": "…"     -> ***REDACTED***   (this one works)
mobile number 9155927131        -> ***REDACTED***   (and this one)
```

Measured over the live tree: **221 distinct numbers across 414 files** — 349 in `corpus/pairs/`,
65 in `corpus/excluded/`. These are **walk-in customers of our partners' agents**, pasted into
support mail inside request bodies. Third-party PII, not our credentials, which is why every
existing INV-8 scan reports PASS: `bin/corpus_audit.py` looks for credential *shapes* and a bare
10-digit number is not one.

This is the fourth instance of the one shape of mistake `bin/corpus_audit.py` already records —
*the pattern describes the tidy form, and real mail is not tidy* — except here the gap is the
**label vocabulary** rather than the separator or the delimiter.

**Done 2026-08-14 — the `customer_mobile` rule.** A separate pattern rather than three more
alternatives inside `initiator_id`, for two reasons. The name has to stay honest: this is a third
party, neither us nor the partner. And **the value class has to be narrower.** `initiator_id`
accepts `\+?\d[\d\s-]{8,14}\d`, which is right for a labelled partner number and wrong here —
measured over the live tree, `customer_id` carries a 10-digit mobile 277 times, an 8-digit user
code 10 times, a 9-digit code 5 times and a 4-digit value 3 times. Those last three are account
and reference numbers, i.e. the searchable content of a support reply, and the module docstring's
rule applies: destroying the corpus to protect it is not a trade worth making. So the rule matches
an Indian mobile and nothing else — leading `6-9`, exactly ten digits, not a slice of a longer run.
Both directions are pinned by tests: 11 real leak shapes scrubbed, 9 legitimate values untouched.

**The 414 files were cleared on 2026-08-14.** `bin/corpus_rescrub.py --write`, in two passes —
see below for why it took two. **0 remain across the whole tree.**

**Order matters: this landed before the next Gmail backfill on purpose.** Running the backfill
first would have added more unscrubbed numbers to the pile being argued about.

### The rescrub was skipping the archive, and reporting success

The first pass cleared 1,410 rows and left **79 files dirty** — every one of them in
`corpus/excluded/`. `bin/corpus_rescrub.py` called `load_tree(...)` without `with_excluded=True`,
so the archive was never read, never scrubbed and never rewritten, and the tool then printed its
totals as though it had covered the corpus.

An archived pair is still real partner mail. That is precisely why `bin/corpus_audit.py` scans
`excluded/` — the two tools disagreed about what the corpus *is*, and the scrubber had the smaller
answer. One argument is the whole fix, because `_emit_pair` already writes an archived pair back to
`excluded/` rather than un-archiving it. Both halves are now pinned by tests.

**`emit_all` had the same shape of hole: no `docs` branch.** "Rewrite the tree from memory" meant
two thirds of it. It bites specifically here because `load_tree` scrubs a guide *on the way in* —
so memory is always clean, a diff against memory can never show that the file on disk is not, and
emitting is the only thing that moves it. `doc_sections` was in the rescrub target list and had
been quietly reporting `0` for that reason; it is out of the list now, with the guides re-derived
from their PDFs instead, which is a real re-ingest and costs 16 seconds.

### Then the mobile fix exposed an Aadhaar leak

Reading the golden diff to confirm the mobile pass, one line showed both at once:

```
{ "mobile" : "***REDACTED***", "aadhar" : "400000001744" }
```

**No rule for Aadhaar existed at all** — 175 distinct 12-digit values across 537 files, submitted
for DMT and AePS KYC and pasted into support mail beside IFSC codes and account numbers. India's
national identity number, and the most sensitive value the corpus held. The redactor had grown
around the three credentials Phase 1 issues, then around what partners paste; a *customer's*
national ID is neither, so nothing had ever looked.

The rule takes `aadhar` (802 of 875 occurrences — the API's spelling) and `aadhaar`, with the
`_no`/`_number`/`_card` suffixes, and a value of **12 digits beginning 2-9**, which is UIDAI's own
rule. Narrow deliberately: a bare 12-digit pattern would take amounts and reference numbers with
it. It also leaves the RSA-encrypted, base64 `aadhar` field the AePS flow requires — that is
ciphertext, not twelve digits, and erasing it would destroy the sample a partner is asking about.

### What the cleanup cost retrieval: nothing

`corpus/golden/` now differs in 4 files, and the delta is fully characterised:

- **ranking, pair ids and verdicts: identical** across all 20 questions
- **every draft output: byte-identical**
- scores move in the **6th decimal** (`-12.530984` → `-12.530988`) because `avgdl` shifted by a few
  characters, which is global by construction
- three search files show a value that is now redacted

**The baseline was deliberately NOT re-frozen.** `freeze_golden.py` refuses to overwrite it, and
that guard is a speed bump somebody put there on purpose. Re-freezing destroys the original
permanently — `corpus/golden/` is gitignored, so there is no copy. The known 4-file delta above is
the thing to compare against until an owner decides to re-take it.

One value in the diff is worth keeping in mind. `reusable_form` had been rendering that mobile as
`<their-code>` at display time, so search output *looked* clean while the file held the number raw.
Placeholdering is presentation; it is not redaction, and it will hide a leak from anyone reading
output instead of the artefact.

## Conventions

- `config.py` is the only module that touches `os.environ`; everything else receives config as an
  argument. This is asserted by test and is what makes the rest testable without monkeypatching.
- Models are frozen with `extra="forbid"`. A silently-accepted misspelled field is how a credential
  ends up empty in a rendered email.
- Docstrings explain *why*, especially where the code looks wrong. Several comments record a bug that
  the current shape prevents — keep those when refactoring, or the reason is lost.
- Email templates live in `src/eko_provision/templates/` as Jinja files with golden-file tests in
  `tests/fixtures/golden/`. Changing wording means regenerating the golden file, so the diff is
  visible.
- The `credentials.txt.j2` layout has a blank line between every logical line. That is not
  decorative: the real mail is composed in Gmail's rich-text editor where each line is its own
  paragraph.
- **Credentials and identity are two different concerns, and `redact.py` handles only the first.**
  It removes credentials on the write path (INV-8) — it does nothing about real partner names, email
  addresses, domains, IP addresses or user codes, which are ordinary content here and are what the
  API's hand-listed response models exist to keep out of a browser. Identity *masking*, for text
  drawn from somebody else's mail, is Phase 2's problem and lives in that repo.
- **`requirements.txt` was trimmed at the split, deliberately rather than by omission.** `pandas`,
  `openpyxl`, `xlrd`, `dateparser` and `python-dateutil` had no importer here;
  `email-reply-parser`, `beautifulsoup4`, `html2text`, `scikit-learn`, `rapidfuzz` and `pdfplumber`
  are the corpus's text and retrieval pipeline. The manifest names what it dropped and
  `tests/unit/test_independence.py` asserts they stay out — a merge from the other repo's manifest
  is how a browser driver and a scikit-learn build arrive on the box that sends live credentials.
