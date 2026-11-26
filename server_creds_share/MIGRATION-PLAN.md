# MIGRATION-PLAN — split `redhat-api-automation` into two standalone repos

**Status: proposal. Nothing has been changed.** Written 2026-08-17 against `main` at commit
`ffd8279`, working tree dirty (~50 modified files, see §6/OQ-0).

| | |
|---|---|
| Source repo | `redhat-api-automation` — `https://github.com/sourya-07/redhat-api-automation.git`, 62 commits, 248 tracked files |
| Phase 1 repo | **`server_creds_share`** — provisioning: approval mail → 3scale account → credentials mail. Live, unattended, sends. |
| Phase 2 repo | **`server_issue_reply`** — support-reply corpus: partner issue → unsent Gmail draft. Never sends. |
| History | `git filter-repo`, rewriting each repo to contain only its own paths (§4, Step B) |
| Shared code | **None.** Every shared file is duplicated into both repos and trimmed per phase. |
| Dashboard | Duplicated + trimmed into both repos (§2.5) |

Decisions taken from you this session, recorded so they are not re-litigated: two standalone repos,
no shared package, `server_creds_share` / `server_issue_reply`, install `git-filter-repo` and
rewrite history, duplicate-and-trim the `client/`.

---

## 1. Inventory

Classification key: **1** Phase 1 only · **2** Phase 2 only · **3** shared, duplicate verbatim ·
**4** shared, duplicate then trim · **5** dead, drop from both.

### 1.1 Server source — `server/src/eko_provision/` (76 tracked files)

| Path | C | Destination | Evidence |
|---|---|---|---|
| `pipeline.py` (949), `cli.py` (595), `state.py` (1054), `intake.py` (333), `verify.py` (231), `compose.py` (124), `runlock.py` (53) | 1 | creds_share | Provisioning stages. No corpus module imports any of them — the only hit is a prose comment at `pipeline.py:438`. |
| `threescale/` (8 files), `db/` (3), `crypto/` (2) | 1 | creds_share | Browser automation, MySQL double-hop, key decryption. Zero references from `corpus/`. |
| `templates/{credentials.txt.j2, credentials.html.j2, reply_all.txt.j2}` | 1 | creds_share | All three loaded only by `compose.py:70,71,91`. `corpus/compose.py` is a different module and renders no Jinja. |
| `gmail/parser.py` (910) | 1 | creds_share | Approval + whitelist mail parsing. Importers: `cli.py:29`, `pipeline.py:33`, `bin/whitelist_ip.py:34`, `tests/unit/test_parser.py:6`. None in Phase 2. |
| `gmail/ports.py` (54) | 1 | creds_share | Declares `send_draft` (`ports.py:38`). Phase 2 uses its own `corpus/ports.py` instead — that file's docstring says why. |
| `corpus/` — 18 modules, 6,946 lines | 2 | issue_reply | The whole Phase 2 package. |
| `redact.py` (511) | 3 | **both, verbatim** | Imported by `corpus/{ingest,store,mdstore,docs}.py` and by Phase 1's intake path. **Must not diverge** — see R2. |
| `logging_setup.py` (178) | 3 | both, verbatim | `get_logger` used by both; no phase-conditional code in it. |
| `errors.py` (82) | 4 | both | Phase 2 uses `ProvisionError`, `TransientError` (`corpus/ingest.py:41`, `store.py:37`, `mdstore.py:69`, `docs.py:47`). `QuarantineError` is Phase 1 only (`db/mysql_client.py:17`). Phase 2 gains `HistoryExpired`, currently at `corpus/ingest.py`. |
| `models.py` (494) | 4 | both | Phase 2 needs exactly two names: `normalise_csp_code` (`corpus/identifiers.py:54`) and `IncomingMessage` (`corpus/draft.py:30`). `CspRecord`, `CredentialBundle`, `Stage`, `SPEC_SAMPLE_VALUES` are Phase 1. |
| `config.py` (804) | 4 | both | The single largest trim. See §2.1. |
| `gmail/api.py` (177) | 4 | both | Phase 1 needs all of it. Phase 2 needs `list_threads` (88), `get_thread` (105), `list_history` (117), `create_draft` (48), `get_message` (41), `_call` (164) — **not** `send_draft` (61-86) or `list_messages` (33). |
| `gmail/drafts.py` (171) | 4 | both | Phase 2 imports only `build_reply_message` (134) and `encode` (163) — `corpus/draft.py:27`. `DraftBuilder` (40) and `send_created_draft` (103) are Phase 1. |
| `gmail/reader.py` (171) | 4 | both | Phase 2 imports only `message_from_resource` (91) — `corpus/draft.py:28`. `GmailReader` (27) is Phase 1 intake. |
| `gmail/reply.py` (123) | 4 | both | Phase 2 imports `build_reply_plan` (86) — `corpus/draft.py:29`. The rest of the file is its call graph; keep whole. |
| `gmail/auth.py` (216) | 4 | both | OAuth/token. Trim differs only in the scope list — see §2.3. |
| `api/routers/{intake,legacy,meta,requests,runs,whitelist}.py` | 1 | creds_share | Provisioning routes. |
| `api/runner.py` (213) | 1 | creds_share | Triggers `cli run-once`. Phase 2 has no run trigger. |
| `api/routers/corpus.py` (322), `api/corpus_cache.py` (156) | 2 | issue_reply | |
| `api/schemas.py` (462) | 4 | both | Cuts at line 297 (`# -- corpus (Phase 2, read-only)`). Below → Phase 2: `CorpusStatusOut`, `CorpusHitOut`, `CorpusDraftOut`, `CorpusPairOut`, `DocCodeOut`, `DocSectionOut`, `VerdictCount`. |
| `api/{app,deps,problems}.py` | 4 | both | See §2.4. |
| `api/{paging,security}.py`, `api/routers/health.py` | 4 | both | Generic plumbing; Phase 2's health drops `stage_counts` and keeps `corpus_present`. |
| `api/__init__.py`, `__init__.py` | 4 | both | Docstrings describe both phases; each repo keeps its own half. |

### 1.2 Scripts and entrypoints

