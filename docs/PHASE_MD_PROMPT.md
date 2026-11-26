# PHASE MD — the Phase 2 corpus moved from SQLite to `.md` files

> ## ⚠ THIS IS A RECORD. THE WORK IS DONE. DO NOT EXECUTE IT.
>
> Written 2026-08-12 as a brief for glm-5.2; the owner asked for direct implementation instead, and
> it shipped on **2026-08-13**. `corpus/support.sqlite3` is deleted, 10,783 markdown files are in
> its place, and the golden acceptance diff is byte-identical.
>
> It is kept because §3 and §5 are the *measured* reasons the round trip is exact, and `CLAUDE.md`
> cites them. **Re-running the instructions below would migrate an already-migrated corpus.**
>
> ### What it got wrong, corrected here rather than quietly edited
>
> - **§5.2 predicted ~9 files would need the `{literal:N}` fallback. The real number is 18.**
>   The estimate came from counting message bodies with a bare `---`; it missed pair *questions*,
>   which are 11 of the 18.
> - **It did not anticipate a bare `\r`.** `messages.recipients` carries one on 9 rows — a folded
>   RFC 2822 header — and Python's universal-newline translation turns it into `\n`, silently
>   losing a byte. Found by a field-by-field round-trip check, invisible to every other test. All
>   file I/O in `mdstore.py` is therefore **binary**, not text mode. `read_text(newline=…)` was not
>   an option: it does not exist on the rack's Python 3.12.
> - **§6's blocker list was complete but not exhaustive.** Two more surfaced during the work: the
>   duplicate-group representative must be chosen in `(replied_at, pair_id)` order to match
>   `curate_rows` (sorting by id picks a different survivor for 1,470 rows, and `search_curated`
>   filters on `duplicate_of IS NULL`), and `replace_document` was writing reference guides to
>   memory only — a silent data-loss path, fixed 2026-08-13.
>
> ### What it got right and is worth reading
>
> §3.2's hazard tables, §4.2's newline rule, and §6.1–6.7. Every one of those was a real trap.

---

## 1. The deliverable

`corpus/support.sqlite3` (61 MB) holds the support-reply knowledge base: 3,603 threads, 20,146
messages, 7,179 Q/A pairs, one curation verdict per pair. Two things come out of it — the reply we
would offer a partner (`bin/corpus_draft.py`), and the recorded decision *not* to reply, with a
reason (`curated_pairs.verdict` + `reason`).

The stated purpose of storing every do-not-reply row is to answer *"why was this one left out?"*
(`CLAUDE.md`, "Curation"). Today that question needs a SQL client, and `replace_curation()`
(`store.py:458`) wipes all 7,179 rows on every pass — so a human who disagrees with a verdict has
nowhere to record the disagreement. Markdown files make the knowledge base readable, greppable and
hand-correctable.

Decided with the owner, not open for re-litigation:

- **`.md` is the only thing on disk.** No `.sqlite3` file anywhere under `corpus/` when this is done.
- **Hand edits are authoritative and survive a re-curate.**
- **Everything moves** — threads/messages *and* pairs/curation.

**Both outputs must be unchanged.** The draft body, its `source_pair_id`, `source_thread_id`,
`verdict`, BM25 score and `review_notes`; and every verdict/reason. §7 makes that a mechanical diff
rather than a judgement call.

---

## 2. The approach

**Keep `CorpusStore`'s SQL and schema; make the database ephemeral.** Each command reads the `.md`
tree and bulk-loads it into an in-memory SQLite, then `search_curated`, `search`, `rows`, `counts`,
`curation_counts` and `messages_in` (`store.py:644-757`) run verbatim.

This is what preserves the BM25 score — it is still `bm25()` over the same FTS5 document set — and it
keeps the blast radius off the query layer.

Verified during planning. **Build on these; do not re-derive them:**

- FTS5 merge/optimize state does not affect `bm25()`. A fresh in-memory rebuild produced a
  byte-identical `averages` record and identical scores and ordering on 10 real queries.
