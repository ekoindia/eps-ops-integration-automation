# Eko provisioning dashboard

An internal operations console for the service in `../server` — the one that watches a
mailbox for partner onboarding approvals and turns each one into live API credentials,
unattended, hourly, with nobody reading the mail before it goes out.

**The system is quiet by design. A good day has nothing happening.** This dashboard's
job is to make "quiet and healthy" visually distinct from "quiet and broken". That is
the liveness tile on the status board; everything else is in service of it.

It competes with `ssh` + `tail -f`, and that incumbent is genuinely good at
investigation — so the request detail screen is the one that has to earn its place.

---

## Quick start

```bash
# 1. the provisioning backend, from the repo root
cd server_creds_share
.venv/bin/uvicorn eko_provision.api:app --host 127.0.0.1 --port 8080

# 2. the dashboard
cd client
npm install
npm run dev            # http://localhost:5173
```

Node 20+. `npm` (there is no pnpm on this machine).

**There are two backends and each is optional.** The dashboard probes them separately;
a service that does not answer costs its own rail icons and nothing else.

| backend | port | package | screens |
|---|---|---|---|
| provisioning | 8080 dev / 8091 rack | `eko_provision` (`server_creds_share`) | board, requests, attention, activity |
| issue diagnosis | 8093 | `server_issue_reply3` | replies, topics, decision log, waiting, check our logs, endpoints |

There was a third — the corpus / LLM API on 8092, package `eko_corpus`, which belongs to
`server_issue_reply` (**reply2, not in this checkout**). Nothing in this working tree
could start it, so the Support assistant screen reading it was permanently dark. It was
removed on 2026-09-18 and is in `git log` if reply2 ever comes back.

To run the dashboard against real diagnosis data, that API needs the dev origin in its
CORS allowlist. `API_`-prefixed environment variables override its `.env`, so a second
read-only instance does the job without editing anything:

```bash
cd server_issue_reply3 && API_CORS_ORIGINS=http://localhost:5200 API_PORT=8095 \
  .venv/bin/python -m uvicorn --factory app.api.factory:create_app --port 8095
cd client && VITE_REPLY3_API_BASE_URL=http://127.0.0.1:8095 npx vite --port 5200
```

### Scripts

| script | what it does |
|---|---|
| `npm run dev` | Vite dev server on 5173 |
| `npm run build` | typecheck, then a production build |
| `npm run test` | Vitest |
| `npm run check:tokens` | fails if any literal colour appears outside `design/` |
| `npm run verify` | all three of the above, in order |
| `npm run gen:api` | regenerates both `src/api/schema.*.d.ts` from live `/openapi.json` |

`src/api/schema.provision.d.ts` and `schema.reply3.d.ts` are generated and **committed**.
Do not hand-edit them; run `npm run gen:api` against running backends instead (or one at a
time — `gen:api:provision`, `gen:api:reply3`), or the types go stale silently.

`schema.provision.d.ts` is stale: it still declares nine `/api/v1/corpus/*` paths from
before the 2026-08-17 split. Nothing consumes those path types, but regenerate it the next
time the provisioning API is running.

---

## Deploying

```bash
node scripts/deploy_rack.mjs            # show the plan, transfer nothing
node scripts/deploy_rack.mjs --deploy   # verify, build, rsync
```

**Plan-only by default**, the same shape as `server_creds_share/scripts/deploy_rack.py`,
and it verifies before it builds — shipping a bundle whose tests were never run is how a
screen that cannot render reaches the box that answers partners.

It writes **one directory of static files** and touches no backend: not their `.env`, not
their cron entries, not nginx. `RACK_HOST`, `RACK_PORT`, `RACK_USER` and
`RACK_DASHBOARD_DIR` come from `.env` — note the last one is its own key and deliberately
not `RACK_DIR`, which is a Python package's deploy target that a static-file sync would
overwrite. On the rack today `RACK_DASHBOARD_DIR` is
`/home/sourya/redhat_api_automation/client/dist`.

**It needs key-based SSH.** It shells out to `rsync -e ssh`, which cannot take a password
non-interactively, and the rack is configured for `RACK_PASSWORD`. Either add a key, or
transfer with paramiko the way `server_creds_share/scripts/deploy_rack.py` does — that
script is the working reference for this box.