| Path | C | Destination | Evidence |
|---|---|---|---|
| `bin/corpus_*.py` — 16 files | 2 | issue_reply | All import `eko_provision.corpus.*`. |
| `bin/{capture_dom,record_3scale,whitelist_ip}.py` | 1 | creds_share | 3scale DOM capture and the whitelist path. |
| `bin/preflight.py` | 4 | both | Checks Gmail, MySQL, 3scale, SSH. Phase 2's copy keeps only the Gmail check. |
| `bin/build_gmail_token.py` | 4 | both | Scope list differs — §2.3. |
| `scripts/{reconcile_sent,send_test_mail}.py` | 1 | creds_share | Both about the credentials mail. |
| `scripts/deploy_rack.py` | 4 | both | Each copy hard-codes its own rack directory and its own exclusion list. **See R1 — this file has caused an outage before.** |
| `scripts/{rack_connect,rack_session}.py` | 3 | both, verbatim | Generic SSH helper to the same rack. |

### 1.3 Tests — `server/tests/` (67 tracked files)

| Path | C | Destination | Evidence |
|---|---|---|---|
| `unit/test_corpus_*.py` — 16 files | 2 | issue_reply | |
| `unit/test_{pipeline,cli,state,intake,verify,compose,parser,crypto,mysql_client,vertical_parser,threescale_login,threescale_pages,api}.py` | 1 | creds_share | |
| `unit/test_{redact,models,logging_setup,errors,reply}.py` | 4 | both | Trim to the surface each repo keeps. |
| `unit/test_config.py` | 4 | both | Splits along `config.py`. |
| `unit/test_gmail_adapter.py` | 4 | both | Splits along `gmail/api.py`. |
| `unit/test_api_v1.py` | 4 | both | Corpus cases → Phase 2. |
| `unit/test_invariants.py` (730) | 4 | both | Test-by-test allocation in §2.6. |
| `unit/test_{deploy_rack,rack_session}.py` | 4 | both | Each asserts its own repo's exclusion rules. |
| `conftest.py` | 4 | both | `_clean_redactor` and `_clean_logging` (26-40) go to both; `store`/`ledger`/`csp_record` fixtures (118-134) are Phase 1; `valid_env` (42) splits with the config. |
| `fixtures/threads/` (11 JSON + generator), `fixtures/docs/` | 2 | issue_reply | Corpus parse fixtures. |
| `fixtures/threescale_html/` (7), `fixtures/golden/credentials.{txt,html}` | 1 | creds_share | |

### 1.4 Client — `client/` (62 tracked source files)

| Path | C | Destination | Evidence |
|---|---|---|---|
| `src/screens/SupportScreen.tsx` + `.module.css` | 2 | issue_reply | The only corpus screen. Route `/support`, `App.tsx:26`. |
| `src/screens/{Board,Requests,RequestDetail,Attention,Activity}Screen.tsx` + CSS, `src/screens/RequestsScreen.test.tsx` | 1 | creds_share | Routes `App.tsx:18-22`. |
| `src/features/RunControls.tsx` | 1 | creds_share | Triggers `POST /api/v1/runs`. |
| `src/domain/{stages,intake,gates,useStageIndex}.ts` + tests | 1 | creds_share | Provisioning stage model. |
| `src/domain/{time,liveness}.ts` + tests | 4 | both | Generic; Phase 2's copy needs `time.ts` for draft timestamps. |
| `src/components/` — 20 files | 4 | both | `SupportScreen.tsx:12-17` imports `Button`, `Card`, `CopyableValue`, `Kicker`, `StatusChip`, `States`. Phase 2's copy keeps those plus `Banner`, `Facts`, `MonoBlock`, `Timestamp`; drops `GateChip`, `ProgressBar`, `Sheet`. |
| `src/shell/{AppShell,navigation,theme}` | 4 | both | Phase 2's nav has one entry. `AppShell.tsx:48-60` currently gates `/support` on Phase 1's health — that logic inverts in Phase 2's copy. |
| `src/api/{client,queries,types,schema.d.ts}.ts` | 4 | both | 7 corpus queries in `queries.ts` (304-330) → Phase 2; the other ~15 → Phase 1. `schema.d.ts` is generated (`package.json` `gen:api`) — regenerate per repo, do not hand-edit. |
| `src/screens/SettingsScreen.tsx` | 4 | both | Reads `configCorpus` (6, 60, 193-196). Phase 1's copy loses that panel; Phase 2's keeps only it. |
| `src/{App,main}.tsx`, `app.css`, `src/test/harness.tsx`, `src/screens/{NotFound,KitchenSink}Screen.tsx` | 4 | both | Route table trims per repo. |
| `index.html`, `vite.config.ts`, `tsconfig.json`, `scripts/check-tokens.mjs`, `design/` | 3 | both, verbatim | Build config; no phase conditionals. |
| `package.json` | 4 | both | See §2.2. |

### 1.5 Config, docs, and repo hygiene

| Path | C | Destination | Evidence |
|---|---|---|---|
| `server/.env.example` (21 KB), `server/.env` (untracked) | 4 | both | 78 keys, split in §2.7. |
| `server/pyproject.toml` | 4 | both | `[tool.ruff]`, `[tool.mypy]`, `[tool.pytest]` duplicate verbatim; `[project].name/description` and the `mypy.overrides` module lists change per repo. |
| `server/requirements.txt` | 4 | both | Split in §2.2. |
| `.gitignore` (root) | 4 | both | Paths lose the `server/` prefix; `/server/corpus/` becomes `/corpus/` in Phase 2 only. |
| `CLAUDE.md` (132 KB) | 4 | both | Largest single trim. §853-1000 and the corpus sections → Phase 2; the provisioning, 3scale, MySQL and INV-1 sections → Phase 1. Cross-phase sections (redaction, the `\b` and `(?P=quote)` leaks, the rack, `deploy_rack`) go to **both**. |
| `README.md` (root, 15 KB), `client/README.md` | 4 | both | Each repo describes only its own phase. |
| `docs/DASHBOARD_CONTEXT.md` | 4 | both | Frontend architecture + design tokens; both dashboards need it. |
| `docs/PHASE_2A_COVERAGE.txt`, `docs/PHASE_MD_PROMPT.md` | 2 | issue_reply | Corpus coverage study and the SQLite→markdown record. |
| `docs/SPLIT_PROMPT.md` (untracked) | 5 | drop | Superseded by this document. |
| `docs/*.pdf` (4 partner guides at repo root) | 2 | issue_reply | Gitignored (`.gitignore:/docs/*.pdf`); copy by hand. Same documents as `server/docs/reference/`. |
| CI / CD | — | **none exist** | `find` over the tree for `*.yml`, `*.yaml`, `Dockerfile*`, `Makefile`, `*.tf`, `*.conf`, `.pre-commit-config*` returns nothing. No `.github/`. Deployment is `scripts/deploy_rack.py` + cron only. |
| Git hooks | — | **none exist** | `.git/hooks` contains only `.sample` files. |
| i18n / translations | — | **none exist** | No locale files anywhere. |
| DB migrations | — | **no framework** | Schema is created inline by `state.py`, `intake.py` and `corpus/store.py`. There is no Alembic, no migrations directory, no seeds. Each repo therefore carries its own `CREATE TABLE` statements in its own module and needs no migration history. |