- **Insert order does not matter** (rowids are explicit). Do not constrain the loader for it.
- Keep `content='pairs'` external-content. It is free here and it retains the INV-8 argument at
  `store.py:8-17`.
- Re-running `curate_rows` over all 7,179 pairs takes 1.0 s. Loading ~10,800 files and building the
  index is ~1.5–2 s warm.

**The real risk is not FTS5, it is the `.md` round trip.** `clean_body` is `html2text` output — i.e.
already markdown. One extra token in one unrelated document shifts every score in every query,
because `avgdl` is global. **A single mangled body silently re-ranks the whole corpus.** §3.2 is the
measured hazard list.

---

## 3. Corrections to the plan — measured 2026-08-12, after the plan was written

### 3.1 `bin/corpus_audit.py` already exits **0**. The plan says 1.

The plan's blocker #4 and verification step #2 both rest on *"it currently exits 1 on the DB"* and on
*"the real current failure (73 live Initiator IDs, `CLAUDE.md:914-922`)"*. **That leak was cleared on
2026-08-10** — widened `initiator_id` pattern, re-scrub of 523 rows, `PRAGMA secure_delete=ON`, then
`VACUUM` to clear the freelist. Measured just now:

```
$ .venv/bin/python bin/corpus_audit.py   →  real exit=0
labelled initiator id   total distinct 0   UNEXPLAINED 0
PASS — every credential-shaped match is accounted for.
```

`CLAUDE.md:914-922` is stale and the plan inherited it. Two consequences, and the second is the
important one:

1. The migration's re-scrub is expected to be a **no-op** for those 73 values. If it changes bytes,
   that is new signal — report it, do not absorb it.
2. **A vacuously-green audit and a genuinely-green audit are now indistinguishable.** Before, the
   exit code told them apart for free. The requirement that a tree-walking audit **fail rather than
   pass when it finds nothing to scan** is therefore *stronger* than the plan makes it sound, not
   weaker. Write that test first.

### 3.2 Round-trip hazards, measured on the real corpus

The plan measured message bodies. Pair texts are what BM25 actually indexes, so both matter.
`clean_body` counts confirmed; two numbers differ from the plan and one is new.

**Pair texts — 14,358 of them (`question_text` + `reply_text` across 7,179 rows):**

| hazard | count | why it bites |
|---|---:|---|
| **does not end with a newline** | **14,358 (100%)** | every naive writer appends one. §4.2 |
| trailing whitespace on some line | 1,014 | any editor or formatter that trims it corrupts the text |
| line starting `---` | 148 | front-matter fence collision |
| line starting `#` | 46 | heading collision |
| **is blank** | **19** | an empty section must round-trip as `""`, not as "absent" |
| contains a TAB | 39 | do not expand |
| contains a ```` ``` ```` fence | 7 | do not re-fence or re-indent |
| bare `---` line | 4 | |
| contains `## Question` / `## Reply` | **0** | today's headings are safe delimiters — a fact about today, not a guarantee |
| contains CR or NUL | 0 | |
| longest single text | 302,469 chars | one pair file is ~300 KB; do not assume small |