### How the rack actually serves this — verified 2026-09-18

Written down because "off-repo" and "undocumented" are different things, and because an
earlier version of this section described a layout the box does **not** use.

The dashboard is **not** served by nginx from disk. It is served by a plain
`python3 -m http.server 4173 --directory dist`, started from `client/` by an `@reboot`
crontab entry and kept alive by `redhat_watchdog.sh`, which curls `:4173` every two
minutes and relaunches it if it is down. nginx on `:8080` proxies `/redhat-dashboard/`
to that. So **the deploy target is `client/dist` itself** — there is no separate web
root, and nothing needs restarting after an upload, because `http.server` reads from
disk per request.

| path | serves | state |
|---|---|---|
| `/redhat-dashboard/` | `http.server` on `:4173` ← `client/dist` | working |
| `/redhat-api/` | provisioning API on `:8091` | working |
| `/redhat-reply3-api/` | reply3 operator API on `:8093` | **not wired** — returns 301 |

`/redhat-reply3-api` has no working location block and `:8093` has never listened on that
box: `fastapi` is not installed in reply3's venv (the `api` extra was never added there),
and `redhat_watchdog.sh` does not watch that port. Standing the reply screens up in
production therefore needs three things nobody has done yet:

```bash
# 1. the web stack, in reply3's venv
cd /home/sourya/redhat_api_automation/server_issue_reply3 && .venv/bin/pip install -e '.[api]'

# 2. the service, and a watchdog entry so it survives a reboot
nohup .venv/bin/python -m uvicorn --factory app.api.factory:create_app \
    --host 127.0.0.1 --port 8093 >> data/logs/api_bg.log 2>&1 &

# 3. the nginx location — needs root
location /redhat-reply3-api/ { proxy_pass http://127.0.0.1:8093/; }
```

Until then the reply screens correctly report "the diagnosis service is not answering",
and the provisioning half of the dashboard is unaffected.

The watchdog also still restarts `server_issue_reply` (the corpus, on `:8092`) from a
repo that is no longer part of this system. That entry and the `/redhat-corpus-api`
location are both dead and can go whenever somebody is in there.

Ports differ from local: nginx owns 8080 on that box, so the provisioning API is on
**8091** there and **8080** here. The dashboard never needs to know — `.env.production`
names proxy paths, not ports.

## Troubleshooting

### Every request fails and the browser console blames nothing in particular

**This is CORS, and the browser's error will not mention this API at all.**

The server allows no origin unless one is configured. Add the dashboard's origin to
`server/.env`:

```dotenv
API_CORS_ORIGINS=http://localhost:5173,http://127.0.0.1:5173
```

then **restart uvicorn** — the value is read at startup. There is no wildcard.

You can confirm it took effect without a browser:

```bash
curl -s -i -H "Origin: http://localhost:5173" http://127.0.0.1:8080/health | grep -i access-control
```

A working setup prints `access-control-allow-origin: http://localhost:5173`.
`GET /api/v1/config` also reports the configured list, and the Settings screen shows it.

### The API is on a different host or port

```bash
VITE_API_BASE_URL=http://127.0.0.1:8091 npm run dev
```

The rack runs the API on **8091**, not 8080 — nginx already owns 8080 there.

### Everything 401s

Sign in again. Since 2026-09-21 authentication is a bearer token from
`POST /api/v1/auth/login`, held in `localStorage` under `eko.token` and sent as
`Authorization: Bearer <token>`. There is no refresh: the token expires (twelve hours by
default) and the next 401 clears it and returns you to the login form.

Both backends verify with the **same** `JWT_SECRET`, so one login covers the dashboard.
If only one of the two is 401ing, their secrets have drifted apart — that is the failure
this design trades for the convenience of a single sign-in.

If the server has no `JWT_SECRET` configured, auth is off, `/health` reports
`auth_enabled: false`, and the dashboard never shows a login form at all. An account is
created on the server with `bin/manage_users.py add <email>`; no request creates one, so
a box with an empty accounts database answers 401 to every password.

---

## How it is built