### 1.6 Untracked data that must be copied by hand

These are gitignored, so `filter-repo` will not carry them. Confirmed with `git check-ignore`:

| Path | Destination | Notes |
|---|---|---|
| `server/corpus/` — `threads/`, `pairs/`, `docs/`, `golden/`, `excluded/`, `sync.md` | issue_reply | ~10,783 markdown files. `golden/` is an acceptance baseline that **cannot be re-taken** (R5). |
| `server/docs/reference/*.pdf` (3) | issue_reply | Read by `corpus/docs.py`; `CORPUS_DOC_DIR` default `docs/reference`. |
| `server/state/{provisioning,intake}.sqlite3` | creds_share | Live ledger + provisioning store. Phase 2 reads the first one read-only — that is the integration point, §2.8. |
| `server/.secrets/gmail_token.json` | both (re-issued, not copied) | §2.3. |
| `server/.env` | both, split | |
| `server/logs/` | neither | Regenerated. |

### 1.7 Dead — classification 5

| Item | Evidence |
|---|---|
| `openpyxl`, `xlrd` in `requirements.txt` | Zero imports across `src/`, `bin/`, `scripts/`, `tests/`. `requirements.txt` itself says "imported nowhere". Drop from both. |
| `nodemon` in `client/package.json:20` | Listed under `dependencies` (not dev) and referenced by no source file, script or config. A Vite app has no use for it. Drop from both. |
| `docs/SPLIT_PROMPT.md` | Superseded by this file. |
| `server_creds_share/`, `server_issue_reply/`, `shared/`, `tools/` — empty dirs created earlier this session | Artefacts of the abandoned monorepo shape. **Must be deleted before Step C** — `git clone … server_creds_share` fails against an existing non-empty directory. |

---

## 2. Duplication list — what differs between the two copies

Every file below exists at the same relative path in both repos.

### 2.1 `config.py` — the largest trim

| | Phase 1 copy | Phase 2 copy |
|---|---|---|
| Helpers `_get`/`_require`/`_int`/`_float`/`_bool`/`_path`/`_secret`/`_literal` (332-389), `_Frozen` (37), `_read_env_file` (779), `register_secrets` (559) | keep all | keep all |
| `GmailConfig` (46), `LoggingConfig` (277) | keep | keep |
| `CorpusConfig` (188-255), `require_corpus` (709-755) | **cut** | keep; becomes the root config |
| `PipelineConfig` (167), `MysqlConfig` (105), `SshHopConfig` (85), `ThreescaleConfig` (123), `BrowserConfig` (156), `EmailContentConfig` (257) | keep | **cut** |
| `require_{gmail,db,threescale,account_creation,application_accept,ip_whitelist,email_send}` (587-707, 757) | keep | cut all but `require_gmail`, trimmed to read+compose |
| `ApiConfig` (288-330) | keep, minus `corpus_enabled` (319) | keep only `key`, `host`, `port`, `cors_origins`, `docs_enabled`, `default_page_size`, `max_page_size`; **cut** `allow_run_trigger`, `run_timeout_seconds` |
| `require_api_auth` (687) | keep | keep |
| new | — | **`PHASE1_STATE_DB_PATH`** — §2.8 |
| `require_corpus`'s containment check (732-749) | — | rewrite against `PHASE1_STATE_DB_PATH`; **keep the check** (R4) |

### 2.2 Dependency manifests

`requirements.txt`:

| | creds_share | issue_reply |
|---|---|---|
| both | `pydantic`, `email-validator`, `python-dotenv`, `python-dateutil`, `google-auth`, `google-auth-oauthlib`, `google-auth-httplib2`, `google-api-python-client`, `fastapi`, `starlette>=1.3.1,<1.4`, `httpx>=0.28.1,<0.29`, `uvicorn`, `pytest`, `pytest-asyncio` | same |
| only here | `playwright`, `paramiko`, `pymysql`, `jinja2`, `dateparser` | `email-reply-parser`, `beautifulsoup4`, `html2text`, `scikit-learn`, `rapidfuzz`, `pdfplumber`, `pandas` |
| dropped | `openpyxl`, `xlrd`, and everything in the other column | same |

`pandas` goes to Phase 2 only: `corpus/report.py:44` is its sole importer.
**Keep every upper bound.** The `starlette 1.4` incident recorded in `requirements.txt` is why they
exist, and splitting the file is exactly when somebody re-floats one.

`client/package.json`: identical dependency sets minus `nodemon`, except Phase 2's drops
`react-router-dom` **only if** you accept a single-screen app without routing — otherwise identical.
`package-lock.json` must be regenerated per repo with `npm install`, not hand-edited.

### 2.3 Gmail auth, and the token

| | creds_share | issue_reply |
|---|---|---|
| `gmail/auth.py` scope list | `readonly` + `compose` + `send` | `readonly` + `compose` — **no send** |
| `bin/build_gmail_token.py` | issues the 3-scope token | issues the 2-scope token |
| token path | `.secrets/gmail_token.json` in its own repo | same relative path, different file |
| startup guard | existing | **new**: assert `granted_scopes()` contains no send scope |

Two tokens, not one shared file. This removes the concurrent-refresh race that exists today and
makes Phase 2's read-only-ness a property of its credentials, not just its code.

Read the token file, not `credentials.scopes` — with `scopes=` passed it echoes our own list, so a
check against it is vacuous. This is why the pre-reversal `_assert_no_send_scope` could never have
worked, and `CLAUDE.md` records it.

### 2.4 The API

Both repos run a FastAPI app. Phase 1 keeps `:8091`; Phase 2 takes `:8092`.

- `api/app.py` — Phase 1's copy drops `CorpusCache` from `AppState`, drops the corpus router mount
  (109-112) and the `corpus_enabled` field (122). Phase 2's copy mounts one router and keeps the
  same request-id, timing and CORS middleware.
- `api/problems.py` — currently imports `CorpusUnavailable` (28) and registers a handler (99-104).
  Phase 1's copy deletes both. Phase 2's copy keeps both.