**Message bodies — 20,146:** 20,010 (99.3%) end without a newline; 2,003 have trailing whitespace on
a line; 267 have a line starting `---` and 9 have a bare `---`; 65 have a line starting `#`
(the plan's "65 start with `#`" counts *any* line, not the first — only 3 bodies *begin* with `#`).

**Thread subjects — 3,603:** 551 contain `:`; **105** start with a YAML-special character (the plan
said 104).

**The 100% no-trailing-newline figure is the headline.** It is not an edge case affecting 9 files; it
is every single text field. Get §4.2's rule exactly right or nothing round-trips.

### 3.3 `curated_pairs.reply_text` is **not** `pairs.reply_text` — they differ on 6,845 of 7,179 rows

`curate_rows` stores `result.clean_reply`, i.e. `deresidue()`d text. `curated_pairs.question_text`
differs on **0** rows.

But `search_curated` (`store.py:745`) projects **`p.reply_text`** — the raw, residue-bearing text —
and `retrieve.Hit(**row)` carries that straight into the draft body. **So the offered draft shows the
raw text, and the de-residued column is written but never read by the draft path.**

Three instructions follow, and the third is a trap:

1. The `.md` pair file stores the **as-sent** text (`pairs.reply_text`). That is what BM25 indexes
   and what the draft shows.
2. The de-residued form is **derived at load** by calling `deresidue()` — exactly like `duplicate_of`
   and `question_is_internal` (§5.3). Storing both would be two copies that can disagree, and one of
   them would be the copy nobody reads.
3. **Do not "fix" the inconsistency during this migration.** The schema comment at `store.py:232`
   claims `curated_pairs.reply_text` is *"what a suggestion would actually show"* and nothing shows
   it. Making that true would change the draft body on up to 6,845 rows and break the §7 golden diff
   — you could not then tell a migration bug from an intended improvement. Note it in your report;
   it becomes a separate task.

### 3.4 `pairs.id` contiguity — confirmed independently

`min=1 max=7179 count=7179`, zero gaps. The plan's claim holds. Migrate ids verbatim so the printed
note `(pair 5432)` at `compose.py:115` is byte-identical.

### 3.5 The `git check-ignore` fan-out is already growing

`test_invariants.py:451-457` spawns one `git check-ignore` subprocess **per file** under the repo
root. `corpus/` is gitignored so its files are skipped — *after* the subprocess has been spawned. The
golden baseline (§4.1) added 41 files today; the `.md` tree adds ~10,800. **Skip `corpus/` before
spawning, not after.**

### 3.6 `CLAUDE.md`'s stale claims — **already corrected, 2026-08-12. Not your job.**

Six load-bearing statements were wrong and would have been inherited as truth. They are fixed in the
tree you are starting from, so **do not re-fix them and do not revert them**: schema version (3 → 4),
the verdict table (six → eight, with the `do_not_reply_ai_drafted` ordering rule), *"`search()` has
no production callers"* (it is wired to `bin/corpus_reply.py` now), the "73 values are still in the
file" paragraph (§3.1), the curation counts (offerable 647 → **632**), and the corpus-state list
(the CSP join and the parse-residue fix are both done).

The one thing in there that **is** yours: `CLAUDE.md` currently describes a SQLite corpus throughout.
Update it to describe the `.md` tree.

### 3.7 Do not run the Gmail backfill before you migrate

`corpus/golden/` is BM25 over exactly the current 7,179 pairs. Two days of new mail changes `avgdl`,
which moves **every** score in **every** query — and the baseline cannot be re-taken once the SQLite
file is gone. So the acceptance test would fail for a reason that is not your bug, and you could not
prove it.

Order is: migrate → §7 diff → *then* backfill, and re-run `bin/corpus_link.py --write` afterwards
because a sweep resets `csp_code` to NULL. This is now also recorded in `CLAUDE.md`.

### 3.8 A curation widening landed after the plan — the baseline was re-taken for it

Reading the `do_not_reply_out_of_scope` bucket found that the commonest support ask in the corpus
was being excluded: *"Please share the complete request, url and the response"* matched no
`ARTEFACT` at all. `request_body`, `response_body`, `limit_exceeded` and `wrong_value` were widened,
an `api_url` artefact added, and `ACCOUNT_STATE` gained a positive-assertion rule. Sixteen new tests,
each pinned to the verbatim reply that exposed the gap. `CLAUDE.md` carries the full account.

For you this is settled history, with one instruction: **the baseline was re-frozen afterwards
(§4.0), so diff against what is in `corpus/golden/` now.** Every chosen draft body survived the
change byte-identical; only candidate lists and ranks moved.

---

## 4. Step 0 is already done

### 4.0 The baseline was re-taken on 2026-08-12 after a curation change — this is the live one

A curation widening landed *after* the first freeze (§3.8), which changes which verdicts pass the
`search_curated` filter and therefore what `corpus_search.py` and `corpus_draft.py` print. The
baseline in `corpus/golden/` was re-frozen against the post-change corpus and re-verified
deterministic. **It is the one to diff against. There is no older copy to fall back to and you do
not want one.**

Two consequences for you:

- The verdict counts in `CLAUDE.md` and §7 are the post-change ones: **offerable 679**,
  `ask_missing_info` 693, out_of_scope 3,547.
- `bin/corpus_curate.py --write` run against an unmigrated corpus is now a **no-op** — it rebuilds
  the same verdicts. That is what makes §7.4's "second run reports everything unchanged" a real
  check rather than a coincidence.

### 4.1 The golden baseline exists — do not regenerate it

Frozen off today's `corpus/support.sqlite3`, **before** anything migrates it. This is the acceptance
test for "output should be the same", and it is unrecoverable once the DB is gone.

```
corpus/golden/QUESTIONS.txt        20 questions, one per line
corpus/golden/scores.tsv           194 rows: slug, rank, pair_id, verdict, score (6 dp)
corpus/golden/search/<slug>.txt    full `bin/corpus_search.py` stdout + EXIT line   (20 files)
corpus/golden/draft/<slug>.txt     full `bin/corpus_draft.py`  stdout + EXIT line   (20 files)
```

The 20 questions are the 11 calibration questions from `bin/corpus_search.py:36-55`, plus 9 chosen to
exercise what the round trip could break: exact error codes (`2138`, `1468`), an underscore
identifier (`wallet_id`, `client_ref_id`), a slash path (`/ekoapi/v1/...`), and a raw curl paste
carrying an `initiator_id`.

Baseline shape: **`corpus_draft.py` → 11× EXIT 0, 9× EXIT 3.** All five "should stay quiet" questions
are among the 9 refusals. `corpus_search.py` → 20× EXIT 0. 196 scored hits after the §4.0 re-freeze.

**Exit 3 is a result, not a failure** — it means "nothing offerable matched". A question that stops
being refused is as much a regression as one that stops being answered. The captured `EXIT n` line is
part of the diff.

Verified **byte-identical across two consecutive runs**, so any diff after the migration is real.

The script that produced it is checked in beside it:

```bash
.venv/bin/python corpus/golden/freeze_golden.py --out /tmp/golden_after   # after the migration
diff -r /tmp/golden_after corpus/golden --exclude=freeze_golden.py        # must be silent
```

`--out` is **required and refuses `corpus/golden`** (exit 2). The baseline came off a database that
will not exist any more, and there is no second chance to take it. Verified today: a fresh run into a
different directory byte-matches the frozen tree.

`corpus/golden/` is inside `corpus/`, so `/corpus/` in `.gitignore:37` and
`EXCLUDED_ROOT_DIRS={"corpus"}` in `scripts/deploy_rack.py:75` already protect it. **That matters:
these files quote real partner mail verbatim and must never become tracked or deployed.** Confirmed
with `git check-ignore -v corpus/golden/scores.tsv` → `.gitignore:37:/corpus/`.

### 4.2 The exact newline rule — get this right first

100% of text fields end without a newline (§3.2). Define serialisation as:

```
emit:   "## " + heading + "\n" + text + "\n"
parse:  take everything after the heading line's newline, up to the next heading or EOF,
        then remove EXACTLY ONE trailing "\n"
```

Total and unambiguous on every case in the corpus:

| stored text | on disk | reads back |
|---|---|---|
| `"abc"` | `## X\nabc\n` | `"abc"` ✓ |
| `""` (19 cases) | `## X\n\n` | `""` ✓ |
| `"abc\n"` (0 today, possible after a hand edit) | `## X\nabc\n\n` | `"abc\n"` ✓ |

Do not strip, do not normalise, do not reflow, do not trim trailing whitespace. **Never run a
markdown formatter over `corpus/`.** Say so in a comment at the top of `mdstore.py`.

---

## 5. Layout and format

### 5.1 Layout

Everything under `corpus/`, so the two existing exclusion rules keep protecting it unchanged.
**Nothing may be written outside `corpus/`** — that is the root-anchoring trap those rules exist for
(`deploy_rack.py:66-75`, and the `deploy-rack-corpus-exclusion-trap` incident).

```
corpus/threads/<2-char shard>/<thread_id>.md   3,603   messages inline, ordinal order
corpus/pairs/<id//1000>/<pair_id>.md           7,179   Q/A + verdict + reason
corpus/docs/<service>/<doc_id>.md                  0   keep the path; docs.py must stay persistable
corpus/sync.md                                         watermarks + format_version + next_pair_id
corpus/golden/                                         the §4.1 baseline — read-only, do not touch
```

`sync` currently holds four keys: `backfill_done`, `backfill_page_token`, `backfill_query`,
`last_sync_at`.

### 5.2 File format

**Front-matter is hand-rolled `key: value` scalars. Do not add `pyyaml`.** It is not installed, and
`CLAUDE.md`'s `cchardet` lesson is that *a resolver check is not evidence a package builds on the
rack's 3.12*. Grammar:

- Fenced by a line of exactly `---` at the start of the file and a second `---` closing it.
- One `key: value` per line. The value is **everything after the first `: `, verbatim** — so it may
  contain `:` freely — and must contain **no newline**.
- Values are ids, enums, integers and booleans only. **Free text goes in body blocks, never in
  front-matter** — subjects, senders, recipients and both texts.
- **An unrecognised key is a refusal to load, not a shrug** (blocker #7, §6.7).

**The writer verifies its own round trip.** After serialising, re-parse and compare every text field
byte-for-byte against the input. On mismatch, re-emit that field as a **length-prefixed literal
block** and mark it:

```
## Reply (as sent) {literal:1234}
<exactly 1234 bytes, verbatim>
```

The reader, on seeing `{literal:N}` in a heading, reads exactly N bytes after the heading's newline
and does not interpret them. Unambiguous whatever the content. About 9 files are expected to need it;
the other 99.9% stay clean readable markdown. **This is what makes byte-exactness a mechanically
enforced property rather than a hope** — and it is the defence against the 1,014 trailing-whitespace
texts an editor will silently eat.

### 5.3 The pair file

```
---
pair_id: 5432
thread_id: 18f2c...
verdict: correct_wrong_approach
reason: mistake:wrong_initiator
labels: mistake:wrong_initiator
replied_at: 1754835600000
retrievable: 1
curated_by: 4
edited_by_hand: true
edited_at: 2026-08-12
edited_by: sourya
---
## Question
...
## Reply (as sent)
...
## Reply (offered)      # optional; present ONLY when a human rewrote it
...
```

`pair_id` stays an integer, migrated verbatim from `pairs.id` (§3.4).

`next_pair_id` is **derived from `max(id)+1` at load**; the copy in `sync.md` is a cache only. A
counter that can be lost between two file writes reissues an id, and the tree then fails to load.

**Derived at load, not stored:**

| field | why it cannot be a per-file fact |
|---|---|
| `duplicate_of` | `curate.py:564-576` is a global, order-dependent computation. 1,247 rows today. |
| `question_is_internal` | mechanical (`is_internal_sender`), not a judgement. 575 rows today. |
| the de-residued reply | `deresidue()` over the as-sent text — §3.3. Differs on 6,845 rows. |

Only `verdict` / `reason` / `labels` — **the auditable decision** — are persisted and hand-editable.

### 5.4 The thread file

The plan left this loose. Finalise it within §5.2's rules. The binding constraints:

- Messages inline, in `ordinal` order, each under its own heading.
- Per message, `messages` carries: `message_id`, `rfc822_message_id`, `direction`, `sender`,
  `recipients`, `internal_date`, `ordinal`, `subject`, `clean_body`, `retrievable`.
- `sender`, `recipients`, `subject` and `clean_body` are **free text → body blocks**, per §5.2. Note
  `sender` is `"Display Name" <addr@host>` and carries quotes and angle brackets.
- **`sender` and `recipients` are scrubbed today** (`store.py:380-385`). They stay scrubbed on the
  `.md` write path — that is the whole of §6.5.
- Thread front-matter: `thread_id`, `first_at`, `last_at`, `turn_count`, `inbound_count`,
  `outbound_count`, `seconds_to_last_message`, `csp_code`, `csp_link_source`, `went_quiet`,
  `is_credential_thread`. All scalars. **The subject is not** — 551 contain `:` and 105 start with a
  YAML-special character.

---

## 6. The seven blockers, and their fixes

### 6.1 `CorpusStore(":memory:")` does not work

`_connect()` opens a connection **per operation** (`store.py:281-320`), so every call gets a private
empty DB — and `store.py:315` reports the missing table as a **retryable** `TransientError`, which is
the worst possible disguise for this.

Fix: `file:<name>?mode=memory&cache=shared` with `uri=True`, and **hold one keepalive connection for
the store's lifetime** — the DB is destroyed the instant the last connection closes. Needs its own
test.

`PRAGMA journal_mode=WAL` returns `memory` here, so **correct the comment at `store.py:325-330`**.

### 6.2 A hand-edited reply bypasses the our-end override

This is the property `CLAUDE.md` calls *"the whole safety property"*. Curation classifies the
**as-sent** text; the **edited** text is what gets shown. A human could hand-write *"your callbacks
have been updated"* into an `ask_missing_info` pair and it would be offered.

Fix, all four parts:

- At load, **re-run `classify()` on the offered text and let it only ever demote.** An offered text
  that reads as our-end is not offerable, whatever the stored verdict says.
- `retrieve.Hit` gains `edited: bool = False`.
- `compose` adds a review note when `edited`.
- **Skip `reusable_form()` on hand-edited text** — `compose.py:118` would otherwise re-placeholder
  digits the human deliberately restored.

### 6.3 A merged curate pass leaves rows judged by superseded rules

That is the objection `store.py:461-465` records, and it is why `replace_curation` is a wholesale
rebuild today.

Fix: **`curated_by: <version>` stamps each file.** A stamp older than the current rule version is
recomputed. Hand-edited files are kept and **listed in every run's output**, so they are never
invisible.

### 6.4 `bin/corpus_audit.py` would go vacuously green

It early-returns 0 on a missing path (`:137-140`) and `bin/corpus_backfill.py:139` adopts that code.
Point it at a tree that does not exist and it reports PASS.

Fix: the audit **walks the tree**, and **fails rather than passes when it finds nothing to scan**.
Per §3.1 this is now the *only* thing distinguishing a real pass from a vacuous one, because the leak
it used to catch is already fixed.

`_is_run_of_gmail_ids` (`:102-127`) exists to explain sqlite index-page splices. Files have no index
pages, so ~6 tests in `test_corpus_audit.py` become vacuous — **remove them rather than leave them
green.** Keep the latin-1 decode (`errors="ignore"` splices neighbouring fragments and manufactures
matches — 2,913 of 2,914 false positives, once).

### 6.5 Dropping the scrub from the load path removes an unguarded chokepoint

The redactor is the real cost (~13 s per load, vs ~0.8 s for the inserts), so the scrub belongs on
the **`.md` write path only**. Correct — but **there is no AST test anywhere asserting the scrubber
is on any write path**, so this change would falsify `store.py:10-12` with nothing failing.

Fix: **write the missing invariant**, modelled on
`test_no_send_is_reachable_without_the_gate` (`test_invariants.py:116-153`). Parse the AST, do not
grep — `store.py` discusses scrubbing in prose throughout, and a grep-based guard that trips on a
docstring is the exact mistake `test_invariants` warns about.

### 6.6 Re-ingest breaks `test_reingesting_is_idempotent`

`write_pair` is DELETE-then-INSERT on `(question_message_id, reply_message_id)` with an
`AUTOINCREMENT` id, so a re-ingested pair gets a **new** id today. As files, that orphans one file and
doubles the count.

Fix: build a `(q_id, r_id) → pair_id` reverse map at load from the pair front-matter, and **reuse the
id**.

### 6.7 `format_version` in `sync.md`, and refuse to load an unrecognised one

`user_version` becomes inert on a fresh in-memory DB, but the failure it exists to prevent
(`store.py:46-55` — a version-2 file keeping its old CHECK and every write of a new verdict failing
with `IntegrityError`) reappears in a new costume: **a parser silently ignoring an unknown
front-matter key.** This change already adds two new keys (`edited_by_hand`, `curated_by`).

---

## 7. Verification — the acceptance criteria

In order. #1 is the one that decides whether this shipped.

1. **`bin/corpus_export_md.py`, then diff the §4.1 golden snapshots against the same commands run on
   the `.md` tree. Byte-identical — scores to 6 dp, pair ids, verdicts, review notes, and the `EXIT`
   line.** This is the acceptance test for "output should be same". A score that moves by 0.000001
   means a token moved; find it.
2. **`bin/corpus_audit.py` over the tree passes — and provably scanned something.** Per §3.1 it
   already exits 0 on the DB, so "it passed" is not evidence. Assert a non-zero count of bytes/files
   scanned.
3. **Round-trip property test over the real corpus**: every text field survives write→read
   byte-for-byte. Must cover the §3.2 hazards explicitly — the 4 bare `---`, the 19 blanks, the 1,014
   trailing-whitespace texts, the 302 KB one, and (as a class) the 14,358 that end without a newline.
4. **`bin/corpus_curate.py --write` twice**: the second run reports everything unchanged. Then
   hand-edit a verdict, re-run, confirm it is **preserved and listed as skipped**.
5. **Hand-edit a reply to assert our-end work; confirm it stops being offerable** (§6.2).
6. `.venv/bin/python -m pytest` (baseline **1,092 passed, 1 skipped**), `mypy src bin scripts`
   (strict, 70 files), `ruff check .` — all green.
7. `scripts/deploy_rack.py` **plan only**: ships no `.md` from `corpus/`, and still ships
   `src/eko_provision/corpus/`. Both halves — the exclusion trap was a filter that could not tell the
   data directory from the source package.
8. **Time `bin/corpus_draft.py` end to end.** It is the interactive tool and reaches `--help` in
   0.12 s today. If load pushes it past ~3 s, add a cached index file rather than shipping a slow CLI.

---

## 8. Work

### New files

- `src/eko_provision/corpus/mdstore.py` — the format, `load_tree() -> CorpusStore`, atomic
  round-trip-verified writers (**the scrub chokepoint**), a `rewrite_texts(fn)` walker, curate merge.
- `bin/corpus_export_md.py` — one-shot migration: read the DB `mode=ro`, re-scrub every text field
  through the fixed `REDACTOR`, write the tree **preserving `pairs.id`**.
- `tests/unit/test_corpus_mdstore.py`.

### Modified

**`corpus/store.py`** — shared-cache in-memory URI + keepalive (§6.1); `load_from()` bulk loader (one
`BEGIN IMMEDIATE` + `executemany`, **no re-scrub**); nullable `pairs.offered_text`; `search_curated`
projects `COALESCE(p.offered_text, p.reply_text) AS reply_text` and an `edited` flag. **The queries
themselves do not change.**

**`corpus/retrieve.py`** — `Hit.edited: bool = False`.
**`corpus/compose.py`** — one review note; skip `reusable_form` when `edited`.

**`corpus/ingest.py`** — writes `.md` directly, no store. It already batches per thread
(`ingest.py:301-327`), so the unit is one thread file plus N pair files. **`sync.md` must be written
temp + `os.replace`**; today the watermark is a row in the same transaction, and losing it restarts a
3,603-thread backfill.

**`config.py`** — `CORPUS_DIR` replaces `CORPUS_DB_PATH` (`:474`); `require_corpus()`'s two collision
checks (`:621-633`) become **containment** checks; **still no mkdir** (`:634-641` explains why — a
validation method with a filesystem side effect made the suite create `corpus/` in whatever directory
pytest ran from).

**All 13 `bin/corpus_*.py`** — open via `load_tree()`. Note `bin/corpus_eval.py` was added on
2026-08-12 and opens its own `mode=ro` sqlite connection alongside the store; it needs the same
treatment as `corpus_showcase.py` (swap the connection source, keep the SQL). Its numbers are a
regression check worth re-running after the migration — retrieval must measure the same, since the
document set has not changed. Specifically:
- `corpus_backfill.py:122` does `.stat().st_size` unguarded and **will crash**.
- `corpus_showcase.py:262` bypasses `CorpusStore` entirely, but its ad-hoc SQL runs fine against the
  loaded store — swap the connection source.
- `corpus_audit.py` + `corpus_showcase.count_leaks` — walk the tree, same latin-1 decode (§6.4).
- `corpus_link.py` (~30 lines, scalar fields only), `corpus_reparse.py` (the `pairs_after_update`
  dependency at `:97` simply disappears — FTS is rebuilt at load), `corpus_rescrub.py` (largest;
  `TARGETS` at `:60-66` becomes a tree sweep). All three drive `rewrite_texts`.
- **Delete the VACUUM advice** (`corpus_rescrub.py:157`, `corpus_reparse.py:143`). It teaches a ritual
  that no longer does anything.
- `corpus_curate.py` **must now take `corpus_lock`**; its "no lock needed" comment (`:10-12`) is false
  once writes are files.

**Docs and config** — `.env.example` §11 (line 295 onward; pinned by `test_invariants.py:469`),
`.gitignore` and `deploy_rack.py` comments, and `CLAUDE.md` where it describes a SQLite corpus. Its
stale *facts* are already corrected — see §3.6 before you touch it.

**Tests** — repoint the byte-scan sentinels (`test_corpus_store.py:75-148`, `:497-546`) at the tree;
`test_deploy_rack.py:145` names `corpus/support.sqlite3` literally, so add a `.md` case; and
`test_invariants.py:451-457` per §3.5.

---

## 9. Constraints that are not yours to relax

Every one of these is standing policy in this repo, and each was a real incident first.

- **Phase 1 wins every shared resource.** No Gmail calls in this work. Separate lock
  (`CORPUS_LOCK_PATH`), never `.cron.lock`. Every Phase 2 config key uses `_get`/`_bool`/`_path` with
  a working default and **never `_require`** — asserted by `test_invariants.py:249`.
- **No Gmail work inside 09:00–19:00 IST.** `refuse_inside_cron_window(cfg.corpus, force=...)`. Not
  expected to matter here, but `corpus_backfill.py` and `corpus_reply.py` are in the modified list.
- **INV-8: the corpus never holds a live secret.** Redaction runs at **write** time. §6.5 is how that
  survives this change.
- **INV-9: Phase 2 creates drafts and cannot send.** No module may name `send_draft` or reach
  `messages().send()`. AST-enforced.
- **Open `provisioning.sqlite3` as `file:...?mode=ro` with `uri=True`.** Without the flag sqlite
  creates a read-write file literally named `file:state/...?mode=ro` and the join silently returns
  nothing.
- **Do not weaken an existing test to make room for new code.** §6.4's removals are the one exception
  and only because those tests become *vacuous* — they would pass without testing anything.
- **If you find a Phase 1 bug: report it. Do not fix it inside Phase 2 work.**
- **Do not commit or push.** Leave the work in the tree.
- **Never anchor a secret pattern with `\b`** (`_` is a word character), and **byte-scan with latin-1,
  never `errors="ignore"`**.
- **A check that echoes your own intent back at you is not evidence.** `pip install --dry-run` never
  compiles; `credentials.scopes` echoes the list you passed. Both cost this project production
  outages. Applies directly here: "the audit passed" and "the round-trip test passed" are only
  evidence if the thing provably scanned real bytes.
- **Report a pipeline's real exit code.** `cmd | head` reports `head`'s status. Use
  `cmd > /dev/null 2>&1; echo "real exit=$?"`.

---

## 10. Report back

When done, state plainly:

1. The §7 diff result. **If any golden file differs, quote the diff** — do not summarise it as
   "equivalent". A changed BM25 score is the whole failure mode this migration risks.
2. Which files needed the `{literal:N}` fallback, and why each one did.
3. Whether the re-scrub changed any bytes (§3.1 says it should not).
4. `bin/corpus_draft.py` wall-clock, cold and warm (§7.8).
5. Anything in this brief that turned out to be wrong.

Nothing here touches Phase 1: no Gmail calls, separate lock, every Phase 2 config key stays defaulted.