- **Vite + React 18 + TypeScript**, strict.
- **TanStack Query** for every read — polling, `staleTime`, refetch-on-focus and
  pause-when-hidden, all four of which this app needs.
- **Plain CSS**: `design/eko-factory.css` plus a CSS module per component. No Tailwind,
  no component library. The design kit *is* the system.
- **No state library.** TanStack Query holds server state; `useState` holds the rest.
  The only client state worth persisting is the session token and the theme. The token
  lives in `api/session.ts` as a module-level store with subscribers rather than in React
  state, because `apiFetch` has to be able to clear it on a 401 from outside any
  component — every screen then falls back to the login form at once.

```
design/eko-factory.css     the tokens — the ONLY place a colour value may appear
src/api/                   generated schema, fetch client, ApiError, query hooks
src/domain/                stage families, IST time, the liveness heuristic, gates
src/components/            the design-kit primitives
src/features/RunControls   the one dangerous control
src/features/replies.module.css  the shared vocabulary of the three reply screens
src/screens/               the screens
```

### The sidebar has three states, and only one of them costs React

The shell is a labelled sidebar and a content pane inside one rounded sheet floating on
the page background.

| width | sidebar |
|---|---|
| ≥ 1101px | labelled, 248px |
| 721–1100px | collapsed to 64px icons — **pure CSS**, no state, no resize listener |
| ≤ 720px | off-canvas behind the header's Sections button |

Only the off-canvas state is in React, because it needs `aria-expanded` and has to close
itself on a route change. The item's `aria-label` stays even though the label is now
visible text: it is what carries the badge's meaning ("— work is waiting") into the
accessibility tree, and it wins over content, so the collapsed and labelled rails have
exactly the same accessible names.

Two things the sheet does not do, each for a reason worth keeping:

- **It does not clip its corners with `overflow: hidden`.** That would make it a scroll
  container, which kills `position: sticky` on both the sidebar and the header, and
  clips the skip link off-screen where no keyboard can reach it. The corner pieces round
  themselves individually.
- **It puts no max-width on the content.** The request, decision and endpoint tables want
  every pixel; the sheet's gutter is the frame.

The bands carry no visible heading, unlike most sidebars of this shape. Ours are named
after their backend and two of them contain an item of the same name, so a heading would
print "Provisioning" directly above "Provisioning". The hairline and the `role="group"`
accessible name say it without the repetition.

`OperationsScreen.module.css` collapses its two columns at **1140px**, not 900px. That
number is a viewport query standing in for a container width, so it had to move when the
sidebar went from 64px to 248px.

### Charts: three primitives, one contract

`StackedBar` (a distribution as one line), `ColumnChart` (a categorical distribution as
vertical bars) and `Gauge` (the same segments as an arc, with a number in the middle).
`Gauge` takes `StackedBar`'s own `BarSegment[]`, so a call site can swap one for the
other without touching the data.

All three keep the same contract, and it is the reason they are components rather than
markup in a screen:

- `role="img"` with a **summary** `aria-label`, never an enumeration. The list beneath is
  the accessible enumeration; repeating it in the label makes a screen reader read every
  count twice.
- A zero total renders **nothing at all**, not an empty track, which reads as a loading
  skeleton.
- Tone is a `Family` passed by the caller and never derived from the value — zero is the
  good answer on a backlog tile and the bad one on a throughput tile.

`ColumnChart` diverges from the other two in one place, because its axis is categorical
rather than a total: **zero columns are kept**. A stage that is empty this week is
information, and dropping it would be a lie about the axis. Its bar takes the track's
grey rather than its family colour, so a `0` against "Needs you" is not a red stub.

### Filled cards

`Card` takes `tone="accent" | "ink"`. The tone re-points the ink and line tokens its
children already read, so `Kicker`, `Figure`, `Timestamp` and a quiet `Button` invert for
free and no component gains an "on dark" variant. A toned card takes no `edge` and
nothing inside it takes a `family`: the fill is the tone.