- `api/deps.py` — Phase 1 drops `corpus: CorpusCache` (43); Phase 2's `AppState` is
  `config` + `corpus` only, dropping the two stores and the run registry.
- `api/routers/health.py` — Phase 1 drops `corpus_enabled`/`corpus_present` (57-58); Phase 2 keeps
  `corpus_present` and drops the pipeline fields.
- `api/routers/meta.py` — Phase 1 drops the corpus block (75, 93, 135-145). Phase 2's copy is a much
  smaller `/meta` + `/config` reporting only corpus settings.
- `api/schemas.py` — cuts at line 297, cleanly. Neither copy shares `_Out`; each keeps its own
  four-line base class.

Routes keep their paths. Phase 2 still serves `/api/v1/corpus/*` — same paths, different origin.

### 2.5 The dashboard

Both repos get a full Vite + React app. The Phase 2 copy is a single-screen dashboard:

- **keeps** `SupportScreen`, the 7 corpus queries, `api/client.ts` (base URL now `:8092`),
  `shell/` with a one-entry nav, `components/{Button,Card,CopyableValue,Kicker,StatusChip,States,Banner,Facts,MonoBlock,Timestamp}`, `domain/{time,liveness}.ts`, `SettingsScreen` trimmed to the corpus panel, `NotFoundScreen`, the design tokens and `check-tokens.mjs`.
- **cuts** all five provisioning screens and their CSS, `RunControls`, `domain/{stages,intake,gates,useStageIndex}.ts`, `components/{GateChip,ProgressBar,Sheet}`, and ~15 non-corpus queries.
- `AppShell.tsx:48-60` gates `/support` on Phase 1's `health.corpus_enabled`. In Phase 2's copy that
  inverts: the corpus is the app, so the gate is removed and the health check points at `:8092`.
- `schema.d.ts` is generated by `npm run gen:api` against a running server. Regenerate in each repo
  against its own `openapi.json`; the `gen:api` script's hard-coded `:8080` must be corrected to the
  right port in both.

This is the largest ongoing cost of the split, and it is a real one: a fix to `Button.tsx` or a
design-token change now has to land twice. That was accepted when you chose duplicate-and-trim.

### 2.6 `test_invariants.py`, test by test

| test (line) | creds_share | issue_reply |
|---|---|---|
| `test_the_port_send_verb_is_confined_to_three_files` (63) | keep; allow-list is `gmail/{api,ports,drafts}.py` | **drop** — replaced below |
| `test_send_capability_is_confined_to_three_files` (82) | keep | **drop** — replaced below |
| `test_no_send_is_reachable_without_the_gate` (116) | keep | drop |
| `test_scopes_are_exactly_read_compose_send` (156) | keep | rewrite: read + compose only |
| `test_gmail_port_sends_only_by_promoting_a_draft` (168), `test_messages_send_remains_forbidden` (179), `test_the_write_verbs_are_drafts_create_and_drafts_send` (201) | keep | drop |
| `test_only_config_reads_the_environment` (216) | keep | keep |
| `test_no_phase_2_key_is_required_at_config_load` (249) | **drop** | **drop** — the coupling it guarded no longer exists |
| `test_phase_2_opens_the_phase_1_state_store_read_only` (324) | drop | keep, rewritten against `PHASE1_STATE_DB_PATH` |
| `test_phase_2_never_names_a_sending_verb` (289) | drop | keep, **widened to scan the whole repo** — with no shared package, Phase 2's entire tree is in scope, which is a stronger claim than today's |
| `test_every_text_reaching_the_corpus_goes_through_the_scrubber` (583) | drop | keep |
| `test_no_real_credentials_are_committed` (365), `test_no_real_env_value_appears_in_a_tracked_file` (404) | keep | keep |
| `test_env_example_documents_every_key_config_reads` (481) | keep | keep — **load-bearing in both**, R6 |
| `test_fixtures_are_not_corrupted_in_selector_attributes` (502), `test_captured_dom_carries_no_live_user_key` (520) | keep | drop |
| `test_the_org_name_field_is_only_ever_written_through_account_org_name` (537), `test_no_other_module_fills_the_org_name_field` (573) | keep | drop |
| `test_the_whitelist_*` (663, 684, 706) | keep | drop |

One new test in **each** repo, replacing the cross-phase guards that no longer have a counterparty:

```
creds_share/tests/unit/test_independence.py
  test_no_reference_to_phase_2   — no import, path, module name or URL mentioning
                                   eko_corpus / corpus / server_issue_reply / :8092
issue_reply/tests/unit/test_independence.py
  test_no_reference_to_phase_1   — same, for eko_provision / threescale / mysql / :8091,
                                   with PHASE1_STATE_DB_PATH the single documented exception
  test_repo_cannot_send          — AST-scan the WHOLE repo for the send verbs
```

### 2.7 Environment variables — all 78 keys

**Phase 1 only (55):** `ALLOW_ACCOUNT_CREATION`, `ALLOW_APPLICATION_ACCEPT`, `ALLOW_EMAIL_SEND`,
`ALLOW_IP_WHITELIST`, `API_ALLOW_RUN_TRIGGER`, `RUN_TIMEOUT_SECONDS`, `APPROVAL_SENDER`,
`ARTIFACT_DIR`, `AUTH_GUIDE_URL`, `BROWSER_MAX_ATTEMPTS`, `BROWSER_SLOW_MO_MS`,
`BROWSER_TIMEOUT_MS`, `CREDENTIAL_RECIPIENT_OVERRIDE`, `CREDENTIALS_SUBJECT`, `DB_TRANSPORT`,
`DEVELOPER_PORTAL_URL`, `DRY_RUN`, `HEADED`, `INTAKE_DB_PATH`, `MAX_ATTEMPTS`, `MAX_SENDS_PER_RUN`,
`MYSQL_*` (7), `POLL_INTERVAL_SECONDS`, `POSTMAN_SUPPORT_EMAIL`, `PROCESS_ONLY_AFTER`,
`PRODUCTION_BASE_URL`, `SSH_*` (11), `STATE_DB_PATH`, `THREESCALE_*` (4), `TRACE_ON_FAILURE`.

**Phase 2 only (12):** `CORPUS_SINCE`, `CORPUS_INGEST_SINCE`, `CORPUS_DIR`, `CORPUS_LOCK_PATH`,
`CORPUS_REQUESTS_PER_SECOND`, `CORPUS_MAX_BACKOFF_SECONDS`, `CORPUS_RESPECT_CRON_WINDOW`,
`CORPUS_CRON_WINDOW_START_HOUR`, `CORPUS_CRON_WINDOW_END_HOUR`, `CORPUS_DOC_DIR`,
`CORPUS_DOC_SERVICES`, `ALLOW_AUTO_DRAFT` (`config.py:546`).