- **`accent`** is `--brand-strong` with `--surface` text: 4.69:1 in light and 4.60:1 in
  dark, and it passes both only because `--surface` flips with the theme. `--brand` +
  white is 3.34:1 and fails. There is deliberately no muted tier on this tile — dimming
  the label toward the fill by even 8% drops it to 4.16:1 — so hierarchy there is carried
  by size and weight.
- **`ink`** uses the `--inverse-*` triple, the only tokens whose light and dark values
  are *not* opposites. A dark card cannot be built from `--ink`, which is near-white in
  the dark theme: the same element would read calm by day and be the brightest object on
  the board at night.
- At most **one** `accent` per view, and it marks a *role*, never a value. A tile that
  fills when its number is non-zero is deriving tone from data.

`npm run check:tokens` also fails on named colours (`white`, `black`, …) on any line
setting a colour, on `oklch()/lab()/lch()/color()`, and inside `.svg` files. `color-mix()`
is the sanctioned way to derive a translucent or blended value from a token and is not
caught.

### Thirteen routes, in four bands

Every route declares which backend it reads and which rail band it sits in
(`shell/navigation.tsx`). The shell hides a rail icon when that service does not answer,
so nobody navigates to a screen whose only possible content is a failure — and a band
whose every route is withdrawn renders nothing at all, separator included.

The bands are the point: each pipeline gets a board, a list and a waiting queue, in that
order, so the shape of the rail says which backend a screen reads before anything is
clicked.

| route | screen | backend | band |
|---|---|---|---|
| `/` | Both pipelines, right now | — | overview |
| `/provisioning` | Approvals into credentials | provisioning | provisioning |
| `/requests` | Requests table | provisioning | provisioning |
| `/requests/:cspCode` | Request detail | provisioning | *(unrailed)* |
| `/attention` | Phase 1 work queue | provisioning | provisioning |
| `/activity` | Full activity feed | provisioning | provisioning |
| `/replies` | Sent, not sent, and why | reply3 | replies |
| `/replies/topics` | What partners write about | reply3 | replies |
| `/replies/log` | One row per ticket and diagnosis | reply3 | replies |
| `/replies/waiting` | Threads no run will touch again | reply3 | replies |
| `/replies/logs` | Threads where the fault may be ours: what to search our server logs by, and a "Logs checked" mark with a note (2026-10-08) | reply3 | replies |
| `/endpoints` | What the diagnosis engine knows | reply3 | reference |
| `/about` | What this dashboard watches | — | reference |
| `/settings` | API key, theme, gates, runtime config for both | — | reference |

`/diagnosis` and `/support` redirect: the first was one 700-line screen that became the
three `/replies/*` above, and the second read a backend that is not in this checkout.

### Two grains, and why both are shown

`/replies` counts **threads**; `/replies/log` counts **decision rows**. On the live store
that is 60 against 109, because a thread is decided again whenever its evidence changes.
Each screen says which it is counting. A board that mixes them reports "2 of 109
answered" about a box that answered 2 of 60 partners.

Two outcome classes are **not counted anywhere on screen**, and `/replies` says so:
`withheld_not_armed` and the `skipped_*` codes are never written to the store. They are
in the run log and nowhere else.

Plus `/dev/kitchen-sink`, which renders every primitive in every state. It is kept on
purpose: it is how token discipline and both themes get verified in ten seconds.

---

## Things that look like bugs and are not

Each of these was a deliberate decision. Changing one back is a regression.

- **`BLOCKED` is amber and reads "Waiting on a gate".** It is a work queue, not an
  error — on production every partner needing a new account lands there. Painting it
  red makes the board red most weeks, and a board that is always red stops being read.
- **`FAILED` is amber and reads "Will retry".** It is self-healing: the next hourly run
  resumes it. Red is reserved for `PARKED`, `QUARANTINED`, unresolved intake and the
  missing-Gmail-token banner — the four things that genuinely need a person.
  `src/domain/stages.ts` carries this as a single documented override, with a test.
- **`needs_attention` comes from the API and excludes `BLOCKED`.** It is not recomputed
  client-side.
- **The intake queue is oldest-first** while every other list is newest-first. The
  oldest mail is closest to falling out of the seven-day Gmail search window. Sorting
  is by `first_seen_at`, never `internal_date` — that is an RFC-2822 string and sorts
  alphabetically, so August would land before February.