**Both, same value (10):** `GMAIL_ACCOUNT`, `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`,
`GMAIL_CLIENT_SECRETS_PATH`, `GMAIL_SEARCH_WINDOW`, `LOG_DIR`, `LOG_FORMAT`, `LOG_LEVEL`,
`API_KEY`, `API_CORS_ORIGINS`.

**Both, different value (4):** `GMAIL_TOKEN_PATH` (different token per §2.3), `API_HOST`,
`API_PORT` (8091 / 8092), `API_DOCS_ENABLED`. Plus `API_DEFAULT_PAGE_SIZE` / `API_MAX_PAGE_SIZE`
in both.

**Deleted (1):** `API_CORPUS_ENABLED` — meaningless once the corpus is its own service.
**New (1):** `PHASE1_STATE_DB_PATH` in Phase 2 — §2.8.

**Secrets that must exist in both:** `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `API_KEY`. Rotating
any of them is now a two-repo, two-deployment operation. `MYSQL_PASSWORD`, `SSH_*_PASSWORD`,
`SSH_*_KEY_PATH` and `THREESCALE_PASSWORD` exist in Phase 1 only, which is a genuine improvement:
the corpus box stops holding production database credentials it never used.

### 2.8 The integration point between the two repos

There is exactly one, and it is at the data layer, not the API layer.

**Phase 2 opens Phase 1's `provisioning.sqlite3` read-only** to join corpus threads to CSP codes:
`corpus/store.py:1061` `open_state_readonly`, called from `corpus/store.py:1101` `read_state_links`
and `corpus/identifiers.py:250` `known_partner_codes`. Today the path comes from
`cfg.pipeline.state_db_path` (`bin/corpus_link.py:192`).

After the split it becomes an explicit Phase 2 env var, `PHASE1_STATE_DB_PATH`, defaulting to
`/home/sourya/server_creds_share/state/provisioning.sqlite3` on the rack. Properties to preserve:

- `uri=True` with `?mode=ro` — its absence is silent and creates a rogue read-write file named
  `file:state/provisioning.sqlite3?mode=ro`, after which the join returns nothing and no error is
  raised. `test_phase_2_opens_the_phase_1_state_store_read_only` pins the pairing; it moves to
  Phase 2's suite.
- A missing file raises rather than being created.
- `known_partner_codes` already tolerates an absent store, so Phase 2 stays testable on a machine
  with no Phase 1 deployment.

This is a one-way, read-only, same-host file dependency. It is not a code reference: Phase 2
imports nothing from Phase 1 and the path is configuration. See OQ-1 for whether you want it
replaced by an HTTP contract instead.

**A second, non-code coupling that must be named:** both phases authenticate to the *same Gmail
mailbox* and share its ~250 unit/sec quota. Nothing in either repo can enforce fairness after the
split. See R3.

---

## 3. Target trees

### 3.1 `server_creds_share`

```
server_creds_share/
├── .env.example                    59 keys
├── .gitignore                      server/ prefix stripped
├── CLAUDE.md                       provisioning half + shared sections
├── README.md
├── pyproject.toml                  name = "eko-provision"
├── requirements.txt
├── bin/
│   ├── build_gmail_token.py        read + compose + send
│   ├── capture_dom.py  preflight.py  record_3scale.py  whitelist_ip.py
├── scripts/
│   ├── deploy_rack.py              → /home/sourya/server_creds_share
│   ├── rack_connect.py  rack_session.py
│   ├── reconcile_sent.py  send_test_mail.py
├── src/eko_provision/
│   ├── __init__.py  cli.py  compose.py  config.py  errors.py  intake.py
│   ├── logging_setup.py  models.py  pipeline.py  redact.py  runlock.py
│   ├── state.py  verify.py
│   ├── templates/{credentials.txt.j2, credentials.html.j2, reply_all.txt.j2}
│   ├── crypto/{authenticator,passwords}.py
│   ├── db/{mysql_client,transport,vertical_parser}.py
│   ├── gmail/{api,auth,drafts,parser,ports,reader,reply}.py
│   ├── threescale/{browser,ports,provision}.py + pages/{5}
│   └── api/
│       ├── app.py  deps.py  paging.py  problems.py  runner.py
│       ├── schemas.py  security.py
│       └── routers/{health,intake,legacy,meta,requests,runs,whitelist}.py
├── state/                          gitignored — provisioning.sqlite3, intake.sqlite3
├── .secrets/                       gitignored — gmail_token.json (3 scopes)
├── tests/
│   ├── conftest.py
│   ├── fixtures/{threescale_html/, golden/}
│   └── unit/  ~30 files incl. test_invariants.py, test_independence.py
└── client/                         dashboard minus /support
```

### 3.2 `server_issue_reply`

```
server_issue_reply/
├── .env.example                    27 keys
├── .gitignore                      + /corpus/  + /docs/reference/
├── CLAUDE.md                       corpus half + shared sections
├── README.md
├── pyproject.toml                  name = "eko-corpus"
├── requirements.txt
├── bin/
│   ├── build_gmail_token.py        read + compose ONLY
│   ├── preflight.py                Gmail check only
│   └── corpus_*.py                 all 16
├── scripts/
│   ├── deploy_rack.py              → /home/sourya/server_issue_reply
│   └── rack_connect.py  rack_session.py
├── src/eko_corpus/
│   ├── __init__.py  config.py  errors.py  logging_setup.py  models.py  redact.py
│   ├── completeness.py  compose.py  curate.py  diagnose.py  docs.py  draft.py
│   ├── identifiers.py  ingest.py  mask.py  mdstore.py  parse.py  ports.py
│   ├── report.py  retrieve.py  store.py
│   ├── gmail/{api,auth,drafts,reader,reply}.py     no ports.py, no parser.py
│   └── api/
│       ├── app.py  cache.py  deps.py  paging.py  problems.py
│       ├── schemas.py  security.py
│       └── routers/{corpus,health}.py
├── corpus/                         gitignored — threads/ pairs/ docs/ golden/ excluded/ sync.md
├── docs/reference/                 gitignored — 3 partner API PDFs
├── .secrets/                       gitignored — gmail_token.json (2 scopes)
├── tests/
│   ├── conftest.py
│   ├── fixtures/{threads/, docs/}
│   └── unit/  ~22 files incl. test_invariants.py, test_independence.py
└── client/                         single-screen corpus dashboard
```

Note `eko_provision` → `eko_corpus` is a package rename in Phase 2, touching the import line of all
16 `bin/corpus_*.py` and all 16 `test_corpus_*.py`. It is not cosmetic: keeping both repos'
packages named `eko_provision` would make the two pip-installable into the same venv and silently
shadow each other.

---

## 4. Execution runbook

Every step is independently verifiable. Do not start Step C until Step A is green.

### Step A — preflight, in the current repo

```bash
cd /Users/souryagupta/Desktop/RedHat_automation/redhat-api-automation

# A1. The tree is dirty. Review and commit — do not start a split on uncommitted work.
git status --short
git add -A && git commit -m "chore: checkpoint before phase split"

# A2. Delete the four empty directories from the abandoned monorepo shape.
#     Step C's clone will fail against an existing server_creds_share/.
rm -rf server_creds_share server_issue_reply shared tools docs/SPLIT_PROMPT.md

# A3. Suite green, types clean, on the CURRENT tree.
cd server && .venv/bin/python -m pytest -q && .venv/bin/python -m mypy --strict src

# A4. Capture the baselines the verification in §5 diffs against.
#     freeze_golden.py is the real acceptance tool: 20 questions -> scores.tsv + full
#     corpus_search and corpus_draft stdout. corpus_draft.py takes a QUESTION, not a pair id.
mkdir -p /tmp/split-baseline
.venv/bin/python corpus/golden/freeze_golden.py --out /tmp/split-baseline/baseline-golden
tar -czf /tmp/split-baseline/corpus-backup-pre-split.tar.gz corpus/    # R5, and the rollback
.venv/bin/python -m eko_provision.cli run-once --dry-run > /tmp/split-baseline/run-once.txt
.venv/bin/python -c "import json,eko_provision.api.app as a,eko_provision.config as c; \
  print(json.dumps(a.create_app(c.Config.load()).openapi(),indent=2,sort_keys=True))" \
  > /tmp/split-baseline/openapi.json

# A5. Tag and archive the exact pre-split state.
git tag pre-split-2026-08-17
git push origin main --tags
```

### Step B — install the tool

```bash
brew install git-filter-repo
git filter-repo --version
```

### Step C — create `server_creds_share`

```bash
cd /Users/souryagupta/Desktop/RedHat_automation
git clone https://github.com/sourya-07/redhat-api-automation.git server_creds_share
cd server_creds_share

# C1. Drop Phase 2's paths from all 62 commits.
git filter-repo \
  --path server/src/eko_provision/corpus \
  --path server/tests/fixtures/threads \
  --path server/tests/fixtures/docs \
  --path docs/PHASE_2A_COVERAGE.txt \
  --path docs/PHASE_MD_PROMPT.md \
  --path-glob 'server/bin/corpus_*.py' \
  --path-glob 'server/tests/unit/test_corpus_*.py' \
  --path server/src/eko_provision/api/routers/corpus.py \
  --path server/src/eko_provision/api/corpus_cache.py \
  --path client/src/screens/SupportScreen.tsx \
  --path client/src/screens/SupportScreen.module.css \
  --invert-paths

# C2. Flatten server/ to the root.
git filter-repo --path-rename server/:

# C3. Verify.
git log --oneline | wc -l          # expect 62 (minus any that touched only removed paths)
git ls-files | grep -c corpus      # expect 0
```

### Step D — create `server_issue_reply`

```bash
cd /Users/souryagupta/Desktop/RedHat_automation
git clone https://github.com/sourya-07/redhat-api-automation.git server_issue_reply
cd server_issue_reply

# D1. KEEP only Phase 2 and shared paths (no --invert-paths).
git filter-repo \
  --path server/src/eko_provision/corpus \
  --path server/src/eko_provision/config.py \
  --path server/src/eko_provision/errors.py \
  --path server/src/eko_provision/logging_setup.py \
  --path server/src/eko_provision/models.py \
  --path server/src/eko_provision/redact.py \
  --path server/src/eko_provision/__init__.py \
  --path server/src/eko_provision/gmail \
  --path server/src/eko_provision/api \
  --path server/tests \
  --path server/scripts \
  --path server/bin \
  --path server/pyproject.toml \
  --path server/requirements.txt \
  --path server/.env.example \
  --path client \
  --path docs \
  --path CLAUDE.md --path README.md --path .gitignore

# D2. Flatten, then rename the package.
git filter-repo --path-rename server/:
git filter-repo --path-rename src/eko_provision/corpus/:src/eko_corpus/
git filter-repo --path-rename src/eko_provision/:src/eko_corpus/

# D3. Verify.
git ls-files | grep -c eko_provision     # expect 0
git ls-files src/eko_corpus | wc -l
```

`--path-rename` runs in order and the corpus rename must precede the parent rename, or
`corpus/` lands at `src/eko_corpus/corpus/`.

### Step E — trim, in each repo, one commit per area

Not scriptable; these are the code edits §2 specifies. Run the suite after each commit.

1. `config.py` (§2.1) — the biggest, do it first, everything else depends on it.
2. `errors.py`, `models.py` — cut the other phase's names.
3. `gmail/` (§2.3, §1.1) — Phase 2 deletes `ports.py` and `parser.py`, and deletes `send_draft`
   (`api.py:61-86`), `DraftBuilder` and `send_created_draft` (`drafts.py:40,103`), and `GmailReader`
   (`reader.py:27`). **Highest-risk step in the whole migration.**
4. `api/` (§2.4).
5. Phase 2 only: move `HistoryExpired` from `corpus/ingest.py` into `errors.py`, then delete the
   `from ..corpus.ingest import HistoryExpired` line at `gmail/api.py:128`. In Phase 1's repo that
   line is deleted outright along with `list_history`.
6. Rewrite the 32 import lines (`bin/corpus_*.py`, `tests/unit/test_corpus_*.py`) to `eko_corpus`.
7. `tests/` — delete the other phase's files, trim `conftest.py` and `test_invariants.py` (§2.6),
   add `test_independence.py`.
8. `requirements.txt`, `pyproject.toml`, `.env.example`, `.gitignore` (§2.2, §2.7).
9. `client/` (§2.5), then `npm install` to regenerate each lockfile.
10. `CLAUDE.md`, `README.md`, `docs/`.
11. `scripts/deploy_rack.py` — **R1 before you touch the exclusion list.**

### Step F — copy the untracked data (§1.6)

```bash
SRC=/Users/souryagupta/Desktop/RedHat_automation/redhat-api-automation/server
rsync -a "$SRC/corpus/"          /Users/souryagupta/Desktop/RedHat_automation/server_issue_reply/corpus/
rsync -a "$SRC/docs/reference/"  /Users/souryagupta/Desktop/RedHat_automation/server_issue_reply/docs/reference/
rsync -a "$SRC/state/"           /Users/souryagupta/Desktop/RedHat_automation/server_creds_share/state/
```

Then split `.env` by hand into two files per §2.7, and issue two Gmail tokens per §2.3. Do **not**
copy `gmail_token.json` — Phase 2's whole point is that its token cannot send.

### Step G — verify (§5), then Step H — publish

```bash
gh repo create sourya-07/server_creds_share  --private --source=. --push
gh repo create sourya-07/server_issue_reply  --private --source=. --push
```

Deploy `server_issue_reply` to the rack **first** — it is the one nobody depends on. Then Phase 1.
Then update cron:

```cron
CRON_TZ=Asia/Kolkata
0,15,30,45 9-18 * * * cd /home/sourya/redhat_api_automation/server_creds_share && flock -n .cron.lock \
    .venv/bin/python -m eko_provision.cli run-once >> logs/cron.log 2>&1