- **There is no bulk revive and no bulk resolve.** A bulk revive is how three broken
  requests become thirty-three browser launches against the shared 3scale account.
- **There is no "Add IP" form and no send button.** Both are deliberate absences in the
  API, not gaps in the UI.
- **There is no run-history screen.** Run jobs live in server memory and vanish on
  restart; an empty list after a restart is correct.
- **`completed_last_24h: 0` is healthy** and is not styled as a broken hero metric.
- **A `COMPLETED` row can still carry a `last_error`** from an earlier attempt, so the
  detail screen collapses it and labels it as history rather than as a fault.
- **The BM25 `score` is never rendered as a confidence percentage.** More negative is
  better, so a 0–100 bar would invert the meaning. A rank is shown instead.
- **A refusal on the diagnosis screen is gold, not red.** The same reasoning as
  `BLOCKED` above: a refusal is that pipeline working correctly — it declined to answer
  rather than guess. On the box this was built against, 41 of 109 decisions were
  refusals. Red is kept for `send` (a delivery that half-happened and may have reached
  the partner) and `failed`. `src/domain/outcomes.ts`, with tests.
- **The `drafted` outcome carries a sentence written here, not one from the API.** It is
  the largest bucket in the store and `/api/v1/meta` has no entry for it, because the
  pipeline stopped writing it when drafting became direct sending on 2026-09-09. The API
  correctly answers "no description recorded for this outcome"; showing that as the
  reason for 57% of the rows would not be correct. See `SENTENCE_OVERRIDE`.
- **The diagnosis group filter has no "older vocabulary" option.** Server-side that
  filter is a code *prefix* and `other` prefixes nothing, so asking for it returns an
  unfiltered page dressed as a filtered one. Historical codes are reached by picking the
  exact outcome instead.
- **A Guide-sourced endpoint shows its parameters with "primary input only" beside
  them.** `enumerates_parameters` is false for those rows: the Guide states a path, a
  method, one primary input and a worked example, and never claims to list the whole set.
  The full explanation appears once above the table, not on all 25 rows.
- **The diagnosis screen makes no staleness judgement.** The board can call silence a
  fault because it knows its cron (hourly, 09:00–19:00 IST). reply3's schedule is not
  served by its API, so a threshold here would be invented — and would warn on a
  healthy box.

## The dangerous control

`POST /api/v1/runs` starts the same run the cron starts. With the gates on, that
creates a 3scale account and emails live production credentials to a partner, with
nobody reading it first.

- `dry-run` is the primary button and the default.
- `run-once` is the danger variant, behind a sheet stating in concrete words that it
  can email production credentials, and listing the four current gate states.
- When `trigger_enabled` is false the buttons are **disabled with the reason as visible
  text**, never live buttons that click into a 403.
- Never auto-triggered, never retried, never bound to a keyboard shortcut.

reply3's run trigger (`features/Reply3RunPanel.tsx`) looks the same and is **not** the
same, which is why it is a separate component. No mode reachable over HTTP can arm a
deployment that is not already armed: `--send` is unreachable, and `dry-run` passes
`--no-send`, which forces sending off whatever `.env` says. So its confirmation sheet is
conditional — on an unarmed box neither button can deliver anything and a red button
with a scary sheet would be theatre; on an armed box, "Run" starts early the same run
cron would have started, and the sheet says exactly that. Both buttons share one visible
disabled reason rather than printing the same sentence twice.

## Design rules the code enforces

- **No literal colour outside `design/`.** `npm run check:tokens` walks `src/` and
  fails on any hex or `rgb()`/`hsl()`. It runs first in `npm run verify`.
- **Spacing is the 8pt scale** (`--s-1` … `--s-7`); radii climb with the container
  (chip 4, control 8, card 12, sheet 16).
- **Facts are mono with tabular numerals** — codes, ids, timestamps, counts, run
  output. Prose and headings are sans.
- **One primary-orange button per view, always on the safe path.**
- **Both themes ship.** `<html data-theme="dark">`; the choice persists in
  `localStorage` and is applied before first paint so the board never flashes.
- **No emoji anywhere in this UI.**