0 19 * * *           cd /home/sourya/redhat_api_automation/server_creds_share && flock -n .cron.lock \
    .venv/bin/python -m eko_provision.cli run-once >> logs/cron.log 2>&1
0 * * * *    cd /home/sourya/server_issue_reply && flock -n .cron.lock \
    .venv/bin/python bin/corpus_auto_draft.py --write >> logs/cron.log 2>&1
```

Separate directories mean Phase 2's lock can go back to `.cron.lock`; keep `CORPUS_LOCK_PATH` as a
key (R3).

---

## 5. Verification

### Per repo

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt   # a REAL install, see below
.venv/bin/python -m mypy --strict src
.venv/bin/python -m ruff check .
.venv/bin/python -m pytest -q
cd client && npm ci && npm run verify        # check:tokens && build && test
```

**A real install, not `pip install --dry-run`.** The `talon`/`cchardet` incident recorded in
`requirements.txt` resolved cleanly on dry-run and failed on a real build, on both the rack's
CPython 3.12 and the Mac's 3.13. Build it on both.

### Independence proof

```bash
# in server_issue_reply
grep -rn "eko_provision\|threescale\|pymysql\|paramiko\|8091" src bin scripts tests client/src \
  | grep -v PHASE1_STATE_DB_PATH        # must be empty
.venv/bin/python -c "import eko_corpus"  # in a venv with eko-provision NOT installed

# in server_creds_share
grep -rn "eko_corpus\|corpus\|8092" src bin scripts tests client/src   # must be empty
```

Plus `pytest tests/unit/test_independence.py` in each (§2.6).

### Behavioural equivalence — against the Step A4 baselines

| check | expectation |
|---|---|
| `corpus/golden/freeze_golden.py --out /tmp/after` then `diff -r scratchpad/baseline-golden /tmp/after` | **empty.** This is the acceptance test — 20 questions, 195 scored hits, full `corpus_search.py` and `corpus_draft.py` stdout with exit codes. Diff against the **Step A4 capture**, not against `corpus/golden/` (R5). Freeze the "after" side before any further ingest runs, or the corpus will have grown again and the BM25 scores will move for reasons unrelated to the split. |
| `cli run-once --dry-run` | byte-identical credential mail |
| the two `openapi.json` documents | every path in the pre-split doc appears in exactly one of them; none appears in both, none in neither |
| `curl :8091/health` and `curl :8092/health` | both 200 |
| dashboard, Phase 2 stopped | Phase 1's screens render and none error |

### Smoke

Phase 1: `bin/preflight.py` green against production (Gmail, MySQL, 3scale, SSH).
Phase 2: `bin/corpus_search.py` on a known query returns the same top hit as pre-split, and
`bin/corpus_audit.py` reports PASS.

---

## 6. Risks and open questions

### Risks

**R1 — `deploy_rack.py`'s corpus exclusion will silently break, and it has broken before.**
`scripts/deploy_rack.py:75` is `EXCLUDED_ROOT_DIRS = frozenset({"corpus"})`, root-anchored, with a
seven-line comment recording the incident: an *unanchored* `corpus` in `EXCLUDED_DIRS` also matched
`src/eko_provision/corpus/`, so the deploy shipped `tests/unit/test_corpus_*.py` with no module to
import and the rack's suite died at collection. After the split, Phase 2's data tree is at
`corpus/` — still a root dir, so the anchor still matches — but the *source* package is now
`src/eko_corpus/`, so the name `corpus` no longer appears in the source path at all. In Phase 1's
repo the rule becomes dead and should be deleted, not left to rot. Re-derive the exclusion list in
each repo from scratch and extend `test_deploy_rack.py` to assert both directions.

**R2 — `redact.py` becomes two files, and that is the cost of this shape.** Two live-secret leaks
have been found and fixed in it: a `\b`-anchored pattern that skipped keys abutting `_`, and a
`(?P=quote)` backreference that made labelled-secret redaction fail *open* on a Developer Key. Both
were found by scanning the live corpus — that is, by Phase 2. After the split, Phase 2 keeps the
scanning tools and Phase 1 keeps the mail that leaks, so **the repo that can find the next leak is
no longer the repo that most needs the fix.** This is inherent to "no shared library" and you chose
it knowingly; the mitigation is process, not code: any change to `redact.py` must be applied to both
repos in the same sitting, and both `test_redact.py` copies must stay identical. Consider a
scheduled `diff` of the two files as a CI-less canary.

**R3 — the Gmail quota guard becomes cross-process with nothing structural behind it.**
`CORPUS_RESPECT_CRON_WINDOW` (default on, 09:00–19:00 IST) is the only thing stopping Phase 2's
backfill from eating Phase 1's share of the mailbox quota while Phase 1 is sending live credentials.
Today the two at least share a config object. After the split they share nothing but a Google
project. Keep the guard, keep its test, and do not let the two cron entries drift onto the same
minute.

**R4 — keep the `CORPUS_DIR` containment check.** `require_corpus()` (`config.py:732-749`) refuses a
`CORPUS_DIR` that *contains* a Phase 1 store, because `bin/corpus_rescrub.py` sweeps the tree and
would rewrite it. Containment, not equality — that distinction was deliberate. Separate repos make
the accident less likely, not impossible: a relative `PHASE1_STATE_DB_PATH` misconfigured to
`./state/…` puts it straight back.

**R5 — the committed `corpus/golden/` is STALE and must not be used as the acceptance baseline.**
*Corrected 2026-08-17 during Step A4; the original text of this risk was wrong.* Re-freezing the
golden set against today's tree and diffing it against `corpus/golden/` shows **every one of the 33
artefacts differs**. The cause is not a regression: the corpus has kept ingesting since the set was
frozen on 2026-08-14 — **3,627 threads / 7,218 pairs today versus 3,603 / 7,179 at freeze time**
(+24 / +39). More documents change BM25's IDF, so both the scores and the ordering below rank 4
moved. Same questions, same top-4 pair ids, different tail.

Two consequences:

- `corpus/golden/` is a record of what the SQLite→markdown migration produced, not a baseline for
  this one. Diffing post-split output against it would produce ~33 spurious failures and hide any
  real one.
- The pre-split baseline for **this** migration is the fresh freeze taken in Step A4. It is
  captured, along with a `tar` of the whole corpus tree:
  `scratchpad/baseline-golden/` (20 questions, 195 scored hits) and
  `scratchpad/corpus-backup-pre-split.tar.gz` (13,038 files, 15 MB).

`freeze_golden.py` reads `Path(__file__).resolve().parents[2]` as the repo root and imports
`eko_provision.config` / `eko_provision.corpus.*` — both break on the flatten in Step D2 and the
package rename in D3. Fix it in Step E6 with the other 32 import rewrites.

**Do not re-freeze `corpus/golden/` as part of this migration.** Leave it as the historical record
it is; the acceptance diff runs against the Step A4 capture.

**R6 — `test_env_example_documents_every_key_config_reads` is load-bearing in both repos.** It is
what stops a key from being read by `config.py` and documented nowhere, and the split doubles the
number of places that can happen.

**R7 — the `client/` duplication is permanent overhead.** 20 components, the shell, the design
tokens and `api/client.ts` now live twice. Every shared-component fix lands twice or the two
dashboards drift. This is the largest recurring cost of the split.

**R8 — no CI exists to catch any of this.** There is no `.github/`, no Dockerfile, no pre-commit,
no git hook (verified). Every check in §5 is manual today and will be manual in two repos instead
of one. Adding even a minimal GitHub Actions workflow per repo during the split is cheap and would
give R2 and R6 somewhere to fail loudly.

### Open questions — I need your answers before executing

**OQ-0 — the working tree has ~50 uncommitted files.** `CLAUDE.md`, `README.md`, the client test
harness and vite config, `corpus/draft.py`, `server/.env.example`, and a large batch of
`tests/fixtures/` and `tests/unit/`. Step A1 commits them wholesale. Do you want to review that diff
first, or is a checkpoint commit fine?

**OQ-1 — the `provisioning.sqlite3` read (§2.8).** Keep it as a read-only file path
(`PHASE1_STATE_DB_PATH`, lowest risk, but it means Phase 2 must run on the same host as Phase 1
forever), or replace it with a versioned read-only HTTP endpoint on Phase 1 (`GET
/api/v1/csp-codes`) that Phase 2 calls? The second is the only option that makes the two genuinely
independent deployments. I recommend shipping the file path first and treating the endpoint as
follow-up work, so the split does not also become a protocol change.

**OQ-2 — `CLAUDE.md` is 132 KB and heavily cross-phase.** Sections on redaction, the two leaks, the
rack, `deploy_rack`, and the "pip --dry-run is not evidence" lesson apply to both. Duplicate those
sections into both files, or cut each repo's `CLAUDE.md` to only its own phase and accept that
Phase 1 loses the redaction lessons that were learned in the corpus?

**OQ-3 — Phase 2's dashboard routing.** With a single screen, does it keep `react-router-dom`
(consistent with Phase 1, one dependency for one route) or drop it?

**OQ-4 — repo visibility and remotes.** Private or public? Same `sourya-07` owner? And should the
current `redhat-api-automation` repo be archived, deleted, or left as-is after the split?

**OQ-5 — the rack cutover.** Phase 1 is live and unattended with a 09:00–19:00 IST cron. Do you want
the cutover done outside that window, and do you want the old `/home/sourya/redhat_api_automation`
directory kept in place (cron disabled) for a rollback period, or removed immediately?

### Not classifiable with confidence

- **`client/src/screens/KitchenSinkScreen.tsx`** — a dev-only route (`App.tsx:28`,
  `/dev/kitchen-sink`). It is a component gallery, so it is arguably shared, arguably dead. I have
  put it in both repos' trees pending your call.
- **`server/scripts/reconcile_sent.py`** — reads the state store and Gmail sent mail. It is
  unambiguously Phase 1, but I did not trace whether anything schedules it; if it is not in any cron
  it may belong in classification 5.

---

## 7. Rollback

The split is additive until Step H. Nothing in the current repo is destroyed by Steps B–G.

| stage reached | how to get back |
|---|---|
| Any point before Step H | `rm -rf ../server_creds_share ../server_issue_reply`. The source repo is untouched apart from the Step A1 commit and the `pre-split-2026-08-17` tag. |
| Step A1 committed, want it undone | `git reset --soft HEAD~1` — the tag stays, the files return to the working tree. |
| After Step H, before the rack cutover | Delete or archive the two GitHub repos. The rack still runs the old deployment; nothing changed there. |
| After the rack cutover | `git checkout pre-split-2026-08-17` in a fresh clone of the original repo, redeploy to `/home/sourya/redhat_api_automation`, restore the original two cron lines, and disable the two new ones. This is why OQ-5 asks whether the old rack directory is kept — if it is, rollback is editing crontab and nothing else. |

**The one thing rollback does not cover:** if Step F's `rsync` is run in the wrong direction, or a
trimmed `corpus_rescrub.py` is run against a mispointed `CORPUS_DIR`, the corpus tree can be
rewritten in place. `corpus/` is gitignored and therefore **not recoverable from git**. Take a
`tar` of `server/corpus/` before Step F and keep it until §5 passes.

---

## Summary of what I need from you

Approve, or answer OQ-0 through OQ-5. I have not created, moved, modified or deleted anything —
this file is the only thing written, and the four empty directories from earlier in the session
(`server_creds_share/`, `server_issue_reply/`, `shared/`, `tools/`) are still on disk awaiting
Step A2.
